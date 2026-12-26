"""Safety and worker-boundary tests for bounded empty-response recovery."""

from __future__ import annotations

import pytest

from core.web.services import session_service
from core.web.services.session import turn_safe_recovery, worker
from core.web.services.session.stream_capture import SessionTurnCapture


def _empty_result(**overrides):
    result = {
        "status": "completed",
        "summary": "",
        "raw_output": "",
        "findings": [],
        "evidence": [],
        "recommended_next_action": "",
        "confidence": "low",
        "tool_call_count": 0,
        "tool_trace": [],
        "llm_usage": {"input_tokens": 12, "output_tokens": 0},
    }
    result.update(overrides)
    return result


def _completed_reply(text: str, **overrides):
    result = {
        "status": "completed",
        "summary": text,
        "raw_output": text,
        "outcome": "done",
        "tool_call_count": 0,
        "tool_trace": [],
    }
    result.update(overrides)
    return result


def _run_loop(
    tmp_path,
    monkeypatch,
    results,
    *,
    retry_budget: int = 1,
    allow_internal_auto_continue: bool = False,
    max_internal_auto_continue_turns: int = 3,
    turn_capture=None,
    agent=None,
    attachments=None,
    before_result=None,
):
    session_id = f"safe-recovery-{tmp_path.name}"
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        session_service,
        "_publish_session_detail_snapshot",
        lambda _session_id: None,
    )
    monkeypatch.setattr(
        worker,
        "_session_turn_token_budget_line",
        lambda _context: (10_000_000, "session_default"),
    )
    monkeypatch.setattr(
        turn_safe_recovery,
        "safe_empty_response_retry_budget",
        lambda: retry_budget,
    )
    lifecycle = []
    monkeypatch.setattr(
        session_service,
        "_record_session_turn_lifecycle_event",
        lambda session_id, phase, **kwargs: lifecycle.append(
            (session_id, phase, dict(kwargs))
        ),
    )
    turn_control = session_service._create_session_turn_control(session_id)
    calls = []

    def fake_run_existing_agent_single_turn(_agent, **kwargs):
        calls.append(dict(kwargs))
        if callable(before_result):
            before_result(len(calls), turn_control)
        scripted = results[min(len(calls) - 1, len(results) - 1)]
        return dict(scripted)

    monkeypatch.setattr(
        session_service,
        "run_existing_agent_single_turn",
        fake_run_existing_agent_single_turn,
    )
    try:
        result = worker._run_session_continuation_loop(
            agent if agent is not None else object(),
            context={},
            session_id=session_id,
            turn_control=turn_control,
            initial_prompt="修复故障并验证",
            history_messages=[],
            static_runtime_context_block="static scope",
            volatile_runtime_context_block="current budget",
            attachments=attachments,
            turn_capture=turn_capture,
            allow_internal_auto_continue=allow_internal_auto_continue,
            max_internal_auto_continue_turns=max_internal_auto_continue_turns,
        )
    finally:
        session_service._clear_session_turn_control(
            session_id,
            turn_id=turn_control.turn_id,
        )
        from core.web.services.session import control

        control._clear_session_stop_stages(session_id, turn_control.turn_id)
    return calls, result, lifecycle, turn_control


def test_empty_completed_result_is_safe_to_retry_once() -> None:
    assessment = turn_safe_recovery.assess_safe_empty_response_recovery(_empty_result())

    assert assessment.eligible is True
    assert assessment.reason == turn_safe_recovery.SAFE_REASON_ELIGIBLE


