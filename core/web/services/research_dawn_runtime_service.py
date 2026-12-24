"""R4 长期常驻 Dawn 运行时的持久化控制面服务。

该模块只使用 SQLite 与 Python 标准库，提供可由 HTTP 路由薄层接入的领域 API：

* 运行时登记、期望有效版本与已加载版本的分离记录。
* 每个 runtime 唯一的独占租约，使用单调递增 fencing epoch 拒绝迟到写入。
* 断线本地事件缓冲的幂等追加、ack cursor、缺失区间与重放读取。
* 按窗口合并的标量遥测聚合，拒绝张量和无界原语对象。
* 受控 root 下的周期检查点清单、完整性复核与安全保留/GC。
* 睡眠输出信号边界与 adopted/rejected 决议，支持重启后继续处理。

所有团队的运行时对象、事件、租约和检查点都按 team_id 隔离。数据库使用 WAL、
外键和显式事务；所有时间通过可注入 clock 提供。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import stat
import types
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, Self

SCHEMA_VERSION = 5
MAX_EVENT_PAGE_SIZE = 500
MAX_SEMANTIC_BYTES = 16_384
MAX_SEMANTIC_SCALARS = 128
MAX_SEMANTIC_DEPTH = 6
MAX_SEMANTIC_STRING = 2048
MAX_MANIFEST_BYTES = 65_536
MAX_INT64 = 2**63 - 1
MAX_ISO_TIME_MS = 253_402_300_799_000
_WINDOWS_REPARSE_POINT_ATTRIBUTE = 0x400

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_COMPATIBILITY_FIELDS = (
    "architecture_version",
    "state_shape",
    "tokenizer",
    "template",
    "kv_semantics",
    "runtime_protocol",
)
_TENSOR_MODULE_PREFIXES = frozenset(
    {"torch", "numpy", "tensorflow", "jax", "cupy", "paddle", "mindspore"}
)
_FORBIDDEN_HEAVY_KEYS = frozenset(
    {
        "tensor",
        "tensors",
        "neurontensor",
        "neurontensors",
        "neuraltensor",
        "neuraltensors",
        "weights",
        "activations",
        "logits",
        "statevector",
        "fullstate",
        "pertickstate",
        "neuralstate",
        "neuronstate",
        "hiddenstate",
        "kvcache",
        "primitives",
        "rawprimitives",
    }
)


@dataclass(frozen=True, slots=True)
class DawnCompatibilityManifest:
    """运行时与检查点共用的最小兼容清单。"""

    architecture_version: str
    state_shape: Any
    tokenizer: Any
    template: Any
    kv_semantics: Any
    runtime_protocol: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "architecture_version": self.architecture_version,
            "state_shape": self.state_shape,
            "tokenizer": self.tokenizer,
            "template": self.template,
            "kv_semantics": self.kv_semantics,
            "runtime_protocol": self.runtime_protocol,
        }


@dataclass(frozen=True, slots=True)
class DawnCheckpointManifest:
    """登记检查点所需的不可变清单。"""

    checkpoint_id: str
    relative_path: str
    sha256: str
    size_bytes: int
    runtime_generation: int
    parameter_epoch: int
    session_revision: int
    loaded_version: str
    compatibility_manifest: DawnCompatibilityManifest | Mapping[str, Any]
    artifact_digest: str | None = None


@dataclass(frozen=True, slots=True)
class DawnCheckpointRetentionPolicy:
    """检查点 GC 的保守保留策略。"""

    keep_latest: int = 1
    min_age_ms: int = 0


@dataclass(frozen=True, slots=True)
class DawnRuntimeSnapshot:
    team_id: str
    runtime_id: str
    model_id: str
    desired_active_version: str
    loaded_version: str | None
    desired_matches_loaded: bool
    compatibility_manifest: DawnCompatibilityManifest
    loaded_compatibility_manifest: DawnCompatibilityManifest | None
    parameter_epoch: int
    runtime_generation: int
    status: str
    active_sleep_decision_id: str | None
    current_checkpoint_id: str | None
    revision: int
    fencing_epoch: int
    created_at: str
    updated_at: str
    loaded_artifact_digest: str | None = None
    safety_state: str = "ready"
    safety_reason: str | None = None


@dataclass(frozen=True, slots=True)
class DawnLeaseSnapshot:
    team_id: str
    runtime_id: str
    lease_id: str
    holder_id: str
    fencing_epoch: int
    ttl_ms: int
    acquired_at_ms: int
    expires_at_ms: int
    last_heartbeat_at_ms: int
    ended_at_ms: int | None
    end_reason: str | None
    active: bool
    acquired_at: str
    expires_at: str
    last_heartbeat_at: str


@dataclass(frozen=True, slots=True)
class DawnSequenceRange:
    start_sequence: int
    end_sequence: int


@dataclass(frozen=True, slots=True)
class DawnObservationSnapshot:
    team_id: str
    runtime_id: str
    holder_id: str
    local_sequence: int
    event_id: str
    idempotency_key: str
    event_type: str
    payload: Any
    request_digest: str
    captured_at: str
    received_at: str
    fencing_epoch: int


@dataclass(frozen=True, slots=True)
class DawnAckCursorSnapshot:
    team_id: str
    runtime_id: str
    holder_id: str
    acked_sequence: int
    updated_at: str
    lease_id: str
    fencing_epoch: int


@dataclass(frozen=True, slots=True)
class DawnReplayBatch:
    team_id: str
    runtime_id: str
    holder_id: str
    after_sequence: int
    through_sequence: int
    ack_cursor: DawnAckCursorSnapshot | None
    observations: tuple[DawnObservationSnapshot, ...]
    missing_ranges: tuple[DawnSequenceRange, ...]
    next_after_sequence: int
    has_more: bool


@dataclass(frozen=True, slots=True)
class DawnTelemetryAggregate:
    team_id: str
    runtime_id: str
    bucket_start_ms: int
    bucket_end_ms: int
    batch_count: int
    ticks: int
    neural_updates: int
    nanbeige_calls: int
    sleep_requests: int
    errors: int
    latency_ms_sum: float
    latency_ms_max: float
    checkpoint_count: int
    updated_at: str


@dataclass(frozen=True, slots=True)
class DawnCheckpointSnapshot:
    team_id: str
    runtime_id: str
    checkpoint_id: str
    relative_path: str
    sha256: str
    size_bytes: int
    runtime_generation: int
    parameter_epoch: int
    session_revision: int
    loaded_version: str
    compatibility_manifest: DawnCompatibilityManifest
    pinned: bool
    recovery_pending: bool
    created_at: str
    created_at_ms: int
    registered_by: str
    holder_id: str
    lease_id: str
    fencing_epoch: int
    registration_token: str = ""
    registration_generation: int = 0
    artifact_digest: str | None = None


@dataclass(frozen=True, slots=True)
class DawnKeptCheckpoint:
    checkpoint_id: str
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DawnCheckpointGcResult:
    deleted_checkpoint_ids: tuple[str, ...]
    kept: tuple[DawnKeptCheckpoint, ...]
    orphaned_files: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DawnSleepRequestSnapshot:
    team_id: str
    runtime_id: str
    decision_id: str
    base_parameter_epoch: int
    source_revision: int
    evidence: Any
    status: str
    requested_by: str
    request_holder_id: str
    request_lease_id: str
    request_fencing_epoch: int
    created_at: str
    request_digest: str
    resolved_at: str | None
    resolved_holder_id: str | None
    resolved_fencing_epoch: int | None
    resolution_checkpoint_id: str | None
    new_runtime_generation: int | None
    new_parameter_epoch: int | None
    reason: str | None
    adoption_state: str = "none"
    adoption_checkpoint_id: str | None = None
    adoption_runtime_generation: int | None = None
    adoption_parameter_epoch: int | None = None
    adoption_receipt_id: str | None = None
    adoption_reason: str | None = None
    adoption_attempt_id: str | None = None
    adoption_attempt_generation: int | None = None
    recovery_state: str | None = None
    recovery_required_action: str | None = None
    recovery_confirmed_outcome: str | None = None
    recovery_receipt_id: str | None = None
    adoption_artifact_digest: str | None = None


@dataclass(frozen=True, slots=True)
class DawnSleepAdoptionReceipt:
    """运行实例在真实加载完成后提交给控制面的围栏回执。"""

    receipt_id: str
    attempt_id: str
    decision_id: str
    checkpoint_id: str
    runtime_generation: int
    parameter_epoch: int
    loaded_version: str
    checkpoint_sha256: str
    artifact_digest: str | None = None


@dataclass(frozen=True, slots=True)
class DawnSleepRecoveryReceipt:
    """加载被拒绝后，运行实例确认仍在旧模型或已恢复旧模型的围栏回执。"""

    receipt_id: str
    decision_id: str
    attempt_id: str
    outcome: str
    loaded_version: str | None
    runtime_generation: int
    parameter_epoch: int
    artifact_digest: str | None = None
    checkpoint_id: str | None = None
    checkpoint_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class DawnCheckpointGenerationGrant:
    """服务签发且持久化的睡眠候选生成绑定，登记时必须原样提交 seal。"""

    grant_id: str
    team_id: str
    runtime_id: str
    decision_id: str
    request_digest: str
    source_revision: int
    checkpoint_id: str
    created_at: str


@dataclass(frozen=True, slots=True)
class DawnRuntimeActivationReceipt:
    """隔离 runtime 重新加载或恢复旧模型成功后提交的围栏回执。"""

    receipt_id: str
    attempt_id: str
    loaded_version: str
    runtime_generation: int
    parameter_epoch: int
    artifact_digest: str | None


@dataclass(frozen=True, slots=True)
class DawnRuntimeIsolationSnapshot:
    team_id: str
    runtime_id: str
    reason: str
    state: str
    legacy_status: str
    legacy_loaded_version: str | None
    legacy_runtime_generation: int
    legacy_parameter_epoch: int
    legacy_active_sleep_decision_id: str | None
    attempt_generation: int
    current_attempt_id: str | None
    created_at: str
    cleared_at: str | None
    legacy_loaded_artifact_digest: str | None = None


@dataclass(frozen=True, slots=True)
class DawnRuntimeActivationAttempt:
    team_id: str
    runtime_id: str
    attempt_generation: int
    attempt_id: str
    mode: str
    target_loaded_version: str
    target_loaded_manifest: DawnCompatibilityManifest
    target_loaded_artifact_digest: str | None
    target_runtime_generation: int
    target_parameter_epoch: int
    state: str
    started_at: str
    started_by: str
    started_holder_id: str
    started_lease_id: str
    started_fencing_epoch: int
    updated_at: str
    receipt_id: str | None = None
    confirmed_at: str | None = None
    failure_reason: str | None = None


@dataclass(frozen=True, slots=True)
class _VerifiedCheckpointFile:
    path: Path
    relative_path: str
    path_key: str
    device: int
    inode: int
    size_bytes: int
    mtime_ns: int
    sha256: str


@dataclass(frozen=True, slots=True)
class _VerifiedGcCheckpoint:
    checkpoint_key: tuple[str, str, str]
    registration_token: str
    registration_generation: int
    manifest_digest: str
    file: _VerifiedCheckpointFile


class DawnArtifactAuthorizer(Protocol):
    """可选的 R3 版本与模型产物授权窄接口，产品层按团队与模型注入。

    ``artifact_digest`` 始终是模型产物摘要，不是检查点文件 SHA-256。
    若实现还提供 ``authorize_artifact_guard(**kwargs)`` 上下文管理器，
    服务会在最终授权校验、R4 事务写入及提交期间保持该 guard；
    guard 应保证其覆盖期间对应的 R3 有效版本不会被撤销或切换。
    """

    def authorize_artifact(
        self,
        *,
        team_id: str,
        model_id: str,
        version_id: str,
        artifact_digest: str | None,
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class DawnHistoryEvent:
    sequence: int
    team_id: str
    runtime_id: str
    revision: int
    event_type: str
    status: str
    actor_id: str
    holder_id: str | None
    lease_id: str | None
    fencing_epoch: int | None
    details: Any
    occurred_at: str


@dataclass(frozen=True, slots=True)
class DawnAuditEvent:
    sequence: int
    team_id: str
    runtime_id: str
    command: str
    actor_id: str
    holder_id: str | None
    lease_id: str | None
    fencing_epoch: int | None
    details: Any
    occurred_at: str


class ResearchDawnRuntimeError(Exception):
    """Dawn 运行时控制面异常基类。"""


class ResearchDawnValidationError(ResearchDawnRuntimeError):
    """输入不满足控制面契约。"""


class ResearchDawnNotFoundError(ResearchDawnRuntimeError):
    """对象不存在或不属于当前团队。"""


class ResearchDawnSchemaError(ResearchDawnRuntimeError):
    """数据库模式版本或表结构不受支持。"""


class ResearchDawnStorageError(ResearchDawnRuntimeError):
    """数据库或检查点目录无法创建或访问。"""


class ResearchDawnConflictError(ResearchDawnRuntimeError):
    """状态、修订号或唯一性冲突。"""

    def __init__(self, message: str, *, reason: str = "conflict") -> None:
        super().__init__(message)
        self.reason = reason


class ResearchDawnIdempotencyConflictError(ResearchDawnConflictError):
    """同一幂等键或批次号被用于不同请求内容。"""

    def __init__(
        self,
        message: str,
        *,
        team_id: str,
        runtime_id: str,
        idempotency_key: str,
    ) -> None:
        super().__init__(message, reason="idempotency_conflict")
        self.team_id = team_id
        self.runtime_id = runtime_id
        self.idempotency_key = idempotency_key


class ResearchDawnLeaseError(ResearchDawnRuntimeError):
    """租约无效、过期、holder 不匹配或 fencing epoch 过期。"""

    def __init__(
        self,
        message: str,
        *,
        reason: str,
        runtime_id: str,
        fencing_epoch: int | None = None,
        current_epoch: int | None = None,
        end_reason: str | None = None,
        observed_expiration_ms: int | None = None,
        team_id: str | None = None,
        lease_id: str | None = None,
        expiration_recorded: bool = False,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.runtime_id = runtime_id
        self.fencing_epoch = fencing_epoch
        self.current_epoch = current_epoch
        self.end_reason = end_reason
        self.observed_expiration_ms = observed_expiration_ms
        self.team_id = team_id
        self.lease_id = lease_id
        self.expiration_recorded = expiration_recorded


class ResearchDawnCompatibilityError(ResearchDawnValidationError):
    """运行时协议、架构、状态形状或 tokenizer 等维度不兼容。"""

    def __init__(self, message: str, *, mismatched_fields: tuple[str, ...]) -> None:
        super().__init__(message)
        self.mismatched_fields = mismatched_fields


class ResearchDawnPayloadError(ResearchDawnValidationError):
    """载荷包含张量、完整逐拍状态或超过语义事件大小上限。"""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class ResearchDawnTelemetryError(ResearchDawnValidationError):
    """遥测字段不是有限标量计数，或包含禁止的大对象。"""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class ResearchDawnCheckpointError(ResearchDawnValidationError):
    """检查点路径越界、不是普通文件、大小或哈希不匹配。"""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class ResearchDawnCheckpointConflictError(ResearchDawnConflictError):
    """检查点身份相同但哈希或清单不同。"""


class ResearchDawnRetentionError(ResearchDawnRuntimeError):
    """检查点清理预检、文件移动或一致性恢复失败。"""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class ResearchDawnSleepError(ResearchDawnConflictError):
    """睡眠状态或决议不满足边界，或睡眠期间拒绝旧写入。"""

    def __init__(
        self,
        message: str,
        *,
        reason: str,
        runtime_id: str | None = None,
        decision_id: str | None = None,
    ) -> None:
        super().__init__(message, reason=reason)
        self.runtime_id = runtime_id
        self.decision_id = decision_id


class ResearchDawnArtifactAuthorizationError(ResearchDawnRuntimeError):
    """注入的 R3 授权回调拒绝版本或产物摘要。"""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "artifact_not_authorized",
        team_id: str | None = None,
        version_id: str | None = None,
        artifact_digest: str | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.team_id = team_id
        self.version_id = version_id
        self.artifact_digest = artifact_digest


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _sqlite_int64(value: int) -> int:
    """把 Windows 上可能超过有符号 64 位的文件标识映射为稳定 SQLite 整数。"""

    unsigned = int(value) & ((1 << 64) - 1)
    return unsigned - (1 << 64) if unsigned >= (1 << 63) else unsigned


def _clean_identifier(value: Any, field: str, *, max_length: int = 128) -> str:
    if not isinstance(value, str):
        raise ResearchDawnValidationError(f"{field} 必须是字符串")
    cleaned = value.strip()
    if not cleaned:
        raise ResearchDawnValidationError(f"{field} 不能为空")
    if len(cleaned) > max_length:
        raise ResearchDawnValidationError(f"{field} 超过长度上限 {max_length}")
    if any(ord(char) < 32 or ord(char) == 127 for char in cleaned):
        raise ResearchDawnValidationError(f"{field} 不能包含控制字符")
    return cleaned


def _clean_optional_identifier(value: Any, field: str) -> str | None:
    if value is None:
        return None
    return _clean_identifier(value, field)


def _clean_text(value: Any, field: str, *, max_length: int = 4000) -> str:
    if not isinstance(value, str):
        raise ResearchDawnValidationError(f"{field} 必须是字符串")
    cleaned = value.strip()
    if not cleaned:
        raise ResearchDawnValidationError(f"{field} 不能为空")
    if len(cleaned) > max_length:
        raise ResearchDawnValidationError(f"{field} 超过长度上限 {max_length}")
    return cleaned


def _clean_optional_text(
    value: Any, field: str, *, max_length: int = 2000
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ResearchDawnValidationError(f"{field} 必须是字符串或 null")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise ResearchDawnValidationError(f"{field} 超过长度上限 {max_length}")
    return cleaned


def _clean_non_negative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ResearchDawnValidationError(f"{field} 必须是非负整数")
    if value > MAX_INT64:
        raise ResearchDawnValidationError(f"{field} 超出 64 位整数范围")
    return value


def _clean_positive_int(value: Any, field: str) -> int:
    cleaned = _clean_non_negative_int(value, field)
    if cleaned < 1:
        raise ResearchDawnValidationError(f"{field} 必须大于 0")
    return cleaned


def _clean_limit(value: Any, *, maximum: int = MAX_EVENT_PAGE_SIZE) -> int:
    limit = _clean_positive_int(value, "limit")
    if limit > maximum:
        raise ResearchDawnValidationError(f"limit 必须在 1 到 {maximum} 之间")
    return limit


def _normalize_sha256(value: Any, field: str = "sha256") -> str:
    if not isinstance(value, str):
        raise ResearchDawnValidationError(f"{field} 必须是 SHA-256 字符串")
    normalized = value.strip().lower()
    if not _SHA256_RE.fullmatch(normalized):
        raise ResearchDawnValidationError(f"{field} 必须是 64 位 SHA-256")
    return normalized


def _canonicalize(value: Any, *, path: str = "value", depth: int = 0) -> Any:
    if depth > 48:
        raise ResearchDawnValidationError(f"{path} 嵌套过深")
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        if value > MAX_INT64 or value < -MAX_INT64:
            raise ResearchDawnValidationError(f"{path} 超出 64 位整数范围")
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ResearchDawnValidationError(f"{path} 必须是有限数值")
        return value
    if isinstance(value, (list, tuple)):
        return [
            _canonicalize(item, path=f"{path}[{index}]", depth=depth + 1)
            for index, item in enumerate(value)
        ]
    if isinstance(value, Mapping):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ResearchDawnValidationError(f"{path} 的对象键必须是字符串")
            if not key or len(key) > 128:
                raise ResearchDawnValidationError(f"{path} 的对象键长度不合法")
            normalized[key] = _canonicalize(
                item, path=f"{path}.{key}", depth=depth + 1
            )
        return normalized
    raise ResearchDawnValidationError(f"{path} 不是可序列化 JSON 值")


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


def _format_time(epoch_ms: int) -> str:
    return (
        datetime.fromtimestamp(epoch_ms / 1000.0, UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _to_epoch_ms(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise ResearchDawnValidationError(f"{field} 时间格式不合法")
    if isinstance(value, int):
        if value < 0 or value > MAX_INT64:
            raise ResearchDawnValidationError(f"{field} 毫秒时间戳不合法")
        return value
    if isinstance(value, datetime):
        parsed = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return int(parsed.astimezone(UTC).timestamp() * 1000)
    if isinstance(value, str):
        normalized = value.strip()
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError as error:
            raise ResearchDawnValidationError(f"{field} 时间格式不合法") from error
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return int(parsed.astimezone(UTC).timestamp() * 1000)
    raise ResearchDawnValidationError(f"{field} 必须是毫秒整数、datetime 或 ISO 时间")


def _to_iso_time(value: Any, field: str) -> str:
    return _format_time(_to_epoch_ms(value, field))


def _is_tensor_like(value: Any) -> bool:
    value_type = type(value)
    module_root = value_type.__module__.split(".", 1)[0].lower()
    if module_root in _TENSOR_MODULE_PREFIXES:
        return True
    return "tensor" in value_type.__name__.lower() and not isinstance(
        value, (str, bytes, bytearray, list, tuple, dict)
    )


def _normalize_semantic_json(
    value: Any,
    field: str,
    *,
    max_bytes: int = MAX_SEMANTIC_BYTES,
    max_scalars: int = MAX_SEMANTIC_SCALARS,
    max_depth: int = MAX_SEMANTIC_DEPTH,
    max_string: int = MAX_SEMANTIC_STRING,
) -> Any:
    counter = [0]

    def walk(item: Any, path: str, depth: int) -> Any:
        if _is_tensor_like(item):
            raise ResearchDawnPayloadError(
                f"{path} 拒绝张量对象", reason="tensor_rejected"
            )
        if depth > max_depth:
            raise ResearchDawnPayloadError(
                f"{path} 超过语义 JSON 深度上限", reason="payload_too_large"
            )
        if item is None or isinstance(item, bool):
            counter[0] += 1
            if counter[0] > max_scalars:
                raise ResearchDawnPayloadError(
                    f"{field} 标量数量超过上限 {max_scalars}",
                    reason="payload_too_large",
                )
            return item
        if isinstance(item, str):
            if len(item) > max_string:
                raise ResearchDawnPayloadError(
                    f"{path} 字符串超过长度上限 {max_string}",
                    reason="payload_too_large",
                )
            counter[0] += 1
            if counter[0] > max_scalars:
                raise ResearchDawnPayloadError(
                    f"{field} 标量数量超过上限 {max_scalars}",
                    reason="payload_too_large",
                )
            return item
        if isinstance(item, int):
            if item > MAX_INT64 or item < -MAX_INT64:
                raise ResearchDawnPayloadError(
                    f"{path} 超出 64 位整数范围", reason="payload_too_large"
                )
            counter[0] += 1
            if counter[0] > max_scalars:
                raise ResearchDawnPayloadError(
                    f"{field} 标量数量超过上限 {max_scalars}",
                    reason="payload_too_large",
                )
            return item
        if isinstance(item, float):
            if not math.isfinite(item):
                raise ResearchDawnPayloadError(
                    f"{path} 必须是有限数值", reason="payload_too_large"
                )
            counter[0] += 1
            if counter[0] > max_scalars:
                raise ResearchDawnPayloadError(
                    f"{field} 标量数量超过上限 {max_scalars}",
                    reason="payload_too_large",
                )
            return item
        if isinstance(item, (list, tuple)):
            return [
                walk(entry, f"{path}[{index}]", depth + 1)
                for index, entry in enumerate(item)
            ]
        if isinstance(item, Mapping):
            normalized: dict[str, Any] = {}
            for key, entry in item.items():
                if not isinstance(key, str):
                    raise ResearchDawnPayloadError(
                        f"{path} 的键必须是字符串", reason="payload_too_large"
                    )
                if not key or len(key) > 128:
                    raise ResearchDawnPayloadError(
                        f"{path} 的对象键长度不合法", reason="payload_too_large"
                    )
                compact_key = re.sub(r"[^a-z0-9]", "", key.lower())
                if compact_key in _FORBIDDEN_HEAVY_KEYS:
                    raise ResearchDawnPayloadError(
                        f"{path}.{key} 禁止写入张量或完整状态",
                        reason="full_state_rejected",
                    )
                normalized[key] = walk(entry, f"{path}.{key}", depth + 1)
            return normalized
        raise ResearchDawnPayloadError(
            f"{path} 不是允许的语义 JSON 原语", reason="unsupported_object"
        )

    normalized = walk(value, field, 0)
    encoded = json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    if len(encoded.encode("utf-8")) > max_bytes:
        raise ResearchDawnPayloadError(
            f"{field} 超过字节上限 {max_bytes}", reason="payload_too_large"
        )
    return normalized


def _normalize_manifest(
    value: DawnCompatibilityManifest | Mapping[str, Any], field: str
) -> DawnCompatibilityManifest:
    if isinstance(value, DawnCompatibilityManifest):
        raw: Mapping[str, Any] = value.as_dict()
    elif isinstance(value, Mapping):
        raw = value
    else:
        raise ResearchDawnValidationError(
            f"{field} 必须是 DawnCompatibilityManifest 或对象"
        )
    missing = [key for key in _COMPATIBILITY_FIELDS if key not in raw]
    if missing:
        raise ResearchDawnValidationError(f"{field} 缺少兼容维度: {missing}")
    unknown = set(raw) - set(_COMPATIBILITY_FIELDS)
    if unknown:
        raise ResearchDawnValidationError(
            f"{field} 含未知兼容维度: {sorted(unknown)}"
        )
    architecture_version = _clean_identifier(
        raw["architecture_version"], f"{field}.architecture_version", max_length=128
    )
    runtime_protocol = _clean_identifier(
        raw["runtime_protocol"], f"{field}.runtime_protocol", max_length=128
    )
    normalized_values: dict[str, Any] = {}
    for key in ("state_shape", "tokenizer", "template", "kv_semantics"):
        normalized = _canonicalize(raw[key], path=f"{field}.{key}")
        if normalized is None or normalized == "" or normalized == {} or normalized == []:
            raise ResearchDawnValidationError(f"{field}.{key} 不能为空")
        normalized_values[key] = normalized
    manifest = DawnCompatibilityManifest(
        architecture_version=architecture_version,
        state_shape=normalized_values["state_shape"],
        tokenizer=normalized_values["tokenizer"],
        template=normalized_values["template"],
        kv_semantics=normalized_values["kv_semantics"],
        runtime_protocol=runtime_protocol,
    )
    encoded = _canonical_json(manifest.as_dict())
    if len(encoded.encode("utf-8")) > MAX_MANIFEST_BYTES:
        raise ResearchDawnValidationError(f"{field} 超过大小上限")
    return manifest


def _manifest_from_json(raw: str | None) -> DawnCompatibilityManifest | None:
    if raw is None:
        return None
    payload = json.loads(raw)
    return _normalize_manifest(payload, "stored_manifest")


def _mismatched_compatibility_fields(
    expected: DawnCompatibilityManifest, actual: DawnCompatibilityManifest
) -> tuple[str, ...]:
    expected_dict = expected.as_dict()
    actual_dict = actual.as_dict()
    mismatches = [
        key
        for key in _COMPATIBILITY_FIELDS
        if _canonical_json(expected_dict[key]) != _canonical_json(actual_dict[key])
    ]
    return tuple(mismatches)


def _assert_compatible(
    expected: DawnCompatibilityManifest, actual: DawnCompatibilityManifest
) -> None:
    mismatched = _mismatched_compatibility_fields(expected, actual)
    if mismatched:
        raise ResearchDawnCompatibilityError(
            f"兼容清单不一致: {', '.join(mismatched)}",
            mismatched_fields=mismatched,
        )


def _clean_relative_checkpoint_path(value: Any) -> str:
    if not isinstance(value, str):
        raise ResearchDawnCheckpointError(
            "relative_path 必须是字符串", reason="path_invalid"
        )
    normalized = value.strip().replace("\\", "/")
    if not normalized:
        raise ResearchDawnCheckpointError(
            "relative_path 不能为空", reason="path_invalid"
        )
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ResearchDawnCheckpointError(
            "relative_path 必须是相对受控 root 的路径", reason="path_outside_root"
        )
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ResearchDawnCheckpointError(
            "relative_path 不能包含空段、'.' 或 '..'", reason="path_outside_root"
        )
    if any(any(ord(char) < 32 or ord(char) == 127 for char in part) for part in parts):
        raise ResearchDawnCheckpointError(
            "relative_path 不能包含控制字符", reason="path_invalid"
        )
    return "/".join(parts)


def _normalize_checkpoint_manifest(
    value: DawnCheckpointManifest | Mapping[str, Any]
) -> DawnCheckpointManifest:
    if isinstance(value, DawnCheckpointManifest):
        raw: Mapping[str, Any] = {
            "checkpoint_id": value.checkpoint_id,
            "relative_path": value.relative_path,
            "sha256": value.sha256,
            "size_bytes": value.size_bytes,
            "runtime_generation": value.runtime_generation,
            "parameter_epoch": value.parameter_epoch,
            "session_revision": value.session_revision,
            "loaded_version": value.loaded_version,
            "compatibility_manifest": value.compatibility_manifest,
            "artifact_digest": value.artifact_digest,
        }
    elif isinstance(value, Mapping):
        raw = value
    else:
        raise ResearchDawnValidationError(
            "manifest 必须是 DawnCheckpointManifest 或对象"
        )
    required = {
        "checkpoint_id",
        "relative_path",
        "sha256",
        "size_bytes",
        "runtime_generation",
        "parameter_epoch",
        "session_revision",
        "loaded_version",
        "compatibility_manifest",
    }
    missing = sorted(required - set(raw))
    if missing:
        raise ResearchDawnValidationError(f"manifest 缺少字段: {missing}")
    optional = {"artifact_digest"}
    unknown = sorted(set(raw) - required - optional)
    if unknown:
        raise ResearchDawnValidationError(f"manifest 含未知字段: {unknown}")
    return DawnCheckpointManifest(
        checkpoint_id=_clean_identifier(raw["checkpoint_id"], "checkpoint_id"),
        relative_path=_clean_relative_checkpoint_path(raw["relative_path"]),
        sha256=_normalize_sha256(raw["sha256"]),
        size_bytes=_clean_non_negative_int(raw["size_bytes"], "size_bytes"),
        runtime_generation=_clean_non_negative_int(
            raw["runtime_generation"], "runtime_generation"
        ),
        parameter_epoch=_clean_non_negative_int(
            raw["parameter_epoch"], "parameter_epoch"
        ),
        session_revision=_clean_non_negative_int(
            raw["session_revision"], "session_revision"
        ),
        loaded_version=_clean_identifier(raw["loaded_version"], "loaded_version"),
        compatibility_manifest=_normalize_manifest(
            raw["compatibility_manifest"], "manifest.compatibility_manifest"
        ),
        artifact_digest=(
            _normalize_sha256(raw["artifact_digest"], "manifest.artifact_digest")
            if raw.get("artifact_digest") is not None
            else None
        ),
    )


def _manifest_digest(
    manifest: DawnCheckpointManifest, *, include_artifact_digest: bool = True
) -> str:
    compatibility = manifest.compatibility_manifest
    if not isinstance(compatibility, DawnCompatibilityManifest):
        compatibility = _normalize_manifest(compatibility, "compatibility_manifest")
    payload: dict[str, Any] = {
        "checkpointId": manifest.checkpoint_id,
        "relativePath": manifest.relative_path,
        "sha256": manifest.sha256,
        "sizeBytes": manifest.size_bytes,
        "runtimeGeneration": manifest.runtime_generation,
        "parameterEpoch": manifest.parameter_epoch,
        "sessionRevision": manifest.session_revision,
        "loadedVersion": manifest.loaded_version,
        "compatibilityManifest": compatibility.as_dict(),
    }
    if include_artifact_digest and manifest.artifact_digest is not None:
        payload["artifactDigest"] = manifest.artifact_digest
    return _sha256_text(
        _canonical_json(payload)
    )


_SCHEMA_V1_STATEMENTS: list[str] = [
    """
    CREATE TABLE research_dawn_runtimes (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        model_id TEXT NOT NULL,
        desired_active_version TEXT NOT NULL,
        loaded_version TEXT,
        loaded_manifest_json TEXT,
        compatibility_manifest_json TEXT NOT NULL,
        compatibility_digest TEXT NOT NULL,
        parameter_epoch INTEGER NOT NULL CHECK (parameter_epoch >= 0),
        runtime_generation INTEGER NOT NULL CHECK (runtime_generation >= 0),
        status TEXT NOT NULL CHECK (status IN ('awake','consolidating')),
        active_sleep_decision_id TEXT,
        current_checkpoint_id TEXT,
        revision INTEGER NOT NULL CHECK (revision >= 1),
        fencing_epoch INTEGER NOT NULL DEFAULT 0 CHECK (fencing_epoch >= 0),
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (team_id, runtime_id)
    )
    """,
    "CREATE INDEX research_dawn_runtimes_status_idx ON research_dawn_runtimes (team_id, status, runtime_id)",
    """
    CREATE TRIGGER research_dawn_runtimes_no_delete
    BEFORE DELETE ON research_dawn_runtimes
    BEGIN SELECT RAISE(ABORT, 'runtime records are not deletable'); END
    """,
    """
    CREATE TRIGGER research_dawn_runtimes_immutable_identity
    BEFORE UPDATE ON research_dawn_runtimes
    WHEN NEW.team_id IS NOT OLD.team_id
      OR NEW.runtime_id IS NOT OLD.runtime_id
      OR NEW.model_id IS NOT OLD.model_id
      OR NEW.compatibility_manifest_json IS NOT OLD.compatibility_manifest_json
      OR NEW.compatibility_digest IS NOT OLD.compatibility_digest
      OR NEW.created_by IS NOT OLD.created_by
      OR NEW.created_at IS NOT OLD.created_at
    BEGIN SELECT RAISE(ABORT, 'runtime identity is immutable'); END
    """,
    """
    CREATE TABLE research_dawn_leases (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        lease_id TEXT NOT NULL,
        holder_id TEXT NOT NULL,
        fencing_epoch INTEGER NOT NULL CHECK (fencing_epoch > 0),
        ttl_ms INTEGER NOT NULL CHECK (ttl_ms > 0),
        acquired_at_ms INTEGER NOT NULL,
        expires_at_ms INTEGER NOT NULL,
        last_heartbeat_at_ms INTEGER NOT NULL,
        ended_at_ms INTEGER,
        end_reason TEXT,
        PRIMARY KEY (team_id, lease_id),
        UNIQUE (team_id, runtime_id, fencing_epoch),
        FOREIGN KEY (team_id, runtime_id)
            REFERENCES research_dawn_runtimes (team_id, runtime_id)
    )
    """,
    "CREATE INDEX research_dawn_leases_runtime_idx ON research_dawn_leases (team_id, runtime_id, fencing_epoch)",
    "CREATE UNIQUE INDEX research_dawn_leases_active_uidx ON research_dawn_leases (team_id, runtime_id) WHERE ended_at_ms IS NULL",
    """
    CREATE TRIGGER research_dawn_leases_no_delete
    BEFORE DELETE ON research_dawn_leases
    BEGIN SELECT RAISE(ABORT, 'lease history is immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_leases_immutable_identity
    BEFORE UPDATE ON research_dawn_leases
    WHEN NEW.team_id IS NOT OLD.team_id
      OR NEW.runtime_id IS NOT OLD.runtime_id
      OR NEW.lease_id IS NOT OLD.lease_id
      OR NEW.holder_id IS NOT OLD.holder_id
      OR NEW.fencing_epoch IS NOT OLD.fencing_epoch
      OR NEW.acquired_at_ms IS NOT OLD.acquired_at_ms
    BEGIN SELECT RAISE(ABORT, 'lease identity is immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_leases_terminal_immutable
    BEFORE UPDATE ON research_dawn_leases
    WHEN OLD.ended_at_ms IS NOT NULL
    BEGIN SELECT RAISE(ABORT, 'ended lease is immutable'); END
    """,
    """
    CREATE TABLE research_dawn_runtime_history (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        revision INTEGER NOT NULL,
        event_type TEXT NOT NULL,
        status TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        holder_id TEXT,
        lease_id TEXT,
        fencing_epoch INTEGER,
        details_json TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        FOREIGN KEY (team_id, runtime_id)
            REFERENCES research_dawn_runtimes (team_id, runtime_id)
    )
    """,
    "CREATE INDEX research_dawn_history_runtime_idx ON research_dawn_runtime_history (team_id, runtime_id, sequence)",
    """
    CREATE TRIGGER research_dawn_history_no_update
    BEFORE UPDATE ON research_dawn_runtime_history
    BEGIN SELECT RAISE(ABORT, 'runtime history is immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_history_no_delete
    BEFORE DELETE ON research_dawn_runtime_history
    BEGIN SELECT RAISE(ABORT, 'runtime history is immutable'); END
    """,
    """
    CREATE TABLE research_dawn_runtime_audit (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        command TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        holder_id TEXT,
        lease_id TEXT,
        fencing_epoch INTEGER,
        details_json TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        FOREIGN KEY (team_id, runtime_id)
            REFERENCES research_dawn_runtimes (team_id, runtime_id)
    )
    """,
    "CREATE INDEX research_dawn_audit_team_idx ON research_dawn_runtime_audit (team_id, sequence)",
    "CREATE INDEX research_dawn_audit_runtime_idx ON research_dawn_runtime_audit (team_id, runtime_id, sequence)",
    """
    CREATE TRIGGER research_dawn_audit_no_update
    BEFORE UPDATE ON research_dawn_runtime_audit
    BEGIN SELECT RAISE(ABORT, 'runtime audit is immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_audit_no_delete
    BEFORE DELETE ON research_dawn_runtime_audit
    BEGIN SELECT RAISE(ABORT, 'runtime audit is immutable'); END
    """,
    """
    CREATE TABLE research_dawn_observations (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        holder_id TEXT NOT NULL,
        local_sequence INTEGER NOT NULL CHECK (local_sequence > 0),
        event_id TEXT NOT NULL,
        idempotency_key TEXT NOT NULL,
        event_type TEXT NOT NULL,
        payload_json TEXT NOT NULL CHECK (length(payload_json) <= 16384),
        request_digest TEXT NOT NULL,
        captured_at TEXT NOT NULL,
        received_at TEXT NOT NULL,
        fencing_epoch INTEGER NOT NULL CHECK (fencing_epoch > 0),
        PRIMARY KEY (team_id, runtime_id, holder_id, local_sequence),
        UNIQUE (team_id, runtime_id, holder_id, idempotency_key),
        FOREIGN KEY (team_id, runtime_id)
            REFERENCES research_dawn_runtimes (team_id, runtime_id)
    )
    """,
    "CREATE INDEX research_dawn_observations_runtime_idx ON research_dawn_observations (team_id, runtime_id, holder_id, local_sequence)",
    """
    CREATE TRIGGER research_dawn_observations_no_update
    BEFORE UPDATE ON research_dawn_observations
    BEGIN SELECT RAISE(ABORT, 'observation records are immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_observations_no_delete
    BEFORE DELETE ON research_dawn_observations
    BEGIN SELECT RAISE(ABORT, 'observation records are immutable'); END
    """,
    """
    CREATE TABLE research_dawn_ack_cursors (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        holder_id TEXT NOT NULL,
        acked_sequence INTEGER NOT NULL CHECK (acked_sequence >= 0),
        updated_at TEXT NOT NULL,
        lease_id TEXT NOT NULL,
        fencing_epoch INTEGER NOT NULL CHECK (fencing_epoch > 0),
        PRIMARY KEY (team_id, runtime_id, holder_id),
        FOREIGN KEY (team_id, runtime_id)
            REFERENCES research_dawn_runtimes (team_id, runtime_id)
    )
    """,
    """
    CREATE TABLE research_dawn_telemetry_batches (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        batch_id TEXT NOT NULL,
        bucket_start_ms INTEGER NOT NULL,
        bucket_end_ms INTEGER NOT NULL,
        request_digest TEXT NOT NULL,
        holder_id TEXT NOT NULL,
        lease_id TEXT NOT NULL,
        fencing_epoch INTEGER NOT NULL,
        received_at TEXT NOT NULL,
        PRIMARY KEY (team_id, runtime_id, batch_id),
        FOREIGN KEY (team_id, runtime_id)
            REFERENCES research_dawn_runtimes (team_id, runtime_id)
    )
    """,
    "CREATE INDEX research_dawn_telemetry_batches_bucket_idx ON research_dawn_telemetry_batches (team_id, runtime_id, bucket_start_ms, bucket_end_ms)",
    """
    CREATE TRIGGER research_dawn_telemetry_batches_no_update
    BEFORE UPDATE ON research_dawn_telemetry_batches
    BEGIN SELECT RAISE(ABORT, 'telemetry batches are immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_telemetry_batches_no_delete
    BEFORE DELETE ON research_dawn_telemetry_batches
    BEGIN SELECT RAISE(ABORT, 'telemetry batches are immutable'); END
    """,
    """
    CREATE TABLE research_dawn_telemetry_aggregates (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        bucket_start_ms INTEGER NOT NULL,
        bucket_end_ms INTEGER NOT NULL,
        batch_count INTEGER NOT NULL CHECK (batch_count >= 0),
        ticks INTEGER NOT NULL CHECK (ticks >= 0),
        neural_updates INTEGER NOT NULL CHECK (neural_updates >= 0),
        nanbeige_calls INTEGER NOT NULL CHECK (nanbeige_calls >= 0),
        sleep_requests INTEGER NOT NULL CHECK (sleep_requests >= 0),
        errors INTEGER NOT NULL CHECK (errors >= 0),
        latency_ms_sum REAL NOT NULL CHECK (latency_ms_sum >= 0),
        latency_ms_max REAL NOT NULL CHECK (latency_ms_max >= 0),
        checkpoint_count INTEGER NOT NULL CHECK (checkpoint_count >= 0),
        updated_at TEXT NOT NULL,
        PRIMARY KEY (team_id, runtime_id, bucket_start_ms, bucket_end_ms),
        FOREIGN KEY (team_id, runtime_id)
            REFERENCES research_dawn_runtimes (team_id, runtime_id)
    )
    """,
    """
    CREATE TABLE research_dawn_checkpoints (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        checkpoint_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
        runtime_generation INTEGER NOT NULL CHECK (runtime_generation >= 0),
        parameter_epoch INTEGER NOT NULL CHECK (parameter_epoch >= 0),
        session_revision INTEGER NOT NULL CHECK (session_revision >= 0),
        loaded_version TEXT NOT NULL,
        compatibility_manifest_json TEXT NOT NULL,
        manifest_digest TEXT NOT NULL,
        created_at TEXT NOT NULL,
        created_at_ms INTEGER NOT NULL,
        registered_by TEXT NOT NULL,
        holder_id TEXT NOT NULL,
        lease_id TEXT NOT NULL,
        fencing_epoch INTEGER NOT NULL,
        PRIMARY KEY (team_id, runtime_id, checkpoint_id),
        FOREIGN KEY (team_id, runtime_id)
            REFERENCES research_dawn_runtimes (team_id, runtime_id)
    )
    """,
    "CREATE INDEX research_dawn_checkpoints_runtime_idx ON research_dawn_checkpoints (team_id, runtime_id, created_at_ms)",
    """
    CREATE TRIGGER research_dawn_checkpoints_immutable
    BEFORE UPDATE ON research_dawn_checkpoints
    BEGIN SELECT RAISE(ABORT, 'checkpoint manifest is immutable'); END
    """,
    """
    CREATE TABLE research_dawn_checkpoint_pins (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        checkpoint_id TEXT NOT NULL,
        pinned_by TEXT NOT NULL,
        pinned_at TEXT NOT NULL,
        reason TEXT,
        PRIMARY KEY (team_id, runtime_id, checkpoint_id),
        FOREIGN KEY (team_id, runtime_id, checkpoint_id)
            REFERENCES research_dawn_checkpoints (team_id, runtime_id, checkpoint_id)
            ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE research_dawn_recovery_references (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        decision_id TEXT NOT NULL,
        checkpoint_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (team_id, runtime_id, decision_id, checkpoint_id),
        FOREIGN KEY (team_id, runtime_id, checkpoint_id)
            REFERENCES research_dawn_checkpoints (team_id, runtime_id, checkpoint_id)
            ON DELETE RESTRICT
    )
    """,
    """
    CREATE TABLE research_dawn_sleep_requests (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        decision_id TEXT NOT NULL,
        base_parameter_epoch INTEGER NOT NULL CHECK (base_parameter_epoch >= 0),
        source_revision INTEGER NOT NULL CHECK (source_revision >= 0),
        evidence_json TEXT NOT NULL,
        request_digest TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('pending','adopted','rejected')),
        requested_by TEXT NOT NULL,
        request_holder_id TEXT NOT NULL,
        request_lease_id TEXT NOT NULL,
        request_fencing_epoch INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        resolved_at TEXT,
        resolved_holder_id TEXT,
        resolved_fencing_epoch INTEGER,
        resolution_checkpoint_id TEXT,
        new_runtime_generation INTEGER,
        new_parameter_epoch INTEGER,
        reason TEXT,
        PRIMARY KEY (team_id, runtime_id, decision_id),
        FOREIGN KEY (team_id, runtime_id)
            REFERENCES research_dawn_runtimes (team_id, runtime_id)
    )
    """,
    "CREATE UNIQUE INDEX research_dawn_sleep_pending_uidx ON research_dawn_sleep_requests (team_id, runtime_id) WHERE status='pending'",
    "CREATE INDEX research_dawn_sleep_runtime_idx ON research_dawn_sleep_requests (team_id, runtime_id, created_at)",
    """
    CREATE TRIGGER research_dawn_sleep_immutable_request
    BEFORE UPDATE ON research_dawn_sleep_requests
    WHEN NEW.team_id IS NOT OLD.team_id
      OR NEW.runtime_id IS NOT OLD.runtime_id
      OR NEW.decision_id IS NOT OLD.decision_id
      OR NEW.base_parameter_epoch IS NOT OLD.base_parameter_epoch
      OR NEW.source_revision IS NOT OLD.source_revision
      OR NEW.evidence_json IS NOT OLD.evidence_json
      OR NEW.request_digest IS NOT OLD.request_digest
      OR NEW.requested_by IS NOT OLD.requested_by
      OR NEW.request_holder_id IS NOT OLD.request_holder_id
      OR NEW.request_lease_id IS NOT OLD.request_lease_id
      OR NEW.request_fencing_epoch IS NOT OLD.request_fencing_epoch
      OR NEW.created_at IS NOT OLD.created_at
    BEGIN SELECT RAISE(ABORT, 'sleep request identity is immutable'); END
    """,
]

_SCHEMA_V2_ADDITIONS: list[str] = [
    "ALTER TABLE research_dawn_runtimes ADD COLUMN loaded_artifact_digest TEXT",
    """
    CREATE TABLE research_dawn_checkpoint_files (
        path_key TEXT NOT NULL,
        file_device INTEGER NOT NULL,
        file_inode INTEGER NOT NULL,
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        checkpoint_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (path_key),
        UNIQUE (team_id, runtime_id, checkpoint_id),
        FOREIGN KEY (team_id, runtime_id, checkpoint_id)
            REFERENCES research_dawn_checkpoints (team_id, runtime_id, checkpoint_id)
            ON DELETE CASCADE
    )
    """,
    (
        "CREATE UNIQUE INDEX research_dawn_checkpoint_files_inode_uidx "
        "ON research_dawn_checkpoint_files (file_device, file_inode) "
        "WHERE file_inode <> 0"
    ),
    """
    CREATE TRIGGER research_dawn_checkpoint_files_immutable
    BEFORE UPDATE ON research_dawn_checkpoint_files
    BEGIN SELECT RAISE(ABORT, 'checkpoint file ownership is immutable'); END
    """,
    """
    CREATE TABLE research_dawn_checkpoint_sleep_bindings (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        checkpoint_id TEXT NOT NULL,
        decision_id TEXT NOT NULL,
        request_digest TEXT NOT NULL,
        source_revision INTEGER NOT NULL CHECK (source_revision >= 0),
        manifest_digest TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (team_id, runtime_id, checkpoint_id),
        FOREIGN KEY (team_id, runtime_id, checkpoint_id)
            REFERENCES research_dawn_checkpoints (team_id, runtime_id, checkpoint_id)
            ON DELETE CASCADE
    )
    """,
    """
    CREATE TRIGGER research_dawn_checkpoint_sleep_bindings_no_update
    BEFORE UPDATE ON research_dawn_checkpoint_sleep_bindings
    BEGIN SELECT RAISE(ABORT, 'checkpoint sleep binding is immutable'); END
    """,
    """
    CREATE TABLE research_dawn_sleep_adoptions (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        decision_id TEXT NOT NULL,
        checkpoint_id TEXT NOT NULL,
        target_runtime_generation INTEGER NOT NULL CHECK (target_runtime_generation >= 0),
        target_parameter_epoch INTEGER NOT NULL CHECK (target_parameter_epoch >= 0),
        target_loaded_version TEXT NOT NULL,
        target_checkpoint_sha256 TEXT NOT NULL,
        checkpoint_manifest_digest TEXT NOT NULL,
        sleep_request_digest TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('loading','confirmed','failed','cancelled')),
        started_at TEXT NOT NULL,
        started_by TEXT NOT NULL,
        started_holder_id TEXT NOT NULL,
        started_lease_id TEXT NOT NULL,
        started_fencing_epoch INTEGER NOT NULL,
        updated_at TEXT NOT NULL,
        receipt_id TEXT,
        confirmed_at TEXT,
        confirmed_holder_id TEXT,
        confirmed_lease_id TEXT,
        confirmed_fencing_epoch INTEGER,
        failure_reason TEXT,
        PRIMARY KEY (team_id, runtime_id, decision_id),
        FOREIGN KEY (team_id, runtime_id, decision_id)
            REFERENCES research_dawn_sleep_requests (team_id, runtime_id, decision_id)
    )
    """,
    """
    CREATE TRIGGER research_dawn_sleep_adoptions_identity_immutable
    BEFORE UPDATE ON research_dawn_sleep_adoptions
    WHEN NEW.team_id IS NOT OLD.team_id
      OR NEW.runtime_id IS NOT OLD.runtime_id
      OR NEW.decision_id IS NOT OLD.decision_id
    BEGIN SELECT RAISE(ABORT, 'sleep adoption identity is immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_sleep_adoptions_terminal_immutable
    BEFORE UPDATE ON research_dawn_sleep_adoptions
    WHEN OLD.state IN ('confirmed','cancelled')
    BEGIN SELECT RAISE(ABORT, 'terminal sleep adoption is immutable'); END
    """,
    """
    CREATE TABLE research_dawn_checkpoint_gc_orphans (
        orphan_id TEXT PRIMARY KEY,
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        checkpoint_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        path_key TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
        mtime_ns INTEGER NOT NULL,
        file_device INTEGER NOT NULL,
        file_inode INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error TEXT
    )
    """,
    (
        "CREATE INDEX research_dawn_checkpoint_gc_orphans_team_idx "
        "ON research_dawn_checkpoint_gc_orphans (team_id, created_at)"
    ),
]

_SCHEMA_V3_ADDITIONS: list[str] = [
    "ALTER TABLE research_dawn_runtimes ADD COLUMN safety_state TEXT NOT NULL DEFAULT 'ready'",
    "ALTER TABLE research_dawn_runtimes ADD COLUMN safety_reason TEXT",
    "ALTER TABLE research_dawn_checkpoints ADD COLUMN registration_token TEXT",
    (
        "ALTER TABLE research_dawn_checkpoints "
        "ADD COLUMN registration_generation INTEGER NOT NULL DEFAULT 0"
    ),
    "ALTER TABLE research_dawn_checkpoint_sleep_bindings ADD COLUMN grant_id TEXT",
    (
        "CREATE TABLE research_dawn_sequences ("
        "sequence_name TEXT PRIMARY KEY, "
        "current_value INTEGER NOT NULL CHECK (current_value >= 0))"
    ),
    (
        "INSERT OR IGNORE INTO research_dawn_sequences (sequence_name, current_value) "
        "VALUES ('checkpoint_registration', 0)"
    ),
    (
        "CREATE UNIQUE INDEX research_dawn_checkpoints_registration_token_uidx "
        "ON research_dawn_checkpoints (registration_token) "
        "WHERE registration_token IS NOT NULL"
    ),
    "ALTER TABLE research_dawn_checkpoint_gc_orphans ADD COLUMN registration_token TEXT",
    (
        "ALTER TABLE research_dawn_checkpoint_gc_orphans "
        "ADD COLUMN registration_generation INTEGER NOT NULL DEFAULT 0"
    ),
    """
    CREATE TABLE research_dawn_sleep_adoption_attempts (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        decision_id TEXT NOT NULL,
        attempt_generation INTEGER NOT NULL CHECK (attempt_generation > 0),
        attempt_id TEXT NOT NULL UNIQUE,
        checkpoint_id TEXT NOT NULL,
        target_runtime_generation INTEGER NOT NULL CHECK (target_runtime_generation >= 0),
        target_parameter_epoch INTEGER NOT NULL CHECK (target_parameter_epoch >= 0),
        target_loaded_version TEXT NOT NULL,
        target_checkpoint_sha256 TEXT NOT NULL,
        checkpoint_manifest_digest TEXT NOT NULL,
        sleep_request_digest TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN (
            'loading','confirmed','failed','cancelled','superseded','recovery_pending'
        )),
        started_at TEXT NOT NULL,
        started_by TEXT NOT NULL,
        started_holder_id TEXT NOT NULL,
        started_lease_id TEXT NOT NULL,
        started_fencing_epoch INTEGER NOT NULL,
        updated_at TEXT NOT NULL,
        receipt_id TEXT,
        confirmed_at TEXT,
        confirmed_holder_id TEXT,
        confirmed_lease_id TEXT,
        confirmed_fencing_epoch INTEGER,
        failure_reason TEXT,
        PRIMARY KEY (team_id, runtime_id, decision_id, attempt_generation),
        FOREIGN KEY (team_id, runtime_id, decision_id)
            REFERENCES research_dawn_sleep_requests (team_id, runtime_id, decision_id)
    )
    """,
    """
    CREATE TRIGGER research_dawn_sleep_adoption_attempts_identity_immutable
    BEFORE UPDATE ON research_dawn_sleep_adoption_attempts
    WHEN NEW.team_id IS NOT OLD.team_id
      OR NEW.runtime_id IS NOT OLD.runtime_id
      OR NEW.decision_id IS NOT OLD.decision_id
      OR NEW.attempt_generation IS NOT OLD.attempt_generation
      OR NEW.attempt_id IS NOT OLD.attempt_id
      OR NEW.checkpoint_id IS NOT OLD.checkpoint_id
      OR NEW.target_runtime_generation IS NOT OLD.target_runtime_generation
      OR NEW.target_parameter_epoch IS NOT OLD.target_parameter_epoch
      OR NEW.target_loaded_version IS NOT OLD.target_loaded_version
      OR NEW.target_checkpoint_sha256 IS NOT OLD.target_checkpoint_sha256
      OR NEW.checkpoint_manifest_digest IS NOT OLD.checkpoint_manifest_digest
      OR NEW.sleep_request_digest IS NOT OLD.sleep_request_digest
      OR NEW.started_at IS NOT OLD.started_at
      OR NEW.started_by IS NOT OLD.started_by
      OR NEW.started_holder_id IS NOT OLD.started_holder_id
      OR NEW.started_lease_id IS NOT OLD.started_lease_id
      OR NEW.started_fencing_epoch IS NOT OLD.started_fencing_epoch
    BEGIN SELECT RAISE(ABORT, 'sleep adoption attempt identity is immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_sleep_adoption_attempts_terminal_immutable
    BEFORE UPDATE ON research_dawn_sleep_adoption_attempts
    WHEN OLD.state IN ('confirmed','cancelled','superseded')
    BEGIN SELECT RAISE(ABORT, 'terminal sleep adoption attempt is immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_sleep_adoption_attempts_no_delete
    BEFORE DELETE ON research_dawn_sleep_adoption_attempts
    BEGIN SELECT RAISE(ABORT, 'sleep adoption attempts are immutable history'); END
    """,
    """
    CREATE TABLE research_dawn_sleep_recovery_confirmations (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        decision_id TEXT NOT NULL,
        attempt_generation INTEGER NOT NULL CHECK (attempt_generation > 0),
        attempt_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('awaiting_confirmation','cancelled','restored')),
        required_action TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        confirmed_at TEXT,
        confirmed_holder_id TEXT,
        confirmed_lease_id TEXT,
        confirmed_fencing_epoch INTEGER,
        receipt_id TEXT,
        PRIMARY KEY (team_id, runtime_id, decision_id),
        FOREIGN KEY (team_id, runtime_id, decision_id)
            REFERENCES research_dawn_sleep_requests (team_id, runtime_id, decision_id)
    )
    """,
    """
    CREATE TRIGGER research_dawn_sleep_recovery_identity_immutable
    BEFORE UPDATE ON research_dawn_sleep_recovery_confirmations
    WHEN NEW.team_id IS NOT OLD.team_id
      OR NEW.runtime_id IS NOT OLD.runtime_id
      OR NEW.decision_id IS NOT OLD.decision_id
      OR NEW.attempt_generation IS NOT OLD.attempt_generation
      OR NEW.attempt_id IS NOT OLD.attempt_id
      OR NEW.required_action IS NOT OLD.required_action
      OR NEW.created_at IS NOT OLD.created_at
    BEGIN SELECT RAISE(ABORT, 'sleep recovery identity is immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_sleep_recovery_terminal_immutable
    BEFORE UPDATE ON research_dawn_sleep_recovery_confirmations
    WHEN OLD.state IN ('cancelled','restored')
    BEGIN SELECT RAISE(ABORT, 'terminal sleep recovery confirmation is immutable'); END
    """,
    """
    CREATE TABLE research_dawn_checkpoint_grants (
        grant_id TEXT PRIMARY KEY,
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        decision_id TEXT NOT NULL,
        request_digest TEXT NOT NULL,
        source_revision INTEGER NOT NULL CHECK (source_revision >= 0),
        checkpoint_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        created_by TEXT NOT NULL,
        created_holder_id TEXT NOT NULL,
        created_lease_id TEXT NOT NULL,
        created_fencing_epoch INTEGER NOT NULL,
        FOREIGN KEY (team_id, runtime_id, decision_id)
            REFERENCES research_dawn_sleep_requests (team_id, runtime_id, decision_id)
    )
    """,
    """
    CREATE TRIGGER research_dawn_checkpoint_grants_immutable
    BEFORE UPDATE ON research_dawn_checkpoint_grants
    BEGIN SELECT RAISE(ABORT, 'checkpoint generation grants are immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_checkpoint_grants_no_delete
    BEFORE DELETE ON research_dawn_checkpoint_grants
    BEGIN SELECT RAISE(ABORT, 'checkpoint generation grants are immutable history'); END
    """,
    (
        "CREATE UNIQUE INDEX research_dawn_checkpoint_grants_checkpoint_uidx "
        "ON research_dawn_checkpoint_grants (team_id, runtime_id, checkpoint_id)"
    ),
    """
    CREATE TABLE research_dawn_runtime_quarantines (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        reason TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('awaiting_confirmation','cleared')),
        legacy_status TEXT NOT NULL,
        legacy_loaded_version TEXT,
        legacy_loaded_manifest_json TEXT,
        legacy_loaded_artifact_digest TEXT,
        legacy_runtime_generation INTEGER NOT NULL,
        legacy_parameter_epoch INTEGER NOT NULL,
        legacy_active_sleep_decision_id TEXT,
        legacy_current_checkpoint_id TEXT,
        created_at TEXT NOT NULL,
        cleared_at TEXT,
        attempt_generation INTEGER NOT NULL DEFAULT 0 CHECK (attempt_generation >= 0),
        current_attempt_id TEXT,
        PRIMARY KEY (team_id, runtime_id),
        FOREIGN KEY (team_id, runtime_id)
            REFERENCES research_dawn_runtimes (team_id, runtime_id)
    )
    """,
    """
    CREATE TRIGGER research_dawn_runtime_quarantines_identity_immutable
    BEFORE UPDATE ON research_dawn_runtime_quarantines
    WHEN NEW.team_id IS NOT OLD.team_id
      OR NEW.runtime_id IS NOT OLD.runtime_id
      OR NEW.reason IS NOT OLD.reason
      OR NEW.legacy_status IS NOT OLD.legacy_status
      OR NEW.legacy_loaded_version IS NOT OLD.legacy_loaded_version
      OR NEW.legacy_loaded_manifest_json IS NOT OLD.legacy_loaded_manifest_json
      OR NEW.legacy_loaded_artifact_digest IS NOT OLD.legacy_loaded_artifact_digest
      OR NEW.legacy_runtime_generation IS NOT OLD.legacy_runtime_generation
      OR NEW.legacy_parameter_epoch IS NOT OLD.legacy_parameter_epoch
      OR NEW.legacy_active_sleep_decision_id IS NOT OLD.legacy_active_sleep_decision_id
      OR NEW.legacy_current_checkpoint_id IS NOT OLD.legacy_current_checkpoint_id
      OR NEW.created_at IS NOT OLD.created_at
    BEGIN SELECT RAISE(ABORT, 'runtime quarantine identity and legacy state are immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_runtime_quarantines_terminal_immutable
    BEFORE UPDATE ON research_dawn_runtime_quarantines
    WHEN OLD.state='cleared'
    BEGIN SELECT RAISE(ABORT, 'cleared runtime quarantine is immutable'); END
    """,
    """
    CREATE TABLE research_dawn_runtime_activation_attempts (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        attempt_generation INTEGER NOT NULL CHECK (attempt_generation > 0),
        attempt_id TEXT NOT NULL UNIQUE,
        mode TEXT NOT NULL CHECK (mode IN ('reload','restore_legacy')),
        target_loaded_version TEXT NOT NULL,
        target_loaded_manifest_json TEXT NOT NULL,
        target_loaded_artifact_digest TEXT,
        target_runtime_generation INTEGER NOT NULL CHECK (target_runtime_generation >= 0),
        target_parameter_epoch INTEGER NOT NULL CHECK (target_parameter_epoch >= 0),
        state TEXT NOT NULL CHECK (state IN ('loading','confirmed','failed','superseded')),
        started_at TEXT NOT NULL,
        started_by TEXT NOT NULL,
        started_holder_id TEXT NOT NULL,
        started_lease_id TEXT NOT NULL,
        started_fencing_epoch INTEGER NOT NULL,
        updated_at TEXT NOT NULL,
        receipt_id TEXT,
        confirmed_at TEXT,
        confirmed_holder_id TEXT,
        confirmed_lease_id TEXT,
        confirmed_fencing_epoch INTEGER,
        failure_reason TEXT,
        PRIMARY KEY (team_id, runtime_id, attempt_generation),
        FOREIGN KEY (team_id, runtime_id)
            REFERENCES research_dawn_runtimes (team_id, runtime_id)
    )
    """,
    """
    CREATE TRIGGER research_dawn_runtime_activation_attempts_identity_immutable
    BEFORE UPDATE ON research_dawn_runtime_activation_attempts
    WHEN NEW.team_id IS NOT OLD.team_id
      OR NEW.runtime_id IS NOT OLD.runtime_id
      OR NEW.attempt_generation IS NOT OLD.attempt_generation
      OR NEW.attempt_id IS NOT OLD.attempt_id
      OR NEW.mode IS NOT OLD.mode
      OR NEW.target_loaded_version IS NOT OLD.target_loaded_version
      OR NEW.target_loaded_manifest_json IS NOT OLD.target_loaded_manifest_json
      OR NEW.target_loaded_artifact_digest IS NOT OLD.target_loaded_artifact_digest
      OR NEW.target_runtime_generation IS NOT OLD.target_runtime_generation
      OR NEW.target_parameter_epoch IS NOT OLD.target_parameter_epoch
      OR NEW.started_at IS NOT OLD.started_at
      OR NEW.started_by IS NOT OLD.started_by
      OR NEW.started_holder_id IS NOT OLD.started_holder_id
      OR NEW.started_lease_id IS NOT OLD.started_lease_id
      OR NEW.started_fencing_epoch IS NOT OLD.started_fencing_epoch
    BEGIN SELECT RAISE(ABORT, 'runtime activation attempt identity is immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_runtime_activation_attempts_terminal_immutable
    BEFORE UPDATE ON research_dawn_runtime_activation_attempts
    WHEN OLD.state IN ('confirmed','superseded')
    BEGIN SELECT RAISE(ABORT, 'terminal runtime activation attempt is immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_runtime_activation_attempts_no_delete
    BEFORE DELETE ON research_dawn_runtime_activation_attempts
    BEGIN SELECT RAISE(ABORT, 'runtime activation attempts are immutable history'); END
    """,
]

_SCHEMA_V4_BASE_ADDITIONS: list[str] = [
    (
        "ALTER TABLE research_dawn_runtime_quarantines "
        "ADD COLUMN legacy_fencing_epoch INTEGER NOT NULL DEFAULT 0"
    ),
    """
    CREATE TABLE research_dawn_runtime_quarantine_checkpoints (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        checkpoint_id TEXT NOT NULL,
        registration_token TEXT NOT NULL,
        registration_generation INTEGER NOT NULL CHECK (registration_generation > 0),
        manifest_digest TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
        relative_path TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (team_id, runtime_id),
        FOREIGN KEY (team_id, runtime_id)
            REFERENCES research_dawn_runtime_quarantines (team_id, runtime_id)
    )
    """,
    """
    CREATE TRIGGER research_dawn_runtime_quarantine_checkpoints_no_update
    BEFORE UPDATE ON research_dawn_runtime_quarantine_checkpoints
    BEGIN SELECT RAISE(ABORT, 'quarantine checkpoint binding is immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_runtime_quarantine_checkpoints_no_delete
    BEFORE DELETE ON research_dawn_runtime_quarantine_checkpoints
    BEGIN SELECT RAISE(ABORT, 'quarantine checkpoint binding is immutable history'); END
    """,
    """
    CREATE TABLE research_dawn_sleep_recovery_targets (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        decision_id TEXT NOT NULL,
        loaded_version TEXT NOT NULL,
        runtime_generation INTEGER NOT NULL CHECK (runtime_generation >= 0),
        parameter_epoch INTEGER NOT NULL CHECK (parameter_epoch >= 0),
        artifact_digest TEXT NOT NULL,
        checkpoint_id TEXT NOT NULL,
        registration_token TEXT NOT NULL,
        registration_generation INTEGER NOT NULL CHECK (registration_generation > 0),
        manifest_digest TEXT NOT NULL,
        checkpoint_sha256 TEXT NOT NULL,
        size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
        relative_path TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (team_id, runtime_id, decision_id),
        FOREIGN KEY (team_id, runtime_id, decision_id)
            REFERENCES research_dawn_sleep_requests (team_id, runtime_id, decision_id)
    )
    """,
    """
    CREATE TRIGGER research_dawn_sleep_recovery_targets_no_update
    BEFORE UPDATE ON research_dawn_sleep_recovery_targets
    BEGIN SELECT RAISE(ABORT, 'sleep recovery target is immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_sleep_recovery_targets_no_delete
    BEFORE DELETE ON research_dawn_sleep_recovery_targets
    BEGIN SELECT RAISE(ABORT, 'sleep recovery target is immutable history'); END
    """,
]

_SCHEMA_V4_QUARANTINE_FENCING_TRIGGER = """
CREATE TRIGGER research_dawn_runtime_quarantines_fencing_immutable
BEFORE UPDATE ON research_dawn_runtime_quarantines
WHEN NEW.legacy_fencing_epoch IS NOT OLD.legacy_fencing_epoch
BEGIN SELECT RAISE(ABORT, 'quarantine legacy fencing epoch is immutable'); END
"""

_SCHEMA_V4_ADDITIONS: list[str] = [
    *_SCHEMA_V4_BASE_ADDITIONS,
    _SCHEMA_V4_QUARANTINE_FENCING_TRIGGER,
]

_SCHEMA_V5_BASE_ADDITIONS: list[str] = [
    "ALTER TABLE research_dawn_checkpoints ADD COLUMN artifact_digest TEXT",
    (
        "ALTER TABLE research_dawn_sleep_adoptions "
        "ADD COLUMN target_artifact_digest TEXT"
    ),
    (
        "ALTER TABLE research_dawn_sleep_adoption_attempts "
        "ADD COLUMN target_artifact_digest TEXT"
    ),
    (
        "ALTER TABLE research_dawn_runtime_quarantine_checkpoints "
        "ADD COLUMN artifact_digest TEXT"
    ),
    "DROP TRIGGER research_dawn_sleep_recovery_targets_no_update",
    "DROP TRIGGER research_dawn_sleep_recovery_targets_no_delete",
    (
        "ALTER TABLE research_dawn_sleep_recovery_targets "
        "RENAME TO research_dawn_sleep_recovery_targets_v4"
    ),
    """
    CREATE TABLE research_dawn_sleep_recovery_targets (
        team_id TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        decision_id TEXT NOT NULL,
        loaded_version TEXT NOT NULL,
        runtime_generation INTEGER NOT NULL CHECK (runtime_generation >= 0),
        parameter_epoch INTEGER NOT NULL CHECK (parameter_epoch >= 0),
        artifact_digest TEXT,
        checkpoint_id TEXT NOT NULL,
        registration_token TEXT NOT NULL,
        registration_generation INTEGER NOT NULL CHECK (registration_generation > 0),
        manifest_digest TEXT NOT NULL,
        checkpoint_sha256 TEXT NOT NULL,
        size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
        relative_path TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (team_id, runtime_id, decision_id),
        FOREIGN KEY (team_id, runtime_id, decision_id)
            REFERENCES research_dawn_sleep_requests (team_id, runtime_id, decision_id)
    )
    """,
    """
    CREATE TRIGGER research_dawn_sleep_recovery_targets_no_update
    BEFORE UPDATE ON research_dawn_sleep_recovery_targets
    BEGIN SELECT RAISE(ABORT, 'sleep recovery target is immutable'); END
    """,
    """
    CREATE TRIGGER research_dawn_sleep_recovery_targets_no_delete
    BEFORE DELETE ON research_dawn_sleep_recovery_targets
    BEGIN SELECT RAISE(ABORT, 'sleep recovery target is immutable history'); END
    """,
]

_SCHEMA_V5_ADDITIONS: list[str] = [
    *_SCHEMA_V5_BASE_ADDITIONS,
]

_SCHEMA_STATEMENTS = [
    *_SCHEMA_V1_STATEMENTS,
    *_SCHEMA_V2_ADDITIONS,
    *_SCHEMA_V3_ADDITIONS,
    *_SCHEMA_V4_ADDITIONS,
    *_SCHEMA_V5_ADDITIONS,
]

_V1_REQUIRED_TABLES = frozenset(
    {
        "research_dawn_runtimes",
        "research_dawn_leases",
        "research_dawn_runtime_history",
        "research_dawn_runtime_audit",
        "research_dawn_observations",
        "research_dawn_ack_cursors",
        "research_dawn_telemetry_batches",
        "research_dawn_telemetry_aggregates",
        "research_dawn_checkpoints",
        "research_dawn_checkpoint_pins",
        "research_dawn_recovery_references",
        "research_dawn_sleep_requests",
    }
)

_V2_REQUIRED_TABLES = _V1_REQUIRED_TABLES | frozenset(
    {
        "research_dawn_checkpoint_files",
        "research_dawn_checkpoint_sleep_bindings",
        "research_dawn_sleep_adoptions",
        "research_dawn_checkpoint_gc_orphans",
    }
)

_V3_REQUIRED_TABLES = _V2_REQUIRED_TABLES | frozenset(
    {
        "research_dawn_sequences",
        "research_dawn_sleep_adoption_attempts",
        "research_dawn_sleep_recovery_confirmations",
        "research_dawn_checkpoint_grants",
        "research_dawn_runtime_quarantines",
        "research_dawn_runtime_activation_attempts",
    }
)

_REQUIRED_TABLES = _V3_REQUIRED_TABLES | frozenset(
    {
        "research_dawn_runtime_quarantine_checkpoints",
        "research_dawn_sleep_recovery_targets",
    }
)


class ResearchDawnRuntimeService:
    """SQLite 持久化的 Dawn 常驻运行时控制面服务。"""

    def __init__(
        self,
        database_path: str | Path,
        checkpoint_root: str | Path,
        *,
        clock: Callable[[], datetime] | None = None,
        busy_timeout_ms: int = 10_000,
        artifact_authorizer: (
            DawnArtifactAuthorizer | Callable[..., bool] | None
        ) = None,
    ) -> None:
        raw_database = str(database_path).strip() if database_path is not None else ""
        if not raw_database or raw_database.lower() == ":memory:":
            raise ResearchDawnValidationError("database_path 必须是文件路径")
        if str(checkpoint_root).strip() == "":
            raise ResearchDawnValidationError("checkpoint_root 不能为空")
        self.database_path = Path(database_path)
        if self.database_path.exists() and self.database_path.is_dir():
            raise ResearchDawnValidationError("database_path 不能是目录")
        timeout = _clean_positive_int(busy_timeout_ms, "busy_timeout_ms")
        self._busy_timeout_ms = timeout
        self._clock = clock or (lambda: datetime.now(UTC))
        if artifact_authorizer is not None and not (
            callable(getattr(artifact_authorizer, "authorize_artifact", None))
            or callable(artifact_authorizer)
        ):
            raise ResearchDawnValidationError(
                "artifact_authorizer 必须提供 authorize_artifact 方法或可调用"
            )
        self._artifact_authorizer = artifact_authorizer
        raw_checkpoint_root = Path(checkpoint_root)
        if raw_checkpoint_root.is_symlink():
            raise ResearchDawnValidationError("checkpoint_root 不能是符号链接")
        if raw_checkpoint_root.exists():
            try:
                root_before = raw_checkpoint_root.lstat()
            except OSError as error:
                raise ResearchDawnStorageError(
                    f"无法检查 checkpoint_root: {error}"
                ) from error
            if (
                getattr(root_before, "st_file_attributes", 0)
                & _WINDOWS_REPARSE_POINT_ATTRIBUTE
                or not stat.S_ISDIR(root_before.st_mode)
            ):
                raise ResearchDawnValidationError(
                    "checkpoint_root 必须是受控普通目录路径"
                )
        try:
            self.database_path.parent.mkdir(parents=True, exist_ok=True)
            raw_checkpoint_root.mkdir(
                parents=True, exist_ok=True, mode=0o700
            )
        except OSError as error:
            raise ResearchDawnStorageError(f"无法创建运行时存储目录: {error}") from error
        self.checkpoint_root = raw_checkpoint_root.resolve()
        root_info = self.checkpoint_root.lstat()
        if (
            getattr(root_info, "st_file_attributes", 0)
            & _WINDOWS_REPARSE_POINT_ATTRIBUTE
            or not stat.S_ISDIR(root_info.st_mode)
        ):
            raise ResearchDawnValidationError(
                "checkpoint_root 解析后不是受控普通目录"
            )
        if (
            os.name == "posix"
            and callable(getattr(os, "geteuid", None))
            and int(root_info.st_uid) != int(os.geteuid())
        ):
            raise ResearchDawnStorageError(
                "checkpoint_root 必须归当前服务用户所有"
            )
        if os.name == "posix":
            try:
                # 受控 root 是服务专属目录；限制为仅属主可访问，降低最终
                # lstat 到 unlink 之间被其他本地用户替换路径的机会。
                os.chmod(self.checkpoint_root, 0o700)
            except OSError as error:
                raise ResearchDawnStorageError(
                    f"无法限制 checkpoint_root 权限: {error}"
                ) from error
        self._closed = False
        self._initialize()

    def close(self) -> None:
        """关闭服务句柄；之后的读写都会拒绝。"""

        self._closed = True

    def __enter__(self) -> Self:
        self._assert_open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: types.TracebackType | None,
    ) -> None:
        self.close()

    def _assert_open(self) -> None:
        if self._closed:
            raise ResearchDawnRuntimeError("服务已关闭")

    def _connect(self) -> sqlite3.Connection:
        self._assert_open()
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
                raise ResearchDawnSchemaError(
                    f"Dawn 运行时库需要 WAL 模式，当前为 {mode or 'unknown'}"
                )
            connection.execute("BEGIN IMMEDIATE")
            try:
                version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                names = {
                    str(row[0])
                    for row in connection.execute(
                        "SELECT name FROM sqlite_schema "
                        "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                    )
                }
                if version == 0:
                    if names:
                        raise ResearchDawnSchemaError(
                            "不能把已有未版本化数据库当作 Dawn 运行时库"
                        )
                    for statement in _SCHEMA_V1_STATEMENTS:
                        connection.execute(statement)
                    for statement in _SCHEMA_V2_ADDITIONS:
                        connection.execute(statement)
                    for statement in _SCHEMA_V3_ADDITIONS:
                        connection.execute(statement)
                    for statement in _SCHEMA_V4_ADDITIONS:
                        connection.execute(statement)
                    for statement in _SCHEMA_V5_ADDITIONS:
                        connection.execute(statement)
                    self._migrate_v5_data(connection, from_version=0)
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                elif version == 1:
                    missing_v1 = _V1_REQUIRED_TABLES - names
                    if missing_v1:
                        raise ResearchDawnSchemaError(
                            "v1 Dawn 运行时库缺少数据表: "
                            f"{sorted(missing_v1)}"
                        )
                    try:
                        for statement in _SCHEMA_V2_ADDITIONS:
                            connection.execute(statement)
                        self._backfill_v2_data(connection)
                    except sqlite3.IntegrityError as error:
                        raise ResearchDawnSchemaError(
                            "v1 Dawn 运行时库存在同一物理检查点文件被多个清单引用，"
                            "无法安全迁移到 v2"
                        ) from error
                    for statement in _SCHEMA_V3_ADDITIONS:
                        connection.execute(statement)
                    for statement in _SCHEMA_V4_BASE_ADDITIONS:
                        connection.execute(statement)
                    self._migrate_v3_data(connection, from_version=1)
                    self._migrate_v4_data(connection, from_version=1)
                    connection.execute(_SCHEMA_V4_QUARANTINE_FENCING_TRIGGER)
                    for statement in _SCHEMA_V5_ADDITIONS:
                        connection.execute(statement)
                    self._migrate_v5_data(connection, from_version=1)
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                elif version == 2:
                    missing_v2 = _V2_REQUIRED_TABLES - names
                    if missing_v2:
                        raise ResearchDawnSchemaError(
                            "v2 Dawn 运行时库缺少数据表: "
                            f"{sorted(missing_v2)}"
                        )
                    for statement in _SCHEMA_V3_ADDITIONS:
                        connection.execute(statement)
                    for statement in _SCHEMA_V4_BASE_ADDITIONS:
                        connection.execute(statement)
                    self._migrate_v3_data(connection, from_version=2)
                    self._migrate_v4_data(connection, from_version=2)
                    connection.execute(_SCHEMA_V4_QUARANTINE_FENCING_TRIGGER)
                    for statement in _SCHEMA_V5_ADDITIONS:
                        connection.execute(statement)
                    self._migrate_v5_data(connection, from_version=2)
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                elif version == 3:
                    missing_v3 = _V3_REQUIRED_TABLES - names
                    if missing_v3:
                        raise ResearchDawnSchemaError(
                            "v3 Dawn 运行时库缺少数据表: "
                            f"{sorted(missing_v3)}"
                        )
                    for statement in _SCHEMA_V4_BASE_ADDITIONS:
                        connection.execute(statement)
                    self._migrate_v4_data(connection, from_version=3)
                    connection.execute(_SCHEMA_V4_QUARANTINE_FENCING_TRIGGER)
                    for statement in _SCHEMA_V5_ADDITIONS:
                        connection.execute(statement)
                    self._migrate_v5_data(connection, from_version=3)
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                elif version == 4:
                    missing_v4 = _REQUIRED_TABLES - names
                    if missing_v4:
                        raise ResearchDawnSchemaError(
                            "v4 Dawn 运行时库缺少数据表: "
                            f"{sorted(missing_v4)}"
                        )
                    for statement in _SCHEMA_V5_ADDITIONS:
                        connection.execute(statement)
                    self._migrate_v5_data(connection, from_version=4)
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                elif version == SCHEMA_VERSION:
                    missing = _REQUIRED_TABLES - names
                    if missing:
                        raise ResearchDawnSchemaError(
                            f"Dawn 运行时库缺少数据表: {sorted(missing)}"
                        )
                else:
                    raise ResearchDawnSchemaError(
                        f"不支持的 Dawn 运行时库模式版本 {version}"
                    )
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        finally:
            connection.close()

    @staticmethod
    def _path_key_for_path(path: Path) -> str:
        return os.path.normcase(os.path.normpath(str(path)))

    def _backfill_v2_data(self, connection: sqlite3.Connection) -> None:
        checkpoint_rows = connection.execute(
            "SELECT team_id, runtime_id, checkpoint_id, relative_path, "
            "created_at FROM research_dawn_checkpoints "
            "ORDER BY team_id, runtime_id, created_at, checkpoint_id"
        ).fetchall()
        for row in checkpoint_rows:
            relative_path = str(row["relative_path"])
            candidate = self.checkpoint_root.joinpath(*relative_path.split("/"))
            device = 0
            inode = 0
            try:
                resolved_path = self._resolve_checkpoint_file(relative_path)
                info = resolved_path.lstat()
                device = _sqlite_int64(info.st_dev)
                inode = _sqlite_int64(info.st_ino)
                path_key = self._path_key_for_path(
                    resolved_path.resolve(strict=True)
                )
            except ResearchDawnCheckpointError as error:
                if error.reason != "path_missing":
                    raise ResearchDawnSchemaError(
                        f"v1 检查点 {row['checkpoint_id']} 路径无法安全迁移: {error}"
                    ) from error
                path_key = self._path_key_for_path(candidate)
            except OSError as error:
                raise ResearchDawnSchemaError(
                    f"v1 检查点 {row['checkpoint_id']} 无法访问: {error}"
                ) from error
            connection.execute(
                "INSERT INTO research_dawn_checkpoint_files ("
                "path_key, file_device, file_inode, team_id, runtime_id, "
                "checkpoint_id, relative_path, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    path_key,
                    device,
                    inode,
                    row["team_id"],
                    row["runtime_id"],
                    row["checkpoint_id"],
                    relative_path,
                    row["created_at"],
                ),
            )
        binding_rows = connection.execute(
            "SELECT r.team_id, r.runtime_id, r.checkpoint_id, r.decision_id, "
            "s.request_digest, s.source_revision, c.manifest_digest, "
            "MIN(r.created_at) AS created_at "
            "FROM research_dawn_recovery_references r "
            "JOIN research_dawn_sleep_requests s "
            "ON s.team_id=r.team_id AND s.runtime_id=r.runtime_id "
            "AND s.decision_id=r.decision_id "
            "JOIN research_dawn_checkpoints c "
            "ON c.team_id=r.team_id AND c.runtime_id=r.runtime_id "
            "AND c.checkpoint_id=r.checkpoint_id "
            "GROUP BY r.team_id, r.runtime_id, r.checkpoint_id, r.decision_id, "
            "s.request_digest, s.source_revision, c.manifest_digest"
        ).fetchall()
        for row in binding_rows:
            connection.execute(
                "INSERT INTO research_dawn_checkpoint_sleep_bindings ("
                "team_id, runtime_id, checkpoint_id, decision_id, request_digest, "
                "source_revision, manifest_digest, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row["team_id"],
                    row["runtime_id"],
                    row["checkpoint_id"],
                    row["decision_id"],
                    row["request_digest"],
                    int(row["source_revision"]),
                    row["manifest_digest"],
                    row["created_at"],
                ),
            )

    @staticmethod
    def _next_sequence(
        connection: sqlite3.Connection, sequence_name: str
    ) -> int:
        row = connection.execute(
            "SELECT current_value FROM research_dawn_sequences WHERE sequence_name=?",
            (sequence_name,),
        ).fetchone()
        current = int(row["current_value"]) if row is not None else 0
        next_value = current + 1
        if row is None:
            connection.execute(
                "INSERT INTO research_dawn_sequences (sequence_name, current_value) "
                "VALUES (?, ?)",
                (sequence_name, next_value),
            )
        else:
            connection.execute(
                "UPDATE research_dawn_sequences SET current_value=? "
                "WHERE sequence_name=?",
                (next_value, sequence_name),
            )
        return next_value

    def _migrate_v3_data(
        self, connection: sqlite3.Connection, *, from_version: int
    ) -> None:
        """为旧版清单补齐不可复用身份，并隔离没有加载回执的历史运行时。"""

        checkpoint_rows = connection.execute(
            "SELECT team_id, runtime_id, checkpoint_id "
            "FROM research_dawn_checkpoints "
            "WHERE registration_token IS NULL OR registration_generation=0 "
            "ORDER BY created_at_ms, rowid"
        ).fetchall()
        if checkpoint_rows:
            checkpoint_trigger = next(
                statement
                for statement in _SCHEMA_V1_STATEMENTS
                if "CREATE TRIGGER research_dawn_checkpoints_immutable" in statement
            )
            connection.execute("DROP TRIGGER research_dawn_checkpoints_immutable")
            for row in checkpoint_rows:
                connection.execute(
                    "UPDATE research_dawn_checkpoints SET registration_token=?, "
                    "registration_generation=? "
                    "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                    (
                        _new_id("chkreg"),
                        self._next_sequence(connection, "checkpoint_registration"),
                        row["team_id"],
                        row["runtime_id"],
                        row["checkpoint_id"],
                    ),
                )
            connection.execute(checkpoint_trigger)

        adoption_rows = connection.execute(
            "SELECT * FROM research_dawn_sleep_adoptions "
            "ORDER BY team_id, runtime_id, decision_id"
        ).fetchall()
        for row in adoption_rows:
            existing = connection.execute(
                "SELECT COALESCE(MAX(attempt_generation), 0) AS max_generation "
                "FROM research_dawn_sleep_adoption_attempts "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (row["team_id"], row["runtime_id"], row["decision_id"]),
            ).fetchone()
            attempt_generation = int(existing["max_generation"]) + 1
            attempt_id = _new_id("sleep-attempt-migrated")
            connection.execute(
                "INSERT INTO research_dawn_sleep_adoption_attempts ("
                "team_id, runtime_id, decision_id, attempt_generation, "
                "attempt_id, checkpoint_id, target_runtime_generation, "
                "target_parameter_epoch, target_loaded_version, "
                "target_checkpoint_sha256, checkpoint_manifest_digest, "
                "sleep_request_digest, state, started_at, started_by, "
                "started_holder_id, started_lease_id, started_fencing_epoch, "
                "updated_at, receipt_id, confirmed_at, confirmed_holder_id, "
                "confirmed_lease_id, confirmed_fencing_epoch, failure_reason"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                "?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row["team_id"],
                    row["runtime_id"],
                    row["decision_id"],
                    attempt_generation,
                    attempt_id,
                    row["checkpoint_id"],
                    int(row["target_runtime_generation"]),
                    int(row["target_parameter_epoch"]),
                    row["target_loaded_version"],
                    row["target_checkpoint_sha256"],
                    row["checkpoint_manifest_digest"],
                    row["sleep_request_digest"],
                    row["state"],
                    row["started_at"],
                    row["started_by"],
                    row["started_holder_id"],
                    row["started_lease_id"],
                    int(row["started_fencing_epoch"]),
                    row["updated_at"],
                    row["receipt_id"],
                    row["confirmed_at"],
                    row["confirmed_holder_id"],
                    row["confirmed_lease_id"],
                    (
                        int(row["confirmed_fencing_epoch"])
                        if row["confirmed_fencing_epoch"] is not None
                        else None
                    ),
                    row["failure_reason"],
                ),
            )

        if from_version not in {1, 2}:
            return

        version_prefix = f"v{from_version}"
        migration_ms, migration_iso = self._now_parts()
        del migration_ms
        runtime_rows = connection.execute(
            "SELECT * FROM research_dawn_runtimes "
            "ORDER BY team_id, runtime_id"
        ).fetchall()
        for row in runtime_rows:
            team_id = str(row["team_id"])
            runtime_id = str(row["runtime_id"])
            adopted = connection.execute(
                "SELECT 1 FROM research_dawn_sleep_requests "
                "WHERE team_id=? AND runtime_id=? AND status='adopted' LIMIT 1",
                (team_id, runtime_id),
            ).fetchone()
            pending = connection.execute(
                "SELECT decision_id FROM research_dawn_sleep_requests "
                "WHERE team_id=? AND runtime_id=? AND status='pending' "
                "ORDER BY created_at DESC LIMIT 1",
                (team_id, runtime_id),
            ).fetchone()
            if adopted is not None:
                reason = f"{version_prefix}_unauthenticated_sleep_adoption"
            elif pending is not None:
                reason = f"{version_prefix}_interrupted_pending_sleep"
            elif row["loaded_version"] is not None:
                reason = f"{version_prefix}_unauthenticated_loaded_runtime"
            else:
                reason = f"{version_prefix}_unconfirmed_runtime"
            active_decision = (
                str(pending["decision_id"]) if pending is not None else None
            )
            connection.execute(
                "INSERT INTO research_dawn_runtime_quarantines ("
                "team_id, runtime_id, reason, state, legacy_status, "
                "legacy_loaded_version, legacy_loaded_manifest_json, "
                "legacy_loaded_artifact_digest, legacy_runtime_generation, "
                "legacy_parameter_epoch, legacy_active_sleep_decision_id, "
                "legacy_current_checkpoint_id, legacy_fencing_epoch, created_at"
                ") VALUES (?, ?, ?, 'awaiting_confirmation', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    team_id,
                    runtime_id,
                    reason,
                    row["status"],
                    row["loaded_version"],
                    row["loaded_manifest_json"],
                    row["loaded_artifact_digest"],
                    int(row["runtime_generation"]),
                    int(row["parameter_epoch"]),
                    row["active_sleep_decision_id"],
                    row["current_checkpoint_id"],
                    int(row["fencing_epoch"]),
                    migration_iso,
                ),
            )
            new_revision = int(row["revision"]) + 1
            connection.execute(
                "UPDATE research_dawn_runtimes SET status='consolidating', "
                "active_sleep_decision_id=?, safety_state='isolating', "
                "safety_reason=?, revision=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=?",
                (
                    active_decision,
                    reason,
                    new_revision,
                    migration_iso,
                    team_id,
                    runtime_id,
                ),
            )
            self._append_history(
                connection,
                team_id=team_id,
                runtime_id=runtime_id,
                revision=new_revision,
                event_type="schema_migration_quarantined",
                status="consolidating",
                actor_id="system",
                details={
                    "reason": reason,
                    "legacyStatus": str(row["status"]),
                    "legacyLoadedVersion": row["loaded_version"],
                    "legacyRuntimeGeneration": int(row["runtime_generation"]),
                    "legacyParameterEpoch": int(row["parameter_epoch"]),
                },
                occurred_at=migration_iso,
            )
            self._append_audit(
                connection,
                team_id=team_id,
                runtime_id=runtime_id,
                command=f"migrate_{version_prefix}_runtime_isolation",
                actor_id="system",
                details={"reason": reason},
                occurred_at=migration_iso,
            )

    def _migrate_v4_data(
        self, connection: sqlite3.Connection, *, from_version: int
    ) -> None:
        """固化迁移时的旧检查点登记身份，供隔离解除前完整复核。"""

        if from_version == 3:
            connection.execute(
                "UPDATE research_dawn_runtime_quarantines SET "
                "legacy_fencing_epoch=COALESCE((SELECT r.fencing_epoch "
                "FROM research_dawn_runtimes r "
                "WHERE r.team_id=research_dawn_runtime_quarantines.team_id "
                "AND r.runtime_id=research_dawn_runtime_quarantines.runtime_id), 0) "
                "WHERE state='awaiting_confirmation'"
            )
        binding_rows = connection.execute(
            "SELECT q.team_id, q.runtime_id, q.created_at, "
            "c.checkpoint_id, c.registration_token, "
            "c.registration_generation, c.manifest_digest, c.sha256, "
            "c.size_bytes, c.relative_path "
            "FROM research_dawn_runtime_quarantines q "
            "JOIN research_dawn_checkpoints c "
            "ON c.team_id=q.team_id AND c.runtime_id=q.runtime_id "
            "AND c.checkpoint_id=q.legacy_current_checkpoint_id "
            "WHERE q.legacy_current_checkpoint_id IS NOT NULL "
            "AND c.registration_token IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM research_dawn_runtime_quarantine_checkpoints b "
            "WHERE b.team_id=q.team_id AND b.runtime_id=q.runtime_id) "
            "ORDER BY q.team_id, q.runtime_id"
        ).fetchall()
        for row in binding_rows:
            connection.execute(
                "INSERT INTO research_dawn_runtime_quarantine_checkpoints ("
                "team_id, runtime_id, checkpoint_id, registration_token, "
                "registration_generation, manifest_digest, sha256, size_bytes, "
                "relative_path, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row["team_id"],
                    row["runtime_id"],
                    row["checkpoint_id"],
                    row["registration_token"],
                    int(row["registration_generation"]),
                    row["manifest_digest"],
                    row["sha256"],
                    int(row["size_bytes"]),
                    row["relative_path"],
                    row["created_at"],
                ),
            )

    def _v5_checkpoint_binding(
        self,
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_id: str,
        loaded_version: str | None,
        runtime_generation: int,
        parameter_epoch: int,
        preferred_checkpoint_id: str | None,
    ) -> tuple[sqlite3.Row | None, str | None]:
        """返回满足登记身份的旧检查点，以及可证明的模型产物摘要（可为空）。"""

        if loaded_version is None:
            return None, None
        if preferred_checkpoint_id is not None:
            rows = connection.execute(
                "SELECT * FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (team_id, runtime_id, preferred_checkpoint_id),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? AND loaded_version=? "
                "AND runtime_generation=? AND parameter_epoch=? "
                "ORDER BY created_at_ms DESC, rowid DESC",
                (
                    team_id,
                    runtime_id,
                    loaded_version,
                    runtime_generation,
                    parameter_epoch,
                ),
            ).fetchall()
        runtime_row = connection.execute(
            "SELECT * FROM research_dawn_runtimes "
            "WHERE team_id=? AND runtime_id=?",
            (team_id, runtime_id),
        ).fetchone()
        runtime_digest = (
            self._runtime_loaded_model_digest(connection, runtime_row)
            if runtime_row is not None
            else None
        )
        for checkpoint in rows:
            if (
                str(checkpoint["loaded_version"]) != loaded_version
                or int(checkpoint["runtime_generation"]) != runtime_generation
                or int(checkpoint["parameter_epoch"]) != parameter_epoch
                or checkpoint["registration_token"] is None
                or int(checkpoint["registration_generation"]) <= 0
                or not self._checkpoint_row_manifest_matches(
                    checkpoint, str(checkpoint["manifest_digest"])
                )
            ):
                continue
            checkpoint_sha = str(checkpoint["sha256"])
            checkpoint_digest = (
                str(checkpoint["artifact_digest"])
                if checkpoint["artifact_digest"] is not None
                else None
            )
            if checkpoint_digest == checkpoint_sha:
                checkpoint_digest = None
            if (
                checkpoint_digest is not None
                and runtime_digest is not None
                and checkpoint_digest != runtime_digest
            ):
                continue
            model_digest = checkpoint_digest or runtime_digest
            return checkpoint, model_digest
        return None, None

    def _migrate_v5_checkpoint_digests(
        self, connection: sqlite3.Connection
    ) -> None:
        candidates: dict[tuple[str, str, str], str] = {}
        conflicts: set[tuple[str, str, str]] = set()

        def consider(
            checkpoint: sqlite3.Row | None, model_digest: str | None
        ) -> None:
            if checkpoint is None or model_digest is None:
                return
            if model_digest == str(checkpoint["sha256"]):
                return
            key = (
                str(checkpoint["team_id"]),
                str(checkpoint["runtime_id"]),
                str(checkpoint["checkpoint_id"]),
            )
            existing = candidates.get(key)
            if existing is not None and existing != model_digest:
                conflicts.add(key)
            else:
                candidates[key] = model_digest

        runtime_rows = connection.execute(
            "SELECT * FROM research_dawn_runtimes "
            "WHERE loaded_version IS NOT NULL "
            "AND loaded_artifact_digest IS NOT NULL "
            "ORDER BY team_id, runtime_id"
        ).fetchall()
        for runtime_row in runtime_rows:
            checkpoint, model_digest = self._v5_checkpoint_binding(
                connection,
                team_id=str(runtime_row["team_id"]),
                runtime_id=str(runtime_row["runtime_id"]),
                loaded_version=str(runtime_row["loaded_version"]),
                runtime_generation=int(runtime_row["runtime_generation"]),
                parameter_epoch=int(runtime_row["parameter_epoch"]),
                preferred_checkpoint_id=(
                    str(runtime_row["current_checkpoint_id"])
                    if runtime_row["current_checkpoint_id"] is not None
                    else None
                ),
            )
            consider(checkpoint, model_digest)

        quarantine_rows = connection.execute(
            "SELECT * FROM research_dawn_runtime_quarantines "
            "WHERE state='awaiting_confirmation' "
            "AND legacy_loaded_artifact_digest IS NOT NULL"
        ).fetchall()
        for quarantine in quarantine_rows:
            checkpoint, model_digest = self._v5_checkpoint_binding(
                connection,
                team_id=str(quarantine["team_id"]),
                runtime_id=str(quarantine["runtime_id"]),
                loaded_version=(
                    str(quarantine["legacy_loaded_version"])
                    if quarantine["legacy_loaded_version"] is not None
                    else None
                ),
                runtime_generation=int(quarantine["legacy_runtime_generation"]),
                parameter_epoch=int(quarantine["legacy_parameter_epoch"]),
                preferred_checkpoint_id=(
                    str(quarantine["legacy_current_checkpoint_id"])
                    if quarantine["legacy_current_checkpoint_id"] is not None
                    else None
                ),
            )
            consider(checkpoint, model_digest)

        writable = [
            (key, digest)
            for key, digest in candidates.items()
            if key not in conflicts
        ]
        if writable:
            trigger = next(
                statement
                for statement in _SCHEMA_V1_STATEMENTS
                if "CREATE TRIGGER research_dawn_checkpoints_immutable" in statement
            )
            connection.execute("DROP TRIGGER research_dawn_checkpoints_immutable")
            for (team_id, runtime_id, checkpoint_id), model_digest in writable:
                connection.execute(
                    "UPDATE research_dawn_checkpoints SET artifact_digest=? "
                    "WHERE team_id=? AND runtime_id=? AND checkpoint_id=? "
                    "AND artifact_digest IS NULL",
                    (model_digest, team_id, runtime_id, checkpoint_id),
                )
            connection.execute(trigger)
        quarantine_trigger = connection.execute(
            "SELECT sql FROM sqlite_schema WHERE type='trigger' "
            "AND name='research_dawn_runtime_quarantine_checkpoints_no_update'"
        ).fetchone()
        if quarantine_trigger is not None:
            connection.execute(
                "DROP TRIGGER research_dawn_runtime_quarantine_checkpoints_no_update"
            )
        try:
            connection.execute(
                "UPDATE research_dawn_runtime_quarantine_checkpoints SET artifact_digest=("
                "SELECT c.artifact_digest FROM research_dawn_checkpoints c "
                "WHERE c.team_id=research_dawn_runtime_quarantine_checkpoints.team_id "
                "AND c.runtime_id=research_dawn_runtime_quarantine_checkpoints.runtime_id "
                "AND c.checkpoint_id=research_dawn_runtime_quarantine_checkpoints.checkpoint_id) "
                "WHERE artifact_digest IS NULL AND ("
                "SELECT c.artifact_digest FROM research_dawn_checkpoints c "
                "WHERE c.team_id=research_dawn_runtime_quarantine_checkpoints.team_id "
                "AND c.runtime_id=research_dawn_runtime_quarantine_checkpoints.runtime_id "
                "AND c.checkpoint_id=research_dawn_runtime_quarantine_checkpoints.checkpoint_id"
                ") IS NOT NULL AND ("
                "SELECT c.artifact_digest FROM research_dawn_checkpoints c "
                "WHERE c.team_id=research_dawn_runtime_quarantine_checkpoints.team_id "
                "AND c.runtime_id=research_dawn_runtime_quarantine_checkpoints.runtime_id "
                "AND c.checkpoint_id=research_dawn_runtime_quarantine_checkpoints.checkpoint_id"
                ") <> sha256"
            )
        finally:
            if quarantine_trigger is not None:
                connection.execute(str(quarantine_trigger["sql"]))

        # 旧版在睡眠采纳时曾把 checkpoint SHA 写进 loaded_artifact_digest。
        # 对仍与任一检查点文件 SHA 相同的值，不能猜成模型产物摘要。
        connection.execute(
            "UPDATE research_dawn_runtimes SET loaded_artifact_digest=NULL "
            "WHERE loaded_artifact_digest IS NOT NULL AND EXISTS ("
            "SELECT 1 FROM research_dawn_checkpoints c "
            "WHERE c.team_id=research_dawn_runtimes.team_id "
            "AND c.runtime_id=research_dawn_runtimes.runtime_id "
            "AND c.sha256=research_dawn_runtimes.loaded_artifact_digest)"
        )
        quarantine_identity_trigger = connection.execute(
            "SELECT sql FROM sqlite_schema WHERE type='trigger' "
            "AND name='research_dawn_runtime_quarantines_identity_immutable'"
        ).fetchone()
        if quarantine_identity_trigger is not None:
            connection.execute(
                "DROP TRIGGER research_dawn_runtime_quarantines_identity_immutable"
            )
        try:
            connection.execute(
                "UPDATE research_dawn_runtime_quarantines "
                "SET legacy_loaded_artifact_digest=NULL "
                "WHERE legacy_loaded_artifact_digest IS NOT NULL AND EXISTS ("
                "SELECT 1 FROM research_dawn_checkpoints c "
                "WHERE c.team_id=research_dawn_runtime_quarantines.team_id "
                "AND c.runtime_id=research_dawn_runtime_quarantines.runtime_id "
                "AND c.sha256=research_dawn_runtime_quarantines.legacy_loaded_artifact_digest)"
            )
        finally:
            if quarantine_identity_trigger is not None:
                connection.execute(str(quarantine_identity_trigger["sql"]))

    def _migrate_v5_recovery_targets(
        self, connection: sqlite3.Connection
    ) -> None:
        old_table = connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' "
            "AND name='research_dawn_sleep_recovery_targets_v4'"
        ).fetchone()
        if old_table is None:
            return
        old_rows = connection.execute(
            "SELECT * FROM research_dawn_sleep_recovery_targets_v4 "
            "ORDER BY team_id, runtime_id, decision_id"
        ).fetchall()
        for row in old_rows:
            runtime_row = connection.execute(
                "SELECT * FROM research_dawn_runtimes "
                "WHERE team_id=? AND runtime_id=?",
                (row["team_id"], row["runtime_id"]),
            ).fetchone()
            checkpoint_row = connection.execute(
                "SELECT * FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (row["team_id"], row["runtime_id"], row["checkpoint_id"]),
            ).fetchone()
            if runtime_row is None or checkpoint_row is None:
                continue
            if (
                str(checkpoint_row["loaded_version"])
                != str(row["loaded_version"])
                or int(checkpoint_row["runtime_generation"])
                != int(row["runtime_generation"])
                or int(checkpoint_row["parameter_epoch"])
                != int(row["parameter_epoch"])
                or str(checkpoint_row["registration_token"])
                != str(row["registration_token"])
                or int(checkpoint_row["registration_generation"])
                != int(row["registration_generation"])
                or not self._checkpoint_row_manifest_matches(
                    checkpoint_row, str(row["manifest_digest"])
                )
                or str(checkpoint_row["sha256"])
                != str(row["checkpoint_sha256"])
                or int(checkpoint_row["size_bytes"]) != int(row["size_bytes"])
                or str(checkpoint_row["relative_path"])
                != str(row["relative_path"])
            ):
                continue
            model_digest = None
            raw_checkpoint_digest = checkpoint_row["artifact_digest"]
            if (
                raw_checkpoint_digest is not None
                and str(raw_checkpoint_digest) != str(checkpoint_row["sha256"])
            ):
                model_digest = str(raw_checkpoint_digest)
            if model_digest is None and (
                runtime_row["loaded_version"] is not None
                and str(runtime_row["loaded_version"]) == str(row["loaded_version"])
                and int(runtime_row["runtime_generation"])
                == int(row["runtime_generation"])
                and int(runtime_row["parameter_epoch"])
                == int(row["parameter_epoch"])
            ):
                runtime_model_digest = self._runtime_loaded_model_digest(
                    connection, runtime_row
                )
                if runtime_model_digest is not None:
                    model_digest = runtime_model_digest
            legacy_target_digest = str(row["artifact_digest"])
            if legacy_target_digest != str(row["checkpoint_sha256"]):
                if model_digest is not None and legacy_target_digest != model_digest:
                    continue
                # 旧 target.artifact_digest 无法证明是模型摘要时，迁移为未知。
                model_digest = None if model_digest is None else model_digest
            connection.execute(
                "INSERT OR IGNORE INTO research_dawn_sleep_recovery_targets ("
                "team_id, runtime_id, decision_id, loaded_version, "
                "runtime_generation, parameter_epoch, artifact_digest, "
                "checkpoint_id, registration_token, registration_generation, "
                "manifest_digest, checkpoint_sha256, size_bytes, "
                "relative_path, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row["team_id"],
                    row["runtime_id"],
                    row["decision_id"],
                    row["loaded_version"],
                    int(row["runtime_generation"]),
                    int(row["parameter_epoch"]),
                    model_digest,
                    row["checkpoint_id"],
                    row["registration_token"],
                    int(row["registration_generation"]),
                    row["manifest_digest"],
                    row["checkpoint_sha256"],
                    int(row["size_bytes"]),
                    row["relative_path"],
                    row["created_at"],
                ),
            )
        connection.execute("DROP TABLE research_dawn_sleep_recovery_targets_v4")

    def _migrate_v5_data(
        self, connection: sqlite3.Connection, *, from_version: int
    ) -> None:
        self._migrate_v5_checkpoint_digests(connection)
        self._migrate_v5_recovery_targets(connection)
        migration_ms, migration_iso = self._now_parts()
        del migration_ms
        if from_version == 0:
            return
        for table in (
            "research_dawn_sleep_adoptions",
            "research_dawn_sleep_adoption_attempts",
        ):
            rows = connection.execute(
                f"SELECT team_id, runtime_id, decision_id, checkpoint_id "
                f"FROM {table} "
                "WHERE target_artifact_digest IS NULL "
                "AND state NOT IN ('confirmed','cancelled','superseded')"
            ).fetchall()
            for row in rows:
                checkpoint_row = connection.execute(
                    "SELECT * FROM research_dawn_checkpoints "
                    "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                    (row["team_id"], row["runtime_id"], row["checkpoint_id"]),
                ).fetchone()
                if checkpoint_row is None:
                    continue
                raw_model = checkpoint_row["artifact_digest"]
                if (
                    raw_model is None
                    or str(raw_model) == str(checkpoint_row["sha256"])
                ):
                    continue
                connection.execute(
                    f"UPDATE {table} SET target_artifact_digest=? "
                    "WHERE team_id=? AND runtime_id=? AND decision_id=? "
                    "AND state NOT IN ('confirmed','cancelled','superseded')",
                    (
                        str(raw_model),
                        row["team_id"],
                        row["runtime_id"],
                        row["decision_id"],
                    ),
                )

        recovery_rows = connection.execute(
            "SELECT r.*, rc.decision_id AS recovery_decision_id, "
            "rc.attempt_id AS recovery_attempt_id, "
            "rc.attempt_generation AS recovery_attempt_generation "
            "FROM research_dawn_runtimes r "
            "JOIN research_dawn_sleep_recovery_confirmations rc "
            "ON rc.team_id=r.team_id AND rc.runtime_id=r.runtime_id "
            "AND rc.decision_id=r.active_sleep_decision_id "
            "WHERE r.status='consolidating' "
            "AND r.safety_state='isolating' "
            "AND r.active_sleep_decision_id IS NOT NULL "
            "AND rc.state='awaiting_confirmation' "
            "ORDER BY r.team_id, r.runtime_id"
        ).fetchall()
        for runtime_row in recovery_rows:
            team_id = str(runtime_row["team_id"])
            runtime_id = str(runtime_row["runtime_id"])
            decision_id = str(runtime_row["recovery_decision_id"])
            quarantine = connection.execute(
                "SELECT * FROM research_dawn_runtime_quarantines "
                "WHERE team_id=? AND runtime_id=?",
                (team_id, runtime_id),
            ).fetchone()
            preferred_checkpoint_id = (
                str(quarantine["legacy_current_checkpoint_id"])
                if quarantine is not None
                and quarantine["legacy_current_checkpoint_id"] is not None
                else (
                    str(runtime_row["current_checkpoint_id"])
                    if runtime_row["current_checkpoint_id"] is not None
                    else None
                )
            )
            checkpoint_row, model_digest = self._v5_checkpoint_binding(
                connection,
                team_id=team_id,
                runtime_id=runtime_id,
                loaded_version=(
                    str(runtime_row["loaded_version"])
                    if runtime_row["loaded_version"] is not None
                    else None
                ),
                runtime_generation=int(runtime_row["runtime_generation"]),
                parameter_epoch=int(runtime_row["parameter_epoch"]),
                preferred_checkpoint_id=preferred_checkpoint_id,
            )
            reason = f"v{from_version}_awaiting_sleep_recovery"
            if quarantine is None:
                connection.execute(
                    "INSERT INTO research_dawn_runtime_quarantines ("
                    "team_id, runtime_id, reason, state, legacy_status, "
                    "legacy_loaded_version, legacy_loaded_manifest_json, "
                    "legacy_loaded_artifact_digest, legacy_runtime_generation, "
                    "legacy_parameter_epoch, legacy_active_sleep_decision_id, "
                    "legacy_current_checkpoint_id, legacy_fencing_epoch, created_at"
                    ") VALUES (?, ?, ?, 'awaiting_confirmation', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        team_id,
                        runtime_id,
                        reason,
                        runtime_row["status"],
                        runtime_row["loaded_version"],
                        runtime_row["loaded_manifest_json"],
                        model_digest,
                        int(runtime_row["runtime_generation"]),
                        int(runtime_row["parameter_epoch"]),
                        runtime_row["active_sleep_decision_id"],
                        (
                            str(checkpoint_row["checkpoint_id"])
                            if checkpoint_row is not None
                            else (
                                str(runtime_row["current_checkpoint_id"])
                                if runtime_row["current_checkpoint_id"] is not None
                                else None
                            )
                        ),
                        int(runtime_row["fencing_epoch"]),
                        migration_iso,
                    ),
                )
                new_revision = int(runtime_row["revision"]) + 1
                connection.execute(
                    "UPDATE research_dawn_runtimes SET safety_reason=?, "
                    "revision=?, updated_at=? WHERE team_id=? AND runtime_id=?",
                    (
                        reason,
                        new_revision,
                        migration_iso,
                        team_id,
                        runtime_id,
                    ),
                )
                self._append_history(
                    connection,
                    team_id=team_id,
                    runtime_id=runtime_id,
                    revision=new_revision,
                    event_type="schema_migration_sleep_recovery_isolated",
                    status="consolidating",
                    actor_id="system",
                    details={
                        "decisionId": decision_id,
                        "attemptId": str(runtime_row["recovery_attempt_id"]),
                        "reason": reason,
                    },
                    occurred_at=migration_iso,
                )
                self._append_audit(
                    connection,
                    team_id=team_id,
                    runtime_id=runtime_id,
                    command="migrate_v5_sleep_recovery_isolation",
                    actor_id="system",
                    details={"decisionId": decision_id, "reason": reason},
                    occurred_at=migration_iso,
                )
            if checkpoint_row is not None:
                existing_binding = connection.execute(
                    "SELECT * FROM research_dawn_runtime_quarantine_checkpoints "
                    "WHERE team_id=? AND runtime_id=?",
                    (team_id, runtime_id),
                ).fetchone()
                if existing_binding is None:
                    connection.execute(
                        "INSERT INTO research_dawn_runtime_quarantine_checkpoints ("
                        "team_id, runtime_id, checkpoint_id, registration_token, "
                        "registration_generation, manifest_digest, sha256, "
                        "size_bytes, relative_path, created_at, artifact_digest"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            team_id,
                            runtime_id,
                            str(checkpoint_row["checkpoint_id"]),
                            str(checkpoint_row["registration_token"]),
                            int(checkpoint_row["registration_generation"]),
                            str(checkpoint_row["manifest_digest"]),
                            str(checkpoint_row["sha256"]),
                            int(checkpoint_row["size_bytes"]),
                            str(checkpoint_row["relative_path"]),
                            str(checkpoint_row["created_at"]),
                            model_digest,
                        ),
                    )
                    existing_binding = connection.execute(
                        "SELECT * FROM research_dawn_runtime_quarantine_checkpoints "
                        "WHERE team_id=? AND runtime_id=?",
                        (team_id, runtime_id),
                    ).fetchone()
                if existing_binding is not None and (
                    str(existing_binding["checkpoint_id"])
                    != str(checkpoint_row["checkpoint_id"])
                    or str(existing_binding["registration_token"])
                    != str(checkpoint_row["registration_token"])
                    or int(existing_binding["registration_generation"])
                    != int(checkpoint_row["registration_generation"])
                    or not self._checkpoint_row_manifest_matches(
                        checkpoint_row, str(existing_binding["manifest_digest"])
                    )
                    or str(existing_binding["sha256"])
                    != str(checkpoint_row["sha256"])
                    or int(existing_binding["size_bytes"])
                    != int(checkpoint_row["size_bytes"])
                    or str(existing_binding["relative_path"])
                    != str(checkpoint_row["relative_path"])
                ):
                    continue
                if model_digest is None and existing_binding["artifact_digest"] is not None:
                    raw_binding_digest = str(existing_binding["artifact_digest"])
                    if raw_binding_digest != str(checkpoint_row["sha256"]):
                        model_digest = raw_binding_digest
                connection.execute(
                    "INSERT OR IGNORE INTO research_dawn_sleep_recovery_targets ("
                    "team_id, runtime_id, decision_id, loaded_version, "
                    "runtime_generation, parameter_epoch, artifact_digest, "
                    "checkpoint_id, registration_token, registration_generation, "
                    "manifest_digest, checkpoint_sha256, size_bytes, "
                    "relative_path, created_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        team_id,
                        runtime_id,
                        decision_id,
                        str(runtime_row["loaded_version"]),
                        int(runtime_row["runtime_generation"]),
                        int(runtime_row["parameter_epoch"]),
                        model_digest,
                        str(checkpoint_row["checkpoint_id"]),
                        str(checkpoint_row["registration_token"]),
                        int(checkpoint_row["registration_generation"]),
                        str(checkpoint_row["manifest_digest"]),
                        str(checkpoint_row["sha256"]),
                        int(checkpoint_row["size_bytes"]),
                        str(checkpoint_row["relative_path"]),
                        migration_iso,
                    ),
                )

    def _assert_schema(self, connection: sqlite3.Connection) -> None:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version != SCHEMA_VERSION:
            raise ResearchDawnSchemaError(
                f"Dawn 运行时库模式版本 {version} 不受支持"
            )

    def _now_parts(self) -> tuple[int, str]:
        value = self._clock()
        if not isinstance(value, datetime):
            raise ResearchDawnValidationError("clock 必须返回 datetime")
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        now_ms = int(value.astimezone(UTC).timestamp() * 1000)
        return now_ms, _format_time(now_ms)

    def _authorize_artifact(
        self,
        *,
        team_id: str,
        model_id: str,
        version_id: str,
        artifact_digest: str | None,
        require_digest: bool = False,
    ) -> None:
        authorizer = self._artifact_authorizer
        if authorizer is None:
            return
        if require_digest and artifact_digest is None:
            raise ResearchDawnArtifactAuthorizationError(
                "注入授权器时必须绑定模型产物摘要",
                reason="artifact_digest_required",
                team_id=team_id,
                version_id=version_id,
                artifact_digest=None,
            )
        method = getattr(authorizer, "authorize_artifact", None)
        try:
            if callable(method):
                allowed = method(
                    team_id=team_id,
                    model_id=model_id,
                    version_id=version_id,
                    artifact_digest=artifact_digest,
                )
            else:
                allowed = authorizer(
                    team_id=team_id,
                    model_id=model_id,
                    version_id=version_id,
                    artifact_digest=artifact_digest,
                )
        except ResearchDawnArtifactAuthorizationError:
            raise
        except Exception as error:
            raise ResearchDawnArtifactAuthorizationError(
                "R3 授权回调执行失败",
                reason="authorizer_error",
                team_id=team_id,
                version_id=version_id,
                artifact_digest=artifact_digest,
            ) from error
        if not isinstance(allowed, bool):
            raise ResearchDawnValidationError(
                "artifact_authorizer 必须返回 bool"
            )
        if not allowed:
            raise ResearchDawnArtifactAuthorizationError(
                f"R3 授权拒绝版本 {version_id} 或产物摘要",
                reason="artifact_not_authorized",
                team_id=team_id,
                version_id=version_id,
                artifact_digest=artifact_digest,
            )

    @contextmanager
    def _artifact_authorization_guard(
        self,
        *,
        team_id: str,
        model_id: str,
        version_id: str,
        artifact_digest: str | None,
    ) -> Iterator[None]:
        """可选的提交保护：若授权器提供 guard，则覆盖最终校验与 R4 COMMIT。"""

        authorizer = self._artifact_authorizer
        method = (
            getattr(authorizer, "authorize_artifact_guard", None)
            if authorizer is not None
            else None
        )
        if not callable(method):
            yield
            return
        try:
            guard = method(
                team_id=team_id,
                model_id=model_id,
                version_id=version_id,
                artifact_digest=artifact_digest,
            )
        except ResearchDawnArtifactAuthorizationError:
            raise
        except Exception as error:
            raise ResearchDawnArtifactAuthorizationError(
                "R3 授权 guard 创建失败",
                reason="authorizer_error",
                team_id=team_id,
                version_id=version_id,
                artifact_digest=artifact_digest,
            ) from error
        enter = getattr(guard, "__enter__", None)
        exit_ = getattr(guard, "__exit__", None)
        if not callable(enter) or not callable(exit_):
            raise ResearchDawnValidationError(
                "authorize_artifact_guard 必须返回上下文管理器"
            )
        try:
            entered = enter()
        except ResearchDawnArtifactAuthorizationError:
            raise
        except Exception as error:
            raise ResearchDawnArtifactAuthorizationError(
                "R3 授权 guard 进入失败",
                reason="authorizer_error",
                team_id=team_id,
                version_id=version_id,
                artifact_digest=artifact_digest,
            ) from error
        try:
            yield entered
        except BaseException as error:
            try:
                suppressed = exit_(type(error), error, error.__traceback__)
            except ResearchDawnArtifactAuthorizationError:
                raise
            except Exception as exit_error:
                raise ResearchDawnArtifactAuthorizationError(
                    "R3 授权 guard 退出失败",
                    reason="authorizer_error",
                    team_id=team_id,
                    version_id=version_id,
                    artifact_digest=artifact_digest,
                ) from exit_error
            if suppressed:
                raise ResearchDawnArtifactAuthorizationError(
                    "R3 授权 guard 不得吞掉写入异常",
                    reason="authorizer_error",
                    team_id=team_id,
                    version_id=version_id,
                    artifact_digest=artifact_digest,
                )
            raise
        else:
            try:
                suppressed = exit_(None, None, None)
            except ResearchDawnArtifactAuthorizationError:
                raise
            except Exception as error:
                raise ResearchDawnArtifactAuthorizationError(
                    "R3 授权 guard 退出失败",
                    reason="authorizer_error",
                    team_id=team_id,
                    version_id=version_id,
                    artifact_digest=artifact_digest,
                ) from error
            if suppressed:
                raise ResearchDawnArtifactAuthorizationError(
                    "R3 授权 guard 不得吞掉提交结果",
                    reason="authorizer_error",
                    team_id=team_id,
                    version_id=version_id,
                    artifact_digest=artifact_digest,
                )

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
        self,
        mutation: Callable[[sqlite3.Connection, int, str], Any],
        *,
        before_commit: Callable[[sqlite3.Connection, int, str], None] | None = None,
    ) -> Any:
        connection = self._connect()
        try:
            self._assert_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                now_ms, now_iso = self._now_parts()
                connection.execute("SAVEPOINT dawn_mutation")
                try:
                    result = mutation(connection, now_ms, now_iso)
                    if before_commit is not None:
                        before_commit(connection, now_ms, now_iso)
                except ResearchDawnLeaseError as error:
                    connection.execute("ROLLBACK TO dawn_mutation")
                    connection.execute("RELEASE dawn_mutation")
                    if (
                        error.observed_expiration_ms is not None
                        and error.team_id is not None
                        and error.lease_id is not None
                    ):
                        # 到期判断与不可逆标记必须留在同一个持锁事务内完成；
                        # 先撤销本次业务写入，再提交租约到期事实。
                        self._record_lease_expiration_in_tx(
                            connection,
                            team_id=error.team_id,
                            runtime_id=error.runtime_id,
                            lease_id=error.lease_id,
                            expired_at_ms=error.observed_expiration_ms,
                            occurred_at=now_iso,
                            details={
                                "expiredAtMs": error.observed_expiration_ms,
                                "reason": "observed_expiration_boundary",
                            },
                        )
                        connection.execute("COMMIT")
                        error.expiration_recorded = True
                    else:
                        connection.execute("ROLLBACK")
                    raise
                except BaseException:
                    connection.execute("ROLLBACK TO dawn_mutation")
                    connection.execute("RELEASE dawn_mutation")
                    connection.execute("ROLLBACK")
                    raise
                else:
                    connection.execute("RELEASE dawn_mutation")
                    connection.execute("COMMIT")
                    return result
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        finally:
            connection.close()

    def _record_lease_expiration_in_tx(
        self,
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_id: str,
        lease_id: str,
        expired_at_ms: int,
        occurred_at: str,
        details: Mapping[str, Any] | None = None,
    ) -> bool:
        """在调用方已持有的写事务内提交不可逆到期标记。"""

        lease_row = connection.execute(
            "SELECT * FROM research_dawn_leases "
            "WHERE team_id=? AND runtime_id=? AND lease_id=?",
            (team_id, runtime_id, lease_id),
        ).fetchone()
        if (
            lease_row is None
            or lease_row["ended_at_ms"] is not None
            or int(lease_row["expires_at_ms"]) > expired_at_ms
        ):
            return False
        connection.execute(
            "UPDATE research_dawn_leases SET ended_at_ms=?, "
            "end_reason='expired' WHERE team_id=? AND lease_id=? "
            "AND ended_at_ms IS NULL",
            (expired_at_ms, team_id, lease_id),
        )
        runtime_row = self._load_runtime(
            connection, team_id=team_id, runtime_id=runtime_id
        )
        new_revision = int(runtime_row["revision"]) + 1
        connection.execute(
            "UPDATE research_dawn_runtimes SET revision=?, updated_at=? "
            "WHERE team_id=? AND runtime_id=?",
            (new_revision, occurred_at, team_id, runtime_id),
        )
        self._append_history(
            connection,
            team_id=team_id,
            runtime_id=runtime_id,
            revision=new_revision,
            event_type="lease_expired",
            status=str(runtime_row["status"]),
            actor_id=str(lease_row["holder_id"]),
            holder_id=str(lease_row["holder_id"]),
            lease_id=lease_id,
            fencing_epoch=int(lease_row["fencing_epoch"]),
            details=details or {"expiredAtMs": expired_at_ms},
            occurred_at=occurred_at,
        )
        self._append_audit(
            connection,
            team_id=team_id,
            runtime_id=runtime_id,
            command="expire_lease",
            actor_id="system",
            holder_id=str(lease_row["holder_id"]),
            lease_id=lease_id,
            fencing_epoch=int(lease_row["fencing_epoch"]),
            details=details or {"expiredAtMs": expired_at_ms},
            occurred_at=occurred_at,
        )
        return True

    # ------------------------------------------------------------------
    # 行到只读快照的转换
    # ------------------------------------------------------------------

    @staticmethod
    def _compatibility_json(manifest: DawnCompatibilityManifest) -> str:
        return _canonical_json(manifest.as_dict())

    @classmethod
    def _runtime_snapshot(cls, row: sqlite3.Row) -> DawnRuntimeSnapshot:
        manifest = _manifest_from_json(row["compatibility_manifest_json"])
        if manifest is None:
            raise ResearchDawnSchemaError("runtime 缺少兼容清单")
        loaded_manifest = _manifest_from_json(row["loaded_manifest_json"])
        loaded_version = row["loaded_version"]
        loaded_artifact_digest = row["loaded_artifact_digest"]
        return DawnRuntimeSnapshot(
            team_id=str(row["team_id"]),
            runtime_id=str(row["runtime_id"]),
            model_id=str(row["model_id"]),
            desired_active_version=str(row["desired_active_version"]),
            loaded_version=str(loaded_version) if loaded_version is not None else None,
            desired_matches_loaded=(
                loaded_version is not None
                and str(loaded_version) == str(row["desired_active_version"])
            ),
            compatibility_manifest=manifest,
            loaded_compatibility_manifest=loaded_manifest,
            parameter_epoch=int(row["parameter_epoch"]),
            runtime_generation=int(row["runtime_generation"]),
            status=str(row["status"]),
            active_sleep_decision_id=(
                str(row["active_sleep_decision_id"])
                if row["active_sleep_decision_id"] is not None
                else None
            ),
            current_checkpoint_id=(
                str(row["current_checkpoint_id"])
                if row["current_checkpoint_id"] is not None
                else None
            ),
            revision=int(row["revision"]),
            fencing_epoch=int(row["fencing_epoch"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            loaded_artifact_digest=(
                str(loaded_artifact_digest)
                if loaded_artifact_digest is not None
                else None
            ),
            safety_state=str(row["safety_state"]),
            safety_reason=(
                str(row["safety_reason"])
                if row["safety_reason"] is not None
                else None
            ),
        )

    @staticmethod
    def _isolation_snapshot(row: sqlite3.Row) -> DawnRuntimeIsolationSnapshot:
        return DawnRuntimeIsolationSnapshot(
            team_id=str(row["team_id"]),
            runtime_id=str(row["runtime_id"]),
            reason=str(row["reason"]),
            state=str(row["state"]),
            legacy_status=str(row["legacy_status"]),
            legacy_loaded_version=(
                str(row["legacy_loaded_version"])
                if row["legacy_loaded_version"] is not None
                else None
            ),
            legacy_runtime_generation=int(row["legacy_runtime_generation"]),
            legacy_parameter_epoch=int(row["legacy_parameter_epoch"]),
            legacy_active_sleep_decision_id=(
                str(row["legacy_active_sleep_decision_id"])
                if row["legacy_active_sleep_decision_id"] is not None
                else None
            ),
            attempt_generation=int(row["attempt_generation"]),
            current_attempt_id=(
                str(row["current_attempt_id"])
                if row["current_attempt_id"] is not None
                else None
            ),
            created_at=str(row["created_at"]),
            cleared_at=(
                str(row["cleared_at"]) if row["cleared_at"] is not None else None
            ),
            legacy_loaded_artifact_digest=(
                str(row["legacy_loaded_artifact_digest"])
                if row["legacy_loaded_artifact_digest"] is not None
                else None
            ),
        )

    @staticmethod
    def _activation_attempt_snapshot(
        row: sqlite3.Row,
    ) -> DawnRuntimeActivationAttempt:
        manifest = _manifest_from_json(row["target_loaded_manifest_json"])
        if manifest is None:
            raise ResearchDawnSchemaError("runtime activation 缺少兼容清单")
        return DawnRuntimeActivationAttempt(
            team_id=str(row["team_id"]),
            runtime_id=str(row["runtime_id"]),
            attempt_generation=int(row["attempt_generation"]),
            attempt_id=str(row["attempt_id"]),
            mode=str(row["mode"]),
            target_loaded_version=str(row["target_loaded_version"]),
            target_loaded_manifest=manifest,
            target_loaded_artifact_digest=(
                str(row["target_loaded_artifact_digest"])
                if row["target_loaded_artifact_digest"] is not None
                else None
            ),
            target_runtime_generation=int(row["target_runtime_generation"]),
            target_parameter_epoch=int(row["target_parameter_epoch"]),
            state=str(row["state"]),
            started_at=str(row["started_at"]),
            started_by=str(row["started_by"]),
            started_holder_id=str(row["started_holder_id"]),
            started_lease_id=str(row["started_lease_id"]),
            started_fencing_epoch=int(row["started_fencing_epoch"]),
            updated_at=str(row["updated_at"]),
            receipt_id=(
                str(row["receipt_id"]) if row["receipt_id"] is not None else None
            ),
            confirmed_at=(
                str(row["confirmed_at"])
                if row["confirmed_at"] is not None
                else None
            ),
            failure_reason=(
                str(row["failure_reason"])
                if row["failure_reason"] is not None
                else None
            ),
        )

    @staticmethod
    def _lease_snapshot(
        row: sqlite3.Row, *, now_ms: int | None = None
    ) -> DawnLeaseSnapshot:
        ended_at_ms = row["ended_at_ms"]
        expires_at_ms = int(row["expires_at_ms"])
        active = ended_at_ms is None and (
            now_ms is None or now_ms < expires_at_ms
        )
        return DawnLeaseSnapshot(
            team_id=str(row["team_id"]),
            runtime_id=str(row["runtime_id"]),
            lease_id=str(row["lease_id"]),
            holder_id=str(row["holder_id"]),
            fencing_epoch=int(row["fencing_epoch"]),
            ttl_ms=int(row["ttl_ms"]),
            acquired_at_ms=int(row["acquired_at_ms"]),
            expires_at_ms=expires_at_ms,
            last_heartbeat_at_ms=int(row["last_heartbeat_at_ms"]),
            ended_at_ms=int(ended_at_ms) if ended_at_ms is not None else None,
            end_reason=(
                str(row["end_reason"]) if row["end_reason"] is not None else None
            ),
            active=active,
            acquired_at=_format_time(int(row["acquired_at_ms"])),
            expires_at=_format_time(expires_at_ms),
            last_heartbeat_at=_format_time(int(row["last_heartbeat_at_ms"])),
        )

    @staticmethod
    def _observation_snapshot(row: sqlite3.Row) -> DawnObservationSnapshot:
        return DawnObservationSnapshot(
            team_id=str(row["team_id"]),
            runtime_id=str(row["runtime_id"]),
            holder_id=str(row["holder_id"]),
            local_sequence=int(row["local_sequence"]),
            event_id=str(row["event_id"]),
            idempotency_key=str(row["idempotency_key"]),
            event_type=str(row["event_type"]),
            payload=json.loads(row["payload_json"]),
            request_digest=str(row["request_digest"]),
            captured_at=str(row["captured_at"]),
            received_at=str(row["received_at"]),
            fencing_epoch=int(row["fencing_epoch"]),
        )

    @staticmethod
    def _ack_snapshot(row: sqlite3.Row) -> DawnAckCursorSnapshot:
        return DawnAckCursorSnapshot(
            team_id=str(row["team_id"]),
            runtime_id=str(row["runtime_id"]),
            holder_id=str(row["holder_id"]),
            acked_sequence=int(row["acked_sequence"]),
            updated_at=str(row["updated_at"]),
            lease_id=str(row["lease_id"]),
            fencing_epoch=int(row["fencing_epoch"]),
        )

    @staticmethod
    def _telemetry_snapshot(row: sqlite3.Row) -> DawnTelemetryAggregate:
        return DawnTelemetryAggregate(
            team_id=str(row["team_id"]),
            runtime_id=str(row["runtime_id"]),
            bucket_start_ms=int(row["bucket_start_ms"]),
            bucket_end_ms=int(row["bucket_end_ms"]),
            batch_count=int(row["batch_count"]),
            ticks=int(row["ticks"]),
            neural_updates=int(row["neural_updates"]),
            nanbeige_calls=int(row["nanbeige_calls"]),
            sleep_requests=int(row["sleep_requests"]),
            errors=int(row["errors"]),
            latency_ms_sum=float(row["latency_ms_sum"]),
            latency_ms_max=float(row["latency_ms_max"]),
            checkpoint_count=int(row["checkpoint_count"]),
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _checkpoint_snapshot(
        connection: sqlite3.Connection, row: sqlite3.Row
    ) -> DawnCheckpointSnapshot:
        key = (row["team_id"], row["runtime_id"], row["checkpoint_id"])
        pinned = (
            connection.execute(
                "SELECT 1 FROM research_dawn_checkpoint_pins "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                key,
            ).fetchone()
            is not None
        )
        recovery_pending = (
            connection.execute(
                "SELECT 1 FROM research_dawn_recovery_references "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                key,
            ).fetchone()
            is not None
        )
        manifest = _manifest_from_json(row["compatibility_manifest_json"])
        if manifest is None:
            raise ResearchDawnSchemaError("checkpoint 缺少兼容清单")
        return DawnCheckpointSnapshot(
            team_id=str(row["team_id"]),
            runtime_id=str(row["runtime_id"]),
            checkpoint_id=str(row["checkpoint_id"]),
            relative_path=str(row["relative_path"]),
            sha256=str(row["sha256"]),
            size_bytes=int(row["size_bytes"]),
            runtime_generation=int(row["runtime_generation"]),
            parameter_epoch=int(row["parameter_epoch"]),
            session_revision=int(row["session_revision"]),
            loaded_version=str(row["loaded_version"]),
            compatibility_manifest=manifest,
            pinned=pinned,
            recovery_pending=recovery_pending,
            created_at=str(row["created_at"]),
            created_at_ms=int(row["created_at_ms"]),
            registered_by=str(row["registered_by"]),
            holder_id=str(row["holder_id"]),
            lease_id=str(row["lease_id"]),
            fencing_epoch=int(row["fencing_epoch"]),
            registration_token=(
                str(row["registration_token"])
                if row["registration_token"] is not None
                else ""
            ),
            registration_generation=int(row["registration_generation"]),
            artifact_digest=(
                str(row["artifact_digest"])
                if row["artifact_digest"] is not None
                else None
            ),
        )

    @staticmethod
    def _sleep_snapshot(
        connection: sqlite3.Connection,
        row: sqlite3.Row,
        adoption_row: sqlite3.Row | None = None,
    ) -> DawnSleepRequestSnapshot:
        adoption_state = "none"
        adoption_checkpoint_id = None
        adoption_generation = None
        adoption_parameter_epoch = None
        adoption_receipt_id = None
        adoption_reason = None
        adoption_artifact_digest = None
        if adoption_row is not None:
            adoption_state = str(adoption_row["state"])
            adoption_checkpoint_id = str(adoption_row["checkpoint_id"])
            adoption_generation = int(adoption_row["target_runtime_generation"])
            adoption_parameter_epoch = int(adoption_row["target_parameter_epoch"])
            adoption_artifact_digest = (
                str(adoption_row["target_artifact_digest"])
                if adoption_row["target_artifact_digest"] is not None
                else None
            )
            if adoption_row["receipt_id"] is not None:
                adoption_receipt_id = str(adoption_row["receipt_id"])
            if adoption_row["failure_reason"] is not None:
                adoption_reason = str(adoption_row["failure_reason"])
        attempt_row = connection.execute(
            "SELECT * FROM research_dawn_sleep_adoption_attempts "
            "WHERE team_id=? AND runtime_id=? AND decision_id=? "
            "ORDER BY attempt_generation DESC LIMIT 1",
            (row["team_id"], row["runtime_id"], row["decision_id"]),
        ).fetchone()
        recovery_row = connection.execute(
            "SELECT * FROM research_dawn_sleep_recovery_confirmations "
            "WHERE team_id=? AND runtime_id=? AND decision_id=?",
            (row["team_id"], row["runtime_id"], row["decision_id"]),
        ).fetchone()
        return DawnSleepRequestSnapshot(
            team_id=str(row["team_id"]),
            runtime_id=str(row["runtime_id"]),
            decision_id=str(row["decision_id"]),
            base_parameter_epoch=int(row["base_parameter_epoch"]),
            source_revision=int(row["source_revision"]),
            evidence=json.loads(row["evidence_json"]),
            status=str(row["status"]),
            requested_by=str(row["requested_by"]),
            request_holder_id=str(row["request_holder_id"]),
            request_lease_id=str(row["request_lease_id"]),
            request_fencing_epoch=int(row["request_fencing_epoch"]),
            created_at=str(row["created_at"]),
            request_digest=str(row["request_digest"]),
            resolved_at=(
                str(row["resolved_at"]) if row["resolved_at"] is not None else None
            ),
            resolved_holder_id=(
                str(row["resolved_holder_id"])
                if row["resolved_holder_id"] is not None
                else None
            ),
            resolved_fencing_epoch=(
                int(row["resolved_fencing_epoch"])
                if row["resolved_fencing_epoch"] is not None
                else None
            ),
            resolution_checkpoint_id=(
                str(row["resolution_checkpoint_id"])
                if row["resolution_checkpoint_id"] is not None
                else None
            ),
            new_runtime_generation=(
                int(row["new_runtime_generation"])
                if row["new_runtime_generation"] is not None
                else None
            ),
            new_parameter_epoch=(
                int(row["new_parameter_epoch"])
                if row["new_parameter_epoch"] is not None
                else None
            ),
            reason=str(row["reason"]) if row["reason"] is not None else None,
            adoption_state=adoption_state,
            adoption_checkpoint_id=adoption_checkpoint_id,
            adoption_runtime_generation=adoption_generation,
            adoption_parameter_epoch=adoption_parameter_epoch,
            adoption_receipt_id=adoption_receipt_id,
            adoption_reason=adoption_reason,
            adoption_attempt_id=(
                str(attempt_row["attempt_id"])
                if attempt_row is not None
                else None
            ),
            adoption_attempt_generation=(
                int(attempt_row["attempt_generation"])
                if attempt_row is not None
                else None
            ),
            recovery_state=(
                str(recovery_row["state"])
                if recovery_row is not None
                else None
            ),
            recovery_required_action=(
                str(recovery_row["required_action"])
                if recovery_row is not None
                else None
            ),
            recovery_confirmed_outcome=(
                str(recovery_row["state"])
                if recovery_row is not None
                and str(recovery_row["state"]) in {"cancelled", "restored"}
                else None
            ),
            recovery_receipt_id=(
                str(recovery_row["receipt_id"])
                if recovery_row is not None
                and recovery_row["receipt_id"] is not None
                else None
            ),
            adoption_artifact_digest=adoption_artifact_digest,
        )

    @staticmethod
    def _history_snapshot(row: sqlite3.Row) -> DawnHistoryEvent:
        return DawnHistoryEvent(
            sequence=int(row["sequence"]),
            team_id=str(row["team_id"]),
            runtime_id=str(row["runtime_id"]),
            revision=int(row["revision"]),
            event_type=str(row["event_type"]),
            status=str(row["status"]),
            actor_id=str(row["actor_id"]),
            holder_id=str(row["holder_id"]) if row["holder_id"] is not None else None,
            lease_id=str(row["lease_id"]) if row["lease_id"] is not None else None,
            fencing_epoch=(
                int(row["fencing_epoch"])
                if row["fencing_epoch"] is not None
                else None
            ),
            details=json.loads(row["details_json"]),
            occurred_at=str(row["occurred_at"]),
        )

    @staticmethod
    def _audit_snapshot(row: sqlite3.Row) -> DawnAuditEvent:
        return DawnAuditEvent(
            sequence=int(row["sequence"]),
            team_id=str(row["team_id"]),
            runtime_id=str(row["runtime_id"]),
            command=str(row["command"]),
            actor_id=str(row["actor_id"]),
            holder_id=str(row["holder_id"]) if row["holder_id"] is not None else None,
            lease_id=str(row["lease_id"]) if row["lease_id"] is not None else None,
            fencing_epoch=(
                int(row["fencing_epoch"])
                if row["fencing_epoch"] is not None
                else None
            ),
            details=json.loads(row["details_json"]),
            occurred_at=str(row["occurred_at"]),
        )

    # ------------------------------------------------------------------
    # 通用行加载、事件与租约校验
    # ------------------------------------------------------------------

    @staticmethod
    def _load_runtime(
        connection: sqlite3.Connection, *, team_id: str, runtime_id: str
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM research_dawn_runtimes WHERE team_id=? AND runtime_id=?",
            (team_id, runtime_id),
        ).fetchone()
        if row is None:
            raise ResearchDawnNotFoundError("runtime 不存在或不属于当前团队")
        return row

    @staticmethod
    def _load_checkpoint(
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_id: str,
        checkpoint_id: str,
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM research_dawn_checkpoints "
            "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
            (team_id, runtime_id, checkpoint_id),
        ).fetchone()
        if row is None:
            raise ResearchDawnNotFoundError(
                "checkpoint 不存在或不属于当前 runtime"
            )
        return row

    @staticmethod
    def _load_quarantine_checkpoint_binding(
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_id: str,
    ) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT * FROM research_dawn_runtime_quarantine_checkpoints "
            "WHERE team_id=? AND runtime_id=?",
            (team_id, runtime_id),
        ).fetchone()

    @staticmethod
    def _checkpoint_row_manifest_digests(row: sqlite3.Row) -> tuple[str, str] | None:
        compatibility = _manifest_from_json(row["compatibility_manifest_json"])
        if compatibility is None:
            return None
        try:
            manifest = DawnCheckpointManifest(
                checkpoint_id=str(row["checkpoint_id"]),
                relative_path=str(row["relative_path"]),
                sha256=str(row["sha256"]),
                size_bytes=int(row["size_bytes"]),
                runtime_generation=int(row["runtime_generation"]),
                parameter_epoch=int(row["parameter_epoch"]),
                session_revision=int(row["session_revision"]),
                loaded_version=str(row["loaded_version"]),
                compatibility_manifest=compatibility,
                artifact_digest=(
                    str(row["artifact_digest"])
                    if row["artifact_digest"] is not None
                    else None
                ),
            )
        except (TypeError, ValueError):
            return None
        return (
            _manifest_digest(manifest),
            _manifest_digest(manifest, include_artifact_digest=False),
        )

    @classmethod
    def _checkpoint_row_manifest_matches(
        cls, row: sqlite3.Row, expected_digest: str
    ) -> bool:
        digests = cls._checkpoint_row_manifest_digests(row)
        return digests is not None and expected_digest in digests

    @staticmethod
    def _runtime_loaded_model_digest(
        connection: sqlite3.Connection, runtime_row: sqlite3.Row
    ) -> str | None:
        """返回可信的已加载模型产物摘要；旧版误把检查点 SHA 写入时视为未知。"""

        raw = runtime_row["loaded_artifact_digest"]
        if raw is None:
            return None
        digest = str(raw)
        collision = connection.execute(
            "SELECT 1 FROM research_dawn_checkpoints "
            "WHERE team_id=? AND runtime_id=? AND sha256=? LIMIT 1",
            (
                str(runtime_row["team_id"]),
                str(runtime_row["runtime_id"]),
                digest,
            ),
        ).fetchone()
        if collision is not None:
            return None
        return digest

    def _load_validated_legacy_checkpoint(
        self,
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_id: str,
        quarantine: sqlite3.Row,
    ) -> tuple[sqlite3.Row, sqlite3.Row, str | None]:
        """校验隔离绑定的旧检查点；分别返回模型摘要与检查点文件 SHA。"""

        checkpoint_id = quarantine["legacy_current_checkpoint_id"]
        if checkpoint_id is None:
            raise ResearchDawnSleepError(
                "隔离记录没有绑定可验证的旧检查点",
                reason="legacy_checkpoint_binding_missing",
                runtime_id=runtime_id,
            )
        binding = self._load_quarantine_checkpoint_binding(
            connection, team_id=team_id, runtime_id=runtime_id
        )
        if binding is None or str(binding["checkpoint_id"]) != str(checkpoint_id):
            raise ResearchDawnSleepError(
                "隔离记录缺少与旧 current_checkpoint 匹配的登记身份绑定",
                reason="legacy_checkpoint_binding_missing",
                runtime_id=runtime_id,
            )
        checkpoint = connection.execute(
            "SELECT * FROM research_dawn_checkpoints "
            "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
            (team_id, runtime_id, str(checkpoint_id)),
        ).fetchone()
        if checkpoint is None:
            raise ResearchDawnSleepError(
                "旧检查点登记已不存在，无法安全解除隔离",
                reason="legacy_checkpoint_missing",
                runtime_id=runtime_id,
            )
        checkpoint_fields_match = (
            checkpoint["registration_token"] is not None
            and str(checkpoint["registration_token"])
            == str(binding["registration_token"])
            and int(checkpoint["registration_generation"])
            == int(binding["registration_generation"])
            and str(checkpoint["manifest_digest"])
            == str(binding["manifest_digest"])
            and str(checkpoint["sha256"]) == str(binding["sha256"])
            and int(checkpoint["size_bytes"]) == int(binding["size_bytes"])
            and str(checkpoint["relative_path"])
            == str(binding["relative_path"])
            and self._checkpoint_row_manifest_matches(
                checkpoint, str(binding["manifest_digest"])
            )
        )
        legacy_fits_checkpoint = (
            quarantine["legacy_loaded_version"] is not None
            and str(checkpoint["loaded_version"])
            == str(quarantine["legacy_loaded_version"])
            and int(checkpoint["runtime_generation"])
            == int(quarantine["legacy_runtime_generation"])
            and int(checkpoint["parameter_epoch"])
            == int(quarantine["legacy_parameter_epoch"])
        )
        checkpoint_sha = str(checkpoint["sha256"])
        checkpoint_model = (
            str(checkpoint["artifact_digest"])
            if checkpoint["artifact_digest"] is not None
            and str(checkpoint["artifact_digest"]) != checkpoint_sha
            else None
        )
        binding_model = (
            str(binding["artifact_digest"])
            if binding["artifact_digest"] is not None
            and str(binding["artifact_digest"]) != checkpoint_sha
            else None
        )
        legacy_raw = quarantine["legacy_loaded_artifact_digest"]
        legacy_model: str | None = None
        if legacy_raw is not None and str(legacy_raw) != checkpoint_sha:
            legacy_model = str(legacy_raw)
        model_candidates = {
            value
            for value in (checkpoint_model, binding_model, legacy_model)
            if value is not None
        }
        model_digest = next(iter(model_candidates), None)
        if (
            not checkpoint_fields_match
            or not legacy_fits_checkpoint
            or len(model_candidates) > 1
        ):
            raise ResearchDawnSleepError(
                "旧检查点已被替换，登记身份、摘要或 legacy 状态不一致",
                reason="legacy_checkpoint_identity_mismatch",
                runtime_id=runtime_id,
            )
        return binding, checkpoint, model_digest

    def _quarantine_model_digest(
        self, connection: sqlite3.Connection, quarantine: sqlite3.Row
    ) -> str | None:
        """返回隔离记录可证明的模型摘要；缺失或相互矛盾时一律视为未知。"""

        team_id = str(quarantine["team_id"])
        runtime_id = str(quarantine["runtime_id"])
        candidates: set[str] = set()
        checkpoint_shas = {
            str(row["sha256"])
            for row in connection.execute(
                "SELECT sha256 FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=?",
                (team_id, runtime_id),
            ).fetchall()
        }
        legacy_raw = quarantine["legacy_loaded_artifact_digest"]
        if legacy_raw is not None:
            legacy_digest = str(legacy_raw)
            if legacy_digest not in checkpoint_shas:
                candidates.add(legacy_digest)
        binding = self._load_quarantine_checkpoint_binding(
            connection, team_id=team_id, runtime_id=runtime_id
        )
        if binding is not None and binding["artifact_digest"] is not None:
            binding_digest = str(binding["artifact_digest"])
            if binding_digest != str(binding["sha256"]):
                candidates.add(binding_digest)
        runtime_row = connection.execute(
            "SELECT * FROM research_dawn_runtimes "
            "WHERE team_id=? AND runtime_id=?",
            (team_id, runtime_id),
        ).fetchone()
        if runtime_row is not None:
            runtime_digest = self._runtime_loaded_model_digest(
                connection, runtime_row
            )
            if runtime_digest is not None:
                candidates.add(runtime_digest)
        if len(candidates) == 1:
            return next(iter(candidates))
        return None

    def _find_loaded_recovery_checkpoint(
        self, connection: sqlite3.Connection, runtime_row: sqlite3.Row
    ) -> tuple[sqlite3.Row, str | None] | None:
        if runtime_row["loaded_version"] is None:
            return None
        team_id = str(runtime_row["team_id"])
        runtime_id = str(runtime_row["runtime_id"])
        current_checkpoint_id = runtime_row["current_checkpoint_id"]
        if current_checkpoint_id is not None:
            candidates = connection.execute(
                "SELECT * FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (team_id, runtime_id, str(current_checkpoint_id)),
            ).fetchall()
        else:
            candidates = connection.execute(
                "SELECT * FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? AND loaded_version=? "
                "AND runtime_generation=? AND parameter_epoch=? "
                "ORDER BY created_at_ms DESC, rowid DESC",
                (
                    team_id,
                    runtime_id,
                    str(runtime_row["loaded_version"]),
                    int(runtime_row["runtime_generation"]),
                    int(runtime_row["parameter_epoch"]),
                ),
            ).fetchall()
        runtime_digest = self._runtime_loaded_model_digest(
            connection, runtime_row
        )
        for checkpoint in candidates:
            if (
                str(checkpoint["loaded_version"])
                != str(runtime_row["loaded_version"])
                or int(checkpoint["runtime_generation"])
                != int(runtime_row["runtime_generation"])
                or int(checkpoint["parameter_epoch"])
                != int(runtime_row["parameter_epoch"])
            ):
                continue
            checkpoint_model = (
                str(checkpoint["artifact_digest"])
                if checkpoint["artifact_digest"] is not None
                else None
            )
            if checkpoint_model == str(checkpoint["sha256"]):
                checkpoint_model = None
            if (
                runtime_digest is not None
                and checkpoint_model is not None
                and runtime_digest != checkpoint_model
            ):
                continue
            return checkpoint, checkpoint_model or runtime_digest
        return None

    def _require_active_lease(
        self,
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        now_ms: int,
        command: str,
        allow_consolidating: bool,
        allow_isolated: bool = False,
    ) -> tuple[sqlite3.Row, sqlite3.Row]:
        runtime = self._load_runtime(
            connection, team_id=team_id, runtime_id=runtime_id
        )
        current_epoch = int(runtime["fencing_epoch"])
        lease_row = connection.execute(
            "SELECT * FROM research_dawn_leases "
            "WHERE team_id=? AND runtime_id=? AND fencing_epoch=?",
            (team_id, runtime_id, fencing_epoch),
        ).fetchone()
        if lease_row is None:
            reason = (
                "stale_epoch"
                if fencing_epoch != current_epoch
                else "lease_not_found"
            )
            raise ResearchDawnLeaseError(
                "租约不存在或 fencing epoch 不属于当前 runtime",
                reason=reason,
                runtime_id=runtime_id,
                fencing_epoch=fencing_epoch,
                current_epoch=current_epoch,
            )
        if (
            fencing_epoch != current_epoch
            or int(lease_row["fencing_epoch"]) != fencing_epoch
        ):
            raise ResearchDawnLeaseError(
                "fencing epoch 已过期，租约已被更新 epoch 替换",
                reason="stale_epoch",
                runtime_id=runtime_id,
                fencing_epoch=fencing_epoch,
                current_epoch=current_epoch,
            )
        if str(lease_row["holder_id"]) != holder_id:
            raise ResearchDawnLeaseError(
                "租约不属于该 holder",
                reason="holder_mismatch",
                runtime_id=runtime_id,
                fencing_epoch=fencing_epoch,
                current_epoch=current_epoch,
            )
        if lease_row["ended_at_ms"] is not None:
            end_reason = str(lease_row["end_reason"] or "released")
            reason = (
                "lease_expired" if end_reason == "expired" else "lease_released"
            )
            raise ResearchDawnLeaseError(
                f"租约已结束: {end_reason}",
                reason=reason,
                runtime_id=runtime_id,
                fencing_epoch=fencing_epoch,
                current_epoch=current_epoch,
                end_reason=end_reason,
            )
        if now_ms >= int(lease_row["expires_at_ms"]):
            raise ResearchDawnLeaseError(
                f"租约已过期（{command} 在到期边界即拒绝）",
                reason="lease_expired",
                runtime_id=runtime_id,
                fencing_epoch=fencing_epoch,
                current_epoch=current_epoch,
                observed_expiration_ms=int(lease_row["expires_at_ms"]),
                team_id=team_id,
                lease_id=str(lease_row["lease_id"]),
            )
        if not allow_consolidating and str(runtime["status"]) != "awake":
            raise ResearchDawnSleepError(
                f"runtime 正在 consolidating，拒绝 {command}",
                reason="consolidating",
                runtime_id=runtime_id,
                decision_id=(
                    str(runtime["active_sleep_decision_id"])
                    if runtime["active_sleep_decision_id"] is not None
                    else None
                ),
            )
        if not allow_isolated and str(runtime["safety_state"]) != "ready":
            raise ResearchDawnSleepError(
                f"runtime 处于隔离状态，拒绝 {command}",
                reason="runtime_isolated",
                runtime_id=runtime_id,
                decision_id=(
                    str(runtime["active_sleep_decision_id"])
                    if runtime["active_sleep_decision_id"] is not None
                    else None
                ),
            )
        return runtime, lease_row

    @staticmethod
    def _append_history(
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_id: str,
        revision: int,
        event_type: str,
        status: str,
        actor_id: str,
        holder_id: str | None = None,
        lease_id: str | None = None,
        fencing_epoch: int | None = None,
        details: Mapping[str, Any] | None = None,
        occurred_at: str,
    ) -> None:
        connection.execute(
            "INSERT INTO research_dawn_runtime_history ("
            "team_id, runtime_id, revision, event_type, status, actor_id, "
            "holder_id, lease_id, fencing_epoch, details_json, occurred_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                team_id,
                runtime_id,
                revision,
                event_type,
                status,
                actor_id,
                holder_id,
                lease_id,
                fencing_epoch,
                _canonical_json(details or {}),
                occurred_at,
            ),
        )

    @staticmethod
    def _append_audit(
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_id: str,
        command: str,
        actor_id: str,
        holder_id: str | None = None,
        lease_id: str | None = None,
        fencing_epoch: int | None = None,
        details: Mapping[str, Any] | None = None,
        occurred_at: str,
    ) -> None:
        connection.execute(
            "INSERT INTO research_dawn_runtime_audit ("
            "team_id, runtime_id, command, actor_id, holder_id, lease_id, "
            "fencing_epoch, details_json, occurred_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                team_id,
                runtime_id,
                command,
                actor_id,
                holder_id,
                lease_id,
                fencing_epoch,
                _canonical_json(details or {}),
                occurred_at,
            ),
        )

    def _resolve_checkpoint_file(self, relative_path: str) -> Path:
        normalized = _clean_relative_checkpoint_path(relative_path)
        parts = normalized.split("/")
        current = self.checkpoint_root
        for index, part in enumerate(parts):
            current = current / part
            try:
                info = current.lstat()
            except FileNotFoundError as error:
                raise ResearchDawnCheckpointError(
                    f"检查点文件不存在: {normalized}", reason="path_missing"
                ) from error
            except OSError as error:
                raise ResearchDawnCheckpointError(
                    f"无法访问检查点文件: {error}", reason="path_invalid"
                ) from error
            if stat.S_ISLNK(info.st_mode) or (
                getattr(info, "st_file_attributes", 0)
                & _WINDOWS_REPARSE_POINT_ATTRIBUTE
            ):
                raise ResearchDawnCheckpointError(
                    "拒绝符号链接检查点路径", reason="symlink_rejected"
                )
            if index < len(parts) - 1:
                if not stat.S_ISDIR(info.st_mode):
                    raise ResearchDawnCheckpointError(
                        "检查点路径中间段必须是目录", reason="path_invalid"
                    )
            elif not stat.S_ISREG(info.st_mode):
                raise ResearchDawnCheckpointError(
                    "检查点必须是普通文件", reason="not_regular_file"
                )
        try:
            resolved = current.resolve(strict=True)
        except OSError as error:
            raise ResearchDawnCheckpointError(
                f"检查点路径无法解析: {error}", reason="path_invalid"
            ) from error
        try:
            resolved.relative_to(self.checkpoint_root)
        except ValueError as error:
            raise ResearchDawnCheckpointError(
                "检查点路径逃逸出受控 root", reason="path_outside_root"
            ) from error
        return current

    def _verify_checkpoint_file_identity(
        self, *, relative_path: str, sha256: str, size_bytes: int
    ) -> _VerifiedCheckpointFile:
        path = self._resolve_checkpoint_file(relative_path)
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(self.checkpoint_root)
        except ValueError as error:
            raise ResearchDawnCheckpointError(
                "检查点路径逃逸出受控 root", reason="path_outside_root"
            ) from error
        except OSError as error:
            raise ResearchDawnCheckpointError(
                f"检查点路径无法解析: {error}", reason="path_invalid"
            ) from error
        try:
            before_info = path.lstat()
        except OSError as error:
            raise ResearchDawnCheckpointError(
                f"读取检查点大小失败: {error}", reason="path_invalid"
            ) from error
        if stat.S_ISLNK(before_info.st_mode) or (
            getattr(before_info, "st_file_attributes", 0)
            & _WINDOWS_REPARSE_POINT_ATTRIBUTE
        ):
            raise ResearchDawnCheckpointError(
                "拒绝符号链接检查点路径", reason="symlink_rejected"
            )
        if not stat.S_ISREG(before_info.st_mode):
            raise ResearchDawnCheckpointError(
                "检查点必须是普通文件", reason="not_regular_file"
            )
        if int(before_info.st_size) != size_bytes:
            raise ResearchDawnCheckpointError(
                f"检查点大小不匹配: 期望 {size_bytes}，实际 {before_info.st_size}",
                reason="size_mismatch",
            )
        open_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
        if os.name == "posix":
            open_flags |= getattr(os, "O_NOFOLLOW", 0)
        try:
            file_descriptor = os.open(path, open_flags)
        except OSError as error:
            raise ResearchDawnCheckpointError(
                f"读取检查点失败: {error}", reason="path_invalid"
            ) from error
        try:
            opened_info = os.fstat(file_descriptor)
            if not stat.S_ISREG(opened_info.st_mode):
                raise ResearchDawnCheckpointError(
                    "检查点必须是普通文件", reason="not_regular_file"
                )
            if (
                int(opened_info.st_dev) != int(before_info.st_dev)
                or int(opened_info.st_ino) != int(before_info.st_ino)
            ):
                raise ResearchDawnCheckpointError(
                    "检查点文件在打开前被替换", reason="file_changed"
                )
            digest = hashlib.sha256()
            read_size = 0
            while True:
                chunk = os.read(file_descriptor, 1024 * 1024)
                if not chunk:
                    break
                read_size += len(chunk)
                if read_size > size_bytes:
                    raise ResearchDawnCheckpointError(
                        "检查点读取期间大小增长", reason="size_mismatch"
                    )
                digest.update(chunk)
            after_info = os.fstat(file_descriptor)
        finally:
            os.close(file_descriptor)
        if read_size != size_bytes or int(after_info.st_size) != size_bytes:
            raise ResearchDawnCheckpointError(
                "检查点读取期间大小发生变化", reason="size_mismatch"
            )
        if (
            int(after_info.st_dev) != int(opened_info.st_dev)
            or int(after_info.st_ino) != int(opened_info.st_ino)
            or int(after_info.st_mtime_ns) != int(opened_info.st_mtime_ns)
        ):
            raise ResearchDawnCheckpointError(
                "检查点读取期间文件身份发生变化", reason="file_changed"
            )
        actual_sha256 = digest.hexdigest()
        if actual_sha256 != sha256:
            raise ResearchDawnCheckpointError(
                f"检查点 SHA-256 不匹配: 期望 {sha256}，实际 {actual_sha256}",
                reason="hash_mismatch",
            )
        return _VerifiedCheckpointFile(
            path=path,
            relative_path=_clean_relative_checkpoint_path(relative_path),
            path_key=self._path_key_for_path(resolved),
            device=_sqlite_int64(opened_info.st_dev),
            inode=_sqlite_int64(opened_info.st_ino),
            size_bytes=int(opened_info.st_size),
            mtime_ns=int(opened_info.st_mtime_ns),
            sha256=sha256,
        )

    def _recheck_verified_checkpoint_file(
        self, token: _VerifiedCheckpointFile
    ) -> None:
        """在短事务中复核已验证文件的身份，避免整文件哈希占用写锁。"""

        try:
            path = self._resolve_checkpoint_file(token.relative_path)
            resolved = path.resolve(strict=True)
            info = path.lstat()
        except (OSError, ResearchDawnCheckpointError) as error:
            raise ResearchDawnCheckpointError(
                f"检查点文件在校验后发生变化: {error}", reason="file_changed"
            ) from error
        if (
            stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0)
            & _WINDOWS_REPARSE_POINT_ATTRIBUTE
            or not stat.S_ISREG(info.st_mode)
            or self._path_key_for_path(resolved) != token.path_key
            or _sqlite_int64(info.st_dev) != token.device
            or _sqlite_int64(info.st_ino) != token.inode
            or int(info.st_size) != token.size_bytes
            or int(info.st_mtime_ns) != token.mtime_ns
        ):
            raise ResearchDawnCheckpointError(
                "检查点文件在校验后被替换或修改，拒绝继续提交",
                reason="file_changed",
            )

    # ------------------------------------------------------------------
    # 运行时登记、有效版本与已加载版本
    # ------------------------------------------------------------------

    def register_runtime(
        self,
        *,
        team_id: str,
        runtime_id: str,
        model_id: str,
        desired_active_version: str,
        compatibility_manifest: DawnCompatibilityManifest | Mapping[str, Any],
        actor_id: str = "system",
    ) -> DawnRuntimeSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        model = _clean_identifier(model_id, "model_id")
        desired = _clean_identifier(
            desired_active_version, "desired_active_version", max_length=256
        )
        actor = _clean_identifier(actor_id, "actor_id", max_length=256)
        manifest = _normalize_manifest(
            compatibility_manifest, "compatibility_manifest"
        )
        manifest_json = self._compatibility_json(manifest)
        manifest_digest = _sha256_text(manifest_json)
        self._authorize_artifact(
            team_id=team,
            model_id=model,
            version_id=desired,
            artifact_digest=None,
        )

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnRuntimeSnapshot:
            existing = connection.execute(
                "SELECT * FROM research_dawn_runtimes "
                "WHERE team_id=? AND runtime_id=?",
                (team, runtime),
            ).fetchone()
            if existing is not None:
                if (
                    str(existing["model_id"]) == model
                    and str(existing["desired_active_version"]) == desired
                    and str(existing["compatibility_digest"]) == manifest_digest
                ):
                    return self._runtime_snapshot(existing)
                raise ResearchDawnConflictError(
                    "runtime 已存在且登记内容不同", reason="runtime_exists"
                )
            connection.execute(
                "INSERT INTO research_dawn_runtimes ("
                "team_id, runtime_id, model_id, desired_active_version, "
                "loaded_version, loaded_manifest_json, "
                "compatibility_manifest_json, compatibility_digest, "
                "parameter_epoch, runtime_generation, status, "
                "active_sleep_decision_id, current_checkpoint_id, revision, "
                "fencing_epoch, created_by, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, 0, 0, 'awake', "
                "NULL, NULL, 1, 0, ?, ?, ?)",
                (
                    team,
                    runtime,
                    model,
                    desired,
                    manifest_json,
                    manifest_digest,
                    actor,
                    now_iso,
                    now_iso,
                ),
            )
            self._append_history(
                connection,
                team_id=team,
                runtime_id=runtime,
                revision=1,
                event_type="runtime_registered",
                status="awake",
                actor_id=actor,
                details={
                    "modelId": model,
                    "desiredActiveVersion": desired,
                    "compatibilityDigest": manifest_digest,
                },
                occurred_at=now_iso,
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="register_runtime",
                actor_id=actor,
                details={
                    "modelId": model,
                    "desiredActiveVersion": desired,
                    "compatibilityDigest": manifest_digest,
                },
                occurred_at=now_iso,
            )
            row = self._load_runtime(
                connection, team_id=team, runtime_id=runtime
            )
            return self._runtime_snapshot(row)

        return self._execute_write(mutate)

    def set_desired_active_version(
        self,
        *,
        team_id: str,
        runtime_id: str,
        desired_active_version: str,
        actor_id: str = "system",
        expected_revision: int | None = None,
    ) -> DawnRuntimeSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        desired = _clean_identifier(
            desired_active_version, "desired_active_version", max_length=256
        )
        actor = _clean_identifier(actor_id, "actor_id", max_length=256)
        expected = (
            _clean_positive_int(expected_revision, "expected_revision")
            if expected_revision is not None
            else None
        )
        if self._artifact_authorizer is not None:
            model_id = self._execute_read(
                lambda connection: str(
                    self._load_runtime(
                        connection, team_id=team, runtime_id=runtime
                    )["model_id"]
                )
            )
            self._authorize_artifact(
                team_id=team,
                model_id=model_id,
                version_id=desired,
                artifact_digest=None,
            )

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnRuntimeSnapshot:
            row = self._load_runtime(
                connection, team_id=team, runtime_id=runtime
            )
            current_revision = int(row["revision"])
            if expected is not None and expected != current_revision:
                raise ResearchDawnConflictError(
                    f"runtime 修订号冲突: 期望 {expected}，当前 {current_revision}",
                    reason="revision_conflict",
                )
            previous = str(row["desired_active_version"])
            if previous == desired:
                return self._runtime_snapshot(row)
            new_revision = current_revision + 1
            connection.execute(
                "UPDATE research_dawn_runtimes SET desired_active_version=?, "
                "revision=?, updated_at=? WHERE team_id=? AND runtime_id=?",
                (desired, new_revision, now_iso, team, runtime),
            )
            self._append_history(
                connection,
                team_id=team,
                runtime_id=runtime,
                revision=new_revision,
                event_type="desired_version_changed",
                status=str(row["status"]),
                actor_id=actor,
                details={
                    "previousDesiredVersion": previous,
                    "desiredActiveVersion": desired,
                },
                occurred_at=now_iso,
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="set_desired_active_version",
                actor_id=actor,
                details={
                    "previousDesiredVersion": previous,
                    "desiredActiveVersion": desired,
                },
                occurred_at=now_iso,
            )
            updated = self._load_runtime(
                connection, team_id=team, runtime_id=runtime
            )
            return self._runtime_snapshot(updated)

        return self._execute_write(mutate)

    def report_loaded_version(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        loaded_version: str,
        parameter_epoch: int,
        runtime_generation: int,
        compatibility_manifest: DawnCompatibilityManifest | Mapping[str, Any],
        artifact_digest: str | None = None,
    ) -> DawnRuntimeSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        loaded = _clean_identifier(loaded_version, "loaded_version", max_length=256)
        new_parameter_epoch = _clean_positive_int(
            parameter_epoch, "parameter_epoch"
        )
        new_generation = _clean_positive_int(
            runtime_generation, "runtime_generation"
        )
        loaded_manifest = _normalize_manifest(
            compatibility_manifest, "compatibility_manifest"
        )
        loaded_manifest_json = self._compatibility_json(loaded_manifest)
        normalized_artifact_digest = (
            _normalize_sha256(artifact_digest, "artifact_digest")
            if artifact_digest is not None
            else None
        )
        model_id = str(
            self._execute_read(
                lambda connection: dict(
                    self._load_runtime(
                        connection, team_id=team, runtime_id=runtime
                    )
                )
            )["model_id"]
        )
        if self._artifact_authorizer is not None:
            self._authorize_artifact(
                team_id=team,
                model_id=model_id,
                version_id=loaded,
                artifact_digest=normalized_artifact_digest,
                require_digest=True,
            )

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnRuntimeSnapshot:
            runtime_row, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="report_loaded_version",
                allow_consolidating=False,
            )
            if str(runtime_row["model_id"]) != model_id:
                raise ResearchDawnConflictError(
                    "runtime 模型身份在授权后发生变化",
                    reason="stale_runtime_state",
                )
            registered_manifest = _manifest_from_json(
                runtime_row["compatibility_manifest_json"]
            )
            if registered_manifest is None:
                raise ResearchDawnSchemaError("runtime 缺少兼容清单")
            _assert_compatible(registered_manifest, loaded_manifest)
            current_generation = int(runtime_row["runtime_generation"])
            current_parameter_epoch = int(runtime_row["parameter_epoch"])
            if (
                new_generation <= current_generation
                or new_parameter_epoch <= current_parameter_epoch
            ):
                raise ResearchDawnConflictError(
                    "已加载版本的 generation 与 parameter_epoch 必须单调递增",
                    reason="stale_runtime_state",
                )
            new_revision = int(runtime_row["revision"]) + 1
            connection.execute(
                "UPDATE research_dawn_runtimes SET loaded_version=?, "
                "loaded_manifest_json=?, loaded_artifact_digest=?, "
                "runtime_generation=?, parameter_epoch=?, "
                "revision=?, updated_at=? WHERE team_id=? AND runtime_id=?",
                (
                    loaded,
                    loaded_manifest_json,
                    normalized_artifact_digest,
                    new_generation,
                    new_parameter_epoch,
                    new_revision,
                    now_iso,
                    team,
                    runtime,
                ),
            )
            previous_loaded = (
                str(runtime_row["loaded_version"])
                if runtime_row["loaded_version"] is not None
                else None
            )
            self._append_history(
                connection,
                team_id=team,
                runtime_id=runtime,
                revision=new_revision,
                event_type="loaded_version_reported",
                status=str(runtime_row["status"]),
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={
                    "previousLoadedVersion": previous_loaded,
                    "loadedVersion": loaded,
                    "runtimeGeneration": new_generation,
                    "parameterEpoch": new_parameter_epoch,
                    "compatibilityDigest": _sha256_text(loaded_manifest_json),
                },
                occurred_at=now_iso,
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="report_loaded_version",
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={
                    "loadedVersion": loaded,
                    "runtimeGeneration": new_generation,
                    "parameterEpoch": new_parameter_epoch,
                },
                occurred_at=now_iso,
            )
            updated = self._load_runtime(
                connection, team_id=team, runtime_id=runtime
            )
            return self._runtime_snapshot(updated)

        def final_authorize(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> None:
            del connection, now_ms, now_iso
            self._authorize_artifact(
                team_id=team,
                model_id=model_id,
                version_id=loaded,
                artifact_digest=normalized_artifact_digest,
                require_digest=True,
            )

        with self._artifact_authorization_guard(
            team_id=team,
            model_id=model_id,
            version_id=loaded,
            artifact_digest=normalized_artifact_digest,
        ):
            return self._execute_write(mutate, before_commit=final_authorize)

    def get_runtime(self, *, team_id: str, runtime_id: str) -> DawnRuntimeSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")

        def read(connection: sqlite3.Connection) -> DawnRuntimeSnapshot:
            row = self._load_runtime(
                connection, team_id=team, runtime_id=runtime
            )
            return self._runtime_snapshot(row)

        return self._execute_read(read)

    def list_runtimes(self, *, team_id: str) -> tuple[DawnRuntimeSnapshot, ...]:
        team = _clean_identifier(team_id, "team_id")

        def read(connection: sqlite3.Connection) -> tuple[DawnRuntimeSnapshot, ...]:
            rows = connection.execute(
                "SELECT * FROM research_dawn_runtimes WHERE team_id=? "
                "ORDER BY runtime_id",
                (team,),
            ).fetchall()
            return tuple(self._runtime_snapshot(row) for row in rows)

        return self._execute_read(read)

    def get_runtime_isolation(
        self, *, team_id: str, runtime_id: str
    ) -> DawnRuntimeIsolationSnapshot | None:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")

        def read(
            connection: sqlite3.Connection,
        ) -> DawnRuntimeIsolationSnapshot | None:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            row = connection.execute(
                "SELECT * FROM research_dawn_runtime_quarantines "
                "WHERE team_id=? AND runtime_id=?",
                (team, runtime),
            ).fetchone()
            return self._isolation_snapshot(row) if row is not None else None

        return self._execute_read(read)

    def begin_runtime_activation(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        mode: str,
        loaded_version: str | None = None,
        runtime_generation: int | None = None,
        parameter_epoch: int | None = None,
        compatibility_manifest: DawnCompatibilityManifest | Mapping[str, Any] | None = None,
        artifact_digest: str | None = None,
        actor_id: str | None = None,
    ) -> DawnRuntimeActivationAttempt:
        """隔离 runtime 的两阶段退出：begin 仅记录目标，confirm 回执后才 awake。"""

        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        normalized_mode = _clean_identifier(mode, "mode").lower()
        if normalized_mode not in {"reload", "restore_legacy"}:
            raise ResearchDawnValidationError(
                "mode 必须是 reload 或 restore_legacy"
            )
        actor = (
            _clean_identifier(actor_id, "actor_id", max_length=256)
            if actor_id is not None
            else holder
        )
        if normalized_mode == "restore_legacy" and any(
            value is not None
            for value in (
                loaded_version,
                runtime_generation,
                parameter_epoch,
                compatibility_manifest,
                artifact_digest,
            )
        ):
            raise ResearchDawnValidationError(
                "restore_legacy 的目标必须来自不可变隔离记录"
            )

        def preflight(connection: sqlite3.Connection) -> tuple[Any, ...]:
            runtime_row = self._load_runtime(
                connection, team_id=team, runtime_id=runtime
            )
            quarantine = connection.execute(
                "SELECT * FROM research_dawn_runtime_quarantines "
                "WHERE team_id=? AND runtime_id=? AND state='awaiting_confirmation'",
                (team, runtime),
            ).fetchone()
            if quarantine is None:
                raise ResearchDawnSleepError(
                    "runtime 当前不在等待确认的隔离状态",
                    reason="runtime_not_isolated",
                    runtime_id=runtime,
                )
            legacy_file_spec: tuple[str, str, int] | None = None
            legacy_checkpoint_id: str | None = None
            requires_lease_rotation = False
            if normalized_mode == "restore_legacy":
                legacy_manifest_json = quarantine["legacy_loaded_manifest_json"]
                legacy_loaded_version = quarantine["legacy_loaded_version"]
                if legacy_loaded_version is None or legacy_manifest_json is None:
                    raise ResearchDawnSleepError(
                        "隔离记录缺少可恢复的旧加载版本或兼容清单",
                        reason="legacy_state_unavailable",
                        runtime_id=runtime,
                    )
                target_version = str(legacy_loaded_version)
                target_manifest = _manifest_from_json(legacy_manifest_json)
                if target_manifest is None:
                    raise ResearchDawnSchemaError("隔离记录中的旧兼容清单无效")
                target_generation = int(quarantine["legacy_runtime_generation"])
                target_epoch = int(quarantine["legacy_parameter_epoch"])
                _, checkpoint_row, target_digest = (
                    self._load_validated_legacy_checkpoint(
                        connection,
                        team_id=team,
                        runtime_id=runtime,
                        quarantine=quarantine,
                    )
                )
                legacy_checkpoint_id = str(checkpoint_row["checkpoint_id"])
                legacy_file_spec = (
                    str(checkpoint_row["relative_path"]),
                    str(checkpoint_row["sha256"]),
                    int(checkpoint_row["size_bytes"]),
                )
                checkpoint_manifest = _manifest_from_json(
                    checkpoint_row["compatibility_manifest_json"]
                )
                if checkpoint_manifest is None:
                    raise ResearchDawnSchemaError("旧检查点缺少兼容清单")
                registered_manifest = _manifest_from_json(
                    runtime_row["compatibility_manifest_json"]
                )
                if registered_manifest is None:
                    raise ResearchDawnSchemaError("runtime 缺少兼容清单")
                _assert_compatible(registered_manifest, checkpoint_manifest)
                _assert_compatible(registered_manifest, target_manifest)
                _assert_compatible(checkpoint_manifest, target_manifest)
            else:
                if (
                    loaded_version is None
                    or runtime_generation is None
                    or parameter_epoch is None
                    or compatibility_manifest is None
                ):
                    raise ResearchDawnValidationError(
                        "reload 必须提供 loaded_version、runtime_generation、parameter_epoch 与兼容清单"
                    )
                target_version = _clean_identifier(
                    loaded_version, "loaded_version", max_length=256
                )
                target_generation = _clean_non_negative_int(
                    runtime_generation, "runtime_generation"
                )
                target_epoch = _clean_non_negative_int(
                    parameter_epoch, "parameter_epoch"
                )
                target_manifest = _normalize_manifest(
                    compatibility_manifest, "compatibility_manifest"
                )
                target_digest = (
                    _normalize_sha256(artifact_digest, "artifact_digest")
                    if artifact_digest is not None
                    else None
                )
                legacy_version = quarantine["legacy_loaded_version"]
                legacy_digest = self._quarantine_model_digest(
                    connection, quarantine
                )
                same_actor_identity = (
                    legacy_version is not None
                    and target_version == str(legacy_version)
                    and target_digest is not None
                    and legacy_digest is not None
                    and target_digest == legacy_digest
                    and quarantine["legacy_current_checkpoint_id"] is None
                )
                legacy_generation = int(quarantine["legacy_runtime_generation"])
                legacy_parameter_epoch = int(quarantine["legacy_parameter_epoch"])
                if same_actor_identity:
                    stale_target = (
                        target_generation < legacy_generation
                        or target_epoch < legacy_parameter_epoch
                    )
                else:
                    stale_target = (
                        target_generation <= legacy_generation
                        or target_epoch <= legacy_parameter_epoch
                    )
                    requires_lease_rotation = True
                if stale_target:
                    raise ResearchDawnSleepError(
                        "重新加载切换产物身份时必须严格递增 generation 与 parameter_epoch",
                        reason="stale_runtime_state",
                        runtime_id=runtime,
                    )
            registered_manifest = _manifest_from_json(
                runtime_row["compatibility_manifest_json"]
            )
            if registered_manifest is None:
                raise ResearchDawnSchemaError("runtime 缺少兼容清单")
            _assert_compatible(registered_manifest, target_manifest)
            return (
                str(runtime_row["model_id"]),
                target_version,
                target_generation,
                target_epoch,
                target_manifest,
                target_digest,
                legacy_file_spec,
                legacy_checkpoint_id,
                requires_lease_rotation,
            )

        (
            model_id,
            target_version,
            target_generation,
            target_epoch,
            target_manifest,
            target_digest,
            legacy_file_spec,
            legacy_checkpoint_id,
            requires_lease_rotation,
        ) = self._execute_read(preflight)
        verified_legacy_file: _VerifiedCheckpointFile | None = None
        if legacy_file_spec is not None:
            verified_legacy_file = self._verify_checkpoint_file_identity(
                relative_path=legacy_file_spec[0],
                sha256=legacy_file_spec[1],
                size_bytes=legacy_file_spec[2],
            )
        self._authorize_artifact(
            team_id=team,
            model_id=model_id,
            version_id=target_version,
            artifact_digest=target_digest,
            require_digest=True,
        )
        target_manifest_json = self._compatibility_json(target_manifest)

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnRuntimeActivationAttempt:
            runtime_row, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="begin_runtime_activation",
                allow_consolidating=True,
                allow_isolated=True,
            )
            if str(runtime_row["model_id"]) != model_id:
                raise ResearchDawnSleepError(
                    "runtime 模型身份在授权后发生变化",
                    reason="attempt_mismatch",
                    runtime_id=runtime,
                )
            quarantine = connection.execute(
                "SELECT * FROM research_dawn_runtime_quarantines "
                "WHERE team_id=? AND runtime_id=? AND state='awaiting_confirmation'",
                (team, runtime),
            ).fetchone()
            if quarantine is None:
                raise ResearchDawnSleepError(
                    "runtime 隔离状态已解除",
                    reason="runtime_not_isolated",
                    runtime_id=runtime,
                )
            if requires_lease_rotation and epoch <= int(
                quarantine["legacy_fencing_epoch"]
            ):
                raise ResearchDawnLeaseError(
                    "切换模型产物身份前必须释放旧租约并获取新的单调 fencing epoch",
                    reason="fencing_epoch_rotation_required",
                    runtime_id=runtime,
                    fencing_epoch=epoch,
                    current_epoch=int(runtime_row["fencing_epoch"]),
                )
            if normalized_mode == "restore_legacy":
                assert verified_legacy_file is not None
                assert legacy_checkpoint_id is not None
                _, checkpoint_row, current_digest = (
                    self._load_validated_legacy_checkpoint(
                        connection,
                        team_id=team,
                        runtime_id=runtime,
                        quarantine=quarantine,
                    )
                )
                if (
                    str(checkpoint_row["checkpoint_id"])
                    != legacy_checkpoint_id
                    or current_digest != target_digest
                ):
                    raise ResearchDawnSleepError(
                        "旧检查点登记在激活期间发生变化",
                        reason="legacy_checkpoint_identity_mismatch",
                        runtime_id=runtime,
                    )
                self._recheck_verified_checkpoint_file(verified_legacy_file)
            connection.execute(
                "UPDATE research_dawn_runtime_activation_attempts SET "
                "state='superseded', failure_reason='superseded_by_new_attempt', "
                "updated_at=? WHERE team_id=? AND runtime_id=? AND state='loading'",
                (now_iso, team, runtime),
            )
            attempt_generation = int(quarantine["attempt_generation"]) + 1
            attempt_id = _new_id("runtime-activation")
            connection.execute(
                "INSERT INTO research_dawn_runtime_activation_attempts ("
                "team_id, runtime_id, attempt_generation, attempt_id, mode, "
                "target_loaded_version, target_loaded_manifest_json, "
                "target_loaded_artifact_digest, target_runtime_generation, "
                "target_parameter_epoch, state, started_at, started_by, "
                "started_holder_id, started_lease_id, started_fencing_epoch, "
                "updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'loading', ?, ?, ?, ?, ?, ?)",
                (
                    team,
                    runtime,
                    attempt_generation,
                    attempt_id,
                    normalized_mode,
                    target_version,
                    target_manifest_json,
                    target_digest,
                    target_generation,
                    target_epoch,
                    now_iso,
                    actor,
                    holder,
                    str(lease_row["lease_id"]),
                    epoch,
                    now_iso,
                ),
            )
            connection.execute(
                "UPDATE research_dawn_runtime_quarantines SET "
                "attempt_generation=?, current_attempt_id=? "
                "WHERE team_id=? AND runtime_id=?",
                (attempt_generation, attempt_id, team, runtime),
            )
            new_revision = int(runtime_row["revision"]) + 1
            connection.execute(
                "UPDATE research_dawn_runtimes SET revision=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=?",
                (new_revision, now_iso, team, runtime),
            )
            details = {
                "mode": normalized_mode,
                "attemptId": attempt_id,
                "attemptGeneration": attempt_generation,
                "loadedVersion": target_version,
                "runtimeGeneration": target_generation,
                "parameterEpoch": target_epoch,
            }
            self._append_history(
                connection,
                team_id=team,
                runtime_id=runtime,
                revision=new_revision,
                event_type="runtime_activation_started",
                status="consolidating",
                actor_id=actor,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details=details,
                occurred_at=now_iso,
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="begin_runtime_activation",
                actor_id=actor,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details=details,
                occurred_at=now_iso,
            )
            row = connection.execute(
                "SELECT * FROM research_dawn_runtime_activation_attempts "
                "WHERE team_id=? AND runtime_id=? AND attempt_id=?",
                (team, runtime, attempt_id),
            ).fetchone()
            return self._activation_attempt_snapshot(row)

        def final_authorize(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> None:
            del connection, now_ms, now_iso
            self._authorize_artifact(
                team_id=team,
                model_id=model_id,
                version_id=target_version,
                artifact_digest=target_digest,
                require_digest=True,
            )

        with self._artifact_authorization_guard(
            team_id=team,
            model_id=model_id,
            version_id=target_version,
            artifact_digest=target_digest,
        ):
            return self._execute_write(mutate, before_commit=final_authorize)

    @staticmethod
    def _normalize_activation_receipt(
        receipt: DawnRuntimeActivationReceipt | Mapping[str, Any],
    ) -> DawnRuntimeActivationReceipt:
        if isinstance(receipt, DawnRuntimeActivationReceipt):
            raw: Mapping[str, Any] = {
                "receipt_id": receipt.receipt_id,
                "attempt_id": receipt.attempt_id,
                "loaded_version": receipt.loaded_version,
                "runtime_generation": receipt.runtime_generation,
                "parameter_epoch": receipt.parameter_epoch,
                "artifact_digest": receipt.artifact_digest,
            }
        elif isinstance(receipt, Mapping):
            raw = receipt
        else:
            raise ResearchDawnValidationError(
                "receipt 必须是 DawnRuntimeActivationReceipt 或对象"
            )
        required = {
            "receipt_id",
            "attempt_id",
            "loaded_version",
            "runtime_generation",
            "parameter_epoch",
            "artifact_digest",
        }
        missing = sorted(required - set(raw))
        if missing:
            raise ResearchDawnValidationError(f"receipt 缺少字段: {missing}")
        unknown = sorted(set(raw) - required)
        if unknown:
            raise ResearchDawnValidationError(f"receipt 含未知字段: {unknown}")
        artifact = raw["artifact_digest"]
        return DawnRuntimeActivationReceipt(
            receipt_id=_clean_identifier(
                raw["receipt_id"], "receipt.receipt_id", max_length=256
            ),
            attempt_id=_clean_identifier(
                raw["attempt_id"], "receipt.attempt_id", max_length=256
            ),
            loaded_version=_clean_identifier(
                raw["loaded_version"], "receipt.loaded_version", max_length=256
            ),
            runtime_generation=_clean_non_negative_int(
                raw["runtime_generation"], "receipt.runtime_generation"
            ),
            parameter_epoch=_clean_non_negative_int(
                raw["parameter_epoch"], "receipt.parameter_epoch"
            ),
            artifact_digest=(
                _normalize_sha256(artifact, "receipt.artifact_digest")
                if artifact is not None
                else None
            ),
        )

    def confirm_runtime_activation(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        attempt_id: str,
        receipt: DawnRuntimeActivationReceipt | Mapping[str, Any],
    ) -> DawnRuntimeActivationAttempt:
        """只有发起当前 activation attempt 的同一围栏租约可提交真实加载回执。"""

        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        attempt_key = _clean_identifier(attempt_id, "attempt_id")
        normalized_receipt = self._normalize_activation_receipt(receipt)
        if normalized_receipt.attempt_id != attempt_key:
            raise ResearchDawnSleepError(
                "activation 回执与 attempt_id 不一致",
                reason="receipt_mismatch",
                runtime_id=runtime,
            )

        def read_target(
            connection: sqlite3.Connection,
        ) -> tuple[str, str, str | None, int, int, str, _VerifiedCheckpointFile | None]:
            runtime_row = self._load_runtime(
                connection, team_id=team, runtime_id=runtime
            )
            attempt_row = connection.execute(
                "SELECT * FROM research_dawn_runtime_activation_attempts "
                "WHERE team_id=? AND runtime_id=? AND attempt_id=?",
                (team, runtime, attempt_key),
            ).fetchone()
            if attempt_row is None:
                raise ResearchDawnSleepError(
                    "runtime activation attempt 不存在",
                    reason="activation_attempt_not_found",
                    runtime_id=runtime,
                )
            mode = str(attempt_row["mode"])
            target_digest = (
                str(attempt_row["target_loaded_artifact_digest"])
                if attempt_row["target_loaded_artifact_digest"] is not None
                else None
            )
            verified_checkpoint: _VerifiedCheckpointFile | None = None
            if mode == "restore_legacy":
                quarantine = connection.execute(
                    "SELECT * FROM research_dawn_runtime_quarantines "
                    "WHERE team_id=? AND runtime_id=? "
                    "AND state='awaiting_confirmation'",
                    (team, runtime),
                ).fetchone()
                if quarantine is None:
                    raise ResearchDawnSleepError(
                        "runtime 隔离状态已解除",
                        reason="runtime_not_isolated",
                        runtime_id=runtime,
                    )
                _, checkpoint_row, current_digest = (
                    self._load_validated_legacy_checkpoint(
                        connection,
                        team_id=team,
                        runtime_id=runtime,
                        quarantine=quarantine,
                    )
                )
                if (
                    str(checkpoint_row["checkpoint_id"])
                    != str(quarantine["legacy_current_checkpoint_id"])
                    or current_digest != target_digest
                ):
                    raise ResearchDawnSleepError(
                        "activation 目标与当前旧检查点登记身份不一致",
                        reason="legacy_checkpoint_identity_mismatch",
                        runtime_id=runtime,
                    )
                verified_checkpoint = self._verify_checkpoint_file_identity(
                    relative_path=str(checkpoint_row["relative_path"]),
                    sha256=str(checkpoint_row["sha256"]),
                    size_bytes=int(checkpoint_row["size_bytes"]),
                )
            return (
                str(runtime_row["model_id"]),
                str(attempt_row["target_loaded_version"]),
                target_digest,
                int(attempt_row["target_runtime_generation"]),
                int(attempt_row["target_parameter_epoch"]),
                mode,
                verified_checkpoint,
            )

        (
            model_id,
            target_version,
            target_digest,
            target_generation,
            target_epoch,
            activation_mode,
            verified_checkpoint,
        ) = self._execute_read(read_target)
        self._authorize_artifact(
            team_id=team,
            model_id=model_id,
            version_id=target_version,
            artifact_digest=target_digest,
            require_digest=True,
        )

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnRuntimeActivationAttempt:
            runtime_row, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="confirm_runtime_activation",
                allow_consolidating=True,
                allow_isolated=True,
            )
            if str(runtime_row["model_id"]) != model_id:
                raise ResearchDawnSleepError(
                    "runtime 模型身份在授权后发生变化",
                    reason="attempt_mismatch",
                    runtime_id=runtime,
                )
            quarantine = connection.execute(
                "SELECT * FROM research_dawn_runtime_quarantines "
                "WHERE team_id=? AND runtime_id=? AND state='awaiting_confirmation'",
                (team, runtime),
            ).fetchone()
            if quarantine is None:
                raise ResearchDawnSleepError(
                    "runtime 隔离状态已解除",
                    reason="runtime_not_isolated",
                    runtime_id=runtime,
                )
            attempt_row = connection.execute(
                "SELECT * FROM research_dawn_runtime_activation_attempts "
                "WHERE team_id=? AND runtime_id=? AND attempt_id=?",
                (team, runtime, attempt_key),
            ).fetchone()
            if attempt_row is None:
                raise ResearchDawnSleepError(
                    "runtime activation attempt 不存在",
                    reason="activation_attempt_not_found",
                    runtime_id=runtime,
                )
            if (
                str(quarantine["current_attempt_id"] or "") != attempt_key
                or str(attempt_row["state"]) != "loading"
            ):
                raise ResearchDawnSleepError(
                    "activation 回执未匹配当前有效 attempt",
                    reason="attempt_mismatch",
                    runtime_id=runtime,
                )
            if (
                str(attempt_row["target_loaded_version"]) != target_version
                or int(attempt_row["target_runtime_generation"])
                != target_generation
                or int(attempt_row["target_parameter_epoch"]) != target_epoch
                or (
                    str(attempt_row["target_loaded_artifact_digest"])
                    if attempt_row["target_loaded_artifact_digest"] is not None
                    else None
                )
                != target_digest
            ):
                raise ResearchDawnSleepError(
                    "activation 目标在授权或加载期间发生变化",
                    reason="attempt_mismatch",
                    runtime_id=runtime,
                )
            if (
                str(attempt_row["started_holder_id"]) != holder
                or str(attempt_row["started_lease_id"]) != str(lease_row["lease_id"])
                or int(attempt_row["started_fencing_epoch"]) != epoch
            ):
                raise ResearchDawnSleepError(
                    "activation 回执必须由发起当前 attempt 的同一围栏租约提交",
                    reason="activation_lease_mismatch",
                    runtime_id=runtime,
                )
            if (
                normalized_receipt.loaded_version
                != str(attempt_row["target_loaded_version"])
                or normalized_receipt.runtime_generation
                != int(attempt_row["target_runtime_generation"])
                or normalized_receipt.parameter_epoch
                != int(attempt_row["target_parameter_epoch"])
                or normalized_receipt.artifact_digest
                != (
                    str(attempt_row["target_loaded_artifact_digest"])
                    if attempt_row["target_loaded_artifact_digest"] is not None
                    else None
                )
            ):
                raise ResearchDawnSleepError(
                    "activation 回执与持久化目标版本、generation、epoch 或摘要不一致",
                    reason="receipt_mismatch",
                    runtime_id=runtime,
                )
            if activation_mode == "restore_legacy":
                assert verified_checkpoint is not None
                _, checkpoint_row, current_digest = (
                    self._load_validated_legacy_checkpoint(
                        connection,
                        team_id=team,
                        runtime_id=runtime,
                        quarantine=quarantine,
                    )
                )
                if (
                    str(checkpoint_row["checkpoint_id"])
                    != str(quarantine["legacy_current_checkpoint_id"])
                    or current_digest != target_digest
                ):
                    raise ResearchDawnSleepError(
                        "旧检查点登记在确认期间发生变化",
                        reason="legacy_checkpoint_identity_mismatch",
                        runtime_id=runtime,
                    )
                self._recheck_verified_checkpoint_file(verified_checkpoint)
            new_revision = int(runtime_row["revision"]) + 1
            connection.execute(
                "UPDATE research_dawn_runtime_activation_attempts SET "
                "state='confirmed', receipt_id=?, confirmed_at=?, "
                "confirmed_holder_id=?, confirmed_lease_id=?, "
                "confirmed_fencing_epoch=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=? AND attempt_id=? AND state='loading'",
                (
                    normalized_receipt.receipt_id,
                    now_iso,
                    holder,
                    str(lease_row["lease_id"]),
                    epoch,
                    now_iso,
                    team,
                    runtime,
                    attempt_key,
                ),
            )
            legacy_pending_decision = (
                str(quarantine["legacy_active_sleep_decision_id"])
                if quarantine["legacy_active_sleep_decision_id"] is not None
                else None
            )
            if legacy_pending_decision is not None:
                migration_label = (
                    "v2"
                    if str(quarantine["reason"]).startswith("v2_")
                    else "v1"
                )
                migration_confirmed_reason = (
                    f"{migration_label}_migration_activation_confirmed"
                )
                pending_sleep = connection.execute(
                    "SELECT * FROM research_dawn_sleep_requests "
                    "WHERE team_id=? AND runtime_id=? AND decision_id=? "
                    "AND status='pending'",
                    (team, runtime, legacy_pending_decision),
                ).fetchone()
                if pending_sleep is not None:
                    connection.execute(
                        "UPDATE research_dawn_sleep_requests SET status='rejected', "
                        "resolved_at=?, resolved_holder_id=?, "
                        "resolved_fencing_epoch=?, reason=? "
                        "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                        (
                            now_iso,
                            holder,
                            epoch,
                            migration_confirmed_reason,
                            team,
                            runtime,
                            legacy_pending_decision,
                        ),
                    )
                    connection.execute(
                        "DELETE FROM research_dawn_recovery_references "
                        "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                        (team, runtime, legacy_pending_decision),
                    )
                    connection.execute(
                        "UPDATE research_dawn_sleep_adoption_attempts SET "
                        "state='cancelled', failure_reason=?, updated_at=? "
                        "WHERE team_id=? AND runtime_id=? AND decision_id=? "
                        "AND state IN ('loading','failed')",
                        (
                            "migration_activation_confirmed",
                            now_iso,
                            team,
                            runtime,
                            legacy_pending_decision,
                        ),
                    )
                    connection.execute(
                        "UPDATE research_dawn_sleep_adoptions SET state='cancelled', "
                        "failure_reason=?, updated_at=? "
                        "WHERE team_id=? AND runtime_id=? AND decision_id=? "
                        "AND state IN ('loading','failed')",
                        (
                            "migration_activation_confirmed",
                            now_iso,
                            team,
                            runtime,
                            legacy_pending_decision,
                        ),
                    )
                    self._append_history(
                        connection,
                        team_id=team,
                        runtime_id=runtime,
                        revision=new_revision,
                        event_type="migrated_pending_sleep_rejected",
                        status="consolidating",
                        actor_id=holder,
                        holder_id=holder,
                        lease_id=str(lease_row["lease_id"]),
                        fencing_epoch=epoch,
                        details={
                            "decisionId": legacy_pending_decision,
                            "reason": migration_confirmed_reason,
                            "attemptId": attempt_key,
                        },
                        occurred_at=now_iso,
                    )
                connection.execute(
                    "UPDATE research_dawn_sleep_adoption_attempts SET "
                    "state='cancelled', failure_reason=?, updated_at=? "
                    "WHERE team_id=? AND runtime_id=? AND decision_id=? "
                    "AND state IN ('loading','failed','recovery_pending')",
                    (
                        "migration_activation_confirmed",
                        now_iso,
                        team,
                        runtime,
                        legacy_pending_decision,
                    ),
                )
                connection.execute(
                    "UPDATE research_dawn_sleep_adoptions SET state='cancelled', "
                    "failure_reason=?, updated_at=? "
                    "WHERE team_id=? AND runtime_id=? AND decision_id=? "
                    "AND state IN ('loading','failed')",
                    (
                        "migration_activation_confirmed",
                        now_iso,
                        team,
                        runtime,
                        legacy_pending_decision,
                    ),
                )
                connection.execute(
                    "UPDATE research_dawn_sleep_recovery_confirmations SET "
                    "state='cancelled', updated_at=?, confirmed_at=?, "
                    "confirmed_holder_id=?, confirmed_lease_id=?, "
                    "confirmed_fencing_epoch=? "
                    "WHERE team_id=? AND runtime_id=? AND decision_id=? "
                    "AND state='awaiting_confirmation'",
                    (
                        now_iso,
                        now_iso,
                        holder,
                        str(lease_row["lease_id"]),
                        epoch,
                        team,
                        runtime,
                        legacy_pending_decision,
                    ),
                )
            restore_checkpoint = (
                quarantine["legacy_current_checkpoint_id"]
                if str(attempt_row["mode"]) == "restore_legacy"
                else None
            )
            connection.execute(
                "UPDATE research_dawn_runtimes SET loaded_version=?, "
                "loaded_manifest_json=?, loaded_artifact_digest=?, "
                "runtime_generation=?, parameter_epoch=?, status='awake', "
                "active_sleep_decision_id=NULL, current_checkpoint_id=?, "
                "safety_state='ready', safety_reason=NULL, revision=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=?",
                (
                    str(attempt_row["target_loaded_version"]),
                    str(attempt_row["target_loaded_manifest_json"]),
                    attempt_row["target_loaded_artifact_digest"],
                    int(attempt_row["target_runtime_generation"]),
                    int(attempt_row["target_parameter_epoch"]),
                    restore_checkpoint,
                    new_revision,
                    now_iso,
                    team,
                    runtime,
                ),
            )
            connection.execute(
                "UPDATE research_dawn_runtime_quarantines SET state='cleared', "
                "cleared_at=? WHERE team_id=? AND runtime_id=? "
                "AND state='awaiting_confirmation'",
                (now_iso, team, runtime),
            )
            details = {
                "mode": str(attempt_row["mode"]),
                "attemptId": attempt_key,
                "receiptId": normalized_receipt.receipt_id,
                "loadedVersion": str(attempt_row["target_loaded_version"]),
                "runtimeGeneration": int(attempt_row["target_runtime_generation"]),
                "parameterEpoch": int(attempt_row["target_parameter_epoch"]),
            }
            self._append_history(
                connection,
                team_id=team,
                runtime_id=runtime,
                revision=new_revision,
                event_type="runtime_activation_confirmed",
                status="awake",
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details=details,
                occurred_at=now_iso,
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="confirm_runtime_activation",
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details=details,
                occurred_at=now_iso,
            )
            updated = connection.execute(
                "SELECT * FROM research_dawn_runtime_activation_attempts "
                "WHERE team_id=? AND runtime_id=? AND attempt_id=?",
                (team, runtime, attempt_key),
            ).fetchone()
            return self._activation_attempt_snapshot(updated)

        def final_authorize(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> None:
            del connection, now_ms, now_iso
            self._authorize_artifact(
                team_id=team,
                model_id=model_id,
                version_id=target_version,
                artifact_digest=target_digest,
                require_digest=True,
            )

        with self._artifact_authorization_guard(
            team_id=team,
            model_id=model_id,
            version_id=target_version,
            artifact_digest=target_digest,
        ):
            return self._execute_write(mutate, before_commit=final_authorize)

    # ------------------------------------------------------------------
    # 独占租约与 fencing
    # ------------------------------------------------------------------

    def acquire_lease(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        ttl_ms: int,
    ) -> DawnLeaseSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        ttl = _clean_positive_int(ttl_ms, "ttl_ms")

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnLeaseSnapshot:
            runtime_row = self._load_runtime(
                connection, team_id=team, runtime_id=runtime
            )
            if now_ms > MAX_ISO_TIME_MS - ttl:
                raise ResearchDawnValidationError("ttl_ms 导致到期时间溢出")
            active = connection.execute(
                "SELECT * FROM research_dawn_leases "
                "WHERE team_id=? AND runtime_id=? AND ended_at_ms IS NULL",
                (team, runtime),
            ).fetchone()
            revision = int(runtime_row["revision"])
            if active is not None:
                old_expires = int(active["expires_at_ms"])
                if now_ms < old_expires:
                    raise ResearchDawnConflictError(
                        "runtime 已有未过期的独占租约", reason="lease_active"
                    )
                connection.execute(
                    "UPDATE research_dawn_leases SET ended_at_ms=?, "
                    "end_reason='expired' WHERE team_id=? AND lease_id=?",
                    (now_ms, team, active["lease_id"]),
                )
                revision += 1
                connection.execute(
                    "UPDATE research_dawn_runtimes SET revision=?, updated_at=? "
                    "WHERE team_id=? AND runtime_id=?",
                    (revision, now_iso, team, runtime),
                )
                self._append_history(
                    connection,
                    team_id=team,
                    runtime_id=runtime,
                    revision=revision,
                    event_type="lease_expired",
                    status=str(runtime_row["status"]),
                    actor_id=str(active["holder_id"]),
                    holder_id=str(active["holder_id"]),
                    lease_id=str(active["lease_id"]),
                    fencing_epoch=int(active["fencing_epoch"]),
                    details={"expiredAtMs": now_ms},
                    occurred_at=now_iso,
                )
                self._append_audit(
                    connection,
                    team_id=team,
                    runtime_id=runtime,
                    command="expire_lease",
                    actor_id=str(active["holder_id"]),
                    holder_id=str(active["holder_id"]),
                    lease_id=str(active["lease_id"]),
                    fencing_epoch=int(active["fencing_epoch"]),
                    details={"reason": "expired_on_acquire"},
                    occurred_at=now_iso,
                )
            new_epoch = int(runtime_row["fencing_epoch"]) + 1
            lease_id = _new_id("lease")
            expires_at_ms = now_ms + ttl
            connection.execute(
                "INSERT INTO research_dawn_leases ("
                "team_id, runtime_id, lease_id, holder_id, fencing_epoch, "
                "ttl_ms, acquired_at_ms, expires_at_ms, last_heartbeat_at_ms"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    team,
                    runtime,
                    lease_id,
                    holder,
                    new_epoch,
                    ttl,
                    now_ms,
                    expires_at_ms,
                    now_ms,
                ),
            )
            new_revision = revision + 1
            connection.execute(
                "UPDATE research_dawn_runtimes SET fencing_epoch=?, revision=?, "
                "updated_at=? WHERE team_id=? AND runtime_id=?",
                (new_epoch, new_revision, now_iso, team, runtime),
            )
            self._append_history(
                connection,
                team_id=team,
                runtime_id=runtime,
                revision=new_revision,
                event_type="lease_acquired",
                status=str(runtime_row["status"]),
                actor_id=holder,
                holder_id=holder,
                lease_id=lease_id,
                fencing_epoch=new_epoch,
                details={"ttlMs": ttl, "expiresAtMs": expires_at_ms},
                occurred_at=now_iso,
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="acquire_lease",
                actor_id=holder,
                holder_id=holder,
                lease_id=lease_id,
                fencing_epoch=new_epoch,
                details={"ttlMs": ttl, "expiresAtMs": expires_at_ms},
                occurred_at=now_iso,
            )
            row = connection.execute(
                "SELECT * FROM research_dawn_leases WHERE team_id=? AND lease_id=?",
                (team, lease_id),
            ).fetchone()
            return self._lease_snapshot(row, now_ms=now_ms)

        return self._execute_write(mutate)

    def renew_lease(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        ttl_ms: int | None = None,
    ) -> DawnLeaseSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        requested_ttl = (
            _clean_positive_int(ttl_ms, "ttl_ms") if ttl_ms is not None else None
        )

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnLeaseSnapshot:
            _, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="renew_lease",
                allow_consolidating=True,
                allow_isolated=True,
            )
            ttl = requested_ttl if requested_ttl is not None else int(lease_row["ttl_ms"])
            if now_ms > MAX_ISO_TIME_MS - ttl:
                raise ResearchDawnValidationError("ttl_ms 导致到期时间溢出")
            expires_at_ms = now_ms + ttl
            connection.execute(
                "UPDATE research_dawn_leases SET ttl_ms=?, expires_at_ms=?, "
                "last_heartbeat_at_ms=? WHERE team_id=? AND lease_id=?",
                (ttl, expires_at_ms, now_ms, team, lease_row["lease_id"]),
            )
            connection.execute(
                "UPDATE research_dawn_runtimes SET updated_at=? "
                "WHERE team_id=? AND runtime_id=?",
                (now_iso, team, runtime),
            )
            row = connection.execute(
                "SELECT * FROM research_dawn_leases WHERE team_id=? AND lease_id=?",
                (team, lease_row["lease_id"]),
            ).fetchone()
            return self._lease_snapshot(row, now_ms=now_ms)

        return self._execute_write(mutate)

    def heartbeat(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        ttl_ms: int | None = None,
    ) -> DawnLeaseSnapshot:
        """续约心跳；到期边界及旧 epoch 一律拒绝。"""

        return self.renew_lease(
            team_id=team_id,
            runtime_id=runtime_id,
            holder_id=holder_id,
            fencing_epoch=fencing_epoch,
            ttl_ms=ttl_ms,
        )

    def release_lease(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        reason: str = "released",
    ) -> DawnLeaseSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        normalized_reason = _clean_text(reason, "reason", max_length=512)

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnLeaseSnapshot:
            runtime_row, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="release_lease",
                allow_consolidating=True,
                allow_isolated=True,
            )
            connection.execute(
                "UPDATE research_dawn_leases SET ended_at_ms=?, "
                "end_reason='released' WHERE team_id=? AND lease_id=?",
                (now_ms, team, lease_row["lease_id"]),
            )
            new_revision = int(runtime_row["revision"]) + 1
            connection.execute(
                "UPDATE research_dawn_runtimes SET revision=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=?",
                (new_revision, now_iso, team, runtime),
            )
            self._append_history(
                connection,
                team_id=team,
                runtime_id=runtime,
                revision=new_revision,
                event_type="lease_released",
                status=str(runtime_row["status"]),
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={"reason": normalized_reason},
                occurred_at=now_iso,
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="release_lease",
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={"reason": normalized_reason},
                occurred_at=now_iso,
            )
            row = connection.execute(
                "SELECT * FROM research_dawn_leases WHERE team_id=? AND lease_id=?",
                (team, lease_row["lease_id"]),
            ).fetchone()
            return self._lease_snapshot(row, now_ms=now_ms)

        return self._execute_write(mutate)

    def expire_leases(
        self,
        *,
        team_id: str | None = None,
        runtime_id: str | None = None,
    ) -> tuple[DawnLeaseSnapshot, ...]:
        team = _clean_identifier(team_id, "team_id") if team_id is not None else None
        runtime = (
            _clean_identifier(runtime_id, "runtime_id")
            if runtime_id is not None
            else None
        )
        if runtime is not None and team is None:
            raise ResearchDawnValidationError("指定 runtime_id 时必须提供 team_id")

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> tuple[DawnLeaseSnapshot, ...]:
            params: list[Any] = [now_ms]
            query = (
                "SELECT * FROM research_dawn_leases "
                "WHERE ended_at_ms IS NULL AND expires_at_ms<=?"
            )
            if team is not None:
                query += " AND team_id=?"
                params.append(team)
            if runtime is not None:
                query += " AND runtime_id=?"
                params.append(runtime)
            rows = connection.execute(query, tuple(params)).fetchall()
            expired: list[DawnLeaseSnapshot] = []
            for row in rows:
                runtime_row = self._load_runtime(
                    connection,
                    team_id=str(row["team_id"]),
                    runtime_id=str(row["runtime_id"]),
                )
                connection.execute(
                    "UPDATE research_dawn_leases SET ended_at_ms=?, "
                    "end_reason='expired' WHERE team_id=? AND lease_id=?",
                    (now_ms, row["team_id"], row["lease_id"]),
                )
                new_revision = int(runtime_row["revision"]) + 1
                connection.execute(
                    "UPDATE research_dawn_runtimes SET revision=?, updated_at=? "
                    "WHERE team_id=? AND runtime_id=?",
                    (
                        new_revision,
                        now_iso,
                        runtime_row["team_id"],
                        runtime_row["runtime_id"],
                    ),
                )
                self._append_history(
                    connection,
                    team_id=str(row["team_id"]),
                    runtime_id=str(row["runtime_id"]),
                    revision=new_revision,
                    event_type="lease_expired",
                    status=str(runtime_row["status"]),
                    actor_id=str(row["holder_id"]),
                    holder_id=str(row["holder_id"]),
                    lease_id=str(row["lease_id"]),
                    fencing_epoch=int(row["fencing_epoch"]),
                    details={"expiredAtMs": now_ms},
                    occurred_at=now_iso,
                )
                self._append_audit(
                    connection,
                    team_id=str(row["team_id"]),
                    runtime_id=str(row["runtime_id"]),
                    command="expire_leases",
                    actor_id="system",
                    holder_id=str(row["holder_id"]),
                    lease_id=str(row["lease_id"]),
                    fencing_epoch=int(row["fencing_epoch"]),
                    details={"expiredAtMs": now_ms},
                    occurred_at=now_iso,
                )
                updated = connection.execute(
                    "SELECT * FROM research_dawn_leases "
                    "WHERE team_id=? AND lease_id=?",
                    (row["team_id"], row["lease_id"]),
                ).fetchone()
                expired.append(self._lease_snapshot(updated, now_ms=now_ms))
            return tuple(expired)

        return self._execute_write(mutate)

    def get_lease(
        self, *, team_id: str, runtime_id: str, lease_id: str
    ) -> DawnLeaseSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        lease = _clean_identifier(lease_id, "lease_id", max_length=256)
        observed_now_ms, _ = self._now_parts()

        def read(
            connection: sqlite3.Connection,
        ) -> tuple[sqlite3.Row, tuple[str, int, int] | None]:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            row = connection.execute(
                "SELECT * FROM research_dawn_leases "
                "WHERE team_id=? AND runtime_id=? AND lease_id=?",
                (team, runtime, lease),
            ).fetchone()
            if row is None:
                raise ResearchDawnNotFoundError("租约不存在或不属于当前 runtime")
            expired_identity = None
            if (
                row["ended_at_ms"] is None
                and observed_now_ms >= int(row["expires_at_ms"])
            ):
                expired_identity = (
                    str(row["lease_id"]),
                    int(row["fencing_epoch"]),
                    int(row["expires_at_ms"]),
                )
            return row, expired_identity

        row, expired_identity = self._execute_read(read)
        if expired_identity is None:
            return self._lease_snapshot(row, now_ms=observed_now_ms)

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnLeaseSnapshot:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            current = connection.execute(
                "SELECT * FROM research_dawn_leases "
                "WHERE team_id=? AND runtime_id=? AND lease_id=?",
                (team, runtime, lease),
            ).fetchone()
            if current is None:
                raise ResearchDawnNotFoundError("租约不存在或不属于当前 runtime")
            if current["ended_at_ms"] is None:
                current_identity = (
                    str(current["lease_id"]),
                    int(current["fencing_epoch"]),
                    int(current["expires_at_ms"]),
                )
                effective_check_ms = now_ms
                if current_identity == expired_identity:
                    effective_check_ms = max(now_ms, observed_now_ms)
                if effective_check_ms >= int(current["expires_at_ms"]):
                    self._record_lease_expiration_in_tx(
                        connection,
                        team_id=team,
                        runtime_id=runtime,
                        lease_id=lease,
                        expired_at_ms=int(current["expires_at_ms"]),
                        occurred_at=now_iso,
                    )
                    current = connection.execute(
                        "SELECT * FROM research_dawn_leases "
                        "WHERE team_id=? AND runtime_id=? AND lease_id=?",
                        (team, runtime, lease),
                    ).fetchone()
            return self._lease_snapshot(current, now_ms=now_ms)

        return self._execute_write(mutate)

    def get_active_lease(
        self, *, team_id: str, runtime_id: str
    ) -> DawnLeaseSnapshot | None:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        observed_now_ms, _ = self._now_parts()

        def read(
            connection: sqlite3.Connection,
        ) -> tuple[sqlite3.Row | None, tuple[str, int, int] | None]:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            row = connection.execute(
                "SELECT * FROM research_dawn_leases "
                "WHERE team_id=? AND runtime_id=? AND ended_at_ms IS NULL",
                (team, runtime),
            ).fetchone()
            if row is None:
                return None, None
            expired_identity = None
            if observed_now_ms >= int(row["expires_at_ms"]):
                expired_identity = (
                    str(row["lease_id"]),
                    int(row["fencing_epoch"]),
                    int(row["expires_at_ms"]),
                )
            return row, expired_identity

        row, expired_identity = self._execute_read(read)
        if row is None:
            return None
        if expired_identity is None:
            return self._lease_snapshot(row, now_ms=observed_now_ms)

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnLeaseSnapshot | None:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            active_rows = connection.execute(
                "SELECT * FROM research_dawn_leases "
                "WHERE team_id=? AND runtime_id=? AND ended_at_ms IS NULL",
                (team, runtime),
            ).fetchall()
            for active_row in active_rows:
                identity = (
                    str(active_row["lease_id"]),
                    int(active_row["fencing_epoch"]),
                    int(active_row["expires_at_ms"]),
                )
                effective_check_ms = (
                    max(now_ms, observed_now_ms)
                    if identity == expired_identity
                    else now_ms
                )
                if effective_check_ms < int(active_row["expires_at_ms"]):
                    continue
                self._record_lease_expiration_in_tx(
                    connection,
                    team_id=team,
                    runtime_id=runtime,
                    lease_id=str(active_row["lease_id"]),
                    expired_at_ms=int(active_row["expires_at_ms"]),
                    occurred_at=now_iso,
                )
            current = connection.execute(
                "SELECT * FROM research_dawn_leases "
                "WHERE team_id=? AND runtime_id=? AND ended_at_ms IS NULL",
                (team, runtime),
            ).fetchone()
            return (
                self._lease_snapshot(current, now_ms=now_ms)
                if current is not None
                else None
            )

        return self._execute_write(mutate)

    def list_leases(
        self, *, team_id: str, runtime_id: str
    ) -> tuple[DawnLeaseSnapshot, ...]:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        observed_now_ms, _ = self._now_parts()

        def read(
            connection: sqlite3.Connection,
        ) -> tuple[list[sqlite3.Row], set[tuple[str, int, int]]]:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            rows = connection.execute(
                "SELECT * FROM research_dawn_leases "
                "WHERE team_id=? AND runtime_id=? ORDER BY fencing_epoch",
                (team, runtime),
            ).fetchall()
            expired_identities = {
                (
                    str(row["lease_id"]),
                    int(row["fencing_epoch"]),
                    int(row["expires_at_ms"]),
                )
                for row in rows
                if row["ended_at_ms"] is None
                and observed_now_ms >= int(row["expires_at_ms"])
            }
            return rows, expired_identities

        rows, expired_identities = self._execute_read(read)
        if not expired_identities:
            return tuple(
                self._lease_snapshot(row, now_ms=observed_now_ms) for row in rows
            )

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> tuple[DawnLeaseSnapshot, ...]:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            current_rows = connection.execute(
                "SELECT * FROM research_dawn_leases "
                "WHERE team_id=? AND runtime_id=? ORDER BY fencing_epoch",
                (team, runtime),
            ).fetchall()
            for row in current_rows:
                if row["ended_at_ms"] is not None:
                    continue
                identity = (
                    str(row["lease_id"]),
                    int(row["fencing_epoch"]),
                    int(row["expires_at_ms"]),
                )
                effective_check_ms = (
                    max(now_ms, observed_now_ms)
                    if identity in expired_identities
                    else now_ms
                )
                if effective_check_ms < int(row["expires_at_ms"]):
                    continue
                self._record_lease_expiration_in_tx(
                    connection,
                    team_id=team,
                    runtime_id=runtime,
                    lease_id=str(row["lease_id"]),
                    expired_at_ms=int(row["expires_at_ms"]),
                    occurred_at=now_iso,
                )
            updated_rows = connection.execute(
                "SELECT * FROM research_dawn_leases "
                "WHERE team_id=? AND runtime_id=? ORDER BY fencing_epoch",
                (team, runtime),
            ).fetchall()
            return tuple(
                self._lease_snapshot(row, now_ms=now_ms) for row in updated_rows
            )

        return self._execute_write(mutate)

    # ------------------------------------------------------------------
    # 离线语义观察缓冲、ack 与重放
    # ------------------------------------------------------------------

    def append_observation(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        local_sequence: int,
        idempotency_key: str,
        event_type: str,
        payload: Any,
        captured_at: str | datetime | int | None = None,
    ) -> DawnObservationSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        sequence = _clean_positive_int(local_sequence, "local_sequence")
        key = _clean_identifier(idempotency_key, "idempotency_key", max_length=256)
        normalized_type = _clean_identifier(event_type, "event_type", max_length=128)
        normalized_payload = _normalize_semantic_json(payload, "payload")
        captured_iso = (
            _to_iso_time(captured_at, "captured_at")
            if captured_at is not None
            else None
        )
        request_digest = _sha256_text(
            _canonical_json(
                {
                    "teamId": team,
                    "runtimeId": runtime,
                    "holderId": holder,
                    "localSequence": sequence,
                    "idempotencyKey": key,
                    "eventType": normalized_type,
                    "payload": normalized_payload,
                    "capturedAt": captured_iso,
                }
            )
        )
        payload_json = _canonical_json(normalized_payload)

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnObservationSnapshot:
            self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="append_observation",
                allow_consolidating=False,
            )
            existing_key = connection.execute(
                "SELECT * FROM research_dawn_observations "
                "WHERE team_id=? AND runtime_id=? AND holder_id=? "
                "AND idempotency_key=?",
                (team, runtime, holder, key),
            ).fetchone()
            if existing_key is not None:
                if str(existing_key["request_digest"]) != request_digest:
                    raise ResearchDawnIdempotencyConflictError(
                        "同一幂等键被用于不同观察事件内容",
                        team_id=team,
                        runtime_id=runtime,
                        idempotency_key=key,
                    )
                return self._observation_snapshot(existing_key)
            existing_sequence = connection.execute(
                "SELECT 1 FROM research_dawn_observations "
                "WHERE team_id=? AND runtime_id=? AND holder_id=? "
                "AND local_sequence=?",
                (team, runtime, holder, sequence),
            ).fetchone()
            if existing_sequence is not None:
                raise ResearchDawnConflictError(
                    "local_sequence 已被不同幂等键占用",
                    reason="sequence_conflict",
                )
            event_id = _new_id("obs")
            captured = captured_iso if captured_iso is not None else now_iso
            connection.execute(
                "INSERT INTO research_dawn_observations ("
                "team_id, runtime_id, holder_id, local_sequence, event_id, "
                "idempotency_key, event_type, payload_json, request_digest, "
                "captured_at, received_at, fencing_epoch"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    team,
                    runtime,
                    holder,
                    sequence,
                    event_id,
                    key,
                    normalized_type,
                    payload_json,
                    request_digest,
                    captured,
                    now_iso,
                    epoch,
                ),
            )
            row = connection.execute(
                "SELECT * FROM research_dawn_observations "
                "WHERE team_id=? AND runtime_id=? AND holder_id=? "
                "AND local_sequence=?",
                (team, runtime, holder, sequence),
            ).fetchone()
            return self._observation_snapshot(row)

        return self._execute_write(mutate)

    def acknowledge_observations(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        up_to_sequence: int,
    ) -> DawnAckCursorSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        target = _clean_positive_int(up_to_sequence, "up_to_sequence")

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnAckCursorSnapshot:
            _, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="acknowledge_observations",
                allow_consolidating=False,
            )
            existing = connection.execute(
                "SELECT * FROM research_dawn_ack_cursors "
                "WHERE team_id=? AND runtime_id=? AND holder_id=?",
                (team, runtime, holder),
            ).fetchone()
            current_ack = int(existing["acked_sequence"]) if existing else 0
            if target < current_ack:
                raise ResearchDawnConflictError(
                    "ack cursor 不能回退", reason="ack_regression"
                )
            if target == current_ack and existing is not None:
                return self._ack_snapshot(existing)
            max_row = connection.execute(
                "SELECT COALESCE(MAX(local_sequence), 0) AS max_sequence "
                "FROM research_dawn_observations "
                "WHERE team_id=? AND runtime_id=? AND holder_id=?",
                (team, runtime, holder),
            ).fetchone()
            max_sequence = int(max_row["max_sequence"])
            if target > max_sequence:
                raise ResearchDawnConflictError(
                    f"不能确认尚未收到的序号 {target}（当前最大 {max_sequence}）",
                    reason="ack_beyond_received",
                )
            received_count = int(
                connection.execute(
                    "SELECT COUNT(*) AS row_count FROM research_dawn_observations "
                    "WHERE team_id=? AND runtime_id=? AND holder_id=? "
                    "AND local_sequence>? AND local_sequence<=?",
                    (team, runtime, holder, current_ack, target),
                ).fetchone()["row_count"]
            )
            if received_count != target - current_ack:
                raise ResearchDawnConflictError(
                    f"序号 {current_ack + 1}..{target} 存在缺失，不能推进 ack cursor",
                    reason="ack_beyond_received",
                )
            connection.execute(
                "INSERT INTO research_dawn_ack_cursors ("
                "team_id, runtime_id, holder_id, acked_sequence, updated_at, "
                "lease_id, fencing_epoch"
                ") VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(team_id, runtime_id, holder_id) DO UPDATE SET "
                "acked_sequence=excluded.acked_sequence, "
                "updated_at=excluded.updated_at, "
                "lease_id=excluded.lease_id, "
                "fencing_epoch=excluded.fencing_epoch",
                (
                    team,
                    runtime,
                    holder,
                    target,
                    now_iso,
                    lease_row["lease_id"],
                    epoch,
                ),
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="acknowledge_observations",
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={
                    "previousAck": current_ack,
                    "ackedSequence": target,
                },
                occurred_at=now_iso,
            )
            row = connection.execute(
                "SELECT * FROM research_dawn_ack_cursors "
                "WHERE team_id=? AND runtime_id=? AND holder_id=?",
                (team, runtime, holder),
            ).fetchone()
            return self._ack_snapshot(row)

        return self._execute_write(mutate)

    def get_ack_cursor(
        self, *, team_id: str, runtime_id: str, holder_id: str
    ) -> DawnAckCursorSnapshot | None:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)

        def read(connection: sqlite3.Connection) -> DawnAckCursorSnapshot | None:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            row = connection.execute(
                "SELECT * FROM research_dawn_ack_cursors "
                "WHERE team_id=? AND runtime_id=? AND holder_id=?",
                (team, runtime, holder),
            ).fetchone()
            return self._ack_snapshot(row) if row is not None else None

        return self._execute_read(read)

    @staticmethod
    def _missing_ranges(
        sequences: list[int], *, start: int, end: int
    ) -> tuple[DawnSequenceRange, ...]:
        if end < start:
            return ()
        missing: list[DawnSequenceRange] = []
        expected = start
        for sequence in sequences:
            if sequence < expected:
                continue
            if sequence > end:
                break
            if sequence > expected:
                missing.append(
                    DawnSequenceRange(
                        start_sequence=expected, end_sequence=sequence - 1
                    )
                )
            expected = sequence + 1
        if expected <= end:
            missing.append(
                DawnSequenceRange(start_sequence=expected, end_sequence=end)
            )
        return tuple(missing)

    def list_missing_observation_ranges(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        from_sequence: int | None = None,
        through_sequence: int | None = None,
        limit: int = MAX_EVENT_PAGE_SIZE,
    ) -> tuple[DawnSequenceRange, ...]:
        """返回有界数量的缺口区间。

        缺口在 SQLite 窗口查询中计算，返回结果受 limit 限制，查询只读取
        ``[from_sequence, through_sequence]`` 区间并避免把整个观察窗口加载到
        Python 内存。需要限制单次扫描量时，调用方应按页收紧
        ``through_sequence`` 并以上一页末缺口 end+1 续页；末区间到达
        ``2**63-1`` 时已无下一页，不能再递增。``read_replay`` 只使用当前页
        行数据计算缺口语义，不调用本方法做窗口扫描。尾部缺口使用 SQL
        边界分支而非超范围哨兵，因此 ``2**63-1`` 也是合法序号。
        """

        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        page_limit = _clean_limit(limit)
        explicit_start = (
            _clean_positive_int(from_sequence, "from_sequence")
            if from_sequence is not None
            else None
        )
        explicit_end = (
            _clean_non_negative_int(through_sequence, "through_sequence")
            if through_sequence is not None
            else None
        )

        def read(connection: sqlite3.Connection) -> tuple[DawnSequenceRange, ...]:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            ack_row = connection.execute(
                "SELECT acked_sequence FROM research_dawn_ack_cursors "
                "WHERE team_id=? AND runtime_id=? AND holder_id=?",
                (team, runtime, holder),
            ).fetchone()
            start = (
                explicit_start
                if explicit_start is not None
                else (int(ack_row["acked_sequence"]) + 1 if ack_row else 1)
            )
            if explicit_end is not None:
                end = explicit_end
            else:
                max_row = connection.execute(
                    "SELECT COALESCE(MAX(local_sequence), 0) AS max_sequence "
                    "FROM research_dawn_observations "
                    "WHERE team_id=? AND runtime_id=? AND holder_id=?",
                    (team, runtime, holder),
                ).fetchone()
                end = int(max_row["max_sequence"])
            if end < start:
                return ()
            rows = connection.execute(
                "WITH in_range AS ("
                " SELECT local_sequence AS seq"
                " FROM research_dawn_observations"
                " WHERE team_id=? AND runtime_id=? AND holder_id=?"
                " AND local_sequence>=? AND local_sequence<=?"
                "), internal_gaps AS ("
                " SELECT prev_seq+1 AS start_sequence, seq-1 AS end_sequence"
                " FROM (SELECT seq, LAG(seq) OVER (ORDER BY seq) AS prev_seq"
                " FROM in_range)"
                " WHERE prev_seq IS NOT NULL AND seq > prev_seq+1"
                "), edge_gaps AS ("
                " SELECT ? AS start_sequence, MIN(seq)-1 AS end_sequence"
                " FROM in_range HAVING COUNT(*)>0 AND MIN(seq)>?"
                " UNION ALL"
                " SELECT CASE WHEN MAX(seq)<? THEN MAX(seq)+1 END AS start_sequence,"
                " ? AS end_sequence"
                " FROM in_range HAVING COUNT(*)>0 AND MAX(seq)<?"
                " UNION ALL"
                " SELECT ? AS start_sequence, ? AS end_sequence"
                " WHERE NOT EXISTS (SELECT 1 FROM in_range)"
                "), gaps AS ("
                " SELECT start_sequence, end_sequence FROM internal_gaps"
                " UNION ALL"
                " SELECT start_sequence, end_sequence FROM edge_gaps"
                ") SELECT start_sequence, end_sequence FROM gaps "
                "ORDER BY start_sequence LIMIT ?",
                (
                    team,
                    runtime,
                    holder,
                    start,
                    end,
                    start,
                    start,
                    end,
                    end,
                    end,
                    start,
                    end,
                    page_limit,
                ),
            ).fetchall()
            return tuple(
                DawnSequenceRange(
                    start_sequence=int(row["start_sequence"]),
                    end_sequence=int(row["end_sequence"]),
                )
                for row in rows
            )

        return self._execute_read(read)

    def read_replay(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        after_sequence: int = 0,
        through_sequence: int | None = None,
        limit: int = 200,
    ) -> DawnReplayBatch:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        after = _clean_non_negative_int(after_sequence, "after_sequence")
        explicit_through = (
            _clean_non_negative_int(through_sequence, "through_sequence")
            if through_sequence is not None
            else None
        )
        if explicit_through is not None and explicit_through < after:
            raise ResearchDawnValidationError(
                "through_sequence 不能小于 after_sequence"
            )
        page_limit = _clean_limit(limit)

        def read(connection: sqlite3.Connection) -> DawnReplayBatch:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            ack_row = connection.execute(
                "SELECT * FROM research_dawn_ack_cursors "
                "WHERE team_id=? AND runtime_id=? AND holder_id=?",
                (team, runtime, holder),
            ).fetchone()
            max_row = connection.execute(
                "SELECT COALESCE(MAX(local_sequence), 0) AS max_sequence "
                "FROM research_dawn_observations "
                "WHERE team_id=? AND runtime_id=? AND holder_id=?",
                (team, runtime, holder),
            ).fetchone()
            max_sequence = int(max_row["max_sequence"])
            effective_through = (
                explicit_through
                if explicit_through is not None
                else max(max_sequence, after)
            )
            rows = connection.execute(
                "SELECT * FROM research_dawn_observations "
                "WHERE team_id=? AND runtime_id=? AND holder_id=? "
                "AND local_sequence>? AND local_sequence<=? "
                "ORDER BY local_sequence LIMIT ?",
                (team, runtime, holder, after, effective_through, page_limit + 1),
            ).fetchall()
            has_more = len(rows) > page_limit
            page_rows = rows[:page_limit]
            observations = tuple(
                self._observation_snapshot(row) for row in page_rows
            )
            next_after = (
                observations[-1].local_sequence if observations else after
            )
            # 每页的 missing_ranges 仅覆盖本页已推进到的序号前缀；剩余区间由后续页继续报告。
            missing_end = (
                next_after if has_more and observations else effective_through
            )
            missing = self._missing_ranges(
                [item.local_sequence for item in observations],
                start=after + 1,
                end=missing_end,
            )
            return DawnReplayBatch(
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                after_sequence=after,
                through_sequence=effective_through,
                ack_cursor=(
                    self._ack_snapshot(ack_row) if ack_row is not None else None
                ),
                observations=observations,
                missing_ranges=missing,
                next_after_sequence=next_after,
                has_more=has_more,
            )

        return self._execute_read(read)

    # ------------------------------------------------------------------
    # 聚合遥测
    # ------------------------------------------------------------------

    @staticmethod
    def _telemetry_count(value: Any, field: str) -> int:
        if _is_tensor_like(value) or isinstance(
            value, (list, tuple, dict, set, bytes, bytearray, memoryview, str)
        ):
            raise ResearchDawnTelemetryError(
                f"{field} 拒绝张量或大型原语对象", reason="heavy_payload_rejected"
            )
        if isinstance(value, bool) or not isinstance(value, int):
            raise ResearchDawnTelemetryError(
                f"{field} 必须是整数计数", reason="unsupported_metric"
            )
        if value < 0 or value > MAX_INT64:
            raise ResearchDawnTelemetryError(
                f"{field} 必须是非负 64 位整数", reason="out_of_range"
            )
        return value

    @staticmethod
    def _telemetry_latency(value: Any, field: str) -> float:
        if _is_tensor_like(value) or isinstance(
            value, (list, tuple, dict, set, bytes, bytearray, memoryview, str)
        ):
            raise ResearchDawnTelemetryError(
                f"{field} 拒绝张量或大型原语对象", reason="heavy_payload_rejected"
            )
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ResearchDawnTelemetryError(
                f"{field} 必须是有限数值", reason="unsupported_metric"
            )
        numeric = float(value)
        if not math.isfinite(numeric) or numeric < 0 or numeric > 1e300:
            raise ResearchDawnTelemetryError(
                f"{field} 超出有限非负范围", reason="out_of_range"
            )
        return numeric

    def record_telemetry(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        batch_id: str,
        bucket_start: str | datetime | int,
        bucket_end: str | datetime | int,
        ticks: Any = 0,
        neural_updates: Any = 0,
        nanbeige_calls: Any = 0,
        sleep_requests: Any = 0,
        errors: Any = 0,
        latency_ms_sum: Any = 0,
        latency_ms_max: Any = 0,
        checkpoint_count: Any = 0,
    ) -> DawnTelemetryAggregate:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        batch = _clean_identifier(batch_id, "batch_id", max_length=256)
        start_ms = _to_epoch_ms(bucket_start, "bucket_start")
        end_ms = _to_epoch_ms(bucket_end, "bucket_end")
        if end_ms <= start_ms:
            raise ResearchDawnValidationError("bucket_end 必须大于 bucket_start")
        normalized_metrics = {
            "ticks": self._telemetry_count(ticks, "ticks"),
            "neuralUpdates": self._telemetry_count(neural_updates, "neural_updates"),
            "nanbeigeCalls": self._telemetry_count(
                nanbeige_calls, "nanbeige_calls"
            ),
            "sleepRequests": self._telemetry_count(
                sleep_requests, "sleep_requests"
            ),
            "errors": self._telemetry_count(errors, "errors"),
            "latencyMsSum": self._telemetry_latency(
                latency_ms_sum, "latency_ms_sum"
            ),
            "latencyMsMax": self._telemetry_latency(
                latency_ms_max, "latency_ms_max"
            ),
            "checkpointCount": self._telemetry_count(
                checkpoint_count, "checkpoint_count"
            ),
        }
        if normalized_metrics["latencyMsMax"] > normalized_metrics["latencyMsSum"] + 1e-9:
            raise ResearchDawnTelemetryError(
                "latency_ms_max 不能大于 latency_ms_sum", reason="inconsistent_metric"
            )
        request_digest = _sha256_text(
            _canonical_json(
                {
                    "teamId": team,
                    "runtimeId": runtime,
                    "holderId": holder,
                    "batchId": batch,
                    "bucketStartMs": start_ms,
                    "bucketEndMs": end_ms,
                    "metrics": normalized_metrics,
                }
            )
        )

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnTelemetryAggregate:
            _, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="record_telemetry",
                allow_consolidating=False,
            )
            existing_batch = connection.execute(
                "SELECT * FROM research_dawn_telemetry_batches "
                "WHERE team_id=? AND runtime_id=? AND batch_id=?",
                (team, runtime, batch),
            ).fetchone()
            if existing_batch is not None:
                if str(existing_batch["request_digest"]) != request_digest:
                    raise ResearchDawnIdempotencyConflictError(
                        "同一遥测批次号被用于不同窗口或指标",
                        team_id=team,
                        runtime_id=runtime,
                        idempotency_key=batch,
                    )
                aggregate = connection.execute(
                    "SELECT * FROM research_dawn_telemetry_aggregates "
                    "WHERE team_id=? AND runtime_id=? "
                    "AND bucket_start_ms=? AND bucket_end_ms=?",
                    (
                        team,
                        runtime,
                        int(existing_batch["bucket_start_ms"]),
                        int(existing_batch["bucket_end_ms"]),
                    ),
                ).fetchone()
                if aggregate is None:
                    raise ResearchDawnSchemaError("遥测批次缺少对应聚合窗口")
                return self._telemetry_snapshot(aggregate)
            existing_aggregate = connection.execute(
                "SELECT * FROM research_dawn_telemetry_aggregates "
                "WHERE team_id=? AND runtime_id=? "
                "AND bucket_start_ms=? AND bucket_end_ms=?",
                (team, runtime, start_ms, end_ms),
            ).fetchone()
            if existing_aggregate is not None:
                integer_increments = {
                    "batch_count": 1,
                    "ticks": normalized_metrics["ticks"],
                    "neural_updates": normalized_metrics["neuralUpdates"],
                    "nanbeige_calls": normalized_metrics["nanbeigeCalls"],
                    "sleep_requests": normalized_metrics["sleepRequests"],
                    "errors": normalized_metrics["errors"],
                    "checkpoint_count": normalized_metrics["checkpointCount"],
                }
                for column, increment in integer_increments.items():
                    if int(existing_aggregate[column]) + increment > MAX_INT64:
                        raise ResearchDawnTelemetryError(
                            f"遥测聚合 {column} 超过 64 位整数上限",
                            reason="integer_overflow",
                        )
                new_latency_sum = (
                    float(existing_aggregate["latency_ms_sum"])
                    + normalized_metrics["latencyMsSum"]
                )
                if not math.isfinite(new_latency_sum):
                    raise ResearchDawnTelemetryError(
                        "聚合 latency_ms_sum 溢出", reason="out_of_range"
                    )
            connection.execute(
                "INSERT INTO research_dawn_telemetry_aggregates ("
                "team_id, runtime_id, bucket_start_ms, bucket_end_ms, "
                "batch_count, ticks, neural_updates, nanbeige_calls, "
                "sleep_requests, errors, latency_ms_sum, latency_ms_max, "
                "checkpoint_count, updated_at"
                ") VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(team_id, runtime_id, bucket_start_ms, bucket_end_ms) "
                "DO UPDATE SET batch_count=batch_count+1, "
                "ticks=ticks+excluded.ticks, "
                "neural_updates=neural_updates+excluded.neural_updates, "
                "nanbeige_calls=nanbeige_calls+excluded.nanbeige_calls, "
                "sleep_requests=sleep_requests+excluded.sleep_requests, "
                "errors=errors+excluded.errors, "
                "latency_ms_sum=latency_ms_sum+excluded.latency_ms_sum, "
                "latency_ms_max=MAX(latency_ms_max, excluded.latency_ms_max), "
                "checkpoint_count=checkpoint_count+excluded.checkpoint_count, "
                "updated_at=excluded.updated_at",
                (
                    team,
                    runtime,
                    start_ms,
                    end_ms,
                    normalized_metrics["ticks"],
                    normalized_metrics["neuralUpdates"],
                    normalized_metrics["nanbeigeCalls"],
                    normalized_metrics["sleepRequests"],
                    normalized_metrics["errors"],
                    normalized_metrics["latencyMsSum"],
                    normalized_metrics["latencyMsMax"],
                    normalized_metrics["checkpointCount"],
                    now_iso,
                ),
            )
            connection.execute(
                "INSERT INTO research_dawn_telemetry_batches ("
                "team_id, runtime_id, batch_id, bucket_start_ms, bucket_end_ms, "
                "request_digest, holder_id, lease_id, fencing_epoch, received_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    team,
                    runtime,
                    batch,
                    start_ms,
                    end_ms,
                    request_digest,
                    holder,
                    lease_row["lease_id"],
                    epoch,
                    now_iso,
                ),
            )
            aggregate = connection.execute(
                "SELECT * FROM research_dawn_telemetry_aggregates "
                "WHERE team_id=? AND runtime_id=? "
                "AND bucket_start_ms=? AND bucket_end_ms=?",
                (team, runtime, start_ms, end_ms),
            ).fetchone()
            return self._telemetry_snapshot(aggregate)

        return self._execute_write(mutate)

    def query_telemetry(
        self,
        *,
        team_id: str,
        runtime_id: str,
        bucket_start: str | datetime | int | None = None,
        bucket_end: str | datetime | int | None = None,
    ) -> tuple[DawnTelemetryAggregate, ...]:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        start_ms = (
            _to_epoch_ms(bucket_start, "bucket_start")
            if bucket_start is not None
            else None
        )
        end_ms = (
            _to_epoch_ms(bucket_end, "bucket_end")
            if bucket_end is not None
            else None
        )

        def read(connection: sqlite3.Connection) -> tuple[DawnTelemetryAggregate, ...]:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            query = (
                "SELECT * FROM research_dawn_telemetry_aggregates "
                "WHERE team_id=? AND runtime_id=?"
            )
            params: list[Any] = [team, runtime]
            if start_ms is not None:
                query += " AND bucket_start_ms=?"
                params.append(start_ms)
            if end_ms is not None:
                query += " AND bucket_end_ms=?"
                params.append(end_ms)
            query += " ORDER BY bucket_start_ms, bucket_end_ms"
            rows = connection.execute(query, tuple(params)).fetchall()
            return tuple(self._telemetry_snapshot(row) for row in rows)

        return self._execute_read(read)

    # ------------------------------------------------------------------
    # 检查点目录、固定与安全 GC
    # ------------------------------------------------------------------

    @staticmethod
    def _checkpoint_grant_snapshot(
        row: sqlite3.Row,
    ) -> DawnCheckpointGenerationGrant:
        return DawnCheckpointGenerationGrant(
            grant_id=str(row["grant_id"]),
            team_id=str(row["team_id"]),
            runtime_id=str(row["runtime_id"]),
            decision_id=str(row["decision_id"]),
            request_digest=str(row["request_digest"]),
            source_revision=int(row["source_revision"]),
            checkpoint_id=str(row["checkpoint_id"]),
            created_at=str(row["created_at"]),
        )

    def issue_checkpoint_generation_grant(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        decision_id: str,
        checkpoint_id: str,
        actor_id: str | None = None,
    ) -> DawnCheckpointGenerationGrant:
        """为当前睡眠决议签发绑定到 decision/request_digest/checkpoint 的生成凭证。

        凭证由服务持久化并带随机不可猜测 ID；同一 checkpoint_id 只能属于一个
        decision。登记睡眠检查点必须原样提交该凭证，服务不再按当前 pending
        request 自动反推候选归属。
        """

        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        decision_key = _clean_identifier(decision_id, "decision_id", max_length=256)
        checkpoint = _clean_identifier(checkpoint_id, "checkpoint_id")
        actor = (
            _clean_identifier(actor_id, "actor_id", max_length=256)
            if actor_id is not None
            else holder
        )

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnCheckpointGenerationGrant:
            runtime_row, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="issue_checkpoint_generation_grant",
                allow_consolidating=True,
            )
            runtime_row, sleep_row = self._require_pending_sleep_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            existing_grant = connection.execute(
                "SELECT * FROM research_dawn_checkpoint_grants "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (team, runtime, checkpoint),
            ).fetchone()
            if existing_grant is not None:
                if (
                    str(existing_grant["decision_id"]) == decision_key
                    and str(existing_grant["request_digest"])
                    == str(sleep_row["request_digest"])
                    and int(existing_grant["source_revision"])
                    == int(sleep_row["source_revision"])
                ):
                    return self._checkpoint_grant_snapshot(existing_grant)
                raise ResearchDawnSleepError(
                    "checkpoint_id 的生成凭证已绑定到其他睡眠决议",
                    reason="checkpoint_generation_bound_other_decision",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            existing_checkpoint = connection.execute(
                "SELECT 1 FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (team, runtime, checkpoint),
            ).fetchone()
            if existing_checkpoint is not None:
                raise ResearchDawnSleepError(
                    "已登记的检查点不能追认为当前睡眠决策候选",
                    reason="checkpoint_already_registered",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            grant_id = _new_id("chkgrant")
            connection.execute(
                "INSERT INTO research_dawn_checkpoint_grants ("
                "grant_id, team_id, runtime_id, decision_id, request_digest, "
                "source_revision, checkpoint_id, created_at, created_by, "
                "created_holder_id, created_lease_id, created_fencing_epoch"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    grant_id,
                    team,
                    runtime,
                    decision_key,
                    str(sleep_row["request_digest"]),
                    int(sleep_row["source_revision"]),
                    checkpoint,
                    now_iso,
                    actor,
                    holder,
                    str(lease_row["lease_id"]),
                    epoch,
                ),
            )
            new_revision = int(runtime_row["revision"]) + 1
            connection.execute(
                "UPDATE research_dawn_runtimes SET revision=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=?",
                (new_revision, now_iso, team, runtime),
            )
            self._append_history(
                connection,
                team_id=team,
                runtime_id=runtime,
                revision=new_revision,
                event_type="checkpoint_generation_granted",
                status="consolidating",
                actor_id=actor,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={
                    "decisionId": decision_key,
                    "checkpointId": checkpoint,
                    "grantId": grant_id,
                },
                occurred_at=now_iso,
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="issue_checkpoint_generation_grant",
                actor_id=actor,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={
                    "decisionId": decision_key,
                    "checkpointId": checkpoint,
                    "grantId": grant_id,
                },
                occurred_at=now_iso,
            )
            row = connection.execute(
                "SELECT * FROM research_dawn_checkpoint_grants WHERE grant_id=?",
                (grant_id,),
            ).fetchone()
            return self._checkpoint_grant_snapshot(row)

        return self._execute_write(mutate)

    def register_checkpoint(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        manifest: DawnCheckpointManifest | Mapping[str, Any],
        generation_grant: DawnCheckpointGenerationGrant | str | None = None,
    ) -> DawnCheckpointSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        normalized = _normalize_checkpoint_manifest(manifest)
        if normalized.artifact_digest is not None and normalized.artifact_digest == normalized.sha256:
            raise ResearchDawnValidationError(
                "manifest.artifact_digest 是模型产物摘要，不能复用 checkpoint sha256"
            )
        requested_grant_id: str | None = None
        requested_grant: DawnCheckpointGenerationGrant | None = None
        if generation_grant is not None:
            if isinstance(generation_grant, DawnCheckpointGenerationGrant):
                requested_grant = generation_grant
                requested_grant_id = _clean_identifier(
                    generation_grant.grant_id, "generation_grant.grant_id"
                )
            elif isinstance(generation_grant, str):
                requested_grant_id = _clean_identifier(
                    generation_grant, "generation_grant"
                )
            else:
                raise ResearchDawnValidationError(
                    "generation_grant 必须是 DawnCheckpointGenerationGrant 或 grant_id"
                )
        compatibility = normalized.compatibility_manifest
        if not isinstance(compatibility, DawnCompatibilityManifest):
            compatibility = _normalize_manifest(
                compatibility, "manifest.compatibility_manifest"
            )
        compatibility_json = self._compatibility_json(compatibility)
        digest = _manifest_digest(normalized)
        digest_without_artifact = _manifest_digest(
            normalized, include_artifact_digest=False
        )

        def read_model_context(connection: sqlite3.Connection) -> tuple[str, str, str | None]:
            runtime_row = self._load_runtime(
                connection, team_id=team, runtime_id=runtime
            )
            loaded_version = (
                str(runtime_row["loaded_version"])
                if runtime_row["loaded_version"] is not None
                else None
            )
            runtime_digest = self._runtime_loaded_model_digest(
                connection, runtime_row
            )
            effective = normalized.artifact_digest
            if effective is None:
                if loaded_version == normalized.loaded_version:
                    effective = runtime_digest
            elif (
                loaded_version == normalized.loaded_version
                and runtime_digest is not None
                and runtime_digest != effective
            ):
                raise ResearchDawnCheckpointError(
                    "检查点模型产物摘要与当前已加载模型摘要不一致",
                    reason="artifact_digest_mismatch",
                )
            return str(runtime_row["model_id"]), loaded_version or "", effective

        model_id, _, effective_model_digest = self._execute_read(
            read_model_context
        )
        if self._artifact_authorizer is not None and effective_model_digest is None:
            raise ResearchDawnArtifactAuthorizationError(
                "注入授权器时检查点必须绑定模型产物摘要",
                reason="artifact_digest_required",
                team_id=team,
                version_id=normalized.loaded_version,
                artifact_digest=None,
            )
        verified_file = self._verify_checkpoint_file_identity(
            relative_path=normalized.relative_path,
            sha256=normalized.sha256,
            size_bytes=normalized.size_bytes,
        )
        self._authorize_artifact(
            team_id=team,
            model_id=model_id,
            version_id=normalized.loaded_version,
            artifact_digest=effective_model_digest,
            require_digest=True,
        )

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnCheckpointSnapshot:
            runtime_row, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="register_checkpoint",
                allow_consolidating=True,
            )
            if str(runtime_row["model_id"]) != model_id:
                raise ResearchDawnCheckpointError(
                    "runtime 模型身份在授权后发生变化",
                    reason="artifact_digest_mismatch",
                )
            self._recheck_verified_checkpoint_file(verified_file)
            registered_manifest = _manifest_from_json(
                runtime_row["compatibility_manifest_json"]
            )
            if registered_manifest is None:
                raise ResearchDawnSchemaError("runtime 缺少兼容清单")
            _assert_compatible(registered_manifest, compatibility)
            current_loaded_version = (
                str(runtime_row["loaded_version"])
                if runtime_row["loaded_version"] is not None
                else None
            )
            runtime_model_digest = self._runtime_loaded_model_digest(
                connection, runtime_row
            )
            if normalized.artifact_digest is not None:
                if (
                    current_loaded_version == normalized.loaded_version
                    and runtime_model_digest is not None
                    and runtime_model_digest != normalized.artifact_digest
                ):
                    raise ResearchDawnCheckpointError(
                        "检查点模型产物摘要与当前已加载模型摘要不一致",
                        reason="artifact_digest_mismatch",
                    )
                current_model_digest = normalized.artifact_digest
            elif current_loaded_version == normalized.loaded_version:
                current_model_digest = runtime_model_digest
            else:
                current_model_digest = None
            if current_model_digest != effective_model_digest:
                raise ResearchDawnCheckpointError(
                    "检查点模型产物摘要在授权期间发生变化",
                    reason="artifact_digest_mismatch",
                )
            is_consolidating = str(runtime_row["status"]) == "consolidating"
            sleep_decision_id: str | None = None
            sleep_row: sqlite3.Row | None = None
            grant_row: sqlite3.Row | None = None
            if is_consolidating:
                if runtime_row["active_sleep_decision_id"] is None:
                    raise ResearchDawnSchemaError(
                        "consolidating runtime 缺少 active_sleep_decision_id"
                    )
                sleep_decision_id = str(runtime_row["active_sleep_decision_id"])
                sleep_row = connection.execute(
                    "SELECT * FROM research_dawn_sleep_requests "
                    "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                    (team, runtime, sleep_decision_id),
                ).fetchone()
                if sleep_row is None or str(sleep_row["status"]) != "pending":
                    raise ResearchDawnSleepError(
                        "当前睡眠请求不存在或已结束",
                        reason="no_pending_sleep",
                        runtime_id=runtime,
                        decision_id=sleep_decision_id,
                    )
                if requested_grant_id is None:
                    raise ResearchDawnSleepError(
                        "睡眠候选登记必须提交生成时签发的 generation_grant",
                        reason="generation_grant_required",
                        runtime_id=runtime,
                        decision_id=sleep_decision_id,
                    )
                grant_row = connection.execute(
                    "SELECT * FROM research_dawn_checkpoint_grants "
                    "WHERE grant_id=?",
                    (requested_grant_id,),
                ).fetchone()
                if grant_row is None:
                    raise ResearchDawnSleepError(
                        "generation_grant 不存在或不可验证",
                        reason="checkpoint_generation_grant_invalid",
                        runtime_id=runtime,
                        decision_id=sleep_decision_id,
                    )
                if (
                    str(grant_row["team_id"]) != team
                    or str(grant_row["runtime_id"]) != runtime
                    or str(grant_row["decision_id"]) != sleep_decision_id
                    or str(grant_row["request_digest"])
                    != str(sleep_row["request_digest"])
                    or int(grant_row["source_revision"])
                    != int(sleep_row["source_revision"])
                    or str(grant_row["checkpoint_id"])
                    != normalized.checkpoint_id
                ):
                    raise ResearchDawnSleepError(
                        "generation_grant 与当前睡眠决议、请求摘要、来源修订或 checkpoint 不匹配",
                        reason="checkpoint_generation_bound_to_other_decision",
                        runtime_id=runtime,
                        decision_id=sleep_decision_id,
                    )
                if requested_grant is not None and (
                    requested_grant.team_id != team
                    or requested_grant.runtime_id != runtime
                    or requested_grant.decision_id != sleep_decision_id
                    or requested_grant.request_digest
                    != str(sleep_row["request_digest"])
                    or requested_grant.source_revision
                    != int(sleep_row["source_revision"])
                    or requested_grant.checkpoint_id != normalized.checkpoint_id
                ):
                    raise ResearchDawnSleepError(
                        "提交的 generation_grant 凭据内容与已持久化签发记录不一致",
                        reason="checkpoint_generation_grant_invalid",
                        runtime_id=runtime,
                        decision_id=sleep_decision_id,
                    )
            elif requested_grant_id is not None:
                raise ResearchDawnSleepError(
                    "awake runtime 登记检查点不能使用睡眠生成凭证",
                    reason="checkpoint_generation_grant_invalid",
                    runtime_id=runtime,
                )
            existing = connection.execute(
                "SELECT * FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (team, runtime, normalized.checkpoint_id),
            ).fetchone()
            if existing is not None:
                same_manifest = (
                    str(existing["manifest_digest"])
                    in {digest, digest_without_artifact}
                    and (
                        str(existing["artifact_digest"])
                        if existing["artifact_digest"] is not None
                        else None
                    )
                    == current_model_digest
                    and str(existing["sha256"]) == normalized.sha256
                    and int(existing["size_bytes"]) == normalized.size_bytes
                    and int(existing["runtime_generation"])
                    == normalized.runtime_generation
                    and int(existing["parameter_epoch"])
                    == normalized.parameter_epoch
                    and int(existing["session_revision"])
                    == normalized.session_revision
                    and str(existing["loaded_version"])
                    == normalized.loaded_version
                    and str(existing["relative_path"])
                    == normalized.relative_path
                    and str(existing["compatibility_manifest_json"])
                    == compatibility_json
                )
                if same_manifest:
                    if is_consolidating:
                        assert sleep_row is not None and sleep_decision_id is not None
                        if (
                            int(existing["runtime_generation"])
                            <= int(runtime_row["runtime_generation"])
                            or int(existing["parameter_epoch"])
                            <= int(runtime_row["parameter_epoch"])
                            or int(existing["session_revision"])
                            < int(sleep_row["source_revision"])
                        ):
                            raise ResearchDawnSleepError(
                                "睡眠期间不能重放旧 generation/epoch/session_revision 的检查点登记",
                                reason="stale_checkpoint_for_sleep",
                                runtime_id=runtime,
                                decision_id=sleep_decision_id,
                            )
                        binding = connection.execute(
                            "SELECT * FROM research_dawn_checkpoint_sleep_bindings "
                            "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                            (team, runtime, normalized.checkpoint_id),
                        ).fetchone()
                        if (
                            binding is None
                            or grant_row is None
                            or str(binding["grant_id"]) != str(grant_row["grant_id"])
                            or str(binding["decision_id"]) != sleep_decision_id
                            or str(binding["request_digest"])
                            != str(sleep_row["request_digest"])
                            or int(binding["source_revision"])
                            != int(sleep_row["source_revision"])
                            or str(binding["manifest_digest"])
                            != str(existing["manifest_digest"])
                        ):
                            raise ResearchDawnSleepError(
                                "该检查点已绑定到其他睡眠决议或不是当前决策候选",
                                reason="checkpoint_bound_to_other_decision",
                                runtime_id=runtime,
                                decision_id=sleep_decision_id,
                            )
                        connection.execute(
                            "INSERT OR IGNORE INTO research_dawn_recovery_references ("
                            "team_id, runtime_id, decision_id, checkpoint_id, "
                            "created_at"
                            ") VALUES (?, ?, ?, ?, ?)",
                            (
                                team,
                                runtime,
                                sleep_decision_id,
                                normalized.checkpoint_id,
                                now_iso,
                            ),
                        )
                    return self._checkpoint_snapshot(connection, existing)
                if str(existing["sha256"]) != normalized.sha256:
                    raise ResearchDawnCheckpointConflictError(
                        "同一 checkpoint 身份已被不同 SHA-256 占用",
                        reason="identity_hash_conflict",
                    )
                raise ResearchDawnCheckpointConflictError(
                    "同一 checkpoint 身份已被不同清单占用",
                    reason="manifest_conflict",
                )
            if is_consolidating:
                assert sleep_row is not None and sleep_decision_id is not None
                if (
                    normalized.runtime_generation
                    <= int(runtime_row["runtime_generation"])
                    or normalized.parameter_epoch
                    <= int(runtime_row["parameter_epoch"])
                    or normalized.session_revision
                    < int(sleep_row["source_revision"])
                ):
                    raise ResearchDawnSleepError(
                        "睡眠期间只接受新 generation、新 parameter_epoch 且 session_revision 不早于 source_revision 的检查点",
                        reason="stale_checkpoint_for_sleep",
                        runtime_id=runtime,
                        decision_id=sleep_decision_id,
                    )
            else:
                if runtime_row["loaded_version"] is None:
                    raise ResearchDawnConflictError(
                        "awake runtime 尚未加载任何模型版本",
                        reason="not_loaded",
                    )
                if (
                    normalized.loaded_version
                    != str(runtime_row["loaded_version"])
                    or normalized.runtime_generation
                    != int(runtime_row["runtime_generation"])
                    or normalized.parameter_epoch
                    != int(runtime_row["parameter_epoch"])
                ):
                    raise ResearchDawnConflictError(
                        "检查点 generation/epoch/version 与当前 loaded 状态不一致",
                        reason="checkpoint_state_mismatch",
                    )
            ownership_conflict = connection.execute(
                "SELECT team_id, runtime_id, checkpoint_id "
                "FROM research_dawn_checkpoint_files WHERE path_key=? "
                "OR (file_inode<>0 AND file_device=? AND file_inode=?)",
                (
                    verified_file.path_key,
                    verified_file.device,
                    verified_file.inode,
                ),
            ).fetchone()
            if ownership_conflict is not None:
                raise ResearchDawnCheckpointConflictError(
                    "同一物理检查点文件已被其他清单注册",
                    reason="file_ownership_conflict",
                )
            registration_generation = self._next_sequence(
                connection, "checkpoint_registration"
            )
            registration_token = _new_id("chkreg")
            connection.execute(
                "INSERT INTO research_dawn_checkpoints ("
                "team_id, runtime_id, checkpoint_id, relative_path, sha256, "
                "size_bytes, runtime_generation, parameter_epoch, "
                "session_revision, loaded_version, compatibility_manifest_json, "
                "manifest_digest, created_at, created_at_ms, registered_by, "
                "holder_id, lease_id, fencing_epoch, registration_token, "
                "registration_generation, artifact_digest"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    team,
                    runtime,
                    normalized.checkpoint_id,
                    normalized.relative_path,
                    normalized.sha256,
                    normalized.size_bytes,
                    normalized.runtime_generation,
                    normalized.parameter_epoch,
                    normalized.session_revision,
                    normalized.loaded_version,
                    compatibility_json,
                    digest,
                    now_iso,
                    now_ms,
                    holder,
                    holder,
                    lease_row["lease_id"],
                    epoch,
                    registration_token,
                    registration_generation,
                    current_model_digest,
                ),
            )
            connection.execute(
                "INSERT INTO research_dawn_checkpoint_files ("
                "path_key, file_device, file_inode, team_id, runtime_id, "
                "checkpoint_id, relative_path, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    verified_file.path_key,
                    verified_file.device,
                    verified_file.inode,
                    team,
                    runtime,
                    normalized.checkpoint_id,
                    normalized.relative_path,
                    now_iso,
                ),
            )
            if is_consolidating:
                assert sleep_row is not None and sleep_decision_id is not None
                assert grant_row is not None
                connection.execute(
                    "INSERT INTO research_dawn_checkpoint_sleep_bindings ("
                    "team_id, runtime_id, checkpoint_id, decision_id, "
                    "request_digest, source_revision, manifest_digest, created_at, "
                    "grant_id"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        team,
                        runtime,
                        normalized.checkpoint_id,
                        sleep_decision_id,
                        str(sleep_row["request_digest"]),
                        int(sleep_row["source_revision"]),
                        digest,
                        now_iso,
                        str(grant_row["grant_id"]),
                    ),
                )
                connection.execute(
                    "INSERT INTO research_dawn_recovery_references ("
                    "team_id, runtime_id, decision_id, checkpoint_id, created_at"
                    ") VALUES (?, ?, ?, ?, ?)",
                    (
                        team,
                        runtime,
                        sleep_decision_id,
                        normalized.checkpoint_id,
                        now_iso,
                    ),
                )
            new_revision = int(runtime_row["revision"]) + 1
            connection.execute(
                "UPDATE research_dawn_runtimes SET revision=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=?",
                (new_revision, now_iso, team, runtime),
            )
            self._append_history(
                connection,
                team_id=team,
                runtime_id=runtime,
                revision=new_revision,
                event_type="checkpoint_registered",
                status=str(runtime_row["status"]),
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={
                    "checkpointId": normalized.checkpoint_id,
                    "sha256": normalized.sha256,
                    "sizeBytes": normalized.size_bytes,
                    "runtimeGeneration": normalized.runtime_generation,
                    "parameterEpoch": normalized.parameter_epoch,
                    "sessionRevision": normalized.session_revision,
                    "artifactDigest": current_model_digest,
                },
                occurred_at=now_iso,
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="register_checkpoint",
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={
                    "checkpointId": normalized.checkpoint_id,
                    "sha256": normalized.sha256,
                    "manifestDigest": digest,
                    "registrationToken": registration_token,
                    "registrationGeneration": registration_generation,
                    "artifactDigest": current_model_digest,
                    "generationGrantId": (
                        str(grant_row["grant_id"])
                        if grant_row is not None
                        else None
                    ),
                },
                occurred_at=now_iso,
            )
            row = connection.execute(
                "SELECT * FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (team, runtime, normalized.checkpoint_id),
            ).fetchone()
            return self._checkpoint_snapshot(connection, row)

        def final_authorize(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> None:
            del connection, now_ms, now_iso
            self._authorize_artifact(
                team_id=team,
                model_id=model_id,
                version_id=normalized.loaded_version,
                artifact_digest=effective_model_digest,
                require_digest=True,
            )

        with self._artifact_authorization_guard(
            team_id=team,
            model_id=model_id,
            version_id=normalized.loaded_version,
            artifact_digest=effective_model_digest,
        ):
            return self._execute_write(mutate, before_commit=final_authorize)

    def get_checkpoint(
        self, *, team_id: str, runtime_id: str, checkpoint_id: str
    ) -> DawnCheckpointSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        checkpoint = _clean_identifier(checkpoint_id, "checkpoint_id")

        def read(connection: sqlite3.Connection) -> DawnCheckpointSnapshot:
            row = self._load_checkpoint(
                connection,
                team_id=team,
                runtime_id=runtime,
                checkpoint_id=checkpoint,
            )
            return self._checkpoint_snapshot(connection, row)

        return self._execute_read(read)

    def list_checkpoints(
        self, *, team_id: str, runtime_id: str | None = None
    ) -> tuple[DawnCheckpointSnapshot, ...]:
        team = _clean_identifier(team_id, "team_id")
        runtime = (
            _clean_identifier(runtime_id, "runtime_id")
            if runtime_id is not None
            else None
        )

        def read(connection: sqlite3.Connection) -> tuple[DawnCheckpointSnapshot, ...]:
            if runtime is not None:
                self._load_runtime(connection, team_id=team, runtime_id=runtime)
                query = (
                    "SELECT * FROM research_dawn_checkpoints "
                    "WHERE team_id=? AND runtime_id=? "
                    "ORDER BY created_at_ms, rowid"
                )
                params: tuple[Any, ...] = (team, runtime)
            else:
                query = (
                    "SELECT * FROM research_dawn_checkpoints WHERE team_id=? "
                    "ORDER BY runtime_id, created_at_ms, rowid"
                )
                params = (team,)
            rows = connection.execute(query, params).fetchall()
            return tuple(
                self._checkpoint_snapshot(connection, row) for row in rows
            )

        return self._execute_read(read)

    def pin_checkpoint(
        self,
        *,
        team_id: str,
        runtime_id: str,
        checkpoint_id: str,
        actor_id: str = "system",
        reason: str | None = None,
    ) -> DawnCheckpointSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        checkpoint = _clean_identifier(checkpoint_id, "checkpoint_id")
        actor = _clean_identifier(actor_id, "actor_id", max_length=256)
        normalized_reason = _clean_optional_text(reason, "reason")

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnCheckpointSnapshot:
            runtime_row = self._load_runtime(
                connection, team_id=team, runtime_id=runtime
            )
            checkpoint_row = self._load_checkpoint(
                connection,
                team_id=team,
                runtime_id=runtime,
                checkpoint_id=checkpoint,
            )
            existing = connection.execute(
                "SELECT 1 FROM research_dawn_checkpoint_pins "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (team, runtime, checkpoint),
            ).fetchone()
            if existing is None:
                connection.execute(
                    "INSERT INTO research_dawn_checkpoint_pins ("
                    "team_id, runtime_id, checkpoint_id, pinned_by, pinned_at, reason"
                    ") VALUES (?, ?, ?, ?, ?, ?)",
                    (team, runtime, checkpoint, actor, now_iso, normalized_reason),
                )
                new_revision = int(runtime_row["revision"]) + 1
                connection.execute(
                    "UPDATE research_dawn_runtimes SET revision=?, updated_at=? "
                    "WHERE team_id=? AND runtime_id=?",
                    (new_revision, now_iso, team, runtime),
                )
                self._append_history(
                    connection,
                    team_id=team,
                    runtime_id=runtime,
                    revision=new_revision,
                    event_type="checkpoint_pinned",
                    status=str(runtime_row["status"]),
                    actor_id=actor,
                    details={"checkpointId": checkpoint},
                    occurred_at=now_iso,
                )
                self._append_audit(
                    connection,
                    team_id=team,
                    runtime_id=runtime,
                    command="pin_checkpoint",
                    actor_id=actor,
                    details={
                        "checkpointId": checkpoint,
                        "reason": normalized_reason,
                    },
                    occurred_at=now_iso,
                )
            return self._checkpoint_snapshot(connection, checkpoint_row)

        return self._execute_write(mutate)

    def unpin_checkpoint(
        self,
        *,
        team_id: str,
        runtime_id: str,
        checkpoint_id: str,
        actor_id: str = "system",
    ) -> DawnCheckpointSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        checkpoint = _clean_identifier(checkpoint_id, "checkpoint_id")
        actor = _clean_identifier(actor_id, "actor_id", max_length=256)

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnCheckpointSnapshot:
            runtime_row = self._load_runtime(
                connection, team_id=team, runtime_id=runtime
            )
            checkpoint_row = self._load_checkpoint(
                connection,
                team_id=team,
                runtime_id=runtime,
                checkpoint_id=checkpoint,
            )
            cursor = connection.execute(
                "DELETE FROM research_dawn_checkpoint_pins "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (team, runtime, checkpoint),
            )
            if cursor.rowcount > 0:
                new_revision = int(runtime_row["revision"]) + 1
                connection.execute(
                    "UPDATE research_dawn_runtimes SET revision=?, updated_at=? "
                    "WHERE team_id=? AND runtime_id=?",
                    (new_revision, now_iso, team, runtime),
                )
                self._append_history(
                    connection,
                    team_id=team,
                    runtime_id=runtime,
                    revision=new_revision,
                    event_type="checkpoint_unpinned",
                    status=str(runtime_row["status"]),
                    actor_id=actor,
                    details={"checkpointId": checkpoint},
                    occurred_at=now_iso,
                )
                self._append_audit(
                    connection,
                    team_id=team,
                    runtime_id=runtime,
                    command="unpin_checkpoint",
                    actor_id=actor,
                    details={"checkpointId": checkpoint},
                    occurred_at=now_iso,
                )
            return self._checkpoint_snapshot(connection, checkpoint_row)

        return self._execute_write(mutate)

    @staticmethod
    def _select_gc_snapshot(
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_filter: str | None,
        keep_latest: int,
        min_age_ms: int,
        now_ms: int,
    ) -> tuple[
        tuple[DawnKeptCheckpoint, ...],
        list[dict[str, Any]],
        dict[str, int],
    ]:
        if runtime_filter is not None:
            runtime_row = connection.execute(
                "SELECT * FROM research_dawn_runtimes "
                "WHERE team_id=? AND runtime_id=?",
                (team_id, runtime_filter),
            ).fetchone()
            if runtime_row is None:
                raise ResearchDawnNotFoundError("runtime 不存在或不属于当前团队")
            runtime_rows = [runtime_row]
            checkpoint_rows = connection.execute(
                "SELECT rowid AS registration_order, * "
                "FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? "
                "ORDER BY created_at_ms, rowid",
                (team_id, runtime_filter),
            ).fetchall()
        else:
            runtime_rows = connection.execute(
                "SELECT * FROM research_dawn_runtimes WHERE team_id=? "
                "ORDER BY runtime_id",
                (team_id,),
            ).fetchall()
            checkpoint_rows = connection.execute(
                "SELECT rowid AS registration_order, * "
                "FROM research_dawn_checkpoints WHERE team_id=? "
                "ORDER BY runtime_id, created_at_ms, rowid",
                (team_id,),
            ).fetchall()
        runtimes = {str(row["runtime_id"]): row for row in runtime_rows}
        if not runtimes:
            return (), [], {}
        by_runtime: dict[str, list[sqlite3.Row]] = {}
        for row in checkpoint_rows:
            by_runtime.setdefault(str(row["runtime_id"]), []).append(row)
        kept_items: list[DawnKeptCheckpoint] = []
        candidates: list[dict[str, Any]] = []
        kept_by_runtime: dict[str, int] = {}
        for runtime_id_key, rows in by_runtime.items():
            runtime_row = runtimes[runtime_id_key]
            pins = {
                str(row["checkpoint_id"])
                for row in connection.execute(
                    "SELECT checkpoint_id FROM research_dawn_checkpoint_pins "
                    "WHERE team_id=? AND runtime_id=?",
                    (team_id, runtime_id_key),
                ).fetchall()
            }
            recovery_refs = {
                str(row["checkpoint_id"])
                for row in connection.execute(
                    "SELECT checkpoint_id FROM research_dawn_recovery_references "
                    "WHERE team_id=? AND runtime_id=?",
                    (team_id, runtime_id_key),
                ).fetchall()
            }
            recovery_targets: set[str] = set()
            if str(runtime_row["status"]) == "consolidating":
                recovery_targets = {
                    str(row["checkpoint_id"])
                    for row in connection.execute(
                        "SELECT checkpoint_id FROM research_dawn_sleep_recovery_targets "
                        "WHERE team_id=? AND runtime_id=?",
                        (team_id, runtime_id_key),
                    ).fetchall()
                }
            keep_ids = {str(row["checkpoint_id"]) for row in rows[-keep_latest:]}
            latest_id = str(rows[-1]["checkpoint_id"])
            effective_versions = {str(runtime_row["desired_active_version"])}
            if runtime_row["loaded_version"] is not None:
                effective_versions.add(str(runtime_row["loaded_version"]))
            current_checkpoint = (
                str(runtime_row["current_checkpoint_id"])
                if runtime_row["current_checkpoint_id"] is not None
                else None
            )
            for row in rows:
                checkpoint_id = str(row["checkpoint_id"])
                reasons: list[str] = []
                if checkpoint_id == current_checkpoint:
                    reasons.append("current")
                if checkpoint_id == latest_id:
                    reasons.append("latest")
                elif checkpoint_id in keep_ids:
                    reasons.append("keep_latest")
                if checkpoint_id in pins:
                    reasons.append("pinned")
                if str(row["loaded_version"]) in effective_versions:
                    reasons.append("effective_version")
                if checkpoint_id in recovery_refs:
                    reasons.append("incomplete_recovery")
                if checkpoint_id in recovery_targets:
                    reasons.append("recovery_target")
                age_ms = now_ms - int(row["created_at_ms"])
                if age_ms < min_age_ms:
                    reasons.append("too_recent")
                if reasons:
                    kept_items.append(
                        DawnKeptCheckpoint(
                            checkpoint_id=checkpoint_id,
                            reasons=tuple(reasons),
                        )
                    )
                    kept_by_runtime[runtime_id_key] = (
                        kept_by_runtime.get(runtime_id_key, 0) + 1
                    )
                else:
                    candidates.append(dict(row))
        return tuple(kept_items), candidates, kept_by_runtime

    @staticmethod
    def _record_orphan_failure(
        connection: sqlite3.Connection, orphan_id: str, message: str
    ) -> None:
        connection.execute(
            "UPDATE research_dawn_checkpoint_gc_orphans SET "
            "attempts=attempts+1, last_error=? WHERE orphan_id=?",
            (message[:500], orphan_id),
        )

    def _drain_gc_orphans(
        self, connection: sqlite3.Connection, *, team_id: str
    ) -> tuple[str, ...]:
        """尽力删除已提交删除意图的孤儿文件；失败保留队列供重试与报告。"""

        orphaned: list[str] = []
        orphan_ids = [
            str(row["orphan_id"])
            for row in connection.execute(
                "SELECT orphan_id FROM research_dawn_checkpoint_gc_orphans "
                "WHERE team_id=? ORDER BY created_at, orphan_id",
                (team_id,),
            ).fetchall()
        ]
        for orphan_id in orphan_ids:
            # 与 register_checkpoint 的文件所有权登记用同一写锁串行化，
            # 避免检查无主后、unlink 前被另一团队重新登记同一物理文件。
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM research_dawn_checkpoint_gc_orphans "
                    "WHERE orphan_id=? AND team_id=?",
                    (orphan_id, team_id),
                ).fetchone()
                if row is None:
                    connection.execute("COMMIT")
                    continue
                owner = connection.execute(
                    "SELECT 1 FROM research_dawn_checkpoint_files "
                    "WHERE path_key=? "
                    "OR (file_inode<>0 AND file_device=? AND file_inode=?)",
                    (
                        str(row["path_key"]),
                        int(row["file_device"]),
                        int(row["file_inode"]),
                    ),
                ).fetchone()
                if owner is not None:
                    connection.execute(
                        "DELETE FROM research_dawn_checkpoint_gc_orphans "
                        "WHERE orphan_id=?",
                        (orphan_id,),
                    )
                    connection.execute("COMMIT")
                    continue
                relative = str(row["relative_path"])
                fallback_path = str(
                    self.checkpoint_root.joinpath(*relative.split("/"))
                )
                try:
                    path = self._resolve_checkpoint_file(relative)
                    resolved = path.resolve(strict=True)
                    info = path.lstat()
                except ResearchDawnCheckpointError as error:
                    if error.reason == "path_missing":
                        connection.execute(
                            "DELETE FROM research_dawn_checkpoint_gc_orphans "
                            "WHERE orphan_id=?",
                            (orphan_id,),
                        )
                    else:
                        self._record_orphan_failure(
                            connection, orphan_id, str(error)
                        )
                        orphaned.append(fallback_path)
                    connection.execute("COMMIT")
                    continue
                except OSError as error:
                    self._record_orphan_failure(connection, orphan_id, str(error))
                    orphaned.append(fallback_path)
                    connection.execute("COMMIT")
                    continue
                if (
                    stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0)
                    & _WINDOWS_REPARSE_POINT_ATTRIBUTE
                    or not stat.S_ISREG(info.st_mode)
                    or self._path_key_for_path(resolved) != str(row["path_key"])
                    or _sqlite_int64(info.st_dev) != int(row["file_device"])
                    or _sqlite_int64(info.st_ino) != int(row["file_inode"])
                    or int(info.st_size) != int(row["size_bytes"])
                    or int(info.st_mtime_ns) != int(row["mtime_ns"])
                ):
                    connection.execute(
                        "DELETE FROM research_dawn_checkpoint_gc_orphans "
                        "WHERE orphan_id=?",
                        (orphan_id,),
                    )
                else:
                    try:
                        os.unlink(path)
                    except FileNotFoundError:
                        connection.execute(
                            "DELETE FROM research_dawn_checkpoint_gc_orphans "
                            "WHERE orphan_id=?",
                            (orphan_id,),
                        )
                    except OSError as error:
                        self._record_orphan_failure(
                            connection, orphan_id, str(error)
                        )
                        orphaned.append(str(path))
                    else:
                        connection.execute(
                            "DELETE FROM research_dawn_checkpoint_gc_orphans "
                            "WHERE orphan_id=?",
                            (orphan_id,),
                        )
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        return tuple(orphaned)

    def collect_checkpoint_garbage(
        self,
        *,
        team_id: str,
        runtime_id: str | None = None,
        policy: DawnCheckpointRetentionPolicy | None = None,
        actor_id: str = "system",
    ) -> DawnCheckpointGcResult:
        team = _clean_identifier(team_id, "team_id")
        runtime_filter = (
            _clean_identifier(runtime_id, "runtime_id")
            if runtime_id is not None
            else None
        )
        actor = _clean_identifier(actor_id, "actor_id", max_length=256)
        retention = policy or DawnCheckpointRetentionPolicy()
        if not isinstance(retention, DawnCheckpointRetentionPolicy):
            raise ResearchDawnValidationError(
                "policy 必须是 DawnCheckpointRetentionPolicy"
            )
        keep_latest = _clean_positive_int(retention.keep_latest, "policy.keep_latest")
        min_age_ms = _clean_non_negative_int(retention.min_age_ms, "policy.min_age_ms")

        initial_now_ms, _ = self._now_parts()
        kept_items, candidates, _ = self._execute_read(
            lambda connection: self._select_gc_snapshot(
                connection,
                team_id=team,
                runtime_filter=runtime_filter,
                keep_latest=keep_latest,
                min_age_ms=min_age_ms,
                now_ms=initial_now_ms,
            )
        )
        verified: dict[tuple[str, str, str], _VerifiedGcCheckpoint] = {}
        for candidate in candidates:
            checkpoint_key = (
                str(candidate["team_id"]),
                str(candidate["runtime_id"]),
                str(candidate["checkpoint_id"]),
            )
            try:
                verified[checkpoint_key] = _VerifiedGcCheckpoint(
                    checkpoint_key=checkpoint_key,
                    registration_token=str(candidate["registration_token"]),
                    registration_generation=int(candidate["registration_generation"]),
                    manifest_digest=str(candidate["manifest_digest"]),
                    file=self._verify_checkpoint_file_identity(
                        relative_path=str(candidate["relative_path"]),
                        sha256=str(candidate["sha256"]),
                        size_bytes=int(candidate["size_bytes"]),
                    ),
                )
            except ResearchDawnCheckpointError as error:
                raise ResearchDawnRetentionError(
                    f"GC 候选 {candidate['checkpoint_id']} 复核失败: {error}",
                    reason="candidate_verification_failed",
                ) from error

        connection = self._connect()
        deleted_ids: list[str] = []
        orphaned: list[str] = []
        try:
            self._assert_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                now_ms, now_iso = self._now_parts()
                kept_items, current_candidates, kept_by_runtime = (
                    self._select_gc_snapshot(
                        connection,
                        team_id=team,
                        runtime_filter=runtime_filter,
                        keep_latest=keep_latest,
                        min_age_ms=min_age_ms,
                        now_ms=now_ms,
                    )
                )
                verified_keys: list[tuple[str, str, str]] = []
                for candidate in current_candidates:
                    checkpoint_key = (
                        str(candidate["team_id"]),
                        str(candidate["runtime_id"]),
                        str(candidate["checkpoint_id"]),
                    )
                    token = verified.get(checkpoint_key)
                    if token is None:
                        raise ResearchDawnRetentionError(
                            "GC 候选集合在验证后发生变化，请重试",
                            reason="candidate_set_changed",
                        )
                    if (
                        candidate["registration_token"] is None
                        or str(candidate["registration_token"])
                        != token.registration_token
                        or int(candidate["registration_generation"])
                        != token.registration_generation
                        or str(candidate["manifest_digest"]) != token.manifest_digest
                    ):
                        raise ResearchDawnRetentionError(
                            "GC 候选已被新的登记身份替换，拒绝使用旧验证结果",
                            reason="candidate_set_changed",
                        )
                    try:
                        self._recheck_verified_checkpoint_file(token.file)
                    except ResearchDawnCheckpointError as error:
                        raise ResearchDawnRetentionError(
                            f"GC 候选 {candidate['checkpoint_id']} 复核失败: {error}",
                            reason="candidate_verification_failed",
                        ) from error
                    verified_keys.append(checkpoint_key)
                if current_candidates:
                    deleted_by_runtime: dict[str, list[str]] = {}
                    for candidate in current_candidates:
                        checkpoint_key = (
                            str(candidate["team_id"]),
                            str(candidate["runtime_id"]),
                            str(candidate["checkpoint_id"]),
                        )
                        token = verified[checkpoint_key]
                        cursor = connection.execute(
                            "DELETE FROM research_dawn_checkpoints "
                            "WHERE team_id=? AND runtime_id=? AND checkpoint_id=? "
                            "AND registration_token=? AND registration_generation=? "
                            "AND manifest_digest=?",
                            (
                                candidate["team_id"],
                                candidate["runtime_id"],
                                candidate["checkpoint_id"],
                                token.registration_token,
                                token.registration_generation,
                                token.manifest_digest,
                            ),
                        )
                        if cursor.rowcount != 1:
                            raise ResearchDawnRetentionError(
                                "GC 删除检查点清单时未命中唯一记录",
                                reason="delete_conflict",
                            )
                        connection.execute(
                            "INSERT INTO research_dawn_checkpoint_gc_orphans ("
                            "orphan_id, team_id, runtime_id, checkpoint_id, "
                            "relative_path, path_key, sha256, size_bytes, "
                            "mtime_ns, file_device, file_inode, created_at, "
                            "registration_token, registration_generation"
                            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                _new_id("orphan"),
                                candidate["team_id"],
                                candidate["runtime_id"],
                                candidate["checkpoint_id"],
                                candidate["relative_path"],
                                token.file.path_key,
                                token.file.sha256,
                                token.file.size_bytes,
                                token.file.mtime_ns,
                                token.file.device,
                                token.file.inode,
                                now_iso,
                                token.registration_token,
                                token.registration_generation,
                            ),
                        )
                        deleted_ids.append(str(candidate["checkpoint_id"]))
                        deleted_by_runtime.setdefault(
                            str(candidate["runtime_id"]), []
                        ).append(str(candidate["checkpoint_id"]))
                    for runtime_id_key in sorted(deleted_by_runtime):
                        runtime_row = self._load_runtime(
                            connection, team_id=team, runtime_id=runtime_id_key
                        )
                        new_revision = int(runtime_row["revision"]) + 1
                        connection.execute(
                            "UPDATE research_dawn_runtimes SET revision=?, "
                            "updated_at=? WHERE team_id=? AND runtime_id=?",
                            (new_revision, now_iso, team, runtime_id_key),
                        )
                        runtime_deleted = deleted_by_runtime[runtime_id_key]
                        self._append_history(
                            connection,
                            team_id=team,
                            runtime_id=runtime_id_key,
                            revision=new_revision,
                            event_type="checkpoint_gc",
                            status=str(runtime_row["status"]),
                            actor_id=actor,
                            details={
                                "deletedCheckpointIds": runtime_deleted,
                                "keptCount": kept_by_runtime.get(runtime_id_key, 0),
                            },
                            occurred_at=now_iso,
                        )
                        self._append_audit(
                            connection,
                            team_id=team,
                            runtime_id=runtime_id_key,
                            command="collect_checkpoint_garbage",
                            actor_id=actor,
                            details={
                                "deletedCheckpointIds": runtime_deleted,
                                "policy": {
                                    "keepLatest": keep_latest,
                                    "minAgeMs": min_age_ms,
                                },
                            },
                            occurred_at=now_iso,
                        )
                connection.execute("COMMIT")
            except BaseException as error:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                if isinstance(error, ResearchDawnRuntimeError):
                    raise
                raise ResearchDawnRetentionError(
                    f"GC 事务失败: {error}", reason="gc_failed"
                ) from error
            orphaned = list(self._drain_gc_orphans(connection, team_id=team))
        finally:
            connection.close()
        return DawnCheckpointGcResult(
            deleted_checkpoint_ids=tuple(deleted_ids),
            kept=kept_items,
            orphaned_files=tuple(orphaned),
        )

    # ------------------------------------------------------------------
    # 睡眠边界与决议
    # ------------------------------------------------------------------

    def request_sleep(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        decision_id: str,
        base_parameter_epoch: int,
        source_revision: int,
        evidence: Any,
        requested_by: str | None = None,
    ) -> DawnSleepRequestSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        decision = _clean_identifier(decision_id, "decision_id", max_length=256)
        base_epoch = _clean_non_negative_int(
            base_parameter_epoch, "base_parameter_epoch"
        )
        revision_value = _clean_non_negative_int(
            source_revision, "source_revision"
        )
        normalized_evidence = _normalize_semantic_json(evidence, "evidence")
        requester = (
            _clean_identifier(requested_by, "requested_by", max_length=256)
            if requested_by is not None
            else holder
        )
        request_digest = _sha256_text(
            _canonical_json(
                {
                    "teamId": team,
                    "runtimeId": runtime,
                    "decisionId": decision,
                    "baseParameterEpoch": base_epoch,
                    "sourceRevision": revision_value,
                    "evidence": normalized_evidence,
                    "requestedBy": requester,
                }
            )
        )
        evidence_json = _canonical_json(normalized_evidence)

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnSleepRequestSnapshot:
            runtime_row, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="request_sleep",
                allow_consolidating=True,
            )
            existing = connection.execute(
                "SELECT * FROM research_dawn_sleep_requests "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (team, runtime, decision),
            ).fetchone()
            if existing is not None:
                if str(existing["request_digest"]) == request_digest:
                    return self._sleep_snapshot(connection, existing)
                raise ResearchDawnIdempotencyConflictError(
                    "同一睡眠 decision_id 被用于不同请求",
                    team_id=team,
                    runtime_id=runtime,
                    idempotency_key=decision,
                )
            if str(runtime_row["status"]) != "awake":
                raise ResearchDawnSleepError(
                    "runtime 已在 consolidating，不能发起新的睡眠请求",
                    reason="already_consolidating",
                    runtime_id=runtime,
                    decision_id=(
                        str(runtime_row["active_sleep_decision_id"])
                        if runtime_row["active_sleep_decision_id"] is not None
                        else None
                    ),
                )
            current_parameter_epoch = int(runtime_row["parameter_epoch"])
            if base_epoch != current_parameter_epoch:
                raise ResearchDawnSleepError(
                    f"base_parameter_epoch 必须等于当前 {current_parameter_epoch}",
                    reason="base_epoch_mismatch",
                    runtime_id=runtime,
                    decision_id=decision,
                )
            connection.execute(
                "INSERT INTO research_dawn_sleep_requests ("
                "team_id, runtime_id, decision_id, base_parameter_epoch, "
                "source_revision, evidence_json, request_digest, status, "
                "requested_by, request_holder_id, request_lease_id, "
                "request_fencing_epoch, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)",
                (
                    team,
                    runtime,
                    decision,
                    base_epoch,
                    revision_value,
                    evidence_json,
                    request_digest,
                    requester,
                    holder,
                    lease_row["lease_id"],
                    epoch,
                    now_iso,
                ),
            )
            recovery_checkpoint = self._find_loaded_recovery_checkpoint(
                connection, runtime_row
            )
            if recovery_checkpoint is not None:
                recovery_row, recovery_model_digest = recovery_checkpoint
                connection.execute(
                    "INSERT INTO research_dawn_sleep_recovery_targets ("
                    "team_id, runtime_id, decision_id, loaded_version, "
                    "runtime_generation, parameter_epoch, artifact_digest, "
                    "checkpoint_id, registration_token, registration_generation, "
                    "manifest_digest, checkpoint_sha256, size_bytes, "
                    "relative_path, created_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        team,
                        runtime,
                        decision,
                        str(runtime_row["loaded_version"]),
                        int(runtime_row["runtime_generation"]),
                        int(runtime_row["parameter_epoch"]),
                        recovery_model_digest,
                        str(recovery_row["checkpoint_id"]),
                        str(recovery_row["registration_token"]),
                        int(recovery_row["registration_generation"]),
                        str(recovery_row["manifest_digest"]),
                        str(recovery_row["sha256"]),
                        int(recovery_row["size_bytes"]),
                        str(recovery_row["relative_path"]),
                        now_iso,
                    ),
                )
            new_revision = int(runtime_row["revision"]) + 1
            connection.execute(
                "UPDATE research_dawn_runtimes SET status='consolidating', "
                "active_sleep_decision_id=?, revision=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=?",
                (decision, new_revision, now_iso, team, runtime),
            )
            self._append_history(
                connection,
                team_id=team,
                runtime_id=runtime,
                revision=new_revision,
                event_type="sleep_requested",
                status="consolidating",
                actor_id=requested_by or holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={
                    "decisionId": decision,
                    "baseParameterEpoch": base_epoch,
                    "sourceRevision": revision_value,
                },
                occurred_at=now_iso,
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="request_sleep",
                actor_id=requester,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={
                    "decisionId": decision,
                    "baseParameterEpoch": base_epoch,
                    "sourceRevision": revision_value,
                },
                occurred_at=now_iso,
            )
            row = connection.execute(
                "SELECT * FROM research_dawn_sleep_requests "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (team, runtime, decision),
            ).fetchone()
            return self._sleep_snapshot(connection, row)

        return self._execute_write(mutate)

    @staticmethod
    def _load_adoption_row(
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_id: str,
        decision_id: str,
    ) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT * FROM research_dawn_sleep_adoptions "
            "WHERE team_id=? AND runtime_id=? AND decision_id=?",
            (team_id, runtime_id, decision_id),
        ).fetchone()

    @staticmethod
    def _load_latest_attempt_row(
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_id: str,
        decision_id: str,
    ) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT * FROM research_dawn_sleep_adoption_attempts "
            "WHERE team_id=? AND runtime_id=? AND decision_id=? "
            "ORDER BY attempt_generation DESC LIMIT 1",
            (team_id, runtime_id, decision_id),
        ).fetchone()

    @staticmethod
    def _load_recovery_row(
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_id: str,
        decision_id: str,
    ) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT * FROM research_dawn_sleep_recovery_confirmations "
            "WHERE team_id=? AND runtime_id=? AND decision_id=?",
            (team_id, runtime_id, decision_id),
        ).fetchone()

    @staticmethod
    def _require_pending_sleep_row(
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_id: str,
        decision_id: str,
    ) -> tuple[sqlite3.Row, sqlite3.Row]:
        runtime_row = ResearchDawnRuntimeService._load_runtime(
            connection, team_id=team_id, runtime_id=runtime_id
        )
        if (
            str(runtime_row["status"]) != "consolidating"
            or runtime_row["active_sleep_decision_id"] is None
            or str(runtime_row["active_sleep_decision_id"]) != decision_id
        ):
            raise ResearchDawnSleepError(
                "当前没有与该 decision_id 匹配的未完成睡眠",
                reason="no_pending_sleep",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        sleep_row = connection.execute(
            "SELECT * FROM research_dawn_sleep_requests "
            "WHERE team_id=? AND runtime_id=? AND decision_id=?",
            (team_id, runtime_id, decision_id),
        ).fetchone()
        if sleep_row is None:
            raise ResearchDawnSleepError(
                "睡眠决议不存在",
                reason="decision_not_found",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        if str(sleep_row["status"]) != "pending":
            raise ResearchDawnSleepError(
                f"睡眠决议已结束: {sleep_row['status']}",
                reason="already_resolved",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        return runtime_row, sleep_row

    def _sleep_snapshot_for_decision(
        self,
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_id: str,
        decision_id: str,
    ) -> DawnSleepRequestSnapshot:
        sleep_row = connection.execute(
            "SELECT * FROM research_dawn_sleep_requests "
            "WHERE team_id=? AND runtime_id=? AND decision_id=?",
            (team_id, runtime_id, decision_id),
        ).fetchone()
        if sleep_row is None:
            raise ResearchDawnNotFoundError("睡眠决议不存在或不属于当前 runtime")
        adoption = self._load_adoption_row(
            connection,
            team_id=team_id,
            runtime_id=runtime_id,
            decision_id=decision_id,
        )
        return self._sleep_snapshot(connection, sleep_row, adoption)

    @staticmethod
    def _validate_adoption_target(
        connection: sqlite3.Connection,
        *,
        runtime_row: sqlite3.Row,
        sleep_row: sqlite3.Row,
        checkpoint_row: sqlite3.Row,
        decision_id: str,
        target_generation: int,
        target_epoch: int,
    ) -> str | None:
        if str(sleep_row["status"]) != "pending":
            raise ResearchDawnSleepError(
                f"睡眠决议已结束: {sleep_row['status']}",
                reason="already_resolved",
                runtime_id=str(runtime_row["runtime_id"]),
                decision_id=decision_id,
            )
        checkpoint_id = str(checkpoint_row["checkpoint_id"])
        binding = connection.execute(
            "SELECT * FROM research_dawn_checkpoint_sleep_bindings "
            "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
            (
                str(checkpoint_row["team_id"]),
                str(checkpoint_row["runtime_id"]),
                checkpoint_id,
            ),
        ).fetchone()
        if (
            binding is None
            or str(binding["decision_id"]) != decision_id
            or str(binding["request_digest"]) != str(sleep_row["request_digest"])
            or int(binding["source_revision"]) != int(sleep_row["source_revision"])
            or str(binding["manifest_digest"])
            != str(checkpoint_row["manifest_digest"])
        ):
            raise ResearchDawnSleepError(
                "检查点不属于当前睡眠决议的不可变候选绑定",
                reason="checkpoint_bound_to_other_decision",
                runtime_id=str(runtime_row["runtime_id"]),
                decision_id=decision_id,
            )
        grant_id = binding["grant_id"]
        if grant_id is None:
            raise ResearchDawnSleepError(
                "检查点缺少可验证的睡眠生成凭证，拒绝自动归属",
                reason="checkpoint_generation_grant_missing",
                runtime_id=str(runtime_row["runtime_id"]),
                decision_id=decision_id,
            )
        grant_row = connection.execute(
            "SELECT * FROM research_dawn_checkpoint_grants WHERE grant_id=?",
            (str(grant_id),),
        ).fetchone()
        if (
            grant_row is None
            or str(grant_row["team_id"]) != str(checkpoint_row["team_id"])
            or str(grant_row["runtime_id"]) != str(checkpoint_row["runtime_id"])
            or str(grant_row["decision_id"]) != decision_id
            or str(grant_row["request_digest"]) != str(sleep_row["request_digest"])
            or int(grant_row["source_revision"])
            != int(sleep_row["source_revision"])
            or str(grant_row["checkpoint_id"]) != checkpoint_id
        ):
            raise ResearchDawnSleepError(
                "检查点生成凭证与当前睡眠决议不可变来源不一致",
                reason="checkpoint_generation_grant_invalid",
                runtime_id=str(runtime_row["runtime_id"]),
                decision_id=decision_id,
            )
        if int(checkpoint_row["session_revision"]) < int(
            sleep_row["source_revision"]
        ):
            raise ResearchDawnSleepError(
                "检查点 session_revision 早于睡眠 source_revision",
                reason="stale_checkpoint_for_sleep",
                runtime_id=str(runtime_row["runtime_id"]),
                decision_id=decision_id,
            )
        if (
            target_generation <= int(runtime_row["runtime_generation"])
            or target_epoch <= int(runtime_row["parameter_epoch"])
        ):
            raise ResearchDawnSleepError(
                "adopted 的 generation 与 parameter_epoch 必须严格增长",
                reason="stale_parameter_epoch",
                runtime_id=str(runtime_row["runtime_id"]),
                decision_id=decision_id,
            )
        if (
            int(checkpoint_row["runtime_generation"]) != target_generation
            or int(checkpoint_row["parameter_epoch"]) != target_epoch
        ):
            raise ResearchDawnSleepError(
                "决议给出的 generation/parameter_epoch 与检查点不一致",
                reason="checkpoint_state_mismatch",
                runtime_id=str(runtime_row["runtime_id"]),
                decision_id=decision_id,
            )
        reference = connection.execute(
            "SELECT 1 FROM research_dawn_recovery_references "
            "WHERE team_id=? AND runtime_id=? AND decision_id=? "
            "AND checkpoint_id=?",
            (
                str(checkpoint_row["team_id"]),
                str(checkpoint_row["runtime_id"]),
                decision_id,
                checkpoint_id,
            ),
        ).fetchone()
        if reference is None:
            raise ResearchDawnSleepError(
                "checkpoint 未关联到当前未完成恢复",
                reason="checkpoint_not_associated",
                runtime_id=str(runtime_row["runtime_id"]),
                decision_id=decision_id,
            )
        checkpoint_manifest = _manifest_from_json(
            checkpoint_row["compatibility_manifest_json"]
        )
        registered_manifest = _manifest_from_json(
            runtime_row["compatibility_manifest_json"]
        )
        if checkpoint_manifest is None or registered_manifest is None:
            raise ResearchDawnSchemaError("runtime 或 checkpoint 缺少兼容清单")
        _assert_compatible(registered_manifest, checkpoint_manifest)
        checkpoint_model = (
            str(checkpoint_row["artifact_digest"])
            if checkpoint_row["artifact_digest"] is not None
            else None
        )
        runtime_model = ResearchDawnRuntimeService._runtime_loaded_model_digest(
            connection, runtime_row
        )
        if (
            runtime_row["loaded_version"] is not None
            and str(runtime_row["loaded_version"])
            == str(checkpoint_row["loaded_version"])
            and checkpoint_model is not None
            and runtime_model is not None
            and checkpoint_model != runtime_model
        ):
            raise ResearchDawnSleepError(
                "检查点模型产物摘要与当前已加载模型不一致",
                reason="artifact_digest_mismatch",
                runtime_id=str(runtime_row["runtime_id"]),
                decision_id=decision_id,
            )
        if checkpoint_model is not None:
            return checkpoint_model
        if (
            runtime_row["loaded_version"] is not None
            and str(runtime_row["loaded_version"])
            == str(checkpoint_row["loaded_version"])
        ):
            return runtime_model
        return None

    @staticmethod
    def _normalize_adoption_receipt(
        receipt: DawnSleepAdoptionReceipt | Mapping[str, Any],
    ) -> DawnSleepAdoptionReceipt:
        if isinstance(receipt, DawnSleepAdoptionReceipt):
            raw: Mapping[str, Any] = {
                "receipt_id": receipt.receipt_id,
                "attempt_id": receipt.attempt_id,
                "decision_id": receipt.decision_id,
                "checkpoint_id": receipt.checkpoint_id,
                "runtime_generation": receipt.runtime_generation,
                "parameter_epoch": receipt.parameter_epoch,
                "loaded_version": receipt.loaded_version,
                "checkpoint_sha256": receipt.checkpoint_sha256,
                "artifact_digest": receipt.artifact_digest,
            }
        elif isinstance(receipt, Mapping):
            raw = receipt
        else:
            raise ResearchDawnValidationError(
                "receipt 必须是 DawnSleepAdoptionReceipt 或对象"
            )
        required = {
            "receipt_id",
            "attempt_id",
            "decision_id",
            "checkpoint_id",
            "runtime_generation",
            "parameter_epoch",
            "loaded_version",
            "checkpoint_sha256",
        }
        missing = sorted(required - set(raw))
        if missing:
            raise ResearchDawnValidationError(f"receipt 缺少字段: {missing}")
        optional = {"artifact_digest"}
        unknown = sorted(set(raw) - required - optional)
        if unknown:
            raise ResearchDawnValidationError(f"receipt 含未知字段: {unknown}")
        return DawnSleepAdoptionReceipt(
            receipt_id=_clean_identifier(
                raw["receipt_id"], "receipt.receipt_id", max_length=256
            ),
            attempt_id=_clean_identifier(
                raw["attempt_id"], "receipt.attempt_id", max_length=256
            ),
            decision_id=_clean_identifier(
                raw["decision_id"], "receipt.decision_id", max_length=256
            ),
            checkpoint_id=_clean_identifier(
                raw["checkpoint_id"], "receipt.checkpoint_id"
            ),
            runtime_generation=_clean_positive_int(
                raw["runtime_generation"], "receipt.runtime_generation"
            ),
            parameter_epoch=_clean_positive_int(
                raw["parameter_epoch"], "receipt.parameter_epoch"
            ),
            loaded_version=_clean_identifier(
                raw["loaded_version"], "receipt.loaded_version", max_length=256
            ),
            checkpoint_sha256=_normalize_sha256(
                raw["checkpoint_sha256"], "receipt.checkpoint_sha256"
            ),
            artifact_digest=(
                _normalize_sha256(raw["artifact_digest"], "receipt.artifact_digest")
                if raw.get("artifact_digest") is not None
                else None
            ),
        )

    @staticmethod
    def _assert_receipt_matches_adoption(
        receipt: DawnSleepAdoptionReceipt,
        attempt_row: sqlite3.Row,
        *,
        runtime_id: str,
    ) -> None:
        if (
            receipt.attempt_id != str(attempt_row["attempt_id"])
            or receipt.decision_id != str(attempt_row["decision_id"])
            or receipt.checkpoint_id != str(attempt_row["checkpoint_id"])
            or receipt.runtime_generation
            != int(attempt_row["target_runtime_generation"])
            or receipt.parameter_epoch
            != int(attempt_row["target_parameter_epoch"])
            or receipt.loaded_version
            != str(attempt_row["target_loaded_version"])
            or receipt.checkpoint_sha256
            != str(attempt_row["target_checkpoint_sha256"])
            or receipt.artifact_digest
            != (
                str(attempt_row["target_artifact_digest"])
                if attempt_row["target_artifact_digest"] is not None
                else None
            )
        ):
            raise ResearchDawnSleepError(
                "加载回执的 decision/checkpoint/generation/epoch/version/摘要与采纳目标不一致",
                reason="receipt_mismatch",
                runtime_id=runtime_id,
                decision_id=receipt.decision_id,
            )

    def begin_sleep_adoption(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        decision_id: str,
        checkpoint_id: str,
        new_runtime_generation: int,
        new_parameter_epoch: int,
    ) -> DawnSleepRequestSnapshot:
        """阶段一：记录加载目标并保持 consolidating，等待真实加载回执。

        返回快照的 ``adoption_attempt_id`` 是本次加载 attempt 的唯一标识，
        调用方必须保存它并在阶段二回执或 ``abort_sleep_adoption`` 中显式提交。
        每次新 begin 都会生成新的 attempt，旧 attempt 的迟到回执会被拒绝。
        """

        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        decision_key = _clean_identifier(decision_id, "decision_id", max_length=256)
        checkpoint = _clean_identifier(checkpoint_id, "checkpoint_id")
        target_generation = _clean_positive_int(
            new_runtime_generation, "new_runtime_generation"
        )
        target_epoch = _clean_positive_int(
            new_parameter_epoch, "new_parameter_epoch"
        )

        def preflight(
            connection: sqlite3.Connection,
        ) -> tuple[str, int, str, str, str, str | None]:
            runtime_row = self._load_runtime(
                connection, team_id=team, runtime_id=runtime
            )
            sleep_row = connection.execute(
                "SELECT * FROM research_dawn_sleep_requests "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (team, runtime, decision_key),
            ).fetchone()
            if (
                str(runtime_row["status"]) != "consolidating"
                or runtime_row["active_sleep_decision_id"] is None
                or str(runtime_row["active_sleep_decision_id"]) != decision_key
            ):
                raise ResearchDawnSleepError(
                    "当前没有与该 decision_id 匹配的未完成睡眠",
                    reason="no_pending_sleep",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            if sleep_row is None:
                raise ResearchDawnSleepError(
                    "睡眠决议不存在",
                    reason="decision_not_found",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            checkpoint_row = connection.execute(
                "SELECT * FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (team, runtime, checkpoint),
            ).fetchone()
            if checkpoint_row is None:
                raise ResearchDawnSleepError(
                    "采纳决议引用的 checkpoint 不存在",
                    reason="checkpoint_not_found",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            model_digest = self._validate_adoption_target(
                connection,
                runtime_row=runtime_row,
                sleep_row=sleep_row,
                checkpoint_row=checkpoint_row,
                decision_id=decision_key,
                target_generation=target_generation,
                target_epoch=target_epoch,
            )
            adoption = self._load_adoption_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            if adoption is not None:
                state = str(adoption["state"])
                if state in {"confirmed", "cancelled"}:
                    raise ResearchDawnSleepError(
                        f"采纳流程已结束: {state}",
                        reason="already_resolved",
                        runtime_id=runtime,
                        decision_id=decision_key,
                    )
                if state == "loading":
                    same_target = (
                        str(adoption["checkpoint_id"]) == checkpoint
                        and int(adoption["target_runtime_generation"])
                        == target_generation
                        and int(adoption["target_parameter_epoch"]) == target_epoch
                        and str(adoption["checkpoint_manifest_digest"])
                        == str(checkpoint_row["manifest_digest"])
                    )
                    if not same_target:
                        raise ResearchDawnSleepError(
                            "已有另一个加载目标正在等待回执",
                            reason="adoption_in_progress",
                            runtime_id=runtime,
                            decision_id=decision_key,
                        )
            recovery = self._load_recovery_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            if recovery is not None and str(recovery["state"]) == "awaiting_confirmation":
                raise ResearchDawnSleepError(
                    "睡眠否决后的运行时恢复尚未确认",
                    reason="recovery_pending",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            return (
                str(checkpoint_row["relative_path"]),
                int(checkpoint_row["size_bytes"]),
                str(checkpoint_row["sha256"]),
                str(checkpoint_row["loaded_version"]),
                str(runtime_row["model_id"]),
                model_digest,
            )

        (
            relative_path,
            size_bytes,
            sha256,
            loaded_version,
            model_id,
            model_digest,
        ) = (
            self._execute_read(preflight)
        )
        verified_file = self._verify_checkpoint_file_identity(
            relative_path=relative_path,
            sha256=sha256,
            size_bytes=size_bytes,
        )
        if self._artifact_authorizer is not None and model_digest is None:
            raise ResearchDawnArtifactAuthorizationError(
                "注入授权器时睡眠采纳必须绑定模型产物摘要",
                reason="artifact_digest_required",
                team_id=team,
                version_id=loaded_version,
                artifact_digest=None,
            )
        self._authorize_artifact(
            team_id=team,
            model_id=model_id,
            version_id=loaded_version,
            artifact_digest=model_digest,
            require_digest=True,
        )

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnSleepRequestSnapshot:
            _, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="begin_sleep_adoption",
                allow_consolidating=True,
            )
            self._recheck_verified_checkpoint_file(verified_file)
            runtime_row, sleep_row = self._require_pending_sleep_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            if str(runtime_row["model_id"]) != model_id:
                raise ResearchDawnSleepError(
                    "runtime 模型身份在授权后发生变化",
                    reason="artifact_digest_mismatch",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            checkpoint_row = connection.execute(
                "SELECT * FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (team, runtime, checkpoint),
            ).fetchone()
            if checkpoint_row is None:
                raise ResearchDawnSleepError(
                    "采纳决议引用的 checkpoint 不存在",
                    reason="checkpoint_not_found",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            current_model_digest = self._validate_adoption_target(
                connection,
                runtime_row=runtime_row,
                sleep_row=sleep_row,
                checkpoint_row=checkpoint_row,
                decision_id=decision_key,
                target_generation=target_generation,
                target_epoch=target_epoch,
            )
            if current_model_digest != model_digest:
                raise ResearchDawnSleepError(
                    "采纳目标模型产物摘要在授权期间发生变化",
                    reason="artifact_digest_mismatch",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            adoption = self._load_adoption_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            latest_attempt = self._load_latest_attempt_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            recovery = self._load_recovery_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            if recovery is not None and str(recovery["state"]) == "awaiting_confirmation":
                raise ResearchDawnSleepError(
                    "睡眠否决后的运行时恢复尚未确认",
                    reason="recovery_pending",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            if adoption is not None:
                state = str(adoption["state"])
                if state in {"confirmed", "cancelled"}:
                    raise ResearchDawnSleepError(
                        f"采纳流程已结束: {state}",
                        reason="already_resolved",
                        runtime_id=runtime,
                        decision_id=decision_key,
                    )
            same_target = (
                str(adoption["checkpoint_id"]) == checkpoint
                and int(adoption["target_runtime_generation"]) == target_generation
                and int(adoption["target_parameter_epoch"]) == target_epoch
                and str(adoption["checkpoint_manifest_digest"])
                == str(checkpoint_row["manifest_digest"])
            ) if adoption is not None else False
            if latest_attempt is not None:
                attempt_state = str(latest_attempt["state"])
                if attempt_state in {"confirmed", "cancelled"}:
                    raise ResearchDawnSleepError(
                        f"加载 attempt 已结束: {attempt_state}",
                        reason="already_resolved",
                        runtime_id=runtime,
                        decision_id=decision_key,
                    )
                if attempt_state == "recovery_pending":
                    raise ResearchDawnSleepError(
                        "等待运行时确认恢复旧模型，不能发起新的加载 attempt",
                        reason="recovery_pending",
                        runtime_id=runtime,
                        decision_id=decision_key,
                    )
                if attempt_state == "loading":
                    if not same_target:
                        raise ResearchDawnSleepError(
                            "已有另一个加载目标正在等待回执",
                            reason="adoption_in_progress",
                            runtime_id=runtime,
                            decision_id=decision_key,
                        )
                    if (
                        str(latest_attempt["started_holder_id"]) == holder
                        and str(latest_attempt["started_lease_id"])
                        == str(lease_row["lease_id"])
                        and int(latest_attempt["started_fencing_epoch"]) == epoch
                    ):
                        return self._sleep_snapshot(connection, sleep_row, adoption)
                    connection.execute(
                        "UPDATE research_dawn_sleep_adoption_attempts SET "
                        "state='superseded', failure_reason=?, updated_at=? "
                        "WHERE team_id=? AND runtime_id=? AND decision_id=? "
                        "AND attempt_id=?",
                        (
                            "lease_rebound",
                            now_iso,
                            team,
                            runtime,
                            decision_key,
                            str(latest_attempt["attempt_id"]),
                        ),
                    )
            target_values = (
                checkpoint,
                target_generation,
                target_epoch,
                str(checkpoint_row["loaded_version"]),
                str(checkpoint_row["sha256"]),
                current_model_digest,
                str(checkpoint_row["manifest_digest"]),
                str(sleep_row["request_digest"]),
                now_iso,
                holder,
                holder,
                str(lease_row["lease_id"]),
                epoch,
                now_iso,
            )
            if adoption is None:
                connection.execute(
                    "INSERT INTO research_dawn_sleep_adoptions ("
                    "team_id, runtime_id, decision_id, checkpoint_id, "
                    "target_runtime_generation, target_parameter_epoch, "
                    "target_loaded_version, target_checkpoint_sha256, "
                    "target_artifact_digest, "
                    "checkpoint_manifest_digest, sleep_request_digest, state, "
                    "started_at, started_by, started_holder_id, started_lease_id, "
                    "started_fencing_epoch, updated_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'loading', ?, ?, ?, ?, ?, ?)",
                    (team, runtime, decision_key, *target_values),
                )
            else:
                connection.execute(
                    "UPDATE research_dawn_sleep_adoptions SET checkpoint_id=?, "
                    "target_runtime_generation=?, target_parameter_epoch=?, "
                "target_loaded_version=?, target_checkpoint_sha256=?, "
                "target_artifact_digest=?, "
                    "checkpoint_manifest_digest=?, sleep_request_digest=?, "
                    "state='loading', started_at=?, started_by=?, "
                    "started_holder_id=?, started_lease_id=?, "
                    "started_fencing_epoch=?, updated_at=?, receipt_id=NULL, "
                    "confirmed_at=NULL, confirmed_holder_id=NULL, "
                    "confirmed_lease_id=NULL, confirmed_fencing_epoch=NULL, "
                    "failure_reason=NULL "
                    "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                    (*target_values, team, runtime, decision_key),
                )
            connection.execute(
                "INSERT OR IGNORE INTO research_dawn_recovery_references ("
                "team_id, runtime_id, decision_id, checkpoint_id, created_at"
                ") VALUES (?, ?, ?, ?, ?)",
                (team, runtime, decision_key, checkpoint, now_iso),
            )
            attempt_generation = (
                int(latest_attempt["attempt_generation"]) + 1
                if latest_attempt is not None
                else 1
            )
            attempt_id = _new_id("sleep-attempt")
            connection.execute(
                "INSERT INTO research_dawn_sleep_adoption_attempts ("
                "team_id, runtime_id, decision_id, attempt_generation, "
                "attempt_id, checkpoint_id, target_runtime_generation, "
                "target_parameter_epoch, target_loaded_version, "
                "target_checkpoint_sha256, target_artifact_digest, "
                "checkpoint_manifest_digest, "
                "sleep_request_digest, state, started_at, started_by, "
                "started_holder_id, started_lease_id, started_fencing_epoch, "
                "updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'loading', ?, ?, "
                "?, ?, ?, ?)",
                (
                    team,
                    runtime,
                    decision_key,
                    attempt_generation,
                    attempt_id,
                    checkpoint,
                    target_generation,
                    target_epoch,
                    str(checkpoint_row["loaded_version"]),
                    str(checkpoint_row["sha256"]),
                    current_model_digest,
                    str(checkpoint_row["manifest_digest"]),
                    str(sleep_row["request_digest"]),
                    now_iso,
                    holder,
                    holder,
                    str(lease_row["lease_id"]),
                    epoch,
                    now_iso,
                ),
            )
            new_revision = int(runtime_row["revision"]) + 1
            connection.execute(
                "UPDATE research_dawn_runtimes SET revision=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=?",
                (new_revision, now_iso, team, runtime),
            )
            self._append_history(
                connection,
                team_id=team,
                runtime_id=runtime,
                revision=new_revision,
                event_type="sleep_adoption_started",
                status="consolidating",
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={
                    "decisionId": decision_key,
                    "checkpointId": checkpoint,
                    "runtimeGeneration": target_generation,
                    "parameterEpoch": target_epoch,
                    "attemptId": attempt_id,
                    "attemptGeneration": attempt_generation,
                },
                occurred_at=now_iso,
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="begin_sleep_adoption",
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={
                    "decisionId": decision_key,
                    "checkpointId": checkpoint,
                    "runtimeGeneration": target_generation,
                    "parameterEpoch": target_epoch,
                    "attemptId": attempt_id,
                    "attemptGeneration": attempt_generation,
                },
                occurred_at=now_iso,
            )
            return self._sleep_snapshot_for_decision(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )

        def final_authorize(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> None:
            del connection, now_ms, now_iso
            self._authorize_artifact(
                team_id=team,
                model_id=model_id,
                version_id=loaded_version,
                artifact_digest=model_digest,
                require_digest=True,
            )

        with self._artifact_authorization_guard(
            team_id=team,
            model_id=model_id,
            version_id=loaded_version,
            artifact_digest=model_digest,
        ):
            return self._execute_write(mutate, before_commit=final_authorize)

    def abort_sleep_adoption(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        decision_id: str,
        attempt_id: str,
        reason: str,
    ) -> DawnSleepRequestSnapshot:
        """加载失败或取消时保留可重试的 consolidating 状态。"""

        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        decision_key = _clean_identifier(decision_id, "decision_id", max_length=256)
        attempt_key = _clean_identifier(attempt_id, "attempt_id")
        failure_reason = _clean_text(reason, "reason", max_length=512)

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnSleepRequestSnapshot:
            _, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="abort_sleep_adoption",
                allow_consolidating=True,
            )
            runtime_row, _ = self._require_pending_sleep_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            adoption = self._load_adoption_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            latest_attempt = self._load_latest_attempt_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            if adoption is None:
                raise ResearchDawnSleepError(
                    "当前没有等待加载回执的采纳流程",
                    reason="no_loading_adoption",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            if (
                latest_attempt is None
                or str(latest_attempt["attempt_id"]) != attempt_key
            ):
                raise ResearchDawnSleepError(
                    "abort 未匹配当前加载 attempt，拒绝修改状态",
                    reason="attempt_mismatch",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            if str(latest_attempt["state"]) != "loading":
                raise ResearchDawnSleepError(
                    f"加载 attempt 当前状态不可中止: {latest_attempt['state']}",
                    reason="adoption_not_loading",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            if (
                str(latest_attempt["started_holder_id"]) != holder
                or str(latest_attempt["started_lease_id"])
                != str(lease_row["lease_id"])
                or int(latest_attempt["started_fencing_epoch"]) != epoch
            ):
                raise ResearchDawnSleepError(
                    "只有发起该加载 attempt 的当前围栏持有者可以中止",
                    reason="adoption_lease_mismatch",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            connection.execute(
                "UPDATE research_dawn_sleep_adoption_attempts SET "
                "state='failed', failure_reason=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=? AND decision_id=? "
                "AND attempt_id=? AND state='loading'",
                (
                    failure_reason,
                    now_iso,
                    team,
                    runtime,
                    decision_key,
                    attempt_key,
                ),
            )
            connection.execute(
                "UPDATE research_dawn_sleep_adoptions SET state='failed', "
                "failure_reason=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (failure_reason, now_iso, team, runtime, decision_key),
            )
            new_revision = int(runtime_row["revision"]) + 1
            connection.execute(
                "UPDATE research_dawn_runtimes SET revision=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=?",
                (new_revision, now_iso, team, runtime),
            )
            self._append_history(
                connection,
                team_id=team,
                runtime_id=runtime,
                revision=new_revision,
                event_type="sleep_adoption_failed",
                status="consolidating",
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={
                    "decisionId": decision_key,
                    "checkpointId": str(adoption["checkpoint_id"]),
                    "attemptId": attempt_key,
                    "reason": failure_reason,
                },
                occurred_at=now_iso,
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="abort_sleep_adoption",
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details={
                    "decisionId": decision_key,
                    "checkpointId": str(adoption["checkpoint_id"]),
                    "attemptId": attempt_key,
                    "reason": failure_reason,
                },
                occurred_at=now_iso,
            )
            return self._sleep_snapshot_for_decision(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )

        return self._execute_write(mutate)

    def confirm_sleep_adoption(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        decision_id: str,
        receipt: DawnSleepAdoptionReceipt | Mapping[str, Any],
    ) -> DawnSleepRequestSnapshot:
        """阶段二：只有当前围栏持有者提交匹配目标的加载成功回执才提交 awake。"""

        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        decision_key = _clean_identifier(decision_id, "decision_id", max_length=256)
        normalized_receipt = self._normalize_adoption_receipt(receipt)

        def preflight(
            connection: sqlite3.Connection,
        ) -> tuple[str, int, str, str, str, str | None]:
            runtime_row, _ = self._require_pending_sleep_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            adoption = self._load_adoption_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            attempt_row = self._load_latest_attempt_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            if adoption is None or attempt_row is None:
                raise ResearchDawnSleepError(
                    "当前没有等待加载回执的采纳流程",
                    reason="no_loading_adoption",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            if normalized_receipt.attempt_id != str(attempt_row["attempt_id"]):
                raise ResearchDawnSleepError(
                    "加载回执未匹配当前 attempt，拒绝提交",
                    reason="attempt_mismatch",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            if str(attempt_row["state"]) != "loading":
                raise ResearchDawnSleepError(
                    "当前加载 attempt 不在 loading 状态",
                    reason="no_loading_adoption",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            self._assert_receipt_matches_adoption(
                normalized_receipt, attempt_row, runtime_id=runtime
            )
            checkpoint_row = connection.execute(
                "SELECT * FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (team, runtime, str(adoption["checkpoint_id"])),
            ).fetchone()
            if checkpoint_row is None:
                raise ResearchDawnSleepError(
                    "采纳目标 checkpoint 不存在",
                    reason="checkpoint_not_found",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            model_digest = (
                str(attempt_row["target_artifact_digest"])
                if attempt_row["target_artifact_digest"] is not None
                else None
            )
            return (
                str(checkpoint_row["relative_path"]),
                int(checkpoint_row["size_bytes"]),
                str(checkpoint_row["sha256"]),
                str(checkpoint_row["loaded_version"]),
                str(runtime_row["model_id"]),
                model_digest,
            )

        (
            relative_path,
            size_bytes,
            checkpoint_sha256,
            loaded_version,
            model_id,
            model_digest,
        ) = self._execute_read(preflight)
        if self._artifact_authorizer is not None and model_digest is None:
            raise ResearchDawnArtifactAuthorizationError(
                "注入授权器时睡眠采纳必须绑定模型产物摘要",
                reason="artifact_digest_required",
                team_id=team,
                version_id=loaded_version,
                artifact_digest=None,
            )
        verified_file = self._verify_checkpoint_file_identity(
            relative_path=relative_path,
            sha256=checkpoint_sha256,
            size_bytes=size_bytes,
        )
        self._authorize_artifact(
            team_id=team,
            model_id=model_id,
            version_id=loaded_version,
            artifact_digest=model_digest,
            require_digest=True,
        )

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnSleepRequestSnapshot:
            _, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="confirm_sleep_adoption",
                allow_consolidating=True,
            )
            self._recheck_verified_checkpoint_file(verified_file)
            runtime_row, sleep_row = self._require_pending_sleep_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            if str(runtime_row["model_id"]) != model_id:
                raise ResearchDawnSleepError(
                    "runtime 模型身份在授权后发生变化",
                    reason="artifact_digest_mismatch",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            adoption = self._load_adoption_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            attempt_row = self._load_latest_attempt_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            if adoption is None or attempt_row is None:
                raise ResearchDawnSleepError(
                    "当前没有等待加载回执的采纳流程",
                    reason="no_loading_adoption",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            if normalized_receipt.attempt_id != str(attempt_row["attempt_id"]):
                raise ResearchDawnSleepError(
                    "加载回执未匹配当前 attempt，拒绝提交",
                    reason="attempt_mismatch",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            if str(attempt_row["state"]) != "loading":
                raise ResearchDawnSleepError(
                    "当前加载 attempt 不在 loading 状态",
                    reason="no_loading_adoption",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            if (
                str(attempt_row["started_holder_id"]) != holder
                or str(attempt_row["started_lease_id"]) != str(lease_row["lease_id"])
                or int(attempt_row["started_fencing_epoch"]) != epoch
            ):
                raise ResearchDawnSleepError(
                    "加载回执必须由发起本次采纳目标的当前租约持有者提交",
                    reason="adoption_lease_mismatch",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            self._assert_receipt_matches_adoption(
                normalized_receipt, attempt_row, runtime_id=runtime
            )
            checkpoint_row = connection.execute(
                "SELECT * FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (team, runtime, str(adoption["checkpoint_id"])),
            ).fetchone()
            if checkpoint_row is None:
                raise ResearchDawnSleepError(
                    "采纳目标 checkpoint 不存在",
                    reason="checkpoint_not_found",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            current_model_digest = self._validate_adoption_target(
                connection,
                runtime_row=runtime_row,
                sleep_row=sleep_row,
                checkpoint_row=checkpoint_row,
                decision_id=decision_key,
                target_generation=int(adoption["target_runtime_generation"]),
                target_epoch=int(adoption["target_parameter_epoch"]),
            )
            attempted_model_digest = (
                str(attempt_row["target_artifact_digest"])
                if attempt_row["target_artifact_digest"] is not None
                else None
            )
            if (
                current_model_digest != attempted_model_digest
                or current_model_digest != model_digest
            ):
                raise ResearchDawnSleepError(
                    "采纳目标的模型产物摘要在确认期间发生变化",
                    reason="artifact_digest_mismatch",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            connection.execute(
                "UPDATE research_dawn_sleep_adoption_attempts SET "
                "state='confirmed', receipt_id=?, confirmed_at=?, "
                "confirmed_holder_id=?, confirmed_lease_id=?, "
                "confirmed_fencing_epoch=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=? AND decision_id=? "
                "AND attempt_id=? AND state='loading'",
                (
                    normalized_receipt.receipt_id,
                    now_iso,
                    holder,
                    lease_row["lease_id"],
                    epoch,
                    now_iso,
                    team,
                    runtime,
                    decision_key,
                    normalized_receipt.attempt_id,
                ),
            )
            connection.execute(
                "UPDATE research_dawn_sleep_adoptions SET state='confirmed', "
                "receipt_id=?, confirmed_at=?, confirmed_holder_id=?, "
                "confirmed_lease_id=?, confirmed_fencing_epoch=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (
                    normalized_receipt.receipt_id,
                    now_iso,
                    holder,
                    lease_row["lease_id"],
                    epoch,
                    now_iso,
                    team,
                    runtime,
                    decision_key,
                ),
            )
            connection.execute(
                "UPDATE research_dawn_sleep_requests SET status='adopted', "
                "resolved_at=?, resolved_holder_id=?, "
                "resolved_fencing_epoch=?, resolution_checkpoint_id=?, "
                "new_runtime_generation=?, new_parameter_epoch=?, reason=? "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (
                    now_iso,
                    holder,
                    epoch,
                    str(adoption["checkpoint_id"]),
                    int(adoption["target_runtime_generation"]),
                    int(adoption["target_parameter_epoch"]),
                    None,
                    team,
                    runtime,
                    decision_key,
                ),
            )
            connection.execute(
                "DELETE FROM research_dawn_recovery_references "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (team, runtime, decision_key),
            )
            new_revision = int(runtime_row["revision"]) + 1
            connection.execute(
                "UPDATE research_dawn_runtimes SET loaded_version=?, "
                "loaded_manifest_json=?, loaded_artifact_digest=?, "
                "runtime_generation=?, parameter_epoch=?, status='awake', "
                "active_sleep_decision_id=NULL, current_checkpoint_id=?, "
                "safety_state='ready', safety_reason=NULL, revision=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=?",
                (
                    str(checkpoint_row["loaded_version"]),
                    str(checkpoint_row["compatibility_manifest_json"]),
                    model_digest,
                    int(adoption["target_runtime_generation"]),
                    int(adoption["target_parameter_epoch"]),
                    str(adoption["checkpoint_id"]),
                    new_revision,
                    now_iso,
                    team,
                    runtime,
                ),
            )
            details = {
                "decisionId": decision_key,
                "checkpointId": str(adoption["checkpoint_id"]),
                "checkpointSha256": str(checkpoint_row["sha256"]),
                "artifactDigest": model_digest,
                "loadedVersion": str(checkpoint_row["loaded_version"]),
                "runtimeGeneration": int(adoption["target_runtime_generation"]),
                "parameterEpoch": int(adoption["target_parameter_epoch"]),
                "receiptId": normalized_receipt.receipt_id,
                "attemptId": normalized_receipt.attempt_id,
            }
            self._append_history(
                connection,
                team_id=team,
                runtime_id=runtime,
                revision=new_revision,
                event_type="sleep_adopted",
                status="awake",
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details=details,
                occurred_at=now_iso,
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="confirm_sleep_adoption",
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details=details,
                occurred_at=now_iso,
            )
            return self._sleep_snapshot_for_decision(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )

        def final_authorize(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> None:
            del connection, now_ms, now_iso
            self._authorize_artifact(
                team_id=team,
                model_id=model_id,
                version_id=loaded_version,
                artifact_digest=model_digest,
                require_digest=True,
            )

        with self._artifact_authorization_guard(
            team_id=team,
            model_id=model_id,
            version_id=loaded_version,
            artifact_digest=model_digest,
        ):
            return self._execute_write(mutate, before_commit=final_authorize)

    def resolve_sleep(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        decision_id: str,
        decision: str,
        checkpoint_id: str | None = None,
        new_runtime_generation: int | None = None,
        new_parameter_epoch: int | None = None,
        reason: str | None = None,
    ) -> DawnSleepRequestSnapshot:
        """否决睡眠；若已发起加载 attempt，则进入隔离并等待恢复确认。

        runtime 尚未开始加载时可直接回到 awake。只要存在 adoption 或加载
        attempt，就保留 consolidating/isolating 状态并写入恢复确认记录，
        直到 ``confirm_sleep_recovery`` 收到匹配的 cancelled 或 restored 回执。
        """

        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        decision_key = _clean_identifier(decision_id, "decision_id", max_length=256)
        normalized_decision = _clean_identifier(decision, "decision").lower()
        if normalized_decision not in {"adopted", "rejected"}:
            raise ResearchDawnValidationError("decision 必须是 adopted 或 rejected")
        if normalized_decision == "adopted":
            raise ResearchDawnSleepError(
                "adopted 必须通过 begin_sleep_adoption 与 confirm_sleep_adoption 两阶段完成",
                reason="two_phase_adoption_required",
                runtime_id=runtime,
                decision_id=decision_key,
            )
        if any(
            value is not None
            for value in (checkpoint_id, new_runtime_generation, new_parameter_epoch)
        ):
            raise ResearchDawnValidationError(
                "rejected 决议不能携带 adopted 检查点或新 epoch"
            )
        normalized_reason = _clean_optional_text(reason, "reason")

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnSleepRequestSnapshot:
            _, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="resolve_sleep",
                allow_consolidating=True,
            )
            runtime_row, _ = self._require_pending_sleep_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            final_reason = normalized_reason or "rejected"
            adoption = self._load_adoption_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            latest_attempt = self._load_latest_attempt_row(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )
            if adoption is not None:
                state = str(adoption["state"])
                if state == "confirmed":
                    raise ResearchDawnSleepError(
                        "采纳流程已确认，不能再拒绝",
                        reason="already_resolved",
                        runtime_id=runtime,
                        decision_id=decision_key,
                    )
                if state == "cancelled":
                    raise ResearchDawnSleepError(
                        "采纳流程已取消，不能再次拒绝",
                        reason="already_resolved",
                        runtime_id=runtime,
                        decision_id=decision_key,
                    )
            requires_recovery = adoption is not None or latest_attempt is not None
            connection.execute(
                "UPDATE research_dawn_sleep_requests SET status='rejected', "
                "resolved_at=?, resolved_holder_id=?, "
                "resolved_fencing_epoch=?, reason=? "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (
                    now_iso,
                    holder,
                    epoch,
                    final_reason,
                    team,
                    runtime,
                    decision_key,
                ),
            )
            new_revision = int(runtime_row["revision"]) + 1
            if requires_recovery:
                if latest_attempt is None:
                    raise ResearchDawnSchemaError(
                        "存在采纳记录但缺少不可变加载 attempt"
                    )
                connection.execute(
                    "UPDATE research_dawn_sleep_adoption_attempts SET "
                    "state='recovery_pending', failure_reason=COALESCE("
                    "failure_reason, ?), updated_at=? "
                    "WHERE team_id=? AND runtime_id=? AND decision_id=? "
                    "AND attempt_id=? AND state IN ('loading','failed')",
                    (
                        final_reason,
                        now_iso,
                        team,
                        runtime,
                        decision_key,
                        str(latest_attempt["attempt_id"]),
                    ),
                )
                connection.execute(
                    "UPDATE research_dawn_sleep_adoptions SET state='failed', "
                    "failure_reason=COALESCE(failure_reason, ?), updated_at=? "
                    "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                    (final_reason, now_iso, team, runtime, decision_key),
                )
                connection.execute(
                    "INSERT INTO research_dawn_sleep_recovery_confirmations ("
                    "team_id, runtime_id, decision_id, attempt_generation, "
                    "attempt_id, state, required_action, created_at, updated_at"
                    ") VALUES (?, ?, ?, ?, ?, 'awaiting_confirmation', "
                    "'cancel_or_restore', ?, ?)",
                    (
                        team,
                        runtime,
                        decision_key,
                        int(latest_attempt["attempt_generation"]),
                        str(latest_attempt["attempt_id"]),
                        now_iso,
                        now_iso,
                    ),
                )
                connection.execute(
                    "UPDATE research_dawn_runtimes SET status='consolidating', "
                    "active_sleep_decision_id=?, safety_state='isolating', "
                    "safety_reason='sleep_recovery_awaiting_confirmation', "
                    "revision=?, updated_at=? WHERE team_id=? AND runtime_id=?",
                    (decision_key, new_revision, now_iso, team, runtime),
                )
                self._append_history(
                    connection,
                    team_id=team,
                    runtime_id=runtime,
                    revision=new_revision,
                    event_type="sleep_rejected_recovery_pending",
                    status="consolidating",
                    actor_id=holder,
                    holder_id=holder,
                    lease_id=str(lease_row["lease_id"]),
                    fencing_epoch=epoch,
                    details={
                        "decisionId": decision_key,
                        "reason": final_reason,
                        "attemptId": str(latest_attempt["attempt_id"]),
                        "requiredAction": "cancel_or_restore",
                        "parameterEpoch": int(runtime_row["parameter_epoch"]),
                    },
                    occurred_at=now_iso,
                )
                self._append_audit(
                    connection,
                    team_id=team,
                    runtime_id=runtime,
                    command="resolve_sleep_rejected_recovery_pending",
                    actor_id=holder,
                    holder_id=holder,
                    lease_id=str(lease_row["lease_id"]),
                    fencing_epoch=epoch,
                    details={
                        "decisionId": decision_key,
                        "reason": final_reason,
                        "attemptId": str(latest_attempt["attempt_id"]),
                    },
                    occurred_at=now_iso,
                )
            else:
                connection.execute(
                    "DELETE FROM research_dawn_recovery_references "
                    "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                    (team, runtime, decision_key),
                )
                connection.execute(
                    "UPDATE research_dawn_runtimes SET status='awake', "
                    "active_sleep_decision_id=NULL, safety_state='ready', "
                    "safety_reason=NULL, revision=?, updated_at=? "
                    "WHERE team_id=? AND runtime_id=?",
                    (new_revision, now_iso, team, runtime),
                )
                self._append_history(
                    connection,
                    team_id=team,
                    runtime_id=runtime,
                    revision=new_revision,
                    event_type="sleep_rejected",
                    status="awake",
                    actor_id=holder,
                    holder_id=holder,
                    lease_id=str(lease_row["lease_id"]),
                    fencing_epoch=epoch,
                    details={
                        "decisionId": decision_key,
                        "reason": final_reason,
                        "parameterEpoch": int(runtime_row["parameter_epoch"]),
                    },
                    occurred_at=now_iso,
                )
                self._append_audit(
                    connection,
                    team_id=team,
                    runtime_id=runtime,
                    command="resolve_sleep_rejected",
                    actor_id=holder,
                    holder_id=holder,
                    lease_id=str(lease_row["lease_id"]),
                    fencing_epoch=epoch,
                    details={"decisionId": decision_key, "reason": final_reason},
                    occurred_at=now_iso,
                )
            return self._sleep_snapshot_for_decision(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )

        return self._execute_write(mutate)

    @staticmethod
    def _normalize_recovery_receipt(
        receipt: DawnSleepRecoveryReceipt | Mapping[str, Any],
    ) -> DawnSleepRecoveryReceipt:
        if isinstance(receipt, DawnSleepRecoveryReceipt):
            raw: Mapping[str, Any] = {
                "receipt_id": receipt.receipt_id,
                "decision_id": receipt.decision_id,
                "attempt_id": receipt.attempt_id,
                "outcome": receipt.outcome,
                "loaded_version": receipt.loaded_version,
                "runtime_generation": receipt.runtime_generation,
                "parameter_epoch": receipt.parameter_epoch,
                "artifact_digest": receipt.artifact_digest,
                "checkpoint_id": receipt.checkpoint_id,
                "checkpoint_sha256": receipt.checkpoint_sha256,
            }
        elif isinstance(receipt, Mapping):
            raw = receipt
        else:
            raise ResearchDawnValidationError(
                "receipt 必须是 DawnSleepRecoveryReceipt 或对象"
            )
        required = {
            "receipt_id",
            "decision_id",
            "attempt_id",
            "outcome",
            "loaded_version",
            "runtime_generation",
            "parameter_epoch",
        }
        optional = {"artifact_digest", "checkpoint_id", "checkpoint_sha256"}
        missing = sorted(required - set(raw))
        if missing:
            raise ResearchDawnValidationError(f"receipt 缺少字段: {missing}")
        unknown = sorted(set(raw) - required - optional)
        if unknown:
            raise ResearchDawnValidationError(f"receipt 含未知字段: {unknown}")
        outcome = _clean_identifier(raw["outcome"], "receipt.outcome").lower()
        if outcome not in {"cancelled", "restored"}:
            raise ResearchDawnValidationError(
                "receipt.outcome 必须是 cancelled 或 restored"
            )
        loaded_version_raw = raw["loaded_version"]
        loaded_version = (
            _clean_identifier(
                loaded_version_raw, "receipt.loaded_version", max_length=256
            )
            if loaded_version_raw is not None
            else None
        )
        artifact_raw = raw.get("artifact_digest")
        checkpoint_raw = raw.get("checkpoint_id")
        checkpoint_sha_raw = raw.get("checkpoint_sha256")
        return DawnSleepRecoveryReceipt(
            receipt_id=_clean_identifier(
                raw["receipt_id"], "receipt.receipt_id", max_length=256
            ),
            decision_id=_clean_identifier(
                raw["decision_id"], "receipt.decision_id", max_length=256
            ),
            attempt_id=_clean_identifier(
                raw["attempt_id"], "receipt.attempt_id", max_length=256
            ),
            outcome=outcome,
            loaded_version=loaded_version,
            runtime_generation=_clean_non_negative_int(
                raw["runtime_generation"], "receipt.runtime_generation"
            ),
            parameter_epoch=_clean_non_negative_int(
                raw["parameter_epoch"], "receipt.parameter_epoch"
            ),
            artifact_digest=(
                _normalize_sha256(artifact_raw, "receipt.artifact_digest")
                if artifact_raw is not None
                else None
            ),
            checkpoint_id=(
                _clean_identifier(
                    checkpoint_raw, "receipt.checkpoint_id", max_length=256
                )
                if checkpoint_raw is not None
                else None
            ),
            checkpoint_sha256=(
                _normalize_sha256(
                    checkpoint_sha_raw, "receipt.checkpoint_sha256"
                )
                if checkpoint_sha_raw is not None
                else None
            ),
        )

    def _validate_sleep_recovery_context(
        self,
        connection: sqlite3.Connection,
        *,
        team_id: str,
        runtime_id: str,
        decision_id: str,
        receipt: DawnSleepRecoveryReceipt,
    ) -> tuple[
        sqlite3.Row,
        sqlite3.Row | None,
        sqlite3.Row | None,
    ]:
        runtime_row = self._load_runtime(
            connection, team_id=team_id, runtime_id=runtime_id
        )
        if (
            str(runtime_row["status"]) != "consolidating"
            or runtime_row["active_sleep_decision_id"] is None
            or str(runtime_row["active_sleep_decision_id"]) != decision_id
            or str(runtime_row["safety_state"]) != "isolating"
        ):
            raise ResearchDawnSleepError(
                "当前 runtime 没有等待确认的睡眠恢复隔离",
                reason="no_recovery_pending",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        sleep_row = connection.execute(
            "SELECT * FROM research_dawn_sleep_requests "
            "WHERE team_id=? AND runtime_id=? AND decision_id=?",
            (team_id, runtime_id, decision_id),
        ).fetchone()
        if sleep_row is None or str(sleep_row["status"]) != "rejected":
            raise ResearchDawnSleepError(
                "睡眠否决记录不存在",
                reason="decision_not_found",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        recovery = self._load_recovery_row(
            connection,
            team_id=team_id,
            runtime_id=runtime_id,
            decision_id=decision_id,
        )
        if recovery is None:
            raise ResearchDawnSleepError(
                "缺少睡眠恢复确认记录",
                reason="no_recovery_pending",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        if str(recovery["state"]) != "awaiting_confirmation":
            raise ResearchDawnSleepError(
                f"睡眠恢复已确认: {recovery['state']}",
                reason="recovery_already_resolved",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        if receipt.attempt_id != str(recovery["attempt_id"]):
            raise ResearchDawnSleepError(
                "恢复回执未匹配当前加载 attempt，拒绝解除隔离",
                reason="attempt_mismatch",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        attempt_row = self._load_latest_attempt_row(
            connection,
            team_id=team_id,
            runtime_id=runtime_id,
            decision_id=decision_id,
        )
        if (
            attempt_row is None
            or str(attempt_row["attempt_id"]) != receipt.attempt_id
            or str(attempt_row["state"]) != "recovery_pending"
        ):
            raise ResearchDawnSleepError(
                "恢复对应的加载 attempt 状态不一致",
                reason="attempt_mismatch",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        current_loaded = (
            str(runtime_row["loaded_version"])
            if runtime_row["loaded_version"] is not None
            else None
        )
        if (
            receipt.loaded_version != current_loaded
            or receipt.runtime_generation
            != int(runtime_row["runtime_generation"])
            or receipt.parameter_epoch != int(runtime_row["parameter_epoch"])
        ):
            raise ResearchDawnSleepError(
                "恢复回执与隔离前旧模型版本、generation 或 epoch 不一致",
                reason="receipt_mismatch",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        if receipt.outcome != "restored":
            return runtime_row, None, None
        if (
            receipt.checkpoint_id is None
            or receipt.checkpoint_sha256 is None
        ):
            raise ResearchDawnSleepError(
                "restored 回执必须携带旧产物 checkpoint_id 与 checkpoint_sha256",
                reason="checkpoint_identity_required",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        target = connection.execute(
            "SELECT * FROM research_dawn_sleep_recovery_targets "
            "WHERE team_id=? AND runtime_id=? AND decision_id=?",
            (team_id, runtime_id, decision_id),
        ).fetchone()
        if target is None:
            raise ResearchDawnSleepError(
                "睡眠前未登记可验证的旧检查点，不能声明已恢复旧产物",
                reason="recovery_checkpoint_unavailable",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        target_model = (
            str(target["artifact_digest"])
            if target["artifact_digest"] is not None
            and str(target["artifact_digest"])
            != str(target["checkpoint_sha256"])
            else None
        )
        if (
            str(target["loaded_version"]) != current_loaded
            or int(target["runtime_generation"])
            != int(runtime_row["runtime_generation"])
            or int(target["parameter_epoch"])
            != int(runtime_row["parameter_epoch"])
            or str(target["checkpoint_id"]) != receipt.checkpoint_id
            or str(target["checkpoint_sha256"]) != receipt.checkpoint_sha256
            or target_model != receipt.artifact_digest
        ):
            raise ResearchDawnSleepError(
                "恢复回执与睡眠前固化的旧产物身份不一致",
                reason="receipt_mismatch",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        checkpoint = connection.execute(
            "SELECT * FROM research_dawn_checkpoints "
            "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
            (team_id, runtime_id, str(target["checkpoint_id"])),
        ).fetchone()
        if checkpoint is None:
            raise ResearchDawnSleepError(
                "旧产物检查点登记已不存在，无法解除隔离",
                reason="recovery_checkpoint_missing",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        checkpoint_sha = str(checkpoint["sha256"])
        checkpoint_model = (
            str(checkpoint["artifact_digest"])
            if checkpoint["artifact_digest"] is not None
            else None
        )
        if checkpoint_model == checkpoint_sha:
            checkpoint_model = None
        runtime_model = self._runtime_loaded_model_digest(
            connection, runtime_row
        )
        registration_matches = (
            checkpoint["registration_token"] is not None
            and str(checkpoint["registration_token"])
            == str(target["registration_token"])
            and int(checkpoint["registration_generation"])
            == int(target["registration_generation"])
            and self._checkpoint_row_manifest_matches(
                checkpoint, str(target["manifest_digest"])
            )
            and checkpoint_sha == str(target["checkpoint_sha256"])
            and int(checkpoint["size_bytes"]) == int(target["size_bytes"])
            and str(checkpoint["relative_path"])
            == str(target["relative_path"])
            and str(checkpoint["loaded_version"])
            == str(target["loaded_version"])
            and int(checkpoint["runtime_generation"])
            == int(target["runtime_generation"])
            and int(checkpoint["parameter_epoch"])
            == int(target["parameter_epoch"])
            and (checkpoint_model is None or checkpoint_model == target_model)
            and (runtime_model is None or target_model is None or runtime_model == target_model)
        )
        if not registration_matches:
            raise ResearchDawnSleepError(
                "旧产物检查点已被替换，登记身份或摘要不一致",
                reason="recovery_checkpoint_identity_mismatch",
                runtime_id=runtime_id,
                decision_id=decision_id,
            )
        registered_manifest = _manifest_from_json(
            runtime_row["compatibility_manifest_json"]
        )
        checkpoint_manifest = _manifest_from_json(
            checkpoint["compatibility_manifest_json"]
        )
        if registered_manifest is None or checkpoint_manifest is None:
            raise ResearchDawnSchemaError("恢复目标缺少兼容清单")
        _assert_compatible(registered_manifest, checkpoint_manifest)
        return runtime_row, target, checkpoint

    def confirm_sleep_recovery(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        decision_id: str,
        receipt: DawnSleepRecoveryReceipt | Mapping[str, Any],
    ) -> DawnSleepRequestSnapshot:
        """加载后否决时，仅接受当前围栏持有者对取消或旧模型恢复的明确确认。"""

        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        decision_key = _clean_identifier(decision_id, "decision_id", max_length=256)
        normalized_receipt = self._normalize_recovery_receipt(receipt)
        if normalized_receipt.decision_id != decision_key:
            raise ResearchDawnSleepError(
                "恢复回执 decision_id 不一致",
                reason="receipt_mismatch",
                runtime_id=runtime,
                decision_id=decision_key,
            )

        runtime_row, target, checkpoint = self._execute_read(
            lambda connection: self._validate_sleep_recovery_context(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
                receipt=normalized_receipt,
            )
        )
        restored = normalized_receipt.outcome == "restored"
        verified_checkpoint: _VerifiedCheckpointFile | None = None
        model_id = str(runtime_row["model_id"])
        target_version: str | None = None
        model_digest: str | None = None
        if restored:
            assert target is not None and checkpoint is not None
            target_version = str(target["loaded_version"])
            model_digest = (
                str(target["artifact_digest"])
                if target["artifact_digest"] is not None
                else None
            )
            if self._artifact_authorizer is not None and model_digest is None:
                raise ResearchDawnArtifactAuthorizationError(
                    "注入授权器时恢复旧产物必须绑定模型产物摘要",
                    reason="artifact_digest_required",
                    team_id=team,
                    version_id=target_version,
                    artifact_digest=None,
                )
            verified_checkpoint = self._verify_checkpoint_file_identity(
                relative_path=str(checkpoint["relative_path"]),
                sha256=str(checkpoint["sha256"]),
                size_bytes=int(checkpoint["size_bytes"]),
            )
            self._authorize_artifact(
                team_id=team,
                model_id=model_id,
                version_id=target_version,
                artifact_digest=model_digest,
                require_digest=True,
            )

        def mutate(
            connection: sqlite3.Connection, now_ms: int, now_iso: str
        ) -> DawnSleepRequestSnapshot:
            runtime_row, lease_row = self._require_active_lease(
                connection,
                team_id=team,
                runtime_id=runtime,
                holder_id=holder,
                fencing_epoch=epoch,
                now_ms=now_ms,
                command="confirm_sleep_recovery",
                allow_consolidating=True,
                allow_isolated=True,
            )
            runtime_row, current_target, current_checkpoint = (
                self._validate_sleep_recovery_context(
                    connection,
                    team_id=team,
                    runtime_id=runtime,
                    decision_id=decision_key,
                    receipt=normalized_receipt,
                )
            )
            if str(runtime_row["model_id"]) != model_id:
                raise ResearchDawnSleepError(
                    "runtime 模型身份在授权后发生变化",
                    reason="receipt_mismatch",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            if restored:
                assert (
                    current_target is not None
                    and current_checkpoint is not None
                    and verified_checkpoint is not None
                )
                self._recheck_verified_checkpoint_file(verified_checkpoint)
                if (
                    str(current_target["artifact_digest"])
                    if current_target["artifact_digest"] is not None
                    else None
                ) != model_digest:
                    raise ResearchDawnSleepError(
                        "恢复目标模型产物摘要在提交前发生变化",
                        reason="receipt_mismatch",
                        runtime_id=runtime,
                        decision_id=decision_key,
                    )
            current_loaded = (
                str(runtime_row["loaded_version"])
                if runtime_row["loaded_version"] is not None
                else None
            )
            connection.execute(
                "UPDATE research_dawn_sleep_recovery_confirmations SET "
                "state=?, updated_at=?, confirmed_at=?, confirmed_holder_id=?, "
                "confirmed_lease_id=?, confirmed_fencing_epoch=?, receipt_id=? "
                "WHERE team_id=? AND runtime_id=? AND decision_id=? "
                "AND attempt_id=? AND state='awaiting_confirmation'",
                (
                    normalized_receipt.outcome,
                    now_iso,
                    now_iso,
                    holder,
                    str(lease_row["lease_id"]),
                    epoch,
                    normalized_receipt.receipt_id,
                    team,
                    runtime,
                    decision_key,
                    normalized_receipt.attempt_id,
                ),
            )
            connection.execute(
                "UPDATE research_dawn_sleep_adoption_attempts SET "
                "state='cancelled', failure_reason=COALESCE(failure_reason, ?), "
                "updated_at=? WHERE team_id=? AND runtime_id=? AND decision_id=? "
                "AND attempt_id=? AND state='recovery_pending'",
                (
                    f"recovery_{normalized_receipt.outcome}",
                    now_iso,
                    team,
                    runtime,
                    decision_key,
                    normalized_receipt.attempt_id,
                ),
            )
            connection.execute(
                "UPDATE research_dawn_sleep_adoptions SET state='cancelled', "
                "updated_at=? WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (now_iso, team, runtime, decision_key),
            )
            connection.execute(
                "DELETE FROM research_dawn_recovery_references "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (team, runtime, decision_key),
            )
            connection.execute(
                "UPDATE research_dawn_runtime_quarantines SET state='cleared', "
                "cleared_at=? WHERE team_id=? AND runtime_id=? "
                "AND state='awaiting_confirmation'",
                (now_iso, team, runtime),
            )
            new_revision = int(runtime_row["revision"]) + 1
            restored_checkpoint_id = (
                str(current_target["checkpoint_id"])
                if restored and current_target is not None
                else runtime_row["current_checkpoint_id"]
            )
            restored_artifact_digest = (
                model_digest
                if restored and model_digest is not None
                else runtime_row["loaded_artifact_digest"]
            )
            connection.execute(
                "UPDATE research_dawn_runtimes SET status='awake', "
                "active_sleep_decision_id=NULL, current_checkpoint_id=?, "
                "loaded_artifact_digest=?, safety_state='ready', "
                "safety_reason=NULL, revision=?, updated_at=? "
                "WHERE team_id=? AND runtime_id=?",
                (
                    restored_checkpoint_id,
                    restored_artifact_digest,
                    new_revision,
                    now_iso,
                    team,
                    runtime,
                ),
            )
            details = {
                "decisionId": decision_key,
                "attemptId": normalized_receipt.attempt_id,
                "outcome": normalized_receipt.outcome,
                "receiptId": normalized_receipt.receipt_id,
                "loadedVersion": current_loaded,
                "runtimeGeneration": int(runtime_row["runtime_generation"]),
                "parameterEpoch": int(runtime_row["parameter_epoch"]),
                "checkpointId": (
                    str(current_target["checkpoint_id"])
                    if restored and current_target is not None
                    else None
                ),
                "checkpointSha256": (
                    str(current_target["checkpoint_sha256"])
                    if restored and current_target is not None
                    else None
                ),
                "artifactDigest": model_digest,
            }
            self._append_history(
                connection,
                team_id=team,
                runtime_id=runtime,
                revision=new_revision,
                event_type="sleep_recovery_confirmed",
                status="awake",
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details=details,
                occurred_at=now_iso,
            )
            self._append_audit(
                connection,
                team_id=team,
                runtime_id=runtime,
                command="confirm_sleep_recovery",
                actor_id=holder,
                holder_id=holder,
                lease_id=str(lease_row["lease_id"]),
                fencing_epoch=epoch,
                details=details,
                occurred_at=now_iso,
            )
            return self._sleep_snapshot_for_decision(
                connection,
                team_id=team,
                runtime_id=runtime,
                decision_id=decision_key,
            )

        if restored:
            assert target_version is not None

            def final_authorize(
                connection: sqlite3.Connection, now_ms: int, now_iso: str
            ) -> None:
                del connection, now_ms, now_iso
                self._authorize_artifact(
                    team_id=team,
                    model_id=model_id,
                    version_id=target_version,
                    artifact_digest=model_digest,
                    require_digest=True,
                )

            with self._artifact_authorization_guard(
                team_id=team,
                model_id=model_id,
                version_id=target_version,
                artifact_digest=model_digest,
            ):
                return self._execute_write(
                    mutate, before_commit=final_authorize
                )
        return self._execute_write(mutate)

    def get_sleep_request(
        self, *, team_id: str, runtime_id: str, decision_id: str
    ) -> DawnSleepRequestSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        decision = _clean_identifier(decision_id, "decision_id", max_length=256)

        def read(connection: sqlite3.Connection) -> DawnSleepRequestSnapshot:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            row = connection.execute(
                "SELECT * FROM research_dawn_sleep_requests "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (team, runtime, decision),
            ).fetchone()
            if row is None:
                raise ResearchDawnNotFoundError("睡眠决议不存在或不属于当前 runtime")
            adoption = self._load_adoption_row(
                connection, team_id=team, runtime_id=runtime, decision_id=decision
            )
            return self._sleep_snapshot(connection, row, adoption)

        return self._execute_read(read)

    def list_sleep_requests(
        self,
        *,
        team_id: str,
        runtime_id: str,
        status: str | None = None,
    ) -> tuple[DawnSleepRequestSnapshot, ...]:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        normalized_status = None
        if status is not None:
            normalized_status = _clean_identifier(status, "status").lower()
            if normalized_status not in {"pending", "adopted", "rejected"}:
                raise ResearchDawnValidationError("status 必须是 pending/adopted/rejected")

        def read(connection: sqlite3.Connection) -> tuple[DawnSleepRequestSnapshot, ...]:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            query = (
                "SELECT * FROM research_dawn_sleep_requests "
                "WHERE team_id=? AND runtime_id=?"
            )
            params: list[Any] = [team, runtime]
            if normalized_status is not None:
                query += " AND status=?"
                params.append(normalized_status)
            query += " ORDER BY created_at, rowid"
            rows = connection.execute(query, tuple(params)).fetchall()
            adoption_rows = connection.execute(
                "SELECT * FROM research_dawn_sleep_adoptions "
                "WHERE team_id=? AND runtime_id=?",
                (team, runtime),
            ).fetchall()
            adoptions = {
                str(item["decision_id"]): item for item in adoption_rows
            }
            return tuple(
                self._sleep_snapshot(
                    connection, row, adoptions.get(str(row["decision_id"]))
                )
                for row in rows
            )

        return self._execute_read(read)

    # ------------------------------------------------------------------
    # 历史与审计只读查询
    # ------------------------------------------------------------------

    def list_runtime_history(
        self,
        *,
        team_id: str,
        runtime_id: str,
        after_sequence: int = 0,
        limit: int = 200,
    ) -> tuple[DawnHistoryEvent, ...]:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        after = _clean_non_negative_int(after_sequence, "after_sequence")
        page_limit = _clean_limit(limit)

        def read(connection: sqlite3.Connection) -> tuple[DawnHistoryEvent, ...]:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            rows = connection.execute(
                "SELECT * FROM research_dawn_runtime_history "
                "WHERE team_id=? AND runtime_id=? AND sequence>? "
                "ORDER BY sequence LIMIT ?",
                (team, runtime, after, page_limit),
            ).fetchall()
            return tuple(self._history_snapshot(row) for row in rows)

        return self._execute_read(read)

    def list_audit_events(
        self,
        *,
        team_id: str,
        runtime_id: str | None = None,
        after_sequence: int = 0,
        limit: int = 200,
    ) -> tuple[DawnAuditEvent, ...]:
        team = _clean_identifier(team_id, "team_id")
        runtime = (
            _clean_identifier(runtime_id, "runtime_id")
            if runtime_id is not None
            else None
        )
        after = _clean_non_negative_int(after_sequence, "after_sequence")
        page_limit = _clean_limit(limit)

        def read(connection: sqlite3.Connection) -> tuple[DawnAuditEvent, ...]:
            if runtime is not None:
                self._load_runtime(connection, team_id=team, runtime_id=runtime)
                rows = connection.execute(
                    "SELECT * FROM research_dawn_runtime_audit "
                    "WHERE team_id=? AND runtime_id=? AND sequence>? "
                    "ORDER BY sequence LIMIT ?",
                    (team, runtime, after, page_limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM research_dawn_runtime_audit "
                    "WHERE team_id=? AND sequence>? "
                    "ORDER BY sequence LIMIT ?",
                    (team, after, page_limit),
                ).fetchall()
            return tuple(self._audit_snapshot(row) for row in rows)

        return self._execute_read(read)
