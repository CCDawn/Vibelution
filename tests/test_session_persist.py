"""Focused tests for session persist slice."""

from __future__ import annotations

import json
import threading

import pytest

from core.infrastructure import developer_sandbox
from core.ui.chat_state import load_session_chat_state, save_session_chat_state
from core.web.services import session_service
from core.web.services.session import persist
from tests.helpers.web_chat_state import _seed_chat_state


@pytest.fixture(autouse=True)
def _isolated_data_home(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "operator-data"))
    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: False)


def _chat_state_lock_held() -> bool:
    lock = session_service._CHAT_STATE_LOCK
    return bool(getattr(lock._local, "transactions", None))


def test_facade_reexports_persist_entrypoints() -> None:
    assert session_service._persist_session_turn_result is persist._persist_session_turn_result
    assert session_service._persist_session_turn_failure is persist._persist_session_turn_failure
    assert session_service._persist_session_turn_runtime_error is persist._persist_session_turn_runtime_error
    assert (
        session_service._ensure_session_turn_terminal_fallback
        is persist._ensure_session_turn_terminal_fallback
    )


def test_persist_turn_result_noop_when_conversation_missing(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_is_session_turn_current", lambda sid, tid: True)
    monkeypatch.setattr(session_service, "load_session_chat_state", lambda _root, _sid: None)

    # Must return without raising when conversation is gone.
    receipt = persist._persist_session_turn_result(
        "missing-session",
        {"status": "completed", "summary": "ok", "raw_output": "ok"},
        turn_id="turn-x",
    )
    assert receipt is None


def test_persist_turn_result_skips_stale_turn(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        session_service,
        "load_chat_state",
        lambda _root: {"conversations": [{"id": "s1"}]},
    )
    monkeypatch.setattr(
        session_service,
        "_find_conversation_entry",
        lambda payload, sid: {"id": sid},
    )
    monkeypatch.setattr(session_service, "_is_session_turn_current", lambda sid, tid: False)
    called: list[str] = []
    monkeypatch.setattr(
        session_service,
        "_session_ledger_visible_messages",
        lambda sid: called.append("ledger") or [],
    )

    receipt = persist._persist_session_turn_result(
        "s1",
        {"status": "completed", "summary": "ok", "raw_output": "ok"},
        turn_id="stale",
    )
    assert receipt is None
    assert called == []


def test_result_tool_recovery_prefers_call_id_over_same_name_ordinal(monkeypatch) -> None:
    appended: list[dict] = []
    monkeypatch.setattr(session_service, "load_conversation_events", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(
        session_service,
        "conversation_turn_items_from_events",
        lambda *_args, **_kwargs: [{
            "kind": "tool_call",
            "toolName": "grep_search_tool",
            "callId": "call-existing",
        }],
    )
    monkeypatch.setattr(
        session_service,
        "_append_session_conversation_event",
        lambda *_args, **kwargs: appended.append(kwargs),
    )

    persist._append_missing_canonical_result_items(
        "session-1",
        "turn-1",
        {
            "toolCalls": [
                {"name": "grep_search_tool", "callId": "call-new", "status": "completed", "result": "new"},
                {"name": "grep_search_tool", "callId": "call-existing", "status": "completed", "result": "old"},
            ],
        },
    )

    assert [item["payload"]["callId"] for item in appended] == ["call-new"]


def test_latest_client_submission_id_follows_the_current_user_turn() -> None:
    messages = [
        {"role": "user", "metadata": {"turnId": "turn-old", "clientSubmissionId": "submission-old"}},
        {"role": "user", "metadata": {"turnId": "turn-live", "clientSubmissionId": "submission-live"}},
    ]

    assert persist._latest_client_submission_id(messages, "turn-live") == "submission-live"


def test_persist_turn_result_keeps_sibling_and_releases_lock_before_journal(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_chat_state(
        tmp_path,
        conversations=[
            {
                "conversation_id": "session-a",
                "title": "A",
                "last_turn_status": "running",
                "updated_at": "2026-05-18T12:00:00",
                "messages": [{"role": "user", "content": "go", "timestamp": "2026-05-18T11:55:00"}],
            },
            {
                "conversation_id": "session-b",
                "title": "B",
                "last_turn_status": "ready",
                "updated_at": "2026-05-18T12:00:00",
                "messages": [{"role": "user", "content": "idle", "timestamp": "2026-05-18T11:55:00"}],
            },
        ],
    )
    session_service._set_session_running("session-a", True, turn_id="turn-a")
    full_saves: list[str] = []
    original_save_chat_state = session_service.save_chat_state
    monkeypatch.setattr(
        session_service,
        "save_chat_state",
        lambda *args, **kwargs: full_saves.append("save") or original_save_chat_state(*args, **kwargs),
    )

    journal_started = threading.Event()
    sibling_saved = threading.Event()
    held_during_journal: list[bool] = []
    original_append = session_service._append_session_conversation_event

    def journal_after_lock(*args, **kwargs):
        held_during_journal.append(_chat_state_lock_held())
        journal_started.set()
        assert sibling_saved.wait(timeout=2.0)
        return original_append(*args, **kwargs)

    monkeypatch.setattr(session_service, "_append_session_conversation_event", journal_after_lock)

    errors: list[BaseException] = []

    def persist_a() -> None:
        try:
            persist._persist_session_turn_result(
                "session-a",
                {"status": "completed", "summary": "done", "raw_output": "done"},
                turn_id="turn-a",
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    persist_thread = threading.Thread(target=persist_a)
    persist_thread.start()
    assert journal_started.wait(timeout=5.0)
    save_session_chat_state(
        tmp_path,
        "session-b",
        {
            "conversation_id": "session-b",
            "title": "B",
            "last_turn_status": "running",
        },
    )
    sibling_saved.set()
    persist_thread.join(timeout=5.0)

    assert errors == []
    assert not persist_thread.is_alive()
    assert full_saves == []
    assert held_during_journal
    assert held_during_journal == [False] * len(held_during_journal)
    assert load_session_chat_state(tmp_path, "session-a")["last_turn_status"] == "ready"
    assert load_session_chat_state(tmp_path, "session-b")["last_turn_status"] == "running"
    assert load_session_chat_state(tmp_path, "session-b")["title"] == "B"


def test_commit_session_turn_runtime_state_preserves_concurrent_same_session_fields(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    save_session_chat_state(
        tmp_path,
        "session-a",
        {
            "conversation_id": "session-a",
            "title": "Before",
            "last_turn_status": "running",
            "last_turn_error": {"message": "old"},
        },
    )
    previous = load_session_chat_state(tmp_path, "session-a")
    assert previous is not None
    desired = dict(previous)
    desired["last_turn_status"] = "ready"
    desired.pop("last_turn_error", None)

    save_session_chat_state(
        tmp_path,
        "session-a",
        {
            **previous,
            "title": "Renamed concurrently",
            "operatorNote": "keep",
        },
    )

    assert persist._commit_session_turn_runtime_state(
        "session-a",
        desired,
        previous_conversation=previous,
    ) is True
    stored = load_session_chat_state(tmp_path, "session-a")
    assert stored is not None
    assert stored["title"] == "Renamed concurrently"
    assert stored["operatorNote"] == "keep"
    assert stored["last_turn_status"] == "ready"
    assert "last_turn_error" not in stored


_PAYLOAD_PROTOCOL_ERROR = "payload_protocol_error: duplicate tool call id"


def _seed_running_session(tmp_path, session_id: str, turn_id: str) -> None:
    save_session_chat_state(
        tmp_path,
        session_id,
        {
            "conversation_id": session_id,
            "title": "T",
            "last_turn_status": "running",
            "updated_at": "2026-08-27T12:00:00",
        },
    )
    session_service._set_session_running(session_id, True, turn_id=turn_id)


@pytest.mark.parametrize(("result", "expected"), [
    ({"status": "completed", "summary": "已记录", "tool_call_count": 1,
      "tool_trace": [{"name": "todo_write", "status": "done"}]}, "completed"),
    ({"status": "paused_limit", "summary": "保留进度", "outcome": "progress"}, "paused_limit"),
    ({"status": "completed", "summary": "任务已完成"}, "completed"),
    ({"status": "failed", "summary": "provider_protocol_error: HTTP 429 rate limit exceeded",
      "error": "provider_protocol_error: HTTP 429 rate limit exceeded"}, "failed_provider"),
])
def test_persist_returns_only_the_committed_terminal_verdict(tmp_path, monkeypatch, result, expected):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "receipt-session", "receipt-turn")
    original_status = result["status"]
    receipt = persist._persist_session_turn_result("receipt-session", result, turn_id="receipt-turn")
    events = session_service._load_session_conversation_events_cached("receipt-session")
    terminal = events[-1]
    assert terminal.status == expected
    assert receipt == {
        "turnId": terminal.turn_id,
        "finalStatus": terminal.status,
        "terminalReason": load_session_chat_state(tmp_path, "receipt-session")["last_turn_terminal_reason"],
    }
    assert result["status"] == original_status
    # A second persist is a no-op, not a new authority for the old result.
    assert persist._persist_session_turn_result("receipt-session", result, turn_id="receipt-turn") is None


@pytest.mark.parametrize("text", [
    "已修复 prompt_cache_unsupported",
    "provider_protocol_error: HTTP 429 rate limit exceeded",
    "已生成图片。",
])
def test_completed_reply_preserves_text_in_model_history(tmp_path, monkeypatch, text):
    from core.chat.conversation_invariant import canonical_conversation_messages_from_events

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-a", "turn-a")
    session_service._append_session_conversation_event(
        "session-a", "turn-a", session_service.EVENT_USER_MESSAGE, status="recorded",
        payload={"content": "请汇报本轮结果。"},
        source="submit_session_message",
    )

    receipt = persist._persist_session_turn_result(
        "session-a", {"status": "completed", "summary": text}, turn_id="turn-a",
    )

    assert receipt["finalStatus"] == "completed"
    state = load_session_chat_state(tmp_path, "session-a")
    assert not state.get("last_turn_error")
    events = session_service._load_session_conversation_events_cached("session-a")
    history = session_service._history_messages_for_agent_seed(
        canonical_conversation_messages_from_events(events),
    )
    assert any(item["role"] == "assistant" and item["content"] == text for item in history)


def test_persist_turn_result_provider_protocol_error_keeps_error_out_of_journal(
    tmp_path,
    monkeypatch,
) -> None:
    """A payload-protocol failure is turn metadata, never model-visible dialogue."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-a", "turn-a")

    persist._persist_session_turn_result(
        "session-a",
        {
            "status": "failed",
            "summary": _PAYLOAD_PROTOCOL_ERROR,
            "raw_output": _PAYLOAD_PROTOCOL_ERROR,
            "error": _PAYLOAD_PROTOCOL_ERROR,
        },
        turn_id="turn-a",
    )

    events = session_service._load_session_conversation_events_cached("session-a")
    assistant_events = [event for event in events if event.event_type == session_service.EVENT_ASSISTANT_MESSAGE]
    assert assistant_events == []
    failed_events = [event for event in events if event.event_type == session_service.EVENT_TURN_FAILED]
    assert len(failed_events) == 1
    assert failed_events[0].payload.get("errorType") == "provider_protocol_error"
    assert "duplicate tool call id" in str(failed_events[0].payload.get("rawError") or "")
    from core.chat.turn_journal import event_has_model_projection

    model_visible_text = " ".join(
        str((event.payload or {}).get("content") or (event.payload or {}).get("text") or "")
        for event in events
        if event_has_model_projection(event)
    )
    assert "payload_protocol_error" not in model_visible_text

    stored = load_session_chat_state(tmp_path, "session-a")
    assert stored is not None
    assert stored.get("last_turn_status") == "failed"
    assert stored.get("last_turn_error")


@pytest.mark.parametrize(
    ("phase", "outcome", "expected"),
    [
        ("final_answer", "", "completed"),
        ("commentary", "", "completed"),
        ("final_answer", "progress", "needs_continue"),
    ],
)
def test_short_tool_reply_uses_explicit_outcome(tmp_path, monkeypatch, phase, outcome, expected):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-a", "turn-a")
    text = "运行输出为 324。"
    session_service._append_session_conversation_event(
        "session-a", "turn-a", session_service.EVENT_ASSISTANT_ITEM_COMMITTED, status="completed",
        payload={"kind": "assistant_message", "channel": "answer", "phase": phase, "text": text},
        source="canonical_turn_outcome",
    )
    persist._persist_session_turn_result(
        "session-a",
        {"status": "completed", "summary": text, "raw_output": text, "outcome": outcome,
         "tool_call_count": 3, "tool_trace": [{"name": "cli_tool", "result_preview": "324"}]},
        turn_id="turn-a",
    )
    stored = load_session_chat_state(tmp_path, "session-a")
    assert stored["last_turn_status"] == ("ready" if expected == "completed" else expected)
    assert stored["last_turn_terminal_reason"] == ("success" if expected == "completed" else expected)
    terminal = session_service._load_session_conversation_events_cached("session-a")[-1]
    assert terminal.status == expected


def test_persist_turn_result_provider_failure_after_final_answer_keeps_turn_completed(
    tmp_path,
    monkeypatch,
) -> None:
    """A late provider error must not overwrite a turn that already answered."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-a", "turn-a")
    session_service._append_session_conversation_event(
        "session-a",
        "turn-a",
        session_service.EVENT_ASSISTANT_ITEM_COMMITTED,
        status="completed",
        payload={
            "kind": "assistant_message",
            "channel": "answer",
            "phase": "final_answer",
            "text": "已完成排查，结论：无需修改。",
        },
        source="canonical_turn_outcome",
    )

    persist._persist_session_turn_result(
        "session-a",
        {
            "status": "failed",
            "summary": _PAYLOAD_PROTOCOL_ERROR,
            "raw_output": _PAYLOAD_PROTOCOL_ERROR,
            "error": _PAYLOAD_PROTOCOL_ERROR,
        },
        turn_id="turn-a",
    )

    events = session_service._load_session_conversation_events_cached("session-a")
    terminal_types = [
        event.event_type
        for event in events
        if event.event_type in {session_service.EVENT_TURN_FAILED, session_service.EVENT_TURN_COMPLETED}
    ]
    assert terminal_types == [session_service.EVENT_TURN_COMPLETED]
    final_answers = [
        item
        for item in session_service.conversation_turn_items_from_events(events, turn_id="turn-a")
        if item.get("phase") == "final_answer"
    ]
    assert final_answers and "无需修改" in str(final_answers[0].get("text") or "")

    stored = load_session_chat_state(tmp_path, "session-a")
    assert stored is not None
    assert stored.get("last_turn_status") == "ready"
    assert not stored.get("last_turn_error")


def test_persist_turn_result_provider_failure_allows_next_turn_reconcile(
    tmp_path,
    monkeypatch,
) -> None:
    """After a clean provider-failure persist, the next turn's seed matches the ledger."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-a", "turn-a")
    session_service._append_session_conversation_event(
        "session-a",
        "turn-a",
        session_service.EVENT_USER_MESSAGE,
        status="recorded",
        payload={"role": "user", "content": "执行资料搜集任务", "turnId": "turn-a"},
        source="submit_session_message",
    )

    persist._persist_session_turn_result(
        "session-a",
        {
            "status": "failed",
            "summary": _PAYLOAD_PROTOCOL_ERROR,
            "raw_output": _PAYLOAD_PROTOCOL_ERROR,
            "error": _PAYLOAD_PROTOCOL_ERROR,
        },
        turn_id="turn-a",
    )

    from core.chat.conversation_invariant import canonical_conversation_messages_from_events
    from core.infrastructure.runtime_input import build_chat_user_message
    from core.orchestration.turn_message_assembly import (
        reconcile_chat_messages_with_ledger,
        ledger_seeded_history_fingerprint,
    )

    events = session_service._load_session_conversation_events_cached("session-a")
    historical = canonical_conversation_messages_from_events(events, current_turn_id="turn-b")
    assert historical, "seed history must survive a failed turn"
    assert all("payload_protocol_error" not in str(item.get("content") or "") for item in historical)

    seeded = [
        build_chat_user_message("执行资料搜集任务"),
        build_chat_user_message("继续下一步"),
    ]
    reconciled = reconcile_chat_messages_with_ledger(
        seeded,
        events,
        turn_id="turn-b",
        strict=True,
    )
    assert reconciled == seeded
    stamped = ledger_seeded_history_fingerprint(events, turn_id="turn-b")
    assert stamped


def test_operator_knowledge_budget_failure_is_recorded_in_terminal_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-a", "turn-a")
    problem_code = "operator_knowledge_budget_exhausted"

    persist._persist_session_turn_result(
        "session-a",
        {
            "status": "failed",
            "summary": "Challenge invocation token budget is exhausted.",
            "llm_failure": {"category": "budget_exhausted", "reason_code": problem_code},
        },
        turn_id="turn-a",
    )

    events = session_service._load_session_conversation_events_cached("session-a")
    terminal = next(e for e in events if e.event_type == session_service.EVENT_TURN_FAILED)
    assert terminal.payload["terminalProblemCode"] == problem_code
    snapshot = session_service.get_session_turn_completion_snapshot("session-a", "turn-a")
    assert snapshot["terminalStatus"] == "failed_runtime"
    assert snapshot["terminalProblemCode"] == problem_code


def test_journal_poisoning_assistant_message_breaks_next_turn_reconcile(
    tmp_path,
    monkeypatch,
) -> None:
    """Pin the poisoning mechanism: a raw-error assistant item fails reconciliation."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-a", "turn-a")
    session_service._append_session_conversation_event(
        "session-a",
        "turn-a",
        session_service.EVENT_USER_MESSAGE,
        status="recorded",
        payload={"role": "user", "content": "执行资料搜集任务", "turnId": "turn-a"},
        source="submit_session_message",
    )
    # Simulate the production poisoning frame: raw error text committed as a
    # model-visible assistant message (journal seq 232 of the incident).
    session_service._append_session_conversation_event(
        "session-a",
        "turn-a",
        session_service.EVENT_ASSISTANT_MESSAGE,
        status="needs_continue",
        payload={"role": "assistant", "content": _PAYLOAD_PROTOCOL_ERROR},
        source="persist_session_turn_result",
    )

    from core.chat.conversation_invariant import canonical_conversation_messages_from_events
    from core.infrastructure.runtime_input import build_chat_user_message
    from core.orchestration.turn_message_assembly import TurnJournalReplayError, reconcile_chat_messages_with_ledger

    events = session_service._load_session_conversation_events_cached("session-a")
    historical = canonical_conversation_messages_from_events(events, current_turn_id="turn-b")
    assert any(_PAYLOAD_PROTOCOL_ERROR in str(item.get("content") or "") for item in historical)

    # The seed pipeline omits provider-error assistant text, so the seeded
    # history lacks the poisoned frame while the ledger reconstruction keeps
    # it — exactly the drift that produced the production incident.
    seeded = [
        build_chat_user_message("执行资料搜集任务"),
        build_chat_user_message("继续下一步"),
    ]
    with pytest.raises(TurnJournalReplayError) as exc_info:
        reconcile_chat_messages_with_ledger(seeded, events, turn_id="turn-b", strict=True)
    assert exc_info.value.error_type == "ledger_history_mismatch"


def test_persist_turn_result_completed_still_journals_assistant_message(
    tmp_path,
    monkeypatch,
) -> None:
    """The fix only diverts failures; successful replies keep their journal frame."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-a", "turn-a")

    persist._persist_session_turn_result(
        "session-a",
        {"status": "completed", "summary": "已完成资料搜集。", "raw_output": "已完成资料搜集。"},
        turn_id="turn-a",
    )

    events = session_service._load_session_conversation_events_cached("session-a")
    assistant_events = [event for event in events if event.event_type == session_service.EVENT_ASSISTANT_MESSAGE]
    assert len(assistant_events) == 1
    assert "已完成资料搜集。" in str(assistant_events[0].payload.get("content") or "")


def test_persist_needs_continue_preserves_directory_terminal_status(tmp_path, monkeypatch):
    from core.web.services.session import directory_bridge

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-a", "turn-a")
    writes = []
    monkeypatch.setattr(directory_bridge, "touch_directory_session_safe", lambda *args, **kwargs: writes.append(kwargs))
    persist._persist_session_turn_result(
        "session-a", {"status": "needs_continue", "summary": "", "raw_output": ""}, turn_id="turn-a",
    )
    assert writes[-1]["status"] == "needs_continue"


def test_persist_challenge_deadline_cancel_is_not_ready_or_success(
    tmp_path,
    monkeypatch,
) -> None:
    """Challenge deadline cancellation remains a failure-terminal projection."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-a", "turn-a")

    persist._persist_session_turn_result(
        "session-a",
        {
            "status": "stopped",
            "summary": "",
            "raw_output": "",
            "stop_requested": True,
            "stop_reason": "challenge_logical_task_deadline_exhausted",
        },
        turn_id="turn-a",
    )

    stored = load_session_chat_state(tmp_path, "session-a")
    assert stored is not None
    assert stored["last_turn_status"] == "cancelled"
    assert stored["last_turn_terminal_problem_code"] == "challenge_logical_task_deadline_exhausted"
    assert stored["last_turn_terminal_reason"] == "challenge_logical_task_deadline_exhausted"

    snapshot = session_service.get_session_turn_completion_snapshot("session-a", "turn-a")
    assert snapshot["terminal"] is True
    assert snapshot["terminalStatus"] == "cancelled"
    assert snapshot["terminalStatus"] != "ready"
    assert snapshot["terminalProblemCode"] == "challenge_logical_task_deadline_exhausted"
    assert snapshot["terminalReason"] == "challenge_logical_task_deadline_exhausted"

    from core.web.services.team_workflow.research_runtime.agent_turn_completion import (
        wait_for_agent_turn_terminal,
    )

    with pytest.raises(RuntimeError) as raised:
        wait_for_agent_turn_terminal("session-a", "turn-a", timeout_ms=1, poll_ms=1)
    detail = json.loads(str(raised.value))
    assert detail["terminalStatus"] == "cancelled"
    assert detail["terminalProblemCode"] == "challenge_logical_task_deadline_exhausted"

    events = session_service._load_session_conversation_events_cached("session-a")
    assert any(event.event_type == session_service.EVENT_TURN_INTERRUPTED for event in events)


def test_persist_turn_result_drops_result_when_turn_already_settled(
    tmp_path,
    monkeypatch,
) -> None:
    """A settled turn keeps its single terminal when a late result arrives.

    Restart reconciliation (``detail_loaded_after_restart``) closes an open turn
    while the worker may still be finishing. Persisting that result would be
    rejected by the journal guard and escalate into a second terminal event.
    """

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-a", "turn-a")
    session_service._append_session_conversation_event(
        "session-a",
        "turn-a",
        session_service.EVENT_TURN_INTERRUPTED,
        status="interrupted",
        payload={"reason": "detail_loaded_after_restart"},
        source="reconcile_stale_session_ledger",
    )
    from core.web.services.session import live_output

    with live_output._SESSION_LIVE_OUTPUTS_LOCK:
        live_output._SESSION_LIVE_OUTPUTS["session-a"] = live_output.SessionLiveOutputState(
            session_id="session-a",
            turn_id="turn-b",
            content="new turn still streaming",
        )

    persist._persist_session_turn_result(
        "session-a",
        {"status": "completed", "summary": "迟到的结果", "raw_output": "迟到的结果"},
        turn_id="turn-a",
    )

    events = session_service._load_session_conversation_events_cached("session-a")
    terminals = [
        event.event_type
        for event in events
        if event.event_type in (
            session_service.EVENT_TURN_COMPLETED,
            session_service.EVENT_TURN_FAILED,
            session_service.EVENT_TURN_INTERRUPTED,
        )
    ]
    assert terminals == [session_service.EVENT_TURN_INTERRUPTED]
    assert [
        event for event in events if event.event_type == session_service.EVENT_ASSISTANT_MESSAGE
    ] == []
    live_output = session_service._snapshot_session_live_output("session-a")
    assert live_output is not None
    assert live_output.turn_id == "turn-b"
    assert live_output.content == "new turn still streaming"
    session_service._clear_session_live_output("session-a", turn_id="turn-b")


def test_persist_turn_failure_does_not_add_second_terminal(tmp_path, monkeypatch) -> None:
    """A late failure never overwrites an already-settled turn's outcome."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-a", "turn-a")
    session_service._append_session_conversation_event(
        "session-a",
        "turn-a",
        session_service.EVENT_TURN_INTERRUPTED,
        status="interrupted",
        payload={"reason": "detail_loaded_after_restart"},
        source="reconcile_stale_session_ledger",
    )

    persist._persist_session_turn_failure(
        "session-a",
        {"turn_id": "turn-a"},
        ValueError(
            "Cannot append assistant_item_committed after terminal event "
            "for turn turn-a."
        ),
    )

    events = session_service._load_session_conversation_events_cached("session-a")
    assert [
        event for event in events if event.event_type == session_service.EVENT_TURN_FAILED
    ] == []
    assert (
        len([event for event in events if event.event_type == session_service.EVENT_TURN_INTERRUPTED])
        == 1
    )
    stored = load_session_chat_state(tmp_path, "session-a")
    assert stored is not None
    assert stored.get("last_turn_status") != "failed"


def test_persist_operator_stop_keeps_existing_ready_semantics(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_is_session_stop_requested", lambda _sid: True)
    _seed_running_session(tmp_path, "session-a", "turn-a")

    persist._persist_session_turn_result(
        "session-a",
        {
            "status": "stopped",
            "summary": "",
            "raw_output": "",
            "stop_requested": True,
            "stop_reason": "operator_requested_stop",
        },
        turn_id="turn-a",
    )

    stored = load_session_chat_state(tmp_path, "session-a")
    assert stored is not None
    assert stored["last_turn_status"] == "ready"
    assert stored["last_turn_terminal_reason"] == "stopped_by_user"
    assert "last_turn_terminal_problem_code" not in stored


def test_late_operator_stop_keeps_completed_capture_history(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_is_session_stop_requested", lambda _sid: True)
    monkeypatch.setattr(session_service, "ChatDatasetCaptureService", lambda **kw: SimpleNamespace(should_capture_mode=lambda mode: True))
    _seed_running_session(tmp_path, "late-stop", "turn-current")
    for turn_id in ("turn-old-a", "turn-old-b", "turn-current"):
        session_service._append_session_conversation_event(
            "late-stop", turn_id, session_service.EVENT_USER_MESSAGE,
            payload={"content": turn_id}, source="test",
        )
        if turn_id != "turn-current":
            session_service._append_session_conversation_event(
                "late-stop", turn_id, session_service.EVENT_ASSISTANT_MESSAGE,
                payload={"content": f"answer {turn_id}"}, source="test",
            )
    before = session_service._build_chat_turn_records_from_messages(
        session_service._session_ledger_visible_messages("late-stop")
    )
    captured = []
    monkeypatch.setattr(
        session_service, "_capture_session_chat_candidate",
        lambda sid, messages: captured.extend(session_service._build_chat_turn_records_from_messages(messages)),
    )
    receipt = persist._persist_session_turn_result(
        "late-stop", {"status": "completed", "summary": "finished", "raw_output": "finished"},
        turn_id="turn-current",
    )
    assert receipt["finalStatus"] == "completed"
    assert len(before) == 2
    assert captured[:2] == before
    assert len(captured) == 3


def test_persist_provider_failure_lands_usage_fact(tmp_path, monkeypatch) -> None:
    """A failed_provider turn carries its attempt's usage like a success does."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-usage", "turn-usage")
    usage_events: list[tuple[str, str, object]] = []
    monkeypatch.setattr(
        session_service,
        "_record_session_llm_usage_event",
        lambda session_id, turn_id, usage: usage_events.append((session_id, turn_id, usage)),
    )

    persist._persist_session_turn_result(
        "session-usage",
        {
            "status": "failed",
            "summary": _PAYLOAD_PROTOCOL_ERROR,
            "raw_output": _PAYLOAD_PROTOCOL_ERROR,
            "error": _PAYLOAD_PROTOCOL_ERROR,
            "llm_usage": {
                "source": "provider_usage",
                "input_tokens": 90,
                "output_tokens": 30,
            },
        },
        turn_id="turn-usage",
    )

    assert len(usage_events) == 1
    assert usage_events[0][0] == "session-usage"
    assert usage_events[0][1] == "turn-usage"
    landed = usage_events[0][2]
    assert landed is not None
    assert landed["source"] == "provider_usage"
    assert landed["inputTokens"] == 90
    assert landed["outputTokens"] == 30
    events = session_service._load_session_conversation_events_cached("session-usage")
    failed_events = [event for event in events if event.event_type == session_service.EVENT_TURN_FAILED]
    assert len(failed_events) == 1
    payload_usage = failed_events[0].payload.get("llmUsage")
    assert payload_usage is not None
    assert payload_usage["source"] == "provider_usage"
    assert payload_usage["inputTokens"] == 90
    assert payload_usage["outputTokens"] == 30


def test_persist_provider_failure_without_usage_records_zero_fact(tmp_path, monkeypatch) -> None:
    """Provider gave no usage: honest zero-value fact, never invented numbers."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-zero", "turn-zero")
    usage_events: list[object] = []
    monkeypatch.setattr(
        session_service,
        "_record_session_llm_usage_event",
        lambda _session_id, _turn_id, usage: usage_events.append(usage),
    )

    persist._persist_session_turn_result(
        "session-zero",
        {
            "status": "failed",
            "summary": _PAYLOAD_PROTOCOL_ERROR,
            "raw_output": _PAYLOAD_PROTOCOL_ERROR,
            "error": _PAYLOAD_PROTOCOL_ERROR,
        },
        turn_id="turn-zero",
    )

    # None rides into the usage event: source "missing", token counts unknown.
    assert usage_events == [None]
    events = session_service._load_session_conversation_events_cached("session-zero")
    failed_events = [event for event in events if event.event_type == session_service.EVENT_TURN_FAILED]
    assert len(failed_events) == 1
    payload_usage = failed_events[0].payload.get("llmUsage")
    assert payload_usage is not None
    assert payload_usage["source"] == "missing"
    assert payload_usage["inputTokens"] == 0
    assert payload_usage["outputTokens"] == 0


def test_persist_turn_failure_records_zero_usage_fact(tmp_path, monkeypatch) -> None:
    """Worker exception path: the attempt happened, per-turn totals unknown."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-fail", "turn-fail")
    usage_events: list[object] = []
    monkeypatch.setattr(
        session_service,
        "_record_session_llm_usage_event",
        lambda _session_id, _turn_id, usage: usage_events.append(usage),
    )

    persist._persist_session_turn_failure(
        "session-fail",
        {"turn_id": "turn-fail"},
        RuntimeError("boom"),
    )

    assert usage_events == [None]
    events = session_service._load_session_conversation_events_cached("session-fail")
    failed_events = [event for event in events if event.event_type == session_service.EVENT_TURN_FAILED]
    assert len(failed_events) == 1
    payload_usage = failed_events[0].payload.get("llmUsage")
    assert payload_usage is not None
    assert payload_usage["source"] == "missing"
    assert payload_usage["totalTokens"] == 0


