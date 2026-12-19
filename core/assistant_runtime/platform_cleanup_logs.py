"""Log-file cleanup provider for personal-assistant platform cleanup.

Implements the ``log_files`` category: analyze and delete old log files under
allowlisted log roots (conversation logs, project logs, Launcher/runtime
manager logs and workspace logs).  Active log streams are hard protected by
their exact basename; ``logs/runtime_scenes`` is owned by its own cleanup
category and is never counted or cleaned here.  Symlinks, Windows reparse
points, hardlinks and non-log state files are never traversed or deleted.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import stat
import time
from pathlib import Path
from typing import Any

from core.assistant_runtime import platform_cleanup_utils as utils

CATEGORIES = ("log_files",)

MAX_SCAN_FILES = 5000
MAX_SUMMARY_GROUPS = 32
_MAX_SEGMENT_LENGTH = 255
_MAX_RELATIVE_PATH_LENGTH = 1024
_ID_DIGEST_LENGTH = 24

# Hard protection for the active streams currently being written.  Matching is
# an exact, case-insensitive basename comparison, so rotated copies such as
# ``backend.stdout.log.1`` remain cleanup candidates.
_LIVE_BASENAMES: dict[str, frozenset[str]] = {
    "runtime_launcher": frozenset(
        {
            "backend.stdout.log",
            "backend.stderr.log",
            "launcher-control.log",
            "desktop-shell-refresh.log",
            "native-launcher-entry.log",
            "native-entry-sync.log",
            "electron-supervisor-events.jsonl",
        }
    ),
    "runtime_launcher_logs": frozenset({"desktop-entry-python.log"}),
    "runtime_manager": frozenset({"events.jsonl", "daemon.out", "daemon.err"}),
}

_ROOT_SPECS: tuple[dict[str, Any], ...] = (
    {
        "root_key": "logs_conversations",
        "base": "logs",
        "segments": ("conversations",),
        "source_prefix": "logs/conversations",
        "max_depth": None,
        "excluded_top": frozenset(),
        "group_mode": "conversations",
    },
    {
        "root_key": "logs",
        "base": "logs",
        "segments": (),
        "source_prefix": "logs",
        "max_depth": 3,
        "excluded_top": frozenset({"runtime_scenes", "conversations"}),
        "group_mode": "parent",
        "group_root": "logs",
    },
    {
        "root_key": "runtime_launcher",
        "base": "runtime",
        "segments": ("launcher",),
        "source_prefix": ".runtime/launcher",
        "max_depth": 3,
        "excluded_top": frozenset(),
        "group_mode": "fixed",
        "group": ".runtime/launcher",
    },
    {
        "root_key": "runtime_launcher_logs",
        "base": "runtime",
        "segments": ("launcher-logs",),
        "source_prefix": ".runtime/launcher-logs",
        "max_depth": 2,
        "excluded_top": frozenset(),
        "group_mode": "fixed",
        "group": ".runtime/launcher-logs",
    },
    {
        "root_key": "runtime_manager",
        "base": "runtime",
        "segments": ("runtime-manager",),
        "source_prefix": ".runtime/runtime-manager",
        "max_depth": 0,
        "excluded_top": frozenset(),
        "group_mode": "fixed",
        "group": ".runtime/runtime-manager",
    },
    {
        "root_key": "workspace_logs",
        "base": "data",
        "segments": ("workspace", "logs"),
        "source_prefix": "workspace/logs",
        "max_depth": 4,
        "excluded_top": frozenset(),
        "group_mode": "parent",
        "group_root": "workspace/logs",
    },
)
_ROOT_SPEC_BY_KEY: dict[str, dict[str, Any]] = {
    str(spec["root_key"]): spec for spec in _ROOT_SPECS
}

_LOG_SUFFIX_RE = re.compile(r"\.(?:log|jsonl|ndjson|out|err)(?:\.\d+)?\Z", re.IGNORECASE)
ITEM_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_LOGS_ITEM_ID_RE = re.compile(r"^log:[a-z][a-z0-9_]*:[0-9a-f]{24}$")
_SAFE_CODE_RE = re.compile(r"^[a-z0-9_]+$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

_SAFE_UTIL_CODES = frozenset(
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


class _ScanError(Exception):
    """Internal marker for a fail-closed scan abort."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = str(code)


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------


