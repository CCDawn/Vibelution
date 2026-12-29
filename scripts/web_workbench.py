#!/usr/bin/env python3
"""Launch the local Vibelution web workbench."""

from __future__ import annotations

import argparse
import asyncio
import atexit
import gc
import json
import logging
import os
import re
import socket
import sys
import threading
import webbrowser
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import uvicorn


PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.llm_key_env import USER_ENV_FALLBACK_ENV, enable_user_env_fallback  # noqa: E402
from config.workbench import DEFAULT_WORKBENCH_HOST, configured_backend_port  # noqa: E402
from core.web.server_shutdown import own_server, signal_server_shutdown  # noqa: E402


DEFER_RUNTIME_SCENE_RETENTION_ENV = "VIBELUTION_DEFER_RUNTIME_SCENE_RETENTION"
HTTP_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS = 2
ROUTE_ADMISSION_DRAIN_SECONDS = 5


@contextmanager
def workbench_gc_budget():
    """Batch short-lived allocations only in the standalone workbench."""
    previous = gc.get_threshold()
    # Measured on CPython 3.12. Leave other collectors, host overrides,
    # disabled collection and older generations alone.
    adjust = (
        sys.implementation.name == "cpython"
        and sys.version_info[:2] == (3, 12)
        and gc.isenabled()
        and previous == (700, 10, 10)
    )
    batched = (4096, *previous[1:])
    if adjust:
        gc.set_threshold(*batched)
    try:
        yield
    finally:
        if adjust and gc.get_threshold() == batched:
            gc.set_threshold(*previous)


class WorkbenchServer(uvicorn.Server):
    """Wake long-lived response streams before Uvicorn begins draining."""

    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.pending_route_admissions: set[asyncio.Future[None]] = set()
        self.route_admission_closed = False

    async def shutdown(self, sockets=None) -> None:
        signal_server_shutdown()
        if self.pending_route_admissions and not self.force_exit:
            # Stop accepting before waiting. With socket activation the next
            # process inherits the queue. asyncio.Server.close() is idempotent.
            for listener in self.servers:
                listener.close()
            # Snapshot only existing admissions. A failed startup or new
            # keep-alive request cannot extend this deadline.
            await asyncio.wait(tuple(self.pending_route_admissions), timeout=ROUTE_ADMISSION_DRAIN_SECONDS)
        self.route_admission_closed = True
        for admission in self.pending_route_admissions:
            admission.set_result(None)
        await super().shutdown(sockets)


# Runtime scene opened by this backend process (see bootstrap below); the exit
# seal only touches the pointer while it still references this scene.
_startup_runtime_scene_reference: dict[str, str] | None = None


class WorkbenchAccessLogFilter(logging.Filter):
    """Suppress high-frequency workbench access lines while keeping diagnostic requests."""

    _REQUEST_RE = re.compile(r'"(?P<method>[A-Z]+)\s+(?P<path>[^ ?"]+)')
    _SUPPRESSED_GET_PATHS = {
        "/api/health",
        "/api/runtime/summary",
        "/api/runtime/events",
        "/api/git/status",
        "/api/control-token",
        "/api/config/public",
        "/api/pet/summary",
        "/api/files/tree",
        "/api/sessions",
        "/api/evolution/active-run",
        "/api/evolution/active-run/events",
        "/api/evolution/runs",
        "/api/evolution/library",
        "/api/evolution/overview",
        "/api/evolution/workbench",
    }
    _SUPPRESSED_POST_PATHS = {
        "/api/runtime/browser-telemetry",
    }

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        match = self._REQUEST_RE.search(message)
        if not match:
            return True
        method = match.group("method").upper()
        path = match.group("path")
        if method == "GET" and path in self._SUPPRESSED_GET_PATHS:
            return False
        if method == "POST" and path in self._SUPPRESSED_POST_PATHS:
            return False
        return True


HealthAccessLogFilter = WorkbenchAccessLogFilter


def enable_user_env_fallback_for_workbench() -> None:
    """Let Windows launcher-started backends resolve user-scoped API keys."""

    # Shared implementation also used by the Runtime Manager daemon entry, so
    # daemon-run backends follow the same HKCU-first key lookup as the
    # launcher-started workbench.
    enable_user_env_fallback(context_label="workbench")


def default_port() -> int:
    return configured_backend_port()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Launch the Vibelution web workbench")
    parser.add_argument("--host", default=DEFAULT_WORKBENCH_HOST)
    parser.add_argument("--port", type=int, default=default_port())
    parser.add_argument("--reload", action="store_true")
    parser.add_argument(
        "--open-browser",
        action="store_true",
        help="Open the workbench URL in the default browser. The desktop launcher owns browser windows by default.",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Keep the server headless. Accepted for compatibility and takes precedence over --open-browser.",
    )
    parser.add_argument(
        "--managed-by-launcher",
        action="store_true",
        help="Mark this process as owned by the Vibelution launcher/runtime manager.",
    )
    args = parser.parse_args(argv)
    args.open_browser = bool(args.open_browser and not args.no_browser)
    return args


def install_access_log_filters() -> None:
    logger = logging.getLogger("uvicorn.access")
    if any(isinstance(existing, WorkbenchAccessLogFilter) for existing in logger.filters):
        return
    logger.addFilter(WorkbenchAccessLogFilter())


def create_workbench_server(app: object, *, host: str, port: int) -> uvicorn.Server:
    """Build the product server with a bounded HTTP drain before lifespan cleanup."""

    return WorkbenchServer(
        uvicorn.Config(
            app,
            host=host,
            port=port,
            timeout_graceful_shutdown=HTTP_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS,
        )
    )


