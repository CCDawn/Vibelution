import asyncio
import inspect
import json
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from config.models import AppConfig
from core.chat.conversation_ledger import (
    ConversationLedgerPreviewSlice,
    EVENT_TOOL_RESULT,
    EVENT_USER_MESSAGE,
    append_conversation_event,
)
from core.ui.chat_state import load_chat_state, save_chat_state
from core.web.app import create_app
from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
from core.web.routes import sessions as session_routes
from core.web.services import (
    agent_directory_service,
    agent_mode_binding_service,
    chat_room_service,
    conversation_service,
    team_service,
    runtime_service,
    self_evolution_control_service,
    self_evolution_service,
    session_service,
    supervised_control_service,
)
from core.web.services.session import catalog_bridge, directory_bridge, directory_runtime
from tests.helpers.web_chat_state import _bind_seeded_session_agent, _seed_chat_state

pytestmark = pytest.mark.serial


client = TestClient(create_app(), headers={CONTROL_TOKEN_HEADER: get_control_token()})


@pytest.fixture(autouse=True)
def settle_session_list_refresh_workers(isolate_runtime_manager_evolution_store):
    """Keep native background reads inside this test's isolated storage lifetime."""
    def settle():
        from tests.helpers.session_background_reads import settle_session_background_reads

        settle_session_background_reads()

    settle()
    session_service._invalidate_session_list_cache()
    yield
    if callable(isolate_runtime_manager_evolution_store):
        isolate_runtime_manager_evolution_store()
    settle()


@pytest.fixture(autouse=True)
def disable_runtime_manager_live_control(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(supervised_control_service, "_runtime_manager_live_control_enabled", lambda: False)
    monkeypatch.setattr(self_evolution_control_service, "_runtime_manager_live_control_enabled", lambda: False)


@pytest.fixture(autouse=True)
def isolate_evolution_live_state():
    self_evolution_service.invalidate_self_evolution_overview_cache()
    with supervised_control_service._RUN_STATE_LOCK:
        supervised_control_service._RUN_STATES.clear()
        supervised_control_service._RUN_CONTROLLERS.clear()
        supervised_control_service._ACTIVE_RUN_ID = None
    with supervised_control_service._RUN_SUBSCRIBERS_LOCK:
        supervised_control_service._RUN_SUBSCRIBERS.clear()
    with self_evolution_control_service._RUN_STATE_LOCK:
        self_evolution_control_service._RUN_STATES.clear()
        self_evolution_control_service._RUN_INTERNALS.clear()
        self_evolution_control_service._ACTIVE_RUN_ID = None
    with self_evolution_control_service._RUN_SUBSCRIBERS_LOCK:
        self_evolution_control_service._RUN_SUBSCRIBERS.clear()
    yield
    self_evolution_service.invalidate_self_evolution_overview_cache()
    with supervised_control_service._RUN_STATE_LOCK:
        supervised_control_service._RUN_STATES.clear()
        supervised_control_service._RUN_CONTROLLERS.clear()
        supervised_control_service._ACTIVE_RUN_ID = None
    with supervised_control_service._RUN_SUBSCRIBERS_LOCK:
        supervised_control_service._RUN_SUBSCRIBERS.clear()
    with self_evolution_control_service._RUN_STATE_LOCK:
        self_evolution_control_service._RUN_STATES.clear()
        self_evolution_control_service._RUN_INTERNALS.clear()
        self_evolution_control_service._ACTIVE_RUN_ID = None
    with self_evolution_control_service._RUN_SUBSCRIBERS_LOCK:
        self_evolution_control_service._RUN_SUBSCRIBERS.clear()


def _assistant_turn_text(message: dict) -> str:
    assert message["role"] == "assistant"
    return "\n".join(
        str(item.get("text") or "")
        for item in message.get("turnItems") or []
        if item.get("type") == "agent_message"
    ).strip()


def test_active_session_route_returns_lightweight_persisted_selection(monkeypatch):
    monkeypatch.setattr(
        session_routes,
        "get_active_session_summary",
        lambda: {"id": "session-active", "messages": ["must-not-be-returned"]},
    )
    monkeypatch.setattr(
        session_routes,
        "list_sessions",
        lambda: pytest.fail("active session bootstrap must not build the full session index"),
    )

    response = client.get("/api/sessions/active")

    assert response.status_code == 200
    assert response.json() == {"activeSessionId": "session-active"}


def test_active_session_route_returns_empty_id_without_persisted_selection(monkeypatch):
    monkeypatch.setattr(session_routes, "get_active_session_summary", lambda: None)

    response = client.get("/api/sessions/active")

    assert response.status_code == 200
    assert response.json() == {"activeSessionId": ""}


def test_session_create_route_replays_key_across_lightweight_preferences(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    recorded_events: list[tuple[tuple, dict]] = []

    def capture_event(*args, **kwargs):
        recorded_events.append((args, kwargs))
        return {"accepted": True}

    monkeypatch.setattr(session_service, "record_runtime_scene_event", capture_event)
    monkeypatch.setattr(session_routes, "record_runtime_scene_event", capture_event)
    idempotency_key = "route-replay-private-key"
    title = "Route replay private title"
    request_body = {"title": title}

    first = client.post(
        "/api/sessions",
        json=request_body,
        headers={"Idempotency-Key": idempotency_key, "Prefer": "respond-async"},
    )
    replay = client.post(
        "/api/sessions",
        json=request_body,
        headers={"Idempotency-Key": idempotency_key},
    )

    assert first.status_code == replay.status_code == 201
    assert first.json()["id"] == replay.json()["id"]
    persisted = load_chat_state(tmp_path)
    assert [item["conversation_id"] for item in persisted["conversations"]] == [first.json()["id"]]
    assert first.json()["createdLightweight"] is True
    assert replay.json().get("createdLightweight") is not True
    assert idempotency_key not in json.dumps(recorded_events, ensure_ascii=False)
    assert title not in json.dumps(recorded_events, ensure_ascii=False)

    from fastapi import FastAPI

    contract_app = FastAPI()
    contract_app.include_router(session_routes.router, prefix="/api")
    create_contract = contract_app.openapi()["paths"]["/api/sessions"]["post"]
    idempotency_parameter = next(
        parameter
        for parameter in create_contract["parameters"]
        if parameter["name"] == "Idempotency-Key"
    )
    assert idempotency_parameter["in"] == "header"
    assert idempotency_parameter["required"] is False
    assert {"201", "409", "410"}.issubset(create_contract["responses"])


def test_session_create_route_maps_idempotency_conflict_to_409(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    headers = {"Idempotency-Key": "route-conflict-private-key"}

    first = client.post("/api/sessions", json={"title": "Original route title"}, headers=headers)
    conflict = client.post("/api/sessions", json={"title": "Changed route title"}, headers=headers)

    assert first.status_code == 201
    assert conflict.status_code == 409
    assert "already bound" in conflict.json()["detail"]
    persisted = load_chat_state(tmp_path)
    assert [item["conversation_id"] for item in persisted["conversations"]] == [first.json()["id"]]


def test_session_create_route_maps_deleted_idempotent_replay_to_410(monkeypatch):
    def gone(**_kwargs):
        raise session_service.SessionIdempotencyReplayGoneError("previous session was deleted")

    monkeypatch.setattr(session_routes, "create_chat_session", gone)

    response = client.post(
        "/api/sessions",
        json={"title": "Deleted replay"},
        headers={"Idempotency-Key": "route-gone-private-key"},
    )

    assert response.status_code == 410
    assert response.json()["detail"] == "previous session was deleted"


def test_session_create_real_delete_then_same_key_returns_410(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "record_runtime_scene_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_routes, "record_runtime_scene_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(agent_directory_service, "record_runtime_scene_event", lambda *_args, **_kwargs: None)
    key = "route-real-delete-replay-key"
    body = {"title": "Create then delete real session"}
    headers = {"Idempotency-Key": key}

    created = client.post("/api/sessions", json=body, headers=headers)
    assert created.status_code == 201
    session_id = created.json()["id"]

    deleted = client.delete(f"/api/sessions/{session_id}")
    assert deleted.status_code == 200
    assert deleted.json()["deletedSessionId"] == session_id

    replay = client.post("/api/sessions", json=body, headers=headers)
    assert replay.status_code == 410
    assert "no longer exists" in replay.json()["detail"]
    assert session_id not in {item["id"] for item in client.get("/api/sessions").json()}


def test_session_select_route_keeps_last_viewed_preference_contract(monkeypatch):
    """POST /select stays a last-viewed preference write (ADR 0009).

    It must return the target session detail for cache seeding and must only
    write the target preference. The frontend never treats the response as a
    window navigation authority.
    """
    observed: list[tuple[str, str]] = []
    expected_detail = {"id": "session-active", "title": "target", "messages": []}
    monkeypatch.setattr(
        session_routes,
        "select_chat_session",
        lambda session_id, *, lightweight=False: (
            observed.append((session_id, "respond-async" if lightweight else ""))
            or expected_detail
        ),
    )

    response = client.post(
        "/api/sessions/session-active/select",
        headers={"Prefer": "respond-async"},
    )

    assert response.status_code == 200
    assert response.json() == expected_detail
    assert observed == [("session-active", "respond-async")]


def test_session_select_route_rejects_missing_target_without_fallback(monkeypatch):
    monkeypatch.setattr(
        session_routes,
        "select_chat_session",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            session_routes.SessionNotFoundError("missing")
        ),
    )

    response = client.post("/api/sessions/session-missing/select")

    assert response.status_code == 404
    assert "missing" in response.json()["detail"]


def test_session_bootstrap_route_delegates_to_one_service_boundary(monkeypatch):
    calls: list[dict] = []
    expected = {
        "activeSessionId": "session-active",
        "sessionPage": {"items": [], "nextCursor": ""},
        "agents": [],
        "conversations": [],
    }
    monkeypatch.setattr(
        conversation_service,
        "build_chat_workbench_bootstrap",
        lambda **kwargs: calls.append(kwargs) or expected,
    )

    response = client.get("/api/sessions/bootstrap?limit=25&cursor=next&q=needle")

    assert response.status_code == 200
    assert response.json() == expected
    assert calls == [{"limit": 25, "cursor": "next", "q": "needle"}]


def test_session_catalog_response_models_keep_unknown_fields(monkeypatch):
    """Typed catalog envelopes must not strip extras the UI already consumes."""
    from core.web.routes.session_catalog_models import SessionCatalogItem, SessionDeleteResponse

    item = SessionCatalogItem.model_validate(
        {
            "id": "s1",
            "title": "t",
            "messages": [{"role": "user", "content": "hi"}],
            "customFlag": True,
        }
    )
    dumped = item.model_dump(exclude_unset=True)
    assert dumped["messages"] == [{"role": "user", "content": "hi"}]
    assert dumped["customFlag"] is True
    assert "status" not in dumped

    delete_payload = SessionDeleteResponse.model_validate(
        {
            "deleted": True,
            "deletedSessionId": "s1",
            "nextActiveSessionId": "s2",
            "replacementDirectSessionId": "s3",
        }
    )
    assert delete_payload.model_dump(exclude_unset=True)["replacementDirectSessionId"] == "s3"

    monkeypatch.setattr(
        session_routes,
        "list_sessions",
        lambda: [
            {
                "id": "s1",
                "title": "t",
                "agentId": "a1",
                "hiddenFromIndex": True,
                "customFlag": True,
            }
        ],
    )
    listed = client.get("/api/sessions")
    assert listed.status_code == 200
    listed_item = listed.json()[0]
    assert listed_item["agentId"] == "a1"
    assert listed_item["hiddenFromIndex"] is True
    assert listed_item["customFlag"] is True
    assert "status" not in listed_item

    expected_select = {
        "id": "session-active",
        "title": "target",
        "messages": [{"role": "user", "content": "hi"}],
        "selectedLightweight": True,
        "agentId": "agent-a",
    }
    monkeypatch.setattr(
        session_routes,
        "select_chat_session",
        lambda *_args, **_kwargs: expected_select,
    )
    selected = client.post("/api/sessions/session-active/select")
    assert selected.status_code == 200
    assert selected.json() == expected_select

    expected_delete = {
        "deleted": True,
        "deletedSessionId": "session-active",
        "nextActiveSessionId": "session-next",
        "replacementDirectSessionId": "session-replacement",
    }
    monkeypatch.setattr(
        session_routes,
        "delete_chat_session",
        lambda *_args, **_kwargs: expected_delete,
    )
    deleted = client.delete("/api/sessions/session-active")
    assert deleted.status_code == 200
    assert deleted.json() == expected_delete


def test_session_turn_response_models_keep_unknown_fields(monkeypatch):
    """Typed turn envelopes must keep extras used by accept and detail payloads."""
    from core.web.routes.session_turn_models import (
        SessionAttachmentResponse,
        SessionLlmOptionsResponse,
        SessionTurnCommandResponse,
    )

    accepted = SessionTurnCommandResponse.model_validate(
        {
            "accepted": True,
            "sessionId": "s1",
            "turnId": "t1",
            "clientSubmissionId": "c1",
            "status": "running",
            "acceptedAt": "now",
            "startedTurnId": "t1",
        }
    )
    accepted_dump = accepted.model_dump(exclude_unset=True)
    assert accepted_dump["startedTurnId"] == "t1"
    assert "id" not in accepted_dump

    detail = SessionTurnCommandResponse.model_validate(
        {
            "id": "s1",
            "title": "t",
            "messages": [{"role": "user", "content": "hi"}],
            "startedTurnId": "t1",
        }
    )
    detail_dump = detail.model_dump(exclude_unset=True)
    assert detail_dump["messages"] == [{"role": "user", "content": "hi"}]
    assert detail_dump["startedTurnId"] == "t1"
    assert "accepted" not in detail_dump

    attachment = SessionAttachmentResponse.model_validate(
        {"artifactId": "a1", "kind": "user_image", "path": "hidden-ok"}
    )
    assert attachment.model_dump(exclude_unset=True)["path"] == "hidden-ok"

    options = SessionLlmOptionsResponse.model_validate(
        {
            "sessionId": "s1",
            "currentModelId": "m1",
            "currentReasoningEffort": "high",
            "model": {"modelId": "m1", "extraFlag": True},
        }
    )
    assert options.model_dump(exclude_unset=True)["model"]["extraFlag"] is True

    expected_accept = {
        "accepted": True,
        "sessionId": "session-active",
        "turnId": "turn-1",
        "clientSubmissionId": "sub-1",
        "status": "running",
        "acceptedAt": "now",
        "startedTurnId": "turn-1",
    }
    submitted = []

    def accept_user_message(*_args, **kwargs):
        submitted.append(kwargs)
        return expected_accept

    monkeypatch.setattr(session_routes, "submit_session_message_lightweight", accept_user_message)
    accepted_response = client.post(
        "/api/sessions/session-active/messages",
        json={"content": "hi", "clientSubmissionId": "sub-1"},
        headers={"Prefer": "respond-async"},
    )
    assert accepted_response.status_code == 202
    assert accepted_response.json() == expected_accept
    assert submitted[0]["_resume_queue_after_stop"] is True

    expected_stop = {
        "id": "session-active",
        "currentPhase": "stopping",
        "messages": [{"role": "assistant", "content": "partial"}],
        "stopRequested": True,
    }
    monkeypatch.setattr(
        session_routes,
        "request_stop_session_turn",
        lambda *_args, **_kwargs: expected_stop,
    )
    stopped = client.post("/api/sessions/session-active/stop", json={"turnId": "turn-1"})
    assert stopped.status_code == 202
    assert stopped.json() == expected_stop

    expected_options = {
        "sessionId": "session-active",
        "currentModelId": "m1",
        "currentReasoningEffort": "high",
        "model": {"modelId": "m1", "supportsReasoningEffort": True},
    }
    monkeypatch.setattr(
        session_routes,
        "get_session_llm_options",
        lambda *_args, **_kwargs: expected_options,
    )
    options_response = client.get("/api/sessions/session-active/llm-options")
    assert options_response.status_code == 200
    assert options_response.json() == expected_options


def test_session_llm_options_maps_dangling_model_binding_to_422(monkeypatch):
    detail = "当前 Agent 绑定的模型不在模型库中：opencode_go/deepseek-v4.1-flash"

    def _raise_validation_error(*_args, **_kwargs):
        raise session_service.SessionValidationError(detail)

    monkeypatch.setattr(session_routes, "get_session_llm_options", _raise_validation_error)
    response = client.get("/api/sessions/session-active/llm-options")
    assert response.status_code == 422
    assert response.json()["detail"] == detail


def test_session_model_parameters_patch_uses_agent_model_revision_contract(monkeypatch):
    request_payload = {
        "expectedAgentId": "agent-a",
        "expectedModelRef": "provider/model-a",
        "expectedConfigRevision": 7,
        "contextWindow": 32768,
        "reasoningEffort": "high",
    }
    expected = {
        "sessionId": "session-active",
        "agentId": "agent-a",
        "configRevision": 8,
        "currentModelId": "provider/model-a",
        "currentReasoningEffort": "high",
        "contextWindow": 32768,
        "maxContextWindow": 64000,
        "model": {"modelRef": "provider/model-a", "label": "Model A"},
    }
    captured = {}

    def update(session_id, **kwargs):
        captured["session_id"] = session_id
        captured.update(kwargs)
        return expected

    monkeypatch.setattr(session_routes, "update_session_model_parameters", update)
    response = client.patch(
        "/api/sessions/session-active/model-parameters",
        json=request_payload,
    )

    assert response.status_code == 200
    assert response.json() == expected
    assert captured == {
        "session_id": "session-active",
        "expected_agent_id": "agent-a",
        "expected_model_ref": "provider/model-a",
        "expected_config_revision": 7,
        "context_window": 32768,
        "reasoning_effort": "high",
    }


def test_session_model_parameters_patch_rejects_stale_binding_and_extra_fields(monkeypatch):
    request_payload = {
        "expectedAgentId": "agent-a",
        "expectedModelRef": "provider/model-a",
        "expectedConfigRevision": 7,
        "contextWindow": 32768,
        "reasoningEffort": "high",
    }

    def raise_conflict(*_args, **_kwargs):
        raise session_service.SessionModelParametersConflictError("Session Agent changed. Refresh and retry.")

    monkeypatch.setattr(session_routes, "update_session_model_parameters", raise_conflict)
    conflict = client.patch(
        "/api/sessions/session-active/model-parameters",
        json=request_payload,
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"] == "Session Agent changed. Refresh and retry."

    extra = client.patch(
        "/api/sessions/session-active/model-parameters",
        json={**request_payload, "llmBindings": {"dialogue": {"modelId": "other/model"}}},
    )
    assert extra.status_code == 422

    non_integer = client.patch(
        "/api/sessions/session-active/model-parameters",
        json={**request_payload, "contextWindow": 32768.0},
    )
    assert non_integer.status_code == 422


def test_chat_workbench_bootstrap_reuses_agent_projection_for_session_query(monkeypatch):
    agents = [{"agentId": "agent-a", "displayName": "Agent A"}]
    captured: dict[str, object] = {}

    monkeypatch.setattr(agent_directory_service, "list_agents", lambda **_kwargs: agents)

    def fake_query_sessions(**kwargs):
        captured.update(kwargs)
        return {"items": [{"id": "session-a"}], "nextCursor": ""}

    monkeypatch.setattr(session_service, "query_sessions", fake_query_sessions)
    monkeypatch.setattr(
        conversation_service,
        "list_group_conversations",
        lambda sessions: [{"conversationId": f"room-for-{sessions[0]['id']}"}],
    )

    class _Repository:
        @staticmethod
        def get_active_session_id():
            return "session-a"

        @staticmethod
        def get_chat_state_directory_overlay():
            raise AssertionError("Bootstrap must not reread all experiment bindings for the active ID")

    class _Store:
        repository = _Repository()

    monkeypatch.setattr(directory_runtime, "get_open_directory_store", lambda: _Store())

    payload = conversation_service.build_chat_workbench_bootstrap(limit=10)

    assert captured["agent_by_id"] == {"agent-a": agents[0]}
    assert payload == {
        "activeSessionId": "session-a",
        "sessionPage": {"items": [{"id": "session-a"}], "nextCursor": ""},
        "agents": agents,
        "conversations": [{"conversationId": "room-for-session-a"}],
        # Pytest skips the directory runtime, so the readiness bit must read
        # ready (unknown/open) instead of wedging the web client's first paint.
        "directoryReady": True,
    }


def test_lightweight_session_preview_avoids_full_ledger_replay_after_twelve_tool_rows(
    tmp_path,
    monkeypatch,
):
    session_id = "session-bounded-preview"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-1",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "older prompt"},
    )
    for index in range(12):
        append_conversation_event(
            tmp_path,
            session_id,
            "turn-1",
            EVENT_TOOL_RESULT,
            status="done",
            payload={
                "toolCall": {
                    "id": f"tool-{index}",
                    "name": "exec_command",
                    "status": "done",
                    "result": "done",
                }
            },
            tool_call_id=f"tool-{index}",
        )
    monkeypatch.setattr(
        session_service,
        "_ledger_visible_messages_for_session",
        lambda _session_id: pytest.fail("bounded preview must not replay the full ledger"),
    )

    conversation = session_service._normalize_conversation(
        {
            "conversation_id": session_id,
            "title": "bounded preview",
            "last_turn_status": "completed",
        },
        agent_by_id={},
        ensure_workspace=False,
        lightweight=True,
    )

    assert conversation is not None
    assert conversation["messages"] == []
    assert conversation["_hasLedgerMessages"] is True


def test_lightweight_session_preview_falls_back_when_tail_has_no_visible_boundary(
    tmp_path,
    monkeypatch,
):
    session_id = "session-preview-fallback"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        session_service,
        "load_conversation_preview_slice",
        lambda *_args, **_kwargs: ConversationLedgerPreviewSlice(
            visible_messages=[],
            reached_start=False,
            safe=True,
        ),
    )
    full_load_count = 0

    def counted_full_load(target_session_id):
        nonlocal full_load_count
        full_load_count += 1
        assert target_session_id == session_id
        return [{"role": "user", "content": "preserve this preview"}]

    monkeypatch.setattr(
        session_service,
        "_ledger_visible_messages_for_session",
        counted_full_load,
    )

    conversation = session_service._normalize_conversation(
        {
            "conversation_id": session_id,
            "title": "fallback preview",
            "last_turn_status": "completed",
        },
        agent_by_id={},
        ensure_workspace=False,
        lightweight=True,
    )

    assert conversation is not None
    assert [item["content"] for item in conversation["messages"]] == ["preserve this preview"]
    assert conversation["_hasLedgerMessages"] is True
    assert full_load_count == 1


def test_session_stop_route_requires_exact_turn_id(monkeypatch):
    observed: list[tuple[str, str]] = []
    observed_fast_ack: list[bool] = []
    monkeypatch.setattr(
        session_routes,
        "request_stop_session_turn",
        lambda session_id, *, expected_turn_id="", fast_ack=False, freeze_queue=False: (
            observed.append((session_id, expected_turn_id))
            or observed_fast_ack.append(fast_ack)
            or {"id": session_id, "currentPhase": "stopping"}
        ),
    )

    missing = client.post("/api/sessions/session-active/stop")
    response = client.post(
        "/api/sessions/session-active/stop",
        json={"turnId": "turn-active"},
    )

    assert missing.status_code == 422
    assert response.status_code == 202
    assert response.json()["currentPhase"] == "stopping"
    assert observed == [("session-active", "turn-active")]
    assert observed_fast_ack == [True]


def test_session_stop_route_rejects_stale_turn(monkeypatch):
    def reject_stale_turn(
        _session_id: str,
        *,
        expected_turn_id: str = "",
        fast_ack: bool = False,
        freeze_queue: bool = False,
    ):
        raise session_service.SessionBusyError(f"turn mismatch: {expected_turn_id}")

    monkeypatch.setattr(session_routes, "request_stop_session_turn", reject_stale_turn)

    response = client.post(
        "/api/sessions/session-active/stop",
        json={"turnId": "turn-stale"},
    )

    assert response.status_code == 409
    assert "turn mismatch" in response.json()["detail"]


def test_session_tool_approval_routes_expose_pending_and_resolve_decision(monkeypatch):
    pending = {
        "requestId": "approval-a",
        "sessionId": "session-active",
        "status": "pending",
    }
    monkeypatch.setattr(
        session_routes,
        "list_tool_approval_requests",
        lambda session_id, *, status="": [pending] if session_id == "session-active" and status == "pending" else [],
    )
    observed = []
    monkeypatch.setattr(
        session_routes,
        "resolve_tool_approval_request",
        lambda session_id, request_id, *, decision: (
            observed.append((session_id, request_id, decision))
            or {**pending, "status": "accepted", "decision": decision}
        ),
    )

    listed = client.get("/api/sessions/session-active/tool-approvals", params={"status": "pending"})
    resolved = client.post(
        "/api/sessions/session-active/tool-approvals/approval-a/decision",
        json={"decision": "acceptForSession"},
    )

    assert listed.status_code == 200
    assert listed.json() == [pending]
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "accepted"
    assert observed == [("session-active", "approval-a", "acceptForSession")]


def test_session_tool_approval_policy_routes_are_removed():
    current = client.get("/api/sessions/session-active/tool-approval-policy")
    updated = client.patch(
        "/api/sessions/session-active/tool-approval-policy",
        json={"policy": "untrusted"},
    )

    assert current.status_code == 404
    assert updated.status_code == 405


def test_session_tool_approval_routes_map_not_found_and_conflict(monkeypatch):
    monkeypatch.setattr(
        session_routes,
        "resolve_tool_approval_request",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            session_routes.ToolApprovalNotFoundError("missing")
        ),
    )
    missing = client.post(
        "/api/sessions/session-active/tool-approvals/approval-missing/decision",
        json={"decision": "accept"},
    )
    monkeypatch.setattr(
        session_routes,
        "resolve_tool_approval_request",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            session_routes.ToolApprovalConflictError("already resolved")
        ),
    )
    conflict = client.post(
        "/api/sessions/session-active/tool-approvals/approval-stale/decision",
        json={"decision": "decline"},
    )

    assert missing.status_code == 404
    assert conflict.status_code == 409


