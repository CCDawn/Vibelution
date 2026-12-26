from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / "core"
    / "research"
    / "workflow"
    / "dawn_resume.py"
)
SPEC = importlib.util.spec_from_file_location("dawn_resume_standalone", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
dawn_resume = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = dawn_resume
SPEC.loader.exec_module(dawn_resume)


class FakeClock:
    def __init__(self, start_ms: int = 10_000) -> None:
        self.now = start_ms

    def now_ms(self) -> int:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += int(seconds * 1000)


def detail(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "id": "session-1",
        "status": "ready",
        "terminalReason": "needs_continue",
        "lastTurnStatus": "needs_continue",
        "lastTurnTerminalTurnId": "turn-1",
        "activeLeafId": "head-1",
        "ledgerSeq": 7,
        "agentId": "agent-1",
        "activeTurnId": "turn-1",
        "queuedTurns": [],
        "readOnly": False,
        "stopRequested": False,
        "pendingQuestion": None,
        "pendingToolGovernanceRequests": [],
        "lastTurnError": None,
    }
    value.update(overrides)
    return value


def lease(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "team_id": "team-1",
        "runtime_id": "runtime-1",
        "lease_id": "lease-1",
        "holder_id": "holder-1",
        "fencing_epoch": 4,
        "expires_at_ms": 50_000,
        "ended_at_ms": None,
        "active": True,
    }
    value.update(overrides)
    return value


def requirement(**overrides: Any) -> Any:
    value: dict[str, Any] = {
        "team_id": "team-1",
        "runtime_id": "runtime-1",
        "holder_id": "holder-1",
        "fencing_epoch": 4,
        "lease_id": "lease-1",
    }
    value.update(overrides)
    return dawn_resume.LeaseRequirement(**value)


def run(tmp_path: Path, **overrides: Any) -> Any:
    clock = overrides.pop("clock", None) or FakeClock()
    details = overrides.pop("details", None) or [detail()]
    submit_effect = overrides.pop("submit_effect", None)
    detail_iter = iter(details)
    last_detail: dict[str, Any] = {}

    def fetch_session(_sid: str) -> dict[str, Any]:
        nonlocal last_detail
        try:
            last_detail = next(detail_iter)
        except StopIteration:
            last_detail = details[-1]
        return last_detail

    posts: list[dict[str, Any]] = []

    def submit_message(_sid: str, payload: dict[str, Any]) -> dict[str, Any]:
        posts.append(dict(payload))
        if submit_effect is not None:
            return submit_effect(payload)
        return {"accepted": True}

    kwargs: dict[str, Any] = {
        "session_id": "session-1",
        "scope_id": "scope-1",
        "fetch_session": fetch_session,
        "submit_message": submit_message,
        "store": dawn_resume.DurableResumeStore(tmp_path / "resume.sqlite3"),
        "lease_provider": lambda: lease(),
        "lease_requirement": requirement(),
        "now_ms": clock.now_ms,
        "sleep": clock.sleep,
        "wait_timeout_ms": 2_000,
        "poll_interval_ms": 500,
    }
    kwargs.update(overrides)
    decision = dawn_resume.run_once(**kwargs)
    return decision, posts, clock


def test_formal_payload_is_exact_and_never_repeats_original_task(
    tmp_path: Path,
) -> None:
    decision, posts, _ = run(tmp_path)

    assert decision.kind == dawn_resume.RESUMED
    assert decision.reason == "accepted"
    assert len(posts) == 1
    payload = posts[0]
    assert set(payload) == {
        "clientSubmissionId",
        "content",
        "turnMode",
        "queueIfBusy",
        "continuation",
    }
    assert payload["content"] == "继续"
    assert payload["turnMode"] == ""
    assert payload["queueIfBusy"] is False
    assert payload["continuation"] == {
        "turnId": "turn-1",
        "headId": "head-1",
        "ledgerSeq": 7,
        "agentId": "agent-1",
    }
    assert payload["clientSubmissionId"].startswith("dawn-resume-")
    assert len(payload["clientSubmissionId"]) <= 128
    assert "task" not in payload and "attachments" not in payload


def test_active_and_queued_turns_wait_then_terminal_returns(tmp_path: Path) -> None:
    details = [
        detail(status="running", activeTurnId="turn-live", terminalReason="ready"),
        detail(status="queued", queuedTurns=[{"id": "q1"}], terminalReason="ready"),
        detail(status="ready", terminalReason="completed", lastTurnStatus="completed"),
    ]
    decision, posts, clock = run(tmp_path, details=details)

    assert decision.kind == dawn_resume.TERMINAL
    assert decision.reason == "completed"
    assert posts == []
    assert clock.now == 11_000


def test_wait_timeout_is_reported_without_posting(tmp_path: Path) -> None:
    active = detail(status="running", activeTurnId="turn-live", terminalReason="ready")
    decision, posts, _ = run(tmp_path, details=[active])

    assert decision.kind == dawn_resume.TIMEOUT
    assert decision.reason == "active_turn"
    assert posts == []


def test_needs_continue_is_not_completion_and_scope_allows_only_one_resume(
    tmp_path: Path,
) -> None:
    store = dawn_resume.DurableResumeStore(tmp_path / "resume.sqlite3")
    first, posts, _ = run(tmp_path, store=store)
    assert first.kind == dawn_resume.RESUMED
    assert len(posts) == 1

    second_turn = detail(
        lastTurnTerminalTurnId="turn-2",
        activeTurnId="turn-2",
        activeLeafId="head-2",
        ledgerSeq=9,
    )
    again = dawn_resume.run_once(
        session_id="session-1",
        scope_id="scope-1",
        fetch_session=lambda _sid: second_turn,
        submit_message=lambda _sid, _payload: pytest.fail("must not submit twice"),
        store=store,
        lease_provider=lambda: lease(),
        lease_requirement=requirement(),
        now_ms=FakeClock().now_ms,
    )
    assert again.kind == dawn_resume.MANUAL_REQUIRED
    assert again.reason == "resume_budget_exhausted"


def test_duplicate_and_cross_restart_accepted_never_republish(tmp_path: Path) -> None:
    store_path = tmp_path / "resume.sqlite3"
    first, posts, _ = run(tmp_path, store=dawn_resume.DurableResumeStore(store_path))
    assert first.kind == dawn_resume.RESUMED
    assert len(posts) == 1

    restarted_store = dawn_resume.DurableResumeStore(store_path)
    again, more_posts, _ = run(tmp_path, store=restarted_store)
    assert again.kind == dawn_resume.DUPLICATE
    assert again.reason == "already_accepted"
    assert more_posts == []


def test_timeout_is_durable_and_never_retried_after_restart(tmp_path: Path) -> None:
    store_path = tmp_path / "resume.sqlite3"
    calls = 0

    def timeout(_payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        raise TimeoutError("response lost")

    first, _, _ = run(
        tmp_path,
        store=dawn_resume.DurableResumeStore(store_path),
        submit_effect=timeout,
    )
    assert first.kind == dawn_resume.MANUAL_REQUIRED
    assert first.reason == "submission_timeout_uncertain"
    assert calls == 1

    restarted, posts, _ = run(
        tmp_path,
        store=dawn_resume.DurableResumeStore(store_path),
        submit_effect=lambda _payload: pytest.fail("must not retry uncertain POST"),
    )
    assert restarted.kind == dawn_resume.MANUAL_REQUIRED
    assert restarted.reason == "submission_outcome_uncertain"
    assert posts == []
    assert calls == 1


@pytest.mark.parametrize(
    ("overrides", "expected_kind", "expected_reason"),
    [
        (
            {"terminalReason": "paused_limit", "lastTurnStatus": "paused_limit"},
            "manual_required",
            "limit_reached_requires_human",
        ),
        (
            {"terminalReason": "stopped_by_user", "lastTurnStatus": "stopped_by_user"},
            "terminal",
            "stopped_by_user",
        ),
        (
            {"terminalReason": "completed", "lastTurnStatus": "completed"},
            "terminal",
            "completed",
        ),
        (
            {"terminalReason": "failed", "lastTurnStatus": "failed"},
            "terminal",
            "failed",
        ),
        ({"status": "paused"}, "manual_required", "user_paused"),
        ({"readOnly": True}, "manual_required", "session_read_only"),
        ({"stopRequested": True}, "manual_required", "stop_requested"),
        ({"queueHold": {"id": "hold-1"}}, "manual_required", "queue_hold"),
        (
            {"pendingQuestion": {"id": "question-1"}},
            "manual_required",
            "pending_user_question",
        ),
        (
            {"pendingToolGovernanceRequests": [{"id": "approval-1"}]},
            "manual_required",
            "pending_tool_approval",
        ),
        (
            {
                "lastTurnError": {
                    "turnId": "turn-1",
                    "reasonCode": "context_budget_exhausted",
                }
            },
            "manual_required",
            "limit_or_budget_requires_human:context_budget_exhausted",
        ),
        (
            {"lastTurnError": {"turnId": "turn-1", "reasonCode": "permission_denied"}},
            "manual_required",
            "permission_or_approval_requires_human:permission_denied",
        ),
    ],
)
def test_pause_terminal_and_policy_reasons_are_distinguished(
    tmp_path: Path,
    overrides: dict[str, Any],
    expected_kind: str,
    expected_reason: str,
) -> None:
    decision, posts, _ = run(tmp_path, details=[detail(**overrides)])
    assert decision.kind == expected_kind
    assert decision.reason == expected_reason
    assert posts == []


def test_explicit_pending_tool_approval_endpoint_result_blocks(tmp_path: Path) -> None:
    decision, posts, _ = run(
        tmp_path,
        details=[detail(pendingToolGovernanceRequests=[])],
        pending_tool_approvals={"items": [{"id": "approval-1"}]},
    )
    assert decision.kind == dawn_resume.MANUAL_REQUIRED
    assert decision.reason == "pending_tool_approval"
    assert posts == []


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"lastTurnTerminalTurnId": None, "activeTurnId": None}, "missing_turn_id"),
        ({"activeLeafId": ""}, "missing_head_id"),
        ({"ledgerSeq": 0}, "missing_or_invalid_ledger_seq"),
        ({"ledgerSeq": "7"}, "missing_or_invalid_ledger_seq"),
        ({"agentId": None}, "missing_agent_id"),
        ({"id": "another-session"}, "session_identity_mismatch"),
        ({"agentDirectSessionMismatch": True}, "agent_session_mismatch"),
        ({"selectedLightweight": True}, "session_transcript_not_settled"),
    ],
)
def test_missing_or_invalid_continuation_identity_requires_manual(
    tmp_path: Path, overrides: dict[str, Any], reason: str
) -> None:
    decision, posts, _ = run(tmp_path, details=[detail(**overrides)])
    assert decision.kind == dawn_resume.MANUAL_REQUIRED
    assert decision.reason == reason
    assert posts == []


