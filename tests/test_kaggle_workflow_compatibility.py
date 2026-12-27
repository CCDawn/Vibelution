"""P0 offline probe of the real workflow, ledger and checkpoint boundaries."""

from __future__ import annotations

import hashlib
import json
import multiprocessing
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from core.research.workflow import definition_registry as definitions
from core.research.workflow.contracts import (
    ActorRef,
    CommandRequest,
    WorkflowCommandKind,
)
from core.research.workflow.contracts._canonical import sha256_hex
from core.research.workflow.contracts.research_scope import (
    scope_hash_for,
    scope_identity_seed,
    scope_locators_for,
)
from core.research.workflow.kaggle_offline_definition import (
    KAGGLE_OFFLINE_WORKFLOW_ID as WORKFLOW,
)
from core.research.workflow.kaggle_offline_definition import (
    PREPARE,
    VALIDATE,
)
from core.research.workflow.models import AgentBindingLayers
from core.web.services.team_workflow.research_runtime import run_creation
from core.web.services.team_workflow.research_runtime.action_registry import (
    AdapterPreflight,
    AdapterResult,
    VerifiedDomainResult,
)
from core.web.services.team_workflow.research_runtime.errors import (
    ResearchWorkflowError,
)
from core.web.services.team_workflow.research_runtime.operator_authorization import (
    server_operator_scope,
)
from core.web.services.team_workflow.research_runtime.runtime_factory import (
    build_workflow_runtime,
)
from tests._support.team_workflow.helpers import (
    _use_fake_local_research_config,
    _use_tmp_project_root,
)

FIXTURES = Path(__file__).parent / "fixtures" / "kaggle"
TEAM = "kaggle-test-team"
LAYOUT = b"id,x,y,angle\n1,0,0,0\n"


def _run_input() -> dict:
    locators = {
        "program": "kaggle",
        "theme": "geometry",
        "campaign": "offline",
        "question": "squares-in-squares",
        "branch": "baseline",
        "agent_id": "kaggle-test",
    }
    identity = dict(**locators, workflow=WORKFLOW, mode="formal")
    digest = scope_hash_for(**identity)
    scope = {
        **scope_identity_seed(**identity),
        "scopeHash": digest,
        **scope_locators_for(**locators, scope_hash=digest),
    }
    return {
        "teamId": TEAM,
        "projectId": "kaggle-probe",
        "questionId": "squares-in-squares",
        "researchScopeEnvelope": scope,
        "researchBriefHash": sha256_hex(scope),
        "datasetRefs": [],
        "metricContract": {"primary": "side", "direction": "minimize"},
        "constraintSnapshot": {"submissionEligible": False},
        "competitionRuleRef": "offline-fixture",
        "competitionRuleVersion": "1",
        "trackAndRubricSnapshot": {"submissionEligible": False},
        "researchObjectiveContract": {
            "competitionSlug": "squares-in-squares",
            "campaignId": "offline",
            "researchProjectId": "kaggle-probe",
        },
        "sourcePolicy": {"offline": True},
        "budgetPolicy": {"maxParallelTasks": 1},
        "stopPolicy": {"maxRounds": 1},
        "environmentSnapshotRef": "local-cpu",
        "modelRoutingPolicy": {"source": "no-model"},
        "evaluationContract": {"correctnessRequired": True},
        "createdBy": "kaggle-test",
    }


class _LayoutAction:
    """Exclusive creates make any duplicate dispatch observable across processes."""

    def __init__(self, root: Path, node: str):
        self.action_kind = "system_action:" + node
        self.layout = root / "layout.csv"
        self.target = self.layout if node == PREPARE else root / "verified.sha256"

    def preflight(self, action):
        return AdapterPreflight(ready=True)

    def execute(self, action):
        data = LAYOUT
        if self.target != self.layout:
            data = self.layout.read_bytes()
            assert data == LAYOUT
            data = hashlib.sha256(data).hexdigest().encode()
        with self.target.open("xb") as output:
            output.write(data)
        return AdapterResult(action_id=action.action_id, outcome="succeeded")

    def verify(self, action, result):
        expected = (
            LAYOUT
            if self.target == self.layout
            else hashlib.sha256(LAYOUT).hexdigest().encode()
        )
        assert self.target.read_bytes() == expected
        return VerifiedDomainResult(
            action_id=action.action_id,
            artifact_receipts=(),
            outcome=result.outcome,
            anchor={"systemActionId": action.action_id},
            budget_receipt=None,
        )


