"""Lifecycle hooks for the Web workbench FastAPI app."""

from __future__ import annotations

import asyncio
import gc
import logging
import os
import sys
import threading
import time
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI

from .server_shutdown import mark_server_shutdown_clean
from .startup_jobs import StartupJobGroup, remaining_seconds, run_sync_bounded
from . import startup_readiness

logger = logging.getLogger(__name__)
shutdown_logger = logging.getLogger("uvicorn.error")
LIFESPAN_SHUTDOWN_TIMEOUT_SECONDS = 25.0


def _record_backend_ready_scene_event(
    *,
    pre_yield_ms: int,
    routes_ready: bool,
    background_tasks: list[str],
) -> None:
    """Record startup diagnostics after health readiness is no longer blocked."""

    try:
        from .services.runtime_scene_service import record_runtime_scene_event

        record_runtime_scene_event(
            "backend",
            "startup",
            "backend.lifespan.ready_to_serve",
            message="Workbench lifespan yielded; health is up while routes mount in background.",
            outcome="started",
            fields={
                "preYieldMs": max(0, int(pre_yield_ms)),
                "routesReady": bool(routes_ready),
                "backgroundTasks": list(background_tasks),
            },
            lifecycle=True,
        )
    except Exception as exc:  # noqa: BLE001 - startup diagnostics are best effort
        logger.debug("Backend ready runtime-scene event failed: %s", type(exc).__name__)


def initialize_session_catalog_on_startup() -> object:
    """Start the optional catalog candidate without changing the legacy read path."""

    from config.settings import get_config

    from .services.session.catalog_runtime import initialize_session_catalog_runtime

    return initialize_session_catalog_runtime(
        project_root=Path(__file__).resolve().parents[2],
        catalog_config=get_config().session_catalog,
    )


def initialize_session_directory_on_startup(generation: int | None = None) -> object:
    """Open the live session directory store and discard unmigrated JSON sessions."""

    from .services.session.directory_runtime import (
        SessionDirectoryRuntimeStatus,
        initialize_session_directory_runtime,
        should_skip_directory_runtime_for_pytest,
    )

    if should_skip_directory_runtime_for_pytest():
        return SessionDirectoryRuntimeStatus(status="skipped_pytest")
    return initialize_session_directory_runtime(
        project_root=Path(__file__).resolve().parents[2],
        generation=generation,
    )


def _reconcile_cli_agent_terminal_states_on_startup() -> object:
    from .services.cli_agent_task_kernel import recover_pending_cli_agent_task_results_on_startup
    from .services.cli_agent_terminal_service import (
        reconcile_cli_agent_terminal_states_on_startup,
    )

    report = reconcile_cli_agent_terminal_states_on_startup(reason="backend_startup")
    report["taskResultRecovery"] = recover_pending_cli_agent_task_results_on_startup()
    return report


def _recover_wakeable_agent_inbox_messages_on_startup() -> object:
    from .services.session_service import (
        recover_wakeable_agent_inbox_messages_on_startup,
    )

    return recover_wakeable_agent_inbox_messages_on_startup()


async def _start_perception_after_routes_ready(app: FastAPI | None, startup_jobs: StartupJobGroup) -> object:
    await _await_web_routes_ready_for_prewarm(app)
    if startup_jobs.should_stop() or os.environ.get("PYTEST_CURRENT_TEST"):
        return {"started": False}
    from .services.agent_perception.runtime import start_agent_perception_scheduler

    def start_if_owned():
        if startup_jobs.should_stop():
            return {"started": False}
        return start_agent_perception_scheduler()

    return await startup_jobs.run_sync("startup-agent-perception", start_if_owned)


def _recover_challenge_meeting_drivers_on_startup() -> object:
    from .services.team_workflow.meeting_driver_work import (
        recover_challenge_meeting_drivers,
    )

    return recover_challenge_meeting_drivers()


def _start_meeting_driver_recovery_job(
    startup_jobs: StartupJobGroup,
    *,
    app: FastAPI | None = None,
    directory_ready: asyncio.Task[Any] | None = None,
):
    """Schedule the startup meeting-driver recovery scan."""

    if directory_ready is not None:
        return startup_jobs.start_async(
            "startup-meeting-driver-recovery",
            _run_session_recovery_after_first_frame(
                app, directory_ready, startup_jobs,
                _recover_challenge_meeting_drivers_on_startup,
                worker_name="startup-meeting-driver-recovery-worker",
            ),
        )
    return startup_jobs.start_thread(
        "startup-meeting-driver-recovery", _recover_challenge_meeting_drivers_on_startup
    )


def _recover_orphaned_chat_room_rounds_on_startup() -> object:
    from .services.chat_room_startup_recovery import recover_chat_room_rounds_on_startup

    return recover_chat_room_rounds_on_startup()


def _recover_hypothesis_command_attempts_on_startup() -> object:
    """Fence long hypothesis commands interrupted by a restart (SCI-049).

    The async command window leaves ``accepted`` attempts behind when the
    backend dies mid-execution; this sweep marks those orphans ``failed`` so
    the UI shows a retryable failure instead of a zombie accepted state.
    """

    from .services.team_workflow.research_runtime.hypothesis_command_attempts import (
        recover_interrupted_command_attempts,
    )

    return recover_interrupted_command_attempts()


def _recover_interrupted_session_turns_on_startup(
    *, should_stop: Callable[[], bool] | None = None
) -> object:
    """Resume interrupted session turns and queue drains after a restart.

    Operator-gated by ``session_recovery``; best-effort (never blocks
    startup). Companion sessions are skipped by the sweep itself.
    """

    from .routes.runtime import PROJECT_ROOT
    from .services.session.chat_state_hygiene import prune_orphan_chat_state_sessions
    from .services.session.startup_recovery import (
        recover_interrupted_session_turns_on_startup,
    )

    # Drop chat-state ghosts before the sweep walks them. A retired session can
    # leave its session_runtime_state row behind (the table has no foreign key
    # onto the sessions projection), and every save_chat_state read-modify-write
    # carries that row forward, so the sweep would re-scan it on every boot.
    try:
        prune_orphan_chat_state_sessions(PROJECT_ROOT)
    except Exception:  # noqa: BLE001 - a failed prune never blocks recovery
        pass

    return recover_interrupted_session_turns_on_startup(should_stop=should_stop)


def _recover_stale_subagent_addresses_on_startup(
    *, should_stop: Callable[[], bool] | None = None
) -> object:
    """Fail subagent address records orphaned by a parent crash.

    The spawned child deliberately outlives the parent process group, so a
    crash leaves its address record stuck ``running`` forever (resumes queue
    eternally). Best-effort sweep, never blocks startup.
    """

    from core.orchestration.subagent_address import (
        recover_stale_subagent_addresses_on_startup,
    )

    return recover_stale_subagent_addresses_on_startup(should_stop=should_stop)


def _report_dirty_main_worktree_on_startup() -> bool:
    """Surface a dirty shared main checkout once per workbench boot.

    The CLI preflight reports the same evidence before an agent starts, but a
    workbench boot never runs that path: without this the operator only learns
    about a dirty main when a later ``task_closeout`` refuses to merge, and by
    then every other task is already blocked.

    Block mode stays advisory here even when the operator set it. A workbench
    that refuses to boot because a checkout is dirty cannot show the message
    that explains why, so startup stays recoverable and the report is logged.
    """

    from core.infrastructure.main_worktree_guard import report_dirty_main_worktree

    project_root = Path(
        str(os.environ.get("VIBELUTION_WORKSPACE_ROOT") or Path(__file__).resolve().parents[2])
    ).resolve()
    try:
        return report_dirty_main_worktree(project_root, surface="startup")
    except RuntimeError as exc:
        logger.warning("%s", exc)
        return True


def _validate_challenge_fence_config_on_startup() -> int | None:
    """Validate the operator per-call fence pin once at backend boot.

    The request-time derivation rejects an out-of-domain
    ``[research] challenge_meeting_per_call_budget_ms`` too, but only when a
    meeting is already being scheduled (2026-09-03 incident); this self-check
    surfaces the misconfiguration — with the actual and expected values —
    before any meeting can derive a clock.
    """

    from .services.team_workflow.challenge_deadline_policy import (
        validate_live_operator_per_call_config,
    )

    return validate_live_operator_per_call_config()


def shutdown_session_catalog_on_shutdown(*, deadline: float | None = None) -> dict[str, Any]:
    """Flush the directory writer and close catalog work under one deadline."""

    if deadline is None:
        deadline = time.monotonic() + LIFESPAN_SHUTDOWN_TIMEOUT_SECONDS
    failed_owners: list[str] = []
    try:
        from .services.session.directory_runtime import shutdown_session_directory_runtime

        shutdown_session_directory_runtime(
            timeout=remaining_seconds(deadline),
        )
    except Exception as exc:  # noqa: BLE001 - catalog teardown still has to run
        failed_owners.append("session_directory")
        logger.error("Session directory writer shutdown failed (%s).", type(exc).__name__)
    try:
        from .services.session.catalog_runtime import shutdown_session_catalog_runtime

        catalog_result = shutdown_session_catalog_runtime(timeout=remaining_seconds(deadline))
        if not isinstance(catalog_result, dict) or catalog_result.get("closed") is not True:
            failed_owners.append("session_catalog")
            logger.error("Session catalog reconciliation is still retiring.")
    except Exception as exc:  # noqa: BLE001 - isolate the catalog owner
        failed_owners.append("session_catalog")
        logger.error("Session catalog shutdown failed (%s).", type(exc).__name__)
    return {"closed": not failed_owners, "failedOwners": failed_owners}


