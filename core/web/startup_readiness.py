"""Read-only first-message readiness and minimal backend startup timing.

Every helper here is best-effort instrumentation: failures are swallowed and
logged at debug level so startup and request paths never change behavior.
State lives on ``app.state``; health reads plain booleans without importing
runtime-scene or model services. Runtime-scene event writes run on daemon
threads so health and the first request are never blocked by diagnostics.

First-message hard dependencies were verified from the admission path:

* ``WaitForWebRoutesMiddleware`` treats ``POST /api/sessions/{id}/messages`` as
  a startup route. It waits on ``web_startup_routes_ready_event`` /
  ``web_startup_routes_registered``; bootstrap routes and full feature routes
  are not required for that operation.
* ``warm_web_routes_in_background`` initializes the built-in Agent catalog
  (which waits for the session directory startup) before marking startup routes
  ready. The built-in session directory is therefore also a hard dependency.

Bootstrap routes, shell assets and full feature routes are still reported in
``dependencies`` for observability, but they do not gate ``firstMessageReady``.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger(__name__)

DEPENDENCY_KEYS: tuple[str, ...] = (
    "shell",
    "bootstrapRoutes",
    "directory",
    "catalog",
    "startupRoutes",
    "fullRoutes",
)
FIRST_MESSAGE_DEPENDENCIES: tuple[str, ...] = (
    "directory",
    "catalog",
    "startupRoutes",
)

BREAKDOWN_FIELDS: tuple[str, ...] = (
    "lifespanStartMs",
    "bootstrapRoutesMs",
    "catalogReadyMs",
    "catalogWaitMs",
    "catalogDurationMs",
    "directoryReadyMs",
    "startupRoutesMs",
    "fullRoutesMs",
    "firstHealthMs",
    "staticToolsMs",
    "localImportsMs",
)
FIRST_MESSAGE_FIELDS: tuple[str, ...] = (
    "arrivalMs",
    "admissionWaitMs",
    "acceptedMs",
    "admissionReady",
    "statusCode",
)

BREAKDOWN_EVENT_CODE = "backend.startup.breakdown"
FIRST_MESSAGE_EVENT_CODE = "backend.startup.first_message"

_POINT_FIELDS: dict[str, str] = {
    "bootstrapRoutes": "bootstrapRoutesMs",
    "catalogReady": "catalogReadyMs",
    "directoryReady": "directoryReadyMs",
    "startupRoutes": "startupRoutesMs",
    "fullRoutes": "fullRoutesMs",
    "firstHealth": "firstHealthMs",
    "staticTools": "staticToolsMs",
    "localImports": "localImportsMs",
}
# Points after first health update the breakdown snapshot; points before health
# are captured by the first-health snapshot.
_LATE_EMIT_POINTS = frozenset({"startupRoutes", "fullRoutes", "staticTools", "localImports"})
_DIRECTORY_READY_STATUSES = frozenset({"idle", "ready", "degraded", "skipped_pytest"})
_FIRST_MESSAGE_PATH = re.compile(r"^/api/sessions/[^/]+/messages/?$")
_STATE_ATTR = "startup_readiness_state"
_STATE_LOCK = threading.Lock()
_EMIT_LOCK = threading.Lock()


def _clock() -> float:
    """Single mockable clock used for relative startup marks."""

    return time.perf_counter()


class StartupReadinessState:
    """Per-app instrumentation state; guarded by ``lock``."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.t0: float | None = None
        self.marks: dict[str, float] = {}
        self.extras: dict[str, int | None] = {}
        self.last_breakdown_key: tuple[tuple[str, object], ...] | None = None
        self.breakdown_version = 0
        self.first_message_claimed = False
        self.first_message: dict[str, object] = {}
        self.first_message_emit_scheduled = False


def _elapsed_ms(t0: float | None, at: float | None) -> int | None:
    if t0 is None or at is None:
        return None
    try:
        return max(0, int(round((float(at) - float(t0)) * 1000.0)))
    except (TypeError, ValueError):
        return None


