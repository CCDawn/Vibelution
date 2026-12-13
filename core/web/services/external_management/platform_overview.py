"""Server-side read-only aggregator for the Launcher assistant platform overview.

Aggregates inventory counts, layered code freshness, LLM usage (24h/7d by
provider), recent runtime scene errors, and dispatch/approval counts in one
bounded response. Every sub-source degrades independently without mutating,
initializing, or repairing native state.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from core.infrastructure.developer_sandbox import formal_workspace_path
from core.logging.value_redaction import redact_sensitive_text

from .platform_overview_contracts import (
    OVERVIEW_MAX_CHARS,
    OVERVIEW_SECTIONS,
    PlatformOverviewQuery,
    PlatformOverviewResponse,
)
from .state_snapshot import ExistingStateSnapshot

_TOP_ERROR_CODES_LIMIT = 10
_TOP_PROVIDERS_LIMIT = 12
_LIVE_RUNTIME_OPERATIONS_LIMIT = 200

# Single-entry short-TTL cache for the scene event scan: two overview calls in
# one assistant turn reuse the same bounded read instead of rescanning every
# recent scene timeline. Keyed by project root + window hours so consecutive
# calls within the 3s TTL hit despite wall-clock progression while a different
# time window misses; the newest entry always wins.
_SCENE_EVENT_CACHE_TTL_SECONDS = 3.0
_SCENE_EVENT_CACHE_LOCK = threading.Lock()
_SCENE_EVENT_CACHE: dict[tuple[str, int], dict[str, Any]] = {}


def _scene_event_cache_key(project_root: Path, max_hours: int) -> tuple[str, int]:
    try:
        root_key = os.path.normcase(str(project_root.resolve()))
    except OSError:
        root_key = os.path.normcase(str(project_root))
    return (root_key, int(max_hours))


def _scan_scene_events(project_root: Path, *, max_hours: int, now: datetime) -> tuple[list[dict[str, Any]], int, bool]:
    """Read bounded recent scene events through the public facade, with a 3s cache."""
    from core.web.services import runtime_scene_service

    cutoff = now - timedelta(hours=max_hours)
    cache_key = _scene_event_cache_key(project_root, max_hours)
    with _SCENE_EVENT_CACHE_LOCK:
        cached = _SCENE_EVENT_CACHE.get(cache_key)
        if cached is not None and (time.monotonic() - cached["at"]) < _SCENE_EVENT_CACHE_TTL_SECONDS:
            return list(cached["events"]), cached["scenes_scanned"], cached["available"]

    try:
        payload = runtime_scene_service.read_recent_scene_events(
            project_root,
            since=cutoff,
            max_scenes=10,
            max_events_per_scene=2000,
        )
    except Exception:  # noqa: BLE001 -- degraded availability, never a crash
        payload = {"available": False, "scenesScanned": 0, "events": []}
    events = payload.get("events") if isinstance(payload.get("events"), list) else []
    scenes_scanned = payload.get("scenesScanned") if isinstance(payload.get("scenesScanned"), int) else 0
    available = payload.get("available") is True
    with _SCENE_EVENT_CACHE_LOCK:
        _SCENE_EVENT_CACHE.clear()
        _SCENE_EVENT_CACHE[cache_key] = {
            "at": time.monotonic(),
            "events": list(events),
            "scenes_scanned": scenes_scanned,
            "available": available,
        }
    return list(events), scenes_scanned, available


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_datetime(value: Any) -> datetime | None:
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
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _safe_code(value: Any, *, max_len: int = 80) -> str:
    cleaned = redact_sensitive_text(str(value or "").strip())
    cleaned = "".join(ch for ch in cleaned if ch.isprintable()).strip()
    return cleaned[:max_len]


def _classify_error_category(code: str) -> str:
    lowered = code.casefold()
    if lowered.startswith("llm.") or "model" in lowered or "provider" in lowered:
        return "llm"
    if "lifecycle" in lowered or "startup" in lowered or "restart" in lowered or "launcher" in lowered or "backend" in lowered:
        return "lifecycle"
    if "dispatch" in lowered or "external_agent" in lowered or "external_task" in lowered:
        return "dispatch"
    if lowered.startswith("tool.") or "tool_" in lowered:
        return "tool"
    if lowered.startswith("session.") or lowered.startswith("turn."):
        return "session"
    return "other"


def _collect_agents_count(project_root: Path, directory: Any) -> dict[str, Any]:
    try:
        snapshot = ExistingStateSnapshot(project_root, directory)
        payload = snapshot.read_json(snapshot.path("agents", "agents.json"), strict=True)
        rows = payload.get("agents")
        if not isinstance(rows, list):
            raise ValueError("Invalid agents payload")
        by_status = {"active": 0, "archived": 0, "other": 0}
        for row in rows:
            if not isinstance(row, dict):
                continue
            status = str(row.get("status") or "").strip().lower()
            if status == "active":
                by_status["active"] += 1
            elif status == "archived":
                by_status["archived"] += 1
            else:
                by_status["other"] += 1
        return {
            "available": True,
            "total": sum(by_status.values()),
            "byStatus": by_status,
        }
    except Exception:  # noqa: BLE001
        return {"available": False, "reason": "agents_unavailable"}


def _collect_teams_count(project_root: Path, directory: Any) -> dict[str, Any]:
    try:
        snapshot = ExistingStateSnapshot(project_root, directory)
        payload = snapshot.read_json(snapshot.path("teams", "teams.json"), strict=True)
        rows = payload.get("teams")
        if not isinstance(rows, list):
            raise ValueError("Invalid teams payload")
        active = 0
        archived = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("status") or "").strip().lower() == "archived" or row.get("archived") is True:
                archived += 1
            else:
                active += 1
        return {"available": True, "total": active + archived, "active": active, "archived": archived}
    except Exception:  # noqa: BLE001
        return {"available": False, "reason": "teams_unavailable"}


def _collect_rooms_count(project_root: Path, directory: Any) -> dict[str, Any]:
    try:
        snapshot = ExistingStateSnapshot(project_root, directory)
        room_path = formal_workspace_path(project_root, "chat_rooms", "chat_rooms.json")
        payload = snapshot.read_json(room_path, strict=True)
        rows = payload.get("rooms")
        if not isinstance(rows, list):
            raise ValueError("Invalid rooms payload")
        active = 0
        archived = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("status") or "").strip().lower() == "archived" or row.get("archived") is True:
                archived += 1
            else:
                active += 1
        return {"available": True, "total": active + archived, "active": active, "archived": archived}
    except Exception:  # noqa: BLE001
        return {"available": False, "reason": "rooms_unavailable"}


def _collect_project_instances_count() -> dict[str, Any]:
    try:
        from core.runtime_manager import instances_registry

        entries = instances_registry.list_instances()
        if not isinstance(entries, list):
            raise ValueError("Invalid instances registry")
        running = 0
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            status = str(entry.get("status") or entry.get("state") or "").strip().lower()
            pid = entry.get("pid") or entry.get("backendPid") or entry.get("backend_pid")
            if status in {"running", "active", "ready", "healthy", "starting"} or (isinstance(pid, int) and pid > 0):
                running += 1
        return {"available": True, "total": len(entries), "running": running}
    except Exception:  # noqa: BLE001
        return {"available": False, "reason": "instances_unavailable"}


_FOLLOW_UP_STATUSES = frozenset({
    "blocked", "waiting", "waiting_human", "awaiting_approval", "reconciliation_required",
    "needs_continue", "paused_limit", "stop_unconfirmed",
})


def _collect_active_operations_count(gateway: Any) -> dict[str, Any]:
    """Count active runtime operations by kind without full journal-directory scans.

    Approximation: ``session_turn`` and ``session_queue`` are read once via
    ``read_session_runtime_inventory(..., include_journal=False)`` (live
    controller/scheduler + persisted queue metadata, bounded to 200 rows)
    rather than walking up to 10,000 historical turn-journal directories on
    disk; historical journal-only turns are not counted here.
    """
    from core.web.services import session_service

    from . import runtime_operations

    by_kind: dict[str, int] = {}
    attention: dict[str, int] = {}
    complete: set[str] = set()

    def count(kind, rows, sources):
        if not any(source.get("state") in {"available", "partial"} for source in sources):
            return
        active = waiting = 0
        full = all(source.get("state") == "available" and source.get("complete") is True for source in sources)
        for row in rows:
            status = row.get("status") if isinstance(row, dict) else None
            if not isinstance(status, str) or status in {"", "unknown"}:
                full = False
                continue
            if status in _FOLLOW_UP_STATUSES:
                waiting += 1
            if status not in {"idle", "empty"} and not runtime_operations.is_terminal(kind, status):
                active += 1
        by_kind[kind] = active
        if waiting:
            attention[kind] = waiting
        if full:
            complete.add(kind)

    try:
        session_obs = session_service.read_session_runtime_inventory(
            gateway.project_root, max_rows=_LIVE_RUNTIME_OPERATIONS_LIMIT, include_journal=False,
        )
        coverage = {item["source"]: item for item in session_obs["sourceCoverage"] if isinstance(item, dict)}
        count("session_turn", session_obs["turns"], [coverage.get(src, {}) for src in ("running_controller", "scheduler")])
        count("session_queue", session_obs["queues"], [coverage.get("persisted_queue", {})])
    except Exception:  # noqa: BLE001 -- still collect independent runtime owners
        pass

    for kind in runtime_operations.KINDS:
        if kind in {"session_turn", "session_queue"}:
            continue
        try:
            rows, source = runtime_operations._snapshot(gateway, kind)
            count(kind, rows, [source])
        except Exception:  # noqa: BLE001
            continue

    if not by_kind:
        return {"available": False, "reason": "operations_unavailable"}
    incomplete = sorted(set(runtime_operations.KINDS) - complete)
    return {
        "available": True,
        "partial": bool(incomplete),
        "incompleteKinds": incomplete,
        "total": sum(by_kind.values()),
        "byKind": {k: v for k, v in sorted(by_kind.items()) if v > 0},
        "attentionByKind": dict(sorted(attention.items())),
    }


def _collect_sessions_count(project_root: Path) -> dict[str, Any]:
    """Count non-archived sessions via one read-only SQL ``GROUP BY status`` query.

    Approximation: status buckets are derived strictly from the conversation
    directory table's ``sessions.status`` column in a single aggregate query
    without paginating rows or loading the full turn-journal runtime inventory.
    Transient in-flight turn states not yet persisted to ``sessions.status`` are
    not overlaid here.
    """
    try:
        from core.web.services.session import directory_runtime

        store = directory_runtime.get_open_directory_store()
        root = directory_runtime.directory_store_project_root()
        if store is None or root is None or Path(root).resolve() != project_root:
            return {"available": False, "reason": "session_directory_unavailable"}

        grouped = store.repository.count_directory_by_status(include_hidden=True)
        by_status = {"running": 0, "queued": 0, "failed": 0, "ready": 0, "other": 0}
        for raw_status, count in grouped.items():
            n = int(count)
            if n <= 0:
                continue
            status = str(raw_status or "").strip().lower()
            if status in {"running", "stopping", "streaming", "in_progress"}:
                by_status["running"] += n
            elif status == "queued":
                by_status["queued"] += n
            elif status in {"failed", "error", "timed_out"} or status.startswith("failed_"):
                by_status["failed"] += n
            elif status in {"", "ready", "idle", "completed", "succeeded", "stopped", "cancelled"}:
                by_status["ready"] += n
            else:
                by_status["other"] += n

        return {
            "available": True,
            "total": sum(by_status.values()),
            "byStatus": by_status,
        }
    except Exception:  # noqa: BLE001
        return {"available": False, "reason": "sessions_unavailable"}


def _collect_inventory(gateway: Any, directory: Any) -> dict[str, Any]:
    project_root = gateway.project_root
    parts = {
        "agents": _collect_agents_count(project_root, directory),
        "teams": _collect_teams_count(project_root, directory),
        "rooms": _collect_rooms_count(project_root, directory),
        "projectInstances": _collect_project_instances_count(),
        "activeOperations": _collect_active_operations_count(gateway),
        "sessions": _collect_sessions_count(project_root),
    }
    available_count = sum(1 for item in parts.values() if item.get("available") is True)
    if available_count == len(parts):
        status = "partial" if any(item.get("partial") for item in parts.values()) else "available"
    elif available_count > 0:
        status = "partial"
    else:
        status = "unavailable"
    return {"status": status, **parts}


def _collect_freshness(project_root: Path) -> dict[str, Any]:
    try:
        from core.web.services.code_freshness import resolve_code_freshness

        raw = resolve_code_freshness(project_root=project_root)
        if not isinstance(raw, dict):
            raise ValueError("Invalid freshness payload")
        raw_layers = raw.get("layers") if isinstance(raw.get("layers"), dict) else {}
        layers: dict[str, dict[str, Any]] = {}
        for name in ("frontend", "backend", "desktopShell", "assistantHost"):
            layer = raw_layers.get(name) if isinstance(raw_layers.get(name), dict) else {}
            current = layer.get("current")
            layers[name] = {
                "current": current if isinstance(current, bool) else None,
                "action": _safe_code(layer.get("action") or "none", max_len=48),
            }
        return {
            "status": "available",
            "verdict": _safe_code(raw.get("verdict") or "unknown", max_len=32),
            "requiredAction": _safe_code(raw.get("requiredAction") or "none", max_len=48),
            "layers": layers,
        }
    except Exception:  # noqa: BLE001
        return {
            "status": "unavailable",
            "verdict": "unknown",
            "requiredAction": "none",
            "layers": {},
            "reason": "freshness_unavailable",
        }


def _llm_failure_counts_from_events(
    events: list[dict[str, Any]],
    *,
    cutoff: datetime,
) -> tuple[int, dict[str, int]]:
    total = 0
    by_provider: Counter[str] = Counter()
    for item in events:
        if item.get("severity") != "error":
            continue
        ts = item.get("timestamp")
        if ts is not None and ts < cutoff:
            continue
        code = _safe_code(item.get("eventCode") or "")
        if _classify_error_category(code) != "llm":
            continue
        total += 1
        provider = _safe_code(item.get("provider") or "unknown", max_len=64) or "unknown"
        by_provider[provider] += 1
    return total, dict(by_provider)


def _query_usage_window(
    connection: sqlite3.Connection,
    *,
    since_iso: str,
    failed_total: int,
    failed_by_provider: dict[str, int],
    failed_available: bool,
) -> dict[str, Any]:
    rows = connection.execute(
        """
        SELECT
            COALESCE(NULLIF(TRIM(provider), ''), 'unknown') AS provider_name,
            SUM(CASE WHEN source != 'not_called' THEN 1 ELSE 0 END) AS calls,
            SUM(CASE WHEN source != 'not_called' THEN total_tokens ELSE 0 END) AS total_tokens,
            SUM(CASE WHEN source != 'not_called' THEN input_tokens ELSE 0 END) AS input_tokens,
            SUM(CASE WHEN source != 'not_called' THEN output_tokens ELSE 0 END) AS output_tokens
        FROM usage_events
        WHERE source IN ('provider_usage', 'estimated', 'missing', 'not_called')
          AND julianday(replace(recorded_at, 'Z', '+00:00')) >= julianday(?)
        GROUP BY provider_name
        """,
        (since_iso,),
    ).fetchall()
    provider_map: dict[str, dict[str, Any]] = {}
    total_calls = 0
    total_tokens = 0
    input_tokens = 0
    output_tokens = 0
    for row in rows:
        name = _safe_code(row["provider_name"] or "unknown", max_len=64) or "unknown"
        calls = max(0, int(row["calls"] or 0))
        tokens = max(0, int(row["total_tokens"] or 0))
        in_tok = max(0, int(row["input_tokens"] or 0))
        out_tok = max(0, int(row["output_tokens"] or 0))
        total_calls += calls
        total_tokens += tokens
        input_tokens += in_tok
        output_tokens += out_tok
        provider_map[name] = {
            "provider": name,
            "calls": calls,
            "totalTokens": tokens,
            "failedCalls": int(failed_by_provider.get(name, 0)),
        }
    for name, fail_count in failed_by_provider.items():
        if name not in provider_map and fail_count > 0:
            provider_map[name] = {
                "provider": name,
                "calls": 0,
                "totalTokens": 0,
                "failedCalls": int(fail_count),
            }
    by_provider = sorted(
        provider_map.values(),
        key=lambda item: (-item["totalTokens"], -item["calls"], -item["failedCalls"], item["provider"]),
    )[:_TOP_PROVIDERS_LIMIT]
    return {
        "calls": total_calls,
        "totalTokens": total_tokens,
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
        "failedCalls": failed_total,
        "failedCallsAvailable": failed_available,
        "byProvider": by_provider,
    }


def _collect_usage(
    project_root: Path,
    *,
    now: datetime,
    scene_events: list[dict[str, Any]],
    scenes_available: bool,
) -> dict[str, Any]:
    try:
        from core.llm.usage_ledger import usage_ledger_path

        ledger_path = Path(usage_ledger_path(project_root))
        if not ledger_path.is_file():
            return {
                "status": "unavailable",
                "reason": "usage_ledger_missing",
                "last24h": None,
                "last7d": None,
            }
        uri = f"file:{ledger_path.as_posix()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=2.0)
        connection.row_factory = sqlite3.Row
        try:
            cutoff_24h = now - timedelta(hours=24)
            cutoff_7d = now - timedelta(days=7)
            fail_24h, fail_24h_by_provider = (
                _llm_failure_counts_from_events(scene_events, cutoff=cutoff_24h)
                if scenes_available
                else (0, {})
            )
            fail_7d, fail_7d_by_provider = (
                _llm_failure_counts_from_events(scene_events, cutoff=cutoff_7d)
                if scenes_available
                else (0, {})
            )
            last24h = _query_usage_window(
                connection,
                since_iso=_iso_utc(cutoff_24h),
                failed_total=fail_24h,
                failed_by_provider=fail_24h_by_provider,
                failed_available=scenes_available,
            )
            last7d = _query_usage_window(
                connection,
                since_iso=_iso_utc(cutoff_7d),
                failed_total=fail_7d,
                failed_by_provider=fail_7d_by_provider,
                failed_available=scenes_available,
            )
        finally:
            connection.close()
        return {
            "status": "available",
            "last24h": last24h,
            "last7d": last7d,
            "failedCallsSource": "runtime_scene" if scenes_available else "unavailable",
        }
    except Exception:  # noqa: BLE001
        return {
            "status": "unavailable",
            "reason": "usage_ledger_unavailable",
            "last24h": None,
            "last7d": None,
        }


def _collect_recent_errors(
    *,
    window_hours: int,
    now: datetime,
    scene_events: list[dict[str, Any]],
    scenes_scanned: int,
    scenes_available: bool,
) -> dict[str, Any]:
    if not scenes_available:
        return {
            "status": "unavailable",
            "windowHours": window_hours,
            "errorCount": 0,
            "warningCount": 0,
            "scenesScanned": 0,
            "topErrorCodes": [],
            "reason": "runtime_scenes_unavailable",
        }
    cutoff = now - timedelta(hours=window_hours)
    error_count = 0
    warning_count = 0
    code_counts: Counter[str] = Counter()
    for item in scene_events:
        ts = item.get("timestamp")
        if ts is not None and ts < cutoff:
            continue
        severity = item.get("severity")
        if severity == "warning":
            warning_count += 1
            continue
        if severity != "error":
            continue
        error_count += 1
        code = _safe_code(item.get("eventCode") or "unknown_error") or "unknown_error"
        code_counts[code] += 1

    top_codes = [
        {"code": code, "count": count, "category": _classify_error_category(code)}
        for code, count in sorted(code_counts.items(), key=lambda pair: (-pair[1], pair[0]))[:_TOP_ERROR_CODES_LIMIT]
    ]
    return {
        "status": "available",
        "windowHours": window_hours,
        "errorCount": error_count,
        "warningCount": warning_count,
        "scenesScanned": scenes_scanned,
        "topErrorCodes": top_codes,
    }


def _collect_dispatches(gateway: Any, *, now: datetime) -> dict[str, Any]:
    tasks_available = False
    tasks_complete = True
    active_count = 0
    failed_count = 0
    stuck_count = 0
    by_status: Counter[str] = Counter()
    awaiting_task_ids: set[str] = set()

    try:
        from . import runtime_operations

        rows, tasks_complete = runtime_operations._external_tasks(gateway)
        tasks_available = True
        for row in rows:
            if not isinstance(row, dict):
                continue
            status = str(row.get("status") or "unknown").strip().lower() or "unknown"
            by_status[status] += 1
            if status in {"queued", "running", "awaiting_approval", "cancelling"}:
                active_count += 1
                if status == "awaiting_approval":
                    tid = str(row.get("taskId") or "").strip()
                    if tid:
                        awaiting_task_ids.add(tid)
                deadline = _parse_iso_datetime(row.get("deadlineAt") or row.get("leaseExpiresAt"))
                if deadline is not None and deadline < now:
                    stuck_count += 1
            elif status == "stop_unconfirmed":
                stuck_count += 1
            elif status in {"failed", "timed_out"}:
                failed_count += 1
    except Exception:  # noqa: BLE001
        tasks_available = False

    approvals_available = False
    pending_approvals = 0
    try:
        from core.web.services.session import tool_approvals

        with tool_approvals._LOCK:
            pending_requests = [
                req for req in tool_approvals._REQUESTS.values()
                if getattr(req, "status", "") == "pending"
            ]
        approvals_available = True
        represented_task_ids = {
            str(getattr(req, "external_task_id", "") or "").strip()
            for req in pending_requests
            if getattr(req, "external_task_id", "")
        }
        pending_approvals = len(pending_requests) + len(awaiting_task_ids - represented_task_ids)
    except Exception:  # noqa: BLE001
        approvals_available = False
        pending_approvals = len(awaiting_task_ids)

    if not tasks_available and not approvals_available:
        return {
            "status": "unavailable",
            "activeCount": 0,
            "stuckOrFailedCount": 0,
            "failedCount": 0,
            "stuckCount": 0,
            "pendingApprovalsCount": 0,
            "byStatus": {},
            "reason": "dispatches_unavailable",
        }
    status_label = "available" if (tasks_available and approvals_available and tasks_complete) else "partial"
    return {
        "status": status_label,
        "activeCount": active_count,
        "stuckOrFailedCount": stuck_count + failed_count,
        "failedCount": failed_count,
        "stuckCount": stuck_count,
        "pendingApprovalsCount": pending_approvals,
        "byStatus": dict(sorted(by_status.items())),
    }


def _build_anomalies(payload: dict[str, Any]) -> list[str]:
    anomalies: list[str] = []

    freshness = payload.get("freshness")
    if isinstance(freshness, dict):
        if freshness.get("status") != "available":
            anomalies.append("生效状态不可用，无法确认前后端及桌面壳是否最新。")
        else:
            layers = freshness.get("layers") or {}
            stale_layers = [name for name, info in layers.items() if isinstance(info, dict) and info.get("current") is False]
            required = str(freshness.get("requiredAction") or "none")
            if stale_layers or required != "none":
                layer_text = "、".join(stale_layers) if stale_layers else "部分层"
                anomalies.append(f"代码生效落后：{layer_text} 不是最新，建议动作 {required}。")

    inventory = payload.get("inventory")
    if isinstance(inventory, dict):
        sessions = inventory.get("sessions") or {}
        if sessions.get("available"):
            failed_sessions = int((sessions.get("byStatus") or {}).get("failed", 0))
            if failed_sessions > 0:
                anomalies.append(f"会话异常：有 {failed_sessions} 个会话处于失败状态。")
        operations = inventory.get("activeOperations") or {}
        if operations.get("incompleteKinds"):
            anomalies.append(f"运行清单不完整：{'、'.join(operations['incompleteKinds'])}，不能据此排除其他任务。")
        attention = operations.get("attentionByKind") or {}
        if attention:
            anomalies.append(f"有 {sum(attention.values())} 项运行待跟进：{'、'.join(attention)}。")
        if inventory.get("status") != "available":
            missing = [
                key for key in ("agents", "teams", "rooms", "projectInstances", "activeOperations", "sessions")
                if isinstance(inventory.get(key), dict) and not inventory[key].get("available")
            ]
            if missing:
                anomalies.append(f"清单部分不可用：{'、'.join(missing)}。")

    dispatches = payload.get("dispatches")
    if isinstance(dispatches, dict):
        if dispatches.get("status") == "unavailable":
            anomalies.append("派遣与待审批数据不可用。")
        else:
            stuck_or_failed = int(dispatches.get("stuckOrFailedCount") or 0)
            if stuck_or_failed > 0:
                anomalies.append(
                    f"派遣异常：有 {stuck_or_failed} 个派遣卡住或失败"
                    f"（卡住 {int(dispatches.get('stuckCount') or 0)}，失败 {int(dispatches.get('failedCount') or 0)}）。"
                )
            pending = int(dispatches.get("pendingApprovalsCount") or 0)
            if pending > 0:
                anomalies.append(f"待审批提醒：当前有 {pending} 项待审批操作。")

    recent_errors = payload.get("recentErrors")
    if isinstance(recent_errors, dict):
        if recent_errors.get("status") == "unavailable":
            anomalies.append("近期错误日志不可用。")
        else:
            err_count = int(recent_errors.get("errorCount") or 0)
            if err_count > 0:
                top_codes = recent_errors.get("topErrorCodes") or []
                top_hint = (
                    f"，最主要错误码 {top_codes[0]['code']}（{top_codes[0]['count']} 次）"
                    if top_codes
                    else ""
                )
                anomalies.append(
                    f"近期错误：最近 {int(recent_errors.get('windowHours') or 24)} 小时共有 {err_count} 条错误事件{top_hint}。"
                )

    usage = payload.get("usage")
    if isinstance(usage, dict):
        if usage.get("status") != "available":
            anomalies.append("模型用量账本不可用。")
        else:
            last24h = usage.get("last24h") or {}
            failed_calls = int(last24h.get("failedCalls") or 0)
            if failed_calls > 0:
                anomalies.append(f"模型调用失败：最近 24 小时发生 {failed_calls} 次模型调用失败。")

    return anomalies[:20]


def _serialized_size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False))


def _enforce_budget(payload: dict[str, Any], *, max_chars: int = OVERVIEW_MAX_CHARS) -> dict[str, Any]:
    """Trim detail lists first while preserving anomalies and top-level counts."""
    truncated_fields: list[str] = []

    def mark(field_name: str) -> None:
        if field_name not in truncated_fields:
            truncated_fields.append(field_name)
        payload["truncated"] = True
        payload["truncatedFields"] = list(truncated_fields)

    if _serialized_size(payload) <= max_chars:
        return payload

    usage = payload.get("usage")
    if isinstance(usage, dict):
        for window_key in ("last7d", "last24h"):
            window = usage.get(window_key)
            if not isinstance(window, dict):
                continue
            providers = window.get("byProvider")
            if isinstance(providers, list) and providers:
                for cap in (5, 2, 0):
                    if _serialized_size(payload) <= max_chars:
                        break
                    if len(providers) > cap:
                        window["byProvider"] = providers[:cap]
                        providers = window["byProvider"]
                        mark(f"usage.{window_key}.byProvider")

    recent_errors = payload.get("recentErrors")
    if isinstance(recent_errors, dict) and _serialized_size(payload) > max_chars:
        codes = recent_errors.get("topErrorCodes")
        if isinstance(codes, list) and codes:
            for cap in (5, 2, 0):
                if _serialized_size(payload) <= max_chars:
                    break
                if len(codes) > cap:
                    recent_errors["topErrorCodes"] = codes[:cap]
                    codes = recent_errors["topErrorCodes"]
                    mark("recentErrors.topErrorCodes")

    inventory = payload.get("inventory")
    if isinstance(inventory, dict) and _serialized_size(payload) > max_chars:
        active_ops = inventory.get("activeOperations")
        if isinstance(active_ops, dict) and active_ops.get("byKind"):
            active_ops["byKind"] = {}
            mark("inventory.activeOperations.byKind")

    dispatches = payload.get("dispatches")
    if isinstance(dispatches, dict) and _serialized_size(payload) > max_chars:
        if dispatches.get("byStatus"):
            dispatches["byStatus"] = {}
            mark("dispatches.byStatus")

    if _serialized_size(payload) > max_chars and isinstance(payload.get("anomalies"), list):
        capped = [str(item)[:140] for item in payload["anomalies"][:8]]
        payload["anomalies"] = capped
        mark("anomalies")
        while len(payload["anomalies"]) > 1 and _serialized_size(payload) > max_chars:
            payload["anomalies"].pop()

    return payload


def read_platform_overview(gateway: Any, query: PlatformOverviewQuery) -> dict[str, Any]:
    """Build a single-call read-only platform snapshot within model budget."""
    directory = gateway._owners()
    project_root = gateway.project_root
    now = _utcnow()
    requested = list(query.sections) if query.sections is not None else list(OVERVIEW_SECTIONS)

    need_scenes = "recent_errors" in requested or "usage" in requested
    if need_scenes:
        scan_hours = max(query.error_window_hours if "recent_errors" in requested else 24, 168 if "usage" in requested else 24)
        scene_events, scenes_scanned, scenes_available = _scan_scene_events(project_root, max_hours=scan_hours, now=now)
    else:
        scene_events, scenes_scanned, scenes_available = [], 0, False

    payload: dict[str, Any] = {
        "untrustedContent": True,
        "observedAt": _iso_utc(now),
        "sections": requested,
        "anomalies": [],
        "inventory": _collect_inventory(gateway, directory) if "inventory" in requested else None,
        "freshness": _collect_freshness(project_root) if "freshness" in requested else None,
        "usage": (
            _collect_usage(project_root, now=now, scene_events=scene_events, scenes_available=scenes_available)
            if "usage" in requested
            else None
        ),
        "recentErrors": (
            _collect_recent_errors(
                window_hours=query.error_window_hours,
                now=now,
                scene_events=scene_events,
                scenes_scanned=scenes_scanned,
                scenes_available=scenes_available,
            )
            if "recent_errors" in requested
            else None
        ),
        "dispatches": _collect_dispatches(gateway, now=now) if "dispatches" in requested else None,
        "truncated": False,
        "truncatedFields": [],
    }
    payload["anomalies"] = _build_anomalies(payload)
    payload = _enforce_budget(payload, max_chars=OVERVIEW_MAX_CHARS)
    return PlatformOverviewResponse.model_validate(payload).model_dump()