def _start_research_task_recovery_job(startup_jobs: StartupJobGroup, session_recovery: Any):
    # Other lifespan tests must never repair the operator's live task store.
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    return startup_jobs.start_async(
        "research-task-recovery",
        _run_research_task_recovery_after_session(startup_jobs, session_recovery),
    )


async def _run_research_task_recovery_after_session(
    startup_jobs: StartupJobGroup, session_recovery: Any,
) -> None:
    # This service imports the Session graph but cannot act until native
    # recovery settles. Keep both its import and repair behind that same owner.
    await asyncio.shield(session_recovery)
    if startup_jobs.should_stop():
        return
    from .services.research_task_recovery import run_research_task_recovery

    await run_research_task_recovery(
        startup_jobs=startup_jobs, session_recovery=session_recovery,
    )


def _load_virtual_human_life_runtime() -> Callable[..., Any]:
    from .services.virtual_human_life_service import run_virtual_human_life_runtime

    return run_virtual_human_life_runtime


async def _run_virtual_human_life_after_startup_imports(
    app: FastAPI | None, startup_jobs: StartupJobGroup,
) -> None:
    # agent_plugins already loads this service in the serial startup importer.
    # Wait for that import pass (before catalog bootstrap), rather than race
    # its circular service graph from another worker or block lifespan yield.
    imports_ready = getattr(getattr(app, "state", None), "web_bootstrap_routes_ready_event", None)
    if imports_ready is not None:
        await imports_ready.wait()
    if startup_jobs.should_stop():
        return
    runtime = await startup_jobs.run_sync(
        "startup-virtual-human-life-import", _load_virtual_human_life_runtime,
    )
    if startup_jobs.should_stop():
        return
    await runtime(
        run_sync=startup_jobs.run_sync,
        initial_heartbeat_gate=(
            (lambda: _await_startup_prewarm_gate(app))
            if app is not None and _startup_cache_prewarm_gate_enabled() else None
        ),
    )


def reconcile_external_agent_tasks_once() -> list[dict[str, Any]]:
    """Recover and reconcile durable external task projections once."""

    from .services.external_agent.service import get_default_service
    from .services.local_assistant.service import build_local_service

    project_root = Path(__file__).resolve().parents[2]
    return (list(get_default_service(project_root).reconcile())
            + list(build_local_service(project_root).reconcile()))


def _start_pa_patrol_job(startup_jobs: StartupJobGroup):
    """Schedule the personal-assistant dispatch patrol (chase + wake + digest).

    Mirrors the external-agent reconcile loop shape: an async forever job whose
    per-iteration sync body runs through ``startup_jobs.run_sync``. Skipped
    under pytest so tests never chase or wake against the operator's live
    stores; the ``VIBELUTION_PA_PATROL`` env switch is the runtime kill switch.
    """

    if os.environ.get("PYTEST_CURRENT_TEST"):
        async def _skipped_pa_patrol() -> dict[str, bool]:
            return {"started": False}

        return startup_jobs.start_async("startup-pa-patrol", _skipped_pa_patrol())

    from .services.personal_assistant_patrol_service import (
        run_personal_assistant_patrol_forever,
    )

    return startup_jobs.start_async(
        "startup-pa-patrol",
        run_personal_assistant_patrol_forever(startup_jobs=startup_jobs),
    )


