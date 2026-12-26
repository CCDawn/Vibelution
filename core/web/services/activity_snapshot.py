"""Shared read-only activity snapshot over native Session and WorkRun authorities."""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from core.chat.session_activity import SESSION_ACTIVITY_CONTRACT, activity_outcome, resolve_session_activity
from core.chat.turn_journal import EVENT_TURN_COMPLETED, TERMINAL_EVENTS, load_latest_turn_events_for_preview
from core.runtime_manager.work_run_status import resolve_work_run_activity, work_run_has_execution

from . import session_service
from .session import directory_bridge
from .session.timebase import parse_timestamp_utc
from .session.tool_approvals import list_tool_approval_requests

_COMPLETION_PULSE_SECONDS = 15.0
# Cover the 30s attention cache and the following foreground poll. The
# notification ledger deduplicates by terminal turn, never by this window.
_NOTIFICATION_WINDOW_SECONDS = 60.0
_ERROR_ATTENTION_SECONDS = 300.0
_TONE_PRIORITY = {"approval": 0, "error": 1, "running": 2, "completed": 3, "idle": 4}
_COMPLETION_RECEIPT_LIMIT = 1024
_COMPLETION_RECEIPTS_LOCK = threading.Lock()
_COMPLETION_RECEIPTS: OrderedDict[tuple[str, str], tuple[str, dict[str, str]]] = OrderedDict()


@dataclass(slots=True)
class ActivitySnapshot:
    """One read of the native inputs shared by desktop-pet and workbench activity."""

    sessions: list[dict[str, Any]]
    work_run_summary: dict[str, Any]
    activity: dict[str, Any]


def _completion_candidates() -> list[dict[str, Any]]:
    """A notification poll must not build or repair the full session list."""
    cached = session_service._get_session_list_cache(
        now=session_service._perf_counter(),
        signature=(session_service._session_list_source_signature(), False),
    )
    if cached is not None:
        return cached[0]
    # On a cold read use the recent directory page, without a full-list fallback.
    page = directory_bridge.query_session_summaries(limit=100, sort="updatedAt_desc")
    return (page or {}).get("items") or []


