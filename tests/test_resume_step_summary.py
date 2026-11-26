"""Resume step summary (startup sweep resume prompt with a step checklist).

Locks the contract that a resumed interrupted turn tells the model where the
break happened instead of letting the verbatim resubmitted prompt drive a
full redo:

- the pure summary builder distills the interrupted turn's journal events
  into a bounded step summary (completed tool calls with top names, aborted
  calls, optional ``pause`` step-boundary info) plus an explicit
  continue-from-the-break instruction;
- the ``session_recovery_resumed`` row carries that summary exactly once in
  the model-visible replay, the resubmitted prompt stays verbatim, and the
  replayed context still contains the interrupted turn's tool calls/results;
- ``VIBELUTION_RESUME_STEP_SUMMARY=0`` falls back to the pre-existing plain
  status text, and a turn without tool activity never grows an invented
  checklist.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core.chat.turn_journal import (
    EVENT_SESSION_RECOVERY_RESUMED,
    EVENT_TOOL_CALL_STARTED,
    EVENT_TOOL_RESULT,
    EVENT_TURN_INTERRUPTED,
    EVENT_TURN_STARTED,
    EVENT_USER_MESSAGE,
    TurnJournalEvent,
    append_turn_event,
    load_turn_events,
    model_visible_messages_from_events,
)
from core.infrastructure import developer_sandbox
from core.runtime_manager.work_run_store import WorkRunStore
from core.ui.chat_state import save_chat_state
from core.web.services import session_service
from core.web.services.session import startup_recovery
from core.web.services.session.resume_step_summary import (
    RESUME_STEP_SUMMARY_ENV,
    build_resume_step_summary,
    resume_step_summary_enabled,
    turn_interrupted_payload,
)

SESSION_ID = "session-resume-summary"
ORIGINAL_TURN_ID = "turn-interrupted"
RESUMED_TURN_ID = "turn-resumed"
ORIGINAL_PROMPT = "帮我把导出脚本重构并验证输出目录"


# ---------------------------------------------------------------------------
# Pure-function fixtures: synthetic journal events, no disk.


_next_event_counter = {"sequence": 0}


def _journal_event(
    event_type: str,
    turn_id: str = ORIGINAL_TURN_ID,
    *,
    payload: dict[str, Any] | None = None,
    tool_call_id: str = "",
    correlation_id: str = "",
    visible_in_model: bool = True,
    status: str = "",
) -> TurnJournalEvent:
    _next_event_counter["sequence"] += 1
    sequence = _next_event_counter["sequence"]
    return TurnJournalEvent(
        schema_version=1,
        event_id=f"evt-{sequence}",
        session_id=SESSION_ID,
        turn_id=turn_id,
        sequence=sequence,
        event_type=event_type,
        status=status,
        timestamp="2026-11-26T00:00:00Z",
        source="test",
        payload=dict(payload or {}),
        tool_call_id=tool_call_id,
        correlation_id=correlation_id,
        visible_in_model=visible_in_model,
    )


def _started_tool_event(
    call_id: str,
    name: str,
    turn_id: str = ORIGINAL_TURN_ID,
    visible_in_model: bool = True,
) -> TurnJournalEvent:
    return _journal_event(
        EVENT_TOOL_CALL_STARTED,
        turn_id,
        payload={"toolCall": {"name": name, "status": "running"}},
        tool_call_id=call_id,
        correlation_id=call_id,
        visible_in_model=visible_in_model,
    )


def _tool_result_event(
    call_id: str,
    name: str,
    turn_id: str = ORIGINAL_TURN_ID,
    visible_in_model: bool = True,
) -> TurnJournalEvent:
    return _journal_event(
        EVENT_TOOL_RESULT,
        turn_id,
        payload={"toolCall": {"name": name, "status": "done", "result": "ok"}},
        tool_call_id=call_id,
        correlation_id=call_id,
        visible_in_model=visible_in_model,
    )


def _interrupted_event(
    payload: dict[str, Any] | None = None,
    turn_id: str = ORIGINAL_TURN_ID,
) -> TurnJournalEvent:
    return _journal_event(
        EVENT_TURN_INTERRUPTED,
        turn_id,
        status="interrupted",
        payload=payload or {"reason": "process_restarted", "marker": "m"},
    )


# ---------------------------------------------------------------------------
# Pure summary builder.


def test_summary_lists_completed_and_aborted_calls():
    events = [
        _started_tool_event("call-1", "read_file"),
        _tool_result_event("call-1", "read_file"),
        _started_tool_event("call-2", "bash"),
        _tool_result_event("call-2", "bash"),
        _started_tool_event("call-3", "bash"),
        _tool_result_event("call-3", "bash"),
        _started_tool_event("call-4", "write_file"),  # started, never resolved
    ]

    summary = build_resume_step_summary(events, ORIGINAL_TURN_ID)

    assert "已完成工具调用 3 次" in summary
    assert "bash×2" in summary
    assert "read_file×1" in summary
    assert "write_file" in summary
    assert "被中止（已开始、未返回结果）的调用：write_file" in summary
    assert "从上次中断处继续完成原任务" in summary
    assert "不要重复已经完成的工具调用" in summary
    assert "先核对实际状态再决定是否重做" in summary


def test_summary_skips_side_effect_note_without_aborted_calls():
    events = [
        _started_tool_event("call-1", "read_file"),
        _tool_result_event("call-1", "read_file"),
    ]

    summary = build_resume_step_summary(events, ORIGINAL_TURN_ID)

    assert "已完成工具调用 1 次" in summary
    assert "被中止" not in summary
    assert "副作用" not in summary


def test_summary_includes_pause_iteration_and_pending_calls():
    events = [
        _started_tool_event("call-1", "read_file"),
        _tool_result_event("call-1", "read_file"),
        _started_tool_event("call-2", "edit_file"),
        _interrupted_event(
            {"reason": "process_restarted", "pause": {
                "iteration": 5,
                "pendingToolCallIds": ["call-2", "call-unknown"],
            }},
        ),
    ]

    summary = build_resume_step_summary(
        events,
        ORIGINAL_TURN_ID,
        interrupted_payload=turn_interrupted_payload(events, ORIGINAL_TURN_ID),
    )

    assert "任务在第 5 步暂停" in summary
    assert "未执行的调用：edit_file" in summary
    # Unknown pending ids are dropped, not leaked as raw ids.
    assert "call-unknown" not in summary


def test_summary_pause_without_iteration_or_known_pending_ids():
    events = [
        _started_tool_event("call-1", "read_file"),
        _tool_result_event("call-1", "read_file"),
    ]
    payload = {"pause": {"pendingToolCallIds": ["ghost-id"], "writeIntent": True}}

    summary = build_resume_step_summary(
        events, ORIGINAL_TURN_ID, interrupted_payload=payload
    )

    assert "步暂停" not in summary
    assert "未执行的调用" not in summary
    assert "已完成工具调用 1 次" in summary


def test_summary_empty_for_turn_without_tool_calls():
    events = [
        _journal_event(EVENT_TURN_STARTED, status="running"),
        _journal_event(EVENT_USER_MESSAGE, payload={"content": "纯文本任务"}),
        _interrupted_event(),
    ]

    assert build_resume_step_summary(events, ORIGINAL_TURN_ID) == ""
    # No pause object either: nothing to add even with the payload passed.
    assert build_resume_step_summary(
        events,
        ORIGINAL_TURN_ID,
        interrupted_payload=turn_interrupted_payload(events, ORIGINAL_TURN_ID),
    ) == ""


def test_summary_pause_only_is_not_empty():
    # A step-boundary pause with no tool activity still deserves guidance.
    payload = {"pause": {"iteration": 1, "pendingToolCallIds": []}}

    summary = build_resume_step_summary([], ORIGINAL_TURN_ID, interrupted_payload=payload)

    assert "任务在第 1 步暂停" in summary
    assert "从上次中断处继续完成原任务" in summary


def test_summary_pause_pending_call_not_duplicated_as_aborted():
    # The pause object explicitly lists call-2; the summary must not report
    # the same call a second time in the aborted enumeration.
    events = [
        _started_tool_event("call-1", "read_file"),
        _tool_result_event("call-1", "read_file"),
        _started_tool_event("call-2", "write_file"),
    ]
    payload = {"pause": {"iteration": 3, "pendingToolCallIds": ["call-2"]}}

    summary = build_resume_step_summary(
        events, ORIGINAL_TURN_ID, interrupted_payload=payload
    )

    assert summary.count("write_file") == 1
    assert "未执行的调用：write_file" in summary
    assert "被中止" not in summary


def test_summary_caps_tool_names_at_eight():
    events: list[TurnJournalEvent] = []
    for index in range(12):
        call_id = f"call-{index}"
        events.append(_started_tool_event(call_id, f"tool_{index}"))
        events.append(_tool_result_event(call_id, f"tool_{index}"))

    summary = build_resume_step_summary(events, ORIGINAL_TURN_ID)

    listed = [f"tool_{index}" for index in range(12) if f"tool_{index}×1" in summary]
    assert len(listed) == 8
    assert "已完成工具调用 12 次" in summary


def test_summary_respects_length_limit_with_many_long_names():
    events: list[TurnJournalEvent] = []
    for index in range(10):
        call_id = f"call-{index}"
        name = f"very_long_tool_name_{index:02d}_" + "x" * 40
        events.append(_started_tool_event(call_id, name))
        events.append(_tool_result_event(call_id, name))
    events.append(_started_tool_event("call-aborted", "y" * 60))

    summary = build_resume_step_summary(events, ORIGINAL_TURN_ID)

    assert len(summary) <= 600
    assert "已完成工具调用 10 次" in summary
    # Guidance survives even in the compacted form.
    assert "从上次中断处继续完成原任务" in summary


def test_summary_ignores_other_turns_and_hidden_events():
    events = [
        # Another turn's activity must not leak into this turn's summary.
        _started_tool_event("other-1", "other_tool", turn_id="turn-other"),
        _tool_result_event("other-1", "other_tool", turn_id="turn-other"),
        # Hidden events never count (replay never sees them either).
        _started_tool_event("call-h", "hidden_tool", visible_in_model=False),
        _tool_result_event("call-h", "hidden_tool", visible_in_model=False),
        _started_tool_event("call-1", "read_file"),
        _tool_result_event("call-1", "read_file"),
    ]

    summary = build_resume_step_summary(events, ORIGINAL_TURN_ID)

    assert "other_tool" not in summary
    assert "hidden_tool" not in summary
    assert "已完成工具调用 1 次" in summary
    assert "被中止" not in summary


def test_turn_interrupted_payload_picks_newest_and_tolerates_missing():
    first = _interrupted_event({"reason": "process_restarted", "marker": "first"})
    second = _interrupted_event(
        {"reason": "process_restarted", "marker": "second", "pause": {"iteration": 3}}
    )
    events = [first, second]

    payload = turn_interrupted_payload(events, ORIGINAL_TURN_ID)

    assert payload["marker"] == "second"
    assert payload["pause"]["iteration"] == 3
    assert turn_interrupted_payload(events, "turn-missing") == {}
    assert turn_interrupted_payload([], ORIGINAL_TURN_ID) == {}


def test_resume_step_summary_env_switch(monkeypatch):
    monkeypatch.delenv(RESUME_STEP_SUMMARY_ENV, raising=False)
    assert resume_step_summary_enabled() is True
    for raw in ("1", "true", "yes", "on", "enabled"):
        monkeypatch.setenv(RESUME_STEP_SUMMARY_ENV, raw)
        assert resume_step_summary_enabled() is True
    for raw in ("0", "false", "no", "off", "disabled"):
        monkeypatch.setenv(RESUME_STEP_SUMMARY_ENV, raw)
        assert resume_step_summary_enabled() is False
    # Empty / garbage values keep the feature on.
    monkeypatch.setenv(RESUME_STEP_SUMMARY_ENV, "")
    assert resume_step_summary_enabled() is True
    monkeypatch.setenv(RESUME_STEP_SUMMARY_ENV, "whatever")
    assert resume_step_summary_enabled() is True


# ---------------------------------------------------------------------------
# Integration: sweep resume end-to-end over a real journal.


@pytest.fixture(autouse=True)
def _isolated_data_home(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "operator-data"))
    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: False)


@pytest.fixture(autouse=True)
def _reset_sweep_guards():
    startup_recovery._RESUMED_TURN_KEYS.clear()
    with startup_recovery._SWEEP_LOCK:
        startup_recovery._SWEEP_IN_FLIGHT = False
    yield
    startup_recovery._RESUMED_TURN_KEYS.clear()
    with startup_recovery._SWEEP_LOCK:
        startup_recovery._SWEEP_IN_FLIGHT = False


@pytest.fixture
def work_run_store(tmp_path, monkeypatch) -> WorkRunStore:
    store = WorkRunStore(root=tmp_path / "work-runs")
    monkeypatch.setattr(session_service, "_WORK_RUN_STORE", store)
    return store


@pytest.fixture
def recovery_env(tmp_path, monkeypatch, work_run_store):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", Path(tmp_path))
    monkeypatch.setattr(session_service, "_is_session_running", lambda session_id: False)
    monkeypatch.setattr(
        session_service,
        "_publish_session_detail_snapshot",
        lambda session_id, **_kwargs: None,
    )
    monkeypatch.setattr(
        session_service.agent_directory_service,
        "list_agents",
        lambda include_archived=False, detail="full": [],
    )
    monkeypatch.setattr(
        startup_recovery, "is_session_recovery_enabled", lambda *args, **kwargs: True
    )
    monkeypatch.setattr(
        startup_recovery, "session_recovery_max_auto_retries", lambda *args, **kwargs: 2
    )
    return work_run_store


@pytest.fixture
def submit_calls(monkeypatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_submit(session_id, content, **kwargs):
        calls.append({"session_id": session_id, "content": content, **kwargs})
        return {
            "accepted": True,
            "sessionId": session_id,
            "turnId": RESUMED_TURN_ID,
            "startedTurnId": RESUMED_TURN_ID,
            "status": "running",
        }

    monkeypatch.setattr(session_service, "submit_session_message", fake_submit)
    return calls


def _seed_conversation(tmp_path) -> None:
    save_chat_state(
        tmp_path,
        {
            "version": 1,
            "active_conversation_id": SESSION_ID,
            "conversations": [
                {"conversation_id": SESSION_ID, "title": "Resume step summary"}
            ],
        },
    )


def _seed_interrupted_turn_with_tools(tmp_path) -> None:
    """Two resolved tool calls plus one started-but-never-resolved call."""

    append_turn_event(
        tmp_path, SESSION_ID, ORIGINAL_TURN_ID, EVENT_TURN_STARTED,
        status="running", payload={}, source="submit",
    )
    append_turn_event(
        tmp_path, SESSION_ID, ORIGINAL_TURN_ID, EVENT_USER_MESSAGE,
        payload={"content": ORIGINAL_PROMPT, "metadata": {}}, source="submit",
    )
    for call_id, name in (("call-1", "read_file"), ("call-2", "bash")):
        append_turn_event(
            tmp_path, SESSION_ID, ORIGINAL_TURN_ID, EVENT_TOOL_CALL_STARTED,
            payload={"toolCall": {"name": name, "status": "running"}},
            source="session_ui_capture", tool_call_id=call_id, correlation_id=call_id,
        )
        append_turn_event(
            tmp_path, SESSION_ID, ORIGINAL_TURN_ID, EVENT_TOOL_RESULT,
            status="done",
            payload={"toolCall": {"name": name, "status": "done", "result": "ok"}},
            source="session_ui_capture", tool_call_id=call_id, correlation_id=call_id,
        )
    append_turn_event(
        tmp_path, SESSION_ID, ORIGINAL_TURN_ID, EVENT_TOOL_CALL_STARTED,
        payload={"toolCall": {"name": "write_file", "status": "running"}},
        source="session_ui_capture", tool_call_id="call-3", correlation_id="call-3",
    )


def _seed_active_work_run(work_run_store: WorkRunStore) -> None:
    work_run_store.persist_snapshot(
        "chat_turn",
        {
            "runId": ORIGINAL_TURN_ID,
            "runKind": "chat_turn",
            "status": "running",
            "sessionId": SESSION_ID,
            "finishedAt": "",
        },
        active_run_id=ORIGINAL_TURN_ID,
    )


def _recovery_events(tmp_path) -> list[Any]:
    return [
        event
        for event in load_turn_events(Path(tmp_path), SESSION_ID)
        if event.event_type == EVENT_SESSION_RECOVERY_RESUMED
    ]


def test_resume_keeps_verbatim_prompt_and_single_step_summary(
    recovery_env, tmp_path, submit_calls
) -> None:
    _seed_conversation(tmp_path)
    _seed_interrupted_turn_with_tools(tmp_path)
    _seed_active_work_run(recovery_env)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["resumedCount"] == 1
    # The resubmitted user instruction stays byte-for-byte the original text.
    assert len(submit_calls) == 1
    assert submit_calls[0]["content"] == ORIGINAL_PROMPT
    assert submit_calls[0]["turn_mode"] == "hot_restart_resume"

    messages = model_visible_messages_from_events(
        load_turn_events(Path(tmp_path), SESSION_ID)
    )
    # The interrupted turn's tool calls and results are all replayed.
    replayed_names = {
        call["name"]
        for message in messages
        for call in (message.get("toolCalls") or [])
    }
    assert {"read_file", "bash", "write_file"} <= replayed_names
    # The original user prompt is still in the replayed context verbatim.
    assert any(
        message["role"] == "user" and message["content"] == ORIGINAL_PROMPT
        for message in messages
    )

    recovery_rows = [
        message
        for message in messages
        if message.get("metadata", {}).get("kind") == EVENT_SESSION_RECOVERY_RESUMED
    ]
    assert len(recovery_rows) == 1
    content = recovery_rows[0]["content"]
    # The step checklist rides exactly once in the model-visible replay.
    assert content.count("已完成工具调用 2 次") == 1
    assert "write_file" in content
    assert content.count("从上次中断处继续完成原任务") == 1
    # Timeline-facing fields stay untouched.
    assert recovery_rows[0]["metadata"]["turnLabel"] == ORIGINAL_PROMPT
    assert recovery_rows[0]["metadata"]["attempt"] == 1


def test_resume_without_tool_calls_keeps_plain_content(
    recovery_env, tmp_path, submit_calls
) -> None:
    _seed_conversation(tmp_path)
    append_turn_event(
        tmp_path, SESSION_ID, ORIGINAL_TURN_ID, EVENT_TURN_STARTED,
        status="running", payload={}, source="submit",
    )
    append_turn_event(
        tmp_path, SESSION_ID, ORIGINAL_TURN_ID, EVENT_USER_MESSAGE,
        payload={"content": ORIGINAL_PROMPT, "metadata": {}}, source="submit",
    )
    _seed_active_work_run(recovery_env)

    startup_recovery.recover_interrupted_session_turns_on_startup()

    events = _recovery_events(tmp_path)
    assert len(events) == 1
    content = events[0].payload["recovery"]["content"]
    assert content in {"已从重启中恢复，继续执行", "Recovered after restart and resumed"}


def test_kill_switch_falls_back_to_plain_content(
    recovery_env, tmp_path, submit_calls, monkeypatch
) -> None:
    monkeypatch.setenv(RESUME_STEP_SUMMARY_ENV, "0")
    _seed_conversation(tmp_path)
    _seed_interrupted_turn_with_tools(tmp_path)
    _seed_active_work_run(recovery_env)

    startup_recovery.recover_interrupted_session_turns_on_startup()

    assert len(submit_calls) == 1
    events = _recovery_events(tmp_path)
    assert len(events) == 1
    content = events[0].payload["recovery"]["content"]
    assert content in {"已从重启中恢复，继续执行", "Recovered after restart and resumed"}
    # The summary is gone from the payload entirely.
    assert "已完成工具调用" not in content
    assert "从上次中断处继续" not in content
