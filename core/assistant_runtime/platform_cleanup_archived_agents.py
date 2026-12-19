"""Platform cleanup provider: archived Agents.

The scan reads the raw Agent registry without calling repair-capable directory
getters.  Only Agents whose status is ``archived`` and that are not protected
(and not the personal assistant) may become eligible.  Execution delegates to
the project backend's native ``purge_archived_agent`` operation; this module
never removes registry entries or workspace files itself.
"""

from __future__ import annotations

import json
import math
import os
import posixpath
import re
import stat
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.assistant_runtime import platform_cleanup_utils as utils

CATEGORIES = ("archived_agents",)
CATEGORY = "archived_agents"

SOURCE_GOVERNED = "workspace/agents"
SOURCE_LEGACY = "project-workspace/agents"

MAX_SCAN_ENTRIES = 50000
MAX_UNMANAGED_SUBDIRS = 5000
MAX_DETAIL_CHARS = 80

POLICY_BASE = (
    "只清理状态为 archived 且不受保护的 Agent；执行需经审批并走项目后端原生不可恢复 purge"
    "（删除 Agent 记录、私有工作区、相关会话与房间/团队/模式绑定）；"
    "系统/受保护 Agent 与 active Agent 永不清理；未登记的孤儿工作区只做分析提示、不删除；"
    "不跟随链接、junction 或重解析点。"
)

_AGENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$")
_ITEM_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_SAFE_ID_FRAGMENT_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_SAFE_CODE_RE = re.compile(r"^[a-z0-9_]+$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_WIN_ABS_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]*")
_UNC_ABS_RE = re.compile(r"\\\\[^\s\\]+\\[^\s\"'<>|]*")
_POSIX_ABS_RE = re.compile(r"(?<![A-Za-z0-9_.~-])/(?:[^\s/\\]+/)*[^\s/\\]*")

_PROTECTED_RESEARCH_ORG_ROLES = frozenset(
    {"ceo", "organization_advisor", "capability_steward", "knowledge_steward"}
)
_SYSTEM_ROLE_KEYS = (
    "systemRole",
    "selfEvolutionRole",
    "supervisedRole",
    "aiSearchRole",
)
_SKIPPED_NATIVE_STATUSES = frozenset(
    {"not_archived", "protected", "busy", "not_found", "blocked", "already_missing"}
)


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------


def _empty_summary() -> dict[str, int]:
    return {
        "totalAgents": 0,
        "activeAgents": 0,
        "archivedAgents": 0,
        "protectedArchivedAgents": 0,
        "archivedWithWorkspace": 0,
        "archivedWorkspaceBytes": 0,
        "totalWorkspaceBytes": 0,
        "unmanagedWorkspaceCount": 0,
        "unmanagedWorkspaceBytes": 0,
        "invalidRecords": 0,
    }


def _failure(error: str, *, policy: str = POLICY_BASE) -> dict[str, Any]:
    return {
        "ok": False,
        "error": str(error),
        "items": [],
        "policy": policy,
        "summary": _empty_summary(),
    }


def _success(items: list[dict[str, Any]], policy: str, summary: dict[str, int]) -> dict[str, Any]:
    return {
        "ok": True,
        "error": "",
        "items": items,
        "policy": policy,
        "summary": summary,
    }


def _result(
    status: str,
    *,
    released_bytes: int = 0,
    error: str = "",
    detail: str = "",
) -> dict[str, Any]:
    return {
        "status": str(status),
        "releasedBytes": max(0, int(released_bytes)),
        "quarantineBytes": 0,
        "quarantineId": "",
        "error": str(error or ""),
        "detail": str(detail or ""),
    }


def _skipped(reason: str) -> dict[str, Any]:
    return _result("skipped", error=reason, detail=reason)


def _failed(error: str) -> dict[str, Any]:
    return _result("failed", error=error)


