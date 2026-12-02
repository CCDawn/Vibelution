"""Persisted restart intents coordinated by the runtime manager."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.infrastructure.atomic_io import atomic_write_json

from .constants import EVENTS_PATH, RESTART_INTENTS_DIR, ensure_runtime_manager_dirs
from .scene_logging import append_runtime_manager_file_event, record_runtime_manager_scene_event, truncate_event_text

# Mirrors DEFERRED_RESTART_INTENT_MAX_AGE_MS in
# desktop/electron/src/lifecycle/deferredRestartIntents.ts: a pending intent
# older than 7 days has lost its "restart when the active work ends" promise
# and must be settled expired instead of fired.
DEFERRED_RESTART_INTENT_MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000
# Mirrors the shared deferred-restart intent contract: once the Electron-side
# retry loop has recorded failureCount >= 3 the request stays failed and must
# not be executed again by any fulfilment owner.
DEFERRED_RESTART_INTENT_MAX_FAILURE_COUNT = 3
# Must stay above Electron's MAIN_LINE_COMMAND_DEADLINE_MS (900_000 ms,
# desktop/electron/src/process/workbenchLifecycle.ts): a claim still inside
# that window belongs to a live fulfilment pass, so only claims outliving it
# are treated as abandoned by their fulfilment owner.
DEFERRED_RESTART_CLAIMED_STALE_MS = 20 * 60 * 1000


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def create_restart_intent(
    target: str,
    *,
    reason: str = "",
    source_command_id: str = "",
    requested_by: str = "unknown",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a durable intent that a supervisor loop can fulfil later."""

    ensure_runtime_manager_dirs()
    created_at = now_iso()
    intent = {
        "intentId": f"intent_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid4().hex[:8]}",
        "target": str(target or "").strip(),
        "reason": str(reason or "").strip(),
        "requestedBy": str(requested_by or "unknown").strip() or "unknown",
        "sourceCommandId": str(source_command_id or "").strip(),
        "status": "pending",
        "createdAt": created_at,
        "updatedAt": created_at,
        "attempts": 0,
        "failureCount": 0,
        "lastError": "",
        "nextAllowedAt": "",
        "payload": payload or {},
    }
    _write_intent(intent)
    _append_restart_event(
        "restart.intent.created",
        {
            "intentId": intent["intentId"],
            "target": intent["target"],
            "reason": truncate_event_text(intent["reason"], limit=240),
            "requestedBy": intent["requestedBy"],
            "sourceCommandId": intent["sourceCommandId"],
        },
    )
    return intent


def list_pending_restart_intents(*, target: str = "") -> list[dict[str, Any]]:
    ensure_runtime_manager_dirs()
    intents: list[dict[str, Any]] = []
    for path in sorted(RESTART_INTENTS_DIR.glob("*.json")):
        intent = _read_intent(path)
        if not intent or str(intent.get("status") or "") != "pending":
            continue
        if target and str(intent.get("target") or "") != target:
            continue
        intents.append(intent)
    return intents


