"""Small execution receipts, independent of goal acceptance and conversation status."""
from __future__ import annotations

import os
import threading
import time
from collections import Counter, OrderedDict
from typing import Any

from core.chat.turn_journal import EVENT_TOOL_RESULT, EVENT_TURN_COMPLETED, load_latest_turn_events_for_preview

TOOL_RECEIPT_CACHE_TTL_SECONDS = 30.0
TOOL_RECEIPT_CACHE_MAX_ENTRIES = 256
_TOOL_RECEIPT_KEYS = frozenset({"passed", "failed", "degraded", "unfinished", "checklistTotal"})
_TOOL_RECEIPT_CACHE_LOCK = threading.Lock()
# One settled head per project and session. Identity also includes agent and turn.
_TOOL_RECEIPT_CACHE: OrderedDict[
    tuple[str, str], tuple[tuple[str, str], float, dict[str, int]]
] = OrderedDict()


def _monotonic_now() -> float:
    return time.monotonic()


def _reset_tool_receipt_cache_for_tests() -> None:
    with _TOOL_RECEIPT_CACHE_LOCK:
        _TOOL_RECEIPT_CACHE.clear()


def _validated_tool_receipt(value: Any) -> dict[str, int] | None:
    if not isinstance(value, dict) or not value:
        return None
    if not all(
        key in _TOOL_RECEIPT_KEYS and type(count) is int and 0 <= count <= 100000
        for key, count in value.items()
    ):
        return None
    return dict(value)


def tool_receipt(events, turn_id: str, calls: list[dict[str, Any]]) -> dict[str, int]:
    """Prefer original tool events to truncated summaries; never persist arguments here."""
    by_id = {}
    for event in events:
        if event.turn_id == turn_id and event.event_type == EVENT_TOOL_RESULT:
            item = event.payload.get("toolCall") or event.payload.get("tool_call")
            if isinstance(item, dict):
                by_id[str(item.get("callId") or event.event_id)] = item
    journal_present = bool(by_id)
    for i, item in enumerate(calls):
        if isinstance(item, dict) and (item.get("callId") or not journal_present):
            by_id.setdefault(str(item.get("callId") or i), item)
    counts = Counter()
    for item in by_id.values():
        semantic = str(item.get("semanticStatus") or "").lower()
        status = str(item.get("status") or "").lower()
        if semantic in {"degraded", "partial", "fallback"} or status == "degraded":
            counts["degraded"] += 1
        elif item.get("timedOut") or item.get("failureClass") or item.get("error") or status not in {"done", "completed", "success", "succeeded"}:
            counts["failed"] += 1
        elif semantic not in {"", "ok", "completed", "success", "succeeded", "done", "finished"}:
            counts["failed"] += 1
        else:
            counts["passed"] += 1
            if item.get("name") == "todo_write":
                from tools.todo_tools import _coerce_todo_items

                args = item.get("arguments")
                if isinstance(args, dict):
                    todos, error = _coerce_todo_items(args.get("todos"))
                    if not error:
                        counts.pop("unfinished", None)
                        counts.pop("checklistTotal", None)
                        if todos:
                            counts["checklistTotal"] = len(todos)
                        remaining = sum(todo["status"] != "completed" for todo in todos)
                        if remaining:
                            counts["unfinished"] = remaining
    return dict(counts)


def attach_tool_receipts(rows: list[dict], project_root) -> None:
    """Opt-in on notification panel open. Only expose validated counts for the exact settled head."""
    root = os.path.normcase(os.path.realpath(os.fsdecode(project_root or ".")))
    now = _monotonic_now()
    for row in rows:
        if not isinstance(row, dict):
            continue
        row.pop("toolReceipt", None)
        session_id = str(row.get("id") or "").strip()
        if not session_id:
            continue
        key = (root, session_id)
        turn_id = str(row.get("lastTurnTerminalTurnId") or "").strip()
        head = (str(row.get("agentId") or ""), turn_id)
        with _TOOL_RECEIPT_CACHE_LOCK:
            cached = _TOOL_RECEIPT_CACHE.pop(key, None)
            if not turn_id or row.get("activeTurnId") or row.get("status") not in {"ready", "completed", "idle"}:
                continue
            if cached and cached[0] == head and now < cached[1]:
                _TOOL_RECEIPT_CACHE[key] = cached
                row["toolReceipt"] = dict(cached[2])
                continue
        # Never hold the process-wide lock during journal I/O.
        try:
            events, _, safe = load_latest_turn_events_for_preview(project_root, session_id, limit=2)
            if not safe or not events:
                continue
            terminal = events[-1]
            if terminal.turn_id != turn_id or terminal.event_type != EVENT_TURN_COMPLETED:
                continue
            receipt = _validated_tool_receipt(terminal.payload.get("toolReceipt"))
        except (OSError, ValueError, TypeError):
            continue
        if receipt is None:
            continue
        with _TOOL_RECEIPT_CACHE_LOCK:
            _TOOL_RECEIPT_CACHE[key] = (head, now + TOOL_RECEIPT_CACHE_TTL_SECONDS, receipt)
            while len(_TOOL_RECEIPT_CACHE) > TOOL_RECEIPT_CACHE_MAX_ENTRIES:
                _TOOL_RECEIPT_CACHE.popitem(last=False)
        row["toolReceipt"] = dict(receipt)
