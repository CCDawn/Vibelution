"""Isolated acceptance for the read-only R3 round experiment package index."""

from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from config.models import ResearchR3RuntimeConfig
from core.web.routes import research_r3
from core.web.services import (
    research_ledger_projection,
    research_round_package,
    research_r3_runtime,
    team_service,
)
from core.web.services.research_ledger_service import (
    Actor,
    ResearchLedgerService,
    Role,
)

LEAD = Actor("lead-package", Role.RESEARCH_LEAD)
MENTOR = Actor("mentor-package", Role.RESEARCH_MENTOR)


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
        name=f"Round Package {uuid.uuid4().hex[:8]}"
    )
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
    )
    client.close()


def _key(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def _create_round_tree(
    database_path: Path,
    team_id: str,
    *,
    experiment_count: int = 1,
) -> SimpleNamespace:
    ledger = ResearchLedgerService(database_path)
    project = ledger.create_project(
        team_id=team_id,
        actor=LEAD,
        idempotency_key=_key("project"),
        title=f"Package Project {uuid.uuid4().hex[:8]}",
        research_direction="round package test",
        expected_revision=0,
    )
    project_id = str(project["aggregateId"])
    round_record = ledger.create_round(
        team_id=team_id,
        project_id=project_id,
        actor=LEAD,
        idempotency_key=_key("round"),
        title="Package Round",
        objective="Verify package ownership",
        expected_revision=0,
    )
    round_id = str(round_record["aggregateId"])
    ledger.approve_round(
        team_id=team_id,
        round_id=round_id,
        actor=LEAD,
        idempotency_key=_key("approve-round"),
        expected_revision=1,
    )
    experiment_ids: list[str] = []
    for index in range(experiment_count):
        experiment = ledger.propose_experiment(
            team_id=team_id,
            round_id=round_id,
            actor=MENTOR,
            idempotency_key=_key("experiment"),
            title=f"Package Experiment {index}",
            spec={
                "hypothesis": "private hypothesis",
                "apiKey": "PACKAGE_SECRET_NEVER_ECHO",
            },
            expected_revision=0,
        )
        experiment_ids.append(str(experiment["aggregateId"]))
    return SimpleNamespace(
        ledger=ledger,
        project_id=project_id,
        round_id=round_id,
        experiment_ids=experiment_ids,
    )


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _entry(
    kind: str,
    name: str,
    *,
    storage: str = "local",
    size: int | None = 1,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "name": name,
        "sha256": _sha(f"{kind}:{name}:{storage}"),
        "bytes": size,
        "storage": storage,
    }


def _experiment(
    experiment_id: str,
    mode: str,
    entries: list[dict[str, Any]],
) -> dict[str, Any]:
    return {"experimentId": experiment_id, "mode": mode, "entries": entries}


def _payload(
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


def _baseline(
    env: Any,
    round_id: str,
    experiment_id: str,
    *,
    team_id: str | None = None,
) -> dict[str, Any]:
    return _payload(
        env,
        round_id,
        [
            _experiment(
                experiment_id,
                "training",
                [_entry("config", "config.json", size=12)],
            )
        ],
        team_id=team_id,
    )


def _package_path(
    env: Any, round_id: str, *, database_path: Path | None = None
) -> Path:
    ledger_database = env.db_path if database_path is None else database_path
    return (
        ledger_database.parent
        / research_round_package.PACKAGE_DIRECTORY
        / f"{round_id}.json"
    )


def _write_package(
    env: Any,
    round_id: str,
    payload: Any,
    *,
    database_path: Path | None = None,
) -> Path:
    target = _package_path(env, round_id, database_path=database_path)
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


def _package_url(env: Any, round_id: str, team_id: str | None = None) -> str:
    selected_team = env.team_id if team_id is None else team_id
    return (
        f"/api/teams/{selected_team}/research-r3/rounds/"
        f"{round_id}/package"
    )


def test_round_package_projects_metadata_only_and_keeps_reference_entries(env):
    tree = _create_round_tree(env.db_path, env.team_id, experiment_count=2)
    training_id, evaluation_id = tree.experiment_ids
    training_entries = [
        _entry("config", "run.json", size=128),
        _entry("receipt", "run.json", size=96),
        _entry("code", "train.py", size=512),
        _entry("data", "dataset.jsonl", storage="reference", size=None),
        _entry("log", "train.log", size=2048),
        _entry("metrics", "metrics.json", size=640),
        _entry("checkpoint", "base_weights.pt", storage="reference", size=None),
        _entry("checkpoint", "final_weights.pt", size=4096),
        _entry("receipt", "run_receipt.json", size=100),
    ]
    evaluation_entries = [
        _entry("config", "eval.json", size=80),
        _entry("metrics", "metrics.json", size=320),
        _entry("log", "eval.log", size=1024),
        _entry("receipt", "eval_receipt.json", size=90),
    ]
    payload = _payload(
        env,
        tree.round_id,
        [
            _experiment(training_id, "training", training_entries),
            _experiment(evaluation_id, "evaluation", evaluation_entries),
        ],
    )
    _write_package(env, tree.round_id, payload)

    response = env.client.get(_package_url(env, tree.round_id))

    assert response.status_code == 200, response.text
    data = response.json()
    assert data == payload
    assert set(data) == {"teamId", "roundId", "experiments"}
    assert [item["mode"] for item in data["experiments"]] == [
        "training",
        "evaluation",
    ]
    training_by_ref = {
        (item["kind"], item["name"]): item
        for item in data["experiments"][0]["entries"]
    }
    assert training_by_ref[("checkpoint", "base_weights.pt")]["storage"] == (
        "reference"
    )
    assert training_by_ref[("checkpoint", "final_weights.pt")]["storage"] == (
        "local"
    )
    assert all(
        set(entry) == {"kind", "name", "sha256", "bytes", "storage"}
        for experiment in data["experiments"]
        for entry in experiment["entries"]
    )
    assert "PACKAGE_SECRET_NEVER_ECHO" not in response.text
    assert str(env.tmp_path) not in response.text
    assert not (env.db_path.parent / "batch.sqlite3").exists()


def test_bad_package_data_fails_closed_with_safe_404(env):
    tree = _create_round_tree(env.db_path, env.team_id)
    experiment_id = tree.experiment_ids[0]
    baseline = _baseline(env, tree.round_id, experiment_id)
    _write_package(env, tree.round_id, baseline)
    assert env.client.get(_package_url(env, tree.round_id)).status_code == 200

    payload_cases: list[tuple[str, dict[str, Any]]] = []

    def add(label: str, mutate: Any) -> None:
        payload = copy.deepcopy(baseline)
        mutate(payload)
        payload_cases.append((label, payload))

    add("top-extra", lambda item: item.update(path="/private/top.json"))
    add(
        "experiment-extra",
        lambda item: item["experiments"][0].update(log="PRIVATE_LOG_BODY"),
    )
    add(
        "entry-extra",
        lambda item: item["experiments"][0]["entries"][0].update(
            relativePath="C:/private/weights.pt"
        ),
    )
    add("wrong-team", lambda item: item.update(teamId="another-team"))
    add("wrong-round", lambda item: item.update(roundId="another-round"))
    add(
        "bad-mode",
        lambda item: item["experiments"][0].update(mode="inference"),
    )
    add(
        "bad-kind",
        lambda item: item["experiments"][0]["entries"][0].update(
            kind="weights"
        ),
    )
    add(
        "uppercase-sha",
        lambda item: item["experiments"][0]["entries"][0].update(
            sha256="A" * 64
        ),
    )
    add(
        "short-sha",
        lambda item: item["experiments"][0]["entries"][0].update(
            sha256="a" * 63
        ),
    )
    add(
        "negative-bytes",
        lambda item: item["experiments"][0]["entries"][0].update(bytes=-1),
    )
    add(
        "bool-bytes",
        lambda item: item["experiments"][0]["entries"][0].update(bytes=True),
    )
    add(
        "float-bytes",
        lambda item: item["experiments"][0]["entries"][0].update(bytes=1.0),
    )
    add(
        "missing-entry-key",
        lambda item: item["experiments"][0]["entries"][0].pop("bytes"),
    )
    for label, unsafe_name in (
        ("traversal-name", "../escape.json"),
        ("absolute-name", "C:\\escape.json"),
        ("space-name", "train log.txt"),
        ("unicode-name", "训练.log"),
        ("double-dot-name", "a..json"),
        ("trailing-dot-name", "a."),
        ("hidden-name", ".hidden"),
        ("long-name", "a" * 129),
    ):
        add(
            label,
            lambda item, value=unsafe_name: item["experiments"][0]["entries"][
                0
            ].update(name=value),
        )
    add(
        "bad-storage",
        lambda item: item["experiments"][0]["entries"][0].update(
            storage="external"
        ),
    )
    add(
        "duplicate-kind-name",
        lambda item: item["experiments"][0]["entries"].append(
            copy.deepcopy(item["experiments"][0]["entries"][0])
        ),
    )
    add(
        "duplicate-experiment",
        lambda item: item["experiments"].append(
            copy.deepcopy(item["experiments"][0])
        ),
    )
    add(
        "experiments-not-list",
        lambda item: item.update(experiments={}),
    )
    add(
        "entries-not-list",
        lambda item: item["experiments"][0].update(entries={}),
    )

    raw_cases: list[tuple[str, bytes]] = [
        ("empty-file", b""),
        ("malformed-json", b"{"),
        ("top-level-array", b"[]"),
        ("invalid-utf8", b"\xff\xfe"),
    ]
    compact = json.dumps(baseline, separators=(",", ":"))
    raw_cases.append(
        (
            "duplicate-json-key",
            (
                compact[:-1] + f',"teamId":"{env.team_id}"' + "}"
            ).encode("utf-8"),
        )
    )
    raw_cases.append(
        (
            "nan-bytes",
            compact.replace('"bytes":12', '"bytes":NaN', 1).encode("utf-8"),
        )
    )
    raw_cases.append(
        (
            "over-128-kib",
            compact.encode("utf-8")
            + b" "
            * (
                research_round_package.MAX_PACKAGE_BYTES
                + 1
                - len(compact.encode("utf-8"))
            ),
        )
    )

    for label, payload in payload_cases:
        _write_package(env, tree.round_id, payload)
        response = env.client.get(_package_url(env, tree.round_id))
        assert response.status_code == 404, label
        assert response.json() == {
            "detail": research_round_package.SAFE_NOT_FOUND_DETAIL
        }, label
        assert "/private/" not in response.text, label
        assert "PRIVATE_LOG_BODY" not in response.text, label

    for label, raw in raw_cases:
        _write_package(env, tree.round_id, raw)
        response = env.client.get(_package_url(env, tree.round_id))
        assert response.status_code == 404, label
        assert response.json() == {
            "detail": research_round_package.SAFE_NOT_FOUND_DETAIL
        }, label
        assert "/private/" not in response.text, label

    exact_limit = compact.encode("utf-8") + b" " * (
        research_round_package.MAX_PACKAGE_BYTES - len(compact.encode("utf-8"))
    )
    _write_package(env, tree.round_id, exact_limit)
    accepted = env.client.get(_package_url(env, tree.round_id))
    assert accepted.status_code == 200, accepted.text
    assert accepted.json() == baseline


def test_missing_or_bad_ledger_returns_404_without_initializing_storage(env):
    assert not (env.tmp_path / "r3-data").exists()

    missing = env.client.get(_package_url(env, "rnd_missing"))
    assert missing.status_code == 404
    assert missing.json() == {
        "detail": research_round_package.SAFE_NOT_FOUND_DETAIL
    }
    assert not (env.tmp_path / "r3-data").exists()

    tree = _create_round_tree(env.db_path, env.team_id)
    package_directory = env.db_path.parent / research_round_package.PACKAGE_DIRECTORY
    assert not package_directory.exists()
    absent_package = env.client.get(_package_url(env, tree.round_id))
    assert absent_package.status_code == 404
    assert not package_directory.exists()

    payload = _baseline(env, tree.round_id, tree.experiment_ids[0])
    _write_package(env, tree.round_id, payload)
    assert env.client.get(_package_url(env, tree.round_id)).status_code == 200

    env.db_path.write_bytes(b"not a sqlite ledger")
    corrupt = env.client.get(_package_url(env, tree.round_id))
    assert corrupt.status_code == 404
    assert corrupt.json() == {
        "detail": research_round_package.SAFE_NOT_FOUND_DETAIL
    }
    assert str(env.tmp_path) not in corrupt.text
    assert "not a sqlite ledger" not in corrupt.text


def test_package_and_experiments_are_strictly_team_and_round_scoped(env):
    tree_a = _create_round_tree(env.db_path, env.team_id)
    tree_a_other = _create_round_tree(env.db_path, env.team_id)
    team_b = str(
        team_service.create_team(name=f"Other Package Team {uuid.uuid4().hex[:8]}")[
            "teamId"
        ]
    )
    db_b = research_ledger_projection.resolve_research_ledger_database_path(team_b)
    tree_b = _create_round_tree(db_b, team_b)

    valid_b = _baseline(
        env,
        tree_b.round_id,
        tree_b.experiment_ids[0],
        team_id=team_b,
    )
    _write_package(
        env,
        tree_b.round_id,
        valid_b,
        database_path=db_b,
    )
    response_b = env.client.get(
        _package_url(env, tree_b.round_id, team_id=team_b)
    )
    assert response_b.status_code == 200, response_b.text

    cross_team = _payload(
        env,
        tree_a.round_id,
        [
            _experiment(
                tree_b.experiment_ids[0],
                "training",
                [_entry("config", "config.json")],
            )
        ],
    )
    _write_package(env, tree_a.round_id, cross_team)
    assert env.client.get(_package_url(env, tree_a.round_id)).status_code == 404

    other_round = _payload(
        env,
        tree_a.round_id,
        [
            _experiment(
                tree_a_other.experiment_ids[0],
                "training",
                [_entry("config", "config.json")],
            )
        ],
    )
    _write_package(env, tree_a.round_id, other_round)
    assert env.client.get(_package_url(env, tree_a.round_id)).status_code == 404

    foreign_header = _payload(env, tree_b.round_id, valid_b["experiments"])
    _write_package(env, tree_a.round_id, foreign_header)
    assert env.client.get(_package_url(env, tree_a.round_id)).status_code == 404

    injected_id = "exp_cross_team_injected"
    with sqlite3.connect(str(env.db_path)) as raw:
        raw.execute(
            "INSERT INTO experiment_specs ("
            "id, team_id, project_id, round_id, title, spec_json, spec_digest, "
            "status, revision, proposed_by, proposed_role, proposed_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                injected_id,
                team_b,
                tree_a.project_id,
                tree_a.round_id,
                "Cross team injected row",
                '{"secret":"INJECTED_RAW_SPEC"}',
                "0" * 64,
                "proposed",
                1,
                "lead-cross",
                "research_lead",
                "2026-02-01T00:00:00.000Z",
                "2026-02-01T00:00:00.000Z",
            ),
        )
        raw.commit()
    injected = _payload(
        env,
        tree_a.round_id,
        [
            _experiment(
                injected_id,
                "training",
                [_entry("config", "config.json")],
            )
        ],
    )
    _write_package(env, tree_a.round_id, injected)
    rejected = env.client.get(_package_url(env, tree_a.round_id))
    assert rejected.status_code == 404
    assert "INJECTED_RAW_SPEC" not in rejected.text
    assert env.client.get(
        _package_url(env, tree_b.round_id, team_id=team_b)
    ).status_code == 200


def test_round_id_traversal_and_unsafe_components_are_rejected(env):
    tree = _create_round_tree(env.db_path, env.team_id)
    payload = _baseline(env, tree.round_id, tree.experiment_ids[0])
    outside = env.db_path.parent / "outside.json"
    outside.write_text(json.dumps(payload), encoding="utf-8")

    for unsafe_round_id in (
        "../outside",
        "..\\outside",
        "round/../../outside",
        "round.json",
        "round name",
        ".",
        "..",
    ):
        with pytest.raises(research_round_package.ResearchRoundPackageNotFoundError):
            research_round_package.read_research_round_package(
                env.team_id,
                unsafe_round_id,
                config=env.config,
            )
    assert not (env.db_path.parent / research_round_package.PACKAGE_DIRECTORY).exists()
    assert outside.exists()


def test_symlinked_package_directory_or_file_is_rejected(env):
    tree = _create_round_tree(env.db_path, env.team_id)
    payload = _baseline(env, tree.round_id, tree.experiment_ids[0])
    outside_directory = env.tmp_path / "outside-packages"
    outside_directory.mkdir()
    outside_file = outside_directory / f"{tree.round_id}.json"
    outside_file.write_text(json.dumps(payload), encoding="utf-8")
    package_directory = env.db_path.parent / research_round_package.PACKAGE_DIRECTORY

    try:
        package_directory.symlink_to(outside_directory, target_is_directory=True)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"symlink unavailable on this platform: {error}")
    response = env.client.get(_package_url(env, tree.round_id))
    assert response.status_code == 404
    assert str(env.tmp_path) not in response.text
    try:
        package_directory.unlink()
    except OSError:
        package_directory.rmdir()

    package_directory.mkdir()
    package_path = package_directory / f"{tree.round_id}.json"
    try:
        package_path.symlink_to(outside_file)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"file symlink unavailable on this platform: {error}")
    response = env.client.get(_package_url(env, tree.round_id))
    assert response.status_code == 404
    assert str(env.tmp_path) not in response.text

    package_path.unlink()
    _write_package(env, tree.round_id, payload)
    ledger_backup = env.db_path.with_name("ledger.backup.sqlite3")
    env.db_path.rename(ledger_backup)
    try:
        env.db_path.symlink_to(ledger_backup)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"ledger symlink unavailable on this platform: {error}")
    response = env.client.get(_package_url(env, tree.round_id))
    assert response.status_code == 404
    assert str(env.tmp_path) not in response.text