def test_session_events_runs_only_initial_projection_on_dedicated_executor(monkeypatch):
    thread_names: list[str] = []
    closed = threading.Event()

    async def single_event_stream(*_args, **_kwargs):
        try:
            thread_names.append(threading.current_thread().name)
            yield "event: session_initial\ndata: {}\n\n"
        finally:
            closed.set()

    def resolve_initial(session_id: str, initial: str):
        thread_names.append(threading.current_thread().name)
        return initial, None, {"type": "session_initial", "sessionId": session_id}

    monkeypatch.setattr(session_routes, "resolve_session_stream_initial_payload", resolve_initial)
    monkeypatch.setattr(session_routes, "stream_session_events_async", single_event_stream)

    async def consume_first_event():
        response = await session_routes.session_events("session-active", "light")
        event = await anext(response.body_iterator)
        await response.body_iterator.aclose()
        return event

    event = asyncio.run(consume_first_event())

    assert inspect.iscoroutinefunction(session_routes.session_events)
    assert event == "event: session_initial\ndata: {}\n\n"
    assert closed.wait(timeout=1)
    assert thread_names[0].startswith("session-stream")
    assert not thread_names[1].startswith("session-stream")


def test_session_events_route_missing_session_returns_404_without_subscriber(monkeypatch):
    def missing_payload(_session_id: str, _initial: str):
        raise session_routes.SessionNotFoundError("Session not found.")

    monkeypatch.setattr(session_routes, "resolve_session_stream_initial_payload", missing_payload)

    async def call_route():
        with pytest.raises(session_routes.HTTPException) as exc_info:
            await session_routes.session_events("session-active", "light")
        return exc_info.value

    error = asyncio.run(call_route())

    assert error.status_code == 404
    with session_service._SESSION_STREAM_SUBSCRIBERS_LOCK:
        assert not session_service._SESSION_STREAM_SUBSCRIBERS.get("session-active")


