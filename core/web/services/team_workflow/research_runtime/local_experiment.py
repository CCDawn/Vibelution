"""Internal launch and system adapters for the pinned local CPU experiment."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import zlib
from collections.abc import Mapping
from typing import Any

from core.research.workflow.contracts import (
    ActorRef,
    CommandRequest,
    WorkflowCommandKind,
    WorkflowRunInputSnapshot,
)
from core.research.workflow.contracts._canonical import sha256_hex
from core.research.workflow.experiment_definition import (
    EXECUTE,
    EXPERIMENT_KIND,
    OUTPUT_KIND,
    RESULT_KIND,
    VERIFY,
    WORKFLOW_ID,
    experiment_definition,
    experiment_input,
)
from core.research.workflow.models import ActorKind

from .action_registry import AdapterPreflight, AdapterResult, VerifiedDomainResult
from .artifact_readback_registry import build_canonical_ref, read_domain_artifact
from .errors import ResearchWorkflowError
from .formal_write_runtime import get_command_service, get_write_store
from .operator_authorization import require_privileged_server_operator
from .run_catalog import catalog_dict_from_run
from .workflow_artifact_store import (
    load_workflow_artifact_payload,
    put_workflow_artifact,
)

_LAUNCH_LOCK = threading.Lock()
_DATA_ROW = b"sample,group,value\nalpha,test,13\nbeta,control,21\n"


def start_experiment(
    *,
    team_id: str,
    project_id: str,
    experiment_id: str,
    idempotency_key: str,
    repetitions: int = 128,
) -> dict[str, Any]:
    """Launch in the configured workflow runtime. The caller authorizes the team scope."""
    from .run_creation import create_run

    actor = require_privileged_server_operator(command="start_research_experiment")
    if (
        not isinstance(idempotency_key, str)
        or not 1 <= len(idempotency_key) <= 128
        or idempotency_key != idempotency_key.strip()
    ):
        raise ValueError("Experiment idempotency key must contain 1–128 characters")
    inputs = experiment_input(
        team_id=team_id,
        project_id=project_id,
        experiment_id=experiment_id,
        repetitions=repetitions,
        operator_id=actor.operator_id,
    )
    key = "experiment-" + sha256_hex([team_id, idempotency_key])
    store = get_write_store()
    commands = get_command_service()
    # Initial checkpoint creation precedes the ledger insert. Serialize launches
    # so a concurrent replay cannot reset a thread already advancing.
    with _LAUNCH_LOCK:
        created = create_run(WORKFLOW_ID, run_input=inputs, idempotency_key=key)
        run = store.get_run(created["runId"])
        if run is None:
            raise ResearchWorkflowError("Experiment could not be read", code="run_not_found")
        if run.status == "created":
            receipt = commands.submit(CommandRequest(
                command_id=f"cmd-{key}",
                run_id=run.run_id,
                team_id=team_id,
                command=WorkflowCommandKind.START_NODE,
                node_id=EXECUTE,
                expected_run_version=run.run_version,
                idempotency_key=key,
                payload={},
                requested_by=ActorRef("user", actor.operator_id),
                requested_at_ms=run.created_at_ms,
            ))
            if receipt.status != "accepted":
                raise ResearchWorkflowError(
                    f"Experiment start refused: {receipt.problem}", code="experiment_start_refused",
                )
        return catalog_dict_from_run(store.get_run(run.run_id))


def experiment_run_input(run: Any) -> WorkflowRunInputSnapshot:
    definition = experiment_definition()
    if run is None or (
        run.workflow_id != WORKFLOW_ID
        or run.structure_hash != definition.structureHash
    ):
        raise ValueError("Invalid experiment run definition")
    raw = json.loads(run.input_snapshot_json)
    inputs = WorkflowRunInputSnapshot.from_dict(raw)
    if (
        (inputs.teamId, inputs.projectId, inputs.questionId, inputs.workflowVersionId)
        != (run.team_id, run.project_id, run.question_id, run.workflow_version_id)
        or inputs.snapshotHash != raw.get("snapshotHash")
        or inputs.snapshotHash != run.input_snapshot_hash
    ):
        raise ValueError("Experiment input snapshot does not match the run")
    return inputs


def install_experiment_adapters(registry: Any, store: Any) -> None:
    registry.register(_ExperimentAdapter(store, EXECUTE, OUTPUT_KIND))
    registry.register(_ExperimentAdapter(store, VERIFY, RESULT_KIND))


class _ExperimentAdapter:
    def __init__(self, store: Any, node_id: str, kind: str) -> None:
        self.store = store
        self.node_id = node_id
        self.kind = kind
        self.action_kind = f"system_action:{node_id}"

    def _read_inputs(self, action):
        run = self.store.get_run(action.run_id)
        inputs = experiment_run_input(run)
        if (
            action.actor_kind != ActorKind.SYSTEM
            or action.node_id != self.node_id
            or action.action_kind != self.action_kind
            or action.input_snapshot_hash != inputs.snapshotHash
        ):
            raise ValueError("Experiment action does not match the run")
        attempt = self.store.latest_attempt(run.run_id, self.node_id)
        if attempt is None or attempt.node_run_id != action.node_run_id or attempt.attempt != action.attempt:
            raise ValueError("Experiment action does not match the current attempt")
        return run, _DATA_ROW * inputs.researchObjectiveContract["repetitions"]

    def preflight(self, action) -> AdapterPreflight:
        self._read_inputs(action)
        return AdapterPreflight(ready=True)

    def execute(self, action) -> AdapterResult:
        run, expected = self._read_inputs(action)
        if self.node_id == EXECUTE:
            compressed = zlib.compress(expected, level=6)
            payload = {
                "encoding": "zlib+base64",
                "compressed": base64.b64encode(compressed).decode("ascii"),
            }
        else:
            payload = self._verified_metrics(run, expected)
        put_workflow_artifact(
            run.team_id,
            kind=self.kind,
            workflow_run_id=run.run_id,
            artifact_identity=action.action_id,
            payload={"inputSnapshotHash": run.input_snapshot_hash, **payload},
        )
        return AdapterResult(action_id=action.action_id, outcome="succeeded")

    def verify(self, action, result) -> VerifiedDomainResult:
        run, expected = self._read_inputs(action)
        artifact = load_workflow_artifact_payload(
            self.kind, team_id=run.team_id, authority_run_id=run.run_id,
            workflow_run_id=run.run_id, record_id=action.action_id,
        )
        if result.action_id != action.action_id or artifact is None:
            raise ValueError("Experiment artifact is missing")
        payload = _snapshot_payload(run, artifact)
        if self.node_id == EXECUTE:
            _compressed_bytes(payload, len(expected))
        elif payload != {
            "inputSnapshotHash": run.input_snapshot_hash, **self._verified_metrics(run, expected),
        }:
            raise ValueError("Experiment result differs from independent verification")
        ref = build_canonical_ref(
            kind=self.kind, team_id=run.team_id,
            authority_run_id=run.run_id, content_hash=sha256_hex(artifact),
        )
        readback = read_domain_artifact(ref)
        if readback is None:
            raise ValueError("Experiment artifact failed scoped read-back")
        return VerifiedDomainResult(
            action_id=action.action_id,
            artifact_receipts=({
                "artifactType": self.kind,
                "canonicalRef": ref,
                "sha256": readback.content_hash,
                "version": readback.version,
                "domainRevision": readback.domain_revision,
            },),
            outcome="succeeded",
            anchor={"systemActionId": action.action_id},
            budget_receipt=None,
        )

    def _verified_metrics(self, run, expected: bytes) -> dict[str, Any]:
        def upstream_receipts(repo):
            handoffs = repo.list_handoffs_for_node(run.run_id, VERIFY)
            return [
                repo.get_artifact_receipt(receipt_id)
                for handoff in handoffs
                if (
                    handoff[2] == f"{EXECUTE}->{VERIFY}"
                    and handoff[7] == run.input_snapshot_hash
                    and handoff[8] == "accepted"
                )
                for receipt_id in repo.list_handoff_receipts(handoff[0])
            ]

        payload, artifact_ref = _read_receipted_payload(
            run, OUTPUT_KIND, self.store.read(upstream_receipts),
        )
        compressed = _compressed_bytes(payload, len(expected))
        decoder = zlib.decompressobj()
        decoded = decoder.decompress(compressed, len(expected) + 1)
        if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail or decoded != expected:
            raise ValueError("Decoded experiment output does not match the fixed dataset")
        return {
            "experimentKind": EXPERIMENT_KIND,
            "inputBytes": len(expected),
            "compressedBytes": len(compressed),
            "decodedBytes": len(decoded),
            "inputSha256": hashlib.sha256(expected).hexdigest(),
            "compressedSha256": hashlib.sha256(compressed).hexdigest(),
            "decodedSha256": hashlib.sha256(decoded).hexdigest(),
            "outputArtifactRef": artifact_ref,
            "verified": True,
        }


def _compressed_bytes(payload: Mapping[str, Any], input_size: int) -> bytes:
    encoded = payload.get("compressed")
    if payload.get("encoding") != "zlib+base64" or not isinstance(encoded, str):
        raise ValueError("Invalid compressed experiment output")
    # Generous limit above zlib's worst-case expansion for this bounded dataset.
    limit = input_size + 256
    if len(encoded) > 4 * ((limit + 2) // 3):
        raise ValueError("Compressed experiment output exceeds its size limit")
    compressed = base64.b64decode(encoded, validate=True)
    if not compressed or len(compressed) > limit:
        raise ValueError("Invalid compressed experiment size")
    return compressed


def _snapshot_payload(run, artifact):
    payload = artifact["payload"]
    if payload.get("inputSnapshotHash") != run.input_snapshot_hash:
        raise ValueError("Experiment artifact belongs to a different input")
    return payload


def _read_receipted_payload(run, kind, receipts):
    matching = [
        row for row in receipts
        if row and row[1] == run.run_id and row[3] == run.team_id and row[4] == kind and row[9]
    ]
    if len(matching) != 1:
        raise ValueError("Expected exactly one scoped experiment artifact receipt")
    receipt = matching[0]
    digest = receipt[7]
    ref = build_canonical_ref(
        kind=kind, team_id=run.team_id, authority_run_id=run.run_id, content_hash=digest,
    )
    if json.loads(receipt[5]).get("canonicalRef") != ref:
        raise ValueError("Experiment artifact receipt scope mismatch")
    artifact = load_workflow_artifact_payload(
        kind, team_id=run.team_id, authority_run_id=run.run_id,
        workflow_run_id=run.run_id, content_hash=digest,
    )
    if artifact is None:
        raise ValueError("Receipted experiment artifact is unavailable")
    return _snapshot_payload(run, artifact), ref


def get_experiment_result(*, team_id: str, run_id: str) -> dict[str, Any] | None:
    """Read only a completed, receipted result for the caller-authorized team."""
    from .formal_read_runtime import get_formal_read_store

    store = get_formal_read_store()
    run = store.get_run(run_id)
    if run is None or run.team_id != team_id or run.workflow_id != WORKFLOW_ID:
        raise ResearchWorkflowError("Experiment not found in team scope", code="run_not_found")
    if run.status != "succeeded":
        return None
    experiment_run_input(run)
    receipts = store.read(lambda repo: repo.list_artifact_receipts_for_run(run_id))
    payload, ref = _read_receipted_payload(run, RESULT_KIND, receipts)
    return {**payload, "canonicalRef": ref}
