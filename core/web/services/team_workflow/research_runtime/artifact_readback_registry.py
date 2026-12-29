"""Canonical Artifact kind → Domain Store read-back registry (T5.1-2).

Ledger receipts only store refs; this module is the sole read-back path for
production RealDomainPorts. Authority is the real Source Collection candidate
store, ClaimEvidenceStore, and SC graph records — never data/domain_artifacts.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from core.research.workflow.autonomous_round_definition import RECEIPT_KIND
from core.research.workflow.experiment_definition import OUTPUT_KIND, RESULT_KIND
from core.research.workflow.operator_optimization_definition import OPERATOR_ARTIFACT_KINDS

from core.web.services.team_workflow.research_runtime.domain_ports import (
    ArtifactReadBack,
)
from core.web.services.team_workflow.research_runtime.human_gate_artifacts import (
    canonical_sha256,
)

Authority = Literal[
    "source_collection",
    "evidence",
    "knowledge",
    "experiment",
    "promotion",
    "result_package",
    "workflow_system",
]


@dataclass(frozen=True)
class ArtifactAuthoritySpec:
    kind: str
    authority: Authority


ARTIFACT_AUTHORITY: dict[str, ArtifactAuthoritySpec] = {
    **{kind: ArtifactAuthoritySpec(kind, "workflow_system") for kind in OPERATOR_ARTIFACT_KINDS},
    "problem_understanding": ArtifactAuthoritySpec(
        "problem_understanding", "workflow_system"
    ),
    "dimension_reviews": ArtifactAuthoritySpec("dimension_reviews", "experiment"),
    "review_independence": ArtifactAuthoritySpec(
        "review_independence", "workflow_system"
    ),
    "review_disagreement": ArtifactAuthoritySpec(
        "review_disagreement", "workflow_system"
    ),
    "feedback_iterations": ArtifactAuthoritySpec(
        "feedback_iterations", "workflow_system"
    ),
    "candidate_screening": ArtifactAuthoritySpec(
        "candidate_screening", "workflow_system"
    ),
    "core_hypothesis_coherence": ArtifactAuthoritySpec(
        "core_hypothesis_coherence", "workflow_system"
    ),
    "source_candidate_batch": ArtifactAuthoritySpec(
        "source_candidate_batch", "source_collection"
    ),
    "evidence_card_batch": ArtifactAuthoritySpec(
        "evidence_card_batch", "source_collection"
    ),
    "evidence_relation_graph": ArtifactAuthoritySpec(
        "evidence_relation_graph", "evidence"
    ),
    "knowledge_package_draft": ArtifactAuthoritySpec(
        "knowledge_package_draft", "knowledge"
    ),
    "knowledge_package": ArtifactAuthoritySpec("knowledge_package", "knowledge"),
    "hypothesis_set": ArtifactAuthoritySpec("hypothesis_set", "experiment"),
    "research_plan": ArtifactAuthoritySpec("research_plan", "experiment"),
    "stage1_research_plan": ArtifactAuthoritySpec(
        "stage1_research_plan", "workflow_system"
    ),
    "competition_alignment": ArtifactAuthoritySpec(
        "competition_alignment", "workflow_system"
    ),
    "protocol_draft": ArtifactAuthoritySpec("protocol_draft", "experiment"),
    "protocol_review_report": ArtifactAuthoritySpec(
        "protocol_review_report", "experiment"
    ),
    "frozen_protocol": ArtifactAuthoritySpec("frozen_protocol", "experiment"),
    "smoke_evidence": ArtifactAuthoritySpec("smoke_evidence", "experiment"),
    "smoke_release": ArtifactAuthoritySpec("smoke_release", "experiment"),
    OUTPUT_KIND: ArtifactAuthoritySpec(OUTPUT_KIND, "experiment"),
    RESULT_KIND: ArtifactAuthoritySpec(RESULT_KIND, "experiment"),
    RECEIPT_KIND: ArtifactAuthoritySpec(RECEIPT_KIND, "workflow_system"),
    "run_artifacts": ArtifactAuthoritySpec("run_artifacts", "experiment"),
    "evaluation_report": ArtifactAuthoritySpec("evaluation_report", "experiment"),
    "iteration_decision": ArtifactAuthoritySpec("iteration_decision", "experiment"),
    "version_governance_record": ArtifactAuthoritySpec(
        "version_governance_record", "experiment"
    ),
    "promotion_proposal": ArtifactAuthoritySpec("promotion_proposal", "promotion"),
    "research_result_package": ArtifactAuthoritySpec(
        "research_result_package", "result_package"
    ),
    "delivery_orchestration_result": ArtifactAuthoritySpec(
        "delivery_orchestration_result", "workflow_system"
    ),
}


def resolve_artifact_authority(kind: str) -> ArtifactAuthoritySpec | None:
    return ARTIFACT_AUTHORITY.get(str(kind or "").strip())


def required_artifact_kinds(
    node_id: str,
    *,
    definition: Any,
) -> tuple[str, ...]:
    """Return produced kinds from the caller's already-pinned definition."""
    node = next(
        (item for item in definition.nodes if item.nodeId == node_id),
        None,
    )
    if node is None:
        return ()
    return tuple(node.producesArtifactKinds)