@pytest.mark.parametrize(
    "result, expected_reason",
    [
        (
            _empty_result(summary="已有可见回答"),
            turn_safe_recovery.SAFE_REASON_VISIBLE_OUTPUT,
        ),
        (
            _empty_result(thought="模型已产生推理"),
            turn_safe_recovery.SAFE_REASON_STRUCTURED_OUTPUT,
        ),
        (
            _empty_result(tool_call_count=1, tool_trace=[{"name": "read_file_tool"}]),
            turn_safe_recovery.SAFE_REASON_TOOL_OR_SIDE_EFFECT,
        ),
        (
            _empty_result(changed_files=["main.py"]),
            turn_safe_recovery.SAFE_REASON_TOOL_OR_SIDE_EFFECT,
        ),
        (
            _empty_result(side_effects=True),
            turn_safe_recovery.SAFE_REASON_TOOL_OR_SIDE_EFFECT,
        ),
        (
            _empty_result(stop_requested=True, stop_reason="user_requested"),
            turn_safe_recovery.SAFE_REASON_STOP_OR_INTERRUPT,
        ),
        (
            _empty_result(status="stopped"),
            turn_safe_recovery.SAFE_REASON_STOP_OR_INTERRUPT,
        ),
        (
            _empty_result(llm_failure={"category": "provider_error"}),
            turn_safe_recovery.SAFE_REASON_FAILURE,
        ),
        (
            _empty_result(outcome="blocked", blocked_reason="等待用户授权"),
            turn_safe_recovery.SAFE_REASON_INTENTIONAL_OUTCOME,
        ),
        (
            _empty_result(needs_user_input=True),
            turn_safe_recovery.SAFE_REASON_INTENTIONAL_OUTCOME,
        ),
        (
            _empty_result(metadata={"continuation_pause_reason": "existing"}),
            turn_safe_recovery.SAFE_REASON_ALREADY_PAUSED,
        ),
    ],
)
def test_unsafe_results_are_never_recovered(result, expected_reason) -> None:
    assessment = turn_safe_recovery.assess_safe_empty_response_recovery(result)

    assert assessment.eligible is False
    assert assessment.reason == expected_reason


@pytest.mark.parametrize(
    "capture",
    [
        SessionTurnCapture(session_id="s", content="已输出"),
        SessionTurnCapture(session_id="s", thought="已思考"),
        SessionTurnCapture(session_id="s", tool_calls=[{"name": "write_file_tool"}]),
        SessionTurnCapture(
            session_id="s",
            feedback_events=[{"kind": "tool", "name": "run_test_for_tool"}],
        ),
    ],
)
def test_turn_capture_output_or_tool_blocks_recovery(capture) -> None:
    assessment = turn_safe_recovery.assess_safe_empty_response_recovery(
        _empty_result(),
        turn_capture=capture,
    )

    assert assessment.eligible is False


def test_cosmetic_status_feedback_does_not_block_empty_response_recovery() -> None:
    capture = SessionTurnCapture(
        session_id="s",
        feedback_events=[
            {"kind": "status", "name": "thinking", "summary": "等待模型响应..."}
        ],
    )

    assessment = turn_safe_recovery.assess_safe_empty_response_recovery(
        _empty_result(),
        turn_capture=capture,
    )

    assert assessment.eligible is True


def test_retry_budget_obeys_existing_session_recovery_switch(monkeypatch) -> None:
    import core.session_recovery_flags as flags

    monkeypatch.setattr(flags, "is_session_recovery_enabled", lambda *a, **k: False)
    assert turn_safe_recovery.safe_empty_response_retry_budget() == 0

    monkeypatch.setattr(flags, "is_session_recovery_enabled", lambda *a, **k: True)
    monkeypatch.setattr(flags, "session_recovery_max_auto_retries", lambda *a, **k: 0)
    assert turn_safe_recovery.safe_empty_response_retry_budget() == 0

    monkeypatch.setattr(flags, "session_recovery_max_auto_retries", lambda *a, **k: 5)
    assert turn_safe_recovery.safe_empty_response_retry_budget() == 1


