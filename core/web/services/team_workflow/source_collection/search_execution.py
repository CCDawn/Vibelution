"""Source-collection search execution kernel.

Claim scope: background search thread target, search impl, query execution,
quality gate, record mapping, and post-search stage-round sync helpers.

Public entrypoints remain in ``runs.py``; this module owns the heavy bodies
that used to live only on ``team_workflow_orchestration_service``.

Late-bound facade keeps route imports and monkeypatches on
``team_workflow_orchestration_service`` stable.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pyrate_limiter import Limiter


def _service():
    from core.web.services import team_workflow_orchestration_service

    return team_workflow_orchestration_service


_FORMAL_SEARCH_EVENT_TYPE = "search.tool_result_returned"

_DOI_PRESENTATION_SUFFIXES = frozenset({
    "abstract",
    "full",
    "fulltext",
    "html",
    "pdf",
})


def _source_finding_receipt_binding_keys(value: Any) -> set[str]:
    """Project one candidate/receipt locator to stable evidence identities.

    Search providers commonly return an HTTP arXiv URL for a candidate stored
    with HTTPS, or a publisher presentation URL whose path appends ``/full`` or
    ``/pdf`` to the DOI.  Exact locator comparison therefore rejects real
    provider receipts.  Keep the raw locator, then add only domain identifiers
    that can be derived from the returned locator itself.
    """

    s = _service()
    raw = s._trim_text(value, max_length=1000)
    if not raw:
        return set()
    keys = {raw}
    identity_value = raw.removeprefix("identity:")
    if identity_value != raw:
        keys.add(identity_value)

    normalized_url = s._source_collection_normalized_url(identity_value)
    if normalized_url:
        keys.add(f"url:{normalized_url}")

    arxiv_id = s._source_collection_qwen_url_arxiv_id(identity_value)
    if arxiv_id:
        keys.add(f"arxiv:{arxiv_id.lower()}")

    doi = s._source_collection_normalized_doi(identity_value)
    if doi:
        if s._looks_like_url(identity_value):
            suffix_match = re.search(
                r"(?:/|\.)(abstract|full|fulltext|html|pdf)$",
                doi,
                flags=re.IGNORECASE,
            )
            if suffix_match and suffix_match.group(1).lower() in _DOI_PRESENTATION_SUFFIXES:
                doi = doi[: suffix_match.start()].rstrip("/.")
        if doi:
            keys.add(f"doi:{doi}")
    return keys


def _source_finding_trace_receipt_ref_sets(
    trace: list[dict[str, Any]],
) -> list[set[str]]:
    """Expand projected receipt groups into binding-key sets.

    New events carry ``receiptRefSets`` with one nested group per provider
    result.  Older events only have the flattened ``resultRefs`` projection;
    treat each legacy locator as its own strict group.  A flat list never
    proves that multiple locators belong to one source.
    """

    receipt_ref_sets: list[set[str]] = []
    for item in trace:
        if not isinstance(item, dict):
            continue
        if "receiptRefSets" in item:
            nested = item.get("receiptRefSets")
            if not isinstance(nested, list):
                continue
            for raw_group in nested:
                if isinstance(raw_group, dict):
                    raw_refs = raw_group.get("refs")
                else:
                    raw_refs = raw_group
                if not isinstance(raw_refs, list):
                    continue
                keys = {
                    key
                    for ref in raw_refs
                    for key in _source_finding_receipt_binding_keys(ref)
                }
                if keys:
                    receipt_ref_sets.append(keys)
            continue
        # Legacy events have no per-result mapping.  Keep each locator
        # separate; matching aliases still work because each locator is
        # expanded through the same canonical identity helper.
        for ref in list(item.get("resultRefs") or []):
            keys = _source_finding_receipt_binding_keys(ref)
            if keys:
                receipt_ref_sets.append(keys)
    return receipt_ref_sets


def _source_finding_candidate_receipt_requirements(
    candidate: dict[str, Any],
) -> tuple[set[str], set[str]]:
    """Return the primary and identity keys a candidate must bind to.

    A candidate can carry both a canonical locator and presentation metadata.
    Those fields are useful only when they describe the same source: a real
    provider result may expose a DOI URL, an arXiv URL, and an ``identity:``
    reference for one paper, while a wrong DOI must never be hidden by a
    matching secondary URL.  The primary locator is therefore selected from
    the first identity-bearing locator, and every DOI/arXiv identity declared
    by the candidate must be present in the real receipt set.
    """

    item = candidate if isinstance(candidate, dict) else {}
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    identity_value = str(metadata.get("sourceIdentityKey") or "").strip()
    identity_locator = identity_value
    if identity_locator.lower().startswith("url:"):
        identity_locator = identity_locator[4:].strip()
    locators = [
        item.get("sourceRef"),
        item.get("sourceUrl"),
        item.get("locator"),
        item.get("url"),
        item.get("rawLocation"),
        metadata.get("sourceRef"),
        metadata.get("sourceUrl"),
        metadata.get("url"),
        metadata.get("doi"),
        item.get("doi"),
        item.get("DOI"),
        identity_locator,
    ]
    normalized_locators = [str(value or "").strip() for value in locators if str(value or "").strip()]
    primary_keys: set[str] = set()
    identity_keys: set[str] = set()
    fallback_keys: set[str] = set()
    for locator in normalized_locators:
        keys = _source_finding_receipt_binding_keys(locator)
        if not keys:
            continue
        if not fallback_keys:
            fallback_keys = keys
        candidate_identity_keys = {
            key for key in keys if key.startswith(("doi:", "arxiv:"))
        }
        identity_keys.update(candidate_identity_keys)
        if not primary_keys and candidate_identity_keys:
            primary_keys = keys
    if not primary_keys:
        primary_keys = fallback_keys
    # Distinct DOI/arXiv identities in one candidate are contradictory until
    # a server-owned source record resolves them.  A global run receipt set
    # cannot establish that two identifiers belong to the same paper, so make
    # the candidate unbindable instead of allowing one identity to mask the
    # other.  Matching presentation URLs still collapse to one identity.
    doi_keys = {key for key in identity_keys if key.startswith("doi:")}
    arxiv_keys = {key for key in identity_keys if key.startswith("arxiv:")}
    if len(doi_keys) > 1 or len(arxiv_keys) > 1:
        primary_keys = set()
    return primary_keys, identity_keys


def _source_finding_candidate_receipt_locator_key_sets(
    candidate: dict[str, Any],
) -> list[set[str]]:
    """Return binding keys for every declared candidate locator.

    A DOI and a presentation URL may both describe one result, but that
    relationship is only trusted when one server-owned search event contains
    both bindings.  ``rawLocation`` is a retrieval fallback for records that
    have no explicit locator; when an explicit locator exists it may be a
    provider endpoint and must not be treated as a second source identity.
    """

    item = candidate if isinstance(candidate, dict) else {}
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    identity_value = str(metadata.get("sourceIdentityKey") or "").strip()
    identity_locator = identity_value
    if identity_locator.lower().startswith("url:"):
        identity_locator = identity_locator[4:].strip()
    values = [
        item.get("sourceRef"),
        item.get("sourceUrl"),
        item.get("locator"),
        item.get("url"),
        metadata.get("sourceRef"),
        metadata.get("sourceUrl"),
        metadata.get("url"),
        metadata.get("doi"),
        item.get("doi"),
        item.get("DOI"),
        identity_locator,
    ]
    if not any(str(value or "").strip() for value in values):
        values.append(item.get("rawLocation"))
    groups: list[set[str]] = []
    seen: set[frozenset[str]] = set()
    for value in values:
        keys = _source_finding_receipt_binding_keys(value)
        frozen = frozenset(keys)
        if not frozen or frozen in seen:
            continue
        seen.add(frozen)
        groups.append(keys)
    return groups


def _source_finding_candidate_receipt_is_bound(
    candidate: dict[str, Any],
    receipt_ref_sets: list[set[str]],
) -> bool:
    """Require one real search event to bind every declared identity.

    ``receipt_ref_sets`` is kept per projected search event.  Flattening it
    across a run would let a candidate combine an identity from one result
    with a URL from another result or query and pass the writeback gate.
    """

    primary_keys, identity_keys = _source_finding_candidate_receipt_requirements(candidate)
    locator_key_sets = _source_finding_candidate_receipt_locator_key_sets(candidate)
    if not primary_keys or not locator_key_sets:
        return False
    for event_refs in receipt_ref_sets:
        if not all(keys.intersection(event_refs) for keys in locator_key_sets):
            continue
        if identity_keys and not identity_keys.issubset(event_refs):
            continue
        return True
    return False


def resolve_bound_source_search_context(runtime: dict[str, Any] | None) -> dict[str, Any] | None:
    """Resolve a formal finding turn from server-owned Task/assignment records.

    The persisted message metadata is only a locator.  All receipt authority is
    re-read from the canonical stage task and data-processing assignment stores.
    Ordinary sessions intentionally return ``None`` and retain the generic tool
    behaviour.
    """

    current = runtime if isinstance(runtime, dict) else {}
    if not str(current.get("sessionId") or "").strip() or not str(
        current.get("turnId") or ""
    ).strip():
        return None
    s = _service()
    session_id = s._trim_text(current.get("sessionId"), max_length=160)
    turn_id = s._trim_text(current.get("turnId"), max_length=160)
    agent_id = s._trim_text(current.get("agentId"), max_length=160)
    if not session_id or not turn_id:
        return None
    detail = s.session_service.get_session_detail(
        session_id,
        message_limit=40,
        include_secondary=False,
    )
    if not isinstance(detail, dict):
        return None
    locator: dict[str, Any] = {}
    for message in reversed(list(detail.get("messages") or [])):
        if not isinstance(message, dict):
            continue
        metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
        if s._trim_text(metadata.get("turnId"), max_length=160) != turn_id:
            continue
        if s._trim_text(metadata.get("kind"), max_length=120) != s.SOURCE_COLLECTION_STAGE_SESSION_TASK_KIND:
            continue
        locator = metadata
        break
    if not locator:
        return None
    team_id = s._trim_text(locator.get("teamId"), max_length=128)
    task_id = s._trim_text(
        locator.get("sourceCollectionStageTaskId") or locator.get("taskId"),
        max_length=160,
    )
    if not team_id or not task_id:
        raise RuntimeError("formal source search message has no canonical task locator")
    from .stage_session import _read_source_collection_stage_session_task_record

    task = _read_source_collection_stage_session_task_record(team_id, task_id)
    if not isinstance(task, dict):
        raise RuntimeError("formal source search canonical task is unavailable")
    task_turn = task.get("turn") if isinstance(task.get("turn"), dict) else {}
    if (
        s._trim_text(task.get("sessionId"), max_length=160) != session_id
        or s._trim_text(task_turn.get("turnId"), max_length=160) != turn_id
        or (agent_id and s._trim_text(task.get("agentId"), max_length=160) != agent_id)
    ):
        raise RuntimeError("formal source search canonical task identity mismatch")
    if s._trim_text(task.get("stageId"), max_length=80) != "finding":
        return None
    run_id = s._trim_text(task.get("runId"), max_length=160)
    if not run_id:
        return None
    assignments_payload = s.data_processing_service.list_collection_assignments(run_id)
    allowed_assignment_ids = {
        s._trim_text(item, max_length=128)
        for item in list(task.get("assignmentIds") or [])
        if s._trim_text(item, max_length=128)
    }
    if not allowed_assignment_ids:
        raise RuntimeError("formal source search task has no canonical assignment binding")
    assignments: list[dict[str, Any]] = []
    for assignment in list(assignments_payload.get("assignments") or []):
        if not isinstance(assignment, dict):
            continue
        assignment_id = s._trim_text(assignment.get("assignmentId"), max_length=128)
        if allowed_assignment_ids and assignment_id not in allowed_assignment_ids:
            continue
        if agent_id and s._trim_text(assignment.get("agentId"), max_length=160) not in {"", agent_id}:
            continue
        assignments.append(dict(assignment))
    if not assignments:
        raise RuntimeError("formal source search task assignments are unavailable")
    return {
        "teamId": team_id,
        "sourceCollectionRunId": run_id,
        "workflowRunId": s._trim_text(task.get("workflowRunId"), max_length=160),
        "taskId": task_id,
        "sessionId": session_id,
        "turnId": turn_id,
        "agentId": agent_id,
        "assignments": assignments,
    }


def bind_formal_search_query(
    context: dict[str, Any], query_text: str, *, parent_query_id: str = "",
) -> dict[str, Any]:
    """Bind an Agent-supplied query string to one canonical assigned query."""

    s = _service()
    normalized = " ".join(str(query_text or "").split()).casefold()
    matches: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for assignment in list(context.get("assignments") or []):
        if not isinstance(assignment, dict):
            continue
        for query in _source_collection_assigned_queries(assignment):
            candidate = " ".join(str(query.get("query") or "").split()).casefold()
            if candidate and candidate == normalized:
                matches.append((assignment, query))
    if not matches and parent_query_id:
        return _register_supplemental_search_query(context, query_text, parent_query_id)
    if len(matches) != 1:
        raise RuntimeError(
            "formal source search query must match exactly one server-assigned query; "
            "for a scoped supplemental query, pass parent_query_id from context assignedQueries"
        )
    assignment, query = matches[0]
    if not s._trim_text(query.get("queryId"), max_length=160) or not s._trim_text(
        query.get("perspective") or query.get("perspectiveId"), max_length=80
    ):
        raise RuntimeError("formal source search assignment is missing queryId/perspective")
    return {"assignment": dict(assignment), "query": dict(query)}


def _register_supplemental_search_query(
    context: dict[str, Any], query_text: str, parent_query_id: str,
) -> dict[str, Any]:
    """Register an Agent query under its task-owned base query before provider I/O."""
    s = _service()
    text = " ".join(str(query_text or "").split())
    if not text or len(text) > 1000:
        raise RuntimeError("supplemental source query must contain 1..1000 characters")
    parents = [
        (assignment, query)
        for assignment in context.get("assignments", [])
        for query in _source_collection_assigned_queries(assignment)
        if str(query.get("queryId") or "") == parent_query_id
    ]
    if len(parents) != 1:
        raise RuntimeError("supplemental source query parent must belong to this task assignment")
    assignment, parent = parents[0]
    if not parent.get("perspective"):
        raise RuntimeError("supplemental source query parent has no perspective")
    digest = hashlib.sha256(json.dumps([
        context["sourceCollectionRunId"], assignment["assignmentId"], parent_query_id, text.casefold(),
    ], ensure_ascii=False).encode("utf-8")).hexdigest()[:24]
    query = {**parent, "queryId": f"supplemental-{digest}", "query": text, "parentQueryId": parent_query_id}
    event = _source_collection_execution_event(
        "search.query_registered", assignment=assignment, query=query,
        status="registered", title="Supplemental source query", summary="Registered under task-owned research scope",
    )
    event.update({"parentQueryId": parent_query_id, "taskId": context["taskId"],
        "sessionId": context["sessionId"], "turnId": context["turnId"]})
    path = s._source_collection_storage_artifact_paths(context["teamId"], context["sourceCollectionRunId"])["searchEventsPath"]
    with s._WORKFLOW_LOCK:
        exists = any(item.get("eventType") == "search.query_registered" and item.get("queryId") == query["queryId"]
            for item in s._read_jsonl(path) if isinstance(item, dict))
        if not exists:
            path.parent.mkdir(parents=True, exist_ok=True)
            s._append_jsonl(path, [event])
    return {"assignment": dict(assignment), "query": query}


def _source_finding_provider_result_receipt_refs(result: dict[str, Any]) -> list[str]:
    """Return the URL/DOI/identity refs belonging to one provider result."""

    s = _service()
    url = s._trim_text(result.get("url"), max_length=1000)
    doi = s._trim_text(result.get("doi") or result.get("DOI"), max_length=1000)
    identity = s._source_collection_identity_key(
        source_ref=url,
        raw_location=url,
        doi=doi,
        url=url,
        title=result.get("title"),
        container=result.get("source") or result.get("container"),
        published=result.get("published"),
    )
    refs: list[str] = []
    for value in (url, doi, f"identity:{identity}" if identity else ""):
        if value and value not in refs:
            refs.append(value)
    return refs


def append_bound_tool_search_receipts(
    context: dict[str, Any],
    *,
    binding: dict[str, Any],
    provider_payload: dict[str, Any],
    tool_call_id: str,
    tool_name: str = "batch_web_search_tool",
) -> list[str]:
    """Persist idempotent provider-bound events before results reach the Agent."""

    s = _service()
    assignment = dict(binding["assignment"])
    query = dict(binding["query"])
    results = [item for item in list(provider_payload.get("results") or []) if isinstance(item, dict)]
    provider_rows = [item for item in list(provider_payload.get("providers") or []) if isinstance(item, dict)]
    if not provider_rows:
        provider_rows = [{"provider": "unknown", "status": provider_payload.get("status") or "unknown"}]
    events: list[dict[str, Any]] = []
    for provider_row in provider_rows:
        provider = s._trim_text(provider_row.get("provider"), max_length=80) or "unknown"
        provider_results = [
            item for item in results
            if (s._trim_text(item.get("provider"), max_length=80) or provider) == provider
        ]
        refs: list[str] = []
        receipt_ref_sets: list[list[str]] = []
        for result in provider_results:
            result_refs = _source_finding_provider_result_receipt_refs(result)
            if result_refs:
                receipt_ref_sets.append(result_refs)
                refs.extend(result_refs)
        status = s._trim_text(provider_row.get("status"), max_length=80).lower()
        event_type = (
            "search.failed"
            if status in {"failed", "error"}
            else _FORMAL_SEARCH_EVENT_TYPE
            if refs
            else "search.executed"
        )
        receipt_key = hashlib.sha256(
            "|".join(
                [
                    str(context.get("sourceCollectionRunId") or ""),
                    str(assignment.get("assignmentId") or ""),
                    str(query.get("queryId") or ""),
                    provider,
                    str(tool_call_id or ""),
                    tool_name,
                    status,
                    json.dumps(refs, ensure_ascii=False),
                ]
            ).encode("utf-8", errors="replace")
        ).hexdigest()
        event = _source_collection_execution_event(
            event_type,
            assignment=assignment,
            query=query,
            status="blocked" if event_type == "search.failed" else ("completed" if refs else "returned"),
            title=f"Tool search {provider}: {query.get('query') or ''}",
            summary=(
                f"Provider returned {len(provider_results)} accepted structured result(s) "
                f"through {tool_name}."
            ),
            refs=refs,
            raw_location=refs[0] if refs else "",
            provider=provider,
            reason=s._trim_text(provider_row.get("error"), max_length=80),
        )
        event.update(
            {
                "refs": list(dict.fromkeys(refs)),
                "receiptRefSets": receipt_ref_sets,
                "parentQueryId": str(query.get("parentQueryId") or ""),
                "receiptKey": receipt_key,
                "toolName": tool_name,
                "toolCallId": s._trim_text(tool_call_id, max_length=160),
                "sessionId": s._trim_text(context.get("sessionId"), max_length=160),
                "turnId": s._trim_text(context.get("turnId"), max_length=160),
                "taskId": s._trim_text(context.get("taskId"), max_length=160),
            }
        )
        events.append(event)
    paths = s._source_collection_storage_artifact_paths(
        str(context.get("teamId") or ""),
        str(context.get("sourceCollectionRunId") or ""),
    )
    with s._WORKFLOW_LOCK:
        existing_by_key = {
            s._trim_text(item.get("receiptKey"), max_length=64): s._trim_text(
                item.get("eventId"), max_length=160
            )
            for item in s._read_jsonl(paths["searchEventsPath"])
            if isinstance(item, dict) and s._trim_text(item.get("receiptKey"), max_length=64)
        }
        pending = [event for event in events if event["receiptKey"] not in existing_by_key]
        if pending:
            paths["runDirectory"].mkdir(parents=True, exist_ok=True)
            paths["artifactsDirectory"].mkdir(parents=True, exist_ok=True)
            s._append_jsonl(paths["searchEventsPath"], pending)
    return [
        existing_by_key.get(str(event["receiptKey"])) or str(event["eventId"])
        for event in events
    ]


def validate_source_finding_receipt_payload(
    payload: dict[str, Any],
    *,
    require_candidate_receipt_binding: bool = False,
) -> dict[str, Any]:
    """Single semantic gate for both legacy completion and Ledger read-back."""

    required = {"mechanism", "independent_baseline", "limitation_or_null", "falsification"}
    perspectives = {str(item or "").strip().lower() for item in list(payload.get("perspectives") or [])}
    queries = [str(item or "").strip() for item in list(payload.get("queries") or []) if str(item or "").strip()]
    candidates = [item for item in list(payload.get("candidateSources") or []) if isinstance(item, dict)]
    counter = [item for item in list(payload.get("counterEvidenceCandidateSources") or []) if isinstance(item, dict)]
    trace = [item for item in list(payload.get("searchTrace") or []) if isinstance(item, dict)]
    terminal = {
        str(item.get("perspective") or "").strip().lower()
        for item in trace
        if str(item.get("status") or "").strip().lower()
        in {"found", "duplicate", "excluded", "failed", "no_credible_source"}
        and list(item.get("eventIds") or [])
    }
    candidate_perspectives = {
        str(item.get("perspective") or item.get("perspectiveId") or "").strip().lower()
        for item in candidates
    }
    receipt_ref_sets = _source_finding_trace_receipt_ref_sets(trace)
    unbound_candidates: list[str] = []
    for candidate in candidates:
        is_bound = _source_finding_candidate_receipt_is_bound(
            candidate,
            receipt_ref_sets,
        )
        if require_candidate_receipt_binding and not is_bound:
            unbound_candidates.append(str(candidate.get("candidateId") or candidate.get("sourceId") or "unknown"))
    missing_perspectives = sorted(required - perspectives)
    missing_terminal = sorted(required - terminal)
    missing_primary = sorted({"mechanism", "independent_baseline"} - candidate_perspectives)
    if missing_perspectives or missing_terminal or missing_primary or not queries or not candidates or unbound_candidates:
        raise ValueError(
            "source finding requires receipt-bound terminal searches and candidates; "
            f"missingPerspectives={missing_perspectives} missingTerminalTraces={missing_terminal} "
            f"missingPrimarySources={missing_primary} unboundCandidates={unbound_candidates}"
        )
    if not counter:
        no_source = {
            str(item.get("perspective") or "").strip().lower()
            for item in trace
            if str(item.get("status") or "").strip().lower() == "no_credible_source"
            and list(item.get("eventIds") or [])
            and str(item.get("failureReason") or "").strip()
        }
        if {"limitation_or_null", "falsification"}.issubset(no_source):
            raise ValueError("source finding needs review: both negative perspectives ended without a credible source")
        raise ValueError("source finding requires a real limitation, null-result or falsification candidate")
    return {
        "perspectiveCount": len(perspectives),
        "queryCount": len(queries),
        "candidateCount": len(candidates),
        "counterEvidenceCandidateCount": len(counter),
        "requiredPerspectives": sorted(required),
        "missingPerspectives": missing_perspectives,
        "missingTerminalTraces": missing_terminal,
        "missingPrimarySources": missing_primary,
        "unboundCandidateIds": unbound_candidates,
    }


# ---------------------------------------------------------------------------
# Global per-provider HTTP rate limiting and bounded retry/backoff.
#
# The search kernel runs concurrently across background worker threads, so a
# thread-local ``time.sleep`` cannot enforce provider etiquette: parallel
# queries would still hit the same provider inside one interval window.  Each
# provider instead shares one process-wide ``Limiter``; ``try_acquire`` blocks
# the calling thread until a permit is available, which serializes real HTTP
# attempts per provider no matter which thread issues them.
# ---------------------------------------------------------------------------

# Shared polite-pool contact for providers that ask callers for a stable
# mailto identity.  Not a secret; mirrors the OpenAlex contact already
# embedded by ``_openalex_search_url`` in facade_helpers.
_SOURCE_COLLECTION_CONTACT_MAILTO = "challenge-cup-research@localhost"

# Rate limit per provider key (keys match the ``SOURCE_COLLECTION_SEARCH_PROVIDER_*``
# constants on the orchestration service):
# - arxiv_api: arXiv API etiquette asks for at most one request every 3 seconds.
# - crossref_rest_api: the Crossref polite pool serves ~3 requests/second when
#   a mailto contact is supplied (injected per request below).
# - openalex_api: the OpenAlex polite pool is documented at 10 req/s with a
#   mailto contact; run at half of that to leave headroom for retry bursts.
# - qwen_web_search: the run-level deep-search supplement bills per executed
#   search and has no published per-key RPS contract; serialize at 1 req/s so
#   overlapping executions cannot burst the account (one call per run by
#   design, but the limiter still guards concurrent runs).
# Store (permits, interval milliseconds) without importing the limiter package
# and its multiprocessing backends while HTTP routes are being registered.
_SOURCE_COLLECTION_PROVIDER_RATE_LIMITS: dict[str, tuple[int, int]] = {
    "arxiv_api": (1, 3000),
    "crossref_rest_api": (3, 1000),
    "openalex_api": (5, 1000),
    "qwen_web_search": (1, 1000),
}
_SOURCE_COLLECTION_RATE_LIMITER_LOCK = threading.Lock()
_SOURCE_COLLECTION_RATE_LIMITERS: dict[str, Limiter] = {}

# Bounded exponential backoff for transient HTTP failures: the first attempt
# plus at most three retries waiting 1s/2s/4s (429 responses follow
# Retry-After instead, defaulting to 5s).
_SOURCE_COLLECTION_SEARCH_HTTP_MAX_ATTEMPTS = 4
_SOURCE_COLLECTION_SEARCH_HTTP_TIMEOUT_SECONDS = 15
_SOURCE_COLLECTION_SEARCH_RATE_LIMIT_DEFAULT_BACKOFF_SECONDS = 5.0

# The Qwen deep-search call runs a live multi-round web search under the hood,
# so it can legitimately take longer than the academic metadata APIs.  It is
# still an optional supplement: cap one attempt at 120s so an unavailable or
# slow DashScope request cannot pin a source-collection worker for minutes.
# Operators may choose a shorter budget, but cannot raise the hard cap here.
_SOURCE_COLLECTION_QWEN_SEARCH_HTTP_TIMEOUT_DEFAULT_SECONDS = 120.0
_SOURCE_COLLECTION_QWEN_SEARCH_HTTP_TIMEOUT_MAX_SECONDS = 120.0
_SOURCE_COLLECTION_QWEN_SEARCH_HTTP_TIMEOUT_SECONDS_ENV = (
    "VIBELUTION_SOURCE_COLLECTION_QWEN_SEARCH_TIMEOUT_SECONDS"
)

# The deep-search supplement emits exactly one run-level execution event whose
# ``answerText`` keeps the model synthesis for the downstream extractor.  The
# synthesis is bounded so the events JSONL stays a bounded artifact.
_SOURCE_COLLECTION_QWEN_DEEP_SEARCH_ANSWER_MAX_CHARS = 8000
_SOURCE_COLLECTION_QWEN_DEEP_SEARCH_EXECUTED_EVENT = "search.qwen_deep_search.executed"
_SOURCE_COLLECTION_QWEN_DEEP_SEARCH_SKIPPED_EVENT = "search.qwen_deep_search.skipped"

# A server-supplied ``Retry-After`` is honored, but only up to this cap: a
# throttling provider reporting hours must never pin a background worker
# thread (production incident 2026-09-02: two collectors slept on a huge
# OpenAlex Retry-After and the run hung at "资料搜集 7/9").
_SOURCE_COLLECTION_RETRY_AFTER_MAX_DEFAULT_SECONDS = 30.0
_SOURCE_COLLECTION_RETRY_AFTER_MAX_SECONDS_ENV = "VIBELUTION_SOURCE_COLLECTION_RETRY_AFTER_MAX_SECONDS"

# One search execution (one dprun execution) may spend at most this much
# total time sleeping in backoff across all its queries, providers, and
# retries; once the budget is exhausted, backoff sleeps become no-ops and
# the bounded retry loop fails remaining queries through the existing
# per-query error path, so a run can never hang on provider throttling.
_SOURCE_COLLECTION_BACKOFF_BUDGET_DEFAULT_SECONDS = 120.0
_SOURCE_COLLECTION_BACKOFF_BUDGET_SECONDS_ENV = "VIBELUTION_SOURCE_COLLECTION_BACKOFF_BUDGET_SECONDS"

# Per-thread budget state: each search execution runs synchronously on one
# worker thread, so a thread-local remaining budget scopes the cap to a
# single execution without changing any transport signature.  Unset state
# keeps direct helper calls (and existing tests) on the legacy behavior.
_SOURCE_COLLECTION_BACKOFF_BUDGET_STATE = threading.local()

# Provider-level 429 cooldown windows (process-wide, shared across threads).
#
# When one provider proves hard-throttled — a 429 whose Retry-After exceeds
# the honored cap, or a 429 that survives the whole bounded retry ladder —
# later searches skip that provider for a cooldown window instead of burning
# wall-clock on doomed HTTP attempts (live evidence 2026-09-02: openalex_api
# answered 429 through an entire run while every retry still waited out its
# Retry-After clamp, costing 1-2 minutes per query).  Cooldowns expire on
# their own, escalate when a provider relapses without a successful call in
# between, and never permanently drop a provider: the first successful call
# resets everything.  Provider etiquette limiters above are unaffected.
_SOURCE_COLLECTION_429_COOLDOWN_DEFAULT_SECONDS = 300.0
_SOURCE_COLLECTION_429_COOLDOWN_MIN_SECONDS = 60.0
_SOURCE_COLLECTION_429_COOLDOWN_MAX_SECONDS = 1800.0
_SOURCE_COLLECTION_429_COOLDOWN_SECONDS_ENV = "VIBELUTION_SOURCE_COLLECTION_429_COOLDOWN_SECONDS"
_SOURCE_COLLECTION_429_COOLDOWN_LOCK = threading.Lock()
# provider -> {"until": monotonic deadline seconds, "streak": float count of
# consecutive cooldowns without an intervening successful call}
_SOURCE_COLLECTION_429_COOLDOWNS: dict[str, dict[str, float]] = {}


def _source_collection_rate_limiter(provider: str) -> Limiter | None:
    """Return the shared limiter for one provider (``None`` = unlimited)."""
    rate = _SOURCE_COLLECTION_PROVIDER_RATE_LIMITS.get(provider)
    if rate is None:
        return None
    with _SOURCE_COLLECTION_RATE_LIMITER_LOCK:
        limiter = _SOURCE_COLLECTION_RATE_LIMITERS.get(provider)
        if limiter is None:
            from pyrate_limiter import Limiter, Rate

            limiter = Limiter(Rate(*rate))
            _SOURCE_COLLECTION_RATE_LIMITERS[provider] = limiter
        return limiter


def _source_collection_url_with_mailto(url: str) -> str:
    """Append the polite-pool mailto contact to a provider search URL.

    Crossref serves requests from its polite pool (higher quota, fewer
    auth walls) when a ``mailto`` parameter is present; OpenAlex already
    embeds one in ``_openalex_search_url``, so this is a no-op there.
    """
    parts = urllib.parse.urlsplit(url)
    pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if any(key == "mailto" for key, _value in pairs):
        return url
    pairs.append(("mailto", _SOURCE_COLLECTION_CONTACT_MAILTO))
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(pairs)))


def _source_collection_env_seconds(name: str, default: float) -> float:
    """Read one positive float knob from the environment (invalid = default)."""
    raw = str(os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _source_collection_retry_after_max_seconds() -> float:
    return _source_collection_env_seconds(
        _SOURCE_COLLECTION_RETRY_AFTER_MAX_SECONDS_ENV,
        _SOURCE_COLLECTION_RETRY_AFTER_MAX_DEFAULT_SECONDS,
    )


def _source_collection_backoff_budget_seconds() -> float:
    return _source_collection_env_seconds(
        _SOURCE_COLLECTION_BACKOFF_BUDGET_SECONDS_ENV,
        _SOURCE_COLLECTION_BACKOFF_BUDGET_DEFAULT_SECONDS,
    )


def _source_collection_activate_backoff_budget() -> None:
    """Start one search execution's backoff budget on the calling thread."""
    _SOURCE_COLLECTION_BACKOFF_BUDGET_STATE.remaining_seconds = (
        _source_collection_backoff_budget_seconds()
    )


