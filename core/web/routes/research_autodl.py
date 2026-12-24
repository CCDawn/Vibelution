"""Non-paying contract between the product ledger and the trusted msa2 operator."""

from __future__ import annotations

import os
import secrets
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from core.web.routes.research_r3 import _http_status_for
from core.web.routes.research_r3_models import ResearchR3ActorPayload
from core.web.services import team_service
from core.web.services.research_autodl import WORKER, AutoDLJobs
from core.web.services.research_batch_service import ResearchBatchError
from core.web.services.research_ledger_service import Actor, ResearchLedgerError, Role

router = APIRouter(prefix="/teams/{team_id}/research-r4/autodl", tags=["research-r4"])
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
JobId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Resources(Contract):
    gpu_model: str = Field(min_length=1, max_length=80)
    gpu_count: int = Field(default=1, ge=1, le=1)
    region: str = Field(min_length=1, max_length=80)
    image: str = Field(min_length=1, max_length=120)
    base_image_uuid: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
    duration_hours: int = Field(ge=1, le=720)
    max_hourly_cents: int = Field(ge=1, le=10_000_000)


class GPUJob(Contract):
    actor: ResearchR3ActorPayload
    experimentId: str = Field(min_length=1, max_length=128)
    revision: int = Field(ge=1)
    codeCommit: str = Field(pattern=r"^[a-f0-9]{40,64}$")
    checkpointHash: Digest
    dataVersion: str = Field(min_length=1, max_length=128)
    seed: int = Field(ge=0, le=2**63 - 1)
    resources: Resources


class BatchRequest(Contract):
    jobIds: list[JobId] = Field(min_length=1, max_length=16)


class Assignment(Contract):
    quoteDigest: Digest
    specHash: Digest


class Lease(Contract):
    quoteDigest: Digest
    leaseId: str = Field(min_length=1, max_length=256)
    fencingEpoch: int = Field(ge=1, le=2**63 - 1)

    def fence(self, team_id: str, job_id: str):
        return {
            "team_id": team_id,
            "job_id": job_id,
            "worker_id": f"{WORKER}-{self.quoteDigest}",
            "lease_id": self.leaseId,
            "fencing_epoch": self.fencingEpoch,
        }


class Failure(Lease):
    reason: str = Field(min_length=1, max_length=500)


class Report(Assignment):
    checkpointHash: Digest
    logHash: Digest
    shutdownReceiptHash: Digest
    costCents: int = Field(ge=0, le=10**12)
    metrics: dict[
        Annotated[str, Field(pattern=r"^[a-zA-Z0-9_./-]{1,96}$")],
        Annotated[float, Field(allow_inf_nan=False)],
    ] = Field(min_length=1, max_length=128)


class Submission(Lease):
    report: Report


def _worker_key(path: Path) -> str:
    # An explicit operator file wins. Invalid files must not enable an env fallback.
    try:
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            return ""
        with path.open("rb") as f:
            raw = f.read(129)
        return raw.decode("ascii").strip() if len(raw) < 129 else ""
    except (OSError, ValueError):
        return ""


@contextmanager
def _jobs(request: Request, team_id: str, *, worker: bool = False):
    fleet = getattr(request.app.state, "research_r4", None)
    if not fleet or not fleet.config.enabled or team_id not in fleet.config.team_ids:
        raise HTTPException(403, "R4 team is not enabled")
    if worker:
        # Broker credentials differ from the general product control header.
        key_path = fleet.config.worker_token_file
        token = (
            _worker_key(Path(key_path))
            if key_path
            else os.environ.get("VIBELUTION_MSA2_WORKER_TOKEN", "")
        )
        supplied = request.headers.get("X-MSA2-Worker-Token", "")
        if len(token) < 32 or not secrets.compare_digest(
            token.encode(), supplied.encode()
        ):
            raise HTTPException(403, "msa2 worker authentication required")
    try:
        team_service.get_team(team_id)
        yield AutoDLJobs(team_id)
    except team_service.TeamNotFoundError as exc:
        raise HTTPException(404, "team not found") from exc
    except (ValueError, ResearchBatchError, ResearchLedgerError) as exc:
        raise HTTPException(_http_status_for(exc), type(exc).__name__) from exc


@router.post("/jobs", status_code=201)
def enqueue(request: Request, team_id: str, payload: GPUJob):
    with _jobs(request, team_id) as jobs:
        return jobs.enqueue(
            Actor(payload.actor.actorId, Role(payload.actor.role)),
            experiment_id=payload.experimentId,
            revision=payload.revision,
            commit=payload.codeCommit,
            checkpoint=payload.checkpointHash,
            data=payload.dataVersion,
            seed=payload.seed,
            resources=payload.resources.model_dump(),
        )


@router.get("/jobs/{job_id}")
def status(request: Request, team_id: str, job_id: str):
    with _jobs(request, team_id) as jobs:
        return jobs.get(job_id)


@router.post("/quote-request")
def quote_request(request: Request, team_id: str, payload: BatchRequest):
    with _jobs(request, team_id) as jobs:
        return jobs.quote_request(payload.jobIds)


@router.post("/jobs/{job_id}/claim")
def claim(request: Request, team_id: str, job_id: str, payload: Assignment):
    with _jobs(request, team_id, worker=True) as jobs:
        return jobs.claim(job_id, payload.specHash, payload.quoteDigest)


@router.post("/jobs/{job_id}/heartbeat")
def heartbeat(request: Request, team_id: str, job_id: str, payload: Lease):
    with _jobs(request, team_id, worker=True) as jobs:
        return jobs.batch.heartbeat(**payload.fence(team_id, job_id))


@router.post("/jobs/{job_id}/fail")
def fail(request: Request, team_id: str, job_id: str, payload: Failure):
    with _jobs(request, team_id, worker=True) as jobs:
        return jobs.batch.fail_job(
            **payload.fence(team_id, job_id),
            failure_code="remote_execution_failed",
            failure_reason=payload.reason,
        )


@router.post("/jobs/{job_id}/submit")
def submit(request: Request, team_id: str, job_id: str, payload: Submission):
    with _jobs(request, team_id, worker=True) as jobs:
        return jobs.finish(payload.fence(team_id, job_id), payload.report.model_dump())


@router.post("/jobs/{job_id}/reconcile")
def reconcile(request: Request, team_id: str, job_id: str):
    with _jobs(request, team_id) as jobs:
        return jobs.batch.reconcile_job_ledger(team_id=team_id, job_id=job_id)


@router.get("/jobs/{job_id}/report")
def read_report(request: Request, team_id: str, job_id: str):
    with _jobs(request, team_id) as jobs:
        return jobs.report(job_id)