def test_worker_retries_one_empty_response_with_same_turn_identity_and_attachments(
    tmp_path,
    monkeypatch,
) -> None:
    attachments = [{"kind": "image", "id": "img-1"}]
    calls, result, lifecycle, turn_control = _run_loop(
        tmp_path,
        monkeypatch,
        [_empty_result(), _completed_reply("恢复成功")],
        attachments=attachments,
    )

    assert len(calls) == 2
    assert calls[0]["initial_prompt"] == calls[1]["initial_prompt"]
    assert calls[0]["turn_identity"] == calls[1]["turn_identity"] == turn_control.turn_id
    assert calls[0]["attachments"] == calls[1]["attachments"] == attachments
    assert result["status"] == "completed"
    assert result["summary"] == "恢复成功"
    assert result["metadata"]["empty_response_recovery_attempted"] is True
    assert result["metadata"]["empty_response_recovery_outcome"] == "recovered"
    starts = [fields for _sid, phase, kw in lifecycle if phase == "agent_turn_started" for fields in [kw.get("fields") or {}]]
    assert [item["turnIndex"] for item in starts] == [1, 1]
    assert [item["safeRecoveryAttempt"] for item in starts] == [0, 1]
    assert [item["modelAttempt"] for item in starts] == [1, 2]


def test_worker_exhausts_after_exactly_one_retry_and_explains_manual_continue(
    tmp_path,
    monkeypatch,
) -> None:
    calls, result, lifecycle, _turn_control = _run_loop(
        tmp_path,
        monkeypatch,
        [_empty_result(), _empty_result()],
    )

    assert len(calls) == 2
    assert result["status"] == "needs_continue"
    assert result["metadata"]["continuation_pause_reason"] == (
        turn_safe_recovery.EMPTY_RESPONSE_RECOVERY_PAUSE_REASON
    )
    assert result["metadata"]["empty_response_recovery_attempts"] == 1
    assert result["metadata"]["empty_response_recovery_max_attempts"] == 1
    assert result["metadata"]["empty_response_recovery_outcome"] == "exhausted"
    assert result["metadata"]["empty_response_recovery_manual_continue"] is True
    assert "空响应" in result["summary"]
    assert "继续" in result["summary"]
    assert result["recommended_next_action"] == (
        turn_safe_recovery.EMPTY_RESPONSE_RECOVERY_NEXT_ACTION
    )
    blocked = [
        fields
        for _sid, phase, kw in lifecycle
        if phase == "followup_prompt_blocked"
        for fields in [kw.get("fields") or {}]
        if fields.get("reason") == turn_safe_recovery.EMPTY_RESPONSE_RECOVERY_PAUSE_REASON
    ]
    assert len(blocked) == 1
    assert blocked[0]["manualContinueRecommended"] is True
    assert blocked[0]["modelAttempts"] == 2


def test_worker_honors_disabled_retry_budget_without_extra_model_call(
    tmp_path,
    monkeypatch,
) -> None:
    calls, result, _lifecycle, _turn_control = _run_loop(
        tmp_path,
        monkeypatch,
        [_empty_result(), _completed_reply("unexpected")],
        retry_budget=0,
    )

    assert len(calls) == 1
    assert result["status"] == "needs_continue"
    assert result["metadata"]["continuation_pause_reason"] == (
        "internal_auto_continue_not_authorized"
    )


@pytest.mark.parametrize(
    "result",
    [
        _completed_reply("已有有效输出"),
        _empty_result(
            tool_call_count=1,
            tool_trace=[{"name": "write_file_tool", "status": "done"}],
        ),
        {
            "status": "failed_provider",
            "summary": "",
            "raw_output": "",
            "llm_failure": {"category": "provider_error", "message": "503"},
        },
        {
            "status": "stopped",
            "stop_requested": True,
            "stop_reason": "user_requested",
            "summary": "",
            "raw_output": "",
        },
    ],
)
def test_worker_never_retries_output_tools_failure_or_stop(
    tmp_path,
    monkeypatch,
    result,
) -> None:
    calls, _result, _lifecycle, _turn_control = _run_loop(
        tmp_path,
        monkeypatch,
        [result, _completed_reply("unexpected retry")],
    )

    assert len(calls) == 1