def claim_next_restart_intent(
    *,
    target: str = "",
    expire_after_ms: int = 0,
    max_failure_count: int = 0,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Claim the oldest claimable pending intent for ``target``.

    Optional gates (used by the daemon's deferred ``workbench_restart``
    fulfilment only; the default keeps the historical behaviour for other
    callers, including ``self_evolution_run``):
    - ``expire_after_ms``: settle pending intents older than this (``createdAt``
      distance) as ``expired`` instead of claiming them;
    - ``max_failure_count``: settle pending intents whose ``failureCount``
      reached this limit as ``failed`` instead of claiming them;
    - a future ``nextAllowedAt`` is always honoured: such intents are skipped
      untouched until their retry window opens.
    """

    intents = list_pending_restart_intents(target=target)
    if not intents:
        return None
    intents = _filter_claimable_intents(
        intents,
        expire_after_ms=expire_after_ms,
        max_failure_count=max_failure_count,
        now=now or datetime.now(timezone.utc),
    )
    if not intents:
        return None
    intent = intents[0]
    intent["status"] = "claimed"
    intent["updatedAt"] = now_iso()
    intent["attempts"] = max(0, int(intent.get("attempts") or 0)) + 1
    _write_intent(intent)
    _append_restart_event(
        "restart.intent.claimed",
        {
            "intentId": str(intent.get("intentId") or ""),
            "target": str(intent.get("target") or ""),
            "attempts": int(intent.get("attempts") or 0),
        },
    )
    return intent


def _filter_claimable_intents(
    intents: list[dict[str, Any]],
    *,
    expire_after_ms: int,
    max_failure_count: int,
    now: datetime,
) -> list[dict[str, Any]]:
    """Drop intents that must not be claimed right now, settling terminal ones."""

    claimable: list[dict[str, Any]] = []
    for intent in intents:
        created_at = _parse_intent_timestamp(intent.get("createdAt"))
        if expire_after_ms > 0 and created_at is not None:
            if (now - created_at).total_seconds() * 1000.0 > expire_after_ms:
                _settle_restart_intent(
                    intent,
                    status="expired",
                    message="Pending deferred restart expired without restarting the workbench.",
                    event_code="restart.intent.expired",
                )
                continue
        # nextAllowedAt is part of the shared intent contract (Electron writes
        # it after a rejected attempt); an empty or unparseable value stays
        # immediately claimable.
        next_allowed_at = _parse_intent_timestamp(intent.get("nextAllowedAt"))
        if next_allowed_at is not None and next_allowed_at > now:
            continue
        if max_failure_count > 0 and _intent_int(intent.get("failureCount")) >= max_failure_count:
            _settle_restart_intent(
                intent,
                status="failed",
                message=(
                    f"Deferred restart reached the failure limit ({max_failure_count}) "
                    "without restarting the workbench."
                ),
                event_code="restart.intent.failed",
            )
            continue
        claimable.append(intent)
    return claimable


def _settle_restart_intent(
    intent: dict[str, Any],
    *,
    status: str,
    message: str,
    event_code: str,
) -> None:
    """Persist a terminal intent state without loading it again by id."""

    intent["status"] = status
    intent["updatedAt"] = now_iso()
    if message:
        intent["message"] = truncate_event_text(message, limit=500)
    _write_intent(intent)
    _append_restart_event(
        event_code,
        {
            "intentId": str(intent.get("intentId") or ""),
            "target": str(intent.get("target") or ""),
            "status": status,
            "message": truncate_event_text(message, limit=240),
        },
    )


def _parse_intent_timestamp(value: object) -> datetime | None:
    """Parse an intent ISO 8601 timestamp; missing or invalid values return None."""

    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _intent_int(value: object) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def settle_stale_claimed_restart_intents(
    *,
    stale_after_ms: int = DEFERRED_RESTART_CLAIMED_STALE_MS,
    now: datetime | None = None,
) -> list[str]:
    """Settle ``workbench_restart`` claims abandoned by a dead fulfilment owner.

    Neither the pending scan (``list_pending_restart_intents``) nor Electron's
    terminal prune touches claimed files, so a claimant that exits between
    claiming and settling would leave the intent claimed forever: never
    fulfilled, never expired. Claims inside ``stale_after_ms`` stay untouched
    because an in-flight Electron main-line command can legitimately hold one
    (its deadline is below this threshold), and ``self_evolution_run`` claims
    keep their own fulfilment semantics. ``updatedAt`` anchors the age; a
    missing or unparsable value falls back to ``createdAt``, and an intent
    with neither is left alone.
    """

    settled: list[str] = []
    current = now or datetime.now(timezone.utc)
    for path in sorted(RESTART_INTENTS_DIR.glob("*.json")):
        intent = _read_intent(path)
        if not intent or str(intent.get("status") or "") != "claimed":
            continue
        if str(intent.get("target") or "") != "workbench_restart":
            continue
        reference = _parse_intent_timestamp(intent.get("updatedAt")) or _parse_intent_timestamp(
            intent.get("createdAt")
        )
        if reference is None:
            continue
        if (current - reference).total_seconds() * 1000.0 <= stale_after_ms:
            continue
        _settle_restart_intent(
            intent,
            status="failed",
            message="认领后超过 20 分钟未落定，履行者可能已退出。",
            event_code="restart.intent.failed",
        )
        settled.append(str(intent.get("intentId") or ""))
    return settled


def complete_restart_intent(intent_id: str, *, status: str = "completed", message: str = "") -> dict[str, Any]:
    intent = load_restart_intent(intent_id)
    if not intent:
        return {}
    intent["status"] = str(status or "completed").strip() or "completed"
    intent["updatedAt"] = now_iso()
    if message:
        intent["message"] = truncate_event_text(message, limit=500)
    _write_intent(intent)
    _append_restart_event(
        "restart.intent.completed" if intent["status"] == "completed" else "restart.intent.failed",
        {
            "intentId": str(intent.get("intentId") or ""),
            "target": str(intent.get("target") or ""),
            "status": str(intent.get("status") or ""),
            "message": truncate_event_text(message, limit=240),
        },
    )
    return intent


def load_restart_intent(intent_id: str) -> dict[str, Any]:
    normalized = str(intent_id or "").strip()
    if not normalized:
        return {}
    return _read_intent(RESTART_INTENTS_DIR / f"{normalized}.json")


def _write_intent(intent: dict[str, Any]) -> None:
    intent_id = str(intent.get("intentId") or "").strip()
    if not intent_id:
        raise ValueError("restart intent requires intentId")
    _atomic_write_json(RESTART_INTENTS_DIR / f"{intent_id}.json", intent)


def _read_intent(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    ensure_runtime_manager_dirs()
    atomic_write_json(path, payload)


def _append_restart_event(event_type: str, payload: dict[str, Any]) -> None:
    event_at = append_runtime_manager_file_event(
        event_type,
        payload,
        events_path=EVENTS_PATH,
        ensure_dirs=ensure_runtime_manager_dirs,
        suppress_io_errors=True,
    )
    record_runtime_manager_scene_event(event_type, payload, phase="restart", occurred_at=event_at)
