"""Local full-body embeddings and RRF over already authorized current knowledge.

The canonical owner store owns bodies and validity. JSON index records are
rebuildable derived data and existing memory cleanup owns their deletion.
Only an explicit index build may prepare/download a model.
"""

from __future__ import annotations

import math
import re
import threading
from typing import Any

from .. import knowledge_embeddings as embeddings
from .. import rag_vector_index_service as index
from .. import team_knowledge_service as knowledge
from . import lifecycle
from .search_ranking import _bm25_text_for_result, _rank_bm25_search_results

CHUNK_CHARS = 320
CHUNK_OVERLAP = 64
RRF_K = 60
# voyage-4-nano emits 2048-dimensional vectors. Keep this explicit
# fallback for readiness payloads that omit their measured model dimension.
DEFAULT_EMBEDDING_DIMENSION = 2048
_BUILD_LOCK = threading.Lock()


def _cache_dir():
    return index._index_root() / "model-cache"


def warm_prepared_model() -> str:
    """Load only the locally prepared model, without reading any knowledge body."""
    cache = _cache_dir()
    state = embeddings.readiness(cache_dir=cache)
    if not state.get("prepared") or not state.get("ready") or state.get("loaded"):
        return "skipped"
    if not any(index._items_dir().glob("*.json")):
        return "empty_index"
    # encode owns the process-wide model lock and enforces local_files_only.
    embeddings.encode(["预热"], purpose="query", cache_dir=cache)
    return "warmed"


def _model_ready(state: dict) -> bool:
    if "ready" in state:
        return bool(state["ready"])
    if state.get("status") in {"load_failed", "failed", "unavailable", "not_prepared"}:
        return False
    return bool(state.get("cached") or state.get("loaded") or state.get("prepared") or state.get("status") in {"ready", "cached", "loaded"})


def _model_dimension(state: dict) -> int:
    try:
        dimension = int(state.get("dimension") or 0)
    except (AttributeError, TypeError, ValueError, OverflowError):
        dimension = 0
    return dimension if dimension > 0 else DEFAULT_EMBEDDING_DIMENSION


def _validated_model_chunks(raw_chunks: list[dict], expected_dimension: int) -> tuple[list[dict] | None, bool]:
    """Return chunks only when every stored vector matches the active model."""
    try:
        chunks = index._validated_chunks(raw_chunks or [])
    except (ValueError, TypeError, KeyError, OverflowError):
        return None, False
    if not chunks:
        return None, False
    if any(len(chunk["vector"]) != expected_dimension for chunk in chunks):
        return None, True
    return chunks, False


def _semantic_record_state(
    candidate: dict,
    record: dict | None,
    expected_dimension: int,
    *,
    hash_key: str = "contentHash",
) -> tuple[str, list[dict] | None]:
    """Classify one derived record against the active semantic model."""
    if not isinstance(record, dict) or not record:
        return "missing", None
    status = str(record.get("status") or "indexed").strip().lower()
    if status == "failed":
        return "failed", None
    if status != "indexed":
        return "stale", None
    expected_hash = str(candidate.get(hash_key) or "").strip()
    record_hash = str(record.get("contentHash") or "").strip()
    if not expected_hash or record_hash != expected_hash:
        return "stale", None
    if str(record.get("embeddingModel") or "").strip() != embeddings.DEFAULT_MODEL_NAME:
        return "stale", None
    chunks, dimension_mismatch = _validated_model_chunks(record.get("chunks") or [], expected_dimension)
    if dimension_mismatch:
        return "dimension_mismatch", None
    if not chunks:
        return "missing", None
    return "indexed", chunks


def _scope_candidates(owner: dict, base: dict, *, agent_id: str) -> list[dict]:
    return [row for row in index.list_indexable_knowledge_items(agent_id=agent_id)
            if row["ownerType"] == owner["ownerType"] and row["ownerId"] == owner["ownerId"]
            and row["knowledgeBaseId"] == base["knowledgeBaseId"]]


def _scope_index_coverage(candidates: list[dict], expected_dimension: int) -> tuple[int, int]:
    """Count current, comparable vectors and model-dimension mismatches."""
    indexed = 0
    dimension_mismatches = 0
    with index._LOCK:
        for candidate in candidates:
            record_id = index._record_id_for_item(candidate)
            record = index._read_json(index._item_record_path(record_id)) or {}
            record_state, _ = _semantic_record_state(candidate, record, expected_dimension)
            if record_state == "dimension_mismatch":
                dimension_mismatches += 1
            elif record_state == "indexed":
                indexed += 1
    return indexed, dimension_mismatches