def open_runtime_scene_for_startup() -> dict[str, object]:
    """Open a fresh runtime scene for this backend start.

    Ported from the retired Python launcher path: every backend start seals the
    previous scene as ``orphan_reconciled`` and repoints
    ``active-runtime-scene.json`` at a new timestamped scene, which is what
    makes query-side retention (keep newest 30, protect the current scene)
    effective again. Retention runs after route readiness so it cannot delay
    health startup. Kept as a pure function so tests can run it against an
    isolated service root without starting uvicorn.
    """
    from core.web.services.runtime_scene.lifecycle import (
        BACKEND_STARTUP_TRIGGER,
        start_runtime_scene,
    )
    reference = start_runtime_scene(BACKEND_STARTUP_TRIGGER)
    return {"runtimeScene": reference}


def seal_runtime_scene_on_exit() -> None:
    """Best-effort seal of this process's runtime scene at interpreter exit.

    Skips when the pointer already moved to a newer scene (a fresh start owns
    it). Pure file operations: never blocks, never spawns a process, never
    opens a console. Crashes are covered by the next start's
    ``orphan_reconciled`` seal.
    """
    try:
        from core.web.services.runtime_scene import lifecycle

        started = _startup_runtime_scene_reference
        if started:
            try:
                payload = json.loads(
                    lifecycle._active_runtime_scene_pointer_path().read_text(encoding="utf-8-sig")
                )
            except (OSError, json.JSONDecodeError, ValueError):
                return
            if (
                not isinstance(payload, dict)
                or str(payload.get("runtimeSceneId") or "")
                != str(started.get("runtimeSceneId") or "")
            ):
                return
        lifecycle.seal_active_runtime_scene(
            "backend_exited", "Workbench backend process exited cleanly."
        )
    except Exception:
        pass


def bootstrap_runtime_scene_for_workbench() -> bool:
    """Startup wiring: open scene + graceful-exit seal (best-effort).

    Deliberately NOT wired into the FastAPI lifespan: TestClient triggers the
    lifespan, which would create runtime scenes in every service test. Only
    the real entrypoint (``main``) calls this. Any failure here degrades to no
    scene rotation; backend startup must proceed. Return whether the entrypoint
    should enable the lifespan-owned post-routes retention task.
    """
    global _startup_runtime_scene_reference
    try:
        result = open_runtime_scene_for_startup()
        scene = result.get("runtimeScene") if isinstance(result, dict) else None
        _startup_runtime_scene_reference = scene if isinstance(scene, dict) else None
    except Exception as exc:
        _startup_runtime_scene_reference = None
        logging.getLogger("uvicorn.error").warning("Runtime scene bootstrap skipped: %s", type(exc).__name__)
    try:
        atexit.register(seal_runtime_scene_on_exit)
    except Exception:
        pass
    return _startup_runtime_scene_reference is not None


# First descriptor in the systemd socket activation protocol.
_SD_LISTEN_FDS_START = 3


@contextmanager
def _systemd_listener(host: str, port: int) -> Iterator[socket.socket | None]:
    """Adopt only the configured loopback listener, never a parent's activation."""
    if sys.platform != "linux" or os.environ.get("LISTEN_PID") != str(os.getpid()):
        yield None
        return
    if os.environ.get("LISTEN_FDS") != "1":
        raise RuntimeError("Workbench socket activation requires exactly one listener")
    with socket.socket(fileno=_SD_LISTEN_FDS_START) as listener:
        listener.set_inheritable(False)
        if (
            host != "127.0.0.1"
            or listener.family != socket.AF_INET
            or listener.type != socket.SOCK_STREAM
            or listener.getsockname() != (host, port)
            or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
        ):
            raise RuntimeError("Expected a TCP listener matching the loopback host and port")
        for name in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"):
            os.environ.pop(name, None)
        yield listener


def main() -> None:
    args = parse_args()
    with _systemd_listener(args.host, args.port) as listener:
        if listener is not None and args.reload:
            raise RuntimeError("Socket activation cannot be combined with --reload")
        _run_workbench(args, listener)


def _run_workbench(args: argparse.Namespace, listener: socket.socket | None) -> None:
    # A reused Launcher shell may have been opened by an end-to-end test.
    # This is a new product server, so inherited test markers must not cause
    # its native session-directory startup to be skipped. In-process unit
    # tests still detect pytest through sys.modules.
    for name in ("PYTEST_CURRENT_TEST", "PYTEST_VERSION"):
        os.environ.pop(name, None)
    url = f"http://{args.host}:{args.port}"
    if args.open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    enable_user_env_fallback_for_workbench()
    install_access_log_filters()
    scene_opened = bootstrap_runtime_scene_for_workbench()
    previous_retention_flag = os.environ.get(DEFER_RUNTIME_SCENE_RETENTION_ENV)
    os.environ[DEFER_RUNTIME_SCENE_RETENTION_ENV] = "1" if scene_opened else "0"
    try:
        if args.reload:
            # Uvicorn's reload supervisor owns child servers; keep its standard
            # runner and do not register the supervisor as the serving process.
            uvicorn.run("core.web.app:app", host=args.host, port=args.port, reload=True)
        else:
            server = create_workbench_server("core.web.app:app", host=args.host, port=args.port)
            with own_server(server), workbench_gc_budget():
                if listener is None:
                    server.run()
                else:
                    server.run(sockets=[listener])
    finally:
        if previous_retention_flag is None:
            os.environ.pop(DEFER_RUNTIME_SCENE_RETENTION_ENV, None)
        else:
            os.environ[DEFER_RUNTIME_SCENE_RETENTION_ENV] = previous_retention_flag


if __name__ == "__main__":
    main()
