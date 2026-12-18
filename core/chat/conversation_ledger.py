# -*- coding: utf-8 -*-
"""Single-source conversation ledger.

The ledger is the authoritative append-only event stream for a chat session.
UI snapshots, model context, recovery state, and stream ordering must be
derived from this stream instead of maintaining independent facts.

The current physical storage is the turn journal JSONL file, exposed through
this ledger API so conversation-flow code has one stable source of truth.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
import threading
import time
from typing import Any, Iterable

from core.infrastructure.cache_memory_budget import (
    estimate_event_file_bytes,
    evict_lru_entries,
)

from .turn_journal import (
    AUDIT_ONLY_EVENT_TYPES,
    EVENT_ASSISTANT_DELTA_COMMITTED,
    EVENT_ASSISTANT_MESSAGE,
    EVENT_ASSISTANT_PARTIAL,
    EVENT_BRANCH_REBASE,
    EVENT_CLI_SESSION_LIFECYCLE,
    EVENT_CLI_TASK_RESULT,
    EVENT_CLI_TASK_SENT,
    EVENT_COMPACTION_CHECKPOINT,
    EVENT_COMPRESSION_ATTEMPT,
    EVENT_TOOL_CALL_STARTED,
    EVENT_TOOL_RESULT,
    EVENT_TURN_COMPLETED,
    EVENT_TURN_CONTEXT,
    EVENT_TURN_FAILED,
    EVENT_TURN_INTERRUPTED,
    EVENT_TURN_STARTED,
    EVENT_TURN_STEER,
    EVENT_USER_MESSAGE,
    MODEL_VISIBLE_EVENT_TYPES,
    TURN_INTERRUPTED_MARKER,
    TurnJournalEvent,
    VOLATILE_MODEL_EVENT_TYPES,
    append_interrupted_if_open,
    append_canonical_turn_outcome,
    append_turn_event,
    event_has_model_projection,
    event_projection_category,
    fold_active_events,
    latest_turn_sequence,
    latest_open_turn_id,
    load_latest_turn_events_for_preview,
    load_turn_events,
    model_messages_from_events,
    model_visible_messages_from_events,
    session_turn_items_from_events,
    rewrite_turn_events,
    turn_journal_path,
    turn_journal_workspace_root,
)
from .context_compression_ledger import (
    append_context_compression_checkpoint,
    append_context_compression_attempt,
    apply_context_compression_checkpoints,
    context_compression_projection,
    latest_context_compression_checkpoint,
)


ConversationLedgerEvent = TurnJournalEvent
_CONVERSATION_EVENT_READ_SNAPSHOT: ContextVar[
    dict[tuple[Path, str], tuple[ConversationLedgerEvent, ...]] | None
] = ContextVar("conversation_event_read_snapshot", default=None)


@dataclass(frozen=True)
class ConversationLedgerProjection:
    """A deterministic projection derived from ledger events."""

    events: list[ConversationLedgerEvent]
    model_messages: list[dict[str, Any]] = field(default_factory=list)
    visible_messages: list[dict[str, Any]] = field(default_factory=list)
    latest_seq: int = 0
    latest_event_id: str = ""
    open_turn_id: str = ""

    def to_metadata(self) -> dict[str, Any]:
        return {
            "ledgerSeq": self.latest_seq,
            "ledgerEventId": self.latest_event_id,
            "openTurnId": self.open_turn_id,
            "eventCount": len(self.events),
        }


@dataclass(frozen=True)
class ConversationLedgerPreviewSlice:
    """A bounded latest-message projection with explicit fallback signals."""

    visible_messages: list[dict[str, Any]] = field(default_factory=list)
    reached_start: bool = False
    safe: bool = False


def conversation_ledger_path(project_root: Path, session_id: str) -> Path:
    return turn_journal_path(project_root, session_id)


def append_conversation_event(
    project_root: Path,
    session_id: str,
    turn_id: str,
    event_type: str,
    *,
    status: str = "",
    payload: dict[str, Any] | None = None,
    source: str = "",
    timestamp: str = "",
    parent_event_id: str = "",
    visible_in_model: bool = True,
    projection_kind: str = "",
    provider_role: str = "",
    tool_call_id: str = "",
    correlation_id: str = "",
    source_kind: str = "",
) -> ConversationLedgerEvent:
    return append_turn_event(
        project_root,
        session_id,
        turn_id,
        event_type,
        status=status,
        payload=payload,
        source=source,
        timestamp=timestamp,
        parent_event_id=parent_event_id,
        visible_in_model=visible_in_model,
        projection_kind=projection_kind,
        provider_role=provider_role,
        tool_call_id=tool_call_id,
        correlation_id=correlation_id,
        source_kind=source_kind,
    )


def append_conversation_turn_outcome(
    project_root: Path,
    session_id: str,
    turn_id: str,
    outcome: Any,
) -> list[ConversationLedgerEvent]:
    return append_canonical_turn_outcome(project_root, session_id, turn_id, outcome)


@contextmanager
def conversation_event_read_snapshot():
    """Reuse ledger reads inside one explicitly bounded read-only operation."""

    token = _CONVERSATION_EVENT_READ_SNAPSHOT.set({})
    try:
        yield
    finally:
        _CONVERSATION_EVENT_READ_SNAPSHOT.reset(token)


def load_conversation_events(project_root: Path, session_id: str) -> list[ConversationLedgerEvent]:
    snapshot = _CONVERSATION_EVENT_READ_SNAPSHOT.get()
    if snapshot is None:
        return load_turn_events(project_root, session_id)
    cache_key = (Path(project_root), str(session_id or "").strip())
    cached = snapshot.get(cache_key)
    if cached is None:
        cached = tuple(load_turn_events(project_root, session_id))
        snapshot[cache_key] = cached
    return list(cached)


_CONVERSATION_EVENTS_DISK_CACHE_MAX_ENTRIES = 64
_CONVERSATION_EVENTS_DISK_CACHE_MAX_BYTES = 256 * 1024 * 1024
_CONVERSATION_EVENTS_DISK_CACHE_LOCK = threading.Lock()
_CONVERSATION_EVENTS_DISK_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def _conversation_events_disk_entry_weight(entry: Any) -> int:
    if isinstance(entry, dict):
        stored = entry.get("weight")
        if isinstance(stored, (int, float)) and stored > 0:
            return int(stored)
        signature = entry.get("signature")
        if isinstance(signature, (tuple, list)) and len(signature) >= 2:
            return estimate_event_file_bytes(signature[1])
    return estimate_event_file_bytes(0)


def _conversation_events_disk_entry_recency(entry: Any) -> float:
    if isinstance(entry, dict):
        return float(entry.get("last_access") or 0.0)
    return 0.0


def _conversation_events_disk_signature(path: Path) -> tuple[int, int]:
    try:
        stat = path.stat()
        return (int(stat.st_mtime_ns), int(stat.st_size))
    except OSError:
        return (-1, -1)


def load_conversation_events_cached(project_root: Path, session_id: str) -> list[ConversationLedgerEvent]:
    """Disk-coherent signature cache for full ledger reads.

    Per-request ledger consumers (send-time reconciliation, todo restore)
    used to take the journal thread lock and re-read the file on every call.
    This variant keeps the latest parsed tuple keyed on the journal file's
    ``stat`` signature (mtime_ns, size) — the same coherence rule the journal
    prefix cache and the session bridge events cache already rely on — so an
    unchanged file returns the identical event objects without touching the
    lock, and any append/rewrite reloads through ``load_conversation_events``
    (which replays incrementally via prefix-object reuse). Inside an explicit
    ``conversation_event_read_snapshot`` scope the snapshot semantics win.
    """

    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return []
    root = Path(project_root)
    snapshot = _CONVERSATION_EVENT_READ_SNAPSHOT.get()
    if snapshot is not None:
        return load_conversation_events(root, normalized_session_id)
    path = turn_journal_path(root, normalized_session_id)
    cache_key = (str(root), normalized_session_id)
    signature = _conversation_events_disk_signature(path)
    with _CONVERSATION_EVENTS_DISK_CACHE_LOCK:
        cached = (
            _CONVERSATION_EVENTS_DISK_CACHE.get(cache_key)
            if signature != (-1, -1)
            else None
        )
        if cached is not None and tuple(cached.get("signature") or ()) == signature:
            cached["last_access"] = time.monotonic()
            return list(cached.get("events") or ())
    # Always read through ``load_conversation_events`` (the monkeypatchable
    # seam, snapshot-aware); a missing file simply never populates the cache,
    # so the first journal write loads normally.
    events = load_conversation_events(root, normalized_session_id)
    if signature != (-1, -1):
        weight = estimate_event_file_bytes(signature[1])
        with _CONVERSATION_EVENTS_DISK_CACHE_LOCK:
            if weight > _CONVERSATION_EVENTS_DISK_CACHE_MAX_BYTES:
                # Oversized ledgers skip the cache instead of pinning their
                # parsed event tuple past the prefix cache's own eviction.
                _CONVERSATION_EVENTS_DISK_CACHE.pop(cache_key, None)
            else:
                _CONVERSATION_EVENTS_DISK_CACHE[cache_key] = {
                    "signature": signature,
                    "events": tuple(events),
                    "last_access": time.monotonic(),
                    "weight": weight,
                }
            evict_lru_entries(
                _CONVERSATION_EVENTS_DISK_CACHE,
                max_entries=_CONVERSATION_EVENTS_DISK_CACHE_MAX_ENTRIES,
                max_bytes=_CONVERSATION_EVENTS_DISK_CACHE_MAX_BYTES,
                weight_of=lambda _key, entry: _conversation_events_disk_entry_weight(entry),
                recency_of=lambda _key, entry: _conversation_events_disk_entry_recency(entry),
            )
    return events


def conversation_ledger_workspace_root(project_root: Path) -> Path:
    """Resolve the shared ledger workspace for bounded request-level reuse."""

    return turn_journal_workspace_root(project_root)


def load_conversation_preview_slice(
    project_root: Path,
    session_id: str,
    *,
    event_limit: int = 64,
    ledger_workspace_root: Path | None = None,
) -> ConversationLedgerPreviewSlice:
    """Project a bounded journal tail for session-index message previews."""

    events, reached_start, safe = load_latest_turn_events_for_preview(
        project_root,
        session_id,
        limit=event_limit,
        journal_workspace_root=ledger_workspace_root,
    )
    return ConversationLedgerPreviewSlice(
        visible_messages=conversation_visible_messages_from_events(events),
        reached_start=reached_start,
        safe=safe,
    )


def rewrite_conversation_events(
    project_root: Path,
    session_id: str,
    events: Iterable[ConversationLedgerEvent],
) -> None:
    """Physical rewrite exception. See ``rewrite_turn_events`` and
    ``core.chat.conversation_invariant.LEDGER_REWRITE_EXCEPTION_OWNERS``.
    """

    with _CONVERSATION_EVENTS_DISK_CACHE_LOCK:
        _CONVERSATION_EVENTS_DISK_CACHE.pop(
            (str(Path(project_root)), str(session_id or "").strip()),
            None,
        )
    rewrite_turn_events(project_root, session_id, events)


def conversation_model_messages_from_events(
    events: Iterable[ConversationLedgerEvent],
) -> list[dict[str, Any]]:
    return model_messages_from_events(
        apply_context_compression_checkpoints(fold_active_events(events))
    )


def conversation_visible_messages_from_events(
    events: Iterable[ConversationLedgerEvent],
) -> list[dict[str, Any]]:
    return model_visible_messages_from_events(events)


def conversation_turn_items_from_events(
    events: Iterable[ConversationLedgerEvent],
    *,
    turn_id: str = "",
) -> list[dict[str, Any]]:
    return session_turn_items_from_events(events, turn_id=turn_id)


def project_conversation_ledger(
    events: Iterable[ConversationLedgerEvent],
    *,
    include_model_messages: bool = True,
    include_visible_messages: bool = False,
) -> ConversationLedgerProjection:
    raw_events = list(events or [])
    event_list = fold_active_events(raw_events)
    model_event_list = apply_context_compression_checkpoints(event_list)
    latest = event_list[-1] if event_list else None
    return ConversationLedgerProjection(
        events=event_list,
        model_messages=model_messages_from_events(model_event_list) if include_model_messages else [],
        visible_messages=conversation_visible_messages_from_events(event_list) if include_visible_messages else [],
        latest_seq=int(getattr(latest, "sequence", 0) or 0) if latest is not None else 0,
        latest_event_id=str(getattr(latest, "event_id", "") or "") if latest is not None else "",
        open_turn_id=latest_open_turn_id(raw_events),
    )


def latest_ledger_sequence(project_root: Path, session_id: str) -> int:
    return latest_turn_sequence(project_root, session_id)


def reconcile_open_conversation_turn(
    project_root: Path,
    session_id: str,
    *,
    active_turn_id: str = "",
    reason: str = "process_restarted",
    source: str = "conversation_ledger_reconcile",
) -> ConversationLedgerEvent | None:
    return append_interrupted_if_open(
        project_root,
        session_id,
        active_turn_id=active_turn_id,
        reason=reason,
        source=source,
    )


__all__ = [
    "ConversationLedgerEvent",
    "ConversationLedgerPreviewSlice",
    "ConversationLedgerProjection",
    "AUDIT_ONLY_EVENT_TYPES",
    "EVENT_ASSISTANT_DELTA_COMMITTED",
    "EVENT_ASSISTANT_MESSAGE",
    "EVENT_ASSISTANT_PARTIAL",
    "EVENT_BRANCH_REBASE",
    "EVENT_CLI_SESSION_LIFECYCLE",
    "EVENT_CLI_TASK_RESULT",
    "EVENT_CLI_TASK_SENT",
    "EVENT_COMPACTION_CHECKPOINT",
    "EVENT_COMPRESSION_ATTEMPT",
    "EVENT_TOOL_CALL_STARTED",
    "EVENT_TOOL_RESULT",
    "EVENT_TURN_COMPLETED",
    "EVENT_TURN_CONTEXT",
    "EVENT_TURN_FAILED",
    "EVENT_TURN_INTERRUPTED",
    "EVENT_TURN_STARTED",
    "EVENT_TURN_STEER",
    "EVENT_USER_MESSAGE",
    "MODEL_VISIBLE_EVENT_TYPES",
    "TURN_INTERRUPTED_MARKER",
    "VOLATILE_MODEL_EVENT_TYPES",
    "append_conversation_event",
    "append_conversation_turn_outcome",
    "append_context_compression_checkpoint",
    "append_context_compression_attempt",
    "apply_context_compression_checkpoints",
    "conversation_ledger_path",
    "conversation_ledger_workspace_root",
    "conversation_model_messages_from_events",
    "conversation_turn_items_from_events",
    "conversation_visible_messages_from_events",
    "context_compression_projection",
    "event_has_model_projection",
    "event_projection_category",
    "fold_active_events",
    "latest_ledger_sequence",
    "latest_context_compression_checkpoint",
    "load_conversation_events",
    "load_conversation_events_cached",
    "load_conversation_preview_slice",
    "rewrite_conversation_events",
    "project_conversation_ledger",
    "reconcile_open_conversation_turn",
]
