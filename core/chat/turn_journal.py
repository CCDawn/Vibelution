"""Durable append-only journal for web chat turns."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterable
from uuid import uuid4

try:  # Optional accelerated parser; journal replay is a hot session-detail path.
    import orjson as _orjson
except ImportError:  # pragma: no cover - environments without the extra
    _orjson = None

from core.infrastructure import developer_sandbox
from core.infrastructure.file_lock import locked_sidecar
from core.infrastructure.cache_memory_budget import (
    estimate_event_file_bytes,
    evict_lru_entries,
)

from .model_messages import (
    EMPTY_TOOL_RESULT_PLACEHOLDER_TEXT,
    ProviderChainNormalizer,
    ProviderNormalizeCarry,
    _LogSet,
    normalize_model_messages,
)


def _loads_journal_line(raw: Any) -> Any:
    """Parse one journal line, preferring the optional orjson accelerator.

    Both parsers raise a ``ValueError`` subclass on malformed input, so callers
    keep a single narrow ``except`` clause and the fallback stays byte-for-byte
    compatible with the standard library.
    """

    if _orjson is not None:
        return _orjson.loads(raw)
    return json.loads(raw)


SCHEMA_VERSION = 2

EVENT_TURN_STARTED = "turn_started"
EVENT_USER_MESSAGE = "user_message"
EVENT_TURN_CONTEXT = "turn_context"
EVENT_ASSISTANT_PARTIAL = "assistant_partial"
EVENT_ASSISTANT_DELTA_COMMITTED = "assistant_delta_committed"
EVENT_ASSISTANT_ITEM_COMMITTED = "assistant_item_committed"
EVENT_ASSISTANT_MESSAGE = "assistant_message"
EVENT_TOOL_CALL_STARTED = "tool_call_started"
EVENT_TOOL_RESULT = "tool_result"
EVENT_CLI_TASK_SENT = "cli_task_sent"
EVENT_CLI_TASK_RESULT = "cli_task_result"
EVENT_CLI_SESSION_LIFECYCLE = "cli_session_lifecycle"
# Startup recovery status line (session startup sweep). Journaled against the
# synthetic turn id "session-recovery:{original_turn_id}" — never a real turn —
# so the post-terminal guard cannot trip and the status row does not coalesce
# into any real turn's assistant bubble.
EVENT_SESSION_RECOVERY_RESUMED = "session_recovery_resumed"
EVENT_TURN_COMPLETED = "turn_completed"
EVENT_TURN_FAILED = "turn_failed"
EVENT_TURN_INTERRUPTED = "turn_interrupted"
EVENT_COMPACTION_CHECKPOINT = "compaction_checkpoint"
EVENT_COMPRESSION_ATTEMPT = "context_compression_attempt"
# Durable authority for LLM resilience decisions (route fallback switch,
# degraded retry, stuck-loop detection, answer-channel leak). Written by
# core.chat.llm_resilience_journal; never model-visible, never audit-only.
EVENT_LLM_RESILIENCE = "llm_resilience"
# Admission fact for input that arrives while a turn is still running.
# ``delivery`` is ``guide`` (inject into the running turn) or ``queue``
# (wait for the next turn). A guide that loses the terminal race is
# retargeted with ``disposition=delivery_changed``; promotion into the
# next user message is a sibling event, not a second transcript.
# Never model-visible. Out of band, so it may follow a settled turn.
EVENT_TURN_STEER = "turn_steer"
# Status-only progress for an addressable subagent. The child session
# journal is the transcript; this event must not carry the message body.
# Never model-visible. Out of band, so it may follow a settled turn.
EVENT_SUBAGENT_PROGRESS = "subagent_progress"
EVENT_BRANCH_REBASE = "branch_rebase"
# Sticky projection-lock decision batch (core.chat.projection_stickiness):
# records that specific tool results have been sent in a projected
# (placeholder/truncated) form, so later assemblies replay the same bytes
# for provider prefix caches. Never model-visible; out of band, so it may
# follow a settled turn without tripping the post-terminal guard.
EVENT_TOOL_RESULT_PROJECTION_LOCK = "tool_result_projection_lock"

TERMINAL_EVENTS = {
    EVENT_TURN_COMPLETED,
    EVENT_TURN_FAILED,
    EVENT_TURN_INTERRUPTED,
}

MODEL_VISIBLE_EVENT_TYPES = {
    EVENT_USER_MESSAGE,
    EVENT_ASSISTANT_PARTIAL,
    EVENT_ASSISTANT_DELTA_COMMITTED,
    EVENT_ASSISTANT_ITEM_COMMITTED,
    EVENT_ASSISTANT_MESSAGE,
    EVENT_TOOL_CALL_STARTED,
    EVENT_TOOL_RESULT,
    EVENT_CLI_TASK_SENT,
    EVENT_CLI_TASK_RESULT,
    EVENT_CLI_SESSION_LIFECYCLE,
    EVENT_SESSION_RECOVERY_RESUMED,
    EVENT_TURN_INTERRUPTED,
    EVENT_COMPACTION_CHECKPOINT,
}

VOLATILE_MODEL_EVENT_TYPES = {
    EVENT_ASSISTANT_PARTIAL,
    EVENT_ASSISTANT_DELTA_COMMITTED,
}

# Flush-only events: durable enough for crash recovery of non-critical markers.
# User content (user_message) still fsyncs; turn_started is reconstructible from work-run.
DEFERRED_FSYNC_EVENT_TYPES = {
    EVENT_TURN_STARTED,
}

AUDIT_ONLY_EVENT_TYPES = {
    EVENT_TURN_STARTED,
    EVENT_TURN_CONTEXT,
    EVENT_TURN_COMPLETED,
    EVENT_TURN_FAILED,
}

POST_TERMINAL_MODEL_EVENT_TYPES = MODEL_VISIBLE_EVENT_TYPES - {EVENT_TURN_INTERRUPTED}


class TurnJournalPostTerminalWriteError(ValueError):
    """Raised when a model-visible event arrives after the turn terminal event.

    The guard exists to protect the ledger contract, but the *arrival* of such a
    write is a race (turn reconciled/stopped while capture was still committing),
    not a caller bug. Callers that own a settled turn should degrade to dropping
    the late write and recording telemetry instead of failing the turn again;
    ``isinstance(exc, ValueError)`` remains true for existing classifiers.
    """


class TurnJournalIllegalTransitionError(TurnJournalPostTerminalWriteError):
    """Raised when an append is rejected by the transition table.

    Duplicate terminals always raise. Other illegal classes only raise when
    ``VIBELUTION_TURN_TRANSITION_GUARD=enforce``; otherwise they emit a shadow
    record and the write proceeds. The error subclasses the post-terminal
    write error so callers that already drop late writes keep that handling.
    ``isinstance(exc, ValueError)`` still holds for existing classifiers.
    """


# ---------------------------------------------------------------------------
# Turn event transition table (declarative, shadow-first).
#
# Design borrowed from ZCode's turn-machine ``canTransitionTo`` table
# (github.com/zai-org/ZCode, apps/zcode-cli/packages/core/src/agent/
# turn-machine.ts, Apache-2.0): one declarative mapping answers "may this
# event category follow the turn's current state?" instead of scattered
# if-checks. Only the design is borrowed; no code is shared.
#
# Vibelution turns have no runtime state object: their state is *replayed*
# from the journal event stream of one turn_id. Event types are classified
# into phases below, and each abstract turn state declares which phases may
# legally arrive next. The table supplements — never replaces — the existing
# post-terminal model-visible write guard (POST_TERMINAL_MODEL_EVENT_TYPES /
# TurnJournalPostTerminalWriteError), which keeps its exact semantics.
#
# Phase rationale (why each category is legal where it is):
# - lifecycle (turn_started): opens the turn, exactly once. A second one is a
#   submit race; after a terminal it is a stale writer.
# - input (user_message): the user fact that triggers the turn. Production
#   writers always precede it with a scaffold — turn_started (normal submit)
#   or a branch_rebase marker (edit/regenerate resubmit creates the new turn
#   without turn_started) — but pristine input stays legal until the shadow
#   window proves it never occurs.
# - context (turn_context): durable context-assembly snapshot written by the
#   worker once the turn is being prepared. Legal before output (proactive
#   turns carry no user_message) and at pristine (legacy writers).
# - model_stream (assistant_partial, assistant_delta_committed): volatile
#   live-streaming breadcrumbs; only meaningful for an open turn.
# - model_item (assistant_item_committed, assistant_message): committed model
#   output items; legal for open turns and for scaffold-free projections
#   (chat-room round transcript sync, child-session, seed writers).
# - tool (tool_call_started, tool_result, cli_task_sent, cli_task_result,
#   cli_session_lifecycle): tool/CLI lifecycle; only meaningful for an open turn.
# - maintenance (compaction_checkpoint, context_compression_attempt): context
#   maintenance decisions; legal for open turns and scaffold-free projections
#   (chat-room rounds journal these under synthetic round ids).
# - terminal (turn_completed, turn_failed, turn_interrupted): settles the
#   turn, exactly once. A second terminal is the classic double-settle race.
# - out_of_band (llm_resilience, turn_steer, subagent_progress, branch_rebase,
#   internal_turn_trigger, and any unknown type): diagnostics and markers that
#   never participate in the turn state machine. llm_resilience is documented
#   to never trip the post-terminal
#   guard, branch_rebase markers legitimately reference already-settled turns
#   (head_select), and unknown types must stay forward-compatible with newer
#   writers.
# ---------------------------------------------------------------------------

TURN_PHASE_LIFECYCLE = "lifecycle"
TURN_PHASE_INPUT = "input"
TURN_PHASE_CONTEXT = "context"
TURN_PHASE_MODEL_STREAM = "model_stream"
TURN_PHASE_MODEL_ITEM = "model_item"
TURN_PHASE_TOOL = "tool"
TURN_PHASE_MAINTENANCE = "maintenance"
TURN_PHASE_TERMINAL = "terminal"
TURN_PHASE_OUT_OF_BAND = "out_of_band"

# Proactive admission marker written right after turn_started by
# core.web.services.session.proactive (never model-visible, not a named
# constant there to avoid a reverse import).
_EVENT_INTERNAL_TURN_TRIGGER = "internal_turn_trigger"

TURN_EVENT_PHASES: dict[str, str] = {
    EVENT_TURN_STARTED: TURN_PHASE_LIFECYCLE,
    EVENT_USER_MESSAGE: TURN_PHASE_INPUT,
    EVENT_TURN_CONTEXT: TURN_PHASE_CONTEXT,
    EVENT_ASSISTANT_PARTIAL: TURN_PHASE_MODEL_STREAM,
    EVENT_ASSISTANT_DELTA_COMMITTED: TURN_PHASE_MODEL_STREAM,
    EVENT_ASSISTANT_ITEM_COMMITTED: TURN_PHASE_MODEL_ITEM,
    EVENT_ASSISTANT_MESSAGE: TURN_PHASE_MODEL_ITEM,
    EVENT_TOOL_CALL_STARTED: TURN_PHASE_TOOL,
    EVENT_TOOL_RESULT: TURN_PHASE_TOOL,
    EVENT_CLI_TASK_SENT: TURN_PHASE_TOOL,
    EVENT_CLI_TASK_RESULT: TURN_PHASE_TOOL,
    EVENT_CLI_SESSION_LIFECYCLE: TURN_PHASE_TOOL,
    EVENT_COMPACTION_CHECKPOINT: TURN_PHASE_MAINTENANCE,
    EVENT_COMPRESSION_ATTEMPT: TURN_PHASE_MAINTENANCE,
    EVENT_TURN_COMPLETED: TURN_PHASE_TERMINAL,
    EVENT_TURN_FAILED: TURN_PHASE_TERMINAL,
    EVENT_TURN_INTERRUPTED: TURN_PHASE_TERMINAL,
    EVENT_LLM_RESILIENCE: TURN_PHASE_OUT_OF_BAND,
    EVENT_TURN_STEER: TURN_PHASE_OUT_OF_BAND,
    EVENT_SUBAGENT_PROGRESS: TURN_PHASE_OUT_OF_BAND,
    EVENT_BRANCH_REBASE: TURN_PHASE_OUT_OF_BAND,
    EVENT_SESSION_RECOVERY_RESUMED: TURN_PHASE_OUT_OF_BAND,
    EVENT_TOOL_RESULT_PROJECTION_LOCK: TURN_PHASE_OUT_OF_BAND,
    _EVENT_INTERNAL_TURN_TRIGGER: TURN_PHASE_OUT_OF_BAND,
}

# Abstract turn states, derived from the journal events already recorded for
# the turn (see turn_transition_state_from_summary).
TURN_STATE_PRISTINE = "pristine"
TURN_STATE_OPEN = "open"
TURN_STATE_TERMINAL = "terminal"

# state -> event phases that may legally follow. Everything absent from a
# state's set is illegal there; the reason strings in
# classify_turn_event_transition explain each refusal.
TURN_EVENT_TRANSITIONS: dict[str, frozenset[str]] = {
    # Nothing journaled yet for this turn. Beyond the openers, three phases
    # stay legal on evidence from replaying real journals (shadow-first:
    # strictness only where the data supports it):
    # - model_item: chat-room round transcript sync and child-session
    #   projections deliberately append committed assistant output under a
    #   synthetic turn id (f"chat-room-{round_id}") with no scaffold;
    # - maintenance: chat-room rounds journal compression decisions against
    #   those same synthetic ids before any output exists;
    # - context: legacy writers (pre-Aug-2025 journals) occasionally wrote
    #   turn_context as the turn's first event.
    # Still illegal here, and real anomalies when they occur: a terminal with
    # zero prior events, orphaned live-stream deltas, and orphaned tool calls.
    TURN_STATE_PRISTINE: frozenset(
        {
            TURN_PHASE_LIFECYCLE,
            TURN_PHASE_INPUT,
            TURN_PHASE_CONTEXT,
            TURN_PHASE_MODEL_ITEM,
            TURN_PHASE_MAINTENANCE,
            TURN_PHASE_OUT_OF_BAND,
        }
    ),
    # Open turn: everything except a second lifecycle start (one turn_started
    # per turn; the normal submit path already guards this).
    TURN_STATE_OPEN: frozenset(
        {
            TURN_PHASE_INPUT,
            TURN_PHASE_CONTEXT,
            TURN_PHASE_MODEL_STREAM,
            TURN_PHASE_MODEL_ITEM,
            TURN_PHASE_TOOL,
            TURN_PHASE_MAINTENANCE,
            TURN_PHASE_TERMINAL,
            TURN_PHASE_OUT_OF_BAND,
        }
    ),
    # Settled turn: only out-of-band diagnostics/markers may follow
    # (llm_resilience post-terminal immunity, head_select markers naming this
    # turn). Duplicate terminals and lifecycle/output writes after the terminal
    # are the common disorders this row exists to surface — replaying real
    # journals caught genuine double-settles here (turn_interrupted after
    # turn_completed, turn_failed after turn_interrupted).
    TURN_STATE_TERMINAL: frozenset({TURN_PHASE_OUT_OF_BAND}),
}

# Shadow by default for every illegal class except a second terminal.
# Replays of real journals only showed duplicate terminals (turn_interrupted
# after turn_completed, turn_failed after turn_interrupted), so that class is
# rejected on the write path. VIBELUTION_TURN_TRANSITION_GUARD=enforce
# (or 1/true/yes/on) turns the rest of the table into the same hard gate.
TURN_TRANSITION_GUARD_ENV = "VIBELUTION_TURN_TRANSITION_GUARD"
TURN_TRANSITION_GUARD_SHADOW = "shadow"
TURN_TRANSITION_GUARD_ENFORCE = "enforce"
_TURN_TRANSITION_GUARD_ENFORCE_VALUES = {"enforce", "hard", "1", "true", "yes", "on"}

_TURN_TRANSITION_CACHE_LOCK = threading.Lock()
# 进程内 per-turn 迁移状态摘要缓存（key: journal path ->
# ({turn_id: (event_count, has_turn_started, terminal_type)}, mtime_ns, size)）
# 与 terminal 集合缓存同一套签名失效策略：只做加速，不替代文件锁。
_TURN_TRANSITION_CACHE: dict = {}

_TURN_TRANSITION_HOOK_LOCK = threading.Lock()
_TURN_TRANSITION_HOOK: Any = None


def transition_rejection_is_hard(summary: tuple[int, bool, str], event_type: str) -> bool:
    """Whether this illegal append must be dropped instead of shadowed.

    Duplicate terminals are always hard: they were the only disorder in a
    replay of the live journals, and a second settle rewrites the turn's
    outcome. Every other illegal class stays shadow until the env flag asks
    for full enforcement.
    """

    if turn_transition_guard_mode() == TURN_TRANSITION_GUARD_ENFORCE:
        return True
    return (
        turn_transition_state_from_summary(summary) == TURN_STATE_TERMINAL
        and turn_event_phase(str(event_type or "").strip()) == TURN_PHASE_TERMINAL
    )


def turn_transition_guard_mode() -> str:
    """Current guard mode ("shadow" unless the env hard-gate flag is set)."""

    raw = os.environ.get(TURN_TRANSITION_GUARD_ENV, "").strip().lower()
    return (
        TURN_TRANSITION_GUARD_ENFORCE
        if raw in _TURN_TRANSITION_GUARD_ENFORCE_VALUES
        else TURN_TRANSITION_GUARD_SHADOW
    )


def set_turn_transition_guard_hook(hook: Any) -> None:
    """Register the telemetry sink invoked for transition-table violations.

    The hook receives one bounded dict per violating append (no payloads, no
    user content). It is called after the append's file lock is released and
    must never raise; core/chat has no scene-service dependency, so the web
    session layer registers a ``record_runtime_scene_event`` forwarder here.
    Pass ``None`` to unregister.
    """

    global _TURN_TRANSITION_HOOK
    with _TURN_TRANSITION_HOOK_LOCK:
        _TURN_TRANSITION_HOOK = hook


def turn_event_phase(event_type: str) -> str:
    """Phase of a journal event type; unknown types are out-of-band."""

    return TURN_EVENT_PHASES.get(str(event_type or "").strip(), TURN_PHASE_OUT_OF_BAND)


_LATEST_PREVIEW_PARSED_EVENT_TYPES = {
    EVENT_USER_MESSAGE,
    EVENT_ASSISTANT_PARTIAL,
    EVENT_ASSISTANT_DELTA_COMMITTED,
    EVENT_ASSISTANT_ITEM_COMMITTED,
    EVENT_ASSISTANT_MESSAGE,
    EVENT_CLI_SESSION_LIFECYCLE,
    EVENT_TURN_COMPLETED,
    EVENT_TURN_FAILED,
    EVENT_TURN_INTERRUPTED,
    EVENT_COMPACTION_CHECKPOINT,
    EVENT_COMPRESSION_ATTEMPT,
}
_LATEST_PREVIEW_TOOL_EVENT_TYPES = {
    EVENT_TOOL_CALL_STARTED,
    EVENT_TOOL_RESULT,
    EVENT_CLI_TASK_SENT,
    EVENT_CLI_TASK_RESULT,
}
_LATEST_PREVIEW_IGNORED_EVENT_TYPES = {
    EVENT_TURN_STARTED,
    EVENT_TURN_CONTEXT,
    # Diagnostics-only markers: they never contribute preview text, and
    # treating them as unknown would force every preview read onto the
    # canonical full replay.
    EVENT_LLM_RESILIENCE,
    EVENT_TURN_STEER,
    EVENT_SUBAGENT_PROGRESS,
    EVENT_TOOL_RESULT_PROJECTION_LOCK,
}
_LATEST_PREVIEW_KNOWN_EVENT_TYPES = (
    _LATEST_PREVIEW_PARSED_EVENT_TYPES
    | _LATEST_PREVIEW_TOOL_EVENT_TYPES
    | _LATEST_PREVIEW_IGNORED_EVENT_TYPES
)
_LATEST_PREVIEW_EVENT_TYPE_RE = re.compile(rb'"eventType"\s*:\s*"([^"\\]+)"')
_LATEST_PREVIEW_SEQUENCE_RE = re.compile(rb'"sequence"\s*:\s*(\d+)')
_LATEST_PREVIEW_VISIBLE_RE = re.compile(rb'"visibleInModel"\s*:\s*(true|false)')

TURN_INTERRUPTED_MARKER = (
    "<turn_interrupted>\n"
    "上一轮在完成前中断。已产生的助手内容、工具结果和 CLI 结果已经保留在上文；"
    "继续时应基于这些内容衔接，不要重复已经完成的工具调用。\n"
    "</turn_interrupted>"
)

_SAFE_SESSION_CHARS = re.compile(r"[^A-Za-z0-9_.-]+")
_SEQUENCE_CACHE_LOCK = threading.Lock()
# path -> (sequence, journal mtime_ns, journal size, watermark mtime_ns, watermark size)
_SEQUENCE_CACHE: dict[str, tuple[int, int, int, int, int]] = {}
# 进程内 terminal 事件集合缓存（key: journal path -> (terminal turn ids, mtime_ns, size)）
# 只做加速，不替代文件锁：签名不匹配时回退全文件扫描。
_TERMINAL_SET_CACHE_LOCK = threading.Lock()
_TERMINAL_SET_CACHE: dict = {}
# 已确认存在的 journal 父目录，避免每个事件重复 mkdir 系统调用。
_MKDIR_CACHE_LOCK = threading.Lock()
_MKDIR_CACHE: set = set()
_JOURNAL_THREAD_LOCKS_GUARD = threading.Lock()
_JOURNAL_THREAD_LOCKS: dict[str, _ThreadLockEntry] = {}
_JOURNAL_LOCK_TIMEOUT_SECONDS = 15.0


@dataclass
class _ThreadLockEntry:
    lock: threading.RLock
    users: int = 0


@dataclass(frozen=True)
class TurnJournalEvent:
    schema_version: int
    event_id: str
    session_id: str
    turn_id: str
    sequence: int
    event_type: str
    status: str
    timestamp: str
    source: str
    payload: dict[str, Any]
    parent_event_id: str = ""
    visible_in_model: bool = True
    projection_kind: str = ""
    provider_role: str = ""
    tool_call_id: str = ""
    correlation_id: str = ""
    source_kind: str = ""

    @classmethod
    def from_dict(cls, value: Any) -> "TurnJournalEvent | None":
        if not isinstance(value, dict):
            return None
        event_type = str(value.get("eventType") or value.get("event_type") or "").strip()
        if not event_type:
            return None
        payload = value.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        return cls(
            schema_version=_coerce_positive_int(value.get("schemaVersion") or value.get("schema_version"), SCHEMA_VERSION),
            event_id=str(value.get("eventId") or value.get("event_id") or uuid4()).strip(),
            session_id=str(value.get("sessionId") or value.get("session_id") or "").strip(),
            turn_id=str(value.get("turnId") or value.get("turn_id") or "").strip(),
            sequence=_coerce_positive_int(value.get("sequence"), 0),
            event_type=event_type,
            status=str(value.get("status") or "").strip(),
            timestamp=str(value.get("timestamp") or "").strip(),
            source=str(value.get("source") or "").strip(),
            payload=dict(payload),
            parent_event_id=str(value.get("parentEventId") or value.get("parent_event_id") or "").strip(),
            visible_in_model=_coerce_bool(value.get("visibleInModel", value.get("visible_in_model", True)), True),
            projection_kind=str(value.get("projectionKind") or value.get("projection_kind") or "").strip(),
            provider_role=str(value.get("providerRole") or value.get("provider_role") or "").strip(),
            tool_call_id=str(value.get("toolCallId") or value.get("tool_call_id") or "").strip(),
            correlation_id=str(value.get("correlationId") or value.get("correlation_id") or "").strip(),
            source_kind=str(value.get("sourceKind") or value.get("source_kind") or "").strip(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "eventId": self.event_id,
            "sessionId": self.session_id,
            "turnId": self.turn_id,
            "sequence": self.sequence,
            "eventType": self.event_type,
            "status": self.status,
            "timestamp": self.timestamp,
            "source": self.source,
            "payload": dict(self.payload),
            "parentEventId": self.parent_event_id,
            "visibleInModel": self.visible_in_model,
            "projectionKind": self.projection_kind,
            "providerRole": self.provider_role,
            "toolCallId": self.tool_call_id,
            "correlationId": self.correlation_id,
            "sourceKind": self.source_kind,
        }


def turn_journal_workspace_root(project_root: Path) -> Path:
    """Resolve the shared sessions workspace for request-scoped reuse."""

    return developer_sandbox.sandboxed_workspace_path(
        Path(project_root),
        "sessions",
    )


def turn_journal_path(
    project_root: Path,
    session_id: str,
    *,
    journal_workspace_root: Path | None = None,
) -> Path:
    token = _safe_session_workspace_token(session_id)
    workspace_root = (
        Path(journal_workspace_root)
        if journal_workspace_root is not None
        else turn_journal_workspace_root(project_root)
    )
    return workspace_root / token / "turn_journal.jsonl"


def turn_has_terminal_event(
    project_root: Path,
    session_id: str,
    turn_id: str,
    *,
    journal_workspace_root: Path | None = None,
) -> bool:
    """True when this turn already carries a terminal event.

    Lets a writer that is about to persist a turn result detect that another
    authority (restart reconciliation, queued-stop snapshot) already closed the
    turn, instead of discovering it through a rejected append.
    """

    normalized_turn_id = str(turn_id or "").strip()
    if not normalized_turn_id:
        return False
    return _turn_has_terminal_event(
        turn_journal_path(project_root, session_id, journal_workspace_root=journal_workspace_root),
        normalized_turn_id,
    )


def append_turn_event(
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
) -> TurnJournalEvent:
    return append_turn_events(
        project_root,
        session_id,
        turn_id,
        [
            {
                "event_type": event_type,
                "status": status,
                "payload": payload,
                "source": source,
                "timestamp": timestamp,
                "parent_event_id": parent_event_id,
                "visible_in_model": visible_in_model,
                "projection_kind": projection_kind,
                "provider_role": provider_role,
                "tool_call_id": tool_call_id,
                "correlation_id": correlation_id,
                "source_kind": source_kind,
            }
        ],
    )[0]


def append_turn_events(
    project_root: Path,
    session_id: str,
    turn_id: str,
    event_specs: Iterable[Mapping[str, Any]],
) -> list[TurnJournalEvent]:
    """Append several journal events inside one journal lock acquisition.

    The submit acceptance path writes ``turn_started`` and ``user_message``
    back to back; two separate appends used to pay the journal thread lock and
    the cross-process sidecar file lock twice and let concurrent readers
    interleave between the two writes. This batch keeps every per-event
    semantic of :func:`append_turn_event` — post-terminal guard, declarative
    transition table, sequence allocation, per-event durability (user content
    still fsyncs; deferred-fsync markers stay flush-only), append order, and
    cache folding — inside a single lock section.

    Failure semantics match sequential appends: events before the failing one
    stay durably written (append-only, no rollback), a hard transition
    rejection stops the batch and raises exactly like the single-event append,
    and the telemetry hook only runs after the file lock is released.
    """

    specs = [dict(spec) for spec in (event_specs or []) if isinstance(spec, Mapping)]
    if not specs:
        return []
    path = turn_journal_path(project_root, session_id)
    _ensure_journal_parent(path)
    normalized_session_id = str(session_id or "").strip()
    default_turn_id = str(turn_id or "").strip()
    transition_violations: list[dict[str, Any]] = []
    hard_rejection: dict[str, Any] | None = None
    post_terminal_error: TurnJournalPostTerminalWriteError | None = None
    events: list[TurnJournalEvent] = []
    hint_turn_id = ""
    hint_event_type = ""
    hint_sequence = 0
    with _journal_thread_lock(path):
        with _journal_file_lock(path):
            for spec in specs:
                normalized_turn_id = str(spec.get("turn_id") or "").strip() or default_turn_id
                normalized_event_type = str(spec.get("event_type") or "").strip()
                if (
                    normalized_event_type in POST_TERMINAL_MODEL_EVENT_TYPES
                    and _turn_has_terminal_event(path, normalized_turn_id)
                ):
                    post_terminal_error = TurnJournalPostTerminalWriteError(
                        f"Cannot append {normalized_event_type} after terminal event for turn {normalized_turn_id}."
                    )
                    break
                # Declarative transition table (supplements, never replaces, the
                # post-terminal guard above). Duplicate terminals are dropped here.
                # Other illegal moves stay shadow unless the env hard gate is on:
                # the hook sees them and the write proceeds. A hard rejection is
                # raised only after this lock is released, so the telemetry hook
                # never runs while the journal file is locked.
                if normalized_turn_id:
                    summary = _cached_turn_transition_summary(path, normalized_turn_id)
                    legal, reason = classify_turn_event_transition(summary, normalized_event_type)
                    if not legal:
                        hard = transition_rejection_is_hard(summary, normalized_event_type)
                        record = {
                            "schema": "turn_transition_guard.v1",
                            "mode": TURN_TRANSITION_GUARD_ENFORCE if hard else TURN_TRANSITION_GUARD_SHADOW,
                            "sessionId": normalized_session_id,
                            "turnId": normalized_turn_id,
                            "eventType": normalized_event_type,
                            "phase": turn_event_phase(normalized_event_type),
                            "priorEventCount": summary[0],
                            "priorHasTurnStarted": summary[1],
                            "priorTerminalType": summary[2],
                            "reason": reason,
                        }
                        if hard:
                            hard_rejection = record
                            # A hard rejection stops the batch before this
                            # event is written; a shadow violation only
                            # records and the write proceeds, exactly like
                            # the single-event append.
                            break
                        transition_violations.append(record)
                sequence = _next_sequence(path)
                event = TurnJournalEvent(
                    schema_version=SCHEMA_VERSION,
                    event_id=f"{_safe_event_token(normalized_turn_id or normalized_session_id)}-{sequence:06d}-{uuid4().hex[:8]}",
                    session_id=normalized_session_id,
                    turn_id=normalized_turn_id,
                    sequence=sequence,
                    event_type=normalized_event_type,
                    status=str(spec.get("status") or "").strip(),
                    timestamp=str(spec.get("timestamp") or "").strip() or _now_timestamp(),
                    source=str(spec.get("source") or "").strip(),
                    payload=dict(spec.get("payload") or {}),
                    parent_event_id=str(spec.get("parent_event_id") or "").strip(),
                    visible_in_model=bool(spec.get("visible_in_model", True)),
                    projection_kind=str(spec.get("projection_kind") or "").strip(),
                    provider_role=str(spec.get("provider_role") or "").strip(),
                    tool_call_id=str(spec.get("tool_call_id") or "").strip(),
                    correlation_id=str(spec.get("correlation_id") or "").strip(),
                    source_kind=str(spec.get("source_kind") or "").strip(),
                )
                encoded = (
                    json.dumps(event.to_dict(), ensure_ascii=False, separators=(",", ":")) + "\n"
                ).encode("utf-8")
                with path.open("ab") as handle:
                    handle.write(encoded)
                    handle.flush()
                    if (
                        normalized_event_type not in VOLATILE_MODEL_EVENT_TYPES
                        and normalized_event_type not in DEFERRED_FSYNC_EVENT_TYPES
                    ):
                        os.fsync(handle.fileno())
                _remember_sequence(path, sequence)
                if normalized_event_type in TERMINAL_EVENTS:
                    _remember_terminal_turn_id(path, normalized_turn_id)
                else:
                    _refresh_terminal_cache_signature(path)
                _remember_turn_transition_summary(path, normalized_turn_id, normalized_event_type)
                if normalized_event_type in _HINT_EVENT_TYPES:
                    hint_turn_id = normalized_turn_id
                    hint_event_type = normalized_event_type
                    hint_sequence = sequence
                events.append(event)
            if hint_event_type:
                # Written inside the file lock so the hint signature matches the
                # journal state this append produced, never a later one.
                _write_recovery_hint(
                    path, hint_turn_id, hint_event_type, hint_sequence
                )
    if post_terminal_error is not None:
        raise post_terminal_error
    if hard_rejection is not None:
        _emit_turn_transition_violation(hard_rejection)
        raise TurnJournalIllegalTransitionError(
            f"Illegal turn transition for turn {normalized_turn_id}: "
            f"{hard_rejection['eventType']} -> {hard_rejection['reason']}."
        )
    for violation in transition_violations:
        # Emitted after the file lock is released: the hook may be a heavy
        # scene-service sink and must never run under the journal lock.
        _emit_turn_transition_violation(violation)
    return events


def _turn_has_terminal_event(path: Path, turn_id: str) -> bool:
    normalized_turn_id = str(turn_id or "").strip()
    if not normalized_turn_id or not path.exists():
        return False
    return normalized_turn_id in _cached_terminal_turn_ids(path)


def _ensure_journal_parent(path: Path) -> None:
    """Create the journal parent directory at most once per process."""

    parent = path.parent
    key = str(parent)
    with _MKDIR_CACHE_LOCK:
        if key in _MKDIR_CACHE:
            return
        parent.mkdir(parents=True, exist_ok=True)
        _MKDIR_CACHE.add(key)


def _cached_terminal_turn_ids(path: Path) -> frozenset[str]:
    """Return terminal turn ids, backed by a file-signature-keyed cache.

    The cache is an optimization only: when the journal file signature does
    not match (e.g. another process appended), we fall back to a full scan
    and rebuild the cache under the caller's file lock. A cold submit first
    loads the journal through ``load_turn_events``; that parsed-event cache
    already summarizes the same bytes, so the first append reuses it instead
    of scanning the file a second time.
    """

    if not path.exists():
        return frozenset()
    key = _sequence_cache_key(path)
    mtime_ns, size = _sequence_file_signature(path)
    with _TERMINAL_SET_CACHE_LOCK:
        cached = _TERMINAL_SET_CACHE.get(key)
        if cached is not None and cached[1] == mtime_ns and cached[2] == size:
            return cached[0]
    shared = _shared_turn_state_from_prefix_cache(path, mtime_ns=mtime_ns, size=size)
    if shared is not None:
        summaries, terminal_ids = shared
        _prime_turn_state_caches(
            path,
            mtime_ns=mtime_ns,
            size=size,
            summaries=summaries,
            terminal_ids=terminal_ids,
        )
        return terminal_ids
    terminal_ids = _scan_terminal_turn_ids(path)
    with _TERMINAL_SET_CACHE_LOCK:
        _TERMINAL_SET_CACHE[key] = (terminal_ids, mtime_ns, size)
    return terminal_ids


def _scan_terminal_turn_ids(path: Path) -> frozenset[str]:
    """Scan the journal once and collect every turn that has a terminal event."""

    found: set[str] = set()
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    parsed = _loads_journal_line(raw)
                except (ValueError, UnicodeDecodeError):
                    continue
                event = TurnJournalEvent.from_dict(parsed)
                if (
                    event is not None
                    and event.event_type in TERMINAL_EVENTS
                ):
                    found.add(event.turn_id)
    except OSError:
        return frozenset()
    return frozenset(found)


def _remember_terminal_turn_id(path: Path, turn_id: str) -> None:
    """Merge a just-appended terminal turn id into the cache."""

    key = _sequence_cache_key(path)
    mtime_ns, size = _sequence_file_signature(path)
    with _TERMINAL_SET_CACHE_LOCK:
        cached = _TERMINAL_SET_CACHE.get(key)
        if cached is not None and cached[1] == mtime_ns and cached[2] == size:
            updated = frozenset(set(cached[0]) | {turn_id})
        else:
            # Cache missing or stale (e.g. rewritten by another process):
            # rebuild from disk so we never lose already-terminal turns.
            updated = frozenset(set(_scan_terminal_turn_ids(path)) | {turn_id})
        _TERMINAL_SET_CACHE[key] = (updated, mtime_ns, size)


def _forget_terminal_cache(path: Path) -> None:
    """Drop the terminal-set cache after rewrite/unlink."""

    with _TERMINAL_SET_CACHE_LOCK:
        _TERMINAL_SET_CACHE.pop(_sequence_cache_key(path), None)


def _refresh_terminal_cache_signature(path: Path) -> None:
    """Refresh the cached file signature after a non-terminal append.

    The terminal-id set itself is unchanged, but the journal file's mtime/size
    moved; without a refresh the next check would treat the cache as stale and
    rescan the whole file. The cached set is complete whenever it exists
    (built by scan or by remember+scan merge), so refreshing is safe.
    """

    key = _sequence_cache_key(path)
    mtime_ns, size = _sequence_file_signature(path)
    with _TERMINAL_SET_CACHE_LOCK:
        cached = _TERMINAL_SET_CACHE.get(key)
        if cached is not None:
            _TERMINAL_SET_CACHE[key] = (cached[0], mtime_ns, size)


def _fold_turn_transition_summary(summary: list, event_type: str) -> None:
    """Fold one event into a mutable ``[count, has_turn_started, terminal]``."""

    summary[0] += 1
    if event_type == EVENT_TURN_STARTED:
        summary[1] = True
    if event_type in TERMINAL_EVENTS:
        summary[2] = event_type


def _scan_turn_transition_summaries(path: Path) -> dict[str, tuple[int, bool, str]]:
    """Scan the journal once and summarize every turn's transition state."""

    summaries: dict[str, list] = {}
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    parsed = _loads_journal_line(raw)
                except (ValueError, UnicodeDecodeError):
                    continue
                event = TurnJournalEvent.from_dict(parsed)
                if event is None:
                    continue
                turn_id = str(event.turn_id or "").strip()
                if not turn_id:
                    continue
                summary = summaries.get(turn_id)
                if summary is None:
                    summary = [0, False, ""]
                    summaries[turn_id] = summary
                _fold_turn_transition_summary(summary, event.event_type)
    except OSError:
        return {}
    return {
        turn_id: (summary[0], summary[1], summary[2])
        for turn_id, summary in summaries.items()
    }


