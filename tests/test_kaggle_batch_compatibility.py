"""Fixture-only Kaggle geometry batch compatibility test.

Runs entirely against temporary files and real isolated SQLite services. The
two-row coordinate CSV is a local geometry fixture, not a workflow definition,
competition dataset, or neural checkpoint. ResearchBatchService schedules the
job and stores artifacts; this fixture worker reads the frozen initial layout
and derives the translated CSV it publishes. Production reuse still requires a
real geometry worker and post-review ledger decision: reconciliation currently
leaves the experiment awaiting review.
"""

from __future__ import annotations

import csv
import hashlib
import io
import math
from pathlib import Path

import pytest

from core.web.services.research_batch_service import (
    ResearchBatchIdempotencyConflictError,
    ResearchBatchService,
    ResearchBatchValidationError,
)
from core.web.services.research_ledger_service import (
    Actor,
    ResearchLedgerService,
    Role,
)

TEAM = "fixture-kaggle-geometry-team"
WORKER = "fixture-cpu-worker"
LEAD = Actor("fixture-research-lead", Role.RESEARCH_LEAD)
MENTOR = Actor("fixture-research-mentor", Role.RESEARCH_MENTOR)
EXECUTOR = Actor("fixture-kaggle-executor", Role.EXECUTOR)
INITIAL_LAYOUT = b"x,y\n1,2\n4,6\n"
TRANSLATION = [10.0, -3.0]


def _service(root: Path, ledger: ResearchLedgerService) -> ResearchBatchService:
    return ResearchBatchService(
        root / "batch.sqlite3",
        root / "artifacts",
        root / "staging",
        ledger=ledger,
        busy_timeout_ms=5000,
        max_artifact_bytes=1024 * 1024,
    )


def _parse_layout(payload: bytes) -> list[tuple[float, float]]:
    rows = list(csv.reader(io.StringIO(payload.decode("utf-8"))))
    assert rows[0] == ["x", "y"]
    body = rows[1:]
    assert len(body) == 2
    assert all(len(row) == 2 for row in body)
    points = [(float(row[0]), float(row[1])) for row in body]
    assert all(math.isfinite(value) for point in points for value in point)
    return points


def _encode_layout(points: list[tuple[float, float]]) -> bytes:
    lines = ["x,y", *(f"{x:g},{y:g}" for x, y in points)]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _squared_distance(
    first: tuple[float, float], second: tuple[float, float]
) -> float:
    return (first[0] - second[0]) ** 2 + (first[1] - second[1]) ** 2


