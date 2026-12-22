"""R1 可靠科研账本最小内核的定向验收测试。"""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from core.web.services.research_ledger_service import (
    RULE_VERSION,
    SCHEMA_VERSION,
    Actor,
    ResearchLedgerIdempotencyConflictError,
    ResearchLedgerIllegalTransitionError,
    ResearchLedgerNotFoundError,
    ResearchLedgerPermissionError,
    ResearchLedgerRevisionConflictError,
    ResearchLedgerSchemaError,
    ResearchLedgerService,
    Role,
)

TEAM = "team-dawn"
LEAD = Actor("lead-1", Role.RESEARCH_LEAD)
MENTOR = Actor("mentor-1", Role.RESEARCH_MENTOR)
ASSISTANT = Actor("assistant-1", Role.RESEARCH_ASSISTANT)
EXECUTOR = Actor("executor-1", Role.EXECUTOR)
REVIEWER = Actor("reviewer-1", Role.INDEPENDENT_REVIEWER)


@pytest.fixture
def ledger(tmp_path):
    return ResearchLedgerService(tmp_path / "research_ledger.sqlite3")


def _create_project(
    ledger: ResearchLedgerService,
    *,
    key: str = "create-project",
    team: str = TEAM,
    actor: Actor = LEAD,
    title: str = "Dawn continuity",
    direction: str = "Study recurrent internal state",
):
    return ledger.create_project(
        team_id=team,
        actor=actor,
        idempotency_key=key,
        title=title,
        research_direction=direction,
        expected_revision=0,
    )


def _ready_round(
    ledger: ResearchLedgerService,
    project_id: str,
    *,
    team: str = TEAM,
    round_key: str = "create-round",
    approve_key: str = "approve-round",
    title: str = "Round 1",
    objective: str = "Test memory carry",
):
    created = ledger.create_round(
        team_id=team,
        project_id=project_id,
        actor=LEAD,
        idempotency_key=round_key,
        title=title,
        objective=objective,
        expected_revision=0,
    )
    return ledger.approve_round(
        team_id=team,
        round_id=created["aggregateId"],
        actor=LEAD,
        idempotency_key=approve_key,
        expected_revision=1,
    )


def _propose(
    ledger: ResearchLedgerService,
    round_id: str,
    *,
    team: str = TEAM,
    actor: Actor = MENTOR,
    key: str = "propose-exp",
    title: str = "Memory carry experiment",
    spec=None,
):
    if spec is None:
        spec = {"hypothesis": "state persistence", "steps": 4, "temperature": 0.2}
    return ledger.propose_experiment(
        team_id=team,
        round_id=round_id,
        actor=actor,
        idempotency_key=key,
        title=title,
        spec=spec,
        expected_revision=0,
    )


def _started_experiment(
    ledger: ResearchLedgerService,
    round_id: str,
    *,
    team: str = TEAM,
    prefix: str = "flow",
    proposer: Actor = MENTOR,
):
    proposed = _propose(
        ledger,
        round_id,
        team=team,
        actor=proposer,
        key=f"{prefix}-propose",
    )
    experiment_id = proposed["aggregateId"]
    ledger.approve_experiment(
        team_id=team,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key=f"{prefix}-approve",
        expected_revision=1,
    )
    ledger.start_round(
        team_id=team,
        round_id=round_id,
        actor=EXECUTOR,
        idempotency_key=f"{prefix}-start-round",
        expected_revision=2,
    )
    ledger.start_experiment(
        team_id=team,
        experiment_id=experiment_id,
        actor=EXECUTOR,
        idempotency_key=f"{prefix}-start-exp",
        expected_revision=2,
    )
    return experiment_id