def _source_collection_clear_backoff_budget() -> None:
    _SOURCE_COLLECTION_BACKOFF_BUDGET_STATE.remaining_seconds = None


def _source_collection_backoff_sleep(seconds: float) -> None:
    """Sleep for a backoff wait, charged against the active execution budget.

    Without an active budget this is a plain ``time.sleep`` (legacy behavior).
    With one active, the wait is truncated to the remaining budget, and once
    the budget is exhausted no sleep happens at all so the bounded retry loop
    fails fast through the existing per-query error path.
    """
    remaining = getattr(_SOURCE_COLLECTION_BACKOFF_BUDGET_STATE, "remaining_seconds", None)
    if remaining is not None:
        if remaining <= 0:
            return
        seconds = min(seconds, remaining)
        _SOURCE_COLLECTION_BACKOFF_BUDGET_STATE.remaining_seconds = remaining - seconds
    time.sleep(seconds)


def _source_collection_retry_after_raw_seconds(headers: Any) -> float | None:
    """Raw numeric ``Retry-After`` seconds, or ``None`` when absent/unusable.

    Only the numeric form counts; missing headers, HTTP-date values, and
    parse failures return ``None`` so callers can distinguish an unusable
    header from an explicit (possibly too long) server-provided wait.
    """
    raw = headers.get("Retry-After") if headers is not None else None
    if not raw:
        return None
    try:
        return float(str(raw).strip())
    except ValueError:
        return None