def _create(definition, **changes):
    return run_creation.create_run(
        WORKFLOW,
        workflow_definition=definition,
        run_input={**_run_input(), **changes},
        idempotency_key="kaggle-p0",
        binding_layers=AgentBindingLayers(),
    )["runId"]


def _check_existing_graphs(root: Path, restart: bool) -> None:
    """Cold-open other definitions from the same checkpoint database."""
    from core.research.workflow.definition import (
        build_challenge_cup_workflow_definition,
    )
    from core.research.workflow.operator_optimization_definition import (
        build_operator_definition,
    )
    from core.web.services.team_workflow.research_runtime.checkpoint_lifecycle import (
        latest_checkpoint_id,
        prepare_initial_checkpoint,
    )

    path = str(root / "checkpoints.sqlite")
    for graph in (
        build_challenge_cup_workflow_definition(),
        build_operator_definition(baseline=True),
        build_operator_definition(),
    ):
        marker = root / f"{graph.workflowId}.json"
        if not restart:
            identity = definitions.register_or_resolve(graph)
            checkpoint = prepare_initial_checkpoint(
                path, graph.workflowId, definition=graph
            )
            marker.write_text(
                json.dumps({**identity.to_dict(), "checkpointId": checkpoint})
            )
        else:
            prior = json.loads(marker.read_text())
            pinned = definitions.resolve_definition_for_run_record(prior)
            assert pinned == graph
            assert (
                latest_checkpoint_id(path, graph.workflowId, definition=pinned)
                == prior["checkpointId"]
            )


