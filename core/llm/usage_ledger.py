# -*- coding: utf-8 -*-
"""Vibelution-owned LLM usage ledger and Codex-style summary projection."""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from core.infrastructure import developer_sandbox
from core.infrastructure.native_runtime import resolve_native_project_root


PROJECT_ROOT = resolve_native_project_root(Path(__file__).resolve().parents[2])
USAGE_SCHEMA_VERSION = 2
USAGE_ROLLUP_VERSION = 1
_ROLLUP_TRIGGER_NAME = "trg_usage_events_daily_rollup"
DEFAULT_LEDGER_TIMEOUT_SECONDS = 5.0
MAX_LOCK_WAIT_SECONDS = 2.0
MAX_WRITE_ATTEMPTS = 3
_RETRY_BACKOFF_SECONDS = 0.02
_INIT_CACHE_MAX_ENTRIES = 128
UsageSource = Literal["provider_usage", "estimated", "missing", "not_called"]
VALID_SOURCES = {"provider_usage", "estimated", "missing", "not_called"}
_VALID_SOURCES_SQL = "('provider_usage','estimated','missing','not_called')"
NUMERIC_EVENT_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "uncached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
    "context_window",
    "latency_ms",
)

# Per-path process state: schema init cache and writer locks stay bounded so
# long-running backends and test sessions do not grow registries forever. A
# writer lock is only evicted once it has no active user, so a second lock for
# the same path can never be handed out while the first is held.
_schema_ready: OrderedDict[str, None] = OrderedDict()
_registry_guard = threading.Lock()


class _WriteLockEntry:
    __slots__ = ("lock", "users")

    def __init__(self, lock: threading.Lock) -> None:
        self.lock = lock
        self.users = 0


_write_locks: OrderedDict[str, _WriteLockEntry] = OrderedDict()

_usage_stats: dict[str, Any] = {
    "attempted": 0,
    "persisted": 0,
    "dropped": 0,
    "waitingWriters": 0,
    "maxWaitingWriters": 0,
    "lastFailure": None,
}
_usage_stats_guard = threading.Lock()


@dataclass(frozen=True)
class UsageLedgerEvent:
    recorded_at: str = ""
    source: UsageSource = "missing"
    scope_kind: str = "unknown"
    event_id: str = ""
    session_id: str = ""
    conversation_id: str = ""
    turn_id: str = ""
    agent_id: str = ""
    team_id: str = ""
    provider: str = ""
    model: str = ""
    profile_id: str = ""
    transport: str = ""
    input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    uncached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_output_tokens: int = 0
    total_tokens: int = 0
    context_window: int = 0
    latency_ms: int = 0
    runtime_scene_id: str = ""
    provider_usage_keys: list[str] = field(default_factory=list)
    cache_usage_observed: bool | None = None
    cache_usage_missing_reason: str = ""


@dataclass(frozen=True)
class UsageRollup:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    uncached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_output_tokens: int = 0
    total_tokens: int = 0
    call_count: int = 0
    observed_call_count: int = 0
    estimated_call_count: int = 0
    missing_call_count: int = 0
    not_called_count: int = 0
    latency_ms: int = 0
    cache_observed_input_tokens: int = 0
    cache_observed_call_count: int = 0
    cache_unobserved_call_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "inputTokens": self.input_tokens,
            "cachedInputTokens": self.cached_input_tokens,
            "cacheReadInputTokens": self.cache_read_input_tokens,
            "cacheCreationInputTokens": self.cache_creation_input_tokens,
            "uncachedInputTokens": self.uncached_input_tokens,
            "outputTokens": self.output_tokens,
            "reasoningOutputTokens": self.reasoning_output_tokens,
            "totalTokens": self.total_tokens,
            "callCount": self.call_count,
            "observedCallCount": self.observed_call_count,
            "estimatedCallCount": self.estimated_call_count,
            "missingCallCount": self.missing_call_count,
            "notCalledCount": self.not_called_count,
            "latencyMs": self.latency_ms,
            "cacheObservedInputTokens": self.cache_observed_input_tokens,
            "cacheObservedCallCount": self.cache_observed_call_count,
            "cacheUnobservedCallCount": self.cache_unobserved_call_count,
            "cacheUsageObserved": self.cache_observed_call_count > 0,
            "cacheUsageComplete": self.cache_observed_call_count > 0
            and self.cache_unobserved_call_count == 0,
            "cacheUsageMissingReason": (
                "partial_provider_cache_usage"
                if self.cache_observed_call_count > 0 and self.cache_unobserved_call_count > 0
                else "provider_cache_usage_missing"
                if self.cache_unobserved_call_count > 0
                else ""
            ),
            "cacheHitRate": round(self.cached_input_tokens / self.cache_observed_input_tokens, 4)
            if self.cache_observed_input_tokens > 0
            else 0.0,
        }


@dataclass(frozen=True)
class UsageSummary:
    scope: str
    filters: dict[str, str]
    rollup_filters: dict[str, str]
    last_token_usage: dict[str, Any]
    session_token_usage: UsageRollup
    agent_token_usage: UsageRollup
    today_token_usage: UsageRollup
    last7_days_token_usage: UsageRollup
    global_token_usage: UsageRollup
    ledger_path: Path
    model_context_window: int = 0
    skipped_record_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "filters": dict(self.filters),
            "rollupFilters": dict(self.rollup_filters),
            "lastTokenUsage": dict(self.last_token_usage),
            "sessionTokenUsage": self.session_token_usage.to_dict(),
            "agentTokenUsage": self.agent_token_usage.to_dict(),
            "globalTokenUsage": {
                "today": self.today_token_usage.to_dict(),
                "last7Days": self.last7_days_token_usage.to_dict(),
                "allTime": self.global_token_usage.to_dict(),
            },
            "modelContextWindow": self.model_context_window,
            "diagnostics": {
                "source": "usage_ledger",
                "skippedRecordCount": self.skipped_record_count,
                "ledgerPath": self.ledger_path.as_posix(),
                "schemaVersion": USAGE_SCHEMA_VERSION,
            },
        }


def usage_ledger_path(project_root: Path | None = None) -> Path:
    return developer_sandbox.route_workspace_path(
        (project_root or PROJECT_ROOT),
        "usage",
        "usage",
        "usage_ledger.sqlite3",
        intent="state",
        seed=True,
    )


