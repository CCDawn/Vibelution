"""Evidence-bound proposals and direction-aware verdicts."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    evidence: str
    question: str
    observation: str
    alternatives: list[str]
    mechanism: str
    change: str
    prediction: str
    falsifier: str
    nextIfWin: str
    nextIfLoss: str
    purpose: Literal["deepen", "explore", "verify", "stop"]
    reason: str
    targets: list[int]
    validation: Literal["full", "paired"]
    solver: str

    @model_validator(mode="after")
    def validate_proposal(self):
        texts = [
            v
            for k, v in self.model_dump().items()
            if isinstance(v, str) and k != "solver"
        ]
        if any(not v.strip() or len(v) > 600 for v in texts + self.alternatives):
            raise ValueError("需要简洁完整的决策依据")
        if self.purpose == "stop":
            if self.solver:
                raise ValueError("停止决策不得附带程序")
            return self
        if (
            not 2 <= len({a.strip() for a in self.alternatives}) <= 5
            or len(self.alternatives) > 5
        ):
            raise ValueError("需要比较不同的候选思路")
        if (
            self.nextIfWin.strip() == self.nextIfLoss.strip()
            or not self.targets
            or len(self.targets) > 1000
        ):
            raise ValueError("需要明确实验范围与分支")
        if (
            not self.solver.strip()
            or len(self.solver.encode()) > 32000
            or "\0" in self.solver
        ):
            raise ValueError("程序大小或格式无效")
        return self


def compare(
    before: float, after: float, direction: str, previous_key: str, current_key: str
) -> str:
    if direction not in {"minimize", "maximize"} or not all(
        map(math.isfinite, (before, after))
    ):
        raise ValueError("无效评分方向或数值")
    if not previous_key or previous_key != current_key:
        return "incomparable"
    delta = (after - before) * (1 if direction == "maximize" else -1)
    if abs(delta) <= 1e-12:
        return "flat"
    return "gain" if delta > 0 else "loss"


def allocation(history: list[dict]) -> dict[str, int]:
    """Shares of uncommitted budget. A plateau shifts focus to alternatives."""
    if not history:
        return {"deepen": 60, "explore": 25, "verify": 15}
    if history[-1]["outcome"] == "gain":
        return {"deepen": 45, "explore": 25, "verify": 30}
    if history[-1]["outcome"] == "failed":
        return {"deepen": 15, "explore": 25, "verify": 60}
    return {"deepen": 20, "explore": 65, "verify": 15}
