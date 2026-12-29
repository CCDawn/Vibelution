"""Own the product Uvicorn server and request bounded graceful shutdown."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

logger = logging.getLogger(__name__)

LOCAL_EXIT_RESPONSE_DELAY_SECONDS = 0.35
# Electron's retire caller gives the process 30 seconds to disappear. Keep a
# small margin for its final process/port readback after this fallback fires.
SERVER_HARD_EXIT_TIMEOUT_SECONDS = 29.0

_SERVER_LOCK = threading.RLock()
_ACTIVE_SERVER: Any | None = None
_EXIT_SCHEDULED_SERVER: Any | None = None
_CLEAN_SHUTDOWN_SERVER: Any | None = None
_SHUTDOWN_REQUESTED = threading.Event()
_ASYNC_SHUTDOWN_WAITERS: dict[object, Callable[[], None]] = {}


def _reset_shutdown_signal_locked() -> None:
    _SHUTDOWN_REQUESTED.clear()
    _ASYNC_SHUTDOWN_WAITERS.clear()


async def wait_for_route_admission(event: asyncio.Event, *, timeout: float) -> bool:
    """Wait for mounting or the server's drain deadline, never for a handler."""
    with _SERVER_LOCK:
        server = _ACTIVE_SERVER
    pending = getattr(server, "pending_route_admissions", None)
    if pending is None:
        return await asyncio.wait_for(event.wait(), timeout=timeout)
    if server.route_admission_closed:
        return False

    # Only this waiter owns the event task. Never set the shared readiness
    # event or cancel the HTTP request when the shutdown budget expires.
    mounted = asyncio.create_task(event.wait())
    finished = asyncio.get_running_loop().create_future()
    pending.add(finished)
    try:
        await asyncio.wait((mounted, finished), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        return event.is_set()
    finally:
        mounted.cancel()
        pending.discard(finished)
        if not finished.done():
            finished.set_result(None)


def server_shutdown_requested() -> bool:
    """Return whether the owned server has entered graceful shutdown."""

    return _SHUTDOWN_REQUESTED.is_set()


def register_async_shutdown_event(
    event: asyncio.Event,
    *,
    loop: asyncio.AbstractEventLoop | None = None,
) -> Callable[[], None]:
    """Set an asyncio event when shutdown starts and return an unregister callback.

    Registration is thread-safe so request handlers and background workers may
    trigger shutdown while SSE consumers are awaiting the event.
    """

    target_loop = loop if loop is not None else asyncio.get_running_loop()

    def wake() -> None:
        try:
            target_loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            return

    token = object()
    wake_now = False
    with _SERVER_LOCK:
        if _SHUTDOWN_REQUESTED.is_set():
            wake_now = True
        else:
            _ASYNC_SHUTDOWN_WAITERS[token] = wake
    if wake_now:
        wake()

    def unregister() -> None:
        with _SERVER_LOCK:
            _ASYNC_SHUTDOWN_WAITERS.pop(token, None)

    return unregister


async def wait_for_server_shutdown(timeout: float | None = None) -> bool:
    """Wait until shutdown is requested; return False when the timeout expires."""

    if server_shutdown_requested():
        return True
    loop = asyncio.get_running_loop()
    waiter = asyncio.Event()
    unregister = register_async_shutdown_event(waiter, loop=loop)
    try:
        if server_shutdown_requested():
            return True
        if timeout is None:
            await waiter.wait()
            return True
        try:
            await asyncio.wait_for(waiter.wait(), timeout=max(0.0, float(timeout)))
        except TimeoutError:
            return server_shutdown_requested()
        return True
    finally:
        unregister()


def signal_server_shutdown() -> None:
    """Wake bounded event streams before Uvicorn waits for connections to drain."""

    with _SERVER_LOCK:
        if _SHUTDOWN_REQUESTED.is_set():
            return
        _SHUTDOWN_REQUESTED.set()
        waiters = list(_ASYNC_SHUTDOWN_WAITERS.values())
        _ASYNC_SHUTDOWN_WAITERS.clear()
    for wake in waiters:
        wake()


@contextmanager
def own_server(server: Any) -> Iterator[None]:
    """Publish the product server while it runs so local retire can stop it."""

    global _ACTIVE_SERVER, _CLEAN_SHUTDOWN_SERVER
    with _SERVER_LOCK:
        previous = _ACTIVE_SERVER
        if previous is None:
            _reset_shutdown_signal_locked()
        _ACTIVE_SERVER = server
        _CLEAN_SHUTDOWN_SERVER = None
    try:
        yield
    finally:
        with _SERVER_LOCK:
            if _ACTIVE_SERVER is server:
                _ACTIVE_SERVER = previous
                if previous is None:
                    _reset_shutdown_signal_locked()


def request_server_shutdown(server: Any | None = None) -> bool:
    """Ask the active Uvicorn server to leave its normal serve loop."""

    with _SERVER_LOCK:
        active = _ACTIVE_SERVER
        target = server if server is not None else active
        signal_shutdown = target is not None and (active is None or target is active)
    if target is None:
        return False
    target.should_exit = True
    if signal_shutdown:
        signal_server_shutdown()
    return True


def mark_server_shutdown_clean(server: Any | None = None) -> None:
    """Release the hard-exit watchdog after every owned resource has joined."""

    global _CLEAN_SHUTDOWN_SERVER
    with _SERVER_LOCK:
        target = server if server is not None else _ACTIVE_SERVER
        if target is not None:
            _CLEAN_SHUTDOWN_SERVER = target


def schedule_server_shutdown(
    *,
    delay_seconds: float = LOCAL_EXIT_RESPONSE_DELAY_SECONDS,
    hard_exit_timeout_seconds: float = SERVER_HARD_EXIT_TIMEOUT_SECONDS,
    hard_exit: Callable[[int], Any] = os._exit,
) -> bool:
    """Request graceful exit, with one deadline-bound process-exit fallback."""

    global _EXIT_SCHEDULED_SERVER
    with _SERVER_LOCK:
        server = _ACTIVE_SERVER
        if server is None:
            return False
        if _EXIT_SCHEDULED_SERVER is server:
            return True
        _EXIT_SCHEDULED_SERVER = server

    def _request_exit_and_watch_deadline() -> None:
        global _EXIT_SCHEDULED_SERVER
        time.sleep(max(0.0, float(delay_seconds)))
        if not request_server_shutdown(server):
            return
        deadline = time.monotonic() + max(0.0, float(hard_exit_timeout_seconds))
        while time.monotonic() < deadline:
            with _SERVER_LOCK:
                shutdown_clean = _CLEAN_SHUTDOWN_SERVER is server
            if shutdown_clean:
                with _SERVER_LOCK:
                    if _EXIT_SCHEDULED_SERVER is server:
                        _EXIT_SCHEDULED_SERVER = None
                return
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))

        logger.error("Uvicorn server or owned resources exceeded the graceful shutdown deadline; forcing process exit.")
        hard_exit(0)
        with _SERVER_LOCK:
            if _EXIT_SCHEDULED_SERVER is server:
                _EXIT_SCHEDULED_SERVER = None

    threading.Thread(
        target=_request_exit_and_watch_deadline,
        name="web-runtime-shutdown",
        daemon=True,
    ).start()
    return True
