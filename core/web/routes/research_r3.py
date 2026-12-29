"""Product API for the R3 research batch worker and model registry."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from fastapi import APIRouter, HTTPException, Query, Request, Response, status

from core.web.routes.research_r3_models import (
    ResearchHandoffResponse,
    ResearchLedgerWorkflowResponse,
    ResearchR3CandidateCreatePayload,
    ResearchR3DawnChunkPayload,
    ResearchR3DecisionPayload,
    ResearchR3EvaluationPayload,
    ResearchR3HeartbeatPayload,
    ResearchR3JobCancelPayload,
    ResearchR3JobClaimPayload,
    ResearchR3JobCreatePayload,
    ResearchR3JobFailPayload,
    ResearchR3LeasePayload,
    ResearchR3ModelCreatePayload,
    ResearchR3PromotePayload,
    ResearchR3ReconcilePayload,
    ResearchR3ReviewPayload,
    ResearchR3RollbackPayload,
    ResearchR3WorkerDeactivatePayload,
    ResearchR3WorkerRegisterPayload,
    ResearchRoundPackageResponse,
)
from core.web.services import (
    research_evidence,
    research_handoff,
    research_history_index,
    research_ledger_projection,
    research_r3_runtime,
    research_round_package,
    team_service,
)
from core.web.services.research_batch_service import (
    ResearchBatchArtifactError,
    ResearchBatchConflictError,
    ResearchBatchError,
    ResearchBatchIllegalTransitionError,
    ResearchBatchLeaseError,
    ResearchBatchNotFoundError,
    ResearchBatchPermissionError,
    ResearchBatchSchemaError,
    ResearchBatchStorageError,
    ResearchBatchValidationError,
)
from core.web.services.research_ledger_service import (
    Actor,
    ResearchLedgerError,
    ResearchLedgerIdempotencyConflictError,
    ResearchLedgerIllegalTransitionError,
    ResearchLedgerNotFoundError,
    ResearchLedgerPermissionError,
    ResearchLedgerRevisionConflictError,
    ResearchLedgerSchemaError,
    ResearchLedgerValidationError,
    Role,
)
from core.web.services.research_r3_coordinator import (
    ResearchR3PermissionError,
    ResearchR3SyncError,
    ResearchR3ValidationError,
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
    ResearchRegistryValidationError,
)
from core.web.services.team.team_store import require_existing_team_workspace

router = APIRouter(tags=["research-r3"])
_T = TypeVar("_T")


def _http_status_for(error: BaseException) -> int:
    not_found = (
        ResearchLedgerNotFoundError,
        ResearchBatchNotFoundError,
        ResearchRegistryNotFoundError,
        FileNotFoundError,
    )
    forbidden = (
        ResearchLedgerPermissionError,
        ResearchBatchPermissionError,
        ResearchRegistryPermissionError,
        ResearchR3PermissionError,
    )
    conflicts = (
        ResearchLedgerRevisionConflictError,
        ResearchLedgerIdempotencyConflictError,
        ResearchLedgerIllegalTransitionError,
        ResearchBatchLeaseError,
        ResearchBatchConflictError,
        ResearchBatchIllegalTransitionError,
        ResearchRegistryConflictError,
        ResearchRegistryIdempotencyConflictError,
        ResearchRegistryRevisionConflictError,
        ResearchRegistryActiveVersionConflictError,
        ResearchRegistryIllegalTransitionError,
        ResearchR3SyncError,
    )
    invalid = (
        ResearchLedgerValidationError,
        ResearchBatchValidationError,
        ResearchBatchArtifactError,
        ResearchRegistryValidationError,
        ResearchRegistryArtifactError,
        ResearchRegistryCompatibilityError,
        ResearchR3ValidationError,
        ValueError,
    )
    unavailable = (
        ResearchLedgerSchemaError,
        ResearchBatchSchemaError,
        ResearchBatchStorageError,
        ResearchRegistrySchemaError,
    )
    if isinstance(error, not_found):
        return status.HTTP_404_NOT_FOUND
    if isinstance(error, forbidden):
        return status.HTTP_403_FORBIDDEN
    if isinstance(error, conflicts):
        return status.HTTP_409_CONFLICT
    if isinstance(error, unavailable):
        return status.HTTP_500_INTERNAL_SERVER_ERROR
    if isinstance(error, invalid):
        return status.HTTP_422_UNPROCESSABLE_CONTENT
    if isinstance(error, (ResearchLedgerError, ResearchBatchError)):
        return status.HTTP_422_UNPROCESSABLE_CONTENT
    return status.HTTP_500_INTERNAL_SERVER_ERROR


def _run(operation: Callable[[], _T]) -> _T:
    try:
        return operation()
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=_http_status_for(error),
            detail=str(error).strip() or type(error).__name__,
        ) from error


def _team_context(team_id: str):
    def resolve():
        team_service.get_team(team_id)
        return research_r3_runtime.build_research_r3_team_context(team_id)

    try:
        return resolve()
    except team_service.TeamNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except team_service.TeamServiceError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(
            status_code=_http_status_for(error),
            detail=str(error).strip() or type(error).__name__,
        ) from error


def _ensure_team_exists(team_id: str, *, existing_only: bool = False) -> None:
    try:
        if existing_only:
            require_existing_team_workspace()
        team_service.assert_team_exists(team_id)
    except team_service.TeamNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except team_service.TeamServiceError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


def _actor(payload: Any) -> Actor:
    return Actor(payload.actorId, Role(payload.role))


@router.get("/research/r3/runtime", response_model=dict[str, Any])
def research_r3_runtime_status() -> dict[str, Any]:
    return research_r3_runtime.research_r3_runtime_status()


@router.get(
    "/teams/{team_id}/research-r3/workflow",
    response_model=ResearchLedgerWorkflowResponse,
)
def research_r3_workflow(request: Request, team_id: str) -> dict[str, Any]:
    """Project the real team-scoped R3 ledger for the live team workflow view."""

    _ensure_team_exists(team_id, existing_only=True)
    return _run(
        lambda: research_ledger_projection.read_research_workflow(
            team_id,
            research_r4=getattr(request.app.state, "research_r4", None),
        )
    )


@router.get(
    "/teams/{team_id}/research-r3/handoff",
    response_model=ResearchHandoffResponse,
)
def research_r3_handoff(request: Request, team_id: str) -> dict[str, Any]:
    """Return the compact, read-only R3 handoff for one existing team."""

    _ensure_team_exists(team_id)
    return _run(
        lambda: research_handoff.read_research_handoff(
            team_id,
            research_r4=getattr(request.app.state, "research_r4", None),
        )
    )


@router.post("/teams/{team_id}/research-r3/evidence")
def research_evidence_search(
    team_id: str, payload: research_evidence.EvidenceQuery,
) -> research_evidence.EvidencePage:
    """Keep draft task text out of URLs and access logs."""
    _ensure_team_exists(team_id)
    return _run(lambda: research_evidence.read_evidence(team_id, payload))


@router.get("/teams/{team_id}/research-r3/history")
def research_history(team_id: str) -> research_history_index.Catalog:
    _ensure_team_exists(team_id)
    return _run(lambda: research_history_index.catalog(team_id))


@router.get("/teams/{team_id}/research-r3/history/{number}")
def research_history_detail(team_id: str, number: int) -> research_history_index.Details:
    _ensure_team_exists(team_id)
    return _run(lambda: research_history_index.details(team_id, number))


@router.get(
    "/teams/{team_id}/research-r3/rounds/{round_id}/package",
    response_model=ResearchRoundPackageResponse,
)
def research_r3_round_package_get(team_id: str, round_id: str) -> dict[str, Any]:
    """Return the verified, read-only package index for one research round."""

    _ensure_team_exists(team_id)
    return _run(
        lambda: research_round_package.read_research_round_package(
            team_id,
            round_id,
        )
    )


@router.post(
    "/teams/{team_id}/research-r3/models",
    status_code=status.HTTP_201_CREATED,
    response_model=dict[str, Any],
)
def research_r3_model_register(team_id: str, payload: ResearchR3ModelCreatePayload) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.register_model(
            team_id=team_id,
            operation_id=payload.operationId,
            actor=_actor(payload.actor),
            model_id=payload.modelId,
            name=payload.name,
            description=payload.description,
        )
    )


@router.get("/teams/{team_id}/research-r3/models/{model_id}", response_model=dict[str, Any])
def research_r3_model_get(team_id: str, model_id: str) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(lambda: context.registry.get_model(team_id=team_id, model_id=model_id))


@router.get(
    "/teams/{team_id}/research-r3/models/{model_id}/active-version",
    response_model=dict[str, Any],
)
def research_r3_model_active_version(team_id: str, model_id: str) -> dict[str, Any]:
    context = _team_context(team_id)

    def read() -> dict[str, Any]:
        active = context.registry.get_active_version(team_id=team_id, model_id=model_id)
        return {"teamId": team_id, "modelId": model_id, "activeVersion": active}

    return _run(read)


@router.post(
    "/teams/{team_id}/research-r3/jobs",
    status_code=status.HTTP_201_CREATED,
    response_model=dict[str, Any],
)
def research_r3_job_create(team_id: str, payload: ResearchR3JobCreatePayload) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.create_training_job(
            team_id=team_id,
            operation_id=payload.operationId,
            actor=_actor(payload.actor),
            experiment_id=payload.experimentId,
            round_id=payload.roundId,
            expected_experiment_revision=payload.expectedExperimentRevision,
            code_commit=payload.codeCommit,
            entrypoint=payload.entrypoint,
            environment_fingerprint=payload.environmentFingerprint,
            training_config=payload.trainingConfig,
            data_version=payload.dataVersion,
            base_checkpoint_hash=payload.baseCheckpointHash,
            seed=payload.seed,
            resource_budget=payload.resourceBudget,
            expected_outputs=payload.expectedOutputs,
            failure_criteria=payload.failureCriteria,
        )
    )


@router.get("/teams/{team_id}/research-r3/jobs", response_model=list[dict[str, Any]])
def research_r3_job_list(
    team_id: str,
    job_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    after_job_id: str | None = Query(default=None, alias="afterJobId"),
) -> list[dict[str, Any]]:
    context = _team_context(team_id)
    return _run(
        lambda: context.batch.list_jobs(
            team_id=team_id,
            status=job_status,
            limit=limit,
            after_job_id=after_job_id,
        )
    )


@router.get("/teams/{team_id}/research-r3/jobs/{job_id}", response_model=dict[str, Any])
def research_r3_job_get(team_id: str, job_id: str) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(lambda: context.batch.get_job(team_id=team_id, job_id=job_id))


@router.get(
    "/teams/{team_id}/research-r3/jobs/{job_id}/history",
    response_model=list[dict[str, Any]],
)
def research_r3_job_history(team_id: str, job_id: str) -> list[dict[str, Any]]:
    context = _team_context(team_id)
    return _run(lambda: context.batch.get_job_history(team_id=team_id, job_id=job_id))


@router.post(
    "/teams/{team_id}/research-r3/jobs/{job_id}/cancel",
    response_model=dict[str, Any],
)
def research_r3_job_cancel(
    team_id: str, job_id: str, payload: ResearchR3JobCancelPayload
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.cancel_job(
            team_id=team_id,
            job_id=job_id,
            actor=_actor(payload.actor),
            reason=payload.reason,
        )
    )


@router.get(
    "/teams/{team_id}/research-r3/jobs/{job_id}/artifact-manifest",
    response_model=dict[str, Any],
)
def research_r3_job_artifact_manifest(team_id: str, job_id: str) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(lambda: context.batch.get_artifact_manifest(team_id=team_id, job_id=job_id))


@router.get(
    "/teams/{team_id}/research-r3/jobs/{job_id}/artifacts",
    response_model=list[dict[str, Any]],
)
def research_r3_job_artifacts(team_id: str, job_id: str) -> list[dict[str, Any]]:
    context = _team_context(team_id)
    return _run(lambda: context.batch.list_artifacts(team_id=team_id, job_id=job_id))


@router.get(
    "/teams/{team_id}/research-r3/jobs/{job_id}/artifacts/{artifact_id}",
    response_model=dict[str, Any],
)
def research_r3_job_artifact(team_id: str, job_id: str, artifact_id: str) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.batch.get_artifact(
            team_id=team_id, job_id=job_id, artifact_id=artifact_id
        )
    )


@router.get("/teams/{team_id}/research-r3/jobs/{job_id}/artifacts/{artifact_id}/content")
def research_r3_job_artifact_content(team_id: str, job_id: str, artifact_id: str) -> Response:
    context = _team_context(team_id)

    def read() -> Response:
        snapshot = context.batch.get_artifact(
            team_id=team_id, job_id=job_id, artifact_id=artifact_id
        )
        data = context.batch.read_artifact(
            team_id=team_id, job_id=job_id, artifact_id=artifact_id
        )
        return Response(
            content=data,
            media_type=snapshot["mediaType"],
            headers={
                "ETag": f'"{snapshot["sha256"]}"',
                "X-Content-SHA256": snapshot["sha256"],
            },
        )

    return _run(read)


@router.post(
    "/teams/{team_id}/research-r3/workers",
    status_code=status.HTTP_201_CREATED,
    response_model=dict[str, Any],
)
def research_r3_worker_register(
    team_id: str, payload: ResearchR3WorkerRegisterPayload
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.register_worker(
            team_id=team_id,
            worker_id=payload.workerId,
            actor=_actor(payload.actor),
            capabilities=payload.capabilities,
            lease_ttl_ms=payload.leaseTtlMs,
        )
    )


@router.get(
    "/teams/{team_id}/research-r3/workers/{worker_id}", response_model=dict[str, Any]
)
def research_r3_worker_get(team_id: str, worker_id: str) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(lambda: context.batch.get_worker(team_id=team_id, worker_id=worker_id))


@router.post(
    "/teams/{team_id}/research-r3/workers/{worker_id}/deactivate",
    response_model=dict[str, Any],
)
def research_r3_worker_deactivate(
    team_id: str,
    worker_id: str,
    payload: ResearchR3WorkerDeactivatePayload,
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.batch.deactivate_worker(
            team_id=team_id,
            worker_id=worker_id,
            actor=_actor(payload.actor),
        )
    )


@router.post(
    "/teams/{team_id}/research-r3/jobs/{job_id}/claim", response_model=dict[str, Any]
)
def research_r3_job_claim(
    team_id: str, job_id: str, payload: ResearchR3JobClaimPayload
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.claim_job(
            team_id=team_id, job_id=job_id, worker_id=payload.workerId
        )
    )


@router.post(
    "/teams/{team_id}/research-r3/jobs/{job_id}/heartbeat", response_model=dict[str, Any]
)
def research_r3_job_heartbeat(
    team_id: str, job_id: str, payload: ResearchR3HeartbeatPayload
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.heartbeat(
            team_id=team_id,
            job_id=job_id,
            worker_id=payload.workerId,
            lease_id=payload.leaseId,
            fencing_epoch=payload.fencingEpoch,
        )
    )


@router.post(
    "/teams/{team_id}/research-r3/jobs/{job_id}/fail", response_model=dict[str, Any]
)
def research_r3_job_fail(
    team_id: str, job_id: str, payload: ResearchR3JobFailPayload
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.fail_job(
            team_id=team_id,
            job_id=job_id,
            worker_id=payload.workerId,
            lease_id=payload.leaseId,
            fencing_epoch=payload.fencingEpoch,
            failure_code=payload.failureCode,
            failure_reason=payload.failureReason,
        )
    )


@router.post(
    "/teams/{team_id}/research-r3/jobs/{job_id}/dawn-chunks", response_model=dict[str, Any]
)
def research_r3_job_dawn_chunk(
    team_id: str, job_id: str, payload: ResearchR3DawnChunkPayload
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.run_dawn_chunk(
            team_id=team_id,
            job_id=job_id,
            worker_id=payload.workerId,
            lease_id=payload.leaseId,
            fencing_epoch=payload.fencingEpoch,
            chunk_index=payload.chunkIndex,
        )
    )


@router.post(
    "/teams/{team_id}/research-r3/jobs/{job_id}/execute", response_model=dict[str, Any]
)
def research_r3_job_execute(
    team_id: str, job_id: str, payload: ResearchR3LeasePayload
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.execute_dawn_fixture(
            team_id=team_id,
            job_id=job_id,
            worker_id=payload.workerId,
            lease_id=payload.leaseId,
            fencing_epoch=payload.fencingEpoch,
        )
    )


@router.post(
    "/teams/{team_id}/research-r3/jobs/{job_id}/complete", response_model=dict[str, Any]
)
def research_r3_job_complete(
    team_id: str, job_id: str, payload: ResearchR3LeasePayload
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.complete_dawn_job(
            team_id=team_id,
            job_id=job_id,
            worker_id=payload.workerId,
            lease_id=payload.leaseId,
            fencing_epoch=payload.fencingEpoch,
        )
    )


@router.post(
    "/teams/{team_id}/research-r3/jobs/{job_id}/reconcile", response_model=dict[str, Any]
)
def research_r3_job_reconcile(
    team_id: str, job_id: str, payload: ResearchR3ReconcilePayload
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.reconcile_job_ledger(
            team_id=team_id,
            operation_id=payload.operationId,
            job_id=payload.jobId or job_id,
        )
    )


@router.post(
    "/teams/{team_id}/research-r3/candidates",
    status_code=status.HTTP_201_CREATED,
    response_model=dict[str, Any],
)
def research_r3_candidate_create(
    team_id: str, payload: ResearchR3CandidateCreatePayload
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.create_candidate_from_job(
            team_id=team_id,
            operation_id=payload.operationId,
            actor=_actor(payload.actor),
            model_id=payload.modelId,
            job_id=payload.jobId,
            round_id=payload.roundId,
            expected_job_spec_sha256=payload.expectedJobSpecSha256,
            expected_training_config=payload.expectedTrainingConfig,
            worker_id=payload.workerId,
            lease_id=payload.leaseId,
            fencing_epoch=payload.fencingEpoch,
            architecture=payload.architecture,
            environment=payload.environment,
            tokenizer=payload.tokenizer,
            state_shape=payload.stateShape,
            parent_version_id=payload.parentVersionId,
        )
    )


@router.get(
    "/teams/{team_id}/research-r3/candidates/{version_id}", response_model=dict[str, Any]
)
def research_r3_candidate_get(team_id: str, version_id: str) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(lambda: context.registry.get_version(team_id=team_id, version_id=version_id))


@router.get(
    "/teams/{team_id}/research-r3/candidates/{version_id}/lineage",
    response_model=dict[str, Any],
)
def research_r3_candidate_lineage(team_id: str, version_id: str) -> dict[str, Any]:
    context = _team_context(team_id)

    def read() -> dict[str, Any]:
        lineage = context.registry.list_version_lineage(
            team_id=team_id, version_id=version_id
        )
        return {"teamId": team_id, "versionId": version_id, "lineage": lineage}

    return _run(read)


@router.get(
    "/teams/{team_id}/research-r3/candidates/{version_id}/history",
    response_model=dict[str, Any],
)
def research_r3_candidate_history(team_id: str, version_id: str) -> dict[str, Any]:
    context = _team_context(team_id)

    def read() -> dict[str, Any]:
        history = context.registry.list_version_history(
            team_id=team_id, version_id=version_id
        )
        return {"teamId": team_id, "versionId": version_id, "history": history}

    return _run(read)


@router.post(
    "/teams/{team_id}/research-r3/candidates/{version_id}/evaluations",
    status_code=status.HTTP_201_CREATED,
    response_model=dict[str, Any],
)
def research_r3_evaluation_record(
    team_id: str, version_id: str, payload: ResearchR3EvaluationPayload
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.record_evaluation_report(
            team_id=team_id,
            operation_id=payload.operationId,
            actor=_actor(payload.actor),
            version_id=version_id,
            config_sha256=payload.configSha256,
            dataset_sha256=payload.datasetSha256,
            report_artifacts=payload.reportArtifacts,
            evaluation_id=payload.evaluationId,
            evaluator_session_id=payload.evaluatorSessionId,
            summary=payload.summary,
        )
    )


@router.get(
    "/teams/{team_id}/research-r3/evaluations/{report_id}", response_model=dict[str, Any]
)
def research_r3_evaluation_get(team_id: str, report_id: str) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.registry.get_evaluation_report(team_id=team_id, report_id=report_id)
    )


@router.post(
    "/teams/{team_id}/research-r3/candidates/{version_id}/reviews",
    status_code=status.HTTP_201_CREATED,
    response_model=dict[str, Any],
)
def research_r3_review_submit(
    team_id: str, version_id: str, payload: ResearchR3ReviewPayload
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.submit_independent_review(
            team_id=team_id,
            operation_id=payload.operationId,
            actor=_actor(payload.actor),
            version_id=version_id,
            evaluation_report_id=payload.evaluationReportId,
            verdict=payload.verdict,
            evidence_artifacts=payload.evidenceArtifacts,
            summary=payload.summary,
        )
    )


@router.get(
    "/teams/{team_id}/research-r3/reviews/{review_id}", response_model=dict[str, Any]
)
def research_r3_review_get(team_id: str, review_id: str) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(lambda: context.registry.get_review(team_id=team_id, review_id=review_id))


@router.post(
    "/teams/{team_id}/research-r3/candidates/{version_id}/decision",
    status_code=status.HTTP_201_CREATED,
    response_model=dict[str, Any],
)
def research_r3_decision_record(
    team_id: str, version_id: str, payload: ResearchR3DecisionPayload
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.record_promotion_decision(
            team_id=team_id,
            operation_id=payload.operationId,
            actor=_actor(payload.actor),
            version_id=version_id,
            review_id=payload.reviewId,
            decision=payload.decision,
            reason=payload.reason,
            evidence_artifacts=payload.evidenceArtifacts,
        )
    )


@router.get(
    "/teams/{team_id}/research-r3/candidates/{version_id}/decision",
    response_model=dict[str, Any],
)
def research_r3_decision_get(team_id: str, version_id: str) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.registry.get_promotion_decision(
            team_id=team_id, version_id=version_id
        )
    )


@router.post(
    "/teams/{team_id}/research-r3/models/{model_id}/versions/{version_id}/promote",
    response_model=dict[str, Any],
)
def research_r3_candidate_promote(
    team_id: str,
    model_id: str,
    version_id: str,
    payload: ResearchR3PromotePayload,
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.promote_candidate(
            team_id=team_id,
            operation_id=payload.operationId,
            actor=_actor(payload.actor),
            model_id=model_id,
            version_id=version_id,
            expected_active_version_id=payload.expectedActiveVersionId,
        )
    )


@router.post(
    "/teams/{team_id}/research-r3/models/{model_id}/rollback",
    response_model=dict[str, Any],
)
def research_r3_model_rollback(
    team_id: str, model_id: str, payload: ResearchR3RollbackPayload
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.registry.rollback_model_version(
            team_id=team_id,
            model_id=model_id,
            target_version_id=payload.targetVersionId,
            actor=_actor(payload.actor),
            idempotency_key=f"r3c:{payload.operationId}:rollback",
            expected_active_version_id=payload.expectedActiveVersionId,
            reason=payload.reason,
        )
    )


@router.get(
    "/teams/{team_id}/research-r3/operations/{operation_id}", response_model=dict[str, Any]
)
def research_r3_operation_describe(
    team_id: str,
    operation_id: str,
    job_id: str | None = Query(default=None, alias="jobId"),
) -> dict[str, Any]:
    context = _team_context(team_id)
    return _run(
        lambda: context.coordinator.describe_operation(
            team_id=team_id, operation_id=operation_id, job_id=job_id
        )
    )


@router.get("/teams/{team_id}/research-r3/events", response_model=dict[str, Any])
def research_r3_events(
    team_id: str,
    aggregate_type: str | None = Query(default=None, alias="aggregateType"),
    aggregate_id: str | None = Query(default=None, alias="aggregateId"),
    event_type: str | None = Query(default=None, alias="eventType"),
    after_sequence: int = Query(default=0, ge=0, alias="afterSequence"),
    limit: int = Query(default=200, ge=1, le=2000),
) -> dict[str, Any]:
    context = _team_context(team_id)

    def read() -> dict[str, Any]:
        events = context.registry.list_events(
            team_id=team_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            event_type=event_type,
            after_sequence=after_sequence,
            limit=limit,
        )
        return {"teamId": team_id, "events": events}

    return _run(read)
