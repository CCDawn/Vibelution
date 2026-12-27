"""Product wiring for the R3 research batch worker and registry.

This module composes the existing R1 ledger, R3 batch, registry and coordinator
services. It owns no parallel state machine: every durable state transition is
delegated to those services.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from core.infrastructure.developer_sandbox import formal_workspace_path
from core.infrastructure.native_runtime import resolve_native_project_root
from core.web.services.research_batch_service import (
    ResearchBatchConflictError,
    ResearchBatchError,
    ResearchBatchLeaseError,
    ResearchBatchNotFoundError,
    ResearchBatchService,
)
from core.web.services.research_dawn_worker import DawnCpuFixtureRunner
from core.web.services.research_ledger_service import Actor, ResearchLedgerService, Role
from core.web.services.research_r3_coordinator import ResearchR3Coordinator, ResearchR3ValidationError
from core.web.services.research_registry_service import ResearchRegistryService
from core.web.services.team_workflow.storage_ids import safe_storage_component

logger = logging.getLogger(__name__)

PROJECT_ROOT = resolve_native_project_root(Path(__file__).resolve().parents[3])
_RUNNER_CAPABILITIES = ("cpu", "dawn-cpu-fixture", "research-r3")
_RECONCILE_PAGE_SIZE = 100
_ACTIVE_RUNTIME: "ResearchR3Runtime | None" = None
_ACTIVE_RUNTIME_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class ResearchR3StoragePaths:
    """Resolved, team-scoped durability roots for one research team."""

    team_root: Path
    ledger_database: Path
    batch_database: Path
    registry_database: Path
    artifact_store: Path
    staging: Path
    workspace: Path


@dataclass(frozen=True, slots=True)
class ResearchR3TeamContext:
    """Existing services composed for one team and one storage root."""

    team_id: str
    paths: ResearchR3StoragePaths
    ledger: ResearchLedgerService
    batch: ResearchBatchService
    registry: ResearchRegistryService
    coordinator: ResearchR3Coordinator
    runner: DawnCpuFixtureRunner


def _default_project_root() -> Path:
    return PROJECT_ROOT


def load_research_r3_runtime_config():
    """Read the operator-config R3 section and normalize it to its schema."""

    from config.models import ResearchR3RuntimeConfig
    from config.settings import get_config

    research = getattr(get_config(), "research", None)
    value = getattr(research, "r3", None)
    if isinstance(value, ResearchR3RuntimeConfig):
        return value
    return ResearchR3RuntimeConfig.model_validate(value or {})


def _ensure_private_directory(path: Path) -> Path:
    resolved = path.expanduser().resolve(strict=False)
    resolved.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not resolved.is_dir():
        raise ValueError(f"R3 storage path is not a directory: {resolved}")
    if os.name != "nt":
        try:
            os.chmod(resolved, 0o700)
        except OSError:
            logger.warning("Unable to tighten R3 storage permissions: %s", resolved)
    return resolved


def _configured_base(raw: str, project_root: Path) -> Path:
    value = str(raw or "").strip()
    if not value:
        return formal_workspace_path(project_root).resolve(strict=False)
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = formal_workspace_path(project_root) / candidate
    return candidate.resolve(strict=False)


def resolve_research_r3_storage_paths(
    team_id: str,
    *,
    data_dir: str = "",
    artifact_dir: str = "",
    project_root: str | Path | None = None,
) -> ResearchR3StoragePaths:
    """Resolve isolated R3 paths without ever placing a team id directly in a path."""

    normalized_team = str(team_id or "").strip()
    if not normalized_team:
        raise ValueError("team_id must not be blank")
    root = Path(project_root).resolve() if project_root is not None else _default_project_root()
    team_component = safe_storage_component(normalized_team, fallback="team")
    data_base = _configured_base(data_dir, root)
    team_root = _ensure_private_directory(data_base / "teams" / team_component / "research_r3")
    artifact_base = _configured_base(artifact_dir, root) if str(artifact_dir or "").strip() else data_base
    artifact_store = _ensure_private_directory(
        artifact_base / "teams" / team_component / ("r3-artifacts" if artifact_dir else "research_r3/artifacts")
    )
    staging = _ensure_private_directory(team_root / "staging")
    workspace = _ensure_private_directory(team_root / "work")
    return ResearchR3StoragePaths(
        team_root=team_root,
        ledger_database=team_root / "ledger.sqlite3",
        batch_database=team_root / "batch.sqlite3",
        registry_database=team_root / "registry.sqlite3",
        artifact_store=artifact_store,
        staging=staging,
        workspace=workspace,
    )


def build_research_r3_team_context(
    team_id: str,
    *,
    config: Any | None = None,
    project_root: str | Path | None = None,
) -> ResearchR3TeamContext:
    """Build the production/default composition for one research team."""

    selected = config or load_research_r3_runtime_config()
    normalized_team = str(team_id or "").strip()
    paths = resolve_research_r3_storage_paths(
        normalized_team,
        data_dir=str(getattr(selected, "data_dir", "") or ""),
        artifact_dir=str(getattr(selected, "artifact_dir", "") or ""),
        project_root=project_root,
    )
    ledger = ResearchLedgerService(paths.ledger_database)
    batch = ResearchBatchService(
        paths.batch_database,
        paths.artifact_store,
        paths.staging,
        ledger=ledger,
        busy_timeout_ms=5000,
    )
    registry = ResearchRegistryService(
        paths.registry_database,
        artifact_store_dir=paths.artifact_store,
        ledger=ledger,
    )
    dawn_root = str(getattr(selected, "dawn_root", "") or "").strip() or None
    dawn_python = str(getattr(selected, "dawn_python", "") or "").strip() or None
    runner = DawnCpuFixtureRunner(
        dawn_root=dawn_root,
        python_executable=dawn_python,
        workspace_root=paths.workspace,
    )
    coordinator = ResearchR3Coordinator(
        ledger=ledger,
        batch=batch,
        registry=registry,
        runner=runner,
        workspace_root=paths.workspace,
    )
    return ResearchR3TeamContext(
        team_id=normalized_team,
        paths=paths,
        ledger=ledger,
        batch=batch,
        registry=registry,
        coordinator=coordinator,
        runner=runner,
    )


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class ResearchR3Runtime:
    """Lifecycle-owned maintenance tick and single-worker executor."""

    def __init__(
        self,
        config: Any,
        *,
        project_root: str | Path | None = None,
    ) -> None:
        self._config = config
        self._project_root = Path(project_root).resolve() if project_root is not None else _default_project_root()
        self._team_ids = tuple(
            dict.fromkeys(str(item).strip() for item in list(getattr(config, "team_ids", []) or []) if str(item).strip())
        )
        if not self._team_ids:
            raise ValueError("research.r3.team_ids must contain at least one team when enabled")
        self._worker_id = str(getattr(config, "worker_id", "") or "").strip() or (
            f"research-r3-{socket.gethostname()}-{os.getpid()}"
        )
        self._worker_actor_id = (
            str(getattr(config, "worker_actor_id", "") or "").strip() or self._worker_id
        )
        self._lease_ttl_ms = int(getattr(config, "lease_ttl_ms", 60_000))
        self._poll_interval = max(0.05, float(getattr(config, "poll_interval_seconds", 2.0)))
        self._contexts: dict[str, ResearchR3TeamContext] = {}
        self._reconcile_cursors: dict[str, str | None] = {}
        self._tick_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._state: dict[str, Any] = {
            "enabled": True,
            "started": True,
            "closed": False,
            "workerId": self._worker_id,
            "workerActorId": self._worker_actor_id,
            "teamIds": list(self._team_ids),
            "startedAt": _utc_now(),
            "stoppedAt": None,
            "lastTickAt": None,
            "tickCount": 0,
            "recoveredLeaseCount": 0,
            "executedJobCount": 0,
            "failedJobCount": 0,
            "lastError": "",
            "activeExecution": None,
        }

    @property
    def worker_id(self) -> str:
        return self._worker_id

    def status(self) -> dict[str, Any]:
        with self._state_lock:
            snapshot = dict(self._state)
            snapshot["teamIds"] = list(self._state.get("teamIds") or [])
            active = self._state.get("activeExecution")
            snapshot["activeExecution"] = dict(active) if isinstance(active, dict) else None
            return snapshot

    def _record_error(self, error: BaseException) -> None:
        with self._state_lock:
            self._state["lastError"] = f"{type(error).__name__}: {error}"[:1000]

    def _context(self, team_id: str) -> ResearchR3TeamContext:
        context = self._contexts.get(team_id)
        if context is None:
            context = build_research_r3_team_context(
                team_id,
                config=self._config,
                project_root=self._project_root,
            )
            self._contexts[team_id] = context
        return context

    def _ensure_worker_active(self, context: ResearchR3TeamContext) -> bool:
        try:
            existing = context.batch.get_worker(
                team_id=context.team_id, worker_id=self._worker_id
            )
        except ResearchBatchNotFoundError:
            registered = context.coordinator.register_worker(
                team_id=context.team_id,
                worker_id=self._worker_id,
                actor=Actor(self._worker_actor_id, Role.EXECUTOR),
                capabilities=_RUNNER_CAPABILITIES,
                lease_ttl_ms=self._lease_ttl_ms,
            )
            return bool(registered.get("active"))
        if str(existing.get("actorId") or "") != self._worker_actor_id:
            raise ResearchBatchConflictError(
                "worker_id 已绑定其他 actor", reason="worker_actor"
            )
        return bool(existing.get("active"))

    def _reconcile_succeeded(self, context: ResearchR3TeamContext) -> None:
        after_job_id = self._reconcile_cursors.get(context.team_id)
        jobs = context.batch.list_jobs(
            team_id=context.team_id,
            status="succeeded",
            limit=_RECONCILE_PAGE_SIZE,
            after_job_id=after_job_id,
        )
        for job in jobs:
            sync = job.get("ledgerSync") if isinstance(job.get("ledgerSync"), dict) else {}
            start = sync.get("start") if isinstance(sync.get("start"), dict) else {}
            submit = sync.get("submit") if isinstance(sync.get("submit"), dict) else {}
            if start.get("status") == "synced" and submit.get("status") == "synced":
                continue
            try:
                context.coordinator.reconcile_job_ledger(
                    team_id=context.team_id,
                    operation_id=self._operation_id(job),
                    job_id=job["jobId"],
                )
            except Exception as exc:  # noqa: BLE001 - cross-store sync is retried next tick
                self._record_error(exc)
        if len(jobs) < _RECONCILE_PAGE_SIZE:
            self._reconcile_cursors[context.team_id] = None
        else:
            self._reconcile_cursors[context.team_id] = str(jobs[-1]["jobId"])

    @staticmethod
    def _operation_id(job: dict[str, Any]) -> str:
        spec = job.get("spec") if isinstance(job.get("spec"), dict) else {}
        config = spec.get("config") if isinstance(spec.get("config"), dict) else {}
        coordinator = config.get("coordinator") if isinstance(config.get("coordinator"), dict) else {}
        operation = str(coordinator.get("operationId") or "").strip()
        if not operation:
            raise ValueError(f"job {job.get('jobId')} lacks coordinator operationId")
        return operation

    def _execute_claimed(
        self,
        context: ResearchR3TeamContext,
        job_id: str,
        lease: dict[str, Any],
    ) -> dict[str, Any]:
        lease_id = str(lease["leaseId"])
        epoch = int(lease["fencingEpoch"])
        try:
            result = context.coordinator.execute_dawn_fixture(
                team_id=context.team_id,
                job_id=job_id,
                worker_id=self._worker_id,
                lease_id=lease_id,
                fencing_epoch=epoch,
            )
            operation_id = self._operation_id(context.batch.get_job(team_id=context.team_id, job_id=job_id))
            try:
                context.coordinator.reconcile_job_ledger(
                    team_id=context.team_id,
                    operation_id=operation_id,
                    job_id=job_id,
                )
            except Exception as exc:  # noqa: BLE001 - durable sync status retries later
                self._record_error(exc)
            return {"outcome": "succeeded", "jobId": job_id, "receipt": result}
        except ResearchBatchLeaseError as exc:
            return {"outcome": "lease_lost", "jobId": job_id, "reason": exc.reason}
        except Exception as exc:  # noqa: BLE001 - turn an owned worker failure into a terminal job
            if isinstance(exc, ResearchR3ValidationError) and exc.reason == "workspace_busy":
                # A draining predecessor may still be rolling back its last chunk.
                # Release only our own fenced attempt and let the next tick retry.
                try:
                    context.batch.release_lease(
                        team_id=context.team_id,
                        job_id=job_id,
                        worker_id=self._worker_id,
                        lease_id=lease_id,
                        fencing_epoch=epoch,
                        reason=exc.reason,
                    )
                except ResearchBatchLeaseError as lost:
                    return {"outcome": "lease_lost", "jobId": job_id, "reason": lost.reason}
                except ResearchBatchError as error:
                    self._record_error(error)
                    return {"outcome": "release_failed", "jobId": job_id}
                return {"outcome": "deferred", "jobId": job_id, "reason": exc.reason}
            failure_code = type(exc).__name__
            failure_reason = str(exc).strip() or failure_code
            try:
                current = context.batch.get_job(
                    team_id=context.team_id, job_id=job_id
                )
                if current.get("status") == "failed":
                    return {
                        "outcome": "failed",
                        "jobId": job_id,
                        "error": str(
                            current.get("failureReason") or failure_reason
                        ),
                    }
            except ResearchBatchError:
                pass
            try:
                context.coordinator.fail_job(
                    team_id=context.team_id,
                    job_id=job_id,
                    worker_id=self._worker_id,
                    lease_id=lease_id,
                    fencing_epoch=epoch,
                    failure_code=failure_code,
                    failure_reason=failure_reason[:4000],
                )
                return {"outcome": "failed", "jobId": job_id, "error": failure_reason}
            except Exception as fail_error:  # noqa: BLE001 - preserve runtime progress
                self._record_error(fail_error)
                lease_lost = isinstance(fail_error, ResearchBatchLeaseError)
                return {
                    "outcome": "lease_lost" if lease_lost else "finalize_failed",
                    "jobId": job_id,
                    "reason": getattr(fail_error, "reason", type(fail_error).__name__),
                    "error": failure_reason,
                }

    def _wait_execution(
        self,
        context: ResearchR3TeamContext,
        job_id: str,
        lease: dict[str, Any],
        thread: threading.Thread,
        should_stop: Callable[[], bool],
    ) -> None:
        while thread.is_alive() and not should_stop():
            thread.join(timeout=0.05)
        if thread.is_alive() and should_stop():
            try:
                released = context.batch.release_lease(
                    team_id=context.team_id,
                    job_id=job_id,
                    worker_id=self._worker_id,
                    lease_id=str(lease["leaseId"]),
                    fencing_epoch=int(lease["fencingEpoch"]),
                    reason="runtime_shutdown",
                )
                del released
            except ResearchBatchError:
                pass
            join_budget = min(15.0, max(1.0, self._lease_ttl_ms / 3000.0 + 2.0))
            thread.join(timeout=join_budget)

    def tick_once(
        self,
        *,
        team_id: str | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        stop = should_stop or (lambda: False)
        teams = (str(team_id).strip(),) if team_id else self._team_ids
        if any(not item for item in teams):
            raise ValueError("team_id must not be blank")
        with self._tick_lock:
            if stop():
                return {"stopped": True, "ticks": 0}
            ticks = 0
            for current_team in teams:
                if stop():
                    break
                context = self._context(current_team)
                worker_active = False
                try:
                    worker_active = self._ensure_worker_active(context)
                except Exception as exc:  # noqa: BLE001 - keep team maintenance running
                    # A configured actor mismatch or registration race must not claim work.
                    self._record_error(exc)
                expired = context.batch.expire_leases(team_id=current_team)
                if expired:
                    with self._state_lock:
                        self._state["recoveredLeaseCount"] = int(self._state["recoveredLeaseCount"]) + len(expired)
                self._reconcile_succeeded(context)
                queued = (
                    context.batch.list_jobs(
                        team_id=current_team, status="queued", limit=1
                    )
                    if worker_active
                    else []
                )
                ticks += 1
                if not queued or stop():
                    continue
                job_id = str(queued[0]["jobId"])
                try:
                    lease = context.coordinator.claim_job(
                        team_id=current_team,
                        job_id=job_id,
                        worker_id=self._worker_id,
                    )
                except ResearchBatchError:
                    continue
                with self._state_lock:
                    self._state["activeExecution"] = {
                        "teamId": current_team,
                        "jobId": job_id,
                        "leaseId": lease["leaseId"],
                        "fencingEpoch": lease["fencingEpoch"],
                    }
                outcome: dict[str, Any] = {}

                def run_job() -> None:
                    outcome.update(self._execute_claimed(context, job_id, lease))

                execution = threading.Thread(
                    target=run_job,
                    name=f"research-r3-exec-{job_id}",
                    daemon=True,
                )
                execution.start()
                self._wait_execution(context, job_id, lease, execution, stop)
                with self._state_lock:
                    self._state["activeExecution"] = None
                    if outcome.get("outcome") == "succeeded":
                        self._state["executedJobCount"] = int(self._state["executedJobCount"]) + 1
                    elif outcome.get("outcome") == "failed":
                        self._state["failedJobCount"] = int(self._state["failedJobCount"]) + 1
                if outcome.get("outcome") == "succeeded":
                    self._reconcile_succeeded(context)
            with self._state_lock:
                self._state["tickCount"] = int(self._state["tickCount"]) + 1
                self._state["lastTickAt"] = _utc_now()
            return {"stopped": bool(stop()), "ticks": ticks}

    def run_until(self, should_stop: Callable[[], bool]) -> dict[str, Any]:
        try:
            while not should_stop():
                try:
                    self.tick_once(should_stop=should_stop)
                except Exception as exc:  # noqa: BLE001 - runtime remains alive and reports failure
                    self._record_error(exc)
                    logger.warning("Research R3 runtime tick failed: %s", type(exc).__name__)
                deadline = time.monotonic() + self._poll_interval
                while not should_stop() and time.monotonic() < deadline:
                    time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        finally:
            with self._state_lock:
                self._state["closed"] = True
                self._state["stoppedAt"] = _utc_now()
                self._state["activeExecution"] = None
        return self.status()


def run_research_r3_runtime(*, should_stop: Callable[[], bool]) -> dict[str, Any]:
    """Lifespan entry point; returns immediately when runtime is disabled."""

    config = load_research_r3_runtime_config()
    if not bool(getattr(config, "enabled", False)):
        return {"started": False, "enabled": False, "closed": True}
    runtime = ResearchR3Runtime(config)
    global _ACTIVE_RUNTIME
    with _ACTIVE_RUNTIME_LOCK:
        _ACTIVE_RUNTIME = runtime
    try:
        return runtime.run_until(should_stop)
    finally:
        with _ACTIVE_RUNTIME_LOCK:
            if _ACTIVE_RUNTIME is runtime:
                _ACTIVE_RUNTIME = None


def get_active_research_r3_runtime() -> ResearchR3Runtime | None:
    with _ACTIVE_RUNTIME_LOCK:
        return _ACTIVE_RUNTIME


def research_r3_runtime_status() -> dict[str, Any]:
    active = get_active_research_r3_runtime()
    if active is not None:
        return active.status()
    config = load_research_r3_runtime_config()
    return {
        "enabled": bool(getattr(config, "enabled", False)),
        "started": False,
        "closed": True,
        "teamIds": list(getattr(config, "team_ids", []) or []),
    }


def tick_research_r3_runtime(*, team_id: str | None = None) -> dict[str, Any]:
    active = get_active_research_r3_runtime()
    if active is None:
        raise RuntimeError("research R3 runtime is not active")
    return active.tick_once(team_id=team_id)