def test_full_research_workflow_and_audit_trail(ledger: ResearchLedgerService):
    project = _create_project(ledger)
    project_id = project["aggregateId"]
    assert project["status"] == "active"
    assert project["revision"] == 1

    updated = ledger.update_project_direction(
        team_id=TEAM,
        project_id=project_id,
        actor=LEAD,
        idempotency_key="update-direction",
        expected_revision=1,
        research_direction="Study long-lived internal state",
    )
    assert updated["revision"] == 2
    assert (
        updated["aggregate"]["researchDirection"] == "Study long-lived internal state"
    )

    round_created = ledger.create_round(
        team_id=TEAM,
        project_id=project_id,
        actor=LEAD,
        idempotency_key="create-round",
        title="Round 1",
        objective="Validate history reuse",
        expected_revision=0,
    )
    round_id = round_created["aggregateId"]
    assert round_created["status"] == "draft"

    round_approved = ledger.approve_round(
        team_id=TEAM,
        round_id=round_id,
        actor=LEAD,
        idempotency_key="approve-round",
        expected_revision=1,
    )
    assert round_approved["status"] == "ready"

    proposed = _propose(ledger, round_id, key="propose-exp")
    experiment_id = proposed["aggregateId"]
    assert proposed["status"] == "proposed"
    assert len(proposed["aggregate"]["specDigest"]) == 64
    assert proposed["aggregate"]["proposedRole"] == "research_mentor"

    approved = ledger.approve_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key="approve-exp",
        expected_revision=1,
    )
    assert approved["status"] == "approved"

    round_started = ledger.start_round(
        team_id=TEAM,
        round_id=round_id,
        actor=EXECUTOR,
        idempotency_key="start-round",
        expected_revision=2,
    )
    assert round_started["status"] == "running"

    started = ledger.start_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=EXECUTOR,
        idempotency_key="start-exp",
        expected_revision=2,
    )
    assert started["status"] == "running"
    assert started["aggregate"]["executedBy"] == EXECUTOR.actor_id

    submitted = ledger.submit_experiment_for_review(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=EXECUTOR,
        idempotency_key="submit-exp",
        expected_revision=3,
    )
    assert submitted["status"] == "awaiting_review"

    reviewed = ledger.review_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=REVIEWER,
        idempotency_key="review-exp",
        expected_revision=4,
        verdict="passed",
        summary="Protocol and evidence match the frozen spec",
    )
    assert reviewed["status"] == "reviewed"
    assert reviewed["aggregate"]["reviewVerdict"] == "passed"
    assert reviewed["aggregate"]["reviewedRole"] == "independent_reviewer"

    decided = ledger.decide_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key="decide-exp",
        expected_revision=5,
        decision="accepted",
    )
    assert decided["status"] == "accepted"

    round_submitted = ledger.submit_round_for_review(
        team_id=TEAM,
        round_id=round_id,
        actor=EXECUTOR,
        idempotency_key="submit-round",
        expected_revision=3,
    )
    assert round_submitted["status"] == "reviewing"

    round_completed = ledger.complete_round(
        team_id=TEAM,
        round_id=round_id,
        actor=LEAD,
        idempotency_key="complete-round",
        expected_revision=4,
    )
    assert round_completed["status"] == "completed"

    project_closed = ledger.close_project(
        team_id=TEAM,
        project_id=project_id,
        actor=LEAD,
        idempotency_key="close-project",
        expected_revision=2,
    )
    assert project_closed["status"] == "closed"

    final_project = ledger.get_project(team_id=TEAM, project_id=project_id)
    assert final_project["revision"] == 3
    assert final_project["status"] == "closed"
    assert final_project["createdBy"] == LEAD.actor_id
    assert final_project["createdRole"] == "research_lead"

    final_round = ledger.get_round(team_id=TEAM, round_id=round_id)
    assert final_round["revision"] == 5
    assert final_round["status"] == "completed"

    final_experiment = ledger.get_experiment(team_id=TEAM, experiment_id=experiment_id)
    assert final_experiment["revision"] == 6
    assert final_experiment["status"] == "accepted"
    for field in (
        "proposedBy",
        "approvedBy",
        "executedBy",
        "submittedBy",
        "reviewedBy",
        "decidedBy",
    ):
        assert final_experiment[field]
    assert final_experiment["approvedRole"] == "research_lead"
    assert final_experiment["executedRole"] == "executor"
    assert final_experiment["reviewedRole"] == "independent_reviewer"
    assert final_experiment["decidedRole"] == "research_lead"
    assert final_experiment["specDigest"] == proposed["aggregate"]["specDigest"]

    events = ledger.list_events(team_id=TEAM)
    assert len(events) == 14
    assert [
        e["aggregateRevision"] for e in events if e["aggregateType"] == "project"
    ] == [
        1,
        2,
        3,
    ]
    assert [e["eventType"] for e in events if e["aggregateType"] == "round"] == [
        "round.created",
        "round.approved",
        "round.started",
        "round.submitted_for_review",
        "round.completed",
    ]
    assert [e["eventType"] for e in events if e["aggregateType"] == "experiment"] == [
        "experiment.proposed",
        "experiment.approved",
        "experiment.started",
        "experiment.submitted_for_review",
        "experiment.reviewed",
        "experiment.decided",
    ]
    for event in events:
        assert event["actorId"]
        assert event["actorRole"]
        assert event["occurredAt"].endswith("Z")
        assert event["ruleVersion"] == RULE_VERSION
        assert len(event["requestDigest"]) == 64
        assert event["previousRevision"] == event["aggregateRevision"] - 1
        assert event["payload"]["snapshot"]["status"]
        assert event["payload"]["snapshot"]["revision"] == event["aggregateRevision"]

    pending = ledger.list_pending_outbox(team_id=TEAM, limit=100)
    assert len(pending) == 14
    assert [m["eventId"] for m in pending] == [e["eventId"] for e in events]
    assert [m["topic"] for m in pending] == [e["eventType"] for e in events]
    for message in pending:
        assert message["status"] == "pending"
        assert message["attempts"] == 0
        assert message["payload"]["eventId"] == message["eventId"]
        assert message["payload"]["aggregateRevision"] == message["aggregateRevision"]
        assert message["payload"]["payload"]["snapshot"]["status"]