def record_usage_event(
    event: UsageLedgerEvent,
    project_root: Path | None = None,
    *,
    timeout_seconds: float = DEFAULT_LEDGER_TIMEOUT_SECONDS,
) -> UsageLedgerEvent:
    normalized = _normalize_event(event)
    path = usage_ledger_path(project_root)
    _bump_usage_stat("attempted")
    lock = _write_lock_for(path)
    try:
        with _usage_stats_guard:
            _usage_stats["waitingWriters"] += 1
            _usage_stats["maxWaitingWriters"] = max(
                _usage_stats["maxWaitingWriters"], _usage_stats["waitingWriters"]
            )
        try:
            acquired = lock.acquire(
                timeout=min(MAX_LOCK_WAIT_SECONDS, max(0.0, timeout_seconds))
            )
        finally:
            with _usage_stats_guard:
                _usage_stats["waitingWriters"] = max(
                    0, int(_usage_stats["waitingWriters"]) - 1
                )
        if not acquired:
            error = sqlite3.OperationalError(
                "usage ledger writer lock busy; write rejected"
            )
            _record_usage_drop(error)
            raise error
        try:
            last_error: sqlite3.Error | None = None
            for attempt in range(MAX_WRITE_ATTEMPTS):
                connection: sqlite3.Connection | None = None
                try:
                    connection = _connect(path, timeout_seconds=timeout_seconds)
                    _insert_usage_event(connection, normalized)
                    connection.commit()
                    _bump_usage_stat("persisted")
                    return normalized
                except sqlite3.Error as exc:
                    last_error = exc
                    time.sleep(_RETRY_BACKOFF_SECONDS * attempt)
                finally:
                    if connection is not None:
                        connection.close()
            error = last_error or sqlite3.OperationalError(
                "usage ledger write failed without an error"
            )
            _record_usage_drop(error)
            raise error
        finally:
            lock.release()
    finally:
        _write_lock_release(path)


def usage_ledger_stats() -> dict[str, Any]:
    """Observed terminal states: attempted/persisted/dropped writes, current
    waiting writers, and the last drop failure reason. No silent undercount."""
    with _usage_stats_guard:
        snapshot = {
            "attempted": int(_usage_stats["attempted"]),
            "persisted": int(_usage_stats["persisted"]),
            "dropped": int(_usage_stats["dropped"]),
            "waitingWriters": int(_usage_stats["waitingWriters"]),
            "maxWaitingWriters": int(_usage_stats["maxWaitingWriters"]),
            "lastFailure": (
                dict(_usage_stats["lastFailure"])
                if isinstance(_usage_stats["lastFailure"], dict)
                else None
            ),
        }
    return snapshot


def _reset_usage_ledger_stats() -> None:
    with _usage_stats_guard:
        _usage_stats["attempted"] = 0
        _usage_stats["persisted"] = 0
        _usage_stats["dropped"] = 0
        _usage_stats["waitingWriters"] = 0
        _usage_stats["maxWaitingWriters"] = 0
        _usage_stats["lastFailure"] = None


def _bump_usage_stat(key: str) -> None:
    with _usage_stats_guard:
        _usage_stats[key] = int(_usage_stats.get(key) or 0) + 1


def _record_usage_drop(error: BaseException) -> None:
    with _usage_stats_guard:
        _usage_stats["dropped"] = int(_usage_stats.get("dropped") or 0) + 1
        _usage_stats["lastFailure"] = {
            "reason": type(error).__name__,
            "at": _utcnow(),
        }


def _write_lock_for(path: Path) -> threading.Lock:
    key = _registry_key(path)
    with _registry_guard:
        entry = _write_locks.get(key)
        if entry is None:
            entry = _WriteLockEntry(threading.Lock())
            _write_locks[key] = entry
        entry.users += 1
        _write_locks.move_to_end(key)
        _prune_write_locks()
        return entry.lock


def _write_lock_release(path: Path) -> None:
    key = _registry_key(path)
    with _registry_guard:
        entry = _write_locks.get(key)
        if entry is not None:
            entry.users = max(0, entry.users - 1)
            if entry.users == 0:
                _write_locks.move_to_end(key)
        _prune_write_locks()


def _prune_write_locks() -> None:
    """Evict least-recently-used entries only while the registry is over its
    capacity; a lock with an active user is never evicted so the same path can
    only ever map to a single live lock."""
    while len(_write_locks) > _INIT_CACHE_MAX_ENTRIES:
        evicted = False
        for key in tuple(_write_locks):
            if _write_locks[key].users == 0:
                del _write_locks[key]
                evicted = True
                break
        if not evicted:
            return


def _registry_key(path: Path) -> str:
    try:
        return str(Path(path).expanduser().resolve())
    except OSError:
        return str(path)


def _insert_usage_event(conn: sqlite3.Connection, normalized: UsageLedgerEvent) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO usage_events (
          event_id, recorded_at, source, scope_kind, session_id, conversation_id,
          turn_id, agent_id, team_id, provider, model, profile_id, transport,
          input_tokens, cached_input_tokens, cache_read_input_tokens,
          cache_creation_input_tokens, uncached_input_tokens, output_tokens,
          reasoning_output_tokens, total_tokens, context_window, latency_ms,
          runtime_scene_id, provider_usage_keys_json, cache_usage_observed,
          cache_usage_missing_reason, usage_schema_version
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            normalized.event_id,
            normalized.recorded_at,
            str(normalized.source or "missing"),
            normalized.scope_kind,
            normalized.session_id,
            normalized.conversation_id,
            normalized.turn_id,
            normalized.agent_id,
            normalized.team_id,
            normalized.provider,
            normalized.model,
            normalized.profile_id,
            normalized.transport,
            normalized.input_tokens,
            normalized.cached_input_tokens,
            normalized.cache_read_input_tokens,
            normalized.cache_creation_input_tokens,
            normalized.uncached_input_tokens,
            normalized.output_tokens,
            normalized.reasoning_output_tokens,
            normalized.total_tokens,
            normalized.context_window,
            normalized.latency_ms,
            normalized.runtime_scene_id,
            json.dumps(normalized.provider_usage_keys, ensure_ascii=False),
            1 if normalized.cache_usage_observed else 0,
            normalized.cache_usage_missing_reason,
            USAGE_SCHEMA_VERSION,
        ),
    )


