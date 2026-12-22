"""R3 模型注册表、独立评测与候选晋级服务。

该模块只依赖 Python 标准库，以及按需注入的 R1 科研账本公共 API。它维护不可变
模型版本、独立评测报告与评审、负责人决定，并在单个 SQLite ``BEGIN IMMEDIATE``
事务内完成有效版本指针切换。它不管理批处理租约，也不读取任何批处理内部表。

关键不变量：

* 模型版本元数据和产物清单只追加不可改；状态迁移单独追加历史，当前状态表只由
  服务命令更新。
* 候选与独立评测报告引用的文件必须位于 ``artifact_store_dir`` 内，大小与 SHA-256
  在落库和晋级时均真实复核。
* 独立评测身份和独立评审身份按稳定 ``actor_id`` 隔离：评测者不得是候选创建者或
  训练执行者；评审者不得是创建者、训练执行者、评测者或报告提交者。这是身份与会话
  隔离，服务不声称能验证底层由不同模型提供。
* 晋级必须同时具备有效通过评审、科研负责人批准决定、哈希实核，并匹配调用方给出的
  ``expected_active_version_id``。并发晋级或回退只允许一个事务成功。
* 审计事件、状态历史、业务记录与幂等结果在同一个本地事务中提交。若注入 R1 账本，
  只通过 ``get_experiment`` 公共读取接口核对已批准实验；两个数据库之间不存在跨库事务。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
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
RULE_VERSION = "research-registry.rules.v1"
MAX_EVENT_PAGE_SIZE = 500
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ROLE_VALUES = frozenset(role.value for role in Role)
_VERSION_STATUSES = frozenset(
    {"candidate", "qualified", "active", "superseded", "rejected"}
)
_REVIEW_VERDICTS = frozenset({"passed", "rejected"})
_DECISIONS = frozenset({"approved", "rejected"})
_APPROVED_EXPERIMENT_STATUSES = frozenset(
    {"approved", "running", "awaiting_review", "reviewed", "accepted"}
)


@dataclass(frozen=True, slots=True)
class RegistryContext:
    """一次写命令的已归一化执行上下文。"""

    team_id: str
    actor: Actor
    idempotency_key: str
    request_digest: str
    occurred_at: str


class ResearchRegistryError(Exception):
    """模型注册表异常基类。"""


class ResearchRegistryValidationError(ResearchRegistryError):
    """输入不符合注册表契约。"""


class ResearchRegistryNotFoundError(ResearchRegistryError):
    """对象不存在或不属于当前团队。"""


class ResearchRegistrySchemaError(ResearchRegistryError):
    """数据库模式版本或表结构不受支持。"""


class ResearchRegistryArtifactError(ResearchRegistryValidationError):
    """产物缺失、路径越界、大小或哈希不匹配。"""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class ResearchRegistryCompatibilityError(ResearchRegistryValidationError):
    """候选与父版本的关键兼容元数据不一致。"""

    def __init__(self, message: str, *, mismatched_fields: tuple[str, ...]) -> None:
        super().__init__(message)
        self.mismatched_fields = mismatched_fields


class ResearchRegistryPermissionError(ResearchRegistryError):
    """角色越权，或违反独立身份约束。"""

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


class ResearchRegistryConflictError(ResearchRegistryError):
    """对象重复、幂等冲突或当前状态冲突。"""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class ResearchRegistryIdempotencyConflictError(ResearchRegistryConflictError):
    """相同幂等键被用于不同请求内容或命令。"""

    def __init__(
        self,
        message: str,
        *,
        team_id: str,
        actor_id: str,
        idempotency_key: str,
    ) -> None:
        super().__init__(message, reason="idempotency_conflict")
        self.team_id = team_id
        self.actor_id = actor_id
        self.idempotency_key = idempotency_key


class ResearchRegistryRevisionConflictError(ResearchRegistryConflictError):
    """版本状态修订号或模型有效指针与调用方预期不一致。"""

    def __init__(
        self,
        message: str,
        *,
        expected_revision: int,
        current_revision: int,
    ) -> None:
        super().__init__(message, reason="revision_conflict")
        self.expected_revision = expected_revision
        self.current_revision = current_revision


class ResearchRegistryActiveVersionConflictError(ResearchRegistryConflictError):
    """模型当前有效版本指针已变化。"""

    def __init__(
        self,
        message: str,
        *,
        expected_active_version_id: str | None,
        current_active_version_id: str | None,
    ) -> None:
        super().__init__(message, reason="active_version_conflict")
        self.expected_active_version_id = expected_active_version_id
        self.current_active_version_id = current_active_version_id


class ResearchRegistryIllegalTransitionError(ResearchRegistryError):
    """当前版本状态或证据链不允许该命令。"""

    def __init__(
        self,
        message: str,
        *,
        version_id: str,
        current_status: str,
        command: str,
        reason: str = "illegal_transition",
    ) -> None:
        super().__init__(message)
        self.version_id = version_id
        self.current_status = current_status
        self.command = command
        self.reason = reason


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _clean_identifier(value: Any, field: str, *, max_length: int = 128) -> str:
    if not isinstance(value, str):
        raise ResearchRegistryValidationError(f"{field} 必须是字符串")
    cleaned = value.strip()
    if not cleaned:
        raise ResearchRegistryValidationError(f"{field} 不能为空")
    if len(cleaned) > max_length:
        raise ResearchRegistryValidationError(f"{field} 超过长度上限 {max_length}")
    return cleaned


def _clean_optional_identifier(value: Any, field: str) -> str | None:
    if value is None:
        return None
    return _clean_identifier(value, field)


def _clean_text(value: Any, field: str, *, max_length: int = 4000) -> str:
    if not isinstance(value, str):
        raise ResearchRegistryValidationError(f"{field} 必须是字符串")
    cleaned = value.strip()
    if not cleaned:
        raise ResearchRegistryValidationError(f"{field} 不能为空")
    if len(cleaned) > max_length:
        raise ResearchRegistryValidationError(f"{field} 超过长度上限 {max_length}")
    return cleaned


def _clean_optional_text(value: Any, field: str, *, max_length: int = 4000) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ResearchRegistryValidationError(f"{field} 必须是字符串")
    cleaned = value.strip()
    if len(cleaned) > max_length:
        raise ResearchRegistryValidationError(f"{field} 超过长度上限 {max_length}")
    return cleaned


def _clean_non_negative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ResearchRegistryValidationError(f"{field} 必须是非负整数")
    return value


def _clean_positive_int(value: Any, field: str) -> int:
    normalized = _clean_non_negative_int(value, field)
    if normalized < 1:
        raise ResearchRegistryValidationError(f"{field} 必须是正整数")
    return normalized


def _clean_limit(value: Any, *, maximum: int) -> int:
    limit = _clean_positive_int(value, "limit")
    if limit > maximum:
        raise ResearchRegistryValidationError(f"limit 必须在 1 到 {maximum} 之间")
    return limit


def _normalize_role(value: Any, field: str = "role") -> str:
    raw = value.value if isinstance(value, Role) else value
    if not isinstance(raw, str):
        raise ResearchRegistryValidationError(f"{field} 必须是字符串或 Role")
    role = raw.strip()
    if role not in _ROLE_VALUES:
        raise ResearchRegistryValidationError(f"未知角色: {role!r}")
    return role


def _normalize_actor(actor: Any) -> Actor:
    if not isinstance(actor, Actor):
        raise ResearchRegistryValidationError("actor 必须是 R1 Actor")
    return Actor(
        actor_id=_clean_identifier(actor.actor_id, "actor.actor_id"),
        role=_normalize_role(actor.role, "actor.role"),
    )


def _canonicalize(value: Any, *, path: str = "value") -> Any:
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ResearchRegistryValidationError(f"{path} 不能包含 NaN 或 Infinity")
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
                raise ResearchRegistryValidationError(
                    f"{path} 含有非字符串对象键: {type(key).__name__}"
                )
            normalized[str(key)] = _canonicalize(item, path=f"{path}.{key}")
        return {key: normalized[key] for key in sorted(normalized)}
    raise ResearchRegistryValidationError(
        f"{path} 含不支持的值类型: {type(value).__name__}"
    )


def _canonical_json(value: Any) -> str:
    normalized = _canonicalize(value)
    return json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _canonical_digest(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _normalize_sha256(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ResearchRegistryValidationError(f"{field} 必须是 64 位 SHA-256")
    normalized = value.strip().lower()
    if not _SHA256_RE.fullmatch(normalized):
        raise ResearchRegistryValidationError(f"{field} 必须是 64 位 SHA-256")
    return normalized


def _normalize_metadata(value: Any, field: str) -> tuple[Any, str]:
    normalized = _canonicalize(value, path=field)
    if normalized is None or normalized in ("", {}, []):
        raise ResearchRegistryValidationError(f"{field} 不能为空")
    return normalized, _canonical_digest(normalized)


def _request_digest(
    *,
    command: str,
    team_id: str,
    actor: Actor,
    fields: Mapping[str, Any],
) -> str:
    return _canonical_digest(
        {
            "command": command,
            "teamId": team_id,
            "actorId": actor.actor_id,
            "actorRole": actor.role,
            "fields": dict(fields),
        }
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE models (
        team_id TEXT NOT NULL CHECK(length(team_id) > 0),
        model_id TEXT NOT NULL CHECK(length(model_id) > 0),
        name TEXT NOT NULL CHECK(length(name) > 0),
        description TEXT NOT NULL DEFAULT '',
        active_version_id TEXT,
        revision INTEGER NOT NULL CHECK(revision >= 1),
        created_by TEXT NOT NULL CHECK(length(created_by) > 0),
        created_role TEXT NOT NULL CHECK(length(created_role) > 0),
        created_at TEXT NOT NULL CHECK(length(created_at) > 0),
        updated_at TEXT NOT NULL CHECK(length(updated_at) > 0),
        PRIMARY KEY(team_id, model_id)
    ) STRICT
    """,
    """
    CREATE TABLE model_versions (
        team_id TEXT NOT NULL CHECK(length(team_id) > 0),
        version_id TEXT NOT NULL CHECK(length(version_id) > 0),
        model_id TEXT NOT NULL CHECK(length(model_id) > 0),
        parent_version_id TEXT,
        training_job_id TEXT NOT NULL CHECK(length(training_job_id) > 0),
        job_spec_sha256 TEXT NOT NULL CHECK(length(job_spec_sha256) = 64),
        artifact_manifest_json TEXT NOT NULL,
        artifact_manifest_sha256 TEXT NOT NULL CHECK(length(artifact_manifest_sha256) = 64),
        architecture_json TEXT NOT NULL,
        architecture_sha256 TEXT NOT NULL CHECK(length(architecture_sha256) = 64),
        environment_json TEXT NOT NULL,
        environment_sha256 TEXT NOT NULL CHECK(length(environment_sha256) = 64),
        tokenizer_json TEXT NOT NULL,
        tokenizer_sha256 TEXT NOT NULL CHECK(length(tokenizer_sha256) = 64),
        state_shape_json TEXT NOT NULL,
        state_shape_sha256 TEXT NOT NULL CHECK(length(state_shape_sha256) = 64),
        training_executor_id TEXT NOT NULL CHECK(length(training_executor_id) > 0),
        training_executor_role TEXT NOT NULL CHECK(length(training_executor_role) > 0),
        created_by TEXT NOT NULL CHECK(length(created_by) > 0),
        created_role TEXT NOT NULL CHECK(length(created_role) > 0),
        created_at TEXT NOT NULL CHECK(length(created_at) > 0),
        ledger_binding_json TEXT NOT NULL DEFAULT '{}',
        PRIMARY KEY(team_id, version_id),
        UNIQUE(team_id, model_id, version_id),
        FOREIGN KEY(team_id, model_id)
            REFERENCES models(team_id, model_id)
            ON DELETE RESTRICT ON UPDATE RESTRICT,
        FOREIGN KEY(team_id, model_id, parent_version_id)
            REFERENCES model_versions(team_id, model_id, version_id)
            ON DELETE RESTRICT ON UPDATE RESTRICT
    ) STRICT
    """,
    """
    CREATE TABLE model_version_states (
        team_id TEXT NOT NULL,
        version_id TEXT NOT NULL,
        model_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK(
            status IN ('candidate', 'qualified', 'active', 'superseded', 'rejected')
        ),
        revision INTEGER NOT NULL CHECK(revision >= 1),
        updated_at TEXT NOT NULL,
        PRIMARY KEY(team_id, version_id),
        FOREIGN KEY(team_id, model_id, version_id)
            REFERENCES model_versions(team_id, model_id, version_id)
            ON DELETE RESTRICT ON UPDATE RESTRICT
    ) STRICT
    """,
    """
    CREATE TABLE version_state_history (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        team_id TEXT NOT NULL,
        version_id TEXT NOT NULL,
        model_id TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK(revision >= 1),
        status TEXT NOT NULL CHECK(
            status IN ('candidate', 'qualified', 'active', 'superseded', 'rejected')
        ),
        actor_id TEXT NOT NULL,
        actor_role TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        event_id TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        UNIQUE(team_id, version_id, revision),
        FOREIGN KEY(team_id, model_id, version_id)
            REFERENCES model_versions(team_id, model_id, version_id)
            ON DELETE RESTRICT ON UPDATE RESTRICT
    ) STRICT
    """,
    """
    CREATE TABLE evaluation_reports (
        report_id TEXT PRIMARY KEY,
        team_id TEXT NOT NULL,
        version_id TEXT NOT NULL,
        model_id TEXT NOT NULL,
        training_job_id TEXT NOT NULL,
        job_spec_sha256 TEXT NOT NULL CHECK(length(job_spec_sha256) = 64),
        evaluation_job_id TEXT NOT NULL,
        evaluator_id TEXT NOT NULL,
        evaluator_session_id TEXT NOT NULL,
        config_sha256 TEXT NOT NULL CHECK(length(config_sha256) = 64),
        dataset_sha256 TEXT NOT NULL CHECK(length(dataset_sha256) = 64),
        report_artifact_manifest_json TEXT NOT NULL,
        report_artifact_manifest_sha256 TEXT NOT NULL CHECK(
            length(report_artifact_manifest_sha256) = 64
        ),
        summary TEXT NOT NULL DEFAULT '',
        submitted_by TEXT NOT NULL,
        submitted_role TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(team_id, evaluation_job_id),
        UNIQUE(team_id, version_id, evaluator_id, evaluator_session_id),
        FOREIGN KEY(team_id, model_id, version_id)
            REFERENCES model_versions(team_id, model_id, version_id)
            ON DELETE RESTRICT ON UPDATE RESTRICT
    ) STRICT
    """,
    """
    CREATE TABLE independence_reviews (
        review_id TEXT PRIMARY KEY,
        team_id TEXT NOT NULL,
        version_id TEXT NOT NULL,
        model_id TEXT NOT NULL,
        evaluation_report_id TEXT NOT NULL,
        reviewer_id TEXT NOT NULL,
        reviewer_role TEXT NOT NULL,
        verdict TEXT NOT NULL CHECK(verdict IN ('passed', 'rejected')),
        evidence_manifest_json TEXT NOT NULL,
        evidence_manifest_sha256 TEXT NOT NULL CHECK(
            length(evidence_manifest_sha256) = 64
        ),
        summary TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        UNIQUE(team_id, evaluation_report_id),
        UNIQUE(team_id, version_id, reviewer_id),
        FOREIGN KEY(evaluation_report_id) REFERENCES evaluation_reports(report_id)
            ON DELETE RESTRICT ON UPDATE RESTRICT,
        FOREIGN KEY(team_id, model_id, version_id)
            REFERENCES model_versions(team_id, model_id, version_id)
            ON DELETE RESTRICT ON UPDATE RESTRICT
    ) STRICT
    """,
    """
    CREATE TABLE promotion_decisions (
        decision_id TEXT PRIMARY KEY,
        team_id TEXT NOT NULL,
        version_id TEXT NOT NULL,
        model_id TEXT NOT NULL,
        review_id TEXT NOT NULL,
        decision TEXT NOT NULL CHECK(decision IN ('approved', 'rejected')),
        decided_by TEXT NOT NULL,
        decided_role TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        evidence_manifest_json TEXT NOT NULL,
        evidence_manifest_sha256 TEXT NOT NULL CHECK(
            length(evidence_manifest_sha256) = 64
        ),
        created_at TEXT NOT NULL,
        UNIQUE(team_id, version_id),
        FOREIGN KEY(review_id) REFERENCES independence_reviews(review_id)
            ON DELETE RESTRICT ON UPDATE RESTRICT,
        FOREIGN KEY(team_id, model_id, version_id)
            REFERENCES model_versions(team_id, model_id, version_id)
            ON DELETE RESTRICT ON UPDATE RESTRICT
    ) STRICT
    """,
    """
    CREATE TABLE idempotency_records (
        team_id TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        idempotency_key TEXT NOT NULL,
        command_type TEXT NOT NULL,
        request_digest TEXT NOT NULL CHECK(length(request_digest) = 64),
        response_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY(team_id, actor_id, idempotency_key)
    ) STRICT
    """,
    """
    CREATE TABLE registry_events (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL UNIQUE,
        team_id TEXT NOT NULL,
        aggregate_type TEXT NOT NULL,
        aggregate_id TEXT NOT NULL,
        event_type TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        actor_role TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        rule_version TEXT NOT NULL,
        request_digest TEXT NOT NULL CHECK(length(request_digest) = 64),
        payload_json TEXT NOT NULL
    ) STRICT
    """,
    """
    CREATE INDEX idx_model_versions_model
        ON model_versions(team_id, model_id, created_at)
    """,
    """
    CREATE INDEX idx_version_state_history_version
        ON version_state_history(team_id, version_id, revision)
    """,
    """
    CREATE INDEX idx_evaluation_reports_version
        ON evaluation_reports(team_id, version_id, created_at)
    """,
    """
    CREATE INDEX idx_independence_reviews_version
        ON independence_reviews(team_id, version_id, created_at)
    """,
    """
    CREATE INDEX idx_registry_events_team_sequence
        ON registry_events(team_id, sequence)
    """,
    """
    CREATE INDEX idx_registry_events_aggregate
        ON registry_events(team_id, aggregate_type, aggregate_id, sequence)
    """,
    """
    CREATE TRIGGER trg_model_versions_no_update
    BEFORE UPDATE ON model_versions
    BEGIN
        SELECT RAISE(ABORT, 'model_versions_are_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_model_versions_no_delete
    BEFORE DELETE ON model_versions
    BEGIN
        SELECT RAISE(ABORT, 'model_versions_are_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_version_state_history_no_update
    BEFORE UPDATE ON version_state_history
    BEGIN
        SELECT RAISE(ABORT, 'version_state_history_is_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_version_state_history_no_delete
    BEFORE DELETE ON version_state_history
    BEGIN
        SELECT RAISE(ABORT, 'version_state_history_is_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_evaluation_reports_no_update
    BEFORE UPDATE ON evaluation_reports
    BEGIN
        SELECT RAISE(ABORT, 'evaluation_reports_are_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_evaluation_reports_no_delete
    BEFORE DELETE ON evaluation_reports
    BEGIN
        SELECT RAISE(ABORT, 'evaluation_reports_are_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_independence_reviews_no_update
    BEFORE UPDATE ON independence_reviews
    BEGIN
        SELECT RAISE(ABORT, 'independence_reviews_are_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_independence_reviews_no_delete
    BEFORE DELETE ON independence_reviews
    BEGIN
        SELECT RAISE(ABORT, 'independence_reviews_are_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_promotion_decisions_no_update
    BEFORE UPDATE ON promotion_decisions
    BEGIN
        SELECT RAISE(ABORT, 'promotion_decisions_are_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_promotion_decisions_no_delete
    BEFORE DELETE ON promotion_decisions
    BEGIN
        SELECT RAISE(ABORT, 'promotion_decisions_are_immutable');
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
    """
    CREATE TRIGGER trg_registry_events_no_update
    BEFORE UPDATE ON registry_events
    BEGIN
        SELECT RAISE(ABORT, 'registry_events_are_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_registry_events_no_delete
    BEFORE DELETE ON registry_events
    BEGIN
        SELECT RAISE(ABORT, 'registry_events_are_immutable');
    END
    """,
)

_REQUIRED_TABLES = frozenset(
    {
        "models",
        "model_versions",
        "model_version_states",
        "version_state_history",
        "evaluation_reports",
        "independence_reviews",
        "promotion_decisions",
        "idempotency_records",
        "registry_events",
    }
)


def _model_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "teamId": row["team_id"],
        "modelId": row["model_id"],
        "name": row["name"],
        "description": row["description"],
        "activeVersionId": row["active_version_id"],
        "revision": row["revision"],
        "createdBy": row["created_by"],
        "createdRole": row["created_role"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _version_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    ledger_binding = json.loads(row["ledger_binding_json"])
    return {
        "teamId": row["team_id"],
        "versionId": row["version_id"],
        "modelId": row["model_id"],
        "parentVersionId": row["parent_version_id"],
        "status": row["state_status"],
        "revision": row["state_revision"],
        "trainingJobId": row["training_job_id"],
        "jobSpecSha256": row["job_spec_sha256"],
        "artifactManifest": json.loads(row["artifact_manifest_json"]),
        "artifactManifestSha256": row["artifact_manifest_sha256"],
        "architecture": json.loads(row["architecture_json"]),
        "architectureSha256": row["architecture_sha256"],
        "environment": json.loads(row["environment_json"]),
        "environmentSha256": row["environment_sha256"],
        "tokenizer": json.loads(row["tokenizer_json"]),
        "tokenizerSha256": row["tokenizer_sha256"],
        "stateShape": json.loads(row["state_shape_json"]),
        "stateShapeSha256": row["state_shape_sha256"],
        "trainingExecutorId": row["training_executor_id"],
        "trainingExecutorRole": row["training_executor_role"],
        "createdBy": row["created_by"],
        "createdRole": row["created_role"],
        "createdAt": row["created_at"],
        "ledgerBinding": ledger_binding or None,
    }


def _report_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "reportId": row["report_id"],
        "teamId": row["team_id"],
        "versionId": row["version_id"],
        "modelId": row["model_id"],
        "trainingJobId": row["training_job_id"],
        "jobSpecSha256": row["job_spec_sha256"],
        "evaluationJobId": row["evaluation_job_id"],
        "evaluatorId": row["evaluator_id"],
        "evaluatorSessionId": row["evaluator_session_id"],
        "configSha256": row["config_sha256"],
        "datasetSha256": row["dataset_sha256"],
        "reportArtifacts": json.loads(row["report_artifact_manifest_json"]),
        "reportArtifactManifestSha256": row["report_artifact_manifest_sha256"],
        "summary": row["summary"],
        "submittedBy": row["submitted_by"],
        "submittedRole": row["submitted_role"],
        "createdAt": row["created_at"],
    }


def _review_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "reviewId": row["review_id"],
        "teamId": row["team_id"],
        "versionId": row["version_id"],
        "modelId": row["model_id"],
        "evaluationReportId": row["evaluation_report_id"],
        "reviewerId": row["reviewer_id"],
        "reviewerRole": row["reviewer_role"],
        "verdict": row["verdict"],
        "evidenceArtifacts": json.loads(row["evidence_manifest_json"]),
        "evidenceManifestSha256": row["evidence_manifest_sha256"],
        "summary": row["summary"],
        "createdAt": row["created_at"],
    }


def _decision_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "decisionId": row["decision_id"],
        "teamId": row["team_id"],
        "versionId": row["version_id"],
        "modelId": row["model_id"],
        "reviewId": row["review_id"],
        "decision": row["decision"],
        "decidedBy": row["decided_by"],
        "decidedRole": row["decided_role"],
        "reason": row["reason"],
        "evidenceArtifacts": json.loads(row["evidence_manifest_json"]),
        "evidenceManifestSha256": row["evidence_manifest_sha256"],
        "createdAt": row["created_at"],
    }


def _event_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "sequence": row["sequence"],
        "eventId": row["event_id"],
        "teamId": row["team_id"],
        "aggregateType": row["aggregate_type"],
        "aggregateId": row["aggregate_id"],
        "eventType": row["event_type"],
        "actorId": row["actor_id"],
        "actorRole": row["actor_role"],
        "occurredAt": row["occurred_at"],
        "ruleVersion": row["rule_version"],
        "requestDigest": row["request_digest"],
        "payload": json.loads(row["payload_json"]),
    }


class ResearchRegistryService:
    """模型版本、独立评测、独立评审与有效版本指针的本地事务服务。

    构造时可注入 R1 ``ResearchLedgerService``。服务只调用其公共
    ``get_experiment`` 方法核对已批准实验，不会访问 R1 私有表。
    """

    def __init__(
        self,
        database_path: str | Path,
        *,
        artifact_store_dir: str | Path,
        clock: Callable[[], datetime] | None = None,
        ledger: Any | None = None,
        busy_timeout_ms: int = 10_000,
    ) -> None:
        if isinstance(database_path, str) and database_path.strip() == ":memory:":
            raise ResearchRegistryValidationError(
                "模型注册表必须使用文件数据库，不能使用 :memory:"
            )
        self.database_path = Path(database_path)
        if not str(self.database_path).strip():
            raise ResearchRegistryValidationError("database_path 不能为空")
        if not str(artifact_store_dir).strip():
            raise ResearchRegistryValidationError("artifact_store_dir 不能为空")
        timeout = _clean_non_negative_int(busy_timeout_ms, "busy_timeout_ms")
        if timeout < 1:
            raise ResearchRegistryValidationError("busy_timeout_ms 必须大于 0")
        self._busy_timeout_ms = timeout
        self._clock = clock or (lambda: datetime.now(UTC))
        self._ledger = ledger
        self._artifact_store_dir = Path(artifact_store_dir).resolve()
        self._artifact_store_dir.mkdir(parents=True, exist_ok=True)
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
                raise ResearchRegistrySchemaError(
                    f"模型注册表需要 WAL 模式，当前 journal_mode={mode or 'unknown'}"
                )
            connection.execute("BEGIN IMMEDIATE")
            try:
                version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                if version > SCHEMA_VERSION:
                    raise ResearchRegistrySchemaError(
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
                        raise ResearchRegistrySchemaError(
                            "无法把已有未版本化数据表当作模型注册表初始化"
                        )
                    for statement in _SCHEMA_STATEMENTS:
                        connection.execute(statement)
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                elif version == SCHEMA_VERSION:
                    missing = _REQUIRED_TABLES - names
                    if missing:
                        raise ResearchRegistrySchemaError(
                            f"模型注册表数据库缺少数据表: {sorted(missing)}"
                        )
                else:
                    raise ResearchRegistrySchemaError(
                        f"不支持的模型注册表模式版本 {version}"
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
            raise ResearchRegistrySchemaError(
                f"模型注册表模式版本 {version} 与要求的 {SCHEMA_VERSION} 不一致"
            )

    def _now(self) -> str:
        value = self._clock()
        if not isinstance(value, datetime):
            raise ResearchRegistryValidationError("clock 必须返回 datetime")
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return (
            value.astimezone(UTC)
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
        request_fields: Mapping[str, Any],
        mutate: Callable[[sqlite3.Connection, RegistryContext], dict[str, Any]],
    ) -> dict[str, Any]:
        team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        key = _clean_identifier(idempotency_key, "idempotency_key", max_length=256)
        digest = _request_digest(
            command=command,
            team_id=team,
            actor=normalized_actor,
            fields=request_fields,
        )
        connection = self._connect()
        try:
            self._assert_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                existing = connection.execute(
                    "SELECT command_type, request_digest, response_json "
                    "FROM idempotency_records "
                    "WHERE team_id=? AND actor_id=? AND idempotency_key=?",
                    (team, normalized_actor.actor_id, key),
                ).fetchone()
                if existing is not None:
                    if (
                        existing["command_type"] != command
                        or existing["request_digest"] != digest
                    ):
                        raise ResearchRegistryIdempotencyConflictError(
                            "同一幂等键被用于不同请求内容或命令",
                            team_id=team,
                            actor_id=normalized_actor.actor_id,
                            idempotency_key=key,
                        )
                    response = json.loads(existing["response_json"])
                    connection.execute("COMMIT")
                    return response

                occurred_at = self._now()
                context = RegistryContext(
                    team_id=team,
                    actor=normalized_actor,
                    idempotency_key=key,
                    request_digest=digest,
                    occurred_at=occurred_at,
                )
                response = mutate(connection, context)
                connection.execute(
                    "INSERT INTO idempotency_records ("
                    "team_id, actor_id, idempotency_key, command_type, "
                    "request_digest, response_json, created_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        team,
                        normalized_actor.actor_id,
                        key,
                        command,
                        digest,
                        _canonical_json(response),
                        occurred_at,
                    ),
                )
                connection.execute("COMMIT")
                return response
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        finally:
            connection.close()

    # ------------------------------------------------------------------
    # 产物与查询辅助
    # ------------------------------------------------------------------

    def _normalize_artifacts(
        self,
        value: Any,
        field: str,
        *,
        allow_empty: bool = False,
    ) -> list[dict[str, Any]]:
        if value is None and allow_empty:
            return []
        if isinstance(value, Mapping):
            raw_items: Sequence[Any] = [value]
        elif isinstance(value, (list, tuple)):
            raw_items = value
        else:
            raise ResearchRegistryValidationError(
                f"{field} 必须是产物对象或产物对象列表"
            )
        if not raw_items:
            if allow_empty:
                return []
            raise ResearchRegistryValidationError(f"{field} 不能为空")
        root = self._artifact_store_dir
        normalized: list[dict[str, Any]] = []
        for index, item in enumerate(raw_items):
            item_path = f"{field}[{index}]"
            if not isinstance(item, Mapping):
                raise ResearchRegistryValidationError(f"{item_path} 必须是对象")
            missing = {"type", "kind", "sha256", "size", "path"} - set(item)
            if missing:
                raise ResearchRegistryValidationError(
                    f"{item_path} 缺少字段: {sorted(missing)}"
                )
            artifact_type = _clean_identifier(item["type"], f"{item_path}.type")
            artifact_kind = _clean_identifier(item["kind"], f"{item_path}.kind")
            sha256 = _normalize_sha256(item["sha256"], f"{item_path}.sha256")
            size = _clean_non_negative_int(item["size"], f"{item_path}.size")
            raw_path = _clean_text(item["path"], f"{item_path}.path", max_length=2048)
            candidate_path = Path(raw_path)
            resolved = (
                candidate_path.resolve()
                if candidate_path.is_absolute()
                else (root / candidate_path).resolve()
            )
            try:
                relative = resolved.relative_to(root)
            except ValueError as error:
                raise ResearchRegistryArtifactError(
                    f"{item_path}.path 超出 artifact_store_dir",
                    reason="path_outside_store",
                ) from error
            normalized.append(
                {
                    "type": artifact_type,
                    "kind": artifact_kind,
                    "sha256": sha256,
                    "size": size,
                    "path": relative.as_posix(),
                }
            )
        return normalized

    def _verify_artifacts(
        self, manifest: Sequence[Mapping[str, Any]], field: str
    ) -> list[dict[str, Any]]:
        root = self._artifact_store_dir
        verified: list[dict[str, Any]] = []
        for index, artifact in enumerate(manifest):
            item_path = f"{field}[{index}]"
            raw_path = str(artifact.get("path", ""))
            if not raw_path:
                raise ResearchRegistryArtifactError(
                    f"{item_path}.path 不能为空", reason="path_invalid"
                )
            resolved = (root / raw_path).resolve()
            try:
                resolved.relative_to(root)
            except ValueError as error:
                raise ResearchRegistryArtifactError(
                    f"{item_path}.path 超出 artifact_store_dir",
                    reason="path_outside_store",
                ) from error
            if not resolved.is_file():
                raise ResearchRegistryArtifactError(
                    f"产物文件不存在: {raw_path}", reason="artifact_missing"
                )
            expected_size = _clean_non_negative_int(
                artifact.get("size"), f"{item_path}.size"
            )
            actual_size = resolved.stat().st_size
            if actual_size != expected_size:
                raise ResearchRegistryArtifactError(
                    f"产物大小不符: {raw_path} 期望 {expected_size} 实际 {actual_size}",
                    reason="artifact_size_mismatch",
                )
            expected_hash = _normalize_sha256(
                artifact.get("sha256"), f"{item_path}.sha256"
            )
            actual_hash = _sha256_file(resolved)
            if actual_hash != expected_hash:
                raise ResearchRegistryArtifactError(
                    f"产物 SHA-256 不符: {raw_path}",
                    reason="artifact_hash_mismatch",
                )
            verified.append(dict(artifact))
        return verified

    def _load_model(
        self, connection: sqlite3.Connection, team_id: str, model_id: str
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM models WHERE team_id=? AND model_id=?",
            (team_id, model_id),
        ).fetchone()
        if row is None:
            raise ResearchRegistryNotFoundError(f"模型不存在: {model_id}")
        return row

    def _load_version(
        self,
        connection: sqlite3.Connection,
        team_id: str,
        version_id: str,
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT v.*, s.status AS state_status, s.revision AS state_revision "
            "FROM model_versions v "
            "JOIN model_version_states s "
            "ON s.team_id=v.team_id AND s.version_id=v.version_id "
            "WHERE v.team_id=? AND v.version_id=?",
            (team_id, version_id),
        ).fetchone()
        if row is None:
            raise ResearchRegistryNotFoundError(f"模型版本不存在: {version_id}")
        return row

    def _load_report(
        self, connection: sqlite3.Connection, team_id: str, report_id: str
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM evaluation_reports WHERE team_id=? AND report_id=?",
            (team_id, report_id),
        ).fetchone()
        if row is None:
            raise ResearchRegistryNotFoundError(f"评测报告不存在: {report_id}")
        return row

    def _load_review(
        self, connection: sqlite3.Connection, team_id: str, review_id: str
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM independence_reviews WHERE team_id=? AND review_id=?",
            (team_id, review_id),
        ).fetchone()
        if row is None:
            raise ResearchRegistryNotFoundError(f"独立评审不存在: {review_id}")
        return row

    def _load_decision(
        self, connection: sqlite3.Connection, team_id: str, version_id: str
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM promotion_decisions WHERE team_id=? AND version_id=?",
            (team_id, version_id),
        ).fetchone()
        if row is None:
            raise ResearchRegistryNotFoundError(f"晋级决定不存在: {version_id}")
        return row

    def _append_event(
        self,
        connection: sqlite3.Connection,
        *,
        context: RegistryContext,
        aggregate_type: str,
        aggregate_id: str,
        event_type: str,
        payload: Mapping[str, Any],
    ) -> str:
        event_id = _new_id("rev")
        connection.execute(
            "INSERT INTO registry_events ("
            "event_id, team_id, aggregate_type, aggregate_id, event_type, "
            "actor_id, actor_role, occurred_at, rule_version, request_digest, payload_json"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event_id,
                context.team_id,
                aggregate_type,
                aggregate_id,
                event_type,
                context.actor.actor_id,
                context.actor.role,
                context.occurred_at,
                RULE_VERSION,
                context.request_digest,
                _canonical_json(payload),
            ),
        )
        return event_id

    def _append_state_transition(
        self,
        connection: sqlite3.Connection,
        *,
        version_row: sqlite3.Row,
        target_status: str,
        context: RegistryContext,
        reason: str,
        event_id: str,
    ) -> int:
        if target_status not in _VERSION_STATUSES:
            raise ResearchRegistryValidationError(f"未知版本状态: {target_status!r}")
        current = connection.execute(
            "SELECT status, revision FROM model_version_states "
            "WHERE team_id=? AND version_id=?",
            (context.team_id, version_row["version_id"]),
        ).fetchone()
        if current is None:
            raise ResearchRegistryNotFoundError(
                f"模型版本状态不存在: {version_row['version_id']}"
            )
        revision = int(current["revision"]) + 1
        updated = connection.execute(
            "UPDATE model_version_states SET status=?, revision=?, updated_at=? "
            "WHERE team_id=? AND version_id=? AND revision=?",
            (
                target_status,
                revision,
                context.occurred_at,
                context.team_id,
                version_row["version_id"],
                current["revision"],
            ),
        )
        if updated.rowcount != 1:
            raise ResearchRegistryRevisionConflictError(
                "版本状态在事务内发生并发修订",
                expected_revision=int(current["revision"]),
                current_revision=revision,
            )
        connection.execute(
            "INSERT INTO version_state_history ("
            "team_id, version_id, model_id, revision, status, actor_id, actor_role, "
            "reason, event_id, occurred_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                context.team_id,
                version_row["version_id"],
                version_row["model_id"],
                revision,
                target_status,
                context.actor.actor_id,
                context.actor.role,
                reason,
                event_id,
                context.occurred_at,
            ),
        )
        return revision

    def _load_approved_evidence(
        self,
        connection: sqlite3.Connection,
        *,
        team_id: str,
        version_row: sqlite3.Row,
        command: str,
    ) -> tuple[sqlite3.Row, sqlite3.Row, sqlite3.Row]:
        decision = connection.execute(
            "SELECT * FROM promotion_decisions "
            "WHERE team_id=? AND version_id=? AND decision='approved'",
            (team_id, version_row["version_id"]),
        ).fetchone()
        if decision is None:
            raise ResearchRegistryIllegalTransitionError(
                "版本缺少科研负责人批准决定",
                version_id=version_row["version_id"],
                current_status=version_row["state_status"],
                command=command,
                reason="missing_approval",
            )
        review = self._load_review(connection, team_id, decision["review_id"])
        report = self._load_report(connection, team_id, review["evaluation_report_id"])
        if review["version_id"] != version_row["version_id"]:
            raise ResearchRegistryIllegalTransitionError(
                "评审未绑定到当前候选版本",
                version_id=version_row["version_id"],
                current_status=version_row["state_status"],
                command=command,
                reason="review_version_mismatch",
            )
        if review["verdict"] != "passed":
            raise ResearchRegistryIllegalTransitionError(
                "晋级的评审结论不是 passed",
                version_id=version_row["version_id"],
                current_status=version_row["state_status"],
                command=command,
                reason="review_not_passed",
            )
        if report["version_id"] != version_row["version_id"]:
            raise ResearchRegistryIllegalTransitionError(
                "评测报告未绑定到当前候选版本",
                version_id=version_row["version_id"],
                current_status=version_row["state_status"],
                command=command,
                reason="report_version_mismatch",
            )
        if (
            report["training_job_id"] != version_row["training_job_id"]
            or report["job_spec_sha256"] != version_row["job_spec_sha256"]
        ):
            raise ResearchRegistryIllegalTransitionError(
                "评测报告未绑定候选的训练作业与规格哈希",
                version_id=version_row["version_id"],
                current_status=version_row["state_status"],
                command=command,
                reason="training_binding_mismatch",
            )
        rejected = connection.execute(
            "SELECT review_id FROM independence_reviews "
            "WHERE team_id=? AND version_id=? AND verdict='rejected' LIMIT 1",
            (team_id, version_row["version_id"]),
        ).fetchone()
        if rejected is not None:
            raise ResearchRegistryIllegalTransitionError(
                "候选存在不可撤回的 rejected 评审证据",
                version_id=version_row["version_id"],
                current_status=version_row["state_status"],
                command=command,
                reason="rejected_review_exists",
            )
        return decision, review, report

    def _verify_evidence_files(
        self,
        version_row: sqlite3.Row,
        decision: sqlite3.Row,
        review: sqlite3.Row,
        report: sqlite3.Row,
    ) -> list[str]:
        verified_paths: list[str] = []
        version_artifacts = json.loads(version_row["artifact_manifest_json"])
        report_artifacts = json.loads(report["report_artifact_manifest_json"])
        review_artifacts = json.loads(review["evidence_manifest_json"])
        decision_artifacts = json.loads(decision["evidence_manifest_json"])
        for manifest, field in (
            (version_artifacts, "artifactManifest"),
            (report_artifacts, "reportArtifacts"),
            (review_artifacts, "reviewEvidence"),
            (decision_artifacts, "decisionEvidence"),
        ):
            verified = self._verify_artifacts(manifest, field)
            verified_paths.extend(item["path"] for item in verified)
        return sorted(set(verified_paths))

    def _participants_for_version(
        self, connection: sqlite3.Connection, team_id: str, version_row: sqlite3.Row
    ) -> set[str]:
        participants = {
            version_row["created_by"],
            version_row["training_executor_id"],
        }
        reports = connection.execute(
            "SELECT evaluator_id, submitted_by FROM evaluation_reports "
            "WHERE team_id=? AND version_id=?",
            (team_id, version_row["version_id"]),
        ).fetchall()
        for report in reports:
            participants.add(report["evaluator_id"])
            participants.add(report["submitted_by"])
        reviews = connection.execute(
            "SELECT reviewer_id FROM independence_reviews "
            "WHERE team_id=? AND version_id=?",
            (team_id, version_row["version_id"]),
        ).fetchall()
        for review in reviews:
            participants.add(review["reviewer_id"])
        return {value for value in participants if value}

    # ------------------------------------------------------------------
    # 模型与候选版本
    # ------------------------------------------------------------------

    def register_model(
        self,
        *,
        team_id: str,
        actor: Actor,
        idempotency_key: str,
        model_id: str,
        name: str,
        description: str = "",
    ) -> dict[str, Any]:
        """注册一个团队内唯一的模型容器，返回含空有效指针的模型快照。"""
        team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        model = _clean_identifier(model_id, "model_id")
        model_name = _clean_text(name, "name", max_length=256)
        model_description = _clean_optional_text(
            description, "description", max_length=4000
        )
        fields = {
            "modelId": model,
            "name": model_name,
            "description": model_description,
        }

        def mutate(
            connection: sqlite3.Connection, context: RegistryContext
        ) -> dict[str, Any]:
            existing = connection.execute(
                "SELECT model_id FROM models WHERE team_id=? AND model_id=?",
                (team, model),
            ).fetchone()
            if existing is not None:
                raise ResearchRegistryConflictError(
                    f"模型已注册: {model}", reason="model_exists"
                )
            connection.execute(
                "INSERT INTO models ("
                "team_id, model_id, name, description, active_version_id, revision, "
                "created_by, created_role, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, NULL, 1, ?, ?, ?, ?)",
                (
                    team,
                    model,
                    model_name,
                    model_description,
                    normalized_actor.actor_id,
                    normalized_actor.role,
                    context.occurred_at,
                    context.occurred_at,
                ),
            )
            self._append_event(
                connection,
                context=context,
                aggregate_type="model",
                aggregate_id=model,
                event_type="model.registered",
                payload=fields,
            )
            return _model_snapshot(self._load_model(connection, team, model))

        return self._execute_write(
            team_id=team,
            actor=normalized_actor,
            idempotency_key=idempotency_key,
            command="register_model",
            request_fields=fields,
            mutate=mutate,
        )

    def _ledger_binding(self, team_id: str, experiment_id: str) -> dict[str, Any]:
        if self._ledger is None:
            raise ResearchRegistryValidationError("未注入 R1 ledger 时不能声明实验绑定")
        try:
            experiment = self._ledger.get_experiment(
                team_id=team_id, experiment_id=experiment_id
            )
        except ResearchLedgerNotFoundError as error:
            raise ResearchRegistryNotFoundError(
                f"R1 实验不存在: {experiment_id}"
            ) from error
        except ResearchLedgerError as error:
            raise ResearchRegistryValidationError(
                f"无法通过公共 API 核对 R1 实验: {error}"
            ) from error
        status = experiment.get("status")
        if status not in _APPROVED_EXPERIMENT_STATUSES:
            raise ResearchRegistryValidationError(
                f"模型候选只能绑定已批准的 R1 实验，当前状态: {status!r}"
            )
        required = ("approvedBy", "approvedRole", "approvedAt", "specDigest")
        missing = [field for field in required if not experiment.get(field)]
        if missing:
            raise ResearchRegistryValidationError(f"已批准 R1 实验缺少字段: {missing}")
        return {
            "experimentId": experiment.get("experimentId", experiment_id),
            "experimentRevision": experiment.get("revision"),
            "experimentSpecDigest": experiment.get("specDigest"),
            "approvedBy": experiment.get("approvedBy"),
            "approvedRole": experiment.get("approvedRole"),
            "approvedAt": experiment.get("approvedAt"),
            "verifiedVia": "ResearchLedgerService.get_experiment",
        }

    def create_candidate(
        self,
        *,
        team_id: str,
        actor: Actor,
        idempotency_key: str,
        model_id: str,
        training_job_id: str,
        job_spec_sha256: str,
        artifact_manifest: Mapping[str, Any] | Sequence[Mapping[str, Any]],
        architecture: Any,
        environment: Any,
        tokenizer: Any,
        state_shape: Any,
        version_id: str | None = None,
        parent_version_id: str | None = None,
        training_executor_id: str | None = None,
        training_executor_role: Role | str | None = None,
        experiment_id: str | None = None,
    ) -> dict[str, Any]:
        """创建不可变模型候选版本并真实核对产物文件。

        ``artifact_manifest`` 条目必须含 ``type/kind/sha256/size/path``，路径必须位于
        注入的 ``artifact_store_dir`` 内。``parent_version_id`` 存在时必须属于同一模型，
        且 ``architecture/tokenizer/state_shape`` 的 canonical JSON 必须与父版本一致。
        ``training_executor_id`` 未给出时使用创建者本身。若注入 R1 ``ledger``，必须提供
        ``experiment_id`` 并通过公共 ``get_experiment`` 核对批准信息；两个数据库之间没有
        跨库事务。
        """
        team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        model = _clean_identifier(model_id, "model_id")
        version = (
            _clean_identifier(version_id, "version_id")
            if version_id is not None
            else _new_id("mv")
        )
        parent = _clean_optional_identifier(parent_version_id, "parent_version_id")
        training_job = _clean_identifier(training_job_id, "training_job_id")
        job_spec_hash = _normalize_sha256(job_spec_sha256, "job_spec_sha256")
        manifest = self._normalize_artifacts(artifact_manifest, "artifact_manifest")
        manifest_hash = _canonical_digest(manifest)
        architecture_value, architecture_hash = _normalize_metadata(
            architecture, "architecture"
        )
        environment_value, environment_hash = _normalize_metadata(
            environment, "environment"
        )
        tokenizer_value, tokenizer_hash = _normalize_metadata(tokenizer, "tokenizer")
        state_shape_value, state_shape_hash = _normalize_metadata(
            state_shape, "state_shape"
        )
        executor_id = (
            _clean_identifier(training_executor_id, "training_executor_id")
            if training_executor_id is not None
            else normalized_actor.actor_id
        )
        executor_role = (
            _normalize_role(training_executor_role, "training_executor_role")
            if training_executor_role is not None
            else normalized_actor.role
        )
        experiment = _clean_optional_identifier(experiment_id, "experiment_id")
        if self._ledger is not None and experiment is None:
            raise ResearchRegistryValidationError(
                "注入 R1 ledger 时创建候选必须提供 experiment_id"
            )
        if self._ledger is None and experiment is not None:
            raise ResearchRegistryValidationError(
                "未注入 R1 ledger 时不能提供 experiment_id"
            )
        fields = {
            "modelId": model,
            "versionId": version,
            "parentVersionId": parent,
            "trainingJobId": training_job,
            "jobSpecSha256": job_spec_hash,
            "artifactManifest": manifest,
            "architecture": architecture_value,
            "environment": environment_value,
            "tokenizer": tokenizer_value,
            "stateShape": state_shape_value,
            "trainingExecutorId": executor_id,
            "trainingExecutorRole": executor_role,
            "experimentId": experiment,
        }

        def mutate(
            connection: sqlite3.Connection, context: RegistryContext
        ) -> dict[str, Any]:
            binding = (
                self._ledger_binding(team, experiment) if experiment is not None else {}
            )
            self._load_model(connection, team, model)
            existing = connection.execute(
                "SELECT version_id FROM model_versions "
                "WHERE team_id=? AND version_id=?",
                (team, version),
            ).fetchone()
            if existing is not None:
                raise ResearchRegistryConflictError(
                    f"模型版本已存在: {version}", reason="version_exists"
                )
            if parent is not None:
                parent_row = self._load_version(connection, team, parent)
                if parent_row["model_id"] != model:
                    raise ResearchRegistryValidationError(
                        "父版本必须存在且属于同一模型"
                    )
                mismatched = tuple(
                    field
                    for field, column in (
                        ("architecture", "architecture_sha256"),
                        ("tokenizer", "tokenizer_sha256"),
                        ("state_shape", "state_shape_sha256"),
                    )
                    if parent_row[column]
                    != {
                        "architecture": architecture_hash,
                        "tokenizer": tokenizer_hash,
                        "state_shape": state_shape_hash,
                    }[field]
                )
                if mismatched:
                    raise ResearchRegistryCompatibilityError(
                        "候选与父版本关键兼容元数据不一致: " + ", ".join(mismatched),
                        mismatched_fields=mismatched,
                    )
            self._verify_artifacts(manifest, "artifact_manifest")
            connection.execute(
                "INSERT INTO model_versions ("
                "team_id, version_id, model_id, parent_version_id, training_job_id, "
                "job_spec_sha256, artifact_manifest_json, artifact_manifest_sha256, "
                "architecture_json, architecture_sha256, environment_json, "
                "environment_sha256, tokenizer_json, tokenizer_sha256, "
                "state_shape_json, state_shape_sha256, training_executor_id, "
                "training_executor_role, created_by, created_role, created_at, "
                "ledger_binding_json"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    team,
                    version,
                    model,
                    parent,
                    training_job,
                    job_spec_hash,
                    _canonical_json(manifest),
                    manifest_hash,
                    _canonical_json(architecture_value),
                    architecture_hash,
                    _canonical_json(environment_value),
                    environment_hash,
                    _canonical_json(tokenizer_value),
                    tokenizer_hash,
                    _canonical_json(state_shape_value),
                    state_shape_hash,
                    executor_id,
                    executor_role,
                    normalized_actor.actor_id,
                    normalized_actor.role,
                    context.occurred_at,
                    _canonical_json(binding),
                ),
            )
            connection.execute(
                "INSERT INTO model_version_states ("
                "team_id, version_id, model_id, status, revision, updated_at"
                ") VALUES (?, ?, ?, 'candidate', 1, ?)",
                (team, version, model, context.occurred_at),
            )
            event_id = self._append_event(
                connection,
                context=context,
                aggregate_type="model_version",
                aggregate_id=version,
                event_type="model_version.candidate_created",
                payload={
                    "modelId": model,
                    "versionId": version,
                    "parentVersionId": parent,
                    "trainingJobId": training_job,
                    "jobSpecSha256": job_spec_hash,
                    "artifactManifestSha256": manifest_hash,
                    "ledgerBinding": binding or None,
                },
            )
            connection.execute(
                "INSERT INTO version_state_history ("
                "team_id, version_id, model_id, revision, status, actor_id, actor_role, "
                "reason, event_id, occurred_at"
                ") VALUES (?, ?, ?, 1, 'candidate', ?, ?, 'created', ?, ?)",
                (
                    team,
                    version,
                    model,
                    normalized_actor.actor_id,
                    normalized_actor.role,
                    event_id,
                    context.occurred_at,
                ),
            )
            return _version_snapshot(self._load_version(connection, team, version))

        return self._execute_write(
            team_id=team,
            actor=normalized_actor,
            idempotency_key=idempotency_key,
            command="create_candidate",
            request_fields=fields,
            mutate=mutate,
        )

    def transition_version_status(
        self,
        *,
        team_id: str,
        version_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_revision: int,
        target_status: str,
        reason: str = "",
    ) -> dict[str, Any]:
        """显式推进版本状态；只允许科研负责人执行 ``qualified``/``rejected``。

        ``candidate -> qualified`` 需要已有通过评审，``candidate/qualified -> rejected``
        永远保留原因且不触碰模型有效指针。晋级与回退的状态切换只能经各自专用命令完成。
        """
        team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        version = _clean_identifier(version_id, "version_id")
        revision = _clean_positive_int(expected_revision, "expected_revision")
        target = _clean_identifier(target_status, "target_status").lower()
        if target not in {"qualified", "rejected"}:
            raise ResearchRegistryValidationError(
                "target_status 只能是 qualified 或 rejected"
            )
        normalized_reason = _clean_optional_text(reason, "reason")
        fields = {
            "versionId": version,
            "expectedRevision": revision,
            "targetStatus": target,
            "reason": normalized_reason,
        }

        def mutate(
            connection: sqlite3.Connection, context: RegistryContext
        ) -> dict[str, Any]:
            version_row = self._load_version(connection, team, version)
            if normalized_actor.role != Role.RESEARCH_LEAD.value:
                raise ResearchRegistryPermissionError(
                    "只有科研负责人可以显式推进版本状态",
                    command="transition_version_status",
                    actor_id=normalized_actor.actor_id,
                    role=normalized_actor.role,
                    reason="role_not_allowed",
                )
            current_revision = int(version_row["state_revision"])
            if current_revision != revision:
                raise ResearchRegistryRevisionConflictError(
                    f"版本状态修订冲突: 期望 {revision}，当前 {current_revision}",
                    expected_revision=revision,
                    current_revision=current_revision,
                )
            current_status = version_row["state_status"]
            if target == "qualified":
                if current_status != "candidate":
                    raise ResearchRegistryIllegalTransitionError(
                        f"状态 {current_status} 不能转为 qualified",
                        version_id=version,
                        current_status=current_status,
                        command="transition_version_status",
                    )
                passed = connection.execute(
                    "SELECT review_id FROM independence_reviews "
                    "WHERE team_id=? AND version_id=? AND verdict='passed' LIMIT 1",
                    (team, version),
                ).fetchone()
                if passed is None:
                    raise ResearchRegistryIllegalTransitionError(
                        "没有通过评审时不能标记 qualified",
                        version_id=version,
                        current_status=current_status,
                        command="transition_version_status",
                        reason="missing_passed_review",
                    )
            elif current_status not in {"candidate", "qualified"}:
                raise ResearchRegistryIllegalTransitionError(
                    f"状态 {current_status} 不能转为 rejected",
                    version_id=version,
                    current_status=current_status,
                    command="transition_version_status",
                )
            state_reason = normalized_reason or f"status:{target}"
            event_id = self._append_event(
                connection,
                context=context,
                aggregate_type="model_version",
                aggregate_id=version,
                event_type=f"model_version.{target}",
                payload={
                    "versionId": version,
                    "fromStatus": current_status,
                    "toStatus": target,
                    "reason": state_reason,
                },
            )
            self._append_state_transition(
                connection,
                version_row=version_row,
                target_status=target,
                context=context,
                reason=state_reason,
                event_id=event_id,
            )
            return _version_snapshot(self._load_version(connection, team, version))

        return self._execute_write(
            team_id=team,
            actor=normalized_actor,
            idempotency_key=idempotency_key,
            command="transition_version_status",
            request_fields=fields,
            mutate=mutate,
        )

    # ------------------------------------------------------------------
    # 独立评测、评审与负责人决定
    # ------------------------------------------------------------------

    def record_evaluation_report(
        self,
        *,
        team_id: str,
        actor: Actor,
        idempotency_key: str,
        version_id: str,
        training_job_id: str,
        job_spec_sha256: str,
        evaluation_job_id: str,
        evaluator_id: str,
        evaluator_session_id: str,
        config_sha256: str,
        dataset_sha256: str,
        report_artifact: Mapping[str, Any] | Sequence[Mapping[str, Any]],
        summary: str = "",
    ) -> dict[str, Any]:
        """记录不可变独立评测报告并核对报告产物。

        报告必须绑定候选版本、候选的训练作业与规格哈希。提交 actor 必须就是
        ``evaluator_id``，且其稳定身份不得等于候选创建者或训练执行者；
        ``evaluator_session_id`` 记录本次评测会话。这里只做身份/会话隔离，
        不声称验证不同底层模型。
        """
        team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        version = _clean_identifier(version_id, "version_id")
        training_job = _clean_identifier(training_job_id, "training_job_id")
        job_spec_hash = _normalize_sha256(job_spec_sha256, "job_spec_sha256")
        eval_job = _clean_identifier(evaluation_job_id, "evaluation_job_id")
        evaluator = _clean_identifier(evaluator_id, "evaluator_id")
        session_id = _clean_identifier(evaluator_session_id, "evaluator_session_id")
        config_hash = _normalize_sha256(config_sha256, "config_sha256")
        dataset_hash = _normalize_sha256(dataset_sha256, "dataset_sha256")
        manifest = self._normalize_artifacts(report_artifact, "report_artifact")
        manifest_hash = _canonical_digest(manifest)
        normalized_summary = _clean_optional_text(summary, "summary")
        if evaluator != normalized_actor.actor_id:
            raise ResearchRegistryPermissionError(
                "评测报告提交者必须与 evaluator_id 一致",
                command="record_evaluation_report",
                actor_id=normalized_actor.actor_id,
                role=normalized_actor.role,
                reason="evaluator_identity_mismatch",
            )
        fields = {
            "versionId": version,
            "trainingJobId": training_job,
            "jobSpecSha256": job_spec_hash,
            "evaluationJobId": eval_job,
            "evaluatorId": evaluator,
            "evaluatorSessionId": session_id,
            "configSha256": config_hash,
            "datasetSha256": dataset_hash,
            "reportArtifact": manifest,
            "summary": normalized_summary,
        }

        def mutate(
            connection: sqlite3.Connection, context: RegistryContext
        ) -> dict[str, Any]:
            version_row = self._load_version(connection, team, version)
            if version_row["state_status"] not in {"candidate", "qualified"}:
                raise ResearchRegistryIllegalTransitionError(
                    f"状态 {version_row['state_status']} 不接受新的评测报告",
                    version_id=version,
                    current_status=version_row["state_status"],
                    command="record_evaluation_report",
                )
            participants = {
                version_row["created_by"],
                version_row["training_executor_id"],
            }
            if evaluator in participants:
                raise ResearchRegistryPermissionError(
                    "独立评测者不能是候选创建者或训练执行者",
                    command="record_evaluation_report",
                    actor_id=evaluator,
                    role=normalized_actor.role,
                    reason="evaluator_not_independent",
                )
            if (
                training_job != version_row["training_job_id"]
                or job_spec_hash != version_row["job_spec_sha256"]
            ):
                raise ResearchRegistryValidationError(
                    "评测报告必须绑定候选的训练作业与规格哈希"
                )
            duplicate_job = connection.execute(
                "SELECT report_id FROM evaluation_reports "
                "WHERE team_id=? AND evaluation_job_id=?",
                (team, eval_job),
            ).fetchone()
            if duplicate_job is not None:
                raise ResearchRegistryConflictError(
                    f"评测作业已有报告: {eval_job}", reason="duplicate_evaluation_job"
                )
            duplicate = connection.execute(
                "SELECT report_id FROM evaluation_reports "
                "WHERE team_id=? AND version_id=? AND evaluator_id=? "
                "AND evaluator_session_id=?",
                (team, version, evaluator, session_id),
            ).fetchone()
            if duplicate is not None:
                raise ResearchRegistryConflictError(
                    "同一候选、评测者与会话已有评测报告",
                    reason="duplicate_evaluation_report",
                )
            self._verify_artifacts(manifest, "report_artifact")
            report_id = _new_id("eval")
            connection.execute(
                "INSERT INTO evaluation_reports ("
                "report_id, team_id, version_id, model_id, training_job_id, "
                "job_spec_sha256, evaluation_job_id, evaluator_id, "
                "evaluator_session_id, config_sha256, dataset_sha256, "
                "report_artifact_manifest_json, report_artifact_manifest_sha256, "
                "summary, submitted_by, submitted_role, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    report_id,
                    team,
                    version,
                    version_row["model_id"],
                    training_job,
                    job_spec_hash,
                    eval_job,
                    evaluator,
                    session_id,
                    config_hash,
                    dataset_hash,
                    _canonical_json(manifest),
                    manifest_hash,
                    normalized_summary,
                    normalized_actor.actor_id,
                    normalized_actor.role,
                    context.occurred_at,
                ),
            )
            self._append_event(
                connection,
                context=context,
                aggregate_type="evaluation_report",
                aggregate_id=report_id,
                event_type="evaluation_report.recorded",
                payload={
                    "reportId": report_id,
                    "versionId": version,
                    "evaluationJobId": eval_job,
                    "evaluatorId": evaluator,
                    "evaluatorSessionId": session_id,
                    "reportArtifactManifestSha256": manifest_hash,
                },
            )
            return _report_snapshot(self._load_report(connection, team, report_id))

        return self._execute_write(
            team_id=team,
            actor=normalized_actor,
            idempotency_key=idempotency_key,
            command="record_evaluation_report",
            request_fields=fields,
            mutate=mutate,
        )

    def submit_independent_review(
        self,
        *,
        team_id: str,
        actor: Actor,
        idempotency_key: str,
        version_id: str,
        evaluation_report_id: str,
        verdict: str,
        evidence_artifacts: Mapping[str, Any] | Sequence[Mapping[str, Any]],
        summary: str = "",
    ) -> dict[str, Any]:
        """提交不可变独立评审，仅允许 ``Role.INDEPENDENT_REVIEWER``。

        评审者不得等于候选创建者、训练执行者、评测者或报告提交者。同一报告只能
        被评审一次，同一评审者也只能对同一候选提交一次。``rejected`` 会保留证据并把
        候选标为 rejected，任何情况下都不会移动模型有效指针。
        """
        team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        version = _clean_identifier(version_id, "version_id")
        report_id = _clean_identifier(evaluation_report_id, "evaluation_report_id")
        normalized_verdict = _clean_identifier(verdict, "verdict").lower()
        if normalized_verdict not in _REVIEW_VERDICTS:
            raise ResearchRegistryValidationError(
                f"verdict 必须是 {sorted(_REVIEW_VERDICTS)} 之一"
            )
        manifest = self._normalize_artifacts(evidence_artifacts, "evidence_artifacts")
        manifest_hash = _canonical_digest(manifest)
        normalized_summary = _clean_optional_text(summary, "summary")
        fields = {
            "versionId": version,
            "evaluationReportId": report_id,
            "verdict": normalized_verdict,
            "evidenceArtifacts": manifest,
            "summary": normalized_summary,
        }

        def mutate(
            connection: sqlite3.Connection, context: RegistryContext
        ) -> dict[str, Any]:
            version_row = self._load_version(connection, team, version)
            if normalized_actor.role != Role.INDEPENDENT_REVIEWER.value:
                raise ResearchRegistryPermissionError(
                    "只有 INDEPENDENT_REVIEWER 可以提交独立评审",
                    command="submit_independent_review",
                    actor_id=normalized_actor.actor_id,
                    role=normalized_actor.role,
                    reason="role_not_allowed",
                )
            if version_row["state_status"] not in {"candidate", "qualified"}:
                raise ResearchRegistryIllegalTransitionError(
                    f"状态 {version_row['state_status']} 不接受新的独立评审",
                    version_id=version,
                    current_status=version_row["state_status"],
                    command="submit_independent_review",
                )
            report = self._load_report(connection, team, report_id)
            if report["version_id"] != version:
                raise ResearchRegistryValidationError(
                    "评审必须绑定当前候选版本的评测报告"
                )
            participants = {
                version_row["created_by"],
                version_row["training_executor_id"],
                report["evaluator_id"],
                report["submitted_by"],
            }
            if normalized_actor.actor_id in participants:
                raise ResearchRegistryPermissionError(
                    "独立评审者不能参与候选训练或评测",
                    command="submit_independent_review",
                    actor_id=normalized_actor.actor_id,
                    role=normalized_actor.role,
                    reason="reviewer_not_independent",
                )
            duplicate_report = connection.execute(
                "SELECT review_id FROM independence_reviews "
                "WHERE team_id=? AND evaluation_report_id=?",
                (team, report_id),
            ).fetchone()
            if duplicate_report is not None:
                raise ResearchRegistryConflictError(
                    "该评测报告已经完成独立评审", reason="duplicate_review"
                )
            duplicate_reviewer = connection.execute(
                "SELECT review_id FROM independence_reviews "
                "WHERE team_id=? AND version_id=? AND reviewer_id=?",
                (team, version, normalized_actor.actor_id),
            ).fetchone()
            if duplicate_reviewer is not None:
                raise ResearchRegistryConflictError(
                    "同一评审者不能重复评审同一候选", reason="duplicate_review"
                )
            self._verify_artifacts(manifest, "evidence_artifacts")
            review_id = _new_id("revw")
            connection.execute(
                "INSERT INTO independence_reviews ("
                "review_id, team_id, version_id, model_id, evaluation_report_id, "
                "reviewer_id, reviewer_role, verdict, evidence_manifest_json, "
                "evidence_manifest_sha256, summary, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    review_id,
                    team,
                    version,
                    version_row["model_id"],
                    report_id,
                    normalized_actor.actor_id,
                    normalized_actor.role,
                    normalized_verdict,
                    _canonical_json(manifest),
                    manifest_hash,
                    normalized_summary,
                    context.occurred_at,
                ),
            )
            event_id = self._append_event(
                connection,
                context=context,
                aggregate_type="independent_review",
                aggregate_id=review_id,
                event_type="independent_review.submitted",
                payload={
                    "reviewId": review_id,
                    "versionId": version,
                    "evaluationReportId": report_id,
                    "reviewerId": normalized_actor.actor_id,
                    "verdict": normalized_verdict,
                    "evidenceManifestSha256": manifest_hash,
                },
            )
            if normalized_verdict == "rejected":
                self._append_state_transition(
                    connection,
                    version_row=version_row,
                    target_status="rejected",
                    context=context,
                    reason="independent_review_rejected",
                    event_id=event_id,
                )
            return _review_snapshot(self._load_review(connection, team, review_id))

        return self._execute_write(
            team_id=team,
            actor=normalized_actor,
            idempotency_key=idempotency_key,
            command="submit_independent_review",
            request_fields=fields,
            mutate=mutate,
        )

    def record_promotion_decision(
        self,
        *,
        team_id: str,
        actor: Actor,
        idempotency_key: str,
        version_id: str,
        review_id: str,
        decision: str,
        reason: str = "",
        evidence_artifacts: Mapping[str, Any]
        | Sequence[Mapping[str, Any]]
        | None = None,
    ) -> dict[str, Any]:
        """记录科研负责人不可变决定；批准会使合格候选进入 ``qualified``。

        只有 ``Role.RESEARCH_LEAD`` 可调用，且负责人不得是候选创建者、训练执行者、
        评测者、报告提交者或评审者。``approved`` 要求绑定 ``passed`` 评审且不存在任何
        ``rejected`` 评审；``rejected`` 保留证据与原因并绝不改变有效版本指针。
        """
        team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        version = _clean_identifier(version_id, "version_id")
        review_id_value = _clean_identifier(review_id, "review_id")
        normalized_decision = _clean_identifier(decision, "decision").lower()
        if normalized_decision not in _DECISIONS:
            raise ResearchRegistryValidationError(
                f"decision 必须是 {sorted(_DECISIONS)} 之一"
            )
        normalized_reason = _clean_optional_text(reason, "reason")
        manifest = self._normalize_artifacts(
            evidence_artifacts,
            "evidence_artifacts",
            allow_empty=True,
        )
        manifest_hash = _canonical_digest(manifest)
        fields = {
            "versionId": version,
            "reviewId": review_id_value,
            "decision": normalized_decision,
            "reason": normalized_reason,
            "evidenceArtifacts": manifest,
        }

        def mutate(
            connection: sqlite3.Connection, context: RegistryContext
        ) -> dict[str, Any]:
            version_row = self._load_version(connection, team, version)
            if normalized_actor.role != Role.RESEARCH_LEAD.value:
                raise ResearchRegistryPermissionError(
                    "只有科研负责人可以记录晋级决定",
                    command="record_promotion_decision",
                    actor_id=normalized_actor.actor_id,
                    role=normalized_actor.role,
                    reason="role_not_allowed",
                )
            review = self._load_review(connection, team, review_id_value)
            if review["version_id"] != version:
                raise ResearchRegistryValidationError(
                    "晋级决定必须绑定当前候选版本的评审"
                )
            report = self._load_report(connection, team, review["evaluation_report_id"])
            existing = connection.execute(
                "SELECT decision_id FROM promotion_decisions "
                "WHERE team_id=? AND version_id=?",
                (team, version),
            ).fetchone()
            if existing is not None:
                raise ResearchRegistryConflictError(
                    "候选已有不可变的负责人决定", reason="duplicate_promotion_decision"
                )
            participants = {
                version_row["created_by"],
                version_row["training_executor_id"],
                report["evaluator_id"],
                report["submitted_by"],
                review["reviewer_id"],
            }
            if normalized_actor.actor_id in participants:
                raise ResearchRegistryPermissionError(
                    "负责人参与了候选创建、训练、评测或评审，不能自批晋级",
                    command="record_promotion_decision",
                    actor_id=normalized_actor.actor_id,
                    role=normalized_actor.role,
                    reason="decider_not_independent",
                )
            current_status = version_row["state_status"]
            if current_status in {"active", "superseded"}:
                raise ResearchRegistryIllegalTransitionError(
                    f"状态 {current_status} 不能记录晋级决定",
                    version_id=version,
                    current_status=current_status,
                    command="record_promotion_decision",
                )
            if normalized_decision == "approved":
                if current_status not in {"candidate", "qualified"}:
                    raise ResearchRegistryIllegalTransitionError(
                        f"状态 {current_status} 不能批准晋级",
                        version_id=version,
                        current_status=current_status,
                        command="record_promotion_decision",
                    )
                if review["verdict"] != "passed":
                    raise ResearchRegistryIllegalTransitionError(
                        "不能批准未通过独立评审的候选",
                        version_id=version,
                        current_status=current_status,
                        command="record_promotion_decision",
                        reason="review_not_passed",
                    )
                rejected = connection.execute(
                    "SELECT review_id FROM independence_reviews "
                    "WHERE team_id=? AND version_id=? AND verdict='rejected' LIMIT 1",
                    (team, version),
                ).fetchone()
                if rejected is not None:
                    raise ResearchRegistryIllegalTransitionError(
                        "存在 rejected 评审证据时不能批准晋级",
                        version_id=version,
                        current_status=current_status,
                        command="record_promotion_decision",
                        reason="rejected_review_exists",
                    )
            elif normalized_decision == "rejected" and current_status not in {
                "candidate",
                "qualified",
                "rejected",
            }:
                raise ResearchRegistryIllegalTransitionError(
                    f"状态 {current_status} 不能记录否决决定",
                    version_id=version,
                    current_status=current_status,
                    command="record_promotion_decision",
                )
            if manifest:
                self._verify_artifacts(manifest, "evidence_artifacts")
            decision_id = _new_id("dec")
            connection.execute(
                "INSERT INTO promotion_decisions ("
                "decision_id, team_id, version_id, model_id, review_id, decision, "
                "decided_by, decided_role, reason, evidence_manifest_json, "
                "evidence_manifest_sha256, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    decision_id,
                    team,
                    version,
                    version_row["model_id"],
                    review_id_value,
                    normalized_decision,
                    normalized_actor.actor_id,
                    normalized_actor.role,
                    normalized_reason,
                    _canonical_json(manifest),
                    manifest_hash,
                    context.occurred_at,
                ),
            )
            event_id = self._append_event(
                connection,
                context=context,
                aggregate_type="promotion_decision",
                aggregate_id=decision_id,
                event_type="promotion_decision.recorded",
                payload={
                    "decisionId": decision_id,
                    "versionId": version,
                    "reviewId": review_id_value,
                    "decision": normalized_decision,
                    "decidedBy": normalized_actor.actor_id,
                    "evidenceManifestSha256": manifest_hash,
                },
            )
            if normalized_decision == "approved" and current_status == "candidate":
                self._append_state_transition(
                    connection,
                    version_row=version_row,
                    target_status="qualified",
                    context=context,
                    reason="approved_by_research_lead",
                    event_id=event_id,
                )
            elif normalized_decision == "rejected" and current_status in {
                "candidate",
                "qualified",
            }:
                self._append_state_transition(
                    connection,
                    version_row=version_row,
                    target_status="rejected",
                    context=context,
                    reason="rejected_by_research_lead",
                    event_id=event_id,
                )
            return _decision_snapshot(self._load_decision(connection, team, version))

        return self._execute_write(
            team_id=team,
            actor=normalized_actor,
            idempotency_key=idempotency_key,
            command="record_promotion_decision",
            request_fields=fields,
            mutate=mutate,
        )

    # ------------------------------------------------------------------
    # 原子晋级与回退
    # ------------------------------------------------------------------

    def promote_candidate(
        self,
        *,
        team_id: str,
        model_id: str,
        version_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_active_version_id: str | None,
    ) -> dict[str, Any]:
        """原子切换模型唯一有效版本指针。

        在同一个 ``BEGIN IMMEDIATE`` 事务中复核 ``qualified`` 状态、通过评审、负责人
        批准、候选/报告/评审/决定全部文件哈希，并校验 ``expected_active_version_id``。
        旧有效版本标记为 ``superseded``，新版本标记为 ``active``；任一步失败或并发
        指针已变化时整体回滚，旧指针保持不变。
        """
        team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        model = _clean_identifier(model_id, "model_id")
        version = _clean_identifier(version_id, "version_id")
        expected_active = _clean_optional_identifier(
            expected_active_version_id, "expected_active_version_id"
        )
        fields = {
            "modelId": model,
            "versionId": version,
            "expectedActiveVersionId": expected_active,
        }

        def mutate(
            connection: sqlite3.Connection, context: RegistryContext
        ) -> dict[str, Any]:
            model_row = self._load_model(connection, team, model)
            version_row = self._load_version(connection, team, version)
            if version_row["model_id"] != model:
                raise ResearchRegistryValidationError("候选版本不属于指定模型")
            if normalized_actor.role != Role.RESEARCH_LEAD.value:
                raise ResearchRegistryPermissionError(
                    "只有科研负责人可以晋级候选",
                    command="promote_candidate",
                    actor_id=normalized_actor.actor_id,
                    role=normalized_actor.role,
                    reason="role_not_allowed",
                )
            participants = self._participants_for_version(connection, team, version_row)
            if normalized_actor.actor_id in participants:
                raise ResearchRegistryPermissionError(
                    "候选参与者不能自批晋级",
                    command="promote_candidate",
                    actor_id=normalized_actor.actor_id,
                    role=normalized_actor.role,
                    reason="decider_not_independent",
                )
            if version_row["state_status"] != "qualified":
                raise ResearchRegistryIllegalTransitionError(
                    f"只有 qualified 候选可以晋级，当前为 {version_row['state_status']}",
                    version_id=version,
                    current_status=version_row["state_status"],
                    command="promote_candidate",
                )
            decision, review, report = self._load_approved_evidence(
                connection,
                team_id=team,
                version_row=version_row,
                command="promote_candidate",
            )
            verified_paths = self._verify_evidence_files(
                version_row, decision, review, report
            )
            current_active = model_row["active_version_id"]
            if current_active != expected_active:
                raise ResearchRegistryActiveVersionConflictError(
                    "模型有效版本指针已变化: "
                    f"期望 {expected_active!r}，当前 {current_active!r}",
                    expected_active_version_id=expected_active,
                    current_active_version_id=current_active,
                )
            if current_active == version:
                raise ResearchRegistryConflictError(
                    "该版本已经是当前有效版本", reason="already_active"
                )
            event_id = self._append_event(
                connection,
                context=context,
                aggregate_type="model",
                aggregate_id=model,
                event_type="model.version_promoted",
                payload={
                    "modelId": model,
                    "versionId": version,
                    "previousActiveVersionId": current_active,
                    "reviewId": review["review_id"],
                    "decisionId": decision["decision_id"],
                    "reportId": report["report_id"],
                    "verifiedPaths": verified_paths,
                },
            )
            if current_active is not None:
                old_version = self._load_version(connection, team, current_active)
                if old_version["state_status"] != "active":
                    raise ResearchRegistryConflictError(
                        "模型指针与旧版本 active 状态不一致",
                        reason="pointer_state_mismatch",
                    )
                self._append_state_transition(
                    connection,
                    version_row=old_version,
                    target_status="superseded",
                    context=context,
                    reason="superseded_by_promotion",
                    event_id=event_id,
                )
            self._append_state_transition(
                connection,
                version_row=version_row,
                target_status="active",
                context=context,
                reason="promoted",
                event_id=event_id,
            )
            updated = connection.execute(
                "UPDATE models SET active_version_id=?, revision=revision+1, updated_at=? "
                "WHERE team_id=? AND model_id=? AND revision=? "
                "AND active_version_id IS ?",
                (
                    version,
                    context.occurred_at,
                    team,
                    model,
                    model_row["revision"],
                    current_active,
                ),
            )
            if updated.rowcount != 1:
                raise ResearchRegistryActiveVersionConflictError(
                    "模型指针更新时发生并发冲突",
                    expected_active_version_id=expected_active,
                    current_active_version_id=current_active,
                )
            return {
                "modelId": model,
                "activeVersionId": version,
                "previousActiveVersionId": current_active,
                "model": _model_snapshot(self._load_model(connection, team, model)),
                "version": _version_snapshot(
                    self._load_version(connection, team, version)
                ),
                "reviewId": review["review_id"],
                "decisionId": decision["decision_id"],
                "verifiedPaths": verified_paths,
            }

        return self._execute_write(
            team_id=team,
            actor=normalized_actor,
            idempotency_key=idempotency_key,
            command="promote_candidate",
            request_fields=fields,
            mutate=mutate,
        )

    def rollback_model_version(
        self,
        *,
        team_id: str,
        model_id: str,
        target_version_id: str,
        actor: Actor,
        idempotency_key: str,
        expected_active_version_id: str,
        reason: str,
    ) -> dict[str, Any]:
        """受权原子回退到历史合格版本。

        只有 ``Role.RESEARCH_LEAD`` 可调用。目标必须曾经取得合格的通过评审与负责人
        批准证据，且当前状态为 ``qualified`` 或 ``superseded``。事务内复核目标全部
        证据文件哈希和当前有效指针，成功后将原有效版本标为 ``superseded``、目标标为
        ``active``，并保留完整状态历史与审计事件。
        """
        team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        model = _clean_identifier(model_id, "model_id")
        target_version = _clean_identifier(target_version_id, "target_version_id")
        expected_active = _clean_identifier(
            expected_active_version_id, "expected_active_version_id"
        )
        rollback_reason = _clean_text(reason, "reason", max_length=4000)
        fields = {
            "modelId": model,
            "targetVersionId": target_version,
            "expectedActiveVersionId": expected_active,
            "reason": rollback_reason,
        }

        def mutate(
            connection: sqlite3.Connection, context: RegistryContext
        ) -> dict[str, Any]:
            model_row = self._load_model(connection, team, model)
            if normalized_actor.role != Role.RESEARCH_LEAD.value:
                raise ResearchRegistryPermissionError(
                    "只有科研负责人可以回退模型版本",
                    command="rollback_model_version",
                    actor_id=normalized_actor.actor_id,
                    role=normalized_actor.role,
                    reason="role_not_allowed",
                )
            current_active = model_row["active_version_id"]
            if current_active != expected_active:
                raise ResearchRegistryActiveVersionConflictError(
                    "模型有效版本指针已变化: "
                    f"期望 {expected_active!r}，当前 {current_active!r}",
                    expected_active_version_id=expected_active,
                    current_active_version_id=current_active,
                )
            if current_active is None:
                raise ResearchRegistryActiveVersionConflictError(
                    "模型没有可回退的当前有效版本",
                    expected_active_version_id=expected_active,
                    current_active_version_id=None,
                )
            target_row = self._load_version(connection, team, target_version)
            if target_row["model_id"] != model:
                raise ResearchRegistryValidationError("回退目标不属于指定模型")
            if target_version == current_active:
                raise ResearchRegistryConflictError(
                    "回退目标已经是当前有效版本", reason="already_active"
                )
            if target_row["state_status"] not in {"qualified", "superseded"}:
                raise ResearchRegistryIllegalTransitionError(
                    f"回退目标状态为 {target_row['state_status']}，不是历史合格版本",
                    version_id=target_version,
                    current_status=target_row["state_status"],
                    command="rollback_model_version",
                    reason="target_not_qualified",
                )
            qualified_history = connection.execute(
                "SELECT 1 FROM version_state_history "
                "WHERE team_id=? AND version_id=? AND status='qualified' LIMIT 1",
                (team, target_version),
            ).fetchone()
            if qualified_history is None:
                raise ResearchRegistryIllegalTransitionError(
                    "回退目标没有历史合格记录",
                    version_id=target_version,
                    current_status=target_row["state_status"],
                    command="rollback_model_version",
                    reason="target_not_qualified",
                )
            decision, review, report = self._load_approved_evidence(
                connection,
                team_id=team,
                version_row=target_row,
                command="rollback_model_version",
            )
            verified_paths = self._verify_evidence_files(
                target_row, decision, review, report
            )
            event_id = self._append_event(
                connection,
                context=context,
                aggregate_type="model",
                aggregate_id=model,
                event_type="model.version_rolled_back",
                payload={
                    "modelId": model,
                    "fromVersionId": current_active,
                    "toVersionId": target_version,
                    "reason": rollback_reason,
                    "verifiedPaths": verified_paths,
                },
            )
            current_row = self._load_version(connection, team, current_active)
            if current_row["state_status"] != "active":
                raise ResearchRegistryConflictError(
                    "模型指针与当前版本 active 状态不一致",
                    reason="pointer_state_mismatch",
                )
            self._append_state_transition(
                connection,
                version_row=current_row,
                target_status="superseded",
                context=context,
                reason=f"superseded_by_rollback:{rollback_reason}",
                event_id=event_id,
            )
            self._append_state_transition(
                connection,
                version_row=target_row,
                target_status="active",
                context=context,
                reason=f"rollback:{rollback_reason}",
                event_id=event_id,
            )
            updated = connection.execute(
                "UPDATE models SET active_version_id=?, revision=revision+1, updated_at=? "
                "WHERE team_id=? AND model_id=? AND revision=? "
                "AND active_version_id IS ?",
                (
                    target_version,
                    context.occurred_at,
                    team,
                    model,
                    model_row["revision"],
                    current_active,
                ),
            )
            if updated.rowcount != 1:
                raise ResearchRegistryActiveVersionConflictError(
                    "模型指针回退时发生并发冲突",
                    expected_active_version_id=expected_active,
                    current_active_version_id=current_active,
                )
            return {
                "modelId": model,
                "activeVersionId": target_version,
                "previousActiveVersionId": current_active,
                "reason": rollback_reason,
                "model": _model_snapshot(self._load_model(connection, team, model)),
                "version": _version_snapshot(
                    self._load_version(connection, team, target_version)
                ),
                "verifiedPaths": verified_paths,
            }

        return self._execute_write(
            team_id=team,
            actor=normalized_actor,
            idempotency_key=idempotency_key,
            command="rollback_model_version",
            request_fields=fields,
            mutate=mutate,
        )

    # ------------------------------------------------------------------
    # 读取入口
    # ------------------------------------------------------------------

    def get_model(self, *, team_id: str, model_id: str) -> dict[str, Any]:
        """读取模型及其当前唯一有效版本指针。"""
        team = _clean_identifier(team_id, "team_id")
        model = _clean_identifier(model_id, "model_id")
        connection = self._connect()
        try:
            self._assert_schema(connection)
            return _model_snapshot(self._load_model(connection, team, model))
        finally:
            connection.close()

    def get_version(self, *, team_id: str, version_id: str) -> dict[str, Any]:
        """读取不可变候选元数据与当前显式状态修订。"""
        team = _clean_identifier(team_id, "team_id")
        version = _clean_identifier(version_id, "version_id")
        connection = self._connect()
        try:
            self._assert_schema(connection)
            return _version_snapshot(self._load_version(connection, team, version))
        finally:
            connection.close()

    def get_active_version(
        self, *, team_id: str, model_id: str
    ) -> dict[str, Any] | None:
        """读取当前有效版本；尚未晋级时返回 ``None``。"""
        model = self.get_model(team_id=team_id, model_id=model_id)
        if model["activeVersionId"] is None:
            return None
        return self.get_version(
            team_id=model["teamId"], version_id=model["activeVersionId"]
        )

    def list_version_lineage(
        self, *, team_id: str, version_id: str
    ) -> list[dict[str, Any]]:
        """按根到叶顺序查询版本谱系，包含失败/拒绝版本本身。"""
        team = _clean_identifier(team_id, "team_id")
        current_id = _clean_identifier(version_id, "version_id")
        connection = self._connect()
        try:
            self._assert_schema(connection)
            lineage: list[dict[str, Any]] = []
            seen: set[str] = set()
            while current_id is not None:
                if current_id in seen:
                    raise ResearchRegistrySchemaError("版本谱系出现环")
                seen.add(current_id)
                row = self._load_version(connection, team, current_id)
                lineage.append(_version_snapshot(row))
                current_id = row["parent_version_id"]
            lineage.reverse()
            return lineage
        finally:
            connection.close()

    def list_version_history(
        self, *, team_id: str, version_id: str
    ) -> list[dict[str, Any]]:
        """查询不可变的版本状态迁移历史。"""
        team = _clean_identifier(team_id, "team_id")
        version = _clean_identifier(version_id, "version_id")
        connection = self._connect()
        try:
            self._assert_schema(connection)
            self._load_version(connection, team, version)
            rows = connection.execute(
                "SELECT * FROM version_state_history "
                "WHERE team_id=? AND version_id=? ORDER BY revision ASC",
                (team, version),
            ).fetchall()
            return [
                {
                    "revision": row["revision"],
                    "status": row["status"],
                    "actorId": row["actor_id"],
                    "actorRole": row["actor_role"],
                    "reason": row["reason"],
                    "eventId": row["event_id"],
                    "occurredAt": row["occurred_at"],
                }
                for row in rows
            ]
        finally:
            connection.close()

    def get_evaluation_report(self, *, team_id: str, report_id: str) -> dict[str, Any]:
        """读取不可变独立评测报告。"""
        team = _clean_identifier(team_id, "team_id")
        report = _clean_identifier(report_id, "report_id")
        connection = self._connect()
        try:
            self._assert_schema(connection)
            return _report_snapshot(self._load_report(connection, team, report))
        finally:
            connection.close()

    def get_review(self, *, team_id: str, review_id: str) -> dict[str, Any]:
        """读取不可变独立评审记录。"""
        team = _clean_identifier(team_id, "team_id")
        review = _clean_identifier(review_id, "review_id")
        connection = self._connect()
        try:
            self._assert_schema(connection)
            return _review_snapshot(self._load_review(connection, team, review))
        finally:
            connection.close()

    def get_promotion_decision(
        self, *, team_id: str, version_id: str
    ) -> dict[str, Any]:
        """读取候选唯一的不可变负责人决定。"""
        team = _clean_identifier(team_id, "team_id")
        version = _clean_identifier(version_id, "version_id")
        connection = self._connect()
        try:
            self._assert_schema(connection)
            return _decision_snapshot(self._load_decision(connection, team, version))
        finally:
            connection.close()

    def list_events(
        self,
        *,
        team_id: str,
        aggregate_type: str | None = None,
        aggregate_id: str | None = None,
        event_type: str | None = None,
        after_sequence: int = 0,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """按团队与可选聚合过滤读取不可变审计事件。"""
        team = _clean_identifier(team_id, "team_id")
        after = _clean_non_negative_int(after_sequence, "after_sequence")
        page_size = _clean_limit(limit, maximum=MAX_EVENT_PAGE_SIZE)
        clauses = ["team_id=?", "sequence>?"]
        params: list[Any] = [team, after]
        if aggregate_type is not None:
            clauses.append("aggregate_type=?")
            params.append(_clean_identifier(aggregate_type, "aggregate_type"))
        if aggregate_id is not None:
            clauses.append("aggregate_id=?")
            params.append(_clean_identifier(aggregate_id, "aggregate_id"))
        if event_type is not None:
            clauses.append("event_type=?")
            params.append(_clean_identifier(event_type, "event_type"))
        params.append(page_size)
        connection = self._connect()
        try:
            self._assert_schema(connection)
            rows = connection.execute(
                "SELECT * FROM registry_events WHERE "
                + " AND ".join(clauses)
                + " ORDER BY sequence ASC LIMIT ?",
                tuple(params),
            ).fetchall()
            return [_event_snapshot(row) for row in rows]
        finally:
            connection.close()
