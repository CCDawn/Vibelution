"""FastAPI entrypoint for the Vibelution web workbench."""

from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from core.version import get_product_version
from .control import WebControlGuardMiddleware, control_token_payload, ensure_control_source, trusted_control_origins
from .lifecycle import web_workbench_lifespan
from .middleware.asset_compression import AssetOnlyGZipMiddleware
from .middleware.catalog_compression import CatalogGZipMiddleware
from .middleware.runtime_scene_api import RuntimeSceneApiEventMiddleware
from .middleware.wait_for_routes import WaitForWebRoutesMiddleware
from .route_bootstrap import ensure_web_routes_registered
from .router_registry import register_web_routers
from .static_spa import web_index_response
from .services.serving_version import build_serving_metadata
from . import startup_readiness


class UTF8JSONResponse(JSONResponse):
    media_type = "application/json; charset=utf-8"


def _health_workspace_root() -> str:
    env_root = str(os.environ.get("VIBELUTION_WORKSPACE_ROOT", "")).strip()
    if env_root:
        return env_root
    return str(Path(__file__).resolve().parents[2])


def _health_storage_workspace_root() -> str:
    from core.infrastructure.developer_sandbox import formal_workspace_path

    return str(formal_workspace_path(Path(_health_workspace_root())).resolve())


def create_app() -> FastAPI:
    """Create the local web workbench app.

    Phase 1: middleware + health/control bootstrap, then the pinned static shell.
    Phase 2: functional API routers after imports and storage initialization.
    Launcher may show the shell while functional API requests keep waiting.
    """

    app = FastAPI(
        title="Vibelution Web Workbench",
        version=get_product_version(),
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=web_workbench_lifespan,
        default_response_class=UTF8JSONResponse,
    )
    # Starlette applies middleware in reverse add order; WaitForWebRoutes should run
    # outermost so early paths skip waiting before control/cors handling cost.
    # Keep catalog compression inside BaseHTTPMiddleware so Starlette sees
    # the complete JSON body and applies the size threshold before streaming.
    app.add_middleware(CatalogGZipMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(trusted_control_origins()),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*", "X-Vibelution-Control-Token"],
    )
    app.add_middleware(WebControlGuardMiddleware)
    app.add_middleware(RuntimeSceneApiEventMiddleware)
    # Static assets use their own threshold and compression level.
    app.add_middleware(AssetOnlyGZipMiddleware)
    app.add_middleware(WaitForWebRoutesMiddleware)

    # Pin the release and backend identity at process construction time.  The
    # active.json pointer may change later, but a running process must continue
    # to report and serve the immutable release it mounted at startup.
    serving_root = Path(_health_workspace_root()).resolve()
    try:
        serving_metadata = build_serving_metadata(serving_root)
    except Exception as exc:  # noqa: BLE001 - health must remain available during degraded startup
        serving_metadata = {
            "schemaVersion": 1,
            "apiContractVersion": "v1",
            "frontend": {"buildKey": "", "release": "", "dist": "", "builtFromCommit": ""},
            "backend": {
                "schemaVersion": 1,
                "head": "",
                "dirty": False,
                "dirtyTreeDigest": "",
                "pid": os.getpid(),
                "createTime": None,
                "executable": "",
                "startedAt": "",
                "errorType": type(exc).__name__,
            },
        }
    app.state.serving_metadata = serving_metadata
    frontend_metadata = serving_metadata.get("frontend") if isinstance(serving_metadata, dict) else {}
    app.state.serving_frontend_dist = str(frontend_metadata.get("dist") or "").strip()
    app.state.web_routes_registered = False
    app.state.web_routes_error = ""
    app.state.web_routes_ready_event = None  # set by lifespan when background warm is used
    app.state.web_startup_routes_registered = False
    app.state.web_startup_routes_ready_event = None
    app.state.web_feature_routes_requested_event = None
    app.state.web_routes_bootstrap = {}
    app.state.web_shell_ready = False
    startup_readiness.initialize_app_state(app)

    @app.get("/api/health")
    def health() -> dict[str, object]:
        # Keep health cheap: this records the first-200 timestamp and schedules
        # the runtime-scene breakdown off-thread. It never raises or blocks.
        startup_readiness.record_first_health_ok(app)
        routes_ready = bool(getattr(app.state, "web_routes_registered", False))
        serving_value = getattr(app.state, "serving_metadata", {})
        serving = serving_value if isinstance(serving_value, dict) else {}
        serving_frontend = serving.get("frontend") if isinstance(serving.get("frontend"), dict) else {}
        serving_release = str(serving_frontend.get("release") or "")
        backend_value = serving.get("backend")
        backend_meta = backend_value if isinstance(backend_value, dict) else {}
        # This process keeps serving the release it mounted at startup, so a newer
        # active.json changes nothing until the launcher restarts the backend.
        # Report the pointer alongside the pinned release: an empty servingRelease
        # or a stale flag is the signal that a restart is what is missing, instead
        # of leaving operators to compare two documents by hand.
        active_release = ""
        try:
            from core.launcher.frontend_build import active_release_path

            pointer = json.loads(
                active_release_path(_health_workspace_root()).read_text(encoding="utf-8")
            )
        except (OSError, ValueError, TypeError):
            pointer = {}
        if isinstance(pointer, dict):
            candidate = str(pointer.get("release") or "").strip()
            if candidate.startswith("release-") and Path(candidate).name == candidate:
                active_release = candidate
        return {
            "status": "ok",
            "runningVersion": app.version,
            "routesReady": routes_ready,
            "shellReady": bool(getattr(app.state, "web_shell_ready", False)),
            # Identity lets the launcher distinguish a stale same-project backend
            # (safe to reclaim) from a foreign process holding the preferred port.
            "pid": os.getpid(),
            "workspaceRoot": _health_workspace_root(),
            "storageWorkspaceRoot": _health_storage_workspace_root(),
            "apiContractVersion": str(serving.get("apiContractVersion") or "v1"),
            "serving": serving,
            # Keep the high-value fields flat for lightweight launcher clients
            # and older diagnostics that do not understand nested metadata.
            "servingBuildKey": str(serving_frontend.get("buildKey") or ""),
            "servingRelease": serving_release,
            "activeRelease": active_release,
            "releaseStale": bool(active_release) and active_release != serving_release,
            # Which tree is actually served, and why. A page that reports only a
            # release name cannot tell "restart is missing" apart from "this is
            # the compatibility fallback", so both are stated explicitly.
            "servingSource": str(serving_frontend.get("source") or ""),
            "servingFallbackReason": str(serving_frontend.get("fallbackReason") or ""),
            "backendStartedAt": str(backend_meta.get("startedAt") or ""),
            "backendCodeFingerprint": serving.get("backend") or {},
            # Additive read-only readiness projection; existing fields above keep
            # their original meaning and keys.
            **startup_readiness.health_readiness_fields(app),
        }

    @app.get("/api/control-token")
    def control_token(request: Request) -> dict[str, str]:
        ensure_control_source(request)
        return control_token_payload()

    return app


app = create_app()

__all__ = [
    "UTF8JSONResponse",
    "app",
    "create_app",
    "ensure_web_routes_registered",
    "register_web_routers",
    "web_index_response",
    "web_workbench_lifespan",
]
