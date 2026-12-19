"""Engine for personal-assistant platform cleanup: observation, planning, execution.

The assistant host redirects ``VIBELUTION_DATA_HOME`` and does not necessarily
run from the project root, so this engine never guesses the project from
configuration constants. Callers pass an explicit ``project_root``; storage
paths are resolved through ``vibelution_storage`` and fail closed whenever the
project identity or migration marker cannot prove them.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.assistant_runtime import platform_cleanup_utils as utils
from core.infrastructure.file_lock import cross_process_file_lock
from vibelution_storage import (
    ProjectIdentityError,
    ProjectStoragePaths,
    resolve_project_storage_paths,
    storage_migration_complete,
    storage_migration_state_path,
)

ENGINE_VERSION = 1
PLAN_SCHEMA_VERSION = 1
PLAN_TTL_SECONDS = 1800
PLAN_RETENTION_SECONDS = 24 * 3600
MAX_PLAN_RULES = 15
MAX_PLAN_ITEMS = 200
MAX_ITEM_IDS = 200
DEFAULT_PLAN_MAX_BYTES = 4 * 1024 ** 3
MAX_PLAN_MAX_BYTES = 20 * 1024 ** 3
MAX_QUARANTINE_BYTES = 8 * 1024 ** 3
MAX_PUBLIC_SAMPLES = 20
MAX_RESULT_ITEMS = 50
MAX_OVERVIEW_SAMPLES = 5
MAX_LEDGER_BYTES = 1024 * 1024
LEDGER_KEEP_LINES = 200
LEDGER_RECENT_RUNS = 5

CATEGORY_SPECS: dict[str, dict[str, Any]] = {
    "frontend_builds": {
        "title": "旧前端构建",
        "description": "清理 web/.vibelution-builds 中未被活动版本、在用后端和最新保留窗口保护的旧前端 release 与过期 staging。",
        "risk": "regenerable",
        "cleanupMode": "delete",
        "defaultOlderThanDays": 7,
        "minOlderThanDays": 1,
        "defaultKeepNewest": 5,
        "minKeepNewest": 2,
        "provider": "files",
    },
    "runtime_scenes": {
        "title": "运行现场日志",
        "description": "清理 logs/runtime_scenes 中已停止且超出年龄与数量保留窗口的运行现场诊断包。",
        "risk": "regenerable",
        "cleanupMode": "delete",
        "defaultOlderThanDays": 30,
        "minOlderThanDays": 7,
        "defaultKeepNewest": 10,
        "minKeepNewest": 2,
        "provider": "files",
    },
    "project_snapshots": {
        "title": "项目快照备份",
        "description": "将 backups/project-snapshots 中超出保留窗口的旧项目快照移入隔离区，保留期内可人工恢复。",
        "risk": "user_data",
        "cleanupMode": "quarantine",
        "quarantineRetentionDays": 14,
        "defaultOlderThanDays": 30,
        "minOlderThanDays": 7,
        "defaultKeepNewest": 5,
        "minKeepNewest": 1,
        "provider": "files",
    },
    "hot_restart_failure_packages": {
        "title": "热重启失败诊断包",
        "description": "清理 runtime-manager/hot-restart/failure-packages 中超出保留窗口的旧失败诊断包。",
        "risk": "regenerable",
        "cleanupMode": "delete",
        "defaultOlderThanDays": 30,
        "minOlderThanDays": 7,
        "defaultKeepNewest": 10,
        "minKeepNewest": 1,
        "provider": "files",
    },
    "desktop_shell_packages": {
        "title": "桌面壳旧托管包",
        "description": "清理桌面壳 Launcher/managed-desktop 中非活动、未被进程使用的旧托管包与残留 staging。",
        "risk": "regenerable",
        "cleanupMode": "delete",
        "defaultOlderThanDays": 7,
        "minOlderThanDays": 1,
        "defaultKeepNewest": 1,
        "minKeepNewest": 0,
        "provider": "files",
    },
    "repo_desktop_staging": {
        "title": "项目桌面壳暂存",
        "description": "清理项目 dist/desktop-staging 旧暂存构建与已放弃的 dist/.desktop-shell-build-* 残留目录。",
        "risk": "regenerable",
        "cleanupMode": "delete",
        "defaultOlderThanDays": 2,
        "minOlderThanDays": 1,
        "defaultKeepNewest": 0,
        "minKeepNewest": 0,
        "provider": "files",
    },
    "deleted_session_residue": {
        "title": "已删除会话残留",
        "description": "清理带有效 .session_deleted 墓碑且不在活跃会话表中的已删除会话工作区残留；归档会话不清理。",
        "risk": "user_data",
        "cleanupMode": "quarantine",
        "quarantineRetentionDays": 7,
        "defaultOlderThanDays": 7,
        "minOlderThanDays": 1,
        "defaultKeepNewest": 0,
        "minKeepNewest": 0,
        "provider": "sessions",
    },
    "archived_sessions": {
        "title": "已归档会话",
        "description": "清理真正已归档且未受保护的旧会话：执行时经项目后端原生会话删除，再把会话工作区移入隔离区保留 7 天；活跃会话、Agent 直接绑定、任务引用、有子会话或运行中的会话保持保护。",
        "risk": "user_data",
        "cleanupMode": "quarantine",
        "quarantineRetentionDays": 7,
        "defaultOlderThanDays": 7,
        "minOlderThanDays": 1,
        "defaultKeepNewest": 0,
        "minKeepNewest": 0,
        "provider": "archived_sessions",
    },
    "stale_session_records": {
        "title": "失效会话目录记录",
        "description": "清理目录索引中已归档/退役、没有运行态正文且无受保护绑定、子会话、账本依赖或活动工作区的旧会话记录（含历史测试类隐藏记录）；只删目录记录，不动会话正文与工作区。",
        "risk": "runtime_history",
        "cleanupMode": "delete",
        "defaultOlderThanDays": 3,
        "minOlderThanDays": 1,
        "defaultKeepNewest": 0,
        "minKeepNewest": 0,
        "provider": "archived_sessions",
    },
    "archived_agents": {
        "title": "已归档 Agent",
        "description": "经原生审批彻底清除已归档且不受保护的旧 Agent（含其私有工作区及相关会话/绑定）；系统/受保护 Agent 与 active Agent 永不进入候选，执行不可恢复。",
        "risk": "user_data",
        "cleanupMode": "delete",
        "defaultOlderThanDays": 3,
        "minOlderThanDays": 1,
        "defaultKeepNewest": 0,
        "minKeepNewest": 0,
        "provider": "archived_agents",
    },
    "dead_instance_storage": {
        "title": "已确证死亡的实例存储",
        "description": "清理已确证不再被任何活动实例使用的旧实例存储目录。",
        "risk": "regenerable",
        "cleanupMode": "delete",
        "defaultOlderThanDays": 7,
        "minOlderThanDays": 1,
        "defaultKeepNewest": 0,
        "minKeepNewest": 0,
        "provider": "instances",
    },
    "runtime_manager_results": {
        "title": "运行控制面旧回执",
        "description": "清理 runtime-manager/results 中不在待处理队列引用且超出保留窗口的旧命令终态回执。",
        "risk": "runtime_history",
        "cleanupMode": "delete",
        "defaultOlderThanDays": 30,
        "minOlderThanDays": 7,
        "defaultKeepNewest": 100,
        "minKeepNewest": 10,
        "provider": "runtime",
    },
    "terminal_work_runs": {
        "title": "终态工作运行快照",
        "description": "清理 runtime-manager/work_runs 中已终结且超出保留窗口的旧工作运行快照。",
        "risk": "runtime_history",
        "cleanupMode": "delete",
        "defaultOlderThanDays": 30,
        "minOlderThanDays": 7,
        "defaultKeepNewest": 20,
        "minKeepNewest": 1,
        "provider": "runtime",
    },
    "log_files": {
        "title": "旧日志文件",
        "description": "分析并清理允许日志根内超出年龄与每组保留窗口的旧日志（轮转副本、旧会话日志与调试 payload、旧工作区转录、旧 runtime-manager 日志等）；正在写入的活动日志基名受保护，runtime_scenes 由专门类别管理不重复清理。",
        "risk": "runtime_history",
        "cleanupMode": "delete",
        "defaultOlderThanDays": 7,
        "minOlderThanDays": 1,
        "defaultKeepNewest": 5,
        "minKeepNewest": 0,
        "provider": "logs",
    },
    "quarantine_expired": {
        "title": "隔离区到期条目",
        "description": "清理隔离区中已超过保留期（expiresAt <= 当前时间）的条目。",
        "risk": "regenerable",
        "cleanupMode": "delete",
        "defaultOlderThanDays": 0,
        "minOlderThanDays": 0,
        "defaultKeepNewest": 0,
        "minKeepNewest": 0,
        "provider": "engine",
    },
}

CATEGORY_ORDER: tuple[str, ...] = tuple(CATEGORY_SPECS.keys())

_PLAN_ID_RE = re.compile(r"^pcp_[0-9a-f]{32}$")
_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")
_ITEM_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_SAFE_ERROR_RE = re.compile(r"^[a-z0-9_]+$")

_PROVIDER_MODULES = {
    "files": "core.assistant_runtime.platform_cleanup_files",
    "sessions": "core.assistant_runtime.platform_cleanup_sessions",
    "archived_sessions": "core.assistant_runtime.platform_cleanup_archived_sessions",
    "archived_agents": "core.assistant_runtime.platform_cleanup_archived_agents",
    "logs": "core.assistant_runtime.platform_cleanup_logs",
    "instances": "core.assistant_runtime.platform_cleanup_instances",
    "runtime": "core.assistant_runtime.platform_cleanup_runtime",
}
_DATA_CATEGORIES = frozenset(
    {
        "project_snapshots",
        "deleted_session_residue",
        "archived_sessions",
        "stale_session_records",
        "archived_agents",
        "dead_instance_storage",
        "quarantine_expired",
    }
)
_RUNTIME_CATEGORIES = frozenset(
    {
        "runtime_scenes",
        "hot_restart_failure_packages",
        "runtime_manager_results",
        "terminal_work_runs",
        "log_files",
    }
)
_SAFE_UTIL_ERRORS = frozenset(
    {
        "unsafe_resource_link",
        "unsafe_resource_path",
        "unsafe_resource_type",
        "shared_resource_hardlink",
        "scan_budget_exceeded",
        "quarantine_cross_device",
        "quarantine_target_exists",
        "quarantine_empty_sources",
    }
)


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------


def _now(now: float | None) -> float:
    return time.time() if now is None else float(now)


def _iso_utc(timestamp: float) -> str:
    return datetime.fromtimestamp(float(timestamp), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_utc(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        return parsed.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def _safe_error(error: BaseException) -> str:
    if isinstance(error, ValueError):
        text = str(error).strip()
        if text in _SAFE_UTIL_ERRORS or (text and _SAFE_ERROR_RE.fullmatch(text)):
            return text
    return type(error).__name__


def _cleanup_root_error(errors: dict[str, str]) -> str:
    for key in (
        "project_snapshots",
        "deleted_session_residue",
        "archived_sessions",
        "stale_session_records",
        "archived_agents",
        "quarantine_expired",
    ):
        value = errors.get(key)
        if value:
            return value
    return "storage_unavailable"


# ---------------------------------------------------------------------------
# Context resolution
# ---------------------------------------------------------------------------


def _resolve_root(project_root: Path | str) -> Path:
    raw = str(project_root or "").strip()
    if not raw:
        raise ValueError("project_root_required")
    root = Path(raw).expanduser()
    try:
        return root.resolve()
    except OSError:
        return root.absolute()


def _migration_marker_state(paths: ProjectStoragePaths) -> str:
    try:
        marker = storage_migration_state_path(paths)
        if utils.is_reparse_point(marker):
            return "invalid"
        if not marker.exists():
            return "absent"
        return "complete" if storage_migration_complete(paths) else "invalid"
    except Exception:
        return "invalid"


def _build_context(
    project_root: Path | str,
    projects_home: Path | str | None,
) -> tuple[Path, dict[str, Any], dict[str, str]]:
    root = _resolve_root(project_root)
    paths: ProjectStoragePaths | None = None
    try:
        paths = resolve_project_storage_paths(root, projects_home=projects_home)
    except (ProjectIdentityError, OSError, ValueError):
        paths = None
    projects_home_value: Path | None = None
    if paths is not None:
        projects_home_value = paths.projects_home
    elif projects_home is not None:
        try:
            projects_home_value = Path(projects_home).expanduser().resolve()
        except OSError:
            projects_home_value = Path(projects_home)
    context: dict[str, Any] = {
        "root": root,
        "paths": paths,
        "data": None,
        "runtime": None,
        "logs": None,
        "projects_home": projects_home_value,
        "current_instance_id": paths.instance_id if paths is not None else "",
        "project_id": paths.project_id if paths is not None else "",
        "cleanup_root": None,
        "quarantine_root": None,
    }
    errors: dict[str, str] = {}
    if paths is None:
        context["runtime"] = root / ".runtime"
        context["logs"] = root / "logs"
        for category in _DATA_CATEGORIES:
            errors[category] = "storage_unavailable"
        return root, context, errors
    marker_state = _migration_marker_state(paths)
    if marker_state == "complete":
        data = paths.data
        cleanup_root = data / ".cleanup"
        context["data"] = data
        context["runtime"] = paths.runtime
        context["logs"] = paths.logs
        context["cleanup_root"] = cleanup_root
        context["quarantine_root"] = cleanup_root / "quarantine"
        return root, context, errors
    if marker_state == "absent":
        context["runtime"] = root / ".runtime"
        context["logs"] = root / "logs"
        for category in _DATA_CATEGORIES:
            errors[category] = "storage_migration_incomplete"
        return root, context, errors
    for category in _DATA_CATEGORIES | _RUNTIME_CATEGORIES:
        errors[category] = "storage_migration_invalid"
    return root, context, errors


# ---------------------------------------------------------------------------
# Item helpers and provider dispatch
# ---------------------------------------------------------------------------


def _item_id(item: dict) -> str:
    value = item.get("id")
    return value if isinstance(value, str) else ""


def _item_size(item: dict) -> int:
    value = item.get("sizeBytes")
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
        return int(value)
    return 0


def _item_modified(item: dict) -> float:
    value = item.get("modifiedAt")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return float(value)
        except (TypeError, ValueError, OverflowError):
            return 0.0
    return 0.0


def _engine_item(
    *,
    item_id: str,
    name: str,
    source: str,
    size: int,
    modified: float,
    eligible: bool,
    protected: bool,
    reason: str,
    detail: dict,
    target: Any,
) -> dict:
    protected_value = bool(protected)
    return {
        "id": item_id,
        "name": name,
        "source": source,
        "sizeBytes": int(size),
        "modifiedAt": float(modified),
        "eligible": bool(eligible and not protected_value),
        "protected": protected_value,
        "reason": str(reason),
        "detail": detail if isinstance(detail, dict) else {},
        "target": target,
    }


def _public_item(item: dict, *, now: float) -> dict:
    modified = _item_modified(item)
    age_days = int(max(0.0, now - modified) // 86400)
    detail = item.get("detail")
    return {
        "id": _item_id(item),
        "name": str(item.get("name") or ""),
        "source": str(item.get("source") or ""),
        "sizeBytes": _item_size(item),
        "modifiedAt": _iso_utc(modified),
        "ageDays": age_days,
        "reason": str(item.get("reason") or ""),
        "detail": detail if isinstance(detail, dict) else {},
    }


def _provider_result(
    status: str,
    *,
    released: int = 0,
    quarantine: int = 0,
    quarantine_id: str = "",
    error: str = "",
    detail: str = "",
) -> dict:
    return {
        "status": status,
        "releasedBytes": max(0, int(released)),
        "quarantineBytes": max(0, int(quarantine)),
        "quarantineId": str(quarantine_id or ""),
        "error": str(error or ""),
        "detail": str(detail or ""),
    }


def _scan_category(
    category: str,
    *,
    root: Path,
    context: dict[str, Any],
    criteria: dict[str, Any],
    now: float,
    errors: dict[str, str],
) -> dict:
    if errors.get(category):
        return {"ok": False, "error": errors[category], "items": [], "policy": "", "summary": {}}
    spec = CATEGORY_SPECS.get(category)
    if spec is None:
        return {"ok": False, "error": "unknown_category", "items": [], "policy": "", "summary": {}}
    provider = spec["provider"]
    if provider == "engine":
        try:
            raw = _scan_quarantine_expired(
                root=root, context=context, criteria=criteria, now=now
            )
        except Exception:
            return {"ok": False, "error": "scan_failed", "items": [], "policy": "", "summary": {}}
        if isinstance(raw, dict):
            summary = raw.get("summary")
            raw["summary"] = summary if isinstance(summary, dict) else {}
        return raw
    module_name = _PROVIDER_MODULES.get(provider)
    try:
        module = importlib.import_module(module_name) if module_name else None
    except Exception:
        module = None
    if module is None:
        return {"ok": False, "error": "provider_unavailable", "items": [], "policy": "", "summary": {}}
    try:
        raw = module.scan(root, category, now=now, criteria=criteria, context=context)
    except Exception:
        return {"ok": False, "error": "scan_failed", "items": [], "policy": "", "summary": {}}
    if not isinstance(raw, dict):
        return {"ok": False, "error": "provider_contract_invalid", "items": [], "policy": "", "summary": {}}
    ok = bool(raw.get("ok"))
    error = str(raw.get("error") or "")
    if not ok and not error:
        error = "unavailable"
    items = raw.get("items")
    policy = raw.get("policy")
    summary = raw.get("summary")
    return {
        "ok": ok,
        "error": "" if ok else error,
        "items": items if isinstance(items, list) else [],
        "policy": policy if isinstance(policy, str) else "",
        "summary": summary if ok and isinstance(summary, dict) else {},
    }


def _execute_category_item(
    category: str,
    *,
    root: Path,
    context: dict[str, Any],
    fresh: dict,
    now: float,
) -> dict:
    spec = CATEGORY_SPECS[category]
    if spec["provider"] == "engine":
        return _execute_quarantine_expired(context, fresh, now=now)
    module_name = _PROVIDER_MODULES.get(spec["provider"])
    try:
        module = importlib.import_module(module_name) if module_name else None
    except Exception:
        module = None
    if module is None:
        return _provider_result("failed", error="provider_unavailable")
    try:
        result = module.execute_item(root, category, fresh, now=now, context=context)
    except Exception:
        return _provider_result("failed", error="execution_failed")
    if not isinstance(result, dict):
        return _provider_result("failed", error="provider_result_invalid")
    return result


# ---------------------------------------------------------------------------
# Engine-owned quarantine_expired provider
# ---------------------------------------------------------------------------


def _safe_path_size(path: Path) -> int:
    try:
        return utils.path_size_bytes(path)
    except (ValueError, OSError):
        return 0


def _safe_is_dir(path: Path) -> bool:
    try:
        return path.exists() and path.is_dir()
    except OSError:
        return False


def _scan_quarantine_expired(
    *,
    root: Path,
    context: dict[str, Any],
    criteria: dict[str, Any],
    now: float,
) -> dict:
    del root  # signature symmetry with provider scans
    policy = (
        "仅清理隔离区中 status=quarantined 且 expiresAt <= 当前时间的条目；"
        "older_than_days 与 keep_newest 对隔离区到期不生效。"
    )
    cleanup_root = context.get("cleanup_root")
    quarantine_root = context.get("quarantine_root")
    if cleanup_root is None or quarantine_root is None:
        return {"ok": False, "error": "storage_unavailable", "items": [], "policy": policy}
    qroot = Path(quarantine_root)
    if utils.is_reparse_point(qroot):
        return {"ok": False, "error": "unsafe_quarantine_directory", "items": [], "policy": policy}
    try:
        if not qroot.exists():
            return {"ok": True, "error": "", "items": [], "policy": policy}
        if not qroot.is_dir():
            return {"ok": False, "error": "quarantine_directory_unreadable", "items": [], "policy": policy}
        children = list(qroot.iterdir())
    except OSError:
        return {"ok": False, "error": "quarantine_directory_unreadable", "items": [], "policy": policy}

    raw_criteria = criteria if isinstance(criteria, dict) else {}
    raw_ids = raw_criteria.get("item_ids")
    item_ids = {str(item) for item in raw_ids} if isinstance(raw_ids, (list, tuple, set)) else None
    items: list[dict] = []
    for entry_dir in children:
        if utils.is_reparse_point(entry_dir):
            continue
        try:
            if not entry_dir.is_dir():
                continue
            modified = float(entry_dir.lstat().st_mtime)
        except OSError:
            continue
        entry_label = entry_dir.name
        item_id = f"quarantine:{entry_label}"
        manifest_path = entry_dir / "manifest.json"
        manifest: dict | None = None
        bad_reason = ""
        if utils.is_reparse_point(manifest_path):
            bad_reason = "manifest_invalid"
        else:
            try:
                loaded = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else None
            except (OSError, ValueError, TypeError):
                loaded = None
            if isinstance(loaded, dict):
                manifest = loaded
            else:
                bad_reason = "manifest_invalid"
        expires_at: float | None = None
        if manifest is not None:
            schema_ok = type(manifest.get("schemaVersion")) is int and manifest.get("schemaVersion") == 1
            entry_ok = isinstance(manifest.get("entryId"), str) and manifest.get("entryId") == entry_label
            status_ok = manifest.get("status") == "quarantined"
            expires_at = _parse_iso_utc(manifest.get("expiresAt"))
            total_raw = manifest.get("totalBytes")
            total_ok = type(total_raw) is int and total_raw >= 0
            if not (schema_ok and entry_ok and status_ok and expires_at is not None and total_ok):
                bad_reason = "manifest_invalid"
        payload_dir = entry_dir / "payload"
        payload_ok = not utils.is_reparse_point(payload_dir) and _safe_is_dir(payload_dir)
        if manifest is not None and not bad_reason and not payload_ok:
            bad_reason = "payload_invalid"
        tree: list[tuple[Path, int, int, int]] | None = None
        if manifest is not None and not bad_reason:
            try:
                tree = utils.safe_tree(entry_dir)
            except ValueError as exc:
                bad_reason = str(exc) or "unsafe_resource_link"
            except OSError:
                bad_reason = "entry_unreadable"
        if bad_reason:
            items.append(
                _engine_item(
                    item_id=item_id,
                    name=entry_label,
                    source=f".cleanup/quarantine/{entry_label}",
                    size=_safe_path_size(entry_dir),
                    modified=modified,
                    eligible=False,
                    protected=True,
                    reason=bad_reason,
                    detail={},
                    target=entry_dir,
                )
            )
            continue
        payload_bytes = 0
        for file_path, size, _mtime_ns, _inode in tree or []:
            try:
                if file_path.is_relative_to(payload_dir):
                    payload_bytes += int(size)
            except (ValueError, OSError):
                continue
        manifest_total = int(manifest.get("totalBytes") or 0)  # type: ignore[union-attr]
        size = max(manifest_total, payload_bytes)
        detail = {
            "expiresAt": _iso_utc(expires_at) if expires_at is not None else "",
            "sourceCategory": str(manifest.get("sourceCategory") or ""),  # type: ignore[union-attr]
        }
        if item_ids is not None and item_id not in item_ids:
            reason = "not_selected"
            eligible = False
        elif expires_at is not None and expires_at <= now:
            reason = "eligible"
            eligible = True
        else:
            reason = "not_expired"
            eligible = False
        items.append(
            _engine_item(
                item_id=item_id,
                name=entry_label,
                source=f".cleanup/quarantine/{entry_label}",
                size=size,
                modified=modified,
                eligible=eligible,
                protected=False,
                reason=reason,
                detail=detail,
                target=entry_dir,
            )
        )
    items.sort(key=lambda item: str(item.get("id") or ""))
    return {"ok": True, "error": "", "items": items, "policy": policy}


def _execute_quarantine_expired(context: dict[str, Any], item: dict, *, now: float) -> dict:
    item_id = _item_id(item)
    if not item_id.startswith("quarantine:"):
        return _provider_result("skipped", error="invalid_item")
    entry_label = item_id[len("quarantine:"):]
    if (
        not entry_label
        or entry_label in {".", ".."}
        or any(character in entry_label for character in ("/", "\\", "\x00"))
    ):
        return _provider_result("skipped", error="invalid_item")
    quarantine_root = context.get("quarantine_root")
    if quarantine_root is None:
        return _provider_result("failed", error="quarantine_unavailable")
    qroot = Path(quarantine_root)
    entry_dir = qroot / entry_label
    if utils.is_reparse_point(qroot) or utils.is_reparse_point(entry_dir):
        return _provider_result("skipped", error="unsafe_target")
    scan = _scan_quarantine_expired(
        root=Path(context.get("root") or qroot),
        context=context,
        criteria={"older_than_days": 0, "keep_newest": 0, "item_ids": [item_id]},
        now=now,
    )
    if not scan.get("ok"):
        return _provider_result("skipped", error="category_unavailable")
    fresh = None
    for candidate in scan.get("items") or []:
        if isinstance(candidate, dict) and candidate.get("id") == item_id:
            fresh = candidate
            break
    if fresh is None:
        return _provider_result("skipped", error="item_missing")
    if fresh.get("protected"):
        return _provider_result("skipped", error="protected")
    if not fresh.get("eligible"):
        return _provider_result("skipped", error=str(fresh.get("reason") or "not_eligible_anymore"))
    target = fresh.get("target")
    if not isinstance(target, Path) or target != entry_dir:
        return _provider_result("skipped", error="unsafe_target")
    try:
        released = utils.remove_path_safely(entry_dir)
    except ValueError as exc:
        code = _safe_error(exc)
        if code in _SAFE_UTIL_ERRORS:
            return _provider_result("skipped", error=code)
        return _provider_result("failed", error=code)
    except OSError as exc:
        return _provider_result("failed", error=_safe_error(exc))
    return _provider_result("deleted", released=released)


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------


def _read_recent_ledger(cleanup_root: Path | str | None) -> list[dict]:
    if cleanup_root is None:
        return []
    path = Path(cleanup_root) / "ledger.jsonl"
    if utils.is_reparse_point(path):
        return []
    try:
        if not path.is_file():
            return []
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    entries: list[dict] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            payload = json.loads(stripped)
        except (ValueError, TypeError):
            continue
        if isinstance(payload, dict):
            entries.append(payload)
    return entries[-LEDGER_RECENT_RUNS:]


def _overview_next_step(totals: dict[str, Any], categories: list[dict]) -> str:
    if totals.get("cleanableBytes", 0) > 0:
        return "先确认要清理的类别与保留策略，再用 platform_cleanup_plan 生成计划；确认计划后再执行清理。"
    unavailable = [str(entry.get("category") or "") for entry in categories if not entry.get("available")]
    if unavailable:
        return "部分类别暂不可用，请先确认其存储或运行状态后再规划清理。"
    return "当前默认条件下没有符合条件的可清理条目；如需清理可调整各分类的保留条件。"


def overview(
    project_root: Path | str,
    *,
    now: float | None = None,
    projects_home: Path | str | None = None,
) -> dict:
    """Read-only snapshot of all cleanup categories, totals and quarantine state."""
    current_time = _now(now)
    root, context, errors = _build_context(project_root, projects_home)
    categories: list[dict] = []
    totals = {
        "cleanableBytes": 0,
        "directBytes": 0,
        "quarantineBytes": 0,
        "protectedBytes": 0,
        "retainedCount": 0,
    }
    quarantine_summary = {
        "activeCount": 0,
        "activeBytes": 0,
        "expiredCount": 0,
        "expiredBytes": 0,
        "maxBytes": MAX_QUARANTINE_BYTES,
    }
    quarantine_scan: dict | None = None
    for category in CATEGORY_ORDER:
        spec = CATEGORY_SPECS[category]
        if category == "quarantine_expired":
            criteria = {"older_than_days": 0, "keep_newest": 0, "item_ids": None}
        else:
            criteria = {
                "older_than_days": int(spec["defaultOlderThanDays"]),
                "keep_newest": int(spec["defaultKeepNewest"]),
                "item_ids": None,
            }
        try:
            scan = _scan_category(
                category, root=root, context=context, criteria=criteria, now=current_time, errors=errors
            )
        except Exception:
            scan = {"ok": False, "error": "scan_failed", "items": [], "policy": ""}
        if category == "quarantine_expired":
            quarantine_scan = scan
        available = bool(scan.get("ok"))
        error = "" if available else str(scan.get("error") or "unavailable")
        raw_items = scan.get("items") if available else []
        items = [item for item in raw_items if isinstance(item, dict)] if isinstance(raw_items, list) else []
        total_count = len(items)
        total_bytes = 0
        eligible_count = 0
        eligible_bytes = 0
        protected_count = 0
        protected_bytes = 0
        retained_count = 0
        eligible_items: list[dict] = []
        other_items: list[dict] = []
        for item in items:
            size = _item_size(item)
            total_bytes += size
            protected = bool(item.get("protected"))
            eligible = bool(item.get("eligible")) and not protected
            if eligible:
                eligible_count += 1
                eligible_bytes += size
                eligible_items.append(item)
            elif protected:
                protected_count += 1
                protected_bytes += size
            else:
                retained_count += 1
            if not eligible:
                other_items.append(item)
        if available:
            totals["cleanableBytes"] += eligible_bytes
            if spec["cleanupMode"] == "quarantine":
                totals["quarantineBytes"] += eligible_bytes
            else:
                totals["directBytes"] += eligible_bytes
            totals["protectedBytes"] += protected_bytes
            totals["retainedCount"] += retained_count
        ordered_samples = sorted(
            eligible_items, key=lambda item: (_item_modified(item), _item_id(item))
        ) + sorted(other_items, key=lambda item: (_item_modified(item), _item_id(item)))
        samples = [_public_item(item, now=current_time) for item in ordered_samples[:MAX_OVERVIEW_SAMPLES]]
        categories.append(
            {
                "category": category,
                "title": spec["title"],
                "description": spec["description"],
                "risk": spec["risk"],
                "cleanupMode": spec["cleanupMode"],
                "quarantineRetentionDays": spec.get("quarantineRetentionDays"),
                "policy": scan.get("policy") if available and isinstance(scan.get("policy"), str) else "",
                "summary": (
                    scan.get("summary")
                    if available and isinstance(scan.get("summary"), dict)
                    else {}
                ),
                "available": available,
                "error": error,
                "totalCount": total_count,
                "totalBytes": total_bytes,
                "eligibleCount": eligible_count,
                "eligibleBytes": eligible_bytes,
                "protectedCount": protected_count,
                "protectedBytes": protected_bytes,
                "retainedCount": retained_count,
                "samples": samples,
            }
        )

    if isinstance(quarantine_scan, dict) and quarantine_scan.get("ok"):
        for item in quarantine_scan.get("items") or []:
            if not isinstance(item, dict) or item.get("protected"):
                continue
            size = _item_size(item)
            if bool(item.get("eligible")) and not bool(item.get("protected")):
                quarantine_summary["expiredCount"] += 1
                quarantine_summary["expiredBytes"] += size
            elif item.get("reason") == "not_expired":
                quarantine_summary["activeCount"] += 1
                quarantine_summary["activeBytes"] += size

    result: dict[str, Any] = {
        "action": "platform_cleanup_overview",
        "ok": True,
        "status": "observed",
        "generatedAt": _iso_utc(current_time),
        "totals": totals,
        "quarantine": quarantine_summary,
        "categories": categories,
        "lastRuns": _read_recent_ledger(context.get("cleanup_root")),
        "nextStep": _overview_next_step(totals, categories),
    }
    project_id = context.get("project_id")
    if project_id:
        result["projectId"] = project_id
    return result


# ---------------------------------------------------------------------------
# Plan
# ---------------------------------------------------------------------------


def _normalize_rules(rules: Any) -> list[dict]:
    if not isinstance(rules, list) or not (1 <= len(rules) <= MAX_PLAN_RULES):
        raise ValueError("invalid_rules")
    normalized: list[dict] = []
    seen: set[str] = set()
    for rule in rules:
        if not isinstance(rule, dict):
            raise ValueError("invalid_rule")
        unknown = set(rule.keys()) - {"category", "older_than_days", "keep_newest", "item_ids"}
        if unknown:
            raise ValueError("invalid_rule_key")
        category = rule.get("category")
        if not isinstance(category, str) or category not in CATEGORY_SPECS:
            raise ValueError("invalid_rule_category")
        if category in seen:
            raise ValueError("duplicate_rule_category")
        seen.add(category)
        spec = CATEGORY_SPECS[category]
        raw_older = rule.get("older_than_days")
        if raw_older is None:
            older_days = int(spec["defaultOlderThanDays"])
        else:
            if type(raw_older) is not int:
                raise ValueError("invalid_older_than_days")
            if category == "quarantine_expired":
                if not (0 <= raw_older <= 3650):
                    raise ValueError("invalid_older_than_days")
            elif not (1 <= raw_older <= 3650):
                raise ValueError("invalid_older_than_days")
            older_days = raw_older
        raw_keep = rule.get("keep_newest")
        if raw_keep is None:
            keep_newest = int(spec["defaultKeepNewest"])
        else:
            if type(raw_keep) is not int or not (0 <= raw_keep <= 1000):
                raise ValueError("invalid_keep_newest")
            if category == "quarantine_expired" and raw_keep != 0:
                raise ValueError("invalid_keep_newest")
            keep_newest = raw_keep
        raw_ids = rule.get("item_ids")
        item_ids: list[str] | None = None
        if raw_ids is not None:
            if not isinstance(raw_ids, list) or not (1 <= len(raw_ids) <= MAX_ITEM_IDS):
                raise ValueError("invalid_item_ids")
            item_ids = []
            for value in raw_ids:
                if not isinstance(value, str) or not _ITEM_ID_RE.fullmatch(value):
                    raise ValueError("invalid_item_id")
                item_ids.append(value)
        if category == "quarantine_expired":
            older_days = 0
            keep_newest = 0
        else:
            older_days = max(older_days, int(spec["minOlderThanDays"]))
            keep_newest = max(keep_newest, int(spec["minKeepNewest"]))
        normalized.append(
            {
                "category": category,
                "older_than_days": older_days,
                "keep_newest": keep_newest,
                "item_ids": item_ids,
            }
        )
    return normalized


def _normalize_max_bytes(max_bytes: Any) -> int:
    if max_bytes is None:
        return DEFAULT_PLAN_MAX_BYTES
    if type(max_bytes) is not int or not (1 <= max_bytes <= MAX_PLAN_MAX_BYTES):
        raise ValueError("invalid_max_bytes")
    return max_bytes


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def _plan_fingerprint(
    *,
    project_root: str,
    rules: list[dict],
    max_bytes: int,
    selected: list[dict],
) -> str:
    payload = {
        "engineVersion": ENGINE_VERSION,
        "projectRoot": project_root,
        "rules": rules,
        "maxBytes": int(max_bytes),
        "selected": [
            {
                "category": str(entry.get("category") or ""),
                "id": str(entry.get("id") or ""),
                "sizeBytes": int(entry.get("sizeBytes") or 0),
            }
            for entry in selected
        ],
    }
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _cleanup_old_plans(plans_dir: Path, *, now: float) -> None:
    try:
        if utils.is_reparse_point(plans_dir) or not plans_dir.is_dir():
            return
        children = list(plans_dir.iterdir())
    except OSError:
        return
    for path in children:
        if utils.is_reparse_point(path):
            continue
        try:
            if not path.is_file():
                continue
            info = path.lstat()
        except OSError:
            continue
        old = (now - float(info.st_mtime)) > PLAN_RETENTION_SECONDS
        if not old:
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                payload = None
            if isinstance(payload, dict) and payload.get("status") != "executing":
                expires = _parse_iso_utc(payload.get("expiresAt"))
                if expires is not None and now > expires:
                    old = True
        if old:
            try:
                path.unlink()
            except OSError:
                pass


def plan_cleanup(
    project_root: Path | str,
    rules: list[dict],
    *,
    max_bytes: int | None = None,
    now: float | None = None,
    projects_home: Path | str | None = None,
) -> dict:
    """Build a bounded, fingerprinted cleanup plan from validated rules."""
    current_time = _now(now)
    normalized_rules = _normalize_rules(rules)
    limit = _normalize_max_bytes(max_bytes)
    root, context, errors = _build_context(project_root, projects_home)
    selected_entries: list[dict] = []
    selected_public: list[dict] = []
    selected_bytes = 0
    deferred_count = 0
    deferred_bytes = 0
    summaries: list[dict] = []
    for rule in normalized_rules:
        category = rule["category"]
        criteria = {
            "older_than_days": rule["older_than_days"],
            "keep_newest": rule["keep_newest"],
            "item_ids": rule["item_ids"],
        }
        scan = _scan_category(
            category, root=root, context=context, criteria=criteria, now=current_time, errors=errors
        )
        if not scan["ok"]:
            error = scan["error"] or "unavailable"
            return {
                "ok": False,
                "status": "blocked",
                "action": "platform_cleanup_plan",
                "error": "category_unavailable",
                "message": f"类别 {category} 暂不可用：{error}",
            }
        eligible_items: list[dict] = []
        for item in scan["items"]:
            if not isinstance(item, dict):
                continue
            item_id = _item_id(item)
            if not item_id:
                continue
            if bool(item.get("eligible")) and not bool(item.get("protected")):
                eligible_items.append(item)
        eligible_items.sort(key=lambda item: (_item_modified(item), _item_id(item)))
        matched_count = len(eligible_items)
        matched_bytes = sum(_item_size(item) for item in eligible_items)
        category_selected_count = 0
        category_selected_bytes = 0
        for item in eligible_items:
            item_id = _item_id(item)
            size = _item_size(item)
            if len(selected_entries) >= MAX_PLAN_ITEMS or selected_bytes + size > limit:
                deferred_count += 1
                deferred_bytes += size
                continue
            detail = item.get("detail")
            selected_entries.append(
                {
                    "category": category,
                    "id": item_id,
                    "name": str(item.get("name") or ""),
                    "source": str(item.get("source") or ""),
                    "sizeBytes": size,
                    "modifiedAt": _item_modified(item),
                    "detail": detail if isinstance(detail, dict) else {},
                }
            )
            selected_public.append(_public_item(item, now=current_time))
            selected_bytes += size
            category_selected_count += 1
            category_selected_bytes += size
        summaries.append(
            {
                "category": category,
                "olderThanDays": rule["older_than_days"],
                "keepNewest": rule["keep_newest"],
                "matchedCount": matched_count,
                "matchedBytes": matched_bytes,
                "selectedCount": category_selected_count,
                "selectedBytes": category_selected_bytes,
            }
        )
    if not selected_entries:
        return {
            "ok": True,
            "action": "platform_cleanup_plan",
            "status": "empty",
            "itemCount": 0,
            "totalBytes": 0,
            "message": "当前条件下没有可清理条目。",
        }
    cleanup_root = context.get("cleanup_root")
    if cleanup_root is None:
        storage_error = _cleanup_root_error(errors)
        return {
            "ok": False,
            "status": "blocked",
            "action": "platform_cleanup_plan",
            "error": "storage_unavailable",
            "message": f"项目存储未就绪，无法保存清理计划：{storage_error}",
        }
    cleanup_root = Path(cleanup_root)
    plans_dir = cleanup_root / "plans"
    plan_id = "pcp_" + secrets.token_hex(16)
    try:
        plans_dir.mkdir(parents=True, exist_ok=True)
        _cleanup_old_plans(plans_dir, now=current_time)
        plan_path = plans_dir / f"{plan_id}.json"
        while plan_path.exists():
            plan_id = "pcp_" + secrets.token_hex(16)
            plan_path = plans_dir / f"{plan_id}.json"
    except OSError:
        return {
            "ok": False,
            "status": "blocked",
            "action": "platform_cleanup_plan",
            "error": "plan_write_failed",
            "message": "清理计划写入失败，请稍后重试。",
        }
    created_iso = _iso_utc(current_time)
    expires_iso = _iso_utc(current_time + PLAN_TTL_SECONDS)
    root_text = str(root)
    fingerprint = _plan_fingerprint(
        project_root=root_text, rules=normalized_rules, max_bytes=limit, selected=selected_entries
    )
    plan_payload = {
        "schemaVersion": PLAN_SCHEMA_VERSION,
        "engineVersion": ENGINE_VERSION,
        "planId": plan_id,
        "createdAt": created_iso,
        "expiresAt": expires_iso,
        "projectRoot": root_text,
        "rules": normalized_rules,
        "maxBytes": limit,
        "selected": selected_entries,
        "totalBytes": selected_bytes,
        "status": "pending",
        "fingerprint": fingerprint,
    }
    try:
        utils.atomic_write_json(plan_path, plan_payload)
    except OSError:
        return {
            "ok": False,
            "status": "blocked",
            "action": "platform_cleanup_plan",
            "error": "plan_write_failed",
            "message": "清理计划写入失败，请稍后重试。",
        }
    quarantine_selected = [
        entry for entry in selected_entries if CATEGORY_SPECS[entry["category"]]["cleanupMode"] == "quarantine"
    ]
    quarantine_notice = ""
    if quarantine_selected:
        days = sorted(
            {
                int(CATEGORY_SPECS[entry["category"]].get("quarantineRetentionDays") or 0)
                for entry in quarantine_selected
            }
        )
        days_text = "/".join(str(day) for day in days)
        quarantine_notice = (
            f"其中 {len(quarantine_selected)} 项会先移入隔离区保留 {days_text} 天，到期后可再次清理；"
            "隔离期内不占直接删除配额，也不计释放字节。"
        )
    return {
        "ok": True,
        "action": "platform_cleanup_plan",
        "status": "planned",
        "planId": plan_id,
        "fingerprint": fingerprint,
        "expiresAt": expires_iso,
        "expiresInSeconds": PLAN_TTL_SECONDS,
        "itemCount": len(selected_entries),
        "totalBytes": selected_bytes,
        "deferredCount": deferred_count,
        "deferredBytes": deferred_bytes,
        "rules": summaries,
        "samples": selected_public[:MAX_PUBLIC_SAMPLES],
        "quarantineNotice": quarantine_notice,
        "nextStep": "确认清理范围后执行 platform_cleanup_execute（需要 planId 与 fingerprint）；计划 30 分钟内有效。",
    }


# ---------------------------------------------------------------------------
# Execute
# ---------------------------------------------------------------------------


def _execute_blocked(error: str, message: str, **extra: Any) -> dict:
    payload: dict[str, Any] = {
        "ok": False,
        "status": "blocked",
        "action": "platform_cleanup_execute",
        "error": str(error),
        "message": str(message),
    }
    payload.update(extra)
    return payload


def _validate_stored_plan(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    required = {
        "schemaVersion",
        "engineVersion",
        "planId",
        "createdAt",
        "expiresAt",
        "projectRoot",
        "rules",
        "maxBytes",
        "selected",
        "totalBytes",
        "status",
        "fingerprint",
    }
    if not required.issubset(payload.keys()):
        return False
    schema_version = payload.get("schemaVersion")
    engine_version = payload.get("engineVersion")
    if type(schema_version) is not int or schema_version != PLAN_SCHEMA_VERSION:
        return False
    if type(engine_version) is not int or engine_version != ENGINE_VERSION:
        return False
    plan_id_value = payload.get("planId")
    if not isinstance(plan_id_value, str) or not _PLAN_ID_RE.fullmatch(plan_id_value):
        return False
    if not isinstance(payload.get("createdAt"), str) or not isinstance(payload.get("expiresAt"), str):
        return False
    if _parse_iso_utc(payload.get("expiresAt")) is None:
        return False
    project_root_value = payload.get("projectRoot")
    if not isinstance(project_root_value, str) or not project_root_value:
        return False
    max_bytes = payload.get("maxBytes")
    if type(max_bytes) is not int or not (1 <= max_bytes <= MAX_PLAN_MAX_BYTES):
        return False
    total_bytes = payload.get("totalBytes")
    if type(total_bytes) is not int or total_bytes < 0:
        return False
    if not isinstance(payload.get("status"), str):
        return False
    fingerprint_value = payload.get("fingerprint")
    if not isinstance(fingerprint_value, str) or not _FINGERPRINT_RE.fullmatch(fingerprint_value):
        return False
    rules = payload.get("rules")
    if not isinstance(rules, list) or not (1 <= len(rules) <= MAX_PLAN_RULES):
        return False
    seen_categories: set[str] = set()
    for rule in rules:
        if not isinstance(rule, dict):
            return False
        category = rule.get("category")
        if not isinstance(category, str) or category not in CATEGORY_SPECS or category in seen_categories:
            return False
        seen_categories.add(category)
        older = rule.get("older_than_days")
        keep = rule.get("keep_newest")
        if type(older) is not int or not (0 <= older <= 3650):
            return False
        if type(keep) is not int or not (0 <= keep <= 1000):
            return False
        ids = rule.get("item_ids")
        if ids is not None:
            if not isinstance(ids, list) or not (1 <= len(ids) <= MAX_ITEM_IDS):
                return False
            if any(not isinstance(value, str) or not _ITEM_ID_RE.fullmatch(value) for value in ids):
                return False
    selected = payload.get("selected")
    if not isinstance(selected, list) or not selected or len(selected) > MAX_PLAN_ITEMS:
        return False
    for entry in selected:
        if not isinstance(entry, dict):
            return False
        category = entry.get("category")
        if not isinstance(category, str) or category not in CATEGORY_SPECS:
            return False
        item_id = entry.get("id")
        if not isinstance(item_id, str) or not item_id:
            return False
        size = entry.get("sizeBytes")
        if type(size) is not int or size < 0:
            return False
        if not isinstance(entry.get("name"), str) or not isinstance(entry.get("source"), str):
            return False
        modified = entry.get("modifiedAt")
        if not isinstance(modified, (int, float)) or isinstance(modified, bool):
            return False
        if "detail" not in entry or not isinstance(entry.get("detail"), dict):
            return False
    return True


def _stored_fingerprint(stored: dict) -> str | None:
    try:
        return _plan_fingerprint(
            project_root=str(stored["projectRoot"]),
            rules=stored["rules"],
            max_bytes=int(stored["maxBytes"]),
            selected=stored["selected"],
        )
    except (KeyError, TypeError, ValueError):
        return None


def _append_ledger(path: Path, entry: dict) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if utils.is_reparse_point(path):
            return False
        try:
            size = path.stat().st_size if path.exists() else 0
        except OSError:
            size = 0
        if size > MAX_LEDGER_BYTES:
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                lines = []
            kept = [line for line in lines if line.strip()][-LEDGER_KEEP_LINES:]
            temp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
            try:
                with temp.open("w", encoding="utf-8", newline="\n") as handle:
                    for line in kept:
                        handle.write(line + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp, path)
            finally:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
        line = json.dumps(entry, sort_keys=True, separators=(",", ":"))
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return True
    except OSError:
        return False


def _quarantined_bytes(cleanup_root: Path) -> int:
    quarantine_root = cleanup_root / "quarantine"
    if utils.is_reparse_point(quarantine_root):
        return MAX_QUARANTINE_BYTES
    try:
        if not quarantine_root.exists() or not quarantine_root.is_dir():
            return 0
        children = list(quarantine_root.iterdir())
    except OSError:
        return MAX_QUARANTINE_BYTES
    total = 0
    for entry_dir in children:
        if utils.is_reparse_point(entry_dir):
            continue
        try:
            if not entry_dir.is_dir():
                continue
        except OSError:
            continue
        manifest_path = entry_dir / "manifest.json"
        if utils.is_reparse_point(manifest_path):
            continue
        try:
            if not manifest_path.is_file():
                continue
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(payload, dict) or payload.get("status") != "quarantined":
            continue
        value = payload.get("totalBytes")
        if type(value) is int and value > 0:
            total += value
    return total


def _result_item(
    category: str,
    item_id: str,
    name: str,
    source: str,
    status: str,
    size: int,
    released: int,
    quarantine: int,
    error: str,
) -> dict:
    return {
        "category": str(category),
        "id": str(item_id),
        "name": str(name),
        "source": str(source),
        "status": status,
        "sizeBytes": int(size),
        "releasedBytes": int(released),
        "quarantineBytes": int(quarantine),
        "error": str(error or ""),
    }


def _execute_locked(
    *,
    root: Path,
    context: dict[str, Any],
    errors: dict[str, str],
    cleanup_root: Path,
    plan_id: str,
    fingerprint: str,
    now: float,
) -> dict:
    plan_path = cleanup_root / "plans" / f"{plan_id}.json"
    if not plan_path.exists() and not plan_path.is_symlink():
        return _execute_blocked("plan_not_found", "找不到对应的清理计划，请重新生成计划。")
    if utils.is_reparse_point(plan_path) or not plan_path.is_file():
        return _execute_blocked("plan_invalid", "清理计划文件无效。")
    try:
        stored = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return _execute_blocked("plan_invalid", "清理计划文件无法解析。")
    if not _validate_stored_plan(stored):
        return _execute_blocked("plan_invalid", "清理计划字段缺失或格式无效。")
    if stored.get("planId") != plan_id:
        return _execute_blocked("plan_mismatch", "清理计划与请求的 planId 不一致。")
    stored_root = str(stored.get("projectRoot") or "")
    try:
        root_matches = os.path.normcase(stored_root) == os.path.normcase(str(root))
    except (TypeError, ValueError):
        root_matches = False
    if not root_matches:
        return _execute_blocked("plan_mismatch", "清理计划属于其他项目，拒绝执行。")
    recomputed = _stored_fingerprint(stored)
    stored_fingerprint = str(stored.get("fingerprint") or "")
    if recomputed != stored_fingerprint or stored_fingerprint != fingerprint:
        return _execute_blocked("plan_tampered", "清理计划内容或 fingerprint 校验不一致，拒绝执行。")
    expires_at = _parse_iso_utc(stored.get("expiresAt"))
    if expires_at is None:
        return _execute_blocked("plan_invalid", "清理计划缺少有效过期时间。")
    if now > expires_at:
        return _execute_blocked("plan_expired", "清理计划已过期，请重新生成计划。")
    status_value = str(stored.get("status") or "")
    if status_value == "executing":
        return _execute_blocked(
            "plan_execution_state_unknown",
            "该计划正在执行或上次执行中断，状态未知，不会重复执行。",
            startedAt=str(stored.get("startedAt") or ""),
        )
    if status_value == "completed":
        receipt = stored.get("receipt")
        return _execute_blocked(
            "plan_already_used",
            "该清理计划已经执行过，不会重复执行。",
            receipt=receipt if isinstance(receipt, dict) else {},
        )
    if status_value != "pending":
        return _execute_blocked("plan_state_invalid", f"清理计划状态无效：{status_value}")

    stored["status"] = "executing"
    stored["startedAt"] = _iso_utc(now)
    try:
        utils.atomic_write_json(plan_path, stored)
    except OSError:
        return _execute_blocked("plan_write_failed", "清理计划状态写入失败，请稍后重试。")

    selected: list[dict] = stored["selected"]
    rules_by_category: dict[str, dict] = {
        str(rule.get("category")): rule for rule in stored["rules"] if isinstance(rule, dict)
    }
    plan_categories: list[str] = []
    for entry in selected:
        category = str(entry.get("category") or "")
        if category not in plan_categories:
            plan_categories.append(category)
    planned_total_bytes = sum(int(entry.get("sizeBytes") or 0) for entry in selected)
    category_scans: dict[str, dict] = {}
    fresh_maps: dict[str, dict[str, dict]] = {}
    quarantine_used: int | None = None
    results: list[dict] = []
    deleted_count = 0
    quarantined_count = 0
    skipped_count = 0
    failed_count = 0
    released_total = 0
    quarantined_total = 0
    internal_error = ""

    try:
        for entry in selected:
            category = str(entry.get("category") or "")
            item_id = str(entry.get("id") or "")
            planned_size = int(entry.get("sizeBytes") or 0)
            planned_name = str(entry.get("name") or "")
            planned_source = str(entry.get("source") or "")
            spec = CATEGORY_SPECS[category]
            if category not in category_scans:
                rule = rules_by_category.get(category) or {}
                criteria = {
                    "older_than_days": int(rule.get("older_than_days") or 0),
                    "keep_newest": int(rule.get("keep_newest") or 0),
                    "item_ids": rule.get("item_ids") if isinstance(rule.get("item_ids"), list) else None,
                }
                scan = _scan_category(
                    category,
                    root=root,
                    context=context,
                    criteria=criteria,
                    now=now,
                    errors=errors,
                )
                category_scans[category] = scan
                fresh_map: dict[str, dict] = {}
                if scan.get("ok"):
                    for item in scan.get("items") or []:
                        if not isinstance(item, dict):
                            continue
                        candidate_id = _item_id(item)
                        if candidate_id and candidate_id not in fresh_map:
                            fresh_map[candidate_id] = item
                fresh_maps[category] = fresh_map
            scan = category_scans[category]
            if not scan.get("ok"):
                results.append(
                    _result_item(
                        category, item_id, planned_name, planned_source, "skipped",
                        planned_size, 0, 0, "category_unavailable",
                    )
                )
                skipped_count += 1
                continue
            fresh = fresh_maps.get(category, {}).get(item_id)
            if fresh is None:
                results.append(
                    _result_item(
                        category, item_id, planned_name, planned_source, "skipped",
                        planned_size, 0, 0, "item_missing",
                    )
                )
                skipped_count += 1
                continue
            name = planned_name or str(fresh.get("name") or "")
            source = planned_source or str(fresh.get("source") or "")
            if fresh.get("protected"):
                results.append(
                    _result_item(
                        category, item_id, name, source, "skipped",
                        planned_size, 0, 0, "protected",
                    )
                )
                skipped_count += 1
                continue
            if not fresh.get("eligible"):
                results.append(
                    _result_item(
                        category, item_id, name, source, "skipped",
                        planned_size, 0, 0, "not_eligible_anymore",
                    )
                )
                skipped_count += 1
                continue
            fresh_size = _item_size(fresh)
            threshold = max(1024 * 1024, planned_size * 0.25)
            if abs(fresh_size - planned_size) > threshold:
                results.append(
                    _result_item(
                        category, item_id, name, source, "skipped",
                        planned_size, 0, 0, "size_changed",
                    )
                )
                skipped_count += 1
                continue
            if spec["cleanupMode"] == "quarantine":
                if quarantine_used is None:
                    quarantine_used = _quarantined_bytes(cleanup_root)
                if quarantine_used + fresh_size > MAX_QUARANTINE_BYTES:
                    results.append(
                        _result_item(
                            category, item_id, name, source, "skipped",
                            planned_size, 0, 0, "quarantine_budget_exceeded",
                        )
                    )
                    skipped_count += 1
                    continue
            executed = _execute_category_item(
                category, root=root, context=context, fresh=fresh, now=now
            )
            status = str(executed.get("status") or "failed")
            if status not in {"deleted", "quarantined", "skipped", "failed"}:
                status = "failed"
                executed = {
                    **executed,
                    "error": "provider_result_invalid",
                    "releasedBytes": 0,
                    "quarantineBytes": 0,
                }
            expected_mode = spec["cleanupMode"]
            if expected_mode == "quarantine" and status == "deleted":
                status = "failed"
                executed = {
                    **executed,
                    "error": "cleanup_mode_mismatch",
                    "releasedBytes": 0,
                    "quarantineBytes": 0,
                    "quarantineId": "",
                }
            elif expected_mode == "delete" and status == "quarantined":
                status = "failed"
                executed = {
                    **executed,
                    "error": "cleanup_mode_mismatch",
                    "releasedBytes": 0,
                    "quarantineBytes": 0,
                    "quarantineId": "",
                }
            released = max(0, int(executed.get("releasedBytes") or 0)) if status == "deleted" else 0
            quarantine_bytes = (
                max(0, int(executed.get("quarantineBytes") or 0)) if status == "quarantined" else 0
            )
            error_text = str(executed.get("error") or "")
            results.append(
                _result_item(
                    category, item_id, name, source, status,
                    planned_size, released, quarantine_bytes, error_text,
                )
            )
            if status == "deleted":
                deleted_count += 1
                released_total += released
            elif status == "quarantined":
                quarantined_count += 1
                quarantined_total += quarantine_bytes
                if quarantine_used is not None:
                    quarantine_used += max(quarantine_bytes, fresh_size)
            elif status == "skipped":
                skipped_count += 1
            else:
                failed_count += 1
    except Exception as exc:
        internal_error = _safe_error(exc)
        for entry in selected[len(results):]:
            category = str(entry.get("category") or "")
            item_id = str(entry.get("id") or "")
            results.append(
                _result_item(
                    category,
                    item_id,
                    str(entry.get("name") or ""),
                    str(entry.get("source") or ""),
                    "failed",
                    int(entry.get("sizeBytes") or 0),
                    0,
                    0,
                    "execution_aborted",
                )
            )
            failed_count += 1

    success_count = deleted_count + quarantined_count
    problem_count = skipped_count + failed_count
    if internal_error:
        status = "partial" if success_count > 0 else "blocked"
    elif success_count > 0 and problem_count == 0:
        status = "applied"
    elif success_count > 0:
        status = "partial"
    else:
        status = "blocked"
    ok = status in {"applied", "partial"}
    ts_iso = _iso_utc(now)
    entry_id = "pcl_" + secrets.token_hex(8)
    ledger_entry = {
        "entryId": entry_id,
        "ts": ts_iso,
        "planId": plan_id,
        "status": status,
        "categories": plan_categories,
        "deletedCount": deleted_count,
        "quarantinedCount": quarantined_count,
        "skippedCount": skipped_count,
        "failedCount": failed_count,
        "releasedBytes": released_total,
        "quarantinedBytes": quarantined_total,
        "totalPlannedBytes": planned_total_bytes,
    }
    ledger_ok = _append_ledger(cleanup_root / "ledger.jsonl", ledger_entry)
    receipt = {
        "entryId": entry_id,
        "ts": ts_iso,
        "status": status,
        "deletedCount": deleted_count,
        "quarantinedCount": quarantined_count,
        "skippedCount": skipped_count,
        "failedCount": failed_count,
        "releasedBytes": released_total,
        "quarantinedBytes": quarantined_total,
        "totalPlannedBytes": planned_total_bytes,
    }
    if internal_error:
        receipt["error"] = internal_error
    try:
        stored["status"] = "completed"
        stored["completedAt"] = ts_iso
        stored["receipt"] = receipt
        if internal_error:
            stored["error"] = internal_error
        utils.atomic_write_json(plan_path, stored)
    except Exception:
        pass
    if status == "applied":
        message = (
            f"已按计划完成清理：删除 {deleted_count} 项，隔离 {quarantined_count} 项，"
            f"释放 {released_total} 字节。"
        )
    elif status == "partial":
        message = (
            f"清理部分完成：删除 {deleted_count} 项，隔离 {quarantined_count} 项，"
            f"跳过 {skipped_count} 项，失败 {failed_count} 项。"
        )
    else:
        message = f"未执行任何清理：跳过 {skipped_count} 项，失败 {failed_count} 项。"
        if internal_error:
            message += f"内部错误：{internal_error}。"
    if not ledger_ok:
        message += "账本记录写入失败。"
    return {
        "ok": ok,
        "action": "platform_cleanup_execute",
        "status": status,
        "planId": plan_id,
        "itemCount": len(selected),
        "deletedCount": deleted_count,
        "quarantinedCount": quarantined_count,
        "skippedCount": skipped_count,
        "failedCount": failed_count,
        "releasedBytes": released_total,
        "quarantinedBytes": quarantined_total,
        "items": results[:MAX_RESULT_ITEMS],
        "ledgerEntryId": entry_id if ledger_ok else "",
        "message": message,
    }


def execute_cleanup(
    project_root: Path | str,
    plan_id: str,
    fingerprint: str,
    *,
    now: float | None = None,
    projects_home: Path | str | None = None,
    project_ops: Any = None,
) -> dict:
    """Execute one unexpired, untampered pending plan under an operation lock.

    ``project_ops`` carries optional native project-backend callbacks for
    categories that must reuse the project's own deletion/purge owners (for
    example archived sessions and archived Agents). It is never persisted in
    the plan and is only forwarded to provider ``execute_item`` calls.
    """
    current_time = _now(now)
    if not isinstance(plan_id, str) or not _PLAN_ID_RE.fullmatch(plan_id):
        return _execute_blocked("invalid_input", "plan_id 格式无效。")
    if not isinstance(fingerprint, str) or not _FINGERPRINT_RE.fullmatch(fingerprint):
        return _execute_blocked("invalid_input", "fingerprint 格式无效。")
    root, context, errors = _build_context(project_root, projects_home)
    context["project_ops"] = project_ops if isinstance(project_ops, dict) else None
    cleanup_root = context.get("cleanup_root")
    if cleanup_root is None:
        storage_error = _cleanup_root_error(errors)
        return _execute_blocked("storage_unavailable", f"项目存储未就绪，无法执行清理：{storage_error}")
    cleanup_root = Path(cleanup_root)
    try:
        with cross_process_file_lock(cleanup_root / "operation", timeout=10):
            return _execute_locked(
                root=root,
                context=context,
                errors=errors,
                cleanup_root=cleanup_root,
                plan_id=plan_id,
                fingerprint=fingerprint,
                now=current_time,
            )
    except TimeoutError:
        return _execute_blocked("operation_busy", "另一个清理操作正在进行，请稍后重试。")
    except OSError:
        return _execute_blocked("storage_unavailable", "清理存储不可用，请稍后重试。")
