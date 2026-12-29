"""Versioned public research views. Never expose chat bodies or local locators."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

RoleKey = Literal["lead", "proposer", "executor", "reviewer"]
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
    maxTrials: int = Field(default=3, ge=1, le=6)


class Binding(Contract):
    role: RoleKey
    agentId: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=160)


class Plan(Contract):
    version: Literal[1] = 1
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
        return self


class Observation(Contract):
    candidate: str = Field(min_length=1, max_length=100)
    evidence: Evidence


class RunView(Contract):
    runId: str
    plan: Plan
    status: Literal["running", "completed", "failed", "blocked", "stopped"]
    stopping: bool = False
    stage: Literal["plan", "propose", "execute", "review", "decide", "done"]
    trials: list[Observation] = Field(default_factory=list, max_length=6)
    review: str = ""
    decision: str = ""
    reason: str = ""
    projectId: str = ""
    roundId: str = ""
    experimentId: str = ""
    revision: int = Field(ge=0)
    createdAt: str
