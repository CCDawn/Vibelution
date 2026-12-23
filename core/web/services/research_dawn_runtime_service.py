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
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
MAX_EVENT_PAGE_SIZE = 500
MAX_SEMANTIC_BYTES = 16_384
MAX_SEMANTIC_SCALARS = 128
MAX_SEMANTIC_DEPTH = 6
MAX_SEMANTIC_STRING = 2048
MAX_MANIFEST_BYTES = 65_536
MAX_INT64 = 2**63 - 1
MAX_ISO_TIME_MS = 253_402_300_799_000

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
    resolved_at: str | None
    resolved_holder_id: str | None
    resolved_fencing_epoch: int | None
    resolution_checkpoint_id: str | None
    new_runtime_generation: int | None
    new_parameter_epoch: int | None
    reason: str | None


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
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.runtime_id = runtime_id
        self.fencing_epoch = fencing_epoch
        self.current_epoch = current_epoch
        self.end_reason = end_reason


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


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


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
    unknown = sorted(set(raw) - required)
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
    )


def _manifest_digest(manifest: DawnCheckpointManifest) -> str:
    compatibility = manifest.compatibility_manifest
    if not isinstance(compatibility, DawnCompatibilityManifest):
        compatibility = _normalize_manifest(compatibility, "compatibility_manifest")
    return _sha256_text(
        _canonical_json(
            {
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
        )
    )


_SCHEMA_STATEMENTS: list[str] = [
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

_REQUIRED_TABLES = frozenset(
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


class ResearchDawnRuntimeService:
    """SQLite 持久化的 Dawn 常驻运行时控制面服务。"""

    def __init__(
        self,
        database_path: str | Path,
        checkpoint_root: str | Path,
        *,
        clock: Callable[[], datetime] | None = None,
        busy_timeout_ms: int = 10_000,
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
        raw_checkpoint_root = Path(checkpoint_root)
        if raw_checkpoint_root.exists() and not raw_checkpoint_root.is_dir():
            raise ResearchDawnValidationError("checkpoint_root 必须是目录路径")
        try:
            self.database_path.parent.mkdir(parents=True, exist_ok=True)
            raw_checkpoint_root.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise ResearchDawnStorageError(f"无法创建运行时存储目录: {error}") from error
        self.checkpoint_root = raw_checkpoint_root.resolve()
        self._closed = False
        self._initialize()

    def close(self) -> None:
        """关闭服务句柄；之后的读写都会拒绝。"""

        self._closed = True

    def __enter__(self) -> ResearchDawnRuntimeService:
        self._assert_open()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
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
                    for statement in _SCHEMA_STATEMENTS:
                        connection.execute(statement)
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
        )

    @staticmethod
    def _sleep_snapshot(row: sqlite3.Row) -> DawnSleepRequestSnapshot:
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
            if stat.S_ISLNK(info.st_mode):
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

    def _verify_checkpoint_file(
        self, *, relative_path: str, sha256: str, size_bytes: int
    ) -> Path:
        path = self._resolve_checkpoint_file(relative_path)
        try:
            actual_size = path.lstat().st_size
        except OSError as error:
            raise ResearchDawnCheckpointError(
                f"读取检查点大小失败: {error}", reason="path_invalid"
            ) from error
        if actual_size != size_bytes:
            raise ResearchDawnCheckpointError(
                f"检查点大小不匹配: 期望 {size_bytes}，实际 {actual_size}",
                reason="size_mismatch",
            )
        digest = hashlib.sha256()
        read_size = 0
        try:
            with path.open("rb") as handle:
                while True:
                    chunk = handle.read(1024 * 1024)
                    if not chunk:
                        break
                    read_size += len(chunk)
                    if read_size > size_bytes:
                        raise ResearchDawnCheckpointError(
                            "检查点读取期间大小增长", reason="size_mismatch"
                        )
                    digest.update(chunk)
        except OSError as error:
            raise ResearchDawnCheckpointError(
                f"读取检查点失败: {error}", reason="path_invalid"
            ) from error
        if read_size != size_bytes:
            raise ResearchDawnCheckpointError(
                "检查点读取期间大小发生变化", reason="size_mismatch"
            )
        actual_sha256 = digest.hexdigest()
        if actual_sha256 != sha256:
            raise ResearchDawnCheckpointError(
                f"检查点 SHA-256 不匹配: 期望 {sha256}，实际 {actual_sha256}",
                reason="hash_mismatch",
            )
        return path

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
                "loaded_manifest_json=?, runtime_generation=?, parameter_epoch=?, "
                "revision=?, updated_at=? WHERE team_id=? AND runtime_id=?",
                (
                    loaded,
                    loaded_manifest_json,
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

        return self._execute_write(mutate)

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

        def read(connection: sqlite3.Connection) -> DawnLeaseSnapshot:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            row = connection.execute(
                "SELECT * FROM research_dawn_leases "
                "WHERE team_id=? AND runtime_id=? AND lease_id=?",
                (team, runtime, lease),
            ).fetchone()
            if row is None:
                raise ResearchDawnNotFoundError("租约不存在或不属于当前 runtime")
            now_ms, _ = self._now_parts()
            return self._lease_snapshot(row, now_ms=now_ms)

        return self._execute_read(read)

    def get_active_lease(
        self, *, team_id: str, runtime_id: str
    ) -> DawnLeaseSnapshot | None:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")

        def read(connection: sqlite3.Connection) -> DawnLeaseSnapshot | None:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            row = connection.execute(
                "SELECT * FROM research_dawn_leases "
                "WHERE team_id=? AND runtime_id=? AND ended_at_ms IS NULL",
                (team, runtime),
            ).fetchone()
            if row is None:
                return None
            now_ms, _ = self._now_parts()
            if now_ms >= int(row["expires_at_ms"]):
                return None
            return self._lease_snapshot(row, now_ms=now_ms)

        return self._execute_read(read)

    def list_leases(
        self, *, team_id: str, runtime_id: str
    ) -> tuple[DawnLeaseSnapshot, ...]:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")

        def read(connection: sqlite3.Connection) -> tuple[DawnLeaseSnapshot, ...]:
            self._load_runtime(connection, team_id=team, runtime_id=runtime)
            rows = connection.execute(
                "SELECT * FROM research_dawn_leases "
                "WHERE team_id=? AND runtime_id=? ORDER BY fencing_epoch",
                (team, runtime),
            ).fetchall()
            now_ms, _ = self._now_parts()
            return tuple(self._lease_snapshot(row, now_ms=now_ms) for row in rows)

        return self._execute_read(read)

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
    ) -> tuple[DawnSequenceRange, ...]:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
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
                "SELECT local_sequence FROM research_dawn_observations "
                "WHERE team_id=? AND runtime_id=? AND holder_id=? "
                "AND local_sequence>=? AND local_sequence<=? "
                "ORDER BY local_sequence",
                (team, runtime, holder, start, end),
            ).fetchall()
            return self._missing_ranges(
                [int(row["local_sequence"]) for row in rows],
                start=start,
                end=end,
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
            sequence_rows = connection.execute(
                "SELECT local_sequence FROM research_dawn_observations "
                "WHERE team_id=? AND runtime_id=? AND holder_id=? "
                "AND local_sequence>? AND local_sequence<=? "
                "ORDER BY local_sequence",
                (team, runtime, holder, after, effective_through),
            ).fetchall()
            missing = self._missing_ranges(
                [int(row["local_sequence"]) for row in sequence_rows],
                start=after + 1,
                end=effective_through,
            )
            observations = tuple(
                self._observation_snapshot(row) for row in page_rows
            )
            next_after = (
                observations[-1].local_sequence if observations else after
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

    def register_checkpoint(
        self,
        *,
        team_id: str,
        runtime_id: str,
        holder_id: str,
        fencing_epoch: int,
        manifest: DawnCheckpointManifest | Mapping[str, Any],
    ) -> DawnCheckpointSnapshot:
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        normalized = _normalize_checkpoint_manifest(manifest)
        compatibility = normalized.compatibility_manifest
        if not isinstance(compatibility, DawnCompatibilityManifest):
            compatibility = _normalize_manifest(
                compatibility, "manifest.compatibility_manifest"
            )
        compatibility_json = self._compatibility_json(compatibility)
        digest = _manifest_digest(normalized)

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
            registered_manifest = _manifest_from_json(
                runtime_row["compatibility_manifest_json"]
            )
            if registered_manifest is None:
                raise ResearchDawnSchemaError("runtime 缺少兼容清单")
            _assert_compatible(registered_manifest, compatibility)
            is_consolidating = str(runtime_row["status"]) == "consolidating"
            existing = connection.execute(
                "SELECT * FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (team, runtime, normalized.checkpoint_id),
            ).fetchone()
            if existing is not None:
                if str(existing["manifest_digest"]) == digest:
                    if is_consolidating and (
                        int(existing["runtime_generation"])
                        <= int(runtime_row["runtime_generation"])
                        or int(existing["parameter_epoch"])
                        <= int(runtime_row["parameter_epoch"])
                    ):
                        raise ResearchDawnSleepError(
                            "睡眠期间不能重放旧 generation/epoch 的检查点登记",
                            reason="stale_checkpoint_for_sleep",
                            runtime_id=runtime,
                            decision_id=(
                                str(runtime_row["active_sleep_decision_id"])
                                if runtime_row["active_sleep_decision_id"] is not None
                                else None
                            ),
                        )
                    self._verify_checkpoint_file(
                        relative_path=normalized.relative_path,
                        sha256=normalized.sha256,
                        size_bytes=normalized.size_bytes,
                    )
                    if is_consolidating:
                        decision_id = str(runtime_row["active_sleep_decision_id"])
                        connection.execute(
                            "INSERT OR IGNORE INTO research_dawn_recovery_references ("
                            "team_id, runtime_id, decision_id, checkpoint_id, "
                            "created_at"
                            ") VALUES (?, ?, ?, ?, ?)",
                            (
                                team,
                                runtime,
                                decision_id,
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
                if (
                    normalized.runtime_generation
                    <= int(runtime_row["runtime_generation"])
                    or normalized.parameter_epoch
                    <= int(runtime_row["parameter_epoch"])
                ):
                    raise ResearchDawnSleepError(
                        "睡眠期间只接受新 generation 与新 parameter_epoch 的检查点",
                        reason="stale_checkpoint_for_sleep",
                        runtime_id=runtime,
                        decision_id=(
                            str(runtime_row["active_sleep_decision_id"])
                            if runtime_row["active_sleep_decision_id"] is not None
                            else None
                        ),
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
            self._verify_checkpoint_file(
                relative_path=normalized.relative_path,
                sha256=normalized.sha256,
                size_bytes=normalized.size_bytes,
            )
            connection.execute(
                "INSERT INTO research_dawn_checkpoints ("
                "team_id, runtime_id, checkpoint_id, relative_path, sha256, "
                "size_bytes, runtime_generation, parameter_epoch, "
                "session_revision, loaded_version, compatibility_manifest_json, "
                "manifest_digest, created_at, created_at_ms, registered_by, "
                "holder_id, lease_id, fencing_epoch"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                ),
            )
            if is_consolidating:
                decision_id = str(runtime_row["active_sleep_decision_id"])
                connection.execute(
                    "INSERT INTO research_dawn_recovery_references ("
                    "team_id, runtime_id, decision_id, checkpoint_id, created_at"
                    ") VALUES (?, ?, ?, ?, ?)",
                    (team, runtime, decision_id, normalized.checkpoint_id, now_iso),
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
                },
                occurred_at=now_iso,
            )
            row = connection.execute(
                "SELECT * FROM research_dawn_checkpoints "
                "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                (team, runtime, normalized.checkpoint_id),
            ).fetchone()
            return self._checkpoint_snapshot(connection, row)

        return self._execute_write(mutate)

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

        connection = self._connect()
        staged: list[tuple[sqlite3.Row, Path, Path]] = []
        deleted_ids: list[str] = []
        kept_items: list[DawnKeptCheckpoint] = []
        orphaned: list[str] = []
        try:
            self._assert_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            now_ms, now_iso = self._now_parts()
            if runtime_filter is not None:
                self._load_runtime(
                    connection, team_id=team, runtime_id=runtime_filter
                )
                runtime_rows = connection.execute(
                    "SELECT * FROM research_dawn_runtimes "
                    "WHERE team_id=? AND runtime_id=?",
                    (team, runtime_filter),
                ).fetchall()
            else:
                runtime_rows = connection.execute(
                    "SELECT * FROM research_dawn_runtimes WHERE team_id=? "
                    "ORDER BY runtime_id",
                    (team,),
                ).fetchall()
            runtimes = {str(row["runtime_id"]): row for row in runtime_rows}
            if not runtimes:
                connection.execute("COMMIT")
                return DawnCheckpointGcResult((), (), ())
            if runtime_filter is not None:
                checkpoint_rows = connection.execute(
                    "SELECT rowid AS registration_order, * "
                    "FROM research_dawn_checkpoints "
                    "WHERE team_id=? AND runtime_id=? "
                    "ORDER BY created_at_ms, rowid",
                    (team, runtime_filter),
                ).fetchall()
            else:
                checkpoint_rows = connection.execute(
                    "SELECT rowid AS registration_order, * "
                    "FROM research_dawn_checkpoints WHERE team_id=? "
                    "ORDER BY runtime_id, created_at_ms, rowid",
                    (team,),
                ).fetchall()
            by_runtime: dict[str, list[sqlite3.Row]] = {}
            for row in checkpoint_rows:
                by_runtime.setdefault(str(row["runtime_id"]), []).append(row)
            candidates: list[sqlite3.Row] = []
            kept_by_runtime: dict[str, int] = {}
            for runtime_id_key, rows in by_runtime.items():
                runtime_row = runtimes[runtime_id_key]
                pins = {
                    str(row["checkpoint_id"])
                    for row in connection.execute(
                        "SELECT checkpoint_id FROM research_dawn_checkpoint_pins "
                        "WHERE team_id=? AND runtime_id=?",
                        (team, runtime_id_key),
                    ).fetchall()
                }
                recovery_refs = {
                    str(row["checkpoint_id"])
                    for row in connection.execute(
                        "SELECT checkpoint_id FROM research_dawn_recovery_references "
                        "WHERE team_id=? AND runtime_id=?",
                        (team, runtime_id_key),
                    ).fetchall()
                }
                keep_ids = {
                    str(row["checkpoint_id"])
                    for row in rows[-keep_latest:]
                }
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
                        candidates.append(row)
            if not candidates:
                connection.execute("COMMIT")
                return DawnCheckpointGcResult((), tuple(kept_items), ())

            candidate_paths: list[tuple[sqlite3.Row, Path]] = []
            for row in candidates:
                try:
                    path = self._verify_checkpoint_file(
                        relative_path=str(row["relative_path"]),
                        sha256=str(row["sha256"]),
                        size_bytes=int(row["size_bytes"]),
                    )
                except ResearchDawnCheckpointError as error:
                    raise ResearchDawnRetentionError(
                        f"GC 候选 {row['checkpoint_id']} 复核失败: {error}",
                        reason="candidate_verification_failed",
                    ) from error
                candidate_paths.append((row, path))

            for row, original_path in candidate_paths:
                temp_path = original_path.with_name(
                    f".{original_path.name}.gc-{uuid.uuid4().hex}.tmp"
                )
                try:
                    os.replace(original_path, temp_path)
                except OSError as error:
                    raise ResearchDawnRetentionError(
                        f"GC 暂存检查点文件失败: {error}", reason="stage_failed"
                    ) from error
                staged.append((row, original_path, temp_path))

            affected_runtimes: set[str] = set()
            for row, original_path, temp_path in staged:
                cursor = connection.execute(
                    "DELETE FROM research_dawn_checkpoints "
                    "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                    (
                        row["team_id"],
                        row["runtime_id"],
                        row["checkpoint_id"],
                    ),
                )
                if cursor.rowcount != 1:
                    raise ResearchDawnRetentionError(
                        "GC 删除检查点清单时未命中唯一记录",
                        reason="delete_conflict",
                    )
                deleted_ids.append(str(row["checkpoint_id"]))
                affected_runtimes.add(str(row["runtime_id"]))
            for runtime_id_key in sorted(affected_runtimes):
                runtime_row = runtimes[runtime_id_key]
                new_revision = int(runtime_row["revision"]) + 1
                connection.execute(
                    "UPDATE research_dawn_runtimes SET revision=?, updated_at=? "
                    "WHERE team_id=? AND runtime_id=?",
                    (new_revision, now_iso, team, runtime_id_key),
                )
                runtime_deleted = [
                    str(row["checkpoint_id"])
                    for row, _, _ in staged
                    if str(row["runtime_id"]) == runtime_id_key
                ]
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
            restore_failures: list[str] = []
            for _, original_path, temp_path in reversed(staged):
                try:
                    os.replace(temp_path, original_path)
                except OSError:
                    restore_failures.append(str(temp_path))
            if restore_failures:
                raise ResearchDawnRetentionError(
                    "GC 失败且无法恢复暂存文件: " + ", ".join(restore_failures),
                    reason="restore_failed",
                ) from error
            if isinstance(error, ResearchDawnRuntimeError):
                raise
            raise ResearchDawnRetentionError(
                f"GC 事务失败: {error}", reason="gc_failed"
            ) from error
        finally:
            connection.close()

        for _, _, temp_path in staged:
            try:
                temp_path.unlink()
            except OSError:
                orphaned.append(str(temp_path))
        return DawnCheckpointGcResult(
            deleted_checkpoint_ids=tuple(deleted_ids),
            kept=tuple(kept_items),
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
                    return self._sleep_snapshot(existing)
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
            return self._sleep_snapshot(row)

        return self._execute_write(mutate)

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
        team = _clean_identifier(team_id, "team_id")
        runtime = _clean_identifier(runtime_id, "runtime_id")
        holder = _clean_identifier(holder_id, "holder_id", max_length=256)
        epoch = _clean_positive_int(fencing_epoch, "fencing_epoch")
        decision_key = _clean_identifier(decision_id, "decision_id", max_length=256)
        normalized_decision = _clean_identifier(decision, "decision").lower()
        if normalized_decision not in {"adopted", "rejected"}:
            raise ResearchDawnValidationError("decision 必须是 adopted 或 rejected")
        normalized_checkpoint = (
            _clean_identifier(checkpoint_id, "checkpoint_id")
            if checkpoint_id is not None
            else None
        )
        new_generation = (
            _clean_positive_int(new_runtime_generation, "new_runtime_generation")
            if new_runtime_generation is not None
            else None
        )
        new_epoch = (
            _clean_positive_int(new_parameter_epoch, "new_parameter_epoch")
            if new_parameter_epoch is not None
            else None
        )
        normalized_reason = _clean_optional_text(reason, "reason")
        if normalized_decision == "adopted":
            if (
                normalized_checkpoint is None
                or new_generation is None
                or new_epoch is None
            ):
                raise ResearchDawnValidationError(
                    "adopted 决议必须提供 checkpoint_id、新 generation 与新 parameter_epoch"
                )
        elif any(
            value is not None
            for value in (normalized_checkpoint, new_generation, new_epoch)
        ):
            raise ResearchDawnValidationError(
                "rejected 决议不能携带 adopted 检查点或新 epoch"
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
                command="resolve_sleep",
                allow_consolidating=True,
            )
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
            sleep_row = connection.execute(
                "SELECT * FROM research_dawn_sleep_requests "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (team, runtime, decision_key),
            ).fetchone()
            if sleep_row is None:
                raise ResearchDawnSleepError(
                    "睡眠决议不存在",
                    reason="decision_not_found",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            if str(sleep_row["status"]) != "pending":
                raise ResearchDawnSleepError(
                    f"睡眠决议已结束: {sleep_row['status']}",
                    reason="already_resolved",
                    runtime_id=runtime,
                    decision_id=decision_key,
                )
            new_revision = int(runtime_row["revision"]) + 1
            if normalized_decision == "rejected":
                final_reason = normalized_reason or "rejected"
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
                connection.execute(
                    "DELETE FROM research_dawn_recovery_references "
                    "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                    (team, runtime, decision_key),
                )
                connection.execute(
                    "UPDATE research_dawn_runtimes SET status='awake', "
                    "active_sleep_decision_id=NULL, revision=?, updated_at=? "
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
            else:
                checkpoint_row = connection.execute(
                    "SELECT * FROM research_dawn_checkpoints "
                    "WHERE team_id=? AND runtime_id=? AND checkpoint_id=?",
                    (team, runtime, normalized_checkpoint),
                ).fetchone()
                if checkpoint_row is None:
                    raise ResearchDawnSleepError(
                        "adopted 决议引用的 checkpoint 不存在",
                        reason="checkpoint_not_found",
                        runtime_id=runtime,
                        decision_id=decision_key,
                    )
                reference = connection.execute(
                    "SELECT 1 FROM research_dawn_recovery_references "
                    "WHERE team_id=? AND runtime_id=? AND decision_id=? "
                    "AND checkpoint_id=?",
                    (team, runtime, decision_key, normalized_checkpoint),
                ).fetchone()
                if reference is None:
                    raise ResearchDawnSleepError(
                        "checkpoint 未关联到当前未完成恢复",
                        reason="checkpoint_not_associated",
                        runtime_id=runtime,
                        decision_id=decision_key,
                    )
                if (
                    int(checkpoint_row["runtime_generation"]) != new_generation
                    or int(checkpoint_row["parameter_epoch"]) != new_epoch
                ):
                    raise ResearchDawnSleepError(
                        "决议给出的 generation/parameter_epoch 与检查点不一致",
                        reason="checkpoint_state_mismatch",
                        runtime_id=runtime,
                        decision_id=decision_key,
                    )
                if (
                    new_generation <= int(runtime_row["runtime_generation"])
                    or new_epoch <= int(runtime_row["parameter_epoch"])
                ):
                    raise ResearchDawnSleepError(
                        "adopted 的 generation 与 parameter_epoch 必须严格增长",
                        reason="stale_parameter_epoch",
                        runtime_id=runtime,
                        decision_id=decision_key,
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
                self._verify_checkpoint_file(
                    relative_path=str(checkpoint_row["relative_path"]),
                    sha256=str(checkpoint_row["sha256"]),
                    size_bytes=int(checkpoint_row["size_bytes"]),
                )
                checkpoint_manifest_json = self._compatibility_json(
                    checkpoint_manifest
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
                        normalized_checkpoint,
                        new_generation,
                        new_epoch,
                        normalized_reason,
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
                connection.execute(
                    "UPDATE research_dawn_runtimes SET loaded_version=?, "
                    "loaded_manifest_json=?, runtime_generation=?, "
                    "parameter_epoch=?, status='awake', "
                    "active_sleep_decision_id=NULL, current_checkpoint_id=?, "
                    "revision=?, updated_at=? "
                    "WHERE team_id=? AND runtime_id=?",
                    (
                        checkpoint_row["loaded_version"],
                        checkpoint_manifest_json,
                        new_generation,
                        new_epoch,
                        normalized_checkpoint,
                        new_revision,
                        now_iso,
                        team,
                        runtime,
                    ),
                )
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
                    details={
                        "decisionId": decision_key,
                        "checkpointId": normalized_checkpoint,
                        "loadedVersion": str(checkpoint_row["loaded_version"]),
                        "runtimeGeneration": new_generation,
                        "parameterEpoch": new_epoch,
                    },
                    occurred_at=now_iso,
                )
                self._append_audit(
                    connection,
                    team_id=team,
                    runtime_id=runtime,
                    command="resolve_sleep_adopted",
                    actor_id=holder,
                    holder_id=holder,
                    lease_id=str(lease_row["lease_id"]),
                    fencing_epoch=epoch,
                    details={
                        "decisionId": decision_key,
                        "checkpointId": normalized_checkpoint,
                        "loadedVersion": str(checkpoint_row["loaded_version"]),
                        "runtimeGeneration": new_generation,
                        "parameterEpoch": new_epoch,
                    },
                    occurred_at=now_iso,
                )
            updated_sleep = connection.execute(
                "SELECT * FROM research_dawn_sleep_requests "
                "WHERE team_id=? AND runtime_id=? AND decision_id=?",
                (team, runtime, decision_key),
            ).fetchone()
            return self._sleep_snapshot(updated_sleep)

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
            return self._sleep_snapshot(row)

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
            return tuple(self._sleep_snapshot(row) for row in rows)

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