def build_canonical_ref(
    *,
    kind: str,
    team_id: str,
    authority_run_id: str,
    content_hash: str,
) -> str:
    return f"{kind}://{team_id}/{authority_run_id}/{content_hash}"


def parse_canonical_ref(canonical_ref: str) -> dict[str, str] | None:
    text = str(canonical_ref or "").strip()
    if "://" not in text:
        return None
    kind, rest = text.split("://", 1)
    if resolve_artifact_authority(kind) is None:
        return None
    parts = [p for p in rest.split("/") if p]
    if len(parts) < 3:
        return None
    team_id, authority_run_id, content_hash = parts[0], parts[1], parts[2]
    if len(content_hash) < 16:
        return None
    return {
        "kind": kind,
        "teamId": team_id,
        "authorityRunId": authority_run_id,
        "contentHash": content_hash,
    }


def materialize_domain_artifact(
    *,
    kind: str,
    payload: dict[str, Any],
    team_id: str,
    authority_run_id: str,
    root: Path | None = None,
    schema_version: str = "1.0.0",
) -> dict[str, str]:
    """Forbidden: parallel domain_artifacts store must not be written in production."""
    _ = (kind, payload, team_id, authority_run_id, root, schema_version)
    raise RuntimeError("parallel domain_artifacts store is forbidden")


def _scope_ids(item: dict[str, Any]) -> dict[str, str]:
    meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    summary = item.get("summary") if isinstance(item.get("summary"), dict) else {}
    graph = meta.get("graph") if isinstance(meta.get("graph"), dict) else {}
    graph_summary = (
        graph.get("summary") if isinstance(graph.get("summary"), dict) else {}
    )
    return {
        "teamId": str(item.get("teamId") or "").strip(),
        "sourceCollectionRunId": str(
            item.get("sourceCollectionRunId")
            or meta.get("sourceCollectionRunId")
            or summary.get("sourceCollectionRunId")
            or graph_summary.get("sourceCollectionRunId")
            or ""
        ).strip(),
        "workflowRunId": str(
            item.get("workflowRunId")
            or meta.get("workflowRunId")
            or summary.get("workflowRunId")
            or ""
        ).strip(),
        "researchProjectId": str(
            item.get("researchProjectId") or meta.get("researchProjectId") or ""
        ).strip(),
    }


def _matches_collect_scope(
    item: dict[str, Any],
    *,
    team_id: str,
    source_collection_run_id: str,
    workflow_run_id: str,
) -> bool:
    ids = _scope_ids(item)
    if ids["teamId"] and ids["teamId"] != team_id:
        return False
    sc = ids["sourceCollectionRunId"]
    wf = ids["workflowRunId"]
    # Unscoped historical records must never be counted for a run.
    if not sc and not wf:
        return False
    if source_collection_run_id and sc and sc != source_collection_run_id:
        return False
    if workflow_run_id and wf and wf != workflow_run_id:
        return False
    matched = False
    if source_collection_run_id and sc == source_collection_run_id:
        matched = True
    if workflow_run_id and wf == workflow_run_id:
        matched = True
    return matched


def _matches_authority_scope(
    item: dict[str, Any],
    *,
    team_id: str,
    authority_run_id: str,
) -> bool:
    ids = _scope_ids(item)
    if ids["teamId"] and ids["teamId"] != team_id:
        return False
    sc = ids["sourceCollectionRunId"]
    wf = ids["workflowRunId"]
    if not sc and not wf:
        return False
    return authority_run_id in {sc, wf}


def _records_pass_strict_scope(
    records: list[dict[str, Any]],
    *,
    team_id: str,
    authority_run_id: str,
) -> bool:
    for item in records:
        ids = _scope_ids(item)
        if ids["teamId"] and ids["teamId"] != team_id:
            return False
        sc = ids["sourceCollectionRunId"]
        wf = ids["workflowRunId"]
        if sc and sc != authority_run_id and wf != authority_run_id:
            return False
        if wf and wf != authority_run_id and sc != authority_run_id:
            return False
        if not sc and not wf:
            return False
        if authority_run_id not in {sc, wf}:
            return False
    return True


