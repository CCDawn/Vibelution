"""Router registration for the Web workbench app."""

from __future__ import annotations

import importlib
import logging
import time
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI

# uvicorn.error is configured by the workbench entrypoint, so per-module import
# timings reach backend.stderr.log even before route modules are mounted.
logger = logging.getLogger("uvicorn.error")

# Stable include order. Imports stay single-threaded: concurrent importlib of
# interdependent route/service packages deadlocks on module locks (CPython).
_ROUTE_MODULE_NAMES: tuple[str, ...] = (
    "core.web.routes.runtime",
    "core.web.routes.platform_version",
    "core.web.routes.launcher",
    "core.web.routes.agent_assets",
    "core.web.routes.workbench_ui",
    "core.web.routes.agent_overview",
    "core.web.routes.agents",
    "core.web.routes.mobile_pairing",
    "core.web.routes.agent_plugins",
    "core.web.routes.financial_assistant",
    "core.web.routes.personal_assistant",
    "core.web.routes.personal_assistant_computer",
    "core.web.routes.financial_evidence",
    "core.web.routes.financial_research",
    "core.web.routes.financial_paper",
    "core.web.routes.financial_preferences",
    "core.web.routes.financial_team",
    "core.web.routes.financial_jobs",
    "core.web.routes.financial_reports",
    "core.web.routes.financial_backtests",
    "core.web.routes.financial_portfolio",
    "core.web.routes.virtual_human_life",
    "core.web.routes.personal_assistant_dispatches",
    "core.web.routes.conversations",
    "core.web.routes.sessions",
    "core.web.routes.session_archive",
    "core.web.routes.session_export",
    "core.web.routes.chat_rooms",
    "core.web.routes.cli_agents",
    "core.web.routes.runtime_tasks",
    "core.web.routes.project_agent_bus",
    "core.web.routes.external_agent",
    "core.web.routes.local_assistant_tasks",
    "core.web.routes.local_assistant_platform_cleanup",
    "core.web.routes.launcher_assistant_management",
    "core.web.routes.kernel",
    "core.web.routes.team_templates",
    "core.web.routes.teams",
    "core.web.routes.read_cursors",
    "core.web.routes.team_bundles",
    "core.web.routes.team_workflows",
    "core.web.routes.skills",
    "core.web.routes.tools",
    "core.web.routes.computer_use",
    "core.web.routes.files",
    "core.web.routes.git",
    "core.web.routes.data_processing",
    "core.web.routes.knowledge",
    "core.web.routes.logs",
    "core.web.routes.usage",
    "core.web.routes.memory",
    "core.web.routes.user_content",
    "core.web.routes.research",
    "core.web.routes.research_evidence",
    "core.web.routes.research_loop",
    "core.web.routes.research_autodl",
    "core.web.routes.research_r4",
    "core.web.routes.research_r3",
    "core.web.routes.diagnostics",
    "core.web.routes.shadow_approvals",
    "core.web.routes.evolution",
    "core.web.routes.config",
    "core.web.routes.chatgpt_subscription",
    "core.web.routes.reset",
    "core.web.routes.pet",
)

# These owners can serve the first Workbench frame after the built-in Agent
# catalog is initialized. Other feature routers remain behind full readiness.
_STARTUP_ROUTE_MODULE_NAMES = frozenset({
    "core.web.routes.conversations",
    "core.web.routes.skills",
    "core.web.routes.platform_version",
    "core.web.routes.personal_assistant",
    "core.web.routes.teams",
    "core.web.routes.runtime_tasks",
    "core.web.routes.external_agent",
    "core.web.routes.launcher_assistant_management",
    "core.web.routes.read_cursors",
    "core.web.routes.agent_assets",
    "core.web.routes.agent_overview",
    "core.web.routes.runtime",
    "core.web.routes.launcher",
    "core.web.routes.sessions",
    "core.web.routes.config",
    # /chat must classify legacy Companion links before optional feature work.
    # Admission still restricts this router to the reviewed activity read.
    "core.web.routes.agent_plugins",
})


def _import_route_module(module_name: str) -> Any:
    return importlib.import_module(module_name)


def import_web_route_modules(
    *,
    max_workers: int = 1,
    on_module_imported: Callable[[str, float], None] | None = None,
    startup_only: bool | None = None,
) -> list[Any]:
    """Import route modules in stable order (serial; max_workers kept for API compatibility)."""

    del max_workers  # concurrent import is unsafe with circular service packages
    modules: list[Any] = []
    for name in _ROUTE_MODULE_NAMES:
        if startup_only is not None and (name in _STARTUP_ROUTE_MODULE_NAMES) != startup_only:
            continue
        started = time.perf_counter()
        module = _import_route_module(name)
        duration_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
        if on_module_imported is not None:
            on_module_imported(name, duration_ms)
        logger.info("web route module imported: %s (%.1fms)", name, duration_ms)
        modules.append(module)
    return modules


def register_web_routers_from_modules(app: FastAPI, modules: list[Any]) -> None:
    registered = getattr(app.state, "web_registered_router_ids", None)
    if registered is None:
        registered = app.state.web_registered_router_ids = set()
    for module in modules:
        router_id = id(module.router)
        if router_id in registered:
            continue
        app.include_router(module.router, prefix="/api")
        registered.add(router_id)
        # A module may also expose a root-level router for paths an external
        # client already hard-codes (the phone posts to /pair/enroll).
        root_router = getattr(module, "root_router", None)
        if root_router is not None and id(root_router) not in registered:
            app.include_router(root_router)
            registered.add(id(root_router))


def register_web_routers(app: FastAPI) -> None:
    register_web_routers_from_modules(app, import_web_route_modules())
