"""Isolated acceptance for the read-only R3 research ledger workflow projection."""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from config.models import ResearchR3RuntimeConfig, ResearchR4RuntimeConfig
from core.web.routes import research_r3
from core.web.services import (
    research_ledger_projection,
    research_r3_runtime,
    team_service,
)
from core.web.services.research_ledger_service import (
    Actor,
    ResearchLedgerService,
    Role,
)

LEAD = Actor("lead-projection", Role.RESEARCH_LEAD)
MENTOR = Actor("mentor-projection", Role.RESEARCH_MENTOR)
EXECUTOR = Actor("executor-projection", Role.EXECUTOR)
REVIEWER = Actor("reviewer-projection", Role.INDEPENDENT_REVIEWER)


class _StepClock:
    """Give every ledger write a distinct, monotonic UTC timestamp."""

    def __init__(self) -> None:
        self._value = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        current = self._value
        self._value += timedelta(milliseconds=1)
        return current


def _key(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "workspace-home"))
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(research_r3_runtime, "PROJECT_ROOT", tmp_path)
    config = ResearchR3RuntimeConfig(
        enabled=False,
        data_dir=str(tmp_path / "r3-data"),
    )
    monkeypatch.setattr(
        research_r3_runtime,
        "load_research_r3_runtime_config",
        lambda: config,
    )
    team = team_service.create_team(
        name=f"Ledger Projection {uuid.uuid4().hex[:8]}"
    )
    team_id = str(team["teamId"])
    app = FastAPI()
    app.include_router(research_r3.router, prefix="/api")
    client = TestClient(app)
    yield SimpleNamespace(
        tmp_path=tmp_path,
        team_id=team_id,
        config=config,
        app=app,
        client=client,
        db_path=research_ledger_projection.resolve_research_ledger_database_path(
            team_id
        ),
        url=f"/api/teams/{team_id}/research-r3/workflow",
    )
    client.close()


def _ledger(env: Any, clock: _StepClock | None = None) -> ResearchLedgerService:
    return ResearchLedgerService(env.db_path, clock=clock or _StepClock())


def _create_project(
    ledger: ResearchLedgerService, team_id: str, *, title: str
) -> str:
    result = ledger.create_project(
        team_id=team_id,
        actor=LEAD,
        idempotency_key=_key("project"),
        title=title,
        research_direction="read-only projection test",
        expected_revision=0,
    )
    return str(result["aggregateId"])


def _create_round(
    ledger: ResearchLedgerService,
    team_id: str,
    project_id: str,
    *,
    title: str,
    objective: str = "Projection test objective",
) -> str:
    result = ledger.create_round(
        team_id=team_id,
        project_id=project_id,
        actor=LEAD,
        idempotency_key=_key("round"),
        title=title,
        objective=objective,
        expected_revision=0,
    )
    round_id = str(result["aggregateId"])
    ledger.approve_round(
        team_id=team_id,
        round_id=round_id,
        actor=LEAD,
        idempotency_key=_key("approve-round"),
        expected_revision=1,
    )
    return round_id


def _propose_experiment(
    ledger: ResearchLedgerService,
    team_id: str,
    round_id: str,
    *,
    title: str,
    spec: dict[str, Any] | None = None,
) -> str:
    result = ledger.propose_experiment(
        team_id=team_id,
        round_id=round_id,
        actor=MENTOR,
        idempotency_key=_key("experiment"),
        title=title,
        spec=spec or {"hypothesis": title},
        expected_revision=0,
    )
    return str(result["aggregateId"])


def _read_workflow(env: Any) -> dict[str, Any]:
    response = env.client.get(env.url)
    assert response.status_code == 200, response.text
    return response.json()


def _read_direct(env: Any) -> dict[str, Any]:
    return research_ledger_projection.read_research_workflow(
        env.team_id, config=env.config
    )


def _automation_path(env: Any) -> Path:
    return env.db_path.parent / "automation.json"


def _automation_payload(
    env: Any,
    round_id: str,
    *,
    next_round_id: str = "",
    **overrides: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "teamId": env.team_id,
        "roundId": round_id,
        "stage": "review_ready",
        "updatedAt": "2026-02-01T08:30:00.250Z",
        "knowledgeId": "kitem-0123456789ab",
        "nextRoundId": next_round_id,
        "completedLanes": 2,
        "totalLanes": 3,
    }
    payload.update(overrides)
    return payload


def _write_automation(env: Any, payload: dict[str, Any]) -> Path:
    target = _automation_path(env)
    staging = target.with_name(".automation.json.staging")
    staging.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(staging, target)
    return target