async def reconcile_external_agent_tasks_forever(
    *, interval_seconds: float = 5.0, startup_jobs: StartupJobGroup | None = None
) -> None:
    """Keep lease expiry and stop acknowledgement live without a child process."""

    interval = max(0.01, float(interval_seconds))
    iteration = 0
    while True:
        try:
            if startup_jobs is None:
                await asyncio.to_thread(reconcile_external_agent_tasks_once)
            else:
                iteration += 1
                await startup_jobs.run_sync(
                    f"external-agent-reconcile-{iteration}",
                    reconcile_external_agent_tasks_once,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad pass must not disable leases
            logger.warning(
                "External Agent task reconciliation iteration failed (%s); retrying.",
                type(exc).__name__,
            )
        await asyncio.sleep(interval)


def _enforce_runtime_scene_retention_after_routes_ready(
    *, should_stop: Callable[[], bool] | None = None
) -> dict[str, Any]:
    """Run the existing guarded retention sweep after route readiness."""

    try:
        # Keep the scene/query import graph off the startup path until routes
        # have mounted and health can be served.
        from .services.runtime_scene.query import _enforce_runtime_scene_retention

        if should_stop is None:
            return dict(_enforce_runtime_scene_retention() or {})
        return dict(_enforce_runtime_scene_retention(should_stop=should_stop) or {})
    except Exception as exc:  # noqa: BLE001 - cleanup must not affect readiness
        logger.warning("Runtime scene retention failed after startup (%s).", type(exc).__name__)
        return {}


async def _run_runtime_scene_retention_after_routes_ready(
    app: FastAPI,
    *,
    startup_jobs: StartupJobGroup | None = None,
) -> None:
    """Wait for successful route registration, then run one tracked cleanup."""

    ready_event = getattr(app.state, "web_routes_ready_event", None)
    if ready_event is None:
        return
    await ready_event.wait()
    if not bool(getattr(app.state, "web_routes_registered", False)):
        return

    stop_requested = threading.Event()
    if startup_jobs is not None:
        await startup_jobs.run_sync(
            "runtime-scene-retention-worker",
            _enforce_runtime_scene_retention_after_routes_ready,
            stop_keyword="should_stop",
        )
        return
    # Shield the worker so cancellation reaches this owner first; it can then
    # stop the next scan/delete and join any filesystem operation in progress.
    retention_worker = asyncio.create_task(
        asyncio.to_thread(
            _enforce_runtime_scene_retention_after_routes_ready,
            should_stop=stop_requested.is_set,
        ),
        name="runtime-scene-retention-worker",
    )
    try:
        await asyncio.shield(retention_worker)
    except asyncio.CancelledError:
        stop_requested.set()
        with suppress(Exception):
            await asyncio.shield(retention_worker)
        raise


# ---------------------------------------------------------------------------
# Startup cache prewarm gating.
#
# The heavy boot prewarms (config workspace alias scan ≈12s of pure-Python
# rglob+read, agent registry repair/summary) used to start as to_thread workers
# alongside the background route mount.  With ~15 workers pulled up at once the
# scans held the GIL for seconds at a time and multiplied every concurrent
# request's latency by 10-800x during the 2026-10-02 16:26 window.  The
# frontend's startup volley does not read these caches, so deferring them past
# route readiness plus a settle window is free.
# ---------------------------------------------------------------------------

# Aligns with wait_for_web_routes / WaitForWebRoutesMiddleware (route_bootstrap).
_ROUTES_READY_WAIT_TIMEOUT_SECONDS = 120.0
_DEFAULT_STARTUP_PREWARM_STAGGER_SECONDS = 12.0
_PRIMARY_SDK_GRACE_SECONDS = 1.0
_CHAT_SUBMIT_QUIET_SECONDS = 4.0


def _startup_cache_prewarm_gate_enabled() -> bool:
    """Operator switch for the routes-ready prewarm gate (default: enabled).

    Set ``VIBELUTION_DEFER_STARTUP_CACHE_PREWARM=0`` (or false/no/off) to
    restore the legacy behavior of starting optional cache work immediately at boot.
    """

    raw = str(os.environ.get("VIBELUTION_DEFER_STARTUP_CACHE_PREWARM") or "").strip().lower()
    if not raw:
        return True
    return raw not in {"0", "false", "no", "off"}


def _startup_prewarm_stagger_seconds() -> float:
    """Settle window between route readiness and the heavy prewarm scans.

    ``VIBELUTION_STARTUP_PREWARM_STAGGER_SECONDS`` (float, default 12.0, 0 =
    only wait for route readiness) bounds how long the scans wait for the
    frontend's first request volley to drain before grabbing the GIL.
    """

    raw = str(os.environ.get("VIBELUTION_STARTUP_PREWARM_STAGGER_SECONDS") or "").strip()
    if not raw:
        return _DEFAULT_STARTUP_PREWARM_STAGGER_SECONDS
    try:
        value = float(raw)
    except ValueError:
        logger.warning(
            "Invalid VIBELUTION_STARTUP_PREWARM_STAGGER_SECONDS=%r; using default %s.",
            raw,
            _DEFAULT_STARTUP_PREWARM_STAGGER_SECONDS,
        )
        return _DEFAULT_STARTUP_PREWARM_STAGGER_SECONDS
    return max(0.0, value)


async def _await_web_routes_ready_for_prewarm(
    app: FastAPI | None, *, ready_event: asyncio.Event | None = None,
) -> int:
    """Bounded wait for the background route mount before heavy prewarm work.

    Same event and 120s semantics as the routes middleware; a timeout (or a
    mount failure that sets the event early) never fails the prewarm — it only
    bounds how long startup defers it.  Returns the elapsed wait in ms.
    """

    ready_event = ready_event or getattr(getattr(app, "state", None), "web_routes_ready_event", None)
    if ready_event is None:
        return 0
    started = time.perf_counter()
    try:
        await asyncio.wait_for(ready_event.wait(), timeout=_ROUTES_READY_WAIT_TIMEOUT_SECONDS)
    except TimeoutError:
        # Routes never became ready within the serving contract's own window;
        # run the prewarm anyway instead of failing startup work over it.
        pass
    return max(0, int((time.perf_counter() - started) * 1000))


async def _run_prewarm_heavy_after_routes_ready(
    app: FastAPI | None,
    heavy: Callable[[dict[str, Any]], Any],
    *,
    worker_name: str,
    startup_jobs: StartupJobGroup | None = None,
) -> Any:
    """Shared ready→settle→to_thread gate for the CPU-heavy startup prewarms."""

    gate_timings = await _await_startup_prewarm_gate(app)
    if startup_jobs is not None:
        return await startup_jobs.run_prewarm(worker_name, heavy, gate_timings)
    worker = asyncio.create_task(asyncio.to_thread(heavy, gate_timings), name=worker_name)
    try:
        # Shield the scan so cancellation reaches this owner first; shutdown
        # then joins the read-only executor work instead of orphaning it.
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        with suppress(asyncio.CancelledError):
            await asyncio.shield(worker)
        raise


async def _await_startup_prewarm_gate(app: FastAPI | None) -> dict[str, int]:
    """Give functional routes and their first requests priority over caches."""

    waited_ms = await _await_web_routes_ready_for_prewarm(app)
    stagger_seconds = _startup_prewarm_stagger_seconds()
    if stagger_seconds > 0:
        await asyncio.sleep(stagger_seconds)
    return {
        "waitedForRoutesMs": waited_ms,
        "staggerMs": max(0, int(round(stagger_seconds * 1000))),
    }


async def _run_session_recovery_after_first_frame(
    app: FastAPI | None,
    directory_ready: asyncio.Task[Any],
    startup_jobs: StartupJobGroup,
    callback: Callable[..., Any],
    *,
    worker_name: str,
    stop_keyword: str | None = None,
    marker_resume: asyncio.Task[Any] | None = None,
) -> Any:
    """Reuse the published store and leave first-frame reads ahead of bulk repair."""

    # load_chat_state otherwise opens a second standalone ConversationStore
    # against the same SQLite database while its real owner is still opening.
    await asyncio.shield(directory_ready)
    if app is not None and _startup_cache_prewarm_gate_enabled():
        await _await_startup_prewarm_gate(app)
    if marker_resume is not None:
        # Give the early pass first access even with the stagger disabled.
        # A stuck marker worker must not hold up unrelated session repairs.
        await asyncio.wait({marker_resume}, timeout=_ROUTES_READY_WAIT_TIMEOUT_SECONDS)
    if startup_jobs.should_stop():
        raise asyncio.CancelledError
    return await startup_jobs.run_sync(worker_name, callback, stop_keyword=stop_keyword)


def _resume_restart_marker_sessions_on_startup(*, should_stop: Callable[[], bool] | None = None) -> object:
    """Resume restart-marked turns without the first-frame prewarm gate."""

    from .services.session.startup_recovery import resume_restart_pending_sessions_now

    return resume_restart_pending_sessions_now(should_stop=should_stop)


async def _run_restart_marker_resume_after_directory(
    directory_ready: asyncio.Task[Any],
    startup_jobs: StartupJobGroup,
    local_imports: asyncio.Future[Any],
) -> Any:
    """Let the shared local imports finish before replaying interrupted turns."""

    await asyncio.shield(directory_ready)
    # A stalled, failed or disabled preload must not strand the marker. wait()
    # neither propagates its error nor cancels the shared owner on timeout.
    await asyncio.wait({local_imports}, timeout=_DEFAULT_STARTUP_PREWARM_STAGGER_SECONDS)
    if startup_jobs.should_stop():
        raise asyncio.CancelledError
    return await startup_jobs.run_sync(
        "startup-session-resume-marker-worker",
        _resume_restart_marker_sessions_on_startup,
        stop_keyword="should_stop",
    )


async def _run_config_workspace_prewarm_after_routes_ready(
    app: FastAPI | None, *, startup_jobs: StartupJobGroup | None = None
) -> dict[str, Any]:
    from .services.session.directory_runtime import should_skip_directory_runtime_for_pytest

    if should_skip_directory_runtime_for_pytest():
        return {"skipped": "pytest"}
    return await _run_prewarm_heavy_after_routes_ready(
        app,
        _prewarm_config_workspace_on_startup,
        worker_name="config-workspace-prewarm-worker",
        startup_jobs=startup_jobs,
    )


async def _run_agent_registry_prewarm_after_routes_ready(
    app: FastAPI | None, *, startup_jobs: StartupJobGroup | None = None
) -> dict[str, Any]:
    from .services.session.directory_runtime import should_skip_directory_runtime_for_pytest

    if should_skip_directory_runtime_for_pytest():
        return {"skipped": "pytest"}
    return await _run_prewarm_heavy_after_routes_ready(
        app,
        _prewarm_agent_registry_on_startup,
        worker_name="agent-registry-prewarm-worker",
        startup_jobs=startup_jobs,
    )


async def _run_memory_overview_prewarm_after_routes_ready(
    app: FastAPI | None, *, startup_jobs: StartupJobGroup | None = None
) -> dict[str, Any]:
    from .services.session.directory_runtime import should_skip_directory_runtime_for_pytest

    if should_skip_directory_runtime_for_pytest():
        return {"skipped": "pytest"}
    return await _run_prewarm_heavy_after_routes_ready(
        app,
        _prewarm_memory_overview_on_startup,
        worker_name="memory-overview-prewarm-worker",
        startup_jobs=startup_jobs,
    )


async def _run_prompt_templates_prewarm_after_routes_ready(
    app: FastAPI | None, *, startup_jobs: StartupJobGroup | None = None
) -> dict[str, Any]:
    from .services.session.directory_runtime import should_skip_directory_runtime_for_pytest

    if should_skip_directory_runtime_for_pytest():
        return {"skipped": "pytest"}
    return await _run_prewarm_heavy_after_routes_ready(
        app,
        _prewarm_prompt_templates_on_startup,
        worker_name="prompt-templates-prewarm-worker",
        startup_jobs=startup_jobs,
    )


def _llm_startup_warmup_worker(gate_timings: dict[str, Any] | None = None) -> Any:
    from core.llm.warmup import run_llm_startup_warmup

    timings = dict(gate_timings or {})
    imports = timings.pop("imports", None)
    return run_llm_startup_warmup(gate_timings=timings, preload=imports)


async def _preload_chat_imports(
    app: FastAPI | None, startup_jobs: StartupJobGroup | None,
) -> dict[str, Any] | None:
    """Local SDK and Agent imports only. Never wait for provider probes."""
    from .services.session.directory_runtime import should_skip_directory_runtime_for_pytest

    if should_skip_directory_runtime_for_pytest():
        return None

    async def run_local(name: str, load: Callable[[], Any]) -> Any:
        if startup_jobs is None:
            return await asyncio.to_thread(load)
        return await startup_jobs.run_prewarm(name, load)

    from core.llm.warmup import preload_agent_dependencies, preload_chat_dependencies, prepare_chat_preload

    if not await run_local("chat-imports-config", prepare_chat_preload):
        return None

    async def preload_agent() -> Any:
        # Agent modules need the initial session imports, not the transport
        # SDK. Keep both jobs owned and cancellable by the same lifespan.
        bootstrap = getattr(getattr(app, "state", None), "web_bootstrap_routes_ready_event", None)
        await _await_web_routes_ready_for_prewarm(app, ready_event=bootstrap)
        if startup_jobs is None:
            return await asyncio.to_thread(preload_agent_dependencies)
        return await startup_jobs.run_sync("agent-imports-worker", preload_agent_dependencies)

    # Serialize the two import groups: both are CPU-heavy pure-Python imports
    # sharing modules and the GIL, and the Agent group pulls in tools.Key_Tools
    # for the static tool prewarm. Running them side by side only lengthens
    # both and adds contention during the first-screen request window.
    transport = await run_local("chat-imports-worker", preload_chat_dependencies)
    agent = await preload_agent()
    return {**transport, **agent}


@contextmanager
def _chat_import_budget():
    """Limit Python pauses during local imports in the standalone workbench."""
    previous = gc.get_threshold()
    # The standalone CPython 3.12 worker sets (4096, 10, 10). Other hosts
    # and explicit overrides keep their own policy. A full heap scan in
    # the first submit window otherwise stalls all threads for 130–250 ms.
    if (
        sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 12)
        or not gc.isenabled() or previous != (4096, 10, 10)
    ):
        yield
        return

    batched = (16_384, *previous[1:])
    gc.set_threshold(*batched)
    try:
        yield
    finally:
        if gc.get_threshold() == batched:
            gc.set_threshold(*previous)


async def _run_llm_warmup_after_routes_ready(
    app: FastAPI | None, *, startup_jobs: StartupJobGroup | None = None,
    local_imports: asyncio.Task[Any] | None = None,
) -> Any:
    """Keep network probes behind the full gate, independent of chat recovery."""
    from .services.session.directory_runtime import should_skip_directory_runtime_for_pytest

    if should_skip_directory_runtime_for_pytest():
        return {"skipped": "pytest"}

    async def preload_sdk() -> dict[str, Any] | None:
        from core.llm.warmup import preload_primary_provider_sdk

        # This optional import must not extend first-message readiness or the
        # restart marker's dependency on the local transport and Agent imports.
        imports = (
            await asyncio.shield(local_imports) if local_imports is not None
            else await _preload_chat_imports(app, startup_jobs)
        )
        if imports is None:
            return None
        # Use the existing idle grace, ending early on a durable acknowledgement.
        # A message accepted during local imports also wakes this wait.
        # Foreground calls still load on demand, independently of this gate.
        grace = min(_PRIMARY_SDK_GRACE_SECONDS, _startup_prewarm_stagger_seconds())
        accepted = getattr(getattr(app, "state", None), "web_chat_accepted_event", None)
        if accepted is None:
            await asyncio.sleep(grace)
        elif grace > 0:
            with suppress(TimeoutError):
                await asyncio.wait_for(accepted.wait(), timeout=grace)
        if startup_jobs is None:
            sdk = await asyncio.to_thread(preload_primary_provider_sdk)
        else:
            sdk = await startup_jobs.run_prewarm("primary-sdk-import", preload_primary_provider_sdk)
        return {**imports, **sdk}

    # Feature routes import a second large module graph. Restoring the
    # normal threshold after the SDK alone moved a full scan into the next
    # submit. Cover both startup jobs, restoring before any provider probe.
    with _chat_import_budget():
        gate, imports = await asyncio.gather(_await_startup_prewarm_gate(app), preload_sdk())
    timings = {**gate, "imports": imports}
    if startup_jobs is None:
        return await asyncio.to_thread(_llm_startup_warmup_worker, timings)
    return await startup_jobs.run_prewarm("llm-startup-warmup-worker", _llm_startup_warmup_worker, timings)