def test_session_detail_exists(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    # Detail rendering reports the resolved context window; declare it on the
    # primary profile model instead of binding an Agent (which would add another
    # direct session to the list and change its order).
    cfg = session_service.get_config().model_copy(deep=True)
    primary_profile = cfg.llm.get_profile(role="primary")
    primary_model_id, _entry = cfg.llm.get_model_library_entry_for_profile(primary_profile)
    entry = cfg.llm.model_library.get(str(primary_model_id or "").strip())
    if isinstance(entry, dict) and not entry.get("context_window"):
        entry["context_window"] = 200000
    monkeypatch.setattr(session_service, "get_config", lambda: cfg)

    sessions_response = client.get("/api/sessions")
    assert sessions_response.status_code == 200
    sessions = sessions_response.json()
    assert sessions
    assert sessions[0]["id"] == "session-live"

    response = client.get("/api/sessions/session-live")
    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == "session-live"
    assert payload["messages"]
    assistant = payload["messages"][1]
    assert assistant["role"] == "assistant"
    assert all(
        field not in assistant
        for field in (
            "content",
            "thought",
            "streaming",
            "streamStage",
            "toolCalls",
            "feedbackEvents",
            "timelineItems",
            "codexTranscript",
        )
    )
    assert any(
        item["type"] == "agent_message" and item["text"] == "已经接到真实状态了。"
        for item in assistant["turnItems"]
    )
    assert any(
        item["type"] == "reasoning" and item["text"] == "internal"
        for item in assistant["turnItems"]
    )
    assert [
        item["toolName"]
        for item in assistant["turnItems"]
        if item["type"] == "tool_call"
    ] == ["read_file_tool", "search_code_tool"]
    assert payload["lastTurnError"] is None
    assert payload["taskSummary"] == "已经接到真实状态了。"
    assert payload["previewTabs"] == []
    assert payload["currentPhase"] == "ready"
    assert payload["contextUsage"]["source"] == "conversation_ledger"
    assert payload["contextUsage"]["messageCount"] == 2
    assert payload["contextUsage"]["userMessageCount"] == 1
    assert payload["contextUsage"]["assistantMessageCount"] == 1
    assert payload["contextUsage"]["toolCallCount"] == 2
    assert payload["contextUsage"]["used"] > 0
    assert payload["contextUsage"]["limit"] > 0


def test_stale_missing_agent_session_recovers_when_direct_agent_returns(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-live",
                "title": "周书遥",
                "agent_id": "",
                "agentId": "",
                "agent_missing_id": "agent-live",
                "agentMissingId": "agent-live",
                "agentMissing": True,
                "agentStatusCode": "missing_agent",
                "updated_at": "2026-06-21T14:08:02",
                "messages": [{"role": "user", "content": "会话还在吗", "timestamp": "2026-06-21T14:08:00"}],
            }
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-live",
                    "agentCode": "A014",
                    "displayName": "周书遥",
                    "status": "active",
                    "directSessionId": "session-live",
                    "primaryMode": "chat",
                    "roleKey": "chat-default",
                    "promptTemplateId": "prompt-chat-default",
                    "workspacePath": "workspace/agents/agent-live",
                }
            ]
        }
    )

    listed_ids = {item["id"] for item in session_service.list_sessions()}
    initial_state = session_service.get_session_stream_initial_state("session-live")
    response = client.get("/api/sessions/session-live")

    assert "session-live" in listed_ids
    assert initial_state is not None
    assert initial_state["summary"]["agentId"] == "agent-live"
    assert initial_state["summary"]["agentMissing"] is False
    assert response.status_code == 200
    payload = response.json()
    assert payload["agentId"] == "agent-live"
    assert payload["agentDisplayName"] == "周书遥"
    assert payload["agentMissing"] is False
    assert payload["agentMissingId"] == ""
    assert payload["agentStatusCode"] == ""

    state = load_chat_state(tmp_path)
    raw = next(item for item in state["conversations"] if item["conversation_id"] == "session-live")
    assert raw["agent_id"] == "agent-live"
    assert raw["agentId"] == "agent-live"
    assert raw["agentMissing"] is False
    assert raw["agentMissingId"] == ""
    assert raw["agentStatusCode"] == ""


def test_deleted_agent_session_tombstone_is_not_recovered_by_restored_direct_agent(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-live",
                "title": "已删除历史",
                "agent_id": "",
                "agentId": "",
                "agent_missing_id": "agent-live",
                "agentMissingId": "agent-live",
                "agentMissing": True,
                "agentStatusCode": "deleted_agent",
                "updated_at": "2026-06-21T14:08:02",
                "messages": [{"role": "user", "content": "历史保留", "timestamp": "2026-06-21T14:08:00"}],
            }
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-live",
                    "displayName": "周书遥",
                    "status": "active",
                    "directSessionId": "session-live",
                }
            ]
        }
    )

    response = client.get("/api/sessions/session-live")

    assert response.status_code == 200
    payload = response.json()
    assert payload["agentId"] == ""
    assert payload["agentMissing"] is True
    assert payload["agentMissingId"] == "agent-live"
    assert payload["agentStatusCode"] == "deleted_agent"


def test_empty_seed_session_detail_does_not_materialize_agent(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-seed-0",
                "title": "Agent 0",
                "updated_at": "2026-06-21T00:00:00",
                "messages": [],
            }
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)

    response = client.get("/api/sessions/session-seed-0")

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == "session-seed-0"
    assert payload["agentId"] == ""
    state = agent_directory_service.load_state()
    materialized_names = {
        str(item.get("displayName") or "")
        for item in state.get("agents") or []
        if str(item.get("status") or "active") == "active"
    }
    assert "Agent 0" not in materialized_names


def test_chat_mode_binding_repair_does_not_seed_all_active_chat_agents(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_mode_binding_service, "PROJECT_ROOT", tmp_path)
    first = agent_directory_service.create_agent_instance(display_name="Chat Alpha", primary_mode="chat")
    second = agent_directory_service.create_agent_instance(display_name="Chat Beta", primary_mode="chat")

    payload = agent_mode_binding_service.repair_mode_bindings()
    chat = {item["mode"]: item for item in payload["bindings"]}["chat"]

    assert first["agentId"] not in chat["availableAgentIds"]
    assert second["agentId"] not in chat["availableAgentIds"]
    assert chat["availableAgentIds"] == []
    assert chat["defaultAgentId"] == ""


def test_session_query_paginates_searches_and_filters(tmp_path, monkeypatch):
    conversations = [
        {
            "conversation_id": "session-alpha",
            "title": "Alpha planning",
            "agent_id": "agent-a",
            "agentId": "agent-a",
            "session_kind": "main",
            "conversation_index_kind": "user_chat",
            "conversationIndexKind": "user_chat",
            "updated_at": "2026-05-18T12:00:00",
            "messages": [{"role": "assistant", "content": "Alpha summary", "timestamp": "2026-05-18T12:00:00"}],
        },
        {
            "conversation_id": "session-beta",
            "title": "Beta research",
            "agent_id": "agent-b",
            "agentId": "agent-b",
            "session_kind": "child",
            "parent_session_id": "session-alpha",
            "root_session_id": "session-alpha",
            "conversation_index_kind": "hidden",
            "conversationIndexKind": "hidden",
            "updated_at": "2026-05-18T13:00:00",
            "messages": [{"role": "assistant", "content": "Beta summary", "timestamp": "2026-05-18T13:00:00"}],
        },
        {
            "conversation_id": "session-gamma",
            "title": "Gamma coding",
            "agent_id": "agent-a",
            "agentId": "agent-a",
            "session_kind": "main",
            "conversation_index_kind": "user_chat",
            "conversationIndexKind": "user_chat",
            "updated_at": "2026-05-18T14:00:00",
            "messages": [{"role": "assistant", "content": "Gamma summary", "timestamp": "2026-05-18T14:00:00"}],
        },
    ]
    _seed_chat_state(tmp_path, conversations=conversations)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {"agentId": "agent-a", "displayName": "Agent Alpha", "status": "active", "directSessionId": "session-alpha"},
                {"agentId": "agent-b", "displayName": "Agent Beta", "status": "active", "directSessionId": "session-beta"},
            ]
        }
    )

    first_page = client.get("/api/sessions/query?limit=2")
    assert first_page.status_code == 200
    first_payload = first_page.json()
    assert [item["id"] for item in first_payload["items"]] == ["session-gamma", "session-alpha"]
    assert first_payload["nextCursor"] == ""
    assert first_payload["totalEstimate"] == 2

    monkeypatch.setattr(
        directory_bridge,
        "list_child_session_summaries",
        lambda session_id: {
            "rootSessionId": "session-alpha",
            "items": [{"id": "session-beta", "updatedAt": "2026-05-18T13:00:00"}],
        },
    )
    child_response = client.get("/api/sessions/session-alpha/child-sessions")
    assert child_response.status_code == 200
    assert [item["id"] for item in child_response.json()] == ["session-beta"]

    search_response = client.get("/api/sessions/query?q=beta")
    assert search_response.status_code == 200
    assert search_response.json()["items"] == []

    filtered_response = client.get("/api/sessions/query?agentId=agent-a&sessionKind=main&sort=title_asc")
    assert filtered_response.status_code == 200
    assert {item["id"] for item in filtered_response.json()["items"]} == {"session-alpha", "session-gamma"}


def test_agent_query_includes_its_hidden_direct_session_without_revealing_other_hidden_sessions(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-hidden-direct",
                "title": "自进化执行 Agent",
                "agent_id": "agent-self-evolution",
                "agentId": "agent-self-evolution",
                "session_kind": "main",
                "conversation_index_kind": "hidden",
                "conversationIndexKind": "hidden",
                "conversation_index_visibility": "hidden",
                "conversationIndexVisibility": "hidden",
                "hidden_from_index": True,
                "hiddenFromIndex": True,
                "updated_at": "2026-07-30T01:16:54",
                "messages": [{"role": "user", "content": "继续", "timestamp": "2026-07-30T01:16:54"}],
            },
            {
                "conversation_id": "session-hidden-supervised",
                "title": "内部监督运行",
                "agent_id": "agent-self-evolution",
                "agentId": "agent-self-evolution",
                "session_kind": "supervised",
                "conversation_index_kind": "hidden",
                "conversationIndexKind": "hidden",
                "conversation_index_visibility": "hidden",
                "conversationIndexVisibility": "hidden",
                "hidden_from_index": True,
                "hiddenFromIndex": True,
                "updated_at": "2026-07-30T01:17:00",
                "messages": [{"role": "assistant", "content": "内部记录", "timestamp": "2026-07-30T01:17:00"}],
            },
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-self-evolution",
                    "displayName": "自进化执行 Agent",
                    "status": "active",
                    "directSessionId": "session-hidden-direct",
                    "primaryMode": "self_evolution",
                    "createdBy": "self_evolution",
                    "metadata": {
                        "conversationIndexKind": "hidden",
                        "conversationIndexVisibility": "hidden",
                        "directSessionVisibility": "active_session",
                    },
                }
            ]
        }
    )

    global_payload = client.get("/api/sessions/query?limit=20").json()
    agent_response = client.get("/api/sessions/query?agentId=agent-self-evolution&limit=20")

    assert "session-hidden-direct" not in {item["id"] for item in global_payload["items"]}
    assert agent_response.status_code == 200
    assert [item["id"] for item in agent_response.json()["items"]] == ["session-hidden-direct"]

    monkeypatch.setattr(
        session_service,
        "get_config",
        lambda: AppConfig.model_validate({"session_catalog": {"mode": "read_preferred"}}),
    )
    catalog_bridge.set_session_query_shadow_provider(
        lambda _request: (_ for _ in ()).throw(AssertionError("hidden direct query must stay canonical"))
    )
    try:
        read_preferred_payload = session_service.query_sessions(
            agent_id="agent-self-evolution",
            limit=20,
        )
    finally:
        catalog_bridge.set_session_query_shadow_provider(None)

    assert [item["id"] for item in read_preferred_payload["items"]] == ["session-hidden-direct"]


def test_conversation_index_exposes_direct_agent_classification_fields(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-direct",
                "title": "唐映白",
                "agent_id": "agent-direct",
                "agentId": "agent-direct",
                "conversation_index_kind": "personal_agent",
                "conversationIndexKind": "personal_agent",
                "updated_at": "2026-06-27T10:05:28.787731+00:00",
                "messages": [{"role": "user", "content": "继续", "timestamp": "2026-06-27T10:05:00"}],
            }
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(chat_room_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-direct",
                    "displayName": "唐映白",
                    "status": "active",
                    "directSessionId": "session-direct",
                    "metadata": {"conversationIndexKind": "personal_agent"},
                }
            ]
        }
    )

    response = client.get("/api/conversations")

    assert response.status_code == 200
    direct = next(
        item for item in response.json()["items"] if item["conversationId"] == "session-direct"
    )
    assert direct["type"] == "direct_agent"
    assert direct["conversationIndexKind"] == "personal_agent"
    assert direct["conversationIndexVisibility"] == "user_visible"
    assert direct["conversationIndexErrors"] == []
    assert direct["sourceRef"]["owner"] == "ConversationLedger"
    assert direct["sourceRef"]["canonicalEditRoute"] == "/chat?session=session-direct"
    assert direct["projectionEdit"]["canWrite"] is False
    assert direct["projectionEdit"]["mode"] == "deep_link_to_source"
    assert direct["agentSourceRef"]["owner"] == "AgentDirectory"
    assert direct["agentSourceRef"]["canonicalEditRoute"] == "/agents?agent=agent-direct&pane=config"


def test_conversation_query_paginates_with_cursor_envelope(tmp_path, monkeypatch):
    conversations = [
        {
            "conversation_id": f"session-{index}",
            "title": f"会话 {index}",
            "session_kind": "main",
            "updated_at": f"2026-05-1{index}T10:00:00",
            "messages": [{"role": "user", "content": f"body {index}", "timestamp": f"2026-05-1{index}T10:00:00"}],
        }
        for index in range(5)
    ]
    _seed_chat_state(tmp_path, conversations=conversations)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)

    first_page = client.get("/api/conversations?limit=2")
    assert first_page.status_code == 200
    first_payload = first_page.json()
    assert first_payload["totalEstimate"] == 5
    assert len(first_payload["items"]) == 2
    assert first_payload["nextCursor"] == "2"
    assert first_payload["filters"]["limit"] == 2
    assert first_payload["filters"]["cursor"] == ""

    second_page = client.get("/api/conversations?limit=2&cursor=2")
    assert second_page.status_code == 200
    second_payload = second_page.json()
    assert len(second_payload["items"]) == 2
    assert second_payload["nextCursor"] == "4"
    assert second_payload["filters"]["cursor"] == "2"

    last_page = client.get("/api/conversations?limit=2&cursor=4")
    assert last_page.status_code == 200
    last_payload = last_page.json()
    assert len(last_payload["items"]) == 1
    assert last_payload["nextCursor"] == ""

    first_ids = [item["conversationId"] for item in first_payload["items"]]
    second_ids = [item["conversationId"] for item in second_payload["items"]]
    assert not set(first_ids) & set(second_ids)