def test_workflow_projects_real_ledger_tree_and_hides_raw_specs(env):
    ledger = _ledger(env)
    project_one = _create_project(ledger, env.team_id, title="Project One")
    round_one = _create_round(
        ledger,
        env.team_id,
        project_one,
        title="Round One",
        objective="Objective one",
    )
    raw_spec = {
        "hypothesis": "never expose this spec",
        "apiKey": "TOP_SECRET_SPEC_VALUE",
        "localFile": "C:/private/credentials.json",
        "blob": "x" * 20_000,
    }
    experiment_one = _propose_experiment(
        ledger,
        env.team_id,
        round_one,
        title="Experiment One",
        spec=raw_spec,
    )
    experiment_two = _propose_experiment(
        ledger, env.team_id, round_one, title="Experiment Two"
    )

    ledger.approve_experiment(
        team_id=env.team_id,
        experiment_id=experiment_one,
        actor=LEAD,
        idempotency_key=_key("approve-e1"),
        expected_revision=1,
    )
    ledger.start_round(
        team_id=env.team_id,
        round_id=round_one,
        actor=EXECUTOR,
        idempotency_key=_key("start-r1"),
        expected_revision=2,
    )
    ledger.start_experiment(
        team_id=env.team_id,
        experiment_id=experiment_one,
        actor=EXECUTOR,
        idempotency_key=_key("start-e1"),
        expected_revision=2,
    )
    ledger.submit_experiment_for_review(
        team_id=env.team_id,
        experiment_id=experiment_one,
        actor=EXECUTOR,
        idempotency_key=_key("submit-e1"),
        expected_revision=3,
    )
    ledger.review_experiment(
        team_id=env.team_id,
        experiment_id=experiment_one,
        actor=REVIEWER,
        idempotency_key=_key("review-e1"),
        expected_revision=4,
        verdict="passed",
        summary="Independent review passed",
    )
    ledger.decide_experiment(
        team_id=env.team_id,
        experiment_id=experiment_one,
        actor=LEAD,
        idempotency_key=_key("decide-e1"),
        expected_revision=5,
        decision="accepted",
    )

    round_two = _create_round(
        ledger,
        env.team_id,
        project_one,
        title="Round Two",
        objective="Objective two",
    )
    project_two = _create_project(ledger, env.team_id, title="Project Two")
    round_three = _create_round(
        ledger,
        env.team_id,
        project_two,
        title="Round Three",
        objective="Objective three",
    )
    rejected = _propose_experiment(
        ledger, env.team_id, round_three, title="Rejected Experiment"
    )
    ledger.decide_experiment(
        team_id=env.team_id,
        experiment_id=rejected,
        actor=LEAD,
        idempotency_key=_key("reject-e3"),
        expected_revision=1,
        decision="rejected",
    )
    pending = _propose_experiment(
        ledger, env.team_id, round_three, title="Pending Experiment"
    )

    response = env.client.get(env.url)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["teamId"] == env.team_id
    assert data["r4Enabled"] is False
    assert [project["projectId"] for project in data["projects"]] == [
        project_two,
        project_one,
    ]
    assert set(data["projects"][0]) == {"projectId", "title", "rounds"}

    first_project = data["projects"][0]
    assert first_project["title"] == "Project Two"
    assert [item["roundId"] for item in first_project["rounds"]] == [round_three]
    round_three_data = first_project["rounds"][0]
    assert round_three_data["status"] == "ready"
    assert [item["experimentId"] for item in round_three_data["experiments"]] == [
        pending,
        rejected,
    ]
    assert [item["status"] for item in round_three_data["experiments"]] == [
        "proposed",
        "rejected",
    ]
    assert all(
        item["reviewSummary"] == ""
        for item in round_three_data["experiments"]
    )
    pending_data, rejected_data = round_three_data["experiments"]
    assert [actor["stage"] for actor in pending_data["actors"]] == ["proposed"]
    assert pending_data["reviewVerdict"] is None
    assert pending_data["decision"] is None
    assert [actor["stage"] for actor in rejected_data["actors"]] == ["proposed", "decided"]
    assert rejected_data["reviewVerdict"] is None
    assert rejected_data["decision"] == "rejected"

    second_project = data["projects"][1]
    assert [item["roundId"] for item in second_project["rounds"]] == [
        round_two,
        round_one,
    ]
    assert second_project["rounds"][0]["status"] == "ready"
    running_round = second_project["rounds"][1]
    assert set(running_round) == {
        "roundId",
        "title",
        "objective",
        "status",
        "updatedAt",
        "experiments",
    }
    assert running_round["title"] == "Round One"
    assert running_round["objective"] == "Objective one"
    assert running_round["status"] == "running"
    assert running_round["updatedAt"]
    assert [
        item["experimentId"] for item in running_round["experiments"]
    ] == [experiment_one, experiment_two]
    recorded = ledger.get_experiment(team_id=env.team_id, experiment_id=experiment_one)
    assert running_round["experiments"][0] == {
        "experimentId": experiment_one,
        "title": "Experiment One",
        "status": "accepted",
        "reviewSummary": "Independent review passed",
        "actors": [
            {"stage": stage, "actorId": actor.actor_id, "role": actor.role, "at": recorded[key]}
            for stage, actor, key in (
                ("proposed", MENTOR, "proposedAt"),
                ("approved", LEAD, "approvedAt"),
                ("executed", EXECUTOR, "startedAt"),
                ("submitted", EXECUTOR, "submittedAt"),
                ("reviewed", REVIEWER, "reviewedAt"),
                ("decided", LEAD, "decidedAt"),
            )
        ],
        "reviewVerdict": "passed",
        "decision": "accepted",
    }
    second_record = ledger.get_experiment(team_id=env.team_id, experiment_id=experiment_two)
    assert running_round["experiments"][1] == {
        "experimentId": experiment_two,
        "title": "Experiment Two",
        "status": "proposed",
        "reviewSummary": "",
        "actors": [{
            "stage": "proposed",
            "actorId": MENTOR.actor_id,
            "role": MENTOR.role,
            "at": second_record["proposedAt"],
        }],
        "reviewVerdict": None,
        "decision": None,
    }

    assert "TOP_SECRET_SPEC_VALUE" not in response.text
    assert "C:/private/credentials.json" not in response.text
    assert '"apiKey"' not in response.text
    assert '"blob"' not in response.text


