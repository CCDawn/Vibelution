"""Bootstrap session rotation and handoff archive for the personal assistant.

First-version scope:
- Rotates ONLY during assistant host bootstrap, before process identity
  (``_SESSION_ID`` / ``_AGENT_ID``) is frozen.
- Never runs during offline migration (read-only) or when the direct session
  is busy (active turn, work run, open/continuable journal turn, queued turn,
  or pending tool approval).
- Never modifies ordinary Agent session core or deletes old sessions. Old
  sessions are sealed read-only and hidden from the main list while remaining
  queryable by session ID.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.chat.turn_journal import (
    EVENT_COMPACTION_CHECKPOINT,
    EVENT_TURN_INTERRUPTED,
    EVENT_TURN_STARTED,
    EVENT_USER_MESSAGE,
    TERMINAL_EVENTS,
    turn_journal_path,
    turn_journal_workspace_root,
)
from core.chat.turn_journal_hint import hint_matches_journal, read_journal_hint
from core.external_agent.contracts import TASK_TERMINAL_STATUSES
from core.infrastructure import developer_sandbox
from core.infrastructure.atomic_io import atomic_write_json, atomic_write_text

logger = logging.getLogger(__name__)

ROTATION_ENABLED_ENV = "VIBELUTION_ASSISTANT_SESSION_ROTATION"
_DISABLED_ENV_VALUES = frozenset({"0", "false", "no", "off"})

DEFAULT_MAX_COMPRESSIONS_PER_SESSION = 20
DEFAULT_COMPRESSION_HEADROOM = 3
DEFAULT_LEDGER_BYTES_THRESHOLD = 20 * 1024 * 1024  # 20 MiB
DEFAULT_SESSION_AGE_DAYS_THRESHOLD = 14.0
DEFAULT_INACTIVITY_DAYS_THRESHOLD: float | None = None

# Bounded reads keep bootstrap O(1) even on multi-tens-of-MB ledgers.
DEFAULT_JOURNAL_HEAD_READ_BYTES = 8 * 1024
DEFAULT_JOURNAL_TAIL_READ_BYTES = 4 * 1024 * 1024  # 4 MiB
DEFAULT_NEW_SESSION_INSPECT_BYTES = 512 * 1024  # 512 KiB

HANDOFF_PLUGIN_ID = "personal-assistant-session-handoff"
HANDOFF_FILENAME = "handoff.json"
HANDOFF_SCHEMA_VERSION = 1
HANDOFF_MAX_BYTES = 2048
DEFAULT_HANDOFF_INJECT_TURNS = 6
MAX_PREVIOUS_DIRECT_SESSION_IDS = 20
ROTATION_ARCHIVE_SOURCE = "assistant_session_rotation"

_AGENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_BUSY_PHASES = frozenset({"queued", "running", "stopping", "paused"})
_SETTLED_APPROVAL_STATUSES = frozenset({
    "accepted",
    "accepted_for_session",
    "accepted_for_session_tool",
    "accepted_with_action_window",
    "accepted_always",
    "declined",
    "cancelled",
    "expired",
})
_CONTINUABLE_INTERRUPT_REASONS = frozenset({"process_restarted"})
_TERMINAL_EVENT_TYPES = frozenset(TERMINAL_EVENTS)


@dataclass(frozen=True)
class RotationThresholds:
    """Configurable thresholds for personal-assistant bootstrap session rotation."""

    max_compressions_per_session: int = DEFAULT_MAX_COMPRESSIONS_PER_SESSION
    compression_headroom: int = DEFAULT_COMPRESSION_HEADROOM
    ledger_bytes_threshold: int = DEFAULT_LEDGER_BYTES_THRESHOLD
    session_age_days_threshold: float = DEFAULT_SESSION_AGE_DAYS_THRESHOLD
    inactivity_days_threshold: float | None = DEFAULT_INACTIVITY_DAYS_THRESHOLD

    @property
    def compression_count_trigger(self) -> int | None:
        if self.max_compressions_per_session <= 0:
            return None
        return max(1, int(self.max_compressions_per_session) - max(0, int(self.compression_headroom)))

    def to_dict(self) -> dict[str, Any]:
        return {
            "maxCompressionsPerSession": int(self.max_compressions_per_session),
            "compressionHeadroom": int(self.compression_headroom),
            "compressionCountTrigger": self.compression_count_trigger,
            "ledgerBytesThreshold": int(self.ledger_bytes_threshold),
            "sessionAgeDaysThreshold": float(self.session_age_days_threshold),
            "inactivityDaysThreshold": (
                float(self.inactivity_days_threshold)
                if self.inactivity_days_threshold is not None
                else None
            ),
        }


@dataclass(frozen=True)
class RotationDecision:
    """Pure evaluation output for bootstrap session rotation."""

    should_rotate: bool
    reasons: tuple[str, ...]
    enabled: bool
    metrics: dict[str, Any]
    thresholds: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "shouldRotate": self.should_rotate,
            "reasons": list(self.reasons),
            "enabled": self.enabled,
            "metrics": dict(self.metrics),
            "thresholds": dict(self.thresholds),
        }


@dataclass(frozen=True)
class SessionJournalMetrics:
    """Bounded metrics extracted from a direct session's ledger and row."""

    compression_count: int
    ledger_bytes: int
    session_age_days: float
    days_since_last_activity: float
    latest_compression_summary: str
    tail_truncated: bool


