"""Product API and lifecycle acceptance for R3 research execution."""

from __future__ import annotations

import asyncio
import hashlib
import os
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from config.models import ResearchR3RuntimeConfig
from core.web.app import create_app
from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
from core.web.services import research_r3_runtime, team_service
from core.web.services.research_ledger_service import Actor, Role
from core.web.services.research_r3_coordinator import (
    DAWN_LATEST_SNAPSHOT_KIND,
    DAWN_SESSION_KIND,
    make_dawn_cpu_fixture_config,
)

LEAD = {"actorId": "lead-e2e", "role": "research_lead"}
MENTOR = {"actorId": "mentor-e2e", "role": "research_mentor"}
EXECUTOR = {"actorId": "executor-e2e", "role": "executor"}
EVALUATOR = {"actorId": "evaluator-e2e", "role": "research_assistant"}
REVIEWER = {"actorId": "reviewer-e2e", "role": "independent_reviewer"}
MODEL_ID = "dawn-product-fixture"


def _headers() -> dict[str, str]:
    return {CONTROL_TOKEN_HEADER: get_control_token()}


def _dawn_installation() -> tuple[Path, Path]:
    dawn_root = Path(
        os.environ.get("VIBELUTION_DAWN_ROOT") or (Path.home() / "Desktop" / "Dawn")
    )
    dawn_python = Path(
        os.environ.get("VIBELUTION_DAWN_PYTHON")
        or (dawn_root / ".venv-dawn" / "Scripts" / "python.exe")
    )
    if not dawn_python.is_file():
        pytest.skip("local Dawn CPU fixture environment is unavailable")
    return dawn_root, dawn_python


@pytest.fixture
def product_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    dawn_root, dawn_python = _dawn_installation()
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(research_r3_runtime, "PROJECT_ROOT", tmp_path)
    team = team_service.create_team(name=f"R3 Product {uuid.uuid4().hex[:8]}")
    team_id = str(team["teamId"])
    config = ResearchR3RuntimeConfig(
        enabled=True,
        team_ids=[team_id],
        worker_id="lifecycle-worker",
        worker_actor_id="lifecycle-worker-actor",
        lease_ttl_ms=5_000,
        poll_interval_seconds=0.05,
        data_dir=str(tmp_path / "r3-data"),
        artifact_dir=str(tmp_path / "r3-artifacts"),
        dawn_root=str(dawn_root),
        dawn_python=str(dawn_python),
    )
    monkeypatch.setattr(
        research_r3_runtime, "load_research_r3_runtime_config", lambda: config
    )
    context = research_r3_runtime.build_research_r3_team_context(team_id)
    client = TestClient(create_app(), headers=_headers())
    yield SimpleNamespace(
        tmp_path=tmp_path,
        team_id=team_id,
        config=config,
        context=context,
        client=client,
    )
    client.close()


def _approved_experiment(context, team_id: str, suffix: str) -> dict[str, str]:
    lead = Actor(LEAD["actorId"], Role.RESEARCH_LEAD)
    mentor = Actor(MENTOR["actorId"], Role.RESEARCH_MENTOR)
    executor = Actor(EXECUTOR["actorId"], Role.EXECUTOR)
    project = context.ledger.create_project(
        team_id=team_id,
        actor=lead,
        idempotency_key=f"project-{suffix}",
        title=f"R3 product {suffix}",
        research_direction="Dawn CPU fixture",
        expected_revision=0,
    )
    round_record = context.ledger.create_round(
        team_id=team_id,
        project_id=project["aggregateId"],
        actor=lead,
        idempotency_key=f"round-{suffix}",
        title=f"Round {suffix}",
        objective="exercise the product R3 loop",
        expected_revision=0,
    )
    round_id = str(round_record["aggregateId"])
    context.ledger.approve_round(
        team_id=team_id,
        round_id=round_id,
        actor=lead,
        idempotency_key=f"approve-round-{suffix}",
        expected_revision=1,
    )
    experiment = context.ledger.propose_experiment(
        team_id=team_id,
        round_id=round_id,
        actor=mentor,
        idempotency_key=f"experiment-{suffix}",
        title=f"Dawn fixture {suffix}",
        spec={"hypothesis": "fixture state persists across fixed steps"},
        expected_revision=0,
    )
    experiment_id = str(experiment["aggregateId"])
    context.ledger.approve_experiment(
        team_id=team_id,
        experiment_id=experiment_id,
        actor=lead,
        idempotency_key=f"approve-experiment-{suffix}",
        expected_revision=1,
    )
    context.ledger.start_round(
        team_id=team_id,
        round_id=round_id,
        actor=executor,
        idempotency_key=f"start-round-{suffix}",
        expected_revision=2,
    )
    approved = context.ledger.get_experiment(
        team_id=team_id, experiment_id=experiment_id
    )
    return {
        "experimentId": experiment_id,
        "roundId": round_id,
        "revision": int(approved["revision"]),
    }


def _expected_outputs() -> list[dict[str, Any]]:
    return [
        {
            "kind": DAWN_SESSION_KIND,
            "mediaType": "application/vnd.sqlite3",
            "required": True,
        },
        {
            "kind": DAWN_LATEST_SNAPSHOT_KIND,
            "mediaType": "application/octet-stream",
            "required": True,
        },
    ]


def _training_config(operation_id: str, *, total_steps: int) -> dict[str, Any]:
    return {
        "dawnCpuFixture": make_dawn_cpu_fixture_config(
            instance_id=f"fixture-{operation_id}",
            total_steps=total_steps,
            chunk_steps=1,
            timeout_seconds=60.0,
        )
    }