async def _warm_knowledge_after_routes_ready(app: FastAPI | None, startup_jobs: StartupJobGroup) -> None:
    from .services.session.directory_runtime import should_skip_directory_runtime_for_pytest

    if should_skip_directory_runtime_for_pytest():
        return

    def warm() -> str:
        from .services.team_knowledge.semantic import warm_prepared_model

        return warm_prepared_model()

    # Share the serialized prewarm lane, but start before the staggered scans:
    # a first memory request should not have to wait for a repository scan.
    await _await_web_routes_ready_for_prewarm(app)
    await startup_jobs.run_prewarm("knowledge-model-prewarm-worker", warm)


def _codebase_map_warmup_worker(
    gate_timings: dict[str, Any] | None = None, *, should_defer: Callable[[], bool] | None = None,
) -> Any:
    from core.prompt_manager.codebase_map_builder import warm_codebase_map_cache
    from .server_shutdown import server_shutdown_requested

    return warm_codebase_map_cache(should_stop=server_shutdown_requested, should_defer=should_defer)


async def _run_codebase_map_warmup_after_routes_ready(
    app: FastAPI | None, *, startup_jobs: StartupJobGroup | None = None
) -> Any:
    """Defer the CODEBASE_MAP cold build behind the shared heavy-prewarm gate.

    The first ``get_codebase_map`` of a fresh process pays a full-repo AST
    parse (~12s on this repo) for the task-focused view scoring, even when the
    persisted map file is still valid. Warming it inside the stagger window
    means the first turn's prompt assembly only pays the warm read (~0.2s).
    The warm runs the exact production code path (same locks, same content
    semantics), never raises, and never runs under pytest.
    """

    from .services.session.directory_runtime import should_skip_directory_runtime_for_pytest

    if should_skip_directory_runtime_for_pytest():
        return {"skipped": "pytest"}

    def chat_submitting() -> bool:
        last = getattr(app.state, "web_last_chat_submit_at", None) if app is not None else None
        return last is not None and time.monotonic() - last < _CHAT_SUBMIT_QUIET_SECONDS

    def warm(timings: dict[str, Any]) -> Any:
        return _codebase_map_warmup_worker(timings, should_defer=chat_submitting)

    while True:
        result = await _run_prewarm_heavy_after_routes_ready(
            app, warm, worker_name="codebase-map-prewarm-worker", startup_jobs=startup_jobs,
        )
        if result.get("skipped") != "foreground":
            return result
        # Wait outside both the map lock and the shared prewarm lane. Re-enter
        # via the startup gate, even when a local operator disabled the stagger.
        await asyncio.sleep(_CHAT_SUBMIT_QUIET_SECONDS)


def is_windows_proactor_disconnect_noise(context: dict[str, Any]) -> bool:
    if os.name != "nt":
        return False
    exception = context.get("exception")
    if not isinstance(exception, ConnectionResetError):
        return False
    fragments = [
        str(context.get("message") or ""),
        repr(context.get("handle")),
        repr(context.get("transport")),
        repr(context.get("protocol")),
    ]
    haystack = " ".join(fragment for fragment in fragments if fragment).lower()
    return "proactorbasepipetransport._call_connection_lost" in haystack


