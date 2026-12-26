"""Small execution receipts, independent of goal acceptance and conversation status."""
from __future__ import annotations

from collections import Counter
from typing import Any

from core.chat.turn_journal import EVENT_TOOL_RESULT, EVENT_TURN_COMPLETED, load_latest_turn_events_for_preview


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
    for row in rows:
        turn_id = row.get("lastTurnTerminalTurnId")
        if not turn_id or row.get("activeTurnId") or row.get("status") not in {"ready", "completed", "idle"}:
            continue
        try:
            events, _, safe = load_latest_turn_events_for_preview(project_root, row["id"], limit=2)
            if not safe or not events:
                continue
            terminal = events[-1]
            if terminal.turn_id != turn_id or terminal.event_type != EVENT_TURN_COMPLETED:
                continue
            receipt = terminal.payload.get("toolReceipt")
            if isinstance(receipt, dict) and receipt and all(
                key in {"passed", "failed", "degraded", "unfinished", "checklistTotal"} and type(value) is int and 0 <= value <= 100000
                for key, value in receipt.items()
            ):
                row["toolReceipt"] = dict(receipt)
        except (OSError, ValueError, TypeError):
            continue