def is_session_rotation_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Kill switch: disabled when VIBELUTION_ASSISTANT_SESSION_ROTATION=0."""
    source = os.environ if env is None else env
    raw = str(source.get(ROTATION_ENABLED_ENV, "") or "").strip().lower()
    if not raw:
        return True
    return raw not in _DISABLED_ENV_VALUES


def resolve_rotation_thresholds(
    *,
    max_compressions_per_session: int | None = None,
    compression_headroom: int = DEFAULT_COMPRESSION_HEADROOM,
    ledger_bytes_threshold: int = DEFAULT_LEDGER_BYTES_THRESHOLD,
    session_age_days_threshold: float = DEFAULT_SESSION_AGE_DAYS_THRESHOLD,
    inactivity_days_threshold: float | None = DEFAULT_INACTIVITY_DAYS_THRESHOLD,
) -> RotationThresholds:
    """Resolve conservative thresholds using live context_compression cap when present."""
    resolved_max = max_compressions_per_session
    if resolved_max is None:
        resolved_max = DEFAULT_MAX_COMPRESSIONS_PER_SESSION
        try:
            from config.settings import get_config

            configured = getattr(
                getattr(get_config(), "context_compression", None),
                "max_compressions_per_session",
                None,
            )
            if configured is not None:
                resolved_max = max(0, int(configured))
        except Exception:
            resolved_max = DEFAULT_MAX_COMPRESSIONS_PER_SESSION
    return RotationThresholds(
        max_compressions_per_session=max(0, int(resolved_max)),
        compression_headroom=max(0, int(compression_headroom)),
        ledger_bytes_threshold=max(0, int(ledger_bytes_threshold)),
        session_age_days_threshold=max(0.0, float(session_age_days_threshold)),
        inactivity_days_threshold=(
            max(0.0, float(inactivity_days_threshold))
            if inactivity_days_threshold is not None
            else None
        ),
    )


def evaluate_session_rotation(
    *,
    compression_count: int,
    ledger_bytes: int,
    session_age_days: float,
    days_since_last_activity: float,
    thresholds: RotationThresholds | None = None,
    enabled: bool = True,
) -> RotationDecision:
    """Pure decision function for personal-assistant bootstrap session rotation.

    Triggers when enabled and ANY configured threshold is reached:
    - ``compression_count >= max_compressions_per_session - headroom`` (default 17)
    - ``ledger_bytes >= 20 MiB``
    - ``session_age_days >= 14.0``
    - ``days_since_last_activity >= inactivity_days_threshold`` (only when configured)
    """
    active_thresholds = thresholds if thresholds is not None else RotationThresholds()
    normalized_compressions = max(0, int(compression_count or 0))
    normalized_bytes = max(0, int(ledger_bytes or 0))
    normalized_age = max(0.0, float(session_age_days or 0.0))
    normalized_inactivity = max(0.0, float(days_since_last_activity or 0.0))
    metrics = {
        "compressionCount": normalized_compressions,
        "ledgerBytes": normalized_bytes,
        "sessionAgeDays": round(normalized_age, 4),
        "daysSinceLastActivity": round(normalized_inactivity, 4),
    }
    threshold_dict = active_thresholds.to_dict()
    if not enabled:
        return RotationDecision(
            should_rotate=False,
            reasons=(),
            enabled=False,
            metrics=metrics,
            thresholds=threshold_dict,
        )

    reasons: list[str] = []
    compression_trigger = active_thresholds.compression_count_trigger
    if compression_trigger is not None and normalized_compressions >= compression_trigger:
        reasons.append("compression_near_cap")
    if (
        active_thresholds.ledger_bytes_threshold > 0
        and normalized_bytes >= active_thresholds.ledger_bytes_threshold
    ):
        reasons.append("ledger_bytes_exceeded")
    if (
        active_thresholds.session_age_days_threshold > 0
        and normalized_age >= active_thresholds.session_age_days_threshold
    ):
        reasons.append("session_age_exceeded")
    if (
        active_thresholds.inactivity_days_threshold is not None
        and active_thresholds.inactivity_days_threshold > 0
        and normalized_inactivity >= active_thresholds.inactivity_days_threshold
    ):
        reasons.append("inactivity_exceeded")

    return RotationDecision(
        should_rotate=bool(reasons),
        reasons=tuple(reasons),
        enabled=True,
        metrics=metrics,
        thresholds=threshold_dict,
    )


def _parse_iso_datetime(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _first_timestamp_from_head(path: Path, *, head_bytes: int = DEFAULT_JOURNAL_HEAD_READ_BYTES) -> datetime | None:
    try:
        with path.open("rb") as handle:
            chunk = handle.read(max(1024, int(head_bytes)))
    except OSError:
        return None
    for raw_line in chunk.split(b"\n"):
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if isinstance(parsed, dict):
            ts = _parse_iso_datetime(parsed.get("timestamp"))
            if ts is not None:
                return ts
    return None


def _read_bounded_tail_bytes(path: Path, *, limit_bytes: int) -> tuple[bytes, int, bool]:
    try:
        stat = path.stat()
        size = max(0, int(stat.st_size))
        with path.open("rb") as handle:
            truncated = size > limit_bytes
            if truncated:
                handle.seek(size - limit_bytes)
            chunk = handle.read()
        return chunk, size, truncated
    except OSError:
        return b"", 0, False


def _state_compression_count_hint(conversation: Mapping[str, Any] | None) -> int:
    if not isinstance(conversation, Mapping):
        return 0
    candidates: list[Any] = [
        conversation.get("compressionCount"),
        conversation.get("compression_count"),
    ]
    nested = conversation.get("contextCompression") or conversation.get("context_compression")
    if isinstance(nested, Mapping):
        candidates.append(nested.get("compressionCount"))
        candidates.append(nested.get("compression_count"))
    best = 0
    for value in candidates:
        try:
            best = max(best, int(value or 0))
        except (TypeError, ValueError):
            continue
    return best


def read_session_rotation_metrics(
    project_root: Path,
    session_id: str,
    conversation: Mapping[str, Any] | None = None,
    *,
    now: datetime | None = None,
    tail_limit_bytes: int = DEFAULT_JOURNAL_TAIL_READ_BYTES,
) -> SessionJournalMetrics:
    """Collect rotation metrics using stat + bounded head/tail journal reads.

    Never scans an entire multi-megabyte ledger file end-to-end.
    """
    current_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    journal_path = turn_journal_path(Path(project_root), session_id)
    chunk, size, truncated = _read_bounded_tail_bytes(
        journal_path,
        limit_bytes=max(8192, int(tail_limit_bytes)),
    )

    lines = chunk.split(b"\n") if chunk else []
    if truncated and lines:
        lines = lines[1:]

    tail_compression_count = 0
    latest_checkpoint_summary = ""
    last_event_time: datetime | None = None
    first_tail_event_time: datetime | None = None
    checkpoint_needle = EVENT_COMPACTION_CHECKPOINT.encode("utf-8")

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if checkpoint_needle in line:
            try:
                parsed = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                parsed = None
            if isinstance(parsed, dict) and str(parsed.get("eventType") or "").strip() == EVENT_COMPACTION_CHECKPOINT:
                tail_compression_count += 1
                payload = parsed.get("payload")
                if isinstance(payload, dict):
                    summary = str(payload.get("summary") or "").strip()
                    if summary:
                        latest_checkpoint_summary = summary

    # Extract last activity timestamp cheaply from the tail end.
    for raw_line in reversed(lines):
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if isinstance(parsed, dict):
            ts = _parse_iso_datetime(parsed.get("timestamp"))
            if ts is not None:
                last_event_time = ts
                break

    if not truncated:
        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if isinstance(parsed, dict):
                ts = _parse_iso_datetime(parsed.get("timestamp"))
                if ts is not None:
                    first_tail_event_time = ts
                    break

    conv = conversation if isinstance(conversation, Mapping) else {}
    created_at = (
        _parse_iso_datetime(conv.get("created_at") or conv.get("createdAt"))
        or (first_tail_event_time if not truncated else _first_timestamp_from_head(journal_path))
        or _parse_iso_datetime(conv.get("updated_at") or conv.get("updatedAt"))
    )
    if created_at is None:
        try:
            stat = journal_path.stat()
            created_at = datetime.fromtimestamp(
                getattr(stat, "st_birthtime", stat.st_ctime),
                tz=timezone.utc,
            )
        except OSError:
            created_at = current_now

    last_activity_at = (
        last_event_time
        or _parse_iso_datetime(conv.get("updated_at") or conv.get("updatedAt"))
    )
    if last_activity_at is None:
        try:
            last_activity_at = datetime.fromtimestamp(journal_path.stat().st_mtime, tz=timezone.utc)
        except OSError:
            last_activity_at = created_at

    session_age_days = max(0.0, (current_now - created_at).total_seconds() / 86400.0)
    days_since_last_activity = max(0.0, (current_now - last_activity_at).total_seconds() / 86400.0)
    compression_count = max(_state_compression_count_hint(conv), tail_compression_count)

    return SessionJournalMetrics(
        compression_count=compression_count,
        ledger_bytes=size,
        session_age_days=session_age_days,
        days_since_last_activity=days_since_last_activity,
        latest_compression_summary=latest_checkpoint_summary,
        tail_truncated=truncated,
    )


def _journal_has_open_or_continuable_turn(
    project_root: Path,
    session_id: str,
    *,
    tail_limit_bytes: int = DEFAULT_JOURNAL_TAIL_READ_BYTES,
) -> bool:
    """Fail-closed bounded check for an open or restart-continuable turn."""
    journal_path = turn_journal_path(Path(project_root), session_id)
    if not journal_path.is_file():
        return False
    hint = read_journal_hint(journal_path)
    if hint is not None and hint_matches_journal(journal_path, hint):
        terminal_type = str(hint.get("terminalType") or "").strip()
        turn_state = str(hint.get("turnState") or "").strip()
        if terminal_type and terminal_type != EVENT_TURN_INTERRUPTED:
            return False
        if turn_state == "open":
            return True

    chunk, size, truncated = _read_bounded_tail_bytes(
        journal_path,
        limit_bytes=max(8192, int(tail_limit_bytes)),
    )
    if size == 0 or not chunk:
        return False
    lines = chunk.split(b"\n")
    if truncated and lines:
        lines = lines[1:]

    terminal_turn_ids: set[str] = set()
    saw_turn_level_event = False
    for raw_line in reversed(lines):
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if not isinstance(parsed, dict):
            continue
        event_type = str(parsed.get("eventType") or "").strip()
        turn_id = str(parsed.get("turnId") or "").strip()
        if not turn_id:
            continue
        if event_type == EVENT_TURN_INTERRUPTED:
            saw_turn_level_event = True
            payload = parsed.get("payload")
            reason = str(payload.get("reason") or "").strip().lower() if isinstance(payload, dict) else ""
            if reason in _CONTINUABLE_INTERRUPT_REASONS and turn_id not in terminal_turn_ids:
                return True
            terminal_turn_ids.add(turn_id)
            continue
        if event_type in _TERMINAL_EVENT_TYPES:
            saw_turn_level_event = True
            terminal_turn_ids.add(turn_id)
            continue
        if event_type == EVENT_TURN_STARTED:
            saw_turn_level_event = True
            if turn_id not in terminal_turn_ids:
                return True
    # If the tail was truncated and contained zero turn-level markers, fail closed.
    return bool(truncated and not saw_turn_level_event)


def _is_direct_session_idle(
    sessions: Any,
    session_id: str,
    conversation: Mapping[str, Any] | None,
) -> tuple[bool, str]:
    """Check whether the direct session has no active turn or pending approval."""
    from core.web.services.session import tool_approvals
    from core.web.services.session.admission_lock import session_has_active_work_run
    from core.web.services.session.queued_turns import (
        QUEUED_TURN_STATE_KEY,
        session_queued_turn_rows,
    )

    if not isinstance(conversation, Mapping):
        return False, "session_state_missing"
    raw_queue = conversation.get(QUEUED_TURN_STATE_KEY, [])
    if not isinstance(raw_queue, list) or len(raw_queue) != len(session_queued_turn_rows(dict(conversation))):
        return False, "queued_turn_state_invalid"
    if raw_queue:
        return False, "queued_turns_present"

    with sessions._RUNNING_SESSIONS_LOCK:
        active_turn = bool(sessions._SESSION_ACTIVE_TURN_IDS.get(session_id))
    if sessions._is_session_running(session_id) or active_turn:
        return False, "turn_running"

    if session_has_active_work_run(sessions, session_id):
        return False, "active_work_run"

    try:
        normalized = sessions._normalize_conversation(
            dict(conversation),
            ensure_workspace=False,
            lightweight=True,
            load_message_preview=False,
        ) or {}
        phase = str(sessions._conversation_phase(session_id, normalized) or "").strip().lower()
    except Exception:
        return False, "phase_unverifiable"
    if phase in _BUSY_PHASES:
        return False, f"phase_{phase}"

    try:
        if _journal_has_open_or_continuable_turn(sessions.PROJECT_ROOT, session_id):
            return False, "open_or_interrupted_journal_turn"
    except Exception:
        return False, "journal_unverifiable"

    try:
        approvals = tool_approvals.list_tool_approval_requests(session_id)
    except Exception:
        return False, "approvals_unverifiable"
    if any(
        not isinstance(row, dict) or str(row.get("status") or "").strip() not in _SETTLED_APPROVAL_STATUSES
        for row in (approvals or [])
    ):
        return False, "pending_approval"

    return True, "idle"


def _sanitize_single_line(value: object, *, max_chars: int = 120) -> str:
    text = " ".join(str(value or "").split()).strip()
    if len(text) > max_chars:
        return text[: max(1, max_chars - 1)].rstrip() + "…"
    return text


def _truncate_utf8(text: str, max_bytes: int, *, suffix: str = "…") -> str:
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    suffix_bytes = suffix.encode("utf-8")
    if len(suffix_bytes) >= max_bytes:
        return encoded[:max_bytes].decode("utf-8", errors="ignore")
    budget = max_bytes - len(suffix_bytes)
    clipped = encoded[:budget].decode("utf-8", errors="ignore").rstrip()
    result = clipped + suffix
    while len(result.encode("utf-8")) > max_bytes and clipped:
        clipped = clipped[:-1]
        result = clipped + suffix
    return result


def _append_bounded_section(
    heading: str,
    lines: Sequence[str],
    *,
    budget_bytes: int,
    empty_label: str,
) -> str:
    if budget_bytes <= 0:
        return ""
    header = f"{heading}\n"
    if not lines:
        return _truncate_utf8(f"{header}{empty_label}", budget_bytes)
    kept: list[str] = [heading]
    used = len(heading.encode("utf-8"))
    for raw_line in lines:
        line = _sanitize_single_line(raw_line, max_chars=180)
        if not line:
            continue
        candidate = f"\n{line}"
        candidate_bytes = len(candidate.encode("utf-8"))
        if used + candidate_bytes <= budget_bytes:
            kept.append(line)
            used += candidate_bytes
        else:
            remaining = budget_bytes - used - 1
            if remaining >= 24 and len(kept) == 1:
                kept.append(_truncate_utf8(line, remaining))
            break
    return "\n".join(kept)


def build_rotation_handoff_summary(
    *,
    previous_session_id: str,
    open_affairs: Sequence[Mapping[str, Any]] | None = None,
    active_dispatches: Sequence[Mapping[str, Any]] | None = None,
    user_preferences: Sequence[str] | None = None,
    latest_compression_summary: str = "",
    affairs_unavailable: bool = False,
    dispatches_unavailable: bool = False,
    preferences_unavailable: bool = False,
    compression_unavailable: bool = False,
    max_bytes: int = HANDOFF_MAX_BYTES,
) -> str:
    """Build a structured plain-text handoff summary strictly bounded to <= 2KB UTF-8."""
    normalized_prev = str(previous_session_id or "").strip() or "unknown"
    header_block = (
        "## 会话轮换交接摘要\n"
        f"上一会话（{normalized_prev}）因轮换已归档只读；如需回查历史细节，可凭该会话编号查询其摘要或归档记录。"
    )
    byte_cap = max(256, int(max_bytes or HANDOFF_MAX_BYTES))
    header_bytes = len(header_block.encode("utf-8"))
    if header_bytes >= byte_cap:
        return _truncate_utf8(header_block, byte_cap)

    affair_lines: list[str] = []
    for item in list(open_affairs or [])[:6]:
        if not isinstance(item, Mapping):
            continue
        title = _sanitize_single_line(item.get("title"), max_chars=64)
        if not title:
            continue
        kind = _sanitize_single_line(item.get("kind") or "todo", max_chars=16)
        due = _sanitize_single_line(item.get("dueAt"), max_chars=25)
        due_part = f"（截止：{due}）" if due else ""
        affair_lines.append(f"- [{kind}] {title}{due_part}")

    dispatch_lines: list[str] = []
    for row in list(active_dispatches or [])[:5]:
        if not isinstance(row, Mapping):
            continue
        if row.get("stateInvalid"):
            continue
        dispatch_id = _sanitize_single_line(row.get("dispatchId"), max_chars=48)
        if not dispatch_id:
            continue
        receipt = row.get("receipt") if isinstance(row.get("receipt"), Mapping) else {}
        status = _sanitize_single_line(
            receipt.get("status")
            or (row.get("completionEvidence") or {}).get("nativeStatus")
            or row.get("status")
            or "pending",
            max_chars=24,
        )
        if status.lower() in TASK_TERMINAL_STATUSES:
            continue
        title = _sanitize_single_line(row.get("title") or "未命名派遣", max_chars=56)
        dispatch_lines.append(f"- [{dispatch_id}] {title}（状态：{status}）")

    preference_lines: list[str] = []
    for pref in list(user_preferences or [])[:5]:
        cleaned = _sanitize_single_line(pref, max_chars=96)
        if cleaned:
            preference_lines.append(f"- {cleaned}")

    summary_excerpt = _sanitize_single_line(latest_compression_summary, max_chars=260)
    compression_lines = [summary_excerpt] if summary_excerpt else []

    remaining_budget = byte_cap - header_bytes - 4  # separators
    # Proportional per-section budgets summing under remaining_budget.
    budgets = (
        max(120, int(remaining_budget * 0.26)),  # affairs
        max(120, int(remaining_budget * 0.22)),  # dispatches
        max(120, int(remaining_budget * 0.22)),  # preferences
        max(140, int(remaining_budget * 0.28)),  # latest compression excerpt
    )

    sections = [
        header_block,
        _append_bounded_section(
            "### 未完成待办",
            affair_lines,
            budget_bytes=budgets[0],
            empty_label="（暂不可用）" if affairs_unavailable else "（无）",
        ),
        _append_bounded_section(
            "### 进行中派遣",
            dispatch_lines,
            budget_bytes=budgets[1],
            empty_label="（暂不可用）" if dispatches_unavailable else "（无）",
        ),
        _append_bounded_section(
            "### 用户偏好",
            preference_lines,
            budget_bytes=budgets[2],
            empty_label="（暂不可用）" if preferences_unavailable else "（无）",
        ),
        _append_bounded_section(
            "### 上一会话压缩摘要节选",
            compression_lines,
            budget_bytes=budgets[3],
            empty_label="（暂不可用）" if compression_unavailable else "（无）",
        ),
    ]
    combined = "\n".join(part for part in sections if part)
    return _truncate_utf8(combined, byte_cap)


def _collect_open_affairs(agent_id: str, project_root: Path) -> tuple[list[dict[str, Any]], str]:
    try:
        from core.agent_plugins.personal_affairs.service import PersonalAffairsService
        from core.web.services import agent_directory_service as directory
        from core.web.services import personal_affairs_service

        if Path(personal_affairs_service.PROJECT_ROOT).resolve() == Path(project_root).resolve():
            service = personal_affairs_service.get_personal_affairs_service()
        else:
            service = PersonalAffairsService(
                Path(project_root),
                agent_loader=lambda aid, include_archived=False: directory.get_agent(
                    aid, include_archived=include_archived
                ),
            )
        projection = service.list_items(agent_id, status="open")
        items = [
            dict(row)
            for row in (projection.get("items") or [])
            if isinstance(row, Mapping) and str(row.get("status") or "") == "open"
        ]
        items.sort(
            key=lambda row: (
                0
                if str(row.get("dueState") or "") == "overdue"
                else 1
                if str(row.get("dueState") or "") == "today"
                else 2,
                str(row.get("dueAt") or "9999"),
                str(row.get("itemId") or ""),
            )
        )
        return items, ("ok" if items else "empty")
    except Exception:
        logger.warning("assistant session rotation failed to collect open affairs", exc_info=True)
        return [], "unavailable"


def _collect_active_dispatches(
    list_dispatches: Callable[[], Sequence[Mapping[str, Any]]] | None,
) -> tuple[list[dict[str, Any]], str]:
    if list_dispatches is None:
        return [], "unavailable"
    try:
        rows = list_dispatches() or []
        active: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, Mapping) or row.get("stateInvalid"):
                continue
            receipt = row.get("receipt") if isinstance(row.get("receipt"), Mapping) else {}
            status = str(
                receipt.get("status")
                or (row.get("completionEvidence") or {}).get("nativeStatus")
                or row.get("status")
                or "pending"
            ).strip().lower()
            if status in TASK_TERMINAL_STATUSES:
                continue
            active.append(dict(row))
        return active, ("ok" if active else "empty")
    except Exception:
        logger.warning("assistant session rotation failed to collect active dispatches", exc_info=True)
        return [], "unavailable"


def _collect_user_preferences(agent_id: str) -> tuple[list[str], str]:
    try:
        from core.web.services.agent_directory import episodic_memory
        from core.web.services.agent_directory.personal_memory_selection import (
            select_prompt_personal_episodes,
        )

        events = episodic_memory.list_episodic_events(agent_id, include_superseded=False)
        selected = select_prompt_personal_episodes(events)
        preferences = [
            str(item.get("text") or "").strip()
            for item in selected
            if isinstance(item, Mapping)
            and str(item.get("kind") or "").strip().casefold() == "preference"
            and str(item.get("text") or "").strip()
        ]
        return preferences, ("ok" if preferences else "empty")
    except Exception:
        logger.warning("assistant session rotation failed to collect user preferences", exc_info=True)
        return [], "unavailable"


def collect_rotation_handoff_summary(
    agent_id: str,
    previous_session_id: str,
    *,
    project_root: Path,
    latest_compression_summary: str = "",
    compression_unavailable: bool = False,
    list_dispatches: Callable[[], Sequence[Mapping[str, Any]]] | None = None,
    max_bytes: int = HANDOFF_MAX_BYTES,
) -> tuple[str, dict[str, str]]:
    """Collect handoff materials with independent per-source degradation."""
    affairs, affairs_status = _collect_open_affairs(agent_id, project_root)
    dispatches, dispatches_status = _collect_active_dispatches(list_dispatches)
    preferences, preferences_status = _collect_user_preferences(agent_id)
    compression_text = str(latest_compression_summary or "").strip()
    compression_status = (
        "unavailable"
        if compression_unavailable
        else ("ok" if compression_text else "empty")
    )
    summary = build_rotation_handoff_summary(
        previous_session_id=previous_session_id,
        open_affairs=affairs,
        active_dispatches=dispatches,
        user_preferences=preferences,
        latest_compression_summary=compression_text,
        affairs_unavailable=affairs_status == "unavailable",
        dispatches_unavailable=dispatches_status == "unavailable",
        preferences_unavailable=preferences_status == "unavailable",
        compression_unavailable=compression_status == "unavailable",
        max_bytes=max_bytes,
    )
    source_status = {
        "affairs": affairs_status,
        "dispatches": dispatches_status,
        "preferences": preferences_status,
        "compressionSummary": compression_status,
    }
    return summary, source_status


def _validated_agent_id(agent_id: str) -> str:
    normalized = str(agent_id or "").strip()
    if not normalized or not _AGENT_ID_PATTERN.fullmatch(normalized):
        raise ValueError(f"Invalid agent_id for session handoff store: {agent_id!r}")
    return normalized


def handoff_artifact_path(project_root: Path, agent_id: str) -> Path:
    """Agent-scoped storage path for the assistant's session rotation handoff."""
    normalized = _validated_agent_id(agent_id)
    return (
        developer_sandbox.route_workspace_path(
            Path(project_root),
            "agent_directory",
            "agents",
            normalized,
            "plugins",
            HANDOFF_PLUGIN_ID,
        ).resolve()
        / HANDOFF_FILENAME
    )