@pytest.mark.parametrize(
    ("proposer", "expected_role"),
    [
        (MENTOR, "research_mentor"),
        (ASSISTANT, "research_assistant"),
    ],
)
def test_mentor_and_research_assistant_can_propose_experiments(
    ledger: ResearchLedgerService, proposer: Actor, expected_role: str
):
    project = _create_project(ledger)
    round_record = _ready_round(ledger, project["aggregateId"])
    proposed = _propose(
        ledger,
        round_record["aggregateId"],
        actor=proposer,
        key=f"propose-{expected_role}",
    )
    assert proposed["aggregate"]["proposedBy"] == proposer.actor_id
    assert proposed["aggregate"]["proposedRole"] == expected_role


def test_illegal_transitions_and_closed_round_are_rejected(
    ledger: ResearchLedgerService,
):
    project = _create_project(ledger)
    project_id = project["aggregateId"]
    round_created = ledger.create_round(
        team_id=TEAM,
        project_id=project_id,
        actor=LEAD,
        idempotency_key="round-create",
        title="Round 1",
        objective="Test transitions",
        expected_revision=0,
    )
    round_id = round_created["aggregateId"]

    with pytest.raises(ResearchLedgerIllegalTransitionError) as exc_start:
        ledger.start_round(
            team_id=TEAM,
            round_id=round_id,
            actor=EXECUTOR,
            idempotency_key="early-start",
            expected_revision=1,
        )
    assert exc_start.value.current_status == "draft"

    with pytest.raises(ResearchLedgerIllegalTransitionError) as exc_propose:
        _propose(ledger, round_id, key="propose-in-draft")
    assert exc_propose.value.aggregate_type == "round"
    assert exc_propose.value.current_status == "draft"

    ledger.approve_round(
        team_id=TEAM,
        round_id=round_id,
        actor=LEAD,
        idempotency_key="round-approve",
        expected_revision=1,
    )
    with pytest.raises(ResearchLedgerIllegalTransitionError):
        ledger.close_project(
            team_id=TEAM,
            project_id=project_id,
            actor=LEAD,
            idempotency_key="close-project-too-early",
            expected_revision=1,
        )
    closed_round = ledger.close_round(
        team_id=TEAM,
        round_id=round_id,
        actor=LEAD,
        idempotency_key="round-close",
        expected_revision=2,
    )
    assert closed_round["status"] == "closed"

    with pytest.raises(ResearchLedgerIllegalTransitionError) as exc_closed:
        _propose(ledger, round_id, key="propose-in-closed")
    assert exc_closed.value.aggregate_type == "round"
    assert exc_closed.value.current_status == "closed"

    with pytest.raises(ResearchLedgerIllegalTransitionError):
        ledger.approve_round(
            team_id=TEAM,
            round_id=round_id,
            actor=LEAD,
            idempotency_key="reopen-round",
            expected_revision=3,
        )

    closed_project = ledger.close_project(
        team_id=TEAM,
        project_id=project_id,
        actor=LEAD,
        idempotency_key="close-project",
        expected_revision=1,
    )
    assert closed_project["status"] == "closed"
    with pytest.raises(ResearchLedgerIllegalTransitionError):
        ledger.update_project_direction(
            team_id=TEAM,
            project_id=project_id,
            actor=LEAD,
            idempotency_key="edit-closed-project",
            expected_revision=2,
            research_direction="No further edits",
        )