def _criteria(criteria: dict | None) -> tuple[int, int, set[str] | None]:
    source = criteria if isinstance(criteria, dict) else {}
    try:
        older = int(source.get("older_than_days") or 0)
    except (TypeError, ValueError):
        older = 0
    try:
        keep = int(source.get("keep_newest") or 0)
    except (TypeError, ValueError):
        keep = 0
    raw_ids = source.get("item_ids")
    item_ids: set[str] | None = None
    if isinstance(raw_ids, (list, tuple, set)):
        item_ids = {str(item) for item in raw_ids}
    return max(0, older), max(0, keep), item_ids


def _empty_summary() -> dict:
    return {
        "totalFiles": 0,
        "totalBytes": 0,
        "liveProtectedFiles": 0,
        "liveProtectedBytes": 0,
        "groups": [],
    }


def _build_policy(older_days: int, keep_newest: int) -> str:
    return (
        "只清理允许日志根内的旧日志文件；正在写入的活动日志基名硬保护，不截断、不删除活动日志流，"
        f"按分组独立应用 keep_newest={keep_newest} 与 older_than_days={older_days} 保留最新窗口并只清理足够旧的日志；"
        "logs/runtime_scenes 由专门类别管理，不在此重复统计或清理；"
        "不跟随链接/重解析点，跳过 runtime-manager 的 results、work_runs、hot-restart、stable-backups 等非日志目录，"
        "不删除非日志状态文件。"
    )


def _scan_result(
    items: list[dict],
    policy: str,
    summary: dict | None = None,
    *,
    ok: bool = True,
    error: str = "",
) -> dict:
    ordered = sorted(items, key=lambda item: str(item.get("id") or ""))
    return {
        "ok": bool(ok),
        "error": str(error if not ok else ""),
        "items": ordered if ok else [],
        "policy": str(policy or ""),
        "summary": summary if ok and isinstance(summary, dict) else _empty_summary(),
    }


def _exec_result(
    status: str,
    *,
    released: int = 0,
    error: str = "",
    detail: str = "",
) -> dict:
    return {
        "status": status,
        "releasedBytes": max(0, int(released)),
        "quarantineBytes": 0,
        "quarantineId": "",
        "error": str(error or ""),
        "detail": str(detail or ""),
    }


def _is_reparse(path: Path) -> bool:
    try:
        return bool(utils.is_reparse_point(path))
    except FileNotFoundError:
        return False
    except Exception:
        return True


def _lstat(path: Path) -> os.stat_result:
    return path.lstat()


def _finite_mtime(info: os.stat_result) -> float | None:
    try:
        value = float(info.st_mtime)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _path_mtime(path: Path) -> float:
    try:
        info = _lstat(path)
    except OSError:
        return 0.0
    value = _finite_mtime(info)
    return value if value is not None else 0.0


def _safe_tree_error_code(exc: BaseException) -> str:
    if isinstance(exc, ValueError):
        text = str(exc).strip()
        if text in _SAFE_UTIL_CODES:
            return text
    return "unsafe_tree"


def _safe_error_code(exc: BaseException, default: str = "delete_failed") -> str:
    if isinstance(exc, ValueError):
        text = str(exc).strip()
        if text in _SAFE_UTIL_CODES:
            return text
        if text and _SAFE_CODE_RE.fullmatch(text):
            return text
    return default


