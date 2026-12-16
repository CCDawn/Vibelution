# -*- coding: utf-8 -*-
"""pendingQuestion single slot: lifecycle, one-time consumption, rail switch.

Batch-4 human-slot lane. The slot is the structured "the assistant asked its
person something" fact: set once, consumed by the next accepted person
message (``consumedAt`` stamp, idempotent), or dropped by the explicit clear
action. While a slot is pending, ``session_waits_for_person`` reports the
session as waiting for its person regardless of the resting phase.

Detail projection: the session detail response always carries
``pendingQuestion`` as the public four-field shape (``{id, questionText,
askedAt, turnId}``) or null; the tests at the bottom pin that contract
(consumed slots read null with the key intact, no slot reads null, the
lightweight poll path carries it, the rail switch blanks it, legacy slots
project an empty ``turnId``).
"""

from __future__ import annotations

from typing import Any

import pytest

from core.chat.conversation_ledger import append_conversation_event
from core.chat.turn_journal import EVENT_USER_MESSAGE
from core.infrastructure import developer_sandbox
from core.web.services import session_service
from core.web.services.session import managed_continuation, pending_question, queued_turns
from tests.test_session_submit import _prepare_default_submit_session


@pytest.fixture(autouse=True)
def _isolated_data_home(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "operator-data"))
    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: False)


@pytest.fixture
def seeded_session(tmp_path, monkeypatch) -> str:
    session_id = _prepare_default_submit_session(tmp_path, monkeypatch)
    monkeypatch.setattr(session_service, "_is_session_running", lambda _sid: False)
    return session_id


def _patch_queue_side_effects(monkeypatch) -> None:
    monkeypatch.setattr(session_service, "_publish_session_detail_snapshot", lambda _sid, **_kw: None)
    monkeypatch.setattr(session_service, "_schedule_session_queued_turn_drain", lambda _sid: None)


def _assert_pending(slot: dict[str, Any] | None) -> None:
    assert slot is not None
    assert str(slot.get("id") or "").startswith("pq-")
    assert str(slot.get("questionText") or "").strip()
    assert str(slot.get("askedAt") or "").strip()
    assert str(slot.get("consumedAt") or "") == ""


def test_slot_lifecycle_set_then_consume_is_one_time(seeded_session):
    slot = pending_question.set_session_pending_question(
        seeded_session, question_text="需要我把三份摘要合并成一页吗？"
    )
    _assert_pending(slot)
    assert pending_question.session_pending_question(seeded_session) == slot
    assert pending_question.conversation_pending_question(
        session_service.load_session_chat_state(session_service.PROJECT_ROOT, seeded_session)
    ) == slot

    consumed = pending_question.consume_session_pending_question(seeded_session)
    assert consumed is not None
    assert str(consumed["consumedAt"] or "").strip()
    assert consumed["consumedBy"] == "human_message"
    # One-time consumption: replayed hooks and parallel submissions cannot
    # double-consume.
    assert pending_question.consume_session_pending_question(seeded_session) is None
    assert pending_question.conversation_pending_question(
        session_service.load_session_chat_state(session_service.PROJECT_ROOT, seeded_session)
    ) is None
    stored = pending_question.session_pending_question(seeded_session)
    assert stored is not None and str(stored["consumedAt"] or "").strip()


def test_clear_is_the_explicit_reset(seeded_session):
    pending_question.set_session_pending_question(seeded_session, question_text="要继续吗？")
    assert pending_question.clear_session_pending_question(seeded_session) is True
    assert pending_question.session_pending_question(seeded_session) is None
    # Clearing an absent slot is a no-op.
    assert pending_question.clear_session_pending_question(seeded_session) is False


def test_accepted_raw_submit_consumes_pending_slot(seeded_session, tmp_path, monkeypatch):
    scheduled: list[dict] = []
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: scheduled.append(dict(context)))
    pending_question.set_session_pending_question(
        seeded_session, question_text="要把结论写成简报吗？"
    )
    reply = session_service.submit_session_message_lightweight(
        seeded_session,
        "好，写成简报",
        client_submission_id="sub-answer-question",
    )
    assert reply.get("turnId")
    stored = pending_question.session_pending_question(seeded_session)
    assert stored is not None and str(stored["consumedAt"] or "").strip()


def test_machine_sourced_submit_does_not_consume(seeded_session, monkeypatch):
    scheduled: list[dict] = []
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: scheduled.append(dict(context)))
    pending_question.set_session_pending_question(
        seeded_session, question_text="要把结论写成简报吗？"
    )
    submitted = session_service.submit_session_message(
        seeded_session,
        "机器回执：任务已完成",
        message_source="agent_inbox",
        message_metadata={"kind": "agent_inbox_message"},
        client_submission_id="sub-machine-1",
        include_started_turn_id=True,
    )
    # Full submit returns the session detail; a started turn proves acceptance.
    assert str(submitted.get("startedTurnId") or "").strip()
    stored = pending_question.session_pending_question(seeded_session)
    _assert_pending(stored)