def _load_scoped_candidates(
    *,
    team_id: str,
    authority_run_id: str,
    workflow_run_id: str = "",
) -> list[dict[str, Any]] | None:
    from core.web.services.team_workflow.source_collection.candidates import (
        filter_active_source_candidates,
        list_candidate_store_authority_records,
    )

    try:
        records = list_candidate_store_authority_records(team_id, run_id=authority_run_id)
    except Exception:
        return None
    candidates = [
        item
        for item in records
        if isinstance(item, dict)
        and str(item.get("candidateType") or "") != "candidate_graph"
        and _matches_collect_scope(
            item,
            team_id=team_id,
            source_collection_run_id=authority_run_id,
            workflow_run_id=workflow_run_id,
        )
    ]
    if not _records_pass_strict_scope(
        candidates, team_id=team_id, authority_run_id=authority_run_id
    ):
        return None
    candidates = filter_active_source_candidates(team_id, authority_run_id, candidates)
    return sorted(
        candidates,
        key=lambda item: str(item.get("candidateId") or item.get("sourceUrl") or ""),
    )


def _load_scoped_evidence(
    *,
    team_id: str,
    authority_run_id: str,
    workflow_run_id: str = "",
) -> list[dict[str, Any]] | None:
    from core.infrastructure.path_containment import PROJECT_ROOT
    from core.research.evidence import ClaimEvidenceStore

    try:
        records = ClaimEvidenceStore(PROJECT_ROOT).list(team_id)
    except Exception:
        return None
    return _scope_evidence_records(
        records,
        team_id=team_id,
        authority_run_id=authority_run_id,
        workflow_run_id=workflow_run_id,
    )


def _scope_evidence_records(
    records: list[dict[str, Any]],
    *,
    team_id: str,
    authority_run_id: str,
    workflow_run_id: str = "",
) -> list[dict[str, Any]] | None:
    scoped = [
        item
        for item in records
        if isinstance(item, dict)
        and _matches_collect_scope(
            item,
            team_id=team_id,
            source_collection_run_id=authority_run_id,
            workflow_run_id=workflow_run_id,
        )
    ]
    if not scoped:
        return None
    if not _records_pass_strict_scope(
        scoped, team_id=team_id, authority_run_id=authority_run_id
    ):
        return None
    return sorted(
        scoped,
        key=lambda item: str(item.get("claimEvidenceId") or item.get("claimId") or ""),
    )


class _EvidenceReadbackValidation:
    """Bounded, operation-local snapshots; never expose cached mutable rows."""

    _MAX_TEAMS = 16
    _MAX_BYTES = 8 * 1024 * 1024
    _MAX_SCOPES = 64

    def __init__(self) -> None:
        self._teams: dict[tuple[Path, str], dict[str, Any]] = {}
        self._hashes: dict[tuple[Any, ...], str | None] = {}
        self._bytes = 0
        self._changed = False

    def _team(self, team_id: str) -> dict[str, Any] | None:
        from core.infrastructure.path_containment import PROJECT_ROOT
        from core.research.evidence import ClaimEvidenceStore

        key = (Path(PROJECT_ROOT), team_id)
        entry = self._teams.get(key)
        if entry is None and len(self._teams) < self._MAX_TEAMS:
            store = ClaimEvidenceStore(PROJECT_ROOT)
            entry = {"store": store, "initial": store.read_version(team_id), "team": team_id}
            self._teams[key] = entry
        return entry

    def ref_key(self, ref: str) -> tuple[Any, ...] | None:
        """Memoize only evidence refs whose live authority version is checked."""
        parsed = parse_canonical_ref(ref)
        if parsed is None or parsed["kind"] != "evidence_card_batch":
            return None
        entry = self._team(parsed["teamId"])
        if entry is None:
            return None
        version = entry["store"].read_version(entry["team"])
        self._changed |= version != entry["initial"]
        return (ref, version)

    def evidence_hash(self, team_id: str, authority_run_id: str) -> str | None:
        entry = self._team(team_id)
        if entry is None:
            payload = load_scoped_artifact_payload(
                "evidence_card_batch", team_id=team_id, authority_run_id=authority_run_id
            )
            return canonical_sha256(payload) if payload is not None else None
        version, records = entry["store"].read_versioned(
            team_id, previous_version=entry.get("version")
        )
        self._changed |= version != entry["initial"]
        if records is None:
            records = entry["records"]
        else:
            old_size = entry.pop("size", 0)
            self._bytes -= old_size
            entry.pop("records", None)
            entry.pop("version", None)
            size = version[2] if version else 0
            if self._bytes + size <= self._MAX_BYTES:
                entry.update(version=version, records=records, size=size)
                self._bytes += size
        key = (entry["store"].project_root, team_id, authority_run_id, version)
        if key in self._hashes:
            return self._hashes[key]
        cards = _scope_evidence_records(
            records, team_id=team_id, authority_run_id=authority_run_id
        )
        result = canonical_sha256(_evidence_card_payload(
            team_id, authority_run_id, cards
        )) if cards is not None else None
        if "records" in entry and len(self._hashes) < self._MAX_SCOPES:
            self._hashes[key] = result
        return result

    def unchanged(self) -> bool:
        return not self._changed and all(
            entry["store"].read_version(entry["team"]) == entry["initial"]
            for entry in self._teams.values()
        )


