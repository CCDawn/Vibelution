"""Internal U2 bridge to the formal workflow Ledger and SYSTEM adapters."""

from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from core.infrastructure.file_lock import cross_process_file_lock
from core.research.workflow import autonomous_round_definition as definition
from core.research.workflow.contracts import (
    ActorRef,
    CommandRequest,
    PendingAction,
    WorkflowCommandKind,
    WorkflowRunInputSnapshot,
)
from core.research.workflow.contracts._canonical import sha256_hex
from core.research.workflow.models import ActorKind

from .action_registry import AdapterPreflight, AdapterResult, VerifiedDomainResult
from .artifact_readback_registry import build_canonical_ref, read_domain_artifact
from .errors import ResearchWorkflowError
from .formal_read_runtime import get_formal_read_store
from .formal_write_runtime import get_command_service, get_write_store
from .operator_authorization import server_operator_scope
from .paths import research_workflow_data_root
from .run_lifecycle import run_id_for_create
from .workflow_artifact_store import (
    load_workflow_artifact_payload,
    put_workflow_artifact,
)

# Only the U2 service bridge binds this capability. HTTP server operator roles
# and fields in a command payload cannot authorize autonomous round writes.
_ROUND_WRITE: ContextVar[tuple[str, str, str] | None] = ContextVar(
    "autonomous_round_write", default=None,
)


class RoundStagePending(RuntimeError):
    """The U2 stage needs another poll of the same durable adapter action."""


@contextmanager
def _round_write(team_id: str, run_id: str, operation: str):
    token = _ROUND_WRITE.set((team_id, run_id, operation))
    try:
        yield
    finally:
        _ROUND_WRITE.reset(token)


def round_write_authorized(team_id: str, run_id: str, operation: str) -> bool:
    return _ROUND_WRITE.get() == (team_id, run_id, operation)


def _launch_key(team_id: str, project_id: str, round_number: int) -> str:
    return "autonomous-round-" + sha256_hex([team_id, project_id, round_number])


def round_id(*, team_id: str, project_id: str, round_number: int, plan_hash: str) -> str:
    definition.round_input(
        team_id=team_id, project_id=project_id, round_number=round_number, plan_hash=plan_hash,
    )
    return run_id_for_create(definition.WORKFLOW_ID, _launch_key(team_id, project_id, round_number))


def start_round(*, team_id: str, project_id: str, round_number: int, plan_hash: str) -> str:
    """Start or recover the round selected by the caller's authorized U2 record."""
    from .run_creation import create_run

    inputs = definition.round_input(
        team_id=team_id, project_id=project_id, round_number=round_number, plan_hash=plan_hash,
    )
    launch_key = _launch_key(team_id, project_id, round_number)
    run_id = run_id_for_create(definition.WORKFLOW_ID, launch_key)
    store = get_write_store()
    # Checkpoint preparation precedes the Ledger insert. Serialize same-round
    # callers so a concurrent create cannot reset a checkpoint already in use.
    with cross_process_file_lock(research_workflow_data_root() / "round-launch" / run_id):
        with _round_write(team_id, run_id, "create"):
            create_run(definition.WORKFLOW_ID, run_input=inputs, idempotency_key=launch_key)
        run = store.get_run(run_id)
        if run is None:
            raise ResearchWorkflowError("Autonomous round is missing", code="run_not_found")
        _round_run_input(run)
        if run.status == "created":
            _submit(run, WorkflowCommandKind.START_NODE, node_id=definition.STAGES[0], key=launch_key)
    return run_id


def _scoped_run(store, team_id: str, run_id: str):
    run = store.get_run(run_id)
    if run is not None and run.team_id == team_id and run.workflow_id == definition.WORKFLOW_ID:
        return run
    return None


def round_status(team_id: str, run_id: str) -> str:
    run = _scoped_run(get_formal_read_store(), team_id, run_id)
    return run.status if run is not None else ""


def retry_round(team_id: str, run_id: str) -> str:
    """Retry the current blocked node or resume scheduling on a paused run."""
    return _control_round(team_id, run_id, WorkflowCommandKind.RETRY_NODE)


def cancel_round(team_id: str, run_id: str) -> str:
    """Settle the formal run; the U2 service owns native turn cleanup."""
    return _control_round(team_id, run_id, WorkflowCommandKind.CANCEL_RUN)


def _control_round(team_id: str, run_id: str, command: WorkflowCommandKind) -> str:
    store = get_write_store()
    if _scoped_run(store, team_id, run_id) is None:
        return ""
    with cross_process_file_lock(research_workflow_data_root() / "round-launch" / run_id):
        run = _scoped_run(store, team_id, run_id)
        if run is None:
            return ""
        _round_run_input(run)
        node_id = ""
        if command == WorkflowCommandKind.RETRY_NODE:
            if run.status == "paused":
                command = WorkflowCommandKind.RESUME_RUN
            elif run.status == "blocked":
                node_id = run.active_node_id
            else:
                return run.status
        elif run.status in {"cancelled", "succeeded", "failed", "archived"}:
            return run.status
        _submit(run, command, node_id=node_id, key=f"{command.value}-{run.run_version}")
        return store.get_run(run_id).status


