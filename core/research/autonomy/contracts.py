"""Versioned public research views. Never expose chat bodies or local locators."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

RoleKey = Literal["lead", "proposer", "executor", "reviewer", "critic"]
Domain = Literal["retrieval", "compression"]
ROLES = ("lead", "proposer", "executor", "reviewer")


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        frozen=True,
        allow_inf_nan=False,
        str_strip_whitespace=True,
    )


class Metric(Contract):
    name: str = Field(min_length=1, max_length=80)
    direction: Literal["minimize", "maximize", "observe"]
    value: float | None
    baseline: float | None = None
    unit: str = Field(default="", max_length=24)


class Evidence(Contract):
    source: str = Field(min_length=1, max_length=100)
    scope: Literal["synthetic", "offline", "official", "unknown"]
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    metrics: list[Metric] = Field(max_length=32)
    samples: int | None = Field(default=None, ge=0)
    readOnly: bool = True


class Mission(Contract):
    goal: str = Field(min_length=2, max_length=500)
    domain: Domain
    mode: Literal["local", "native"] = "local"
    maxRounds: int = Field(default=1, ge=1, le=3)
    maxTrials: int = Field(default=3, ge=1, le=6)

    @model_validator(mode="after")
    def round_budget(self):
        if self.maxRounds > 1 and (
            self.mode != "native" or self.maxTrials < self.maxRounds
        ):
            raise ValueError("多轮实验需要原生模型，候选预算至少为每轮一次")
        return self


class Binding(Contract):
    role: RoleKey
    agentId: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=160)


class Plan(Contract):
    version: Literal[1, 2] = 1
    pool: list[Binding] = Field(default_factory=list, max_length=6)
    teamId: str
    mission: Mission
    members: list[Binding]
    planHash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def separated(self):
        if len({m.agentId for m in self.members}) != len(ROLES) or sorted(
            m.role for m in self.members
        ) != sorted(ROLES):
            raise ValueError("提案、执行、复核和负责人须分别绑定不同成员")
        if self.version == 1:
            if self.pool or self.mission.maxRounds != 1:
                raise ValueError("单轮计划不能绑定多轮角色池")
        elif (
            self.mission.maxRounds == 1
            or {m.role for m in self.pool} != {"proposer", "critic"}
            or len({m.agentId for m in self.members + self.pool})
            != len(self.members) + len(self.pool)
        ):
            raise ValueError("多轮计划须有独立的第二提案人和质疑者")
        return self


class Observation(Contract):
    candidate: str = Field(min_length=1, max_length=100)
    evidence: Evidence


class Proposal(Contract):
    agentId: str
    name: str
    candidate: str = ""
    reason: str = ""
    error: str = ""


class RoundView(Contract):
    number: int = Field(ge=1, le=3)
    proposals: list[Proposal] = Field(min_length=2, max_length=2)
    critic: Binding
    challenge: str = ""
    allocation: str = ""
    options: list[str] = Field(default_factory=list, max_length=2)
    trials: list[Observation] = Field(default_factory=list, max_length=2)
    sampleResults: dict[str, list[int]] = Field(default_factory=dict, max_length=3)
    review: str = ""
    decision: str = ""
    reason: str = ""
    roundId: str = ""
    experimentId: str = ""


class RunView(Contract):
    engine: Literal["legacy", "formal"] = "legacy"
    workflowRunId: str = ""
    runId: str
    plan: Plan
    status: Literal["running", "completed", "failed", "blocked", "stopped"]
    stopping: bool = False
    rounds: list[RoundView] = Field(default_factory=list, max_length=3)
    modelCalls: int = 0
    modelLimit: int = 0
    stage: Literal[
        "plan",
        "propose",
        "challenge",
        "allocate",
        "execute",
        "review",
        "decide",
        "done",
    ]
    trials: list[Observation] = Field(default_factory=list, max_length=6)
    review: str = ""
    decision: str = ""
    reason: str = ""
    projectId: str = ""
    roundId: str = ""
    experimentId: str = ""
    revision: int = Field(ge=0)
    createdAt: str