def test_missing_ledger_returns_empty_without_creating_directories(env, monkeypatch):
    monkeypatch.setattr(team_service, "get_team", lambda *_: pytest.fail("read may repair roster"))
    assert not env.db_path.exists()
    assert not env.db_path.parent.exists()
    assert not (env.tmp_path / "r3-data").exists()

    data = _read_workflow(env)

    assert data["teamId"] == env.team_id
    assert data["r4Enabled"] is False
    assert data["projects"] == []
    assert data.get("automation") is None
    assert "automation" not in _read_direct(env)
    assert not env.db_path.exists()
    assert not env.db_path.parent.exists()
    assert not (env.tmp_path / "r3-data").exists()


def test_empty_ledger_returns_empty_projects_and_matches_r3_path(env):
    _ledger(env)
    expected = research_r3_runtime.resolve_research_r3_storage_paths(
        env.team_id,
        data_dir=env.config.data_dir,
        project_root=env.tmp_path,
    ).ledger_database
    assert env.db_path == expected

    data = _read_workflow(env)

    assert data["teamId"] == env.team_id
    assert data["r4Enabled"] is False
    assert data["projects"] == []
    assert data.get("automation") is None


def test_zero_byte_ledger_file_returns_empty(env):
    env.db_path.parent.mkdir(parents=True, exist_ok=True)
    env.db_path.write_bytes(b"")

    data = _read_workflow(env)

    assert data["teamId"] == env.team_id
    assert data["r4Enabled"] is False
    assert data["projects"] == []
    assert data.get("automation") is None


def test_team_isolation_and_cross_team_rows_are_excluded(env):
    ledger_a = _ledger(env)
    project_a = _create_project(ledger_a, env.team_id, title="Team A Project")
    round_a = _create_round(ledger_a, env.team_id, project_a, title="Team A Round")
    experiment_a = _propose_experiment(ledger_a, env.team_id, round_a, title="Team A Experiment")
    team_b = str(
        team_service.create_team(name=f"Other Team {uuid.uuid4().hex[:8]}")[
            "teamId"
        ]
    )
    db_b = research_ledger_projection.resolve_research_ledger_database_path(
        team_b
    )
    assert db_b != env.db_path
    ledger_b = ResearchLedgerService(db_b, clock=_StepClock())
    project_b = _create_project(ledger_b, team_b, title="Team B Project")

    with sqlite3.connect(str(env.db_path)) as raw:
        raw.execute(
            "INSERT INTO research_projects ("
            "id, team_id, title, research_direction, status, revision, "
            "created_by, created_role, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, 'active', 1, ?, ?, ?, ?)",
            (
                "prj_cross_team",
                team_b,
                "Cross Team Project",
                "injected",
                "lead-cross",
                "research_lead",
                "2026-02-01T00:00:00.000Z",
                "2026-02-01T00:00:00.000Z",
            ),
        )
        raw.executemany(
            "INSERT INTO experiment_specs ("
            "id, team_id, project_id, round_id, title, spec_json, spec_digest, "
            "status, revision, proposed_by, proposed_role, proposed_at, updated_at"
            ") SELECT ?, ?, ?, round_id, title, spec_json, spec_digest, status, "
            "revision, ?, proposed_role, proposed_at, updated_at "
            "FROM experiment_specs WHERE id=?",
            [
                ("exp_cross_team", team_b, project_a, "actor-cross-team", experiment_a),
                ("exp_cross_project", env.team_id, project_b, "actor-cross-project", experiment_a),
            ],
        )

    response_a = env.client.get(env.url)
    assert response_a.status_code == 200, response_a.text
    assert [
        item["projectId"] for item in response_a.json()["projects"]
    ] == [project_a]
    experiments = response_a.json()["projects"][0]["rounds"][0]["experiments"]
    assert [item["experimentId"] for item in experiments] == [experiment_a]
    assert "actor-cross-" not in response_a.text

    response_b = env.client.get(
        f"/api/teams/{team_b}/research-r3/workflow"
    )
    assert response_b.status_code == 200, response_b.text
    assert [
        item["projectId"] for item in response_b.json()["projects"]
    ] == [project_b]


def test_unknown_team_returns_404_without_creating_storage(env):
    missing_team = f"missing-{uuid.uuid4().hex[:8]}"
    response = env.client.get(
        f"/api/teams/{missing_team}/research-r3/workflow"
    )
    assert response.status_code == 404
    assert not (env.tmp_path / "r3-data").exists()


