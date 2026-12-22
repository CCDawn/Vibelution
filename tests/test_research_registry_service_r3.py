"""R3 模型注册表、独立评测与原子晋级服务的定向验收测试。"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.web.services.research_ledger_service import (
    Actor,
    ResearchLedgerService,
    Role,
)
from core.web.services.research_registry_service import (
    ResearchRegistryActiveVersionConflictError,
    ResearchRegistryArtifactError,
    ResearchRegistryCompatibilityError,
    ResearchRegistryConflictError,
    ResearchRegistryIdempotencyConflictError,
    ResearchRegistryIllegalTransitionError,
    ResearchRegistryNotFoundError,
    ResearchRegistryPermissionError,
    ResearchRegistryRevisionConflictError,
    ResearchRegistrySchemaError,
    ResearchRegistryService,
    ResearchRegistryValidationError,
)

TEAM = "team-dawn"
LEAD = Actor("lead-1", Role.RESEARCH_LEAD)
OTHER_LEAD = Actor("lead-2", Role.RESEARCH_LEAD)
MENTOR = Actor("mentor-1", Role.RESEARCH_MENTOR)
CREATOR = Actor("creator-1", Role.EXECUTOR)
EVALUATOR = Actor("evaluator-1", Role.RESEARCH_ASSISTANT)
REVIEWER = Actor("reviewer-1", Role.INDEPENDENT_REVIEWER)
OTHER_REVIEWER = Actor("reviewer-2", Role.INDEPENDENT_REVIEWER)
SHA_A = "a" * 64
SHA_B = "b" * 64


class FixedClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 12, 20, 8, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        value = self.current
        self.current = self.current + timedelta(milliseconds=1)
        return value


@pytest.fixture
def env(tmp_path: Path) -> tuple[ResearchRegistryService, Path, Path]:
    database_path = tmp_path / "research_registry.sqlite3"
    artifact_dir = tmp_path / "artifacts"
    service = ResearchRegistryService(
        database_path,
        artifact_store_dir=artifact_dir,
        clock=FixedClock(),
    )
    return service, database_path, artifact_dir


def _artifact(
    artifact_dir: Path,
    name: str,
    content: bytes = b"model-weights-v1",
    *,
    kind: str = "weights",
) -> dict[str, Any]:
    path = artifact_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return {
        "type": "model",
        "kind": kind,
        "sha256": hashlib.sha256(content).hexdigest(),
        "size": len(content),
        "path": name,
    }


def _register_model(
    service: ResearchRegistryService,
    *,
    model_id: str = "dawn-model",
    key: str = "register-model",
    actor: Actor = LEAD,
) -> dict[str, Any]:
    return service.register_model(
        team_id=TEAM,
        actor=actor,
        idempotency_key=key,
        model_id=model_id,
        name="Dawn Model",
        description="registry fixture",
    )


def _create_candidate(
    service: ResearchRegistryService,
    artifact_dir: Path,
    *,
    model_id: str = "dawn-model",
    version_id: str = "v1",
    key: str = "create-v1",
    actor: Actor = CREATOR,
    parent_version_id: str | None = None,
    architecture: Any = None,
    environment: Any = None,
    tokenizer: Any = None,
    state_shape: Any = None,
    artifact_manifest: Any = None,
    training_job_id: str = "train-job-1",
    job_spec_sha256: str = SHA_A,
    training_executor_id: str | None = None,
    experiment_id: str | None = None,
    artifact_name: str | None = None,
) -> dict[str, Any]:
    if architecture is None:
        architecture = {"layers": 4, "hidden": 64}
    if environment is None:
        environment = {"python": "3.12", "torch": "2.6"}
    if tokenizer is None:
        tokenizer = {"vocabSize": 32000, "sha256": SHA_A}
    if state_shape is None:
        state_shape = {"hidden": 64, "layers": 4}
    if artifact_manifest is None:
        artifact_manifest = [
            _artifact(
                artifact_dir,
                artifact_name or f"models/{version_id}.safetensors",
                f"weights-{version_id}".encode(),
            )
        ]
    return service.create_candidate(
        team_id=TEAM,
        actor=actor,
        idempotency_key=key,
        model_id=model_id,
        version_id=version_id,
        parent_version_id=parent_version_id,
        training_job_id=training_job_id,
        job_spec_sha256=job_spec_sha256,
        artifact_manifest=artifact_manifest,
        architecture=architecture,
        environment=environment,
        tokenizer=tokenizer,
        state_shape=state_shape,
        training_executor_id=training_executor_id,
        experiment_id=experiment_id,
    )


def _record_report(
    service: ResearchRegistryService,
    artifact_dir: Path,
    *,
    version_id: str = "v1",
    key: str | None = None,
    eval_job_id: str | None = None,
    session_id: str = "eval-session-1",
    actor: Actor = EVALUATOR,
    report_artifact: Any = None,
    training_job_id: str = "train-job-1",
    job_spec_sha256: str = SHA_A,
) -> dict[str, Any]:
    if report_artifact is None:
        report_artifact = _artifact(
            artifact_dir,
            f"reports/{version_id}-{session_id}.json",
            b'{"score":0.94}',
            kind="report",
        )
    return service.record_evaluation_report(
        team_id=TEAM,
        actor=actor,
        idempotency_key=key or f"report-{version_id}-{session_id}",
        version_id=version_id,
        training_job_id=training_job_id,
        job_spec_sha256=job_spec_sha256,
        evaluation_job_id=eval_job_id or f"eval-job-{version_id}-{session_id}",
        evaluator_id=actor.actor_id,
        evaluator_session_id=session_id,
        config_sha256=SHA_A,
        dataset_sha256=SHA_B,
        report_artifact=report_artifact,
        summary="held-out independent evaluation",
    )


def _submit_review(
    service: ResearchRegistryService,
    artifact_dir: Path,
    *,
    version_id: str,
    report_id: str,
    key: str,
    verdict: str = "passed",
    actor: Actor = REVIEWER,
    evidence_artifacts: Any = None,
) -> dict[str, Any]:
    if evidence_artifacts is None:
        evidence_artifacts = [
            _artifact(
                artifact_dir,
                f"reviews/{version_id}-{actor.actor_id}.txt",
                b"review checked metrics and artifacts",
                kind="review-evidence",
            )
        ]
    return service.submit_independent_review(
        team_id=TEAM,
        actor=actor,
        idempotency_key=key,
        version_id=version_id,
        evaluation_report_id=report_id,
        verdict=verdict,
        evidence_artifacts=evidence_artifacts,
        summary="independent protocol and artifact check",
    )


def _qualified_candidate_without_decision(
    service: ResearchRegistryService,
    artifact_dir: Path,
    *,
    model_id: str = "dawn-model",
    version_id: str = "v1",
    suffix: str = "1",
) -> dict[str, Any]:
    candidate = _create_candidate(
        service,
        artifact_dir,
        model_id=model_id,
        version_id=version_id,
        key=f"create-{version_id}",
        training_job_id=f"train-job-{suffix}",
        artifact_name=f"models/{version_id}.safetensors",
    )
    report = _record_report(
        service,
        artifact_dir,
        version_id=version_id,
        key=f"report-{version_id}",
        eval_job_id=f"eval-job-{suffix}",
        session_id=f"eval-session-{suffix}",
        training_job_id=f"train-job-{suffix}",
    )
    review = _submit_review(
        service,
        artifact_dir,
        version_id=version_id,
        report_id=report["reportId"],
        key=f"review-{version_id}",
    )
    return {"candidate": candidate, "report": report, "review": review}


def _qualified_candidate(
    service: ResearchRegistryService,
    artifact_dir: Path,
    *,
    model_id: str = "dawn-model",
    version_id: str = "v1",
    suffix: str = "1",
    parent_version_id: str | None = None,
) -> dict[str, Any]:
    candidate = _create_candidate(
        service,
        artifact_dir,
        model_id=model_id,
        version_id=version_id,
        key=f"create-{version_id}",
        parent_version_id=parent_version_id,
        training_job_id=f"train-job-{suffix}",
        artifact_name=f"models/{version_id}.safetensors",
    )
    report = _record_report(
        service,
        artifact_dir,
        version_id=version_id,
        key=f"report-{version_id}",
        eval_job_id=f"eval-job-{suffix}",
        session_id=f"eval-session-{suffix}",
        training_job_id=f"train-job-{suffix}",
    )
    review = _submit_review(
        service,
        artifact_dir,
        version_id=version_id,
        report_id=report["reportId"],
        key=f"review-{version_id}",
    )
    decision = service.record_promotion_decision(
        team_id=TEAM,
        actor=LEAD,
        idempotency_key=f"decision-{version_id}",
        version_id=version_id,
        review_id=review["reviewId"],
        decision="approved",
        reason="metrics and review accepted",
    )
    return {
        "candidate": candidate,
        "report": report,
        "review": review,
        "decision": decision,
    }


def _assert_sql_rejected(database_path: Path, statement: str) -> None:
    connection = sqlite3.connect(database_path)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            connection.execute(statement)
            connection.commit()
    finally:
        connection.close()


def test_candidate_immutability_lineage_history_and_idempotency(env):
    service, database_path, artifact_dir = env
    _register_model(service)
    parent = _create_candidate(service, artifact_dir, version_id="v1")
    child = _create_candidate(
        service,
        artifact_dir,
        version_id="v2",
        key="create-v2",
        parent_version_id="v1",
        training_job_id="train-job-2",
    )
    assert parent["status"] == "candidate"
    assert parent["revision"] == 1
    assert child["parentVersionId"] == "v1"
    assert child["architecture"] == parent["architecture"]

    lineage = service.list_version_lineage(team_id=TEAM, version_id="v2")
    assert [item["versionId"] for item in lineage] == ["v1", "v2"]

    history = service.list_version_history(team_id=TEAM, version_id="v2")
    assert [item["status"] for item in history] == ["candidate"]
    _assert_sql_rejected(
        database_path,
        "UPDATE model_versions SET architecture_json='{}' WHERE version_id='v1'",
    )
    _assert_sql_rejected(
        database_path, "DELETE FROM model_versions WHERE version_id='v1'"
    )
    _assert_sql_rejected(
        database_path,
        "UPDATE version_state_history SET status='active' WHERE version_id='v1'",
    )
    _assert_sql_rejected(
        database_path, "DELETE FROM version_state_history WHERE version_id='v1'"
    )

    rejected = service.transition_version_status(
        team_id=TEAM,
        version_id="v2",
        actor=LEAD,
        idempotency_key="reject-v2",
        expected_revision=1,
        target_status="rejected",
        reason="failed offline gate",
    )
    assert rejected["status"] == "rejected"
    assert rejected["revision"] == 2
    assert [
        entry["status"]
        for entry in service.list_version_history(team_id=TEAM, version_id="v2")
    ] == ["candidate", "rejected"]
    assert (
        service.get_model(team_id=TEAM, model_id="dawn-model")["activeVersionId"]
        is None
    )
    assert [
        item["versionId"]
        for item in service.list_version_lineage(team_id=TEAM, version_id="v2")
    ] == ["v1", "v2"]

    replay = _create_candidate(service, artifact_dir, version_id="v1", key="create-v1")
    assert replay == parent
    with pytest.raises(ResearchRegistryIdempotencyConflictError):
        _create_candidate(
            service,
            artifact_dir,
            version_id="v1",
            key="create-v1",
            architecture={"layers": 99},
        )
    with pytest.raises(ResearchRegistryRevisionConflictError):
        service.transition_version_status(
            team_id=TEAM,
            version_id="v2",
            actor=LEAD,
            idempotency_key="reject-v2-stale",
            expected_revision=1,
            target_status="rejected",
        )


def test_candidate_rejects_bad_parent_missing_corrupt_and_incompatible_artifacts(
    env,
):
    service, _database_path, artifact_dir = env
    _register_model(service)
    parent = _create_candidate(service, artifact_dir, version_id="v1")
    parent_file = artifact_dir / parent["artifactManifest"][0]["path"]
    original_content = parent_file.read_bytes()

    with pytest.raises(ResearchRegistryNotFoundError):
        _create_candidate(
            service,
            artifact_dir,
            version_id="bad-parent-missing",
            key="bad-parent-missing",
            parent_version_id="does-not-exist",
        )

    _register_model(service, model_id="other-model", key="register-other")
    _create_candidate(
        service,
        artifact_dir,
        model_id="other-model",
        version_id="other-v1",
        key="create-other",
        training_job_id="train-other",
    )
    with pytest.raises(ResearchRegistryValidationError):
        _create_candidate(
            service,
            artifact_dir,
            version_id="bad-parent-model",
            key="bad-parent-model",
            parent_version_id="other-v1",
        )

    missing = _artifact(artifact_dir, "models/missing.bin", b"missing")
    (artifact_dir / missing["path"]).unlink()
    with pytest.raises(ResearchRegistryArtifactError) as missing_error:
        _create_candidate(
            service,
            artifact_dir,
            version_id="missing-file",
            key="missing-file",
            artifact_manifest=[missing],
        )
    assert missing_error.value.reason == "artifact_missing"

    wrong_hash = _artifact(artifact_dir, "models/wrong-hash.bin", b"hash-bytes")
    wrong_hash["sha256"] = "0" * 64
    with pytest.raises(ResearchRegistryArtifactError) as hash_error:
        _create_candidate(
            service,
            artifact_dir,
            version_id="wrong-hash",
            key="wrong-hash",
            artifact_manifest=[wrong_hash],
        )
    assert hash_error.value.reason == "artifact_hash_mismatch"

    wrong_size = _artifact(artifact_dir, "models/wrong-size.bin", b"size-bytes")
    wrong_size["size"] += 1
    with pytest.raises(ResearchRegistryArtifactError) as size_error:
        _create_candidate(
            service,
            artifact_dir,
            version_id="wrong-size",
            key="wrong-size",
            artifact_manifest=[wrong_size],
        )
    assert size_error.value.reason == "artifact_size_mismatch"

    outside = _artifact(artifact_dir, "outside.bin", b"outside")
    outside["path"] = "../outside.bin"
    with pytest.raises(ResearchRegistryArtifactError) as path_error:
        _create_candidate(
            service,
            artifact_dir,
            version_id="outside-path",
            key="outside-path",
            artifact_manifest=[outside],
        )
    assert path_error.value.reason == "path_outside_store"

    metadata = {
        "architecture": {"layers": 4, "hidden": 64},
        "tokenizer": {"vocabSize": 32000, "sha256": SHA_A},
        "state_shape": {"hidden": 64, "layers": 4},
    }
    for field in ("architecture", "tokenizer", "state_shape"):
        changed = dict(metadata)
        changed[field] = {"changed": field}
        with pytest.raises(ResearchRegistryCompatibilityError) as compat_error:
            _create_candidate(
                service,
                artifact_dir,
                version_id=f"bad-{field}",
                key=f"bad-{field}",
                parent_version_id="v1",
                **changed,
            )
        assert field in compat_error.value.mismatched_fields

    assert parent_file.read_bytes() == original_content


def test_evaluation_independence_hash_immutability_and_duplicate_guards(env):
    service, database_path, artifact_dir = env
    _register_model(service)
    _create_candidate(service, artifact_dir, version_id="v1")

    with pytest.raises(ResearchRegistryPermissionError) as self_eval:
        _record_report(
            service,
            artifact_dir,
            version_id="v1",
            key="self-eval",
            eval_job_id="eval-self",
            session_id="self-session",
            actor=CREATOR,
        )
    assert self_eval.value.reason == "evaluator_not_independent"

    report_artifact = _artifact(
        artifact_dir, "reports/independent.json", b'{"acc":0.95}', kind="report"
    )
    with pytest.raises(ResearchRegistryArtifactError) as wrong_hash:
        _record_report(
            service,
            artifact_dir,
            version_id="v1",
            key="wrong-report-hash",
            eval_job_id="eval-wrong-hash",
            report_artifact=[{**report_artifact, "sha256": "1" * 64}],
        )
    assert wrong_hash.value.reason == "artifact_hash_mismatch"

    report = _record_report(
        service,
        artifact_dir,
        version_id="v1",
        key="good-report",
        eval_job_id="eval-good",
        report_artifact=report_artifact,
    )
    assert report["versionId"] == "v1"
    assert report["trainingJobId"] == "train-job-1"
    assert report["jobSpecSha256"] == SHA_A
    assert report["configSha256"] == SHA_A
    assert report["datasetSha256"] == SHA_B
    assert report["evaluatorId"] == EVALUATOR.actor_id
    assert report["evaluatorSessionId"] == "eval-session-1"

    with pytest.raises(ResearchRegistryConflictError) as duplicate_job:
        _record_report(
            service,
            artifact_dir,
            version_id="v1",
            key="duplicate-eval-job",
            eval_job_id="eval-good",
            session_id="another-session",
        )
    assert duplicate_job.value.reason == "duplicate_evaluation_job"
    with pytest.raises(ResearchRegistryConflictError) as duplicate_report:
        _record_report(
            service,
            artifact_dir,
            version_id="v1",
            key="duplicate-session",
            eval_job_id="eval-new-job",
            session_id="eval-session-1",
        )
    assert duplicate_report.value.reason == "duplicate_evaluation_report"

    with pytest.raises(ResearchRegistryValidationError):
        _record_report(
            service,
            artifact_dir,
            version_id="v1",
            key="wrong-training-binding",
            eval_job_id="eval-wrong-train",
            session_id="eval-session-2",
            training_job_id="different-job",
        )

    _assert_sql_rejected(
        database_path,
        "UPDATE evaluation_reports SET dataset_sha256='" + SHA_A + "'",
    )
    _assert_sql_rejected(database_path, "DELETE FROM evaluation_reports")


def test_independent_review_role_self_review_duplicate_and_rejection(env):
    service, database_path, artifact_dir = env
    _register_model(service)
    _create_candidate(service, artifact_dir, version_id="v1")
    report = _record_report(service, artifact_dir, version_id="v1")

    with pytest.raises(ResearchRegistryPermissionError) as wrong_role:
        _submit_review(
            service,
            artifact_dir,
            version_id="v1",
            report_id=report["reportId"],
            key="wrong-role-review",
            actor=EVALUATOR,
        )
    assert wrong_role.value.reason == "role_not_allowed"

    evaluator_as_reviewer = Actor(EVALUATOR.actor_id, Role.INDEPENDENT_REVIEWER)
    with pytest.raises(ResearchRegistryPermissionError) as self_review:
        _submit_review(
            service,
            artifact_dir,
            version_id="v1",
            report_id=report["reportId"],
            key="self-review",
            actor=evaluator_as_reviewer,
        )
    assert self_review.value.reason == "reviewer_not_independent"

    bad_evidence = _artifact(
        artifact_dir,
        "reviews/bad-evidence.txt",
        b"tampered evidence",
        kind="review-evidence",
    )
    bad_evidence["sha256"] = "2" * 64
    with pytest.raises(ResearchRegistryArtifactError) as evidence_hash:
        _submit_review(
            service,
            artifact_dir,
            version_id="v1",
            report_id=report["reportId"],
            key="bad-evidence-review",
            evidence_artifacts=[bad_evidence],
        )
    assert evidence_hash.value.reason == "artifact_hash_mismatch"

    review = _submit_review(
        service,
        artifact_dir,
        version_id="v1",
        report_id=report["reportId"],
        key="good-review",
    )
    assert review["verdict"] == "passed"
    assert review["reviewerId"] == REVIEWER.actor_id
    assert review["reviewerRole"] == Role.INDEPENDENT_REVIEWER.value

    with pytest.raises(ResearchRegistryConflictError) as duplicate:
        _submit_review(
            service,
            artifact_dir,
            version_id="v1",
            report_id=report["reportId"],
            key="duplicate-review",
            actor=OTHER_REVIEWER,
        )
    assert duplicate.value.reason == "duplicate_review"

    _assert_sql_rejected(
        database_path,
        "UPDATE independence_reviews SET verdict='rejected'",
    )
    _assert_sql_rejected(database_path, "DELETE FROM independence_reviews")

    _create_candidate(
        service,
        artifact_dir,
        version_id="v2",
        key="create-v2",
        training_job_id="train-job-2",
    )
    report_v2 = _record_report(
        service,
        artifact_dir,
        version_id="v2",
        key="report-v2",
        eval_job_id="eval-v2",
        session_id="eval-session-v2",
        training_job_id="train-job-2",
    )
    rejected = _submit_review(
        service,
        artifact_dir,
        version_id="v2",
        report_id=report_v2["reportId"],
        key="reject-v2-review",
        verdict="rejected",
    )
    assert rejected["verdict"] == "rejected"
    assert service.get_version(team_id=TEAM, version_id="v2")["status"] == "rejected"
    assert (
        service.get_model(team_id=TEAM, model_id="dawn-model")["activeVersionId"]
        is None
    )

    with pytest.raises(ResearchRegistryIllegalTransitionError):
        service.record_promotion_decision(
            team_id=TEAM,
            actor=LEAD,
            idempotency_key="approve-rejected-v2",
            version_id="v2",
            review_id=rejected["reviewId"],
            decision="approved",
        )
    rejected_decision = service.record_promotion_decision(
        team_id=TEAM,
        actor=LEAD,
        idempotency_key="confirm-rejected-v2",
        version_id="v2",
        review_id=rejected["reviewId"],
        decision="rejected",
        reason="independent review rejected",
    )
    assert rejected_decision["decision"] == "rejected"
    assert (
        service.get_model(team_id=TEAM, model_id="dawn-model")["activeVersionId"]
        is None
    )


def test_promotion_requires_independent_lead_approval_live_hashes_and_atomic_pointer(
    env,
):
    service, _database_path, artifact_dir = env
    _register_model(service)
    created = _qualified_candidate_without_decision(service, artifact_dir)
    candidate = created["candidate"]
    report = created["report"]
    review = created["review"]

    with pytest.raises(ResearchRegistryIllegalTransitionError):
        service.promote_candidate(
            team_id=TEAM,
            model_id="dawn-model",
            version_id="v1",
            actor=LEAD,
            idempotency_key="promote-too-early",
            expected_active_version_id=None,
        )
    with pytest.raises(ResearchRegistryPermissionError) as wrong_role:
        service.record_promotion_decision(
            team_id=TEAM,
            actor=MENTOR,
            idempotency_key="bad-role-decision",
            version_id="v1",
            review_id=review["reviewId"],
            decision="approved",
        )
    assert wrong_role.value.reason == "role_not_allowed"

    decision = service.record_promotion_decision(
        team_id=TEAM,
        actor=LEAD,
        idempotency_key="approve-v1",
        version_id="v1",
        review_id=review["reviewId"],
        decision="approved",
        reason="approved after independent review",
    )
    assert decision["decision"] == "approved"
    assert service.get_version(team_id=TEAM, version_id="v1")["status"] == "qualified"
    assert (
        service.get_model(team_id=TEAM, model_id="dawn-model")["activeVersionId"]
        is None
    )

    with pytest.raises(ResearchRegistryActiveVersionConflictError) as wrong_pointer:
        service.promote_candidate(
            team_id=TEAM,
            model_id="dawn-model",
            version_id="v1",
            actor=LEAD,
            idempotency_key="promote-wrong-pointer",
            expected_active_version_id="not-current",
        )
    assert wrong_pointer.value.current_active_version_id is None

    candidate_artifact = artifact_dir / candidate["artifactManifest"][0]["path"]
    original_candidate_bytes = candidate_artifact.read_bytes()
    candidate_artifact.write_bytes(original_candidate_bytes + b"tampered")
    with pytest.raises(ResearchRegistryArtifactError):
        service.promote_candidate(
            team_id=TEAM,
            model_id="dawn-model",
            version_id="v1",
            actor=LEAD,
            idempotency_key="promote-tampered",
            expected_active_version_id=None,
        )
    assert (
        service.get_model(team_id=TEAM, model_id="dawn-model")["activeVersionId"]
        is None
    )
    assert service.get_version(team_id=TEAM, version_id="v1")["status"] == "qualified"
    candidate_artifact.write_bytes(original_candidate_bytes)

    report_artifact = artifact_dir / report["reportArtifacts"][0]["path"]
    original_report_bytes = report_artifact.read_bytes()
    report_artifact.write_bytes(original_report_bytes + b"tampered")
    with pytest.raises(ResearchRegistryArtifactError):
        service.promote_candidate(
            team_id=TEAM,
            model_id="dawn-model",
            version_id="v1",
            actor=LEAD,
            idempotency_key="promote-tampered-report",
            expected_active_version_id=None,
        )
    assert (
        service.get_model(team_id=TEAM, model_id="dawn-model")["activeVersionId"]
        is None
    )
    report_artifact.write_bytes(original_report_bytes)

    promoted = service.promote_candidate(
        team_id=TEAM,
        model_id="dawn-model",
        version_id="v1",
        actor=LEAD,
        idempotency_key="promote-v1",
        expected_active_version_id=None,
    )
    assert promoted["activeVersionId"] == "v1"
    assert promoted["previousActiveVersionId"] is None
    assert promoted["model"]["activeVersionId"] == "v1"
    assert service.get_version(team_id=TEAM, version_id="v1")["status"] == "active"
    assert (
        service.get_active_version(team_id=TEAM, model_id="dawn-model")["versionId"]
        == "v1"
    )

    promotion_events = service.list_events(
        team_id=TEAM, event_type="model.version_promoted"
    )
    assert len(promotion_events) == 1
    assert promotion_events[0]["payload"]["versionId"] == "v1"


def test_lead_cannot_self_approve_or_promote_own_candidate(env):
    service, _database_path, artifact_dir = env
    _register_model(service)
    _create_candidate(service, artifact_dir, version_id="own", actor=LEAD, key="own")
    report = _record_report(
        service,
        artifact_dir,
        version_id="own",
        key="own-report",
        eval_job_id="own-eval",
    )
    review = _submit_review(
        service,
        artifact_dir,
        version_id="own",
        report_id=report["reportId"],
        key="own-review",
    )
    with pytest.raises(ResearchRegistryPermissionError) as self_approve:
        service.record_promotion_decision(
            team_id=TEAM,
            actor=LEAD,
            idempotency_key="own-approve",
            version_id="own",
            review_id=review["reviewId"],
            decision="approved",
        )
    assert self_approve.value.reason == "decider_not_independent"
    with pytest.raises(ResearchRegistryPermissionError) as self_promote:
        service.promote_candidate(
            team_id=TEAM,
            model_id="dawn-model",
            version_id="own",
            actor=LEAD,
            idempotency_key="own-promote",
            expected_active_version_id=None,
        )
    assert self_promote.value.reason == "decider_not_independent"


def test_rejected_candidate_never_moves_existing_pointer(env):
    service, _database_path, artifact_dir = env
    _register_model(service)
    _qualified_candidate(service, artifact_dir, version_id="v1", suffix="1")
    service.promote_candidate(
        team_id=TEAM,
        model_id="dawn-model",
        version_id="v1",
        actor=LEAD,
        idempotency_key="activate-v1",
        expected_active_version_id=None,
    )
    _qualified_candidate_without_decision(
        service, artifact_dir, version_id="v2", suffix="2"
    )
    report_v2 = _record_report(
        service,
        artifact_dir,
        version_id="v2",
        key="report-v2-other-session",
        eval_job_id="eval-v2-other",
        session_id="eval-session-v2-other",
        training_job_id="train-job-2",
    )
    rejected_review = _submit_review(
        service,
        artifact_dir,
        version_id="v2",
        report_id=report_v2["reportId"],
        key="reject-v2",
        verdict="rejected",
        actor=OTHER_REVIEWER,
    )
    assert service.get_version(team_id=TEAM, version_id="v2")["status"] == "rejected"
    assert (
        service.get_model(team_id=TEAM, model_id="dawn-model")["activeVersionId"]
        == "v1"
    )

    prepared_v3 = _qualified_candidate_without_decision(
        service, artifact_dir, version_id="v3", suffix="3"
    )
    rejected_decision = service.record_promotion_decision(
        team_id=TEAM,
        actor=LEAD,
        idempotency_key="lead-reject-v3",
        version_id="v3",
        review_id=prepared_v3["review"]["reviewId"],
        decision="rejected",
        reason="safety gate failed despite passed review",
    )
    assert rejected_decision["decision"] == "rejected"
    assert service.get_version(team_id=TEAM, version_id="v3")["status"] == "rejected"
    assert (
        service.get_model(team_id=TEAM, model_id="dawn-model")["activeVersionId"]
        == "v1"
    )
    assert service.get_version(team_id=TEAM, version_id="v1")["status"] == "active"
    assert rejected_review["verdict"] == "rejected"
    with pytest.raises(ResearchRegistryIllegalTransitionError):
        service.promote_candidate(
            team_id=TEAM,
            model_id="dawn-model",
            version_id="v2",
            actor=LEAD,
            idempotency_key="promote-rejected-v2",
            expected_active_version_id="v1",
        )
    assert (
        service.get_model(team_id=TEAM, model_id="dawn-model")["activeVersionId"]
        == "v1"
    )


def test_concurrent_promotions_have_exactly_one_winner(env):
    service, _database_path, artifact_dir = env
    _register_model(service)
    _qualified_candidate(service, artifact_dir, version_id="v1", suffix="1")
    _qualified_candidate(service, artifact_dir, version_id="v2", suffix="2")
    barrier = threading.Barrier(2)

    def promote(version_id: str):
        barrier.wait(timeout=5)
        try:
            result = service.promote_candidate(
                team_id=TEAM,
                model_id="dawn-model",
                version_id=version_id,
                actor=LEAD,
                idempotency_key=f"concurrent-promote-{version_id}",
                expected_active_version_id=None,
            )
            return ("ok", version_id, result)
        except ResearchRegistryActiveVersionConflictError as error:
            return ("conflict", version_id, error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(promote, ["v1", "v2"]))
    wins = [outcome for outcome in outcomes if outcome[0] == "ok"]
    losses = [outcome for outcome in outcomes if outcome[0] == "conflict"]
    assert len(wins) == 1
    assert len(losses) == 1
    winner = wins[0][1]
    loser = losses[0][1]
    active = service.get_model(team_id=TEAM, model_id="dawn-model")["activeVersionId"]
    assert active == winner
    assert service.get_version(team_id=TEAM, version_id=winner)["status"] == "active"
    assert service.get_version(team_id=TEAM, version_id=loser)["status"] == "qualified"
    assert (
        len(service.list_events(team_id=TEAM, event_type="model.version_promoted")) == 1
    )


def test_promotion_transaction_failure_rolls_back_pointer_and_history(env):
    service, database_path, artifact_dir = env
    _register_model(service)
    _qualified_candidate(service, artifact_dir, version_id="v1", suffix="1")
    service.promote_candidate(
        team_id=TEAM,
        model_id="dawn-model",
        version_id="v1",
        actor=LEAD,
        idempotency_key="activate-v1",
        expected_active_version_id=None,
    )
    _qualified_candidate(service, artifact_dir, version_id="v2", suffix="2")
    events_before = service.list_events(team_id=TEAM)
    history_v1_before = service.list_version_history(team_id=TEAM, version_id="v1")
    history_v2_before = service.list_version_history(team_id=TEAM, version_id="v2")
    model_before = service.get_model(team_id=TEAM, model_id="dawn-model")

    connection = sqlite3.connect(database_path)
    try:
        connection.execute(
            "CREATE TRIGGER fail_promotion_idempotency "
            "BEFORE INSERT ON idempotency_records "
            "WHEN NEW.command_type='promote_candidate' "
            "BEGIN SELECT RAISE(ABORT, 'injected_promotion_failure'); END"
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(sqlite3.DatabaseError):
        service.promote_candidate(
            team_id=TEAM,
            model_id="dawn-model",
            version_id="v2",
            actor=LEAD,
            idempotency_key="activate-v2-fails",
            expected_active_version_id="v1",
        )
    assert service.get_model(team_id=TEAM, model_id="dawn-model") == model_before
    assert service.get_version(team_id=TEAM, version_id="v1")["status"] == "active"
    assert service.get_version(team_id=TEAM, version_id="v2")["status"] == "qualified"
    assert service.list_events(team_id=TEAM) == events_before
    assert (
        service.list_version_history(team_id=TEAM, version_id="v1") == history_v1_before
    )
    assert (
        service.list_version_history(team_id=TEAM, version_id="v2") == history_v2_before
    )

    connection = sqlite3.connect(database_path)
    try:
        connection.execute("DROP TRIGGER fail_promotion_idempotency")
        connection.commit()
    finally:
        connection.close()

    retried = service.promote_candidate(
        team_id=TEAM,
        model_id="dawn-model",
        version_id="v2",
        actor=LEAD,
        idempotency_key="activate-v2-fails",
        expected_active_version_id="v1",
    )
    assert retried["activeVersionId"] == "v2"
    assert service.get_version(team_id=TEAM, version_id="v1")["status"] == "superseded"


def test_atomic_rollback_restart_and_history_queries(env):
    service, database_path, artifact_dir = env
    _register_model(service)
    _qualified_candidate(service, artifact_dir, version_id="v1", suffix="1")
    service.promote_candidate(
        team_id=TEAM,
        model_id="dawn-model",
        version_id="v1",
        actor=LEAD,
        idempotency_key="activate-v1",
        expected_active_version_id=None,
    )
    _qualified_candidate(
        service,
        artifact_dir,
        version_id="v2",
        suffix="2",
        parent_version_id="v1",
    )
    service.promote_candidate(
        team_id=TEAM,
        model_id="dawn-model",
        version_id="v2",
        actor=LEAD,
        idempotency_key="activate-v2",
        expected_active_version_id="v1",
    )

    with pytest.raises(ResearchRegistryPermissionError):
        service.rollback_model_version(
            team_id=TEAM,
            model_id="dawn-model",
            target_version_id="v1",
            actor=MENTOR,
            idempotency_key="bad-rollback-role",
            expected_active_version_id="v2",
            reason="mentor cannot rollback",
        )
    with pytest.raises(ResearchRegistryActiveVersionConflictError):
        service.rollback_model_version(
            team_id=TEAM,
            model_id="dawn-model",
            target_version_id="v1",
            actor=LEAD,
            idempotency_key="stale-rollback",
            expected_active_version_id="v1",
            reason="stale pointer",
        )
    assert (
        service.get_model(team_id=TEAM, model_id="dawn-model")["activeVersionId"]
        == "v2"
    )

    v1_artifact = artifact_dir / "models/v1.safetensors"
    original = v1_artifact.read_bytes()
    v1_artifact.write_bytes(original + b"broken")
    with pytest.raises(ResearchRegistryArtifactError):
        service.rollback_model_version(
            team_id=TEAM,
            model_id="dawn-model",
            target_version_id="v1",
            actor=LEAD,
            idempotency_key="rollback-tampered",
            expected_active_version_id="v2",
            reason="tampered target",
        )
    assert (
        service.get_model(team_id=TEAM, model_id="dawn-model")["activeVersionId"]
        == "v2"
    )
    v1_artifact.write_bytes(original)

    connection = sqlite3.connect(database_path)
    try:
        connection.execute(
            "CREATE TRIGGER fail_rollback_idempotency "
            "BEFORE INSERT ON idempotency_records "
            "WHEN NEW.command_type='rollback_model_version' "
            "BEGIN SELECT RAISE(ABORT, 'injected_rollback_failure'); END"
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(sqlite3.DatabaseError):
        service.rollback_model_version(
            team_id=TEAM,
            model_id="dawn-model",
            target_version_id="v1",
            actor=LEAD,
            idempotency_key="rollback-fails",
            expected_active_version_id="v2",
            reason="injected failure",
        )
    assert (
        service.get_model(team_id=TEAM, model_id="dawn-model")["activeVersionId"]
        == "v2"
    )
    connection = sqlite3.connect(database_path)
    try:
        connection.execute("DROP TRIGGER fail_rollback_idempotency")
        connection.commit()
    finally:
        connection.close()

    rolled_back = service.rollback_model_version(
        team_id=TEAM,
        model_id="dawn-model",
        target_version_id="v1",
        actor=LEAD,
        idempotency_key="rollback-to-v1",
        expected_active_version_id="v2",
        reason="regression found in v2",
    )
    assert rolled_back["activeVersionId"] == "v1"
    assert rolled_back["previousActiveVersionId"] == "v2"
    assert service.get_version(team_id=TEAM, version_id="v1")["status"] == "active"
    assert service.get_version(team_id=TEAM, version_id="v2")["status"] == "superseded"
    assert [
        entry["status"]
        for entry in service.list_version_history(team_id=TEAM, version_id="v1")
    ] == ["candidate", "qualified", "active", "superseded", "active"]
    assert [
        item["versionId"]
        for item in service.list_version_lineage(team_id=TEAM, version_id="v2")
    ] == ["v1", "v2"]

    reopened = ResearchRegistryService(
        database_path,
        artifact_store_dir=artifact_dir,
        clock=FixedClock(),
    )
    assert (
        reopened.get_active_version(team_id=TEAM, model_id="dawn-model")["versionId"]
        == "v1"
    )
    assert (
        reopened.list_version_history(team_id=TEAM, version_id="v1")[-1]["status"]
        == "active"
    )
    assert any(
        event["eventType"] == "model.version_rolled_back"
        for event in reopened.list_events(team_id=TEAM)
    )

    original_replay = _create_candidate(
        reopened, artifact_dir, version_id="v1", key="create-v1"
    )
    assert original_replay["versionId"] == "v1"
    with pytest.raises(ResearchRegistryIdempotencyConflictError):
        _create_candidate(
            reopened,
            artifact_dir,
            version_id="v1",
            key="create-v1",
            state_shape={"different": True},
        )


def test_restart_recovers_versions_events_and_schema_version(env):
    service, database_path, artifact_dir = env
    _register_model(service)
    prepared = _qualified_candidate(service, artifact_dir, version_id="v1", suffix="1")
    promoted = service.promote_candidate(
        team_id=TEAM,
        model_id="dawn-model",
        version_id="v1",
        actor=LEAD,
        idempotency_key="activate-v1",
        expected_active_version_id=None,
    )
    events_before = service.list_events(team_id=TEAM)
    reopened = ResearchRegistryService(
        database_path,
        artifact_store_dir=artifact_dir,
        clock=FixedClock(),
    )
    assert (
        reopened.get_active_version(team_id=TEAM, model_id="dawn-model")
        == promoted["version"]
    )
    assert reopened.list_events(team_id=TEAM) == events_before
    assert (
        reopened.get_evaluation_report(
            team_id=TEAM, report_id=prepared["report"]["reportId"]
        )
        == prepared["report"]
    )
    assert (
        reopened.get_review(team_id=TEAM, review_id=prepared["review"]["reviewId"])
        == prepared["review"]
    )
    assert (
        reopened.get_promotion_decision(team_id=TEAM, version_id="v1")
        == prepared["decision"]
    )
    connection = sqlite3.connect(database_path)
    try:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert int(connection.execute("PRAGMA user_version").fetchone()[0]) == 1
    finally:
        connection.close()


def test_newer_schema_version_is_rejected(tmp_path: Path):
    database_path = tmp_path / "future.sqlite3"
    connection = sqlite3.connect(database_path)
    try:
        connection.execute("PRAGMA user_version=99")
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(ResearchRegistrySchemaError):
        ResearchRegistryService(database_path, artifact_store_dir=tmp_path / "art")


class _PublicOnlyLedger:
    """只公开 R1 get_experiment，任何内部表访问都会因缺少属性而失败。"""

    def __init__(self, inner: ResearchLedgerService) -> None:
        self._inner = inner
        self.calls: list[tuple[str, str]] = []

    def get_experiment(self, *, team_id: str, experiment_id: str):
        self.calls.append((team_id, experiment_id))
        return self._inner.get_experiment(team_id=team_id, experiment_id=experiment_id)


def _approved_r1_experiment(ledger: ResearchLedgerService) -> str:
    project = ledger.create_project(
        team_id=TEAM,
        actor=LEAD,
        idempotency_key="r1-project",
        title="Dawn registry binding",
        research_direction="Verify public R1 integration",
        expected_revision=0,
    )
    project_id = project["aggregateId"]
    round_created = ledger.create_round(
        team_id=TEAM,
        project_id=project_id,
        actor=LEAD,
        idempotency_key="r1-round",
        title="Round 1",
        objective="Build approved model candidate",
        expected_revision=0,
    )
    round_id = round_created["aggregateId"]
    ledger.approve_round(
        team_id=TEAM,
        round_id=round_id,
        actor=LEAD,
        idempotency_key="r1-approve-round",
        expected_revision=1,
    )
    proposed = ledger.propose_experiment(
        team_id=TEAM,
        round_id=round_id,
        actor=MENTOR,
        idempotency_key="r1-experiment",
        title="Registry candidate experiment",
        spec={"hypothesis": "independent evaluation works", "steps": 2},
        expected_revision=0,
    )
    experiment_id = proposed["aggregateId"]
    ledger.approve_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key="r1-approve-experiment",
        expected_revision=1,
    )
    return experiment_id


def test_r1_ledger_public_api_binding_approved_experiment_and_replay(tmp_path: Path):
    ledger = ResearchLedgerService(tmp_path / "ledger.sqlite3")
    public_ledger = _PublicOnlyLedger(ledger)
    artifact_dir = tmp_path / "artifacts"
    service = ResearchRegistryService(
        tmp_path / "registry.sqlite3",
        artifact_store_dir=artifact_dir,
        clock=FixedClock(),
        ledger=public_ledger,
    )
    _register_model(service)
    experiment_id = _approved_r1_experiment(ledger)

    candidate = _create_candidate(
        service,
        artifact_dir,
        version_id="r1-v1",
        key="create-r1-v1",
        experiment_id=experiment_id,
    )
    assert candidate["ledgerBinding"]["experimentId"] == experiment_id
    assert candidate["ledgerBinding"]["approvedBy"] == LEAD.actor_id
    assert (
        candidate["ledgerBinding"]["verifiedVia"]
        == "ResearchLedgerService.get_experiment"
    )
    assert public_ledger.calls == [(TEAM, experiment_id)]

    round_id = ledger.get_experiment(team_id=TEAM, experiment_id=experiment_id)[
        "roundId"
    ]
    ledger.start_round(
        team_id=TEAM,
        round_id=round_id,
        actor=CREATOR,
        idempotency_key="r1-start-round",
        expected_revision=2,
    )
    ledger.start_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=CREATOR,
        idempotency_key="r1-start-exp",
        expected_revision=2,
    )
    replay = _create_candidate(
        service,
        artifact_dir,
        version_id="r1-v1",
        key="create-r1-v1",
        experiment_id=experiment_id,
    )
    assert replay == candidate
    assert public_ledger.calls == [(TEAM, experiment_id)]

    with pytest.raises(ResearchRegistryValidationError):
        _create_candidate(
            service,
            artifact_dir,
            version_id="missing-experiment",
            key="missing-experiment",
        )

    project_id = ledger.get_experiment(team_id=TEAM, experiment_id=experiment_id)[
        "projectId"
    ]
    proposed_round = ledger.create_round(
        team_id=TEAM,
        project_id=project_id,
        actor=LEAD,
        idempotency_key="r1-round-2",
        title="Round 2",
        objective="Unapproved experiment check",
        expected_revision=0,
    )
    ledger.approve_round(
        team_id=TEAM,
        round_id=proposed_round["aggregateId"],
        actor=LEAD,
        idempotency_key="r1-approve-round-2",
        expected_revision=1,
    )
    proposed = ledger.propose_experiment(
        team_id=TEAM,
        round_id=proposed_round["aggregateId"],
        actor=MENTOR,
        idempotency_key="r1-proposed-only",
        title="Not approved",
        spec={"hypothesis": "must fail"},
        expected_revision=0,
    )
    with pytest.raises(ResearchRegistryValidationError):
        _create_candidate(
            service,
            artifact_dir,
            version_id="unapproved",
            key="unapproved",
            experiment_id=proposed["aggregateId"],
        )

    standalone_dir = tmp_path / "standalone-artifacts"
    standalone = ResearchRegistryService(
        tmp_path / "standalone.sqlite3",
        artifact_store_dir=standalone_dir,
        clock=FixedClock(),
    )
    _register_model(standalone)
    with pytest.raises(ResearchRegistryValidationError):
        _create_candidate(
            standalone,
            standalone_dir,
            version_id="fake-bind",
            key="fake-bind",
            experiment_id=experiment_id,
        )
