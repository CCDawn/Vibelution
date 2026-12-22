"""R3 批处理作业、Worker 租约 fencing 与内容寻址产物服务。

公开边界与不变量：

* 作业规格绑定团队、实验及已批准修订、代码提交/入口、环境指纹、冻结配置、数据版本、
  父检查点哈希、seed、资源预算、预期产物与失败标准，以 canonical JSON 的 SHA-256 固定；
  数据库触发器禁止改写规格和审计历史。
* 幂等键作用域为 ``(team_id, actor_id, idempotency_key)``。同键同请求直接返回首次结果，
  同键异体抛出 :class:`ResearchBatchIdempotencyConflictError`；重放不会重新读取可变的账本状态。
* 构造时可注入 R1 ``ResearchLedgerService``；``create_job`` 只调用其公共 ``get_experiment``
  验证团队、批准证据与 approved/running 状态。未注入账本时必须显式提供批准证据。
  跨库同步仅通过 :meth:`reconcile_job_ledger` 显式调用公共 API，不能假装跨库原子。
* 作业状态机为 ``queued -> running -> succeeded|failed`` 或 ``queued/running -> cancelled``。
  ``failed/cancelled/succeeded`` 均为不可逆终态；审计事件、尝试次数与租约历史只追加。
* ``claim_job`` 在 SQLite ``BEGIN IMMEDIATE`` 写锁中条件更新并递增 ``fencing_epoch``；每次租约含
  唯一 ``lease_id`` token 与 TTL。租约有效区间为 ``[claimed_at_ms, expires_at_ms)``，到期边界
  即视为过期。过期回收后旧 worker 的 epoch 永久失效，迟到请求抛出明确的租约异常。
* 产物在 ``staging_dir/<job_id>/<lease>-<epoch>/`` 的隔离临时文件中完成写入、SHA-256、大小与
  fsync 校验，再原子替换到 ``artifact_store_dir/sha256/ab/<sha256>``，最后在写事务内复核
  有效租约并登记不可变清单（kind、size、sha256、relativePath、epoch）。失败请求清理本次
  临时/孤立文件，且不会删除被其他清单引用的同哈希对象。
"""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import re
import sqlite3
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.web.services.research_ledger_service import (
    Actor,
    ResearchLedgerError,
    ResearchLedgerNotFoundError,
    Role,
)

SCHEMA_VERSION = 1
RULE_VERSION = "r3-batch-v1"
DEFAULT_LEASE_TTL_MS = 30_000
DEFAULT_MAX_ARTIFACT_BYTES = 512 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_JOB_STATUSES = frozenset({"queued", "running", "succeeded", "failed", "cancelled"})
_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})


class ResearchBatchError(Exception):
    """批处理服务异常基类。"""


class ResearchBatchValidationError(ResearchBatchError):
    """输入不符合批处理契约。"""


class ResearchBatchNotFoundError(ResearchBatchError):
    """对象不存在或不属于当前团队。"""


class ResearchBatchPermissionError(ResearchBatchError):
    """角色、团队或对象所有权不允许该命令。"""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class ResearchBatchConflictError(ResearchBatchError):
    """状态、版本或幂等请求冲突。"""

    def __init__(self, message: str, *, reason: str = "conflict") -> None:
        super().__init__(message)
        self.reason = reason


class ResearchBatchIdempotencyConflictError(ResearchBatchConflictError):
    """同一幂等键被用于不同请求内容。"""

    def __init__(
        self, message: str, *, team_id: str, actor_id: str, idempotency_key: str
    ) -> None:
        super().__init__(message, reason="idempotency_conflict")
        self.team_id = team_id
        self.actor_id = actor_id
        self.idempotency_key = idempotency_key


class ResearchBatchIllegalTransitionError(ResearchBatchError):
    """当前状态不允许该转换。"""

    def __init__(
        self, message: str, *, job_id: str, current_status: str, command: str
    ) -> None:
        super().__init__(message)
        self.job_id = job_id
        self.current_status = current_status
        self.command = command