def _job_payload(
    operation_id: str,
    experiment: dict[str, Any],
    *,
    total_steps: int,
) -> dict[str, Any]:
    return {
        "operationId": operation_id,
        "actor": EXECUTOR,
        "experimentId": experiment["experimentId"],
        "roundId": experiment["roundId"],
        "expectedExperimentRevision": experiment["revision"],
        "codeCommit": "abc1234",
        "entrypoint": {"module": "core.web.services.research_dawn_worker"},
        "environmentFingerprint": {"python": "3.12", "cpu": True},
        "trainingConfig": _training_config(operation_id, total_steps=total_steps),
        "dataVersion": "fixture-v1",
        "baseCheckpointHash": "0" * 64,
        "seed": 7,
        "resourceBudget": {"cpuOnly": True},
        "expectedOutputs": _expected_outputs(),
        "failureCriteria": {"maxElapsedSeconds": 60},
    }


def _register_model(client: TestClient, team_id: str, operation_id: str) -> None:
    response = client.post(
        f"/api/teams/{team_id}/research-r3/models",
        json={
            "operationId": operation_id,
            "actor": LEAD,
            "modelId": MODEL_ID,
            "name": "Dawn product fixture",
            "description": "R3 product API acceptance",
        },
    )
    assert response.status_code == 201, response.text


def _register_worker(
    client: TestClient,
    team_id: str,
    worker_id: str,
    *,
    actor_id: str,
    lease_ttl_ms: int = 30_000,
) -> dict[str, Any]:
    response = client.post(
        f"/api/teams/{team_id}/research-r3/workers",
        json={
            "workerId": worker_id,
            "actor": {"actorId": actor_id, "role": "executor"},
            "capabilities": ["cpu", "dawn-cpu-fixture", "research-r3"],
            "leaseTtlMs": lease_ttl_ms,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _create_and_execute(
    env: SimpleNamespace,
    operation_id: str,
    *,
    total_steps: int = 1,
    worker_suffix: str | None = None,
) -> dict[str, Any]:
    client = env.client
    team_id = env.team_id
    experiment = _approved_experiment(env.context, team_id, operation_id)
    job_payload = _job_payload(operation_id, experiment, total_steps=total_steps)
    created = client.post(f"/api/teams/{team_id}/research-r3/jobs", json=job_payload)
    assert created.status_code == 201, created.text
    job = created.json()
    worker_id = f"worker-{worker_suffix or operation_id}"
    _register_worker(
        client, team_id, worker_id, actor_id=f"worker-actor-{worker_suffix or operation_id}"
    )
    claimed = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job['jobId']}/claim",
        json={"workerId": worker_id},
    )
    assert claimed.status_code == 200, claimed.text
    lease = claimed.json()
    heartbeat = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job['jobId']}/heartbeat",
        json={
            "workerId": worker_id,
            "leaseId": lease["leaseId"],
            "fencingEpoch": lease["fencingEpoch"],
        },
    )
    assert heartbeat.status_code == 200, heartbeat.text
    executed = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job['jobId']}/execute",
        json={
            "workerId": worker_id,
            "leaseId": lease["leaseId"],
            "fencingEpoch": lease["fencingEpoch"],
        },
    )
    assert executed.status_code == 200, executed.text
    receipt = executed.json()
    assert receipt["job"]["status"] == "succeeded"
    return {
        "experiment": experiment,
        "job": job,
        "workerId": worker_id,
        "lease": lease,
        "trainingConfig": job_payload["trainingConfig"],
        "receipt": receipt,
    }


