"""Native strict subscription transport uses existing Session and collaboration receipts."""
import pytest

from core.assistant_runtime.conversations import native_adapter as adapter_module
from core.external_agent.backend_client import _MANAGEMENT_SCOPES
from core.web.services.external_management.contracts import EXPLICIT_UPGRADE_SCOPES
from tests.test_configured_agent_creation import configured_env  # noqa: F401 -- native_env dependency
from tests.test_external_management_session_create import TOKEN, native_env  # noqa: F401 -- isolated native owners


ACTION = "/v1/launcher-assistant-management/actions/session_message"
HEADER = "X-Vibelution-Launcher-Authority"
SEND_SCOPE = "sessions:message:send"
ORIGIN = {"agentId": "pa-source-agent", "sessionId": "pa-source-session", "sourceKind": "launcher_assistant"}
BODY = "Follow up in the original workspace without moving its context."


@pytest.fixture(autouse=True)
def _same_management_owner_for_inbox(request, monkeypatch):
    if "native_env" not in request.fixturenames:
        return
    from core.web.services.external_management import session_message

    env = request.getfixturevalue("native_env")
    monkeypatch.setattr(session_message, "build_default_service", lambda root: env.service)


def _send(env, *, request_id="original-id", session_id=None, agent_id=None, text=BODY, headers=None):
    return env.client.post(
        ACTION, headers=env.headers if headers is None else headers,
        json={"request_id": request_id, "expected_binding": env.identity,
              "parameters": {"session_id": session_id or env.main_id, "agent_id": agent_id or env.agent_id,
                             "source_agent_id": ORIGIN["agentId"], "source_session_id": ORIGIN["sessionId"],
                             "text": text}},
    )


def _grant_send(env):
    subject, capability = env.grant["subject_id"], env.grant["subject_capability"]
    scopes = env.service.authorization_status(subject, capability)["scopes"]
    env.service.invoke(subject, capability, "authorization_upgrade",
        {"request_id": "grant-message-scope", "expected_binding": env.identity,
         "parameters": {"expected_scopes": scopes, "add_scopes": [SEND_SCOPE]}})


def _simulate_journal_ingress(env, monkeypatch):
    from core.chat.turn_journal import EVENT_USER_MESSAGE, append_turn_event

    calls = []

    def submit(session_id, prompt, **kwargs):
        calls.append((session_id, prompt, kwargs))
        turn_id = "subscription-native-turn"
        append_turn_event(env.root, session_id, turn_id, event_type=EVENT_USER_MESSAGE, status="recorded",
                          source="submit_session_message", correlation_id=kwargs["client_submission_id"],
                          payload={"content": prompt, "source": kwargs["message_source"],
                                   "metadata": kwargs["message_metadata"]})
        return {"startedTurnId": turn_id}

    monkeypatch.setattr(env.sessions, "submit_session_message", submit)
    return calls


def test_native_subscription_write_scope_and_owner_are_explicit(native_env, monkeypatch):
    env = native_env
    assert SEND_SCOPE in EXPLICIT_UPGRADE_SCOPES and SEND_SCOPE not in _MANAGEMENT_SCOPES
    monkeypatch.setattr(env.native, "send_session_message",
                       lambda *_: pytest.fail("unscoped send reached native delivery"))
    denied = _send(env)
    assert denied.status_code == 403 and denied.json()["detail"]["code"] == "SCOPE_DENIED"
    denied = _send(env, headers={**env.headers, HEADER: "untrusted"})
    assert denied.status_code == 403 and denied.json()["detail"]["code"] == "LAUNCHER_AUTHORITY_REQUIRED"
    assert env.headers[HEADER] == TOKEN


