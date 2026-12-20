"""Launcher-owned references to native external-Agent tasks.

The host injects its authorized project registry and drives heartbeat/reconcile.
This adapter never owns Sessions, Turn state, leases, or a second transcript.
Discarding an adapter/client is deliberately different from MCP shutdown: only
an explicit cancel calls the native cancellation API. Native lease expiry and
eligibility revocation continue to apply even while the Launcher is offline.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import re
import stat
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, RLock
from types import MappingProxyType
from typing import Any

import anyio

from core.external_agent.backend_client import (
    BackendClientError,
    ManagedAgentBackendClient,
    _checkout_revision,
)
from core.external_agent.contracts import TASK_FAILURE_CODES, TASK_TERMINAL_STATUSES
from core.infrastructure.atomic_io import atomic_write_json

_PROJECT_DISCOVERY_SECONDS = 4.0
_PROJECT_OVERVIEW_SECONDS = 8.0
_RUNTIME_PROBE_SECONDS = 8.0
_PROBE_CODE_RE = re.compile(r"[A-Z0-9_]{1,80}\Z")
_PROBE_REASON_RE = re.compile(r"[a-z0-9_]{1,64}\Z")
_SHORT_REVISION = re.compile(r"[A-Za-z0-9._:/-]{1,12}\Z")
_RESTART_RECOVERY_WINDOW_SECONDS = 60.0
_RECOVERY_WAIT_MAX_SECONDS = 10.0
_RECOVERY_FAST_FAIL_MAX_SECONDS = 2.5
_RECOVERY_BACKOFF_SECONDS: tuple[float, ...] = (1.0, 2.0, 3.0)
_RECOVERY_CANCEL_POLL_SECONDS = 0.05
_RECOVERY_RETRY_ERROR_CODES = frozenset({"BACKEND_UNAVAILABLE", "RUNTIME_IDENTITY_MISMATCH"})
_SAFE_DIRECTORY_READ_RECOVERY_WAIT_SECONDS = 3.5

# Outside an explicit restart window, only these side-effect-free directory
# reads get a short, bounded revalidation wait. Strict identity checks and the
# normal all-or-nothing fail-fast policy remain unchanged for everything else.
_SAFE_DIRECTORY_READ_RECOVERY_OPERATIONS = frozenset({
    "management.agent_list",  # agent_list
    "management.team",  # team_get
})

# Centralized read-only allowlist for bounded backend-recovery retry.
# Write/side-effecting operations (management.invoke, dispatch/start_task,
# dispatch_write, cancel, approvals, contact_reply, project_lifecycle,
# management.recover, authorization_status with pendingRecovery, etc.) MUST
# NEVER appear here.
READ_ONLY_RECOVERY_RETRY_OPERATIONS: frozenset[str] = frozenset({
    # ManagementAdapter._bound_read family
    "management.bound_read",
    "management.runtime",
    "management.runtime.patrol_read",
    "management.platform_overview",
    "management.team_recovery",
    "management.knowledge_catalog",
    "management.reconciliation",
    "management.research",
    "management.asset",
    "management.session_content_summary",
    "management.cli_terminal_read",
    # Explicitly allowlisted ManagementAdapter read queries
    "management.agent_list",
    "management.agent",
    "management.agent_purge_preview",
    "management.flow",
    "management.source",
    "management.team_list",
    "management.team",
    "management.team_knowledge",
    "management.room_list",
    "management.room",
    "management.session_list",
    "management.session",
    "management.session_parameters",
    "management.session_config",
    "management.session_config_compare",
    "management.active_tasks",
    "management.avatar_options",
    "management.receipt",
    "management.team_result",
    "management.flow_result",
    "management.documentation",
    "management.authorization_status_read_only",
    "management.legacy_observers",
    "management.legacy_receipts",
    # DispatchService read queries
    "dispatch.discover",
    "dispatch.execution_profile",
    "dispatch.available_projects",
    "dispatch.reconcile_read_only",
    "dispatch.preview_approval",
})

_RECOVERY_CANCEL_CHECKER: ContextVar[Callable[[], Any] | None] = ContextVar(
    "assistant_recovery_cancel_checker", default=None
)


def _accepts_allow_revision_drift(fn: Any) -> bool:
    try:
        param = inspect.signature(fn).parameters.get("allow_revision_drift")
    except (TypeError, ValueError):
        return False
    return param is not None and param.kind in (
        inspect.Parameter.KEYWORD_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    )


def can_retry_on_backend_recovery(operation: str | None) -> bool:
    """Return True only when ``operation`` is in the centralized read-only allowlist."""
    return isinstance(operation, str) and operation in READ_ONLY_RECOVERY_RETRY_OPERATIONS


def _probe_code(value: Any) -> str:
    """Normalize one backend/probe code to a bounded closed ASCII token."""
    if isinstance(value, str):
        cleaned = re.sub(r"[^A-Z0-9_]", "_", value.upper())[:80]
        if _PROBE_CODE_RE.fullmatch(cleaned):
            return cleaned
    return "BACKEND_ERROR"


def _probe_reason(value: Any) -> str:
    return value if isinstance(value, str) and _PROBE_REASON_RE.fullmatch(value) else ""


def _sanitize_probe_revision_drift(raw: Any) -> dict[str, str] | None:
    """Accept only the three bounded short revisions produced by the client."""
    if not isinstance(raw, dict):
        return None
    cleaned: dict[str, str] = {}
    for key in ("checkout", "info", "launcher"):
        value = raw.get(key)
        if not isinstance(value, str):
            return None
        stripped = re.sub(r"[^A-Za-z0-9._:/-]", "", value.strip())[:12]
        if not stripped or not _SHORT_REVISION.fullmatch(stripped):
            return None
        cleaned[key] = stripped
    return cleaned


@contextmanager
def recovery_cancel_scope(cancel_checker: Callable[[], Any] | None):
    """Bind a synchronous cancel checker for any recovery wait in this async context."""
    token = _RECOVERY_CANCEL_CHECKER.set(cancel_checker)
    try:
        yield
    finally:
        _RECOVERY_CANCEL_CHECKER.reset(token)


def _monotonic() -> float:
    return time.monotonic()


def _is_cancelled(cancel_checker: Callable[[], Any] | None) -> bool:
    if not callable(cancel_checker):
        return False
    try:
        return bool(cancel_checker())
    except Exception:  # noqa: BLE001 - a broken checker must not crash recovery paths
        return False


async def _sleep_with_cancel(
    seconds: float,
    *,
    cancel_checker: Callable[[], Any] | None,
) -> bool:
    """Sleep up to ``seconds``; return False promptly if ``cancel_checker`` fires."""
    if seconds <= 0:
        await anyio.sleep(0)
        return not _is_cancelled(cancel_checker)
    if not callable(cancel_checker):
        await anyio.sleep(seconds)
        return True
    poll = max(0.005, float(_RECOVERY_CANCEL_POLL_SECONDS))
    end = _monotonic() + seconds
    while True:
        if _is_cancelled(cancel_checker):
            return False
        remaining = end - _monotonic()
        if remaining <= 0:
            return True
        await anyio.sleep(min(remaining, poll))


async def _await_with_cancel(
    awaitable: Awaitable[Any],
    *,
    timeout_seconds: float,
    cancel_checker: Callable[[], Any] | None,
) -> tuple[bool, Any]:
    """Run ``awaitable`` within ``timeout_seconds``; abort promptly on ``cancel_checker``."""
    if _is_cancelled(cancel_checker) or timeout_seconds <= 0:
        close = getattr(awaitable, "close", None)
        if callable(close):
            close()
        return False, None
    if not callable(cancel_checker):
        try:
            with anyio.fail_after(timeout_seconds):
                return True, await awaitable
        except TimeoutError:
            return False, None

    poll = max(0.005, float(_RECOVERY_CANCEL_POLL_SECONDS))
    done = False
    outcome: Any = None
    captured_exc: BaseException | None = None

    async def run_target(scope: anyio.CancelScope) -> None:
        nonlocal done, outcome, captured_exc
        try:
            outcome = await awaitable
            done = True
        except BaseException as exc:
            if isinstance(exc, anyio.get_cancelled_exc_class()):
                raise
            captured_exc = exc
        finally:
            scope.cancel()

    async def watch_cancel(scope: anyio.CancelScope) -> None:
        while True:
            if _is_cancelled(cancel_checker):
                scope.cancel()
                return
            await anyio.sleep(poll)

    with anyio.move_on_after(timeout_seconds):
        async with anyio.create_task_group() as group:
            group.start_soon(run_target, group.cancel_scope)
            group.start_soon(watch_cancel, group.cancel_scope)
    if captured_exc is not None:
        raise captured_exc
    return done, outcome


async def _wait_for_either_event(
    first: anyio.Event,
    second: anyio.Event,
    *,
    timeout_seconds: float,
    cancel_checker: Callable[[], Any] | None,
) -> None:
    if first.is_set() or second.is_set() or timeout_seconds <= 0 or _is_cancelled(cancel_checker):
        return
    poll = max(0.005, float(_RECOVERY_CANCEL_POLL_SECONDS))

    async def wait_event(ev: anyio.Event, scope: anyio.CancelScope) -> None:
        await ev.wait()
        scope.cancel()

    async def watch_cancel(scope: anyio.CancelScope) -> None:
        while True:
            if _is_cancelled(cancel_checker):
                scope.cancel()
                return
            await anyio.sleep(poll)

    with anyio.move_on_after(timeout_seconds):
        async with anyio.create_task_group() as group:
            group.start_soon(wait_event, first, group.cancel_scope)
            group.start_soon(wait_event, second, group.cancel_scope)
            if callable(cancel_checker):
                group.start_soon(watch_cancel, group.cancel_scope)


def _state_file_has_pending_recovery(state_path: Path) -> bool:
    try:
        if state_path.is_file():
            raw = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                management = raw.get("management")
                if isinstance(management, dict) and management.get("pendingRecovery"):
                    return True
    except (OSError, ValueError, TypeError):
        pass
    return False


def _has_pending_management_recovery(client: Any, state_path: Path) -> bool:
    """Detect the side-effecting pendingRecovery branch of authorization_status."""
    state = getattr(client, "_state", None)
    if isinstance(state, Mapping):
        management = state.get("management")
        if isinstance(management, Mapping) and management.get("pendingRecovery"):
            return True
    if getattr(client, "has_pending_recovery", False):
        return True
    return _state_file_has_pending_recovery(state_path)


class _RecoveryFlight:
    """Project-scoped singleflight health probe shared by concurrent read-only waits."""

    def __init__(
        self,
        *,
        project_id: str,
        project_root: Path,
        state_path: Path,
        initial_error: "DispatchError",
        initial_reason: str,
        started_at: float,
        deadline: float,
    ) -> None:
        self.project_id = project_id
        self.project_root = project_root
        self.state_path = state_path
        self.initial_error = initial_error
        self.initial_reason = initial_reason
        self.started_at = started_at
        self.deadline = deadline
        self.done = anyio.Event()
        self.handoff = anyio.Event()
        self.recovered = False
        self.leader_active = False
        self.waiters = 0
        self.backoff_index = 0
        self.probe_count = 0


_JOIN_RECOVERY_FLIGHT = object()
# Identity drift is cleared by restarting the project through ``project_lifecycle``:
# that action travels host -> Electron main -> runtime manager and never calls the
# drifted project backend, and the restarted backend re-snapshots the checkout HEAD.
_IDENTITY_RECOVERY_HINT = (
    "可经原生审批调用 project_lifecycle（operation=restart，同一 project_id，稳定 request_id）重启该项目，"
    "再用 project_lifecycle_receipt 确认后以原 ID 重试；或通过 Launcher 更新并重启。"
)
_BACKEND_ERROR_MESSAGES = {
    "runtime_revision_mismatch": "项目代码已更新，但后台仍在运行其他版本。" + _IDENTITY_RECOVERY_HINT + "已有任务引用已保留。",
    "runtime_descriptor_missing": "未发现该项目的后端运行信息，已跳过。需要操作该项目时，请先通过 Launcher 启动；已有任务引用已保留。",
}
_BACKEND_CODE_MESSAGES = {
    "AGENT_DIRECTORY_UNAVAILABLE": "目标项目暂不支持完整 Agent 目录，请通过 Launcher 更新并重启后再查；这不表示目录为空。",
    "BACKEND_TIMEOUT": "项目后端未在时限内回应，操作可能已执行：请用原 request_id 查询回执确认，不要更换 ID 重发或重新发起审批。",
    "BACKEND_UNAVAILABLE": "无法连接该项目后端。请检查 Launcher 中该项目的运行状态；已有任务引用已保留。",
    "RUNTIME_IDENTITY_MISMATCH": "项目后端的版本或项目身份校验失败。" + _IDENTITY_RECOVERY_HINT + "已有任务引用已保留。",
    "SUBJECT_DENIED": "项目端无法验证原管理身份。用 authorization_status 一次传入本次任务的所有 actions，核对能否发起恢复审批。旧管理请求保留原编号，不重新提交。",
    "SUBJECT_REVOKED": "项目操作者已撤销该管理身份。需由操作者重新授权才能继续管理。",
}


def _backend_error_message(exc: BackendClientError) -> str:
    canned = (_BACKEND_ERROR_MESSAGES.get(exc.reason) or _BACKEND_CODE_MESSAGES.get(exc.code)
              or "项目后端操作失败；已有任务引用已保留。")
    if exc.reason == "runtime_revision_mismatch" and getattr(exc, "detail", ""):
        # ``detail`` is client-composed from truncated local revision values
        # (checkout / backend info / Launcher descriptor); raw backend response
        # text never enters this message.
        return f"{canned}（{exc.detail[:200]}）"
    return canned


def _identity_recovery(exc: BackendClientError, project_id: str) -> dict[str, Any] | None:
    """Structured self-service path for a drifted backend; ``None`` for other failures.

    Only ``project_lifecycle`` is named here: it is the one registered action that
    reaches the Launcher main process without the project backend, so it stays
    callable while every backend-bound action is rejected. Approval is per use.
    """
    if exc.code != "RUNTIME_IDENTITY_MISMATCH":
        return None
    return {
        "action": "project_lifecycle",
        "operation": "restart",
        "projectId": project_id,
        "tool": "personal_assistant_manage_tool",
        "receiptAction": "project_lifecycle_receipt",
        "bypassesProjectBackend": True,
        **({"reason": "runtime_revision_mismatch"} if exc.reason == "runtime_revision_mismatch" else {}),
    }

_DISPATCH_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,119}\Z")
_DRAIN_DIGEST_RE = re.compile(r"[a-f0-9]{64}\Z")
_CLEANUP_SCOPE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}\Z")
_DRAIN_ADMISSION_TIMEOUT = 5.0
_DRAIN_RECORD_TIMEOUT = 20.0
_DRAIN_OBSERVE_TIMEOUT = 60.0
_DRAIN_HEARTBEAT_INTERVAL = 10.0
_NATIVE_REQUEST_TIMEOUT = 30.0
_RECEIPT_FIELDS = frozenset({
    "taskId", "status", "effectivePermissionProfile", "createdAt", "updatedAt",
    "completedAt", "resultSummary", "error", "pendingApprovals", "pollAfterMs",
    "shouldPoll", "guideUri", "guideVersion", "progress",
})
_PROGRESS_FIELDS = frozenset({
    "phase", "activeToolName", "completedToolCalls", "lastActivityAt", "awaitingApproval",
})
_PROGRESS_PHASES = frozenset({
    "thinking", "tool_calling", "answering", "awaiting_approval", "unknown",
})
_PROGRESS_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}\Z")
_PROGRESS_ISO_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:[Zz]|[+-]\d{2}:\d{2})\Z"
)
_PROGRESS_MAX_BYTES = 256


def _sanitize_receipt_progress(raw: Any, *, status: str) -> dict[str, Any] | None:
    """Strictly validate an optional bounded task progress object; drop wholesale on any defect."""
    if status in TASK_TERMINAL_STATUSES:
        return None
    if not isinstance(raw, dict) or set(raw.keys()) != _PROGRESS_FIELDS:
        return None
    phase = raw["phase"]
    if type(phase) is not str or phase not in _PROGRESS_PHASES:
        return None
    active_tool_name = raw["activeToolName"]
    if active_tool_name is not None:
        if (
            type(active_tool_name) is not str
            or active_tool_name in {".", ".."}
            or not _PROGRESS_TOOL_NAME_RE.fullmatch(active_tool_name)
        ):
            return None
    completed_tool_calls = raw["completedToolCalls"]
    if type(completed_tool_calls) is not int or completed_tool_calls < 0:
        return None
    last_activity_at = raw["lastActivityAt"]
    if last_activity_at is not None:
        if (
            type(last_activity_at) is not str
            or not _PROGRESS_ISO_TIMESTAMP_RE.fullmatch(last_activity_at)
        ):
            return None
        try:
            datetime.fromisoformat(
                last_activity_at.replace("Z", "+00:00").replace("z", "+00:00")
            )
        except ValueError:
            return None
    awaiting_approval = raw["awaitingApproval"]
    if type(awaiting_approval) is not bool:
        return None
    cleaned = {
        "phase": phase,
        "activeToolName": active_tool_name,
        "completedToolCalls": completed_tool_calls,
        "lastActivityAt": last_activity_at,
        "awaitingApproval": awaiting_approval,
    }
    try:
        encoded_size = len(json.dumps(cleaned, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        return None
    if encoded_size > _PROGRESS_MAX_BYTES:
        return None
    return cleaned


def _extract_receipt(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Project whitelisted receipt fields with strict validation for optional progress."""
    receipt = {
        key: deepcopy(value)
        for key, value in payload.items()
        if key in _RECEIPT_FIELDS and key != "progress"
    }
    if "progress" in payload:
        progress = _sanitize_receipt_progress(
            payload.get("progress"),
            status=str(receipt.get("status") or ""),
        )
        if progress is not None:
            receipt["progress"] = progress
    return receipt