def _create_candidate(env: SimpleNamespace, operation_id: str, run: dict[str, Any]) -> dict[str, Any]:
    response = env.client.post(
        f"/api/teams/{env.team_id}/research-r3/candidates",
        json={
            "operationId": operation_id,
            "actor": EXECUTOR,
            "modelId": MODEL_ID,
            "jobId": run["job"]["jobId"],
            "roundId": run["experiment"]["roundId"],
            "expectedJobSpecSha256": run["job"]["specHash"],
            "expectedTrainingConfig": run["trainingConfig"],
            "workerId": run["workerId"],
            "leaseId": run["lease"]["leaseId"],
            "fencingEpoch": run["lease"]["fencingEpoch"],
            "architecture": {"kind": "ctm-fixture"},
            "environment": {"python": "3.12"},
            "tokenizer": {"vocab": 32000},
            "stateShape": {"d": 64},
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _report_descriptor(env: SimpleNamespace, operation_id: str) -> dict[str, Any]:
    relative = f"reports/{operation_id}.json"
    path = env.context.paths.artifact_store / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    data = b'{"score":1.0,"passed":true}'
    path.write_bytes(data)
    return {
        "type": "evaluation",
        "kind": "report",
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "path": relative,
    }


def _govern_candidate(
    env: SimpleNamespace,
    operation_id: str,
    version_id: str,
) -> dict[str, Any]:
    client = env.client
    team_id = env.team_id
    descriptor = _report_descriptor(env, operation_id)
    evaluation_url = f"/api/teams/{team_id}/research-r3/candidates/{version_id}/evaluations"
    base_eval = {
        "operationId": operation_id,
        "configSha256": "1" * 64,
        "datasetSha256": "2" * 64,
        "reportArtifacts": descriptor,
        "summary": "Dawn fixture evaluation",
    }
    tampered = dict(descriptor)
    tampered["sha256"] = "f" * 64
    rejected_hash = client.post(
        evaluation_url, json={**base_eval, "actor": EVALUATOR, "reportArtifacts": tampered}
    )
    assert rejected_hash.status_code == 422, rejected_hash.text
    rejected_self_eval = client.post(
        evaluation_url, json={**base_eval, "actor": EXECUTOR}
    )
    assert rejected_self_eval.status_code == 403, rejected_self_eval.text
    report_response = client.post(
        evaluation_url, json={**base_eval, "actor": EVALUATOR}
    )
    assert report_response.status_code == 201, report_response.text
    report = report_response.json()

    review_url = f"/api/teams/{team_id}/research-r3/candidates/{version_id}/reviews"
    base_review = {
        "operationId": operation_id,
        "evaluationReportId": report["reportId"],
        "verdict": "passed",
        "evidenceArtifacts": descriptor,
        "summary": "independent fixture review",
    }
    rejected_self_review = client.post(
        review_url,
        json={
            **base_review,
            "actor": {"actorId": EVALUATOR["actorId"], "role": "independent_reviewer"},
        },
    )
    assert rejected_self_review.status_code == 403, rejected_self_review.text
    review_response = client.post(
        review_url, json={**base_review, "actor": REVIEWER}
    )
    assert review_response.status_code == 201, review_response.text
    review = review_response.json()

    decision_url = f"/api/teams/{team_id}/research-r3/candidates/{version_id}/decision"
    decision_payload = {
        "operationId": operation_id,
        "reviewId": review["reviewId"],
        "decision": "approved",
        "reason": "meets the fixture promotion gate",
    }
    rejected_decision = client.post(
        decision_url, json={**decision_payload, "actor": EXECUTOR}
    )
    assert rejected_decision.status_code == 403, rejected_decision.text
    decision_response = client.post(
        decision_url, json={**decision_payload, "actor": LEAD}
    )
    assert decision_response.status_code == 201, decision_response.text
    return {
        "descriptor": descriptor,
        "report": report,
        "review": review,
        "decision": decision_response.json(),
    }


def test_research_r3_routes_real_dawn_full_governance_and_persistence(product_env):
    env = product_env
    client = env.client
    team_id = env.team_id

    anonymous = TestClient(create_app())
    try:
        assert anonymous.get("/api/research/r3/runtime").status_code == 403
    finally:
        anonymous.close()
    missing_team = client.get("/api/teams/missing-team/research-r3/models/missing")
    assert missing_team.status_code == 404, missing_team.text

    _register_model(client, team_id, "model-register")

    main_run = _create_and_execute(env, "main-operation", total_steps=2)
    job_id = main_run["job"]["jobId"]
    job_payload = _job_payload(
        "main-operation", main_run["experiment"], total_steps=2
    )
    replay_job = client.post(
        f"/api/teams/{team_id}/research-r3/jobs", json=job_payload
    )
    assert replay_job.status_code == 201, replay_job.text
    assert replay_job.json()["jobId"] == job_id
    conflicting_job = client.post(
        f"/api/teams/{team_id}/research-r3/jobs",
        json={**job_payload, "codeCommit": "different-commit"},
    )
    assert conflicting_job.status_code == 422, conflicting_job.text
    listed = client.get(f"/api/teams/{team_id}/research-r3/jobs")
    assert listed.status_code == 200
    assert [item["jobId"] for item in listed.json()].count(job_id) == 1

    history = client.get(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/history"
    )
    assert history.status_code == 200, history.text
    events = [item["event"] for item in history.json()]
    assert "lease_claimed" in events and "job_succeeded" in events

    manifest_response = client.get(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/artifact-manifest"
    )
    assert manifest_response.status_code == 200, manifest_response.text
    manifest = manifest_response.json()
    assert manifest["manifestHash"]
    kinds = {item["kind"] for item in manifest["artifacts"]}
    assert {DAWN_SESSION_KIND, DAWN_LATEST_SNAPSHOT_KIND} <= kinds
    artifact = next(
        item for item in manifest["artifacts"] if item["kind"] == DAWN_SESSION_KIND
    )
    verified = client.get(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/artifacts/{artifact['artifactId']}"
    )
    assert verified.status_code == 200, verified.text
    content = client.get(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/artifacts/{artifact['artifactId']}/content"
    )
    assert content.status_code == 200, content.text
    assert hashlib.sha256(content.content).hexdigest() == artifact["sha256"]
    assert content.headers["x-content-sha256"] == artifact["sha256"]

    reconciled = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/reconcile",
        json={"operationId": "main-operation", "jobId": job_id},
    )
    assert reconciled.status_code == 200, reconciled.text
    sync = reconciled.json()["ledgerSync"]
    assert sync["start"]["status"] == "synced"
    assert sync["submit"]["status"] == "synced"

    candidate = _create_candidate(env, "main-operation", main_run)
    version_a = candidate["versionId"]
    governed_a = _govern_candidate(env, "main-operation", version_a)

    race_run = _create_and_execute(env, "race-operation", total_steps=1)
    candidate_b = _create_candidate(env, "race-operation", race_run)
    version_b = candidate_b["versionId"]
    governed_b = _govern_candidate(env, "race-operation", version_b)

    race_results: list[tuple[int, dict[str, Any]]] = []
    barrier = threading.Barrier(2)
    app = client.app

    operation_by_version = {
        version_a: "main-operation",
        version_b: "race-operation",
    }

    def promote_in_thread(version_id: str) -> None:
        local = TestClient(app, headers=_headers())
        try:
            barrier.wait(timeout=5)
            response = local.post(
                f"/api/teams/{team_id}/research-r3/models/{MODEL_ID}/versions/{version_id}/promote",
                json={
                    "operationId": operation_by_version[version_id],
                    "actor": LEAD,
                    "expectedActiveVersionId": None,
                },
            )
            race_results.append((response.status_code, response.json()))
        finally:
            local.close()

    threads = [
        threading.Thread(target=promote_in_thread, args=(version,))
        for version in (version_a, version_b)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert sorted(status for status, _ in race_results) == [200, 409]
    winner = version_a if any(
        status == 200 and body["activeVersionId"] == version_a
        for status, body in race_results
    ) else version_b
    loser = version_b if winner == version_a else version_a

    model = client.get(f"/api/teams/{team_id}/research-r3/models/{MODEL_ID}")
    assert model.status_code == 200
    assert model.json()["activeVersionId"] == winner
    active = client.get(
        f"/api/teams/{team_id}/research-r3/models/{MODEL_ID}/active-version"
    )
    assert active.status_code == 200
    assert active.json()["activeVersion"]["versionId"] == winner

    rejected_rollback = client.post(
        f"/api/teams/{team_id}/research-r3/models/{MODEL_ID}/rollback",
        json={
            "operationId": "rollback-role-check",
            "actor": EXECUTOR,
            "targetVersionId": loser,
            "expectedActiveVersionId": winner,
            "reason": "must be rejected",
        },
    )
    assert rejected_rollback.status_code == 403, rejected_rollback.text
    rollback = client.post(
        f"/api/teams/{team_id}/research-r3/models/{MODEL_ID}/rollback",
        json={
            "operationId": "rollback-main",
            "actor": LEAD,
            "targetVersionId": loser,
            "expectedActiveVersionId": winner,
            "reason": "restore previously qualified version",
        },
    )
    assert rollback.status_code == 200, rollback.text
    assert rollback.json()["activeVersionId"] == loser

    lineage = client.get(
        f"/api/teams/{team_id}/research-r3/candidates/{loser}/lineage"
    )
    state_history = client.get(
        f"/api/teams/{team_id}/research-r3/candidates/{loser}/history"
    )
    assert lineage.status_code == 200 and lineage.json()["lineage"][-1]["versionId"] == loser
    assert state_history.status_code == 200
    assert state_history.json()["history"][-1]["status"] == "active"
    assert "qualified" in {item["status"] for item in state_history.json()["history"]}

    audit = client.get(
        f"/api/teams/{team_id}/research-r3/events",
        params={"aggregateType": "model", "aggregateId": MODEL_ID},
    )
    assert audit.status_code == 200, audit.text
    audit_types = {item["eventType"] for item in audit.json()["events"]}
    assert "model.version_promoted" in audit_types
    assert "model.version_rolled_back" in audit_types

    loser_operation = "main-operation" if loser == version_a else "race-operation"
    described = client.get(
        f"/api/teams/{team_id}/research-r3/operations/{loser_operation}"
    )
    assert described.status_code == 200, described.text
    description = described.json()
    assert description["candidate"]["status"] == "active"
    expected_report_id = (
        governed_a["report"]["reportId"]
        if loser == version_a
        else governed_b["report"]["reportId"]
    )
    assert description["evaluationReport"]["reportId"] == expected_report_id
    assert description["independentReview"] is not None
    assert description["promotionDecision"] is not None

    cancelled_experiment = _approved_experiment(env.context, team_id, "cancel-operation")
    cancel_created = client.post(
        f"/api/teams/{team_id}/research-r3/jobs",
        json=_job_payload("cancel-operation", cancelled_experiment, total_steps=1),
    )
    assert cancel_created.status_code == 201, cancel_created.text
    cancel_job_id = cancel_created.json()["jobId"]
    cancelled = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{cancel_job_id}/cancel",
        json={"actor": LEAD, "reason": "operator cancelled queued job"},
    )
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    _register_worker(client, team_id, "cancel-worker", actor_id="cancel-worker-actor")
    cancelled_claim = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{cancel_job_id}/claim",
        json={"workerId": "cancel-worker"},
    )
    assert cancelled_claim.status_code == 409, cancelled_claim.text

    fail_experiment = _approved_experiment(env.context, team_id, "fail-job")
    fail_created = client.post(
        f"/api/teams/{team_id}/research-r3/jobs",
        json=_job_payload("fail-job", fail_experiment, total_steps=1),
    )
    fail_job_id = fail_created.json()["jobId"]
    _register_worker(client, team_id, "fail-worker", actor_id="fail-worker-actor")
    fail_claim = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{fail_job_id}/claim",
        json={"workerId": "fail-worker"},
    )
    assert fail_claim.status_code == 200, fail_claim.text
    fail_lease = fail_claim.json()
    failed = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{fail_job_id}/fail",
        json={
            "workerId": "fail-worker",
            "leaseId": fail_lease["leaseId"],
            "fencingEpoch": fail_lease["fencingEpoch"],
            "failureCode": "fixture_failed",
            "failureReason": "controlled worker failure",
        },
    )
    assert failed.status_code == 200, failed.text
    assert failed.json()["status"] == "failed"
    assert failed.json()["failureCode"] == "fixture_failed"

    fresh_app = create_app()
    fresh_client = TestClient(fresh_app, headers=_headers())
    try:
        persisted = fresh_client.get(
            f"/api/teams/{team_id}/research-r3/models/{MODEL_ID}/active-version"
        )
        assert persisted.status_code == 200
        assert persisted.json()["activeVersion"]["versionId"] == loser
        runtime_status = fresh_client.get("/api/research/r3/runtime")
        assert runtime_status.status_code == 200
        assert runtime_status.json()["enabled"] is True
        assert runtime_status.json()["started"] is False
    finally:
        fresh_client.close()