def test_persist_stopped_turn_lands_folded_usage(tmp_path, monkeypatch) -> None:
    """A cooperatively stopped turn keeps the usage its invocation reported."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    _seed_running_session(tmp_path, "session-stopped", "turn-stopped")
    usage_events: list[object] = []
    monkeypatch.setattr(
        session_service,
        "_record_session_llm_usage_event",
        lambda _session_id, _turn_id, usage: usage_events.append(usage),
    )

    persist._persist_session_turn_result(
        "session-stopped",
        {
            "status": "stopped",
            "summary": "",
            "raw_output": "",
            "stop_requested": True,
            "stop_reason": "user_requested",
            "tool_call_count": 0,
            "tool_trace": [],
            "llm_usage": {
                "source": "provider_usage",
                "input_tokens": 12,
                "output_tokens": 8,
            },
        },
        turn_id="turn-stopped",
    )

    assert usage_events
    landed = usage_events[0]
    assert landed is not None
    assert landed["source"] == "provider_usage"
    assert landed["totalTokens"] == 20
    events = session_service._load_session_conversation_events_cached("session-stopped")
    interrupted_events = [
        event for event in events if event.event_type == session_service.EVENT_TURN_INTERRUPTED
    ]
    assert len(interrupted_events) == 1
    payload_usage = interrupted_events[0].payload.get("llmUsage")
    assert payload_usage is not None
    assert payload_usage["inputTokens"] == 12
    assert payload_usage["outputTokens"] == 8


def test_provider_failure_message_carries_llm_usage_metadata() -> None:
    """The failure DTO embeds the attempt's usage so the timeline can show it."""

    message = session_service._make_provider_failure_chat_message(
        {"message": "boom", "timestamp": "2026-09-29T00:00:00Z"},
        error_type="server_error",
        turn_id="turn-dto",
        llm_usage={
            "source": "provider_usage",
            "input_tokens": 7,
            "output_tokens": 3,
        },
    )
    assert message["metadata"]["llmUsage"]["inputTokens"] == 7

    plain = session_service._make_provider_failure_chat_message(
        {"message": "boom", "timestamp": "2026-09-29T00:00:00Z"},
        error_type="server_error",
        turn_id="turn-dto",
    )
    assert "llmUsage" not in (plain.get("metadata") or {})