def _summarize_turn_events_for_caches(
    events: Iterable[TurnJournalEvent],
) -> tuple[dict[str, tuple[int, bool, str]], frozenset[str]]:
    """Derive both append-time journal summaries from already-parsed events.

    Mirrors ``_scan_turn_transition_summaries`` and
    ``_scan_terminal_turn_ids`` exactly, but folds events that
    ``load_turn_events`` has already parsed. Storing the result on the parsed
    prefix cache lets the next append reuse it instead of parsing the same
    JSONL bytes again.
    """

    summaries: dict[str, list] = {}
    terminal_ids: set[str] = set()
    for event in events:
        event_type = str(event.event_type or "").strip()
        if event_type in TERMINAL_EVENTS:
            terminal_ids.add(event.turn_id)
        turn_id = str(event.turn_id or "").strip()
        if not turn_id:
            continue
        summary = summaries.get(turn_id)
        if summary is None:
            summary = [0, False, ""]
            summaries[turn_id] = summary
        _fold_turn_transition_summary(summary, event_type)
    return (
        {
            turn_id: (summary[0], summary[1], summary[2])
            for turn_id, summary in summaries.items()
        },
        frozenset(terminal_ids),
    )


def _cached_turn_transition_summary(
    path: Path,
    turn_id: str,
) -> tuple[int, bool, str]:
    """Per-turn ``(event_count, has_turn_started, terminal_type)`` summary.

    Signature-keyed like the terminal-id cache: the caller holds the journal
    file lock, so a signature mismatch can only mean a foreign append landed
    since the last lookup; the fallback is a full rescan, never a guess. When
    ``load_turn_events`` already parsed the same file bytes, its shared
    summary is reused and it primes both append-time caches together.
    """

    if not turn_id or not path.exists():
        return (0, False, "")
    key = _sequence_cache_key(path)
    mtime_ns, size = _sequence_file_signature(path)
    with _TURN_TRANSITION_CACHE_LOCK:
        cached = _TURN_TRANSITION_CACHE.get(key)
        if cached is not None and cached[1] == mtime_ns and cached[2] == size:
            return cached[0].get(turn_id, (0, False, ""))
    shared = _shared_turn_state_from_prefix_cache(path, mtime_ns=mtime_ns, size=size)
    if shared is not None:
        summaries, terminal_ids = shared
        _prime_turn_state_caches(
            path,
            mtime_ns=mtime_ns,
            size=size,
            summaries=summaries,
            terminal_ids=terminal_ids,
        )
        return summaries.get(turn_id, (0, False, ""))
    summaries = _scan_turn_transition_summaries(path)
    with _TURN_TRANSITION_CACHE_LOCK:
        _TURN_TRANSITION_CACHE[key] = (summaries, mtime_ns, size)
    return summaries.get(turn_id, (0, False, ""))