def test_live_ledger_updates_are_visible_without_restart(env):
    ledger = _ledger(env)
    project_id = _create_project(ledger, env.team_id, title="Live Project")
    round_id = _create_round(
        ledger,
        env.team_id,
        project_id,
        title="Live Round",
        objective="Live objective",
    )
    experiment_id = _propose_experiment(
        ledger, env.team_id, round_id, title="Live Experiment"
    )

    first = _read_workflow(env)
    first_round = first["projects"][0]["rounds"][0]
    assert first_round["status"] == "ready"
    [first_experiment] = first_round["experiments"]
    assert first_experiment["experimentId"] == experiment_id
    assert first_experiment["status"] == "proposed"
    assert [actor["stage"] for actor in first_experiment["actors"]] == ["proposed"]

    second_experiment = _propose_experiment(
        ledger, env.team_id, round_id, title="Second Live Experiment"
    )
    ledger.approve_experiment(
        team_id=env.team_id,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key=_key("live-approve"),
        expected_revision=1,
    )
    ledger.start_round(
        team_id=env.team_id,
        round_id=round_id,
        actor=EXECUTOR,
        idempotency_key=_key("live-start-round"),
        expected_revision=2,
    )
    second = _read_workflow(env)
    second_round = second["projects"][0]["rounds"][0]
    assert second_round["status"] == "running"
    assert second_round["updatedAt"] != first_round["updatedAt"]
    by_id = {
        item["experimentId"]: item for item in second_round["experiments"]
    }
    assert set(by_id) == {experiment_id, second_experiment}
    assert by_id[experiment_id]["status"] == "approved"
    assert by_id[second_experiment]["status"] == "proposed"

    ledger.start_experiment(
        team_id=env.team_id,
        experiment_id=experiment_id,
        actor=EXECUTOR,
        idempotency_key=_key("live-start"),
        expected_revision=2,
    )
    ledger.submit_experiment_for_review(
        team_id=env.team_id,
        experiment_id=experiment_id,
        actor=EXECUTOR,
        idempotency_key=_key("live-submit"),
        expected_revision=3,
    )
    third = _read_workflow(env)
    third_by_id = {
        item["experimentId"]: item
        for item in third["projects"][0]["rounds"][0]["experiments"]
    }
    assert third_by_id[experiment_id]["status"] == "awaiting_review"

    ledger.review_experiment(
        team_id=env.team_id,
        experiment_id=experiment_id,
        actor=REVIEWER,
        idempotency_key=_key("live-review"),
        expected_revision=4,
        verdict="passed",
        summary="Live review summary",
    )
    fourth = _read_workflow(env)
    fourth_by_id = {
        item["experimentId"]: item
        for item in fourth["projects"][0]["rounds"][0]["experiments"]
    }
    assert fourth_by_id[experiment_id]["status"] == "reviewed"
    assert fourth_by_id[experiment_id]["reviewSummary"] == "Live review summary"
    assert fourth_by_id[experiment_id]["reviewVerdict"] == "passed"
    assert fourth_by_id[experiment_id]["decision"] is None

    ledger.decide_experiment(
        team_id=env.team_id,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key=_key("live-decide"),
        expected_revision=5,
        decision="accepted",
    )
    final = _read_workflow(env)
    final_round = final["projects"][0]["rounds"][0]
    final_by_id = {
        item["experimentId"]: item for item in final_round["experiments"]
    }
    assert final_by_id[experiment_id]["status"] == "accepted"
    assert final_by_id[experiment_id]["reviewSummary"] == "Live review summary"
    assert final_by_id[experiment_id]["decision"] == "accepted"


@pytest.mark.parametrize("drop_decision", [False, True])
def test_workflow_handles_legacy_columns_and_requires_complete_actor_evidence(env, drop_decision):
    ledger = _ledger(env)
    project_id = _create_project(ledger, env.team_id, title="Legacy Project")
    round_id = _create_round(ledger, env.team_id, project_id, title="Legacy Round")
    experiment_id = _propose_experiment(ledger, env.team_id, round_id, title="Legacy Experiment")
    ledger.decide_experiment(
        team_id=env.team_id,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key=_key("legacy-reject"),
        expected_revision=1,
        decision="rejected",
    )
    with sqlite3.connect(env.db_path) as db:
        db.execute("ALTER TABLE experiment_specs DROP COLUMN decided_role")
        db.execute("ALTER TABLE experiment_specs DROP COLUMN review_verdict")
        if drop_decision:
            db.execute("ALTER TABLE experiment_specs DROP COLUMN decision")
            db.execute("UPDATE experiment_specs SET proposed_by=?", ("PRIVATE_LEGACY_ACTOR" * 20,))

    before = env.db_path.read_bytes()
    response = env.client.get(env.url)
    assert response.status_code == 200, response.text
    [experiment] = response.json()["projects"][0]["rounds"][0]["experiments"]
    assert experiment["experimentId"] == experiment_id
    assert experiment["status"] == "rejected"
    assert experiment["reviewVerdict"] is None
    assert experiment["decision"] == (None if drop_decision else "rejected")
    assert [actor["stage"] for actor in experiment["actors"]] == (
        [] if drop_decision else ["proposed"]
    )
    assert "PRIVATE_LEGACY_ACTOR" not in response.text
    assert env.db_path.read_bytes() == before


def test_r4_enabled_uses_process_runtime_and_team_whitelist(env):
    ledger = _ledger(env)
    project_id = _create_project(ledger, env.team_id, title="R4 Switch Project")
    other_team = f"other-{uuid.uuid4().hex[:8]}"

    def project_ids() -> list[str]:
        return [item["projectId"] for item in _read_workflow(env)["projects"]]

    env.app.state.research_r4 = None
    assert _read_workflow(env)["r4Enabled"] is False
    assert project_ids() == [project_id]

    env.app.state.research_r4 = SimpleNamespace(
        config=ResearchR4RuntimeConfig(enabled=True, team_ids=[other_team])
    )
    assert _read_workflow(env)["r4Enabled"] is False
    assert project_ids() == [project_id]

    env.app.state.research_r4 = SimpleNamespace(
        config=ResearchR4RuntimeConfig(enabled=False, team_ids=[env.team_id])
    )
    assert _read_workflow(env)["r4Enabled"] is False
    assert project_ids() == [project_id]

    env.app.state.research_r4 = SimpleNamespace(
        config=ResearchR4RuntimeConfig(enabled=True, team_ids=[env.team_id])
    )
    assert _read_workflow(env)["r4Enabled"] is True
    assert project_ids() == [project_id]

    env.app.state.research_r4 = None
    assert _read_workflow(env)["r4Enabled"] is False
    assert project_ids() == [project_id]