def _is_reparse(path: Path) -> bool:
    try:
        if utils.is_reparse_point(path):
            return True
    except FileNotFoundError:
        return False
    except Exception:
        return True
    try:
        if Path(path).is_symlink():
            return True
    except OSError:
        return True
    try:
        is_junction = getattr(Path(path), "is_junction", None)
        if callable(is_junction) and is_junction():
            return True
    except OSError:
        return True
    except Exception:
        pass
    return False


def _norm_text(value: Any) -> str:
    try:
        return os.path.normcase(os.path.normpath(os.path.abspath(os.fspath(value))))
    except Exception:
        return os.path.normcase(os.path.normpath(str(value or "")))


def _entry_exists(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except OSError:
        return False


def _safe_fragment(value: Any) -> str:
    # Mirrors agent_directory.repair_store._safe_fragment and the facade's
    # _SAFE_ID_FRAGMENT = re.compile(r"[^A-Za-z0-9_.-]+"); keep in sync so the
    # expected private workspace matches the native purge boundary.
    raw = str(value or "").strip()
    token = _SAFE_ID_FRAGMENT_RE.sub("-", raw).strip("._-")
    return token or "agent"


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


def _redact_public_text(text: str, redact_paths: tuple[str, ...] = ()) -> str:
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
    return text


def _clean_text(
    value: Any,
    limit: int = MAX_DETAIL_CHARS,
    redact_paths: tuple[str, ...] = (),
) -> str:
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    text = _CONTROL_RE.sub("", text)
    text = _redact_public_text(text, redact_paths)
    return text.strip()[:limit]


def _raw_updated_at(
    value: Any, redact_paths: tuple[str, ...] = ()
) -> str:
    if not isinstance(value, str):
        return ""
    text = _CONTROL_RE.sub("", value)
    text = _redact_public_text(text, redact_paths)
    return text[:MAX_DETAIL_CHARS]


def _non_empty_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        return bool(value)
    return bool(value)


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
        epoch = float(parsed.timestamp())
    except (OverflowError, OSError, ValueError):
        return None
    if not math.isfinite(epoch) or epoch <= 0:
        return None
    return epoch


def _config_revision(agent: dict[str, Any]) -> int | None:
    value = agent.get("configRevision")
    if type(value) is int:
        return value
    return None


def _safe_code(value: Any, default: str = "") -> str:
    if isinstance(value, str):
        text = value.strip()
        if text and _SAFE_CODE_RE.fullmatch(text):
            return text
    return default


# ---------------------------------------------------------------------------
# Protection and workspace inspection
# ---------------------------------------------------------------------------


def _agent_protection_categories(agent: dict[str, Any]) -> list[str]:
    """Protection categories mirroring native ``_agent_archive_protected``.

    In addition, the personal assistant Agent is always protected.
    """
    metadata = agent.get("metadata") if isinstance(agent.get("metadata"), dict) else {}
    categories: list[str] = []
    if bool(metadata.get("protected")):
        categories.append("protected")
    if bool(metadata.get("fixedRole")):
        categories.append("fixedRole")
    for key in _SYSTEM_ROLE_KEYS:
        if str(metadata.get(key) or "").strip():
            categories.append(key)
    research_org_role = str(metadata.get("researchOrgRole") or "").strip()
    if research_org_role in _PROTECTED_RESEARCH_ORG_ROLES:
        categories.append("researchOrgRole")
    if str(agent.get("roleKey") or "").strip().lower() == "personal_assistant":
        categories.append("personalAssistantRole")
    if _non_empty_value(metadata.get("personalAssistantProfile")):
        categories.append("personalAssistantProfile")
    return categories


def _normalized_declared_workspace(value: Any) -> tuple[bool, str]:
    """Return (syntax_valid, normalized_relative_path)."""
    if value is None:
        return True, ""
    if not isinstance(value, str):
        return False, ""
    text = value.strip()
    if not text:
        return True, ""
    text = text.replace("\\", "/")
    normalized = posixpath.normpath(text)
    if normalized == ".":
        normalized = ""
    return True, normalized


def _inspect_workspace(agents_root: Path, fragment: str) -> dict[str, Any]:
    workspace = agents_root / fragment
    result: dict[str, Any] = {
        "workspace": workspace,
        "present": False,
        "size": 0,
        "mtime": 0.0,
        "error": "",
    }
    if _is_reparse(agents_root):
        result["present"] = _entry_exists(workspace)
        result["error"] = "unsafe_tree"
        return result
    if _is_reparse(workspace):
        result["present"] = _entry_exists(workspace)
        result["error"] = "unsafe_tree"
        return result
    try:
        info = workspace.lstat()
    except FileNotFoundError:
        return result
    except OSError:
        result["error"] = "unsafe_tree"
        return result
    result["present"] = True
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        result["error"] = "unsafe_tree"
        return result
    try:
        utils.safe_tree(workspace)
    except Exception as exc:
        if isinstance(exc, ValueError) and "scan_budget_exceeded" in str(exc):
            result["error"] = "scan_budget_exceeded"
        else:
            result["error"] = "unsafe_tree"
        return result
    try:
        raw_size = utils.path_size_bytes(workspace)
        if type(raw_size) is not int or raw_size < 0:
            raise ValueError("unsafe_size")
        result["size"] = raw_size
    except Exception as exc:
        if isinstance(exc, ValueError) and "scan_budget_exceeded" in str(exc):
            result["error"] = "scan_budget_exceeded"
        else:
            result["error"] = "unsafe_tree"
        return result
    try:
        mtime = float(utils.last_write_seconds(workspace))
    except Exception:
        mtime = 0.0
    if math.isfinite(mtime) and mtime > 0:
        result["mtime"] = mtime
    return result


def _read_registry_payload(agents_root: Path) -> tuple[list[Any] | None, str]:
    """Read ``agents.json`` raw JSON without repairing or writing anything."""
    agents_json = agents_root / "agents.json"
    if _is_reparse(agents_json):
        return None, "agent_registry_unreadable"
    try:
        info = agents_json.lstat()
    except FileNotFoundError:
        return None, "agent_registry_missing"
    except OSError:
        return None, "agent_registry_unreadable"
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return None, "agent_registry_unreadable"
    try:
        raw = agents_json.read_bytes()
    except FileNotFoundError:
        return None, "agent_registry_missing"
    except OSError:
        return None, "agent_registry_unreadable"
    try:
        text = raw.decode("utf-8-sig")
    except (UnicodeDecodeError, UnicodeError):
        return None, "agent_registry_unreadable"
    try:
        payload = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None, "agent_registry_invalid"
    if not isinstance(payload, dict):
        return None, "agent_registry_invalid"
    agents = payload.get("agents")
    if not isinstance(agents, list):
        return None, "agent_registry_invalid"
    return agents, ""


# ---------------------------------------------------------------------------
# Retention and unmanaged workspaces
# ---------------------------------------------------------------------------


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
            item["detail"]["protectedBy"] = ["keep_newest"]
            states[item["id"]] = "keep"
        elif now - float(item["modifiedAt"]) < threshold:
            item["protected"] = True
            item["eligible"] = False
            item["reason"] = "too_recent"
            item["detail"]["protectedBy"] = ["too_recent"]
            states[item["id"]] = "recent"

    for item in items:
        state = states.get(item["id"])
        if state == "hard":
            continue
        if selected_ids is not None and item["id"] not in selected_ids:
            item["eligible"] = False
            item["protected"] = False
            item["reason"] = "not_selected"
            item["detail"]["protectedBy"] = []
            continue
        if state == "keep":
            item["protected"] = True
            item["eligible"] = False
            item["reason"] = "keep_newest"
            item["detail"]["protectedBy"] = ["keep_newest"]
        elif state == "recent":
            item["protected"] = True
            item["eligible"] = False
            item["reason"] = "too_recent"
            item["detail"]["protectedBy"] = ["too_recent"]
        else:
            item["protected"] = False
            item["eligible"] = True
            item["reason"] = "archived_agent_purge"
            item["detail"]["protectedBy"] = []


def _is_hidden_entry(name: str, info: os.stat_result) -> bool:
    if not name or name.startswith("."):
        return True
    try:
        attributes = int(getattr(info, "st_file_attributes", 0) or 0)
    except (TypeError, ValueError):
        attributes = 0
    return bool(attributes & 0x2)  # FILE_ATTRIBUTE_HIDDEN


def _scan_unmanaged_workspaces(
    roots: list[Path], known_fragments: set[str]
) -> tuple[int, int]:
    count = 0
    total_bytes = 0
    entries_seen = 0
    subdirs_seen = 0
    for agents_root in roots:
        try:
            iterator = os.scandir(agents_root)
        except OSError:
            continue
        with iterator:
            for entry in iterator:
                entries_seen += 1
                if entries_seen > MAX_SCAN_ENTRIES:
                    return count, total_bytes
                name = entry.name
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if _is_hidden_entry(name, info):
                    continue
                if stat.S_ISLNK(info.st_mode):
                    continue
                try:
                    attributes = int(getattr(info, "st_file_attributes", 0) or 0)
                except (TypeError, ValueError):
                    attributes = 0
                if attributes & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
                    continue
                entry_path = Path(entry.path)
                if _is_reparse(entry_path):
                    continue
                if not stat.S_ISDIR(info.st_mode):
                    continue
                if name in known_fragments:
                    continue
                if subdirs_seen >= MAX_UNMANAGED_SUBDIRS:
                    return count, total_bytes
                subdirs_seen += 1
                count += 1
                try:
                    utils.safe_tree(entry_path)
                    raw_size = utils.path_size_bytes(entry_path)
                except Exception:
                    continue
                if type(raw_size) is int and raw_size >= 0:
                    total_bytes += raw_size
    return count, total_bytes


# ---------------------------------------------------------------------------
# Scan
# ---------------------------------------------------------------------------


def _scan(
    root: Any,
    *,
    now: float,
    criteria: Any,
    context: dict[str, Any],
) -> dict[str, Any]:
    older_days, keep_newest, selected_ids = _criteria_values(criteria)

    data_raw = context.get("data")
    if data_raw is None or str(data_raw).strip() == "":
        return _failure("storage_unavailable")
    try:
        data_path = Path(data_raw)
    except Exception:
        return _failure("storage_unavailable")

    context_root_raw = context.get("root")
    root_raw = (
        context_root_raw
        if context_root_raw not in (None, "") and str(context_root_raw).strip()
        else root
    )
    try:
        root_path = (
            Path(root_raw)
            if root_raw not in (None, "") and str(root_raw).strip()
            else None
        )
    except Exception:
        root_path = None

    governed_workspace = data_path / "workspace"
    governed_root = governed_workspace / "agents"
    if (
        _is_reparse(data_path)
        or _is_reparse(governed_workspace)
        or _is_reparse(governed_root)
    ):
        return _failure("unsafe_storage_root")
    try:
        workspace_stat = governed_workspace.lstat()
    except FileNotFoundError:
        pass
    except OSError:
        return _failure("agent_registry_unreadable")
    else:
        if not stat.S_ISDIR(workspace_stat.st_mode):
            return _failure("unsafe_storage_root")

    governed_missing = False
    try:
        governed_stat = governed_root.lstat()
    except FileNotFoundError:
        governed_missing = True
    except OSError:
        return _failure("agent_registry_unreadable")
    else:
        if not stat.S_ISDIR(governed_stat.st_mode):
            return _failure("unsafe_storage_root")

    loaded_roots: list[dict[str, Any]] = []
    notes: list[str] = []

    if not governed_missing:
        governed_agents, governed_error = _read_registry_payload(governed_root)
        if governed_error:
            return _failure(governed_error)
        loaded_roots.append(
            {
                "agents_root": governed_root,
                "source_prefix": SOURCE_GOVERNED,
                "agents": governed_agents or [],
            }
        )

    if root_path is not None:
        legacy_workspace = root_path / "workspace"
        legacy_root = legacy_workspace / "agents"
        if _norm_text(legacy_root) != _norm_text(governed_root):
            skip_legacy = False
            if _is_reparse(legacy_workspace) or _is_reparse(legacy_root):
                skip_legacy = True
                notes.append("项目本地 legacy Agent 目录为链接或重解析点，已整根跳过")
            else:
                try:
                    legacy_stat = legacy_root.lstat()
                except FileNotFoundError:
                    skip_legacy = True
                except OSError:
                    skip_legacy = True
                    notes.append("项目本地 legacy Agent 目录不可读，已整根跳过")
                else:
                    if not stat.S_ISDIR(legacy_stat.st_mode):
                        skip_legacy = True
                        notes.append("项目本地 legacy Agent 目录不是常规目录，已整根跳过")
            if not skip_legacy:
                legacy_agents, legacy_error = _read_registry_payload(legacy_root)
                if legacy_error:
                    if legacy_error == "agent_registry_invalid":
                        notes.append("项目本地 legacy agents.json 格式非法，已整根跳过")
                    elif legacy_error != "agent_registry_missing":
                        notes.append("项目本地 legacy Agent 注册表不可读或为链接，已整根跳过")
                else:
                    loaded_roots.append(
                        {
                            "agents_root": legacy_root,
                            "source_prefix": SOURCE_LEGACY,
                            "agents": legacy_agents or [],
                        }
                    )

    summary = _empty_summary()
    items: list[dict[str, Any]] = []
    states: dict[str, str] = {}
    seen_ids: set[str] = set()
    known_fragments: set[str] = set()
    active_roots: list[Path] = []

    for root_entry in loaded_roots:
        agents_root: Path = root_entry["agents_root"]
        source_prefix: str = root_entry["source_prefix"]
        active_roots.append(agents_root)
        for raw_agent in root_entry["agents"]:
            if not isinstance(raw_agent, dict):
                summary["invalidRecords"] += 1
                continue
            raw_agent_id = raw_agent.get("agentId")
            if not isinstance(raw_agent_id, str):
                summary["invalidRecords"] += 1
                continue
            agent_id = raw_agent_id.strip()
            if not agent_id or _AGENT_ID_RE.fullmatch(agent_id) is None:
                summary["invalidRecords"] += 1
                continue
            fragment = _safe_fragment(agent_id)
            known_fragments.add(fragment)
            if agent_id in seen_ids:
                continue
            seen_ids.add(agent_id)
            summary["totalAgents"] += 1

            status_text = str(raw_agent.get("status") or "active").strip().lower()
            is_archived = status_text == "archived"
            workspace_info = _inspect_workspace(agents_root, fragment)
            workspace_error = str(workspace_info["error"] or "")
            workspace_present = bool(workspace_info["present"])
            workspace_bytes = (
                int(workspace_info["size"]) if workspace_error == "" else 0
            )

            if not is_archived:
                summary["activeAgents"] += 1
                if workspace_error == "" and workspace_present:
                    summary["totalWorkspaceBytes"] += workspace_bytes
                continue

            summary["archivedAgents"] += 1
            if workspace_present:
                summary["archivedWithWorkspace"] += 1
            summary["archivedWorkspaceBytes"] += workspace_bytes
            if workspace_error == "" and workspace_present:
                summary["totalWorkspaceBytes"] += workspace_bytes

            metadata = (
                raw_agent.get("metadata")
                if isinstance(raw_agent.get("metadata"), dict)
                else {}
            )
            identity_categories = _agent_protection_categories(raw_agent)
            extra_categories: list[str] = []

            valid_workspace_path, declared_workspace = (
                _normalized_declared_workspace(raw_agent.get("workspacePath"))
            )
            expected_relative = f"workspace/agents/{fragment}"
            if not valid_workspace_path or declared_workspace not in (
                "",
                expected_relative,
            ):
                extra_categories.append("workspace_path_invalid")
            if workspace_error:
                extra_categories.append(workspace_error)

            modified = 0.0
            for candidate in (
                metadata.get("archivedAt"),
                metadata.get("retiredAt"),
                raw_agent.get("updatedAt"),
                raw_agent.get("createdAt"),
            ):
                epoch = _parse_iso_epoch(candidate)
                if epoch is not None and epoch > modified:
                    modified = epoch
            if workspace_error == "" and workspace_present:
                raw_ws_mtime = workspace_info.get("mtime")
                if (
                    isinstance(raw_ws_mtime, (int, float))
                    and not isinstance(raw_ws_mtime, bool)
                ):
                    try:
                        ws_mtime = float(raw_ws_mtime)
                    except (TypeError, ValueError, OverflowError):
                        ws_mtime = 0.0
                    if math.isfinite(ws_mtime) and ws_mtime > 0 and ws_mtime > modified:
                        modified = ws_mtime
            if modified <= 0:
                extra_categories.append("modified_time_unknown")

            hard_reason = ""
            if identity_categories:
                hard_reason = "protected_agent"
            elif "workspace_path_invalid" in extra_categories:
                hard_reason = "workspace_path_invalid"
            elif "unsafe_tree" in extra_categories:
                hard_reason = "unsafe_tree"
            elif "scan_budget_exceeded" in extra_categories:
                hard_reason = "scan_budget_exceeded"
            elif "modified_time_unknown" in extra_categories:
                hard_reason = "modified_time_unknown"

            protected_by: list[str] = []
            for category in [*identity_categories, *extra_categories]:
                if category not in protected_by:
                    protected_by.append(category)
            if hard_reason:
                summary["protectedArchivedAgents"] += 1
            else:
                protected_by = []

            workspace_path = workspace_info["workspace"]
            redact_paths = (str(agents_root), str(workspace_path))
            display_name = _clean_text(
                raw_agent.get("displayName"), MAX_DETAIL_CHARS, redact_paths
            )
            role_key = _clean_text(
                raw_agent.get("roleKey"), MAX_DETAIL_CHARS, redact_paths
            )
            updated_at = _raw_updated_at(raw_agent.get("updatedAt"), redact_paths)
            revision = _config_revision(raw_agent)
            item_id = f"archived-agent:{agent_id}"
            if _ITEM_ID_RE.fullmatch(item_id) is None:
                continue
            detail = {
                "agentId": agent_id,
                "displayName": display_name,
                "roleKey": role_key,
                "configRevision": revision,
                "updatedAt": updated_at,
                "workspacePresent": bool(workspace_present),
                "workspaceBytes": int(workspace_bytes),
                "protectedBy": protected_by,
            }
            target = {
                "agent_id": agent_id,
                "expected_config_revision": revision,
                "workspace_path": str(workspace_path),
                "workspace_root": str(agents_root),
            }
            item = {
                "id": item_id,
                "name": agent_id,
                "source": f"{source_prefix}/{agent_id}",
                "sizeBytes": int(workspace_bytes),
                "modifiedAt": (
                    float(modified)
                    if math.isfinite(modified) and modified > 0
                    else 0.0
                ),
                "eligible": False,
                "protected": bool(hard_reason),
                "reason": hard_reason,
                "detail": detail,
                "target": target,
            }
            items.append(item)
            states[item["id"]] = "hard" if hard_reason else "candidate"

    unmanaged_count, unmanaged_bytes = _scan_unmanaged_workspaces(
        active_roots, known_fragments
    )
    summary["unmanagedWorkspaceCount"] = int(unmanaged_count)
    summary["unmanagedWorkspaceBytes"] = int(unmanaged_bytes)

    _apply_retention(
        items,
        states,
        now=now,
        older_days=older_days,
        keep_newest=keep_newest,
        selected_ids=selected_ids,
    )
    items.sort(key=lambda item: (-float(item["modifiedAt"]), item["id"]))

    policy = POLICY_BASE
    if notes:
        policy = f"{POLICY_BASE}（{'；'.join(notes)}）"
    return _success(items, policy, summary)


def scan(
    root: Path,
    category: str,
    *,
    now: float,
    criteria: dict,
    context: dict,
) -> dict[str, Any]:
    """Scan archived Agents and return filterable cleanup items."""
    if category not in CATEGORIES:
        return _failure("unknown_category")
    context_dict = context if isinstance(context, dict) else {}
    try:
        now_value = float(now)
    except (TypeError, ValueError):
        now_value = time.time()
    try:
        return _scan(root, now=now_value, criteria=criteria, context=context_dict)
    except Exception:
        return _failure("scan_failed")


# ---------------------------------------------------------------------------
# Execute
# ---------------------------------------------------------------------------


def _item_size(item: dict[str, Any]) -> int:
    value = item.get("sizeBytes")
    if type(value) is int and value >= 0:
        return value
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value >= 0
    ):
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return 0
    return 0


