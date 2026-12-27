"""Runtime summary routes."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from core.runtime_manager.command_queue import cancel_lifecycle_command
from core.web.server_shutdown import server_shutdown_requested, wait_for_server_shutdown
from core.web.routes.runtime_models import (
    BrowserTelemetryPayload,
    RuntimeBrowserTelemetryResponse,
    RuntimeCodeFreshnessResponse,
    RuntimeFrontendSwitchResponse,
    RuntimeLifecycleCancelPayload,
    RuntimeLifecycleCancelResponse,
    RuntimeLifecycleResponse,
    RuntimeShutdownPayload,
    RuntimeSummaryResponse,
)
from core.web.services.code_freshness import (
    fallback_snapshot_from_serving_metadata,
    resolve_code_freshness,
)
from core.web.services.runtime_scene_service import record_browser_telemetry
from core.web.services.runtime_service import (
    RuntimeRestartActiveWorkBlocked,
    RuntimeRestartPauseFailed,
    get_runtime_summary_http_future,
    request_runtime_restart,
    request_runtime_shutdown,
)

router = APIRouter(tags=["runtime"])

PROJECT_ROOT = Path(__file__).resolve().parents[3]


@router.get(
    "/runtime/summary",
    response_model=RuntimeSummaryResponse,
    response_model_exclude_unset=True,
)
async def runtime_summary() -> dict:
    return await asyncio.wrap_future(get_runtime_summary_http_future())


@router.get(
    "/runtime/code-freshness",
    response_model=RuntimeCodeFreshnessResponse,
    response_model_exclude_unset=True,
)
def runtime_code_freshness(request: Request) -> dict:
    # The startup-pinned serving metadata is the same-event fallback when the
    # on-disk fingerprint snapshot is missing; without it a stale instance
    # could silently report verdict=unknown and the UI would show no warning
    # (2026-09-11 SCI-049 incident).
    return resolve_code_freshness(
        project_root=PROJECT_ROOT,
        fallback_snapshot=fallback_snapshot_from_serving_metadata(
            getattr(request.app.state, "serving_metadata", None)
        ),
    )


@router.post(
    "/runtime/frontend/switch",
    response_model=RuntimeFrontendSwitchResponse,
    response_model_exclude_unset=True,
)
def runtime_frontend_switch(request: Request) -> dict:
    # Hot frontend release switch: move the pinned serving release to the
    # active one when only frontend bytes changed since the backend process
    # started. Validation lives in the service (build-source commits, backend
    # path bucket, release completeness); the restart route above stays the
    # answer for every case the safety checks reject.
    from core.web.services.frontend_switch import switch_frontend_to_active_release

    return switch_frontend_to_active_release(app=request.app, project_root=PROJECT_ROOT)


@router.post(
    "/runtime/shutdown",
    status_code=202,
    response_model=RuntimeLifecycleResponse,
    response_model_exclude_unset=True,
)
def runtime_shutdown(payload: RuntimeShutdownPayload | None = None) -> dict:
    try:
        return request_runtime_shutdown(
            body_present=payload is not None,
            source=str(payload.source or "") if payload else "",
            reason=str(payload.reason or "") if payload else "",
            stop_manager=bool(payload.stopManager) if payload else False,
            interrupt_active_work=bool(payload.interruptActiveWork) if payload else False,
        )
    except RuntimeRestartPauseFailed as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "user_restart_pause_failed", "message": exc.message, "pauseResults": exc.results},
        ) from exc
    except RuntimeRestartActiveWorkBlocked as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "active_work_stop_blocked",
                "message": exc.message,
                "activeWorkRuns": exc.active_work_runs,
                "forceAvailable": exc.force_available,
                "forceChannelHint": exc.force_channel_hint,
            },
        ) from exc


@router.post(
    "/runtime/restart",
    status_code=202,
    response_model=RuntimeLifecycleResponse,
    response_model_exclude_unset=True,
)
def runtime_restart() -> dict:
    try:
        return request_runtime_restart()
    except RuntimeRestartActiveWorkBlocked as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "active_work_restart_blocked",
                "message": exc.message,
                "activeWorkRuns": exc.active_work_runs,
                "forceAvailable": exc.force_available,
                "forceChannelHint": exc.force_channel_hint,
            },
        ) from exc


@router.post(
    "/runtime/lifecycle-command/cancel",
    response_model=RuntimeLifecycleCancelResponse,
    response_model_exclude_unset=True,
)
def runtime_lifecycle_command_cancel(payload: RuntimeLifecycleCancelPayload) -> dict:
    return cancel_lifecycle_command(
        command_id=payload.commandId,
        operation=payload.operation,
        requested_by=payload.source or "web_ui",
    )


@router.post(
    "/runtime/browser-telemetry",
    status_code=202,
    response_model=RuntimeBrowserTelemetryResponse,
    response_model_exclude_unset=True,
)
def runtime_browser_telemetry(payload: BrowserTelemetryPayload) -> dict:
    return record_browser_telemetry(payload.model_dump())


@router.get(
    "/runtime/events",
    response_class=StreamingResponse,
)
async def runtime_events() -> StreamingResponse:
    async def event_stream():
        while not server_shutdown_requested():
            payload = {
                "type": "heartbeat",
                "at": datetime.now(timezone.utc).isoformat(),
            }
            yield f"event: heartbeat\ndata: {json.dumps(payload)}\n\n"
            if await wait_for_server_shutdown(15):
                break

    return StreamingResponse(event_stream(), media_type="text/event-stream")
