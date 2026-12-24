"""Dawn 有界自主科研循环协调服务。

本模块只复用现有 R1 科研账本与 R3 批处理公开接口：

* 验证本地输入资产与仅提案授权，再以原生 proposer 角色登记实验规格；
* 以确定性 armId 和 R1 幂等键防重放，多臂可并发登记，进程重启后继续复跑；
* 读取 R1 审批、评审、否决与完成状态，并可只读合并 R3 批处理作业失败状态；
* 输出明确的下一步行动和待办，不自动审批、租卡、付费、训练、晋级或编造结果；
* 只读取 R1 event/outbox 进度，不建立第二套持久化账本，也不自动确认发件箱。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import stat
from collections import Counter
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from core.web.services.research_batch_service import (
    SCHEMA_VERSION as BATCH_SCHEMA_VERSION,
)
from core.web.services.research_ledger_service import (
    SCHEMA_VERSION as LEDGER_SCHEMA_VERSION,
)
from core.web.services.research_ledger_service import (
    Actor,
    ResearchLedgerError,
    ResearchLedgerIdempotencyConflictError,
    ResearchLedgerIllegalTransitionError,
    ResearchLedgerPermissionError,
    ResearchLedgerRevisionConflictError,
    ResearchLedgerService,
    ResearchLedgerValidationError,
    Role,
)

SCHEMA_VERSION = 1
RESERVED_SPEC_KEY = "researchDawnCycle"
AUTHORIZATION_SCOPE = "proposal_only"
MAX_ARMS = 16
MAX_WORKERS = 16
MAX_INPUT_BYTES = 2 * 1024 * 1024
MAX_ASSETS_PER_ARM = 64
MAX_SPEC_CHARS = 262_144
MAX_OUTBOX_REPORT = 100
MAX_JOBS_REPORTED = 20
MAX_BATCH_SCAN_PAGES = 20
_HASH_CHUNK = 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PROPOSER_ROLES = frozenset({Role.RESEARCH_MENTOR.value, Role.RESEARCH_ASSISTANT.value})

_MANIFEST_KEYS = frozenset(
    {"schemaVersion", "teamId", "projectId", "roundId", "actor", "arms"}
)
_ACTOR_KEYS = frozenset({"actorId", "role"})
_ARM_KEYS = frozenset({"schemaVersion", "armId", "title", "spec", "readiness"})
_READINESS_KEYS = frozenset({"assets", "authorization"})
_ASSET_KEYS = frozenset({"assetId", "kind", "path", "sha256", "sizeBytes"})
_AUTHORIZATION_KEYS = frozenset(
    {"proposalAuthorized", "scope", "authorizedBy", "reference"}
)
_TERMINAL_EXPERIMENT_STATUSES = frozenset({"accepted", "rejected"})
_SAFETY_BOUNDARIES = {
    "proposalOnly": True,
    "automaticApproval": False,
    "automaticExecution": False,
    "automaticRental": False,
    "automaticPayment": False,
    "automaticTraining": False,
    "automaticPromotion": False,
    "syntheticResults": False,
    "acknowledgesOutbox": False,
}


class ResearchDawnCycleError(Exception):
    """有界科研循环的显式错误。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "research_dawn_cycle_error",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})


class ResearchDawnCycleValidationError(ResearchDawnCycleError):
    """输入或作用域不符合有界科研循环契约。"""


@dataclass(frozen=True, slots=True)
class CycleArmInput:
    """单个待处理实验臂及其相对资产路径的基准目录。"""

    payload: Mapping[str, Any]
    base_dir: Path


@dataclass(frozen=True, slots=True)
class CycleRequest:
    """一次有界科研推进的已验证结构输入。"""

    team_id: str
    project_id: str
    round_id: str
    actor: Actor
    arms: tuple[CycleArmInput, ...]
    source: str = ""


def _clean_identifier(value: Any, field: str, *, max_length: int = 128) -> str:
    if not isinstance(value, str):
        raise ResearchDawnCycleValidationError(
            f"{field} 必须是字符串", code="invalid_identifier"
        )
    normalized = value.strip()
    if not normalized:
        raise ResearchDawnCycleValidationError(
            f"{field} 不能为空", code="invalid_identifier"
        )
    if len(normalized) > max_length:
        raise ResearchDawnCycleValidationError(
            f"{field} 超过长度上限 {max_length}", code="invalid_identifier"
        )
    return normalized