def _native_error_code(value: Any) -> str:
    return _safe_code(value, "native_operation_failed")


def execute_item(
    root: Path,
    category: str,
    item: dict,
    *,
    now: float,
    context: dict,
) -> dict[str, Any]:
    """Revalidate one archived-Agent item and hand it to native purge."""
    del root, now
    if category not in CATEGORIES:
        return _failed("unknown_category")
    context_dict = context if isinstance(context, dict) else {}
    if not isinstance(item, dict):
        return _skipped("invalid_item")
    if bool(item.get("protected")):
        return _skipped(_safe_code(item.get("reason"), "protected"))
    if item.get("eligible") is not True:
        return _skipped(
            _safe_code(item.get("reason"), "not_eligible_anymore")
        )
    target = item.get("target")
    if not isinstance(target, dict):
        return _skipped("invalid_target")
    agent_id = target.get("agent_id")
    if not isinstance(agent_id, str) or _AGENT_ID_RE.fullmatch(agent_id) is None:
        return _skipped("invalid_target")
    expected_revision = target.get("expected_config_revision")
    if expected_revision is not None and type(expected_revision) is not int:
        return _skipped("invalid_target")
    item_id = item.get("id")
    if item_id not in (None, "") and item_id != f"archived-agent:{agent_id}":
        return _skipped("invalid_target")

    project_ops = context_dict.get("project_ops")
    if not isinstance(project_ops, dict):
        return _failed("native_project_operation_unavailable")
    purge_archived_agent = project_ops.get("purge_archived_agent")
    if not callable(purge_archived_agent):
        return _failed("native_project_operation_unavailable")

    try:
        native_result = purge_archived_agent(agent_id, expected_revision)
    except Exception:
        return _failed("native_operation_failed")
    if (
        not isinstance(native_result, dict)
        or type(native_result.get("ok")) is not bool
    ):
        return _failed("native_operation_result_invalid")
    if native_result.get("ok") is False:
        return _failed(_native_error_code(native_result.get("error")))
    status_value = native_result.get("status")
    status_text = status_value.strip() if isinstance(status_value, str) else ""
    if status_text == "purged":
        return _result("deleted", released_bytes=_item_size(item))
    if status_text in _SKIPPED_NATIVE_STATUSES:
        reason_code = _safe_code(native_result.get("reason"))
        error_code = reason_code or status_text or "native_operation_refused"
        return _result("skipped", error=error_code, detail=error_code)
    return _failed("native_operation_result_invalid")