def test_package_lookup_is_read_only_and_never_reads_raw_specs_or_batch_jobs(
    env, monkeypatch: pytest.MonkeyPatch
):
    tree = _create_round_tree(env.db_path, env.team_id, experiment_count=2)
    training_id, evaluation_id = tree.experiment_ids
    payload = _payload(
        env,
        tree.round_id,
        [
            _experiment(
                training_id,
                "training",
                [
                    _entry(
                        "checkpoint",
                        "base_weights.pt",
                        storage="reference",
                        size=None,
                    ),
                    _entry("checkpoint", "final_weights.pt", size=4096),
                ],
            ),
            _experiment(
                evaluation_id,
                "evaluation",
                [_entry("metrics", "metrics.json", size=512)],
            ),
        ],
    )
    _write_package(env, tree.round_id, payload)
    before = env.db_path.read_bytes()
    statements: list[str] = []
    original = research_ledger_projection._open_readonly_snapshot

    def traced(path: Path):
        connection = original(path)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(
        research_ledger_projection, "_open_readonly_snapshot", traced
    )

    response = env.client.get(_package_url(env, tree.round_id))

    assert response.status_code == 200, response.text
    assert response.json() == payload
    assert env.db_path.read_bytes() == before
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
    round_queries = [
        statement
        for statement in normalized
        if "FROM RESEARCH_ROUNDS" in statement
    ]
    assert len(round_queries) == 1
    assert "JOIN RESEARCH_PROJECTS" in round_queries[0]
    ownership_queries = [
        statement
        for statement in normalized
        if "FROM EXPERIMENT_SPECS" in statement
    ]
    assert len(ownership_queries) == 1
    ownership_sql = ownership_queries[0]
    assert "WHERE TEAM_ID=" in ownership_sql
    assert "AND PROJECT_ID=" in ownership_sql
    assert "AND ROUND_ID=" in ownership_sql
    assert env.team_id.upper() in ownership_sql
    assert tree.project_id.upper() in ownership_sql
    assert tree.round_id.upper() in ownership_sql
    assert "PACKAGE_SECRET_NEVER_ECHO" not in response.text
    assert not (env.db_path.parent / "batch.sqlite3").exists()
    assert not (
        env.db_path.parent
        / research_round_package.PACKAGE_DIRECTORY
        / "base_weights.pt"
    ).exists()