def test_busy_workspace_message_defers_to_the_exact_session_and_reconciles_original_receipt(native_env, monkeypatch):
    from core.web.services.session.schedule import _drain_wakeable_agent_inbox_after_session_release

    env = native_env
    _grant_send(env)
    target = env.sessions.create_chat_session(agent_id=env.agent_id, title="Subscribed workspace", activate=False,
                                              conversation_index_kind="personal_agent")
    target_id = target["id"]
    assert target_id != env.main_id
    calls = _simulate_journal_ingress(env, monkeypatch)
    busy = {target_id}
    monkeypatch.setattr(env.sessions, "_is_session_running", lambda session_id: session_id in busy)
    denied = _send(env, request_id="wrong-owner", session_id=env.selected_id)
    assert denied.status_code == 409 and denied.json()["detail"]["code"] == "SESSION_OWNER_CHANGED"
    unicode_message = "原消息 续行 下一段"
    first = _send(env, session_id=target_id, text=unicode_message)
    assert first.status_code == 200 and first.json()["status"] == "unknown"
    assert not calls
    assert env.directory.next_wakeable_agent_inbox_message_for_agent(env.agent_id, target_subscription_session_id=target_id)["content"] == unicode_message
    assert not env.directory.next_wakeable_agent_inbox_message_for_agent(env.agent_id, target_subscription_session_id=env.selected_id)
    busy.clear()
    _drain_wakeable_agent_inbox_after_session_release({"session_id": target_id, "agent_id": env.agent_id})
    assert len(calls) == 1 and calls[0][0] == target_id and unicode_message in calls[0][1]
    assert calls[0][2]["message_metadata"]["externalSourceAgentId"] == ORIGIN["agentId"]
    assert calls[0][2]["message_metadata"]["sourceKind"] == "launcher_assistant"
    assert calls[0][2]["message_metadata"]["sourceSubjectId"] == "launcher-local"
    assert calls[0][2]["message_metadata"]["targetProjectId"] == env.identity["projectId"]
    assert "sourceProjectId" not in calls[0][2]["message_metadata"]
    assert calls[0][2]["message_metadata"]["sourceSessionId"] == ORIGIN["sessionId"]
    assert calls[0][2]["message_metadata"]["sourceAgentId"] == ""
    receipt_url = ACTION + "/requests/original-id"
    receipt = env.client.get(receipt_url, headers=env.headers)
    assert receipt.status_code == 200 and receipt.json()["status"] == "completed"
    proof = receipt.json()["sessionMessage"]
    assert proof["sessionId"] == target_id and proof["turnId"] == "subscription-native-turn"
    assert proof["messageId"] == calls[0][2]["client_submission_id"]
    assert _send(env, session_id=target_id, text=unicode_message).json()["sessionMessage"] == proof
    assert len(calls) == 1
    conflict = _send(env, session_id=target_id, text="different body")
    assert conflict.status_code == 409 and conflict.json()["detail"]["code"] == "IDEMPOTENCY_CONFLICT"
    request_key = env.service._request_key(env.grant["subject_id"], "session_message", "original-id")
    record = env.service.store.read(env.service.store.path("requests", request_key))
    assert "text" not in record["parameters"] and record["parameters"]["textDigest"]


def test_native_adapter_outbox_keeps_original_transport_key_and_filters_outbound_echo(monkeypatch):
    target = {"kind": "native_session", "projectId": "project", "agentId": "agent", "sessionId": "session"}
    reply = []
    calls = []
    existing = adapter_module.NativeSessionAdapter(ORIGIN)
    failing_receipt = False
    waiting = False

    def transport(operation, selected, **parameters):
        from core.assistant_runtime.dispatch import DispatchError

        assert selected == target
        calls.append((operation, parameters.get("receipt_id")))
        response = {"projectId": "project"}
        turn = {"turnId": "turn", "user": {"text": "own echo"}, "assistant": reply[-1] if reply else None}
        if operation == "observe":
            return {**response, "summary": {"sessionId": "session", "agentId": "agent", "turns": [turn],
                                             "untrustedContent": True,
                                            "activity": {"waitingForPerson": waiting,
                                                         "launcherSubscriptionTurnIds": ["turn"]}},
                    "session": {"id": "session", "agentId": "agent", "status": "idle", "archived": False}}
        if operation == "authorization":
            return {**response, "scopes": ["sessions:read", "sessions:content:read", SEND_SCOPE]}
        if operation == "send":
            return {**response, "status": "unknown"}
        assert operation == "receipt"
        if failing_receipt:
            raise DispatchError("Receipt temporarily unavailable", code="BACKEND_UNAVAILABLE")
        return {**response, "status": "completed", "verified": True, "action": "session_message",
                "requestId": parameters["receipt_id"],
                "sessionMessage": {"sessionId": "session", "agentId": "agent", "targetProjectId": "project",
                                   "messageId": "native-message", "turnId": "turn", "eventId": "event"}}

    monkeypatch.setattr(adapter_module, "execute_native_subscription", transport)
    kwargs = {"cancelled": lambda: False}
    assert existing.send(target, BODY, "original", lambda: {"acquired": True}, **kwargs)["state"] == "unknown"
    # Reconstruct the adapter as a host restart would.
    after_restart = adapter_module.NativeSessionAdapter(ORIGIN)
    outbox = [{"requestId": "original", "state": "unknown"}]
    readback = after_restart.observe(target, outbox, **kwargs)
    assert readback["facts"]["turns"] == []
    assert readback["receipts"][0]["state"] == "delivered"
    sent = next(key for operation, key in calls if operation == "send")
    assert calls.count(("send", sent)) == 1 and ("receipt", sent) in calls
    reply.append({"text": "Verified result", "status": "completed"})
    latest = after_restart.observe(target, outbox, **kwargs)
    assert latest["fingerprint"] != readback["fingerprint"]
    assert latest["receipts"][0]["state"] == "replied"
    assert latest["facts"]["turns"][0]["user"] is None
    assert after_restart.send(target, BODY, "followup", lambda: pytest.fail("new reply reserved a send"),
                              observation_matches=lambda fingerprint: fingerprint == readback["fingerprint"],
                              **kwargs) == {"state": "observation_changed"}
    failing_receipt = True
    reply.clear()
    assert after_restart.observe(target, outbox, **kwargs)["fingerprint"] == readback["fingerprint"]
    reply.append({"text": "Verified result", "status": "completed"})
    during_failure = after_restart.observe(target, outbox, **kwargs)
    assert during_failure["fingerprint"] == latest["fingerprint"] and during_failure["receipts"] == []
    waiting = True
    assert after_restart.send(target, BODY, "blocked", lambda: pytest.fail("wait reserved a send"), **kwargs)["state"] == "queued"
    assert existing.send(target, "\\" * 8000, "too-big", lambda: pytest.fail("oversize reserved a send"),
                         **kwargs)["evidence"]["reason"] == "INVALID_INPUT"