@pytest.mark.parametrize(
    "capture",
    [
        SessionTurnCapture(session_id="s", content="此前已有输出"),
        SessionTurnCapture(session_id="s", tool_calls=[{"name": "write_file_tool"}]),
    ],
)
def test_worker_does_not_retry_after_captured_output_or_tool_activity(
    tmp_path,
    monkeypatch,
    capture,
) -> None:
    calls, _result, _lifecycle, _turn_control = _run_loop(
        tmp_path,
        monkeypatch,
        [_empty_result(), _completed_reply("unexpected retry")],
        turn_capture=capture,
    )

    assert len(calls) == 1


def test_worker_does_not_retry_after_prior_visible_round(tmp_path, monkeypatch) -> None:
    calls, result, _lifecycle, _turn_control = _run_loop(
        tmp_path,
        monkeypatch,
        [
            _completed_reply("我先检查实现，随后继续处理。", outcome="progress"),
            _empty_result(),
            _completed_reply("最终完成"),
        ],
        allow_internal_auto_continue=True,
        max_internal_auto_continue_turns=3,
    )

    assert len(calls) == 3
    assert result["summary"] == "最终完成"


def test_worker_does_not_retry_when_stop_arrives_after_empty_response(
    tmp_path,
    monkeypatch,
) -> None:
    def request_stop(call_number, turn_control):
        if call_number == 1:
            turn_control.request_stop("user_requested")

    calls, result, _lifecycle, _turn_control = _run_loop(
        tmp_path,
        monkeypatch,
        [_empty_result(), _completed_reply("unexpected retry")],
        before_result=request_stop,
    )

    assert len(calls) == 1
    assert result["status"] == "stopped"
    assert result["stop_requested"] is True


def test_worker_does_not_retry_when_restart_pause_arrives_after_empty_response(
    tmp_path,
    monkeypatch,
) -> None:
    def request_pause(call_number, turn_control):
        if call_number == 1:
            turn_control.request_pause("operator_restart")

    calls, result, _lifecycle, _turn_control = _run_loop(
        tmp_path,
        monkeypatch,
        [_empty_result(), _completed_reply("unexpected retry")],
        before_result=request_pause,
    )

    assert len(calls) == 1
    assert result["status"] == "stopped"
    assert result["pause"]["reason"] == "operator_restart"


def test_empty_retry_restores_runtime_after_terminal_wipe(tmp_path, monkeypatch):
    seeds = []

    class Agent:
        def export_turn_carryover(self):
            return {"terminal": True}

        def seed_static_runtime_context(self, text):
            seeds.append(text)

        def seed_volatile_runtime_context(self, text):
            seeds.append(text)

    snapshots = []
    calls, *_ = _run_loop(
        tmp_path, monkeypatch, [_empty_result(), _completed_reply("done")],
        agent=Agent(), before_result=lambda *args: snapshots.append(list(seeds)),
    )
    assert len(calls) == 2
    assert snapshots == [[], ["static scope", "current budget"]]


def test_exhausted_recovery_commits_one_readable_resume_item(tmp_path, monkeypatch):
    from core.infrastructure import developer_sandbox

    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: False)
    _, result, _, control = _run_loop(tmp_path, monkeypatch, [_empty_result(), _empty_result()])
    sid = f"safe-recovery-{tmp_path.name}"
    monkeypatch.setitem(session_service._SESSION_ACTIVE_TURN_IDS, sid, control.turn_id)
    session_service.save_session_chat_state(
        tmp_path, sid, {"conversation_id": sid, "last_turn_status": "running"}
    )
    session_service._persist_session_turn_result(sid, result, turn_id=control.turn_id)
    events = session_service._load_session_conversation_events_cached(sid)
    items = session_service.conversation_turn_items_from_events(events, turn_id=control.turn_id)
    assert [i["text"] for i in items if i.get("phase") == "final_answer" and i.get("text")] == [
        turn_safe_recovery.EMPTY_RESPONSE_RECOVERY_MANUAL_CONTINUE_HINT
    ]
    assert not any(e.event_type == session_service.EVENT_ASSISTANT_MESSAGE for e in events)