_READBACK_VALIDATION: ContextVar[_EvidenceReadbackValidation | None] = ContextVar(
    "evidence_readback_validation", default=None
)


@contextmanager
def artifact_readback_validation():
    """Share evidence work within one validation; callers must check unchanged()."""
    validation = _EvidenceReadbackValidation()
    token = _READBACK_VALIDATION.set(validation)
    try:
        yield validation
    finally:
        _READBACK_VALIDATION.reset(token)


def _evidence_card_payload(
    team_id: str, authority_run_id: str, cards: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "teamId": team_id,
        "sourceCollectionRunId": authority_run_id,
        "evidenceCards": cards,
        "cardCount": len(cards),
    }


def load_workflow_bound_evidence_cards(
    *,
    team_id: str,
    workflow_run_id: str,
) -> list[dict[str, Any]]:
    """Read the claim-evidence cards explicitly bound to one workflow run.

    The scoped evidence loader above answers "which cards belong to this
    authority run", but a formal run may legitimately receive cards that name
    the formal run itself as their ``workflowRunId`` while their
    ``sourceCollectionRunId`` points at a side-flow collection round the run's
    frozen scope never cites (production 005: relation-graph counter-evidence
    cards materialized over a chain collection run).  Those cards are the
    run's own evidence authority — workflowRunId binding is what makes them
    belong to this run — yet ``_records_pass_strict_scope`` (shared with other
    consumers, semantics unchanged) rejects every one of them, so packaging
    never saw them.

    This reader returns exactly the cards whose ``workflowRunId`` equals the
    formal run: same team store, non-empty claim-evidence identity,
    deduplicated by id (append-only store: one id, one content), sorted by
    that id.  It is fail-open to an empty list — an unreadable store means no
    supplement, never a packaging failure — and it never leaks another run's
    cards because the workflow binding is the only inclusion criterion.
    """

    normalized_team = str(team_id or "").strip()
    normalized_workflow = str(workflow_run_id or "").strip()
    if not normalized_team or not normalized_workflow:
        return []
    from core.infrastructure.path_containment import PROJECT_ROOT
    from core.research.evidence import ClaimEvidenceStore

    try:
        records = ClaimEvidenceStore(PROJECT_ROOT).list(normalized_team)
    except Exception:
        return []
    cards: dict[str, dict[str, Any]] = {}
    for item in records:
        if not isinstance(item, dict):
            continue
        card_id = str(item.get("claimEvidenceId") or "").strip()
        if not card_id or card_id in cards:
            continue
        if str(item.get("workflowRunId") or "").strip() != normalized_workflow:
            continue
        cards[card_id] = item
    return [cards[key] for key in sorted(cards)]


def load_relation_evidence_context(
    *,
    team_id: str,
    authority_run_id: str,
    workflow_run_id: str = "",
) -> list[dict[str, Any]]:
    """Expose the source mapping behind the relation validator's evidence IDs."""
    from core.research.evidence import ClaimEvidenceStore

    if not team_id or not authority_run_id:
        return []
    cards = _load_scoped_evidence(
        team_id=team_id,
        authority_run_id=authority_run_id,
        workflow_run_id=workflow_run_id,
    )
    fields = ("claimEvidenceId", "claimId", "candidateId", "recordId", "sourceId", "quote", "supportLevel")
    context = [
        {
            **{key: card.get(key, "") for key in fields},
            **(
                {"originalSourceUrl": card["citationReceipt"]["sourceUrl"]}
                if card.get("supportLevel") == "contradicts"
                and str(card.get("reviewStatus") or "").lower() not in {"rejected", "stale"}
                and card.get("citationReceipt")
                and ClaimEvidenceStore.has_content_identity(card)
                else {}
            ),
        }
        for card in cards or []
        if isinstance(card.get("claimEvidenceId"), str)
        and card["claimEvidenceId"].strip()
    ]
    if not context:
        return context

    from ..source_collection.candidates import list_candidate_store_authority_records

    try:
        candidates = list_candidate_store_authority_records(team_id, run_id=authority_run_id)
    except Exception:  # Candidate aliases are optional when only the evidence store is readable.
        return context
    source_record_ids = {}
    for candidate in candidates:
        metadata = candidate.get("metadata")
        imported = metadata.get("importedFromDataRecord") if isinstance(metadata, dict) else None
        candidate_id = candidate.get("candidateId")
        record_id = imported.get("recordId") if isinstance(imported, dict) else None
        if isinstance(candidate_id, str) and isinstance(record_id, str) and record_id:
            source_record_ids[candidate_id] = record_id
    for card in context:
        candidate_id = card["candidateId"]
        if not card["recordId"] and isinstance(candidate_id, str):
            card["recordId"] = source_record_ids.get(candidate_id, "")
    return context