def build_usage_summary(
    scope: str = "global",
    session_id: str = "",
    agent_id: str = "",
    provider: str = "",
    model: str = "",
    project_root: Path | None = None,
) -> dict[str, Any]:
    normalized_scope = str(scope or "global").strip().lower() or "global"
    filters = {
        "sessionId": str(session_id or "").strip(),
        "agentId": str(agent_id or "").strip(),
        "provider": str(provider or "").strip(),
        "model": str(model or "").strip(),
    }
    scoped_where, scoped_params = _scope_where(
        normalized_scope,
        session_id=filters["sessionId"],
        agent_id=filters["agentId"],
        provider=filters["provider"],
        model=filters["model"],
    )
    path = usage_ledger_path(project_root)
    connection = _connect(path)
    try:
        last_row = _query_last_valid_row(connection, scoped_where, scoped_params)
        rollup_filters = _derive_rollup_filters(filters, last_row)
        session_rollup = (
            _rollup_sql(connection, scoped_where, scoped_params, provider_cache_only=True)[0]
            if normalized_scope == "session_agent"
            else _rollup_sql(
                connection,
                "session_id=?",
                [rollup_filters["sessionId"]],
                provider=filters["provider"],
                model=filters["model"],
            )[0]
            if rollup_filters["sessionId"]
            else UsageRollup()
        )
        agent_rollup = (
            _rollup_sql(
                connection,
                "agent_id=?",
                [rollup_filters["agentId"]],
                provider=filters["provider"],
                model=filters["model"],
            )[0]
            if rollup_filters["agentId"]
            else UsageRollup()
        )
        global_rollup, skipped_record_count = _rollup_sql(
            connection,
            "",
            [],
            provider=filters["provider"],
            model=filters["model"],
        )
        today_rollup, last7_days_rollup = _time_window_rollups_sql(
            connection,
            provider=filters["provider"],
            model=filters["model"],
        )
        scoped_rollup = (
            session_rollup
            if normalized_scope == "session_agent"
            else global_rollup
            if _scoped_filter_equals_global(normalized_scope, filters)
            else _rollup_sql(
                connection,
                scoped_where,
                scoped_params,
            )[0]
        )
        model_context_window = _latest_context_window_sql(
            connection, scoped_where, scoped_params
        ) or _latest_context_window_sql(connection, "", [], provider=filters["provider"], model=filters["model"])
        summary = UsageSummary(
            scope=normalized_scope,
            filters=filters,
            rollup_filters=rollup_filters,
            last_token_usage=_row_to_last_usage(last_row),
            session_token_usage=session_rollup,
            agent_token_usage=agent_rollup,
            today_token_usage=today_rollup,
            last7_days_token_usage=last7_days_rollup,
            global_token_usage=global_rollup,
            ledger_path=path,
            model_context_window=model_context_window,
            skipped_record_count=skipped_record_count,
        ).to_dict()
        summary["scopeTokenUsage"] = scoped_rollup.to_dict()
        return summary
    finally:
        connection.close()


def _scope_where(
    normalized_scope: str,
    *,
    session_id: str,
    agent_id: str,
    provider: str,
    model: str,
) -> tuple[str, list[str]]:
    clauses: list[str] = []
    parameters: list[str] = []
    if provider:
        clauses.append("provider=?")
        parameters.append(provider)
    if model:
        clauses.append("model=?")
        parameters.append(model)
    if normalized_scope == "session_agent":
        if not session_id or not agent_id:
            raise ValueError("sessionId and agentId are required when scope=session_agent")
        clauses.extend(("session_id=?", "agent_id=?"))
        parameters.extend((session_id, agent_id))
    elif normalized_scope in {"session", "chat_session"} and session_id:
        clauses.append("session_id=?")
        parameters.append(session_id)
    elif normalized_scope == "agent" and agent_id:
        clauses.append("agent_id=?")
        parameters.append(agent_id)
    return " AND ".join(clauses), parameters


def _scoped_filter_equals_global(normalized_scope: str, filters: dict[str, str]) -> bool:
    """The scoped row set is identical to the global row set (provider/model
    filters only), so the aggregate can be reused instead of rescanned."""
    if normalized_scope == "global":
        return True
    if normalized_scope in {"session", "chat_session"}:
        return not filters.get("sessionId")
    if normalized_scope == "agent":
        return not filters.get("agentId")
    return False


def _rollup_where(
    base_clause: str,
    base_params: list[str],
    *,
    provider: str,
    model: str,
) -> tuple[str, list[str]]:
    clauses: list[str] = []
    parameters: list[str] = []
    if base_clause:
        clauses.append(base_clause)
        parameters.extend(base_params)
    if provider:
        clauses.append("provider=?")
        parameters.append(provider)
    if model:
        clauses.append("model=?")
        parameters.append(model)
    where = " AND ".join(clauses)
    return f"WHERE {where}" if where else "", parameters


_ROLLUP_SQL = """
SELECT
  COALESCE(SUM(CASE WHEN source IN {valid} THEN 1 ELSE 0 END), 0) AS call_count,
  COALESCE(SUM(CASE WHEN source='provider_usage' THEN 1 ELSE 0 END), 0) AS observed_call_count,
  COALESCE(SUM(CASE WHEN source='estimated' THEN 1 ELSE 0 END), 0) AS estimated_call_count,
  COALESCE(SUM(CASE WHEN source='missing' THEN 1 ELSE 0 END), 0) AS missing_call_count,
  COALESCE(SUM(CASE WHEN source='not_called' THEN 1 ELSE 0 END), 0) AS not_called_count,
  COALESCE(SUM(CASE WHEN source IN {valid} THEN MAX(0, input_tokens) ELSE 0 END), 0) AS input_tokens,
  COALESCE(SUM(CASE WHEN source IN {valid} AND cache_usage_observed
    THEN MAX(0, cached_input_tokens) ELSE 0 END), 0) AS cached_input_tokens,
  COALESCE(SUM(CASE WHEN source IN {valid} AND cache_usage_observed
    THEN CASE WHEN cache_read_input_tokens > 0 THEN MAX(0, cache_read_input_tokens)
         ELSE MAX(0, cached_input_tokens) END ELSE 0 END), 0) AS cache_read_input_tokens,
  COALESCE(SUM(CASE WHEN source='provider_usage' AND cache_usage_observed
    THEN MAX(0, cached_input_tokens) ELSE 0 END), 0) AS provider_cached_input_tokens,
  COALESCE(SUM(CASE WHEN source='provider_usage' AND cache_usage_observed
    THEN CASE WHEN cache_read_input_tokens > 0 THEN MAX(0, cache_read_input_tokens)
         ELSE MAX(0, cached_input_tokens) END ELSE 0 END), 0) AS provider_cache_read_input_tokens,
  COALESCE(SUM(CASE WHEN source IN {valid} AND cache_usage_observed
    THEN MAX(0, cache_creation_input_tokens) ELSE 0 END), 0) AS cache_creation_input_tokens,
  COALESCE(SUM(CASE WHEN source IN {valid} AND cache_usage_observed
    THEN CASE WHEN uncached_input_tokens > 0 THEN MAX(0, uncached_input_tokens)
         WHEN input_tokens > 0 THEN MAX(0, input_tokens - cached_input_tokens)
         ELSE 0 END ELSE 0 END), 0) AS uncached_input_tokens,
  COALESCE(SUM(CASE WHEN source IN {valid} THEN MAX(0, output_tokens) ELSE 0 END), 0) AS output_tokens,
  COALESCE(SUM(CASE WHEN source IN {valid} THEN MAX(0, reasoning_output_tokens) ELSE 0 END), 0) AS reasoning_output_tokens,
  COALESCE(SUM(CASE WHEN source IN {valid}
    THEN CASE WHEN total_tokens > 0 THEN MAX(0, total_tokens)
         ELSE MAX(0, input_tokens) + MAX(0, output_tokens) END
    ELSE 0 END), 0) AS total_tokens,
  COALESCE(SUM(CASE WHEN source IN {valid} THEN MAX(0, context_window) ELSE 0 END), 0) AS context_window,
  COALESCE(SUM(CASE WHEN source IN {valid} THEN MAX(0, latency_ms) ELSE 0 END), 0) AS latency_ms,
  COALESCE(SUM(CASE WHEN source='provider_usage' AND cache_usage_observed
    THEN MAX(0, input_tokens) ELSE 0 END), 0) AS cache_observed_input_tokens,
  COALESCE(SUM(CASE WHEN source='provider_usage' AND cache_usage_observed THEN 1 ELSE 0 END), 0) AS cache_observed_call_count,
  COALESCE(SUM(CASE WHEN source='provider_usage' AND NOT cache_usage_observed THEN 1 ELSE 0 END), 0) AS cache_unobserved_call_count,
  COALESCE(SUM(CASE WHEN source NOT IN {valid} THEN 1 ELSE 0 END), 0) AS skipped
FROM usage_events
"""