def test_changed_head_between_get_and_post_is_stale_and_rejected(
    tmp_path: Path,
) -> None:
    changed = detail(activeLeafId="head-2", ledgerSeq=8)
    decision, posts, _ = run(tmp_path, details=[detail(), changed])
    assert decision.kind == dawn_resume.MANUAL_REQUIRED
    assert decision.reason == "continuation_snapshot_changed"
    assert posts == []


@pytest.mark.parametrize(
    ("bad_lease", "reason"),
    [
        (None, "control_lease_missing"),
        (lease(active=False), "control_lease_inactive"),
        (lease(ended_at_ms=9_000), "control_lease_ended"),
        (lease(expires_at_ms=10_000), "control_lease_expired"),
        (lease(holder_id="other-holder"), "control_lease_holder_mismatch"),
        (lease(fencing_epoch=3), "control_lease_fencing_mismatch"),
        (lease(team_id="other-team"), "control_lease_scope_mismatch"),
    ],
)
def test_invalid_current_control_lease_is_rejected(
    tmp_path: Path, bad_lease: dict[str, Any] | None, reason: str
) -> None:
    decision, posts, _ = run(tmp_path, lease_provider=lambda: bad_lease)
    assert decision.kind == dawn_resume.MANUAL_REQUIRED
    assert decision.reason == reason
    assert posts == []