def save_session_handoff(
    project_root: Path,
    agent_id: str,
    payload: Mapping[str, Any],
) -> Path:
    """Atomically persist the personal assistant's session handoff archive."""
    path = handoff_artifact_path(project_root, agent_id)
    atomic_write_json(path, dict(payload), indent=2, sort_keys=True, ensure_ascii=False)
    return path


def load_session_handoff(project_root: Path, agent_id: str) -> dict[str, Any] | None:
    """Read the personal assistant's handoff archive, failing closed on corruption."""
    try:
        path = handoff_artifact_path(project_root, agent_id)
    except ValueError:
        return None
    if not path.is_file():
        return None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    if not isinstance(parsed, dict) or parsed.get("schemaVersion") != HANDOFF_SCHEMA_VERSION:
        return None
    return parsed


def _inspect_new_session_progress(
    project_root: Path,
    session_id: str,
    *,
    limit_bytes: int = DEFAULT_NEW_SESSION_INSPECT_BYTES,
) -> tuple[set[str], bool]:
    """Return (distinct_turn_ids, has_compaction_checkpoint) for the new session."""
    journal_path = turn_journal_path(Path(project_root), session_id)
    chunk, size, truncated = _read_bounded_tail_bytes(journal_path, limit_bytes=limit_bytes)
    if size == 0 or not chunk:
        return set(), False
    lines = chunk.split(b"\n")
    if truncated and lines:
        lines = lines[1:]
    turn_ids: set[str] = set()
    has_compression = False
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if not isinstance(parsed, dict):
            continue
        event_type = str(parsed.get("eventType") or "").strip()
        if event_type == EVENT_COMPACTION_CHECKPOINT:
            has_compression = True
        elif event_type in {EVENT_TURN_STARTED, EVENT_USER_MESSAGE}:
            turn_id = str(parsed.get("turnId") or "").strip()
            if turn_id:
                turn_ids.add(turn_id)
    return turn_ids, has_compression


