"""Dawn 科研平台 R1：可靠科研账本最小内核。

这个模块只负责科研项目、科研轮次和实验规格的持久化与受权状态推进，
不调用模型、不启动 GPU 作业、不写团队知识库。它是后续知识流与模型作业
共用的可信底座。

关键不变量：

- 每次写入在同一个 SQLite 事务里提交业务状态、修订号、领域事件、
  事务发件箱与幂等结果；任何一步失败都整体回滚。
- 更新命令必须携带 `expected_revision`，与当前权威修订不一致时抛出
  `ResearchLedgerRevisionConflictError` 并附带 `current_revision`。
- 幂等键作用域为 `team_id + actor_id + idempotency_key`。相同作用域下
  相同请求返回原落库响应，不产生新事件；同键异体明确冲突。
- 领域事件只追加不可改；发件箱读取待投递项，确认幂等、重试保留待投递。
- 角色权限、提案者/执行者/评审者独立性由领域服务校验。
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
RULE_VERSION = "research-ledger.rules.v1"
MAX_SPEC_CHARS = 262_144
MAX_EVENT_PAGE_SIZE = 500
MAX_OUTBOX_PAGE_SIZE = 500


class Role(StrEnum):
    """科研团队内由账本识别的执行身份。"""

    RESEARCH_LEAD = "research_lead"
    RESEARCH_MENTOR = "research_mentor"
    RESEARCH_ASSISTANT = "research_assistant"
    EXECUTOR = "executor"
    INDEPENDENT_REVIEWER = "independent_reviewer"


_ROLE_VALUES = frozenset(role.value for role in Role)
_AGGREGATE_TYPES = frozenset({"project", "round", "experiment"})
_ROUND_ACTIVE_STATUSES = frozenset({"draft", "ready", "running", "reviewing"})
_ROUND_TERMINAL_STATUSES = frozenset({"completed", "closed"})
_EXPERIMENT_TERMINAL_STATUSES = frozenset({"accepted", "rejected"})
_REVIEW_VERDICTS = frozenset({"passed", "rejected"})
_FINAL_DECISIONS = frozenset({"accepted", "rejected"})


@dataclass(frozen=True, slots=True)
class Actor:
    """命令发起者：稳定的执行身份与团队角色分别校验。"""

    actor_id: str
    role: str


class ResearchLedgerError(Exception):
    """科研账本异常基类。"""


class ResearchLedgerValidationError(ResearchLedgerError):
    """输入不符合账本契约。"""


class ResearchLedgerNotFoundError(ResearchLedgerError):
    """聚合不存在，或不属于当前团队。"""


class ResearchLedgerSchemaError(ResearchLedgerError):
    """数据库模式版本不受支持或数据库文件异常。"""


class ResearchLedgerPermissionError(ResearchLedgerError):
    """角色越权，或违反提案/执行/评审独立性。"""

    def __init__(
        self,
        message: str,
        *,
        command: str,
        actor_id: str,
        role: str,
        reason: str,
    ) -> None:
        super().__init__(message)
        self.command = command
        self.actor_id = actor_id
        self.role = role
        self.reason = reason


class ResearchLedgerRevisionConflictError(ResearchLedgerError):
    """乐观并发修订号冲突，附带当前权威修订。"""

    def __init__(
        self,
        message: str,
        *,
        aggregate_type: str,
        aggregate_id: str,
        expected_revision: int,
        current_revision: int,
    ) -> None:
        super().__init__(message)
        self.aggregate_type = aggregate_type
        self.aggregate_id = aggregate_id
        self.expected_revision = expected_revision
        self.current_revision = current_revision


class ResearchLedgerIdempotencyConflictError(ResearchLedgerError):
    """相同幂等键被用于不同请求内容。"""

    def __init__(
        self,
        message: str,
        *,
        team_id: str,
        actor_id: str,
        idempotency_key: str,
    ) -> None:
        super().__init__(message)
        self.team_id = team_id
        self.actor_id = actor_id
        self.idempotency_key = idempotency_key


class ResearchLedgerIllegalTransitionError(ResearchLedgerError):
    """当前状态不允许该命令，或前置聚合尚未就绪。"""

    def __init__(
        self,
        message: str,
        *,
        aggregate_type: str,
        aggregate_id: str,
        current_status: str,
        command: str,
    ) -> None:
        super().__init__(message)
        self.aggregate_type = aggregate_type
        self.aggregate_id = aggregate_id
        self.current_status = current_status
        self.command = command


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _clean_identifier(value: Any, field: str, *, max_length: int = 128) -> str:
    if not isinstance(value, str):
        raise ResearchLedgerValidationError(f"{field} 必须是字符串")
    cleaned = value.strip()
    if not cleaned:
        raise ResearchLedgerValidationError(f"{field} 不能为空")
    if len(cleaned) > max_length:
        raise ResearchLedgerValidationError(f"{field} 超过长度上限 {max_length}")
    return cleaned


def _clean_text(value: Any, field: str, *, max_length: int) -> str:
    if not isinstance(value, str):
        raise ResearchLedgerValidationError(f"{field} 必须是字符串")
    cleaned = value.strip()
    if not cleaned:
        raise ResearchLedgerValidationError(f"{field} 不能为空")
    if len(cleaned) > max_length:
        raise ResearchLedgerValidationError(f"{field} 超过长度上限 {max_length}")
    return cleaned


def _clean_optional_text(value: Any, field: str, *, max_length: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ResearchLedgerValidationError(f"{field} 必须是字符串")
    cleaned = value.strip()
    if len(cleaned) > max_length:
        raise ResearchLedgerValidationError(f"{field} 超过长度上限 {max_length}")
    return cleaned


def _clean_non_negative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ResearchLedgerValidationError(f"{field} 必须是非负整数")
    return value


def _clean_limit(value: Any, *, maximum: int) -> int:
    limit = _clean_non_negative_int(value, "limit")
    if limit < 1 or limit > maximum:
        raise ResearchLedgerValidationError(f"limit 必须在 1 到 {maximum} 之间")
    return limit


def _normalize_actor(actor: Any) -> Actor:
    if not isinstance(actor, Actor):
        raise ResearchLedgerValidationError("actor 必须是 Actor")
    actor_id = _clean_identifier(actor.actor_id, "actor.actor_id")
    raw_role = actor.role.value if isinstance(actor.role, StrEnum) else actor.role
    if not isinstance(raw_role, str):
        raise ResearchLedgerValidationError("actor.role 必须是字符串或 Role")
    role = raw_role.strip()
    if role not in _ROLE_VALUES:
        raise ResearchLedgerValidationError(f"未知角色: {role!r}")
    return Actor(actor_id=actor_id, role=role)


def _canonicalize(value: Any, *, path: str = "value") -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return str(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ResearchLedgerValidationError(f"{path} 不能包含 NaN 或 Infinity")
        return value
    if isinstance(value, (list, tuple)):
        return [
            _canonicalize(item, path=f"{path}[{index}]")
            for index, item in enumerate(value)
        ]
    if isinstance(value, Mapping):
        for key in value:
            if not isinstance(key, str):
                raise ResearchLedgerValidationError(
                    f"{path} 含有非字符串对象键: {type(key).__name__}"
                )
        return {
            str(key): _canonicalize(value[key], path=f"{path}.{key}")
            for key in sorted(value)
        }
    raise ResearchLedgerValidationError(
        f"{path} 含不支持的值类型: {type(value).__name__}"
    )


def _dump_canonical(normalized: Any) -> str:
    return json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _canonical_digest(value: Any) -> str:
    encoded = _dump_canonical(_canonicalize(value)).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _request_digest(
    command: str,
    *,
    team_id: str,
    actor: Actor,
    expected_revision: int,
    fields: Mapping[str, Any],
) -> str:
    return _canonical_digest(
        {
            "command": command,
            "teamId": team_id,
            "actorId": actor.actor_id,
            "actorRole": actor.role,
            "expectedRevision": expected_revision,
            "fields": dict(fields),
        }
    )


_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE research_projects (
        id TEXT PRIMARY KEY,
        team_id TEXT NOT NULL CHECK(length(team_id) > 0),
        title TEXT NOT NULL CHECK(length(title) > 0),
        research_direction TEXT NOT NULL CHECK(length(research_direction) > 0),
        status TEXT NOT NULL CHECK(status IN ('active', 'closed')),
        revision INTEGER NOT NULL CHECK(revision >= 1),
        created_by TEXT NOT NULL CHECK(length(created_by) > 0),
        created_role TEXT NOT NULL CHECK(length(created_role) > 0),
        created_at TEXT NOT NULL CHECK(length(created_at) > 0),
        updated_at TEXT NOT NULL CHECK(length(updated_at) > 0),
        UNIQUE(team_id, id)
    ) STRICT
    """,
    """
    CREATE TABLE research_rounds (
        id TEXT PRIMARY KEY,
        team_id TEXT NOT NULL CHECK(length(team_id) > 0),
        project_id TEXT NOT NULL,
        title TEXT NOT NULL CHECK(length(title) > 0),
        objective TEXT NOT NULL CHECK(length(objective) > 0),
        status TEXT NOT NULL CHECK(
            status IN ('draft', 'ready', 'running', 'reviewing', 'completed', 'closed')
        ),
        revision INTEGER NOT NULL CHECK(revision >= 1),
        created_by TEXT NOT NULL CHECK(length(created_by) > 0),
        created_role TEXT NOT NULL CHECK(length(created_role) > 0),
        created_at TEXT NOT NULL CHECK(length(created_at) > 0),
        updated_at TEXT NOT NULL CHECK(length(updated_at) > 0),
        UNIQUE(team_id, id),
        UNIQUE(team_id, project_id, id),
        FOREIGN KEY(team_id, project_id)
            REFERENCES research_projects(team_id, id)
            ON DELETE RESTRICT ON UPDATE RESTRICT
    ) STRICT
    """,
    """
    CREATE TABLE experiment_specs (
        id TEXT PRIMARY KEY,
        team_id TEXT NOT NULL CHECK(length(team_id) > 0),
        project_id TEXT NOT NULL,
        round_id TEXT NOT NULL,
        title TEXT NOT NULL CHECK(length(title) > 0),
        spec_json TEXT NOT NULL,
        spec_digest TEXT NOT NULL CHECK(length(spec_digest) = 64),
        status TEXT NOT NULL CHECK(
            status IN (
                'proposed', 'approved', 'running', 'awaiting_review',
                'reviewed', 'accepted', 'rejected'
            )
        ),
        revision INTEGER NOT NULL CHECK(revision >= 1),
        proposed_by TEXT NOT NULL CHECK(length(proposed_by) > 0),
        proposed_role TEXT NOT NULL CHECK(length(proposed_role) > 0),
        proposed_at TEXT NOT NULL CHECK(length(proposed_at) > 0),
        approved_by TEXT,
        approved_role TEXT,
        approved_at TEXT,
        executed_by TEXT,
        executed_role TEXT,
        started_at TEXT,
        submitted_by TEXT,
        submitted_role TEXT,
        submitted_at TEXT,
        reviewed_by TEXT,
        reviewed_role TEXT,
        reviewed_at TEXT,
        review_verdict TEXT CHECK(
            review_verdict IS NULL OR review_verdict IN ('passed', 'rejected')
        ),
        review_summary TEXT NOT NULL DEFAULT '',
        decided_by TEXT,
        decided_role TEXT,
        decided_at TEXT,
        decision TEXT CHECK(decision IS NULL OR decision IN ('accepted', 'rejected')),
        updated_at TEXT NOT NULL CHECK(length(updated_at) > 0),
        UNIQUE(team_id, id),
        FOREIGN KEY(team_id, project_id, round_id)
            REFERENCES research_rounds(team_id, project_id, id)
            ON DELETE RESTRICT ON UPDATE RESTRICT
    ) STRICT
    """,
    """
    CREATE TABLE ledger_events (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL UNIQUE,
        team_id TEXT NOT NULL CHECK(length(team_id) > 0),
        aggregate_type TEXT NOT NULL CHECK(
            aggregate_type IN ('project', 'round', 'experiment')
        ),
        aggregate_id TEXT NOT NULL,
        aggregate_revision INTEGER NOT NULL CHECK(aggregate_revision >= 1),
        previous_revision INTEGER NOT NULL CHECK(previous_revision >= 0),
        event_type TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        actor_role TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        rule_version TEXT NOT NULL,
        request_digest TEXT NOT NULL CHECK(length(request_digest) = 64),
        payload_json TEXT NOT NULL,
        UNIQUE(team_id, aggregate_type, aggregate_id, aggregate_revision)
    ) STRICT
    """,
    """
    CREATE TABLE outbox_messages (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        message_id TEXT NOT NULL UNIQUE,
        event_id TEXT NOT NULL UNIQUE,
        team_id TEXT NOT NULL CHECK(length(team_id) > 0),
        topic TEXT NOT NULL,
        aggregate_type TEXT NOT NULL,
        aggregate_id TEXT NOT NULL,
        aggregate_revision INTEGER NOT NULL CHECK(aggregate_revision >= 1),
        payload_json TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending', 'delivered')),
        attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
        last_error TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        delivered_at TEXT,
        confirmed_by TEXT NOT NULL DEFAULT '',
        FOREIGN KEY(event_id) REFERENCES ledger_events(event_id) ON DELETE RESTRICT
    ) STRICT
    """,
    """
    CREATE TABLE idempotency_records (
        team_id TEXT NOT NULL CHECK(length(team_id) > 0),
        actor_id TEXT NOT NULL CHECK(length(actor_id) > 0),
        idempotency_key TEXT NOT NULL CHECK(length(idempotency_key) > 0),
        command_type TEXT NOT NULL,
        request_digest TEXT NOT NULL CHECK(length(request_digest) = 64),
        response_json TEXT NOT NULL,
        aggregate_type TEXT NOT NULL,
        aggregate_id TEXT NOT NULL,
        aggregate_revision INTEGER NOT NULL CHECK(aggregate_revision >= 1),
        created_at TEXT NOT NULL,
        PRIMARY KEY(team_id, actor_id, idempotency_key)
    ) STRICT
    """,
    """
    CREATE INDEX idx_research_rounds_team_project
        ON research_rounds(team_id, project_id)
    """,
    """
    CREATE INDEX idx_experiment_specs_team_round
        ON experiment_specs(team_id, round_id, status)
    """,
    """
    CREATE INDEX idx_ledger_events_team_sequence
        ON ledger_events(team_id, sequence)
    """,
    """
    CREATE INDEX idx_ledger_events_aggregate
        ON ledger_events(team_id, aggregate_type, aggregate_id, sequence)
    """,
    """
    CREATE INDEX idx_outbox_team_pending
        ON outbox_messages(team_id, status, sequence)
    """,
    """
    CREATE TRIGGER trg_ledger_events_no_update
    BEFORE UPDATE ON ledger_events
    BEGIN
        SELECT RAISE(ABORT, 'ledger_events_are_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_ledger_events_no_delete
    BEFORE DELETE ON ledger_events
    BEGIN
        SELECT RAISE(ABORT, 'ledger_events_are_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_idempotency_records_no_update
    BEFORE UPDATE ON idempotency_records
    BEGIN
        SELECT RAISE(ABORT, 'idempotency_records_are_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_idempotency_records_no_delete
    BEFORE DELETE ON idempotency_records
    BEGIN
        SELECT RAISE(ABORT, 'idempotency_records_are_immutable');
    END
    """,
)

