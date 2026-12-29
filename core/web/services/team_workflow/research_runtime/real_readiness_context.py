"""Production DomainReadinessContext implementation (P1-3 / T5.1-3).

Reads the frozen run input snapshot from the Workflow Ledger and queries the
real domain authorities via readiness_providers. service_overrides remain
unit-test only and must not be required for production composition.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from core.research.workflow.definition import (
    CHALLENGE_CUP_WORKFLOW_ID,
    build_challenge_cup_workflow_definition,
)
from core.research.workflow.ledger import WorkflowLedgerStore
from core.research.workflow.models import ActorKind

from . import readiness_providers
from .budget_authority_adapter import _policy_limits, _stage_admitted_tokens, stage_for_node
from .human_gate_artifacts import canonical_sha256
from .smoke_release_artifact import smoke_observation_is_releasable
from .readiness.common import (
    BudgetLimitsSnapshot,
    HandoffSnapshot,
)


class RealDomainReadinessContext:
    """Ledger-backed domain context; tests may inject overrides."""

    def __init__(
        self,
        store: WorkflowLedgerStore,
        *,
        adapter_registry: Any | None = None,
        service_overrides: Mapping[str, Any] | None = None,
    ) -> None:
        self._store = store
        self._registry = adapter_registry
        self._overrides = dict(service_overrides or {})

    # --------------------------------------------------------- run access

    def _run(self, run_id: str) -> Any:
        return self._store.get_run(run_id)

    def _input_snapshot(self, run_id: str) -> dict[str, Any]:
        run = self._run(run_id)
        if run is None or not run.input_snapshot_json:
            return {}
        try:
            snapshot = json.loads(run.input_snapshot_json)
        except (TypeError, ValueError):
            return {}
        return snapshot if isinstance(snapshot, dict) else {}

    def _query(self, key: str, *args: Any) -> Any:
        if key in self._overrides:
            fn = self._overrides[key]
            return fn(*args) if callable(fn) else fn
        return None

    def _artifact(self, kind: str, team_id: str, run_id: str) -> dict[str, Any] | None:
        snapshot = self._input_snapshot(run_id)
        authority_run_id = str(snapshot.get("sourceCollectionRunId") or run_id).strip()
        return _artifact_payload(
            kind,
            team_id,
            run_id,
            authority_run_id=authority_run_id,
        )

    # ---------------------------------------------------- protocol methods

    def operator_campaign_state(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        from ..operator_optimization.store import read_campaign
        from ..operator_optimization.budget import budget_summary

        snapshot = self._input_snapshot(run_id)
        objective = snapshot.get("researchObjectiveContract") or {}
        if objective.get("kind") != "operator_optimization" or snapshot.get("teamId") != team_id:
            return None
        try:
            campaign = read_campaign(team_id, objective["researchProjectId"], objective["optimizationCampaignId"])
        except (FileNotFoundError, ValueError):
            return None
        # Environment/protocol must be pinned by a verified setup, never inferred
        # from an environment label or client-supplied boolean.
        from .artifact_readback_registry import load_scoped_artifact_payload
        environment = load_scoped_artifact_payload("operator_environment", team_id=team_id,
            authority_run_id=run_id, workflow_run_id=run_id)
        protocol = load_scoped_artifact_payload("operator_measurement_protocol", team_id=team_id,
            authority_run_id=run_id, workflow_run_id=run_id)
        expected_protocol_hash = (snapshot.get("evaluationContract") or {}).get("protocolArtifactHash")
        return {"campaign": campaign.model_dump(mode="json"),
                "budgetSummary": budget_summary(campaign),
                "environmentVerified": bool(environment and canonical_sha256(environment) == snapshot.get("environmentSnapshotRef")),
                "protocolFrozen": bool(protocol and canonical_sha256(protocol) == expected_protocol_hash)}

    def domain_revision_vector(self, team_id: str, run_id: str) -> Mapping[str, str]:
        override = self._query("domain_revision_vector", team_id, run_id)
        if override is not None:
            return dict(override)
        from core.research.workflow.autonomous_round_definition import WORKFLOW_ID as ROUND_WORKFLOW_ID
        from core.research.workflow.experiment_definition import WORKFLOW_ID

        run = self._run(run_id)
        if getattr(run, "workflow_id", None) in {WORKFLOW_ID, ROUND_WORKFLOW_ID}:
            return {"input_snapshot": run.input_snapshot_hash}
        vector = dict(readiness_providers.build_domain_revision_vector(
            team_id,
            run_id,
            input_snapshot=self._input_snapshot(run_id),
            ledger_store=self._store,
        ))
        objective = self._input_snapshot(run_id).get("researchObjectiveContract") or {}
        if objective.get("kind") == "operator_optimization":
            state = self.operator_campaign_state(team_id, run_id)
            vector["operatorCampaign"] = str(state["campaign"]["revision"]) if state else "missing"
        return vector

    def question_snapshot(
        self,
        team_id: str,
        question_id: str,
        *,
        run_id: str | None = None,
    ) -> Mapping[str, Any] | None:
        snapshot = self._query("question_snapshot", team_id, question_id)
        if snapshot is not None:
            return snapshot
        preferred = str(run_id or "").strip()
        candidate_run_ids = ([preferred] if preferred else _run_ids_for(self._store, team_id))
        for candidate_run_id in candidate_run_ids:
            from ..operator_optimization.knowledge_budget_runtime import is_operator_knowledge_run, knowledge_lineage

            if is_operator_knowledge_run(self._store, candidate_run_id):
                attempt = self._store.latest_attempt(candidate_run_id, "source_finding")
                if attempt is None:
                    continue
                child, _, _, _, request = self._store.read(
                    lambda repo: knowledge_lineage(repo, candidate_run_id, attempt.node_run_id))
                if child.team_id == team_id and child.question_id == question_id:
                    return {"questionId": question_id, "question": "\n".join(request.evidenceGaps),
                        "operatorKnowledgeRequest": request.model_dump(mode="json"), "runId": child.run_id}
                continue
            run_snapshot = self._input_snapshot(candidate_run_id)
            objective = run_snapshot.get("researchObjectiveContract") or {}
            if str(objective.get("question") or "") and str(
                run_snapshot.get("questionId") or ""
            ) == str(question_id):
                return {
                    "questionId": question_id,
                    "question": str(objective.get("question") or ""),
                    "fromInputSnapshot": True,
                    "runId": candidate_run_id,
                }
        return None

    def candidate_stats(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        override = self._query("candidate_stats", team_id, run_id)
        if override is not None:
            return override
        return readiness_providers.fetch_candidate_stats(
            team_id,
            run_id,
            input_snapshot=self._input_snapshot(run_id),
        )

    def evidence_cards_stats(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        override = self._query("evidence_cards_stats", team_id, run_id)
        if override is not None:
            return override
        return readiness_providers.fetch_evidence_cards_stats(
            team_id,
            run_id,
            input_snapshot=self._input_snapshot(run_id),
        )

    def evidence_graph_stats(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        override = self._query("evidence_graph_stats", team_id, run_id)
        if override is not None:
            return override
        return readiness_providers.fetch_evidence_graph_stats(
            team_id,
            run_id,
            input_snapshot=self._input_snapshot(run_id),
        )

    def knowledge_package_draft(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        return self._query("knowledge_package_draft", team_id, run_id) or self._artifact(
            "knowledge_package_draft", team_id, run_id
        )

    def knowledge_package(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        if "knowledge_package" in self._overrides:
            return self._query("knowledge_package", team_id, run_id)
        from .human_acceptance_artifact import (
            load_accepted_knowledge_package_from_receipt,
        )

        return load_accepted_knowledge_package_from_receipt(
            self._store,
            team_id=team_id,
            run_id=run_id,
        )

    def hypothesis_first_flow(self, team_id: str, run_id: str) -> bool:
        """True when the run's input snapshot carries the hypothesis-first marker."""
        from core.web.services.team_workflow.research_runtime import (
            hypothesis_first_chain,
        )

        run = self._store.get_run(run_id)
        if run is None or run.team_id != team_id or run.workflow_id != CHALLENGE_CUP_WORKFLOW_ID:
            return False
        return hypothesis_first_chain.is_hypothesis_first_snapshot(
            hypothesis_first_chain._input_snapshot(run)
        )

    def phase_two_flow(self, team_id: str, run_id: str) -> bool:
        """Phase two launches freeze their published phase-one knowledge handoff."""
        run = self._run(run_id)
        if run is None or run.team_id != team_id or run.workflow_id != CHALLENGE_CUP_WORKFLOW_ID:
            return False
        constraints = self._input_snapshot(run_id).get("constraintSnapshot")
        if not isinstance(constraints, Mapping):
            return False
        package = constraints.get("phaseOneKnowledgePackage")
        return isinstance(package, Mapping) and bool(package)

    def accepted_knowledge_invocations(
        self, team_id: str, run_id: str
    ) -> list[Mapping[str, Any]]:
        """Knowledge sideflow invocations absorbed into this run (v7 ledger).

        Read-only window over ``knowledge_invocations``; the readiness gate
        in ``readiness.experiment`` applies its own completed/accepted/hash
        filters, so this returns the raw invocation facts.
        """
        try:
            records = self._store.read(
                lambda repo: repo.list_knowledge_invocations_for_parent(run_id)
            )
        except Exception:  # noqa: BLE001 - unreadable ledger fails closed
            return []
        try:
            delivery_payloads = self._store.read(
                lambda repo: repo.list_knowledge_delivery_event_payloads(run_id)
            )
        except Exception:  # noqa: BLE001 - unreadable events fail closed
            delivery_payloads = []
        delivered: set[tuple[str, str]] = set()
        for raw_payload in delivery_payloads or []:
            try:
                payload = json.loads(str(raw_payload or "{}"))
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(payload, Mapping):
                continue
            delivered.add(
                (
                    str(payload.get("invocationId") or "").strip(),
                    str(payload.get("packageContentHash") or "").strip().lower(),
                )
            )
        views: list[Mapping[str, Any]] = []
        for record in records or []:
            if record is None:
                continue
            if str(record.parent_run_id) != run_id:
                continue
            views.append(
                {
                    "invocationId": str(record.invocation_id),
                    "parentRunId": str(record.parent_run_id),
                    "parentNodeId": str(record.parent_node_id),
                    "status": str(record.status),
                    "handoffState": str(record.handoff_state),
                    "packageContentHash": str(record.package_content_hash or ""),
                    "knowledgePackageRef": str(record.knowledge_package_ref or ""),
                    "absorbed": (
                        str(record.invocation_id),
                        str(record.package_content_hash or "").lower(),
                    )
                    in delivered,
                }
            )
        return views

    def hypothesis_first_chain_state(
        self, team_id: str, question_id: str, workflow_run_id: str
    ) -> Mapping[str, Any] | None:
        from core.web.services.team_workflow.research_runtime import (
            hypothesis_first_chain,
        )

        return hypothesis_first_chain.chain_state(
            team_id,
            question_id,
            workflow_run_id=workflow_run_id,
        )

    def hypothesis_set(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        return self._query("hypothesis_set", team_id, run_id) or self._artifact(
            "hypothesis_set", team_id, run_id
        )

    def protocol_draft(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        return self._query("protocol_draft", team_id, run_id) or self._artifact(
            "protocol_draft", team_id, run_id
        )

    def protocol_review(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        return self._query("protocol_review", team_id, run_id) or self._artifact(
            "protocol_review_report", team_id, run_id
        )

    def frozen_protocol(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        return self._query("frozen_protocol", team_id, run_id) or self._artifact(
            "frozen_protocol", team_id, run_id
        )

    def smoke_evidence(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        override = self._query("smoke_evidence", team_id, run_id)
        if override is not None:
            return override
        evidence = self._artifact("smoke_evidence", team_id, run_id)
        if evidence is None:
            return None
        release = self._artifact("smoke_release", team_id, run_id)
        evidence_smoke_id = str(evidence.get("smokeRunId") or "").strip()
        release_smoke_id = str((release or {}).get("smokeRunId") or "").strip()
        evidence_plan_id = str(evidence.get("planId") or "").strip()
        release_plan_id = str((release or {}).get("planId") or "").strip()
        released = bool(
            release
            and smoke_observation_is_releasable(evidence.get("status"))
            and str(release.get("decision") or "").lower() == "accept"
            and str(release.get("resolvedBy") or "").strip()
            and evidence_smoke_id
            and evidence_smoke_id == release_smoke_id
            and evidence_plan_id
            and evidence_plan_id == release_plan_id
        )
        return {**evidence, "released": released, "release": release}

    def controlled_run(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        override = self._query("controlled_run", team_id, run_id)
        if override is not None:
            return override
        artifact = self._artifact("run_artifacts", team_id, run_id)
        if artifact is None:
            return None
        execution = artifact.get("execution") if isinstance(artifact.get("execution"), dict) else {}
        result = execution.get("result") if isinstance(execution.get("result"), dict) else {}
        metrics = (
            result.get("metrics")
            or execution.get("metrics")
            or artifact.get("metrics")
            or result.get("aggregate")
        )
        artifact_hash = (
            result.get("artifactHash")
            or execution.get("artifactHash")
            or artifact.get("artifactHash")
        )
        if not artifact_hash:
            runs = result.get("runs") if isinstance(result.get("runs"), list) else []
            for record in runs:
                if not isinstance(record, dict):
                    continue
                seed_hash = str(record.get("artifactHash") or "").strip()
                if seed_hash:
                    artifact_hash = seed_hash
                    break
        if not artifact_hash:
            artifact_hash = artifact.get("_contentHash")
        logs = (
            result.get("logs")
            or execution.get("logs")
            or artifact.get("logs")
            or result.get("logRef")
            or execution.get("logRef")
        )
        if not logs and (metrics or artifact_hash):
            logs = (
                execution.get("decisionHint")
                or execution.get("formalRunnerUnavailable")
                or artifact.get("formalRunnerUnavailable")
                or f"adapter={execution.get('adapterId') or execution.get('runnerId') or artifact.get('adapterId') or ''} "
                f"status={execution.get('status') or artifact.get('status') or ''}"
            ).strip()
        status = str(execution.get("status") or artifact.get("status") or "").lower()
        terminal = status in {"completed", "succeeded", "failed", "cancelled"}
        if not terminal:
            from .readiness.common import is_bounded_controlled_run

            terminal = is_bounded_controlled_run({**artifact, **execution}) and bool(
                metrics or artifact_hash or logs
            )
        return {
            **artifact,
            "terminal": terminal,
            "logs": logs,
            "metrics": metrics,
            "artifact_hash": artifact_hash,
            "runnerMode": execution.get("runnerMode") or artifact.get("runnerMode"),
            "formalRunnerUnavailable": execution.get("formalRunnerUnavailable")
            or artifact.get("formalRunnerUnavailable"),
        }

    def evaluation_report(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        return self._query("evaluation_report", team_id, run_id) or self._artifact(
            "evaluation_report", team_id, run_id
        )

    def iteration_decision(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        return self._query("iteration_decision", team_id, run_id) or self._artifact(
            "iteration_decision", team_id, run_id
        )

    def version_governance(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        return self._query("version_governance", team_id, run_id) or self._artifact(
            "version_governance_record", team_id, run_id
        )

    def promotion_proposal(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        return self._query("promotion_proposal", team_id, run_id) or self._artifact(
            "promotion_proposal", team_id, run_id
        )

    def result_package(self, team_id: str, run_id: str) -> Mapping[str, Any] | None:
        override = self._query("result_package", team_id, run_id)
        if override is not None:
            return override
        artifact = self._artifact("research_result_package", team_id, run_id)
        if artifact is None:
            from core.research.workflow.stage_one_definition import is_stage_one_workflow_version

            run = self._run(run_id)
            if run is not None and is_stage_one_workflow_version(run.workflow_version_id):
                kinds = (
                    "problem_understanding", "hypothesis_set", "dimension_reviews",
                    "stage1_research_plan", "competition_alignment",
                )
                inputs = {kind: self._artifact(kind, team_id, run_id) for kind in kinds}
                plan = inputs["stage1_research_plan"] or {}
                pending = self._store.read(
                    lambda repo: len(repo.list_pending_human_tasks(run_id))
                )
                return {
                    "packaging_ready": bool(
                        all(inputs.values())
                        and (plan.get("human_gate") or {}).get("decision") == "approved"
                    ),
                    "pending_human_tasks": pending,
                    "terminal_reason": "stage_one_proposal_completed",
                }
            return None
        package = artifact.get("package") if isinstance(artifact.get("package"), dict) else artifact
        traceability = package.get("traceability") if isinstance(package.get("traceability"), dict) else {}
        return {
            **package,
            "required_artifacts": bool(
                traceability.get("artifactRefs") or package.get("deliverables")
            ),
            "pending_human_tasks": int(package.get("pendingHumanTasks") or 0),
            "terminal_reason": str(package.get("terminalReason") or "").strip(),
        }

    def budget_limits(self, team_id: str, run_id: str, *, node_id: str) -> BudgetLimitsSnapshot:
        _ = team_id
        snapshot = self._input_snapshot(run_id)
        stage_id = stage_for_node(node_id)
        limits = _policy_limits(
            snapshot, stage_id, operator_limits=_safety_limits_override(self._run(run_id))
        )
        consumed = _budget_consumed_from_ledger(self._store, run_id, stage_id=stage_id)
        return BudgetLimitsSnapshot(
            policy_hash=_policy_hash(snapshot.get("budgetPolicy") or {}),
            stage_tokens_limit=limits["tokens"],
            stage_tokens_consumed=int(consumed.get("tokens") or 0),
            max_tool_calls=limits["toolCalls"],
            tool_calls_consumed=int(consumed.get("toolCalls") or 0),
            max_seconds=limits["seconds"],
            seconds_consumed=int(consumed.get("seconds") or 0),
            auto_retries=limits["retries"],
            retries_consumed=int(consumed.get("retries") or 0),
        )

    def binding_snapshot(self, run_id: str, node_id: str) -> Mapping[str, Any] | None:
        snapshot = self._input_snapshot(run_id)
        frozen: dict[str, Any] | None = None
        for binding in snapshot.get("agentBindingSnapshot") or []:
            if not isinstance(binding, Mapping):
                continue
            if str(binding.get("nodeId") or "") == node_id:
                frozen = dict(binding)
                break
        return frozen

    def agent_resolvable(self, agent_id: str) -> bool:
        override = self._query("agent_resolvable", agent_id)
        if override is not None:
            return bool(override)
        return readiness_providers.is_agent_resolvable(agent_id)

    def recovery_blocker_codes(self, run_id: str) -> Sequence[str]:
        rows = self._store.read(
            lambda repo: repo.execute(
                "SELECT problem_code FROM recovery_records "
                "WHERE run_id = ? AND status = 'open'",
                (run_id,),
            ).fetchall(),
        )
        return [str(row[0]) for row in rows]

    def local_experiment_input_valid(self, team_id: str, run_id: str) -> bool:
        from core.research.workflow.definition_registry import (
            WorkflowDefinitionRegistryError,
        )

        from .local_experiment import experiment_run_input

        try:
            return experiment_run_input(self._run(run_id)).teamId == team_id
        except (ValueError, TypeError, KeyError, WorkflowDefinitionRegistryError):
            return False

    def autonomous_round_input_valid(self, team_id: str, run_id: str) -> bool:
        from .autonomous_round import round_input_valid

        return round_input_valid(self._run(run_id), team_id)

    def adapter_registered(self, node_id: str) -> bool:
        from core.research.workflow.autonomous_round_definition import STAGES
        from core.research.workflow import (
            experiment_definition as experiment,
        )
        from core.research.workflow import (
            kaggle_offline_definition as kaggle,
        )

        if self._registry is None:
            return True
        from core.research.workflow.knowledge_sideflow_definition import (
            build_knowledge_sideflow_workflow_definition,
        )
        from core.research.workflow.operator_optimization_definition import (
            build_operator_definition,
        )

        node = next(
            (
                node
                for definition in (
                    build_challenge_cup_workflow_definition(),
                    build_knowledge_sideflow_workflow_definition(),
                    build_operator_definition(),
                    build_operator_definition(baseline=True),
                )
                for node in definition.nodes
                if node.nodeId == node_id
            ),
            None,
        )
        if node is None:
            if node_id in (*STAGES, experiment.EXECUTE, experiment.VERIFY):
                return self._registry.get(f"system_action:{node_id}") is not None
            if node_id in (kaggle.PREPARE, kaggle.VALIDATE) and kaggle.offline_definitions():
                return self._registry.get(f"system_action:{node_id}") is not None
            return False
        if node.actorKind == ActorKind.AGENT:
            kind = "start_agent_task"
        elif node.actorKind == ActorKind.SYSTEM:
            kind = f"system_action:{node_id}"
        else:
            kind = f"human_task:{node_id}"
        return self._registry.get(kind) is not None

    def incoming_handoffs(self, run_id: str, node_id: str) -> Sequence[HandoffSnapshot]:
        rows = self._store.read(
            lambda repo: repo.list_handoffs_for_node(run_id, node_id)
        )
        return [
            HandoffSnapshot(
                handoff_id=str(row[0]),
                from_node_run_id=str(row[3]) if row[3] else "",
                status=str(row[8]) if len(row) > 8 else "",
            )
            for row in rows
        ]


def _artifact_payload(
    kind: str,
    team_id: str,
    run_id: str,
    *,
    authority_run_id: str,
) -> dict[str, Any] | None:
    """Load readiness facts from the formal scoped artifact authority only.

    Never reads ``data/domain_artifacts`` (parallel store forbidden) and never
    picks "latest file" across runs.
    """
    from .artifact_readback_registry import load_scoped_artifact_payload

    envelope = load_scoped_artifact_payload(
        kind,
        team_id=team_id,
        authority_run_id=authority_run_id,
        workflow_run_id=run_id,
    )
    if envelope is None:
        return None
    raw_payload = envelope.get("payload")
    payload = dict(raw_payload) if isinstance(raw_payload, dict) else dict(envelope)
    return {
        **payload,
        "runId": run_id,
        "teamId": team_id,
        "_contentHash": canonical_sha256(envelope),
    }


def _budget_consumed_from_ledger(
    store: WorkflowLedgerStore, run_id: str, *, stage_id: str
) -> dict[str, int]:
    try:
        rows = store.read(
            lambda repo: repo.execute(
                "SELECT reserved_json, settled_json, status FROM budget_receipts "
                "WHERE run_id = ? AND stage_id = ?",
                (run_id, stage_id),
            ).fetchall(),
        )
    except Exception:
        return {}
    tokens = 0
    tool_calls = 0
    seconds = 0
    retries = 0
    for reserved_json, settled_json, status in rows:
        normalized_status = str(status or "")
        if normalized_status in {"released", "voided", "failed"}:
            continue
        try:
            reserved = json.loads(reserved_json or "{}")
        except (TypeError, ValueError):
            reserved = {}
        if not isinstance(reserved, dict):
            reserved = {}
        inner = reserved.get("reserved") if isinstance(reserved.get("reserved"), dict) else reserved
        # Token consumption mirrors the admission authority's semantics
        # (budget_authority_adapter._stage_admitted_tokens): a live reservation
        # occupies its estimate, a settled attempt occupies its real usage, and
        # "settled usage is the authority" — completion releases the estimate
        # weight so a serial successor stays admissible. Parse failures stay
        # conservative and count the full estimate (gate can only over-block).
        try:
            tokens += _stage_admitted_tokens(
                {
                    "status": normalized_status,
                    "reserved_json": reserved_json,
                    "settled_json": settled_json,
                }
            )
        except (TypeError, ValueError):
            tokens += int(inner.get("estimatedTokens") or inner.get("tokens") or 0)
        if normalized_status not in {"reserved", "settled", "consumed"}:
            continue
        tool_calls += int(inner.get("toolCalls") or 0)
        seconds += int(inner.get("seconds") or inner.get("wallClockSeconds") or 0)
        retries += int(inner.get("retries") or 0)
    return {
        "tokens": tokens,
        "toolCalls": tool_calls,
        "seconds": seconds,
        "retries": retries,
    }


def _run_ids_for(store: WorkflowLedgerStore, team_id: str) -> list[str]:
    """Team history lookup for callers that did not request an execution run."""
    rows = store.read(
        lambda repo: repo.execute(
            "SELECT run_id FROM workflow_runs WHERE team_id = ? "
            "ORDER BY created_at_ms DESC LIMIT 50", (team_id,),
        ).fetchall(),
    )
    return [str(row[0]) for row in rows]


def _safety_limits_override(run: Any) -> dict[str, Any]:
    """Decode the run's operator-owned safety-limits extension (tolerant)."""

    raw = getattr(run, "safety_limits_json", None) if run is not None else None
    if not raw:
        return {}
    try:
        decoded = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _policy_hash(budget_policy: Mapping[str, Any]) -> str:
    if not budget_policy:
        return ""
    raw = json.dumps(budget_policy, sort_keys=True, separators=(",", ":")).encode()
    import hashlib

    return hashlib.sha256(raw).hexdigest()
