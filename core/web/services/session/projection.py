"""Session list/detail DTO projection helpers.

Claim scope: list_sessions / get_session_detail and the summary/detail/cache
composition builders that shape API payloads.

SSE publish lives in ``publish.py``. Hot-path submit/worker/persist stay in
their own packs. Late-bound facade keeps monkeypatches stable.
"""

from __future__ import annotations

from core.chat.session_activity import activity_outcome, execution_owns_turn
from core.runtime_manager.work_run_status import resolve_work_run_activity, work_run_has_execution
from core.infrastructure.developer_sandbox import snapshot_formal_workspace_paths

import hashlib
import json
import logging
import pickle
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from core.chat.turn_journal import EVENT_SESSION_RECOVERY_RESUMED
from core.infrastructure.cache_memory_budget import (
    ENTRY_BASE_BYTES,
    estimate_serialized_bytes,
    evict_lru_entries,
)
from core.research.workflow.contracts.discussion_scope import (
    PREFORMAL_CANDIDATE_REVIEW_SCOPE_KIND,
)
from core.web.services.session.signals_format import _current_session_route_fallback
from core.web.services.session.timebase import parse_timestamp_utc
from core.web.services.session import conversation_references
from core.web.services.session import control as _stop_control
from core.web.services.session import pending_question
from core.web.services.session.journal_bridge import (
    _cache_key as _ledger_events_shared_cache_key,
)


logger = logging.getLogger(__name__)

_SESSION_SUMMARY_MESSAGE_SCAN_LIMIT = 12
_SESSION_SUMMARY_EVENT_SCAN_LIMIT = 64

# Ledger projection snapshot cache: the detail transcript pipeline replays the
# full journal on every request (branch analysis + model-visible replay +
# guidance restore + full stat-message normalization). Journal parsing itself
# already reuses the append-only prefix cache; the remaining cost is the
# projection work, so the finished projection is cached keyed on the same
# ledger signature the events cache uses. Any append changes the signature and
# the next read rebuilds exactly once — no invalidation hooks, no journal
# semantics change. Bounded LRU keeps memory flat across sessions.
#
# Live (running) sessions append constantly, so "rebuild on the request thread"
# turns every poll into a full-journal replay and — with several resumed
# sessions polling at once — starves the single asyncio loop hard enough that
# SSE heartbeats drop and clients reconnect-storm. Running sessions therefore
# get stale-while-revalidate reads (see _ledger_projection_cache_entry): a
# miss serves the previous snapshot for a short window and hands one rebuild
# to a dedicated single-worker executor so at most one projection rebuild runs
# process-wide at any time. Idle sessions keep the exact rebuild semantics.
_LEDGER_PROJECTION_CACHE_MAX_ENTRIES = 32
# The snapshot holds raw messages + normalized stat messages + timeline rows,
# all proportional to the ledger; cap total weight so a few long sessions do
# not pin unbounded payloads.
_LEDGER_PROJECTION_CACHE_MAX_BYTES = 256 * 1024 * 1024
_LEDGER_PROJECTION_CACHE_LOCK = threading.Lock()
_LEDGER_PROJECTION_CACHE: dict[str, dict[str, Any]] = {}
# How long the previous snapshot may be served while a rebuild is pending.
_LEDGER_PROJECTION_STALE_SERVE_SECONDS = 2.0
# Lightweight running detail readbacks (include_secondary=False) are frequent
# polls while SSE / live overlay owns the in-flight turn. They may serve an
# expired snapshot instead of blocking the request on a full replay: the miss
# still queues one background rebuild, and the live overlay is appended fresh
# outside the snapshot. Heavy reads and idle sessions keep the age window.
_LEDGER_PROJECTION_LIGHTWEIGHT_READ: ContextVar[bool] = ContextVar(
    "ledger_projection_lightweight_read",
    default=False,
)
# One serve-stale verdict per (session, request mode, captured signature):
# every detail consumer of one request (messages / branch head / stat messages
# / timeline) shares it instead of each field deciding on its own mid-request.
# The request mode is part of the key so a lightweight poll's expired-snapshot
# verdict is never reused by a heavy read (or vice versa).
_LEDGER_PROJECTION_SWR_DECISIONS: dict[
    tuple[str, bool],
    tuple[tuple[Any, ...], bool, float],
] = {}
# Single-flight rebuild bookkeeping: cache keys queued or running on the
# rebuild executor. One submission per session regardless of poll pressure.
_SWR_REBUILD_LOCK = threading.Lock()
_SWR_REBUILD_IN_FLIGHT: set[str] = set()
# Only the rebuild thread itself may bypass stale-serve (its reads must
# produce fresh snapshots, never re-serve or re-schedule).
_SWR_REBUILD_STATE = threading.local()
# All rebuilds serialize on one named worker: parallel full-journal replays
# only interleave under the GIL and make every session slower together.
_SWR_REBUILD_EXECUTOR = ThreadPoolExecutor(
    max_workers=1,
    thread_name_prefix="session-detail-projection-rebuild",
)


def _ledger_projection_cache_key(session_id: str) -> str:
    """Share the events cache key namespace (resolved root + session id)."""

    return _ledger_events_shared_cache_key(Path(_service().PROJECT_ROOT), session_id)


def _in_projection_rebuild_thread() -> bool:
    return bool(getattr(_SWR_REBUILD_STATE, "rebuilding", False))


def _ledger_projection_cache_entry(
    session_id: str,
    signature: tuple[Any, ...],
    *,
    lightweight_read: bool | None = None,
) -> dict[str, Any] | None:
    """Return the projection snapshot for one session read.

    Exact signature match returns the snapshot as-is. For a running session a
    miss turns into a stale-while-revalidate read: the previous snapshot is
    returned (never None mid-stale-window) and exactly one rebuild is queued
    on the shared executor. A running lightweight detail readback
    (``include_secondary=False``) also tolerates an expired snapshot, since
    SSE / live overlay carries the in-flight turn; it still queues the same
    single-flight rebuild. The verdict is memoized per (session, request mode,
    signature) so messages, branch head, stat messages and timeline within one
    request all serve the same generation without leaking across request
    modes. Idle sessions and the rebuild thread itself get ``None`` and
    rebuild synchronously — first-read semantics are unchanged outside the
    live-session stale window.
    """

    cache_key = _ledger_projection_cache_key(session_id)
    now = time.perf_counter()
    with _LEDGER_PROJECTION_CACHE_LOCK:
        entry = _LEDGER_PROJECTION_CACHE.get(cache_key)
        if entry is not None and tuple(entry.get("signature") or ()) == tuple(signature):
            entry["last_access"] = now
            return entry
    if lightweight_read is None:
        lightweight_read = bool(_LEDGER_PROJECTION_LIGHTWEIGHT_READ.get())
    return _ledger_projection_stale_serve_entry(
        session_id,
        signature,
        cache_key,
        now,
        lightweight_read=lightweight_read,
    )


def _ledger_projection_stale_serve_entry(
    session_id: str,
    signature: tuple[Any, ...],
    cache_key: str,
    now: float,
    *,
    lightweight_read: bool = False,
) -> dict[str, Any] | None:
    """Decide stale-serve vs synchronous rebuild for one signature miss."""

    if _in_projection_rebuild_thread():
        return None
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return None
    try:
        session_running = bool(_service()._is_session_running(normalized_session_id))
    except Exception:  # noqa: BLE001 - the cache must never break a detail read
        session_running = False
    if not session_running:
        return None
    decision_key = (cache_key, bool(lightweight_read))
    with _SWR_REBUILD_LOCK:
        rebuild_in_flight = cache_key in _SWR_REBUILD_IN_FLIGHT
    with _LEDGER_PROJECTION_CACHE_LOCK:
        entry = _LEDGER_PROJECTION_CACHE.get(cache_key)
        has_snapshot = entry is not None and entry.get("messages") is not None
        recorded = _LEDGER_PROJECTION_SWR_DECISIONS.get(decision_key)
        decision_fresh = (
            recorded is not None
            and tuple(recorded[0] or ()) == tuple(signature)
            and now - float(recorded[2] or 0.0) <= _LEDGER_PROJECTION_STALE_SERVE_SECONDS
        )
        if decision_fresh:
            serve_stale = bool(recorded[1]) and has_snapshot
        else:
            age_ok = has_snapshot and (
                now - float((entry or {}).get("built_at") or 0.0)
                <= _LEDGER_PROJECTION_STALE_SERVE_SECONDS
            )
            # While a rebuild is queued/running, keep serving stale even past
            # the window: with several sessions serialized on one worker the
            # queue wait alone can exceed the window, and falling back to a
            # synchronous rebuild per poll would bring the storm back. A
            # running lightweight readback also accepts an expired snapshot so
            # the user-facing poll never turns into a full replay; the miss
            # still queues one rebuild and cold reads still build synchronously.
            serve_stale = has_snapshot and (
                age_ok or rebuild_in_flight or lightweight_read
            )
            _LEDGER_PROJECTION_SWR_DECISIONS[decision_key] = (
                tuple(signature),
                serve_stale,
                now,
            )
            expired = [
                key
                for key, verdict in _LEDGER_PROJECTION_SWR_DECISIONS.items()
                if now - float(verdict[2] or 0.0) > _LEDGER_PROJECTION_STALE_SERVE_SECONDS * 4
            ]
            for key in expired:
                _LEDGER_PROJECTION_SWR_DECISIONS.pop(key, None)
        if serve_stale and entry is not None:
            entry["last_access"] = now
    if serve_stale and not rebuild_in_flight:
        _schedule_ledger_projection_rebuild(normalized_session_id)
    return entry if serve_stale else None


def _schedule_ledger_projection_rebuild(session_id: str) -> None:
    """Queue exactly one shared-executor rebuild per session (single flight)."""

    cache_key = _ledger_projection_cache_key(session_id)
    with _SWR_REBUILD_LOCK:
        if cache_key in _SWR_REBUILD_IN_FLIGHT:
            return
        _SWR_REBUILD_IN_FLIGHT.add(cache_key)
    try:
        _SWR_REBUILD_EXECUTOR.submit(_run_ledger_projection_rebuild, session_id, cache_key)
    except Exception as exc:  # noqa: BLE001 - polling continues without SWR
        with _SWR_REBUILD_LOCK:
            _SWR_REBUILD_IN_FLIGHT.discard(cache_key)
        logger.warning(
            "Session detail projection rebuild scheduling failed for %s: %s",
            session_id,
            type(exc).__name__,
        )


def _run_ledger_projection_rebuild(session_id: str, cache_key: str) -> None:
    """Rebuild the full projection bundle for the session's current signature.

    Runs on the single rebuild worker; its reads bypass stale-serve via the
    thread-local flag so every field is rebuilt against the signature live at
    execution time (an append between scheduling and execution simply
    produces the newer snapshot).
    """

    _SWR_REBUILD_STATE.rebuilding = True
    try:
        s = _service()
        # One signature for the whole bundle: all three stores must land on the
        # same snapshot skeleton (fill semantics, no replace). Each step
        # re-capturing its own signature would let an append mid-rebuild wipe
        # the previous step's fields and leave a one-field entry that misses
        # again on the next read. An append during execution just means the
        # bundle lands one generation behind; the next read misses, SWR serves
        # the fresh-enough snapshot and queues one more rebuild — self-healing.
        signature = s._session_conversation_events_signature(session_id)
        raw_messages = s._ledger_visible_messages_for_session(
            session_id,
            signature=signature,
        )
        try:
            s._assistant_timeline_events_by_turn(session_id, signature=signature)
        except Exception as exc:  # noqa: BLE001 - one field never blocks the others
            logger.warning(
                "Session detail timeline rebuild failed for %s: %s",
                session_id,
                type(exc).__name__,
            )
        _rebuild_stat_messages_snapshot(session_id, raw_messages, signature=signature)
    except Exception as exc:  # noqa: BLE001 - background refresh never raises
        logger.warning(
            "Session detail projection rebuild failed for %s: %s",
            session_id,
            type(exc).__name__,
        )
    finally:
        _SWR_REBUILD_STATE.rebuilding = False
        with _SWR_REBUILD_LOCK:
            _SWR_REBUILD_IN_FLIGHT.discard(cache_key)


def _rebuild_stat_messages_snapshot(
    session_id: str,
    raw_messages: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    signature: tuple[Any, ...] | None = None,
) -> None:
    """Rebuild the full-ledger stat projection (window builder parity)."""

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return
    if signature is None:
        signature = s._session_conversation_events_signature(normalized_session_id)
    stat_messages = s._normalize_messages(
        normalized_session_id,
        list(raw_messages or []),
        transcript_scope="none",
        include_timeline=False,
        # Metrics still need canonical turn items, filtering and coalescing,
        # but never historical file checkpoints or per-turn work headers.
        include_display_metadata=False,
        statistics_only=True,
        # The turn-item cache key must derive from the bundle-captured
        # signature: a lazy re-read here could capture a newer generation
        # than the snapshot skeleton and split the rebuild across two keys.
        journal_projection=_SessionJournalProjection(
            normalized_session_id,
            entry_signature=signature,
        ),
    )
    _store_ledger_projection_cache_entry(
        normalized_session_id,
        signature,
        stat_messages=tuple(stat_messages),
    )


_PROJECTION_CACHE_METADATA_KEYS = frozenset(
    {
        "signature",
        "active_leaf_id",
        "active_branch_id",
        "built_at",
        "last_access",
    }
)


def _ledger_projection_cache_entry_weight(entry: Any) -> int:
    if not isinstance(entry, dict):
        return ENTRY_BASE_BYTES
    stored = entry.get("_weight")
    if isinstance(stored, (int, float)) and stored >= 0:
        return int(stored)
    total = ENTRY_BASE_BYTES
    for key, value in entry.items():
        if key in _PROJECTION_CACHE_METADATA_KEYS or str(key).startswith("_"):
            continue
        total += estimate_serialized_bytes(value)
    return total


def _ledger_projection_cache_entry_recency(entry: Any) -> float:
    if isinstance(entry, dict):
        return float(entry.get("last_access") or 0.0)
    return 0.0


def _store_ledger_projection_cache_entry(
    session_id: str,
    signature: tuple[Any, ...],
    **fields: Any,
) -> None:
    """Fill one projection snapshot under the signature captured at read time.

    The (unlocked) rebuild can overlap a journal append; a stored entry whose
    signature no longer matches simply misses on the next read and rebuilds,
    so correctness never depends on the rebuilt result still being current.
    A fill for a different signature replaces the stored snapshot wholesale:
    the freshly built projection becomes the session's latest snapshot (and
    the stale-serve candidate for the next append). Dropping the fill instead
    would pin the session to its first snapshot and turn every later read
    into a permanent miss.

    Total estimated payload bytes are capped in addition to the entry-count
    LRU gate; a single snapshot larger than the whole budget is not cached.
    """

    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return
    cache_key = _ledger_projection_cache_key(normalized_session_id)
    with _LEDGER_PROJECTION_CACHE_LOCK:
        entry = _LEDGER_PROJECTION_CACHE.get(cache_key)
        if entry is None or tuple(entry.get("signature") or ()) != tuple(signature):
            entry = {
                "signature": tuple(signature),
                "messages": None,
                "active_leaf_id": "",
                "active_branch_id": "",
                "stat_messages": None,
                "built_at": time.perf_counter(),
                "last_access": time.perf_counter(),
                "_field_weights": {},
                "_weight": ENTRY_BASE_BYTES,
            }
        entry.update(fields)
        field_weights = entry.get("_field_weights")
        if not isinstance(field_weights, dict):
            field_weights = {
                key: estimate_serialized_bytes(value)
                for key, value in entry.items()
                if key not in _PROJECTION_CACHE_METADATA_KEYS and not str(key).startswith("_")
            }
            entry["_field_weights"] = field_weights
        for field_name, field_value in fields.items():
            field_weights[field_name] = estimate_serialized_bytes(field_value)
        total_weight = ENTRY_BASE_BYTES + sum(field_weights.values())
        entry["_weight"] = total_weight
        now = time.perf_counter()
        # ``built_at`` is the age anchor for the stale-serve window; every
        # store refreshes it because a store always carries freshly rebuilt
        # data for the entry's signature.
        entry["built_at"] = now
        entry["last_access"] = now
        if total_weight > _LEDGER_PROJECTION_CACHE_MAX_BYTES:
            _LEDGER_PROJECTION_CACHE.pop(cache_key, None)
            return
        _LEDGER_PROJECTION_CACHE[cache_key] = entry
        evict_lru_entries(
            _LEDGER_PROJECTION_CACHE,
            max_entries=_LEDGER_PROJECTION_CACHE_MAX_ENTRIES,
            max_bytes=_LEDGER_PROJECTION_CACHE_MAX_BYTES,
            weight_of=lambda _key, cached: _ledger_projection_cache_entry_weight(cached),
            recency_of=lambda _key, cached: _ledger_projection_cache_entry_recency(cached),
        )


def _service():
    from core.web.services import session_service

    return session_service


@dataclass(frozen=True)
class _SessionListBuildResult:
    """One completed session-index build; shape stays projection-internal."""

    sessions: list[dict[str, Any]]
    conversation_count: int
    agent_count: int
    source: str
    phase_timings: Mapping[str, Any] = field(default_factory=dict)
    summary_projection_ms: int | None = None
    published_signature: tuple[Any, ...] | None = None


# Turn-item projection is the dominant cost of one detail read: every request
# re-folds the whole active journal and re-projects each turn from scratch.
# Reuse the projected pair per turn keyed by the fold result itself rather than
# the journal-wide signature: a plain append leaves terminal turns' active
# slices untouched (cache hit) and only the open turn re-projects. Branch
# rebases change the active slice (or remove the turn from the active path), so
# stale results can never be served. Both sides deep-copy because callers merge
# message metadata into the items.
_TURN_ITEM_CACHE_MAX_ENTRIES = 4096
_TURN_ITEM_CACHE_MAX_BYTES = 128 * 1024 * 1024
_TURN_ITEM_CACHE_LOCK = threading.Lock()
_TurnItemCacheKey = tuple[str, str, str]
_TURN_ITEM_CACHE: dict[_TurnItemCacheKey, tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]] = {}
_TURN_ITEM_CACHE_ORDER: list[_TurnItemCacheKey] = []
_TURN_ITEM_CACHE_WEIGHTS: dict[_TurnItemCacheKey, int] = {}
_TURN_ITEM_CACHE_TOTAL_BYTES = 0


def _turn_item_entry_weight(
    items: list[dict[str, Any]],
    order: dict[str, dict[str, Any]],
) -> int:
    return (
        ENTRY_BASE_BYTES
        + estimate_serialized_bytes(items)
        + estimate_serialized_bytes(order)
    )


def _reset_turn_item_cache_accounting_locked() -> None:
    global _TURN_ITEM_CACHE_TOTAL_BYTES

    known = set(_TURN_ITEM_CACHE)
    for key in [key for key in _TURN_ITEM_CACHE_WEIGHTS if key not in known]:
        _TURN_ITEM_CACHE_WEIGHTS.pop(key, None)
    if len(_TURN_ITEM_CACHE_WEIGHTS) != len(_TURN_ITEM_CACHE):
        for key, entry in _TURN_ITEM_CACHE.items():
            if key not in _TURN_ITEM_CACHE_WEIGHTS:
                items, order = entry
                _TURN_ITEM_CACHE_WEIGHTS[key] = _turn_item_entry_weight(items, order)
    _TURN_ITEM_CACHE_ORDER[:] = [key for key in _TURN_ITEM_CACHE_ORDER if key in known]
    ordered = set(_TURN_ITEM_CACHE_ORDER)
    for key in _TURN_ITEM_CACHE:
        if key not in ordered:
            _TURN_ITEM_CACHE_ORDER.append(key)
    _TURN_ITEM_CACHE_TOTAL_BYTES = sum(_TURN_ITEM_CACHE_WEIGHTS.values())


def _turn_item_cache_get(
    key: _TurnItemCacheKey,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]] | None:
    with _TURN_ITEM_CACHE_LOCK:
        entry = _TURN_ITEM_CACHE.get(key)
        if entry is None:
            return None
        try:
            _TURN_ITEM_CACHE_ORDER.remove(key)
        except ValueError:
            pass
        _TURN_ITEM_CACHE_ORDER.append(key)
        items, order = entry
    # Deep copies happen outside the global lock so one large response cannot
    # stall another session's turn-item lookup.
    return _clone_projection_value(items), _clone_projection_value(order)


def _turn_item_cache_put(
    key: _TurnItemCacheKey,
    items: list[dict[str, Any]],
    order: dict[str, dict[str, Any]],
) -> None:
    global _TURN_ITEM_CACHE_TOTAL_BYTES

    weight = _turn_item_entry_weight(items, order)
    if weight > _TURN_ITEM_CACHE_MAX_BYTES:
        # Graceful skip: do not store an entry larger than the whole budget.
        with _TURN_ITEM_CACHE_LOCK:
            if (
                len(_TURN_ITEM_CACHE_WEIGHTS) != len(_TURN_ITEM_CACHE)
                or len(_TURN_ITEM_CACHE_ORDER) != len(_TURN_ITEM_CACHE)
            ):
                _reset_turn_item_cache_accounting_locked()
            removed = _TURN_ITEM_CACHE.pop(key, None)
            removed_weight = _TURN_ITEM_CACHE_WEIGHTS.pop(key, 0)
            if removed is not None:
                _TURN_ITEM_CACHE_TOTAL_BYTES -= removed_weight
            try:
                _TURN_ITEM_CACHE_ORDER.remove(key)
            except ValueError:
                pass
        return
    snapshot_items = _clone_projection_value(items)
    snapshot_order = _clone_projection_value(order)
    with _TURN_ITEM_CACHE_LOCK:
        if (
            len(_TURN_ITEM_CACHE_WEIGHTS) != len(_TURN_ITEM_CACHE)
            or len(_TURN_ITEM_CACHE_ORDER) != len(_TURN_ITEM_CACHE)
        ):
            _reset_turn_item_cache_accounting_locked()
        previous_weight = _TURN_ITEM_CACHE_WEIGHTS.get(key, 0)
        if key in _TURN_ITEM_CACHE:
            try:
                _TURN_ITEM_CACHE_ORDER.remove(key)
            except ValueError:
                pass
            _TURN_ITEM_CACHE_TOTAL_BYTES -= previous_weight
        _TURN_ITEM_CACHE_ORDER.append(key)
        _TURN_ITEM_CACHE[key] = (snapshot_items, snapshot_order)
        _TURN_ITEM_CACHE_WEIGHTS[key] = weight
        _TURN_ITEM_CACHE_TOTAL_BYTES += weight
        while _TURN_ITEM_CACHE_ORDER and (
            len(_TURN_ITEM_CACHE_ORDER) > _TURN_ITEM_CACHE_MAX_ENTRIES
            or _TURN_ITEM_CACHE_TOTAL_BYTES > _TURN_ITEM_CACHE_MAX_BYTES
        ):
            victim = _TURN_ITEM_CACHE_ORDER.pop(0)
            removed = _TURN_ITEM_CACHE.pop(victim, None)
            if removed is not None:
                _TURN_ITEM_CACHE_TOTAL_BYTES -= _TURN_ITEM_CACHE_WEIGHTS.pop(victim, 0)


def _clear_turn_item_cache() -> None:
    global _TURN_ITEM_CACHE_TOTAL_BYTES

    with _TURN_ITEM_CACHE_LOCK:
        _TURN_ITEM_CACHE.clear()
        _TURN_ITEM_CACHE_ORDER.clear()
        _TURN_ITEM_CACHE_WEIGHTS.clear()
        _TURN_ITEM_CACHE_TOTAL_BYTES = 0


def _clone_projection_value(value: Any) -> Any:
    """Deep-copy JSON-like projection values without deepcopy dispatch overhead.

    Turn items and provenance maps are plain dict/list/scalar trees. A direct
    recursive copy keeps the caller/cache isolation contract while avoiding
    ``copy.deepcopy``'s memo and arbitrary-type machinery; unexpected types
    fall back to ``deepcopy`` so the helper stays behavior-compatible.
    """

    value_type = type(value)
    if value_type is dict:
        return {key: _clone_projection_value(item) for key, item in value.items()}
    if value_type is list:
        return [_clone_projection_value(item) for item in value]
    if value_type is tuple:
        return tuple(_clone_projection_value(item) for item in value)
    if value_type is str or value_type is int or value_type is float or value_type is bool or value is None:
        return value
    return deepcopy(value)


def _canonical_fingerprint_value(value: Any) -> Any:
    """Order-insensitive, JSON-like freeze for content fingerprints."""

    if isinstance(value, dict):
        try:
            items = sorted(value.items(), key=lambda item: str(item[0]))
        except (TypeError, ValueError):
            items = list(value.items())
        return tuple(
            (key, _canonical_fingerprint_value(item))
            for key, item in items
        )
    if isinstance(value, (list, tuple)):
        return tuple(_canonical_fingerprint_value(item) for item in value)
    return value


def _turn_item_event_fingerprint(event: Any) -> bytes:
    """Content fingerprint for one active slice event.

    The fingerprint only feeds an in-process cache key. ``pickle`` encodes the
    same canonical field set as the previous sorted-JSON record faster while
    remaining content-complete: any field or payload change produces different
    bytes and therefore a cache miss, and dict key order stays insignificant.
    """

    raw_payload = getattr(event, "payload", None) or {}
    record_head = (
        getattr(event, "schema_version", ""),
        str(getattr(event, "event_id", "") or ""),
        str(getattr(event, "session_id", "") or ""),
        str(getattr(event, "turn_id", "") or ""),
        getattr(event, "sequence", 0),
        str(getattr(event, "event_type", "") or ""),
        str(getattr(event, "status", "") or ""),
        str(getattr(event, "timestamp", "") or ""),
        str(getattr(event, "source", "") or ""),
    )
    record_tail = (
        str(getattr(event, "parent_event_id", "") or ""),
        bool(getattr(event, "visible_in_model", True)),
        str(getattr(event, "projection_kind", "") or ""),
        str(getattr(event, "provider_role", "") or ""),
        str(getattr(event, "tool_call_id", "") or ""),
        str(getattr(event, "correlation_id", "") or ""),
        str(getattr(event, "source_kind", "") or ""),
    )
    try:
        payload = _canonical_fingerprint_value(raw_payload)
        return pickle.dumps(record_head + (payload,) + record_tail, protocol=5)
    except (TypeError, ValueError, pickle.PicklingError, RecursionError):
        return repr(record_head + (raw_payload,) + record_tail).encode("utf-8", "surrogatepass")