def test_queued_user_row_consumes_pending_slot_on_arrival(seeded_session, monkeypatch):
    _patch_queue_side_effects(monkeypatch)
    monkeypatch.setattr(session_service, "_is_session_running", lambda _sid: True)
    pending_question.set_session_pending_question(
        seeded_session, question_text="附件里的数据要全部重跑吗？"
    )
    row = queued_turns.enqueue_session_queued_turn(
        seeded_session,
        content="全部重跑",
        attachments=[],
        references=[],
        mental_model_enabled=False,
        runtime_status_enabled=False,
        turn_mode="",
        write_intent=False,
        client_submission_id="sub-queued-answer",
    )
    assert row.get("status") == "queued"
    stored = pending_question.session_pending_question(seeded_session)
    assert stored is not None and str(stored["consumedAt"] or "").strip()


def test_rail_off_disables_predicate_contribution_and_consume_hooks(
    seeded_session, tmp_path, monkeypatch
):
    scheduled: list[dict] = []
    monkeypatch.setenv(managed_continuation.WAITS_FOR_PERSON_RAIL_ENV, "0")
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: scheduled.append(dict(context)))
    pending_question.set_session_pending_question(seeded_session, question_text="要继续吗？")

    # The slot stops counting in the predicate (session is ready — not resting).
    assert managed_continuation.session_waits_for_person(session_service, seeded_session) is False

    # The submit-side consume hook is skipped: the slot stays pending.
    session_service.submit_session_message_lightweight(
        seeded_session, "继续", client_submission_id="sub-rail-off-1",
    )
    _assert_pending(pending_question.session_pending_question(seeded_session))


# ---------------------------------------------------------------------------
# Turn settlement must never infer a question from prose
# ---------------------------------------------------------------------------


def _persist_turn(session_id: str, turn_id: str, result: dict[str, Any]) -> Any:
    """Drive the single settlement collection point like the worker does."""

    session_service._set_session_running(session_id, True, turn_id=turn_id)
    try:
        return session_service._persist_session_turn_result(
            session_id, result, turn_id=turn_id
        )
    finally:
        session_service._set_session_running(session_id, False, turn_id=turn_id)


def _completed_result(summary: str, **overrides: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "status": "completed",
        "summary": summary,
        "raw_output": summary,
    }
    result.update(overrides)
    return result


def _stored_slot(session_id: str) -> dict[str, Any] | None:
    return pending_question.session_pending_question(session_id)


@pytest.mark.parametrize("reply", [
    "你好呀！🐳 大肥鲸在呢，今天有什么需要我帮忙的？",
    "Analysis is done.\n\nDo you want me to merge the reports?",
    "要继续吗？",
])
def test_normal_reply_does_not_request_an_answer(seeded_session, reply):
    _persist_turn(seeded_session, "turn-normal", _completed_result(reply))
    assert _stored_slot(seeded_session) is None
    assert session_service.get_session_detail(seeded_session)["pendingQuestion"] is None
    assert not managed_continuation.session_waits_for_person(session_service, seeded_session)


def test_statement_ending_completed_turn_writes_no_slot(seeded_session):
    _persist_turn(
        seeded_session,
        "turn-done-1",
        _completed_result("三份摘要全部完成，已写入简报。"),
    )
    assert _stored_slot(seeded_session) is None


def test_failed_turn_never_writes_pending_slot(seeded_session):
    # Even a question-shaped failure text must not arm the wait: the turn did
    # not settle into a completed reply.
    _persist_turn(
        seeded_session,
        "turn-fail-1",
        {"status": "failed", "summary": "上游模型调用失败，要重试吗？", "raw_output": "上游模型调用失败，要重试吗？"},
    )
    assert _stored_slot(seeded_session) is None


def test_aborted_and_paused_turns_never_write_pending_slot(seeded_session):
    # Challenge-deadline cancellation (adapter-owned abort): settles cancelled,
    # never a completed reply — no slot even with a question-shaped text.
    _persist_turn(
        seeded_session,
        "turn-stop-1",
        _completed_result(
            "已按请求停止本轮工作，要继续吗？",
            stop_requested=True,
            stop_reason="challenge_logical_task_deadline_exhausted",
        ),
    )
    assert _stored_slot(seeded_session) is None

    _persist_turn(
        seeded_session,
        "turn-pause-1",
        _completed_result("配额到限暂停，恢复后要继续吗？", status="needs_continue"),
    )
    assert _stored_slot(seeded_session) is None