_ROLLUP_DIMENSION_COLUMNS = ("day", "provider", "model", "session_id", "agent_id")
_ROLLUP_AGGREGATE_COLUMNS = (
    "call_count",
    "observed_call_count",
    "estimated_call_count",
    "missing_call_count",
    "not_called_count",
    "input_tokens",
    "cached_input_tokens",
    "cache_read_input_tokens",
    "provider_cached_input_tokens",
    "provider_cache_read_input_tokens",
    "cache_creation_input_tokens",
    "uncached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
    "context_window",
    "latency_ms",
    "cache_observed_input_tokens",
    "cache_observed_call_count",
    "cache_unobserved_call_count",
    "skipped",
)
_ROLLUP_TABLE_SQL = (
    "SELECT\n"
    + ",\n".join(
        f"  COALESCE(SUM({column}), 0) AS {column}"
        for column in _ROLLUP_AGGREGATE_COLUMNS
    )
    + "\nFROM usage_daily_rollup\n"
)
_ROLLUP_SAFE_CLAUSE_RE = re.compile(
    r"^(?:provider|model|session_id|agent_id|day)\s*(?:=|>=|<=|<|>)\s*\?$"
)


def _rollup_day_sql(column: str) -> str:
    # recorded_at is UTC ISO-8601 ('Z' or numeric offset). strftime normalizes
    # offsets to the UTC calendar day (the same semantics as the old julianday
    # window), and COALESCE maps malformed/empty timestamps to '' so they stay
    # outside day-window comparisons just like a SQL NULL did.
    return f"COALESCE(strftime('%Y-%m-%d', replace({column}, 'Z', '+00:00')), '')"


def _rollup_contribution_expressions(prefix: str) -> tuple[tuple[str, str], ...]:
    """Row-level contributions mirroring every aggregate in ``_ROLLUP_SQL``.

    ``prefix`` is ``"NEW."`` inside the AFTER INSERT trigger and ``""`` for
    the one-time backfill scan. Each expression is wrapped in COALESCE so a
    legacy NULL contributes zero exactly like SUM() ignoring NULL.
    """

    def column(name: str) -> str:
        return f"{prefix}{name}"

    valid = _VALID_SOURCES_SQL
    source = column("source")
    observed = column("cache_usage_observed")
    input_tokens = column("input_tokens")
    cached = column("cached_input_tokens")
    cache_read = column("cache_read_input_tokens")
    cache_creation = column("cache_creation_input_tokens")
    uncached = column("uncached_input_tokens")
    output_tokens = column("output_tokens")
    reasoning = column("reasoning_output_tokens")
    total = column("total_tokens")
    context_window = column("context_window")
    latency = column("latency_ms")

    def contribution(expression: str) -> str:
        return f"COALESCE({expression}, 0)"

    return (
        (
            "call_count",
            contribution(f"CASE WHEN {source} IN {valid} THEN 1 ELSE 0 END"),
        ),
        (
            "observed_call_count",
            contribution(f"CASE WHEN {source}='provider_usage' THEN 1 ELSE 0 END"),
        ),
        (
            "estimated_call_count",
            contribution(f"CASE WHEN {source}='estimated' THEN 1 ELSE 0 END"),
        ),
        (
            "missing_call_count",
            contribution(f"CASE WHEN {source}='missing' THEN 1 ELSE 0 END"),
        ),
        (
            "not_called_count",
            contribution(f"CASE WHEN {source}='not_called' THEN 1 ELSE 0 END"),
        ),
        (
            "input_tokens",
            contribution(
                f"CASE WHEN {source} IN {valid} THEN MAX(0, {input_tokens}) ELSE 0 END"
            ),
        ),
        (
            "cached_input_tokens",
            contribution(
                f"CASE WHEN {source} IN {valid} AND {observed}"
                f" THEN MAX(0, {cached}) ELSE 0 END"
            ),
        ),
        (
            "cache_read_input_tokens",
            contribution(
                f"CASE WHEN {source} IN {valid} AND {observed}"
                f" THEN CASE WHEN {cache_read} > 0 THEN MAX(0, {cache_read})"
                f" ELSE MAX(0, {cached}) END ELSE 0 END"
            ),
        ),
        (
            "provider_cached_input_tokens",
            contribution(
                f"CASE WHEN {source}='provider_usage' AND {observed}"
                f" THEN MAX(0, {cached}) ELSE 0 END"
            ),
        ),
        (
            "provider_cache_read_input_tokens",
            contribution(
                f"CASE WHEN {source}='provider_usage' AND {observed}"
                f" THEN CASE WHEN {cache_read} > 0 THEN MAX(0, {cache_read})"
                f" ELSE MAX(0, {cached}) END ELSE 0 END"
            ),
        ),
        (
            "cache_creation_input_tokens",
            contribution(
                f"CASE WHEN {source} IN {valid} AND {observed}"
                f" THEN MAX(0, {cache_creation}) ELSE 0 END"
            ),
        ),
        (
            "uncached_input_tokens",
            contribution(
                f"CASE WHEN {source} IN {valid} AND {observed}"
                f" THEN CASE WHEN {uncached} > 0 THEN MAX(0, {uncached})"
                f" WHEN {input_tokens} > 0"
                f" THEN MAX(0, {input_tokens} - {cached})"
                f" ELSE 0 END ELSE 0 END"
            ),
        ),
        (
            "output_tokens",
            contribution(
                f"CASE WHEN {source} IN {valid} THEN MAX(0, {output_tokens}) ELSE 0 END"
            ),
        ),
        (
            "reasoning_output_tokens",
            contribution(
                f"CASE WHEN {source} IN {valid} THEN MAX(0, {reasoning}) ELSE 0 END"
            ),
        ),
        (
            "total_tokens",
            contribution(
                f"CASE WHEN {source} IN {valid}"
                f" THEN CASE WHEN {total} > 0 THEN MAX(0, {total})"
                f" ELSE MAX(0, {input_tokens}) + MAX(0, {output_tokens}) END"
                f" ELSE 0 END"
            ),
        ),
        (
            "context_window",
            contribution(
                f"CASE WHEN {source} IN {valid}"
                f" THEN MAX(0, {context_window}) ELSE 0 END"
            ),
        ),
        (
            "latency_ms",
            contribution(
                f"CASE WHEN {source} IN {valid} THEN MAX(0, {latency}) ELSE 0 END"
            ),
        ),
        (
            "cache_observed_input_tokens",
            contribution(
                f"CASE WHEN {source}='provider_usage' AND {observed}"
                f" THEN MAX(0, {input_tokens}) ELSE 0 END"
            ),
        ),
        (
            "cache_observed_call_count",
            contribution(
                f"CASE WHEN {source}='provider_usage' AND {observed} THEN 1 ELSE 0 END"
            ),
        ),
        (
            "cache_unobserved_call_count",
            contribution(
                f"CASE WHEN {source}='provider_usage' AND NOT {observed}"
                f" THEN 1 ELSE 0 END"
            ),
        ),
        (
            "skipped",
            contribution(f"CASE WHEN {source} NOT IN {valid} THEN 1 ELSE 0 END"),
        ),
    )