def load_allowed_evidence_refs(
    *,
    team_id: str,
    authority_run_id: str,
    workflow_run_id: str = "",
) -> list[str]:
    """Use the same evidence authority for Agent context and relation validation."""
    if not team_id or not authority_run_id:
        return []
    cards = _load_scoped_evidence(
        team_id=team_id,
        authority_run_id=authority_run_id,
        workflow_run_id=workflow_run_id,
    )
    return sorted(
        {
            card["claimEvidenceId"]
            for card in cards or []
            if isinstance(card.get("claimEvidenceId"), str)
            and card["claimEvidenceId"].strip()
        }
    )


def _load_scoped_relation_graph(
    *,
    team_id: str,
    authority_run_id: str,
    workflow_run_id: str = "",
) -> dict[str, Any]:
    from core.web.services.team_workflow.source_collection.candidates import (
        list_candidate_store,
    )

    empty = {
        "nodes": [],
        "edges": [],
        "summary": {
            "teamId": team_id,
            "sourceCollectionRunId": authority_run_id,
            "workflowRunId": workflow_run_id,
        },
        "teamId": team_id,
        "sourceCollectionRunId": authority_run_id,
        "workflowRunId": workflow_run_id,
    }
    try:
        payload = list_candidate_store(
            team_id,
            candidate_type="candidate_graph",
            limit=500,
            run_id=authority_run_id,
        )
    except Exception:
        # Fall back to SC summary metrics when the graph store is unavailable.
        try:
            from core.web.services.team_workflow.source_collection.runs import (
                get_source_collection_summary,
            )

            summary = get_source_collection_summary(team_id, run_id=authority_run_id)
            run_summary = summary.get("runSummary") or summary.get("summary") or {}
            node_count = int(run_summary.get("graphNodeCount") or 0)
            if node_count <= 0:
                return empty
            empty["summary"]["graphNodeCount"] = node_count
            empty["summary"]["from"] = "source_collection_summary"
            return empty
        except Exception:
            return empty

    graphs = [
        item
        for item in list(payload.get("candidates") or [])
        if isinstance(item, dict)
        and _matches_collect_scope(
            item,
            team_id=team_id,
            source_collection_run_id=authority_run_id,
            workflow_run_id=workflow_run_id,
        )
    ]
    if not graphs:
        return empty
    if not _records_pass_strict_scope(
        graphs, team_id=team_id, authority_run_id=authority_run_id
    ):
        return empty
    latest = max(
        graphs,
        key=lambda item: (
            str(item.get("updatedAt") or ""),
            str(item.get("createdAt") or ""),
            str(item.get("candidateId") or ""),
        ),
    )
    meta = latest.get("metadata") if isinstance(latest.get("metadata"), dict) else {}
    graph = meta.get("graph") if isinstance(meta.get("graph"), dict) else {}
    if not graph:
        return empty
    return {
        "nodes": list(graph.get("nodes") or []),
        "edges": list(graph.get("edges") or []),
        "missingLinks": list(graph.get("missingLinks") or []),
        "evidenceGaps": list(graph.get("evidenceGaps") or []),
        "counterEvidenceRefs": list(graph.get("counterEvidenceRefs") or []),
        "summary": dict(graph.get("summary") or {}),
        "teamId": team_id,
        "sourceCollectionRunId": authority_run_id,
        "workflowRunId": workflow_run_id,
        "candidateGraphId": str(latest.get("candidateId") or ""),
    }