def test_conversation_query_q_matches_identity_fields_but_not_message_content(tmp_path, monkeypatch):
    conversations = [
        {
            "conversation_id": "session-alpha",
            "title": "接口重构",
            "session_kind": "main",
            "updated_at": "2026-05-18T10:00:00",
            "messages": [
                {"role": "user", "content": "深海磷虾迁徙观测日志", "timestamp": "2026-05-18T09:30:00"},
                {"role": "user", "content": "最终结论已归档", "timestamp": "2026-05-18T10:00:00"},
            ],
        },
        {
            "conversation_id": "session-beta",
            "title": "日常记录",
            "agent_id": "agent-beta",
            "agentId": "agent-beta",
            "session_kind": "main",
            "updated_at": "2026-05-18T11:00:00",
            "messages": [{"role": "user", "content": "alpha", "timestamp": "2026-05-18T11:00:00"}],
        },
    ]
    _seed_chat_state(tmp_path, conversations=conversations)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-beta",
                    "displayName": "Beta 助手",
                    "status": "active",
                    "directSessionId": "session-beta",
                }
            ]
        }
    )

    title_hit = client.get("/api/conversations?q=接口").json()
    assert [item["conversationId"] for item in title_hit["items"]] == ["session-alpha"]

    summary_or_identity_hit = client.get("/api/conversations?q=beta").json()
    assert {item["conversationId"] for item in summary_or_identity_hit["items"]} == {"session-beta"}

    agent_name_hit = client.get("/api/conversations?q=Beta%20%E5%8A%A9%E6%89%8B").json()
    assert {item["conversationId"] for item in agent_name_hit["items"]} == {"session-beta"}

    # The last-message preview (taskSummary) is searchable...
    preview_hit = client.get("/api/conversations?q=%E6%9C%80%E7%BB%88%E7%BB%93%E8%AE%BA").json()
    assert {item["conversationId"] for item in preview_hit["items"]} == {"session-alpha"}

    # ...but q never scans the transcript: an earlier message body that is not
    # the title/summary/identity of any conversation stays invisible.
    transcript_only = client.get("/api/conversations?q=%E6%B7%B1%E6%B5%B7%E7%A3%B7%E8%99%BE%E8%BF%81%E5%BE%99").json()
    assert transcript_only["items"] == []
    assert transcript_only["totalEstimate"] == 0


def test_conversation_query_type_filter_narrows_to_group_rooms(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-direct",
                "title": "直会",
                "session_kind": "main",
                "updated_at": "2026-05-18T10:00:00",
                "messages": [{"role": "user", "content": "hi", "timestamp": "2026-05-18T10:00:00"}],
            }
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(chat_room_service, "PROJECT_ROOT", tmp_path)

    team_response = client.post("/api/teams", json={"name": "分页团队"})
    assert team_response.status_code in (200, 201), team_response.text

    rooms_page = client.get("/api/conversations?type=group_room")
    assert rooms_page.status_code == 200
    rooms_payload = rooms_page.json()
    assert rooms_payload["totalEstimate"] == 1
    assert [item["type"] for item in rooms_payload["items"]] == ["group_room"]
    assert rooms_payload["filters"]["type"] == "group_room"

    direct_page = client.get("/api/conversations?type=direct_agent")
    assert direct_page.status_code == 200
    assert {item["type"] for item in direct_page.json()["items"]} == {"direct_agent"}


def test_session_query_team_filter_scopes_to_team_roster(tmp_path, monkeypatch):
    conversations = [
        {
            "conversation_id": "session-team",
            "title": "团队会话",
            "agent_id": "agent-in-team",
            "agentId": "agent-in-team",
            "session_kind": "main",
            "updated_at": "2026-05-18T10:00:00",
            "messages": [{"role": "user", "content": "team", "timestamp": "2026-05-18T10:00:00"}],
        },
        {
            "conversation_id": "session-solo",
            "title": "独立会话",
            "agent_id": "agent-solo",
            "agentId": "agent-solo",
            "session_kind": "main",
            "updated_at": "2026-05-18T11:00:00",
            "messages": [{"role": "user", "content": "solo", "timestamp": "2026-05-18T11:00:00"}],
        },
    ]
    _seed_chat_state(tmp_path, conversations=conversations)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-in-team",
                    "displayName": "Team Member",
                    "status": "active",
                    "directSessionId": "session-team",
                    # A personal agent tagged with metadata.teamId: team
                    # membership the way the Agent directory records it, while
                    # the session stays user-visible in the global index.
                    "metadata": {"teamId": "team-1", "conversationIndexKind": "personal_agent"},
                },
                {
                    "agentId": "agent-solo",
                    "displayName": "Solo Agent",
                    "status": "active",
                    "directSessionId": "session-solo",
                    "metadata": {"conversationIndexKind": "personal_agent"},
                },
            ]
        }
    )

    team_page = client.get("/api/sessions/query?teamId=team-1")
    assert team_page.status_code == 200
    team_payload = team_page.json()
    assert [item["id"] for item in team_payload["items"]] == ["session-team"]
    assert team_payload["filters"]["teamId"] == "team-1"

    unknown_team = client.get("/api/sessions/query?teamId=team-missing")
    assert unknown_team.status_code == 200
    assert unknown_team.json()["items"] == []
    assert unknown_team.json()["totalEstimate"] == 0

    intersection = client.get("/api/sessions/query?teamId=team-1&agentId=agent-solo")
    assert intersection.status_code == 200
    assert intersection.json()["items"] == []

    roster_page = client.get("/api/sessions/query?teamId=team-1&q=团队")
    assert roster_page.status_code == 200
    assert [item["id"] for item in roster_page.json()["items"]] == ["session-team"]


def test_team_agent_session_summary_exposes_agent_owned_team_identity(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-team-history",
                "title": "历史资料整理",
                "agent_id": "agent-team-history",
                "agentId": "agent-team-history",
                "conversation_index_kind": "team_agent",
                "conversationIndexKind": "team_agent",
                "updated_at": "2026-06-29T12:00:00Z",
                "messages": [{"role": "user", "content": "继续", "timestamp": "2026-06-29T12:00:00Z"}],
            }
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-team-history",
                    "agentCode": "A016",
                    "displayName": "历史资料整理",
                    "kind": "persistent",
                    "status": "active",
                    "directSessionId": "session-team-history",
                    "roleKey": "source_finder",
                    "metadata": {
                        "conversationIndexKind": "team_agent",
                        "conversationIndexVisibility": "team_private",
                        "challengeCupTeamId": "research-team",
                        "challengeCupTeamRole": "source_finder",
                    },
                }
            ]
        }
    )
    team_service._save_index(
        {
            "schemaVersion": team_service.SCHEMA_VERSION,
            "updatedAt": "2026-06-29T12:00:00Z",
            "teams": [
                {
                    "teamId": "research-team",
                    "name": "挑战杯ai科研团队",
                    "status": "active",
                    "teamKind": "research",
                    "teamSource": "research_organization",
                    "members": [],
                    "linkedChatRoomId": "",
                }
            ],
        }
    )

    listed = {item["id"]: item for item in session_service.list_sessions(include_hidden_internal=True)}

    assert listed["session-team-history"]["conversationIndexKind"] == "team_agent"
    assert listed["session-team-history"]["conversationIndexVisibility"] == "team_private"
    assert listed["session-team-history"]["teamId"] == "research-team"


def test_directory_only_team_agent_session_summary_keeps_team_identity(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, conversations=[])
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-directory-team",
                    "agentCode": "A028",
                    "displayName": "候选图谱",
                    "kind": "persistent",
                    "status": "active",
                    "directSessionId": "session-directory-team",
                    "roleKey": "knowledge_expansion_candidate_graph",
                    "metadata": {
                        "conversationIndexKind": "team_agent",
                        "conversationIndexVisibility": "team_private",
                        "knowledgeExpansionTeamId": "knowledge-expansion-team",
                        "knowledgeExpansionTeamRole": "candidate_graph",
                        "knowledgeExpansionTeamRoleKey": "knowledge_expansion_candidate_graph",
                    },
                }
            ]
        }
    )
    team_service._save_index(
        {
            "schemaVersion": team_service.SCHEMA_VERSION,
            "updatedAt": "2026-06-29T12:00:00Z",
            "teams": [
                {
                    "teamId": "knowledge-expansion-team",
                    "name": "知识库内容扩充团队",
                    "status": "active",
                    "teamKind": "research",
                    "teamSource": "knowledge_expansion",
                    "members": [],
                    "linkedChatRoomId": "",
                }
            ],
        }
    )

    listed = {item["id"]: item for item in session_service.list_sessions(include_hidden_internal=True)}

    assert listed["session-directory-team"]["conversationIndexKind"] == "team_agent"
    assert listed["session-directory-team"]["conversationIndexVisibility"] == "team_private"
    assert listed["session-directory-team"]["teamId"] == "knowledge-expansion-team"


def test_session_query_default_page_skips_per_item_filtering(tmp_path, monkeypatch):
    conversations = [
        {
            "conversation_id": "session-alpha",
            "title": "Alpha",
            "agent_id": "agent-a",
            "updated_at": "2026-05-18T12:00:00",
            "messages": [{"role": "user", "content": "alpha", "timestamp": "2026-05-18T12:00:00"}],
        },
        {
            "conversation_id": "session-beta",
            "title": "Beta",
            "agent_id": "agent-b",
            "updated_at": "2026-05-18T11:00:00",
            "messages": [{"role": "user", "content": "beta", "timestamp": "2026-05-18T11:00:00"}],
        },
    ]
    _seed_chat_state(tmp_path, conversations=conversations)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {"agentId": "agent-a", "displayName": "Agent Alpha", "status": "active", "directSessionId": "session-alpha"},
                {"agentId": "agent-b", "displayName": "Agent Beta", "status": "active", "directSessionId": "session-beta"},
            ]
        }
    )

    def fail_match(*args, **kwargs):
        raise AssertionError("default session query should slice the existing sorted index")

    monkeypatch.setattr(session_service, "_session_query_matches", fail_match)

    response = client.get("/api/sessions/query?limit=1")

    assert response.status_code == 200
    payload = response.json()
    assert [item["id"] for item in payload["items"]] == ["session-alpha"]
    assert payload["nextCursor"] == "1"
    assert payload["totalEstimate"] == 2


def test_session_query_reuses_warm_session_list_cache(tmp_path, monkeypatch):
    conversations = [
        {
            "conversation_id": "session-alpha",
            "title": "Alpha",
            "agent_id": "agent-a",
            "updated_at": "2026-05-18T12:00:00",
            "messages": [{"role": "user", "content": "alpha", "timestamp": "2026-05-18T12:00:00"}],
        },
        {
            "conversation_id": "session-beta",
            "title": "Beta",
            "agent_id": "agent-b",
            "updated_at": "2026-05-18T11:00:00",
            "messages": [{"role": "user", "content": "beta", "timestamp": "2026-05-18T11:00:00"}],
        },
    ]
    _seed_chat_state(tmp_path, conversations=conversations)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {"agentId": "agent-a", "displayName": "Agent Alpha", "status": "active", "directSessionId": "session-alpha"},
                {"agentId": "agent-b", "displayName": "Agent Beta", "status": "active", "directSessionId": "session-beta"},
            ]
        }
    )

    warmed = session_service.list_sessions()
    assert [item["id"] for item in warmed] == ["session-alpha", "session-beta"]

    def fail_list_sessions(*args, **kwargs):
        raise AssertionError("warm default session query should reuse the session list cache")

    monkeypatch.setattr(session_service, "list_sessions", fail_list_sessions)

    response = client.get("/api/sessions/query?limit=1")

    assert response.status_code == 200
    payload = response.json()
    assert [item["id"] for item in payload["items"]] == ["session-alpha"]
    assert payload["nextCursor"] == "1"
    assert payload["totalEstimate"] == 2


def test_agent_directory_internal_direct_session_stub_hidden_from_user_index(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, conversations=[])
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)

    internal_agent = agent_directory_service.create_agent_instance(
        display_name="AI 搜索内部 Agent",
        primary_mode="research",
        role_key="signal_quality_gate",
        prompt_template_id="prompt-chat-default",
        direct_session_id="session-ai-internal",
        created_by="ai_search_team",
        metadata={"conversationIndexKind": "hidden"},
    )
    organization_agent = agent_directory_service.create_agent_instance(
        display_name="组织规划 Agent",
        primary_mode="research",
        role_key="research_organization_advisor",
        prompt_template_id="prompt-chat-default",
        direct_session_id="session-organization-internal",
        created_by="research_organization",
        metadata={"conversationIndexKind": "hidden"},
    )
    visible_agent = agent_directory_service.create_agent_instance(
        display_name="能力管家 Agent",
        primary_mode="research",
        role_key="research_capability_steward",
        prompt_template_id="prompt-chat-default",
        direct_session_id="session-visible-recovery",
        created_by="session_repair",
    )

    listed_ids = {item["id"] for item in session_service.list_sessions()}

    assert "session-ai-internal" not in listed_ids
    assert "session-organization-internal" not in listed_ids
    assert "session-visible-recovery" in listed_ids
    assert visible_agent["agentId"]
    visible_detail = session_service.get_session_detail("session-visible-recovery")
    assert visible_detail["conversationIndexKind"] == "invalid"
    assert "session_repair_missing_conversation_index_kind" in visible_detail["conversationIndexErrors"]

    detail = session_service.get_session_detail("session-ai-internal")

    assert detail["agentId"] == internal_agent["agentId"]
    assert detail["hiddenFromIndex"] is True
    assert "session-ai-internal" not in {item["id"] for item in session_service.list_sessions()}
    organization_detail = session_service.get_session_detail("session-organization-internal")
    assert organization_detail["agentId"] == organization_agent["agentId"]
    assert organization_detail["hiddenFromIndex"] is True