def _submit(run, command: WorkflowCommandKind, *, node_id: str, key: str) -> None:
    with (
        _round_write(run.team_id, run.run_id, command.value),
        server_operator_scope(definition.INTERNAL_ACTOR, roles=("operator",)),
    ):
        receipt = get_command_service().submit(CommandRequest(
            command_id=f"cmd-{run.run_id}-{key}",
            run_id=run.run_id,
            team_id=run.team_id,
            command=command,
            node_id=node_id,
            expected_run_version=run.run_version,
            idempotency_key=key,
            payload={},
            requested_by=ActorRef("system", definition.INTERNAL_ACTOR),
            requested_at_ms=run.updated_at_ms,
        ))
    if receipt.status != "accepted":
        raise ResearchWorkflowError(
            "Autonomous round command refused", code="autonomous_round_command_refused",
        )


def _round_run_input(run: Any) -> WorkflowRunInputSnapshot:
    canonical_definition = definition.round_definition()
    if run is None or (
        run.workflow_id, run.workflow_version_id, run.structure_hash
    ) != (definition.WORKFLOW_ID, definition.VERSION_ID, canonical_definition.structureHash):
        raise ValueError("Invalid autonomous round run definition")
    raw = json.loads(run.input_snapshot_json)
    inputs = WorkflowRunInputSnapshot.from_dict(raw)
    expected_run_id = run_id_for_create(definition.WORKFLOW_ID, _launch_key(
        inputs.teamId, inputs.projectId, inputs.researchObjectiveContract["roundNumber"],
    ))
    if (
        (inputs.teamId, inputs.projectId, inputs.questionId, expected_run_id)
        != (run.team_id, run.project_id, run.question_id, run.run_id)
        or inputs.snapshotHash != raw.get("snapshotHash")
        or inputs.snapshotHash != run.input_snapshot_hash
    ):
        raise ValueError("Autonomous round input snapshot does not match the run")
    return inputs


def round_input_valid(run: Any, team_id: str) -> bool:
    from core.research.workflow.definition_registry import (
        WorkflowDefinitionRegistryError,
    )

    try:
        return _round_run_input(run).teamId == team_id
    except (ValueError, TypeError, KeyError, WorkflowDefinitionRegistryError):
        return False


def install_round_adapters(registry, store) -> None:
    for stage in definition.STAGES:
        registry.register(_RoundAdapter(store, stage))


class _RoundAdapter:
    def __init__(self, store, stage: str) -> None:
        self.store = store
        self.stage = stage
        self.action_kind = f"system_action:{stage}"

    def _scope(self, action: PendingAction) -> dict[str, Any]:
        run = self.store.get_run(action.run_id)
        inputs = _round_run_input(run)
        attempt = self.store.latest_attempt(run.run_id, self.stage)
        if (
            action.actor_kind != ActorKind.SYSTEM
            or action.node_id != self.stage
            or action.action_kind != self.action_kind
            or action.input_snapshot_hash != inputs.snapshotHash
            or attempt is None
            or attempt.status not in {"dispatching", "running"}
            or (attempt.node_run_id, attempt.attempt) != (action.node_run_id, action.attempt)
            or attempt.pending_action_id != action.action_id
        ):
            raise ValueError("Autonomous round action does not match the current attempt")
        return {
            "team_id": inputs.teamId,
            "project_id": inputs.projectId,
            "round_number": inputs.researchObjectiveContract["roundNumber"],
            "plan_hash": inputs.researchObjectiveContract["planHash"],
            "stage": self.stage,
            "run_id": run.run_id,
        }

    def preflight(self, action: PendingAction) -> AdapterPreflight:
        self._scope(action)
        return AdapterPreflight(ready=True)

    def execute(self, action: PendingAction) -> AdapterResult:
        from ..autonomous.formal import advance_stage

        digest = advance_stage(**self._scope(action))
        if digest is None:
            raise RoundStagePending()
        if not isinstance(digest, str) or not digest.strip():
            raise ValueError("Autonomous round stage returned an invalid digest")
        return AdapterResult(
            action_id=action.action_id, outcome="succeeded",
            anchor={"stageDigest": digest},
        )

    def verify(self, action: PendingAction, result: AdapterResult) -> VerifiedDomainResult:
        from ..autonomous.formal import stage_receipt

        scope = self._scope(action)
        digest = (result.anchor or {}).get("stageDigest")
        if result.action_id != action.action_id or not digest or stage_receipt(**scope) != digest:
            raise ValueError("Autonomous round stage receipt mismatch")

        team_id, run_id = scope["team_id"], scope["run_id"]
        kind = definition.RECEIPT_KIND
        payload = {
            "inputSnapshotHash": action.input_snapshot_hash,
            "stage": self.stage,
            "stageDigest": digest,
        }
        put_workflow_artifact(
            team_id, kind=kind, workflow_run_id=run_id,
            artifact_identity=action.action_id, payload=payload,
        )
        artifact = load_workflow_artifact_payload(
            kind, team_id=team_id, authority_run_id=run_id,
            workflow_run_id=run_id, record_id=action.action_id,
        )
        if artifact is None or artifact["payload"] != payload:
            raise ValueError("Autonomous round receipt artifact does not match the stage")
        ref = build_canonical_ref(
            kind=kind, team_id=team_id, authority_run_id=run_id, content_hash=sha256_hex(artifact),
        )
        readback = read_domain_artifact(ref)
        if readback is None:
            raise ValueError("Autonomous round receipt artifact failed scoped read-back")
        return VerifiedDomainResult(
            action_id=action.action_id,
            artifact_receipts=({
                "artifactType": kind,
                "canonicalRef": ref,
                "sha256": readback.content_hash,
                "version": readback.version,
                "domainRevision": readback.domain_revision,
            },),
            anchor={"systemActionId": action.action_id},
            budget_receipt=None,
            outcome="succeeded",
        )
