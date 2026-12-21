"""Session-to-session work. Only the task stores the dispatch relationship.

Sessions own admission, execution, guidance and the journal. The existing task
registry holds the durable request identity and a pointer to the exact turn.
"""
from __future__ import annotations

import hashlib
import threading
import uuid
from datetime import datetime, timezone

from .. import runtime_task_registry as registry
from . import queued_turns

# Serialize retries of the same task, never hold the registry lock over a submit.
_locks = tuple(threading.RLock() for _ in range(64))
_TERMINALS = {"turn_completed": "completed", "turn_interrupted": "stopped", "turn_failed": "failed"}
_LABELS = {"completed": "已完成", "stopped": "已停止", "failed": "失败"}


def _service():
    from .. import session_service
    return session_service


def _lock(task_id):
    return _locks[hash(task_id) % len(_locks)]


def _key(*fields):
    return hashlib.sha256("\0".join(fields).encode()).hexdigest()[:32]


def _owned(state, source):
    return bool(source and state and state.get("kind") == registry.KIND_SESSION_TASK
                and state.get("sourceSessionId") == source)


def _view(state):
    result = {k: state.get(k, "") for k in (
        "taskId", "sourceSessionId", "targetSessionId", "turnId", "agentId", "label",
        "status", "resultSummary", "notificationStatus", "terminalReason", "stopInitiator", "closedAt",
    )}
    result["sessionId"] = state["targetSessionId"]
    result["result"] = state["resultSummary"]
    return result


def _deliver(store, state):
    if not store.apply_completion_fencing(state):
        state.update(status="dropped", terminalReason="stale_branch_generation",
                     lastNotificationDrop={"dropped": state["fencingReason"]}, notificationStatus="dropped")
    else:
        row = queued_turns.enqueue_session_task_result(
            state["sourceSessionId"], task_id=state["taskId"], turn_id=state["turnId"],
            branch_generation=state["branchGeneration"],
            content=f'任务 {state["taskId"]} {_LABELS[state["status"]]}\n{state["resultSummary"]}',
        )
        if row.get("status") == "dropped":
            state["lastNotificationDrop"] = row
            state["notificationStatus"] = "pending" if row.get("dropped") == "queue_full" else "dropped"
        else:
            state["notificationStatus"] = "sent"
    return store.save_state(state)


def _result(s, target, turn_id, event):
    # Never fall back to text from another turn, including on interrupted rework.
    payload = event.payload or {}
    for message in reversed(s._session_ledger_visible_messages(target)):
        if message.get("role") != "assistant" or message.get("turnId") != turn_id:
            continue
        finals = [item.get("text") for item in message.get("turnItems", [])
                  if item.get("phase") == "final_answer" and item.get("text")]
        text = finals[-1] if finals else message.get("content")
        if text:
            return str(text)[:6000]
    return str(payload.get("summary") or payload.get("reason") or payload.get("errorType") or event.status)[:6000]


def _settle(store, state):
    if registry.is_terminal_status(state["status"]):
        if state.get("notificationStatus") == "pending":
            return _deliver(store, state)
        return state
    s = _service()
    target, turn = state["targetSessionId"], state["turnId"]
    if not target or not turn or s._is_session_running(target):
        return state
    events = s._load_session_conversation_events_cached(target)
    event = next((e for e in reversed(events) if e.turn_id == turn and e.event_type in _TERMINALS), None)
    if not event:
        return state
    outcome = _TERMINALS[event.event_type]
    reason = str((event.payload or {}).get("reason") or event.status)
    state.update(status=outcome, turnOutcome=outcome, terminalReason=reason,
                 resultSummary=_result(s, target, turn, event), notificationStatus="pending",
                 completedAt=datetime.now(timezone.utc).isoformat())
    state["turnHistory"][-1]["status"] = outcome
    store.save_state(state)
    return _deliver(store, state)


def notify_dispatch_task_return(session_id: str, *, turn_id: str) -> dict | None:
    # Use only the active index on a normal chat's hot path.
    store = registry.default_store()
    for state in store.active_task_states():
        if state["kind"] != registry.KIND_SESSION_TASK or state.get("targetSessionId") != session_id:
            continue
        task_id = state["taskId"]
        with _lock(task_id):
            current = store.load_state(task_id)
            if current and current.get("turnId") == turn_id:
                return _settle(store, current)
    return None