@asynccontextmanager
async def web_workbench_lifespan(app: FastAPI | None):
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    lifespan_started = time.perf_counter()
    startup_readiness.begin_startup(app, started_at=lifespan_started)

    def handle_loop_exception(current_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        if is_windows_proactor_disconnect_noise(context):
            return
        if previous_handler is not None:
            previous_handler(current_loop, context)
            return
        current_loop.default_exception_handler(context)

    _begin_owned_runtime_lifecycle()
    loop.set_exception_handler(handle_loop_exception)
    startup_jobs = StartupJobGroup()
    from .route_bootstrap import register_spa_routes, warm_web_routes_in_background

    # Schedule SDK imports before optional workers. Neither readiness nor
    # interactive requests depend on this task.
    startup_chat_imports = startup_jobs.start_async(
        "startup-chat-imports", _preload_chat_imports(app, startup_jobs),
    )
    startup_chat_imports.add_done_callback(
        lambda task: startup_readiness.observe_local_imports_task(app, task)
    )
    startup_routes_task: asyncio.Task[Any] | None = None
    startup_scene_retention_task: asyncio.Task[Any] | None = None
    if app is not None:
        try:
            register_spa_routes(app)
        except Exception:  # health remains available; route bootstrap reports the failure
            logger.warning("Static workbench shell is unavailable during startup", exc_info=True)
        # Enable async waiters for non-health requests while routes mount in background.
        app.state.web_routes_ready_event = asyncio.Event()
        app.state.web_startup_routes_ready_event = asyncio.Event()
        app.state.web_bootstrap_routes_ready_event = asyncio.Event()
        app.state.web_feature_routes_requested_event = asyncio.Event()
        app.state.web_chat_accepted_event = asyncio.Event()
        # Route import/mount is the cold-start bulk cost — do not await before yield so
        # /api/health can pass and Launcher can open the window early.
        startup_routes_task = startup_jobs.start_async(
            "web-routes-bootstrap",
            warm_web_routes_in_background(app, run_sync=startup_jobs.run_sync),
        )
        if os.environ.get("VIBELUTION_DEFER_RUNTIME_SCENE_RETENTION") == "1":
            startup_scene_retention_task = startup_jobs.start_async(
                "runtime-scene-retention",
                _run_runtime_scene_retention_after_routes_ready(app, startup_jobs=startup_jobs),
            )
    # Snapshot the git commit this backend was started from (best effort, never
    # blocks health). The UI compares it with disk HEAD to flag stale instances.
    startup_code_fingerprint_task = startup_jobs.start_thread(
        "startup-code-fingerprint", _write_running_code_fingerprint_on_startup, app
    )
    # Do not await terminal reconcile before yield — it blocked /api/health readiness
    # and stretched launcher open_launcher_action by the full reconcile cost.
    startup_cli_reconcile_task = startup_jobs.start_thread(
        "startup-cli-terminal-reconcile", _reconcile_cli_agent_terminal_states_on_startup
    )
    startup_knowledge_task = startup_jobs.start_async(
        "startup-knowledge-warmup", _warm_knowledge_after_routes_ready(app, startup_jobs),
    )
    startup_cache_prewarm_task = startup_jobs.start_async(
        "startup-ui-cache-prewarm",
        prewarm_ui_caches_on_startup(
            app=app, startup_jobs=startup_jobs, local_imports=startup_chat_imports,
        ),
    )
    # Local imports overlap feature startup. Provider probes remain deferred.
    startup_llm_warmup_task = startup_jobs.start_async(
        "startup-llm-warmup", _run_llm_warmup_after_routes_ready(
            app, startup_jobs=startup_jobs, local_imports=startup_chat_imports,
        )
    )
    # CODEBASE_MAP cold-build warmup（任务视图首建的全仓 AST parse，本仓实测
    # ~12s）挂同一延迟门；首个正式轮次的 prompt 组装只付温态读成本。
    startup_codebase_map_warmup_task = startup_jobs.start_async(
        "startup-codebase-map-warmup",
        _run_codebase_map_warmup_after_routes_ready(app, startup_jobs=startup_jobs),
    )
    from .services.session.directory_runtime import (
        begin_directory_startup,
        should_skip_directory_runtime_for_pytest,
    )

    if should_skip_directory_runtime_for_pytest():
        startup_directory_task = startup_jobs.start_thread(
            "startup-session-directory", initialize_session_directory_on_startup
        )
    else:
        directory_generation = begin_directory_startup()
        startup_directory_task = startup_jobs.start_thread(
            "startup-session-directory", initialize_session_directory_on_startup, directory_generation
        )
    startup_catalog_task = startup_jobs.start_thread(
        "startup-session-catalog", initialize_session_catalog_on_startup
    )
    # The alias scans are multi-second pure-Python CPU and would hold the GIL
    # against the route mount and the frontend's first request volley; defer
    # them behind route readiness + a settle window unless the operator
    # disables the gate.
    if _startup_cache_prewarm_gate_enabled():
        # Registry prewarm must trail the directory startup task (see the
        # worker): the wait itself happens inside the thread, never blocking
        # startup.
        startup_agent_registry_prewarm_task = startup_jobs.start_async(
            "startup-agent-registry-prewarm",
            _run_agent_registry_prewarm_after_routes_ready(app, startup_jobs=startup_jobs),
        )
        # Config workspace prewarm trails the directory startup task for the
        # same reason (the alias scan reads sessions under the serving root).
        startup_config_workspace_prewarm_task = startup_jobs.start_async(
            "startup-config-workspace-prewarm",
            _run_config_workspace_prewarm_after_routes_ready(app, startup_jobs=startup_jobs),
        )
        # Memory overview + prompt template prewarms pay multi-second cold
        # scans on a fresh process while the frontend's startup volley does
        # not read them; they ride the same deferred gate (ISS-006/007).
        startup_memory_overview_prewarm_task = startup_jobs.start_async(
            "startup-memory-overview-prewarm",
            _run_memory_overview_prewarm_after_routes_ready(app, startup_jobs=startup_jobs),
        )
        startup_prompt_templates_prewarm_task = startup_jobs.start_async(
            "startup-prompt-templates-prewarm",
            _run_prompt_templates_prewarm_after_routes_ready(app, startup_jobs=startup_jobs),
        )
    else:
        startup_agent_registry_prewarm_task = startup_jobs.start_thread(
            "startup-agent-registry-prewarm", _prewarm_agent_registry_on_startup
        )
        startup_config_workspace_prewarm_task = startup_jobs.start_thread(
            "startup-config-workspace-prewarm", _prewarm_config_workspace_on_startup
        )
        startup_memory_overview_prewarm_task = startup_jobs.start_thread(
            "startup-memory-overview-prewarm", _prewarm_memory_overview_on_startup
        )
        startup_prompt_templates_prewarm_task = startup_jobs.start_thread(
            "startup-prompt-templates-prewarm", _prewarm_prompt_templates_on_startup
        )
    startup_agent_inbox_recovery_task = startup_jobs.start_async(
        "startup-agent-inbox-recovery",
        _run_session_recovery_after_first_frame(
            app, startup_directory_task, startup_jobs,
            _recover_wakeable_agent_inbox_messages_on_startup,
            worker_name="startup-agent-inbox-recovery-worker",
        ),
    )
    # Historical orphan scans share the native directory and first-request
    # budget. Live dispatch, receipts and safety owners below stay immediate.
    startup_meeting_driver_recovery_task = _start_meeting_driver_recovery_job(
        startup_jobs, app=app, directory_ready=startup_directory_task,
    )
    startup_chat_room_round_recovery_task = startup_jobs.start_async(
        "startup-chat-room-round-recovery",
        _run_session_recovery_after_first_frame(
            app, startup_directory_task, startup_jobs,
            _recover_orphaned_chat_room_rounds_on_startup,
            worker_name="startup-chat-room-round-recovery-worker",
        ),
    )
    startup_command_attempt_recovery_task = startup_jobs.start_async(
        "startup-command-attempt-recovery",
        _run_session_recovery_after_first_frame(
            app, startup_directory_task, startup_jobs,
            _recover_hypothesis_command_attempts_on_startup,
            worker_name="startup-command-attempt-recovery-worker",
        ),
    )
    # Resume ahead of the bulk sweep, without racing the SDK import lock.
    marker_resume = startup_jobs.start_async(
        "startup-session-resume-marker",
        _run_restart_marker_resume_after_directory(
            startup_directory_task, startup_jobs, startup_chat_imports,
        ),
    )
    # Session startup recovery sweep (interrupted turns + queue drain). Kept
    # adjacent to the other *_recovery_* hooks; later recovery hooks append
    # below this block.
    startup_session_recovery_task = startup_jobs.start_async(
        "startup-session-recovery",
        _run_session_recovery_after_first_frame(
            app, startup_directory_task, startup_jobs,
            _recover_interrupted_session_turns_on_startup,
            worker_name="startup-session-recovery-worker",
            marker_resume=marker_resume,
            stop_keyword="should_stop",
        ),
    )
    # Subagent address orphan sweep (crash-left running records). Same
    # best-effort recovery family; see core/orchestration/subagent_address.py.
    startup_jobs.start_async(
        "startup-subagent-address-recovery",
        _run_session_recovery_after_first_frame(
            app, startup_directory_task, startup_jobs,
            _recover_stale_subagent_addresses_on_startup,
            worker_name="startup-subagent-address-recovery-worker",
            stop_keyword="should_stop",
        ),
    )
    startup_research_task_recovery = _start_research_task_recovery_job(
        startup_jobs, startup_session_recovery_task,
    )
    startup_challenge_fence_validation_task = startup_jobs.start_thread(
        "startup-challenge-fence-validation", _validate_challenge_fence_config_on_startup
    )
    startup_main_worktree_guard_task = startup_jobs.start_thread(
        "startup-main-worktree-guard", _report_dirty_main_worktree_on_startup
    )
    startup_external_agent_reconcile_task = startup_jobs.start_async(
        "startup-external-agent-reconcile",
        reconcile_external_agent_tasks_forever(startup_jobs=startup_jobs),
    )
    startup_pa_patrol_task = _start_pa_patrol_job(startup_jobs)
    startup_workflow_runtime_task = _start_workflow_runtime_job(startup_jobs, app=app)
    if app is not None:
        app.state.web_research_r4_runtime_startup_task = startup_jobs.start_thread(
            "startup-research-r4-runtime", _start_research_r4_runtime, app, stop_keyword="should_stop",
        )
    startup_research_r3_runtime_task = _start_research_r3_runtime_job(startup_jobs, app=app)
    startup_generic_workflow_task = startup_jobs.start_async(
        "startup-generic-workflows",
        _start_generic_workflows_after_session_recovery(startup_session_recovery_task, startup_jobs),
    )
    startup_virtual_human_life_task = startup_jobs.start_async(
        "startup-virtual-human-life",
        _run_virtual_human_life_after_startup_imports(app, startup_jobs),
    )
    startup_perception_task = startup_jobs.start_async(
        "startup-agent-perception", _start_perception_after_routes_ready(app, startup_jobs),
    )
    # Frontend auto-switch: after a frontend-only merge the closeout publishes a
    # fresh active release, and this periodic task moves the pinned serving
    # release onto it in-process when the switch safety gates allow — no backend
    # restart, new requests pick the merged UI up after a page refresh. The
    # loop skips itself under pytest and gives startup a quiet grace period
    # first; see core/web/services/frontend_auto_switch.py.
    startup_jobs.start_async(
        "startup-frontend-auto-switch",
        _run_frontend_auto_switch_forever(app, startup_jobs=startup_jobs),
    )

    def consume_startup_task_result(task: asyncio.Task[Any], *, message: str) -> None:
        try:
            task.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001 - route task failures use the loop handler
            loop.call_exception_handler(
                {
                    "message": message,
                    "exception": exc,
                }
            )

    if startup_routes_task is not None:
        startup_routes_task.add_done_callback(
            lambda task: consume_startup_task_result(task, message="Web route bootstrap failed during startup.")
        )
    if startup_scene_retention_task is not None:
        startup_scene_retention_task.add_done_callback(
            lambda task: consume_startup_task_result(
                task, message="Runtime scene retention task failed during startup."
            )
        )
    startup_main_worktree_guard_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task, message="main worktree guard failed during startup."
        )
    )
    startup_cli_reconcile_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task, message="CLI agent terminal reconcile failed during startup."
        )
    )
    startup_knowledge_task.add_done_callback(
        lambda task: consume_startup_task_result(task, message="Offline knowledge model warmup failed.")
    )
    startup_cache_prewarm_task.add_done_callback(
        lambda task: consume_startup_task_result(task, message="UI cache prewarm failed during startup.")
    )
    startup_llm_warmup_task.add_done_callback(
        lambda task: consume_startup_task_result(task, message="LLM startup warmup failed during startup.")
    )
    startup_codebase_map_warmup_task.add_done_callback(
        lambda task: consume_startup_task_result(task, message="CODEBASE_MAP startup warmup failed during startup.")
    )
    startup_directory_task.add_done_callback(
        lambda task: startup_readiness.observe_directory_startup_task(app, task)
    )
    startup_directory_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task, message="Session directory store startup failed."
        )
    )
    startup_catalog_task.add_done_callback(
        lambda task: consume_startup_task_result(task, message="Session catalog startup failed.")
    )
    startup_agent_registry_prewarm_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task, message="Agent registry prewarm failed during startup."
        )
    )
    startup_config_workspace_prewarm_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task, message="Config workspace prewarm failed during startup."
        )
    )
    startup_memory_overview_prewarm_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task, message="Memory overview prewarm failed during startup."
        )
    )
    startup_prompt_templates_prewarm_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task, message="Prompt template prewarm failed during startup."
        )
    )
    startup_agent_inbox_recovery_task.add_done_callback(
        lambda task: consume_startup_task_result(task, message="Agent inbox recovery failed during startup.")
    )
    startup_meeting_driver_recovery_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task, message="Challenge meeting driver recovery failed during startup."
        )
    )
    startup_chat_room_round_recovery_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task, message="Chat room round startup recovery failed during startup."
        )
    )
    startup_command_attempt_recovery_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task, message="Hypothesis command attempt recovery failed during startup."
        )
    )
    startup_session_recovery_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task, message="Session startup recovery sweep failed during startup."
        )
    )
    startup_generic_workflow_task.add_done_callback(
        lambda task: consume_startup_task_result(task, message="User workflow recovery failed during startup.")
    )
    startup_challenge_fence_validation_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task,
            message=(
                "research.challenge_meeting_per_call_budget_ms is out of the "
                "governed domain; fix the operator config before scheduling "
                "Challenge meetings."
            ),
        )
    )
    startup_external_agent_reconcile_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task, message="External Agent task reconciliation stopped unexpectedly."
        )
    )
    if startup_research_task_recovery is not None:
        startup_research_task_recovery.add_done_callback(
            lambda task: consume_startup_task_result(
                task, message="Research task recovery stopped unexpectedly."
            )
        )
    startup_perception_task.add_done_callback(
        lambda task: consume_startup_task_result(task, message="Agent perception scheduler startup failed.")
    )
    startup_code_fingerprint_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task, message="Running-code fingerprint snapshot failed during startup."
        )
    )
    if startup_workflow_runtime_task is not None:
        startup_workflow_runtime_task.add_done_callback(
            lambda task: consume_startup_task_result(
                task, message="Research workflow Ledger runtime failed during startup."
            )
        )
    startup_virtual_human_life_task.add_done_callback(
        lambda task: consume_startup_task_result(
            task, message="Virtual human life runtime stopped unexpectedly."
        )
    )
    startup_scene_event_task: asyncio.Task[Any] | None = None
    try:
        # Schedule the informational event immediately before yield, but do not
        # import the runtime-scene/LLM graph until health is already available.
        try:
            startup_scene_event_task = startup_jobs.start_thread(
                "startup-ready-scene-event",
                _record_backend_ready_scene_event,
                pre_yield_ms=max(0, int((time.perf_counter() - lifespan_started) * 1000)),
                routes_ready=bool(
                    app is not None and getattr(app.state, "web_routes_registered", False)
                ),
                background_tasks=[
                    *(["web_routes_bootstrap"] if startup_routes_task is not None else []),
                    "cli_terminal_reconcile",
                    "ui_cache_prewarm",
                    "session_directory",
                    "session_catalog",
                    "agent_registry_prewarm",
                    "config_workspace_prewarm",
                    "agent_inbox_recovery",
                    "meeting_driver_recovery",
                    "chat_room_round_recovery",
                    "command_attempt_recovery",
                    "session_recovery_sweep",
                    "research_task_recovery",
                    "generic_team_workflows",
                    "challenge_fence_config_validation",
                    "external_agent_task_reconcile",
                    "virtual_human_life",
                ],
            )
        except Exception as exc:  # noqa: BLE001 - health must not depend on diagnostics
            logger.debug("Backend ready runtime-scene task scheduling failed: %s", type(exc).__name__)
        yield
    finally:
        deadline = time.monotonic() + LIFESPAN_SHUTDOWN_TIMEOUT_SECONDS
        shutdown_clean = True
        startup_jobs.request_stop()

        # Start every producer's stop operation before waiting for any one of
        # them. A slow startup worker must not consume the deadline before the
        # session/tool/process owners even receive their stop requests.
        producer_group = asyncio.gather(
            _run_shutdown_step(
                "virtual-human-stop",
                lambda: run_sync_bounded(
                    _stop_virtual_human_life_runtime,
                    deadline_at=deadline,
                    name="shutdown-virtual-human",
                ),
                deadline=deadline,
            ),
            _run_shutdown_step(
                "startup-jobs", startup_jobs.shutdown(deadline=deadline), deadline=deadline,
            ),
            _run_shutdown_step(
                "research-workflow-stop",
                lambda: run_sync_bounded(
                    _stop_research_workflow_runtime,
                    deadline_at=deadline,
                    name="shutdown-research-workflow",
                ),
                deadline=deadline,
            ),
            _run_shutdown_step(
                "owned-runtime-resources",
                _shutdown_owned_runtime_resources(deadline=deadline),
                deadline=deadline,
            ),
        )
        while not producer_group.done():
            try:
                await asyncio.shield(producer_group)
            except asyncio.CancelledError:
                logger.warning("Workbench shutdown cancelled; continuing producer retirement.")
        human_stop_ok, startup_result, workflow_stop_ok, owned_result = producer_group.result()
        human_closed = _sync_owner_result_is_clean(human_stop_ok)
        workflow_closed = _sync_owner_result_is_clean(workflow_stop_ok)
        runtime_closed = bool(isinstance(owned_result, dict) and owned_result.get("closed") is True)
        startup_closed = bool(isinstance(startup_result, dict) and startup_result.get("closed") is True)
        shutdown_clean &= human_closed and startup_closed and workflow_closed and runtime_closed
        # A retired startup callback can have failed without leaving a live
        # worker. Preserve that diagnostic failure, but still close stores
        # safely once all physical startup owners have finished.
        startup_joined = startup_closed or bool(
            isinstance(startup_result, dict)
            and "pendingTasks" in startup_result and "pendingWorkers" in startup_result
            and not startup_result["pendingTasks"] and not startup_result["pendingWorkers"]
        )
        if human_closed and startup_joined and workflow_closed and runtime_closed:
            stores_ok = await _run_shutdown_step(
                "session-stores",
                lambda: run_sync_bounded(
                    shutdown_session_catalog_on_shutdown,
                    deadline_at=deadline,
                    name="shutdown-session-stores",
                    deadline=deadline,
                ),
                deadline=deadline,
            )
            stores_closed = _sync_owner_result_is_clean(stores_ok)
            shutdown_clean &= stores_closed
            if stores_closed:
                transcript_ok = await _run_shutdown_step(
                    "transcript-writer",
                    lambda: run_sync_bounded(
                        _shutdown_transcript_writer,
                        deadline_at=deadline,
                        name="shutdown-transcript-writer",
                        deadline=deadline,
                    ),
                    deadline=deadline,
                )
                transcript_closed = _sync_owner_result_is_clean(transcript_ok)
                transcript_result = (
                    transcript_ok[1]
                    if transcript_closed and isinstance(transcript_ok[1], dict)
                    else {}
                )
                shutdown_clean &= bool(
                    transcript_closed
                    and transcript_result.get("drained") is True
                    and not transcript_result.get("write_failures", 0)
                    and not transcript_result.get("dropped_writes", 0)
                )
            else:
                logger.error("Transcript writer kept open while session stores are still retiring.")
        else:
            logger.error("Session stores kept open while runtime producers are still unjoined.")
            shutdown_clean = False
        if shutdown_clean:
            mark_server_shutdown_clean()
        else:
            logger.error("Workbench shutdown left one or more owned resources unverified.")
        loop.set_exception_handler(previous_handler)


