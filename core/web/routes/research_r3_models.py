"""Request contracts for the R3 research batch and model registry API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ResearchR3Role = Literal[
    "research_lead",
    "research_mentor",
    "research_assistant",
    "executor",
    "independent_reviewer",
]


class ResearchR3ActorPayload(BaseModel):
    actorId: str = Field(min_length=1, max_length=256)
    role: ResearchR3Role


class ResearchR3ModelCreatePayload(BaseModel):
    operationId: str = Field(min_length=1, max_length=256)
    actor: ResearchR3ActorPayload
    modelId: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=240)
    description: str = Field(default="", max_length=4000)


class ResearchR3JobCreatePayload(BaseModel):
    operationId: str = Field(min_length=1, max_length=256)
    actor: ResearchR3ActorPayload
    experimentId: str = Field(min_length=1, max_length=128)
    roundId: str = Field(min_length=1, max_length=128)
    expectedExperimentRevision: int = Field(ge=0)
    codeCommit: str = Field(min_length=1, max_length=128)
    entrypoint: Any
    environmentFingerprint: Any
    trainingConfig: dict[str, Any]
    dataVersion: Any
    baseCheckpointHash: str = Field(min_length=1, max_length=128)
    seed: int
    resourceBudget: dict[str, Any]
    expectedOutputs: Any
    failureCriteria: dict[str, Any]


class ResearchR3WorkerRegisterPayload(BaseModel):
    workerId: str = Field(min_length=1, max_length=128)
    actor: ResearchR3ActorPayload
    capabilities: list[str] = Field(default_factory=list, max_length=64)
    leaseTtlMs: int = Field(default=30_000, ge=1_000, le=86_400_000)


class ResearchR3WorkerDeactivatePayload(BaseModel):
    actor: ResearchR3ActorPayload


class ResearchR3JobClaimPayload(BaseModel):
    workerId: str = Field(min_length=1, max_length=128)


class ResearchR3LeasePayload(ResearchR3JobClaimPayload):
    leaseId: str = Field(min_length=1, max_length=256)
    fencingEpoch: int = Field(ge=1)


class ResearchR3HeartbeatPayload(ResearchR3LeasePayload):
    pass


class ResearchR3JobFailPayload(ResearchR3LeasePayload):
    failureCode: str = Field(min_length=1, max_length=240)
    failureReason: str = Field(min_length=1, max_length=4000)


class ResearchR3JobCancelPayload(BaseModel):
    actor: ResearchR3ActorPayload
    reason: str = Field(default="cancelled", max_length=2000)


class ResearchR3DawnChunkPayload(ResearchR3LeasePayload):
    chunkIndex: int | None = Field(default=None, ge=1)


class ResearchR3CandidateCreatePayload(BaseModel):
    operationId: str = Field(min_length=1, max_length=256)
    actor: ResearchR3ActorPayload
    modelId: str = Field(min_length=1, max_length=128)
    jobId: str = Field(min_length=1, max_length=128)
    roundId: str = Field(min_length=1, max_length=128)
    expectedJobSpecSha256: str = Field(min_length=1, max_length=128)
    expectedTrainingConfig: dict[str, Any]
    workerId: str = Field(min_length=1, max_length=128)
    leaseId: str = Field(min_length=1, max_length=256)
    fencingEpoch: int = Field(ge=1)
    architecture: Any
    environment: Any
    tokenizer: Any
    stateShape: Any
    parentVersionId: str | None = Field(default=None, max_length=128)


class ResearchR3EvaluationPayload(BaseModel):
    operationId: str = Field(min_length=1, max_length=256)
    actor: ResearchR3ActorPayload
    configSha256: str = Field(min_length=1, max_length=128)
    datasetSha256: str = Field(min_length=1, max_length=128)
    reportArtifacts: Any
    evaluationId: str | None = Field(default=None, max_length=128)
    evaluatorSessionId: str | None = Field(default=None, max_length=256)
    summary: str = Field(default="", max_length=4000)


class ResearchR3ReviewPayload(BaseModel):
    operationId: str = Field(min_length=1, max_length=256)
    actor: ResearchR3ActorPayload
    evaluationReportId: str = Field(min_length=1, max_length=128)
    verdict: str = Field(min_length=1, max_length=64)
    evidenceArtifacts: Any
    summary: str = Field(default="", max_length=4000)


class ResearchR3DecisionPayload(BaseModel):
    operationId: str = Field(min_length=1, max_length=256)
    actor: ResearchR3ActorPayload
    reviewId: str = Field(min_length=1, max_length=128)
    decision: str = Field(min_length=1, max_length=64)
    reason: str = Field(default="", max_length=4000)
    evidenceArtifacts: Any = None


class ResearchR3PromotePayload(BaseModel):
    operationId: str = Field(min_length=1, max_length=256)
    actor: ResearchR3ActorPayload
    expectedActiveVersionId: str | None = Field(default=None, max_length=128)


class ResearchR3RollbackPayload(BaseModel):
    operationId: str = Field(min_length=1, max_length=256)
    actor: ResearchR3ActorPayload
    targetVersionId: str = Field(min_length=1, max_length=128)
    expectedActiveVersionId: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=4000)


class ResearchR3ReconcilePayload(BaseModel):
    operationId: str = Field(min_length=1, max_length=256)
    jobId: str | None = Field(default=None, max_length=128)
