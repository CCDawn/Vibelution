"""Managed external-Agent task lifecycle owned by the Vibelution backend."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
import weakref
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.external_agent.contracts import (
    GUIDE_URI,
    GUIDE_VERSION,
    TASK_FAILURE_REASONS,
    TASK_ACTIVE_STATUSES,
    TASK_TERMINAL_STATUSES,
)

from .policy import (
    DEFAULT_EXTERNAL_AGENT_PERMISSION_CEILING,
    external_mcp_eligibility,
    list_externally_callable_agents,
)
from .store import (
    ExternalAgentTaskConflictError,
    ExternalAgentTaskNotFoundError,
    ExternalAgentTaskStore,
)
from vibelution_storage import resolve_project_runtime_home


logger = logging.getLogger(__name__)


class ExternalAgentTaskError(RuntimeError):
    """Base managed external-Agent error."""

    def __init__(self, message: str, *, code: str = "EXTERNAL_AGENT_ERROR") -> None:
        super().__init__(message)
        self.code = str(code or "EXTERNAL_AGENT_ERROR")


class ExternalAgentAccessError(ExternalAgentTaskError):
    """Fail-closed not-found or capability error."""


class ExternalAgentConflictError(ExternalAgentTaskError):
    """Stale task or approval decision conflict."""


@dataclass(frozen=True)
class ExternalAgentTaskServiceDependencies:
    list_agents: Callable[..., list[dict[str, Any]]]
    get_agent: Callable[..., dict[str, Any] | None]
    active_team_lookup: Callable[[str], dict[str, Any] | None]
    create_session: Callable[..., dict[str, Any]]
    submit_message: Callable[..., dict[str, Any]]
    get_session_detail: Callable[..., dict[str, Any] | None]
    list_approvals: Callable[..., list[dict[str, Any]]]
    resolve_approval: Callable[..., dict[str, Any]]
    stop_turn: Callable[..., dict[str, Any]]
    record_event: Callable[..., Any] | None = None
    register_approval_session: Callable[..., None] | None = None
    unregister_approval_session: Callable[..., None] | None = None
    registered_approval_task: Callable[..., str] | None = None
    preview_bound_approval: Callable[..., dict[str, Any]] | None = None
    resolve_bound_approval: Callable[..., dict[str, Any]] | None = None
    snapshot_live_output: Callable[[str], Any] | None = None


@dataclass(frozen=True)
class _CachedTaskProgress:
    progress: dict[str, Any]
    observed_updated_at: str
    awaiting_approval: bool
    turn_id: str
    revision: int
    live_backed: bool
    cached_at_monotonic: float


_PROGRESS_PHASES = frozenset(
    {"thinking", "tool_calling", "answering", "awaiting_approval", "unknown"}
)
_PROGRESS_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}\Z")
_PROGRESS_MAX_BYTES = 256
_PROGRESS_CACHE_TTL_SECONDS = 2.5
_ACTIVE_TOOL_STATUSES = frozenset(
    {
        "running",
        "pending",
        "queued",
        "in_progress",
        "submitted",
        "tooling",
        "started",
        "executing",
    }
)
_LIVE_TOOL_STAGES = frozenset(
    {"tool", "tooling", "tool_call", "tool_calling", "tools", "executing_tool"}
)
_LIVE_ANSWERING_STAGES = frozenset(
    {
        "answering",
        "responding",
        "assistant_response",
        "model_responding",
        "streaming",
        "output",
        "final_answer",
    }
)
_LIVE_THINKING_STAGES = frozenset(
    {
        "thinking",
        "reasoning",
        "model_thinking",
        "server_thinking",
        "model_request",
        "model_queue",
        "model_retry",
        "model_transport",
        "prepare",
        "context_prepare",
        "agent_prepare",
        "history_restore",
        "followup_prepare",
        "prepare_prompt_snapshot",
        "prepare_agent_context",
        "prepare_agent_runtime",
        "prepare_history_assembly",
        "prepare_turn_start",
        "prepare_completed",
        "queued",
        "working",
        "initial",
        "worker_loop",
        "user_submit",
        "request",
    }
)
_DETAIL_EXPLICIT_THINKING_PHASES = frozenset(
    {"thinking", "reasoning", "model_thinking", "server_thinking"}
)


_PROFILES = ("read_only", "workspace_write", "full_access")
_TERMINAL_PHASES = frozenset(
    {
        "idle",
        "ready",
        "completed",
        "succeeded",
        "failed",
        "error",
        "stopped",
        "cancelled",
        "interrupted",
    }
)
_RUNNING_PHASES = frozenset(
    {"queued", "running", "working", "busy", "stopping", "cancelling"}
)
_RESUMABLE_PHASES = frozenset({"needs_continue", "paused_limit"})
_APPROVAL_DECISIONS = frozenset(
    {"accept", "acceptForSession", "acceptAlways", "decline", "cancel"}
)
_MAX_TASK_CHARS = 64_000
_MAX_RESULT_CHARS = 8_000
_MAX_MANAGED_CONTINUATIONS = 3
_MANAGED_CONTINUATION_PROMPT = (
    "继续完成当前外部 Agent 任务；复用已有上下文，完成剩余工作并给出最终结果。"
)
_POLL_AFTER_MS = 500

# Gateway configuration reloads can create a second service instance while
# the old instance is still resolving a task. Both must serialize against the
# same task in this process. Weak values release idle locks automatically.
_PROCESS_TASK_LOCKS_GUARD = threading.Lock()
_PROCESS_TASK_LOCKS: weakref.WeakValueDictionary[tuple[str, str], Any] = weakref.WeakValueDictionary()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso(value: str) -> datetime | None:
    normalized = str(value or "").strip()
    if not normalized:
        return None
    try:
        parsed = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _digest(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()}"


def _clip(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _monotonic() -> float:
    return time.monotonic()


def _attr_or_key(source: Any, *names: str) -> Any:
    if isinstance(source, dict):
        for name in names:
            if name in source:
                return source[name]
        return None
    for name in names:
        if hasattr(source, name):
            return getattr(source, name)
    return None


def _sanitize_tool_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    if value in {".", ".."}:
        return None
    if not _PROGRESS_TOOL_NAME_RE.fullmatch(value):
        return None
    return value


def _latest_iso_timestamp(*candidates: Any) -> str | None:
    latest_dt: datetime | None = None
    for raw in candidates:
        if not isinstance(raw, str):
            continue
        parsed = _parse_iso(raw)
        if parsed is None:
            continue
        if latest_dt is None or parsed > latest_dt:
            latest_dt = parsed
    if latest_dt is None:
        return None
    return latest_dt.isoformat().replace("+00:00", "Z")


def _extract_tool_call_stats(tool_calls: Any) -> tuple[bool, str | None, int]:
    if not isinstance(tool_calls, list):
        return False, None, 0
    has_running = False
    active_tool_name: str | None = None
    completed = 0
    for item in tool_calls:
        if not isinstance(item, dict):
            continue
        raw_status = str(item.get("status") or "").strip().lower()
        if raw_status in _ACTIVE_TOOL_STATUSES:
            has_running = True
            candidate = (
                item.get("name") or item.get("toolName") or item.get("tool_name")
            )
            active_tool_name = _sanitize_tool_name(candidate)
        else:
            completed += 1
    return has_running, active_tool_name, completed


def _bound_progress_payload(
    *,
    phase: str,
    active_tool_name: str | None,
    completed_tool_calls: int,
    last_activity_at: str | None,
    awaiting_approval: bool,
) -> dict[str, Any]:
    normalized_phase = phase if phase in _PROGRESS_PHASES else "unknown"
    sanitized_tool = _sanitize_tool_name(active_tool_name)
    normalized_count = max(0, int(completed_tool_calls))
    normalized_ts = _latest_iso_timestamp(last_activity_at)
    payload: dict[str, Any] = {
        "phase": normalized_phase,
        "activeToolName": sanitized_tool,
        "completedToolCalls": normalized_count,
        "lastActivityAt": normalized_ts,
        "awaitingApproval": bool(awaiting_approval),
    }

    def _byte_len(candidate: dict[str, Any]) -> int:
        return len(json.dumps(candidate, ensure_ascii=False).encode("utf-8"))

    if _byte_len(payload) > _PROGRESS_MAX_BYTES and normalized_ts:
        parsed = _parse_iso(normalized_ts)
        if parsed is not None:
            payload["lastActivityAt"] = (
                parsed.replace(microsecond=0).isoformat().replace("+00:00", "Z")
            )
    if _byte_len(payload) > _PROGRESS_MAX_BYTES:
        payload["activeToolName"] = None
    if _byte_len(payload) > _PROGRESS_MAX_BYTES:
        payload["lastActivityAt"] = None
    return payload


def default_dependencies() -> ExternalAgentTaskServiceDependencies:
    from core.web.services import agent_directory_service, session_service
    from core.web.services.runtime_scene_service import record_runtime_scene_event
    from core.web.services.session import live_output, tool_approvals
    from core.web.services.team import team_membership
    from core.web.services.external_agent.approval_binding import (
        register_external_session, registered_external_task, unregister_external_session,
    )

    return ExternalAgentTaskServiceDependencies(
        list_agents=agent_directory_service.list_agents,
        get_agent=agent_directory_service.get_agent,
        active_team_lookup=team_membership._find_active_team_for_agent,
        create_session=session_service.create_chat_session,
        submit_message=session_service.submit_session_message,
        get_session_detail=session_service.get_session_detail,
        list_approvals=tool_approvals.list_tool_approval_requests,
        resolve_approval=tool_approvals.resolve_tool_approval_request,
        stop_turn=session_service.request_stop_session_turn,
        record_event=record_runtime_scene_event,
        register_approval_session=register_external_session,
        unregister_approval_session=unregister_external_session,
        registered_approval_task=registered_external_task,
        preview_bound_approval=tool_approvals.preview_external_task_approval,
        resolve_bound_approval=tool_approvals.resolve_external_task_approval,
        snapshot_live_output=live_output.snapshot_session_live_output,
    )


class ExternalAgentTaskService:
    def __init__(
        self,
        store: ExternalAgentTaskStore,
        *,
        dependencies: ExternalAgentTaskServiceDependencies | None = None,
        operator_permission_ceiling: str = "read_only",
        runtime_permission_ceiling: str = "workspace_write",
        lease_seconds: int = 30,
        max_task_seconds: int = 1800,
        max_concurrent_tasks_per_owner: int = 4,
        max_concurrent_tasks_per_agent: int = 1,
        enabled: bool = True,
        allowed_agent_ids: Iterable[str] = (),
        denied_agent_ids: Iterable[str] = (),
        approval_persist_enabled: bool = False,
    ) -> None:
        self.store = store
        self.dependencies = dependencies or default_dependencies()
        self.operator_permission_ceiling = self._profile(operator_permission_ceiling)
        self.runtime_permission_ceiling = self._profile(runtime_permission_ceiling)
        self.lease_seconds = max(5, min(int(lease_seconds), 300))
        self.max_task_seconds = max(5, min(int(max_task_seconds), 7200))
        self.max_concurrent_tasks_per_owner = max(
            1, min(int(max_concurrent_tasks_per_owner), 32)
        )
        self.max_concurrent_tasks_per_agent = max(
            1, min(int(max_concurrent_tasks_per_agent), 8)
        )
        self.enabled = bool(enabled)
        self.allowed_agent_ids = frozenset(
            str(item or "").strip()
            for item in allowed_agent_ids
            if str(item or "").strip()
        )
        self.denied_agent_ids = frozenset(
            str(item or "").strip()
            for item in denied_agent_ids
            if str(item or "").strip()
        )
        self.approval_persist_enabled = bool(approval_persist_enabled)
        self._refresh_lock = threading.RLock()
        self._progress_cache_lock = threading.Lock()
        self._progress_cache: dict[str, _CachedTaskProgress] = {}
        self._progress_cache_ttl_seconds = _PROGRESS_CACHE_TTL_SECONDS
        # Only build_default_service installs the trusted native admission seam.
        # Custom/injected services retain their existing dependency contract.
        self._native_start_admission = None

    def list_agents(self, *, limit: int = 50) -> dict[str, Any]:
        self._require_gateway_enabled()
        bounded_limit = max(1, min(int(limit), 200))
        agents = self.dependencies.list_agents(include_archived=False, detail="summary")
        items = list_externally_callable_agents(
            agents,
            eligibility=self._eligibility,
        )[:bounded_limit]
        self._record_gateway_event(
            "external_agent.discovery.completed",
            fields={
                "observedCount": len(agents),
                "eligibleCount": len(items),
                "deniedCount": max(0, len(agents) - len(items)),
            },
        )
        return {
            "status": "ok",
            "count": len(items),
            "agents": items,
            "guideUri": GUIDE_URI,
            "guideVersion": GUIDE_VERSION,
        }

    def start_task(
        self, *, owner_id: str, adapter_connection_id: str, capabilities: set[str], agent_id: str,
        task: str, permission_profile: str, client_request_id: str, title: str, runtime_revision: str,
        include_private: bool = False,
    ) -> dict[str, Any]:
        admission = self._native_start_admission() if self._native_start_admission is not None else nullcontext(None)
        with admission as gateway:
            record, created, resolved_agent_id, normalized_task, effective = self._admit_start_task(
                owner_id=owner_id, adapter_connection_id=adapter_connection_id, capabilities=capabilities,
                agent_id=agent_id, task=task, permission_profile=permission_profile, client_request_id=client_request_id,
                title=title, runtime_revision=runtime_revision, gateway=gateway)
        if not created:
            return self._public_task(record, include_private=include_private)
        # The durable queued row now blocks an access change. Do not retain
        # lifecycle across Session compilation, writer work or model submit.
        return self._start_native_task(record, resolved_agent_id=resolved_agent_id,
            normalized_task=normalized_task, title=title, effective=effective,
            runtime_revision=runtime_revision, include_private=include_private)

    def _admit_start_task(
        self,
        *,
        owner_id: str,
        adapter_connection_id: str,
        capabilities: set[str],
        agent_id: str,
        task: str,
        permission_profile: str,
        client_request_id: str,
        title: str,
        runtime_revision: str,
        gateway=None,
    ):
        del capabilities  # Reserved for future per-start capability checks.
        if gateway is not None and not gateway.enabled:
            raise ExternalAgentAccessError("Managed external-Agent gateway is disabled", code="GATEWAY_NOT_READY")
        if gateway is None:
            self._require_gateway_enabled()
        normalized_task = str(task or "").strip()
        if not normalized_task:
            raise ValueError("task is required")
        if len(normalized_task) > _MAX_TASK_CHARS:
            raise ValueError(f"task exceeds {_MAX_TASK_CHARS} characters")
        agent = self.dependencies.get_agent(
            str(agent_id or "").strip(), include_archived=False
        )
        try:
            if gateway is None:
                # Non-MCP subclasses retain their independent virtual policy.
                self._require_eligible(agent)
            else:
                self._require_eligible(agent, gateway=gateway)
        except ExternalAgentAccessError as exc:
            self._record_gateway_event(
                "external_agent.execution.denied",
                fields={"reasonCode": exc.code},
                outcome="denied",
            )
            raise
        resolved_agent_id = str(
            (agent or {}).get("agentId") or (agent or {}).get("id") or ""
        ).strip()
        effective = self._effective_profile(permission_profile, agent or {})
        normalized_request_id = _clip(client_request_id, 200)
        existing = self.store.find_idempotent(
            owner_id=owner_id,
            client_request_id=normalized_request_id,
        )
        if existing is None:
            active = self.store.list_nonterminal()
            owner_active = sum(
                1 for item in active if self.store.owner_matches(item, owner_id)
            )
            agent_active = sum(
                1
                for item in active
                if str(item.get("agentId") or "") == resolved_agent_id
            )
            if owner_active >= self.max_concurrent_tasks_per_owner:
                raise ExternalAgentConflictError(
                    "external Agent owner concurrency limit reached",
                    code="TASK_CONFLICT",
                )
            if agent_active >= self.max_concurrent_tasks_per_agent:
                raise ExternalAgentConflictError(
                    "external Agent concurrency limit reached",
                    code="TASK_CONFLICT",
                )
        request_digest = _digest(
            json.dumps(
                {
                    "agentId": resolved_agent_id,
                    "taskDigest": _digest(normalized_task),
                    "permissionProfile": str(permission_profile or "read_only").strip(),
                    "title": _clip(title, 160),
                },
                sort_keys=True,
                ensure_ascii=False,
            )
        )
        try:
            record, created = self.store.create_task(
                owner_id=owner_id,
                agent_id=resolved_agent_id,
                task_digest=_digest(normalized_task),
                client_request_id=normalized_request_id,
                request_digest=request_digest,
                permission_profile=effective,
                lease_seconds=self.lease_seconds,
                adapter_connection_id=adapter_connection_id,
                runtime_revision=runtime_revision,
                max_task_seconds=self.max_task_seconds,
            )
        except ExternalAgentTaskConflictError as exc:
            raise ExternalAgentConflictError(str(exc), code="TASK_CONFLICT") from exc

        return record, created, resolved_agent_id, normalized_task, effective

    def _task_lock(self, task_id: str):
        # Serialize this task within the process, including service reloads;
        # unrelated tasks remain available while a Session is provisioned.
        # Match the store's trimmed filename identity, including Windows'
        # case-insensitive path aliases.
        key = (os.path.normcase(str(self.store.root)), os.path.normcase(str(task_id or "").strip()))
        with _PROCESS_TASK_LOCKS_GUARD:
            lock = _PROCESS_TASK_LOCKS.get(key)
            if lock is None:
                lock = threading.RLock()
                _PROCESS_TASK_LOCKS[key] = lock
            return lock

    def _start_native_task(self, record, *, resolved_agent_id, normalized_task,
                           title, effective, runtime_revision, include_private):
        with self._task_lock(record["taskId"]):
            record = self.store.get_task(record["taskId"])
            if str(record.get("status") or "") in TASK_TERMINAL_STATUSES:
                return self._public_task(record, include_private=include_private)
            if not str(record.get("sessionId") or "").strip():
                session_id = ""
                submission_attempted = False
                try:
                    session = self.dependencies.create_session(
                        agent_id=resolved_agent_id,
                        title=_clip(title, 160) or f"[external] {resolved_agent_id}",
                        created_by="external_agent_task",
                        conversation_index_kind="hidden",
                        session_metadata={
                            "source": "external_agent_task",
                            "externalTaskId": record["taskId"],
                            "effectivePermissionProfile": effective,
                            "runtimeRevision": str(runtime_revision or "").strip(),
                        },
                        lightweight=True,
                        activate=False,
                    )
                    session_id = str(
                        session.get("sessionId")
                        or session.get("conversationId")
                        or session.get("id")
                        or ""
                    ).strip()
                    if not session_id:
                        raise RuntimeError(
                            "hidden external task session returned no sessionId"
                        )
                    if self.dependencies.register_approval_session is not None:
                        registration = {"launcher_local": True} if record.get("localAuthorityFingerprint") else {}
                        self.dependencies.register_approval_session(
                            task_id=record["taskId"], session_id=session_id, agent_id=resolved_agent_id,
                            **registration,
                        )
                    # Persist the association before submission. If its result
                    # is ambiguous, reconciliation must stop rather than retry.
                    record = self._transition(
                        record["taskId"], status="queued", expected_revision=int(record["revision"]),
                        reason_code="submission_pending", fields={"sessionId": session_id},
                    )
                    submission_attempted = True
                    submitted = self.dependencies.submit_message(
                        session_id,
                        normalized_task,
                        message_source="external_agent_task",
                        message_metadata={
                            "source": "external_agent_task",
                            "taskId": record["taskId"],
                            "effectivePermissionProfile": effective,
                            "allowInternalAutoContinue": True,
                            "runtimeRevision": str(runtime_revision or "").strip(),
                        },
                        lightweight_response=True,
                        include_started_turn_id=True,
                    )
                    turn_id = str(
                        submitted.get("turnId")
                        or submitted.get("startedTurnId")
                        or submitted.get("activeTurnId")
                        or ""
                    ).strip()
                    record = self._transition(
                        record["taskId"],
                        status="running",
                        expected_revision=int(self.store.get_task(record["taskId"])["revision"]),
                        reason_code="turn_started",
                        fields={"sessionId": session_id, "turnId": turn_id},
                    )
                    self._record_event("external_agent.task.started", record)
                except Exception:
                    if submission_attempted:
                        try:
                            self._request_cancel(
                                self.store.get_task(record["taskId"]), terminal_status="cancelled",
                                reason_code="submission_unconfirmed",
                            )
                        except Exception:
                            # Keep the binding and durable submission_pending or
                            # cancelling state until a later stop confirmation.
                            pass
                        raise
                    if session_id and self.dependencies.unregister_approval_session is not None:
                        self.dependencies.unregister_approval_session(
                            task_id=record["taskId"], session_id=session_id, agent_id=resolved_agent_id,
                        )
                    latest = self.store.get_task(record["taskId"])
                    if str(latest.get("status") or "") not in TASK_TERMINAL_STATUSES:
                        self._transition(
                            record["taskId"],
                            status="failed",
                            expected_revision=int(latest["revision"]),
                            reason_code="task_start_failed",
                            fields={
                                "error": {
                                    "code": "TASK_START_FAILED",
                                    "message": "Agent task could not be started.",
                                }
                            },
                        )
                    raise
            else:
                record = self.store.get_task(record["taskId"])
            return self._public_task(record, include_private=include_private)

    def get_task(self, *, owner_id: str, task_id: str) -> dict[str, Any]:
        with self._refresh_lock:
            record = self._owned_task(owner_id, task_id)
            record, approvals, detail = self._refresh_with_detail(record)
            progress = self._resolve_progress(
                record, pending_approvals=approvals, session_detail=detail
            )
        return self._public_task(
            record, pending_approvals=approvals, progress=progress
        )

    def get_task_for_request(self, *, owner_id: str, client_request_id: str,
                             include_private: bool = False) -> dict[str, Any]:
        """Recover a lost acceptance using its already-persisted capability.

        Unknown requests and requests owned by another capability have the
        same denial. This lookup never creates or resubmits work.
        """
        with self._refresh_lock:
            record = self.store.find_idempotent(owner_id=owner_id, client_request_id=client_request_id)
            if record is None:
                corrupted_ids = self.store.list_corrupted_task_ids()
                if corrupted_ids:
                    # A corrupted on-disk projection must stay distinguishable
                    # from a request that was never persisted: this recovery
                    # answer is degraded, not simply "absent". The denial code
                    # stays TASK_NOT_FOUND because restart/cleanup consumers
                    # branch on it exactly.
                    logger.warning(
                        "external_agent_task_recovery degraded corruptRecords=%d ids=%s",
                        len(corrupted_ids),
                        corrupted_ids[:8],
                    )
                    self._record_gateway_event(
                        "external_agent.task_recovery.degraded",
                        fields={
                            "corruptedRecordCount": len(corrupted_ids),
                            "corruptedTaskIds": corrupted_ids[:24],
                        },
                        outcome="degraded",
                    )
                    raise ExternalAgentAccessError(
                        "external Agent task was not found; task store holds "
                        f"{len(corrupted_ids)} corrupted record(s) and recovery is degraded",
                        code="TASK_NOT_FOUND",
                    )
                raise ExternalAgentAccessError("external Agent task was not found", code="TASK_NOT_FOUND")
            record, approvals, detail = self._refresh_with_detail(record)
            progress = self._resolve_progress(
                record, pending_approvals=approvals, session_detail=detail
            )
        return self._public_task(
            record,
            pending_approvals=approvals,
            include_private=include_private,
            progress=progress,
        )

    def resolve_approval(
        self,
        *,
        owner_id: str,
        capabilities: set[str],
        task_id: str,
        approval_id: str,
        decision: str,
        expected_revision: str,
        reason: str,
    ) -> dict[str, Any]:
        self._owned_task(owner_id, task_id)
        # Native approval applies a side effect before the adapter records it.
        # Serialize that interval with renewal, cancellation and projection.
        with self._task_lock(task_id):
            return self._resolve_approval_locked(owner_id=owner_id, capabilities=capabilities,
                task_id=task_id, approval_id=approval_id, decision=decision,
                expected_revision=expected_revision, reason=reason)

    def _bound_approval_record_context(self, record: dict[str, Any], *, task_id: str,
                                       approval_id: str):
        self._require_gateway_enabled()
        if not isinstance(record, dict) or record.get("taskId") != task_id:
            raise ExternalAgentConflictError(
                "external task identity changed", code="APPROVAL_CONFLICT"
            )
        if str(record.get("status") or "") not in {"running", "awaiting_approval"}:
            raise ExternalAgentConflictError(
                "task is not accepting approval decisions", code="APPROVAL_CONFLICT"
            )
        now = datetime.now(timezone.utc)
        expiry = [
            _parse_iso(str(record.get(key) or ""))
            for key in ("leaseExpiresAt", "deadlineAt")
        ]
        if record.get("stopRequestedAt") or any(
            value is None or value <= now for value in expiry
        ):
            raise ExternalAgentConflictError(
                "task lease or deadline expired", code="APPROVAL_CONFLICT"
            )
        session_id, agent_id, turn_id = (
            str(record.get(key) or "").strip()
            for key in ("sessionId", "agentId", "turnId")
        )
        normalized_approval = str(approval_id or "").strip()
        if not all((session_id, agent_id, turn_id, normalized_approval)):
            raise ExternalAgentConflictError(
                "approval identity is unavailable", code="APPROVAL_CONFLICT"
            )
        agent = self.dependencies.get_agent(agent_id, include_archived=False)
        self._require_eligible(agent)
        return record, agent, {
            "task_id": task_id,
            "session_id": session_id,
            "agent_id": agent_id,
            "turn_id": turn_id,
            "request_id": normalized_approval,
        }

    def _bound_approval_context(self, owner_id: str, task_id: str, approval_id: str):
        self._require_gateway_enabled()
        record = self._owned_task(owner_id, task_id)
        return self._bound_approval_record_context(
            record, task_id=task_id, approval_id=approval_id
        )

    def _verify_session_approval_record(self, record: dict[str, Any]) -> None:
        """Lane-specific ownership proof when no task capability is presented.

        The base external lane relies on gateway/agent eligibility checked by
        the bound context; the local Launcher lane overrides this to require
        the current Launcher authority fingerprint on the task record.
        """
        del record

    def _session_bound_task_record(
        self, *, task_id: str, session_id: str, agent_id: str, turn_id: str
    ) -> dict[str, Any]:
        self._require_gateway_enabled()
        try:
            record = self.store.get_task(task_id)
        except ExternalAgentTaskNotFoundError as exc:
            raise ExternalAgentConflictError(
                "external task record is unavailable", code="APPROVAL_CONFLICT"
            ) from exc
        except Exception as exc:
            raise ExternalAgentConflictError(
                "external task record is unavailable", code="APPROVAL_CONFLICT"
            ) from exc
        if (
            not isinstance(record, dict)
            or record.get("taskId") != task_id
            or record.get("sessionId") != session_id
            or record.get("agentId") != agent_id
            or record.get("turnId") != turn_id
        ):
            raise ExternalAgentConflictError(
                "external task identity changed", code="APPROVAL_CONFLICT"
            )
        self._verify_session_approval_record(record)
        return record

    @staticmethod
    def _approval_decision_entry(record: dict[str, Any], approval_id: str) -> dict[str, Any] | None:
        decisions = record.get("approvalDecisions")
        if decisions is None:
            return None
        if not isinstance(decisions, dict):
            raise ExternalAgentConflictError(
                "approval decision state is unavailable", code="APPROVAL_CONFLICT"
            )
        entry = decisions.get(approval_id)
        if entry is None:
            return None
        if not isinstance(entry, dict):
            raise ExternalAgentConflictError(
                "approval decision state is unavailable", code="APPROVAL_CONFLICT"
            )
        return entry

    def preview_task_approval(self, *, owner_id: str, task_id: str, approval_id: str) -> dict[str, Any]:
        with self._task_lock(task_id):
            _, agent, identity = self._bound_approval_context(owner_id, task_id, approval_id)
            if self.dependencies.preview_bound_approval is None:
                raise ExternalAgentConflictError("approval preview is unavailable", code="APPROVAL_CONFLICT")
            try:
                preview = self.dependencies.preview_bound_approval(**identity)
            except ValueError as exc:
                raise ExternalAgentConflictError("approval changed or is unavailable", code="APPROVAL_CONFLICT") from exc
            self._check_bound_approval_config(agent, preview)
            return preview

    def preview_session_task_approval(
        self,
        *,
        task_id: str,
        session_id: str,
        agent_id: str,
        turn_id: str,
        approval_id: str,
    ) -> dict[str, Any]:
        with self._task_lock(task_id):
            record = self._session_bound_task_record(
                task_id=task_id, session_id=session_id, agent_id=agent_id, turn_id=turn_id
            )
            _, agent, identity = self._bound_approval_record_context(
                record, task_id=task_id, approval_id=approval_id
            )
            if self.dependencies.preview_bound_approval is None:
                raise ExternalAgentConflictError("approval preview is unavailable", code="APPROVAL_CONFLICT")
            try:
                preview = self.dependencies.preview_bound_approval(**identity)
            except ValueError as exc:
                raise ExternalAgentConflictError("approval changed or is unavailable", code="APPROVAL_CONFLICT") from exc
            self._check_bound_approval_config(agent, preview)
            return preview

    @staticmethod
    def _check_bound_approval_config(agent, preview):
        if (not isinstance(agent, dict) or not isinstance(preview, dict)
                or not agent.get("configRevision") or not agent.get("configHash")
                or agent.get("configRevision") != preview.get("configRevision")
                or agent.get("configHash") != preview.get("configHash")):
            raise ExternalAgentConflictError("Agent configuration changed", code="APPROVAL_CONFLICT")

    def _resolve_bound_approval_locked(
        self,
        record: dict[str, Any],
        agent: dict[str, Any] | None,
        identity: dict[str, str],
        *,
        approval_id: str,
        decision: str,
        expected_revision: str,
    ) -> dict[str, Any]:
        task_id = str(record.get("taskId") or "")
        previous = self._approval_decision_entry(record, approval_id)
        if previous is not None:
            if previous.get("decision") != decision or previous.get("revision") != expected_revision:
                raise ExternalAgentConflictError("approval decision conflict", code="APPROVAL_CONFLICT")
            if previous:
                return {"status": "ok", "taskId": task_id, "approvalId": approval_id,
                        "decision": decision, "taskStatus": record.get("status", "")}
            raise ExternalAgentConflictError(
                "approval decision state is unavailable", code="APPROVAL_CONFLICT"
            )
        if self.dependencies.preview_bound_approval is None or self.dependencies.resolve_bound_approval is None:
            raise ExternalAgentConflictError("approval resolution is unavailable", code="APPROVAL_CONFLICT")
        try:
            preview = self.dependencies.preview_bound_approval(**identity)
        except ValueError as exc:
            raise ExternalAgentConflictError("approval changed or is unavailable", code="APPROVAL_CONFLICT") from exc
        self._check_bound_approval_config(agent, preview)
        try:
            self.dependencies.resolve_bound_approval(
                **identity, decision=decision, expected_revision=expected_revision,
                task_lease_expires_at=str(record.get("leaseExpiresAt") or ""),
                task_deadline_at=str(record.get("deadlineAt") or ""),
            )
        except ValueError as exc:
            raise ExternalAgentConflictError("approval changed or is unavailable", code="APPROVAL_CONFLICT") from exc
        decisions = dict(record.get("approvalDecisions") or {})
        decisions[approval_id] = {"decision": decision, "revision": expected_revision, "resolvedAt": _now_iso()}
        try:
            latest = self.store.get_task(task_id)
            status = "running" if latest["status"] == "awaiting_approval" else latest["status"]
            latest = self._transition(task_id, status=status, expected_revision=int(latest["revision"]),
                                      reason_code="approval_resolved", fields={"approvalDecisions": decisions})
            if decision == "cancel":
                latest = self._request_cancel(latest, terminal_status="cancelled", reason_code="approval_cancelled")
        except Exception as exc:
            raise ExternalAgentConflictError("approval outcome is unconfirmed", code="APPROVAL_UNCONFIRMED") from exc
        return {"status": "ok", "taskId": task_id, "approvalId": approval_id,
                "decision": decision, "taskStatus": latest["status"]}

    def resolve_task_approval_bound(self, *, owner_id: str, task_id: str, approval_id: str,
                                    decision: str, expected_revision: str) -> dict[str, Any]:
        if decision not in {"accept", "decline", "cancel"} or not expected_revision:
            raise ExternalAgentConflictError("explicit approval revision and decision required", code="APPROVAL_CONFLICT")
        with self._task_lock(task_id):
            record, agent, identity = self._bound_approval_context(owner_id, task_id, approval_id)
            return self._resolve_bound_approval_locked(
                record, agent, identity, approval_id=approval_id,
                decision=decision, expected_revision=expected_revision,
            )

    def resolve_session_task_approval_bound(
        self,
        *,
        task_id: str,
        session_id: str,
        agent_id: str,
        turn_id: str,
        approval_id: str,
        decision: str,
        expected_revision: str,
    ) -> dict[str, Any]:
        normalized_decision = str(decision or "").strip()
        if (normalized_decision not in {"accept", "decline", "cancel"}
                or not isinstance(expected_revision, str) or not expected_revision):
            raise ExternalAgentConflictError(
                "explicit approval revision and decision required", code="APPROVAL_CONFLICT"
            )
        with self._task_lock(task_id):
            record = self._session_bound_task_record(
                task_id=task_id, session_id=session_id, agent_id=agent_id, turn_id=turn_id
            )
            previous = self._approval_decision_entry(record, approval_id)
            if previous is not None:
                if (previous.get("decision") != normalized_decision
                        or previous.get("revision") != expected_revision):
                    raise ExternalAgentConflictError("approval decision conflict", code="APPROVAL_CONFLICT")
                if previous:
                    return {"status": "ok", "taskId": task_id, "approvalId": approval_id,
                            "decision": normalized_decision, "taskStatus": record.get("status", "")}
                raise ExternalAgentConflictError(
                    "approval decision state is unavailable", code="APPROVAL_CONFLICT"
                )
            _, agent, identity = self._bound_approval_record_context(
                record, task_id=task_id, approval_id=approval_id
            )
            return self._resolve_bound_approval_locked(
                record, agent, identity, approval_id=approval_id,
                decision=normalized_decision, expected_revision=expected_revision,
            )

    def _resolve_approval_locked(
        self,
        *,
        owner_id: str,
        capabilities: set[str],
        task_id: str,
        approval_id: str,
        decision: str,
        expected_revision: str,
        reason: str,
    ) -> dict[str, Any]:
        del reason  # Never persist potentially sensitive free-form approval text.
        normalized_decision = str(decision or "").strip()
        if normalized_decision not in _APPROVAL_DECISIONS:
            raise ValueError(
                f"unsupported approval decision: {normalized_decision or '<empty>'}"
            )
        self._require_gateway_enabled()
        if normalized_decision == "acceptAlways" and (
            not self.approval_persist_enabled or "approval.persist" not in capabilities
        ):
            raise ExternalAgentAccessError(
                "approval.persist capability is required",
                code="APPROVAL_FORBIDDEN",
            )
        record = self._owned_task(owner_id, task_id)
        if str(record.get("status") or "") in TASK_TERMINAL_STATUSES:
            raise ExternalAgentConflictError(
                "terminal task approvals cannot be changed",
                code="APPROVAL_CONFLICT",
            )
        agent = self.dependencies.get_agent(
            str(record.get("agentId") or ""), include_archived=False
        )
        self._require_eligible(agent)
        if normalized_decision == "acceptAlways":
            metadata = (
                agent.get("metadata")
                if isinstance(agent, dict) and isinstance(agent.get("metadata"), dict)
                else {}
            )
            persist_allowed = bool(
                (agent or {}).get("externalApprovalPersistAllowed")
                or metadata.get("externalApprovalPersistAllowed")
            )
            if not persist_allowed:
                raise ExternalAgentAccessError(
                    "Agent policy does not allow approval.persist",
                    code="APPROVAL_FORBIDDEN",
                )
        decisions = (
            record.get("approvalDecisions")
            if isinstance(record.get("approvalDecisions"), dict)
            else {}
        )
        previous = (
            decisions.get(approval_id)
            if isinstance(decisions.get(approval_id), dict)
            else None
        )
        if previous:
            if str(previous.get("decision") or "") != normalized_decision:
                raise ExternalAgentConflictError(
                    "approval decision conflict",
                    code="APPROVAL_CONFLICT",
                )
            return {
                "status": "ok",
                "taskId": record["taskId"],
                "approvalId": approval_id,
                "decision": normalized_decision,
                "taskStatus": record["status"],
            }
        session_id = str(record.get("sessionId") or "")
        pending = self.dependencies.list_approvals(session_id, status="")
        approval = next(
            (
                item
                for item in pending
                if str(item.get("requestId") or "") == str(approval_id or "").strip()
            ),
            None,
        )
        if (
            not isinstance(approval, dict)
            or str(approval.get("status") or "") != "pending"
        ):
            raise ExternalAgentAccessError(
                "approval was not found for this task",
                code="APPROVAL_FORBIDDEN",
            )
        if str(approval.get("turnId") or "") not in {
            "",
            str(record.get("turnId") or ""),
        }:
            raise ExternalAgentAccessError(
                "approval was not found for this task",
                code="APPROVAL_FORBIDDEN",
            )
        fingerprint = str(
            approval.get("decisionFingerprint") or approval.get("configRevision") or ""
        )
        if expected_revision and str(expected_revision).strip() != fingerprint:
            raise ExternalAgentConflictError(
                "approval revision conflict",
                code="APPROVAL_CONFLICT",
            )
        current_config_revision = (agent or {}).get("configRevision")
        approval_config_revision = approval.get("configRevision")
        if (
            current_config_revision not in (None, "", 0)
            and approval_config_revision not in (None, "", 0)
            and str(current_config_revision) != str(approval_config_revision)
        ):
            raise ExternalAgentConflictError(
                "Agent config revision changed",
                code="APPROVAL_CONFLICT",
            )
        result = self.dependencies.resolve_approval(
            session_id,
            str(approval_id or "").strip(),
            decision=normalized_decision,
        )
        decisions[str(approval_id)] = {
            "decision": normalized_decision,
            "revision": fingerprint,
            "resolvedAt": _now_iso(),
        }
        latest = self.store.get_task(record["taskId"])
        target_status = (
            "running"
            if str(latest.get("status") or "") == "awaiting_approval"
            else str(latest.get("status") or "")
        )
        latest = self._transition(
            latest["taskId"],
            status=target_status,
            expected_revision=int(latest["revision"]),
            reason_code="approval_resolved",
            fields={"approvalDecisions": decisions},
        )
        if normalized_decision == "cancel":
            latest = self._request_cancel(
                latest,
                terminal_status="cancelled",
                reason_code="approval_cancelled",
            )
        self._record_event(
            "external_agent.approval.resolved",
            latest,
            fields={"approvalId": str(approval_id), "decision": normalized_decision},
        )
        return {
            "status": "ok",
            "taskId": latest["taskId"],
            "approvalId": str(approval_id),
            "decision": str(result.get("decision") or normalized_decision),
            "taskStatus": latest["status"],
        }

    def cancel_task(
        self,
        *,
        owner_id: str,
        task_id: str,
        terminal_status: str = "cancelled",
        reason_code: str = "cancel_requested",
    ) -> dict[str, Any]:
        record = self._owned_task(owner_id, task_id)
        if str(record.get("status") or "") in TASK_TERMINAL_STATUSES:
            return self._public_task(record)
        record = self._request_cancel(
            record,
            terminal_status=terminal_status,
            reason_code=reason_code,
        )
        self._record_event("external_agent.task.cancel_requested", record)
        return self._public_task(record)

    def operator_cancel_task(self, *, task_id: str, expected_revision: int) -> dict[str, Any]:
        """Cancel across owners using the authenticated server operator only.

        The task owner capability remains private. This separate control entry
        uses the existing stop/confirmation pipeline and returns metadata only.
        Its revision check shares the process task lock with ordinary lifecycle
        calls; it does not claim a cross-process atomic command fence.
        """
        from core.web.services.team_workflow.research_runtime.operator_authorization import require_server_operator
        from core.web.services.team_workflow.research_runtime.operator_permissions import operator_has_privileged_role

        try:
            operator = require_server_operator()
            if not operator_has_privileged_role(operator.roles):
                raise PermissionError("command_forbidden")
        except PermissionError:
            raise ExternalAgentAccessError("Privileged server operator required.", code="COMMAND_FORBIDDEN") from None
        if type(expected_revision) is not int or expected_revision < 1:
            raise ExternalAgentConflictError("Invalid expected task revision.", code="INVALID_INPUT")
        with self._task_lock(task_id):
            try:
                record = self.store.get_task(task_id)
            except ExternalAgentTaskNotFoundError:
                raise ExternalAgentAccessError("External task not found.", code="TASK_NOT_FOUND") from None
            if record.get("revision") != expected_revision:
                raise ExternalAgentConflictError("Task revision changed.", code="TASK_REVISION_CONFLICT")
            accepted = record.get("status") not in TASK_TERMINAL_STATUSES
            if accepted:
                record = self._request_cancel_locked(record, terminal_status="cancelled", reason_code="operator_cancel_requested",
                                                     strict_confirmation=True)
            self._record_event("external_agent.task.operator_cancel_requested", record,
                fields={"operatorId": operator.operator_id, "controlSource": "launcher_assistant",
                        "operatorReasonCode": "operator_cancel_requested", "reasonCode": "operator_cancel_requested",
                        "accepted": accepted})
            return {"taskId": record["taskId"], "agentId": str(record.get("agentId") or ""),
                    "sessionId": str(record.get("sessionId") or ""), "status": record["status"],
                    "revision": record["revision"], "accepted": accepted,
                    "stopRequested": accepted and (not record.get("sessionId") or bool(record.get("stopSignalSentAt")))}

    def heartbeat(
        self,
        *,
        owner_id: str,
        task_id: str,
        lease_id: str,
        adapter_connection_id: str,
    ) -> dict[str, Any]:
        with self._task_lock(task_id):
            try:
                record = self.store.renew_lease(
                    task_id,
                    owner_id=owner_id,
                    lease_id=lease_id,
                    adapter_connection_id=adapter_connection_id,
                    lease_seconds=self.lease_seconds,
                )
            except ExternalAgentTaskNotFoundError as exc:
                raise ExternalAgentAccessError(
                    "external Agent task was not found",
                    code="TASK_NOT_FOUND",
                ) from exc
            return self._public_task(record, include_private=True)

    def cancel_connection_tasks(
        self, *, owner_id: str, adapter_connection_id: str
    ) -> list[dict[str, Any]]:
        cancelled: list[dict[str, Any]] = []
        for record in self.store.list_nonterminal():
            if not self.store.owner_matches(record, owner_id):
                continue
            if (
                str(record.get("adapterConnectionId") or "")
                != str(adapter_connection_id or "").strip()
            ):
                continue
            cancelled.append(
                self._public_task(
                    self._request_cancel(
                        record,
                        terminal_status="cancelled",
                        reason_code="adapter_shutdown",
                    )
                )
            )
        return cancelled

    def reconcile(self, *, now_iso: str | None = None) -> list[dict[str, Any]]:
        now = _parse_iso(now_iso or _now_iso()) or datetime.now(timezone.utc)
        updated: list[dict[str, Any]] = []
        for record in self.store.list_nonterminal():
            current = self.store.get_task(str(record.get("taskId") or ""))
            try:
                self._require_eligible(
                    self.dependencies.get_agent(
                        str(current.get("agentId") or ""), include_archived=False
                    )
                )
            except ExternalAgentAccessError:
                current = self._request_cancel(
                    current,
                    terminal_status="cancelled",
                    reason_code="agent_eligibility_revoked",
                )
                updated.append(current)
                continue
            lease_expiry = _parse_iso(str(current.get("leaseExpiresAt") or ""))
            deadline = _parse_iso(str(current.get("deadlineAt") or ""))
            if deadline is not None and deadline <= now:
                current = self._request_cancel(
                    current,
                    terminal_status="timed_out",
                    reason_code="task_deadline_exceeded",
                )
                updated.append(current)
                continue
            if lease_expiry is not None and lease_expiry <= now:
                current = self._request_cancel(
                    current,
                    terminal_status="timed_out",
                    reason_code="lease_expired",
                )
                updated.append(current)
                continue
            with self._refresh_lock:
                refreshed, _ = self._refresh(current)
            if refreshed != current:
                updated.append(refreshed)
        return updated

    def _request_cancel(
        self,
        record: dict[str, Any],
        *,
        terminal_status: str,
        reason_code: str,
    ) -> dict[str, Any]:
        with self._task_lock(record["taskId"]):
            return self._request_cancel_locked(self.store.get_task(record["taskId"]),
                terminal_status=terminal_status, reason_code=reason_code)

    def _request_cancel_locked(self, record, *, terminal_status, reason_code, strict_confirmation=False):
        status = str(record.get("status") or "")
        if status in TASK_TERMINAL_STATUSES:
            return record
        if strict_confirmation and record.get("operatorStopConfirmation") is not True:
            record = self._transition(record["taskId"], status=status,
                expected_revision=int(record["revision"]), reason_code=reason_code,
                fields={"operatorStopConfirmation": True})
        # The resident refresh/ordinary-owner retry must retain the stricter
        # evidence contract after an operator has requested cancellation.
        strict_confirmation = strict_confirmation or record.get("operatorStopConfirmation") is True
        session_id = str(record.get("sessionId") or "")
        turn_id = str(record.get("turnId") or "")
        if not session_id:
            return self._transition(
                record["taskId"],
                status=terminal_status,
                expected_revision=int(record["revision"]),
                reason_code=reason_code,
            )
        if not str(record.get("stopRequestedAt") or ""):
            if status not in {"cancelling", "stop_unconfirmed"}:
                recovery_error = {
                    "restart_authorization_required": {
                        "code": "REAUTHORIZATION_REQUIRED",
                        "message": "Task cannot resume after restart; a new authorization is required.",
                    },
                    "submission_unconfirmed": {
                        "code": "SUBMISSION_UNCONFIRMED",
                        "message": "Task submission could not be confirmed; stopping the session.",
                    },
                }.get(reason_code)
                record = self._transition(
                    record["taskId"],
                    status="cancelling",
                    expected_revision=int(record["revision"]),
                    reason_code=reason_code,
                    fields={
                        "cancellationTerminalStatus": terminal_status,
                        "stopRequestedAt": _now_iso(),
                        **({"error": recovery_error} if recovery_error else {}),
                    },
                )
        if not str(record.get("stopSignalSentAt") or ""):
            try:
                self.dependencies.stop_turn(session_id, expected_turn_id=turn_id)
            except Exception:
                latest = self.store.get_task(record["taskId"])
                if str(latest.get("status") or "") == "cancelling":
                    return self._transition(
                        latest["taskId"], status="stop_unconfirmed", expected_revision=int(latest["revision"]),
                        reason_code="stop_signal_unconfirmed",
                    )
                return latest
            latest = self.store.get_task(record["taskId"])
            record = self._transition(
                latest["taskId"], status=str(latest["status"]), expected_revision=int(latest["revision"]),
                reason_code=str(latest.get("reasonCode") or reason_code), fields={"stopSignalSentAt": _now_iso()},
            )
        detail = self.dependencies.get_session_detail(
            session_id,
            message_limit=20,
            include_secondary=False,
        )
        latest = self.store.get_task(record["taskId"])
        confirmed = not self._session_running(detail)
        if strict_confirmation:
            phase = self._session_phase(detail)
            if not phase and isinstance(detail, dict):
                phase = str(detail.get("currentPhase") or "").strip().lower()
            flags = [detail[key] for key in ("running", "isRunning")
                     if type(detail.get(key)) is bool] if isinstance(detail, dict) else []
            confirmed = (phase not in _RUNNING_PHASES and True not in flags and
                         (phase in _TERMINAL_PHASES or phase in _RESUMABLE_PHASES or False in flags))
        if confirmed:
            return self._transition(
                latest["taskId"],
                status=str(latest.get("cancellationTerminalStatus") or terminal_status),
                expected_revision=int(latest["revision"]),
                reason_code=f"{reason_code}_confirmed",
            )
        if str(latest.get("status") or "") == "cancelling":
            return self._transition(
                latest["taskId"],
                status="stop_unconfirmed",
                expected_revision=int(latest["revision"]),
                reason_code="stop_not_yet_confirmed",
            )
        return latest

    def _refresh(
        self, record: dict[str, Any]
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        latest, approvals, _ = self._refresh_with_detail(record)
        return latest, approvals

    def _refresh_with_detail(
        self, record: dict[str, Any]
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None]:
        with self._task_lock(record["taskId"]):
            return self._refresh_locked(self.store.get_task(record["taskId"]))

    def _refresh_locked(
        self, record: dict[str, Any]
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None]:
        status = str(record.get("status") or "")
        if status in TASK_TERMINAL_STATUSES:
            self._evict_progress_cache(str(record.get("taskId") or ""))
            return record, [], None
        if status in {"cancelling", "stop_unconfirmed"}:
            refreshed = self._request_cancel(
                record,
                terminal_status=str(
                    record.get("cancellationTerminalStatus") or "cancelled"
                ),
                reason_code=str(record.get("reasonCode") or "cancel_requested"),
            )
            return refreshed, [], None
        session_id = str(record.get("sessionId") or "")
        if session_id and str(record.get("reasonCode") or "") in {"submission_pending", "continuation_submission_pending"}:
            return self._request_cancel(record, terminal_status="cancelled", reason_code="submission_unconfirmed"), [], None
        if session_id and self.dependencies.registered_approval_task is not None:
            try:
                bound_task = self.dependencies.registered_approval_task(
                    session_id=session_id, agent_id=str(record.get("agentId") or ""),
                )
            except Exception:
                bound_task = ""
            if bound_task != record.get("taskId"):
                # The project backend may have restarted after the Turn
                # settled, before the gateway saved the task receipt. Restore
                # the exact persisted outcome without restoring execution authority.
                detail = self.dependencies.get_session_detail(
                    session_id, message_limit=40, include_secondary=False,
                )
                terminal = self._observed_terminal_phase(record, detail, require_anchor=True)
                if terminal:
                    return self._settle_observed_turn(record, detail, terminal), [], detail
                return self._request_cancel(record, terminal_status="cancelled", reason_code="restart_authorization_required"), [], detail
        try:
            self._require_eligible(
                self.dependencies.get_agent(
                    str(record.get("agentId") or ""), include_archived=False
                )
            )
        except ExternalAgentAccessError:
            revoked = self._request_cancel(
                record,
                terminal_status="cancelled",
                reason_code="agent_eligibility_revoked",
            )
            return revoked, [], None
        if not session_id:
            return record, [], None
        approvals = [
            item
            for item in self.dependencies.list_approvals(session_id, status="pending")
            if str(item.get("status") or "pending") == "pending"
            and str(item.get("turnId") or "") in {"", str(record.get("turnId") or "")}
        ]
        latest = self.store.get_task(record["taskId"])
        if approvals:
            if str(latest.get("status") or "") != "awaiting_approval":
                latest = self._transition(
                    latest["taskId"],
                    status="awaiting_approval",
                    expected_revision=int(latest["revision"]),
                    reason_code="approval_required",
                )
            return latest, approvals, None
        if str(latest.get("status") or "") == "running":
            live_snapshot = self._read_live_output_snapshot(latest)
            if self._can_reuse_live_progress_without_detail(latest, live_snapshot):
                return latest, [], None
        detail = self.dependencies.get_session_detail(
            session_id,
            message_limit=40,
            include_secondary=False,
        )
        if self._session_running(detail):
            if str(latest.get("status") or "") == "awaiting_approval":
                latest = self._transition(
                    latest["taskId"],
                    status="running",
                    expected_revision=int(latest["revision"]),
                    reason_code="approval_wait_cleared",
                )
            return latest, [], detail
        phase = self._session_phase(detail)
        if phase in _RESUMABLE_PHASES:
            return self._continue_resumable_task(latest, detail), [], detail
        terminal = self._observed_terminal_phase(latest, detail)
        if terminal:
            latest = self._settle_observed_turn(latest, detail, terminal)
        return latest, [], detail

    @staticmethod
    def _turn_failure(record, detail):
        # Keep provider bodies, credentials and stale turn errors out of external receipts.
        error = detail.get("lastTurnError")
        if record.get("turnId") and detail.get("lastTurnTerminalTurnId") == record["turnId"] and isinstance(error, dict):
            if error.get("turnId") and error["turnId"] != record["turnId"]:
                return {"code": "TURN_FAILED", "message": "Agent turn failed."}
            reason = TASK_FAILURE_REASONS.get(str(error.get("reasonCode") or ""))
            if reason:
                return {"code": reason[0], "message": reason[1]}
        return {"code": "TURN_FAILED", "message": "Agent turn failed."}

    def _settle_observed_turn(self, record, detail, status):
        summary = self._result_summary(detail)
        return self._transition(
            record["taskId"],
            status=status,
            expected_revision=int(record["revision"]),
            reason_code=f"turn_{status}",
            fields={
                "resultSummary": summary,
                "error": self._turn_failure(record, detail) if status == "failed" else None,
            },
        )

    @classmethod
    def _observed_terminal_phase(cls, record, detail, *, require_anchor=False) -> str:
        if not isinstance(detail, dict) or cls._session_running(detail):
            return ""
        phase = cls._session_phase(detail)
        if phase not in _TERMINAL_PHASES:
            return ""
        # Native detail always carries the terminal anchor. A ready/idle
        # Session with no exact settlement can be recovered from a stale
        # running marker, or be displaying a previous continuation.
        if require_anchor or "lastTurnTerminalTurnId" in detail:
            if not record.get("turnId") or detail.get("lastTurnTerminalTurnId") != record["turnId"]:
                return ""
            phase = str(detail.get("terminalReason") or detail.get("lastTurnStatus") or phase).strip().lower()
        elif phase in {"ready", "idle"}:
            # Older projections have no Turn anchor. Preserve their result
            # only when there is an actual assistant result.
            return "succeeded" if cls._result_summary(detail) else ""
        if phase in {"stopped", "stopped_by_user", "cancelled", "aborted"}:
            return "cancelled"
        if phase in {"failed", "error", "interrupted", "failed_provider", "failed_runtime", "superseded"}:
            return "failed"
        return "succeeded" if phase in {"success", "completed", "succeeded"} else ""

    def _continue_resumable_task(
        self,
        record: dict[str, Any],
        detail: dict[str, Any] | None,
    ) -> dict[str, Any]:
        try:
            continuation_count = max(0, int(record.get("continuationCount") or 0))
        except (TypeError, ValueError):
            continuation_count = 0
        result_summary = self._result_summary(detail or {})
        if continuation_count >= _MAX_MANAGED_CONTINUATIONS:
            failed = self._transition(
                record["taskId"],
                status="failed",
                expected_revision=int(record["revision"]),
                reason_code="turn_continuation_limit",
                fields={
                    "resultSummary": result_summary,
                    "error": {
                        "code": "TURN_CONTINUATION_LIMIT",
                        "message": "Agent task reached the managed continuation limit.",
                    },
                },
            )
            self._record_event(
                "external_agent.task.continuation_limit_reached",
                failed,
                fields={"continuationCount": continuation_count},
            )
            return failed

        continuation_index = continuation_count + 1
        session_id = str(record.get("sessionId") or "").strip()
        record = self._transition(
            record["taskId"], status="running", expected_revision=int(record["revision"]),
            reason_code="continuation_submission_pending", fields={"turnId": ""},
        )
        try:
            submitted = self.dependencies.submit_message(
                session_id,
                _MANAGED_CONTINUATION_PROMPT,
                message_source="external_agent_task",
                message_metadata={
                    "source": "external_agent_task",
                    "taskId": record["taskId"],
                    "effectivePermissionProfile": str(
                        record.get("effectivePermissionProfile") or "read_only"
                    ),
                    "allowInternalAutoContinue": True,
                    "runtimeRevision": str(record.get("runtimeRevision") or ""),
                    "continuationIndex": continuation_index,
                },
                lightweight_response=True,
                include_started_turn_id=True,
            )
            turn_id = str(
                submitted.get("turnId")
                or submitted.get("startedTurnId")
                or submitted.get("activeTurnId")
                or ""
            ).strip()
            if not turn_id:
                raise RuntimeError("managed continuation returned no turnId")
            latest = self.store.get_task(record["taskId"])
            continued = self._transition(
                latest["taskId"],
                status="running",
                expected_revision=int(latest["revision"]),
                reason_code="turn_continued",
                fields={"turnId": turn_id, "continuationCount": continuation_index},
            )
        except Exception:  # noqa: BLE001 - project a stable boundary, never raw internals
            # The submit may already have scheduled work. Stop the current
            # turn and retain its binding until the stop is confirmed.
            return self._request_cancel(
                self.store.get_task(record["taskId"]), terminal_status="cancelled",
                reason_code="submission_unconfirmed",
            )
        self._record_event(
            "external_agent.task.continued",
            continued,
            fields={"continuationCount": continuation_index},
        )
        return continued

    def _owned_task(self, owner_id: str, task_id: str) -> dict[str, Any]:
        try:
            record = self.store.get_task(task_id)
        except ExternalAgentTaskNotFoundError as exc:
            raise ExternalAgentAccessError(
                "external Agent task was not found",
                code="TASK_NOT_FOUND",
            ) from exc
        if not self.store.owner_matches(record, owner_id):
            raise ExternalAgentAccessError(
                "external Agent task was not found",
                code="TASK_NOT_FOUND",
            )
        return record

    def _eligibility(self, agent: dict[str, Any] | None, *, gateway=None):
        return external_mcp_eligibility(
            agent,
            active_team_lookup=self.dependencies.active_team_lookup,
            operator_enabled=(self._operator_agent_enabled if gateway is None else lambda aid:
                gateway.enabled and aid not in gateway.denied_agent_ids
                and (not gateway.allowed_agent_ids or aid in gateway.allowed_agent_ids)),
            operator_explicitly_enabled=(self._operator_agent_explicitly_enabled if gateway is None else lambda aid:
                gateway.enabled and aid in gateway.allowed_agent_ids and aid not in gateway.denied_agent_ids),
        )
    def _require_eligible(self, agent: dict[str, Any] | None, *, gateway=None) -> None:
        if not self._eligibility(agent, gateway=gateway).eligible:
            raise ExternalAgentAccessError(
                "Agent is not available for external calls",
                code="AGENT_NOT_FOUND",
            )

    def _require_gateway_enabled(self) -> None:
        if not self.enabled:
            raise ExternalAgentAccessError(
                "Managed external-Agent gateway is disabled",
                code="GATEWAY_NOT_READY",
            )

    def _operator_agent_enabled(self, agent_id: str) -> bool:
        normalized = str(agent_id or "").strip()
        if not self.enabled or not normalized or normalized in self.denied_agent_ids:
            return False
        return not self.allowed_agent_ids or normalized in self.allowed_agent_ids

    def _operator_agent_explicitly_enabled(self, agent_id: str) -> bool:
        normalized = str(agent_id or "").strip()
        return bool(
            self.enabled
            and normalized
            and normalized in self.allowed_agent_ids
            and normalized not in self.denied_agent_ids
        )

    def operator_capabilities(self) -> set[str]:
        return {"approval.persist"} if self.approval_persist_enabled else set()

    def record_adapter_event(
        self, event_code: str, *, adapter_connection_id: str
    ) -> None:
        connection_digest = _digest(str(adapter_connection_id or "").strip())
        self._record_gateway_event(
            event_code,
            fields={"adapterConnectionDigest": connection_digest},
        )

    def _effective_profile(self, requested: str, agent: dict[str, Any]) -> str:
        requested_profile = self._profile(requested or "read_only")
        agent_ceiling = self._profile(
            agent.get("externalMaximumPermissionProfile")
            or DEFAULT_EXTERNAL_AGENT_PERMISSION_CEILING
        )
        index = min(
            _PROFILES.index(requested_profile),
            _PROFILES.index(agent_ceiling),
            _PROFILES.index(self.operator_permission_ceiling),
            _PROFILES.index(self.runtime_permission_ceiling),
        )
        return _PROFILES[index]

    @staticmethod
    def _profile(value: Any) -> str:
        normalized = str(value or "").strip().lower()
        if normalized not in _PROFILES:
            raise ValueError(
                f"unsupported external permission profile: {normalized or '<empty>'}"
            )
        return normalized

    @staticmethod
    def _session_phase(detail: dict[str, Any] | None) -> str:
        if not isinstance(detail, dict):
            return ""
        runtime = (
            detail.get("runtime") if isinstance(detail.get("runtime"), dict) else {}
        )
        return (
            str(
                detail.get("phase")
                or detail.get("status")
                or detail.get("lastTurnStatus")
                or runtime.get("phase")
                or runtime.get("status")
                or ""
            )
            .strip()
            .lower()
        )

    @classmethod
    def _session_running(cls, detail: dict[str, Any] | None) -> bool:
        if not isinstance(detail, dict):
            return True  # Fail closed: absence is not stop confirmation.
        if isinstance(detail.get("running"), bool):
            return bool(detail["running"])
        if isinstance(detail.get("isRunning"), bool):
            return bool(detail["isRunning"])
        return cls._session_phase(detail) in _RUNNING_PHASES

    @staticmethod
    def _result_summary(detail: dict[str, Any]) -> str:
        messages: Iterable[Any] = (
            detail.get("messages") if isinstance(detail.get("messages"), list) else []
        )
        for message in reversed(list(messages)):
            if not isinstance(message, dict):
                continue
            if str(message.get("role") or "").strip().lower() != "assistant":
                continue
            direct_text = _clip(
                message.get("content") or message.get("text") or "",
                _MAX_RESULT_CHARS,
            )
            if direct_text:
                return direct_text
            turn_items = (
                message.get("turnItems")
                if isinstance(message.get("turnItems"), list)
                else message.get("turn_items")
                if isinstance(message.get("turn_items"), list)
                else []
            )
            for item in reversed(turn_items):
                if not isinstance(item, dict):
                    continue
                item_type = str(item.get("type") or item.get("kind") or "").strip()
                phase = str(item.get("phase") or "").strip().lower()
                if phase != "final_answer" and not (
                    item_type in {"agent_message", "assistant_message"}
                    and item.get("terminal") is True
                ):
                    continue
                final_text = _clip(
                    item.get("text") or item.get("content") or "",
                    _MAX_RESULT_CHARS,
                )
                if final_text:
                    return final_text
        return _clip(
            detail.get("summary") or detail.get("resultSummary") or "",
            _MAX_RESULT_CHARS,
        )

    @staticmethod
    def _sanitize_approval(approval: dict[str, Any]) -> dict[str, Any]:
        return {
            "approvalId": str(approval.get("requestId") or ""),
            "toolName": str(approval.get("toolName") or ""),
            "risk": str(approval.get("risk") or ""),
            "targetSummary": (
                dict(approval.get("argumentSummary"))
                if isinstance(approval.get("argumentSummary"), dict)
                else {}
            ),
            "configRevision": approval.get("configRevision"),
            "revision": str(
                approval.get("decisionFingerprint")
                or approval.get("configRevision")
                or ""
            ),
            "availableDecisions": [
                "accept",
                "acceptForSession",
                "acceptAlways",
                "decline",
                "cancel",
            ],
        }

    def _evict_progress_cache(self, task_id: str) -> None:
        normalized = str(task_id or "").strip()
        if not normalized:
            return
        with self._progress_cache_lock:
            self._progress_cache.pop(normalized, None)

    def _read_live_output_snapshot(self, record: dict[str, Any]) -> Any | None:
        reader = self.dependencies.snapshot_live_output
        if not callable(reader):
            return None
        session_id = str(record.get("sessionId") or "").strip()
        if not session_id:
            return None
        try:
            snapshot = reader(session_id)
        except Exception:  # noqa: BLE001 - progress observation must never break task refresh
            return None
        if snapshot is None:
            return None
        record_turn_id = str(record.get("turnId") or "").strip()
        snap_turn_id = str(_attr_or_key(snapshot, "turn_id", "turnId") or "").strip()
        if record_turn_id and snap_turn_id and snap_turn_id != record_turn_id:
            return None
        return snapshot

    def _can_reuse_live_progress_without_detail(
        self,
        record: dict[str, Any],
        live_snapshot: Any | None,
    ) -> bool:
        if live_snapshot is None:
            return False
        live_updated_at = _latest_iso_timestamp(
            _attr_or_key(live_snapshot, "updated_at", "updatedAt")
        )
        if not live_updated_at:
            return False
        task_id = str(record.get("taskId") or "").strip()
        if not task_id:
            return False
        now = _monotonic()
        with self._progress_cache_lock:
            cached = self._progress_cache.get(task_id)
        if cached is None:
            return False
        return (
            cached.live_backed
            and not cached.awaiting_approval
            and cached.revision == int(record.get("revision") or 0)
            and cached.turn_id == str(record.get("turnId") or "").strip()
            and cached.observed_updated_at == live_updated_at
            and (now - cached.cached_at_monotonic) < self._progress_cache_ttl_seconds
        )

    @staticmethod
    def _detail_updated_at(detail: dict[str, Any] | None) -> str | None:
        if not isinstance(detail, dict):
            return None
        active_task = (
            detail.get("activeTask")
            if isinstance(detail.get("activeTask"), dict)
            else {}
        )
        last_msg_ts: Any = None
        messages = detail.get("messages")
        if isinstance(messages, list):
            for msg in reversed(messages):
                if isinstance(msg, dict) and msg.get("timestamp"):
                    last_msg_ts = msg.get("timestamp")
                    break
        return _latest_iso_timestamp(
            detail.get("updatedAt"),
            detail.get("lastActive"),
            active_task.get("updatedAt"),
            last_msg_ts,
        )

    def _resolve_progress(
        self,
        record: dict[str, Any],
        *,
        pending_approvals: list[dict[str, Any]] | None = None,
        session_detail: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        status = str(record.get("status") or "")
        task_id = str(record.get("taskId") or "").strip()
        if status not in TASK_ACTIVE_STATUSES:
            self._evict_progress_cache(task_id)
            return None

        approvals = list(pending_approvals or [])
        awaiting_approval = bool(approvals)
        turn_id = str(record.get("turnId") or "").strip()
        revision = int(record.get("revision") or 0)
        live_snapshot = self._read_live_output_snapshot(record)
        live_updated_at = (
            _latest_iso_timestamp(
                _attr_or_key(live_snapshot, "updated_at", "updatedAt")
            )
            if live_snapshot is not None
            else None
        )
        detail_updated_at = self._detail_updated_at(session_detail)
        approval_updated_at = _latest_iso_timestamp(
            *(
                candidate
                for item in approvals
                if isinstance(item, dict)
                for candidate in (item.get("updatedAt"), item.get("createdAt"))
            )
        )
        source_updated_at = (
            live_updated_at
            or approval_updated_at
            or detail_updated_at
            or ""
        )
        now = _monotonic()
        with self._progress_cache_lock:
            cached = self._progress_cache.get(task_id)

        if (
            cached is not None
            and cached.turn_id == turn_id
            and cached.awaiting_approval == awaiting_approval
            and (now - cached.cached_at_monotonic) < self._progress_cache_ttl_seconds
        ):
            if source_updated_at and cached.observed_updated_at == source_updated_at:
                return dict(cached.progress)
            if live_snapshot is None and session_detail is None and not awaiting_approval:
                return dict(cached.progress)

        prior_completed = (
            int(cached.progress.get("completedToolCalls") or 0)
            if cached is not None and cached.turn_id == turn_id
            else 0
        )
        progress = self._build_progress(
            record,
            live_snapshot=live_snapshot,
            session_detail=session_detail,
            pending_approvals=approvals,
            prior_completed_tool_calls=prior_completed,
        )
        observed_marker = source_updated_at or str(progress.get("lastActivityAt") or "")
        entry = _CachedTaskProgress(
            progress=dict(progress),
            observed_updated_at=observed_marker,
            awaiting_approval=awaiting_approval,
            turn_id=turn_id,
            revision=revision,
            live_backed=live_snapshot is not None and bool(live_updated_at),
            cached_at_monotonic=now,
        )
        if task_id:
            with self._progress_cache_lock:
                self._progress_cache[task_id] = entry
        return progress

    def _build_progress(
        self,
        record: dict[str, Any],
        *,
        live_snapshot: Any | None,
        session_detail: dict[str, Any] | None,
        pending_approvals: list[dict[str, Any]],
        prior_completed_tool_calls: int = 0,
    ) -> dict[str, Any]:
        awaiting_approval = bool(pending_approvals)
        phase = "unknown"
        active_tool_name: str | None = None
        completed_tool_calls = 0
        activity_timestamps: list[Any] = []
        for approval in pending_approvals:
            if isinstance(approval, dict):
                activity_timestamps.append(approval.get("updatedAt"))
                activity_timestamps.append(approval.get("createdAt"))

        if live_snapshot is not None:
            tool_calls = _attr_or_key(live_snapshot, "tool_calls", "toolCalls")
            has_running_tool, active_tool_name, completed_tool_calls = (
                _extract_tool_call_stats(tool_calls)
            )
            activity_timestamps.append(
                _attr_or_key(live_snapshot, "updated_at", "updatedAt")
            )
            stage = str(_attr_or_key(live_snapshot, "stage") or "").strip().lower()
            has_content = bool(
                str(_attr_or_key(live_snapshot, "content") or "").strip()
            )
            has_thought = bool(
                str(_attr_or_key(live_snapshot, "thought") or "").strip()
            )
            if has_running_tool:
                phase = "tool_calling"
            elif stage in _LIVE_TOOL_STAGES:
                phase = "tool_calling"
            elif stage in _LIVE_ANSWERING_STAGES:
                phase = "answering"
            elif stage in _LIVE_THINKING_STAGES:
                phase = "thinking"
            elif has_content:
                phase = "answering"
            elif has_thought:
                phase = "thinking"
        elif isinstance(session_detail, dict):
            activity_timestamps.append(self._detail_updated_at(session_detail))
            turn_id = str(record.get("turnId") or "").strip()
            raw_messages = session_detail.get("messages")
            assistant_messages = [
                msg
                for msg in (raw_messages if isinstance(raw_messages, list) else [])
                if isinstance(msg, dict)
                and str(msg.get("role") or "").strip().lower() == "assistant"
            ]
            if turn_id:
                matched = [
                    msg
                    for msg in assistant_messages
                    if str(msg.get("turnId") or msg.get("turn_id") or "").strip()
                    == turn_id
                ]
                if matched:
                    assistant_messages = matched
            all_tool_calls: list[dict[str, Any]] = []
            for msg in assistant_messages:
                msg_tools = msg.get("toolCalls")
                if not isinstance(msg_tools, list):
                    msg_tools = msg.get("tool_calls")
                if isinstance(msg_tools, list):
                    all_tool_calls.extend(
                        item for item in msg_tools if isinstance(item, dict)
                    )
            has_running_tool, active_tool_name, completed_tool_calls = (
                _extract_tool_call_stats(all_tool_calls)
            )
            last_msg = assistant_messages[-1] if assistant_messages else None
            msg_stage = (
                str(last_msg.get("streamStage") or "").strip().lower()
                if isinstance(last_msg, dict)
                else ""
            )
            has_content = bool(
                isinstance(last_msg, dict)
                and str(last_msg.get("content") or last_msg.get("text") or "").strip()
            )
            has_thought = bool(
                isinstance(last_msg, dict)
                and str(last_msg.get("thought") or "").strip()
            )
            detail_phase = str(
                session_detail.get("currentPhase")
                or self._session_phase(session_detail)
                or ""
            ).strip().lower()
            if has_running_tool or detail_phase in _LIVE_TOOL_STAGES or msg_stage in _LIVE_TOOL_STAGES:
                phase = "tool_calling"
            elif detail_phase in _LIVE_ANSWERING_STAGES or msg_stage in _LIVE_ANSWERING_STAGES:
                phase = "answering"
            elif detail_phase in _DETAIL_EXPLICIT_THINKING_PHASES or msg_stage in _LIVE_THINKING_STAGES:
                phase = "thinking"
            elif has_content:
                phase = "answering"
            elif has_thought:
                phase = "thinking"
        elif awaiting_approval:
            completed_tool_calls = max(0, int(prior_completed_tool_calls))

        if awaiting_approval:
            phase = "awaiting_approval"
            if active_tool_name is None:
                for approval in pending_approvals:
                    if not isinstance(approval, dict):
                        continue
                    candidate = _sanitize_tool_name(approval.get("toolName"))
                    if candidate is not None:
                        active_tool_name = candidate
                        break
        elif phase != "tool_calling":
            active_tool_name = None

        last_activity_at = _latest_iso_timestamp(
            *activity_timestamps
        ) or _latest_iso_timestamp(
            record.get("updatedAt"),
            record.get("createdAt"),
        )
        return _bound_progress_payload(
            phase=phase,
            active_tool_name=active_tool_name,
            completed_tool_calls=completed_tool_calls,
            last_activity_at=last_activity_at,
            awaiting_approval=awaiting_approval,
        )

    def _public_task(
        self,
        record: dict[str, Any],
        *,
        pending_approvals: list[dict[str, Any]] | None = None,
        include_private: bool = False,
        progress: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        status = str(record.get("status") or "")
        payload: dict[str, Any] = {
            "taskId": str(record.get("taskId") or ""),
            "status": status,
            "effectivePermissionProfile": str(
                record.get("effectivePermissionProfile") or "read_only"
            ),
            "createdAt": record.get("createdAt"),
            "updatedAt": record.get("updatedAt"),
            "completedAt": record.get("completedAt"),
            "resultSummary": _clip(
                record.get("resultSummary") or "", _MAX_RESULT_CHARS
            ),
            "error": record.get("error")
            if isinstance(record.get("error"), dict)
            else None,
            "pendingApprovals": [
                self._sanitize_approval(item) for item in (pending_approvals or [])
            ],
            "pollAfterMs": 0 if status in TASK_TERMINAL_STATUSES else _POLL_AFTER_MS,
            "shouldPoll": status not in TASK_TERMINAL_STATUSES,
            "guideUri": GUIDE_URI,
            "guideVersion": GUIDE_VERSION,
        }
        if status in TASK_ACTIVE_STATUSES:
            resolved_progress = (
                progress
                if isinstance(progress, dict)
                else self._resolve_progress(
                    record,
                    pending_approvals=pending_approvals,
                    session_detail=None,
                )
            )
            if isinstance(resolved_progress, dict):
                payload["progress"] = resolved_progress
        if include_private:
            payload["_leaseId"] = str(record.get("leaseId") or "")
        return payload

    def _record_event(
        self,
        event_code: str,
        record: dict[str, Any],
        *,
        fields: dict[str, Any] | None = None,
    ) -> None:
        recorder = self.dependencies.record_event
        if not callable(recorder):
            return
        safe_fields = {
            "taskId": str(record.get("taskId") or ""),
            "agentId": str(record.get("agentId") or ""),
            "status": str(record.get("status") or ""),
            "reasonCode": str(record.get("reasonCode") or ""),
            "effectivePermissionProfile": str(
                record.get("effectivePermissionProfile") or ""
            ),
        }
        safe_fields.update(dict(fields or {}))
        try:
            recorder(
                "external_agent",
                "managed_task",
                event_code,
                message="Managed external-Agent task lifecycle event.",
                outcome=str(record.get("status") or "recorded"),
                fields=safe_fields,
                lifecycle=True,
            )
        except Exception:  # noqa: BLE001,S110 - diagnostics must never break task state
            pass

    def _record_gateway_event(
        self,
        event_code: str,
        *,
        fields: dict[str, Any] | None = None,
        outcome: str = "recorded",
    ) -> None:
        recorder = self.dependencies.record_event
        if not callable(recorder):
            return
        try:
            recorder(
                "external_agent",
                "managed_gateway",
                event_code,
                message="Managed external-Agent gateway lifecycle event.",
                outcome=str(outcome or "recorded"),
                fields=dict(fields or {}),
                lifecycle=True,
            )
        except Exception:  # noqa: BLE001,S110 - diagnostics must never break gateway lifecycle
            pass

    def _transition(
        self,
        task_id: str,
        *,
        status: str,
        expected_revision: int | None = None,
        reason_code: str = "",
        fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        previous = self.store.get_task(task_id)
        updated = self.store.transition(
            task_id,
            status=status,
            expected_revision=expected_revision,
            reason_code=reason_code,
            fields=fields,
        )
        if str(updated.get("status") or "") in TASK_TERMINAL_STATUSES:
            self._evict_progress_cache(str(updated.get("taskId") or ""))
            if updated.get("sessionId") and self.dependencies.unregister_approval_session is not None:
                self.dependencies.unregister_approval_session(
                    task_id=updated["taskId"], session_id=updated["sessionId"], agent_id=updated["agentId"],
                )
        self._record_event(
            "external_agent.task.state_transition",
            updated,
            fields={
                "fromStatus": str(previous.get("status") or ""),
                "toStatus": str(updated.get("status") or ""),
                "transitionReasonCode": str(reason_code or ""),
            },
        )
        return updated


@contextmanager
def _native_start_admission(project_root: Path):
    from config.settings import get_config
    from core.web.services import agent_directory_service as directory
    project_root = Path(project_root).resolve()
    if (Path(directory.PROJECT_ROOT).resolve() != project_root
            or Path(directory._active_project_root()).resolve() != project_root):
        raise ExternalAgentAccessError("Native Agent owner changed", code="GATEWAY_NOT_READY")
    with directory.agent_session_lifecycle_transaction():
        if Path(directory._active_project_root()).resolve() != project_root:
            raise ExternalAgentAccessError("Native Agent owner changed", code="GATEWAY_NOT_READY")
        yield get_config().external_agent_gateway


def build_default_service(project_root: Path) -> ExternalAgentTaskService:
    from config.settings import get_config

    gateway = get_config().external_agent_gateway
    service = ExternalAgentTaskService(
        ExternalAgentTaskStore(
            resolve_project_runtime_home(project_root) / "external_agents"
        ),
        operator_permission_ceiling=gateway.permission_ceiling,
        runtime_permission_ceiling=gateway.runtime_permission_ceiling,
        lease_seconds=gateway.lease_seconds,
        max_task_seconds=gateway.max_task_seconds,
        max_concurrent_tasks_per_owner=gateway.max_concurrent_tasks_per_owner,
        max_concurrent_tasks_per_agent=gateway.max_concurrent_tasks_per_agent,
        enabled=gateway.enabled,
        allowed_agent_ids=gateway.allowed_agent_ids,
        denied_agent_ids=gateway.denied_agent_ids,
        approval_persist_enabled=gateway.approval_persist_enabled,
    )
    service._native_start_admission = lambda: _native_start_admission(project_root)
    return service


_DEFAULT_SERVICES_LOCK = threading.RLock()
_DEFAULT_SERVICES: dict[str, tuple[str, ExternalAgentTaskService]] = {}


def get_default_service(project_root: Path) -> ExternalAgentTaskService:
    from config.settings import get_config

    root = Path(project_root).expanduser().resolve()
    key = str(root).casefold()
    gateway = get_config().external_agent_gateway
    fingerprint = hashlib.sha256(gateway.model_dump_json().encode("utf-8")).hexdigest()
    with _DEFAULT_SERVICES_LOCK:
        cached = _DEFAULT_SERVICES.get(key)
        if cached is None or cached[0] != fingerprint:
            service = build_default_service(root)
            _DEFAULT_SERVICES[key] = (fingerprint, service)
            return service
        return cached[1]


__all__ = [
    "ExternalAgentAccessError",
    "ExternalAgentConflictError",
    "ExternalAgentTaskError",
    "ExternalAgentTaskService",
    "ExternalAgentTaskServiceDependencies",
    "build_default_service",
    "default_dependencies",
    "get_default_service",
]