def test_expired_snapshot_reservation_is_never_retried(tmp_path: Path) -> None:
    store_path = tmp_path / "resume.sqlite3"
    store = dawn_resume.DurableResumeStore(store_path)
    initial = detail()
    clock = FakeClock()
    responses = iter([lease(expires_at_ms=15_000), lease(expires_at_ms=5_000)])
    decision, posts, _ = run(
        tmp_path,
        store=store,
        clock=clock,
        details=[initial, initial],
        lease_provider=lambda: next(responses),
    )
    assert decision.kind == dawn_resume.MANUAL_REQUIRED
    assert decision.reason == "control_lease_expired"
    assert posts == []

    again, more_posts, _ = run(tmp_path, store=store)
    assert again.kind == dawn_resume.MANUAL_REQUIRED
    assert again.reason.startswith("resume_snapshot_expired:")
    assert more_posts == []


def test_changed_lease_between_reads_is_rejected_without_post(tmp_path: Path) -> None:
    responses = iter([lease(lease_id="lease-1"), lease(lease_id="lease-2")])
    decision, posts, _ = run(
        tmp_path,
        details=[detail(), detail()],
        lease_provider=lambda: next(responses),
        lease_requirement=requirement(lease_id=None),
    )
    assert decision.kind == dawn_resume.MANUAL_REQUIRED
    assert decision.reason == "control_lease_changed"
    assert posts == []


