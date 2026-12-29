"""Serve the pinned shell early while functional API requests wait for routes."""

from __future__ import annotations

import logging
import time

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp

from core.web import startup_readiness
from core.web.route_bootstrap import (
    is_bootstrap_route_path,
    is_early_ready_path,
    is_startup_route_path,
    routes_not_ready_response,
    wait_for_web_routes,
)

logger = logging.getLogger("uvicorn.error")


class WaitForWebRoutesMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, *, timeout_seconds: float = 120.0) -> None:
        super().__init__(app)
        self._timeout_seconds = float(timeout_seconds)

    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path
        if is_early_ready_path(path):
            return await call_next(request)

        app = request.app
        if bool(getattr(app.state, "web_shell_ready", False)) and path != "/api" and not path.startswith("/api/"):
            return await call_next(request)
        is_submit = startup_readiness.is_first_message_submit_path(path, method=request.method)
        if is_submit:
            # Protect admission too: waiting for the 202 misses the expensive part.
            app.state.web_last_chat_submit_at = time.monotonic()
        observe_first_message = is_submit and startup_readiness.begin_first_message(app)
        admission_started = time.perf_counter()
        ready = await wait_for_web_routes(
            app, timeout_seconds=self._timeout_seconds,
            startup_only=is_startup_route_path(path, method=request.method),
            bootstrap_only=is_bootstrap_route_path(path, method=request.method),
        )
        waited_ms = (time.perf_counter() - admission_started) * 1000
        if observe_first_message:
            startup_readiness.record_first_message_admission(
                app, admission_wait_ms=waited_ms, ready=ready,
            )
        if waited_ms >= 50:
            logger.info("web route admission: %s %s waited %.1fms; ready=%s", request.method, path[:160], waited_ms, ready)
        if not ready:
            response = routes_not_ready_response(app)
            if observe_first_message:
                startup_readiness.finish_first_message(
                    app, status_code=response.status_code, accepted=False,
                )
            return response
        try:
            response = await call_next(request)
        except BaseException:
            if observe_first_message:
                startup_readiness.finish_first_message(app, status_code=None, accepted=False)
            raise
        # First-attempt telemetry also observes rejected requests. Only an
        # accepted turn should wake the optional local SDK import.
        if is_submit and response.status_code == 202:
            accepted = getattr(app.state, "web_chat_accepted_event", None)
            if accepted is not None:
                accepted.set()
        if observe_first_message:
            status_code = int(getattr(response, "status_code", 0) or 0)
            startup_readiness.finish_first_message(
                app,
                status_code=status_code,
                accepted=200 <= status_code < 300,
            )
        return response