def _make_item_id(root_key: str, relative_path: str) -> str:
    digest = hashlib.sha256(relative_path.encode("utf-8")).hexdigest()[:_ID_DIGEST_LENGTH]
    return f"log:{root_key}:{digest}"


# ---------------------------------------------------------------------------
# Path, name and group classification
# ---------------------------------------------------------------------------


def _is_log_named_parts(spec: dict[str, Any], parts: tuple[str, ...]) -> bool:
    if not parts:
        return False
    basename = parts[-1]
    if _LOG_SUFFIX_RE.search(basename):
        return True
    lower = basename.lower()
    root_key = str(spec["root_key"])
    if lower.endswith(".txt") and root_key == "logs_conversations":
        return True
    if (
        lower.endswith(".md")
        and root_key == "workspace_logs"
        and len(parts) >= 2
        and parts[0].casefold() == "transcripts"
    ):
        return True
    return False


def _group_for_parts(spec: dict[str, Any], parts: tuple[str, ...]) -> str:
    mode = spec["group_mode"]
    if mode == "fixed":
        return str(spec["group"])
    if mode == "conversations":
        if len(parts) == 1:
            return "logs/conversations"
        if parts[0].casefold() == "payloads":
            return "logs/conversations/payloads"
        parent = "/".join(parts[:-1])
        return f"logs/conversations/{parent}" if parent else "logs/conversations"
    root_group = str(spec["group_root"])
    parent = "/".join(parts[:-1])
    return f"{root_group}/{parent}" if parent else root_group


def _source_for_parts(spec: dict[str, Any], relative_path: str) -> str:
    return f"{spec['source_prefix']}/{relative_path}"


def _path_allowed_for_spec(spec: dict[str, Any], parts: tuple[str, ...]) -> bool:
    if not parts:
        return False
    if any(part.startswith(".") for part in parts):
        return False
    excluded = spec["excluded_top"]
    if excluded and parts[0].casefold() in excluded:
        return False
    max_depth = spec["max_depth"]
    if max_depth is not None and (len(parts) - 1) > int(max_depth):
        return False
    return True


def _parse_relative_path(value: Any) -> tuple[tuple[str, ...], str] | None:
    if not isinstance(value, str):
        return None
    if not value or len(value) > _MAX_RELATIVE_PATH_LENGTH:
        return None
    if value.startswith("/") or "\\" in value:
        return None
    if _CONTROL_RE.search(value):
        return None
    parts = tuple(value.split("/"))
    for part in parts:
        if not part or part in {".", ".."}:
            return None
        if len(part) > _MAX_SEGMENT_LENGTH:
            return None
        if part.startswith("."):
            return None
        if ":" in part:
            return None
        if not part.strip():
            return None
    if "/".join(parts) != value:
        return None
    return parts, value


# ---------------------------------------------------------------------------
# Root resolution
# ---------------------------------------------------------------------------


def _base_path(base_key: str, context: dict) -> tuple[Path | None, str]:
    raw = context.get(base_key)
    if raw is None:
        return None, ""
    try:
        text = os.fspath(raw)
    except (TypeError, ValueError):
        return None, "invalid"
    if not isinstance(text, str) or not text.strip():
        return None, ""
    try:
        return Path(text), ""
    except (TypeError, ValueError, OSError):
        return None, "invalid"


def _resolve_scan_root(spec: dict[str, Any], context: dict) -> tuple[Path | None, str]:
    base, base_state = _base_path(spec["base"], context)
    if base_state:
        return None, "log_root_unreadable"
    if base is None:
        return None, ""
    if _is_reparse(base):
        return None, "unsafe_storage_root"
    try:
        base_info = _lstat(base)
    except FileNotFoundError:
        return None, ""
    except OSError:
        return None, "log_root_unreadable"
    if not stat.S_ISDIR(base_info.st_mode):
        return None, "log_root_unreadable"
    current = base
    for segment in spec["segments"]:
        current = current / segment
        if _is_reparse(current):
            return None, "unsafe_storage_root"
        try:
            info = _lstat(current)
        except FileNotFoundError:
            return None, ""
        except OSError:
            return None, "log_root_unreadable"
        if not stat.S_ISDIR(info.st_mode):
            return None, "log_root_unreadable"
    return current, ""