def build_handoff_prompt_segment(
    agent_id: str,
    *,
    session_id: str,
    run_id: str = "",
    project_root: Path | None = None,
) -> dict[str, Any] | None:
    """Return a volatile turn segment for the first N turns of a rotated session.

    Caller (``PersonalAssistantDialogueRuntimeExtension``) must already have
    verified that ``agent_id`` is the active canonical personal assistant and
    ``session_id`` is its owned direct session. Stops injecting once the new
    session reaches ``maxInjectTurns`` (default 6) or records its first
    compression checkpoint.
    """
    from core.web.services import session_service

    root = Path(project_root) if project_root is not None else Path(session_service.PROJECT_ROOT)
    handoff = load_session_handoff(root, agent_id)
    if not handoff:
        return None
    if (
        str(handoff.get("agentId") or "").strip() != str(agent_id or "").strip()
        or str(handoff.get("sessionId") or "").strip() != str(session_id or "").strip()
    ):
        return None
    summary = str(handoff.get("summary") or "").strip()
    if not summary:
        return None
    try:
        max_turns = max(1, int(handoff.get("maxInjectTurns") or DEFAULT_HANDOFF_INJECT_TURNS))
    except (TypeError, ValueError):
        max_turns = DEFAULT_HANDOFF_INJECT_TURNS

    journal_turn_ids, has_compression = _inspect_new_session_progress(root, session_id)
    if has_compression or len(journal_turn_ids) > max_turns:
        return None

    observed_raw = handoff.get("observedRunIds")
    observed_run_ids = [
        str(item).strip()
        for item in (observed_raw if isinstance(observed_raw, list) else [])
        if str(item).strip()
    ]
    prior_turns = set(journal_turn_ids) | set(observed_run_ids)
    normalized_run_id = str(run_id or "").strip()

    if normalized_run_id:
        if normalized_run_id in prior_turns:
            if len(prior_turns) > max_turns and normalized_run_id not in observed_run_ids[:max_turns]:
                return None
        else:
            if len(prior_turns) >= max_turns:
                return None
            observed_run_ids.append(normalized_run_id)
            updated = dict(handoff)
            updated["observedRunIds"] = observed_run_ids[:max_turns]
            try:
                save_session_handoff(root, agent_id, updated)
            except Exception:
                # Read-only or transient write failure must not break turn prompt assembly.
                pass
    elif len(prior_turns) >= max_turns:
        return None

    return {
        "key": "personal_assistant_session_handoff",
        "block": summary,
        "placement": "volatile_turn",
        "stability": "turn_dynamic",
        "trust": "derived_runtime",
    }