_REQUIRED_TABLES = frozenset(
    {
        "research_projects",
        "research_rounds",
        "experiment_specs",
        "ledger_events",
        "outbox_messages",
        "idempotency_records",
    }
)


def _project_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "projectId": row["id"],
        "teamId": row["team_id"],
        "title": row["title"],
        "researchDirection": row["research_direction"],
        "status": row["status"],
        "revision": row["revision"],
        "createdBy": row["created_by"],
        "createdRole": row["created_role"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _round_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "roundId": row["id"],
        "teamId": row["team_id"],
        "projectId": row["project_id"],
        "title": row["title"],
        "objective": row["objective"],
        "status": row["status"],
        "revision": row["revision"],
        "createdBy": row["created_by"],
        "createdRole": row["created_role"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _experiment_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "experimentId": row["id"],
        "teamId": row["team_id"],
        "projectId": row["project_id"],
        "roundId": row["round_id"],
        "title": row["title"],
        "spec": json.loads(row["spec_json"]),
        "specDigest": row["spec_digest"],
        "status": row["status"],
        "revision": row["revision"],
        "proposedBy": row["proposed_by"],
        "proposedRole": row["proposed_role"],
        "proposedAt": row["proposed_at"],
        "approvedBy": row["approved_by"],
        "approvedRole": row["approved_role"],
        "approvedAt": row["approved_at"],
        "executedBy": row["executed_by"],
        "executedRole": row["executed_role"],
        "startedAt": row["started_at"],
        "submittedBy": row["submitted_by"],
        "submittedRole": row["submitted_role"],
        "submittedAt": row["submitted_at"],
        "reviewedBy": row["reviewed_by"],
        "reviewedRole": row["reviewed_role"],
        "reviewedAt": row["reviewed_at"],
        "reviewVerdict": row["review_verdict"],
        "reviewSummary": row["review_summary"],
        "decidedBy": row["decided_by"],
        "decidedRole": row["decided_role"],
        "decidedAt": row["decided_at"],
        "decision": row["decision"],
        "updatedAt": row["updated_at"],
    }


def _event_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "sequence": row["sequence"],
        "eventId": row["event_id"],
        "teamId": row["team_id"],
        "aggregateType": row["aggregate_type"],
        "aggregateId": row["aggregate_id"],
        "aggregateRevision": row["aggregate_revision"],
        "previousRevision": row["previous_revision"],
        "eventType": row["event_type"],
        "actorId": row["actor_id"],
        "actorRole": row["actor_role"],
        "occurredAt": row["occurred_at"],
        "ruleVersion": row["rule_version"],
        "requestDigest": row["request_digest"],
        "payload": json.loads(row["payload_json"]),
    }