def _chunks(body: str) -> list[dict]:
    rows = []
    for start in range(0, len(body), CHUNK_CHARS - CHUNK_OVERLAP):
        end = min(len(body), start + CHUNK_CHARS)
        rows.append({"start": start, "end": end})
        if end == len(body):
            break
    return rows


def get_semantic_index_health(*, agent_id: str = "", internal: bool = False) -> dict:
    state = embeddings.readiness(cache_dir=_cache_dir())
    candidates = index.list_indexable_knowledge_items(agent_id=agent_id, internal=internal)
    indexed = 0
    stale = 0
    failed = 0
    dimension_mismatches = 0
    expected_dimension = _model_dimension(state)
    for candidate in candidates:
        record_id = index._record_id_for_item(candidate)
        record = index._read_json(index._item_record_path(record_id)) or {}
        record_state, _ = _semantic_record_state(candidate, record, expected_dimension)
        if record_state == "indexed":
            indexed += 1
        elif record_state == "stale":
            stale += 1
        elif record_state == "failed":
            failed += 1
        elif record_state == "dimension_mismatch":
            dimension_mismatches += 1
    ready = _model_ready(state)
    prepared = bool(state.get("prepared", state.get("cached", ready)))
    loaded = bool(state.get("loaded", state.get("status") == "loaded"))
    fully_indexed = bool(candidates) and indexed == len(candidates)
    reason = (state.get("reason") or ("model_not_prepared" if not prepared else "model_unavailable")) if not ready else (
        "embedding_dimension_mismatch" if dimension_mismatches else
        "missing_or_stale_vectors" if indexed < len(candidates) and candidates else
        "no_indexable_items" if not candidates else ""
    )
    return {"status": "ready" if ready and fully_indexed else "degraded" if ready and (indexed or dimension_mismatches) else "unavailable",
            "reason": reason,
            "embeddingModel": embeddings.DEFAULT_MODEL_NAME, "embeddingProvider": "fastembed",
            "modelPrepared": prepared, "modelLoaded": loaded,
            # missingItemCount is the total semantic coverage gap; stale, failed,
            # and dimension counts are diagnostic subsets and are not additive.
            "indexedItemCount": indexed, "staleItemCount": stale,
            "missingItemCount": len(candidates)-indexed, "failedItemCount": failed,
            "dimensionMismatchCount": dimension_mismatches,
            "indexableItemCount": len(candidates), "vectorEnabled": ready and indexed > 0}


def build_knowledge_index(knowledge_base_id: str, *, agent_id: str, prepare_model: bool = False) -> dict[str, Any]:
    """Build an owner-scoped index only with canonical review permission."""
    owner, base = knowledge._require_base_with_owner(knowledge_base_id)
    _require_index_permission(owner, base, agent_id)
    if str(base.get("status") or "active") != "active":
        raise knowledge.TeamKnowledgeError("An archived knowledge base cannot be indexed.")
    if not _BUILD_LOCK.acquire(blocking=False):
        raise knowledge.TeamKnowledgeError("A knowledge index build is already running.")
    try:
        cache = _cache_dir()
        if prepare_model:
            embeddings.prepare(cache_dir=cache)
        state = embeddings.readiness(cache_dir=cache)
        if not _model_ready(state):
            knowledge._record_event("knowledge.semantic_index.build.unavailable", owner, base["knowledgeBaseId"], actor_agent_id=agent_id,
                                    fields={"reason": state.get("reason") or "model_not_prepared", "indexedItemCount": 0})
            return {"status": "unavailable", "model": state, "indexedItemCount": 0, "failedItemCount": 0}
        expected_dimension = _model_dimension(state)
        with knowledge._LOCK:
            candidates = _scope_candidates(owner, base, agent_id=agent_id)
        failed = 0
        for metadata in candidates:
            try:
                _publish_item(knowledge_base_id, metadata, owner=owner, base=base, agent_id=agent_id,
                              expected_dimension=expected_dimension)
            except (ValueError, RuntimeError, knowledge.TeamKnowledgeError):
                failed += 1
        # Re-read the canonical scope after inference and publication. Holding
        # the knowledge lock blocks concurrent governed additions during this
        # snapshot; the nested index lock follows the publisher's lock order.
        with knowledge._LOCK:
            current_candidates = _scope_candidates(owner, base, agent_id=agent_id)
            indexed, dimension_mismatches = _scope_index_coverage(current_candidates, expected_dimension)
            missing = len(current_candidates) - indexed
            status = ("ready" if current_candidates and indexed == len(current_candidates) else
                      "degraded" if current_candidates and (indexed or dimension_mismatches or failed) else
                      "unavailable")
            reason = ("embedding_dimension_mismatch" if dimension_mismatches else
                      "missing_or_stale_vectors" if missing and current_candidates else
                      "no_indexable_items" if not current_candidates else "")
            knowledge._record_event("knowledge.semantic_index.built", owner, base["knowledgeBaseId"], actor_agent_id=agent_id,
                                    fields={"status": status, "reason": reason, "indexedItemCount": indexed,
                                            "failedItemCount": failed, "candidateItemCount": len(current_candidates),
                                            "initialCandidateItemCount": len(candidates), "missingItemCount": missing,
                                            "dimensionMismatchCount": dimension_mismatches,
                                            "embeddingModel": embeddings.DEFAULT_MODEL_NAME})
            return {"status": status,
                    "reason": reason, "indexedItemCount": indexed, "failedItemCount": failed,
                    "candidateItemCount": len(current_candidates), "initialCandidateItemCount": len(candidates),
                    "missingItemCount": missing, "dimensionMismatchCount": dimension_mismatches,
                    "embeddingModel": embeddings.DEFAULT_MODEL_NAME, "knowledgeBaseId": base["knowledgeBaseId"]}
    finally:
        _BUILD_LOCK.release()