def _apply_rotation_archive_flags(
    conversation: dict[str, Any],
    *,
    timestamp: str,
    replacement_session_id: str,
    directory: Any,
) -> None:
    """Seal the superseded direct session as archived, read-only, and hidden."""
    archive_state = {
        "status": "archived",
        "source": ROTATION_ARCHIVE_SOURCE,
        "archivedAt": timestamp,
        "reason": "personal_assistant_session_rotation",
        "supersededBySessionId": replacement_session_id,
        "previousConversationIndexKind": str(
            conversation.get("conversation_index_kind")
            or conversation.get("conversationIndexKind")
            or ""
        ),
        "previousConversationIndexVisibility": str(
            conversation.get("conversation_index_visibility")
            or conversation.get("conversationIndexVisibility")
            or ""
        ),
        "previousConversationReadOnly": True,
        "previousHiddenFromIndex": bool(
            conversation.get("hidden_from_index") or conversation.get("hiddenFromIndex")
        ),
    }
    conversation["archive_state"] = dict(archive_state)
    conversation["archiveState"] = dict(archive_state)
    conversation["read_only"] = True
    conversation["readOnly"] = True
    conversation["hidden_from_index"] = True
    conversation["hiddenFromIndex"] = True
    conversation["conversation_index_kind"] = directory.CONVERSATION_INDEX_KIND_HIDDEN
    conversation["conversationIndexKind"] = directory.CONVERSATION_INDEX_KIND_HIDDEN
    conversation["conversation_index_visibility"] = directory.CONVERSATION_INDEX_VISIBILITY_HIDDEN
    conversation["conversationIndexVisibility"] = directory.CONVERSATION_INDEX_VISIBILITY_HIDDEN
    conversation["updated_at"] = timestamp