def load_scoped_artifact_payload(
    kind: str,
    *,
    team_id: str,
    authority_run_id: str,
    workflow_run_id: str = "",
    content_hash: str = "",
    record_id: str = "",
) -> dict[str, Any] | None:
    """Load a deterministic scoped payload for hashing / read-back.

    Returns None when the kind is unknown, unwired to a store authority, or
    store records violate team/run scope.  ``record_id`` optionally pins the
    read to one immutable artifact identity (e.g. the Ledger-authoritative
    node attempt) instead of the latest record in scope.
    """
    normalized_kind = str(kind or "").strip()
    if resolve_artifact_authority(normalized_kind) is None:
        return None
    normalized_team = str(team_id or "").strip()
    normalized_authority = str(authority_run_id or "").strip()
    normalized_workflow = str(workflow_run_id or "").strip()
    if not normalized_team or not normalized_authority:
        return None

    if normalized_kind == "source_candidate_batch":
        candidates = _load_scoped_candidates(
            team_id=normalized_team,
            authority_run_id=normalized_authority,
            workflow_run_id=normalized_workflow,
        )
        if candidates is None:
            return None
        # Hash envelope keys stay authority-stable so collect/read hashes match
        # even when workflow_run_id is only used as a filter.
        return {
            "teamId": normalized_team,
            "sourceCollectionRunId": normalized_authority,
            "candidates": candidates,
            "candidateCount": len(candidates),
        }

    if normalized_kind == "evidence_card_batch":
        cards = _load_scoped_evidence(
            team_id=normalized_team,
            authority_run_id=normalized_authority,
            workflow_run_id=normalized_workflow,
        )
        if cards is None:
            return None
        return _evidence_card_payload(normalized_team, normalized_authority, cards)

    if normalized_kind == "evidence_relation_graph":
        return load_evidence_relation_graph_payload(
            team_id=normalized_team,
            authority_run_id=normalized_authority,
            workflow_run_id=normalized_workflow,
        )

    if normalized_kind == "knowledge_package_draft":
        from .knowledge_artifact_authority import load_knowledge_package_draft_payload

        return load_knowledge_package_draft_payload(
            team_id=normalized_team,
            authority_run_id=normalized_authority,
            workflow_run_id=normalized_workflow,
            content_hash=content_hash,
        )

    if normalized_kind == "knowledge_package":
        from .knowledge_artifact_authority import load_knowledge_package_payload

        return load_knowledge_package_payload(
            team_id=normalized_team,
            authority_run_id=normalized_authority,
            workflow_run_id=normalized_workflow,
            content_hash=content_hash,
        )

    # Experiment / result-package / smoke kinds: formal workflow_artifact_store.
    if normalized_kind in OPERATOR_ARTIFACT_KINDS or normalized_kind in {
        OUTPUT_KIND,
        RESULT_KIND,
        RECEIPT_KIND,
        "run_artifacts",
        "research_result_package",
        "smoke_evidence",
        "smoke_release",
        "frozen_protocol",
        "evaluation_report",
        "hypothesis_set",
        "research_plan",
        "stage1_research_plan",
        "competition_alignment",
        "protocol_draft",
        "protocol_review_report",
        "iteration_decision",
        "version_governance_record",
        "delivery_orchestration_result",
        "problem_understanding",
        "dimension_reviews",
        "review_independence",
        "review_disagreement",
        "feedback_iterations",
        "candidate_screening",
        "core_hypothesis_coherence",
    }:
        from .workflow_artifact_store import load_workflow_artifact_payload

        return load_workflow_artifact_payload(
            normalized_kind,
            team_id=normalized_team,
            authority_run_id=normalized_authority,
            workflow_run_id=normalized_workflow,
            content_hash=content_hash,
            record_id=record_id,
        )

    # Other kinds are not yet wired to a production store authority.
    # Never invent empty records / hashes for unwired kinds — that would make
    # forged or missing team/run refs look like successful read-back.
    return None


def load_evidence_relation_graph_payload(
    *,
    team_id: str,
    authority_run_id: str,
    workflow_run_id: str = "",
    raise_on_invalid: bool = False,
) -> dict[str, Any] | None:
    """Use the same canonical relation validation for readback and tool feedback."""
    graph = _load_scoped_relation_graph(
        team_id=team_id,
        authority_run_id=authority_run_id,
        workflow_run_id=workflow_run_id,
    )
    from .artifact_quality_gate import (
        ArtifactQualityError,
        validate_evidence_relation_references,
    )

    edges = graph.get("edges") or []
    counter_refs = graph.get("counterEvidenceRefs") or []
    missing = [name for name in ("edges", "evidenceGaps", "counterEvidenceRefs") if not graph.get(name)]
    if missing:
        if raise_on_invalid:
            raise ValueError("evidence_relation_graph missing required fields: " + ", ".join(missing))
        return None
    if any(not isinstance(edge, dict) for edge in edges):
        if raise_on_invalid:
            raise ValueError("evidence_relation_graph edges must be objects")
        return None
    try:
        validate_evidence_relation_references(
            edges,
            counter_refs,
            set(
                load_allowed_evidence_refs(
                    team_id=team_id,
                    authority_run_id=authority_run_id,
                    workflow_run_id=workflow_run_id,
                )
            ),
        )
    except ArtifactQualityError:
        if raise_on_invalid:
            raise
        return None
    return {
        "teamId": team_id,
        "sourceCollectionRunId": authority_run_id,
        "nodes": list(graph.get("nodes") or []),
        "edges": list(graph.get("edges") or []),
        "missingLinks": list(graph.get("missingLinks") or []),
        "evidenceGaps": list(graph.get("evidenceGaps") or []),
        "counterEvidenceRefs": list(graph.get("counterEvidenceRefs") or []),
        "summary": dict(graph.get("summary") or {}),
        "candidateGraphId": str(graph.get("candidateGraphId") or ""),
    }