def test_projection_uses_fixed_queries_and_never_selects_raw_specs(
    env, monkeypatch: pytest.MonkeyPatch
):
    ledger = _ledger(env)
    for project_index in range(2):
        project_id = _create_project(
            ledger, env.team_id, title=f"Project {project_index}"
        )
        for round_index in range(2):
            round_id = _create_round(
                ledger,
                env.team_id,
                project_id,
                title=f"Round {project_index}-{round_index}",
            )
            for experiment_index in range(2):
                _propose_experiment(
                    ledger,
                    env.team_id,
                    round_id,
                    title=(
                        f"Experiment {project_index}-{round_index}-"
                        f"{experiment_index}"
                    ),
                    spec={"hypothesis": "bounded query", "secret": "RAW_SPEC_ONLY"},
                )

    statements: list[str] = []
    original = research_ledger_projection._open_readonly_snapshot

    def traced(path):
        connection = original(path)
        assert connection.execute("PRAGMA query_only").fetchone()[0] == 1
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(
        research_ledger_projection, "_open_readonly_snapshot", traced
    )

    response = env.client.get(env.url)
    assert response.status_code == 200, response.text
    data = response.json()
    assert len(data["projects"]) == 2
    assert sum(len(item["rounds"]) for item in data["projects"]) == 4
    assert (
        sum(
            len(round_item["experiments"])
            for project in data["projects"]
            for round_item in project["rounds"]
        )
        == 8
    )

    def query_count(fragment: str) -> int:
        return sum(1 for sql in statements if fragment in sql)

    assert query_count("FROM research_projects") == 1
    assert query_count("FROM research_rounds") == 1
    assert query_count("FROM experiment_specs") == 1
    assert query_count("SELECT name FROM pragma_table_info('experiment_specs')") == 1
    assert all(
        sql.startswith(("SELECT ", "-- PRAGMA table_info"))
        or sql in {"PRAGMA user_version", "BEGIN", "ROLLBACK"}
        for sql in statements
    )
    assert not any("spec_json" in sql for sql in statements)
    assert not any("ledger_events" in sql and "sqlite_schema" not in sql for sql in statements)
    assert not any("outbox_messages" in sql and "sqlite_schema" not in sql for sql in statements)
    assert "RAW_SPEC_ONLY" not in response.text


def test_projection_caps_results_and_keeps_newest_first(
    env, monkeypatch: pytest.MonkeyPatch
):
    ledger = _ledger(env)
    older_project = _create_project(ledger, env.team_id, title="Older Project")
    _create_round(ledger, env.team_id, older_project, title="Older Round")
    newer_project = _create_project(ledger, env.team_id, title="Newer Project")
    newer_round = _create_round(
        ledger, env.team_id, newer_project, title="Newer Round"
    )
    _propose_experiment(
        ledger, env.team_id, newer_round, title="Earlier Experiment"
    )
    newest_experiment = _propose_experiment(
        ledger, env.team_id, newer_round, title="Newest Experiment"
    )

    monkeypatch.setattr(research_ledger_projection, "MAX_PROJECTS", 1)
    monkeypatch.setattr(
        research_ledger_projection, "MAX_ROUNDS_PER_PROJECT", 1
    )
    monkeypatch.setattr(
        research_ledger_projection, "MAX_EXPERIMENTS_PER_ROUND", 1
    )

    data = _read_workflow(env)
    assert [item["projectId"] for item in data["projects"]] == [
        newer_project
    ]
    rounds = data["projects"][0]["rounds"]
    assert [item["roundId"] for item in rounds] == [newer_round]
    assert [
        item["experimentId"] for item in rounds[0]["experiments"]
    ] == [newest_experiment]


def test_automation_projects_valid_state_and_live_updates(env):
    ledger = _ledger(env)
    project_one = _create_project(ledger, env.team_id, title="Automation Project")
    round_one = _create_round(
        ledger, env.team_id, project_one, title="Automation Round"
    )
    round_two = _create_round(
        ledger, env.team_id, project_one, title="Next Automation Round"
    )
    other_project = _create_project(ledger, env.team_id, title="Other Project")
    other_round = _create_round(
        ledger, env.team_id, other_project, title="Other Round"
    )
    payload = _automation_payload(
        env, round_one, next_round_id=round_two
    )
    _write_automation(env, payload)

    response = env.client.get(env.url)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["automation"] == payload
    assert set(data["automation"]) == {
        "teamId",
        "roundId",
        "stage",
        "updatedAt",
        "knowledgeId",
        "nextRoundId",
        "completedLanes",
        "totalLanes",
    }
    projects = {item["projectId"]: item for item in data["projects"]}
    assert [item["roundId"] for item in projects[project_one]["rounds"]] == [
        round_two,
        round_one,
    ]
    assert [item["roundId"] for item in projects[other_project]["rounds"]] == [
        other_round
    ]

    updated = _automation_payload(
        env,
        round_two,
        stage="recorded",
        updatedAt="2026-02-02T09:00:00+00:00",
        knowledgeId="",
        completedLanes=0,
        totalLanes=0,
    )
    _write_automation(env, updated)
    live = _read_workflow(env)
    assert live["automation"] == updated
    assert [item["projectId"] for item in live["projects"]] == [
        item["projectId"] for item in data["projects"]
    ]

    _automation_path(env).unlink()
    restored = _read_workflow(env)
    assert restored.get("automation") is None
    assert len(restored["projects"]) == 2
    assert "automation" not in _read_direct(env)


