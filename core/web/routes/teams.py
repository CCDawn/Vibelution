"""Team registry API routes."""

from __future__ import annotations

from typing import Any, Union

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from core.web.routes.autonomous_research import register_autonomous_research_routes
from core.web.routes.dev_team_tasks import register_dev_team_task_routes
from core.web.routes.generic_team_workflows import register_generic_team_workflow_routes
from core.web.routes.teams_catalog_models import (
    TeamAiSearchRunListResponse,
    TeamCanvasResponse,
    TeamDetailFullResponse,
    TeamDetailLightResponse,
    TeamListResponse,
)
from core.web.routes.teams_write_models import (
    TeamAiSearchRunResponse,
    TeamMessageResponse,
    TeamRepairResponse,
)
from core.web.services.team.ephemeral_team_service import (
    EphemeralTeamError,
    create_ephemeral_team,
)
from core.web.services.team_service import (
    TeamLockedError,
    TeamNotFoundError,
    TeamServiceError,
    archive_team,
    create_team,
    ensure_knowledge_expansion_team_agents,
    get_team,
    get_team_canvas,
    get_team_light,
    list_ai_search_source_scope_runs,
    list_team_member_messages,
    list_teams_compact,
    request_system_team_bootstrap,
    save_team_canvas,
    send_team_message,
    start_ai_search_source_scope_run,
    sync_team_chat_room,
    update_team,
)

router = APIRouter(tags=["teams"])
register_autonomous_research_routes(router)
register_dev_team_task_routes(router)
register_generic_team_workflow_routes(router)


class TeamMemberPayload(BaseModel):
    memberId: str = ""
    agentId: str = ""
    role: str = ""
    purpose: str = ""
    responsibilities: list[str] = Field(default_factory=list)


class TeamCreatePayload(BaseModel):
    name: str = Field("", max_length=160)
    description: str = Field("", max_length=4000)
    purpose: str = Field("", max_length=1000)
    members: list[TeamMemberPayload] = Field(default_factory=list, max_length=120)


class TeamUpdatePayload(BaseModel):
    name: str | None = Field(default=None, max_length=160)
    description: str | None = Field(default=None, max_length=4000)
    purpose: str | None = Field(default=None, max_length=1000)
    status: str | None = Field(default=None, max_length=32)
    members: list[TeamMemberPayload] | None = Field(default=None, max_length=120)


class TeamEphemeralCreatePayload(BaseModel):
    topic: str = Field(..., min_length=1, max_length=2000)
    name: str = Field("", max_length=160)


class TeamEphemeralCreateResponse(BaseModel):
    schemaVersion: int = 1
    topic: str = ""
    team: dict[str, Any] = Field(default_factory=dict)
    roomId: str = ""
    taskId: str = ""
    board: dict[str, Any] = Field(default_factory=dict)
    updatedAt: str = ""


class TeamCanvasPayload(BaseModel):
    schemaVersion: int = 1
    canvasKind: str = Field("", max_length=80)
    teamId: str = Field("", max_length=128)
    viewport: dict[str, Any] = Field(default_factory=dict)
    nodes: list[dict[str, Any]] = Field(default_factory=list, max_length=120)
    edges: list[dict[str, Any]] = Field(default_factory=list, max_length=240)


class TeamMessagePayload(BaseModel):
    content: str = Field("", max_length=12000)
    interruptMode: str = Field("none", max_length=32)
    wakeTarget: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)


class TeamMemberMessageResponse(BaseModel):
    messageId: str
    teamId: str
    sourceAgentId: str
    sourceAgentName: str
    targetAgentId: str
    targetAgentName: str
    targetSessionId: str
    summary: str
    createdAt: str


class TeamMemberMessageListResponse(BaseModel):
    teamId: str
    teamName: str
    messages: list[TeamMemberMessageResponse]


class AiSearchRunStartPayload(BaseModel):
    topic: str = Field("", max_length=240)
    sourceLimit: int = Field(8, ge=1, le=12)
    maxResultsPerQuery: int = Field(3, ge=1, le=10)
    includeSignals: bool = False


@router.get(
    "/teams",
    response_model=TeamListResponse,
    response_model_exclude_unset=True,
)
def team_list(includeArchived: bool = False) -> dict:
    payload = list_teams_compact(include_archived=includeArchived)
    payload["systemTeamBootstrap"] = request_system_team_bootstrap(reason="team_list", allow_sync_check=False)
    return payload