def _require_index_permission(owner: dict, base: dict, agent_id: str, *, reviewed_item: dict | None = None) -> None:
    """Only a single-item sync may follow the steward's direct source approval."""
    if (reviewed_item is not None and owner["ownerType"] == "team"
            and reviewed_item.get("ingestionMode") == "source_review_direct"
            and reviewed_item.get("reviewedByAgentId") == agent_id
            and knowledge._is_global_knowledge_steward(agent_id)):
        knowledge._require_permission(owner, base, agent_id, "propose")
        return
    knowledge._require_permission(owner, base, agent_id, "review")
    if owner["ownerType"] == "agent" and owner["ownerId"] != agent_id:
        raise knowledge.TeamKnowledgePermissionError("Private knowledge indexing requires its owner.")


def _publish_item(knowledge_base_id: str, metadata: dict, *, owner: dict, base: dict, agent_id: str,
                  expected_dimension: int | None = None, reviewed_sync: bool = False) -> bool:
    item = knowledge.get_readable_knowledge_item(knowledge_base_id, metadata["knowledgeItemId"], agent_id=agent_id)
    if reviewed_sync:
        # Only the canonical item can attest who approved this source.
        _require_index_permission(owner, base, agent_id, reviewed_item=item)
    body = str(item.get("content") or "")
    chunks = _chunks(body)
    texts = [str(item.get("title") or "")[:80] + "\n" + body[row["start"]:row["end"]] for row in chunks]
    vectors = embeddings.encode(texts, purpose="passage", cache_dir=_cache_dir())
    if len(vectors) != len(chunks) or not chunks:
        raise ValueError("Embedding output does not cover the complete knowledge body.")
    if expected_dimension is None:
        expected_dimension = _model_dimension(embeddings.readiness(cache_dir=_cache_dir()))
    if any(len(vector) != expected_dimension for vector in vectors):
        raise ValueError("Embedding output does not match the active model dimension.")
    for chunk, vector in zip(chunks, vectors):
        chunk["vector"] = vector
    with knowledge._LOCK:
        # A concurrent revision, ACL change, base archive, or withdrawal can
        # complete during inference. Re-read every publishing authority while
        # holding the canonical store lock before writing derived vectors.
        current_owner, current_base = knowledge._require_base_with_owner(knowledge_base_id)
        if str(current_base.get("status") or "active") != "active":
            return False
        current = knowledge.get_readable_knowledge_item(
            knowledge_base_id, metadata["knowledgeItemId"], agent_id=agent_id,
        )
        _require_index_permission(current_owner, current_base, agent_id, reviewed_item=current if reviewed_sync else None)
        artifacts = {
            row["sourceArtifactId"]: row
            for row in knowledge._source_artifacts_for_base(current_owner, current_base["knowledgeBaseId"])
        }
        current_items = knowledge._read_jsonl(knowledge._items_path_for_owner(current_owner))
        if lifecycle.lifecycle_states_for_base(current_owner, current_base, current_items, artifacts).get(current["knowledgeItemId"]) != "active":
            return False
        if index._content_hash(current) != metadata["contentHash"]:
            return False
        current_metadata = {
            **current,
            "ownerType": current_owner["ownerType"],
            "ownerId": current_owner["ownerId"],
            "contentHash": index._content_hash(current),
        }
        index.write_index_record(current_metadata, embedding_provider="fastembed", embedding_model=embeddings.DEFAULT_MODEL_NAME, chunks=chunks)
    return True