def get_activity_snapshot(
    *,
    now: datetime | None = None,
    view: Literal["overview", "completions", "all"] = "all",
) -> ActivitySnapshot:
    """Read Session and WorkRun authorities once and project the shared activity state."""

    observed_at = _as_utc(now or datetime.now(timezone.utc))
    source = _completion_candidates() if view == "completions" else session_service.list_sessions()
    sessions = [row for row in source if isinstance(row, dict) and row.get("id")]
    if view == "completions":
        sessions = [row for row in sessions if row.get("lastTurnTerminalTurnId")
                    and resolve_session_activity(row)["outcome"] == "completed"]
        if not sessions:
            return ActivitySnapshot([], {}, {"sessions": []})
    elif view == "all":
        _prune_completion_receipts({(str(session_service.PROJECT_ROOT), row["id"]) for row in sessions})
    raw_summary = session_service.load_chat_turn_work_run_summary()
    work_run_summary = raw_summary if isinstance(raw_summary, dict) else {}
    active_items = work_run_summary.get("activeItems") or []
    live_by_session = {
        session_id: item
        for item in active_items
        if isinstance(item, dict)
        and work_run_has_execution(item)
        and (session_id := str(item.get("sessionId") or "").strip())
    }

    rows: list[dict[str, Any]] = []
    for session in sessions:
        session_id = str(session.get("id") or "").strip()
        live_item = live_by_session.get(session_id)
        needs_approval = bool(list_tool_approval_requests(session_id, status="pending"))
        completion = (
            _completion_receipt(session)
            if view != "overview"
            and not live_item
            and not needs_approval
            and resolve_session_activity(session)["outcome"] == "completed"
            else {}
        )
        live_activity = resolve_work_run_activity(live_item) if live_item else None
        activity_source = {
            **session,
            "status": live_activity["execution"],
            "currentPhase": live_activity["phase"],
        } if live_activity else session
        tone = _resolve_tone(
            activity_source,
            runtime_running=live_item is not None,
            needs_approval=needs_approval,
            now=observed_at,
            completion_at=completion.get("completedAt", ""),
            completion_window=_NOTIFICATION_WINDOW_SECONDS if view == "completions" else _COMPLETION_PULSE_SECONDS,
        )
        if tone == "idle":
            continue
        phase = _resolve_phase(session, live_item=live_item, tone=tone)
        updated_at = str(session.get("updatedAt") or session.get("lastActive") or "").strip()
        parsed_updated = _parse_timestamp(updated_at)
        rows.append(
            {
                "sessionId": session_id,
                "title": _safe_session_title(
                    session.get("title"),
                    session_id=session_id,
                    agent_name=session.get("agentDisplayName"),
                ),
                "agentId": str(session.get("agentId") or "").strip(),
                "agentDisplayName": _normalize_display_text(session.get("agentDisplayName"), limit=48),
                "tone": tone,
                "phase": phase,
                "updatedAt": updated_at,
                **(completion if tone == "completed" else {}),
                "_updatedSort": parsed_updated.timestamp() if parsed_updated is not None else 0.0,
            }
        )

    def needs_attention(row: dict[str, Any]) -> bool:
        if row["tone"] == "approval":
            return True
        age = observed_at.timestamp() - float(row["_updatedSort"])
        return row["tone"] == "error" and 0 <= age <= _ERROR_ATTENTION_SECONDS

    rows.sort(key=lambda item: float(item["_updatedSort"]), reverse=True)
    rows.sort(key=lambda item: 4 if item["tone"] == "error" and not needs_attention(item)
              else _TONE_PRIORITY[str(item["tone"])])
    attention_count = sum(1 for row in rows if needs_attention(row))
    current_rows = [row for row in rows if row["tone"] != "error" or needs_attention(row)]
    for row in rows:
        row.pop("_updatedSort", None)

    aggregate_tone = str(current_rows[0]["tone"]) if current_rows else "idle"
    activity = {
        "schemaVersion": 1,
        "aggregateTone": aggregate_tone,
        "activeCount": sum(1 for row in rows if row["tone"] in {"approval", "running"}),
        "attentionCount": attention_count,
        "generatedAt": observed_at.isoformat(),
        "sessions": rows,
    }
    return ActivitySnapshot(
        sessions=sessions,
        work_run_summary=work_run_summary,
        activity=activity,
    )


def _resolve_tone(
    session: dict[str, Any],
    *,
    runtime_running: bool,
    needs_approval: bool,
    now: datetime,
    completion_at: str = "",
    completion_window: float = _COMPLETION_PULSE_SECONDS,
) -> str:
    if needs_approval:
        return "approval"
    # This summary reconciles stale chat-turn work runs before returning them,
    # so a remaining active item is the live authority when the persisted
    # Session projection still says ready from the previous turn.
    state = resolve_session_activity(session, runtime_running=runtime_running, authoritative_runtime=True)
    if state["execution"] in SESSION_ACTIVITY_CONTRACT["policy"]["outputExecutions"]:
        return "running"
    if state["outcome"] == "failed":
        return "error"
    if state["outcome"] == "completed" and _is_recent_completion(completion_at, now=now, window=completion_window):
        return "completed"
    return "idle"


def _resolve_phase(
    session: dict[str, Any],
    *,
    live_item: dict[str, Any] | None,
    tone: str,
) -> str:
    if tone == "approval":
        return "waiting"
    if tone == "error":
        return "error"
    if tone == "completed":
        return "completed"
    # A WorkRun may only carry execution status. Fill phase from another phase,
    # never from its status or the previous Turn's outcome.
    phase = resolve_session_activity(live_item or {})["phase"] or resolve_session_activity(session)["phase"]
    if phase == "editing":
        return "tooling"
    if phase in {"verifying", "tooling", "reading", "answering"}:
        return phase
    return "thinking"


