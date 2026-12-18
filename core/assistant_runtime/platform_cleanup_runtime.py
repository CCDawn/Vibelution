"""Runtime-manager cleanup providers for personal-assistant platform cleanup.

Two second-phase categories live here:

* ``runtime_manager_results``: terminal runtime-manager command receipts under
  ``runtime-manager/results`` that are not referenced by pending inbox or
  processing commands.
* ``terminal_work_runs``: settled work-run snapshots under
  ``runtime-manager/work_runs/<kind>/runs`` that are outside each kind's
  active/latest/recent index protection and the recent-write grace.

Both scans are read-only and fail closed on unreadable or reparse-point
storage.  Deletion revalidates each fresh item; work-run snapshots are deleted
through :class:`WorkRunStore` rooted at the resolved work-runs directory so
the kind index and work-run events stay in sync.
"""
from __future__ import annotations

import json
import math
import os
import re
import stat
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.assistant_runtime import platform_cleanup_utils as utils

CATEGORIES = ("runtime_manager_results", "terminal_work_runs")

RECENT_RUN_GRACE_SECONDS = 6 * 60 * 60
MAX_STATUS_DETAIL_CHARS = 80

# Lazily resolved from core.runtime_manager.work_run_store; kept as a module
# attribute so callers can override the settlement predicate in isolation
# tests without importing the store at module import time.
snapshot_is_settled: Any = None

_SAFE_STEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_SAFE_RESULT_STEM_RE = re.compile(r"^\w[\w.-]*$")
_SAFE_KIND_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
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