def test_strict_pending_message_does_not_redirect_after_owner_rebinding(native_env, monkeypatch):
    from core.web.services.external_management import session_message
    from core.web.services.session.schedule import _drain_wakeable_agent_inbox_after_session_release

    env = native_env
    _grant_send(env)
    calls = _simulate_journal_ingress(env, monkeypatch)
    monkeypatch.setattr(env.sessions, "_is_session_running", lambda session_id: session_id == env.main_id)
    assert _send(env).json()["status"] == "unknown"
    pending = env.directory.next_wakeable_agent_inbox_message_for_agent(env.agent_id)
    assert pending["targetSessionId"] == env.main_id

    validate = session_message._validated_session_snapshot

    def rebound(root, directory, session_id, **kwargs):
        repository, row, runtime, agent = validate(root, directory, session_id, **kwargs)
        return repository, row, runtime, {**agent, "directSessionId": env.selected_id,
                                         "metadata": {"previousDirectSessionId": env.main_id}}

    monkeypatch.setattr(session_message, "_validated_session_snapshot", rebound)
    monkeypatch.setattr(env.sessions, "_is_session_running", lambda _: False)
    _drain_wakeable_agent_inbox_after_session_release({"session_id": env.main_id, "agent_id": env.agent_id})
    assert calls == []
    assert env.directory.next_wakeable_agent_inbox_message_for_agent(env.agent_id) is None
    receipt = env.client.get(ACTION + "/requests/original-id", headers=env.headers)
    assert receipt.status_code == 200 and receipt.json()["status"] == "unknown"