def test_research_r3_routes_lease_recovery_fences_old_epoch(product_env):
    env = product_env
    client = env.client
    team_id = env.team_id
    _register_model(client, team_id, "model-lease")
    experiment = _approved_experiment(env.context, team_id, "lease-operation")
    created = client.post(
        f"/api/teams/{team_id}/research-r3/jobs",
        json=_job_payload("lease-operation", experiment, total_steps=1),
    )
    assert created.status_code == 201, created.text
    job_id = created.json()["jobId"]

    _register_worker(
        client, team_id, "old-worker", actor_id="old-worker-actor", lease_ttl_ms=1_000
    )
    old_claim = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/claim",
        json={"workerId": "old-worker"},
    )
    assert old_claim.status_code == 200, old_claim.text
    old_lease = old_claim.json()
    time.sleep(1.15)

    _register_worker(
        client, team_id, "new-worker", actor_id="new-worker-actor", lease_ttl_ms=5_000
    )
    new_claim = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/claim",
        json={"workerId": "new-worker"},
    )
    assert new_claim.status_code == 200, new_claim.text
    new_lease = new_claim.json()
    assert int(new_lease["fencingEpoch"]) == int(old_lease["fencingEpoch"]) + 1
    assert int(new_lease["attemptCount"]) == 2

    old_heartbeat = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/heartbeat",
        json={
            "workerId": "old-worker",
            "leaseId": old_lease["leaseId"],
            "fencingEpoch": old_lease["fencingEpoch"],
        },
    )
    old_complete = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/complete",
        json={
            "workerId": "old-worker",
            "leaseId": old_lease["leaseId"],
            "fencingEpoch": old_lease["fencingEpoch"],
        },
    )
    old_execute = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/execute",
        json={
            "workerId": "old-worker",
            "leaseId": old_lease["leaseId"],
            "fencingEpoch": old_lease["fencingEpoch"],
        },
    )
    assert old_heartbeat.status_code == 409, old_heartbeat.text
    assert old_complete.status_code == 409, old_complete.text
    assert old_execute.status_code == 409, old_execute.text

    executed = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/execute",
        json={
            "workerId": "new-worker",
            "leaseId": new_lease["leaseId"],
            "fencingEpoch": new_lease["fencingEpoch"],
        },
    )
    assert executed.status_code == 200, executed.text
    receipt = executed.json()
    assert receipt["job"]["status"] == "succeeded"
    assert len(receipt["trainingEvidence"]["attempts"]) == 1
    manifest = client.get(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/artifact-manifest"
    ).json()
    evidence = [
        item
        for item in manifest["artifacts"]
        if item["kind"].startswith("r3c/training-evidence/")
    ]
    assert len(evidence) == 1
    assert evidence[0]["workerId"] == "new-worker"
    job = client.get(f"/api/teams/{team_id}/research-r3/jobs/{job_id}").json()
    assert job["status"] == "succeeded"
    assert int(job["attemptCount"]) == 2
    history_events = [
        item["event"]
        for item in client.get(
            f"/api/teams/{team_id}/research-r3/jobs/{job_id}/history"
        ).json()
    ]
    assert "lease_expired" in history_events
    assert "lease_reclaimed" in history_events