def test_automation_accepts_all_stages_timestamps_and_lane_bounds(env):
    ledger = _ledger(env)
    project_id = _create_project(ledger, env.team_id, title="Stage Project")
    round_id = _create_round(ledger, env.team_id, project_id, title="Stage Round")
    cases = [
        ("collecting", "2026-02-01T00:00:00Z", 0, 0, "kitem-0123456789ab"),
        ("verified", "2026-02-01T00:00:00.1Z", 1, 2, "kitem-0123456789ab"),
        ("reviewing", "2026-02-01T00:00:00.123456Z", 2, 2, "kitem-0123456789ab"),
        ("review_ready", "2026-02-01T00:00:00+00:00", 3, 4, ""),
        ("recorded", "2026-02-01T00:00:00.123456789Z", 127, 128, "kitem-0123456789ab"),
        ("drafted", "2024-02-29T23:59:59.999999Z", 128, 128, "kitem-000000000000"),
        ("blocked", "2030-12-31T23:59:59Z", 0, 128, "kitem-ffffffffffff"),
    ]
    for stage, updated_at, completed, total, knowledge_id in cases:
        payload = _automation_payload(
            env,
            round_id,
            stage=stage,
            updatedAt=updated_at,
            knowledgeId=knowledge_id,
            completedLanes=completed,
            totalLanes=total,
        )
        _write_automation(env, payload)
        assert _read_direct(env)["automation"] == payload, stage


def test_bad_automation_files_keep_old_shape_and_r3_available(env):
    ledger = _ledger(env)
    project_id = _create_project(ledger, env.team_id, title="Fallback Project")
    round_id = _create_round(
        ledger, env.team_id, project_id, title="Fallback Round"
    )
    baseline = _read_direct(env)
    assert set(baseline) == {"teamId", "r4Enabled", "projects"}

    base = _automation_payload(env, round_id)
    missing = dict(base)
    missing.pop("knowledgeId")
    extra = {**base, "rawSpec": "SECRET_EXTRA_FIELD"}
    duplicate = (
        json.dumps(base, separators=(",", ":"))[:-1]
        + ',"stage":"blocked"}'
    )
    non_finite = json.dumps(base, separators=(",", ":")).replace(
        '"completedLanes":2', '"completedLanes":NaN'
    )
    bad_documents = [
        ("empty", b""),
        ("encoding", b"\xff\xfe\x00"),
        ("syntax", b'{"stage":'),
        ("not-object", json.dumps([base]).encode("utf-8")),
        ("missing", json.dumps(missing).encode("utf-8")),
        ("extra", json.dumps(extra).encode("utf-8")),
        ("duplicate", duplicate.encode("utf-8")),
        ("non-finite", non_finite.encode("utf-8")),
    ]
    target = _automation_path(env)
    for label, raw in bad_documents:
        target.write_bytes(raw)
        data = _read_direct(env)
        assert "automation" not in data, label
        assert data["projects"][0]["projectId"] == project_id, label
        assert data["projects"][0]["rounds"][0]["roundId"] == round_id, label

    valid_bytes = json.dumps(base, separators=(",", ":")).encode("utf-8")
    exact_limit = valid_bytes + b" " * (
        research_ledger_projection.MAX_AUTOMATION_BYTES - len(valid_bytes)
    )
    target.write_bytes(exact_limit)
    assert _read_direct(env)["automation"] == base

    oversized = exact_limit + b" "
    target.write_bytes(oversized)
    assert len(oversized) > research_ledger_projection.MAX_AUTOMATION_BYTES
    assert "automation" not in _read_direct(env)

    target.write_bytes(json.dumps(extra).encode("utf-8"))
    response = env.client.get(env.url)
    assert response.status_code == 200, response.text
    assert response.json().get("automation") is None
    assert "SECRET_EXTRA_FIELD" not in response.text

    target.unlink()
    target.mkdir()
    assert "automation" not in _read_direct(env)
    response = env.client.get(env.url)
    assert response.status_code == 200, response.text
    assert response.json().get("automation") is None
    target.rmdir()


def test_automation_rejects_symlink_file(env):
    ledger = _ledger(env)
    project_id = _create_project(ledger, env.team_id, title="Link Project")
    round_id = _create_round(ledger, env.team_id, project_id, title="Link Round")
    real_file = env.tmp_path / "outside-automation.json"
    real_file.write_text(
        json.dumps(_automation_payload(env, round_id)), encoding="utf-8"
    )
    target = _automation_path(env)
    try:
        target.symlink_to(real_file)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"symlink unavailable on this platform: {error}")
    try:
        assert "automation" not in _read_direct(env)
        response = env.client.get(env.url)
        assert response.status_code == 200, response.text
        assert response.json().get("automation") is None
    finally:
        target.unlink(missing_ok=True)


