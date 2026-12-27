"""R3 协调器的真实闭环、租约恢复、权限与跨库重试验收。"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from core.web.services import research_dawn_worker as worker
from core.web.services.research_batch_service import (
    ResearchBatchLeaseError,
    ResearchBatchService,
    ResearchBatchStorageError,
)
from core.web.services.research_dawn_worker import (
    SCHEMA as DAWN_FIXTURE_SCHEMA,
)
from core.web.services.research_dawn_worker import (
    DawnCpuFixtureArtifact,
    DawnCpuFixtureCancelled,
    DawnCpuFixtureRun,
    DawnCpuFixtureRunner,
    DawnCpuFixtureState,
    DawnCpuFixtureTimeout,
)
from core.web.services.research_ledger_service import (
    Actor,
    ResearchLedgerService,
    Role,
)
from core.web.services.research_r3_coordinator import (
    DAWN_LATEST_SNAPSHOT_KIND,
    DAWN_SESSION_KIND,
    ResearchR3Coordinator,
    ResearchR3Error,
    ResearchR3SyncError,
    ResearchR3ValidationError,
    make_dawn_cpu_fixture_config,
)
from core.web.services.research_r3_runtime import ResearchR3Runtime
from core.web.services.research_registry_service import (
    ResearchRegistryActiveVersionConflictError,
    ResearchRegistryError,
    ResearchRegistryNotFoundError,
    ResearchRegistryService,
)

TEAM = "team-r3-core"
MODEL = "dawn-core-fixture"
LEAD = Actor("lead-core", Role.RESEARCH_LEAD)
MENTOR = Actor("mentor-core", Role.RESEARCH_MENTOR)
EXECUTOR = Actor("executor-core", Role.EXECUTOR)
WORKER_ONE = Actor("worker-one", Role.EXECUTOR)
WORKER_TWO = Actor("worker-two", Role.EXECUTOR)
EVALUATOR = Actor("evaluator-core", Role.RESEARCH_ASSISTANT)
REVIEWER = Actor("reviewer-core", Role.INDEPENDENT_REVIEWER)


def _artifact(path: Path, workspace: Path) -> DawnCpuFixtureArtifact:
    data = path.read_bytes()
    return DawnCpuFixtureArtifact(
        path=path.relative_to(workspace).as_posix(),
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
    )


class DeterministicCpuRunner:
    """轻量确定 runner；仅用于不验证 Dawn 真运行器的协调器边界测试。"""

    def __init__(self, *, delay: float = 0.0, fail_with: Exception | None = None):
        self.delay = delay
        self.fail_with = fail_with

    def run(
        self,
        workspace: Path,
        instance_id: str,
        steps: int,
        timeout_seconds: float,
    ) -> DawnCpuFixtureRun:
        del timeout_seconds
        if self.delay:
            time.sleep(self.delay)
        if self.fail_with is not None:
            raise self.fail_with
        session = workspace / "session"
        snapshots = session / "snapshots"
        snapshots.mkdir(parents=True, exist_ok=True)
        database = session / "session.sqlite3"
        if database.exists():
            current = json.loads(database.read_text(encoding="utf-8"))
        else:
            current = {
                "revision": 0,
                "completed_reads": 0,
                "parameter_epoch": 0,
                "neural_state_sha256": hashlib.sha256(b"state-0").hexdigest(),
            }
        before = DawnCpuFixtureState(**current)
        new_revision = before.revision + steps
        new_completed = before.completed_reads + steps
        new_hash = hashlib.sha256(f"state-{new_revision}".encode()).hexdigest()
        after = DawnCpuFixtureState(
            revision=new_revision,
            neural_state_sha256=new_hash,
            parameter_epoch=before.parameter_epoch,
            completed_reads=new_completed,
        )
        database.write_text(
            json.dumps(
                {
                    "revision": after.revision,
                    "completed_reads": after.completed_reads,
                    "parameter_epoch": after.parameter_epoch,
                    "neural_state_sha256": after.neural_state_sha256,
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        snapshot = snapshots / f"{after.revision:08d}-fake.pt"
        snapshot.write_bytes(f"snapshot-{after.revision}".encode())
        artifacts = [_artifact(database, workspace), _artifact(snapshot, workspace)]
        artifacts.sort(key=lambda item: item.path)
        return DawnCpuFixtureRun(
            schema=DAWN_FIXTURE_SCHEMA,
            instance_id=instance_id,
            steps=steps,
            steps_executed=steps,
            real_ling=False,
            synthetic_fixture=True,
            fixture="deterministic-test",
            before=before,
            after=after,
            event_ids=tuple(
                f"event-{new_revision - steps + index}" for index in range(1, steps + 1)
            ),
            step_evidence=tuple(
                {"step": index, "revision": new_revision - steps + index}
                for index in range(1, steps + 1)
            ),
            artifacts=tuple(artifacts),
            runtime={"device": "cpu", "allow_gpu": False},
            elapsed_ms=max(1, int(self.delay * 1000)),
        )


def _services(tmp: Path, *, runner: Any = None):
    ledger = ResearchLedgerService(tmp / "ledger.sqlite3")
    project = ledger.create_project(
        team_id=TEAM,
        actor=LEAD,
        idempotency_key="project",
        title="R3 core",
        research_direction="Dawn",
        expected_revision=0,
    )
    round_record = ledger.create_round(
        team_id=TEAM,
        project_id=project["aggregateId"],
        actor=LEAD,
        idempotency_key="round",
        title="R3 round",
        objective="closed loop",
        expected_revision=0,
    )
    round_id = round_record["aggregateId"]
    ledger.approve_round(
        team_id=TEAM,
        round_id=round_id,
        actor=LEAD,
        idempotency_key="approve-round",
        expected_revision=1,
    )
    experiment = ledger.propose_experiment(
        team_id=TEAM,
        round_id=round_id,
        actor=MENTOR,
        idempotency_key="experiment",
        title="Dawn fixture",
        spec={"hypothesis": "state persists across fixed steps"},
        expected_revision=0,
    )
    experiment_id = experiment["aggregateId"]
    ledger.approve_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key="approve-experiment",
        expected_revision=1,
    )
    ledger.start_round(
        team_id=TEAM,
        round_id=round_id,
        actor=EXECUTOR,
        idempotency_key="start-round",
        expected_revision=2,
    )
    approved = ledger.get_experiment(team_id=TEAM, experiment_id=experiment_id)
    artifacts = tmp / "artifacts"
    batch = ResearchBatchService(
        tmp / "batch.sqlite3",
        artifacts,
        tmp / "staging",
        ledger=ledger,
        busy_timeout_ms=5000,
    )
    registry = ResearchRegistryService(
        tmp / "registry.sqlite3", artifact_store_dir=artifacts, ledger=ledger
    )
    workspace_root = tmp / "work"
    selected_runner = runner if runner is not None else DeterministicCpuRunner()
    coordinator = ResearchR3Coordinator(
        ledger=ledger,
        batch=batch,
        registry=registry,
        runner=selected_runner,
        workspace_root=workspace_root,
    )
    return {
        "ledger": ledger,
        "batch": batch,
        "registry": registry,
        "coordinator": coordinator,
        "runner": selected_runner,
        "tmp": tmp,
        "experiment_id": experiment_id,
        "round_id": round_id,
        "experiment": approved,
    }


def _config(*, total_steps: int = 2, chunk_steps: int = 2) -> dict[str, Any]:
    return {
        "dawnCpuFixture": make_dawn_cpu_fixture_config(
            instance_id="r3-core-fixture",
            total_steps=total_steps,
            chunk_steps=chunk_steps,
            timeout_seconds=30.0,
        )
    }


def _outputs() -> list[dict[str, Any]]:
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


def _create_job(harness: dict[str, Any], operation_id: str, *, total_steps: int = 2) -> dict[str, Any]:
    return harness["coordinator"].create_training_job(
        team_id=TEAM,
        operation_id=operation_id,
        actor=EXECUTOR,
        experiment_id=harness["experiment_id"],
        round_id=harness["round_id"],
        expected_experiment_revision=int(harness["experiment"]["revision"]),
        code_commit="abc1234",
        entrypoint={"module": "core.web.services.research_dawn_worker"},
        environment_fingerprint={"python": "3.12", "cpu": True},
        training_config=_config(total_steps=total_steps),
        data_version="fixture-v1",
        base_checkpoint_hash="0" * 64,
        seed=7,
        resource_budget={"cpuOnly": True},
        expected_outputs=_outputs(),
        failure_criteria={"maxElapsedSeconds": 30},
    )


def _register_and_claim(
    harness: dict[str, Any],
    job_id: str,
    *,
    worker_id: str = "worker-1",
    actor: Actor = WORKER_ONE,
    lease_ttl_ms: int = 30_000,
) -> dict[str, Any]:
    harness["coordinator"].register_worker(
        team_id=TEAM,
        worker_id=worker_id,
        actor=actor,
        capabilities=["cpu"],
        lease_ttl_ms=lease_ttl_ms,
    )
    return harness["coordinator"].claim_job(
        team_id=TEAM, job_id=job_id, worker_id=worker_id
    )


def _candidate(
    harness: dict[str, Any],
    *,
    operation_id: str,
    job: dict[str, Any],
    lease: dict[str, Any],
    worker_id: str = "worker-1",
) -> dict[str, Any]:
    return harness["coordinator"].create_candidate_from_job(
        team_id=TEAM,
        operation_id=operation_id,
        actor=EXECUTOR,
        model_id=MODEL,
        job_id=job["jobId"],
        round_id=harness["round_id"],
        expected_job_spec_sha256=job["specHash"],
        expected_training_config=_config(),
        worker_id=worker_id,
        lease_id=lease["leaseId"],
        fencing_epoch=lease["fencingEpoch"],
        architecture={"kind": "ctm-fixture"},
        environment={"python": "3.12"},
        tokenizer={"vocab": 32000},
        state_shape={"d": 64},
    )


def _report_artifact(tmp: Path) -> dict[str, Any]:
    path = tmp / "artifacts" / "reports" / "evaluation.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = b'{"score":1.0,"passed":true}'
    path.write_bytes(data)
    return {
        "type": "evaluation",
        "kind": "report",
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "path": "reports/evaluation.json",
    }


def _evaluate_review_decide(
    harness: dict[str, Any], candidate_id: str, operation_id: str
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    descriptor = _report_artifact(harness["tmp"])
    report = harness["coordinator"].record_evaluation_report(
        team_id=TEAM,
        operation_id=operation_id,
        actor=EVALUATOR,
        version_id=candidate_id,
        config_sha256="1" * 64,
        dataset_sha256="2" * 64,
        report_artifacts=descriptor,
        summary="fixture evaluation",
    )
    review = harness["coordinator"].submit_independent_review(
        team_id=TEAM,
        operation_id=operation_id,
        actor=REVIEWER,
        version_id=candidate_id,
        evaluation_report_id=report["reportId"],
        verdict="passed",
        evidence_artifacts=descriptor,
        summary="fixture passed",
    )
    decision = harness["coordinator"].record_promotion_decision(
        team_id=TEAM,
        operation_id=operation_id,
        actor=LEAD,
        version_id=candidate_id,
        review_id=review["reviewId"],
        decision="approved",
        reason="meets fixture gate",
    )
    return report, review, decision


def test_real_dawn_cpu_fixture_closed_loop_and_reopen(tmp_path: Path) -> None:
    dawn_root = Path(
        __import__("os").environ.get("VIBELUTION_DAWN_ROOT")
        or (Path.home() / "Desktop" / "Dawn")
    )
    dawn_python = Path(
        __import__("os").environ.get("VIBELUTION_DAWN_PYTHON")
        or (dawn_root / ".venv-dawn" / "Scripts" / "python.exe")
    )
    if not dawn_python.is_file():
        pytest.skip("local Dawn CPU fixture environment is unavailable")
    runner = DawnCpuFixtureRunner(
        dawn_root=dawn_root,
        python_executable=dawn_python,
        workspace_root=tmp_path / "work",
    )
    harness = _services(tmp_path, runner=runner)
    coordinator = harness["coordinator"]
    operation = "real-op"
    coordinator.register_model(
        team_id=TEAM,
        operation_id=operation,
        actor=LEAD,
        model_id=MODEL,
        name="Dawn real fixture",
    )
    job = coordinator.create_training_job(
        team_id=TEAM,
        operation_id=operation,
        actor=EXECUTOR,
        experiment_id=harness["experiment_id"],
        round_id=harness["round_id"],
        expected_experiment_revision=int(harness["experiment"]["revision"]),
        code_commit="abc1234",
        entrypoint={"module": "core.web.services.research_dawn_worker"},
        environment_fingerprint={"python": "3.12", "cpu": True},
        training_config=_config(total_steps=3, chunk_steps=2),
        data_version="fixture-v1",
        base_checkpoint_hash="0" * 64,
        seed=7,
        resource_budget={"cpuOnly": True},
        expected_outputs=_outputs(),
        failure_criteria={"maxElapsedSeconds": 120},
    )
    lease = _register_and_claim(harness, job["jobId"])
    receipt = coordinator.execute_dawn_fixture(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-1",
        lease_id=lease["leaseId"],
        fencing_epoch=lease["fencingEpoch"],
    )
    assert receipt["job"]["status"] == "succeeded"
    evidence = receipt["trainingEvidence"]
    assert evidence["totalSteps"] == 3
    assert evidence["completedReads"] == 3
    assert evidence["initial"]["revision"] == 0
    assert evidence["final"]["completedReads"] == 3
    attempts = evidence["attempts"]
    assert [item["chunkIndex"] for item in attempts] == [1, 2]
    assert [item["steps"] for item in attempts] == [2, 1]
    for previous, current in itertools.pairwise(attempts):
        assert current["before"] == previous["after"]
    kinds = {item["kind"] for item in receipt["manifest"]["artifacts"]}
    assert {DAWN_SESSION_KIND, DAWN_LATEST_SNAPSHOT_KIND} <= kinds
    assert "r3c/training-evidence/00000001/0001" in kinds
    assert "r3c/training-evidence/00000001/0002" in kinds
    for artifact in harness["batch"].list_artifacts(team_id=TEAM, job_id=job["jobId"]):
        harness["batch"].verify_artifact(artifact)

    candidate = coordinator.create_candidate_from_job(
        team_id=TEAM,
        operation_id=operation,
        actor=EXECUTOR,
        model_id=MODEL,
        job_id=job["jobId"],
        round_id=harness["round_id"],
        expected_job_spec_sha256=job["specHash"],
        expected_training_config=_config(total_steps=3, chunk_steps=2),
        worker_id="worker-1",
        lease_id=lease["leaseId"],
        fencing_epoch=lease["fencingEpoch"],
        architecture={"kind": "ctm-fixture"},
        environment={"python": "3.12"},
        tokenizer={"vocab": 32000},
        state_shape={"d": 64},
    )
    assert candidate["environment"]["trainingRun"]["final"] == evidence["final"]
    report, review, decision = _evaluate_review_decide(
        harness, candidate["versionId"], operation
    )
    promoted = coordinator.promote_candidate(
        team_id=TEAM,
        operation_id=operation,
        actor=LEAD,
        model_id=MODEL,
        version_id=candidate["versionId"],
        expected_active_version_id=None,
    )
    assert promoted["activeVersionId"] == candidate["versionId"]
    synced = coordinator.sync_operation_to_ledger(
        team_id=TEAM,
        operation_id=operation,
        complete_round=True,
        job_id=job["jobId"],
    )
    assert synced["job"]["ledgerSync"]["start"]["status"] == "synced"
    assert synced["job"]["ledgerSync"]["submit"]["status"] == "synced"
    assert synced["experiment"]["status"] == "accepted"
    assert synced["round"]["status"] == "completed"
    assert report["reportId"] == synced["evaluationReport"]["reportId"]
    assert review["reviewId"] == synced["independentReview"]["reviewId"]
    assert decision["decisionId"] == synced["promotionDecision"]["decisionId"]

    reopened_ledger = ResearchLedgerService(tmp_path / "ledger.sqlite3")
    reopened_batch = ResearchBatchService(
        tmp_path / "batch.sqlite3",
        tmp_path / "artifacts",
        tmp_path / "staging",
        ledger=reopened_ledger,
        busy_timeout_ms=5000,
    )
    reopened_registry = ResearchRegistryService(
        tmp_path / "registry.sqlite3",
        artifact_store_dir=tmp_path / "artifacts",
        ledger=reopened_ledger,
    )
    reopened = ResearchR3Coordinator(
        ledger=reopened_ledger,
        batch=reopened_batch,
        registry=reopened_registry,
        runner=runner,
        workspace_root=tmp_path / "work",
    )
    described = reopened.describe_operation(team_id=TEAM, operation_id=operation)
    assert described["job"]["jobId"] == job["jobId"]
    assert described["candidate"]["status"] == "active"
    assert described["promotionDecision"]["decisionId"] == decision["decisionId"]
    assert (
        reopened_registry.get_active_version(team_id=TEAM, model_id=MODEL)["versionId"]
        == candidate["versionId"]
    )


def test_execution_renews_short_lease_and_reclaimed_epoch_is_fenced(
    tmp_path: Path,
) -> None:
    slow = DeterministicCpuRunner(delay=0.22)
    harness = _services(tmp_path / "renew", runner=slow)
    job = _create_job(harness, "renew-op")
    lease = _register_and_claim(harness, job["jobId"], lease_ttl_ms=120)
    started = time.monotonic()
    receipt = harness["coordinator"].execute_dawn_fixture(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-1",
        lease_id=lease["leaseId"],
        fencing_epoch=lease["fencingEpoch"],
    )
    assert time.monotonic() - started >= 0.22
    assert receipt["job"]["status"] == "succeeded"

    reclaimed = _services(tmp_path / "reclaim")
    job2 = _create_job(reclaimed, "reclaim-op")
    old_lease = _register_and_claim(
        reclaimed,
        job2["jobId"],
        worker_id="worker-1",
        actor=WORKER_ONE,
        lease_ttl_ms=60,
    )
    time.sleep(0.1)
    reclaimed["coordinator"].register_worker(
        team_id=TEAM,
        worker_id="worker-2",
        actor=WORKER_TWO,
        capabilities=["cpu"],
        lease_ttl_ms=30_000,
    )
    new_lease = reclaimed["coordinator"].claim_job(
        team_id=TEAM, job_id=job2["jobId"], worker_id="worker-2"
    )
    assert new_lease["fencingEpoch"] > old_lease["fencingEpoch"]
    with pytest.raises(ResearchBatchLeaseError):
        reclaimed["coordinator"].heartbeat(
            team_id=TEAM,
            job_id=job2["jobId"],
            worker_id="worker-1",
            lease_id=old_lease["leaseId"],
            fencing_epoch=old_lease["fencingEpoch"],
        )
    with pytest.raises(ResearchBatchLeaseError):
        reclaimed["coordinator"].run_dawn_chunk(
            team_id=TEAM,
            job_id=job2["jobId"],
            worker_id="worker-1",
            lease_id=old_lease["leaseId"],
            fencing_epoch=old_lease["fencingEpoch"],
        )
    with pytest.raises(ResearchBatchLeaseError):
        reclaimed["coordinator"].complete_dawn_job(
            team_id=TEAM,
            job_id=job2["jobId"],
            worker_id="worker-1",
            lease_id=old_lease["leaseId"],
            fencing_epoch=old_lease["fencingEpoch"],
        )
    with pytest.raises(ResearchBatchLeaseError):
        reclaimed["coordinator"].fail_job(
            team_id=TEAM,
            job_id=job2["jobId"],
            worker_id="worker-1",
            lease_id=old_lease["leaseId"],
            fencing_epoch=old_lease["fencingEpoch"],
            failure_code="late",
            failure_reason="stale worker",
        )
    completed = reclaimed["coordinator"].execute_dawn_fixture(
        team_id=TEAM,
        job_id=job2["jobId"],
        worker_id="worker-2",
        lease_id=new_lease["leaseId"],
        fencing_epoch=new_lease["fencingEpoch"],
    )
    assert completed["job"]["status"] == "succeeded"
    assert completed["job"]["workerId"] == "worker-2"
    records = completed["trainingEvidence"]["attempts"]
    assert records[0]["fencingEpoch"] == new_lease["fencingEpoch"]


def test_timeout_cancel_tamper_and_illegal_kind_block_candidate(tmp_path: Path) -> None:
    timed = _services(
        tmp_path / "timeout",
        runner=DeterministicCpuRunner(
            fail_with=DawnCpuFixtureTimeout("forced timeout")
        ),
    )
    job = _create_job(timed, "timeout-op")
    lease = _register_and_claim(timed, job["jobId"])
    with pytest.raises(DawnCpuFixtureTimeout):
        timed["coordinator"].execute_dawn_fixture(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id="worker-1",
            lease_id=lease["leaseId"],
            fencing_epoch=lease["fencingEpoch"],
        )
    assert (
        timed["batch"].get_job(team_id=TEAM, job_id=job["jobId"])["status"] == "failed"
    )
    with pytest.raises(ResearchR3ValidationError) as failed_create:
        _candidate(timed, operation_id="timeout-op", job=job, lease=lease)
    assert failed_create.value.reason == "job_not_succeeded"

    cancelled = _services(tmp_path / "cancel")
    job2 = _create_job(cancelled, "cancel-op")
    lease2 = _register_and_claim(cancelled, job2["jobId"])
    cancelled["coordinator"].cancel_job(
        team_id=TEAM, job_id=job2["jobId"], actor=LEAD, reason="test cancel"
    )
    with pytest.raises(ResearchBatchLeaseError):
        cancelled["coordinator"].execute_dawn_fixture(
            team_id=TEAM,
            job_id=job2["jobId"],
            worker_id="worker-1",
            lease_id=lease2["leaseId"],
            fencing_epoch=lease2["fencingEpoch"],
        )
    with pytest.raises(ResearchRegistryNotFoundError):
        cancelled["registry"].get_active_version(team_id=TEAM, model_id=MODEL)

    good = _services(tmp_path / "good")
    good["coordinator"].register_model(
        team_id=TEAM,
        operation_id="good-op",
        actor=LEAD,
        model_id=MODEL,
        name="good",
    )
    job3 = _create_job(good, "good-op")
    lease3 = _register_and_claim(good, job3["jobId"])
    good["coordinator"].execute_dawn_fixture(
        team_id=TEAM,
        job_id=job3["jobId"],
        worker_id="worker-1",
        lease_id=lease3["leaseId"],
        fencing_epoch=lease3["fencingEpoch"],
    )
    with pytest.raises(ResearchR3ValidationError) as bad_hash:
        good["coordinator"].create_candidate_from_job(
            team_id=TEAM,
            operation_id="good-op",
            actor=EXECUTOR,
            model_id=MODEL,
            job_id=job3["jobId"],
            round_id=good["round_id"],
            expected_job_spec_sha256="f" * 64,
            expected_training_config=_config(),
            worker_id="worker-1",
            lease_id=lease3["leaseId"],
            fencing_epoch=lease3["fencingEpoch"],
            architecture={},
            environment={},
            tokenizer={},
            state_shape={},
        )
    assert bad_hash.value.reason == "spec_hash_mismatch"
    with pytest.raises(ResearchR3ValidationError) as bad_config:
        good["coordinator"].create_candidate_from_job(
            team_id=TEAM,
            operation_id="good-op",
            actor=EXECUTOR,
            model_id=MODEL,
            job_id=job3["jobId"],
            round_id=good["round_id"],
            expected_job_spec_sha256=job3["specHash"],
            expected_training_config={
                "dawnCpuFixture": _config()["dawnCpuFixture"],
                "extra": 1,
            },
            worker_id="worker-1",
            lease_id=lease3["leaseId"],
            fencing_epoch=lease3["fencingEpoch"],
            architecture={},
            environment={},
            tokenizer={},
            state_shape={},
        )
    assert bad_config.value.reason == "training_config_mismatch"
    artifact = good["batch"].list_artifacts(team_id=TEAM, job_id=job3["jobId"])[0]
    content_path = good["batch"].artifact_store_dir / artifact["relativePath"]
    content_path.write_bytes(b"tampered")
    with pytest.raises(ResearchR3ValidationError) as tampered:
        _candidate(good, operation_id="good-op", job=job3, lease=lease3)
    assert tampered.value.reason == "artifact_invalid"
    assert good["registry"].get_active_version(team_id=TEAM, model_id=MODEL) is None

    rogue = _services(tmp_path / "rogue")
    job4 = _create_job(rogue, "rogue-op")
    lease4 = _register_and_claim(rogue, job4["jobId"])
    rogue["batch"].publish_artifact(
        team_id=TEAM,
        job_id=job4["jobId"],
        worker_id="worker-1",
        lease_id=lease4["leaseId"],
        fencing_epoch=lease4["fencingEpoch"],
        kind="rogue/unexpected",
        source=b"rogue",
    )
    with pytest.raises(ResearchR3Error) as illegal_kind:
        rogue["coordinator"].execute_dawn_fixture(
            team_id=TEAM,
            job_id=job4["jobId"],
            worker_id="worker-1",
            lease_id=lease4["leaseId"],
            fencing_epoch=lease4["fencingEpoch"],
        )
    assert getattr(illegal_kind.value, "reason", None) == "artifact_kind_unexpected"
    with pytest.raises(ResearchR3ValidationError) as bad_top_level:
        good["coordinator"].create_training_job(
            team_id=TEAM,
            operation_id="extra-config-op",
            actor=EXECUTOR,
            experiment_id=good["experiment_id"],
            round_id=good["round_id"],
            expected_experiment_revision=int(good["experiment"]["revision"]),
            code_commit="abc1234",
            entrypoint="train",
            environment_fingerprint="cpu",
            training_config={**_config(), "optimizer": {"lr": 0.1}},
            data_version="fixture-v1",
            base_checkpoint_hash="0" * 64,
            seed=7,
            resource_budget={"cpuOnly": True},
            expected_outputs=_outputs(),
            failure_criteria={"maxElapsedSeconds": 30},
        )
    assert bad_top_level.value.reason == "invalid_dawn_config"


def test_independence_rejection_and_concurrent_promotion(tmp_path: Path) -> None:
    rejected = _services(tmp_path / "reject")
    rejected["coordinator"].register_model(
        team_id=TEAM,
        operation_id="reject-op",
        actor=LEAD,
        model_id=MODEL,
        name="reject",
    )
    job = _create_job(rejected, "reject-op")
    lease = _register_and_claim(rejected, job["jobId"])
    rejected["coordinator"].execute_dawn_fixture(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-1",
        lease_id=lease["leaseId"],
        fencing_epoch=lease["fencingEpoch"],
    )
    candidate = _candidate(rejected, operation_id="reject-op", job=job, lease=lease)
    descriptor = _report_artifact(rejected["tmp"])
    with pytest.raises(ResearchRegistryError):
        rejected["coordinator"].record_evaluation_report(
            team_id=TEAM,
            operation_id="reject-op",
            actor=EXECUTOR,
            version_id=candidate["versionId"],
            config_sha256="1" * 64,
            dataset_sha256="2" * 64,
            report_artifacts=descriptor,
        )
    report = rejected["coordinator"].record_evaluation_report(
        team_id=TEAM,
        operation_id="reject-op",
        actor=EVALUATOR,
        version_id=candidate["versionId"],
        config_sha256="1" * 64,
        dataset_sha256="2" * 64,
        report_artifacts=descriptor,
    )
    with pytest.raises(ResearchRegistryError):
        rejected["coordinator"].submit_independent_review(
            team_id=TEAM,
            operation_id="reject-op",
            actor=Actor(EVALUATOR.actor_id, Role.INDEPENDENT_REVIEWER),
            version_id=candidate["versionId"],
            evaluation_report_id=report["reportId"],
            verdict="passed",
            evidence_artifacts=descriptor,
        )
    review = rejected["coordinator"].submit_independent_review(
        team_id=TEAM,
        operation_id="reject-op",
        actor=REVIEWER,
        version_id=candidate["versionId"],
        evaluation_report_id=report["reportId"],
        verdict="rejected",
        evidence_artifacts=descriptor,
        summary="insufficient evidence",
    )
    with pytest.raises(ResearchRegistryError):
        rejected["coordinator"].record_promotion_decision(
            team_id=TEAM,
            operation_id="reject-op",
            actor=LEAD,
            version_id=candidate["versionId"],
            review_id=review["reviewId"],
            decision="approved",
        )
    with pytest.raises(ResearchRegistryError):
        rejected["coordinator"].promote_candidate(
            team_id=TEAM,
            operation_id="reject-op",
            actor=LEAD,
            model_id=MODEL,
            version_id=candidate["versionId"],
            expected_active_version_id=None,
        )
    assert rejected["registry"].get_active_version(team_id=TEAM, model_id=MODEL) is None
    rejected["coordinator"].record_promotion_decision(
        team_id=TEAM,
        operation_id="reject-op",
        actor=LEAD,
        version_id=candidate["versionId"],
        review_id=review["reviewId"],
        decision="rejected",
        reason="review veto",
    )
    synced = rejected["coordinator"].sync_operation_to_ledger(
        team_id=TEAM, operation_id="reject-op", complete_round=True
    )
    assert synced["experiment"]["status"] == "rejected"
    assert synced["round"]["status"] == "completed"
    assert rejected["registry"].get_active_version(team_id=TEAM, model_id=MODEL) is None

    race = _services(tmp_path / "race")
    race["coordinator"].register_model(
        team_id=TEAM,
        operation_id="race-a",
        actor=LEAD,
        model_id=MODEL,
        name="race",
    )
    candidates: list[str] = []
    for operation in ("race-a", "race-b"):
        job_i = _create_job(race, operation)
        lease_i = _register_and_claim(race, job_i["jobId"])
        race["coordinator"].execute_dawn_fixture(
            team_id=TEAM,
            job_id=job_i["jobId"],
            worker_id="worker-1",
            lease_id=lease_i["leaseId"],
            fencing_epoch=lease_i["fencingEpoch"],
        )
        candidate_i = _candidate(race, operation_id=operation, job=job_i, lease=lease_i)
        _evaluate_review_decide(race, candidate_i["versionId"], operation)
        candidates.append(candidate_i["versionId"])
    outcomes: list[str] = []
    lock = threading.Lock()

    def promote(version_id: str) -> None:
        try:
            race["coordinator"].promote_candidate(
                team_id=TEAM,
                operation_id="race-a" if version_id == candidates[0] else "race-b",
                actor=LEAD,
                model_id=MODEL,
                version_id=version_id,
                expected_active_version_id=None,
            )
            result = f"ok:{version_id}"
        except ResearchRegistryActiveVersionConflictError:
            result = f"conflict:{version_id}"
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=promote, args=(item,)) for item in candidates]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert len(outcomes) == 2
    assert len([item for item in outcomes if item.startswith("ok:")]) == 1
    active = race["registry"].get_active_version(team_id=TEAM, model_id=MODEL)
    assert active is not None and active["versionId"] in candidates


def test_r1_sync_failure_retries_converge_without_duplicate_events(
    tmp_path: Path,
) -> None:
    harness = _services(tmp_path)
    harness["coordinator"].register_model(
        team_id=TEAM,
        operation_id="sync-op",
        actor=LEAD,
        model_id=MODEL,
        name="sync",
    )
    job = _create_job(harness, "sync-op")
    lease = _register_and_claim(harness, job["jobId"])
    harness["coordinator"].execute_dawn_fixture(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-1",
        lease_id=lease["leaseId"],
        fencing_epoch=lease["fencingEpoch"],
    )
    candidate = _candidate(harness, operation_id="sync-op", job=job, lease=lease)
    _evaluate_review_decide(harness, candidate["versionId"], "sync-op")
    harness["coordinator"].promote_candidate(
        team_id=TEAM,
        operation_id="sync-op",
        actor=LEAD,
        model_id=MODEL,
        version_id=candidate["versionId"],
        expected_active_version_id=None,
    )
    ledger = harness["ledger"]
    failures = [
        ("start_experiment", "job_ledger_sync_failed"),
        ("submit_experiment_for_review", "job_ledger_sync_failed"),
        ("review_experiment", "ledger_review_sync_failed"),
        ("decide_experiment", "ledger_decision_sync_failed"),
        ("submit_round_for_review", "ledger_round_sync_failed"),
        ("complete_round", "ledger_round_sync_failed"),
    ]
    for method_name, reason in failures:
        with patch.object(ledger, method_name, side_effect=RuntimeError("injected")):
            with pytest.raises(ResearchR3SyncError) as raised:
                harness["coordinator"].sync_operation_to_ledger(
                    team_id=TEAM, operation_id="sync-op", complete_round=True
                )
            assert raised.value.reason == reason
    final = harness["coordinator"].sync_operation_to_ledger(
        team_id=TEAM, operation_id="sync-op", complete_round=True
    )
    assert final["job"]["ledgerSync"]["start"]["status"] == "synced"
    assert final["job"]["ledgerSync"]["submit"]["status"] == "synced"
    assert final["experiment"]["status"] == "accepted"
    assert final["round"]["status"] == "completed"
    before_retry = (
        final["experiment"]["revision"],
        final["round"]["revision"],
        len(job_events(ledger)),
    )
    again = harness["coordinator"].sync_operation_to_ledger(
        team_id=TEAM, operation_id="sync-op", complete_round=True
    )
    assert (
        again["experiment"]["revision"],
        again["round"]["revision"],
        len(job_events(ledger)),
    ) == before_retry


def job_events(ledger: ResearchLedgerService) -> list[dict[str, Any]]:
    return ledger.list_events(team_id=TEAM, limit=500)


def test_publish_failure_rolls_back_workspace_and_retry_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _services(tmp_path)
    job = _create_job(harness, "publish-fail-op")
    lease = _register_and_claim(harness, job["jobId"])
    batch = harness["batch"]
    original_publish = batch.publish_artifact

    def fail_publish(**_kwargs: Any) -> dict[str, Any]:
        raise ResearchBatchStorageError("simulated artifact store outage")

    monkeypatch.setattr(batch, "publish_artifact", fail_publish)
    with pytest.raises(ResearchBatchStorageError):
        harness["coordinator"].execute_dawn_fixture(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id="worker-1",
            lease_id=lease["leaseId"],
            fencing_epoch=lease["fencingEpoch"],
        )
    workspace = tmp_path / "work" / job["jobId"]
    recovery = tmp_path / "work" / ".r3-coordinator" / job["jobId"]
    assert not workspace.exists()
    assert not (recovery / "pending.json").exists()
    assert not (recovery / "backup").exists()
    assert batch.get_job(team_id=TEAM, job_id=job["jobId"])["status"] == "running"
    assert batch.list_artifacts(team_id=TEAM, job_id=job["jobId"]) == []

    monkeypatch.setattr(batch, "publish_artifact", original_publish)
    receipt = harness["coordinator"].execute_dawn_fixture(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-1",
        lease_id=lease["leaseId"],
        fencing_epoch=lease["fencingEpoch"],
    )
    assert receipt["job"]["status"] == "succeeded"
    assert receipt["trainingEvidence"]["completedReads"] == 2
    assert len(receipt["trainingEvidence"]["attempts"]) == 1


def test_heartbeat_loss_cancels_runner_rolls_back_and_retry_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class CancelAwareRunner:
        def __init__(self) -> None:
            self.calls = 0
            self.cancelled = threading.Event()

        def run(
            self,
            workspace: Path,
            instance_id: str,
            steps: int,
            timeout_seconds: float,
            *,
            cancel_event: threading.Event | None = None,
        ) -> DawnCpuFixtureRun:
            self.calls += 1
            if self.calls == 1:
                session = workspace / "session"
                session.mkdir(parents=True, exist_ok=True)
                (session / "session.sqlite3").write_text(
                    '{"revision":1}', encoding="utf-8"
                )
                assert cancel_event is not None
                if cancel_event.wait(timeout=5.0):
                    self.cancelled.set()
                    raise DawnCpuFixtureCancelled("simulated lease cancellation")
                raise DawnCpuFixtureTimeout("cancel event was never delivered")
            return DeterministicCpuRunner().run(
                workspace, instance_id, steps, timeout_seconds
            )

    runner = CancelAwareRunner()
    harness = _services(tmp_path, runner=runner)
    job = _create_job(harness, "heartbeat-loss-op")
    lease = _register_and_claim(harness, job["jobId"], lease_ttl_ms=3000)
    batch = harness["batch"]
    original_heartbeat = batch.heartbeat
    heartbeat_calls = 0

    def heartbeat(**kwargs: Any) -> dict[str, Any]:
        nonlocal heartbeat_calls
        heartbeat_calls += 1
        if heartbeat_calls >= 2:
            raise ResearchBatchLeaseError(
                "simulated lease expiry",
                reason="lease_expired",
                job_id=job["jobId"],
                fencing_epoch=lease["fencingEpoch"],
                current_epoch=lease["fencingEpoch"],
            )
        return original_heartbeat(**kwargs)

    monkeypatch.setattr(batch, "heartbeat", heartbeat)
    with pytest.raises(ResearchBatchLeaseError):
        harness["coordinator"].execute_dawn_fixture(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id="worker-1",
            lease_id=lease["leaseId"],
            fencing_epoch=lease["fencingEpoch"],
        )
    assert runner.calls == 1
    assert runner.cancelled.is_set()
    assert not (tmp_path / "work" / job["jobId"]).exists()
    recovery = tmp_path / "work" / ".r3-coordinator" / job["jobId"]
    assert not (recovery / "pending.json").exists()
    assert not (recovery / "backup").exists()

    monkeypatch.setattr(batch, "heartbeat", original_heartbeat)
    receipt = harness["coordinator"].execute_dawn_fixture(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-1",
        lease_id=lease["leaseId"],
        fencing_epoch=lease["fencingEpoch"],
    )
    assert runner.calls == 2
    assert receipt["job"]["status"] == "succeeded"
    assert receipt["trainingEvidence"]["completedReads"] == 2


def test_parent_crash_recovery_before_and_after_evidence_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _services(tmp_path)
    coordinator = harness["coordinator"]
    job = coordinator.create_training_job(
        team_id=TEAM,
        operation_id="crash-op",
        actor=EXECUTOR,
        experiment_id=harness["experiment_id"],
        round_id=harness["round_id"],
        expected_experiment_revision=int(harness["experiment"]["revision"]),
        code_commit="abc1234",
        entrypoint={"module": "core.web.services.research_dawn_worker"},
        environment_fingerprint={"python": "3.12", "cpu": True},
        training_config=_config(total_steps=5, chunk_steps=2),
        data_version="fixture-v1",
        base_checkpoint_hash="0" * 64,
        seed=7,
        resource_budget={"cpuOnly": True},
        expected_outputs=_outputs(),
        failure_criteria={"maxElapsedSeconds": 30},
    )
    lease = _register_and_claim(harness, job["jobId"])
    job_id = job["jobId"]
    workspace_root = tmp_path / "work"
    workspace = workspace_root / job_id
    recovery = workspace_root / ".r3-coordinator" / job_id

    first = coordinator.run_dawn_chunk(
        team_id=TEAM,
        job_id=job_id,
        worker_id="worker-1",
        lease_id=lease["leaseId"],
        fencing_epoch=lease["fencingEpoch"],
        chunk_index=1,
    )
    assert first["evidence"]["dawn"]["after"]["completed_reads"] == 2

    # Simulate a parent that dies after the child advanced the workspace but
    # before it published chunk-2 evidence.  Recovery must restore chunk 1's
    # committed state and rerun chunk 2 rather than accepting partial results.
    coordinator._begin_workspace_transaction(
        workspace_root=workspace_root,
        job_id=job_id,
        workspace=workspace,
        chunk_index=2,
        completed_before=2,
    )
    orphan = harness["runner"].run(workspace, "r3-core-fixture", 2, 30.0)
    assert orphan.after.completed_reads == 4
    assert (recovery / "pending.json").is_file()
    assert (recovery / "backup").is_dir()

    second = coordinator.run_dawn_chunk(
        team_id=TEAM,
        job_id=job_id,
        worker_id="worker-1",
        lease_id=lease["leaseId"],
        fencing_epoch=lease["fencingEpoch"],
        chunk_index=2,
    )
    assert second["reused"] is False
    assert second["evidence"]["dawn"]["before"]["completed_reads"] == 2
    assert second["evidence"]["dawn"]["after"]["completed_reads"] == 4
    assert not (recovery / "pending.json").exists()
    assert not (recovery / "backup").exists()

    # Simulate a crash after chunk-3 evidence was durably published but before
    # backup cleanup.  The next call must keep the post-chunk workspace, verify
    # it against the published evidence and finish cleanup.
    original_finish = coordinator._finish_workspace_transaction
    monkeypatch.setattr(
        coordinator,
        "_finish_workspace_transaction",
        lambda *_args, **_kwargs: None,
    )
    third = coordinator.run_dawn_chunk(
        team_id=TEAM,
        job_id=job_id,
        worker_id="worker-1",
        lease_id=lease["leaseId"],
        fencing_epoch=lease["fencingEpoch"],
        chunk_index=3,
    )
    assert third["evidence"]["dawn"]["after"]["completed_reads"] == 5
    assert (recovery / "pending.json").is_file()
    assert (recovery / "backup").is_dir()
    monkeypatch.setattr(coordinator, "_finish_workspace_transaction", original_finish)
    replay = coordinator.run_dawn_chunk(
        team_id=TEAM,
        job_id=job_id,
        worker_id="worker-1",
        lease_id=lease["leaseId"],
        fencing_epoch=lease["fencingEpoch"],
        chunk_index=3,
    )
    assert replay["reused"] is True
    assert replay["readyToComplete"] is True
    assert not (recovery / "pending.json").exists()
    assert not (recovery / "backup").exists()
    receipt = coordinator.complete_dawn_job(
        team_id=TEAM,
        job_id=job_id,
        worker_id="worker-1",
        lease_id=lease["leaseId"],
        fencing_epoch=lease["fencingEpoch"],
    )
    evidence = receipt["trainingEvidence"]
    assert receipt["job"]["status"] == "succeeded"
    assert [item["steps"] for item in evidence["attempts"]] == [2, 2, 1]
    assert evidence["final"]["completedReads"] == 5
    for artifact in harness["batch"].list_artifacts(team_id=TEAM, job_id=job_id):
        harness["batch"].verify_artifact(artifact)


@pytest.mark.parametrize(("total_steps", "remaining_chunks"), [(6, 2), (2, 0)])
def test_runtime_restart_waits_for_old_workspace_and_resumes_verified_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, total_steps: int, remaining_chunks: int,
) -> None:
    harness = _services(tmp_path)
    coordinator = harness["coordinator"]
    batch = harness["batch"]
    job_id = _create_job(harness, "runtime-handoff", total_steps=total_steps)["jobId"]
    lease = _register_and_claim(harness, job_id)
    old = dict(team_id=TEAM, job_id=job_id, worker_id="worker-1",
               lease_id=lease["leaseId"], fencing_epoch=lease["fencingEpoch"])
    assert coordinator.run_dawn_chunk(**old)["plan"]["completedAfter"] == 2
    batch.release_lease(**old, reason="runtime_shutdown")
    runtime = ResearchR3Runtime(SimpleNamespace(team_ids=[TEAM], worker_id="worker-2"))
    context = SimpleNamespace(team_id=TEAM, coordinator=coordinator, batch=batch)
    monkeypatch.setattr(runtime, "_context", lambda team: context)

    with coordinator._workspace_guard(tmp_path / "work", job_id):
        runtime.tick_once()
        pending = batch.get_job(team_id=TEAM, job_id=job_id)
        assert pending["status"] == "queued" and pending["leaseId"] is None
        assert runtime.status()["failedJobCount"] == 0
    with pytest.raises(ResearchBatchLeaseError):
        coordinator.run_dawn_chunk(**old)
    runner = harness["runner"]
    with (
        patch.object(coordinator, "run_dawn_chunk", wraps=coordinator.run_dawn_chunk) as run,
        patch.object(runner, "run", autospec=True, side_effect=runner.run) as compute,
    ):
        runtime.tick_once()
        runtime.tick_once()
        assert run.call_count == max(1, remaining_chunks)
        assert compute.call_count == remaining_chunks
    final = batch.get_job(team_id=TEAM, job_id=job_id)
    assert final["status"] == "succeeded"
    assert final["ledgerSync"]["submit"]["status"] == "synced"
    assert runtime.status()["executedJobCount"] == 1


def test_child_writer_survives_parent_exit_and_late_child_is_fenced(tmp_path: Path) -> None:
    coordinator = _services(tmp_path)["coordinator"]
    root = tmp_path / "work"
    job_id = "draining-worker"
    workspace = root / job_id
    with contextlib.ExitStack() as child:
        with coordinator._workspace_guard(root, job_id) as generation:
            child.enter_context(worker._child_writer_guard(workspace, generation))
        with pytest.raises(ResearchR3ValidationError) as blocked:
            with coordinator._workspace_guard(root, job_id):
                pytest.fail("workspace reopened while old child could write")
        assert blocked.value.reason == "workspace_busy"
    with coordinator._workspace_guard(root, job_id) as replacement:
        assert generation != replacement
        with pytest.raises(worker.DawnCpuFixtureCancelled):
            with worker._child_writer_guard(workspace, generation):
                pytest.fail("delayed child may not start after recovery")
        with worker._child_writer_guard(workspace, replacement):
            pass


def test_chunk_rechecks_evidence_published_before_workspace_lock(tmp_path: Path) -> None:
    harness = _services(tmp_path)
    job_id = _create_job(harness, "retry-before-lock")["jobId"]
    lease = _register_and_claim(harness, job_id)
    coordinator = harness["coordinator"]
    held = dict(team_id=TEAM, job_id=job_id, worker_id="worker-1",
                lease_id=lease["leaseId"], fencing_epoch=lease["fencingEpoch"], chunk_index=1)
    guard = coordinator._workspace_guard

    def prior_request_finishes(root, target):
        with patch.object(coordinator, "_workspace_guard", guard):
            assert not coordinator.run_dawn_chunk(**held)["reused"]
        return guard(root, target)

    with patch.object(coordinator, "_workspace_guard", prior_request_finishes):
        result = coordinator.run_dawn_chunk(**held)
    assert result["reused"] and result["readyToComplete"]


def test_workspace_guard_blocks_overlapping_executor(tmp_path: Path) -> None:
    harness = _services(tmp_path)
    job = _create_job(harness, "guard-op")
    lease = _register_and_claim(harness, job["jobId"])
    coordinator = harness["coordinator"]
    with (
        coordinator._workspace_guard(tmp_path / "work", job["jobId"]),
        pytest.raises(ResearchR3ValidationError) as busy,
    ):
        coordinator.run_dawn_chunk(
            team_id=TEAM,
            job_id=job["jobId"],
            worker_id="worker-1",
            lease_id=lease["leaseId"],
            fencing_epoch=lease["fencingEpoch"],
            chunk_index=1,
        )
    assert busy.value.reason == "workspace_busy"
    receipt = coordinator.execute_dawn_fixture(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-1",
        lease_id=lease["leaseId"],
        fencing_epoch=lease["fencingEpoch"],
    )
    assert receipt["job"]["status"] == "succeeded"


def test_real_dawn_runner_cancel_event_stops_child(tmp_path: Path) -> None:
    dawn_root = Path(
        __import__("os").environ.get("VIBELUTION_DAWN_ROOT")
        or (Path.home() / "Desktop" / "Dawn")
    )
    dawn_python = Path(
        __import__("os").environ.get("VIBELUTION_DAWN_PYTHON")
        or (dawn_root / ".venv-dawn" / "Scripts" / "python.exe")
    )
    if not dawn_python.is_file():
        pytest.skip("local Dawn CPU fixture environment is unavailable")
    runner = DawnCpuFixtureRunner(
        dawn_root=dawn_root,
        python_executable=dawn_python,
        workspace_root=tmp_path / "work",
    )
    workspace = tmp_path / "work" / "cancel-fixture"
    cancel = threading.Event()
    outcome: dict[str, Any] = {}

    def execute() -> None:
        try:
            outcome["result"] = runner.run(
                workspace,
                "r3-cancel-fixture",
                8,
                60.0,
                cancel_event=cancel,
            )
        except BaseException as error:  # noqa: BLE001 - asserted below
            outcome["error"] = error

    thread = threading.Thread(target=execute)
    thread.start()
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline and thread.is_alive():
        if (workspace / "session").is_dir():
            break
        time.sleep(0.01)
    assert thread.is_alive()
    cancel.set()
    thread.join(timeout=15.0)
    assert not thread.is_alive()
    assert isinstance(outcome.get("error"), DawnCpuFixtureCancelled)
