"""Focused acceptance for the compact, read-only research handoff endpoint."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from config.models import ResearchR3RuntimeConfig
from core.web.app import create_app
from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
from core.web.routes import research_r3
from core.web.services import (
    research_handoff,
    research_ledger_projection,
    research_r3_runtime,
    research_round_package,
    team_service,
)
from core.web.services.research_ledger_service import (
    Actor,
    ResearchLedgerService,
    Role,
)

LEAD = Actor("lead-handoff", Role.RESEARCH_LEAD)
MENTOR = Actor("mentor-handoff", Role.RESEARCH_MENTOR)
EXECUTOR = Actor("executor-handoff", Role.EXECUTOR)
REVIEWER = Actor("reviewer-handoff", Role.INDEPENDENT_REVIEWER)

HANDOFF_KEYS = {
    "teamId",
    "stage",
    "updatedAt",
    "current",
    "next",
    "knowledgeId",
    "completedLanes",
    "totalLanes",
    "experiments",
    "package",
    "warnings",
    "truncated",
}


class _StepClock:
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
    team = team_service.create_team(name=f"Handoff {uuid.uuid4().hex[:8]}")
    team_id = str(team["teamId"])
    app = FastAPI()
    app.include_router(research_r3.router, prefix="/api")
    client = TestClient(app)
    yield SimpleNamespace(
        tmp_path=tmp_path,
        team_id=team_id,
        config=config,
        client=client,
        db_path=research_ledger_projection.resolve_research_ledger_database_path(
            team_id
        ),
        url=f"/api/teams/{team_id}/research-r3/handoff",
    )
    client.close()


def _ledger(env: Any) -> ResearchLedgerService:
    return ResearchLedgerService(env.db_path, clock=_StepClock())


def _project(ledger: ResearchLedgerService, team_id: str, *, title: str = "Project") -> str:
    result = ledger.create_project(
        team_id=team_id,
        actor=LEAD,
        idempotency_key=_key("project"),
        title=title,
        research_direction="read-only handoff test",
        expected_revision=0,
    )
    return str(result["aggregateId"])


def _round(
    ledger: ResearchLedgerService,
    team_id: str,
    project_id: str,
    *,
    title: str = "Round",
    objective: str = "Handoff objective",
    approve: bool = True,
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
    if approve:
        ledger.approve_round(
            team_id=team_id,
            round_id=round_id,
            actor=LEAD,
            idempotency_key=_key("approve-round"),
            expected_revision=1,
        )
    return round_id


def _propose(
    ledger: ResearchLedgerService,
    team_id: str,
    round_id: str,
    *,
    title: str = "Experiment",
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


def _approve_experiment(
    ledger: ResearchLedgerService, team_id: str, experiment_id: str
) -> None:
    ledger.approve_experiment(
        team_id=team_id,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key=_key("approve-experiment"),
        expected_revision=1,
    )


def _start_round(
    ledger: ResearchLedgerService, team_id: str, round_id: str
) -> None:
    ledger.start_round(
        team_id=team_id,
        round_id=round_id,
        actor=EXECUTOR,
        idempotency_key=_key("start-round"),
        expected_revision=2,
    )


def _start_and_review_experiment(
    ledger: ResearchLedgerService,
    team_id: str,
    experiment_id: str,
    *,
    summary: str,
) -> None:
    ledger.start_experiment(
        team_id=team_id,
        experiment_id=experiment_id,
        actor=EXECUTOR,
        idempotency_key=_key("start-experiment"),
        expected_revision=2,
    )
    ledger.submit_experiment_for_review(
        team_id=team_id,
        experiment_id=experiment_id,
        actor=EXECUTOR,
        idempotency_key=_key("submit-experiment"),
        expected_revision=3,
    )
    ledger.review_experiment(
        team_id=team_id,
        experiment_id=experiment_id,
        actor=REVIEWER,
        idempotency_key=_key("review-experiment"),
        expected_revision=4,
        verdict="passed",
        summary=summary,
    )


def _workflow(env: Any) -> dict[str, Any]:
    return research_ledger_projection.read_research_workflow(
        env.team_id, config=env.config
    )


def _latest_round_timestamp(env: Any) -> str:
    timestamps = [
        round_item["updatedAt"]
        for project in _workflow(env).get("projects", [])
        for round_item in project.get("rounds", [])
    ]
    assert timestamps
    return max(timestamps)


def _automation_payload(
    env: Any,
    round_id: str,
    *,
    next_round_id: str,
    **overrides: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "teamId": env.team_id,
        "roundId": round_id,
        "stage": "review_ready",
        "updatedAt": _latest_round_timestamp(env),
        "knowledgeId": "kitem-0123456789ab",
        "nextRoundId": next_round_id,
        "completedLanes": 2,
        "totalLanes": 3,
    }
    payload.update(overrides)
    return payload


def _write_automation(env: Any, payload: dict[str, Any]) -> Path:
    target = env.db_path.parent / "automation.json"
    staging = target.with_name(".automation.json.staging")
    staging.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(staging, target)
    return target


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _entry(
    kind: str,
    name: str,
    *,
    storage: str = "local",
    size: int = 1,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "name": name,
        "sha256": _sha(f"{kind}:{name}:{storage}"),
        "bytes": size,
        "storage": storage,
    }


def _write_package(env: Any, round_id: str, payload: Any) -> Path:
    target = (
        env.db_path.parent
        / research_round_package.PACKAGE_DIRECTORY
        / f"{round_id}.json"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, bytes):
        target.write_bytes(payload)
    elif isinstance(payload, str):
        target.write_text(payload, encoding="utf-8")
    else:
        target.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
    return target


def _package_payload(
    env: Any,
    round_id: str,
    experiments: list[dict[str, Any]],
    *,
    team_id: str | None = None,
) -> dict[str, Any]:
    return {
        "teamId": env.team_id if team_id is None else team_id,
        "roundId": round_id,
        "experiments": experiments,
    }


def _snapshot_tree(root: Path) -> dict[str, tuple[Any, ...]]:
    snapshot: dict[str, tuple[Any, ...]] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_dir():
            snapshot[relative] = ("dir",)
        elif path.is_file():
            # Read-only SQLite WAL snapshots may refresh shared memory or create
            # an empty WAL sidecar; the database and every non-empty file stay
            # unchanged (SQL tracing separately rejects mutating statements).
            if path.name.endswith("ledger.sqlite3-shm"):
                continue
            if path.name.endswith("ledger.sqlite3-wal") and path.stat().st_size == 0:
                continue
            info = path.stat()
            snapshot[relative] = (
                "file",
                info.st_size,
                info.st_mtime_ns,
                hashlib.sha256(path.read_bytes()).hexdigest(),
            )
    return snapshot


def _read(env: Any) -> dict[str, Any]:
    response = env.client.get(env.url)
    assert response.status_code == 200, response.text
    return response.json()


def test_unbound_returns_fixed_empty_shape_without_writes_or_latest_fallback(env):
    ledger = _ledger(env)
    project_id = _project(ledger, env.team_id)
    round_id = _round(ledger, env.team_id, project_id, title="Unbound Round")
    experiment_id = _propose(
        ledger, env.team_id, round_id, title="Unbound Experiment"
    )
    before = _snapshot_tree(env.tmp_path)

    response = env.client.get(env.url)

    assert response.status_code == 200, response.text
    data = response.json()
    assert set(data) == HANDOFF_KEYS
    assert data == {
        "teamId": env.team_id,
        "stage": "unbound",
        "updatedAt": "",
        "current": None,
        "next": None,
        "knowledgeId": "",
        "completedLanes": 0,
        "totalLanes": 0,
        "experiments": [],
        "package": {
            "available": False,
            "entries": 0,
            "logs": 0,
            "checkpoints": 0,
            "references": 0,
        },
        "warnings": ["AUTOMATION_UNBOUND"],
        "truncated": False,
    }
    assert round_id not in response.text
    assert experiment_id not in response.text
    assert _snapshot_tree(env.tmp_path) == before
    assert not (env.db_path.parent / "automation.json").exists()
    assert not (
        env.db_path.parent / research_round_package.PACKAGE_DIRECTORY
    ).exists()


def test_explicit_binding_projects_compact_metadata_and_verified_package_counts(
    env, monkeypatch: pytest.MonkeyPatch
):
    ledger = _ledger(env)
    project_id = _project(ledger, env.team_id)
    current_id = _round(
        ledger,
        env.team_id,
        project_id,
        title="Current Round",
        objective="Private current objective",
    )
    approved_id = _propose(
        ledger,
        env.team_id,
        current_id,
        title="Approved Experiment",
        spec={
            "hypothesis": "private hypothesis",
            "apiKey": "TOP_SECRET_SPEC_VALUE",
            "localFile": "C:/private/credentials.json",
        },
    )
    _approve_experiment(ledger, env.team_id, approved_id)
    _start_round(ledger, env.team_id, current_id)
    reviewed_id = _propose(
        ledger, env.team_id, current_id, title="Reviewed Experiment"
    )
    _approve_experiment(ledger, env.team_id, reviewed_id)
    summary = "Core criterion: holdout accuracy >= 0.90. Awaiting human decision."
    _start_and_review_experiment(
        ledger, env.team_id, reviewed_id, summary=summary
    )
    next_id = _round(
        ledger,
        env.team_id,
        project_id,
        title="Next Round",
        objective="Next objective stays explicitly bound",
        approve=False,
    )
    package = _package_payload(
        env,
        current_id,
        [
            {
                "experimentId": reviewed_id,
                "mode": "training",
                "entries": [
                    _entry("config", "config.json", size=12),
                    _entry("log", "train.log", size=256),
                    _entry(
                        "checkpoint",
                        "model.pt",
                        storage="reference",
                        size=None,
                    ),
                ],
            },
            {
                "experimentId": reviewed_id,
                "mode": "evaluation",
                "entries": [
                    _entry("metrics", "eval.json", size=64),
                    _entry("log", "eval.log", size=128),
                ],
            },
        ],
    )
    _write_package(env, current_id, package)
    automation = _automation_payload(
        env,
        current_id,
        next_round_id=next_id,
        stage="review_ready",
        completedLanes=2,
        totalLanes=3,
    )
    _write_automation(env, automation)
    statements: list[str] = []
    original_snapshot = research_ledger_projection._open_readonly_snapshot

    def traced_snapshot(path: Path):
        connection = original_snapshot(path)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(
        research_ledger_projection,
        "_open_readonly_snapshot",
        traced_snapshot,
    )
    before = _snapshot_tree(env.tmp_path)

    response = env.client.get(env.url)

    assert response.status_code == 200, response.text
    data = response.json()
    assert set(data) == HANDOFF_KEYS
    assert data["teamId"] == env.team_id
    assert data["stage"] == "review_ready"
    assert data["updatedAt"] == automation["updatedAt"]
    assert data["knowledgeId"] == "kitem-0123456789ab"
    assert data["completedLanes"] == 2
    assert data["totalLanes"] == 3
    assert data["current"] == {
        "roundId": current_id,
        "title": "Current Round",
        "status": "running",
    }
    assert data["next"] == {
        "roundId": next_id,
        "title": "Next Round",
        "status": "draft",
        "objective": "Next objective stays explicitly bound",
    }
    assert set(data["next"]) == {"roundId", "title", "status", "objective"}
    experiments = {
        item["experimentId"]: item for item in data["experiments"]
    }
    assert set(experiments) == {approved_id, reviewed_id}
    assert experiments[reviewed_id]["status"] == "reviewed"
    assert experiments[reviewed_id]["reviewSummary"] == summary
    assert experiments[approved_id]["status"] == "approved"
    for item in experiments.values():
        assert set(item) == {"experimentId", "title", "status", "reviewSummary"}
    assert data["package"] == {
        "available": True,
        "entries": 5,
        "logs": 2,
        "checkpoints": 1,
        "references": 1,
    }
    assert data["warnings"] == []
    assert data["truncated"] is False
    for forbidden in (
        "TOP_SECRET_SPEC_VALUE",
        "C:/private/credentials.json",
        "private hypothesis",
        "config.json",
        "train.log",
        _sha("config:config.json:local"),
        "iteration-packages",
    ):
        assert forbidden not in response.text
    normalized = [item.strip().upper() for item in statements if item.strip()]
    assert normalized
    forbidden_prefixes = (
        "INSERT ",
        "UPDATE ",
        "DELETE ",
        "REPLACE ",
        "CREATE ",
        "ALTER ",
        "DROP ",
    )
    assert not any(
        statement.startswith(forbidden_prefixes) for statement in normalized
    )
    assert not any("SPEC_JSON" in statement for statement in normalized)
    assert _snapshot_tree(env.tmp_path) == before


def test_missing_or_conflicting_next_binding_is_a_warning_without_fallback(env):
    ledger = _ledger(env)
    project_id = _project(ledger, env.team_id)
    current_id = _round(ledger, env.team_id, project_id, title="Bound Current")
    next_id = _round(
        ledger, env.team_id, project_id, title="Existing Next", approve=False
    )
    other_id = _round(
        ledger, env.team_id, project_id, title="Unbound Newest", approve=False
    )
    _write_package(
        env,
        current_id,
        _package_payload(env, current_id, []),
    )

    _write_automation(
        env,
        _automation_payload(
            env,
            current_id,
            next_round_id="",
            stage="collecting",
        ),
    )
    missing_next = _read(env)
    assert missing_next["current"]["roundId"] == current_id
    assert missing_next["next"] is None
    assert missing_next["warnings"] == ["NEXT_ROUND_UNBOUND"]
    assert next_id not in json.dumps(missing_next)
    assert other_id not in json.dumps(missing_next)
    assert missing_next["package"]["available"] is True

    _write_automation(
        env,
        _automation_payload(
            env,
            current_id,
            next_round_id=current_id,
            stage="collecting",
        ),
    )
    conflicting_next = _read(env)
    assert conflicting_next["current"]["roundId"] == current_id
    assert conflicting_next["next"] is None
    assert conflicting_next["warnings"] == ["NEXT_ROUND_CONFLICT"]
    assert next_id not in json.dumps(conflicting_next)
    assert other_id not in json.dumps(conflicting_next)


def test_bound_round_hidden_by_projection_limit_returns_unbound_without_latest(env, monkeypatch):
    ledger = _ledger(env)
    project_id = _project(ledger, env.team_id)
    old_id = _round(ledger, env.team_id, project_id, title="Bound Old")
    new_id = _round(
        ledger, env.team_id, project_id, title="Unbound Newer", approve=False
    )
    _write_automation(
        env,
        _automation_payload(
            env,
            old_id,
            next_round_id=new_id,
            stage="collecting",
        ),
    )
    monkeypatch.setattr(
        research_ledger_projection, "MAX_ROUNDS_PER_PROJECT", 1
    )
    before = _snapshot_tree(env.tmp_path)

    response = env.client.get(env.url)

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["stage"] == "unbound"
    assert data["current"] is None
    assert data["next"] is None
    assert data["experiments"] == []
    assert data["package"]["available"] is False
    assert data["warnings"] == [
        "AUTOMATION_UNBOUND",
        "CURRENT_ROUND_UNAVAILABLE",
    ]
    assert old_id not in response.text
    assert new_id not in response.text
    assert _snapshot_tree(env.tmp_path) == before


def test_bound_next_hidden_by_projection_limit_is_unavailable_not_replaced(env, monkeypatch):
    ledger = _ledger(env)
    project_id = _project(ledger, env.team_id)
    old_next_id = _round(
        ledger, env.team_id, project_id, title="Hidden Next", approve=False
    )
    current_id = _round(
        ledger, env.team_id, project_id, title="Visible Current"
    )
    _write_package(
        env,
        current_id,
        _package_payload(env, current_id, []),
    )
    _write_automation(
        env,
        _automation_payload(
            env,
            current_id,
            next_round_id=old_next_id,
            stage="collecting",
        ),
    )
    monkeypatch.setattr(
        research_ledger_projection, "MAX_ROUNDS_PER_PROJECT", 1
    )

    response = env.client.get(env.url)

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["current"]["roundId"] == current_id
    assert data["next"] is None
    assert data["warnings"] == ["NEXT_ROUND_UNAVAILABLE"]
    assert old_next_id not in response.text
    assert data["package"]["available"] is True


def test_stale_and_draft_stage_conflicts_are_warned_without_rewriting_status(env):
    ledger = _ledger(env)
    project_id = _project(ledger, env.team_id)
    current_id = _round(
        ledger,
        env.team_id,
        project_id,
        title="Draft Current",
        approve=False,
    )
    next_id = _round(
        ledger, env.team_id, project_id, title="Next", approve=False
    )
    _write_package(
        env,
        current_id,
        _package_payload(env, current_id, []),
    )
    initial = _automation_payload(
        env,
        current_id,
        next_round_id=next_id,
        stage="verified",
    )
    _write_automation(env, initial)

    draft = _read(env)
    assert draft["stage"] == "verified"
    assert draft["current"]["status"] == "draft"
    assert draft["warnings"] == ["STAGE_STATUS_CONFLICT"]
    assert "accepted" not in draft["current"]["status"]
    current_round = next(
        item
        for project in _workflow(env)["projects"]
        for item in project["rounds"]
        if item["roundId"] == current_id
    )
    assert current_round["status"] == "draft"

    ledger.approve_round(
        team_id=env.team_id,
        round_id=current_id,
        actor=LEAD,
        idempotency_key=_key("approve-after-automation"),
        expected_revision=1,
    )
    stale = _automation_payload(
        env,
        current_id,
        next_round_id=next_id,
        stage="collecting",
        updatedAt=initial["updatedAt"],
    )
    _write_automation(env, stale)

    data = _read(env)
    assert data["current"]["status"] == "ready"
    assert data["warnings"] == ["AUTOMATION_STALE"]


def test_second_precision_receipt_does_not_misclassify_same_second_writes(env):
    ledger = _ledger(env)
    project_id = _project(ledger, env.team_id)
    current = _round(ledger, env.team_id, project_id, title="Current", approve=False)
    following = _round(ledger, env.team_id, project_id, title="Next", approve=False)
    receipt = _automation_payload(env, current, next_round_id=following)
    latest = datetime.fromisoformat(receipt["updatedAt"].replace("Z", "+00:00"))
    assert latest.microsecond > 0
    for lag in (0, 1):
        stamp = latest - timedelta(seconds=lag)
        receipt["updatedAt"] = stamp.strftime("%Y-%m-%dT%H:%M:%SZ")
        _write_automation(env, receipt)
        assert ("AUTOMATION_STALE" in _read(env)["warnings"]) == bool(lag)


def test_missing_invalid_or_foreign_package_degrades_without_echoing_details(env, monkeypatch):
    ledger = _ledger(env)
    project_id = _project(ledger, env.team_id)
    round_id = _round(ledger, env.team_id, project_id, title="Package Current")
    next_id = _round(
        ledger, env.team_id, project_id, title="Package Next", approve=False
    )
    _write_automation(
        env,
        _automation_payload(
            env,
            round_id,
            next_round_id=next_id,
            stage="collecting",
        ),
    )
    before = _snapshot_tree(env.tmp_path)

    missing = env.client.get(env.url)
    assert missing.status_code == 200, missing.text
    missing_data = missing.json()
    assert missing_data["package"] == {
        "available": False,
        "entries": 0,
        "logs": 0,
        "checkpoints": 0,
        "references": 0,
    }
    assert missing_data["warnings"] == ["PACKAGE_UNAVAILABLE"]
    assert not (
        env.db_path.parent / research_round_package.PACKAGE_DIRECTORY
    ).exists()
    assert _snapshot_tree(env.tmp_path) == before

    corrupt_path = _write_package(
        env,
        round_id,
        b'{"teamId":"SECRET_FILE_BODY","path":"C:/private/key"',
    )
    corrupt_bytes = corrupt_path.read_bytes()
    corrupt = env.client.get(env.url)
    assert corrupt.status_code == 200, corrupt.text
    assert corrupt.json()["package"]["available"] is False
    assert corrupt.json()["warnings"] == ["PACKAGE_UNAVAILABLE"]
    assert "SECRET_FILE_BODY" not in corrupt.text
    assert "C:/private/key" not in corrupt.text
    assert "iteration-packages" not in corrupt.text
    assert corrupt_path.read_bytes() == corrupt_bytes

    foreign_team = f"foreign-secret-{uuid.uuid4().hex[:8]}"
    _write_package(
        env,
        round_id,
        _package_payload(env, round_id, [], team_id=foreign_team),
    )
    foreign = env.client.get(env.url)
    assert foreign.status_code == 200, foreign.text
    assert foreign.json()["package"]["available"] is False
    assert foreign.json()["warnings"] == ["PACKAGE_UNAVAILABLE"]
    assert foreign_team not in foreign.text

    def fail_package(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("C:/private/token=SECRET_PACKAGE_ERROR")

    monkeypatch.setattr(
        research_round_package,
        "read_research_round_package",
        fail_package,
    )
    failed = env.client.get(env.url)
    assert failed.status_code == 200, failed.text
    assert failed.json()["package"]["available"] is False
    assert failed.json()["warnings"] == ["PACKAGE_UNAVAILABLE"]
    assert "SECRET_PACKAGE_ERROR" not in failed.text
    assert "C:/private/token" not in failed.text


def test_receipt_hash_removes_only_its_attached_label():
    clean = research_handoff._strip_trailing_hashes
    assert clean("尚待复核。 复核 " + "f" * 64) == "尚待复核。"
    assert clean("需要再次复核") == "需要再次复核"


def test_truncation_keeps_core_criteria_strips_hash_and_caps_experiments(env):
    ledger = _ledger(env)
    project_id = _project(ledger, env.team_id)
    long_title = f"Title head {'t' * 250} title-tail"
    current_id = _round(
        ledger, env.team_id, project_id, title=long_title
    )
    first_id = _propose(ledger, env.team_id, current_id, title="First")
    _approve_experiment(ledger, env.team_id, first_id)
    _start_round(ledger, env.team_id, current_id)
    proposed_ids = [first_id]
    for index in range(1, 9):
        proposed_ids.append(
            _propose(
                ledger,
                env.team_id,
                current_id,
                title=f"Experiment {index}",
            )
        )
    reviewed_id = _propose(
        ledger, env.team_id, current_id, title="Reviewed Last"
    )
    proposed_ids.append(reviewed_id)
    _approve_experiment(ledger, env.team_id, reviewed_id)
    trailing_hash = "f" * 64
    summary = (
        "Head criterion: macro F1 >= 0.80.\x01 "
        + ("background details " * 70)
        + "Middle acceptance criterion: p95 latency <= 200ms. "
        + ("more details " * 25)
        + "Tail criterion: false positive rate <= 0.05. "
        + trailing_hash
    )
    _start_and_review_experiment(
        ledger, env.team_id, reviewed_id, summary=summary
    )
    long_objective = (
        "Objective head criterion: fixed seed. "
        + ("scope details " * 100)
        + "Objective tail criterion: holdout >= 0.9."
    )
    next_id = _round(
        ledger,
        env.team_id,
        project_id,
        title="Next Objective",
        objective=long_objective,
        approve=False,
    )
    _write_package(
        env,
        current_id,
        _package_payload(env, current_id, []),
    )
    _write_automation(
        env,
        _automation_payload(
            env,
            current_id,
            next_round_id=next_id,
            stage="reviewing",
        ),
    )
    before = _snapshot_tree(env.tmp_path)

    response = env.client.get(env.url)

    assert response.status_code == 200, response.text
    data = response.json()
    assert len(data["experiments"]) == research_handoff.MAX_EXPERIMENTS == 8
    assert data["truncated"] is True
    assert data["warnings"] == [
        "EXPERIMENTS_TRUNCATED",
        "TEXT_TRUNCATED",
    ]
    assert len(data["current"]["title"]) <= research_handoff.MAX_TITLE_CHARS
    assert data["current"]["title"].startswith("Title head")
    assert len(data["next"]["objective"]) <= research_handoff.MAX_OBJECTIVE_CHARS
    assert "Objective head criterion: fixed seed." in data["next"]["objective"]
    assert "Objective tail criterion: holdout >= 0.9." in data["next"]["objective"]
    reviewed = next(
        item
        for item in data["experiments"]
        if item["experimentId"] == reviewed_id
    )
    assert reviewed["status"] == "reviewed"
    assert len(reviewed["reviewSummary"]) <= (
        research_handoff.MAX_REVIEW_SUMMARY_CHARS
    )
    assert "Head criterion: macro F1 >= 0.80." in reviewed["reviewSummary"]
    assert (
        "Tail criterion: false positive rate <= 0.05."
        in reviewed["reviewSummary"]
    )
    assert (
        "Middle acceptance criterion: p95 latency <= 200ms."
        in reviewed["reviewSummary"]
    )
    assert trailing_hash not in reviewed["reviewSummary"]
    assert " … " in reviewed["reviewSummary"]
    assert reviewed["reviewSummary"].isprintable()
    assert "\x01" not in reviewed["reviewSummary"]
    assert "accepted" not in {item["status"] for item in data["experiments"]}
    assert _snapshot_tree(env.tmp_path) == before


def test_cross_project_or_malformed_automation_never_selects_a_round(env):
    ledger = _ledger(env)
    project_a = _project(ledger, env.team_id, title="Project A")
    project_b = _project(ledger, env.team_id, title="Project B")
    round_a = _round(ledger, env.team_id, project_a, title="Round A")
    round_b = _round(
        ledger, env.team_id, project_b, title="Round B", approve=False
    )
    _write_automation(
        env,
        _automation_payload(
            env,
            round_a,
            next_round_id=round_b,
            stage="collecting",
        ),
    )

    cross_project = _read(env)
    assert cross_project["stage"] == "unbound"
    assert cross_project["current"] is None
    assert cross_project["next"] is None
    assert cross_project["warnings"] == ["AUTOMATION_UNBOUND"]
    assert round_a not in json.dumps(cross_project)
    assert round_b not in json.dumps(cross_project)

    target = env.db_path.parent / "automation.json"
    target.write_text(
        json.dumps(
            {
                **_automation_payload(
                    env,
                    round_a,
                    next_round_id=round_b,
                ),
                "rawSecret": "TOP_SECRET_AUTOMATION_EXTRA",
            }
        ),
        encoding="utf-8",
    )
    malformed = env.client.get(env.url)
    assert malformed.status_code == 200, malformed.text
    assert malformed.json()["stage"] == "unbound"
    assert malformed.json()["warnings"] == ["AUTOMATION_UNBOUND"]
    assert "TOP_SECRET_AUTOMATION_EXTRA" not in malformed.text
    assert round_a not in malformed.text
    assert round_b not in malformed.text


def test_handoff_is_strictly_team_scoped(env):
    ledger_a = _ledger(env)
    project_a = _project(ledger_a, env.team_id, title="Team A Project")
    round_a = _round(ledger_a, env.team_id, project_a, title="Team A Current")
    next_a = _round(
        ledger_a, env.team_id, project_a, title="Team A Next", approve=False
    )
    _write_package(env, round_a, _package_payload(env, round_a, []))
    _write_automation(
        env,
        _automation_payload(
            env,
            round_a,
            next_round_id=next_a,
            stage="collecting",
        ),
    )

    team_b = str(
        team_service.create_team(name=f"Handoff B {uuid.uuid4().hex[:8]}")[
            "teamId"
        ]
    )
    db_b = research_ledger_projection.resolve_research_ledger_database_path(
        team_b
    )
    env_b = SimpleNamespace(
        team_id=team_b,
        config=env.config,
        db_path=db_b,
        tmp_path=env.tmp_path,
    )
    ledger_b = _ledger(env_b)
    project_b = _project(ledger_b, team_b, title="Team B Project")
    round_b = _round(ledger_b, team_b, project_b, title="Team B Current")
    next_b = _round(
        ledger_b, team_b, project_b, title="Team B Next", approve=False
    )
    _write_package(env_b, round_b, _package_payload(env_b, round_b, []))
    _write_automation(
        env_b,
        _automation_payload(
            env_b,
            round_b,
            next_round_id=next_b,
            stage="collecting",
        ),
    )

    response_a = env.client.get(env.url)
    assert response_a.status_code == 200, response_a.text
    data_a = response_a.json()
    assert data_a["teamId"] == env.team_id
    assert data_a["current"]["roundId"] == round_a
    assert data_a["next"]["roundId"] == next_a
    assert team_b not in response_a.text
    assert round_b not in response_a.text
    assert next_b not in response_a.text

    response_b = env.client.get(
        f"/api/teams/{team_b}/research-r3/handoff"
    )
    assert response_b.status_code == 200, response_b.text
    data_b = response_b.json()
    assert data_b["teamId"] == team_b
    assert data_b["current"]["roundId"] == round_b
    assert data_b["next"]["roundId"] == next_b
    assert env.team_id not in response_b.text
    assert round_a not in response_b.text


def test_real_route_uses_workflow_auth_is_get_only_and_unknown_team_404(env):
    headers = {CONTROL_TOKEN_HEADER: get_control_token()}
    workflow_url = f"/api/teams/{env.team_id}/research-r3/workflow"
    missing_team = f"missing-{uuid.uuid4().hex[:8]}"
    missing_db = research_ledger_projection.resolve_research_ledger_database_path(
        missing_team
    )
    client = TestClient(create_app())
    try:
        assert client.get(env.url).status_code == 403
        assert client.get(workflow_url).status_code == 403
        assert client.get(env.url, headers=headers).status_code == 200
        assert client.get(workflow_url, headers=headers).status_code == 200
        assert client.post(env.url, headers=headers).status_code == 405
        assert (
            client.get(
                f"/api/teams/{missing_team}/research-r3/handoff",
                headers=headers,
            ).status_code
            == 404
        )
        assert not missing_db.exists()
    finally:
        client.close()


def test_warning_code_catalog_is_unique_and_stable():
    assert research_handoff.WARNING_CODES == (
        "AUTOMATION_UNBOUND",
        "CURRENT_ROUND_UNAVAILABLE",
        "NEXT_ROUND_UNBOUND",
        "NEXT_ROUND_UNAVAILABLE",
        "NEXT_ROUND_CONFLICT",
        "AUTOMATION_STALE",
        "STAGE_STATUS_CONFLICT",
        "PACKAGE_UNAVAILABLE",
        "EXPERIMENTS_TRUNCATED",
        "TEXT_TRUNCATED",
    )
    assert len(set(research_handoff.WARNING_CODES)) == len(
        research_handoff.WARNING_CODES
    )


def test_internal_review_keeps_entire_objective_without_expanding_http(env):
    ledger = _ledger(env)
    project = _project(ledger, env.team_id)
    current = _round(ledger, env.team_id, project, title="Current")
    objective = "原始条件" * 150
    child = _round(ledger, env.team_id, project, title="Next", objective=objective, approve=False)
    _write_package(env, current, _package_payload(env, current, []))
    _write_automation(env, _automation_payload(env, current, next_round_id=child, stage="drafted"))
    public = _read(env)
    assert public["truncated"] and len(public["next"]["objective"]) <= 500
    private = research_handoff.read_research_handoff(env.team_id, review_objective=True)
    assert private["next"]["objective"] == objective and not private["truncated"]
    assert _read(env) == public