def _stop_virtual_human_life_runtime() -> None:
    from .services.virtual_human_life_service import stop_virtual_human_life_runtime

    stop_virtual_human_life_runtime()


def _shutdown_transcript_writer(*, deadline: float) -> dict[str, Any]:
    # Diagnostics must not create a new writer merely to shut it down.
    module = sys.modules.get("core.logging.transcript_logger")
    if module is None:
        return {"closed": True, "drained": True}
    return module.shutdown_transcript_logger(deadline=deadline)


def _sync_owner_result_is_clean(result: Any) -> bool:
    return bool(
        isinstance(result, tuple)
        and len(result) == 2
        and result[0] is True
        and not (isinstance(result[1], dict) and result[1].get("closed") is False)
    )


async def _run_shutdown_step(name: str, awaitable: Any, *, deadline: float) -> Any:
    started = time.perf_counter()
    try:
        return await _run_shutdown_step_owned(name, awaitable, deadline=deadline)
    finally:
        shutdown_logger.info("Shutdown stage %s settled in %.1f ms", name, (time.perf_counter() - started) * 1000)


async def _run_shutdown_step_owned(name: str, awaitable: Any, *, deadline: float) -> Any:
    """Isolate one owner failure/cancellation and still run later cleanup."""

    try:
        if callable(awaitable):
            awaitable = awaitable()
        task = asyncio.create_task(awaitable, name=f"shutdown-{name}")
    except asyncio.CancelledError:
        logger.error("Workbench shutdown step could not start because it was cancelled: %s", name)
        return None
    except Exception as exc:  # noqa: BLE001 - setup/import failure must not skip later owners
        logger.error("Workbench shutdown step could not start: %s (%s)", name, type(exc).__name__)
        return None
    while not task.done():
        remaining = remaining_seconds(deadline)
        if remaining <= 0:
            task.cancel()
            logger.error("Workbench shutdown step exceeded the shared deadline: %s", name)
            return None
        try:
            await asyncio.wait({task}, timeout=min(0.05, remaining))
        except asyncio.CancelledError:
            logger.warning("Workbench shutdown step was cancelled; continuing cleanup: %s", name)
    if task.cancelled():
        logger.error("Workbench shutdown step ended cancelled: %s", name)
        return None
    try:
        return task.result()
    except asyncio.CancelledError:
        logger.error("Workbench shutdown owner raised CancelledError: %s", name)
    except Exception as exc:  # noqa: BLE001 - one owner must not skip later cleanup
        logger.error("Workbench shutdown owner failed: %s (%s)", name, type(exc).__name__)
    return None


def _begin_owned_runtime_lifecycle() -> None:
    # Fresh processes already have open admission gates. Only reopen owners
    # from a previous lifespan; importing them here would delay cold health.
    failures: list[str] = []
    for module_name, begin_name in (
        ("core.infrastructure.background_tasks", "begin_background_task_lifecycle"),
        ("core.web.services.cli_agent_terminal_service", "begin_cli_agent_terminal_lifecycle"),
        ("core.web.services.session_service", "begin_session_service_lifecycle"),
        ("core.infrastructure.tool_execution_scope", "begin_tool_execution_lifecycle"),
        ("core.web.services.chat_room_service", "begin_chat_room_lifecycle"),
        ("core.web.services.team_workflow.meeting_runtime", "begin_meeting_discussion_lifecycle"),
        ("core.web.services.team_workflow.research_runtime.hypothesis_command_attempts", "begin_hypothesis_command_lifecycle"),
        ("core.logging.transcript_logger", "begin_transcript_logger_lifecycle"),
        ("core.web.services.agent_perception.runtime", "begin_agent_perception_lifecycle"),
    ):
        module = sys.modules.get(module_name)
        if module is not None:
            try:
                result = getattr(module, begin_name)()
                if (isinstance(result, dict) and result.get("opened") is False
                        and result.get("present") is not False):
                    failures.append(module_name)
                    logger.error("Owned runtime lifecycle could not reopen: %s", module_name)
            except Exception as exc:  # noqa: BLE001 - assess every loaded owner
                failures.append(module_name)
                logger.error(
                    "Owned runtime lifecycle reopen failed: %s (%s)",
                    module_name,
                    type(exc).__name__,
                )
    if failures:
        raise RuntimeError("Owned runtime lifecycle could not reopen: " + ", ".join(failures))