def test_agent_directory_system_team_member_without_index_kind_is_invalid_and_listed(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, conversations=[])
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)

    team_agent = agent_directory_service.create_agent_instance(
        display_name="挑战杯数据发现",
        primary_mode="research",
        role_key="source_finder",
        prompt_template_id="prompt-chat-default",
        direct_session_id="session-team-member",
        created_by="user",
    )
    team_service._save_index(
        {
            "schemaVersion": team_service.SCHEMA_VERSION,
            "updatedAt": "2026-05-18T12:00:00Z",
            "teams": [
                {
                    "teamId": "challenge-cup-ai-research",
                    "name": "挑战杯ai科研团队",
                    "purpose": "挑战杯科研协作",
                    "status": "active",
                    "teamKind": "research",
                    "teamSource": "research_organization",
                    "members": [{"agentId": team_agent["agentId"], "role": "数据发现"}],
                    "linkedChatRoomId": "",
                }
            ],
        }
    )

    assert team_agent["conversationIndexKind"] == "invalid"
    assert "missing_conversation_index_kind" in team_agent["conversationIndexErrors"]
    assert "team_agent_missing_conversation_index_kind" not in team_agent["conversationIndexErrors"]
    listed = {item["id"]: item for item in session_service.list_sessions()}
    assert "session-team-member" in listed
    assert listed["session-team-member"]["conversationIndexKind"] == "invalid"

    detail = session_service.get_session_detail("session-team-member")

    assert detail["agentId"] == team_agent["agentId"]
    assert detail["hiddenFromIndex"] is False
    assert detail["conversationIndexKind"] == "invalid"
    # Detail classification currently surfaces the base missing-kind error; keep list/detail consistent.
    assert "missing_conversation_index_kind" in detail["conversationIndexErrors"]


def test_user_visible_agent_direct_session_with_stale_hidden_flag_is_invalid_without_repair(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-user-visible",
                "title": "资料入库",
                "agent_id": "agent-visible",
                "agentId": "agent-visible",
                "hidden_from_index": True,
                "hiddenFromIndex": True,
                "session_kind": "main",
                "updated_at": "2026-05-18T12:00:00",
                "messages": [],
            }
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-visible",
                    "agentCode": "A001",
                    "displayName": "资料入库",
                    "status": "active",
                    "directSessionId": "session-user-visible",
                    "primaryMode": "research",
                    "roleKey": "knowledge_steward",
                    "promptTemplateId": "prompt-chat-default",
                    "metadata": {
                        "conversationIndexVisibility": (
                            agent_directory_service.CONVERSATION_INDEX_VISIBILITY_USER_VISIBLE
                        ),
                        "showInSessionIndex": True,
                        "directSessionVisibility": "active_session",
                    },
                }
            ]
        }
    )

    listed_ids = {item["id"] for item in session_service.list_sessions()}
    detail = session_service.get_session_detail("session-user-visible")

    assert "session-user-visible" in listed_ids
    assert detail["agentId"] == "agent-visible"
    assert detail["hiddenFromIndex"] is False
    assert detail["conversationIndexKind"] == "invalid"
    assert "missing_conversation_index_kind" in detail["conversationIndexErrors"]
    payload = load_chat_state(tmp_path)
    stored = session_service._find_conversation_entry(payload, "session-user-visible")
    assert stored is not None
    assert stored["hidden_from_index"] is True
    assert stored["hiddenFromIndex"] is True


def test_session_repair_direct_agent_without_index_kind_is_invalid_and_listed(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-repaired",
                "title": "真实会话",
                "agent_id": "agent-repaired",
                "agentId": "agent-repaired",
                "session_kind": "main",
                "updated_at": "2026-05-18T12:00:00",
                "messages": [],
            }
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-repaired",
                    "agentCode": "A001",
                    "displayName": "周南栀",
                    "status": "active",
                    "directSessionId": "session-repaired",
                    "primaryMode": "chat",
                    "roleKey": "",
                    "promptTemplateId": "prompt-chat-default",
                    "createdBy": "session_repair",
                    "metadata": {
                        "functionalDisplayName": "真实会话",
                        "directSessionVisibility": "active_session",
                    },
                }
            ]
        }
    )

    listed = {item["id"]: item for item in session_service.list_sessions()}
    detail = session_service.get_session_detail("session-repaired")

    assert "session-repaired" in listed
    assert listed["session-repaired"]["conversationIndexKind"] == "invalid"
    assert "missing_conversation_index_kind" in listed["session-repaired"]["conversationIndexErrors"]
    assert "session_repair_missing_conversation_index_kind" in listed["session-repaired"]["conversationIndexErrors"]
    assert detail["conversationIndexKind"] == "invalid"
    assert detail["hiddenFromIndex"] is False


def test_repair_conversation_index_records_migrates_legacy_direct_agent_sessions(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-team-private",
                "title": "挑战杯资料发现",
                "agent_id": "agent-team-private",
                "agentId": "agent-team-private",
                "session_kind": "main",
                "updated_at": "2026-05-18T12:00:00",
                "conversation_index_kind": "invalid",
                "conversationIndexKind": "invalid",
                "messages": [],
            },
            {
                "conversation_id": "session-repaired",
                "title": "真实会话",
                "agent_id": "agent-repaired",
                "agentId": "agent-repaired",
                "session_kind": "main",
                "updated_at": "2026-05-18T12:00:00",
                "messages": [],
            },
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-team-private",
                    "agentCode": "A001",
                    "displayName": "挑战杯资料发现",
                    "status": "active",
                    "directSessionId": "session-team-private",
                    "primaryMode": "research",
                    "roleKey": "source_finder",
                    "promptTemplateId": "prompt-chat-default",
                    "createdBy": "challenge_cup_team",
                    "metadata": {
                        "conversationIndexVisibility": (
                            agent_directory_service.CONVERSATION_INDEX_VISIBILITY_TEAM_PRIVATE
                        ),
                        "challengeCupTeamId": "research-team",
                        "challengeCupTeamRole": "source_finder",
                        "directSessionVisibility": "active_session",
                    },
                },
                {
                    "agentId": "agent-repaired",
                    "agentCode": "A002",
                    "displayName": "周南栀",
                    "status": "active",
                    "directSessionId": "session-repaired",
                    "primaryMode": "chat",
                    "roleKey": "",
                    "promptTemplateId": "prompt-chat-default",
                    "createdBy": "session_repair",
                    "metadata": {"directSessionVisibility": "active_session"},
                },
                {
                    "agentId": "agent-internal",
                    "agentCode": "A003",
                    "displayName": "内部恢复 Agent",
                    "status": "active",
                    "directSessionId": "session-internal",
                    "primaryMode": "research",
                    "roleKey": "research_organization_advisor",
                    "promptTemplateId": "prompt-chat-default",
                    "createdBy": "research_organization",
                    "metadata": {},
                },
            ]
        }
    )
    team_service._save_index(
        {
            "schemaVersion": team_service.SCHEMA_VERSION,
            "updatedAt": "2026-05-18T12:00:00Z",
            "teams": [
                {
                    "teamId": "research-team",
                    "name": "挑战杯ai科研团队",
                    "status": "active",
                    "teamKind": "research",
                    "teamSource": "research_organization",
                    "members": [{"agentId": "agent-team-private", "role": "source_finder"}],
                    "linkedChatRoomId": "",
                }
            ],
        }
    )
    assert {item["id"]: item for item in session_service.list_sessions()}["session-team-private"][
        "conversationIndexKind"
    ] == "invalid"

    result = session_service.repair_conversation_index_records()

    assert result["changed"] is True
    assert result["conversationCount"] == 2
    assert result["agentCount"] == 3
    listed = {item["id"]: item for item in session_service.list_sessions()}
    team_detail = session_service.get_session_detail("session-team-private")
    assert team_detail["conversationIndexKind"] == (
        agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT
    )
    assert "session-team-private" not in listed
    assert listed["session-repaired"]["conversationIndexKind"] == (
        agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT
    )
    assert "session-internal" not in listed
    payload = load_chat_state(tmp_path)
    stored_by_id = {item["conversation_id"]: item for item in payload["conversations"]}
    assert stored_by_id["session-team-private"]["conversationIndexKind"] == (
        agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT
    )
    assert stored_by_id["session-repaired"]["conversationIndexKind"] == (
        agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT
    )
    stored_agents = {item["agentId"]: item for item in agent_directory_service.load_state()["agents"]}
    assert stored_agents["agent-team-private"]["metadata"]["conversationIndexKind"] == (
        agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT
    )
    assert stored_agents["agent-repaired"]["metadata"]["conversationIndexKind"] == (
        agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT
    )
    assert stored_agents["agent-internal"]["metadata"]["conversationIndexKind"] == (
        agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN
    )


def test_repair_conversation_index_records_rewrites_wrong_post_reset_agent_kinds(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-ai-search",
                "title": "AI 搜索范围负责人",
                "agent_id": "agent-ai-search",
                "agentId": "agent-ai-search",
                "session_kind": "main",
                "updated_at": "2026-06-28T16:24:00",
                "conversation_index_kind": "user_chat",
                "conversationIndexKind": "user_chat",
                "messages": [],
            },
            {
                "conversation_id": "session-self-evolution",
                "title": "自进化执行器",
                "agent_id": "agent-self-evolution",
                "agentId": "agent-self-evolution",
                "session_kind": "main",
                "updated_at": "2026-06-28T16:24:00",
                "conversation_index_kind": "user_chat",
                "conversationIndexKind": "user_chat",
                "messages": [],
            },
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-ai-search",
                    "agentCode": "A010",
                    "displayName": "AI 搜索范围负责人",
                    "status": "active",
                    "directSessionId": "session-ai-search",
                    "primaryMode": "research",
                    "roleKey": "ai_search_scope_lead",
                    "promptTemplateId": "prompt-chat-default",
                    "createdBy": "ai_search_team",
                    "metadata": {
                        "aiSearchRole": "ai_search_scope_lead",
                        "directSessionVisibility": "active_session",
                    },
                },
                {
                    "agentId": "agent-self-evolution",
                    "agentCode": "A011",
                    "displayName": "自进化执行器",
                    "status": "active",
                    "directSessionId": "session-self-evolution",
                    "primaryMode": "self_evolution",
                    "roleKey": "executor",
                    "promptTemplateId": "prompt-self-evolution-executor",
                    "createdBy": "self_evolution",
                    "metadata": {
                        "selfEvolutionRole": "executor",
                        "directSessionVisibility": "active_session",
                    },
                },
            ]
        }
    )
    team_service._save_index(
        {
            "schemaVersion": team_service.SCHEMA_VERSION,
            "updatedAt": "2026-06-28T16:24:00Z",
            "teams": [
                {
                    "teamId": team_service.AI_SEARCH_TEAM_ID,
                    "name": team_service.AI_SEARCH_TEAM_DISPLAY_NAME,
                    "status": "active",
                    "teamKind": "ai_search",
                    "teamSource": "ai_search",
                    "members": [{"agentId": "agent-ai-search", "role": "ai_search_scope_lead"}],
                    "linkedChatRoomId": "",
                }
            ],
        }
    )

    stored_before = {item["conversation_id"]: item for item in load_chat_state(tmp_path)["conversations"]}
    assert stored_before["session-ai-search"]["conversationIndexKind"] == "user_chat"
    assert stored_before["session-self-evolution"]["conversationIndexKind"] == "user_chat"

    result = session_service.repair_conversation_index_records()

    assert result["changed"] is True
    assert result["conversationCount"] == 2
    assert result["agentCount"] == 2
    listed_after = {item["id"]: item for item in session_service.list_sessions()}
    assert "session-ai-search" not in listed_after
    assert "session-self-evolution" not in listed_after
    ai_detail = session_service.get_session_detail("session-ai-search")
    self_detail = session_service.get_session_detail("session-self-evolution")
    assert ai_detail["conversationIndexKind"] == agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT
    assert self_detail["conversationIndexKind"] == agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN
    payload = load_chat_state(tmp_path)
    stored_by_id = {item["conversation_id"]: item for item in payload["conversations"]}
    assert stored_by_id["session-ai-search"]["conversationIndexKind"] == (
        agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT
    )
    assert stored_by_id["session-self-evolution"]["conversationIndexKind"] == (
        agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN
    )
    stored_agents = {item["agentId"]: item for item in agent_directory_service.load_state()["agents"]}
    assert stored_agents["agent-ai-search"]["metadata"]["conversationIndexKind"] == (
        agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT
    )
    assert stored_agents["agent-ai-search"]["metadata"]["teamId"] == team_service.AI_SEARCH_TEAM_ID
    assert stored_agents["agent-self-evolution"]["metadata"]["conversationIndexKind"] == (
        agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN
    )


def test_team_private_agent_summary_stays_out_of_user_session_index():
    summary = {
        "id": "session-team-private",
        "agentId": "agent-team-private",
        "agentMissing": False,
        "hiddenFromIndex": False,
        "sessionKind": "main",
        "conversationIndexKind": agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT,
        "conversationIndexVisibility": agent_directory_service.CONVERSATION_INDEX_VISIBILITY_TEAM_PRIVATE,
    }

    assert session_service._session_agent_visible_in_indexes(summary) is False


def test_hidden_user_chat_summary_stays_out_of_user_session_index():
    summary = {
        "id": "session-user-hidden",
        "agentId": "agent-user-hidden",
        "agentMissing": False,
        "hiddenFromIndex": False,
        "sessionKind": "main",
        "conversationIndexKind": agent_directory_service.CONVERSATION_INDEX_KIND_USER_CHAT,
        "conversationIndexVisibility": agent_directory_service.CONVERSATION_INDEX_VISIBILITY_HIDDEN,
    }

    assert session_service._session_agent_visible_in_indexes(summary) is False


def test_ensure_agent_for_session_persists_personal_index_kind_for_session_repair(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, conversations=[])
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)

    agent = agent_directory_service.ensure_agent_for_session(
        "session-new-repair",
        display_name="恢复会话",
        created_by="session_repair",
    )

    assert agent["conversationIndexKind"] == agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT
    stored = agent_directory_service.get_agent(agent["agentId"])
    assert stored["metadata"]["conversationIndexKind"] == (
        agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT
    )


def test_legacy_team_private_agent_direct_session_without_index_kind_is_invalid_and_listed(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-team-private",
                "title": "挑战杯资料发现",
                "agent_id": "agent-team-private",
                "agentId": "agent-team-private",
                "hidden_from_index": False,
                "hiddenFromIndex": False,
                "session_kind": "main",
                "updated_at": "2026-05-18T12:00:00",
                "messages": [],
            }
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-team-private",
                    "agentCode": "A001",
                    "displayName": "挑战杯资料发现",
                    "status": "active",
                    "directSessionId": "session-team-private",
                    "primaryMode": "research",
                    "roleKey": "source_finder",
                    "promptTemplateId": "prompt-chat-default",
                    "createdBy": "challenge_cup_team",
                    "metadata": {
                        "conversationIndexVisibility": (
                            agent_directory_service.CONVERSATION_INDEX_VISIBILITY_TEAM_PRIVATE
                        ),
                        "challengeCupTeamId": "research-team",
                        "challengeCupTeamRole": "source_finder",
                        "showInSessionIndex": True,
                        "directSessionVisibility": "active_session",
                    },
                }
            ]
        }
    )

    listed = {item["id"]: item for item in session_service.list_sessions()}
    detail = session_service.get_session_detail("session-team-private")

    assert "session-team-private" in listed
    assert listed["session-team-private"]["conversationIndexKind"] == "invalid"
    assert detail["agentId"] == "agent-team-private"
    assert detail["hiddenFromIndex"] is False
    assert detail["conversationIndexKind"] == "invalid"
    assert "missing_conversation_index_kind" in detail["conversationIndexErrors"]
    assert "team_agent_missing_conversation_index_kind" in detail["conversationIndexErrors"]


