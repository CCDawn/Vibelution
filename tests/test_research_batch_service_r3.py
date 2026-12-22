"""R3 批处理作业、Worker 租约 fencing 与哈希产物的真实 SQLite 验收测试。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.web.services.research_batch_service import (
    ResearchBatchArtifactError,
    ResearchBatchConflictError,
    ResearchBatchIdempotencyConflictError,
    ResearchBatchIllegalTransitionError,
    ResearchBatchLeaseError,
    ResearchBatchNotFoundError,
    ResearchBatchService,
    ResearchBatchValidationError,
)
from core.web.services.research_ledger_service import (
    Actor,
    ResearchLedgerNotFoundError,
    Role,
)

TEAM = "team-r3"
EXPERIMENT = "exp-1"
EXECUTOR = Actor("executor-1", Role.EXECUTOR)
OTHER_EXECUTOR = Actor("executor-2", Role.EXECUTOR)
LEAD = Actor("lead-1", Role.RESEARCH_LEAD)
SYSTEM = Actor("system", "system")
APPROVAL = {
    "approvedBy": LEAD.actor_id,
    "approvedRole": Role.RESEARCH_LEAD.value,
    "approvedAt": "2026-01-01T00:00:00.000Z",
}


class FakeClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.current

    @property
    def now_ms(self) -> int:
        return int(self.current.timestamp() * 1000)

    def advance(self, milliseconds: int) -> None:
        self.current += timedelta(milliseconds=milliseconds)


class PublicLedger:
    """只暴露 R1 公共方法，任何未声明的属性访问都会让测试失败。"""

    def __init__(
        self,
        *,
        status: str = "approved",
        revision: int = 3,
        team_id: str = TEAM,
    ) -> None:
        self.team_id = team_id
        self.status = status
        self.revision = revision
        self.calls: list[tuple[Any, ...]] = []
        self.events: list[dict[str, Any]] = [
            {"eventType": "experiment.started", "eventId": "evt-start-0"},
            {"eventType": "experiment.submitted_for_review", "eventId": "evt-submit-0"},
        ]

    def get_experiment(self, *, team_id: str, experiment_id: str) -> dict[str, Any]:
        self.calls.append(("get_experiment", team_id, experiment_id))
        if team_id != self.team_id or experiment_id != EXPERIMENT:
            raise ResearchLedgerNotFoundError("unknown experiment")
        return {
            "experimentId": EXPERIMENT,
            "teamId": self.team_id,
            "revision": self.revision,
            "status": self.status,
            "approvedBy": LEAD.actor_id,
            "approvedRole": Role.RESEARCH_LEAD.value,
            "approvedAt": APPROVAL["approvedAt"],
            "specDigest": "exp-spec-digest",
        }

    def start_experiment(
        self,
        *,
        team_id: str,
        experiment_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        self.calls.append(
            (
                "start_experiment",
                team_id,
                experiment_id,
                actor.actor_id,
                idempotency_key,
                expected_revision,
            )
        )
        assert expected_revision == self.revision
        self.status = "running"
        self.revision += 1
        return {"eventId": "evt-start"}

    def submit_experiment_for_review(
        self,
        *,
        team_id: str,
        experiment_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        self.calls.append(
            (
                "submit_experiment_for_review",
                team_id,
                experiment_id,
                actor.actor_id,
                idempotency_key,
                expected_revision,
            )
        )
        assert expected_revision == self.revision
        self.status = "awaiting_review"
        self.revision += 1
        return {"eventId": "evt-submit"}

    def list_events(
        self,
        *,
        team_id: str,
        aggregate_type: str | None = None,
        aggregate_id: str | None = None,
        after_sequence: int = 0,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        self.calls.append(
            (
                "list_events",
                team_id,
                aggregate_type,
                aggregate_id,
                after_sequence,
                limit,
            )
        )
        return list(self.events)

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"服务访问了非公共 ledger 成员: {name}")


def _make_service(
    tmp_path: Path,
    *,
    clock: FakeClock | None = None,
    ledger: Any | None = None,
    max_artifact_bytes: int = 1024 * 1024,
) -> ResearchBatchService:
    return ResearchBatchService(
        tmp_path / "batch.sqlite3",
        tmp_path / "artifacts",
        tmp_path / "staging",
        ledger=ledger,
        clock=clock,
        max_artifact_bytes=max_artifact_bytes,
        busy_timeout_ms=5000,
    )


def _job_kwargs(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "team_id": TEAM,
        "actor": EXECUTOR,
        "idempotency_key": "job-key-1",
        "experiment_id": EXPERIMENT,
        "expected_experiment_revision": 3,
        "code_commit": "abc1234def",
        "entrypoint": {"module": "train", "args": ["--seed", "7"]},
        "environment_fingerprint": {"python": "3.12.10", "cuda": "12.8"},
        "config": {"batchSize": 4, "optimizer": {"name": "adamw", "lr": 0.001}},
        "data_version": {"dataset": "shards-v3", "manifest": "hash-1"},
        "base_checkpoint_hash": "a" * 64,
        "seed": 7,
        "resource_budget": {"gpuCount": 1, "wallMinutes": 30},
        "expected_outputs": ["metrics.json"],
        "failure_criteria": {"maxLoss": 5.0},
        "approval_evidence": dict(APPROVAL),
    }
    values.update(overrides)
    return values


def _create_job(service: ResearchBatchService, **overrides: Any) -> dict[str, Any]:
    return service.create_job(**_job_kwargs(**overrides))


def _register(
    service: ResearchBatchService,
    worker_id: str,
    *,
    actor: Actor = EXECUTOR,
    lease_ttl_ms: int = 1000,
) -> dict[str, Any]:
    return service.register_worker(
        team_id=TEAM,
        worker_id=worker_id,
        actor=actor,
        capabilities=["cpu"],
        lease_ttl_ms=lease_ttl_ms,
    )


def _claim(
    service: ResearchBatchService, job_id: str, worker_id: str
) -> dict[str, Any]:
    return service.claim_job(team_id=TEAM, job_id=job_id, worker_id=worker_id)


def _files(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file()]


def test_job_spec_canonical_immutable_and_idempotency(tmp_path: Path) -> None:
    clock = FakeClock()
    ledger = PublicLedger()
    service = _make_service(tmp_path, clock=clock, ledger=ledger)
    first = _create_job(
        service,
        idempotency_key="immutable-key",
        config={"optimizer": {"lr": 0.001, "name": "adamw"}, "batchSize": 4},
        expected_outputs=[{"kind": "metrics.json", "required": True}],
    )
    spec = first["spec"]
    canonical = json.dumps(
        spec, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    assert first["specHash"] == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert spec["teamId"] == TEAM
    assert spec["experimentId"] == EXPERIMENT
    assert spec["experimentRevision"] == 3
    assert spec["baseCheckpointHash"] == "a" * 64
    assert spec["seed"] == 7
    assert spec["approvalEvidence"]["approvedBy"] == LEAD.actor_id
    assert spec["expectedOutputs"] == [{"kind": "metrics.json", "required": True}]

    ledger.status = "reviewing"
    replay = _create_job(
        service,
        idempotency_key="immutable-key",
        config={"batchSize": 4, "optimizer": {"name": "adamw", "lr": 0.001}},
        expected_outputs=[{"kind": "metrics.json", "required": True}],
    )
    assert replay == first
    assert ledger.calls == [("get_experiment", TEAM, EXPERIMENT)]

    with pytest.raises(ResearchBatchIdempotencyConflictError):
        _create_job(
            service,
            idempotency_key="immutable-key",
            config={"batchSize": 8},
            expected_outputs=[{"kind": "metrics.json", "required": True}],
        )

    connection = sqlite3.connect(service.database_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE research_batch_jobs SET spec_json=? WHERE job_id=?",
                ("{}", first["jobId"]),
            )
        connection.rollback()
    finally:
        connection.close()
    assert service.get_job(team_id=TEAM, job_id=first["jobId"]) == first
    with pytest.raises(ResearchBatchValidationError):
        _create_job(
            service,
            idempotency_key="empty-outputs-key",
            expected_outputs=[],
        )
    assert len(service.list_jobs(team_id=TEAM)) == 1


def test_list_jobs_keyset_pagination_is_complete_and_deterministic(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    service = _make_service(tmp_path, clock=clock, ledger=PublicLedger())
    created = [
        _create_job(service, idempotency_key=f"pagination-key-{index}")
        for index in range(7)
    ]
    expected = [
        job["jobId"]
        for job in sorted(created, key=lambda item: (item["createdAt"], item["jobId"]))
    ]

    seen: list[str] = []
    cursor: str | None = None
    while True:
        page = service.list_jobs(team_id=TEAM, limit=3, after_job_id=cursor)
        if not page:
            break
        assert len(page) <= 3
        seen.extend(item["jobId"] for item in page)
        cursor = page[-1]["jobId"]

    assert seen == expected
    assert len(set(seen)) == len(created)
    with pytest.raises(ResearchBatchNotFoundError):
        service.list_jobs(team_id=TEAM, after_job_id="missing-cursor")


def test_ledger_binding_uses_only_public_get_experiment(tmp_path: Path) -> None:
    clock = FakeClock()
    running_ledger = PublicLedger(status="running", revision=4)
    running_service = _make_service(
        tmp_path / "running", clock=clock, ledger=running_ledger
    )
    running_job = _create_job(
        running_service,
        expected_experiment_revision=4,
        idempotency_key="running-key",
    )
    assert running_job["experimentStatus"] == "running"
    assert running_job["approvalEvidence"]["source"] == (
        "research_ledger_service.get_experiment"
    )
    assert running_job["approvedBy"] == LEAD.actor_id
    assert running_ledger.calls == [("get_experiment", TEAM, EXPERIMENT)]

    other_ledger = PublicLedger(team_id="team-other")
    other_service = _make_service(tmp_path / "other", clock=clock, ledger=other_ledger)
    with pytest.raises(ResearchBatchNotFoundError):
        _create_job(other_service, idempotency_key="other-key")

    proposed_ledger = PublicLedger(status="proposed")
    proposed_service = _make_service(
        tmp_path / "proposed", clock=clock, ledger=proposed_ledger
    )
    with pytest.raises(ResearchBatchValidationError):
        _create_job(proposed_service, idempotency_key="proposed-key")


def test_concurrent_claim_ttl_boundary_and_epoch_fencing(tmp_path: Path) -> None:
    clock = FakeClock()
    service = _make_service(tmp_path, clock=clock)
    job = _create_job(service, expected_outputs=["out.bin"])
    _register(service, "worker-a", actor=EXECUTOR, lease_ttl_ms=1000)
    _register(service, "worker-b", actor=OTHER_EXECUTOR, lease_ttl_ms=1000)

    barrier = threading.Barrier(2)

    def attempt(worker_id: str) -> tuple[str, Any]:
        barrier.wait(timeout=5)
        try:
            return "ok", _claim(service, job["jobId"], worker_id)
        except ResearchBatchConflictError as error:
            return "conflict", error.reason

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(attempt, ["worker-a", "worker-b"]))
    winners = [result for result in results if result[0] == "ok"]
    losers = [result for result in results if result[0] == "conflict"]
    assert len(winners) == 1
    assert losers == [("conflict", "leased")]
    winner_job = winners[0][1]
    winner = winner_job["workerId"]
    loser = "worker-b" if winner == "worker-a" else "worker-a"
    lease_id = winner_job["leaseId"]
    assert winner_job["fencingEpoch"] == 1
    assert winner_job["attemptCount"] == 1
    assert winner_job["leaseExpiresAtMs"] == clock.now_ms + 1000

    clock.advance(999)
    heartbeat = service.heartbeat(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id=winner,
        lease_id=lease_id,
        fencing_epoch=1,
    )
    assert heartbeat["expiresAtMs"] == clock.now_ms + 1000

    clock.advance(1000)
    with pytest.raises(ResearchBatchLeaseError) as expired_heartbeat:
        service.heartbeat(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id=winner,
            lease_id=lease_id,
            fencing_epoch=1,
        )
    assert expired_heartbeat.value.reason == "lease_expired"
    with pytest.raises(ResearchBatchLeaseError) as expired_complete:
        service.complete_job(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id=winner,
            lease_id=lease_id,
            fencing_epoch=1,
        )
    assert expired_complete.value.reason == "lease_expired"
    with pytest.raises(ResearchBatchLeaseError) as expired_fail:
        service.fail_job(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id=winner,
            lease_id=lease_id,
            fencing_epoch=1,
            failure_code="late_failure",
            failure_reason="arrived after the TTL boundary",
        )
    assert expired_fail.value.reason == "lease_expired"

    reclaimed = _claim(service, job["jobId"], loser)
    assert reclaimed["fencingEpoch"] == 2
    assert reclaimed["attemptCount"] == 2
    assert reclaimed["leaseId"] != lease_id
    assert reclaimed["leaseExpiresAtMs"] == clock.now_ms + 1000

    connection = sqlite3.connect(service.database_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE research_batch_leases SET worker_id='tampered' WHERE lease_id=?",
                (reclaimed["leaseId"],),
            )
        connection.rollback()
    finally:
        connection.close()

    with pytest.raises(ResearchBatchLeaseError) as stale_heartbeat:
        service.heartbeat(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id=winner,
            lease_id=lease_id,
            fencing_epoch=1,
        )
    assert stale_heartbeat.value.reason == "stale_epoch"
    with pytest.raises(ResearchBatchLeaseError) as stale_publish:
        service.publish_artifact(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id=winner,
            lease_id=lease_id,
            fencing_epoch=1,
            kind="out.bin",
            source=b"stale",
        )
    assert stale_publish.value.reason == "stale_epoch"
    with pytest.raises(ResearchBatchLeaseError) as stale_complete:
        service.complete_job(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id=winner,
            lease_id=lease_id,
            fencing_epoch=1,
        )
    assert stale_complete.value.reason == "stale_epoch"
    with pytest.raises(ResearchBatchLeaseError) as stale_fail:
        service.fail_job(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id=winner,
            lease_id=lease_id,
            fencing_epoch=1,
            failure_code="stale_failure",
            failure_reason="stale worker attempted to fail the job",
        )
    assert stale_fail.value.reason == "stale_epoch"
    assert service.list_artifacts(team_id=TEAM, job_id=job["jobId"]) == []
    assert _files(service.staging_root) == []

    events = [
        item["event"]
        for item in service.get_job_history(team_id=TEAM, job_id=job["jobId"])
    ]
    assert "lease_claimed" in events
    assert "lease_expired" in events
    assert "lease_reclaimed" in events
    leases = service.list_leases(team_id=TEAM, job_id=job["jobId"])
    assert len(leases) == 2
    assert leases[0]["endReason"] == "expired"
    assert leases[1]["endReason"] is None

    clock.advance(1000)
    assert service.expire_leases(team_id=TEAM) == [job["jobId"]]
    assert service.get_job(team_id=TEAM, job_id=job["jobId"])["status"] == "queued"
    with pytest.raises(ResearchBatchLeaseError) as expired_cleanup:
        service.heartbeat(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id=loser,
            lease_id=reclaimed["leaseId"],
            fencing_epoch=2,
        )
    assert expired_cleanup.value.reason == "lease_expired"
    connection = sqlite3.connect(service.database_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE research_batch_leases SET ended_at_ms=NULL, end_reason=NULL "
                "WHERE lease_id=?",
                (reclaimed["leaseId"],),
            )
        connection.rollback()
    finally:
        connection.close()
    third = _claim(service, job["jobId"], winner)
    assert third["fencingEpoch"] == 3
    assert third["attemptCount"] == 3


def test_cancel_and_failure_are_terminal(tmp_path: Path) -> None:
    clock = FakeClock()
    service = _make_service(tmp_path, clock=clock)
    job = _create_job(service, expected_outputs=["out.bin"])
    _register(service, "worker-a")
    claimed = _claim(service, job["jobId"], "worker-a")

    cancelled = service.cancel_job(
        team_id=TEAM, job_id=job["jobId"], actor=LEAD, reason="operator stop"
    )
    assert cancelled["status"] == "cancelled"
    with pytest.raises(ResearchBatchLeaseError) as late_complete:
        service.complete_job(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id="worker-a",
            lease_id=claimed["leaseId"],
            fencing_epoch=1,
        )
    assert late_complete.value.reason == "lease_released"
    assert late_complete.value.end_reason == "cancelled"
    with pytest.raises(ResearchBatchLeaseError):
        service.heartbeat(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id="worker-a",
            lease_id=claimed["leaseId"],
            fencing_epoch=1,
        )
    with pytest.raises(ResearchBatchLeaseError) as late_fail:
        service.fail_job(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id="worker-a",
            lease_id=claimed["leaseId"],
            fencing_epoch=1,
            failure_code="late_failure",
            failure_reason="worker tried to fail a cancelled job",
        )
    assert late_fail.value.reason == "lease_released"
    assert late_fail.value.end_reason == "cancelled"
    with pytest.raises(ResearchBatchLeaseError) as late_publish:
        service.publish_artifact(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id="worker-a",
            lease_id=claimed["leaseId"],
            fencing_epoch=1,
            kind="out.bin",
            source=b"late",
        )
    assert late_publish.value.reason == "lease_released"
    assert late_publish.value.end_reason == "cancelled"
    assert service.cancel_job(team_id=TEAM, job_id=job["jobId"], actor=LEAD)[
        "status"
    ] == ("cancelled")

    failed_job = _create_job(service, idempotency_key="fail-key")
    failed_claim = _claim(service, failed_job["jobId"], "worker-a")
    failed = service.fail_job(
        team_id=TEAM,
        job_id=failed_job["jobId"],
        worker_id="worker-a",
        lease_id=failed_claim["leaseId"],
        fencing_epoch=1,
        failure_code="runtime_error",
        failure_reason="deterministic crash",
    )
    assert failed["status"] == "failed"
    assert failed["failureCode"] == "runtime_error"
    with pytest.raises(ResearchBatchIllegalTransitionError):
        _claim(service, failed_job["jobId"], "worker-a")
    with pytest.raises(ResearchBatchIllegalTransitionError):
        service.cancel_job(team_id=TEAM, job_id=failed_job["jobId"], actor=LEAD)
    with pytest.raises(ResearchBatchLeaseError) as late_failed_complete:
        service.complete_job(
            team_id=TEAM,
            job_id=failed_job["jobId"],
            worker_id="worker-a",
            lease_id=failed_claim["leaseId"],
            fencing_epoch=1,
        )
    assert late_failed_complete.value.reason == "lease_released"
    assert late_failed_complete.value.end_reason == "failed"
    with pytest.raises(ResearchBatchLeaseError) as double_fail:
        service.fail_job(
            team_id=TEAM,
            job_id=failed_job["jobId"],
            worker_id="worker-a",
            lease_id=failed_claim["leaseId"],
            fencing_epoch=1,
            failure_code="second_failure",
            failure_reason="worker attempted a second terminal transition",
        )
    assert double_fail.value.reason == "lease_released"
    assert double_fail.value.end_reason == "failed"

    queued = _create_job(service, idempotency_key="system-cancel-key")
    assert (
        service.cancel_job(
            team_id=TEAM, job_id=queued["jobId"], actor=SYSTEM, reason="system stop"
        )["status"]
        == "cancelled"
    )


def test_artifact_publish_verify_read_complete_and_restart(tmp_path: Path) -> None:
    clock = FakeClock()
    service = _make_service(tmp_path, clock=clock)
    job = _create_job(
        service,
        expected_outputs=[
            {"kind": "metrics.json", "mediaType": "application/json"},
            {"kind": "report.txt", "required": False},
        ],
    )
    _register(service, "worker-a")
    claimed = _claim(service, job["jobId"], "worker-a")

    with pytest.raises(ResearchBatchArtifactError, match="metrics.json"):
        service.complete_job(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id="worker-a",
            lease_id=claimed["leaseId"],
            fencing_epoch=1,
        )
    assert service.get_job(team_id=TEAM, job_id=job["jobId"])["status"] == "running"

    metrics = b'{"accuracy":0.91}'
    metrics_artifact = service.publish_artifact(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-a",
        lease_id=claimed["leaseId"],
        fencing_epoch=1,
        kind="metrics.json",
        source=metrics,
        media_type="application/json",
    )
    digest = hashlib.sha256(metrics).hexdigest()
    assert metrics_artifact["sha256"] == digest
    assert metrics_artifact["sizeBytes"] == len(metrics)
    assert metrics_artifact["kind"] == "metrics.json"
    assert metrics_artifact["relativePath"] == f"sha256/{digest[:2]}/{digest}"
    assert metrics_artifact["fencingEpoch"] == 1
    assert service.verify_artifact(metrics_artifact) == metrics_artifact

    report_path = service.prepare_staging_path(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-a",
        lease_id=claimed["leaseId"],
        fencing_epoch=1,
        filename="report.txt",
    )
    report_payload = b"final run report"
    report_path.write_bytes(report_payload)
    report_artifact = service.publish_artifact(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-a",
        lease_id=claimed["leaseId"],
        fencing_epoch=1,
        kind="report.txt",
        source=report_path,
        media_type="text/plain",
    )
    assert not report_path.exists()
    assert report_artifact["sizeBytes"] == len(report_payload)

    completed = service.complete_job(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-a",
        lease_id=claimed["leaseId"],
        fencing_epoch=1,
    )
    assert completed["status"] == "succeeded"
    assert completed["artifactManifestHash"] is not None
    with pytest.raises(ResearchBatchLeaseError) as double_complete:
        service.complete_job(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id="worker-a",
            lease_id=claimed["leaseId"],
            fencing_epoch=1,
        )
    assert double_complete.value.reason == "lease_released"
    assert double_complete.value.end_reason == "completed"
    with pytest.raises(ResearchBatchIllegalTransitionError) as cancel_succeeded:
        service.cancel_job(team_id=TEAM, job_id=job["jobId"], actor=LEAD)
    assert cancel_succeeded.value.current_status == "succeeded"

    assert (
        service.read_artifact(
            team_id=TEAM,
            job_id=job["jobId"],
            artifact_id=metrics_artifact["artifactId"],
        )
        == metrics
    )
    manifest = service.get_artifact_manifest(team_id=TEAM, job_id=job["jobId"])
    assert len(manifest["artifacts"]) == 2
    assert manifest["manifestHash"] == completed["artifactManifestHash"]
    tampered_fields = {
        "kind": "other.json",
        "mediaType": "text/plain",
        "sha256": "f" * 64,
        "sizeBytes": metrics_artifact["sizeBytes"] + 1,
        "relativePath": f"sha256/ff/{'f' * 64}",
        "specHash": "0" * 64,
        "workerId": "worker-other",
        "leaseId": "lease-other",
        "fencingEpoch": 2,
        "createdAt": "2000-01-01T00:00:00.000Z",
    }
    for field, value in tampered_fields.items():
        tampered = dict(metrics_artifact)
        tampered[field] = value
        with pytest.raises(ResearchBatchArtifactError):
            service.verify_artifact(tampered)

    reopened = _make_service(tmp_path, clock=clock)
    assert reopened.get_job(team_id=TEAM, job_id=job["jobId"])["status"] == "succeeded"
    assert reopened.verify_artifact(metrics_artifact) == metrics_artifact
    assert (
        reopened.read_artifact(
            team_id=TEAM, job_id=job["jobId"], artifact_id=report_artifact["artifactId"]
        )
        == report_payload
    )
    events = [
        item["event"]
        for item in reopened.get_job_history(team_id=TEAM, job_id=job["jobId"])
    ]
    assert events[0] == "job_created"
    assert "lease_claimed" in events
    assert events[-1] == "job_succeeded"


def test_publish_rejections_cleanup_and_db_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    service = _make_service(tmp_path, clock=clock)
    job = _create_job(service, expected_outputs=["out.bin"])
    _register(service, "worker-a")
    claimed = _claim(service, job["jobId"], "worker-a")
    base = {
        "team_id": TEAM,
        "job_id": job["jobId"],
        "worker_id": "worker-a",
        "lease_id": claimed["leaseId"],
        "fencing_epoch": 1,
        "kind": "out.bin",
    }

    with pytest.raises(ResearchBatchArtifactError, match="期望不符"):
        service.publish_artifact(**base, source=b"payload", expected_sha256="0" * 64)
    assert _files(service.artifact_store_dir) == []
    assert _files(service.staging_root) == []
    assert service.list_artifacts(team_id=TEAM, job_id=job["jobId"]) == []

    with pytest.raises(ResearchBatchValidationError, match="expected_sha256"):
        service.publish_artifact(**{**base, "expected_sha256": 123}, source=b"payload")
    assert _files(service.artifact_store_dir) == []

    with pytest.raises(ResearchBatchValidationError):
        service.publish_artifact(**{**base, "kind": "../escape"}, source=b"payload")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"payload")
    with pytest.raises(ResearchBatchArtifactError):
        service.publish_artifact(**base, source=outside)
    assert outside.exists()
    assert _files(service.artifact_store_dir) == []

    staged = service.prepare_staging_path(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-a",
        lease_id=claimed["leaseId"],
        fencing_epoch=1,
        filename="out.bin",
    )
    staged.write_bytes(b"abcdef")
    original_copy = service._copy_source_to_temp

    def truncate_then_copy(
        source_path: Path, temp_path: Path, *, expected_size: int
    ) -> tuple[str, int]:
        source_path.write_bytes(b"abc")
        return original_copy(source_path, temp_path, expected_size=expected_size)

    monkeypatch.setattr(service, "_copy_source_to_temp", truncate_then_copy)
    with pytest.raises(ResearchBatchArtifactError, match="截断|大小"):
        service.publish_artifact(**base, source=staged)
    assert not staged.exists()
    assert _files(service.artifact_store_dir) == []
    assert _files(service.staging_root) == []
    monkeypatch.undo()

    def fail_insert(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("simulated disk I/O failure")

    monkeypatch.setattr(service, "_insert_artifact_record", fail_insert)
    with pytest.raises(sqlite3.OperationalError):
        service.publish_artifact(**base, source=b"payload")
    assert service.list_artifacts(team_id=TEAM, job_id=job["jobId"]) == []
    assert _files(service.artifact_store_dir) == []
    assert _files(service.staging_root) == []
    monkeypatch.undo()

    published = service.publish_artifact(**base, source=b"payload")
    assert service.verify_artifact(published) == published
    stored_files = _files(service.artifact_store_dir)
    assert len(stored_files) == 1
    assert _files(service.staging_root) == []
    stored_files[0].write_bytes(b"corrupted")
    with pytest.raises(ResearchBatchArtifactError, match="哈希"):
        service.verify_artifact(published)
    with pytest.raises(ResearchBatchArtifactError, match="哈希"):
        service.read_artifact(
            team_id=TEAM,
            job_id=job["jobId"],
            artifact_id=published["artifactId"],
        )
    with pytest.raises(ResearchBatchArtifactError, match="哈希"):
        service.complete_job(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id="worker-a",
            lease_id=claimed["leaseId"],
            fencing_epoch=1,
        )
    assert service.get_job(team_id=TEAM, job_id=job["jobId"])["status"] == "running"


def test_concurrent_same_hash_registration_and_idempotent_publish(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    service = _make_service(tmp_path, clock=clock)
    first_job = _create_job(
        service, idempotency_key="hash-1", expected_outputs=["a.bin"]
    )
    second_job = _create_job(
        service, idempotency_key="hash-2", expected_outputs=["b.bin"]
    )
    _register(service, "worker-a", actor=EXECUTOR)
    _register(service, "worker-b", actor=OTHER_EXECUTOR)
    first_claim = _claim(service, first_job["jobId"], "worker-a")
    second_claim = _claim(service, second_job["jobId"], "worker-b")
    payload = b"same-content-across-two-jobs"
    expected_sha = hashlib.sha256(payload).hexdigest()
    barrier = threading.Barrier(2)

    def publish(
        job_id: str, worker_id: str, lease_id: str, kind: str
    ) -> dict[str, Any]:
        barrier.wait(timeout=5)
        return service.publish_artifact(
            team_id=TEAM,
            job_id=job_id,
            worker_id=worker_id,
            lease_id=lease_id,
            fencing_epoch=1,
            kind=kind,
            source=payload,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_future = executor.submit(
            publish, first_job["jobId"], "worker-a", first_claim["leaseId"], "a.bin"
        )
        second_future = executor.submit(
            publish, second_job["jobId"], "worker-b", second_claim["leaseId"], "b.bin"
        )
        first_artifact = first_future.result(timeout=5)
        second_artifact = second_future.result(timeout=5)

    assert first_artifact["sha256"] == expected_sha
    assert second_artifact["sha256"] == expected_sha
    assert first_artifact["artifactId"] != second_artifact["artifactId"]
    assert first_artifact["relativePath"] == second_artifact["relativePath"]
    stored_files = _files(service.artifact_store_dir)
    assert len(stored_files) == 1
    assert stored_files[0].read_bytes() == payload
    assert (
        service.read_artifact(
            team_id=TEAM,
            job_id=first_job["jobId"],
            artifact_id=first_artifact["artifactId"],
        )
        == payload
    )
    assert (
        service.read_artifact(
            team_id=TEAM,
            job_id=second_job["jobId"],
            artifact_id=second_artifact["artifactId"],
        )
        == payload
    )

    duplicate = service.publish_artifact(
        team_id=TEAM,
        job_id=first_job["jobId"],
        worker_id="worker-a",
        lease_id=first_claim["leaseId"],
        fencing_epoch=1,
        kind="a.bin",
        source=payload,
    )
    assert duplicate == first_artifact
    assert _files(service.staging_root) == []

    reopened = _make_service(tmp_path, clock=clock)
    assert reopened.verify_artifact(first_artifact) == first_artifact
    assert reopened.verify_artifact(second_artifact) == second_artifact
    assert (
        reopened.read_artifact(
            team_id=TEAM,
            job_id=first_job["jobId"],
            artifact_id=first_artifact["artifactId"],
        )
        == payload
    )
    assert (
        reopened.read_artifact(
            team_id=TEAM,
            job_id=second_job["jobId"],
            artifact_id=second_artifact["artifactId"],
        )
        == payload
    )
    assert len(_files(reopened.artifact_store_dir)) == 1

    first_completed = reopened.complete_job(
        team_id=TEAM,
        job_id=first_job["jobId"],
        worker_id="worker-a",
        lease_id=first_claim["leaseId"],
        fencing_epoch=1,
    )
    second_completed = reopened.complete_job(
        team_id=TEAM,
        job_id=second_job["jobId"],
        worker_id="worker-b",
        lease_id=second_claim["leaseId"],
        fencing_epoch=1,
    )
    assert first_completed["status"] == "succeeded"
    assert second_completed["status"] == "succeeded"
    assert reopened.get_artifact_manifest(team_id=TEAM, job_id=first_job["jobId"])[
        "artifacts"
    ] == [first_artifact]
    assert reopened.get_artifact_manifest(team_id=TEAM, job_id=second_job["jobId"])[
        "artifacts"
    ] == [second_artifact]


def test_explicit_ledger_reconcile_uses_only_public_api(tmp_path: Path) -> None:
    clock = FakeClock()
    ledger = PublicLedger(status="approved", revision=3)
    service = _make_service(tmp_path, clock=clock, ledger=ledger)
    job = _create_job(service, idempotency_key="ledger-sync-key")
    _register(service, "worker-a")
    claimed = _claim(service, job["jobId"], "worker-a")
    assert ledger.calls == [("get_experiment", TEAM, EXPERIMENT)]
    artifact = service.publish_artifact(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-a",
        lease_id=claimed["leaseId"],
        fencing_epoch=1,
        kind="metrics.json",
        source=b"{}",
    )
    service.complete_job(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-a",
        lease_id=claimed["leaseId"],
        fencing_epoch=1,
    )
    assert ledger.calls == [("get_experiment", TEAM, EXPERIMENT)]

    synced = service.reconcile_job_ledger(team_id=TEAM, job_id=job["jobId"])
    assert synced["ledgerSync"]["start"] == {
        "status": "synced",
        "eventId": "evt-start",
        "error": None,
    }
    assert synced["ledgerSync"]["submit"] == {
        "status": "synced",
        "eventId": "evt-submit",
        "error": None,
    }
    called = [call[0] for call in ledger.calls]
    assert called == [
        "get_experiment",
        "get_experiment",
        "start_experiment",
        "get_experiment",
        "submit_experiment_for_review",
    ]
    replayed = service.reconcile_job_ledger(team_id=TEAM, job_id=job["jobId"])
    assert replayed == synced
    assert [call[0] for call in ledger.calls] == called
    assert artifact["sha256"] == hashlib.sha256(b"{}").hexdigest()
    manifest = service.get_artifact_manifest(team_id=TEAM, job_id=job["jobId"])
    assert [item["artifactId"] for item in manifest["artifacts"]] == [
        artifact["artifactId"]
    ]
