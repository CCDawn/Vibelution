"""Platform cleanup provider: deleted session workspace residue.

Only session workspaces that carry a valid ``.session_deleted`` tombstone and
whose session id is absent from the active/archived session store may become
eligible.  Active and archived sessions are live, recoverable data and stay
protected.  Missing or unreadable session stores fail closed instead of
guessing from tombstones alone.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import stat
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CATEGORY = "deleted_session_residue"
TOMBSTONE_NAME = ".session_deleted"
TOMBSTONE_MAX_BYTES = 64 * 1024
SESSION_ID_MAX_LENGTH = 256
QUARANTINE_RETENTION_DAYS = 7

POLICY_BASE = (
    "只清理带有效 .session_deleted 删除墓碑、且不在活跃/归档会话表里的已删除会话工作区；"
    "活跃会话与归档会话永不进入候选，不跟随链接/重解析点；无法证明会话状态时保持保护。"
)

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SAFE_ERROR_RE = re.compile(r"^[a-z0-9_]{1,64}$")


def _utils():
    from . import platform_cleanup_utils as utils

    return utils


def _failure(error: str, *, policy: str = POLICY_BASE) -> dict[str, Any]:
    return {"ok": False, "error": str(error), "items": [], "policy": policy}


def _result(
    status: str,
    *,
    released_bytes: int = 0,
    quarantine_bytes: int = 0,
    quarantine_id: str = "",
    error: str = "",
    detail: str = "",
) -> dict[str, Any]:
    return {
        "status": str(status),
        "releasedBytes": max(0, int(released_bytes)),
        "quarantineBytes": max(0, int(quarantine_bytes)),
        "quarantineId": str(quarantine_id or ""),
        "error": str(error or ""),
        "detail": str(detail or ""),
    }


def _skipped(reason: str) -> dict[str, Any]:
    # Keep the reason visible in both fields: callers treat ``error`` as a
    # short machine code and ``detail`` as the human explanation.
    return _result("skipped", error=reason, detail=reason)


def _failed(error: str) -> dict[str, Any]:
    return _result("failed", error=error)


def _is_reparse(path: Path, utils) -> bool:
    try:
        if utils.is_reparse_point(path):
            return True
    except FileNotFoundError:
        return False
    except Exception:
        return True
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    try:
        is_junction = getattr(path, "is_junction", None)
        if callable(is_junction) and is_junction():
            return True
    except OSError:
        return True
    except Exception:
        pass
    return False


def _norm_text(value: Any) -> str:
    try:
        return os.path.normcase(
            os.path.normpath(os.path.abspath(os.fspath(value)))
        )
    except Exception:
        return os.path.normcase(os.path.normpath(str(value or "")))


def _same_path(first: Any, second: Any) -> bool:
    return bool(_norm_text(first)) and _norm_text(first) == _norm_text(second)


def _safe_entry_name(name: str) -> bool:
    if not isinstance(name, str) or not name:
        return False
    if name.startswith("."):
        return False
    if len(name) > 200:
        return False
    if _CONTROL_RE.search(name):
        return False
    return "/" not in name and "\\" not in name


def _parse_epoch(value: str) -> float:
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return 0.0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        epoch = float(parsed.timestamp())
    except (OSError, OverflowError, ValueError):
        return 0.0
    return epoch if math.isfinite(epoch) and epoch > 0 else 0.0


def _parse_tombstone(path: Path, utils) -> dict[str, Any]:
    info: dict[str, Any] = {
        "status": "missing",
        "session_id": "",
        "deleted_at": "",
        "deleted_epoch": 0.0,
    }
    try:
        stat_result = path.lstat()
    except FileNotFoundError:
        return info
    except OSError:
        info["status"] = "invalid"
        return info
    if (
        _is_reparse(path, utils)
        or not stat.S_ISREG(stat_result.st_mode)
        or stat_result.st_size < 0
        or stat_result.st_size > TOMBSTONE_MAX_BYTES
    ):
        info["status"] = "invalid"
        return info
    try:
        with path.open("rb") as handle:
            raw = handle.read(TOMBSTONE_MAX_BYTES + 1)
    except OSError:
        info["status"] = "invalid"
        return info
    if len(raw) > TOMBSTONE_MAX_BYTES:
        info["status"] = "invalid"
        return info
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError, RecursionError):
        info["status"] = "invalid"
        return info
    if not isinstance(payload, dict):
        info["status"] = "invalid"
        return info
    schema_version = payload.get("schemaVersion")
    if type(schema_version) is not int or schema_version != 1:
        info["status"] = "invalid"
        return info
    if payload.get("deleted") is not True:
        info["status"] = "invalid"
        return info
    session_id = payload.get("sessionId")
    if (
        not isinstance(session_id, str)
        or not session_id
        or session_id.strip() != session_id
        or len(session_id) > SESSION_ID_MAX_LENGTH
        or _CONTROL_RE.search(session_id)
    ):
        info["status"] = "invalid"
        return info
    deleted_at = ""
    deleted_epoch = 0.0
    deleted_at_raw = payload.get("deletedAt")
    if isinstance(deleted_at_raw, str):
        text = deleted_at_raw.strip()
        if text and len(text) <= 80 and not _CONTROL_RE.search(text):
            deleted_at = text
            deleted_epoch = _parse_epoch(text)
    info.update(
        status="valid",
        session_id=session_id,
        deleted_at=deleted_at,
        deleted_epoch=deleted_epoch,
    )
    return info


def _add_active_id(active: set[str], value: Any) -> None:
    if value is None:
        return
    if not isinstance(value, str):
        raise ValueError("active_session_id_invalid")
    text = value.strip()
    if text:
        active.add(text)


def _read_active_ids(
    db_path: Path, utils
) -> tuple[bool, set[str], str]:
    """Read active/archived session ids from a workspace SQLite store read-only."""
    try:
        if not db_path.exists() and not db_path.is_symlink():
            return False, set(), "session_store_missing"
        if _is_reparse(db_path, utils) or _is_reparse(db_path.parent, utils):
            return False, set(), "session_store_unreadable"
        try:
            stat_result = db_path.lstat()
        except OSError:
            return False, set(), "session_store_unreadable"
        if not stat.S_ISREG(stat_result.st_mode):
            return False, set(), "session_store_unreadable"
        uri = f"{Path(os.path.abspath(str(db_path))).as_uri()}?mode=ro"
        connection = sqlite3.connect(
            uri, uri=True, timeout=1.0, isolation_level=None
        )
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA busy_timeout=1000")
            active: set[str] = set()
            for row in connection.execute(
                "SELECT session_id FROM session_runtime_state"
            ):
                _add_active_id(active, row[0])
            row = connection.execute(
                "SELECT active_session_id FROM workspace_chat_state WHERE id=1"
            ).fetchone()
            if row is not None:
                _add_active_id(active, row[0])
            for row in connection.execute(
                "SELECT session_id FROM sessions WHERE archived_at_ms IS NULL"
            ):
                _add_active_id(active, row[0])
            return True, active, ""
        finally:
            try:
                connection.close()
            except Exception:
                pass
    except Exception:
        return False, set(), "session_store_unreadable"


def _build_roots(
    root_path: Path, data_path: Path, context: dict
) -> list[dict[str, Any]]:
    descriptors: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(kind: str, workspace_root: Path, source_prefix: str, degradable: bool) -> None:
        sessions_root = workspace_root / "sessions"
        key = _norm_text(sessions_root)
        if key in seen:
            return
        seen.add(key)
        descriptors.append(
            {
                "kind": kind,
                "workspace_root": workspace_root,
                "sessions_root": sessions_root,
                "db_path": workspace_root / "chat" / "conversations.sqlite3",
                "source_prefix": source_prefix,
                "degradable": bool(degradable),
            }
        )

    # Governed data storage always keeps strict proof: a missing or unreadable
    # session store fails the whole category closed.
    governed_workspace = data_path / "workspace"
    add("governed", governed_workspace, "workspace/sessions", False)

    # Project-local legacy storage is fixed to context["root"]/workspace.
    context_root_raw = context.get("root")
    legacy_project_root = (
        Path(context_root_raw)
        if context_root_raw not in (None, "")
        else root_path
    )
    legacy_workspace = legacy_project_root / "workspace"
    add("legacy", legacy_workspace, "project-workspace/sessions", True)
    return descriptors


def _context_active_id(context: dict) -> str:
    for key in ("active_session_id", "activeSessionId"):
        value = context.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _criteria_values(criteria: Any) -> tuple[int, int, set[str] | None]:
    if not isinstance(criteria, dict):
        criteria = {}
    try:
        older_days = int(criteria.get("older_than_days") or 0)
    except (TypeError, ValueError):
        older_days = 0
    older_days = max(0, older_days)
    try:
        keep_newest = int(criteria.get("keep_newest") or 0)
    except (TypeError, ValueError):
        keep_newest = 0
    keep_newest = max(0, keep_newest)
    raw_ids = criteria.get("item_ids")
    if raw_ids is None:
        selected: set[str] | None = None
    elif isinstance(raw_ids, str):
        selected = {raw_ids}
    elif isinstance(raw_ids, (list, tuple, set, frozenset)):
        selected = {item for item in raw_ids if isinstance(item, str)}
    else:
        selected = set()
    return older_days, keep_newest, selected


def _classify_item(
    *,
    directory: Path,
    name: str,
    descriptor: dict[str, Any],
    active_ids: set[str],
    utils,
) -> tuple[dict[str, Any], str]:
    """Return (item, state) where state is hard/keep/recent/candidate."""
    tree_ok = True
    try:
        utils.safe_tree(directory)
    except Exception:
        tree_ok = False

    try:
        dir_stat = directory.lstat()
        dir_mtime = float(dir_stat.st_mtime or 0.0)
    except OSError:
        dir_mtime = 0.0

    tombstone = _parse_tombstone(directory / TOMBSTONE_NAME, utils)

    modified = 0.0
    if tree_ok:
        try:
            newest = float(utils.last_write_seconds(directory))
            if math.isfinite(newest) and newest > 0:
                modified = newest
        except Exception:
            pass
        if modified <= 0 and math.isfinite(dir_mtime) and dir_mtime > 0:
            modified = dir_mtime
        deleted_epoch = float(tombstone.get("deleted_epoch") or 0.0)
        if math.isfinite(deleted_epoch) and deleted_epoch > 0:
            modified = max(modified, deleted_epoch)
    elif math.isfinite(dir_mtime) and dir_mtime > 0:
        modified = dir_mtime

    size_ok = True
    size_bytes = 0
    if tree_ok:
        try:
            raw_size = utils.path_size_bytes(directory)
            if (
                isinstance(raw_size, bool)
                or not isinstance(raw_size, int)
                or raw_size < 0
            ):
                raise ValueError("invalid_size")
            size_bytes = raw_size
        except Exception:
            size_ok = False
            size_bytes = 0
    else:
        size_ok = False

    tombstone_valid = tombstone.get("status") == "valid"
    session_id = str(tombstone.get("session_id") or "") if tombstone_valid else ""
    deleted_at = str(tombstone.get("deleted_at") or "") if tombstone_valid else ""

    if descriptor.get("degraded_reason"):
        reason = "session_store_missing"
    elif not tree_ok:
        reason = "unsafe_tree"
    elif tombstone.get("status") == "missing":
        reason = "not_deleted_tombstone"
    elif tombstone.get("status") == "invalid":
        reason = "invalid_tombstone"
    elif tombstone_valid and session_id in active_ids:
        reason = "session_active"
    elif not size_ok:
        reason = "scan_budget_exceeded"
    else:
        reason = ""

    detail = {
        "sessionId": session_id[:160],
        "deletedAt": deleted_at[:80],
        "rootKind": descriptor["kind"],
    }
    target = {
        "workspace_path": str(directory),
        "workspace_root": str(descriptor["sessions_root"]),
        "session_id": session_id,
        "tombstone_deleted_at": deleted_at,
    }
    item = {
        "id": f"session-residue:{name}",
        "name": name,
        "source": f"{descriptor['source_prefix']}/{name}",
        "sizeBytes": int(size_bytes),
        "modifiedAt": float(modified) if math.isfinite(modified) else 0.0,
        "eligible": False,
        "protected": bool(reason),
        "reason": reason,
        "detail": detail,
        "target": target,
    }
    return item, ("hard" if reason else "candidate")


def _apply_retention(
    items: list[dict[str, Any]],
    states: dict[str, str],
    *,
    now: float,
    older_days: int,
    keep_newest: int,
    selected_ids: set[str] | None,
) -> None:
    candidates = [
        item
        for item in items
        if states.get(item["id"]) == "candidate" and not item["protected"]
    ]
    ordered = sorted(
        candidates, key=lambda item: (-float(item["modifiedAt"]), item["id"])
    )
    threshold = float(older_days) * 86400.0
    for index, item in enumerate(ordered):
        if index < keep_newest:
            item["protected"] = True
            item["eligible"] = False
            item["reason"] = "keep_newest"
            states[item["id"]] = "keep"
        elif now - float(item["modifiedAt"]) < threshold:
            item["protected"] = True
            item["eligible"] = False
            item["reason"] = "too_recent"
            states[item["id"]] = "recent"

    for item in items:
        state = states.get(item["id"])
        if state == "hard":
            continue
        if selected_ids is not None and item["id"] not in selected_ids:
            item["eligible"] = False
            item["protected"] = False
            item["reason"] = "not_selected"
            continue
        if state == "keep":
            item["protected"] = True
            item["eligible"] = False
            item["reason"] = "keep_newest"
        elif state == "recent":
            item["protected"] = True
            item["eligible"] = False
            item["reason"] = "too_recent"
        else:
            item["protected"] = False
            item["eligible"] = True
            item["reason"] = "deleted_session_workspace"


def scan(
    root: Path,
    category: str,
    *,
    now: float,
    criteria: dict,
    context: dict,
) -> dict[str, Any]:
    if category != CATEGORY:
        return _failure("unknown_category")
    context = context if isinstance(context, dict) else {}
    try:
        now_value = float(now)
    except (TypeError, ValueError):
        now_value = time.time()
    older_days, keep_newest, selected_ids = _criteria_values(criteria)

    data_raw = context.get("data")
    if data_raw is None or str(data_raw).strip() == "":
        return _failure("storage_unavailable")
    context_root_raw = context.get("root")
    root_raw = (
        context_root_raw
        if context_root_raw not in (None, "") and str(context_root_raw).strip()
        else root
    )
    if root_raw is None or str(root_raw).strip() == "":
        return _failure("storage_unavailable")
    try:
        data_path = Path(data_raw)
        root_path = Path(root_raw)
    except Exception:
        return _failure("storage_unavailable")

    try:
        utils = _utils()
    except Exception:
        return _failure("cleanup_utils_unavailable")

    descriptors = _build_roots(root_path, data_path, context)
    active_ids: set[str] = set()
    active_roots: list[dict[str, Any]] = []
    notes: list[str] = []

    for descriptor in descriptors:
        sessions_root = descriptor["sessions_root"]
        try:
            root_stat = sessions_root.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            if not descriptor["degradable"]:
                return _failure("sessions_root_unreadable")
            descriptor["degraded_reason"] = "session_store_missing"
            descriptor["list_error"] = True
            notes.append("项目本地 legacy 工作区目录不可读，已整根保护")
            active_roots.append(descriptor)
            continue
        if not stat.S_ISDIR(root_stat.st_mode) or _is_reparse(sessions_root, utils):
            if not descriptor["degradable"]:
                return _failure("unsafe_storage_root")
            descriptor["degraded_reason"] = "session_store_missing"
            descriptor["list_error"] = True
            notes.append("项目本地 legacy 工作区根为链接或非常规目录，已整根保护")
            active_roots.append(descriptor)
            continue
        if _is_reparse(descriptor["workspace_root"], utils):
            if not descriptor["degradable"]:
                return _failure("unsafe_storage_root")
            descriptor["degraded_reason"] = "session_store_missing"
            descriptor["list_error"] = True
            notes.append("项目本地 legacy 工作区根为链接，已整根保护")
            active_roots.append(descriptor)
            continue
        db_ok, ids, error = _read_active_ids(descriptor["db_path"], utils)
        if db_ok:
            active_ids.update(ids)
            active_roots.append(descriptor)
        elif descriptor["degradable"]:
            descriptor["degraded_reason"] = "session_store_missing"
            descriptor["degraded_error"] = error
            notes.append(
                "项目本地 legacy 工作区会话数据库缺失或不可读，该根目录全部保持保护"
            )
            active_roots.append(descriptor)
        else:
            return _failure(error, policy=POLICY_BASE)

    context_active = _context_active_id(context)
    if context_active:
        active_ids.add(context_active)

    if not active_roots:
        return {
            "ok": True,
            "error": "",
            "items": [],
            "policy": POLICY_BASE,
        }

    items: list[dict[str, Any]] = []
    states: dict[str, str] = {}
    for descriptor in active_roots:
        if descriptor.get("list_error"):
            continue
        try:
            with os.scandir(descriptor["sessions_root"]) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name)
        except OSError:
            if not descriptor["degradable"]:
                return _failure("sessions_root_unreadable")
            descriptor["degraded_reason"] = "session_store_missing"
            notes.append("项目本地 legacy 工作区目录不可读，已整根保护")
            continue
        for entry in entries:
            name = entry.name
            if not _safe_entry_name(name):
                continue
            directory = descriptor["sessions_root"] / name
            try:
                entry_stat = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISDIR(entry_stat.st_mode):
                continue
            if _is_reparse(directory, utils):
                continue
            item, state = _classify_item(
                directory=directory,
                name=name,
                descriptor=descriptor,
                active_ids=active_ids,
                utils=utils,
            )
            items.append(item)
            states[item["id"]] = state

    _apply_retention(
        items,
        states,
        now=now_value,
        older_days=older_days,
        keep_newest=keep_newest,
        selected_ids=selected_ids,
    )
    items.sort(key=lambda item: (-float(item["modifiedAt"]), item["id"]))

    policy = POLICY_BASE
    if notes:
        policy = f"{POLICY_BASE}（{'；'.join(notes)}）"
    return {"ok": True, "error": "", "items": items, "policy": policy}


def _allowed_workspace_roots(
    root_path: Path, context: dict
) -> list[dict[str, Any]]:
    data_raw = context.get("data")
    if data_raw is None or str(data_raw).strip() == "":
        return []
    try:
        data_path = Path(data_raw)
        root_dir = Path(root_path)
    except Exception:
        return []
    return _build_roots(root_dir, data_path, context)


def _sanitized_quarantine_error(error: Exception) -> str:
    text = str(error or "").strip()
    if "quarantine_cross_device" in text:
        return "quarantine_cross_device"
    if isinstance(error, ValueError) and _SAFE_ERROR_RE.fullmatch(text):
        return text
    name = type(error).__name__
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name or ""):
        return name
    return "quarantine_failed"


def execute_item(
    root: Path,
    category: str,
    item: dict,
    *,
    now: float,
    context: dict,
) -> dict[str, Any]:
    if category != CATEGORY:
        return _failed("unknown_category")
    context = context if isinstance(context, dict) else {}
    if not isinstance(item, dict):
        return _skipped("invalid_item")
    if item.get("protected") is True:
        return _skipped(str(item.get("reason") or "protected"))
    if item.get("eligible") is False:
        return _skipped(str(item.get("reason") or "not_eligible_anymore"))
    target = item.get("target")
    if not isinstance(target, dict):
        return _skipped("invalid_item")
    workspace_raw = target.get("workspace_path")
    workspace_root_raw = target.get("workspace_root")
    session_id = target.get("session_id")
    if (
        not isinstance(workspace_raw, str)
        or not workspace_raw
        or not isinstance(workspace_root_raw, str)
        or not workspace_root_raw
        or not isinstance(session_id, str)
        or not session_id
        or session_id.strip() != session_id
        or len(session_id) > SESSION_ID_MAX_LENGTH
        or _CONTROL_RE.search(session_id)
    ):
        return _skipped("invalid_target")

    try:
        utils = _utils()
    except Exception:
        return _failed("cleanup_utils_unavailable")

    try:
        context_root_raw = context.get("root")
        root_raw = (
            context_root_raw
            if context_root_raw not in (None, "")
            and str(context_root_raw).strip()
            else root
        )
        if root_raw is None or str(root_raw).strip() == "":
            return _skipped("invalid_target")
        root_path = Path(root_raw)
        workspace_path = Path(workspace_raw)
        allowed = _allowed_workspace_roots(root_path, context)
    except Exception:
        return _skipped("invalid_target")

    matched_descriptor = None
    for descriptor in allowed:
        if _same_path(workspace_root_raw, descriptor["sessions_root"]):
            matched_descriptor = descriptor
            break
    if matched_descriptor is None:
        return _skipped("invalid_target")
    expected_root = matched_descriptor["sessions_root"]
    if not _same_path(workspace_path.parent, expected_root):
        return _skipped("invalid_target")
    name = workspace_path.name
    if not _safe_entry_name(name):
        return _skipped("invalid_target")
    if item.get("id") not in (None, "") and item.get("id") != f"session-residue:{name}":
        return _skipped("invalid_target")

    if _is_reparse(workspace_path, utils) or _is_reparse(expected_root, utils):
        return _skipped("unsafe_tree")
    try:
        stat_result = workspace_path.lstat()
    except FileNotFoundError:
        return _skipped("already_missing")
    except OSError:
        return _skipped("not_eligible_anymore")
    if stat.S_ISLNK(stat_result.st_mode) or _is_reparse(workspace_path, utils):
        return _skipped("unsafe_tree")
    if not stat.S_ISDIR(stat_result.st_mode):
        return _skipped("not_eligible_anymore")
    try:
        resolved_dir = workspace_path.resolve(strict=True)
        resolved_root = expected_root.resolve(strict=True)
    except (OSError, RuntimeError):
        return _skipped("not_eligible_anymore")
    if os.path.normcase(str(resolved_dir.parent)) != os.path.normcase(
        str(resolved_root)
    ):
        return _skipped("not_eligible_anymore")

    db_ok, active_ids, _error = _read_active_ids(
        matched_descriptor["db_path"], utils
    )
    if not db_ok:
        return _skipped("not_eligible_anymore")
    context_active = _context_active_id(context)
    if context_active:
        active_ids.add(context_active)
    if session_id in active_ids:
        return _skipped("not_eligible_anymore")

    tombstone = _parse_tombstone(workspace_path / TOMBSTONE_NAME, utils)
    if tombstone.get("status") != "valid":
        return _skipped("not_eligible_anymore")
    if tombstone.get("session_id") != session_id:
        return _skipped("not_eligible_anymore")
    if tombstone.get("session_id") in active_ids:
        return _skipped("not_eligible_anymore")

    try:
        utils.safe_tree(workspace_path)
    except Exception:
        return _skipped("unsafe_tree")

    quarantine_root_raw = context.get("quarantine_root")
    if quarantine_root_raw is None or str(quarantine_root_raw).strip() == "":
        return _failed("quarantine_unavailable")
    try:
        quarantine_root = Path(quarantine_root_raw)
    except Exception:
        return _failed("quarantine_unavailable")

    try:
        total_bytes = int(item.get("sizeBytes") or 0)
    except (TypeError, ValueError):
        total_bytes = 0
    total_bytes = max(0, total_bytes)

    try:
        moved = utils.quarantine_paths(
            quarantine_root=quarantine_root,
            source_category=CATEGORY,
            paths=[workspace_path],
            total_bytes=total_bytes,
            now=now,
            retention_days=QUARANTINE_RETENTION_DAYS,
            description=f"deleted session {session_id[:64]}",
        )
    except Exception as error:
        return _failed(_sanitized_quarantine_error(error))

    if not isinstance(moved, dict):
        return _failed("quarantine_failed")
    quarantine_id = str(moved.get("quarantineId") or "")
    try:
        quarantine_bytes = max(0, int(moved.get("bytes") or 0))
    except (TypeError, ValueError):
        quarantine_bytes = 0
    return _result(
        "quarantined",
        released_bytes=0,
        quarantine_bytes=quarantine_bytes,
        quarantine_id=quarantine_id,
    )