def sync_reviewed_item(knowledge_base_id: str, item: dict, *, agent_id: str) -> dict:
    """Refresh only the applied item, offline; approval remains canonical on index failure."""
    state = embeddings.readiness(cache_dir=_cache_dir())
    if not _model_ready(state):
        return {"status": "unavailable", "reason": "model_not_prepared"}
    try:
        owner, base = knowledge._require_base_with_owner(knowledge_base_id)
        metadata = {**item, "ownerType": owner["ownerType"], "ownerId": owner["ownerId"], "contentHash": index._content_hash(item)}
        ok = _publish_item(knowledge_base_id, metadata, owner=owner, base=base, agent_id=agent_id,
                           expected_dimension=_model_dimension(state), reviewed_sync=True)
        return {"status": "indexed" if ok else "stale", "embeddingModel": embeddings.DEFAULT_MODEL_NAME}
    except (RuntimeError, ValueError, knowledge.TeamKnowledgeError):
        return {"status": "failed", "reason": "index_sync_failed"}


# Raw cosine for voyage-4-nano, not a cutoff on RRF (which encodes rank only).
# Explicit semantic mode remains available for exploratory, high-recall queries.
_HYBRID_MIN_COSINE = 0.40


def _hybrid_evidence(rows: list[dict], query: str, indexed: set[str]) -> list[dict]:
    """Exclude incidental token overlaps without suppressing exact or unindexed hits."""
    terms = query.casefold().split()
    # An opaque reference like ABC91234 is not interchangeable with another
    # reference. Do not impose this constraint on ordinary multi-word queries.
    identifiers = []
    if len(terms) == 1:
        identifiers = [
            part for part in re.findall(r"[a-z0-9]{5,}", terms[0])
            if not part.isalpha() and not part.isdigit()
        ]
    kept = []
    for row in rows:
        weak = (index._record_id_for_item(row) in indexed
                and float(row.get("vectorScore") or 0) < _HYBRID_MIN_COSINE)
        if weak or identifiers:
            text = _bm25_text_for_result(row.get("_searchDocument") or row).casefold()
            if identifiers and not any(code in text for code in identifiers):
                continue
            if weak and not all(term in text for term in terms):
                continue
        kept.append(row)
    return kept


def _confirm_concept(query: str, ranked: list[dict], current: list, dimension: int) -> bool:
    """Rescue only a corroborated first choice after an empty hybrid search.

    Use the same authorized chunks, without expanding names, codes or dates.
    The second view must strengthen the original lead, not replace the winner.
    """
    if len(ranked) < 2 or not re.fullmatch(r"[\u4e00-\u9fff，、？?。 ]{6,128}", query):
        return False
    first = ranked[0]
    score = first["vectorScore"]
    if score < 0.25 or score <= ranked[1]["vectorScore"]:
        return False
    try:
        vector = embeddings.encode(["相关概念：" + query], purpose="query", cache_dir=_cache_dir())[0]
        norm = math.sqrt(sum(value ** 2 for value in vector))
        if len(vector) != dimension or not math.isfinite(norm) or norm <= 0:
            return False
    except (RuntimeError, ValueError, IndexError):
        return False

    winner = index._record_id_for_item(first)
    confirmed = runner_up = 0.0
    for candidate, chunks in current:
        best = max(sum(a * b for a, b in zip(vector, row["vector"])) for row in chunks) / norm
        if index._record_id_for_item(candidate) == winner:
            confirmed = best
        else:
            runner_up = max(runner_up, best)
    # Voyage-4-nano cosine. Require both a gain over the raw question and
    # separation from competitors. Never lower the general hybrid cutoff.
    return confirmed >= max(0.30, score + 0.05, runner_up + 0.03)