def _build_rollup_statements() -> tuple[str, str]:
    trigger_expressions = dict(_rollup_contribution_expressions("NEW."))
    backfill_expressions = dict(_rollup_contribution_expressions(""))
    columns = (*_ROLLUP_DIMENSION_COLUMNS, *_ROLLUP_AGGREGATE_COLUMNS)
    trigger_values = (
        _rollup_day_sql("NEW.recorded_at"),
        "NEW.provider",
        "NEW.model",
        "NEW.session_id",
        "NEW.agent_id",
        *(trigger_expressions[name] for name in _ROLLUP_AGGREGATE_COLUMNS),
    )
    conflict_updates = ",\n    ".join(
        f"{name} = {name} + excluded.{name}" for name in _ROLLUP_AGGREGATE_COLUMNS
    )
    trigger_sql = (
        f"CREATE TRIGGER {_ROLLUP_TRIGGER_NAME}\n"
        "AFTER INSERT ON usage_events\n"
        "BEGIN\n"
        f"  INSERT INTO usage_daily_rollup ({', '.join(columns)})\n"
        f"  VALUES ({', '.join(trigger_values)})\n"
        "  ON CONFLICT(day, provider, model, session_id, agent_id) DO UPDATE SET\n"
        f"    {conflict_updates};\n"
        "END"
    )
    backfill_values = (
        f"{_rollup_day_sql('recorded_at')} AS day",
        "provider",
        "model",
        "session_id",
        "agent_id",
        *(
            f"SUM({backfill_expressions[name]}) AS {name}"
            for name in _ROLLUP_AGGREGATE_COLUMNS
        ),
    )
    backfill_sql = (
        f"INSERT INTO usage_daily_rollup ({', '.join(columns)})\n"
        f"SELECT {', '.join(backfill_values)}\n"
        "FROM usage_events\n"
        "GROUP BY day, provider, model, session_id, agent_id"
    )
    return trigger_sql, backfill_sql


_ROLLUP_TRIGGER_SQL, _ROLLUP_BACKFILL_SQL = _build_rollup_statements()


def _rollup_clause_is_table_safe(base_clause: str) -> bool:
    clause = str(base_clause or "").strip()
    if not clause:
        return True
    return all(
        _ROLLUP_SAFE_CLAUSE_RE.match(part.strip())
        for part in clause.split(" AND ")
    )


def _rollup_sql(
    connection: sqlite3.Connection,
    base_clause: str,
    base_params: list[str],
    *,
    provider: str = "",
    model: str = "",
    provider_cache_only: bool = False,
    use_events: bool = False,
) -> tuple[UsageRollup, int]:
    where, parameters = _rollup_where(
        base_clause, base_params, provider=provider, model=model
    )
    # Exact dimension/day predicates can read the rollup table. Any special
    # predicate outside those dimensions falls back to the raw events table so
    # its original semantics are preserved.
    if use_events or not _rollup_clause_is_table_safe(base_clause):
        sql = _ROLLUP_SQL.format(valid=_VALID_SOURCES_SQL)
    else:
        sql = _ROLLUP_TABLE_SQL
    row = connection.execute(sql + where, parameters).fetchone()
    return _rollup_from_row(row, provider_cache_only=provider_cache_only)