def _prune_completion_receipts(visible_keys: set[tuple[str, str]]) -> None:
    with _COMPLETION_RECEIPTS_LOCK:
        for key in list(_COMPLETION_RECEIPTS):
            if key not in visible_keys:
                _COMPLETION_RECEIPTS.pop(key, None)
        while len(_COMPLETION_RECEIPTS) > _COMPLETION_RECEIPT_LIMIT:
            _COMPLETION_RECEIPTS.popitem(last=False)


def _completion_receipt(session: dict[str, Any]) -> dict[str, str]:
    """Read the named Turn's terminal receipt; directory recency is not completion."""
    session_id = str(session.get("id") or "").strip()
    turn_id = str(session.get("lastTurnTerminalTurnId") or "").strip()
    if not session_id or not turn_id:
        return {}
    key = (str(session_service.PROJECT_ROOT), session_id)
    with _COMPLETION_RECEIPTS_LOCK:
        cached = _COMPLETION_RECEIPTS.get(key)
        if cached:
            if cached[0] == turn_id:
                _COMPLETION_RECEIPTS.move_to_end(key)
                return dict(cached[1])
            _COMPLETION_RECEIPTS.pop(key, None)
    try:
        events = _read_completion_events(session_id)
    except Exception:
        return {}
    for event in reversed(events):
        if event.turn_id != turn_id or event.event_type not in TERMINAL_EVENTS:
            continue
        if event.event_type != EVENT_TURN_COMPLETED or activity_outcome(event.status) != "completed":
            return {}
        timestamp = str(event.timestamp or "").strip()
        if not _parse_timestamp(timestamp):
            return {}
        receipt = {"completionIdentity": turn_id, "completedAt": timestamp}
        with _COMPLETION_RECEIPTS_LOCK:
            _COMPLETION_RECEIPTS[key] = (turn_id, receipt)
            _COMPLETION_RECEIPTS.move_to_end(key)
            while len(_COMPLETION_RECEIPTS) > _COMPLETION_RECEIPT_LIMIT:
                _COMPLETION_RECEIPTS.popitem(last=False)
        return dict(receipt)
    return {}


def _read_completion_events(session_id: str) -> list[Any]:
    # The named latest terminal is at the Journal tail. Read a bounded slice;
    # never replay full historical transcripts for an activity poll. A missing
    # receipt stays silent and is not cached, so a later poll can recover.
    events, _, _ = load_latest_turn_events_for_preview(
        session_service.PROJECT_ROOT, session_id, limit=128,
    )
    return events


def _is_recent_completion(completed_at: str, *, now: datetime, window: float = _COMPLETION_PULSE_SECONDS) -> bool:
    timestamp = _parse_timestamp(completed_at)
    if timestamp is None:
        return False
    age_seconds = (now - timestamp).total_seconds()
    return 0 <= age_seconds <= window


def _parse_timestamp(value: Any) -> datetime | None:
    return parse_timestamp_utc(value)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _safe_session_title(raw: Any, *, session_id: str, agent_name: Any) -> str:
    text = _normalize_display_text(raw, limit=160)
    text = re.sub(r"[A-Za-z]:\\[^\s]+", " ", text)
    text = re.sub(r"\\\\[^\s]+", " ", text)
    text = re.sub(r"(?:^|[\s(])/(?:Users|home|tmp|var|etc|opt)[^\s]*", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}\b", " ", text)
    text = _normalize_display_text(text, limit=48)
    if text:
        return text
    safe_agent_name = _normalize_display_text(agent_name, limit=32)
    if safe_agent_name:
        return f"{safe_agent_name} 的会话"
    short_id = session_id.removeprefix("session-")[:8]
    return f"会话 {short_id}" if short_id else "当前会话"


def safe_session_title(raw: Any, *, session_id: str, agent_name: Any) -> str:
    """Public wrapper shared by activity consumers that project session titles."""
    return _safe_session_title(raw, session_id=session_id, agent_name=agent_name)


def _normalize_display_text(value: Any, *, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) > limit:
        return f"{text[: limit - 1]}…"
    return text