def load_source_finding_receipt_payload(
    *,
    team_id: str,
    authority_run_id: str,
    workflow_run_id: str = "",
    candidate_content_hash: str = "",
    raise_on_invalid: bool = False,
) -> dict[str, Any] | None:
    """Read and validate the live source-finding receipt/candidate authority."""

    candidate_envelope = load_scoped_artifact_payload(
        "source_candidate_batch",
        team_id=str(team_id or "").strip(),
        authority_run_id=str(authority_run_id or "").strip(),
        workflow_run_id=str(workflow_run_id or "").strip(),
    )
    if not isinstance(candidate_envelope, dict):
        if raise_on_invalid:
            raise ValueError("source finding canonical candidate batch is missing")
        return None
    expected_hash = str(candidate_content_hash or "").strip()
    if expected_hash and canonical_sha256(candidate_envelope) != expected_hash:
        return None
    candidates = [
        item
        for item in list(candidate_envelope.get("candidates") or [])
        if isinstance(item, dict)
    ]
    if not candidates:
        if raise_on_invalid:
            raise ValueError("source finding canonical candidate batch is empty")
        return None
    from ..source_collection.search_execution import (
        project_source_collection_search_trace,
        validate_source_finding_receipt_payload,
    )

    trace = project_source_collection_search_trace(
        str(team_id or "").strip(),
        str(authority_run_id or "").strip(),
    )
    candidate_sources = [
        _source_finding_candidate_source(candidate)
        for candidate in candidates
    ]
    perspectives = list(
        dict.fromkeys(
            str(item.get("perspective") or "").strip()
            for item in trace
            if str(item.get("perspective") or "").strip()
        )
    )
    queries = list(
        dict.fromkeys(
            str(item.get("query") or "").strip()
            for item in trace
            if str(item.get("query") or "").strip()
        )
    )
    counter_perspectives = {"limitation_or_null", "falsification"}
    payload = {
        "teamId": str(team_id or "").strip(),
        "sourceCollectionRunId": str(authority_run_id or "").strip(),
        "workflowRunId": str(workflow_run_id or "").strip(),
        "perspectives": perspectives,
        "queries": queries,
        "candidateSources": candidate_sources,
        "counterEvidenceCandidateSources": [
            item
            for item in candidate_sources
            if str(item.get("perspective") or "").strip().lower()
            in counter_perspectives
        ],
        "searchTrace": trace,
    }
    try:
        payload["quality"] = validate_source_finding_receipt_payload(
            payload,
            require_candidate_receipt_binding=True,
        )
    except ValueError:
        if raise_on_invalid:
            raise
        return None
    return payload


def _source_finding_candidate_source(candidate: dict[str, Any]) -> dict[str, Any]:
    """Project one stored or prospective source into the receipt shape.

    Writeback preflight uses the same projection as canonical readback while
    the candidate is still only a proposed lead.  Keeping this conversion in
    the registry prevents a second locator/perspective interpretation from
    drifting away from the production receipt validator.
    """

    metadata = (
        candidate.get("metadata")
        if isinstance(candidate.get("metadata"), dict)
        else {}
    )
    source_trace = (
        metadata.get("sourceCollectionTrace")
        if isinstance(metadata.get("sourceCollectionTrace"), dict)
        else {}
    )
    return {
        **candidate,
        "sourceId": str(
            candidate.get("sourceId")
            or candidate.get("candidateId")
            or candidate.get("leadId")
            or candidate.get("id")
            or ""
        ).strip(),
        "sourceRef": str(
            candidate.get("sourceRef")
            or candidate.get("sourceUrl")
            or candidate.get("locator")
            or candidate.get("url")
            or metadata.get("sourceRef")
            or metadata.get("sourceUrl")
            or ""
        ).strip(),
        "perspective": str(
            candidate.get("perspective")
            or candidate.get("perspectiveId")
            or metadata.get("perspective")
            or source_trace.get("perspective")
            or ""
        ).strip(),
    }