@pytest.mark.asyncio
async def test_private_transport_works_without_project_identity_in_launcher_profile(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from core.assistant_runtime import actions, native
    from core.infrastructure import native_runtime

    monkeypatch.setattr(native_runtime, "_ASSISTANT_NATIVE_ROOT", tmp_path)
    monkeypatch.setattr(native, "_STARTED", True)
    monkeypatch.setattr(native, "_AGENT_ID", ORIGIN["agentId"])
    monkeypatch.setattr(native, "_SESSION_ID", ORIGIN["sessionId"])
    calls = []

    async def invoke(project_id, **kwargs):
        calls.append((project_id, kwargs))
        return {"projectId": project_id, "status": "unknown"}

    service = SimpleNamespace(management=SimpleNamespace(invoke=invoke))
    monkeypatch.setattr(actions, "_binding", (service, asyncio.get_running_loop(), None))
    assert not (tmp_path / ".vibelution" / "project.json").exists()
    assert "session_message" not in actions._management_contracts()
    target = {"kind": "native_session", "projectId": "authorized-target", "sessionId": "target-session", "agentId": "target-agent"}
    result = await asyncio.to_thread(actions.execute_native_subscription, "send", target,
                                     receipt_id="original-id", message=BODY, origin=ORIGIN,
                                     cancelled=lambda: False)
    assert result == {"projectId": "authorized-target", "status": "unknown"}
    project_id, request = calls[0]
    assert project_id == target["projectId"] and request["request_id"] == "original-id"
    assert request["parameters"] == {
        "session_id": "target-session", "agent_id": "target-agent", "text": BODY,
        "source_agent_id": ORIGIN["agentId"], "source_session_id": ORIGIN["sessionId"],
    }


def test_subscription_replay_consumes_against_original_journal_turn_after_lost_ack(native_env, monkeypatch):
    from core.chat.turn_journal import EVENT_USER_MESSAGE, append_turn_event
    from core.web.services.session import submit
    from core.web.services.session.schedule import _drain_wakeable_agent_inbox_after_session_release

    env = native_env
    _grant_send(env)
    fingerprint = "replay-submission-fingerprint"
    turn_id = "original-native-turn"
    replay_responses = []
    journal_writes = []

    def submit_or_replay(session_id, prompt, **kwargs):
        request_id = kwargs["client_submission_id"]
        metadata = kwargs["message_metadata"]
        if not journal_writes:
            journal_writes.append(append_turn_event(
                env.root, session_id, turn_id, event_type=EVENT_USER_MESSAGE, status="recorded",
                source="submit_session_message", correlation_id=request_id,
                payload={"content": prompt, "source": kwargs["message_source"],
                         "metadata": {**metadata, "clientSubmissionFingerprint": fingerprint}},
            ))
            raise RuntimeError("submit acknowledgement lost after native Journal commit")
        detail = submit._existing_submission_replay(
            env.sessions, session_id=session_id, client_submission_id=request_id,
            submission_fingerprint=fingerprint, lang="en", content=prompt,
            attachment_ids=None, references=None, mental_model_enabled=None, runtime_status_enabled=None,
            turn_mode=kwargs["turn_mode"], write_intent=kwargs["write_intent"],
            message_metadata=metadata, message_source=kwargs["message_source"],
            model_selection=None, turn_status_tail=None,
        )
        replay_responses.append(detail)
        return detail

    monkeypatch.setattr(env.sessions, "submit_session_message", submit_or_replay)
    first = _send(env)
    assert first.status_code == 200 and first.json()["sessionMessage"]["turnId"] == turn_id
    pending = env.directory.next_wakeable_agent_inbox_message_for_agent(env.agent_id)
    assert pending["content"] == BODY
    _drain_wakeable_agent_inbox_after_session_release({"session_id": env.main_id, "agent_id": env.agent_id})
    assert len(journal_writes) == len(replay_responses) == 1
    replay = replay_responses[0]
    assert replay["accepted"] and replay["turnId"] == turn_id and "startedTurnId" not in replay
    assert env.directory.next_wakeable_agent_inbox_message_for_agent(env.agent_id) is None
    [consumed] = env.directory.list_agent_inbox_messages_for_agent(env.agent_id, status="consumed")
    assert consumed["consumedBySessionId"] == env.main_id and consumed["consumedByTurnId"] == turn_id
    assert consumed["metadata"]["bodyPreviewOnly"] is True
    assert consumed["content"] == consumed["summary"] and BODY not in consumed["content"]
    receipt = env.client.get(ACTION + "/requests/original-id", headers=env.headers).json()
    assert receipt["sessionMessage"] == first.json()["sessionMessage"]


def test_subscription_unconfirmed_submit_does_not_consume_or_compact_inbox(native_env, monkeypatch):
    env = native_env
    _grant_send(env)
    monkeypatch.setattr(env.sessions, "submit_session_message",
                       lambda *_args, **_kwargs: {"startedTurnId": "unconfirmed-turn-id"})
    result = _send(env)
    assert result.status_code == 200 and result.json()["status"] == "unknown"
    pending = env.directory.next_wakeable_agent_inbox_message_for_agent(env.agent_id)
    assert pending["content"] == BODY and pending["status"] == "pending"
    assert not env.directory.list_agent_inbox_messages_for_agent(env.agent_id, status="consumed")



def test_subscription_project_summary_reports_native_wait_and_attests_own_input(native_env, monkeypatch):
    env = native_env
    _grant_send(env)
    subject, capability = env.grant["subject_id"], env.grant["subject_capability"]
    scopes = env.service.authorization_status(subject, capability)["scopes"]
    env.service.invoke(subject, capability, "authorization_upgrade",
        {"request_id": "grant-content-scope", "expected_binding": env.identity,
         "parameters": {"expected_scopes": scopes, "add_scopes": ["sessions:content:read"]}})
    calls = _simulate_journal_ingress(env, monkeypatch)
    state = env.sessions.load_session_chat_state(env.root, env.main_id)
    env.sessions.save_session_chat_state(env.root, env.main_id, {**state, "pendingQuestion": {"id": "question"}})
    url = "/v1/launcher-assistant-management/sessions/" + env.main_id + "/content-summary"
    waited = env.client.get(url + "?include_activity=true", headers=env.headers)
    assert waited.status_code == 200, waited.json()
    assert waited.json()["activity"] == {"waitingForPerson": True, "launcherSubscriptionTurnIds": []}
    assert "activity" not in env.client.get(url, headers=env.headers).json()
    denied = _send(env, request_id="waited")
    assert denied.status_code == 409 and denied.json()["detail"]["code"] == "SESSION_WAITING_FOR_PERSON"
    assert not calls and not env.directory.next_wakeable_agent_inbox_message_for_agent(env.agent_id)
    env.sessions.save_session_chat_state(env.root, env.main_id, state)
    assert _send(env).json()["status"] == "completed"
    read = env.client.get(url + "?include_activity=true&max_message_chars=800", headers=env.headers).json()
    assert read["activity"] == {"waitingForPerson": False, "launcherSubscriptionTurnIds": ["subscription-native-turn"]}
    assert BODY in read["turns"][-1]["user"]["text"]


def test_subscription_loses_admission_authority_when_pending_send_scope_is_removed(native_env, monkeypatch):
    from core.web.services.session.schedule import _drain_wakeable_agent_inbox_after_session_release
    from core.web.services.team_workflow.research_runtime.operator_authorization import server_operator_scope

    env = native_env
    _grant_send(env)
    calls = _simulate_journal_ingress(env, monkeypatch)
    busy = {env.main_id}
    monkeypatch.setattr(env.sessions, "_is_session_running", lambda session_id: session_id in busy)
    assert _send(env).json()["status"] == "unknown"
    assert env.directory.next_wakeable_agent_inbox_message_for_agent(env.agent_id)
    subject, capability = env.grant["subject_id"], env.grant["subject_capability"]
    status = env.service.authorization_status(subject, capability)
    with server_operator_scope("operator-test", roles=("operator",)):
        receipt = env.service.invoke(subject, capability, "authorization_reduce",
            {"request_id": "remove-subscription-write", "expected_binding": env.identity,
             "parameters": {"expected_scopes": status["scopes"], "expected_grant_revision": status["grantRevision"],
                            "remove_scopes": [SEND_SCOPE]}})
    assert receipt["verified"]
    busy.clear()
    _drain_wakeable_agent_inbox_after_session_release({"session_id": env.main_id, "agent_id": env.agent_id})
    assert not calls and not env.directory.next_wakeable_agent_inbox_message_for_agent(env.agent_id)


def test_startup_recovers_strict_pending_heads_for_two_workspace_sessions(native_env, monkeypatch):
    env = native_env
    _grant_send(env)
    calls = _simulate_journal_ingress(env, monkeypatch)
    targets = [env.sessions.create_chat_session(agent_id=env.agent_id, title=f"Same owner workspace {index}",
               activate=False, conversation_index_kind="personal_agent")["id"] for index in range(2)]
    busy = set(targets)
    monkeypatch.setattr(env.sessions, "_is_session_running", lambda session_id: session_id in busy)
    for index, target in enumerate(targets):
        assert _send(env, request_id=f"startup-{index}", session_id=target).json()["status"] == "unknown"
    assert not calls
    busy.clear()
    summary = env.sessions.recover_wakeable_agent_inbox_messages_on_startup()
    assert summary["startedCount"] == 2 and summary["errorCount"] == 0
    assert [call[0] for call in calls] == targets


@pytest.mark.asyncio
@pytest.mark.parametrize("paused_during", ["grant", "connection"])
async def test_cancelled_after_await_never_posts_native_session_business_request(tmp_path, monkeypatch, paused_during):
    import asyncio
    import json

    import httpx

    from core.external_agent.backend_client import BackendClientError, ManagedAgentBackendClient

    activity = []
    entered, resume = asyncio.Event(), asyncio.Event()
    other_entered, other_resume = asyncio.Event(), asyncio.Event()
    other_task = None
    cancelled = False

    def request(req):
        assert req.method == "POST"
        activity.append(json.loads(req.content)["request_id"])
        return httpx.Response(500)

    client = ManagedAgentBackendClient(tmp_path, state_path=tmp_path / "state.json",
                                       transport=httpx.MockTransport(request))

    async def grant(*, require_existing):
        assert require_existing
        if paused_during == "grant" and not entered.is_set():
            entered.set()
            await resume.wait()
        return {"subjectId": "operator", "capability": "credential", "binding": {"projectId": "target"}}

    async def connect():
        if paused_during == "connection" and not entered.is_set():
            entered.set()
            await resume.wait()
        elif asyncio.current_task() is other_task:
            other_entered.set()
            await other_resume.wait()
        return "http://127.0.0.1", "X-Test", "control"

    monkeypatch.setattr(client, "_management_grant", grant)
    monkeypatch.setattr(client, "_ensure_connected", connect)
    parameters = {"session_id": "target-session", "agent_id": "target-agent", "text": BODY,
                  "source_agent_id": ORIGIN["agentId"], "source_session_id": ORIGIN["sessionId"]}
    task = asyncio.create_task(client.management_action(
        action="session_message", request_id="old-id", require_existing_subject=True,
        parameters=parameters, _subscription_cancelled=lambda: cancelled,
    ))
    await asyncio.wait_for(entered.wait(), timeout=3)
    cancelled = True
    other_task = asyncio.create_task(client.management_action(
        action="session_message", request_id="independent-id", require_existing_subject=True, parameters=parameters,
    ))
    await asyncio.wait_for(other_entered.wait(), timeout=3)
    resume.set()
    try:
        with pytest.raises(BackendClientError) as error:
            await task
        assert error.value.code == "CONVERSATION_SEND_CANCELLED" and activity == []
    finally:
        other_resume.set()
        with pytest.raises(BackendClientError) as independent:
            await other_task
    assert independent.value.code != "CONVERSATION_SEND_CANCELLED" and activity == ["independent-id"]



@pytest.mark.asyncio
@pytest.mark.parametrize("interruption", ["pause", "stop", "waiting", "lost_ack", "host_crash"])
async def test_engine_requeues_only_native_pre_admission_proof(native_env, tmp_path, monkeypatch, interruption):
    import asyncio
    import json
    import threading
    from types import SimpleNamespace

    import httpx
    from fastapi import FastAPI

    from core.assistant_runtime import actions, native
    from core.assistant_runtime.conversations.engine import Engine
    from core.assistant_runtime.dispatch import DispatchError
    from core.assistant_runtime.local_project_client import LocalAssistantBackendClient
    from core.assistant_runtime.management import ManagementAdapter
    from core.external_agent.backend_client import BackendClientError
    from core.infrastructure import native_runtime
    from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
    from core.web.routes.launcher_assistant_management import router
    from core.web.services.session import queued_turns

    env = native_env
    _grant_send(env)
    subject, capability = env.grant["subject_id"], env.grant["subject_capability"]
    scopes = env.service.authorization_status(subject, capability)["scopes"]
    env.service.invoke(subject, capability, "authorization_upgrade",
        {"request_id": "activity-scope", "expected_binding": env.identity,
         "parameters": {"expected_scopes": scopes, "add_scopes": ["sessions:content:read"]}})
    calls = _simulate_journal_ingress(env, monkeypatch)
    original_chat = env.sessions.load_session_chat_state(env.root, env.main_id)
    app = FastAPI()
    app.include_router(router, prefix="/api")
    post_ids, receipt_ids = [], []
    unexpected_writes = []
    allow_receipt = interruption not in {"lost_ack", "host_crash"}

    class Transport(httpx.ASGITransport):
        async def handle_async_request(self, request):
            path = request.url.path
            if path == "/api" + ACTION and request.method == "POST":
                post_ids.append(json.loads(request.content)["request_id"])
                if interruption == "waiting" and len(post_ids) == 1:
                    env.sessions.save_session_chat_state(env.root, env.main_id,
                                                         {**original_chat, "pendingQuestion": {"id": "question"}})
                response = await super().handle_async_request(request)
                if interruption == "lost_ack":
                    await response.aclose()
                    raise httpx.ReadTimeout("Reply missing after native admission", request=request)
                return response
            if request.method != "GET":
                unexpected_writes.append((request.method, path))
            if path.startswith("/api" + ACTION + "/requests/"):
                receipt_ids.append(path.rsplit("/", 1)[-1])
                if not allow_receipt:
                    code = "REQUEST_UNAVAILABLE" if interruption == "host_crash" else "BACKEND_UNAVAILABLE"
                    return httpx.Response(503, json={"detail": {"code": code}})
            return await super().handle_async_request(request)

    profile = tmp_path / "native-profile"
    stop = threading.Event()
    monkeypatch.setattr(native_runtime, "_ASSISTANT_NATIVE_ROOT", profile)
    monkeypatch.setattr(native, "_STARTED", True)
    monkeypatch.setattr(native, "_OFFLINE_MIGRATION", False)
    monkeypatch.setattr(native, "_QUIESCING", False)
    monkeypatch.setattr(native, "_STOP_REQUESTED", stop)
    monkeypatch.setattr(native, "_AGENT_ID", ORIGIN["agentId"])
    monkeypatch.setattr(native, "_SESSION_ID", ORIGIN["sessionId"])
    monkeypatch.setattr(queued_turns, "session_queue_hold_active", lambda _: False)

    sdk = LocalAssistantBackendClient(env.root, capability=TOKEN, state_path=tmp_path / "sdk-state.json",
                                      transport=Transport(app=app))
    sdk._state["management"] = {"clientId": "launcher-test", "subjectId": subject, "capability": capability,
                                "binding": env.identity, "recoveryEpoch": "original-grant"}
    entered, release = asyncio.Event(), asyncio.Event()
    validate_grant = sdk._management_grant

    async def current_grant(*, require_existing):
        if require_existing and interruption in {"pause", "stop", "host_crash"} and not release.is_set():
            entered.set()
            await release.wait()
        return await validate_grant(require_existing=require_existing)

    async def connected():
        return "http://127.0.0.1", CONTROL_TOKEN_HEADER, get_control_token()

    async def call_target(project_id, action):
        assert project_id == "target"
        try:
            return await action(sdk)
        except BackendClientError as error:
            raise DispatchError(str(error), code=error.code) from None

    monkeypatch.setattr(sdk, "_management_grant", current_grant)
    monkeypatch.setattr(sdk, "_ensure_connected", connected)
    management = ManagementAdapter(profile, {"target": env.root}, call_target)
    monkeypatch.setattr(actions, "_binding", (SimpleNamespace(management=management), asyncio.get_running_loop(), None))
    target = {"kind": "native_session", "projectId": "target", "agentId": env.agent_id, "sessionId": env.main_id}
    runtime = Engine(profile, ORIGIN["agentId"], ORIGIN["sessionId"],
                     adapters={"native_session": adapter_module.NativeSessionAdapter(ORIGIN)})
    # A process exit must bypass the engine's recoverable-adapter exception
    # boundary, leaving the durable reservation unsettled for the next host.
    class HostCrash(BaseException):
        pass

    def crash_before_outbox_cas(*_):
        raise HostCrash

    try:
        runtime.subscribe("existing-session", target, "Watch progress")
        runtime.send("existing-session", "original", BODY)
        refresh = asyncio.create_task(asyncio.to_thread(runtime.refresh))
        if interruption in {"pause", "stop", "host_crash"}:
            await asyncio.wait_for(entered.wait(), timeout=10)
            if interruption == "pause":
                runtime.control("existing-session", "pause")
            else:
                stop.set()
            if interruption == "host_crash":
                monkeypatch.setattr(runtime._store, "requeue_native_send", crash_before_outbox_cas)
            release.set()
        if interruption == "host_crash":
            with pytest.raises(HostCrash):
                await refresh
        else:
            await refresh
        original_id = adapter_module.NativeSessionAdapter(ORIGIN)._request_id(target, "original")
        row = runtime.read("existing-session")["receipts"][0]
        assert row["requestId"] == "original"
        if interruption == "host_crash":
            assert row["state"] == "reserved" and not post_ids and not calls
            key = management._key("target", "session_message", original_id)
            record = management._read(management._root / (key + ".json"))
            assert record["nativePreDispatchDeferred"] == "CONVERSATION_SEND_CANCELLED"
            stop.clear()
        elif interruption == "lost_ack":
            assert row["state"] == "unknown" and post_ids == [original_id] and len(calls) == 1
            assert await asyncio.to_thread(runtime.refresh) == {"observed": 1, "unavailable": 0}
            assert runtime.read("existing-session")["receipts"][0]["state"] == "unknown"
            assert receipt_ids == [original_id] and post_ids == [original_id]
            allow_receipt = True
        else:
            assert row["state"] == "queued" and not calls
            if interruption == "waiting":
                assert post_ids == [original_id]
                assert row["evidence"]["reason"] == "SESSION_WAITING_FOR_PERSON"
                wait_record = env.service.store.read(env.service.store.path("requests",
                    env.service._request_key(subject, "session_message", original_id)))
                assert wait_record["nativePreDispatchDeferred"] is True
                await asyncio.to_thread(runtime.refresh)
                assert post_ids == [original_id] and not calls
                env.sessions.save_session_chat_state(env.root, env.main_id, original_chat)
            else:
                assert post_ids == [] and row["evidence"]["reason"] == "CONVERSATION_SEND_CANCELLED"
                if interruption == "pause":
                    runtime.control("existing-session", "resume")
                else:
                    stop.clear()
        # Recreate both owners from persisted associations before recovery.
        runtime.close()
        management = ManagementAdapter(profile, {"target": env.root}, call_target)
        monkeypatch.setattr(actions, "_binding", (SimpleNamespace(management=management), asyncio.get_running_loop(), None))
        runtime = Engine(profile, ORIGIN["agentId"], ORIGIN["sessionId"],
                         adapters={"native_session": adapter_module.NativeSessionAdapter(ORIGIN)})
        if interruption == "host_crash":
            assert runtime.read("existing-session")["receipts"][0]["state"] == "unknown"
            await asyncio.to_thread(runtime.refresh)
            assert runtime.read("existing-session")["receipts"][0]["state"] == "unknown"
            assert receipt_ids == [original_id] and not post_ids and not calls
            allow_receipt = True
        await asyncio.to_thread(runtime.refresh)
        if interruption == "host_crash":
            assert receipt_ids == [original_id, original_id]
        assert runtime.read("existing-session")["receipts"][0]["state"] == "delivered"
        assert post_ids == [original_id] * (2 if interruption == "waiting" else 1)
        assert len(calls) == 1
        await asyncio.to_thread(runtime.refresh)
        assert len(calls) == 1 and len(post_ids) == (2 if interruption == "waiting" else 1)
        assert unexpected_writes == []
    finally:
        release.set()
        runtime.close()



@pytest.mark.asyncio
async def test_native_receipt_uses_only_original_credentials_even_after_target_index_loss(native_env, tmp_path, monkeypatch):
    import httpx
    from fastapi import FastAPI

    from core.external_agent.backend_client import BackendClientError, ManagedAgentBackendClient
    from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
    from core.web.routes.launcher_assistant_management import router

    env = native_env
    _grant_send(env)
    _simulate_journal_ingress(env, monkeypatch)
    assert _send(env).json()["status"] == "completed"
    client_id = "launcher-test"
    subject = env.grant["subject_id"]
    original = {"clientId": client_id, "subjectId": subject, "capability": env.grant["subject_capability"],
                "binding": env.identity}
    client_index = env.service.store.path("clients", client_id)
    assert client_index.is_file()
    client_index.unlink()

    requests = []
    app = FastAPI()
    app.include_router(router, prefix="/api")

    class RecordingTransport(httpx.ASGITransport):
        async def handle_async_request(self, request):
            requests.append((request.method, request.url.path))
            return await super().handle_async_request(request)

    sdk = ManagedAgentBackendClient(env.root, state_path=tmp_path / "receipt-sdk.json",
                                    transport=RecordingTransport(app=app))

    async def connected():
        return "http://127.0.0.1", CONTROL_TOKEN_HEADER, get_control_token()

    monkeypatch.setattr(sdk, "_ensure_connected", connected)
    sdk._state["management"] = original
    result = await sdk.management_receipt(action="session_message", request_id="original-id")
    assert result["verified"] and result["sessionMessage"]["sessionId"] == env.main_id
    read_path = [("GET", "/api/v1/launcher-assistant-management/binding"),
                 ("GET", "/api" + ACTION + "/requests/original-id")]
    assert requests == read_path and not client_index.exists()

    for incomplete in ({}, {"clientId": client_id}, {key: value for key, value in original.items() if key != "capability"}):
        requests.clear()
        sdk._state["management"] = incomplete
        with pytest.raises(BackendClientError) as error:
            await sdk.management_receipt(action="session_message", request_id="original-id")
        assert error.value.code == "UNKNOWN_MANAGEMENT_SUBJECT" and not requests

    env.service.store.path("subjects", subject).unlink()
    sdk._state["management"] = original
    with pytest.raises(BackendClientError) as error:
        await sdk.management_receipt(action="session_message", request_id="original-id")
    assert error.value.code == "SUBJECT_DENIED" and requests == read_path
    assert not client_index.exists()