def _canonicalize(value: Any, *, path: str = "value") -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return str(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ResearchDawnCycleValidationError(
                f"{path} 不能包含 NaN 或 Infinity", code="invalid_json_value"
            )
        return value
    if isinstance(value, (list, tuple)):
        return [
            _canonicalize(item, path=f"{path}[{index}]")
            for index, item in enumerate(value)
        ]
    if isinstance(value, Mapping):
        normalized: dict[str, Any] = {}
        for key in value:
            if not isinstance(key, str):
                raise ResearchDawnCycleValidationError(
                    f"{path} 含非字符串对象键", code="invalid_json_value"
                )
        for key in sorted(value):
            normalized[key] = _canonicalize(value[key], path=f"{path}.{key}")
        return normalized
    raise ResearchDawnCycleValidationError(
        f"{path} 含不支持的 JSON 值类型: {type(value).__name__}",
        code="invalid_json_value",
    )


def _canonical_json(value: Any) -> str:
    return json.dumps(
        _canonicalize(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _sha256_canonical(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _looks_remote_path(raw: str) -> bool:
    value = raw.strip()
    return value.startswith(("\\\\", "//"))


def _reject_symlink_components(path: Path, *, field: str, code: str) -> None:
    current = Path(os.path.abspath(str(path)))
    while True:
        try:
            info = current.lstat()
        except FileNotFoundError:
            info = None
        except OSError as error:
            raise ResearchDawnCycleValidationError(
                f"{field} 不存在或不可访问", code=code
            ) from error
        is_junction = bool(hasattr(current, "is_junction") and current.is_junction())
        if info is not None and (stat.S_ISLNK(info.st_mode) or is_junction):
            raise ResearchDawnCycleValidationError(
                f"{field} 不接受符号链接或目录联接", code=code
            )
        parent = current.parent
        if parent == current:
            return
        current = parent


def _resolve_local_file(
    raw_path: str,
    *,
    base_dir: Path | None,
    field: str,
    code: str,
) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ResearchDawnCycleValidationError(f"{field} 不能为空", code=code)
    if "\x00" in raw_path or _looks_remote_path(raw_path):
        raise ResearchDawnCycleValidationError(f"{field} 必须是本地路径", code=code)
    candidate = Path(raw_path.strip())
    if not candidate.is_absolute():
        candidate = (base_dir or Path.cwd()) / candidate
    _reject_symlink_components(candidate, field=field, code=code)
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as error:
        raise ResearchDawnCycleValidationError(
            f"{field} 不存在或不可访问", code=code
        ) from error
    resolved_text = str(resolved)
    resolved_drive = getattr(resolved, "drive", "") or ""
    if (
        _looks_remote_path(resolved_text)
        or resolved_drive.startswith("\\\\")
        or not resolved.is_file()
    ):
        raise ResearchDawnCycleValidationError(f"{field} 必须是本地常规文件", code=code)
    return resolved


def _resolve_local_dir(
    raw_path: str,
    *,
    base_dir: Path | None,
    field: str,
    code: str,
) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ResearchDawnCycleValidationError(f"{field} 不能为空", code=code)
    if "\x00" in raw_path or _looks_remote_path(raw_path):
        raise ResearchDawnCycleValidationError(f"{field} 必须是本地目录", code=code)
    candidate = Path(raw_path.strip())
    if not candidate.is_absolute():
        candidate = (base_dir or Path.cwd()) / candidate
    _reject_symlink_components(candidate, field=field, code=code)
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as error:
        raise ResearchDawnCycleValidationError(
            f"{field} 不存在或不可访问", code=code
        ) from error
    resolved_drive = getattr(resolved, "drive", "") or ""
    if (
        _looks_remote_path(str(resolved))
        or resolved_drive.startswith("\\\\")
        or not resolved.is_dir()
    ):
        raise ResearchDawnCycleValidationError(f"{field} 必须是本地常规目录", code=code)
    return resolved


def resolve_existing_local_file(raw_path: str | Path, *, field: str = "path") -> Path:
    """解析既有本地常规文件，供 CLI 在构造服务前阻止隐式建库。"""

    return _resolve_local_file(
        str(raw_path), base_dir=None, field=field, code="local_file_unavailable"
    )


def resolve_existing_local_dir(raw_path: str | Path, *, field: str = "path") -> Path:
    """解析既有本地常规目录，拒绝远程路径与符号链接。"""

    return _resolve_local_dir(
        str(raw_path), base_dir=None, field=field, code="local_dir_unavailable"
    )


def _json_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate_json_key:{key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"invalid_json_constant:{value}")


def load_json_file(
    path: str | Path,
    *,
    base_dir: Path | None = None,
    field: str = "input",
    max_bytes: int = MAX_INPUT_BYTES,
) -> tuple[Any, Path]:
    """加载严格 UTF-8 JSON：拒绝重复键、NaN/Infinity 与超限文件。"""

    resolved = _resolve_local_file(
        str(path), base_dir=base_dir, field=field, code="input_file_unavailable"
    )
    try:
        size = resolved.stat().st_size
    except OSError as error:
        raise ResearchDawnCycleValidationError(
            f"{field} 无法读取", code="input_file_unavailable"
        ) from error
    if size > max_bytes:
        raise ResearchDawnCycleValidationError(
            f"{field} 超过大小上限 {max_bytes} 字节", code="input_too_large"
        )
    try:
        raw = resolved.read_bytes()
        if len(raw) > max_bytes:
            raise ResearchDawnCycleValidationError(
                f"{field} 超过大小上限 {max_bytes} 字节", code="input_too_large"
            )
        text = raw.decode("utf-8")
        value = json.loads(
            text,
            object_pairs_hook=_json_object_pairs,
            parse_constant=_reject_json_constant,
        )
    except ResearchDawnCycleValidationError:
        raise
    except UnicodeDecodeError as error:
        raise ResearchDawnCycleValidationError(
            f"{field} 必须是 UTF-8 编码", code="input_utf8_invalid"
        ) from error
    except (json.JSONDecodeError, ValueError) as error:
        raise ResearchDawnCycleValidationError(
            f"{field} 不是严格 JSON: {error}", code="input_json_invalid"
        ) from error
    except OSError as error:
        raise ResearchDawnCycleValidationError(
            f"{field} 无法读取", code="input_file_unavailable"
        ) from error
    return value, resolved


def _resolve_role(value: Any) -> str:
    if not isinstance(value, str):
        raise ResearchDawnCycleValidationError(
            "role 必须是字符串", code="proposer_role_required"
        )
    normalized = value.strip().lower()
    if normalized not in PROPOSER_ROLES:
        raise ResearchDawnCycleValidationError(
            "role 只能是 research_assistant 或 research_mentor",
            code="proposer_role_required",
            details={"allowedRoles": sorted(PROPOSER_ROLES)},
        )
    return normalized


def _resolve_actor(actor_id: Any, role: Any) -> Actor:
    normalized_actor = _clean_identifier(actor_id, "actorId")
    normalized_role = _resolve_role(role)
    return Actor(normalized_actor, Role(normalized_role))


def _validate_keys(
    value: Mapping[str, Any], allowed: frozenset[str], *, field: str
) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ResearchDawnCycleValidationError(
            f"{field} 含未知字段: {unknown}",
            code="input_schema_invalid",
            details={"unknownFields": unknown},
        )


def _merge_scope_field(
    raw: Mapping[str, Any], key: str, override: Any, *, field: str
) -> str:
    has_raw = key in raw and raw[key] is not None
    raw_value = raw.get(key)
    if has_raw:
        raw_clean = _clean_identifier(raw_value, field)
    else:
        raw_clean = None
    if override is not None:
        override_clean = _clean_identifier(override, field)
        if raw_clean is not None and raw_clean != override_clean:
            raise ResearchDawnCycleValidationError(
                f"命令行与输入的 {field} 不一致",
                code="conflicting_scope_override",
                details={"field": field},
            )
        return override_clean
    if raw_clean is None:
        raise ResearchDawnCycleValidationError(
            f"缺少 {field}", code="missing_scope_field", details={"field": field}
        )
    return raw_clean


def _extract_arm_id(arm: Any, *, index: int) -> str:
    if not isinstance(arm, Mapping):
        raise ResearchDawnCycleValidationError(
            f"arms[{index}] 必须是对象", code="input_schema_invalid"
        )
    return _clean_identifier(arm.get("armId"), f"arms[{index}].armId")


def load_manifest(
    path: str | Path,
    *,
    team_id: str | None = None,
    project_id: str | None = None,
    round_id: str | None = None,
    actor_id: str | None = None,
    role: str | None = None,
) -> CycleRequest:
    """加载多臂 manifest；命令行字段可补齐缺失项，冲突则拒绝。"""

    raw, resolved = load_json_file(path, field="manifest")
    if not isinstance(raw, Mapping):
        raise ResearchDawnCycleValidationError(
            "manifest 顶层必须是对象", code="input_schema_invalid"
        )
    _validate_keys(raw, _MANIFEST_KEYS, field="manifest")
    schema = raw.get("schemaVersion")
    if isinstance(schema, bool) or schema != SCHEMA_VERSION:
        raise ResearchDawnCycleValidationError(
            f"schemaVersion 必须是 {SCHEMA_VERSION}", code="unsupported_schema"
        )
    resolved_team = _merge_scope_field(raw, "teamId", team_id, field="teamId")
    resolved_project = _merge_scope_field(
        raw, "projectId", project_id, field="projectId"
    )
    resolved_round = _merge_scope_field(raw, "roundId", round_id, field="roundId")
    raw_actor = raw.get("actor") or {}
    if not isinstance(raw_actor, Mapping):
        raise ResearchDawnCycleValidationError(
            "actor 必须是对象", code="input_schema_invalid"
        )
    _validate_keys(raw_actor, _ACTOR_KEYS, field="actor")
    resolved_actor_id = _merge_scope_field(
        raw_actor, "actorId", actor_id, field="actorId"
    )
    raw_role = raw_actor.get("role")
    if (
        raw_role is not None
        and role is not None
        and _resolve_role(raw_role) != _resolve_role(role)
    ):
        raise ResearchDawnCycleValidationError(
            "命令行与输入的 role 不一致",
            code="conflicting_scope_override",
            details={"field": "role"},
        )
    resolved_role = role if role is not None else raw_role
    if resolved_role is None:
        raise ResearchDawnCycleValidationError(
            "缺少 role", code="missing_scope_field", details={"field": "role"}
        )
    actor = _resolve_actor(resolved_actor_id, resolved_role)
    raw_arms = raw.get("arms")
    if not isinstance(raw_arms, list) or not raw_arms:
        raise ResearchDawnCycleValidationError(
            "arms 必须是非空数组", code="input_schema_invalid"
        )
    if len(raw_arms) > MAX_ARMS:
        raise ResearchDawnCycleValidationError(
            f"arms 数量不能超过 {MAX_ARMS}", code="arms_limit_exceeded"
        )
    arm_inputs: list[CycleArmInput] = []
    seen: set[str] = set()
    for index, arm in enumerate(raw_arms):
        arm_id = _extract_arm_id(arm, index=index)
        if arm_id in seen:
            raise ResearchDawnCycleValidationError(
                f"armId 重复: {arm_id}", code="arm_id_duplicate"
            )
        seen.add(arm_id)
        arm_inputs.append(CycleArmInput(payload=arm, base_dir=resolved.parent))
    return CycleRequest(
        team_id=resolved_team,
        project_id=resolved_project,
        round_id=resolved_round,
        actor=actor,
        arms=tuple(arm_inputs),
        source=resolved.name,
    )


def load_spec_file_request(
    spec_files: Sequence[str | Path],
    *,
    team_id: str,
    project_id: str,
    round_id: str,
    actor_id: str,
    role: str,
) -> CycleRequest:
    """从命令行作用域与多个独立规格 JSON 文件构造请求。"""

    if not spec_files:
        raise ResearchDawnCycleValidationError(
            "至少需要一个规格 JSON 文件", code="missing_spec_file"
        )
    if len(spec_files) > MAX_ARMS:
        raise ResearchDawnCycleValidationError(
            f"规格文件数量不能超过 {MAX_ARMS}", code="arms_limit_exceeded"
        )
    resolved_team = _clean_identifier(team_id, "teamId")
    resolved_project = _clean_identifier(project_id, "projectId")
    resolved_round = _clean_identifier(round_id, "roundId")
    actor = _resolve_actor(actor_id, role)
    arm_inputs: list[CycleArmInput] = []
    seen: set[str] = set()
    for index, raw_path in enumerate(spec_files):
        raw, resolved = load_json_file(raw_path, field=f"specFile[{index}]")
        if not isinstance(raw, Mapping):
            raise ResearchDawnCycleValidationError(
                f"specFile[{index}] 顶层必须是对象", code="input_schema_invalid"
            )
        schema = raw.get("schemaVersion")
        if isinstance(schema, bool) or schema != SCHEMA_VERSION:
            raise ResearchDawnCycleValidationError(
                f"specFile[{index}].schemaVersion 必须是 {SCHEMA_VERSION}",
                code="unsupported_schema",
            )
        arm_id = _extract_arm_id(raw, index=index)
        if arm_id in seen:
            raise ResearchDawnCycleValidationError(
                f"armId 重复: {arm_id}", code="arm_id_duplicate"
            )
        seen.add(arm_id)
        arm_inputs.append(CycleArmInput(payload=raw, base_dir=resolved.parent))
    return CycleRequest(
        team_id=resolved_team,
        project_id=resolved_project,
        round_id=resolved_round,
        actor=actor,
        arms=tuple(arm_inputs),
        source="spec-files",
    )


def open_existing_ledger(
    database_path: str | Path, *, busy_timeout_ms: int = 30_000
) -> ResearchLedgerService:
    """打开显式既有 R1 账本文件，绝不在 CLI 路径上初始化空文件或生产库。"""

    resolved = resolve_existing_local_file(database_path, field="ledgerDb")
    uri_path = quote(resolved.as_posix(), safe="/:")
    try:
        connection = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True, timeout=5.0)
        try:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            names = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_schema "
                    "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            }
        finally:
            connection.close()
    except sqlite3.Error as error:
        raise ResearchDawnCycleError(
            "无法以只读方式验证 R1 科研账本", code="ledger_db_unavailable"
        ) from error
    required = {
        "research_projects",
        "research_rounds",
        "experiment_specs",
        "ledger_events",
        "outbox_messages",
        "idempotency_records",
    }
    if version != LEDGER_SCHEMA_VERSION or not required.issubset(names):
        raise ResearchDawnCycleError(
            "既有文件不是当前支持的 R1 科研账本，拒绝隐式初始化",
            code="ledger_db_schema_unsupported",
        )
    return ResearchLedgerService(resolved, busy_timeout_ms=busy_timeout_ms)


class ReadOnlyBatchJobReader:
    """以 SQLite 只读连接读取既有 R3 作业状态，供有界循环汇总失败信息。

    该适配器不构造 ``ResearchBatchService``，因此不会创建或初始化批处理库，
    也不会认领、完成、取消或改写任何作业。它只读取状态与失败回执字段，
    返回与 R3 ``list_jobs`` 相同的分页顺序和最小快照形状。
    """

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = resolve_existing_local_file(database_path, field="batchDb")
        self._verify_schema()

    def _connect(self) -> sqlite3.Connection:
        uri_path = quote(self.database_path.as_posix(), safe="/:")
        try:
            connection = sqlite3.connect(
                f"file:{uri_path}?mode=ro", uri=True, timeout=5.0
            )
        except sqlite3.Error as error:
            raise ResearchDawnCycleError(
                "无法以只读方式打开 R3 批处理库", code="batch_db_unavailable"
            ) from error
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA query_only=ON")
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def _verify_schema(self) -> None:
        connection = self._connect()
        try:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version != BATCH_SCHEMA_VERSION:
                raise ResearchDawnCycleError(
                    f"不支持的 R3 批处理库模式版本 {version}",
                    code="batch_db_schema_unsupported",
                )
            table = connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' "
                "AND name='research_batch_jobs'"
            ).fetchone()
            if table is None:
                raise ResearchDawnCycleError(
                    "批处理库缺少 research_batch_jobs 表",
                    code="batch_db_schema_unsupported",
                )
        except ResearchDawnCycleError:
            raise
        except sqlite3.Error as error:
            raise ResearchDawnCycleError(
                "无法验证 R3 批处理库模式", code="batch_db_schema_unsupported"
            ) from error
        finally:
            connection.close()

    def list_jobs(
        self,
        *,
        team_id: str,
        status: str | None = None,
        limit: int = 100,
        after_job_id: str | None = None,
    ) -> list[dict[str, Any]]:
        team = _clean_identifier(team_id, "team_id")
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= 500
        ):
            raise ResearchDawnCycleValidationError(
                "limit 必须在 1 到 500 之间", code="invalid_job_limit"
            )
        if status is not None and status not in {
            "queued",
            "running",
            "succeeded",
            "failed",
            "cancelled",
        }:
            raise ResearchDawnCycleValidationError(
                "R3 作业状态不合法", code="invalid_job_status"
            )
        columns = (
            "team_id, job_id, experiment_id, experiment_revision, status, revision, "
            "attempt_count, failure_code, failure_reason, created_at, updated_at, "
            "ledger_start_status, ledger_start_event_id, ledger_start_error, "
            "ledger_submit_status, ledger_submit_event_id, ledger_submit_error"
        )
        connection = self._connect()
        try:
            clauses = ["team_id=?"]
            params: list[Any] = [team]
            if status is not None:
                clauses.append("status=?")
                params.append(status)
            if after_job_id is not None:
                cursor = _clean_identifier(after_job_id, "afterJobId")
                anchor = connection.execute(
                    "SELECT created_at FROM research_batch_jobs "
                    "WHERE team_id=? AND job_id=?",
                    (team, cursor),
                ).fetchone()
                if anchor is None:
                    raise ResearchDawnCycleError(
                        "批处理分页游标作业不存在", code="batch_job_cursor_not_found"
                    )
                clauses.append("(created_at>? OR (created_at=? AND job_id>?))")
                params.extend([anchor["created_at"], anchor["created_at"], cursor])
            params.append(limit)
            rows = connection.execute(
                f"SELECT {columns} FROM research_batch_jobs "
                f"WHERE {' AND '.join(clauses)} "
                "ORDER BY created_at ASC, job_id ASC LIMIT ?",
                tuple(params),
            ).fetchall()
        except ResearchDawnCycleError:
            raise
        except sqlite3.Error as error:
            raise ResearchDawnCycleError(
                "读取 R3 批处理作业失败", code="batch_read_failed"
            ) from error
        finally:
            connection.close()
        return [
            {
                "teamId": row["team_id"],
                "jobId": row["job_id"],
                "experimentId": row["experiment_id"],
                "experimentRevision": int(row["experiment_revision"]),
                "status": row["status"],
                "revision": int(row["revision"]),
                "attemptCount": int(row["attempt_count"]),
                "failureCode": row["failure_code"],
                "failureReason": row["failure_reason"],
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
            for row in rows
        ]


def open_existing_batch_jobs(database_path: str | Path) -> ReadOnlyBatchJobReader:
    """打开既有 R3 库的只读作业视图，绝不创建数据库或构造写服务。"""

    return ReadOnlyBatchJobReader(database_path)


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _verify_assets(
    raw_assets: Any,
    *,
    base_dir: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    blockers: list[dict[str, Any]] = []
    if not isinstance(raw_assets, list):
        return [], [{"code": "assets_invalid", "detail": "readiness.assets 必须是数组"}]
    if not raw_assets:
        return [], [{"code": "assets_missing", "detail": "至少需要一个已验证资产"}]
    if len(raw_assets) > MAX_ASSETS_PER_ARM:
        return [], [
            {
                "code": "assets_limit_exceeded",
                "detail": f"资产数量不能超过 {MAX_ASSETS_PER_ARM}",
            }
        ]
    verified: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(raw_assets):
        if not isinstance(raw, Mapping):
            blockers.append(
                {
                    "code": "asset_invalid",
                    "detail": f"assets[{index}] 必须是对象",
                }
            )
            continue
        unknown = sorted(set(raw) - _ASSET_KEYS)
        if unknown:
            blockers.append(
                {
                    "code": "asset_invalid",
                    "detail": f"assets[{index}] 含未知字段: {unknown}",
                }
            )
            continue
        try:
            asset_id = _clean_identifier(raw.get("assetId"), f"assets[{index}].assetId")
            kind = _clean_identifier(raw.get("kind"), f"assets[{index}].kind")
        except ResearchDawnCycleValidationError as error:
            blockers.append({"code": "asset_invalid", "detail": str(error)})
            continue
        if asset_id in seen_ids:
            blockers.append(
                {
                    "code": "asset_id_duplicate",
                    "assetId": asset_id,
                    "detail": "同一实验臂内 assetId 重复",
                }
            )
            continue
        seen_ids.add(asset_id)
        expected_sha = raw.get("sha256")
        if not isinstance(expected_sha, str) or not _SHA256_RE.fullmatch(expected_sha):
            blockers.append(
                {
                    "code": "asset_digest_invalid",
                    "assetId": asset_id,
                    "detail": "sha256 必须是 64 位小写十六进制",
                }
            )
            continue
        declared_size = raw.get("sizeBytes")
        if declared_size is not None and (
            isinstance(declared_size, bool)
            or not isinstance(declared_size, int)
            or declared_size < 0
        ):
            blockers.append(
                {
                    "code": "asset_size_invalid",
                    "assetId": asset_id,
                    "detail": "sizeBytes 必须是非负整数",
                }
            )
            continue
        try:
            asset_path = _resolve_local_file(
                raw.get("path"),
                base_dir=base_dir,
                field=f"assets[{index}].path",
                code="asset_path_invalid",
            )
        except ResearchDawnCycleValidationError as error:
            blockers.append(
                {
                    "code": error.code,
                    "assetId": asset_id,
                    "detail": str(error),
                }
            )
            continue
        try:
            actual_sha, actual_size = _sha256_file(asset_path)
        except OSError:
            blockers.append(
                {
                    "code": "asset_unreadable",
                    "assetId": asset_id,
                    "detail": "资产文件无法读取",
                }
            )
            continue
        if actual_sha != expected_sha:
            blockers.append(
                {
                    "code": "asset_digest_mismatch",
                    "assetId": asset_id,
                    "expectedSha256": expected_sha,
                    "actualSha256": actual_sha,
                    "detail": "资产内容摘要不匹配",
                }
            )
            continue
        if declared_size is not None and actual_size != declared_size:
            blockers.append(
                {
                    "code": "asset_size_mismatch",
                    "assetId": asset_id,
                    "expectedSizeBytes": declared_size,
                    "actualSizeBytes": actual_size,
                    "detail": "资产大小与声明不一致",
                }
            )
            continue
        verified.append(
            {
                "assetId": asset_id,
                "kind": kind,
                "sha256": actual_sha,
                "sizeBytes": actual_size,
            }
        )
    verified.sort(key=lambda item: item["assetId"])
    return verified, blockers


def _verify_authorization(
    raw_authorization: Any,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    blockers: list[dict[str, Any]] = []
    if raw_authorization is None:
        return None, [
            {
                "code": "proposal_not_authorized",
                "detail": "缺少 readiness.authorization",
            }
        ]
    if not isinstance(raw_authorization, Mapping):
        return None, [
            {
                "code": "authorization_invalid",
                "detail": "readiness.authorization 必须是对象",
            }
        ]
    unknown = sorted(set(raw_authorization) - _AUTHORIZATION_KEYS)
    if unknown:
        blockers.append(
            {
                "code": "authorization_invalid",
                "detail": f"authorization 含未知字段: {unknown}",
            }
        )
    if raw_authorization.get("proposalAuthorized") is not True:
        blockers.append(
            {
                "code": "proposal_not_authorized",
                "detail": "proposalAuthorized 必须显式为 true",
            }
        )
    scope = raw_authorization.get("scope")
    if scope != AUTHORIZATION_SCOPE:
        blockers.append(
            {
                "code": "authorization_scope_not_allowed",
                "detail": "scope 必须是 proposal_only；本工具不接受执行或晋级授权",
            }
        )
    authorized_by = raw_authorization.get("authorizedBy")
    reference = raw_authorization.get("reference")
    if not isinstance(authorized_by, str) or not authorized_by.strip():
        blockers.append(
            {
                "code": "authorization_reference_missing",
                "detail": "authorizedBy 不能为空",
            }
        )
    if not isinstance(reference, str) or not reference.strip():
        blockers.append(
            {
                "code": "authorization_reference_missing",
                "detail": "reference 不能为空",
            }
        )
    if blockers:
        return None, blockers
    return (
        {
            "proposalAuthorized": True,
            "scope": AUTHORIZATION_SCOPE,
            "authorizedBy": authorized_by.strip(),
            "reference": reference.strip(),
        },
        [],
    )


def _prepare_arm(arm_input: CycleArmInput) -> dict[str, Any]:
    payload = arm_input.payload
    blockers: list[dict[str, Any]] = []
    raw_arm_id = payload.get("armId")
    arm_id = str(raw_arm_id).strip() if isinstance(raw_arm_id, str) else ""
    raw_title = payload.get("title")
    title = raw_title.strip() if isinstance(raw_title, str) else ""
    if not arm_id:
        blockers.append({"code": "invalid_arm_id", "detail": "armId 不能为空"})
    if not isinstance(raw_title, str) or not title or len(title) > 300:
        blockers.append(
            {"code": "invalid_title", "detail": "title 必须是 1 到 300 字符字符串"}
        )
    unknown_arm = sorted(set(payload) - _ARM_KEYS)
    if unknown_arm:
        blockers.append(
            {
                "code": "invalid_arm_fields",
                "detail": f"实验臂含未知字段: {unknown_arm}",
            }
        )
    if "schemaVersion" in payload:
        schema = payload.get("schemaVersion")
        if isinstance(schema, bool) or schema != SCHEMA_VERSION:
            blockers.append(
                {
                    "code": "invalid_arm_schema",
                    "detail": f"实验臂 schemaVersion 必须是 {SCHEMA_VERSION}",
                }
            )
    spec_valid = False
    normalized_spec: dict[str, Any] | None = None
    raw_spec = payload.get("spec")
    if not isinstance(raw_spec, Mapping) or not raw_spec:
        blockers.append(
            {"code": "invalid_experiment_spec", "detail": "spec 必须是非空对象"}
        )
    elif RESERVED_SPEC_KEY in raw_spec:
        blockers.append(
            {
                "code": "reserved_spec_field",
                "detail": f"spec 不能包含保留字段 {RESERVED_SPEC_KEY}",
            }
        )
    else:
        try:
            normalized_spec = _canonicalize(raw_spec, path="spec")
            spec_valid = True
        except ResearchDawnCycleValidationError as error:
            blockers.append({"code": "invalid_experiment_spec", "detail": str(error)})

    verified_assets: list[dict[str, Any]] = []
    asset_blockers: list[dict[str, Any]] = []
    auth_blockers: list[dict[str, Any]] = []
    authorization: dict[str, Any] | None = None
    raw_readiness = payload.get("readiness")
    if not isinstance(raw_readiness, Mapping):
        asset_blockers.append(
            {"code": "assets_missing", "detail": "缺少 readiness.assets"}
        )
        auth_blockers.append(
            {
                "code": "proposal_not_authorized",
                "detail": "缺少 readiness.authorization",
            }
        )
    else:
        unknown_readiness = sorted(set(raw_readiness) - _READINESS_KEYS)
        if unknown_readiness:
            blockers.append(
                {
                    "code": "invalid_readiness_fields",
                    "detail": f"readiness 含未知字段: {unknown_readiness}",
                }
            )
        if "assets" not in raw_readiness:
            asset_blockers.append(
                {"code": "assets_missing", "detail": "缺少 readiness.assets"}
            )
        else:
            verified_assets, asset_blockers = _verify_assets(
                raw_readiness.get("assets"), base_dir=arm_input.base_dir
            )
        authorization, auth_blockers = _verify_authorization(
            raw_readiness.get("authorization")
        )

    blockers.extend(asset_blockers)
    blockers.extend(auth_blockers)
    proposal_digest: str | None = None
    ledger_spec: dict[str, Any] | None = None
    if (
        spec_valid
        and normalized_spec is not None
        and title
        and arm_id
        and verified_assets
        and not asset_blockers
    ):
        proposal_payload = {
            "schemaVersion": SCHEMA_VERSION,
            "armId": arm_id,
            "title": title,
            "spec": normalized_spec,
            "verifiedAssets": verified_assets,
        }
        proposal_digest = _sha256_canonical(proposal_payload)
        metadata = {
            "schemaVersion": SCHEMA_VERSION,
            "armId": arm_id,
            "proposalDigest": proposal_digest,
            "assets": verified_assets,
        }
        candidate_spec = {**normalized_spec, RESERVED_SPEC_KEY: metadata}
        try:
            serialized = _canonical_json(candidate_spec)
        except ResearchDawnCycleValidationError as error:
            blockers.append({"code": "invalid_experiment_spec", "detail": str(error)})
        else:
            if len(serialized) > MAX_SPEC_CHARS:
                blockers.append(
                    {
                        "code": "spec_too_large",
                        "detail": f"spec 序列化后超过 {MAX_SPEC_CHARS} 字符",
                    }
                )
            else:
                ledger_spec = candidate_spec
    return {
        "armId": arm_id,
        "title": title,
        "ready": not blockers,
        "blockers": blockers,
        "verifiedAssets": verified_assets,
        "proposalDigest": proposal_digest,
        "ledgerSpec": ledger_spec,
        "authorization": authorization,
    }


def _idempotency_key(
    *, team_id: str, project_id: str, round_id: str, arm_id: str
) -> str:
    material = _canonical_json(
        {
            "schemaVersion": SCHEMA_VERSION,
            "command": "propose_experiment",
            "teamId": team_id,
            "projectId": project_id,
            "roundId": round_id,
            "armId": arm_id,
        }
    )
    return "rdc-propose:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


def _index_existing_arms(
    experiments: Sequence[Mapping[str, Any]],
) -> dict[str, list[tuple[Mapping[str, Any], Mapping[str, Any]]]]:
    indexed: dict[str, list[tuple[Mapping[str, Any], Mapping[str, Any]]]] = {}
    for experiment in experiments:
        spec = experiment.get("spec")
        if not isinstance(spec, Mapping):
            continue
        metadata = spec.get(RESERVED_SPEC_KEY)
        if not isinstance(metadata, Mapping):
            continue
        raw_arm_id = metadata.get("armId")
        if not isinstance(raw_arm_id, str) or not raw_arm_id.strip():
            continue
        indexed.setdefault(raw_arm_id.strip(), []).append((experiment, metadata))
    return indexed


def _scope_blockers(
    project: Mapping[str, Any], round_record: Mapping[str, Any]
) -> list[dict[str, Any]]:
    blockers: list[dict[str, Any]] = []
    if project.get("status") != "active":
        blockers.append(
            {
                "code": "project_closed",
                "detail": "科研项目未处于 active，不能登记新提案",
                "currentStatus": project.get("status"),
            }
        )
    round_status = round_record.get("status")
    if round_status not in {"ready", "running"}:
        code = (
            "round_terminal"
            if round_status in {"completed", "closed"}
            else "round_not_ready"
        )
        blockers.append(
            {
                "code": code,
                "detail": "科研轮次必须处于 ready 或 running 才能登记提案",
                "currentStatus": round_status,
            }
        )
    return blockers


def _dedupe_codes(blockers: Sequence[Mapping[str, Any]]) -> list[str]:
    return list(dict.fromkeys(str(item.get("code")) for item in blockers))


def _blocker_action(
    blockers: Sequence[Mapping[str, Any]], *, arm_id: str, experiment_id: str | None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    codes = _dedupe_codes(blockers)
    auth_codes = {
        "proposal_not_authorized",
        "authorization_scope_not_allowed",
        "authorization_reference_missing",
        "authorization_invalid",
    }
    if any(code in auth_codes for code in codes):
        owner = "user"
        action_code = "resolve_proposal_authorization"
        description = "由授权人补齐仅提案授权及可追溯引用；未授权时不会写入 R1。"
    elif any(
        code in {"project_closed", "round_not_ready", "round_terminal"}
        for code in codes
    ):
        owner = "research_lead" if "project_closed" in codes else "trusted_operator"
        action_code = "resolve_round_gate"
        description = (
            "先由受权角色推进项目或轮次到可登记提案的状态；本 CLI 不会自动审批轮次。"
        )
    elif "arm_definition_conflict" in codes:
        owner = "trusted_operator"
        action_code = "resolve_arm_definition_conflict"
        description = (
            "同一 armId 已绑定不同规格或资产摘要；请用新的 armId 提出变更后的实验。"
        )
    elif (
        "ledger_revision_conflict" in codes
        or "ledger_write_failed" in codes
        or "round_not_accepting_proposals" in codes
    ):
        owner = "trusted_operator"
        action_code = "retry_same_manifest"
        description = "R1 写入未完成；状态可能已部分提交，直接使用同一 manifest 重试即可幂等续跑。"
    else:
        owner = "trusted_operator"
        action_code = "repair_verified_inputs"
        description = "补齐并重新验证本地资产、规格与字段后再执行提案。"
    next_action = {
        "code": action_code,
        "ownerRole": owner,
        "description": description,
        "automatic": False,
        "waitForHuman": True,
        "armId": arm_id,
        "experimentId": experiment_id,
    }
    todos: list[dict[str, Any]] = []
    for blocker in blockers:
        detail = str(blocker.get("detail") or blocker.get("code"))
        todos.append(
            {
                "code": f"resolve_{blocker.get('code')}",
                "armId": arm_id,
                "experimentId": experiment_id,
                "ownerRole": owner,
                "status": "pending",
                "description": detail,
                "automatic": False,
            }
        )
    return next_action, todos


def _action(
    code: str,
    owner: str | None,
    description: str,
    *,
    wait_for_human: bool,
) -> dict[str, Any]:
    return {
        "code": code,
        "ownerRole": owner,
        "description": description,
        "automatic": False,
        "waitForHuman": wait_for_human,
    }


def _todo(
    code: str,
    owner: str,
    description: str,
    *,
    arm_id: str,
    experiment_id: str | None,
) -> dict[str, Any]:
    return {
        "code": code,
        "armId": arm_id,
        "experimentId": experiment_id,
        "ownerRole": owner,
        "status": "pending",
        "description": description,
        "automatic": False,
    }


def _lifecycle_status(
    experiment: Mapping[str, Any],
    jobs: Sequence[Mapping[str, Any]],
    *,
    arm_id: str,
) -> dict[str, Any]:
    experiment_id = str(experiment.get("experimentId") or "")
    ledger_status = str(experiment.get("status") or "")
    latest_job = jobs[-1] if jobs else None
    latest_job_status = latest_job.get("status") if latest_job else None
    failure: dict[str, Any] | None = None
    phase = ledger_status
    if ledger_status == "accepted":
        phase = "completed"
    elif ledger_status == "rejected":
        phase = "rejected"
    elif latest_job_status == "failed":
        phase = "failed"
        failure = {
            "source": "R3ResearchBatch",
            "jobId": latest_job.get("jobId"),
            "code": latest_job.get("failureCode"),
            "reason": str(latest_job.get("failureReason") or "")[:1000],
        }
    elif latest_job_status == "cancelled":
        phase = "cancelled"
    elif ledger_status == "proposed":
        phase = "pending_approval"
    elif ledger_status == "approved":
        phase = (
            "queued_for_execution"
            if latest_job_status == "queued"
            else "awaiting_execution"
        )
    elif ledger_status == "running":
        phase = (
            "evidence_ready_for_sync"
            if latest_job_status == "succeeded"
            else "awaiting_evidence"
        )
    elif ledger_status == "awaiting_review":
        phase = "awaiting_independent_review"
    elif ledger_status == "reviewed":
        phase = (
            "awaiting_final_decision"
            if experiment.get("reviewVerdict") == "passed"
            else "review_rejected"
        )

    if phase == "pending_approval":
        next_action = _action(
            "await_lead_approval",
            "research_lead",
            "由非提案者的 research_lead 审核该实验规格；本 CLI 不会自动批准。",
            wait_for_human=True,
        )
        todos = [
            _todo(
                "verify_proposal_scope",
                "research_lead",
                "核对提案范围、规格摘要与已验证资产。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
            _todo(
                "approve_or_reject_proposal",
                "research_lead",
                "在 R1 中记录批准或否决；提案者不得自批。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
        ]
    elif phase == "queued_for_execution":
        next_action = _action(
            "wait_for_authorized_executor",
            "executor",
            "R3 作业已排队；仅受权执行流程可认领，CLI 不自动租卡或启动训练。",
            wait_for_human=True,
        )
        todos = [
            _todo(
                "verify_execution_lease_and_budget",
                "executor",
                "核对独立资源授权、预算与作业绑定后再执行。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            )
        ]
    elif phase == "awaiting_execution":
        next_action = _action(
            "dispatch_approved_experiment",
            "executor",
            "仅通过现有受权 R3/R4 流程准备执行；租卡、付费和训练需另行明确授权。",
            wait_for_human=True,
        )
        todos = [
            _todo(
                "verify_execution_assets_and_authorization",
                "trusted_operator",
                "确认代码、数据、基座、运行环境与单独的执行授权已齐备。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
            _todo(
                "record_external_execution_receipt",
                "executor",
                "通过既有 R3/R4 执行流程留下真实作业与租约回执。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
        ]
    elif phase == "awaiting_evidence":
        next_action = _action(
            "collect_and_submit_verified_evidence",
            "executor",
            "等待外部执行形成真实产物；不得预填或编造实验结果，完成后提交独立评审。",
            wait_for_human=True,
        )
        todos = [
            _todo(
                "verify_execution_and_outcome_artifacts",
                "executor",
                "核对真实报告、产物摘要与执行回执。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
            _todo(
                "submit_experiment_for_independent_review",
                "executor",
                "仅在真实证据齐备后由 R1 executor 提交评审。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
        ]
    elif phase == "evidence_ready_for_sync":
        next_action = _action(
            "reconcile_verified_execution_evidence",
            "executor",
            "R3 作业已成功，需受权操作者核对并同步真实证据到 R1，再进入独立评审。",
            wait_for_human=True,
        )
        todos = [
            _todo(
                "verify_job_artifacts_and_receipts",
                "executor",
                "核对 R3 作业产物清单、摘要与终态租约。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
            _todo(
                "sync_and_submit_for_independent_review",
                "executor",
                "通过既有 R3 协调器同步 R1 并提交独立评审。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
        ]
    elif phase == "awaiting_independent_review":
        next_action = _action(
            "request_independent_review",
            "independent_reviewer",
            "由独立于提案者、执行者和提交者的 independent_reviewer 给出通过或否决意见。",
            wait_for_human=True,
        )
        todos = [
            _todo(
                "assign_independent_reviewer",
                "research_lead",
                "指定未参与该实验的独立评审者。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
            _todo(
                "record_independent_review_verdict",
                "independent_reviewer",
                "在 R1 中提交 passed 或 rejected 评审结论。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
        ]
    elif phase == "awaiting_final_decision":
        next_action = _action(
            "record_lead_final_decision",
            "research_lead",
            "独立评审已通过；由未参与该实验的 research_lead 记录接受或否决。",
            wait_for_human=True,
        )
        todos = [
            _todo(
                "confirm_decider_independence",
                "research_lead",
                "确认最终决定者不是提案者、执行者、提交者或评审者。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
            _todo(
                "record_final_decision",
                "research_lead",
                "在 R1 中记录最终接受或否决。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
        ]
    elif phase == "review_rejected":
        next_action = _action(
            "confirm_review_rejection",
            "research_lead",
            "独立评审已否决，R1 不允许接受；由未参与该实验的 research_lead 记录否决并复盘。",
            wait_for_human=True,
        )
        todos = [
            _todo(
                "record_rejected_decision",
                "research_lead",
                "在 R1 中记录 rejected 最终决定。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
            _todo(
                "capture_lessons_before_new_arm",
                "research_mentor",
                "复盘否决原因；任何重试必须使用新提案并重新审批。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
        ]
    elif phase == "failed":
        next_action = _action(
            "investigate_failure_and_prepare_new_arm",
            "executor",
            "R3 作业失败；先核对失败回执、实例清理与费用，再由负责人决定是否以新 armId 重提。",
            wait_for_human=True,
        )
        todos = [
            _todo(
                "inspect_failed_job_and_cleanup",
                "executor",
                "读取失败原因和租约回执，确认外部实例与费用已妥善处理。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
            _todo(
                "record_retry_or_new_arm_decision",
                "research_lead",
                "不得把失败写成结果；如需重试，另行准备新 armId、资产与审批。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            ),
        ]
    elif phase == "cancelled":
        next_action = _action(
            "review_cancellation",
            "research_lead",
            "R3 作业已取消；确认取消原因、清理状态，再决定是否提出新实验。",
            wait_for_human=True,
        )
        todos = [
            _todo(
                "confirm_cancellation_cleanup",
                "executor",
                "核对取消原因与外部资源清理。",
                arm_id=arm_id,
                experiment_id=experiment_id,
            )
        ]
    elif phase == "completed":
        next_action = _action(
            "none",
            None,
            "实验已被接受完成，保留证据供轮次复盘。",
            wait_for_human=False,
        )
        todos = []
    elif phase == "rejected":
        next_action = _action(
            "none",
            None,
            "实验已否决终态，保留证据并等待负责人决定是否提出新臂。",
            wait_for_human=False,
        )
        todos = []
    else:
        next_action = _action(
            "inspect_unknown_state",
            "trusted_operator",
            "账本状态无法识别，先核对 R1 快照，不要自动推进。",
            wait_for_human=True,
        )
        todos = []

    next_action = {
        **next_action,
        "armId": arm_id,
        "experimentId": experiment_id,
        "roundId": experiment.get("roundId"),
    }
    review_completed = experiment.get("reviewedBy") is not None and experiment.get(
        "reviewVerdict"
    ) in {"passed", "rejected"}
    review_passed = (
        experiment.get("reviewVerdict") == "passed"
        and experiment.get("reviewedBy") is not None
    )
    final_completed = ledger_status in _TERMINAL_EXPERIMENT_STATUSES
    gates = {
        "ledgerStatus": ledger_status,
        "independentReviewRequired": True,
        "independentReviewCompleted": review_completed,
        "independentReviewPassed": review_passed,
        "finalDecisionCompleted": final_completed,
        "canReachAcceptedWithoutPassedIndependentReview": False,
        "executionAuthorizedByCli": False,
        "automaticAdvanceAllowed": False,
    }
    return {
        "phase": phase,
        "nextAction": next_action,
        "todos": todos,
        "gates": gates,
        "failure": failure,
    }


def _experiment_view(experiment: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "experimentId",
        "teamId",
        "projectId",
        "roundId",
        "title",
        "specDigest",
        "status",
        "revision",
        "proposedBy",
        "proposedRole",
        "proposedAt",
        "approvedBy",
        "approvedRole",
        "approvedAt",
        "executedBy",
        "executedRole",
        "startedAt",
        "submittedBy",
        "submittedRole",
        "submittedAt",
        "reviewedBy",
        "reviewedRole",
        "reviewedAt",
        "reviewVerdict",
        "reviewSummary",
        "decidedBy",
        "decidedRole",
        "decidedAt",
        "decision",
        "updatedAt",
    )
    return {key: experiment.get(key) for key in keys}


def _job_view(job: Mapping[str, Any]) -> dict[str, Any]:
    reason = job.get("failureReason")
    ledger_sync = job.get("ledgerSync")
    return {
        "jobId": job.get("jobId"),
        "status": job.get("status"),
        "revision": job.get("revision"),
        "experimentId": job.get("experimentId"),
        "experimentRevision": job.get("experimentRevision"),
        "attemptCount": job.get("attemptCount"),
        "failureCode": job.get("failureCode"),
        "failureReason": str(reason)[:1000] if reason is not None else None,
        "createdAt": job.get("createdAt"),
        "updatedAt": job.get("updatedAt"),
        "ledgerSync": ledger_sync if isinstance(ledger_sync, Mapping) else None,
    }


def _job_summary(jobs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    if not jobs:
        return {
            "count": 0,
            "latestJobId": None,
            "latestStatus": None,
            "failedCount": 0,
            "truncated": False,
        }
    latest = jobs[-1]
    return {
        "count": len(jobs),
        "latestJobId": latest.get("jobId"),
        "latestStatus": latest.get("status"),
        "failedCount": sum(1 for item in jobs if item.get("status") == "failed"),
        "truncated": len(jobs) > MAX_JOBS_REPORTED,
    }


def _jobs_for_experiments(
    batch: Any | None,
    *,
    team_id: str,
    experiment_ids: set[str],
) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    if batch is None or not experiment_ids:
        return grouped
    after_job_id: str | None = None
    seen_cursors: set[str] = set()
    pages = 0
    while True:
        page = batch.list_jobs(team_id=team_id, limit=500, after_job_id=after_job_id)
        if not page:
            break
        for job in page:
            experiment_id = job.get("experimentId")
            if experiment_id in experiment_ids:
                grouped.setdefault(str(experiment_id), []).append(dict(job))
        if len(page) < 500:
            break
        next_cursor = str(page[-1].get("jobId") or "")
        if not next_cursor or next_cursor in seen_cursors:
            raise ResearchDawnCycleError(
                "R3 作业分页游标未推进", code="batch_job_pagination_failed"
            )
        seen_cursors.add(next_cursor)
        after_job_id = next_cursor
        pages += 1
        if pages >= MAX_BATCH_SCAN_PAGES:
            raise ResearchDawnCycleError(
                "R3 作业扫描超过有界页数上限", code="batch_job_scan_limit"
            )
    for jobs in grouped.values():
        jobs.sort(
            key=lambda item: (
                str(item.get("createdAt") or ""),
                str(item.get("jobId") or ""),
            )
        )
    return grouped


def _outbox_summary(
    ledger: Any,
    *,
    team_id: str,
    round_id: str,
    experiment_ids: set[str],
) -> dict[str, Any]:
    pending = ledger.list_pending_outbox(team_id=team_id, limit=500)
    team_topics = Counter(str(message.get("topic") or "") for message in pending)
    related = [
        message
        for message in pending
        if (
            message.get("aggregateType") == "experiment"
            and message.get("aggregateId") in experiment_ids
        )
        or message.get("aggregateId") == round_id
    ]
    round_topics = Counter(str(message.get("topic") or "") for message in related)
    round_pending = [
        {
            "messageId": message.get("messageId"),
            "eventId": message.get("eventId"),
            "topic": message.get("topic"),
            "aggregateType": message.get("aggregateType"),
            "aggregateId": message.get("aggregateId"),
            "aggregateRevision": message.get("aggregateRevision"),
            "attempts": message.get("attempts"),
            "hasError": bool(str(message.get("lastError") or "").strip()),
        }
        for message in related[:MAX_OUTBOX_REPORT]
    ]
    return {
        "teamPendingCount": len(pending),
        "teamPendingTruncated": len(pending) >= 500,
        "teamPendingByTopic": dict(sorted(team_topics.items())),
        "roundPendingCount": len(related),
        "roundPendingByTopic": dict(sorted(round_topics.items())),
        "roundPending": round_pending,
        "roundPendingTruncated": len(related) > MAX_OUTBOX_REPORT,
    }


def _round_actions(
    project: Mapping[str, Any],
    round_record: Mapping[str, Any],
    experiments: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    round_id = str(round_record.get("roundId") or "")
    status = round_record.get("status")
    actions: list[dict[str, Any]] = []
    todos: list[dict[str, Any]] = []
    if project.get("status") != "active":
        return actions, todos
    if status == "draft":
        actions.append(
            {
                **_action(
                    "approve_round",
                    "research_lead",
                    "由 research_lead 在 R1 中批准轮次到 ready；本 CLI 不自动批准。",
                    wait_for_human=True,
                ),
                "roundId": round_id,
                "roundRevision": round_record.get("revision"),
            }
        )
        todos.append(
            {
                "code": "approve_research_round",
                "roundId": round_id,
                "experimentId": None,
                "ownerRole": "research_lead",
                "status": "pending",
                "description": "核对轮次目标并批准到 ready，之后才可登记实验提案。",
                "automatic": False,
            }
        )
    elif status == "ready":
        if any(exp.get("status") == "approved" for exp in experiments):
            actions.append(
                {
                    **_action(
                        "start_round",
                        "executor",
                        "轮次已有已批准实验；由 executor 在 R1 中启动轮次，CLI 不自动启动。",
                        wait_for_human=True,
                    ),
                    "roundId": round_id,
                    "roundRevision": round_record.get("revision"),
                }
            )
            todos.append(
                {
                    "code": "start_research_round",
                    "roundId": round_id,
                    "experimentId": None,
                    "ownerRole": "executor",
                    "status": "pending",
                    "description": "在 R1 中启动已有已批准实验的轮次。",
                    "automatic": False,
                }
            )
    elif status == "running":
        if experiments and all(
            exp.get("status") in _TERMINAL_EXPERIMENT_STATUSES for exp in experiments
        ):
            actions.append(
                {
                    **_action(
                        "submit_round_for_review",
                        "executor",
                        "轮次内实验均已终态；由 executor 提交轮次评审，CLI 不自动推进。",
                        wait_for_human=True,
                    ),
                    "roundId": round_id,
                    "roundRevision": round_record.get("revision"),
                }
            )
            todos.append(
                {
                    "code": "submit_research_round_for_review",
                    "roundId": round_id,
                    "experimentId": None,
                    "ownerRole": "executor",
                    "status": "pending",
                    "description": "在 R1 中提交已完成全部实验决定的轮次。",
                    "automatic": False,
                }
            )
    elif status == "reviewing":
        actions.append(
            {
                **_action(
                    "complete_round",
                    "research_lead",
                    "轮次已提交评审；由 research_lead 在 R1 中完成轮次，CLI 不自动完成。",
                    wait_for_human=True,
                ),
                "roundId": round_id,
                "roundRevision": round_record.get("revision"),
            }
        )
        todos.append(
            {
                "code": "complete_research_round",
                "roundId": round_id,
                "experimentId": None,
                "ownerRole": "research_lead",
                "status": "pending",
                "description": "复核轮次评审后完成轮次。",
                "automatic": False,
            }
        )
    return actions, todos


def _propose_safely(
    ledger: Any,
    *,
    team_id: str,
    round_id: str,
    actor: Actor,
    arm_id: str,
    title: str,
    ledger_spec: Mapping[str, Any],
    idempotency_key: str,
) -> dict[str, Any]:
    try:
        response = ledger.propose_experiment(
            team_id=team_id,
            round_id=round_id,
            actor=actor,
            idempotency_key=idempotency_key,
            title=title,
            spec=ledger_spec,
            expected_revision=0,
        )
        return {"ok": True, "response": response}
    except ResearchLedgerIdempotencyConflictError as error:
        return {
            "ok": False,
            "blocker": {
                "code": "arm_definition_conflict",
                "detail": str(error),
            },
        }
    except ResearchLedgerPermissionError as error:
        return {
            "ok": False,
            "blocker": {
                "code": "proposal_permission_denied",
                "detail": str(error),
                "reason": error.reason,
            },
        }
    except ResearchLedgerIllegalTransitionError as error:
        return {
            "ok": False,
            "blocker": {
                "code": "round_not_accepting_proposals",
                "detail": str(error),
                "currentStatus": error.current_status,
            },
        }
    except ResearchLedgerRevisionConflictError as error:
        return {
            "ok": False,
            "blocker": {
                "code": "ledger_revision_conflict",
                "detail": str(error),
                "currentRevision": error.current_revision,
                "retryable": True,
            },
        }
    except ResearchLedgerValidationError as error:
        return {
            "ok": False,
            "blocker": {"code": "proposal_invalid", "detail": str(error)},
        }
    except sqlite3.OperationalError as error:
        message = str(error)
        lowered = message.lower()
        retryable = "locked" in lowered or "busy" in lowered
        return {
            "ok": False,
            "blocker": {
                "code": "ledger_write_failed",
                "detail": message[:500],
                "retryable": retryable,
            },
        }
    except ResearchLedgerError as error:
        return {
            "ok": False,
            "blocker": {
                "code": "ledger_write_failed",
                "detail": str(error)[:500],
                "retryable": False,
            },
        }


def _run_proposals(
    ledger: Any,
    tasks: Sequence[Mapping[str, Any]],
    *,
    team_id: str,
    round_id: str,
    actor: Actor,
    max_workers: int,
) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    if not tasks:
        return results

    def run_one(task: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        arm_id = str(task["armId"])
        return arm_id, _propose_safely(
            ledger,
            team_id=team_id,
            round_id=round_id,
            actor=actor,
            arm_id=arm_id,
            title=str(task["title"]),
            ledger_spec=task["ledgerSpec"],
            idempotency_key=str(task["idempotencyKey"]),
        )

    worker_count = min(max_workers, len(tasks))
    if worker_count == 1:
        for task in tasks:
            arm_id, outcome = run_one(task)
            results[arm_id] = outcome
        return results
    with ThreadPoolExecutor(
        max_workers=worker_count, thread_name_prefix="research-dawn-cycle"
    ) as executor:
        futures = [executor.submit(run_one, task) for task in tasks]
        for future in futures:
            arm_id, outcome = future.result()
            results[arm_id] = outcome
    return results


def _validate_request_scope(request: CycleRequest) -> None:
    if not isinstance(request, CycleRequest):
        raise ResearchDawnCycleValidationError(
            "request 必须是 CycleRequest", code="invalid_request"
        )
    if not request.arms or len(request.arms) > MAX_ARMS:
        raise ResearchDawnCycleValidationError(
            f"arms 数量必须在 1 到 {MAX_ARMS} 之间", code="arms_limit_exceeded"
        )
    if request.actor.role not in PROPOSER_ROLES:
        raise ResearchDawnCycleValidationError(
            "actor.role 必须是原生 proposer 角色", code="proposer_role_required"
        )
    seen: set[str] = set()
    for index, arm_input in enumerate(request.arms):
        arm_id = _extract_arm_id(arm_input.payload, index=index)
        if arm_id in seen:
            raise ResearchDawnCycleValidationError(
                f"armId 重复: {arm_id}", code="arm_id_duplicate"
            )
        seen.add(arm_id)


def _arm_entry_base(
    *,
    arm_id: str,
    title: str,
    outcome: str,
    phase: str,
    prep: Mapping[str, Any] | None,
    blockers: Sequence[Mapping[str, Any]],
    warnings: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    return {
        "armId": arm_id,
        "title": title,
        "outcome": outcome,
        "phase": phase,
        "inputReady": bool(prep.get("ready")) if prep is not None else False,
        "blockedReasons": _dedupe_codes(blockers),
        "blockers": [dict(item) for item in blockers],
        "warnings": [dict(item) for item in warnings],
        "verifiedAssets": list(prep.get("verifiedAssets") or []) if prep else [],
        "proposalDigest": prep.get("proposalDigest") if prep else None,
        "authorization": prep.get("authorization") if prep else None,
        "experimentId": None,
        "ledgerStatus": None,
        "experiment": None,
        "nextAction": None,
        "todos": [],
        "gates": None,
        "failure": None,
        "jobs": [],
        "jobSummary": _job_summary([]),
    }


def _attach_lifecycle(
    entry: dict[str, Any],
    experiment: Mapping[str, Any],
    jobs: Sequence[Mapping[str, Any]],
    *,
    arm_id: str,
) -> None:
    lifecycle = _lifecycle_status(experiment, jobs, arm_id=arm_id)
    entry["experimentId"] = experiment.get("experimentId")
    entry["ledgerStatus"] = experiment.get("status")
    entry["experiment"] = _experiment_view(experiment)
    entry["phase"] = lifecycle["phase"]
    entry["nextAction"] = lifecycle["nextAction"]
    entry["todos"] = list(lifecycle["todos"])
    entry["gates"] = lifecycle["gates"]
    entry["failure"] = lifecycle["failure"]
    entry["jobs"] = [_job_view(job) for job in jobs[-MAX_JOBS_REPORTED:]]
    entry["jobSummary"] = _job_summary(jobs)


def _base_without_experiment_gates() -> dict[str, Any]:
    return {
        "ledgerStatus": None,
        "independentReviewRequired": True,
        "independentReviewCompleted": False,
        "independentReviewPassed": False,
        "finalDecisionCompleted": False,
        "canReachAcceptedWithoutPassedIndependentReview": False,
        "executionAuthorizedByCli": False,
        "automaticAdvanceAllowed": False,
    }


def _summary(entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    outcomes = Counter(str(item.get("outcome")) for item in entries)
    phases = Counter(str(item.get("phase")) for item in entries)
    return {
        "declared": len(entries),
        "created": outcomes.get("created", 0),
        "replayed": outcomes.get("replay", 0),
        "wouldPropose": outcomes.get("would_propose", 0),
        "blocked": outcomes.get("blocked", 0),
        "byPhase": dict(sorted(phases.items())),
        "pendingApproval": phases.get("pending_approval", 0),
        "awaitingIndependentReview": phases.get("awaiting_independent_review", 0),
        "awaitingFinalDecision": phases.get("awaiting_final_decision", 0),
        "rejected": phases.get("rejected", 0) + phases.get("review_rejected", 0),
        "failed": phases.get("failed", 0),
        "completed": phases.get("completed", 0),
    }


def advance_cycle(
    ledger: Any,
    request: CycleRequest,
    *,
    batch: Any | None = None,
    dry_run: bool = True,
    max_workers: int = 4,
) -> dict[str, Any]:
    """执行一次有界科研推进并返回权威账本状态与下一步行动。

    默认 dry_run=True 不写入任何 R1 数据。显式 dry_run=False 时仅调用
    ResearchLedgerService.propose_experiment；其余状态只读并从既有服务取得。
    """

    _validate_request_scope(request)
    if isinstance(max_workers, bool) or not isinstance(max_workers, int):
        raise ResearchDawnCycleValidationError(
            "max_workers 必须是整数", code="invalid_max_workers"
        )
    if max_workers < 1 or max_workers > MAX_WORKERS:
        raise ResearchDawnCycleValidationError(
            f"max_workers 必须在 1 到 {MAX_WORKERS} 之间",
            code="invalid_max_workers",
        )
    team_id = _clean_identifier(request.team_id, "teamId")
    project_id = _clean_identifier(request.project_id, "projectId")
    round_id = _clean_identifier(request.round_id, "roundId")
    project = ledger.get_project(team_id=team_id, project_id=project_id)
    round_record = ledger.get_round(team_id=team_id, round_id=round_id)
    if round_record.get("projectId") != project_id:
        raise ResearchDawnCycleValidationError(
            "round 不属于指定 project", code="round_project_mismatch"
        )
    before_experiments = ledger.list_experiments(team_id=team_id, round_id=round_id)
    before_by_id = {str(item.get("experimentId")): item for item in before_experiments}
    existing_index = _index_existing_arms(before_experiments)
    scope_blockers = _scope_blockers(project, round_record)

    records: list[dict[str, Any]] = []
    proposal_tasks: list[dict[str, Any]] = []
    for arm_input in request.arms:
        prep = _prepare_arm(arm_input)
        arm_id = prep["armId"]
        existing_entries = existing_index.get(arm_id, [])
        record: dict[str, Any] = {
            "armId": arm_id,
            "prep": prep,
            "existing": None,
            "existingMetadata": None,
            "action": "",
            "blockers": [],
            "warnings": [],
            "proposalOutcome": None,
        }
        if len(existing_entries) > 1:
            candidate, metadata = existing_entries[0]
            record["existing"] = candidate
            record["existingMetadata"] = metadata
            record["action"] = "blocked"
            record["blockers"] = [
                {
                    "code": "arm_definition_conflict",
                    "detail": "R1 中同一 armId 对应多个实验，无法安全重放",
                }
            ]
        elif len(existing_entries) == 1:
            candidate, metadata = existing_entries[0]
            record["existing"] = candidate
            record["existingMetadata"] = metadata
            prep_digest = prep.get("proposalDigest")
            existing_digest = metadata.get("proposalDigest")
            schema_ok = (
                not isinstance(metadata.get("schemaVersion"), bool)
                and metadata.get("schemaVersion") == SCHEMA_VERSION
            )
            if prep_digest is None:
                record["action"] = "replay"
                record["warnings"] = [
                    {
                        "code": "readiness_not_reverified",
                        "detail": "既有提案已存在；本次输入未通过完整资产验证，但不会重复写入。",
                    }
                ]
            elif not schema_ok or existing_digest != prep_digest:
                record["action"] = "blocked"
                record["blockers"] = [
                    {
                        "code": "arm_definition_conflict",
                        "detail": "同一 armId 的 title、spec 或已验证资产摘要与既有 R1 提案不同",
                    }
                ]
            elif not prep["ready"]:
                record["action"] = "replay"
                record["warnings"] = [
                    {
                        "code": "readiness_incomplete_on_replay",
                        "detail": "既有科学提案匹配；本次仅缺少新提案授权或存在非资产输入项，未产生新写入。",
                    }
                ]
            else:
                record["action"] = "replay"
        else:
            blockers = list(prep.get("blockers") or [])
            blockers.extend(scope_blockers)
            if blockers:
                record["action"] = "blocked"
                record["blockers"] = blockers
            elif dry_run:
                record["action"] = "would_propose"
            else:
                record["action"] = "propose"
                proposal_tasks.append(
                    {
                        "armId": arm_id,
                        "title": prep["title"],
                        "ledgerSpec": prep["ledgerSpec"],
                        "idempotencyKey": _idempotency_key(
                            team_id=team_id,
                            project_id=project_id,
                            round_id=round_id,
                            arm_id=arm_id,
                        ),
                    }
                )
        records.append(record)

    proposal_results: dict[str, dict[str, Any]] = {}
    if proposal_tasks and not dry_run:
        proposal_results = _run_proposals(
            ledger,
            proposal_tasks,
            team_id=team_id,
            round_id=round_id,
            actor=request.actor,
            max_workers=max_workers,
        )

    final_experiments = (
        before_experiments
        if dry_run
        else ledger.list_experiments(team_id=team_id, round_id=round_id)
    )
    final_by_id = {str(item.get("experimentId")): item for item in final_experiments}
    experiment_ids = set(final_by_id)
    jobs_by_experiment = _jobs_for_experiments(
        batch, team_id=team_id, experiment_ids=experiment_ids
    )
    entries: list[dict[str, Any]] = []
    for record in records:
        arm_id = str(record["armId"])
        prep = record["prep"]
        title = prep.get("title") or arm_id
        action = record["action"]
        existing = record.get("existing")
        blockers = list(record["blockers"])
        warnings = list(record["warnings"])
        outcome = "blocked"
        snapshot: Mapping[str, Any] | None = None
        if action == "replay" and existing is not None:
            snapshot = final_by_id.get(str(existing.get("experimentId")), existing)
            outcome = "replay"
        elif action == "would_propose":
            outcome = "would_propose"
        elif action == "propose":
            result = proposal_results.get(arm_id) or {
                "ok": False,
                "blocker": {
                    "code": "ledger_write_failed",
                    "detail": "提案执行结果缺失，可安全重试同一 manifest",
                    "retryable": True,
                },
            }
            if result.get("ok"):
                response = result.get("response")
                if not isinstance(response, Mapping):
                    raise ResearchDawnCycleError(
                        "R1 propose_experiment 返回了非法响应",
                        code="unexpected_ledger_response",
                    )
                experiment_id = response.get("aggregateId")
                snapshot = final_by_id.get(str(experiment_id))
                if snapshot is None:
                    raise ResearchDawnCycleError(
                        "R1 已接受提案但最终读取不到实验快照",
                        code="ledger_proposal_not_visible",
                    )
                outcome = "replay" if str(experiment_id) in before_by_id else "created"
            else:
                blocker = dict(result.get("blocker") or {})
                blockers.append(blocker)
                outcome = "blocked"
        elif action == "blocked" and existing is not None:
            snapshot = final_by_id.get(str(existing.get("experimentId")), existing)

        if snapshot is not None:
            entry = _arm_entry_base(
                arm_id=arm_id,
                title=str(snapshot.get("title") or title),
                outcome=outcome,
                phase=str(snapshot.get("status") or "unknown"),
                prep=prep,
                blockers=blockers,
                warnings=warnings,
            )
            _attach_lifecycle(
                entry,
                snapshot,
                jobs_by_experiment.get(str(snapshot.get("experimentId")), []),
                arm_id=arm_id,
            )
            if blockers:
                entry["phase"] = "blocked"
                next_action, todos = _blocker_action(
                    blockers,
                    arm_id=arm_id,
                    experiment_id=str(snapshot.get("experimentId")),
                )
                entry["nextAction"] = next_action
                entry["todos"] = [*todos, *entry["todos"]]
        else:
            if outcome == "would_propose":
                entry = _arm_entry_base(
                    arm_id=arm_id,
                    title=title,
                    outcome=outcome,
                    phase="would_propose",
                    prep=prep,
                    blockers=[],
                    warnings=warnings,
                )
                entry["gates"] = _base_without_experiment_gates()
                entry["nextAction"] = {
                    **_action(
                        "execute_proposal_import",
                        "trusted_operator",
                        "确认 dry-run 后使用 --execute 登记候选提案；仍只到 proposed，不会自动审批。",
                        wait_for_human=True,
                    ),
                    "armId": arm_id,
                    "experimentId": None,
                }
                entry["todos"] = [
                    _todo(
                        "review_dry_run_plan",
                        "trusted_operator",
                        "核对作用域、规格摘要与已验证资产。",
                        arm_id=arm_id,
                        experiment_id=None,
                    ),
                    _todo(
                        "run_explicit_execute_import",
                        "trusted_operator",
                        "使用相同 manifest 和 --execute 幂等登记提案。",
                        arm_id=arm_id,
                        experiment_id=None,
                    ),
                ]
            else:
                entry = _arm_entry_base(
                    arm_id=arm_id,
                    title=title,
                    outcome="blocked",
                    phase="blocked",
                    prep=prep,
                    blockers=blockers,
                    warnings=warnings,
                )
                entry["gates"] = _base_without_experiment_gates()
                next_action, todos = _blocker_action(
                    blockers, arm_id=arm_id, experiment_id=None
                )
                entry["nextAction"] = next_action
                entry["todos"] = todos
        entries.append(entry)

    summary = _summary(entries)
    round_actions, round_todos = _round_actions(
        project, round_record, final_experiments
    )
    outbox = _outbox_summary(
        ledger,
        team_id=team_id,
        round_id=round_id,
        experiment_ids={str(item.get("experimentId")) for item in final_experiments},
    )
    next_actions: list[dict[str, Any]] = []
    todos: list[dict[str, Any]] = []
    for entry in entries:
        action_item = entry.get("nextAction")
        if isinstance(action_item, Mapping) and action_item.get("code") != "none":
            next_actions.append(
                {
                    **dict(action_item),
                    "armId": entry["armId"],
                    "experimentId": entry.get("experimentId"),
                }
            )
        todos.extend(dict(item) for item in entry.get("todos") or [])
    next_actions.extend(round_actions)
    todos.extend(round_todos)
    if outbox["roundPendingCount"] > 0:
        todos.append(
            {
                "code": "drain_ledger_outbox",
                "roundId": round_id,
                "experimentId": None,
                "ownerRole": "research_knowledge_consumer",
                "status": "pending",
                "description": "通过既有 R2 ResearchKnowledgeService.sync_ledger_outbox 消费待投递事件；本 CLI 不自动确认发件箱。",
                "automatic": False,
                "messageCount": outbox["roundPendingCount"],
                "topics": outbox["roundPendingByTopic"],
            }
        )

    if dry_run:
        if summary["blocked"] and not (summary["wouldPropose"] or summary["replayed"]):
            result = "blocked"
        elif summary["blocked"]:
            result = "partial"
        else:
            result = "planned"
    elif summary["created"] and summary["blocked"]:
        result = "partial"
    elif summary["created"]:
        result = "proposed"
    elif summary["replayed"] and summary["blocked"]:
        result = "partial"
    elif summary["replayed"]:
        result = "replayed"
    elif summary["blocked"]:
        result = "blocked"
    else:
        result = "no_change"
    return {
        "ok": summary["blocked"] == 0,
        "schemaVersion": SCHEMA_VERSION,
        "mode": "dry_run" if dry_run else "execute",
        "result": result,
        "source": request.source,
        "scope": {
            "teamId": team_id,
            "projectId": project_id,
            "roundId": round_id,
        },
        "actor": {
            "actorId": request.actor.actor_id,
            "role": str(request.actor.role),
        },
        "project": {
            "projectId": project.get("projectId"),
            "status": project.get("status"),
            "revision": project.get("revision"),
            "title": project.get("title"),
        },
        "round": {
            "roundId": round_record.get("roundId"),
            "status": round_record.get("status"),
            "revision": round_record.get("revision"),
            "title": round_record.get("title"),
        },
        "arms": entries,
        "summary": summary,
        "nextActions": next_actions,
        "todos": todos,
        "roundNextActions": round_actions,
        "outbox": outbox,
        "safety": dict(_SAFETY_BOUNDARIES),
    }


def status_cycle(
    ledger: Any,
    *,
    team_id: str,
    project_id: str,
    round_id: str,
    batch: Any | None = None,
) -> dict[str, Any]:
    """只读查询 team/project/round，并生成当前状态、下一步行动与待办。"""

    normalized_team = _clean_identifier(team_id, "teamId")
    normalized_project = _clean_identifier(project_id, "projectId")
    normalized_round = _clean_identifier(round_id, "roundId")
    project = ledger.get_project(team_id=normalized_team, project_id=normalized_project)
    round_record = ledger.get_round(team_id=normalized_team, round_id=normalized_round)
    if round_record.get("projectId") != normalized_project:
        raise ResearchDawnCycleValidationError(
            "round 不属于指定 project", code="round_project_mismatch"
        )
    experiments = ledger.list_experiments(
        team_id=normalized_team, round_id=normalized_round
    )
    experiment_ids = {str(item.get("experimentId")) for item in experiments}
    jobs_by_experiment = _jobs_for_experiments(
        batch, team_id=normalized_team, experiment_ids=experiment_ids
    )
    entries: list[dict[str, Any]] = []
    for experiment in experiments:
        spec = experiment.get("spec")
        metadata = spec.get(RESERVED_SPEC_KEY) if isinstance(spec, Mapping) else None
        raw_arm_id = metadata.get("armId") if isinstance(metadata, Mapping) else None
        arm_id = (
            raw_arm_id.strip()
            if isinstance(raw_arm_id, str) and raw_arm_id.strip()
            else str(experiment.get("experimentId"))
        )
        entry = _arm_entry_base(
            arm_id=arm_id,
            title=str(experiment.get("title") or arm_id),
            outcome="status",
            phase=str(experiment.get("status") or "unknown"),
            prep=None,
            blockers=[],
            warnings=[],
        )
        if arm_id == str(experiment.get("experimentId")):
            entry["source"] = "ledger_only"
        else:
            entry["source"] = "research_dawn_cycle"
            entry["proposalDigest"] = (
                metadata.get("proposalDigest")
                if isinstance(metadata, Mapping)
                else None
            )
            entry["verifiedAssets"] = (
                list(metadata.get("assets") or [])
                if isinstance(metadata, Mapping)
                and isinstance(metadata.get("assets"), list)
                else []
            )
        _attach_lifecycle(
            entry,
            experiment,
            jobs_by_experiment.get(str(experiment.get("experimentId")), []),
            arm_id=arm_id,
        )
        entries.append(entry)
    summary = _summary(entries)
    summary["created"] = 0
    summary["replayed"] = 0
    summary["wouldPropose"] = 0
    summary["blocked"] = 0
    round_actions, round_todos = _round_actions(project, round_record, experiments)
    outbox = _outbox_summary(
        ledger,
        team_id=normalized_team,
        round_id=normalized_round,
        experiment_ids=experiment_ids,
    )
    next_actions: list[dict[str, Any]] = []
    todos: list[dict[str, Any]] = []
    for entry in entries:
        action_item = entry.get("nextAction")
        if isinstance(action_item, Mapping) and action_item.get("code") != "none":
            next_actions.append(dict(action_item))
        todos.extend(dict(item) for item in entry.get("todos") or [])
    next_actions.extend(round_actions)
    todos.extend(round_todos)
    if outbox["roundPendingCount"] > 0:
        todos.append(
            {
                "code": "drain_ledger_outbox",
                "roundId": normalized_round,
                "experimentId": None,
                "ownerRole": "research_knowledge_consumer",
                "status": "pending",
                "description": "通过既有 R2 ResearchKnowledgeService.sync_ledger_outbox 消费待投递事件；本 CLI 不自动确认发件箱。",
                "automatic": False,
                "messageCount": outbox["roundPendingCount"],
                "topics": outbox["roundPendingByTopic"],
            }
        )
    return {
        "ok": True,
        "schemaVersion": SCHEMA_VERSION,
        "mode": "status",
        "result": "status",
        "scope": {
            "teamId": normalized_team,
            "projectId": normalized_project,
            "roundId": normalized_round,
        },
        "project": {
            "projectId": project.get("projectId"),
            "status": project.get("status"),
            "revision": project.get("revision"),
            "title": project.get("title"),
        },
        "round": {
            "roundId": round_record.get("roundId"),
            "status": round_record.get("status"),
            "revision": round_record.get("revision"),
            "title": round_record.get("title"),
        },
        "arms": entries,
        "summary": summary,
        "nextActions": next_actions,
        "todos": todos,
        "roundNextActions": round_actions,
        "outbox": outbox,
        "safety": dict(_SAFETY_BOUNDARIES),
    }