def test_persisted_empty_system_team_member_without_index_kind_is_invalid_and_listed(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-team-persisted",
                "title": "挑战杯数据发现",
                "agent_id": "agent-team",
                "agentId": "agent-team",
                "session_kind": "main",
                "updated_at": "2026-05-18T12:00:00",
                "messages": [],
            },
            {
                "conversation_id": "session-user-empty",
                "title": "用户新会话",
                "agent_id": "agent-user",
                "agentId": "agent-user",
                "session_kind": "main",
                "conversation_index_kind": "user_chat",
                "conversationIndexKind": "user_chat",
                "updated_at": "2026-05-18T12:01:00",
                "messages": [],
            },
            {
                "conversation_id": "session-research-history",
                "title": "论文阅读 Agent",
                "agent_id": "agent-research",
                "agentId": "agent-research",
                "session_kind": "main",
                "conversation_index_kind": "personal_agent",
                "conversationIndexKind": "personal_agent",
                "updated_at": "2026-05-18T12:02:00",
                "messages": [{"role": "user", "content": "继续读论文", "timestamp": "2026-05-18T12:02:00"}],
            },
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-team",
                    "displayName": "挑战杯数据发现",
                    "status": "active",
                    "directSessionId": "session-team-persisted",
                    "createdBy": "user",
                },
                {
                    "agentId": "agent-user",
                    "displayName": "用户新会话",
                    "status": "active",
                    "directSessionId": "session-user-empty",
                    "createdBy": "user",
                },
                {
                    "agentId": "agent-research",
                    "displayName": "论文阅读 Agent",
                    "status": "active",
                    "directSessionId": "session-research-history",
                    "createdBy": "research_agent_pool",
                },
            ]
        }
    )
    team_service._save_index(
        {
            "schemaVersion": team_service.SCHEMA_VERSION,
            "updatedAt": "2026-05-18T12:00:00Z",
            "teams": [
                {
                    "teamId": "challenge-cup-ai-research",
                    "name": "挑战杯ai科研团队",
                    "status": "active",
                    "teamKind": "research",
                    "teamSource": "research_organization",
                    "members": [{"agentId": "agent-team", "role": "数据发现"}],
                    "linkedChatRoomId": "",
                }
            ],
        }
    )

    listed = {item["id"]: item for item in session_service.list_sessions()}

    assert "session-team-persisted" in listed
    assert listed["session-team-persisted"]["conversationIndexKind"] == "invalid"
    assert "missing_conversation_index_kind" in listed["session-team-persisted"]["conversationIndexErrors"]
    assert "session-user-empty" in listed
    assert listed["session-user-empty"]["conversationIndexKind"] == "user_chat"
    assert "session-research-history" in listed
    assert listed["session-research-history"]["conversationIndexKind"] == "personal_agent"


def test_session_summary_prefers_real_conversation_title_over_generated_agent_name(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-paper",
                "title": "论文阅读 Agent",
                "agent_id": "agent-paper",
                "agentId": "agent-paper",
                "updated_at": "2026-05-18T12:00:00",
                "messages": [{"role": "user", "content": "继续读论文", "timestamp": "2026-05-18T11:55:00"}],
            }
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-paper",
                    "agentCode": "A030",
                    "displayName": "周云舒",
                    "directSessionId": "session-paper",
                    "primaryMode": "chat",
                    "roleKey": "chat-default",
                    "promptTemplateId": "prompt-chat-default",
                    "workspacePath": "workspace/agents/agent-paper",
                    "status": "active",
                }
            ]
        }
    )

    response = client.get("/api/sessions")

    assert response.status_code == 200
    session = response.json()[0]
    assert session["id"] == "session-paper"
    assert session["title"] == "论文阅读 Agent"
    assert session["taskTitle"] == "论文阅读 Agent"
    assert session["agentDisplayName"] == "周云舒"


def _patch_supervised_session_model_choice(monkeypatch, *, provider_id: str) -> None:
    # These tests supply a synthetic model and exercise Session/workspace routing,
    # so they must not synchronize credentials from the operator's host profile.
    monkeypatch.setattr(session_service, "sync_llm_key_env_from_persisted_user_env", lambda **_kwargs: {"ok": True})
    monkeypatch.setattr(
        session_service,
        "_session_llm_model_choices",
        lambda: [
            {
                "modelId": "model-a",
                "modelRef": "model-a",
                "providerId": provider_id,
                "provider": provider_id,
                "model": "model-a",
                "label": "Supervised test model",
                "context_window": 200000,
                "reasoningEffortValues": [],
                "reasoningEffortOptions": [],
                "defaultReasoningEffort": "",
            }
        ],
    )

def test_supervised_agent_session_is_hidden_and_preserves_prompt_with_mental_override(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, conversations=[])
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    cfg = runtime_service.get_config().model_copy(deep=True)
    primary_profile = cfg.llm.get_profile(role="primary")
    cfg.llm.model_library["model-a"] = {
        "provider_id": primary_profile.provider_id,
        "model": "model-a",
        "label": "Supervised test model",
        "context_window": 200000,
    }
    monkeypatch.setattr(session_service, "get_config", lambda: cfg)
    _patch_supervised_session_model_choice(monkeypatch, provider_id=primary_profile.provider_id)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-supervised",
                    "displayName": "Supervised Agent",
                    "status": "active",
                    "directSessionId": "",
                    "primaryMode": "supervised_evolution",
                    "roleKey": "baseline",
                    "toolPolicyId": "tool-agent-supervised",
                    "toolPolicy": {
                        "policyId": "tool-agent-supervised",
                        "allowedTools": [],
                        "preferredTools": [],
                        "blockedTools": [],
                        "readScopes": [],
                        "writeScopes": [],
                        "allowedCommandKinds": [],
                        "blockedCommandPatterns": [],
                        "networkAccess": "none",
                        "mutationAccess": "none",
                        "maxCallsPerTurn": 0,
                        "perToolRules": {},
                    },
                    "memoryPolicyId": "memory-agent-supervised",
                    "memoryPolicy": {
                        "policyId": "memory-agent-supervised",
                        "readSharedGroups": [],
                        "writeSharedGroups": [],
                    },
                    "contextCompressionPolicy": {
                        "mode": "custom",
                        "enabled": True,
                    },
                    "metadata": {
                        "supervisedRole": "baseline",
                        "delegationPolicy": {"allowSubagents": False},
                        "supervisionPolicy": {"supervisionEnabled": False},
                    },
                    "llmBindings": {"dialogue": {"modelId": "model-a"}},
                    "configSchemaVersion": 2,
                    "configRevision": 1,
                    "configHash": "test-config-hash",
                    "permissionPreset": "request_approval",
                }
            ],
            "toolPolicies": {
                "tool-agent-supervised": {
                    "policyId": "tool-agent-supervised",
                    "allowedTools": [],
                    "preferredTools": [],
                    "blockedTools": [],
                    "readScopes": [],
                    "writeScopes": [],
                    "allowedCommandKinds": [],
                    "blockedCommandPatterns": [],
                    "networkAccess": "none",
                    "mutationAccess": "none",
                    "maxCallsPerTurn": 0,
                    "perToolRules": {},
                }
            },
        }
    )
    scheduled_contexts: list[dict] = []

    created_agent_kwargs: list[dict] = []

    class DummyAgent:
        def __init__(self, **kwargs):
            created_agent_kwargs.append(dict(kwargs))
            self.override = None
            self.seeded_history = []
            self.visible_tools = []

        def set_mental_model_enabled_override(self, enabled):
            self.override = enabled

        def seed_chat_history(self, messages):
            self.seeded_history = list(messages)

        def run_single_turn(self, initial_prompt=None):
            self.visible_tools = agent_directory_service.effective_visible_tool_names_for_current_agent(
                [
                    "open_evolution_transaction_tool",
                    "close_evolution_transaction_tool",
                    "python_lint_tool",
                    "trigger_self_restart_tool",
                ]
            )
            return {
                "status": "completed",
                "summary": f"seen: {initial_prompt}\nvisible: {', '.join(self.visible_tools)}",
                "raw_output": f"seen: {initial_prompt}\nvisible: {', '.join(self.visible_tools)}",
                "tool_call_count": 0,
                "tool_trace": [],
            }

    monkeypatch.setattr(session_service, "create_chat_agent", DummyAgent)
    monkeypatch.setattr(
        session_service,
        "_schedule_session_turn",
        lambda context: scheduled_contexts.append(dict(context)) or session_service._run_session_turn(context),
    )

    created = session_service.create_supervised_agent_session(
        agent_id="agent-supervised",
        title="hidden supervised case",
        metadata={"role": "baseline"},
    )
    session_id = created["id"]
    assert created["sessionKind"] == "supervised"
    assert created["hiddenFromIndex"] is True
    assert session_id not in {item["id"] for item in session_service.list_sessions()}
    assert (agent_directory_service.get_agent("agent-supervised") or {}).get("directSessionId") != session_id

    prompt = "\n".join(
        [
            "Run this Terminal-Bench-style local smoke case.",
            "- Case: tb2_fix_code_vulnerability",
            "- Docker image: alexgshaw/fix-code-vulnerability:20251031",
            "This is a Vibelution custom-harness run; preserve the prompt as the case input.",
            "Do not commit or publish changes.",
        ]
    )
    assert session_service._has_recent_image_attachment_reference(prompt) is True
    response = session_service.submit_session_message(
        session_id,
        prompt,
        mental_model_enabled=False,
        message_source="supervised_evolution",
    )

    assistant_text = _assistant_turn_text(response["messages"][-1])
    assert assistant_text.startswith(f"seen: {prompt}")
    assert "open_evolution_transaction_tool" in assistant_text
    assert "close_evolution_transaction_tool" in assistant_text
    assert "python_lint_tool" in assistant_text
    assert "trigger_self_restart_tool" not in assistant_text
    assert scheduled_contexts[-1]["user_message"] == prompt
    assert scheduled_contexts[-1]["user_message_source"] == "supervised_evolution"
    assert scheduled_contexts[-1]["mental_model_enabled"] is False
    assert scheduled_contexts[-1]["leases"] == ["supervised_evaluation_chat"]
    assert created_agent_kwargs[-1]["mode"] == "supervised_evolution"
    latest_user = [item for item in response["messages"] if item["role"] == "user"][-1]
    assert latest_user["content"] == prompt
    assert "resolvedRecentImageReference" not in (latest_user.get("metadata") or {})
    assert session_id not in {item["id"] for item in session_service.list_sessions()}
    assert (agent_directory_service.get_agent("agent-supervised") or {}).get("directSessionId") != session_id


def test_supervised_session_workspace_override_routes_tool_workspace_to_candidate_worktree(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, conversations=[])
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    candidate_path = tmp_path / "candidate-worktree"
    candidate_path.mkdir()
    cfg = runtime_service.get_config().model_copy(deep=True)
    primary_profile = cfg.llm.get_profile(role="primary")
    cfg.llm.model_library["model-a"] = {
        "provider_id": primary_profile.provider_id,
        "model": "model-a",
        "label": "Supervised test model",
        "context_window": 200000,
    }
    monkeypatch.setattr(session_service, "get_config", lambda: cfg)
    _patch_supervised_session_model_choice(monkeypatch, provider_id=primary_profile.provider_id)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-candidate",
                    "displayName": "Candidate Agent",
                    "status": "active",
                    "directSessionId": "",
                    "primaryMode": "supervised_evolution",
                    "roleKey": "candidate",
                    "toolPolicyId": "tool-agent-candidate",
                    "toolPolicy": {
                        "policyId": "tool-agent-candidate",
                        "allowedTools": [],
                        "preferredTools": [],
                        "blockedTools": [],
                        "readScopes": [],
                        "writeScopes": [],
                        "allowedCommandKinds": [],
                        "blockedCommandPatterns": [],
                        "networkAccess": "none",
                        "mutationAccess": "none",
                        "maxCallsPerTurn": 0,
                        "perToolRules": {},
                    },
                    "memoryPolicyId": "memory-agent-candidate",
                    "memoryPolicy": {
                        "policyId": "memory-agent-candidate",
                        "readSharedGroups": [],
                        "writeSharedGroups": [],
                    },
                    "contextCompressionPolicy": {
                        "mode": "custom",
                        "enabled": True,
                    },
                    "metadata": {
                        "supervisedRole": "candidate",
                        "delegationPolicy": {"allowSubagents": False},
                        "supervisionPolicy": {"supervisionEnabled": False},
                    },
                    "llmBindings": {"dialogue": {"modelId": "model-a"}},
                    "configSchemaVersion": 2,
                    "configRevision": 1,
                    "configHash": "test-candidate-config-hash",
                    "permissionPreset": "request_approval",
                }
            ],
            "toolPolicies": {
                "tool-agent-candidate": {
                    "policyId": "tool-agent-candidate",
                    "allowedTools": [],
                    "preferredTools": [],
                    "blockedTools": [],
                    "readScopes": [],
                    "writeScopes": [],
                    "allowedCommandKinds": [],
                    "blockedCommandPatterns": [],
                    "networkAccess": "none",
                    "mutationAccess": "none",
                    "maxCallsPerTurn": 0,
                    "perToolRules": {},
                }
            },
        }
    )
    captured_overrides: list[tuple[str, str]] = []
    captured_runtime_contexts: list[str] = []

    class DummyAgent:
        def set_mental_model_enabled_override(self, enabled):
            self.override = enabled

        def seed_chat_history(self, messages):
            self.seeded_history = list(messages)

        def seed_volatile_runtime_context(self, context_block):
            captured_runtime_contexts.append(str(context_block))

        def run_single_turn(self, initial_prompt=None):
            return {
                "status": "completed",
                "summary": f"seen: {initial_prompt}",
                "raw_output": f"seen: {initial_prompt}",
                "tool_call_count": 0,
                "tool_trace": [],
            }

    @contextmanager
    def capture_workspace_override(session_workspace, memory_workspace=None):
        captured_overrides.append((str(session_workspace), str(memory_workspace or "")))
        yield

    monkeypatch.setattr(session_service, "create_chat_agent", DummyAgent)
    monkeypatch.setattr(session_service, "_session_tool_workspace_override", capture_workspace_override)
    monkeypatch.setattr(
        session_service,
        "_schedule_session_turn",
        lambda context: session_service._run_session_turn(context),
    )

    created = session_service.create_supervised_agent_session(
        agent_id="agent-candidate",
        title="hidden supervised candidate",
        metadata={"role": "candidate", "workspaceOverride": str(candidate_path)},
    )
    response = session_service.submit_session_message(
        created["id"],
        "improve inside candidate worktree",
        mental_model_enabled=False,
        message_source="supervised_evolution",
    )

    assert _assistant_turn_text(response["messages"][-1]).startswith(
        "seen: improve inside candidate worktree"
    )
    assert captured_overrides
    tool_workspace, memory_workspace = captured_overrides[-1]
    assert Path(tool_workspace).resolve() == candidate_path.resolve()
    assert Path(memory_workspace).resolve() != candidate_path.resolve()
    assert captured_runtime_contexts
    supervised_context = "\n".join(captured_runtime_contexts)
    assert f"RepositoryRoot: {candidate_path.resolve()}" in supervised_context
    assert f"ToolWorkspace: {candidate_path.resolve()}" in supervised_context
    assert "AgentWorkspace is identity/private-memory only; do not use it as CLI cwd." in supervised_context