def rank_candidates(candidates: list[dict], query: str, *, mode: str) -> tuple[list[dict], dict]:
    """Cosine/RRF after ACL and lifecycle filtering, with truthful fallback status."""
    state = embeddings.readiness(cache_dir=_cache_dir())
    info = {"status": "unavailable", "requestedMode": mode, "effectiveMode": "bm25" if mode == "hybrid" else "semantic",
            "embeddingModel": embeddings.DEFAULT_MODEL_NAME, "indexedCandidateCount": 0, "missingCandidateCount": len(candidates),
            "dimensionMismatchCount": 0,
            "reason": (state.get("reason") or "model_not_prepared") if not _model_ready(state) else "missing_or_stale_vectors",
            "scope": "formal_knowledge", "impact": "keyword_retrieval_only" if mode == "hybrid" else "semantic_matching_unavailable"}
    lexical = [row for row in _rank_bm25_search_results(candidates, query) if float(row.get("bm25Score") or 0) > 0]
    offline_retryable = bool(state.get("prepared")) and state.get("status") == "load_failed"
    if not candidates or (not _model_ready(state) and not offline_retryable):
        return (lexical if mode == "hybrid" else []), info
    expected_dimension = _model_dimension(state)
    current = []
    dimension_mismatches = 0
    for candidate in candidates:
        record_id = index._record_id_for_item(candidate)
        record = index._read_json(index._item_record_path(record_id)) or {}
        record_state, chunks = _semantic_record_state(
            candidate,
            record,
            expected_dimension,
            hash_key="_indexContentHash",
        )
        if record_state == "dimension_mismatch":
            dimension_mismatches += 1
        elif record_state == "indexed" and chunks:
            current.append((candidate, chunks))
    if not current:
        if dimension_mismatches:
            info.update(status="degraded", reason="embedding_dimension_mismatch",
                        dimensionMismatchCount=dimension_mismatches,
                        impact="semantic_matching_excludes_dimension_mismatched_vectors")
        return (lexical if mode == "hybrid" else []), info
    try:
        query_vector = embeddings.encode([query], purpose="query", cache_dir=_cache_dir())[0]
        if len(query_vector) != expected_dimension:
            info.update(status="degraded", reason="query_embedding_dimension_mismatch",
                        dimensionMismatchCount=dimension_mismatches,
                        effectiveMode="bm25" if mode == "hybrid" else "semantic",
                        impact="semantic_matching_unavailable_for_current_query")
            return (lexical if mode == "hybrid" else []), info
        norm = math.sqrt(sum(float(value) ** 2 for value in query_vector))
        if not math.isfinite(norm) or norm <= 0:
            raise ValueError("Invalid query vector")
        query_vector = [float(value) / norm for value in query_vector]
    except (RuntimeError, ValueError, IndexError):
        info["errorType"] = "embedding_unavailable"
        info["reason"] = state.get("reason") or "embedding_inference_failed"
        return (lexical if mode == "hybrid" else []), info
    vector_ranked = []
    for candidate, chunks in current:
        matches = [(sum(a*b for a, b in zip(query_vector, row["vector"])), row) for row in chunks if len(row["vector"]) == len(query_vector)]
        if not matches:
            continue
        score, chunk = max(matches, key=lambda pair: pair[0])
        if score <= 0:
            continue
        body = str((candidate.get("_searchDocument") or {}).get("content") or "")
        vector_ranked.append({**candidate, "vectorScore": round(score, 6), "semanticScore": round(score, 6),
                              "matchReason": "vector", "searchMode": mode,
                              "matchedExcerpt": body[chunk["start"]:chunk["end"]], "matchedContentOffset": chunk["start"]})
    vector_ranked.sort(key=lambda row: (-row["vectorScore"], index._record_id_for_item(row)))
    ranking_status = "ready" if len(current) == len(candidates) else "degraded"
    reason = "embedding_dimension_mismatch" if dimension_mismatches else "missing_or_stale_vectors" if len(current) < len(candidates) else ""
    impact = ("semantic_matching_excludes_dimension_mismatched_vectors" if dimension_mismatches else
              "semantic_matching_covers_indexed_candidates_only" if len(current) < len(candidates) else "")
    info.update(status=ranking_status, effectiveMode=mode,
                indexedCandidateCount=len(current), missingCandidateCount=len(candidates)-len(current),
                dimensionMismatchCount=dimension_mismatches, reason=reason, impact=impact)
    if mode == "semantic":
        return vector_ranked, info
    scores, combined = {}, {}
    for ranking in (vector_ranked, lexical):
        for rank, row in enumerate(ranking, 1):
            key = index._record_id_for_item(row)
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
            combined[key] = {**row, **combined.get(key, {})}
    fused = [{**combined[key], "semanticScore": round(value, 8), "rrfScore": round(value, 8),
              "searchMode": "hybrid", "matchReason": "hybrid_rrf"} for key, value in scores.items()]
    fused.sort(key=lambda row: (-row["rrfScore"], index._record_id_for_item(row)))
    indexed = {index._record_id_for_item(row) for row, _ in current}
    kept = _hybrid_evidence(fused, query, indexed)
    if not kept and not lexical and _confirm_concept(query, vector_ranked, current, expected_dimension):
        # Without lexical hits the fused order is the vector order.
        kept = fused[:1]
    return kept, info
