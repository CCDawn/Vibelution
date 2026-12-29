"""Agent management overview reads available once the Agent catalog is ready."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request

from core.orchestration.context_engine import list_agent_runs_for_agent
from core.web.route_bootstrap import request_feature_routes
from core.web.routes.agent_activity_models import (
    AgentInboxMessageResponse,
    AgentRunHistoryResponse,
    AgentRuntimeEvidenceResponse,
)
from core.web.routes.agent_catalog_models import AgentDocumentResponse
from core.web.services.agent_directory_service import (
    AgentNotFoundError,
    get_agent,
    list_agent_inbox_messages_for_agent,
    list_agents,
)
from core.web.services.runtime_scene_service import list_runtime_scene_evidence_for_agent

router = APIRouter(tags=["agents"])


@router.get(
    "/agents",
    response_model=list[AgentDocumentResponse],
    response_model_exclude_unset=True,
)
def agent_list(includeArchived: bool = False, detail: str = "full") -> list[dict]:
    return list_agents(include_archived=includeArchived, detail=detail)


async def _prepare_management_actions(request: Request) -> None:
    # The demand event belongs to the event loop, not the sync handler thread.
    request_feature_routes(request.app)


@router.get(
    "/agents/{agent_id}/capabilities",
    response_model=dict[str, Any],
)
def agent_capability_snapshot(
    agent_id: str, request: Request, background_tasks: BackgroundTasks, templateId: str = "",
) -> dict[str, Any]:
    # Tool discovery is only needed when the overview is actually opened.
    from core.web.services import agent_capabilities_service

    try:
        snapshot = agent_capabilities_service.get_agent_capability_snapshot(
            agent_id,
            template_id=templateId,
        )
    except (agent_capabilities_service.AgentCapabilityNotFoundError, AgentNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except agent_capabilities_service.AgentCapabilityError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # Chat and directory readers never request this management-only snapshot.
    # Send it first, then let the existing loader prepare configuration and edits.
    background_tasks.add_task(_prepare_management_actions, request)
    return snapshot


@router.get(
    "/agents/{agent_id}/runs",
    response_model=AgentRunHistoryResponse,
    response_model_exclude_unset=True,
)
def agent_run_list(agent_id: str, limit: int = 20) -> dict:
    if not get_agent(agent_id):
        raise HTTPException(status_code=404, detail="Agent not found")
    return list_agent_runs_for_agent(agent_id, limit=limit)


@router.get(
    "/agents/{agent_id}/runtime-evidence",
    response_model=AgentRuntimeEvidenceResponse,
    response_model_exclude_unset=True,
)
def agent_runtime_evidence(agent_id: str, sessionId: str = "", runId: str = "", limit: int = 5) -> dict:
    if not get_agent(agent_id):
        raise HTTPException(status_code=404, detail="Agent not found")
    return list_runtime_scene_evidence_for_agent(agent_id, session_id=sessionId, run_id=runId, limit=limit)


@router.get(
    "/agents/{agent_id}/messages",
    response_model=list[AgentInboxMessageResponse],
    response_model_exclude_unset=True,
)
def agent_message_list(agent_id: str, status: str = "pending", limit: int = 20) -> list[dict]:
    if not get_agent(agent_id):
        raise HTTPException(status_code=404, detail="Agent not found")
    return list_agent_inbox_messages_for_agent(agent_id, status=status, limit=limit)