def inspect_source_finding_candidate_receipts(
    *,
    team_id: str,
    authority_run_id: str,
    candidate_sources: list[dict[str, Any]],
) -> dict[str, Any]:
    """Inspect real search-event bindings for stored or staged candidates.

    This is intentionally narrower than the full finding quality gate.  It is
    used before source writeback side effects to distinguish an illegal new
    candidate (which must be rejected) from a legal increment whose global
    search envelope is still incomplete (which can be persisted as
    ``needs_review``).  It reads only the canonical event projection and never
    accepts an Agent-authored ``searchTrace`` or title-only match.
    """

    from ..source_collection.search_execution import (
        _source_finding_candidate_receipt_is_bound,
        _source_finding_trace_receipt_ref_sets,
        project_source_collection_search_trace,
    )

    normalized_team_id = str(team_id or "").strip()
    normalized_run_id = str(authority_run_id or "").strip()
    trace = project_source_collection_search_trace(
        normalized_team_id,
        normalized_run_id,
    )
    receipt_ref_sets = _source_finding_trace_receipt_ref_sets(trace)
    receipt_refs = set().union(*receipt_ref_sets) if receipt_ref_sets else set()
    unbound: list[str] = []
    bound: list[str] = []
    for candidate in candidate_sources:
        if not isinstance(candidate, dict):
            continue
        projected = _source_finding_candidate_source(candidate)
        candidate_id = str(
            projected.get("sourceId")
            or projected.get("candidateId")
            or projected.get("leadId")
            or "unknown"
        ).strip()
        is_bound = _source_finding_candidate_receipt_is_bound(
            projected,
            receipt_ref_sets,
        )
        if is_bound:
            bound.append(candidate_id)
        else:
            unbound.append(candidate_id)
    return {
        "passed": not unbound,
        "teamId": normalized_team_id,
        "sourceCollectionRunId": normalized_run_id,
        "candidateCount": len([item for item in candidate_sources if isinstance(item, dict)]),
        "boundCandidateIds": bound[:120],
        "unboundCandidateIds": unbound[:120],
        "receiptRefCount": len(receipt_refs),
        "traceCount": len(trace),
    }


def read_domain_artifact(
    canonical_ref: str,
    *,
    root: Path | None = None,
) -> ArtifactReadBack | None:
    """Read-back from the unique domain authority for the artifact kind."""
    _ = root  # parallel file store is forbidden; root is ignored
    parsed = parse_canonical_ref(canonical_ref)
    if parsed is None:
        return None
    kind = parsed["kind"]
    team_id = parsed["teamId"]
    authority_run_id = parsed["authorityRunId"]
    content_hash = parsed["contentHash"]
    validation = _READBACK_VALIDATION.get()
    if kind == "evidence_card_batch" and validation is not None:
        try:
            recomputed = validation.evidence_hash(team_id, authority_run_id)
        except Exception:
            return None
        if recomputed != content_hash:
            return None
        return _verified_readback(kind, team_id, authority_run_id, content_hash)
    payload = load_scoped_artifact_payload(
        kind,
        team_id=team_id,
        authority_run_id=authority_run_id,
        workflow_run_id="",
        content_hash=content_hash,
    )
    if payload is None:
        return None
    # Extra forge guard: every record in the payload must match ref team/run.
    records: list[dict[str, Any]] = []
    if kind == "source_candidate_batch":
        records = [
            item
            for item in list(payload.get("candidates") or [])
            if isinstance(item, dict)
        ]
    elif kind == "evidence_card_batch":
        records = [
            item
            for item in list(payload.get("evidenceCards") or [])
            if isinstance(item, dict)
        ]
    if records and not _records_pass_strict_scope(
        records, team_id=team_id, authority_run_id=authority_run_id
    ):
        return None
    recomputed = canonical_sha256(payload)
    if recomputed != content_hash:
        return None
    return _verified_readback(kind, team_id, authority_run_id, content_hash)


def _verified_readback(
    kind: str, team_id: str, authority_run_id: str, content_hash: str
) -> ArtifactReadBack:
    schema_version = "1.0.0"
    domain_revision = canonical_sha256(
        {
            "kind": kind,
            "teamId": team_id,
            "authorityRunId": authority_run_id,
            "contentHash": content_hash,
            "schemaVersion": schema_version,
        }
    )[:32]
    return ArtifactReadBack(
        canonical_ref=build_canonical_ref(
            kind=kind,
            team_id=team_id,
            authority_run_id=authority_run_id,
            content_hash=content_hash,
        ),
        version=schema_version,
        content_hash=content_hash,
        domain_revision=domain_revision,
    )
