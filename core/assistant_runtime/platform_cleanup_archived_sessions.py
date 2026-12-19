"""Platform cleanup provider: archived sessions and stale session records.

Two categories live here:

* ``archived_sessions``: live archived sessions (an archived directory row with
  a matching runtime-state row whose ``archive_state.status`` is ``archived``).
  Cleanup calls the native project backend to delete the session, verifies the
  workspace carries the matching ``.session_deleted`` tombstone and moves the
  workspace into a 7-day quarantine.
* ``stale_session_records``: archived directory rows that no longer have any
  runtime-state body.  Cleanup only removes the directory row through the
  native backend (which also drops orphaned debug-snapshot rows); session
  workspaces are never touched.

Scans are read-only and fail closed on unreadable storage, linked/reparse
roots, invalid agent registries and broken task stores.  Legacy project-local
storage is degradable: it protects that root and records a policy note instead
of failing the whole category.
"""

from __future__ import annotations

import hashlib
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

CATEGORIES = ("archived_sessions", "stale_session_records")
QUARANTINE_RETENTION_DAYS = 7

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$")
SAFE_CODE_RE = re.compile(r"^[a-z0-9_]+$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_TOKEN_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_WIN_ABS_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]*")
_UNC_ABS_RE = re.compile(r"\\\\[^\s\\]+\\[^\s\"'<>|]*")
_POSIX_ABS_RE = re.compile(r"(?<![A-Za-z0-9_.~-])/(?:[^\s/\\]+/)*[^\s/\\]*")

_BUSY_STATUSES = frozenset({"queued", "running", "stopping", "paused"})
_CHINESE_TEST_LIKE_KEYWORDS = ("测试", "验收", "连通性")
_ENGLISH_TEST_LIKE_RE = re.compile(
    r"(?:^|[^a-z])(?:test|smoke|connectivity|sanity)"
)
_AGENTS_MAX_BYTES = 16 * 1024 * 1024
_TASK_MAX_BYTES = 16 * 1024 * 1024
_NOT_QUARANTINED_DETAIL = "session_deleted_workspace_not_quarantined"

POLICY_BASE = (
    "只清理目录中已归档且运行态仍为 archived、没有活动会话/Agent 直接绑定/任务引用/子会话/"
    "账本依赖/忙状态冲突的会话；归档会话先调用项目后端原生删除，确认工作区写入匹配的 "
    ".session_deleted 墓碑后再移入保留 7 天的隔离区；失效目录记录只删除目录行，绝不动会话"
    "工作区或正文；无法证明安全、链接/重解析点、存储不可读时保持保护。"
)

_SUMMARY_KEYS = (
    "totalDirectorySessions",
    "activeSessions",
    "archivedDirectoryRecords",
    "liveArchivedSessions",
    "staleDirectoryRecords",
    "hiddenArchived",
    "testLikeArchived",
    "protectedAgentDirectSessions",
    "protectedTaskBoundSessions",
    "tombstonedWorkspaces",
    "workspaceBytes",
)


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------


def _utils():
    from . import platform_cleanup_utils as utils

    return utils


def _sessions_provider():
    from . import platform_cleanup_sessions as provider

    return provider


def _empty_summary() -> dict[str, int]:
    return {key: 0 for key in _SUMMARY_KEYS}


def _failure(error: str, *, policy: str = POLICY_BASE) -> dict[str, Any]:
    return {
        "ok": False,
        "error": str(error),
        "items": [],
        "policy": str(policy),
        "summary": {},
    }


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


def _skipped(reason: str, detail: str | None = None) -> dict[str, Any]:
    return _result(
        "skipped",
        error=str(reason),
        detail=str(reason) if detail is None else str(detail),
    )


def _failed(error: str, detail: str = "") -> dict[str, Any]:
    return _result("failed", error=str(error), detail=str(detail or ""))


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
    target: dict,
) -> dict[str, Any]:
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
        "target": target if isinstance(target, dict) else {},
    }


def _now_value(now: Any) -> float:
    try:
        value = float(now)
    except (TypeError, ValueError):
        return time.time()
    if not math.isfinite(value):
        return time.time()
    return value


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


def _safe_code(value: Any, default: str = "") -> str:
    if isinstance(value, str):
        text = value.strip()
        if text and SAFE_CODE_RE.fullmatch(text):
            return text
    return default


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


def _safe_token(value: Any) -> bool:
    if not isinstance(value, str) or not value or len(value) > 128:
        return False
    if value in {".", ".."} or value.startswith("."):
        return False
    if _CONTROL_RE.search(value):
        return False
    return "/" not in value and "\\" not in value


def _safe_session_workspace_token(session_id: str) -> str:
    raw = str(session_id or "").strip()
    token = _TOKEN_UNSAFE_RE.sub("-", raw).strip("._-") or "session"
    if token != raw or len(token) > 96:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]
        token = f"{token[:84].rstrip('._-') or 'session'}-{digest}"
    return token


