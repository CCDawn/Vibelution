"""Runtime summary helpers for the web shell."""

from __future__ import annotations

import getpass
import json
import logging
import os
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from typing import Any
import subprocess
import sys
import tempfile
import threading
import time

from config import get_config
from config.workbench import DEFAULT_WORKBENCH_HOST, parse_port
from config.public_config import load_public_config
from core.launcher import desktop_session_store, lifecycle_intent_store
from core.launcher.status_projection import project_root_matches, runtime_state_for_status
from core.infrastructure import developer_sandbox
from core.infrastructure.mental_model import get_mental_model
from core.mental_model_flags import is_mental_model_enabled
from core.runtime_manager import electron_owns_main_line_queue, ensure_daemon_running, submit_command
from core.runtime_manager.command_queue import has_recent_lifecycle_command
from core.runtime_manager import work_run_store
from core.runtime_manager.evolution_store import (
    load_active_run_snapshot as load_evolution_active_run_snapshot,
    load_latest_run_snapshot as load_evolution_latest_run_snapshot,
)
from core.runtime_manager.process_identity import recorded_process_owner_is_gone
from core.runtime_manager.state_store import load_state as load_runtime_manager_state
from core.runtime_manager.window_provider_state import window_provider_projection
from core.runtime_manager.work_run_leases import leases_for_snapshot
from core.chat.conversation_ledger import (
    conversation_event_read_snapshot,
    context_compression_projection,
)
from core.orchestration.agent_modes import AgentMode
from core.orchestration.cache_diagnostics import normalize_runtime_llm_usage

from .i18n import get_web_language, text_for
from .avatar_image_service import avatar_image_url
from .runtime_manager_control_service import current_runtime_manager_pid
from .session.timebase import parse_timestamp_utc
from .session.control import RUNTIME_STOP_REASONS, runtime_stop_reason_context
from .session_service import (
    cancel_agent_execution_reservation,
    get_active_session_summary,
    list_active_session_work_runs,
    load_session_conversation_events_snapshot,
    load_chat_turn_work_run_summary,
    request_pause_session_turn,
    request_stop_session_turn,
)
from .runtime_scene_service import record_runtime_scene_event
from .workbench_contract_service import get_workbench_contract
from vibelution_storage import resolve_project_runtime_home


logger = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parents[3]
RUNTIME_STATE_PATH = developer_sandbox.formal_workspace_path(PROJECT_ROOT, "ui_runtime_state.json")
LAUNCHER_SCRIPT_PATH = PROJECT_ROOT / "scripts" / "vibelution_launcher.ps1"
LAUNCHER_RUNTIME_ROOT = resolve_project_runtime_home(PROJECT_ROOT) / "launcher"
LAUNCHER_STATE_PATH = LAUNCHER_RUNTIME_ROOT / "state.json"
LAUNCHER_SHUTDOWN_LOG_PATH = LAUNCHER_RUNTIME_ROOT / "shutdown-request.log"
RUNNING_SESSION_PHASES = {"running", "stopping"}
RESUMABLE_TERMINAL_SESSION_PHASES = {"needs_continue", "paused_limit", "stopped_by_user"}
_RUNTIME_SUMMARY_AGENT_CACHE: ContextVar[dict[tuple[str, bool], object] | None] = ContextVar(
    "runtime_summary_agent_cache",
    default=None,
)
_RUNTIME_SUMMARY_HTTP_CACHE_TTL_SECONDS = 1.0
# add_done_callback can run inline if a fast refresh is already complete.
_RUNTIME_SUMMARY_HTTP_CACHE_LOCK = threading.RLock()
_RUNTIME_SUMMARY_HTTP_EXECUTOR = ThreadPoolExecutor(
    max_workers=1,
    thread_name_prefix="runtime-summary",
)
_RUNTIME_SUMMARY_HTTP_INFLIGHT: Future[dict] | None = None
_RUNTIME_SUMMARY_HTTP_SNAPSHOT: dict | None = None
_RUNTIME_SUMMARY_HTTP_SNAPSHOT_AT = 0.0