def _rollup_from_row(row: sqlite3.Row, *, provider_cache_only: bool = False) -> tuple[UsageRollup, int]:
    if row is None:
        return UsageRollup(), 0
    skipped = int(row["skipped"] or 0)
    cached_column = "provider_cached_input_tokens" if provider_cache_only else "cached_input_tokens"
    read_column = "provider_cache_read_input_tokens" if provider_cache_only else "cache_read_input_tokens"
    # A token estimate or missing usage is not provider cache evidence, even
    # when the event retains cache counters. A not_called marker is not a call.
    unobserved_calls = (
        int(row["call_count"] or 0) - int(row["not_called_count"] or 0) - int(row["cache_observed_call_count"] or 0)
        if provider_cache_only else int(row["cache_unobserved_call_count"] or 0)
    )
    return (
        UsageRollup(
            input_tokens=int(row["input_tokens"] or 0),
            cached_input_tokens=int(row[cached_column] or 0),
            cache_read_input_tokens=int(row[read_column] or 0),
            cache_creation_input_tokens=int(row["cache_creation_input_tokens"] or 0),
            uncached_input_tokens=int(row["uncached_input_tokens"] or 0),
            output_tokens=int(row["output_tokens"] or 0),
            reasoning_output_tokens=int(row["reasoning_output_tokens"] or 0),
            total_tokens=int(row["total_tokens"] or 0),
            call_count=int(row["call_count"] or 0),
            observed_call_count=int(row["observed_call_count"] or 0),
            estimated_call_count=int(row["estimated_call_count"] or 0),
            missing_call_count=int(row["missing_call_count"] or 0),
            not_called_count=int(row["not_called_count"] or 0),
            latency_ms=int(row["latency_ms"] or 0),
            cache_observed_input_tokens=int(row["cache_observed_input_tokens"] or 0),
            cache_observed_call_count=int(row["cache_observed_call_count"] or 0),
            cache_unobserved_call_count=unobserved_calls,
        ),
        skipped,
    )


def _time_window_rollups_sql(
    connection: sqlite3.Connection,
    *,
    provider: str,
    model: str,
) -> tuple[UsageRollup, UsageRollup]:
    now = datetime.now(timezone.utc)
    today_start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    tomorrow_start = today_start + timedelta(days=1)
    last7_start = today_start - timedelta(days=6)
    today_day = today_start.strftime("%Y-%m-%d")
    tomorrow_day = tomorrow_start.strftime("%Y-%m-%d")
    last7_day = last7_start.strftime("%Y-%m-%d")
    today_rollup, _skipped = _rollup_sql(
        connection,
        "day >= ? AND day < ?",
        [today_day, tomorrow_day],
        provider=provider,
        model=model,
    )
    last7_rollup, _skipped = _rollup_sql(
        connection,
        "day >= ? AND day < ?",
        [last7_day, tomorrow_day],
        provider=provider,
        model=model,
    )
    return today_rollup, last7_rollup


def _query_last_valid_row(
    connection: sqlite3.Connection,
    where: str,
    parameters: list[str],
) -> sqlite3.Row | None:
    clauses: list[str] = []
    if where:
        clauses.append(where)
    clauses.append(f"source IN {_VALID_SOURCES_SQL}")
    combined = "WHERE " + " AND ".join(clauses)
    return connection.execute(
        "SELECT * FROM usage_events "
        + combined
        + " ORDER BY recorded_at DESC, rowid DESC LIMIT 1",
        parameters,
    ).fetchone()


def _latest_context_window_sql(
    connection: sqlite3.Connection,
    where: str,
    parameters: list[str],
    *,
    provider: str = "",
    model: str = "",
) -> int:
    conditions: list[str] = []
    params: list[str] = []
    if where:
        conditions.append(where)
        params.extend(parameters)
    if provider:
        conditions.append("provider=?")
        params.append(provider)
    if model:
        conditions.append("model=?")
        params.append(model)
    conditions.append(f"source IN {_VALID_SOURCES_SQL}")
    conditions.append("context_window > 0")
    sql = (
        "SELECT context_window FROM usage_events WHERE "
        + " AND ".join(conditions)
    )
    row = connection.execute(
        sql + " ORDER BY recorded_at DESC, rowid DESC LIMIT 1",
        params,
    ).fetchone()
    if row is None:
        return 0
    return _coerce_nonnegative_int(row["context_window"])