@router.post(
    "/teams",
    status_code=status.HTTP_201_CREATED,
    response_model=TeamDetailFullResponse,
    response_model_exclude_unset=True,
)
def team_create(payload: TeamCreatePayload) -> dict:
    try:
        return create_team(
            name=payload.name,
            description=payload.description,
            purpose=payload.purpose,
            members=[item.model_dump() for item in payload.members],
        )
    except TeamServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/teams/ephemeral",
    status_code=status.HTTP_201_CREATED,
    response_model=TeamEphemeralCreateResponse,
    response_model_exclude_unset=True,
)
def team_ephemeral_create(payload: TeamEphemeralCreatePayload) -> dict:
    try:
        return create_ephemeral_team(None, topic=payload.topic, name=payload.name)
    except EphemeralTeamError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except TeamServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/teams/{team_id}",
    response_model=Union[TeamDetailLightResponse, TeamDetailFullResponse],
    response_model_exclude_unset=True,
)
def team_detail(team_id: str, detail: str = "full") -> dict:
    try:
        detail_mode = str(detail or "full").strip().lower()
        if detail_mode in {"light", "compact", "summary"}:
            return get_team_light(team_id)
        if detail_mode != "full":
            raise TeamServiceError("Unsupported Team detail mode.")
        return get_team(team_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TeamServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch(
    "/teams/{team_id}",
    response_model=TeamDetailFullResponse,
    response_model_exclude_unset=True,
)
def team_update(team_id: str, payload: TeamUpdatePayload) -> dict:
    try:
        members = None if payload.members is None else [item.model_dump() for item in payload.members]
        return update_team(
            team_id,
            name=payload.name,
            description=payload.description,
            purpose=payload.purpose,
            status=payload.status,
            members=members,
        )
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TeamLockedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except TeamServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete(
    "/teams/{team_id}",
    response_model=TeamDetailFullResponse,
    response_model_exclude_unset=True,
)
def team_delete(team_id: str) -> dict:
    try:
        return archive_team(team_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TeamServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/teams/{team_id}/canvas",
    response_model=TeamCanvasResponse,
    response_model_exclude_unset=True,
)
def team_canvas(team_id: str) -> dict:
    try:
        return get_team_canvas(team_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TeamServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.put(
    "/teams/{team_id}/canvas",
    response_model=TeamCanvasResponse,
    response_model_exclude_unset=True,
)
def team_canvas_update(team_id: str, payload: TeamCanvasPayload) -> dict:
    try:
        return save_team_canvas(team_id, payload.model_dump())
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TeamServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/teams/{team_id}/ai-search-runs",
    response_model=TeamAiSearchRunListResponse,
    response_model_exclude_unset=True,
)
def team_ai_search_run_list(team_id: str, limit: int = 6) -> dict:
    try:
        return list_ai_search_source_scope_runs(team_id, limit=limit)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TeamServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/teams/{team_id}/ai-search-runs",
    status_code=status.HTTP_201_CREATED,
    response_model=TeamAiSearchRunResponse,
    response_model_exclude_unset=True,
)
def team_ai_search_run_start(team_id: str, payload: AiSearchRunStartPayload) -> dict:
    try:
        return start_ai_search_source_scope_run(
            team_id,
            topic=payload.topic,
            source_limit=payload.sourceLimit,
            max_results_per_query=payload.maxResultsPerQuery,
            include_signals=payload.includeSignals,
        )
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TeamServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/teams/{team_id}/member-messages",
    response_model=TeamMemberMessageListResponse,
)
def team_member_message_list(team_id: str, limit: int = 40) -> dict:
    try:
        return list_team_member_messages(team_id, limit=limit)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TeamServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/teams/{team_id}/messages",
    status_code=status.HTTP_201_CREATED,
    response_model=TeamMessageResponse,
    response_model_exclude_unset=True,
)
def team_message_create(team_id: str, payload: TeamMessagePayload) -> dict:
    try:
        return send_team_message(
            team_id,
            content=payload.content,
            interrupt_mode=payload.interruptMode,
            wake_target=payload.wakeTarget,
            created_by="user",
            metadata=payload.metadata,
        )
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TeamServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/teams/{team_id}/chat-room/sync",
    response_model=TeamDetailFullResponse,
    response_model_exclude_unset=True,
)
def team_chat_room_sync(team_id: str) -> dict:
    try:
        return sync_team_chat_room(team_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TeamServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/teams/{team_id}/knowledge-expansion-agents/repair",
    response_model=TeamRepairResponse,
    response_model_exclude_unset=True,
)
def team_knowledge_expansion_agents_repair(team_id: str) -> dict:
    if team_id != "knowledge-expansion-team":
        raise HTTPException(status_code=404, detail="Knowledge expansion Team not found.")
    try:
        return ensure_knowledge_expansion_team_agents(purge_stale=True)
    except TeamServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
