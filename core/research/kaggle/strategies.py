"""Three isolated policies. Only the admissible action set differs between arms."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy.decisions import allocation

from . import proposals
from .attrition import ROUTES

ARMS = ("single", "fixed", "adaptive")
SEEDS = (137, 139, 149)
ROUNDS = 3
INSTRUCTIONS = """Study the local attrition ROC AUC (higher is better). Return a structured
decision in concise Chinese. No tools. The JSON is numeric development-fold evidence only.
Copy id into evidence and choose exactly one key from allowed. Use the exact most recent
OOF AUC in lastScore. Explain how it changes your next step. State a falsifiable mechanism
and a distinct competing explanation. If using a new family, explain which failure of the
current fit it addresses. Each action is one 3-fold experiment. Base is numeric ridge logistic.
All actions include one-hot categories. linear is regularized logistic, curves adds squares,
bins adds cumulative training-quantile thresholds. The number is the L2 penalty.
No test or confirmation results are available. Do not report a result before it is measured.
"""


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    evidence: str
    route: str
    lastScore: float
    hypothesis: str = Field(min_length=2, max_length=450)
    alternative: str = Field(min_length=2, max_length=450)
    reason: str = Field(min_length=2, max_length=450)
    falsifier: str = Field(min_length=2, max_length=450)


def evidence(key, arm, history, baseline=None):
    if arm not in ARMS or not 1 <= len(history) < ROUNDS:
        raise ValueError("实验组或轮次超限")
    family = {
        "single": "linear",
        "fixed": ("curves", "bins")[len(history) - 1],
        "adaptive": None,
    }[arm]
    used = {event["route"] for event in history}
    allowed = {
        r: [f, p]
        for r, (f, p) in ROUTES.items()
        if r not in used and (not family or f == family)
    }
    history = [{**h, "auc": round(h["auc"], 8)} for h in history]
    facts = {
        "version": key,
        "arm": arm,
        "baselineOOF": baseline,
        "permittedTrialsLeft": ROUNDS - len(history),
        "allocation": allocation(history),
        "history": history,
        "allowed": allowed,
    }
    return {**facts, "id": sha256_hex(facts)[:24]}


def validate(facts, choice):
    if (
        choice.evidence != facts["id"]
        or choice.route not in facts["allowed"]
        or abs(choice.lastScore - facts["history"][-1]["auc"]) > 1e-8
        or not 0 <= choice.lastScore <= 1
        or choice.hypothesis.strip() == choice.alternative.strip()
    ):
        raise ValueError("决策未引用当前证据、超出路线限制或重复")
    return choice


def decide(facts):
    choice, usage = proposals.structured(INSTRUCTIONS, facts, Choice)
    return validate(facts, choice), usage
