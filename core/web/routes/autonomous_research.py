"""Team-scoped research commands. Reads never trigger dispatch."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from core.research.autonomy.contracts import Contract, Mission, Plan, RunView
from core.web.services.team.team_store import require_existing_team_workspace
from core.web.services.team_service import TeamNotFoundError
from core.web.services.team_workflow.autonomous import checkpoints, service
from core.web.services.team_workflow.generic import store
from core.web.services.team_workflow.research_runtime.operator_authorization import (
    require_privileged_server_operator,
    server_operator_scope_from_http,
)

PREFIX = "/teams/{team_id}/autonomous-research"


class Start(Contract):
    mission: Mission
    planHash: str = Field(pattern=r"^[0-9a-f]{64}$")
    requestId: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


class Revision(Contract):
    revision: int = Field(ge=1)


class Runs(Contract):
    runs: list[RunView]


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except store.NotFound as exc:
        raise HTTPException(404, detail=str(exc)) from exc
    except store.Conflict as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except store.WorkflowError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, detail="请检查成员、模型配置和输入。") from exc


def _command(request, command, fn, *args, **kwargs):
    try:
        with server_operator_scope_from_http(request):
            require_privileged_server_operator(command=command)
            return _call(fn, *args, **kwargs)
    except PermissionError as exc:
        raise HTTPException(403, detail="command_forbidden") from exc


def register_autonomous_research_routes(router: APIRouter) -> None:
    @router.get(PREFIX + "/runs", response_model=Runs)
    def runs(team_id: str):
        try:
            require_existing_team_workspace()
        except TeamNotFoundError as exc:
            raise HTTPException(404, detail=str(exc)) from exc
        return Runs(runs=_call(checkpoints.recent, team_id))

    @router.post(PREFIX + "/preview", response_model=Plan)
    def preview(team_id: str, payload: Mission):
        return _call(service.preview, team_id, payload)

    @router.post(PREFIX + "/runs", response_model=RunView)
    def start(request: Request, team_id: str, payload: Start):
        return _command(
            request,
            "start_catalog_run",
            service.start,
            team_id,
            payload.mission,
            payload.planHash,
            payload.requestId,
        )

    @router.post(PREFIX + "/runs/{run_id}/resume", response_model=RunView)
    def resume(request: Request, team_id: str, run_id: str, payload: Revision):
        return _command(
            request,
            "resume_run",
            service.command,
            team_id,
            run_id,
            payload.revision,
            stop=False,
        )

    @router.post(PREFIX + "/runs/{run_id}/stop", response_model=RunView)
    def stop(request: Request, team_id: str, run_id: str, payload: Revision):
        return _command(
            request,
            "cancel_run",
            service.command,
            team_id,
            run_id,
            payload.revision,
            stop=True,
        )
