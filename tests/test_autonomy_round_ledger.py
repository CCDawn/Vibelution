"""Exercise U2 replay and stop through the R1 SQLite service."""

import sqlite3

import pytest

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy.contracts import (
    Binding,
    Evidence,
    Mission,
    Observation,
    Plan,
    Proposal,
    RoundView,
    RunView,
)
from core.web.services.research_ledger_service import ResearchLedgerService
from core.web.services.team_workflow.autonomous import ledger


@pytest.fixture
def run():
    members = [
        Binding(role=role, agentId=role, name=role)
        for role in ("lead", "proposer", "executor", "reviewer")
    ]
    second = Binding(role="proposer", agentId="second", name="Second")
    critic = Binding(role="critic", agentId="critic", name="Critic")
    return RunView(
        runId="multi-round",
        plan=Plan(
            version=2,
            teamId="team",
            mission=Mission(
                goal="验证多轮入账", domain="retrieval", mode="native", maxRounds=2
            ),
            members=members,
            pool=[second, critic],
            planHash="0" * 64,
        ),
        stage="execute",
        status="running",
        rounds=[
            RoundView(
                number=1,
                proposals=[
                    Proposal(agentId="proposer", name="Proposer", candidate="alpha"),
                    Proposal(agentId="second", name="Second", candidate="beta"),
                ],
                critic=critic,
                options=["alpha"],
            )
        ],
        revision=1,
        createdAt="2026-12-29T00:00:00Z",
    )


def _resolve(run, ids, digest, decision):
    project_id, round_id, experiment_id = ids
    current = run.rounds[-1]
    trial = Observation(
        candidate=current.options[0],
        evidence=Evidence(
            source="fixture", scope="synthetic", digest=digest * 64, metrics=[]
        ),
    )
    current = current.model_copy(
        update={
            "trials": [trial],
            "review": f"第 {current.number} 轮复核",
            "decision": decision,
            "roundId": round_id,
            "experimentId": experiment_id,
        }
    )
    return run.model_copy(
        update={
            "stage": "decide",
            "rounds": [*run.rounds[:-1], current],
            "trials": [*run.trials, trial],
            "projectId": project_id,
        }
    )


def _advance(run, options):
    current = run.rounds[-1]
    next_round = RoundView(
        number=2, proposals=current.proposals, critic=current.critic, options=options
    )
    return run.model_copy(
        update={
            "stage": "execute",
            "rounds": [current, next_round],
            "roundId": current.roundId,
            "experimentId": current.experimentId,
        }
    )


def test_rounds_share_a_project_and_replay_only_current_evidence(run, tmp_path):
    db = tmp_path / "r1.sqlite3"
    first_ids = ledger.begin(db, run)
    first = _resolve(run, first_ids, "a", "promote")
    assert ledger.record(db, first) == first_ids
    second = _advance(first, ["beta", "alpha"])
    second_ids = ledger.begin(db, second)
    assert first_ids[0] == second_ids[0]
    assert first_ids[1] != second_ids[1]
    assert first_ids[2] != second_ids[2]
    assert (
        ledger.begin(db, second.model_copy(update={"rounds": second.rounds[-1:]}))
        == second_ids
    )
    with pytest.raises(ValueError, match="决定阶段"):
        ledger.record(
            db,
            second.model_copy(
                update={
                    "stage": "decide",
                    "review": first.rounds[0].review,
                    "decision": "promote",
                }
            ),
        )
    resolved = _resolve(second, second_ids, "b", "retain")
    assert ledger.record(db, resolved) == second_ids

    r1 = ResearchLedgerService(db)
    project, round_id, experiment_id = second_ids
    assert len(r1.list_rounds(team_id="team", project_id=project)) == 2
    assert len(r1.list_experiments(team_id="team", round_id=round_id)) == 1
    experiment = r1.get_experiment(team_id="team", experiment_id=experiment_id)
    assert experiment["proposedBy"] == "second"
    assert experiment["reviewedBy"] == "reviewer"
    assert experiment["decision"] == "rejected"
    assert "U2 决定：retain" in experiment["reviewSummary"]
    assert "第 2 轮复核" in experiment["reviewSummary"]
    assert "b" * 64 in experiment["reviewSummary"]
    assert "a" * 64 not in experiment["reviewSummary"]
    assert "第 1 轮复核" not in experiment["reviewSummary"]
    events = r1.list_events(team_id="team")
    assert len(events) == 23
    assert ledger.record(db, first) == first_ids
    assert ledger.record(db, resolved) == second_ids
    assert r1.list_events(team_id="team") == events