def test_experiment_illegal_state_jumps_are_rejected(
    ledger: ResearchLedgerService,
):
    project = _create_project(ledger)
    round_record = _ready_round(ledger, project["aggregateId"])
    round_id = round_record["aggregateId"]
    proposed = _propose(ledger, round_id, key="skip-propose")
    experiment_id = proposed["aggregateId"]

    with pytest.raises(ResearchLedgerIllegalTransitionError):
        ledger.decide_experiment(
            team_id=TEAM,
            experiment_id=experiment_id,
            actor=LEAD,
            idempotency_key="accept-unreviewed",
            expected_revision=1,
            decision="accepted",
        )

    with pytest.raises(ResearchLedgerIllegalTransitionError) as exc_start:
        ledger.start_experiment(
            team_id=TEAM,
            experiment_id=experiment_id,
            actor=EXECUTOR,
            idempotency_key="start-unapproved",
            expected_revision=1,
        )
    assert exc_start.value.aggregate_type == "round"
    assert exc_start.value.current_status == "ready"

    ledger.approve_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key="skip-approve",
        expected_revision=1,
    )
    with pytest.raises(ResearchLedgerIllegalTransitionError) as exc_round:
        ledger.start_experiment(
            team_id=TEAM,
            experiment_id=experiment_id,
            actor=EXECUTOR,
            idempotency_key="start-before-round",
            expected_revision=2,
        )
    assert exc_round.value.aggregate_type == "round"
    assert exc_round.value.current_status == "ready"

    ledger.start_round(
        team_id=TEAM,
        round_id=round_id,
        actor=EXECUTOR,
        idempotency_key="skip-start-round",
        expected_revision=2,
    )
    ledger.start_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=EXECUTOR,
        idempotency_key="skip-start-exp",
        expected_revision=2,
    )
    with pytest.raises(ResearchLedgerIllegalTransitionError) as exc_review:
        ledger.review_experiment(
            team_id=TEAM,
            experiment_id=experiment_id,
            actor=REVIEWER,
            idempotency_key="review-before-submit",
            expected_revision=3,
            verdict="passed",
        )
    assert exc_review.value.aggregate_type == "experiment"
    assert exc_review.value.current_status == "running"


def test_unauthorized_roles_are_rejected(ledger: ResearchLedgerService):
    with pytest.raises(ResearchLedgerPermissionError) as create_error:
        _create_project(ledger, actor=MENTOR, key="mentor-create")
    assert create_error.value.reason == "role_not_allowed"
    assert ledger.list_events(team_id=TEAM) == []

    project = _create_project(ledger)
    round_record = _ready_round(ledger, project["aggregateId"])
    round_id = round_record["aggregateId"]
    with pytest.raises(ResearchLedgerPermissionError) as propose_error:
        _propose(ledger, round_id, actor=LEAD, key="lead-propose")
    assert propose_error.value.reason == "role_not_allowed"

    proposed = _propose(ledger, round_id, key="normal-propose")
    experiment_id = proposed["aggregateId"]
    with pytest.raises(ResearchLedgerPermissionError):
        ledger.approve_experiment(
            team_id=TEAM,
            experiment_id=experiment_id,
            actor=EXECUTOR,
            idempotency_key="executor-approve",
            expected_revision=1,
        )
    with pytest.raises(ResearchLedgerPermissionError):
        ledger.start_round(
            team_id=TEAM,
            round_id=round_id,
            actor=LEAD,
            idempotency_key="lead-start-round",
            expected_revision=2,
        )