def _phase(root: Path, restart: bool) -> None:
    with pytest.MonkeyPatch.context() as patch:
        _use_tmp_project_root(root, patch)
        _use_fake_local_research_config(patch)
        patch.setattr(run_creation, "research_workflow_data_root", lambda: root)
        assert not definitions.registered_identities(WORKFLOW)
        if restart:
            prior = json.loads((root / "pinned.json").read_text())
            with pytest.raises(definitions.UnknownWorkflowDefinitionVersion):
                definitions.resolve_definition_for_run_record(prior)
        (identity,) = definitions.bootstrap_definitions_from_dir(FIXTURES)
        _check_existing_graphs(root, restart)
        definition = definitions.resolve_definition_by_version_id(
            identity.workflowVersionId
        )
        if restart:
            assert definitions.resolve_definition_for_run_record(prior) == definition
            with pytest.raises(definitions.WorkflowDefinitionHashMismatch):
                definitions.resolve_definition_for_run_record(
                    {**prior, "structureHash": "0" * 64}
                )
        with closing(
            build_workflow_runtime(
                root / "ledger.sqlite3",
                checkpoint_path=root / "checkpoints.sqlite",
            )
        ) as runtime:
            store = runtime.store
            patch.setattr(run_creation, "get_write_store", lambda: store)
            assert not runtime.readiness_context.adapter_registered(PREPARE)
            for node in (PREPARE, VALIDATE):
                runtime.registry.register(_LayoutAction(root, node))
            run_id = run_creation.run_id_for_create(WORKFLOW, "kaggle-p0")
            assert (store.get_run(run_id) is not None) == restart
            if not restart:
                with pytest.raises(definitions.WorkflowDefinitionHashMismatch):
                    _create(replace(definition, edges=()))
                for changes in (
                    {"projectId": "another-project"},
                    {"constraintSnapshot": {"submissionEligible": True}},
                    {"sourcePolicy": {"offline": False}},
                    {"catalogScope": {"catalogId": "foreign"}},
                ):
                    with pytest.raises(
                        ResearchWorkflowError, match="Invalid offline Kaggle scope"
                    ):
                        _create(definition, **changes)
                assert store.get_run(run_id) is None
            assert _create(definition) == run_id
            record = store.get_run(run_id)
            assert record.workflow_version_id == identity.workflowVersionId
            assert record.structure_hash == identity.structureHash
            if not restart:
                early = runtime.readiness.evaluate(
                    team_id=TEAM,
                    run_id=run_id,
                    node_id=VALIDATE,
                    context=runtime.readiness_context,
                )
                assert "layout_missing" in {b.code for b in early.blockers}
                with server_operator_scope("operator", roles=("operator",)):
                    receipt = runtime.command_service.submit(
                        CommandRequest(
                            command_id="cmd-kaggle",
                            run_id=run_id,
                            team_id=TEAM,
                            command=WorkflowCommandKind.START_NODE,
                            node_id=PREPARE,
                            expected_run_version=1,
                            idempotency_key="start-kaggle",
                            payload={},
                            requested_by=ActorRef("user", "operator"),
                            requested_at_ms=1_750_000_000_000,
                        )
                    )
                assert receipt.status == "accepted", receipt
            else:
                resumed = runtime.coordinator.snapshot(
                    run_id, record.workflow_version_id
                )
                assert resumed["checkpointId"] == prior["checkpointId"]
                assert resumed["pendingAction"]["actionId"] == prior["actionId"]
                assert store.latest_attempt(run_id, PREPARE).status == "succeeded"
                with pytest.raises(ResearchWorkflowError) as exc:
                    _create(definition, stopPolicy={"maxRounds": 2})
                assert exc.value.code == "idempotency_conflict"
            for _ in range(6):
                runtime.graph_worker.run_once(limit=1)
                runtime.adapter_worker.run_once(limit=1)
                runtime.receipt_persistence_worker.run_once(limit=1)
                attempt = store.latest_attempt(run_id, PREPARE)
                if not restart and attempt and attempt.status == "succeeded":
                    break
            events = [event.event_type for event in store.list_events(run_id)]
            assert events.count("run_created") == events.count("command_accepted") == 1
            assert store.latest_attempt(run_id, PREPARE).status == "succeeded"
            snapshot = runtime.coordinator.snapshot(run_id, record.workflow_version_id)
            if not restart:
                assert not (root / "verified.sha256").exists()
                assert snapshot["pendingAction"]["nodeId"] == PREPARE
                assert snapshot["checkpointId"]
                (root / "pinned.json").write_text(
                    json.dumps(
                        {
                            "runId": run_id,
                            "workflowId": record.workflow_id,
                            "workflowVersionId": record.workflow_version_id,
                            "structureHash": record.structure_hash,
                            "checkpointId": snapshot["checkpointId"],
                            "actionId": snapshot["pendingAction"]["actionId"],
                        }
                    )
                )
                return
            assert store.latest_attempt(run_id, VALIDATE).status == "succeeded"
            assert events.count("node_succeeded") == 2
            assert events.count("run_succeeded") == 1
            assert sorted(a.node_id for a in store.list_attempts(run_id)) == [
                PREPARE,
                VALIDATE,
            ]
            final = store.get_run(run_id)
            assert final.status == "succeeded"
            assert (final.completion_kind, final.terminal_reason) == (
                "offline_validation",
                "layout_verified",
            )
            actions = store.read(
                lambda repo: repo.execute(
                    "SELECT action_kind, status FROM outbox_actions WHERE run_id = ?",
                    (run_id,),
                ).fetchall()
            )
            assert not any("delivery" in kind for kind, _ in actions)
            assert not any(status == "failed" for _, status in actions)
            assert snapshot["pendingAction"] is None, [tuple(row) for row in actions]
            assert not snapshot["nextNodeIds"]
            assert (root / "verified.sha256").read_text() == hashlib.sha256(
                LAYOUT
            ).hexdigest()


def test_kaggle_workflow_cold_restart(tmp_path: Path) -> None:
    for restart in (False, True):
        process = multiprocessing.get_context("spawn").Process(
            target=_phase, args=(tmp_path, restart)
        )
        process.start()
        process.join(timeout=60)
        if process.is_alive():
            process.kill()
            process.join()
            pytest.fail(f"Workflow timed out (restart={restart})")
        assert process.exitcode == 0, f"Workflow failed (restart={restart})"