def test_store_rejects_conflicting_scope_and_request_fingerprint(
    tmp_path: Path,
) -> None:
    path = tmp_path / "resume.sqlite3"
    snapshot = dawn_resume.ContinuationSnapshot("turn-1", "head-1", 7, "agent-1")
    store = dawn_resume.DurableResumeStore(path)
    reserved = store.reserve(
        scope_id="scope-a",
        session_id="session-1",
        snapshot=snapshot,
        request_fp="fingerprint-a",
        client_submission_id="client-a",
        lease_id="lease-1",
        fencing_epoch=4,
        now_ms=10_000,
    )
    assert reserved.outcome == "reserved"
    mismatch = store.reserve(
        scope_id="scope-a",
        session_id="session-1",
        snapshot=snapshot,
        request_fp="fingerprint-b",
        client_submission_id="client-a",
        lease_id="lease-1",
        fencing_epoch=4,
        now_ms=10_001,
    )
    assert mismatch.outcome == "request_mismatch"
    assert mismatch.reason == "continuation_request_mismatch"
    conflict = store.reserve(
        scope_id="scope-b",
        session_id="session-1",
        snapshot=snapshot,
        request_fp="fingerprint-b",
        client_submission_id="client-b",
        lease_id="lease-1",
        fencing_epoch=4,
        now_ms=10_001,
    )
    assert conflict.outcome == "scope_conflict"
    assert conflict.reason == "continuation_scope_conflict"


def control_state(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "ok": True,
        "revision": 3,
        "mode": "auto",
        "guidance": "",
        "active": "task-1",
    }
    value.update(overrides)
    return value


def controlled_receipt(payload: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "accepted": True,
        "sessionId": "session-1",
        "clientSubmissionId": payload["clientSubmissionId"],
        "turnId": "turn-2",
        "status": "running",
    }
    value.update(overrides)
    return value


def controlled_run(tmp_path: Path, **overrides: Any) -> Any:
    clock = overrides.pop("clock", None) or FakeClock()
    details = overrides.pop("details", None) or [detail()]
    submit_effect = overrides.pop("submit_effect", None)
    detail_iter = iter(details)
    last_detail: dict[str, Any] = {}

    def fetch_session(_sid: str) -> dict[str, Any]:
        nonlocal last_detail
        try:
            last_detail = next(detail_iter)
        except StopIteration:
            last_detail = details[-1]
        return last_detail

    posts: list[dict[str, Any]] = []

    def submit_message(_sid: str, payload: dict[str, Any]) -> dict[str, Any]:
        posts.append(dict(payload))
        if submit_effect is not None:
            return submit_effect(payload)
        return controlled_receipt(payload)

    kwargs: dict[str, Any] = {
        "session_id": "session-1",
        "scope_id": "scope-1",
        "fetch_session": fetch_session,
        "submit_message": submit_message,
        "store": dawn_resume.DurableResumeStore(tmp_path / "controlled.sqlite3"),
        "control_status": lambda: control_state(),
        "active_task": "task-1",
        "expected_revision": 3,
        "now_ms": clock.now_ms,
        "sleep": clock.sleep,
        "wait_timeout_ms": 2_000,
        "poll_interval_ms": 500,
    }
    kwargs.update(overrides)
    decision = dawn_resume.run_controlled_once(**kwargs)
    return decision, posts, clock


