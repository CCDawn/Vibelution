"""Local Kaggle experiments and separately authorized submission receipts."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Literal

from fastapi import HTTPException, Request, WebSocket
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from core.research.kaggle import santa_archive
from core.research.kaggle.squares import MAX_BYTES
from core.web.services.research_batch_service import ResearchBatchError
from core.web.services.research_ledger_service import ResearchLedgerError
from core.web.services.team.team_store import require_existing_team_workspace
from core.web.services.team_service import TeamNotFoundError
from core.web.services.team_workflow.kaggle import (
    campaigns,
    control,
    inline_browser,
    layouts,
    monitor,
    santa_data,
    santa_research,
    server_browser,
    submissions,
    workspace,
)
from core.web.services.team_workflow.kaggle.jobs import KaggleJobs
from core.web.services.team_workflow.role_models import RoleModel
from core.web.services.team_workflow.research_projects import (
    ResearchProjectNotFoundError,
)
from core.web.services.team_workflow.research_runtime.operator_authorization import (
    server_operator_scope_from_http,
)
from core.web.services.team_workflow.research_runtime.operator_permissions import (
    operator_has_privileged_role,
)

from ._router import router

_PATH = "/kaggle/campaigns"


class KaggleCampaignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    teamId: str = Field(min_length=1, max_length=160)
    researchProjectId: str = Field(min_length=1, max_length=160)
    url: str = Field(min_length=1, max_length=2048)


@contextmanager
def _authorized(request: Request):
    try:
        with server_operator_scope_from_http(request) as actor:
            if not operator_has_privileged_role(actor.roles):
                raise PermissionError("command_forbidden")
            yield
    except PermissionError as exc:
        raise HTTPException(403, detail="command_forbidden") from exc
    except (TeamNotFoundError, ResearchProjectNotFoundError, FileNotFoundError) as exc:
        raise HTTPException(404, detail="找不到团队、项目或课题") from exc
    except campaigns.CampaignConflict as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except (ResearchBatchError, ResearchLedgerError, OSError) as exc:
        raise HTTPException(409, detail="请先核对实验产物和提交记录") from exc
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


class KaggleProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2048)


@router.get("/kaggle/projects", response_model=list[workspace.Project])
def kaggle_projects(request: Request):
    with _authorized(request):
        require_existing_team_workspace()
        return workspace.projects()


@router.post("/kaggle/projects", response_model=campaigns.Campaign)
def kaggle_project_open(request: Request, payload: KaggleProjectRequest):
    with _authorized(request):
        return workspace.resolve(payload.url)


@router.post(_PATH, response_model=campaigns.Campaign)
def kaggle_campaign_open(request: Request, payload: KaggleCampaignRequest):
    with _authorized(request):
        if payload.teamId == workspace.TEAM:
            return workspace.resolve(payload.url)
        return campaigns.open_campaign(
            payload.teamId, payload.researchProjectId, payload.url
        )


@router.get(_PATH + "/{campaign_id}", response_model=campaigns.Campaign)
def kaggle_campaign_get(
    request: Request, campaign_id: str, teamId: str, researchProjectId: str
):
    with _authorized(request):
        return campaigns.get_campaign(teamId, researchProjectId, campaign_id)


@router.post(_PATH + "/{campaign_id}/refresh", response_model=campaigns.Campaign)
def kaggle_campaign_refresh(
    request: Request,
    campaign_id: str,
    teamId: str,
    researchProjectId: str,
    snapshotId: str,
):
    with _authorized(request):
        return campaigns.refresh(teamId, researchProjectId, campaign_id, snapshotId)


@router.post(
    _PATH + "/{campaign_id}/evaluations",
    response_model=campaigns.Report,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "text/csv": {"schema": {"type": "string", "format": "binary"}},
            },
        }
    },
)
async def kaggle_score_candidate(
    request: Request,
    campaign_id: str,
    teamId: str,
    researchProjectId: str,
    snapshotId: str,
):
    with _authorized(request):
        if (
            request.headers.get("content-type", "").partition(";")[0].strip().lower()
            != "text/csv"
        ):
            raise HTTPException(415, detail="请发送 text/csv 文件内容")
        data = bytearray()
        async for part in request.stream():
            if len(data) + len(part) > MAX_BYTES:
                raise HTTPException(413, detail="候选文件超过本地评分大小限制")
            data.extend(part)
        return await run_in_threadpool(
            campaigns.score_candidate,
            teamId,
            researchProjectId,
            campaign_id,
            snapshotId,
            bytes(data),
        )


class KaggleResearchCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    teamId: str = Field(min_length=1, max_length=160)
    researchProjectId: str = Field(min_length=1, max_length=160)
    snapshotId: str = Field(pattern="^[a-f0-9]{64}$")
    action: Literal[
        "start",
        "start_team",
        "start_code",
        "start_evolution",
        "pause",
        "resume",
        "stop",
    ]
    expectedRevision: int = Field(ge=0)
    key: str = Field(min_length=1, max_length=128)


@router.get(_PATH + "/{campaign_id}/research")
def kaggle_research(
    request: Request, campaign_id: str, teamId: str, researchProjectId: str
):
    with _authorized(request):
        return control.get(teamId, researchProjectId, campaign_id)


@router.get(_PATH + "/{campaign_id}/research/monitor")
def kaggle_research_monitor(
    request: Request, campaign_id: str, teamId: str, researchProjectId: str
):
    with _authorized(request):
        require_existing_team_workspace()
        return monitor.get(teamId, researchProjectId, campaign_id)


@router.get(_PATH + "/{campaign_id}/research/layout")
def kaggle_layout(
    request: Request,
    campaign_id: str,
    teamId: str,
    researchProjectId: str,
    runId: str,
    snapshotId: str,
    roundNumber: int,
    puzzle: int = 0,
):
    with _authorized(request):
        return layouts.pair(
            teamId,
            researchProjectId,
            campaign_id,
            runId,
            snapshotId,
            roundNumber,
            puzzle,
        )


@router.post(_PATH + "/{campaign_id}/commands")
def kaggle_command(request: Request, campaign_id: str, payload: KaggleResearchCommand):
    with _authorized(request):
        return control.command(
            payload.teamId,
            payload.researchProjectId,
            campaign_id,
            payload.action,
            payload.expectedRevision,
            payload.key,
            payload.snapshotId,
        )


class KaggleSubmissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    teamId: str = Field(min_length=1, max_length=160)
    researchProjectId: str = Field(min_length=1, max_length=160)
    snapshotId: str = Field(pattern="^[a-f0-9]{64}$")
    intentId: str = Field(default="", pattern="^[a-f0-9]{32}$")
    csvSha256: str = Field(default="", pattern="^[a-f0-9]{64}$")


@router.get(_PATH + "/{campaign_id}/submissions")
def kaggle_submissions(
    request: Request, campaign_id: str, teamId: str, researchProjectId: str
):
    with _authorized(request):
        return submissions.list_records(
            KaggleJobs(teamId, researchProjectId, campaign_id)
        )


@router.post(_PATH + "/{campaign_id}/submissions/{action}")
def kaggle_submission_action(
    request: Request,
    campaign_id: str,
    action: Literal["simulate", "prepare", "confirm", "revoke", "reconcile"],
    payload: KaggleSubmissionRequest,
):
    with _authorized(request):
        if payload.teamId == workspace.TEAM and action in {"prepare", "confirm"}:
            raise PermissionError("submission_disabled")
        queue = KaggleJobs(payload.teamId, payload.researchProjectId, campaign_id)
        return submissions.command(
            queue, action, payload.snapshotId, payload.intentId, payload.csvSha256
        )


@contextmanager
def _server_browser_operator(request: Request):
    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(403, detail="local_operator_required")
    with _authorized(request):
        yield


class SantaDataCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    teamId: str = Field(min_length=1, max_length=160)
    researchProjectId: str = Field(min_length=1, max_length=160)
    snapshotId: str = Field(pattern="^[a-f0-9]{64}$")
    action: santa_data.Action


@router.get(_PATH + "/{campaign_id}/santa-data", response_model=santa_data.DataStatus)
def kaggle_santa_status(
    request: Request, campaign_id: str, teamId: str, researchProjectId: str
):
    with _server_browser_operator(request):
        return santa_data.status(
            santa_data.Scope(
                teamId=teamId,
                researchProjectId=researchProjectId,
                campaignId=campaign_id,
            )
        )


@router.post(_PATH + "/{campaign_id}/santa-data", response_model=santa_data.DataStatus)
def kaggle_santa_data(request: Request, campaign_id: str, payload: SantaDataCommand):
    with _server_browser_operator(request):
        scope = santa_data.Scope(
            teamId=payload.teamId,
            researchProjectId=payload.researchProjectId,
            campaignId=campaign_id,
        )
        return santa_data.command(
            scope, payload.action, expected_snapshot_id=payload.snapshotId
        )


class SantaResearchCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    teamId: str = Field(min_length=1, max_length=160)
    researchProjectId: str = Field(min_length=1, max_length=160)
    snapshotId: str = Field(pattern="^[a-f0-9]{64}$")
    action: santa_research.Action
    roleModels: dict[str, RoleModel] | None = Field(default=None, max_length=5)
    runId: str | None = Field(pattern="^[a-f0-9]{32}$")


@router.get(
    _PATH + "/{campaign_id}/santa-research", response_model=santa_research.Status
)
def kaggle_santa_research(
    request: Request, campaign_id: str, teamId: str, researchProjectId: str
):
    with _server_browser_operator(request):
        require_existing_team_workspace()
        return santa_research.status(
            santa_data.Scope(
                teamId=teamId,
                researchProjectId=researchProjectId,
                campaignId=campaign_id,
            )
        )


@router.post(
    _PATH + "/{campaign_id}/santa-research", response_model=santa_research.Status
)
def kaggle_santa_research_command(
    request: Request, campaign_id: str, payload: SantaResearchCommand
):
    with _server_browser_operator(request):
        scope = santa_data.Scope(
            teamId=payload.teamId,
            researchProjectId=payload.researchProjectId,
            campaignId=campaign_id,
        )
        return santa_research.command(
            scope, payload.action, payload.snapshotId, payload.runId,
            **({"role_models": payload.roleModels} if payload.roleModels is not None else {}),
        )


@router.post("/kaggle/server-browser", response_model=server_browser.BrowserReport)
def kaggle_server_browser(request: Request, payload: server_browser.BrowserRequest):
    with _server_browser_operator(request):
        return server_browser.inspect_browser(payload)


@router.post(
    "/kaggle/server-browser/santa/download", response_model=server_browser.ReplayReport
)
def kaggle_server_download(request: Request, payload: server_browser.DownloadRequest):
    with _server_browser_operator(request):
        return server_browser.download_and_verify(payload.account)


@router.post(
    "/kaggle/server-browser/santa/replay",
    response_model=server_browser.ReplayReport,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/zip": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def kaggle_server_replay(request: Request):
    with _server_browser_operator(request):
        if request.headers.get("content-type") != "application/zip":
            raise HTTPException(415, detail="请发送 ZIP 文件")
        data = bytearray()
        async for part in request.stream():
            if len(data) + len(part) > santa_archive.MAX_ARCHIVE:
                raise HTTPException(413, detail="ZIP 文件超过本地回放大小限制")
            data.extend(part)
        result = await run_in_threadpool(santa_archive.replay_archive, bytes(data))
        return server_browser.ReplayReport(source="browser-file", **result)


@router.post(
    "/kaggle/server-browser/santa/watch", response_model=server_browser.WatchReport
)
def kaggle_server_watch(request: Request, payload: server_browser.WatchRequest):
    with _server_browser_operator(request):
        return server_browser.watch_download(payload)


@router.websocket("/kaggle/server-browser/view")
async def kaggle_interactive_window(socket: WebSocket):
    await inline_browser.serve(socket)