def test_proposer_executor_and_decider_independence_is_enforced(
    ledger: ResearchLedgerService,
):
    project = _create_project(ledger)
    round_record = _ready_round(ledger, project["aggregateId"])
    round_id = round_record["aggregateId"]
    proposer = Actor("shared-actor", Role.RESEARCH_MENTOR)
    proposed = _propose(ledger, round_id, actor=proposer, key="shared-propose")
    experiment_id = proposed["aggregateId"]

    with pytest.raises(ResearchLedgerPermissionError) as self_approve:
        ledger.approve_experiment(
            team_id=TEAM,
            experiment_id=experiment_id,
            actor=Actor("shared-actor", Role.RESEARCH_LEAD),
            idempotency_key="self-approve",
            expected_revision=1,
        )
    assert self_approve.value.reason == "self_approval"

    ledger.approve_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key="real-approve",
        expected_revision=1,
    )
    executor = Actor("exec-actor", Role.EXECUTOR)
    ledger.start_round(
        team_id=TEAM,
        round_id=round_id,
        actor=executor,
        idempotency_key="shared-start-round",
        expected_revision=2,
    )
    ledger.start_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=executor,
        idempotency_key="shared-start-exp",
        expected_revision=2,
    )
    ledger.submit_experiment_for_review(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=executor,
        idempotency_key="shared-submit-exp",
        expected_revision=3,
    )

    for reviewer_actor in (
        Actor("shared-actor", Role.INDEPENDENT_REVIEWER),
        Actor("exec-actor", Role.INDEPENDENT_REVIEWER),
    ):
        with pytest.raises(ResearchLedgerPermissionError) as bad_review:
            ledger.review_experiment(
                team_id=TEAM,
                experiment_id=experiment_id,
                actor=reviewer_actor,
                idempotency_key=f"bad-review-{reviewer_actor.actor_id}",
                expected_revision=4,
                verdict="passed",
            )
        assert bad_review.value.reason == "reviewer_not_independent"

    ledger.review_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=REVIEWER,
        idempotency_key="good-review",
        expected_revision=4,
        verdict="passed",
    )
    with pytest.raises(ResearchLedgerPermissionError) as bad_decide:
        ledger.decide_experiment(
            team_id=TEAM,
            experiment_id=experiment_id,
            actor=Actor("shared-actor", Role.RESEARCH_LEAD),
            idempotency_key="bad-decide",
            expected_revision=5,
            decision="accepted",
        )
    assert bad_decide.value.reason == "decider_not_independent"

    final = ledger.decide_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key="good-decide",
        expected_revision=5,
        decision="accepted",
    )
    assert final["status"] == "accepted"


def test_independent_review_rejection_blocks_acceptance(
    ledger: ResearchLedgerService,
):
    project = _create_project(ledger)
    round_record = _ready_round(ledger, project["aggregateId"])
    experiment_id = _started_experiment(ledger, round_record["aggregateId"])
    ledger.submit_experiment_for_review(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=EXECUTOR,
        idempotency_key="reject-submit",
        expected_revision=3,
    )
    reviewed = ledger.review_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=REVIEWER,
        idempotency_key="reject-review",
        expected_revision=4,
        verdict="rejected",
        summary="Protocol mismatch",
    )
    assert reviewed["status"] == "reviewed"
    assert reviewed["aggregate"]["reviewVerdict"] == "rejected"

    with pytest.raises(ResearchLedgerIllegalTransitionError):
        ledger.decide_experiment(
            team_id=TEAM,
            experiment_id=experiment_id,
            actor=LEAD,
            idempotency_key="accept-rejected",
            expected_revision=5,
            decision="accepted",
        )
    final = ledger.decide_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key="confirm-rejected",
        expected_revision=5,
        decision="rejected",
    )
    assert final["status"] == "rejected"
    assert final["aggregate"]["decision"] == "rejected"