def test_automation_is_scoped_to_team_round_and_project(env):
    ledger_a = _ledger(env)
    project_a = _create_project(ledger_a, env.team_id, title="Team A Project")
    round_a = _create_round(
        ledger_a, env.team_id, project_a, title="Team A Round"
    )
    next_round_a = _create_round(
        ledger_a, env.team_id, project_a, title="Team A Next Round"
    )
    other_project_a = _create_project(
        ledger_a, env.team_id, title="Team A Other Project"
    )
    other_round_a = _create_round(
        ledger_a, env.team_id, other_project_a, title="Team A Other Round"
    )
    team_b = str(
        team_service.create_team(name=f"Automation Team {uuid.uuid4().hex[:8]}")[
            "teamId"
        ]
    )
    db_b = research_ledger_projection.resolve_research_ledger_database_path(
        team_b
    )
    ledger_b = ResearchLedgerService(db_b, clock=_StepClock())
    project_b = _create_project(ledger_b, team_b, title="Team B Project")
    round_b = _create_round(
        ledger_b, team_b, project_b, title="Team B Round"
    )
    env_b = SimpleNamespace(team_id=team_b, db_path=db_b, config=env.config)
    payload_a = _automation_payload(
        env, round_a, next_round_id=next_round_a
    )
    payload_b = _automation_payload(env_b, round_b)
    _write_automation(env, payload_a)
    _write_automation(env_b, payload_b)

    assert _read_direct(env)["automation"] == payload_a
    response_b = env.client.get(f"/api/teams/{team_b}/research-r3/workflow")
    assert response_b.status_code == 200, response_b.text
    assert response_b.json()["automation"] == payload_b

    _write_automation(env, payload_b)
    cross_team = _read_direct(env)
    assert "automation" not in cross_team
    assert team_b not in json.dumps(cross_team)
    assert _read_direct(env_b)["automation"] == payload_b

    wrong_project_next = _automation_payload(
        env, round_a, next_round_id=other_round_a
    )
    _write_automation(env, wrong_project_next)
    cross_project = _read_direct(env)
    assert "automation" not in cross_project
    assert len(cross_project["projects"]) == 2


def test_automation_rejects_invalid_values_without_echoing_text(env):
    ledger = _ledger(env)
    project_id = _create_project(ledger, env.team_id, title="Validation Project")
    round_id = _create_round(
        ledger, env.team_id, project_id, title="Validation Round"
    )
    next_round_id = _create_round(
        ledger, env.team_id, project_id, title="Validation Next Round"
    )
    base = _automation_payload(env, round_id, next_round_id=next_round_id)
    invalid = [
        ("stage", {**base, "stage": "published"}),
        ("stage-echo", {**base, "stage": "SECRET_AUTOMATION_STAGE"}),
        ("stage-type", {**base, "stage": None}),
        ("updated-naive", {**base, "updatedAt": "2026-02-01T08:30:00"}),
        ("updated-offset", {**base, "updatedAt": "2026-02-01T08:30:00+08:00"}),
        ("updated-date", {**base, "updatedAt": "2026-02-30T08:30:00Z"}),
        ("updated-text", {**base, "updatedAt": "SECRET_AUTOMATION_TIME"}),
        ("updated-type", {**base, "updatedAt": 1770000000}),
        ("knowledge-short", {**base, "knowledgeId": "kitem-0123456789a"}),
        ("knowledge-upper", {**base, "knowledgeId": "kitem-0123456789AB"}),
        ("knowledge-echo", {**base, "knowledgeId": "SECRET_AUTOMATION_KNOWLEDGE"}),
        ("knowledge-type", {**base, "knowledgeId": 123}),
        ("round-empty", {**base, "roundId": ""}),
        ("round-missing", {**base, "roundId": "SECRET_AUTOMATION_ROUND"}),
        ("round-long", {**base, "roundId": "r" * 129}),
        ("round-type", {**base, "roundId": None}),
        ("next-missing", {**base, "nextRoundId": "SECRET_AUTOMATION_NEXT"}),
        ("next-long", {**base, "nextRoundId": "r" * 129}),
        ("next-type", {**base, "nextRoundId": 123}),
        ("completed-negative", {**base, "completedLanes": -1}),
        ("completed-high", {**base, "completedLanes": 129}),
        ("completed-bool", {**base, "completedLanes": True}),
        ("completed-float", {**base, "completedLanes": 2.0}),
        ("completed-string", {**base, "completedLanes": "2"}),
        ("inconsistent-counts", {**base, "completedLanes": 2, "totalLanes": 1}),
        ("total-negative", {**base, "totalLanes": -1}),
        ("total-high", {**base, "totalLanes": 129}),
        ("total-bool", {**base, "totalLanes": False}),
        ("total-type", {**base, "totalLanes": None}),
    ]
    for label, payload in invalid:
        _write_automation(env, payload)
        data = _read_direct(env)
        assert "automation" not in data, label
        assert "SECRET_AUTOMATION" not in json.dumps(data), label
        assert data["projects"][0]["projectId"] == project_id, label

    echo_payload = {**base, "stage": "SECRET_AUTOMATION_STAGE"}
    _write_automation(env, echo_payload)
    response = env.client.get(env.url)
    assert response.status_code == 200, response.text
    assert response.json().get("automation") is None
    assert "SECRET_AUTOMATION_STAGE" not in response.text


def test_research_lifecycle_guard_counts_each_round_once_across_surfaces(env, monkeypatch):
    from core.launcher import service as launcher
    from core.runtime_manager import daemon, work_run_store
    from core.web.services import runtime_service

    monkeypatch.setattr(work_run_store, "WORK_RUNS_DIR", env.tmp_path / "runs")
    ledger = _ledger(env)
    project = _create_project(ledger, env.team_id, title="private project")
    rid = _create_round(ledger, env.team_id, project, title="private round")
    eid = _propose_experiment(ledger, env.team_id, rid, title="private experiment")

    def active():
        return launcher.get_launcher_active_work_status()["lifecycleProof"]["activeWorkRuns"]

    assert "research_round" not in active()["kinds"]
    ledger.approve_experiment(team_id=env.team_id, experiment_id=eid, actor=LEAD,
                              idempotency_key=_key("approve"), expected_revision=1)
    ledger.start_round(team_id=env.team_id, round_id=rid, actor=EXECUTOR,
                       idempotency_key=_key("start"), expected_revision=2)
    ledger.start_experiment(team_id=env.team_id, experiment_id=eid, actor=EXECUTOR,
                            idempotency_key=_key("execute"), expected_revision=2)
    before = env.db_path.read_bytes()
    result = active()
    assert result["kinds"] == ["research_round"]
    assert result["count"] == 1
    assert all(secret not in json.dumps(result) for secret in (rid, eid, env.team_id, "private"))
    for rows in (runtime_service._restart_guard_active_work_runs(),
                 daemon._runtime_manager_active_work_runs(), launcher.launcher_active_work_runs()):
        assert [row["runId"] for row in rows if row["kind"] == "research_round"] == [result["items"][0]["runId"]]
    assert env.db_path.read_bytes() == before
    with sqlite3.connect(env.db_path) as db:
        db.execute("UPDATE research_rounds SET status='reviewing'")
        db.execute("UPDATE experiment_specs SET status='awaiting_review'")
    assert active()["count"] == 1
    with sqlite3.connect(env.db_path) as db:
        db.execute("UPDATE research_rounds SET status='completed'")
        db.execute("UPDATE experiment_specs SET status='accepted'")
    assert active()["count"] == 0