def test_web_lifespan_runs_and_stops_research_r3_runtime(product_env, monkeypatch):
    from core.web import lifecycle
    from core.web.startup_jobs import StartupJobGroup

    env = product_env
    client = env.client
    team_id = env.team_id
    _register_model(client, team_id, "model-lifecycle")
    experiment = _approved_experiment(env.context, team_id, "lifecycle-operation")
    created = client.post(
        f"/api/teams/{team_id}/research-r3/jobs",
        json=_job_payload("lifecycle-operation", experiment, total_steps=1),
    )
    assert created.status_code == 201, created.text
    job_id = created.json()["jobId"]

    runtime_results: list[dict[str, Any]] = []

    class SelectiveStartupJobs(StartupJobGroup):
        def start_thread(self, name, callback, *args, stop_keyword=None, **kwargs):
            if name == "startup-research-r3-runtime":
                def observe(*callback_args, **callback_kwargs):
                    result = callback(*callback_args, **callback_kwargs)
                    runtime_results.append(result)
                    return result

                return super().start_thread(
                    name,
                    observe,
                    *args,
                    stop_keyword=stop_keyword,
                    **kwargs,
                )
            return super().start_async(name, asyncio.sleep(0))

        def start_async(self, name, awaitable):
            awaitable.close()
            return super().start_async(name, asyncio.sleep(0))

    async def clean_runtime(**_kwargs):
        return {"closed": True}

    def clean_shutdown(**_kwargs):
        return {"closed": True}

    monkeypatch.setattr(lifecycle, "StartupJobGroup", SelectiveStartupJobs)
    monkeypatch.setattr(lifecycle, "_begin_owned_runtime_lifecycle", lambda: None)
    monkeypatch.setattr(lifecycle, "_stop_virtual_human_life_runtime", lambda: None)
    monkeypatch.setattr(lifecycle, "_stop_research_workflow_runtime", lambda: None)
    monkeypatch.setattr(lifecycle, "_shutdown_owned_runtime_resources", clean_runtime)
    monkeypatch.setattr(lifecycle, "shutdown_session_catalog_on_shutdown", clean_shutdown)
    monkeypatch.setattr(lifecycle, "mark_server_shutdown_clean", lambda: None)

    async def exercise() -> dict[str, Any]:
        async with lifecycle.web_workbench_lifespan(None):
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                status = research_r3_runtime.research_r3_runtime_status()
                if (
                    status.get("started")
                    and int(status.get("executedJobCount", 0)) >= 1
                    and int(status.get("tickCount", 0)) >= 1
                ):
                    return status
                if status.get("lastError"):
                    raise AssertionError(f"R3 runtime failed: {status['lastError']}")
                await asyncio.sleep(0.05)
            raise AssertionError(
                f"R3 runtime did not complete job: {research_r3_runtime.research_r3_runtime_status()}"
            )

    active_status = asyncio.run(exercise())
    assert active_status["workerId"] == "lifecycle-worker"
    assert active_status["started"] is True
    assert int(active_status["tickCount"]) >= 1
    assert int(active_status["executedJobCount"]) >= 1
    assert runtime_results and runtime_results[-1]["closed"] is True
    assert int(runtime_results[-1]["executedJobCount"]) >= 1
    stopped_status = research_r3_runtime.research_r3_runtime_status()
    assert stopped_status["enabled"] is True
    assert stopped_status["started"] is False
    assert stopped_status["closed"] is True
    assert research_r3_runtime.get_active_research_r3_runtime() is None

    refreshed = TestClient(create_app(), headers=_headers())
    try:
        job_response = refreshed.get(
            f"/api/teams/{team_id}/research-r3/jobs/{job_id}"
        )
        assert job_response.status_code == 200, job_response.text
        job = job_response.json()
        assert job["status"] == "succeeded"
        assert job["workerId"] == "lifecycle-worker"
        assert job["ledgerSync"]["start"]["status"] == "synced"
        assert job["ledgerSync"]["submit"]["status"] == "synced"
        manifest = refreshed.get(
            f"/api/teams/{team_id}/research-r3/jobs/{job_id}/artifact-manifest"
        )
        assert manifest.status_code == 200, manifest.text
        worker = refreshed.get(
            f"/api/teams/{team_id}/research-r3/workers/lifecycle-worker"
        )
        assert worker.status_code == 200, worker.text
        assert worker.json()["actorId"] == "lifecycle-worker-actor"
    finally:
        refreshed.close()

    openapi = client.get("/api/openapi.json")
    assert openapi.status_code == 200
    paths = openapi.json()["paths"]
    assert "/api/teams/{team_id}/research-r3/jobs" in paths
    assert "/api/teams/{team_id}/research-r3/workers/{worker_id}/deactivate" in paths
    assert "/api/research/r3/runtime" in paths