def _resolve_execute_root(spec: dict[str, Any], context: dict) -> tuple[Path | None, str]:
    base, base_state = _base_path(spec["base"], context)
    if base_state:
        return None, "unsafe_target"
    if base is None:
        return None, "already_missing"
    if _is_reparse(base):
        return None, "unsafe_resource_link"
    try:
        base_info = _lstat(base)
    except FileNotFoundError:
        return None, "already_missing"
    except OSError:
        return None, "unsafe_target"
    if not stat.S_ISDIR(base_info.st_mode):
        return None, "unsafe_target"
    current = base
    for segment in spec["segments"]:
        current = current / segment
        if _is_reparse(current):
            return None, "unsafe_resource_link"
        try:
            info = _lstat(current)
        except FileNotFoundError:
            return None, "already_missing"
        except OSError:
            return None, "unsafe_target"
        if not stat.S_ISDIR(info.st_mode):
            return None, "unsafe_target"
    return current, ""


# ---------------------------------------------------------------------------
# Scan
# ---------------------------------------------------------------------------


def _record(
    spec: dict[str, Any],
    rel_parts: tuple[str, ...],
    *,
    size: int,
    modified: float,
    hard_reason: str = "",
) -> dict:
    relative_path = "/".join(rel_parts)
    return {
        "root_key": str(spec["root_key"]),
        "relative_path": relative_path,
        "group": _group_for_parts(spec, rel_parts),
        "size": max(0, int(size)),
        "modified": float(modified),
        "hard_reason": str(hard_reason or ""),
        "item_id": _make_item_id(str(spec["root_key"]), relative_path),
    }


def _bump_file_count(count: int) -> int:
    count += 1
    if count > int(MAX_SCAN_FILES):
        raise _ScanError("scan_budget_exceeded")
    return count


def _walk_root(
    spec: dict[str, Any],
    root_dir: Path,
    records: list[dict],
    files_seen: int,
) -> int:
    stack: list[tuple[Path, tuple[str, ...]]] = [(root_dir, ())]
    while stack:
        directory, parent_parts = stack.pop()
        is_root = not parent_parts
        try:
            iterator = os.scandir(directory)
        except OSError as exc:
            if is_root:
                raise _ScanError("log_root_unreadable") from exc
            continue
        try:
            with iterator:
                entries = list(iterator)
        except OSError as exc:
            if is_root:
                raise _ScanError("log_root_unreadable") from exc
            continue
        entries.sort(key=lambda entry: entry.name)
        for entry in entries:
            name = entry.name
            if not name or name.startswith("."):
                continue
            rel_parts = parent_parts + (name,)
            child_path = directory / name
            if _is_reparse(child_path):
                files_seen = _bump_file_count(files_seen)
                if _is_log_named_parts(spec, rel_parts):
                    records.append(
                        _record(
                            spec,
                            rel_parts,
                            size=0,
                            modified=_path_mtime(child_path),
                            hard_reason="unsafe_resource_link",
                        )
                    )
                continue
            try:
                info = _lstat(child_path)
            except OSError:
                if _is_log_named_parts(spec, rel_parts):
                    files_seen = _bump_file_count(files_seen)
                    records.append(
                        _record(
                            spec,
                            rel_parts,
                            size=0,
                            modified=0.0,
                            hard_reason="scan_error",
                        )
                    )
                continue
            if stat.S_ISDIR(info.st_mode):
                excluded = spec["excluded_top"]
                if excluded and len(rel_parts) == 1 and name.casefold() in excluded:
                    continue
                max_depth = spec["max_depth"]
                if max_depth is not None and len(rel_parts) > int(max_depth):
                    continue
                stack.append((child_path, rel_parts))
                continue
            files_seen = _bump_file_count(files_seen)
            if not _is_log_named_parts(spec, rel_parts):
                continue
            modified = _finite_mtime(info)
            if not stat.S_ISREG(info.st_mode):
                records.append(
                    _record(
                        spec,
                        rel_parts,
                        size=0,
                        modified=modified if modified is not None else 0.0,
                        hard_reason="unsafe_resource_type",
                    )
                )
                continue
            size = max(0, int(info.st_size))
            if modified is None:
                records.append(
                    _record(
                        spec,
                        rel_parts,
                        size=size,
                        modified=0.0,
                        hard_reason="modified_time_unknown",
                    )
                )
                continue
            if int(info.st_nlink) > 1:
                records.append(
                    _record(
                        spec,
                        rel_parts,
                        size=size,
                        modified=modified,
                        hard_reason="shared_resource_hardlink",
                    )
                )
                continue
            safe_error = ""
            try:
                utils.safe_tree(child_path)
            except Exception as exc:
                safe_error = _safe_tree_error_code(exc)
            if safe_error:
                records.append(
                    _record(
                        spec,
                        rel_parts,
                        size=size,
                        modified=modified,
                        hard_reason=safe_error,
                    )
                )
                continue
            basename = name.lower()
            hard_reason = (
                "live_log_file"
                if basename in _LIVE_BASENAMES.get(str(spec["root_key"]), frozenset())
                else ""
            )
            records.append(
                _record(
                    spec,
                    rel_parts,
                    size=size,
                    modified=modified,
                    hard_reason=hard_reason,
                )
            )
    return files_seen


