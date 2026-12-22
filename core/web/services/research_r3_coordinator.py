"""R3 end-to-end coordinator for research ledger, batch execution and registry.

The coordinator owns no database.  It links the three independent services through
stable operation keys, immutable job metadata and deterministic candidate ids, then
reconciles each service explicitly.  A failed cross-database step is therefore
recoverable by replaying the same operation against the persisted state.
"""

from __future__ import annotations

import contextlib
import hashlib
import inspect
import json
import math
import os
import queue
import re
import shutil
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.web.services.research_batch_service import (
    ResearchBatchError,
    ResearchBatchService,
)
from core.web.services.research_dawn_worker import (
    SCHEMA as DAWN_FIXTURE_SCHEMA,
)
from core.web.services.research_dawn_worker import (
    DawnCpuFixtureProcessError,
    DawnCpuFixtureProtocolError,
    DawnCpuFixtureRunner,
    DawnCpuFixtureTimeout,
)
from core.web.services.research_ledger_service import (
    Actor,
    ResearchLedgerError,
    ResearchLedgerIllegalTransitionError,
    ResearchLedgerNotFoundError,
    ResearchLedgerPermissionError,
    ResearchLedgerRevisionConflictError,
    ResearchLedgerValidationError,
    Role,
)
from core.web.services.research_registry_service import (
    ResearchRegistryError,
    ResearchRegistryNotFoundError,
    ResearchRegistryService,
)

RULE_VERSION = "r3-coordinator-v1"
DAWN_EVIDENCE_SCHEMA = "r3-coordinator.training-evidence.v1"
DAWN_EVIDENCE_KIND_PREFIX = "r3c/training-evidence/"
DAWN_SESSION_KIND = "dawn/session-database"
DAWN_LATEST_SNAPSHOT_KIND = "dawn/latest-snapshot"
DAWN_FILE_KIND_PREFIX = "dawn/file/"
DAWN_REQUIRED_OUTPUT_KINDS = (DAWN_SESSION_KIND, DAWN_LATEST_SNAPSHOT_KIND)
_RECOVERY_DIR = ".r3-coordinator"
_PENDING_TX_SCHEMA = "r3-coordinator.workspace-transaction.v1"
_ACTIVE_WORKSPACE_LOCKS: set[str] = set()
_ACTIVE_WORKSPACE_LOCKS_GUARD = threading.Lock()

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_INSTANCE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_SAFE_JOB_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


class ResearchR3Error(Exception):
    """Base exception for coordinator validation and reconciliation failures."""


class ResearchR3ValidationError(ResearchR3Error):
    """An input or persisted cross-service invariant is not valid."""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class ResearchR3PermissionError(ResearchR3Error):
    """The coordinator command's actor role is not allowed."""

    def __init__(self, message: str, *, reason: str = "role_not_allowed") -> None:
        super().__init__(message)
        self.reason = reason