@dataclass
class _SessionJournalProjection:
    """One read's derived active paths; never retained across detail requests.

    ``entry_signature`` lets a rebuild-bundle caller hand down the signature
    captured once at bundle entry; ``for_turn`` keeps the shared namespace for
    cacheability checks while the turn-item cache key itself is derived from
    the active event slice (safe across plain appends and branch rebases).
    Standalone reads leave it ``None`` and capture the live signature once,
    lazily, exactly as before.
    """

    session_id: str
    entry_signature: tuple[Any, ...] | None = None
    _items_events_by_turn: dict[str, list[Any]] | None = field(default=None, init=False)
    _order_events_by_turn: dict[str, list[Any]] = field(default_factory=dict, init=False)
    _signature: tuple[Any, ...] | None = field(default=None, init=False)
    _order_slices_differ: bool = field(default=False, init=False)

    def _ensure_active_slices(self, session_id: str) -> None:
        if self._items_events_by_turn is not None:
            return
        from core.chat.turn_journal import fold_active_events
        from .turn_steer import _sequence

        events = _service()._load_session_conversation_events_cached(str(session_id or "").strip())
        # Journal files are appended in sequence order; skip the O(n log n)
        # tuple-key sort when the loaded stream is already ordered.
        ordered = True
        previous = None
        for event in events:
            if previous is not None and (
                event.sequence < previous.sequence
                or (
                    event.sequence == previous.sequence
                    and str(event.event_id or "") < str(previous.event_id or "")
                )
            ):
                ordered = False
                break
            previous = event
        items_order = (
            list(events)
            if ordered
            else sorted(events, key=lambda event: (event.sequence, event.event_id))
        )
        active_items = fold_active_events(items_order)
        # Legacy entry points differ only on tied sequence values. Preserve
        # stable provenance order rather than silently changing old logs.
        order_order = (
            items_order if len({event.sequence for event in events}) == len(events)
            else sorted(events, key=lambda event: _sequence(getattr(event, "sequence", 0)))
        )
        active_order = active_items if all(
            left is right for left, right in zip(items_order, order_order)
        ) else fold_active_events(order_order)
        self._items_events_by_turn = {}
        for event in active_items:
            self._items_events_by_turn.setdefault(event.turn_id, []).append(event)
        self._order_events_by_turn = {}
        for event in active_order:
            self._order_events_by_turn.setdefault(str(event.turn_id or "").strip(), []).append(event)
        self._order_slices_differ = active_items is not active_order

    def _active_slice_digest(
        self,
        session_id: str,
        turn_id: str,
        items_events: list[Any],
        order_events: list[Any],
    ) -> str:
        hasher = hashlib.blake2b(digest_size=16)
        namespace = str(self._signature[0] if self._signature else "")
        hasher.update(namespace.encode("utf-8", "surrogatepass"))
        hasher.update(b"\x00")
        hasher.update(str(session_id).encode("utf-8", "surrogatepass"))
        hasher.update(b"\x00")
        hasher.update(str(turn_id).encode("utf-8", "surrogatepass"))
        hasher.update(b"\x00")
        hasher.update(b"items")
        for event in items_events:
            hasher.update(b"\x00")
            hasher.update(_turn_item_event_fingerprint(event))
        if (
            self._order_slices_differ
            or len(order_events) != len(items_events)
            or (not items_events and bool(order_events))
        ):
            hasher.update(b"\x00order")
            for event in order_events:
                hasher.update(b"\x00")
                hasher.update(_turn_item_event_fingerprint(event))
        return hasher.hexdigest()

    def _turn_slices(self, session_id: str, turn_id: str) -> tuple[list[Any], list[Any]]:
        if session_id != self.session_id:
            raise ValueError("Journal projection belongs to a different session")
        self._ensure_active_slices(session_id)
        items_events = self._items_events_by_turn.get(turn_id, [])
        order_events = self._order_events_by_turn.get(turn_id, [])
        return items_events, order_events

    def for_turn_statistics(
        self,
        session_id: str,
        turn_id: str,
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        """Project one turn's raw journal items without the shared turn cache.

        Statistics snapshots only need the canonical source items for one pass;
        caching/fingerprinting every historical turn would outlive the request
        with full-fidelity payloads the stats projection never keeps. The shared
        active-slice fold is still reused, so branch analysis stays single-pass.
        """

        items_events, order_events = self._turn_slices(session_id, turn_id)
        if not items_events and not order_events:
            return [], {}
        from core.chat.turn_journal import _session_turn_items_from_active_events
        from .turn_steer import _display_item_order_provenance_from_active_events

        return (
            _session_turn_items_from_active_events(items_events, turn_id=turn_id),
            _display_item_order_provenance_from_active_events(order_events, turn_id),
        )

    def for_turn(self, session_id: str, turn_id: str) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        if session_id != self.session_id:
            raise ValueError("Journal projection belongs to a different session")
        if self._signature is None:
            if self.entry_signature is not None:
                self._signature = tuple(self.entry_signature)
            else:
                self._signature = tuple(_service()._session_conversation_events_signature(session_id))
        # An empty journal path means the signature carries no identity at all:
        # caching on it would let one projection answer another session read.
        cacheable = bool(self._signature[0])
        items_events, order_events = self._turn_slices(session_id, turn_id)
        active = bool(items_events or order_events)
        cache_key: _TurnItemCacheKey | None = None
        # Inactive turns (cut off by a branch rebase or never present in this
        # active path) never consult the cache: their projection is empty and
        # an old entry for the same session/turn must not answer for them.
        if cacheable and active:
            cache_key = (
                session_id,
                turn_id,
                self._active_slice_digest(session_id, turn_id, items_events, order_events),
            )
            cached = _turn_item_cache_get(cache_key)
            if cached is not None:
                return cached
        items, order = self._project_turn_slices(items_events, order_events, turn_id)
        if cache_key is not None:
            _turn_item_cache_put(cache_key, items, order)
        return items, order

    def _project_turn_slices(
        self,
        items_events: list[Any],
        order_events: list[Any],
        turn_id: str,
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        from core.chat.turn_journal import _session_turn_items_from_active_events
        from .turn_steer import _display_item_order_provenance_from_active_events

        items = _session_turn_items_from_active_events(items_events, turn_id=turn_id)
        # Retain event slices only, never message-owned projected dictionaries.
        # The canonical projector creates scalar fields afresh; detach its two
        # nested payload fields from the shared journal event objects as well.
        for item in items:
            for key in ("metadata", "diagnosticSummary"):
                if key in item:
                    item[key] = _clone_projection_value(item[key])
        return items, _display_item_order_provenance_from_active_events(
            order_events, turn_id,
        )

    def _project_turn(self, session_id: str, turn_id: str) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        self._ensure_active_slices(session_id)
        return self._project_turn_slices(
            self._items_events_by_turn.get(turn_id, []),
            self._order_events_by_turn.get(turn_id, []),
            turn_id,
        )


@snapshot_formal_workspace_paths()
def list_sessions(
    *,
    include_hidden_internal: bool = False,
    repair_collisions: bool = True,
) -> list[dict]:
    """Return summarized sessions sourced from persisted chat state."""
    s = _service()

    started_at = s._perf_counter()
    from . import directory_runtime

    if directory_runtime.wait_for_directory_startup(
        timeout=directory_runtime.LIST_QUERY_STARTUP_WAIT_SECONDS,
    ) == "starting":
        return []
    s._sync_agent_directory_project_root()
    signature = (s._session_list_source_signature(), bool(include_hidden_internal))
    if repair_collisions and s._repair_agent_direct_session_collisions():
        signature = (s._session_list_source_signature(), bool(include_hidden_internal))
    cached, should_build, waited_for_inflight = s._begin_session_list_cache_build(
        now=started_at,
        signature=signature,
        allow_stale_matching_signature=True,
    )
    if cached is not None:
        sessions, cache_age_ms, conversation_count, agent_count = cached
        s._record_session_list_loaded_event(
            session_count=len(sessions),
            conversation_count=conversation_count,
            agent_count=agent_count,
            elapsed_ms=s._elapsed_ms(started_at),
            cache_hit=True,
            cache_age_ms=cache_age_ms,
            cache_ttl_ms=int(round(s._SESSION_LIST_CACHE_TTL_SECONDS * 1000)),
            waited_for_inflight=waited_for_inflight,
            source="exact_cache",
        )
        return sessions

    stale = s._get_last_good_session_list_snapshot(now=started_at, signature=signature)
    if stale is not None:
        # Serve-and-refresh: a signature miss must never re-enter the heavy
        # (multi-second to multi-minute) projection on the request thread.
        stale_sessions, stale_age_ms, stale_conversation_count, stale_agent_count = stale
        s._finish_session_list_cache_build(signature=signature, started_at=started_at)
        refresh_token = s._reserve_session_list_refresh(now=started_at, signature=signature)
        if refresh_token is not None:
            _start_session_list_cache_refresh(
                signature=signature,
                include_hidden_internal=bool(include_hidden_internal),
                refresh_token=refresh_token,
            )
        s._record_session_list_loaded_event(
            session_count=len(stale_sessions),
            conversation_count=stale_conversation_count,
            agent_count=stale_agent_count,
            elapsed_ms=s._elapsed_ms(started_at),
            cache_hit=False,
            cache_age_ms=stale_age_ms,
            cache_ttl_ms=int(round(s._SESSION_LIST_CACHE_TTL_SECONDS * 1000)),
            waited_for_inflight=waited_for_inflight,
            source="stale_last_good",
            stale_serve=True,
            refresh_scheduled=refresh_token is not None,
        )
        return stale_sessions

    if not should_build:
        return []

    try:
        result = _build_session_list_data(
            s,
            include_hidden_internal=bool(include_hidden_internal),
        )
        s._finish_session_list_cache_build(
            signature=signature,
            sessions=result.sessions,
            started_at=started_at,
            conversation_count=result.conversation_count,
            agent_count=result.agent_count,
        )
        if result.published_signature is not None and result.published_signature != signature:
            # A standalone SQLite compatibility read may create/retire its WAL
            # after the initial signature was captured. Keep the original key
            # for waiters already sharing this build, and also publish under
            # the post-read key for the immediately following request.
            s._set_session_list_cache(
                result.sessions,
                now=started_at,
                signature=result.published_signature,
                conversation_count=result.conversation_count,
                agent_count=result.agent_count,
            )
        s._record_session_list_loaded_event(
            session_count=len(result.sessions),
            conversation_count=result.conversation_count,
            agent_count=result.agent_count,
            elapsed_ms=s._elapsed_ms(started_at),
            cache_hit=False,
            cache_age_ms=0,
            cache_ttl_ms=int(round(s._SESSION_LIST_CACHE_TTL_SECONDS * 1000)),
            waited_for_inflight=waited_for_inflight,
            source=result.source,
            chat_state_wait_ms=result.phase_timings.get("chatStateWaitMs"),
            chat_state_read_ms=result.phase_timings.get("chatStateReadMs"),
            conversation_normalize_ms=result.phase_timings.get("conversationNormalizeMs"),
            summary_projection_ms=result.summary_projection_ms,
            ledger_tail_ms=result.phase_timings.get("ledgerTailMs"),
            agent_inbox_ms=result.phase_timings.get("agentInboxMs"),
            agent_directory_ms=result.phase_timings.get("agentDirectoryMs"),
        )
        return result.sessions
    except Exception:
        s._finish_session_list_cache_build(signature=signature, started_at=started_at)
        raise


def _start_session_list_cache_refresh(
    *,
    signature: tuple[Any, ...],
    include_hidden_internal: bool,
    refresh_token: float,
) -> None:
    """Run the serve-and-refresh rebuild off the request thread."""

    thread = threading.Thread(
        target=_run_session_list_cache_refresh,
        kwargs={
            "signature": signature,
            "include_hidden_internal": include_hidden_internal,
            "refresh_token": refresh_token,
        },
        name="session-list-cache-refresh",
        daemon=True,
    )
    thread.start()


def _run_session_list_cache_refresh(
    *,
    signature: tuple[Any, ...],
    include_hidden_internal: bool,
    refresh_token: float,
) -> None:
    s = _service()
    try:
        result = _build_session_list_data(
            s,
            include_hidden_internal=include_hidden_internal,
        )
        published_at = s._perf_counter()
        s._set_session_list_cache(
            result.sessions,
            now=published_at,
            signature=signature,
            conversation_count=result.conversation_count,
            agent_count=result.agent_count,
        )
        if result.published_signature is not None and result.published_signature != signature:
            s._set_session_list_cache(
                result.sessions,
                now=published_at,
                signature=result.published_signature,
                conversation_count=result.conversation_count,
                agent_count=result.agent_count,
            )
        s._record_session_list_loaded_event(
            session_count=len(result.sessions),
            conversation_count=result.conversation_count,
            agent_count=result.agent_count,
            elapsed_ms=s._elapsed_ms(refresh_token),
            cache_hit=False,
            cache_age_ms=0,
            cache_ttl_ms=int(round(s._SESSION_LIST_CACHE_TTL_SECONDS * 1000)),
            source=f"background_refresh:{result.source}",
            refresh_scheduled=False,
        )
    except Exception as exc:  # noqa: BLE001 - a failed refresh only delays freshness
        logger.warning(
            "Session list background refresh failed (%s).",
            type(exc).__name__,
        )
    finally:
        s._release_session_list_refresh(started_at=refresh_token, signature=signature)


def _build_session_list_data(
    s: Any,
    *,
    include_hidden_internal: bool,
) -> _SessionListBuildResult:
    """Build one session-index snapshot from the directory store or projection."""

    from . import directory_bridge
    from . import read_health

    directory_sessions = None
    try:
        directory_sessions = directory_bridge.list_session_summaries(
            include_hidden=include_hidden_internal,
        )
    except Exception as exc:
        # A raising directory read must not disappear into the legacy rebuild:
        # that silent fallback is the slow path this module exists to avoid.
        directory_sessions = None
        read_health.note_session_read_degraded(
            source="session list build",
            error_type=type(exc).__name__,
        )
    if directory_sessions is not None:
        return _SessionListBuildResult(
            sessions=directory_sessions,
            conversation_count=len(directory_sessions),
            agent_count=0,
            source="directory_store",
        )

    agent_directory_started_at = s._perf_counter()
    agent_by_id = s._agent_lookup_for_conversations()
    hidden_team_member_agent_ids = s._agent_directory_stub_hidden_team_member_ids()
    load_phase_timings: dict[str, int] = {
        "agentDirectoryMs": s._elapsed_ms(agent_directory_started_at),
    }
    _, conversations = s._load_conversations(
        repair=False,
        agent_by_id=agent_by_id,
        hidden_team_member_agent_ids=hidden_team_member_agent_ids,
        lightweight=True,
        defer_hidden_previews=not include_hidden_internal,
        phase_timings=load_phase_timings,
    )
    summary_projection_started_at = s._perf_counter()
    conversations = s._append_agent_directory_conversations(
        conversations,
        agent_by_id=agent_by_id,
        hidden_team_member_agent_ids=hidden_team_member_agent_ids,
    )
    sessions = []
    hidden_summaries = []
    agent_inbox_pending_count_cache: dict[str, int] = {}
    for item in conversations:
        summary = s._build_session_summary(
            item,
            hydrate_agent=False,
            phase_timings=load_phase_timings,
            agent_inbox_pending_count_cache=agent_inbox_pending_count_cache,
        )
        hidden_internal = not include_hidden_internal and s._empty_direct_agent_session_hidden_from_index(
            item,
            hidden_team_member_agent_ids,
        )
        if include_hidden_internal:
            sessions.append(summary)
        elif s._session_agent_visible_in_indexes(summary) and not hidden_internal:
            sessions.append(summary)
        else:
            hidden_summaries.append(summary)
    s._record_session_agent_missing_index_batch_event(hidden_summaries, source="list_sessions")
    sessions.sort(
        key=lambda item: (
            s._timestamp_sort_key(item.get("updatedAt") or item.get("lastActive") or ""),
            # Same-second timestamps must not depend on input order (view
            # switching reshuffles the source rows). ``id`` is the session id
            # here, same as the directory path's ``id``; reverse=True sorts it
            # DESC, matching the SQL repository (``session_id DESC``) and the
            # directory path so path switches keep the same-second order.
            str(item.get("id") or ""),
        ),
        reverse=True,
    )
    return _SessionListBuildResult(
        sessions=sessions,
        conversation_count=len(conversations),
        agent_count=len(agent_by_id),
        source="legacy_projection",
        phase_timings=load_phase_timings,
        summary_projection_ms=s._elapsed_ms(summary_projection_started_at),
        published_signature=(
            s._session_list_source_signature(),
            bool(include_hidden_internal),
        ),
    )


@snapshot_formal_workspace_paths()
def get_session_detail(
    session_id: str,
    *,
    message_limit: Any = None,
    before_message_index: Any = None,
    transcript_scope: Any = "all",
    include_secondary: Any = True,
    secondary_only: bool = False,
    requester: Any = None,
    read_only: bool = False,
) -> dict | None:
    """Return a session detail payload by persisted conversation id.

    secondary_only=True returns the identity and side lists without a message window.
    include_secondary=False skips expensive side lists (inbox / governance /
    group context / next-state signals) for high-frequency poll while SSE owns
    the live transcript path.

    ``requester`` optionally declares who is reading (candidate read gate).
    ``None`` keeps the operator-channel default; only candidate hypothesis
    child sessions are gated, so normal sessions are unchanged.

    ``read_only`` projects an existing row without session, work-run, or
    directory repair. The Launcher uses it while a new send can be admitted.
    """
    s = _service()
    detail_started_at = time.perf_counter()
    timings: dict[str, int] = {}

    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return None
    include_secondary_lists = not read_only and _coerce_include_secondary(include_secondary)
    window_requested = secondary_only or s._session_detail_window_requested(
        message_limit=message_limit,
        before_message_index=before_message_index,
        transcript_scope=transcript_scope,
    )

    # Exact deep links are allowed to recover a real, non-deleted session
    # workspace.  A missing row must not make the client silently switch to an
    # unrelated active conversation.
    row_read_started_at = time.perf_counter()
    conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
    if conversation is None:
        if read_only:
            return None
        s._ensure_session_conversation_record(
            normalized_session_id,
            source="session.detail",
        )
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
    _accumulate_session_detail_stage_ms(timings, "rowReadMs", row_read_started_at)
    bound_agent_ids = tuple(dict.fromkeys(
        str((conversation or {}).get(key) or "").strip()
        for key in ("agent_id", "agentId")
        if str((conversation or {}).get(key) or "").strip()
    ))
    # A bound detail needs its declared identities and every competing direct
    # binding, not avatar/policy projections for the entire Agent directory.
    # Unbound legacy/recovery reads retain the complete lookup.
    agent_lookup_started_at = time.perf_counter()
    agent_by_id = (
        s._agent_lookup_for_conversations(
            session_id=normalized_session_id,
            agent_ids=bound_agent_ids,
        )
        if bound_agent_ids
        else s._agent_lookup_for_conversations()
    )
    _accumulate_session_detail_stage_ms(timings, "agentLookupMs", agent_lookup_started_at)
    if conversation is None:
        fallback = s._agent_directory_session_stub_for_id(normalized_session_id, agent_by_id=agent_by_id)
        if fallback is None:
            return None
        if secondary_only:
            return _secondary_session_detail(fallback, include_secondary_lists)
        return s._build_session_detail(
            fallback,
            message_limit=message_limit,
            before_message_index=before_message_index,
            transcript_scope=transcript_scope,
            include_secondary=include_secondary_lists,
        )
    from .candidate_read_gate import assert_candidate_session_read

    # Candidate hypothesis read gate: no-op for non-candidate targets and for
    # operator-channel (default) reads; raises before any side effect for a
    # sibling agent read of a candidate child session.
    assert_candidate_session_read(conversation, requester)

    with s._RUNNING_SESSIONS_LOCK:
        active_turn_id = str(s._SESSION_ACTIVE_TURN_IDS.get(normalized_session_id) or "").strip()
        session_running = normalized_session_id in s._RUNNING_SESSION_IDS
    # Light running polls already have the live turn state in memory. Skip the
    # directory write and follow-up persisted-state reload for that path while
    # preserving idle recovery and full-detail behavior.
    light_running_poll = not include_secondary_lists and session_running
    if not read_only:
        reconcile_started_at = time.perf_counter()
        # Hydration only notices the abandoned entry. The restart cause lets
        # startup recovery resume the interrupted turn.
        s._reconcile_stale_session_ledger(
            normalized_session_id,
            active_turn_id=active_turn_id if session_running else "",
            reason="process_restarted",
            trigger="detail_loaded_after_restart",
        )
        if not light_running_poll:
            conversation = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id) or conversation
        _accumulate_session_detail_stage_ms(timings, "reconcileMs", reconcile_started_at)
    # Target normalization can fall back to the ledger projection cache for
    # its preview slice; share the same request mode from here through detail
    # assembly so a lightweight readback never takes a synchronous rebuild on
    # either step.
    lightweight_projection = not include_secondary_lists
    projection_token = _LEDGER_PROJECTION_LIGHTWEIGHT_READ.set(lightweight_projection)
    try:
        target = s._load_conversation_detail_target(
            normalized_session_id,
            payload={"conversations": [conversation]},
            repair=not read_only and not light_running_poll,
            persist_session_row=not read_only,
            agent_by_id=agent_by_id,
            agent_lookup_is_partial=bool(bound_agent_ids),
            lightweight=window_requested,
        )
        if target is not None:
            if include_secondary_lists:
                from . import directory_bridge

                # Sync only after the reload-repair pass so the directory row
                # follows the conversation state that pass produced.
                directory_sync_started_at = time.perf_counter()
                repaired = s.load_session_chat_state(s.PROJECT_ROOT, normalized_session_id)
                directory_bridge.sync_conversation_record(repaired or conversation, touch_recency=False)
                _accumulate_session_detail_stage_ms(timings, "directorySyncMs", directory_sync_started_at)
            projection_started_at = time.perf_counter()
            if secondary_only:
                detail = _secondary_session_detail(target, include_secondary_lists)
            else:
                detail = s._build_session_detail(
                    target,
                    message_limit=message_limit,
                    before_message_index=before_message_index,
                    transcript_scope=transcript_scope,
                    include_secondary=include_secondary_lists,
                    reconcile_work_runs=not read_only,
                )
            _accumulate_session_detail_stage_ms(timings, "projectionMs", projection_started_at)
            _record_session_detail_timing(
                s,
                started_at=detail_started_at,
                timings=timings,
                session_id=normalized_session_id,
                include_secondary=include_secondary_lists,
                session_running=session_running,
                window_requested=window_requested,
            )
            return detail
        return None
    finally:
        _LEDGER_PROJECTION_LIGHTWEIGHT_READ.reset(projection_token)


def _accumulate_session_detail_stage_ms(
    timings: dict[str, int],
    name: str,
    started_at: float,
) -> None:
    timings[name] = timings.get(name, 0) + max(
        0,
        int((time.perf_counter() - started_at) * 1000),
    )


def _record_session_detail_timing(
    s: Any,
    *,
    started_at: float,
    timings: dict[str, int],
    session_id: str = "",
    include_secondary: bool = True,
    session_running: bool = False,
    window_requested: bool = False,
) -> None:
    """Publish one bounded detail-GET timing sample (switch latency probe)."""

    try:
        s.record_runtime_scene_event(
            "conversation",
            "session_lifecycle",
            "conversation.session.detail.timing",
            outcome="succeeded",
            message="Session detail request timing.",
            fields={
                "sessionId": str(session_id or "").strip(),
                "includeSecondary": bool(include_secondary),
                "sessionRunning": bool(session_running),
                "windowRequested": bool(window_requested),
                "stageDurationsMs": dict(timings),
                "totalMs": max(0, int((time.perf_counter() - started_at) * 1000)),
            },
            lifecycle=True,
        )
    except Exception:
        pass


def _coerce_include_secondary(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    if text in {"0", "false", "no", "off"}:
        return False
    if text in {"1", "true", "yes", "on"}:
        return True
    return True


def _coerce_optional_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return None


def get_active_session_detail() -> dict | None:
    """Return the current active conversation detail when available."""
    s = _service()

    active_id = str(s.load_active_conversation_id(s.PROJECT_ROOT) or "").strip()
    if not active_id:
        ids = s.list_session_runtime_ids(s.PROJECT_ROOT)
        active_id = str(ids[0] or "").strip() if ids else ""
    if not active_id:
        return None
    return s.get_session_detail(active_id)


# The ``list_session_runtime_ids()[0]`` fallback only exists to survive a
# missing or broken active-session pointer. Serving an arbitrarily old stored
# session as "active" lies about what the operator is looking at — a session
# untouched for days is a leftover, not the active one — so the fallback row
# must have been updated within this window before it may stand in for the
# pointer. 24h covers the longest realistic "picked up again the next morning"
# gap while still rejecting the multi-day leftovers observed in the field.
ACTIVE_SESSION_SUMMARY_FALLBACK_MAX_AGE_SECONDS = 24 * 60 * 60


def _fallback_session_row_is_fresh(raw_target: dict[str, Any] | None) -> bool:
    """Whether a pointer-less fallback row may still stand in for "active"."""

    if not isinstance(raw_target, dict):
        return False
    updated_at = parse_timestamp_utc(
        raw_target.get("updated_at") or raw_target.get("updatedAt")
    )
    if updated_at is None:
        # No usable timestamp means freshness cannot be proven; never serve an
        # undated row as the active session.
        return False
    age = datetime.now(timezone.utc) - updated_at
    return age <= timedelta(seconds=ACTIVE_SESSION_SUMMARY_FALLBACK_MAX_AGE_SECONDS)


def get_active_session_summary(*, include_runtime_metrics: bool = False) -> dict | None:
    """Return the current active conversation summary for shell-level polling.

    ``include_runtime_metrics`` adds live usage/cache/context projections
    (``runtimeMetrics``) for consumers that must not fall back to the legacy
    CLI-written runtime snapshot when an active session exists.
    """
    s = _service()

    agent_by_id = s._agent_lookup_for_conversations()
    active_id, target = s._load_active_conversation_summary_target(agent_by_id=agent_by_id)
    if target is None:
        fallback_id = str(active_id or "").strip()
        if fallback_id:
            s._ensure_agent_directory_conversation_materialized(
                fallback_id,
                source="session.active_summary",
            )
            active_id, target = s._load_active_conversation_summary_target(agent_by_id=agent_by_id)
        if target is None:
            ids = s.list_session_runtime_ids(s.PROJECT_ROOT)
            fallback_id = str(ids[0] or "").strip() if ids else ""
            raw_target = (
                s.load_session_chat_state(s.PROJECT_ROOT, fallback_id)
                if fallback_id
                else None
            )
            if _fallback_session_row_is_fresh(raw_target):
                target = s._normalize_conversation(
                    raw_target,
                    agent_by_id=agent_by_id,
                    hidden_team_member_agent_ids=s._agent_directory_stub_hidden_team_member_ids(),
                    ensure_workspace=False,
                    lightweight=True,
                )
                active_id = fallback_id
    if target is None:
        return None
    target = s._with_direct_session_agent_for_summary(target, agent_by_id=agent_by_id)
    return s._build_session_summary(
        target,
        hydrate_agent=False,
        include_runtime_metrics=include_runtime_metrics,
    )


def _session_runtime_metrics(
    conversation: dict[str, Any],
    messages: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Live usage/cache/context projections for one session conversation."""

    s = _service()
    usage_messages = list(messages or [])
    context_usage = s._build_session_context_usage(conversation, usage_messages)
    llm_usage = s._session_last_llm_usage(usage_messages)
    stored_last_cache_composition = s._normalize_session_cache_composition(
        conversation.get("lastCacheComposition") or conversation.get("last_cache_composition")
    )
    if (
        llm_usage is None
        and stored_last_cache_composition is not None
        and str(stored_last_cache_composition.get("source") or "").strip() == "not_called"
    ):
        llm_usage = s._normalize_turn_llm_usage(
            {
                "source": "not_called",
                "recordedAt": str(stored_last_cache_composition.get("updatedAt") or "").strip(),
            }
        )
    cache_usage = s._build_session_cache_usage(llm_usage, usage_messages)
    live_context_composition = s._current_session_live_context_composition(conversation["id"])
    last_context_composition = live_context_composition or s._normalize_session_context_composition(
        conversation.get("lastContextComposition") or conversation.get("last_context_composition")
    )
    last_cache_composition = (
        s._build_session_cache_composition(
            str(live_context_composition.get("turnId") or "").strip(),
            llm_usage,
            context_composition=last_context_composition,
            average_cache=cache_usage,
        )
        if live_context_composition is not None
        else s._session_last_cache_composition(
            conversation,
            llm_usage=llm_usage,
            context_composition=last_context_composition,
            average_cache=cache_usage,
            normalized_last_cache_composition=stored_last_cache_composition,
        )
    )
    return {
        "contextUsage": context_usage,
        "cacheUsage": cache_usage,
        "llmUsage": llm_usage,
        "lastContextComposition": last_context_composition,
        "lastCacheComposition": last_cache_composition,
    }


def _session_workspace_root_value(workspace_path: Any) -> str:
    """Absolute workspace root for workspace-file links; "" when nothing to resolve.

    ``workspacePath`` stays the relative ``workspace/sessions/<token>`` contract
    for existing consumers, but the desktop bridge's openPath only accepts
    absolute paths. Resolve relative roots against PROJECT_ROOT; absolute roots
    pass through with native separators. Empty input keeps the field omitted.
    """
    value = str(workspace_path or "").strip()
    if not value:
        return ""
    try:
        candidate = Path(value)
        if not candidate.is_absolute():
            candidate = Path(_service().PROJECT_ROOT) / candidate
        return str(candidate)
    except (TypeError, ValueError, OSError):
        return ""


def _secondary_session_detail(target: dict[str, Any], enabled: bool) -> dict[str, Any]:
    # Resolve the same agent identity as full detail, without replaying messages.
    s = _service()
    summary = s._build_session_summary(target, reconcile_work_runs=False)
    agent_id = summary["agentId"] if s._session_agent_is_available(summary) else ""
    return {"id": target["id"], **_secondary_lists(target["id"], agent_id, enabled)}


def _secondary_lists(session_id: str, available_agent_id: str, enabled: bool) -> dict[str, Any]:
    s = _service()
    agent_inbox_messages = (
        s.list_agent_inbox_messages_for_agent(available_agent_id, limit=8, status="pending")
        if available_agent_id and enabled
        else []
    )
    return {
        "secondaryHydrated": enabled,
        "nextStateSignals": (
            s._recent_chat_next_state_signal_summaries(session_id, limit=5)
            if enabled
            else []
        ),
        "groupContextEvents": s.list_group_context_events_for_agent(available_agent_id, limit=8)
        if available_agent_id and enabled
        else [],
        "agentInboxMessages": agent_inbox_messages,
        "pendingToolGovernanceRequests": s._pending_tool_governance_requests_for_session(available_agent_id)
        if available_agent_id and enabled
        else [],
    }


def _build_session_detail(
    conversation: dict[str, Any],
    *,
    message_limit: Any = None,
    before_message_index: Any = None,
    transcript_scope: Any = "all",
    include_secondary: bool = True,
    reconcile_work_runs: bool = True,
) -> dict[str, Any]:
    s = _service()
    # The summary and transcript projection below share one request-scoped
    # mode: include_secondary=False is the high-frequency lightweight detail
    # readback path, allowed to serve an expired snapshot while the single
    # background rebuild catches up. Heavy reads stay on exact rebuild rules.
    token = _LEDGER_PROJECTION_LIGHTWEIGHT_READ.set(not bool(include_secondary))
    try:
        summary = s._build_session_summary(conversation, reconcile_work_runs=reconcile_work_runs)
        return s._build_session_detail_from_summary(
            conversation,
            summary,
            hydrate_agent=True,
            message_limit=message_limit,
            before_message_index=before_message_index,
            transcript_scope=transcript_scope,
            include_secondary=include_secondary,
            reconcile_work_runs=reconcile_work_runs,
        )
    finally:
        _LEDGER_PROJECTION_LIGHTWEIGHT_READ.reset(token)


_PENDING_RECEIPT_PROJECTION_LIMIT = 5
_PENDING_RECEIPT_BODY_LIMIT = 400


def _pending_receipt_projection_messages(inbox_messages: Any) -> list[dict[str, Any]]:
    """Project pending dispatch receipts as read-only tail messages.

    Only covers the window where a receipt already arrived but the personal
    assistant patrol has not woken to digest it yet. The projection is read
    time only: nothing is written to the journal, nothing enters the model
    context, and the rows disappear once the receipt is consumed. The web
    client already renders ``metadata.kind == "agent_inbox_message"`` rows.
    """

    if not isinstance(inbox_messages, list):
        return []
    projected: list[dict[str, Any]] = []
    for row in inbox_messages:
        if not isinstance(row, dict):
            continue
        message_id = str(row.get("messageId") or row.get("eventId") or "").strip()
        if not message_id:
            continue
        body = str(row.get("content") or row.get("summary") or "").strip()
        if not body:
            continue
        if len(body) > _PENDING_RECEIPT_BODY_LIMIT:
            body = f"{body[: _PENDING_RECEIPT_BODY_LIMIT - 1]}…"
        source = str(row.get("sourceAgentName") or row.get("sourceAgentId") or "").strip()
        prefix = "[Agent 私信"
        if source:
            prefix += f"·{source}"
        prefix += "·待处理] "
        projected.append(
            {
                "id": f"pending-receipt:{message_id}",
                "role": "assistant",
                "content": prefix + body,
                "createdAt": str(row.get("createdAt") or "").strip(),
                "turnId": "",
                "metadata": {
                    "kind": "agent_inbox_message",
                    "pendingReceipt": True,
                    "messageId": message_id,
                    # The web client prefers ``metadata.summary`` and otherwise
                    # skips lines that start with the "[Agent 私信" label, so the
                    # body has to travel here as well as in the content line.
                    "summary": body,
                    "sourceAgentId": str(row.get("sourceAgentId") or "").strip(),
                    "sourceAgentName": source,
                },
            }
        )
        if len(projected) >= _PENDING_RECEIPT_PROJECTION_LIMIT:
            break
    return projected


def _build_session_detail_from_summary(
    conversation: dict[str, Any],
    summary: dict[str, Any],
    *,
    hydrate_agent: bool,
    message_limit: Any = None,
    before_message_index: Any = None,
    transcript_scope: Any = "all",
    include_secondary: bool = True,
    reconcile_work_runs: bool = True,
) -> dict[str, Any]:
    s = _service()
    # ``ledgerSeq`` on this detail doubles as the SSE ``id:`` cursor and the
    # edit-resubmit staleness base, so it may only claim coverage of content
    # the frame actually contains. Detail assembly is multi-step (message
    # window, live output hydration, metrics, agent snapshot), so this is the
    # read-before-snapshot watermark: every read below the snapshot either
    # belongs to the frame with a sequence at or above it (safe: a reconnect
    # replays it redundantly) or completed before the snapshot (covered). The
    # previous end-of-assembly stamp claimed the opposite band and let
    # reconnects skip journal events the frame never delivered.
    ledger_sequence = s._session_ledger_sequence(conversation["id"])
    turn_control = s._get_session_turn_control(conversation["id"])
    turn_snapshot = turn_control.snapshot() if turn_control is not None else {
        "stopRequested": False,
        "stopRequestedAt": "",
        "stopReason": "",
    }
    active_task = s._normalize_session_active_task(
        conversation.get("active_task") or conversation.get("activeTask")
    )
    if not s._is_task_tool_backed_active_task(active_task):
        active_task = None
    if active_task is not None:
        if reconcile_work_runs:
            live_work_run = s._active_chat_turn_work_run_for_session(conversation["id"])
        else:
            # Active-index reads can prune stale entries. The resident Launcher
            # owns the worker, so use its exact locally active turn instead.
            active_turn_id = s._current_session_turn_id(conversation["id"])
            live_work_run = s._WORK_RUN_STORE.load_snapshot("chat_turn", active_turn_id) if active_turn_id else None
            if live_work_run is not None and live_work_run.get("sessionId") != conversation["id"]:
                live_work_run = None
        active_task = s._active_task_with_live_work_run(active_task, live_work_run)
    changed_files = list(active_task.get("changed_files") or []) if active_task else []
    read_files = list(active_task.get("read_files") or []) if active_task else []
    preview_tabs = list(active_task.get("preview_tabs") or []) if active_task else []
    default_file_context = str(active_task.get("default_file_context") or "").strip() if active_task else ""
    active_preview_path = (
        str(active_task.get("active_preview_path") or "").strip() if active_task else ""
    ) or "agent"
    message_window: dict[str, Any] | None = None
    stat_messages: list[dict[str, Any]] | None = None
    if s._session_detail_window_requested(
        message_limit=message_limit,
        before_message_index=before_message_index,
        transcript_scope=transcript_scope,
    ):
        detail_messages, message_window, stat_messages = s._session_detail_messages_with_window(
            conversation["id"],
            message_limit=message_limit,
            before_message_index=before_message_index,
            transcript_scope=transcript_scope,
            fallback_items=conversation.get("messages") or [],
        )
    else:
        detail_messages = s._messages_with_live_output(
            conversation["id"],
            normalized_messages=(
                conversation.get("messages")
                if bool(conversation.get("_messagesNormalized"))
                else None
            ),
        )
    if not detail_messages:
        detail_messages = s._normalize_messages(conversation["id"], conversation.get("messages") or [])
    detail_messages = _stamp_forked_from_on_first_message(detail_messages, conversation)
    usage_messages = stat_messages or detail_messages
    runtime_metrics = s._session_runtime_metrics(conversation, usage_messages)
    context_usage = runtime_metrics["contextUsage"]
    cache_usage = runtime_metrics["cacheUsage"]
    llm_usage = runtime_metrics["llmUsage"]
    last_context_composition = runtime_metrics["lastContextComposition"]
    last_cache_composition = runtime_metrics["lastCacheComposition"]
    last_llm_payload_trace = s._current_session_live_llm_payload_trace(conversation["id"]) or s._normalize_session_llm_payload_trace(
        conversation.get("lastLlmPayloadTrace") or conversation.get("last_llm_payload_trace")
    )
    detail_turn_id = (
        s._current_session_turn_id(conversation["id"])
        or (
            str(turn_snapshot.get("turnId") or "").strip()
            if not bool(turn_snapshot.get("releasedToUser"))
            else ""
        )
    )
    route_fallback = _current_session_route_fallback(conversation["id"], detail_turn_id)
    agent_available = s._session_agent_is_available(summary)
    available_agent_id = summary.get("agentId") or "" if agent_available else ""
    available_agent = s._session_detail_agent_snapshot(
        conversation,
        available_agent_id,
        hydrate_agent=hydrate_agent,
    )
    # Pending dispatch receipts are visible in the transcript tail while the
    # patrol has not woken to digest them: read-time projection only, so the
    # journal, the model context and the consumed state all stay untouched.
    secondary = _secondary_lists(conversation["id"], available_agent_id, include_secondary and hydrate_agent)
    pending_receipt_messages = s._pending_receipt_projection_messages(secondary["agentInboxMessages"])
    detail = {
        **summary,
        # Keep terminal outcome fields explicit on every detail projection.
        # ``ready`` only describes the idle phase; notifications need the
        # current turn's persisted outcome to distinguish success from stop.
        "lastTurnStatus": summary.get("lastTurnStatus")
        or str(
            conversation.get("last_turn_status")
            or conversation.get("lastTurnStatus")
            or ""
        ).strip().lower(),
        "lastTurnTerminalTurnId": summary.get("lastTurnTerminalTurnId")
        or str(
            conversation.get("last_turn_terminal_turn_id")
            or conversation.get("lastTurnTerminalTurnId")
            or ""
        ).strip(),
        # Detail always carries the key (the summary whitelist does not), even
        # on lightweight polls: the normalized conversation already projected
        # it, so this is a passthrough, not another state read. Unconditional —
        # the floating widget and SSE light polls both run include_secondary=False.
        "pendingQuestion": conversation.get("pendingQuestion"),
        # Same passthrough contract: the queued_turn_hold marker the normalized
        # conversation projected ({reason, turnId, heldAt}) while an explicit
        # user stop freezes the queued rows, else null. The renderer says
        # "queue paused; send a new message to resume" so a frozen queue is
        # never read as lost work.
        "queueHold": conversation.get("queueHold"),
        "terminalReason": summary.get("terminalReason")
        or s._terminal_reason_from_conversation(conversation),
        "ledgerSeq": ledger_sequence,
        "activeTask": s._active_task_to_api(active_task),
        "defaultFileContext": default_file_context,
        "previewTabs": preview_tabs,
        "activePreviewPath": active_preview_path,
        "changedFiles": changed_files,
        "readFiles": read_files,
        "messages": [*detail_messages, *pending_receipt_messages],
        "runtimeNotices": s._visible_session_runtime_notices(
            s._normalize_session_runtime_notices(
                conversation.get("runtime_notices") or conversation.get("runtimeNotices") or []
            ),
            detail_messages,
        ),
        "contextUsage": context_usage,
        "cacheUsage": cache_usage,
        "llmUsage": llm_usage,
        "lastContextComposition": last_context_composition,
        "lastLlmPayloadTrace": last_llm_payload_trace,
        "agentPromptSnapshot": summary.get("agentPromptSnapshot") if isinstance(summary.get("agentPromptSnapshot"), dict) else {},
        "lastPromptAssembly": summary.get("lastPromptAssembly")
        if isinstance(summary.get("lastPromptAssembly"), dict)
        else {},
        "activeSkillContract": s.normalize_active_skill_contract(
            conversation.get("activeSkillContract") or conversation.get("active_skill_contract")
        ),
        "lastCacheComposition": last_cache_composition,
        "handoffContext": s._normalize_child_handoff_context(conversation.get("handoffContext") or conversation.get("handoff_context")),
        "lastTurnError": s._session_turn_error_to_api(conversation.get("lastTurnError")),
        **secondary,
        "toolPolicy": (available_agent or {}).get("toolPolicy") if available_agent_id else None,
        "memoryPolicy": (available_agent or {}).get("memoryPolicy") if available_agent_id else None,
        "activeTurnId": detail_turn_id,
        "routeFallback": route_fallback,
        "stopRequested": bool(turn_snapshot["stopRequested"]) and not bool(turn_snapshot.get("releasedToUser")),
        "stopRequestedAt": ""
        if bool(turn_snapshot.get("releasedToUser"))
        else str(turn_snapshot["stopRequestedAt"] or "").strip(),
        "stopReason": ""
        if bool(turn_snapshot.get("releasedToUser"))
        else str(turn_snapshot["stopReason"] or "").strip(),
        # 停止阶段进度（requested / provider_aborted / tools_cancelled /
        # snapshot_persisted / forced ...）：stop 状态字段的相邻扩展，读自
        # control 的进程内阶段登记；仅在停止未 settle 的窗口透出，settle 后
        # 由登记释放，终态证据保留在 journal（stopForced / stop_watchdog_forced）。
        "stopStages": []
        if (
            not bool(turn_snapshot["stopRequested"])
            or bool(turn_snapshot.get("releasedToUser"))
        )
        else _stop_control._session_stop_stages_for_projection(
            conversation["id"], str(turn_snapshot.get("turnId") or "").strip()
        ),
    }
    if message_window is not None:
        detail["messageWindow"] = message_window
    active_leaf_id, active_branch_id = s._session_branch_metadata(conversation["id"])
    detail["activeLeafId"] = active_leaf_id
    detail["activeBranchId"] = active_branch_id
    _slim_historical_turn_item_payloads(detail)
    return detail


# Reasoning text is the single largest block of a detail payload and the
# transcript renders it collapsed by default. The newest turns keep full text
# so the live view never pays a second round trip; older turns carry a bounded
# preview plus the original length, and the reader fetches the rest per item.
_TURN_ITEM_FULL_TEXT_TURNS = 3
_TURN_ITEM_TEXT_PREVIEW_CHARS = 400


def _slim_historical_turn_item_payloads(detail: dict[str, Any]) -> None:
    """Bound historical reasoning bodies; recent turns stay untouched."""

    messages = detail.get("messages")
    if not isinstance(messages, list) or not messages:
        return
    turn_ids: list[str] = []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
        turn_id = str(metadata.get("turnId") or message.get("turnId") or "").strip()
        if turn_id:
            turn_ids.append(turn_id)
    keep_full = set(turn_ids[-_TURN_ITEM_FULL_TEXT_TURNS:])
    for message in messages:
        if not isinstance(message, dict):
            continue
        items = message.get("turnItems")
        if not isinstance(items, list) or not items:
            continue
        metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
        turn_id = str(metadata.get("turnId") or message.get("turnId") or "").strip()
        if turn_id and turn_id in keep_full:
            continue
        for item in items:
            if not isinstance(item, dict) or item.get("type") != "reasoning":
                continue
            value = item.get("text")
            if not isinstance(value, str) or len(value) <= _TURN_ITEM_TEXT_PREVIEW_CHARS:
                continue
            item["text"] = value[:_TURN_ITEM_TEXT_PREVIEW_CHARS] + chr(8230)
            item["contentTruncated"] = True
            item["contentLength"] = len(value)


def get_session_turn_item(
    session_id: str,
    turn_id: str,
    item_id: str,
) -> dict[str, Any] | None:
    """Re-project one turn item at full length for the on-demand reader."""

    normalized_session_id = str(session_id or "").strip()
    normalized_turn_id = str(turn_id or "").strip()
    target = str(item_id or "").strip()
    if not normalized_session_id or not normalized_turn_id or not target:
        return None
    projection = _SessionJournalProjection(normalized_session_id)
    items, _order = projection.for_turn(normalized_session_id, normalized_turn_id)
    for item in items:
        if target in {str(item.get("itemId") or ""), str(item.get("id") or "")}:
            return dict(item)
    return None


def _conversation_is_external_task_session(conversation: Any) -> bool:
    """True when only the bound external task identity may submit new turns."""
    if not isinstance(conversation, dict):
        return False
    from core.web.services.external_agent.approval_binding import is_external_session
    return is_external_session(conversation)


def _build_session_summary(
    conversation: dict[str, Any],
    *,
    hydrate_agent: bool = True,
    phase_timings: dict[str, int] | None = None,
    agent_inbox_pending_count_cache: dict[str, int] | None = None,
    include_runtime_metrics: bool = False,
    reconcile_work_runs: bool = True,
) -> dict[str, Any]:
    s = _service()
    status = s._conversation_phase(conversation["id"], conversation, reconcile_work_runs=reconcile_work_runs)
    summary_messages = list(conversation.get("messages") or [])
    if bool(conversation.get("_messagesNormalized")) or bool(conversation.get("_messagesPreview")):
        normalized_summary_messages = summary_messages
    elif summary_messages:
        normalized_summary_messages = s._normalize_messages(conversation["id"], summary_messages)
    else:
        normalized_summary_messages = s._normalize_messages(
            conversation["id"],
            s._ledger_visible_messages_for_session(conversation["id"]),
        )
    summary = s._latest_message_summary(normalized_summary_messages)
    # Failed turns persist no error assistant message to the journal anymore, so
    # the last visible message may be a partial reply. Keep the operator-facing
    # task summary on the sanitized failure instead of presenting the partial
    # text as task progress.
    if status == "failed":
        last_turn_error = s._normalize_session_turn_error(
            conversation.get("last_turn_error") or conversation.get("lastTurnError")
        )
        if last_turn_error:
            failure_summary = s._compact_preview_text(
                str(last_turn_error.get("message") or "").strip()
            )
            if failure_summary:
                summary = failure_summary
    updated_at = str(conversation.get("updatedAt") or "").strip()
    agent_id = str(conversation.get("agentId") or "").strip()
    cached_agent = conversation.get("_agent")
    agent = cached_agent if isinstance(cached_agent, dict) else (s.get_agent(agent_id) if agent_id and hydrate_agent else None)
    agent_lookup_checked = bool(conversation.get("_agentLookupChecked"))
    agent_workspace_path = str((agent or {}).get("workspacePath") or "").strip()
    agent_code = str((agent or {}).get("agentCode") or "").strip()
    agent_avatar_image_path = str((agent or {}).get("avatarImagePath") or "").strip()
    agent_avatar_image_url = str((agent or {}).get("avatarImageUrl") or "").strip()
    agent_primary_mode = str((agent or {}).get("primaryMode") or "").strip()
    agent_role_key = str((agent or {}).get("roleKey") or "").strip()
    agent_prompt_template_id = str((agent or {}).get("promptTemplateId") or "").strip()
    dialogue_model_id = s.agent_dialogue_model_id(agent) if agent else ""
    agent_inbox_started_at = s._perf_counter() if phase_timings is not None else None
    if (
        agent_inbox_pending_count_cache is not None
        and agent_id
        and agent_id in agent_inbox_pending_count_cache
    ):
        agent_inbox_pending_count = agent_inbox_pending_count_cache[agent_id]
    else:
        agent_inbox_pending_count = s._agent_inbox_pending_count_for_summary(agent)
        if agent_inbox_pending_count_cache is not None and agent_id:
            agent_inbox_pending_count_cache[agent_id] = agent_inbox_pending_count
    if phase_timings is not None and agent_inbox_started_at is not None:
        phase_timings["agentInboxMs"] = (
            phase_timings.get("agentInboxMs", 0)
            + s._elapsed_ms(agent_inbox_started_at)
        )
    agent_primary_direct_session_id = str((agent or {}).get("directSessionId") or "").strip()
    agent_direct_session_mismatch = bool(
        agent_id
        and agent_primary_direct_session_id
        and agent_primary_direct_session_id != conversation["id"]
    )
    agent_status = s._session_agent_status_payload(
        agent_id,
        agent,
        hydrate_agent=hydrate_agent,
        agent_lookup_checked=agent_lookup_checked,
        persisted_status_code=str(conversation.get("agentStatusCode") or "").strip(),
    )
    if not agent_status["agentMissing"] and bool(conversation.get("agentMissing")) and not isinstance(agent, dict):
        agent_status = {
            "agentMissing": True,
            "agentStatusCode": str(conversation.get("agentStatusCode") or "missing_agent").strip() or "missing_agent",
            "agentStatusMessage": s.text_for(
                s.get_web_language(),
                zh="缺少有效 Agent：当前会话引用的 Agent 已不存在或不可用。",
                en="Missing valid Agent: this session references an Agent that no longer exists or is unavailable.",
            ),
        }
    agent_missing_id = str(conversation.get("agentMissingId") or "").strip()
    agent_direct_session_mismatch = bool(conversation.get("agentDirectSessionMismatch"))
    agent_primary_direct_session_id = str(conversation.get("agentPrimaryDirectSessionId") or "").strip()
    agent_display_name = str((agent or {}).get("displayName") or "").strip()
    if agent_status["agentMissing"] and not agent_display_name:
        agent_display_name = s.text_for(s.get_web_language(), zh="缺少有效 Agent", en="Missing Agent")
    raw_title = str(conversation["title"]).strip()
    session_kind = str(conversation.get("sessionKind") or "main").strip() or "main"
    task_title = str(conversation.get("taskTitle") or raw_title).strip() or raw_title
    display_agent_name = agent_display_name or raw_title
    # A new session keeps the placeholder label until the first turn generates a
    # title. Agent identity stays on agentDisplayName / icon, not the tab title.
    display_title = task_title if session_kind == "child" else raw_title
    session_id = str(conversation["id"]).strip()
    session_source_ref = s._source_authority_ref("session", session_id)
    session_projection_edit = s._projection_edit_contract("session", session_id)
    agent_source_ref = s._source_authority_ref("agent", agent_id) if agent_id else None
    runtime_metrics = (
        s._session_runtime_metrics(conversation, normalized_summary_messages)
        if include_runtime_metrics
        else None
    )
    workspace_path = str(conversation.get("workspacePath") or s._session_workspace_relative_path(conversation["id"]))
    workspace_root = _session_workspace_root_value(workspace_path)
    return {
        "id": session_id,
        "title": display_title,
        "agentId": agent_id,
        "agentCode": agent_code,
        "agentDisplayName": display_agent_name,
        "agentAvatarImagePath": agent_avatar_image_path,
        "agentAvatarImageUrl": agent_avatar_image_url,
        "agentPrimaryMode": agent_primary_mode,
        "agentRoleKey": agent_role_key,
        "agentPromptTemplateId": agent_prompt_template_id,
        "agentPromptSnapshot": s._public_agent_prompt_snapshot(conversation.get("agentPromptSnapshot")),
        "lastPromptAssembly": s._public_prompt_assembly_manifest(
            conversation.get("last_prompt_assembly") or conversation.get("lastPromptAssembly")
        ),
        "experimentBinding": _public_experiment_binding(
            conversation.get("experimentBinding") or conversation.get("experiment_binding")
        ),
        "agentInboxPendingCount": agent_inbox_pending_count,
        "queuedTurns": s.list_session_queued_turns(conversation["id"]),
        "agentMissingId": agent_missing_id,
        "agentDirectSessionMismatch": agent_direct_session_mismatch,
        "agentPrimaryDirectSessionId": agent_primary_direct_session_id,
        "sessionRole": str(conversation.get("session_role") or conversation.get("sessionRole") or "").strip(),
        "dialogueModelId": dialogue_model_id,
        "reasoningEffort": s.normalize_reasoning_effort(conversation.get("reasoningEffort")),
        "workspacePath": workspace_path,
        "agentWorkspacePath": agent_workspace_path,
        **({"workspaceRoot": workspace_root} if workspace_root else {}),
        **agent_status,
        "status": status,
        "taskSummary": summary,
        "lastActive": updated_at,
        "updatedAt": updated_at,
        "createdAt": str(conversation.get("createdAt") or conversation.get("created_at") or "").strip(),
        "currentPhase": status,
        "sessionKind": session_kind,
        "hiddenFromIndex": bool(conversation.get("hiddenFromIndex") or conversation.get("hidden_from_index")),
        "readOnly": bool(conversation.get("readOnly") or conversation.get("read_only")),
        "externalTaskSession": (
            bool(conversation.get("externalTaskSession"))
            or _conversation_is_external_task_session(conversation)
        ),
        "archiveState": dict(conversation.get("archiveState") or {})
        if isinstance(conversation.get("archiveState"), dict)
        else {},
        "conversationIndexVisibility": str(conversation.get("conversationIndexVisibility") or "").strip(),
        "conversationIndexKind": str(conversation.get("conversationIndexKind") or "").strip(),
        "conversationIndexErrors": list(conversation.get("conversationIndexErrors") or []),
        "teamId": str(conversation.get("teamId") or "").strip(),
        "teamName": str(conversation.get("teamName") or "").strip(),
        "parentSessionId": str(conversation.get("parentSessionId") or "").strip(),
        "rootSessionId": str(conversation.get("rootSessionId") or conversation["id"]).strip() or conversation["id"],
        "childSessionIds": list(conversation.get("childSessionIds") or []),
        "activeChildSessionId": str(conversation.get("activeChildSessionId") or "").strip(),
        "childStatus": str(conversation.get("childStatus") or status).strip() or status,
        "taskTitle": task_title,
        "resultCard": s._normalize_child_result_card(conversation.get("resultCard")),
        "sourceRef": session_source_ref,
        "projectionEdit": session_projection_edit,
        "agentSourceRef": agent_source_ref,
        **({"runtimeMetrics": runtime_metrics} if runtime_metrics is not None else {}),
    }


def _public_experiment_binding(value: Any) -> dict[str, Any] | None:
    """Project only the allowlisted experiment identity; never expose storage data."""
    if not isinstance(value, dict):
        return None
    research_project_id = str(value.get("researchProjectId") or "").strip()[:160]
    agent_id = str(value.get("agentId") or "").strip()[:160]
    raw_discussion_scope = value.get("discussionScope")
    is_preformal_review = bool(
        isinstance(raw_discussion_scope, dict)
        and str(raw_discussion_scope.get("kind") or "").strip()
        == PREFORMAL_CANDIDATE_REVIEW_SCOPE_KIND
    )
    if is_preformal_review:
        if research_project_id or value.get("workflowRunId") or value.get("workflowNodeId"):
            return None
    elif not research_project_id or not agent_id:
        return None
    if not agent_id:
        return None
    try:
        attempt = max(1, int(value.get("attempt") or 1))
    except (TypeError, ValueError):
        attempt = 1
    binding = {
        "teamId": str(value.get("teamId") or "").strip()[:160],
        "researchProjectId": research_project_id,
        "experimentName": str(value.get("experimentName") or "").strip()[:160],
        "agentId": agent_id,
        "roleKey": str(value.get("roleKey") or "").strip()[:80],
        "roleLabel": str(value.get("roleLabel") or "").strip()[:80],
        "attempt": attempt,
        "retryOfSessionId": str(value.get("retryOfSessionId") or "").strip()[:160],
        "createdFromTaskId": str(value.get("createdFromTaskId") or "").strip()[:160],
        "createdAt": str(value.get("createdAt") or "").strip()[:120],
    }
    workflow_run_id = str(value.get("workflowRunId") or "").strip()[:160]
    workflow_node_id = str(value.get("workflowNodeId") or "").strip()[:80]
    if bool(workflow_run_id) != bool(workflow_node_id):
        return None
    if workflow_run_id and workflow_node_id:
        binding["workflowRunId"] = workflow_run_id
        binding["workflowNodeId"] = workflow_node_id
    selection_id = str(value.get("selectionId") or "").strip()[:160]
    candidate_id = str(value.get("candidateId") or "").strip()[:160]
    if bool(selection_id) != bool(candidate_id):
        return None
    if selection_id and candidate_id:
        if not is_preformal_review and (not workflow_run_id or not workflow_node_id):
            return None
        binding["selectionId"] = selection_id
        binding["candidateId"] = candidate_id

    raw_scope = value.get("scope")
    if raw_scope is not None:
        if not isinstance(raw_scope, dict):
            return None
        expected_scope = {
            "version": 3,
            "kind": "workflow_candidate" if candidate_id else "workflow_node_root",
            "teamId": binding["teamId"],
            "researchProjectId": research_project_id,
            "agentId": agent_id,
            "workflowRunId": workflow_run_id,
            "workflowNodeId": workflow_node_id,
        }
        if candidate_id:
            expected_scope["selectionId"] = selection_id
            expected_scope["candidateId"] = candidate_id
        if any(raw_scope.get(key) != expected for key, expected in expected_scope.items()):
            return None
        binding["scope"] = expected_scope
    from .discussion_scope_binding import (
        DiscussionScopeBindingError,
        normalize_discussion_scope_binding,
    )

    try:
        binding.update(
            normalize_discussion_scope_binding(
                value,
                team_id=binding["teamId"],
                research_project_id=research_project_id,
                workflow_run_id=workflow_run_id,
                workflow_node_id=workflow_node_id,
                selection_id=selection_id,
                candidate_id=candidate_id,
            )
        )
    except DiscussionScopeBindingError:
        return None
    return binding


def _load_lightweight_conversation_preview(
    conversation_id: str,
    raw_messages: Any,
    *,
    phase_timings: dict[str, int] | None = None,
    ledger_workspace_root: Path | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    s = _service()
    ledger_tail_started_at = s._perf_counter() if phase_timings is not None else None
    messages, has_ledger_messages = s._ledger_latest_preview_messages_for_session(
        conversation_id,
        ledger_workspace_root=ledger_workspace_root,
    )
    if not has_ledger_messages:
        messages = s._normalize_latest_preview_messages(
            conversation_id,
            raw_messages or [],
        )
    if phase_timings is not None and ledger_tail_started_at is not None:
        phase_timings["ledgerTailMs"] = (
            phase_timings.get("ledgerTailMs", 0)
            + s._elapsed_ms(ledger_tail_started_at)
        )
    return list(messages), has_ledger_messages


def _normalize_conversation(
    raw: Any,
    *,
    agent_by_id: dict[str, dict[str, Any]] | None = None,
    hidden_team_member_agent_ids: set[str] | None = None,
    ensure_workspace: bool = True,
    lightweight: bool = False,
    load_message_preview: bool = True,
    phase_timings: dict[str, int] | None = None,
    ledger_workspace_root: Path | None = None,
) -> dict[str, Any] | None:
    s = _service()
    if not isinstance(raw, dict):
        return None
    conversation_id = str(raw.get("conversation_id") or s.DEFAULT_CHAT_CONVERSATION_ID).strip()
    if not conversation_id:
        return None
    workspace_path = s._session_workspace_relative_path(conversation_id)
    workspace_root = _session_workspace_root_value(workspace_path)
    if ensure_workspace:
        s._ensure_session_workspace(conversation_id)
    title = str(raw.get("title") or s.DEFAULT_CHAT_CONVERSATION_TITLE).strip() or s.DEFAULT_CHAT_CONVERSATION_TITLE
    agent_id = str(raw.get("agent_id") or raw.get("agentId") or "").strip()
    agent = s._agent_from_lookup(agent_by_id, agent_id) if agent_id else None
    agent_lookup_checked = agent_by_id is not None
    missing_agent_id = str(raw.get("agent_missing_id") or raw.get("agentMissingId") or "").strip()
    agent_missing = bool(raw.get("agentMissing"))
    agent_status_code = str(raw.get("agentStatusCode") or "").strip()
    agent_direct_session_mismatch = bool(raw.get("agentDirectSessionMismatch"))
    agent_primary_direct_session_id = str(raw.get("agentPrimaryDirectSessionId") or "").strip()
    if agent_status_code != "deleted_agent" and agent is None:
        expected_agent_id = agent_id or missing_agent_id
        recovered_agent = s._recover_active_direct_session_agent(
            conversation_id,
            agent_by_id=agent_by_id,
            preferred_agent_id=expected_agent_id,
        )
        if recovered_agent is not None and (
            not expected_agent_id
            or str(recovered_agent.get("agentId") or "").strip() == expected_agent_id
        ):
            agent = recovered_agent
            agent_id = str(recovered_agent.get("agentId") or "").strip()
            missing_agent_id = ""
            agent_missing = False
            agent_status_code = ""
            agent_direct_session_mismatch = False
            agent_primary_direct_session_id = ""
    session_kind = s._normalize_session_kind(raw.get("session_kind") or raw.get("sessionKind"))
    parent_session_id = str(raw.get("parent_session_id") or raw.get("parentSessionId") or "").strip()
    if session_kind == "main":
        parent_session_id = ""
    root_session_id = str(raw.get("root_session_id") or raw.get("rootSessionId") or "").strip()
    if not root_session_id:
        root_session_id = parent_session_id if session_kind == "child" and parent_session_id else conversation_id
    child_session_ids = s._normalize_string_list(raw.get("child_session_ids") or raw.get("childSessionIds"))
    if agent:
        agent_direct_session_id = str(agent.get("directSessionId") or "").strip()
        if s._conversation_agent_direct_session_is_allowed(
            conversation={
                **raw,
                "session_kind": session_kind,
                "parent_session_id": parent_session_id,
                "root_session_id": root_session_id,
                "child_session_ids": child_session_ids,
            },
            conversation_id=conversation_id,
            direct_session_id=agent_direct_session_id,
        ):
            agent_direct_session_mismatch = False
            agent_primary_direct_session_id = ""
        elif agent_direct_session_id:
            agent_direct_session_mismatch = True
            agent_primary_direct_session_id = agent_direct_session_id
    elif agent_id and agent_lookup_checked and agent is None:
        missing_agent_id = agent_id
        agent_missing = True
        agent_status_code = "missing_agent"
    elif missing_agent_id and agent_lookup_checked and agent is None:
        agent_missing = True
        agent_status_code = agent_status_code or "missing_agent"
    if lightweight and load_message_preview:
        messages, has_ledger_messages = _load_lightweight_conversation_preview(
            conversation_id,
            raw.get("messages") or [],
            phase_timings=phase_timings,
            ledger_workspace_root=ledger_workspace_root,
        )
        visible_runtime_notices: list[dict[str, Any]] = []
    elif lightweight:
        messages = []
        has_ledger_messages = False
        visible_runtime_notices: list[dict[str, Any]] = []
    else:
        ledger_messages = s._session_ledger_visible_messages(conversation_id)
        if ledger_messages:
            messages = ledger_messages
        else:
            messages = s._normalize_messages(conversation_id, raw.get("messages") or [])
        has_ledger_messages = bool(ledger_messages)
        runtime_notices = s._normalize_session_runtime_notices(
            raw.get("runtime_notices") or raw.get("runtimeNotices") or []
        )
        visible_runtime_notices = s._visible_session_runtime_notices(
            runtime_notices,
            messages,
        )
    last_turn_status = str(raw.get("last_turn_status") or "").strip().lower()
    last_turn_error = s._normalize_session_turn_error(raw.get("last_turn_error") or raw.get("lastTurnError"))
    last_context_composition = s._normalize_session_context_composition(
        raw.get("last_context_composition") or raw.get("lastContextComposition")
    )
    active_skill_contract = s.normalize_active_skill_contract(
        raw.get("active_skill_contract") or raw.get("activeSkillContract")
    )
    last_cache_composition = s._normalize_session_cache_composition(
        raw.get("last_cache_composition") or raw.get("lastCacheComposition")
    )
    active_child_session_id = str(raw.get("active_child_session_id") or raw.get("activeChildSessionId") or "").strip()
    task_title = s.trim_lines(raw.get("task_title") or raw.get("taskTitle") or title, max_lines=1).strip() or title
    handoff_context = s._normalize_child_handoff_context(raw.get("handoff_context") or raw.get("handoffContext"))
    result_card = s._normalize_child_result_card(raw.get("result_card") or raw.get("resultCard"))
    child_status = str(raw.get("child_status") or raw.get("childStatus") or "").strip().lower()
    if session_kind == "child" and last_turn_status:
        child_status = last_turn_status
    updated_at = (
        str(raw.get("updated_at") or "").strip()
        or s._latest_message_timestamp(messages)
    )
    active_task = raw.get("active_task")
    if not isinstance(active_task, dict):
        active_task = raw.get("activeTask")
    if not isinstance(active_task, dict):
        active_task = None
    agent_prompt_snapshot = s._public_agent_prompt_snapshot(raw.get("agentPromptSnapshot"))
    last_prompt_assembly = s._public_prompt_assembly_manifest(
        raw.get("last_prompt_assembly") or raw.get("lastPromptAssembly")
    )
    experiment_binding = _public_experiment_binding(
        raw.get("experiment_binding") or raw.get("experimentBinding")
    )
    conversation_index_classification = s._conversation_index_classification(
        raw,
        agent,
        hidden_team_member_agent_ids=hidden_team_member_agent_ids,
    )
    conversation_index_kind = str(conversation_index_classification.get("kind") or "").strip()
    conversation_index_visibility = s._conversation_index_visibility_for_classification(
        conversation_index_kind,
        agent,
        hidden_team_member_agent_ids=hidden_team_member_agent_ids,
    )
    archive_state = raw.get("archive_state") or raw.get("archiveState")
    if not isinstance(archive_state, dict):
        archive_state = {}
    return {
        "id": conversation_id,
        "title": title,
        "agentId": agent_id,
        "agentMissingId": missing_agent_id,
        "agentMissing": agent_missing,
        "agentStatusCode": agent_status_code,
        "agentDirectSessionMismatch": agent_direct_session_mismatch,
        "agentPrimaryDirectSessionId": agent_primary_direct_session_id,
        "workspacePath": workspace_path,
        **({"workspaceRoot": workspace_root} if workspace_root else {}),
        "messages": messages,
        "_messagesNormalized": not lightweight,
        "_messagesPreview": bool(lightweight),
        "_hasLedgerMessages": has_ledger_messages,
        "runtimeNotices": visible_runtime_notices,
        "queuedTurns": s._session_queued_turn_rows(raw),
        # Always-present detail contract key: the queued_turn_hold marker
        # ({reason, turnId, heldAt}) while an explicit user stop freezes the
        # queued rows, else null. Reads the raw dict already in hand; summaries
        # stay without it. The renderer surfaces "queue paused" so a frozen
        # queue is never read as lost work.
        "queueHold": s._session_queue_hold_marker(raw),
        "lastTurnStatus": last_turn_status,
        # Always-present detail contract key: the pending slot's public shape
        # ({id, questionText, askedAt, turnId}) or null. Reads the raw row
        # already in hand — no extra state load; summaries stay without it.
        "pendingQuestion": pending_question.detail_pending_question(raw),
        "lastTurnTerminalTurnId": str(
            raw.get("last_turn_terminal_turn_id")
            or raw.get("lastTurnTerminalTurnId")
            or ""
        ).strip(),
        "terminalReason": s._terminal_reason_from_conversation(raw),
        "lastTurnError": last_turn_error,
        "lastContextComposition": last_context_composition,
        "agentPromptSnapshot": agent_prompt_snapshot,
        "lastPromptAssembly": last_prompt_assembly,
        "experimentBinding": experiment_binding,
        "reasoningEffort": s.normalize_reasoning_effort(raw.get("reasoning_effort") or raw.get("reasoningEffort")),
        "activeSkillContract": active_skill_contract,
        "lastCacheComposition": last_cache_composition,
        "sessionKind": session_kind,
        "hiddenFromIndex": s._conversation_hidden_from_index(
            raw,
            agent,
            hidden_team_member_agent_ids=hidden_team_member_agent_ids,
        ),
        "readOnly": s._conversation_is_read_only(raw),
        "externalTaskSession": _conversation_is_external_task_session(raw),
        "archiveState": dict(archive_state),
        "conversationIndexVisibility": conversation_index_visibility,
        "conversationIndexKind": conversation_index_kind,
        "conversationIndexErrors": list(conversation_index_classification.get("errors") or []),
        "teamId": str(agent.get("teamId") or "").strip() if isinstance(agent, dict) else "",
        "teamName": str(agent.get("teamName") or "").strip() if isinstance(agent, dict) else "",
        "parentSessionId": parent_session_id,
        "rootSessionId": root_session_id,
        "childSessionIds": child_session_ids,
        # Fork provenance for the message-level fork projection on session
        # detail; {} for ordinary sessions keeps every other consumer unchanged.
        "forkedFrom": s._normalize_forked_from_metadata(raw.get("forkedFrom")) or {},
        "activeChildSessionId": active_child_session_id,
        "taskTitle": task_title,
        "handoffContext": handoff_context,
        "resultCard": result_card,
        "childStatus": child_status,
        "updatedAt": updated_at,
        "activeTask": dict(active_task or {}) if isinstance(active_task, dict) else None,
        "_agent": dict(agent) if isinstance(agent, dict) else None,
        "_agentLookupChecked": bool(agent_lookup_checked),
    }


# Journal tool events are projected as role=assistant shells for process data.
# Only the per-turn timeline target may surface as a bubble host; the rest are air.
_TOOL_EVENT_BUBBLE_KINDS = frozenset(
    {
        "tool_result",
        "tool_call_started",
        "cli_task_result",
        "cli_task_sent",
        "cli_session_lifecycle",
    }
)


def _is_ephemeral_tool_event_bubble(
    raw: dict[str, Any],
    *,
    content: str,
    thought: str,
    mental_snapshot: Any,
    feedback_events: list[Any],
    attachments: list[Any],
    references: list[Any],
) -> bool:
    """True when this row is only a tool journal shell with no user-visible answer text."""

    if str(raw.get("role") or "").strip().lower() != "assistant":
        return False
    if str(content or "").strip() or str(thought or "").strip():
        return False
    if mental_snapshot is not None or feedback_events or attachments or references:
        return False
    metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    kind = str(metadata.get("kind") or "").strip().lower()
    if kind in _TOOL_EVENT_BUBBLE_KINDS:
        return True
    # Defensive: empty assistant rows that only carry toolCalls and tool-ish kinds.
    tool_calls = raw.get("tool_calls") or raw.get("toolCalls") or raw.get("tools") or []
    if tool_calls and (kind.startswith("tool") or kind.startswith("cli_")):
        return True
    return False


def _is_journal_derived_reasoning_timeline_event(event: Mapping[str, Any] | None) -> bool:
    """True when a timeline thought row is the derived view of a Journal reasoning item."""

    if not isinstance(event, Mapping):
        return False
    return (
        str(event.get("kind") or "").strip().lower() == "thought"
        and str(event.get("source") or "").strip() == "assistant_item_committed"
    )


def _merge_assistant_turn_items(
    existing_items: Any,
    incoming_items: Any,
) -> list[dict[str, Any]]:
    """Merge duplicate projections of one turn into one ordered item list."""

    merged_by_key: dict[str, dict[str, Any]] = {}
    insertion_order: dict[str, int] = {}
    for raw_item in [*list(existing_items or []), *list(incoming_items or [])]:
        if not isinstance(raw_item, dict):
            continue
        item = dict(raw_item)
        key = str(item.get("itemId") or item.get("id") or "").strip()
        if not key:
            key = "|".join(
                [
                    str(item.get("type") or ""),
                    str(item.get("callId") or ""),
                    str(item.get("sequence") or ""),
                    str(len(insertion_order)),
                ]
            )
        if key not in insertion_order:
            insertion_order[key] = len(insertion_order)
        previous = merged_by_key.get(key)
        if previous is None:
            merged_by_key[key] = item
            continue
        richer = dict(previous)
        richer.update(item)
        for field in ("text", "input", "output", "summary"):
            previous_text = str(previous.get(field) or "")
            incoming_text = str(item.get(field) or "")
            if len(previous_text) > len(incoming_text):
                richer[field] = previous_text
        richer["sequence"] = max(
            int(previous.get("sequence") or 0),
            int(item.get("sequence") or 0),
        )
        merged_by_key[key] = richer
    return [
        item
        for key, item in sorted(
            merged_by_key.items(),
            key=lambda pair: (
                int(pair[1].get("sequence") or 0),
                insertion_order[pair[0]],
            ),
        )
    ]


def _coalesce_assistant_messages_by_turn(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Expose exactly one assistant message for each canonical turn."""

    result: list[dict[str, Any]] = []
    assistant_index_by_turn: dict[str, int] = {}
    for raw_message in messages:
        message = dict(raw_message)
        if str(message.get("role") or "") != "assistant":
            result.append(message)
            continue
        turn_id = str(message.get("turnId") or "").strip()
        if not turn_id or turn_id not in assistant_index_by_turn:
            if turn_id:
                assistant_index_by_turn[turn_id] = len(result)
            result.append(message)
            continue
        target_index = assistant_index_by_turn[turn_id]
        existing = dict(result[target_index])
        existing["turnItems"] = _merge_assistant_turn_items(
            existing.get("turnItems"),
            message.get("turnItems"),
        )
        existing_metadata = existing.get("metadata") if isinstance(existing.get("metadata"), dict) else {}
        incoming_metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
        existing["metadata"] = {**existing_metadata, **incoming_metadata}
        if str(message.get("timestamp") or "") > str(existing.get("timestamp") or ""):
            existing["timestamp"] = message["timestamp"]
        if str(message.get("status") or "") in {"running", "failed"}:
            existing["status"] = message["status"]
        result[target_index] = existing
    return result


def _stamp_forked_from_on_first_message(
    detail_messages: list[dict[str, Any]],
    conversation: dict[str, Any],
) -> list[dict[str, Any]]:
    """Surface fork provenance on the first detail message's metadata.

    Forked sessions carry ``conversation["forkedFrom"]``; the transcript UI
    reads ``metadata.forkedFromSessionId``. Ordinary sessions have no
    ``forkedFrom`` and every message is returned untouched.
    """

    forked_from = conversation.get("forkedFrom")
    forked_from_session_id = (
        str(forked_from.get("sessionId") or "").strip()
        if isinstance(forked_from, dict)
        else ""
    )
    if not forked_from_session_id or not detail_messages:
        return detail_messages
    first = detail_messages[0]
    if not isinstance(first, dict):
        return detail_messages
    stamped = dict(first)
    stamped["metadata"] = {
        **(dict(first.get("metadata")) if isinstance(first.get("metadata"), dict) else {}),
        "forkedFromSessionId": forked_from_session_id,
    }
    return [stamped, *list(detail_messages[1:])]


def _user_secret_attachment_rows(raw_attachments: Any) -> list[dict[str, str]]:
    """Value-free privacy rows the generic attachment normalizer drops.

    Journal user payloads may carry ``{attachmentId, kind: "user_secret",
    label?}`` rows (no artifactId/url), which ``_normalize_message_attachments``
    would discard; the chat bubble's privacy mask chip needs them after a
    reload. Reconstruction is a strict field whitelist — id, kind, and the
    optional bounded display label — so no other payload field (and never a
    plaintext value) can surface through projection. Ordinary sessions never
    journal such rows (admission rejects them), so their projection output is
    unchanged.
    """

    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in list(raw_attachments or []):
        if not isinstance(item, dict) or str(item.get("kind") or "").strip() != "user_secret":
            continue
        attachment_id = str(item.get("attachmentId") or item.get("artifactId") or "").strip()
        if not attachment_id or attachment_id in seen:
            continue
        seen.add(attachment_id)
        row: dict[str, str] = {"attachmentId": attachment_id, "kind": "user_secret"}
        label = str(item.get("label") or "").strip()
        if label:
            row["label"] = label[:120]
        rows.append(row)
    return rows


def _normalize_messages(
    conversation_id: str,
    items: Any,
    *,
    source_start_index: int = 1,
    transcript_scope: Any = "all",
    include_timeline: bool = True,
    include_display_metadata: bool = True,
    include_turn_items: bool = True,
    statistics_only: bool = False,
    journal_projection: _SessionJournalProjection | None = None,
) -> list[dict[str, Any]]:
    s = _service()
    if journal_projection is None:
        journal_projection = _SessionJournalProjection(conversation_id)
    elif journal_projection.session_id != conversation_id:
        raise ValueError("Journal projection belongs to a different session")
    ledger_events_by_turn: dict[str, list[dict[str, Any]]] | None = None
    file_changes_by_turn: dict[str, list[dict[str, Any]]] | None = None
    raw_items = list(items or [])
    timeline_lang = s.get_web_language() if include_timeline else ""
    normalized_start_index = max(1, int(source_start_index or 1))
    normalized_transcript_scope = s._normalize_session_detail_transcript_scope(transcript_scope)
    statistics_only = bool(
        statistics_only
        and normalized_transcript_scope == "none"
        and not include_timeline
    )
    timeline_scope_turn_ids: set[str] | None = None
    if include_timeline and normalized_transcript_scope == "window":
        timeline_scope_turn_ids = {
            turn_id
            for raw_item in raw_items
            if isinstance(raw_item, dict)
            for turn_id in (s._message_turn_id(raw_item),)
            if turn_id
        }
    guidance_metadata: dict[str, dict[str, Any]] | None = None
    # Startup-recovery supersede marks (display-only): turns whose interrupted
    # partial was superseded by an auto-resume get metadata.recoverySuperseded
    # so the display layer can drop the stale partial. The journal keeps both
    # messages untouched and the model replay never passes through here.
    recovery_superseded_turn_ids = {
        turn_id
        for raw_item in raw_items
        if isinstance(raw_item, dict)
        and str(raw_item.get("role") or "").strip().lower() == "assistant"
        and isinstance(raw_item.get("metadata"), dict)
        and str(raw_item["metadata"].get("kind") or "").strip() == EVENT_SESSION_RECOVERY_RESUMED
        for turn_id in (str(raw_item["metadata"].get("recoveredTurnId") or "").strip(),)
        if turn_id
    }
    # Always compute per-turn hosts so tool-event air bubbles can be collapsed even
    # when timeline/transcript enrichment is disabled for a payload window.
    sanitized_content_by_index: dict[int, str] = {}
    timeline_target_indices = s._assistant_timeline_target_indices(
        raw_items,
        source_start_index=normalized_start_index,
        content_cache=sanitized_content_by_index,
    )
    client_submission_id_by_turn: dict[str, str] = {}
    for raw in raw_items:
        if not isinstance(raw, dict) or str(raw.get("role") or "").strip().lower() != "user":
            continue
        turn_id = s._message_turn_id(raw)
        metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
        client_submission_id = str(
            metadata.get("clientSubmissionId")
            or metadata.get("client_submission_id")
            or ""
        ).strip()
        if turn_id and client_submission_id:
            client_submission_id_by_turn[turn_id] = client_submission_id
    messages: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_items, start=normalized_start_index):
        if not isinstance(raw, dict):
            continue
        role = str(raw.get("role") or "").strip().lower()
        if role not in {"user", "assistant"}:
            continue
        raw_metadata = raw.get("metadata")
        is_context_compression_marker = (
            role == "assistant"
            and isinstance(raw_metadata, dict)
            and str(raw_metadata.get("kind") or "").strip() == "context_compression_marker"
        )
        if (
            role == "assistant"
            and isinstance(raw_metadata, dict)
            and str(raw_metadata.get("kind") or "").strip() == "checkpoint"
        ):
            continue
        raw_content = raw.get("content") or ""
        if role == "assistant" and index in sanitized_content_by_index:
            content = sanitized_content_by_index[index]
        else:
            content = s._sanitize_message_content(role, raw_content) if raw_content else ""
        raw_thought = raw.get("thought") or ""
        if role == "assistant" and (raw_thought or raw_content):
            thought = s._normalize_message_thought(raw, role=role)
        else:
            thought = ""
        raw_mental_snapshot = raw.get("mental_snapshot") or raw.get("mentalSnapshot")
        mental_snapshot = (
            s._normalize_mental_snapshot(raw_mental_snapshot)
            if raw_mental_snapshot
            else None
        )
        # Statistics projections never read the UI-only side envelopes
        # (feedback timeline, attachments, references, raw toolCalls): only
        # message retention/counts and metric fields survive into the stats
        # fold. A row with text/thought or a compression marker is already
        # retained and can never be an ephemeral tool shell, so its side
        # envelopes can be skipped entirely.
        skip_side_envelopes = bool(
            statistics_only and (content or thought or is_context_compression_marker)
        )
        if skip_side_envelopes:
            feedback_events = []
            attachments = []
            references = []
            raw_tool_calls = []
        else:
            raw_feedback_events = raw.get("feedback_events") or raw.get("feedbackEvents") or []
            feedback_events = (
                s._normalize_message_feedback_events(raw_feedback_events)
                if raw_feedback_events
                else []
            )
            raw_message_attachments = raw.get("attachments") or raw.get("imageAttachments") or []
            attachments = (
                [
                    *s._normalize_message_attachments(raw_message_attachments),
                    # Privacy mask rows survive the generic normalizer's drop so a
                    # reloaded bubble can still render the user_secret chip.
                    *_user_secret_attachment_rows(raw_message_attachments),
                ]
                if raw_message_attachments
                else []
            )
            reference_metadata = raw_metadata if isinstance(raw_metadata, dict) else {}
            raw_references = raw.get("references") or reference_metadata.get("sessionReferences") or []
            references = []
            if raw_references:
                seen_reference_ids: set[str] = set()
                for raw_reference in list(raw_references):
                    if len(references) >= conversation_references.KNOWLEDGE_FILE_MAX_REFERENCES_PER_TURN:
                        break
                    if not isinstance(raw_reference, dict):
                        continue
                    kind = str(raw_reference.get("kind") or "session").strip().lower()
                    normalizer = (
                        s._normalize_session_references if kind == "session"
                        else conversation_references.normalize_knowledge_file_references
                    )
                    for reference in normalizer([raw_reference]):
                        reference_id = reference["referenceId"]
                        if reference_id not in seen_reference_ids:
                            seen_reference_ids.add(reference_id)
                            references.append(reference)
            raw_tool_calls = raw.get("tool_calls") or raw.get("toolCalls") or raw.get("tools") or []
        base_empty_without_tool_calls = (
            not content
            and not thought
            and mental_snapshot is None
            and not feedback_events
            and not attachments
            and not references
        )
        raw_metadata_kind = (
            str(raw_metadata.get("kind") or "").strip().lower()
            if isinstance(raw_metadata, dict)
            else ""
        )
        if (
            role == "assistant"
            and base_empty_without_tool_calls
            and raw_metadata_kind in _TOOL_EVENT_BUBBLE_KINDS
            and not is_context_compression_marker
        ):
            # Pure tool-journal shells: normalization can't make an empty shell
            # visible, and the timeline target check decides survival before any
            # tool-call payload is parsed.
            turn_id = s._message_turn_id(raw)
            if not turn_id or timeline_target_indices.get(turn_id) != index:
                continue
            tool_calls = s._normalize_message_tool_calls(raw_tool_calls) if raw_tool_calls else []
            if not tool_calls:
                continue
        else:
            tool_calls = s._normalize_message_tool_calls(raw_tool_calls) if raw_tool_calls else []
            if (
                base_empty_without_tool_calls
                and not tool_calls
                and not is_context_compression_marker
            ):
                continue
        if (
            role == "user"
            and isinstance(raw_metadata, dict)
            and str(raw_metadata.get("kind") or "").strip() == "hot_restart_resume"
        ):
            # Startup recovery re-journals the interrupted turn text so the
            # retry chain can re-read the open turn across restarts, and the
            # model replay already omits it. The display projection drops it
            # here as well: the timeline keeps the one real user row even when
            # a client misses the display-layer predicate.
            continue
        # Mature chat list: one process host per turn (timeline target). Intermediate
        # tool_result shells are process data, not empty avatar bubbles.
        turn_id = s._message_turn_id(raw)
        if _is_ephemeral_tool_event_bubble(
            raw,
            content=content,
            thought=thought or "",
            mental_snapshot=mental_snapshot,
            feedback_events=feedback_events,
            attachments=attachments,
            references=references,
        ):
            if not turn_id or timeline_target_indices.get(turn_id) != index:
                continue
        entry: dict[str, Any] = {
            "id": f"{conversation_id}-message-{index}",
            "role": role,
            "content": content,
            "timestamp": str(raw.get("timestamp") or "").strip(),
        }
        turn_items: list[dict[str, Any]] = []
        if thought:
            entry["thought"] = thought
        if mental_snapshot is not None:
            entry["mentalSnapshot"] = mental_snapshot
        if tool_calls:
            entry["toolCalls"] = tool_calls
        if feedback_events:
            entry["feedbackEvents"] = feedback_events
        turn_id = s._message_turn_id(raw)
        timeline_feedback_events = feedback_events
        transcript_feedback_events = feedback_events
        include_assistant_text = True
        if include_timeline and role == "assistant" and turn_id:
            if ledger_events_by_turn is None:
                ledger_events_by_turn = s._assistant_timeline_events_by_turn(
                    conversation_id,
                    turn_ids=timeline_scope_turn_ids,
                )
            ordered_timeline_events = ledger_events_by_turn.get(turn_id) or []
            if ordered_timeline_events and timeline_target_indices.get(turn_id) == index:
                timeline_feedback_events = s._filter_redundant_assistant_timeline_events(
                    ordered_timeline_events,
                    content,
                )
                # Journal reasoning is already projected as canonical turn items.
                # Passing its derived timeline thought rows back through
                # codexTranscript creates historical feedback cells that merge as
                # duplicate reasoning under a Journal sequence id. Keep raw/live
                # feedback untouched; only drop Journal-derived thought rows here.
                transcript_feedback_events = [
                    event
                    for event in timeline_feedback_events
                    if not _is_journal_derived_reasoning_timeline_event(event)
                ]
                # Keep process/commentary from the ledger, but still project the committed
                # final answer when no remaining assistant_text covers it. Otherwise short
                # orphan capture fragments or intermediate commentary alone suppress the
                # real answer in the UI (timeline owns assistant_text; response is hidden).
                include_assistant_text = not s._assistant_timeline_covers_final_content(
                    timeline_feedback_events,
                    content,
                )
            elif ordered_timeline_events:
                timeline_feedback_events = []
                transcript_feedback_events = []
                include_assistant_text = False
        if include_timeline:
            timeline_items = s._build_message_timeline_items(
                message_id=entry["id"],
                content=content,
                feedback_events=timeline_feedback_events,
                streaming=bool(raw.get("streaming")),
                include_assistant_text=include_assistant_text,
                lang=timeline_lang,
            )
            if timeline_items:
                entry["timelineItems"] = timeline_items
        if normalized_transcript_scope != "none":
            is_streaming_message = bool(raw.get("streaming"))
            is_terminal_error_message = (
                role == "assistant"
                and isinstance(raw_metadata, dict)
                and (
                    str(raw_metadata.get("kind") or "").strip() == "turn_error"
                    or raw_metadata.get("providerFailure") is True
                )
            )
            # Phase A: assistant messages always carry SessionTurnItem v2 as the UI
            # source of truth. codexTranscript is a one-way renderer projection.
            # Window payloads slim heavy diagnostics but never drop final-answer text.
            should_build_full_codex_transcript = (
                normalized_transcript_scope == "all"
                or is_streaming_message
                or is_terminal_error_message
            )
            codex_transcript = None
            if should_build_full_codex_transcript:
                codex_transcript = s._build_codex_transcript_projection(
                    message_id=entry["id"],
                    role=role,
                    content=content,
                    feedback_events=transcript_feedback_events,
                    tool_calls=tool_calls,
                    streaming=is_streaming_message,
                )
            if role == "assistant" and include_turn_items:
                turn_items = s._build_session_turn_items_projection(
                    session_id=conversation_id,
                    turn_id=turn_id,
                    message_id=entry["id"],
                    content=content,
                    thought=thought,
                    mental_snapshot=mental_snapshot,
                    codex_transcript=codex_transcript,
                    done=not is_streaming_message,
                    source="session_detail",
                    metadata=raw_metadata if isinstance(raw_metadata, dict) else {},
                    stage=raw.get("streamStage"),
                    journal_projection=journal_projection,
                )
                if (
                    turn_items
                    and normalized_transcript_scope == "window"
                    and not is_streaming_message
                ):
                    turn_items = s._slim_session_turn_items_for_window_payload(turn_items)
                if turn_items:
                    entry["turnItems"] = turn_items
                if is_terminal_error_message:
                    terminal_error_item = s._terminal_error_turn_item(turn_items)
                    if terminal_error_item:
                        codex_transcript = s._build_terminal_error_codex_transcript_projection(
                            message_id=entry["id"],
                            error_item=terminal_error_item,
                        )
            # `codex_transcript` is deliberately not serialized.  It used to be
            # a second assistant representation; the web renderer now derives
            # cells locally from `turnItems`.  The derived window transcript
            # that used to be built here had no consumer, so only the turn-item
            # projection above is retained.
        if attachments:
            entry["attachments"] = attachments
        if references:
            entry["references"] = references
        metadata = dict(raw_metadata) if isinstance(raw_metadata, dict) else {}
        if role == "user" and metadata.get("kind") in {"user_guidance", "user_interrupt_guidance"}:
            if guidance_metadata is None:
                from .turn_steer import guidance_metadata_from_events

                guidance_metadata = guidance_metadata_from_events(
                    s._load_session_conversation_events_cached(conversation_id)
                )
            event_id = str(metadata.get("eventId") or "").strip()
            metadata.update(guidance_metadata.get(event_id) or {})
        if role == "assistant" and turn_id:
            client_submission_id = client_submission_id_by_turn.get(turn_id, "")
            if client_submission_id:
                metadata.setdefault("clientSubmissionId", client_submission_id)
            # Turn-level file-change summary from the write-tool checkpoint
            # ledger (read-only projection; never written here). Only turns
            # with ledgered changes gain the key, so sessions without
            # checkpoints keep byte-identical message metadata.
            if include_display_metadata:
                if file_changes_by_turn is None:
                    file_changes_by_turn = {}
                if turn_id not in file_changes_by_turn:
                    try:
                        from core.chat import file_change_ledger

                        file_changes_by_turn[turn_id] = file_change_ledger.turn_file_changes(
                            s.PROJECT_ROOT,
                            conversation_id,
                            turn_id,
                        )
                    except Exception:
                        file_changes_by_turn[turn_id] = []
                turn_changed_files = file_changes_by_turn.get(turn_id) or []
                if turn_changed_files:
                    metadata["changedFiles"] = turn_changed_files
        if (
            role == "assistant"
            and turn_id
            and turn_id in recovery_superseded_turn_ids
            and metadata.get("interrupted") is True
        ):
            metadata["recoverySuperseded"] = True
        if isinstance(metadata, dict) and metadata:
            entry["metadata"] = dict(metadata)
            if role == "assistant" and str(metadata.get("kind") or "").strip() == "turn_error":
                entry["content"] = s._complete_turn_error_visible_content(entry["content"], metadata)
        if role == "assistant":
            if not turn_items and include_turn_items:
                turn_items_kwargs = dict(
                    session_id=conversation_id,
                    turn_id=turn_id,
                    message_id=entry["id"],
                    content=content,
                    thought=thought,
                    mental_snapshot=mental_snapshot,
                    done=not bool(raw.get("streaming")),
                    source="session_detail",
                    metadata=raw_metadata if isinstance(raw_metadata, dict) else {},
                    stage=raw.get("streamStage"),
                    journal_projection=journal_projection,
                )
                if statistics_only:
                    turn_items = _build_session_statistics_turn_items_projection(
                        **turn_items_kwargs,
                    )
                else:
                    turn_items = s._build_session_turn_items_projection(
                        **turn_items_kwargs,
                    )
            assistant_status = (
                "running"
                if bool(raw.get("streaming"))
                else "failed"
                if isinstance(raw_metadata, dict)
                and (
                    str(raw_metadata.get("kind") or "").strip() == "turn_error"
                    or raw_metadata.get("providerFailure") is True
                )
                else "completed"
            )
            usage_stats = _assistant_usage_stats_payload(
                metadata.get("llmUsage") or metadata.get("llm_usage")
                if isinstance(metadata, dict)
                else None
            )
            entry = {
                "id": entry["id"],
                "role": "assistant",
                "timestamp": entry["timestamp"],
                "turnId": turn_id,
                "status": assistant_status,
                "turnItems": turn_items,
                "metadata": dict(metadata) if isinstance(metadata, dict) else {},
                **({"usageStats": usage_stats} if usage_stats else {}),
            }
            if include_display_metadata:
                turn_header = s._assistant_turn_header_fields(
                    conversation_id,
                    turn_id,
                    streaming=bool(raw.get("streaming")),
                    fallback_status=assistant_status,
                )
                if turn_header:
                    entry.update(turn_header)
        node_id = str(raw.get("nodeId") or "").strip()
        if node_id:
            entry["nodeId"] = node_id
        branch = raw.get("branch")
        if isinstance(branch, dict) and branch:
            entry["branch"] = dict(branch)
        messages.append(entry)
    return _coalesce_assistant_messages_by_turn(s._dedupe_turn_error_messages(messages))


def _build_session_active_task(
    session_id: str,
    result: Any,
    messages: list[dict[str, Any]],
    *,
    existing_task: dict[str, Any] | None = None,
    user_message_source: str = "",
) -> dict[str, Any] | None:
    s = _service()
    if not isinstance(result, dict):
        return existing_task if s._is_task_tool_backed_active_task(existing_task) else None

    task_tool_called = s._result_has_task_context_tool(result)
    existing_task_tool_backed = s._is_task_tool_backed_active_task(existing_task)
    if not task_tool_called and not existing_task_tool_backed:
        return None

    contract = s.build_chat_coding_result_contract(result)
    read_files = s._normalize_project_paths(contract.get("read_files") or [], existing_only=True)
    changed_files = s._normalize_project_paths(contract.get("changed_files") or [], existing_only=False)
    if isinstance(existing_task, dict):
        if not read_files:
            read_files = s._normalize_project_paths(existing_task.get("read_files") or [], existing_only=True)
        if not changed_files:
            changed_files = s._normalize_project_paths(existing_task.get("changed_files") or [], existing_only=False)
    verification_status = str(contract.get("verification_status") or "").strip().lower()
    verification_summary = s.trim_lines(contract.get("verification_summary") or "", max_lines=4)
    blocked_reason = s.trim_lines(contract.get("blocked_reason") or "", max_lines=3)
    required_user_input = s.trim_lines(contract.get("required_user_input") or "", max_lines=3)
    next_action = s.trim_lines(contract.get("next_action") or "", max_lines=3)
    latest_summary = s.trim_lines(
        s._visible_reply_summary_candidate(result),
        max_lines=6,
    )

    if not any(
        (
            read_files,
            changed_files,
            verification_status,
            verification_summary,
            blocked_reason,
            required_user_input,
            next_action,
            latest_summary,
        )
    ):
        return existing_task

    preview_tabs = s._merge_project_paths(
        s._normalize_project_paths(changed_files, existing_only=True),
        read_files,
    )
    default_file_context = (
        changed_files[-1] if changed_files else ""
    ) or (read_files[-1] if read_files else "")
    active_preview_path = (
        s._normalize_project_path(default_file_context, existing_only=True)
        or (preview_tabs[0] if preview_tabs else "")
        or "agent"
    )
    if active_preview_path != "agent" and active_preview_path not in preview_tabs:
        preview_tabs = [active_preview_path, *preview_tabs]

    outcome = str(contract.get("outcome") or "").strip().lower()
    task_status = s._task_status_from_result_contract(
        outcome,
        read_files=read_files,
        changed_files=changed_files,
        verification_status=verification_status,
    )
    raw_last_user_message = s._latest_user_message(messages)
    last_user_message = s._latest_real_user_message(messages) or raw_last_user_message
    existing_metadata = dict(existing_task.get("metadata") or {}) if isinstance(existing_task, dict) else {}
    existing_created_at = str(existing_task.get("created_at") or "").strip() if isinstance(existing_task, dict) else ""
    existing_turn_count = (
        s._coerce_nonnegative_int(existing_task.get("turn_count") or 0) if isinstance(existing_task, dict) else 0
    )
    existing_goal = (
        s.trim_lines(existing_task.get("goal") or existing_task.get("title") or "", max_lines=2)
        if isinstance(existing_task, dict)
        else ""
    )
    latest_turn_user_message = next(
        (
            item for item in reversed(messages)
            if item.get("role") == "user" and not s._is_steer_guidance_message_entry(item)
        ),
        {},
    )
    turn_metadata = latest_turn_user_message.get("metadata")
    if not isinstance(turn_metadata, dict):
        turn_metadata = {}
    continuation = bool(
        turn_metadata.get("continuationOfTurnId")
        or turn_metadata.get("kind") in {"hot_restart_resume", "managed_continuation"}
    )
    if continuation or not task_tool_called:
        effective_goal = existing_goal or s._latest_effective_user_message(messages)
    else:
        effective_goal = last_user_message or existing_goal or s._latest_effective_user_message(messages)
    effective_title = effective_goal or latest_summary
    metadata = dict(existing_metadata)
    metadata.update(
        {
            "source": "task_tool",
            "outcome": outcome,
            "default_file_context": default_file_context,
            "active_preview_path": active_preview_path,
        }
    )
    if blocked_reason:
        metadata["blocked_reason"] = blocked_reason
    if required_user_input:
        metadata["required_user_input"] = required_user_input
    if str(user_message_source or "").strip() == "agent_inbox":
        metadata["last_user_message_filtered"] = True
        metadata["last_user_message_reason"] = "agent_inbox_message"
    elif raw_last_user_message and raw_last_user_message != last_user_message:
        metadata["last_user_message_filtered"] = True
        metadata["last_user_message_reason"] = "agent_inbox_message"

    return {
        "task_id": str(existing_task.get("task_id") or f"{session_id}-coding-task").strip()
        if isinstance(existing_task, dict)
        else f"{session_id}-coding-task",
        "kind": "coding",
        "status": task_status,
        "title": s.trim_lines(effective_title, max_lines=2),
        "goal": s.trim_lines(effective_goal, max_lines=2),
        "read_files": read_files,
        "changed_files": changed_files,
        "verification_status": verification_status,
        "verification_summary": verification_summary,
        "latest_summary": latest_summary,
        "next_action": next_action or required_user_input or blocked_reason,
        "last_user_message": last_user_message,
        "turn_count": max(0, existing_turn_count) + 1,
        "resume_count": (
            s._coerce_nonnegative_int(existing_task.get("resume_count") or 0)
            if isinstance(existing_task, dict)
            else 0
        ),
        "created_at": existing_created_at or s._now_timestamp(),
        "updated_at": s._now_timestamp(),
        "default_file_context": default_file_context,
        "preview_tabs": preview_tabs,
        "active_preview_path": active_preview_path,
        "metadata": metadata,
    }


def _normalize_session_active_task(value: Any) -> dict[str, Any] | None:
    s = _service()
    if not isinstance(value, dict):
        return None

    read_files = s._normalize_project_paths(
        value.get("read_files") or value.get("readFiles") or [],
        existing_only=True,
    )
    changed_files = s._normalize_project_paths(
        value.get("changed_files") or value.get("changedFiles") or [],
        existing_only=False,
    )
    preview_tabs = s._merge_project_paths(
        s._normalize_project_paths(
            value.get("preview_tabs") or value.get("previewTabs") or [],
            existing_only=True,
        ),
        s._normalize_project_paths(changed_files, existing_only=True),
        read_files,
    )
    default_file_context = (
        s._normalize_project_path(
            value.get("default_file_context") or value.get("defaultFileContext"),
            existing_only=False,
        )
        or (changed_files[-1] if changed_files else "")
        or (read_files[-1] if read_files else "")
    )
    active_preview_path = (
        s._normalize_project_path(
            value.get("active_preview_path") or value.get("activePreviewPath"),
            existing_only=True,
        )
        or s._normalize_project_path(default_file_context, existing_only=True)
        or (preview_tabs[0] if preview_tabs else "")
    )
    if active_preview_path and active_preview_path not in preview_tabs:
        preview_tabs = [active_preview_path, *preview_tabs]
    if not active_preview_path:
        active_preview_path = "agent"

    normalized = {
        "task_id": str(value.get("task_id") or value.get("taskId") or "").strip(),
        "kind": str(value.get("kind") or "coding").strip().lower() or "coding",
        "status": str(value.get("status") or "idle").strip().lower() or "idle",
        "title": s.trim_lines(s._sanitize_message_content("assistant", value.get("title") or ""), max_lines=2),
        "goal": s.trim_lines(s._sanitize_message_content("assistant", value.get("goal") or ""), max_lines=2),
        "read_files": read_files,
        "changed_files": changed_files,
        "verification_status": str(value.get("verification_status") or value.get("verificationStatus") or "").strip().lower(),
        "verification_summary": s.trim_lines(
            s._sanitize_message_content(
                "assistant",
                value.get("verification_summary") or value.get("verificationSummary") or "",
            ),
            max_lines=4,
        ),
        "latest_summary": s.trim_lines(
            s._sanitize_message_content(
                "assistant",
                value.get("latest_summary") or value.get("latestSummary") or "",
            ),
            max_lines=6,
        ),
        "next_action": s.trim_lines(
            s._sanitize_message_content(
                "assistant",
                value.get("next_action") or value.get("nextAction") or "",
            ),
            max_lines=3,
        ),
        "last_user_message": s.trim_lines(
            value.get("last_user_message") or value.get("lastUserMessage") or "",
            max_lines=3,
        ),
        "turn_count": s._coerce_nonnegative_int(value.get("turn_count") or value.get("turnCount") or 0),
        "resume_count": s._coerce_nonnegative_int(value.get("resume_count") or value.get("resumeCount") or 0),
        "created_at": str(value.get("created_at") or value.get("createdAt") or "").strip(),
        "updated_at": str(value.get("updated_at") or value.get("updatedAt") or "").strip(),
        "default_file_context": default_file_context,
        "preview_tabs": preview_tabs,
        "active_preview_path": active_preview_path,
        "metadata": dict(value.get("metadata") or {}) if isinstance(value.get("metadata"), dict) else {},
    }
    if not any(
        (
            normalized["read_files"],
            normalized["changed_files"],
            normalized["verification_status"],
            normalized["verification_summary"],
            normalized["next_action"],
            normalized["latest_summary"],
        )
    ):
        return None
    return normalized


def _session_detail_messages_with_window(
    session_id: str,
    *,
    message_limit: Any = None,
    before_message_index: Any = None,
    transcript_scope: Any = "all",
    fallback_items: Any = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    s = _service()
    normalized_window_session_id = str(session_id or "").strip()
    ledger_signature = (
        s._session_conversation_events_signature(normalized_window_session_id)
        if normalized_window_session_id
        else None
    )
    raw_messages = s._ledger_visible_messages_for_session(session_id)
    if not raw_messages:
        raw_messages = list(fallback_items or [])
    raw_message_count = len(raw_messages)
    normalized_limit = s._coerce_session_detail_message_limit(message_limit)
    normalized_before_index = s._coerce_session_detail_before_index(before_message_index)
    normalized_transcript_scope = s._normalize_session_detail_transcript_scope(transcript_scope)
    include_live_message = normalized_before_index <= 0 or normalized_before_index > raw_message_count + 1
    live_message = s._build_live_output_message(session_id) if include_live_message else None
    if live_message is not None and normalized_transcript_scope == "none":
        live_message = dict(live_message)
        live_message.pop("codexTranscript", None)
        live_message.pop("timelineItems", None)

    total_messages = raw_message_count + (1 if live_message is not None else 0)
    if total_messages <= 0:
        message_window = {
            "mode": "window",
            "totalMessages": 0,
            "returnedMessages": 0,
            "oldestMessageIndex": 0,
            "newestMessageIndex": 0,
            "hasEarlier": False,
            "hasLater": False,
            "nextBeforeMessageIndex": None,
            "transcriptScope": normalized_transcript_scope,
        }
        return [], message_window, []

    end_index = total_messages
    if 0 < normalized_before_index <= total_messages:
        end_index = max(0, normalized_before_index - 1)
    if normalized_limit is None:
        start_index = 1 if end_index > 0 else 0
    else:
        start_index = max(1, end_index - normalized_limit + 1) if end_index > 0 else 0

    raw_start = max(0, start_index - 1)
    raw_end = min(raw_message_count, end_index)
    raw_window = raw_messages[raw_start:raw_end]
    journal_projection = _SessionJournalProjection(session_id)
    detail_messages = s._normalize_messages(
        session_id,
        raw_window,
        source_start_index=raw_start + 1,
        transcript_scope=normalized_transcript_scope,
        journal_projection=journal_projection,
    )
    if live_message is not None and start_index <= total_messages <= end_index:
        detail_messages = s._without_live_turn_ledger_partials(detail_messages, live_message) + [live_message]

    stat_messages = None
    cache_entry = (
        _ledger_projection_cache_entry(normalized_window_session_id, ledger_signature)
        if ledger_signature is not None
        else None
    )
    if cache_entry is not None and cache_entry.get("stat_messages") is not None:
        stat_messages = list(cache_entry["stat_messages"])
    else:
        stat_messages = s._normalize_messages(
            session_id,
            raw_messages,
            transcript_scope="none",
            include_timeline=False,
            # Metrics still need canonical turn items, filtering and coalescing,
            # but never historical file checkpoints or per-turn work headers.
            include_display_metadata=False,
            statistics_only=True,
            journal_projection=journal_projection,
        )
        if ledger_signature is not None:
            # Cache under the signature captured before the raw read; a journal
            # append mid-rebuild leaves the entry stale and it simply misses.
            _store_ledger_projection_cache_entry(
                normalized_window_session_id,
                ledger_signature,
                stat_messages=tuple(stat_messages),
            )
    if live_message is not None:
        stat_messages = s._without_live_turn_ledger_partials(stat_messages, live_message) + [live_message]

    returned_messages = len(detail_messages)
    message_window = {
        "mode": "window",
        "totalMessages": total_messages,
        "returnedMessages": returned_messages,
        "oldestMessageIndex": start_index if returned_messages else 0,
        "newestMessageIndex": end_index if returned_messages else 0,
        "hasEarlier": start_index > 1,
        "hasLater": end_index < total_messages,
        "nextBeforeMessageIndex": start_index if start_index > 1 else None,
        "transcriptScope": normalized_transcript_scope,
    }
    return detail_messages, message_window, stat_messages


def _session_detail_window_requested(
    *,
    message_limit: Any = None,
    before_message_index: Any = None,
    transcript_scope: Any = "all",
) -> bool:
    s = _service()
    return (
        s._coerce_session_detail_message_limit(message_limit) is not None
        or s._coerce_session_detail_before_index(before_message_index) > 0
        or s._normalize_session_detail_transcript_scope(transcript_scope) != "all"
    )


def _stamp_turn_items_message_id(items: list[dict[str, Any]], message_id: str) -> list[dict[str, Any]]:
    normalized_message_id = str(message_id or "").strip()
    if not normalized_message_id:
        return list(items or [])
    stamped: list[dict[str, Any]] = []
    for item in list(items or []):
        if not isinstance(item, dict):
            continue
        next_item = dict(item)
        if not str(next_item.get("messageId") or "").strip():
            next_item["messageId"] = normalized_message_id
        stamped.append(next_item)
    return stamped


def _is_session_turn_final_answer_item(item: Mapping[str, Any] | None) -> bool:
    if not isinstance(item, Mapping):
        return False
    kind = str(item.get("kind") or item.get("type") or "").strip().lower()
    channel = str(item.get("channel") or "").strip().lower()
    phase = str(item.get("phase") or "").strip().lower()
    if phase in {"commentary", "interim"}:
        return False
    return phase == "final_answer" or (
        kind in {"assistant_message", "agent_message"}
        and channel in {"", "answer"}
    )


def _is_committed_session_turn_final_answer_item(item: Mapping[str, Any] | None) -> bool:
    if not _is_session_turn_final_answer_item(item):
        return False
    assert isinstance(item, Mapping)
    if item.get("provisional") is True:
        return False
    status = str(item.get("status") or "").strip().lower()
    return item.get("terminal") is True or status in {"completed", "done", "failed"}


def _is_session_turn_reasoning_item(item: Mapping[str, Any] | None) -> bool:
    if not isinstance(item, Mapping):
        return False
    kind = str(item.get("kind") or item.get("type") or "").strip().lower()
    phase = str(item.get("phase") or "").strip().lower()
    channel = str(item.get("channel") or "").strip().lower()
    return kind in {"reasoning", "analysis"} or phase == "reasoning" or channel in {"analysis", "reasoning"}


def _session_turn_item_identity(item: Mapping[str, Any] | None) -> str:
    """Return the item's stable identity without truncating native colon ids."""
    if not isinstance(item, Mapping):
        return ""
    item_id = str(item.get("itemId") or "").strip()
    if item_id:
        return item_id
    raw_id = str(item.get("id") or "").strip()
    if not raw_id:
        return ""
    head, separator, tail = raw_id.rpartition(":")
    if separator and tail.isdigit():
        return head
    return raw_id


def _is_session_turn_commentary_item(item: Mapping[str, Any] | None) -> bool:
    """Commentary rows also carry thought text (protocol commits tool-lead text as commentary)."""
    if not isinstance(item, Mapping):
        return False
    kind = str(item.get("kind") or item.get("type") or "").strip().lower()
    phase = str(item.get("phase") or "").strip().lower()
    channel = str(item.get("channel") or "").strip().lower()
    # Tool calls also use the commentary channel. Their output is a receipt,
    # even when the assistant repeats it verbatim as the final answer.
    if kind and kind not in {"commentary", "interim", "assistant_message", "agent_message"}:
        return False
    return kind == "commentary" or phase in {"commentary", "interim"} or channel in {"commentary", "interim"}


# Stages where the model is still (or about to start) thinking. Once the stream
# moves past these (answer/tool/terminal), the reasoning row is done even though
# the turn itself has not committed yet.
_SESSION_TURN_THINKING_STAGES = {
    "model_thinking",
    "server_thinking",
    "thinking",
    "reasoning",
    "model_request",
    "agent_prepare",
    "user_submit",
    "context_prepare",
    "prepare",
    "request",
    "working",
}


def _session_turn_stage_past_thinking(stage: Any) -> bool:
    normalized = str(stage or "").strip().lower()
    if not normalized:
        return False
    return normalized not in _SESSION_TURN_THINKING_STAGES


def _build_session_turn_reasoning_item(
    *,
    session_id: str,
    turn_id: str,
    message_id: str,
    thought: Any,
    done: bool = False,
    source: str = "assistant_delta",
    sequence: int = 0,
) -> dict[str, Any] | None:
    """Build a SessionTurnItem v2 reasoning row from live/durable thought text."""
    s = _service()
    thought_text = s._sanitize_thought_text(thought)
    if not thought_text:
        return None
    reasoning_id = f"{s._session_turn_item_base_id(session_id, turn_id or 'turn')}-reasoning"
    return s._compact_codex_record(
        {
            "version": 2,
            "id": f"{reasoning_id}:0",
            "itemId": reasoning_id,
            "type": "reasoning",
            "kind": "reasoning",
            "channel": "analysis",
            "phase": "reasoning",
            "status": "completed" if done else "in_progress",
            "provisional": not bool(done),
            "terminal": False,
            "revision": 0,
            "sequence": max(0, int(sequence or 0)),
            "sessionId": str(session_id or "").strip(),
            "turnId": str(turn_id or "").strip(),
            "messageId": str(message_id or "").strip(),
            "source": source,
            "protocol": "session_detail",
            "text": thought_text,
        }
    )


def _merge_live_thought_into_turn_items(
    items: list[dict[str, Any]],
    *,
    session_id: str,
    turn_id: str,
    message_id: str,
    thought: Any = "",
    done: bool = False,
    source: str = "assistant_delta",
    stage: Any = "",
) -> list[dict[str, Any]]:
    """Keep journal package authority while bridging live/durable thought as reasoning.

    Wire/journal often commits final_answer without a reasoning item even when the turn
    streamed thought. Without this bridge, package_cells drops thinking the moment the
    journal final answer lands (turnItemCount collapses to answer-only).

    Segment lifecycle: the reasoning row must settle to ``completed`` the moment the
    stream leaves the thinking stage (answer/tool delta), not wait for the turn-level
    ``done``. Otherwise the UI keeps the thinking spinner after the thought segment
    finished streaming.
    """
    s = _service()
    thought_text = s._sanitize_thought_text(thought)
    if not thought_text:
        return [item for item in list(items or []) if isinstance(item, dict)]
    merged = [dict(item) for item in list(items or []) if isinstance(item, dict)]

    reasoning_index = next(
        (index for index, item in enumerate(merged) if _is_session_turn_reasoning_item(item)),
        -1,
    )
    if reasoning_index >= 0:
        existing = merged[reasoning_index]
        existing_text = str(existing.get("text") or existing.get("summary") or "").strip()
        # Prefer longer live thought while the reasoning row is still provisional/streaming.
        existing_status = str(existing.get("status") or "").strip().lower()
        can_extend = (
            existing.get("provisional") is True
            or existing_status in {"", "pending", "running", "in_progress", "streaming"}
        )
        thought_done = bool(done) or _session_turn_stage_past_thinking(stage)
        if thought_done and can_extend and existing_status not in {"completed", "done", "success"}:
            # The stream already moved past thinking: close the reasoning row so the
            # segment spinner stops with the thought content, independent of turn done.
            next_item = dict(existing)
            next_item["status"] = "completed"
            next_item["provisional"] = False
            merged[reasoning_index] = s._compact_codex_record(next_item)
            return merged
        if (
            can_extend
            and len(thought_text) > len(existing_text)
            and (
                not existing_text
                or thought_text.startswith(existing_text)
                or existing_text in thought_text
            )
        ):
            next_item = dict(existing)
            next_item["text"] = thought_text
            next_item["status"] = "completed" if thought_done else (existing_status or "in_progress")
            next_item["provisional"] = not bool(done)
            if not str(next_item.get("messageId") or "").strip():
                next_item["messageId"] = str(message_id or "").strip()
            if not str(next_item.get("source") or "").strip():
                next_item["source"] = source
            merged[reasoning_index] = s._compact_codex_record(next_item)
        return merged

    # No reasoning row: a protocol commentary row may already carry the same
    # thought text (tool-lead summaries). Merge the complete live thought into
    # it instead of creating a second reasoning item — otherwise the UI paints
    # the same thinking twice (reasoning_summary + commentary cells).
    commentary_index = next(
        (index for index, item in enumerate(merged) if _is_session_turn_commentary_item(item)),
        -1,
    )
    if commentary_index >= 0:
        existing = merged[commentary_index]
        existing_text = str(existing.get("text") or existing.get("summary") or "").strip()
        existing_status = str(existing.get("status") or "").strip().lower()
        thought_overlaps_commentary = (
            not existing_text
            or thought_text == existing_text
            or thought_text.startswith(existing_text)
            or existing_text in thought_text
            or existing_text.startswith(thought_text)
        )
        if thought_overlaps_commentary and len(thought_text) >= len(existing_text):
            next_item = dict(existing)
            next_item["text"] = thought_text
            # Committed/terminal commentary keeps its final state; streaming rows
            # settle with the segment lifecycle.
            if existing_status not in {"completed", "done", "success", "failed", "degraded"}:
                next_item["status"] = "completed" if (done or _session_turn_stage_past_thinking(stage)) else (
                    existing_status or "in_progress"
                )
                next_item["provisional"] = not bool(done)
            if not str(next_item.get("messageId") or "").strip():
                next_item["messageId"] = str(message_id or "").strip()
            if not str(next_item.get("source") or "").strip():
                next_item["source"] = source
            merged[commentary_index] = s._compact_codex_record(next_item)
            return merged

    reasoning_item = _build_session_turn_reasoning_item(
        session_id=session_id,
        turn_id=turn_id,
        message_id=message_id,
        thought=thought_text,
        done=bool(done) or _session_turn_stage_past_thinking(stage),
        source=source,
        sequence=0,
    )
    if reasoning_item is None:
        return merged
    # Reasoning belongs before tools/answer so chrono rails stay thought → work → answer.
    return [reasoning_item, *merged]


def _merge_live_content_into_turn_items(
    items: list[dict[str, Any]],
    *,
    session_id: str,
    turn_id: str,
    message_id: str,
    content: Any = "",
    done: bool = False,
    source: str = "assistant_delta",
) -> list[dict[str, Any]]:
    """Keep journal/tool package authority while bridging live content into the same track.

    When journal already has process items (tools/status) but no covering final_answer yet,
    streaming content must still appear as a provisional final_answer item so live overlay
    and assistant_delta share the package_cells path with settled detail.
    """
    s = _service()
    content_text = s._sanitize_message_content("assistant", content)
    if not content_text:
        return [item for item in list(items or []) if isinstance(item, dict)]
    merged = [dict(item) for item in list(items or []) if isinstance(item, dict)]

    final_index = next(
        (index for index, item in enumerate(merged) if _is_session_turn_final_answer_item(item)),
        -1,
    )
    content_key = s._assistant_projection_text_key(content_text)
    commentary_keys = [
        key
        for item in merged
        if _is_session_turn_commentary_item(item)
        if (key := s._assistant_projection_text_key(s._sanitize_message_content(
            "assistant", item.get("text") or item.get("summary") or "",
        )))
    ]
    # Capture can accumulate several model preambles across tool batches.
    # Their concatenation is still commentary, including an earlier temporary
    # answer that was projected before the journal classified those segments.
    commentary_covers_content = bool(content_key) and any(
        content_key == key or (len(content_key) >= 24 and content_key in key)
        for key in [*commentary_keys, "".join(commentary_keys)]
        if key
    )
    if commentary_covers_content and (
        final_index < 0 or not _is_committed_session_turn_final_answer_item(merged[final_index])
    ):
        return [item for index, item in enumerate(merged) if index != final_index]

    if final_index >= 0:
        final_item = merged[final_index]
        if _is_committed_session_turn_final_answer_item(final_item):
            # Committed journal final answer remains the sole authority. Some
            # providers commit their last commentary segment again as the final
            # answer; keep the answer and remove only that exact duplicate.
            final_text_key = s._assistant_projection_text_key(
                final_item.get("text") or final_item.get("summary") or ""
            )
            if not final_text_key:
                return merged
            return [
                item
                for index, item in enumerate(merged)
                if index == final_index
                or not (
                    _is_session_turn_commentary_item(item)
                    and s._assistant_projection_text_key(
                        item.get("text") or item.get("summary") or ""
                    )
                    == final_text_key
                )
            ]
        item_text = str(final_item.get("text") or "").strip()
        if (
            len(content_text) > len(item_text)
            and (
                not item_text
                or content_text.startswith(item_text)
                or item_text in content_text
            )
        ):
            next_item = dict(final_item)
            next_item["text"] = content_text
            next_item["status"] = "completed" if done else "in_progress"
            next_item["provisional"] = not bool(done)
            next_item["terminal"] = bool(done)
            if not str(next_item.get("messageId") or "").strip():
                next_item["messageId"] = str(message_id or "").strip()
            if not str(next_item.get("source") or "").strip():
                next_item["source"] = source
            merged[final_index] = s._compact_codex_record(next_item)
        return merged

    item_id = s._session_turn_agent_message_item_id(session_id, turn_id or "turn")
    sequence = max(
        (int(item.get("sequence") or 0) for item in merged),
        default=0,
    ) + 1
    merged.append(
        s._compact_codex_record(
            {
                "version": 2,
                "id": f"{item_id}:0",
                "itemId": item_id,
                "type": "assistant_message",
                "kind": "assistant_message",
                "channel": "answer",
                "phase": "final_answer",
                "status": "completed" if done else "in_progress",
                "provisional": not bool(done),
                "terminal": bool(done),
                "revision": 0,
                "sequence": sequence,
                "sessionId": str(session_id or "").strip(),
                "turnId": str(turn_id or "").strip(),
                "messageId": str(message_id or "").strip(),
                "source": source,
                "protocol": "session_detail",
                "text": content_text,
            }
        )
    )
    return merged


def _merge_live_tool_start_metadata_into_turn_items(
    items: list[dict[str, Any]],
    codex_transcript: dict[str, Any] | None,
    *,
    session_id: str,
    turn_id: str,
    message_id: str,
    source: str,
) -> list[dict[str, Any]]:
    """Merge executor-only live tool facts into a canonical journal package.

    The journal remains authoritative for item identity, order, and status.  The
    executor start epoch is captured before execution and can arrive only on the
    live tool revision. A just-started call may also be newer than the cached
    journal projection, so append only that missing live call by stable callId.
    """
    s = _service()
    transcript_cells = list((codex_transcript or {}).get("cells") or [])
    live_cell_by_call_id: dict[str, tuple[int, dict[str, Any]]] = {}
    for index, cell in enumerate(transcript_cells, start=1):
        if not isinstance(cell, dict):
            continue
        call_id = str(cell.get("callId") or "").strip()
        if call_id:
            live_cell_by_call_id[call_id] = (index, cell)
    if not live_cell_by_call_id:
        return items

    merged: list[dict[str, Any]] = []
    existing_call_ids: set[str] = set()
    for raw in items:
        item = dict(raw)
        call_id = str(item.get("callId") or "").strip()
        if call_id:
            existing_call_ids.add(call_id)
        live_cell = live_cell_by_call_id.get(call_id, (0, {}))[1]
        exact_start = s._coerce_tool_number(
            live_cell.get("executionStartedAtEpochMs")
            or live_cell.get("execution_started_at_epoch_ms")
        )
        if exact_start is not None and exact_start > 0:
            metadata = dict(item.get("metadata") or {}) if isinstance(item.get("metadata"), dict) else {}
            metadata["executionStartedAtEpochMs"] = exact_start
            item["metadata"] = metadata
        # Live cells measure the completed call; settled journal items carry the
        # same number from tool_result timestamps.  Fill only the gap so the
        # authoritative journal value is never overwritten by a stale cell.
        if s._coerce_tool_number(item.get("durationMs")) is None:
            live_duration = s._coerce_tool_number(cell.get("durationMs") or cell.get("duration_ms"))
            if live_duration is not None:
                item["durationMs"] = live_duration
        if not str(item.get("input") or "").strip():
            live_input = s._session_turn_item_input_from_codex_cell(live_cell)
            if live_input:
                item["input"] = live_input
        merged.append(item)

    for call_id, (index, cell) in live_cell_by_call_id.items():
        if call_id in existing_call_ids:
            continue
        live_item = s._session_turn_item_from_codex_cell(
            session_id=session_id,
            turn_id=turn_id,
            message_id=message_id,
            cell=cell,
            index=index,
            source=source,
        )
        if live_item and str(live_item.get("type") or "").strip() == "tool_call":
            live_item["sequence"] = max(
                s._coerce_nonnegative_int(live_item.get("sequence")),
                max((s._coerce_nonnegative_int(item.get("sequence")) for item in merged), default=0) + 1,
            )
            merged.append(live_item)
    return merged


def _merge_live_reasoning_cells_into_turn_items(
    items: list[dict[str, Any]],
    codex_transcript: dict[str, Any] | None,
    *,
    session_id: str,
    turn_id: str,
    message_id: str,
    source: str,
    order_provenance: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Merge each feedback reasoning segment by stable identity, never as one turn blob."""

    s = _service()
    reasoning_cells = [
        (index, cell)
        for index, cell in enumerate(list((codex_transcript or {}).get("cells") or []), start=1)
        if isinstance(cell, dict) and str(cell.get("kind") or "").strip() == "reasoning_summary"
    ]
    if not reasoning_cells:
        return [item for item in list(items or []) if isinstance(item, dict)], False
    merged = [dict(item) for item in list(items or []) if isinstance(item, dict)]

    next_sequence = max((s._coerce_nonnegative_int(item.get("sequence")) for item in merged), default=0)
    # A frame can replay every previous cell. Index the frame once, counting
    # equal texts so replacing one revision cannot unmask another duplicate.
    positions: dict[str, int] = {}
    texts: Counter[str] = Counter()

    def text_key(item: Mapping[str, Any]) -> str:
        return s._assistant_projection_text_key(item.get("text") or item.get("summary") or "")

    for position, item in enumerate(merged):
        identity = _session_turn_item_identity(item)
        identity = str((order_provenance or {}).get(identity, {}).get("itemId") or identity)
        positions.setdefault(identity, position)
        if _is_session_turn_reasoning_item(item):
            texts[text_key(item)] += 1

    for index, cell in reasoning_cells:
        live_item = s._session_turn_item_from_codex_cell(
            session_id=session_id,
            turn_id=turn_id,
            message_id=message_id,
            cell=cell,
            index=index,
            source=source,
        )
        if not live_item:
            continue
        feedback_sequence = s._coerce_nonnegative_int(cell.get("sequence") or index)
        item_id = f"{s._session_turn_item_base_id(session_id, turn_id)}-reasoning-{feedback_sequence}"
        item_id = str((order_provenance or {}).get(item_id, {}).get("itemId") or item_id)
        live_item["id"] = f"{item_id}:{s._coerce_nonnegative_int(live_item.get('revision'))}"
        live_item["itemId"] = item_id
        live_text = str(live_item.get("text") or live_item.get("summary") or "").strip()
        existing_index = positions.get(item_id, -1)
        if existing_index >= 0:
            existing = merged[existing_index]
            existing_text = str(existing.get("text") or existing.get("summary") or "").strip()
            if (
                s._coerce_nonnegative_int(live_item.get("revision"))
                > s._coerce_nonnegative_int(existing.get("revision"))
                or len(live_text) > len(existing_text)
            ):
                live_item["sequence"] = existing.get("sequence")
                if _is_session_turn_reasoning_item(existing):
                    texts[text_key(existing)] -= 1
                if _is_session_turn_reasoning_item(live_item):
                    texts[text_key(live_item)] += 1
                merged[existing_index] = live_item
            continue
        live_text_key = s._assistant_projection_text_key(live_text)
        if live_text_key and texts[live_text_key]:
            continue
        next_sequence += 1
        live_item["sequence"] = next_sequence
        positions.setdefault(item_id, len(merged))
        if _is_session_turn_reasoning_item(live_item):
            texts[live_text_key] += 1
        merged.append(live_item)
    return merged, True


# Statistics snapshots feed only ``_session_runtime_metrics`` (context size,
# tool-call count, provider cache aggregates). Re-projecting full v3 turn items
# for every historical assistant message built large metadata/diagnostic
# dictionaries, canonical copies and cache snapshots that the metrics never
# read. The compact path keeps the same journal source, live content/thought
# merges, canonical type/text extraction and coalescing identity, but emits
# only the fields the metric fold consumes.
_STATISTICS_TURN_ITEM_SOURCE_KEYS = frozenset(
    {
        "type",
        "kind",
        "channel",
        "phase",
        "status",
        "provisional",
        "terminal",
        "sequence",
        "revision",
        "itemId",
        "id",
        "callId",
        "toolName",
        "title",
        "summary",
        "input",
        "output",
        "text",
        "messageId",
        "source",
    }
)


def _compact_statistics_source_item(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: item[key]
        for key in _STATISTICS_TURN_ITEM_SOURCE_KEYS
        if key in item
    }


def _compact_canonical_item_for_statistics(item: Mapping[str, Any]) -> dict[str, Any]:
    """Reduce an already-canonical v3 item to metric-relevant fields."""

    compact: dict[str, Any] = {}
    for key in ("id", "itemId", "type", "sequence", "text", "summary", "toolName", "input", "output"):
        value = item.get(key)
        if value not in (None, ""):
            compact[key] = value
    return compact


def _compact_canonicalize_session_turn_items_for_statistics(
    items: list[dict[str, Any]] | None,
    *,
    session_id: str,
    turn_id: str,
    order_provenance: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Metric-only counterpart of ``_canonicalize_session_turn_items_for_protocol``.

    Preserves item identity (``itemId``/``id``), resolved protocol type, the
    sanitized display-length fields and the same ordering/sequence derivation;
    everything else in the v3 DTO is omitted because the statistics fold never
    reads it. Coalescing still sees the same identity keys and length-bearing
    values as the full path.
    """

    s = _service()
    canonical: list[dict[str, Any]] = []
    for index, raw in enumerate(items or []):
        if not isinstance(raw, dict):
            continue
        raw_type = str(raw.get("type") or raw.get("kind") or "status").strip().lower()
        item_type = _SESSION_TURN_ITEM_TYPE_ALIASES.get(raw_type, raw_type)
        if item_type not in _SESSION_TURN_ITEM_TYPES:
            item_type = "status"
        item_id = str(raw.get("itemId") or raw.get("id") or "").strip()
        if not item_id:
            item_id = f"{s._session_turn_item_base_id(session_id, turn_id or 'turn')}-{index + 1}"
        origin = (order_provenance or {}).get(item_id) or (order_provenance or {}).get(
            f"call:{str(raw.get('callId') or '').strip()}"
        )
        if origin:
            item_id = str(origin.get("itemId") or item_id)
        revision = max(0, int(raw.get("revision") or 0))
        text = s._sanitize_message_content(
            "assistant",
            raw.get("text") or raw.get("summary") or raw.get("title") or "",
        )
        compact: dict[str, Any] = {
            "id": f"{item_id}:{revision}",
            "itemId": item_id,
            "type": item_type,
            "sequence": max(0, int(raw.get("sequence") or index + 1)),
        }
        summary = str(raw.get("summary") or "").strip()
        if summary:
            compact["summary"] = summary
        if item_type == "tool_call":
            compact["toolName"] = str(raw.get("toolName") or raw.get("title") or "tool").strip()
            input_text = str(raw.get("input") or "").strip()
            if input_text:
                compact["input"] = input_text
            if text:
                compact["output"] = text
        elif item_type != "retry" and text:
            # The full protocol carries reason (not text) for retries;
            # metrics never count retry text, so keep the same zero shape.
            compact["text"] = text
        canonical.append(compact)
    return sorted(
        canonical,
        key=lambda item: (int(item.get("sequence") or 0), str(item.get("itemId") or "")),
    )


def _build_session_statistics_turn_items_projection(
    *,
    session_id: str,
    turn_id: str,
    message_id: str,
    content: Any = "",
    thought: Any = "",
    mental_snapshot: Mapping[str, Any] | None = None,
    done: bool = False,
    source: str = "session_detail",
    metadata: Mapping[str, Any] | None = None,
    stage: Any = "",
    journal_projection: _SessionJournalProjection | None = None,
) -> list[dict[str, Any]]:
    """Project compact turn items with full-path metric equivalence."""

    s = _service()
    if journal_projection is not None and journal_projection.session_id != session_id:
        raise ValueError("Journal projection belongs to a different session")
    normalized_metadata = dict(metadata or {})
    normalized_turn_id = str(
        turn_id
        or normalized_metadata.get("turnId")
        or normalized_metadata.get("turn_id")
        or ""
    ).strip()
    normalized_message_id = str(message_id or "").strip()
    metadata_kind = str(normalized_metadata.get("kind") or "").strip()
    fallback_required = (
        not normalized_turn_id
        or metadata_kind in {"context_compression_marker", "turn_error"}
        or normalized_metadata.get("providerFailure") is True
    )
    if not fallback_required:
        if journal_projection is None:
            journal_projection = _SessionJournalProjection(session_id)
        canonical_items, order_provenance = journal_projection.for_turn_statistics(
            session_id,
            normalized_turn_id,
        )
        response_origin = order_provenance.get("latest:agent_message")
        if response_origin:
            order_provenance[s._session_turn_agent_message_item_id(session_id, normalized_turn_id)] = response_origin
            if not done and source in {"assistant_delta", "session_live_overlay"}:
                offset = s._coerce_nonnegative_int(response_origin.get("contentOffset"))
                content = str(content or "")[offset:]
        if canonical_items:
            source_items = [
                _compact_statistics_source_item(item)
                for item in canonical_items
                if isinstance(item, dict)
            ]
            merged = _merge_live_content_into_turn_items(
                source_items,
                session_id=session_id,
                turn_id=normalized_turn_id,
                message_id=normalized_message_id,
                content=content,
                done=done,
                source=source,
            )
            # The statistics path never carries a codex transcript, so
            # reasoning-cell merges are absent and the aggregate thought bridge
            # always applies (matching the full builder's no-cells branch).
            merged = _merge_live_thought_into_turn_items(
                merged,
                session_id=session_id,
                turn_id=normalized_turn_id,
                message_id=normalized_message_id,
                thought=thought,
                done=done,
                source=source,
                stage=stage,
            )
            return _compact_canonicalize_session_turn_items_for_statistics(
                merged,
                session_id=session_id,
                turn_id=normalized_turn_id,
                order_provenance=order_provenance,
            )
    full_items = s._build_session_turn_items_projection(
        session_id=session_id,
        turn_id=turn_id,
        message_id=message_id,
        content=content,
        thought=thought,
        mental_snapshot=mental_snapshot,
        done=done,
        source=source,
        metadata=normalized_metadata,
        stage=stage,
        journal_projection=journal_projection,
    )
    return [
        _compact_canonical_item_for_statistics(item)
        for item in full_items
        if isinstance(item, dict)
    ]


def _build_session_turn_items_projection(
    *,
    session_id: str,
    turn_id: str,
    message_id: str,
    content: Any = "",
    thought: Any = "",
    mental_snapshot: Mapping[str, Any] | None = None,
    codex_transcript: dict[str, Any] | None = None,
    done: bool = False,
    source: str = "assistant_delta",
    metadata: Mapping[str, Any] | None = None,
    stage: Any = "",
    journal_projection: _SessionJournalProjection | None = None,
) -> list[dict[str, Any]]:
    """Project SessionTurnItem v2 for a turn.

    Prefer journal assistant_item_committed records (canonical). Fall back to a
    deterministic final_answer item from content so window/detail always have a
    single UI source of truth for the committed body.
    """
    s = _service()
    if journal_projection is not None and journal_projection.session_id != session_id:
        raise ValueError("Journal projection belongs to a different session")
    normalized_metadata = dict(metadata or {})
    normalized_turn_id = str(
        turn_id
        or normalized_metadata.get("turnId")
        or normalized_metadata.get("turn_id")
        or ""
    ).strip()
    normalized_message_id = str(message_id or "").strip()
    if str(normalized_metadata.get("kind") or "").strip() == "context_compression_marker":
        marker_status = str(normalized_metadata.get("status") or "").strip()
        marker_title = str(normalized_metadata.get("title") or "").strip()
        marker_detail = str(normalized_metadata.get("detail") or "").strip()
        event_id = str(normalized_metadata.get("eventId") or "").strip()
        item_id = (
            f"{s._session_turn_item_base_id(session_id, normalized_turn_id or 'context-compression')}"
            f"-context-compression-{event_id or marker_status or 'marker'}"
        )
        return _canonicalize_session_turn_items_for_protocol(
            [
                {
                    "id": item_id,
                    "itemId": item_id,
                    "version": 2,
                    "sessionId": session_id,
                    "turnId": normalized_turn_id,
                    "messageId": normalized_message_id,
                    "type": "status",
                    "status": "failed" if marker_status == "failed_preserved" else "completed",
                    "revision": 0,
                    "sequence": 1,
                    "terminal": True,
                    "code": f"context_compression_{marker_status or 'marker'}",
                    "title": marker_title or "上下文压缩",
                    "text": marker_detail or marker_title or "上下文压缩状态已更新",
                    "diagnosticSummary": {
                        "kind": "context_compression_marker",
                        "status": marker_status or "marker",
                    },
                    "metadata": normalized_metadata,
                    "source": source,
                }
            ],
            session_id=session_id,
            turn_id=normalized_turn_id,
        )
    # Require turn_id for journal projection so we never return other turns' items.
    order_provenance: dict[str, dict[str, Any]] = {}
    if normalized_turn_id:
        from .turn_steer import display_item_order_provenance

        if journal_projection is None:
            journal_events = s._load_session_conversation_events_cached(str(session_id or "").strip())
            order_provenance = display_item_order_provenance(journal_events, normalized_turn_id)
            canonical_items = s.conversation_turn_items_from_events(journal_events, turn_id=normalized_turn_id)
        else:
            canonical_items, order_provenance = journal_projection.for_turn(session_id, normalized_turn_id)
        response_origin = order_provenance.get("latest:agent_message")
        if response_origin:
            order_provenance[s._session_turn_agent_message_item_id(session_id, normalized_turn_id)] = response_origin
            # Capture content is cumulative across requests. Only the current
            # native response segment may inhabit its temporary display item.
            if not done and source in {"assistant_delta", "session_live_overlay"}:
                offset = s._coerce_nonnegative_int(response_origin.get("contentOffset"))
                content = str(content or "")[offset:]
        if canonical_items:
            working_items = list(canonical_items)
            if codex_transcript:
                working_items = _merge_live_tool_start_metadata_into_turn_items(
                    working_items,
                    codex_transcript,
                    session_id=session_id,
                    turn_id=normalized_turn_id,
                    message_id=normalized_message_id,
                    source=source,
                )
                working_items, has_reasoning_cells = _merge_live_reasoning_cells_into_turn_items(
                    working_items,
                    codex_transcript,
                    session_id=session_id,
                    turn_id=normalized_turn_id,
                    message_id=normalized_message_id,
                    source=source,
                    order_provenance=order_provenance,
                )
            else:
                has_reasoning_cells = False
            # Retire the aggregate fallback only after live journal replay has
            # aligned with its persisted item; otherwise a removed fallback
            # can be appended again from codex_transcript. Never compare text.
            aggregate_id = f"{s._session_turn_item_base_id(session_id, normalized_turn_id)}-reasoning"
            if any(
                _session_turn_item_identity(item) != aggregate_id
                and _is_session_turn_reasoning_item(item)
                and str(item.get("text") or item.get("summary") or "").strip()
                for item in working_items
            ):
                working_items = [
                    item for item in working_items
                    if _session_turn_item_identity(item) != aggregate_id
                ]
            merged = _merge_live_content_into_turn_items(
                working_items,
                session_id=session_id,
                turn_id=normalized_turn_id,
                message_id=normalized_message_id,
                content=content,
                done=done,
                source=source,
            )
            # Legacy sources without segment cells still need the aggregate bridge.
            if not has_reasoning_cells:
                merged = _merge_live_thought_into_turn_items(
                    merged,
                    session_id=session_id,
                    turn_id=normalized_turn_id,
                    message_id=normalized_message_id,
                    thought=thought,
                    done=done,
                    source=source,
                    stage=stage,
                )
            return _canonicalize_session_turn_items_for_protocol(
                merged,
                session_id=session_id,
                turn_id=normalized_turn_id,
                order_provenance=order_provenance,
            )
    if (
        str(normalized_metadata.get("kind") or "").strip() == "turn_error"
        or normalized_metadata.get("providerFailure") is True
    ):
        return _canonicalize_session_turn_items_for_protocol(
            [
                s._build_terminal_error_turn_item(
                    session_id=session_id,
                    turn_id=normalized_turn_id,
                    message_id=message_id,
                    content=content,
                    metadata=normalized_metadata,
                )
            ],
            session_id=session_id,
            turn_id=normalized_turn_id,
            order_provenance=order_provenance,
        )
    if not normalized_message_id:
        return []
    transcript_cells = list((codex_transcript or {}).get("cells") or [])
    has_transcript_reasoning = any(
        isinstance(cell, dict) and str(cell.get("kind") or "").strip() == "reasoning_summary"
        for cell in transcript_cells
    )
    content_text = s._sanitize_message_content("assistant", content)
    assistant_markdown_text = s._session_turn_assistant_markdown_text(transcript_cells)
    thought_text = s._sanitize_message_content("assistant", thought)
    items: list[dict[str, Any]] = []
    # Prefer explicit final_answer cells from transcript over raw content when present.
    final_cell_text = ""
    for cell in transcript_cells:
        if not isinstance(cell, dict):
            continue
        if str(cell.get("kind") or "").strip() != "assistant_markdown":
            continue
        phase = str(cell.get("phase") or "").strip().lower()
        if phase == "commentary" or phase == "interim":
            continue
        text = str(cell.get("text") or cell.get("markdown") or "").strip()
        if phase == "final_answer" or cell.get("terminal") is True:
            final_cell_text = text
            break
        if not final_cell_text and text:
            final_cell_text = text
    agent_text = content_text or final_cell_text or assistant_markdown_text
    if agent_text:
        item_id = s._session_turn_agent_message_item_id(session_id, normalized_turn_id or "turn")
        items.append(
            s._compact_codex_record(
                {
                    "version": 2,
                    "id": f"{item_id}:0",
                    "itemId": item_id,
                    "type": "assistant_message",
                    "kind": "assistant_message",
                    "channel": "answer",
                    "phase": "final_answer",
                    "status": "completed" if done else "in_progress",
                    "provisional": not bool(done),
                    "terminal": bool(done),
                    "revision": 0,
                    "sequence": 1,
                    "sessionId": str(session_id or "").strip(),
                    "turnId": normalized_turn_id,
                    "messageId": normalized_message_id,
                    "source": source,
                    "protocol": "session_detail",
                    "text": agent_text,
                }
            )
        )
    if thought_text and not has_transcript_reasoning:
        reasoning_id = f"{s._session_turn_item_base_id(session_id, normalized_turn_id or 'turn')}-reasoning"
        items.append(
            s._compact_codex_record(
                {
                    "version": 2,
                    "id": f"{reasoning_id}:0",
                    "itemId": reasoning_id,
                    "type": "reasoning",
                    "kind": "reasoning",
                    "channel": "analysis",
                    "phase": "reasoning",
                    "status": "completed"
                    if (done or _session_turn_stage_past_thinking(stage) or bool(agent_text))
                    else "in_progress",
                    "provisional": not bool(done),
                    "terminal": False,
                    "revision": 0,
                    "sequence": 0,
                    "sessionId": str(session_id or "").strip(),
                    "turnId": normalized_turn_id,
                    "messageId": normalized_message_id,
                    "source": source,
                    "protocol": "session_detail",
                    "text": thought_text,
                }
            )
        )
    normalized_mental_snapshot = s._normalize_mental_snapshot(mental_snapshot)
    if normalized_mental_snapshot is not None:
        mental_item_id = f"{s._session_turn_item_base_id(session_id, normalized_turn_id or 'turn')}-mental"
        mental_summary = s._sanitize_message_content(
            "assistant",
            normalized_mental_snapshot.get("summary")
            or normalized_mental_snapshot.get("feeling")
            or normalized_mental_snapshot.get("whisper")
            or normalized_mental_snapshot.get("mood")
            or "Mental state updated.",
        )
        items.append(
            s._compact_codex_record(
                {
                    "version": 2,
                    "id": f"{mental_item_id}:0",
                    "itemId": mental_item_id,
                    "type": "status",
                    "kind": "status",
                    "code": "mental_snapshot",
                    "title": "Mental state",
                    "status": "completed" if done else "running",
                    "provisional": not bool(done),
                    "terminal": False,
                    "revision": 0,
                    "sequence": 1,
                    "sessionId": str(session_id or "").strip(),
                    "turnId": normalized_turn_id,
                    "messageId": normalized_message_id,
                    "source": source,
                    "protocol": "session_detail",
                    "text": mental_summary,
                    "mentalSnapshot": normalized_mental_snapshot,
                }
            )
        )
    for index, cell in enumerate(transcript_cells, start=1):
        if not isinstance(cell, dict):
            continue
        cell_kind = str(cell.get("kind") or "").strip()
        # A stream tail was only a renderer placeholder for the retired
        # transcript envelope.  The running status item is the authoritative
        # progress signal now, so emitting both would show duplicate spinners.
        if cell_kind == "stream_tail":
            continue
        item = s._session_turn_item_from_codex_cell(
            session_id=session_id,
            turn_id=normalized_turn_id,
            message_id=normalized_message_id,
            cell=cell,
            index=index,
            source=source,
        )
        if item:
            if cell_kind == "reasoning_summary":
                feedback_sequence = s._coerce_nonnegative_int(cell.get("sequence") or index)
                item_id = (
                    f"{s._session_turn_item_base_id(session_id, normalized_turn_id or 'turn')}"
                    f"-reasoning-{feedback_sequence}"
                )
                item["id"] = f"{item_id}:{s._coerce_nonnegative_int(item.get('revision'))}"
                item["itemId"] = item_id
            # Promote legacy cell-derived rows to v2 identity when missing.
            if not item.get("version"):
                item["version"] = 2
            if not item.get("itemId"):
                item["itemId"] = str(item.get("id") or f"{normalized_message_id}-cell-{index}")
            if not item.get("kind"):
                item["kind"] = str(item.get("type") or "tool_call")
            items.append(item)
    return _canonicalize_session_turn_items_for_protocol(
        items,
        session_id=session_id,
        turn_id=normalized_turn_id,
        order_provenance=order_provenance,
    )


_SESSION_TURN_ITEM_TYPE_ALIASES = {
    "assistant_message": "agent_message",
    "assistant_text": "agent_message",
    "commentary": "agent_message",
    "analysis": "reasoning",
    "thought": "reasoning",
    "tool_result": "tool_call",
    "tool": "tool_call",
    "tool_call_started": "tool_call",
    "retrying": "retry",
    "model_retry": "retry",
}
_SESSION_TURN_ITEM_TYPES = frozenset(
    {"agent_message", "reasoning", "tool_call", "retry", "status", "error"}
)


def _canonicalize_session_turn_items_for_protocol(
    items: list[dict[str, Any]] | None,
    *,
    session_id: str,
    turn_id: str,
    order_provenance: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Emit the v3 SessionTurnItem algebra and discard v2 renderer aliases.

    Journal and live-output internals may use richer records while executing a
    turn.  The session DTO is intentionally narrower: it has one revisioned
    item list, not parallel content/thought/timeline/transcript projections.
    """
    s = _service()
    canonical: list[dict[str, Any]] = []
    for index, raw in enumerate(items or []):
        if not isinstance(raw, dict):
            continue
        raw_type = str(raw.get("type") or raw.get("kind") or "status").strip().lower()
        item_type = _SESSION_TURN_ITEM_TYPE_ALIASES.get(raw_type, raw_type)
        if item_type not in _SESSION_TURN_ITEM_TYPES:
            item_type = "status"
        raw_status = str(raw.get("status") or "").strip().lower()
        raw_semantic_status = str(
            raw.get("semanticStatus") or raw.get("semantic_status") or ""
        ).strip().lower()
        semantic_status = raw_semantic_status or ("degraded" if raw_status == "degraded" else "")
        if item_type == "tool_call" and raw_status in {"cancelled", "canceled", "interrupted"}:
            # The four-value status says the call settled; its business result
            # remains cancelled, which is neither failure nor success.
            semantic_status = "cancelled"
        status = {
            "in_progress": "running",
            "streaming": "running",
            "done": "completed",
            # Degraded is a semantic warning on a finished call, not a failure;
            # keep the four-value status algebra and carry the warning on
            # semanticStatus so the transcript can show it as degraded.
            "degraded": "completed",
            "error": "failed",
        }.get(raw_status, raw_status)
        if item_type == "tool_call" and semantic_status == "cancelled" and raw_status in {"cancelled", "canceled", "interrupted"}:
            status = "completed"
        if status not in {"pending", "running", "completed", "failed"}:
            status = "completed" if raw.get("terminal") is True else "running"
        item_id = str(raw.get("itemId") or raw.get("id") or "").strip()
        if not item_id:
            item_id = f"{s._session_turn_item_base_id(session_id, turn_id or 'turn')}-{index + 1}"
        origin = (order_provenance or {}).get(item_id) or (order_provenance or {}).get(
            f"call:{str(raw.get('callId') or '').strip()}"
        )
        if origin:
            item_id = str(origin.get("itemId") or item_id)
        revision = max(0, int(raw.get("revision") or 0))
        text = s._sanitize_message_content(
            "assistant",
            raw.get("text") or raw.get("summary") or raw.get("title") or "",
        )
        raw_item_metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
        metadata = {
            key: value
            for key, value in raw.items()
            if key not in {
                "id", "itemId", "version", "type", "kind", "status", "revision", "sequence",
                "sessionId", "turnId", "messageId", "channel", "phase", "protocol", "provisional",
                "terminal", "callId", "toolName", "title", "summary", "text", "diagnosticSummary",
                "source", "sourceCellId", "sourceCellKind", "sourceItemId", "metadata", "code",
                "input", "output", "createdAt", "updatedAt", "semanticStatus",
                "durationMs", "error", "contentTruncated", "contentLength",
            }
        }
        if raw_item_metadata:
            metadata = {**raw_item_metadata, **metadata}
        if origin and int(origin.get("orderSequence") or 0) > 0:
            metadata["orderSequence"] = int(origin["orderSequence"])
        item: dict[str, Any] = {
            "id": f"{item_id}:{revision}",
            "itemId": item_id,
            "version": 3,
            "sessionId": str(raw.get("sessionId") or session_id).strip(),
            "turnId": str(raw.get("turnId") or turn_id).strip(),
            "type": item_type,
            "status": status,
            "revision": revision,
            "sequence": max(0, int(raw.get("sequence") or index + 1)),
            "createdAt": str(raw.get("createdAt") or "").strip() or None,
            "updatedAt": str(raw.get("updatedAt") or "").strip() or None,
            "terminal": bool(raw.get("terminal")) or status in {"completed", "failed"},
            "title": str(raw.get("title") or "").strip() or None,
            "summary": str(raw.get("summary") or "").strip() or None,
            "diagnosticSummary": dict(raw.get("diagnosticSummary") or {}) if isinstance(raw.get("diagnosticSummary"), dict) else None,
            "metadata": metadata or None,
        }
        if raw.get("contentTruncated") is True:
            item["contentTruncated"] = True
            content_length = s._coerce_nonnegative_int(raw.get("contentLength"))
            if content_length > 0:
                item["contentLength"] = content_length
        if item_type == "agent_message":
            item["phase"] = "commentary" if str(raw.get("phase") or "").strip().lower() in {"commentary", "interim"} else "final_answer"
            item["text"] = text
        elif item_type == "reasoning":
            item["text"] = text
        elif item_type == "tool_call":
            item["callId"] = str(raw.get("callId") or item_id).strip()
            item["toolName"] = str(raw.get("toolName") or raw.get("title") or "tool").strip()
            item["input"] = str(raw.get("input") or "").strip() or None
            item["output"] = text or None
            item["semanticStatus"] = semantic_status or None
            # Tool cost and structured failure are first-class wire facts; the
            # journal derives them from event timestamps, live cells carry the
            # capture-measured numbers.  None values are compacted away.
            item["durationMs"] = s._coerce_tool_number(
                raw.get("durationMs") or raw.get("duration_ms")
            )
            raw_error = raw.get("error") if isinstance(raw.get("error"), dict) else {}
            error_code = s.trim_lines(str(raw_error.get("code") or ""), max_lines=1)
            error_message = s.trim_lines(str(raw_error.get("message") or ""), max_lines=4)
            if status == "failed" and error_code and error_message:
                item["error"] = {"code": error_code, "message": error_message}
        elif item_type == "retry":
            item["attempt"] = max(1, int(raw.get("attempt") or raw.get("iteration") or 1))
            item["targetItemId"] = str(raw.get("targetItemId") or raw.get("sourceItemId") or item_id).strip()
            item["reason"] = text
        else:
            item["code"] = str(raw.get("code") or raw.get("name") or raw.get("title") or item_type).strip()
            item["text"] = text
        canonical.append(s._compact_codex_record(item))
    # A fallback final answer is synthesized before legacy tool cells are
    # converted.  Keep the visual/event order truthful: process items precede
    # the terminal answer even when that old source did not carry a sequence.
    process_max_sequence = max(
        (
            int(item.get("sequence") or 0)
            for item in canonical
            if item.get("type") != "agent_message"
        ),
        default=0,
    )
    final_answer_offset = 0
    for item in canonical:
        if item.get("type") != "agent_message" or item.get("phase") != "final_answer":
            continue
        if int(item.get("sequence") or 0) <= process_max_sequence:
            final_answer_offset += 1
            item["sequence"] = process_max_sequence + final_answer_offset
    return sorted(canonical, key=lambda item: (int(item.get("sequence") or 0), str(item.get("itemId") or "")))


# ZCode turnHeader 对齐（参考仓 rows.ts turnHeaderRowSchema）：轮级 state/工时
# 以附加字段投影在 assistant 消息 envelope 上，不改既有 DTO 契约。只消费
# journal 终态事件与 work-run 快照这些已有权威数据，不改其写入。
def _assistant_turn_header_terminal_event_types() -> set[str]:
    s = _service()
    return {s.EVENT_TURN_COMPLETED, s.EVENT_TURN_FAILED, s.EVENT_TURN_INTERRUPTED}


_ASSISTANT_TURN_HEADER_INDEX_CACHE_MAX_ENTRIES = 4
_ASSISTANT_TURN_HEADER_INDEX_CACHE_LOCK = threading.Lock()
_ASSISTANT_TURN_HEADER_INDEX_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}


def _assistant_turn_header_index(session_id: str) -> dict[str, tuple[str, str, str]]:
    """Event-derived ``turnId -> (startedAt, endedAt, terminalStatus)`` index.

    ``_normalize_messages`` asks for one header per assistant turn. Scanning
    the full journal per turn made a 12k-event / 168-turn ledger quadratic
    (~1.9 s of a 2.7 s projection in 2026-11). One scan per ledger revision is
    enough: turn boundaries only come from journal events here; the work-run
    snapshot stays a per-call fallback in the caller.
    """

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return {}
    events = s._load_session_conversation_events_cached(normalized_session_id)
    if not events:
        return {}
    revision = (
        len(events),
        str(getattr(events[0], "event_id", "") or ""),
        str(getattr(events[-1], "event_id", "") or ""),
    )
    cache_key = (normalized_session_id, revision)
    now = time.monotonic()
    with _ASSISTANT_TURN_HEADER_INDEX_CACHE_LOCK:
        cached = _ASSISTANT_TURN_HEADER_INDEX_CACHE.get(cache_key)
        if cached is not None:
            cached["last_access"] = now
            index = cached.get("index")
            return index if isinstance(index, dict) else {}
    terminal_event_types = _assistant_turn_header_terminal_event_types()
    index: dict[str, tuple[str, str, str]] = {}
    for event in events:
        turn_id = str(getattr(event, "turn_id", "") or "").strip()
        if not turn_id:
            continue
        event_type = str(getattr(event, "event_type", "") or "").strip()
        if event_type != s.EVENT_TURN_STARTED and event_type not in terminal_event_types:
            continue
        timestamp = str(getattr(event, "timestamp", "") or "").strip()
        started_at, ended_at, terminal_status = index.get(turn_id, ("", "", ""))
        if event_type == s.EVENT_TURN_STARTED:
            if not started_at:
                started_at = timestamp
        else:
            terminal_status = str(getattr(event, "status", "") or "").strip().lower()
            if timestamp:
                ended_at = timestamp
        index[turn_id] = (started_at, ended_at, terminal_status)
    with _ASSISTANT_TURN_HEADER_INDEX_CACHE_LOCK:
        _ASSISTANT_TURN_HEADER_INDEX_CACHE[cache_key] = {
            "index": index,
            "last_access": now,
        }
        while len(_ASSISTANT_TURN_HEADER_INDEX_CACHE) > _ASSISTANT_TURN_HEADER_INDEX_CACHE_MAX_ENTRIES:
            oldest_key = min(
                _ASSISTANT_TURN_HEADER_INDEX_CACHE,
                key=lambda key: float(
                    _ASSISTANT_TURN_HEADER_INDEX_CACHE.get(key, {}).get("last_access") or 0.0
                ),
            )
            _ASSISTANT_TURN_HEADER_INDEX_CACHE.pop(oldest_key, None)
    return index


def _reset_assistant_turn_header_index_cache() -> None:
    with _ASSISTANT_TURN_HEADER_INDEX_CACHE_LOCK:
        _ASSISTANT_TURN_HEADER_INDEX_CACHE.clear()


def _assistant_turn_header_fields(
    session_id: str,
    turn_id: str,
    *,
    streaming: bool = False,
    fallback_status: str = "",
) -> dict[str, Any]:
    """Project the turn-level work header (state/startedAt/endedAt/activeMs).

    - ``turnStartedAt``/``turnEndedAt``: journal ``turn_started`` / terminal
      event instants, falling back to the chat_turn work-run snapshot.
    - ``turnState``: terminal status vocabulary mapped onto ZCode's four-state
      algebra (running | completed | failed | interrupted).
    - ``turnActiveMs``: end−start of the worked span.  The durable ledger does
      not record wait segments (queue/permission waits carry no boundaries
      today), so this currently equals the span; once writers record wait
      boundaries this projection refines without a wire change.
    """

    s = _service()
    normalized_turn_id = str(turn_id or "").strip()
    if not normalized_turn_id:
        return {}
    try:
        started_at, ended_at, terminal_status = _assistant_turn_header_index(
            str(session_id or "").strip()
        ).get(normalized_turn_id, ("", "", ""))
    except Exception:
        started_at = ""
        ended_at = ""
        terminal_status = ""
    work_run: dict[str, Any] = {}
    try:
        snapshot = s._WORK_RUN_STORE.load_snapshot("chat_turn", normalized_turn_id)
        if isinstance(snapshot, dict):
            work_run = snapshot
    except Exception:
        work_run = {}
    if not started_at:
        started_at = str(work_run.get("startedAt") or "").strip()
    if not ended_at:
        ended_at = str(work_run.get("finishedAt") or work_run.get("endedAt") or "").strip()
    outcome = activity_outcome(terminal_status)
    state = "unknown"
    if not terminal_status:
        if streaming or work_run_has_execution(work_run) or execution_owns_turn(fallback_status):
            state = "running"
        else:
            outcome = activity_outcome(fallback_status)
    if outcome:
        state = "completed" if outcome == "completed" else "failed" if outcome == "failed" else "interrupted"
    header: dict[str, Any] = {"turnState": state}
    if started_at:
        header["turnStartedAt"] = started_at
    if ended_at:
        header["turnEndedAt"] = ended_at
    if state != "running":
        started_parsed = parse_timestamp_utc(started_at)
        ended_parsed = parse_timestamp_utc(ended_at)
        if started_parsed is not None and ended_parsed is not None and ended_parsed >= started_parsed:
            header["turnActiveMs"] = max(0, int((ended_parsed - started_parsed).total_seconds() * 1000))
    return header


def _slim_session_turn_item_input(raw_input: str, *, max_chars: int = 12000) -> str:
    """Trim oversized canonical tool input JSON without breaking its shape."""
    s = _service()
    try:
        parsed = json.loads(str(raw_input or ""))
    except (TypeError, ValueError):
        return ""
    if not isinstance(parsed, dict) or not parsed:
        return ""
    for key, value in parsed.items():
        if isinstance(value, str) and len(value) > 4000:
            parsed[key] = f"{value[:3999].rstrip()}…"
    serialized = json.dumps(parsed, ensure_ascii=False)
    return serialized if len(serialized) <= max_chars else ""


def _slim_session_turn_items_for_window_payload(
    items: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Keep turn-item semantics for window payloads; only trim heavy tool text.

    Final-answer and non-commentary assistant text must stay complete so the UI
    has a single authoritative body without length heuristics.

    Tool results are the content users open tool cards for; a 400-char slice
    gets eaten by the result header lines alone (e.g. grep prints regex/dir
    lines before matches), which made search output invisible in the chat UI.
    Tool text keeps a larger bounded cap instead.
    """
    s = _service()
    slim_items: list[dict[str, Any]] = []
    for item in list(items or []):
        if not isinstance(item, dict):
            continue
        next_item = dict(item)
        kind = str(next_item.get("kind") or next_item.get("type") or "").strip().lower()
        phase = str(next_item.get("phase") or "").strip().lower()
        keep_full_text = (
            kind in {"assistant_message", "agent_message"}
            and phase != "commentary"
            and phase != "interim"
        ) or phase == "final_answer" or next_item.get("terminal") is True
        text_cap = 4000 if kind in {"tool_call", "tool_result"} else 400
        for field in ("text", "summary", "title"):
            value = next_item.get(field)
            if not isinstance(value, str) or not value.strip():
                continue
            if keep_full_text and field == "text":
                continue
            if len(value) > text_cap:
                next_item[field] = f"{value[:text_cap]}…"
        # `input` carries the canonical tool arguments (including bounded patch
        # text). Keep it JSON-valid while trimming oversized diff payloads.
        raw_input = next_item.get("input")
        if isinstance(raw_input, str) and len(raw_input) > 12000:
            next_item["input"] = s._slim_session_turn_item_input(raw_input)
        # Drop unbounded diagnostic blobs from window payloads.
        diagnostic = next_item.get("diagnosticSummary")
        if isinstance(diagnostic, dict) and len(json.dumps(diagnostic, ensure_ascii=False)) > 1200:
            next_item["diagnosticSummary"] = {
                key: diagnostic[key]
                for key in (
                    "reasonCode",
                    "reasonSummary",
                    "httpStatus",
                    "providerErrorType",
                    "provider",
                    "model",
                    "eventCode",
                    "traceId",
                )
                if key in diagnostic
            }
        compact = s._compact_codex_record(next_item)
        if compact:
            slim_items.append(compact)
    return slim_items



def _build_codex_transcript_from_turn_items(*args, **kwargs):
    from core.web.services.session import projection_codex_transcript as _m
    return _m._build_codex_transcript_from_turn_items(*args, **kwargs)


def _build_window_final_answer_transcript(*args, **kwargs):
    from core.web.services.session import projection_codex_transcript as _m
    return _m._build_window_final_answer_transcript(*args, **kwargs)


def _slim_codex_transcript_for_window_payload(*args, **kwargs):
    from core.web.services.session import projection_codex_transcript as _m
    return _m._slim_codex_transcript_for_window_payload(*args, **kwargs)


def _build_codex_transcript_projection(*args, **kwargs):
    from core.web.services.session import projection_codex_transcript as _m
    return _m._build_codex_transcript_projection(*args, **kwargs)


def _build_terminal_error_codex_transcript_projection(*args, **kwargs):
    from core.web.services.session import projection_codex_transcript as _m
    return _m._build_terminal_error_codex_transcript_projection(*args, **kwargs)


def _codex_tool_lifecycle_projection_from_source(*args, **kwargs):
    from core.web.services.session import projection_codex_transcript as _m
    return _m._codex_tool_lifecycle_projection_from_source(*args, **kwargs)

def _run_session_cycle_message_projection(
    session_id: str,
    message: dict[str, Any],
    *,
    event: str,
    status: str,
    turn_id: str,
    active_task: dict[str, Any] | None = None,
) -> None:
    s = _service()
    started_at = s._perf_counter()
    outcome = "completed"
    try:
        s._record_session_cycle_message(
            session_id,
            message,
            event=event,
            status=status,
            active_task=active_task,
        )
    except Exception as exc:
        outcome = "failed"
        s._debug_logger.warning(
            f"background session cycle projection failed: {type(exc).__name__}: {exc}",
            tag="CHAT",
        )
    s._record_session_turn_lifecycle_event(
        session_id,
        "cycle_message_projection_finished",
        turn_id=turn_id,
        outcome=outcome,
        fields={
            "durationMs": s._elapsed_ms(started_at),
            "projectionMode": "background_ordered",
            "messageRole": str(message.get("role") or "").strip(),
            "event": str(event or "").strip(),
        },
    )


def _build_session_cache_usage(
    llm_usage: dict[str, Any] | None,
    messages: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    s = _service()
    usage = s._normalize_turn_llm_usage(llm_usage)
    usage_source = str((usage or {}).get("source") or "").strip()
    observed = (
        usage is not None
        and usage_source == "provider_usage"
        and bool(usage.get("cacheUsageObserved"))
    )
    cache_usage_missing_reason = str(
        (usage or {}).get("cacheUsageMissingReason") or ""
    ).strip()
    last_input_tokens = s._coerce_nonnegative_int((usage or {}).get("inputTokens") or 0) if observed else 0
    last_cached_input_tokens = min(
        s._coerce_nonnegative_int((usage or {}).get("cachedInputTokens") or 0),
        last_input_tokens,
    ) if last_input_tokens else 0
    last_cache_creation_input_tokens = min(
        s._coerce_nonnegative_int((usage or {}).get("cacheCreationInputTokens") or 0),
        last_input_tokens,
    ) if last_input_tokens else 0
    last_uncached_input_tokens = (
        s._coerce_nonnegative_int((usage or {}).get("uncachedInputTokens") or 0)
        if observed
        else 0
    )
    if observed and last_input_tokens:
        last_uncached_input_tokens = max(0, last_input_tokens - last_cached_input_tokens)
    turn_input_tokens = last_input_tokens
    turn_cached_input_tokens = last_cached_input_tokens
    turn_cache_creation_input_tokens = last_cache_creation_input_tokens
    turn_uncached_input_tokens = last_uncached_input_tokens
    aggregate = s._aggregate_session_provider_cache_usage(messages or [], fallback_usage=usage)
    aggregate_turn_count = s._coerce_nonnegative_int(aggregate.get("turnCount") or 0)
    if aggregate_turn_count:
        total_input_tokens = s._coerce_nonnegative_int(aggregate.get("inputTokens") or 0)
        total_cached_input_tokens = s._coerce_nonnegative_int(aggregate.get("cachedInputTokens") or 0)
        total_cache_creation_input_tokens = s._coerce_nonnegative_int(aggregate.get("cacheCreationInputTokens") or 0)
        total_uncached_input_tokens = s._coerce_nonnegative_int(aggregate.get("uncachedInputTokens") or 0)
    else:
        total_input_tokens = last_input_tokens
        total_cached_input_tokens = last_cached_input_tokens
        total_cache_creation_input_tokens = last_cache_creation_input_tokens
        total_uncached_input_tokens = last_uncached_input_tokens
    if total_input_tokens and not total_uncached_input_tokens:
        total_uncached_input_tokens = max(0, total_input_tokens - total_cached_input_tokens)
    return {
        "lastInputTokens": last_input_tokens,
        "lastCachedInputTokens": last_cached_input_tokens,
        "lastCacheReadInputTokens": last_cached_input_tokens,
        "lastCacheCreationInputTokens": last_cache_creation_input_tokens,
        "lastUncachedInputTokens": last_uncached_input_tokens,
        "turnInputTokens": turn_input_tokens,
        "turnCachedInputTokens": turn_cached_input_tokens,
        "turnCacheReadInputTokens": turn_cached_input_tokens,
        "turnCacheCreationInputTokens": turn_cache_creation_input_tokens,
        "turnUncachedInputTokens": turn_uncached_input_tokens,
        "turnCacheHitRate": (turn_cached_input_tokens / turn_input_tokens) if turn_input_tokens > 0 else 0.0,
        "totalInputTokens": total_input_tokens,
        "totalCachedInputTokens": total_cached_input_tokens,
        "totalCacheReadInputTokens": total_cached_input_tokens,
        "totalCacheCreationInputTokens": total_cache_creation_input_tokens,
        "totalUncachedInputTokens": total_uncached_input_tokens,
        "totalCacheHitRate": (total_cached_input_tokens / total_input_tokens) if total_input_tokens > 0 else 0.0,
        "totalObservedTurnCount": aggregate_turn_count or (1 if observed else 0),
        "cacheUsageObserved": observed,
        "cacheUsageMissingReason": cache_usage_missing_reason if not observed else "",
        "updatedAt": str((usage or {}).get("recordedAt") or "").strip(),
        "source": "provider_usage" if observed else "not_called" if usage_source == "not_called" else "missing",
    }


def _build_session_cache_composition(
    turn_id: str,
    llm_usage: dict[str, Any] | None,
    *,
    context_composition: dict[str, Any] | None = None,
    average_cache: dict[str, Any] | None = None,
) -> dict[str, Any]:
    s = _service()
    usage = s._normalize_turn_llm_usage(llm_usage)
    if (
        usage is None
        or usage.get("source") != "provider_usage"
        or not bool(usage.get("cacheUsageObserved"))
    ):
        return s._enrich_session_cache_composition(
            {
                "turnId": turn_id,
                "recordedAt": s._now_timestamp(),
                "source": "missing",
                "cacheUsageObserved": False,
                "cacheUsageMissingReason": str(
                    (usage or {}).get("cacheUsageMissingReason")
                    or "provider_cache_usage_missing"
                ).strip(),
            },
            context_composition=context_composition,
            average_cache=average_cache,
        ) or {}
    input_tokens = s._coerce_nonnegative_int(usage.get("inputTokens") or 0)
    cached_tokens = min(s._coerce_nonnegative_int(usage.get("cachedInputTokens") or 0), input_tokens) if input_tokens else 0
    cache_creation_tokens = min(s._coerce_nonnegative_int(usage.get("cacheCreationInputTokens") or 0), input_tokens) if input_tokens else 0
    uncached_tokens = max(0, input_tokens - cached_tokens)
    return s._enrich_session_cache_composition(
        {
            "turnId": turn_id,
            "recordedAt": usage.get("recordedAt") or s._now_timestamp(),
            "source": "provider_usage",
            "cacheUsageObserved": True,
            "cacheUsageMissingReason": "",
            "provider": usage.get("provider") or "",
            "model": usage.get("model") or "",
            "llmModelId": usage.get("llmModelId") or "",
            "promptCacheScope": usage.get("promptCacheScope") or "",
            "promptCachePartition": usage.get("promptCachePartition") or "",
            "inputTokens": input_tokens,
            "cachedInputTokens": cached_tokens,
            "cacheCreationInputTokens": cache_creation_tokens,
            "uncachedInputTokens": uncached_tokens,
            "segments": [
                {"key": "cached", "label": "cached", "tokens": cached_tokens, "status": "hit"},
                {"key": "cache_write", "label": "cache write", "tokens": cache_creation_tokens, "status": "write"},
                {"key": "uncached", "label": "uncached", "tokens": uncached_tokens, "status": "miss"},
            ],
        },
        context_composition=context_composition,
        average_cache=average_cache,
    ) or {}


def _context_window_usage_tokens(usage: dict[str, Any] | None) -> tuple[int, str]:
    """Tokens occupying the context window in the latest model request.

    Codex parity (``codex-rs/tui/src/token_usage.rs``): the window indicator is
    based on the last request's token usage, not on the accumulated session
    transcript, so a compaction immediately lowers it.
    """

    if not isinstance(usage, dict):
        return 0, ""
    if str(usage.get("source") or "").strip() != "provider_usage":
        return 0, ""
    total = int(usage.get("totalTokens") or 0)
    if total <= 0:
        total = int(usage.get("inputTokens") or 0) + int(usage.get("outputTokens") or 0)
    return max(0, total), str(usage.get("recordedAt") or "").strip()


def _session_compaction_tokens(s: Any, conversation: dict[str, Any] | None) -> tuple[int, str]:
    """Latest compaction checkpoint size for the session (compacted context)."""

    session_id = str((conversation or {}).get("id") or "").strip()
    if not session_id:
        return 0, ""
    try:
        from core.chat.context_compression_ledger import context_compression_projection

        events = s.load_session_conversation_events_snapshot(session_id)
        payload = context_compression_projection(events).get("lastCompression") or {}
    except Exception:
        return 0, ""
    if not isinstance(payload, dict):
        return 0, ""
    return max(0, int(payload.get("afterTokens") or 0)), str(payload.get("timestamp") or "").strip()


def _compaction_supersedes_usage(compaction_at: str, usage_at: str) -> bool:
    """Codex parity: a compaction clears the older window indicator.

    ``set_token_info`` hides the context indicator on compaction and only the
    next usage update re-establishes it, so a checkpoint newer than the last
    usage (or an untimestamped usage) is the authoritative window size.
    """

    if not compaction_at:
        return False
    if not usage_at:
        return True
    return _timestamp_sort_key(compaction_at) >= _timestamp_sort_key(usage_at)


def _build_session_context_usage(conversation: dict[str, Any], messages: list[dict[str, Any]]) -> dict[str, Any]:
    s = _service()
    user_count = 0
    assistant_count = 0
    character_count = 0
    tool_call_count = 0
    for message in list(messages or []):
        role = str((message or {}).get("role") or "").strip().lower()
        if role == "user":
            user_count += 1
            character_count += len(str((message or {}).get("content") or ""))
        elif role == "assistant":
            assistant_count += 1
            for turn_item in list((message or {}).get("turnItems") or []):
                if not isinstance(turn_item, dict):
                    continue
                character_count += len(str(turn_item.get("text") or ""))
                if str(turn_item.get("type") or "").strip() != "tool_call":
                    continue
                tool_call_count += 1
                character_count += len(str(turn_item.get("toolName") or ""))
                character_count += len(str(turn_item.get("summary") or ""))
                character_count += len(str(turn_item.get("input") or ""))
                character_count += len(str(turn_item.get("output") or ""))
    estimated_tokens = s._estimate_session_context_tokens(character_count, tool_call_count)
    limit_payload = s._session_context_limit_payload(conversation)
    limit = s._coerce_nonnegative_int(limit_payload.get("limit") or 0)
    used = min(estimated_tokens, limit) if limit > 0 else estimated_tokens
    source = "conversation_ledger"
    # The visible transcript keeps every retired event, so its estimate cannot
    # show a compaction. Prefer the model-facing size: the compaction checkpoint
    # once it supersedes the last usage, then the newest provider-reported
    # request window, and only fall back to the transcript estimate.
    usage_tokens, usage_at = _context_window_usage_tokens(s._session_last_llm_usage(list(messages or [])))
    compaction_tokens, compaction_at = _session_compaction_tokens(s, conversation)
    if compaction_tokens > 0 and _compaction_supersedes_usage(compaction_at, usage_at):
        used = min(compaction_tokens, limit) if limit > 0 else compaction_tokens
        source = "conversation_ledger_compacted_context"
    elif usage_tokens > 0:
        used = min(usage_tokens, limit) if limit > 0 else usage_tokens
        source = "provider_usage_context_window"
    payload = {
        "used": used,
        "limit": limit,
        "limitSource": str(limit_payload.get("source") or "").strip(),
        "limitModelId": str(limit_payload.get("modelId") or "").strip(),
        "limitAgentId": str(limit_payload.get("agentId") or "").strip(),
        "limitError": str(limit_payload.get("error") or "").strip(),
        "estimatedTokens": estimated_tokens,
        "messageCount": len(list(messages or [])),
        "userMessageCount": user_count,
        "assistantMessageCount": assistant_count,
        "toolCallCount": tool_call_count,
        "source": source,
    }
    return payload


def _normalize_session_cache_composition(value: Any) -> dict[str, Any] | None:
    s = _service()
    if not isinstance(value, dict):
        return None
    input_tokens = s._coerce_nonnegative_int(value.get("inputTokens") or value.get("input_tokens") or 0)
    cached_tokens = s._coerce_nonnegative_int(value.get("cachedInputTokens") or value.get("cached_input_tokens") or 0)
    if input_tokens:
        cached_tokens = min(cached_tokens, input_tokens)
    else:
        cached_tokens = 0
    cache_creation_tokens = s._coerce_nonnegative_int(
        value.get("cacheCreationInputTokens")
        or value.get("cache_creation_input_tokens")
        or value.get("cacheWriteInputTokens")
        or value.get("cache_write_input_tokens")
        or 0
    )
    if input_tokens:
        cache_creation_tokens = min(cache_creation_tokens, input_tokens)
    else:
        cache_creation_tokens = 0
    uncached_tokens = s._coerce_nonnegative_int(value.get("uncachedInputTokens") or value.get("uncached_input_tokens") or 0)
    if not uncached_tokens and input_tokens:
        uncached_tokens = max(0, input_tokens - cached_tokens)
    source = str(value.get("source") or "").strip() or "missing"
    if source in {"not_called", "not_called_preflight"}:
        source = "not_called"
    segments = []
    for item in list(value.get("segments") or []):
        segment = s._normalize_session_cache_composition_segment(item, default_status="observed")
        if segment is not None:
            segments.append(segment)
    if not segments:
        if input_tokens:
            segments = [
                {"key": "cached", "label": "cached", "tokens": cached_tokens, "status": "hit"},
                {"key": "cache_write", "label": "cache write", "tokens": cache_creation_tokens, "status": "write"},
                {"key": "uncached", "label": "uncached", "tokens": uncached_tokens, "status": "miss"},
            ]
        elif source in {"missing", "not_called"}:
            segments = [{"key": "missing", "label": "missing", "tokens": 1, "status": "missing"}]
    computed_segments = []
    for item in list(value.get("computedSegments") or value.get("computed_segments") or []):
        segment = s._normalize_session_cache_composition_segment(item, default_status="computed_unknown")
        if segment is not None:
            computed_segments.append(segment)
    calibrated_segments = []
    for item in list(value.get("calibratedSegments") or value.get("calibrated_segments") or []):
        segment = s._normalize_session_cache_composition_segment(item, default_status="not_observed")
        if segment is not None:
            calibrated_segments.append(segment)
    computed_input_tokens = s._coerce_nonnegative_int(
        value.get("computedInputTokens") or value.get("computed_input_tokens") or input_tokens
    )
    computed_cached_tokens = min(
        s._coerce_nonnegative_int(
            value.get("computedCachedInputTokens")
            or value.get("computed_cached_input_tokens")
            or 0
        ),
        computed_input_tokens,
    ) if computed_input_tokens else 0
    computed_uncached_tokens = s._coerce_nonnegative_int(
        value.get("computedUncachedInputTokens")
        or value.get("computed_uncached_input_tokens")
        or 0
    )
    if computed_input_tokens and not computed_uncached_tokens:
        computed_uncached_tokens = max(0, computed_input_tokens - computed_cached_tokens)
    upper_bound_input_tokens = s._coerce_nonnegative_int(
        value.get("upperBoundInputTokens")
        or value.get("upper_bound_input_tokens")
        or computed_input_tokens
    )
    upper_bound_cached_tokens = min(
        s._coerce_nonnegative_int(
            value.get("upperBoundCachedInputTokens")
            or value.get("upper_bound_cached_input_tokens")
            or computed_cached_tokens
        ),
        upper_bound_input_tokens,
    ) if upper_bound_input_tokens else 0
    upper_bound_uncached_tokens = s._coerce_nonnegative_int(
        value.get("upperBoundUncachedInputTokens")
        or value.get("upper_bound_uncached_input_tokens")
        or 0
    )
    if upper_bound_input_tokens and not upper_bound_uncached_tokens:
        upper_bound_uncached_tokens = max(0, upper_bound_input_tokens - upper_bound_cached_tokens)
    average_input_tokens = s._coerce_nonnegative_int(
        value.get("averageInputTokens") or value.get("average_input_tokens") or 0
    )
    average_cached_tokens = min(
        s._coerce_nonnegative_int(
            value.get("averageCachedInputTokens")
            or value.get("average_cached_input_tokens")
            or 0
        ),
        average_input_tokens,
    ) if average_input_tokens else 0
    average_turn_count = s._coerce_nonnegative_int(
        value.get("averageObservedTurnCount")
        or value.get("average_observed_turn_count")
        or value.get("averageTurnCount")
        or value.get("average_turn_count")
        or 0
    )
    calibrated_cached_tokens = min(
        s._coerce_nonnegative_int(
            value.get("calibratedCachedInputTokens")
            or value.get("calibrated_cached_input_tokens")
            or cached_tokens
        ),
        input_tokens,
    ) if input_tokens else 0
    predicted_input_tokens = upper_bound_input_tokens
    predicted_cached_tokens = min(
        upper_bound_cached_tokens,
        predicted_input_tokens,
    ) if predicted_input_tokens else 0
    predicted_uncached_tokens = upper_bound_uncached_tokens
    if predicted_input_tokens and not predicted_uncached_tokens:
        predicted_uncached_tokens = max(0, predicted_input_tokens - predicted_cached_tokens)
    computed_overestimated_tokens = s._coerce_nonnegative_int(
        value.get("computedOverestimatedInputTokens")
        or value.get("computed_overestimated_input_tokens")
        or 0
    )
    provider_extra_cached_tokens = s._coerce_nonnegative_int(
        value.get("providerExtraCachedInputTokens")
        or value.get("provider_extra_cached_input_tokens")
        or 0
    )
    explicit_cache_usage_observed = _coerce_optional_bool(
        value.get("cacheUsageObserved")
        if "cacheUsageObserved" in value
        else value.get("cache_usage_observed")
    )
    cache_usage_observed = (
        explicit_cache_usage_observed
        if explicit_cache_usage_observed is not None
        else cached_tokens > 0 or cache_creation_tokens > 0
    )
    return {
        "turnId": str(value.get("turnId") or value.get("turn_id") or "").strip(),
        "recordedAt": str(value.get("recordedAt") or value.get("recorded_at") or "").strip(),
        "source": source,
        "cacheUsageObserved": cache_usage_observed,
        "cacheUsageMissingReason": str(
            value.get("cacheUsageMissingReason")
            or value.get("cache_usage_missing_reason")
            or ("provider_cache_usage_missing" if source == "provider_usage" and not cache_usage_observed else "")
        ).strip(),
        "provider": str(value.get("provider") or "").strip(),
        "model": str(value.get("model") or "").strip(),
        "llmModelId": str(value.get("llmModelId") or value.get("llm_model_id") or "").strip(),
        "promptCacheScope": str(value.get("promptCacheScope") or value.get("prompt_cache_scope") or "").strip(),
        "promptCachePartition": str(value.get("promptCachePartition") or value.get("prompt_cache_partition") or "").strip(),
        "inputTokens": input_tokens,
        "cachedInputTokens": cached_tokens,
        "cacheReadInputTokens": cached_tokens,
        "cacheCreationInputTokens": cache_creation_tokens,
        "uncachedInputTokens": uncached_tokens,
        "cacheHitRate": (cached_tokens / input_tokens) if input_tokens > 0 else 0.0,
        "segments": segments,
        "computedInputTokens": computed_input_tokens,
        "computedCachedInputTokens": computed_cached_tokens,
        "computedUncachedInputTokens": computed_uncached_tokens,
        "computedCacheHitRate": (computed_cached_tokens / computed_input_tokens) if computed_input_tokens > 0 else 0.0,
        "computedSegments": computed_segments,
        "upperBoundInputTokens": upper_bound_input_tokens,
        "upperBoundCachedInputTokens": upper_bound_cached_tokens,
        "upperBoundUncachedInputTokens": upper_bound_uncached_tokens,
        "upperBoundCacheHitRate": (upper_bound_cached_tokens / upper_bound_input_tokens) if upper_bound_input_tokens > 0 else 0.0,
        "calibratedInputTokens": input_tokens,
        "calibratedCachedInputTokens": calibrated_cached_tokens,
        "calibratedCacheHitRate": (calibrated_cached_tokens / input_tokens) if input_tokens > 0 else 0.0,
        "calibratedSegments": calibrated_segments,
        "predictedInputTokens": predicted_input_tokens,
        "predictedCachedInputTokens": predicted_cached_tokens,
        "predictedUncachedInputTokens": predicted_uncached_tokens,
        "predictedCacheHitRate": (predicted_cached_tokens / predicted_input_tokens) if predicted_input_tokens > 0 else 0.0,
        "computedOverestimatedInputTokens": computed_overestimated_tokens,
        "providerExtraCachedInputTokens": provider_extra_cached_tokens,
        "calibrationStatus": str(value.get("calibrationStatus") or value.get("calibration_status") or "").strip(),
        "calibrationReason": str(value.get("calibrationReason") or value.get("calibration_reason") or "").strip(),
        "predictionStatus": str(
            value.get("predictionStatus")
            or value.get("prediction_status")
            or "computed_upper_bound"
        ).strip(),
        "predictionReason": str(
            value.get("predictionReason")
            or value.get("prediction_reason")
            or "computed from stable prompt-prefix composition"
        ).strip(),
        "averageInputTokens": average_input_tokens,
        "averageCachedInputTokens": average_cached_tokens,
        "averageCacheHitRate": (average_cached_tokens / average_input_tokens) if average_input_tokens > 0 else 0.0,
        "averageObservedTurnCount": average_turn_count,
    }


def _normalize_session_cache_composition_segment(item: Any, *, default_status: str) -> dict[str, Any] | None:
    s = _service()
    if not isinstance(item, dict):
        return None
    key = str(item.get("key") or "").strip()
    if not key:
        return None
    estimated_raw = item.get("estimated")
    if isinstance(estimated_raw, str):
        estimated = estimated_raw.strip().lower() in {"1", "true", "yes", "on"}
    else:
        estimated = bool(estimated_raw)
    return {
        "key": key,
        "label": str(item.get("label") or key).strip() or key,
        "tokens": s._coerce_nonnegative_int(item.get("tokens") or 0),
        "status": str(item.get("status") or default_status).strip() or default_status,
        "source": str(item.get("source") or "").strip(),
        "description": str(item.get("description") or "").strip(),
        "cachePolicy": str(item.get("cachePolicy") or item.get("cache_policy") or "").strip(),
        "order": s._coerce_nonnegative_int(item.get("order") or 0),
        "contentPreview": s._context_segment_content_preview(item),
        "promptCategory": str(item.get("promptCategory") or item.get("prompt_category") or "").strip(),
        "segmentKind": str(item.get("segmentKind") or item.get("segment_kind") or "").strip(),
        "accuracy": str(item.get("accuracy") or "").strip(),
        "parentKey": str(item.get("parentKey") or item.get("parent_key") or "").strip(),
        "estimated": estimated,
        "observedStatus": str(item.get("observedStatus") or item.get("observed_status") or "").strip(),
        "observedCachedInputTokens": s._coerce_nonnegative_int(
            item.get("observedCachedInputTokens") or item.get("observed_cached_input_tokens") or 0
        ),
        "observedMissedInputTokens": s._coerce_nonnegative_int(
            item.get("observedMissedInputTokens") or item.get("observed_missed_input_tokens") or 0
        ),
        "computedOverestimatedInputTokens": s._coerce_nonnegative_int(
            item.get("computedOverestimatedInputTokens") or item.get("computed_overestimated_input_tokens") or 0
        ),
        "providerExtraCachedInputTokens": s._coerce_nonnegative_int(
            item.get("providerExtraCachedInputTokens") or item.get("provider_extra_cached_input_tokens") or 0
        ),
        "calibrationReason": str(item.get("calibrationReason") or item.get("calibration_reason") or "").strip(),
    }


def _calibrate_session_cache_segments(
    *,
    source: str,
    provider: str,
    model: str,
    input_tokens: int,
    cached_tokens: int,
    cache_creation_tokens: int,
    computed_segments: list[dict[str, Any]],
    computed_cached_tokens: int,
) -> dict[str, Any]:
    s = _service()
    normalized_input_tokens = s._coerce_nonnegative_int(input_tokens)
    normalized_cached_tokens = min(s._coerce_nonnegative_int(cached_tokens), normalized_input_tokens) if normalized_input_tokens else 0
    normalized_computed_cached_tokens = min(
        s._coerce_nonnegative_int(computed_cached_tokens),
        normalized_input_tokens,
    ) if normalized_input_tokens else 0
    provider_observed = source == "provider_usage" and normalized_input_tokens > 0
    overestimated_tokens = max(0, normalized_computed_cached_tokens - normalized_cached_tokens) if provider_observed else 0
    provider_extra_cached_tokens = max(0, normalized_cached_tokens - normalized_computed_cached_tokens) if provider_observed else 0
    calibrated_segments: list[dict[str, Any]] = []
    for item in computed_segments:
        segment = dict(item)
        tokens = s._coerce_nonnegative_int(segment.get("tokens") or 0)
        status = str(segment.get("status") or "").strip()
        if not provider_observed:
            observed_status = "not_observed"
            observed_cached = 0
            observed_missed = 0
        elif status == "computed_hit":
            observed_status = "observed_hit"
            observed_cached = tokens
            observed_missed = 0
        elif status == "computed_write":
            observed_status = "computed_write"
            observed_cached = 0
            observed_missed = tokens
        elif status == "computed_miss":
            observed_status = "computed_miss"
            observed_cached = 0
            observed_missed = tokens
        else:
            observed_status = "not_observed"
            observed_cached = 0
            observed_missed = 0
        segment["observedStatus"] = observed_status
        segment["observedCachedInputTokens"] = observed_cached
        segment["observedMissedInputTokens"] = observed_missed
        segment["computedOverestimatedInputTokens"] = 0
        segment["providerExtraCachedInputTokens"] = 0
        calibrated_segments.append(segment)
    remaining_overestimate = overestimated_tokens
    primary_indices = [
        index
        for index, item in enumerate(calibrated_segments)
        if item.get("status") == "computed_hit"
        and (
            str(item.get("source") or "") == "provider_input_remainder"
            or str(item.get("cachePolicy") or "") == "assumed_stable_prefix"
        )
    ]
    fallback_indices = [
        index
        for index, item in reversed(list(enumerate(calibrated_segments)))
        if item.get("status") == "computed_hit" and index not in set(primary_indices)
    ]
    for index in primary_indices + fallback_indices:
        if remaining_overestimate <= 0:
            break
        item = calibrated_segments[index]
        available = s._coerce_nonnegative_int(item.get("observedCachedInputTokens") or 0)
        deducted = min(available, remaining_overestimate)
        if deducted <= 0:
            continue
        remaining_overestimate -= deducted
        observed_cached = max(0, available - deducted)
        observed_missed = s._coerce_nonnegative_int(item.get("observedMissedInputTokens") or 0) + deducted
        item["observedCachedInputTokens"] = observed_cached
        item["observedMissedInputTokens"] = observed_missed
        item["computedOverestimatedInputTokens"] = s._coerce_nonnegative_int(
            item.get("computedOverestimatedInputTokens") or 0
        ) + deducted
        item["observedStatus"] = "observed_miss" if observed_cached <= 0 else "observed_partial"
    if provider_extra_cached_tokens > 0:
        calibrated_segments.append(
            {
                "key": "provider_extra_hit",
                "label": "provider extra cached",
                "tokens": provider_extra_cached_tokens,
                "status": "provider_extra_hit",
                "source": "provider_usage",
                "description": "Provider reported cached input that the computed context manifest could not map to a cacheable segment.",
                "cachePolicy": "provider_observed",
                "order": len(calibrated_segments) + 1,
                "contentPreview": "Additional provider cache read outside the mapped session context manifest.",
                "observedStatus": "observed_hit",
                "observedCachedInputTokens": provider_extra_cached_tokens,
                "observedMissedInputTokens": 0,
                "computedOverestimatedInputTokens": 0,
                "providerExtraCachedInputTokens": provider_extra_cached_tokens,
                "calibrationReason": "Provider reported more cached input than computed cacheable segments.",
            }
        )
    status, reason = s._provider_cache_calibration_reason(
        provider=provider,
        model=model,
        source=source,
        cache_creation_tokens=cache_creation_tokens,
        overestimated_tokens=overestimated_tokens,
        provider_extra_cached_tokens=provider_extra_cached_tokens,
    )
    if remaining_overestimate > 0:
        status = "unmapped_provider_gap"
        reason = f"{reason} {remaining_overestimate} computed cache tokens could not be mapped to a segment."
    return {
        "calibratedInputTokens": normalized_input_tokens,
        "calibratedCachedInputTokens": normalized_cached_tokens if provider_observed else 0,
        "calibratedCacheHitRate": (normalized_cached_tokens / normalized_input_tokens)
        if provider_observed and normalized_input_tokens > 0
        else 0.0,
        "calibratedSegments": calibrated_segments,
        "computedOverestimatedInputTokens": overestimated_tokens,
        "providerExtraCachedInputTokens": provider_extra_cached_tokens,
        "calibrationStatus": status,
        "calibrationReason": reason,
    }


def _build_computed_cache_segments(
    *,
    input_tokens: int,
    context_composition: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], int, int]:
    s = _service()
    ordered_context_segments = s._ordered_model_input_context_segments(context_composition)
    context_tokens = sum(s._coerce_nonnegative_int(item.get("tokens") or 0) for item in ordered_context_segments)
    total_input_tokens = max(s._coerce_nonnegative_int(input_tokens), context_tokens)
    if total_input_tokens <= 0:
        return (
            [
                {
                    "key": "computed_missing",
                    "label": "computed missing",
                    "tokens": 1,
                    "status": "computed_unknown",
                    "source": "no_provider_input",
                    "description": "No provider input tokens were available for computed cache diagnostics.",
                    "cachePolicy": "unknown",
                    "order": 0,
                    "contentPreview": "No provider input token payload was available for computed cache diagnostics.",
                }
            ],
            0,
            0,
        )
    segments: list[dict[str, Any]] = []
    computed_cached_tokens = 0
    prefix_open = True
    unexplained_tokens = max(0, total_input_tokens - context_tokens)
    if unexplained_tokens:
        segments.extend(s._estimated_provider_prefix_cache_segments(unexplained_tokens))
        computed_cached_tokens += unexplained_tokens
    stable_policies = {"cacheable", "prefix_candidate", "assumed_stable_prefix"}
    volatile_policies = {"volatile", "never_cache", "dynamic"}
    for index, item in enumerate(ordered_context_segments, start=1 if unexplained_tokens else 0):
        tokens = s._coerce_nonnegative_int(item.get("tokens") or 0)
        if tokens <= 0:
            continue
        cache_policy = str(item.get("cachePolicy") or item.get("cache_policy") or "").strip()
        key = str(item.get("key") or "").strip() or f"segment_{index}"
        if prefix_open and cache_policy in stable_policies:
            status = "computed_hit"
            computed_cached_tokens += tokens
        elif cache_policy in stable_policies:
            status = "computed_write"
        else:
            status = "computed_miss"
            if cache_policy in volatile_policies or cache_policy:
                prefix_open = False
        if cache_policy not in stable_policies:
            prefix_open = False
        segments.append(
            {
                "key": key,
                "label": str(item.get("label") or key).strip() or key,
                "tokens": tokens,
                "status": status,
                "source": str(item.get("source") or "").strip(),
                "description": str(item.get("description") or "").strip(),
                "cachePolicy": cache_policy,
                "order": index,
                "contentPreview": s._context_segment_content_preview(item),
                "promptCategory": str(item.get("promptCategory") or item.get("prompt_category") or s._context_prompt_category(key)).strip(),
                "segmentKind": "prompt_source",
                "accuracy": "manifest",
            }
        )
    computed_cached_tokens = min(computed_cached_tokens, total_input_tokens)
    return segments, computed_cached_tokens, max(0, total_input_tokens - computed_cached_tokens)


def _enrich_session_cache_composition(
    composition: dict[str, Any] | None,
    *,
    context_composition: dict[str, Any] | None,
    average_cache: dict[str, Any] | None,
) -> dict[str, Any] | None:
    s = _service()
    normalized = s._normalize_session_cache_composition(composition)
    if normalized is None:
        return None
    input_tokens = s._coerce_nonnegative_int(normalized.get("inputTokens") or 0)
    computed_segments, computed_cached, computed_uncached = s._build_computed_cache_segments(
        input_tokens=input_tokens,
        context_composition=context_composition,
    )
    average = s._cache_average_from_usage(average_cache)
    calibration = s._calibrate_session_cache_segments(
        source=str(normalized.get("source") or ""),
        provider=str(normalized.get("provider") or ""),
        model=str(normalized.get("model") or normalized.get("llmModelId") or ""),
        input_tokens=input_tokens,
        cached_tokens=s._coerce_nonnegative_int(normalized.get("cachedInputTokens") or 0),
        cache_creation_tokens=s._coerce_nonnegative_int(normalized.get("cacheCreationInputTokens") or 0),
        computed_segments=computed_segments,
        computed_cached_tokens=computed_cached,
    )
    computed_input_total = max(
        input_tokens,
        sum(s._coerce_nonnegative_int(item.get("tokens") or 0) for item in computed_segments),
    )
    enriched = {
        **normalized,
        "computedInputTokens": computed_input_total,
        "computedCachedInputTokens": computed_cached,
        "computedUncachedInputTokens": computed_uncached,
        "computedSegments": computed_segments,
        "upperBoundInputTokens": computed_input_total,
        "upperBoundCachedInputTokens": computed_cached,
        "upperBoundUncachedInputTokens": computed_uncached,
        **calibration,
        "predictedInputTokens": computed_input_total,
        "predictedCachedInputTokens": computed_cached,
        "predictedUncachedInputTokens": computed_uncached,
        "predictionStatus": "computed_upper_bound",
        "predictionReason": "computed from stable prompt-prefix composition",
        "averageInputTokens": average["inputTokens"],
        "averageCachedInputTokens": average["cachedInputTokens"],
        "averageObservedTurnCount": average["observedTurnCount"],
    }
    return s._normalize_session_cache_composition(enriched)


_CONTEXT_COMPOSITION_HISTORY_STATS_CACHE_MAX_SESSIONS = 64
_CONTEXT_COMPOSITION_HISTORY_STATS_CACHE_LOCK = threading.Lock()
_CONTEXT_COMPOSITION_HISTORY_STATS_CACHE: dict[str, dict[str, Any]] = {}


def _cached_history_composition_stats(
    session_id: str,
    history_messages: list[dict[str, Any]],
) -> tuple[int, str]:
    """Session-scoped identity memo for the O(history) composition stats.

    ``_message_list_chars`` and the history ``content_preview`` are pure
    functions of the message list alone, but they rescan the full assembled
    history on every prepared turn. The entry keeps a strong reference to the
    exact list it was computed from, so an ``id`` match can only ever be that
    same object (a live object's address cannot be reused) and the hit is
    sound without hashing the contents — the in-memory analogue of the
    ``load_conversation_events_cached`` disk-signature discipline. Every turn
    assembles a fresh list, which misses naturally, so the write path needs no
    explicit invalidation. The assembled list is treated as immutable after
    assembly, matching that same discipline.
    """

    if not isinstance(history_messages, list):
        s = _service()
        return s._message_list_chars(history_messages), s._message_list_content_preview(history_messages)
    s = _service()
    cache_key = str(session_id or "").strip()
    list_identity = id(history_messages)
    with _CONTEXT_COMPOSITION_HISTORY_STATS_CACHE_LOCK:
        entry = _CONTEXT_COMPOSITION_HISTORY_STATS_CACHE.get(cache_key)
        if entry is not None and entry["listIdentity"] == list_identity:
            return int(entry["chars"]), str(entry["preview"])
    chars = s._message_list_chars(history_messages)
    preview = s._message_list_content_preview(history_messages)
    with _CONTEXT_COMPOSITION_HISTORY_STATS_CACHE_LOCK:
        _CONTEXT_COMPOSITION_HISTORY_STATS_CACHE[cache_key] = {
            "listIdentity": list_identity,
            "messages": history_messages,
            "chars": chars,
            "preview": preview,
        }
        while (
            len(_CONTEXT_COMPOSITION_HISTORY_STATS_CACHE)
            > _CONTEXT_COMPOSITION_HISTORY_STATS_CACHE_MAX_SESSIONS
        ):
            _CONTEXT_COMPOSITION_HISTORY_STATS_CACHE.pop(next(iter(_CONTEXT_COMPOSITION_HISTORY_STATS_CACHE)))
    return chars, preview


def _build_last_context_composition(
    *,
    conversation: dict[str, Any],
    turn_id: str,
    user_message: str,
    history_messages: list[dict[str, Any]],
    active_task: Any,
    runtime_context_block: str = "",
    dynamic_runtime_context_block: str = "",
    dynamic_runtime_context_included: bool = False,
    runtime_context_segments: list[dict[str, Any]] | None = None,
    guidance_context_block: str = "",
    guidance_context_included: bool = False,
    skill_runtime_context_block: str = "",
    skill_runtime_context_included: bool = False,
    active_skill_context_block: str = "",
    active_skill_context_included: bool = False,
    attachments: list[dict[str, Any]] | None = None,
    prompt_cache_partition: str = "",
) -> dict[str, Any]:
    s = _service()
    history_chars, history_preview = s._cached_history_composition_stats(
        str(conversation.get("id") or "") if isinstance(conversation, dict) else "",
        history_messages,
    )
    segments = [
        s._context_segment(
            "current_user",
            "current user",
            content=user_message,
            chars=len(str(user_message or "")),
            item_count=1 if str(user_message or "").strip() else 0,
            source="raw_user_message",
            description="Current user message passed as the turn prompt.",
            kind="current_user",
            lifecycle="turn",
            authority=60,
            volatility=100,
            relevance=100,
            placement="current_user",
            cache_policy="never_cache",
            retention="current_turn_only",
        ),
        s._context_segment(
            "history",
            "history",
            chars=history_chars,
            item_count=len(list(history_messages or [])),
            source="seed_chat_history",
            description="Filtered prior chat messages seeded into the agent.",
            kind="history",
            lifecycle="session",
            authority=45,
            volatility=35,
            relevance=70,
            placement="history",
            cache_policy="prefix_candidate",
            retention="carryover_summary",
        ),
    ]
    active_task_chars = s._active_task_context_chars(active_task)
    if active_task_chars:
        segments.append(
            s._context_segment(
                "active_task",
                "task state",
                chars=active_task_chars,
                item_count=1,
                status="state_only",
                source="active_task",
                description="Session task state retained outside the LLM message list.",
                kind="session_contract",
                lifecycle="task",
                authority=75,
                volatility=60,
                relevance=85,
                placement="session_state",
                cache_policy="never_cache",
                retention="carryover_summary",
                included_in_model_input=False,
            )
        )
    agent_context_segments, agent_context_previews = s._agent_context_manifest_segments(
        runtime_context_segments,
        dynamic_runtime_context_included=dynamic_runtime_context_included,
    )
    if agent_context_segments:
        segments.extend(agent_context_segments)
    elif runtime_context_block:
        segments.append(
            s._context_segment(
                "agent_context",
                "agent context",
                content=runtime_context_block,
                chars=len(runtime_context_block),
                item_count=1,
                source="context_engine",
                description="Stable runtime context seeded into the agent system prefix.",
                kind="agent_static_context",
                lifecycle="stable",
                authority=80,
                volatility=15,
                relevance=70,
                placement="system_prefix",
                cache_policy="cacheable",
                retention="persist",
            )
        )
    if dynamic_runtime_context_block:
        dynamic_included = bool(dynamic_runtime_context_included)
        segments.append(
            s._context_segment(
                "dynamic_runtime_context",
                "dynamic runtime context",
                content=dynamic_runtime_context_block,
                chars=len(dynamic_runtime_context_block),
                item_count=1,
                status="included" if dynamic_included else "omitted",
                source="context_engine",
                description=(
                    "Dynamic runtime context inserted into model input."
                    if dynamic_included
                    else "Dynamic runtime context was available but omitted from model input."
                ),
                kind="runtime_observation",
                lifecycle="turn",
                authority=50,
                volatility=90,
                relevance=55,
                placement="before_current_user" if dynamic_included else "omitted",
                cache_policy="never_cache",
                retention="current_turn_only",
                included_in_model_input=dynamic_included,
            )
        )
    if guidance_context_block:
        guidance_included = bool(guidance_context_included)
        segments.append(
            s._context_segment(
                "guidance",
                "guidance",
                content=guidance_context_block,
                chars=len(guidance_context_block),
                item_count=1,
                status="included" if guidance_included else "omitted",
                source="operator_guidance",
                description=(
                    "Recent operator guidance inserted into model input."
                    if guidance_included
                    else "Recent operator guidance was available but omitted from model input."
                ),
                kind="operator_guidance",
                lifecycle="turn",
                authority=65,
                volatility=85,
                relevance=75,
                placement="before_current_user" if guidance_included else "omitted",
                cache_policy="volatile",
                retention="current_turn_only",
                included_in_model_input=guidance_included,
            )
        )
    if skill_runtime_context_block:
        skill_included = bool(skill_runtime_context_included)
        segments.append(
            s._context_segment(
                "skill",
                "skill",
                content=skill_runtime_context_block,
                chars=len(skill_runtime_context_block),
                item_count=1,
                status="included" if skill_included else "omitted",
                source="skill_runtime_context",
                description=(
                    "Slash skill runtime context seeded into the agent before the current user message."
                    if skill_included
                    else "Slash skill runtime context was available but could not be seeded into model input."
                ),
                kind="slash_payload",
                lifecycle="turn",
                authority=70,
                volatility=95,
                relevance=90,
                placement="before_current_user" if skill_included else "omitted",
                cache_policy="volatile",
                retention="current_turn_only",
                included_in_model_input=skill_included,
            )
        )
    if active_skill_context_block:
        active_skill_included = bool(active_skill_context_included)
        segments.append(
            s._context_segment(
                "active_skill",
                "active skill",
                content=active_skill_context_block,
                chars=len(active_skill_context_block),
                item_count=1,
                status="included" if active_skill_included else "omitted",
                source="active_skill_contract",
                description=(
                    "Compact active skill contract seeded into the agent before the current user message."
                    if active_skill_included
                    else "Active skill contract was available but could not be seeded into model input."
                ),
                kind="active_skill",
                lifecycle="task",
                authority=68,
                volatility=80,
                relevance=85,
                placement="before_current_user" if active_skill_included else "omitted",
                cache_policy="volatile",
                retention="carryover_summary",
                included_in_model_input=active_skill_included,
            )
        )
    normalized_attachments = s._normalize_message_attachments(attachments)
    if normalized_attachments:
        segments.append(
            s._context_segment(
                "attachments",
                "attachments",
                chars=sum(len(str(item.get("filename") or "")) + len(str(item.get("contentType") or "")) for item in normalized_attachments),
                item_count=len(normalized_attachments),
                source="user_attachments",
                description="User attachments prepared for this turn.",
                kind="attachment",
                lifecycle="turn",
                authority=55,
                volatility=95,
                relevance=90,
                placement="current_user",
                cache_policy="never_cache",
                retention="current_turn_only",
            )
        )
    limit_payload = s._session_context_limit_payload(conversation)
    normalized = s.build_context_manifest(
        turn_id=turn_id,
        recorded_at=s._now_timestamp(),
        source="runtime_assembly",
        limit_tokens=s._coerce_nonnegative_int(limit_payload.get("limit") or 0),
        limit_source=str(limit_payload.get("source") or "").strip(),
        limit_model_id=str(limit_payload.get("modelId") or "").strip(),
        limit_agent_id=str(limit_payload.get("agentId") or "").strip(),
        prompt_cache_partition=prompt_cache_partition,
        segments=segments,
    )
    content_previews = {
        "current_user": s._compact_preview_text(user_message, max_lines=3, max_chars=240),
        "history": history_preview,
        "active_task": s._active_task_content_preview(active_task),
        "agent_context": s._compact_preview_text(runtime_context_block, max_lines=3, max_chars=240),
        "dynamic_runtime_context": s._compact_preview_text(dynamic_runtime_context_block, max_lines=3, max_chars=240),
        "guidance": s._compact_preview_text(guidance_context_block, max_lines=3, max_chars=240),
        "skill": s._compact_preview_text(skill_runtime_context_block, max_lines=3, max_chars=240),
        "active_skill": s._compact_preview_text(active_skill_context_block, max_lines=3, max_chars=240),
        "attachments": s._compact_preview_text(
            ", ".join(str(item.get("filename") or item.get("contentType") or "") for item in normalized_attachments),
            max_lines=1,
            max_chars=240,
        ),
    }
    content_previews.update(agent_context_previews)
    normalized = s._attach_context_segment_content_previews(
        normalized,
        {key: value for key, value in content_previews.items() if value},
    )
    return normalized or {
        "schemaVersion": 1,
        "turnId": str(turn_id or "").strip(),
        "recordedAt": s._now_timestamp(),
        "source": "runtime_assembly",
        "totalChars": 0,
        "totalTokens": 0,
        "limitTokens": s._coerce_nonnegative_int(limit_payload.get("limit") or 0),
        "limitSource": str(limit_payload.get("source") or "").strip(),
        "limitModelId": str(limit_payload.get("modelId") or "").strip(),
        "limitAgentId": str(limit_payload.get("agentId") or "").strip(),
        "segments": [],
        "ordering": [],
        "modelInputOrdering": [],
        "budgets": {
            "usedTokens": 0,
            "observedTokens": 0,
            "omittedTokens": 0,
            "observedChars": 0,
            "limitTokens": s._coerce_nonnegative_int(limit_payload.get("limit") or 0),
            "droppedTokens": 0,
            "overLimit": False,
        },
        "cache": {
            "stablePrefixHash": "",
            "cacheableSegmentCount": 0,
            "volatileSegmentCount": 0,
            "firstVolatileSegmentIndex": -1,
            "promptCachePartitionHash": s._short_hash(prompt_cache_partition),
            "missLikelyReason": "",
        },
    }


def _normalize_session_context_composition(value: Any) -> dict[str, Any] | None:
    s = _service()
    normalized = s.normalize_context_manifest(value)
    if normalized is None or not isinstance(value, dict):
        return normalized
    raw_segments = [item for item in list(value.get("segments") or []) if isinstance(item, dict)]
    if not raw_segments:
        return normalized
    next_segments: list[dict[str, Any]] = []
    for index, item in enumerate(list(normalized.get("segments") or [])):
        segment = dict(item)
        raw = raw_segments[index] if index < len(raw_segments) else {}
        preview = s._context_segment_content_preview(raw)
        if preview:
            segment["contentPreview"] = preview
        next_segments.append(segment)
    updated = dict(normalized)
    updated["segments"] = next_segments
    return updated


def _normalize_session_llm_payload_trace(value: Any) -> dict[str, Any] | None:
    s = _service()
    if not isinstance(value, dict):
        return None
    trace: dict[str, Any] = {}
    for key in s._SESSION_LLM_PAYLOAD_TRACE_TEXT_FIELDS:
        text = str(value.get(key) or "").strip()
        if text:
            trace[key] = text
    for key in s._SESSION_LLM_PAYLOAD_TRACE_INT_FIELDS:
        if key in value:
            trace[key] = s._coerce_nonnegative_int(value.get(key))
    if "stream" in value:
        trace["stream"] = bool(value.get("stream"))
    roles = value.get("messageRoles")
    if isinstance(roles, list):
        safe_roles = [str(role or "").strip() for role in roles if str(role or "").strip()]
        if safe_roles:
            trace["messageRoles"] = safe_roles[:80]
    message_role_counts = s._normalize_llm_payload_trace_counts(value.get("messageRoleCounts"))
    if message_role_counts:
        trace["messageRoleCounts"] = message_role_counts
    for key, allowed_keys in s._SESSION_LLM_PAYLOAD_TRACE_MAP_FIELD_KEYS.items():
        safe_item = s._normalize_llm_payload_trace_map(value.get(key), allowed_keys)
        if safe_item:
            trace[key] = safe_item
    return trace or None


def _normalize_session_runtime_notices(items: Any) -> list[dict[str, Any]]:
    s = _service()
    notices: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for index, raw in enumerate(list(items or []), start=1):
        notice = s._normalize_session_runtime_notice(raw, index=index)
        if not notice:
            continue
        dedupe_key = (
            str(notice.get("kind") or ""),
            str(notice.get("message") or ""),
        )
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        notices.append(notice)
    return notices[-8:]


def _normalize_turn_llm_usage(value: Any) -> dict[str, Any] | None:
    s = _service()
    if not isinstance(value, dict):
        return None
    source = str(value.get("source") or "").strip() or "missing"
    if source in {"not_called", "not_called_preflight"}:
        source = "not_called"
    input_tokens = s._coerce_nonnegative_int(value.get("input_tokens") or value.get("inputTokens") or 0)
    output_tokens = s._coerce_nonnegative_int(value.get("output_tokens") or value.get("outputTokens") or 0)
    total_tokens = s._coerce_nonnegative_int(value.get("total_tokens") or value.get("totalTokens") or 0)
    if not total_tokens:
        total_tokens = input_tokens + output_tokens
    cached_input_tokens = min(
        s._coerce_nonnegative_int(value.get("cached_input_tokens") or value.get("cachedInputTokens") or 0),
        input_tokens,
    ) if input_tokens else 0
    cache_creation_input_tokens = min(
        s._coerce_nonnegative_int(
            value.get("cache_creation_input_tokens")
            or value.get("cacheCreationInputTokens")
            or value.get("cache_write_input_tokens")
            or value.get("cacheWriteInputTokens")
            or 0
        ),
        input_tokens,
    ) if input_tokens else 0
    explicit_cache_observed = value.get("cache_usage_observed")
    if explicit_cache_observed is None:
        explicit_cache_observed = value.get("cacheUsageObserved")
    parsed_cache_observed = _coerce_optional_bool(explicit_cache_observed)
    if parsed_cache_observed is None:
        cache_usage_observed = cached_input_tokens > 0 or cache_creation_input_tokens > 0
    else:
        cache_usage_observed = parsed_cache_observed
    cache_usage_missing_reason = str(
        value.get("cache_usage_missing_reason")
        or value.get("cacheUsageMissingReason")
        or ("provider_cache_usage_missing" if source == "provider_usage" and not cache_usage_observed else "")
    ).strip()
    uncached_input_tokens = s._coerce_nonnegative_int(
        value.get("uncached_input_tokens") or value.get("uncachedInputTokens") or 0
    )
    if cache_usage_observed and input_tokens:
        uncached_input_tokens = max(0, input_tokens - cached_input_tokens)
    else:
        uncached_input_tokens = 0
    latency_ms = s._coerce_nonnegative_int(value.get("latency_ms") or value.get("latencyMs") or 0)
    raw_tokens_per_second = value.get("tokensPerSecond")
    if raw_tokens_per_second is None:
        raw_tokens_per_second = value.get("tokens_per_second")
    try:
        tokens_per_second = (
            round(float(raw_tokens_per_second), 1)
            if raw_tokens_per_second is not None and not isinstance(raw_tokens_per_second, bool)
            else None
        )
    except (TypeError, ValueError):
        tokens_per_second = None
    if tokens_per_second is None and latency_ms > 0 and output_tokens > 0:
        tokens_per_second = round((output_tokens * 1000) / latency_ms, 1)
    return {
        "source": source,
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
        "totalTokens": total_tokens,
        "cachedInputTokens": cached_input_tokens,
        "cacheReadInputTokens": cached_input_tokens,
        "cacheCreationInputTokens": cache_creation_input_tokens,
        "uncachedInputTokens": uncached_input_tokens,
        "cacheHitRate": (cached_input_tokens / input_tokens) if input_tokens > 0 else 0.0,
        "latencyMs": latency_ms,
        "tokensPerSecond": tokens_per_second,
        "cacheUsageObserved": cache_usage_observed,
        "cacheUsageMissingReason": cache_usage_missing_reason if not cache_usage_observed else "",
        "provider": s.compact_repeated_metadata_text(value.get("provider") or ""),
        "model": s.compact_repeated_metadata_text(value.get("model") or ""),
        "promptCacheScope": str(value.get("prompt_cache_scope") or value.get("promptCacheScope") or "").strip(),
        "promptCachePartition": str(
            value.get("prompt_cache_partition") or value.get("promptCachePartition") or ""
        ).strip(),
        "llmModelId": str(value.get("llm_model_id") or value.get("llmModelId") or "").strip(),
        "recordedAt": str(value.get("recorded_at") or value.get("recordedAt") or "").strip(),
    }


def _assistant_usage_stats_payload(value: Any) -> dict[str, Any] | None:
    """Public per-turn usage contract for the assistant turn DTO.

    Projected only from provider-observed usage so the UI can fail-open to
    "no data" instead of guessing from local estimates.
    """
    s = _service()
    usage = s._normalize_turn_llm_usage(value)
    if usage is None or str(usage.get("source") or "").strip() != "provider_usage":
        return None
    return {
        "inputTokens": max(0, int(usage.get("inputTokens") or 0)),
        "completionTokens": max(0, int(usage.get("outputTokens") or 0)),
        "totalTokens": max(0, int(usage.get("totalTokens") or 0)),
        "cachedInputTokens": max(0, int(usage.get("cachedInputTokens") or 0)),
        "elapsedMs": max(0, int(usage.get("latencyMs") or 0)),
        "tokensPerSecond": usage.get("tokensPerSecond"),
        "recordedAt": str(usage.get("recordedAt") or "").strip(),
    }


def _session_detail_agent_snapshot(
    conversation: dict[str, Any],
    agent_id: Any,
    *,
    hydrate_agent: bool,
) -> dict[str, Any] | None:
    s = _service()
    normalized_agent_id = str(agent_id or "").strip()
    if not normalized_agent_id or not hydrate_agent:
        return None
    cached_agent = conversation.get("_agent")
    if (
        isinstance(cached_agent, dict)
        and str(cached_agent.get("agentId") or "").strip() == normalized_agent_id
    ):
        return cached_agent
    return s.get_agent(normalized_agent_id)


def _active_task_to_api(value: dict[str, Any] | None) -> dict[str, Any] | None:
    s = _service()
    task = s._normalize_session_active_task(value)
    if not task:
        return None
    if not s._is_task_tool_backed_active_task(task):
        return None
    metadata = dict(task.get("metadata") or {}) if isinstance(task.get("metadata"), dict) else {}
    return {
        "taskId": str(task.get("task_id") or "").strip(),
        "kind": str(task.get("kind") or "").strip(),
        "status": str(task.get("status") or "").strip(),
        "title": str(task.get("title") or "").strip(),
        "goal": str(task.get("goal") or "").strip(),
        "readFiles": list(task.get("read_files") or []),
        "changedFiles": list(task.get("changed_files") or []),
        "verificationStatus": str(task.get("verification_status") or "").strip(),
        "verificationSummary": str(task.get("verification_summary") or "").strip(),
        "latestSummary": str(task.get("latest_summary") or "").strip(),
        "nextAction": str(task.get("next_action") or "").strip(),
        "lastUserMessage": str(task.get("last_user_message") or "").strip(),
        "turnCount": s._coerce_nonnegative_int(task.get("turn_count") or 0),
        "resumeCount": s._coerce_nonnegative_int(task.get("resume_count") or 0),
        "createdAt": str(task.get("created_at") or "").strip(),
        "updatedAt": str(task.get("updated_at") or "").strip(),
        "defaultFileContext": str(task.get("default_file_context") or "").strip(),
        "previewTabs": list(task.get("preview_tabs") or []),
        "activePreviewPath": str(task.get("active_preview_path") or "").strip(),
        "metadata": metadata,
    }


def _active_task_with_live_work_run(
    active_task: dict[str, Any] | None,
    live_work_run: dict[str, Any] | None,
) -> dict[str, Any] | None:
    s = _service()
    if not s._is_task_tool_backed_active_task(active_task):
        return active_task
    if not isinstance(live_work_run, dict):
        return active_task
    status = str(resolve_work_run_activity(live_work_run)["execution"])
    if not work_run_has_execution(live_work_run):
        return active_task
    updated = dict(active_task or {})
    summary = str(live_work_run.get("summary") or "").strip()
    user_message = str(live_work_run.get("userMessage") or "").strip()
    now = str(live_work_run.get("updatedAt") or "").strip()
    updated["task_id"] = str(updated.get("task_id") or live_work_run.get("runId") or "").strip()
    updated["kind"] = str(updated.get("kind") or "chat_turn").strip()
    updated["status"] = status
    updated["latest_summary"] = summary or updated.get("latest_summary") or updated.get("latestSummary") or ""
    if user_message and not str(updated.get("goal") or "").strip():
        updated["goal"] = user_message
    if user_message and not str(updated.get("title") or "").strip():
        updated["title"] = s.trim_lines(user_message, max_lines=1)
    if user_message:
        updated["last_user_message"] = user_message
    if now:
        updated["updated_at"] = now
    metadata = dict(updated.get("metadata") or {}) if isinstance(updated.get("metadata"), dict) else {}
    metadata["liveWorkRunId"] = str(live_work_run.get("runId") or "").strip()
    metadata["liveWorkRunStatus"] = status
    updated["metadata"] = metadata
    return updated


def _messages_with_live_output(
    session_id: str,
    *,
    normalized_messages: Any = None,
) -> list[dict[str, Any]]:
    s = _service()
    detail_messages = (
        list(normalized_messages or [])
        if normalized_messages is not None
        else s._session_ledger_visible_messages(session_id)
    )
    live_message = s._build_live_output_message(session_id)
    if live_message is None:
        return detail_messages
    live_metadata = (
        live_message.get("metadata")
        if isinstance(live_message.get("metadata"), dict)
        else {}
    )
    live_turn_id = str(
        live_message.get("turnId") or live_metadata.get("turnId") or ""
    ).strip()
    if live_turn_id and s._session_events_have_terminal_turn(
        s._load_session_conversation_events_cached(session_id),
        live_turn_id,
    ):
        # The journal is the Turn SSOT.  A checkpoint/live cache surviving a
        # restart or late failure cannot reopen a terminal turn in the UI.
        return detail_messages
    detail_messages = s._without_live_turn_ledger_partials(detail_messages, live_message)
    if live_turn_id:
        # Exact-turn match only: a switch recorded for an earlier turn must
        # never relabel a fresh live message. Copy-on-write keeps any cached
        # live-message structure untouched.
        live_route_fallback = _current_session_route_fallback(session_id, live_turn_id)
        if live_route_fallback:
            live_message = {**live_message, "routeFallback": live_route_fallback}
    return detail_messages + [live_message]


def _latest_message_summary(messages: list[dict[str, Any]]) -> str:
    s = _service()
    for item in reversed(messages):
        preview_source = item.get("content") or ""
        if str(item.get("role") or "").strip().lower() == "assistant":
            turn_items = [
                turn_item
                for turn_item in list(item.get("turnItems") or [])
                if isinstance(turn_item, dict)
            ]
            final_answer = next(
                (
                    str(turn_item.get("text") or "").strip()
                    for turn_item in reversed(turn_items)
                    if str(turn_item.get("type") or "").strip() == "agent_message"
                    and str(turn_item.get("phase") or "final_answer").strip() == "final_answer"
                    and str(turn_item.get("text") or "").strip()
                ),
                "",
            )
            preview_source = final_answer or preview_source
        preview = s._compact_preview_text(preview_source)
        if preview:
            return preview
    return ""


def _conversation_phase(
    conversation_id: str,
    conversation: dict[str, Any],
    *,
    active_work_run_status: str = "",
    persistent_work_runs_reconciled: bool = False,
    reconcile_work_runs: bool = True,
) -> str:
    s = _service()
    if s._is_session_stop_requested(conversation_id):
        return "stopping"
    normalized = str(conversation.get("last_turn_status") or conversation.get("lastTurnStatus") or "").strip().lower()
    normalized_active_work_run_status = str(active_work_run_status or "").strip().lower()
    should_reconcile_work_runs = reconcile_work_runs and not persistent_work_runs_reconciled
    if s._is_session_running(conversation_id) or normalized_active_work_run_status in {
        "queued",
        "running",
        "stopping",
        "paused",
    }:
        # C1: worker may still claim a hung turn after tool timeout — settle if hang criteria hit.
        if should_reconcile_work_runs:
            try:
                s.reconcile_stale_chat_turn_work_runs()
            except Exception:
                pass
        if s._is_session_running(conversation_id):
            if normalized == "queued":
                return "queued"
            return "running"
        if normalized_active_work_run_status == "queued":
            return "queued"
        if normalized_active_work_run_status:
            return "running"
        # Hang settlement may have cleared in-memory running; fall through to ready path.
    # Process-local worker is gone. If a chat_turn work-run is still marked
    # active for this session, release it so shell/top-bar stop showing "running".
    if should_reconcile_work_runs:
        # The releaser only operates on the global active entry. A recent
        # snapshot cannot make a missing/other-session entry releasable.
        stale_work_run = s._WORK_RUN_STORE.load_active_snapshot("chat_turn")
        if isinstance(stale_work_run, dict):
            owner = str(stale_work_run.get("sessionId") or "").strip()
            if not owner:
                # Preserve matching-history recovery for legacy ownerless entries.
                stale_work_run = s._active_chat_turn_work_run_for_session(conversation_id)
            elif owner != conversation_id:
                stale_work_run = None
        if isinstance(stale_work_run, dict) and work_run_has_execution(stale_work_run):
            from core.web.services.session.admission_lock import (
                session_active_work_run_owner_alive,
            )
            stale_run_id = str(stale_work_run.get("runId") or "").strip()
            if session_active_work_run_owner_alive(s, conversation_id, stale_run_id):
                # A live foreign backend still owns this turn. Process-local
                # running state cannot see it, but the owner stamp proves the
                # snapshot is not residue; projecting must not settle it.
                return "running"
            finished_at = str(stale_work_run.get("updatedAt") or s._now_timestamp()).strip() or s._now_timestamp()
            s._release_stale_chat_turn_work_run(
                session_id=conversation_id,
                finished_at=finished_at,
                summary=s.text_for(
                    s.get_web_language(),
                    zh="会话 worker 已结束，已清除残留运行态。",
                    en="Session worker finished; cleared residual running state.",
                ),
            )
    if normalized in {
        "queued",
        "failed",
        "ready",
        "completed",
        "needs_continue",
        "paused",
        "paused_limit",
        "stopped_by_user",
        "failed_provider",
        "failed_runtime",
        "superseded",
    }:
        return normalized
    if bool(conversation.get("_hasLedgerMessages")):
        return "ready"
    if "_hasLedgerMessages" not in conversation and s._ledger_visible_messages_for_session(conversation_id):
        return "ready"
    return "idle"


def _projection_edit_contract(kind: str, source_id: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    from core.agent_kernel.source_authority import projection_edit_contract

    return projection_edit_contract(kind, source_id, metadata)


def _public_prompt_assembly_manifest(prompt_assembly: Any) -> dict[str, Any]:
    if not isinstance(prompt_assembly, dict):
        return {}
    manifest: dict[str, Any] = {}
    for key in (
            "schemaVersion",
            "assemblyMode",
            "modelProtocol",
            "capabilityFingerprint",
            "permissionFingerprint",
            "stablePrefixHash",
            "sessionSnapshotHash",
            "totalEstimatedTokens",
            "budgetTokens",
    ):
        if key in prompt_assembly:
            manifest[key] = prompt_assembly.get(key)
    segments: list[dict[str, Any]] = []
    for raw_segment in prompt_assembly.get("segments") or []:
        if not isinstance(raw_segment, dict):
            continue
        segment: dict[str, Any] = {}
        for key in (
                "key",
                "tier",
                "placement",
                "stability",
                "trust",
                "source",
                "required",
                "chars",
                "contentHash",
                "estimatedTokens",
                "budgetTokens",
                "cachePolicy",
                "capabilityRequirements",
                "decision",
                "decisionReason",
                "cacheHit",
        ):
            if key in raw_segment:
                segment[key] = raw_segment.get(key)
        segments.append(segment)
    manifest["segments"] = segments
    return manifest


def _public_agent_prompt_snapshot(snapshot: Any) -> dict[str, Any]:
    if not isinstance(snapshot, dict):
        return {}
    result: dict[str, Any] = {}
    for key in (
        "schemaVersion",
        "promptTemplateId",
        "templateId",
        "name",
        "category",
        "sourcePath",
        "sourceExists",
        "contentHash",
        "contentLength",
        "corePromptSchemaVersion",
        "corePromptHash",
        "corePromptLength",
        "corePrompts",
        "promptAssemblySchemaVersion",
        "capturedAt",
        "agentId",
        "agentCode",
        "agentDisplayName",
        "reason",
    ):
        if key in snapshot:
            result[key] = snapshot.get(key)
    manifest = _public_prompt_assembly_manifest(snapshot.get("promptAssembly"))
    if manifest:
        result["promptAssembly"] = manifest
    return result


def _session_agent_status_payload(
    agent_id: str,
    agent: dict[str, Any] | None,
    *,
    hydrate_agent: bool = True,
    agent_lookup_checked: bool = False,
    persisted_status_code: str = "",
) -> dict[str, Any]:
    s = _service()
    normalized_agent_id = str(agent_id or "").strip()
    if str(persisted_status_code or "").strip() == "deleted_agent":
        return {
            "agentMissing": True,
            "agentStatusCode": "deleted_agent",
            "agentStatusMessage": s.text_for(
                s.get_web_language(),
                zh="缺少有效 Agent：当前会话绑定的 Agent 已被彻底删除，历史会话已保留但不会自动重建 Agent。",
                en="Missing valid Agent: the Agent bound to this session was permanently deleted; history is preserved without recreating it.",
            ),
        }
    if str(persisted_status_code or "").strip() == "missing_agent":
        return {
            "agentMissing": True,
            "agentStatusCode": "missing_agent",
            "agentStatusMessage": s.text_for(
                s.get_web_language(),
                zh="缺少有效 Agent：当前会话引用的 Agent 已不存在或不可用。",
                en="Missing valid Agent: this session references an Agent that no longer exists or is unavailable.",
            ),
        }
    if not normalized_agent_id:
        return {
            "agentMissing": False,
            "agentStatusCode": "",
            "agentStatusMessage": "",
        }
    if not hydrate_agent and not isinstance(agent, dict) and not agent_lookup_checked:
        return {
            "agentMissing": False,
            "agentStatusCode": "",
            "agentStatusMessage": "",
        }
    if not isinstance(agent, dict):
        return {
            "agentMissing": True,
            "agentStatusCode": "missing_agent",
            "agentStatusMessage": s.text_for(
                s.get_web_language(),
                zh="缺少有效 Agent：当前会话引用的 Agent 已不存在或不可用。",
                en="Missing valid Agent: this session references an Agent that no longer exists or is unavailable.",
            ),
        }
    if str(agent.get("status") or "active").strip().lower() == "archived":
        return {
            "agentMissing": True,
            "agentStatusCode": "archived_agent",
            "agentStatusMessage": s.text_for(
                s.get_web_language(),
                zh="缺少有效 Agent：当前会话引用的 Agent 已归档，不能继续作为可用成员运行。",
                en="Missing valid Agent: this session references an archived Agent and cannot run it as an active member.",
            ),
        }
    return {
        "agentMissing": False,
        "agentStatusCode": "",
        "agentStatusMessage": "",
    }


def _ledger_visible_messages_for_session(
    session_id: str,
    *,
    signature: tuple[Any, ...] | None = None,
) -> list[dict[str, Any]]:
    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return []
    # Callers inside the rebuild bundle pass the bundle-captured signature so
    # their store lands on the shared snapshot skeleton; everything else keeps
    # capturing the signature live at read time.
    if signature is None:
        signature = s._session_conversation_events_signature(normalized_session_id)
    entry = _ledger_projection_cache_entry(normalized_session_id, signature)
    if entry is not None and entry.get("messages") is not None:
        return list(entry["messages"])
    events = s._load_session_conversation_events_cached(normalized_session_id)
    if not events:
        return []
    messages, _active_leaf_id, _active_branch_id = s.visible_messages_with_branch_info(events)
    from .turn_steer import restore_guidance_display_messages

    messages = restore_guidance_display_messages(messages, events)
    _store_ledger_projection_cache_entry(
        normalized_session_id,
        signature,
        messages=tuple(messages),
        active_leaf_id=str(_active_leaf_id or ""),
        active_branch_id=str(_active_branch_id or ""),
    )
    return messages


def _session_branch_metadata(session_id: str) -> tuple[str, str]:
    """Return ``(activeLeafId, activeBranchId)`` for the session branch head."""

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return "", ""
    signature = s._session_conversation_events_signature(normalized_session_id)
    entry = _ledger_projection_cache_entry(normalized_session_id, signature)
    if entry is not None and entry.get("messages") is not None:
        return str(entry.get("active_leaf_id") or ""), str(entry.get("active_branch_id") or "")
    events = s._load_session_conversation_events_cached(normalized_session_id)
    if not events:
        return "", ""
    view = s.analyze_conversation_branches(events)
    _store_ledger_projection_cache_entry(
        normalized_session_id,
        signature,
        active_leaf_id=str(view.active_leaf_id or ""),
        active_branch_id=str(view.active_branch_id or ""),
    )
    return view.active_leaf_id, view.active_branch_id


def _ledger_latest_preview_messages_for_session(
    session_id: str,
    *,
    ledger_workspace_root: Path | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Return the latest summary preview without replaying unbounded tool output."""

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return [], False
    try:
        preview_slice = s.load_conversation_preview_slice(
            s.PROJECT_ROOT,
            normalized_session_id,
            event_limit=_SESSION_SUMMARY_EVENT_SCAN_LIMIT,
            ledger_workspace_root=ledger_workspace_root,
        )
    except Exception:
        preview_slice = None
    if preview_slice is not None and bool(preview_slice.safe):
        visible_messages = list(preview_slice.visible_messages or [])
        preview_messages = s._normalize_latest_preview_messages(
            normalized_session_id,
            visible_messages,
            scan_limit=_SESSION_SUMMARY_MESSAGE_SCAN_LIMIT,
        )
        if (
            bool(preview_slice.reached_start)
            or bool(preview_messages)
            or len(visible_messages) >= _SESSION_SUMMARY_MESSAGE_SCAN_LIMIT
        ):
            return preview_messages, bool(visible_messages)

    visible_messages = s._ledger_visible_messages_for_session(normalized_session_id)
    return (
        s._normalize_latest_preview_messages(
            normalized_session_id,
            visible_messages,
            scan_limit=_SESSION_SUMMARY_MESSAGE_SCAN_LIMIT,
        ),
        bool(visible_messages),
    )


def _normalize_child_handoff_context(value: Any) -> dict[str, Any] | None:
    s = _service()
    if not isinstance(value, dict):
        return None
    return {
        "source": str(value.get("source") or "").strip(),
        "parentSessionId": str(value.get("parentSessionId") or value.get("parent_session_id") or "").strip(),
        "sourceSessionId": str(value.get("sourceSessionId") or value.get("source_session_id") or "").strip(),
        "parentMessageId": str(value.get("parentMessageId") or value.get("parent_message_id") or "").strip(),
        "triggeringUserMessage": s.trim_lines(
            value.get("triggeringUserMessage") or value.get("triggering_user_message") or "",
            max_lines=8,
        ),
        "splitReason": s.trim_lines(value.get("splitReason") or value.get("split_reason") or "", max_lines=4),
        "inheritedFacts": [
            s.trim_lines(item, max_lines=2)
            for item in s._normalize_string_list(value.get("inheritedFacts") or value.get("inherited_facts"))
        ],
        "relevantFiles": s._normalize_string_list(value.get("relevantFiles") or value.get("relevant_files")),
        "relevantLogs": s._normalize_string_list(value.get("relevantLogs") or value.get("relevant_logs")),
        "constraints": [s.trim_lines(item, max_lines=2) for item in s._normalize_string_list(value.get("constraints"))],
        "excludedContextSummary": s.trim_lines(
            value.get("excludedContextSummary") or value.get("excluded_context_summary") or "",
            max_lines=4,
        ),
    }


def _normalize_child_result_card(value: Any) -> dict[str, Any] | None:
    s = _service()
    if not isinstance(value, dict):
        return None
    title = s.trim_lines(value.get("title") or "", max_lines=1).strip()
    summary = s.trim_lines(value.get("summary") or "", max_lines=4).strip()
    if not title and not summary:
        return None
    return {
        "status": str(value.get("status") or "").strip(),
        "title": title,
        "summary": summary,
        "changedFiles": s._normalize_string_list(value.get("changedFiles") or value.get("changed_files")),
        "validations": [
            s.trim_lines(item, max_lines=2)
            for item in s._normalize_string_list(value.get("validations"))
        ],
        "nextStep": s.trim_lines(value.get("nextStep") or value.get("next_step") or "", max_lines=2),
        "updatedAt": str(value.get("updatedAt") or value.get("updated_at") or "").strip(),
    }


def _load_conversations(
    *,
    repair: bool = True,
    agent_by_id: dict[str, dict[str, Any]] | None = None,
    hidden_team_member_agent_ids: set[str] | None = None,
    lightweight: bool = False,
    defer_hidden_previews: bool = False,
    phase_timings: dict[str, int] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    s = _service()
    wait_started_at = s._perf_counter()
    with s._CHAT_STATE_LOCK, s.chat_state_transaction(s.PROJECT_ROOT):
        if phase_timings is not None:
            phase_timings["chatStateWaitMs"] = s._elapsed_ms(wait_started_at)
        read_started_at = s._perf_counter()
        payload = s.load_chat_state(s.PROJECT_ROOT)
        if phase_timings is not None:
            phase_timings["chatStateReadMs"] = s._elapsed_ms(read_started_at)
        normalize_started_at = s._perf_counter()
        if repair:
            payload = s._repair_stale_running_conversations(payload)
        active_id = str(payload.get("active_conversation_id") or s.DEFAULT_CHAT_CONVERSATION_ID).strip()
        conversations: list[dict[str, Any]] = []
        agent_by_id = agent_by_id if agent_by_id is not None else s._agent_lookup_for_conversations()
        hidden_team_member_agent_ids = (
            hidden_team_member_agent_ids
            if hidden_team_member_agent_ids is not None
            else s._agent_directory_stub_hidden_team_member_ids()
        )
        ledger_workspace_root = None
        if lightweight:
            try:
                ledger_workspace_root = s.conversation_ledger_workspace_root(
                    s.PROJECT_ROOT
                )
            except Exception:
                ledger_workspace_root = None
        if repair:
            s._repair_child_root_agent_direct_session_bindings(payload, agent_by_id=agent_by_id)
        dirty_runtime_rows: list[dict[str, Any]] = []
        for raw in list(payload.get("conversations") or []):
            if repair and isinstance(raw, dict):
                row_changed = s._ensure_conversation_agent_metadata(raw, agent_by_id=agent_by_id)
                row_changed = s._ensure_conversation_workspace_metadata(raw) or row_changed
                if row_changed:
                    dirty_runtime_rows.append(raw)
            conversation = s._normalize_conversation(
                raw,
                agent_by_id=agent_by_id,
                hidden_team_member_agent_ids=hidden_team_member_agent_ids,
                ensure_workspace=repair,
                lightweight=lightweight,
                load_message_preview=not (lightweight and defer_hidden_previews),
                phase_timings=phase_timings,
                ledger_workspace_root=ledger_workspace_root,
            )
            if (
                conversation is not None
                and lightweight
                and defer_hidden_previews
                and s._session_agent_visible_in_indexes(conversation)
            ):
                messages, has_ledger_messages = _load_lightweight_conversation_preview(
                    conversation["id"],
                    raw.get("messages") or [],
                    phase_timings=phase_timings,
                    ledger_workspace_root=ledger_workspace_root,
                )
                conversation["messages"] = messages
                conversation["_hasLedgerMessages"] = has_ledger_messages
            if conversation is not None:
                conversations.append(conversation)
        if dirty_runtime_rows:
            payload["updated_at"] = s._now_timestamp()
            s._persist_dirty_session_runtime_rows(dirty_runtime_rows)
        if phase_timings is not None:
            phase_timings["conversationNormalizeMs"] = s._elapsed_ms(normalize_started_at)
        return active_id or s.DEFAULT_CHAT_CONVERSATION_ID, conversations


def _append_agent_directory_conversations(
    conversations: list[dict[str, Any]],
    *,
    agent_by_id: dict[str, dict[str, Any]] | None = None,
    hidden_team_member_agent_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    s = _service()
    by_session_id = {
        str(item.get("id") or "").strip(): item
        for item in conversations
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }
    result = list(conversations)
    indexed_sessions: list[tuple[dict[str, Any], str]] = []
    try:
        agents = list((agent_by_id if agent_by_id is not None else s._agent_lookup_for_conversations()).values())
    except Exception:
        return result
    hidden_team_member_agent_ids = (
        hidden_team_member_agent_ids
        if hidden_team_member_agent_ids is not None
        else s._agent_directory_stub_hidden_team_member_ids()
    )
    for agent in agents:
        if not isinstance(agent, dict):
            continue
        if str(agent.get("status") or "active").strip().lower() == "archived":
            continue
        session_id = str(agent.get("directSessionId") or "").strip()
        agent_id = str(agent.get("agentId") or "").strip()
        if not session_id or not agent_id or session_id in by_session_id:
            continue
        if s._agent_directory_stub_hidden_from_user_index(agent, hidden_team_member_agent_ids):
            continue
        # Intentional delete/clear/reset: never append a stub for a deleted session.
        if s._is_session_workspace_intentionally_deleted(session_id):
            continue
        conversation = s._agent_directory_conversation_stub(
            agent,
            session_id=session_id,
            hidden_team_member_agent_ids=hidden_team_member_agent_ids,
        )
        result.append(conversation)
        by_session_id[session_id] = conversation
        indexed_sessions.append((agent, session_id))
    s._record_agent_directory_conversation_index_events(indexed_sessions)
    return result


def _agent_lookup_for_conversations(
    *,
    session_id: str = "",
    agent_ids: tuple[str, ...] | None = None,
) -> dict[str, dict[str, Any]]:
    s = _service()
    s._sync_agent_directory_project_root()
    if session_id or agent_ids is not None:
        agents = s.agent_directory_service.load_agent_records(
            agent_ids=agent_ids or (),
            direct_session_ids=(session_id,) if session_id else (),
        )
    else:
        agents = s.agent_directory_service.load_state().get("agents") or []
    avatar_url_cache: dict[str, str] = {}
    return {
        str(item.get("agentId") or "").strip(): s._conversation_agent_from_state(
            item,
            avatar_url_cache=avatar_url_cache,
        )
        for item in agents
        if isinstance(item, dict) and str(item.get("agentId") or "").strip()
    }


def _empty_direct_agent_session_hidden_from_index(
    conversation: dict[str, Any],
    hidden_team_member_agent_ids: set[str],
) -> bool:
    """Hide stale empty Agent recovery channels while preserving real conversations."""
    s = _service()

    session_id = str(conversation.get("id") or conversation.get("conversation_id") or "").strip()
    if bool(conversation.get("_hasLedgerMessages")):
        return False
    if "_hasLedgerMessages" not in conversation and s._ledger_visible_messages_for_session(session_id):
        return False
    if isinstance(conversation.get("activeTask"), dict) and conversation.get("activeTask"):
        return False
    if str(conversation.get("sessionKind") or "main").strip().lower() != "main":
        return False
    agent = conversation.get("_agent")
    if not isinstance(agent, dict):
        return False
    if not session_id or str(agent.get("directSessionId") or "").strip() != session_id:
        return False
    return s._agent_directory_stub_hidden_from_user_index(agent, hidden_team_member_agent_ids)


def _session_agent_visible_in_indexes(summary: dict[str, Any]) -> bool:
    s = _service()
    conversation_index_kind = str(summary.get("conversationIndexKind") or "").strip()
    conversation_index_visibility = str(summary.get("conversationIndexVisibility") or "").strip()
    experiment_binding = summary.get("experimentBinding") or summary.get("experiment_binding")
    experiment_agent_id = (
        str(experiment_binding.get("agentId") or "").strip()
        if isinstance(experiment_binding, dict)
        else ""
    )
    experiment_bound = bool(
        isinstance(experiment_binding, dict)
        and str(experiment_binding.get("teamId") or "").strip()
        and str(experiment_binding.get("researchProjectId") or "").strip()
        and experiment_agent_id
        and experiment_agent_id == str(summary.get("agentId") or "").strip()
    )
    if str(summary.get("agentStatusCode") or "").strip() == "deleted_agent":
        if bool(summary.get("hiddenFromIndex") or summary.get("hidden_from_index")):
            return False
        return True
    if bool(summary.get("agentMissing")):
        return False
    if conversation_index_kind == s.agent_directory_service.CONVERSATION_INDEX_KIND_INVALID:
        return True
    if conversation_index_visibility == s.agent_directory_service.CONVERSATION_INDEX_VISIBILITY_TEAM_PRIVATE:
        return experiment_bound and not bool(
            summary.get("hiddenFromIndex") or summary.get("hidden_from_index")
        )
    if conversation_index_visibility == s.agent_directory_service.CONVERSATION_INDEX_VISIBILITY_HIDDEN:
        return False
    if conversation_index_kind in {
        s.agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT,
        s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN,
    }:
        return (
            conversation_index_kind == s.agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT
            and experiment_bound
            and not bool(summary.get("hiddenFromIndex") or summary.get("hidden_from_index"))
        )
    if bool(summary.get("hiddenFromIndex") or summary.get("hidden_from_index")):
        return False
    if str(summary.get("sessionKind") or "").strip().lower() == "child":
        return False
    if str(summary.get("sessionKind") or "").strip().lower() == "supervised":
        return False
    if not bool(str(summary.get("agentId") or "").strip()):
        return True
    return not bool(summary.get("agentMissing"))


def _with_direct_session_agent_for_summary(
    conversation: dict[str, Any],
    *,
    agent_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Attach a direct-session Agent to a lightweight summary copy without repairing state."""
    s = _service()

    session_id = str(conversation.get("id") or conversation.get("conversation_id") or "").strip()
    if not session_id:
        return conversation
    existing_agent_id = str(conversation.get("agentId") or conversation.get("agent_id") or "").strip()
    existing_agent = s._agent_from_lookup(agent_by_id, existing_agent_id) if existing_agent_id else None
    if existing_agent is not None:
        updated = dict(conversation)
        updated["_agent"] = dict(existing_agent)
        updated["_agentLookupChecked"] = True
        return updated
    if existing_agent_id:
        return conversation
    for agent in agent_by_id.values():
        if not isinstance(agent, dict):
            continue
        if str(agent.get("status") or "active").strip().lower() == "archived":
            continue
        agent_id = str(agent.get("agentId") or "").strip()
        if not agent_id or str(agent.get("directSessionId") or "").strip() != session_id:
            continue
        updated = dict(conversation)
        updated["agent_id"] = agent_id
        updated["agentId"] = agent_id
        updated["_agent"] = dict(agent)
        updated["_agentLookupChecked"] = True
        updated["agentMissingId"] = ""
        updated["agentMissing"] = False
        updated["agentStatusCode"] = ""
        updated["agentDirectSessionMismatch"] = False
        updated["agentPrimaryDirectSessionId"] = ""
        return updated
    return conversation


def _timestamp_sort_key(value: str) -> float:
    parsed = parse_timestamp_utc(value)
    if parsed is None:
        return 0.0
    return parsed.timestamp()


def _is_default_empty_session_title(title: str) -> bool:
    s = _service()
    normalized = str(title or "").strip()
    # Keep in sync with web isDefaultNewSessionTitle (create placeholders / action labels).
    return normalized in {
        s.DEFAULT_CHAT_CONVERSATION_TITLE,
        "新会话",
        "新建会话",
        "新对话",
        "默认对话",
        "New session",
        "New chat",
        "Untitled",
    }


def _agent_inbox_pending_count_for_summary(agent: dict[str, Any] | None) -> int:
    s = _service()
    if not isinstance(agent, dict):
        return 0
    inbox_path = s.agent_directory_service._agent_workspace_event_path(
        agent,
        "agent_inbox_messages.jsonl",
    )
    return s.agent_directory_service._count_jsonl_matching_status(
        inbox_path,
        status="pending",
    )
