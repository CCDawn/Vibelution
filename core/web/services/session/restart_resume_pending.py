"""Marker for turns that a graceful restart interrupted.

A restart and an operator pressing stop both converge on the same terminal
``stopped`` work-run state, so startup recovery cannot tell them apart by
looking at the snapshot alone. ``shutdown_session_service`` records the turns
still running at shutdown time here, and the startup sweep consumes and clears
the marker, so it never outlives the restart that produced it.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Iterable, Literal

from core.infrastructure.atomic_io import atomic_write_json
from core.infrastructure.file_lock import cross_process_file_lock

MARKER_FILENAME = "restart-resume-pending.json"
MARKER_SCHEMA_VERSION = 1

_logger = logging.getLogger(__name__)


def marker_path_for_store(store: Any) -> Path | None:
    """Marker file living beside ``work_runs`` so both share one authority."""

    root = getattr(store, "root", None)
    if root is None:
        return None
    return Path(root).parent / MARKER_FILENAME


def record_pending_restart_resume(
    store: Any, entries: Iterable[dict[str, Any]], *, replace: bool = True
) -> None:
    """Replace a snapshot, or merge it with unresolved turns during shutdown."""

    _update_marker(store, entries, "replace" if replace else "append")


def append_pending_restart_resume(
    store: Any, entries: Iterable[dict[str, Any]]
) -> None:
    """Merge notifications from individual stops into the shutdown snapshot."""

    _update_marker(store, entries, "append")


def remove_pending_restart_resume(
    store: Any, entries: Iterable[dict[str, Any]]
) -> None:
    """Consume only the exact turns a recovery pass finished processing."""

    _update_marker(store, entries, "remove")


def _update_marker(
    store: Any, entries: Iterable[dict[str, Any]], action: Literal["replace", "append", "remove"],
) -> None:
    path = marker_path_for_store(store)
    if path is None:
        return
    changes: dict[str, set[str]] = {}
    for entry in entries or ():
        if not isinstance(entry, dict):
            continue
        session_id = str(entry.get("sessionId") or "").strip()
        turn_id = str(entry.get("turnId") or "").strip()
        if session_id and turn_id:
            changes.setdefault(session_id, set()).add(turn_id)
    if not changes and action != "replace":
        return

    # The runtime manager and the backend are separate processes. A late
    # shutdown snapshot must not overwrite another process's pending turns.
    try:
        with cross_process_file_lock(path, timeout=2.0):
            if action == "replace":
                pending = changes
            else:
                pending = _read_marker(path)
                changed = False
                for session_id, delta in changes.items():
                    before = pending.get(session_id, set())
                    after = before | delta if action == "append" else before - delta
                    if before == after:
                        continue
                    changed = True
                    if after:
                        pending[session_id] = after
                    else:
                        pending.pop(session_id, None)
                if not changed:
                    return
            if not pending:
                path.unlink(missing_ok=True)
                return
            atomic_write_json(path, {
                "schemaVersion": MARKER_SCHEMA_VERSION,
                "sessions": {key: sorted(ids) for key, ids in pending.items()},
            })
    except (OSError, ValueError) as exc:
        _logger.warning("Failed to %s restart-resume marker (%s).", action, type(exc).__name__)


def load_pending_restart_resume(store: Any) -> dict[str, set[str]]:
    """Session id -> interrupted turn ids; a missing or invalid marker is empty."""

    path = marker_path_for_store(store)
    if path is None:
        return {}
    try:
        return _read_marker(path)
    except (OSError, ValueError) as exc:
        _logger.warning("Restart-resume marker unreadable (%s); ignoring.", type(exc).__name__)
        return {}


def _read_marker(path: Path) -> dict[str, set[str]]:
    # Read-modify-write callers must distinguish absent from unreadable.
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(payload, dict) or payload.get("schemaVersion") != MARKER_SCHEMA_VERSION:
        raise ValueError("invalid restart-resume schema")
    sessions = payload.get("sessions")
    if not isinstance(sessions, dict):
        raise ValueError("invalid restart-resume sessions")
    result: dict[str, set[str]] = {}
    for session_id, turn_ids in sessions.items():
        normalized_session = str(session_id or "").strip()
        if not normalized_session or not isinstance(turn_ids, list):
            continue
        normalized_turns = {
            str(turn_id).strip() for turn_id in turn_ids if str(turn_id or "").strip()
        }
        if normalized_turns:
            result[normalized_session] = normalized_turns
    return result


def clear_pending_restart_resume(store: Any) -> None:
    """Drop the marker once the sweep has consumed it."""

    _update_marker(store, (), "replace")
