"""Each native Squares promotion requires a completed, versioned offline review.

The campaign owns the time-limited grant. The existing workflow pump alone
executes the two read-only review actions, including after a cold restart.
"""

from __future__ import annotations

import json
from pathlib import Path

from core.infrastructure.canonical_json import sha256_hex
from core.research.kaggle import squares
from core.research.workflow import definition_registry as definitions
from core.research.workflow.contracts import (
    ActorRef,
    CommandRequest,
    WorkflowCommandKind,
)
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
    resolve_offline_definition,
)
from core.research.workflow.models import AgentBindingLayers

from ..research_runtime import run_creation
from ..research_runtime.action_registry import (
    AdapterPreflight,
    AdapterResult,
    VerifiedDomainResult,
)
from ..research_runtime.errors import ResearchWorkflowError
from ..research_runtime.operator_authorization import (
    local_control_operator,
    require_server_operator,
    server_operator_scope,
)
from . import results
from .jobs import KaggleJobs
from .workspace import TEAM


def load_definition():
    identities = definitions.bootstrap_definitions_from_dir(
        Path(__file__).with_name("definitions")
    )
    (identity,) = [
        d
        for d in identities
        if resolve_offline_definition(d.workflowVersionId).schemaVersion == "1.1.0"
    ]
    return resolve_offline_definition(identity.workflowVersionId)


def install_actions(runtime):
    for node in (PREPARE, VALIDATE):
        runtime.registry.register(_Review(runtime.store, node))


class _Review:
    def __init__(self, store, node):
        self.store, self.node = store, node
        self.action_kind = "system_action:" + node

    def preflight(self, action):
        return AdapterPreflight(ready=True)

    def _check(self, action):
        run = self.store.get_run(action.run_id)
        if (
            not run
            or run.workflow_id != WORKFLOW
            or run.team_id != TEAM
            or run.question_id != squares.SLUG
            or self.node != action.node_id
        ):
            raise ValueError("Invalid Kaggle review identity")
        ctx = json.loads(run.input_snapshot_json)["researchObjectiveContract"]
        actor = local_control_operator()
        if actor.operator_id != ctx["authorizedBy"]:
            raise PermissionError("Kaggle review operator changed")
        with server_operator_scope(actor.operator_id, roles=actor.roles):
            queue = KaggleJobs(run.team_id, run.project_id, ctx["campaignId"])
            job = queue._job(ctx["jobId"])
            receipt, report = results.review(queue.batch, queue.ledger, job)
            if (
                job["artifactManifestHash"] != ctx["manifest"]
                or receipt["snapshotId"] != ctx["snapshotId"]
                or receipt["codeSha256"] != ctx["codeSha256"]
                or receipt["initialLayoutSha256"] != ctx["initialLayoutSha256"]
            ):
                raise ValueError("Kaggle review inputs changed")
            if self.node == VALIDATE:
                raw = queue.batch.read_artifact(
                    team_id=run.team_id,
                    job_id=job["jobId"],
                    artifact_id=receipt["csvArtifactId"],
                )
                if squares.evaluate(raw) != report:
                    raise ValueError("Kaggle candidate failed independent verification")

    def execute(self, action):
        self._check(action)
        return AdapterResult(action_id=action.action_id, outcome="succeeded")

    def verify(self, action, result):
        self._check(action)
        return VerifiedDomainResult(
            action_id=action.action_id,
            artifact_receipts=(),
            outcome=result.outcome,
            anchor={"systemActionId": action.action_id},
            budget_receipt=None,
        )


def _input(q, state, job):
    pending = state["pending"]
    locators = {
        "program": "kaggle",
        "theme": "geometry",
        "campaign": q.campaign,
        "question": squares.SLUG,
        "branch": job["jobId"],
        "agent_id": state["nativeBinding"]["agentId"],
    }
    identity = dict(**locators, workflow=WORKFLOW, mode="formal")
    digest = scope_hash_for(**identity)
    scope = {
        **scope_identity_seed(**identity),
        "scopeHash": digest,
        **scope_locators_for(**locators, scope_hash=digest),
    }
    context = {
        "competitionSlug": squares.SLUG,
        "researchProjectId": q.project,
        "campaignId": q.campaign,
        "jobId": job["jobId"],
        "manifest": job["artifactManifestHash"],
        "snapshotId": state["snapshotId"],
        "authorizedBy": state["authorizedBy"],
        "codeSha256": pending["codeSha256"],
        "initialLayoutSha256": pending["input"],
        "seriesId": state["runId"],
    }
    return {
        "teamId": q.team,
        "projectId": q.project,
        "questionId": squares.SLUG,
        "researchScopeEnvelope": scope,
        "researchBriefHash": sha256_hex(context),
        "datasetRefs": [],
        "metricContract": {"primary": "side", "direction": "minimize"},
        "constraintSnapshot": {"submissionEligible": False},
        "competitionRuleRef": state["snapshotId"],
        "competitionRuleVersion": squares.EVALUATOR,
        "trackAndRubricSnapshot": {"submissionEligible": False},
        "researchObjectiveContract": context,
        "sourcePolicy": {"offline": True},
        "budgetPolicy": {"maxParallelTasks": 1},
        "stopPolicy": {"maxRounds": 1},
        "environmentSnapshotRef": "local-cpu",
        "modelRoutingPolicy": {"source": "no-model"},
        "evaluationContract": {"correctnessRequired": True},
        "createdBy": state["authorizedBy"],
    }


def ensure_verified(q, state, job):
    from ..research_runtime.runtime_factory import production_workflow_runtime

    runtime = production_workflow_runtime()
    actor = require_server_operator()
    if not runtime or actor.operator_id != state["authorizedBy"] or q.team != TEAM:
        raise ValueError("Kaggle verification unavailable")
    payload = _input(q, state, job)
    key = "kg-review-" + sha256_hex(
        [q.team, q.project, q.campaign, state["runId"], job["jobId"]]
    )
    try:
        run_id = run_creation.run_id_for_create(WORKFLOW, key)
        run = runtime.store.get_run(run_id)
        if run is None:
            run_creation.create_run(
                WORKFLOW,
                workflow_definition=load_definition(),
                run_input=payload,
                idempotency_key=key,
                binding_layers=AgentBindingLayers(),
            )
            run = runtime.store.get_run(run_id)
        if (
            not run
            or json.loads(run.input_snapshot_json)["researchObjectiveContract"]
            != payload["researchObjectiveContract"]
        ):
            raise ValueError("Kaggle verification mismatch")
        if run.status == "created":
            receipt = runtime.command_service.submit(
                CommandRequest(
                    command_id="cmd-" + key,
                    run_id=run_id,
                    team_id=q.team,
                    command=WorkflowCommandKind.START_NODE,
                    node_id=PREPARE,
                    expected_run_version=1,
                    idempotency_key=key,
                    payload={},
                    requested_by=ActorRef("user", actor.operator_id),
                    requested_at_ms=run.created_at_ms,
                )
            )
            if receipt.status != "accepted":
                raise ValueError("Kaggle verification start refused")
        if run.status == "succeeded":
            return run_id
        if run.status in {"failed", "cancelled", "blocked", "stopped"}:
            raise ValueError("Kaggle verification failed")
        return None
    except ResearchWorkflowError as exc:
        raise ValueError("Kaggle verification unavailable") from exc
