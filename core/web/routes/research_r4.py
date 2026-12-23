"""Team-scoped, explicitly enabled resident fixture controls and durable readback."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from core.web.routes.research_r3_models import ResearchR3ActorPayload
from core.web.services import team_service
from core.web.services.research_dawn_resident import DawnResidentError
from core.web.services.research_dawn_runtime_service import (
    ResearchDawnConflictError,
    ResearchDawnLeaseError,
    ResearchDawnNotFoundError,
    ResearchDawnRuntimeError,
    ResearchDawnValidationError,
)
from core.web.services.research_r4_runtime import ResidentBusy

router = APIRouter(prefix="/teams/{team_id}/research-r4", tags=["research-r4"])


class StartResident(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actor: ResearchR3ActorPayload
    maxEvents: int | None = Field(default=None, strict=True, ge=1, le=100_000)


class StopResident(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actor: ResearchR3ActorPayload
    leaseEpoch: int = Field(strict=True, ge=1)


@contextmanager
def _fleet(request: Request, actor: ResearchR3ActorPayload | None = None):
    if actor and (not actor.actorId.strip() or actor.role != "research_lead"):
        raise HTTPException(403, "research lead required")
    fleet = getattr(request.app.state, "research_r4", None)
    if fleet is None:
        raise HTTPException(503, "R4 runtime is disabled or unavailable")
    try:
        yield fleet
    except (team_service.TeamNotFoundError, ResearchDawnNotFoundError) as exc:
        raise HTTPException(404, "research team or runtime not found") from exc
    except PermissionError as exc:
        raise HTTPException(403, "team is not enabled for R4") from exc
    except (
        ResidentBusy,
        ResearchDawnConflictError,
        ResearchDawnLeaseError,
        DawnResidentError,
    ) as exc:
        raise HTTPException(409, "runtime is busy or its state has changed") from exc
    except (ResearchDawnValidationError, team_service.TeamServiceError) as exc:
        raise HTTPException(422, "invalid team or runtime request") from exc
    except (ResearchDawnRuntimeError, OSError) as exc:
        raise HTTPException(503, "runtime storage is unavailable") from exc


@router.post("/resident/start", status_code=202)
def start_resident(
    request: Request, team_id: str, payload: StartResident
) -> dict[str, Any]:
    with _fleet(request, payload.actor) as fleet:
        return fleet.start(team_id, payload.maxEvents)


@router.post("/resident/stop", status_code=202)
def stop_resident(
    request: Request, team_id: str, payload: StopResident
) -> dict[str, Any]:
    with _fleet(request, payload.actor) as fleet:
        return fleet.stop(team_id, payload.leaseEpoch)


@router.get("/resident")
def resident_status(request: Request, team_id: str) -> dict[str, Any]:
    with _fleet(request) as fleet:
        return fleet.status(team_id)


@router.get("/observations")
def observations(
    request: Request,
    team_id: str,
    after: int = Query(0, ge=0, le=2**62),
    limit: int = Query(100, ge=1, le=200),
):
    with _fleet(request) as fleet:
        team = fleet.team(team_id)
        return team.service.read_replay(
            **team.stream, after_sequence=after, limit=limit
        )


@router.get("/telemetry")
def telemetry(request: Request, team_id: str):
    with _fleet(request) as fleet:
        team = fleet.team(team_id)
        return team.service.query_telemetry(**team.key)


@router.get("/history")
def history(
    request: Request,
    team_id: str,
    after: int = Query(0, ge=0, le=2**62),
    limit: int = Query(100, ge=1, le=200),
):
    with _fleet(request) as fleet:
        team = fleet.team(team_id)
        return team.service.list_runtime_history(
            **team.key, after_sequence=after, limit=limit
        )


@router.get("/sleep-requests")
def sleep_requests(request: Request, team_id: str):
    with _fleet(request) as fleet:
        team = fleet.team(team_id)
        return team.service.list_sleep_requests(**team.key)


@router.get("/checkpoints")
def checkpoints(request: Request, team_id: str):
    with _fleet(request) as fleet:
        team = fleet.team(team_id)
        return team.service.list_checkpoints(**team.key)