def test_idempotency_replay_conflict_and_scope(ledger: ResearchLedgerService):
    first = _create_project(ledger, key="create-key")
    events_before = ledger.list_events(team_id=TEAM)
    pending_before = ledger.list_pending_outbox(team_id=TEAM)

    replay = _create_project(ledger, key="create-key")
    assert replay == first
    assert ledger.list_events(team_id=TEAM) == events_before
    assert ledger.list_pending_outbox(team_id=TEAM) == pending_before

    with pytest.raises(ResearchLedgerIdempotencyConflictError) as conflict:
        _create_project(ledger, key="create-key", title="Different title")
    assert conflict.value.idempotency_key == "create-key"
    assert ledger.list_events(team_id=TEAM) == events_before

    with pytest.raises(ResearchLedgerIdempotencyConflictError):
        ledger.create_round(
            team_id=TEAM,
            project_id=first["aggregateId"],
            actor=LEAD,
            idempotency_key="create-key",
            title="Round 1",
            objective="Different command under same key",
            expected_revision=0,
        )

    second = _create_project(
        ledger,
        key="create-key",
        actor=Actor("lead-2", Role.RESEARCH_LEAD),
        title="Second project",
    )
    other_team = _create_project(
        ledger,
        key="create-key",
        team="team-other",
        title="Other team project",
    )
    assert (
        len({first["aggregateId"], second["aggregateId"], other_team["aggregateId"]})
        == 3
    )
    assert len(ledger.list_events(team_id=TEAM)) == 2
    assert len(ledger.list_events(team_id="team-other")) == 1
    assert (
        ledger.list_pending_outbox(team_id="team-other")[0]["topic"]
        == "project.created"
    )


def test_experiment_spec_is_canonicalized_and_assistant_can_propose(
    ledger: ResearchLedgerService,
):
    project = _create_project(ledger)
    round_record = _ready_round(ledger, project["aggregateId"])
    round_id = round_record["aggregateId"]
    spec_a = {"beta": [2, {"y": True, "x": None}], "alpha": 1.5}
    spec_b = {"alpha": 1.5, "beta": [2, {"x": None, "y": True}]}

    first = _propose(ledger, round_id, key="spec-a", spec=spec_a)
    replay = _propose(ledger, round_id, key="spec-a", spec=spec_b)
    assert replay == first

    second = _propose(
        ledger,
        round_id,
        actor=ASSISTANT,
        key="spec-b",
        title="Second experiment",
        spec=spec_b,
    )
    assert second["aggregate"]["specDigest"] == first["aggregate"]["specDigest"]
    assert second["aggregate"]["proposedRole"] == "research_assistant"
    assert first["aggregate"]["spec"] == spec_b

    connection = sqlite3.connect(str(ledger.database_path))
    try:
        raw_spec = connection.execute(
            "SELECT spec_json FROM experiment_specs WHERE id=?",
            (first["aggregateId"],),
        ).fetchone()[0]
    finally:
        connection.close()
    assert raw_spec == '{"alpha":1.5,"beta":[2,{"x":null,"y":true}]}'


def test_stale_expected_revision_reports_current_revision(
    ledger: ResearchLedgerService,
):
    project = _create_project(ledger)
    project_id = project["aggregateId"]
    ledger.update_project_direction(
        team_id=TEAM,
        project_id=project_id,
        actor=LEAD,
        idempotency_key="update-1",
        expected_revision=1,
        research_direction="Direction v2",
    )
    with pytest.raises(ResearchLedgerRevisionConflictError) as conflict:
        ledger.update_project_direction(
            team_id=TEAM,
            project_id=project_id,
            actor=LEAD,
            idempotency_key="update-stale",
            expected_revision=1,
            research_direction="Direction v3",
        )
    assert conflict.value.expected_revision == 1
    assert conflict.value.current_revision == 2
    assert "2" in str(conflict.value)

    current = ledger.get_project(team_id=TEAM, project_id=project_id)
    assert current["revision"] == 2
    assert current["researchDirection"] == "Direction v2"
    assert len(ledger.list_events(team_id=TEAM)) == 2


