"""Request contracts for the R3 research batch and model registry API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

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


class ResearchLedgerWorkflowActor(BaseModel):
    stage: Literal["proposed", "approved", "executed", "submitted", "reviewed", "decided"]
    actorId: str = Field(min_length=1, max_length=128)
    role: ResearchR3Role
    at: str = Field(min_length=1, max_length=64)


class ResearchLedgerWorkflowExperiment(BaseModel):
    experimentId: str
    title: str
    status: str
    reviewSummary: str = ""
    actors: list[ResearchLedgerWorkflowActor] = Field(default_factory=list, max_length=6)
    reviewVerdict: str | None = Field(default=None, max_length=64)
    decision: str | None = Field(default=None, max_length=64)


class ResearchLedgerWorkflowRound(BaseModel):
    roundId: str
    title: str
    objective: str
    status: str
    updatedAt: str
    experiments: list[ResearchLedgerWorkflowExperiment] = Field(default_factory=list)


class ResearchLedgerWorkflowProject(BaseModel):
    projectId: str
    title: str
    rounds: list[ResearchLedgerWorkflowRound] = Field(default_factory=list)


ResearchLedgerAutomationStage = Literal[
    "collecting",
    "verified",
    "reviewing",
    "review_ready",
    "recorded",
    "drafted",
    "blocked",
]


class ResearchLedgerWorkflowAutomation(BaseModel):
    teamId: str
    roundId: str
    stage: ResearchLedgerAutomationStage
    updatedAt: str
    knowledgeId: str
    nextRoundId: str
    completedLanes: int = Field(ge=0, le=128)
    totalLanes: int = Field(ge=0, le=128)


class ResearchLedgerWorkflowResponse(BaseModel):
    teamId: str
    r4Enabled: bool
    projects: list[ResearchLedgerWorkflowProject] = Field(default_factory=list)
    automation: ResearchLedgerWorkflowAutomation | None = None


ResearchRoundPackageMode = Literal["training", "evaluation"]
ResearchRoundPackageStorage = Literal["local", "reference"]
ResearchRoundPackageEntryKind = Literal[
    "config",
    "code",
    "data",
    "log",
    "metrics",
    "checkpoint",
    "receipt",
]


class ResearchRoundPackageEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ResearchRoundPackageEntryKind
    name: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*([.][A-Za-z0-9_-]+)*$",
    )
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int | None = Field(default=None, strict=True, ge=0)
    storage: ResearchRoundPackageStorage


class ResearchRoundPackageExperiment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experimentId: str = Field(min_length=1, max_length=128)
    mode: ResearchRoundPackageMode
    entries: list[ResearchRoundPackageEntry] = Field(default_factory=list)


class ResearchRoundPackageResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    teamId: str = Field(min_length=1, max_length=256)
    roundId: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$",
    )
    experiments: list[ResearchRoundPackageExperiment] = Field(default_factory=list)


ResearchHandoffStage = Literal[
    "collecting",
    "verified",
    "reviewing",
    "review_ready",
    "recorded",
    "drafted",
    "blocked",
    "unbound",
]


class ResearchHandoffCurrentRound(BaseModel):
    model_config = ConfigDict(extra="forbid")

    roundId: str = Field(min_length=1, max_length=128)
    title: str = Field(max_length=240)
    status: str = Field(max_length=64)


class ResearchHandoffNextRound(BaseModel):
    model_config = ConfigDict(extra="forbid")

    roundId: str = Field(min_length=1, max_length=128)
    title: str = Field(max_length=240)
    status: str = Field(max_length=64)
    objective: str = Field(max_length=500)


class ResearchHandoffExperiment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experimentId: str = Field(min_length=1, max_length=128)
    title: str = Field(max_length=240)
    status: str = Field(max_length=64)
    reviewSummary: str = Field(max_length=600)


class ResearchHandoffPackageSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    available: bool
    entries: int = Field(ge=0)
    logs: int = Field(ge=0)
    checkpoints: int = Field(ge=0)
    references: int = Field(ge=0)


class ResearchHandoffResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    teamId: str = Field(min_length=1, max_length=256)
    stage: ResearchHandoffStage
    updatedAt: str = Field(max_length=64)
    current: ResearchHandoffCurrentRound | None
    next: ResearchHandoffNextRound | None
    knowledgeId: str = Field(max_length=64)
    completedLanes: int = Field(ge=0, le=128)
    totalLanes: int = Field(ge=0, le=128)
    experiments: list[ResearchHandoffExperiment] = Field(
        default_factory=list,
        max_length=8,
    )
    package: ResearchHandoffPackageSummary
    warnings: list[str] = Field(default_factory=list, max_length=16)
    truncated: bool