def test_research_r3_routes_explicit_chunks_complete_and_team_isolation(product_env):
    env = product_env
    client = env.client
    team_id = env.team_id
    operation_id = "chunks-operation"
    _register_model(client, team_id, operation_id)
    experiment = _approved_experiment(env.context, team_id, operation_id)
    created = client.post(
        f"/api/teams/{team_id}/research-r3/jobs",
        json=_job_payload(operation_id, experiment, total_steps=2),
    )
    assert created.status_code == 201, created.text
    job_id = created.json()["jobId"]
    _register_worker(client, team_id, "chunk-worker", actor_id="chunk-worker-actor")
    claimed = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/claim",
        json={"workerId": "chunk-worker"},
    )
    assert claimed.status_code == 200, claimed.text
    lease = claimed.json()
    lease_payload = {
        "workerId": "chunk-worker",
        "leaseId": lease["leaseId"],
        "fencingEpoch": lease["fencingEpoch"],
    }
    heartbeat = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/heartbeat",
        json=lease_payload,
    )
    assert heartbeat.status_code == 200, heartbeat.text
    first = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/dawn-chunks",
        json={**lease_payload, "chunkIndex": 1},
    )
    assert first.status_code == 200, first.text
    assert first.json()["readyToComplete"] is False
    second = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/dawn-chunks",
        json={**lease_payload, "chunkIndex": 2},
    )
    assert second.status_code == 200, second.text
    assert second.json()["readyToComplete"] is True
    completed = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/complete",
        json=lease_payload,
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["job"]["status"] == "succeeded"

    other_team = team_service.create_team(name=f"R3 Other {uuid.uuid4().hex[:8]}")
    other_team_id = str(other_team["teamId"])
    cross_team_job = client.get(
        f"/api/teams/{other_team_id}/research-r3/jobs/{job_id}"
    )
    assert cross_team_job.status_code == 404, cross_team_job.text
    cross_team_model = client.get(
        f"/api/teams/{other_team_id}/research-r3/models/{MODEL_ID}"
    )
    assert cross_team_model.status_code == 404, cross_team_model.text


def test_research_r3_runtime_restart_reconciles_succeeded_job(product_env):
    env = product_env
    client = env.client
    team_id = env.team_id
    operation_id = "restart-reconcile"
    _register_model(client, team_id, operation_id)
    run = _create_and_execute(env, operation_id, total_steps=1)
    job_id = run["job"]["jobId"]
    before = client.get(f"/api/teams/{team_id}/research-r3/jobs/{job_id}").json()
    assert not (
        before["ledgerSync"]["start"]["status"] == "synced"
        and before["ledgerSync"]["submit"]["status"] == "synced"
    )

    restarted = research_r3_runtime.ResearchR3Runtime(env.config)
    result = restarted.tick_once(team_id=team_id)
    assert result["ticks"] == 1
    after = client.get(f"/api/teams/{team_id}/research-r3/jobs/{job_id}").json()
    assert after["status"] == "succeeded"
    assert after["ledgerSync"]["start"]["status"] == "synced"
    assert after["ledgerSync"]["submit"]["status"] == "synced"
    worker = client.get(
        f"/api/teams/{team_id}/research-r3/workers/lifecycle-worker"
    )
    assert worker.status_code == 200, worker.text