def _unpin_session_safely(session_id: str) -> None:
    try:
        from core.web.services.session import session_pin_ops

        session_pin_ops.set_chat_session_pinned(session_id, pinned=False)
    except Exception:
        pass


def _restore_agent_metadata_on_rollback(
    directory: Any,
    agent_id: str,
    *,
    old_session_id: str,
    old_metadata_before: Mapping[str, Any],
) -> None:
    restored_patch: dict[str, Any] = {}
    for key in ("previousDirectSessionIds", "lastDirectSessionRotatedAt", "directSessionRotation"):
        if key in old_metadata_before:
            restored_patch[key] = copy.deepcopy(old_metadata_before[key])
    try:
        directory.update_agent_instance(
            agent_id,
            direct_session_id=old_session_id,
            metadata=restored_patch if restored_patch else None,
        )
    except Exception:
        logger.warning("assistant session rotation rollback failed to restore agent directSessionId", exc_info=True)
    # Remove any rotation keys that did not exist prior to the failed attempt.
    keys_to_prune = [
        key
        for key in ("previousDirectSessionIds", "lastDirectSessionRotatedAt", "directSessionRotation")
        if key not in old_metadata_before
    ]
    if keys_to_prune:
        try:
            with directory._STATE_LOCK:
                state = directory.load_state()
                agent = directory._find_agent(state, agent_id)
                if isinstance(agent, dict) and isinstance(agent.get("metadata"), dict):
                    changed = False
                    for key in keys_to_prune:
                        if key in agent["metadata"]:
                            agent["metadata"].pop(key, None)
                            changed = True
                    if changed:
                        directory.save_state(state)
        except Exception:
            logger.warning("assistant session rotation rollback failed to prune added metadata keys", exc_info=True)


def _restore_handoff_file_on_rollback(path: Path | None, previous_raw: str | None) -> None:
    if path is None:
        return
    try:
        if previous_raw is None:
            if path.exists():
                path.unlink()
        else:
            atomic_write_text(path, previous_raw)
    except Exception:
        logger.warning("assistant session rotation rollback failed to restore handoff artifact", exc_info=True)