def _source_collection_retry_after_seconds(headers: Any) -> float:
    """Read ``Retry-After`` seconds from a 429 response's headers.

    Only the numeric form is honored; HTTP-date values (rare for these APIs)
    fall back to the default backoff instead of failing the request.  The
    server value is honored up to ``_source_collection_retry_after_max_seconds``
    so a huge Retry-After cannot pin a worker thread; parse failures keep the
    default backoff and non-positive values keep the pre-existing
    ``max(0.0, ...)`` clamp.
    """
    raw = _source_collection_retry_after_raw_seconds(headers)
    if raw is None:
        return _SOURCE_COLLECTION_SEARCH_RATE_LIMIT_DEFAULT_BACKOFF_SECONDS
    return min(max(0.0, raw), _source_collection_retry_after_max_seconds())


def _source_collection_retry_after_requests_cooldown(headers: Any) -> bool:
    """True when a 429 asked for a wait beyond the honored Retry-After cap.

    Such a provider is throttled on its own (much longer) schedule: waiting
    out the clamp and retrying cannot rescue this call, and follow-up calls
    should skip the provider for a cooldown window instead of repeating the
    clamp-and-retry ladder.
    """
    raw = _source_collection_retry_after_raw_seconds(headers)
    return raw is not None and raw > _source_collection_retry_after_max_seconds()


