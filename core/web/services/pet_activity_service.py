"""Read-only desktop-pet projection over shared session activity."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .activity_snapshot import get_activity_snapshot


def get_pet_activity(*, now: datetime | None = None) -> dict[str, Any]:
    activity = get_activity_snapshot(now=now).activity
    return {**activity, "animationState": _aggregate_animation_state(activity["aggregateTone"], activity["sessions"])}


def _aggregate_animation_state(aggregate_tone: str, rows: list[dict[str, Any]]) -> str:
    if aggregate_tone == "approval":
        return "waiting"
    if aggregate_tone == "error":
        return "alert"
    if aggregate_tone == "completed":
        return "celebrating"
    if aggregate_tone == "running":
        running = next((row for row in rows if row.get("tone") == "running"), None)
        return str((running or {}).get("phase") or "thinking")
    return "idle"