def dispatch_task(source_session_id: str, *, instruction: str, agent_id: str = "",
                  title: str = "", request_id: str = "", task_id: str = "") -> dict:
    """A retry reuses the same target and submission id, including after a lost ACK."""
    s = _service()
    source = source_session_id.strip()
    if not source or not instruction.strip():
        raise s.SessionValidationError("需要来源会话和任务内容。")
    owner = s.load_session_chat_state(s.PROJECT_ROOT, source)
    if not owner:
        raise s.SessionNotFoundError("找不到发起会话。")
    s._ensure_session_mutable(source, conversation=owner)
    store = registry.default_store()
    request = request_id.strip() or uuid.uuid4().hex
    new = not task_id
    task_id = task_id or "task-" + _key(source, request)
    with _lock(task_id):
        state = store.load_state(task_id)
        if not state and new:
            if not agent_id.strip():
                raise s.SessionValidationError("请选择目标 Agent。")
            state = registry.new_snapshot(kind=registry.KIND_SESSION_TASK, task_id=task_id,
                                          status="queued", source_session_id=source,
                                          label=title.strip() or instruction[:80])
            state.update(agentId=agent_id, targetSessionId="", turnId="", requestId=request,
                         requests={}, turnHistory=[])
            state = store.register_task(state)
        if not _owned(state, source):
            raise s.SessionNotFoundError("任务不属于当前会话。")
        if agent_id and agent_id != state["agentId"]:
            raise s.SessionValidationError("同一任务不能更换执行 Agent。")
        fingerprint = _key(state["agentId"], instruction, title)
        previous = state["requests"].get(request)
        if previous:
            if previous["fingerprint"] != fingerprint:
                raise s.SessionValidationError("同一请求编号不能用于不同任务内容。")
            if previous.get("accepted"):
                return _view(_settle(store, state))
        else:
            if state.get("closedAt"):
                raise s.SessionValidationError("该任务已验收，执行会话已清理。")
            if not store.apply_completion_fencing(state):
                raise s.SessionValidationError("来源会话已经回退。")
            state = _settle(store, state)
            state["requests"][request] = {"fingerprint": fingerprint, "accepted": False}
            store.save_state(state)
        if not state["targetSessionId"]:
            created = s.create_chat_session(
                title=state["label"], agent_id=state["agentId"], created_by="session_task_dispatch",
                conversation_index_kind="hidden", activate=False, lightweight=True,
                session_metadata={"source": "session_task_dispatch"},
                idempotency_key=f"session-task:{task_id}:create",
            )
            state["targetSessionId"] = created.get("sessionId") or created["id"]
            store.save_state(state)
        target = state["targetSessionId"]
        token = f"session-task:{task_id}:{_key(request)}"
        if state["turnId"] and state["status"] == "running":
            control = s._get_session_turn_control(target)
            if not control or control.turn_id != state["turnId"]:
                raise s.SessionBusyError("执行轮次正在切换，请重查原任务。")
            receipt = s.submit_session_guidance(target, instruction, mode="safe", client_submission_id=token)
            state["turnHistory"][-1]["guidances"].append({"instruction": instruction,
                                                           "delivery": receipt.get("guidanceDelivery")})
        else:
            receipt = s.submit_session_message(
                target, instruction, client_submission_id=token, message_source="session_task_dispatch",
                message_metadata={
                    "sessionTaskId": task_id,
                    "sessionTaskSourceSessionId": source,
                },
                include_started_turn_id=True, lightweight_response=True,
            )
            turn = receipt.get("startedTurnId") or receipt.get("turnId")
            if not turn:
                raise s.SessionValidationError("任务尚未确认执行轮次，请使用原请求编号重试。")
            state.update(turnId=turn, status="running", stopInitiator=None, completedAt="",
                         resultSummary="", notificationStatus="", terminalReason="")
            state["turnHistory"].append({"turnId": turn, "guidances": [], "status": "running"})
        state["requests"][request]["accepted"] = True
        return _view(_settle(store, store.save_state(state)))


def get_tasks(source_session_id: str, task_id: str = "") -> dict:
    store = registry.default_store()
    rows = [store.load_state(task_id)] if task_id else store.iter_task_states()
    tasks = []
    for row in rows:
        if _owned(row, source_session_id):
            with _lock(row["taskId"]):
                state = _settle(store, store.load_state(row["taskId"]))
                tasks.append(_view(state))
    return {"tasks": tasks, "count": len(tasks), **({"task": tasks[0] if tasks else None} if task_id else {})}


def wait_task(source_session_id: str, task_id: str, timeout_seconds: float = 5) -> dict:
    store = registry.default_store()
    state = store.load_state(task_id)
    if not _owned(state, source_session_id):
        return {"status": "not_found", "task": None}
    with _lock(task_id):
        state = _settle(store, store.load_state(task_id))
    if not registry.is_terminal_status(state["status"]):
        store.wait_for_terminal(task_id, timeout_seconds=max(0, min(30, timeout_seconds)))
    task = get_tasks(source_session_id, task_id)["task"]
    done = registry.is_terminal_status(task["status"])
    return {**task, "done": done, "timedOut": not done, "task": task}


def cancel_task(source_session_id: str, task_id: str) -> dict:
    store = registry.default_store()
    with _lock(task_id):
        state = store.load_state(task_id)
        if not _owned(state, source_session_id):
            return {"status": "not_found", "accepted": False}
        state = _settle(store, state)
        if state["status"] != "running" or not state["turnId"]:
            return {**_view(state), "accepted": False}
        ack = _service().request_stop_session_turn(
            state["targetSessionId"], expected_turn_id=state["turnId"],
            fast_ack=True, cascade=False, stop_reason="session_task_cancelled",
        )
        accepted = ack.get("status") not in {"idle", "not_running", "turn_mismatch", "stale"}
        if accepted:
            state = store.request_stop(task_id, "user") or state
        return {**_view(state), "accepted": accepted}


def finish_task(source_session_id: str, task_id: str) -> dict:
    """Accept a result and retire only the workspace created by this dispatch."""
    store = registry.default_store()
    with _lock(task_id):
        state = store.load_state(task_id)
        if not _owned(state, source_session_id):
            return {"status": "not_found", "accepted": False}
        state = _settle(store, state)
        if not registry.is_terminal_status(state["status"]):
            return {**_view(state), "accepted": False}
        if not state.get("closedAt"):
            s = _service()
            try:
                s.delete_chat_session_lightweight(state["targetSessionId"])
            except s.SessionNotFoundError:
                pass  # A retry after a lost deletion acknowledgement.
            state["closedAt"] = datetime.now(timezone.utc).isoformat()
            store.save_state(state)
        queued_turns.consume_session_task_result(
            state["sourceSessionId"], task_id=state["taskId"], turn_id=state["turnId"]
        )
        return {**_view(state), "accepted": True}