# Only turn-level events change the recovery verdict; marking every token
# delta would turn the hint into a hot write amplifier.
_HINT_EVENT_TYPES = frozenset(
    {
        EVENT_TURN_STARTED,
        EVENT_TURN_COMPLETED,
        EVENT_TURN_FAILED,
        EVENT_TURN_INTERRUPTED,
        EVENT_SESSION_RECOVERY_RESUMED,
    }
)


def _write_recovery_hint(
    path: Path, turn_id: str, event_type: str, sequence: int
) -> None:
    """Refresh the recovery sidecar hint for the newest turn-level event."""

    from core.chat.turn_journal_hint import write_journal_hint

    terminal_type = event_type if event_type in TERMINAL_EVENTS else ""
    write_journal_hint(
        path,
        turn_id=turn_id,
        turn_state=TURN_STATE_TERMINAL if terminal_type else TURN_STATE_OPEN,
        terminal_type=terminal_type,
        event_type=event_type,
        sequence=sequence,
    )


def _remember_turn_transition_summary(path: Path, turn_id: str, event_type: str) -> None:
    """Fold the just-appended event into the cached per-turn summary.

    Mirrors ``_remember_terminal_turn_id``: the cache entry (if any) predates
    this append, so patch the turn's summary and store the post-append file
    signature. The caller holds the journal file lock, so no foreign append
    can interleave.
    """

    if not turn_id:
        return
    key = _sequence_cache_key(path)
    mtime_ns, size = _sequence_file_signature(path)
    with _TURN_TRANSITION_CACHE_LOCK:
        cached = _TURN_TRANSITION_CACHE.get(key)
        base = dict(cached[0]) if cached is not None else {}
        summary = list(base.get(turn_id, (0, False, "")))
        _fold_turn_transition_summary(summary, event_type)
        base[turn_id] = (summary[0], summary[1], summary[2])
        _TURN_TRANSITION_CACHE[key] = (base, mtime_ns, size)


def turn_transition_state_from_summary(summary: tuple[int, bool, str]) -> str:
    """Map a per-turn summary onto its abstract transition-table state."""

    event_count, _has_turn_started, terminal_type = summary
    if event_count <= 0:
        return TURN_STATE_PRISTINE
    if terminal_type:
        return TURN_STATE_TERMINAL
    return TURN_STATE_OPEN


def turn_transition_state_from_event_types(event_types: Iterable[str]) -> str:
    """Abstract turn state for a list of already-journaled event types."""

    summary: list = [0, False, ""]
    for event_type in event_types or []:
        _fold_turn_transition_summary(summary, str(event_type or "").strip())
    return turn_transition_state_from_summary((summary[0], summary[1], summary[2]))


def classify_turn_event_transition(
    summary: tuple[int, bool, str],
    next_event_type: str,
) -> tuple[bool, str]:
    """Classify one hypothetical append against the transition table.

    Returns ``(legal, reason)``; ``reason`` is empty when legal and names the
    disorder when not, so telemetry (and eventually the hard gate) can explain
    every refusal.
    """

    normalized = str(next_event_type or "").strip()
    state = turn_transition_state_from_summary(summary)
    phase = turn_event_phase(normalized)
    if phase in TURN_EVENT_TRANSITIONS.get(state, frozenset()):
        return True, ""
    event_count, _has_turn_started, terminal_type = summary
    if state == TURN_STATE_PRISTINE:
        reason = f"{phase} event before any turn scaffold for this turn"
    elif state == TURN_STATE_OPEN:
        reason = "duplicate turn_started for an already-open turn"
    elif phase == TURN_PHASE_TERMINAL:
        reason = f"duplicate terminal event; turn already settled with {terminal_type}"
    else:
        reason = f"{phase} event after terminal {terminal_type}"
    return False, reason


def evaluate_turn_event_transition(
    prior_event_types: Iterable[str],
    next_event_type: str,
) -> tuple[str, bool, str]:
    """Evaluate one hypothetical append against the transition table.

    Convenience over ``turn_transition_state_from_event_types`` +
    ``classify_turn_event_transition`` for callers holding an event list
    instead of a cached summary. Returns ``(state, legal, reason)``.
    """

    summary_list: list = [0, False, ""]
    for event_type in prior_event_types or []:
        _fold_turn_transition_summary(summary_list, str(event_type or "").strip())
    summary = (summary_list[0], summary_list[1], summary_list[2])
    legal, reason = classify_turn_event_transition(summary, next_event_type)
    return turn_transition_state_from_summary(summary), legal, reason


def _emit_turn_transition_violation(record: dict[str, Any]) -> None:
    """Best-effort telemetry for one violating append; never raises."""

    with _TURN_TRANSITION_HOOK_LOCK:
        hook = _TURN_TRANSITION_HOOK
    if hook is None:
        return
    try:
        hook(record)
    except Exception:  # noqa: BLE001 - telemetry must never fail the append
        pass


_TURN_EVENTS_PREFIX_CACHE: dict[str, dict[str, Any]] = {}
_TURN_EVENTS_PREFIX_CACHE_MAX_ENTRIES = 128
# Parsed prefix events are several times the journal byte offset they came
# from; cap the whole cache so long sessions cannot pin unbounded history.
_TURN_EVENTS_PREFIX_CACHE_MAX_BYTES = 256 * 1024 * 1024
_TURN_EVENTS_PREFIX_CACHE_GUARD = threading.Lock()


def _turn_events_prefix_entry_weight(entry: Any) -> int:
    if isinstance(entry, dict):
        stored = entry.get("weight")
        if isinstance(stored, (int, float)) and stored > 0:
            return int(stored)
        return estimate_event_file_bytes(entry.get("size") or 0)
    return estimate_event_file_bytes(0)


def _turn_events_prefix_entry_recency(entry: Any) -> float:
    if isinstance(entry, dict):
        return float(entry.get("last_access") or 0.0)
    return 0.0


def _remember_turn_events_prefix(key: str, value: dict[str, Any]) -> None:
    weight = estimate_event_file_bytes(value.get("size") or 0)
    with _TURN_EVENTS_PREFIX_CACHE_GUARD:
        if weight > _TURN_EVENTS_PREFIX_CACHE_MAX_BYTES:
            # A single oversized prefix is not cached; callers still get the
            # freshly parsed events from this read.
            _TURN_EVENTS_PREFIX_CACHE.pop(key, None)
            return
        stored = dict(value)
        stored["weight"] = weight
        stored["last_access"] = time.monotonic()
        _TURN_EVENTS_PREFIX_CACHE[key] = stored
        evict_lru_entries(
            _TURN_EVENTS_PREFIX_CACHE,
            max_entries=_TURN_EVENTS_PREFIX_CACHE_MAX_ENTRIES,
            max_bytes=_TURN_EVENTS_PREFIX_CACHE_MAX_BYTES,
            weight_of=lambda _key, entry: _turn_events_prefix_entry_weight(entry),
            recency_of=lambda _key, entry: _turn_events_prefix_entry_recency(entry),
        )


def _touch_turn_events_prefix(key: str) -> None:
    with _TURN_EVENTS_PREFIX_CACHE_GUARD:
        entry = _TURN_EVENTS_PREFIX_CACHE.get(key)
        if isinstance(entry, dict):
            entry["last_access"] = time.monotonic()


def _forget_turn_events_prefix(key: str) -> None:
    with _TURN_EVENTS_PREFIX_CACHE_GUARD:
        _TURN_EVENTS_PREFIX_CACHE.pop(key, None)


def _shared_turn_state_from_prefix_cache(
    path: Path,
    *,
    mtime_ns: int,
    size: int,
) -> tuple[dict[str, tuple[int, bool, str]], frozenset[str]] | None:
    """Return append-time summaries derived from the parsed-events cache.

    ``load_turn_events`` stores the transition summaries and terminal turn ids
    it folded alongside the parsed events, keyed by the same ``(mtime_ns,
    size, watermark signature)`` triple that invalidates the events cache. A
    matching entry therefore describes this exact journal file, including
    cross-process rewrite epochs; any drift returns ``None`` so callers fall
    back to their own authoritative scan.
    """

    if mtime_ns < 0 or size < 0:
        return None
    key = str(path)
    watermark_signature = _sequence_file_signature(_sequence_watermark_path(path))
    with _TURN_EVENTS_PREFIX_CACHE_GUARD:
        cached = _TURN_EVENTS_PREFIX_CACHE.get(key)
        if not isinstance(cached, dict):
            return None
        if int(cached.get("size", -1)) != int(size):
            return None
        if int(cached.get("mtime_ns", -1)) != int(mtime_ns):
            return None
        if tuple(cached.get("watermark_signature") or ()) != watermark_signature:
            return None
        summaries = cached.get("transition_summaries")
        terminal_ids = cached.get("terminal_turn_ids")
        if not isinstance(summaries, dict) or terminal_ids is None:
            return None
        return dict(summaries), terminal_ids


def _prime_turn_state_caches(
    path: Path,
    *,
    mtime_ns: int,
    size: int,
    summaries: dict[str, tuple[int, bool, str]],
    terminal_ids: frozenset[str],
) -> None:
    """Seed both append-time caches from one shared parsed-events summary.

    Storing them together matters for the batched acceptance scaffold: the
    first ``turn_started`` append refreshes the terminal cache signature after
    its write, so the following ``user_message`` post-terminal guard sees a
    complete terminal set instead of triggering a full scan.
    """

    key = _sequence_cache_key(path)
    with _TURN_TRANSITION_CACHE_LOCK:
        _TURN_TRANSITION_CACHE[key] = (dict(summaries), mtime_ns, size)
    with _TERMINAL_SET_CACHE_LOCK:
        _TERMINAL_SET_CACHE[key] = (terminal_ids, mtime_ns, size)


def _parse_journal_segment(
    handle: Any,
    *,
    start_offset: int,
) -> tuple[list[TurnJournalEvent], int]:
    """Parse newline-terminated lines from ``start_offset``.

    Returns the parsed events plus the resumable byte offset — just past the
    last successfully parsed line.  Malformed or partial trailing lines leave
    the resumable offset behind them so the next load re-reads them once the
    writer has completed the append.
    """

    handle.seek(start_offset)
    payload = handle.read()
    complete_end = payload.rfind(b"\n")
    if complete_end < 0:
        return [], start_offset
    events: list[TurnJournalEvent] = []
    parsed_offset = start_offset
    cursor = start_offset
    for raw in payload[:complete_end + 1].split(b"\n")[:-1]:
        line_end = cursor + len(raw) + 1
        cursor = line_end
        text = raw.strip()
        if not text:
            parsed_offset = line_end
            continue
        try:
            parsed = _loads_journal_line(text)
        except (ValueError, UnicodeDecodeError):
            continue
        event = TurnJournalEvent.from_dict(parsed)
        if event is None:
            continue
        events.append(event)
        parsed_offset = line_end
    return events, parsed_offset


def _journal_file_exists(path: Path) -> bool:
    """Return whether the journal exists without masking non-missing I/O errors.

    ``Path.exists()`` collapses errors such as permission denial into ``False``,
    which makes an unreadable existing journal indistinguishable from a session
    that has no history yet. Only a genuinely missing path is empty history.
    """

    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True


def load_turn_events(project_root: Path, session_id: str) -> list[TurnJournalEvent]:
    path = turn_journal_path(project_root, session_id)
    if not _journal_file_exists(path):
        return []
    with _journal_thread_lock(path):
        if not _journal_file_exists(path):
            return []
        events = _load_turn_events_with_prefix_reuse(path)
    result = list(events)
    result.sort(key=lambda item: (item.sequence, item.timestamp, item.event_id))
    return result


def _load_turn_events_with_prefix_reuse(path: Path) -> list[TurnJournalEvent]:
    """Full replay with append-only prefix reuse.

    The journal is strictly append-only and events are frozen, so when the file
    has only grown since the last read the already-parsed prefix objects can be
    reused and only the new tail needs parsing.  Anything other than pure
    growth (shrink, same size with a new mtime) falls back to a full re-read.

    Growth alone does not prove append-only: another process may have run
    ``rewrite_turn_events`` (edit-resubmit truncation) and re-extended the file
    past our cached size.  Every rewrite force-touches the sequence watermark
    file, so the watermark's (mtime, size) signature acts as the rewrite epoch:
    a changed signature invalidates the cached prefix the same way
    :func:`_latest_sequence` keys its cache on the watermark signature.
    """

    try:
        with path.open("rb") as handle:
            stat = path.stat()
            size = int(stat.st_size)
            mtime_ns = int(stat.st_mtime_ns)
            watermark_signature = _sequence_file_signature(_sequence_watermark_path(path))
            key = str(path)
            cached = _TURN_EVENTS_PREFIX_CACHE.get(key)
            if cached is not None:
                cached_size = int(cached["size"])
                cached_mtime_ns = int(cached["mtime_ns"])
                watermark_changed = tuple(cached["watermark_signature"]) != watermark_signature
                if size == cached_size and mtime_ns == cached_mtime_ns and not watermark_changed:
                    _touch_turn_events_prefix(key)
                    return list(cached["events"])
                if (
                    size < cached_size
                    or (size == cached_size and mtime_ns != cached_mtime_ns)
                    or watermark_changed
                ):
                    cached = None
            resume_offset = int(cached["size"]) if cached is not None else 0
            prefix: list[TurnJournalEvent] = list(cached["events"]) if cached is not None else []
            tail, parsed_offset = _parse_journal_segment(handle, start_offset=resume_offset)
            events = [*prefix, *tail]
            if parsed_offset > 0:
                summaries, terminal_ids = _summarize_turn_events_for_caches(events)
                _remember_turn_events_prefix(key, {
                    "size": parsed_offset,
                    "mtime_ns": mtime_ns,
                    "watermark_signature": watermark_signature,
                    "events": tuple(events),
                    "transition_summaries": summaries,
                    "terminal_turn_ids": terminal_ids,
                })
            else:
                _forget_turn_events_prefix(key)
            return events
    except FileNotFoundError:
        _forget_turn_events_prefix(str(path))
        return []
    except OSError:
        _forget_turn_events_prefix(str(path))
        raise


def load_latest_turn_events_for_preview(
    project_root: Path,
    session_id: str,
    *,
    limit: int = 64,
    journal_workspace_root: Path | None = None,
) -> tuple[list[TurnJournalEvent], bool, bool]:
    """Load a bounded journal tail suitable only for latest-message previews.

    Tool result payloads can contain megabytes of output even though the session
    index only needs their position inside the latest-message scan window.  The
    preview reader therefore replaces tool events with correlation-preserving
    placeholders and fully parses only events that can contribute visible text.
    Unknown event types or malformed relevant events mark the slice unsafe so
    callers can fall back to the canonical full replay.

    Returns ``(events, reached_start, safe)``.
    """

    normalized_limit = max(1, int(limit or 1))
    path = turn_journal_path(
        project_root,
        session_id,
        journal_workspace_root=journal_workspace_root,
    )
    if not path.exists():
        return [], True, True
    with _journal_thread_lock(path):
        if not path.exists():
            return [], True, True
        raw_lines, reached_start = _read_latest_journal_lines(
            path,
            limit=normalized_limit,
        )

    events: list[TurnJournalEvent] = []
    safe = True
    for raw in raw_lines:
        event_type = _latest_preview_event_type(raw)
        if not event_type:
            safe = False
            continue
        if event_type not in _LATEST_PREVIEW_KNOWN_EVENT_TYPES:
            safe = False
            continue
        if event_type in _LATEST_PREVIEW_IGNORED_EVENT_TYPES:
            continue
        if (
            event_type == EVENT_ASSISTANT_ITEM_COMMITTED
            and not _latest_preview_visible_in_model(raw)
        ):
            continue
        if event_type in _LATEST_PREVIEW_TOOL_EVENT_TYPES:
            event = _latest_preview_tool_placeholder(raw, event_type=event_type)
        else:
            try:
                event = TurnJournalEvent.from_dict(json.loads(raw))
            except (json.JSONDecodeError, UnicodeDecodeError):
                event = None
        if event is None:
            safe = False
            continue
        events.append(event)

    events.sort(key=lambda item: (item.sequence, item.timestamp, item.event_id))
    return events, reached_start, safe


def _read_latest_journal_lines(
    path: Path,
    *,
    limit: int,
    chunk_size: int = 64 * 1024,
) -> tuple[list[bytes], bool]:
    chunks: list[bytes] = []
    newline_count = 0
    reached_start = False
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            position = handle.tell()
            while position > 0 and newline_count <= limit:
                read_size = min(chunk_size, position)
                position -= read_size
                handle.seek(position)
                chunk = handle.read(read_size)
                chunks.append(chunk)
                newline_count += chunk.count(b"\n")
            reached_start = position == 0
    except OSError:
        return [], False
    encoded = b"".join(reversed(chunks))
    return encoded.splitlines()[-limit:], reached_start


def _latest_preview_event_type(raw: bytes) -> str:
    match = _LATEST_PREVIEW_EVENT_TYPE_RE.search(raw)
    if match is None:
        return ""
    try:
        return match.group(1).decode("ascii")
    except UnicodeDecodeError:
        return ""


def _latest_preview_visible_in_model(raw: bytes) -> bool:
    matches = list(_LATEST_PREVIEW_VISIBLE_RE.finditer(raw))
    return not matches or matches[-1].group(1) == b"true"


def _latest_preview_json_string(raw: bytes, key: str) -> str:
    pattern = re.compile(
        rb'"' + re.escape(key.encode("ascii")) + rb'"\s*:\s*"((?:\\.|[^"\\])*)"'
    )
    match = pattern.search(raw)
    if match is None:
        return ""
    try:
        return str(json.loads(b'"' + match.group(1) + b'"') or "").strip()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return ""


def _latest_preview_tool_placeholder(
    raw: bytes,
    *,
    event_type: str,
) -> TurnJournalEvent | None:
    tool_name = _latest_preview_json_string(raw, "name")
    if event_type in {EVENT_CLI_TASK_SENT, EVENT_CLI_TASK_RESULT}:
        tool_name = tool_name or "cli_agent_run_tool"
    if not tool_name:
        return None
    tool_call_id = _latest_preview_json_string(raw, "toolCallId")
    sequence_match = _LATEST_PREVIEW_SEQUENCE_RE.search(raw)
    sequence = int(sequence_match.group(1)) if sequence_match is not None else 0
    status = _latest_preview_json_string(raw, "status")
    if not status:
        status = "running" if event_type in {EVENT_TOOL_CALL_STARTED, EVENT_CLI_TASK_SENT} else "done"
    tool_call = {
        "name": tool_name,
        "status": status,
    }
    if tool_call_id:
        tool_call["id"] = tool_call_id
        tool_call["toolCallId"] = tool_call_id
    return TurnJournalEvent(
        schema_version=SCHEMA_VERSION,
        event_id=_latest_preview_json_string(raw, "eventId") or f"preview-event-{sequence}",
        session_id=_latest_preview_json_string(raw, "sessionId"),
        turn_id=_latest_preview_json_string(raw, "turnId"),
        sequence=sequence,
        event_type=event_type,
        status=status,
        timestamp=_latest_preview_json_string(raw, "timestamp"),
        source="latest_preview",
        payload={"toolCall": tool_call},
        visible_in_model=_latest_preview_visible_in_model(raw),
        tool_call_id=tool_call_id,
        correlation_id=_latest_preview_json_string(raw, "correlationId"),
    )