def test_research_lifecycle_guard_missing_vs_unreadable(env):
    from core.launcher.service import get_launcher_active_work_status

    def kinds():
        return get_launcher_active_work_status()["lifecycleProof"]["activeWorkRuns"]["kinds"]

    assert "research_unavailable" not in kinds()
    assert not env.db_path.parent.exists()
    env.db_path.parent.mkdir(parents=True)
    env.db_path.write_bytes(b"not a ledger")
    assert "research_unavailable" in kinds()
    assert env.db_path.read_bytes() == b"not a ledger"


def test_guard_does_not_depend_on_ledger_ui_paging_or_worker_registration(env, monkeypatch):
    from core.runtime_manager.research_work import research_activity

    ledger = _ledger(env)
    project = _create_project(ledger, env.team_id, title="Local guard")
    rid = _create_round(ledger, env.team_id, project, title="Local batch")
    eid = _propose_experiment(ledger, env.team_id, rid, title="Local experiment")
    monkeypatch.setattr(research_ledger_projection, "MAX_PROJECTS", 0)
    batch = env.db_path.with_name("batch.sqlite3")
    with sqlite3.connect(batch) as db:
        db.execute("CREATE TABLE research_batch_jobs(team_id TEXT, experiment_id TEXT, status TEXT)")
        db.execute("INSERT INTO research_batch_jobs VALUES(?,?,'running')", (env.team_id, eid))
    assert [item["kind"] for item in research_activity()] == ["research_round"]
    with sqlite3.connect(batch) as db:
        db.execute("UPDATE research_batch_jobs SET status='succeeded'")
    assert research_activity() == []
    with sqlite3.connect(env.db_path) as db:
        db.execute("UPDATE experiment_specs SET status='running'")
    assert [item["kind"] for item in research_activity()] == ["research_round"]


def test_research_guard_configured_worker_does_not_claim_idle_when_ledger_missing(env):
    from core.runtime_manager.research_work import research_activity

    env.config.enabled = True
    env.config.team_ids = [env.team_id]
    assert [item["kind"] for item in research_activity()] == ["research_unavailable"]
    assert not env.db_path.exists()


def test_workflow_does_not_seed_a_cold_development_workspace(env, monkeypatch):
    from core.infrastructure import developer_sandbox

    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: True)
    monkeypatch.setattr(developer_sandbox, "_read_active_state", lambda _root: {})
    monkeypatch.setattr(
        developer_sandbox, "_ensure_active_state",
        lambda _root: pytest.fail("monitor must not initialize a sandbox"),
    )
    response = env.client.get(f"/api/teams/{env.team_id}/research-r3/workflow")
    assert response.status_code == 404
    assert not env.db_path.exists()


def test_restart_exempts_only_proven_external_executions(env, monkeypatch):
    from core.runtime_manager.research_work import research_activity, workbench_blockers

    ledger = _ledger(env)
    project = _create_project(ledger, env.team_id, title="External")
    rid = _create_round(ledger, env.team_id, project, title="Research")
    eid = _propose_experiment(ledger, env.team_id, rid, title="Execution")
    ledger.approve_experiment(team_id=env.team_id, experiment_id=eid, actor=LEAD,
                              idempotency_key=_key("approve"), expected_revision=1)
    ledger.start_round(team_id=env.team_id, round_id=rid, actor=EXECUTOR,
                       idempotency_key=_key("start"), expected_revision=2)
    ledger.start_experiment(team_id=env.team_id, experiment_id=eid, actor=EXECUTOR,
                            idempotency_key=_key("execute"), expected_revision=2)
    activity = research_activity()
    assert len(activity) == 1
    other = [{"kind": "chat_turn"}, {"kind": "research_unavailable"},
             {"kind": "research_round", "runId": "unrelated"}]
    key = "VIBELUTION_EXTERNAL_RESEARCH_EXECUTORS"
    for settings in ("", "{", json.dumps({env.team_id: "different"})):
        monkeypatch.setenv(key, settings)
        assert workbench_blockers(activity + other) == activity + other
    monkeypatch.setenv(key, json.dumps({env.team_id: "executor-projection"}))
    assert workbench_blockers(activity + other) == other
    assert research_activity() == activity
    with monkeypatch.context() as patch:
        patch.setattr(research_r3_runtime, "get_active_research_r3_runtime", lambda: object())
        assert workbench_blockers(activity) == activity
    with sqlite3.connect(env.db_path) as db:
        db.execute("UPDATE experiment_specs SET status='awaiting_review'")
    assert workbench_blockers(activity) == activity