def test_controlled_once_uses_verified_dawn_control_and_strict_receipt(
    tmp_path: Path,
) -> None:
    store = dawn_resume.DurableResumeStore(tmp_path / "controlled.sqlite3")
    decision, posts, _ = controlled_run(tmp_path, store=store)

    assert decision.kind == dawn_resume.RESUMED
    assert decision.reason == "accepted"
    assert len(posts) == 1
    assert posts[0]["continuation"]["turnId"] == "turn-1"
    assert decision.response == controlled_receipt(posts[0])

    snapshot = dawn_resume.ContinuationSnapshot("turn-1", "head-1", 7, "agent-1")
    reservation = store.lookup(
        scope_id="scope-1",
        session_id="session-1",
        snapshot=snapshot,
        request_fp=dawn_resume.request_fingerprint(posts[0]),
    )
    assert reservation is not None and reservation.record is not None
    record = reservation.record
    assert record.status == "accepted"
    assert record.authority_kind == "dawn_control"
    assert record.control_task == "task-1"
    assert record.control_revision == 3
    assert record.lease_id == ""
    assert record.fencing_epoch == 0


@pytest.mark.parametrize(
    ("state", "active_task", "expected_revision", "reason"),
    [
        (None, "task-1", 3, "control_status_invalid"),
        (control_state(ok=False), "task-1", 3, "control_status_not_ok"),
        (control_state(ok=1), "task-1", 3, "control_status_not_ok"),
        (control_state(error="store_error"), "task-1", 3, "control_status_not_ok"),
        (control_state(mode="paused"), "task-1", 3, "control_mode_not_auto"),
        (control_state(active="task-2"), "task-1", 3, "control_active_mismatch"),
        (control_state(active=None), "task-1", 3, "control_active_mismatch"),
        (control_state(revision=4), "task-1", 3, "control_revision_mismatch"),
        (control_state(revision=True), "task-1", 3, "control_revision_invalid"),
        (control_state(), "", 3, "control_requirement_invalid"),
        (control_state(), "task-1", True, "control_requirement_invalid"),
    ],
)
def test_controlled_once_rejects_unverified_control_state(
    tmp_path: Path,
    state: object,
    active_task: str,
    expected_revision: int,
    reason: str,
) -> None:
    decision, posts, _ = controlled_run(
        tmp_path,
        control_status=lambda: state,
        active_task=active_task,
        expected_revision=expected_revision,
    )

    assert decision.kind == dawn_resume.MANUAL_REQUIRED
    assert decision.reason == reason
    assert posts == []


def test_controlled_once_fails_closed_when_control_status_is_unavailable(
    tmp_path: Path,
) -> None:
    def unavailable() -> dict[str, Any]:
        raise RuntimeError("control path unavailable")

    decision, posts, _ = controlled_run(tmp_path, control_status=unavailable)

    assert decision.kind == dawn_resume.MANUAL_REQUIRED
    assert decision.reason == "control_status_unavailable"
    assert posts == []


@pytest.mark.parametrize(
    ("fresh_state", "reason"),
    [
        (control_state(ok=False), "control_status_not_ok"),
        (control_state(mode="paused"), "control_mode_not_auto"),
        (control_state(active="task-2"), "control_active_mismatch"),
        (control_state(revision=4), "control_revision_mismatch"),
    ],
)
def test_controlled_once_rechecks_authority_before_post_and_burns_reservation(
    tmp_path: Path,
    fresh_state: dict[str, Any],
    reason: str,
) -> None:
    store = dawn_resume.DurableResumeStore(tmp_path / "controlled.sqlite3")
    responses = iter([control_state(), fresh_state])
    decision, posts, _ = controlled_run(
        tmp_path,
        store=store,
        details=[detail(), detail()],
        control_status=lambda: next(responses),
    )

    assert decision.kind == dawn_resume.MANUAL_REQUIRED
    assert decision.reason == reason
    assert posts == []

    again, more_posts, _ = controlled_run(
        tmp_path,
        store=store,
        submit_effect=lambda _payload: pytest.fail(
            "must not retry after control change"
        ),
    )
    assert again.kind == dawn_resume.MANUAL_REQUIRED
    assert again.reason == f"resume_snapshot_expired:{reason}"
    assert more_posts == []