class ResearchR3SyncError(ResearchR3Error):
    """An explicit cross-database reconciliation step has not converged yet."""

    def __init__(
        self,
        message: str,
        *,
        reason: str,
        snapshot: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.snapshot = dict(snapshot or {})


@dataclass(frozen=True, slots=True)
class _VerifiedJob:
    job: dict[str, Any]
    experiment: dict[str, Any]
    manifest: dict[str, Any]
    registry_manifest: list[dict[str, Any]]
    training_evidence: dict[str, Any]


def _evidence_kind(fencing_epoch: int, chunk_index: int) -> str:
    return f"{DAWN_EVIDENCE_KIND_PREFIX}{fencing_epoch:08d}/{chunk_index:04d}"


def _canonicalize(value: Any, *, path: str = "value") -> Any:
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ResearchR3ValidationError(
                f"{path} must be a finite number", reason="invalid_json"
            )
        return value
    if isinstance(value, (list, tuple)):
        return [
            _canonicalize(item, path=f"{path}[{index}]")
            for index, item in enumerate(value)
        ]
    if isinstance(value, Mapping):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ResearchR3ValidationError(
                    f"{path} object keys must be strings", reason="invalid_json"
                )
            normalized[key] = _canonicalize(item, path=f"{path}.{key}")
        return normalized
    raise ResearchR3ValidationError(
        f"{path} is not a JSON value", reason="invalid_json"
    )


def _canonical_json(value: Any) -> str:
    return json.dumps(
        _canonicalize(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _clean_identifier(value: Any, field: str, *, max_length: int = 128) -> str:
    if not isinstance(value, str):
        raise ResearchR3ValidationError(
            f"{field} must be a string", reason="invalid_identifier"
        )
    normalized = value.strip()
    if not normalized or len(normalized) > max_length:
        raise ResearchR3ValidationError(
            f"{field} length is invalid", reason="invalid_identifier"
        )
    if any(ord(char) < 32 or ord(char) == 127 for char in normalized):
        raise ResearchR3ValidationError(
            f"{field} contains control characters", reason="invalid_identifier"
        )
    return normalized


def _clean_operation_id(value: Any) -> str:
    operation_id = _clean_identifier(value, "operation_id", max_length=160)
    if any(char.isspace() for char in operation_id):
        raise ResearchR3ValidationError(
            "operation_id must not contain whitespace", reason="invalid_identifier"
        )
    return operation_id


def _clean_positive_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ResearchR3ValidationError(
            f"{field} must be a positive integer", reason="invalid_number"
        )
    return value


def _clean_non_negative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ResearchR3ValidationError(
            f"{field} must be a nonnegative integer", reason="invalid_number"
        )
    return value


def _normalize_actor(actor: Any) -> Actor:
    if isinstance(actor, Actor):
        actor_id, raw_role = actor.actor_id, actor.role
    elif isinstance(actor, Mapping):
        actor_id = actor.get("actorId", actor.get("actor_id"))
        raw_role = actor.get("role")
    else:
        raise ResearchR3ValidationError(
            "actor must be Actor or an actor mapping", reason="invalid_actor"
        )
    role = raw_role.value if isinstance(raw_role, Role) else raw_role
    return Actor(
        _clean_identifier(actor_id, "actor.actorId", max_length=256),
        _clean_identifier(role, "actor.role", max_length=64),
    )


def _normalize_sha256(value: Any, field: str) -> str:
    normalized = _clean_identifier(value, field, max_length=64).lower()
    if not _SHA256_RE.fullmatch(normalized):
        raise ResearchR3ValidationError(
            f"{field} must be a 64-character SHA-256", reason="invalid_sha256"
        )
    return normalized


def _operation_key(operation_id: str, stage: str) -> str:
    return f"r3c:{operation_id}:{stage}"


def _operation_digest(team_id: str, operation_id: str) -> str:
    return _sha256_text(f"{team_id}\x00{operation_id}")


def _candidate_version_id(team_id: str, operation_id: str) -> str:
    return f"r3c-{_operation_digest(team_id, operation_id)[:32]}"


def _default_evaluation_id(team_id: str, operation_id: str) -> str:
    return f"r3c-eval-{_operation_digest(team_id, operation_id)[:24]}"


def _default_evaluator_session_id(team_id: str, operation_id: str) -> str:
    return f"r3c-session-{_operation_digest(team_id, operation_id)[:24]}"


def make_dawn_cpu_fixture_config(
    *,
    instance_id: str,
    total_steps: int,
    chunk_steps: int | None = None,
    timeout_seconds: float = 90.0,
) -> dict[str, Any]:
    """Build the immutable training config consumed by the Dawn CPU fixture."""

    instance = _clean_identifier(instance_id, "instance_id", max_length=128)
    if ".." in instance or _INSTANCE_ID_RE.fullmatch(instance) is None:
        raise ResearchR3ValidationError(
            "instance_id is not safe", reason="invalid_dawn_config"
        )
    total = _clean_positive_int(total_steps, "total_steps")
    chunk = (
        total
        if chunk_steps is None
        else _clean_positive_int(chunk_steps, "chunk_steps")
    )
    if isinstance(timeout_seconds, bool) or not isinstance(
        timeout_seconds, (int, float)
    ):
        raise ResearchR3ValidationError(
            "timeout_seconds must be a positive number", reason="invalid_dawn_config"
        )
    timeout = float(timeout_seconds)
    if not math.isfinite(timeout) or timeout <= 0:
        raise ResearchR3ValidationError(
            "timeout_seconds must be a positive number", reason="invalid_dawn_config"
        )
    return {
        "instanceId": instance,
        "totalSteps": total,
        "chunkSteps": chunk,
        "timeoutSeconds": timeout,
    }


def _validate_dawn_config(training_config: Mapping[str, Any]) -> dict[str, Any]:
    unknown_top_level = set(training_config) - {"dawnCpuFixture"}
    if unknown_top_level:
        raise ResearchR3ValidationError(
            "training config contains fields unsupported by the Dawn fixture: "
            f"{sorted(unknown_top_level)}",
            reason="invalid_dawn_config",
        )
    raw = training_config.get("dawnCpuFixture")
    if not isinstance(raw, Mapping):
        raise ResearchR3ValidationError(
            "training config lacks dawnCpuFixture", reason="dawn_config_missing"
        )
    unknown = set(raw) - {"instanceId", "totalSteps", "chunkSteps", "timeoutSeconds"}
    if unknown:
        raise ResearchR3ValidationError(
            f"dawnCpuFixture contains unknown fields: {sorted(unknown)}",
            reason="invalid_dawn_config",
        )
    return make_dawn_cpu_fixture_config(
        instance_id=raw.get("instanceId"),
        total_steps=raw.get("totalSteps"),
        chunk_steps=raw.get("chunkSteps"),
        timeout_seconds=raw.get("timeoutSeconds", 90.0),
    )


def _parse_job_snapshot(
    job: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    if not isinstance(job, Mapping):
        raise ResearchR3ValidationError(
            "job snapshot must be an object", reason="invalid_job"
        )
    spec = job.get("spec")
    if not isinstance(spec, Mapping):
        raise ResearchR3ValidationError(
            "job snapshot lacks an immutable spec", reason="invalid_job"
        )
    normalized_spec = _canonicalize(spec)
    actual_hash = _sha256_text(_canonical_json(normalized_spec))
    if actual_hash != job.get("specHash"):
        raise ResearchR3ValidationError(
            "job spec does not match its specHash", reason="spec_hash_mismatch"
        )
    if normalized_spec.get("teamId") != job.get("teamId") or normalized_spec.get(
        "experimentId"
    ) != job.get("experimentId"):
        raise ResearchR3ValidationError(
            "job snapshot and immutable spec differ", reason="job_spec_mismatch"
        )
    config = normalized_spec.get("config")
    if not isinstance(config, dict):
        raise ResearchR3ValidationError(
            "job spec lacks coordinator config envelope",
            reason="coordinator_config_missing",
        )
    coordinator = config.get("coordinator")
    training = config.get("training")
    if not isinstance(coordinator, dict) or not isinstance(training, dict):
        raise ResearchR3ValidationError(
            "job spec must contain coordinator and training config",
            reason="coordinator_config_missing",
        )
    operation_id = _clean_operation_id(coordinator.get("operationId"))
    _clean_identifier(coordinator.get("roundId"), "coordinator.roundId")
    _normalize_sha256(coordinator.get("requestDigest"), "coordinator.requestDigest")
    coordinator["operationId"] = operation_id
    return normalized_spec, training, coordinator


def _expected_output_kinds(expected_outputs: Any) -> set[str]:
    if not isinstance(expected_outputs, (list, tuple)):
        return set()
    kinds: set[str] = set()
    for item in expected_outputs:
        if isinstance(item, str):
            kinds.add(item)
        elif isinstance(item, Mapping):
            kind = item.get("kind", item.get("name"))
            if isinstance(kind, str):
                kinds.add(kind)
    return kinds


def _manifest_hash(artifacts: Sequence[Mapping[str, Any]]) -> str:
    canonical = [
        {
            "artifactId": item["artifactId"],
            "kind": item["kind"],
            "mediaType": item["mediaType"],
            "sha256": item["sha256"],
            "sizeBytes": item["sizeBytes"],
            "relativePath": item["relativePath"],
            "specHash": item["specHash"],
            "workerId": item["workerId"],
            "leaseId": item["leaseId"],
            "fencingEpoch": item["fencingEpoch"],
        }
        for item in sorted(artifacts, key=lambda value: value["kind"])
    ]
    return _sha256_text(_canonical_json(canonical))


def _registry_artifact_type(kind: str) -> str:
    if kind.startswith(DAWN_EVIDENCE_KIND_PREFIX):
        return "training-evidence"
    return "training-artifact"


def _media_type_for_path(relative_path: str) -> str:
    lowered = relative_path.lower()
    if lowered.endswith(".json"):
        return "application/json"
    if ".sqlite3" in lowered:
        return "application/vnd.sqlite3"
    return "application/octet-stream"


def _json_loads_strict(raw: bytes) -> Any:
    def reject_constant(value: str) -> Any:
        raise ValueError(f"non-finite JSON constant: {value}")

    try:
        return json.loads(raw.decode("utf-8"), parse_constant=reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise ResearchR3ValidationError(
            f"training evidence is not valid JSON: {error}",
            reason="training_evidence_invalid",
        ) from error


class ResearchR3Coordinator:
    """Coordinate existing R1, batch and registry public APIs without a fourth store."""

    def __init__(
        self,
        *,
        ledger: Any,
        batch: ResearchBatchService,
        registry: ResearchRegistryService,
        runner: DawnCpuFixtureRunner | None = None,
        workspace_root: str | Path | None = None,
    ) -> None:
        self._ledger = ledger
        self._batch = batch
        self._registry = registry
        self._runner = runner
        self._workspace_root = (
            Path(workspace_root).expanduser().resolve(strict=False)
            if workspace_root is not None
            else None
        )

    # ------------------------------------------------------------------
    # Models, jobs and worker leases
    # ------------------------------------------------------------------

    def register_model(
        self,
        *,
        team_id: str,
        operation_id: str,
        actor: Actor,
        model_id: str,
        name: str,
        description: str = "",
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        operation = _clean_operation_id(operation_id)
        return self._registry.register_model(
            team_id=team,
            actor=actor,
            idempotency_key=_operation_key(operation, "model"),
            model_id=model_id,
            name=name,
            description=description,
        )

    def create_training_job(
        self,
        *,
        team_id: str,
        operation_id: str,
        actor: Actor,
        experiment_id: str,
        round_id: str,
        expected_experiment_revision: int,
        code_commit: str,
        entrypoint: Any,
        environment_fingerprint: Any,
        training_config: Mapping[str, Any],
        data_version: Any,
        base_checkpoint_hash: str,
        seed: int,
        resource_budget: Mapping[str, Any],
        expected_outputs: Any,
        failure_criteria: Mapping[str, Any],
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        operation = _clean_operation_id(operation_id)
        normalized_actor = _normalize_actor(actor)
        if normalized_actor.role != Role.EXECUTOR.value:
            raise ResearchR3PermissionError("只有 executor 可以创建批处理作业")
        experiment = _clean_identifier(experiment_id, "experiment_id")
        round_value = _clean_identifier(round_id, "round_id")
        revision = _clean_positive_int(
            expected_experiment_revision, "expected_experiment_revision"
        )
        normalized_training = _canonicalize(training_config, path="training_config")
        if not isinstance(normalized_training, dict) or not normalized_training:
            raise ResearchR3ValidationError(
                "training_config must be a nonempty object", reason="invalid_config"
            )
        _validate_dawn_config(normalized_training)
        missing = set(DAWN_REQUIRED_OUTPUT_KINDS) - _expected_output_kinds(
            expected_outputs
        )
        if missing:
            raise ResearchR3ValidationError(
                f"expected_outputs lacks Dawn outputs: {sorted(missing)}",
                reason="dawn_expected_outputs_missing",
            )

        request_fields = {
            "actor": {
                "actorId": normalized_actor.actor_id,
                "role": normalized_actor.role,
            },
            "experimentId": experiment,
            "roundId": round_value,
            "expectedExperimentRevision": revision,
            "codeCommit": code_commit,
            "entrypoint": entrypoint,
            "environmentFingerprint": environment_fingerprint,
            "trainingConfig": normalized_training,
            "dataVersion": data_version,
            "baseCheckpointHash": base_checkpoint_hash,
            "seed": seed,
            "resourceBudget": resource_budget,
            "expectedOutputs": expected_outputs,
            "failureCriteria": failure_criteria,
        }
        request_digest = _sha256_text(
            _canonical_json(
                {"command": "create_training_job", "fields": request_fields}
            )
        )
        existing = self._find_job_for_operation(team, operation)
        if existing is not None:
            _spec, _training, coordinator = _parse_job_snapshot(existing)
            if coordinator["requestDigest"] != request_digest:
                raise ResearchR3ValidationError(
                    "operation_id is already bound to a different job request",
                    reason="operation_id_conflict",
                )
            self._load_experiment_context(
                existing, team_id=team, expected_round_id=round_value
            )
            return existing

        experiment_record = self._load_experiment_for_job_create(
            team_id=team,
            experiment_id=experiment,
            round_id=round_value,
            expected_revision=revision,
        )
        wrapped_config = {
            "coordinator": {
                "operationId": operation,
                "roundId": round_value,
                "requestDigest": request_digest,
            },
            "training": normalized_training,
        }
        approval_evidence = {
            "teamId": team,
            "experimentId": experiment,
            "experimentRevision": revision,
            "experimentStatus": experiment_record["status"],
            "approvedBy": experiment_record.get("approvedBy"),
            "approvedRole": experiment_record.get("approvedRole"),
            "approvedAt": experiment_record.get("approvedAt"),
            "specDigest": experiment_record.get("specDigest"),
        }
        job = self._batch.create_job(
            team_id=team,
            actor=normalized_actor,
            idempotency_key=_operation_key(operation, "job"),
            experiment_id=experiment,
            expected_experiment_revision=revision,
            code_commit=code_commit,
            entrypoint=entrypoint,
            environment_fingerprint=environment_fingerprint,
            config=wrapped_config,
            data_version=data_version,
            base_checkpoint_hash=base_checkpoint_hash,
            seed=seed,
            resource_budget=resource_budget,
            expected_outputs=expected_outputs,
            failure_criteria=failure_criteria,
            approval_evidence=approval_evidence,
        )
        self._load_experiment_context(job, team_id=team, expected_round_id=round_value)
        return job

    def register_worker(
        self,
        *,
        team_id: str,
        worker_id: str,
        actor: Actor,
        capabilities: list[str] | tuple[str, ...] = (),
        lease_ttl_ms: int = 30_000,
    ) -> dict[str, Any]:
        return self._batch.register_worker(
            team_id=team_id,
            worker_id=worker_id,
            actor=actor,
            capabilities=capabilities,
            lease_ttl_ms=lease_ttl_ms,
        )

    def claim_job(self, *, team_id: str, job_id: str, worker_id: str) -> dict[str, Any]:
        return self._batch.claim_job(
            team_id=team_id, job_id=job_id, worker_id=worker_id
        )

    def heartbeat(
        self,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
    ) -> dict[str, Any]:
        return self._batch.heartbeat(
            team_id=team_id,
            job_id=job_id,
            worker_id=worker_id,
            lease_id=lease_id,
            fencing_epoch=fencing_epoch,
        )

    def fail_job(
        self,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
        failure_code: str,
        failure_reason: str,
    ) -> dict[str, Any]:
        return self._batch.fail_job(
            team_id=team_id,
            job_id=job_id,
            worker_id=worker_id,
            lease_id=lease_id,
            fencing_epoch=fencing_epoch,
            failure_code=failure_code,
            failure_reason=failure_reason,
        )

    def cancel_job(
        self,
        *,
        team_id: str,
        job_id: str,
        actor: Actor,
        reason: str = "cancelled",
    ) -> dict[str, Any]:
        return self._batch.cancel_job(
            team_id=team_id, job_id=job_id, actor=actor, reason=reason
        )

    # ------------------------------------------------------------------
    # Dawn CPU fixture execution
    # ------------------------------------------------------------------

    def run_dawn_chunk(
        self,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
        chunk_index: int | None = None,
    ) -> dict[str, Any]:
        """Execute or replay one fixed-step chunk for the active lease.

        ``chunk_index`` makes retries explicit. When omitted, the next
        unrecorded chunk is selected; callers that may retry a completed
        request should pass the same one-based index again.
        """
        runner, workspace_root = self._require_runner()
        team = _clean_identifier(team_id, "team_id")
        job_value = _clean_identifier(job_id, "job_id")
        # Heartbeat first so stale workers fail through the batch lease semantics.
        self._batch.heartbeat(
            team_id=team,
            job_id=job_value,
            worker_id=worker_id,
            lease_id=lease_id,
            fencing_epoch=fencing_epoch,
        )
        job = self._batch.get_job(team_id=team, job_id=job_value)
        _spec, training, coordinator = _parse_job_snapshot(job)
        self._load_experiment_context(job, team_id=team)
        dawn = _validate_dawn_config(training)
        if job["status"] != "running":
            raise ResearchR3ValidationError(
                f"job status {job['status']} cannot execute Dawn fixture steps",
                reason="job_not_running",
            )
        artifacts = self._batch.list_artifacts(team_id=team, job_id=job_value)
        records, summary = self._verify_training_evidence(
            job=job,
            training=training,
            artifacts=artifacts,
            require_total=False,
        )
        workspace = self._workspace_for(job_value, workspace_root, runner)
        with self._workspace_guard(workspace_root, job_value):
            by_chunk = {item["chunkIndex"]: item for item in records}
            self._recover_pending_workspace(
                workspace_root=workspace_root,
                job_id=job_value,
                workspace=workspace,
                records_by_chunk=by_chunk,
            )
            requested_chunk = (
                len(records) + 1
                if chunk_index is None
                else _clean_positive_int(chunk_index, "chunk_index")
            )
            if requested_chunk > len(records) + 1:
                raise ResearchR3ValidationError(
                    "chunk_index skips an unrecorded Dawn chunk",
                    reason="chunk_order",
                )
            record = by_chunk.get(requested_chunk)
            if record is not None:
                if record["fencingEpoch"] == fencing_epoch and (
                    record["workerId"] != worker_id or record["leaseId"] != lease_id
                ):
                    raise ResearchR3ValidationError(
                        "fencing epoch is bound to a different lease",
                        reason="stale_epoch",
                    )
                return {
                    "job": job,
                    "evidence": record["document"],
                    "evidenceArtifact": record["artifact"],
                    "plan": {
                        "completedBefore": record["dawn"]["before"]["completed_reads"],
                        "stepsThisRun": record["dawn"]["steps"],
                        "completedAfter": record["dawn"]["after"]["completed_reads"],
                        "totalSteps": dawn["totalSteps"],
                    },
                    "reused": True,
                    "readyToComplete": record["dawn"]["after"]["completed_reads"]
                    >= dawn["totalSteps"],
                }
            if requested_chunk != len(records) + 1:
                raise ResearchR3ValidationError(
                    "chunk_index is not the next Dawn chunk", reason="chunk_order"
                )
            completed_before = summary["completedReads"]
            if completed_before >= dawn["totalSteps"]:
                return {
                    "job": job,
                    "evidence": None,
                    "evidenceArtifact": None,
                    "plan": {
                        "completedBefore": completed_before,
                        "stepsThisRun": 0,
                        "completedAfter": completed_before,
                        "totalSteps": dawn["totalSteps"],
                    },
                    "reused": False,
                    "readyToComplete": True,
                }

            if completed_before == 0 and workspace.exists():
                existing_files = [
                    item for item in workspace.rglob("*") if item.is_file()
                ]
                if existing_files:
                    raise ResearchR3ValidationError(
                        "fresh Dawn workspace is not empty",
                        reason="workspace_not_clean",
                    )
            steps = min(dawn["chunkSteps"], dawn["totalSteps"] - completed_before)
            worker = self._batch.get_worker(team_id=team, worker_id=worker_id)
            chunk_index = len(records) + 1
            self._begin_workspace_transaction(
                workspace_root=workspace_root,
                job_id=job_value,
                workspace=workspace,
                chunk_index=chunk_index,
                completed_before=completed_before,
            )
            try:
                try:
                    fixture_run = self._run_fixture_with_heartbeats(
                        runner=runner,
                        workspace=workspace,
                        instance_id=dawn["instanceId"],
                        steps=steps,
                        timeout_seconds=dawn["timeoutSeconds"],
                        team_id=team,
                        job_id=job_value,
                        worker_id=worker_id,
                        lease_id=lease_id,
                        fencing_epoch=fencing_epoch,
                        lease_ttl_ms=int(worker["leaseTtlMs"]),
                    )
                except (
                    DawnCpuFixtureTimeout,
                    DawnCpuFixtureProcessError,
                    DawnCpuFixtureProtocolError,
                ) as error:
                    self._best_effort_fail(
                        team_id=team,
                        job_id=job_value,
                        worker_id=worker_id,
                        lease_id=lease_id,
                        fencing_epoch=fencing_epoch,
                        code=type(error).__name__,
                        reason=str(error),
                    )
                    raise
                dawn_evidence = fixture_run.to_dict()
                self._validate_dawn_run_document(
                    dawn_evidence,
                    instance_id=dawn["instanceId"],
                    expected_steps=steps,
                )
                previous = summary.get("lastState")
                self._assert_resume_continuity(dawn_evidence, previous)
                self._verify_workspace_files(workspace, dawn_evidence["artifacts"])
                document = {
                    "schema": DAWN_EVIDENCE_SCHEMA,
                    "ruleVersion": RULE_VERSION,
                    "teamId": team,
                    "operationId": coordinator["operationId"],
                    "jobId": job_value,
                    "jobSpecSha256": job["specHash"],
                    "workerId": worker_id,
                    "leaseId": lease_id,
                    "fencingEpoch": fencing_epoch,
                    "chunkIndex": chunk_index,
                    "dawn": dawn_evidence,
                }
                encoded = _canonical_json(document).encode("utf-8")
                self._batch.heartbeat(
                    team_id=team,
                    job_id=job_value,
                    worker_id=worker_id,
                    lease_id=lease_id,
                    fencing_epoch=fencing_epoch,
                )
                artifact = self._batch.publish_artifact(
                    team_id=team,
                    job_id=job_value,
                    worker_id=worker_id,
                    lease_id=lease_id,
                    fencing_epoch=fencing_epoch,
                    kind=_evidence_kind(fencing_epoch, chunk_index),
                    source=encoded,
                    media_type="application/json",
                    expected_sha256=_sha256_text(_canonical_json(document)),
                )
            except BaseException:
                self._reconcile_failed_chunk(
                    team_id=team,
                    job=job,
                    training=training,
                    workspace_root=workspace_root,
                    job_id=job_value,
                    workspace=workspace,
                )
                raise
            self._finish_workspace_transaction(workspace_root, job_value)
            refreshed = self._batch.get_job(team_id=team, job_id=job_value)
            return {
                "job": refreshed,
                "evidence": document,
                "evidenceArtifact": artifact,
                "plan": {
                    "completedBefore": dawn_evidence["before"]["completed_reads"],
                    "stepsThisRun": steps,
                    "completedAfter": dawn_evidence["after"]["completed_reads"],
                    "totalSteps": dawn["totalSteps"],
                },
                "reused": False,
                "readyToComplete": dawn_evidence["after"]["completed_reads"]
                >= dawn["totalSteps"],
            }

    def execute_dawn_fixture(
        self,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
    ) -> dict[str, Any]:
        target_chunk = 1
        while True:
            job = self._batch.get_job(team_id=team_id, job_id=job_id)
            if job["status"] == "succeeded":
                return self.complete_dawn_job(
                    team_id=team_id,
                    job_id=job_id,
                    worker_id=worker_id,
                    lease_id=lease_id,
                    fencing_epoch=fencing_epoch,
                )
            result = self.run_dawn_chunk(
                team_id=team_id,
                job_id=job_id,
                worker_id=worker_id,
                lease_id=lease_id,
                fencing_epoch=fencing_epoch,
                chunk_index=target_chunk,
            )
            if result["readyToComplete"]:
                return self.complete_dawn_job(
                    team_id=team_id,
                    job_id=job_id,
                    worker_id=worker_id,
                    lease_id=lease_id,
                    fencing_epoch=fencing_epoch,
                )
            target_chunk += 1

    def _run_fixture_with_heartbeats(
        self,
        *,
        runner: DawnCpuFixtureRunner,
        workspace: Path,
        instance_id: str,
        steps: int,
        timeout_seconds: float,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
        lease_ttl_ms: int,
    ) -> Any:
        """Run the blocking fixture while renewing the worker lease in time.

        A Dawn chunk can legitimately outlive the initial TTL.  The child is
        therefore launched on a daemon thread and the calling thread renews
        the active lease at one third of the TTL.  If renewal fails (expired,
        reclaimed or cancelled lease), the error propagates before any
        evidence or final artifact is published.
        """

        outcome: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)
        cancel_event = threading.Event()
        try:
            parameters = inspect.signature(runner.run).parameters
            supports_cancel = "cancel_event" in parameters or any(
                item.kind is inspect.Parameter.VAR_KEYWORD
                for item in parameters.values()
            )
        except (TypeError, ValueError):
            supports_cancel = False

        def execute() -> None:
            try:
                if supports_cancel:
                    result = runner.run(
                        workspace,
                        instance_id,
                        steps,
                        timeout_seconds,
                        cancel_event=cancel_event,
                    )
                else:
                    result = runner.run(
                        workspace,
                        instance_id,
                        steps,
                        timeout_seconds,
                    )
                outcome.put((True, result))
            except BaseException as error:  # noqa: BLE001 - re-raised by owner
                outcome.put((False, error))

        thread = threading.Thread(
            target=execute,
            name=f"research-r3-dawn-{job_id}",
            daemon=True,
        )
        thread.start()
        interval = max(0.001, min(lease_ttl_ms / 3000.0, 10.0))
        try:
            while True:
                try:
                    succeeded, payload = outcome.get(timeout=interval)
                    break
                except queue.Empty:
                    self._batch.heartbeat(
                        team_id=team_id,
                        job_id=job_id,
                        worker_id=worker_id,
                        lease_id=lease_id,
                        fencing_epoch=fencing_epoch,
                    )
        except BaseException:
            cancel_event.set()
            # Never touch or unlock the workspace while the old writer thread
            # may still be alive.  The real runner polls cancel_event and kills
            # its child; non-cancellable test doubles finish their bounded run.
            thread.join()
            raise
        thread.join(timeout=1.0)
        if not succeeded:
            raise payload
        return payload

    def complete_dawn_job(
        self,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        job_value = _clean_identifier(job_id, "job_id")
        job = self._batch.get_job(team_id=team, job_id=job_value)
        _spec, training, _coordinator = _parse_job_snapshot(job)
        self._load_experiment_context(job, team_id=team)
        _validate_dawn_config(training)
        if job["status"] == "succeeded":
            self._verify_completion_lease(
                job,
                worker_id=worker_id,
                lease_id=lease_id,
                fencing_epoch=fencing_epoch,
            )
            return self._completion_receipt(
                team,
                job_value,
                worker_id=worker_id,
                lease_id=lease_id,
                fencing_epoch=fencing_epoch,
            )
        runner, workspace_root = self._require_runner()
        if job["status"] != "running":
            raise ResearchR3ValidationError(
                f"job status {job['status']} cannot complete",
                reason="job_not_running",
            )
        self._batch.heartbeat(
            team_id=team,
            job_id=job_value,
            worker_id=worker_id,
            lease_id=lease_id,
            fencing_epoch=fencing_epoch,
        )
        artifacts = self._batch.list_artifacts(team_id=team, job_id=job_value)
        for artifact in artifacts:
            kind = artifact.get("kind")
            if not isinstance(kind, str) or not _coordinator_artifact_kind(kind):
                raise ResearchR3ValidationError(
                    f"unexpected artifact kind for R3 job: {kind!r}",
                    reason="artifact_kind_unexpected",
                )
        records, _summary = self._verify_training_evidence(
            job=job,
            training=training,
            artifacts=artifacts,
            require_total=True,
        )
        if not records:
            raise ResearchR3ValidationError(
                "Dawn execution has no persisted evidence",
                reason="incomplete_execution",
            )
        final_dawn = records[-1]["dawn"]
        workspace = self._workspace_for(job_value, workspace_root, runner)
        self._verify_workspace_files(workspace, final_dawn["artifacts"])
        existing_by_kind = {item["kind"]: item for item in artifacts}
        latest_snapshot = self._latest_snapshot_path(
            final_dawn["artifacts"], final_dawn["after"]["revision"]
        )
        for item in sorted(final_dawn["artifacts"], key=lambda value: value["path"]):
            relative_path = item["path"]
            path = workspace.joinpath(*relative_path.split("/"))
            data = path.read_bytes()
            actual_sha = hashlib.sha256(data).hexdigest()
            if actual_sha != item["sha256"] or len(data) != item["size"]:
                raise ResearchR3ValidationError(
                    f"Dawn artifact changed before publication: {relative_path}",
                    reason="workspace_artifact_mismatch",
                )
            if relative_path == "session/session.sqlite3":
                kind = DAWN_SESSION_KIND
            elif relative_path == latest_snapshot:
                kind = DAWN_LATEST_SNAPSHOT_KIND
            else:
                kind = f"{DAWN_FILE_KIND_PREFIX}{relative_path}"
            media_type = _media_type_for_path(relative_path)
            existing = existing_by_kind.get(kind)
            if existing is not None:
                if (
                    existing["sha256"] != actual_sha
                    or existing["sizeBytes"] != len(data)
                    or existing["mediaType"] != media_type
                ):
                    raise ResearchR3ValidationError(
                        f"final artifact kind conflicts with prior content: {kind}",
                        reason="final_artifact_conflict",
                    )
                self._batch.verify_artifact(existing)
                continue
            self._batch.heartbeat(
                team_id=team,
                job_id=job_value,
                worker_id=worker_id,
                lease_id=lease_id,
                fencing_epoch=fencing_epoch,
            )
            published = self._batch.publish_artifact(
                team_id=team,
                job_id=job_value,
                worker_id=worker_id,
                lease_id=lease_id,
                fencing_epoch=fencing_epoch,
                kind=kind,
                source=data,
                media_type=media_type,
                expected_sha256=actual_sha,
            )
            existing_by_kind[kind] = published
        self._batch.heartbeat(
            team_id=team,
            job_id=job_value,
            worker_id=worker_id,
            lease_id=lease_id,
            fencing_epoch=fencing_epoch,
        )
        self._batch.complete_job(
            team_id=team,
            job_id=job_value,
            worker_id=worker_id,
            lease_id=lease_id,
            fencing_epoch=fencing_epoch,
        )
        return self._completion_receipt(
            team,
            job_value,
            worker_id=worker_id,
            lease_id=lease_id,
            fencing_epoch=fencing_epoch,
        )

    # ------------------------------------------------------------------
    # Registry stages with batch re-verification before every write
    # ------------------------------------------------------------------

    def create_candidate_from_job(
        self,
        *,
        team_id: str,
        operation_id: str,
        actor: Actor,
        model_id: str,
        job_id: str,
        round_id: str,
        expected_job_spec_sha256: str,
        expected_training_config: Mapping[str, Any],
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
        architecture: Any,
        environment: Any,
        tokenizer: Any,
        state_shape: Any,
        parent_version_id: str | None = None,
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        operation = _clean_operation_id(operation_id)
        normalized_actor = _normalize_actor(actor)
        if normalized_actor.role != Role.EXECUTOR.value:
            raise ResearchR3PermissionError("只有 executor 可以创建候选版本")
        verified = self._verify_job_for_candidate(
            team_id=team,
            job_id=job_id,
            expected_round_id=round_id,
            expected_spec_hash=_normalize_sha256(
                expected_job_spec_sha256, "expected_job_spec_sha256"
            ),
            expected_training_config=expected_training_config,
            completion_lease={
                "worker_id": worker_id,
                "lease_id": lease_id,
                "fencing_epoch": fencing_epoch,
            },
        )
        _spec, _training, coordinator = _parse_job_snapshot(verified.job)
        if coordinator["operationId"] != operation:
            raise ResearchR3ValidationError(
                "operation_id differs from the persisted job operation",
                reason="operation_mismatch",
            )
        worker = self._batch.get_worker(team_id=team, worker_id=worker_id)
        training_run = {
            "operationId": operation,
            "batchJobId": verified.job["jobId"],
            "jobSpecSha256": verified.job["specHash"],
            "completionLeaseId": lease_id,
            "completionFencingEpoch": fencing_epoch,
            "initial": verified.training_evidence["initial"],
            "final": verified.training_evidence["final"],
            "attempts": verified.training_evidence["attempts"],
        }
        environment_payload = {
            "declared": _canonicalize(environment, path="environment"),
            "trainingRun": training_run,
        }
        return self._registry.create_candidate(
            team_id=team,
            actor=normalized_actor,
            idempotency_key=_operation_key(operation, "candidate"),
            model_id=model_id,
            training_job_id=verified.job["jobId"],
            job_spec_sha256=verified.job["specHash"],
            artifact_manifest=verified.registry_manifest,
            architecture=architecture,
            environment=environment_payload,
            tokenizer=tokenizer,
            state_shape=state_shape,
            version_id=_candidate_version_id(team, operation),
            parent_version_id=parent_version_id,
            training_executor_id=worker["actorId"],
            training_executor_role=worker["actorRole"],
            experiment_id=verified.job["experimentId"],
        )

    def record_evaluation_report(
        self,
        *,
        team_id: str,
        operation_id: str,
        actor: Actor,
        version_id: str,
        config_sha256: str,
        dataset_sha256: str,
        report_artifacts: Any,
        evaluation_id: str | None = None,
        evaluator_session_id: str | None = None,
        summary: str = "",
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        operation = _clean_operation_id(operation_id)
        normalized_actor = _normalize_actor(actor)
        candidate, verified = self._verify_candidate_job(
            team_id=team, version_id=version_id, expected_operation_id=operation
        )
        del candidate
        normalized_reports = self._verify_declared_artifacts(
            report_artifacts, allow_empty=False
        )
        return self._registry.record_evaluation_report(
            team_id=team,
            actor=normalized_actor,
            idempotency_key=_operation_key(operation, "evaluation"),
            version_id=version_id,
            training_job_id=verified.job["jobId"],
            job_spec_sha256=verified.job["specHash"],
            evaluation_job_id=evaluation_id or _default_evaluation_id(team, operation),
            evaluator_id=normalized_actor.actor_id,
            evaluator_session_id=evaluator_session_id
            or _default_evaluator_session_id(team, operation),
            config_sha256=_normalize_sha256(config_sha256, "config_sha256"),
            dataset_sha256=_normalize_sha256(dataset_sha256, "dataset_sha256"),
            report_artifact=normalized_reports,
            summary=summary,
        )

    def submit_independent_review(
        self,
        *,
        team_id: str,
        operation_id: str,
        actor: Actor,
        version_id: str,
        evaluation_report_id: str,
        verdict: str,
        evidence_artifacts: Any,
        summary: str = "",
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        operation = _clean_operation_id(operation_id)
        normalized_actor = _normalize_actor(actor)
        _candidate, verified = self._verify_candidate_job(
            team_id=team, version_id=version_id, expected_operation_id=operation
        )
        try:
            report = self._registry.get_evaluation_report(
                team_id=team, report_id=evaluation_report_id
            )
        except ResearchRegistryError as error:
            raise ResearchR3ValidationError(
                "evaluation report does not exist", reason="report_not_found"
            ) from error
        if (
            report.get("versionId") != version_id
            or report.get("trainingJobId") != verified.job["jobId"]
            or report.get("jobSpecSha256") != verified.job["specHash"]
        ):
            raise ResearchR3ValidationError(
                "evaluation report is not bound to the verified job",
                reason="report_job_mismatch",
            )
        normalized_evidence = self._verify_declared_artifacts(
            evidence_artifacts, allow_empty=False
        )
        return self._registry.submit_independent_review(
            team_id=team,
            actor=normalized_actor,
            idempotency_key=_operation_key(operation, "review"),
            version_id=version_id,
            evaluation_report_id=evaluation_report_id,
            verdict=verdict,
            evidence_artifacts=normalized_evidence,
            summary=summary,
        )

    def record_promotion_decision(
        self,
        *,
        team_id: str,
        operation_id: str,
        actor: Actor,
        version_id: str,
        review_id: str,
        decision: str,
        reason: str = "",
        evidence_artifacts: Any = None,
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        operation = _clean_operation_id(operation_id)
        normalized_actor = _normalize_actor(actor)
        _candidate, _verified = self._verify_candidate_job(
            team_id=team, version_id=version_id, expected_operation_id=operation
        )
        try:
            review = self._registry.get_review(team_id=team, review_id=review_id)
        except ResearchRegistryError as error:
            raise ResearchR3ValidationError(
                "independent review does not exist", reason="review_not_found"
            ) from error
        if review.get("versionId") != version_id:
            raise ResearchR3ValidationError(
                "review is not bound to the candidate", reason="review_version_mismatch"
            )
        normalized_evidence = self._verify_declared_artifacts(
            evidence_artifacts, allow_empty=True
        )
        return self._registry.record_promotion_decision(
            team_id=team,
            actor=normalized_actor,
            idempotency_key=_operation_key(operation, "decision"),
            version_id=version_id,
            review_id=review_id,
            decision=decision,
            reason=reason,
            evidence_artifacts=normalized_evidence,
        )

    def promote_candidate(
        self,
        *,
        team_id: str,
        operation_id: str,
        actor: Actor,
        model_id: str,
        version_id: str,
        expected_active_version_id: str | None,
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        operation = _clean_operation_id(operation_id)
        normalized_actor = _normalize_actor(actor)
        candidate, _verified = self._verify_candidate_job(
            team_id=team, version_id=version_id, expected_operation_id=operation
        )
        if candidate.get("modelId") != model_id:
            raise ResearchR3ValidationError(
                "candidate does not belong to the model",
                reason="candidate_model_mismatch",
            )
        return self._registry.promote_candidate(
            team_id=team,
            model_id=model_id,
            version_id=version_id,
            actor=normalized_actor,
            idempotency_key=_operation_key(operation, "promote"),
            expected_active_version_id=expected_active_version_id,
        )

    # ------------------------------------------------------------------
    # Cross-service reconcile and read-only recovery
    # ------------------------------------------------------------------

    def reconcile_job_ledger(
        self,
        *,
        team_id: str,
        operation_id: str,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        operation = _clean_operation_id(operation_id)
        job = self._require_job_for_operation(team, operation, job_id=job_id)
        _parse_job_snapshot(job)
        return self._batch.reconcile_job_ledger(team_id=team, job_id=job["jobId"])

    def sync_operation_to_ledger(
        self,
        *,
        team_id: str,
        operation_id: str,
        complete_round: bool = False,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        operation = _clean_operation_id(operation_id)
        job = self._require_job_for_operation(team, operation, job_id=job_id)
        _spec, _training, _coordinator = _parse_job_snapshot(job)
        version_id = _candidate_version_id(team, operation)
        candidate, verified = self._verify_candidate_job(
            team_id=team, version_id=version_id
        )
        del verified
        reconciled = self._batch.reconcile_job_ledger(team_id=team, job_id=job["jobId"])
        if (
            reconciled["ledgerSync"]["start"]["status"] != "synced"
            or reconciled["ledgerSync"]["submit"]["status"] != "synced"
        ):
            raise ResearchR3SyncError(
                "job ledger start/submit has not converged",
                reason="job_ledger_sync_failed",
                snapshot={"job": reconciled},
            )
        evidence = self._describe_registry_evidence(team, candidate)
        report = evidence["report"]
        review = evidence["review"]
        decision = evidence["decision"]
        if report is None or review is None:
            raise ResearchR3ValidationError(
                "candidate lacks independent evaluation/review evidence",
                reason="registry_evidence_missing",
            )
        experiment = self._ledger.get_experiment(
            team_id=team, experiment_id=reconciled["experimentId"]
        )
        round_record = self._ledger.get_round(
            team_id=team, round_id=experiment["roundId"]
        )
        if experiment["status"] == "awaiting_review":
            reviewer = Actor(review["reviewerId"], review["reviewerRole"])
            try:
                self._ledger.review_experiment(
                    team_id=team,
                    experiment_id=experiment["experimentId"],
                    actor=reviewer,
                    idempotency_key=_operation_key(operation, "ledger-review"),
                    expected_revision=int(experiment["revision"]),
                    verdict=review["verdict"],
                    summary=review.get("summary", ""),
                )
            except ResearchLedgerRevisionConflictError:
                pass
            except (
                ResearchLedgerPermissionError,
                ResearchLedgerIllegalTransitionError,
                ResearchLedgerValidationError,
            ):
                raise
            except Exception as error:
                raise self._sync_error(
                    "ledger review sync failed",
                    reason="ledger_review_sync_failed",
                    job=reconciled,
                    candidate=candidate,
                    experiment=experiment,
                    round_record=round_record,
                    cause=error,
                ) from error
            experiment = self._ledger.get_experiment(
                team_id=team, experiment_id=reconciled["experimentId"]
            )
        if experiment["status"] in {"reviewed", "accepted", "rejected"} and (
            experiment.get("reviewedBy") != review["reviewerId"]
            or experiment.get("reviewVerdict") != review["verdict"]
        ):
            raise ResearchR3ValidationError(
                "R1 review evidence differs from registry review",
                reason="ledger_review_mismatch",
            )
        if experiment["status"] == "awaiting_review":
            raise ResearchR3ValidationError(
                "R1 experiment did not advance to reviewed",
                reason="ledger_review_not_synced",
            )
        if decision is not None:
            expected_decision = (
                "accepted" if decision["decision"] == "approved" else "rejected"
            )
            if experiment["status"] == "reviewed":
                lead = Actor(decision["decidedBy"], decision["decidedRole"])
                try:
                    self._ledger.decide_experiment(
                        team_id=team,
                        experiment_id=experiment["experimentId"],
                        actor=lead,
                        idempotency_key=_operation_key(operation, "ledger-decision"),
                        expected_revision=int(experiment["revision"]),
                        decision=expected_decision,
                    )
                except ResearchLedgerRevisionConflictError:
                    pass
                except (
                    ResearchLedgerPermissionError,
                    ResearchLedgerIllegalTransitionError,
                    ResearchLedgerValidationError,
                ):
                    raise
                except Exception as error:
                    raise self._sync_error(
                        "ledger decision sync failed",
                        reason="ledger_decision_sync_failed",
                        job=reconciled,
                        candidate=candidate,
                        experiment=experiment,
                        round_record=round_record,
                        cause=error,
                    ) from error
                experiment = self._ledger.get_experiment(
                    team_id=team, experiment_id=reconciled["experimentId"]
                )
            if (
                experiment["status"] != expected_decision
                or experiment.get("decidedBy") != decision["decidedBy"]
            ):
                raise ResearchR3ValidationError(
                    "R1 decision evidence differs from registry decision",
                    reason="ledger_decision_mismatch",
                )
        elif experiment["status"] in {"accepted", "rejected"}:
            raise ResearchR3ValidationError(
                "R1 is decided but registry has no promotion decision",
                reason="ledger_decision_missing",
            )

        if complete_round:
            if experiment["status"] not in {"accepted", "rejected"}:
                raise ResearchR3ValidationError(
                    "experiment must be decided before completing the round",
                    reason="experiment_not_decided",
                )
            round_record = self._ledger.get_round(
                team_id=team, round_id=experiment["roundId"]
            )
            if round_record["status"] == "running":
                executor = Actor(reconciled["createdBy"], reconciled["createdRole"])
                try:
                    self._ledger.submit_round_for_review(
                        team_id=team,
                        round_id=round_record["roundId"],
                        actor=executor,
                        idempotency_key=_operation_key(
                            operation, "ledger-round-submit"
                        ),
                        expected_revision=int(round_record["revision"]),
                    )
                except ResearchLedgerRevisionConflictError:
                    pass
                except (
                    ResearchLedgerPermissionError,
                    ResearchLedgerIllegalTransitionError,
                    ResearchLedgerValidationError,
                ):
                    raise
                except Exception as error:
                    raise self._sync_error(
                        "ledger round submit sync failed",
                        reason="ledger_round_sync_failed",
                        job=reconciled,
                        candidate=candidate,
                        experiment=experiment,
                        round_record=round_record,
                        cause=error,
                    ) from error
                round_record = self._ledger.get_round(
                    team_id=team, round_id=round_record["roundId"]
                )
            if round_record["status"] == "reviewing" and decision is not None:
                lead = Actor(decision["decidedBy"], decision["decidedRole"])
                try:
                    self._ledger.complete_round(
                        team_id=team,
                        round_id=round_record["roundId"],
                        actor=lead,
                        idempotency_key=_operation_key(
                            operation, "ledger-round-complete"
                        ),
                        expected_revision=int(round_record["revision"]),
                    )
                except ResearchLedgerRevisionConflictError:
                    pass
                except (
                    ResearchLedgerPermissionError,
                    ResearchLedgerIllegalTransitionError,
                    ResearchLedgerValidationError,
                ):
                    raise
                except Exception as error:
                    raise self._sync_error(
                        "ledger round completion sync failed",
                        reason="ledger_round_sync_failed",
                        job=reconciled,
                        candidate=candidate,
                        experiment=experiment,
                        round_record=round_record,
                        cause=error,
                    ) from error
                round_record = self._ledger.get_round(
                    team_id=team, round_id=round_record["roundId"]
                )
            if round_record["status"] != "completed":
                raise ResearchR3ValidationError(
                    f"round did not converge to completed: {round_record['status']}",
                    reason="ledger_round_not_completed",
                )

        return {
            "teamId": team,
            "operationId": operation,
            "job": reconciled,
            "candidate": candidate,
            "evaluationReport": report,
            "independentReview": review,
            "promotionDecision": decision,
            "experiment": experiment,
            "round": round_record,
        }

    def describe_operation(
        self,
        *,
        team_id: str,
        operation_id: str,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        operation = _clean_operation_id(operation_id)
        job = self._find_job_for_operation(team, operation, job_id=job_id)
        version_id = _candidate_version_id(team, operation)
        candidate = None
        report = None
        review = None
        decision = None
        try:
            candidate = self._registry.get_version(team_id=team, version_id=version_id)
        except ResearchRegistryNotFoundError:
            pass
        if candidate is not None:
            evidence = self._describe_registry_evidence(team, candidate)
            report = evidence["report"]
            review = evidence["review"]
            decision = evidence["decision"]
        experiment = None
        round_record = None
        if job is not None:
            try:
                experiment = self._ledger.get_experiment(
                    team_id=team, experiment_id=job["experimentId"]
                )
                round_record = self._ledger.get_round(
                    team_id=team, round_id=experiment["roundId"]
                )
            except ResearchLedgerError:
                pass
        return {
            "teamId": team,
            "operationId": operation,
            "job": job,
            "candidate": candidate,
            "evaluationReport": report,
            "independentReview": review,
            "promotionDecision": decision,
            "experiment": experiment,
            "round": round_record,
        }

    # ------------------------------------------------------------------
    # Internal verification helpers
    # ------------------------------------------------------------------

    def _require_runner(self) -> tuple[DawnCpuFixtureRunner, Path]:
        if self._runner is None:
            raise ResearchR3ValidationError(
                "DawnCpuFixtureRunner is required", reason="runner_missing"
            )
        if self._workspace_root is None:
            raise ResearchR3ValidationError(
                "explicit persistent workspace_root is required",
                reason="workspace_root_missing",
            )
        return self._runner, self._workspace_root

    def _workspace_for(
        self,
        job_id: str,
        workspace_root: Path,
        runner: DawnCpuFixtureRunner,
    ) -> Path:
        if "." in job_id or _SAFE_JOB_ID_RE.fullmatch(job_id) is None:
            raise ResearchR3ValidationError(
                "job_id is not safe for a workspace path", reason="invalid_job"
            )
        workspace = workspace_root / job_id
        try:
            workspace.resolve(strict=False).relative_to(workspace_root.resolve())
        except ValueError as error:
            raise ResearchR3ValidationError(
                "workspace escapes workspace_root", reason="workspace_escape"
            ) from error
        dawn_root = getattr(runner, "dawn_root", None)
        if isinstance(dawn_root, Path):
            try:
                workspace.resolve(strict=False).relative_to(dawn_root.resolve())
            except ValueError:
                pass
            else:
                raise ResearchR3ValidationError(
                    "workspace must be isolated from Dawn source",
                    reason="workspace_inside_dawn",
                )
        return workspace

    @staticmethod
    def _recovery_state_dir(workspace_root: Path, job_id: str) -> Path:
        return workspace_root / _RECOVERY_DIR / job_id

    @staticmethod
    def _remove_recovery_path(path: Path) -> None:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.exists():
            shutil.rmtree(path)

    @contextlib.contextmanager
    def _workspace_guard(self, workspace_root: Path, job_id: str):
        """Hold an exclusive per-job lock across threads and processes."""

        state_dir = self._recovery_state_dir(workspace_root, job_id)
        try:
            state_dir.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise ResearchR3ValidationError(
                f"cannot create workspace recovery directory: {error}",
                reason="workspace_lock_failed",
            ) from error
        lock_path = state_dir / "workspace.lock"
        lock_key = str(lock_path.resolve(strict=False))
        with _ACTIVE_WORKSPACE_LOCKS_GUARD:
            if lock_key in _ACTIVE_WORKSPACE_LOCKS:
                raise ResearchR3ValidationError(
                    "another worker is already executing this job workspace",
                    reason="workspace_busy",
                )
            _ACTIVE_WORKSPACE_LOCKS.add(lock_key)
        descriptor = -1
        os_locked = False
        try:
            try:
                descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
                if os.name == "nt":
                    import msvcrt

                    if os.fstat(descriptor).st_size == 0:
                        os.write(descriptor, b"\0")
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    try:
                        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                    except OSError as error:
                        raise ResearchR3ValidationError(
                            "another worker is already executing this job workspace",
                            reason="workspace_busy",
                        ) from error
                    os_locked = True
                else:
                    import fcntl

                    try:
                        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError as error:
                        raise ResearchR3ValidationError(
                            "another worker is already executing this job workspace",
                            reason="workspace_busy",
                        ) from error
                    os_locked = True
            except OSError as error:
                raise ResearchR3ValidationError(
                    f"cannot lock job workspace: {error}",
                    reason="workspace_lock_failed",
                ) from error
            yield
        finally:
            try:
                if descriptor != -1:
                    if os_locked:
                        with contextlib.suppress(OSError):
                            if os.name == "nt":
                                import msvcrt

                                os.lseek(descriptor, 0, os.SEEK_SET)
                                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
                            else:
                                import fcntl

                                fcntl.flock(descriptor, fcntl.LOCK_UN)
                    os.close(descriptor)
            finally:
                with _ACTIVE_WORKSPACE_LOCKS_GUARD:
                    _ACTIVE_WORKSPACE_LOCKS.discard(lock_key)

    def _begin_workspace_transaction(
        self,
        *,
        workspace_root: Path,
        job_id: str,
        workspace: Path,
        chunk_index: int,
        completed_before: int,
    ) -> None:
        """Back up the last committed Dawn state before a chunk mutates it."""

        state_dir = self._recovery_state_dir(workspace_root, job_id)
        pending = state_dir / "pending.json"
        backup = state_dir / "backup"
        backup_tmp = state_dir / "backup.tmp"
        pending_tmp = state_dir / "pending.json.tmp"
        if pending.exists():
            raise ResearchR3ValidationError(
                "workspace has an unrecovered transaction",
                reason="workspace_recovery_pending",
            )
        self._remove_recovery_path(backup_tmp)
        self._remove_recovery_path(backup)
        pending_tmp.unlink(missing_ok=True)
        if workspace.exists() and (workspace.is_symlink() or not workspace.is_dir()):
            raise ResearchR3ValidationError(
                "Dawn workspace is not a regular directory",
                reason="workspace_invalid",
            )
        existed = workspace.exists()
        if existed:
            try:
                shutil.copytree(workspace, backup_tmp, symlinks=True)
                os.replace(backup_tmp, backup)
            except OSError as error:
                self._remove_recovery_path(backup_tmp)
                raise ResearchR3ValidationError(
                    f"cannot back up Dawn workspace: {error}",
                    reason="workspace_backup_failed",
                ) from error
        marker = {
            "schema": _PENDING_TX_SCHEMA,
            "jobId": job_id,
            "chunkIndex": chunk_index,
            "completedBefore": completed_before,
            "workspaceExisted": existed,
        }
        try:
            encoded = _canonical_json(marker).encode("utf-8")
            with open(pending_tmp, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(pending_tmp, pending)
        except OSError as error:
            pending_tmp.unlink(missing_ok=True)
            self._remove_recovery_path(backup)
            raise ResearchR3ValidationError(
                f"cannot persist Dawn workspace transaction: {error}",
                reason="workspace_backup_failed",
            ) from error

    def _finish_workspace_transaction(self, workspace_root: Path, job_id: str) -> None:
        state_dir = self._recovery_state_dir(workspace_root, job_id)
        with contextlib.suppress(OSError):
            self._remove_recovery_path(state_dir / "backup.tmp")
            self._remove_recovery_path(state_dir / "backup")
            (state_dir / "pending.json").unlink(missing_ok=True)

    def _recover_pending_workspace(
        self,
        *,
        workspace_root: Path,
        job_id: str,
        workspace: Path,
        records_by_chunk: Mapping[int, Mapping[str, Any]],
    ) -> None:
        """Restore or finalize a chunk left behind by a crashed parent."""

        state_dir = self._recovery_state_dir(workspace_root, job_id)
        pending = state_dir / "pending.json"
        backup = state_dir / "backup"
        backup_tmp = state_dir / "backup.tmp"
        if not pending.exists():
            self._remove_recovery_path(backup_tmp)
            self._remove_recovery_path(backup)
            return
        try:
            raw = pending.read_bytes()
        except OSError as error:
            raise ResearchR3ValidationError(
                f"cannot read pending Dawn workspace transaction: {error}",
                reason="workspace_recovery_failed",
            ) from error
        marker = _json_loads_strict(raw)
        if (
            not isinstance(marker, dict)
            or marker.get("schema") != _PENDING_TX_SCHEMA
            or marker.get("jobId") != job_id
        ):
            raise ResearchR3ValidationError(
                "pending Dawn workspace transaction is invalid",
                reason="workspace_recovery_invalid",
            )
        chunk_index = _clean_positive_int(marker.get("chunkIndex"), "chunkIndex")
        completed_before = _clean_non_negative_int(
            marker.get("completedBefore"), "completedBefore"
        )
        existed = marker.get("workspaceExisted")
        if type(existed) is not bool:
            raise ResearchR3ValidationError(
                "pending Dawn workspace transaction lacks workspaceExisted",
                reason="workspace_recovery_invalid",
            )
        previous = records_by_chunk.get(chunk_index - 1)
        if chunk_index == 1:
            if completed_before != 0:
                raise ResearchR3ValidationError(
                    "first Dawn transaction has nonzero completedBefore",
                    reason="workspace_recovery_invalid",
                )
        elif (
            previous is None
            or completed_before != previous["dawn"]["after"]["completed_reads"]
        ):
            raise ResearchR3ValidationError(
                "pending Dawn transaction does not match prior evidence",
                reason="workspace_recovery_invalid",
            )
        try:
            record = records_by_chunk.get(chunk_index)
            if record is not None:
                # Evidence was durably published before the crash, so the
                # workspace is already at the recorded post-chunk state.
                self._verify_workspace_files(workspace, record["dawn"]["artifacts"])
                self._remove_recovery_path(backup_tmp)
                self._remove_recovery_path(backup)
                pending.unlink(missing_ok=True)
                return
            if existed:
                if backup.exists():
                    self._remove_recovery_path(workspace)
                    os.replace(backup, workspace)
                elif not workspace.exists():
                    raise ResearchR3ValidationError(
                        "Dawn workspace backup is missing during recovery",
                        reason="workspace_recovery_failed",
                    )
                if previous is not None:
                    self._verify_workspace_files(
                        workspace, previous["dawn"]["artifacts"]
                    )
                elif workspace.exists():
                    remaining = [
                        item for item in workspace.rglob("*") if item.is_file()
                    ]
                    if remaining:
                        raise ResearchR3ValidationError(
                            "fresh Dawn workspace could not be restored",
                            reason="workspace_recovery_failed",
                        )
            else:
                if previous is not None:
                    raise ResearchR3ValidationError(
                        "transaction claims a missing prior workspace",
                        reason="workspace_recovery_invalid",
                    )
                self._remove_recovery_path(workspace)
                self._remove_recovery_path(backup)
            self._remove_recovery_path(backup_tmp)
            pending.unlink(missing_ok=True)
        except OSError as error:
            raise ResearchR3ValidationError(
                f"cannot recover Dawn workspace: {error}",
                reason="workspace_recovery_failed",
            ) from error

    def _reconcile_failed_chunk(
        self,
        *,
        team_id: str,
        job: Mapping[str, Any],
        training: Mapping[str, Any],
        workspace_root: Path,
        job_id: str,
        workspace: Path,
    ) -> None:
        """Roll back a failed chunk unless its evidence actually committed."""

        try:
            artifacts = self._batch.list_artifacts(team_id=team_id, job_id=job_id)
            records, _summary = self._verify_training_evidence(
                job=job,
                training=training,
                artifacts=artifacts,
                require_total=False,
            )
        except (ResearchBatchError, ResearchR3Error):
            # Leave pending.json and the backup intact for the next invocation.
            return
        self._recover_pending_workspace(
            workspace_root=workspace_root,
            job_id=job_id,
            workspace=workspace,
            records_by_chunk={item["chunkIndex"]: item for item in records},
        )

    def _best_effort_fail(
        self,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
        code: str,
        reason: str,
    ) -> None:
        try:
            self._batch.fail_job(
                team_id=team_id,
                job_id=job_id,
                worker_id=worker_id,
                lease_id=lease_id,
                fencing_epoch=fencing_epoch,
                failure_code=code,
                failure_reason=reason[:4000],
            )
        except ResearchBatchError:
            pass

    def _load_experiment_for_job_create(
        self,
        *,
        team_id: str,
        experiment_id: str,
        round_id: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        try:
            record = self._ledger.get_experiment(
                team_id=team_id, experiment_id=experiment_id
            )
        except ResearchLedgerNotFoundError as error:
            raise ResearchR3ValidationError(
                "experiment does not exist or belongs to another team",
                reason="experiment_not_found",
            ) from error
        if record.get("teamId", team_id) != team_id:
            raise ResearchR3ValidationError(
                "experiment belongs to another team", reason="experiment_not_found"
            )
        if record.get("roundId") != round_id:
            raise ResearchR3ValidationError(
                "experiment does not belong to the declared round",
                reason="round_mismatch",
            )
        if record.get("status") not in {"approved", "running"}:
            raise ResearchR3ValidationError(
                f"experiment status {record.get('status')} is not runnable",
                reason="experiment_not_approved",
            )
        if record.get("revision") != expected_revision:
            raise ResearchR3ValidationError(
                "experiment revision differs from R1",
                reason="experiment_revision_mismatch",
            )
        for field in ("approvedBy", "approvedRole", "approvedAt", "specDigest"):
            if not record.get(field):
                raise ResearchR3ValidationError(
                    f"experiment approval evidence lacks {field}",
                    reason="approval_evidence_missing",
                )
        return record

    def _load_experiment_context(
        self,
        job: Mapping[str, Any],
        *,
        team_id: str,
        expected_round_id: str | None = None,
    ) -> dict[str, Any]:
        spec, _training, coordinator = _parse_job_snapshot(job)
        try:
            experiment = self._ledger.get_experiment(
                team_id=team_id, experiment_id=job["experimentId"]
            )
        except ResearchLedgerNotFoundError as error:
            raise ResearchR3ValidationError(
                "job experiment does not exist", reason="experiment_not_found"
            ) from error
        if experiment.get("teamId", team_id) != team_id:
            raise ResearchR3ValidationError(
                "job experiment belongs to another team", reason="team_mismatch"
            )
        if experiment.get("experimentId") != job.get("experimentId") or spec.get(
            "experimentId"
        ) != experiment.get("experimentId"):
            raise ResearchR3ValidationError(
                "job experiment identity differs from R1", reason="experiment_mismatch"
            )
        if experiment.get("roundId") != coordinator["roundId"]:
            raise ResearchR3ValidationError(
                "job round binding differs from R1 experiment",
                reason="round_mismatch",
            )
        if expected_round_id is not None and (
            experiment.get("roundId") != expected_round_id
            or coordinator["roundId"] != expected_round_id
        ):
            raise ResearchR3ValidationError(
                "job does not belong to the declared round", reason="round_mismatch"
            )
        approval = spec.get("approvalEvidence")
        if not isinstance(approval, Mapping):
            raise ResearchR3ValidationError(
                "job spec lacks approval evidence", reason="approval_evidence_missing"
            )
        expected_approval = {
            "approvedBy": experiment.get("approvedBy"),
            "approvedRole": experiment.get("approvedRole"),
            "approvedAt": experiment.get("approvedAt"),
            "specDigest": experiment.get("specDigest"),
        }
        for field, value in expected_approval.items():
            if approval.get(field) != value:
                raise ResearchR3ValidationError(
                    f"job approval evidence differs from R1: {field}",
                    reason="approval_mismatch",
                )
        if job.get("approvedBy") != experiment.get("approvedBy"):
            raise ResearchR3ValidationError(
                "job approver differs from R1", reason="approval_mismatch"
            )
        return experiment

    def _verify_job_for_candidate(
        self,
        *,
        team_id: str,
        job_id: str,
        expected_round_id: str | None = None,
        expected_spec_hash: str | None = None,
        expected_training_config: Mapping[str, Any] | None = None,
        completion_lease: Mapping[str, Any] | None = None,
    ) -> _VerifiedJob:
        try:
            job = self._batch.get_job(team_id=team_id, job_id=job_id)
        except ResearchBatchError as error:
            raise ResearchR3ValidationError(
                "batch job does not exist or is unreadable", reason="job_not_found"
            ) from error
        _spec, training, _coordinator = _parse_job_snapshot(job)
        experiment = self._load_experiment_context(
            job, team_id=team_id, expected_round_id=expected_round_id
        )
        if expected_spec_hash is not None and job["specHash"] != expected_spec_hash:
            raise ResearchR3ValidationError(
                "caller job spec hash differs from the batch job",
                reason="spec_hash_mismatch",
            )
        if expected_training_config is not None:
            expected = _canonicalize(
                expected_training_config, path="expected_training_config"
            )
            if expected != training:
                raise ResearchR3ValidationError(
                    "caller training config differs from the job spec",
                    reason="training_config_mismatch",
                )
        if job.get("status") != "succeeded":
            raise ResearchR3ValidationError(
                f"job status is {job.get('status')}, not succeeded",
                reason="job_not_succeeded",
            )
        self._verify_completion_lease(job, **(completion_lease or {}))
        manifest = self._verify_batch_artifacts(team_id=team_id, job=job)
        _validate_dawn_config(training)
        training_evidence = self._verify_training_evidence(
            job=job,
            training=_parse_job_snapshot(job)[1],
            artifacts=manifest["artifacts"],
            require_total=True,
        )[1]
        registry_manifest = [
            {
                "type": _registry_artifact_type(item["kind"]),
                "kind": item["kind"],
                "sha256": item["sha256"],
                "size": item["sizeBytes"],
                "path": item["relativePath"],
            }
            for item in sorted(manifest["artifacts"], key=lambda value: value["kind"])
        ]
        return _VerifiedJob(
            job=job,
            experiment=experiment,
            manifest=manifest,
            registry_manifest=registry_manifest,
            training_evidence=training_evidence,
        )

    def _verify_completion_lease(
        self,
        job: Mapping[str, Any],
        *,
        worker_id: str | None = None,
        lease_id: str | None = None,
        fencing_epoch: int | None = None,
    ) -> None:
        leases = self._batch.list_leases(team_id=job["teamId"], job_id=job["jobId"])
        final_epoch = int(job["fencingEpoch"])
        finals = [item for item in leases if item["fencingEpoch"] == final_epoch]
        if len(finals) != 1 or finals[0].get("endReason") != "completed":
            raise ResearchR3ValidationError(
                "succeeded job lacks one completed final lease",
                reason="completion_lease_missing",
            )
        final = finals[0]
        if final.get("workerId") != job.get("workerId"):
            raise ResearchR3ValidationError(
                "completed lease worker differs from job record",
                reason="completion_lease_mismatch",
            )
        if fencing_epoch is not None and int(fencing_epoch) != final_epoch:
            reason = (
                "stale_epoch"
                if int(fencing_epoch) < final_epoch
                else "completion_lease_mismatch"
            )
            raise ResearchR3ValidationError(
                "caller does not hold the completed fencing epoch", reason=reason
            )
        if lease_id is not None and lease_id != final["leaseId"]:
            raise ResearchR3ValidationError(
                "caller lease is not the completed lease",
                reason="completion_lease_mismatch",
            )
        if worker_id is not None and worker_id != final["workerId"]:
            raise ResearchR3ValidationError(
                "caller worker is not the completed worker",
                reason="completion_lease_mismatch",
            )

    def _verify_batch_artifacts(
        self, *, team_id: str, job: Mapping[str, Any]
    ) -> dict[str, Any]:
        try:
            manifest = self._batch.get_artifact_manifest(
                team_id=team_id, job_id=job["jobId"]
            )
        except ResearchBatchError as error:
            raise ResearchR3ValidationError(
                f"batch artifact manifest failed verification: {error}",
                reason="artifact_invalid",
            ) from error
        if (
            manifest.get("teamId") != team_id
            or manifest.get("jobId") != job["jobId"]
            or manifest.get("specHash") != job["specHash"]
        ):
            raise ResearchR3ValidationError(
                "artifact manifest identity differs from the job",
                reason="artifact_manifest_mismatch",
            )
        artifacts = manifest.get("artifacts")
        if not isinstance(artifacts, list) or not artifacts:
            raise ResearchR3ValidationError(
                "succeeded job has no artifacts", reason="artifacts_missing"
            )
        if len({item["kind"] for item in artifacts}) != len(artifacts):
            raise ResearchR3ValidationError(
                "artifact kinds are not unique", reason="artifact_kind_duplicate"
            )
        recomputed = _manifest_hash(artifacts)
        if recomputed != manifest.get("manifestHash") or recomputed != job.get(
            "artifactManifestHash"
        ):
            raise ResearchR3ValidationError(
                "artifact manifest hash differs from job completion",
                reason="artifact_manifest_mismatch",
            )
        lease_cache: dict[str, dict[str, Any]] = {}
        for artifact in artifacts:
            if (
                artifact.get("teamId") != team_id
                or artifact.get("jobId") != job["jobId"]
                or artifact.get("specHash") != job["specHash"]
            ):
                raise ResearchR3ValidationError(
                    "artifact is not bound to this successful job",
                    reason="artifact_job_mismatch",
                )
            sha = artifact.get("sha256")
            if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
                raise ResearchR3ValidationError(
                    "artifact sha256 is invalid", reason="artifact_invalid"
                )
            if artifact.get("relativePath") != f"sha256/{sha[:2]}/{sha}":
                raise ResearchR3ValidationError(
                    "artifact path is not content-addressed",
                    reason="artifact_invalid",
                )
            kind = artifact.get("kind")
            if not isinstance(kind, str) or not _coordinator_artifact_kind(kind):
                raise ResearchR3ValidationError(
                    f"unexpected artifact kind for R3 job: {kind!r}",
                    reason="artifact_kind_unexpected",
                )
            try:
                stored = self._batch.verify_artifact(artifact)
                self._batch.verify_content_object(
                    sha, expected_size=int(artifact["sizeBytes"])
                )
            except ResearchBatchError as error:
                raise ResearchR3ValidationError(
                    f"artifact verification failed: {error}", reason="artifact_invalid"
                ) from error
            if stored != artifact:
                raise ResearchR3ValidationError(
                    "artifact snapshot differs from stored manifest",
                    reason="artifact_invalid",
                )
            lease = lease_cache.get(artifact["leaseId"])
            if lease is None:
                try:
                    lease = self._batch.get_lease(
                        team_id=team_id,
                        job_id=job["jobId"],
                        lease_id=artifact["leaseId"],
                    )
                except ResearchBatchError as error:
                    raise ResearchR3ValidationError(
                        "artifact lease does not belong to this job",
                        reason="artifact_job_mismatch",
                    ) from error
                lease_cache[artifact["leaseId"]] = lease
            if (
                lease.get("workerId") != artifact["workerId"]
                or lease.get("fencingEpoch") != artifact["fencingEpoch"]
            ):
                raise ResearchR3ValidationError(
                    "artifact lease provenance differs", reason="artifact_invalid"
                )
        return manifest

    def _verify_training_evidence(
        self,
        *,
        job: Mapping[str, Any],
        training: Mapping[str, Any],
        artifacts: Sequence[Mapping[str, Any]],
        require_total: bool,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        dawn = _validate_dawn_config(training)
        evidence_artifacts = [
            item
            for item in artifacts
            if str(item.get("kind", "")).startswith(DAWN_EVIDENCE_KIND_PREFIX)
        ]
        if not evidence_artifacts:
            if not require_total:
                return [], {
                    "totalSteps": dawn["totalSteps"],
                    "completedReads": 0,
                    "lastState": None,
                }
            raise ResearchR3ValidationError(
                "Dawn job lacks persisted training evidence",
                reason="training_evidence_missing",
            )
        records: list[dict[str, Any]] = []
        for artifact in evidence_artifacts:
            try:
                raw = self._batch.read_artifact(
                    team_id=job["teamId"],
                    job_id=job["jobId"],
                    artifact_id=artifact["artifactId"],
                )
            except ResearchBatchError as error:
                raise ResearchR3ValidationError(
                    f"training evidence cannot be read: {error}",
                    reason="training_evidence_invalid",
                ) from error
            document = _json_loads_strict(raw)
            if (
                not isinstance(document, dict)
                or document.get("schema") != DAWN_EVIDENCE_SCHEMA
            ):
                raise ResearchR3ValidationError(
                    "training evidence schema differs",
                    reason="training_evidence_invalid",
                )
            if (
                document.get("teamId") != job["teamId"]
                or document.get("jobId") != job["jobId"]
                or document.get("jobSpecSha256") != job["specHash"]
            ):
                raise ResearchR3ValidationError(
                    "training evidence belongs to another job",
                    reason="training_evidence_invalid",
                )
            epoch = _clean_positive_int(document.get("fencingEpoch"), "fencingEpoch")
            chunk_index = _clean_positive_int(document.get("chunkIndex"), "chunkIndex")
            if artifact.get("kind") != _evidence_kind(epoch, chunk_index):
                raise ResearchR3ValidationError(
                    "training evidence kind differs from epoch and chunk",
                    reason="training_evidence_invalid",
                )
            if (
                document.get("workerId") != artifact["workerId"]
                or document.get("leaseId") != artifact["leaseId"]
                or epoch != artifact["fencingEpoch"]
            ):
                raise ResearchR3ValidationError(
                    "training evidence lease provenance differs",
                    reason="training_evidence_invalid",
                )
            dawn_payload = document.get("dawn")
            self._validate_dawn_run_document(
                dawn_payload,
                instance_id=dawn["instanceId"],
                expected_steps=document.get("dawn", {}).get("steps")
                if isinstance(document.get("dawn"), dict)
                else None,
            )
            records.append(
                {
                    "artifact": artifact,
                    "document": document,
                    "dawn": dawn_payload,
                    "fencingEpoch": epoch,
                    "chunkIndex": chunk_index,
                    "workerId": document["workerId"],
                    "leaseId": document["leaseId"],
                }
            )
        records.sort(key=lambda item: (item["fencingEpoch"], item["chunkIndex"]))
        last_state: dict[str, Any] | None = None
        completed = 0
        attempts: list[dict[str, Any]] = []
        for index, record in enumerate(records, start=1):
            dawn_payload = record["dawn"]
            before = dawn_payload["before"]
            after = dawn_payload["after"]
            if index > 1:
                previous_record = records[index - 2]
                if record["fencingEpoch"] < previous_record["fencingEpoch"]:
                    raise ResearchR3ValidationError(
                        "training evidence epochs are not monotonic",
                        reason="training_evidence_invalid",
                    )
                if record["fencingEpoch"] == previous_record["fencingEpoch"] and (
                    record["workerId"] != previous_record["workerId"]
                    or record["leaseId"] != previous_record["leaseId"]
                ):
                    raise ResearchR3ValidationError(
                        "one fencing epoch cannot span multiple leases",
                        reason="training_evidence_invalid",
                    )
            if record["document"].get("chunkIndex") != index:
                raise ResearchR3ValidationError(
                    "training evidence chunk order is discontinuous",
                    reason="training_evidence_invalid",
                )
            expected_steps = min(dawn["chunkSteps"], dawn["totalSteps"] - completed)
            if expected_steps < 1 or dawn_payload["steps"] != expected_steps:
                raise ResearchR3ValidationError(
                    "training evidence violates the fixed step plan",
                    reason="training_evidence_invalid",
                )
            self._assert_resume_continuity(dawn_payload, last_state)
            completed = after["completed_reads"]
            if completed > dawn["totalSteps"]:
                raise ResearchR3ValidationError(
                    "training evidence exceeds totalSteps",
                    reason="training_evidence_invalid",
                )
            last_state = after
            attempts.append(
                {
                    "fencingEpoch": record["fencingEpoch"],
                    "chunkIndex": record["chunkIndex"],
                    "workerId": record["workerId"],
                    "leaseId": record["leaseId"],
                    "steps": dawn_payload["steps"],
                    "before": before,
                    "after": after,
                    "eventIds": dawn_payload["event_ids"],
                    "evidenceArtifactId": record["artifact"]["artifactId"],
                    "evidenceSha256": record["artifact"]["sha256"],
                }
            )
        if require_total and completed != dawn["totalSteps"]:
            raise ResearchR3ValidationError(
                f"Dawn completed {completed}/{dawn['totalSteps']} fixed steps",
                reason="incomplete_execution",
            )
        first = records[0]["dawn"]["before"]
        final = records[-1]["dawn"]["after"]
        summary = {
            "totalSteps": dawn["totalSteps"],
            "completedReads": completed,
            "initial": {
                "revision": first["revision"],
                "neuralStateSha256": first["neural_state_sha256"],
                "parameterEpoch": first["parameter_epoch"],
                "completedReads": first["completed_reads"],
            },
            "final": {
                "revision": final["revision"],
                "neuralStateSha256": final["neural_state_sha256"],
                "parameterEpoch": final["parameter_epoch"],
                "completedReads": final["completed_reads"],
            },
            "attempts": attempts,
            "lastState": last_state,
        }
        return records, summary

    def _validate_dawn_run_document(
        self,
        payload: Any,
        *,
        instance_id: str,
        expected_steps: Any,
    ) -> None:
        if not isinstance(payload, Mapping):
            raise ResearchR3ValidationError(
                "Dawn evidence must be an object", reason="training_evidence_invalid"
            )
        steps = _clean_positive_int(payload.get("steps"), "dawn.steps")
        if expected_steps != steps:
            raise ResearchR3ValidationError(
                "Dawn evidence step count differs from the requested steps",
                reason="training_evidence_invalid",
            )
        if (
            payload.get("schema") != DAWN_FIXTURE_SCHEMA
            or payload.get("instance_id") != instance_id
            or payload.get("steps_executed") != steps
            or payload.get("real_ling") is not False
            or payload.get("synthetic_fixture") is not True
        ):
            raise ResearchR3ValidationError(
                "Dawn fixture identity is invalid", reason="training_evidence_invalid"
            )
        for label in ("before", "after"):
            state = payload.get(label)
            if not isinstance(state, Mapping):
                raise ResearchR3ValidationError(
                    f"Dawn {label} state is missing", reason="training_evidence_invalid"
                )
            _clean_non_negative_int(state.get("revision"), f"{label}.revision")
            _normalize_sha256(
                state.get("neural_state_sha256"), f"{label}.neural_state_sha256"
            )
            _clean_non_negative_int(
                state.get("parameter_epoch"), f"{label}.parameter_epoch"
            )
            _clean_non_negative_int(
                state.get("completed_reads"), f"{label}.completed_reads"
            )
        before = payload["before"]
        after = payload["after"]
        if (
            after["revision"] <= before["revision"]
            or after["completed_reads"] != before["completed_reads"] + steps
        ):
            raise ResearchR3ValidationError(
                "Dawn state did not advance by the fixed steps",
                reason="training_evidence_invalid",
            )
        event_ids = payload.get("event_ids")
        if (
            not isinstance(event_ids, list)
            or len(event_ids) != steps
            or any(not isinstance(item, str) or not item for item in event_ids)
            or len(set(event_ids)) != steps
        ):
            raise ResearchR3ValidationError(
                "Dawn event ids are invalid", reason="training_evidence_invalid"
            )
        step_evidence = payload.get("step_evidence")
        if not isinstance(step_evidence, list) or len(step_evidence) != steps:
            raise ResearchR3ValidationError(
                "Dawn step evidence is invalid", reason="training_evidence_invalid"
            )
        artifacts = payload.get("artifacts")
        if not isinstance(artifacts, list) or not artifacts:
            raise ResearchR3ValidationError(
                "Dawn artifact evidence is empty", reason="training_evidence_invalid"
            )
        paths: set[str] = set()
        has_database = False
        has_snapshot = False
        for item in artifacts:
            if not isinstance(item, Mapping):
                raise ResearchR3ValidationError(
                    "Dawn artifact entry is invalid", reason="training_evidence_invalid"
                )
            path = item.get("path")
            if not _safe_relative_artifact_path(path):
                raise ResearchR3ValidationError(
                    "Dawn artifact path is unsafe", reason="training_evidence_invalid"
                )
            if path in paths:
                raise ResearchR3ValidationError(
                    "Dawn artifact paths are not unique",
                    reason="training_evidence_invalid",
                )
            paths.add(path)
            _normalize_sha256(item.get("sha256"), "artifact.sha256")
            _clean_non_negative_int(item.get("size"), "artifact.size")
            has_database = has_database or path == "session/session.sqlite3"
            has_snapshot = has_snapshot or (
                path.startswith("session/snapshots/") and path.endswith(".pt")
            )
        if not has_database or not has_snapshot:
            raise ResearchR3ValidationError(
                "Dawn evidence lacks session database or snapshot",
                reason="training_evidence_invalid",
            )
        runtime = payload.get("runtime")
        if not isinstance(runtime, Mapping):
            raise ResearchR3ValidationError(
                "Dawn runtime metadata is invalid", reason="training_evidence_invalid"
            )
        if (
            runtime.get("device") not in (None, "cpu")
            or runtime.get("allow_gpu") is True
        ):
            raise ResearchR3ValidationError(
                "Dawn evidence is not CPU-only", reason="training_evidence_invalid"
            )
        _clean_non_negative_int(payload.get("elapsed_ms"), "elapsed_ms")

    def _assert_resume_continuity(
        self,
        payload: Mapping[str, Any],
        previous: Mapping[str, Any] | None,
    ) -> None:
        before = payload["before"]
        after = payload["after"]
        if previous is None:
            if before["revision"] != 0 or before["completed_reads"] != 0:
                raise ResearchR3ValidationError(
                    "fresh Dawn run did not start at revision zero",
                    reason="resume_discontinuous",
                )
            return
        if (
            before["revision"] != previous["revision"]
            or before["neural_state_sha256"] != previous["neural_state_sha256"]
            or before["parameter_epoch"] != previous["parameter_epoch"]
            or before["completed_reads"] != previous["completed_reads"]
        ):
            raise ResearchR3ValidationError(
                "Dawn resume state is not continuous with prior evidence",
                reason="resume_discontinuous",
            )
        if after["revision"] <= before["revision"]:
            raise ResearchR3ValidationError(
                "resume did not advance revision", reason="resume_discontinuous"
            )

    def _verify_workspace_files(
        self, workspace: Path, artifacts: Sequence[Mapping[str, Any]]
    ) -> None:
        root = workspace.resolve()
        for item in artifacts:
            path_value = item["path"]
            resolved = (root / path_value).resolve(strict=False)
            try:
                resolved.relative_to(root)
            except ValueError as error:
                raise ResearchR3ValidationError(
                    "Dawn artifact escapes workspace",
                    reason="workspace_artifact_mismatch",
                ) from error
            if not resolved.is_file() or any(
                part.is_symlink() for part in (resolved, *resolved.parents)
            ):
                raise ResearchR3ValidationError(
                    f"Dawn artifact is missing: {path_value}",
                    reason="workspace_artifact_mismatch",
                )
            actual_sha, actual_size = _sha256_file(resolved)
            if actual_sha != item["sha256"] or actual_size != item["size"]:
                raise ResearchR3ValidationError(
                    f"Dawn artifact hash/size differs: {path_value}",
                    reason="workspace_artifact_mismatch",
                )

    @staticmethod
    def _latest_snapshot_path(
        artifacts: Sequence[Mapping[str, Any]], final_revision: int
    ) -> str:
        prefix = f"session/snapshots/{final_revision:08d}-"
        snapshots = [
            item["path"]
            for item in artifacts
            if item["path"].startswith(prefix) and item["path"].endswith(".pt")
        ]
        if len(snapshots) != 1:
            raise ResearchR3ValidationError(
                "Dawn evidence lacks one snapshot for final revision",
                reason="workspace_artifact_mismatch",
            )
        return snapshots[0]

    def _completion_receipt(
        self,
        team_id: str,
        job_id: str,
        *,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
    ) -> dict[str, Any]:
        verified = self._verify_job_for_candidate(
            team_id=team_id,
            job_id=job_id,
            completion_lease={
                "worker_id": worker_id,
                "lease_id": lease_id,
                "fencing_epoch": fencing_epoch,
            },
        )
        return {
            "teamId": team_id,
            "operationId": _parse_job_snapshot(verified.job)[2]["operationId"],
            "job": verified.job,
            "manifest": verified.manifest,
            "trainingEvidence": verified.training_evidence,
        }

    def _verify_candidate_job(
        self,
        *,
        team_id: str,
        version_id: str,
        expected_operation_id: str | None = None,
    ) -> tuple[dict[str, Any], _VerifiedJob]:
        try:
            candidate = self._registry.get_version(
                team_id=team_id, version_id=version_id
            )
        except ResearchRegistryError as error:
            raise ResearchR3ValidationError(
                "candidate version does not exist", reason="candidate_not_found"
            ) from error
        job_id = candidate.get("trainingJobId")
        if not isinstance(job_id, str) or not job_id:
            raise ResearchR3ValidationError(
                "candidate lacks training job binding", reason="candidate_invalid"
            )
        verified = self._verify_job_for_candidate(
            team_id=team_id,
            job_id=job_id,
            expected_spec_hash=_normalize_sha256(
                candidate.get("jobSpecSha256"), "candidate.jobSpecSha256"
            ),
        )
        if candidate.get("trainingJobId") != verified.job["jobId"]:
            raise ResearchR3ValidationError(
                "candidate training job differs from batch",
                reason="candidate_job_mismatch",
            )
        _spec, _training, coordinator = _parse_job_snapshot(verified.job)
        if (
            expected_operation_id is not None
            and coordinator["operationId"] != expected_operation_id
        ):
            raise ResearchR3ValidationError(
                "operation_id differs from the candidate job operation",
                reason="operation_mismatch",
            )
        if candidate.get("versionId") != _candidate_version_id(
            team_id, coordinator["operationId"]
        ):
            raise ResearchR3ValidationError(
                "candidate version is not bound to the job operation",
                reason="candidate_operation_mismatch",
            )
        ledger_binding = candidate.get("ledgerBinding")
        if (
            not isinstance(ledger_binding, Mapping)
            or ledger_binding.get("experimentId") != verified.job["experimentId"]
        ):
            raise ResearchR3ValidationError(
                "candidate ledger binding differs from job experiment",
                reason="candidate_experiment_mismatch",
            )
        if _canonicalize(candidate.get("artifactManifest")) != _canonicalize(
            verified.registry_manifest
        ):
            raise ResearchR3ValidationError(
                "candidate artifact manifest differs from verified batch manifest",
                reason="candidate_manifest_mismatch",
            )
        return candidate, verified

    def _verify_declared_artifacts(
        self, value: Any, *, allow_empty: bool
    ) -> list[dict[str, Any]]:
        if value is None and allow_empty:
            return []
        if isinstance(value, Mapping):
            items: Sequence[Any] = [value]
        elif isinstance(value, (list, tuple)):
            items = value
        else:
            raise ResearchR3ValidationError(
                "artifact descriptors must be an object or list",
                reason="artifact_invalid",
            )
        if not items:
            if allow_empty:
                return []
            raise ResearchR3ValidationError(
                "artifact descriptors cannot be empty", reason="artifact_invalid"
            )
        root = self._batch.artifact_store_dir.resolve()
        normalized: list[dict[str, Any]] = []
        for index, item in enumerate(items):
            if not isinstance(item, Mapping):
                raise ResearchR3ValidationError(
                    f"artifact descriptor {index} is not an object",
                    reason="artifact_invalid",
                )
            missing = {"type", "kind", "sha256", "size", "path"} - set(item)
            if missing:
                raise ResearchR3ValidationError(
                    f"artifact descriptor {index} lacks {sorted(missing)}",
                    reason="artifact_invalid",
                )
            artifact_type = _clean_identifier(item["type"], "artifact.type")
            kind = _clean_identifier(item["kind"], "artifact.kind")
            sha = _normalize_sha256(item["sha256"], "artifact.sha256")
            size = _clean_non_negative_int(item["size"], "artifact.size")
            raw_path = _clean_identifier(item["path"], "artifact.path", max_length=2048)
            path = Path(raw_path)
            resolved = path.resolve() if path.is_absolute() else (root / path).resolve()
            try:
                relative = resolved.relative_to(root)
            except ValueError as error:
                raise ResearchR3ValidationError(
                    "artifact path escapes artifact store",
                    reason="artifact_path_outside_store",
                ) from error
            if not resolved.is_file():
                raise ResearchR3ValidationError(
                    f"artifact file does not exist: {raw_path}",
                    reason="artifact_invalid",
                )
            actual_sha, actual_size = _sha256_file(resolved)
            if actual_sha != sha or actual_size != size:
                raise ResearchR3ValidationError(
                    f"artifact file differs from declared hash/size: {raw_path}",
                    reason="artifact_invalid",
                )
            normalized.append(
                {
                    "type": artifact_type,
                    "kind": kind,
                    "sha256": sha,
                    "size": size,
                    "path": relative.as_posix(),
                }
            )
        return normalized

    def _find_job_for_operation(
        self, team_id: str, operation_id: str, *, job_id: str | None = None
    ) -> dict[str, Any] | None:
        if job_id is not None:
            try:
                job = self._batch.get_job(team_id=team_id, job_id=job_id)
            except ResearchBatchError as error:
                raise ResearchR3ValidationError(
                    "batch job does not exist", reason="job_not_found"
                ) from error
            _spec, _training, coordinator = _parse_job_snapshot(job)
            if coordinator["operationId"] != operation_id:
                raise ResearchR3ValidationError(
                    "job is not bound to the operation", reason="operation_mismatch"
                )
            return job
        matches: list[dict[str, Any]] = []
        after_job_id: str | None = None
        while True:
            page = self._batch.list_jobs(
                team_id=team_id, limit=500, after_job_id=after_job_id
            )
            for job in page:
                spec = job.get("spec")
                config = spec.get("config") if isinstance(spec, Mapping) else None
                coordinator = (
                    config.get("coordinator") if isinstance(config, Mapping) else None
                )
                if (
                    isinstance(coordinator, Mapping)
                    and coordinator.get("operationId") == operation_id
                ):
                    _parse_job_snapshot(job)
                    matches.append(job)
            if len(page) < 500:
                break
            next_cursor = str(page[-1]["jobId"])
            if next_cursor == after_job_id:
                raise ResearchR3ValidationError(
                    "job pagination cursor did not advance", reason="job_pagination"
                )
            after_job_id = next_cursor
        if len(matches) > 1:
            raise ResearchR3ValidationError(
                "operation_id matches multiple jobs", reason="operation_id_conflict"
            )
        return matches[0] if matches else None

    def _require_job_for_operation(
        self, team_id: str, operation_id: str, *, job_id: str | None = None
    ) -> dict[str, Any]:
        job = self._find_job_for_operation(team_id, operation_id, job_id=job_id)
        if job is None:
            raise ResearchR3ValidationError(
                "operation has no persisted batch job", reason="job_not_found"
            )
        return job

    def _describe_registry_evidence(
        self, team_id: str, candidate: Mapping[str, Any]
    ) -> dict[str, Any]:
        version_id = candidate["versionId"]
        decision = None
        try:
            decision = self._registry.get_promotion_decision(
                team_id=team_id, version_id=version_id
            )
        except ResearchRegistryNotFoundError:
            pass
        if decision is not None:
            review = self._registry.get_review(
                team_id=team_id, review_id=decision["reviewId"]
            )
            report = self._registry.get_evaluation_report(
                team_id=team_id, report_id=review["evaluationReportId"]
            )
            return {"report": report, "review": review, "decision": decision}
        reports = self._events_for_version(
            team_id,
            version_id,
            aggregate_type="evaluation_report",
            event_type="evaluation_report.recorded",
        )
        reviews = self._events_for_version(
            team_id,
            version_id,
            aggregate_type="independent_review",
            event_type="independent_review.submitted",
        )
        report = None
        review = None
        if reports:
            report = self._registry.get_evaluation_report(
                team_id=team_id, report_id=reports[-1]["payload"]["reportId"]
            )
        if reviews:
            review = self._registry.get_review(
                team_id=team_id, review_id=reviews[-1]["payload"]["reviewId"]
            )
        return {"report": report, "review": review, "decision": None}

    def _events_for_version(
        self,
        team_id: str,
        version_id: str,
        *,
        aggregate_type: str,
        event_type: str,
    ) -> list[dict[str, Any]]:
        matched: list[dict[str, Any]] = []
        after = 0
        while True:
            page = self._registry.list_events(
                team_id=team_id,
                aggregate_type=aggregate_type,
                event_type=event_type,
                after_sequence=after,
                limit=500,
            )
            if not page:
                break
            for event in page:
                payload = event.get("payload")
                if (
                    isinstance(payload, Mapping)
                    and payload.get("versionId") == version_id
                ):
                    matched.append(event)
            after = int(page[-1]["sequence"])
            if len(page) < 500:
                break
        return matched

    @staticmethod
    def _sync_error(
        message: str,
        *,
        reason: str,
        job: Mapping[str, Any],
        candidate: Mapping[str, Any],
        experiment: Mapping[str, Any],
        round_record: Mapping[str, Any],
        cause: Exception,
    ) -> ResearchR3SyncError:
        return ResearchR3SyncError(
            f"{message}: {type(cause).__name__}: {cause}",
            reason=reason,
            snapshot={
                "job": dict(job),
                "candidate": dict(candidate),
                "experiment": dict(experiment),
                "round": dict(round_record),
            },
        )


def _safe_relative_artifact_path(value: Any) -> bool:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        return False
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return False
    return parts[0] in {"session", "archive"}


def _coordinator_artifact_kind(value: str) -> bool:
    if value in {DAWN_SESSION_KIND, DAWN_LATEST_SNAPSHOT_KIND}:
        return True
    if value.startswith(DAWN_EVIDENCE_KIND_PREFIX):
        return True
    if value.startswith(DAWN_FILE_KIND_PREFIX):
        return _safe_relative_artifact_path(value[len(DAWN_FILE_KIND_PREFIX) :])
    return False


__all__ = [
    "DAWN_EVIDENCE_KIND_PREFIX",
    "DAWN_EVIDENCE_SCHEMA",
    "DAWN_FILE_KIND_PREFIX",
    "DAWN_LATEST_SNAPSHOT_KIND",
    "DAWN_REQUIRED_OUTPUT_KINDS",
    "DAWN_SESSION_KIND",
    "RULE_VERSION",
    "ResearchR3Coordinator",
    "ResearchR3Error",
    "ResearchR3PermissionError",
    "ResearchR3SyncError",
    "ResearchR3ValidationError",
    "make_dawn_cpu_fixture_config",
]
