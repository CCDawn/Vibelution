"""Version-pinned completion rules shared by graph and adapter dispatch."""

from __future__ import annotations

from typing import Any, NamedTuple

from core.research.workflow import autonomous_round_definition as autonomous_round
from core.research.workflow import experiment_definition as experiment
from core.research.workflow.definition_registry import WorkflowDefinitionHashMismatch
from core.research.workflow.kaggle_offline_definition import (
    KAGGLE_OFFLINE_WORKFLOW_ID,
    VALIDATE,
    resolve_offline_definition,
)


from .operator_terminal_policy import operator_round_terminal_policy


class WorkflowTerminalPolicy(NamedTuple):
    node_id: str
    completion_kind: str
    terminal_reason: str


def workflow_terminal_policy(run: Any) -> WorkflowTerminalPolicy | None:
    if getattr(run, "workflow_id", "") == KAGGLE_OFFLINE_WORKFLOW_ID:
        definition = resolve_offline_definition(run.workflow_version_id)
        if definition.structureHash != run.structure_hash:
            raise WorkflowDefinitionHashMismatch("Offline competition graph changed")
        return WorkflowTerminalPolicy(VALIDATE, "offline_validation", "layout_verified")

    if getattr(run, "workflow_id", "") == experiment.WORKFLOW_ID:
        definition = experiment.experiment_definition()
        if (run.workflow_version_id, run.structure_hash) != (experiment.VERSION_ID, definition.structureHash):
            raise WorkflowDefinitionHashMismatch("Local experiment graph changed")
        return WorkflowTerminalPolicy(experiment.VERIFY, "experiment_verified", "roundtrip_verified")

    if getattr(run, "workflow_id", "") == autonomous_round.WORKFLOW_ID:
        definition = autonomous_round.round_definition()
        if (run.workflow_version_id, run.structure_hash) != (autonomous_round.VERSION_ID, definition.structureHash):
            raise WorkflowDefinitionHashMismatch("Autonomous round graph changed")
        return WorkflowTerminalPolicy(autonomous_round.STAGES[-1], "round_verified", "decision_receipted")

    policy = operator_round_terminal_policy(run)
    if policy is None:
        return None
    return WorkflowTerminalPolicy(
        policy.node_id, policy.completion_kind, policy.terminal_reason
    )