# Records rejected with these codes can never be acted on by stop/cancel/
# renew/reap; they are the only rows the explicit dismiss exit archives.
_CORRUPT_DISMISS_CODES = frozenset({"DISPATCH_STATE_CORRUPT", "DISPATCH_STATE_SHAPE_INVALID"})
# Forensic digest is computed only for bounded content; oversized damaged
# files are archived whole without hashing.
_CORRUPT_ARCHIVE_READ_LIMIT = 1024 * 1024


class DispatchError(RuntimeError):
    """Bounded adapter error; raw backend exceptions and credentials stay private."""

    def __init__(self, message: str, *, code: str, recovery: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        # Set only when a registered Launcher action that bypasses the project
        # backend can clear this failure; it never carries backend detail.
        self.recovery = recovery


def _dispatch_metadata_stat(path: Path, *, directory=False):
    row = path.lstat()
    if (getattr(row, "st_file_attributes", 0) & 0x400
            or not (stat.S_ISDIR(row.st_mode) if directory else stat.S_ISREG(row.st_mode))):
        raise ValueError("dispatch_metadata_invalid")
    return row


def _read_dispatch_metadata(path: Path, limit: int) -> bytes:
    before = _dispatch_metadata_stat(path)
    if before.st_size > limit:
        raise ValueError("dispatch_metadata_invalid")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        raw = stream.read(limit + 1)
    after = _dispatch_metadata_stat(path)
    if len(raw) > limit or any(getattr(before, key) != getattr(row, key)
            for row in (opened, after) for key in ("st_dev", "st_ino", "st_size", "st_mtime_ns")):
        raise ValueError("dispatch_metadata_invalid")
    return raw


def _read_dispatch_cleanup_marker(path: Path, dispatch_id: str) -> dict[str, Any]:
    """Read the cleanup writer's bounded identity marker, without authorizing a task."""
    root = _dispatch_metadata_stat(path.parent.parent, directory=True)
    parent = _dispatch_metadata_stat(path.parent, directory=True)
    try:
        data = json.loads(_read_dispatch_metadata(path, 4096))
    except (ValueError, RecursionError):
        raise ValueError("cleanup_completion_unconfirmed") from None
    current_parent = _dispatch_metadata_stat(path.parent, directory=True)
    current_root = _dispatch_metadata_stat(path.parent.parent, directory=True)
    if ((parent.st_dev, parent.st_ino) != (current_parent.st_dev, current_parent.st_ino)
            or (root.st_dev, root.st_ino) != (current_root.st_dev, current_root.st_ino)):
        raise ValueError("cleanup_completion_unconfirmed")
    if (not isinstance(data, dict) or type(data.get("schemaVersion")) is not int or data["schemaVersion"] != 1
            or data.get("kind") != "dispatch" or type(data.get("localOnly")) is not bool
            or not isinstance(dispatch_id, str) or not _DISPATCH_ID.fullmatch(dispatch_id)
            or path.name != dispatch_id + ".json" or data.get("dispatchId") != dispatch_id
            or any(not isinstance(data.get(key), str) or not _CLEANUP_SCOPE_ID.fullmatch(data[key])
                   for key in ("projectId", "agentId", "directSessionId"))
            or any(not isinstance(data.get(key), str) or not re.fullmatch(r"[a-f0-9]{64}", data[key])
                   for key in ("projectBinding", "requestDigest"))):
        raise ValueError("cleanup_completion_unconfirmed")
    return data


class _ActiveProjectClient:
    """A verified SDK client owned by one in-progress project operation."""

    def __init__(self, client: ManagedAgentBackendClient) -> None:
        self.client = client
        self.closing = False
        self.borrowers = 0
        self.drained = anyio.Event()

    def borrow(self) -> bool:
        if self.closing:
            return False
        if self.borrowers == 0:
            self.drained = anyio.Event()
        self.borrowers += 1
        return True

    def release(self) -> None:
        self.borrowers -= 1
        if self.borrowers == 0:
            self.drained.set()


async def _bounded_native_request(awaitable: Awaitable[Any]) -> Any:
    try:
        with anyio.fail_after(_NATIVE_REQUEST_TIMEOUT):
            return await awaitable
    except TimeoutError:
        raise DispatchError("Native task request timed out.", code="BACKEND_TIMEOUT") from None


async def _checked_task_receipt(client: Any, task_id: str) -> dict[str, Any]:
    if not isinstance(task_id, str) or not task_id:
        raise DispatchError("Invalid native task reference.", code="BACKEND_PROTOCOL_ERROR")
    payload = await _bounded_native_request(client.get_task(task_id=task_id))
    if not isinstance(payload, dict) or payload.get("taskId") != task_id:
        raise DispatchError("Invalid native task reference.", code="BACKEND_PROTOCOL_ERROR")
    return payload


def _drain_record_settled(record: Mapping[str, Any], *, historical: bool = False) -> bool:
    """Whether one dispatch record proves there is no in-flight native task."""
    receipt = record.get("receipt")
    native_task_id = record.get("nativeTaskId")
    last_error = record.get("lastError")
    if historical:
        terminal = (
            isinstance(receipt, dict)
            and type(receipt.get("status")) is str
            and receipt["status"] in TASK_TERMINAL_STATUSES
            and "pendingApprovals" in receipt
            and receipt["pendingApprovals"] == []
            and receipt.get("shouldPoll") is False
            and receipt.get("error") is None
            and record.get("capabilityMinted") is True
            and type(native_task_id) is str
            and bool(native_task_id)
            and native_task_id == native_task_id.strip()
            and receipt.get("taskId") == native_task_id
            and "lastError" in record
            and last_error is None
        )
    else:
        terminal = (
            isinstance(receipt, dict)
            and type(receipt.get("status")) is str
            and receipt["status"] in TASK_TERMINAL_STATUSES
            and isinstance(native_task_id, str) and native_task_id
            and receipt.get("taskId") == native_task_id
            and receipt.get("pendingApprovals") in (None, [])
            and last_error is None
        )
    not_submitted = (
        record.get("capabilityMinted") is False
        and type(native_task_id) is str
        and native_task_id == ""
        and "receipt" in record
        and receipt is None
        and isinstance(last_error, dict)
        and type(last_error.get("code")) is str
        and last_error["code"] == "DISPATCH_NOT_SUBMITTED"
    )
    return terminal or not_submitted


def _drain_record_snapshot(record: Mapping[str, Any]) -> str | None:
    """Canonical JSON keeps strict value changes (for example False -> 0) visible."""
    try:
        return json.dumps(record, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return None


def _drain_historical_identity(record: Mapping[str, Any], dispatch_id: str) -> bool:
    """Validate stored identities for an unregistered historical dispatch."""
    project_id = record.get("projectId")
    agent_id = record.get("agentId")
    project_binding = record.get("projectBinding")
    request_digest = record.get("requestDigest")
    return (
        type(record.get("schemaVersion")) is int
        and record["schemaVersion"] == 1
        and type(record.get("dispatchId")) is str
        and record["dispatchId"] == dispatch_id
        and _DISPATCH_ID.fullmatch(dispatch_id) is not None
        and type(project_id) is str
        and bool(project_id)
        and len(project_id) <= 160
        and project_id == project_id.strip()
        and type(project_binding) is str
        and _DRAIN_DIGEST_RE.fullmatch(project_binding) is not None
        and type(request_digest) is str
        and _DRAIN_DIGEST_RE.fullmatch(request_digest) is not None
        and record.get("clientRequestId") == f"launcher-assistant:{dispatch_id}"
        and type(agent_id) is str
        and bool(agent_id)
        and len(agent_id) <= 200
        and agent_id == agent_id.strip()
    )


def _drain_record_proof(record: Mapping[str, Any], *, historical_dispatch_id: str | None = None) -> str | None:
    """Return the canonical snapshot only for a complete settled proof."""
    historical = historical_dispatch_id is not None
    if historical and not _drain_historical_identity(record, historical_dispatch_id):
        return None
    if not _drain_record_settled(record, historical=historical):
        return None
    return _drain_record_snapshot(record)


class DispatchDrainFence:
    """Single-owner observation scope; successful proof retains record locks."""

    def __init__(self, service: "DispatchService", token: object) -> None:
        self._service = service
        self._token = token
        self._task_id = anyio.get_current_task().id
        self._sealed_locks: list[anyio.Lock] = []
        self._sealed = False

    async def observe(self) -> dict[str, Any]:
        """Poll every original record; return drained only with durable terminal receipts.

        A successful result remains valid only while this fence stays open,
        the host is the sole profile writer, and all other producers are fenced.
        Failure is retryable and does not cancel tasks or stop heartbeat.
        """
        service = self._service
        if anyio.get_current_task().id != self._task_id:
            raise DispatchError("Dispatch drain has a different task owner.", code="DISPATCH_DRAIN_OWNER")
        service._check_fence_owner(self._token)
        if self._sealed:
            raise DispatchError("Dispatch drain is already sealed.", code="DISPATCH_DRAIN_SEALED")
        try:
            with anyio.fail_after(_DRAIN_OBSERVE_TIMEOUT):
                return await self._observe()
        except TimeoutError:
            return {"drained": False, "reason": "records_unknown"}

    async def _observe(self) -> dict[str, Any]:
        service = self._service
        paths = service._drain_record_paths()
        if paths is None:
            return {"drained": False, "reason": "records_unknown"}
        blocked = ""
        ids: list[str] = []
        for path in paths:
            if path.is_symlink() or not path.is_file() or path.suffix != ".json" or not _DISPATCH_ID.fullmatch(path.stem):
                blocked = "records_unknown"
                continue
            ids.append(path.stem)
        id_set = set(ids)
        if len(id_set) != len(ids):
            blocked = blocked or "records_unknown"
        # Prove unregistered history locally under its record lock before any
        # remote refresh. The seal below repeats the full proof under all locks.
        proofs: dict[str, tuple[bool, str]] = {}
        for dispatch_id in ids:
            try:
                async with service._dispatch_lock(dispatch_id):
                    row = service._read(dispatch_id, require_authorized=False)
                    with service._dispatch_state:
                        suspended = service._projects_suspended.is_set()
                        project_id = row.get("projectId")
                        unregistered = (type(project_id) is str
                                        and project_id not in service._projects)
                    if suspended or not unregistered:
                        continue
                    snapshot = _drain_record_proof(row, historical_dispatch_id=dispatch_id)
            except (DispatchError, OSError, ValueError, TypeError):
                blocked = blocked or "not_terminal"
                continue
            if snapshot is None:
                blocked = blocked or "not_terminal"
            else:
                proofs[dispatch_id] = (True, snapshot)

        results = await service._refresh_batch(ids, include_terminal=True)
        if not isinstance(results, list) or len(results) != len(ids):
            return {"drained": False, "reason": "records_unknown"}
        seen: set[str] = set()
        for result in results:
            dispatch_id = result.get("dispatchId") if isinstance(result, dict) else None
            if (type(dispatch_id) is not str or dispatch_id not in id_set or dispatch_id in seen):
                return {"drained": False, "reason": "records_unknown"}
            seen.add(dispatch_id)
        if seen != id_set:
            return {"drained": False, "reason": "records_unknown"}
        if not blocked:
            for result in results:
                dispatch_id = result["dispatchId"]
                if dispatch_id in proofs:
                    continue
                snapshot = _drain_record_proof(result)
                if snapshot is None:
                    blocked = blocked or "not_terminal"
                else:
                    proofs[dispatch_id] = (False, snapshot)
        if blocked:
            return {"drained": False, "reason": blocked}
        # Seal only after every remote read settles. Lock all records and
        # re-read durable evidence so concurrent heartbeat cannot invalidate it.
        locks: list[anyio.Lock] = []
        try:
            for path in paths:
                lock = service._dispatch_lock(path.stem)
                try:
                    with anyio.fail_after(_DRAIN_RECORD_TIMEOUT):
                        await lock.acquire()
                except TimeoutError:
                    return {"drained": False, "reason": "records_unknown"}
                locks.append(lock)
            service._check_fence_owner(self._token)
            if service._drain_record_paths() != paths:
                return {"drained": False, "reason": "records_changed"}
            for path in paths:
                try:
                    dispatch_id = path.stem
                    expected = proofs.get(dispatch_id)
                    if expected is None:
                        return {"drained": False, "reason": "records_changed"}
                    row = service._read(dispatch_id, require_authorized=False)
                    with service._dispatch_state:
                        suspended = service._projects_suspended.is_set()
                        project_id = row.get("projectId")
                        registered = (type(project_id) is str
                                      and project_id in service._projects)
                    if suspended:
                        return {"drained": False, "reason": "records_unknown"}
                    expected_historical, expected_snapshot = expected
                    if expected_historical:
                        if registered:
                            return {"drained": False, "reason": "records_changed"}
                        snapshot = _drain_record_proof(row, historical_dispatch_id=dispatch_id)
                    else:
                        if not registered:
                            return {"drained": False, "reason": "records_changed"}
                        project_root = service._project(project_id)
                        if row.get("projectBinding") != service._binding(project_root):
                            return {"drained": False, "reason": "records_unknown"}
                        snapshot = _drain_record_proof(service._public(row))
                    if snapshot is None or snapshot != expected_snapshot:
                        return {"drained": False, "reason": "records_changed"}
                except (DispatchError, OSError, ValueError, TypeError):
                    return {"drained": False, "reason": "records_unknown"}
            self._sealed_locks = locks
            self._sealed = True
            locks = []
            return {"drained": True, "recordCount": len(paths)}
        finally:
            for lock in reversed(locks):
                lock.release()

    def _close(self) -> None:
        for lock in reversed(self._sealed_locks):
            lock.release()
        self._sealed_locks.clear()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _lexical_root(value: str | Path) -> Path:
    """Normalize main's binding without following a changed physical root."""
    if "\x00" in os.fspath(value):
        raise ValueError("Invalid project root")
    return Path(os.path.abspath(value))


class DispatchService:
    """Single host owner for a profile's dispatch references.

    ``projects`` must come from the host's authorized registry, never tool input.
    All path arguments and client factories are construction-time capabilities.
    Public operations accept only registry IDs and opaque dispatch/task refs.
    The host must keep one service per profile; atomic writes protect file
    integrity, but they are not a multi-process scheduler or ownership lock.
    """

    def __init__(
        self,
        profile_root: Path,
        projects: Mapping[str, Path],
        *,
        client_factory: Callable[..., Any] | None = None,
        projects_suspended: bool = False,
    ) -> None:
        self._root = Path(profile_root).expanduser().resolve() / "assistant_dispatch"
        self._projects = MappingProxyType({
            str(project_id): _lexical_root(Path(path).expanduser())
            for project_id, path in projects.items()
        })
        # The first main-supplied envelope establishes the version, including
        # a valid revision-zero initial authorization. Zero is not an already
        # accepted empty snapshot.
        self._registry_revision = -1
        # Invalidates only reads explicitly bound to a live registry gate.
        # Ordinary admitted transactions and heartbeat retain their contract.
        self._registry_gate_generation = 0
        self._seen_projects = dict(self._projects)
        self._revoked_projects: set[str] = set()
        if client_factory is None:
            from .local_project_client import LocalAssistantBackendClient
            client_factory = LocalAssistantBackendClient
        self._client_factory = client_factory
        # Main may narrow admission while native recovery/tool threads exist.
        # Keep this synchronous and independent of an asyncio loop or SDK.
        self._projects_suspended = Event()
        if projects_suspended:
            self._projects_suspended.set()
        self._dispatch_locks: dict[str, anyio.Lock] = {}
        self._project_locks: dict[str, anyio.Lock] = {}
        self._active_project_clients: dict[str, _ActiveProjectClient] = {}
        self._restart_windows: dict[str, float] = {}
        self._recovery_flights: dict[str, _RecoveryFlight] = {}
        self._dispatch_admission = anyio.Lock()
        self._dispatch_state = RLock()
        self._task_card_agent_labels: dict[tuple[str, tuple[int, Path], str], str] = {}
        self._dispatch_fence_owner: object | None = None
        from .management import ManagementAdapter
        self.management = ManagementAdapter(profile_root, self._admitted_projects, self._call,
                                            read_binding=self._project_read_binding,
                                            read_authorization=self._authorize_receipt_observation)
        from .delegation import DelegationManager
        self.delegation = DelegationManager(self)

    def _project_read_binding(self, project_id: str) -> tuple[int, Path]:
        """Capture a content read's current registry generation and target."""
        with self._dispatch_state:
            return self._registry_gate_generation, self._project(project_id)

    def suspend_projects(self) -> dict:
        """Narrow project admissions without changing grants or native history."""
        with self._dispatch_state:
            self._check_registry_unfenced()
            self._projects_suspended.set()
            self._registry_gate_generation += 1
            self._task_card_agent_labels.clear()
            return {"schemaVersion": 1, "revision": self._registry_revision, "projectsSuspended": True}

    def _admitted_projects(self) -> Mapping[str, Path]:
        if self._projects_suspended.is_set():
            raise DispatchError("Project registry requires reconciliation.", code="PROJECT_REGISTRY_RECONCILE_REQUIRED")
        return self._projects

    def _check_dispatch_unfenced(self) -> None:
        with self._dispatch_state:
            if self._dispatch_fence_owner is not None:
                raise DispatchError("Dispatch admission is temporarily fenced.", code="DISPATCH_DRAIN_ACTIVE")

    def _check_registry_unfenced(self) -> None:
        if self._dispatch_fence_owner is not None:
            raise DispatchError("Dispatch registry is temporarily fenced.", code="DISPATCH_DRAIN_ACTIVE")

    def _check_fence_owner(self, token: object) -> None:
        with self._dispatch_state:
            if self._dispatch_fence_owner is not token:
                raise DispatchError("Dispatch drain fence is no longer active.", code="DISPATCH_DRAIN_INACTIVE")

    async def _borrowed_lease_identity_current(
        self, project_id: str, task_id: str, slot: _ActiveProjectClient,
    ) -> bool:
        """Recheck the original local binding and credentials before lease-only use."""
        client = slot.client
        root = self._project(project_id)
        expected_state = (self._root / "credentials" / f"{_digest(project_id + self._binding(root))}.json").resolve()
        if client.project_root != root.resolve() or client.state_path != expected_state or not client._verified:
            return False
        descriptor = client._runtime_descriptor()
        revision = descriptor.get("runtimeSourceRevision")
        if (descriptor.get("baseUrl") != client._base_url or not revision
                or revision != str(client._runtime_info.get("runtimeSourceRevision") or "")
                or revision != _checkout_revision(client.project_root)):
            return False
        async with client._state_lock:
            disk = json.loads(client.state_path.read_text(encoding="utf-8"))
            if not isinstance(disk, dict) or disk.get("projectRoot") != str(client.project_root):
                return False
            tasks, own_tasks = disk.get("tasks"), client._state.get("tasks")
            if (not isinstance(tasks, dict) or not isinstance(own_tasks, dict) or set(tasks) != set(own_tasks)
                    or disk.get("requests") != client._state.get("requests")
                    or disk.get("management", {}) != client._state.get("management", {})):
                return False
            for identity, saved in tasks.items():
                owned = own_tasks.get(identity)
                if not isinstance(saved, dict) or not isinstance(owned, dict):
                    return False
                if any(saved.get(key) != owned.get(key) for key in ("taskCapability", "leaseId")):
                    return False
            saved = tasks.get(task_id)
            return isinstance(saved, dict) and all(isinstance(saved.get(key), str) and saved[key]
                                                   for key in ("taskCapability", "leaseId"))

    def _drain_record_paths(self) -> list[Path] | None:
        directory = self._root / "records"
        try:
            try:
                _dispatch_metadata_stat(self._root, directory=True)
                _dispatch_metadata_stat(directory, directory=True)
            except FileNotFoundError:
                return []
            paths = sorted(directory.iterdir())
            names = {path.name for path in paths}
            records = []
            for path in paths:
                row = _dispatch_metadata_stat(path)
                lock = path.name.endswith(".json.lock")
                temp = re.fullmatch(r"\.(.+)\.json\.[a-z0-9_]{8}\.tmp", path.name)
                dispatch_id = path.name[:-10] if lock else temp[1] if temp else ""
                if (not _DISPATCH_ID.fullmatch(dispatch_id)
                        or row.st_size != (1 if lock else 0)
                        or _read_dispatch_metadata(path, 1 if lock else 0) != (b"\0" if lock else b"")):
                    records.append(path)
                    continue
                original = directory / (dispatch_id + ".json")
                try:
                    original.lstat()
                except FileNotFoundError:
                    # Cleanup persists this permanent ID fence before removing
                    # the record. Only its exact, empty atomic byproducts can
                    # leave the inventory; source task terminal proof is separate.
                    _read_dispatch_cleanup_marker(self._root / "deleted" / original.name, dispatch_id)
                else:
                    if not lock or original.name not in names:
                        records.append(path)
            return records
        except (OSError, ValueError, TypeError):
            return None

    @asynccontextmanager
    async def drain_fence(self):
        """Fence new dispatch/source admissions; retain heartbeats while waiting.

        The single owning host must also fence all non-dispatch producers.
        Scope exit releases the proof and admits dispatch again.
        """
        token = object()
        try:
            with anyio.fail_after(_DRAIN_ADMISSION_TIMEOUT):
                await self._dispatch_admission.acquire()
        except TimeoutError:
            raise DispatchError("Dispatch admission is busy.", code="DISPATCH_DRAIN_ADMISSION_BUSY") from None
        try:
            with self._dispatch_state:
                self._check_registry_unfenced()
                self._dispatch_fence_owner = token
        finally:
            self._dispatch_admission.release()
        fence = DispatchDrainFence(self, token)

        async def keep_alive() -> None:
            while not fence._sealed:
                try:
                    await self.heartbeat()
                except Exception:  # a failed renewal is never proof of completion
                    pass
                await anyio.sleep(min(_DRAIN_HEARTBEAT_INTERVAL, 2.0))

        async def renew_with_active_client(dispatch_id: str) -> None:
            # A prior reconcile may own both locks. Borrow its already-verified
            # SDK object rather than creating a competing credential writer.
            while not fence._sealed:
                slot = None
                sent = False
                try:
                    record = self._read(dispatch_id)
                    task_id, project_id = record.get("nativeTaskId"), record.get("projectId")
                    receipt = record.get("receipt")
                    if (not isinstance(task_id, str) or not task_id or not isinstance(project_id, str)
                            or receipt is not None and not isinstance(receipt, dict)):
                        await anyio.sleep(min(_DRAIN_HEARTBEAT_INTERVAL, 1.0))
                        continue
                    if isinstance(receipt, dict) and receipt.get("status") in TASK_TERMINAL_STATUSES:
                        return
                    slot = self._active_project_clients.get(project_id)
                    if slot is not None and slot.borrow():
                        try:
                            if await self._borrowed_lease_identity_current(project_id, task_id, slot):
                                await _bounded_native_request(slot.client.heartbeat_task(task_id=task_id))
                                sent = True
                        finally:
                            slot.release()
                except Exception:
                    pass  # no receipt or drain proof is produced here
                await anyio.sleep(_DRAIN_HEARTBEAT_INTERVAL if sent else min(_DRAIN_HEARTBEAT_INTERVAL, 1.0))

        try:
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(keep_alive)
                paths = self._drain_record_paths()
                if paths is not None:
                    for path in paths:
                        if (not path.is_symlink() and path.is_file() and path.suffix == ".json"
                                and _DISPATCH_ID.fullmatch(path.stem)):
                            tasks.start_soon(renew_with_active_client, path.stem)
                try:
                    yield fence
                finally:
                    fence._close()
                    tasks.cancel_scope.cancel()
        finally:
            with self._dispatch_state:
                if self._dispatch_fence_owner is token:
                    self._dispatch_fence_owner = None

    def replace_projects(self, snapshot: dict, *, retain_suspension: bool = False) -> dict:
        """Apply only main's private, monotonically versioned authorization view.

        Main persists registration epochs and tombstones. This in-process
        projection owns no grant file and never restarts the native Session.
        Removed IDs cannot be recycled during this host generation.
        """
        with self._dispatch_state:
            self._check_registry_unfenced()
            return self._replace_projects(snapshot, retain_suspension=retain_suspension)

    def _replace_projects(self, snapshot: dict, *, retain_suspension: bool) -> dict:
        if (not isinstance(snapshot, dict) or set(snapshot) != {"schemaVersion", "revision", "projects"}
                or type(snapshot["schemaVersion"]) is not int or snapshot["schemaVersion"] != 1 or type(snapshot["revision"]) is not int
                or snapshot["revision"] < 0 or not isinstance(snapshot["projects"], dict)
                or len(snapshot["projects"]) > 128):
            raise DispatchError("Invalid private project snapshot.", code="PROJECT_REGISTRY_INVALID")
        projects = {}
        for key, value in snapshot["projects"].items():
            if (not isinstance(key, str) or not key.strip() or len(key) > 160
                    or not isinstance(value, str) or not Path(value).is_absolute()):
                raise DispatchError("Invalid private project registration.", code="PROJECT_REGISTRY_INVALID")
            try:
                projects[key] = _lexical_root(value)
            except (OSError, ValueError, RuntimeError):
                raise DispatchError("Invalid private project registration.", code="PROJECT_REGISTRY_INVALID") from None
        revision = snapshot["revision"]
        if revision < self._registry_revision:
            raise DispatchError("Older project snapshot refused.", code="PROJECT_REGISTRY_STALE")
        if revision == self._registry_revision and projects != self._projects:
            raise DispatchError("Project snapshot revision conflicts.", code="PROJECT_REGISTRY_CONFLICT")
        if set(projects) & self._revoked_projects:
            raise DispatchError("Revoked registration cannot be reused.", code="PROJECT_REGISTRY_REVOKED")
        if any(key in self._seen_projects and self._seen_projects[key] != path for key, path in projects.items()):
            raise DispatchError("Project registration binding changed.", code="PROJECT_BINDING_CHANGED")
        if self._projects_suspended.is_set() and not retain_suspension:
            # Validate the entire envelope before mutating revocations, seen
            # bindings or the gate. Path equality follows platform case rules.
            physical_roots: set[Path] = set()
            try:
                for supplied in projects.values():
                    physical = supplied.resolve(strict=True)
                    if supplied != physical or not physical.is_dir() or physical in physical_roots:
                        raise ValueError("Unavailable or aliased project root")
                    physical_roots.add(physical)
            except (OSError, ValueError, RuntimeError):
                raise DispatchError("Project registry requires reconciliation.", code="PROJECT_REGISTRY_RECONCILE_REQUIRED") from None
        self._revoked_projects.update(set(self._projects) - set(projects))
        self._seen_projects.update(projects)
        self._projects = MappingProxyType(projects)
        self._registry_revision = revision
        self._registry_gate_generation += 1
        self._task_card_agent_labels.clear()
        if not retain_suspension:
            self._projects_suspended.clear()
        return {"schemaVersion": 1, "revision": revision, "projectCount": len(projects)}

    def project_ids(self) -> tuple[str, ...]:
        """Expose registered IDs to the action index without disclosing paths."""
        return tuple(sorted(self._projects))

    def registered_project_roots(self) -> tuple[Path, ...]:
        """Distinct main-line integration roots, in registry order.

        Launcher registrations cover every checked-out instance (main plus
        branch worktrees), so roots are filtered to Git main-line checkouts via
        the branch-workspace layout role; task/retired/unknown worktrees never
        qualify. Multiple distinct main roots (a true multi-project workbench)
        stay in the result and leave the ambiguity decision to the caller.
        """
        from core.infrastructure.branch_workspace import resolve_branch_workspace

        roots: list[Path] = []
        for path in self._projects.values():
            try:
                resolved = path.expanduser().resolve()
                if resolve_branch_workspace(resolved).role != "main":
                    continue
            except (OSError, RuntimeError, ValueError):
                continue
            if resolved not in roots:
                roots.append(resolved)
        return tuple(roots)

    def main_project_binding(self) -> tuple[str, Path] | None:
        """Return the single main-line project binding, or None when ambiguous.

        Fails closed when no registered project is a main-line checkout, when
        multiple distinct main roots exist, or when multiple project IDs map to
        the same main root.
        """
        from core.infrastructure.branch_workspace import resolve_branch_workspace

        matches: list[tuple[str, Path]] = []
        for project_id, path in self._projects.items():
            try:
                resolved = path.expanduser().resolve()
                if resolve_branch_workspace(resolved).role != "main":
                    continue
            except (OSError, RuntimeError, ValueError):
                continue
            matches.append((str(project_id), resolved))
        if len(matches) != 1:
            return None
        return matches[0]

    def runtime_maintenance_project_ids(self) -> tuple[str, ...]:
        """Main-line registered IDs eligible for host runtime drift maintenance.

        Branch worktrees and task/retired/unknown checkouts retain their own
        lifecycle owners; only integration roots served through the main-line
        project_lifecycle path participate.
        """
        try:
            self._check_dispatch_unfenced()
            self._admitted_projects()
        except DispatchError:
            return ()
        from core.infrastructure.branch_workspace import resolve_branch_workspace

        selected: list[str] = []
        seen: set[Path] = set()
        for project_id, path in self._projects.items():
            try:
                resolved = path.expanduser().resolve()
                if resolve_branch_workspace(resolved).role != "main":
                    continue
            except (OSError, RuntimeError, ValueError):
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            selected.append(str(project_id))
        return tuple(sorted(selected))

    async def probe_runtime_drift(self, project_id: str) -> dict[str, Any]:
        """Host-only bounded identity probe for runtime drift maintenance.

        Uses a fresh client through ``diagnostics(allow_revision_drift=True)``
        and never initializes project access, mutates credentials or touches
        the verified client cache. Results carry closed codes and bounded short
        revisions only; raw transport/backend text and paths never leave here.
        """
        try:
            self._check_dispatch_unfenced()
            project_root = self._project(project_id)
            state_path = self._credential_path(project_id, project_root)
        except DispatchError as exc:
            return {"state": "unavailable", "code": _probe_code(exc.code)}
        try:
            client = self._client_factory(project_root, state_path=state_path)
            diagnostics = getattr(client, "diagnostics", None)
            if not callable(diagnostics):
                return {"state": "unavailable", "code": "DIAGNOSTICS_UNAVAILABLE"}
            with anyio.fail_after(_RUNTIME_PROBE_SECONDS):
                info = (
                    await diagnostics(allow_revision_drift=True)
                    if _accepts_allow_revision_drift(diagnostics)
                    else await diagnostics()
                )
        except TimeoutError:
            return {"state": "unavailable", "code": "PROBE_TIMEOUT"}
        except BackendClientError as exc:
            code = _probe_code(exc.code)
            if code == "RUNTIME_IDENTITY_MISMATCH":
                result: dict[str, Any] = {"state": "identity_mismatch", "code": code}
                reason = _probe_reason(getattr(exc, "reason", ""))
                if reason:
                    result["reason"] = reason
                return result
            return {"state": "unavailable", "code": code}
        except DispatchError as exc:
            return {"state": "unavailable", "code": _probe_code(exc.code)}
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - probe failures stay closed and non-fatal.
            return {"state": "unavailable", "code": "PROBE_FAILED"}
        if not isinstance(info, dict):
            return {"state": "unavailable", "code": "PROBE_INVALID"}
        drift = info.get("revisionDrift")
        if drift is None:
            return {"state": "current"}
        sanitized = _sanitize_probe_revision_drift(drift)
        if sanitized is None:
            return {"state": "unavailable", "code": "RUNTIME_DRIFT_INVALID"}
        return {"state": "lagging", "revisionDrift": sanitized}

    def record_restart_window(
        self, project_id: str, *, duration_seconds: float | None = None
    ) -> float:
        """Record an in-process post-restart recovery window for ``project_id``."""
        if not isinstance(project_id, str) or not project_id:
            return 0.0
        duration = (
            float(_RESTART_RECOVERY_WINDOW_SECONDS)
            if duration_seconds is None
            else max(0.0, float(duration_seconds))
        )
        deadline = _monotonic() + duration
        with self._dispatch_state:
            existing = self._restart_windows.get(project_id, 0.0)
            if deadline > existing:
                self._restart_windows[project_id] = deadline
            return self._restart_windows[project_id]

    def in_restart_recovery_window(self, project_id: str) -> bool:
        """Return True while ``project_id`` is inside its post-restart recovery window."""
        if not isinstance(project_id, str) or not project_id:
            return False
        now = _monotonic()
        with self._dispatch_state:
            deadline = self._restart_windows.get(project_id)
            if deadline is None:
                return False
            if now < deadline:
                return True
            self._restart_windows.pop(project_id, None)
            return False

    def _credential_path(self, project_id: str, project_root: Path) -> Path:
        return self._root / "credentials" / f"{_digest(project_id + self._binding(project_root))}.json"

    def _authorize_receipt_observation(self, project_id: str, scope: str):
        from .receipt_recovery import authorize_read
        root = self._project(project_id)
        return authorize_read(root, self._credential_path(project_id, root), scope)

    def _recovery_wait_budget(
        self, project_id: str, *, code: str, reason: str = "", operation: str | None = None
    ) -> float:
        """Choose bounded recovery wait budget using the project's restart window.

        - Inside the post-restart recovery window (~60s): wait up to 10s for
          both BACKEND_UNAVAILABLE and RUNTIME_IDENTITY_MISMATCH.
        - Outside the restart window, safe directory reads (team_get and
          agent_list) get a short 3.5s budget, enough for the default 1s + 2s
          probes to revalidate both a transient identity mismatch and an
          unavailable backend before refusing.
        - Outside the restart window:
          * RUNTIME_IDENTITY_MISMATCH is real drift (nobody is restarting), so
            fail fast immediately (0s) and preserve ``recovery`` for upper
            approval-gated restart.
          * BACKEND_UNAVAILABLE with ``runtime_descriptor_missing`` is an
            offline/unstarted project, so fail fast immediately (0s).
          * Other transient BACKEND_UNAVAILABLE errors get a short fast-fail
            budget (<= 2.5s) to absorb brief external restarts without blocking.
        """
        if code not in _RECOVERY_RETRY_ERROR_CODES:
            return 0.0
        if self.in_restart_recovery_window(project_id):
            return max(0.0, min(float(_RECOVERY_WAIT_MAX_SECONDS), 10.0))
        if operation in _SAFE_DIRECTORY_READ_RECOVERY_OPERATIONS:
            return max(
                0.0,
                min(
                    float(_SAFE_DIRECTORY_READ_RECOVERY_WAIT_SECONDS),
                    float(_RECOVERY_WAIT_MAX_SECONDS),
                    10.0,
                ),
            )
        if code == "RUNTIME_IDENTITY_MISMATCH":
            return 0.0
        if reason == "runtime_descriptor_missing":
            return 0.0
        return max(0.0, min(float(_RECOVERY_FAST_FAIL_MAX_SECONDS), float(_RECOVERY_WAIT_MAX_SECONDS), 10.0))

    def _active_recovery_flight(
        self, project_id: str, project_root: Path
    ) -> _RecoveryFlight | None:
        flight = self._recovery_flights.get(project_id)
        if flight is None or flight.done.is_set() or flight.project_root != project_root:
            return None
        return flight

    async def _wait_for_backend_recovery(
        self,
        project_id: str,
        project_root: Path,
        state_path: Path,
        *,
        initial_error: DispatchError,
        initial_reason: str = "",
        budget_seconds: float,
        cancel_checker: Callable[[], Any] | None = None,
        existing_flight: _RecoveryFlight | None = None,
    ) -> bool:
        """Project-level singleflight health wait outside ``_project_locks[project_id]``.

        Never holds the project lock, never mutates credentials or triggers a
        restart, and never touches restart escape-hatch state. Uses only fresh
        lightweight probe clients calling ``diagnostics()``.
        """
        hard_cap = max(0.0, min(float(_RECOVERY_WAIT_MAX_SECONDS), 10.0))
        effective_budget = max(0.0, min(float(budget_seconds), hard_cap))
        if effective_budget <= 0.0 or _is_cancelled(cancel_checker):
            return False

        now = _monotonic()
        caller_deadline = now + effective_budget
        flight = existing_flight if (
            existing_flight is not None
            and not existing_flight.done.is_set()
            and existing_flight.project_root == project_root
        ) else self._active_recovery_flight(project_id, project_root)
        if flight is None:
            flight = _RecoveryFlight(
                project_id=project_id,
                project_root=project_root,
                state_path=state_path,
                initial_error=initial_error,
                initial_reason=initial_reason,
                started_at=now,
                deadline=caller_deadline,
            )
            self._recovery_flights[project_id] = flight
        else:
            flight_cap = flight.started_at + hard_cap
            flight.deadline = max(flight.deadline, min(flight_cap, caller_deadline))

        flight.waiters += 1
        try:
            while not flight.done.is_set():
                if _is_cancelled(cancel_checker):
                    return False
                now = _monotonic()
                if now >= flight.deadline:
                    flight.recovered = False
                    flight.done.set()
                    return False
                if now >= caller_deadline:
                    return False

                if not flight.leader_active:
                    flight.leader_active = True
                    flight.handoff = anyio.Event()
                    try:
                        while not flight.done.is_set():
                            if _is_cancelled(cancel_checker):
                                return False
                            now = _monotonic()
                            if now >= flight.deadline:
                                flight.recovered = False
                                flight.done.set()
                                return False
                            if now >= caller_deadline:
                                return False

                            backoff = _RECOVERY_BACKOFF_SECONDS or (1.0,)
                            delay = max(
                                0.0,
                                float(backoff[min(flight.backoff_index, len(backoff) - 1)]),
                            )
                            remaining_flight = flight.deadline - now
                            if remaining_flight <= 0:
                                flight.recovered = False
                                flight.done.set()
                                return False
                            if delay >= remaining_flight and flight.probe_count > 0:
                                flight.recovered = False
                                flight.done.set()
                                return False
                            if delay >= remaining_flight and flight.probe_count == 0:
                                sleep_for = min(remaining_flight * 0.5, max(0.0, caller_deadline - now))
                            else:
                                sleep_for = min(delay, remaining_flight, max(0.0, caller_deadline - now))

                            if not await _sleep_with_cancel(sleep_for, cancel_checker=cancel_checker):
                                return False
                            flight.backoff_index += 1
                            if flight.done.is_set():
                                return flight.recovered
                            if _is_cancelled(cancel_checker):
                                return False
                            now = _monotonic()
                            if now >= flight.deadline:
                                flight.recovered = False
                                flight.done.set()
                                return False
                            if now >= caller_deadline:
                                return False

                            try:
                                current_root = self._project(project_id, require_available=False)
                            except DispatchError:
                                flight.recovered = False
                                flight.done.set()
                                return False
                            if current_root != project_root:
                                flight.recovered = False
                                flight.done.set()
                                return False

                            probe_budget = min(flight.deadline - now, caller_deadline - now)
                            if probe_budget <= 0:
                                if now >= flight.deadline:
                                    flight.recovered = False
                                    flight.done.set()
                                return False

                            probe_client = self._client_factory(project_root, state_path=state_path)
                            flight.probe_count += 1
                            try:
                                completed, _ = await _await_with_cancel(
                                    probe_client.diagnostics(),
                                    timeout_seconds=probe_budget,
                                    cancel_checker=cancel_checker,
                                )
                            except BackendClientError as exc:
                                probe_code = (
                                    re.sub(r"[^A-Z0-9_]", "_", str(exc.code).upper())[:80]
                                    or "BACKEND_ERROR"
                                )
                                if probe_code in _RECOVERY_RETRY_ERROR_CODES:
                                    continue
                                flight.recovered = False
                                flight.done.set()
                                return False
                            except DispatchError:
                                flight.recovered = False
                                flight.done.set()
                                return False
                            except Exception:  # noqa: BLE001 - unexpected probe failure falls back to original error
                                flight.recovered = False
                                flight.done.set()
                                return False

                            if completed:
                                flight.recovered = True
                                flight.done.set()
                                return True
                            if _is_cancelled(cancel_checker):
                                return False
                            if _monotonic() >= flight.deadline:
                                flight.recovered = False
                                flight.done.set()
                                return False
                            if _monotonic() >= caller_deadline:
                                return False
                    finally:
                        if not flight.done.is_set():
                            flight.leader_active = False
                            flight.handoff.set()
                    return flight.recovered if flight.done.is_set() else False

                remaining_caller = min(caller_deadline - now, flight.deadline - now)
                await _wait_for_either_event(
                    flight.done,
                    flight.handoff,
                    timeout_seconds=remaining_caller,
                    cancel_checker=cancel_checker,
                )
            return flight.recovered
        finally:
            flight.waiters -= 1
            if flight.done.is_set() or flight.waiters <= 0:
                if self._recovery_flights.get(project_id) is flight:
                    self._recovery_flights.pop(project_id, None)

    async def discover(self, project_id: str, *, limit: int = 50) -> dict[str, Any]:
        """Discover using the native eligibility of the authenticated task transport."""
        payload = await self._call(
            project_id,
            lambda client: client.list_agents(limit=limit),
            operation="dispatch.discover",
        )
        context = payload.get("dispatchContext", "external")
        scope = "launcher_local_dispatchable" if context == "launcher_local" else "externally_dispatchable"
        if context == "launcher_local" and payload.get("agents"):
            recent = self._recent_agent_outcomes(project_id)
            payload = {**payload, "agents": [
                {**row, "recentDispatch": recent[row["agentId"]]} if row.get("agentId") in recent else row
                for row in payload["agents"]
            ]}
        return {**payload, "projectId": project_id, "scope": scope, "dispatchContext": context, "catalogComplete": False}

    def _journal_outcomes(self, project_id):
        """Reuse this assistant's existing receipts after task cleanup; never recreate a record."""
        from . import native
        from core.chat.turn_journal import fold_active_events
        from core.web.services.session.journal_bridge import load_session_conversation_events_cached

        agent, session = native._AGENT_ID, native._SESSION_ID
        if not agent or not session:
            return
        try:
            entries = fold_active_events(load_session_conversation_events_cached(
                session, project_root=self._root.parent))
        except (OSError, RuntimeError, ValueError):
            return
        turns = set()
        for entry in entries[-1500:]:
            if entry.event_type == "turn_started" and entry.payload.get("agentId") == agent:
                turns.add(entry.turn_id)
            if entry.event_type != "tool_result" or entry.turn_id not in turns:
                continue
            call = entry.payload.get("toolCall")
            if not isinstance(call, dict) or call.get("name") not in {
                "personal_assistant_action_tool", "personal_assistant_manage_tool"
            }:
                continue
            raw = call.get("result")
            if not isinstance(raw, str) or '"nativeTaskId"' not in raw:
                continue
            try:
                row = json.loads(raw)
            except (ValueError, RecursionError):
                continue
            if (isinstance(row, dict) and row.get("source") == "launcher-assistant"
                    and row.get("projectId") == project_id and isinstance(row.get("agentId"), str)
                    and isinstance(row.get("receipt"), dict) and row.get("nativeTaskId")
                    and row["nativeTaskId"] == row["receipt"].get("taskId")):
                yield row

    def _recent_agent_outcomes(self, project_id: str) -> dict:
        """Only current project receipts, no prompt, session or provider payload."""
        latest = {}
        now = time.time()
        for record in (*self.list_dispatches(project_id), *self._journal_outcomes(project_id)):
            agent = record.get("agentId")
            receipt = record.get("receipt") or {}
            if not agent or receipt.get("status") not in {"failed", "succeeded"}:
                continue
            try:
                finished = datetime.fromisoformat(receipt["completedAt"].replace("Z", "+00:00"))
                if finished.tzinfo is None or not 0 <= now - finished.timestamp() <= 86400:
                    continue
            except (KeyError, AttributeError, TypeError, ValueError, OverflowError, OSError):
                continue
            if agent in latest and latest[agent][0] >= finished:
                continue
            outcome = {"status": receipt["status"], "completedAt": finished.isoformat()}
            error = receipt.get("error")
            if receipt["status"] == "failed" and isinstance(error, dict) and isinstance(error.get("code"), str) and error["code"] in TASK_FAILURE_CODES:
                outcome["code"] = error["code"]
            latest[agent] = (finished, outcome)
        return {agent: result for agent, (_, result) in latest.items()}

    async def available_projects(self, *, offset: int = 0, limit: int = 8, include_agents: bool = False,
                                 expected_revision: int | None = None, include_overview: bool = False) -> dict[str, Any]:
        """List callable projects without starting offline worktrees or tasks."""
        revision = self._registry_revision
        generation = self._registry_gate_generation
        if include_overview:
            limit = min(limit, 4)
        if (offset or expected_revision is not None) and expected_revision != revision:
            raise DispatchError("项目授权列表已变化或续页缺少版本，请从 projects 首页重新查询。", code="PROJECT_REGISTRY_CHANGED")
        registered = self.project_ids()
        project_ids = registered[offset:offset + limit]
        bindings = dict(self._projects)
        available: set[str] = set()
        skipped = {key: {"projectId": key, "code": "PROJECT_CHECK_TIMEOUT",
                         "message": "项目可用性检查超时，本轮已跳过；不要自动重试。"} for key in project_ids}
        limiter = anyio.CapacityLimiter(8)
        allow_retry = can_retry_on_backend_recovery("dispatch.available_projects")
        cancel_checker = _RECOVERY_CANCEL_CHECKER.get()
        any_in_window = any(self.in_restart_recovery_window(key) for key in project_ids)
        discovery_seconds = (
            max(float(_PROJECT_DISCOVERY_SECONDS), min(float(_RECOVERY_WAIT_MAX_SECONDS), 10.0))
            if any_in_window
            else float(_PROJECT_DISCOVERY_SECONDS)
        )
        discovery_deadline = _monotonic() + discovery_seconds

        async def check(key):
            async with limiter:
                try:
                    root = self._project(key)
                    state_path = self._credential_path(key, root)
                    if allow_retry:
                        existing = self._active_recovery_flight(key, root)
                        if existing is not None:
                            budget = min(
                                self._recovery_wait_budget(
                                    key,
                                    code=existing.initial_error.code,
                                    reason=existing.initial_reason,
                                ),
                                max(0.0, discovery_deadline - _monotonic()),
                            )
                            recovered = await self._wait_for_backend_recovery(
                                key,
                                root,
                                state_path,
                                initial_error=existing.initial_error,
                                initial_reason=existing.initial_reason,
                                budget_seconds=budget,
                                cancel_checker=cancel_checker,
                                existing_flight=existing,
                            )
                            if recovered:
                                if self._project(key) == root:
                                    available.add(key)
                                    skipped.pop(key, None)
                                return
                            initial = existing.initial_error
                            skipped[key] = {
                                "projectId": key,
                                "code": initial.code,
                                "message": str(initial),
                                **({"recovery": deepcopy(initial.recovery)} if initial.recovery is not None else {}),
                            }
                            return
                    # Diagnostics only reads identity. Do not rotate the shared
                    # task client or wait for its shielded heartbeat borrowers.
                    client = self._client_factory(root, state_path=state_path)
                    await client.diagnostics()
                except BackendClientError as exc:
                    code = exc.code if exc.code in {*_BACKEND_CODE_MESSAGES, "BACKEND_PROTOCOL_ERROR"} else "BACKEND_ERROR"
                    recovery = _identity_recovery(exc, key)
                    message = _backend_error_message(exc)
                    reason = str(getattr(exc, "reason", "") or "")
                    if allow_retry and code in _RECOVERY_RETRY_ERROR_CODES:
                        budget = min(
                            self._recovery_wait_budget(key, code=code, reason=reason),
                            max(0.0, discovery_deadline - _monotonic()),
                        )
                        if budget > 0.0 and not _is_cancelled(cancel_checker):
                            recovered = await self._wait_for_backend_recovery(
                                key,
                                root,
                                state_path,
                                initial_error=DispatchError(message, code=code, recovery=recovery),
                                initial_reason=reason,
                                budget_seconds=budget,
                                cancel_checker=cancel_checker,
                            )
                            if recovered:
                                try:
                                    if self._project(key) == root:
                                        available.add(key)
                                        skipped.pop(key, None)
                                        return
                                except DispatchError as bind_exc:
                                    skipped[key] = {"projectId": key, "code": bind_exc.code, "message": str(bind_exc)}
                                    return
                    skipped[key] = {"projectId": key, "code": code, "message": message,
                                    **({"recovery": recovery} if recovery is not None else {})}
                except DispatchError as exc:
                    skipped[key] = {"projectId": key, "code": exc.code, "message": str(exc)}
                else:
                    available.add(key)
                    skipped.pop(key, None)

        with anyio.move_on_after(discovery_seconds):
            async with anyio.create_task_group() as tasks:
                for key in project_ids:
                    tasks.start_soon(check, key)
        summaries = {}
        if include_overview:
            from .management_projection import project_overview_for_model

            async def summarize(key):
                try:
                    result = await self.management.platform_overview(
                        key, sections=["inventory", "dispatches", "recent_errors"])
                    summaries[key] = project_overview_for_model(result, key)
                except Exception:
                    # A denied or malformed read cannot erase another project's facts.
                    summaries[key] = {"status": "unavailable"}

            if generation != self._registry_gate_generation:
                raise DispatchError("项目授权已变化，请重新查询。", code="PROJECT_REGISTRY_CHANGED")
            with anyio.move_on_after(_PROJECT_OVERVIEW_SECONDS):
                async with anyio.create_task_group() as tasks:
                    for key in available:
                        tasks.start_soon(summarize, key)
            if generation != self._registry_gate_generation:
                raise DispatchError("项目授权已变化，请重新查询。", code="PROJECT_REGISTRY_CHANGED")
        current = self._admitted_projects()
        for key in tuple(available):
            if current.get(key) != bindings[key]:
                available.remove(key)
                skipped[key] = {"projectId": key, "code": "PROJECT_BINDING_CHANGED",
                                "message": "检查期间项目授权发生变化，本轮已跳过。"}
        reasons = list(dict.fromkeys(row["message"] for row in skipped.values()))
        projects = [{"projectId": key} for key in project_ids if key in available]
        if include_agents and len(registered) == 1 and projects:
            key = projects[0]["projectId"]
            try:
                projects[0]["dispatchCandidates"] = await self.discover(key)
            except DispatchError as exc:
                projects[0]["discoveryError"] = exc.code
            if self._registry_revision != revision or self._admitted_projects().get(key) != bindings[key]:
                raise DispatchError("项目授权已变化，请重新查询。", code="PROJECT_REGISTRY_CHANGED")
        if include_overview:
            for row in projects:
                row["overview"] = summaries.get(row["projectId"], {"status": "timeout"})
        return {"projects": projects,
                "skippedProjects": list(skipped.values()), "total": len(registered), "offset": offset,
                "registryRevision": revision,
                "nextOffset": offset + limit if offset + limit < len(registered) else None,
                "message": f"本页可调用 {len(available)} 个项目，跳过 {len(skipped)} 个。" + " ".join(reasons)}

    async def dispatch(
        self, project_id: str, *, agent_id: str, task: str, dispatch_id: str,
        title: str = "", permission_profile: str = "read_only", source_ref: dict | None = None,
        required_tools: list[str] | None = None,
    ) -> dict[str, Any]:
        """Serialize new admissions with the migration dispatch fence."""
        async with self._dispatch_admission:
            self._check_dispatch_unfenced()
            return await self._dispatch(project_id, agent_id=agent_id, task=task, dispatch_id=dispatch_id,
                                        title=title, permission_profile=permission_profile, source_ref=source_ref,
                                        required_tools=required_tools)

    async def execution_profile(self, project_id: str, *, agent_id: str,
                                permission_profile: str = "read_only", required_tools: list[str] | None = None) -> dict:
        from .task_preflight import RequiredTools

        required = RequiredTools(required_tools=[] if required_tools is None else required_tools).required_tools
        return await self._call(project_id, lambda client: self._execution_profile(
            client, agent_id=agent_id, permission_profile=permission_profile, required_tools=required),
            operation="dispatch.execution_profile")

    @staticmethod
    async def _execution_profile(client, *, agent_id, permission_profile, required_tools):
        from .task_preflight import ExecutionProfile

        query = getattr(client, "execution_profile", None)
        if not callable(query):
            raise DispatchError("执行工具预检暂不可用；保留原请求，不创建执行任务。", code="EXECUTION_PREFLIGHT_UNAVAILABLE")
        value = await query(agent_id=agent_id, permission_profile=permission_profile, required_tools=required_tools)
        try:
            profile = ExecutionProfile.model_validate(value)
            if (profile.agentId != agent_id or profile.permissionProfile != permission_profile
                    or profile.requiredTools != required_tools):
                raise ValueError("Execution profile identity changed")
        except ValueError:
            raise DispatchError("执行工具预检结果无法核实。", code="BACKEND_PROTOCOL_ERROR") from None
        return profile.model_dump()

    @staticmethod
    def _request_digest(project_id: str, *, agent_id: str, task: str, title: str,
                        permission_profile: str, required: list[str]) -> str:
        """Stable idempotency digest, shared by admission and recovery precheck."""
        return _digest(json.dumps({
            "projectId": project_id, "agentId": agent_id, "task": task,
            "title": title, "permissionProfile": permission_profile,
            **({"requiredTools": required} if required else {}),
        }, sort_keys=True, ensure_ascii=False))

    async def _journal_recovery_task(self, *, runtime: dict, dispatch_id: str, project_id: str,
                                     agent_id: str, title: str, permission_profile: str,
                                     required: list[str], expected_digest: Any) -> str | None:
        """Recover one read-only task from the fixed Journal with digest proof.

        The Journal stays the only stored text authority; a candidate is
        adopted only when exactly one distinct recorded task reproduces the
        original request digest. Any read failure or ambiguity stays private
        and falls back to the existing task-needed response.
        """
        from . import native

        if not isinstance(expected_digest, str) or not expected_digest:
            return None
        try:
            candidates = await asyncio.to_thread(
                native.read_dispatch_task_from_journal, runtime, dispatch_id)
        except Exception:  # noqa: BLE001 - unreadable Journal falls back to the task-needed error
            return None
        if not isinstance(candidates, (list, tuple)):
            return None
        matching: list[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            if (not isinstance(candidate, str) or not candidate.strip()
                    or len(candidate) > 64000 or candidate in seen):
                continue
            seen.add(candidate)
            if (self._request_digest(project_id, agent_id=agent_id, task=candidate, title=title,
                    permission_profile=permission_profile, required=required) == expected_digest):
                matching.append(candidate)
        return matching[0] if len(matching) == 1 else None

    async def _dispatch(
        self,
        project_id: str,
        *,
        agent_id: str,
        task: str,
        dispatch_id: str,
        title: str = "",
        permission_profile: str = "read_only",
        source_ref: dict | None = None,
        derived_ref: dict | None = None,
        required_tools: list[str] | None = None,
        retry_record: dict | None = None,
    ) -> dict[str, Any]:
        """Persist the idempotency ref before sending, without storing the prompt.

        A failed/unacknowledged start can be retried only by calling this method
        with the same dispatch ID and original inputs. A known native task is
        never started again, including after transport errors or lease expiry.
        """
        project_root = self._project(project_id)
        from .task_preflight import RequiredTools

        required = RequiredTools(required_tools=[] if required_tools is None else required_tools).required_tools
        self._validate_id(dispatch_id)
        agent_id, task, title = str(agent_id).strip(), str(task).strip(), str(title).strip()
        if not agent_id or len(agent_id) > 200 or not task or len(task) > 64_000 or len(title) > 160:
            raise DispatchError("Invalid bounded dispatch input.", code="INVALID_DISPATCH")
        if permission_profile not in {"read_only", "workspace_write", "full_access"}:
            raise DispatchError("Unsupported permission profile.", code="INVALID_DISPATCH")
        if source_ref is not None:
            # The stored reference is operator provenance only: the task text is
            # assistant-authored and bound by the request digest below, so the
            # span hash no longer has to match the task.
            from pydantic import ValidationError
            from .task_source import SourceReference
            try:
                source_ref = SourceReference.model_validate(source_ref).model_dump()
            except ValidationError:
                raise DispatchError("Invalid native task source reference.", code="INVALID_DISPATCH") from None
        if derived_ref is not None:
            from .delegation import DerivedReference
            try:
                derived_ref = DerivedReference.model_validate(derived_ref).model_dump()
            except ValueError:
                raise DispatchError("Invalid derived source reference.", code="DISPATCH_CONFLICT") from None
            if source_ref is not None or derived_ref["taskHash"] != _digest(task):
                raise DispatchError("Derived source reference changed.", code="DISPATCH_CONFLICT")
        request_digest = self._request_digest(project_id, agent_id=agent_id, task=task, title=title,
            permission_profile=permission_profile, required=required)
        if retry_record and request_digest != retry_record.get("requestDigest"):
            raise DispatchError("恢复请求与原任务不一致。", code="DISPATCH_CONFLICT")
        async with self._dispatch_lock(dispatch_id):
            self._project(project_id)
            # Permanent cleanup leaves only a content-free request fence. Its
            # identity must remain consumed even if the SDK credential ledger
            # is later lost; recreating it could execute the old task twice.
            if (self._root / "deleted" / f"{dispatch_id}.json").exists():
                raise DispatchError("This task was permanently cleaned; use a new dispatch identity for new work.",
                                    code="DISPATCH_ALREADY_CLEANED")
            path = self._path(dispatch_id)
            if path.exists():
                record = self._read(dispatch_id)
                if record.get("retryOf") != (retry_record or {}).get("dispatchId"):
                    raise DispatchError("Dispatch recovery identity changed.", code="DISPATCH_CONFLICT")
                if record.get("requestDigest") != request_digest:
                    raise DispatchError("Dispatch ID already belongs to another request.", code="DISPATCH_CONFLICT")
                if source_ref is not None and record.get("sourceRef") != source_ref:
                    raise DispatchError("Dispatch source reference changed.", code="DISPATCH_CONFLICT")
                if derived_ref is not None and record.get("derivedSourceRef") != derived_ref:
                    raise DispatchError("Derived source reference changed.", code="DISPATCH_CONFLICT")
                if record.get("nativeTaskId"):
                    return self._public(record)
            else:
                record = {
                    "schemaVersion": 1,
                    "dispatchId": dispatch_id,
                    "projectId": project_id,
                    "projectBinding": self._binding(project_root),
                    "agentId": agent_id,
                    "title": title,
                    "clientRequestId": f"launcher-assistant:{dispatch_id}",
                    "requestDigest": request_digest,
                    "nativeTaskId": "",
                    "receipt": None,
                    "lastError": None,
                    "capabilityMinted": False,
                    "createdAt": _now(),
                    "updatedAt": _now(),
                }
                if source_ref is not None:
                    record["sourceRef"] = deepcopy(source_ref)
                    record["requestedPermissionProfile"] = permission_profile
                if retry_record:
                    record["retryOf"] = retry_record["dispatchId"]
                if derived_ref is not None:
                    record["derivedSourceRef"] = deepcopy(derived_ref)
                if required:
                    record["requiredTools"] = required
                self._save(record)
            # A durable credential is persisted before the first POST (client
            # invariant), so a record without a minted capability never reached
            # the backend: resubmitting it is the first submission and creates
            # exactly one task. Once a capability exists, retries must require
            # it so the backend can answer with the original task by idempotency
            # key. Records from before this field exist count as minted-absent
            # (False) but the marking below heals them from the shared ledger.
            require_existing = bool(record.get("capabilityMinted"))

            async def start(client):
                if required:
                    # A durable credential proves an earlier POST may have
                    # reached the native owner, even if the ACK was lost before
                    # capabilityMinted was saved. Recover that original receipt
                    # before consulting changed policy. A generic 404 is not
                    # proof of non-submission (it can also mean degraded state).
                    probe = getattr(client, "task_capability_present", None)
                    if not callable(probe):
                        raise DispatchError("无法核对原派单凭据；保留原编号查询，不重新派单。",
                                            code="ORIGINAL_RECEIPT_UNAVAILABLE")
                    if require_existing or await probe(client_request_id=record["clientRequestId"]):
                        record["capabilityMinted"] = True
                        lookup = getattr(client, "get_task_for_request", None)
                        if not callable(lookup):
                            raise DispatchError("原任务回执暂不可读；保留原编号查询，不重新派单。",
                                                code="ORIGINAL_RECEIPT_UNAVAILABLE")
                        return await lookup(client_request_id=record["clientRequestId"])
                    profile = await self._execution_profile(client, agent_id=agent_id,
                        permission_profile=permission_profile, required_tools=required)
                    if not profile["ready"]:
                        raise DispatchError("所选执行权限缺少必需工具：" + ", ".join(profile["missingTools"])
                            + "。请核对原任务与所需权限，不要自动扩权或换号重派。", code="REQUIRED_TOOLS_UNAVAILABLE")
                return await client.start_task(agent_id=agent_id, task=task, permission_profile=permission_profile,
                    client_request_id=record["clientRequestId"], title=title, require_existing_capability=require_existing)

            return await self._update(
                record,
                self._mark_minted_capability(record, start),
                operation="dispatch.start_task",
            )

    async def dispatch_from_source(self, project_id: str, *, agent_id: str, dispatch_id: str, runtime: dict,
                                   task: str | None = None, task_source: dict | None = None, title: str = "",
                                   required_tools: list[str] | None = None, retry_of: str | None = None) -> dict:
        """Model-only admission; source resolution precedes every record/client effect."""
        async with self._dispatch_admission:
            self._check_dispatch_unfenced()
            return await self._dispatch_from_source(project_id, agent_id=agent_id, dispatch_id=dispatch_id,
                runtime=runtime, task=task, task_source=task_source, title=title, required_tools=required_tools, retry_of=retry_of)

    async def dispatch_write_from_source(self, project_id: str, *, agent_id: str, dispatch_id: str,
                                         runtime: dict, task: str, title: str = "",
                                         required_tools: list[str] | None = None, retry_of: str | None = None) -> dict:
        """Request workspace write for an assistant-authored task after the caller's native policy gate.

        This internal entry point does not grant or decide approval. The caller
        must bind its approval to these exact arguments and route through the
        native manage tool; the target still applies its own permission ceiling.
        """
        if not isinstance(task, str) or not task.strip():
            raise DispatchError("任务文本为空；请自拟明确的写入任务描述。", code="TASK_SOURCE_INVALID")
        async with self._dispatch_admission:
            self._check_dispatch_unfenced()
            return await self._dispatch_from_source(project_id, agent_id=agent_id, dispatch_id=dispatch_id,
                runtime=runtime, task=task.strip(), title=title, permission_profile="workspace_write", required_tools=required_tools, retry_of=retry_of)

    async def _dispatch_from_source(self, project_id: str, *, agent_id: str, dispatch_id: str, runtime: dict,
                                    task: str | None = None, task_source: dict | None = None, title: str = "",
                                    permission_profile: str = "read_only", required_tools: list[str] | None = None,
                                    retry_of: str | None = None) -> dict:
        from .task_source import resolve_task

        self._project(project_id)
        if retry_of:
            if dispatch_id == retry_of:
                raise DispatchError("原派遣编号不可重用。", code="DISPATCH_CONFLICT")
            async with self._dispatch_lock(retry_of):
                original = self._read(retry_of)
                recovery = self._model_recovery(original)
                if (not recovery or original["projectId"] != project_id or original["agentId"] != agent_id
                        or original["requestedPermissionProfile"] != permission_profile
                        or recovery["retryParameters"]["dispatch_id"] != dispatch_id):
                    raise DispatchError("请核对原派遣的模型失败回执。", code="DISPATCH_CONFLICT")
                from .task_preflight import RequiredTools
                required = RequiredTools(required_tools=[] if required_tools is None else required_tools).required_tools
                resolved, reference, hint = await asyncio.to_thread(resolve_task, runtime, task=task, task_source=task_source,
                    source_ref=original["sourceRef"], failed_dispatch=retry_of)
                # Predict the recovery digest before any record or client
                # effect: a span-derived fallback cannot reproduce an
                # assistant-authored task, so a read-only retry may instead
                # recover a unique task recorded in the fixed Journal's tool
                # call arguments; otherwise say why a task is still needed.
                if (self._request_digest(project_id, agent_id=agent_id, task=resolved, title=title,
                        permission_profile=permission_profile, required=required)
                        != original.get("requestDigest")):
                    recovered = None
                    if task is None and permission_profile == "read_only":
                        recovered = await self._journal_recovery_task(
                            runtime=runtime, dispatch_id=retry_of, project_id=project_id, agent_id=agent_id,
                            title=title, permission_profile=permission_profile, required=required,
                            expected_digest=original.get("requestDigest"))
                    if recovered is None:
                        if task is None:
                            raise DispatchError(
                                "原任务全文无法从派遣依据或本会话记录复现；请按 modelRecovery.retryParameters 原样恢复并补回原任务全文 task，"
                                "只读任务拿不到原文就换新编号重新派遣。", code="TASK_SOURCE_RETRY_NEEDS_TASK")
                        raise DispatchError("恢复请求与原任务不一致。", code="DISPATCH_CONFLICT")
                    resolved = recovered
                result = await self._dispatch(project_id, agent_id=agent_id, dispatch_id=dispatch_id, task=resolved,
                    title=title, permission_profile=permission_profile, source_ref=reference,
                    required_tools=required_tools, retry_record=original)
                return {**result, **({"sourceHint": hint} if hint else {})}
        async with self._dispatch_lock(dispatch_id):
            self._project(project_id)
            record = self._read(dispatch_id) if self._path(dispatch_id).exists() else None
            if record is not None and "sourceRef" not in record:
                # Legacy acknowledged raw repeats can only return the known
                # task through the unchanged request digest. Never materialize
                # an unknown legacy request without original source proof.
                if (permission_profile != "read_only" or not record.get("nativeTaskId")
                        or task is None or task_source is not None):
                    raise DispatchError("原请求缺少任务原文引用；请先查询原 dispatch_id 回执，不要重新创建。", code="TASK_SOURCE_UNAVAILABLE")
                resolved, reference, hint = task, None, ""
            else:
                resolved, reference, hint = await asyncio.to_thread(resolve_task, runtime, task=task, task_source=task_source,
                    source_ref=record.get("sourceRef") if record is not None else None,
                    require_recent_operator=permission_profile == "workspace_write")
        result = await self._dispatch(project_id, agent_id=agent_id, dispatch_id=dispatch_id, task=resolved,
            title=title, permission_profile=permission_profile, source_ref=reference, required_tools=required_tools)
        return {**result, **({"sourceHint": hint} if hint else {})}

    async def reconcile(self, dispatch_id: str) -> dict[str, Any]:
        """Renew and read the known native task; never infer or create a new task."""
        async with self._dispatch_lock(dispatch_id):
            record = self._read(dispatch_id)
            unconfirmed = not record.get("nativeTaskId")
            if unconfirmed and record.get("capabilityMinted") is False:
                if record.get("requiredTools"):
                    # The process can die after the SDK persists a capability
                    # but before this record publishes its flag. A receipt
                    # query heals that window from the original SDK ledger.
                    async def credential(client):
                        probe = getattr(client, "task_capability_present", None)
                        return {"present": callable(probe) and bool(await probe(
                            client_request_id=record["clientRequestId"]))}

                    present = await self._call(record["projectId"], credential,
                                               operation="dispatch.reconcile_unconfirmed")
                    if present["present"]:
                        record["capabilityMinted"] = True
                        self._save(record)
                if record.get("capabilityMinted") is not True:
                    # No credential exists for this explicitly unsubmitted
                    # request. Preserve its denial instead of overwriting it
                    # with UNKNOWN_REQUEST. Receipt queries never submit work.
                    return self._public(record)

            existing_receipt = record.get("receipt")
            already_terminal = (
                not unconfirmed
                and isinstance(existing_receipt, dict)
                and existing_receipt.get("status") in TASK_TERMINAL_STATUSES
            )

            async def query(client: Any) -> dict[str, Any]:
                if unconfirmed:
                    found = await _bounded_native_request(client.get_task_for_request(client_request_id=record["clientRequestId"]))
                    task_id = str(found.get("taskId") or "")
                else:
                    task_id = record["nativeTaskId"]
                if not already_terminal:
                    await _bounded_native_request(client.heartbeat_task(task_id=task_id))
                return await _checked_task_receipt(client, task_id)

            try:
                return await self._update(
                    record,
                    query,
                    operation="dispatch.reconcile_read_only" if not unconfirmed else "dispatch.reconcile_unconfirmed",
                )
            except DispatchError as exc:
                if unconfirmed and exc.code in {"TASK_NOT_FOUND", "UNKNOWN_REQUEST"}:
                    # The request might never have reached the backend. Keep
                    # its stable key and denial; only an explicit same-payload
                    # retry can start it. A heartbeat never resubmits a prompt.
                    if exc.code == "UNKNOWN_REQUEST" and "capabilityMinted" not in record:
                        # Self-heal legacy records (pre-capabilityMinted): the
                        # shared ledger holds no credential for this request,
                        # so it was never submitted. Explicitly marking False
                        # is retry-neutral — the retry path already treats
                        # unmarked records as never minted (no
                        # require_existing_capability) — and it stops the
                        # heartbeat/patrol from re-querying the backend every
                        # minute. TASK_NOT_FOUND and minted records keep the
                        # conservative denial: the original failure stands.
                        record["capabilityMinted"] = False
                        record["lastError"] = {
                            "code": "DISPATCH_NOT_SUBMITTED",
                            "message": "This dispatch was never submitted; no native task exists for it. "
                                       "Resend with the same dispatch ID to submit it.",
                        }
                        self._save(record)
                    return self._public(record)
                raise

    async def wait_for_result(self, record: dict, seconds: float) -> dict:
        """Wait within the caller's budget using only the original task receipt."""
        with anyio.move_on_after(seconds):
            while (record.get("receipt") or {}).get("status") not in {
                *TASK_TERMINAL_STATUSES, "awaiting_approval", "stop_unconfirmed",
            }:
                await anyio.sleep(1)
                try:
                    record = await self.reconcile(record["dispatchId"])
                except DispatchError:
                    # The start is already acknowledged. Preserve the last
                    # confirmed receipt so the same task can be queried again.
                    break
        return record

    async def resolve_approval(
        self,
        dispatch_id: str,
        *,
        approval_id: str,
        decision: str,
        expected_revision: str,
        reason: str = "",
    ) -> dict[str, Any]:
        """Forward only an explicit decision; the native owner/revision gates apply."""
        async with self._dispatch_admission:
            self._check_dispatch_unfenced()
            return await self._resolve_approval(dispatch_id, approval_id=approval_id, decision=decision,
                                                expected_revision=expected_revision, reason=reason)

    async def decline_presented_approval(
        self, dispatch_id: str, *, task_id: str, approval_id: str, expected_revision: str,
    ) -> dict[str, Any]:
        """Decline an observed native approval on its original, still-bound task.

        The native projection is only a truncated summary, so this entry point
        deliberately cannot accept an approval on the operator's behalf.
        """
        if not isinstance(expected_revision, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", expected_revision):
            raise DispatchError("Approval revision is unavailable; refresh the approval.", code="APPROVAL_CONFLICT")
        async with self._dispatch_admission:
            self._check_dispatch_unfenced()
            async with self._dispatch_lock(dispatch_id):
                record = self._read(dispatch_id)
                self._require_task(record)
                if record["nativeTaskId"] != task_id:
                    raise DispatchError("Native task changed; refresh the approval.", code="APPROVAL_CONFLICT")

                async def decline(client: Any) -> dict[str, Any]:
                    current = await _checked_task_receipt(client, task_id)
                    pending = current.get("pendingApprovals")
                    matches = [item for item in pending if isinstance(item, dict)
                               and item.get("approvalId") == approval_id] if isinstance(pending, list) else []
                    if (len(matches) != 1 or str(matches[0].get("revision") or "") != expected_revision
                            or not isinstance(matches[0].get("availableDecisions"), list)
                            or "decline" not in matches[0]["availableDecisions"]):
                        raise DispatchError("Approval changed; refresh the approval.", code="APPROVAL_CONFLICT")
                    result = await _bounded_native_request(client.resolve_approval(
                        task_id=task_id, approval_id=approval_id, decision="decline",
                        expected_revision=expected_revision, reason="",
                    ))
                    if (not isinstance(result, dict) or result.get("taskId") != task_id
                            or result.get("approvalId") != approval_id or result.get("decision") != "decline"):
                        raise DispatchError("Approval result is unconfirmed; refresh the task.", code="APPROVAL_UNCONFIRMED")
                    return await _checked_task_receipt(client, task_id)

                return await self._update(record, decline, operation="dispatch.decline_approval")

    async def preview_bound_approval(self, dispatch_id: str, *, task_id: str, approval_id: str) -> dict[str, Any]:
        async with self._dispatch_lock(dispatch_id):
            record = self._read(dispatch_id)
            self._require_task(record)
            if record["nativeTaskId"] != task_id:
                raise DispatchError("Native task changed.", code="APPROVAL_CONFLICT")
            async def preview(client: Any) -> dict[str, Any]:
                result = await _bounded_native_request(client.preview_bound_approval(task_id=task_id, approval_id=approval_id))
                if (not isinstance(result, dict) or result.get("taskId") != task_id
                        or result.get("requestId") != approval_id or result.get("agentId") != record.get("agentId")
                        or not re.fullmatch(r"[0-9a-f]{64}", str(result.get("revision") or ""))):
                    raise DispatchError("Approval preview identity changed.", code="APPROVAL_CONFLICT")
                return result
            # Do not persist complete arguments in dispatch receipts.
            return await self._call(record["projectId"], preview, operation="dispatch.preview_approval")

    async def decide_bound_approval(self, dispatch_id: str, *, task_id: str, approval_id: str,
                                    revision: str, decision: str) -> dict[str, Any]:
        if decision not in {"accept", "decline"} or not re.fullmatch(r"[0-9a-f]{64}", revision):
            raise DispatchError("Approval decision is invalid.", code="APPROVAL_CONFLICT")
        async with self._dispatch_admission:
            self._check_dispatch_unfenced()
            async with self._dispatch_lock(dispatch_id):
                record = self._read(dispatch_id)
                self._require_task(record)
                if record["nativeTaskId"] != task_id:
                    raise DispatchError("Native task changed.", code="APPROVAL_CONFLICT")
                async def decide(client: Any) -> dict[str, Any]:
                    result = await _bounded_native_request(client.resolve_bound_approval(
                        task_id=task_id, approval_id=approval_id, decision=decision, expected_revision=revision))
                    if (not isinstance(result, dict) or result.get("status") != "ok" or result.get("taskId") != task_id
                            or result.get("approvalId") != approval_id or result.get("decision") != decision):
                        raise DispatchError("Approval outcome is unconfirmed.", code="APPROVAL_UNCONFIRMED")
                    return {"dispatchId": dispatch_id, "taskId": task_id, "approvalId": approval_id, "revision": revision, "decision": decision}
                return await self._call(record["projectId"], decide, operation="dispatch.decide_approval")

    async def _resolve_approval(
        self, dispatch_id: str, *, approval_id: str, decision: str, expected_revision: str, reason: str,
    ) -> dict[str, Any]:
        async with self._dispatch_lock(dispatch_id):
            record = self._read(dispatch_id)
            self._require_task(record)

            async def resolve(client: Any) -> dict[str, Any]:
                await client.resolve_approval(
                    task_id=record["nativeTaskId"], approval_id=approval_id,
                    decision=decision, expected_revision=expected_revision, reason=reason,
                )
                return await client.get_task(task_id=record["nativeTaskId"])

            return await self._update(record, resolve, operation="dispatch.resolve_approval")

    async def cancel(self, dispatch_id: str, *, project_id: str | None = None,
                     expected_task_id: str | None = None) -> dict[str, Any]:
        """Explicitly request native cancellation and retain stop-unconfirmed state."""
        async with self._dispatch_admission:
            self._check_dispatch_unfenced()
            return await self._cancel(dispatch_id, project_id=project_id, expected_task_id=expected_task_id)

    async def _cancel(self, dispatch_id: str, *, project_id: str | None = None,
                      expected_task_id: str | None = None) -> dict[str, Any]:
        async with self._dispatch_lock(dispatch_id):
            record = self._read(dispatch_id)
            self._require_task(record)
            if (project_id is not None and record.get("projectId") != project_id
                or expected_task_id is not None and record.get("nativeTaskId") != expected_task_id):
                raise DispatchError("Native task binding changed; refresh its original receipt.", code="DISPATCH_CONFLICT")
            return await self._update(
                record,
                lambda client: client.cancel_task(task_id=record["nativeTaskId"]),
                operation="dispatch.cancel",
            )

    async def dismiss_corrupt(self, dispatch_id: str, *, confirmed: bool, reason: str = "") -> dict[str, Any]:
        """Archive an unreadable or shape-invalid record after explicit confirmation.

        This is the recovery exit for rows that list_dispatches retains as
        ``stateInvalid``: stop/cancel/renew/reap can never act on them, so the
        only bounded way out is moving the original bytes into
        ``records-corrupt`` with an audit file. The audit is persisted before
        the atomic rename, so the original content always survives both
        intermediate failures. Readable references — including binding-drifted
        ones that lists merely hide — are refused; this exit never deletes a
        live dispatch reference.
        """
        if confirmed is not True:
            raise DispatchError("Dismissal requires explicit confirmation.", code="DISMISS_CONFIRMATION_REQUIRED")
        reason = reason if isinstance(reason, str) else ""
        async with self._dispatch_admission:
            self._check_dispatch_unfenced()
            async with self._dispatch_lock(dispatch_id):
                path = self._path(dispatch_id)
                try:
                    self._read(dispatch_id, require_authorized=False)
                except DispatchError as exc:
                    if exc.code == "DISPATCH_NOT_FOUND":
                        raise
                    if exc.code not in _CORRUPT_DISMISS_CODES:
                        # A readable reference is a real dispatch record even
                        # when its binding drifted; it is hidden, not broken.
                        raise DispatchError("Only unreadable or shape-invalid records can be dismissed.",
                                            code="DISPATCH_DISMISS_REFUSED") from None
                    invalid_code = exc.code
                else:
                    raise DispatchError("Only unreadable or shape-invalid records can be dismissed.",
                                        code="DISPATCH_DISMISS_REFUSED")
                corrupt_dir = self._root / "records-corrupt"
                corrupt_dir.mkdir(parents=True, exist_ok=True)
                archive = corrupt_dir / f"{dispatch_id}.json"
                suffix = 1
                while archive.exists():
                    archive = corrupt_dir / f"{dispatch_id}.{suffix}.json"
                    suffix += 1
                size, digest = 0, None
                try:
                    raw = _read_dispatch_metadata(path, _CORRUPT_ARCHIVE_READ_LIMIT)
                    size = len(raw)
                    digest = hashlib.sha256(raw).hexdigest()
                except (OSError, ValueError, RecursionError):
                    try:
                        size = path.lstat().st_size
                    except OSError:
                        size = 0
                stamp = _now()
                audit_name = archive.stem + ".dismiss-audit.json"
                audit = {
                    "schemaVersion": 1,
                    "kind": "dispatch_corrupt_dismissal",
                    "dispatchId": dispatch_id,
                    "originalPath": f"records/{path.name}",
                    "archivePath": f"records-corrupt/{archive.name}",
                    "reason": reason[:300],
                    "dismissedAt": stamp,
                    "invalidCode": invalid_code,
                    "sizeBytes": size,
                    "contentDigest": digest,
                    "lockSidecarPresent": path.with_name(path.name + ".lock").exists(),
                }
                # Forensic copy first; the rename below is atomic on one volume,
                # so the damaged content is never absent from both directories.
                atomic_write_json(corrupt_dir / audit_name, audit, sort_keys=True, indent=2)
                try:
                    os.replace(path, archive)
                except OSError:
                    raise DispatchError("Dispatch reference could not be archived; it is left in place.",
                                        code="DISPATCH_DISMISS_FAILED") from None
                lock_removed = False
                sidecar = path.with_name(path.name + ".lock")
                for _attempt in range(3):
                    try:
                        sidecar.unlink()
                        lock_removed = True
                        break
                    except FileNotFoundError:
                        lock_removed = not audit["lockSidecarPresent"]
                        break
                    except OSError:
                        continue
                return {"dispatchId": dispatch_id, "dismissed": True, "invalidCode": invalid_code,
                        "archivePath": audit["archivePath"], "auditPath": f"records-corrupt/{audit_name}",
                        "lockSidecarRemoved": lock_removed}

    async def heartbeat(self) -> list[dict[str, Any]]:
        """Renew active refs and read receipts; one failed dispatch does not stop peers.

        Native heartbeat swallows individual renewal failures. Reading each task
        afterwards provides an observed receipt/error rather than claiming that
        a transport attempt acknowledged a renewal. Scheduling belongs to host.
        """
        rows = self.list_dispatches()
        invalid = [row for row in rows if row.get("stateInvalid")]
        ids = [row["dispatchId"] for row in rows if not row.get("stateInvalid")
               and (row.get("receipt") or {}).get("status") not in TASK_TERMINAL_STATUSES]
        return sorted([*invalid, *(await self._refresh_batch(ids, include_terminal=False))],
                      key=lambda item: item["dispatchId"])

    async def _refresh_batch(self, ids: list[str], *, include_terminal: bool,
                             terminal_registry_generation: int | None = None) -> list[dict[str, Any]]:
        """Use one authenticated SDK per project and renew its tasks concurrently.

        The SDK serializes its shared credential writes internally. Holding the
        project lock excludes other SDK instances that could overwrite that
        credential snapshot; record locks protect each persisted receipt.
        """
        groups: dict[str, list[str]] = {}
        results: list[dict[str, Any]] = []
        for dispatch_id in ids:
            try:
                record = self._read(dispatch_id)
                groups.setdefault(record["projectId"], []).append(dispatch_id)
            except DispatchError as exc:
                # Corrupt/shape/binding failures stay distinguishable; only a
                # non-adapter exception remains unknown.
                results.append({"dispatchId": dispatch_id, "lastError": {"code": exc.code}})
            except Exception:
                results.append({"dispatchId": dispatch_id, "lastError": {"code": "DISPATCH_STATE_UNKNOWN"}})

        async def project_batch(project_id: str, project_ids: list[str]) -> None:
            locks: list[anyio.Lock] = []
            records: list[dict[str, Any]] = []
            try:
                for dispatch_id in sorted(project_ids):
                    lock = self._dispatch_lock(dispatch_id)
                    await lock.acquire()
                    locks.append(lock)
                    try:
                        row = self._read(dispatch_id)
                        if row.get("projectId") != project_id:
                            raise DispatchError("Project binding changed.", code="PROJECT_BINDING_CHANGED")
                        receipt = row.get("receipt")
                        if (row.get("clientRequestId") != f"launcher-assistant:{dispatch_id}"
                                or not isinstance(row.get("nativeTaskId"), str)
                                or receipt is not None and not isinstance(receipt, dict)
                                or isinstance(receipt, dict) and receipt.get("taskId") != row.get("nativeTaskId")
                                or row.get("lastError") is not None and not isinstance(row.get("lastError"), dict)):
                            raise DispatchError("Invalid native task state.", code="DISPATCH_STATE_INVALID")
                        if not row.get("nativeTaskId") and row.get("capabilityMinted") is False:
                            # Explicitly never submitted: no capability was ever
                            # minted, so the backend cannot know this request.
                            # Skip it without any backend traffic (including the
                            # shared diagnostics gate) and keep the original
                            # failure; only an explicit same-payload retry can
                            # start it. A heartbeat never resubmits a prompt.
                            # Records without the field keep the legacy query.
                            results.append(self._public(row))
                        else:
                            records.append(row)
                    except DispatchError as exc:
                        results.append({"dispatchId": dispatch_id, "lastError": {"code": exc.code}})
                    except Exception:
                        results.append({"dispatchId": dispatch_id, "lastError": {"code": "DISPATCH_STATE_UNKNOWN"}})

                async def run(client: Any) -> dict[str, Any]:
                    outcomes: dict[str, dict[str, Any]] = {}
                    first_done = anyio.Event()
                    attempted = 0

                    async def attempt(record: dict[str, Any]) -> None:
                        try:
                            task_id = record.get("nativeTaskId") or ""
                            if terminal_registry_generation is not None:
                                # Patrol's recheck is a new read admission, not
                                # a lease renewal. Diagnose first, then fence
                                # each read against suspend/rebind. No await is
                                # performed while holding the registry lock.
                                receipt = record.get("receipt")
                                if (not task_id or not isinstance(receipt, dict)
                                        or receipt.get("status") not in TASK_TERMINAL_STATUSES):
                                    raise DispatchError("Terminal task changed.", code="DISPATCH_STATE_INVALID")
                                with self._dispatch_state:
                                    self._project(project_id)
                                    if self._registry_gate_generation != terminal_registry_generation:
                                        raise DispatchError("Project registry changed.", code="PROJECT_REGISTRY_RECONCILE_REQUIRED")
                                payload = await _checked_task_receipt(client, task_id)
                                record["receipt"] = _extract_receipt(payload)
                                record["lastError"] = None
                                self._save(record)
                                outcomes[record["dispatchId"]] = self._public(record)
                                return
                            if not task_id:
                                request_id = record.get("clientRequestId")
                                if not isinstance(request_id, str) or not request_id:
                                    raise DispatchError("Missing native request identity.", code="DISPATCH_STATE_INVALID")
                                found = await _bounded_native_request(client.get_task_for_request(client_request_id=request_id))
                                task_id = str(found.get("taskId") or "")
                            receipt = record.get("receipt")
                            terminal = isinstance(receipt, dict) and receipt.get("status") in TASK_TERMINAL_STATUSES
                            if not terminal:
                                await _bounded_native_request(client.heartbeat_task(task_id=task_id))
                            if terminal and not include_terminal:
                                outcomes[record["dispatchId"]] = self._public(record)
                                return
                            payload = await _checked_task_receipt(client, task_id)
                            record["nativeTaskId"] = task_id
                            record["receipt"] = _extract_receipt(payload)
                            record["lastError"] = None
                            self._save(record)
                            try:
                                outcomes[record["dispatchId"]] = self._public(record)
                            except Exception:
                                outcomes[record["dispatchId"]] = {
                                    "dispatchId": record["dispatchId"], "lastError": record["lastError"]}
                        except Exception as exc:
                            code = (exc.code if isinstance(exc, (DispatchError, BackendClientError))
                                    else "DISPATCH_STATE_UNKNOWN")
                            code = re.sub(r"[^A-Z0-9_]", "_", str(code).upper())[:80]
                            if (code == "UNKNOWN_REQUEST" and not record.get("nativeTaskId")
                                    and "capabilityMinted" not in record):
                                # Self-heal legacy records (pre-capabilityMinted):
                                # the request lookup proved no durable credential
                                # exists, so this dispatch was never submitted.
                                # Explicitly marking False is retry-neutral — the
                                # retry path already treats unmarked records as
                                # never minted — and it stops the patrol from
                                # re-querying the backend every minute while the
                                # original failure would have been overwritten
                                # with UNKNOWN_REQUEST. TASK_NOT_FOUND and minted
                                # records keep the observed denial as before.
                                record["capabilityMinted"] = False
                                record["lastError"] = {
                                    "code": "DISPATCH_NOT_SUBMITTED",
                                    "message": "This dispatch was never submitted; no native task exists for it. "
                                               "Resend with the same dispatch ID to submit it.",
                                }
                            else:
                                record["lastError"] = {"code": code, "message": "Native task observation failed."}
                            try:
                                self._save(record)
                            except OSError:
                                pass
                            try:
                                outcomes[record["dispatchId"]] = self._public(record)
                            except Exception:
                                outcomes[record["dispatchId"]] = {
                                    "dispatchId": record["dispatchId"], "lastError": record["lastError"]}

                    async def refresh(record: dict[str, Any]) -> None:
                        nonlocal attempted
                        await attempt(record)
                        attempted += 1
                        if attempted == len(records):
                            first_done.set()
                        # One slow task must not stop healthy peers renewing
                        # while the shared project client remains in use.
                        while not first_done.is_set():
                            receipt = record.get("receipt")
                            if (not record.get("nativeTaskId") or
                                    isinstance(receipt, dict) and receipt.get("status") in TASK_TERMINAL_STATUSES):
                                await first_done.wait()
                                break
                            with anyio.move_on_after(_DRAIN_HEARTBEAT_INTERVAL):
                                await first_done.wait()
                            if not first_done.is_set():
                                await attempt(record)

                    async with anyio.create_task_group() as group:
                        for record in records:
                            group.start_soon(refresh, record)
                    results.extend(outcomes.values())
                    return {}

                if records:
                    try:
                        await self._call(project_id, run, operation="dispatch.refresh_batch")
                    except Exception as exc:
                        code = exc.code if isinstance(exc, DispatchError) else "BACKEND_UNAVAILABLE"
                        for row in records:
                            try:
                                public = self._public(row)
                            except Exception:
                                public = {"dispatchId": row["dispatchId"]}
                            public["lastError"] = {"code": code, "message": "Native task observation failed."}
                            results.append(public)
            finally:
                for lock in reversed(locks):
                    lock.release()

        async with anyio.create_task_group() as group:
            for project_id, project_ids in groups.items():
                group.start_soon(project_batch, project_id, project_ids)
        return results

    def managed_source_turns(self, agent_id: str, session_id: str) -> frozenset[tuple[str, str]]:
        """Fence prompt replay once this exact source has a durable dispatch reference."""
        from .task_source import SourceReference

        turns = set()
        for path in (self._root / "records").glob("*.json"):
            try:
                record = self._read(path.stem, require_authorized=False)
                source = SourceReference.model_validate(record.get("sourceRef"))
            except (DispatchError, ValueError):
                continue
            if (record.get("clientRequestId") == f"launcher-assistant:{path.stem}"
                    and (source.agentId, source.sessionId) == (agent_id, session_id)):
                # The reference is reserved before POST. Even without an ACK,
                # the task observer can look it up using the original identity.
                turns.add((session_id, source.turnId))
        return frozenset(turns)

    def list_dispatches(self, project_id: str | None = None) -> list[dict[str, Any]]:
        """Return reference snapshots, never credentials or stored task prompts."""
        if project_id is not None:
            self._project(project_id, require_available=False)
        records = []
        for path in sorted((self._root / "records").glob("*.json")):
            try:
                record = self._read(path.stem, require_authorized=False)
                if record.get("receipt") is not None and not isinstance(record["receipt"], dict):
                    raise DispatchError("Dispatch receipt is invalid.", code="DISPATCH_STATE_SHAPE_INVALID")
            except DispatchError as exc:
                if exc.code == "DISPATCH_NOT_FOUND":
                    continue  # raced with an archive or cleanup; nothing to retain
                # Preserve the original file. One broken reference must not
                # prevent healthy tasks from renewing their finite leases.
                # dismiss_corrupt archives the row after explicit confirmation.
                ref = path.stem if _DISPATCH_ID.fullmatch(path.stem) else "invalid-" + _digest(path.name)[:12]
                records.append({"dispatchId": ref, "projectId": "", "nativeTaskId": "", "receipt": None,
                    "stateInvalid": True, "lastError": {"code": exc.code,
                    "message": "Dispatch reference is unreadable; confirm dismissal to archive it for forensics."}})
                continue
            registered = self._projects.get(str(record.get("projectId") or ""))
            if registered is None or record.get("projectBinding") != self._binding(registered):
                continue
            if project_id is None or record["projectId"] == project_id:
                records.append(self._public(record))
        return records

    async def _call_once(
        self,
        project_id: str,
        project_root: Path,
        state_path: Path,
        action: Callable[[Any], Awaitable[dict[str, Any]]],
        *,
        check_pending_recovery: bool = False,
        allow_join_flight: bool = False,
        join_operation: str | None = None,
        allow_revision_drift: bool = False,
    ) -> tuple[Any, DispatchError | None, str, str, bool, _RecoveryFlight | None]:
        """Run one locked backend call and always release ``_project_locks[project_id]`` on exit."""
        async with self._project_locks.setdefault(project_id, anyio.Lock()):
            if self._project(project_id) != project_root:
                raise DispatchError("Project binding changed before admission.", code="PROJECT_BINDING_CHANGED")
            if allow_join_flight:
                active_flight = self._active_recovery_flight(project_id, project_root)
                if active_flight is not None and self._recovery_wait_budget(
                    project_id,
                    code=active_flight.initial_error.code,
                    reason=active_flight.initial_reason,
                    operation=join_operation,
                ) > 0.0:
                    return _JOIN_RECOVERY_FLIGHT, None, "", "", False, active_flight
            # Reconstructing re-reads the native credential ledger and Launcher
            # descriptor, including changed token/URL/revision after a restart.
            # No MCP lifecycle or shutdown is entered when this object expires.
            # ``None`` only if the factory itself raised; the timeout reconcile
            # branch below must never see an unbound name.
            client: Any = None
            has_pending_recovery = False
            client = self._client_factory(project_root, state_path=state_path)
            if check_pending_recovery:
                has_pending_recovery = _has_pending_management_recovery(client, state_path)
            try:
                if allow_revision_drift and _accepts_allow_revision_drift(client.diagnostics):
                    await _bounded_native_request(client.diagnostics(allow_revision_drift=True))
                else:
                    await _bounded_native_request(client.diagnostics())
                if self._project(project_id, require_available=False) != project_root:
                    raise DispatchError("Project binding changed before admission.", code="PROJECT_BINDING_CHANGED")
                if (
                    allow_revision_drift
                    and isinstance(client, ManagedAgentBackendClient)
                    and not client._verified
                ):
                    # A drift-tolerated patrol read must never evict or replace
                    # the verified active client slot used for lease renewals.
                    return await action(client), None, "", "", has_pending_recovery, None
                previous = self._active_project_clients.get(project_id)
                if previous is not None:
                    # The verifier was constructed before the previous client
                    # stopped renewing. Drain its SDK writes, then reload the
                    # atomic credential snapshot before the new client acts.
                    previous.closing = True
                    with anyio.CancelScope(shield=True):
                        if previous.borrowers:
                            await previous.drained.wait()
                        if isinstance(client, ManagedAgentBackendClient):
                            async with client._state_lock:
                                client._state = client._load_state()
                    if self._active_project_clients.get(project_id) is previous:
                        self._active_project_clients.pop(project_id, None)
                    if check_pending_recovery and not has_pending_recovery:
                        has_pending_recovery = _has_pending_management_recovery(client, state_path)
                # Only the verified native connector provisions the project. Drift
                # reads return above, before any credential mutation.
                from .local_project_client import LocalAssistantBackendClient
                if isinstance(client, LocalAssistantBackendClient):
                    await client.initialize_project_access()
                slot = _ActiveProjectClient(client) if isinstance(client, ManagedAgentBackendClient) else None
                if slot is not None:
                    self._active_project_clients[project_id] = slot
                try:
                    return await action(client), None, "", "", has_pending_recovery, None
                finally:
                    if slot is not None:
                        # Stop new borrows before waiting. Otherwise staggered
                        # renewals can keep the count above zero indefinitely.
                        slot.closing = True
                        try:
                            with anyio.CancelScope(shield=True):
                                if slot.borrowers:
                                    await slot.drained.wait()
                        finally:
                            # Retain the verified cache for the next diagnostics
                            # window, unless another generation replaced it.
                            if self._active_project_clients.get(project_id) is slot:
                                slot.closing = False
            except BackendClientError as exc:
                if check_pending_recovery and not has_pending_recovery:
                    has_pending_recovery = _has_pending_management_recovery(client, state_path)
                code = re.sub(r"[^A-Z0-9_]", "_", str(exc.code).upper())[:80] or "BACKEND_ERROR"
                if code == "BACKEND_TIMEOUT" and client is not None:
                    receipt = await self._reconcile_after_timeout(client, exc)
                    if receipt is not None:
                        return receipt, None, "", "", has_pending_recovery, None
                dispatch_error = DispatchError(
                    _backend_error_message(exc),
                    code=code,
                    recovery=_identity_recovery(exc, project_id),
                )
                return None, dispatch_error, code, str(getattr(exc, "reason", "") or ""), has_pending_recovery, None

    async def _call(
        self,
        project_id: str,
        action: Callable[[Any], Awaitable[dict[str, Any]]],
        *,
        retry_on_backend_recovery: bool = False,
        operation: str | None = None,
        cancel_checker: Callable[[], Any] | None = None,
        allow_revision_drift: bool = False,
    ) -> dict[str, Any]:
        project_root = self._project(project_id)
        state_path = self._credential_path(project_id, project_root)
        # Centralized read-only allowlist is the sole authority whenever an
        # operation name is supplied; direct callers default to False.
        allow_retry = (
            can_retry_on_backend_recovery(operation)
            if operation is not None
            else bool(retry_on_backend_recovery)
        )
        effective_allow_drift = (
            bool(allow_revision_drift) and operation == "management.runtime.patrol_read"
        )
        check_pending_recovery = operation == "management.authorization_status_read_only"
        effective_cancel = (
            cancel_checker if cancel_checker is not None else _RECOVERY_CANCEL_CHECKER.get()
        )
        can_pre_join = allow_retry and not check_pending_recovery

        async def _join_and_retry(existing: _RecoveryFlight) -> dict[str, Any]:
            if existing.done.is_set():
                recovered = existing.recovered
            else:
                budget = self._recovery_wait_budget(
                    project_id,
                    code=existing.initial_error.code,
                    reason=existing.initial_reason,
                    operation=operation,
                )
                recovered = await self._wait_for_backend_recovery(
                    project_id,
                    project_root,
                    state_path,
                    initial_error=existing.initial_error,
                    initial_reason=existing.initial_reason,
                    budget_seconds=budget,
                    cancel_checker=effective_cancel,
                    existing_flight=existing,
                )
            if not recovered:
                raise DispatchError(
                    str(existing.initial_error),
                    code=existing.initial_error.code,
                    recovery=deepcopy(existing.initial_error.recovery),
                )
            retry_result, retry_error, _, _, _, _ = await self._call_once(
                project_id,
                project_root,
                state_path,
                action,
                check_pending_recovery=False,
                allow_join_flight=False,
                allow_revision_drift=effective_allow_drift,
            )
            if retry_error is not None:
                raise retry_error
            return retry_result

        if can_pre_join:
            existing = self._active_recovery_flight(project_id, project_root)
            if existing is not None and self._recovery_wait_budget(
                project_id,
                code=existing.initial_error.code,
                reason=existing.initial_reason,
                operation=operation,
            ) > 0.0:
                return await _join_and_retry(existing)

        result, initial_error, code, reason, has_pending_recovery, joined_flight = await self._call_once(
            project_id,
            project_root,
            state_path,
            action,
            check_pending_recovery=check_pending_recovery,
            allow_join_flight=can_pre_join,
            join_operation=operation,
            allow_revision_drift=effective_allow_drift,
        )
        if result is _JOIN_RECOVERY_FLIGHT and joined_flight is not None:
            return await _join_and_retry(joined_flight)
        if initial_error is None:
            return result

        if (
            not allow_retry
            or has_pending_recovery
            or code not in _RECOVERY_RETRY_ERROR_CODES
        ):
            raise initial_error

        budget = self._recovery_wait_budget(
            project_id, code=code, reason=reason, operation=operation
        )
        if budget <= 0.0 or _is_cancelled(effective_cancel):
            raise initial_error

        recovered = await self._wait_for_backend_recovery(
            project_id,
            project_root,
            state_path,
            initial_error=initial_error,
            initial_reason=reason,
            budget_seconds=budget,
            cancel_checker=effective_cancel,
        )
        if not recovered:
            raise initial_error

        retry_result, retry_error, _, _, _, _ = await self._call_once(
            project_id,
            project_root,
            state_path,
            action,
            check_pending_recovery=False,
            allow_join_flight=False,
            allow_revision_drift=effective_allow_drift,
        )
        if retry_error is not None:
            raise retry_error
        return retry_result

    @staticmethod
    async def _reconcile_after_timeout(client: Any, exc: BackendClientError) -> dict[str, Any] | None:
        """Read-only receipt check after an ambiguous management write timeout.

        The POST carried a request_id and may have been executed server-side.
        Never replay or re-issue the write here: only an authenticated receipt
        proves the outcome. A completed receipt is returned (with
        ``reconciledAfterTimeout``) as the action's success result; missing,
        unknown, or unreadable receipts keep the original BACKEND_TIMEOUT
        failure so the PA retries the receipt query, not the approval.
        """
        action = str(getattr(exc, "management_action", "") or "")
        request_id = str(getattr(exc, "management_request_id", "") or "")
        if not action or not request_id:
            return None
        try:
            receipt = await client.management_receipt(action=action, request_id=request_id)
        except BackendClientError:
            return None
        if not isinstance(receipt, dict) or receipt.get("status") != "completed":
            return None
        return {**receipt, "reconciledAfterTimeout": True}

    @staticmethod
    def _mark_minted_capability(
        record: dict[str, Any], action: Callable[[Any], Awaitable[dict[str, Any]]],
    ) -> Callable[[Any], Awaitable[dict[str, Any]]]:
        """Flag the record once its request holds a durable native credential.

        Clients persist a capability before the first idempotent POST, so a
        present capability after ``start_task`` — on success or on failure —
        proves the request may exist server-side and every later retry must
        require that credential. ``_update`` saves the record on both paths,
        so the flag persists with this very attempt. A failed presence probe
        never masks the submit outcome; the next attempt re-derives the flag
        from the same shared ledger.
        """
        request_id = record.get("clientRequestId")

        async def mark_if_minted(client: Any) -> None:
            # Never raises and never returns a value: the submit outcome and
            # the next attempt's own probe stay authoritative for this flag.
            probe = getattr(client, "task_capability_present", None)
            if probe is None or not isinstance(request_id, str) or not request_id:
                return
            try:
                present = bool(await probe(client_request_id=request_id))
            except Exception:
                return
            if present:
                record["capabilityMinted"] = True

        async def submit(client: Any) -> dict[str, Any]:
            # No ``return`` inside ``finally``: a bare return there would
            # discard the action's payload or mask its exception.
            try:
                return await action(client)
            finally:
                await mark_if_minted(client)

        return submit

    async def _update(
        self,
        record: dict[str, Any],
        action: Callable[[Any], Awaitable[dict[str, Any]]],
        *,
        operation: str | None = None,
    ) -> dict[str, Any]:
        try:
            payload = await self._call(record["projectId"], action, operation=operation)
            task_id = str(payload.get("taskId") or "")
            if not task_id or (record.get("nativeTaskId") and task_id != record["nativeTaskId"]):
                raise DispatchError("Invalid native task reference.", code="BACKEND_PROTOCOL_ERROR")
        except DispatchError as exc:
            record["lastError"] = {"code": exc.code, "message": str(exc)}
            self._save(record)
            raise
        record["nativeTaskId"] = task_id
        record["receipt"] = _extract_receipt(payload)
        record["lastError"] = None
        self._save(record)
        return self._public(record)

    def _project(self, project_id: str, *, require_available: bool = True) -> Path:
        projects = self._admitted_projects() if require_available else self._projects
        path = projects.get(project_id)
        if path is None:
            raise DispatchError("Project is not in the host-authorized registry.", code="PROJECT_NOT_AUTHORIZED")
        return path

    @staticmethod
    def _binding(project_root: Path) -> str:
        return _digest(str(project_root).casefold())

    @staticmethod
    def _validate_id(dispatch_id: str) -> None:
        if not isinstance(dispatch_id, str) or not _DISPATCH_ID.fullmatch(dispatch_id):
            raise DispatchError("Invalid dispatch ID.", code="INVALID_DISPATCH")

    def _path(self, dispatch_id: str) -> Path:
        self._validate_id(dispatch_id)
        return self._root / "records" / f"{dispatch_id}.json"

    def _dispatch_lock(self, dispatch_id: str) -> anyio.Lock:
        self._validate_id(dispatch_id)
        return self._dispatch_locks.setdefault(dispatch_id, anyio.Lock())

    def _read(self, dispatch_id: str, *, require_authorized: bool = True) -> dict[str, Any]:
        path = self._path(dispatch_id)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise DispatchError("Dispatch reference was not found.", code="DISPATCH_NOT_FOUND") from None
        # Unreadable bytes or unparseable content: the file itself is damaged.
        # A readable file with the wrong identity/schema is a shape defect.
        # The two stay distinguishable across lists, refresh and operations,
        # and both are dismissible (see dismiss_corrupt).
        except (OSError, ValueError, RecursionError):
            raise DispatchError("Dispatch reference is unreadable; refusing to recreate it.", code="DISPATCH_STATE_CORRUPT") from None
        if not isinstance(record, dict):
            raise DispatchError("Dispatch reference is not an object; refusing to recreate it.", code="DISPATCH_STATE_SHAPE_INVALID")
        if record.get("schemaVersion") != 1 or record.get("dispatchId") != dispatch_id:
            raise DispatchError("Dispatch reference shape is invalid; refusing to recreate it.", code="DISPATCH_STATE_SHAPE_INVALID")
        if require_authorized:
            project_root = self._project(str(record.get("projectId") or ""))
            if record.get("projectBinding") != self._binding(project_root):
                raise DispatchError("Project registry binding changed; native references were retained.", code="PROJECT_BINDING_CHANGED")
        return record

    def _save(self, record: dict[str, Any]) -> None:
        record["updatedAt"] = _now()
        atomic_write_json(self._path(record["dispatchId"]), record, sort_keys=True, indent=2, strict_replace=True)

    @staticmethod
    def _require_task(record: dict[str, Any]) -> None:
        if not record.get("nativeTaskId"):
            raise DispatchError("Native start has not been acknowledged.", code="DISPATCH_NOT_CONFIRMED")

    @staticmethod
    def _model_recovery(record):
        receipt = record.get("receipt") or {}
        if not isinstance(receipt, dict):
            return None
        error = receipt.get("error")
        profile = record.get("requestedPermissionProfile")
        if (record.get("retryOf") or not record.get("sourceRef") or record.get("lastError")
                or profile not in ("read_only", "workspace_write") or not record.get("nativeTaskId")
                or receipt.get("taskId") != record["nativeTaskId"] or receipt.get("status") != "failed"
                or not isinstance(error, dict) or not isinstance(error.get("code"), str)
                or error["code"] not in TASK_FAILURE_CODES or error["code"] == "CONTEXT_LIMIT"):
            return None
        # A native idempotency key for one successor, including across restarts.
        successor = "model-retry-" + _digest(record["dispatchId"] + ":" + record["nativeTaskId"])[:24]
        params = {"project_id": record["projectId"], "agent_id": record["agentId"],
                  "retry_of": record["dispatchId"], "dispatch_id": successor}
        if record.get("title"):
            params["title"] = record["title"]
        if record.get("requiredTools"):
            params["required_tools"] = deepcopy(record["requiredTools"])
        if profile == "read_only":
            params["wait_for_result_seconds"] = 15
        return {"action": "dispatch" if profile == "read_only" else "dispatch_write",
                "retryParameters": params,
                "instructions": "先查恢复编号的回执，已有则沿用。按换模指引实测、改绑并读回后再恢复。恢复时在 retryParameters 基础上：只读任务可省略 task，系统会从原会话记录核对恢复，失败再补回原任务全文 task（逐字一致，取自当初派遣时的 task）或换新编号重新派遣；写任务须本轮核实原任务未发生写入再补入原任务全文 task（逐字一致），副作用不明则停止。"}

    @staticmethod
    def _public(record: dict[str, Any]) -> dict[str, Any]:
        result = {key: deepcopy(value) for key, value in record.items() if key not in {"requestDigest", "projectBinding", "schemaVersion", "sourceRef", "derivedSourceRef"}}
        result.pop("requestedPermissionProfile", None)
        result.setdefault("title", "")
        recovery = DispatchService._model_recovery(record)
        if recovery:
            result["modelRecovery"] = recovery
        receipt = record.get("receipt") or {}
        result["completionEvidence"] = {
            "source": "native_external_agent_task",
            "nativeTaskId": record.get("nativeTaskId") or "",
            "nativeStatus": receipt.get("status") or "",
            "resultAvailable": bool(receipt.get("resultSummary")),
            # Native ready/idle/stopped can project to succeeded. A task status
            # alone cannot establish that a user's requested outcome was met.
            "businessAcceptance": "not_evaluated",
        }
        return result


__all__ = [
    "DispatchError",
    "DispatchService",
    "READ_ONLY_RECOVERY_RETRY_OPERATIONS",
    "can_retry_on_backend_recovery",
    "recovery_cancel_scope",
]