def rewrite_turn_events(project_root: Path, session_id: str, events: Iterable[TurnJournalEvent]) -> None:
    """Replace the journal file. This is an explicit exception to append-only.

    Allowed owners: edit-resubmit truncation and group-room transcript cleanup.
    Model context must reconstruct from the rewritten JSONL afterwards; do not
    treat rewrite as a second conversation fact source. The sequence watermark
    keeps every previously issued cursor valid: the next append starts above
    both the retained tail and any dropped event.
    """
    path = turn_journal_path(project_root, session_id)
    event_list = [event for event in list(events or []) if isinstance(event, TurnJournalEvent)]
    with _journal_thread_lock(path):
        _ensure_journal_parent(path)
        with _journal_file_lock(path):
            previous_sequence = _latest_sequence(path)
            if not event_list:
                try:
                    path.unlink()
                    _fsync_directory(path.parent)
                except FileNotFoundError:
                    pass
                except OSError:
                    return
                _forget_sequence(path)
                # The rewrite shrank (or removed) the file. In-process readers
                # drop their events-prefix cache here, but another process's
                # cache survives: force-touch the watermark so its mtime acts
                # as a rewrite epoch that invalidates those caches once later
                # appends push the size past the cached prefix.
                _forget_turn_events_prefix(str(path))
                # Dropping the file must not reissue cursors clients already saw.
                _write_sequence_watermark(path, previous_sequence, force_touch=True)
                return
            retained_sequence = max((event.sequence for event in event_list), default=0)
            tmp_path = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
            try:
                encoded = b"".join(
                    (
                        json.dumps(event.to_dict(), ensure_ascii=False, separators=(",", ":"))
                        + "\n"
                    ).encode("utf-8")
                    for event in event_list
                )
                with tmp_path.open("xb") as handle:
                    handle.write(encoded)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_path, path)
                _fsync_directory(path.parent)
                _forget_sequence(path)
                # Same staleness hazard as the unlink branch above: in-process
                # readers forget here, and the forced watermark touch below is
                # what tells other processes their events-prefix cache is stale.
                _forget_turn_events_prefix(str(path))
                _write_sequence_watermark(path, max(previous_sequence, retained_sequence), force_touch=True)
            except OSError:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass


@dataclass(frozen=True)
class JournalEventTree:
    """Parent chain + head pointer derived from an append-only event stream."""

    events_by_id: dict[str, TurnJournalEvent]
    parent_by_id: dict[str, str]
    branch_by_id: dict[str, str]
    alias_by_id: dict[str, str]
    chain_ids: list[str]


def build_journal_event_tree(events: Iterable[TurnJournalEvent]) -> JournalEventTree:
    """Build the shared event tree used by folding and branch analysis.

    ``edit``/``regenerate`` markers cut the active chain back to
    ``fromEventId``; ``head_select`` markers rebuild the chain from the target
    event's parent pointers. Regenerate markers also record an alias from the
    re-appended user message to the message it replaces, so branch metadata can
    keep assistant alternatives grouped under one logical node.
    """

    events_by_id: dict[str, TurnJournalEvent] = {}
    parent_by_id: dict[str, str] = {}
    branch_by_id: dict[str, str] = {}
    alias_by_id: dict[str, str] = {}
    chain_ids: list[str] = []
    chain_index: dict[str, int] = {}
    tip = ""
    current_branch_id = "main"
    pending_regenerate_alias: tuple[str, str] | None = None
    for event in list(events or []):
        event_id = str(getattr(event, "event_id", "") or "").strip()
        if not event_id:
            continue
        if event.event_type != EVENT_BRANCH_REBASE:
            if event_id in events_by_id:
                continue
            events_by_id[event_id] = event
            parent_by_id[event_id] = tip
            branch_by_id[event_id] = current_branch_id
            chain_ids.append(event_id)
            chain_index[event_id] = len(chain_ids) - 1
            tip = event_id
            if pending_regenerate_alias is not None:
                pending_turn_id, replaced_user_event_id = pending_regenerate_alias
                if (
                    event.event_type == EVENT_USER_MESSAGE
                    and str(event.turn_id or "").strip() == pending_turn_id
                    and replaced_user_event_id in events_by_id
                ):
                    alias_by_id[event_id] = replaced_user_event_id
                pending_regenerate_alias = None
            continue
        payload = event.payload if isinstance(event.payload, dict) else {}
        operation = str(payload.get("operation") or "").strip()
        from_event_id = str(payload.get("fromEventId") or event.parent_event_id or "").strip()
        if operation in {"edit", "regenerate"}:
            if not from_event_id:
                # Fork at the very start of the conversation history.
                chain_ids = []
                chain_index = {}
                tip = ""
                pending_regenerate_alias = None
                current_branch_id = str(payload.get("branchId") or "").strip() or f"branch-{event_id}"
                continue
            cut_index = chain_index.get(from_event_id)
            if cut_index is None:
                # Malformed or concurrent marker: keep the current path rather
                # than dropping the whole transcript.
                continue
            replaced_user_event_id = ""
            if operation == "regenerate":
                for active_id in chain_ids[cut_index + 1:]:
                    candidate = events_by_id.get(active_id)
                    if candidate is not None and candidate.event_type == EVENT_USER_MESSAGE:
                        replaced_user_event_id = active_id
                        break
            chain_ids = chain_ids[: cut_index + 1]
            chain_index = {active_id: index for index, active_id in enumerate(chain_ids)}
            tip = chain_ids[-1]
            pending_regenerate_alias = (
                (str(event.turn_id or "").strip(), replaced_user_event_id)
                if operation == "regenerate" and replaced_user_event_id
                else None
            )
            current_branch_id = str(payload.get("branchId") or "").strip() or f"branch-{event_id}"
            continue
        if operation == "head_select":
            if not from_event_id:
                chain_ids = []
                chain_index = {}
                tip = ""
                pending_regenerate_alias = None
                continue
            if from_event_id not in events_by_id:
                # Target was never seen in this journal segment (bounded preview
                # or newer schema): keep the current path instead of guessing.
                continue
            path: list[str] = []
            cursor = from_event_id
            seen: set[str] = set()
            while cursor and cursor in events_by_id and cursor not in seen:
                seen.add(cursor)
                path.append(cursor)
                cursor = parent_by_id.get(cursor, "")
            path.reverse()
            chain_ids = path
            chain_index = {active_id: index for index, active_id in enumerate(chain_ids)}
            tip = chain_ids[-1] if chain_ids else ""
            pending_regenerate_alias = None
            current_branch_id = branch_by_id.get(from_event_id, current_branch_id)
            continue
        # Unknown operations from newer schemas keep the current path instead
        # of guessing a cut point.
    return JournalEventTree(
        events_by_id=events_by_id,
        parent_by_id=parent_by_id,
        branch_by_id=branch_by_id,
        alias_by_id=alias_by_id,
        chain_ids=chain_ids,
    )


def fold_active_events(events: Iterable[TurnJournalEvent]) -> list[TurnJournalEvent]:
    """Return the active-path view of a journal stream.

    ``branch_rebase`` markers record forks while the old events stay in the
    file for audit. The fold is a pure function: model replay, turn items,
    detail projection, and preview fallbacks all use this single
    implementation. Unknown event types (including markers written by newer
    schemas) never crash or reorder replay.

    ``edit``/``regenerate`` markers cut the active path back to
    ``fromEventId``; ``head_select`` markers move the head pointer to any event
    already seen in the journal (typically a sibling branch leaf), which lets
    the fold restore a superseded branch without rewriting the file.
    """

    tree = build_journal_event_tree(events)
    return [tree.events_by_id[event_id] for event_id in tree.chain_ids]


def latest_open_turn_id(events: Iterable[TurnJournalEvent]) -> str:
    raw_events = list(events or [])
    terminal_turn_ids = {
        event.turn_id
        for event in raw_events
        if event.turn_id and event.event_type in TERMINAL_EVENTS
    }
    for event in reversed(fold_active_events(raw_events)):
        if event.turn_id and event.event_type == EVENT_TURN_STARTED and event.turn_id not in terminal_turn_ids:
            return event.turn_id
    return ""


def event_projection_category(event_type: str) -> str:
    normalized = str(event_type or "").strip()
    if normalized in VOLATILE_MODEL_EVENT_TYPES:
        return "volatile_model"
    if normalized in MODEL_VISIBLE_EVENT_TYPES:
        return "model"
    if normalized in AUDIT_ONLY_EVENT_TYPES:
        return "audit"
    return "unknown"


def event_has_model_projection(event: TurnJournalEvent | str) -> bool:
    if isinstance(event, TurnJournalEvent):
        if not event.visible_in_model:
            return False
        event_type = event.event_type
    else:
        event_type = str(event or "").strip()
    return event_projection_category(event_type) in {"model", "volatile_model"}


def append_interrupted_if_open(
    project_root: Path,
    session_id: str,
    *,
    active_turn_id: str = "",
    reason: str = "process_restarted",
    source: str = "turn_journal_reconcile",
) -> TurnJournalEvent | None:
    events = load_turn_events(project_root, session_id)
    turn_id = latest_open_turn_id(events)
    if not turn_id:
        return None
    if active_turn_id and turn_id == active_turn_id:
        return None
    return append_turn_event(
        project_root,
        session_id,
        turn_id,
        EVENT_TURN_INTERRUPTED,
        status="interrupted",
        payload={
            "reason": str(reason or "process_restarted").strip() or "process_restarted",
            "marker": TURN_INTERRUPTED_MARKER,
        },
        source=source,
    )


def _canonical_item_payload(protocol_event: Any, *, outcome: Any) -> dict[str, Any]:
    diagnostic_summary = dict(getattr(protocol_event, "diagnostic_summary", {}) or {})
    call_id = str(getattr(protocol_event, "call_id", "") or "").strip()
    tool_name = str(getattr(protocol_event, "tool_name", "") or "").strip()
    channel = str(getattr(protocol_event, "channel", "") or "").strip().lower()
    phase = str(getattr(protocol_event, "phase", "") or "").strip().lower()
    if call_id or tool_name:
        kind = "tool_call"
        channel = channel or "commentary"
        phase = phase or "tool_call"
    elif channel == "reasoning":
        kind = "reasoning"
    elif channel == "commentary":
        kind = "commentary"
    else:
        kind = "assistant_message"
        channel = channel or "answer"
        phase = phase or ("final_answer" if str(getattr(outcome, "kind", "")) == "final_answer" else "interim")
    terminal = bool(getattr(protocol_event, "terminal", False)) or (
        str(getattr(outcome, "kind", "")) == "final_answer"
        and channel == "answer"
        and phase == "final_answer"
    )
    payload = {
        "schemaVersion": 2,
        "sessionId": str(getattr(protocol_event, "session_id", "") or "").strip(),
        "turnId": str(getattr(protocol_event, "turn_id", "") or "").strip(),
        "invocationId": str(getattr(protocol_event, "invocation_id", "") or "").strip(),
        "iteration": max(0, int(getattr(protocol_event, "iteration", 0) or 0)),
        "itemId": str(getattr(protocol_event, "item_id", "") or "").strip(),
        "revision": max(0, int(getattr(protocol_event, "item_revision", 0) or 0)),
        "sequence": max(0, int(getattr(protocol_event, "sequence", 0) or 0)),
        "kind": kind,
        "channel": channel,
        "phase": phase,
        "status": str(getattr(protocol_event, "status", "") or "completed").strip().lower(),
        "protocol": str(diagnostic_summary.get("protocol") or "canonical").strip().lower(),
        "provisional": bool(getattr(protocol_event, "provisional", False)),
        "terminal": terminal,
        "text": str(getattr(protocol_event, "text", "") or ""),
        "callId": call_id,
        "toolName": tool_name,
        "diagnosticSummary": diagnostic_summary,
    }
    input_text = str(getattr(protocol_event, "input", "") or "").strip()
    if input_text:
        payload["input"] = input_text
    output_text = str(getattr(protocol_event, "output", "") or "").strip()
    if output_text:
        payload["output"] = output_text
    # Provider receipts are audit/business evidence, not conversation state.
    # Challenge-scoped callers persist them through the existing receipt
    # registry before this canonical conversation item is appended.  Legacy
    # journals remain readable through the compatibility helpers below, but
    # new journal items must never embed receipt payloads or their excerpts.
    return payload


def append_canonical_turn_outcome(
    project_root: str | Path,
    session_id: str,
    turn_id: str,
    outcome: Any,
) -> list["TurnJournalEvent"]:
    """Commit canonical item identities before their tool lifecycle events."""

    normalized_session_id = str(session_id or "").strip()
    normalized_turn_id = str(turn_id or "").strip()
    identity = getattr(outcome, "identity", None)
    if identity is None or not normalized_session_id or not normalized_turn_id:
        raise ValueError("canonical outcome requires session_id, turn_id, and identity")
    outcome_session_id = str(getattr(identity, "session_id", "") or "").strip()
    outcome_turn_id = str(getattr(identity, "turn_id", "") or "").strip()
    if outcome_session_id != normalized_session_id or (outcome_turn_id and outcome_turn_id != normalized_turn_id):
        raise ValueError("canonical outcome identity does not match journal turn")

    protocol_events = [
        event
        for event in tuple(getattr(outcome, "events", ()) or ())
        if str(getattr(event, "kind", "") or "").strip() == "item_completed"
    ]
    committed_call_ids = {
        str(getattr(event, "call_id", "") or "").strip()
        for event in protocol_events
        if str(getattr(event, "call_id", "") or "").strip()
    }
    for tool_call in tuple(getattr(outcome, "tool_calls", ()) or ()):
        if str(getattr(tool_call, "call_id", "") or "").strip() not in committed_call_ids:
            tool_identity = getattr(tool_call, "identity", identity)
            protocol_events.append(
                SimpleNamespace(
                    session_id=getattr(tool_identity, "session_id", normalized_session_id),
                    turn_id=getattr(tool_identity, "turn_id", normalized_turn_id),
                    invocation_id=getattr(tool_identity, "invocation_id", ""),
                    iteration=getattr(tool_identity, "iteration", 0),
                    item_id=getattr(tool_identity, "item_id", ""),
                    item_revision=getattr(tool_identity, "item_revision", 0),
                    sequence=0,
                    call_id=getattr(tool_call, "call_id", ""),
                    tool_name=getattr(tool_call, "name", ""),
                    channel="commentary",
                    phase="tool_call",
                    status="ready",
                    text="",
                    provisional=False,
                    terminal=False,
                    diagnostic_summary={},
                )
            )
    has_final_item = any(
        str(getattr(event, "channel", "") or "").strip().lower() == "answer"
        and str(getattr(event, "phase", "") or "").strip().lower() == "final_answer"
        for event in protocol_events
    )
    if str(getattr(outcome, "kind", "")) == "final_answer" and not has_final_item:
        protocol_events.append(
            SimpleNamespace(
                session_id=outcome_session_id,
                turn_id=outcome_turn_id or normalized_turn_id,
                invocation_id=str(getattr(identity, "invocation_id", "") or ""),
                iteration=getattr(identity, "iteration", 0),
                item_id=getattr(identity, "item_id", ""),
                item_revision=getattr(identity, "item_revision", 0),
                sequence=0,
                call_id="",
                tool_name="",
                channel="answer",
                phase="final_answer",
                status="completed",
                text=str(getattr(outcome, "final_text", "") or ""),
                provisional=False,
                terminal=True,
                diagnostic_summary={},
            )
        )

    existing_keys = {
        (
            str(event.payload.get("invocationId") or ""),
            int(event.payload.get("iteration") or 0),
            str(event.payload.get("itemId") or ""),
            int(event.payload.get("revision") or 0),
            str(event.payload.get("kind") or ""),
            str(event.payload.get("callId") or ""),
        )
        for event in load_turn_events(project_root, normalized_session_id)
        if event.event_type == EVENT_ASSISTANT_ITEM_COMMITTED and event.turn_id == normalized_turn_id
    }
    committed: list[TurnJournalEvent] = []
    for protocol_event in protocol_events:
        payload = _canonical_item_payload(protocol_event, outcome=outcome)
        key = (
            payload["invocationId"], payload["iteration"], payload["itemId"],
            payload["revision"], payload["kind"], payload["callId"],
        )
        if key in existing_keys:
            continue
        committed.append(
            append_turn_event(
                project_root,
                normalized_session_id,
                normalized_turn_id,
                EVENT_ASSISTANT_ITEM_COMMITTED,
                status=payload["status"],
                payload=payload,
                source="canonical_turn_outcome",
                visible_in_model=(payload["kind"] == "assistant_message" and payload["channel"] == "answer" and payload["phase"] == "final_answer"),
                projection_kind="session_turn_item_v2",
                provider_role="assistant",
                tool_call_id=payload["callId"],
                correlation_id=payload["invocationId"],
                source_kind="canonical_protocol",
            )
        )
        existing_keys.add(key)
    return committed


def _event_timestamp_ms(value: str) -> int | None:
    """Parse a journal timestamp into epoch milliseconds; None when unparseable.

    Journal writers emit UTC ISO-8601 (``_now_timestamp``); naive legacy stamps
    are read as UTC so differences inside one turn stay on a single clock.
    """

    normalized = str(value or "").strip()
    if not normalized:
        return None
    try:
        text = normalized[:-1] + "+00:00" if normalized.endswith(("Z", "z")) else normalized
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def _tool_error_facts_from_payload(tool_call: dict[str, Any]) -> dict[str, str]:
    """Structured tool_call error wire facts from the result payload.

    ``code`` maps failureClass/timedOut/httpStatus onto a stable fault
    vocabulary (ZCode protocol style); ``message`` reuses the already-safe
    user-visible error/summary preview instead of raw provider payloads.
    """

    failure_class = str(tool_call.get("failureClass") or tool_call.get("failure_class") or "").strip().lower()
    timed_out_raw = tool_call.get("timedOut", tool_call.get("timed_out"))
    timed_out = timed_out_raw is True or str(timed_out_raw).strip().lower() in {"1", "true", "yes", "y", "on"}
    try:
        http_status = int(float(tool_call.get("httpStatus") or tool_call.get("http_status") or 0))
    except (TypeError, ValueError):
        http_status = 0
    if timed_out or failure_class in {"timeout", "timed_out", "tool_timeout"}:
        code = "fault.tool.timeout"
    elif http_status > 0:
        code = f"fault.tool.http_{http_status}"
    elif failure_class:
        code = "fault.tool." + re.sub(r"[^a-z0-9_]+", "_", failure_class).strip("_")
    else:
        code = "fault.tool.failed"
    message = str(
        tool_call.get("error")
        or tool_call.get("summary")
        or tool_call.get("resultPreview")
        or tool_call.get("result_preview")
        or ""
    ).strip()
    if len(message) > 240:
        message = message[:239].rstrip() + "…"
    return {"code": code, "message": message or "Tool call failed."}


def session_turn_items_from_events(
    events: Iterable["TurnJournalEvent"],
    *,
    turn_id: str = "",
) -> list[dict[str, Any]]:
    """Project safe, deterministic SessionTurnItem v2 records from canonical commits.

    Tool items are first committed as ``status=ready`` (pre-execution identity).
    Later ``tool_result`` / CLI result events must upgrade those rows so the live
    transcript does not freeze every tool as ready/pending and flash the UI.

    Journal event timestamps are the only durable instants a settled turn has,
    so they are projected onto the items: every item carries ``createdAt``
    (its commit instant); tool items additionally carry ``updatedAt`` (the
    result instant), ``durationMs`` (started→result) and a structured
    ``error`` for failed calls.  Tools still open when the turn reached a
    terminal event are closed as failed with the synthetic
    ``fault.runtime.toolLifecycleIncomplete`` error (ZCode-aligned lifecycle
    guard), so settled transcripts never freeze a running row.
    """

    normalized_turn_id = str(turn_id or "").strip()
    event_list = fold_active_events(
        sorted(list(events or []), key=lambda item: (item.sequence, item.event_id))
    )
    return _session_turn_items_from_active_events(event_list, turn_id=normalized_turn_id)


