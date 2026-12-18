"""Session conversation ledger bridge: events cache, append, ledger seq.

Claim scope: journal/ledger read cache + append/invalidate + sequence helpers.
Do not put submit/worker/stream publish, live_output recovery, or DTO projection here.

``project_root`` is injectable so the session_service facade can forward its
monkeypatchable ``PROJECT_ROOT`` (tests and agent-kernel root binding).
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from core.chat.conversation_ledger import (
    append_conversation_event,
    conversation_ledger_path,
    latest_ledger_sequence,
    load_conversation_events,
)
from core.chat.session_catalog import notify_session_catalog_dirty
from core.chat.turn_journal import (
    TERMINAL_EVENTS,
    append_turn_events,
    set_turn_transition_guard_hook,
)
from core.infrastructure.cache_memory_budget import (
    estimate_event_file_bytes,
    evict_lru_entries,
)

from ..runtime_scene_service import record_runtime_scene_event

DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[4]
# Alias for package-local defaults / direct module tests.
PROJECT_ROOT = DEFAULT_PROJECT_ROOT

SESSION_CONVERSATION_EVENTS_CACHE_MAX_ENTRIES = 64
_SESSION_CONVERSATION_EVENTS_CACHE_MAX_ENTRIES = SESSION_CONVERSATION_EVENTS_CACHE_MAX_ENTRIES
# Parsed journal events are several times the JSONL byte size; cap the whole
# cache so a few long sessions cannot pin unbounded event object graphs.
SESSION_CONVERSATION_EVENTS_CACHE_MAX_BYTES = 256 * 1024 * 1024
_SESSION_CONVERSATION_EVENTS_CACHE_MAX_BYTES = SESSION_CONVERSATION_EVENTS_CACHE_MAX_BYTES

_SESSION_CONVERSATION_EVENTS_CACHE_LOCK = threading.Lock()
_SESSION_CONVERSATION_EVENTS_CACHE_CONDITION = threading.Condition(
    _SESSION_CONVERSATION_EVENTS_CACHE_LOCK
)
_SESSION_CONVERSATION_EVENTS_CACHE: dict[str, dict[str, Any]] = {}
_SESSION_CONVERSATION_EVENTS_INFLIGHT: dict[str, tuple[object, float]] = {}
_SESSION_EVENTS_INFLIGHT_STALE_SECONDS = 30.0
_SESSION_EVENTS_INFLIGHT_POLL_SECONDS = 5.0


def _perf_counter() -> float:
    return time.perf_counter()


def _elapsed_ms(started_at: float) -> float:
    return max(0.0, round((_perf_counter() - started_at) * 1000, 2))


def _resolve_project_root(project_root: Path | None) -> Path:
    return Path(project_root) if project_root is not None else Path(PROJECT_ROOT)


def session_conversation_events_signature(
    session_id: str,
    *,
    project_root: Path | None = None,
) -> tuple[str, int, int, int]:
    """Cheap signature for ledger file + latest sequence."""

    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return ("", 0, -1, -1)
    root = _resolve_project_root(project_root)
    path = conversation_ledger_path(root, normalized_session_id)
    try:
        stat = path.stat()
        modified_ns = int(stat.st_mtime_ns)
        size = int(stat.st_size)
    except OSError:
        modified_ns = -1
        size = -1
    try:
        sequence = latest_ledger_sequence(root, normalized_session_id)
    except Exception:
        sequence = 0
    return (str(path), int(sequence or 0), modified_ns, size)


def _session_conversation_events_cache_weight(entry: Any) -> int:
    if isinstance(entry, dict):
        stored = entry.get("weight")
        if isinstance(stored, (int, float)) and stored > 0:
            return int(stored)
        signature = entry.get("signature")
        if isinstance(signature, (tuple, list)) and len(signature) >= 4:
            return estimate_event_file_bytes(signature[3])
    return estimate_event_file_bytes(0)


def _session_conversation_events_cache_recency(entry: Any) -> float:
    if isinstance(entry, dict):
        return float(entry.get("last_access") or 0.0)
    return 0.0


def prune_session_conversation_events_cache_locked() -> None:
    evict_lru_entries(
        _SESSION_CONVERSATION_EVENTS_CACHE,
        max_entries=_SESSION_CONVERSATION_EVENTS_CACHE_MAX_ENTRIES,
        max_bytes=_SESSION_CONVERSATION_EVENTS_CACHE_MAX_BYTES,
        weight_of=lambda _key, entry: _session_conversation_events_cache_weight(entry),
        recency_of=lambda _key, entry: _session_conversation_events_cache_recency(entry),
    )


# Per-process resolve cache: Path.resolve() is a slow syscall on Windows and
# every cache-key build used to re-resolve the same project root. Keys are
# immutable strings and the set of distinct roots in a process is tiny, so a
# plain dict is enough (CPython get/set are atomic; no unbounded growth, no
# invalidation). If a root's resolved identity could ever change in-process
# (e.g. symlink retargeting), clear this dict — the events cache only loses
# its warm namespace, never correctness.
_RESOLVED_ROOT_CACHE: dict[str, str] = {}


def _cache_key(root: Path, session_id: str) -> str:
    raw_root = str(root)
    resolved_root = _RESOLVED_ROOT_CACHE.get(raw_root)
    if resolved_root is None:
        resolved_root = str(Path(root).resolve())
        _RESOLVED_ROOT_CACHE[raw_root] = resolved_root
    return f"{resolved_root}:{str(session_id or '').strip()}"


def invalidate_session_conversation_events_cache(session_id: str = "") -> None:
    normalized_session_id = str(session_id or "").strip()
    with _SESSION_CONVERSATION_EVENTS_CACHE_CONDITION:
        if normalized_session_id:
            suffix = f":{normalized_session_id}"
            stale_keys = [
                key
                for key in _SESSION_CONVERSATION_EVENTS_CACHE
                if key.endswith(suffix)
            ]
            for key in stale_keys:
                _SESSION_CONVERSATION_EVENTS_CACHE.pop(key, None)
            for key in [
                key
                for key in _SESSION_CONVERSATION_EVENTS_INFLIGHT
                if key.endswith(suffix)
            ]:
                _SESSION_CONVERSATION_EVENTS_INFLIGHT.pop(key, None)
        else:
            _SESSION_CONVERSATION_EVENTS_CACHE.clear()
            _SESSION_CONVERSATION_EVENTS_INFLIGHT.clear()
        _SESSION_CONVERSATION_EVENTS_CACHE_CONDITION.notify_all()


def load_session_conversation_events_cached(
    session_id: str,
    *,
    project_root: Path | None = None,
) -> list[Any]:
    """Load ledger events with signature cache + single-flight inflight wait.

    Inflight slots carry a start timestamp and waiters take over a slot that
    exceeded ``_SESSION_EVENTS_INFLIGHT_STALE_SECONDS`` — a stuck or leaked
    owner (load hanging on AV/file-lock, or a BaseException escaping the
    ``except Exception`` cleanup) otherwise blocks every ledger read of that
    session forever. Mirrors the stale-takeover protection in list_cache.
    """

    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return []
    root = _resolve_project_root(project_root)
    cache_key = _cache_key(root, normalized_session_id)
    owner = object()
    while True:
        signature = session_conversation_events_signature(
            normalized_session_id,
            project_root=root,
        )
        now = _perf_counter()
        with _SESSION_CONVERSATION_EVENTS_CACHE_CONDITION:
            cached = _SESSION_CONVERSATION_EVENTS_CACHE.get(cache_key)
            if cached and cached.get("signature") == signature:
                cached["last_access"] = now
                return list(cached.get("events") or ())
            inflight = _SESSION_CONVERSATION_EVENTS_INFLIGHT.get(cache_key)
            if inflight is None or (now - inflight[1]) >= _SESSION_EVENTS_INFLIGHT_STALE_SECONDS:
                _SESSION_CONVERSATION_EVENTS_INFLIGHT[cache_key] = (owner, now)
                break
            _SESSION_CONVERSATION_EVENTS_CACHE_CONDITION.wait(timeout=_SESSION_EVENTS_INFLIGHT_POLL_SECONDS)

    try:
        events = list(load_conversation_events(root, normalized_session_id) or [])
    except BaseException:
        # BaseException：KeyboardInterrupt/SystemExit 也必须释放槽位，
        # 否则该会话的所有后续读都在 wait() 上永久阻塞。
        with _SESSION_CONVERSATION_EVENTS_CACHE_CONDITION:
            inflight = _SESSION_CONVERSATION_EVENTS_INFLIGHT.get(cache_key)
            if inflight is not None and inflight[0] is owner:
                _SESSION_CONVERSATION_EVENTS_INFLIGHT.pop(cache_key, None)
            _SESSION_CONVERSATION_EVENTS_CACHE_CONDITION.notify_all()
        raise
    with _SESSION_CONVERSATION_EVENTS_CACHE_CONDITION:
        inflight = _SESSION_CONVERSATION_EVENTS_INFLIGHT.get(cache_key)
        if inflight is not None and inflight[0] is owner:
            weight = estimate_event_file_bytes(signature[3] if len(signature) > 3 else 0)
            if weight > _SESSION_CONVERSATION_EVENTS_CACHE_MAX_BYTES:
                # Oversized single sessions bypass the cache (graceful skip)
                # instead of evicting every smaller entry or exceeding budget.
                _SESSION_CONVERSATION_EVENTS_CACHE.pop(cache_key, None)
            else:
                _SESSION_CONVERSATION_EVENTS_CACHE[cache_key] = {
                    "signature": signature,
                    "events": tuple(events),
                    "last_access": now,
                    "weight": weight,
                }
            _SESSION_CONVERSATION_EVENTS_INFLIGHT.pop(cache_key, None)
            prune_session_conversation_events_cache_locked()
        _SESSION_CONVERSATION_EVENTS_CACHE_CONDITION.notify_all()
        return list(events)


def load_session_conversation_events_snapshot(
    session_id: str,
    *,
    project_root: Path | None = None,
) -> list[Any]:
    """Return the current session ledger snapshot through the shared signature cache."""

    return load_session_conversation_events_cached(session_id, project_root=project_root)


def _conversation_events_by_correlation(
    events: list[Any] | tuple[Any, ...],
) -> dict[tuple[str, str], tuple[Any, ...]]:
    indexed: dict[tuple[str, str], list[Any]] = {}
    for event in events:
        event_type = str(getattr(event, "event_type", "") or "").strip()
        correlation_id = str(getattr(event, "correlation_id", "") or "").strip()
        if not event_type or not correlation_id:
            continue
        indexed.setdefault((event_type, correlation_id), []).append(event)
    return {key: tuple(value) for key, value in indexed.items()}


def load_session_conversation_events_by_correlation(
    session_id: str,
    *,
    event_type: str,
    correlation_id: str,
    project_root: Path | None = None,
) -> list[Any]:
    """Return ledger events matching one exact event type and correlation id."""

    normalized_session_id = str(session_id or "").strip()
    normalized_event_type = str(event_type or "").strip()
    normalized_correlation_id = str(correlation_id or "").strip()
    if not normalized_session_id or not normalized_event_type or not normalized_correlation_id:
        return []

    root = _resolve_project_root(project_root)
    cache_key = _cache_key(root, normalized_session_id)
    signature = session_conversation_events_signature(normalized_session_id, project_root=root)
    with _SESSION_CONVERSATION_EVENTS_CACHE_CONDITION:
        cached = _SESSION_CONVERSATION_EVENTS_CACHE.get(cache_key)
        if cached and cached.get("signature") == signature:
            cached["last_access"] = _perf_counter()
            index = cached.get("correlation_index")
            if not isinstance(index, dict):
                index = _conversation_events_by_correlation(cached.get("events") or ())
                cached["correlation_index"] = index
            return list(index.get((normalized_event_type, normalized_correlation_id), ()))

    events = load_session_conversation_events_cached(normalized_session_id, project_root=root)
    signature = session_conversation_events_signature(normalized_session_id, project_root=root)
    with _SESSION_CONVERSATION_EVENTS_CACHE_CONDITION:
        cached = _SESSION_CONVERSATION_EVENTS_CACHE.get(cache_key)
        if cached and cached.get("signature") == signature:
            cached["last_access"] = _perf_counter()
            index = cached.get("correlation_index")
            if not isinstance(index, dict):
                index = _conversation_events_by_correlation(cached.get("events") or events)
                cached["correlation_index"] = index
            return list(index.get((normalized_event_type, normalized_correlation_id), ()))

    return [
        event
        for event in events
        if str(getattr(event, "event_type", "") or "").strip() == normalized_event_type
        and str(getattr(event, "correlation_id", "") or "").strip() == normalized_correlation_id
    ]


def session_ledger_sequence(
    session_id: str,
    *,
    project_root: Path | None = None,
) -> int:
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return 0
    root = _resolve_project_root(project_root)
    try:
        return latest_ledger_sequence(root, normalized_session_id)
    except Exception:
        return 0


def append_session_conversation_event(
    session_id: str,
    turn_id: str,
    event_type: str,
    *,
    status: str = "",
    payload: dict[str, Any] | None = None,
    source: str = "session_service",
    visible_in_model: bool = True,
    projection_kind: str = "",
    tool_call_id: str = "",
    correlation_id: str = "",
    source_kind: str = "",
    parent_event_id: str = "",
    project_root: Path | None = None,
) -> Any | None:
    """Append a ledger event and invalidate the session events cache."""

    normalized_session_id = str(session_id or "").strip()
    normalized_event_type = str(event_type or "").strip()
    if not normalized_session_id or not normalized_event_type:
        return
    root = _resolve_project_root(project_root)
    started_at = _perf_counter()
    try:
        event = append_conversation_event(
            root,
            normalized_session_id,
            str(turn_id or "").strip(),
            normalized_event_type,
            status=status,
            payload=payload or {},
            source=source,
            visible_in_model=visible_in_model,
            projection_kind=projection_kind,
            tool_call_id=tool_call_id,
            correlation_id=correlation_id,
            source_kind=source_kind,
            parent_event_id=parent_event_id,
        )
        invalidate_session_conversation_events_cache(normalized_session_id)
        try:
            sequence = latest_ledger_sequence(root, normalized_session_id)
        except Exception:
            sequence = 0
        notify_session_catalog_dirty(
            root,
            normalized_session_id,
            f"journal:{sequence}",
        )
        if normalized_event_type in TERMINAL_EVENTS:
            try:
                record_runtime_scene_event(
                    "conversation",
                    "conversation_ledger",
                    "conversation.ledger.terminal_committed",
                    level="info",
                    outcome="completed",
                    message="Committed a terminal chat turn event to the conversation ledger.",
                    fields={
                        "sessionId": normalized_session_id,
                        "turnId": str(turn_id or "").strip(),
                        "eventType": normalized_event_type,
                        "status": str(getattr(event, "status", status) or "").strip()[:80],
                        "sequence": max(0, int(getattr(event, "sequence", sequence) or 0)),
                        "eventId": str(getattr(event, "event_id", "") or "").strip()[:160],
                        "durationMs": _elapsed_ms(started_at),
                        "durability": "fsync",
                    },
                    lifecycle=True,
                )
            except Exception:
                pass
        return event
    except Exception as exc:
        try:
            error_message_length = len(str(exc))
            record_runtime_scene_event(
                "conversation",
                "conversation_ledger",
                "conversation.ledger.append_failed",
                level="warning",
                outcome="failed",
                message="Failed to append a chat conversation ledger event.",
                fields={
                    "sessionId": normalized_session_id,
                    "turnId": str(turn_id or "").strip(),
                    "eventType": normalized_event_type,
                    "errorType": type(exc).__name__,
                    "errorMessageLength": error_message_length,
                    "durationMs": _elapsed_ms(started_at),
                },
                lifecycle=True,
            )
        except Exception:
            pass
        raise


def append_session_conversation_events_batch(
    session_id: str,
    turn_id: str,
    event_specs: list[dict[str, Any]],
    *,
    project_root: Path | None = None,
) -> list[Any]:
    """Append several ledger events inside one journal lock section.

    A guide admission and its user message must not land separately: half a
    pair leaves a message nobody adopts, or an adoption for a row that does not
    exist. Sequence allocation, post-terminal guards and cache invalidation stay
    identical to sequential appends.
    """

    normalized_session_id = str(session_id or "").strip()
    specs = [dict(spec) for spec in (event_specs or []) if isinstance(spec, dict)]
    if not normalized_session_id or not specs:
        return []
    root = _resolve_project_root(project_root)
    started_at = _perf_counter()
    try:
        events = append_turn_events(
            root,
            normalized_session_id,
            str(turn_id or "").strip(),
            specs,
        )
        invalidate_session_conversation_events_cache(normalized_session_id)
        try:
            sequence = latest_ledger_sequence(root, normalized_session_id)
        except Exception:
            sequence = 0
        notify_session_catalog_dirty(
            root,
            normalized_session_id,
            f"journal:{sequence}",
        )
        return list(events or [])
    except Exception as exc:
        try:
            record_runtime_scene_event(
                "conversation",
                "conversation_ledger",
                "conversation.ledger.append_failed",
                level="warning",
                outcome="failed",
                message="Failed to append a chat conversation ledger event batch.",
                fields={
                    "sessionId": normalized_session_id,
                    "turnId": str(turn_id or "").strip(),
                    "eventCount": len(specs),
                    "errorType": type(exc).__name__,
                    "errorMessageLength": len(str(exc)),
                    "durationMs": _elapsed_ms(started_at),
                },
                lifecycle=True,
            )
        except Exception:
            pass
        raise


# Private aliases matching historical session_service names (module-direct use).
_session_conversation_events_signature = session_conversation_events_signature
_prune_session_conversation_events_cache_locked = prune_session_conversation_events_cache_locked
_invalidate_session_conversation_events_cache = invalidate_session_conversation_events_cache
_load_session_conversation_events_cached = load_session_conversation_events_cached
_session_ledger_sequence = session_ledger_sequence
_append_session_conversation_event = append_session_conversation_event
_append_session_conversation_events_batch = append_session_conversation_events_batch


def _record_turn_transition_guard_scene_event(record: dict[str, Any]) -> None:
    """Forward one transition-table violation into the runtime scene log.

    Sink for the shadow-first turn transition guard: keeps the disorder visible
    (same funnel as ``chat.capture.write_dropped``) without intercepting the
    write. The record is already bounded and payload-free; only identity,
    category, and reason fields are re-bounded here for the scene log.
    """

    try:
        mode = str(record.get("mode") or "shadow").strip()
        record_runtime_scene_event(
            "conversation",
            "turn_transition_guard",
            "conversation.turn.transition_violation",
            level="warning",
            outcome="discarded" if mode == "enforce" else "observed",
            message="Turn journal event failed the declarative transition table.",
            fields={
                "guardMode": mode,
                "sessionId": str(record.get("sessionId") or "")[:80],
                "turnId": str(record.get("turnId") or "")[:80],
                "eventType": str(record.get("eventType") or "")[:80],
                "phase": str(record.get("phase") or "")[:40],
                "priorEventCount": max(0, int(record.get("priorEventCount") or 0)),
                "priorHasTurnStarted": bool(record.get("priorHasTurnStarted")),
                "priorTerminalType": str(record.get("priorTerminalType") or "")[:40],
                "reason": str(record.get("reason") or "")[:200],
            },
        )
    except Exception:
        pass


_register_turn_transition_guard_hook_done = False


def _register_turn_transition_guard_hook() -> None:
    global _register_turn_transition_guard_hook_done
    if _register_turn_transition_guard_hook_done:
        return
    _register_turn_transition_guard_hook_done = True
    try:
        set_turn_transition_guard_hook(_record_turn_transition_guard_scene_event)
    except Exception:
        _register_turn_transition_guard_hook_done = False


# The session services are the production append path for the turn journal;
# register the shadow guard's telemetry sink once at import so even the first
# append of a process reports violations. Idempotent and best-effort.
_register_turn_transition_guard_hook()
