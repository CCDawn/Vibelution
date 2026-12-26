"""Team-scoped archive derived from durable rounds, decisions and package manifests."""

from __future__ import annotations

import sqlite3
from collections import Counter
from contextlib import closing
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from core.web.services import research_ledger_projection as ledger
from core.web.services import research_round_package as packages
from core.web.services.team_knowledge.search_ranking import _tokenize_bm25_text


class EvidenceQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field("", max_length=240)
    mode: Literal["archive", "rejected", "suggest"] = "archive"
    page: int = Field(0, ge=0, le=1000000)
    agentId: str = Field("", max_length=160)


class EvidenceItem(BaseModel):
    projectId: str
    project: str
    roundId: str
    roundTitle: str
    objective: str
    roundStatus: str
    experimentId: str
    title: str
    status: str
    summary: str
    updatedAt: str
    planned: int
    decided: int
    conflicting: bool
    entries: int = 0


class KnowledgeHint(BaseModel):
    baseId: str
    itemId: str
    revision: int
    title: str
    summary: str
    updatedAt: str
    sourceCount: int


class EvidencePage(BaseModel):
    teamId: str
    items: list[EvidenceItem]
    hasMore: bool
    knowledge: list[KnowledgeHint] = Field(default_factory=list)
    knowledgeUnavailable: bool = False


# Compute round counts and opposite decisions before filtering or paging.
# Never select raw specs, event payloads, paths, or artifact contents.
_ROWS = """
WITH evidence AS (
 SELECT r.project_id projectId, substr(p.title,1,300) project,
        r.id roundId, substr(r.title,1,300) roundTitle,
        substr(r.objective,1,1000) objective, r.status roundStatus,
        coalesce(e.id,'') experimentId, substr(coalesce(e.title,''),1,300) title,
        coalesce(e.status,'') status, substr(coalesce(e.review_summary,''),1,1200) summary,
        coalesce(e.updated_at,r.updated_at) updatedAt,
        count(e.id) OVER batch planned,
        sum(CASE WHEN e.status IN ('accepted','rejected') THEN 1 ELSE 0 END) OVER batch decided,
        (e.status IN ('accepted','rejected') AND
         max(e.status='accepted') OVER topic AND max(e.status='rejected') OVER topic)
         IS TRUE conflicting
 FROM research_rounds r
 JOIN research_projects p ON p.team_id=r.team_id AND p.id=r.project_id
 LEFT JOIN experiment_specs e ON e.team_id=r.team_id AND e.project_id=r.project_id AND e.round_id=r.id
 WHERE r.team_id=?
 WINDOW batch AS (PARTITION BY r.id), topic AS (PARTITION BY r.project_id,lower(trim(e.title)))
), searchable AS (
 SELECT *, lower(project || ' ' || roundTitle || ' ' || objective || ' ' || title ||
        ' ' || summary || ' ' || roundId || ' ' || experimentId || ' ' || projectId) document
 FROM evidence
)
SELECT *, ({score}) relevance FROM searchable
WHERE ({scope}) AND relevance>0
ORDER BY relevance DESC, updatedAt DESC, roundId, experimentId LIMIT ? OFFSET ?
"""


def _select(db: sqlite3.Connection, team: str, request: EvidenceQuery, limit: int):
    term = request.query.strip().lower()
    scope = "1"
    if request.mode == "rejected":
        scope = "status='rejected'"
    terms = [term] if term else []
    if request.mode == "suggest":
        scope = "status IN ('accepted','rejected')"
        if len(term) < 2:
            return []
        terms.extend(dict.fromkeys(t for t in _tokenize_bm25_text(term) if len(t) >= 2))
        terms = list(dict.fromkeys(terms))[:24]
    # Only constant SQL fragments are interpolated. Search terms remain literal.
    score = " + ".join("CASE WHEN instr(document,?)>0 THEN %d ELSE 0 END" %
                       (32 if i == 0 else 1) for i in range(len(terms))) or "1"
    rows = db.execute(_ROWS.format(score=score, scope=scope),
                      (team, *terms, limit + 1, request.page * limit))
    return [EvidenceItem.model_validate(dict(row)) for row in rows]


def _archive(team: str, request: EvidenceQuery) -> EvidencePage:
    page = EvidencePage(teamId=team, items=[], hasMore=False)
    path = ledger.resolve_research_ledger_database_path(team)
    if not ledger._ledger_file_ready(path):
        return page
    limit = 3 if request.mode == "suggest" else 8
    try:
        with closing(ledger._open_readonly_snapshot(path)) as db:
            db.execute("BEGIN")
            ledger._verify_schema(db)
            items = _select(db, team, request, limit)
    except sqlite3.DatabaseError as error:
        raise ledger.ResearchLedgerSchemaError("科研证据快照不可用") from error
    page.items = items[:limit]
    page.hasMore = len(items) > limit
    # Release the ledger snapshot before any filesystem work. A late or
    # unverifiable manifest never changes a decision or hides the round.
    counts: dict[str, Counter[str]] = {}
    for item in page.items:
        if not item.experimentId:
            continue
        if item.roundId not in counts:
            counts[item.roundId] = Counter()
            try:
                package = packages.read_research_round_package(team, item.roundId)
            except packages.ResearchRoundPackageNotFoundError:
                continue
            for experiment in package["experiments"]:
                counts[item.roundId][experiment["experimentId"]] += len(experiment["entries"])
        item.entries = counts[item.roundId][item.experimentId]
    return page


def read_evidence(team: str, request: EvidenceQuery) -> EvidencePage:
    page = _archive(team, request)
    query = request.query.strip()
    if request.mode != "suggest" or not request.agentId or len(query) < 2:
        return page

    from core.web.services import team_knowledge_service as knowledge
    from core.web.services.team_workflow.generic import native

    try:
        native.validate_owner(team, request.agentId)
        result = knowledge.search_knowledge_items(
            team_id=team, owner_type="team", owner_id=team, agent_id=request.agentId,
            query=query, search_mode="bm25", limit=3, private_memory_enabled=False,
        )
        for hit in result["results"]:
            if (hit.get("ownerType"), hit.get("ownerId"), hit.get("teamId")) != ("team", team, team):
                continue
            page.knowledge.append(KnowledgeHint(
                baseId=hit["knowledgeBaseId"], itemId=hit["knowledgeItemId"],
                revision=hit["revision"], title=hit["title"][:200], summary=hit["summary"][:400],
                updatedAt=hit.get("updatedAt") or hit.get("createdAt") or "",
                sourceCount=len(hit.get("sourceArtifactIds") or []),
            ))
    except (native.WorkflowError, knowledge.TeamKnowledgeError, OSError, ValueError, KeyError):
        page.knowledge = []
        page.knowledgeUnavailable = True
    return page