def test_self_observation_message_source_disables_tools(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, conversations=[])
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    cfg = runtime_service.get_config().model_copy(deep=True)
    primary_profile = cfg.llm.get_profile(role="primary")
    cfg.llm.model_library["model-a"] = {
        "provider_id": primary_profile.provider_id,
        "model": "model-a",
        "label": "Observation test model",
        "context_window": 200000,
    }
    monkeypatch.setattr(session_service, "get_config", lambda: cfg)
    _patch_supervised_session_model_choice(monkeypatch, provider_id=primary_profile.provider_id)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-observation",
                    "displayName": "Observation Agent",
                    "status": "active",
                    "directSessionId": "",
                    "primaryMode": "self_evolution",
                    "roleKey": "executor",
                    "toolPolicyId": "tool-agent-observation",
                    "metadata": {"selfEvolutionRole": "executor"},
                    "llmBindings": {"dialogue": {"modelId": "model-a"}},
                }
            ],
            "toolPolicies": {
                "tool-agent-observation": {
                    "policyId": "tool-agent-observation",
                    "allowedTools": ["python_lint_tool"],
                    "preferredTools": [],
                    "blockedTools": [],
                    "readScopes": [],
                    "writeScopes": [],
                    "allowedCommandKinds": [],
                    "blockedCommandPatterns": [],
                    "networkAccess": "none",
                    "mutationAccess": "none",
                    "maxCallsPerTurn": 4,
                    "perToolRules": {},
                }
            },
        }
    )

    scheduled_contexts: list[dict] = []
    observed_turn_call: dict[str, object] = {}

    class DummyAgent:
        def set_mental_model_enabled_override(self, enabled):
            self.override = enabled

        def seed_chat_history(self, messages):
            self.seeded_history = list(messages)

    monkeypatch.setattr(session_service, "create_chat_agent", lambda **kwargs: DummyAgent())

    def fake_run_existing_agent_single_turn(
        agent,
        initial_prompt=None,
        attachments=None,
        disable_tools=False,
        **preparation_kwargs,
    ):
        observed_turn_call["initial_prompt"] = initial_prompt
        observed_turn_call["disable_tools"] = disable_tools
        observed_turn_call["attachment_count"] = len(list(attachments or []))
        return {
            "status": "completed",
            "summary": f"seen: {initial_prompt}",
            "raw_output": f"seen: {initial_prompt}",
            "tool_call_count": 0,
            "tool_trace": [],
        }

    monkeypatch.setattr(session_service, "run_existing_agent_single_turn", fake_run_existing_agent_single_turn)
    monkeypatch.setattr(
        session_service,
        "_schedule_session_turn",
        lambda context: scheduled_contexts.append(dict(context)) or session_service._run_session_turn(context),
    )

    created = session_service.create_supervised_agent_session(
        agent_id="agent-observation",
        title="hidden self observation case",
        metadata={"role": "executor"},
    )
    prompt = "你没有任何工具。只能观察规划，并明确写出无法验证项。"
    response = session_service.submit_session_message(
        created["id"],
        prompt,
        mental_model_enabled=False,
        message_source="self_observation",
        message_metadata={"runKind": "self_observation_run", "mode": "self_observation"},
    )

    assert _assistant_turn_text(response["messages"][-1]) == f"seen: {prompt}"
    assert scheduled_contexts[-1]["user_message"] == prompt
    assert scheduled_contexts[-1]["user_message_source"] == "self_observation"
    assert observed_turn_call["initial_prompt"] == prompt
    assert observed_turn_call["disable_tools"] is True
    assert observed_turn_call["attachment_count"] == 0


def test_self_observation_message_source_does_not_route_recent_image_reference(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, conversations=[])
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    cfg = runtime_service.get_config().model_copy(deep=True)
    primary_profile = cfg.llm.get_profile(role="primary")
    cfg.llm.model_library["model-a"] = {
        "provider_id": primary_profile.provider_id,
        "model": "model-a",
        "label": "Observation test model",
        "context_window": 200000,
    }
    monkeypatch.setattr(session_service, "get_config", lambda: cfg)
    _patch_supervised_session_model_choice(monkeypatch, provider_id=primary_profile.provider_id)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-observation",
                    "displayName": "Observation Agent",
                    "status": "active",
                    "directSessionId": "",
                    "primaryMode": "self_evolution",
                    "roleKey": "executor",
                    "toolPolicyId": "tool-agent-observation",
                    "metadata": {"selfEvolutionRole": "executor"},
                    "llmBindings": {"dialogue": {"modelId": "model-a"}},
                }
            ],
            "toolPolicies": {
                "tool-agent-observation": {
                    "policyId": "tool-agent-observation",
                    "allowedTools": ["python_lint_tool"],
                    "preferredTools": [],
                    "blockedTools": [],
                    "readScopes": [],
                    "writeScopes": [],
                    "allowedCommandKinds": [],
                    "blockedCommandPatterns": [],
                    "networkAccess": "none",
                    "mutationAccess": "none",
                    "maxCallsPerTurn": 4,
                    "perToolRules": {},
                }
            },
        }
    )

    scheduled_contexts: list[dict] = []
    observed_turn_call: dict[str, object] = {}

    class DummyAgent:
        def set_mental_model_enabled_override(self, enabled):
            self.override = enabled

        def seed_chat_history(self, messages):
            self.seeded_history = list(messages)

    monkeypatch.setattr(session_service, "create_chat_agent", lambda **kwargs: DummyAgent())

    def fake_run_existing_agent_single_turn(
        agent,
        initial_prompt=None,
        attachments=None,
        disable_tools=False,
        **preparation_kwargs,
    ):
        observed_turn_call["initial_prompt"] = initial_prompt
        observed_turn_call["disable_tools"] = disable_tools
        observed_turn_call["attachment_count"] = len(list(attachments or []))
        return {
            "status": "completed",
            "summary": f"seen: {initial_prompt}",
            "raw_output": f"seen: {initial_prompt}",
            "tool_call_count": 0,
            "tool_trace": [],
        }

    monkeypatch.setattr(session_service, "run_existing_agent_single_turn", fake_run_existing_agent_single_turn)
    monkeypatch.setattr(
        session_service,
        "_schedule_session_turn",
        lambda context: scheduled_contexts.append(dict(context)) or session_service._run_session_turn(context),
    )

    created = session_service.create_supervised_agent_session(
        agent_id="agent-observation",
        title="hidden self observation image case",
        metadata={"role": "executor"},
    )
    prompt = "请看上一张图片，并说明这张图片和image里的细节，但不要调用任何工具。"
    response = session_service.submit_session_message(
        created["id"],
        prompt,
        mental_model_enabled=False,
        message_source="self_observation",
        message_metadata={"runKind": "self_observation_run", "mode": "self_observation"},
    )

    assert _assistant_turn_text(response["messages"][-1]) == f"seen: {prompt}"
    assert scheduled_contexts[-1]["user_message"] == prompt
    assert scheduled_contexts[-1]["user_message_source"] == "self_observation"
    assert observed_turn_call["initial_prompt"] == prompt
    assert observed_turn_call["disable_tools"] is True
    assert observed_turn_call["attachment_count"] == 0
    latest_user = [item for item in response["messages"] if item["role"] == "user"][-1]
    assert latest_user["content"] == prompt
    assert "resolvedRecentImageReference" not in (latest_user.get("metadata") or {})


def test_session_query_does_not_pin_active_session_on_default_first_page(tmp_path, monkeypatch):
    conversations = []
    for index in range(60):
        session_id = f"session-{index:02d}"
        conversations.append(
            {
                "conversation_id": session_id,
                "title": f"Session {index:02d}",
                "updated_at": f"2026-05-18T14:{index:02d}:00",
                "messages": [{"role": "assistant", "content": f"Summary {index:02d}", "timestamp": "2026-05-18T14:00:00"}],
            }
        )
    conversations.append(
        {
            "conversation_id": "session-active",
            "title": "Active old session",
            "updated_at": "2026-05-18T09:00:00",
            "messages": [{"role": "assistant", "content": "Active summary", "timestamp": "2026-05-18T09:00:00"}],
        }
    )
    save_chat_state(
        tmp_path,
        {
            "version": 1,
            "active_conversation_id": "session-active",
            "updated_at": "2026-05-18T15:00:00",
            "conversations": conversations,
        },
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    response = client.get("/api/sessions/query?limit=10")

    assert response.status_code == 200
    payload = response.json()
    item_ids = [item["id"] for item in payload["items"]]
    assert item_ids[0] == "session-59"
    assert "session-active" not in item_ids
    assert payload["nextCursor"] == "10"


def test_session_summary_exposes_dialogue_model_id(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-live",
                "title": "真实会话",
                "agent_id": "agent-live",
                "agentId": "agent-live",
                "updated_at": "2026-05-18T12:00:00",
                "messages": [{"role": "user", "content": "继续前端开发", "timestamp": "2026-05-18T11:55:00"}],
            }
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    fake_agent = {
        "agentId": "agent-live",
        "agentCode": "A001",
        "displayName": "程听澜",
        "directSessionId": "session-live",
        "primaryMode": "chat",
        "roleKey": "chat-default",
        "promptTemplateId": "prompt-chat-default",
        "workspacePath": "workspace/agents/agent-live",
        "status": "active",
        "llmBindings": {"dialogue": {"modelId": "houmo_qwen3_30b_agent"}},
    }
    agent_directory_service.save_state({"agents": [fake_agent]})
    monkeypatch.setattr(session_service, "get_agent", lambda agent_id, **_kwargs: fake_agent if agent_id == "agent-live" else None)

    sessions_response = client.get("/api/sessions")
    detail_response = client.get("/api/sessions/session-live")

    assert sessions_response.status_code == 200
    assert detail_response.status_code == 200
    assert sessions_response.json()[0]["dialogueModelId"] == "houmo_qwen3_30b_agent"
    assert detail_response.json()["dialogueModelId"] == "houmo_qwen3_30b_agent"
def test_session_detail_marks_agent_direct_session_mismatch(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-legacy",
                "title": "旧直连会话",
                "agent_id": "agent-live",
                "agentId": "agent-live",
                "updated_at": "2026-05-18T12:00:00",
                "active_task": {
                    "task_id": "old-task",
                    "kind": "coding",
                    "status": "blocked",
                    "title": "旧任务",
                    "latest_summary": "旧会话残留任务",
                },
                "messages": [{"role": "user", "content": "旧消息", "timestamp": "2026-05-18T11:55:00"}],
            },
            {
                "conversation_id": "session-current",
                "title": "当前直连会话",
                "agent_id": "agent-live",
                "agentId": "agent-live",
                "updated_at": "2026-05-18T12:05:00",
                "messages": [{"role": "user", "content": "当前消息", "timestamp": "2026-05-18T12:05:00"}],
            },
        ],
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    fake_agent = {
        "agentId": "agent-live",
        "agentCode": "A001",
        "displayName": "程听澜",
        "directSessionId": "session-current",
        "primaryMode": "chat",
        "workspacePath": "workspace/agents/agent-live",
        "status": "active",
        "llmBindings": {"dialogue": {"modelId": "houmo_qwen3_30b_agent"}},
    }
    agent_directory_service.save_state({"agents": [fake_agent]})
    monkeypatch.setattr(session_service, "get_agent", lambda agent_id, **_kwargs: fake_agent if agent_id == "agent-live" else None)

    response = client.get("/api/sessions/session-legacy")

    assert response.status_code == 200
    payload = response.json()
    assert payload["agentDirectSessionMismatch"] is True
    assert payload["agentPrimaryDirectSessionId"] == "session-current"
    assert payload["activeTask"] is None
    assert agent_directory_service.get_agent("agent-live")["directSessionId"] == "session-current"


def test_agent_directory_detail_materialization_does_not_switch_active_session(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-active",
                "title": "唐望舒",
                "agent_id": "agent-active",
                "agentId": "agent-active",
                "updated_at": "2026-05-18T12:10:00",
                "messages": [{"role": "user", "content": "当前会话", "timestamp": "2026-05-18T12:10:00"}],
            }
        ],
    )
    state = load_chat_state(tmp_path)
    state["active_conversation_id"] = "session-active"
    save_chat_state(tmp_path, state)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-active",
                    "agentCode": "A001",
                    "displayName": "唐望舒",
                    "directSessionId": "session-active",
                    "primaryMode": "chat",
                    "workspacePath": "workspace/agents/agent-active",
                    "status": "active",
                },
                {
                    "agentId": "agent-knowledge-steward",
                    "agentCode": "A002",
                    "displayName": "资料入库",
                    "directSessionId": "agent-knowledge-steward-direct",
                    "primaryMode": "general",
                    "roleKey": "knowledge_steward",
                    "workspacePath": "workspace/agents/agent-knowledge-steward",
                    "status": "active",
                },
            ]
        }
    )

    response = client.get("/api/sessions/agent-knowledge-steward-direct")

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == "agent-knowledge-steward-direct"
    assert payload["agentId"] == "agent-knowledge-steward"
    persisted = load_chat_state(tmp_path)
    assert persisted["active_conversation_id"] == "session-active"
    listed_ids = [item["id"] for item in client.get("/api/sessions").json()]
    assert "session-active" in listed_ids