def _item(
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


def _retention_reason(
    *,
    item_id: str,
    modified: float,
    now: float,
    older_days: int,
    keep_rank: int | None,
    keep_count: int,
    item_ids: set[str] | None,
) -> str:
    if item_ids is not None and item_id not in item_ids:
        return "not_selected"
    if keep_rank is not None and keep_count > 0 and keep_rank < keep_count:
        return "keep_newest"
    if max(0.0, now - modified) < older_days * 86400:
        return "too_recent"
    return ""


def _scan_result(items: list[dict], policy: str, *, ok: bool = True, error: str = "") -> dict:
    ordered = sorted(items, key=lambda item: str(item.get("id") or ""))
    return {
        "ok": bool(ok),
        "error": str(error if not ok else ""),
        "items": ordered if ok else [],
        "policy": str(policy or ""),
    }


def _exec_result(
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


def _is_reparse(path: Path) -> bool:
    try:
        return bool(utils.is_reparse_point(path))
    except FileNotFoundError:
        return False
    except Exception:
        return True


def _safe_tree_error_code(exc: BaseException) -> str:
    if isinstance(exc, ValueError):
        text = str(exc).strip()
        if text in _SAFE_UTIL_CODES:
            return text
    return "unsafe_tree"


def _safe_error_code(exc: BaseException, default: str = "execution_failed") -> str:
    if isinstance(exc, ValueError):
        text = str(exc).strip()
        if text in _SAFE_UTIL_CODES:
            return text
        if text and _SAFE_CODE_RE.fullmatch(text):
            return text
    return default


def _safe_result_stem(value: Any) -> bool:
    """Accept safe command-id-like filenames, including non-ASCII word characters."""
    if not isinstance(value, str) or not (1 <= len(value) <= 200):
        return False
    if value in {".", ".."} or value.startswith(".") or value != value.strip():
        return False
    return bool(_SAFE_RESULT_STEM_RE.fullmatch(value))


def _finite_mtime(info: os.stat_result) -> float | None:
    try:
        value = float(info.st_mtime)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _parse_iso_epoch(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        return float(parsed.timestamp())
    except (OverflowError, OSError, ValueError):
        return None


def _runtime_root(context: dict) -> tuple[Path | None, str]:
    raw = context.get("runtime") if isinstance(context, dict) else None
    if raw is None:
        return None, "storage_unavailable"
    try:
        text = os.fspath(raw)
    except (TypeError, ValueError):
        return None, "storage_unavailable"
    if not isinstance(text, str) or not text.strip():
        return None, "storage_unavailable"
    try:
        runtime = Path(text)
    except (TypeError, ValueError, OSError):
        return None, "storage_unavailable"
    if _is_reparse(runtime):
        return None, "unsafe_runtime_directory"
    try:
        info = runtime.lstat()
    except FileNotFoundError:
        return runtime, ""
    except OSError:
        return None, "runtime_unavailable"
    if not stat.S_ISDIR(info.st_mode):
        return None, "runtime_unavailable"
    return runtime, ""


def _resolve_manager(
    context: dict, *, unsafe_error: str, unreadable_error: str
) -> tuple[Path | None, str, bool]:
    """Return (runtime-manager dir, error, manager_missing)."""
    runtime, error = _runtime_root(context)
    if runtime is None:
        return None, error, False
    manager = runtime / "runtime-manager"
    if _is_reparse(manager):
        return None, unsafe_error, False
    try:
        info = manager.lstat()
    except FileNotFoundError:
        return manager, "", True
    except OSError:
        return None, unreadable_error, False
    if not stat.S_ISDIR(info.st_mode):
        return None, unreadable_error, False
    return manager, "", False


def _regular_file_state(
    path: Path, *, stat_error_reason: str, mtime_error_reason: str
) -> tuple[float, int, str]:
    """Validate one regular file path and return (mtime, size, protected_reason)."""
    if _is_reparse(path):
        return 0.0, 0, "unsafe_resource_link"
    try:
        info = path.lstat()
    except OSError:
        return 0.0, 0, stat_error_reason
    if stat.S_ISLNK(info.st_mode):
        return 0.0, 0, "unsafe_resource_link"
    modified = _finite_mtime(info)
    if not stat.S_ISREG(info.st_mode):
        return (modified if modified is not None else 0.0), 0, "unsafe_resource_type"
    if modified is None:
        return 0.0, 0, mtime_error_reason
    if int(info.st_nlink) > 1:
        return modified, 0, "shared_resource_hardlink"
    try:
        utils.safe_tree(path)
    except Exception as exc:
        return modified, 0, _safe_tree_error_code(exc)
    return modified, max(0, int(info.st_size)), ""


# ---------------------------------------------------------------------------
# runtime_manager_results
# ---------------------------------------------------------------------------


def _collect_pending_command_ids(manager: Path) -> tuple[set[str], str]:
    pending: set[str] = set()
    for name in ("inbox", "processing"):
        directory = manager / name
        if _is_reparse(directory):
            return set(), "unsafe_command_queue_directory"
        try:
            info = directory.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return set(), "command_queue_unreadable"
        if not stat.S_ISDIR(info.st_mode):
            return set(), "command_queue_unreadable"
        try:
            entries = list(directory.iterdir())
        except OSError:
            return set(), "command_queue_unreadable"
        for path in entries:
            filename = path.name
            try:
                stem = Path(filename).stem
            except (OSError, ValueError):
                stem = ""
            if stem:
                pending.add(stem)
            if filename.lower().endswith(".json") and filename[:-5]:
                pending.add(filename[:-5])
            if _is_reparse(path):
                continue
            try:
                child_info = path.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(child_info.st_mode) or int(child_info.st_nlink) > 1:
                continue
            try:
                loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
                continue
            if isinstance(loaded, dict):
                command_id = loaded.get("commandId")
                if isinstance(command_id, str):
                    text = command_id.strip()
                    if text:
                        pending.add(text)
                        if command_id != text:
                            pending.add(command_id)
    return pending, ""


def _read_receipt(path: Path) -> tuple[dict | None, str]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError, ValueError, TypeError):
        return None, "receipt_unreadable"
    try:
        payload = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None, "receipt_unreadable"
    if not isinstance(payload, dict):
        return None, "receipt_invalid"
    return payload, ""


def _scan_runtime_manager_results(
    root: Path, *, now: float, criteria: dict, context: dict
) -> dict:
    del root  # resolved from context["runtime"]
    older_days, keep_newest, item_ids = _criteria(criteria)
    policy = (
        f"保护仍在 runtime-manager/inbox 或 processing 待处理队列中的命令回执、"
        f"链接/硬链接/重解析点、收据不可读或 commandId 不一致的条目；保留最新 {keep_newest} 个回执，"
        f"仅清理年龄不少于 {older_days} 天的旧回执。"
    )
    manager, error, manager_missing = _resolve_manager(
        context,
        unsafe_error="unsafe_results_directory",
        unreadable_error="results_directory_unreadable",
    )
    if manager is None:
        return _scan_result([], policy, ok=False, error=error)
    if manager_missing:
        return _scan_result([], policy)
    results_dir = manager / "results"
    if _is_reparse(results_dir):
        return _scan_result([], policy, ok=False, error="unsafe_results_directory")
    try:
        results_info = results_dir.lstat()
    except FileNotFoundError:
        return _scan_result([], policy)
    except OSError:
        return _scan_result([], policy, ok=False, error="results_directory_unreadable")
    if not stat.S_ISDIR(results_info.st_mode):
        return _scan_result([], policy, ok=False, error="results_directory_unreadable")
    try:
        entries = list(results_dir.iterdir())
    except OSError:
        return _scan_result([], policy, ok=False, error="results_directory_unreadable")

    pending_ids, queue_error = _collect_pending_command_ids(manager)
    if queue_error:
        return _scan_result([], policy, ok=False, error=queue_error)

    items: list[dict] = []
    for path in entries:
        filename = path.name
        if not filename.lower().endswith(".json"):
            continue
        stem = filename[:-5]
        if not _safe_result_stem(stem):
            continue
        item_id = f"runtime-result:{stem}"
        modified, size, reason = _regular_file_state(
            path,
            stat_error_reason="entry_unreadable",
            mtime_error_reason="entry_unreadable",
        )
        if not reason and stem in pending_ids:
            reason = "command_pending"
        if not reason:
            payload, receipt_error = _read_receipt(path)
            if receipt_error:
                reason = receipt_error
            else:
                command_id = payload.get("commandId") if isinstance(payload, dict) else None
                if not isinstance(command_id, str) or not command_id or command_id != stem:
                    reason = "receipt_invalid"
        items.append(
            _item(
                item_id=item_id,
                name=filename,
                source=f"runtime-manager/results/{filename}",
                size=size,
                modified=modified,
                eligible=False,
                protected=bool(reason),
                reason=reason,
                detail={"commandId": stem},
                target=path,
            )
        )

    ordered = sorted(items, key=lambda item: (-float(item["modifiedAt"]), str(item["id"])))
    keep_rank = {item["id"]: index for index, item in enumerate(ordered)}
    for item in items:
        if item["protected"]:
            continue
        reason = _retention_reason(
            item_id=str(item["id"]),
            modified=float(item["modifiedAt"]),
            now=now,
            older_days=older_days,
            keep_rank=keep_rank.get(str(item["id"])),
            keep_count=keep_newest,
            item_ids=item_ids,
        )
        eligible = not reason
        if eligible:
            reason = "eligible"
        item["reason"] = reason
        item["eligible"] = eligible
        item["protected"] = False
    return _scan_result(items, policy)


def _execute_runtime_manager_result(
    root: Path, item: dict, *, now: float, context: dict
) -> dict:
    item_id = str(item.get("id") or "")
    prefix = "runtime-result:"
    if not item_id.startswith(prefix):
        return _exec_result("skipped", error="invalid_item")
    stem = item_id[len(prefix):]
    if not _safe_result_stem(stem):
        return _exec_result("skipped", error="invalid_item")
    if item.get("protected") is True:
        return _exec_result("skipped", error="protected", detail=str(item.get("reason") or ""))
    if item.get("eligible") is False:
        return _exec_result(
            "skipped", error="not_eligible_anymore", detail=str(item.get("reason") or "")
        )
    scan_result = scan(
        root,
        "runtime_manager_results",
        now=now,
        criteria={"older_than_days": 0, "keep_newest": 0, "item_ids": [item_id]},
        context=context,
    )
    if not scan_result.get("ok"):
        return _exec_result(
            "skipped",
            error="category_unavailable",
            detail=str(scan_result.get("error") or ""),
        )
    fresh = None
    for candidate in scan_result.get("items") or []:
        if isinstance(candidate, dict) and candidate.get("id") == item_id:
            fresh = candidate
            break
    if fresh is None:
        return _exec_result("skipped", error="item_missing")
    if fresh.get("protected"):
        return _exec_result("skipped", error="protected", detail=str(fresh.get("reason") or ""))
    if not fresh.get("eligible"):
        return _exec_result(
            "skipped", error="not_eligible_anymore", detail=str(fresh.get("reason") or "")
        )
    manager, error, _missing = _resolve_manager(
        context,
        unsafe_error="unsafe_results_directory",
        unreadable_error="results_directory_unreadable",
    )
    if manager is None:
        return _exec_result("skipped", error="category_unavailable", detail=error)
    results_dir = manager / "results"
    expected = results_dir / f"{stem}.json"
    target = fresh.get("target")
    if (
        not isinstance(target, Path)
        or target != expected
        or target.parent != results_dir
        or target.name != f"{stem}.json"
    ):
        return _exec_result("skipped", error="unsafe_target")
    provided_target = item.get("target")
    if isinstance(provided_target, Path) and provided_target != expected:
        return _exec_result("skipped", error="unsafe_target")
    if _is_reparse(results_dir) or _is_reparse(target):
        return _exec_result("skipped", error="unsafe_target")
    try:
        target_info = target.lstat()
    except FileNotFoundError:
        return _exec_result("skipped", error="item_missing")
    except OSError:
        return _exec_result("skipped", error="item_unavailable")
    if stat.S_ISLNK(target_info.st_mode) or not stat.S_ISREG(target_info.st_mode):
        return _exec_result("skipped", error="unsafe_target")
    if int(target_info.st_nlink) > 1:
        return _exec_result("skipped", error="shared_resource_hardlink")
    try:
        utils.safe_tree(target)
    except Exception as exc:
        return _exec_result("skipped", error=_safe_tree_error_code(exc))
    provided_size = item.get("sizeBytes")
    fresh_size = fresh.get("sizeBytes")
    if (
        type(provided_size) is int
        and provided_size >= 0
        and type(fresh_size) is int
        and fresh_size >= 0
        and provided_size != fresh_size
    ):
        return _exec_result("skipped", error="size_changed")
    try:
        released = utils.remove_path_safely(target)
    except ValueError as exc:
        code = _safe_error_code(exc)
        if code in _SAFE_UTIL_CODES:
            return _exec_result("skipped", error=code, detail="revalidate_failed")
        return _exec_result("failed", error=code)
    except OSError:
        return _exec_result("failed", error="remove_failed")
    except Exception:
        return _exec_result("failed", error="execution_failed")
    return _exec_result("deleted", released=released)


# ---------------------------------------------------------------------------
# terminal_work_runs
# ---------------------------------------------------------------------------


def _read_work_run_index(
    kind_dir: Path,
) -> tuple[bool, str, set[str], str, set[str]]:
    """Return (index_bad, fatal_error, active_ids, latest_id, recent_ids)."""
    index_path = kind_dir / "index.json"
    if _is_reparse(index_path):
        return False, "unsafe_work_run_index", set(), "", set()
    try:
        info = index_path.lstat()
    except FileNotFoundError:
        return True, "", set(), "", set()
    except OSError:
        return True, "", set(), "", set()
    if stat.S_ISLNK(info.st_mode):
        return False, "unsafe_work_run_index", set(), "", set()
    if not stat.S_ISREG(info.st_mode):
        return True, "", set(), "", set()
    try:
        text = index_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError, ValueError, TypeError):
        return True, "", set(), "", set()
    try:
        payload = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return True, "", set(), "", set()
    if not isinstance(payload, dict):
        return True, "", set(), "", set()
    if not any(
        key in payload for key in ("activeRunIds", "latestRunId", "recentRunIds", "activeRunId")
    ):
        return True, "", set(), "", set()

    active: set[str] = set()
    if "activeRunIds" in payload:
        raw_active = payload["activeRunIds"]
        if not isinstance(raw_active, list):
            return True, "", set(), "", set()
        for value in raw_active:
            if not isinstance(value, str):
                return True, "", set(), "", set()
            text_value = value.strip()
            if text_value:
                active.add(text_value)
    if "activeRunId" in payload:
        raw_legacy = payload["activeRunId"]
        if not isinstance(raw_legacy, str):
            return True, "", set(), "", set()
        text_value = raw_legacy.strip()
        if text_value:
            active.add(text_value)
    latest = ""
    if "latestRunId" in payload:
        raw_latest = payload["latestRunId"]
        if not isinstance(raw_latest, str):
            return True, "", set(), "", set()
        latest = raw_latest.strip()
    recent: set[str] = set()
    if "recentRunIds" in payload:
        raw_recent = payload["recentRunIds"]
        if not isinstance(raw_recent, list):
            return True, "", set(), "", set()
        for value in raw_recent:
            if not isinstance(value, str):
                return True, "", set(), "", set()
            text_value = value.strip()
            if text_value:
                recent.add(text_value)
    return False, "", active, latest, recent


def _status_detail(payload: dict | None) -> str:
    if not isinstance(payload, dict):
        return ""
    raw = payload.get("status")
    if not isinstance(raw, str):
        return ""
    text = _CONTROL_RE.sub("", raw).strip()
    return text[:MAX_STATUS_DETAIL_CHARS]


def _snapshot_is_recent(payload: dict, *, modified: float, now: float) -> bool:
    if not math.isfinite(modified) or now - modified < RECENT_RUN_GRACE_SECONDS:
        return True
    for key in ("updatedAt", "finishedAt"):
        epoch = _parse_iso_epoch(payload.get(key))
        if epoch is not None and now - epoch < RECENT_RUN_GRACE_SECONDS:
            return True
    return False


def _scan_work_run_kind(
    kind: str, kind_dir: Path, *, now: float, work_run_store: Any
) -> tuple[list[dict], str]:
    index_bad, fatal_error, active_ids, latest_id, recent_ids = _read_work_run_index(kind_dir)
    if fatal_error:
        return [], fatal_error
    runs_dir = kind_dir / "runs"
    if _is_reparse(runs_dir):
        return [], "unsafe_work_run_runs_directory"
    try:
        runs_info = runs_dir.lstat()
    except FileNotFoundError:
        return [], ""
    except OSError:
        return [], "work_run_runs_unreadable"
    if not stat.S_ISDIR(runs_info.st_mode):
        return [], "work_run_runs_unreadable"
    try:
        entries = list(runs_dir.iterdir())
    except OSError:
        return [], "work_run_runs_unreadable"

    items: list[dict] = []
    for path in entries:
        filename = path.name
        if not filename.lower().endswith(".json"):
            continue
        run_id = filename[:-5]
        if not _SAFE_STEM_RE.fullmatch(run_id):
            continue
        item_id = f"work-run:{kind}:{run_id}"
        detail = {"kind": kind, "runId": run_id, "status": ""}
        modified = 0.0
        size = 0
        reason = ""
        if _is_reparse(path):
            reason = "unsafe_resource_link"
        else:
            try:
                info = path.lstat()
            except OSError:
                reason = "recent_run"
            else:
                if stat.S_ISLNK(info.st_mode):
                    reason = "unsafe_resource_link"
                elif not stat.S_ISREG(info.st_mode):
                    mtime = _finite_mtime(info)
                    modified = mtime if mtime is not None else 0.0
                    reason = "unsafe_resource_type"
                else:
                    mtime = _finite_mtime(info)
                    if mtime is None:
                        reason = "recent_run"
                    else:
                        modified = mtime
                        size = max(0, int(info.st_size))
                        if int(info.st_nlink) > 1:
                            reason = "shared_resource_hardlink"
                        else:
                            try:
                                utils.safe_tree(path)
                            except Exception as exc:
                                reason = _safe_tree_error_code(exc)
        payload: dict | None = None
        parse_error = False
        if not reason:
            try:
                loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
                loaded = None
                parse_error = True
            if not isinstance(loaded, dict):
                parse_error = True
            else:
                payload = loaded
                detail["status"] = _status_detail(payload)
        if index_bad and not reason:
            reason = "index_unreadable"
        elif not reason:
            if parse_error or payload is None:
                reason = "snapshot_invalid"
            else:
                run_id_value = payload.get("runId")
                if not isinstance(run_id_value, str) or run_id_value != run_id:
                    reason = "snapshot_invalid"
                elif run_id in active_ids:
                    reason = "run_active"
                elif latest_id and run_id == latest_id:
                    reason = "run_latest"
                elif run_id in recent_ids:
                    reason = "run_recent"
                else:
                    try:
                        if callable(snapshot_is_settled):
                            settled = snapshot_is_settled(payload) is True
                        else:
                            settled = work_run_store.snapshot_is_settled(payload) is True
                    except Exception:
                        settled = False
                    if not settled:
                        reason = "run_unsettled"
                    elif _snapshot_is_recent(payload, modified=modified, now=now):
                        reason = "recent_run"
        items.append(
            _item(
                item_id=item_id,
                name=filename,
                source=f"runtime-manager/work_runs/{kind}/runs/{filename}",
                size=size,
                modified=modified,
                eligible=False,
                protected=bool(reason),
                reason=reason,
                detail=detail,
                target=path,
            )
        )
    return items, ""


def _scan_terminal_work_runs(
    root: Path, *, now: float, criteria: dict, context: dict
) -> dict:
    del root  # resolved from context["runtime"]
    older_days, keep_newest, item_ids = _criteria(criteria)
    policy = (
        "保护索引中 active/latest/recent 引用的运行、未终结或无法证明已终结的快照、"
        "链接/硬链接/重解析点、最近 6 小时内更新过的快照与索引异常类别下的全部快照；"
        f"每个 kind 保留最新 {keep_newest} 个，仅清理年龄不少于 {older_days} 天的旧快照。"
    )
    manager, error, manager_missing = _resolve_manager(
        context,
        unsafe_error="unsafe_work_runs_directory",
        unreadable_error="work_runs_directory_unreadable",
    )
    if manager is None:
        return _scan_result([], policy, ok=False, error=error)
    if manager_missing:
        return _scan_result([], policy)
    work_runs_root = manager / "work_runs"
    if _is_reparse(work_runs_root):
        return _scan_result([], policy, ok=False, error="unsafe_work_runs_directory")
    try:
        work_runs_info = work_runs_root.lstat()
    except FileNotFoundError:
        return _scan_result([], policy)
    except OSError:
        return _scan_result([], policy, ok=False, error="work_runs_directory_unreadable")
    if not stat.S_ISDIR(work_runs_info.st_mode):
        return _scan_result([], policy, ok=False, error="work_runs_directory_unreadable")
    try:
        kind_entries = list(work_runs_root.iterdir())
    except OSError:
        return _scan_result([], policy, ok=False, error="work_runs_directory_unreadable")
    try:
        from core.runtime_manager import work_run_store
    except Exception:
        return _scan_result([], policy, ok=False, error="work_run_store_unavailable")

    kind_dirs: list[tuple[str, Path]] = []
    for child in sorted(kind_entries, key=lambda entry: entry.name):
        name = child.name
        if _is_reparse(child):
            return _scan_result([], policy, ok=False, error="unsafe_work_run_kind")
        try:
            child_info = child.lstat()
        except OSError:
            return _scan_result([], policy, ok=False, error="work_runs_directory_unreadable")
        if stat.S_ISLNK(child_info.st_mode):
            return _scan_result([], policy, ok=False, error="unsafe_work_run_kind")
        if not stat.S_ISDIR(child_info.st_mode):
            continue
        try:
            normalized = work_run_store.normalize_run_kind(name)
        except Exception:
            return _scan_result([], policy, ok=False, error="unsafe_work_run_kind")
        if normalized != name or not _SAFE_KIND_RE.fullmatch(name):
            return _scan_result([], policy, ok=False, error="unsafe_work_run_kind")
        kind_dirs.append((name, child))

    items: list[dict] = []
    items_by_kind: dict[str, list[dict]] = {}
    for kind, kind_dir in kind_dirs:
        kind_items, failure = _scan_work_run_kind(
            kind, kind_dir, now=now, work_run_store=work_run_store
        )
        if failure:
            return _scan_result([], policy, ok=False, error=failure)
        items_by_kind[kind] = kind_items
        items.extend(kind_items)

    for kind_items in items_by_kind.values():
        ordered = sorted(
            kind_items, key=lambda item: (-float(item["modifiedAt"]), str(item["id"]))
        )
        keep_rank = {item["id"]: index for index, item in enumerate(ordered)}
        for item in kind_items:
            if item["protected"]:
                continue
            reason = _retention_reason(
                item_id=str(item["id"]),
                modified=float(item["modifiedAt"]),
                now=now,
                older_days=older_days,
                keep_rank=keep_rank.get(str(item["id"])),
                keep_count=keep_newest,
                item_ids=item_ids,
            )
            eligible = not reason
            if eligible:
                reason = "eligible"
            item["reason"] = reason
            item["eligible"] = eligible
            item["protected"] = False
    return _scan_result(items, policy)


def _execute_terminal_work_run(
    root: Path, item: dict, *, now: float, context: dict
) -> dict:
    item_id = str(item.get("id") or "")
    prefix = "work-run:"
    if not item_id.startswith(prefix):
        return _exec_result("skipped", error="invalid_item")
    parts = item_id[len(prefix):].split(":")
    if len(parts) != 2:
        return _exec_result("skipped", error="invalid_item")
    kind, run_id = parts
    if not _SAFE_KIND_RE.fullmatch(kind) or not _SAFE_STEM_RE.fullmatch(run_id):
        return _exec_result("skipped", error="invalid_item")
    if item.get("protected") is True:
        return _exec_result("skipped", error="protected", detail=str(item.get("reason") or ""))
    if item.get("eligible") is False:
        return _exec_result(
            "skipped", error="not_eligible_anymore", detail=str(item.get("reason") or "")
        )
    scan_result = scan(
        root,
        "terminal_work_runs",
        now=now,
        criteria={"older_than_days": 0, "keep_newest": 0, "item_ids": [item_id]},
        context=context,
    )
    if not scan_result.get("ok"):
        return _exec_result(
            "skipped",
            error="category_unavailable",
            detail=str(scan_result.get("error") or ""),
        )
    fresh = None
    for candidate in scan_result.get("items") or []:
        if isinstance(candidate, dict) and candidate.get("id") == item_id:
            fresh = candidate
            break
    if fresh is None:
        return _exec_result("skipped", error="item_missing")
    if fresh.get("protected"):
        return _exec_result("skipped", error="protected", detail=str(fresh.get("reason") or ""))
    if not fresh.get("eligible"):
        return _exec_result(
            "skipped", error="not_eligible_anymore", detail=str(fresh.get("reason") or "")
        )
    try:
        from core.runtime_manager import work_run_store
    except Exception:
        return _exec_result("failed", error="work_run_store_unavailable")
    manager, error, _missing = _resolve_manager(
        context,
        unsafe_error="unsafe_work_runs_directory",
        unreadable_error="work_runs_directory_unreadable",
    )
    if manager is None:
        return _exec_result("skipped", error="category_unavailable", detail=error)
    work_runs_root = manager / "work_runs"
    kind_dir = work_runs_root / kind
    runs_dir = kind_dir / "runs"
    expected = runs_dir / f"{run_id}.json"
    target = fresh.get("target")
    if (
        not isinstance(target, Path)
        or target != expected
        or target.parent != runs_dir
        or target.name != f"{run_id}.json"
    ):
        return _exec_result("skipped", error="unsafe_target")
    provided_target = item.get("target")
    if isinstance(provided_target, Path) and provided_target != expected:
        return _exec_result("skipped", error="unsafe_target")
    if _is_reparse(work_runs_root) or _is_reparse(kind_dir) or _is_reparse(runs_dir) or _is_reparse(target):
        return _exec_result("skipped", error="unsafe_target")
    try:
        target_info = target.lstat()
    except FileNotFoundError:
        return _exec_result("skipped", error="item_missing")
    except OSError:
        return _exec_result("skipped", error="item_unavailable")
    if not stat.S_ISREG(target_info.st_mode) or int(target_info.st_nlink) > 1:
        return _exec_result("skipped", error="unsafe_target")
    try:
        utils.safe_tree(target)
    except Exception as exc:
        return _exec_result("skipped", error=_safe_tree_error_code(exc))
    provided_size = item.get("sizeBytes")
    fresh_size = fresh.get("sizeBytes")
    if (
        type(provided_size) is int
        and provided_size >= 0
        and type(fresh_size) is int
        and fresh_size >= 0
        and provided_size != fresh_size
    ):
        return _exec_result("skipped", error="size_changed")
    try:
        payload = json.loads(target.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return _exec_result("skipped", error="item_missing")
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return _exec_result("skipped", error="snapshot_invalid")
    if not isinstance(payload, dict) or payload.get("runId") != run_id:
        return _exec_result("skipped", error="snapshot_invalid")
    released = max(0, int(target_info.st_size))
    try:
        store = work_run_store.WorkRunStore(root=work_runs_root)
        deleted = store.delete_snapshot(kind, run_id, expected_snapshot=payload)
    except ValueError as exc:
        text = str(exc).strip()
        if text == "work_run_snapshot_changed":
            return _exec_result("skipped", error="work_run_snapshot_changed")
        code = _safe_error_code(exc, "execution_failed")
        return _exec_result("failed", error=code)
    except OSError:
        return _exec_result("failed", error="delete_failed")
    except Exception:
        return _exec_result("failed", error="execution_failed")
    if not isinstance(deleted, dict):
        return _exec_result("failed", error="provider_result_invalid")
    if deleted.get("deleted") is False:
        return _exec_result("skipped", error="item_missing")
    if deleted.get("deleted") is not True:
        return _exec_result("failed", error="provider_result_invalid")
    return _exec_result("deleted", released=released)


# ---------------------------------------------------------------------------
# Public provider interface
# ---------------------------------------------------------------------------


def scan(root: Path, category: str, *, now: float, criteria: dict, context: dict) -> dict:
    """Scan one runtime-manager cleanup category and return filterable items."""
    try:
        root_path = Path(root)
    except (TypeError, ValueError, OSError):
        return {"ok": False, "error": "scan_failed", "items": [], "policy": ""}
    context_dict = context if isinstance(context, dict) else {}
    criteria_dict = criteria if isinstance(criteria, dict) else {}
    try:
        now_value = float(now)
    except (TypeError, ValueError):
        now_value = time.time()
    try:
        if category == "runtime_manager_results":
            return _scan_runtime_manager_results(
                root_path, now=now_value, criteria=criteria_dict, context=context_dict
            )
        if category == "terminal_work_runs":
            return _scan_terminal_work_runs(
                root_path, now=now_value, criteria=criteria_dict, context=context_dict
            )
        return {"ok": False, "error": "unknown_category", "items": [], "policy": ""}
    except Exception:
        return {"ok": False, "error": "scan_failed", "items": [], "policy": ""}


def execute_item(root: Path, category: str, item: dict, *, now: float, context: dict) -> dict:
    """Revalidate and execute one fresh item produced by :func:`scan`."""
    if not isinstance(item, dict):
        return _exec_result("skipped", error="invalid_item")
    try:
        root_path = Path(root)
    except (TypeError, ValueError, OSError):
        return _exec_result("failed", error="execution_failed")
    context_dict = context if isinstance(context, dict) else {}
    try:
        now_value = float(now)
    except (TypeError, ValueError):
        now_value = time.time()
    try:
        if category == "runtime_manager_results":
            return _execute_runtime_manager_result(
                root_path, item, now=now_value, context=context_dict
            )
        if category == "terminal_work_runs":
            return _execute_terminal_work_run(
                root_path, item, now=now_value, context=context_dict
            )
        return _exec_result("failed", error="unknown_category")
    except Exception:
        return _exec_result("failed", error="execution_failed")