def _session_turn_items_from_active_events(
    event_list: Iterable["TurnJournalEvent"], *, turn_id: str = "",
) -> list[dict[str, Any]]:
    """Project an already ordered active path, without sorting or folding again.

    Internal read-snapshot consumers may supply a single turn's active slice.
    Keep lifecycle resolution here shared with the raw journal entry point.
    """
    normalized_turn_id = str(turn_id or "").strip()
    event_list = list(event_list)
    tool_outcomes: dict[str, str] = {}
    tool_semantic_statuses: dict[str, str] = {}
    tool_summaries: dict[str, str] = {}
    tool_inputs: dict[str, str] = {}
    tool_started_at: dict[str, str] = {}
    tool_result_at: dict[str, str] = {}
    tool_error_facts: dict[str, dict[str, str]] = {}
    terminal_at = ""
    for event in event_list:
        if normalized_turn_id and event.turn_id != normalized_turn_id:
            continue
        if event.event_type in TERMINAL_EVENTS:
            terminal_at = str(event.timestamp or "").strip() or terminal_at
            continue
        if event.event_type == EVENT_TOOL_CALL_STARTED:
            started_call_id = _event_tool_call_id(event)
            started_at = str(event.timestamp or "").strip()
            if started_call_id and started_at:
                tool_started_at.setdefault(started_call_id, started_at)
            continue
        if event.event_type not in {EVENT_TOOL_RESULT, EVENT_CLI_TASK_RESULT}:
            continue
        call_id = _event_tool_call_id(event)
        if not call_id:
            continue
        payload = dict(event.payload or {})
        tool_call = dict(payload.get("toolCall") or payload.get("tool_call") or {})
        journal_status = _tool_status_from_event(event, tool_call)
        outcome = _ui_tool_status_from_journal(journal_status)
        tool_outcomes[call_id] = outcome
        # semanticStatus (degraded/fallback/partial) is orthogonal to the coarse
        # outcome; it must survive projection or the UI cannot show a degraded
        # tool as anything other than completed.
        semantic_status = str(
            tool_call.get("semanticStatus") or tool_call.get("semantic_status") or ""
        ).strip().lower()
        if journal_status in {"cancelled", "canceled", "interrupted"}:
            semantic_status = "cancelled"
        if semantic_status:
            tool_semantic_statuses[call_id] = semantic_status
        summary = str(
            tool_call.get("summary")
            or tool_call.get("resultPreview")
            or tool_call.get("result_preview")
            or tool_call.get("result")
            or ""
        ).strip()
        if summary:
            tool_summaries[call_id] = summary[:500]
        if call_id not in tool_inputs:
            arguments = tool_call.get("arguments")
            if isinstance(arguments, dict) and arguments:
                tool_inputs[call_id] = _bounded_tool_input_text(arguments)
        result_at = str(event.timestamp or "").strip()
        if result_at:
            tool_result_at[call_id] = result_at
        if outcome == "failed":
            tool_error_facts[call_id] = _tool_error_facts_from_payload(tool_call)

    items: list[dict[str, Any]] = []
    for event in event_list:
        if event.event_type != EVENT_ASSISTANT_ITEM_COMMITTED:
            continue
        if normalized_turn_id and event.turn_id != normalized_turn_id:
            continue
        payload = dict(event.payload or {})
        kind = str(payload.get("kind") or "assistant_message")
        status = str(payload.get("status") or event.status or "").strip().lower()
        call_id = str(payload.get("callId") or "").strip()
        event_at = str(event.timestamp or "").strip()
        if kind == "tool_call" or call_id:
            if call_id and call_id in tool_outcomes:
                status = tool_outcomes[call_id]
            elif status in {"", "ready", "queued"}:
                # Still open: never leave bare "ready" for the renderer (maps poorly).
                status = "pending"
            if terminal_at and status in {"pending", "running"}:
                # The turn settled while this tool never saw a terminal event
                # (executor early-exit / missing result).  Close it as failed
                # instead of freezing a running row in a settled transcript.
                status = "failed"
        item = {
            "version": 2,
            "id": f"{payload.get('itemId') or event.event_id}:{int(payload.get('revision') or 0)}",
            "type": kind,
            "sessionId": str(payload.get("sessionId") or event.session_id),
            "turnId": str(payload.get("turnId") or event.turn_id),
            "invocationId": str(payload.get("invocationId") or ""),
            "iteration": max(0, int(payload.get("iteration") or 0)),
            "itemId": str(payload.get("itemId") or ""),
            "revision": max(0, int(payload.get("revision") or 0)),
            "sequence": max(0, int(event.sequence or 0)),
            "kind": kind,
            "channel": str(payload.get("channel") or ""),
            "phase": str(payload.get("phase") or ""),
            "status": status,
            "protocol": str(payload.get("protocol") or "canonical"),
            "provisional": bool(payload.get("provisional")),
            "terminal": bool(payload.get("terminal")),
            "text": str(payload.get("text") or ""),
        }
        if event_at:
            item["createdAt"] = event_at
            item["updatedAt"] = event_at
        if call_id:
            item["callId"] = call_id
        if kind == "tool_call":
            result_at = tool_result_at.get(call_id, "")
            if result_at:
                item["updatedAt"] = result_at
                started_ms = _event_timestamp_ms(tool_started_at.get(call_id) or event_at)
                result_ms = _event_timestamp_ms(result_at)
                if started_ms is not None and result_ms is not None and result_ms >= started_ms:
                    item["durationMs"] = result_ms - started_ms
            elif terminal_at:
                item["updatedAt"] = terminal_at
            if status == "failed":
                if call_id in tool_error_facts:
                    item["error"] = dict(tool_error_facts[call_id])
                elif terminal_at:
                    item["error"] = {
                        "code": "fault.runtime.toolLifecycleIncomplete",
                        "message": "Tool call ended without a terminal event.",
                    }
        if call_id and tool_semantic_statuses.get(call_id):
            item["semanticStatus"] = tool_semantic_statuses[call_id]
        if str(payload.get("toolName") or ""):
            item["toolName"] = str(payload.get("toolName"))
        if str(payload.get("code") or ""):
            item["code"] = str(payload.get("code"))
        item_metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        if item_metadata:
            item["metadata"] = dict(item_metadata)
        if str(payload.get("input") or ""):
            item["input"] = str(payload.get("input"))
        elif call_id and tool_inputs.get(call_id):
            # The canonical writer does not persist tool arguments; fall back to
            # the bound input collected from the tool result event so replay can
            # still name the command/arguments (Codex-style tool detail).
            item["input"] = tool_inputs[call_id]
        if str(payload.get("output") or ""):
            item["output"] = str(payload.get("output"))
        if call_id and tool_summaries.get(call_id) and not str(item.get("summary") or "").strip():
            item["summary"] = tool_summaries[call_id]
        diagnostic_summary = dict(payload.get("diagnosticSummary") or {})
        if diagnostic_summary:
            item["diagnosticSummary"] = diagnostic_summary
        protocol_sequence = max(0, int(payload.get("sequence") or 0))
        if protocol_sequence:
            item["protocolSequence"] = protocol_sequence
        items.append(item)
    return items


def _bounded_tool_input_text(arguments: dict[str, Any], *, max_chars: int = 4000) -> str:
    """Bound persisted tool arguments so replay keeps the command, not a blob."""

    try:
        text = json.dumps(arguments, ensure_ascii=False)
    except (TypeError, ValueError):
        return ""
    normalized = str(text or "").strip()
    if not normalized or normalized == "{}":
        return ""
    return normalized if len(normalized) <= max_chars else normalized[:max_chars]


def _ui_tool_status_from_journal(status: str) -> str:
    """Map journal tool terminal statuses onto transcript cell statuses."""

    normalized = str(status or "").strip().lower()
    if normalized in {"done", "success", "succeeded", "completed", "finished", "observed"}:
        return "completed"
    if normalized in {"failed", "failure", "error"}:
        return "failed"
    if normalized in {"timeout", "timed_out"}:
        return "failed"
    if normalized in {"degraded", "fallback", "partial"}:
        return "degraded"
    if normalized in {"cancelled", "canceled", "interrupted"}:
        return "completed"
    if normalized in {"blocked", "no_result"}:
        return "failed"
    if normalized in {"running", "pending", "queued", "ready"}:
        return "pending" if normalized in {"queued", "ready", "pending"} else "running"
    return normalized or "completed"


def read_model_invocation_receipts_from_events(
    events: Iterable[TurnJournalEvent],
    *,
    turn_id: str = "",
) -> list[dict[str, Any]]:
    """Read legacy provider receipts without extending the journal schema.

    New turns persist Challenge Cup receipts in the existing formal receipt
    registry and never add them to conversation events.  This compatibility
    reader remains only so historical journal data stays readable.
    """

    normalized_turn_id = str(turn_id or "").strip()
    event_list = sorted(
        list(events or []),
        key=lambda item: (item.sequence, item.timestamp, item.event_id),
    )
    receipts: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    for event in event_list:
        if event.event_type != EVENT_ASSISTANT_ITEM_COMMITTED:
            continue
        if str(event.source or "").strip() != "canonical_turn_outcome":
            continue
        if normalized_turn_id and str(event.turn_id or "").strip() != normalized_turn_id:
            continue
        payload = event.payload if isinstance(event.payload, Mapping) else {}
        receipt = payload.get("modelInvocationReceipt")
        if isinstance(receipt, Mapping):
            receipt_id = str(receipt.get("receiptId") or "").strip()
            normalized = dict(receipt)
            if not receipt_id:
                continue
            previous = seen.get(receipt_id)
            if previous == normalized:
                continue
            seen[receipt_id] = normalized
            receipts.append(normalized)
    return receipts


def read_model_invocation_receipt_from_events(
    events: Iterable[TurnJournalEvent],
    *,
    turn_id: str = "",
) -> dict[str, Any] | None:
    """Compatibility projection: return the last receipt for the turn."""

    receipts = read_model_invocation_receipts_from_events(events, turn_id=turn_id)
    return receipts[-1] if receipts else None


def _lifecycle_resolved_tool_identities(event_list: list[TurnJournalEvent]) -> dict[str, tuple[set[str], set[str]]]:
    """Collect per-turn tool call identities resolved by lifecycle result events.

    ``tool_result`` / CLI result events already project the canonical tool
    chain for a turn. Persisted assistant partial / message payloads may embed
    the same calls — including their result bodies — as a legacy ``toolCalls``
    bundle (see ``persist_session_turn_result``). For the model replay those
    embedded result copies must be dropped or the same tool call enters model
    history twice; the UI visible projection keeps them untouched.
    """

    identities: dict[str, tuple[set[str], set[str]]] = {}
    for event in event_list:
        if event.event_type not in {EVENT_TOOL_RESULT, EVENT_CLI_TASK_RESULT}:
            continue
        if not event.visible_in_model:
            continue
        turn_id = str(event.turn_id or "").strip()
        if not turn_id:
            continue
        tool_call_id = _event_tool_call_id(event)
        payload = dict(event.payload or {})
        tool_call = dict(payload.get("toolCall") or payload.get("tool_call") or payload)
        name = str(tool_call.get("name") or tool_call.get("toolName") or tool_call.get("tool_name") or "").strip()
        ids, names = identities.setdefault(turn_id, (set(), set()))
        if tool_call_id:
            ids.add(tool_call_id)
        if name:
            names.add(name)
    return identities


_EMBEDDED_ASSISTANT_MESSAGE_KINDS = frozenset(
    {
        "journal_assistant_message",
        "journal_assistant_partial",
    }
)


def _message_without_lifecycle_projected_tool_results(
    message: dict[str, Any],
    lifecycle_tool_identities: dict[str, tuple[set[str], set[str]]],
) -> dict[str, Any]:
    """Drop embedded tool result copies already projected from lifecycle events.

    Applies only to journal assistant partial/message projections (never to
    lifecycle bundles). Only exact identity matches are removed — explicit
    call id, or tool name within the same turn when the entry carries no id —
    and only when the entry actually carries a result body. Bare call
    envelopes stay: they carry parallel-call atomicity when results follow as
    lifecycle events, and unmatched embedded calls are the only record of
    that call.
    """

    if not isinstance(message, dict):
        return message
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    if str(metadata.get("kind") or "").strip() not in _EMBEDDED_ASSISTANT_MESSAGE_KINDS:
        return message
    identity = lifecycle_tool_identities.get(_message_turn_id(message))
    if identity is None:
        return message
    resolved_ids, resolved_names = identity
    embedded = message.get("toolCalls") or message.get("tool_calls") or []
    kept: list[dict[str, Any]] = []
    removed = False
    for entry in _normalize_tool_payload(embedded):
        if _tool_call_has_result_payload(entry):
            explicit_id = str(
                entry.get("id")
                or entry.get("toolCallId")
                or entry.get("tool_call_id")
                or entry.get("taskId")
                or ""
            ).strip()
            name = str(entry.get("name") or entry.get("toolName") or entry.get("tool_name") or "").strip()
            duplicated = (
                (explicit_id and explicit_id in resolved_ids)
                or (not explicit_id and bool(name) and name in resolved_names)
            )
            if duplicated:
                removed = True
                continue
        kept.append(entry)
    if not removed:
        return message
    stripped = dict(message)
    if kept:
        stripped["toolCalls"] = kept
    else:
        stripped.pop("toolCalls", None)
        stripped.pop("tool_calls", None)
    return stripped


def _reasoning_content_by_assistant_event(
    events: list[TurnJournalEvent],
    *,
    canonical_final_turn_ids: set[str],
) -> dict[str, str]:
    """Map assistant/tool-envelope event ids to the journaled reasoning preceding them.

    Thinking providers journal the model's reasoning as ``assistant_item_committed``
    events with ``kind == "reasoning"``. Those events are not model-visible, so the
    main replay loop never sees them; DeepSeek-class thinking endpoints nevertheless
    require a non-empty ``reasoning_content`` on every replayed assistant message
    ("The `reasoning_content` in the thinking mode must be passed back to the API"),
    including trailing plain-text/commentary outputs and final answers — not only
    the tool-call envelopes.

    Reasoning entries belong to the next assistant output of the same turn: events
    arrive in sequence order and thinking precedes its output. When the turn has a
    canonical final answer, the tool-call assistant envelope is projected from the
    ``EVENT_TOOL_RESULT``/CLI tool events instead of the skipped
    ``EVENT_ASSISTANT_MESSAGE``, so those events read the current turn segment's
    reasoning without consuming it (a new reasoning segment supersedes the
    unconsumed one). The same reasoning text can be journaled twice (UI capture +
    persist), so entries are deduped per turn by text. Reasoning is never
    fabricated: turns without reasoning entries yield no mapping.
    """

    reasoning_by_event: dict[str, str] = {}
    segment_by_turn: dict[str, str] = {}
    seen: set[tuple[str, str]] = set()

    def _consume(turn_id: str, event_id: str) -> None:
        text = segment_by_turn.pop(turn_id, "")
        if text:
            reasoning_by_event[event_id] = text

    def _read(turn_id: str, event_id: str) -> None:
        text = segment_by_turn.get(turn_id, "")
        if text:
            reasoning_by_event[event_id] = text

    for event in events:
        turn_id = str(event.turn_id or "").strip()
        if event.event_type == EVENT_ASSISTANT_ITEM_COMMITTED:
            payload = event.payload or {}
            kind = str(payload.get("kind") or "")
            if kind == "reasoning":
                text = str(payload.get("text") or "").strip()
                if text and (turn_id, text) not in seen:
                    seen.add((turn_id, text))
                    segment_by_turn[turn_id] = text
            elif kind == "assistant_message":
                _consume(turn_id, event.event_id)
        elif event.event_type == EVENT_ASSISTANT_MESSAGE:
            if turn_id not in canonical_final_turn_ids:
                # Without a canonical final answer this event projects the
                # tool-call assistant itself; with one, its projection is
                # skipped and the tool-result envelopes carry the reasoning.
                _consume(turn_id, event.event_id)
        elif event.event_type in {EVENT_TOOL_RESULT, EVENT_CLI_TASK_SENT, EVENT_CLI_TASK_RESULT}:
            _read(turn_id, event.event_id)
    return reasoning_by_event


def _attach_replay_reasoning_content(
    message: dict[str, Any],
    reasoning_text: str,
) -> dict[str, Any]:
    """Attach the journaled reasoning segment to a replayed assistant message.

    DeepSeek-class thinking endpoints require a non-empty ``reasoning_content``
    on *every* replayed assistant message, not only the ones carrying tool
    calls: a trailing plain-text assistant (commentary committed alongside a
    tool call) also 400s the next request when the field is missing. The
    projection therefore hands the consumed segment to whatever assistant
    output the journal attributes it to; non-assistant messages and turns
    without reasoning entries stay untouched.
    """

    if reasoning_text and str(message.get("role") or "").strip() == "assistant":
        message["reasoning_content"] = reasoning_text
    return message


def model_visible_messages_from_events(events: Iterable[TurnJournalEvent]) -> list[dict[str, Any]]:
    return _model_visible_messages_from_events(fold_active_events(events))


def _model_visible_messages_from_events(
    event_list: list[TurnJournalEvent],
    *,
    extra_resolved_tool_keys: set[str] | None = None,
) -> list[dict[str, Any]]:
    messages, _flushed_start = _visible_replay_stream(
        event_list, extra_resolved_tool_keys=extra_resolved_tool_keys
    )
    from .message_identity import dedupe_messages_by_identity

    return dedupe_messages_by_identity(messages)