def test_session_select_switches_active_and_materializes_agent_directory_session(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-active",
                "title": "唐望舒",
                "agent_id": "agent-active",
                "agentId": "agent-active",
                "updated_at": "2026-05-18T12:10:00",
                "messages": [{"role": "user", "content": "当前会话", "timestamp": "2026-05-18T12:10:00"}],
            }
        ],
    )
    state = load_chat_state(tmp_path)
    state["active_conversation_id"] = "session-active"
    save_chat_state(tmp_path, state)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.save_state(
        {
            "agents": [
                {
                    "agentId": "agent-active",
                    "agentCode": "A001",
                    "displayName": "唐望舒",
                    "directSessionId": "session-active",
                    "primaryMode": "chat",
                    "workspacePath": "workspace/agents/agent-active",
                    "status": "active",
                },
                {
                    "agentId": "agent-knowledge-steward",
                    "agentCode": "A002",
                    "displayName": "资料入库",
                    "directSessionId": "agent-knowledge-steward-direct",
                    "primaryMode": "general",
                    "roleKey": "knowledge_steward",
                    "workspacePath": "workspace/agents/agent-knowledge-steward",
                    "status": "active",
                },
            ]
        }
    )

    response = client.post("/api/sessions/agent-knowledge-steward-direct/select")

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == "agent-knowledge-steward-direct"
    assert payload["agentId"] == "agent-knowledge-steward"
    persisted = load_chat_state(tmp_path)
    assert persisted["active_conversation_id"] == "agent-knowledge-steward-direct"
    listed_ids = [item["id"] for item in client.get("/api/sessions").json()]
    assert "agent-knowledge-steward-direct" in listed_ids


def test_session_detail_uses_targeted_conversation_read(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-older",
                "title": "旧会话",
                "updated_at": "2026-05-18T10:00:00",
                "messages": [{"role": "user", "content": "旧消息", "timestamp": "2026-05-18T10:00:00"}],
            },
            {
                "conversation_id": "session-live",
                "title": "真实会话",
                "updated_at": "2026-05-18T12:00:00",
                "messages": [{"role": "user", "content": "目标消息", "timestamp": "2026-05-18T12:00:00"}],
            },
        ],
    )
    append_conversation_event(
        tmp_path,
        "session-live",
        "turn-targeted-read",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "目标消息"},
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    def fail_append_agent_directory_conversations(*args, **kwargs):
        raise AssertionError("session detail should not append every Agent Directory conversation")

    monkeypatch.setattr(
        session_service,
        "_append_agent_directory_conversations",
        fail_append_agent_directory_conversations,
    )

    response = client.get("/api/sessions/session-live")

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == "session-live"
    assert payload["messages"][0]["content"] == "目标消息"
def test_session_detail_does_not_scan_full_conversation_list_for_known_id(tmp_path, monkeypatch):
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-older",
                "title": "旧会话",
                "updated_at": "2026-05-18T10:00:00",
                "messages": [{"role": "user", "content": "旧消息", "timestamp": "2026-05-18T10:00:00"}],
            },
            {
                "conversation_id": "session-live",
                "title": "真实会话",
                "updated_at": "2026-05-18T12:00:00",
                "messages": [{"role": "user", "content": "目标消息", "timestamp": "2026-05-18T12:00:00"}],
            },
        ],
    )
    append_conversation_event(
        tmp_path,
        "session-live",
        "turn-known-id-read",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "目标消息"},
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    def fail_list_conversations(*args, **kwargs):
        raise AssertionError("session detail should not load full conversations list")

    monkeypatch.setattr(session_service, "_load_conversations", fail_list_conversations)

    response = client.get("/api/sessions/session-live")

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == "session-live"
    assert payload["messages"][0]["content"] == "目标消息"
def test_create_child_session_api_persists_root_child_relationship(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.ensure_agent_for_session("session-live", display_name="真实会话")

    response = client.post(
        "/api/sessions/session-live/child-sessions",
        json={
            "userRequest": "单独修复子对话展示",
            "taskTitle": "子对话展示修复",
            "splitReason": "这是独立 UI 工作",
            "inheritedFacts": ["主会话已确认只做一层子对话"],
            "relevantFiles": ["web/src/routes/ChatCodingRoute.tsx"],
            "constraints": ["不要复制完整历史"],
            "autoStart": False,
            "switchToChild": False,
        },
    )

    assert response.status_code == 201, response.text
    payload = response.json()
    child = payload["childSession"]
    parent = payload["parentSession"]
    child_id = payload["childSessionId"]
    assert payload["parentSessionId"] == "session-live"
    assert payload["autoStarted"] is False
    assert payload["switched"] is False
    assert child["id"] == child_id
    assert child["agentId"] == agent["agentId"]
    assert child["sessionKind"] == "child"
    assert child["parentSessionId"] == "session-live"
    assert child["rootSessionId"] == "session-live"
    assert child["taskTitle"] == "子对话展示修复"
    assert child["handoffContext"]["parentSessionId"] == "session-live"
    assert child["handoffContext"]["sourceSessionId"] == "session-live"
    assert child["handoffContext"]["inheritedFacts"] == ["主会话已确认只做一层子对话"]
    assert child["handoffContext"]["relevantFiles"] == ["web/src/routes/ChatCodingRoute.tsx"]
    assert parent["childSessionIds"] == [child_id]
    assert parent["activeChildSessionId"] == child_id
    assert parent["messages"][-1]["metadata"]["kind"] == "child_session_card"
    assert parent["messages"][-1]["metadata"]["childSessionId"] == child_id

    silent = client.post(
        "/api/sessions/session-live/child-sessions",
        json={
            "userRequest": "右栏辅助对话不写进主记录",
            "taskTitle": "右栏辅助对话",
            "autoStart": False,
            "switchToChild": False,
            "source": "side_pane",
            "announceOnParent": False,
        },
    )
    assert silent.status_code == 201, silent.text
    silent_parent = silent.json()["parentSession"]
    assert all(
        (message.get("metadata") or {}).get("kind") != "child_session_card"
        or (message.get("metadata") or {}).get("childSessionId") == child_id
        for message in silent_parent["messages"]
    )
    assert silent.json()["childSession"]["sessionKind"] == "child"
    assert silent.json()["switched"] is False

    monkeypatch.setattr(
        directory_bridge,
        "list_child_session_summaries",
        lambda session_id: {
            "rootSessionId": "session-live",
            "items": [child],
        },
    )
    list_response = client.get("/api/sessions/session-live/child-sessions")
    assert list_response.status_code == 200
    assert [item["id"] for item in list_response.json()] == [child_id]


def test_list_child_sessions_uses_read_only_relationship_projection(tmp_path, monkeypatch):
    recorded_scene_events: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        directory_bridge,
        "list_child_session_summaries",
        lambda session_id: {
            "rootSessionId": "session-root",
            "items": [
                {"id": "session-child-b", "updatedAt": "2026-07-30T03:00:00Z"},
                {"id": "session-child-a", "updatedAt": "2026-07-30T02:00:00Z"},
            ],
        },
    )
    monkeypatch.setattr(
        session_service,
        "list_sessions",
        lambda *args, **kwargs: pytest.fail("child-session listing must not replace the primary list cache"),
    )
    monkeypatch.setattr(
        session_service,
        "_load_conversations",
        lambda *args, **kwargs: pytest.fail("child-session listing must not rebuild full conversations"),
    )
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: recorded_scene_events.append((args, kwargs)) or {"accepted": True},
    )

    children = session_service.list_child_sessions("session-child-a")

    assert [item["id"] for item in children] == ["session-child-b", "session-child-a"]
    child_list_events = [
        item
        for item in recorded_scene_events
        if item[0][:3]
        == (
            "conversation",
            "session_child_list",
            "session.child_list.loaded",
        )
    ]
    assert len(child_list_events) == 1
    fields = child_list_events[0][1]["fields"]
    assert fields["requestedSessionId"] == "session-child-a"
    assert fields["rootSessionId"] == "session-root"
    assert fields["resultCount"] == 2
    assert fields["elapsedMs"] >= 0
    assert fields["readOnly"] is True
    assert fields["projectionSource"] == "conversation_store_parent_index"
    assert fields["directoryReadMs"] >= 0
    assert "chatStateWaitMs" not in fields
    assert "chatStateReadMs" not in fields


def test_create_child_session_keeps_child_out_of_top_level_index(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.ensure_agent_for_session("session-live", display_name="真实会话")
    _bind_seeded_session_agent(tmp_path, agent)

    response = client.post(
        "/api/sessions/session-live/child-sessions",
        json={
            "userRequest": "单独检查子对话索引展示",
            "taskTitle": "子对话索引检查",
            "autoStart": False,
            "switchToChild": False,
        },
    )

    assert response.status_code == 201, response.text
    child_id = response.json()["childSessionId"]
    child = response.json()["childSession"]
    parent = response.json()["parentSession"]
    assert child["sessionKind"] == "child"
    assert child["parentSessionId"] == "session-live"
    assert child["rootSessionId"] == "session-live"
    assert child["agentDirectSessionMismatch"] is False
    assert parent["agentDirectSessionMismatch"] is False
    assert agent_directory_service.get_agent(agent["agentId"])["directSessionId"] == "session-live"

    monkeypatch.setattr(
        directory_bridge,
        "list_child_session_summaries",
        lambda session_id: {
            "rootSessionId": "session-live",
            "items": [child],
        },
    )
    child_list_response = client.get("/api/sessions/session-live/child-sessions")
    assert child_list_response.status_code == 200
    assert [item["id"] for item in child_list_response.json()] == [child_id]
    top_level_sessions = client.get("/api/sessions").json()
    assert "session-live" in {item["id"] for item in top_level_sessions}
    assert child_id not in {item["id"] for item in top_level_sessions}


def test_session_detail_repairs_agent_direct_session_stolen_by_child(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    recorded_scene_events: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        session_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: recorded_scene_events.append((args, kwargs)) or {"accepted": True},
    )
    agent = agent_directory_service.ensure_agent_for_session("session-live", display_name="真实会话")
    _bind_seeded_session_agent(tmp_path, agent)
    response = client.post(
        "/api/sessions/session-live/child-sessions",
        json={
            "userRequest": "单独修复子对话展示",
            "taskTitle": "子对话展示修复",
            "autoStart": False,
            "switchToChild": False,
        },
    )
    assert response.status_code == 201, response.text
    child_id = response.json()["childSessionId"]
    agent_directory_service.ensure_agent_for_session(
        child_id,
        existing_agent_id=agent["agentId"],
        display_name="被旧逻辑误绑的子对话",
    )
    assert agent_directory_service.get_agent(agent["agentId"])["directSessionId"] == child_id

    detail_response = client.get("/api/sessions/session-live")

    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert detail["agentDirectSessionMismatch"] is False
    repaired_agent = agent_directory_service.get_agent(agent["agentId"])
    assert repaired_agent["directSessionId"] == "session-live"
    repair_events = [
        item
        for item in recorded_scene_events
        if item[0][:3]
        == (
            "conversation",
            "session_agent_child_direct_binding_repaired",
            "session.agent_child_direct_binding_repaired",
        )
    ]
    assert repair_events
    assert repair_events[-1][1]["fields"]["sessionId"] == "session-live"
    assert repair_events[-1][1]["fields"]["agentId"] == agent["agentId"]
    assert repair_events[-1][1]["fields"]["previousDirectSessionId"] == child_id


def test_create_child_session_from_child_attaches_sibling_to_root(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent_directory_service.ensure_agent_for_session("session-live", display_name="真实会话")

    first = client.post(
        "/api/sessions/session-live/child-sessions",
        json={
            "userRequest": "第一件事",
            "taskTitle": "第一件事",
            "autoStart": False,
            "switchToChild": False,
        },
    ).json()
    first_child_id = first["childSessionId"]

    second_response = client.post(
        f"/api/sessions/{first_child_id}/child-sessions",
        json={
            "userRequest": "第二件事",
            "taskTitle": "第二件事",
            "autoStart": False,
            "switchToChild": False,
        },
    )

    assert second_response.status_code == 201, second_response.text
    second = second_response.json()
    second_child_id = second["childSessionId"]
    root_detail = client.get("/api/sessions/session-live").json()
    first_child_detail = client.get(f"/api/sessions/{first_child_id}").json()
    second_child_detail = client.get(f"/api/sessions/{second_child_id}").json()

    assert second["parentSessionId"] == "session-live"
    assert root_detail["childSessionIds"] == [first_child_id, second_child_id]
    assert root_detail["activeChildSessionId"] == second_child_id
    assert first_child_detail["childSessionIds"] == []
    assert second_child_detail["parentSessionId"] == "session-live"
    assert second_child_detail["handoffContext"]["sourceSessionId"] == first_child_id
def test_child_session_tool_uses_current_agent_runtime_session(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.ensure_agent_for_session("session-live", display_name="真实会话")
    from tools import session_child_tools

    with agent_directory_service.active_agent_runtime(agent["agentId"], session_id="session-live"):
        raw = session_child_tools.create_child_session_tool(
            user_request="拆出去处理缓存命中问题",
            task_title="缓存命中分析",
            split_reason="新事项与当前 UI 实现不同",
            auto_start=False,
            switch_to_child=False,
        )

    payload = json.loads(raw)
    child_id = payload["childSessionId"]
    assert payload["status"] == "created"
    assert payload["parentSessionId"] == "session-live"
    assert payload["childSession"]["id"] == child_id
    assert payload["childSession"]["agentId"] == agent["agentId"]

    monkeypatch.setattr(
        directory_bridge,
        "list_child_session_summaries",
        lambda session_id: {
            "rootSessionId": "session-live",
            "items": [payload["childSession"]],
        },
    )
    with agent_directory_service.active_agent_runtime(agent["agentId"], session_id="session-live"):
        listed = json.loads(session_child_tools.list_child_sessions_tool())

    assert listed["status"] == "ok"
    assert listed["count"] == 1
    assert listed["childSessions"][0]["id"] == child_id