def test_database_failure_rolls_back_every_write(
    ledger: ResearchLedgerService,
):
    project = _create_project(ledger, key="base-create")
    project_id = project["aggregateId"]
    baseline_events = len(ledger.list_events(team_id=TEAM))
    baseline_pending = len(ledger.list_pending_outbox(team_id=TEAM))
    assert baseline_events == 1
    assert baseline_pending == 1

    connection = sqlite3.connect(str(ledger.database_path))
    try:
        connection.execute(
            "CREATE TRIGGER fail_direction_outbox "
            "BEFORE INSERT ON outbox_messages "
            "WHEN NEW.topic='project.direction_updated' "
            "BEGIN SELECT RAISE(ABORT, 'injected_outbox_failure'); END"
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(sqlite3.DatabaseError):
        ledger.update_project_direction(
            team_id=TEAM,
            project_id=project_id,
            actor=LEAD,
            idempotency_key="update-fail",
            expected_revision=1,
            research_direction="Should not persist",
        )

    after_failure = ledger.get_project(team_id=TEAM, project_id=project_id)
    assert after_failure["revision"] == 1
    assert after_failure["researchDirection"] == "Study recurrent internal state"
    assert len(ledger.list_events(team_id=TEAM)) == baseline_events
    assert len(ledger.list_pending_outbox(team_id=TEAM)) == baseline_pending
    connection = sqlite3.connect(str(ledger.database_path))
    try:
        assert (
            connection.execute("SELECT COUNT(*) FROM idempotency_records").fetchone()[0]
            == 1
        )
        connection.execute("DROP TRIGGER fail_direction_outbox")
        connection.commit()
    finally:
        connection.close()

    retried = ledger.update_project_direction(
        team_id=TEAM,
        project_id=project_id,
        actor=LEAD,
        idempotency_key="update-fail",
        expected_revision=1,
        research_direction="Should now persist",
    )
    assert retried["revision"] == 2
    assert len(ledger.list_events(team_id=TEAM)) == baseline_events + 1
    assert len(ledger.list_pending_outbox(team_id=TEAM)) == baseline_pending + 1


def test_outbox_ack_is_idempotent_and_retry_keeps_message_pending(
    ledger: ResearchLedgerService,
):
    _create_project(ledger)
    pending = ledger.list_pending_outbox(team_id=TEAM)
    assert len(pending) == 1
    message = pending[0]
    assert message["topic"] == "project.created"

    retried = ledger.retry_outbox(
        team_id=TEAM,
        message_id=message["messageId"],
        error="temporary index outage",
    )
    assert retried["status"] == "pending"
    assert retried["attempts"] == 1
    assert retried["lastError"] == "temporary index outage"
    still_pending = ledger.list_pending_outbox(team_id=TEAM)
    assert len(still_pending) == 1
    assert still_pending[0]["attempts"] == 1

    delivered = ledger.ack_outbox(
        team_id=TEAM,
        message_id=message["messageId"],
        consumer_id="indexer-1",
    )
    assert delivered["status"] == "delivered"
    assert delivered["attempts"] == 2
    assert delivered["confirmedBy"] == "indexer-1"
    assert delivered["deliveredAt"]
    assert ledger.list_pending_outbox(team_id=TEAM) == []

    repeated_ack = ledger.ack_outbox(
        team_id=TEAM,
        message_id=message["messageId"],
        consumer_id="indexer-2",
    )
    assert repeated_ack == delivered
    late_retry = ledger.retry_outbox(
        team_id=TEAM,
        message_id=message["messageId"],
        error="late failure",
    )
    assert late_retry == delivered
    assert ledger.list_pending_outbox(team_id=TEAM) == []

    with pytest.raises(ResearchLedgerNotFoundError):
        ledger.ack_outbox(team_id="other-team", message_id=message["messageId"])


def test_concurrent_updates_allow_only_one_winner(ledger: ResearchLedgerService):
    project = _create_project(ledger)
    project_id = project["aggregateId"]
    barrier = threading.Barrier(2)

    def update(index: int):
        barrier.wait(timeout=5)
        try:
            result = ledger.update_project_direction(
                team_id=TEAM,
                project_id=project_id,
                actor=LEAD,
                idempotency_key=f"concurrent-{index}",
                expected_revision=1,
                research_direction=f"direction-{index}",
            )
            return ("ok", index, result)
        except ResearchLedgerRevisionConflictError as error:
            return ("conflict", index, error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(update, [0, 1]))
    wins = [outcome for outcome in outcomes if outcome[0] == "ok"]
    conflicts = [outcome for outcome in outcomes if outcome[0] == "conflict"]
    assert len(wins) == 1
    assert len(conflicts) == 1
    assert conflicts[0][2].current_revision == 2
    assert conflicts[0][2].expected_revision == 1

    final = ledger.get_project(team_id=TEAM, project_id=project_id)
    assert final["revision"] == 2
    assert final["researchDirection"] == f"direction-{wins[0][1]}"
    assert len(ledger.list_events(team_id=TEAM)) == 2


def test_concurrent_same_idempotent_command_applies_once(
    ledger: ResearchLedgerService,
):
    project = _create_project(ledger)
    project_id = project["aggregateId"]
    barrier = threading.Barrier(2)

    def call(_index: int):
        barrier.wait(timeout=5)
        return ledger.update_project_direction(
            team_id=TEAM,
            project_id=project_id,
            actor=LEAD,
            idempotency_key="same-update",
            expected_revision=1,
            research_direction="shared direction",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(call, [0, 1]))
    assert results[0] == results[1]
    final = ledger.get_project(team_id=TEAM, project_id=project_id)
    assert final["revision"] == 2
    assert len(ledger.list_events(team_id=TEAM)) == 2
    assert len(ledger.list_pending_outbox(team_id=TEAM)) == 2


def test_restart_recovers_state_events_idempotency_and_outbox(
    ledger: ResearchLedgerService,
):
    project = _create_project(ledger)
    project_id = project["aggregateId"]
    round_record = _ready_round(ledger, project_id)
    round_id = round_record["aggregateId"]
    experiment_id = _started_experiment(ledger, round_id)
    ledger.submit_experiment_for_review(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=EXECUTOR,
        idempotency_key="restart-submit",
        expected_revision=3,
    )
    ledger.review_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=REVIEWER,
        idempotency_key="restart-review",
        expected_revision=4,
        verdict="passed",
        summary="ok",
    )
    ledger.decide_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key="restart-decide",
        expected_revision=5,
        decision="accepted",
    )

    pending = ledger.list_pending_outbox(team_id=TEAM)
    first_message = pending[0]
    ledger.ack_outbox(
        team_id=TEAM,
        message_id=first_message["messageId"],
        consumer_id="restart-consumer",
    )
    remaining = ledger.list_pending_outbox(team_id=TEAM)
    second_message = remaining[0]
    ledger.retry_outbox(
        team_id=TEAM,
        message_id=second_message["messageId"],
        error="retry after restart",
    )
    expected_events = ledger.list_events(team_id=TEAM)
    expected_pending = ledger.list_pending_outbox(team_id=TEAM)

    reopened = ResearchLedgerService(ledger.database_path)
    assert reopened.get_project(
        team_id=TEAM, project_id=project_id
    ) == ledger.get_project(team_id=TEAM, project_id=project_id)
    assert reopened.get_round(team_id=TEAM, round_id=round_id)["status"] == "running"
    final_experiment = reopened.get_experiment(
        team_id=TEAM, experiment_id=experiment_id
    )
    assert final_experiment["status"] == "accepted"
    assert final_experiment["revision"] == 6
    assert reopened.list_events(team_id=TEAM) == expected_events
    assert reopened.list_pending_outbox(team_id=TEAM) == expected_pending
    assert first_message["messageId"] not in {
        message["messageId"] for message in expected_pending
    }
    assert expected_pending[0]["messageId"] == second_message["messageId"]
    assert expected_pending[0]["attempts"] == 1
    assert expected_pending[0]["lastError"] == "retry after restart"

    replay = reopened.create_project(
        team_id=TEAM,
        actor=LEAD,
        idempotency_key="create-project",
        title="Dawn continuity",
        research_direction="Study recurrent internal state",
        expected_revision=0,
    )
    assert replay == project
    with pytest.raises(ResearchLedgerIdempotencyConflictError):
        reopened.create_project(
            team_id=TEAM,
            actor=LEAD,
            idempotency_key="create-project",
            title="Different after restart",
            research_direction="Study recurrent internal state",
            expected_revision=0,
        )

    connection = sqlite3.connect(str(ledger.database_path))
    try:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    finally:
        connection.close()


def test_events_and_idempotency_records_are_immutable_and_schema_is_versioned(
    ledger: ResearchLedgerService,
):
    _create_project(ledger)
    connection = sqlite3.connect(str(ledger.database_path))
    try:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        for statement in (
            "UPDATE ledger_events SET event_type='tampered'",
            "DELETE FROM ledger_events",
            "UPDATE idempotency_records SET response_json='{}'",
            "DELETE FROM idempotency_records",
        ):
            with pytest.raises(sqlite3.DatabaseError):
                connection.execute(statement)
    finally:
        connection.close()
    assert len(ledger.list_events(team_id=TEAM)) == 1


def test_newer_schema_version_is_rejected(tmp_path):
    path = tmp_path / "future.sqlite3"
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA user_version=99")
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(ResearchLedgerSchemaError):
        ResearchLedgerService(path)