def _source_collection_429_cooldown_seconds() -> float:
    """Base 429 cooldown window, clamped to [60s, 30min] (default 5min)."""
    default = _SOURCE_COLLECTION_429_COOLDOWN_DEFAULT_SECONDS
    raw = str(os.environ.get(_SOURCE_COLLECTION_429_COOLDOWN_SECONDS_ENV) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value <= 0:
        return default
    return min(
        max(value, _SOURCE_COLLECTION_429_COOLDOWN_MIN_SECONDS),
        _SOURCE_COLLECTION_429_COOLDOWN_MAX_SECONDS,
    )


def _source_collection_provider_cooldown_remaining(provider: str) -> float:
    """Seconds left in one provider's 429 cooldown window (0 = not cooling)."""
    with _SOURCE_COLLECTION_429_COOLDOWN_LOCK:
        state = _SOURCE_COLLECTION_429_COOLDOWNS.get(provider)
        if state is None:
            return 0.0
        return max(0.0, float(state.get("until") or 0.0) - time.monotonic())


def _source_collection_enter_provider_cooldown(provider: str) -> float:
    """Open one provider's 429 cooldown window; returns the window length.

    Consecutive cooldowns without an intervening successful call double the
    window (capped at 30min); any later successful call resets the streak.
    """
    base = _source_collection_429_cooldown_seconds()
    with _SOURCE_COLLECTION_429_COOLDOWN_LOCK:
        state = _SOURCE_COLLECTION_429_COOLDOWNS.get(provider)
        streak = int((state or {}).get("streak") or 0) + 1
        duration = min(
            base * (2 ** (streak - 1)),
            _SOURCE_COLLECTION_429_COOLDOWN_MAX_SECONDS,
        )
        _SOURCE_COLLECTION_429_COOLDOWNS[provider] = {
            "until": time.monotonic() + duration,
            "streak": float(streak),
        }
        return duration


def _source_collection_clear_provider_cooldown(provider: str) -> None:
    """Forget one provider's cooldown state (successful-call reset)."""
    with _SOURCE_COLLECTION_429_COOLDOWN_LOCK:
        _SOURCE_COLLECTION_429_COOLDOWNS.pop(provider, None)


def _source_collection_provider_cooldown_error(provider: str) -> str:
    """Fast-fail message while a provider is cooling down ("" = search freely)."""
    remaining = _source_collection_provider_cooldown_remaining(provider)
    if remaining <= 0:
        return ""
    return (
        f"{provider} is in a 429 cooldown window for another {int(remaining)}s; "
        "the provider stayed rate-limited, so this search skipped it without an HTTP call."
    )


def _source_collection_rate_limited_http_get(
    url: str,
    *,
    headers: dict[str, str],
    provider: str,
) -> bytes:
    """Perform one rate-limited GET with bounded exponential backoff.

    Every real HTTP attempt, including retries, first acquires a permit from
    the shared per-provider limiter.  Transient failures (``URLError``,
    socket timeouts, HTTP 5xx) are retried up to three times waiting
    1s/2s/4s; a 429 waits for ``Retry-After`` seconds (default 5s), clamped
    to ``_source_collection_retry_after_max_seconds``.  All waits are charged
    against the calling execution's backoff budget when one is active.  Other
    client errors (4xx) are raised immediately.  The last error is re-raised
    so callers keep their existing failure semantics.

    A 429 that asks for more than the Retry-After cap opens the provider's
    429 cooldown window immediately (concurrent searches stop repeating the
    clamp ladder), and a provider still answering 429 after the whole retry
    ladder opens it too.  A successful response clears the provider's
    cooldown state — except when this same call just opened it via an
    explicit over-cap Retry-After, where the server's back-off instruction
    outranks one lucky retry.
    """
    limiter = _source_collection_rate_limiter(provider)
    last_error: Exception | None = None
    next_delay = 1.0
    cooled_this_call = False
    for attempt in range(_SOURCE_COLLECTION_SEARCH_HTTP_MAX_ATTEMPTS):
        if attempt:
            _source_collection_backoff_sleep(next_delay)
        if limiter is not None:
            limiter.try_acquire(provider)
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(
                request, timeout=_SOURCE_COLLECTION_SEARCH_HTTP_TIMEOUT_SECONDS
            ) as response:
                payload = response.read()
            if not cooled_this_call:
                _source_collection_clear_provider_cooldown(provider)
            return payload
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                next_delay = _source_collection_retry_after_seconds(exc.headers)
                if _source_collection_retry_after_requests_cooldown(exc.headers):
                    _source_collection_enter_provider_cooldown(provider)
                    cooled_this_call = True
            elif exc.code >= 500:
                next_delay = 2.0**attempt
            else:
                raise
            last_error = exc
        except (OSError, urllib.error.URLError) as exc:
            next_delay = 2.0**attempt
            last_error = exc
    assert last_error is not None
    if isinstance(last_error, urllib.error.HTTPError) and last_error.code == 429:
        # Still throttled after the whole polite retry ladder: stop paying
        # the Retry-After waits on every following query for this provider.
        _source_collection_enter_provider_cooldown(provider)
    raise last_error


def _source_collection_qwen_http_post_json(
    url: str,
    *,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> bytes:
    """POST one Qwen request with a hard wall-clock deadline.

    ``httpx``'s read timeout is a per-read/chunk timeout and can be extended
    indefinitely by a server that trickles bytes.  A short-lived timer closes
    the client, matching the existing cancellable LLM transport pattern while
    retaining httpx's system proxy handling.  This supplement deliberately
    has no retry ladder: academic providers remain responsible for ordinary
    metadata retry behavior.
    """

    bounded_timeout = min(
        max(float(timeout), 0.001),
        _SOURCE_COLLECTION_QWEN_SEARCH_HTTP_TIMEOUT_MAX_SECONDS,
    )
    deadline = time.monotonic() + bounded_timeout
    try:
        import httpx
    except Exception as exc:  # pragma: no cover - httpx is a project dependency
        raise urllib.error.URLError("httpx is unavailable for Qwen deep search") from exc
    client = httpx.Client(
        timeout=bounded_timeout,
        follow_redirects=False,
        trust_env=True,
    )
    deadline_fired = threading.Event()

    def abort_client() -> None:
        deadline_fired.set()
        try:
            client.close()
        except Exception:  # noqa: BLE001 - deadline cleanup must not mask transport errors
            pass

    timer = threading.Timer(bounded_timeout, abort_client)
    timer.daemon = True
    timer.start()
    try:
        try:
            response = client.post(
                url,
                headers=headers,
                content=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            )
            if response.status_code >= 400:
                raise urllib.error.HTTPError(
                    url,
                    response.status_code,
                    response.reason_phrase,
                    dict(response.headers),
                    None,
                )
            payload_bytes = response.content
        except Exception as exc:  # noqa: BLE001 - preserve non-deadline transport errors
            if deadline_fired.is_set() or time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Qwen deep-search HTTP request exceeded {bounded_timeout:g}s deadline"
                ) from exc
            if isinstance(exc, (urllib.error.HTTPError, urllib.error.URLError)):
                raise
            raise urllib.error.URLError(exc) from exc
        if deadline_fired.is_set() or time.monotonic() >= deadline:
            raise TimeoutError(
                f"Qwen deep-search HTTP request exceeded {bounded_timeout:g}s deadline"
            )
        return payload_bytes
    finally:
        timer.cancel()
        client.close()
        timer.join(timeout=0.2)


def _source_collection_rate_limited_http_post_json(
    url: str,
    *,
    payload: dict[str, Any],
    headers: dict[str, str],
    provider: str,
    timeout: float,
) -> bytes:
    """Perform one rate-limited JSON POST with bounded exponential backoff.

    Mirror of ``_source_collection_rate_limited_http_get`` for the one search
    contract whose transport is a POST (the qwen_web_search run-level
    deep-search call to the DashScope compatible-mode Responses endpoint).
    Same ladder: transient failures (``URLError``, socket timeouts, HTTP 5xx)
    retry up to three times waiting 1s/2s/4s, a 429 honors ``Retry-After``
    (clamped, cooldown on over-cap waits), other 4xx responses raise
    immediately (a rejected request will never succeed on retry), and all
    waits are charged against the active execution's backoff budget.  The
    request body is deterministic JSON so retries re-send the same call.
    """
    limiter = _source_collection_rate_limiter(provider)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_error: Exception | None = None
    next_delay = 1.0
    cooled_this_call = False
    for attempt in range(_SOURCE_COLLECTION_SEARCH_HTTP_MAX_ATTEMPTS):
        if attempt:
            _source_collection_backoff_sleep(next_delay)
        if limiter is not None:
            limiter.try_acquire(provider)
        request = urllib.request.Request(
            url,
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload_bytes = response.read()
            if not cooled_this_call:
                _source_collection_clear_provider_cooldown(provider)
            return payload_bytes
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                next_delay = _source_collection_retry_after_seconds(exc.headers)
                if _source_collection_retry_after_requests_cooldown(exc.headers):
                    _source_collection_enter_provider_cooldown(provider)
                    cooled_this_call = True
            elif exc.code >= 500:
                next_delay = 2.0**attempt
            else:
                raise
            last_error = exc
        except (OSError, urllib.error.URLError) as exc:
            next_delay = 2.0**attempt
            last_error = exc
    assert last_error is not None
    if isinstance(last_error, urllib.error.HTTPError) and last_error.code == 429:
        _source_collection_enter_provider_cooldown(provider)
    raise last_error


def _source_collection_search_background_response(
    *,
    team_id: str,
    run_id: str,
    provider: str,
    run: dict[str, Any],
    run_status: dict[str, Any],
    storage_artifacts: dict[str, str],
    assignments: list[dict[str, Any]],
    records: list[dict[str, Any]],
    active_snapshot: dict[str, Any],
    already_running: bool,
) -> dict[str, Any]:
    s = _service()
    return {
        "schemaVersion": s.SCHEMA_VERSION,
        "teamId": team_id,
        "runId": run_id,
        "status": "accepted",
        "executionMode": "background",
        "accepted": True,
        "alreadyRunning": already_running,
        "provider": provider,
        "executedQueryCount": 0,
        "skippedQueryCount": 0,
        "failedQueryCount": 0,
        "resultCount": 0,
        "recordCount": len(records),
        "outputCount": 0,
        "importedCount": 0,
        "run": run,
        "runStatus": run_status,
        "storageArtifacts": storage_artifacts,
        "assignments": assignments,
        "outputs": [],
        "createdRecords": [],
        "imported": [],
        "executionEvents": [],
        "activeWorkRun": active_snapshot,
        "boundaries": {
            "externalSearchTriggered": False,
            "externalSearchQueued": True,
            "metadataOnlyDownload": True,
            "writesFormalKnowledge": False,
            "writesRag": False,
            "writesOfficialGraph": False,
        },
        "nextActions": [
            "The background source collection worker is running and will write DataRecords and source_manifest candidates.",
            "Keep this page open or return later; run status and assignments can refresh without blocking the request.",
        ],
    }


def _source_collection_circuit_provider_order(run: dict[str, Any]) -> list[str]:
    """Read the evidence-request circuit provider order off a rewrite run.

    Returns [] for every run without ``metadata.searchCircuit`` (all legacy
    and original-path runs), keeping the default provider order unchanged.
    """
    s = _service()
    metadata = run.get("metadata") if isinstance(run.get("metadata"), dict) else {}
    circuit = metadata.get("searchCircuit") if isinstance(metadata.get("searchCircuit"), dict) else {}
    order = [s._trim_text(item, max_length=80) for item in list(circuit.get("providerOrder") or [])]
    supported = [item for item in order if item in s.SOURCE_COLLECTION_SEARCH_PROVIDERS]
    return list(dict.fromkeys(supported))


def _remediate_failed_source_collection_background_worker(team_id: str, run_id: str, exc: Exception) -> None:
    """Best-effort liveness cleanup after an escaped background-worker error.

    The search worker is a bare daemon thread: without this cleanup an
    uncaught exception would evaporate silently — the data-processing run
    stays "collecting", the work-run snapshot stays active, and every later
    start short-circuits on the already-running guard forever.  Each step is
    individually fail-safe; the original exception must never be masked.
    """
    s = _service()
    error_summary = f"{type(exc).__name__}: {s._trim_text(exc, max_length=300)}"
    try:
        print(
            f"[source-collection] background worker failed teamId={team_id} runId={run_id} error={error_summary}",
            file=sys.stderr,
            flush=True,
        )
    except Exception:  # noqa: BLE001, S110 - stderr breadcrumb must never mask remediation
        pass
    # Terminal work-run snapshot (same failure shape as the sync path) so the
    # active index no longer pins a dead worker.
    try:
        run = s.data_processing_service.get_processing_run(run_id)
        team = s.team_service.get_team(team_id)
        assignments_payload = s.data_processing_service.list_collection_assignments(run_id)
        records_payload = s.data_processing_service.list_records(run_id)
        s._persist_source_collection_work_run(
            team_id,
            run_id,
            status="failed",
            current_phase="failed",
            run=run,
            team=team,
            assignments=[item for item in list(assignments_payload.get("assignments") or []) if isinstance(item, dict)],
            records=[item for item in list(records_payload.get("records") or []) if isinstance(item, dict)],
            summary="资料搜索后台执行失败。",
            active=False,
            error=str(exc),
            error_type=type(exc).__name__,
        )
    except Exception:  # noqa: BLE001, S110 - snapshot remediation is best-effort
        pass
    # Terminal data-processing run so liveness gates stop treating it as in
    # flight (idempotent and terminal-preserving; a missing run raises and is
    # swallowed here).
    try:
        s.data_processing_service.fail_processing_run(
            run_id,
            reason=f"source_collection_background_failed: {type(exc).__name__}",
        )
    except Exception:  # noqa: BLE001, S110 - liveness marking is best-effort
        pass


def _run_source_collection_search_background(team_id: str, run_id: str, payload: dict[str, Any]) -> None:
    s = _service()
    try:
        result = s.execute_source_collection_search(team_id, run_id, payload)
    except Exception as exc:
        s._record_workflow_event(
            "source_collection.search_background_failed",
            team_id,
            level="error",
            outcome="error",
            fields={
                "runId": run_id,
                "errorType": type(exc).__name__,
                "error": s._trim_text(exc, max_length=500),
            },
        )
        _remediate_failed_source_collection_background_worker(team_id, run_id, exc)
        return
    s._record_workflow_event(
        "source_collection.search_background_completed",
        team_id,
        fields={
            "runId": run_id,
            "status": s._trim_text(result.get("status"), max_length=80),
            "executedQueryCount": s._source_collection_count(result.get("executedQueryCount")),
            "recordCount": s._source_collection_count(result.get("recordCount")),
            "importedCount": s._source_collection_count(result.get("importedCount")),
        },
    )


def _execute_source_collection_search_impl(team_id: str, run_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run one search execution under a bounded total backoff budget.

    The budget covers every transport backoff sleep (429 Retry-After waits
    and exponential retry waits) issued on this execution's thread.  Once it
    is exhausted, remaining queries fail fast through the existing per-query
    error path (recorded as ``search.failed`` events and failed-query counts)
    instead of sleeping, so a run can never hang on provider throttling.
    """
    _source_collection_activate_backoff_budget()
    try:
        return _execute_source_collection_search_body(team_id, run_id, payload)
    finally:
        _source_collection_clear_backoff_budget()


def _execute_source_collection_search_body(team_id: str, run_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    s = _service()
    normalized_team_id = s._normalize_required_id(team_id, "Team id is required.")
    normalized_run_id = s._normalize_required_id(run_id, "Data processing run id is required.")
    s.team_service.get_team(normalized_team_id)
    request_payload = payload if isinstance(payload, dict) else {}
    requested_provider = s._trim_text(request_payload.get("provider"), max_length=80)
    if requested_provider and requested_provider not in s.SOURCE_COLLECTION_SEARCH_PROVIDERS:
        raise s.TeamWorkflowOrchestrationError(f"Unsupported source collection search provider: {requested_provider}")
    providers = (requested_provider,) if requested_provider else tuple(s.SOURCE_COLLECTION_SEARCH_PROVIDERS)
    provider = requested_provider or s.SOURCE_COLLECTION_SEARCH_PROVIDERS[0]
    max_queries = s._normalize_int(
        request_payload.get("maxQueries"),
        default=s.SOURCE_COLLECTION_SEARCH_EXECUTION_DEFAULT_MAX_QUERIES,
        minimum=1,
        maximum=s.SOURCE_COLLECTION_SEARCH_EXECUTION_MAX_QUERIES,
    )
    max_results_per_query = s._normalize_int(
        request_payload.get("maxResultsPerQuery"),
        default=s.SOURCE_COLLECTION_SEARCH_EXECUTION_DEFAULT_RESULTS_PER_QUERY,
        minimum=1,
        maximum=s.SOURCE_COLLECTION_SEARCH_EXECUTION_MAX_RESULTS_PER_QUERY,
    )
    target_assignment_ids = set(s._normalize_text_list(request_payload.get("assignmentIds"), max_items=16, max_length=128))
    target_agent_role = s._normalize_source_collection_agent_role(request_payload.get("agentRole"))
    force = bool(request_payload.get("force"))
    try:
        run = s.data_processing_service.get_processing_run(normalized_run_id)
        assignments_payload = s.data_processing_service.list_collection_assignments(normalized_run_id)
        records_payload = s.data_processing_service.list_records(normalized_run_id)
        outputs_payload = s.data_processing_service.list_collection_outputs(normalized_run_id)
    except s.data_processing_service.DataProcessingError as exc:
        raise s.TeamWorkflowOrchestrationError(str(exc)) from exc
    run_scope = run.get("scope") if isinstance(run.get("scope"), dict) else {}
    run_team_id = s._trim_text(run_scope.get("teamId"), max_length=128)
    if run_team_id and run_team_id != normalized_team_id:
        raise s.TeamWorkflowOrchestrationError("Data processing run does not belong to this team.")
    circuit_provider_order: list[str] = []
    if not requested_provider:
        circuit_provider_order = _source_collection_circuit_provider_order(run)
        if circuit_provider_order:
            # Evidence-request circuit rewrite run: execute the variant's
            # provider priority order instead of the default order.  Only
            # runs carrying run.metadata.searchCircuit are affected.
            providers = tuple(circuit_provider_order)
            provider = circuit_provider_order[0]
    assignments = [item for item in list(assignments_payload.get("assignments") or []) if isinstance(item, dict)]
    existing_records = [item for item in list(records_payload.get("records") or []) if isinstance(item, dict)]
    existing_outputs = [item for item in list(outputs_payload.get("outputs") or []) if isinstance(item, dict)]
    existing_query_ids = s._source_collection_attempted_query_ids(existing_records, existing_outputs)
    existing_identity_records = s._source_collection_existing_identity_records(existing_records)
    execution_events: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []
    created_records: list[dict[str, Any]] = []
    imported: list[dict[str, Any]] = []
    storage_artifacts = s._source_collection_storage_artifacts(normalized_team_id, normalized_run_id)
    attempted_query_count = 0
    executed_query_count = 0
    skipped_query_count = 0
    failed_query_count = 0
    result_count = 0
    rejected_result_count = 0
    skipped_duplicate_count = 0
    filtered_excluded_count = 0
    duplicate_source_keys: list[str] = []
    excluded_source_keys: list[str] = []
    cancelled = str(run.get("status") or "").strip().lower() == "cancelled"

    # Run-level Qwen deep-search supplement (layered scheme): exactly one
    # Responses API web-search call per run, before the untouched per-query
    # academic scans.  It only fires on default full executions (not targeted
    # single-provider or circuit-rewrite invocations), only when runnable
    # queries exist, and only once per run — the persisted event is the
    # idempotency marker.  Fail-open: its events land in the same timeline,
    # its records go through the same identity-key dedupe/candidate pipeline.
    qwen_deep_search: dict[str, Any] = {"status": "not_attempted"}
    deep_search_runnable_query_ids = (
        s._source_collection_next_runnable_query_ids(
            assignments,
            existing_query_ids,
            force=force,
            target_assignment_ids=target_assignment_ids,
            target_agent_role=target_agent_role,
        )
        if not requested_provider and not circuit_provider_order and not cancelled
        else []
    )
    if deep_search_runnable_query_ids and not _qwen_deep_search_attempted(normalized_team_id, normalized_run_id):
        qwen_deep_search = s._execute_qwen_deep_search_for_run(
            normalized_team_id,
            run,
            assignments,
            existing_identity_records,
            storage_artifacts,
        )
        execution_events.extend(qwen_deep_search.pop("events", []))

    for assignment in assignments:
        if cancelled or attempted_query_count >= max_queries:
            break
        assignment_id = s._trim_text(assignment.get("assignmentId"), max_length=128)
        agent_role = s._normalize_source_collection_agent_role(assignment.get("agentRole"))
        if agent_role not in s.SOURCE_COLLECTION_SEARCH_EXECUTION_AGENT_ROLES:
            continue
        assignment = dict(assignment)
        assignment["agentRole"] = agent_role
        if target_assignment_ids and assignment_id not in target_assignment_ids:
            continue
        if target_agent_role and agent_role != target_agent_role:
            continue
        if not force and str(assignment.get("status") or "") not in {"open", "in_progress", "returned"}:
            continue
        assigned_queries = s._source_collection_assigned_queries(assignment)
        if not assigned_queries:
            execution_events.append(
                s._source_collection_execution_event(
                    "assignment.no_query",
                    assignment=assignment,
                    status="blocked",
                    title=f"{agent_role or assignment_id} has no assigned query",
                    summary="This assignment has no query seed in its source collection scope.",
                    refs=[assignment_id],
                )
            )
            continue
        attempted_query_ids: list[str] = []
        assignment_skipped_duplicate_count = 0
        assignment_query_ids = {
            s._trim_text(item.get("queryId"), max_length=160)
            for item in assigned_queries
            if s._trim_text(item.get("queryId"), max_length=160)
        }
        for query in assigned_queries:
            if attempted_query_count >= max_queries:
                break
            try:
                cancelled = (
                    str(
                        s.data_processing_service.get_processing_run(normalized_run_id).get("status")
                        or ""
                    ).strip().lower()
                    == "cancelled"
                )
            except s.data_processing_service.DataProcessingError:
                cancelled = True
            if cancelled:
                break
            query_id = s._trim_text(query.get("queryId"), max_length=160)
            query_text = s._trim_text(query.get("query"), max_length=1000)
            if not query_id or not query_text:
                continue
            if query_id in existing_query_ids and not force:
                skipped_query_count += 1
                continue
            attempted_query_ids.append(query_id)
            # Heartbeat checkpoint for the two-tier liveness gate: one cheap
            # touch per query (segment + counters only, never full objects)
            # keeps the heartbeat tier (default 15 min) a true multiple of the
            # worst single-query window (~3 providers x 60s HTTP timeout
            # ladders + the bounded backoff budget ≈ 300s).  Best-effort: a
            # failed touch must never fail the query.  The run-level Qwen
            # deep search above deliberately runs before the first heartbeat,
            # so its worst-case ladder stays judged by the coarse budget tier.
            s._touch_source_collection_work_run_heartbeat(
                normalized_team_id,
                normalized_run_id,
                segment="query_start",
                attempted_query_count=attempted_query_count,
                executed_query_count=executed_query_count,
                failed_query_count=failed_query_count,
                assignment_id=assignment_id,
                query_id=query_id,
            )
            query_records: list[dict[str, Any]] = []
            query_skipped_duplicate_count = 0
            query_filtered_excluded_count = 0
            query_executed_providers: list[str] = []
            query_failed_provider_count = 0
            for query_provider in providers:
                search_response = s._execute_source_collection_query(query, max_results=max_results_per_query, provider=query_provider)
                if search_response.get("error"):
                    query_failed_provider_count += 1
                    execution_events.append(
                        s._source_collection_execution_event(
                            "search.failed",
                            assignment=assignment,
                            query=query,
                            status="blocked",
                            title=f"Search failed: {query_text}",
                            summary=s._trim_text(search_response.get("error"), max_length=500),
                            refs=[query_id, query_provider],
                            provider=query_provider,
                            reason=s._trim_text(search_response.get("errorReason"), max_length=80),
                        )
                    )
                    continue
                query_executed_providers.append(query_provider)
                existing_query_ids.add(query_id)
                search_results = [item for item in list(search_response.get("results") or []) if isinstance(item, dict)]
                result_count += len(search_results)
                execution_events.append(
                    s._source_collection_execution_event(
                        "search.executed",
                        assignment=assignment,
                        query=query,
                        status="completed" if search_results else "returned",
                        title=f"Searched {query_provider}: {query_text}",
                        summary=f"Fetched {len(search_results)} metadata result(s); full text was not downloaded.",
                        refs=[query_id, s._trim_text(search_response.get("searchUrl"), max_length=240)],
                        raw_location=s._trim_text(search_response.get("searchUrl"), max_length=1000),
                        provider=query_provider,
                    )
                )
                for result in search_results:
                    quality_gate = s._source_collection_search_result_quality_gate(query, result)
                    if not bool(quality_gate.get("accepted")):
                        rejected_result_count += 1
                        execution_events.append(
                            s._source_collection_execution_event(
                                "search.low_quality_rejected",
                                assignment=assignment,
                                query=query,
                                status="blocked",
                                title=f"Rejected low-quality source: {result.get('title') or result.get('sourceRef')}",
                                summary=(
                                    "The metadata result did not pass query relevance and quality gates: "
                                    + ", ".join(str(reason) for reason in list(quality_gate.get("reasons") or [])[:4])
                                ),
                                refs=[
                                    s._trim_text(result.get("sourceRef"), max_length=240),
                                    *[
                                        f"matched:{term}"
                                        for term in list(quality_gate.get("matchedTerms") or [])[:4]
                                    ],
                                    *[
                                        f"blocked:{term}"
                                        for term in list(quality_gate.get("blockingTerms") or [])[:4]
                                    ],
                                ],
                                raw_location=s._trim_text(result.get("rawLocation") or result.get("sourceRef"), max_length=1000),
                                provider=query_provider,
                            )
                        )
                        continue
                    result_quality_signals = s._normalize_metadata(result.get("qualitySignals"))
                    result_quality_signals["sourceCollectionQualityGate"] = quality_gate
                    result = dict(result)
                    result["qualitySignals"] = result_quality_signals
                    candidate_record = s._source_collection_record_from_search_result(
                        normalized_team_id,
                        run,
                        assignment,
                        query,
                        result,
                        provider=query_provider,
                        search_url=s._trim_text(search_response.get("searchUrl"), max_length=1000),
                    )
                    source_identity_key = s._source_collection_record_identity_key(candidate_record)
                    excluded_entry = s._source_collection_exclusion_match(normalized_team_id, run, source_identity_key)
                    if excluded_entry is not None:
                        filtered_excluded_count += 1
                        query_filtered_excluded_count += 1
                        if source_identity_key:
                            excluded_source_keys.append(source_identity_key)
                        s._record_source_collection_exclusion_hit(
                            normalized_team_id,
                            run,
                            candidate_record,
                            excluded_entry,
                        )
                        execution_events.append(
                            s._source_collection_execution_event(
                                "search.excluded_source_filtered",
                                assignment=assignment,
                                query=query,
                                status="completed",
                                title=f"Filtered excluded source: {candidate_record.get('title') or candidate_record.get('sourceRef')}",
                                summary=(
                                    "This result matched the source exclusion ledger for the current topic and was not written back into the active source collection flow."
                                ),
                                refs=[source_identity_key, s._trim_text(excluded_entry.get("reason"), max_length=120)],
                                raw_location=s._trim_text(candidate_record.get("rawLocation") or candidate_record.get("sourceRef"), max_length=1000),
                                provider=query_provider,
                            )
                        )
                        continue
                    duplicate_record = existing_identity_records.get(source_identity_key) if source_identity_key else None
                    if duplicate_record is not None:
                        skipped_duplicate_count += 1
                        assignment_skipped_duplicate_count += 1
                        query_skipped_duplicate_count += 1
                        if source_identity_key:
                            duplicate_source_keys.append(source_identity_key)
                        execution_events.append(
                            s._source_collection_execution_event(
                                "search.duplicate_skipped",
                                assignment=assignment,
                                query=query,
                                status="completed",
                                title=f"Skipped duplicate source: {candidate_record.get('title') or candidate_record.get('sourceRef')}",
                                summary="The search result matched an existing DataRecord source identity and was not written again.",
                                refs=[source_identity_key, duplicate_record.get("recordId", "")],
                                raw_location=s._trim_text(candidate_record.get("rawLocation") or candidate_record.get("sourceRef"), max_length=1000),
                                provider=query_provider,
                            )
                        )
                        continue
                    if source_identity_key:
                        existing_identity_records[source_identity_key] = candidate_record
                    query_records.append(candidate_record)
            if not query_executed_providers and query_failed_provider_count:
                # Every provider failed for this query: keep the query runnable
                # for a later batch instead of recording an empty output.
                attempted_query_count += 1
                failed_query_count += 1
                continue
            attempted_query_count += 1
            if query_executed_providers:
                # Query-level counting: a query that succeeded on at least one
                # provider counts as executed once.
                executed_query_count += 1
            remaining_query_ids = assignment_query_ids - existing_query_ids
            if query_records:
                output_status = "completed" if not remaining_query_ids else "returned"
                try:
                    output_response = s.data_processing_service.record_collection_output(
                        normalized_run_id,
                        assignment_id,
                        {
                            "status": output_status,
                            "records": query_records,
                            "notes": "Automated source collection search executed one metadata-only query and wrote DataRecords for review.",
                            "qualitySignals": {
                                "searchProvider": query_executed_providers[0] if len(query_executed_providers) == 1 else "multi_provider",
                                "searchProviders": query_executed_providers,
                                "executedQueryCount": max(1, len(query_executed_providers)),
                                "queryId": query_id,
                                "metadataOnlyDownload": True,
                                "remainingQueryCount": len(remaining_query_ids),
                            },
                        },
                    )
                except s.data_processing_service.DataProcessingError as exc:
                    raise s.TeamWorkflowOrchestrationError(str(exc)) from exc
                outputs.append(output_response["output"])
                created_records.extend(output_response["createdRecords"])
                for index, record in enumerate(output_response["createdRecords"]):
                    original_record = query_records[index] if index < len(query_records) else {}
                    trace = s._source_collection_record_search_trace(original_record)
                    execution_events.append(
                        s._source_collection_execution_event(
                            "storage.data_record_written",
                            assignment=assignment,
                            query=trace,
                            status="completed",
                            title=f"Stored DataRecord: {record.get('title') or record.get('recordId')}",
                            summary="The search result was stored in the generic data processing run before candidate import.",
                            refs=[record.get("recordId", ""), record.get("sourceRef", "") or record.get("rawLocation", "")],
                            storage_refs=[*s._source_collection_storage_refs(run), storage_artifacts["recordsPath"]],
                            provider=s._trim_text(trace.get("searchProvider"), max_length=80),
                        )
                    )
                    import_response = s.import_data_record_as_source_candidate(
                        normalized_team_id,
                        normalized_run_id,
                        str(record.get("recordId") or ""),
                        {
                            "createdByAgent": s._trim_text(assignment.get("agentId"), max_length=160) or agent_role or "source_collection_search_executor",
                            "tags": ["source_collection", "search_execution", agent_role],
                            "metadata": {
                                "sourceCollectionSearchExecution": True,
                                "searchProvider": s._trim_text(trace.get("searchProvider"), max_length=80) or provider,
                                "metadataOnlyDownload": True,
                                "assignmentId": assignment_id,
                                "agentRole": agent_role,
                                "queryId": s._trim_text(trace.get("queryId"), max_length=160),
                                "query": s._trim_text(trace.get("query"), max_length=1000),
                            },
                        },
                    )
                    if import_response.get("duplicate"):
                        skipped_duplicate_count += 1
                        candidate = import_response.get("candidate") if isinstance(import_response.get("candidate"), dict) else {}
                        candidate_metadata = candidate.get("metadata") if isinstance(candidate.get("metadata"), dict) else {}
                        duplicate_key = s._trim_text(candidate_metadata.get("sourceIdentityKey"), max_length=200)
                        if duplicate_key:
                            duplicate_source_keys.append(duplicate_key)
                        execution_events.append(
                            s._source_collection_execution_event(
                                "storage.source_manifest_duplicate_skipped",
                                assignment=assignment,
                                query=trace,
                                status="completed",
                                title=f"Skipped duplicate source_manifest: {candidate.get('title') or candidate.get('candidateId')}",
                                summary="The DataRecord matched an existing source_manifest identity and was not imported again.",
                                refs=[candidate.get("candidateId", ""), str(record.get("recordId") or "")],
                                storage_refs=[storage_artifacts["candidatesPath"], storage_artifacts["candidateStorePath"]],
                                provider=s._trim_text(trace.get("searchProvider"), max_length=80),
                            )
                        )
                    else:
                        imported.append(import_response)
                        execution_events.append(
                            s._source_collection_execution_event(
                                "storage.source_manifest_imported",
                                assignment=assignment,
                                query=trace,
                                status="completed",
                                title=f"Imported source_manifest: {import_response['candidate'].get('title')}",
                                summary="The DataRecord was imported as a source_manifest candidate, still outside formal Team Knowledge/RAG/official graph.",
                                refs=[import_response["candidate"].get("candidateId", ""), str(record.get("recordId") or "")],
                                storage_refs=[storage_artifacts["candidatesPath"], storage_artifacts["candidateStorePath"]],
                                provider=s._trim_text(trace.get("searchProvider"), max_length=80),
                            )
                        )
            elif query_id in attempted_query_ids:
                duplicate_only = query_skipped_duplicate_count > 0
                excluded_only = query_filtered_excluded_count > 0
                no_record_notes = (
                    f"Automated metadata search only found {query_skipped_duplicate_count} duplicate source(s) already present in this run; no repair is required."
                    if duplicate_only
                    else (
                        f"Automated metadata search only found {query_filtered_excluded_count} source(s) already excluded for this topic; no active record was created."
                        if excluded_only
                        else "Automated metadata search returned no importable records for this query."
                    )
                )
                try:
                    output_response = s.data_processing_service.record_collection_output(
                        normalized_run_id,
                        assignment_id,
                        {
                            "status": "completed" if (duplicate_only or excluded_only) and not remaining_query_ids else "returned",
                            "records": [],
                            "notes": no_record_notes,
                            "blockingIssues": [] if (duplicate_only or excluded_only) else ["no_importable_search_result"],
                            "qualitySignals": {
                                "searchProvider": query_executed_providers[0] if len(query_executed_providers) == 1 else "multi_provider",
                                "searchProviders": query_executed_providers,
                                "executedQueryCount": max(1, len(query_executed_providers)),
                                "metadataOnlyDownload": True,
                                "queryId": query_id,
                                "remainingQueryCount": len(remaining_query_ids),
                                "skippedDuplicateCount": query_skipped_duplicate_count,
                                "filteredExcludedCount": query_filtered_excluded_count,
                                "duplicateOnly": duplicate_only,
                                "excludedOnly": excluded_only,
                            },
                        },
                    )
                except s.data_processing_service.DataProcessingError as exc:
                    raise s.TeamWorkflowOrchestrationError(str(exc)) from exc
                outputs.append(output_response["output"])
                if duplicate_only:
                    execution_events.append(
                        s._source_collection_execution_event(
                            "search.duplicates_only_output_recorded",
                            assignment=assignment,
                            query=query,
                            status="completed",
                            title=f"Recorded duplicate-only query result: {query_text}",
                            summary=no_record_notes,
                            refs=[query_id],
                            storage_refs=[storage_artifacts["recordsPath"]],
                        )
                    )
                if excluded_only:
                    execution_events.append(
                        s._source_collection_execution_event(
                            "search.excluded_sources_only_output_recorded",
                            assignment=assignment,
                            query=query,
                            status="completed",
                            title=f"Recorded excluded-only query result: {query_text}",
                            summary=no_record_notes,
                            refs=[query_id],
                            storage_refs=[storage_artifacts["recordsPath"]],
                        )
                    )

    # Loop-exit heartbeat: marks the checkpoint "queries done, materializing"
    # so a reclaim during the final local writes still reads a live-shaped
    # breakpoint.  Same best-effort contract as the per-query touches.
    s._touch_source_collection_work_run_heartbeat(
        normalized_team_id,
        normalized_run_id,
        segment="search_loop_exit",
        attempted_query_count=attempted_query_count,
        executed_query_count=executed_query_count,
        failed_query_count=failed_query_count,
    )

    final_run = s.data_processing_service.get_processing_run(normalized_run_id)
    final_assignments = s.data_processing_service.list_collection_assignments(normalized_run_id)["assignments"]
    final_records_payload = s.data_processing_service.list_records(normalized_run_id)
    final_outputs_payload = s.data_processing_service.list_collection_outputs(normalized_run_id)
    final_status = s.data_processing_service.get_processing_status(normalized_run_id)
    final_existing_query_ids = s._source_collection_attempted_query_ids(
        [item for item in list(final_records_payload.get("records") or []) if isinstance(item, dict)],
        [item for item in list(final_outputs_payload.get("outputs") or []) if isinstance(item, dict)],
    )
    closure_outputs = _close_exhausted_source_collection_assignments(
        normalized_run_id,
        [item for item in list(final_assignments or []) if isinstance(item, dict)],
        [item for item in list(final_outputs_payload.get("outputs") or []) if isinstance(item, dict)],
        final_existing_query_ids,
    )
    if closure_outputs:
        # Refresh the tail snapshots so this same batch resolves terminal:
        # searchOpenAssignmentCount drops to zero and the residual terminal
        # mapping lands on "completed" instead of a driver-less needs_continue.
        outputs.extend(closure_outputs)
        final_assignments = [
            item
            for item in list(s.data_processing_service.list_collection_assignments(normalized_run_id)["assignments"])
            if isinstance(item, dict)
        ]
        final_status = s.data_processing_service.get_processing_status(normalized_run_id)
    next_runnable_query_ids = s._source_collection_next_runnable_query_ids(
        [item for item in list(final_assignments or []) if isinstance(item, dict)],
        final_existing_query_ids,
        force=False,
        target_assignment_ids=target_assignment_ids,
        target_agent_role=target_agent_role,
    )
    remaining_query_count = len(next_runnable_query_ids)
    source_collection_summary = s._source_collection_assignment_stage_summary(
        [item for item in list(final_assignments or []) if isinstance(item, dict)]
    )
    final_status_summary = final_status.get("summary") if isinstance(final_status.get("summary"), dict) else {}
    final_status_summary.update(source_collection_summary)
    final_status["summary"] = final_status_summary
    s._append_source_collection_execution_artifacts(
        normalized_team_id,
        normalized_run_id,
        execution_events=execution_events,
        created_records=created_records,
        imported=imported,
    )
    s._record_workflow_event(
        "source_collection.search_executed",
        normalized_team_id,
        fields={
            "runId": normalized_run_id,
            "provider": provider,
            "providers": list(providers),
            "attemptedQueryCount": attempted_query_count,
            "executedQueryCount": executed_query_count,
            "skippedQueryCount": skipped_query_count,
            "failedQueryCount": failed_query_count,
            "recordCount": len(created_records),
            "createdUniqueRecordCount": len(created_records),
            "importedCount": len(imported),
            "rejectedResultCount": rejected_result_count,
            "skippedDuplicateCount": skipped_duplicate_count,
            "filteredExcludedCount": filtered_excluded_count,
            "duplicateSourceKeys": duplicate_source_keys[:20],
            "excludedSourceKeys": excluded_source_keys[:20],
            "remainingQueryCount": remaining_query_count,
            "hasMore": remaining_query_count > 0,
            "qwenDeepSearchStatus": s._trim_text(qwen_deep_search.get("status"), max_length=40),
            "qwenDeepSearchUrlCount": qwen_deep_search.get("urlCount") if isinstance(qwen_deep_search.get("urlCount"), int) else 0,
            "qwenDeepSearchRecordCount": qwen_deep_search.get("recordCount") if isinstance(qwen_deep_search.get("recordCount"), int) else 0,
            "qwenDeepSearchImportedCount": qwen_deep_search.get("importedCount") if isinstance(qwen_deep_search.get("importedCount"), int) else 0,
            "sourceCollectionRunDirectory": storage_artifacts["runDirectory"],
        },
        child_log_path=f"artifacts/source-collection-{s._safe_token(normalized_run_id, default='run', max_length=96)}-query-summary.jsonl",
        child_log_payload={
            "teamId": normalized_team_id,
            "runId": normalized_run_id,
            "provider": provider,
            "providers": list(providers),
            "queryEvents": s._source_collection_query_event_summaries(execution_events),
            "summary": {
                "attemptedQueryCount": attempted_query_count,
                "executedQueryCount": executed_query_count,
                "skippedQueryCount": skipped_query_count,
                "failedQueryCount": failed_query_count,
                "recordCount": len(created_records),
                "importedCount": len(imported),
                "rejectedResultCount": rejected_result_count,
                "skippedDuplicateCount": skipped_duplicate_count,
                "filteredExcludedCount": filtered_excluded_count,
                "remainingQueryCount": remaining_query_count,
            },
        },
    )
    status_label = "cancelled" if cancelled or str(final_run.get("status") or "").strip().lower() == "cancelled" else ("executed" if created_records else ("excluded_filtered" if filtered_excluded_count else ("duplicates_skipped" if skipped_duplicate_count else ("partial" if executed_query_count or failed_query_count else "no_open_assignment"))))
    return {
        "schemaVersion": s.SCHEMA_VERSION,
        "teamId": normalized_team_id,
        "runId": normalized_run_id,
        "status": status_label,
        "provider": provider,
        "providers": list(providers),
        "attemptedQueryCount": attempted_query_count,
        "executedQueryCount": executed_query_count,
        "skippedQueryCount": skipped_query_count,
        "failedQueryCount": failed_query_count,
        "resultCount": result_count,
        "recordCount": len(created_records),
        "createdUniqueRecordCount": len(created_records),
        "outputCount": len(outputs),
        "importedCount": len(imported),
        "rejectedResultCount": rejected_result_count,
        "skippedDuplicateCount": skipped_duplicate_count,
        "filteredExcludedCount": filtered_excluded_count,
        "duplicateSourceKeys": duplicate_source_keys[:20],
        "excludedSourceKeys": excluded_source_keys[:20],
        "remainingQueryCount": remaining_query_count,
        "nextRunnableQueryIds": next_runnable_query_ids[:12],
        "hasMore": remaining_query_count > 0,
        "qwenDeepSearch": qwen_deep_search,
        "run": final_run,
        "runStatus": final_status,
        "sourceCollectionSummary": source_collection_summary,
        "storageArtifacts": storage_artifacts,
        "assignments": final_assignments,
        "outputs": outputs,
        "createdRecords": created_records,
        "imported": imported,
        "executionEvents": execution_events,
        "boundaries": {
            "externalSearchTriggered": attempted_query_count > 0 or qwen_deep_search.get("status") == "executed",
            "metadataOnlyDownload": True,
            "writesFormalKnowledge": False,
            "writesRag": False,
            "writesOfficialGraph": False,
        },
        "nextActions": [
            "Review imported source_manifest candidates before source quality screening.",
            "Run source quality assessment for accepted candidates.",
            "Keep formal Team Knowledge/RAG/official graph writes behind the later governance gate.",
        ],
    }


def _close_exhausted_source_collection_assignments(
    run_id: str,
    assignments: list[dict[str, Any]],
    outputs: list[dict[str, Any]],
    existing_query_ids: set[str],
) -> list[dict[str, Any]]:
    """Close zombie search assignments whose queries are all attempted.

    The no-record query tail records a ``returned`` output with
    ``blockingIssues=["no_importable_search_result"]`` even when the query was
    the assignment's LAST runnable one.  The assignment then stays in the open
    set (``returned``), ``searchOpenAssignmentCount`` pins the run in
    ``needs_continue`` forever, and every re-dispatched worker skips the
    already-attempted queries and writes another no-op batch.  For each still
    open search assignment with zero remaining runnable queries whose latest
    output is exactly that stuck shape, write ONE closing output
    (``status="completed"``, ``notes="queries exhausted"``) so
    ``record_collection_output`` flips the assignment to ``completed`` and it
    leaves the open set.  Idempotent: after the closing output the latest
    output status is ``completed``, so the rule never fires twice.
    """
    s = _service()
    latest_output_by_assignment: dict[str, dict[str, Any]] = {}
    for output in outputs:
        if not isinstance(output, dict):
            continue
        output_assignment_id = s._trim_text(output.get("assignmentId"), max_length=128)
        if output_assignment_id:
            latest_output_by_assignment[output_assignment_id] = output
    closed_outputs: list[dict[str, Any]] = []
    for assignment in assignments:
        if not isinstance(assignment, dict):
            continue
        assignment_id = s._trim_text(assignment.get("assignmentId"), max_length=128)
        agent_role = s._normalize_source_collection_agent_role(assignment.get("agentRole"))
        if not assignment_id or agent_role not in s.SOURCE_COLLECTION_SEARCH_EXECUTION_AGENT_ROLES:
            continue
        if str(assignment.get("status") or "").strip().lower() not in {"open", "in_progress", "returned"}:
            continue
        assigned_query_ids = {
            s._trim_text(item.get("queryId"), max_length=160)
            for item in s._source_collection_assigned_queries(assignment)
            if s._trim_text(item.get("queryId"), max_length=160)
        }
        if not assigned_query_ids or assigned_query_ids - existing_query_ids:
            # No queries seeded, or still runnable queries left: not exhausted.
            continue
        latest_output = latest_output_by_assignment.get(assignment_id)
        if not isinstance(latest_output, dict):
            continue
        if str(latest_output.get("status") or "").strip().lower() != "returned":
            # Includes the closing output itself ("completed"): replay-safe.
            continue
        blocking_issues = {
            s._trim_text(str(item), max_length=500).strip().lower()
            for item in list(latest_output.get("blockingIssues") or [])
            if s._trim_text(str(item), max_length=500)
        }
        if "no_importable_search_result" not in blocking_issues:
            continue
        try:
            output_response = s.data_processing_service.record_collection_output(
                run_id,
                assignment_id,
                {
                    "status": "completed",
                    "records": [],
                    "notes": "queries exhausted",
                    "blockingIssues": [],
                    "qualitySignals": {
                        "closingOutput": True,
                        "queriesExhausted": True,
                        "metadataOnlyDownload": True,
                        "priorBlockingIssues": ["no_importable_search_result"],
                    },
                },
            )
        except s.data_processing_service.DataProcessingError as exc:
            raise s.TeamWorkflowOrchestrationError(str(exc)) from exc
        closed_outputs.append(output_response["output"])
    return closed_outputs


def _sync_source_collection_stage_round_after_search(
    team_id: str,
    run_id: str,
    result: dict[str, Any],
    *,
    terminal_status: str,
    terminal_summary: str,
) -> dict[str, Any] | None:
    s = _service()
    normalized_team_id = s._normalize_required_id(team_id, "Team id is required.")
    normalized_run_id = s._normalize_required_id(run_id, "Data processing run id is required.")
    try:
        run_status = s.data_processing_service.get_processing_status(normalized_run_id)
    except s.data_processing_service.DataProcessingError:
        run_status = {}
    run_status_summary = run_status.get("summary") if isinstance(run_status.get("summary"), dict) else {}
    candidate_store = s._load_candidate_store(normalized_team_id)
    run_candidate_count = s._source_collection_candidate_count_for_run(candidate_store, normalized_run_id)
    source_collection_summary = result.get("sourceCollectionSummary") if isinstance(result.get("sourceCollectionSummary"), dict) else {}
    stage_status = s._source_collection_stage_round_status_after_search(
        terminal_status,
        result=result,
        run_status_summary=run_status_summary,
        source_collection_summary=source_collection_summary,
        run_candidate_count=run_candidate_count,
    )
    now = s.utc_now_iso()
    synced_round: dict[str, Any] | None = None
    workflow_id = ""
    with s._WORKFLOW_LOCK:
        store = s._load_stage_round_store(normalized_team_id)
        rounds = s._stage_rounds(store)
        stage_round = s._latest_stage_round(
            [
                item
                for item in rounds
                if str(item.get("stageType") or "") == "knowledge_collection"
                and normalized_run_id in {str(source_run_id) for source_run_id in list(item.get("sourceRunIds") or [])}
            ]
        )
        if stage_round is not None:
            workflow = s._load_or_create_workflow(normalized_team_id)
            workflow_id = str(workflow.get("workflowId") or "")
            previous_execution = stage_round.get("sourceCollectionSearchExecution") if isinstance(stage_round.get("sourceCollectionSearchExecution"), dict) else {}
            stage_round["sourceCollectionSearchExecution"] = {
                **previous_execution,
                "runId": normalized_run_id,
                "status": terminal_status,
                "resultStatus": s._trim_text(result.get("status"), max_length=80),
                "executionMode": previous_execution.get("executionMode") or "background",
                "accepted": bool(previous_execution.get("accepted")),
                "provider": s._trim_text(result.get("provider"), max_length=80) or previous_execution.get("provider") or s.SOURCE_COLLECTION_SEARCH_PROVIDER_CROSSREF,
                "executedQueryCount": s._source_collection_count(result.get("executedQueryCount")),
                "failedQueryCount": s._source_collection_count(result.get("failedQueryCount")),
                "recordCount": s._source_collection_count(run_status_summary.get("recordCount") or result.get("recordCount")),
                "importedCount": s._source_collection_count(result.get("importedCount")),
                "skippedDuplicateCount": s._source_collection_count(result.get("skippedDuplicateCount")),
                "remainingQueryCount": s._source_collection_count(result.get("remainingQueryCount")),
                "hasMore": bool(result.get("hasMore")),
                "activeWorkRunId": "",
                "summary": s._trim_text(terminal_summary, max_length=500),
                "updatedAt": now,
            }
            stage_round["sourceCollectionSummary"] = {
                **source_collection_summary,
                "recordCount": s._source_collection_count(run_status_summary.get("recordCount")),
                "candidateCount": run_candidate_count,
            }
            stage_round["status"] = stage_status
            stage_round["updatedAt"] = now
            stage_round["teamMemoryRecord"] = s._stage_memory_record(stage_round, workflow)
            stage_round["teamMemoryRecordId"] = stage_round["teamMemoryRecord"]["recordId"]
            workflow["activeWorkflowItems"] = s._upsert_active_item(
                workflow.get("activeWorkflowItems"),
                candidate_id=normalized_run_id,
                current_node="knowledge_collection",
                status=f"source_collection_{stage_status}",
                transfer_id="",
            )
            workflow["updatedAt"] = now
            store["updatedAt"] = now
            s._write_json(s._stage_round_store_path(normalized_team_id), store)
            s._write_json(s._workflow_path(normalized_team_id), workflow)
            synced_round = dict(stage_round)
    if synced_round is not None:
        s._record_workflow_event(
            "research_stage_round.source_collection_search_synced",
            normalized_team_id,
            fields={
                "workflowId": workflow_id,
                "runId": normalized_run_id,
                "stageRoundId": synced_round.get("stageRoundId", "") if synced_round else "",
                "status": stage_status,
                "searchStatus": terminal_status,
                "recordCount": s._source_collection_count(run_status_summary.get("recordCount")),
                "candidateCount": run_candidate_count,
            },
        )
    try:
        from core.web.services.team_workflow.research_runtime import (
            hypothesis_first_chain,
        )

        raw_attempted_query_count = result.get("attemptedQueryCount")
        hypothesis_first_chain.notify_collection_run_terminal(
            normalized_team_id,
            normalized_run_id,
            terminal_status,
            attempted_query_count=(
                int(raw_attempted_query_count)
                if isinstance(raw_attempted_query_count, (int, float))
                and not isinstance(raw_attempted_query_count, bool)
                else None
            ),
        )
    except Exception:
        pass
    return synced_round


def _source_collection_stage_round_status_after_search(
    terminal_status: str,
    *,
    result: dict[str, Any],
    run_status_summary: dict[str, Any],
    source_collection_summary: dict[str, Any],
    run_candidate_count: int,
) -> str:
    s = _service()
    normalized = str(terminal_status or "").lower()
    if normalized in {"failed", "cancelled"}:
        return "needs_attention"
    if normalized == "needs_continue":
        return "needs_continue"
    if s._source_collection_count(result.get("remainingQueryCount")) or bool(result.get("hasMore")):
        return "needs_continue"
    if s._source_collection_count(source_collection_summary.get("searchOpenAssignmentCount")):
        return "needs_continue"
    if (
        s._source_collection_count(source_collection_summary.get("downstreamOpenAssignmentCount"))
        or run_candidate_count
        or s._source_collection_count(run_status_summary.get("recordCount"))
        or s._source_collection_count(result.get("importedCount"))
    ):
        return "needs_screening"
    return "completed"


def _execute_source_collection_query(query: dict[str, Any], *, max_results: int, provider: str) -> dict[str, Any]:
    s = _service()
    if provider not in s.SOURCE_COLLECTION_SEARCH_PROVIDERS:
        return {"provider": provider, "results": [], "error": f"Unsupported provider: {provider}"}
    query_text = s._trim_text(query.get("query"), max_length=1000)
    if not query_text:
        return {"provider": provider, "results": [], "error": "Search query is empty."}
    cooldown_error = _source_collection_provider_cooldown_error(provider)
    if cooldown_error:
        # 429 cooldown fast-fail: no HTTP call, no limiter permit, no backoff
        # budget.  The collection loop moves on to the remaining providers and
        # the search event timeline carries reason="cooldown" for audit.
        return {"provider": provider, "results": [], "error": cooldown_error, "errorReason": "cooldown"}
    rows = s._normalize_int(max_results, default=s.SOURCE_COLLECTION_SEARCH_EXECUTION_DEFAULT_RESULTS_PER_QUERY, minimum=1, maximum=s.SOURCE_COLLECTION_SEARCH_EXECUTION_MAX_RESULTS_PER_QUERY)
    if provider == s.SOURCE_COLLECTION_SEARCH_PROVIDER_ARXIV:
        return s._execute_arxiv_source_collection_query(query_text, rows=rows, provider=provider, fallback_source_type=str(query.get("sourceType") or ""))
    published_after = query.get("publishedAfter")
    if published_after is not None and (
        not isinstance(published_after, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", published_after)
    ):
        return {"provider": provider, "results": [], "error": "Invalid publication date."}
    if provider == s.SOURCE_COLLECTION_SEARCH_PROVIDER_OPENALEX and published_after:
        return _execute_openalex_source_collection_query(
            query_text, rows=rows, provider=provider,
            fallback_source_type=str(query.get("sourceType") or ""), published_after=published_after,
        )
    if provider == s.SOURCE_COLLECTION_SEARCH_PROVIDER_OPENALEX:
        return s._execute_openalex_source_collection_query(query_text, rows=rows, provider=provider, fallback_source_type=str(query.get("sourceType") or ""))
    search_url = s._crossref_search_url(query_text, rows=rows)
    if published_after:
        search_url += "&" + urllib.parse.urlencode({"filter": f"from-pub-date:{published_after}"})
    # The mailto contact keeps the request in Crossref's polite pool; the
    # reported searchUrl stays free of the contact parameter.
    request_url = _source_collection_url_with_mailto(search_url)
    try:
        payload_bytes = _source_collection_rate_limited_http_get(
            request_url,
            headers={
                "Accept": "application/json",
                "User-Agent": "Vibelution-ChallengeCup/1.0 (metadata-only research source collection)",
            },
            provider=provider,
        )
        payload = json.loads(payload_bytes.decode("utf-8", errors="replace"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        return {"provider": provider, "searchUrl": search_url, "results": [], "error": str(exc)}
    message = payload.get("message") if isinstance(payload, dict) else {}
    items = message.get("items") if isinstance(message, dict) else []
    results = [s._source_collection_result_from_crossref_item(item, fallback_source_type=str(query.get("sourceType") or "")) for item in list(items or [])[:rows] if isinstance(item, dict)]
    return {"provider": provider, "searchUrl": search_url, "results": [item for item in results if item.get("title") or item.get("sourceRef") or item.get("rawLocation")]}


def _execute_arxiv_source_collection_query(
    query_text: str,
    *,
    rows: int,
    provider: str,
    fallback_source_type: str,
) -> dict[str, Any]:
    """Run one metadata-only arXiv Atom API query on the background thread.

    Same synchronous urllib transport as the Crossref branch (no console, no
    subprocess).  arXiv etiquette caps request frequency at one call per 3
    seconds; the cap is enforced globally by the shared per-provider limiter
    (``try_acquire`` blocks until a permit is available), so parallel worker
    threads cannot burst past it the way a thread-local sleep allowed.
    """
    s = _service()
    arxiv_query = s._arxiv_search_query(query_text)
    search_url = s._arxiv_search_url(arxiv_query, start=0, max_results=rows)
    try:
        payload_bytes = _source_collection_rate_limited_http_get(
            search_url,
            headers={
                "Accept": "application/atom+xml",
                "User-Agent": "Vibelution-ChallengeCup/1.0 (metadata-only research source collection)",
            },
            provider=provider,
        )
    except (OSError, urllib.error.URLError) as exc:
        return {"provider": provider, "searchUrl": search_url, "results": [], "error": str(exc)}
    try:
        entries = s._source_collection_arxiv_atom_entries(payload_bytes)
    except ET.ParseError as exc:
        return {"provider": provider, "searchUrl": search_url, "results": [], "error": f"arXiv response parse failed: {exc}"}
    results = [
        s._source_collection_result_from_arxiv_entry(entry, fallback_source_type=fallback_source_type)
        for entry in list(entries)[:rows]
    ]
    return {"provider": provider, "searchUrl": search_url, "results": [item for item in results if item.get("title") or item.get("sourceRef") or item.get("rawLocation")]}


def _execute_openalex_source_collection_query(
    query_text: str,
    *,
    rows: int,
    provider: str,
    fallback_source_type: str,
    published_after: str | None = None,
) -> dict[str, Any]:
    """Run one metadata-only OpenAlex works query on the background thread.

    Same synchronous urllib transport as the other provider branches (no
    console, no subprocess).  The mailto contact embedded by
    ``_openalex_search_url`` keeps the request in OpenAlex's polite pool
    (documented 10 req/s; throttled to half of that by the shared
    per-provider limiter), and transient 429/5xx responses are retried with
    bounded backoff by the shared transport helper instead of surfacing as a
    per-query error, matching the Crossref and arXiv branches.
    """
    s = _service()
    search_url = s._openalex_search_url(query_text, per_page=rows)
    if published_after:
        search_url += "&" + urllib.parse.urlencode({"filter": f"from_publication_date:{published_after}"})
    try:
        payload_bytes = _source_collection_rate_limited_http_get(
            search_url,
            headers={
                "Accept": "application/json",
                "User-Agent": "Vibelution-ChallengeCup/1.0 (metadata-only research source collection)",
            },
            provider=provider,
        )
        payload = json.loads(payload_bytes.decode("utf-8", errors="replace"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        return {"provider": provider, "searchUrl": search_url, "results": [], "error": str(exc)}
    items = payload.get("results") if isinstance(payload, dict) else []
    results = [
        s._source_collection_result_from_openalex_work(work, fallback_source_type=fallback_source_type)
        for work in list(items or [])[:rows]
        if isinstance(work, dict)
    ]
    return {"provider": provider, "searchUrl": search_url, "results": [item for item in results if item.get("title") or item.get("sourceRef") or item.get("rawLocation")]}


def _source_collection_qwen_search_http_timeout() -> float:
    return min(
        _source_collection_env_seconds(
            _SOURCE_COLLECTION_QWEN_SEARCH_HTTP_TIMEOUT_SECONDS_ENV,
            _SOURCE_COLLECTION_QWEN_SEARCH_HTTP_TIMEOUT_DEFAULT_SECONDS,
        ),
        _SOURCE_COLLECTION_QWEN_SEARCH_HTTP_TIMEOUT_MAX_SECONDS,
    )


def _qwen_deep_search_attempted(team_id: str, run_id: str) -> bool:
    """Check the events JSONL for a prior run-level deep-search attempt.

    The supplement runs at most once per source-collection run regardless of
    outcome (executed, skipped without a key, or transport failure): the
    persisted event is the idempotency marker, so re-invocations of the search
    execution for the same run never re-bill the model call.
    """
    s = _service()
    try:
        events_path = s._source_collection_storage_artifact_paths(team_id, run_id)["searchEventsPath"]
    except Exception:  # noqa: BLE001 - unreadable artifact layout must not block
        return False
    if not events_path.exists():
        return False
    try:
        with open(events_path, encoding="utf-8") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    event = json.loads(stripped)
                except json.JSONDecodeError:
                    continue
                if (
                    isinstance(event, dict)
                    and event.get("eventType")
                    in {_SOURCE_COLLECTION_QWEN_DEEP_SEARCH_EXECUTED_EVENT, _SOURCE_COLLECTION_QWEN_DEEP_SEARCH_SKIPPED_EVENT}
                ):
                    return True
    except OSError:
        return False
    return False


def _qwen_deep_search_parse_response(payload: dict[str, Any]) -> dict[str, Any]:
    """Parse one non-streaming Responses API payload into deep-search artifacts.

    Shape verified live (2026-09-03): ``output`` is a list mixing ``reasoning``,
    ``web_search_call`` (``action.sources`` as ``{type, url}`` dicts plus
    ``action.queries``) and ``message`` (``content[].output_text``) items, and
    ``usage.x_tools.web_search.count`` carries billing observability.  Source
    URLs are deduped preserving first-seen order; parsing is defensive because
    the protocol may add item types.
    """
    s = _service()
    output = payload.get("output") if isinstance(payload.get("output"), list) else []
    source_urls: list[str] = []
    seen_urls: set[str] = set()
    search_queries: list[str] = []
    answer_parts: list[str] = []
    search_call_count = 0
    for item in output:
        if not isinstance(item, dict):
            continue
        item_type = str(item.get("type") or "")
        if item_type == "web_search_call":
            search_call_count += 1
            action = item.get("action") if isinstance(item.get("action"), dict) else {}
            for query in list(action.get("queries") or [])[:8]:
                text = s._trim_text(query, max_length=200)
                if text and text not in search_queries:
                    search_queries.append(text)
            for source in list(action.get("sources") or []):
                url = ""
                if isinstance(source, str):
                    url = s._trim_text(source, max_length=1000)
                elif isinstance(source, dict):
                    url = s._trim_text(source.get("url"), max_length=1000)
                if not url or not url.lower().startswith(("http://", "https://")):
                    continue
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                source_urls.append(url)
        elif item_type == "message":
            for part in list(item.get("content") or []):
                if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"].strip():
                    answer_parts.append(part["text"])
    usage = payload.get("usage") if isinstance(payload, dict) and isinstance(payload.get("usage"), dict) else {}
    x_tools = usage.get("x_tools") if isinstance(usage.get("x_tools"), dict) else {}
    web_search_usage = x_tools.get("web_search") if isinstance(x_tools.get("web_search"), dict) else {}

    def _usage_int(value: Any) -> Any:
        return value if isinstance(value, int) and not isinstance(value, bool) else ""

    return {
        "sourceUrls": source_urls,
        "searchQueries": search_queries[:40],
        "searchCallCount": search_call_count,
        "answerText": s._trim_text("\n\n".join(answer_parts), max_length=_SOURCE_COLLECTION_QWEN_DEEP_SEARCH_ANSWER_MAX_CHARS),
        "usage": {
            "inputTokens": _usage_int(usage.get("input_tokens")),
            "outputTokens": _usage_int(usage.get("output_tokens")),
            "totalTokens": _usage_int(usage.get("total_tokens")),
            "webSearchCount": _usage_int(web_search_usage.get("count")),
        },
        "responseStatus": s._trim_text(payload.get("status"), max_length=40),
    }


def _execute_qwen_deep_search_for_run(
    team_id: str,
    run: dict[str, Any],
    assignments: list[dict[str, Any]],
    existing_identity_records: dict[str, dict[str, Any]],
    storage_artifacts: dict[str, str],
) -> dict[str, Any]:
    """Run the once-per-run Qwen deep-search supplement (fail-open).

    Layered on top of the untouched per-query Crossref/arXiv/OpenAlex scans:
    exactly one Responses API call per run turns the question text plus the
    current search directions into web-wide recall.  Every
    ``web_search_call`` source URL becomes a regular DataRecord through the
    same mappers, identity-key dedupe, exclusion ledger, and candidate import
    the three academic providers use, so deep-search hits and provider hits
    for the same paper merge into one source.  The model synthesis is stored
    verbatim (bounded) on the run-level execution event for the downstream
    extractor.  Any failure — missing key, timeout, throttle, malformed
    payload — records a skip event and never blocks the pipeline.

    (Recorded alternative: an earlier probe claimed the native
    multimodal-generation endpoint also answered non-streaming with
    ``output.search_info.search_results`` (index/title/url/site_name/icon,
    ``usage.plugins.search = {count, strategy}``) under a different parameter
    shape; two independent live checks got HTTP 400 instead ("task can not be
    null").  The Responses API is the verified authority; revisit only if that
    shape ever resurfaces.)
    """
    s = _service()
    run_id = s._trim_text(run.get("runId"), max_length=128)
    summary: dict[str, Any] = {
        "status": "skipped",
        "reason": "",
        "urlCount": 0,
        "recordCount": 0,
        "importedCount": 0,
        "duplicateCount": 0,
        "filteredCount": 0,
    }
    events: list[dict[str, Any]] = []
    api_key = s._dashscope_search_api_key()
    task_text = s._qwen_deep_search_task(run, assignments)
    if not api_key:
        summary["reason"] = "missing_api_key"
        events.append(
            s._source_collection_execution_event(
                _SOURCE_COLLECTION_QWEN_DEEP_SEARCH_SKIPPED_EVENT,
                assignment={},
                status="blocked",
                title="Qwen deep search skipped: DASHSCOPE_API_KEY not configured",
                summary="The run-level web-search supplement is disabled without an API key; per-query academic providers are unaffected.",
                provider=s.SOURCE_COLLECTION_SEARCH_PROVIDER_QWEN_WEB_SEARCH,
                reason="missing_api_key",
            )
        )
        summary["events"] = events
        return summary
    if not task_text:
        summary["reason"] = "empty_task"
        events.append(
            s._source_collection_execution_event(
                _SOURCE_COLLECTION_QWEN_DEEP_SEARCH_SKIPPED_EVENT,
                assignment={},
                status="blocked",
                title="Qwen deep search skipped: no task text",
                summary="The run scope carries no question, goal, topic, keywords, or search directions to search for.",
                provider=s.SOURCE_COLLECTION_SEARCH_PROVIDER_QWEN_WEB_SEARCH,
                reason="empty_task",
            )
        )
        summary["events"] = events
        return summary
    endpoint = s._DASHSCOPE_RESPONSES_ENDPOINT
    deep_query_id = f"{s._safe_token(run_id, default='run', max_length=96)}-qwendeep"
    deep_query = {
        "queryId": deep_query_id,
        "query": s._trim_text(task_text, max_length=240),
    }
    try:
        payload_bytes = _source_collection_qwen_http_post_json(
            endpoint,
            payload=s._qwen_deep_search_request_payload(task_text),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "Vibelution-ChallengeCup/1.0 (metadata-only research source collection)",
            },
            timeout=_source_collection_qwen_search_http_timeout(),
        )
        payload = json.loads(payload_bytes.decode("utf-8", errors="replace"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        summary["reason"] = "transport_failed"
        events.append(
            s._source_collection_execution_event(
                _SOURCE_COLLECTION_QWEN_DEEP_SEARCH_SKIPPED_EVENT,
                assignment={},
                query=deep_query,
                status="blocked",
                title="Qwen deep search failed; continuing with academic providers",
                summary=str(exc),
                refs=[endpoint[:240]],
                raw_location=endpoint,
                provider=s.SOURCE_COLLECTION_SEARCH_PROVIDER_QWEN_WEB_SEARCH,
                reason="transport_failed",
            )
        )
        summary["events"] = events
        return summary
    parsed = _qwen_deep_search_parse_response(payload if isinstance(payload, dict) else {})
    answer_text = parsed["answerText"]
    metrics = {
        "model": s._trim_text(s._dashscope_search_model(), max_length=80),
        "maxOutputTokens": s._qwen_deep_search_max_output_tokens(),
        "responseStatus": parsed["responseStatus"],
        "searchCallCount": parsed["searchCallCount"],
        "searchQueryCount": len(parsed["searchQueries"]),
        "sourceUrlCount": len(parsed["sourceUrls"]),
        "usage": parsed["usage"],
    }
    events.append(
        s._source_collection_execution_event(
            _SOURCE_COLLECTION_QWEN_DEEP_SEARCH_EXECUTED_EVENT,
            assignment={},
            query=deep_query,
            status="completed",
            title="Qwen deep search completed for this run",
            summary=(
                f"{len(parsed['sourceUrls'])} unique source URL(s) across {parsed['searchCallCount']} web search call(s); "
                "sources enter the shared record pipeline."
            ),
            refs=[endpoint[:240], *parsed["searchQueries"][:4]],
            raw_location=endpoint,
            provider=s.SOURCE_COLLECTION_SEARCH_PROVIDER_QWEN_WEB_SEARCH,
            metrics=metrics,
            answer_text=answer_text,
        )
    )
    summary["status"] = "executed"
    summary["urlCount"] = len(parsed["sourceUrls"])
    for url in parsed["sourceUrls"]:
        result = s._source_collection_result_from_qwen_source_url(url, answer_text=answer_text)
        if not result:
            continue
        identity_key = s._source_collection_result_identity_key(result)
        if identity_key and identity_key in existing_identity_records:
            summary["duplicateCount"] += 1
            events.append(
                s._source_collection_execution_event(
                    "search.duplicate_skipped",
                    assignment={},
                    query=deep_query,
                    status="completed",
                    title=f"Skipped duplicate source: {result.get('title') or result.get('sourceRef')}",
                    summary="The deep-search source matched an existing DataRecord source identity and was not written again.",
                    refs=[identity_key],
                    raw_location=url,
                    provider=s.SOURCE_COLLECTION_SEARCH_PROVIDER_QWEN_WEB_SEARCH,
                )
            )
            continue
        excluded_entry = s._source_collection_exclusion_match(team_id, run, identity_key)
        if excluded_entry is not None:
            summary["filteredCount"] += 1
            events.append(
                s._source_collection_execution_event(
                    "search.excluded_source_filtered",
                    assignment={},
                    query=deep_query,
                    status="completed",
                    title=f"Filtered excluded source: {result.get('title') or result.get('sourceRef')}",
                    summary="This deep-search source matched the source exclusion ledger for the current topic and was not written.",
                    refs=[identity_key, s._trim_text(excluded_entry.get("reason"), max_length=120)],
                    raw_location=url,
                    provider=s.SOURCE_COLLECTION_SEARCH_PROVIDER_QWEN_WEB_SEARCH,
                )
            )
            continue
        haystack = " ".join(
            s._trim_text(value, max_length=2000)
            for value in (result.get("title"), result.get("summary"), result.get("sourceRef"), result.get("rawLocation"))
            if value
        ).lower()
        blocking_terms = sorted(term for term in s._SOURCE_COLLECTION_LOW_QUALITY_TERMS if term.lower() in haystack)
        if blocking_terms:
            summary["filteredCount"] += 1
            events.append(
                s._source_collection_execution_event(
                    "search.low_quality_rejected",
                    assignment={},
                    query=deep_query,
                    status="blocked",
                    title=f"Rejected low-quality source: {result.get('title') or result.get('sourceRef')}",
                    summary="The deep-search source matched low-quality context terms: " + ", ".join(blocking_terms[:4]),
                    refs=[url[:240], *[f"blocked:{term}" for term in blocking_terms[:4]]],
                    raw_location=url,
                    provider=s.SOURCE_COLLECTION_SEARCH_PROVIDER_QWEN_WEB_SEARCH,
                )
            )
            continue
        if identity_key:
            existing_identity_records[identity_key] = result
        record = s._source_collection_record_from_search_result(
            team_id,
            run,
            {},
            deep_query,
            result,
            provider=s.SOURCE_COLLECTION_SEARCH_PROVIDER_QWEN_WEB_SEARCH,
            search_url=endpoint,
        )
        try:
            record_response = s.data_processing_service.add_record(run_id, record)
        except s.data_processing_service.DataProcessingError as exc:
            events.append(
                s._source_collection_execution_event(
                    "storage.data_record_write_failed",
                    assignment={},
                    query=deep_query,
                    status="blocked",
                    title=f"Failed to store deep-search record: {result.get('title') or url}",
                    summary=str(exc),
                    refs=[url[:240]],
                    raw_location=url,
                    provider=s.SOURCE_COLLECTION_SEARCH_PROVIDER_QWEN_WEB_SEARCH,
                )
            )
            continue
        summary["recordCount"] += 1
        events.append(
            s._source_collection_execution_event(
                "storage.data_record_written",
                assignment={},
                query=deep_query,
                status="completed",
                title=f"Stored DataRecord: {record_response.get('title') or record_response.get('recordId')}",
                summary="The deep-search source was stored in the generic data processing run before candidate import.",
                refs=[record_response.get("recordId", ""), record_response.get("sourceRef", "") or record_response.get("rawLocation", "")],
                storage_refs=[*s._source_collection_storage_refs(run), storage_artifacts["recordsPath"]],
                provider=s.SOURCE_COLLECTION_SEARCH_PROVIDER_QWEN_WEB_SEARCH,
            )
        )
        try:
            import_response = s.import_data_record_as_source_candidate(
                team_id,
                run_id,
                str(record_response.get("recordId") or ""),
                {
                    "createdByAgent": "source_collection_search_executor",
                    "tags": ["source_collection", "search_execution", "qwen_deep_search"],
                    "metadata": {
                        "sourceCollectionSearchExecution": True,
                        "searchProvider": s.SOURCE_COLLECTION_SEARCH_PROVIDER_QWEN_WEB_SEARCH,
                        "metadataOnlyDownload": True,
                        "queryId": deep_query_id,
                        "query": s._trim_text(task_text, max_length=1000),
                        "agentRole": "qwen_deep_search",
                    },
                },
            )
        except s.TeamWorkflowOrchestrationError as exc:
            events.append(
                s._source_collection_execution_event(
                    "storage.source_manifest_import_failed",
                    assignment={},
                    query=deep_query,
                    status="blocked",
                    title=f"Failed to import deep-search candidate: {record_response.get('title') or url}",
                    summary=str(exc),
                    refs=[str(record_response.get("recordId") or "")],
                    storage_refs=[storage_artifacts["candidatesPath"], storage_artifacts["candidateStorePath"]],
                    provider=s.SOURCE_COLLECTION_SEARCH_PROVIDER_QWEN_WEB_SEARCH,
                )
            )
            continue
        if import_response.get("duplicate"):
            summary["duplicateCount"] += 1
            candidate = import_response.get("candidate") if isinstance(import_response.get("candidate"), dict) else {}
            events.append(
                s._source_collection_execution_event(
                    "storage.source_manifest_duplicate_skipped",
                    assignment={},
                    query=deep_query,
                    status="completed",
                    title=f"Skipped duplicate source_manifest: {candidate.get('title') or candidate.get('candidateId')}",
                    summary="The deep-search DataRecord matched an existing source_manifest identity and was not imported again.",
                    refs=[candidate.get("candidateId", ""), str(record_response.get("recordId") or "")],
                    storage_refs=[storage_artifacts["candidatesPath"], storage_artifacts["candidateStorePath"]],
                    provider=s.SOURCE_COLLECTION_SEARCH_PROVIDER_QWEN_WEB_SEARCH,
                )
            )
        else:
            summary["importedCount"] += 1
            candidate = import_response.get("candidate") if isinstance(import_response.get("candidate"), dict) else {}
            events.append(
                s._source_collection_execution_event(
                    "storage.source_manifest_imported",
                    assignment={},
                    query=deep_query,
                    status="completed",
                    title=f"Imported source_manifest: {candidate.get('title') or candidate.get('candidateId')}",
                    summary="The deep-search DataRecord was imported as a source_manifest candidate, still outside formal Team Knowledge/RAG/official graph.",
                    refs=[candidate.get("candidateId", ""), str(record_response.get("recordId") or "")],
                    storage_refs=[storage_artifacts["candidatesPath"], storage_artifacts["candidateStorePath"]],
                    provider=s.SOURCE_COLLECTION_SEARCH_PROVIDER_QWEN_WEB_SEARCH,
                )
            )
    summary["events"] = events
    return summary


def _source_collection_search_quality_terms(query_text: str) -> set[str]:
    s = _service()
    text = s._trim_text(query_text, max_length=1000)
    lowered = text.lower()
    terms = {
        token
        for token in re.findall(r"[a-z][a-z0-9_-]{3,}", lowered)
        if token not in s._SOURCE_COLLECTION_GENERIC_SEARCH_TERMS
    }
    cjk_chars = re.findall(r"[\u4e00-\u9fff]", text)
    for size in (2, 3, 4):
        for index in range(0, max(0, len(cjk_chars) - size + 1)):
            term = "".join(cjk_chars[index : index + size])
            if term:
                terms.add(term)
    for cjk_term, translations in s._SOURCE_COLLECTION_QUERY_TERM_TRANSLATIONS.items():
        if cjk_term in text:
            terms.update(translations)
    return {term for term in terms if len(term.strip()) >= 2}


def _source_collection_search_result_quality_gate(query: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    s = _service()
    query_text = s._trim_text(query.get("query"), max_length=1000)
    query_terms = s._source_collection_search_quality_terms(query_text)
    metadata = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
    haystack = " ".join(
        s._trim_text(value, max_length=2000)
        for value in (
            result.get("title"),
            result.get("summary"),
            result.get("sourceRef"),
            result.get("rawLocation"),
            metadata.get("containerTitle"),
        )
        if value
    ).lower()
    blocking_terms = sorted(term for term in s._SOURCE_COLLECTION_LOW_QUALITY_TERMS if term.lower() in haystack)
    matched_terms = sorted(term for term in query_terms if term.lower() in haystack)
    required_matches = 1 if len(query_terms) <= 1 else 2
    accepted = bool(query_terms) and len(matched_terms) >= required_matches and not blocking_terms
    reasons: list[str] = []
    if not query_terms:
        reasons.append("query_has_no_quality_terms")
    if len(matched_terms) < required_matches:
        reasons.append("insufficient_query_overlap")
    if blocking_terms:
        reasons.append("low_quality_context_terms")
    return {
        "accepted": accepted,
        "matchedTerms": matched_terms[:12],
        "requiredMatchCount": required_matches,
        "queryTermCount": len(query_terms),
        "blockingTerms": blocking_terms[:12],
        "reasons": reasons,
    }


def _source_collection_record_from_search_result(
    team_id: str,
    run: dict[str, Any],
    assignment: dict[str, Any],
    query: dict[str, Any],
    result: dict[str, Any],
    *,
    provider: str,
    search_url: str,
) -> dict[str, Any]:
    s = _service()
    agent_role = s._trim_text(assignment.get("agentRole"), max_length=80)
    assignment_id = s._trim_text(assignment.get("assignmentId"), max_length=128)
    query_id = s._trim_text(query.get("queryId"), max_length=160)
    query_text = s._trim_text(query.get("query"), max_length=1000)
    source_ref = s._trim_text(result.get("sourceRef"), max_length=1000)
    raw_location = s._trim_text(result.get("rawLocation"), max_length=1000) or search_url
    trace = {
        "teamId": team_id,
        "runId": s._trim_text(run.get("runId"), max_length=128),
        "planId": s._trim_text((query.get("queryId") or "").split("-q", 1)[0], max_length=128),
        "queryId": query_id,
        "query": query_text,
        "assignmentId": assignment_id,
        "agentRole": agent_role,
        "searchProvider": provider,
        "searchUrl": search_url,
        "downloadKind": "metadata",
        "externalSearchTriggered": True,
        "metadataOnlyDownload": True,
        "storageTarget": "data_processing.records",
        "promptCachePartition": s._trim_text((query.get("execution") or {}).get("promptCachePartition") if isinstance(query.get("execution"), dict) else "", max_length=160),
    }
    metadata = s._normalize_metadata(result.get("metadata"))
    metadata.update(
        {
            "sourceCollectionTrace": trace,
            "searchProvider": provider,
            "searchUrl": search_url,
            "metadataOnlyDownload": True,
        }
    )
    source_identity_key = s._source_collection_result_identity_key(result)
    if source_identity_key:
        metadata["sourceIdentityKey"] = source_identity_key
    quality_signals = s._normalize_metadata(result.get("qualitySignals"))
    if source_identity_key:
        quality_signals["sourceIdentityKey"] = source_identity_key
        quality_signals["duplicateState"] = "unique_candidate"
    return {
        "sourceType": s._source_collection_data_processing_source_type(result.get("sourceType")),
        "sourceRef": source_ref,
        "rawLocation": raw_location,
        "title": s._trim_text(result.get("title"), max_length=260) or source_ref or raw_location,
        "summary": s._trim_text(result.get("summary"), max_length=4000),
        "status": "collected",
        "metadata": metadata,
        "qualitySignals": quality_signals,
        "collectionTrace": trace,
    }


def _source_collection_record_search_trace(record: dict[str, Any]) -> dict[str, Any]:
    s = _service()
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    trace = metadata.get("sourceCollectionTrace") if isinstance(metadata.get("sourceCollectionTrace"), dict) else {}
    if trace:
        return trace
    return record.get("collectionTrace") if isinstance(record.get("collectionTrace"), dict) else {}


def _source_collection_assigned_queries(assignment: dict[str, Any]) -> list[dict[str, Any]]:
    s = _service()
    scope = assignment.get("scope") if isinstance(assignment.get("scope"), dict) else {}
    return [item for item in list(scope.get("assignedQueries") or []) if isinstance(item, dict)]


def _source_collection_next_runnable_query_ids(
    assignments: list[dict[str, Any]],
    existing_query_ids: set[str],
    *,
    force: bool,
    target_assignment_ids: set[str],
    target_agent_role: str,
) -> list[str]:
    s = _service()
    query_ids: list[str] = []
    seen: set[str] = set()
    for assignment in assignments:
        assignment_id = s._trim_text(assignment.get("assignmentId"), max_length=128)
        agent_role = s._trim_text(assignment.get("agentRole"), max_length=80)
        if agent_role not in s.SOURCE_COLLECTION_SEARCH_EXECUTION_AGENT_ROLES:
            continue
        if target_assignment_ids and assignment_id not in target_assignment_ids:
            continue
        if target_agent_role and agent_role != target_agent_role:
            continue
        if not force and str(assignment.get("status") or "") not in {"open", "in_progress", "returned"}:
            continue
        for query in s._source_collection_assigned_queries(assignment):
            query_id = s._trim_text(query.get("queryId"), max_length=160)
            if not query_id or query_id in seen:
                continue
            if query_id in existing_query_ids and not force:
                continue
            seen.add(query_id)
            query_ids.append(query_id)
    return query_ids


def _source_collection_attempted_query_ids(records: list[dict[str, Any]], outputs: list[dict[str, Any]]) -> set[str]:
    s = _service()
    return s._source_collection_existing_query_ids(records) | s._source_collection_output_query_ids(outputs)


def _source_collection_existing_identity_records(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    s = _service()
    by_key: dict[str, dict[str, Any]] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        source_identity_key = s._source_collection_record_identity_key(record)
        if source_identity_key and source_identity_key not in by_key:
            by_key[source_identity_key] = record
    return by_key


def _source_collection_exclusion_match(
    team_id: str,
    run: dict[str, Any],
    source_identity_key: str,
) -> dict[str, Any] | None:
    s = _service()
    normalized_key = s._trim_text(source_identity_key, max_length=240)
    if not normalized_key:
        return None
    scope = s._source_collection_exclusion_scope(run)
    with s._WORKFLOW_LOCK:
        store = s._load_source_collection_exclusion_store(team_id)
        for entry in list(store.get("entries") or []):
            if not isinstance(entry, dict):
                continue
            if s._trim_text(entry.get("sourceIdentityKey"), max_length=240) != normalized_key:
                continue
            if s._trim_text(entry.get("scopeKey"), max_length=120) != scope["scopeKey"]:
                continue
            return dict(entry)
    return None


def _record_source_collection_exclusion_hit(
    team_id: str,
    run: dict[str, Any],
    record: dict[str, Any],
    entry: dict[str, Any],
) -> dict[str, Any]:
    s = _service()
    source_identity_key = s._trim_text(entry.get("sourceIdentityKey"), max_length=240)
    scope_key = s._trim_text(entry.get("scopeKey"), max_length=120)
    if not source_identity_key or not scope_key:
        return {}
    now = s.utc_now_iso()
    run_id = s._trim_text(run.get("runId"), max_length=160)
    record_id = s._trim_text(record.get("recordId"), max_length=160)
    with s._WORKFLOW_LOCK:
        store = s._load_source_collection_exclusion_store(team_id)
        entries = [item for item in list(store.get("entries") or []) if isinstance(item, dict)]
        stored: dict[str, Any] | None = None
        for item in entries:
            if (
                s._trim_text(item.get("sourceIdentityKey"), max_length=240) == source_identity_key
                and s._trim_text(item.get("scopeKey"), max_length=120) == scope_key
            ):
                stored = item
                break
        if stored is None:
            return {}
        stored["hitCount"] = max(1, s._source_collection_count(stored.get("hitCount"))) + 1
        stored["lastSeenAt"] = now
        stored["updatedAt"] = now
        stored["lastHitSourceSnapshot"] = s._source_collection_record_source_snapshot(record)
        run_ids = s._normalize_text_list(stored.get("runIds"), max_items=40, max_length=160)
        if run_id and run_id not in run_ids:
            run_ids.append(run_id)
        stored["runIds"] = run_ids[:40]
        record_ids = s._normalize_text_list(stored.get("recordIds"), max_items=80, max_length=160)
        if record_id and record_id not in record_ids:
            record_ids.append(record_id)
        stored["recordIds"] = record_ids[:80]
        store["entries"] = entries
        s._write_source_collection_exclusion_store(team_id, store)
        return dict(stored)


def _source_collection_execution_event(
    event_type: str,
    *,
    assignment: dict[str, Any],
    title: str,
    summary: str,
    status: str,
    query: dict[str, Any] | None = None,
    refs: list[Any] | None = None,
    raw_location: str = "",
    storage_refs: list[str] | None = None,
    provider: str = "",
    reason: str = "",
    metrics: dict[str, Any] | None = None,
    answer_text: str = "",
) -> dict[str, Any]:
    s = _service()
    now = s.utc_now_iso()
    normalized_query = query if isinstance(query, dict) else {}
    event = {
        "eventId": s._new_record_id("srcevt"),
        "eventType": event_type,
        "status": s._trim_text(status, max_length=80) or "completed",
        "title": s._trim_text(title, max_length=260),
        "summary": s._trim_text(summary, max_length=1200),
        "reason": s._trim_text(reason, max_length=80),
        "agentRole": s._trim_text(assignment.get("agentRole"), max_length=80),
        "agentId": s._trim_text(assignment.get("agentId"), max_length=160),
        "assignmentId": s._trim_text(assignment.get("assignmentId"), max_length=128),
        "queryId": s._trim_text(normalized_query.get("queryId"), max_length=160),
        "query": s._trim_text(normalized_query.get("query"), max_length=1000),
        "perspective": s._trim_text(
            normalized_query.get("perspective")
            or normalized_query.get("perspectiveId"),
            max_length=80,
        ),
        "sourceType": s._trim_text(normalized_query.get("sourceType"), max_length=80),
        "provider": s._trim_text(provider, max_length=80),
        "refs": s._normalize_text_list(refs or [], max_items=8, max_length=240),
        "rawLocation": s._trim_text(raw_location, max_length=1000),
        "storageRefs": s._normalize_text_list(storage_refs or [], max_items=8, max_length=240),
        "createdAt": now,
    }
    normalized_metrics = s._normalize_metadata(metrics) if metrics else {}
    if normalized_metrics:
        # Provider-supplied observability (e.g. the qwen deep-search model,
        # search-call count, DashScope usage tokens).  Absent on every other
        # event, so the JSONL shape of existing event types is unchanged.
        event["metrics"] = normalized_metrics
    normalized_answer = s._trim_text(answer_text, max_length=_SOURCE_COLLECTION_QWEN_DEEP_SEARCH_ANSWER_MAX_CHARS)
    if normalized_answer:
        # Run-level model synthesis for the qwen deep-search event only; the
        # downstream extractor reads it as run-level context, not per-record.
        event["answerText"] = normalized_answer
    return event


def _append_source_collection_execution_artifacts(
    team_id: str,
    run_id: str,
    *,
    execution_events: list[dict[str, Any]],
    created_records: list[dict[str, Any]],
    imported: list[dict[str, Any]],
) -> None:
    s = _service()
    paths = s._source_collection_storage_artifact_paths(team_id, run_id)
    paths["runDirectory"].mkdir(parents=True, exist_ok=True)
    paths["artifactsDirectory"].mkdir(parents=True, exist_ok=True)
    if execution_events:
        s._append_jsonl(paths["searchEventsPath"], execution_events)
    if created_records:
        s._append_jsonl(paths["recordsPath"], created_records)
    candidate_records = [
        item.get("candidate")
        for item in imported
        if isinstance(item, dict) and isinstance(item.get("candidate"), dict)
    ]
    if candidate_records:
        s._append_jsonl(paths["candidatesPath"], candidate_records)


def _source_collection_query_event_summaries(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    s = _service()
    summaries: list[dict[str, Any]] = []
    for event in events[:80]:
        if not isinstance(event, dict):
            continue
        assignment = event.get("assignment") if isinstance(event.get("assignment"), dict) else {}
        query = event.get("query") if isinstance(event.get("query"), dict) else {}
        summaries.append(
            {
                "eventType": s._trim_text(event.get("eventType") or event.get("type"), max_length=120),
                "status": s._trim_text(event.get("status"), max_length=80),
                "assignmentId": s._trim_text(event.get("assignmentId") or assignment.get("assignmentId"), max_length=128),
                "agentRole": s._trim_text(event.get("agentRole") or assignment.get("agentRole"), max_length=80),
                "queryId": s._trim_text(event.get("queryId") or query.get("queryId"), max_length=160),
                "provider": s._trim_text(query.get("provider") or event.get("provider"), max_length=80),
                "refCount": len(list(event.get("refs") or [])) if isinstance(event.get("refs"), list) else 0,
                "storageRefCount": len(list(event.get("storageRefs") or [])) if isinstance(event.get("storageRefs"), list) else 0,
            }
        )
    return summaries


def project_source_collection_search_trace(
    team_id: str,
    run_id: str,
    *,
    assignment_id: str = "",
    assignment_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Project immutable search receipts into the workflow artifact trace.

    The JSONL execution log remains the single authority. Agent-authored
    ``searchTrace`` is deliberately not an input. Terminal meaning comes from
    ``eventType`` because duplicate/excluded events legitimately use
    ``status=completed`` without representing a newly found source.
    """
    s = _service()
    normalized_run_id = s._trim_text(run_id, max_length=160)
    normalized_assignment_ids = {
        s._trim_text(item, max_length=128)
        for item in [assignment_id, *(assignment_ids or [])]
        if s._trim_text(item, max_length=128)
    }
    if not normalized_run_id:
        return []
    events_path = s._source_collection_storage_artifact_paths(
        team_id,
        normalized_run_id,
    )["searchEventsPath"]
    events = [
        dict(item)
        for item in s._read_jsonl(events_path)
        if isinstance(item, dict)
        and (
            not normalized_assignment_ids
            or s._trim_text(item.get("assignmentId"), max_length=128)
            in normalized_assignment_ids
        )
        and s._trim_text(item.get("queryId"), max_length=160)
    ]
    providers_by_query: dict[tuple[str, str], set[str]] = {}
    for event in events:
        provider = s._trim_text(event.get("provider"), max_length=80)
        if provider:
            key = (
                s._trim_text(event.get("assignmentId"), max_length=128),
                s._trim_text(event.get("queryId"), max_length=160),
            )
            providers_by_query.setdefault(key, set()).add(provider)

    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    order: list[tuple[str, str, str]] = []
    for event in events:
        assignment = s._trim_text(event.get("assignmentId"), max_length=128)
        query_id = s._trim_text(event.get("queryId"), max_length=160)
        provider = s._trim_text(event.get("provider"), max_length=80)
        if not provider:
            candidates = providers_by_query.get((assignment, query_id), set())
            provider = next(iter(candidates)) if len(candidates) == 1 else "unknown"
        key = (assignment, query_id, provider)
        if key not in grouped:
            order.append(key)
            grouped[key] = []
        grouped[key].append(event)

    status_by_event_type = {
        _FORMAL_SEARCH_EVENT_TYPE: "found",
        "storage.source_manifest_imported": "found",
        "storage.data_record_written": "found",
        "search.duplicate_skipped": "duplicate",
        "storage.source_manifest_duplicate_skipped": "duplicate",
        "search.duplicates_only_output_recorded": "duplicate",
        "search.excluded_source_filtered": "excluded",
        "search.excluded_sources_only_output_recorded": "excluded",
        "search.low_quality_rejected": "excluded",
        "search.executed": "returned",
        "search.failed": "failed",
    }
    priority = {"failed": 0, "returned": 1, "excluded": 2, "duplicate": 3, "found": 4}
    projected: list[dict[str, Any]] = []
    for assignment, query_id, provider in order:
        group = grouped[(assignment, query_id, provider)]
        terminal_status = ""
        refs: list[str] = []
        receipt_ref_sets: list[list[str]] = []
        event_ids: list[str] = []
        for event in group:
            event_type = s._trim_text(event.get("eventType"), max_length=120)
            candidate_status = status_by_event_type.get(event_type, "")
            if priority.get(candidate_status, -1) > priority.get(terminal_status, -1):
                terminal_status = candidate_status
            for value in [
                *(event.get("refs") if isinstance(event.get("refs"), list) else []),
                event.get("rawLocation"),
            ]:
                text = s._trim_text(value, max_length=1000)
                if text and text not in refs:
                    refs.append(text)
            raw_receipt_ref_sets = event.get("receiptRefSets")
            if isinstance(raw_receipt_ref_sets, list):
                for raw_receipt_refs in raw_receipt_ref_sets:
                    if isinstance(raw_receipt_refs, dict):
                        raw_receipt_refs = raw_receipt_refs.get("refs")
                    if not isinstance(raw_receipt_refs, list):
                        continue
                    normalized_receipt_refs: list[str] = []
                    for value in raw_receipt_refs:
                        text = s._trim_text(value, max_length=1000)
                        if text and text not in normalized_receipt_refs:
                            normalized_receipt_refs.append(text)
                    if normalized_receipt_refs and normalized_receipt_refs not in receipt_ref_sets:
                        receipt_ref_sets.append(normalized_receipt_refs)
            else:
                # A query may contain both grouped and older single-locator
                # receipts. Preserve each ungrouped locator independently;
                # never infer a URL/DOI pair from an event's flattened refs.
                for value in [*(event.get("refs") if isinstance(event.get("refs"), list) else []), event.get("rawLocation")]:
                    text = s._trim_text(value, max_length=1000)
                    if text and [text] not in receipt_ref_sets:
                        receipt_ref_sets.append([text])
            event_id = s._trim_text(event.get("eventId"), max_length=160)
            if event_id and event_id not in event_ids:
                event_ids.append(event_id)
        if not terminal_status:
            continue
        failure_reason = ""
        if terminal_status == "returned" and not refs:
            terminal_status = "no_credible_source"
            failure_reason = "terminal_provider_receipt_without_results"
        projected_item = {
            "sourceCollectionRunId": normalized_run_id,
            "assignmentId": assignment,
            "queryId": query_id,
            "provider": provider,
            "query": s._trim_text(group[0].get("query"), max_length=1000),
            "perspective": s._trim_text(
                group[0].get("perspective"),
                max_length=80,
            ),
            "status": terminal_status,
            "resultRefs": refs,
            "eventIds": event_ids,
            "failureReason": failure_reason,
            "startedAt": s._trim_text(group[0].get("createdAt"), max_length=80),
            "terminalAt": s._trim_text(group[-1].get("createdAt"), max_length=80),
        }
        if receipt_ref_sets:
            projected_item["receiptRefSets"] = receipt_ref_sets
        projected.append(projected_item)
    return projected


def _source_collection_record_identity_key(record: dict[str, Any]) -> str:
    s = _service()
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    quality_signals = record.get("qualitySignals") if isinstance(record.get("qualitySignals"), dict) else {}
    existing = s._trim_text(metadata.get("sourceIdentityKey") or quality_signals.get("sourceIdentityKey"), max_length=160)
    if existing:
        return existing
    return s._source_collection_identity_key(
        source_ref=record.get("sourceRef"),
        raw_location=record.get("rawLocation"),
        doi=metadata.get("doi") or quality_signals.get("doi"),
        url=metadata.get("url") or quality_signals.get("url"),
        title=record.get("title"),
        container=metadata.get("containerTitle") or metadata.get("container") or quality_signals.get("containerTitle") or quality_signals.get("container"),
        published=metadata.get("issued") or metadata.get("published") or quality_signals.get("issued") or quality_signals.get("published"),
    )