class ResearchBatchLeaseError(ResearchBatchError):
    """租约无效、过期、被撤销或 epoch 过期。"""

    def __init__(
        self,
        message: str,
        *,
        reason: str,
        job_id: str,
        fencing_epoch: int | None = None,
        current_epoch: int | None = None,
        end_reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.job_id = job_id
        self.fencing_epoch = fencing_epoch
        self.current_epoch = current_epoch
        self.end_reason = end_reason


class ResearchBatchArtifactError(ResearchBatchError):
    """产物缺失、截断、哈希不符或路径不安全。"""


class ResearchBatchStorageError(ResearchBatchArtifactError):
    """内容寻址或租约暂存目录写盘失败。"""


class ResearchBatchSchemaError(ResearchBatchError):
    """数据库模式版本或表结构不受支持。"""


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _canonicalize(value: Any, *, path: str = "value") -> Any:
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ResearchBatchValidationError(f"{path} 必须是有限数值")
        return value
    if isinstance(value, (list, tuple)):
        return [
            _canonicalize(item, path=f"{path}[{index}]")
            for index, item in enumerate(value)
        ]
    if isinstance(value, Mapping):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ResearchBatchValidationError(f"{path} 的对象键必须是字符串")
            normalized[key] = _canonicalize(item, path=f"{path}.{key}")
        return normalized
    raise ResearchBatchValidationError(f"{path} 不是可序列化 JSON 值")


def _canonical_json(value: Any) -> str:
    normalized = _canonicalize(value)
    return json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _clean_identifier(value: Any, field: str, *, max_length: int = 128) -> str:
    if not isinstance(value, str):
        raise ResearchBatchValidationError(f"{field} 必须是字符串")
    normalized = value.strip()
    if not normalized:
        raise ResearchBatchValidationError(f"{field} 不能为空")
    if len(normalized) > max_length:
        raise ResearchBatchValidationError(f"{field} 超过长度上限 {max_length}")
    if any(ord(char) < 32 or ord(char) == 127 for char in normalized):
        raise ResearchBatchValidationError(f"{field} 不能包含控制字符")
    return normalized


def _clean_text(value: Any, field: str, *, max_length: int = 4000) -> str:
    if not isinstance(value, str):
        raise ResearchBatchValidationError(f"{field} 必须是字符串")
    normalized = value.strip()
    if not normalized:
        raise ResearchBatchValidationError(f"{field} 不能为空")
    if len(normalized) > max_length:
        raise ResearchBatchValidationError(f"{field} 超过长度上限 {max_length}")
    return normalized


def _clean_optional_text(
    value: Any, field: str, *, max_length: int = 4000
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ResearchBatchValidationError(f"{field} 必须是字符串或 null")
    normalized = value.strip()
    if not normalized:
        return None
    if len(normalized) > max_length:
        raise ResearchBatchValidationError(f"{field} 超过长度上限 {max_length}")
    return normalized


def _clean_non_negative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ResearchBatchValidationError(f"{field} 必须是非负整数")
    return value


def _clean_positive_int(value: Any, field: str) -> int:
    normalized = _clean_non_negative_int(value, field)
    if normalized < 1:
        raise ResearchBatchValidationError(f"{field} 必须大于 0")
    return normalized


def _clean_logical_name(value: Any, field: str = "logical_name") -> str:
    if not isinstance(value, str):
        raise ResearchBatchValidationError(f"{field} 必须是字符串")
    normalized = value.strip()
    if not normalized or len(normalized) > 512:
        raise ResearchBatchValidationError(f"{field} 长度不合法")
    if normalized.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", normalized):
        raise ResearchBatchValidationError(f"{field} 不能是绝对路径")
    if "\\" in normalized or any(
        ord(char) < 32 or ord(char) == 127 for char in normalized
    ):
        raise ResearchBatchValidationError(f"{field} 含非法字符")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ResearchBatchValidationError(f"{field} 不能包含空段、'.' 或 '..'")
    return "/".join(parts)


def _normalize_actor(actor: Any) -> Actor:
    if isinstance(actor, Actor):
        actor_id, raw_role = actor.actor_id, actor.role
    elif isinstance(actor, Mapping):
        actor_id = actor.get("actorId", actor.get("actor_id"))
        raw_role = actor.get("role")
    else:
        raise ResearchBatchValidationError(
            "actor 必须是 Actor 或含 actorId/role 的对象"
        )
    role = raw_role.value if isinstance(raw_role, Role) else raw_role
    return Actor(
        _clean_identifier(actor_id, "actor.actorId", max_length=256),
        _clean_identifier(role, "actor.role", max_length=64),
    )


def _format_time(epoch_ms: int) -> str:
    return (
        datetime.fromtimestamp(epoch_ms / 1000.0, UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _parse_time_to_ms(value: str) -> int:
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.astimezone(UTC).timestamp() * 1000)


def _sha256_file(path: Path, *, max_bytes: int | None = None) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if max_bytes is not None and size > max_bytes:
                    raise ResearchBatchArtifactError("产物超过大小上限")
                digest.update(chunk)
    except OSError as error:
        raise ResearchBatchArtifactError(f"读取产物失败: {error}") from error
    return digest.hexdigest(), size


def _assert_no_symlink_components(path: Path, *, root: Path) -> Path:
    root_resolved = root.resolve()
    try:
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise ResearchBatchArtifactError(f"路径不可用: {error}") from error
    try:
        relative = resolved.relative_to(root_resolved)
    except ValueError as error:
        raise ResearchBatchArtifactError("路径逃逸出任务隔离目录") from error
    current = root_resolved
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ResearchBatchArtifactError(f"拒绝符号链接路径: {current.name}")
    if path.is_symlink():
        raise ResearchBatchArtifactError("拒绝符号链接文件")
    return resolved


def _normalize_outputs(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, (list, tuple)) or not value:
        raise ResearchBatchValidationError("expected_outputs 必须是非空列表")
    outputs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if isinstance(item, str):
            kind = _clean_logical_name(item, f"expected_outputs[{index}]")
            media_type = None
            required = True
        elif isinstance(item, Mapping):
            unknown = set(item) - {"kind", "name", "mediaType", "required"}
            if unknown:
                raise ResearchBatchValidationError(
                    f"expected_outputs[{index}] 含未知字段: {sorted(unknown)}"
                )
            raw_kind = item.get("kind", item.get("name"))
            if "kind" in item and "name" in item and item["kind"] != item["name"]:
                raise ResearchBatchValidationError(
                    f"expected_outputs[{index}] 的 kind 与 name 不一致"
                )
            kind = _clean_logical_name(raw_kind, f"expected_outputs[{index}].kind")
            raw_media = item.get("mediaType")
            media_type = (
                _clean_text(
                    raw_media, f"expected_outputs[{index}].mediaType", max_length=128
                )
                if raw_media is not None
                else None
            )
            required = item.get("required", True)
            if not isinstance(required, bool):
                raise ResearchBatchValidationError(
                    f"expected_outputs[{index}].required 必须是布尔值"
                )
        else:
            raise ResearchBatchValidationError("expected_outputs 项必须是字符串或对象")
        if kind in seen:
            raise ResearchBatchValidationError(f"expected_outputs kind 重复: {kind}")
        seen.add(kind)
        entry: dict[str, Any] = {"kind": kind, "required": required}
        if media_type is not None:
            entry["mediaType"] = media_type
        outputs.append(entry)
    return outputs


def _fsync_file(path: Path) -> None:
    try:
        with path.open("rb") as handle:
            os.fsync(handle.fileno())
    except OSError as error:
        raise ResearchBatchStorageError(f"产物 fsync 失败: {error}") from error


def _fsync_directory(path: Path) -> None:
    """对父目录执行尽力 fsync；Windows 不支持目录句柄时忽略该平台限制。"""

    if os.name == "nt":
        return
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


_SCHEMA_STATEMENTS = [
    """
    CREATE TABLE research_batch_jobs (
        team_id TEXT NOT NULL,
        job_id TEXT NOT NULL,
        experiment_id TEXT NOT NULL,
        experiment_revision INTEGER NOT NULL,
        experiment_status TEXT NOT NULL,
        approved_by TEXT NOT NULL,
        approved_role TEXT NOT NULL,
        approved_at TEXT NOT NULL,
        spec_json TEXT NOT NULL,
        spec_hash TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('queued','running','succeeded','failed','cancelled')),
        revision INTEGER NOT NULL,
        attempt_count INTEGER NOT NULL,
        failure_code TEXT,
        failure_reason TEXT,
        worker_id TEXT,
        lease_id TEXT,
        fencing_epoch INTEGER NOT NULL DEFAULT 0,
        lease_expires_at_ms INTEGER,
        artifact_manifest_hash TEXT,
        ledger_start_status TEXT NOT NULL DEFAULT 'not_started',
        ledger_start_event_id TEXT,
        ledger_start_error TEXT,
        ledger_submit_status TEXT NOT NULL DEFAULT 'not_submitted',
        ledger_submit_event_id TEXT,
        ledger_submit_error TEXT,
        created_by TEXT NOT NULL,
        created_role TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (team_id, job_id)
    )
    """,
    "CREATE INDEX research_batch_jobs_status_idx ON research_batch_jobs (team_id, status, created_at)",
    """
    CREATE TABLE research_batch_job_history (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        team_id TEXT NOT NULL,
        job_id TEXT NOT NULL,
        revision INTEGER NOT NULL,
        event TEXT NOT NULL,
        status TEXT NOT NULL,
        actor_id TEXT,
        actor_role TEXT,
        worker_id TEXT,
        lease_id TEXT,
        fencing_epoch INTEGER,
        details_json TEXT NOT NULL,
        occurred_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX research_batch_history_job_idx ON research_batch_job_history (team_id, job_id, sequence)",
    """
    CREATE TABLE research_batch_workers (
        team_id TEXT NOT NULL,
        worker_id TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        actor_role TEXT NOT NULL,
        capabilities_json TEXT NOT NULL,
        lease_ttl_ms INTEGER NOT NULL,
        active INTEGER NOT NULL,
        registered_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        last_heartbeat_at TEXT,
        PRIMARY KEY (team_id, worker_id)
    )
    """,
    """
    CREATE TABLE research_batch_leases (
        team_id TEXT NOT NULL,
        job_id TEXT NOT NULL,
        lease_id TEXT NOT NULL,
        worker_id TEXT NOT NULL,
        fencing_epoch INTEGER NOT NULL,
        claimed_at_ms INTEGER NOT NULL,
        expires_at_ms INTEGER NOT NULL,
        last_heartbeat_at_ms INTEGER NOT NULL,
        ended_at_ms INTEGER,
        end_reason TEXT,
        PRIMARY KEY (team_id, lease_id),
        UNIQUE (team_id, job_id, fencing_epoch)
    )
    """,
    "CREATE INDEX research_batch_leases_job_idx ON research_batch_leases (team_id, job_id, fencing_epoch)",
    "CREATE UNIQUE INDEX research_batch_leases_active_uidx ON research_batch_leases (team_id, job_id) WHERE ended_at_ms IS NULL",
    """
    CREATE TABLE research_batch_artifacts (
        team_id TEXT NOT NULL,
        job_id TEXT NOT NULL,
        artifact_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        media_type TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        size_bytes INTEGER NOT NULL,
        relative_path TEXT NOT NULL,
        spec_hash TEXT NOT NULL,
        worker_id TEXT NOT NULL,
        lease_id TEXT NOT NULL,
        fencing_epoch INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (team_id, job_id, artifact_id),
        UNIQUE (team_id, job_id, kind)
    )
    """,
    "CREATE INDEX research_batch_artifacts_sha_idx ON research_batch_artifacts (sha256)",
    """
    CREATE TABLE research_batch_idempotency (
        team_id TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        idempotency_key TEXT NOT NULL,
        command_type TEXT NOT NULL,
        request_digest TEXT NOT NULL,
        response_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (team_id, actor_id, idempotency_key)
    )
    """,
    """
    CREATE TRIGGER research_batch_jobs_immutable_spec
    BEFORE UPDATE ON research_batch_jobs
    WHEN NEW.team_id IS NOT OLD.team_id
      OR NEW.job_id IS NOT OLD.job_id
      OR NEW.experiment_id IS NOT OLD.experiment_id
      OR NEW.experiment_revision IS NOT OLD.experiment_revision
      OR NEW.experiment_status IS NOT OLD.experiment_status
      OR NEW.approved_by IS NOT OLD.approved_by
      OR NEW.approved_role IS NOT OLD.approved_role
      OR NEW.approved_at IS NOT OLD.approved_at
      OR NEW.spec_json IS NOT OLD.spec_json
      OR NEW.spec_hash IS NOT OLD.spec_hash
      OR NEW.created_by IS NOT OLD.created_by
      OR NEW.created_role IS NOT OLD.created_role
      OR NEW.created_at IS NOT OLD.created_at
    BEGIN
        SELECT RAISE(ABORT, 'immutable job specification');
    END
    """,
    """
    CREATE TRIGGER research_batch_jobs_no_delete
    BEFORE DELETE ON research_batch_jobs
    BEGIN SELECT RAISE(ABORT, 'job history is append-only'); END
    """,
    """
    CREATE TRIGGER research_batch_history_no_update
    BEFORE UPDATE ON research_batch_job_history
    BEGIN SELECT RAISE(ABORT, 'job history is immutable'); END
    """,
    """
    CREATE TRIGGER research_batch_history_no_delete
    BEFORE DELETE ON research_batch_job_history
    BEGIN SELECT RAISE(ABORT, 'job history is immutable'); END
    """,
    """
    CREATE TRIGGER research_batch_artifacts_no_update
    BEFORE UPDATE ON research_batch_artifacts
    BEGIN SELECT RAISE(ABORT, 'artifact manifest is immutable'); END
    """,
    """
    CREATE TRIGGER research_batch_artifacts_no_delete
    BEFORE DELETE ON research_batch_artifacts
    BEGIN SELECT RAISE(ABORT, 'artifact manifest is immutable'); END
    """,
    """
    CREATE TRIGGER research_batch_leases_no_delete
    BEFORE DELETE ON research_batch_leases
    BEGIN SELECT RAISE(ABORT, 'lease history is immutable'); END
    """,
    """
    CREATE TRIGGER research_batch_leases_immutable_identity
    BEFORE UPDATE ON research_batch_leases
    WHEN NEW.team_id IS NOT OLD.team_id
      OR NEW.job_id IS NOT OLD.job_id
      OR NEW.lease_id IS NOT OLD.lease_id
      OR NEW.worker_id IS NOT OLD.worker_id
      OR NEW.fencing_epoch IS NOT OLD.fencing_epoch
      OR NEW.claimed_at_ms IS NOT OLD.claimed_at_ms
    BEGIN
        SELECT RAISE(ABORT, 'lease identity is immutable');
    END
    """,
    """
    CREATE TRIGGER research_batch_leases_terminal_immutable
    BEFORE UPDATE ON research_batch_leases
    WHEN OLD.ended_at_ms IS NOT NULL
    BEGIN SELECT RAISE(ABORT, 'ended lease is immutable'); END
    """,
    """
    CREATE TRIGGER research_batch_idempotency_no_update
    BEFORE UPDATE ON research_batch_idempotency
    BEGIN SELECT RAISE(ABORT, 'idempotency records are immutable'); END
    """,
    """
    CREATE TRIGGER research_batch_idempotency_no_delete
    BEFORE DELETE ON research_batch_idempotency
    BEGIN SELECT RAISE(ABORT, 'idempotency records are immutable'); END
    """,
]

_REQUIRED_TABLES = frozenset(
    {
        "research_batch_jobs",
        "research_batch_job_history",
        "research_batch_workers",
        "research_batch_leases",
        "research_batch_artifacts",
        "research_batch_idempotency",
    }
)


class ResearchBatchService:
    """SQLite 持久化批处理与内容寻址产物服务。"""

    def __init__(
        self,
        database_path: str | Path,
        artifact_store_dir: str | Path,
        staging_dir: str | Path | None = None,
        ledger: Any | None = None,
        *,
        busy_timeout_ms: int = 5000,
        clock: Callable[[], datetime] | None = None,
        max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
    ) -> None:
        raw_database = str(database_path).strip() if database_path is not None else ""
        if not raw_database or raw_database.lower() == ":memory:":
            raise ResearchBatchValidationError("database_path 必须是文件路径")
        self.database_path = Path(database_path)
        if self.database_path.exists() and self.database_path.is_dir():
            raise ResearchBatchValidationError("database_path 不能是目录")
        raw_artifact = (
            str(artifact_store_dir).strip() if artifact_store_dir is not None else ""
        )
        if not raw_artifact:
            raise ResearchBatchValidationError("artifact_store_dir 不能为空")
        self.artifact_store_dir = Path(artifact_store_dir)
        if staging_dir is None:
            if not self.artifact_store_dir.name:
                raise ResearchBatchValidationError(
                    "artifact_store_dir 需要命名目录或显式 staging_dir"
                )
            self.staging_root = (
                self.artifact_store_dir.parent
                / f".{self.artifact_store_dir.name}-staging"
            )
        else:
            raw_staging = str(staging_dir).strip()
            if not raw_staging:
                raise ResearchBatchValidationError("staging_dir 不能为空")
            self.staging_root = Path(staging_dir)
        for label, path in (
            ("artifact_store_dir", self.artifact_store_dir),
            ("staging_dir", self.staging_root),
        ):
            if path.exists() and not path.is_dir():
                raise ResearchBatchValidationError(f"{label} 必须是目录路径")
        if self.artifact_store_dir.resolve() == self.staging_root.resolve():
            raise ResearchBatchValidationError(
                "artifact_store_dir 与 staging_dir 必须隔离"
            )
        timeout = _clean_positive_int(busy_timeout_ms, "busy_timeout_ms")
        self._busy_timeout_ms = timeout
        self._clock = clock or (lambda: datetime.now(UTC))
        self._max_artifact_bytes = _clean_positive_int(
            max_artifact_bytes, "max_artifact_bytes"
        )
        self._ledger = ledger
        try:
            self.database_path.parent.mkdir(parents=True, exist_ok=True)
            self.artifact_store_dir.mkdir(parents=True, exist_ok=True)
            self.staging_root.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise ResearchBatchStorageError(
                f"无法创建批处理存储目录: {error}"
            ) from error
        self._initialize()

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
        connection = self._connect()
        try:
            mode_row = connection.execute("PRAGMA journal_mode=WAL").fetchone()
            mode = str(mode_row[0]).lower() if mode_row else ""
            if mode != "wal":
                raise ResearchBatchSchemaError(
                    f"批处理库需要 WAL 模式，当前为 {mode or 'unknown'}"
                )
            connection.execute("BEGIN IMMEDIATE")
            try:
                version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                names = {
                    str(row[0])
                    for row in connection.execute(
                        "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                    )
                }
                if version == 0:
                    if names:
                        raise ResearchBatchSchemaError(
                            "不能把已有未版本化数据库当作批处理库"
                        )
                    for statement in _SCHEMA_STATEMENTS:
                        connection.execute(statement)
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                elif version == SCHEMA_VERSION:
                    missing = _REQUIRED_TABLES - names
                    if missing:
                        raise ResearchBatchSchemaError(
                            f"批处理库缺少数据表: {sorted(missing)}"
                        )
                else:
                    raise ResearchBatchSchemaError(
                        f"不支持的批处理库模式版本 {version}"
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
            raise ResearchBatchSchemaError(f"批处理库模式版本 {version} 不受支持")

    def _now_parts(self) -> tuple[int, str]:
        value = self._clock()
        if not isinstance(value, datetime):
            raise ResearchBatchValidationError("clock 必须返回 datetime")
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        value = value.astimezone(UTC)
        now_ms = int(value.timestamp() * 1000)
        return now_ms, _format_time(now_ms)

    def _execute_read(self, operation: Callable[[sqlite3.Connection], Any]) -> Any:
        connection = self._connect()
        try:
            self._assert_schema(connection)
            connection.execute("BEGIN")
            try:
                result = operation(connection)
                connection.execute("COMMIT")
                return result
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        finally:
            connection.close()

    def _execute_write(
        self, mutation: Callable[[sqlite3.Connection, int, str], Any]
    ) -> Any:
        connection = self._connect()
        try:
            self._assert_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                now_ms, now_iso = self._now_parts()
                result = mutation(connection, now_ms, now_iso)
                connection.execute("COMMIT")
                return result
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        finally:
            connection.close()

    # ------------------------------------------------------------------
    # 作业创建与读取
    # ------------------------------------------------------------------

    def create_job(
        self,
        *,
        team_id: str,
        actor: Actor,
        idempotency_key: str,
        experiment_id: str,
        expected_experiment_revision: int,
        code_commit: str,
        entrypoint: Any,
        environment_fingerprint: Any,
        config: Mapping[str, Any],
        data_version: Any,
        base_checkpoint_hash: str,
        seed: int,
        resource_budget: Mapping[str, Any],
        expected_outputs: Any,
        failure_criteria: Mapping[str, Any],
        approval_evidence: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """创建不可变作业；同幂等键同请求直接重放首次结果，异体则冲突。

        注入 ledger 时只调用公共 ``get_experiment``，并接受 approved/running；
        未注入时调用方必须通过 ``approval_evidence`` 提供批准证据。
        """
        team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        if normalized_actor.role != Role.EXECUTOR.value:
            raise ResearchBatchPermissionError(
                "只有 executor 可以创建批处理作业", reason="role"
            )
        key = _clean_identifier(idempotency_key, "idempotency_key", max_length=256)
        experiment = _clean_identifier(experiment_id, "experiment_id")
        experiment_revision = _clean_positive_int(
            expected_experiment_revision, "expected_experiment_revision"
        )
        normalized_commit = _clean_text(code_commit, "code_commit", max_length=256)
        raw_entrypoint = _canonicalize(entrypoint, path="entrypoint")
        if not raw_entrypoint or (
            isinstance(raw_entrypoint, str) and not raw_entrypoint.strip()
        ):
            raise ResearchBatchValidationError("entrypoint 不能为空")
        raw_environment = _canonicalize(
            environment_fingerprint, path="environment_fingerprint"
        )
        if not raw_environment or (
            isinstance(raw_environment, str) and not raw_environment.strip()
        ):
            raise ResearchBatchValidationError("environment_fingerprint 不能为空")
        raw_config = _canonicalize(config, path="config")
        if not isinstance(raw_config, dict) or not raw_config:
            raise ResearchBatchValidationError("config 必须是非空对象")
        raw_data_version = _canonicalize(data_version, path="data_version")
        if not raw_data_version or (
            isinstance(raw_data_version, str) and not raw_data_version.strip()
        ):
            raise ResearchBatchValidationError("data_version 不能为空")
        checkpoint_hash = (
            base_checkpoint_hash.strip().lower()
            if isinstance(base_checkpoint_hash, str)
            else ""
        )
        if not _SHA256_RE.fullmatch(checkpoint_hash):
            raise ResearchBatchValidationError(
                "base_checkpoint_hash 必须是 64 位 SHA-256"
            )
        normalized_seed = _clean_non_negative_int(seed, "seed")
        raw_budget = _canonicalize(resource_budget, path="resource_budget")
        if not isinstance(raw_budget, dict) or not raw_budget:
            raise ResearchBatchValidationError("resource_budget 必须是非空对象")
        outputs = _normalize_outputs(expected_outputs)
        raw_failure = _canonicalize(failure_criteria, path="failure_criteria")
        if not isinstance(raw_failure, dict) or not raw_failure:
            raise ResearchBatchValidationError("failure_criteria 必须是非空对象")
        normalized_approval_input: dict[str, Any] | None = None
        if self._ledger is None and approval_evidence is not None:
            if not isinstance(approval_evidence, Mapping):
                raise ResearchBatchValidationError("approval_evidence 必须是对象")
            normalized_approval_input = _canonicalize(
                approval_evidence, path="approval_evidence"
            )
        request_fields: dict[str, Any] = {
            "experimentId": experiment,
            "expectedExperimentRevision": experiment_revision,
            "codeCommit": normalized_commit,
            "entrypoint": raw_entrypoint,
            "environmentFingerprint": raw_environment,
            "config": raw_config,
            "dataVersion": raw_data_version,
            "baseCheckpointHash": checkpoint_hash,
            "seed": normalized_seed,
            "resourceBudget": raw_budget,
            "expectedOutputs": outputs,
            "failureCriteria": raw_failure,
        }
        if normalized_approval_input is not None:
            request_fields["approvalEvidence"] = normalized_approval_input
        request_digest = _sha256_text(
            _canonical_json(
                {
                    "command": "create_job",
                    "teamId": team,
                    "actor": {
                        "actorId": normalized_actor.actor_id,
                        "role": normalized_actor.role,
                    },
                    "fields": request_fields,
                }
            )
        )

        def existing_response(connection: sqlite3.Connection) -> dict[str, Any] | None:
            existing = connection.execute(
                "SELECT command_type, request_digest, response_json "
                "FROM research_batch_idempotency "
                "WHERE team_id=? AND actor_id=? AND idempotency_key=?",
                (team, normalized_actor.actor_id, key),
            ).fetchone()
            if existing is None:
                return None
            if (
                existing["command_type"] != "create_job"
                or existing["request_digest"] != request_digest
            ):
                raise ResearchBatchIdempotencyConflictError(
                    "同一幂等键被用于不同请求内容",
                    team_id=team,
                    actor_id=normalized_actor.actor_id,
                    idempotency_key=key,
                )
            return json.loads(existing["response_json"])

        replay = self._execute_read(existing_response)
        if replay is not None:
            return replay

        approval: dict[str, Any]
        if self._ledger is not None:
            try:
                experiment_record = self._ledger.get_experiment(
                    team_id=team, experiment_id=experiment
                )
            except ResearchLedgerNotFoundError as error:
                raise ResearchBatchNotFoundError(
                    "实验不存在或不属于当前团队"
                ) from error
            except ResearchLedgerError as error:
                raise ResearchBatchValidationError(
                    f"无法核对 R1 实验: {error}"
                ) from error
            if not isinstance(experiment_record, Mapping):
                raise ResearchBatchValidationError("R1 get_experiment 返回对象不合法")
            record_team = experiment_record.get("teamId", team)
            if record_team != team:
                raise ResearchBatchNotFoundError("实验不存在或不属于当前团队")
            ledger_status = experiment_record.get("status")
            if ledger_status not in {"approved", "running"}:
                raise ResearchBatchValidationError(
                    "作业只能绑定 R1 中 approved 或 running 的实验"
                )
            record_revision = experiment_record.get("revision")
            if isinstance(record_revision, bool) or not isinstance(
                record_revision, int
            ):
                raise ResearchBatchValidationError("R1 实验缺少整数 revision")
            if record_revision != experiment_revision:
                raise ResearchBatchConflictError(
                    "实验修订与当前 R1 权威修订不一致", reason="experiment_revision"
                )
            try:
                approved_by = _clean_identifier(
                    experiment_record.get("approvedBy"),
                    "experiment.approvedBy",
                    max_length=256,
                )
                approved_role = _clean_identifier(
                    experiment_record.get("approvedRole"),
                    "experiment.approvedRole",
                    max_length=64,
                )
                approved_at = _clean_text(
                    experiment_record.get("approvedAt"),
                    "experiment.approvedAt",
                    max_length=128,
                )
            except ResearchBatchValidationError as error:
                raise ResearchBatchValidationError(
                    f"已批准实验缺少批准证据: {error}"
                ) from error
            spec_digest = experiment_record.get("specDigest")
            if spec_digest is not None and not isinstance(spec_digest, str):
                raise ResearchBatchValidationError(
                    "experiment.specDigest 必须是字符串或 null"
                )
            approval = {
                "teamId": team,
                "experimentId": experiment,
                "experimentRevision": experiment_revision,
                "experimentStatus": ledger_status,
                "approvedBy": approved_by,
                "approvedRole": approved_role,
                "approvedAt": approved_at,
                "specDigest": spec_digest,
                "source": "research_ledger_service.get_experiment",
            }
        else:
            if approval_evidence is None or not isinstance(approval_evidence, Mapping):
                raise ResearchBatchValidationError(
                    "未注入 ledger 时必须提供 approval_evidence 对象"
                )
            evidence = approval_evidence
            if evidence.get("teamId") is not None and evidence.get("teamId") != team:
                raise ResearchBatchNotFoundError("批准证据不属于当前团队")
            if (
                evidence.get("experimentId") is not None
                and evidence.get("experimentId") != experiment
            ):
                raise ResearchBatchConflictError(
                    "批准证据的 experimentId 不匹配", reason="approval_evidence"
                )
            evidence_revision = evidence.get("experimentRevision")
            if evidence_revision is not None:
                if isinstance(evidence_revision, bool) or not isinstance(
                    evidence_revision, int
                ):
                    raise ResearchBatchValidationError(
                        "approval_evidence.experimentRevision 必须是整数"
                    )
                if evidence_revision != experiment_revision:
                    raise ResearchBatchConflictError(
                        "批准证据的 experimentRevision 不匹配",
                        reason="approval_evidence",
                    )
            approval_status = evidence.get(
                "experimentStatus", evidence.get("status", "approved")
            )
            if approval_status not in {"approved", "running"}:
                raise ResearchBatchValidationError(
                    "approval_evidence 状态必须是 approved 或 running"
                )
            approved_by = _clean_identifier(
                evidence.get("approvedBy"),
                "approval_evidence.approvedBy",
                max_length=256,
            )
            approved_role = _clean_identifier(
                evidence.get("approvedRole"),
                "approval_evidence.approvedRole",
                max_length=64,
            )
            approved_at = _clean_text(
                evidence.get("approvedAt"),
                "approval_evidence.approvedAt",
                max_length=128,
            )
            spec_digest = evidence.get("specDigest")
            if spec_digest is not None and not isinstance(spec_digest, str):
                raise ResearchBatchValidationError(
                    "approval_evidence.specDigest 必须是字符串或 null"
                )
            approval = {
                "teamId": team,
                "experimentId": experiment,
                "experimentRevision": experiment_revision,
                "experimentStatus": approval_status,
                "approvedBy": approved_by,
                "approvedRole": approved_role,
                "approvedAt": approved_at,
                "specDigest": spec_digest,
                "source": "caller_approval_evidence",
            }

        spec = {
            "teamId": team,
            "experimentId": experiment,
            "experimentRevision": experiment_revision,
            "experimentStatus": approval["experimentStatus"],
            "experimentSpecDigest": approval["specDigest"],
            "approvalEvidence": approval,
            "codeCommit": normalized_commit,
            "entrypoint": raw_entrypoint,
            "environmentFingerprint": raw_environment,
            "config": raw_config,
            "dataVersion": raw_data_version,
            "baseCheckpointHash": checkpoint_hash,
            "seed": normalized_seed,
            "resourceBudget": raw_budget,
            "expectedOutputs": outputs,
            "failureCriteria": raw_failure,
        }
        spec_json = _canonical_json(spec)
        spec_hash = _sha256_text(spec_json)

        def mutate(
            connection: sqlite3.Connection, _now_ms: int, now_iso: str
        ) -> dict[str, Any]:
            replay_snapshot = existing_response(connection)
            if replay_snapshot is not None:
                return replay_snapshot
            job_id = _new_id("job")
            connection.execute(
                "INSERT INTO research_batch_jobs ("
                "team_id, job_id, experiment_id, experiment_revision, experiment_status, approved_by, "
                "approved_role, approved_at, spec_json, spec_hash, status, revision, "
                "attempt_count, fencing_epoch, "
                "created_by, created_role, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 1, 0, 0, ?, ?, ?, ?)",
                (
                    team,
                    job_id,
                    experiment,
                    experiment_revision,
                    approval["experimentStatus"],
                    approval["approvedBy"],
                    approval["approvedRole"],
                    approval["approvedAt"],
                    spec_json,
                    spec_hash,
                    normalized_actor.actor_id,
                    normalized_actor.role,
                    now_iso,
                    now_iso,
                ),
            )
            self._append_history(
                connection,
                team_id=team,
                job_id=job_id,
                revision=1,
                event="job_created",
                status="queued",
                actor=normalized_actor,
                details={"specHash": spec_hash, "experimentId": experiment},
                occurred_at=now_iso,
            )
            row = connection.execute(
                "SELECT * FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job_id),
            ).fetchone()
            snapshot = self._job_snapshot(row)
            connection.execute(
                "INSERT INTO research_batch_idempotency ("
                "team_id, actor_id, idempotency_key, command_type, request_digest, "
                "response_json, created_at"
                ") VALUES (?, ?, ?, 'create_job', ?, ?, ?)",
                (
                    team,
                    normalized_actor.actor_id,
                    key,
                    request_digest,
                    _canonical_json(snapshot),
                    now_iso,
                ),
            )
            return snapshot

        return self._execute_write(mutate)

    def get_job(self, *, team_id: str, job_id: str) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")

        def read(connection: sqlite3.Connection) -> dict[str, Any]:
            row = connection.execute(
                "SELECT * FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job),
            ).fetchone()
            if row is None:
                raise ResearchBatchNotFoundError("作业不存在或不属于当前团队")
            return self._job_snapshot(row)

        return self._execute_read(read)

    def list_jobs(
        self,
        *,
        team_id: str,
        status: str | None = None,
        limit: int = 100,
        after_job_id: str | None = None,
    ) -> list[dict[str, Any]]:
        team = _clean_identifier(team_id, "team_id")
        page_limit = _clean_positive_int(limit, "limit")
        if page_limit > 500:
            raise ResearchBatchValidationError("limit 不能超过 500")
        if status is not None and status not in _JOB_STATUSES:
            raise ResearchBatchValidationError("status 不合法")
        cursor = (
            _clean_identifier(after_job_id, "after_job_id")
            if after_job_id is not None
            else None
        )

        def read(connection: sqlite3.Connection) -> list[dict[str, Any]]:
            anchor: tuple[str, str] | None = None
            if cursor is not None:
                cursor_row = connection.execute(
                    "SELECT created_at, job_id FROM research_batch_jobs "
                    "WHERE team_id=? AND job_id=?",
                    (team, cursor),
                ).fetchone()
                if cursor_row is None:
                    raise ResearchBatchNotFoundError("分页游标作业不存在")
                anchor = (str(cursor_row["created_at"]), str(cursor_row["job_id"]))
            if anchor is None and status is None:
                rows = connection.execute(
                    "SELECT * FROM research_batch_jobs WHERE team_id=? "
                    "ORDER BY created_at ASC, job_id ASC LIMIT ?",
                    (team, page_limit),
                ).fetchall()
            elif anchor is None:
                rows = connection.execute(
                    "SELECT * FROM research_batch_jobs WHERE team_id=? AND status=? "
                    "ORDER BY created_at ASC, job_id ASC LIMIT ?",
                    (team, status, page_limit),
                ).fetchall()
            elif status is None:
                rows = connection.execute(
                    "SELECT * FROM research_batch_jobs WHERE team_id=? "
                    "AND (created_at>? OR (created_at=? AND job_id>?)) "
                    "ORDER BY created_at ASC, job_id ASC LIMIT ?",
                    (team, anchor[0], anchor[0], anchor[1], page_limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM research_batch_jobs WHERE team_id=? AND status=? "
                    "AND (created_at>? OR (created_at=? AND job_id>?)) "
                    "ORDER BY created_at ASC, job_id ASC LIMIT ?",
                    (team, status, anchor[0], anchor[0], anchor[1], page_limit),
                ).fetchall()
            return [self._job_snapshot(row) for row in rows]

        return self._execute_read(read)

    def get_job_history(self, *, team_id: str, job_id: str) -> list[dict[str, Any]]:
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")

        def read(connection: sqlite3.Connection) -> list[dict[str, Any]]:
            exists = connection.execute(
                "SELECT 1 FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job),
            ).fetchone()
            if exists is None:
                raise ResearchBatchNotFoundError("作业不存在或不属于当前团队")
            rows = connection.execute(
                "SELECT * FROM research_batch_job_history WHERE team_id=? AND job_id=? "
                "ORDER BY sequence ASC",
                (team, job),
            ).fetchall()
            return [
                {
                    "sequence": int(row["sequence"]),
                    "teamId": row["team_id"],
                    "jobId": row["job_id"],
                    "revision": int(row["revision"]),
                    "event": row["event"],
                    "status": row["status"],
                    "actorId": row["actor_id"],
                    "actorRole": row["actor_role"],
                    "workerId": row["worker_id"],
                    "leaseId": row["lease_id"],
                    "fencingEpoch": row["fencing_epoch"],
                    "details": json.loads(row["details_json"]),
                    "occurredAt": row["occurred_at"],
                }
                for row in rows
            ]

        return self._execute_read(read)

    def _job_snapshot(self, row: sqlite3.Row) -> dict[str, Any]:
        spec = json.loads(row["spec_json"])
        if _sha256_text(_canonical_json(spec)) != row["spec_hash"]:
            raise ResearchBatchSchemaError("作业规格与 specHash 不一致")
        return {
            "ruleVersion": RULE_VERSION,
            "teamId": row["team_id"],
            "jobId": row["job_id"],
            "experimentId": row["experiment_id"],
            "experimentRevision": int(row["experiment_revision"]),
            "experimentStatus": row["experiment_status"],
            "approvedBy": row["approved_by"],
            "approvedRole": row["approved_role"],
            "approvedAt": row["approved_at"],
            "approvalEvidence": spec.get("approvalEvidence"),
            "spec": spec,
            "specHash": row["spec_hash"],
            "status": row["status"],
            "revision": int(row["revision"]),
            "attemptCount": int(row["attempt_count"]),
            "failureCode": row["failure_code"],
            "failureReason": row["failure_reason"],
            "workerId": row["worker_id"],
            "leaseId": row["lease_id"],
            "fencingEpoch": int(row["fencing_epoch"]),
            "leaseExpiresAt": (
                _format_time(int(row["lease_expires_at_ms"]))
                if row["lease_expires_at_ms"] is not None
                else None
            ),
            "leaseExpiresAtMs": row["lease_expires_at_ms"],
            "artifactManifestHash": row["artifact_manifest_hash"],
            "createdBy": row["created_by"],
            "createdRole": row["created_role"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
            "ledgerSync": {
                "start": {
                    "status": row["ledger_start_status"],
                    "eventId": row["ledger_start_event_id"],
                    "error": row["ledger_start_error"],
                },
                "submit": {
                    "status": row["ledger_submit_status"],
                    "eventId": row["ledger_submit_event_id"],
                    "error": row["ledger_submit_error"],
                },
            },
        }

    def _append_history(
        self,
        connection: sqlite3.Connection,
        *,
        team_id: str,
        job_id: str,
        revision: int,
        event: str,
        status: str,
        actor: Actor | None = None,
        worker_id: str | None = None,
        lease_id: str | None = None,
        fencing_epoch: int | None = None,
        details: Mapping[str, Any] | None = None,
        occurred_at: str,
    ) -> None:
        connection.execute(
            "INSERT INTO research_batch_job_history ("
            "team_id, job_id, revision, event, status, actor_id, actor_role, "
            "worker_id, lease_id, fencing_epoch, details_json, occurred_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                team_id,
                job_id,
                revision,
                event,
                status,
                actor.actor_id if actor else None,
                actor.role if actor else None,
                worker_id,
                lease_id,
                fencing_epoch,
                _canonical_json(dict(details or {})),
                occurred_at,
            ),
        )

    # ------------------------------------------------------------------
    # Worker 注册、租约、心跳与 fencing
    # ------------------------------------------------------------------

    def register_worker(
        self,
        *,
        team_id: str,
        worker_id: str,
        actor: Actor,
        capabilities: list[str] | tuple[str, ...] = (),
        lease_ttl_ms: int = DEFAULT_LEASE_TTL_MS,
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        worker = _clean_identifier(worker_id, "worker_id")
        normalized_actor = _normalize_actor(actor)
        if normalized_actor.role != Role.EXECUTOR.value:
            raise ResearchBatchPermissionError(
                "Worker 必须绑定 executor 角色", reason="role"
            )
        ttl = _clean_positive_int(lease_ttl_ms, "lease_ttl_ms")
        if ttl > 24 * 60 * 60 * 1000:
            raise ResearchBatchValidationError("lease_ttl_ms 不能超过 24 小时")
        normalized_caps: list[str] = []
        for index, raw_capability in enumerate(capabilities):
            cap = _clean_identifier(
                raw_capability, f"capabilities[{index}]", max_length=128
            )
            if cap not in normalized_caps:
                normalized_caps.append(cap)
        caps_json = _canonical_json(normalized_caps)

        def mutate(
            connection: sqlite3.Connection, _now_ms: int, now_iso: str
        ) -> dict[str, Any]:
            existing = connection.execute(
                "SELECT * FROM research_batch_workers WHERE team_id=? AND worker_id=?",
                (team, worker),
            ).fetchone()
            if (
                existing is not None
                and existing["actor_id"] != normalized_actor.actor_id
            ):
                raise ResearchBatchConflictError(
                    "worker_id 已绑定其他 actor", reason="worker_actor"
                )
            connection.execute(
                "INSERT INTO research_batch_workers ("
                "team_id, worker_id, actor_id, actor_role, capabilities_json, "
                "lease_ttl_ms, active, registered_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?) "
                "ON CONFLICT(team_id, worker_id) DO UPDATE SET "
                "actor_role=excluded.actor_role, capabilities_json=excluded.capabilities_json, "
                "lease_ttl_ms=excluded.lease_ttl_ms, active=1, updated_at=excluded.updated_at",
                (
                    team,
                    worker,
                    normalized_actor.actor_id,
                    normalized_actor.role,
                    caps_json,
                    ttl,
                    now_iso,
                    now_iso,
                ),
            )
            row = connection.execute(
                "SELECT * FROM research_batch_workers WHERE team_id=? AND worker_id=?",
                (team, worker),
            ).fetchone()
            return self._worker_snapshot(row)

        return self._execute_write(mutate)

    def _worker_snapshot(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "teamId": row["team_id"],
            "workerId": row["worker_id"],
            "actorId": row["actor_id"],
            "actorRole": row["actor_role"],
            "capabilities": json.loads(row["capabilities_json"]),
            "leaseTtlMs": int(row["lease_ttl_ms"]),
            "active": bool(row["active"]),
            "registeredAt": row["registered_at"],
            "updatedAt": row["updated_at"],
            "lastHeartbeatAt": row["last_heartbeat_at"],
        }

    def get_worker(self, *, team_id: str, worker_id: str) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        worker = _clean_identifier(worker_id, "worker_id")

        def read(connection: sqlite3.Connection) -> dict[str, Any]:
            row = connection.execute(
                "SELECT * FROM research_batch_workers WHERE team_id=? AND worker_id=?",
                (team, worker),
            ).fetchone()
            if row is None:
                raise ResearchBatchNotFoundError("Worker 不存在或不属于当前团队")
            return self._worker_snapshot(row)

        return self._execute_read(read)

    def deactivate_worker(
        self, *, team_id: str, worker_id: str, actor: Actor
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        worker = _clean_identifier(worker_id, "worker_id")
        normalized_actor = _normalize_actor(actor)
        if normalized_actor.role != Role.RESEARCH_LEAD.value:
            raise ResearchBatchPermissionError(
                "只有 research_lead 可以撤销 Worker", reason="role"
            )

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> dict[str, Any]:
            worker_row = connection.execute(
                "SELECT * FROM research_batch_workers WHERE team_id=? AND worker_id=?",
                (team, worker),
            ).fetchone()
            if worker_row is None:
                raise ResearchBatchNotFoundError("Worker 不存在或不属于当前团队")
            connection.execute(
                "UPDATE research_batch_workers SET active=0, updated_at=? "
                "WHERE team_id=? AND worker_id=?",
                (now_iso, team, worker),
            )
            leases = connection.execute(
                "SELECT l.*, j.status AS job_status, j.revision AS job_revision "
                "FROM research_batch_leases l JOIN research_batch_jobs j "
                "ON j.team_id=l.team_id AND j.job_id=l.job_id "
                "WHERE l.team_id=? AND l.worker_id=? AND l.ended_at_ms IS NULL "
                "AND j.status='running'",
                (team, worker),
            ).fetchall()
            for lease in leases:
                job_id = lease["job_id"]
                new_revision = int(lease["job_revision"]) + 1
                connection.execute(
                    "UPDATE research_batch_leases SET ended_at_ms=?, end_reason='worker_revoked' "
                    "WHERE team_id=? AND lease_id=?",
                    (now_ms, team, lease["lease_id"]),
                )
                connection.execute(
                    "UPDATE research_batch_jobs SET status='queued', worker_id=NULL, "
                    "lease_id=NULL, lease_expires_at_ms=NULL, revision=?, updated_at=? "
                    "WHERE team_id=? AND job_id=? AND lease_id=?",
                    (new_revision, now_iso, team, job_id, lease["lease_id"]),
                )
                self._append_history(
                    connection,
                    team_id=team,
                    job_id=job_id,
                    revision=new_revision,
                    event="worker_revoked",
                    status="queued",
                    actor=normalized_actor,
                    worker_id=worker,
                    lease_id=lease["lease_id"],
                    fencing_epoch=int(lease["fencing_epoch"]),
                    details={"reason": "worker_revoked"},
                    occurred_at=now_iso,
                )
            row = connection.execute(
                "SELECT * FROM research_batch_workers WHERE team_id=? AND worker_id=?",
                (team, worker),
            ).fetchone()
            return self._worker_snapshot(row)

        return self._execute_write(mutate)

    def claim_job(self, *, team_id: str, job_id: str, worker_id: str) -> dict[str, Any]:
        """原子认领作业并签发唯一租约 token、递增 epoch 与 TTL。

        使用 ``BEGIN IMMEDIATE`` 写锁和条件更新保证并发下最多一个 Worker 获得有效租约；
        到期边界 ``now_ms == expires_at_ms`` 即允许回收，旧 epoch 永久 fencing。
        """
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")
        worker = _clean_identifier(worker_id, "worker_id")

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> dict[str, Any]:
            worker_row = connection.execute(
                "SELECT * FROM research_batch_workers WHERE team_id=? AND worker_id=?",
                (team, worker),
            ).fetchone()
            if worker_row is None or not worker_row["active"]:
                raise ResearchBatchPermissionError(
                    "Worker 未注册或已停用", reason="worker_inactive"
                )
            row = connection.execute(
                "SELECT * FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job),
            ).fetchone()
            if row is None:
                raise ResearchBatchNotFoundError("作业不存在或不属于当前团队")
            if row["status"] not in {"queued", "running"}:
                raise ResearchBatchIllegalTransitionError(
                    "当前作业状态不可认领",
                    job_id=job,
                    current_status=row["status"],
                    command="claim_job",
                )
            expired_claim = False
            old_lease_id: str | None = None
            if row["status"] == "running":
                expires = row["lease_expires_at_ms"]
                if expires is None or int(expires) > now_ms:
                    raise ResearchBatchConflictError(
                        "作业已有未过期的有效租约", reason="leased"
                    )
                expired_claim = True
                old_lease_id = row["lease_id"]
                old_lease = connection.execute(
                    "SELECT * FROM research_batch_leases WHERE team_id=? AND lease_id=?",
                    (team, row["lease_id"]),
                ).fetchone()
                if old_lease is not None and old_lease["ended_at_ms"] is None:
                    connection.execute(
                        "UPDATE research_batch_leases SET ended_at_ms=?, end_reason='expired' "
                        "WHERE team_id=? AND lease_id=?",
                        (now_ms, team, old_lease["lease_id"]),
                    )
                self._append_history(
                    connection,
                    team_id=team,
                    job_id=job,
                    revision=int(row["revision"]),
                    event="lease_expired",
                    status="running",
                    worker_id=row["worker_id"],
                    lease_id=row["lease_id"],
                    fencing_epoch=int(row["fencing_epoch"]),
                    details={"expiredAtMs": now_ms},
                    occurred_at=now_iso,
                )
            epoch = int(row["fencing_epoch"]) + 1
            lease_id = _new_id("lease")
            new_revision = int(row["revision"]) + 1
            ttl_ms = int(worker_row["lease_ttl_ms"])
            expires_at_ms = now_ms + ttl_ms
            attempt_count = int(row["attempt_count"]) + 1
            connection.execute(
                "INSERT INTO research_batch_leases ("
                "team_id, job_id, lease_id, worker_id, fencing_epoch, claimed_at_ms, "
                "expires_at_ms, last_heartbeat_at_ms"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    team,
                    job,
                    lease_id,
                    worker,
                    epoch,
                    now_ms,
                    expires_at_ms,
                    now_ms,
                ),
            )
            if expired_claim:
                update_cursor = connection.execute(
                    "UPDATE research_batch_jobs SET status='running', revision=?, attempt_count=?, "
                    "worker_id=?, lease_id=?, fencing_epoch=?, lease_expires_at_ms=?, "
                    "updated_at=? WHERE team_id=? AND job_id=? AND status='running' AND revision=? "
                    "AND fencing_epoch=? AND lease_id=? AND lease_expires_at_ms IS NOT NULL "
                    "AND lease_expires_at_ms<=?",
                    (
                        new_revision,
                        attempt_count,
                        worker,
                        lease_id,
                        epoch,
                        expires_at_ms,
                        now_iso,
                        team,
                        job,
                        int(row["revision"]),
                        int(row["fencing_epoch"]),
                        old_lease_id,
                        now_ms,
                    ),
                )
            else:
                update_cursor = connection.execute(
                    "UPDATE research_batch_jobs SET status='running', revision=?, attempt_count=?, "
                    "worker_id=?, lease_id=?, fencing_epoch=?, lease_expires_at_ms=?, "
                    "updated_at=? WHERE team_id=? AND job_id=? AND status='queued' "
                    "AND revision=? AND fencing_epoch=?",
                    (
                        new_revision,
                        attempt_count,
                        worker,
                        lease_id,
                        epoch,
                        expires_at_ms,
                        now_iso,
                        team,
                        job,
                        int(row["revision"]),
                        int(row["fencing_epoch"]),
                    ),
                )
            if update_cursor.rowcount != 1:
                raise ResearchBatchConflictError(
                    "条件更新未命中，作业状态已被并发命令修改", reason="claim_race"
                )
            self._append_history(
                connection,
                team_id=team,
                job_id=job,
                revision=new_revision,
                event="lease_reclaimed" if expired_claim else "lease_claimed",
                status="running",
                worker_id=worker,
                lease_id=lease_id,
                fencing_epoch=epoch,
                details={
                    "attemptCount": attempt_count,
                    "expiresAtMs": expires_at_ms,
                },
                occurred_at=now_iso,
            )
            claimed = connection.execute(
                "SELECT * FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job),
            ).fetchone()
            return self._job_snapshot(claimed)

        return self._execute_write(mutate)

    def heartbeat(
        self,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")
        worker = _clean_identifier(worker_id, "worker_id")
        lease = _clean_identifier(lease_id, "lease_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> dict[str, Any]:
            lease_row = self._require_active_lease(
                connection,
                team_id=team,
                job_id=job,
                worker_id=worker,
                lease_id=lease,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="heartbeat",
            )
            worker_row = connection.execute(
                "SELECT * FROM research_batch_workers WHERE team_id=? AND worker_id=?",
                (team, worker),
            ).fetchone()
            if worker_row is None or not worker_row["active"]:
                raise ResearchBatchPermissionError(
                    "Worker 已停用", reason="worker_inactive"
                )
            expires_at_ms = now_ms + int(worker_row["lease_ttl_ms"])
            connection.execute(
                "UPDATE research_batch_leases SET expires_at_ms=?, last_heartbeat_at_ms=? "
                "WHERE team_id=? AND lease_id=?",
                (expires_at_ms, now_ms, team, lease),
            )
            connection.execute(
                "UPDATE research_batch_workers SET last_heartbeat_at=?, updated_at=? "
                "WHERE team_id=? AND worker_id=?",
                (now_iso, now_iso, team, worker),
            )
            connection.execute(
                "UPDATE research_batch_jobs SET lease_expires_at_ms=?, updated_at=? "
                "WHERE team_id=? AND job_id=?",
                (expires_at_ms, now_iso, team, job),
            )
            return {
                "teamId": team,
                "jobId": job,
                "leaseId": lease,
                "workerId": worker,
                "fencingEpoch": epoch,
                "heartbeatAt": now_iso,
                "expiresAt": _format_time(expires_at_ms),
                "expiresAtMs": expires_at_ms,
                "claimedAtMs": int(lease_row["claimed_at_ms"]),
            }

        return self._execute_write(mutate)

    def _require_active_lease(
        self,
        connection: sqlite3.Connection,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
        now_ms: int,
        command: str,
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM research_batch_jobs WHERE team_id=? AND job_id=?",
            (team_id, job_id),
        ).fetchone()
        if row is None:
            raise ResearchBatchNotFoundError("作业不存在或不属于当前团队")
        current_epoch = int(row["fencing_epoch"])
        lease_row = connection.execute(
            "SELECT * FROM research_batch_leases WHERE team_id=? AND lease_id=?",
            (team_id, lease_id),
        ).fetchone()
        if lease_row is None:
            raise ResearchBatchLeaseError(
                "租约不存在",
                reason="lease_not_found",
                job_id=job_id,
                fencing_epoch=fencing_epoch,
                current_epoch=current_epoch,
            )
        if (
            fencing_epoch != current_epoch
            or int(lease_row["fencing_epoch"]) != fencing_epoch
        ):
            raise ResearchBatchLeaseError(
                "fencing epoch 已过期，租约已被更新 epoch 替换",
                reason="stale_epoch",
                job_id=job_id,
                fencing_epoch=fencing_epoch,
                current_epoch=current_epoch,
            )
        if lease_row["worker_id"] != worker_id:
            raise ResearchBatchLeaseError(
                "租约不属于该 Worker",
                reason="worker_mismatch",
                job_id=job_id,
                fencing_epoch=fencing_epoch,
                current_epoch=current_epoch,
            )
        if lease_row["ended_at_ms"] is not None:
            end_reason = str(lease_row["end_reason"] or "released")
            reason = "lease_expired" if end_reason == "expired" else "lease_released"
            raise ResearchBatchLeaseError(
                f"租约已结束: {end_reason}",
                reason=reason,
                job_id=job_id,
                fencing_epoch=fencing_epoch,
                current_epoch=current_epoch,
                end_reason=end_reason,
            )
        if row["lease_id"] != lease_id or row["worker_id"] != worker_id:
            raise ResearchBatchLeaseError(
                "作业当前租约已不再指向该 Worker/token",
                reason="lease_released",
                job_id=job_id,
                fencing_epoch=fencing_epoch,
                current_epoch=current_epoch,
                end_reason="replaced",
            )
        if row["status"] != "running":
            status = str(row["status"])
            raise ResearchBatchLeaseError(
                f"作业状态 {status} 不接受租约操作",
                reason="lease_released" if status == "cancelled" else "job_not_running",
                job_id=job_id,
                fencing_epoch=fencing_epoch,
                current_epoch=current_epoch,
                end_reason=status,
            )
        if now_ms >= int(lease_row["expires_at_ms"]):
            raise ResearchBatchLeaseError(
                f"租约已过期（{command} 在到期边界即拒绝）",
                reason="lease_expired",
                job_id=job_id,
                fencing_epoch=fencing_epoch,
                current_epoch=current_epoch,
            )
        return lease_row

    def release_lease(
        self,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
        reason: str = "released",
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")
        worker = _clean_identifier(worker_id, "worker_id")
        lease = _clean_identifier(lease_id, "lease_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        normalized_reason = _clean_text(reason, "reason", max_length=512)

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> dict[str, Any]:
            self._require_active_lease(
                connection,
                team_id=team,
                job_id=job,
                worker_id=worker,
                lease_id=lease,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="release_lease",
            )
            row = connection.execute(
                "SELECT * FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job),
            ).fetchone()
            new_revision = int(row["revision"]) + 1
            connection.execute(
                "UPDATE research_batch_leases SET ended_at_ms=?, end_reason='released' "
                "WHERE team_id=? AND lease_id=?",
                (now_ms, team, lease),
            )
            connection.execute(
                "UPDATE research_batch_jobs SET status='queued', worker_id=NULL, lease_id=NULL, "
                "lease_expires_at_ms=NULL, revision=?, updated_at=? "
                "WHERE team_id=? AND job_id=?",
                (new_revision, now_iso, team, job),
            )
            self._append_history(
                connection,
                team_id=team,
                job_id=job,
                revision=new_revision,
                event="lease_released",
                status="queued",
                worker_id=worker,
                lease_id=lease,
                fencing_epoch=epoch,
                details={"reason": normalized_reason},
                occurred_at=now_iso,
            )
            updated = connection.execute(
                "SELECT * FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job),
            ).fetchone()
            return self._job_snapshot(updated)

        return self._execute_write(mutate)

    def expire_leases(self, *, team_id: str | None = None) -> list[str]:
        team = _clean_identifier(team_id, "team_id") if team_id is not None else None

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> list[str]:
            params: list[Any] = [now_ms]
            query = (
                "SELECT * FROM research_batch_jobs WHERE status='running' "
                "AND lease_expires_at_ms IS NOT NULL AND lease_expires_at_ms<=?"
            )
            if team is not None:
                query += " AND team_id=?"
                params.append(team)
            rows = connection.execute(query, tuple(params)).fetchall()
            expired: list[str] = []
            for row in rows:
                new_revision = int(row["revision"]) + 1
                connection.execute(
                    "UPDATE research_batch_leases SET ended_at_ms=?, end_reason='expired' "
                    "WHERE team_id=? AND lease_id=? AND ended_at_ms IS NULL",
                    (now_ms, row["team_id"], row["lease_id"]),
                )
                connection.execute(
                    "UPDATE research_batch_jobs SET status='queued', worker_id=NULL, "
                    "lease_id=NULL, lease_expires_at_ms=NULL, revision=?, updated_at=? "
                    "WHERE team_id=? AND job_id=?",
                    (new_revision, now_iso, row["team_id"], row["job_id"]),
                )
                self._append_history(
                    connection,
                    team_id=row["team_id"],
                    job_id=row["job_id"],
                    revision=new_revision,
                    event="lease_expired_cleanup",
                    status="queued",
                    worker_id=row["worker_id"],
                    lease_id=row["lease_id"],
                    fencing_epoch=int(row["fencing_epoch"]),
                    details={"expiredAtMs": now_ms},
                    occurred_at=now_iso,
                )
                expired.append(row["job_id"])
            return expired

        return self._execute_write(mutate)

    # ------------------------------------------------------------------
    # 作业终态与取消
    # ------------------------------------------------------------------

    def cancel_job(
        self, *, team_id: str, job_id: str, actor: Actor, reason: str = "cancelled"
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")
        normalized_actor = _normalize_actor(actor)
        normalized_reason = _clean_text(reason, "reason", max_length=2000)

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> dict[str, Any]:
            row = connection.execute(
                "SELECT * FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job),
            ).fetchone()
            if row is None:
                raise ResearchBatchNotFoundError("作业不存在或不属于当前团队")
            if normalized_actor.role in {Role.RESEARCH_LEAD.value, "system"} or (
                normalized_actor.role == Role.EXECUTOR.value
                and normalized_actor.actor_id == row["created_by"]
            ):
                allowed = True
            else:
                allowed = False
            if not allowed:
                raise ResearchBatchPermissionError(
                    "只有 research_lead、system 或作业创建 executor 可以取消作业",
                    reason="role",
                )
            if row["status"] == "cancelled":
                return self._job_snapshot(row)
            if row["status"] in {"succeeded", "failed"}:
                raise ResearchBatchIllegalTransitionError(
                    "终态作业不能取消",
                    job_id=job,
                    current_status=row["status"],
                    command="cancel_job",
                )
            new_revision = int(row["revision"]) + 1
            if row["lease_id"] is not None:
                connection.execute(
                    "UPDATE research_batch_leases SET ended_at_ms=?, end_reason='cancelled' "
                    "WHERE team_id=? AND lease_id=? AND ended_at_ms IS NULL",
                    (now_ms, team, row["lease_id"]),
                )
            connection.execute(
                "UPDATE research_batch_jobs SET status='cancelled', failure_code='cancelled', "
                "failure_reason=?, worker_id=NULL, lease_id=NULL, "
                "lease_expires_at_ms=NULL, revision=?, updated_at=? "
                "WHERE team_id=? AND job_id=?",
                (normalized_reason, new_revision, now_iso, team, job),
            )
            self._append_history(
                connection,
                team_id=team,
                job_id=job,
                revision=new_revision,
                event="job_cancelled",
                status="cancelled",
                actor=normalized_actor,
                worker_id=row["worker_id"],
                lease_id=row["lease_id"],
                fencing_epoch=int(row["fencing_epoch"]),
                details={"reason": normalized_reason},
                occurred_at=now_iso,
            )
            updated = connection.execute(
                "SELECT * FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job),
            ).fetchone()
            return self._job_snapshot(updated)

        return self._execute_write(mutate)

    # ------------------------------------------------------------------
    # 任务隔离暂存、内容寻址产物与清单
    # ------------------------------------------------------------------

    def _task_staging_dir_path(
        self, *, job_id: str, lease_id: str, fencing_epoch: int
    ) -> Path:
        root = self.staging_root.resolve()
        return root / job_id / f"{lease_id}-{fencing_epoch}"

    def _ensure_task_staging_dir(
        self,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
        command: str,
    ) -> Path:
        def validate(connection: sqlite3.Connection) -> None:
            now_ms, _ = self._now_parts()
            self._require_active_lease(
                connection,
                team_id=team_id,
                job_id=job_id,
                worker_id=worker_id,
                lease_id=lease_id,
                fencing_epoch=fencing_epoch,
                now_ms=now_ms,
                command=command,
            )

        self._execute_read(validate)
        if self.staging_root.is_symlink():
            raise ResearchBatchArtifactError("staging_dir 不能是符号链接")
        root = self.staging_root.resolve()
        job_dir = root / job_id
        task_dir = job_dir / f"{lease_id}-{fencing_epoch}"
        for directory in (job_dir, task_dir):
            if directory.is_symlink():
                raise ResearchBatchArtifactError("任务暂存路径不能是符号链接")
            if directory.exists():
                if not directory.is_dir():
                    raise ResearchBatchArtifactError("任务暂存路径不是目录")
            else:
                try:
                    directory.mkdir()
                except OSError as error:
                    raise ResearchBatchStorageError(
                        f"创建任务暂存目录失败: {error}"
                    ) from error
        try:
            resolved = task_dir.resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, ValueError) as error:
            raise ResearchBatchArtifactError("任务暂存目录逃逸或不可用") from error
        return task_dir

    def task_staging_dir(
        self,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
    ) -> Path:
        """返回当前有效租约独占的暂存目录，并校验 worker/job/epoch/未过期。"""
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")
        worker = _clean_identifier(worker_id, "worker_id")
        lease = _clean_identifier(lease_id, "lease_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        return self._ensure_task_staging_dir(
            team_id=team,
            job_id=job,
            worker_id=worker,
            lease_id=lease,
            fencing_epoch=epoch,
            command="task_staging_dir",
        )

    def prepare_staging_path(
        self,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
        filename: str,
    ) -> Path:
        base_name = _clean_logical_name(filename, "filename")
        if "/" in base_name:
            raise ResearchBatchValidationError("filename 必须是单层文件名")
        task_dir = self.task_staging_dir(
            team_id=team_id,
            job_id=job_id,
            worker_id=worker_id,
            lease_id=lease_id,
            fencing_epoch=fencing_epoch,
        )
        path = task_dir / base_name
        if path.exists() or path.is_symlink():
            raise ResearchBatchConflictError(
                "暂存文件名已存在", reason="staging_exists"
            )
        return path

    @staticmethod
    def _remove_owned_file(path: Path, task_dir: Path) -> None:
        try:
            if task_dir.is_symlink() or task_dir.parent.is_symlink():
                return
            root = task_dir.resolve()
            resolved = path.resolve()
            resolved.relative_to(root)
        except (OSError, ValueError):
            return
        try:
            if path.is_symlink():
                path.unlink(missing_ok=True)
            elif resolved.is_file():
                resolved.unlink(missing_ok=True)
        except OSError:
            pass

    def _write_temp_bytes(
        self, path: Path, data: bytes | bytearray | memoryview
    ) -> tuple[str, int]:
        view = memoryview(data).cast("B")
        if len(view) > self._max_artifact_bytes:
            raise ResearchBatchArtifactError("产物超过大小上限")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        digester = hashlib.sha256()
        total = 0
        try:
            descriptor = os.open(path, flags, 0o600)
        except OSError as error:
            raise ResearchBatchStorageError(f"创建暂存临时文件失败: {error}") from error
        try:
            with os.fdopen(descriptor, "wb") as handle:
                while total < len(view):
                    chunk = view[total : total + 1024 * 1024]
                    handle.write(chunk)
                    digester.update(chunk)
                    total += len(chunk)
                handle.flush()
                os.fsync(handle.fileno())
            if total != len(view):
                raise ResearchBatchArtifactError("产物写入不完整（截断）")
        except BaseException:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return digester.hexdigest(), total

    def _copy_source_to_temp(
        self, source_path: Path, temp_path: Path, *, expected_size: int
    ) -> tuple[str, int]:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        digester = hashlib.sha256()
        total = 0
        try:
            source_handle = source_path.open("rb")
        except OSError as error:
            raise ResearchBatchArtifactError(f"读取暂存产物失败: {error}") from error
        try:
            try:
                descriptor = os.open(temp_path, flags, 0o600)
            except OSError as error:
                raise ResearchBatchStorageError(
                    f"创建暂存临时文件失败: {error}"
                ) from error
            try:
                with source_handle, os.fdopen(descriptor, "wb") as target_handle:
                    while True:
                        chunk = source_handle.read(1024 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > self._max_artifact_bytes:
                            raise ResearchBatchArtifactError("产物超过大小上限")
                        target_handle.write(chunk)
                        digester.update(chunk)
                    target_handle.flush()
                    os.fsync(target_handle.fileno())
            except OSError as error:
                raise ResearchBatchStorageError(f"复制暂存文件失败: {error}") from error
            if total != expected_size:
                raise ResearchBatchArtifactError("暂存产物被截断或读取期间大小变化")
        except BaseException:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return digester.hexdigest(), total

    def _install_content_file(
        self,
        temp_path: Path,
        destination: Path,
        *,
        sha256: str,
        size_bytes: int,
    ) -> None:
        try:
            os.replace(temp_path, destination)
        except OSError as error:
            if error.errno != errno.EXDEV:
                raise ResearchBatchStorageError(f"产物原子落盘失败: {error}") from error
            side_temp = destination.parent / f".incoming-{uuid.uuid4().hex}.tmp"
            try:
                copied_sha, copied_size = self._copy_source_to_temp(
                    temp_path, side_temp, expected_size=size_bytes
                )
                if copied_sha != sha256 or copied_size != size_bytes:
                    raise ResearchBatchArtifactError("跨盘复制后产物哈希或大小不一致")
                os.replace(side_temp, destination)
            except OSError as copy_error:
                raise ResearchBatchStorageError(
                    f"跨盘产物原子落盘失败: {copy_error}"
                ) from copy_error
            finally:
                try:
                    side_temp.unlink(missing_ok=True)
                except OSError:
                    pass
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
        _fsync_directory(destination.parent)

    def _insert_artifact_record(
        self,
        connection: sqlite3.Connection,
        *,
        artifact_id: str,
        team_id: str,
        job_id: str,
        kind: str,
        media_type: str,
        sha256: str,
        size_bytes: int,
        relative_path: str,
        spec_hash: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
        created_at: str,
    ) -> None:
        connection.execute(
            "INSERT INTO research_batch_artifacts ("
            "team_id, job_id, artifact_id, kind, media_type, sha256, size_bytes, "
            "relative_path, spec_hash, worker_id, lease_id, fencing_epoch, created_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                team_id,
                job_id,
                artifact_id,
                kind,
                media_type,
                sha256,
                size_bytes,
                relative_path,
                spec_hash,
                worker_id,
                lease_id,
                fencing_epoch,
                created_at,
            ),
        )

    def publish_artifact(
        self,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
        kind: str,
        source: str | Path | bytes | bytearray | memoryview,
        media_type: str = "application/octet-stream",
        expected_sha256: str | None = None,
    ) -> dict[str, Any]:
        """发布不可变产物。

        ``source`` 可为本租约隔离暂存目录内的文件路径，也可直接传 bytes。输入先写入
        隔离临时文件并完成 fsync、SHA-256 与大小/截断校验，再原子落入内容寻址路径，
        最后在 SQLite 写事务中复核有效租约并登记清单。失败时清理本次临时与无引用对象。
        """
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")
        worker = _clean_identifier(worker_id, "worker_id")
        lease = _clean_identifier(lease_id, "lease_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        normalized_kind = _clean_logical_name(kind, "kind")
        normalized_media = _clean_text(media_type, "media_type", max_length=128)
        if expected_sha256 is not None and not isinstance(expected_sha256, str):
            raise ResearchBatchValidationError(
                "expected_sha256 必须是 64 位 SHA-256 或 null"
            )
        expected = (
            expected_sha256.strip().lower() if expected_sha256 is not None else None
        )
        if expected is not None and not _SHA256_RE.fullmatch(expected):
            raise ResearchBatchValidationError("expected_sha256 必须是 64 位 SHA-256")
        is_bytes = isinstance(source, (bytes, bytearray, memoryview))
        if not is_bytes and not isinstance(source, (str, Path)):
            raise ResearchBatchValidationError("source 必须是 bytes 或暂存文件路径")

        task_dir = self._task_staging_dir_path(
            job_id=job, lease_id=lease, fencing_epoch=epoch
        )
        candidate_source = None if is_bytes else Path(source)
        source_path: Path | None = None
        temp_path: Path | None = None
        created_destination = False
        sha256 = ""
        try:

            def validate_lease(connection: sqlite3.Connection) -> None:
                now_ms, _ = self._now_parts()
                self._require_active_lease(
                    connection,
                    team_id=team,
                    job_id=job,
                    worker_id=worker,
                    lease_id=lease,
                    fencing_epoch=epoch,
                    now_ms=now_ms,
                    command="publish_artifact",
                )

            self._execute_read(validate_lease)
            if candidate_source is None:
                task_dir = self._ensure_task_staging_dir(
                    team_id=team,
                    job_id=job,
                    worker_id=worker,
                    lease_id=lease,
                    fencing_epoch=epoch,
                    command="publish_artifact",
                )
            else:
                if not task_dir.exists() or task_dir.is_symlink():
                    raise ResearchBatchArtifactError("暂存文件不属于当前租约隔离目录")
                source_path = _assert_no_symlink_components(
                    candidate_source, root=task_dir
                )
                if not source_path.is_file():
                    raise ResearchBatchArtifactError("暂存产物不是普通文件")
                task_dir = self._ensure_task_staging_dir(
                    team_id=team,
                    job_id=job,
                    worker_id=worker,
                    lease_id=lease,
                    fencing_epoch=epoch,
                    command="publish_artifact",
                )
            temp_path = task_dir / f".incoming-{uuid.uuid4().hex}.tmp"
            if is_bytes:
                sha256, size_bytes = self._write_temp_bytes(temp_path, source)
            else:
                assert source_path is not None
                before = source_path.stat()
                sha256, size_bytes = self._copy_source_to_temp(
                    source_path, temp_path, expected_size=before.st_size
                )
                after = source_path.stat()
                if (
                    after.st_size != before.st_size
                    or after.st_mtime_ns != before.st_mtime_ns
                ):
                    raise ResearchBatchArtifactError("暂存产物在读取期间被截断或修改")
            if expected is not None and sha256 != expected:
                raise ResearchBatchArtifactError("产物 SHA-256 与调用方期望不符")

            destination = self._content_path(sha256)
            relative_path = self._content_relative(sha256)

            def mutate(
                connection: sqlite3.Connection, now_ms: int, now_iso: str
            ) -> dict[str, Any]:
                nonlocal created_destination
                self._require_active_lease(
                    connection,
                    team_id=team,
                    job_id=job,
                    worker_id=worker,
                    lease_id=lease,
                    fencing_epoch=epoch,
                    now_ms=now_ms,
                    command="publish_artifact",
                )
                job_row = connection.execute(
                    "SELECT spec_hash, status FROM research_batch_jobs "
                    "WHERE team_id=? AND job_id=?",
                    (team, job),
                ).fetchone()
                existing = connection.execute(
                    "SELECT * FROM research_batch_artifacts "
                    "WHERE team_id=? AND job_id=? AND kind=?",
                    (team, job, normalized_kind),
                ).fetchone()
                if existing is not None:
                    if (
                        existing["sha256"] == sha256
                        and int(existing["size_bytes"]) == size_bytes
                        and existing["relative_path"] == relative_path
                        and existing["media_type"] == normalized_media
                        and existing["lease_id"] == lease
                        and int(existing["fencing_epoch"]) == epoch
                        and existing["worker_id"] == worker
                    ):
                        self.verify_content_object(sha256, expected_size=size_bytes)
                        return self._artifact_snapshot(existing)
                    raise ResearchBatchConflictError(
                        "产物 kind 已绑定不同内容或租约，清单不可变",
                        reason="artifact_kind_conflict",
                    )
                try:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                except OSError as error:
                    raise ResearchBatchStorageError(
                        f"创建内容寻址目录失败: {error}"
                    ) from error
                self._assert_content_path(destination)
                if destination.exists():
                    existing_sha, existing_size = self._verify_content_path(destination)
                    if existing_sha != sha256 or existing_size != size_bytes:
                        raise ResearchBatchArtifactError(
                            "内容寻址对象已存在但哈希或大小不一致"
                        )
                else:
                    assert temp_path is not None
                    self._install_content_file(
                        temp_path,
                        destination,
                        sha256=sha256,
                        size_bytes=size_bytes,
                    )
                    created_destination = True
                artifact_id = _new_id("art")
                self._insert_artifact_record(
                    connection,
                    artifact_id=artifact_id,
                    team_id=team,
                    job_id=job,
                    kind=normalized_kind,
                    media_type=normalized_media,
                    sha256=sha256,
                    size_bytes=size_bytes,
                    relative_path=relative_path,
                    spec_hash=job_row["spec_hash"],
                    worker_id=worker,
                    lease_id=lease,
                    fencing_epoch=epoch,
                    created_at=now_iso,
                )
                row = connection.execute(
                    "SELECT * FROM research_batch_artifacts "
                    "WHERE team_id=? AND job_id=? AND artifact_id=?",
                    (team, job, artifact_id),
                ).fetchone()
                return self._artifact_snapshot(row)

            result = self._execute_write(mutate)
        except BaseException:
            if temp_path is not None:
                self._remove_owned_file(temp_path, task_dir)
            if candidate_source is not None:
                self._remove_owned_file(candidate_source, task_dir)
            if created_destination and sha256:
                self._cleanup_orphan_object(sha256)
            raise
        if temp_path is not None:
            self._remove_owned_file(temp_path, task_dir)
        if candidate_source is not None:
            self._remove_owned_file(candidate_source, task_dir)
        return result

    def _content_relative(self, sha256: str) -> str:
        return f"sha256/{sha256[:2]}/{sha256}"

    def _content_path(self, sha256: str) -> Path:
        if not _SHA256_RE.fullmatch(sha256):
            raise ResearchBatchArtifactError("非法 SHA-256 对象键")
        return self.artifact_store_dir.resolve() / self._content_relative(sha256)

    def _assert_content_path(self, path: Path) -> None:
        root = self.artifact_store_dir.resolve()
        try:
            path.resolve().relative_to(root)
        except ValueError as error:
            raise ResearchBatchArtifactError("内容寻址路径逃逸") from error
        current = root
        relative = path.resolve().relative_to(root)
        for part in relative.parts:
            current = current / part
            if current.exists() and current.is_symlink():
                raise ResearchBatchArtifactError("内容寻址目录含符号链接")

    def _verify_content_path(self, path: Path) -> tuple[str, int]:
        if not path.exists() or path.is_symlink() or not path.is_file():
            raise ResearchBatchArtifactError("内容寻址对象缺失或不是普通文件")
        self._assert_content_path(path)
        return _sha256_file(path, max_bytes=self._max_artifact_bytes)

    def verify_content_object(
        self, sha256: str, *, expected_size: int | None = None
    ) -> dict[str, Any]:
        """核对内容寻址对象的实际 SHA-256 与大小，返回内容清单片段。"""
        key = _clean_identifier(sha256, "sha256", max_length=64).lower()
        if not _SHA256_RE.fullmatch(key):
            raise ResearchBatchArtifactError("sha256 必须是 64 位小写十六进制")
        path = self._content_path(key)
        actual_sha, actual_size = self._verify_content_path(path)
        if actual_sha != key:
            raise ResearchBatchArtifactError("内容寻址对象哈希校验失败")
        if expected_size is not None and actual_size != _clean_non_negative_int(
            expected_size, "expected_size"
        ):
            raise ResearchBatchArtifactError("内容寻址对象大小校验失败")
        return {
            "sha256": actual_sha,
            "sizeBytes": actual_size,
            "relativePath": self._content_relative(key),
        }

    def _cleanup_orphan_object(self, sha256: str) -> None:
        path = self._content_path(sha256)
        connection = self._connect()
        try:
            self._assert_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT 1 FROM research_batch_artifacts WHERE sha256=? LIMIT 1",
                (sha256,),
            ).fetchone()
            if (
                row is None
                and path.exists()
                and not path.is_symlink()
                and path.is_file()
            ):
                try:
                    actual_sha, _ = _sha256_file(path)
                    if actual_sha == sha256:
                        path.unlink()
                except (OSError, ResearchBatchArtifactError):
                    pass
            connection.execute("COMMIT")
        except Exception:  # noqa: BLE001 - 孤立对象清理必须吞掉回滚异常
            if connection.in_transaction:
                connection.execute("ROLLBACK")
        finally:
            connection.close()

    def _artifact_snapshot(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "teamId": row["team_id"],
            "jobId": row["job_id"],
            "artifactId": row["artifact_id"],
            "kind": row["kind"],
            "mediaType": row["media_type"],
            "sha256": row["sha256"],
            "sizeBytes": int(row["size_bytes"]),
            "relativePath": row["relative_path"],
            "specHash": row["spec_hash"],
            "workerId": row["worker_id"],
            "leaseId": row["lease_id"],
            "fencingEpoch": int(row["fencing_epoch"]),
            "createdAt": row["created_at"],
        }

    def get_artifact(
        self, *, team_id: str, job_id: str, artifact_id: str
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")
        artifact = _clean_identifier(artifact_id, "artifact_id")

        def read(connection: sqlite3.Connection) -> dict[str, Any]:
            row = connection.execute(
                "SELECT * FROM research_batch_artifacts "
                "WHERE team_id=? AND job_id=? AND artifact_id=?",
                (team, job, artifact),
            ).fetchone()
            if row is None:
                raise ResearchBatchNotFoundError("产物未登记或不属于当前作业")
            if row["relative_path"] != self._content_relative(row["sha256"]):
                raise ResearchBatchArtifactError("产物清单路径与内容哈希不一致")
            self.verify_content_object(
                row["sha256"], expected_size=int(row["size_bytes"])
            )
            return self._artifact_snapshot(row)

        return self._execute_read(read)

    def verify_artifact(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        """把调用方持有的产物 snapshot 与不可变清单及磁盘内容逐项核对。"""
        if not isinstance(snapshot, Mapping):
            raise ResearchBatchValidationError("snapshot 必须是产物快照对象")
        team = _clean_identifier(snapshot.get("teamId"), "snapshot.teamId")
        job = _clean_identifier(snapshot.get("jobId"), "snapshot.jobId")
        artifact = _clean_identifier(snapshot.get("artifactId"), "snapshot.artifactId")
        stored = self.get_artifact(team_id=team, job_id=job, artifact_id=artifact)
        for key in (
            "kind",
            "mediaType",
            "sha256",
            "sizeBytes",
            "relativePath",
            "specHash",
            "workerId",
            "leaseId",
            "fencingEpoch",
            "createdAt",
        ):
            if key not in snapshot:
                raise ResearchBatchValidationError(f"snapshot 缺少字段 {key}")
            if snapshot[key] != stored[key]:
                raise ResearchBatchArtifactError(
                    f"snapshot 的 {key} 与不可变清单不一致"
                )
        return stored

    def read_artifact(self, *, team_id: str, job_id: str, artifact_id: str) -> bytes:
        """读取已登记产物，并在返回前再次核对 SHA-256 与大小。"""
        snapshot = self.get_artifact(
            team_id=team_id, job_id=job_id, artifact_id=artifact_id
        )
        path = self._content_path(snapshot["sha256"])
        try:
            data = path.read_bytes()
        except OSError as error:
            raise ResearchBatchArtifactError(f"读取产物失败: {error}") from error
        if (
            hashlib.sha256(data).hexdigest() != snapshot["sha256"]
            or len(data) != snapshot["sizeBytes"]
        ):
            raise ResearchBatchArtifactError("读取产物时哈希或大小校验失败")
        return data

    def list_artifacts(self, *, team_id: str, job_id: str) -> list[dict[str, Any]]:
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")

        def read(connection: sqlite3.Connection) -> list[dict[str, Any]]:
            exists = connection.execute(
                "SELECT 1 FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job),
            ).fetchone()
            if exists is None:
                raise ResearchBatchNotFoundError("作业不存在或不属于当前团队")
            rows = connection.execute(
                "SELECT * FROM research_batch_artifacts WHERE team_id=? AND job_id=? "
                "ORDER BY kind ASC",
                (team, job),
            ).fetchall()
            return [self._artifact_snapshot(row) for row in rows]

        return self._execute_read(read)

    def get_artifact_manifest(self, *, team_id: str, job_id: str) -> dict[str, Any]:
        job = self.get_job(team_id=team_id, job_id=job_id)
        if job["status"] != "succeeded":
            raise ResearchBatchConflictError(
                "只有 succeeded 作业具有完整可验证产物清单", reason="job_not_succeeded"
            )
        artifacts = self.list_artifacts(team_id=team_id, job_id=job_id)
        for artifact in artifacts:
            self.verify_content_object(
                artifact["sha256"], expected_size=artifact["sizeBytes"]
            )
        manifest_hash = self._manifest_hash(artifacts)
        if job["artifactManifestHash"] != manifest_hash:
            raise ResearchBatchArtifactError("已登记产物清单哈希与作业完成记录不一致")
        return {
            "teamId": team_id,
            "jobId": job_id,
            "specHash": job["specHash"],
            "manifestHash": manifest_hash,
            "artifacts": artifacts,
        }

    @staticmethod
    def _manifest_hash(artifacts: list[dict[str, Any]]) -> str:
        canonical = [
            {
                "artifactId": item["artifactId"],
                "kind": item["kind"],
                "mediaType": item["mediaType"],
                "sha256": item["sha256"],
                "sizeBytes": item["sizeBytes"],
                "relativePath": item["relativePath"],
                "specHash": item["specHash"],
                "workerId": item["workerId"],
                "leaseId": item["leaseId"],
                "fencingEpoch": item["fencingEpoch"],
            }
            for item in sorted(artifacts, key=lambda value: value["kind"])
        ]
        return _sha256_text(_canonical_json(canonical))

    def complete_job(
        self,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
    ) -> dict[str, Any]:
        """仅由当前有效租约完成作业，且所有 required 预期产物已经登记并校验。"""
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")
        worker = _clean_identifier(worker_id, "worker_id")
        lease = _clean_identifier(lease_id, "lease_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> dict[str, Any]:
            self._require_active_lease(
                connection,
                team_id=team,
                job_id=job,
                worker_id=worker,
                lease_id=lease,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="complete_job",
            )
            row = connection.execute(
                "SELECT * FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job),
            ).fetchone()
            spec = json.loads(row["spec_json"])
            rows = connection.execute(
                "SELECT * FROM research_batch_artifacts WHERE team_id=? AND job_id=? "
                "ORDER BY kind ASC",
                (team, job),
            ).fetchall()
            artifacts = [self._artifact_snapshot(item) for item in rows]
            by_kind = {item["kind"]: item for item in artifacts}
            for expected in spec["expectedOutputs"]:
                if not expected.get("required", True):
                    continue
                artifact = by_kind.get(expected["kind"])
                if artifact is None:
                    raise ResearchBatchArtifactError(
                        f"缺少预期产物: {expected['kind']}"
                    )
                expected_media = expected.get("mediaType")
                if (
                    expected_media is not None
                    and artifact["mediaType"] != expected_media
                ):
                    raise ResearchBatchArtifactError(
                        f"产物类型不匹配: {expected['kind']}"
                    )
            for artifact in artifacts:
                self.verify_content_object(
                    artifact["sha256"], expected_size=artifact["sizeBytes"]
                )
            manifest_hash = self._manifest_hash(artifacts)
            new_revision = int(row["revision"]) + 1
            connection.execute(
                "UPDATE research_batch_leases SET ended_at_ms=?, end_reason='completed' "
                "WHERE team_id=? AND lease_id=? AND ended_at_ms IS NULL",
                (now_ms, team, lease),
            )
            update_cursor = connection.execute(
                "UPDATE research_batch_jobs SET status='succeeded', revision=?, "
                "artifact_manifest_hash=?, lease_id=NULL, lease_expires_at_ms=NULL, updated_at=? "
                "WHERE team_id=? AND job_id=? AND status='running' AND lease_id=? "
                "AND fencing_epoch=?",
                (new_revision, manifest_hash, now_iso, team, job, lease, epoch),
            )
            if update_cursor.rowcount != 1:
                raise ResearchBatchConflictError(
                    "完成作业时状态已变化", reason="completion_race"
                )
            self._append_history(
                connection,
                team_id=team,
                job_id=job,
                revision=new_revision,
                event="job_succeeded",
                status="succeeded",
                worker_id=worker,
                lease_id=lease,
                fencing_epoch=epoch,
                details={
                    "artifactManifestHash": manifest_hash,
                    "artifactCount": len(artifacts),
                },
                occurred_at=now_iso,
            )
            updated = connection.execute(
                "SELECT * FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job),
            ).fetchone()
            return self._job_snapshot(updated)

        return self._execute_write(mutate)

    def fail_job(
        self,
        *,
        team_id: str,
        job_id: str,
        worker_id: str,
        lease_id: str,
        fencing_epoch: int,
        failure_code: str,
        failure_reason: str,
    ) -> dict[str, Any]:
        """由当前有效租约将作业置为不可逆 failed 终态。"""
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")
        worker = _clean_identifier(worker_id, "worker_id")
        lease = _clean_identifier(lease_id, "lease_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        code = _clean_identifier(failure_code, "failure_code", max_length=128)
        reason = _clean_text(failure_reason, "failure_reason", max_length=4000)

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> dict[str, Any]:
            self._require_active_lease(
                connection,
                team_id=team,
                job_id=job,
                worker_id=worker,
                lease_id=lease,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="fail_job",
            )
            row = connection.execute(
                "SELECT * FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job),
            ).fetchone()
            new_revision = int(row["revision"]) + 1
            connection.execute(
                "UPDATE research_batch_leases SET ended_at_ms=?, end_reason='failed' "
                "WHERE team_id=? AND lease_id=? AND ended_at_ms IS NULL",
                (now_ms, team, lease),
            )
            update_cursor = connection.execute(
                "UPDATE research_batch_jobs SET status='failed', revision=?, failure_code=?, "
                "failure_reason=?, lease_id=NULL, lease_expires_at_ms=NULL, updated_at=? "
                "WHERE team_id=? AND job_id=? AND status='running' AND lease_id=? "
                "AND fencing_epoch=?",
                (new_revision, code, reason, now_iso, team, job, lease, epoch),
            )
            if update_cursor.rowcount != 1:
                raise ResearchBatchConflictError(
                    "失败作业时状态已变化", reason="failure_race"
                )
            self._append_history(
                connection,
                team_id=team,
                job_id=job,
                revision=new_revision,
                event="job_failed",
                status="failed",
                worker_id=worker,
                lease_id=lease,
                fencing_epoch=epoch,
                details={
                    "failureCode": code,
                    "failureReason": reason,
                },
                occurred_at=now_iso,
            )
            updated = connection.execute(
                "SELECT * FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job),
            ).fetchone()
            return self._job_snapshot(updated)

        return self._execute_write(mutate)

    def get_lease(self, *, team_id: str, job_id: str, lease_id: str) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")
        lease = _clean_identifier(lease_id, "lease_id", max_length=256)

        def read(connection: sqlite3.Connection) -> dict[str, Any]:
            row = connection.execute(
                "SELECT * FROM research_batch_leases WHERE team_id=? AND job_id=? AND lease_id=?",
                (team, job, lease),
            ).fetchone()
            if row is None:
                raise ResearchBatchNotFoundError("租约不存在或不属于当前团队")
            return self._lease_snapshot(row)

        return self._execute_read(read)

    @staticmethod
    def _lease_snapshot(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "teamId": row["team_id"],
            "jobId": row["job_id"],
            "leaseId": row["lease_id"],
            "workerId": row["worker_id"],
            "fencingEpoch": int(row["fencing_epoch"]),
            "claimedAt": _format_time(int(row["claimed_at_ms"])),
            "claimedAtMs": int(row["claimed_at_ms"]),
            "expiresAt": _format_time(int(row["expires_at_ms"])),
            "expiresAtMs": int(row["expires_at_ms"]),
            "lastHeartbeatAt": _format_time(int(row["last_heartbeat_at_ms"])),
            "lastHeartbeatAtMs": int(row["last_heartbeat_at_ms"]),
            "endedAt": (
                _format_time(int(row["ended_at_ms"]))
                if row["ended_at_ms"] is not None
                else None
            ),
            "endedAtMs": row["ended_at_ms"],
            "endReason": row["end_reason"],
        }

    def list_leases(self, *, team_id: str, job_id: str) -> list[dict[str, Any]]:
        """按 fencing epoch 返回作业的完整租约/尝试历史。"""
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")

        def read(connection: sqlite3.Connection) -> list[dict[str, Any]]:
            exists = connection.execute(
                "SELECT 1 FROM research_batch_jobs WHERE team_id=? AND job_id=?",
                (team, job),
            ).fetchone()
            if exists is None:
                raise ResearchBatchNotFoundError("作业不存在或不属于当前团队")
            rows = connection.execute(
                "SELECT * FROM research_batch_leases WHERE team_id=? AND job_id=? "
                "ORDER BY fencing_epoch ASC",
                (team, job),
            ).fetchall()
            return [self._lease_snapshot(row) for row in rows]

        return self._execute_read(read)

    # ------------------------------------------------------------------
    # R1 公共 API 显式同步（跨库非事务，失败状态落库供重放）
    # ------------------------------------------------------------------

    def reconcile_job_ledger(self, *, team_id: str, job_id: str) -> dict[str, Any]:
        """显式调用 R1 公共 API 同步开始/提交状态；不声称跨库原子。

        该命令不会在 claim/complete 内自动执行；R1 调用失败只记录在本服务的
        ``ledgerSync`` 字段，调用方可在之后幂等重放。
        """
        if self._ledger is None:
            raise ResearchBatchValidationError("未注入 ledger，无法执行 R1 同步")
        team = _clean_identifier(team_id, "team_id")
        job = _clean_identifier(job_id, "job_id")
        snapshot = self.get_job(team_id=team, job_id=job)
        if (
            snapshot["status"] in {"running", "succeeded"}
            and snapshot["attemptCount"] > 0
        ):
            snapshot = self._sync_job_ledger_start(
                team_id=team, job_id=job, job=snapshot
            )
        if snapshot["status"] == "succeeded":
            snapshot = self._sync_job_ledger_submit(
                team_id=team, job_id=job, job=snapshot
            )
        return snapshot

    def _update_ledger_sync(
        self,
        *,
        team_id: str,
        job_id: str,
        phase: str,
        status: str,
        event_id: str | None,
        error: str | None,
    ) -> None:
        column = "ledger_start" if phase == "start" else "ledger_submit"

        def mutate(connection: sqlite3.Connection, _now_ms: int, now_iso: str) -> None:
            connection.execute(
                f"UPDATE research_batch_jobs SET {column}_status=?, {column}_event_id=COALESCE(?, {column}_event_id), "
                f"{column}_error=?, updated_at=? WHERE team_id=? AND job_id=?",
                (status, event_id, error, now_iso, team_id, job_id),
            )

        self._execute_write(mutate)

    def _sync_job_ledger_start(
        self, *, team_id: str, job_id: str, job: dict[str, Any]
    ) -> dict[str, Any]:
        if job["ledgerSync"]["start"]["status"] == "synced":
            return job
        try:
            experiment = self._ledger.get_experiment(
                team_id=team_id, experiment_id=job["experimentId"]
            )
            status = experiment.get("status")
            if status == "approved":
                actor = Actor(job["createdBy"], Role.EXECUTOR)
                result = self._ledger.start_experiment(
                    team_id=team_id,
                    experiment_id=job["experimentId"],
                    actor=actor,
                    idempotency_key=f"r3-job-start:{job_id}",
                    expected_revision=int(job["experimentRevision"]),
                )
                event_id = str(result["eventId"])
            elif status in {
                "running",
                "awaiting_review",
                "reviewed",
                "accepted",
                "rejected",
            }:
                events = self._ledger.list_events(
                    team_id=team_id,
                    aggregate_type="experiment",
                    aggregate_id=job["experimentId"],
                    limit=500,
                )
                event_id = self._find_event_id(events, "experiment.started")
                if event_id is None:
                    raise ResearchBatchConflictError(
                        "R1 实验缺少 started 事件", reason="ledger_event"
                    )
            else:
                raise ResearchBatchConflictError(
                    f"R1 实验状态 {status!r} 不能开始执行", reason="ledger_status"
                )
            self._update_ledger_sync(
                team_id=team_id,
                job_id=job_id,
                phase="start",
                status="synced",
                event_id=event_id,
                error=None,
            )
        except Exception as error:  # noqa: BLE001 - 跨库同步状态必须落库供重试
            self._update_ledger_sync(
                team_id=team_id,
                job_id=job_id,
                phase="start",
                status="failed",
                event_id=None,
                error=f"{type(error).__name__}: {error}"[:2000],
            )
        return self.get_job(team_id=team_id, job_id=job_id)

    def _sync_job_ledger_submit(
        self, *, team_id: str, job_id: str, job: dict[str, Any]
    ) -> dict[str, Any]:
        if job["ledgerSync"]["submit"]["status"] == "synced":
            return job
        if job["ledgerSync"]["start"]["status"] != "synced":
            job = self._sync_job_ledger_start(team_id=team_id, job_id=job_id, job=job)
        try:
            experiment = self._ledger.get_experiment(
                team_id=team_id, experiment_id=job["experimentId"]
            )
            if experiment.get("status") == "approved":
                job = self._sync_job_ledger_start(
                    team_id=team_id, job_id=job_id, job=job
                )
                experiment = self._ledger.get_experiment(
                    team_id=team_id, experiment_id=job["experimentId"]
                )
            status = experiment.get("status")
            if status == "running":
                actor = Actor(job["createdBy"], Role.EXECUTOR)
                result = self._ledger.submit_experiment_for_review(
                    team_id=team_id,
                    experiment_id=job["experimentId"],
                    actor=actor,
                    idempotency_key=f"r3-job-submit:{job_id}",
                    expected_revision=int(experiment["revision"]),
                )
                event_id = str(result["eventId"])
            elif status in {"awaiting_review", "reviewed", "accepted", "rejected"}:
                events = self._ledger.list_events(
                    team_id=team_id,
                    aggregate_type="experiment",
                    aggregate_id=job["experimentId"],
                    limit=500,
                )
                event_id = self._find_event_id(
                    events, "experiment.submitted_for_review"
                )
                if event_id is None:
                    raise ResearchBatchConflictError(
                        "R1 实验缺少提交评审事件", reason="ledger_event"
                    )
            else:
                raise ResearchBatchConflictError(
                    f"R1 实验状态 {status!r} 不能提交评审", reason="ledger_status"
                )
            self._update_ledger_sync(
                team_id=team_id,
                job_id=job_id,
                phase="submit",
                status="synced",
                event_id=event_id,
                error=None,
            )
        except Exception as error:  # noqa: BLE001
            self._update_ledger_sync(
                team_id=team_id,
                job_id=job_id,
                phase="submit",
                status="failed",
                event_id=None,
                error=f"{type(error).__name__}: {error}"[:2000],
            )
        return self.get_job(team_id=team_id, job_id=job_id)

    @staticmethod
    def _find_event_id(events: list[dict[str, Any]], event_type: str) -> str | None:
        for event in reversed(events):
            if event.get("eventType") == event_type:
                return str(event["eventId"])
        return None