async def _shutdown_owned_runtime_resources(*, deadline: float | None = None) -> dict[str, Any]:
    if deadline is None:
        deadline = time.monotonic() + LIFESPAN_SHUTDOWN_TIMEOUT_SECONDS

    def _stop_background_tasks() -> Any:
        from core.infrastructure.background_tasks import shutdown_background_tasks

        return shutdown_background_tasks()

    def _stop_perception() -> Any:
        from .services.agent_perception.runtime import stop_agent_perception_scheduler

        return stop_agent_perception_scheduler(wait=True, deadline=deadline)

    def _stop_cli_terminals() -> Any:
        from .services.cli_agent_terminal_service import shutdown_cli_agent_terminal_sessions

        return shutdown_cli_agent_terminal_sessions()

    def _stop_session_executors() -> Any:
        from .services.session_service import shutdown_session_service

        return shutdown_session_service(deadline=deadline)

    def _stop_tool_executors() -> Any:
        from core.infrastructure.tool_execution_scope import shutdown_tool_execution
        return shutdown_tool_execution(deadline=deadline)

    def _stop_chat_room_executors() -> Any:
        from .services.chat_room_service import shutdown_chat_room_executors
        return shutdown_chat_room_executors(deadline=deadline)

    def _stop_meeting_executor() -> Any:
        from .services.team_workflow.meeting_runtime import shutdown_meeting_discussion_executor
        return shutdown_meeting_discussion_executor(deadline=deadline)

    def _stop_command_executor() -> Any:
        from .services.team_workflow.research_runtime.hypothesis_command_attempts import shutdown_hypothesis_command_executor
        return shutdown_hypothesis_command_executor(deadline=deadline)

    def _stop_generic_workflows() -> Any:
        module = sys.modules.get("core.web.services.generic_team_workflow_service")
        if module is None:
            return {"closed": True, "present": False}
        return module.shutdown_generic_workflow_executor(deadline=deadline)

    owners = (
        ("agent-perception", _stop_perception, {}),
        ("background-tasks", _stop_background_tasks, {}),
        ("cli-terminals", _stop_cli_terminals, {}),
        ("session-executors", _stop_session_executors, {}),
        ("physical-tools", _stop_tool_executors, {}),
        ("chat-room-executors", _stop_chat_room_executors, {}),
        ("meeting-discussion", _stop_meeting_executor, {}),
        ("hypothesis-commands", _stop_command_executor, {}),
    )

    async def _shutdown_owner(name: str, callback: Callable[..., Any], kwargs: dict[str, Any]) -> bool:
        started = time.perf_counter()
        try:
            completed, result = await run_sync_bounded(
                callback,
                deadline_at=deadline,
                name=f"shutdown-{name}",
                **kwargs,
            )
        except asyncio.CancelledError:
            logger.error("Owned runtime shutdown cancelled: %s", name)
            return False
        except Exception as exc:  # noqa: BLE001 - isolate each runtime owner
            logger.error("Owned runtime shutdown failed: %s (%s)", name, type(exc).__name__)
            return False
        finally:
            shutdown_logger.info("Shutdown owner %s settled in %.1f ms", name, (time.perf_counter() - started) * 1000)
        if not completed or not isinstance(result, dict) or result.get("closed") is not True:
            logger.error("Owned runtime shutdown incomplete: %s", name)
            return False
        return True

    # Fence workflow producers before closing their canonical Session workers.
    generic_closed = await _shutdown_owner("generic-team-workflows", _stop_generic_workflows, {})
    results = await asyncio.gather(
        *(_shutdown_owner(name, callback, kwargs) for name, callback, kwargs in owners),
        return_exceptions=True,
    )
    return {
        "closed": generic_closed and all(result is True for result in results),
        "owners": ["generic-team-workflows", *[name for name, _, _ in owners]],
    }



def _start_research_workflow_runtime(
    *, hypothesis_recovery_delay_s: float = 0.0,
    should_stop: Callable[[], bool] | None = None,
) -> str:
    from .services.team_workflow.research_runtime.runtime_factory import (
        start_production_workflow_runtime,
    )

    return start_production_workflow_runtime(
        hypothesis_recovery_delay_s=hypothesis_recovery_delay_s,
        should_stop=should_stop,
    )


def _begin_generic_workflow_runtime(*, should_stop: Callable[[], bool] | None = None) -> dict[str, Any]:
    from .services.generic_team_workflow_service import begin_generic_workflow_lifecycle

    result = begin_generic_workflow_lifecycle(should_stop=should_stop)
    if result.get("opened") is False and result.get("skipped") != "lifespan_stopping":
        raise RuntimeError("User workflow executor could not reopen safely.")
    return result


async def _start_generic_workflows_after_session_recovery(
    session_recovery: asyncio.Task[Any], startup_jobs: StartupJobGroup,
) -> dict[str, Any]:
    # Native recovery may replace a Turn with a verified resume child. Wait for
    # that sweep before judging old workflow attempts or accepting new runs.
    await asyncio.shield(session_recovery)
    return await startup_jobs.run_sync(
        "startup-generic-workflow-owner", _begin_generic_workflow_runtime, stop_keyword="should_stop",
    )


def _start_workflow_runtime_job(startup_jobs: StartupJobGroup, *, app: FastAPI | None = None):
    """Start the Ledger-backed research workflow runtime (workers + reads)."""

    kwargs = {}
    if app is not None and _startup_cache_prewarm_gate_enabled():
        kwargs["hypothesis_recovery_delay_s"] = _startup_prewarm_stagger_seconds()
        event = getattr(app.state, "web_startup_routes_ready_event", None)
        if event is not None:
            def can_start():
                return (not startup_jobs.should_stop()
                        and getattr(app.state, "web_startup_routes_registered", False)
                        and not getattr(app.state, "web_routes_error", "")
                        and not getattr(app.state, "web_routes_cancelled", False))

            async def after_startup_reads():
                from .route_bootstrap import _await_feature_route_demand

                await event.wait()
                if not can_start():
                    return None
                # Reuse the latched feature demand and its bounded headless
                # fallback; this is not another fixed startup delay.
                await _await_feature_route_demand(app)
                if not can_start():
                    return None
                return await startup_jobs.run_sync(
                    "startup-workflow-runtime-worker", _start_research_workflow_runtime,
                    stop_keyword="should_stop", **kwargs,
                )

            task = startup_jobs.start_async("startup-workflow-runtime", after_startup_reads())
            app.state.web_workflow_runtime_startup_task = task
            return task
    task = startup_jobs.start_thread(
        "startup-workflow-runtime", _start_research_workflow_runtime,
        stop_keyword="should_stop", **kwargs,
    )
    if app is not None:
        app.state.web_workflow_runtime_startup_task = task
    return task


def _stop_research_workflow_runtime() -> None:
    from .services.team_workflow.research_runtime.runtime_factory import (
        stop_production_workflow_runtime,
    )

    stop_production_workflow_runtime()


def _start_research_r4_runtime(app: FastAPI, *, should_stop: Callable[[], bool]) -> None:
    from .services.research_r4_runtime import serve_residents

    serve_residents(app, should_stop=should_stop)


def _start_research_r3_runtime(*, should_stop: Callable[[], bool]) -> dict[str, Any]:
    """Run the R3 lease/ledger maintenance and Dawn fixture worker loop."""

    from .services.research_r3_runtime import run_research_r3_runtime

    return run_research_r3_runtime(should_stop=should_stop)


def _start_research_r3_runtime_job(
    startup_jobs: StartupJobGroup, *, app: FastAPI | None = None
) -> asyncio.Task[Any]:
    task = startup_jobs.start_thread(
        "startup-research-r3-runtime",
        _start_research_r3_runtime,
        stop_keyword="should_stop",
    )
    if app is not None:
        app.state.web_research_r3_runtime_startup_task = task
    return task


def _write_running_code_fingerprint_on_startup(app: Any | None = None) -> None:
    from .services.code_freshness import write_running_code_fingerprint

    project_root = Path(str(os.environ.get("VIBELUTION_WORKSPACE_ROOT") or Path(__file__).resolve().parents[2])).resolve()
    serving = getattr(getattr(app, "state", None), "serving_metadata", None)
    write_running_code_fingerprint(
        project_root=project_root,
        source="web_workbench_lifespan",
        serving_metadata=serving if isinstance(serving, dict) else None,
    )


def _run_frontend_auto_switch_forever(app: Any | None, *, startup_jobs: Any = None) -> Any:
    """Lifespan entry for the periodic serving-release auto-switch.

    Same project-root resolution as ``_write_running_code_fingerprint_on_startup``
    (workspace root env first, checkout root fallback).  The loop skips itself
    under pytest, so tests of the switch logic drive the service module directly.
    Must return a coroutine even for ``app=None``: the caller hands it to
    ``startup_jobs.start_async`` unconditionally.
    """

    async def _run() -> Any:
        if app is None:
            return None
        from .services.frontend_auto_switch import (
            resolve_auto_switch_project_root,
            run_frontend_auto_switch_forever,
        )

        workspace_env = os.environ.get("VIBELUTION_WORKSPACE_ROOT")
        project_root = (
            Path(str(workspace_env)) if workspace_env else resolve_auto_switch_project_root()
        ).resolve()
        return await run_frontend_auto_switch_forever(
            app=app, project_root=project_root, startup_jobs=startup_jobs
        )

    return _run()