def _db_id(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _payload_bytes(raw: Any) -> int:
    if isinstance(raw, bytes):
        return len(raw)
    if isinstance(raw, str):
        return len(raw.encode("utf-8"))
    return 0


def _runtime_payload_info(raw: Any) -> tuple[int, str]:
    size = _payload_bytes(raw)
    text = ""
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = ""
    elif isinstance(raw, str):
        text = raw
    status = ""
    if text:
        try:
            payload = json.loads(text)
        except (ValueError, TypeError, RecursionError):
            payload = None
        if isinstance(payload, dict):
            state = payload.get("archive_state") or payload.get("archiveState")
            if isinstance(state, dict):
                status_raw = state.get("status")
                if isinstance(status_raw, str):
                    status = status_raw.strip().lower()
    return size, status


def _ms_to_seconds(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(number) or number <= 0:
        return 0.0
    seconds = number / 1000.0
    if not math.isfinite(seconds) or seconds <= 0:
        return 0.0
    return seconds


def _iso_utc(seconds: float) -> str:
    if not math.isfinite(seconds) or seconds <= 0:
        return ""
    try:
        return datetime.fromtimestamp(float(seconds), timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    except (OSError, OverflowError, ValueError):
        return ""


def _clean_text(value: Any, max_chars: int, redact_paths: tuple[str, ...] = ()) -> str:
    text = "" if value is None else str(value)
    text = _CONTROL_RE.sub("", text)
    for needle in redact_paths:
        if not needle:
            continue
        try:
            text = re.sub(re.escape(needle), "[path]", text, flags=re.IGNORECASE)
        except re.error:
            continue
    text = _WIN_ABS_RE.sub("[path]", text)
    text = _UNC_ABS_RE.sub("[path]", text)
    text = _POSIX_ABS_RE.sub("[path]", text)
    return text.strip()[:max_chars]


def _is_test_like(title: Any) -> bool:
    folded = str(title or "").casefold()
    if any(keyword in folded for keyword in _CHINESE_TEST_LIKE_KEYWORDS):
        return True
    return bool(_ENGLISH_TEST_LIKE_RE.search(folded))


def _truthy_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


def _hidden_value(hidden_from_index: Any, session_kind: Any, index_kind: Any) -> bool:
    if _truthy_flag(hidden_from_index):
        return True
    kind = str(session_kind or "").strip().lower()
    if kind in {"child", "supervised"}:
        return True
    index = str(index_kind or "").strip().lower()
    return index == "hidden"


def _is_busy(status: Any) -> bool:
    return str(status or "").strip().lower() in _BUSY_STATUSES


def _context_active_id(context: dict) -> str:
    for key in ("active_session_id", "activeSessionId"):
        value = context.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


# ---------------------------------------------------------------------------
# Root descriptors and read-only stores
# ---------------------------------------------------------------------------


def _build_roots(root_path: Path, data_path: Path, context: dict) -> list[dict[str, Any]]:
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
                "agents_dir": workspace_root / "agents",
                "agents_path": workspace_root / "agents" / "agents.json",
                "source_prefix": source_prefix,
                "degradable": bool(degradable),
            }
        )

    governed_workspace = data_path / "workspace"
    add("governed", governed_workspace, "workspace", False)

    context_root_raw = context.get("root")
    if context_root_raw not in (None, "") and str(context_root_raw).strip():
        legacy_project_root = Path(context_root_raw)
    else:
        legacy_project_root = root_path
    legacy_workspace = legacy_project_root / "workspace"
    add("legacy", legacy_workspace, "project-workspace", True)
    return descriptors


def _allowed_descriptors(root_path: Path, context: dict) -> list[dict[str, Any]]:
    data_raw = context.get("data")
    if data_raw is None or str(data_raw).strip() == "":
        return []
    try:
        data_path = Path(data_raw)
    except Exception:
        return []
    context_root_raw = context.get("root")
    if context_root_raw not in (None, "") and str(context_root_raw).strip():
        try:
            root_dir = Path(context_root_raw)
        except Exception:
            root_dir = root_path
    else:
        root_dir = root_path
    try:
        return _build_roots(root_dir, data_path, context)
    except Exception:
        return []


def _read_agent_direct_ids(
    descriptor: dict[str, Any], utils
) -> tuple[bool, set[str], str]:
    agents_dir = descriptor["agents_dir"]
    agents_path = descriptor["agents_path"]
    if _is_reparse(agents_dir, utils):
        return False, set(), "agent_registry_unreadable"
    try:
        dir_info = agents_dir.lstat()
    except FileNotFoundError:
        return True, set(), ""
    except OSError:
        return False, set(), "agent_registry_unreadable"
    if stat.S_ISLNK(dir_info.st_mode) or not stat.S_ISDIR(dir_info.st_mode):
        return False, set(), "agent_registry_unreadable"
    if _is_reparse(agents_path, utils):
        return False, set(), "agent_registry_unreadable"
    try:
        info = agents_path.lstat()
    except FileNotFoundError:
        return True, set(), ""
    except OSError:
        return False, set(), "agent_registry_unreadable"
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return False, set(), "agent_registry_unreadable"
    if int(info.st_size) > _AGENTS_MAX_BYTES:
        return False, set(), "agent_registry_unreadable"
    try:
        with agents_path.open("rb") as handle:
            raw = handle.read(_AGENTS_MAX_BYTES + 1)
    except OSError:
        return False, set(), "agent_registry_unreadable"
    if len(raw) > _AGENTS_MAX_BYTES:
        return False, set(), "agent_registry_unreadable"
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return False, set(), "agent_registry_unreadable"
    if not isinstance(payload, dict):
        return False, set(), "agent_registry_unreadable"
    agents = payload.get("agents")
    if not isinstance(agents, list):
        return False, set(), "agent_registry_unreadable"
    direct_ids: set[str] = set()
    for agent in agents:
        if not isinstance(agent, dict):
            continue
        value = agent.get("directSessionId")
        if isinstance(value, str) and value.strip():
            direct_ids.add(value.strip())
    return True, direct_ids, ""


def _read_task_session_ids(
    context: dict, utils
) -> tuple[bool, set[str], str]:
    raw_runtime = context.get("runtime")
    if raw_runtime is None:
        return True, set(), ""
    if isinstance(raw_runtime, str) and not raw_runtime.strip():
        return True, set(), ""
    try:
        runtime = Path(raw_runtime)
    except (TypeError, ValueError, OSError):
        return False, set(), "task_store_unreadable"
    if _is_reparse(runtime, utils):
        return False, set(), "task_store_unreadable"
    try:
        runtime_info = runtime.lstat()
    except FileNotFoundError:
        return True, set(), ""
    except OSError:
        return False, set(), "task_store_unreadable"
    if not stat.S_ISDIR(runtime_info.st_mode):
        return False, set(), "task_store_unreadable"

    session_ids: set[str] = set()
    for namespace in ("local_assistant_tasks", "external_agents"):
        namespace_dir = runtime / namespace
        if _is_reparse(namespace_dir, utils):
            return False, set(), "task_store_unreadable"
        try:
            namespace_info = namespace_dir.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return False, set(), "task_store_unreadable"
        if not stat.S_ISDIR(namespace_info.st_mode):
            return False, set(), "task_store_unreadable"
        tasks_dir = namespace_dir / "tasks"
        if _is_reparse(tasks_dir, utils):
            return False, set(), "task_store_unreadable"
        try:
            tasks_info = tasks_dir.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return False, set(), "task_store_unreadable"
        if not stat.S_ISDIR(tasks_info.st_mode):
            return False, set(), "task_store_unreadable"
        try:
            entries = sorted(tasks_dir.iterdir(), key=lambda path: path.name)
        except OSError:
            return False, set(), "task_store_unreadable"
        for path in entries:
            if not path.name.lower().endswith(".json"):
                continue
            if _is_reparse(path, utils):
                return False, set(), "task_store_unreadable"
            try:
                info = path.lstat()
            except OSError:
                return False, set(), "task_store_unreadable"
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                return False, set(), "task_store_unreadable"
            if int(info.st_size) > _TASK_MAX_BYTES:
                return False, set(), "task_store_unreadable"
            try:
                with path.open("rb") as handle:
                    raw = handle.read(_TASK_MAX_BYTES + 1)
            except OSError:
                return False, set(), "task_store_unreadable"
            if len(raw) > _TASK_MAX_BYTES:
                return False, set(), "task_store_unreadable"
            try:
                payload = json.loads(raw.decode("utf-8-sig"))
            except (UnicodeDecodeError, ValueError, TypeError, RecursionError):
                return False, set(), "task_store_unreadable"
            if not isinstance(payload, dict):
                return False, set(), "task_store_unreadable"
            value = payload.get("sessionId")
            if isinstance(value, str) and value.strip():
                session_ids.add(value.strip())
    return True, session_ids, ""


def _read_session_store(
    descriptor: dict[str, Any], utils
) -> tuple[bool, dict[str, Any] | None, str]:
    db_path = descriptor["db_path"]
    if _is_reparse(db_path, utils) or _is_reparse(db_path.parent, utils):
        return False, None, "session_store_unreadable"
    try:
        info = db_path.lstat()
    except FileNotFoundError:
        return False, None, "session_store_missing"
    except OSError:
        return False, None, "session_store_unreadable"
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return False, None, "session_store_unreadable"

    try:
        uri = f"{Path(os.path.abspath(str(db_path))).as_uri()}?mode=ro"
        connection = sqlite3.connect(
            uri, uri=True, timeout=1.0, isolation_level=None
        )
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA busy_timeout=1000")

            raw_sessions = [
                tuple(row)
                for row in connection.execute(
                    "SELECT session_id, agent_id, parent_session_id, title, status, "
                    "updated_at_ms, archived_at_ms, session_kind, "
                    "conversation_index_kind, hidden_from_index FROM sessions"
                )
            ]

            runtime_map: dict[str, dict[str, Any]] = {}
            for row in connection.execute(
                "SELECT session_id, payload_json FROM session_runtime_state"
            ):
                runtime_id = _db_id(row[0])
                if not runtime_id:
                    continue
                payload_size, archive_status = _runtime_payload_info(row[1])
                runtime_map[runtime_id] = {
                    "payload_bytes": payload_size,
                    "archive_status": archive_status,
                }

            debug_ids: set[str] = set()
            debug_bytes: dict[str, int] = {}
            for row in connection.execute(
                "SELECT session_id, payload_json FROM session_debug_snapshots"
            ):
                debug_id = _db_id(row[0])
                if not debug_id:
                    continue
                debug_ids.add(debug_id)
                debug_bytes[debug_id] = debug_bytes.get(debug_id, 0) + _payload_bytes(row[1])

            db_active_id = ""
            state_row = connection.execute(
                "SELECT active_session_id FROM workspace_chat_state WHERE id=1"
            ).fetchone()
            if state_row is not None:
                raw_active = state_row[0]
                if isinstance(raw_active, str) and raw_active.strip():
                    db_active_id = raw_active.strip()

            ledger_ids: set[str] = set()
            for sql in (
                "SELECT session_id FROM turns",
                "SELECT session_id FROM checkpoints",
                "SELECT session_id FROM session_projection_offsets",
                "SELECT session_id FROM session_admissions",
            ):
                for row in connection.execute(sql):
                    ledger_id = _db_id(row[0])
                    if ledger_id:
                        ledger_ids.add(ledger_id)
            for row in connection.execute(
                "SELECT source_session_id, target_session_id FROM session_edges"
            ):
                for value in tuple(row)[:2]:
                    edge_id = _db_id(value)
                    if edge_id:
                        ledger_ids.add(edge_id)
        finally:
            try:
                connection.close()
            except Exception:
                pass
    except Exception:
        return False, None, "session_store_unreadable"

    parent_children: dict[str, set[str]] = {}
    sessions: list[dict[str, Any]] = []
    for row in raw_sessions:
        raw_sid = row[0] if len(row) > 0 else None
        child_id = _db_id(raw_sid)
        parent_value = row[2] if len(row) > 2 else None
        parent_id = _db_id(parent_value).strip()
        if parent_id:
            parent_children.setdefault(parent_id, set()).add(child_id)
        if not isinstance(raw_sid, str) or not SESSION_ID_RE.fullmatch(raw_sid):
            continue
        sessions.append(
            {
                "session_id": raw_sid,
                "agent_id": row[1] if isinstance(row[1], str) else "",
                "parent_session_id": parent_id,
                "title": row[3] if isinstance(row[3], str) else "",
                "status": row[4] if isinstance(row[4], str) else "",
                "updated_at_ms": row[5] if len(row) > 5 else None,
                "archived_at_ms": row[6] if len(row) > 6 else None,
                "session_kind": row[7] if len(row) > 7 and isinstance(row[7], str) else "",
                "conversation_index_kind": (
                    row[8] if len(row) > 8 and isinstance(row[8], str) else ""
                ),
                "hidden_from_index": row[9] if len(row) > 9 else 0,
            }
        )
    return (
        True,
        {
            "sessions": sessions,
            "runtime": runtime_map,
            "debug_ids": debug_ids,
            "debug_bytes": debug_bytes,
            "active_ids": {db_active_id} if db_active_id else set(),
            "ledger_ids": ledger_ids,
            "children_by_parent": parent_children,
        },
        "",
    )


def _load_descriptor(
    descriptor: dict[str, Any],
    *,
    utils,
    notes: list[str],
    direct_ids: set[str],
    redact_paths: list[str],
) -> tuple[dict[str, Any] | None, str]:
    workspace_root = descriptor["workspace_root"]
    degradable = bool(descriptor["degradable"])
    redact_paths.append(str(workspace_root))
    redact_paths.append(str(descriptor["sessions_root"]))

    if _is_reparse(workspace_root, utils):
        if not degradable:
            return None, "session_store_unreadable"
        notes.append("项目本地 legacy 工作区根为链接或重解析点，已整根保护")
        return None, ""
    try:
        workspace_info = workspace_root.lstat()
    except FileNotFoundError:
        workspace_info = None
    except OSError:
        if not degradable:
            return None, "session_store_unreadable"
        notes.append("项目本地 legacy 工作区目录不可读，已整根保护")
        return None, ""
    if workspace_info is not None:
        if stat.S_ISLNK(workspace_info.st_mode) or not stat.S_ISDIR(workspace_info.st_mode):
            if not degradable:
                return None, "session_store_unreadable"
            notes.append("项目本地 legacy 工作区根为非常规目录，已整根保护")
            return None, ""
    elif degradable:
        notes.append("项目本地 legacy 工作区目录缺失，已整根保护")
        return None, ""

    root_protection_reason = ""
    agents_ok, agents_ids, _agents_error = _read_agent_direct_ids(descriptor, utils)
    if not agents_ok:
        if not degradable:
            return None, "agent_registry_unreadable"
        notes.append("项目本地 legacy Agents 注册表不可读，该根目录条目保持保护")
        root_protection_reason = "agent_registry_unreadable"
    else:
        direct_ids.update(agents_ids)

    db_ok, store, db_error = _read_session_store(descriptor, utils)
    if not db_ok:
        if not degradable:
            return None, db_error
        notes.append("项目本地 legacy 会话数据库缺失或不可读，该根目录条目保持保护")
        return None, ""

    if degradable and not root_protection_reason:
        sessions_root = descriptor["sessions_root"]
        if _is_reparse(sessions_root, utils):
            root_protection_reason = "unsafe_tree"
            notes.append("项目本地 legacy 会话工作区根为链接或重解析点，已整根保护")
        else:
            try:
                sessions_info = sessions_root.lstat()
            except FileNotFoundError:
                sessions_info = None
            except OSError:
                root_protection_reason = "unsafe_tree"
                notes.append("项目本地 legacy 会话工作区目录不可读，已整根保护")
            else:
                if sessions_info is not None and (
                    stat.S_ISLNK(sessions_info.st_mode)
                    or not stat.S_ISDIR(sessions_info.st_mode)
                ):
                    root_protection_reason = "unsafe_tree"
                    notes.append("项目本地 legacy 会话工作区根为非常规目录，已整根保护")

    assert store is not None
    return (
        {
            **store,
            "descriptor": descriptor,
            "root_protection_reason": root_protection_reason,
        },
        "",
    )


# ---------------------------------------------------------------------------
# Workspace inspection
# ---------------------------------------------------------------------------


def _workspace_metrics(
    sessions_root: Path, token: str, session_id: str, utils
) -> dict[str, Any]:
    workspace = Path(sessions_root) / token
    metrics: dict[str, Any] = {
        "path": workspace,
        "present": False,
        "size": 0,
        "mtime": 0.0,
        "reason": "",
        "tombstoned": False,
    }
    if _is_reparse(sessions_root, utils):
        metrics["reason"] = "unsafe_tree"
        return metrics
    try:
        root_info = sessions_root.lstat()
    except FileNotFoundError:
        return metrics
    except OSError:
        metrics["reason"] = "unsafe_tree"
        return metrics
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        metrics["reason"] = "unsafe_tree"
        return metrics

    if _is_reparse(workspace, utils):
        try:
            workspace.lstat()
            metrics["present"] = True
        except OSError:
            metrics["present"] = False
        metrics["reason"] = "unsafe_tree"
        return metrics
    try:
        workspace_info = workspace.lstat()
    except FileNotFoundError:
        return metrics
    except OSError:
        metrics["reason"] = "unsafe_tree"
        return metrics
    metrics["present"] = True
    if stat.S_ISLNK(workspace_info.st_mode) or not stat.S_ISDIR(workspace_info.st_mode):
        metrics["reason"] = "unsafe_tree"
        return metrics

    try:
        resolved_dir = workspace.resolve(strict=True)
        resolved_root = sessions_root.resolve(strict=True)
    except (OSError, RuntimeError):
        metrics["reason"] = "unsafe_tree"
        return metrics
    if (
        os.path.normcase(str(resolved_dir.parent)) != os.path.normcase(str(resolved_root))
        or os.path.normcase(resolved_dir.name) != os.path.normcase(token)
    ):
        metrics["reason"] = "unsafe_tree"
        return metrics

    try:
        utils.safe_tree(workspace)
    except Exception as exc:
        text = str(exc).strip() if isinstance(exc, ValueError) else ""
        metrics["reason"] = "scan_budget_exceeded" if text == "scan_budget_exceeded" else "unsafe_tree"
        return metrics

    try:
        raw_size = utils.path_size_bytes(workspace)
        if isinstance(raw_size, bool) or not isinstance(raw_size, int) or raw_size < 0:
            raise ValueError("size_invalid")
        metrics["size"] = raw_size
    except ValueError as exc:
        text = str(exc).strip()
        metrics["reason"] = "scan_budget_exceeded" if text == "scan_budget_exceeded" else "unsafe_tree"
    except Exception:
        metrics["reason"] = "unsafe_tree"

    try:
        newest = float(utils.last_write_seconds(workspace))
        if math.isfinite(newest) and newest > 0:
            metrics["mtime"] = newest
    except Exception:
        pass

    try:
        tombstone = _sessions_provider()._parse_tombstone(
            workspace / ".session_deleted", utils
        )
        if (
            isinstance(tombstone, dict)
            and tombstone.get("status") == "valid"
            and tombstone.get("session_id") == session_id
        ):
            metrics["tombstoned"] = True
    except Exception:
        pass
    return metrics


# ---------------------------------------------------------------------------
# Scan implementation
# ---------------------------------------------------------------------------


def _has_children(session_id: str, parent_children: dict[str, set[str]]) -> bool:
    children = parent_children.get(session_id)
    if not children:
        return False
    return any(child != session_id for child in children)


def _analyze_entry(
    entry: dict[str, Any],
    *,
    category: str,
    context_active_id: str,
    direct_ids: set[str],
    task_ids: set[str],
    summary: dict[str, int],
    live_items: list[dict[str, Any]],
    stale_items: list[dict[str, Any]],
    states: dict[str, str],
    redact_paths: tuple[str, ...],
    utils,
) -> None:
    descriptor = entry["descriptor"]
    sessions_root = descriptor["sessions_root"]
    source_prefix = descriptor["source_prefix"]
    root_protection_reason = str(entry.get("root_protection_reason") or "")
    runtime_map = entry["runtime"]
    debug_ids = entry["debug_ids"]
    debug_bytes = entry["debug_bytes"]
    ledger_ids = entry["ledger_ids"]
    parent_children = entry["children_by_parent"]

    active_ids = set(entry["active_ids"])
    if context_active_id:
        active_ids.add(context_active_id)

    for session in entry["sessions"]:
        session_id = session["session_id"]
        summary["totalDirectorySessions"] += 1
        archived_raw = session["archived_at_ms"]
        if archived_raw is None:
            summary["activeSessions"] += 1
            continue

        archived_seconds = _ms_to_seconds(archived_raw)
        updated_seconds = _ms_to_seconds(session["updated_at_ms"])
        runtime_info = runtime_map.get(session_id)
        is_live = runtime_info is not None

        summary["archivedDirectoryRecords"] += 1
        if is_live:
            summary["liveArchivedSessions"] += 1
        else:
            summary["staleDirectoryRecords"] += 1

        hidden = _hidden_value(
            session["hidden_from_index"],
            session["session_kind"],
            session["conversation_index_kind"],
        )
        if hidden:
            summary["hiddenArchived"] += 1
        raw_title = session["title"]
        test_like = _is_test_like(raw_title)
        if test_like:
            summary["testLikeArchived"] += 1
        if session_id in direct_ids:
            summary["protectedAgentDirectSessions"] += 1
        if session_id in task_ids:
            summary["protectedTaskBoundSessions"] += 1

        token = _safe_session_workspace_token(session_id)
        workspace = _workspace_metrics(sessions_root, token, session_id, utils)
        if workspace["tombstoned"]:
            summary["tombstonedWorkspaces"] += 1
        if workspace["size"] > 0:
            summary["workspaceBytes"] += int(workspace["size"])

        title = _clean_text(raw_title, 80, redact_paths)
        agent_id = _clean_text(session["agent_id"], 160, redact_paths)
        archived_at_iso = _iso_utc(archived_seconds)
        has_children = _has_children(session_id, parent_children)
        has_ledger = session_id in ledger_ids
        busy = _is_busy(session["status"])
        source = f"{source_prefix}/chat/sessions/{session_id}"

        if is_live:
            modified = max(
                archived_seconds,
                updated_seconds,
                float(workspace["mtime"] or 0.0),
            )
            if not math.isfinite(modified) or modified < 0:
                modified = 0.0
            reason = ""
            if runtime_info["archive_status"] != "archived":
                reason = "archive_state_mismatch"
            elif session_id in active_ids:
                reason = "active_session"
            elif session_id in direct_ids:
                reason = "agent_direct_session"
            elif session_id in task_ids:
                reason = "task_bound_session"
            elif has_children:
                reason = "has_child_sessions"
            elif has_ledger:
                reason = "has_ledger_rows"
            elif busy:
                reason = "session_busy"
            elif root_protection_reason:
                reason = root_protection_reason
            elif workspace["reason"]:
                reason = workspace["reason"]
            elif modified <= 0:
                reason = "modified_time_unknown"

            detail = {
                "sessionId": session_id,
                "title": title,
                "archivedAt": archived_at_iso,
                "hidden": bool(hidden),
                "agentId": agent_id,
                "workspacePresent": bool(workspace["present"]),
                "workspaceBytes": max(0, int(workspace["size"])),
                "runtimeStateBytes": int(runtime_info["payload_bytes"])
                + int(debug_bytes.get(session_id, 0)),
                "testLike": bool(test_like),
            }
            target = {
                "session_id": session_id,
                "workspace_token": token,
                "workspace_path": str(workspace["path"]),
                "sessions_root": str(sessions_root),
            }
            item = _item(
                item_id=f"archived-session:{session_id}",
                name=session_id,
                source=source,
                size=max(0, int(workspace["size"])),
                modified=modified,
                eligible=False,
                protected=bool(reason),
                reason=reason,
                detail=detail,
                target=target,
            )
            live_items.append(item)
            states[item["id"]] = "hard" if reason else "candidate"
        else:
            modified = archived_seconds if archived_seconds > 0 else updated_seconds
            if not math.isfinite(modified) or modified < 0:
                modified = 0.0
            reason = ""
            if session_id in active_ids:
                reason = "active_session"
            elif session_id in direct_ids:
                reason = "agent_direct_session"
            elif session_id in task_ids:
                reason = "task_bound_session"
            elif has_children:
                reason = "has_child_sessions"
            elif has_ledger:
                reason = "has_ledger_rows"
            elif busy:
                reason = "session_busy"
            elif root_protection_reason:
                reason = root_protection_reason
            elif workspace["reason"] == "unsafe_tree":
                reason = "unsafe_tree"
            elif workspace["present"] and not workspace["tombstoned"]:
                reason = "workspace_activity"
            elif modified <= 0:
                reason = "modified_time_unknown"

            detail = {
                "sessionId": session_id,
                "title": title,
                "archivedAt": archived_at_iso,
                "hidden": bool(hidden),
                "agentId": agent_id,
                "workspaceTombstoned": bool(workspace["tombstoned"]),
                "hasDebugSnapshot": bool(session_id in debug_ids),
                "testLike": bool(test_like),
            }
            item = _item(
                item_id=f"stale-session:{session_id}",
                name=session_id,
                source=source,
                size=0,
                modified=modified,
                eligible=False,
                protected=bool(reason),
                reason=reason,
                detail=detail,
                target={"session_id": session_id},
            )
            stale_items.append(item)
            states[item["id"]] = "hard" if reason else "candidate"


def _apply_retention(
    items: list[dict[str, Any]],
    states: dict[str, str],
    *,
    category: str,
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

    final_reason = (
        "archived_session_cleanup"
        if category == "archived_sessions"
        else "stale_session_record"
    )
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
            item["reason"] = final_reason


def _scan(
    root: Path,
    category: str,
    *,
    now: float,
    criteria: dict,
    context: dict,
) -> dict[str, Any]:
    if category not in CATEGORIES:
        return _failure("unknown_category")
    context = context if isinstance(context, dict) else {}
    now_value = _now_value(now)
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

    tasks_ok, task_ids, task_error = _read_task_session_ids(context, utils)
    if not tasks_ok:
        return _failure(task_error)

    context_active_id = _context_active_id(context)
    descriptors = _build_roots(root_path, data_path, context)
    notes: list[str] = []
    direct_ids: set[str] = set()
    redact_paths: list[str] = [str(root_path), str(data_path)]
    entries: list[dict[str, Any]] = []
    for descriptor in descriptors:
        entry, error = _load_descriptor(
            descriptor,
            utils=utils,
            notes=notes,
            direct_ids=direct_ids,
            redact_paths=redact_paths,
        )
        if error:
            return _failure(error)
        if entry is not None:
            entries.append(entry)

    unique_redact = tuple(
        sorted({path for path in redact_paths if path}, key=len, reverse=True)
    )
    summary = _empty_summary()
    live_items: list[dict[str, Any]] = []
    stale_items: list[dict[str, Any]] = []
    states: dict[str, str] = {}
    for entry in entries:
        _analyze_entry(
            entry,
            category=category,
            context_active_id=context_active_id,
            direct_ids=direct_ids,
            task_ids=task_ids,
            summary=summary,
            live_items=live_items,
            stale_items=stale_items,
            states=states,
            redact_paths=unique_redact,
            utils=utils,
        )

    items = live_items if category == "archived_sessions" else stale_items
    _apply_retention(
        items,
        states,
        category=category,
        now=now_value,
        older_days=older_days,
        keep_newest=keep_newest,
        selected_ids=selected_ids,
    )
    items.sort(key=lambda item: (-float(item["modifiedAt"]), item["id"]))

    policy = POLICY_BASE
    if notes:
        policy = f"{POLICY_BASE}（{'；'.join(notes)}）"
    return {
        "ok": True,
        "error": "",
        "items": items,
        "policy": policy,
        "summary": summary,
    }


# ---------------------------------------------------------------------------
# Execute implementation
# ---------------------------------------------------------------------------


def _project_operation(context: dict, name: str):
    project_ops = context.get("project_ops")
    if not isinstance(project_ops, dict):
        return None
    operation = project_ops.get(name)
    return operation if callable(operation) else None


def _native_failure_error(result: dict[str, Any]) -> str:
    return _safe_code(result.get("error"), "native_operation_failed") or "native_operation_failed"


def _native_status(result: dict[str, Any]) -> str:
    raw = result.get("status")
    if not isinstance(raw, str):
        return ""
    return raw.strip().lower()


def _execute_archived_session(
    root: Path,
    item: dict[str, Any],
    *,
    now: float,
    context: dict,
) -> dict[str, Any]:
    if item.get("protected") is True:
        return _skipped(_safe_code(item.get("reason"), "protected"))
    if item.get("eligible") is not True:
        return _skipped(_safe_code(item.get("reason"), "not_eligible_anymore"))

    target = item.get("target")
    if not isinstance(target, dict):
        return _skipped("invalid_target")
    session_id = target.get("session_id")
    if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
        return _skipped("invalid_target")
    item_id = item.get("id")
    if item_id not in (None, "") and item_id != f"archived-session:{session_id}":
        return _skipped("invalid_target")

    expected_token = _safe_session_workspace_token(session_id)
    if not _safe_token(expected_token):
        return _skipped("invalid_target")
    provided_token = target.get("workspace_token")
    if not isinstance(provided_token, str) or provided_token != expected_token:
        return _skipped("invalid_target")
    sessions_root_raw = target.get("sessions_root")
    workspace_raw = target.get("workspace_path")
    if (
        not isinstance(sessions_root_raw, str)
        or not sessions_root_raw.strip()
        or not isinstance(workspace_raw, str)
        or not workspace_raw.strip()
    ):
        return _skipped("invalid_target")

    try:
        utils = _utils()
    except Exception:
        return _failed("cleanup_utils_unavailable")
    descriptors = _allowed_descriptors(root, context)
    matched = None
    for descriptor in descriptors:
        if _same_path(sessions_root_raw, descriptor["sessions_root"]):
            matched = descriptor
            break
    if matched is None:
        return _skipped("invalid_target")
    expected_root = matched["sessions_root"]
    expected_workspace = expected_root / expected_token
    if not _same_path(workspace_raw, expected_workspace):
        return _skipped("invalid_target")
    if not _safe_token(expected_token):
        return _skipped("invalid_target")

    operation = _project_operation(context, "delete_archived_session")
    if operation is None:
        return _failed("native_project_operation_unavailable")
    try:
        result = operation(session_id)
    except Exception:
        return _failed("native_operation_failed")
    if not isinstance(result, dict):
        return _failed("native_operation_result_invalid")
    if result.get("ok") is False:
        return _failed(_native_failure_error(result))

    status = _native_status(result)
    if status in {"busy", "not_archived", "not_found", "blocked"}:
        error = _safe_code(result.get("reason"), "native_operation_refused")
        return _result("skipped", error=error, detail=status)
    if status not in {"deleted", "already_deleted"}:
        return _failed("native_operation_result_invalid")

    if status == "already_deleted":
        try:
            expected_workspace.lstat()
        except FileNotFoundError:
            return _skipped("already_deleted")
        except OSError:
            pass

    if _is_reparse(expected_root, utils):
        return _failed("unsafe_tree", _NOT_QUARANTINED_DETAIL)
    if _is_reparse(expected_workspace, utils):
        return _failed("unsafe_tree", _NOT_QUARANTINED_DETAIL)
    try:
        workspace_info = expected_workspace.lstat()
    except FileNotFoundError:
        return _result("quarantined", released_bytes=0)
    except OSError:
        return _failed("unsafe_tree", _NOT_QUARANTINED_DETAIL)
    if stat.S_ISLNK(workspace_info.st_mode) or not stat.S_ISDIR(workspace_info.st_mode):
        return _failed("unsafe_tree", _NOT_QUARANTINED_DETAIL)

    try:
        resolved_dir = expected_workspace.resolve(strict=True)
        resolved_root = expected_root.resolve(strict=True)
    except (OSError, RuntimeError):
        return _failed("unsafe_tree", _NOT_QUARANTINED_DETAIL)
    if (
        os.path.normcase(str(resolved_dir.parent)) != os.path.normcase(str(resolved_root))
        or os.path.normcase(resolved_dir.name) != os.path.normcase(expected_token)
    ):
        return _failed("unsafe_tree", _NOT_QUARANTINED_DETAIL)
    try:
        utils.safe_tree(expected_workspace)
    except Exception:
        return _failed("unsafe_tree", _NOT_QUARANTINED_DETAIL)

    try:
        tombstone = _sessions_provider()._parse_tombstone(
            expected_workspace / ".session_deleted", utils
        )
    except Exception:
        tombstone = None
    if (
        not isinstance(tombstone, dict)
        or tombstone.get("status") != "valid"
        or tombstone.get("session_id") != session_id
    ):
        return _failed("workspace_not_marked_deleted", _NOT_QUARANTINED_DETAIL)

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
            source_category="archived_sessions",
            paths=[expected_workspace],
            total_bytes=total_bytes,
            now=now,
            retention_days=QUARANTINE_RETENTION_DAYS,
            description=f"archived session {session_id[:64]}",
        )
    except Exception as error:
        return _failed(_sessions_provider()._sanitized_quarantine_error(error))
    if not isinstance(moved, dict):
        return _failed("quarantine_failed")
    try:
        quarantine_bytes = max(0, int(moved.get("bytes") or 0))
    except (TypeError, ValueError):
        quarantine_bytes = 0
    return _result(
        "quarantined",
        released_bytes=0,
        quarantine_bytes=quarantine_bytes,
        quarantine_id=str(moved.get("quarantineId") or ""),
    )


def _execute_stale_record(
    root: Path,
    item: dict[str, Any],
    *,
    now: float,
    context: dict,
) -> dict[str, Any]:
    del root, now
    if item.get("protected") is True:
        return _skipped(_safe_code(item.get("reason"), "protected"))
    if item.get("eligible") is not True:
        return _skipped(_safe_code(item.get("reason"), "not_eligible_anymore"))
    target = item.get("target")
    if not isinstance(target, dict):
        return _skipped("invalid_target")
    session_id = target.get("session_id")
    if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
        return _skipped("invalid_target")
    item_id = item.get("id")
    if item_id not in (None, "") and item_id != f"stale-session:{session_id}":
        return _skipped("invalid_item")

    operation = _project_operation(context, "purge_retired_session_record")
    if operation is None:
        return _failed("native_project_operation_unavailable")
    try:
        result = operation(session_id)
    except Exception:
        return _failed("native_operation_failed")
    if not isinstance(result, dict):
        return _failed("native_operation_result_invalid")
    if result.get("ok") is False:
        return _failed(_native_failure_error(result))

    status = _native_status(result)
    if status in {"purged", "already_missing"}:
        return _result("deleted", released_bytes=0)
    if status in {"blocked", "not_found", "not_archived", "busy"}:
        error = _safe_code(result.get("reason"), status)
        return _result("skipped", error=error, detail=status)
    return _failed("native_operation_result_invalid")


# ---------------------------------------------------------------------------
# Public provider interface
# ---------------------------------------------------------------------------


def scan(
    root: Path,
    category: str,
    *,
    now: float,
    criteria: dict,
    context: dict,
) -> dict[str, Any]:
    """Scan one archived-session cleanup category and return filterable items."""
    try:
        return _scan(root, category, now=now, criteria=criteria, context=context)
    except Exception:
        return _failure("scan_failed")


def execute_item(
    root: Path,
    category: str,
    item: dict,
    *,
    now: float,
    context: dict,
) -> dict[str, Any]:
    """Revalidate and execute one fresh item produced by :func:`scan`."""
    if not isinstance(item, dict):
        return _skipped("invalid_item")
    try:
        root_path = Path(root)
    except (TypeError, ValueError, OSError):
        return _failed("execution_failed")
    context_dict = context if isinstance(context, dict) else {}
    now_value = _now_value(now)
    try:
        if category == "archived_sessions":
            return _execute_archived_session(
                root_path, item, now=now_value, context=context_dict
            )
        if category == "stale_session_records":
            return _execute_stale_record(
                root_path, item, now=now_value, context=context_dict
            )
        return _failed("unknown_category")
    except Exception:
        return _failed("execution_failed")