class RuntimeRestartActiveWorkBlocked(Exception):
    """Raised when a restart would interrupt active work."""

    def __init__(
        self,
        message: str,
        active_work_runs: list[dict[str, str]],
        *,
        force_available: bool = False,
        force_channel_hint: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.active_work_runs = active_work_runs
        self.force_available = bool(force_available)
        self.force_channel_hint = str(force_channel_hint or "")


def _with_runtime_summary_agent_cache(func):
    @wraps(func)
    def wrapped(*args, **kwargs):
        token = _RUNTIME_SUMMARY_AGENT_CACHE.set({})
        try:
            with conversation_event_read_snapshot():
                return func(*args, **kwargs)
        finally:
            _RUNTIME_SUMMARY_AGENT_CACHE.reset(token)

    return wrapped


def _runtime_summary_get_agent(agent_id: str, *, include_archived: bool = True):
    from . import agent_directory_service

    cache = _RUNTIME_SUMMARY_AGENT_CACHE.get()
    if cache is None:
        return agent_directory_service.get_agent(agent_id, include_archived=include_archived)
    cache_key = (str(agent_id or "").strip(), bool(include_archived))
    if cache_key in cache:
        cached = cache[cache_key]
        if isinstance(cached, BaseException):
            raise cached
        return cached
    try:
        agent = agent_directory_service.get_agent(agent_id, include_archived=include_archived)
    except Exception as exc:
        cache[cache_key] = exc
        raise
    cache[cache_key] = agent
    return agent


def get_runtime_summary_http_future() -> Future[dict]:
    """Share expensive HTTP summary work without occupying FastAPI's worker pool.

    The first request computes on a dedicated worker. Concurrent requests await the
    same future; after the first snapshot exists, callers receive it immediately
    while an expired snapshot is refreshed in the background.
    """

    global _RUNTIME_SUMMARY_HTTP_INFLIGHT
    now = time.monotonic()
    with _RUNTIME_SUMMARY_HTTP_CACHE_LOCK:
        snapshot = _RUNTIME_SUMMARY_HTTP_SNAPSHOT
        fresh = snapshot is not None and (
            now - _RUNTIME_SUMMARY_HTTP_SNAPSHOT_AT
        ) <= _RUNTIME_SUMMARY_HTTP_CACHE_TTL_SECONDS
        inflight = _RUNTIME_SUMMARY_HTTP_INFLIGHT
        if inflight is None or inflight.done():
            if snapshot is None or not fresh:
                inflight = _RUNTIME_SUMMARY_HTTP_EXECUTOR.submit(get_runtime_summary)
                _RUNTIME_SUMMARY_HTTP_INFLIGHT = inflight
                inflight.add_done_callback(_commit_runtime_summary_http_snapshot)
        if snapshot is not None:
            completed: Future[dict] = Future()
            completed.set_result(snapshot)
            return completed
        assert inflight is not None
        return inflight


def _commit_runtime_summary_http_snapshot(future: Future[dict]) -> None:
    global _RUNTIME_SUMMARY_HTTP_INFLIGHT
    global _RUNTIME_SUMMARY_HTTP_SNAPSHOT
    global _RUNTIME_SUMMARY_HTTP_SNAPSHOT_AT
    try:
        payload = future.result()
    except BaseException:
        with _RUNTIME_SUMMARY_HTTP_CACHE_LOCK:
            if _RUNTIME_SUMMARY_HTTP_INFLIGHT is future:
                _RUNTIME_SUMMARY_HTTP_INFLIGHT = None
        return
    with _RUNTIME_SUMMARY_HTTP_CACHE_LOCK:
        if _RUNTIME_SUMMARY_HTTP_INFLIGHT is future:
            _RUNTIME_SUMMARY_HTTP_SNAPSHOT = payload
            _RUNTIME_SUMMARY_HTTP_SNAPSHOT_AT = time.monotonic()
            _RUNTIME_SUMMARY_HTTP_INFLIGHT = None


def invalidate_finished_chat_summary(session_id: str, turn_id: str) -> None:
    """Do not serve a finished turn as active on the next index-triggered read."""
    global _RUNTIME_SUMMARY_HTTP_INFLIGHT, _RUNTIME_SUMMARY_HTTP_SNAPSHOT
    with _RUNTIME_SUMMARY_HTTP_CACHE_LOCK:
        # The old computation may still have seen the released turn. Existing
        # readers keep their future, but its identity can no longer commit it.
        _RUNTIME_SUMMARY_HTTP_INFLIGHT = None
        runs = (_RUNTIME_SUMMARY_HTTP_SNAPSHOT or {}).get("workRuns") or {}
        active = (runs.get("active") or {}).get("chat_turn")
        items = (runs.get("activeItems") or {}).get("chat_turn") or []
        for run in (active, *items):
            if not isinstance(run, dict) or run.get("sessionId") != session_id:
                continue
            if not turn_id or not run.get("runId") or run["runId"] == turn_id:
                _RUNTIME_SUMMARY_HTTP_SNAPSHOT = None
                return


def _reset_runtime_summary_http_cache() -> None:
    """Reset process-local HTTP summary state for focused tests."""

    global _RUNTIME_SUMMARY_HTTP_INFLIGHT
    global _RUNTIME_SUMMARY_HTTP_SNAPSHOT
    global _RUNTIME_SUMMARY_HTTP_SNAPSHOT_AT
    with _RUNTIME_SUMMARY_HTTP_CACHE_LOCK:
        _RUNTIME_SUMMARY_HTTP_INFLIGHT = None
        _RUNTIME_SUMMARY_HTTP_SNAPSHOT = None
        _RUNTIME_SUMMARY_HTTP_SNAPSHOT_AT = 0.0


@_with_runtime_summary_agent_cache
def get_runtime_summary() -> dict:
    """Return a light runtime summary for the global shell."""

    runtime_profile = "safe_local"
    model_ref = "unconfigured"
    model_source = "fallback"
    profile_source = "fallback"
    lang = get_web_language()
    public_config: dict | None = None
    contract = {
        "defaultMode": "chat",
        "defaultRoute": "/chat",
        "intakeMode": "manual_review",
        "modeAvailability": {mode.value: True for mode in AgentMode},
        "domainAvailability": {
            "chat": True,
            "evolution": True,
            "config": True,
        },
    }
    try:
        public_config = load_public_config()
        contract = get_workbench_contract(public_config)
        runtime_profile = public_config.get("runtime", {}).get("profile", runtime_profile)
        llm_profiles = public_config.get("llm", {}).get("profiles", {})
        primary_profile = llm_profiles.get("primary", {})
        model_ref = primary_profile.get("model_ref") or primary_profile.get("model", model_ref)
        model_source = "public_config_primary"
        profile_source = "public_config_runtime"
    except Exception:
        pass

    active_session = get_active_session_summary(include_runtime_metrics=True) or {}
    model_identity = _safe_active_session_model_identity(active_session)
    if model_identity.get("model"):
        model_ref = str(model_identity.get("model") or "").strip()
        model_source = str(model_identity.get("modelSource") or "").strip() or "active_session_agent"
    if model_identity.get("profile"):
        runtime_profile = str(model_identity.get("profile") or "").strip()
        profile_source = str(model_identity.get("profileSource") or "").strip() or "active_session_agent"
    runtime_state = _load_runtime_state()
    current_phase = str(active_session.get("currentPhase") or "").strip().lower()
    status = _derive_web_status(current_phase, runtime_state)
    session_state = _derive_session_state(lang, active_session, runtime_state)
    active_tools = _active_tools(active_session, runtime_state)
    # Usage projections must not fall back to ui_runtime_state.json counters
    # whose CLI writer is gone for hours; see RUNTIME_USAGE_STATE_MAX_AGE_SECONDS.
    usage_state = _runtime_usage_state(runtime_state)
    context_usage = _context_usage(usage_state)
    cache_usage = _runtime_cache_usage(usage_state)
    last_llm_usage = _runtime_last_llm_usage(usage_state)
    last_context_composition = _runtime_last_context_composition(usage_state)
    last_cache_composition = _runtime_last_cache_composition(
        usage_state,
        last_llm_usage=last_llm_usage,
    )
    (
        context_usage,
        cache_usage,
        last_llm_usage,
        last_context_composition,
        last_cache_composition,
    ) = _apply_fresh_session_metrics(
        active_session.get("runtimeMetrics"),
        context_usage=context_usage,
        cache_usage=cache_usage,
        last_llm_usage=last_llm_usage,
        last_context_composition=last_context_composition,
        last_cache_composition=last_cache_composition,
    )
    # contextCompression keeps its documented snapshot semantics: it reads the
    # raw runtime_state (not the age-gated usage fallback above) so a
    # compression snapshot from the last CLI session stays visible and labeled.
    context_compression = _context_compression_summary(
        runtime_state,
        _context_usage(runtime_state),
        active_session,
    )
    runtime_manager = _load_runtime_manager_snapshot()
    work_runs = _work_run_summary()
    workbench = _observe_backend_from_summary_request(_workbench_payload(lang, runtime_manager))
    lifecycle_proof = _runtime_lifecycle_proof(lang, runtime_manager, workbench, work_runs)
    user_profile = _user_profile_payload(public_config)
    active_session_id = str(active_session.get("id") or "").strip()
    session_pointer_mismatch = _summary_session_pointer_mismatch(active_session_id, work_runs)
    task_summary = (
        _pending_session_sync_text(lang)
        if session_pointer_mismatch
        else (
            active_session.get("taskSummary")
            or text_for(
                lang,
                zh="等待新的任务进入工作台",
                en="Waiting for the next task to enter the workbench",
            )
        )
    )
    if session_pointer_mismatch:
        session_state = {
            **session_state,
            "line": _pending_session_sync_text(lang),
            "needs_response": False,
            "tool_name": "",
        }
    # The runtime_state timestamp fallback must pass the same age gate as the
    # usage projections: ui_runtime_state.json is written by the legacy CLI
    # shell only, so a weeks-old leftover must not surface as sessionUpdatedAt
    # (stale or unparsable state yields an empty string). The pointer session's
    # own updatedAt/lastActive are session-storage facts and stay ungated.
    session_updated_at = str(
        active_session.get("updatedAt")
        or active_session.get("lastActive")
        or usage_state.get("updated_at")
        or ""
    ).strip()

    return {
        "status": status,
        "mode": contract["defaultMode"],
        "model": model_ref,
        "profile": runtime_profile,
        "modelSource": model_source,
        "profileSource": profile_source,
        "modelId": str(model_identity.get("modelId") or "").strip(),
        "modelAgentId": str(model_identity.get("agentId") or "").strip(),
        "defaultRoute": contract["defaultRoute"],
        "intakeMode": contract["intakeMode"],
        "modeAvailability": contract["modeAvailability"],
        "domainAvailability": contract["domainAvailability"],
        "agentName": "Vibelution",
        "userName": _display_user_name(public_config),
        "userProfile": user_profile,
        "agentStatusLine": (
            _pending_session_sync_text(lang)
            if session_pointer_mismatch
            else _agent_status_line(lang, status, current_phase)
        ),
        "activeSessionId": active_session_id,
        "sessionTitle": active_session.get("title")
        or text_for(lang, zh="网页工作台 Shell", en="Web workbench shell"),
        "taskSummary": task_summary,
        "currentPhase": current_phase or "idle",
        "sessionState": session_state["state"],
        "sessionStateLine": session_state["line"],
        "sessionNeedsResponse": session_state["needs_response"],
        "sessionToolName": session_state["tool_name"],
        "sessionUpdatedAt": session_updated_at,
        "mentalState": _mental_state_summary(lang, public_config=public_config),
        "contextUsage": context_usage,
        "cacheUsage": cache_usage,
        "lastLlmUsage": last_llm_usage,
        "lastContextComposition": last_context_composition,
        "lastCacheComposition": last_cache_composition,
        "contextCompression": context_compression,
        "activeTools": active_tools,
        "changedFilesCount": len(active_session.get("changedFiles") or []),
        "recentAction": (
            _pending_session_sync_text(lang)
            if session_pointer_mismatch
            else _recent_action(lang, active_session, runtime_state)
        ),
        "runtimeManager": {
            "running": bool(runtime_manager.get("daemonRunning")),
            "runtimeState": str(runtime_manager.get("runtimeState") or "idle"),
            "managerPid": int(runtime_manager.get("managerPid") or 0),
            "stateVersion": int(runtime_manager.get("stateVersion") or 0),
        },
        "workbench": workbench,
        "workRuns": work_runs,
        "runtimeTasks": {"running": _active_runtime_task_cards()},
        "lifecycleProof": lifecycle_proof,
    }


# Window-level close requests declare one of these sources with stopManager
# falsy. When Electron owns the main-line queue they are short-circuited: the
# close belongs to the Electron close transaction, not to the daemon queue.
_WEB_WINDOW_CLOSE_SOURCES = {"web_ui", "web_close_button"}
# Collapse browser-driven close retries (e.g. an unload handler re-POSTing
# every ~1.5s) onto the first idempotent delegated response.
_WINDOW_CLOSE_DEDUPE_TTL_SECONDS = 30.0
# An operator stop identical to one still being processed is answered
# idempotently instead of spawning the daemon / handing off a second time.
_OPERATOR_STOP_IN_FLIGHT_GRACE_SECONDS = 8.0
# Shutdown/restart harvest bounds. The control plane must stay responsive even
# when a data-plane stop channel is wedged (a deadlocked round runner holding
# _CHAT_ROOM_LOCK made shutdown/restart unanswerable in production). Every
# harvest action runs on a worker thread with a bounded wait; whatever survives
# is recorded as skipped/timeout and left for the active-work guard, which then
# blocks the lifecycle change with forceAvailable instead of hanging forever.
SHUTDOWN_HARVEST_ITEM_WAIT_SECONDS = 3.0
SHUTDOWN_HARVEST_TOTAL_WAIT_SECONDS = 12.0
_WINDOW_CLOSE_DEDUPE_LOCK = threading.Lock()
_WINDOW_CLOSE_DEDUPE: dict[str, tuple[float, dict[str, object]]] = {}

# Operator-restart boundary pause: when the harvest is stopping a turn for an
# operator restart (electron_user_restart, never force), the active turn is
# first asked to pause at its next run_loop step boundary so the in-flight
# model call / tool call finishes instead of being interrupted mid-stream. The
# per-turn budget bounds how long the harvest waits for that settlement; turns
# that do not settle in budget escalate to the unchanged hard-stop path. The
# overall harvest window stays SHUTDOWN_HARVEST_TOTAL_WAIT_SECONDS. Set the env
# to 0 to disable the pause and always hard-stop (previous behavior).
RESTART_PAUSE_BOUNDARY_DEFAULT_SECONDS = 10.0
_RESTART_PAUSE_BOUNDARY_ENV = "VIBELUTION_RESTART_PAUSE_BOUNDARY_SECONDS"
_RESTART_PAUSE_SOURCE = "electron_user_restart"
_RESTART_PAUSE_SETTLE_POLL_SECONDS = 0.1


def restart_pause_boundary_seconds() -> float:
    """Per-turn boundary-pause budget for operator restarts; 0 disables."""

    raw = str(os.environ.get(_RESTART_PAUSE_BOUNDARY_ENV, "") or "").strip()
    if not raw:
        return RESTART_PAUSE_BOUNDARY_DEFAULT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return RESTART_PAUSE_BOUNDARY_DEFAULT_SECONDS
    return value if value > 0 else 0.0


def _shutdown_request_fields(
    *,
    source: str,
    reason: str,
    stop_manager: bool,
    body_present: bool,
) -> dict[str, object]:
    return {
        "source": source,
        "reason": reason,
        "stopManager": stop_manager,
        "bodyPresent": body_present,
    }


class RuntimeRestartPauseFailed(Exception):
    """Task cleanup failed; do not claim that a saved restart was completed."""

    def __init__(self, results: list[dict[str, object]]) -> None:
        self.results = results
        self.message = text_for(
            get_web_language(),
            zh="重启前保存任务状态失败，请重试。已有记录仍保留。",
            en="Could not save task state before restart. Please retry; existing records are retained.",
        )
        super().__init__(self.message)


def _retire_for_user_restart(
    lang: str, *, source: str = "electron_user_restart",
) -> dict[str, object]:
    """Use task owners to stop work and persist partials before local exit.

    This is the backend half of an operator close/restart in Electron's serialized
    lifecycle queue. It must never enqueue another lifecycle operation.

    整个收割窗口包在运行时停止原因上下文里：窗口内任何无显式 stop_reason 的
    进程内停止请求（如资料搜集级联取消）继承收割原因，而不是冒充操作者停止。
    """
    with runtime_stop_reason_context(source):
        return _retire_for_user_restart_harvest(lang, source=source)


def _retire_for_user_restart_harvest(
    lang: str, *, source: str = "electron_user_restart",
) -> dict[str, object]:
    """``_retire_for_user_restart`` 的原收割函数体，运行在其原因上下文内。"""
    deadline = time.monotonic() + SHUTDOWN_HARVEST_TOTAL_WAIT_SECONDS
    # Stop orchestrators before their chat turns so they cannot enqueue a new
    # child turn between the chat harvest and backend retirement.
    step_timings: dict[str, float] = {}

    def _timed_step(name: str, step):
        started = time.monotonic()
        try:
            return step()
        finally:
            step_timings[name] = round((time.monotonic() - started) * 1000, 1)

    additional = _timed_step(
        "additionalWorkMs", lambda: _stop_additional_work_for_restart(deadline=deadline)
    )
    evolution = _timed_step(
        "evolutionMs", lambda: _stop_active_evolution_runs_before_shutdown(deadline=deadline)
    )
    sources = _timed_step(
        "sourceCollectionMs",
        lambda: _stop_active_source_collection_runs_before_shutdown(deadline=deadline),
    )
    rooms = _timed_step(
        "chatRoomMs", lambda: _stop_active_chat_room_rounds_before_shutdown(deadline=deadline)
    )
    turns = _timed_step(
        "chatTurnsMs",
        lambda: _stop_active_chat_turns_before_shutdown(
            deadline=deadline, persist_partials=True, stop_reason=source,
        ),
    )
    results = [*rooms, *turns, *sources, *evolution, *additional]
    failures = [item for item in results if item.get("error") or item.get("status") in {"failed", "timeout", "skipped"}]
    # Never turn an incomplete/missing owner stop into a 202 pause receipt.
    readback_started = time.monotonic()
    read_completed, remaining, read_error = _run_with_bounded_wait(
        _restart_guard_active_work_runs, timeout_seconds=_remaining_harvest_seconds(deadline),
    )
    step_timings["readbackMs"] = round((time.monotonic() - readback_started) * 1000, 1)
    step_timings["totalMs"] = round((time.monotonic() - (deadline - SHUTDOWN_HARVEST_TOTAL_WAIT_SECONDS)) * 1000, 1)
    if not read_completed or read_error is not None:
        failures.append({"kind": "active_work_readback", "status": "failed", "error": "restart_pause_readback_failed"})
    else:
        failures.extend({**item, "error": "restart_pause_not_settled"} for item in remaining or [])
    action = "close" if source == "electron_user_close" else "restart"
    _record_shutdown_event(
        f"runtime.shutdown.user_{action}_paused" if not failures else f"runtime.shutdown.user_{action}_pause_failed",
        message=f"Operator {action} task cleanup settled." if not failures else f"Operator {action} task cleanup failed.",
        outcome="accepted" if not failures else "failed",
        level="info" if not failures else "error",
        fields={
            "source": source,
            "taskCount": len(results),
            "failedCount": len(failures),
            "pauseResults": results,
            "timingsMs": step_timings,
        },
    )
    if failures:
        raise RuntimeRestartPauseFailed(failures)
    response = _electron_retire_local_shutdown(
        lang,
        source=source,
        stopped_chat_room_rounds=rooms,
        stopped_chat_turns=turns,
        stopped_source_collection_runs=sources,
        stopped_evolution_runs=evolution,
    )
    response["otherWorkRuns"] = additional
    return response


def _stop_additional_work_for_restart(*, deadline: float) -> list[dict[str, object]]:
    from core.runtime_manager.formal_review_work import interrupt_active_for_restart
    from .self_evolution_autonomous_loop_orchestrator import interrupt_active_autonomous_self_evolution_for_restart

    results = []
    for kind, stopper in (
        ("self_evolution_autonomous_loop", interrupt_active_autonomous_self_evolution_for_restart),
        ("formal_review", interrupt_active_for_restart),
    ):
        completed, snapshots, error = _run_with_bounded_wait(
            lambda target=stopper: target("Interrupted by an operator restart."),
            timeout_seconds=(
                max(0.05, deadline - time.monotonic())
                if kind == "self_evolution_autonomous_loop"
                else _remaining_harvest_seconds(deadline)
            ),
        )
        if not completed or error is not None:
            results.append({"kind": kind, "status": "timeout" if not completed else "failed", "error": type(error).__name__ if error else "restart_stop_wait_timeout"})
        else:
            results.extend({"kind": kind, "runId": str(item.get("runId") or ""), "status": str(item.get("status") or "")} for item in snapshots or [])
    return results


def request_runtime_shutdown(
    *,
    body_present: bool,
    source: str = "",
    reason: str = "",
    stop_manager: bool = False,
    interrupt_active_work: bool = False,
) -> dict[str, object]:
    """Request the local workbench backend to stop.

    Request classes (ADR 0009: product lifecycle writes live in Electron main):

    - Explicit operator close/restart retirement (source=electron_user_close,
      reason=user_close, or source=electron_user_restart, reason=user_restart,
      with interruptActiveWork=true): task owners stop and persist partial
      state, then this backend exits locally. Electron owns the lifecycle
      operation; no daemon command is submitted here.
    - No body (Electron graceful retire, workbenchBackendRetire.ts): the backend
      schedules its own local exit after stopping in-flight work. Never spawns
      the daemon and never enqueues close_workbench; the retire poller waits for
      process-gone + port-gone.
    - Window-level web close (source=web_ui/web_close_button, stopManager
      falsy): when Electron owns the main-line queue this returns an idempotent
      202 stating the close belongs to the Electron close transaction; repeated
      requests within the dedupe window reuse the same response. Without an
      Electron queue owner the legacy managed path still applies.
    - Operator stop (stopManager=true or a non-web source): legacy managed
      queue path, skipped when an equivalent lifecycle intent is already in
      flight.
    """

    lang = get_web_language()
    normalized_source = str(source or "").strip().lower()
    normalized_reason = str(reason or "").strip()
    requested_by = normalized_source or ("electron_retire" if not body_present else "web_ui")
    classification = _shutdown_request_fields(
        source=normalized_source or "electron_retire",
        reason=normalized_reason or ("electron_graceful_retire" if not body_present else ""),
        stop_manager=stop_manager,
        body_present=body_present,
    )
    # An explicit user close/restart has priority over active work. The protected
    # shutdown API only accepts this mode with its exact local-retire pair;
    # normal shutdown and automatic restart retain their existing guards.
    user_retire = (
        body_present
        and interrupt_active_work
        and (normalized_source, normalized_reason) in {
            ("electron_user_restart", "user_restart"),
            ("electron_user_close", "user_close"),
        }
        and not stop_manager
    )
    if user_retire:
        if normalized_source == "electron_user_close":
            from .runtime_service_user_close import retire_for_user_close

            return retire_for_user_close(lang)
        return _retire_for_user_restart(lang, source=normalized_source)
    observed_active_work_runs = _restart_guard_active_work_runs()
    _record_shutdown_event(
        "runtime.shutdown.requested",
        message="Runtime shutdown requested.",
        fields=classification
        | {
            "activeWorkCount": len(observed_active_work_runs),
            "activeWorkKinds": _active_work_kinds(observed_active_work_runs),
        },
    )
    # A normal shutdown request is not authorization to interrupt work. Guard
    # before calling any stopper; explicit Launcher force-stop owns harvesting.
    active_work_runs = observed_active_work_runs
    if active_work_runs:
        force_channel_hint = _lifecycle_force_channel_hint(lang)
        message = _lifecycle_active_work_block_message("shutdown", lang)
        _record_shutdown_event(
            "runtime.shutdown.blocked_active_work",
            message="Runtime shutdown blocked by active work.",
            outcome="blocked",
            level="warning",
            fields=classification
            | {
                "activeWorkCount": len(active_work_runs),
                "activeWorkKinds": _active_work_kinds(active_work_runs),
                "activeWorkRuns": active_work_runs[:8],
                "forceAvailable": True,
                "forceChannelHint": force_channel_hint,
            },
        )

        raise RuntimeRestartActiveWorkBlocked(
            message,
            active_work_runs[:8],
            force_available=True,
            force_channel_hint=force_channel_hint,
        )

    stopped_chat_room_rounds: list[dict[str, object]] = []
    stopped_chat_turns: list[dict[str, object]] = []
    stopped_source_collection_runs: list[dict[str, object]] = []
    stopped_evolution_runs: list[dict[str, object]] = []

    if not body_present:
        return _electron_retire_local_shutdown(
            lang,
            stopped_chat_room_rounds=stopped_chat_room_rounds,
            stopped_chat_turns=stopped_chat_turns,
            stopped_source_collection_runs=stopped_source_collection_runs,
            stopped_evolution_runs=stopped_evolution_runs,
        )

    if (
        normalized_source in _WEB_WINDOW_CLOSE_SOURCES
        and not stop_manager
        and electron_owns_main_line_queue()
    ):
        return _delegated_window_close_response(lang=lang, source=normalized_source)

    if normalized_source not in _WEB_WINDOW_CLOSE_SOURCES or stop_manager:
        # Operator-class stop: an equivalent intent already being processed is
        # answered idempotently instead of re-spawning the daemon for a second
        # hand-off of the same lifecycle write.
        try:
            already_in_flight = has_recent_lifecycle_command(
                grace_seconds=_OPERATOR_STOP_IN_FLIGHT_GRACE_SECONDS,
            )
        except Exception:
            already_in_flight = False
        if already_in_flight:
            _record_shutdown_event(
                "runtime.shutdown.deduped_in_flight",
                message="Runtime shutdown joined an in-flight lifecycle intent.",
                outcome="accepted",
                fields=_shutdown_event_fields(
                    mode="runtime_manager",
                    source=normalized_source,
                    stopped_chat_room_rounds=stopped_chat_room_rounds,
                    stopped_chat_turns=stopped_chat_turns,
                    stopped_source_collection_runs=stopped_source_collection_runs,
                    stopped_evolution_runs=stopped_evolution_runs,
                ),
            )
            return {
                "accepted": True,
                "mode": "runtime_manager",
                "message": text_for(
                    lang,
                    zh="已有同类的停止请求在处理中，本次请求并入该流程。",
                    en="An equivalent stop request is already in progress; this request joined it.",
                ),
                "chatTurns": stopped_chat_turns,
                "chatRoomRounds": stopped_chat_room_rounds,
                "sourceCollectionRuns": stopped_source_collection_runs,
                "evolutionRuns": stopped_evolution_runs,
            }

    if _can_use_managed_launcher_shutdown():
        try:
            ensure_daemon_running()
            submit_command(
                "close_workbench",
                args={"reason": normalized_reason or "web_close_button", "source": normalized_source or "web_ui", "stopManager": stop_manager},
                requested_by=requested_by,
            )
            _record_shutdown_event(
                "runtime.shutdown.accepted",
                message="Runtime shutdown queued through runtime manager.",
                outcome="accepted",
                fields=_shutdown_event_fields(
                    mode="runtime_manager",
                    source=normalized_source,
                    stopped_chat_room_rounds=stopped_chat_room_rounds,
                    stopped_chat_turns=stopped_chat_turns,
                    stopped_source_collection_runs=stopped_source_collection_runs,
                    stopped_evolution_runs=stopped_evolution_runs,
                ),
            )
            return {
                "accepted": True,
                "mode": "runtime_manager",
                "message": text_for(
                    lang,
                    zh="正在关闭项目工作台，Launcher 控制器会保持可再次启动。",
                    en="Closing the project workbench. The Launcher controller will stay available for the next start.",
                ),
                "chatTurns": stopped_chat_turns,
                "chatRoomRounds": stopped_chat_room_rounds,
                "sourceCollectionRuns": stopped_source_collection_runs,
                "evolutionRuns": stopped_evolution_runs,
            }
        except Exception:
            _spawn_managed_launcher_shutdown()
            _record_shutdown_event(
                "runtime.shutdown.accepted",
                message="Runtime shutdown fell back to managed launcher stop.",
                outcome="accepted",
                fields=_shutdown_event_fields(
                    mode="managed_fallback",
                    source=normalized_source,
                    stopped_chat_room_rounds=stopped_chat_room_rounds,
                    stopped_chat_turns=stopped_chat_turns,
                    stopped_source_collection_runs=stopped_source_collection_runs,
                    stopped_evolution_runs=stopped_evolution_runs,
                ),
            )
            return {
                "accepted": True,
                "mode": "managed_fallback",
                "message": text_for(
                    lang,
                    zh="正在关闭工作台，窗口会在后端停稳后自动关闭。",
                    en="Closing the workbench. The app window will close after the backend stops.",
                ),
                "chatTurns": stopped_chat_turns,
                "chatRoomRounds": stopped_chat_room_rounds,
                "sourceCollectionRuns": stopped_source_collection_runs,
                "evolutionRuns": stopped_evolution_runs,
            }

    _schedule_local_backend_exit()
    _record_shutdown_event(
        "runtime.shutdown.accepted",
        message="Runtime shutdown scheduled local backend exit.",
        outcome="accepted",
        fields=_shutdown_event_fields(
            mode="local",
            source=normalized_source,
            stopped_chat_room_rounds=stopped_chat_room_rounds,
            stopped_chat_turns=stopped_chat_turns,
            stopped_source_collection_runs=stopped_source_collection_runs,
            stopped_evolution_runs=stopped_evolution_runs,
        ),
    )
    return {
        "accepted": True,
        "mode": "local",
        "message": text_for(
            lang,
            zh="正在关闭本地后端服务。",
            en="Shutting down the local backend.",
        ),
        "chatTurns": stopped_chat_turns,
        "chatRoomRounds": stopped_chat_room_rounds,
        "sourceCollectionRuns": stopped_source_collection_runs,
        "evolutionRuns": stopped_evolution_runs,
    }


def _electron_retire_local_shutdown(
    lang: str,
    *,
    source: str = "electron_retire",
    stopped_chat_room_rounds: list[dict[str, object]] | None = None,
    stopped_chat_turns: list[dict[str, object]] | None = None,
    stopped_source_collection_runs: list[dict[str, object]] | None = None,
    stopped_evolution_runs: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    """Graceful self-exit for the Electron retire contract.

    workbenchBackendRetire.ts POSTs without a body and then polls for
    process-gone + port-gone. The queue round-trip used to forward a desktop
    "stop" back into Electron, aborting in-flight restarts; scheduling the
    local exit here keeps the retire contract without touching the daemon.
    When the caller already harvested in-flight work, those results are reused
    instead of running a second bounded harvest pass.

    自身也开一个运行时停止原因窗口：无 body 退休的默认 source
    ``electron_retire`` 不在运行时停止原因集合里，映射为 ``runtime_shutdown``
    （与其自身 chat-turn 收割默认一致）；上游已带运行时原因（重启/关闭收割）
    时原样继承。嵌套窗口 nesting-safe，内层退出恢复外层值。
    """
    harvest_reason = source if source in RUNTIME_STOP_REASONS else "runtime_shutdown"
    with runtime_stop_reason_context(harvest_reason):
        return _electron_retire_local_shutdown_harvest(
            lang,
            source=source,
            stopped_chat_room_rounds=stopped_chat_room_rounds,
            stopped_chat_turns=stopped_chat_turns,
            stopped_source_collection_runs=stopped_source_collection_runs,
            stopped_evolution_runs=stopped_evolution_runs,
        )


def _electron_retire_local_shutdown_harvest(
    lang: str,
    *,
    source: str = "electron_retire",
    stopped_chat_room_rounds: list[dict[str, object]] | None = None,
    stopped_chat_turns: list[dict[str, object]] | None = None,
    stopped_source_collection_runs: list[dict[str, object]] | None = None,
    stopped_evolution_runs: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    """``_electron_retire_local_shutdown`` 的原收割函数体，运行在其原因上下文内。"""
    stopped_chat_room_rounds = (
        _stop_active_chat_room_rounds_before_shutdown()
        if stopped_chat_room_rounds is None
        else stopped_chat_room_rounds
    )
    stopped_chat_turns = (
        _stop_active_chat_turns_before_shutdown() if stopped_chat_turns is None else stopped_chat_turns
    )
    stopped_source_collection_runs = (
        _stop_active_source_collection_runs_before_shutdown()
        if stopped_source_collection_runs is None
        else stopped_source_collection_runs
    )
    stopped_evolution_runs = (
        _stop_active_evolution_runs_before_shutdown() if stopped_evolution_runs is None else stopped_evolution_runs
    )
    _schedule_local_backend_exit()
    _record_shutdown_event(
        "runtime.shutdown.accepted",
        message="Electron retire accepted; local backend exit scheduled.",
        outcome="accepted",
        fields=_shutdown_event_fields(
            mode="local_retire",
            source=source,
            stopped_chat_room_rounds=stopped_chat_room_rounds,
            stopped_chat_turns=stopped_chat_turns,
            stopped_source_collection_runs=stopped_source_collection_runs,
            stopped_evolution_runs=stopped_evolution_runs,
        ),
    )
    return {
        "accepted": True,
        "mode": "local_retire",
        "message": text_for(
            lang,
            zh="正在关闭本地后端服务。",
            en="Shutting down the local backend service.",
        ),
        "chatTurns": stopped_chat_turns,
        "chatRoomRounds": stopped_chat_room_rounds,
        "sourceCollectionRuns": stopped_source_collection_runs,
        "evolutionRuns": stopped_evolution_runs,
    }


def _delegated_window_close_response(*, lang: str, source: str) -> dict[str, object]:
    """Idempotent answer for a window-level close under an Electron-owned queue.

    The Electron close transaction owns the actual window close; the backend
    neither spawns the daemon nor enqueues close_workbench. Responses within
    the dedupe TTL are reused verbatim so retry storms stay cheap.
    """

    dedupe_key = f"{source}:0"
    now_monotonic = time.monotonic()
    with _WINDOW_CLOSE_DEDUPE_LOCK:
        cached = _WINDOW_CLOSE_DEDUPE.get(dedupe_key)
        if cached is not None and now_monotonic - cached[0] <= _WINDOW_CLOSE_DEDUPE_TTL_SECONDS:
            return dict(cached[1])
    response = {
        "accepted": True,
        "mode": "electron_window_close",
        "delegatedTo": "electron_close_transaction",
        "message": text_for(
            lang,
            zh="窗口关闭由桌面端关闭事务负责，本次请求无需重复处理。",
            en="Window close is owned by the desktop close transaction; no further action is needed here.",
        ),
        "chatTurns": [],
        "chatRoomRounds": [],
        "sourceCollectionRuns": [],
        "evolutionRuns": [],
    }
    _record_shutdown_event(
        "runtime.shutdown.window_close_delegated",
        message="Window-level close delegated to the Electron close transaction.",
        outcome="accepted",
        fields={"source": source, "mode": "electron_window_close"},
    )
    with _WINDOW_CLOSE_DEDUPE_LOCK:
        _WINDOW_CLOSE_DEDUPE[dedupe_key] = (now_monotonic, dict(response))
    return response


def request_runtime_restart() -> dict[str, object]:
    """Request a managed workbench restart through the runtime manager.

    When Electron owns the main-line queue the desktop control plane owns
    restart writes (ADR 0009). Spawning the daemon and enqueueing
    restart_workbench here would double-write against the CLI/desktop restart
    path, so the request is answered with an idempotent delegation result
    instead; the legacy managed path still applies without an Electron owner.
    """

    lang = get_web_language()
    observed_active_work_runs = _restart_guard_active_work_runs()
    _record_restart_event(
        "runtime.restart.requested",
        message="Runtime restart requested from web UI.",
        fields={
            "source": "web_ui",
            "activeWorkCount": len(observed_active_work_runs),
            "activeWorkKinds": _active_work_kinds(observed_active_work_runs),
        },
    )
    # A normal restart request must be side-effect free when work is active.
    # The explicit Launcher force path owns stopping or cancelling that work.
    active_work_runs = observed_active_work_runs
    if active_work_runs:
        force_channel_hint = _lifecycle_force_channel_hint(lang)
        _record_restart_event(
            "runtime.restart.blocked_active_work",
            message="Runtime restart blocked by active work.",
            outcome="blocked",
            level="warning",
            fields={
                "source": "web_ui",
                "activeWorkCount": len(active_work_runs),
                "activeWorkKinds": _active_work_kinds(active_work_runs),
                "activeWorkRuns": active_work_runs[:8],
                "forceAvailable": True,
                "forceChannelHint": force_channel_hint,
            },
        )

        raise RuntimeRestartActiveWorkBlocked(
            _lifecycle_active_work_block_message("restart", lang),
            active_work_runs[:8],
            force_available=True,
            force_channel_hint=force_channel_hint,
        )

    stopped_chat_room_rounds: list[dict[str, object]] = []
    stopped_chat_turns: list[dict[str, object]] = []
    stopped_source_collection_runs: list[dict[str, object]] = []
    stopped_evolution_runs: list[dict[str, object]] = []

    if electron_owns_main_line_queue():
        _record_restart_event(
            "runtime.restart.delegated_to_electron",
            message="Runtime restart delegated to the Electron control plane.",
            outcome="accepted",
            fields={"source": "web_ui", "mode": "electron_restart_delegated"},
        )
        return {
            "accepted": True,
            "mode": "electron_restart_delegated",
            "commandId": "",
            "message": text_for(
                lang,
                zh="工作台重启由桌面控制台负责，请使用桌面托盘或 Launcher 的重启入口。",
                en="Workbench restart is owned by the desktop control plane. Use the desktop tray or the Launcher restart control.",
            ),
            "chatTurns": [],
            "chatRoomRounds": [],
            "sourceCollectionRuns": [],
            "evolutionRuns": [],
        }

    try:
        ensure_daemon_running()
        command = submit_command(
            "restart_workbench",
            args={"reason": "web_restart_button", "source": "web_ui", "noBrowser": False},
            requested_by="web_ui",
        )
    except Exception as exc:
        _record_restart_event(
            "runtime.restart.failed",
            message="Runtime restart could not be queued through runtime manager.",
            outcome="failed",
            level="error",
            fields=_restart_event_fields(
                mode="runtime_manager",
                stopped_chat_room_rounds=stopped_chat_room_rounds,
                stopped_chat_turns=stopped_chat_turns,
                stopped_source_collection_runs=stopped_source_collection_runs,
                stopped_evolution_runs=stopped_evolution_runs,
                active_work_runs=active_work_runs,
            )
            | {"errorType": type(exc).__name__, "errorMessage": str(exc)},
        )
        raise

    command_id = str(command.get("commandId") or "")
    _record_restart_event(
        "runtime.restart.accepted",
        message="Runtime restart queued through runtime manager.",
        outcome="accepted",
        fields=_restart_event_fields(
            mode="runtime_manager",
            stopped_chat_room_rounds=stopped_chat_room_rounds,
            stopped_chat_turns=stopped_chat_turns,
            stopped_source_collection_runs=stopped_source_collection_runs,
            stopped_evolution_runs=stopped_evolution_runs,
            active_work_runs=active_work_runs,
        )
        | {"commandId": command_id},
    )
    return {
        "accepted": True,
        "mode": "runtime_manager",
        "commandId": command_id,
        "message": text_for(
            lang,
            zh="正在安全重启工作台。运行时管理器会先停稳旧后端，再重新拉起前后端。",
            en="Restarting the workbench safely. The runtime manager will stop the old backend before starting it again.",
        ),
        "chatTurns": stopped_chat_turns,
        "chatRoomRounds": stopped_chat_room_rounds,
        "sourceCollectionRuns": stopped_source_collection_runs,
        "evolutionRuns": stopped_evolution_runs,
    }


def _record_shutdown_event(
    event_code: str,
    *,
    message: str,
    outcome: str = "observed",
    level: str = "info",
    fields: dict[str, object] | None = None,
) -> None:
    try:
        record_runtime_scene_event(
            "runtime",
            "shutdown",
            event_code,
            message=message,
            level=level,
            outcome=outcome,
            fields=fields or {},
            lifecycle=True,
        )
    except Exception:
        return


def _record_restart_event(
    event_code: str,
    *,
    message: str,
    outcome: str = "observed",
    level: str = "info",
    fields: dict[str, object] | None = None,
) -> None:
    try:
        record_runtime_scene_event(
            "runtime",
            "restart",
            event_code,
            message=message,
            level=level,
            outcome=outcome,
            fields=fields or {},
            lifecycle=True,
        )
    except Exception:
        return


def _record_runtime_summary_event(
    event_code: str,
    *,
    message: str,
    outcome: str = "observed",
    level: str = "info",
    fields: dict[str, object] | None = None,
) -> None:
    try:
        record_runtime_scene_event(
            "runtime",
            "summary",
            event_code,
            message=message,
            level=level,
            outcome=outcome,
            fields=fields or {},
            lifecycle=True,
        )
    except Exception:
        return


def _shutdown_event_fields(
    *,
    mode: str,
    stopped_chat_room_rounds: list[dict[str, object]],
    stopped_chat_turns: list[dict[str, object]],
    stopped_source_collection_runs: list[dict[str, object]],
    stopped_evolution_runs: list[dict[str, object]],
    source: str = "web_ui",
) -> dict[str, object]:
    return {
        "source": source or "web_ui",
        "mode": mode,
        "chatRoomRoundCount": len(stopped_chat_room_rounds),
        "chatTurnCount": len(stopped_chat_turns),
        "sourceCollectionRunCount": len(stopped_source_collection_runs),
        "evolutionRunCount": len(stopped_evolution_runs),
        "chatRoomRoundStatuses": _status_counts(stopped_chat_room_rounds),
        "chatTurnStatuses": _status_counts(stopped_chat_turns),
        "sourceCollectionRunStatuses": _status_counts(stopped_source_collection_runs),
        "evolutionRunStatuses": _status_counts(stopped_evolution_runs),
        "evolutionRunKinds": sorted(
            {
                str(item.get("kind") or "").strip()
                for item in stopped_evolution_runs
                if str(item.get("kind") or "").strip()
            }
        ),
    }


def _restart_event_fields(
    *,
    mode: str,
    stopped_chat_room_rounds: list[dict[str, object]],
    stopped_chat_turns: list[dict[str, object]],
    stopped_source_collection_runs: list[dict[str, object]],
    stopped_evolution_runs: list[dict[str, object]],
    active_work_runs: list[dict[str, str]] | None = None,
) -> dict[str, object]:
    active_work_runs = active_work_runs or []
    return {
        "source": "web_ui",
        "mode": mode,
        "activeWorkCount": len(active_work_runs),
        "activeWorkKinds": _active_work_kinds(active_work_runs),
        "chatRoomRoundCount": len(stopped_chat_room_rounds),
        "chatTurnCount": len(stopped_chat_turns),
        "sourceCollectionRunCount": len(stopped_source_collection_runs),
        "evolutionRunCount": len(stopped_evolution_runs),
        "chatRoomRoundStatuses": _status_counts(stopped_chat_room_rounds),
        "chatTurnStatuses": _status_counts(stopped_chat_turns),
        "sourceCollectionRunStatuses": _status_counts(stopped_source_collection_runs),
        "evolutionRunStatuses": _status_counts(stopped_evolution_runs),
        "evolutionRunKinds": sorted(
            {
                str(item.get("kind") or "").strip()
                for item in stopped_evolution_runs
                if str(item.get("kind") or "").strip()
            }
        ),
    }


def _status_counts(items: list[dict[str, object]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        status = str(item.get("status") or "unknown").strip() or "unknown"
        counts[status] = counts.get(status, 0) + 1
    return counts


def _active_work_kinds(items: list[dict[str, str]]) -> list[str]:
    return sorted({str(item.get("kind") or "").strip() for item in items if str(item.get("kind") or "").strip()})


def _lifecycle_active_work_block_message(action: str, lang: str) -> str:
    if action == "restart":
        return text_for(
            lang,
            zh="有进行中的任务，无法重启 Vibelution。请等待任务完成或先停止任务。",
            en="Vibelution cannot restart while work is active. Wait for it to finish or stop the task first.",
        )
    return text_for(
        lang,
        zh="有进行中的任务，无法停止 Vibelution。请等待任务完成或先停止任务。",
        en="Vibelution cannot stop while work is active. Wait for it to finish or stop the task first.",
    )


def _lifecycle_force_channel_hint(lang: str) -> str:
    return text_for(
        lang,
        zh="普通停止或重启不会中断活跃任务；操作员可通过 Launcher 明确确认强制停止/重启。",
        en="Normal stop or restart will not interrupt active work; an operator can explicitly confirm a forced stop or restart through the Launcher.",
    )


def _run_with_bounded_wait(
    fn,
    *,
    timeout_seconds: float,
) -> tuple[bool, object, BaseException | None]:
    """Run ``fn()`` on a daemon worker and wait at most ``timeout_seconds``.

    Returns ``(completed, value, error)``. On timeout the worker is abandoned
    as a daemon thread: the control plane never waits indefinitely on a wedged
    data-plane stop channel.
    """

    bound = max(0.05, float(timeout_seconds))
    finished = threading.Event()
    result: list[object] = []
    error: list[BaseException] = []

    def _worker() -> None:
        try:
            result.append(fn())
        except BaseException as exc:  # surfaced to the caller below
            error.append(exc)
        finally:
            finished.set()

    worker = threading.Thread(target=_worker, name="runtime-lifecycle-harvest", daemon=True)
    worker.start()
    if not finished.wait(bound):
        return False, None, None
    if error:
        return True, None, error[0]
    return True, (result[0] if result else None), None


def _remaining_harvest_seconds(deadline: float) -> float:
    return max(0.05, min(SHUTDOWN_HARVEST_ITEM_WAIT_SECONDS, float(deadline) - time.monotonic()))


def _restart_guard_active_work_runs() -> list[dict[str, str]]:
    """Return active work that should block an unconfirmed destructive restart."""

    try:
        active = _active_work_runs(_work_run_summary(), ignore_exited_chat_owners=True)
    except Exception:
        active = []
    if active:
        from core.runtime_manager.research_work import workbench_blockers
        active = workbench_blockers(active)
        if active:
            return active

    try:
        chat_runs = list_active_session_work_runs()
    except Exception:
        return []

    guarded: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for run in chat_runs:
        if not isinstance(run, dict):
            continue
        item = _active_work_run_item("chat_turn", run, ignore_exited_chat_owners=True)
        if not item:
            continue
        key = (item["kind"], item["runId"] or item["sessionId"])
        if key not in seen:
            seen.add(key)
            guarded.append(item)
    return guarded


def _can_use_managed_launcher_shutdown() -> bool:
    return os.name == "nt" and LAUNCHER_SCRIPT_PATH.exists() and LAUNCHER_STATE_PATH.exists()


def _spawn_managed_launcher_shutdown() -> None:
    LAUNCHER_SHUTDOWN_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    with LAUNCHER_SHUTDOWN_LOG_PATH.open("a", encoding="utf-8") as log_file:
        log_file.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] requesting managed shutdown\n")
        log_file.flush()
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(LAUNCHER_SCRIPT_PATH),
                "-Action",
                "stop",
            ],
            cwd=str(PROJECT_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=log_file,
            creationflags=creationflags,
        )


def _record_pytest_hard_exit_skip(kind: str) -> None:
    current_test = os.environ.get("PYTEST_CURRENT_TEST", "")
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    try:
        log_path = Path(tempfile.gettempdir()) / "vibelution_pytest_hard_exit_skips.log"
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(
                f"{time.strftime('%Y-%m-%dT%H:%M:%S')} worker={worker} kind={kind} test={current_test}\n"
            )
    except OSError:
        pass


def _schedule_local_backend_exit(delay_seconds: float = 0.35) -> None:
    # 测试在进程内（TestClient）触达 shutdown 接受路径时，os._exit 会当场杀掉
    # pytest/xdist worker，控制器随即死等已死节点、整套悬挂。判据只看本进程
    # 是否加载过 pytest（子进程不继承），真产品进程与测试拉起的后端子进程
    # 仍走原硬退出语义。
    if "pytest" in sys.modules:
        _record_pytest_hard_exit_skip("runtime_service.local_backend_exit")
        return
    from core.web.server_shutdown import schedule_server_shutdown

    if not schedule_server_shutdown(delay_seconds=delay_seconds):
        logger.error("Local backend shutdown cannot be scheduled without an owned Uvicorn server.")
        raise RuntimeError("Local backend shutdown requires an owned Uvicorn server.")


def _load_runtime_state() -> dict:
    try:
        payload = json.loads(_runtime_state_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _runtime_state_path() -> Path:
    return developer_sandbox.route_workspace_path(
        PROJECT_ROOT,
        "runtime",
        "ui_runtime_state.json",
        intent="state",
        seed=True,
    )


def _pid_is_alive(pid: int) -> bool:
    normalized_pid = int(pid or 0)
    if normalized_pid <= 0:
        return False
    try:
        import psutil

        return bool(psutil.pid_exists(normalized_pid))
    except Exception:
        return False


def _parse_snapshot_updated_at(state: dict) -> datetime | None:
    raw = str(state.get("updatedAt") or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


# Runtime Manager refreshes state.json at sub-second cadence while its loop
# runs (DAEMON_LOOP_INTERVAL_SECONDS = 0.45) and on every command, so a
# 15-minute-old snapshot means the writer is gone or the file is orphaned.
# The threshold sits far above any legitimate refresh gap (system suspend,
# heavy load) yet far below the multi-day staleness observed in the field,
# where a dead daemon kept serving workbench pids that no longer existed.
RUNTIME_MANAGER_SNAPSHOT_MAX_AGE_SECONDS = 900


# ui_runtime_state.json is written by the legacy CLI shell (core/ui/cli_ui.py),
# not by the web backend. Days after the CLI closes, the file still holds its
# last usage counters, and the web shell must not present them as current
# usage (field-observed: a six-week-old leftover still fed lastLlmUsage /
# contextUsage / cacheUsage as fallback). Six hours comfortably covers an
# interactive CLI session, including long turns and suspend/resume, while
# rejecting day-scale leftovers. contextCompression deliberately keeps the
# snapshot value — it has no per-turn source — and is not gated here.
RUNTIME_USAGE_STATE_MAX_AGE_SECONDS = 6 * 60 * 60


def _runtime_usage_state(runtime_state: dict) -> dict:
    """Return the CLI runtime state only when its writer is recent enough.

    An empty dict means "no trustworthy fallback": the usage projections then
    yield their neutral values (zeroed usage, ``None`` compositions) instead
    of the last CLI session's counters. A state without any parsable
    ``updated_at`` cannot prove freshness and is treated the same way.
    """

    if not isinstance(runtime_state, dict) or not runtime_state:
        return {}
    updated_at = parse_timestamp_utc(
        runtime_state.get("updated_at") or runtime_state.get("updatedAt")
    )
    if updated_at is None:
        return {}
    age = datetime.now(timezone.utc) - updated_at
    if age > timedelta(seconds=RUNTIME_USAGE_STATE_MAX_AGE_SECONDS):
        return {}
    return runtime_state


def _runtime_manager_workbench_observation_trustworthy(state: dict, manager_pid: int) -> bool:
    """Decide whether the daemon snapshot's workbench observation bits are live evidence.

    Two independent failure modes invalidate them:

    - daemon dead: state.json outlives its writer by days and then only freezes
      stale pids while still claiming ``backendAlive``.
    - snapshot stale: a live daemon refreshes state.json continuously, so an
      ``updatedAt`` older than the threshold means nobody is maintaining it.

    A snapshot that claims backend observation while its ``backendPid`` is
    provably dead is equally falsified (backend crashed after the last write).
    """

    if not project_root_matches(state.get("projectRoot"), PROJECT_ROOT) or int(manager_pid or 0) <= 0:
        return False
    updated_at = _parse_snapshot_updated_at(state)
    if updated_at is None:
        return False
    age = datetime.now(timezone.utc) - updated_at
    if age > timedelta(seconds=RUNTIME_MANAGER_SNAPSHOT_MAX_AGE_SECONDS):
        return False
    workbench = state.get("workbench")
    if isinstance(workbench, dict) and bool(workbench.get("backendObserved")):
        claimed_backend_pid = int(workbench.get("backendPid") or 0)
        if claimed_backend_pid > 0 and not _pid_is_alive(claimed_backend_pid):
            return False
    return True


def _load_runtime_manager_snapshot() -> dict:
    """Return a shell-safe runtime-manager summary without live process inventory."""

    try:
        state = load_runtime_manager_state()
    except Exception:
        state = {}
    if not isinstance(state, dict):
        state = {}
    payload = json.loads(json.dumps(state)) if state else {}
    manager_pid = current_runtime_manager_pid(PROJECT_ROOT)
    payload["daemonRunning"] = manager_pid > 0
    payload["managerPid"] = manager_pid
    payload["runtimeState"] = "running" if manager_pid > 0 else "idle"
    try:
        launcher_state = json.loads(LAUNCHER_STATE_PATH.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        launcher_state = {}
    payload = runtime_state_for_status(
        payload, launcher_state if isinstance(launcher_state, dict) else {}, project_root=PROJECT_ROOT,
    )
    # Unlike the file's pid, this observer already verified the current project.
    payload.update(daemonRunning=manager_pid > 0, managerPid=manager_pid,
                   runtimeState="running" if manager_pid > 0 else "idle")
    payload.setdefault("projectRoot", str(PROJECT_ROOT))
    if not _runtime_manager_workbench_observation_trustworthy(payload, manager_pid):
        # The persisted state.json outlives its daemon (or its backend) and
        # then only carries frozen observation: dead pids advertised as alive.
        # Drop just the live-observation bits; durable lifecycle fields such as
        # desiredState/observedState keep feeding the status lines, and the
        # summary request self-attestation re-observes the live backend below.
        workbench = payload.get("workbench")
        if isinstance(workbench, dict):
            workbench["backendPid"] = 0
            workbench["backendPortOwnerPid"] = 0
            workbench["backendAlive"] = False
            workbench["backendHealthy"] = False
            workbench["backendObserved"] = False
    payload.setdefault("workbench", {})
    payload.setdefault("runtimeManager", {})
    payload.setdefault("residualProcesses", {"count": 0, "items": [], "mode": "not_scanned_for_summary"})
    return payload


def _local_user_name() -> str:
    for key in ("VIBELUTION_USER_NAME", "USERNAME", "USER", "LOGNAME"):
        value = str(os.environ.get(key) or "").strip()
        if value:
            return value
    try:
        return str(getpass.getuser() or "").strip()
    except Exception:
        return ""


def _user_profile_payload(public_config: dict | None) -> dict[str, object]:
    profile = public_config.get("user_profile", {}) if isinstance(public_config, dict) else {}
    if not isinstance(profile, dict):
        profile = {}
    preferences = profile.get("preferences") if isinstance(profile.get("preferences"), list) else []
    return {
        "displayName": str(profile.get("display_name") or "").strip(),
        "bio": str(profile.get("bio") or "").strip(),
        "preferences": [str(item).strip() for item in preferences if str(item).strip()],
        "avatarPreset": str(profile.get("avatar_preset") or "default").strip() or "default",
        "avatarImageUrl": avatar_image_url(profile.get("avatar_image_path")),
    }


def _display_user_name(public_config: dict | None) -> str:
    profile = _user_profile_payload(public_config)
    display_name = str(profile.get("displayName") or "").strip()
    return display_name or _local_user_name()


def _safe_active_session_model_identity(active_session: dict) -> dict[str, str]:
    try:
        return _active_session_model_identity(active_session)
    except Exception as exc:
        _record_runtime_summary_event(
            "runtime.summary.model_identity_failed",
            message="Runtime summary model identity resolution failed; falling back to public config model.",
            outcome="fallback",
            level="warning",
            fields={
                "exceptionType": type(exc).__name__,
                "agentId": str(active_session.get("agentId") or "").strip()
                if isinstance(active_session, dict)
                else "",
            },
        )
        return {}


def _active_session_model_identity(active_session: dict) -> dict[str, str]:
    if not isinstance(active_session, dict):
        return {}
    agent_id = str(active_session.get("agentId") or "").strip()
    if not agent_id:
        return {}
    try:
        from core.llm.agent_runtime import agent_dialogue_model_id
        agent = _runtime_summary_get_agent(agent_id, include_archived=True)
    except Exception:
        return {}
    if not isinstance(agent, dict):
        return {}
    model_id = str(agent_dialogue_model_id(agent) or "").strip()
    if not model_id:
        return {}
    try:
        config = get_config()
        entry = config.llm.model_library.get(model_id)
        if not isinstance(entry, dict):
            return {"modelId": model_id, "agentId": agent_id}
        model_name = str(entry.get("model") or entry.get("label") or model_id).strip() or model_id
        provider_id = str(entry.get("provider_id") or "").strip()
    except Exception:
        return {"model": model_id, "modelId": model_id, "agentId": agent_id}
    return {
        "model": model_name,
        "profile": provider_id,
        "modelId": model_id,
        "agentId": agent_id,
        "modelSource": "active_session_agent_dialogue_model",
        "profileSource": "active_session_agent_dialogue_provider",
    }


def _active_chat_room_round_items() -> list[dict[str, str]]:
    """Active chat room rounds from the WorkRun projection (no room lock).

    Reading the projection is the only way to identify rounds without touching
    ``_CHAT_ROOM_LOCK``, which a wedged round runner can hold forever.
    """

    try:
        summary = _work_run_summary()
    except Exception:
        return []
    active = summary.get("active") if isinstance(summary, dict) else None
    payload = active.get("chat_room_round") if isinstance(active, dict) else None
    if not isinstance(payload, dict) or not _active_work_payload_blocks_lifecycle(payload):
        return []
    run_id = str(payload.get("runId") or payload.get("roundId") or "").strip()
    if not run_id:
        return []
    return [
        {
            "kind": "chat_room_round",
            "runId": run_id,
            "roomId": str(payload.get("roomId") or "").strip(),
        }
    ]


def _active_source_collection_run_items() -> list[dict[str, str]]:
    """Active source collections with the team identity required to stop them."""

    try:
        summary = _work_run_summary()
    except Exception:
        return []
    if not isinstance(summary, dict):
        return []

    candidates: list[dict] = []
    active_items = summary.get("activeItems")
    if isinstance(active_items, dict):
        payloads = active_items.get("source_collection_run")
        if isinstance(payloads, list):
            candidates.extend(item for item in payloads if isinstance(item, dict))
    active = summary.get("active")
    if isinstance(active, dict):
        payload = active.get("source_collection_run")
        if isinstance(payload, dict):
            candidates.append(payload)

    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for payload in candidates:
        if not _active_work_payload_blocks_lifecycle(payload):
            continue
        run_id = str(payload.get("runId") or "").strip()
        if not run_id or run_id in seen:
            continue
        seen.add(run_id)
        items.append(
            {
                "kind": "source_collection_run",
                "runId": run_id,
                "teamId": str(payload.get("teamId") or "").strip(),
            }
        )
    return items


def _stop_active_source_collection_runs_before_shutdown(
    *,
    deadline: float | None = None,
    active_items: list[dict[str, str]] | None = None,
) -> list[dict[str, object]]:
    """Cancel active source searches through their existing owned stop path."""

    if deadline is None:
        deadline = time.monotonic() + SHUTDOWN_HARVEST_TOTAL_WAIT_SECONDS
    active_completed, active_value, active_error = _run_with_bounded_wait(
        _active_source_collection_run_items if active_items is None else lambda: active_items,
        timeout_seconds=_remaining_harvest_seconds(deadline),
    )
    if not active_completed:
        return [
            {
                "kind": "source_collection_run",
                "runId": "",
                "teamId": "",
                "status": "timeout",
                "error": "active_source_collection_read_wait_timeout",
            }
        ]
    if active_error is not None:
        return [
            {
                "kind": "source_collection_run",
                "runId": "",
                "teamId": "",
                "status": "failed",
                "error": f"{type(active_error).__name__}: {active_error}",
            }
        ]

    from core.web.services.team_workflow.source_collection import runs as source_collection_runs

    reason = text_for(
        get_web_language(),
        zh="工作台关闭前停止活跃资料搜集。",
        en="Stopped active source collection before workbench shutdown.",
    )
    stopped: list[dict[str, object]] = []
    for item in active_value or []:
        run_id = str(item.get("runId") or "").strip()
        team_id = str(item.get("teamId") or "").strip()
        record: dict[str, object] = {
            "kind": "source_collection_run",
            "runId": run_id,
            "teamId": team_id,
        }
        if not run_id or not team_id:
            record.update(
                status="skipped",
                error="source_collection_stop_identity_missing",
            )
            stopped.append(record)
            continue
        stop_completed, stop_value, stop_error = _run_with_bounded_wait(
            lambda target_team_id=team_id, target_run_id=run_id: (
                source_collection_runs.stop_source_collection_search(
                    target_team_id,
                    target_run_id,
                    reason=reason,
                )
            ),
            timeout_seconds=_remaining_harvest_seconds(deadline),
        )
        if not stop_completed:
            record.update(status="timeout", error="source_collection_stop_wait_timeout")
        elif stop_error is not None:
            record.update(
                status="failed",
                error=f"{type(stop_error).__name__}: {stop_error}",
            )
        else:
            record.update(
                status="stopped",
                terminalStatus=str((stop_value or {}).get("status") or "cancelled"),
            )
        stopped.append(record)
    return stopped


def _stop_active_chat_room_rounds_before_shutdown(
    *,
    deadline: float | None = None,
    active_items: list[dict[str, str]] | None = None,
) -> list[dict[str, object]]:
    """Stop active chat room rounds with light flags, then bounded persist.

    The persisting stop (``force_stop_active_chat_room_rounds_for_shutdown``)
    takes ``_CHAT_ROOM_LOCK`` and would hang forever behind a deadlocked round
    runner, so it only ever runs under a bounded wait after the lock-free stop
    flag and execution-reservation cancel have been applied. Rounds that
    survive are reported as timeout items for the active-work guard.
    """

    if deadline is None:
        deadline = time.monotonic() + SHUTDOWN_HARVEST_TOTAL_WAIT_SECONDS
    rounds = _active_chat_room_round_items() if active_items is None else active_items
    if not rounds:
        return []

    reason = text_for(
        get_web_language(),
        zh="工作台关闭前停止活跃群聊轮次。",
        en="Stopped active chat room rounds before workbench shutdown.",
    )

    from . import chat_room_service

    records: dict[str, dict[str, object]] = {
        item["runId"]: {
            "kind": "chat_room_round",
            "roomId": item["roomId"],
            "runId": item["runId"],
            "roundId": item["runId"],
            "status": "stopped",
        }
        for item in rounds
    }

    def _apply_light_stops() -> None:
        for item in rounds:
            # Light path: set the round stop flag and cancel any queued
            # execution reservation; neither takes _CHAT_ROOM_LOCK.
            chat_room_service._request_chat_room_round_stop(item["runId"], reason)
            cancel_agent_execution_reservation(item["runId"])

    light_completed, _, light_error = _run_with_bounded_wait(
        _apply_light_stops,
        timeout_seconds=_remaining_harvest_seconds(deadline),
    )
    if not light_completed or light_error is not None:
        detail = (
            "chat_room_round_stop_flag_wait_timeout"
            if not light_completed
            else f"{type(light_error).__name__}: {light_error}"
        )
        for record_payload in records.values():
            record_payload["status"] = "skipped"
            record_payload["error"] = detail
        return list(records.values())

    heavy_completed, heavy_value, heavy_error = _run_with_bounded_wait(
        lambda: chat_room_service.force_stop_active_chat_room_rounds_for_shutdown(reason),
        timeout_seconds=_remaining_harvest_seconds(deadline),
    )
    if not heavy_completed:
        for record_payload in records.values():
            record_payload["status"] = "timeout"
            record_payload["error"] = "chat_room_round_stop_wait_timeout"
        return list(records.values())
    if heavy_error is not None:
        for record_payload in records.values():
            record_payload["status"] = "failed"
            record_payload["error"] = f"{type(heavy_error).__name__}: {heavy_error}"
        return list(records.values())

    for snapshot in heavy_value or []:
        if not isinstance(snapshot, dict):
            continue
        run_id = str(snapshot.get("runId") or snapshot.get("roundId") or "").strip()
        records[run_id] = {
            "kind": "chat_room_round",
            "roomId": str(snapshot.get("roomId") or ""),
            "runId": run_id,
            "roundId": str(snapshot.get("roundId") or run_id),
            "status": str(snapshot.get("status") or "stopped"),
        }
    return [records[key] for key in sorted(records)]


def _stop_active_chat_turns_before_shutdown(
    *,
    deadline: float | None = None,
    persist_partials: bool = False,
    stop_reason: str = "runtime_shutdown",
) -> list[dict[str, object]]:
    """Persist active chat partials before the backend/launcher is closed."""

    if deadline is None:
        deadline = time.monotonic() + SHUTDOWN_HARVEST_TOTAL_WAIT_SECONDS
    active_completed, active_value, active_error = _run_with_bounded_wait(
        list_active_session_work_runs,
        timeout_seconds=_remaining_harvest_seconds(deadline),
    )
    if not active_completed:
        return [
            {
                "kind": "chat_turn",
                "sessionId": "",
                "runId": "",
                "status": "timeout",
                "error": "active_session_work_run_read_wait_timeout",
            }
        ]
    if active_error is not None:
        return [
            {
                "kind": "chat_turn",
                "sessionId": "",
                "runId": "",
                "status": "failed",
                "error": f"{type(active_error).__name__}: {active_error}",
            }
        ]

    stopped: list[dict[str, object]] = []
    seen_session_ids: set[str] = set()
    targets: list[tuple[str, str]] = []
    for run in active_value or []:
        if not isinstance(run, dict):
            continue
        session_id = str(run.get("sessionId") or "").strip()
        if not session_id or session_id in seen_session_ids:
            continue
        seen_session_ids.add(session_id)
        targets.append((session_id, str(run.get("runId") or "").strip()))
    if not targets:
        return []

    # Stop every turn concurrently. Waiting on each turn in sequence let one
    # wedged turn drain the shared harvest budget, so healthy turns behind it
    # timed out too (2026-11-09 restart 503: 3 of 5 turns recorded
    # chat_turn_stop_wait_timeout while the whole harvest spent its 12s budget).
    # Operator restarts pause first: every turn gets a chance to settle at its
    # run_loop step boundary (in-flight model/tool calls finish) within the
    # per-turn budget before the unchanged hard-stop path escalates.
    pause_budget_seconds = (
        restart_pause_boundary_seconds()
        if persist_partials and stop_reason == _RESTART_PAUSE_SOURCE
        else 0.0
    )
    results: dict[str, dict[str, object]] = {}
    results_lock = threading.Lock()

    def _stop_one(session_id: str, run_id: str) -> None:
        entry: dict[str, object] = {
            "kind": "chat_turn",
            "sessionId": session_id,
            "runId": run_id,
        }
        started = time.monotonic()
        try:
            if pause_budget_seconds > 0 and _pause_and_wait_chat_turn_for_restart(
                session_id,
                stop_reason=stop_reason,
                budget_seconds=pause_budget_seconds,
                deadline=deadline,
            ):
                entry.update({"status": "stopped", "pauseBoundary": True})
            elif persist_partials:
                _stop_and_persist_chat_turn_for_restart(session_id, stop_reason=stop_reason)
            else:
                request_stop_session_turn(session_id, stop_reason=stop_reason)
        except BaseException as exc:  # noqa: BLE001 - one turn must not hide the rest
            entry.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
        else:
            entry.setdefault("status", "stopped")
        entry["elapsedMs"] = round((time.monotonic() - started) * 1000, 1)
        with results_lock:
            results[session_id] = entry

    workers = [
        threading.Thread(
            target=_stop_one,
            args=(session_id, run_id),
            name="runtime-lifecycle-harvest-stop",
            daemon=True,
        )
        for session_id, run_id in targets
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        worker.join(timeout=remaining)

    with results_lock:
        settled = dict(results)
    for session_id, run_id in targets:
        entry = settled.get(session_id)
        if entry is None:
            entry = {
                "kind": "chat_turn",
                "sessionId": session_id,
                "runId": run_id,
                "status": "timeout",
                "error": "chat_turn_stop_wait_timeout",
            }
        stopped.append(entry)
    return stopped


def _pause_and_wait_chat_turn_for_restart(
    session_id: str,
    *,
    stop_reason: str,
    budget_seconds: float,
    deadline: float,
) -> bool:
    """Ask the active turn to pause at its step boundary and wait for settle.

    Returns True only when the turn's journal carries a terminal event within
    the per-turn budget (bounded by the shared harvest deadline) — the worker
    settled the turn itself through the ordinary stopped path. Any failure to
    request the pause returns False so the caller escalates to the unchanged
    hard-stop path; a worker result that lands after that escalation is
    discarded by the terminal guard, exactly as before.
    """

    from . import session_service
    from core.chat.turn_journal import turn_has_terminal_event

    try:
        controller = session_service._get_session_turn_control(session_id)
    except Exception:
        return False
    if controller is None:
        return False
    turn_id = str(getattr(controller, "turn_id", "") or "").strip()
    if not turn_id:
        return False
    try:
        accepted = request_pause_session_turn(session_id, reason=stop_reason)
    except Exception:
        return False
    if not accepted:
        return False
    # Reserve the existing per-item allowance for saving partials and the
    # mandatory active-work readback, even if other owners already took time.
    poll_deadline = min(
        deadline - SHUTDOWN_HARVEST_ITEM_WAIT_SECONDS,
        time.monotonic() + max(0.0, float(budget_seconds)),
    )
    while True:
        try:
            if turn_has_terminal_event(session_service.PROJECT_ROOT, session_id, turn_id):
                return True
        except Exception:
            return False
        remaining = poll_deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(_RESTART_PAUSE_SETTLE_POLL_SECONDS, remaining))


def _stop_and_persist_chat_turn_for_restart(
    session_id: str, *, stop_reason: str = "runtime_shutdown",
) -> None:
    """Seal the current turn through the existing journal interruption owner."""
    from . import session_service

    # Admission precedes chat-state persistence throughout the native chain.
    # Keep the stopped identity pinned across the stop ACK and persistence;
    # neither a queue drain nor a new submit may replace it in between.
    with session_service._session_submit_admit_lock(session_id):
        request_stop_session_turn(session_id, fast_ack=True, stop_reason=stop_reason)
        controller = session_service._get_session_turn_control(session_id)
        if controller is None:
            return
        snapshot = controller.snapshot()
        turn_id = str(snapshot.get("turnId") or controller.turn_id)
        if not session_service._is_session_turn_current(session_id, turn_id):
            return
        # The owner also repairs a prior stop whose Journal write succeeded
        # before a projection failed. A terminal precheck would skip that retry.
        session_service._persist_session_interrupted_snapshot(
            session_id, snapshot, lang=get_web_language(),
        )
        session_service._set_session_running(session_id, False, turn_id=turn_id)
        controller.mark_released_to_user()


def _stop_active_evolution_runs_before_shutdown(
    *,
    deadline: float | None = None,
) -> list[dict[str, object]]:
    """Release active evolution leases before closing the workbench."""

    if deadline is None:
        deadline = time.monotonic() + SHUTDOWN_HARVEST_TOTAL_WAIT_SECONDS
    stopped: list[dict[str, object]] = []
    reason = text_for(
        get_web_language(),
        zh="工作台关闭前释放活跃进化任务。",
        en="Released active evolution work before workbench shutdown.",
    )

    for kind, stopper in (
        ("self_evolution_run", _force_cancel_self_evolution_for_shutdown),
        ("supervised_evolution_run", _force_cancel_supervised_evolution_for_shutdown),
        ("supervised_worktree_evolution_run", _force_cancel_supervised_worktree_evolution_for_shutdown),
    ):
        stopper_completed, stopper_value, stopper_error = _run_with_bounded_wait(
            lambda target_stopper=stopper: target_stopper(reason),
            timeout_seconds=_remaining_harvest_seconds(deadline),
        )
        if not stopper_completed:
            stopped.append(
                {
                    "kind": kind,
                    "runId": "",
                    "status": "timeout",
                    "error": "evolution_stop_wait_timeout",
                }
            )
            continue
        if stopper_error is not None:
            stopped.append(
                {
                    "kind": kind,
                    "runId": "",
                    "status": "failed",
                    "error": f"{type(stopper_error).__name__}: {stopper_error}",
                }
            )
            continue
        for snapshot in stopper_value or []:
            if not isinstance(snapshot, dict):
                continue
            stopped.append(
                {
                    "kind": kind,
                    "runId": str(snapshot.get("runId") or ""),
                    "status": str(snapshot.get("status") or ""),
                }
            )
    return stopped


def _force_cancel_self_evolution_for_shutdown(reason: str) -> list[dict[str, object]]:
    from . import self_evolution_control_service

    return list(self_evolution_control_service.force_cancel_active_self_evolution_runs_for_shutdown(reason))


def _force_cancel_supervised_evolution_for_shutdown(reason: str) -> list[dict[str, object]]:
    from . import supervised_control_service

    return list(supervised_control_service.force_cancel_active_supervised_runs_for_shutdown(reason))


def _force_cancel_supervised_worktree_evolution_for_shutdown(reason: str) -> list[dict[str, object]]:
    from . import supervised_worktree_evolution_service

    return list(supervised_worktree_evolution_service.force_cancel_active_supervised_worktree_runs_for_shutdown(reason))


def _active_runtime_task_cards() -> list[dict[str, Any]]:
    """Running runtime-task cards read from the same snapshot as work runs.

    The title bar adds these to the work-run projection it already renders.
    Fetching them from a second endpoint let the two land on different beats,
    so the badge kept disagreeing with the menu built from the same data.
    """

    try:
        from .runtime_task_query_service import default_query_service

        return default_query_service().active_cards()
    except Exception:
        logger.debug("runtime task cards unavailable for summary", exc_info=True)
        return []


def _work_run_summary() -> dict[str, dict[str, dict | None]]:
    from core.runtime_manager.formal_review_work import summary as formal_review_summary
    from core.runtime_manager.research_work import research_activity
    research: dict[str, list[dict[str, str]]] = {}
    for item in research_activity():
        research.setdefault(item["kind"], []).append(item)
    formal_review = formal_review_summary()
    chat = _safe_load_chat_turn_work_run_summary()
    chat_room = _safe_load_chat_room_work_run_summary()
    source_collection = _safe_load_source_collection_work_run_summary()
    self_active = _safe_load_evolution_work_run("self", active=True)
    self_latest = _safe_load_evolution_work_run("self", active=False)
    supervised_active = _safe_load_evolution_work_run("supervised", active=True)
    supervised_latest = _safe_load_evolution_work_run("supervised", active=False)
    supervised_worktree_active = _safe_load_supervised_worktree_work_run(active=True)
    supervised_worktree_latest = _safe_load_supervised_worktree_work_run(active=False)
    autonomous_self_active = _safe_load_autonomous_self_evolution_work_run(active=True)
    autonomous_self_latest = _safe_load_autonomous_self_evolution_work_run(active=False)
    return {
        "active": {
            "formal_review": formal_review.get("active"),
            "chat_turn": chat.get("active"),
            "chat_room_round": chat_room.get("active"),
            "self_evolution_run": self_active,
            "self_evolution_autonomous_loop": autonomous_self_active,
            "supervised_evolution_run": supervised_active,
            "supervised_worktree_evolution_run": supervised_worktree_active,
            "source_collection_run": source_collection.get("active"),
        },
        "latest": {
            "formal_review": formal_review.get("latest"),
            "chat_turn": chat.get("latest"),
            "chat_room_round": chat_room.get("latest"),
            "self_evolution_run": self_latest,
            "self_evolution_autonomous_loop": autonomous_self_latest,
            "supervised_evolution_run": supervised_latest,
            "supervised_worktree_evolution_run": supervised_worktree_latest,
            "source_collection_run": source_collection.get("latest"),
        },
        "activeItems": {
            **research,
            "formal_review": formal_review.get("activeItems", []),
            "chat_turn": [
                item for item in (chat.get("activeItems") or [])
                if isinstance(item, dict)
            ],
            "chat_room_round": [
                item for item in (chat_room.get("activeItems") or [])
                if isinstance(item, dict)
            ],
            "source_collection_run": [
                item for item in (source_collection.get("activeItems") or [])
                if isinstance(item, dict)
            ],
        },
    }


def _safe_load_chat_turn_work_run_summary() -> dict[str, object]:
    try:
        payload = load_chat_turn_work_run_summary()
    except Exception:
        return {"active": None, "latest": None, "activeItems": []}
    if not isinstance(payload, dict):
        return {"active": None, "latest": None, "activeItems": []}
    return {
        "active": payload.get("active") if isinstance(payload.get("active"), dict) else None,
        "latest": payload.get("latest") if isinstance(payload.get("latest"), dict) else None,
        "activeItems": [
            item for item in list(payload.get("activeItems") or [])
            if isinstance(item, dict)
        ],
    }


def _safe_load_chat_room_work_run_summary() -> dict[str, dict | None]:
    try:
        from . import chat_room_service

        payload = chat_room_service.load_chat_room_work_run_summary()
    except Exception:
        return {"active": None, "latest": None}
    if not isinstance(payload, dict):
        return {"active": None, "latest": None}
    return {
        "active": payload.get("active") if isinstance(payload.get("active"), dict) else None,
        "latest": payload.get("latest") if isinstance(payload.get("latest"), dict) else None,
    }


def _safe_load_source_collection_work_run_summary() -> dict[str, object]:
    # The shell polls this before the first turn. Avoid importing research
    # workflows when neither the index nor the fallback snapshot store exists.
    # Never cache absence: a collection may start between any two polls.
    store = work_run_store.WorkRunStore(root=work_run_store.WORK_RUNS_DIR)
    kind = "source_collection_run"
    try:
        if not store.index_path(kind).exists() and not store.runs_dir(kind).exists():
            return {"active": None, "latest": None, "activeItems": []}
    except OSError:
        # An inconclusive probe must still go through the regular reader.
        pass
    try:
        from . import team_workflow_orchestration_service

        payload = team_workflow_orchestration_service.load_source_collection_work_run_summary()
    except Exception:
        return {"active": None, "latest": None, "activeItems": []}
    if not isinstance(payload, dict):
        return {"active": None, "latest": None, "activeItems": []}
    return {
        "active": payload.get("active") if isinstance(payload.get("active"), dict) else None,
        "latest": payload.get("latest") if isinstance(payload.get("latest"), dict) else None,
        "activeItems": [
            item for item in list(payload.get("activeItems") or [])
            if isinstance(item, dict)
        ],
    }


def _safe_load_evolution_work_run(kind: str, *, active: bool) -> dict | None:
    try:
        payload = (
            load_evolution_active_run_snapshot(kind)
            if active
            else load_evolution_latest_run_snapshot(kind)
        )
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    return _decorate_evolution_work_run_snapshot(payload, kind=kind)


def _decorate_evolution_work_run_snapshot(payload: dict, *, kind: str) -> dict:
    decorated = dict(payload)
    if kind == "self":
        decorated.setdefault("runKind", "self_evolution_run")
    elif kind == "supervised":
        decorated.setdefault("runKind", "supervised_evolution_run")
    leases = leases_for_snapshot(decorated)
    if leases:
        decorated["leases"] = leases
    return decorated


def _safe_load_supervised_worktree_work_run(*, active: bool) -> dict | None:
    try:
        from . import supervised_worktree_evolution_service

        payload = (
            supervised_worktree_evolution_service.get_active_supervised_worktree_run()
            if active
            else _latest_supervised_worktree_snapshot()
        )
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    decorated = dict(payload)
    leases = leases_for_snapshot(decorated)
    if leases:
        decorated["leases"] = leases
    return decorated


def _latest_supervised_worktree_snapshot() -> dict | None:
    from . import supervised_worktree_evolution_service

    runs = supervised_worktree_evolution_service.list_supervised_worktree_runs(limit=1)
    return runs[0] if runs else None


def _safe_load_autonomous_self_evolution_work_run(*, active: bool) -> dict | None:
    try:
        from . import self_evolution_autonomous_loop_orchestrator

        payload = (
            self_evolution_autonomous_loop_orchestrator.get_active_autonomous_self_evolution_run()
            if active
            else self_evolution_autonomous_loop_orchestrator.get_latest_autonomous_self_evolution_run()
        )
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if active and str(payload.get("status") or "").strip().lower() == "awaiting_user_approval":
        return None
    decorated = dict(payload)
    leases = leases_for_snapshot(decorated)
    if leases:
        decorated["leases"] = leases
    return decorated


def _workbench_payload(lang: str, runtime_manager: dict) -> dict[str, object]:
    workbench = runtime_manager.get("workbench") if isinstance(runtime_manager, dict) else {}
    if not isinstance(workbench, dict):
        workbench = {}
    desktop_window = desktop_session_store.latest_active_workbench_projection()
    if not desktop_window:
        desktop_window = desktop_session_store.latest_active_window_provider_projection(
            workspace_root=str(PROJECT_ROOT)
        )
    if desktop_window:
        # Electron is the managed workbench frontend. Its session evidence
        # supersedes the legacy browser-process probe, which cannot observe
        # Electron and would otherwise leave the shell in partial state.
        workbench = {**workbench, **desktop_window}

    desired_state = str(workbench.get("desiredState") or "closed").strip() or "closed"
    observed_state = str(workbench.get("observedState") or "closed").strip() or "closed"
    session_role = str(workbench.get("sessionRole") or "workbench").strip() or "workbench"
    phase = str(workbench.get("phase") or "steady").strip() or "steady"
    project_window_alive = bool(workbench.get("browserWindowAlive"))
    window_managed = bool(workbench.get("windowManaged"))
    window_provider = str(workbench.get("windowProvider") or "").strip()
    desktop_session_id = str(workbench.get("desktopSessionId") or "").strip()
    electron_window_expected = bool(window_provider == "electron" or desktop_session_id)
    active_close_transaction = (
        lifecycle_intent_store.latest_active_workbench_close_transaction_for_session(desktop_session_id)
        if desktop_session_id
        else {}
    )
    if (
        project_window_alive
        and window_managed
        and electron_window_expected
        and desired_state == "closed"
        and not active_close_transaction
    ):
        # The current Electron window is newer lifecycle evidence than a
        # stopped Runtime Manager's persisted desiredState=closed snapshot.
        desired_state = "open"
        if observed_state == "open" and phase != "failed":
            phase = "steady"
    failure_message = str(workbench.get("failureMessage") or "").strip()
    if not failure_message:
        # Preserve lifecycle failures stored only on lastError (older reconcile paths).
        last_error = runtime_manager.get("lastError") if isinstance(runtime_manager, dict) else {}
        if isinstance(last_error, dict):
            err_scope = str(last_error.get("scope") or "").strip()
            err_message = str(last_error.get("message") or "").strip()
            if err_message and (
                phase == "failed"
                or err_scope
                in {
                    "open_workbench",
                    "close_workbench",
                    "force_close_workbench",
                    "restart_workbench",
                    "hot_restart_workbench",
                    "toggle_workbench",
                }
            ):
                failure_message = err_message
    lifecycle_consistency = str(workbench.get("lifecycleConsistency") or "consistent").strip() or "consistent"
    if (
        desktop_window
        and bool(desktop_window.get("windowManaged"))
        and lifecycle_consistency == "browser_missing"
    ):
        lifecycle_consistency = "consistent"
    frontend_orphaned = bool(workbench.get("frontendOrphaned")) or lifecycle_consistency == "orphaned_browser"
    browser_missing = bool(
        lifecycle_consistency == "browser_missing"
        or (
            observed_state == "partial"
            and bool(workbench.get("browserManaged", True))
            and not bool(workbench.get("browserWindowAlive"))
            and bool(workbench.get("backendObserved"))
        )
    )

    if frontend_orphaned:
        status_line = failure_message or text_for(
            lang,
            zh="前端窗口仍在，但后端服务已经离线。",
            en="The frontend window is still open, but the backend service is offline.",
        )
    elif phase == "failed":
        status_line = failure_message or text_for(
            lang,
            zh="工作台生命周期遇到了错误。",
            en="The workbench lifecycle hit an error.",
        )
    elif desired_state == "closed" and observed_state != "closed":
        status_line = text_for(
            lang,
            zh="正在关闭工作台。",
            en="The runtime manager is closing the workbench.",
        )
    elif browser_missing:
        status_line = text_for(
            lang,
            zh="工作台窗口已关闭，后端仍在运行。",
            en="The workbench window is closed, but the backend is still running.",
        )
    elif desired_state == "open" and observed_state != "open":
        status_line = text_for(
            lang,
            zh="正在打开工作台。",
            en="The runtime manager is opening the workbench.",
        )
    elif session_role == "launcher_control_surface":
        status_line = text_for(
            lang,
            zh="Launcher 控制台正在运行，项目生命周期尚未启动。",
            en="The Launcher control surface is running; the project lifecycle has not been started.",
        )
    elif observed_state == "open":
        status_line = text_for(
            lang,
            zh="工作台正在运行。",
            en="The workbench is running.",
        )
    else:
        status_line = text_for(
            lang,
            zh="工作台已关闭。",
            en="The workbench is closed.",
        )

    payload = {
        "desiredState": desired_state,
        "observedState": observed_state,
        "sessionRole": session_role,
        "phase": phase,
        "backendPid": int(workbench.get("backendPid") or 0),
        "browserWindowPid": int(workbench.get("browserWindowPid") or 0),
        "backendAlive": bool(workbench.get("backendAlive")),
        "backendHealthy": bool(workbench.get("backendHealthy")),
        "backendObserved": bool(workbench.get("backendObserved")),
        "backendPort": int(workbench.get("backendPort") or 0),
        "backendPortListening": bool(workbench.get("backendPortListening")),
        "backendPortOwnerPid": int(workbench.get("backendPortOwnerPid") or 0),
        "backendPortOwnerTrusted": bool(workbench.get("backendPortOwnerTrusted")),
        "backendPortConflict": bool(workbench.get("backendPortConflict")),
        "browserWindowAlive": bool(workbench.get("browserWindowAlive")),
        "browserManaged": bool(workbench.get("browserManaged", True)),
        "backendMissing": bool(workbench.get("backendMissing")),
        "frontendOrphaned": frontend_orphaned,
        "lifecycleConsistency": lifecycle_consistency,
        "url": str(workbench.get("url") or "").strip(),
        "lastReason": str(workbench.get("lastReason") or "").strip(),
        "statusLine": status_line,
        "failureMessage": failure_message,
    }
    window_provider = str(workbench.get("windowProvider") or "").strip()
    if window_provider:
        payload["windowProvider"] = window_provider
    if "windowManaged" in workbench:
        payload["windowManaged"] = bool(workbench.get("windowManaged"))
    window_id = int(workbench.get("windowId") or 0)
    if window_id:
        payload["windowId"] = window_id
    renderer_process_id = int(workbench.get("rendererProcessId") or 0)
    if renderer_process_id:
        payload["rendererProcessId"] = renderer_process_id
    payload.update(window_provider_projection(payload))
    return payload


def _observe_backend_from_summary_request(workbench: dict) -> dict:
    """Record first-hand backend evidence from the process answering this request.

    The summary is served by the very backend it describes, so a probe miss
    (daemon snapshot not refreshed, port helper failure, Electron-managed spawn)
    must not downgrade the workbench to "backend missing" while it is visibly
    answering. Only apply while the workbench is expected open and the port is
    not owned by a conflicting process.

    First-hand evidence also outranks a snapshot that claims observation for a
    different pid: a frozen daemon state can advertise long-dead pids as alive
    for days. When the claimed ``backendPid`` does not match this process,
    replace the observation with the identity of the process actually
    answering instead of letting the stale claim suppress the correction.
    """

    bound_port = parse_port(os.environ.get("VIBELUTION_PORT")) or parse_port(os.environ.get("AGENT_WORKBENCH_BACKEND_PORT"))
    if bound_port is not None:
        # The answering backend's launch environment owns its listener endpoint.
        # Do not attach current-process health to a stale snapshot's old port.
        host = str(os.environ.get("VIBELUTION_HOST") or "").strip() or DEFAULT_WORKBENCH_HOST
        if host in {"0.0.0.0", "::", "[::]"}:
            host = DEFAULT_WORKBENCH_HOST
        url_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
        port_changed = int(workbench.get("backendPort") or 0) != bound_port
        workbench = {**workbench, "backendPort": bound_port, "url": f"http://{url_host}:{bound_port}",
                     "backendPortConflict": False if port_changed else bool(workbench.get("backendPortConflict"))}
    if str(workbench.get("desiredState") or "").strip() != "open":
        return workbench
    if bool(workbench.get("backendPortConflict")):
        return workbench
    own_pid = os.getpid()
    claimed_pid = int(workbench.get("backendPid") or 0)
    if claimed_pid == own_pid and bool(workbench.get("backendObserved")) and bool(workbench.get("backendAlive")):
        return workbench
    observed = dict(workbench)
    observed.update(
        {
            "backendObserved": True,
            "backendAlive": True,
            "backendHealthy": True,
            "backendPortListening": True,
            "backendPid": own_pid,
            "backendPortOwnerPid": own_pid,
            "backendPortOwnerTrusted": True,
            "backendObservedSource": "summary_request",
        }
    )
    return observed


def _runtime_lifecycle_proof(lang: str, runtime_manager: dict, workbench: dict, work_runs: dict) -> dict[str, object]:
    verified_at = _utc_now_iso()
    desired_state = str(workbench.get("desiredState") or "closed").strip().lower() or "closed"
    observed_state = str(workbench.get("observedState") or "closed").strip().lower() or "closed"
    session_role = str(workbench.get("sessionRole") or "workbench").strip() or "workbench"
    phase = str(workbench.get("phase") or "steady").strip().lower() or "steady"
    failure_message = str(workbench.get("failureMessage") or "").strip()
    window_provider = str(workbench.get("windowProvider") or "").strip()
    # Electron main owns the lifecycle when it manages the workbench window; a
    # standalone runtime-manager daemon is then optional, not required evidence.
    electron_managed = window_provider == "electron" and bool(workbench.get("windowManaged"))
    manager_running = bool(runtime_manager.get("daemonRunning"))
    manager_pid = int(runtime_manager.get("managerPid") or 0)
    manager_project_root = str(runtime_manager.get("projectRoot") or "").strip()
    project_root_matches = _same_project_root(manager_project_root, str(PROJECT_ROOT))
    runtime_manager_meta = runtime_manager.get("runtimeManager") if isinstance(runtime_manager, dict) else {}
    if not isinstance(runtime_manager_meta, dict):
        runtime_manager_meta = {}
    source_matches = runtime_manager_meta.get("sourceMatches")
    residual_processes = runtime_manager.get("residualProcesses") if isinstance(runtime_manager, dict) else {}
    if not isinstance(residual_processes, dict):
        residual_processes = {}
    residual_items = [item for item in residual_processes.get("items", []) if isinstance(item, dict)]
    residual_count = max(int(residual_processes.get("count") or 0), len(residual_items))
    backend_pid = int(workbench.get("backendPid") or 0)
    backend_port_owner_pid = int(workbench.get("backendPortOwnerPid") or 0)
    backend_port_listening = bool(workbench.get("backendPortListening"))
    backend_port_owner_trusted = bool(workbench.get("backendPortOwnerTrusted"))
    backend_port_conflict = bool(workbench.get("backendPortConflict"))
    backend_alive = bool(workbench.get("backendAlive"))
    backend_healthy = bool(workbench.get("backendHealthy"))
    backend_observed = (
        bool(workbench.get("backendObserved"))
        or (backend_alive and not backend_port_conflict)
        or (backend_healthy and not backend_port_conflict)
        or backend_port_owner_trusted
        or (observed_state in {"open", "partial"} and backend_pid > 0)
    )
    browser_pid = int(workbench.get("browserWindowPid") or 0)
    browser_managed = bool(workbench.get("browserManaged", True))
    browser_window_alive = bool(workbench.get("browserWindowAlive")) or (
        observed_state == "open" and browser_pid > 0
    )
    browser_missing = bool(
        str(workbench.get("lifecycleConsistency") or "").strip().lower() == "browser_missing"
        or (observed_state == "partial" and browser_managed and not browser_window_alive and backend_observed)
    )
    active_work_runs = _active_work_runs(work_runs)
    backend_verified = observed_state in {"open", "partial"} and backend_observed
    backend_closed = desired_state == "closed" and observed_state == "closed" and not backend_observed
    window_verified = observed_state == "open" and (not browser_managed or browser_window_alive)
    window_closed = desired_state == "closed" and observed_state == "closed" and not browser_window_alive
    project_root_state = "verified" if project_root_matches else ("failed" if manager_project_root else "unknown")

    components = [
        {
            "id": "runtime_manager",
            "label": text_for(lang, zh="运行管理器", en="Runtime manager"),
            "state": "verified" if manager_running or electron_managed else "missing",
            "ok": manager_running or electron_managed,
            "requiredForOpen": True,
            "requiredForClosed": False,
            "detail": (
                text_for(lang, zh=f"manager pid {manager_pid}", en=f"manager pid {manager_pid}")
                if manager_running
                else text_for(
                    lang,
                    zh="Electron 主进程代管工作台生命周期。",
                    en="The Electron main process manages the workbench lifecycle.",
                )
                if electron_managed
                else text_for(lang, zh="没有观测到运行管理器进程。", en="No runtime manager process was observed.")
            ),
            "pid": manager_pid,
            "verifiedAt": verified_at,
        },
        {
            "id": "backend",
            "label": text_for(lang, zh="后端服务", en="Backend service"),
            "state": "verified" if backend_verified or backend_closed else ("closing" if desired_state == "closed" else "missing"),
            "ok": backend_verified or backend_closed,
            "requiredForOpen": True,
            "requiredForClosed": True,
            "detail": (
                text_for(lang, zh=f"backend pid {backend_pid}", en=f"backend pid {backend_pid}")
                if backend_verified and backend_pid > 0
                else text_for(lang, zh=f"端口被外部 pid {backend_port_owner_pid} 占用。", en=f"Port is occupied by external pid {backend_port_owner_pid}.")
                if backend_port_conflict and backend_port_owner_pid > 0
                else text_for(lang, zh=f"端口仍被 pid {backend_port_owner_pid} 占用。", en=f"Port is still owned by pid {backend_port_owner_pid}.")
                if not backend_closed and backend_port_owner_pid > 0
                else text_for(lang, zh="后端端口仍在监听。", en="Backend port is still listening.")
                if not backend_closed and backend_port_listening
                else text_for(lang, zh="工作台观测证明后端可达。", en="Workbench observation proves the backend is reachable.")
                if backend_verified
                else text_for(lang, zh="后端已不再被观测为打开。", en="Backend is no longer observed open.")
                if backend_closed
                else text_for(lang, zh="后端未被证明为打开状态。", en="Backend is not proven open.")
            ),
            "pid": backend_pid,
            "verifiedAt": verified_at,
        },
        {
            "id": "workbench_window",
            "label": text_for(lang, zh="工作台窗口", en="Workbench window"),
            "state": "verified" if window_verified or window_closed else ("closing" if desired_state == "closed" else "missing"),
            "ok": window_verified or window_closed,
            "requiredForOpen": True,
            "requiredForClosed": True,
            "detail": text_for(
                lang,
                zh=f"desired={desired_state}, observed={observed_state}, phase={phase}",
                en=f"desired={desired_state}, observed={observed_state}, phase={phase}",
            ),
            "pid": browser_pid,
            "verifiedAt": verified_at,
        },
        {
            "id": "project_root",
            "label": text_for(lang, zh="项目根目录", en="Project root"),
            "state": project_root_state,
            "ok": project_root_matches,
            "requiredForOpen": True,
            "requiredForClosed": False,
            "detail": (
                manager_project_root
                if project_root_matches and manager_project_root
                else text_for(lang, zh="运行管理器未提供项目根目录。", en="Runtime manager did not provide a project root.")
                if not manager_project_root
                else text_for(lang, zh="运行管理器项目根目录与当前仓库不一致。", en="Runtime manager project root does not match this repo.")
            ),
            "pid": 0,
            "verifiedAt": verified_at,
        },
        {
            "id": "active_work_runs",
            "label": text_for(lang, zh="活跃任务", en="Active work runs"),
            "state": "verified" if not active_work_runs else "running",
            "ok": not active_work_runs,
            "requiredForOpen": False,
            "requiredForClosed": True,
            "detail": _active_work_run_detail(lang, active_work_runs),
            "pid": 0,
            "verifiedAt": verified_at,
        },
        {
            "id": "source_freshness",
            "label": text_for(lang, zh="运行器源码", en="Runtime source"),
            "state": "verified" if source_matches is not False else "failed",
            "ok": source_matches is not False,
            "requiredForOpen": False,
            "requiredForClosed": False,
            "detail": (
                text_for(lang, zh="运行器源码签名匹配或未提供签名。", en="Runtime source signature matches or was not provided.")
                if source_matches is not False
                else text_for(lang, zh="运行器源码签名已过期，下一次控制命令需要换代。", en="Runtime source signature is stale; the next control command must replace it.")
            ),
            "pid": 0,
            "verifiedAt": verified_at,
        },
        {
            "id": "residual_processes",
            "label": text_for(lang, zh="残留仓库进程", en="Residual repo processes"),
            "state": "verified" if residual_count == 0 else "running",
            "ok": residual_count == 0,
            "requiredForOpen": False,
            "requiredForClosed": True,
            "detail": _residual_process_detail(lang, residual_items, residual_count),
            "pid": int(residual_items[0].get("pid") or 0) if residual_items else 0,
            "verifiedAt": verified_at,
        },
    ]

    failed = phase == "failed" or bool(failure_message) or any(
        item["state"] == "failed"
        and (
            (desired_state == "open" and bool(item.get("requiredForOpen")))
            or (desired_state == "closed" and bool(item.get("requiredForClosed")))
        )
        for item in components
    )
    if failed:
        overall_state = "failed"
    elif desired_state == "open" and browser_missing:
        overall_state = "partial"
    elif desired_state == "open" and observed_state == "open":
        open_components_ok = (manager_running or electron_managed) and backend_verified and project_root_matches
        overall_state = "ready" if open_components_ok else "partial"
    elif desired_state == "open" and observed_state != "open":
        overall_state = "starting"
    elif desired_state == "closed" and observed_state != "closed":
        overall_state = "closing"
    elif desired_state == "closed" and observed_state == "closed":
        overall_state = "closed" if not active_work_runs and backend_closed and window_closed and residual_count == 0 else "partial"
    else:
        overall_state = "partial"

    overall_label = _lifecycle_overall_label(lang, overall_state)
    return {
        "overallState": overall_state,
        "overallLabel": overall_label,
        "summary": _lifecycle_summary(
            lang,
            overall_state=overall_state,
            desired_state=desired_state,
            observed_state=observed_state,
            active_count=len(active_work_runs),
            failure_message=failure_message,
        ),
        "verifiedAt": verified_at,
        "desiredState": desired_state,
        "observedState": observed_state,
        "sessionRole": session_role,
        "phase": phase,
        "browserManaged": browser_managed,
        "projectRootMatches": project_root_matches,
        "components": components,
        "activeWorkRuns": {
            "count": len(active_work_runs),
            "kinds": [str(item.get("kind") or "") for item in active_work_runs],
            "items": active_work_runs,
        },
        "residualProcesses": {
            "count": residual_count,
            "items": residual_items,
        },
    }


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _same_project_root(left: str, right: str) -> bool:
    if not left:
        return False
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))


def _active_work_runs(work_runs: dict, *, ignore_exited_chat_owners: bool = False) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    active_items = work_runs.get("activeItems") if isinstance(work_runs, dict) else {}
    if isinstance(active_items, dict):
        for kind, payloads in active_items.items():
            if not isinstance(payloads, list):
                continue
            for payload in payloads:
                if not isinstance(payload, dict):
                    continue
                item = _active_work_run_item(str(kind or ""), payload, ignore_exited_chat_owners=ignore_exited_chat_owners)
                key = (item.get("kind") or "", item.get("runId") or "")
                if item and key not in seen:
                    seen.add(key)
                    items.append(item)

    active = work_runs.get("active") if isinstance(work_runs, dict) else {}
    if not isinstance(active, dict):
        return items
    for kind, payload in active.items():
        if not isinstance(payload, dict):
            continue
        item = _active_work_run_item(str(kind or ""), payload, ignore_exited_chat_owners=ignore_exited_chat_owners)
        key = (item.get("kind") or "", item.get("runId") or "")
        if item and key not in seen:
            seen.add(key)
            items.append(item)
    return items


def _active_work_run_item(kind: str, payload: dict, *, ignore_exited_chat_owners: bool = False) -> dict[str, str]:
    if not _active_work_payload_blocks_lifecycle(payload):
        return {}
    if ignore_exited_chat_owners and kind == "chat_turn" and recorded_process_owner_is_gone(
        payload.get("ownerPid"), payload.get("ownerCreateTime")
    ):
        return {}
    run_id = str(payload.get("runId") or payload.get("sessionId") or "").strip()
    status = str(payload.get("status") or payload.get("currentPhase") or "").strip()
    return {
        "kind": kind,
        "runId": run_id,
        "status": status,
        "sessionId": str(payload.get("sessionId") or "").strip(),
    }


def _active_work_payload_blocks_lifecycle(payload: dict) -> bool:
    return work_run_store.active_work_payload_blocks_lifecycle(payload)


def _active_work_run_detail(lang: str, active_work_runs: list[dict[str, str]]) -> str:
    if not active_work_runs:
        return text_for(lang, zh="没有活跃 work run。", en="No active work runs.")
    kinds = ", ".join(item["kind"] for item in active_work_runs if item.get("kind"))
    return text_for(
        lang,
        zh=f"仍有 {len(active_work_runs)} 个活跃任务：{kinds}",
        en=f"{len(active_work_runs)} active work run(s): {kinds}",
    )


def _residual_process_detail(lang: str, residual_items: list[dict], residual_count: int) -> str:
    if residual_count <= 0:
        return text_for(lang, zh="没有观测到当前仓库的残留 workbench 进程。", en="No repo-local residual workbench processes were observed.")
    examples = []
    for item in residual_items[:3]:
        pid = int(item.get("pid") or 0)
        port = int(item.get("port") or 0)
        kind = str(item.get("kind") or "process")
        examples.append(f"{kind} pid={pid}" + (f" port={port}" if port else ""))
    suffix = "; ".join(examples)
    return text_for(
        lang,
        zh=f"仍有 {residual_count} 个当前仓库残留进程：{suffix}",
        en=f"{residual_count} repo-local residual process(es) remain: {suffix}",
    )


def _lifecycle_overall_label(lang: str, state: str) -> str:
    labels = {
        "ready": text_for(lang, zh="已真正开启", en="Proven open"),
        "starting": text_for(lang, zh="正在开启", en="Starting"),
        "closing": text_for(lang, zh="正在关闭", en="Closing"),
        "closed": text_for(lang, zh="已真正关闭", en="Proven closed"),
        "partial": text_for(lang, zh="部分成立", en="Partial"),
        "failed": text_for(lang, zh="异常", en="Failed"),
    }
    return labels.get(state, state)


def _lifecycle_summary(
    lang: str,
    *,
    overall_state: str,
    desired_state: str,
    observed_state: str,
    active_count: int,
    failure_message: str,
) -> str:
    if overall_state == "ready":
        return text_for(
            lang,
            zh="运行管理器、后端、窗口和项目根目录都已对齐，软件可判定为真正开启。",
            en="Runtime manager, backend, window, and project root all agree; the app is proven open.",
        )
    if overall_state == "closed":
        return text_for(
            lang,
            zh="工作台已观测为关闭，且没有活跃任务或同仓库残留进程，可判定为真正关闭。",
            en="Workbench is observed closed and no work runs or repo-local residual processes remain; the app is proven closed.",
        )
    if overall_state == "starting":
        return text_for(
            lang,
            zh="目标状态是开启，但窗口或后端尚未全部观测到。",
            en="Desired state is open, but the backend or window is not fully observed yet.",
        )
    if overall_state == "closing":
        return text_for(
            lang,
            zh="目标状态是关闭，但仍能观测到后端或窗口，关闭尚未完成。",
            en="Desired state is closed, but backend or window evidence still exists; close is not complete.",
        )
    if overall_state == "failed":
        return failure_message or text_for(
            lang,
            zh="生命周期证明中存在失败组件，需要查看 launcher/runtime-manager 日志。",
            en="A lifecycle proof component failed. Check launcher/runtime-manager logs.",
        )
    if active_count > 0:
        return text_for(
            lang,
            zh=f"工作台状态为 desired={desired_state}, observed={observed_state}，但仍有 {active_count} 个活跃任务。",
            en=f"Workbench is desired={desired_state}, observed={observed_state}, but {active_count} work run(s) remain active.",
        )
    return text_for(
        lang,
        zh=f"工作台状态为 desired={desired_state}, observed={observed_state}，部分证明仍不一致。",
        en=f"Workbench is desired={desired_state}, observed={observed_state}; proof components do not fully agree.",
    )


def _derive_web_status(task_status: object, runtime_state: dict) -> str:
    task = str(task_status or "").strip().lower()
    current_status = str(runtime_state.get("status") or "").strip().upper()
    runtime_status = str(runtime_state.get("runtime_status") or "").strip().upper()

    if task == "blocked":
        return "failed"
    if task in {"needs_input", "waiting"}:
        return "waiting"
    if task in {"done", "ready"} or task in RESUMABLE_TERMINAL_SESSION_PHASES:
        return "success"
    if task in {"running", "stopping"}:
        return "running"
    if task in {"planning", "reading", "editing", "verifying"}:
        return "running"
    if current_status == "ERROR" or runtime_status == "ERROR":
        return "failed"
    if current_status == "SUCCESS":
        return "success"
    if current_status in {"THINKING", "PLANNING", "ACTING", "WORKING"}:
        return "running"
    return "idle"


def _agent_status_line(lang: str, status: str, task_status: object) -> str:
    if status == "failed":
        return text_for(lang, zh="当前轮遇到阻塞", en="current pass is blocked")
    if status == "success":
        return text_for(lang, zh="上一轮已经完成", en="latest pass completed")
    if status == "running":
        return text_for(lang, zh="正在推进当前任务", en="working through the current task")
    return text_for(lang, zh="稳定待命", en="steady and ready")


def _pending_session_sync_text(lang: str) -> str:
    """Neutral stand-in for summary fields whose session of record is unclear."""

    return text_for(
        lang,
        zh="状态待同步，请切换到对应会话查看",
        en="State pending sync; open the matching session for details",
    )


def _summary_session_pointer_mismatch(active_session_id: str, work_runs: dict) -> bool:
    """True when the active chat-turn work run belongs to another session.

    taskSummary / recentAction are projected from the active-session pointer
    (the global shell single pointer), while ``workRuns.active.chat_turn``
    records the session that actually owns the running/last turn. When the
    two disagree — e.g. the user is viewing session A while the pointer still
    rests on session B — the projected chat fragments would describe the
    wrong conversation, so the caller degrades that summary family to a
    neutral pending-sync state instead of showing cross-session content.
    """

    chat_turn = ((work_runs or {}).get("active") or {}).get("chat_turn")
    run_session_id = str((chat_turn or {}).get("sessionId") or "").strip()
    pointer_id = str(active_session_id or "").strip()
    return bool(pointer_id) and bool(run_session_id) and pointer_id != run_session_id


def _derive_session_state(lang: str, active_session: dict, runtime_state: dict) -> dict[str, str]:
    session_phase = str(active_session.get("currentPhase") or "").strip().lower()
    current_status = str(runtime_state.get("status") or "").strip().upper()
    runtime_status = str(runtime_state.get("runtime_status") or "").strip().upper()
    last_tool_name = str(runtime_state.get("last_tool_name") or "").strip()
    turn_output_tokens = max(0, int(runtime_state.get("turn_output_tokens") or 0))

    state = "idle"
    needs_response = session_phase in {"ready", "failed"}
    line = text_for(lang, zh="当前没有活跃会话动作", en="there is no active session activity right now")

    if session_phase == "failed":
        state = "failed"
        needs_response = True
        line = str(active_session.get("taskSummary") or "").strip() or text_for(
            lang,
            zh="当前轮遇到阻塞，需要先处理异常",
            en="the current pass is blocked and needs attention first",
        )
    elif session_phase == "ready":
        state = "ready"
        needs_response = True
        line = text_for(lang, zh="这一轮已经回答完成，可以继续推进", en="the latest reply is complete and ready to continue")
    elif session_phase in RESUMABLE_TERMINAL_SESSION_PHASES:
        state = "ready"
        needs_response = True
        last_tool_name = ""
        line = text_for(lang, zh="这一轮已经回答完成，可以继续推进", en="the latest reply is complete and ready to continue")
    elif current_status in {"ERROR", "FAILED"} or runtime_status == "ERROR":
        state = "failed"
        needs_response = True
        line = str(active_session.get("taskSummary") or "").strip() or text_for(
            lang,
            zh="当前轮遇到阻塞，需要先处理异常",
            en="the current pass is blocked and needs attention first",
        )
    elif current_status in {"SUCCESS", "DONE"} and session_phase not in RUNNING_SESSION_PHASES:
        state = "ready"
        needs_response = True
        line = text_for(lang, zh="这一轮已经回答完成，可以继续推进", en="the latest reply is complete and ready to continue")
    elif runtime_status == "ACTING":
        state = "tooling"
        line = text_for(
            lang,
            zh=f"正在调用工具 {last_tool_name}" if last_tool_name else "正在调用当前工具",
            en=f"calling tool {last_tool_name}" if last_tool_name else "calling the current tool",
        )
    elif current_status in {"THINKING", "PLANNING"}:
        state = "thinking"
        line = text_for(lang, zh="正在思考这一轮怎么推进", en="thinking through how to advance this pass")
    elif current_status == "WORKING" and runtime_status == "WORKING" and turn_output_tokens > 0 and not last_tool_name:
        state = "answering"
        line = text_for(lang, zh="正在整理并输出回答", en="drafting and sending the current reply")
    elif session_phase in RUNNING_SESSION_PHASES or current_status in {"RUNNING", "WORKING", "ACTING"} or runtime_status == "WORKING":
        state = "running"
        line = _agent_status_line(lang, "running", session_phase)

    return {
        "state": state,
        "line": line,
        "needs_response": needs_response,
        "tool_name": last_tool_name,
    }


def _mental_state_summary(lang: str, public_config: dict | None = None) -> dict[str, object]:
    if not is_mental_model_enabled(public_config):
        return _disabled_mental_state(lang)

    try:
        mental_model = get_mental_model(workspace_root=str(developer_sandbox.seeded_sandbox_workspace_path(PROJECT_ROOT)))
    except TypeError:
        mental_model = get_mental_model()
    except Exception:
        return _empty_mental_state(lang)

    try:
        last_state = mental_model.get_last_state() or {}
    except Exception:
        last_state = {}

    try:
        diagnosis = mental_model.diagnose()
    except Exception:
        diagnosis = None

    mood = str(last_state.get("mood") or "").strip()
    feeling = str(last_state.get("feeling") or "").strip()
    whisper = str(last_state.get("whisper") or "").strip()
    cognitive_state = str(getattr(diagnosis, "state", "") or "").strip().lower()
    confidence = float(getattr(diagnosis, "confidence", 0.0) or 0.0)
    metrics = getattr(diagnosis, "metrics", {}) or {}
    updated_at = str(
        last_state.get("timestamp")
        or getattr(diagnosis, "timestamp", "")
        or ""
    ).strip()

    source = "unavailable"
    if mood or feeling or whisper:
        source = "state"
    elif cognitive_state:
        source = "diagnosis"

    if mood:
        summary = feeling or whisper or text_for(
            lang,
            zh="当前心智层已给出最近一次状态。",
            en="The mental layer has produced a recent state.",
        )
    elif cognitive_state:
        summary = _mental_diagnosis_summary(lang, cognitive_state)
    else:
        summary = text_for(
            lang,
            zh="当前还没有新的心智感知。",
            en="No fresh mental state is available yet.",
        )

    return {
        "mood": mood,
        "feeling": feeling,
        "whisper": whisper,
        "summary": summary,
        "cognitiveState": cognitive_state,
        "confidence": max(0.0, min(confidence, 1.0)),
        "sampleSize": max(0, int(metrics.get("sample_size") or 0)),
        "interventionCount": max(0, int(metrics.get("intervention_count") or 0)),
        "updatedAt": updated_at,
        "source": source,
    }


def _empty_mental_state(lang: str) -> dict[str, object]:
    return {
        "mood": "",
        "feeling": "",
        "whisper": "",
        "summary": text_for(
            lang,
            zh="当前还没有新的心智感知。",
            en="No fresh mental state is available yet.",
        ),
        "cognitiveState": "",
        "confidence": 0.0,
        "sampleSize": 0,
        "interventionCount": 0,
        "updatedAt": "",
        "source": "unavailable",
    }


def _disabled_mental_state(lang: str) -> dict[str, object]:
    return {
        "mood": "",
        "feeling": "",
        "whisper": "",
        "summary": text_for(
            lang,
            zh="心智模型已关闭。",
            en="Mental model is disabled.",
        ),
        "cognitiveState": "",
        "confidence": 0.0,
        "sampleSize": 0,
        "interventionCount": 0,
        "updatedAt": "",
        "source": "disabled",
    }


def _mental_diagnosis_summary(lang: str, cognitive_state: str) -> str:
    label = {
        "normal": text_for(lang, zh="稳定", en="stable"),
        "productive": text_for(lang, zh="顺畅", en="productive"),
        "looping": text_for(lang, zh="循环", en="looping"),
        "thrashing": text_for(lang, zh="失稳", en="thrashing"),
        "tunnel_vision": text_for(lang, zh="聚焦过窄", en="tunnel vision"),
        "disoriented": text_for(lang, zh="方向发散", en="disoriented"),
    }.get(cognitive_state, text_for(lang, zh="未判定", en="unclassified"))
    return text_for(
        lang,
        zh=f"当前以规则诊断为主，认知态：{label}。",
        en=f"Showing rule-based diagnosis right now. Cognitive state: {label}.",
    )


def _context_usage(runtime_state: dict) -> dict[str, int]:
    used = max(0, int(runtime_state.get("current_context_tokens") or 0))
    limit = max(0, int(runtime_state.get("context_token_limit") or 0)) or 128000
    return {"used": min(used, limit), "limit": limit}


def _runtime_last_llm_usage(runtime_state: dict) -> dict[str, object] | None:
    usage = normalize_runtime_llm_usage(runtime_state.get("last_llm_usage") or runtime_state.get("lastLlmUsage"))
    return usage if usage is not None else None


def _runtime_last_context_composition(runtime_state: dict) -> dict[str, object] | None:
    value = runtime_state.get("last_context_composition") or runtime_state.get("lastContextComposition")
    return dict(value) if isinstance(value, dict) and value else None


def _runtime_last_cache_composition(
    runtime_state: dict,
    *,
    last_llm_usage: dict[str, object] | None = None,
) -> dict[str, object] | None:
    value = runtime_state.get("last_cache_composition") or runtime_state.get("lastCacheComposition")
    if not isinstance(value, dict) or not value:
        return None
    usage = last_llm_usage or _runtime_last_llm_usage(runtime_state) or {}
    if usage.get("source") == "provider_usage" and not bool(
        usage.get("cacheUsageObserved")
    ):
        return {
            "turnId": str(value.get("turnId") or value.get("turn_id") or "").strip(),
            "recordedAt": str(value.get("recordedAt") or value.get("recorded_at") or "").strip(),
            "source": "missing",
            "cacheUsageObserved": False,
            "cacheUsageMissingReason": str(
                usage.get("cacheUsageMissingReason")
                or "provider_cache_usage_missing"
            ),
            "inputTokens": 0,
            "cachedInputTokens": 0,
            "cacheCreationInputTokens": 0,
            "uncachedInputTokens": 0,
            "cacheHitRate": 0.0,
            "segments": [
                {"key": "missing", "label": "missing", "tokens": 1, "status": "missing"}
            ],
            "computedSegments": [],
            "calibratedSegments": [],
        }
    return dict(value)


def _fresh_session_metrics_usable(metrics: dict) -> bool:
    """Fresh session metrics only override the runtime snapshot once a turn exists."""

    llm_usage = metrics.get("llmUsage")
    if isinstance(llm_usage, dict) and str(llm_usage.get("source") or "").strip() in {
        "provider_usage",
        "not_called",
    }:
        return True
    context_usage = metrics.get("contextUsage")
    if isinstance(context_usage, dict) and int(context_usage.get("messageCount") or 0) > 0:
        return True
    return False


def _apply_fresh_session_metrics(
    metrics: dict | None,
    *,
    context_usage: dict,
    cache_usage: dict,
    last_llm_usage: dict | None,
    last_context_composition: dict | None,
    last_cache_composition: dict | None,
) -> tuple[dict, dict, dict | None, dict | None, dict | None]:
    """Prefer live session projections over the legacy ui_runtime_state snapshot.

    ``ui_runtime_state.json`` is only written by the CLI shell, so the web path
    would otherwise report usage/cache/context from the last CLI run (observed
    stale since 2026-08-16) while the active session has fresher truth.
    ``contextCompression`` has no per-turn source and keeps the snapshot value.
    """

    if not isinstance(metrics, dict) or not _fresh_session_metrics_usable(metrics):
        return (
            context_usage,
            cache_usage,
            last_llm_usage,
            last_context_composition,
            last_cache_composition,
        )

    def _prefer(fresh: object, fallback: dict | None) -> dict | None:
        return dict(fresh) if isinstance(fresh, dict) and fresh else fallback

    context_usage = _prefer(metrics.get("contextUsage"), context_usage) or context_usage
    cache_usage = _prefer(metrics.get("cacheUsage"), cache_usage) or cache_usage
    last_llm_usage = _prefer(metrics.get("llmUsage"), last_llm_usage)
    last_context_composition = _prefer(metrics.get("lastContextComposition"), last_context_composition)
    last_cache_composition = _prefer(metrics.get("lastCacheComposition"), last_cache_composition)
    return (
        context_usage,
        cache_usage,
        last_llm_usage,
        last_context_composition,
        last_cache_composition,
    )


def _runtime_cache_usage(runtime_state: dict) -> dict[str, object]:
    total_input_tokens = max(0, int(runtime_state.get("total_input_tokens") or 0))
    total_cached_input_tokens = min(
        max(0, int(runtime_state.get("total_cached_input_tokens") or 0)),
        total_input_tokens,
    ) if total_input_tokens else 0
    last_usage = _runtime_last_llm_usage(runtime_state) or {}
    explicit_source = str(last_usage.get("source") or "").strip()
    last_input_tokens = max(
        0,
        int(last_usage.get("inputTokens") or runtime_state.get("last_input_tokens") or 0),
    )
    last_cached_input_tokens = min(
        max(0, int(last_usage.get("cachedInputTokens") or runtime_state.get("last_cached_input_tokens") or 0)),
        last_input_tokens,
    ) if last_input_tokens else 0
    turn_input_tokens = max(0, int(runtime_state.get("turn_input_tokens") or last_input_tokens or 0))
    turn_cached_input_tokens = min(
        max(0, int(runtime_state.get("turn_cached_input_tokens") or last_cached_input_tokens or 0)),
        turn_input_tokens,
    ) if turn_input_tokens else 0
    source = explicit_source or (
        "provider_usage"
        if last_input_tokens > 0 or turn_input_tokens > 0
        else "missing"
    )
    current_usage_observed = source == "provider_usage" and bool(
        last_usage.get("cacheUsageObserved")
    )
    if not current_usage_observed:
        last_input_tokens = 0
        last_cached_input_tokens = 0
        turn_input_tokens = 0
        turn_cached_input_tokens = 0
        if source == "provider_usage":
            source = "missing"
    last_cache_composition = _runtime_last_cache_composition(runtime_state) or {}
    total_observed_turn_count = max(
        0,
        int(
            runtime_state.get("total_observed_turn_count")
            or runtime_state.get("totalObservedTurnCount")
            or last_cache_composition.get("averageObservedTurnCount")
            or last_cache_composition.get("average_observed_turn_count")
            or 0
        ),
    )
    total_cache_usage_observed = total_observed_turn_count > 0
    total_source = "provider_usage" if total_cache_usage_observed else (
        "not_called" if source == "not_called" else "missing"
    )
    return {
        "lastInputTokens": last_input_tokens,
        "lastCachedInputTokens": last_cached_input_tokens,
        "lastCacheReadInputTokens": last_cached_input_tokens,
        "lastUncachedInputTokens": max(0, last_input_tokens - last_cached_input_tokens),
        "lastCacheHitRate": (last_cached_input_tokens / last_input_tokens) if last_input_tokens > 0 else None,
        "lastSource": source,
        "turnInputTokens": turn_input_tokens,
        "turnCachedInputTokens": turn_cached_input_tokens,
        "turnCacheReadInputTokens": turn_cached_input_tokens,
        "turnUncachedInputTokens": max(0, turn_input_tokens - turn_cached_input_tokens),
        "turnCacheHitRate": (turn_cached_input_tokens / turn_input_tokens) if turn_input_tokens > 0 else None,
        "turnSource": source,
        "totalInputTokens": total_input_tokens,
        "totalCachedInputTokens": total_cached_input_tokens,
        "totalCacheReadInputTokens": total_cached_input_tokens,
        "totalUncachedInputTokens": (
            max(0, total_input_tokens - total_cached_input_tokens)
            if total_cache_usage_observed
            else 0
        ),
        "totalCacheHitRate": (
            (total_cached_input_tokens / total_input_tokens)
            if total_cache_usage_observed and total_input_tokens > 0
            else None
        ),
        "totalObservedTurnCount": total_observed_turn_count,
        "totalSource": total_source,
        "source": source,
    }


def _context_compression_summary(runtime_state: dict, context_usage: dict[str, int], active_session: dict | None = None) -> dict[str, object]:
    try:
        cfg = get_config().context_compression
    except Exception:
        cfg = None

    persisted = runtime_state.get("context_compression")
    persisted = persisted if isinstance(persisted, dict) else {}
    # One journal snapshot load per summary: the compression projection and
    # the cache telemetry join share the same events list.
    session_events = _active_session_conversation_events(active_session)
    ledger_compression = (
        context_compression_projection(session_events)
        if session_events is not None
        else {}
    )
    if ledger_compression.get("compressionCount"):
        persisted = {
            **persisted,
            "compressionCount": ledger_compression.get("compressionCount"),
            "lastCompression": ledger_compression.get("lastCompression") or {},
            "updatedAt": ledger_compression.get("updatedAt") or persisted.get("updatedAt"),
            "lastCompressionEventId": ledger_compression.get("lastCompressionEventId") or "",
            "lastCompressionSeq": ledger_compression.get("lastCompressionSeq") or 0,
        }
    persisted_effective_limit = _positive_int(persisted.get("effectiveTokenLimit"))
    persisted_context_window = _positive_int(persisted.get("contextWindowLimit"))
    has_applied_runtime_policy = persisted_effective_limit > 0 or persisted_context_window > 0
    enabled = bool(getattr(cfg, "enabled", True)) if cfg is not None else bool(persisted.get("enabled", True))
    effective_limit = _positive_int(
        persisted_effective_limit,
        context_usage.get("limit"),
        getattr(cfg, "max_token_limit", 0) if cfg is not None else 0,
    )
    context_window = _positive_int(
        persisted_context_window,
        runtime_state.get("context_token_limit"),
        effective_limit,
    )
    policy_payload = _active_session_context_compression_policy(
        active_session,
        cfg,
        context_window_limit=context_window,
    )
    if policy_payload:
        enabled = bool(policy_payload.get("enabled", enabled))
        if has_applied_runtime_policy:
            policy_payload = {
                **policy_payload,
                "appliedPolicySource": str(policy_payload.get("source") or "global").strip() or "global",
                "source": "runtime_state_applied_policy",
            }
        else:
            effective_limit = _positive_int(policy_payload.get("effectiveTokenLimit"), effective_limit)
            context_window = _positive_int(policy_payload.get("contextWindowLimit"), context_window, effective_limit)
    used = max(0, int(context_usage.get("used") or 0))
    ratio = round(min(1.0, used / effective_limit), 4) if effective_limit > 0 else 0.0
    level = _compression_level_for_ratio(ratio)
    strategy_source = policy_payload or cfg
    strategy_levels = _compression_strategy_payload(strategy_source, effective_limit=effective_limit)
    last_compression = persisted.get("lastCompression")
    if not isinstance(last_compression, dict):
        last_compression = {}
    preservation = _compression_policy_get(strategy_source, "preservation", default={})
    policy_source = str(
        (policy_payload or {}).get("appliedPolicySource")
        or (policy_payload or {}).get("source")
        or ("runtime_state_applied_policy" if has_applied_runtime_policy else "global")
    ).strip() or "global"
    if policy_source == "agent":
        policy_source = "agent_custom"

    summary = {
        "enabled": enabled,
        "source": "conversation_ledger" if ledger_compression.get("compressionCount") else "runtime_state",
        "policyMode": str((policy_payload or {}).get("mode") or "inherit").strip() or "inherit",
        "policySource": policy_source,
        "policyAgentId": str((policy_payload or {}).get("agentId") or "").strip(),
        "scope": "runtime_prompt_estimate",
        "tokenBasis": "current_context_tokens",
        "limitBasis": "effective_token_limit",
        "currentTokens": used,
        "effectiveTokenLimit": effective_limit,
        "contextWindowLimit": context_window,
        "usageRatio": ratio,
        "currentLevel": level,
        "compressionCount": max(0, int(persisted.get("compressionCount") or 0)),
        "lastCompression": _last_compression_payload(last_compression),
        "strategy": {
            "levels": strategy_levels,
            "preserveErrors": bool(_compression_policy_get(preservation, "preserveErrors", "preserve_errors", default=True)),
            "errorProtectionKeywords": ["error", "exception", "traceback", "failed", "错误", "异常", "失败", "超时", "权限"],
            "summaryStorage": "conversation_ledger" if ledger_compression.get("compressionCount") else "state_memory",
            "algorithm": "ledger checkpoint covers old events; recent and current-turn events remain complete",
        },
        "updatedAt": str(persisted.get("updatedAt") or runtime_state.get("updated_at") or "").strip(),
    }
    cache_telemetry = _active_session_cache_telemetry(
        active_session, session_events, ledger_compression
    )
    if cache_telemetry:
        summary["cacheTelemetry"] = cache_telemetry
    return summary


def _active_session_conversation_events(active_session: dict | None) -> list[Any] | None:
    """Journal snapshot for the active session, or ``None`` when unavailable."""

    if not isinstance(active_session, dict):
        return None
    session_id = str(active_session.get("id") or active_session.get("sessionId") or "").strip()
    if not session_id:
        return None
    try:
        return load_session_conversation_events_snapshot(session_id)
    except Exception:
        return None


def _active_session_cache_telemetry(
    active_session: dict | None,
    session_events: list[Any] | None,
    ledger_compression: dict | None = None,
) -> dict[str, object]:
    """Bounded compression x cache telemetry for the session summary surface.

    Read-only join between compression checkpoints (conversation ledger) and
    usage rows (usage ledger); see ``core.chat.context_compression_telemetry``.
    Reuses the summary's already-loaded ``session_events`` so the join adds no
    second journal load, and runs only for sessions that already have ledger
    compressions so the usage-ledger read stays off the poll path for sessions
    that never compressed.  Any failure degrades to omitting the field; the
    summary must never fail because telemetry failed.
    """

    if session_events is None:
        return {}
    if not isinstance(ledger_compression, dict) or not ledger_compression.get("compressionCount"):
        return {}
    if not isinstance(active_session, dict):
        return {}
    session_id = str(active_session.get("id") or active_session.get("sessionId") or "").strip()
    if not session_id:
        return {}
    try:
        from core.chat.context_compression_telemetry import (
            build_compression_cache_telemetry,
            load_session_usage_rows,
        )

        usage_rows = load_session_usage_rows(PROJECT_ROOT, session_id)
        telemetry = build_compression_cache_telemetry(session_events, usage_rows, session_id=session_id)
    except Exception:
        return {}
    if not isinstance(telemetry, dict):
        return {}
    # The per-compression ``compressions`` list is unbounded; the summary
    # surface carries only the bounded aggregates.
    return {key: value for key, value in telemetry.items() if key != "compressions"}


def _active_session_context_compression_policy(
    active_session: dict | None,
    cfg: object,
    *,
    context_window_limit: int,
) -> dict[str, object]:
    agent_id = str((active_session or {}).get("agentId") or "").strip() if isinstance(active_session, dict) else ""
    if not agent_id:
        return {}
    try:
        from . import agent_directory_service

        agent = _runtime_summary_get_agent(agent_id, include_archived=True)
        if not isinstance(agent, dict):
            return {}
        payload = agent_directory_service.effective_agent_context_compression_policy(
            agent,
            cfg,
            context_window_limit=context_window_limit,
        )
        payload["agentId"] = agent_id
        return payload
    except Exception:
        return {}


def _positive_int(*values: object) -> int:
    for value in values:
        try:
            parsed = int(value or 0)
        except (TypeError, ValueError):
            parsed = 0
        if parsed > 0:
            return parsed
    return 0


def _compression_level_for_ratio(ratio: float) -> str:
    if ratio >= 0.95:
        return "emergency"
    if ratio >= 0.9:
        return "deep"
    if ratio >= 0.8:
        return "standard"
    if ratio >= 0.6:
        return "light"
    return "normal"


def _compression_strategy_payload(cfg, *, effective_limit: int) -> list[dict[str, object]]:
    levels = _compression_policy_get(cfg, "levels", default={})
    summary_chars = _compression_policy_get(cfg, "summary_chars", "summaryChars", default={})
    preservation = _compression_policy_get(cfg, "preservation", default={})
    keep_ai = max(0, int(_compression_policy_get(preservation, "keep_ai_messages", "keepAiMessages", default=5) or 0))
    rows = [
        ("light", float(_compression_policy_get(levels, "light", default=0.6) or 0.6), keep_ai, int(_compression_policy_get(summary_chars, "light", default=500) or 500)),
        ("standard", float(_compression_policy_get(levels, "standard", default=0.8) or 0.8), max(keep_ai - 2, 1), int(_compression_policy_get(summary_chars, "standard", default=1000) or 1000)),
        ("deep", float(_compression_policy_get(levels, "deep", default=0.9) or 0.9), max(keep_ai - 3, 1), int(_compression_policy_get(summary_chars, "deep", default=2000) or 2000)),
        ("emergency", float(_compression_policy_get(levels, "emergency", default=0.95) or 0.95), 1, int(_compression_policy_get(summary_chars, "emergency", default=3000) or 3000)),
    ]
    return [
        {
            "level": level,
            "thresholdRatio": threshold,
            "thresholdTokens": int(threshold * max(0, int(effective_limit or 0))),
            "keepAiMessages": keep,
            "summaryMaxChars": chars,
        }
        for level, threshold, keep, chars in rows
    ]


def _compression_policy_get(source: object, *keys: str, default: object = None) -> object:
    for key in keys:
        if isinstance(source, dict) and key in source:
            return source.get(key)
        if hasattr(source, key):
            return getattr(source, key)
    return default


def _last_compression_payload(payload: dict) -> dict[str, object] | None:
    if not payload:
        return None
    before = max(0, int(payload.get("beforeTokens") or 0))
    after = max(0, int(payload.get("afterTokens") or 0))
    reason = str(payload.get("reason") or "").strip()
    return {
        "level": str(payload.get("level") or "").strip(),
        "reason": reason,
        "triggerSource": _compression_trigger_source_payload(payload.get("triggerSource"), reason),
        "beforeTokens": before,
        "afterTokens": after,
        "savedTokens": max(0, int(payload.get("savedTokens") or max(0, before - after))),
        "iteration": max(0, int(payload.get("iteration") or 0)),
        "effectivenessRatio": max(0.0, float(payload.get("effectivenessRatio") or 0.0)),
        "effectivenessThreshold": max(0.0, float(payload.get("effectivenessThreshold") or 0.0)),
        "effective": bool(payload.get("effective", True)),
        "summaryHash": str(payload.get("summaryHash") or "").strip(),
        "summaryWritten": bool(payload.get("summaryWritten")),
        "timestamp": str(payload.get("timestamp") or "").strip(),
    }


def _compression_trigger_source_payload(source: object, reason: str) -> str:
    normalized_source = str(source or "").strip().lower()
    if normalized_source in {"manual", "auto", "provider_limit"}:
        return normalized_source
    normalized_reason = str(reason or "").strip().lower()
    if not normalized_reason or normalized_reason.startswith("level:"):
        return "auto"
    if "context limit" in normalized_reason or "context_length" in normalized_reason or "超出最大上下文" in normalized_reason:
        return "provider_limit"
    return "manual"


def _active_tools(active_session: dict, runtime_state: dict) -> list[str]:
    session_phase = str(active_session.get("currentPhase") or "").strip().lower()
    if session_phase in RESUMABLE_TERMINAL_SESSION_PHASES:
        return []
    tools: list[str] = []
    for message in reversed(list(active_session.get("messages") or [])):
        tool_calls = list(message.get("toolCalls") or [])
        if tool_calls:
            for item in tool_calls:
                name = str((item or {}).get("name") or "").strip()
                if name and name not in tools:
                    tools.append(name)
            break
    last_tool_name = str(runtime_state.get("last_tool_name") or "").strip()
    if last_tool_name and last_tool_name not in tools:
        tools.append(last_tool_name)
    return tools[:8]


def _recent_action(lang: str, active_session: dict, runtime_state: dict) -> str:
    for value in (active_session.get("taskSummary"),):
        text = str(value or "").strip()
        if text:
            return text
    last_tool_name = str(runtime_state.get("last_tool_name") or "").strip()
    if last_tool_name:
        return text_for(
            lang,
            zh=f"最近使用工具：{last_tool_name}",
            en=f"Last tool used: {last_tool_name}",
        )
    return text_for(lang, zh="等待新的运行痕迹", en="Waiting for new runtime activity")
