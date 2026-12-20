import threading
from types import SimpleNamespace


def _inbox_message(**overrides):
    message = {
        "messageId": "msg-busy-1",
        "targetAgentId": "agent-beta",
        "targetSessionId": "session-beta",
        "sourceAgentId": "agent-alpha",
        "sourceSessionId": "session-alpha",
        "content": "请忙完后合并结果。",
        "kind": "agent_direct_message",
    }
    message.update(overrides)
    return message


class _FakeSessionService:
    class SessionBusyError(Exception):
        pass

    class SessionNotFoundError(Exception):
        pass

    class SessionValidationError(Exception):
        pass

    PROJECT_ROOT = None

    def __init__(self, *, running=False, submit_result=None, guidance_result=None):
        self.running = running
        self.submit_result = submit_result or {"startedTurnId": "turn-idle"}
        self.guidance_result = guidance_result or {
            "guidanceDelivery": "guide",
            "activeTurnId": "turn-live",
        }
        self._AGENT_INBOX_WAKE_STATE_LOCK = threading.Lock()
        self._AGENT_INBOX_WAKE_IN_FLIGHT_MESSAGE_IDS = set()
        self.submit_calls = []
        self.guidance_calls = []
        self.consume_calls = []
        self.events = []
        self.guidance_entered = None
        self.guidance_release = None

    def trim_lines(self, value, max_lines=4):
        return str(value or "").strip()

    def get_agent(self, agent_id, include_archived=False):
        return {
            "agentId": agent_id,
            "directSessionId": "session-beta",
            "metadata": {},
            "status": "active",
        }

    def get_session_detail(self, session_id, **kwargs):
        return {"id": session_id, "agentId": "agent-beta"}

    def evaluate_delegation_wake_policy(self, policy, agent_id=""):
        return SimpleNamespace(allowed=True, reason="")

    def _is_session_running(self, session_id):
        return self.running

    def load_session_chat_state(self, project_root, session_id):
        return {"conversation_id": session_id, "last_turn_status": "ready"}

    def _format_agent_inbox_wake_prompt(self, message):
        raise AssertionError("test should install the real formatter")

    def submit_session_message(self, session_id, prompt, **kwargs):
        self.submit_calls.append((session_id, prompt, kwargs))
        if isinstance(self.submit_result, Exception):
            raise self.submit_result
        return dict(self.submit_result)

    def submit_session_guidance(self, session_id, prompt, **kwargs):
        self.guidance_calls.append((session_id, prompt, kwargs))
        if self.guidance_entered is not None:
            self.guidance_entered.set()
        if self.guidance_release is not None:
            assert self.guidance_release.wait(timeout=2)
        if isinstance(self.guidance_result, Exception):
            raise self.guidance_result
        return dict(self.guidance_result)

    def consume_agent_inbox_message(self, agent_id, message_id, **kwargs):
        self.consume_calls.append((agent_id, message_id, kwargs))
        return {"messageId": message_id}

    def _get_session_turn_control(self, session_id):
        return SimpleNamespace(turn_id="turn-from-control")

    def _record_agent_inbox_wake_event(self, *args, **kwargs):
        self.events.append((args, kwargs))


def test_busy_inbox_message_inserts_safe_guidance_and_consumes_once(monkeypatch):
    from core.web.services.session import agent_sessions

    fake = _FakeSessionService(running=True)
    original_format = agent_sessions._format_agent_inbox_wake_prompt
    monkeypatch.setattr(agent_sessions, "_service", lambda: fake)
    monkeypatch.setattr(fake, "_format_agent_inbox_wake_prompt", lambda message: original_format(message))

    delivery = agent_sessions.wake_agent_for_inbox_message(_inbox_message())

    assert delivery["wakeStatus"] == "started"
    assert delivery["deliveryMode"] == "guidance_inserted"
    assert delivery["turnId"] == "turn-live"
    assert fake.submit_calls == []
    assert len(fake.guidance_calls) == 1
    session_id, prompt, kwargs = fake.guidance_calls[0]
    assert session_id == "session-beta"
    assert "来源会话: session-alpha" in prompt
    assert prompt.startswith("[协作消息插入]")
    assert kwargs == {"mode": "safe", "client_submission_id": "msg-busy-1"}
    assert fake.consume_calls == [("agent-beta", "msg-busy-1", {
        "consumed_by_session_id": "session-beta",
        "consumed_by_turn_id": "turn-live",
    })]