def test_controlled_once_rechecks_session_snapshot_before_post(tmp_path: Path) -> None:
    changed = detail(activeLeafId="head-2", ledgerSeq=8)
    decision, posts, _ = controlled_run(
        tmp_path,
        details=[detail(), changed],
    )

    assert decision.kind == dawn_resume.MANUAL_REQUIRED
    assert decision.reason == "continuation_snapshot_changed"
    assert posts == []


@pytest.mark.parametrize(
    ("receipt_factory", "stored_reason"),
    [
        (lambda payload: None, "receipt_not_object"),
        (lambda payload: {}, "receipt_not_accepted"),
        (
            lambda payload: controlled_receipt(payload, accepted=False),
            "receipt_not_accepted",
        ),
        (
            lambda payload: controlled_receipt(payload, accepted=1),
            "receipt_not_accepted",
        ),
        (lambda payload: controlled_receipt(payload, ok=False), "receipt_rejected"),
        (
            lambda payload: controlled_receipt(payload, error="conflict"),
            "receipt_rejected",
        ),
        (
            lambda payload: controlled_receipt(payload, sessionId="session-2"),
            "receipt_session_mismatch",
        ),
        (
            lambda payload: controlled_receipt(payload, clientSubmissionId="other"),
            "receipt_client_submission_mismatch",
        ),
        (
            lambda payload: controlled_receipt(payload, turnId=None),
            "receipt_turn_id_missing",
        ),
        (
            lambda payload: controlled_receipt(payload, turnId="   "),
            "receipt_turn_id_missing",
        ),
        (
            lambda payload: controlled_receipt(payload, turnId=" turn-2 "),
            "receipt_turn_id_invalid",
        ),
        (
            lambda payload: controlled_receipt(payload, turnId="turn-1"),
            "receipt_turn_id_not_new",
        ),
    ],
)
def test_controlled_once_requires_strict_202_receipt_and_never_replays(
    tmp_path: Path,
    receipt_factory: Any,
    stored_reason: str,
) -> None:
    store = dawn_resume.DurableResumeStore(tmp_path / "controlled.sqlite3")
    decision, posts, _ = controlled_run(
        tmp_path,
        store=store,
        submit_effect=lambda payload: receipt_factory(payload),
    )

    assert decision.kind == dawn_resume.MANUAL_REQUIRED
    assert decision.reason == "submission_outcome_uncertain"
    assert len(posts) == 1

    snapshot = dawn_resume.ContinuationSnapshot("turn-1", "head-1", 7, "agent-1")
    reservation = store.lookup(
        scope_id="scope-1",
        session_id="session-1",
        snapshot=snapshot,
        request_fp=dawn_resume.request_fingerprint(posts[0]),
    )
    assert reservation is not None and reservation.record is not None
    assert reservation.record.status == "uncertain"
    assert reservation.record.reason == stored_reason

    again, more_posts, _ = controlled_run(
        tmp_path,
        store=store,
        submit_effect=lambda _payload: pytest.fail("must not replay uncertain POST"),
    )
    assert again.kind == dawn_resume.MANUAL_REQUIRED
    assert again.reason == "submission_outcome_uncertain"
    assert more_posts == []


@pytest.mark.parametrize(
    "state",
    [
        {"queuedTurns": None},
        {"queuedTurns": {}},
        {"lastTurnStatus": "stopped_by_user"},
        {"currentPhase": "paused"},
        {"lastTurnStatus": "paused_limit"},
        {"status": "cancelled"},
    ],
)
def test_inconsistent_snapshot_cannot_continue(state: dict[str, Any]) -> None:
    verdict = dawn_resume.assess_session(detail(**state), "session-1")
    assert verdict.action == dawn_resume.MANUAL_REQUIRED
