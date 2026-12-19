"""Host-owned runtime code drift maintenance for the Launcher assistant.

The personal-assistant host is the single owner of platform runtime
maintenance. A deterministic background pass (no model wake and no separate
Electron polling loop) probes registered main-line project backends for a
lagging checkout and asks Electron main, through the existing
``project_lifecycle`` main-control channel, for a non-interrupting restart.

Boundaries:

- Auto-restart requires the ``full_access`` management consent and an open
  operator tier; narrower presets keep the drift visible without executing.
- Probes reuse the identity diagnostics with revision-drift tolerance and
  never mutate credentials, project access or verified client caches.
- Requests use deterministic opaque IDs per project + drift tuple + attempt;
  queued and unknown receipts are never replayed under a fresh ID.
- Automatic restarts wait for idle inside the Electron guard/deferred-intent
  layer and never interrupt active work. Attempts per drift tuple are bounded.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Callable

_INTERVAL_SECONDS = 30.0
_INITIAL_DELAY_SECONDS = 10.0
_PROBE_TIMEOUT_SECONDS = 10.0
# MainControlBroker.invoke is internally bounded at 20 seconds.
_INVOKE_TIMEOUT_SECONDS = 25.0
_MAX_ATTEMPTS = 3
_RETRY_BASE_SECONDS = 120.0
_RETRY_MAX_SECONDS = 600.0
_QUEUED_RETRY_AFTER_SECONDS = 600.0
_MAX_STATUS_PROJECTS = 32
_SHORT_REVISION_RE = re.compile(r"[A-Za-z0-9._:/-]{1,12}\Z")
_CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
_PERMANENT_REJECTION_CODES = frozenset({
    "project_unavailable",
    "registration_changed",
    "storage_owner_changed",
    "prerequisite_required",
    "invalid_request",
    "request_invalid",
    "request_conflict",
    "binding_conflict",
    "request_store_invalid",
    "reservation_invalid",
    "request_limit_exceeded",
    "project_not_authorized",
})
_RESULT_STATES = frozenset({"completed", "queued", "rejected", "unknown", "not_found"})
_LOGGER = logging.getLogger(__name__)


def _safe_code(value: Any, *, fallback: str = "") -> str:
    if not isinstance(value, str):
        return fallback
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]", "_", value.strip())[:64]
    return cleaned if cleaned and _CODE_RE.fullmatch(cleaned) else fallback


def _valid_drift(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    for key in ("checkout", "info", "launcher"):
        revision = value.get(key)
        if not isinstance(revision, str) or not _SHORT_REVISION_RE.fullmatch(revision):
            return False
    return True


def _read_management_preset(agent_id: str) -> str:
    if not isinstance(agent_id, str) or not agent_id:
        from core.web.services.local_assistant.management_permissions import ManagementPermissionError

        raise ManagementPermissionError("ASSISTANT_PERMISSION_UNAVAILABLE")
    from core.web.services.local_assistant.management_permissions import read

    return str(read(agent_id)["preset"])


def _operator_tier_open() -> bool:
    from .action_tiers import operator_tier_enabled

    return bool(operator_tier_enabled())


@dataclass
class _ProjectState:
    observed: str = "unobserved"
    drift_key: str = ""
    revision_drift: dict[str, str] | None = None
    attempts: int = 0
    request_id: str = ""
    request_state: str = ""
    action: str = "none"
    code: str = ""
    last_attempt_at: float | None = None
    next_retry_at: float = 0.0
    blocked_permanently: bool = False


class RuntimeMaintenance:
    """Deterministic host maintenance loop for runtime code drift.

    All collaborators are injectable for isolated tests. ``dispatch`` needs
    ``runtime_maintenance_project_ids()`` and ``probe_runtime_drift(id)``;
    ``main_control`` needs ``invoke(action, request)``.
    """

    def __init__(
        self,
        dispatch: Any,
        main_control: Any,
        *,
        agent_id: str = "",
        permission_reader: Callable[[], str] | None = None,
        operator_tier_reader: Callable[[], bool] | None = None,
        interval_seconds: float = _INTERVAL_SECONDS,
        initial_delay_seconds: float = _INITIAL_DELAY_SECONDS,
        probe_timeout_seconds: float = _PROBE_TIMEOUT_SECONDS,
        invoke_timeout_seconds: float = _INVOKE_TIMEOUT_SECONDS,
        max_attempts: int = _MAX_ATTEMPTS,
        retry_base_seconds: float = _RETRY_BASE_SECONDS,
        retry_max_seconds: float = _RETRY_MAX_SECONDS,
        queued_retry_after_seconds: float = _QUEUED_RETRY_AFTER_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        logger: logging.Logger | None = None,
    ) -> None:
        self._dispatch = dispatch
        self._main_control = main_control
        self._permission_reader = permission_reader or (lambda: _read_management_preset(agent_id))
        self._operator_tier_reader = operator_tier_reader or _operator_tier_open
        self._interval_seconds = max(0.01, float(interval_seconds))
        self._initial_delay_seconds = max(0.0, float(initial_delay_seconds))
        self._probe_timeout_seconds = max(0.1, float(probe_timeout_seconds))
        self._invoke_timeout_seconds = max(0.1, float(invoke_timeout_seconds))
        self._max_attempts = max(1, int(max_attempts))
        self._retry_base_seconds = max(0.0, float(retry_base_seconds))
        self._retry_max_seconds = max(self._retry_base_seconds, float(retry_max_seconds))
        self._queued_retry_after_seconds = max(0.0, float(queued_retry_after_seconds))
        self._clock = clock
        self._logger = logger or _LOGGER
        self._entries: dict[str, _ProjectState] = {}
        self._eligibility_cache: tuple[bool, str] | None = None
        self._status: dict[str, Any] = self._build_status(0)

    @property
    def status(self) -> dict[str, Any]:
        return deepcopy(self._status)

    def _controller_ready(self) -> bool:
        return all(
            callable(getattr(getattr(self, name), method, None))
            for name, method in (
                ("_dispatch", "runtime_maintenance_project_ids"),
                ("_dispatch", "probe_runtime_drift"),
                ("_main_control", "invoke"),
            )
        )

    async def run(self) -> None:
        if self._initial_delay_seconds > 0:
            await asyncio.sleep(self._initial_delay_seconds)
        while True:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - maintenance never crashes the host.
                self._logger.warning("runtime_maintenance pass_failed")
            await asyncio.sleep(self._interval_seconds)

    async def run_once(self) -> dict[str, Any]:
        self._eligibility_cache = None
        if not self._controller_ready():
            self._status = self._build_status(0)
            return self.status
        try:
            raw_ids = self._dispatch.runtime_maintenance_project_ids()
        except Exception:  # noqa: BLE001 - an unavailable registry is not a start signal.
            raw_ids = ()
        project_ids = [
            project_id for project_id in raw_ids
            if isinstance(project_id, str) and project_id
        ] if isinstance(raw_ids, (list, tuple)) else []
        observed_projects = 0
        for project_id in project_ids:
            entry = self._entries.setdefault(project_id, _ProjectState())
            try:
                result = await asyncio.wait_for(
                    self._dispatch.probe_runtime_drift(project_id),
                    timeout=self._probe_timeout_seconds,
                )
            except asyncio.CancelledError:
                raise
            except TimeoutError:
                result = {"state": "unavailable", "code": "PROBE_TIMEOUT"}
            except Exception:  # noqa: BLE001 - one broken project must not stop others.
                result = {"state": "unavailable", "code": "PROBE_FAILED"}
            observed_projects += 1
            if not isinstance(result, dict):
                self._observe_unavailable(entry, "PROBE_INVALID")
                continue
            state = result.get("state")
            if state == "current":
                self._observe_current(entry, project_id)
            elif state == "lagging":
                drift = result.get("revisionDrift")
                if _valid_drift(drift):
                    await self._observe_lagging(entry, project_id, drift)
                else:
                    self._observe_unavailable(entry, "RUNTIME_DRIFT_INVALID")
            elif state == "identity_mismatch":
                self._observe_identity_mismatch(entry, project_id, result)
            elif state == "unavailable":
                self._observe_unavailable(entry, _safe_code(result.get("code"), fallback="PROBE_UNAVAILABLE"))
            else:
                self._observe_unavailable(entry, "PROBE_INVALID")
        self._status = self._build_status(observed_projects)
        return self.status

    def _observe_current(self, entry: _ProjectState, project_id: str) -> None:
        if entry.observed not in {"current", "unobserved"} or entry.drift_key or entry.request_state:
            self._logger.info("runtime_maintenance backend_current project=%s", project_id)
        self._entries[project_id] = _ProjectState(observed="current")

    def _observe_unavailable(self, entry: _ProjectState, code: str) -> None:
        entry.observed = "unavailable"
        if entry.action in {"none", ""}:
            entry.code = ""

    def _observe_identity_mismatch(
        self, entry: _ProjectState, project_id: str, result: dict[str, Any]
    ) -> None:
        code = _safe_code(result.get("reason")) or _safe_code(result.get("code"), fallback="RUNTIME_IDENTITY_MISMATCH")
        if entry.observed != "identity_mismatch" or entry.action != "blocked" or entry.code != code:
            self._logger.warning("runtime_maintenance restart_blocked project=%s code=%s", project_id, code)
        self._entries[project_id] = _ProjectState(
            observed="identity_mismatch", action="blocked", code=code,
        )

    async def _observe_lagging(
        self, entry: _ProjectState, project_id: str, drift: dict[str, str]
    ) -> None:
        drift = {key: drift[key] for key in ("checkout", "info", "launcher")}
        drift_key = "|".join(drift[key] for key in ("checkout", "info", "launcher"))
        if entry.drift_key != drift_key:
            if entry.drift_key:
                self._logger.info("runtime_maintenance drift_changed project=%s", project_id)
            self._entries[project_id] = entry = _ProjectState(
                observed="lagging", drift_key=drift_key, revision_drift=drift,
            )
            self._logger.warning(
                "runtime_maintenance drift_detected project=%s checkout=%s info=%s launcher=%s",
                project_id, drift["checkout"], drift["info"], drift["launcher"],
            )
        entry.observed = "lagging"
        entry.revision_drift = drift
        now = self._clock()
        if entry.blocked_permanently:
            entry.action = "blocked"
            return
        allowed, block_code = self._eligibility()
        if not allowed:
            if entry.action != "blocked" or entry.code != block_code:
                self._logger.info("runtime_maintenance restart_blocked project=%s code=%s", project_id, block_code)
            entry.action = "blocked"
            entry.code = block_code
            return
        if entry.request_state == "unknown" and entry.request_id:
            await self._poll_receipt(entry, project_id, now)
            if entry.request_state == "unknown":
                entry.action = "unknown"
                return
            if entry.request_state == "queued":
                entry.action = "queued"
                return
            if entry.request_state == "completed":
                entry.action = "completed"
                return
            if entry.blocked_permanently:
                entry.action = "blocked"
                return
        if entry.request_state == "queued" and entry.request_id:
            last = entry.last_attempt_at if entry.last_attempt_at is not None else now
            if now - last < self._queued_retry_after_seconds:
                entry.action = "queued"
                return
            entry.request_state = "queued_timeout"
        if entry.attempts >= self._max_attempts:
            if entry.action != "exhausted":
                self._logger.warning("runtime_maintenance restart_exhausted project=%s", project_id)
            entry.action = "exhausted"
            entry.code = entry.code or "RESTART_ATTEMPTS_EXHAUSTED"
            return
        if entry.request_state in {"completed", "rejected", "queued_timeout"}:
            if now < entry.next_retry_at:
                entry.action = entry.action if entry.action in {"completed", "rejected"} else "waiting"
                return
        await self._request_restart(entry, project_id, now)

    def _eligibility(self) -> tuple[bool, str]:
        if self._eligibility_cache is not None:
            return self._eligibility_cache
        try:
            tier_open = self._operator_tier_reader()
        except Exception:  # noqa: BLE001 - a broken config read stays closed.
            tier_open = False
        if tier_open is not True:
            result = (False, "OPERATOR_TIER_DISABLED")
        else:
            try:
                preset = self._permission_reader()
            except Exception:  # noqa: BLE001 - an unreadable preset never grants consent.
                result = (False, "MANAGEMENT_PERMISSION_UNAVAILABLE")
            else:
                if preset == "full_access":
                    result = (True, "")
                elif preset in {"request_approval", "auto_review"}:
                    result = (False, "MANAGEMENT_PERMISSION_REQUIRED")
                else:
                    result = (False, "MANAGEMENT_PERMISSION_UNAVAILABLE")
        self._eligibility_cache = result
        return result

    def _retry_delay(self, attempts: int) -> float:
        exponent = max(0, min(int(attempts) - 1, 8))
        return min(self._retry_base_seconds * (2 ** exponent), self._retry_max_seconds)

    @staticmethod
    def _request_id(project_id: str, drift_key: str, attempt: int) -> str:
        material = "\0".join((
            "assistant-runtime-maintenance", project_id, "restart", drift_key, str(attempt),
        )).encode("utf-8")
        return "maint-restart-" + hashlib.sha256(material).hexdigest()[:32]

    async def _request_restart(self, entry: _ProjectState, project_id: str, now: float) -> None:
        entry.attempts += 1
        entry.last_attempt_at = now
        entry.next_retry_at = 0.0
        entry.request_id = self._request_id(project_id, entry.drift_key, entry.attempts)
        entry.request_state = ""
        entry.action = "restart_requested"
        entry.code = ""
        self._logger.warning(
            "runtime_maintenance restart_requested project=%s attempt=%d", project_id, entry.attempts,
        )
        request = {"projectId": project_id, "operation": "restart", "requestId": entry.request_id}
        try:
            result = await asyncio.wait_for(
                self._main_control.invoke("project_lifecycle", request),
                timeout=self._invoke_timeout_seconds,
            )
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            self._apply_unknown(entry, project_id, "INVOKE_TIMEOUT")
            return
        except Exception:  # noqa: BLE001 - never echo arbitrary exception text.
            self._apply_rejected(entry, project_id, "INVOKE_ERROR", now)
            return
        if not isinstance(result, dict):
            self._apply_unknown(entry, project_id, "RESULT_INVALID")
            return
        self._apply_result(entry, project_id, result, now)

    def _apply_result(self, entry: _ProjectState, project_id: str, result: dict[str, Any], now: float) -> None:
        state = result.get("state")
        code = _safe_code(result.get("code"), fallback="UNKNOWN") or "UNKNOWN"
        if state == "completed":
            entry.request_state = "completed"
            entry.action = "completed"
            entry.code = code
            entry.next_retry_at = now + self._retry_delay(entry.attempts)
            self._record_restart_window(project_id)
            self._logger.info(
                "runtime_maintenance restart_result project=%s state=completed code=%s", project_id, code,
            )
        elif state == "queued":
            entry.request_state = "queued"
            entry.action = "queued"
            entry.code = code
            self._logger.info(
                "runtime_maintenance restart_result project=%s state=queued code=%s", project_id, code,
            )
        elif state == "unknown":
            self._apply_unknown(entry, project_id, code)
        elif state in {"rejected", "not_found"}:
            self._apply_rejected(
                entry, project_id, code if state == "rejected" else "REQUEST_NOT_FOUND", now,
            )
        else:
            self._apply_unknown(entry, project_id, "RESULT_INVALID")

    def _apply_unknown(self, entry: _ProjectState, project_id: str, code: str) -> None:
        entry.request_state = "unknown"
        entry.action = "unknown"
        entry.code = _safe_code(code, fallback="UNKNOWN") or "UNKNOWN"
        self._logger.warning(
            "runtime_maintenance restart_result project=%s state=unknown code=%s", project_id, entry.code,
        )

    def _apply_rejected(self, entry: _ProjectState, project_id: str, code: str, now: float) -> None:
        entry.request_state = "rejected"
        entry.code = _safe_code(code, fallback="UNKNOWN") or "UNKNOWN"
        if entry.code in _PERMANENT_REJECTION_CODES:
            entry.blocked_permanently = True
            entry.action = "blocked"
            self._logger.warning(
                "runtime_maintenance restart_blocked project=%s code=%s", project_id, entry.code,
            )
        else:
            entry.next_retry_at = now + self._retry_delay(entry.attempts)
            entry.action = "exhausted" if entry.attempts >= self._max_attempts else "rejected"
            self._logger.warning(
                "runtime_maintenance restart_result project=%s state=rejected code=%s", project_id, entry.code,
            )

    async def _poll_receipt(self, entry: _ProjectState, project_id: str, now: float) -> None:
        request = {"projectId": project_id, "operation": "restart", "requestId": entry.request_id}
        try:
            result = await asyncio.wait_for(
                self._main_control.invoke("project_lifecycle_receipt", request),
                timeout=self._invoke_timeout_seconds,
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - keep the original unknown request ID.
            return
        if not isinstance(result, dict):
            return
        state = result.get("state")
        if state not in _RESULT_STATES:
            return
        code = _safe_code(result.get("code"), fallback="UNKNOWN") or "UNKNOWN"
        if state == "unknown":
            return
        if state == "queued":
            entry.request_state = "queued"
            entry.action = "queued"
            entry.code = code
            self._logger.info(
                "runtime_maintenance receipt_result project=%s state=queued code=%s", project_id, code,
            )
        elif state == "completed":
            entry.request_state = "completed"
            entry.action = "completed"
            entry.code = code
            entry.next_retry_at = now + self._retry_delay(entry.attempts)
            self._record_restart_window(project_id)
            self._logger.info(
                "runtime_maintenance receipt_result project=%s state=completed code=%s", project_id, code,
            )
        elif state == "rejected":
            self._apply_rejected(entry, project_id, code, now)
        else:
            self._apply_rejected(entry, project_id, "REQUEST_NOT_FOUND", now)

    def _record_restart_window(self, project_id: str) -> None:
        recorder = getattr(self._dispatch, "record_restart_window", None)
        if callable(recorder):
            try:
                recorder(project_id)
            except Exception:  # noqa: BLE001 - recovery-window bookkeeping is best effort.
                pass

    def _build_status(self, observed_projects: int) -> dict[str, Any]:
        ready = self._controller_ready()
        entries = list(self._entries.items()) if ready else []
        lagging = sum(1 for _, entry in entries if entry.observed == "lagging")
        pending = sum(1 for _, entry in entries if entry.request_state in {"queued", "unknown"})
        blocked = sum(1 for _, entry in entries if entry.action in {"blocked", "exhausted"})
        projects: dict[str, dict[str, Any]] = {}
        for project_id, entry in sorted(entries):
            if not (entry.observed in {"lagging", "identity_mismatch"}
                    or entry.action not in {"none", ""} or entry.request_state):
                continue
            if len(projects) >= _MAX_STATUS_PROJECTS:
                break
            row: dict[str, Any] = {"observed": entry.observed, "action": entry.action or "none"}
            if entry.code:
                row["code"] = entry.code
            if entry.attempts:
                row["attempts"] = entry.attempts
            if entry.revision_drift:
                row["revisionDrift"] = dict(entry.revision_drift)
            projects[project_id] = row
        return {
            "state": "ready" if ready else "unavailable",
            "observedProjects": observed_projects if ready else 0,
            "laggingProjects": lagging,
            "pendingRestarts": pending,
            "blockedProjects": blocked,
            "projects": projects,
        }