def _visible_replay_stream(
    event_list: list[TurnJournalEvent],
    *,
    extra_resolved_tool_keys: set[str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Stream form of :func:`_model_visible_messages_from_events`.

    Returns the replayed messages (identity dedupe NOT applied) plus the
    offset where the open-turn partial flush begins, so resumable pipelines
    can tell streamed rows from end-flushed ones.
    """

    # A guide handed to the follow-up queue becomes a user message only
    # when that row starts. Its original event still anchors the UI.
    original_inputs: set[str] = set()
    queued_guides = {
        event.payload.get("steerId") for event in event_list
        if event.event_type == EVENT_TURN_STEER
        and event.payload.get("delivery") == "queue"
        and event.payload.get("disposition") in {"delivery_changed", "promoted"}
        and event.payload.get("steerId")
    }
    canonical_final_turn_ids = {
        event.turn_id
        for event in event_list
        if event.event_type == EVENT_ASSISTANT_ITEM_COMMITTED
        and str(event.payload.get("kind") or "") == "assistant_message"
        and str(event.payload.get("channel") or "") == "answer"
        and str(event.payload.get("phase") or "") == "final_answer"
        and str(event.payload.get("text") or "").strip()
    }
    reasoning_content_by_event = _reasoning_content_by_assistant_event(
        event_list,
        canonical_final_turn_ids=canonical_final_turn_ids,
    )
    messages: list[dict[str, Any]] = []
    latest_partial_by_turn: dict[str, dict[str, Any]] = {}
    final_turn_ids: set[str] = set()
    terminal_turn_ids: set[str] = set()
    assistant_message_index_by_turn: dict[str, int] = {}
    resolved_tool_keys = {
        key
        for event in event_list
        if event.visible_in_model and event.event_type in {EVENT_TOOL_RESULT, EVENT_CLI_TASK_RESULT}
        for key in [_event_tool_correlation_key(event)]
        if key
    }
    if extra_resolved_tool_keys:
        resolved_tool_keys = resolved_tool_keys | set(extra_resolved_tool_keys)

    for event in event_list:
        if not event.visible_in_model and event.event_type != EVENT_COMPRESSION_ATTEMPT:
            continue
        if (
            not event_has_model_projection(event)
            and event.event_type not in TERMINAL_EVENTS
            and event.event_type != EVENT_COMPRESSION_ATTEMPT
        ):
            continue
        turn_id = str(event.turn_id or "").strip()
        payload = dict(event.payload or {})
        if event.event_type == EVENT_ASSISTANT_MESSAGE and turn_id in canonical_final_turn_ids:
            continue
        if event.event_type == EVENT_USER_MESSAGE:
            content = str(payload.get("content") or "").strip()
            attachments = list(payload.get("attachments") or [])
            references = list(payload.get("references") or [])
            if content or attachments or references:
                payload_metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
                # A restart re-admits the same prompt to the scheduler. Keep
                # its journal identity, but never seed a second user request.
                if (payload_metadata.get("kind") == "hot_restart_resume"
                        and payload_metadata.get("recoveredTurnId") in original_inputs):
                    original_inputs.add(turn_id)
                    continue
                if payload_metadata.get("kind") not in {"user_guidance", "user_interrupt_guidance"}:
                    original_inputs.add(turn_id)
                if (payload_metadata.get("kind") in {"user_guidance", "user_interrupt_guidance"}
                        and payload_metadata.get("steerId") in queued_guides):
                    continue
                message_metadata = {
                    "kind": "journal_user_message",
                    "turnId": turn_id,
                    "eventId": event.event_id,
                }
                if payload_metadata:
                    message_metadata.update(payload_metadata)
                messages.append(
                    {
                        "role": "user",
                        "content": content,
                        "timestamp": event.timestamp,
                        "attachments": attachments,
                        "references": references,
                        "metadata": message_metadata,
                    }
                )
        elif event.event_type == EVENT_ASSISTANT_ITEM_COMMITTED:
            if (
                str(payload.get("kind") or "") == "assistant_message"
                and str(payload.get("channel") or "") == "answer"
                and str(payload.get("phase") or "") == "final_answer"
            ):
                content = str(payload.get("text") or "").strip()
                if content:
                    messages.append(
                        _attach_replay_reasoning_content(
                            {
                                "role": "assistant",
                                "content": content,
                                "timestamp": event.timestamp,
                                "metadata": {
                                    "kind": EVENT_ASSISTANT_ITEM_COMMITTED,
                                    "turnId": turn_id,
                                    "eventId": event.event_id,
                                    "invocationId": str(payload.get("invocationId") or ""),
                                    "itemId": str(payload.get("itemId") or ""),
                                    "revision": int(payload.get("revision") or 0),
                                },
                            },
                            reasoning_content_by_event.get(event.event_id, ""),
                        )
                    )
                    final_turn_ids.add(turn_id)
                    assistant_message_index_by_turn[turn_id] = len(messages) - 1
        elif event.event_type in {EVENT_ASSISTANT_PARTIAL, EVENT_ASSISTANT_DELTA_COMMITTED}:
            partial = _assistant_message_from_payload(
                payload,
                kind="journal_assistant_partial",
                turn_id=turn_id,
                event_id=event.event_id,
                timestamp=event.timestamp,
                interrupted=False,
            )
            if _message_has_visible_payload(partial):
                latest_partial_by_turn[turn_id] = partial
        elif event.event_type == EVENT_ASSISTANT_MESSAGE:
            message = _assistant_message_from_payload(
                payload,
                kind="journal_assistant_message",
                turn_id=turn_id,
                event_id=event.event_id,
                timestamp=event.timestamp,
                interrupted=str(event.status or "").strip().lower()
                in {"aborted", "cancelled", "canceled", "interrupted", "stopped", "stopped_by_user"},
            )
            if _message_has_visible_payload(message):
                messages.append(
                    _attach_replay_reasoning_content(
                        message,
                        reasoning_content_by_event.get(event.event_id, ""),
                    )
                )
                final_turn_ids.add(turn_id)
                assistant_message_index_by_turn[turn_id] = len(messages) - 1
        elif event.event_type in {EVENT_COMPACTION_CHECKPOINT, EVENT_COMPRESSION_ATTEMPT}:
            checkpoint_message = _checkpoint_message_from_event(event)
            if _message_has_visible_payload(checkpoint_message):
                messages.append(checkpoint_message)
        elif event.event_type == EVENT_TOOL_CALL_STARTED:
            if _event_tool_correlation_key(event) in resolved_tool_keys:
                continue
            tool_message = _tool_message_from_event(event)
            if _message_has_visible_payload(tool_message):
                messages.append(tool_message)
        elif event.event_type in {EVENT_TOOL_RESULT, EVENT_CLI_TASK_SENT, EVENT_CLI_TASK_RESULT}:
            tool_message = _tool_message_from_event(event)
            reasoning_text = reasoning_content_by_event.get(event.event_id, "")
            if _message_has_visible_payload(tool_message):
                messages.append(_attach_replay_reasoning_content(tool_message, reasoning_text))
            elif _event_has_correlated_tool_call(event):
                # An empty result that closes a real assistant tool_call must
                # not be dropped: the orphaned call trips the fail-closed
                # provider send invariant and permanently bricks the session.
                messages.append(
                    _attach_replay_reasoning_content(
                        _empty_tool_result_placeholder_message(event, tool_message),
                        reasoning_text,
                    )
                )
        elif event.event_type == EVENT_CLI_SESSION_LIFECYCLE:
            lifecycle_message = _lifecycle_message_from_event(event)
            if _message_has_visible_payload(lifecycle_message):
                messages.append(lifecycle_message)
        elif event.event_type == EVENT_SESSION_RECOVERY_RESUMED:
            recovery_message = _session_recovery_resumed_message_from_event(event)
            if _message_has_visible_payload(recovery_message):
                messages.append(recovery_message)
        elif event.event_type in TERMINAL_EVENTS:
            terminal_turn_ids.add(turn_id)
            usage = payload.get("llmUsage") or payload.get("llm_usage")
            assistant_index = assistant_message_index_by_turn.get(turn_id)
            if isinstance(usage, dict) and assistant_index is not None:
                assistant_message = dict(messages[assistant_index])
                assistant_metadata = dict(assistant_message.get("metadata") or {})
                assistant_metadata["llmUsage"] = dict(usage)
                assistant_message["metadata"] = assistant_metadata
                messages[assistant_index] = assistant_message
            if event.event_type == EVENT_TURN_INTERRUPTED:
                partial = latest_partial_by_turn.get(turn_id)
                if partial is not None and turn_id not in final_turn_ids:
                    partial = dict(partial)
                    metadata = dict(partial.get("metadata") or {})
                    metadata["interrupted"] = True
                    partial["metadata"] = metadata
                    messages.append(partial)
                messages.append(
                    {
                        "role": "system",
                        "content": str(payload.get("marker") or TURN_INTERRUPTED_MARKER),
                        "timestamp": event.timestamp,
                        "metadata": {
                            "kind": "turn_interrupted",
                            "turnId": turn_id,
                            "eventId": event.event_id,
                            "reason": str(payload.get("reason") or "").strip(),
                        },
                    }
                )

    flushed_start = len(messages)
    for turn_id, partial in latest_partial_by_turn.items():
        if turn_id and turn_id not in final_turn_ids and turn_id not in terminal_turn_ids:
            partial = dict(partial)
            metadata = dict(partial.get("metadata") or {})
            metadata["interrupted"] = True
            partial["metadata"] = metadata
            messages.append(partial)
            messages.append(
                {
                    "role": "system",
                    "content": TURN_INTERRUPTED_MARKER,
                    "timestamp": str(partial.get("timestamp") or ""),
                    "metadata": {
                        "kind": "turn_interrupted",
                        "turnId": turn_id,
                        "reason": "open_turn_replay",
                    },
                }
            )
    return messages, flushed_start


def replay_visible_messages(events: Iterable[TurnJournalEvent]) -> list[dict[str, Any]]:
    """Replay an event list without folding.

    Branch analysis needs to see the messages of every branch, not only the
    active path, so it replays the raw stream and pairs messages back to their
    event ids through ``metadata.eventId``.
    """

    return _model_visible_messages_from_events(list(events or []))


def model_messages_from_events(events: Iterable[TurnJournalEvent]) -> list[dict[str, Any]]:
    """Replay journal events into canonical LLM-facing messages.

    The legacy visible replay keeps UI-era ``toolCalls`` bundles. This model
    replay splits assistant tool calls from tool results so provider payloads
    have a single, protocol-valid source. The replay runs through
    :class:`ModelProjectionReplay`, the resumable form of this pipeline; a
    single full-window run is byte-identical to the historical one-pass
    implementation.
    """

    raw_events = list(events or [])
    event_list = fold_active_events(raw_events)
    return ModelProjectionReplay().feed_and_finish(event_list)


def _finalize_model_messages(
    messages: list[dict[str, Any]],
    *,
    event_by_id: dict[str, TurnJournalEvent],
    lifecycle_tool_identities: dict[str, tuple[set[str], set[str]]],
) -> list[dict[str, Any]]:
    """Terminal per-message pass: checkpoint conversion + lifecycle strip."""

    finalized: list[dict[str, Any]] = []
    for message in messages:
        metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
        if metadata.get("kind") == "context_compression_marker":
            checkpoint_message = _checkpoint_model_message_from_event(
                event_by_id.get(str(metadata.get("eventId") or ""))
            )
            if checkpoint_message:
                finalized.append(checkpoint_message)
            continue
        finalized.append(
            _message_without_lifecycle_projected_tool_results(
                message,
                lifecycle_tool_identities,
            )
        )
    return finalized


class _ProjectionResumeBail(Exception):
    """Incremental resume cannot prove byte equivalence; fall back to full."""


@dataclass
class _ProjectionCarry:
    """Committed (frozen) state of a :class:`ModelProjectionReplay`.

    Everything here is plain restorable data: the frozen output messages, the
    normalize-chain carry (whose chain id sets are undo-logged :class:`_LogSet`
    instances), three undo-logged id sets for the visible stage, and the set
    of turns already committed. ``fork`` copies everything so a resume window
    can fail without corrupting the committed state, and concurrent assemblers
    never share mutable state.
    """

    frozen_output: list[dict[str, Any]] = field(default_factory=list)
    normalize: ProviderNormalizeCarry = field(default_factory=ProviderNormalizeCarry)
    resolved_keys: Any = field(default_factory=_LogSet)
    open_call_keys: Any = field(default_factory=_LogSet)
    identity_keys: Any = field(default_factory=_LogSet)
    committed_turns: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        # Chain id sets must be undo-logged for precise commit rollback; the
        # standalone full path may keep plain sets, so normalize lazily.
        if not isinstance(self.normalize.chain_known_ids, _LogSet):
            self.normalize.chain_known_ids = _LogSet(self.normalize.chain_known_ids)
        if not isinstance(self.normalize.chain_used_ids, _LogSet):
            self.normalize.chain_used_ids = _LogSet(self.normalize.chain_used_ids)

    def fork(self) -> "_ProjectionCarry":
        return _ProjectionCarry(
            frozen_output=list(self.frozen_output),
            normalize=self.normalize.fork(),
            resolved_keys=(
                self.resolved_keys.snapshot()
                if isinstance(self.resolved_keys, _LogSet)
                else _LogSet(self.resolved_keys)
            ),
            open_call_keys=(
                self.open_call_keys.snapshot()
                if isinstance(self.open_call_keys, _LogSet)
                else _LogSet(self.open_call_keys)
            ),
            identity_keys=(
                self.identity_keys.snapshot()
                if isinstance(self.identity_keys, _LogSet)
                else _LogSet(self.identity_keys)
            ),
            committed_turns=set(self.committed_turns),
        )


def _visible_prescan_resolved_keys(events: list[TurnJournalEvent]) -> set[str]:
    """Correlation keys of resolved tool results (mirrors the replay pre-scan)."""

    return {
        key
        for event in events
        if event.visible_in_model and event.event_type in {EVENT_TOOL_RESULT, EVENT_CLI_TASK_RESULT}
        for key in [_event_tool_correlation_key(event)]
        if key
    }


def _leading_unanchored_run(messages: list[dict[str, Any]]) -> int:
    """Length of the leading plain assistant/tool run the head trim would drop."""

    start = 0
    while start < len(messages):
        message = messages[start]
        role = str(message.get("role") or "").strip().lower()
        if role not in {"assistant", "tool"}:
            break
        metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
        if str(metadata.get("kind") or "").strip() in _CONTEXT_SEED_ASSISTANT_KINDS:
            break
        start += 1
    return start


@dataclass
class _ChunkMark:
    """Per-chunk commit bookkeeping captured during a window run."""

    output_len: int
    normalize_snapshot: ProviderNormalizeCarry
    known_mark: int
    used_mark: int
    resolved_mark: int
    open_mark: int
    identity_mark: int
    turn: str
    start: int
    end: int
    sealed: bool
    retained: bool


def run_projection_window(
    base_carry: _ProjectionCarry,
    window: list[TurnJournalEvent],
) -> tuple[list[dict[str, Any]], _ProjectionCarry, list[TurnJournalEvent]]:
    """Run the model-projection pipeline over one append window.

    Pure function: ``base_carry`` is forked, never mutated; on success returns
    ``(full_output, new_carry, pending_events)`` where ``new_carry`` freezes
    everything up to the last provably-sealed turn boundary and
    ``pending_events`` are the events a future resume must re-derive. Raises
    :class:`_ProjectionResumeBail` whenever incremental continuation cannot be
    proven byte-equivalent — the caller then recomputes from scratch.
    """

    carry = base_carry.fork()
    window = list(window or [])
    frozen = carry.frozen_output

    # ---- chunking: maximal same-turn runs; flushed rows form a trailing
    # pseudo-chunk that is never eligible.
    chunks: list[dict[str, Any]] = []
    for index, event in enumerate(window):
        turn = str(event.turn_id or "").strip()
        if chunks and chunks[-1]["turn"] == turn:
            chunks[-1]["end"] = index + 1
        else:
            chunks.append({"turn": turn, "start": index, "end": index + 1})
    turn_chunk: dict[str, int] = {}
    degraded = False
    for chunk_index, chunk in enumerate(chunks):
        turn = chunk["turn"]
        if not turn:
            continue
        if turn in turn_chunk or turn in carry.committed_turns:
            degraded = True
        turn_chunk[turn] = chunk_index

    # ---- defensive: a turn spanning the commit boundary breaks the prefix
    # assumptions outright.
    if any(chunk["turn"] and chunk["turn"] in carry.committed_turns for chunk in chunks):
        raise _ProjectionResumeBail("window re-plays an already committed turn")

    # ---- defensive: an appended result resolving a committed open call would
    # retroactively remove a frozen message (the full replay pre-scans it).
    prescan_resolved = _visible_prescan_resolved_keys(window)
    if any(key in carry.open_call_keys for key in prescan_resolved):
        raise _ProjectionResumeBail("appended result resolves a committed open call")

    # ---- defensive: a committed rename pinned the tool-call id space; any
    # later tool traffic must recompute (the whole-list pass sees future ids).
    if carry.normalize.chain_renamed:
        raise _ProjectionResumeBail("committed rename pins the chain id space")

    # ---- visible stream (flush included at the tail).
    visible_messages, flushed_start = _visible_replay_stream(
        window, extra_resolved_tool_keys=set(carry.resolved_keys)
    )

    # Per-message chunk tags: streamed rows inherit their event's chunk in
    # order; flushed rows belong to open turns and never commit.
    message_tags: list[int] = []
    for index, message in enumerate(visible_messages):
        if index >= flushed_start:
            message_tags.append(-1)
            continue
        message_tags.append(turn_chunk.get(_message_turn_id(message), -1))

    # Emitted-but-unresolved calls of this window join the open-call set
    # (tagged by chunk) so a later resolution can bail instead of diverging.
    for chunk_index, chunk in enumerate(chunks):
        carry.resolved_keys.set_position(chunk_index)
        carry.open_call_keys.set_position(chunk_index)
        for event in window[chunk["start"]:chunk["end"]]:
            if event.visible_in_model and event.event_type == EVENT_TOOL_CALL_STARTED:
                key = _event_tool_correlation_key(event)
                if key and key not in prescan_resolved and key not in carry.resolved_keys:
                    carry.open_call_keys.add(key)

    # ---- identity dedupe with committed-prior collision defense.
    from .message_identity import dedupe_messages_by_identity_indexed, message_identity_key

    deduped: list[dict[str, Any]] = []
    deduped_tags: list[int] = []
    for source_index, message in dedupe_messages_by_identity_indexed(visible_messages):
        if isinstance(message, dict):
            key = message_identity_key(message)
            tag = message_tags[source_index]
            carry.identity_keys.set_position(max(0, tag))
            if key in carry.identity_keys:
                raise _ProjectionResumeBail("appended row collides with a committed identity")
            carry.identity_keys.add(key)
        deduped.append(message)
        deduped_tags.append(message_tags[source_index])

    # ---- stream-recovery omission (window turns; committed facts cannot
    # arrive incrementally — llm_resilience is an unsafe type).
    from .stream_recovery import turns_with_stream_recovery

    recovered = turns_with_stream_recovery(window)
    if recovered:
        from .stream_recovery import filter_stream_recovered_messages

        kept: list[dict[str, Any]] = []
        kept_tags: list[int] = []
        for message, tag in zip(deduped, deduped_tags):
            metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
            if str(metadata.get("turnId") or "").strip() in recovered:
                kind = str(metadata.get("kind") or "").strip()
                reason = str(metadata.get("reason") or "").strip()
                if kind == "journal_assistant_partial":
                    continue
                if kind == "turn_interrupted" and reason == "open_turn_replay":
                    continue
            kept.append(message)
            kept_tags.append(tag)
        deduped, deduped_tags = kept, kept_tags

    # ---- recoverable-status filter. The trailing provider-failure collapse
    # is exact here because commits only freeze up to a retained turn: the
    # full-replay walk stops at or before this window's start.
    frozen_exists = bool(frozen)
    if frozen_exists and _leading_unanchored_run(frozen) > 0:
        # A collapse anywhere also trims the *global* head; if the frozen head
        # is trimmable, only a full replay can apply it faithfully.
        probe_trimmed = _filter_recoverable_status_messages(list(deduped), trim_head=True)
        probe_raw = _filter_recoverable_status_messages(list(deduped), trim_head=False)
        if probe_trimmed != probe_raw:
            raise _ProjectionResumeBail("collapse would rewrite the frozen head")
        filtered, filtered_tags = _filter_recoverable_status_messages(
            list(deduped), trim_head=False, tags=deduped_tags
        )
    else:
        filtered, filtered_tags = _filter_recoverable_status_messages(
            list(deduped), trim_head=not frozen_exists, tags=deduped_tags
        )

    # ---- lifecycle finalize (window-local maps).
    event_by_id = {event.event_id: event for event in window if event.event_id}
    lifecycle_tool_identities = _lifecycle_resolved_tool_identities(window)
    finalized = _finalize_model_messages(
        filtered,
        event_by_id=event_by_id,
        lifecycle_tool_identities=lifecycle_tool_identities,
    )
    finalized_tags = list(filtered_tags)

    # ---- commit bookkeeping: streamed rows must carry valid, monotone chunk
    # tags and flushed rows must sit at the tail, otherwise provenance is
    # unreliable and the window degrades to one single normalize feed with no
    # commit.
    streamed_end = len(finalized_tags)
    while streamed_end > 0 and finalized_tags[streamed_end - 1] == -1:
        streamed_end -= 1
    tail_clean = all(tag == -1 for tag in finalized_tags[streamed_end:])
    monotone = (
        tail_clean
        and all(
            0 <= finalized_tags[i] < len(chunks) for i in range(streamed_end)
        )
        and all(
            finalized_tags[i] <= finalized_tags[i + 1] for i in range(streamed_end - 1)
        )
    )
    split_feeds = monotone and not degraded
    retained_flags = [False] * len(chunks)
    if split_feeds:
        for message, tag in zip(finalized, finalized_tags):
            if 0 <= tag < len(chunks) and _is_meaningful_non_user_message(message):
                retained_flags[tag] = True

    # ---- normalize: one stream normalizer, fed once per chunk so the undo-
    # logged id sets can be rolled back to a chunk mark at commit time.
    normalizer = ProviderChainNormalizer(carry.normalize)
    normalize_carry = normalizer.carry
    normalize_output: list[dict[str, Any]] = []
    marks: list[_ChunkMark] = []
    if split_feeds:
        cursor = 0
        for chunk_index in range(len(chunks)):
            scan = cursor
            while scan < len(finalized_tags) and finalized_tags[scan] < chunk_index:
                scan += 1
            span_start = scan
            while scan < len(finalized_tags) and finalized_tags[scan] == chunk_index:
                scan += 1
            span_end = scan
            cursor = span_end
            carry.resolved_keys.set_position(chunk_index)
            carry.open_call_keys.set_position(chunk_index)
            carry.identity_keys.set_position(chunk_index)
            normalize_carry.chain_known_ids.set_position(chunk_index)
            normalize_carry.chain_used_ids.set_position(chunk_index)
            normalize_output.extend(normalizer.feed(finalized[span_start:span_end]))
            chunk = chunks[chunk_index]
            sealed = any(
                event.event_type in TERMINAL_EVENTS
                for event in window[chunk["start"]:chunk["end"]]
            )
            marks.append(
                _ChunkMark(
                    output_len=len(normalize_output),
                    normalize_snapshot=normalize_carry.snapshot_light(),
                    known_mark=normalize_carry.chain_known_ids.mark(),
                    used_mark=normalize_carry.chain_used_ids.mark(),
                    resolved_mark=carry.resolved_keys.mark(),
                    open_mark=carry.open_call_keys.mark(),
                    identity_mark=carry.identity_keys.mark(),
                    turn=chunk["turn"],
                    start=chunk["start"],
                    end=chunk["end"],
                    sealed=sealed,
                    retained=retained_flags[chunk_index],
                )
            )
        # trailing flushed rows (tag -1, open-turn partials) ride the last feed.
        if cursor < len(finalized):
            normalize_output.extend(normalizer.feed(finalized[cursor:]))
    else:
        normalize_output.extend(normalizer.feed(finalized))

    output = [*frozen, *normalize_output]

    # ---- commit: last chunk with a fully sealed prefix and a retained tail
    # turn. Everything up to it becomes the new frozen state.
    eligible = -1
    all_sealed = True
    for chunk_index, mark in enumerate(marks):
        all_sealed = all_sealed and mark.sealed
        if not degraded and mark.turn and all_sealed and mark.retained:
            eligible = chunk_index
    if eligible >= 0:
        mark = marks[eligible]
        normalize_carry.chain_known_ids.rollback_to(mark.known_mark)
        normalize_carry.chain_used_ids.rollback_to(mark.used_mark)
        carry.resolved_keys.rollback_to(mark.resolved_mark)
        carry.open_call_keys.rollback_to(mark.open_mark)
        carry.identity_keys.rollback_to(mark.identity_mark)
        new_carry = _ProjectionCarry(
            frozen_output=[*frozen, *normalize_output[: mark.output_len]],
            normalize=mark.normalize_snapshot,
            resolved_keys=carry.resolved_keys,
            open_call_keys=carry.open_call_keys,
            identity_keys=carry.identity_keys,
            committed_turns=carry.committed_turns
            | {chunk["turn"] for chunk in chunks[: eligible + 1] if chunk["turn"]},
        )
        pending = window[mark.end:]
    else:
        new_carry = base_carry
        pending = window
    return output, new_carry, pending


class ModelProjectionReplay:
    """Resumable model projection over a folded, checkpoint-applied event list.

    ``feed`` queues appended events; ``finish`` replays the queued window from
    the committed carry and freezes every whole, retained, sealed turn it can
    prove — the returned message list is byte-identical to a single cold replay
    of the whole input (:func:`model_messages_from_events` routes through this
    class, so the two paths share one implementation). Resume safety is
    conservative: anything that cannot be proven byte-equivalent raises
    internally and the caller falls back to a fresh full replay.
    """

    def __init__(self, carry: _ProjectionCarry | None = None) -> None:
        self._carry = carry if carry is not None else _ProjectionCarry()
        self._pending: list[TurnJournalEvent] = []

    @property
    def carry(self) -> _ProjectionCarry:
        return self._carry

    @property
    def pending_events(self) -> list[TurnJournalEvent]:
        """Consumed-but-uncommitted events a stored resume must re-feed."""

        return self._pending

    def feed(self, events: Iterable[TurnJournalEvent]) -> None:
        self._pending.extend(events or [])

    def finish(self) -> list[dict[str, Any]]:
        """Replay the queued window; on a resume bail the caller must fall
        back to a fresh full replay (the bail is raised again here so no
        silently-divergent output can escape)."""

        window, self._pending = self._pending, []
        if not window:
            return list(self._carry.frozen_output)
        output, carry, pending = run_projection_window(self._carry, window)
        self._carry = carry
        self._pending = pending
        return output

    def feed_and_finish(self, events: Iterable[TurnJournalEvent]) -> list[dict[str, Any]]:
        self.feed(events)
        return self.finish()


def _filter_recoverable_status_messages(
    messages: Iterable[dict[str, Any]],
    *,
    trim_head: bool = True,
    tags: list[int] | None = None,
) -> list[dict[str, Any]] | tuple[list[dict[str, Any]], list[int]]:
    """Keep retry/error status UI out of the semantic model history.

    Provider failure recovery collapses only the trailing unresolved failure
    region (see ``_scoped_provider_failure_recovery_history``); healthy
    multi-turn/tool history before that region is preserved. ``trim_head``
    mirrors the head trim that fires together with a collapse; the resumable
    window runner disables it and guards the frozen head itself. ``tags``
    (parallel row provenance) is threaded through every pass in lockstep and
    makes the function return ``(messages, tags)``.
    """

    tagged = tags is not None
    if tagged:
        pairs: list[tuple[dict[str, Any], int]] = list(zip(messages, tags or []))
    else:
        pairs = [(message, 0) for message in list(messages or [])]

    first_pass: list[tuple[dict[str, Any], int]] = []
    meaningful_non_user_turn_ids: set[str] = set()
    provider_failure_turn_ids: set[str] = set()
    for raw, tag in pairs:
        if not isinstance(raw, dict):
            continue
        message = dict(raw)
        if _is_recoverable_status_message(message):
            turn_id = _message_turn_id(message)
            if turn_id:
                provider_failure_turn_ids.add(turn_id)
            continue
        first_pass.append((message, tag))
        if _is_meaningful_non_user_message(message):
            turn_id = _message_turn_id(message)
            if turn_id:
                meaningful_non_user_turn_ids.add(turn_id)

    second_pass: list[tuple[dict[str, Any], int]] = []
    for message, tag in first_pass:
        if _is_turn_interrupted_marker_message(message) and _message_turn_id(message) not in meaningful_non_user_turn_ids:
            continue
        second_pass.append((message, tag))

    retained_non_user_turn_ids = {
        _message_turn_id(message)
        for message, _tag in second_pass
        if _is_meaningful_non_user_message(message)
    }
    filtered_pairs = [
        (message, tag)
        for message, tag in second_pass
        if not (
            _is_continuation_only_user_message(message)
            and _message_turn_id(message) not in retained_non_user_turn_ids
        )
    ]
    filtered = [message for message, _tag in filtered_pairs]
    filtered_tags = [tag for _message, tag in filtered_pairs]
    scoped = _scoped_provider_failure_recovery_history(
        filtered,
        retained_turn_ids=retained_non_user_turn_ids,
        provider_failure_turn_ids=provider_failure_turn_ids,
        trim_head=trim_head,
    )
    if scoped is filtered:
        return (scoped, filtered_tags) if tagged else scoped
    # The collapse replaced a suffix with a seed drawn from the dropped region:
    # re-attach provenance by identity (the seed is one of the input rows).
    seed_ids = {id(message) for message in scoped}
    scoped_tags = [tag for message, tag in filtered_pairs if id(message) in seed_ids]
    if len(scoped_tags) != len(scoped):
        scoped_tags = filtered_tags[-len(scoped):] if scoped else []
    return (scoped, scoped_tags) if tagged else scoped


def _scoped_provider_failure_recovery_history(
    messages: list[dict[str, Any]],
    *,
    retained_turn_ids: set[str],
    provider_failure_turn_ids: set[str],
    trim_head: bool = True,
) -> list[dict[str, Any]]:
    """Collapse only the trailing unresolved provider-failure region.

    Legacy behavior collapsed the entire history to the last user message
    whenever any recoverable status message existed anywhere, which erased all
    tool/multi-turn context after an unrelated or old failure (full amnesia on
    "继续" after a restart). The original problem only requires the failed,
    still-unresolved tail to collapse: earlier resolved turns stay intact.

    The tail is the maximal suffix of messages whose turn produced no retained
    meaningful non-user content. It collapses to the original minimal recovery
    seed only when one of its turns actually carried a provider failure; an
    unattributed message (no ``turnId``) stops the walk conservatively.
    """

    if not provider_failure_turn_ids:
        return messages

    tail_start = len(messages)
    tail_turn_ids: set[str] = set()
    while tail_start > 0:
        message = messages[tail_start - 1]
        turn_id = _message_turn_id(message)
        if not turn_id or turn_id in retained_turn_ids:
            break
        tail_turn_ids.add(turn_id)
        tail_start -= 1

    if tail_start >= len(messages):
        return messages
    if not tail_turn_ids.intersection(provider_failure_turn_ids):
        return messages

    recovered = list(messages[:tail_start])
    recovered.extend(_minimal_provider_failure_recovery_history(messages[tail_start:]))
    if not trim_head:
        return recovered
    return _trim_leading_unanchored_assistant_messages(recovered)


def _minimal_provider_failure_recovery_history(messages: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    for message in reversed(list(messages or [])):
        if str(message.get("role") or "").strip().lower() != "user":
            continue
        if _is_continuation_only_user_message(message):
            continue
        if str(message.get("content") or "").strip():
            return [message]
    return []


# Context-seed assistant messages carry checkpoint/history context rather than
# dialogue turns; a recovery seed may open with them (the assembler promotes
# them to system role). Mirrors ``context_assembler._is_context_seed_assistant_message``.
_CONTEXT_SEED_ASSISTANT_KINDS = frozenset(
    {
        "compaction_checkpoint",
        "context_compression_attempt",
        "historical_orphan_tool_result",
        "historical_tool_context",
        "history_checkpoint_seed",
        "retrieved_history_seed",
        "context_compression_marker",
    }
)


def _trim_leading_unanchored_assistant_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the recovery seed anchored at a user/system turn boundary.

    Mirrors the original minimal-recovery intent that the provider payload must
    not open with a dangling plain assistant/tool message: drop only the
    leading run of plain assistant/tool messages before the first user/system
    or context-seed message.
    """

    start = 0
    while start < len(messages):
        message = messages[start]
        role = str(message.get("role") or "").strip().lower()
        if role not in {"assistant", "tool"}:
            break
        metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
        if str(metadata.get("kind") or "").strip() in _CONTEXT_SEED_ASSISTANT_KINDS:
            break
        start += 1
    return messages[start:]


def _message_turn_id(message: dict[str, Any]) -> str:
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    return str(metadata.get("turnId") or message.get("turnId") or "").strip()


def _message_metadata_kind(message: dict[str, Any]) -> str:
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    return str(metadata.get("kind") or "").strip()


def _is_recoverable_status_message(message: dict[str, Any]) -> bool:
    role = str(message.get("role") or "").strip().lower()
    if role != "assistant":
        return False
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    if metadata.get("providerFailure") is True:
        return True
    if str(metadata.get("kind") or "").strip() == "turn_error":
        return True
    if str(metadata.get("errorType") or "").strip().startswith("provider_"):
        return True
    content = str(message.get("content") or "")
    return any(
        marker in content
        for marker in (
            "模型连接正在重试",
            "模型服务上游暂时失败",
            "provider 上游服务不可用",
            "Upstream request failed",
            "server_error:",
        )
    )


def _is_turn_interrupted_marker_message(message: dict[str, Any]) -> bool:
    return _message_metadata_kind(message) == "turn_interrupted"


def _is_meaningful_non_user_message(message: dict[str, Any]) -> bool:
    role = str(message.get("role") or "").strip().lower()
    if role == "user":
        return False
    if _is_turn_interrupted_marker_message(message):
        return False
    if _is_recoverable_status_message(message):
        return False
    return _message_has_visible_payload(message)


def _is_continuation_only_user_message(message: dict[str, Any]) -> bool:
    if str(message.get("role") or "").strip().lower() != "user":
        return False
    content = str(message.get("content") or "").strip().lower()
    return content in {"继续", "继续。", "继续吧", "继续一下", "continue", "go on"}


def _assistant_message_from_payload(
    payload: dict[str, Any],
    *,
    kind: str,
    turn_id: str,
    event_id: str,
    interrupted: bool,
    timestamp: str = "",
) -> dict[str, Any]:
    message: dict[str, Any] = {
        "role": "assistant",
        "content": str(payload.get("content") or "").strip(),
        "metadata": {
            "kind": kind,
            "turnId": turn_id,
            "eventId": event_id,
            "interrupted": interrupted,
        },
    }
    if timestamp:
        message["timestamp"] = timestamp
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    if metadata:
        message["metadata"].update(metadata)
    usage = payload.get("llmUsage") or payload.get("llm_usage") or metadata.get("llmUsage") or metadata.get("llm_usage")
    if isinstance(usage, dict):
        message["metadata"]["llmUsage"] = dict(usage)
    mental_snapshot = (
        payload.get("mentalSnapshot")
        or payload.get("mental_snapshot")
        or metadata.get("mentalSnapshot")
        or metadata.get("mental_snapshot")
    )
    if isinstance(mental_snapshot, dict):
        message["mentalSnapshot"] = dict(mental_snapshot)
    thought = str(payload.get("thought") or "").strip()
    if thought:
        message["thought"] = thought
    tool_calls = _normalize_tool_payload(payload.get("toolCalls") or payload.get("tool_calls") or [])
    if tool_calls:
        message["toolCalls"] = tool_calls
    feedback_events = [dict(item) for item in list(payload.get("feedbackEvents") or payload.get("feedback_events") or []) if isinstance(item, dict)]
    if feedback_events:
        message["feedbackEvents"] = feedback_events
    return message


def _tool_message_from_event(event: TurnJournalEvent) -> dict[str, Any]:
    payload = dict(event.payload or {})
    tool_call = dict(payload.get("toolCall") or payload.get("tool_call") or payload)
    if event.event_type in {EVENT_CLI_TASK_SENT, EVENT_CLI_TASK_RESULT} and "name" not in tool_call:
        tool_call["name"] = "cli_agent_run_tool"
    name = str(tool_call.get("name") or tool_call.get("toolName") or tool_call.get("tool_name") or "").strip()
    if not name:
        return {}
    status = _tool_status_from_event(event, tool_call)
    normalized = {"name": name, "status": status or "running"}
    tool_call_id = _event_tool_call_id(event)
    if tool_call_id:
        normalized["id"] = tool_call_id
        normalized["toolCallId"] = tool_call_id
    for key in (
        "id",
        "tool_call_id",
        "toolCallId",
        "arguments",
        "args",
        "summary",
        "result",
        "resultPreview",
        "result_preview",
        "error",
        "durationMs",
        "duration_ms",
        "timeoutSeconds",
        "timeout_seconds",
        "resultSegments",
        "resultSource",
        "parserConfidence",
        "stdoutPreview",
        "stderrPreview",
        "terminalSessionId",
        "cliRunId",
        "cliSessionId",
        "taskId",
        "completionReason",
        "transportStatus",
        "transport_status",
        "semanticStatus",
        "semantic_status",
        "failureClass",
        "failure_class",
        "exitCode",
        "exit_code",
        "timedOut",
        "timed_out",
        "resultKind",
        "result_kind",
        "truncated",
        "originalLength",
        "original_length",
    ):
        if key in tool_call:
            normalized[key] = tool_call[key]
    if event.event_type == EVENT_TOOL_CALL_STARTED and "result" not in normalized and "error" not in normalized:
        normalized["result"] = "工具调用已开始，但该轮在返回结果前中断。"
        normalized["status"] = "interrupted"
    return {
        "role": "assistant",
        "content": "",
        "timestamp": event.timestamp,
        "toolCalls": [normalized],
        "metadata": {
            "kind": event.event_type,
            "turnId": event.turn_id,
            "eventId": event.event_id,
            "correlationId": str(event.correlation_id or "").strip(),
            "resultKey": str(event.correlation_id or "").strip() if event.event_type == EVENT_CLI_TASK_RESULT else "",
        },
    }


def _tool_status_from_event(event: TurnJournalEvent, tool_call: dict[str, Any]) -> str:
    event_status = str(event.status or "").strip().lower()
    tool_status = str(tool_call.get("status") or "").strip().lower()
    if event.event_type not in {EVENT_TOOL_RESULT, EVENT_CLI_TASK_RESULT}:
        return event_status or tool_status or "running"
    semantic_status = str(tool_call.get("semanticStatus") or tool_call.get("semantic_status") or "").strip().lower()
    transport_status = str(tool_call.get("transportStatus") or tool_call.get("transport_status") or "").strip().lower()
    for candidate in (semantic_status, tool_status, event_status):
        normalized = _normalize_terminal_tool_status(candidate)
        if normalized in {"failed", "timeout", "blocked", "cancelled", "no_result", "interrupted"}:
            return normalized
    timed_out = tool_call.get("timedOut", tool_call.get("timed_out"))
    semantic_succeeded = _normalize_terminal_tool_status(semantic_status) == "done"
    if (
        not semantic_succeeded
        and (timed_out is True or str(timed_out).strip().lower() in {"1", "true", "yes", "y", "on"})
    ):
        return "timeout"
    for candidate in (semantic_status, tool_status, event_status):
        normalized = _normalize_terminal_tool_status(candidate)
        if normalized:
            return normalized
    if transport_status == "returned" and _tool_call_has_result_payload(tool_call):
        return "done"
    if event_status or tool_status:
        return event_status or tool_status
    return "done" if _tool_call_has_result_payload(tool_call) else "running"


def _normalize_terminal_tool_status(status: str) -> str:
    normalized = str(status or "").strip().lower()
    if normalized == "canceled":
        return "cancelled"
    if normalized in {"done", "success", "succeeded", "completed", "finished", "ready", "degraded", "observed"}:
        return "done"
    if normalized in {"failed", "failure", "error"}:
        return "failed"
    if normalized in {"timeout", "timed_out"}:
        return "timeout"
    if normalized in {"blocked", "cancelled", "no_result", "interrupted"}:
        return normalized
    return ""


def _tool_call_has_result_payload(tool_call: dict[str, Any]) -> bool:
    for key in ("summary", "result", "resultPreview", "result_preview", "error"):
        value = tool_call.get(key)
        if value is not None and str(value).strip():
            return True
    return False


def _checkpoint_message_from_event(event: TurnJournalEvent) -> dict[str, Any]:
    payload = dict(event.payload or {})
    metadata = _context_compression_marker_metadata(event, payload)
    if not metadata:
        return {}
    return {
        "role": "assistant",
        "content": "",
        "timestamp": event.timestamp,
        "metadata": metadata,
    }


def _context_compression_marker_metadata(
    event: TurnJournalEvent,
    payload: dict[str, Any],
) -> dict[str, Any]:
    summary = str(payload.get("summary") or payload.get("content") or "").strip()
    summary_written = bool(payload.get("summaryWritten", bool(summary)))
    effective = bool(payload.get("effective", True))
    raw_status = str(payload.get("markerStatus") or event.status or "").strip()
    if raw_status in {"skipped_low_savings", "failed_preserved"}:
        status = raw_status
    elif effective and summary_written:
        status = "applied"
    else:
        status = "skipped_low_savings"
    title_by_status = {
        "applied": "上下文已压缩",
        "skipped_low_savings": "压缩未应用 · 收益不足",
        "failed_preserved": "压缩失败 · 已保留原上下文",
    }
    title = title_by_status.get(status, "压缩未应用 · 收益不足")
    before_tokens = _safe_int(payload.get("beforeTokens"))
    after_tokens = _safe_int(payload.get("afterTokens"))
    saved_tokens = _safe_int(payload.get("savedTokens"))
    if saved_tokens <= 0 and before_tokens > after_tokens:
        saved_tokens = before_tokens - after_tokens
    trigger_source = str(payload.get("triggerSource") or "").strip()
    level = str(payload.get("level") or "").strip()
    detail_parts = [
        level,
        f"节省 {saved_tokens:,} tokens" if saved_tokens > 0 else "",
        _context_compression_trigger_label(trigger_source),
    ]
    metadata = {
        "kind": "context_compression_marker",
        "turnId": event.turn_id,
        "eventId": event.event_id,
        "status": status,
        "title": title,
        "detail": " · ".join(part for part in detail_parts if part),
        "level": level,
        "triggerSource": trigger_source,
        "beforeTokens": before_tokens,
        "afterTokens": after_tokens,
        "savedTokens": max(0, saved_tokens),
        "effectivenessRatio": _safe_float(payload.get("effectivenessRatio")),
        "effectivenessThreshold": _safe_float(payload.get("effectivenessThreshold")),
        "summaryHash": str(payload.get("summaryHash") or "").strip(),
        "summaryAvailable": bool(summary),
        "summaryPreview": summary[:1200],
        "schema": "context_compression_marker.v1",
    }
    if "sourceMessageCount" in payload:
        metadata["sourceMessageCount"] = _safe_int(payload.get("sourceMessageCount"))
    if "coveredEventSeqStart" in payload:
        metadata["coveredEventSeqStart"] = _safe_int(payload.get("coveredEventSeqStart"))
    if "coveredEventSeqEnd" in payload:
        metadata["coveredEventSeqEnd"] = _safe_int(payload.get("coveredEventSeqEnd"))
    error_type = str(payload.get("errorType") or "").strip()
    if error_type:
        metadata["errorType"] = error_type
    return metadata

def _checkpoint_model_message_from_event(event: TurnJournalEvent | None) -> dict[str, Any]:
    if event is None:
        return {}
    payload = dict(event.payload or {})
    summary = str(payload.get("summary") or payload.get("content") or "").strip()
    if not summary:
        return {}
    return {
        "role": "assistant",
        "content": summary,
        "timestamp": event.timestamp,
        "metadata": {
            "kind": EVENT_COMPACTION_CHECKPOINT,
            "turnId": event.turn_id,
            "eventId": event.event_id,
        },
    }


def _context_compression_trigger_label(value: str) -> str:
    normalized = str(value or "").strip().lower()
    labels = {
        "automatic_threshold": "自动阈值",
        "auto": "自动阈值",
        "tool_request": "工具请求",
        "provider_context_length": "上下文长度恢复",
        "context_length_error": "上下文长度恢复",
    }
    return labels.get(normalized, normalized)


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _safe_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _lifecycle_message_from_event(event: TurnJournalEvent) -> dict[str, Any]:
    payload = dict(event.payload or {})
    lifecycle = dict(payload.get("lifecycle") or payload)
    event_name = str(lifecycle.get("event") or lifecycle.get("status") or event.status or "").strip().lower()
    if event_name not in {"closed", "failed", "timeout", "resumed", "linked", "session_linked"}:
        return {}
    label = str(lifecycle.get("label") or lifecycle.get("adapterId") or "CLI Agent").strip()
    if event_name in {"linked", "session_linked"}:
        content = f"{label} 已连接 CLI 会话。"
    elif event_name == "resumed":
        content = f"{label} 已恢复 CLI 会话。"
    elif event_name == "timeout":
        content = f"{label} CLI 会话已超时。"
    elif event_name == "failed":
        content = f"{label} CLI 会话失败。"
    else:
        content = f"{label} 已关闭。"
    return {
        "role": "assistant",
        "content": content,
        "timestamp": event.timestamp,
        "metadata": {
            "kind": EVENT_CLI_SESSION_LIFECYCLE,
            "turnId": event.turn_id,
            "eventId": event.event_id,
            "event": event_name,
            "lifecycleKey": str(lifecycle.get("lifecycleKey") or "").strip(),
            "terminalSessionId": str(lifecycle.get("terminalSessionId") or "").strip(),
            "cliRunId": str(lifecycle.get("cliRunId") or "").strip(),
            "adapterId": str(lifecycle.get("adapterId") or "").strip(),
            "cwd": str(lifecycle.get("cwd") or "").strip(),
            "mode": str(lifecycle.get("mode") or "").strip(),
        },
    }


def _session_recovery_resumed_message_from_event(event: TurnJournalEvent) -> dict[str, Any]:
    """Project a startup-recovery status line into a visible assistant message.

    Mirrors ``_lifecycle_message_from_event``: the journal payload is the
    authority, the projection only reshapes it. Downstream message
    normalization derives ``turnItems`` from the content, so the row survives
    the timeline's ``hasVisibleTurnData`` filter exactly like other assistant
    messages.
    """

    payload = dict(event.payload or {})
    recovery = dict(payload.get("recovery") or payload)
    content = str(recovery.get("content") or "").strip()
    if not content:
        return {}
    metadata: dict[str, Any] = {
        "kind": EVENT_SESSION_RECOVERY_RESUMED,
        "turnId": event.turn_id,
        "eventId": event.event_id,
    }
    for key in ("attempt", "turnLabel", "recoveredTurnId", "resumedTurnId"):
        value = recovery.get(key)
        if value is None:
            continue
        if key == "attempt":
            try:
                metadata[key] = max(0, int(value))
            except (TypeError, ValueError):
                continue
        else:
            metadata[key] = str(value).strip()
    return {
        "role": "assistant",
        "content": content,
        "timestamp": event.timestamp,
        "metadata": metadata,
    }


def _event_tool_call_id(event: TurnJournalEvent) -> str:
    if event.tool_call_id:
        return event.tool_call_id
    payload = dict(event.payload or {})
    tool_call = dict(payload.get("toolCall") or payload.get("tool_call") or payload)
    return str(
        tool_call.get("id")
        or tool_call.get("toolCallId")
        or tool_call.get("tool_call_id")
        or tool_call.get("taskId")
        or ""
    ).strip()


def _event_has_correlated_tool_call(event: TurnJournalEvent) -> bool:
    """Whether an empty tool event can still be tied to a real tool_call."""

    if str(event.correlation_id or "").strip():
        return True
    return bool(_event_tool_call_id(event))


def _empty_tool_result_placeholder_message(
    event: TurnJournalEvent,
    tool_message: dict[str, Any],
) -> dict[str, Any]:
    """Keep an empty tool result with explicit placeholder text.

    ``_message_has_visible_payload`` semantics are untouched: only events that
    carry a tool correlation (and therefore close a real assistant tool_call)
    are rescued here; truly un-linkable empty events stay dropped.
    """

    if tool_message:
        message = dict(tool_message)
        message["content"] = str(EMPTY_TOOL_RESULT_PLACEHOLDER_TEXT)
        metadata = dict(message.get("metadata") or {})
        metadata["emptyToolResultPlaceholder"] = True
        message["metadata"] = metadata
        return message
    return {
        "role": "assistant",
        "content": str(EMPTY_TOOL_RESULT_PLACEHOLDER_TEXT),
        "timestamp": event.timestamp,
        "metadata": {
            "kind": event.event_type,
            "turnId": str(event.turn_id or "").strip(),
            "eventId": event.event_id,
            "correlationId": str(event.correlation_id or "").strip(),
            "emptyToolResultPlaceholder": True,
        },
    }


def _event_tool_correlation_key(event: TurnJournalEvent) -> str:
    tool_call_id = _event_tool_call_id(event)
    if tool_call_id:
        return f"id:{tool_call_id}"
    payload = dict(event.payload or {})
    tool_call = dict(payload.get("toolCall") or payload.get("tool_call") or payload)
    name = str(tool_call.get("name") or tool_call.get("toolName") or tool_call.get("tool_name") or "").strip()
    if not name:
        return ""
    return f"turn:{event.turn_id}:{name}"


def _normalize_tool_payload(value: Any) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in list(value or []):
        if isinstance(item, dict):
            normalized.append(dict(item))
    return normalized


def _message_has_visible_payload(message: dict[str, Any]) -> bool:
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    if metadata.get("kind") == "context_compression_marker":
        return True
    return bool(
        str(message.get("content") or "").strip()
        or str(message.get("thought") or "").strip()
        or list(message.get("toolCalls") or message.get("tool_calls") or [])
    )


def _dedupe_adjacent_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    previous_key = None
    for message in messages:
        metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
        key = (
            str(message.get("role") or ""),
            str(message.get("content") or ""),
            str(metadata.get("kind") or ""),
            str(metadata.get("turnId") or ""),
            json.dumps(message.get("toolCalls") or message.get("tool_calls") or [], ensure_ascii=False, sort_keys=True),
        )
        if key == previous_key:
            continue
        deduped.append(message)
        previous_key = key
    return deduped


@contextmanager
def _journal_thread_lock(path: Path):
    key = _sequence_cache_key(path)
    with _JOURNAL_THREAD_LOCKS_GUARD:
        entry = _JOURNAL_THREAD_LOCKS.get(key)
        if entry is None:
            entry = _ThreadLockEntry(lock=threading.RLock())
            _JOURNAL_THREAD_LOCKS[key] = entry
        entry.users += 1
    try:
        with entry.lock:
            yield
    finally:
        with _JOURNAL_THREAD_LOCKS_GUARD:
            entry.users -= 1
            if entry.users == 0 and _JOURNAL_THREAD_LOCKS.get(key) is entry:
                _JOURNAL_THREAD_LOCKS.pop(key, None)


@contextmanager
def _journal_file_lock(path: Path, *, timeout: float = _JOURNAL_LOCK_TIMEOUT_SECONDS):
    """Serialize one journal's read-modify-write cycle across processes.

    Thin wrapper over the shared file-lock helper: same ``<name>.lock``
    sidecar convention, same seed-byte-inside-the-lock discipline, and the
    journal's patient timeout (bounded, but well above the append critical
    section). Threads are serialized separately by :func:`_journal_thread_lock`,
    which read paths also take, so readers never need the OS lock.
    """

    with locked_sidecar(path, timeout=timeout):
        yield


def _fsync_directory(path: Path) -> None:
    """Persist directory entry changes where the platform supports it."""

    if os.name == "nt":
        return
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _next_sequence(path: Path) -> int:
    return _latest_sequence(path) + 1


def latest_turn_sequence(project_root: Path, session_id: str, *, strict: bool = False) -> int:
    """Read the latest sequence. Strict callers require a fresh, readable tail."""
    path = turn_journal_path(project_root, session_id)
    if strict:
        try:
            path.stat()
        except FileNotFoundError:
            return _read_sequence_watermark(path, strict=True)
        with _journal_thread_lock(path), _journal_file_lock(path):
            return max(_latest_sequence_from_tail(path, strict=True), _read_sequence_watermark(path, strict=True))
    if not path.exists():
        _forget_sequence(path)
        return _read_sequence_watermark(path)
    # Stat fast path: the submit acceptance chain probes the latest sequence
    # several times per submission, and every probe used to queue on the
    # journal thread lock plus the cross-process sidecar file lock just to
    # confirm an unchanged file. When the cached (journal, watermark)
    # signature still matches the on-disk stat, the locked
    # :func:`_latest_sequence` below would return exactly this cached value,
    # so return it without touching either lock. Any foreign append or
    # rewrite moves the stat signature, misses the fast path, and falls
    # through to the locked authoritative read; the write path keeps the
    # cache fresh through ``_remember_sequence`` / ``_forget_sequence``.
    key = _sequence_cache_key(path)
    mtime_ns, size = _sequence_file_signature(path)
    watermark_mtime_ns, watermark_size = _sequence_file_signature(_sequence_watermark_path(path))
    with _SEQUENCE_CACHE_LOCK:
        cached = _SEQUENCE_CACHE.get(key)
    if (
        cached is not None
        and cached[1] == mtime_ns
        and cached[2] == size
        and cached[3] == watermark_mtime_ns
        and cached[4] == watermark_size
    ):
        return cached[0]
    with _journal_thread_lock(path):
        with _journal_file_lock(path):
            return _latest_sequence(path)


def _sequence_watermark_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.watermark")


def _read_sequence_watermark(path: Path, *, strict: bool = False) -> int:
    try:
        raw = _sequence_watermark_path(path).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return 0
    except OSError:
        if strict:
            raise
        return 0
    try:
        return max(0, int(raw))
    except ValueError:
        if strict:
            raise
        return 0


def _write_sequence_watermark(path: Path, sequence: int, *, force_touch: bool = False) -> None:
    """Persist the highest issued sequence so a rewrite never reissues cursors.

    Sequence values are logical cursors clients and SSE payloads already
    consumed, not physical line indexes. Truncating events may drop the highest
    sequence, but the next append must stay above every published value; this
    watermark is what keeps ``ledgerSeq`` monotonic across edit-resubmit
    truncation and group-room transcript cleanup.

    Rewrite callers pass ``force_touch=True`` so the file is rewritten even
    when the value would not increase. The watermark's (mtime, size) signature
    doubles as the cross-process rewrite epoch for journal caches: a silent
    no-op would leave another process's events-prefix cache believing the
    file is still append-only after a rewrite trimmed and re-extended it.
    """

    normalized = max(0, int(sequence or 0))
    if normalized <= 0:
        return
    if not force_touch and _read_sequence_watermark(path) >= normalized:
        return
    target = _sequence_watermark_path(path)
    _ensure_journal_parent(target)
    # Windows MAX_PATH: a journal directory can already sit close to 260
    # characters, and a 32-hex temp suffix pushed this write over the limit,
    # so the watermark silently never landed. Keep the suffix short and fall
    # back to a direct write: the value is a monotone integer, so the worst
    # case is one lost update that the next write re-establishes.
    tmp_path = target.with_name(f"{target.name}.{uuid4().hex[:8]}.tmp")
    try:
        with tmp_path.open("x", encoding="utf-8") as handle:
            handle.write(f"{normalized}\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        _fsync_directory(target.parent)
    except OSError:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        # Even the shortened temp name can lose to a path-length limit on a
        # deeply nested workspace; write the target directly so the sequence
        # watermark is never dropped silently.
        try:
            with target.open("w", encoding="utf-8") as handle:
                handle.write(f"{normalized}\n")
                handle.flush()
                os.fsync(handle.fileno())
        except OSError:
            pass


def _latest_sequence(path: Path) -> int:
    if not path.exists():
        _forget_sequence(path)
        return _read_sequence_watermark(path)
    key = _sequence_cache_key(path)
    mtime_ns, size = _sequence_file_signature(path)
    watermark_mtime_ns, watermark_size = _sequence_file_signature(_sequence_watermark_path(path))
    with _SEQUENCE_CACHE_LOCK:
        cached = _SEQUENCE_CACHE.get(key)
    if (
        cached is not None
        and cached[1] == mtime_ns
        and cached[2] == size
        and cached[3] == watermark_mtime_ns
        and cached[4] == watermark_size
    ):
        return cached[0]
    last_sequence = _latest_sequence_from_tail(path)
    if last_sequence <= 0:
        last_sequence = _latest_sequence_from_scan(path)
    last_sequence = max(last_sequence, _read_sequence_watermark(path))
    with _SEQUENCE_CACHE_LOCK:
        _SEQUENCE_CACHE[key] = (last_sequence, mtime_ns, size, watermark_mtime_ns, watermark_size)
    return last_sequence


def _latest_sequence_from_tail(path: Path, *, strict: bool = False) -> int:
    chunk_size = 8192
    buffer = b""
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            position = handle.tell()
            while position > 0:
                read_size = min(chunk_size, position)
                position -= read_size
                handle.seek(position)
                buffer = handle.read(read_size) + buffer
                lines = buffer.splitlines()
                if not lines:
                    continue
                candidates = lines if position == 0 else lines[1:]
                for raw_line in reversed(candidates):
                    raw = raw_line.strip()
                    if not raw:
                        continue
                    try:
                        parsed = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        if strict:
                            raise
                        continue
                    sequence = _coerce_positive_int(parsed.get("sequence"), 0) if isinstance(parsed, dict) else 0
                    if sequence > 0:
                        return sequence
                    if strict:
                        raise ValueError("Journal tail does not contain a valid sequence.")
    except OSError:
        if strict:
            raise
        return 0
    return 0


def _latest_sequence_from_scan(path: Path) -> int:
    last_sequence = 0
    try:
        with path.open(encoding="utf-8") as handle:
            lines = handle
            for line in lines:
                try:
                    raw = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(raw, dict):
                    last_sequence = max(last_sequence, _coerce_positive_int(raw.get("sequence"), 0))
    except OSError:
        return 0
    return last_sequence


def _remember_sequence(path: Path, sequence: int) -> None:
    mtime_ns, size = _sequence_file_signature(path)
    watermark_mtime_ns, watermark_size = _sequence_file_signature(_sequence_watermark_path(path))
    with _SEQUENCE_CACHE_LOCK:
        _SEQUENCE_CACHE[_sequence_cache_key(path)] = (
            max(0, int(sequence or 0)),
            mtime_ns,
            size,
            watermark_mtime_ns,
            watermark_size,
        )


def _forget_sequence(path: Path) -> None:
    """Drop sequence and terminal-set caches after rewrite/unlink/missing path."""

    with _SEQUENCE_CACHE_LOCK:
        _SEQUENCE_CACHE.pop(_sequence_cache_key(path), None)
    _forget_terminal_cache(path)


def _sequence_file_signature(path: Path) -> tuple[int, int]:
    try:
        stat = path.stat()
    except OSError:
        return (-1, -1)
    return (int(stat.st_mtime_ns), int(stat.st_size))


# Per-process resolve cache: journal paths repeat per session per request and
# Path.resolve() is a slow syscall on Windows. Keys are immutable strings and
# the resolved identity of a given path string is stable for the process
# lifetime, so a plain dict needs no lock (CPython get/set are atomic) and no
# invalidation. Only successful resolves are cached — an OSError fallback keeps
# retrying so a transient resolve failure never freezes a non-resolved key.
_SEQUENCE_RESOLVED_PATH_CACHE: dict[str, str] = {}


def _sequence_cache_key(path: Path) -> str:
    raw = str(path)
    cached = _SEQUENCE_RESOLVED_PATH_CACHE.get(raw)
    if cached is not None:
        return cached
    try:
        resolved = str(path.resolve())
    except OSError:
        return raw
    _SEQUENCE_RESOLVED_PATH_CACHE[raw] = resolved
    return resolved


def _safe_session_workspace_token(session_id: str) -> str:
    raw = str(session_id or "").strip()
    token = _SAFE_SESSION_CHARS.sub("-", raw).strip("._-") or "session"
    if token != raw or len(token) > 96:
        digest = _short_hash(raw)[:10]
        token = f"{token[:84].rstrip('._-') or 'session'}-{digest}"
    return token


def _safe_event_token(value: str) -> str:
    token = _SAFE_SESSION_CHARS.sub("-", str(value or "").strip()).strip("._-")
    return token[:48] or "turn"


def _short_hash(value: str) -> str:
    import hashlib

    return hashlib.sha256(str(value or "").encode("utf-8", errors="replace")).hexdigest()


def _coerce_positive_int(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number >= 0 else default


def _coerce_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    return default


def _now_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


__all__ = [
    "EVENT_ASSISTANT_MESSAGE",
    "EVENT_ASSISTANT_DELTA_COMMITTED",
    "EVENT_ASSISTANT_ITEM_COMMITTED",
    "EVENT_ASSISTANT_PARTIAL",
    "AUDIT_ONLY_EVENT_TYPES",
    "EVENT_BRANCH_REBASE",
    "EVENT_CLI_SESSION_LIFECYCLE",
    "EVENT_CLI_TASK_SENT",
    "EVENT_CLI_TASK_RESULT",
    "EVENT_SESSION_RECOVERY_RESUMED",
    "EVENT_COMPACTION_CHECKPOINT",
    "EVENT_COMPRESSION_ATTEMPT",
    "MODEL_VISIBLE_EVENT_TYPES",
    "EVENT_TOOL_CALL_STARTED",
    "EVENT_TOOL_RESULT",
    "EVENT_TOOL_RESULT_PROJECTION_LOCK",
    "VOLATILE_MODEL_EVENT_TYPES",
    "EVENT_TURN_COMPLETED",
    "EVENT_TURN_CONTEXT",
    "EVENT_TURN_FAILED",
    "EVENT_TURN_INTERRUPTED",
    "EVENT_TURN_STARTED",
    "EVENT_TURN_STEER",
    "EVENT_USER_MESSAGE",
    "TURN_INTERRUPTED_MARKER",
    "TurnJournalEvent",
    "JournalEventTree",
    "append_interrupted_if_open",
    "append_canonical_turn_outcome",
    "append_turn_event",
    "append_turn_events",
    "build_journal_event_tree",
    "event_has_model_projection",
    "event_projection_category",
    "fold_active_events",
    "latest_turn_sequence",
    "latest_open_turn_id",
    "load_latest_turn_events_for_preview",
    "load_turn_events",
    "replay_visible_messages",
    "rewrite_turn_events",
    "model_visible_messages_from_events",
    "model_messages_from_events",
    "read_model_invocation_receipt_from_events",
    "read_model_invocation_receipts_from_events",
    "session_turn_items_from_events",
    "turn_journal_path",
]