def _finalize_items(
    records: list[dict],
    *,
    now: float,
    older_days: int,
    keep_newest: int,
    item_ids: set[str] | None,
) -> tuple[list[dict], dict]:
    groups: dict[str, list[dict]] = {}
    for record in records:
        groups.setdefault(str(record["group"]), []).append(record)

    for group_records in groups.values():
        candidates = [record for record in group_records if not record["hard_reason"]]
        ordered = sorted(
            candidates,
            key=lambda record: (-float(record["modified"]), str(record["item_id"])),
        )
        keep_ids = (
            {str(record["item_id"]) for record in ordered[:keep_newest]}
            if keep_newest > 0
            else set()
        )
        for record in candidates:
            item_id = str(record["item_id"])
            if item_id in keep_ids:
                record["protected"] = True
                record["eligible"] = False
                record["reason"] = "keep_newest"
            elif max(0.0, now - float(record["modified"])) < older_days * 86400:
                record["protected"] = True
                record["eligible"] = False
                record["reason"] = "too_recent"
            elif item_ids is not None and item_id not in item_ids:
                record["protected"] = False
                record["eligible"] = False
                record["reason"] = "not_selected"
            else:
                record["protected"] = False
                record["eligible"] = True
                record["reason"] = "old_log_file"

    items: list[dict] = []
    group_stats: dict[str, dict] = {}
    total_files = 0
    total_bytes = 0
    live_files = 0
    live_bytes = 0
    for record in records:
        hard_reason = str(record["hard_reason"] or "")
        if hard_reason:
            protected = True
            eligible = False
            reason = hard_reason
        else:
            protected = bool(record.get("protected"))
            eligible = bool(record.get("eligible")) and not protected
            reason = str(record.get("reason") or "")
        size = max(0, int(record["size"]))
        root_key = str(record["root_key"])
        relative_path = str(record["relative_path"])
        spec = _ROOT_SPEC_BY_KEY[root_key]
        items.append(
            {
                "id": str(record["item_id"]),
                "name": relative_path,
                "source": _source_for_parts(spec, relative_path),
                "sizeBytes": size,
                "modifiedAt": float(record["modified"]),
                "eligible": bool(eligible),
                "protected": bool(protected),
                "reason": reason,
                "detail": {
                    "rootKey": root_key,
                    "group": str(record["group"]),
                },
                "target": {
                    "root_key": root_key,
                    "relative_path": relative_path,
                },
            }
        )
        group = str(record["group"])
        stats = group_stats.get(group)
        if stats is None:
            stats = {
                "group": group,
                "files": 0,
                "bytes": 0,
                "liveProtectedFiles": 0,
                "liveProtectedBytes": 0,
            }
            group_stats[group] = stats
        stats["files"] += 1
        stats["bytes"] += size
        total_files += 1
        total_bytes += size
        if reason == "live_log_file":
            stats["liveProtectedFiles"] += 1
            stats["liveProtectedBytes"] += size
            live_files += 1
            live_bytes += size

    ordered_groups = sorted(
        group_stats.values(),
        key=lambda entry: (-int(entry["bytes"]), str(entry["group"])),
    )[:MAX_SUMMARY_GROUPS]
    summary = {
        "totalFiles": total_files,
        "totalBytes": total_bytes,
        "liveProtectedFiles": live_files,
        "liveProtectedBytes": live_bytes,
        "groups": ordered_groups,
    }
    return items, summary


