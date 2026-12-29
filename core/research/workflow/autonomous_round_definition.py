"""Pinned graph and input scope for one formal U2 round."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .contracts._validation import ContractValidationError
from .contracts.research_scope import (
    scope_hash_for,
    scope_identity_seed,
    scope_locators_for,
)
from .definition_registry import resolve_definition
from .models import WorkflowDefinition

WORKFLOW_ID = "autonomous-round"
VERSION_ID = "wv-b271a926e006"
STAGES = ("plan", "propose", "challenge", "allocate", "execute", "review", "decide")
RECEIPT_KIND = "autonomous_round_stage_receipt"
INTERNAL_ACTOR = "autonomous-round-runtime"


def round_definition() -> WorkflowDefinition:
    return resolve_definition(workflow_id=WORKFLOW_ID, workflow_version_id=VERSION_ID)


def round_input(
    *, team_id: str, project_id: str, round_number: int, plan_hash: str,
) -> dict[str, Any]:
    if not isinstance(team_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", team_id):
        raise ContractValidationError("Invalid autonomous round team ID")
    if not isinstance(project_id, str) or not re.fullmatch(r"ar-[A-Za-z0-9][A-Za-z0-9_-]{0,92}", project_id):
        raise ContractValidationError("Invalid autonomous project ID")
    if type(round_number) is not int or round_number < 1:
        raise ContractValidationError("Invalid autonomous round number")
    if not isinstance(plan_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", plan_hash):
        raise ContractValidationError("Invalid autonomous round plan hash")

    question_id = f"round-{round_number}"
    locators = {
        "program": WORKFLOW_ID,
        "theme": team_id,
        "campaign": project_id,
        "question": question_id,
        "branch": "u2",
        "agent_id": INTERNAL_ACTOR,
    }
    identity = dict(locators, workflow=WORKFLOW_ID, mode="formal")
    scope_hash = scope_hash_for(**identity)
    return {
        "teamId": team_id,
        "projectId": project_id,
        "questionId": question_id,
        "researchScopeEnvelope": {
            **scope_identity_seed(**identity),
            "scopeHash": scope_hash,
            **scope_locators_for(**locators, scope_hash=scope_hash),
        },
        "researchBriefHash": plan_hash,
        "datasetRefs": [],
        "metricContract": {"authority": "u2"},
        "constraintSnapshot": {"submissionEligible": False},
        "competitionRuleRef": "not-applicable",
        "competitionRuleVersion": "not-applicable",
        "trackAndRubricSnapshot": {"submissionEligible": False},
        "researchObjectiveContract": {"roundNumber": round_number, "planHash": plan_hash},
        "sourcePolicy": {"authority": "u2"},
        "budgetPolicy": {"authority": "u2"},
        "stopPolicy": {"maxRounds": 1},
        "environmentSnapshotRef": "u2",
        "modelRoutingPolicy": {"authority": "u2"},
        "evaluationContract": {"stageReceiptRequired": True},
        "createdBy": INTERNAL_ACTOR,
    }


def validate_round_input(payload: Mapping[str, Any]) -> None:
    objective = payload["researchObjectiveContract"]
    expected = round_input(
        team_id=payload["teamId"], project_id=payload["projectId"],
        round_number=objective.get("roundNumber"), plan_hash=objective.get("planHash"),
    )
    if (
        payload["workflowVersionId"] != VERSION_ID
        or payload["agentBindingSnapshot"]
        or payload.get("catalogScope")
        or any(payload.get(key) != value for key, value in expected.items())
    ):
        raise ContractValidationError("Invalid autonomous round definition or scope")
