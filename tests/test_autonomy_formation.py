"""Exercise U1 team bindings and R1 replay in an isolated SQLite database."""

from __future__ import annotations

import sqlite3

import pytest

from core.research.autonomy.contracts import (
    Evidence,
    Metric,
    Mission,
    Observation,
    RunView,
)
from core.web.services.research_ledger_service import ResearchLedgerService
from core.web.services.team_workflow.autonomous import formation, ledger


@pytest.fixture
def team():
    return {
        "teamId": "research-test",
        "status": "active",
        "members": [
            {"agentId": "lead-id", "agentName": "Lead", "role": "research_lead"},
            {"agentId": "proposal-id", "agentName": "Proposer", "role": "科研导师"},
            {
                "agentId": "execute-id",
                "agentName": "Executor",
                "responsibilities": ["实验执行"],
            },
            {
                "agentId": "review-id",
                "agentName": "Reviewer",
                "role": "independent_reviewer",
            },
        ],
    }


@pytest.fixture
def mission():
    return Mission(goal="验证检索指标", domain="retrieval")


def test_plan_is_stable_and_changes_with_binding_or_mission(team, mission):
    first = formation.plan(team, mission)
    assert [member.agentId for member in first.members] == [
        "lead-id",
        "proposal-id",
        "execute-id",
        "review-id",
    ]
    team["members"].insert(
        0, {"agentId": "aa-disabled", "role": "lead", "enabled": False}
    )
    team["members"].append(
        {"agentId": "aa-archived", "role": "reviewer", "agentStatus": "archived"}
    )
    team["members"].append(
        {"agentId": "aa-stale", "role": "executor", "agentStatus": "stale"}
    )
    team["members"].append(team["members"][1].copy())
    team["members"].reverse()
    assert formation.plan(team, mission) == first
    assert (
        formation.plan(team, mission.model_copy(update={"maxTrials": 2})).planHash
        != first.planHash
    )
    reviewer = next(row for row in team["members"] if row["agentId"] == "review-id")
    reviewer["agentId"] = "replacement-id"
    assert formation.plan(team, mission).planHash != first.planHash
    reviewer["agentStatus"] = "disabled"
    with pytest.raises(ValueError, match="reviewer"):
        formation.plan(team, mission)


def test_plan_finds_distinct_actors_or_blocks(team, mission):
    team["members"] = [
        {"agentId": "lead-id", "role": "lead"},
        {"agentId": "proposal-id", "role": "proposer"},
        {"agentId": "shared-id", "responsibilities": ["实验执行", "独立复核"]},
        {"agentId": "spare-id", "responsibilities": ["实验执行"]},
    ]
    bindings = {
        member.role: member.agentId for member in formation.plan(team, mission).members
    }
    assert bindings["reviewer"] == "shared-id"
    assert bindings["executor"] == "spare-id"

    team["members"].pop()
    with pytest.raises(ValueError, match="独立任职"):
        formation.plan(team, mission)


def _run(team, mission, decision):
    observation = Observation(
        candidate="candidate-a",
        evidence=Evidence(
            source="local-fixture",
            scope="synthetic",
            digest="a" * 64,
            metrics=[
                Metric(name="quality", direction="maximize", value=0.5, baseline=0.5)
            ],
        ),
    )
    return RunView(
        runId="run-formation",
        plan=formation.plan(team, mission),
        status="running",
        stage="decide",
        trials=[observation],
        review="规则复算结果",
        decision=decision,
        revision=3,
        createdAt="2026-12-29T00:00:00Z",
    )


@pytest.mark.parametrize(
    ("decision", "r1_verdict", "r1_decision"),
    [
        ("promote", "passed", "accepted"),
        ("retain", "passed", "rejected"),
        ("reject", "rejected", "rejected"),
    ],
)
def test_ledger_records_actual_roles_and_replays(
    team, mission, tmp_path, decision, r1_verdict, r1_decision
):
    db = tmp_path / "r1.sqlite3"
    run = _run(team, mission, decision)
    starting = run.model_copy(
        update={"stage": "execute", "review": "", "decision": "", "trials": []}
    )
    project_id, round_id, experiment_id = ids = ledger.begin(db, starting)
    persisted = ResearchLedgerService(db)
    team_id = team["teamId"]
    assert (
        persisted.get_experiment(team_id=team_id, experiment_id=experiment_id)["status"]
        == "running"
    )
    assert ledger.begin(db, starting) == ids
    assert ledger.record(db, run) == ids
    project = persisted.get_project(team_id=team_id, project_id=project_id)
    round_record = persisted.get_round(team_id=team_id, round_id=round_id)
    experiment = persisted.get_experiment(team_id=team_id, experiment_id=experiment_id)
    assert project["createdBy"] == "lead-id"
    assert round_record["status"] == "completed"
    assert experiment["proposedBy"] == "proposal-id"
    assert experiment["approvedBy"] == experiment["decidedBy"] == "lead-id"
    assert experiment["executedBy"] == experiment["submittedBy"] == "execute-id"
    assert experiment["reviewedBy"] == "review-id"
    assert experiment["reviewVerdict"] == r1_verdict
    assert experiment["decision"] == r1_decision
    assert experiment["spec"]["executionMethod"] == "确定性策略自动运行"
    assert experiment["spec"]["reviewMethod"] == "规则复算"
    assert f"U1 决定：{decision}" in experiment["reviewSummary"]
    assert run.trials[0].evidence.digest in experiment["reviewSummary"]
    events = persisted.list_events(team_id=team_id)
    assert len(events) == 12
    assert ledger.record(db, run) == ids
    assert persisted.list_events(team_id=team_id) == events


def test_ledger_resumes_after_interruption_during_record(team, mission, tmp_path):
    db = tmp_path / "r1.sqlite3"
    run = _run(team, mission, "reject")
    persisted = ResearchLedgerService(db)
    connection = sqlite3.connect(db)
    try:
        connection.execute(
            "CREATE TRIGGER stop_review BEFORE INSERT ON outbox_messages "
            "WHEN NEW.topic = 'experiment.reviewed' "
            "BEGIN SELECT RAISE(ABORT, 'interrupted'); END"
        )
        with pytest.raises(sqlite3.DatabaseError, match="interrupted"):
            ledger.record(db, run)
        partial_events = persisted.list_events(team_id=team["teamId"])
        assert len(partial_events) == 8
        connection.execute("DROP TRIGGER stop_review")
    finally:
        connection.close()

    ids = ledger.record(db, run)
    events = persisted.list_events(team_id=team["teamId"])
    assert events[: len(partial_events)] == partial_events
    assert len(events) == 12
    assert ledger.record(db, run) == ids


def test_ledger_rejects_premature_or_unknown_decisions_before_writing(
    team, mission, tmp_path
):
    db = tmp_path / "r1.sqlite3"
    run = _run(team, mission, "retain")
    for update in (
        {"stage": "execute"},
        {"trials": []},
        {"review": ""},
        {"decision": "done"},
    ):
        with pytest.raises(ValueError):
            ledger.record(db, run.model_copy(update=update))
    with pytest.raises(ValueError):
        ledger.begin(db, run)
    assert not db.exists()