def _outbox_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "sequence": row["sequence"],
        "messageId": row["message_id"],
        "eventId": row["event_id"],
        "teamId": row["team_id"],
        "topic": row["topic"],
        "aggregateType": row["aggregate_type"],
        "aggregateId": row["aggregate_id"],
        "aggregateRevision": row["aggregate_revision"],
        "status": row["status"],
        "attempts": row["attempts"],
        "lastError": row["last_error"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "deliveredAt": row["delivered_at"],
        "confirmedBy": row["confirmed_by"],
        "payload": json.loads(row["payload_json"]),
    }


class ResearchLedgerService:
    """可靠科研账本：连接按操作新建，写入使用显式 `BEGIN IMMEDIATE`。"""

    def __init__(
        self,
        database_path: str | Path,
        *,
        busy_timeout_ms: int = 5000,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if isinstance(database_path, str) and database_path.strip() == ":memory:":
            raise ResearchLedgerValidationError(
                "科研账本必须使用文件数据库，不能使用 :memory:"
            )
        self.database_path = Path(database_path)
        if not str(self.database_path).strip():
            raise ResearchLedgerValidationError("database_path 不能为空")
        timeout = _clean_non_negative_int(busy_timeout_ms, "busy_timeout_ms")
        if timeout < 1:
            raise ResearchLedgerValidationError("busy_timeout_ms 必须大于 0")
        self._busy_timeout_ms = timeout
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._initialize()

    # ------------------------------------------------------------------
    # 基础设施
    # ------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            str(self.database_path),
            timeout=self._busy_timeout_ms / 1000.0,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout={self._busy_timeout_ms}")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA trusted_schema=OFF")
        return connection

    def _initialize(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = self._connect()
        try:
            mode_row = connection.execute("PRAGMA journal_mode=WAL").fetchone()
            mode = str(mode_row[0]).lower() if mode_row else ""
            if mode != "wal":
                raise ResearchLedgerSchemaError(
                    f"科研账本需要 WAL 模式，当前 journal_mode={mode or 'unknown'}"
                )
            connection.execute("BEGIN IMMEDIATE")
            try:
                version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                if version > SCHEMA_VERSION:
                    raise ResearchLedgerSchemaError(
                        f"数据库模式版本 {version} 高于当前支持的 {SCHEMA_VERSION}"
                    )
                names = {
                    str(row[0])
                    for row in connection.execute(
                        "SELECT name FROM sqlite_schema "
                        "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                    )
                }
                if version == 0:
                    if names:
                        raise ResearchLedgerSchemaError(
                            "无法把已有未版本化数据表当作科研账本初始化"
                        )
                    for statement in _SCHEMA_STATEMENTS:
                        connection.execute(statement)
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                elif version == SCHEMA_VERSION:
                    missing = _REQUIRED_TABLES - names
                    if missing:
                        raise ResearchLedgerSchemaError(
                            f"科研账本数据库缺少数据表: {sorted(missing)}"
                        )
                else:
                    raise ResearchLedgerSchemaError(
                        f"不支持的科研账本模式版本 {version}"
                    )
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        finally:
            connection.close()

    def _assert_schema(self, connection: sqlite3.Connection) -> None:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version != SCHEMA_VERSION:
            raise ResearchLedgerSchemaError(
                f"科研账本模式版本 {version} 与要求的 {SCHEMA_VERSION} 不一致"
            )

    def _now(self) -> str:
        value = self._clock()
        if not isinstance(value, datetime):
            raise ResearchLedgerValidationError("clock 必须返回 datetime")
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return (
            value.astimezone(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )

    def _execute_write(
        self,
        *,
        team_id: str,
        actor: Actor,
        idempotency_key: str,
        command: str,
        expected_revision: int,
        fields: Mapping[str, Any],
        mutate: Callable[[sqlite3.Connection, str], dict[str, Any]],
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        key = _clean_identifier(idempotency_key, "idempotency_key", max_length=256)
        revision = _clean_non_negative_int(expected_revision, "expected_revision")
        request_digest = _request_digest(
            command,
            team_id=team,
            actor=normalized_actor,
            expected_revision=revision,
            fields=fields,
        )
        connection = self._connect()
        try:
            self._assert_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT command_type, request_digest, response_json "
                "FROM idempotency_records "
                "WHERE team_id=? AND actor_id=? AND idempotency_key=?",
                (team, normalized_actor.actor_id, key),
            ).fetchone()
            if existing is not None:
                if (
                    existing["command_type"] != command
                    or existing["request_digest"] != request_digest
                ):
                    raise ResearchLedgerIdempotencyConflictError(
                        "同一幂等键被用于不同请求内容",
                        team_id=team,
                        actor_id=normalized_actor.actor_id,
                        idempotency_key=key,
                    )
                connection.execute("ROLLBACK")
                return json.loads(existing["response_json"])

            now = self._now()
            result = mutate(connection, now)
            response_json = _dump_canonical(_canonicalize(result))
            connection.execute(
                "INSERT INTO idempotency_records ("
                "team_id, actor_id, idempotency_key, command_type, request_digest, "
                "response_json, aggregate_type, aggregate_id, aggregate_revision, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    team,
                    normalized_actor.actor_id,
                    key,
                    command,
                    request_digest,
                    response_json,
                    result["aggregateType"],
                    result["aggregateId"],
                    result["revision"],
                    now,
                ),
            )
            connection.execute("COMMIT")
            return result
        except BaseException:
            if connection.in_transaction:
                try:
                    connection.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise
        finally:
            connection.close()

    def _record_success(
        self,
        connection: sqlite3.Connection,
        *,
        team_id: str,
        actor: Actor,
        command: str,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        previous_revision: int,
        snapshot: dict[str, Any],
        request_digest: str,
        now: str,
    ) -> dict[str, Any]:
        revision = int(snapshot["revision"])
        event_id = _new_id("evt")
        message_id = _new_id("out")
        payload_obj = {"snapshot": snapshot}
        payload_json = _dump_canonical(payload_obj)
        cursor = connection.execute(
            "INSERT INTO ledger_events ("
            "event_id, team_id, aggregate_type, aggregate_id, aggregate_revision, "
            "previous_revision, event_type, actor_id, actor_role, occurred_at, "
            "rule_version, request_digest, payload_json"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event_id,
                team_id,
                aggregate_type,
                aggregate_id,
                revision,
                previous_revision,
                event_type,
                actor.actor_id,
                actor.role,
                now,
                RULE_VERSION,
                request_digest,
                payload_json,
            ),
        )
        event_sequence = int(cursor.lastrowid)
        envelope = {
            "eventId": event_id,
            "eventType": event_type,
            "eventSequence": event_sequence,
            "teamId": team_id,
            "aggregateType": aggregate_type,
            "aggregateId": aggregate_id,
            "aggregateRevision": revision,
            "previousRevision": previous_revision,
            "actorId": actor.actor_id,
            "actorRole": actor.role,
            "occurredAt": now,
            "ruleVersion": RULE_VERSION,
            "requestDigest": request_digest,
            "payload": payload_obj,
        }
        connection.execute(
            "INSERT INTO outbox_messages ("
            "message_id, event_id, team_id, topic, aggregate_type, aggregate_id, "
            "aggregate_revision, payload_json, status, attempts, last_error, "
            "created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, '', ?, ?)",
            (
                message_id,
                event_id,
                team_id,
                event_type,
                aggregate_type,
                aggregate_id,
                revision,
                _dump_canonical(envelope),
                now,
                now,
            ),
        )
        return {
            "command": command,
            "aggregateType": aggregate_type,
            "aggregateId": aggregate_id,
            "revision": revision,
            "status": snapshot["status"],
            "previousRevision": previous_revision,
            "eventId": event_id,
            "eventType": event_type,
            "eventSequence": event_sequence,
            "outboxMessageId": message_id,
            "requestDigest": request_digest,
            "ruleVersion": RULE_VERSION,
            "appliedAt": now,
            "aggregate": snapshot,
        }

    # ------------------------------------------------------------------
    # 内部读取与校验
    # ------------------------------------------------------------------

    @staticmethod
    def _require_roles(
        actor: Actor,
        allowed: set[str] | frozenset[str],
        *,
        command: str,
    ) -> None:
        if actor.role not in allowed:
            raise ResearchLedgerPermissionError(
                f"角色 {actor.role} 无权执行 {command}",
                command=command,
                actor_id=actor.actor_id,
                role=actor.role,
                reason="role_not_allowed",
            )

    @staticmethod
    def _require_revision(
        expected_revision: int,
        current_revision: int,
        *,
        aggregate_type: str,
        aggregate_id: str,
    ) -> None:
        if expected_revision != current_revision:
            raise ResearchLedgerRevisionConflictError(
                f"{aggregate_type} {aggregate_id or '<new>'} 修订冲突: "
                f"期望 {expected_revision}，当前 {current_revision}",
                aggregate_type=aggregate_type,
                aggregate_id=aggregate_id,
                expected_revision=expected_revision,
                current_revision=current_revision,
            )

    @staticmethod
    def _require_status(
        current_status: str,
        allowed: set[str] | frozenset[str],
        *,
        aggregate_type: str,
        aggregate_id: str,
        command: str,
    ) -> None:
        if current_status not in allowed:
            raise ResearchLedgerIllegalTransitionError(
                f"{aggregate_type} {aggregate_id} 在状态 {current_status} 下不能执行 {command}",
                aggregate_type=aggregate_type,
                aggregate_id=aggregate_id,
                current_status=current_status,
                command=command,
            )

    def _load_project(
        self, connection: sqlite3.Connection, team_id: str, project_id: str
    ) -> dict[str, Any]:
        row = connection.execute(
            "SELECT * FROM research_projects WHERE team_id=? AND id=?",
            (team_id, project_id),
        ).fetchone()
        if row is None:
            raise ResearchLedgerNotFoundError(
                f"科研项目 {project_id!r} 不存在于团队 {team_id!r}"
            )
        return _project_snapshot(row)

    def _load_round(
        self, connection: sqlite3.Connection, team_id: str, round_id: str
    ) -> dict[str, Any]:
        row = connection.execute(
            "SELECT * FROM research_rounds WHERE team_id=? AND id=?",
            (team_id, round_id),
        ).fetchone()
        if row is None:
            raise ResearchLedgerNotFoundError(
                f"科研轮次 {round_id!r} 不存在于团队 {team_id!r}"
            )
        return _round_snapshot(row)

    def _load_experiment(
        self, connection: sqlite3.Connection, team_id: str, experiment_id: str
    ) -> dict[str, Any]:
        row = connection.execute(
            "SELECT * FROM experiment_specs WHERE team_id=? AND id=?",
            (team_id, experiment_id),
        ).fetchone()
        if row is None:
            raise ResearchLedgerNotFoundError(
                f"实验规格 {experiment_id!r} 不存在于团队 {team_id!r}"
            )
        return _experiment_snapshot(row)

    def _require_project_active(self, project: dict[str, Any], *, command: str) -> None:
        if project["status"] != "active":
            raise ResearchLedgerIllegalTransitionError(
                f"科研项目 {project['projectId']} 已关闭，不能执行 {command}",
                aggregate_type="project",
                aggregate_id=project["projectId"],
                current_status=project["status"],
                command=command,
            )

    def _require_round_accepts_experiment(
        self,
        connection: sqlite3.Connection,
        *,
        team_id: str,
        round_record: dict[str, Any],
        allowed: set[str] | frozenset[str],
        command: str,
    ) -> None:
        self._require_status(
            round_record["status"],
            allowed,
            aggregate_type="round",
            aggregate_id=round_record["roundId"],
            command=command,
        )
        project = self._load_project(connection, team_id, round_record["projectId"])
        self._require_project_active(project, command=command)

    # ------------------------------------------------------------------
    # 科研项目命令
    # ------------------------------------------------------------------

    def create_project(
        self,
        *,
        team_id: str,
        actor: Actor,
        idempotency_key: str,
        title: str,
        research_direction: str,
        expected_revision: int = 0,
    ) -> dict[str, Any]:
        normalized_title = _clean_text(title, "title", max_length=300)
        normalized_direction = _clean_text(
            research_direction, "research_direction", max_length=4000
        )
        fields = {
            "title": normalized_title,
            "researchDirection": normalized_direction,
        }

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            normalized_actor = _normalize_actor(actor)
            self._require_roles(
                normalized_actor, {Role.RESEARCH_LEAD.value}, command="create_project"
            )
            self._require_revision(
                expected_revision, 0, aggregate_type="project", aggregate_id=""
            )
            project_id = _new_id("prj")
            snapshot = {
                "projectId": project_id,
                "teamId": team_id.strip(),
                "title": normalized_title,
                "researchDirection": normalized_direction,
                "status": "active",
                "revision": 1,
                "createdBy": normalized_actor.actor_id,
                "createdRole": normalized_actor.role,
                "createdAt": now,
                "updatedAt": now,
            }
            connection.execute(
                "INSERT INTO research_projects ("
                "id, team_id, title, research_direction, status, revision, "
                "created_by, created_role, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    project_id,
                    snapshot["teamId"],
                    normalized_title,
                    normalized_direction,
                    snapshot["status"],
                    1,
                    normalized_actor.actor_id,
                    normalized_actor.role,
                    now,
                    now,
                ),
            )
            return self._record_success(
                connection,
                team_id=snapshot["teamId"],
                actor=normalized_actor,
                command="create_project",
                event_type="project.created",
                aggregate_type="project",
                aggregate_id=project_id,
                previous_revision=0,
                snapshot=snapshot,
                request_digest=_request_digest(
                    "create_project",
                    team_id=snapshot["teamId"],
                    actor=normalized_actor,
                    expected_revision=expected_revision,
                    fields=fields,
                ),
                now=now,
            )

        return self._execute_write(
            team_id=team_id,
            actor=actor,
            idempotency_key=idempotency_key,
            command="create_project",
            expected_revision=expected_revision,
            fields=fields,
            mutate=mutate,
        )

    def update_project_direction(
        self,
        *,
        team_id: str,
        project_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
        research_direction: str,
    ) -> dict[str, Any]:
        normalized_project_id = _clean_identifier(project_id, "project_id")
        normalized_direction = _clean_text(
            research_direction, "research_direction", max_length=4000
        )
        fields = {
            "projectId": normalized_project_id,
            "researchDirection": normalized_direction,
        }

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            normalized_actor = _normalize_actor(actor)
            self._require_roles(
                normalized_actor,
                {Role.RESEARCH_LEAD.value},
                command="update_project_direction",
            )
            team = team_id.strip()
            current = self._load_project(connection, team, normalized_project_id)
            self._require_revision(
                expected_revision,
                current["revision"],
                aggregate_type="project",
                aggregate_id=normalized_project_id,
            )
            self._require_status(
                current["status"],
                {"active"},
                aggregate_type="project",
                aggregate_id=normalized_project_id,
                command="update_project_direction",
            )
            new_revision = current["revision"] + 1
            snapshot = {
                **current,
                "researchDirection": normalized_direction,
                "revision": new_revision,
                "updatedAt": now,
            }
            connection.execute(
                "UPDATE research_projects SET research_direction=?, revision=?, updated_at=? "
                "WHERE team_id=? AND id=?",
                (normalized_direction, new_revision, now, team, normalized_project_id),
            )
            return self._record_success(
                connection,
                team_id=team,
                actor=normalized_actor,
                command="update_project_direction",
                event_type="project.direction_updated",
                aggregate_type="project",
                aggregate_id=normalized_project_id,
                previous_revision=current["revision"],
                snapshot=snapshot,
                request_digest=_request_digest(
                    "update_project_direction",
                    team_id=team,
                    actor=normalized_actor,
                    expected_revision=expected_revision,
                    fields=fields,
                ),
                now=now,
            )

        return self._execute_write(
            team_id=team_id,
            actor=actor,
            idempotency_key=idempotency_key,
            command="update_project_direction",
            expected_revision=expected_revision,
            fields=fields,
            mutate=mutate,
        )

    def close_project(
        self,
        *,
        team_id: str,
        project_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        normalized_project_id = _clean_identifier(project_id, "project_id")
        fields = {"projectId": normalized_project_id}

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            normalized_actor = _normalize_actor(actor)
            self._require_roles(
                normalized_actor, {Role.RESEARCH_LEAD.value}, command="close_project"
            )
            team = team_id.strip()
            current = self._load_project(connection, team, normalized_project_id)
            self._require_revision(
                expected_revision,
                current["revision"],
                aggregate_type="project",
                aggregate_id=normalized_project_id,
            )
            self._require_status(
                current["status"],
                {"active"},
                aggregate_type="project",
                aggregate_id=normalized_project_id,
                command="close_project",
            )
            active_rounds = connection.execute(
                "SELECT COUNT(*) FROM research_rounds "
                "WHERE team_id=? AND project_id=? AND status NOT IN ('completed', 'closed')",
                (team, normalized_project_id),
            ).fetchone()[0]
            if int(active_rounds) > 0:
                raise ResearchLedgerIllegalTransitionError(
                    "科研项目仍有未结束的轮次，不能关闭",
                    aggregate_type="project",
                    aggregate_id=normalized_project_id,
                    current_status=current["status"],
                    command="close_project",
                )
            new_revision = current["revision"] + 1
            snapshot = {
                **current,
                "status": "closed",
                "revision": new_revision,
                "updatedAt": now,
            }
            connection.execute(
                "UPDATE research_projects SET status='closed', revision=?, updated_at=? "
                "WHERE team_id=? AND id=?",
                (new_revision, now, team, normalized_project_id),
            )
            return self._record_success(
                connection,
                team_id=team,
                actor=normalized_actor,
                command="close_project",
                event_type="project.closed",
                aggregate_type="project",
                aggregate_id=normalized_project_id,
                previous_revision=current["revision"],
                snapshot=snapshot,
                request_digest=_request_digest(
                    "close_project",
                    team_id=team,
                    actor=normalized_actor,
                    expected_revision=expected_revision,
                    fields=fields,
                ),
                now=now,
            )

        return self._execute_write(
            team_id=team_id,
            actor=actor,
            idempotency_key=idempotency_key,
            command="close_project",
            expected_revision=expected_revision,
            fields=fields,
            mutate=mutate,
        )

    # ------------------------------------------------------------------
    # 科研轮次命令
    # ------------------------------------------------------------------

    def create_round(
        self,
        *,
        team_id: str,
        project_id: str,
        actor: Actor,
        idempotency_key: str,
        title: str,
        objective: str,
        expected_revision: int = 0,
    ) -> dict[str, Any]:
        normalized_project_id = _clean_identifier(project_id, "project_id")
        normalized_title = _clean_text(title, "title", max_length=300)
        normalized_objective = _clean_text(objective, "objective", max_length=4000)
        fields = {
            "projectId": normalized_project_id,
            "title": normalized_title,
            "objective": normalized_objective,
        }

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            normalized_actor = _normalize_actor(actor)
            self._require_roles(
                normalized_actor, {Role.RESEARCH_LEAD.value}, command="create_round"
            )
            team = team_id.strip()
            project = self._load_project(connection, team, normalized_project_id)
            self._require_project_active(project, command="create_round")
            self._require_revision(
                expected_revision, 0, aggregate_type="round", aggregate_id=""
            )
            round_id = _new_id("rnd")
            snapshot = {
                "roundId": round_id,
                "teamId": team,
                "projectId": normalized_project_id,
                "title": normalized_title,
                "objective": normalized_objective,
                "status": "draft",
                "revision": 1,
                "createdBy": normalized_actor.actor_id,
                "createdRole": normalized_actor.role,
                "createdAt": now,
                "updatedAt": now,
            }
            connection.execute(
                "INSERT INTO research_rounds ("
                "id, team_id, project_id, title, objective, status, revision, "
                "created_by, created_role, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    round_id,
                    team,
                    normalized_project_id,
                    normalized_title,
                    normalized_objective,
                    "draft",
                    1,
                    normalized_actor.actor_id,
                    normalized_actor.role,
                    now,
                    now,
                ),
            )
            return self._record_success(
                connection,
                team_id=team,
                actor=normalized_actor,
                command="create_round",
                event_type="round.created",
                aggregate_type="round",
                aggregate_id=round_id,
                previous_revision=0,
                snapshot=snapshot,
                request_digest=_request_digest(
                    "create_round",
                    team_id=team,
                    actor=normalized_actor,
                    expected_revision=expected_revision,
                    fields=fields,
                ),
                now=now,
            )

        return self._execute_write(
            team_id=team_id,
            actor=actor,
            idempotency_key=idempotency_key,
            command="create_round",
            expected_revision=expected_revision,
            fields=fields,
            mutate=mutate,
        )

    def _transition_round(
        self,
        *,
        team_id: str,
        round_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
        command: str,
        event_type: str,
        allowed_roles: set[str] | frozenset[str],
        allowed_statuses: set[str] | frozenset[str],
        next_status: str,
        precheck: Callable[[sqlite3.Connection, dict[str, Any], dict[str, Any]], None]
        | None = None,
    ) -> dict[str, Any]:
        normalized_round_id = _clean_identifier(round_id, "round_id")
        fields = {"roundId": normalized_round_id}

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            normalized_actor = _normalize_actor(actor)
            self._require_roles(normalized_actor, allowed_roles, command=command)
            team = team_id.strip()
            current = self._load_round(connection, team, normalized_round_id)
            self._require_revision(
                expected_revision,
                current["revision"],
                aggregate_type="round",
                aggregate_id=normalized_round_id,
            )
            project = self._load_project(connection, team, current["projectId"])
            self._require_project_active(project, command=command)
            self._require_status(
                current["status"],
                allowed_statuses,
                aggregate_type="round",
                aggregate_id=normalized_round_id,
                command=command,
            )
            if precheck is not None:
                precheck(connection, current, project)
            new_revision = current["revision"] + 1
            snapshot = {
                **current,
                "status": next_status,
                "revision": new_revision,
                "updatedAt": now,
            }
            connection.execute(
                "UPDATE research_rounds SET status=?, revision=?, updated_at=? "
                "WHERE team_id=? AND id=?",
                (next_status, new_revision, now, team, normalized_round_id),
            )
            return self._record_success(
                connection,
                team_id=team,
                actor=normalized_actor,
                command=command,
                event_type=event_type,
                aggregate_type="round",
                aggregate_id=normalized_round_id,
                previous_revision=current["revision"],
                snapshot=snapshot,
                request_digest=_request_digest(
                    command,
                    team_id=team,
                    actor=normalized_actor,
                    expected_revision=expected_revision,
                    fields=fields,
                ),
                now=now,
            )

        return self._execute_write(
            team_id=team_id,
            actor=actor,
            idempotency_key=idempotency_key,
            command=command,
            expected_revision=expected_revision,
            fields=fields,
            mutate=mutate,
        )

    def approve_round(
        self,
        *,
        team_id: str,
        round_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        return self._transition_round(
            team_id=team_id,
            round_id=round_id,
            actor=actor,
            idempotency_key=idempotency_key,
            expected_revision=expected_revision,
            command="approve_round",
            event_type="round.approved",
            allowed_roles={Role.RESEARCH_LEAD.value},
            allowed_statuses={"draft"},
            next_status="ready",
        )

    def start_round(
        self,
        *,
        team_id: str,
        round_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        def require_approved_experiment(
            connection: sqlite3.Connection,
            current: dict[str, Any],
            _project: dict[str, Any],
        ) -> None:
            count = connection.execute(
                "SELECT COUNT(*) FROM experiment_specs "
                "WHERE team_id=? AND round_id=? AND status='approved'",
                (team_id.strip(), current["roundId"]),
            ).fetchone()[0]
            if int(count) < 1:
                raise ResearchLedgerIllegalTransitionError(
                    "科研轮次至少需要一个已批准的实验规格才能开始",
                    aggregate_type="round",
                    aggregate_id=current["roundId"],
                    current_status=current["status"],
                    command="start_round",
                )

        return self._transition_round(
            team_id=team_id,
            round_id=round_id,
            actor=actor,
            idempotency_key=idempotency_key,
            expected_revision=expected_revision,
            command="start_round",
            event_type="round.started",
            allowed_roles={Role.EXECUTOR.value},
            allowed_statuses={"ready"},
            next_status="running",
            precheck=require_approved_experiment,
        )

    def submit_round_for_review(
        self,
        *,
        team_id: str,
        round_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        def require_all_experiments_decided(
            connection: sqlite3.Connection,
            current: dict[str, Any],
            _project: dict[str, Any],
        ) -> None:
            count = connection.execute(
                "SELECT COUNT(*) FROM experiment_specs "
                "WHERE team_id=? AND round_id=? AND status NOT IN ('accepted', 'rejected')",
                (team_id.strip(), current["roundId"]),
            ).fetchone()[0]
            if int(count) > 0:
                raise ResearchLedgerIllegalTransitionError(
                    "轮次内仍有未决实验规格，不能提交轮次评审",
                    aggregate_type="round",
                    aggregate_id=current["roundId"],
                    current_status=current["status"],
                    command="submit_round_for_review",
                )

        return self._transition_round(
            team_id=team_id,
            round_id=round_id,
            actor=actor,
            idempotency_key=idempotency_key,
            expected_revision=expected_revision,
            command="submit_round_for_review",
            event_type="round.submitted_for_review",
            allowed_roles={Role.EXECUTOR.value},
            allowed_statuses={"running"},
            next_status="reviewing",
            precheck=require_all_experiments_decided,
        )

    def complete_round(
        self,
        *,
        team_id: str,
        round_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        return self._transition_round(
            team_id=team_id,
            round_id=round_id,
            actor=actor,
            idempotency_key=idempotency_key,
            expected_revision=expected_revision,
            command="complete_round",
            event_type="round.completed",
            allowed_roles={Role.RESEARCH_LEAD.value},
            allowed_statuses={"reviewing"},
            next_status="completed",
        )

    def close_round(
        self,
        *,
        team_id: str,
        round_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        return self._transition_round(
            team_id=team_id,
            round_id=round_id,
            actor=actor,
            idempotency_key=idempotency_key,
            expected_revision=expected_revision,
            command="close_round",
            event_type="round.closed",
            allowed_roles={Role.RESEARCH_LEAD.value},
            allowed_statuses=_ROUND_ACTIVE_STATUSES,
            next_status="closed",
        )

    # ------------------------------------------------------------------
    # 实验规格命令
    # ------------------------------------------------------------------

    def propose_experiment(
        self,
        *,
        team_id: str,
        round_id: str,
        actor: Actor,
        idempotency_key: str,
        title: str,
        spec: Mapping[str, Any],
        expected_revision: int = 0,
    ) -> dict[str, Any]:
        normalized_round_id = _clean_identifier(round_id, "round_id")
        normalized_title = _clean_text(title, "title", max_length=300)
        if not isinstance(spec, Mapping):
            raise ResearchLedgerValidationError("spec 必须是对象")
        normalized_spec = _canonicalize(spec, path="spec")
        if not normalized_spec:
            raise ResearchLedgerValidationError("spec 不能为空")
        spec_json = _dump_canonical(normalized_spec)
        if len(spec_json) > MAX_SPEC_CHARS:
            raise ResearchLedgerValidationError(
                f"spec 序列化后超过上限 {MAX_SPEC_CHARS} 字符"
            )
        spec_digest = hashlib.sha256(spec_json.encode("utf-8")).hexdigest()
        fields = {
            "roundId": normalized_round_id,
            "title": normalized_title,
            "spec": normalized_spec,
        }

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            normalized_actor = _normalize_actor(actor)
            self._require_roles(
                normalized_actor,
                {Role.RESEARCH_MENTOR.value, Role.RESEARCH_ASSISTANT.value},
                command="propose_experiment",
            )
            team = team_id.strip()
            round_record = self._load_round(connection, team, normalized_round_id)
            self._require_round_accepts_experiment(
                connection,
                team_id=team,
                round_record=round_record,
                allowed={"ready", "running"},
                command="propose_experiment",
            )
            self._require_revision(
                expected_revision, 0, aggregate_type="experiment", aggregate_id=""
            )
            experiment_id = _new_id("exp")
            snapshot = {
                "experimentId": experiment_id,
                "teamId": team,
                "projectId": round_record["projectId"],
                "roundId": normalized_round_id,
                "title": normalized_title,
                "spec": normalized_spec,
                "specDigest": spec_digest,
                "status": "proposed",
                "revision": 1,
                "proposedBy": normalized_actor.actor_id,
                "proposedRole": normalized_actor.role,
                "proposedAt": now,
                "approvedBy": None,
                "approvedRole": None,
                "approvedAt": None,
                "executedBy": None,
                "executedRole": None,
                "startedAt": None,
                "submittedBy": None,
                "submittedRole": None,
                "submittedAt": None,
                "reviewedBy": None,
                "reviewedRole": None,
                "reviewedAt": None,
                "reviewVerdict": None,
                "reviewSummary": "",
                "decidedBy": None,
                "decidedRole": None,
                "decidedAt": None,
                "decision": None,
                "updatedAt": now,
            }
            connection.execute(
                "INSERT INTO experiment_specs ("
                "id, team_id, project_id, round_id, title, spec_json, spec_digest, "
                "status, revision, proposed_by, proposed_role, proposed_at, "
                "review_summary, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    experiment_id,
                    team,
                    round_record["projectId"],
                    normalized_round_id,
                    normalized_title,
                    spec_json,
                    spec_digest,
                    "proposed",
                    1,
                    normalized_actor.actor_id,
                    normalized_actor.role,
                    now,
                    "",
                    now,
                ),
            )
            return self._record_success(
                connection,
                team_id=team,
                actor=normalized_actor,
                command="propose_experiment",
                event_type="experiment.proposed",
                aggregate_type="experiment",
                aggregate_id=experiment_id,
                previous_revision=0,
                snapshot=snapshot,
                request_digest=_request_digest(
                    "propose_experiment",
                    team_id=team,
                    actor=normalized_actor,
                    expected_revision=expected_revision,
                    fields=fields,
                ),
                now=now,
            )

        return self._execute_write(
            team_id=team_id,
            actor=actor,
            idempotency_key=idempotency_key,
            command="propose_experiment",
            expected_revision=expected_revision,
            fields=fields,
            mutate=mutate,
        )

    def _load_experiment_context(
        self,
        connection: sqlite3.Connection,
        *,
        team_id: str,
        experiment_id: str,
        command: str,
        allowed_round_statuses: set[str] | frozenset[str],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        experiment = self._load_experiment(connection, team_id, experiment_id)
        round_record = self._load_round(connection, team_id, experiment["roundId"])
        self._require_round_accepts_experiment(
            connection,
            team_id=team_id,
            round_record=round_record,
            allowed=allowed_round_statuses,
            command=command,
        )
        return experiment, round_record

    def _transition_experiment(
        self,
        *,
        team_id: str,
        experiment_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
        command: str,
        event_type: str,
        allowed_roles: set[str] | frozenset[str],
        allowed_statuses: set[str] | frozenset[str],
        allowed_round_statuses: set[str] | frozenset[str],
        build_changes: Callable[
            [sqlite3.Connection, dict[str, Any], dict[str, Any], str, Actor],
            tuple[dict[str, Any], dict[str, Any]],
        ],
        fields_extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        normalized_experiment_id = _clean_identifier(experiment_id, "experiment_id")
        fields: dict[str, Any] = {"experimentId": normalized_experiment_id}
        if fields_extra:
            fields.update(fields_extra)

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            normalized_actor = _normalize_actor(actor)
            self._require_roles(normalized_actor, allowed_roles, command=command)
            team = team_id.strip()
            current, round_record = self._load_experiment_context(
                connection,
                team_id=team,
                experiment_id=normalized_experiment_id,
                command=command,
                allowed_round_statuses=allowed_round_statuses,
            )
            self._require_revision(
                expected_revision,
                current["revision"],
                aggregate_type="experiment",
                aggregate_id=normalized_experiment_id,
            )
            self._require_status(
                current["status"],
                allowed_statuses,
                aggregate_type="experiment",
                aggregate_id=normalized_experiment_id,
                command=command,
            )
            sql_changes, snapshot_changes = build_changes(
                connection, current, round_record, now, normalized_actor
            )
            new_revision = current["revision"] + 1
            snapshot = {
                **current,
                **snapshot_changes,
                "revision": new_revision,
                "updatedAt": now,
            }
            assignments = ", ".join(f"{column}=?" for column in sql_changes)
            connection.execute(
                f"UPDATE experiment_specs SET {assignments}, revision=?, updated_at=? "
                "WHERE team_id=? AND id=?",
                (
                    *sql_changes.values(),
                    new_revision,
                    now,
                    team,
                    normalized_experiment_id,
                ),
            )
            return self._record_success(
                connection,
                team_id=team,
                actor=normalized_actor,
                command=command,
                event_type=event_type,
                aggregate_type="experiment",
                aggregate_id=normalized_experiment_id,
                previous_revision=current["revision"],
                snapshot=snapshot,
                request_digest=_request_digest(
                    command,
                    team_id=team,
                    actor=normalized_actor,
                    expected_revision=expected_revision,
                    fields=fields,
                ),
                now=now,
            )

        return self._execute_write(
            team_id=team_id,
            actor=actor,
            idempotency_key=idempotency_key,
            command=command,
            expected_revision=expected_revision,
            fields=fields,
            mutate=mutate,
        )

    def approve_experiment(
        self,
        *,
        team_id: str,
        experiment_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        def build_changes(
            _connection: sqlite3.Connection,
            current: dict[str, Any],
            _round_record: dict[str, Any],
            now: str,
            normalized_actor: Actor,
        ) -> tuple[dict[str, Any], dict[str, Any]]:
            if normalized_actor.actor_id == current["proposedBy"]:
                raise ResearchLedgerPermissionError(
                    "提案者不能批准自己的实验规格",
                    command="approve_experiment",
                    actor_id=normalized_actor.actor_id,
                    role=normalized_actor.role,
                    reason="self_approval",
                )
            return (
                {
                    "status": "approved",
                    "approved_by": normalized_actor.actor_id,
                    "approved_role": normalized_actor.role,
                    "approved_at": now,
                },
                {
                    "status": "approved",
                    "approvedBy": normalized_actor.actor_id,
                    "approvedRole": normalized_actor.role,
                    "approvedAt": now,
                },
            )

        return self._transition_experiment(
            team_id=team_id,
            experiment_id=experiment_id,
            actor=actor,
            idempotency_key=idempotency_key,
            expected_revision=expected_revision,
            command="approve_experiment",
            event_type="experiment.approved",
            allowed_roles={Role.RESEARCH_LEAD.value},
            allowed_statuses={"proposed"},
            allowed_round_statuses={"ready", "running"},
            build_changes=build_changes,
        )

    def start_experiment(
        self,
        *,
        team_id: str,
        experiment_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        def build_changes(
            _connection: sqlite3.Connection,
            _current: dict[str, Any],
            _round_record: dict[str, Any],
            now: str,
            normalized_actor: Actor,
        ) -> tuple[dict[str, Any], dict[str, Any]]:
            return (
                {
                    "status": "running",
                    "executed_by": normalized_actor.actor_id,
                    "executed_role": normalized_actor.role,
                    "started_at": now,
                },
                {
                    "status": "running",
                    "executedBy": normalized_actor.actor_id,
                    "executedRole": normalized_actor.role,
                    "startedAt": now,
                },
            )

        return self._transition_experiment(
            team_id=team_id,
            experiment_id=experiment_id,
            actor=actor,
            idempotency_key=idempotency_key,
            expected_revision=expected_revision,
            command="start_experiment",
            event_type="experiment.started",
            allowed_roles={Role.EXECUTOR.value},
            allowed_statuses={"approved"},
            allowed_round_statuses={"running"},
            build_changes=build_changes,
        )

    def submit_experiment_for_review(
        self,
        *,
        team_id: str,
        experiment_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        def build_changes(
            _connection: sqlite3.Connection,
            _current: dict[str, Any],
            _round_record: dict[str, Any],
            now: str,
            normalized_actor: Actor,
        ) -> tuple[dict[str, Any], dict[str, Any]]:
            return (
                {
                    "status": "awaiting_review",
                    "submitted_by": normalized_actor.actor_id,
                    "submitted_role": normalized_actor.role,
                    "submitted_at": now,
                },
                {
                    "status": "awaiting_review",
                    "submittedBy": normalized_actor.actor_id,
                    "submittedRole": normalized_actor.role,
                    "submittedAt": now,
                },
            )

        return self._transition_experiment(
            team_id=team_id,
            experiment_id=experiment_id,
            actor=actor,
            idempotency_key=idempotency_key,
            expected_revision=expected_revision,
            command="submit_experiment_for_review",
            event_type="experiment.submitted_for_review",
            allowed_roles={Role.EXECUTOR.value},
            allowed_statuses={"running"},
            allowed_round_statuses={"running"},
            build_changes=build_changes,
        )

    def review_experiment(
        self,
        *,
        team_id: str,
        experiment_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
        verdict: str,
        summary: str = "",
    ) -> dict[str, Any]:
        if not isinstance(verdict, str):
            raise ResearchLedgerValidationError("verdict 必须是字符串")
        normalized_verdict = verdict.strip()
        if normalized_verdict not in _REVIEW_VERDICTS:
            raise ResearchLedgerValidationError(
                f"verdict 必须是 {sorted(_REVIEW_VERDICTS)} 之一"
            )
        normalized_summary = _clean_optional_text(summary, "summary", max_length=4000)

        def build_changes(
            _connection: sqlite3.Connection,
            current: dict[str, Any],
            _round_record: dict[str, Any],
            now: str,
            normalized_actor: Actor,
        ) -> tuple[dict[str, Any], dict[str, Any]]:
            participants = {
                current.get("proposedBy"),
                current.get("executedBy"),
                current.get("submittedBy"),
            }
            participants.discard(None)
            if normalized_actor.actor_id in participants:
                raise ResearchLedgerPermissionError(
                    "独立评审不能由提案者或执行者担任",
                    command="review_experiment",
                    actor_id=normalized_actor.actor_id,
                    role=normalized_actor.role,
                    reason="reviewer_not_independent",
                )
            return (
                {
                    "status": "reviewed",
                    "reviewed_by": normalized_actor.actor_id,
                    "reviewed_role": normalized_actor.role,
                    "reviewed_at": now,
                    "review_verdict": normalized_verdict,
                    "review_summary": normalized_summary,
                },
                {
                    "status": "reviewed",
                    "reviewedBy": normalized_actor.actor_id,
                    "reviewedRole": normalized_actor.role,
                    "reviewedAt": now,
                    "reviewVerdict": normalized_verdict,
                    "reviewSummary": normalized_summary,
                },
            )

        return self._transition_experiment(
            team_id=team_id,
            experiment_id=experiment_id,
            actor=actor,
            idempotency_key=idempotency_key,
            expected_revision=expected_revision,
            command="review_experiment",
            event_type="experiment.reviewed",
            allowed_roles={Role.INDEPENDENT_REVIEWER.value},
            allowed_statuses={"awaiting_review"},
            allowed_round_statuses={"running"},
            build_changes=build_changes,
            fields_extra={"verdict": normalized_verdict, "summary": normalized_summary},
        )

    def decide_experiment(
        self,
        *,
        team_id: str,
        experiment_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
        decision: str,
    ) -> dict[str, Any]:
        if not isinstance(decision, str):
            raise ResearchLedgerValidationError("decision 必须是字符串")
        normalized_decision = decision.strip()
        if normalized_decision not in _FINAL_DECISIONS:
            raise ResearchLedgerValidationError(
                f"decision 必须是 {sorted(_FINAL_DECISIONS)} 之一"
            )

        def build_changes(
            _connection: sqlite3.Connection,
            current: dict[str, Any],
            _round_record: dict[str, Any],
            now: str,
            normalized_actor: Actor,
        ) -> tuple[dict[str, Any], dict[str, Any]]:
            participants = {
                current.get("proposedBy"),
                current.get("executedBy"),
                current.get("submittedBy"),
                current.get("reviewedBy"),
            }
            participants.discard(None)
            if normalized_actor.actor_id in participants:
                raise ResearchLedgerPermissionError(
                    "科研负责人不能对自身参与过的实验作最终决定",
                    command="decide_experiment",
                    actor_id=normalized_actor.actor_id,
                    role=normalized_actor.role,
                    reason="decider_not_independent",
                )
            if current["status"] == "proposed":
                if normalized_decision != "rejected":
                    raise ResearchLedgerIllegalTransitionError(
                        "实验规格必须经过独立评审后才能接受",
                        aggregate_type="experiment",
                        aggregate_id=current["experimentId"],
                        current_status=current["status"],
                        command="decide_experiment",
                    )
            elif (
                current["status"] == "reviewed"
                and normalized_decision == "accepted"
                and current["reviewVerdict"] == "rejected"
            ):
                raise ResearchLedgerIllegalTransitionError(
                    "独立评审已否决该实验，科研负责人不能接受",
                    aggregate_type="experiment",
                    aggregate_id=current["experimentId"],
                    current_status=current["status"],
                    command="decide_experiment",
                )
            return (
                {
                    "status": normalized_decision,
                    "decided_by": normalized_actor.actor_id,
                    "decided_role": normalized_actor.role,
                    "decided_at": now,
                    "decision": normalized_decision,
                },
                {
                    "status": normalized_decision,
                    "decidedBy": normalized_actor.actor_id,
                    "decidedRole": normalized_actor.role,
                    "decidedAt": now,
                    "decision": normalized_decision,
                },
            )

        return self._transition_experiment(
            team_id=team_id,
            experiment_id=experiment_id,
            actor=actor,
            idempotency_key=idempotency_key,
            expected_revision=expected_revision,
            command="decide_experiment",
            event_type="experiment.decided",
            allowed_roles={Role.RESEARCH_LEAD.value},
            allowed_statuses={"proposed", "reviewed"},
            allowed_round_statuses={"ready", "running"},
            build_changes=build_changes,
            fields_extra={"decision": normalized_decision},
        )

    # ------------------------------------------------------------------
    # 读取入口
    # ------------------------------------------------------------------

    def get_project(self, *, team_id: str, project_id: str) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        normalized_project_id = _clean_identifier(project_id, "project_id")
        connection = self._connect()
        try:
            self._assert_schema(connection)
            return self._load_project(connection, team, normalized_project_id)
        finally:
            connection.close()

    def get_round(self, *, team_id: str, round_id: str) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        normalized_round_id = _clean_identifier(round_id, "round_id")
        connection = self._connect()
        try:
            self._assert_schema(connection)
            return self._load_round(connection, team, normalized_round_id)
        finally:
            connection.close()

    def get_experiment(self, *, team_id: str, experiment_id: str) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        normalized_experiment_id = _clean_identifier(experiment_id, "experiment_id")
        connection = self._connect()
        try:
            self._assert_schema(connection)
            return self._load_experiment(connection, team, normalized_experiment_id)
        finally:
            connection.close()

    def list_rounds(self, *, team_id: str, project_id: str) -> list[dict[str, Any]]:
        team = _clean_identifier(team_id, "team_id")
        normalized_project_id = _clean_identifier(project_id, "project_id")
        connection = self._connect()
        try:
            self._assert_schema(connection)
            self._load_project(connection, team, normalized_project_id)
            rows = connection.execute(
                "SELECT * FROM research_rounds WHERE team_id=? AND project_id=? "
                "ORDER BY created_at ASC, id ASC",
                (team, normalized_project_id),
            ).fetchall()
            return [_round_snapshot(row) for row in rows]
        finally:
            connection.close()

    def list_experiments(self, *, team_id: str, round_id: str) -> list[dict[str, Any]]:
        team = _clean_identifier(team_id, "team_id")
        normalized_round_id = _clean_identifier(round_id, "round_id")
        connection = self._connect()
        try:
            self._assert_schema(connection)
            self._load_round(connection, team, normalized_round_id)
            rows = connection.execute(
                "SELECT * FROM experiment_specs WHERE team_id=? AND round_id=? "
                "ORDER BY proposed_at ASC, id ASC",
                (team, normalized_round_id),
            ).fetchall()
            return [_experiment_snapshot(row) for row in rows]
        finally:
            connection.close()

    def list_events(
        self,
        *,
        team_id: str,
        aggregate_type: str | None = None,
        aggregate_id: str | None = None,
        after_sequence: int = 0,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        team = _clean_identifier(team_id, "team_id")
        normalized_type: str | None = None
        if aggregate_type is not None:
            if not isinstance(aggregate_type, str):
                raise ResearchLedgerValidationError("aggregate_type 必须是字符串")
            normalized_type = aggregate_type.strip()
            if normalized_type not in _AGGREGATE_TYPES:
                raise ResearchLedgerValidationError(
                    f"aggregate_type 必须是 {sorted(_AGGREGATE_TYPES)} 之一"
                )
        normalized_id: str | None = None
        if aggregate_id is not None:
            normalized_id = _clean_identifier(aggregate_id, "aggregate_id")
        sequence = _clean_non_negative_int(after_sequence, "after_sequence")
        page_limit = _clean_limit(limit, maximum=MAX_EVENT_PAGE_SIZE)
        query = "SELECT * FROM ledger_events WHERE team_id=? AND sequence>?"
        params: list[Any] = [team, sequence]
        if normalized_type is not None:
            query += " AND aggregate_type=?"
            params.append(normalized_type)
        if normalized_id is not None:
            query += " AND aggregate_id=?"
            params.append(normalized_id)
        query += " ORDER BY sequence ASC LIMIT ?"
        params.append(page_limit)
        connection = self._connect()
        try:
            self._assert_schema(connection)
            rows = connection.execute(query, tuple(params)).fetchall()
            return [_event_snapshot(row) for row in rows]
        finally:
            connection.close()

    def pending_outbox_for_round(
        self, *, team_id: str, round_id: str, limit: int
    ) -> tuple[dict[str, int], dict[str, int], list[dict[str, Any]]]:
        """Count all pending events and bound only the current round's preview."""
        team = _clean_identifier(team_id, "team_id")
        rid = _clean_identifier(round_id, "round_id")
        page_limit = _clean_limit(limit, maximum=MAX_OUTBOX_PAGE_SIZE)
        scope = """
            FROM outbox_messages
            WHERE team_id=? AND status='pending' AND (
                (aggregate_type='round' AND aggregate_id=?) OR
                (aggregate_type='experiment' AND aggregate_id IN (
                    SELECT id FROM experiment_specs WHERE team_id=? AND round_id=?
                ))
            )
        """
        params = (team, rid, team, rid)
        connection = self._connect()
        try:
            connection.execute("BEGIN")
            self._assert_schema(connection)
            team_counts = dict(connection.execute(
                "SELECT topic, COUNT(*) FROM outbox_messages "
                "WHERE team_id=? AND status='pending' GROUP BY topic ORDER BY topic",
                (team,),
            ))
            round_counts = dict(connection.execute(
                "SELECT topic, COUNT(*) " + scope + " GROUP BY topic ORDER BY topic",
                params,
            ))
            rows = connection.execute(
                "SELECT * " + scope + " ORDER BY sequence ASC LIMIT ?",
                (*params, page_limit),
            )
            return team_counts, round_counts, [_outbox_snapshot(row) for row in rows]
        finally:
            connection.close()

    def list_pending_outbox(
        self, *, team_id: str, limit: int = 100
    ) -> list[dict[str, Any]]:
        team = _clean_identifier(team_id, "team_id")
        page_limit = _clean_limit(limit, maximum=MAX_OUTBOX_PAGE_SIZE)
        connection = self._connect()
        try:
            self._assert_schema(connection)
            rows = connection.execute(
                "SELECT * FROM outbox_messages "
                "WHERE team_id=? AND status='pending' "
                "ORDER BY sequence ASC LIMIT ?",
                (team, page_limit),
            ).fetchall()
            return [_outbox_snapshot(row) for row in rows]
        finally:
            connection.close()

    def ack_outbox(
        self, *, team_id: str, message_id: str, consumer_id: str = ""
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        normalized_message_id = _clean_identifier(message_id, "message_id")
        if not isinstance(consumer_id, str):
            raise ResearchLedgerValidationError("consumer_id 必须是字符串")
        normalized_consumer = (
            _clean_identifier(consumer_id, "consumer_id") if consumer_id.strip() else ""
        )
        connection = self._connect()
        try:
            self._assert_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM outbox_messages WHERE team_id=? AND message_id=?",
                (team, normalized_message_id),
            ).fetchone()
            if row is None:
                raise ResearchLedgerNotFoundError(
                    f"发件箱消息 {normalized_message_id!r} 不存在于团队 {team!r}"
                )
            if row["status"] == "delivered":
                snapshot = _outbox_snapshot(row)
                connection.execute("ROLLBACK")
                return snapshot
            now = self._now()
            connection.execute(
                "UPDATE outbox_messages SET status='delivered', attempts=attempts+1, "
                "updated_at=?, delivered_at=?, confirmed_by=? "
                "WHERE team_id=? AND message_id=? AND status='pending'",
                (now, now, normalized_consumer, team, normalized_message_id),
            )
            updated = connection.execute(
                "SELECT * FROM outbox_messages WHERE team_id=? AND message_id=?",
                (team, normalized_message_id),
            ).fetchone()
            connection.execute("COMMIT")
            return _outbox_snapshot(updated)
        except BaseException:
            if connection.in_transaction:
                try:
                    connection.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise
        finally:
            connection.close()

    def retry_outbox(
        self, *, team_id: str, message_id: str, error: str
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        normalized_message_id = _clean_identifier(message_id, "message_id")
        normalized_error = _clean_text(error, "error", max_length=2000)
        connection = self._connect()
        try:
            self._assert_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM outbox_messages WHERE team_id=? AND message_id=?",
                (team, normalized_message_id),
            ).fetchone()
            if row is None:
                raise ResearchLedgerNotFoundError(
                    f"发件箱消息 {normalized_message_id!r} 不存在于团队 {team!r}"
                )
            if row["status"] == "delivered":
                snapshot = _outbox_snapshot(row)
                connection.execute("ROLLBACK")
                return snapshot
            now = self._now()
            connection.execute(
                "UPDATE outbox_messages SET attempts=attempts+1, last_error=?, updated_at=? "
                "WHERE team_id=? AND message_id=? AND status='pending'",
                (normalized_error, now, team, normalized_message_id),
            )
            updated = connection.execute(
                "SELECT * FROM outbox_messages WHERE team_id=? AND message_id=?",
                (team, normalized_message_id),
            ).fetchone()
            connection.execute("COMMIT")
            return _outbox_snapshot(updated)
        except BaseException:
            if connection.in_transaction:
                try:
                    connection.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise
        finally:
            connection.close()