@pytest.mark.parametrize("topic", ["experiment.started", "experiment.reviewed"])
def test_replays_after_interruption_in_second_round(run, tmp_path, topic):
    db = tmp_path / "r1.sqlite3"
    first = _resolve(run, ledger.begin(db, run), "a", "retain")
    ledger.record(db, first)
    second = _advance(first, ["beta"])
    r1 = ResearchLedgerService(db)
    with sqlite3.connect(db) as connection:
        connection.execute(
            "CREATE TRIGGER interrupt_round BEFORE INSERT ON outbox_messages "
            f"WHEN NEW.topic = '{topic}' "
            "BEGIN SELECT RAISE(ABORT, 'interrupted'); END"
        )
        with pytest.raises(sqlite3.DatabaseError, match="interrupted"):
            ids = ledger.begin(db, second)
            ledger.record(db, _resolve(second, ids, "b", "reject"))
        partial = r1.list_events(team_id="team")
        connection.execute("DROP TRIGGER interrupt_round")

    ids = ledger.begin(db, second)
    resolved = _resolve(second, ids, "b", "reject")
    assert ledger.record(db, resolved) == ids
    events = r1.list_events(team_id="team")
    assert events[: len(partial)] == partial
    assert len(events) == 23
    assert ledger.record(db, resolved) == ids
    assert r1.list_events(team_id="team") == events


def test_stop_only_closes_the_current_open_round(run, tmp_path):
    db = tmp_path / "r1.sqlite3"
    first_ids = ledger.begin(db, run)
    first = _resolve(run, first_ids, "a", "retain")
    ledger.record(db, first)
    second = _advance(first, ["beta"])
    r1 = ResearchLedgerService(db)
    before = r1.list_events(team_id="team")
    ledger.close(db, second)
    assert r1.list_events(team_id="team") == before

    ids = ledger.begin(db, second)
    stopped = _resolve(second, ids, "b", "reject")
    ledger.close(db, stopped)
    events = r1.list_events(team_id="team")
    assert r1.get_round(team_id="team", round_id=first_ids[1])["status"] == "completed"
    assert r1.get_round(team_id="team", round_id=ids[1])["status"] == "closed"
    assert (
        r1.get_experiment(team_id="team", experiment_id=ids[2])["status"] == "running"
    )
    assert events[-1]["eventType"] == "round.closed"
    ledger.close(db, stopped)
    assert r1.list_events(team_id="team") == events


def test_v1_keeps_legacy_keys_and_mission_request(run, tmp_path):
    db = tmp_path / "r1.sqlite3"
    legacy = run.model_copy(
        update={
            "rounds": [],
            "plan": Plan(
                teamId="team",
                mission=Mission(goal="验证单轮入账", domain="retrieval"),
                members=run.plan.members,
                planHash=run.plan.planHash,
            ),
        }
    )
    ids = ledger.begin(db, legacy)
    with sqlite3.connect(db) as connection:
        keys = {
            row[0]
            for row in connection.execute(
                "SELECT idempotency_key FROM idempotency_records"
            )
        }
    prefix = f"u1:v1:{sha256_hex({'runId': run.runId})}"
    assert keys == {
        f"{prefix}:{operation}"
        for operation in (
            "create-project",
            "create-round",
            "approve-round",
            "propose-experiment",
            "approve-experiment",
            "start-round",
            "start-experiment",
        )
    }
    experiment = ResearchLedgerService(db).get_experiment(
        team_id="team", experiment_id=ids[2]
    )
    assert experiment["spec"]["mission"] == {
        "goal": "验证单轮入账",
        "domain": "retrieval",
        "mode": "local",
        "maxTrials": 3,
    }
