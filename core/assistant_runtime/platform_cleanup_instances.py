"""Platform cleanup provider: proven dead instance storage.

Only instance storage directories with a complete death proof may become
eligible: a regular, readable ``state.json`` whose ``projectRoot`` no longer
exists, whose project hash matches the instance directory name, with no
registry reference, no alive/unknown process evidence, no links, and no
current-project protection.  Age alone never proves an instance dead.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
import time
from pathlib import Path
from typing import Any

import vibelution_storage
from core.runtime_manager import instances_registry
from core.runtime_manager import process_identity

CATEGORY = "dead_instance_storage"
STATE_RELATIVE = Path("runtime") / "runtime-manager" / "state.json"
DAEMON_PID_RELATIVE = Path("runtime") / "runtime-manager" / "daemon.pid"
DAEMON_IDENTITY_RELATIVE = Path("runtime") / "runtime-manager" / "daemon.identity.json"
STATE_MAX_BYTES = 1024 * 1024
PID_FILE_MAX_BYTES = 1024 * 1024
IDENTITY_MAX_BYTES = 1024 * 1024
PID_FIELDS = frozenset(
    {"managerPid", "pid", "ownerPid", "backendPid", "controlPid", "spawnPid"}
)

POLICY = (
    "只清理项目根已不存在、无注册表引用、无存活或未知进程、且目录类型安全的已确证死亡实例存储；"
    "不采用按龄猜测，当前实例、活项目、证据不足的目录与链接目录一律保留。"
)

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_PROJECT_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
_INSTANCE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$")
_PID_RE = re.compile(r"^[0-9]+$")
_SAFE_ERROR_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class _RegistryUnreadable(Exception):
    """Instances registry exists but cannot be parsed safely."""


def _utils():
    from . import platform_cleanup_utils as utils

    return utils


def _failure(error: str, *, policy: str = POLICY) -> dict[str, Any]:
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


def _normalize_path_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        expanded = os.path.expanduser(text)
        if not expanded:
            return ""
        return os.path.normcase(os.path.normpath(os.path.abspath(expanded)))
    except Exception:
        return os.path.normcase(os.path.normpath(text))


def _same_path(first: Any, second: Any) -> bool:
    first_text = _normalize_path_text(first)
    second_text = _normalize_path_text(second)
    return bool(first_text) and first_text == second_text


def _fold(value: Any) -> str:
    text = str(value or "").replace("\\", "/")
    if os.name == "nt":
        text = text.lower()
    return text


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


def _load_registry_entries() -> list[tuple[str, dict[str, Any]]]:
    """Read instances.json without silently swallowing parse failures."""
    try:
        registry_path = Path(instances_registry.instances_registry_path())
    except Exception as error:
        raise _RegistryUnreadable() from error
    try:
        raw = registry_path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as error:
        raise _RegistryUnreadable() from error
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, ValueError, TypeError, RecursionError) as error:
        raise _RegistryUnreadable() from error
    if not isinstance(payload, dict):
        raise _RegistryUnreadable()
    instances = payload.get("instances", {})
    if not isinstance(instances, dict):
        raise _RegistryUnreadable()
    entries: list[tuple[str, dict[str, Any]]] = []
    for key, value in instances.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            raise _RegistryUnreadable()
        entries.append((key, value))
    return entries


def _walk_strings(value: Any, depth: int = 0):
    if depth > 12:
        raise ValueError("registry_nesting")
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, nested in value.items():
            if isinstance(key, str):
                yield key
            yield from _walk_strings(nested, depth + 1)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            yield from _walk_strings(nested, depth + 1)


def _registry_references(
    entries: list[tuple[str, dict[str, Any]]],
    *,
    instance_id: str,
    instance_dir: Path | str,
    project_root: str,
) -> bool:
    """Conservatively match registry keys and every string field."""
    needle_dir = _fold(_normalize_path_text(instance_dir))
    needle_root = _fold(_normalize_path_text(project_root))
    raw_root_fold = _fold(str(project_root or "").strip())
    needles: list[str] = []
    for needle in (needle_dir, needle_root, raw_root_fold):
        if needle and needle not in needles:
            needles.append(needle)
    instance_fold = _fold(str(instance_id or "").strip())

    for key, entry in entries:
        if not isinstance(key, str) or not isinstance(entry, dict):
            raise TypeError("registry_entry_invalid")
        key_text = key.strip()
        key_fold = _fold(key_text)
        if instance_fold and key_fold == instance_fold:
            return True
        for needle in needles:
            if needle and needle in key_fold:
                return True
        if key_text and _fold(_normalize_path_text(key_text)) in {
            needle_dir,
            needle_root,
        }:
            return True
        for field in ("instanceId", "instance_id"):
            value = entry.get(field)
            if isinstance(value, str) and _fold(value.strip()) == instance_fold:
                return True
        root_value = entry.get("projectRoot")
        if isinstance(root_value, str):
            normalized = _fold(_normalize_path_text(root_value.strip()))
            if normalized and normalized in {needle_dir, needle_root}:
                return True
        for text in _walk_strings(entry):
            folded = _fold(text)
            if not folded:
                continue
            for needle in needles:
                if needle and needle in folded:
                    return True
            stripped = text.strip()
            if stripped and _fold(_normalize_path_text(stripped)) in {
                needle_dir,
                needle_root,
            }:
                return True
    return False


def _collect_pids(payload: Any, *, depth: int = 0) -> list[int]:
    found: list[int] = []
    if depth > 12:
        return found
    if isinstance(payload, dict):
        for key, value in payload.items():
            if (
                key in PID_FIELDS
                and isinstance(value, int)
                and not isinstance(value, bool)
                and value > 0
            ):
                found.append(int(value))
            elif isinstance(value, (dict, list, tuple)):
                found.extend(_collect_pids(value, depth=depth + 1))
    elif isinstance(payload, (list, tuple)):
        for value in payload:
            if isinstance(value, (dict, list, tuple)):
                found.extend(_collect_pids(value, depth=depth + 1))
    return found


def _dedupe_ints(values: list[int]) -> list[int]:
    seen: set[int] = set()
    result: list[int] = []
    for value in values:
        if value > 0 and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def _proven_dead_state(
    instance_dir: Path,
    *,
    instance_id: str,
    utils,
    protected_roots: set[str] | None = None,
) -> dict[str, Any]:
    """Validate state.json and prove its project root is gone and ours."""
    state_path = instance_dir / STATE_RELATIVE
    result: dict[str, Any] = {
        "ok": False,
        "reason": "state_unproven",
        "state": {},
        "state_path": state_path,
        "state_mtime": 0.0,
        "raw_project_root": "",
        "normalized_project_root": "",
        "pids": [],
    }
    for component in (
        instance_dir / "runtime",
        instance_dir / "runtime" / "runtime-manager",
        state_path,
    ):
        if _is_reparse(component, utils):
            return result
    try:
        state_stat = state_path.lstat()
    except FileNotFoundError:
        return result
    except OSError:
        return result
    if (
        not stat.S_ISREG(state_stat.st_mode)
        or state_stat.st_size < 0
        or state_stat.st_size > STATE_MAX_BYTES
    ):
        return result
    try:
        raw = state_path.read_bytes()
    except OSError:
        return result
    if len(raw) > STATE_MAX_BYTES:
        return result
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError, RecursionError):
        return result
    if not isinstance(payload, dict):
        return result
    project_root_raw = payload.get("projectRoot")
    if not isinstance(project_root_raw, str):
        return result
    project_root = project_root_raw.strip()
    if not project_root:
        return result
    result["state"] = payload
    result["state_mtime"] = (
        float(state_stat.st_mtime)
        if math.isfinite(float(state_stat.st_mtime or 0))
        else 0.0
    )
    result["raw_project_root"] = project_root
    result["pids"] = _collect_pids(payload)

    if _CONTROL_RE.search(project_root):
        result["reason"] = "project_root_invalid"
        return result
    try:
        expanded = Path(project_root).expanduser()
        if not expanded.is_absolute():
            result["reason"] = "project_root_invalid"
            return result
        expanded_text = str(expanded)
    except (OSError, RuntimeError, ValueError):
        result["reason"] = "project_root_invalid"
        return result
    if _CONTROL_RE.search(expanded_text):
        result["reason"] = "project_root_invalid"
        return result
    normalized = _normalize_path_text(expanded_text)
    if not normalized:
        result["reason"] = "project_root_invalid"
        return result
    result["normalized_project_root"] = normalized

    try:
        os.lstat(expanded_text)
        result["reason"] = "project_root_exists"
        return result
    except FileNotFoundError:
        pass
    except OSError:
        result["reason"] = "project_root_exists"
        return result

    if protected_roots and normalized in protected_roots:
        result["reason"] = "current_instance"
        return result

    try:
        expected_instance_id = vibelution_storage.instance_id_for_project(
            expanded_text
        )
    except Exception:
        result["reason"] = "project_root_invalid"
        return result
    if (
        not isinstance(expected_instance_id, str)
        or expected_instance_id.lower() != str(instance_id or "").lower()
    ):
        result["reason"] = "instance_id_mismatch"
        return result

    result["ok"] = True
    result["reason"] = ""
    return result


def _read_daemon_pid(instance_dir: Path, utils) -> tuple[str, list[int]]:
    pid_path = instance_dir / DAEMON_PID_RELATIVE
    try:
        pid_stat = pid_path.lstat()
    except FileNotFoundError:
        return "", []
    except OSError:
        return "process_alive_or_unknown", []
    if (
        _is_reparse(pid_path, utils)
        or not stat.S_ISREG(pid_stat.st_mode)
        or pid_stat.st_size < 0
        or pid_stat.st_size > PID_FILE_MAX_BYTES
    ):
        return "process_alive_or_unknown", []
    try:
        raw = pid_path.read_bytes()
    except OSError:
        return "process_alive_or_unknown", []
    if len(raw) > PID_FILE_MAX_BYTES:
        return "process_alive_or_unknown", []
    try:
        text = raw.decode("utf-8-sig").strip()
    except UnicodeDecodeError:
        return "process_alive_or_unknown", []
    if not text or _PID_RE.fullmatch(text) is None:
        return "process_alive_or_unknown", []
    try:
        pid = int(text)
    except ValueError:
        return "process_alive_or_unknown", []
    if pid <= 0:
        return "process_alive_or_unknown", []
    return "", [pid]


def _check_daemon_identity(instance_dir: Path, utils) -> tuple[str, list[int]]:
    identity_path = instance_dir / DAEMON_IDENTITY_RELATIVE
    try:
        identity_stat = identity_path.lstat()
    except FileNotFoundError:
        return "", []
    except OSError:
        return "process_alive_or_unknown", []
    if (
        _is_reparse(identity_path, utils)
        or not stat.S_ISREG(identity_stat.st_mode)
        or identity_stat.st_size < 0
        or identity_stat.st_size > IDENTITY_MAX_BYTES
    ):
        return "process_alive_or_unknown", []
    try:
        raw = identity_path.read_bytes()
    except OSError:
        return "process_alive_or_unknown", []
    if len(raw) > IDENTITY_MAX_BYTES:
        return "process_alive_or_unknown", []
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError, RecursionError):
        return "process_alive_or_unknown", []
    if not isinstance(payload, dict):
        return "process_alive_or_unknown", []
    try:
        verdict = process_identity.inspect_process_identity(payload)
    except Exception:
        return "process_alive_or_unknown", []
    status = ""
    if isinstance(verdict, dict):
        status = str(verdict.get("status") or "unknown")
    if status in {"match", "unknown"} or status not in {"dead", "mismatch"}:
        return "process_alive_or_unknown", []
    pids: list[int] = []
    pid_value = payload.get("pid")
    if (
        isinstance(pid_value, int)
        and not isinstance(pid_value, bool)
        and pid_value > 0
    ):
        pids.append(int(pid_value))
    return "", pids


def _process_gate(
    instance_dir: Path,
    state: dict[str, Any],
    *,
    psutil,
    utils,
    extra_pids: list[int] | None = None,
) -> str:
    collected: list[int] = []
    if isinstance(state, dict):
        collected.extend(_collect_pids(state))
    if extra_pids:
        collected.extend(int(pid) for pid in extra_pids if isinstance(pid, int))
    pid_reason, daemon_pids = _read_daemon_pid(instance_dir, utils)
    if pid_reason:
        return pid_reason
    collected.extend(daemon_pids)
    identity_reason, identity_pids = _check_daemon_identity(instance_dir, utils)
    if identity_reason:
        return identity_reason
    collected.extend(identity_pids)
    for pid in _dedupe_ints(collected):
        try:
            if bool(psutil.pid_exists(pid)):
                return "process_alive"
        except Exception:
            return "process_alive_or_unknown"
    return ""


def _protected_root_paths(root_path: Path | None, context: dict) -> set[str]:
    candidates: list[Any] = ([root_path] if root_path is not None else []) + [
        context.get("root")
    ]
    paths = context.get("paths")
    if paths is not None:
        candidates.extend(
            [
                getattr(paths, "project_root", None),
                getattr(paths, "instance_home", None),
            ]
        )
    protected: set[str] = set()
    for candidate in candidates:
        if candidate in (None, ""):
            continue
        normalized = _normalize_path_text(candidate)
        if normalized:
            protected.add(normalized)
    return protected


def _current_instance_protected(
    *,
    root_path: Path | None,
    context: dict,
    project_id: str,
    instance_id: str,
    instance_dir: Path,
) -> bool:
    current_project_id = str(context.get("project_id") or "").strip()
    current_instance_id = str(context.get("current_instance_id") or "").strip()
    if (
        current_instance_id
        and instance_id == current_instance_id
        and (not current_project_id or project_id == current_project_id)
    ):
        return True
    paths = context.get("paths")
    if paths is not None:
        instance_home = getattr(paths, "instance_home", None)
        if instance_home is not None and _same_path(instance_dir, instance_home):
            return True
        paths_project_id = str(getattr(paths, "project_id", "") or "")
        paths_instance_id = str(getattr(paths, "instance_id", "") or "")
        if (
            paths_project_id
            and paths_instance_id
            and project_id == paths_project_id
            and instance_id == paths_instance_id
        ):
            return True
    root_instance_id = ""
    if root_path is not None:
        try:
            root_instance_id = vibelution_storage.instance_id_for_project(
                str(root_path)
            )
        except Exception:
            root_instance_id = ""
    if root_instance_id and instance_id.lower() == str(root_instance_id).lower():
        return True
    return False


def _tree_metrics(
    instance_dir: Path, utils, dir_stat: os.stat_result
) -> tuple[bool, bool, int, float]:
    tree_ok = True
    try:
        utils.safe_tree(instance_dir)
    except Exception:
        tree_ok = False
    try:
        dir_mtime = float(dir_stat.st_mtime or 0.0)
    except (TypeError, ValueError):
        dir_mtime = 0.0
    if not tree_ok:
        modified = dir_mtime if math.isfinite(dir_mtime) and dir_mtime > 0 else 0.0
        return False, False, 0, modified
    modified = 0.0
    try:
        newest = float(utils.last_write_seconds(instance_dir))
        if math.isfinite(newest) and newest > 0:
            modified = newest
    except Exception:
        pass
    if modified <= 0 and math.isfinite(dir_mtime) and dir_mtime > 0:
        modified = dir_mtime
    size_ok = True
    size_bytes = 0
    try:
        raw_size = utils.path_size_bytes(instance_dir)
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
    return True, size_ok, size_bytes, modified


def _make_item(
    *,
    project_id: str,
    instance_id: str,
    instance_dir: Path,
    source_state_path: Path,
    size_bytes: int,
    modified_at: float,
    reason: str,
    project_root: str,
) -> dict[str, Any]:
    detail = {
        "projectId": project_id,
        "instanceId": instance_id,
    }
    target = {
        "instance_dir": str(instance_dir),
        "project_root": project_root,
        "state_path": str(source_state_path),
    }
    return {
        "id": f"instance:{project_id}:{instance_id}",
        "name": f"{project_id}/{instance_id}",
        "source": f"projects/{project_id}/instances/{instance_id}",
        "sizeBytes": int(size_bytes),
        "modifiedAt": float(modified_at) if math.isfinite(modified_at) else 0.0,
        "eligible": False,
        "protected": bool(reason),
        "reason": reason,
        "detail": detail,
        "target": target,
    }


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
            item["reason"] = "proven_dead_instance"


def _classify_instance(
    *,
    instance_dir: Path,
    project_id: str,
    instance_id: str,
    instance_stat: os.stat_result,
    root_path: Path | None,
    context: dict,
    registry_entries: list[tuple[str, dict[str, Any]]],
    protected_roots: set[str],
    psutil,
    utils,
) -> tuple[dict[str, Any], str]:
    state_path = instance_dir / STATE_RELATIVE
    is_current = _current_instance_protected(
        root_path=root_path,
        context=context,
        project_id=project_id,
        instance_id=instance_id,
        instance_dir=instance_dir,
    )
    try:
        dir_mtime = float(instance_stat.st_mtime or 0.0)
    except (TypeError, ValueError):
        dir_mtime = 0.0
    modified = dir_mtime if math.isfinite(dir_mtime) and dir_mtime > 0 else 0.0
    size_bytes = 0
    project_root_normalized = ""
    reason = ""

    if is_current:
        reason = "current_instance"
    else:
        # Cheap proof gates run before the full-tree metrics. Most persisted
        # instance directories are protected (live project root, missing
        # state, registry reference, alive process); walking every protected
        # tree three times made a 751-instance scan take ~94s and pushed the
        # personal-assistant tool past its timeout.
        proof = _proven_dead_state(
            instance_dir,
            instance_id=instance_id,
            utils=utils,
            protected_roots=protected_roots,
        )
        if proof.get("normalized_project_root"):
            project_root_normalized = str(proof["normalized_project_root"])
        state_mtime = float(proof.get("state_mtime") or 0.0)
        if math.isfinite(state_mtime) and state_mtime > modified:
            modified = state_mtime
        if not proof.get("ok"):
            reason = str(proof.get("reason") or "state_unproven")
        else:
            try:
                referenced = _registry_references(
                    registry_entries,
                    instance_id=instance_id,
                    instance_dir=instance_dir,
                    project_root=str(proof.get("raw_project_root") or ""),
                )
            except Exception:
                raise _RegistryUnreadable()
            if referenced:
                reason = "registry_referenced"
            else:
                reason = _process_gate(
                    instance_dir,
                    proof.get("state") or {},
                    psutil=psutil,
                    utils=utils,
                    extra_pids=list(proof.get("pids") or []),
                )
                if not reason:
                    tree_ok, size_ok, size_bytes, tree_modified = _tree_metrics(
                        instance_dir, utils, instance_stat
                    )
                    if math.isfinite(tree_modified) and tree_modified > modified:
                        modified = tree_modified
                    if not tree_ok:
                        reason = "unsafe_tree"
                    elif not size_ok:
                        reason = "scan_budget_exceeded"

    item = _make_item(
        project_id=project_id,
        instance_id=instance_id,
        instance_dir=instance_dir,
        source_state_path=state_path,
        size_bytes=size_bytes,
        modified_at=modified,
        reason=reason,
        project_root=project_root_normalized,
    )
    return item, ("hard" if reason else "candidate")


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

    paths = context.get("paths")
    raw_home = context.get("projects_home")
    if (raw_home is None or str(raw_home).strip() == "") and paths is not None:
        raw_home = getattr(paths, "projects_home", None)
    if raw_home is None or str(raw_home).strip() == "":
        return _failure("storage_unavailable")
    try:
        projects_home = Path(raw_home)
        context_root_raw = context.get("root")
        root_raw = (
            context_root_raw
            if context_root_raw not in (None, "")
            and str(context_root_raw).strip()
            else root
        )
        root_path = (
            Path(root_raw)
            if root_raw is not None and str(root_raw).strip()
            else None
        )
    except Exception:
        return _failure("storage_unavailable")

    try:
        utils = _utils()
    except Exception:
        return _failure("cleanup_utils_unavailable")

    try:
        home_stat = projects_home.lstat()
    except FileNotFoundError:
        return {"ok": True, "error": "", "items": [], "policy": POLICY}
    except OSError:
        return _failure("projects_home_unreadable")
    if not stat.S_ISDIR(home_stat.st_mode) or _is_reparse(projects_home, utils):
        return _failure("projects_home_unreadable")

    try:
        registry_entries = _load_registry_entries()
    except _RegistryUnreadable:
        return _failure("instances_registry_unreadable")
    except Exception:
        return _failure("instances_registry_unreadable")

    try:
        import psutil
    except ImportError:
        return _failure("process_check_unavailable")
    if not hasattr(psutil, "pid_exists"):
        return _failure("process_check_unavailable")

    protected_roots = _protected_root_paths(root_path, context)
    items: list[dict[str, Any]] = []
    states: dict[str, str] = {}

    try:
        with os.scandir(projects_home) as project_iterator:
            project_entries = sorted(project_iterator, key=lambda entry: entry.name)
    except OSError:
        return _failure("projects_home_unreadable")

    for project_entry in project_entries:
        project_id = project_entry.name
        if _PROJECT_TOKEN_RE.fullmatch(project_id) is None:
            continue
        project_dir = projects_home / project_id
        try:
            project_stat = project_entry.stat(follow_symlinks=False)
        except OSError:
            return _failure("projects_home_unreadable")
        if _is_reparse(project_dir, utils) or not stat.S_ISDIR(project_stat.st_mode):
            continue
        instances_root = project_dir / "instances"
        try:
            instances_stat = instances_root.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return _failure("projects_home_unreadable")
        if _is_reparse(instances_root, utils) or not stat.S_ISDIR(
            instances_stat.st_mode
        ):
            continue
        try:
            with os.scandir(instances_root) as instance_iterator:
                instance_entries = sorted(
                    instance_iterator, key=lambda entry: entry.name
                )
        except OSError:
            return _failure("projects_home_unreadable")
        for instance_entry in instance_entries:
            instance_id = instance_entry.name
            if _INSTANCE_TOKEN_RE.fullmatch(instance_id) is None:
                continue
            instance_dir = instances_root / instance_id
            try:
                entry_stat = instance_entry.stat(follow_symlinks=False)
            except OSError:
                return _failure("projects_home_unreadable")
            is_link = _is_reparse(instance_dir, utils) or stat.S_ISLNK(
                entry_stat.st_mode
            )
            is_dir = stat.S_ISDIR(entry_stat.st_mode) and not is_link
            if not is_dir and not is_link:
                continue
            state_path = instance_dir / STATE_RELATIVE
            if is_link:
                is_current = _current_instance_protected(
                    root_path=root_path,
                    context=context,
                    project_id=project_id,
                    instance_id=instance_id,
                    instance_dir=instance_dir,
                )
                reason = "current_instance" if is_current else "unsafe_tree"
                modified = (
                    float(entry_stat.st_mtime)
                    if math.isfinite(float(entry_stat.st_mtime or 0))
                    else 0.0
                )
                item = _make_item(
                    project_id=project_id,
                    instance_id=instance_id,
                    instance_dir=instance_dir,
                    source_state_path=state_path,
                    size_bytes=0,
                    modified_at=modified,
                    reason=reason,
                    project_root="",
                )
                items.append(item)
                states[item["id"]] = "hard"
                continue
            try:
                item, state = _classify_instance(
                    instance_dir=instance_dir,
                    project_id=project_id,
                    instance_id=instance_id,
                    instance_stat=entry_stat,
                    root_path=root_path,
                    context=context,
                    registry_entries=registry_entries,
                    protected_roots=protected_roots,
                    psutil=psutil,
                    utils=utils,
                )
            except _RegistryUnreadable:
                return _failure("instances_registry_unreadable")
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
    return {"ok": True, "error": "", "items": items, "policy": POLICY}


def _sanitized_error(error: Exception) -> str:
    text = str(error or "").strip()
    if isinstance(error, ValueError) and _SAFE_ERROR_RE.fullmatch(text):
        return text
    name = type(error).__name__
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name or ""):
        return name
    return "delete_failed"


def _allowed_projects_home(context: dict) -> Path | None:
    raw_home = context.get("projects_home")
    if raw_home is None or str(raw_home).strip() == "":
        paths = context.get("paths")
        if paths is not None:
            raw_home = getattr(paths, "projects_home", None)
    if raw_home is None or str(raw_home).strip() == "":
        return None
    try:
        return Path(raw_home)
    except Exception:
        return None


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
    instance_raw = target.get("instance_dir")
    target_root = target.get("project_root")
    if (
        not isinstance(instance_raw, str)
        or not instance_raw
        or not isinstance(target_root, str)
        or not target_root
    ):
        return _skipped("invalid_target")
    projects_home = _allowed_projects_home(context)
    if projects_home is None:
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
        root_path = (
            Path(root_raw)
            if root_raw is not None and str(root_raw).strip()
            else None
        )
        instance_dir = Path(instance_raw)
        projects_home_path = Path(projects_home)
    except Exception:
        return _skipped("invalid_target")

    if instance_dir.parent.name != "instances":
        return _skipped("invalid_target")
    project_id = instance_dir.parent.parent.name
    instance_id = instance_dir.name
    if (
        _PROJECT_TOKEN_RE.fullmatch(project_id) is None
        or _INSTANCE_TOKEN_RE.fullmatch(instance_id) is None
    ):
        return _skipped("invalid_target")
    if not _same_path(instance_dir.parent.parent.parent, projects_home_path):
        return _skipped("invalid_target")
    expected_id = f"instance:{project_id}:{instance_id}"
    if item.get("id") not in (None, "") and item.get("id") != expected_id:
        return _skipped("invalid_target")

    if (
        _is_reparse(instance_dir, utils)
        or _is_reparse(instance_dir.parent, utils)
        or _is_reparse(instance_dir.parent.parent, utils)
        or _is_reparse(projects_home_path, utils)
    ):
        return _skipped("unsafe_tree")
    try:
        instance_stat = instance_dir.lstat()
    except FileNotFoundError:
        return _skipped("already_missing")
    except OSError:
        return _skipped("not_eligible_anymore")
    if stat.S_ISLNK(instance_stat.st_mode) or _is_reparse(instance_dir, utils):
        return _skipped("unsafe_tree")
    if not stat.S_ISDIR(instance_stat.st_mode):
        return _skipped("not_eligible_anymore")
    try:
        resolved_instance = instance_dir.resolve(strict=True)
        resolved_instances = instance_dir.parent.resolve(strict=True)
        resolved_project = instance_dir.parent.parent.resolve(strict=True)
        resolved_home = projects_home_path.resolve(strict=True)
    except (OSError, RuntimeError):
        return _skipped("not_eligible_anymore")
    if (
        os.path.normcase(str(resolved_instance.parent))
        != os.path.normcase(str(resolved_instances))
        or os.path.normcase(str(resolved_instances.parent))
        != os.path.normcase(str(resolved_project))
        or os.path.normcase(str(resolved_project.parent))
        != os.path.normcase(str(resolved_home))
    ):
        return _skipped("not_eligible_anymore")

    try:
        utils.safe_tree(instance_dir)
    except Exception:
        return _skipped("unsafe_tree")

    if _current_instance_protected(
        root_path=root_path,
        context=context,
        project_id=project_id,
        instance_id=instance_id,
        instance_dir=instance_dir,
    ):
        return _skipped("current_instance")

    protected_roots = _protected_root_paths(root_path, context)
    proof = _proven_dead_state(
        instance_dir,
        instance_id=instance_id,
        utils=utils,
        protected_roots=protected_roots,
    )
    if not proof.get("ok"):
        return _skipped(str(proof.get("reason") or "state_unproven"))
    fresh_root = str(proof.get("normalized_project_root") or "")
    if not fresh_root or fresh_root != _normalize_path_text(target_root):
        return _skipped("state_unproven")

    try:
        registry_entries = _load_registry_entries()
    except _RegistryUnreadable:
        return _skipped("instances_registry_unreadable")
    except Exception:
        return _skipped("instances_registry_unreadable")
    try:
        referenced = _registry_references(
            registry_entries,
            instance_id=instance_id,
            instance_dir=instance_dir,
            project_root=str(proof.get("raw_project_root") or ""),
        )
    except Exception:
        return _skipped("instances_registry_unreadable")
    if referenced:
        return _skipped("registry_referenced")

    try:
        import psutil
    except ImportError:
        return _skipped("process_check_unavailable")
    if not hasattr(psutil, "pid_exists"):
        return _skipped("process_check_unavailable")
    try:
        process_reason = _process_gate(
            instance_dir,
            proof.get("state") or {},
            psutil=psutil,
            utils=utils,
            extra_pids=list(proof.get("pids") or []),
        )
    except Exception:
        process_reason = "process_alive_or_unknown"
    if process_reason:
        return _skipped(process_reason)

    try:
        released_raw = utils.remove_path_safely(instance_dir)
    except Exception as error:
        return _failed(_sanitized_error(error))
    try:
        released_bytes = int(released_raw)
    except (TypeError, ValueError):
        released_bytes = 0
    if released_bytes < 0:
        released_bytes = 0
    return _result("deleted", released_bytes=released_bytes)