def test_research_r3_runtime_fails_job_when_runner_cannot_start(product_env):
    env = product_env
    client = env.client
    team_id = env.team_id
    operation_id = "runtime-failure"
    _register_model(client, team_id, operation_id)
    experiment = _approved_experiment(env.context, team_id, operation_id)
    created = client.post(
        f"/api/teams/{team_id}/research-r3/jobs",
        json=_job_payload(operation_id, experiment, total_steps=1),
    )
    assert created.status_code == 201, created.text
    job_id = created.json()["jobId"]
    bad_config = env.config.model_copy(
        update={
            "worker_id": "failure-runtime-worker",
            "worker_actor_id": "failure-runtime-actor",
            "dawn_python": str(env.tmp_path / "missing-dawn-python.exe"),
        }
    )
    runtime = research_r3_runtime.ResearchR3Runtime(bad_config)
    result = runtime.tick_once(team_id=team_id)
    assert result["ticks"] == 1
    job = client.get(f"/api/teams/{team_id}/research-r3/jobs/{job_id}").json()
    assert job["status"] == "failed"
    assert job["workerId"] == "failure-runtime-worker"
    assert job["failureCode"]
    status = runtime.status()
    assert int(status["failedJobCount"]) == 1
    assert status["lastError"] == ""

    comspec = os.environ.get("COMSPEC")
    if comspec and Path(comspec).is_file():
        process_operation = "runtime-process-failure"
        process_experiment = _approved_experiment(
            env.context, team_id, process_operation
        )
        process_job = client.post(
            f"/api/teams/{team_id}/research-r3/jobs",
            json=_job_payload(process_operation, process_experiment, total_steps=1),
        )
        assert process_job.status_code == 201, process_job.text
        process_job_id = process_job.json()["jobId"]
        process_config = env.config.model_copy(
            update={
                "worker_id": "process-failure-worker",
                "worker_actor_id": "process-failure-actor",
                "dawn_python": comspec,
            }
        )
        process_runtime = research_r3_runtime.ResearchR3Runtime(process_config)
        process_runtime.tick_once(team_id=team_id)
        failed_process_job = client.get(
            f"/api/teams/{team_id}/research-r3/jobs/{process_job_id}"
        ).json()
        assert failed_process_job["status"] == "failed"
        assert failed_process_job["workerId"] == "process-failure-worker"
        process_status = process_runtime.status()
        assert int(process_status["failedJobCount"]) == 1
        assert process_status["lastError"] == ""


def test_research_r3_runtime_shutdown_releases_active_lease(product_env):
    env = product_env
    client = env.client
    team_id = env.team_id
    operation_id = "runtime-shutdown"
    _register_model(client, team_id, operation_id)
    experiment = _approved_experiment(env.context, team_id, operation_id)
    created = client.post(
        f"/api/teams/{team_id}/research-r3/jobs",
        json=_job_payload(operation_id, experiment, total_steps=3),
    )
    assert created.status_code == 201, created.text
    job_id = created.json()["jobId"]
    runtime = research_r3_runtime.ResearchR3Runtime(env.config)
    stop = threading.Event()
    result_holder: dict[str, Any] = {}

    def run_runtime() -> None:
        result_holder["status"] = runtime.run_until(stop.is_set)

    owner = threading.Thread(target=run_runtime, name="r3-runtime-test-owner")
    owner.start()
    active: dict[str, Any] | None = None
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        status = runtime.status()
        active_candidate = status.get("activeExecution")
        if isinstance(active_candidate, dict) and active_candidate.get("jobId") == job_id:
            active = active_candidate
            break
        time.sleep(0.01)
    assert active is not None, runtime.status()
    stop.set()
    owner.join(timeout=20.0)
    assert not owner.is_alive(), runtime.status()
    assert result_holder["status"]["closed"] is True

    job = client.get(f"/api/teams/{team_id}/research-r3/jobs/{job_id}").json()
    assert job["status"] == "queued", job
    assert job["workerId"] is None
    assert job["leaseId"] is None
    history = client.get(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/history"
    ).json()
    released = [item for item in history if item["event"] == "lease_released"]
    assert released and released[-1]["details"]["reason"] == "runtime_shutdown"
    stale_heartbeat = client.post(
        f"/api/teams/{team_id}/research-r3/jobs/{job_id}/heartbeat",
        json={
            "workerId": "lifecycle-worker",
            "leaseId": active["leaseId"],
            "fencingEpoch": active["fencingEpoch"],
        },
    )
    assert stale_heartbeat.status_code == 409, stale_heartbeat.text
    alive_names = {thread.name for thread in threading.enumerate()}
    assert f"research-r3-exec-{job_id}" not in alive_names
    assert f"research-r3-dawn-{job_id}" not in alive_names