def _prewarm_git_memory_on_startup() -> tuple[Any, int]:
    from core.infrastructure import git_memory

    # Warm the code-freshness verdict cache FIRST (45s fast-path TTL): the
    # frontend polls freshness ~20s after boot while refresh_git_memory's
    # subprocess-heavy pass runs for tens of seconds, and resolving freshness
    # after the refresh made that first poll miss the cache, pay the full
    # git-backed resolution itself, and then have the prewarm repeat the same
    # walk (double compute).  Resolving before the refresh fills the cache in
    # time for the first poll and removes the duplicate scan.  Best effort — a
    # freshness failure never fails git prewarm.
    try:
        from .routes.runtime import PROJECT_ROOT
        from .services.code_freshness import resolve_code_freshness

        resolve_code_freshness(project_root=PROJECT_ROOT)
    except Exception:  # noqa: BLE001 - freshness prewarm is best effort
        pass
    started = time.perf_counter()
    state = git_memory.refresh_git_memory(force=True)
    # durationMs stays scoped to the git memory refresh itself.
    return state, max(0, int((time.perf_counter() - started) * 1000))


def _prewarm_config_workspace_on_startup(gate_timings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Warm the config workspace payload cache before the first request.

    ``GET /api/config/workspace`` pays a multi-second full rebuild on a cold
    cache (the model-alias usage scan walks six sources per alias, including
    two full rglob traversals). config_service's per-key single-flight shares
    one build across this prewarm thread and any early request volley, so
    boot-time requests wait for this build instead of each paying the slow
    path. The session directory startup task aligns the serving root the
    alias scan reads, so wait for it (bounded) first — same reason as the
    registry prewarm. Pytest skips like the directory runtime itself.
    ``gate_timings`` (routes-ready wait + settle stagger, from the gated async
    wrapper) is merged into the reported timings when present.
    """

    from .services.session.directory_runtime import (
        should_skip_directory_runtime_for_pytest,
        wait_for_directory_startup,
    )

    if should_skip_directory_runtime_for_pytest():
        return {"skipped": "pytest"}
    wait_for_directory_startup()
    from .services import config_service

    started = time.perf_counter()
    config_service.prewarm_config_workspace()
    timings = {"totalMs": max(0, int((time.perf_counter() - started) * 1000))}
    if isinstance(gate_timings, dict) and gate_timings:
        timings.update(gate_timings)
    try:
        from .services.runtime_scene_service import record_runtime_scene_event

        record_runtime_scene_event(
            "config",
            "startup_prewarm",
            "config.workspace_prewarmed",
            message="Config workspace payload cache was prewarmed at startup.",
            outcome="completed",
            fields=dict(timings),
            lifecycle=True,
        )
    except Exception:  # noqa: BLE001 - prewarm diagnostics are best effort
        pass
    return timings


def _prewarm_agent_registry_on_startup(gate_timings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Warm the Agent registry repair + summary caches before the first request.

    The session directory startup task is what aligns
    ``agent_directory_service.PROJECT_ROOT`` with the serving root, so wait for
    it (bounded, same pattern as directory_bridge readers) before warming;
    otherwise the repair cache would be built against the wrong registry.
    Pytest skips like the directory runtime itself: boot-time heavy work has no
    value under TestClient lifespans and must never touch the real checkout.
    ``gate_timings`` (routes-ready wait + settle stagger, from the gated async
    wrapper) is merged into the reported timings when present.
    """

    from .services.session.directory_runtime import (
        should_skip_directory_runtime_for_pytest,
        wait_for_directory_startup,
    )

    if should_skip_directory_runtime_for_pytest():
        return {"skipped": "pytest"}
    wait_for_directory_startup()
    from .services import agent_directory_service

    started = time.perf_counter()
    timings = agent_directory_service.prewarm_registry_caches()
    timings["totalMs"] = max(0, int((time.perf_counter() - started) * 1000))
    if isinstance(gate_timings, dict) and gate_timings:
        timings.update(gate_timings)
    try:
        from .services.runtime_scene_service import record_runtime_scene_event

        record_runtime_scene_event(
            "agent_directory",
            "startup_prewarm",
            "agent_directory.registry_prewarmed",
            message="Agent registry repair and summary caches were prewarmed at startup.",
            outcome="completed",
            fields=dict(timings),
            lifecycle=True,
        )
    except Exception:  # noqa: BLE001 - prewarm diagnostics are best effort
        pass
    return timings


def _prewarm_memory_overview_on_startup(gate_timings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Warm the Memory overview section caches before the first Memory page request.

    ``GET /api/memory/overview`` pays a multi-second cold scan on a fresh
    process; ``memory_service.prewarm_memory_overview_cache`` runs the exact
    production read path (``include_content=False``) once so the first poll
    replays warm section caches. That function carries its own inflight
    dedup and completed/failed scene events, so this worker only trails the
    directory startup (bounded) and merges the shared gate timings into the
    reported fields. Pytest skips like the directory runtime itself:
    boot-time heavy work must never touch the real checkout.
    """

    from .services.session.directory_runtime import (
        should_skip_directory_runtime_for_pytest,
        wait_for_directory_startup,
    )

    if should_skip_directory_runtime_for_pytest():
        return {"skipped": "pytest"}
    wait_for_directory_startup()
    from .services import memory_service

    timings = memory_service.prewarm_memory_overview_cache(reason="startup")
    if isinstance(gate_timings, dict) and gate_timings:
        timings.update(gate_timings)
    return timings


def _prewarm_prompt_templates_on_startup(gate_timings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Warm the prompt template repair cache before the first request.

    ``GET /api/prompt-templates`` pays a multi-second cold repair on a fresh
    process (full index read + builtin merge + possible workspace writes);
    ``prompt_template_service.prewarm_prompt_templates_cache`` runs the exact
    production repair path once, filling the index read cache so the first
    page request replays warm payloads and reporting its own completed/failed
    scene event. Trailing the directory startup (bounded) keeps this scan from
    stacking on the directory work like the other prewarms. Pytest skips like
    the directory runtime itself.
    """

    from .services.session.directory_runtime import (
        should_skip_directory_runtime_for_pytest,
        wait_for_directory_startup,
    )

    if should_skip_directory_runtime_for_pytest():
        return {"skipped": "pytest"}
    wait_for_directory_startup()
    from .services import prompt_template_service

    timings = prompt_template_service.prewarm_prompt_templates_cache()
    if isinstance(gate_timings, dict) and gate_timings:
        timings.update(gate_timings)
    return timings


def _prewarm_key_tool_definitions() -> Any:
    from tools import Key_Tools

    return Key_Tools.prewarm_key_tool_definitions()


def _prewarm_web_search_availability() -> Any:
    from tools import web_search_tool

    return web_search_tool.autoglm_search_tool_availability(force=True)


async def prewarm_ui_caches_on_startup(
    *, app: FastAPI | None = None, startup_jobs: StartupJobGroup | None = None,
    local_imports: asyncio.Future[Any] | None = None,
) -> None:
    async def run(name: str, load: Callable[[], Any]) -> Any:
        if startup_jobs is None:
            return await asyncio.to_thread(load)
        return await startup_jobs.run_prewarm(name, load)

    # Agent construction needs static schemas on the first turn. Building
    # definitions does not probe tool availability or execute tools.
    defer_scans = app is not None and _startup_cache_prewarm_gate_enabled()
    if defer_scans:
        bootstrap = getattr(app.state, "web_bootstrap_routes_ready_event", None)
        await _await_web_routes_ready_for_prewarm(app, ready_event=bootstrap)
        if local_imports is not None:
            # The Agent import group loads tools.Key_Tools, so trailing it
            # turns this prewarm into the cheap definition build (~0.2s) and
            # keeps only one heavy import thread in the first-screen window.
            # A failed, cancelled or stalled import owner must never strand
            # the static tool cache; fall through after the bounded wait.
            await asyncio.wait(
                {local_imports}, timeout=_DEFAULT_STARTUP_PREWARM_STAGGER_SECONDS,
            )
    try:
        await run("startup-key-tools-prewarm", _prewarm_key_tool_definitions)
    except Exception:
        logger.exception("Static tool prewarm failed; first use will retry.")
    else:
        startup_readiness.mark_startup_point(app, "staticTools")

    gate_timings = {"waitedForRoutesMs": 0, "staggerMs": 0}
    if defer_scans:
        gate_timings = await _await_startup_prewarm_gate(app)

    started = time.perf_counter()
    _, (git_state, git_duration_ms) = await asyncio.gather(
        run("startup-web-search-prewarm", _prewarm_web_search_availability),
        run("startup-git-memory-prewarm", _prewarm_git_memory_on_startup),
    )
    from .services.runtime_scene_service import record_runtime_scene_event

    record_runtime_scene_event(
        "runtime_manager",
        "startup_prewarm",
        "runtime.startup.git_memory_prewarmed",
        message="Git memory startup prewarm completed.",
        outcome="completed",
        fields={
            **gate_timings,
            "durationMs": git_duration_ms,
            "totalPrewarmMs": max(0, int((time.perf_counter() - started) * 1000)),
            "available": bool(getattr(git_state, "available", False)),
            "dirty": bool(getattr(git_state, "dirty", False)),
            "headPresent": bool(getattr(git_state, "head_rev", None)),
            "indexedHeadPresent": bool(getattr(git_state, "indexed_head_rev", None)),
        },
        lifecycle=True,
    )