def _cleanup_empty_new_session_workspace(project_root: Path, new_session_id: str, *, existed_before: bool) -> None:
    if existed_before or not new_session_id:
        return
    try:
        journal = turn_journal_path(Path(project_root), new_session_id)
        if journal.exists():
            return
        workspace_root = turn_journal_workspace_root(Path(project_root)).resolve()
        session_dir = journal.parent.resolve()
        if session_dir != workspace_root and session_dir.is_relative_to(workspace_root) and session_dir.is_dir():
            shutil.rmtree(session_dir, ignore_errors=True)
    except Exception:
        pass


def rotate_personal_assistant_direct_session(
    *,
    thresholds: RotationThresholds | None = None,
    list_dispatches: Callable[[], Sequence[Mapping[str, Any]]] | None = None,
    now: datetime | None = None,
    offline_migration: bool = False,
    enabled: bool | None = None,
    handoff_inject_turns: int = DEFAULT_HANDOFF_INJECT_TURNS,
    after_create_session_hook: Callable[[str], None] | None = None,
    after_handoff_hook: Callable[[str], None] | None = None,
    after_pointer_switch_hook: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Evaluate and, when eligible, rotate the personal assistant's direct session.

    Raises on post-creation failures AFTER rolling back to the pre-rotation state
    (pointer restored, empty replacement session removed, old session preserved).
    """
    from core.web.services import agent_directory_service as directory
    from core.web.services import personal_assistant_service as personal
    from core.web.services import session_service as sessions
    from core.web.services.session import directory_bridge
    from core.web.services.session.admission_lock import SessionAdmissionLock

    if offline_migration:
        return {"rotated": False, "reason": "offline_migration_read_only"}

    rotation_enabled = is_session_rotation_enabled() if enabled is None else bool(enabled)
    if not rotation_enabled:
        return {"rotated": False, "reason": "rotation_disabled"}

    active_thresholds = thresholds if thresholds is not None else resolve_rotation_thresholds()
    current_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

    with personal._LOCK:
        agent = personal._profile_agent()
        if agent is None or agent.get("status") != "active":
            return {"rotated": False, "reason": "assistant_unavailable"}
        agent_id = str(agent.get("agentId") or "").strip()
        old_session_id = str(agent.get("directSessionId") or "").strip()
        if not agent_id or not old_session_id:
            return {"rotated": False, "reason": "direct_session_missing"}
        old_conversation = personal._session_row(agent)
        if not personal._owns_session(agent, old_conversation):
            return {"rotated": False, "reason": "direct_session_not_owned"}

        lock = SessionAdmissionLock(sessions.PROJECT_ROOT, old_session_id)
        try:
            lock.acquire(timeout=0.1)
        except sessions.SessionBusyError:
            return {"rotated": False, "reason": "session_not_idle", "idleReason": "admission_busy"}

        try:
            # Re-read under both profile lock and admission lock.
            agent = directory.get_agent(agent_id, include_archived=True)
            if (
                not agent
                or agent.get("status") != "active"
                or str(agent.get("directSessionId") or "").strip() != old_session_id
            ):
                return {"rotated": False, "reason": "identity_changed"}
            old_conversation = sessions.load_session_chat_state(sessions.PROJECT_ROOT, old_session_id)
            if not personal._owns_session(agent, old_conversation):
                return {"rotated": False, "reason": "direct_session_not_owned"}

            metrics = read_session_rotation_metrics(
                sessions.PROJECT_ROOT,
                old_session_id,
                old_conversation,
                now=current_now,
            )
            decision = evaluate_session_rotation(
                compression_count=metrics.compression_count,
                ledger_bytes=metrics.ledger_bytes,
                session_age_days=metrics.session_age_days,
                days_since_last_activity=metrics.days_since_last_activity,
                thresholds=active_thresholds,
                enabled=True,
            )
            if not decision.should_rotate:
                return {
                    "rotated": False,
                    "reason": "below_threshold",
                    "sessionId": old_session_id,
                    "decision": decision.to_dict(),
                }

            idle, idle_reason = _is_direct_session_idle(sessions, old_session_id, old_conversation)
            if not idle:
                return {
                    "rotated": False,
                    "reason": "session_not_idle",
                    "idleReason": idle_reason,
                    "sessionId": old_session_id,
                    "decision": decision.to_dict(),
                }

            # Snapshot pre-rotation state for full rollback on any subsequent failure.
            old_metadata_before = copy.deepcopy(agent.get("metadata") or {})
            old_conversation_before = copy.deepcopy(dict(old_conversation or {}))
            rotated_at = current_now.isoformat()
            handoff_path = handoff_artifact_path(sessions.PROJECT_ROOT, agent_id)
            previous_handoff_raw = (
                handoff_path.read_text(encoding="utf-8") if handoff_path.is_file() else None
            )

            new_session_id = ""
            new_workspace_existed_before = False
            handoff_written = False
            pointer_switched = False
            old_archived = False

            try:
                # Step 1: Create the replacement direct session first (pointer still on old).
                with sessions._CHAT_STATE_LOCK:
                    existing_ids = set(sessions.list_session_runtime_ids(sessions.PROJECT_ROOT))
                    new_session_id = sessions._new_conversation_id(existing_ids | {old_session_id})
                    new_workspace_existed_before = turn_journal_path(
                        sessions.PROJECT_ROOT, new_session_id
                    ).parent.exists()
                    display_title = (
                        str(agent.get("displayName") or "").strip()
                        or str(old_conversation_before.get("title") or "").strip()
                        or "个人助理"
                    )
                    new_conversation = sessions._make_empty_conversation(
                        new_session_id,
                        title=display_title,
                        timestamp=rotated_at,
                        conversation_index_kind=directory.CONVERSATION_INDEX_KIND_PERSONAL_AGENT,
                        title_source="placeholder",
                    )
                    new_conversation["created_at"] = rotated_at
                    new_conversation["createdAt"] = rotated_at
                    new_conversation["created_by"] = "personal_assistant_session_rotation"
                    new_conversation["createdBy"] = "personal_assistant_session_rotation"
                    new_conversation["agent_id"] = agent_id
                    new_conversation["agentId"] = agent_id
                    sessions._ensure_conversation_workspace_metadata(new_conversation)
                    sessions.save_session_chat_state(
                        sessions.PROJECT_ROOT,
                        new_session_id,
                        new_conversation,
                        activate=True,
                    )
                    new_snapshot = dict(new_conversation)
                sessions._invalidate_session_list_cache()
                directory_bridge.sync_conversation_record(new_snapshot)

                if after_create_session_hook is not None:
                    after_create_session_hook(new_session_id)

                # Step 2: Generate and persist the <= 2KB handoff archive.
                summary_text, source_status = collect_rotation_handoff_summary(
                    agent_id,
                    old_session_id,
                    project_root=sessions.PROJECT_ROOT,
                    latest_compression_summary=metrics.latest_compression_summary,
                    compression_unavailable=False,
                    list_dispatches=list_dispatches,
                    max_bytes=HANDOFF_MAX_BYTES,
                )
                handoff_payload = {
                    "schemaVersion": HANDOFF_SCHEMA_VERSION,
                    "agentId": agent_id,
                    "sessionId": new_session_id,
                    "previousSessionId": old_session_id,
                    "rotatedAt": rotated_at,
                    "reasons": list(decision.reasons),
                    "maxInjectTurns": max(1, int(handoff_inject_turns or DEFAULT_HANDOFF_INJECT_TURNS)),
                    "observedRunIds": [],
                    "summary": summary_text,
                    "sourceStatus": source_status,
                }
                save_session_handoff(sessions.PROJECT_ROOT, agent_id, handoff_payload)
                handoff_written = True

                if after_handoff_hook is not None:
                    after_handoff_hook(new_session_id)

                # Step 3: Atomically switch directSessionId and record bounded rotation metadata.
                existing_previous = old_metadata_before.get("previousDirectSessionIds")
                previous_ids = [
                    str(item).strip()
                    for item in (existing_previous if isinstance(existing_previous, list) else [])
                    if str(item).strip() and str(item).strip() != old_session_id
                ]
                previous_ids.append(old_session_id)
                previous_ids = previous_ids[-MAX_PREVIOUS_DIRECT_SESSION_IDS:]
                rotation_metadata = {
                    "previousDirectSessionIds": previous_ids,
                    "lastDirectSessionRotatedAt": rotated_at,
                    "directSessionRotation": {
                        "lastRotatedAt": rotated_at,
                        "previousSessionId": old_session_id,
                        "currentSessionId": new_session_id,
                        "reasons": list(decision.reasons),
                    },
                }
                directory.update_agent_instance(
                    agent_id,
                    direct_session_id=new_session_id,
                    metadata=rotation_metadata,
                )
                pointer_switched = True

                if after_pointer_switch_hook is not None:
                    after_pointer_switch_hook(new_session_id)

                # Step 4: Seal old session read-only and hidden from main list (NEVER delete).
                with sessions._CHAT_STATE_LOCK:
                    archived_old = copy.deepcopy(old_conversation_before)
                    _apply_rotation_archive_flags(
                        archived_old,
                        timestamp=rotated_at,
                        replacement_session_id=new_session_id,
                        directory=directory,
                    )
                    sessions.save_session_chat_state(
                        sessions.PROJECT_ROOT,
                        old_session_id,
                        archived_old,
                        activate=False,
                    )
                    archived_old_snapshot = dict(archived_old)
                old_archived = True
                _unpin_session_safely(old_session_id)
                directory_bridge.sync_conversation_record(archived_old_snapshot, touch_recency=False)
                directory_bridge.archive_directory_session_safe(old_session_id, wait=True)
                sessions._invalidate_session_list_cache()

                updated_agent = directory.get_agent(agent_id, include_archived=True)
                logger.info(
                    "assistant_session_rotated agent_id=%s old_session_id=%s new_session_id=%s reasons=%s",
                    agent_id,
                    old_session_id,
                    new_session_id,
                    ",".join(decision.reasons),
                )
                return {
                    "rotated": True,
                    "agentId": agent_id,
                    "previousSessionId": old_session_id,
                    "sessionId": new_session_id,
                    "rotatedAt": rotated_at,
                    "reasons": list(decision.reasons),
                    "decision": decision.to_dict(),
                    "handoffPath": str(handoff_path),
                    "sourceStatus": source_status,
                    "assistant": personal._project(updated_agent),
                }
            except Exception:
                # Roll back every post-creation step so the original session stays active and intact.
                if old_archived:
                    try:
                        with sessions._CHAT_STATE_LOCK:
                            sessions.save_session_chat_state(
                                sessions.PROJECT_ROOT,
                                old_session_id,
                                copy.deepcopy(old_conversation_before),
                                activate=True,
                            )
                        directory_bridge.sync_conversation_record(
                            old_conversation_before, touch_recency=False
                        )
                        sessions._invalidate_session_list_cache()
                    except Exception:
                        logger.warning(
                            "assistant session rotation rollback failed to restore old session row",
                            exc_info=True,
                        )
                if pointer_switched:
                    _restore_agent_metadata_on_rollback(
                        directory,
                        agent_id,
                        old_session_id=old_session_id,
                        old_metadata_before=old_metadata_before,
                    )
                if handoff_written:
                    _restore_handoff_file_on_rollback(handoff_path, previous_handoff_raw)
                if new_session_id:
                    try:
                        sessions._remove_replacement_direct_session_after_failed_agent_reset(
                            new_session_id,
                            agent_id=agent_id,
                            fallback_active_session_id=old_session_id,
                        )
                    except Exception:
                        logger.warning(
                            "assistant session rotation rollback failed to remove replacement session",
                            exc_info=True,
                        )
                    _cleanup_empty_new_session_workspace(
                        sessions.PROJECT_ROOT,
                        new_session_id,
                        existed_before=new_workspace_existed_before,
                    )
                raise
        finally:
            lock.release()


def maybe_rotate_personal_assistant_session_on_bootstrap(
    *,
    thresholds: RotationThresholds | None = None,
    list_dispatches: Callable[[], Sequence[Mapping[str, Any]]] | None = None,
    now: datetime | None = None,
    offline_migration: bool = False,
    enabled: bool | None = None,
) -> dict[str, Any]:
    """Best-effort bootstrap entry: rolls back and falls back to the existing session on error."""
    try:
        return rotate_personal_assistant_direct_session(
            thresholds=thresholds,
            list_dispatches=list_dispatches,
            now=now,
            offline_migration=offline_migration,
            enabled=enabled,
        )
    except Exception as exc:
        logger.warning(
            "assistant bootstrap session rotation failed and rolled back: %s",
            type(exc).__name__,
            exc_info=True,
        )
        return {
            "rotated": False,
            "reason": "rotation_failed",
            "rolledBack": True,
            "errorType": type(exc).__name__,
        }
