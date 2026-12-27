"""Version-pinned completion rules shared by graph and adapter dispatch."""

from __future__ import annotations

from typing import Any, NamedTuple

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

    policy = operator_round_terminal_policy(run)
    if policy is None:
        return None
    return WorkflowTerminalPolicy(
        policy.node_id, policy.completion_kind, policy.terminal_reason
    )