def test_kaggle_geometry_fixture_batch_lifecycle_with_real_ledger(
    tmp_path: Path,
) -> None:
    initial_layout_path = tmp_path / "initial_layout.csv"
    initial_layout_path.write_bytes(INITIAL_LAYOUT)
    initial_digest = hashlib.sha256(initial_layout_path.read_bytes()).hexdigest()
    assert initial_layout_path.suffix == ".csv"
    assert _parse_layout(initial_layout_path.read_bytes()) == [(1.0, 2.0), (4.0, 6.0)]

    ledger_path = tmp_path / "ledger.sqlite3"
    ledger = ResearchLedgerService(ledger_path)
    project = ledger.create_project(
        team_id=TEAM,
        actor=LEAD,
        idempotency_key="fixture-project",
        title="Kaggle geometry fixture-only",
        research_direction="Two-point 2D layout optimization fixture",
        expected_revision=0,
    )
    round_created = ledger.create_round(
        team_id=TEAM,
        project_id=project["aggregateId"],
        actor=LEAD,
        idempotency_key="fixture-round",
        title="Fixture geometry round",
        objective="Consume the baseline layout and derive translated coordinates",
        expected_revision=0,
    )
    round_id = round_created["aggregateId"]
    approved_round = ledger.approve_round(
        team_id=TEAM,
        round_id=round_id,
        actor=LEAD,
        idempotency_key="fixture-approve-round",
        expected_revision=1,
    )
    assert approved_round["status"] == "ready"

    experiment_spec = {
        "fixtureOnly": True,
        "task": "kaggle-geometry-fixture-only",
        "initialLayoutPath": str(initial_layout_path),
        "initialLayoutSha256": initial_digest,
        "requiresNeuralWeights": False,
    }
    proposed = ledger.propose_experiment(
        team_id=TEAM,
        round_id=round_id,
        actor=MENTOR,
        idempotency_key="fixture-experiment",
        title="Translate two-point geometry fixture",
        spec=experiment_spec,
        expected_revision=0,
    )
    experiment_id = proposed["aggregateId"]
    proposed_record = ledger.get_experiment(
        team_id=TEAM, experiment_id=experiment_id
    )
    assert (
        proposed_record["status"],
        proposed_record["approvedBy"],
    ) == ("proposed", None)

    request = {
        "team_id": TEAM,
        "actor": EXECUTOR,
        "idempotency_key": "fixture-kaggle-batch-1",
        "experiment_id": experiment_id,
        "expected_experiment_revision": proposed_record["revision"],
        "code_commit": "fixture-only-no-repo-commit",
        "entrypoint": "fixture-only-translate-2d-layout",
        "environment_fingerprint": "fixture-local-cpu-no-neural-weights",
        "config": {
            "fixtureOnly": True,
            "task": "kaggle-geometry-fixture-only",
            "initialLayoutPath": str(initial_layout_path),
            "initialLayoutSha256": initial_digest,
            "translation": TRANSLATION,
            "requiresNeuralWeights": False,
        },
        "data_version": "fixture-geometry-v1",
        "base_checkpoint_hash": initial_digest,
        "seed": 0,
        "resource_budget": {"gpuCount": 0, "cpuCores": 1},
        "expected_outputs": [
            {"kind": "submission.csv", "mediaType": "text/csv", "required": True}
        ],
        "failure_criteria": {"mustPublish": "submission.csv"},
    }
    batch = _service(tmp_path, ledger)
    with pytest.raises(ResearchBatchValidationError, match="approved"):
        batch.create_job(**request)
    assert batch.list_jobs(team_id=TEAM) == []

    approved = ledger.approve_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key="fixture-approve-experiment",
        expected_revision=1,
    )
    assert approved["status"] == "approved"
    started_round = ledger.start_round(
        team_id=TEAM,
        round_id=round_id,
        actor=EXECUTOR,
        idempotency_key="fixture-start-round",
        expected_revision=2,
    )
    assert started_round["status"] == "running"
    approved_record = ledger.get_experiment(
        team_id=TEAM, experiment_id=experiment_id
    )
    assert approved_record["status"] == "approved"
    assert approved_record["approvedBy"] == LEAD.actor_id
    assert approved_record["approvedRole"] == Role.RESEARCH_LEAD.value
    assert approved_record["spec"] == experiment_spec
    assert approved_record["specDigest"] == proposed["aggregate"]["specDigest"]
    request["expected_experiment_revision"] = approved_record["revision"]

    created = batch.create_job(**request)
    spec = created["spec"]
    assert created["status"] == "queued"
    assert created["experimentId"] == experiment_id
    assert created["experimentStatus"] == "approved"
    assert (
        spec["baseCheckpointHash"],
        spec["config"]["initialLayoutSha256"],
    ) == (initial_digest, initial_digest)
    assert spec["config"]["initialLayoutPath"] == str(initial_layout_path)
    assert spec["config"]["requiresNeuralWeights"] is False
    assert spec["resourceBudget"]["gpuCount"] == 0
    assert spec["experimentSpecDigest"] == approved_record["specDigest"]
    assert created["approvalEvidence"] == {
        "teamId": TEAM,
        "experimentId": experiment_id,
        "experimentRevision": approved_record["revision"],
        "experimentStatus": "approved",
        "approvedBy": LEAD.actor_id,
        "approvedRole": Role.RESEARCH_LEAD.value,
        "approvedAt": approved_record["approvedAt"],
        "specDigest": approved_record["specDigest"],
        "source": "research_ledger_service.get_experiment",
    }

    assert batch.create_job(**request) == created
    assert len(batch.list_jobs(team_id=TEAM)) == 1
    with pytest.raises(ResearchBatchIdempotencyConflictError) as conflict:
        batch.create_job(
            **{
                **request,
                "config": {
                    **request["config"],
                    "translation": [0.0, 0.0],
                },
            }
        )
    assert conflict.value.reason == "idempotency_conflict"
    assert conflict.value.idempotency_key == request["idempotency_key"]

    worker = batch.register_worker(
        team_id=TEAM,
        worker_id=WORKER,
        actor=EXECUTOR,
        capabilities=["fixture-cpu-geometry"],
        lease_ttl_ms=60_000,
    )
    assert worker["active"] is True
    job_id = created["jobId"]
    claimed = batch.claim_job(team_id=TEAM, job_id=job_id, worker_id=WORKER)
    assert (claimed["status"], claimed["fencingEpoch"]) == ("running", 1)
    lease_id, epoch = claimed["leaseId"], claimed["fencingEpoch"]
    assert (
        ledger.get_experiment(team_id=TEAM, experiment_id=experiment_id)["status"]
        == "approved"
    )

    frozen_spec = batch.get_job(team_id=TEAM, job_id=job_id)["spec"]
    layout_path = Path(frozen_spec["config"]["initialLayoutPath"])
    layout_bytes = layout_path.read_bytes()
    assert layout_path == initial_layout_path
    assert layout_bytes == INITIAL_LAYOUT
    assert (
        hashlib.sha256(layout_bytes).hexdigest()
        == frozen_spec["baseCheckpointHash"]
    )
    initial_points = _parse_layout(layout_bytes)
    dx, dy = frozen_spec["config"]["translation"]
    derived_points = [(x + dx, y + dy) for x, y in initial_points]
    assert derived_points != initial_points
    assert (
        _squared_distance(*initial_points)
        == _squared_distance(*derived_points)
        == 25.0
    )
    derived_bytes = _encode_layout(derived_points)
    assert derived_bytes == b"x,y\n11,-1\n14,3\n"
    assert derived_bytes != layout_bytes
    assert _parse_layout(derived_bytes) == derived_points

    submission_sha256 = hashlib.sha256(derived_bytes).hexdigest()
    artifact = batch.publish_artifact(
        team_id=TEAM,
        job_id=job_id,
        worker_id=WORKER,
        lease_id=lease_id,
        fencing_epoch=epoch,
        kind="submission.csv",
        source=derived_bytes,
        media_type="text/csv",
        expected_sha256=submission_sha256,
    )
    assert (
        artifact["kind"],
        artifact["mediaType"],
        artifact["sha256"],
        artifact["sizeBytes"],
    ) == ("submission.csv", "text/csv", submission_sha256, len(derived_bytes))
    assert batch.verify_artifact(artifact) == artifact
    assert (
        batch.read_artifact(
            team_id=TEAM, job_id=job_id, artifact_id=artifact["artifactId"]
        )
        == derived_bytes
    )

    completed = batch.complete_job(
        team_id=TEAM,
        job_id=job_id,
        worker_id=WORKER,
        lease_id=lease_id,
        fencing_epoch=epoch,
    )
    assert completed["status"] == "succeeded"
    assert completed["artifactManifestHash"] is not None

    synced = batch.reconcile_job_ledger(team_id=TEAM, job_id=job_id)
    start_sync = synced["ledgerSync"]["start"]
    submit_sync = synced["ledgerSync"]["submit"]
    assert (start_sync["status"], submit_sync["status"]) == ("synced", "synced")
    assert start_sync["eventId"] and submit_sync["eventId"]

    experiment_events = ledger.list_events(
        team_id=TEAM,
        aggregate_type="experiment",
        aggregate_id=experiment_id,
    )
    assert [event["eventType"] for event in experiment_events] == [
        "experiment.proposed",
        "experiment.approved",
        "experiment.started",
        "experiment.submitted_for_review",
    ]
    by_type = {event["eventType"]: event for event in experiment_events}
    assert by_type["experiment.proposed"]["actorId"] == MENTOR.actor_id
    assert by_type["experiment.proposed"]["actorRole"] == Role.RESEARCH_MENTOR.value
    assert by_type["experiment.approved"]["actorId"] == LEAD.actor_id
    assert by_type["experiment.approved"]["actorRole"] == Role.RESEARCH_LEAD.value
    assert by_type["experiment.started"]["eventId"] == start_sync["eventId"]
    assert by_type["experiment.started"]["actorId"] == EXECUTOR.actor_id
    assert by_type["experiment.started"]["actorRole"] == Role.EXECUTOR.value
    assert (
        by_type["experiment.submitted_for_review"]["eventId"]
        == submit_sync["eventId"]
    )
    assert (
        by_type["experiment.submitted_for_review"]["actorId"]
        == EXECUTOR.actor_id
    )
    awaiting = ledger.get_experiment(team_id=TEAM, experiment_id=experiment_id)
    assert awaiting["status"] == "awaiting_review"
    assert awaiting["executedBy"] == EXECUTOR.actor_id
    assert awaiting["submittedBy"] == EXECUTOR.actor_id
    ledger_events = ledger.list_events(team_id=TEAM)
    assert batch.reconcile_job_ledger(team_id=TEAM, job_id=job_id) == synced
    assert ledger.list_events(team_id=TEAM) == ledger_events

    artifact_dir = tmp_path / "artifacts"
    stored = {
        path.relative_to(artifact_dir).as_posix()
        for path in artifact_dir.rglob("*")
        if path.is_file()
    }
    assert stored == {f"sha256/{submission_sha256[:2]}/{submission_sha256}"}
    staging_dir = tmp_path / "staging"
    assert not [path for path in staging_dir.rglob("*") if path.is_file()]
    assert initial_layout_path.read_bytes() == INITIAL_LAYOUT
    generated_names = {
        path.name.lower() for path in tmp_path.rglob("*") if path.is_file()
    }
    assert not any(
        "weight" in name
        or "approval" in name
        or name.endswith((".pt", ".ckpt"))
        for name in generated_names
    )

    reopened_ledger = ResearchLedgerService(ledger_path)
    reopened_batch = _service(tmp_path, reopened_ledger)
    reopened_job = reopened_batch.get_job(team_id=TEAM, job_id=job_id)
    assert reopened_job["status"] == "succeeded"
    assert reopened_job["ledgerSync"] == synced["ledgerSync"]
    assert reopened_batch.verify_artifact(artifact) == artifact
    assert (
        reopened_batch.read_artifact(
            team_id=TEAM, job_id=job_id, artifact_id=artifact["artifactId"]
        )
        == derived_bytes
    )
    assert reopened_batch.get_artifact_manifest(team_id=TEAM, job_id=job_id) == {
        "teamId": TEAM,
        "jobId": job_id,
        "specHash": created["specHash"],
        "manifestHash": completed["artifactManifestHash"],
        "artifacts": [artifact],
    }
    assert reopened_batch.create_job(**request) == created
    assert [
        item["event"]
        for item in reopened_batch.get_job_history(team_id=TEAM, job_id=job_id)
    ] == ["job_created", "lease_claimed", "job_succeeded"]
    assert (
        reopened_ledger.get_experiment(team_id=TEAM, experiment_id=experiment_id)
        == awaiting
    )
    assert reopened_ledger.list_events(team_id=TEAM) == ledger_events