def test_busy_race_from_idle_admission_inserts_guidance_without_second_turn(monkeypatch):
    from core.web.services.session import agent_sessions

    fake = _FakeSessionService(running=False)
    fake.submit_result = fake.SessionBusyError("turn won the race")
    original_format = agent_sessions._format_agent_inbox_wake_prompt
    monkeypatch.setattr(agent_sessions, "_service", lambda: fake)
    monkeypatch.setattr(fake, "_format_agent_inbox_wake_prompt", lambda message: original_format(message))

    delivery = agent_sessions.wake_agent_for_inbox_message(_inbox_message())

    assert delivery["wakeStatus"] == "started"
    assert delivery["deliveryMode"] == "guidance_inserted"
    assert len(fake.submit_calls) == 1
    assert len(fake.guidance_calls) == 1
    assert fake.guidance_calls[0][2]["mode"] == "safe"
    assert len(fake.consume_calls) == 1


def test_busy_terminal_race_queues_once_and_consumes_inbox(monkeypatch):
    from core.web.services.session import agent_sessions

    fake = _FakeSessionService(
        running=True,
        guidance_result={"guidanceDelivery": "queue"},
    )
    monkeypatch.setattr(agent_sessions, "_service", lambda: fake)
    monkeypatch.setattr(fake, "_format_agent_inbox_wake_prompt", lambda _message: "wake prompt")

    delivery = agent_sessions.wake_agent_for_inbox_message(_inbox_message())

    assert delivery["wakeStatus"] == "queued"
    assert delivery["reason"] == "queued_for_next_turn"
    assert delivery["deliveryMode"] == "queued"
    assert len(fake.guidance_calls) == 1
    assert fake.consume_calls == [("agent-beta", "msg-busy-1", {
        "consumed_by_session_id": "session-beta",
        "consumed_by_turn_id": "",
    })]


def test_idle_inbox_wake_uses_idempotent_submission_and_consumes(monkeypatch):
    from core.web.services.session import agent_sessions

    fake = _FakeSessionService(running=False)
    monkeypatch.setattr(agent_sessions, "_service", lambda: fake)
    monkeypatch.setattr(fake, "_format_agent_inbox_wake_prompt", lambda _message: "wake prompt")

    delivery = agent_sessions.wake_agent_for_inbox_message(_inbox_message(
        messageId="msg-idle-1",
        targetSessionId="session-beta",
    ))

    assert delivery["wakeStatus"] == "started"
    assert delivery["deliveryMode"] == "new_turn"
    assert fake.submit_calls[0][2]["client_submission_id"] == "msg-idle-1"
    assert fake.submit_calls[0][2]["message_metadata"]["sourceSessionId"] == "session-alpha"
    assert len(fake.consume_calls) == 1


def test_duplicate_inflight_wake_cannot_insert_or_consume_twice(monkeypatch):
    from core.web.services.session import agent_sessions

    fake = _FakeSessionService(running=True)
    fake.guidance_entered = threading.Event()
    fake.guidance_release = threading.Event()
    monkeypatch.setattr(agent_sessions, "_service", lambda: fake)
    monkeypatch.setattr(fake, "_format_agent_inbox_wake_prompt", lambda _message: "wake prompt")

    first_result = {}
    worker = threading.Thread(
        target=lambda: first_result.update(agent_sessions.wake_agent_for_inbox_message(_inbox_message()))
    )
    worker.start()
    assert fake.guidance_entered.wait(timeout=2)

    duplicate = agent_sessions.wake_agent_for_inbox_message(_inbox_message())
    fake.guidance_release.set()
    worker.join(timeout=2)

    assert duplicate["wakeStatus"] == "skipped_in_flight"
    assert first_result["wakeStatus"] == "started"
    assert len(fake.guidance_calls) == 1
    assert len(fake.consume_calls) == 1