def test_pure_tool_turn_writes_no_slot(seeded_session):
    # completed + no visible reply + tool calls settles into needs_continue —
    # the tool-only turn is not the assistant asking its person.
    receipt = _persist_turn(
        seeded_session,
        "turn-tools-1",
        _completed_result("", tool_calls=[{"name": "run_shell", "arguments": {"command": "ls"}}]),
    )
    assert receipt is not None and receipt.get("finalStatus") == "needs_continue"
    assert _stored_slot(seeded_session) is None


def test_normal_reply_preserves_an_explicit_request(seeded_session):
    slot = pending_question.set_session_pending_question(seeded_session, question_text="请选择日期")
    _persist_turn(seeded_session, "turn-normal", _completed_result("还有什么需要帮忙的？"))
    assert _stored_slot(seeded_session) == slot


def test_written_slot_is_consumed_by_accepted_person_submit(seeded_session, monkeypatch):
    monkeypatch.setattr(session_service, "_schedule_session_turn", lambda context: None)
    pending_question.set_session_pending_question(seeded_session, question_text="要写成简报吗？")
    _assert_pending(_stored_slot(seeded_session))

    session_service.submit_session_message_lightweight(
        seeded_session, "好，写成简报", client_submission_id="sub-consume-written",
    )
    consumed = _stored_slot(seeded_session)
    assert consumed is not None and str(consumed["consumedAt"] or "").strip()
    assert managed_continuation.session_waits_for_person(session_service, seeded_session) is False


# ---------------------------------------------------------------------------

def _raw_conversation(session_id: str) -> dict[str, Any]:
    return session_service.load_session_chat_state(
        session_service.PROJECT_ROOT, session_id
    ) or {}


def test_written_slot_projects_public_four_field_shape(seeded_session):
    pending_question.set_session_pending_question(
        seeded_session, turn_id="turn-ask-projection", question_text="要把简报发给全员吗？",
    )
    projected = pending_question.detail_pending_question(_raw_conversation(seeded_session))
    assert projected is not None
    # Exactly the public contract; consumption internals never cross it.
    assert set(projected) == {"id", "questionText", "askedAt", "turnId"}
    assert projected["questionText"] == "要把简报发给全员吗？"
    assert str(projected["id"]).startswith("pq-")
    assert str(projected["askedAt"]).strip()
    # The writer carries the settling turn's id so the question can be tied
    # back to the reply that asked it.
    assert projected["turnId"] == "turn-ask-projection"


def test_detail_keeps_null_pending_question_after_consumption(seeded_session):
    pending_question.set_session_pending_question(
        seeded_session, turn_id="turn-ask-consumed", question_text="要继续吗？",
    )
    assert pending_question.consume_session_pending_question(seeded_session) is not None
    detail = session_service.get_session_detail(seeded_session)
    # The key stays in the detail contract; the consumed slot never shows.
    assert "pendingQuestion" in detail
    assert detail["pendingQuestion"] is None


def test_detail_carries_null_pending_question_without_slot(seeded_session):
    assert pending_question.session_pending_question(seeded_session) is None
    detail = session_service.get_session_detail(seeded_session)
    assert "pendingQuestion" in detail
    assert detail["pendingQuestion"] is None
    assert pending_question.detail_pending_question(_raw_conversation(seeded_session)) is None


def test_lightweight_detail_poll_still_carries_pending_question(seeded_session):
    # The floating widget and SSE light polls run include_secondary=False;
    # the key must ride along on that path too.
    pending_question.set_session_pending_question(
        seeded_session, turn_id="turn-ask-light", question_text="要写入文档吗？",
    )
    detail = session_service.get_session_detail(seeded_session, include_secondary=False)
    projected = detail.get("pendingQuestion")
    assert isinstance(projected, dict)
    assert set(projected) == {"id", "questionText", "askedAt", "turnId"}
    assert projected["turnId"] == "turn-ask-light"


def test_rail_off_detail_projection_returns_null(seeded_session, monkeypatch):
    pending_question.set_session_pending_question(
        seeded_session, turn_id="turn-ask-rail-off", question_text="要继续吗？",
    )
    monkeypatch.setenv(managed_continuation.WAITS_FOR_PERSON_RAIL_ENV, "0")
    assert pending_question.detail_pending_question(_raw_conversation(seeded_session)) is None
    detail = session_service.get_session_detail(seeded_session)
    assert detail.get("pendingQuestion") is None


def test_legacy_slot_without_turn_id_projects_empty_turn_id(seeded_session):
    # set_session_pending_question writes the legacy four-key shape (no
    # turnId): the optional read back-fills "" instead of dropping the field.
    pending_question.set_session_pending_question(
        seeded_session, question_text="旧槽位也要继续吗？"
    )
    assert "turnId" not in _stored_slot(seeded_session)
    projected = pending_question.detail_pending_question(_raw_conversation(seeded_session))
    assert projected is not None
    assert set(projected) == {"id", "questionText", "askedAt", "turnId"}
    assert projected["turnId"] == ""