def _connect(
    path: Path,
    *,
    timeout_seconds: float = DEFAULT_LEDGER_TIMEOUT_SECONDS,
) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    timeout = _coerce_nonnegative_float(timeout_seconds, default=DEFAULT_LEDGER_TIMEOUT_SECONDS)
    conn = sqlite3.connect(str(path), timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
    _ensure_schema_once(conn, path)
    return conn


def _ensure_schema_once(conn: sqlite3.Connection, path: Path) -> None:
    """Run schema DDL and the one-time history migration only once per
    process per ledger path; the hot write/summary paths never re-run it."""
    key = _registry_key(path)
    with _registry_guard:
        if key in _schema_ready:
            return
    _ensure_schema(conn)
    with _registry_guard:
        _schema_ready[key] = None
        while len(_schema_ready) > _INIT_CACHE_MAX_ENTRIES:
            _schema_ready.popitem(last=False)


_LEGACY_CACHE_USAGE_OBSERVED_MIGRATION_SQL = """
UPDATE usage_events
SET cache_usage_observed = 1
WHERE cache_usage_observed = 0
  AND (
    cached_input_tokens > 0
    OR cache_read_input_tokens > 0
    OR cache_creation_input_tokens > 0
  )
"""


def _usage_rollup_state(conn: sqlite3.Connection) -> tuple[int, bool]:
    try:
        row = conn.execute(
            "SELECT rollup_version FROM usage_rollup_meta WHERE id = 1"
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    version = int(row[0] or 0) if row is not None else 0
    trigger_row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=?",
        (_ROLLUP_TRIGGER_NAME,),
    ).fetchone()
    return version, trigger_row is not None


def _ensure_usage_rollup(conn: sqlite3.Connection) -> None:
    """Bootstrap or repair the daily rollup once per ledger database.

    The legacy cache_usage_observed UPDATE, the backfill scan, and trigger
    creation run in one BEGIN IMMEDIATE transaction so an upgrade cannot be
    observed half-applied or double-count concurrent inserts. Once
    USAGE_ROLLUP_VERSION is recorded, reopening the ledger skips both the
    legacy UPDATE and the backfill.

    usage_events is append-only by contract. Future UPDATE/DELETE on
    usage_events would drift usage_daily_rollup and must adjust the rollup in
    the same transaction or bump USAGE_ROLLUP_VERSION to rebuild it.
    """
    version, trigger_present = _usage_rollup_state(conn)
    if version == USAGE_ROLLUP_VERSION and trigger_present:
        return
    if version > USAGE_ROLLUP_VERSION:
        # A newer writer owns a later rollup schema; never downgrade or
        # rebuild it from this older process.
        return
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        version, trigger_present = _usage_rollup_state(conn)
        if version > USAGE_ROLLUP_VERSION:
            conn.commit()
            return
        if version == USAGE_ROLLUP_VERSION and trigger_present:
            conn.commit()
            return
        if version < USAGE_ROLLUP_VERSION:
            # Existing upgrade order: migrate historical rows first, then
            # snapshot them into the rollup, and only then install the trigger
            # so the backfill can never double count new inserts.
            conn.execute(_LEGACY_CACHE_USAGE_OBSERVED_MIGRATION_SQL)
        conn.execute(f"DROP TRIGGER IF EXISTS {_ROLLUP_TRIGGER_NAME}")
        conn.execute("DELETE FROM usage_daily_rollup")
        conn.execute(_ROLLUP_BACKFILL_SQL)
        conn.execute(_ROLLUP_TRIGGER_SQL)
        conn.execute(
            """
            INSERT INTO usage_rollup_meta (id, rollup_version, backfilled_at)
            VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              rollup_version = excluded.rollup_version,
              backfilled_at = excluded.backfilled_at
            """,
            (USAGE_ROLLUP_VERSION, _utcnow()),
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS usage_events (
          event_id TEXT PRIMARY KEY,
          recorded_at TEXT NOT NULL,
          source TEXT NOT NULL,
          scope_kind TEXT NOT NULL,
          session_id TEXT NOT NULL DEFAULT '',
          conversation_id TEXT NOT NULL DEFAULT '',
          turn_id TEXT NOT NULL DEFAULT '',
          agent_id TEXT NOT NULL DEFAULT '',
          team_id TEXT NOT NULL DEFAULT '',
          provider TEXT NOT NULL DEFAULT '',
          model TEXT NOT NULL DEFAULT '',
          profile_id TEXT NOT NULL DEFAULT '',
          transport TEXT NOT NULL DEFAULT '',
          input_tokens INTEGER NOT NULL DEFAULT 0,
          cached_input_tokens INTEGER NOT NULL DEFAULT 0,
          cache_read_input_tokens INTEGER NOT NULL DEFAULT 0,
          cache_creation_input_tokens INTEGER NOT NULL DEFAULT 0,
          uncached_input_tokens INTEGER NOT NULL DEFAULT 0,
          output_tokens INTEGER NOT NULL DEFAULT 0,
          reasoning_output_tokens INTEGER NOT NULL DEFAULT 0,
          total_tokens INTEGER NOT NULL DEFAULT 0,
          context_window INTEGER NOT NULL DEFAULT 0,
          latency_ms INTEGER NOT NULL DEFAULT 0,
          runtime_scene_id TEXT NOT NULL DEFAULT '',
          provider_usage_keys_json TEXT NOT NULL DEFAULT '[]',
          cache_usage_observed INTEGER NOT NULL DEFAULT 0,
          cache_usage_missing_reason TEXT NOT NULL DEFAULT '',
          usage_schema_version INTEGER NOT NULL DEFAULT 1
        );
        CREATE INDEX IF NOT EXISTS idx_usage_events_recorded_at ON usage_events(recorded_at);
        CREATE INDEX IF NOT EXISTS idx_usage_events_session_provider_model ON usage_events(session_id, provider, model);
        CREATE INDEX IF NOT EXISTS idx_usage_events_agent_provider_model ON usage_events(agent_id, provider, model);
        CREATE INDEX IF NOT EXISTS idx_usage_events_provider_model ON usage_events(provider, model);
        CREATE INDEX IF NOT EXISTS idx_usage_events_provider_model_recorded ON usage_events(provider, model, recorded_at);
        CREATE INDEX IF NOT EXISTS idx_usage_events_recorded_julianday ON usage_events(julianday(replace(recorded_at, 'Z', '+00:00')));
        CREATE TABLE IF NOT EXISTS usage_daily_rollup (
          day TEXT NOT NULL,
          provider TEXT NOT NULL,
          model TEXT NOT NULL,
          session_id TEXT NOT NULL,
          agent_id TEXT NOT NULL,
          call_count INTEGER NOT NULL DEFAULT 0,
          observed_call_count INTEGER NOT NULL DEFAULT 0,
          estimated_call_count INTEGER NOT NULL DEFAULT 0,
          missing_call_count INTEGER NOT NULL DEFAULT 0,
          not_called_count INTEGER NOT NULL DEFAULT 0,
          input_tokens INTEGER NOT NULL DEFAULT 0,
          cached_input_tokens INTEGER NOT NULL DEFAULT 0,
          cache_read_input_tokens INTEGER NOT NULL DEFAULT 0,
          provider_cached_input_tokens INTEGER NOT NULL DEFAULT 0,
          provider_cache_read_input_tokens INTEGER NOT NULL DEFAULT 0,
          cache_creation_input_tokens INTEGER NOT NULL DEFAULT 0,
          uncached_input_tokens INTEGER NOT NULL DEFAULT 0,
          output_tokens INTEGER NOT NULL DEFAULT 0,
          reasoning_output_tokens INTEGER NOT NULL DEFAULT 0,
          total_tokens INTEGER NOT NULL DEFAULT 0,
          context_window INTEGER NOT NULL DEFAULT 0,
          latency_ms INTEGER NOT NULL DEFAULT 0,
          cache_observed_input_tokens INTEGER NOT NULL DEFAULT 0,
          cache_observed_call_count INTEGER NOT NULL DEFAULT 0,
          cache_unobserved_call_count INTEGER NOT NULL DEFAULT 0,
          skipped INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY (day, provider, model, session_id, agent_id)
        );
        CREATE INDEX IF NOT EXISTS idx_usage_daily_rollup_provider_model_day ON usage_daily_rollup(provider, model, day);
        CREATE INDEX IF NOT EXISTS idx_usage_daily_rollup_session_provider_model_day ON usage_daily_rollup(session_id, provider, model, day);
        CREATE INDEX IF NOT EXISTS idx_usage_daily_rollup_agent_provider_model_day ON usage_daily_rollup(agent_id, provider, model, day);
        CREATE INDEX IF NOT EXISTS idx_usage_daily_rollup_session_agent_day ON usage_daily_rollup(session_id, agent_id, day);
        CREATE TABLE IF NOT EXISTS usage_rollup_meta (
          id INTEGER PRIMARY KEY CHECK (id = 1),
          rollup_version INTEGER NOT NULL,
          backfilled_at TEXT NOT NULL
        );
        """
    )
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(usage_events)")}
    if "cache_usage_observed" not in columns:
        try:
            conn.execute(
                "ALTER TABLE usage_events ADD COLUMN cache_usage_observed INTEGER NOT NULL DEFAULT 0"
            )
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
    if "cache_usage_missing_reason" not in columns:
        try:
            conn.execute(
                "ALTER TABLE usage_events ADD COLUMN cache_usage_missing_reason TEXT NOT NULL DEFAULT ''"
            )
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
    _ensure_usage_rollup(conn)
    conn.commit()


def _normalize_event(event: UsageLedgerEvent) -> UsageLedgerEvent:
    now = _utcnow()
    event_id = str(event.event_id or "").strip()
    if not event_id:
        event_id = f"usage-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(6)}"
    updates: dict[str, Any] = {
        "event_id": event_id,
        "recorded_at": str(event.recorded_at or now).strip() or now,
        "source": str(event.source or "missing").strip() or "missing",
        "scope_kind": _safe_text(event.scope_kind, default="unknown"),
        "session_id": _safe_text(event.session_id),
        "conversation_id": _safe_text(event.conversation_id),
        "turn_id": _safe_text(event.turn_id),
        "agent_id": _safe_text(event.agent_id),
        "team_id": _safe_text(event.team_id),
        "provider": _safe_text(event.provider),
        "model": _safe_text(event.model),
        "profile_id": _safe_text(event.profile_id),
        "transport": _safe_text(event.transport),
        "runtime_scene_id": _safe_text(event.runtime_scene_id),
        "provider_usage_keys": _sanitize_provider_usage_keys(event.provider_usage_keys),
    }
    for field_name in NUMERIC_EVENT_FIELDS:
        updates[field_name] = _coerce_nonnegative_int(getattr(event, field_name, 0))
    cache_usage_observed = event.cache_usage_observed
    if cache_usage_observed is None:
        cache_usage_observed = any(
            updates[field_name] > 0
            for field_name in (
                "cached_input_tokens",
                "cache_read_input_tokens",
                "cache_creation_input_tokens",
            )
        )
    updates["cache_usage_observed"] = bool(cache_usage_observed)
    missing_reason = _safe_text(event.cache_usage_missing_reason)
    if not cache_usage_observed and not missing_reason and updates["source"] == "provider_usage":
        missing_reason = "provider_cache_usage_missing"
    updates["cache_usage_missing_reason"] = missing_reason if not cache_usage_observed else ""
    return replace(event, **updates)


def _derive_rollup_filters(filters: dict[str, str], last_row: sqlite3.Row | None) -> dict[str, str]:
    rollup_filters = {
        "sessionId": str(filters.get("sessionId") or "").strip(),
        "agentId": str(filters.get("agentId") or "").strip(),
    }
    if last_row is None:
        return rollup_filters
    if not rollup_filters["sessionId"]:
        rollup_filters["sessionId"] = str(last_row["session_id"] or "").strip()
    if not rollup_filters["agentId"]:
        rollup_filters["agentId"] = str(last_row["agent_id"] or "").strip()
    return rollup_filters


def _row_to_last_usage(row: sqlite3.Row | None) -> dict[str, Any]:
    if row is None:
        return {
            "source": "not_called",
            "inputTokens": 0,
            "cachedInputTokens": 0,
            "cacheReadInputTokens": 0,
            "cacheCreationInputTokens": 0,
            "uncachedInputTokens": 0,
            "outputTokens": 0,
            "reasoningOutputTokens": 0,
            "totalTokens": 0,
            "cacheHitRate": 0.0,
            "cacheUsageObserved": False,
            "cacheUsageMissingReason": "not_called",
        }
    input_tokens = _coerce_nonnegative_int(row["input_tokens"])
    cache_usage_observed = bool(_coerce_nonnegative_int(row["cache_usage_observed"]))
    cached_tokens = _coerce_nonnegative_int(row["cached_input_tokens"]) if cache_usage_observed else 0
    cache_read_tokens = (
        _coerce_nonnegative_int(row["cache_read_input_tokens"]) or cached_tokens
    ) if cache_usage_observed else 0
    output_tokens = _coerce_nonnegative_int(row["output_tokens"])
    total_tokens = _coerce_nonnegative_int(row["total_tokens"]) or (input_tokens + output_tokens)
    uncached_tokens = _coerce_nonnegative_int(row["uncached_input_tokens"]) if cache_usage_observed else 0
    if cache_usage_observed and input_tokens and not uncached_tokens:
        uncached_tokens = max(0, input_tokens - cached_tokens)
    return {
        "eventId": str(row["event_id"] or ""),
        "recordedAt": str(row["recorded_at"] or ""),
        "source": str(row["source"] or "missing"),
        "scopeKind": str(row["scope_kind"] or ""),
        "sessionId": str(row["session_id"] or ""),
        "conversationId": str(row["conversation_id"] or ""),
        "turnId": str(row["turn_id"] or ""),
        "agentId": str(row["agent_id"] or ""),
        "teamId": str(row["team_id"] or ""),
        "provider": str(row["provider"] or ""),
        "model": str(row["model"] or ""),
        "profileId": str(row["profile_id"] or ""),
        "transport": str(row["transport"] or ""),
        "inputTokens": input_tokens,
        "cachedInputTokens": cached_tokens,
        "cacheReadInputTokens": cache_read_tokens,
        "cacheCreationInputTokens": (
            _coerce_nonnegative_int(row["cache_creation_input_tokens"])
            if cache_usage_observed
            else 0
        ),
        "uncachedInputTokens": uncached_tokens,
        "outputTokens": output_tokens,
        "reasoningOutputTokens": _coerce_nonnegative_int(row["reasoning_output_tokens"]),
        "totalTokens": total_tokens,
        "contextWindow": _coerce_nonnegative_int(row["context_window"]),
        "latencyMs": _coerce_nonnegative_int(row["latency_ms"]),
        "runtimeSceneId": str(row["runtime_scene_id"] or ""),
        "providerUsageKeys": _provider_usage_keys_from_row(row),
        "cacheUsageObserved": cache_usage_observed,
        "cacheUsageMissingReason": (
            str(row["cache_usage_missing_reason"] or "").strip()
            or ("provider_cache_usage_missing" if not cache_usage_observed else "")
        ),
        "cacheHitRate": round(cached_tokens / input_tokens, 4)
        if cache_usage_observed and input_tokens > 0
        else 0.0,
    }


def _provider_usage_keys_from_row(row: sqlite3.Row) -> list[str]:
    try:
        payload = json.loads(str(row["provider_usage_keys_json"] or "[]"))
    except json.JSONDecodeError:
        return []
    return _sanitize_provider_usage_keys(payload if isinstance(payload, list) else [])


def _sanitize_provider_usage_keys(keys: list[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for key in keys:
        value = str(key or "").strip()
        if not value or "\n" in value or "\r" in value or len(value) > 128:
            continue
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _safe_text(value: Any, *, default: str = "") -> str:
    text = str(value or "").strip()
    return text if text else default


def _coerce_nonnegative_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _coerce_nonnegative_float(value: Any, *, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, parsed)


def _utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