def test_research_r3_worker_deactivation_persists_across_runtime_restart(product_env):
    env = product_env
    client = env.client
    team_id = env.team_id
    runtime = research_r3_runtime.ResearchR3Runtime(env.config)
    initial_tick = runtime.tick_once(team_id=team_id)
    assert initial_tick["ticks"] == 1
    registered = client.get(
        f"/api/teams/{team_id}/research-r3/workers/lifecycle-worker"
    )
    assert registered.status_code == 200, registered.text
    assert registered.json()["active"] is True
    assert registered.json()["actorId"] == "lifecycle-worker-actor"

    customized = client.post(
        f"/api/teams/{team_id}/research-r3/workers",
        json={
            "workerId": "lifecycle-worker",
            "actor": {"actorId": "lifecycle-worker-actor", "role": "executor"},
            "capabilities": ["cpu", "lead-customized"],
            "leaseTtlMs": 9_000,
        },
    )
    assert customized.status_code == 201, customized.text
    assert customized.json()["active"] is True
    assert customized.json()["capabilities"] == ["cpu", "lead-customized"]
    assert customized.json()["leaseTtlMs"] == 9_000

    _register_model(client, team_id, "worker-deactivation")
    blocked_experiment = _approved_experiment(
        env.context, team_id, "worker-deactivation"
    )
    blocked_job_response = client.post(
        f"/api/teams/{team_id}/research-r3/jobs",
        json=_job_payload(
            "worker-deactivation", blocked_experiment, total_steps=1
        ),
    )
    assert blocked_job_response.status_code == 201, blocked_job_response.text
    blocked_job_id = blocked_job_response.json()["jobId"]

    mismatched = research_r3_runtime.ResearchR3Runtime(
        env.config.model_copy(update={"worker_actor_id": "different-actor"})
    )
    mismatched.tick_once(team_id=team_id)
    assert mismatched.status()["lastError"]
    assert (
        client.get(
            f"/api/teams/{team_id}/research-r3/jobs/{blocked_job_id}"
        ).json()["status"]
        == "queued"
    )

    denied = client.post(
        f"/api/teams/{team_id}/research-r3/workers/lifecycle-worker/deactivate",
        json={"actor": EXECUTOR},
    )
    assert denied.status_code == 403, denied.text
    assert (
        client.get(
            f"/api/teams/{team_id}/research-r3/workers/lifecycle-worker"
        ).json()["active"]
        is True
    )
    missing = client.post(
        f"/api/teams/{team_id}/research-r3/workers/missing-worker/deactivate",
        json={"actor": LEAD},
    )
    assert missing.status_code == 404, missing.text
    deactivated = client.post(
        f"/api/teams/{team_id}/research-r3/workers/lifecycle-worker/deactivate",
        json={"actor": LEAD},
    )
    assert deactivated.status_code == 200, deactivated.text
    assert deactivated.json()["active"] is False
    assert deactivated.json()["capabilities"] == ["cpu", "lead-customized"]
    assert deactivated.json()["leaseTtlMs"] == 9_000

    maintenance = _create_and_execute(env, "maintenance-operation", total_steps=1)
    maintenance_job_id = maintenance["job"]["jobId"]
    before_reconcile = client.get(
        f"/api/teams/{team_id}/research-r3/jobs/{maintenance_job_id}"
    ).json()
    assert not (
        before_reconcile["ledgerSync"]["start"]["status"] == "synced"
        and before_reconcile["ledgerSync"]["submit"]["status"] == "synced"
    )

    same_instance_tick = runtime.tick_once(team_id=team_id)
    assert same_instance_tick["ticks"] == 1
    worker_after_tick = client.get(
        f"/api/teams/{team_id}/research-r3/workers/lifecycle-worker"
    ).json()
    assert worker_after_tick["active"] is False
    assert worker_after_tick["capabilities"] == ["cpu", "lead-customized"]
    assert worker_after_tick["leaseTtlMs"] == 9_000
    blocked_after_tick = client.get(
        f"/api/teams/{team_id}/research-r3/jobs/{blocked_job_id}"
    ).json()
    assert blocked_after_tick["status"] == "queued"
    assert int(blocked_after_tick["attemptCount"]) == 0
    assert blocked_after_tick["workerId"] is None
    reconciled = client.get(
        f"/api/teams/{team_id}/research-r3/jobs/{maintenance_job_id}"
    ).json()
    assert reconciled["ledgerSync"]["start"]["status"] == "synced"
    assert reconciled["ledgerSync"]["submit"]["status"] == "synced"

    restarted = research_r3_runtime.ResearchR3Runtime(env.config)
    restarted.tick_once(team_id=team_id)
    worker_after_restart = client.get(
        f"/api/teams/{team_id}/research-r3/workers/lifecycle-worker"
    ).json()
    assert worker_after_restart["active"] is False
    assert worker_after_restart["capabilities"] == ["cpu", "lead-customized"]
    assert worker_after_restart["leaseTtlMs"] == 9_000
    blocked_after_restart = client.get(
        f"/api/teams/{team_id}/research-r3/jobs/{blocked_job_id}"
    ).json()
    assert blocked_after_restart["status"] == "queued"
    assert int(blocked_after_restart["attemptCount"]) == 0
    assert blocked_after_restart["workerId"] is None

    reenabled = client.post(
        f"/api/teams/{team_id}/research-r3/workers",
        json={
            "workerId": "lifecycle-worker",
            "actor": {"actorId": "lifecycle-worker-actor", "role": "executor"},
            "capabilities": ["cpu", "dawn-cpu-fixture", "research-r3"],
            "leaseTtlMs": 5_000,
        },
    )
    assert reenabled.status_code == 201, reenabled.text
    assert reenabled.json()["active"] is True