def _scan_logs(*, now: float, criteria: dict, context: dict) -> dict:
    older_days, keep_newest, item_ids = _criteria(criteria)
    policy = _build_policy(older_days, keep_newest)
    records: list[dict] = []
    files_seen = 0
    for spec in _ROOT_SPECS:
        root_dir, error = _resolve_scan_root(spec, context)
        if error:
            return _scan_result([], policy, ok=False, error=error)
        if root_dir is None:
            continue
        try:
            files_seen = _walk_root(spec, root_dir, records, files_seen)
        except _ScanError as exc:
            return _scan_result([], policy, ok=False, error=exc.code)
    items, summary = _finalize_items(
        records,
        now=now,
        older_days=older_days,
        keep_newest=keep_newest,
        item_ids=item_ids,
    )
    return _scan_result(items, policy, summary)


# ---------------------------------------------------------------------------
# Execute
# ---------------------------------------------------------------------------


def _execute_log_item(item: dict, *, now: float, context: dict) -> dict:
    del now  # execution does not re-apply age rules; selection already happened
    item_id = item.get("id")
    if not isinstance(item_id, str) or not item_id or not ITEM_ID_PATTERN.fullmatch(item_id):
        return _exec_result("skipped", error="invalid_item")
    if not _LOGS_ITEM_ID_RE.fullmatch(item_id):
        return _exec_result("skipped", error="invalid_item")

    target = item.get("target")
    if not isinstance(target, dict):
        return _exec_result("skipped", error="invalid_item")
    root_key = target.get("root_key")
    relative_path = target.get("relative_path")
    if not isinstance(root_key, str) or not isinstance(relative_path, str):
        return _exec_result("skipped", error="invalid_item")
    spec = _ROOT_SPEC_BY_KEY.get(root_key)
    if spec is None:
        return _exec_result("skipped", error="unsafe_target")

    parsed = _parse_relative_path(relative_path)
    if parsed is None:
        return _exec_result("skipped", error="unsafe_target")
    parts, rel_posix = parsed
    if not _path_allowed_for_spec(spec, parts) or not _is_log_named_parts(spec, parts):
        return _exec_result("skipped", error="unsafe_target")

    expected_id = _make_item_id(root_key, rel_posix)
    if item_id != expected_id:
        return _exec_result("skipped", error="invalid_item")

    basename = parts[-1].lower()
    if basename in _LIVE_BASENAMES.get(root_key, frozenset()):
        return _exec_result("skipped", error="protected", detail="live_log_file")

    root_dir, error = _resolve_execute_root(spec, context)
    if root_dir is None:
        return _exec_result("skipped", error=error)
    if _is_reparse(root_dir):
        return _exec_result("skipped", error="unsafe_resource_link")

    current = root_dir
    for part in parts[:-1]:
        current = current / part
        if _is_reparse(current):
            return _exec_result("skipped", error="unsafe_resource_link")
    candidate = current / parts[-1]
    if _is_reparse(candidate):
        return _exec_result("skipped", error="unsafe_resource_link")
    try:
        candidate.relative_to(root_dir)
    except ValueError:
        return _exec_result("skipped", error="unsafe_target")

    try:
        info = _lstat(candidate)
    except (FileNotFoundError, NotADirectoryError):
        return _exec_result("skipped", error="already_missing")
    except OSError:
        return _exec_result("skipped", error="item_unavailable")
    if stat.S_ISLNK(info.st_mode):
        return _exec_result("skipped", error="unsafe_resource_link")
    if not stat.S_ISREG(info.st_mode):
        return _exec_result("skipped", error="unsafe_resource_type")
    if int(info.st_nlink) > 1:
        return _exec_result("skipped", error="shared_resource_hardlink")

    if item.get("protected") is True:
        return _exec_result("skipped", error="protected", detail=str(item.get("reason") or ""))
    if item.get("eligible") is False:
        return _exec_result(
            "skipped", error="not_eligible_anymore", detail=str(item.get("reason") or "")
        )

    try:
        released = utils.remove_path_safely(candidate)
    except ValueError as exc:
        code = _safe_error_code(exc)
        if code in _SAFE_UTIL_CODES:
            return _exec_result("skipped", error=code, detail="revalidate_failed")
        return _exec_result("failed", error=code)
    except PermissionError:
        return _exec_result("failed", error="delete_failed")
    except OSError:
        return _exec_result("failed", error="delete_failed")
    except Exception:
        return _exec_result("failed", error="execution_failed")
    if not isinstance(released, int) or isinstance(released, bool):
        try:
            released = int(info.st_size)
        except (TypeError, ValueError, OverflowError):
            released = 0
    return _exec_result("deleted", released=max(0, int(released)))


