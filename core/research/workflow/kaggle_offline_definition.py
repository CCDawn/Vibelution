"""Supported offline competition graph. Loading a snapshot does not install executors."""

from __future__ import annotations

from .definition_registry import (
    WorkflowDefinitionRegistryError,
    registered_definitions,
    resolve_definition_by_version_id,
)
from .models import ActorKind, GateKind, WorkflowDefinition

KAGGLE_OFFLINE_WORKFLOW_ID = "kaggle-offline"
PREPARE = "kaggle_prepare"
VALIDATE = "kaggle_validate"


def _supported(definition: WorkflowDefinition) -> bool:
    if definition.workflowId != KAGGLE_OFFLINE_WORKFLOW_ID:
        return False
    nodes = tuple((node.nodeId, node.actorKind) for node in definition.nodes)
    edges = tuple(
        (edge.fromNodeId, edge.toNodeId, edge.gateKind) for edge in definition.edges
    )
    return (
        nodes == ((PREPARE, ActorKind.SYSTEM), (VALIDATE, ActorKind.SYSTEM))
        and edges == ((PREPARE, VALIDATE, GateKind.AUTO),)
        and not definition.edges[0].requiresHumanAccept
    )


def resolve_offline_definition(version_id: str) -> WorkflowDefinition:
    """Only these system actions may use the catalog-free offline input contract."""
    definition = resolve_definition_by_version_id(version_id)
    if not _supported(definition):
        raise WorkflowDefinitionRegistryError(
            f"Unsupported offline competition definition: {version_id}",
            code="unsupported_kaggle_definition",
        )
    return definition


def offline_definitions() -> tuple[WorkflowDefinition, ...]:
    """Only install supported versions. Unrelated runs must stay usable."""
    return tuple(item for item in registered_definitions() if _supported(item))