def test_wake_prompt_exposes_only_the_real_source_session(monkeypatch):
    from core.web.services.session import agent_sessions

    fake = SimpleNamespace(trim_lines=lambda value, max_lines=4: str(value or "").strip())
    monkeypatch.setattr(agent_sessions, "_service", lambda: fake)

    prompt = agent_sessions._format_agent_inbox_wake_prompt(_inbox_message())
    metadata_only = agent_sessions._format_agent_inbox_wake_prompt(_inbox_message(
        sourceSessionId="",
        metadata={"sourceSessionId": "metadata-is-not-a-prompt-address"},
    ))

    assert "来源会话: session-alpha" in prompt
    assert "target_session 设为 session-alpha" in prompt
    assert "metadata-is-not-a-prompt-address" not in metadata_only


def test_auto_reply_targets_original_source_session(monkeypatch):
    from core.web.services.session import agent_sessions

    fake = SimpleNamespace(
        _latest_agent_inbox_user_message=lambda messages: messages[-1],
        _agent_message_tool_sent_to_source=lambda tool_calls, source_agent_id, source_session_id: False,
        trim_lines=lambda value, max_lines=4: str(value or "").strip(),
    )
    monkeypatch.setattr(agent_sessions, "_service", lambda: fake)
    messages = [{
        "role": "user",
        "metadata": {
            "kind": "agent_inbox_message",
            "messageId": "msg-origin",
            "sourceAgentId": "agent-alpha",
            "targetAgentId": "agent-beta",
            "sourceSessionId": "session-alpha",
            "targetSessionId": "session-beta",
            "threadId": "thread-origin",
        },
    }]

    reply = agent_sessions._build_agent_inbox_turn_reply(
        messages,
        assistant_text="原路回复结果",
        source_session_id="session-beta",
        source_turn_id="turn-beta",
    )
    metadata = agent_sessions._agent_inbox_reply_kernel_metadata(
        reply,
        source_agent_id="agent-beta",
        target_agent_id="agent-alpha",
    )

    assert reply["sourceSessionId"] == "session-beta"
    assert reply["targetSessionId"] == "session-alpha"
    assert metadata["sourceSessionId"] == "session-beta"
    assert metadata["targetSessionId"] == "session-alpha"


def test_explicit_reply_dedup_matches_the_origin_session():
    from core.web.services.session.runtime_glue import _agent_message_tool_sent_to_source

    def sent(name, receipt):
        return _agent_message_tool_sent_to_source(
            [{"name": name, "result": receipt}],
            source_agent_id="a", source_session_id="origin",
        )

    receipt = dict(ok=True, messageId="m", status="sent", targetAgentId="a")
    assert not sent("agent_message_tool", dict(receipt, targetSessionId="other"))
    assert sent("agent_message_tool", dict(receipt, targetSessionId="origin"))
    task = dict(agentId="a", taskId="task", turnId="turn", targetSessionId="origin")
    assert sent("dispatch_task_tool", task)
    assert not sent("dispatch_task_tool", dict(task, targetSessionId="other"))


def test_peer_sessions_of_one_agent_can_reply_without_self_echo():
    from core.web.services.session.agent_sessions import _build_agent_inbox_turn_reply

    metadata = _inbox_message(targetAgentId="agent-alpha", kind="agent_inbox_message")
    messages = [{"role": "user", "metadata": metadata, "source": "agent_inbox"}]

    def reply(session):
        return _build_agent_inbox_turn_reply(
            messages, assistant_text="answer", source_session_id=session, source_turn_id="turn",
        )

    assert reply("session-beta")["targetSessionId"] == "session-alpha"
    assert reply("session-alpha") is None
