"""Pinned definition and bounded input for the local experiment workflow."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .contracts._canonical import sha256_hex
from .contracts._validation import ContractValidationError
from .contracts.research_scope import (
    scope_hash_for,
    scope_identity_seed,
    scope_locators_for,
)
from .definition_registry import resolve_definition
from .models import WorkflowDefinition

WORKFLOW_ID = "research-experiment"
VERSION_ID = "wv-c112bbd43e90"
EXECUTE = "experiment_execute"
VERIFY = "experiment_verify"
OUTPUT_KIND = "experiment_output"
RESULT_KIND = "experiment_result"
EXPERIMENT_KIND = "zlib-roundtrip-v1"
MAX_REPETITIONS = 1024
_COMPONENT = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


def experiment_definition() -> WorkflowDefinition:
    return resolve_definition(workflow_id=WORKFLOW_ID, workflow_version_id=VERSION_ID)


def experiment_input(
    *, team_id: str, project_id: str, experiment_id: str, repetitions: int, operator_id: str,
) -> dict[str, Any]:
    for component in (team_id, project_id, experiment_id):
        if not isinstance(component, str) or not _COMPONENT.fullmatch(component):
            raise ContractValidationError("Experiment scope requires canonical team, project and experiment IDs")
    if type(repetitions) is not int or not 1 <= repetitions <= MAX_REPETITIONS:
        raise ContractValidationError(f"Experiment repetitions must be in [1, {MAX_REPETITIONS}]")
    if not isinstance(operator_id, str) or not operator_id.strip() or operator_id != operator_id.strip():
        raise ContractValidationError("Experiment operator identity is required")

    locators = {
        "program": WORKFLOW_ID,
        "theme": team_id,
        "campaign": project_id,
        "question": experiment_id,
        "branch": EXPERIMENT_KIND,
        "agent_id": "local-cpu",
    }
    identity = dict(locators, workflow=WORKFLOW_ID, mode="formal")
    scope_hash = scope_hash_for(**identity)
    objective = {"experimentKind": EXPERIMENT_KIND, "repetitions": repetitions}
    return {
        "teamId": team_id,
        "projectId": project_id,
        "questionId": experiment_id,
        "researchScopeEnvelope": {
            **scope_identity_seed(**identity),
            "scopeHash": scope_hash,
            **scope_locators_for(**locators, scope_hash=scope_hash),
        },
        "researchBriefHash": sha256_hex(objective),
        "datasetRefs": [],
        "metricContract": {"primary": "compressedBytes", "direction": "minimize"},
        "constraintSnapshot": {"maxRepetitions": MAX_REPETITIONS},
        # The shared run DTO still requires the competition fields.
        "competitionRuleRef": "not-applicable",
        "competitionRuleVersion": "not-applicable",
        "trackAndRubricSnapshot": {"submissionEligible": False},
        "researchObjectiveContract": objective,
        "sourcePolicy": {"offline": True},
        "budgetPolicy": {"maxParallelTasks": 1},
        "stopPolicy": {"maxRounds": 1},
        "environmentSnapshotRef": "local-cpu",
        "modelRoutingPolicy": {"source": "no-model"},
        "evaluationContract": {"correctnessRequired": True},
        "createdBy": operator_id,
    }


def validate_experiment_input(payload: Mapping[str, Any]) -> None:
    objective = payload["researchObjectiveContract"]
    expected = experiment_input(
        team_id=payload["teamId"], project_id=payload["projectId"],
        experiment_id=payload["questionId"], repetitions=objective.get("repetitions"),
        operator_id=payload["createdBy"],
    )
    if (
        payload["workflowVersionId"] != VERSION_ID
        or payload["agentBindingSnapshot"]
        or payload.get("catalogScope")
        or any(payload.get(key) != value for key, value in expected.items())
    ):
        raise ContractValidationError("Invalid local experiment definition or scope")