# ---------------------------------------------------------------------------
# Public provider interface
# ---------------------------------------------------------------------------


def scan(root: Path, category: str, *, now: float, criteria: dict, context: dict) -> dict:
    """Scan the allowed log roots and return filterable cleanup items."""
    if category != "log_files":
        return {
            "ok": False,
            "error": "unknown_category",
            "items": [],
            "policy": "",
            "summary": _empty_summary(),
        }
    try:
        Path(root)
    except (TypeError, ValueError, OSError):
        return {
            "ok": False,
            "error": "scan_failed",
            "items": [],
            "policy": "",
            "summary": _empty_summary(),
        }
    context_dict = context if isinstance(context, dict) else {}
    criteria_dict = criteria if isinstance(criteria, dict) else {}
    try:
        now_value = float(now)
    except (TypeError, ValueError):
        now_value = time.time()
    try:
        return _scan_logs(now=now_value, criteria=criteria_dict, context=context_dict)
    except Exception:
        return {
            "ok": False,
            "error": "scan_failed",
            "items": [],
            "policy": "",
            "summary": _empty_summary(),
        }


def execute_item(root: Path, category: str, item: dict, *, now: float, context: dict) -> dict:
    """Revalidate one fresh item from :func:`scan` and delete its log file."""
    del root  # allowed roots are rebuilt exclusively from context
    if not isinstance(item, dict):
        return _exec_result("skipped", error="invalid_item")
    if category != "log_files":
        return _exec_result("failed", error="unknown_category")
    context_dict = context if isinstance(context, dict) else {}
    try:
        now_value = float(now)
    except (TypeError, ValueError):
        now_value = time.time()
    try:
        return _execute_log_item(item, now=now_value, context=context_dict)
    except Exception:
        return _exec_result("failed", error="execution_failed")