def _normalize_ms(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return max(0, int(round(float(value))))
    except (TypeError, ValueError):
        return None


def _ensure_state(app: Any) -> StartupReadinessState | None:
    if app is None:
        return None
    state_space = getattr(app, "state", None)
    if state_space is None:
        return None
    existing = getattr(state_space, _STATE_ATTR, None)
    if isinstance(existing, StartupReadinessState):
        return existing
    with _STATE_LOCK:
        existing = getattr(state_space, _STATE_ATTR, None)
        if isinstance(existing, StartupReadinessState):
            return existing
        created = StartupReadinessState()
        try:
            setattr(state_space, _STATE_ATTR, created)
        except Exception:  # noqa: BLE001 - instrumentation is best effort
            return None
        return created


def _set_flag(app: Any, name: str, value: bool) -> None:
    try:
        if app is not None and getattr(app, "state", None) is not None:
            setattr(app.state, name, bool(value))
    except Exception:  # noqa: BLE001 - instrumentation is best effort
        pass


def initialize_app_state(app: Any) -> None:
    """Seed default readiness flags on a freshly created FastAPI app."""

    try:
        if app is None or _ensure_state(app) is None:
            return
        state_space = app.state
        for name in (
            "startup_directory_ready",
            "startup_catalog_ready",
            "startup_warm_failed",
            "startup_warm_cancelled",
        ):
            if not hasattr(state_space, name):
                setattr(state_space, name, False)
    except Exception:  # noqa: BLE001 - instrumentation is best effort
        logger.debug("Startup readiness state init skipped: %s", "state_unavailable")


def begin_startup(app: Any, *, started_at: float | None = None) -> None:
    """Record t0 (lifespan start) and reset per-lifecycle observations."""

    try:
        if app is None:
            return
        state = _ensure_state(app)
        if state is None:
            return
        now = _clock() if started_at is None else float(started_at)
        with state.lock:
            state.t0 = now
            state.marks.clear()
            state.extras.clear()
            state.last_breakdown_key = None
            state.breakdown_version = 0
            state.first_message_claimed = False
            state.first_message = {}
            state.first_message_emit_scheduled = False
        _set_flag(app, "startup_directory_ready", False)
        _set_flag(app, "startup_catalog_ready", False)
        _set_flag(app, "startup_warm_failed", False)
        _set_flag(app, "startup_warm_cancelled", False)
    except Exception:  # noqa: BLE001 - instrumentation must not affect startup
        logger.debug("Startup begin mark skipped.")


def mark_startup_point(
    app: Any,
    point: str,
    *,
    at: float | None = None,
    extra_ms: Mapping[str, object] | None = None,
) -> int | None:
    """Record the first observation of one relative-t0 milestone."""

    try:
        field_name = _POINT_FIELDS.get(str(point or ""))
        if field_name is None or app is None:
            return None
        state = _ensure_state(app)
        if state is None:
            return None
        now = _clock() if at is None else float(at)
        should_emit = False
        elapsed: int | None = None
        with state.lock:
            if point in state.marks:
                existing = state.marks[point]
                elapsed = _elapsed_ms(state.t0, existing)
            else:
                state.marks[point] = now
                if isinstance(extra_ms, Mapping):
                    for key in ("catalogWaitMs", "catalogDurationMs"):
                        if key in extra_ms:
                            state.extras[key] = _normalize_ms(extra_ms.get(key))
                elapsed = _elapsed_ms(state.t0, now)
                if point == "firstHealth":
                    should_emit = True
                elif point in _LATE_EMIT_POINTS and "firstHealth" in state.marks:
                    should_emit = True
        if should_emit:
            _schedule_breakdown_emit(app)
        return elapsed
    except Exception:  # noqa: BLE001 - instrumentation must not affect startup
        logger.debug("Startup point mark skipped (%s).", point)
        return None


def mark_directory_ready(app: Any, *, at: float | None = None) -> int | None:
    """Publish completed session-directory startup for readiness consumers."""

    try:
        _set_flag(app, "startup_directory_ready", True)
        return mark_startup_point(app, "directoryReady", at=at)
    except Exception:  # noqa: BLE001 - instrumentation is best effort
        return None


def mark_directory_failed(app: Any) -> None:
    try:
        _set_flag(app, "startup_directory_ready", False)
    except Exception:  # noqa: BLE001 - instrumentation is best effort
        pass


def mark_catalog_ready(
    app: Any,
    *,
    wait_ms: object = None,
    duration_ms: object = None,
    at: float | None = None,
) -> int | None:
    """Publish completed built-in Agent catalog initialization."""

    try:
        _set_flag(app, "startup_catalog_ready", True)
        return mark_startup_point(
            app,
            "catalogReady",
            at=at,
            extra_ms={
                "catalogWaitMs": _normalize_ms(wait_ms),
                "catalogDurationMs": _normalize_ms(duration_ms),
            },
        )
    except Exception:  # noqa: BLE001 - instrumentation is best effort
        return None


def mark_catalog_failed(app: Any) -> None:
    try:
        _set_flag(app, "startup_catalog_ready", False)
    except Exception:  # noqa: BLE001 - instrumentation is best effort
        pass


def mark_startup_warm_failed(app: Any, *, cancelled: bool = False) -> None:
    """Fail closed: route bootstrap failed or was cancelled."""

    try:
        _set_flag(app, "startup_warm_failed", True)
        if cancelled:
            _set_flag(app, "startup_warm_cancelled", True)
        state = _ensure_state(app)
        if state is not None:
            with state.lock:
                has_t0 = state.t0 is not None
            if has_t0:
                _schedule_breakdown_emit(app)
    except Exception:  # noqa: BLE001 - instrumentation must not affect failure handling
        pass


def clear_startup_warm_failure(app: Any) -> None:
    try:
        _set_flag(app, "startup_warm_failed", False)
        _set_flag(app, "startup_warm_cancelled", False)
    except Exception:  # noqa: BLE001 - instrumentation is best effort
        pass


def _directory_result_status(result: object) -> str | None:
    status: object = None
    if isinstance(result, Mapping):
        status = result.get("status")
    elif hasattr(result, "status"):
        status = getattr(result, "status", None)
    if status is None:
        return None
    text = str(status or "").strip().lower()
    return text or None


def observe_directory_startup_task(app: Any, task: object) -> None:
    """Lifecycle done-callback observer for the session-directory startup task."""

    try:
        if app is None or task is None:
            return
        is_cancelled = getattr(task, "cancelled", None)
        if callable(is_cancelled) and bool(is_cancelled()):
            mark_directory_failed(app)
            return
        try:
            result = task.result()  # type: ignore[attr-defined]
        except BaseException:  # noqa: BLE001 - include failure/cancellation as not ready
            mark_directory_failed(app)
            return
        status = _directory_result_status(result)
        if status is None or status in _DIRECTORY_READY_STATUSES:
            mark_directory_ready(app)
        else:
            mark_directory_failed(app)
    except Exception:  # noqa: BLE001 - instrumentation must not affect task handling
        logger.debug("Directory startup readiness observation skipped.")


def observe_local_imports_task(app: Any, task: object) -> None:
    """Lifecycle done-callback observer for background local SDK imports."""

    try:
        if app is None or task is None:
            return
        is_cancelled = getattr(task, "cancelled", None)
        if callable(is_cancelled) and bool(is_cancelled()):
            return
        try:
            result = task.result()  # type: ignore[attr-defined]
        except BaseException:  # noqa: BLE001 - failed/skipped imports stay omitted
            return
        if result is not None:
            mark_startup_point(app, "localImports")
    except Exception:  # noqa: BLE001 - instrumentation must not affect task handling
        logger.debug("Local imports readiness observation skipped.")


def record_first_health_ok(app: Any) -> None:
    """Mark the first successful health response (idempotent)."""

    try:
        if app is None:
            return
        state = _ensure_state(app)
        if state is None:
            return
        with state.lock:
            if "firstHealth" in state.marks:
                return
        mark_startup_point(app, "firstHealth")
    except Exception:  # noqa: BLE001 - health must stay cheap and safe
        logger.debug("First health mark skipped.")


def breakdown_snapshot_fields(app: Any) -> dict[str, int | None]:
    """Return the fixed-schema breakdown snapshot for tests/diagnostics."""

    empty = {field: None for field in BREAKDOWN_FIELDS}
    try:
        state = _ensure_state(app)
        if state is None:
            return empty
        with state.lock:
            return _build_breakdown_fields(state)
    except Exception:  # noqa: BLE001 - instrumentation is best effort
        return empty


def _build_breakdown_fields(state: StartupReadinessState) -> dict[str, int | None]:
    t0 = state.t0

    def elapsed(point: str) -> int | None:
        return _elapsed_ms(t0, state.marks.get(point))

    return {
        "lifespanStartMs": 0 if t0 is not None else None,
        "bootstrapRoutesMs": elapsed("bootstrapRoutes"),
        "catalogReadyMs": elapsed("catalogReady"),
        "catalogWaitMs": _normalize_ms(state.extras.get("catalogWaitMs")),
        "catalogDurationMs": _normalize_ms(state.extras.get("catalogDurationMs")),
        "directoryReadyMs": elapsed("directoryReady"),
        "startupRoutesMs": elapsed("startupRoutes"),
        "fullRoutesMs": elapsed("fullRoutes"),
        "firstHealthMs": elapsed("firstHealth"),
        "staticToolsMs": elapsed("staticTools"),
        "localImportsMs": elapsed("localImports"),
    }


def _schedule_breakdown_emit(app: Any) -> None:
    try:
        state = _ensure_state(app)
        if state is None:
            return
        with state.lock:
            if state.t0 is None:
                return
            fields = _build_breakdown_fields(state)
            key = tuple((field, fields.get(field)) for field in BREAKDOWN_FIELDS)
            if key == state.last_breakdown_key:
                return
            state.last_breakdown_key = key
            state.breakdown_version += 1
            version = state.breakdown_version
        _spawn_background(
            "startup-breakdown-event",
            lambda: _emit_breakdown_snapshot(app, fields, version),
        )
    except Exception:  # noqa: BLE001 - instrumentation must not affect startup
        logger.debug("Startup breakdown event scheduling skipped.")


def _emit_breakdown_snapshot(app: Any, fields: dict[str, int | None], version: int) -> None:
    try:
        with _EMIT_LOCK:
            state = _ensure_state(app)
            if state is not None:
                with state.lock:
                    if version != state.breakdown_version:
                        return
            _write_scene_event(
                BREAKDOWN_EVENT_CODE,
                fields,
                message="Backend startup stage breakdown relative to lifespan start.",
                outcome="completed",
            )
    except Exception:  # noqa: BLE001 - startup diagnostics are best effort
        logger.debug("Startup breakdown event write skipped.")


def is_first_message_submit_path(path: str, *, method: str = "POST") -> bool:
    try:
        if str(method or "").upper() != "POST":
            return False
        normalized = str(path or "").split("?", 1)[0]
        return _FIRST_MESSAGE_PATH.fullmatch(normalized) is not None
    except Exception:  # noqa: BLE001 - instrumentation is best effort
        return False


def begin_first_message(app: Any) -> bool:
    """Claim the single first-message timeline record.

    Returns True only for the first POST /api/sessions/{id}/messages request;
    later requests are ignored so the event stays idempotent.
    """

    try:
        state = _ensure_state(app)
        if state is None:
            return False
        now = _clock()
        with state.lock:
            if state.first_message_claimed:
                return False
            state.first_message_claimed = True
            state.first_message = {
                "arrivalMs": _elapsed_ms(state.t0, now),
                "admissionWaitMs": None,
                "acceptedMs": None,
                "admissionReady": False,
                "statusCode": None,
            }
        return True
    except Exception:  # noqa: BLE001 - request behavior must stay unchanged
        logger.debug("First message claim skipped.")
        return False


def record_first_message_admission(
    app: Any,
    *,
    admission_wait_ms: object,
    ready: bool,
) -> None:
    try:
        state = _ensure_state(app)
        if state is None:
            return
        wait_value = _normalize_ms(admission_wait_ms)
        with state.lock:
            if not state.first_message_claimed or not state.first_message:
                return
            if state.first_message.get("admissionWaitMs") is not None:
                return
            state.first_message["admissionWaitMs"] = wait_value
            state.first_message["admissionReady"] = bool(ready)
    except Exception:  # noqa: BLE001 - request behavior must stay unchanged
        logger.debug("First message admission observation skipped.")


def finish_first_message(
    app: Any,
    *,
    status_code: int | None = None,
    accepted: bool = False,
) -> None:
    """Emit the first-message runtime-scene event once, without blocking."""

    try:
        state = _ensure_state(app)
        if state is None:
            return
        now = _clock()
        with state.lock:
            if not state.first_message_claimed or state.first_message_emit_scheduled:
                return
            payload = state.first_message
            if not isinstance(payload, dict):
                return
            if status_code is not None:
                try:
                    payload["statusCode"] = int(status_code)
                except (TypeError, ValueError):
                    payload["statusCode"] = None
            payload["acceptedMs"] = _elapsed_ms(state.t0, now) if accepted else None
            state.first_message_emit_scheduled = True
            fields = {field: payload.get(field) for field in FIRST_MESSAGE_FIELDS}
        _spawn_background(
            "startup-first-message-event",
            lambda: _emit_first_message_event(fields),
        )
    except Exception:  # noqa: BLE001 - request behavior must stay unchanged
        logger.debug("First message finish observation skipped.")


def _emit_first_message_event(fields: dict[str, object]) -> None:
    try:
        outcome = "accepted" if fields.get("acceptedMs") is not None else "observed"
        _write_scene_event(
            FIRST_MESSAGE_EVENT_CODE,
            fields,
            message="First session message submit observed after startup.",
            outcome=outcome,
        )
    except Exception:  # noqa: BLE001 - request diagnostics are best effort
        logger.debug("First message event write skipped.")


def _write_scene_event(
    event_code: str,
    fields: Mapping[str, object],
    *,
    message: str,
    outcome: str,
) -> None:
    try:
        from .services.runtime_scene_service import record_runtime_scene_event

        record_runtime_scene_event(
            "backend",
            "startup",
            event_code,
            message=message,
            outcome=outcome,
            fields=dict(fields),
            lifecycle=True,
        )
    except Exception as exc:  # noqa: BLE001 - diagnostics must never affect callers
        logger.debug(
            "Startup runtime-scene event failed (%s: %s).",
            event_code,
            type(exc).__name__,
        )


def _spawn_background(name: str, callback: Any) -> None:
    try:
        thread = threading.Thread(target=callback, name=name, daemon=True)
        thread.start()
    except Exception:  # noqa: BLE001 - diagnostics must never block startup
        logger.debug("Startup event worker start skipped (%s).", name)


def dependencies_snapshot(app: Any) -> dict[str, bool]:
    """Return the stable per-dependency readiness map for /api/health."""

    empty = {key: False for key in DEPENDENCY_KEYS}
    try:
        if app is None or getattr(app, "state", None) is None:
            return empty
        state_space = app.state
        startup_routes = bool(getattr(state_space, "web_startup_routes_registered", False))
        if bool(getattr(state_space, "startup_warm_failed", False)) or bool(
            getattr(state_space, "startup_warm_cancelled", False)
        ):
            startup_routes = False
        return {
            "shell": bool(getattr(state_space, "web_shell_ready", False)),
            "bootstrapRoutes": bool(getattr(state_space, "web_bootstrap_routes_registered", False)),
            "directory": bool(getattr(state_space, "startup_directory_ready", False)),
            "catalog": bool(getattr(state_space, "startup_catalog_ready", False)),
            "startupRoutes": startup_routes,
            "fullRoutes": bool(getattr(state_space, "web_routes_registered", False)),
        }
    except Exception:  # noqa: BLE001 - health must stay available
        return empty


def health_readiness_fields(app: Any) -> dict[str, object]:
    """Additive health payload fields; existing keys stay untouched."""

    try:
        dependencies = dependencies_snapshot(app)
        return {
            "firstMessageReady": bool(
                all(dependencies.get(key, False) for key in FIRST_MESSAGE_DEPENDENCIES)
            ),
            "dependencies": dependencies,
        }
    except Exception:  # noqa: BLE001 - health must stay available
        return {
            "firstMessageReady": False,
            "dependencies": {key: False for key in DEPENDENCY_KEYS},
        }
