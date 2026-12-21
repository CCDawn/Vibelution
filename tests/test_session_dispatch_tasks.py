"""Focused lifecycle tests for ordinary cross-session task dispatch."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from core.web.services import runtime_task_registry as runtime_tasks
from core.web.services.session import dispatch_tasks, queued_turns, submit


PARENT = "session-source"
OTHER = "session-other"
AGENT = "agent-worker"


class _FakeSessions:
    class SessionValidationError(ValueError):
        pass

    class SessionNotFoundError(LookupError):
        pass

    class SessionBusyError(RuntimeError):
        pass

    def __init__(self, root):
        self.PROJECT_ROOT = root
        self._CHAT_STATE_LOCK = threading.RLock()
        self.conversations = {
            PARENT: {"conversation_id": PARENT, "agent_id": "source-agent"},
            OTHER: {"conversation_id": OTHER, "agent_id": "other-agent"},
        }
        self.agents = {AGENT: {"agentId": AGENT, "displayName": "Worker"}}
        self.events: dict[str, list] = {PARENT: [], OTHER: []}
        self.messages: dict[str, list] = {PARENT: [], OTHER: []}
        self.running: set[str] = set()
        self.active_turns: dict[str, str] = {}
        self.stop_requests: list[dict] = []
        self.create_calls: list[dict] = []
        self.created_sessions: dict[str, str] = {}
        self.submit_calls: list[dict] = []
        self.guidance_calls: list[dict] = []
        self.accepted_by_client: dict[tuple[str, str], dict] = {}
        self.turn_counter = 0
        self.tick = 0
        self.fail_after_create_once = False
        self.fail_after_accept_once = False
        self.guidance_delivery = "guide"

    def _now_timestamp(self):
        self.tick += 1
        return f"2026-01-01T00:00:00.{self.tick:06d}+00:00"

    def get_web_language(self):
        return "en"

    def get_agent(self, agent_id, *, include_archived=False):
        return self.agents.get(agent_id)

    def load_session_chat_state(self, _root, session_id):
        value = self.conversations.get(session_id)
        return dict(value) if isinstance(value, dict) else None

    def save_session_chat_state(self, _root, session_id, conversation):
        self.conversations[session_id] = dict(conversation)

    def _publish_session_detail_snapshot(self, _session_id):
        return None

    def _ensure_session_mutable(self, _session_id, *, conversation=None):
        return None

    def session_branch_generation(self, session_id):
        conversation = self.conversations.get(session_id) or {}
        return int(conversation.get("branchGeneration") or 0)

    def create_chat_session(self, **kwargs):
        self.create_calls.append(dict(kwargs))
        key = str(kwargs.get("idempotency_key") or "")
        if key and key in self.created_sessions:
            session_id = self.created_sessions[key]
        else:
            session_id = f"session-worker-{len(self.created_sessions) + 1}"
            self.created_sessions[key] = session_id
            self.conversations[session_id] = {
                "conversation_id": session_id,
                "agent_id": kwargs.get("agent_id"),
                "title": kwargs.get("title"),
                "session_kind": "main",
                "branchGeneration": 0,
            }
            self.events[session_id] = []
            self.messages[session_id] = []
        if self.fail_after_create_once:
            self.fail_after_create_once = False
            raise RuntimeError("response lost after session creation")
        return {"id": session_id, "sessionId": session_id, "agentId": kwargs.get("agent_id")}

    def submit_session_message(self, session_id, content, **kwargs):
        self.submit_calls.append({"session_id": session_id, "content": content, **kwargs})
        client_id = str(kwargs.get("client_submission_id") or "")
        existing = self.accepted_by_client.get((session_id, client_id))
        if existing is not None:
            return dict(existing)
        self.turn_counter += 1
        turn_id = f"turn-{self.turn_counter}"
        response = {
            "accepted": True,
            "sessionId": session_id,
            "turnId": turn_id,
            "startedTurnId": turn_id,
            "status": "running",
            "clientSubmissionId": client_id,
        }
        self.accepted_by_client[(session_id, client_id)] = dict(response)
        self.events[session_id].append(
            SimpleNamespace(
                event_type="user_message",
                turn_id=turn_id,
                status="recorded",
                correlation_id=client_id,
                payload={"content": content, "metadata": {"clientSubmissionId": client_id}},
            )
        )
        self.running.add(session_id)
        self.active_turns[session_id] = turn_id
        if self.fail_after_accept_once:
            self.fail_after_accept_once = False
            raise RuntimeError("response lost after turn admission")
        return response

    def submit_session_guidance(self, session_id, content, **kwargs):
        self.guidance_calls.append({"session_id": session_id, "content": content, **kwargs})
        return {"guidanceDelivery": self.guidance_delivery}

    def request_stop_session_turn(self, session_id, **kwargs):
        self.stop_requests.append({"session_id": session_id, **kwargs})
        return {"status": "stopping", "turnId": kwargs.get("expected_turn_id")}

    def _is_session_running(self, session_id):
        return session_id in self.running

    def _get_session_turn_control(self, session_id):
        if session_id not in self.running:
            return None
        return SimpleNamespace(turn_id=self.active_turns.get(session_id, ""))

    def _load_session_conversation_events_cached(self, session_id):
        return list(self.events.get(session_id) or [])

    def _session_ledger_visible_messages(self, session_id):
        return list(self.messages.get(session_id) or [])

    def settle(
        self,
        session_id,
        turn_id,
        *,
        event_type="turn_completed",
        status="completed",
        summary="",
        assistant_text="",
        reason="",
        **payload,
    ):
        body = {"summary": summary, **payload}
        if reason:
            body["reason"] = reason
        self.events[session_id].append(
            SimpleNamespace(
                event_type=event_type,
                turn_id=turn_id,
                status=status,
                correlation_id="",
                payload=body,
            )
        )
        if assistant_text:
            self.messages[session_id].append(
                {"role": "assistant", "turnId": turn_id, "content": assistant_text}
            )
        self.running.discard(session_id)
        self.active_turns.pop(session_id, None)


@pytest.fixture
def env(tmp_path, monkeypatch):
    generations = {PARENT: 2, OTHER: 0}
    store = runtime_tasks.RuntimeTaskStore(
        tmp_path / "runtime_tasks",
        branch_generation_reader=lambda session_id: generations.get(session_id, 0),
    )
    fake = _FakeSessions(tmp_path)
    notices: list[dict] = []

    def _enqueue_notice(session_id, **kwargs):
        notices.append({"session_id": session_id, **kwargs})
        branch = kwargs.get("branch_generation")
        if branch is not None and int(branch) != generations.get(session_id, 0):
            return {"id": "", "status": "dropped", "dropped": "stale_branch"}
        return {
            "id": f"queued-{len(notices)}",
            "status": "queued",
            "kind": kwargs.get("kind"),
            "taskId": kwargs.get("task_id"),
        }

    monkeypatch.setattr(dispatch_tasks, "_service", lambda: fake)
    monkeypatch.setattr(queued_turns, "_service", lambda: fake)
    monkeypatch.setattr(runtime_tasks, "default_store", lambda: store)
    monkeypatch.setattr(queued_turns, "enqueue_session_runtime_notice", _enqueue_notice)
    return SimpleNamespace(
        fake=fake,
        store=store,
        notices=notices,
        generations=generations,
    )


def _queue_row(
    env,
    row_id,
    *,
    kind=queued_turns.KIND_USER,
    source_id="",
    content="",
    status="queued",
    task_id="",
):
    conversation = env.fake.load_session_chat_state(env.fake.PROJECT_ROOT, PARENT)
    rows = list(conversation.get(queued_turns.QUEUED_TURN_STATE_KEY) or [])
    rows.append(
        {
            "id": row_id,
            "kind": kind,
            "sourceId": source_id,
            "content": content,
            "status": status,
            "taskId": task_id,
            "createdAt": "2026-01-01T00:00:00+00:00",
            "updatedAt": "2026-01-01T00:00:00+00:00",
        }
    )
    conversation[queued_turns.QUEUED_TURN_STATE_KEY] = rows
    env.fake.save_session_chat_state(env.fake.PROJECT_ROOT, PARENT, conversation)


def _queued_row_ids(env):
    return [
        row["id"]
        for row in queued_turns.list_session_queued_turns(PARENT)
    ]


def test_dispatch_creates_hidden_ordinary_session_and_is_request_idempotent(env):
    result = dispatch_tasks.dispatch_task(
        PARENT,
        agent_id=AGENT,
        instruction="分析这批销售数据",
        title="销售分析",
        request_id="req-initial",
    )

    assert result["taskId"].startswith("task-")
    assert result["taskId"] != result["sessionId"]
    assert result["turnId"] == "turn-1"
    assert result["status"] == "running"
    assert len(env.fake.create_calls) == 1
    created = env.fake.create_calls[0]
    assert created["agent_id"] == AGENT
    assert created["activate"] is False
    assert created["conversation_index_kind"] == "hidden"
    assert "parent_session_id" not in created
    target = env.fake.conversations[result["sessionId"]]
    assert target["session_kind"] == "main"
    assert "parent_session_id" not in target
    assert len(env.fake.submit_calls) == 1
    submitted = env.fake.submit_calls[0]
    assert submitted["session_id"] == result["sessionId"]
    assert submitted["content"] == "分析这批销售数据"
    assert submitted["message_source"] == "session_task_dispatch"
    assert submitted["client_submission_id"].startswith(f"session-task:{result['taskId']}:")
    assert submitted["message_metadata"] == {
        "sessionTaskId": result["taskId"],
        "sessionTaskSourceSessionId": PARENT,
    }

    snapshot = env.store.get_task(result["taskId"])
    assert snapshot["kind"] == "session_task"
    assert snapshot["sourceSessionId"] == PARENT
    assert snapshot["targetSessionId"] == result["sessionId"]
    assert snapshot["turnId"] == "turn-1"
    assert snapshot["agentId"] == AGENT
    assert snapshot["requestId"] == "req-initial"
    assert snapshot["branchGeneration"] == 2
    assert snapshot["parentSessionId"] == ""

    replay = dispatch_tasks.dispatch_task(
        PARENT,
        agent_id=AGENT,
        instruction="分析这批销售数据",
        title="销售分析",
        request_id="req-initial",
    )
    assert replay["taskId"] == result["taskId"]
    assert replay["sessionId"] == result["sessionId"]
    assert replay["turnId"] == "turn-1"
    assert len(env.fake.create_calls) == 1
    assert len(env.fake.submit_calls) == 1

    with pytest.raises(env.fake.SessionValidationError):
        dispatch_tasks.dispatch_task(
            PARENT,
            agent_id=AGENT,
            instruction="不同内容",
            title="销售分析",
            request_id="req-initial",
        )


def test_live_rework_uses_guidance_on_same_turn_without_new_execution(env):
    initial = dispatch_tasks.dispatch_task(
        PARENT, agent_id=AGENT, instruction="先整理数据", request_id="req-1"
    )
    supplemented = dispatch_tasks.dispatch_task(
        PARENT,
        agent_id=AGENT,
        instruction="补充核对四季度",
        request_id="req-2",
        task_id=initial["taskId"],
    )

    assert supplemented["taskId"] == initial["taskId"]
    assert supplemented["sessionId"] == initial["sessionId"]
    assert supplemented["turnId"] == "turn-1"
    assert supplemented["status"] == "running"
    assert len(env.fake.create_calls) == 1
    assert len(env.fake.submit_calls) == 1
    assert len(env.fake.guidance_calls) == 1
    guidance = env.fake.guidance_calls[0]
    assert guidance["session_id"] == initial["sessionId"]
    assert guidance["content"] == "补充核对四季度"
    assert guidance["mode"] == "safe"
    assert guidance["client_submission_id"].startswith(f"session-task:{initial['taskId']}:")
    assert "message_metadata" not in guidance
    history = env.store.get_task(initial["taskId"])["turnHistory"]
    assert len(history[0]["guidances"]) == 1
    assert history[0]["guidances"][0]["instruction"] == "补充核对四季度"

    replay = dispatch_tasks.dispatch_task(
        PARENT,
        instruction="补充核对四季度",
        request_id="req-2",
        task_id=initial["taskId"],
    )
    assert replay["turnId"] == "turn-1"
    assert len(env.fake.guidance_calls) == 1


def test_settled_rework_opens_next_turn_and_old_turn_cannot_settle_it(env):
    initial = dispatch_tasks.dispatch_task(
        PARENT, agent_id=AGENT, instruction="第一版", request_id="req-1"
    )
    target = initial["sessionId"]
    env.fake.settle(target, "turn-1", summary="第一版结果")
    first_done = dispatch_tasks.notify_dispatch_task_return(target, turn_id="turn-1")
    assert first_done["status"] == "completed"
    assert first_done["resultSummary"] == "第一版结果"

    rework = dispatch_tasks.dispatch_task(
        PARENT,
        agent_id=AGENT,
        instruction="按新口径返工",
        request_id="req-2",
        task_id=initial["taskId"],
    )
    assert rework["sessionId"] == target
    assert rework["turnId"] == "turn-2"
    assert rework["status"] == "running"
    assert len(env.fake.create_calls) == 1
    assert len(env.fake.submit_calls) == 2
    assert len(env.fake.guidance_calls) == 0
    assert env.fake.submit_calls[1]["content"] == "按新口径返工"
    assert env.fake.submit_calls[1]["message_metadata"] == {
        "sessionTaskId": initial["taskId"],
        "sessionTaskSourceSessionId": PARENT,
    }

    # Replaying the old terminal callback cannot settle turn-2.
    assert dispatch_tasks.notify_dispatch_task_return(target, turn_id="turn-1") is None
    still_running = env.store.get_task(initial["taskId"])
    assert still_running["status"] == "running"
    assert still_running["turnId"] == "turn-2"

    env.fake.settle(target, "turn-2", summary="返工结果")
    finished = dispatch_tasks.notify_dispatch_task_return(target, turn_id="turn-2")
    assert finished["status"] == "completed"
    assert finished["resultSummary"] == "返工结果"
    assert len(finished["turnHistory"]) == 2


def test_terminal_notice_is_exact_readable_and_idempotent(env):
    result = dispatch_tasks.dispatch_task(
        PARENT, agent_id=AGENT, instruction="汇总报告", title="季度汇总", request_id="req-1"
    )
    target = result["sessionId"]
    env.fake.settle(
        target,
        "turn-1",
        summary="",
        assistant_text="四季度同比增长 12%，主要来自续费。",
    )

    terminal = dispatch_tasks.notify_dispatch_task_return(target, turn_id="turn-1")
    assert terminal["status"] == "completed"
    assert terminal["resultSummary"] == "四季度同比增长 12%，主要来自续费。"
    assert terminal["notificationStatus"] == "sent"
    assert len(env.notices) == 1
    notice = env.notices[0]
    assert notice["session_id"] == PARENT
    assert notice["kind"] == "task_notification"
    assert notice["source_id"] == f"session-task-return:{result['taskId']}:turn-1"
    assert notice["task_id"] == result["taskId"]
    assert notice["branch_generation"] == 2
    assert "四季度同比增长 12%" in notice["content"]
    assert "已完成" in notice["content"]

    duplicate = dispatch_tasks.notify_dispatch_task_return(target, turn_id="turn-1")
    assert duplicate is None
    assert len(env.notices) == 1


@pytest.mark.parametrize(
    ("event_type", "raw_status", "reason", "expected_notice_label"),
    [
        ("turn_interrupted", "stopped_by_user", "session_task_cancelled", "已停止"),
        ("turn_failed", "failed_runtime", "failed_runtime", "失败"),
    ],
)
def test_stop_and_failure_are_distinct_from_completion(
    env, event_type, raw_status, reason, expected_notice_label
):
    result = dispatch_tasks.dispatch_task(
        PARENT, agent_id=AGENT, instruction="执行诊断", request_id=f"req-{raw_status}"
    )
    target = result["sessionId"]
    env.fake.settle(
        target,
        "turn-1",
        event_type=event_type,
        status=raw_status,
        reason=reason,
        errorType="provider_error",
    )
    terminal = dispatch_tasks.notify_dispatch_task_return(target, turn_id="turn-1")

    assert terminal["status"] == ("stopped" if event_type == "turn_interrupted" else "failed")
    assert terminal["turnOutcome"] == terminal["status"]
    assert terminal["terminalReason"] == reason
    assert terminal["resultSummary"]
    assert terminal["completedAt"]
    assert len(env.notices) == 1
    assert expected_notice_label in env.notices[0]["content"]
    assert "已完成" not in env.notices[0]["content"]


def test_stale_source_branch_drops_result_and_keeps_fencing_audit(env):
    result = dispatch_tasks.dispatch_task(
        PARENT, agent_id=AGENT, instruction="分支任务", request_id="req-branch"
    )
    target = result["sessionId"]
    env.generations[PARENT] = 3
    env.fake.settle(target, "turn-1", summary="不应叫醒旧分支")

    terminal = dispatch_tasks.notify_dispatch_task_return(target, turn_id="turn-1")
    assert terminal["status"] == "dropped"
    assert terminal["turnOutcome"] == "completed"
    assert terminal["terminalReason"] == "stale_branch_generation"
    assert terminal["fencingDecision"] == "dropped"
    assert terminal["fencingTaskBranchGeneration"] == 2
    assert terminal["fencingCurrentBranchGeneration"] == 3
    assert terminal["notificationStatus"] == "dropped"
    assert terminal["lastNotificationDrop"]["dropped"] == "stale_branch_generation"
    assert env.notices == []


def test_task_ownership_blocks_other_sessions_from_read_wait_cancel_and_rework(env):
    owned = dispatch_tasks.dispatch_task(
        PARENT, agent_id=AGENT, instruction="父任务", request_id="req-parent"
    )
    foreign = dispatch_tasks.dispatch_task(
        OTHER, agent_id=AGENT, instruction="其他任务", request_id="req-other"
    )

    listing = dispatch_tasks.get_tasks(PARENT)
    assert listing["count"] == 1
    assert [item["taskId"] for item in listing["tasks"]] == [owned["taskId"]]
    assert dispatch_tasks.get_tasks(PARENT, foreign["taskId"]) == {
        "tasks": [],
        "count": 0,
        "task": None,
    }
    waited = dispatch_tasks.wait_task(PARENT, foreign["taskId"], timeout_seconds=0)
    assert waited["status"] == "not_found"
    assert waited["task"] is None
    cancelled = dispatch_tasks.cancel_task(PARENT, foreign["taskId"])
    assert cancelled["status"] == "not_found"
    assert env.fake.stop_requests == []

    with pytest.raises(env.fake.SessionNotFoundError):
        dispatch_tasks.dispatch_task(
            PARENT,
            agent_id=AGENT,
            instruction="越权返工",
            request_id="req-cross",
            task_id=foreign["taskId"],
        )


def test_cancel_stops_only_expected_turn_and_actual_stop_settles_task(env):
    result = dispatch_tasks.dispatch_task(
        PARENT, agent_id=AGENT, instruction="可取消任务", request_id="req-cancel"
    )
    target = result["sessionId"]

    stopping = dispatch_tasks.cancel_task(PARENT, result["taskId"])
    assert stopping["accepted"] is True
    assert stopping["stopInitiator"] == "user"
    assert len(env.fake.stop_requests) == 1
    assert env.fake.stop_requests[0] == {
        "session_id": target,
        "expected_turn_id": "turn-1",
        "fast_ack": True,
        "cascade": False,
        "stop_reason": "session_task_cancelled",
    }

    env.fake.settle(
        target,
        "turn-1",
        event_type="turn_interrupted",
        status="stopped_by_user",
        reason="session_task_cancelled",
    )
    terminal = dispatch_tasks.notify_dispatch_task_return(target, turn_id="turn-1")
    assert terminal["status"] == "stopped"
    assert terminal["stopInitiator"] == "user"
    assert len(env.notices) == 1

    again = dispatch_tasks.cancel_task(PARENT, result["taskId"])
    assert again["accepted"] is False
    assert len(env.fake.stop_requests) == 1


def test_wait_reconciles_a_missed_terminal_callback(env):
    result = dispatch_tasks.dispatch_task(
        PARENT, agent_id=AGENT, instruction="等待结果", request_id="req-wait"
    )
    pending = dispatch_tasks.wait_task(PARENT, result["taskId"], timeout_seconds=0.01)
    assert pending["status"] == "running"
    assert pending["done"] is False
    assert pending["timedOut"] is True

    env.fake.settle(result["sessionId"], "turn-1", summary="落账后的结果")
    # Deliberately skip notify_dispatch_task_return: wait/get must reconcile the
    # durable terminal event and deliver the source notice itself.
    done = dispatch_tasks.wait_task(PARENT, result["taskId"], timeout_seconds=1)
    assert done["done"] is True
    assert done["timedOut"] is False
    assert done["status"] == "completed"
    assert done["resultSummary"] == "落账后的结果"
    assert done["task"]["result"] == "落账后的结果"
    assert len(env.notices) == 1


def test_retry_after_session_create_and_turn_admission_crashes_replays_without_duplicate(env):
    env.fake.fail_after_create_once = True
    with pytest.raises(RuntimeError):
        dispatch_tasks.dispatch_task(
            PARENT, agent_id=AGENT, instruction="崩溃恢复", request_id="req-recover"
        )
    assert len(env.fake.create_calls) == 1
    assert len(env.fake.submit_calls) == 0

    # Session creation is idempotent by the task-scoped creation key.
    env.fake.fail_after_accept_once = True
    with pytest.raises(RuntimeError):
        dispatch_tasks.dispatch_task(
            PARENT, agent_id=AGENT, instruction="崩溃恢复", request_id="req-recover"
        )
    assert len(env.fake.created_sessions) == 1
    assert env.fake.turn_counter == 1
    assert len(env.fake.submit_calls) == 1

    recovered = dispatch_tasks.dispatch_task(
        PARENT, agent_id=AGENT, instruction="崩溃恢复", request_id="req-recover"
    )
    snapshot = env.store.get_task(recovered["taskId"])
    assert snapshot["status"] == "running"
    assert recovered["turnId"] == "turn-1"
    assert snapshot["targetSessionId"] == recovered["sessionId"]
    assert len(env.fake.created_sessions) == 1
    assert env.fake.turn_counter == 1
    assert len(env.fake.submit_calls) == 2


def test_queued_turn_adapter_preserves_task_and_turn_source_identity(env):
    row = queued_turns.enqueue_session_task_result(
        PARENT,
        task_id="task-1",
        turn_id="turn-9",
        content="结果正文",
        branch_generation=2,
    )
    assert row["status"] == "queued"
    assert env.notices == [
        {
            "session_id": PARENT,
            "kind": queued_turns.KIND_TASK_NOTIFICATION,
            "content": "结果正文",
            "source_id": "session-task-return:task-1:turn-9",
            "branch_generation": 2,
            "task_id": "task-1",
            "lang": "",
        }
    ]


def test_consume_task_result_matches_only_exact_queued_return(env):
    source_id = "session-task-return:task-a:turn-1"
    shared_content = "任务 task-a 已完成\n同一段结果"
    _queue_row(
        env,
        "exact",
        kind=queued_turns.KIND_TASK_NOTIFICATION,
        source_id=source_id,
        content=shared_content,
        task_id="task-a",
    )
    _queue_row(
        env,
        "other-turn",
        kind=queued_turns.KIND_TASK_NOTIFICATION,
        source_id="session-task-return:task-a:turn-0",
        content=shared_content,
        task_id="task-a",
    )
    _queue_row(
        env,
        "other-task",
        kind=queued_turns.KIND_TASK_NOTIFICATION,
        source_id="session-task-return:task-b:turn-1",
        content=shared_content,
        task_id="task-b",
    )
    _queue_row(env, "user-message", content=shared_content)
    _queue_row(
        env,
        "other-kind",
        kind=queued_turns.KIND_SUBAGENT_MESSAGE,
        source_id=source_id,
        content=shared_content,
    )
    _queue_row(
        env,
        "other-notice",
        kind=queued_turns.KIND_TASK_NOTIFICATION,
        source_id="task-notification:other",
        content=shared_content,
    )

    assert queued_turns.consume_session_task_result(
        PARENT, task_id="task-a", turn_id="turn-1"
    ) is True
    assert _queued_row_ids(env) == [
        "other-turn",
        "other-task",
        "user-message",
        "other-kind",
        "other-notice",
    ]
    assert queued_turns.consume_session_task_result(
        PARENT, task_id="task-a", turn_id="turn-1"
    ) is False
    assert _queued_row_ids(env) == [
        "other-turn",
        "other-task",
        "user-message",
        "other-kind",
        "other-notice",
    ]


@pytest.mark.parametrize("status", ["starting", "blocked", "paused"])
def test_consume_task_result_preserves_return_that_left_queued(env, status):
    _queue_row(
        env,
        "claimed",
        kind=queued_turns.KIND_TASK_NOTIFICATION,
        source_id="session-task-return:task-a:turn-1",
        content="同一段结果",
        status=status,
        task_id="task-a",
    )

    assert queued_turns.consume_session_task_result(
        PARENT, task_id="task-a", turn_id="turn-1"
    ) is False
    assert _queued_row_ids(env) == ["claimed"]


def test_finish_task_consumes_own_queued_return_and_preserves_result(env, monkeypatch):
    deleted = []
    monkeypatch.setattr(env.fake, "delete_chat_session_lightweight", deleted.append, raising=False)
    first = dispatch_tasks.dispatch_task(
        PARENT, agent_id=AGENT, instruction="第一个任务", request_id="req-first"
    )
    second = dispatch_tasks.dispatch_task(
        PARENT, agent_id=AGENT, instruction="第二个任务", request_id="req-second"
    )
    env.fake.settle(first["sessionId"], first["turnId"], assistant_text="第一个结果")
    env.fake.settle(second["sessionId"], second["turnId"], assistant_text="第二个结果")
    assert dispatch_tasks.notify_dispatch_task_return(
        first["sessionId"], turn_id=first["turnId"]
    )["notificationStatus"] == "sent"
    assert dispatch_tasks.notify_dispatch_task_return(
        second["sessionId"], turn_id=second["turnId"]
    )["notificationStatus"] == "sent"
    first_notice, second_notice = env.notices
    _queue_row(
        env,
        "first-return",
        kind=first_notice["kind"],
        source_id=first_notice["source_id"],
        content=first_notice["content"],
        task_id=first_notice["task_id"],
    )
    _queue_row(
        env,
        "second-return",
        kind=second_notice["kind"],
        source_id=second_notice["source_id"],
        content=second_notice["content"],
        task_id=second_notice["task_id"],
    )
    _queue_row(env, "user-message", content=first_notice["content"])

    accepted = dispatch_tasks.finish_task(PARENT, first["taskId"])
    assert accepted["accepted"] is True
    assert accepted["result"] == "第一个结果"
    assert deleted == [first["sessionId"]]
    assert _queued_row_ids(env) == ["second-return", "user-message"]

    replay = dispatch_tasks.finish_task(PARENT, first["taskId"])
    assert replay["accepted"] is True
    assert replay["result"] == "第一个结果"
    assert deleted == [first["sessionId"]]
    assert _queued_row_ids(env) == ["second-return", "user-message"]


def test_rejected_finish_task_preserves_queued_return_until_accepted(env, monkeypatch):
    deleted = []
    monkeypatch.setattr(env.fake, "delete_chat_session_lightweight", deleted.append, raising=False)
    task = dispatch_tasks.dispatch_task(PARENT, agent_id=AGENT, instruction="待验收")
    env.fake.settle(task["sessionId"], task["turnId"], assistant_text="自动回传结果")
    dispatch_tasks.notify_dispatch_task_return(task["sessionId"], turn_id=task["turnId"])
    notice = env.notices[0]
    _queue_row(
        env,
        "auto-return",
        kind=notice["kind"],
        source_id=notice["source_id"],
        content=notice["content"],
        task_id=notice["task_id"],
    )

    rejected = dispatch_tasks.finish_task(OTHER, task["taskId"])
    assert rejected["accepted"] is False
    assert deleted == []
    assert _queued_row_ids(env) == ["auto-return"]

    accepted = dispatch_tasks.finish_task(PARENT, task["taskId"])
    assert accepted["accepted"] is True
    assert accepted["result"] == "自动回传结果"
    assert deleted == [task["sessionId"]]
    assert _queued_row_ids(env) == []


def test_finish_retires_only_own_settled_target_and_keeps_result(env, monkeypatch):
    deleted = []
    monkeypatch.setattr(env.fake, "delete_chat_session_lightweight", deleted.append, raising=False)
    task = dispatch_tasks.dispatch_task(PARENT, agent_id=AGENT, instruction="echo")
    key, target = task["taskId"], task["sessionId"]
    assert not dispatch_tasks.finish_task(PARENT, key)["accepted"]
    env.fake.settle(target, "turn-1", summary="", assistant_text="done")
    assert not dispatch_tasks.finish_task("other", key)["accepted"]
    assert not deleted
    assert dispatch_tasks.finish_task(PARENT, key)["accepted"]
    assert dispatch_tasks.finish_task(PARENT, key)["result"] == "done"
    assert deleted == [target]
    with pytest.raises(env.fake.SessionValidationError):
        dispatch_tasks.dispatch_task(PARENT, task_id=key, instruction="another")


def test_dispatch_effective_prompt_exposes_real_ids_and_bounded_reply_path():
    metadata = {
        "sessionTaskId": "task-real-42",
        "sessionTaskSourceSessionId": "session-origin-7",
    }

    prompt = submit._session_task_dispatch_prompt(metadata)

    assert "task-real-42" in prompt
    assert "session-origin-7" in prompt
    assert (
        'agent_message_tool(target_session="session-origin-7", '
        'thread_id="task-real-42", content="...")'
    ) in prompt
    assert (
        'dispatch_task_tool(task_id="task-real-42", instruction="...")'
    ) in prompt
    assert "wake_target=false" in prompt
    assert "不要再用 `agent_message_tool`" in prompt
    assert "任务登记表" in prompt
    assert submit._session_task_dispatch_prompt({}) == ""
    assert submit._session_task_dispatch_prompt({"sessionTaskId": "task-only"}) == ""
    effective = submit._with_session_task_dispatch_prompt("用户原始任务正文", metadata)
    assert effective.startswith("用户原始任务正文\n\n## 会话任务")
    assert submit._with_session_task_dispatch_prompt("用户原始任务正文", {}) == "用户原始任务正文"
