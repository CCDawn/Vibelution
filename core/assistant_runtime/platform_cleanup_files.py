"""Filesystem provider for personal-assistant platform cleanup categories."""
from __future__ import annotations

import json
import math
import os
import re
import stat
from pathlib import Path
from typing import Any

from core.assistant_runtime import platform_cleanup_utils as utils

CATEGORIES = (
    "frontend_builds",
    "runtime_scenes",
    "project_snapshots",
    "hot_restart_failure_packages",
    "desktop_shell_packages",
    "repo_desktop_staging",
)

SNAPSHOT_QUARANTINE_RETENTION_DAYS = 14
_SAFE_ERROR_CODES = {
    "unsafe_resource_link",
    "unsafe_resource_path",
    "unsafe_resource_type",
    "shared_resource_hardlink",
    "scan_budget_exceeded",
    "quarantine_cross_device",
    "quarantine_target_exists",
    "quarantine_empty_sources",
}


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


def _mtime(path: Path) -> float:
    try:
        return float(path.lstat().st_mtime)
    except OSError:
        return 0.0


def _safe_size(path: Path) -> tuple[int, str]:
    try:
        return utils.path_size_bytes(path), ""
    except ValueError as exc:
        return 0, str(exc) or "scan_budget_exceeded"
    except OSError:
        return 0, "size_unavailable"


def _safe_component(name: Any) -> bool:
    if not isinstance(name, str):
        return False
    text = name.strip()
    if not text or text != name or text in {".", ".."}:
        return False
    if any(character in text for character in ("/", "\\", "\x00")):
        return False
    if any(ord(character) < 32 or ord(character) == 127 for character in text):
        return False
    return True


def _error_code(exc: BaseException) -> str:
    text = str(exc).strip()
    if isinstance(exc, ValueError) and text in _SAFE_ERROR_CODES:
        return text
    return type(exc).__name__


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


def _list_child_directories(parent: Path) -> tuple[list[Path], str]:
    if utils.is_reparse_point(parent):
        return [], "unsafe_parent"
    try:
        if not parent.exists():
            return [], ""
        if not parent.is_dir():
            return [], "parent_not_directory"
        entries = list(parent.iterdir())
    except OSError:
        return [], "unreadable_parent"
    result: list[Path] = []
    for child in entries:
        if utils.is_reparse_point(child):
            continue
        try:
            if child.is_dir():
                result.append(child)
        except OSError:
            continue
    return result, ""


def _recheck(category: str, root: Path, context: dict, now: float, item_id: str) -> tuple[dict | None, str, str]:
    if not item_id:
        return None, "invalid_item", ""
    result = scan(
        root,
        category,
        now=now,
        criteria={"older_than_days": 0, "keep_newest": 0, "item_ids": [item_id]},
        context=context,
    )
    if not result.get("ok"):
        return None, "category_unavailable", str(result.get("error") or "")
    fresh = None
    for item in result.get("items") or []:
        if isinstance(item, dict) and item.get("id") == item_id:
            fresh = item
            break
    if fresh is None:
        return None, "item_missing", ""
    if fresh.get("protected"):
        return None, "protected", str(fresh.get("reason") or "")
    if not fresh.get("eligible"):
        return None, "not_eligible_anymore", str(fresh.get("reason") or "")
    return fresh, "", ""


# ---------------------------------------------------------------------------
# frontend_builds
# ---------------------------------------------------------------------------


def _scan_frontend_builds(root: Path, *, now: float, criteria: dict, context: dict) -> dict:
    older_days, keep_newest, item_ids = _criteria(criteria)
    policy = (
        f"保护活动与在用 release、最新 {keep_newest} 个 release 和最新 1 个 staging；"
        f"仅清理年龄不少于 {older_days} 天的构建目录。"
    )
    releases_dir = root / "web" / ".vibelution-builds"
    releases, error = _list_child_directories(releases_dir)
    if error:
        return _scan_result([], policy, ok=False, error=f"unsafe_builds_directory:{error}")

    try:
        from core.launcher import frontend_build
    except Exception:
        return _scan_result([], policy, ok=False, error="frontend_build_unavailable")

    active_name = ""
    active_ok = True
    try:
        active_path = frontend_build.active_release_path(root)
        if utils.is_reparse_point(active_path):
            active_ok = False
        elif active_path.exists():
            try:
                pointer = json.loads(active_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError, TypeError):
                pointer = None
            release = ""
            if isinstance(pointer, dict) and isinstance(pointer.get("release"), str):
                release = pointer["release"].strip()
            if not release:
                active_ok = False
            else:
                active_name = release
    except Exception:
        active_ok = False

    lease_unknown = False
    serving: set[str] = set()
    paths = context.get("paths")
    if paths is not None:
        try:
            from vibelution_storage import storage_migration_complete, storage_migration_state_path

            marker = storage_migration_state_path(paths)
            if marker.exists() or marker.is_symlink():
                if utils.is_reparse_point(marker) or not storage_migration_complete(paths):
                    lease_unknown = True
        except Exception:
            lease_unknown = True
    if not lease_unknown:
        try:
            leases = frontend_build._serving_frontend_release_leases(root)
            if not isinstance(leases, dict) or bool(leases.get("unknown")):
                lease_unknown = True
            else:
                for entry in leases.get("releases") or []:
                    name = str(entry or "").strip()
                    if name:
                        serving.add(name)
        except Exception:
            lease_unknown = True

    release_paths: list[Path] = []
    stage_paths: list[Path] = []
    for path in releases:
        if path.name.startswith("release-"):
            release_paths.append(path)
        elif path.name.startswith("stage-"):
            stage_paths.append(path)

    sorted_releases = sorted(release_paths, key=lambda path: (-_mtime(path), path.name))
    release_rank = {path.name: index for index, path in enumerate(sorted_releases)}
    sorted_stages = sorted(stage_paths, key=lambda path: (-_mtime(path), path.name))
    stage_rank = {path.name: index for index, path in enumerate(sorted_stages)}

    items: list[dict] = []
    for path in release_paths:
        name = path.name
        item_id = f"frontend:{name}"
        modified = _mtime(path)
        size, size_error = _safe_size(path)
        detail = {"kind": "release", "active": name == active_name, "serving": name in serving}
        protected = False
        reason = ""
        if not active_ok:
            protected, reason = True, "active_pointer_unreadable"
        elif lease_unknown:
            protected, reason = True, "serving_lease_unknown"
        elif name == active_name:
            protected, reason = True, "active_release"
        elif name in serving:
            protected, reason = True, "serving_release"
        elif size_error:
            protected, reason = True, size_error
        if protected:
            eligible = False
        else:
            reason = _retention_reason(
                item_id=item_id,
                modified=modified,
                now=now,
                older_days=older_days,
                keep_rank=release_rank.get(name),
                keep_count=keep_newest,
                item_ids=item_ids,
            )
            eligible = not reason
            if eligible:
                reason = "eligible"
        items.append(
            _item(
                item_id=item_id,
                name=name,
                source=f"web/.vibelution-builds/{name}",
                size=size,
                modified=modified,
                eligible=eligible,
                protected=protected,
                reason=reason,
                detail=detail,
                target=path,
            )
        )

    for path in stage_paths:
        name = path.name
        item_id = f"frontend:{name}"
        modified = _mtime(path)
        size, size_error = _safe_size(path)
        detail = {"kind": "stage", "active": False, "serving": False}
        protected = False
        reason = ""
        if size_error:
            protected, reason = True, size_error
        if protected:
            eligible = False
        else:
            reason = _retention_reason(
                item_id=item_id,
                modified=modified,
                now=now,
                older_days=older_days,
                keep_rank=stage_rank.get(name),
                keep_count=1,
                item_ids=item_ids,
            )
            eligible = not reason
            if eligible:
                reason = "eligible"
        items.append(
            _item(
                item_id=item_id,
                name=name,
                source=f"web/.vibelution-builds/{name}",
                size=size,
                modified=modified,
                eligible=eligible,
                protected=protected,
                reason=reason,
                detail=detail,
                target=path,
            )
        )
    return _scan_result(items, policy)


def _execute_frontend_builds(root: Path, item: dict, *, now: float, context: dict) -> dict:
    item_id = str(item.get("id") or "")
    fresh, skip_error, detail = _recheck("frontend_builds", root, context, now, item_id)
    if skip_error:
        return _exec_result("skipped", error=skip_error, detail=detail)
    target = fresh.get("target")
    releases_dir = root / "web" / ".vibelution-builds"
    if (
        not isinstance(target, Path)
        or target.parent != releases_dir
        or not _safe_component(target.name)
        or not (target.name.startswith("release-") or target.name.startswith("stage-"))
        or utils.is_reparse_point(target)
    ):
        return _exec_result("skipped", error="unsafe_target")
    try:
        released = utils.remove_path_safely(target)
    except ValueError as exc:
        code = _error_code(exc)
        if code in _SAFE_ERROR_CODES:
            return _exec_result("skipped", error=code, detail="revalidate_failed")
        return _exec_result("failed", error=code)
    except OSError as exc:
        return _exec_result("failed", error=_error_code(exc))
    return _exec_result("deleted", released=released)


# ---------------------------------------------------------------------------
# runtime_scenes
# ---------------------------------------------------------------------------


def _current_runtime_scene(runtime: Path | None) -> tuple[str, str]:
    if runtime is None:
        return "", ""
    scene_id = ""
    scene_dir_name = ""
    for filename in ("state.json", "active-runtime-scene.json"):
        path = runtime / "launcher" / filename
        try:
            if utils.is_reparse_point(path) or not path.is_file():
                continue
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        candidate_id = payload.get("runtimeSceneId")
        if isinstance(candidate_id, str) and candidate_id.strip() and not scene_id:
            scene_id = candidate_id.strip()
        candidate_dir = payload.get("runtimeSceneDir")
        if isinstance(candidate_dir, str) and candidate_dir.strip() and not scene_dir_name:
            try:
                scene_dir_name = Path(candidate_dir.strip()).name
            except (OSError, ValueError):
                scene_dir_name = ""
    return scene_id, scene_dir_name


def _is_hidden_or_lock_dir(name: str) -> bool:
    lower = name.lower()
    if name.startswith("."):
        return True
    if lower in {"locks", "lock"}:
        return True
    return lower.endswith(".lock") or lower.endswith(".lockdir")


def _scan_runtime_scenes(root: Path, *, now: float, criteria: dict, context: dict) -> dict:
    older_days, keep_newest, item_ids = _criteria(criteria)
    policy = (
        f"保护当前运行现场、活动状态现场、最新 {keep_newest} 个现场与年龄不足 {older_days} 天的现场；"
        "仅清理已停止的旧现场，manifest 不可读的现场保持保护。"
    )
    logs_raw = context.get("logs")
    if logs_raw is None:
        return _scan_result([], policy, ok=False, error="storage_unavailable")
    scenes_root = Path(logs_raw) / "runtime_scenes"
    if utils.is_reparse_point(scenes_root):
        return _scan_result([], policy, ok=False, error="unsafe_runtime_scenes_directory")
    try:
        if not scenes_root.exists():
            return _scan_result([], policy)
        if not scenes_root.is_dir():
            return _scan_result([], policy, ok=False, error="runtime_scenes_unreadable")
        children = list(scenes_root.iterdir())
    except OSError:
        return _scan_result([], policy, ok=False, error="runtime_scenes_unreadable")

    runtime_raw = context.get("runtime")
    runtime_path = Path(runtime_raw) if runtime_raw is not None else None
    current_id, current_dir_name = _current_runtime_scene(runtime_path)
    active_statuses = {"running", "starting", "queued", "opening", "stopping", "closing"}

    candidates: list[Path] = []
    for path in children:
        if _is_hidden_or_lock_dir(path.name):
            continue
        if utils.is_reparse_point(path):
            continue
        try:
            if not path.is_dir():
                continue
        except OSError:
            continue
        candidates.append(path)

    sorted_candidates = sorted(candidates, key=lambda path: (-_mtime(path), path.name))
    keep_rank = {path.name: index for index, path in enumerate(sorted_candidates)}

    items: list[dict] = []
    for path in candidates:
        name = path.name
        item_id = f"scene:{name}"
        modified = _mtime(path)
        size, size_error = _safe_size(path)
        manifest_path = path / "manifest.json"
        manifest: dict | None = None
        if not utils.is_reparse_point(manifest_path):
            try:
                if manifest_path.is_file():
                    loaded = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
                    if isinstance(loaded, dict):
                        manifest = loaded
            except (OSError, ValueError, TypeError):
                manifest = None
        status = str(manifest.get("status") or "").strip().lower() if manifest is not None else ""
        detail = {"status": status or "unknown"}
        protected = False
        reason = ""
        if manifest is None:
            protected, reason = True, "manifest_unreadable"
        else:
            identifiers: set[str] = {name}
            for key in ("sceneId", "scene_id", "runtimeSceneId", "runtime_scene_id", "id"):
                value = manifest.get(key)
                if isinstance(value, str) and value.strip():
                    identifiers.add(value.strip())
            is_current = False
            if current_dir_name and name == current_dir_name:
                is_current = True
            if current_id:
                lowered = current_id.casefold()
                if any(value.casefold() == lowered for value in identifiers):
                    is_current = True
                if lowered in name.casefold():
                    is_current = True
            if status in active_statuses:
                protected, reason = True, "active_scene_status"
            elif is_current:
                protected, reason = True, "current_runtime_scene"
            elif size_error:
                protected, reason = True, size_error
        if protected:
            eligible = False
        else:
            reason = _retention_reason(
                item_id=item_id,
                modified=modified,
                now=now,
                older_days=older_days,
                keep_rank=keep_rank.get(name),
                keep_count=keep_newest,
                item_ids=item_ids,
            )
            eligible = not reason
            if eligible:
                reason = "eligible"
        items.append(
            _item(
                item_id=item_id,
                name=name,
                source=f"runtime_scenes/{name}",
                size=size,
                modified=modified,
                eligible=eligible,
                protected=protected,
                reason=reason,
                detail=detail,
                target=path,
            )
        )
    return _scan_result(items, policy)


def _scene_has_lock_marker(path: Path) -> bool:
    try:
        for child in path.iterdir():
            name = child.name.lower()
            if name.endswith(".lock") or name.endswith(".lockdir") or name.endswith(".lockfile"):
                return True
            if name in {".lock", "lock"}:
                return True
            if name.startswith(".") and name.endswith(".tmp"):
                return True
    except OSError:
        return True
    return False


def _execute_runtime_scene(root: Path, item: dict, *, now: float, context: dict) -> dict:
    item_id = str(item.get("id") or "")
    fresh, skip_error, detail = _recheck("runtime_scenes", root, context, now, item_id)
    if skip_error:
        return _exec_result("skipped", error=skip_error, detail=detail)
    target = fresh.get("target")
    logs_raw = context.get("logs")
    if logs_raw is None or not isinstance(target, Path):
        return _exec_result("skipped", error="unsafe_target")
    scenes_root = Path(logs_raw) / "runtime_scenes"
    if (
        target.parent != scenes_root
        or not _safe_component(target.name)
        or utils.is_reparse_point(target)
        or _scene_has_lock_marker(target)
    ):
        return _exec_result("skipped", error="unsafe_target")
    try:
        released = utils.remove_path_safely(target)
    except ValueError as exc:
        code = _error_code(exc)
        if code in _SAFE_ERROR_CODES:
            return _exec_result("skipped", error=code, detail="revalidate_failed")
        return _exec_result("failed", error=code)
    except OSError as exc:
        return _exec_result("failed", error=_error_code(exc))
    return _exec_result("deleted", released=released)


# ---------------------------------------------------------------------------
# project_snapshots
# ---------------------------------------------------------------------------


def _snapshots_root(context: dict) -> tuple[Path | None, str]:
    data_raw = context.get("data")
    if data_raw is None:
        return None, "storage_unavailable"
    return Path(data_raw) / "backups" / "project-snapshots", ""


def _scan_project_snapshots(root: Path, *, now: float, criteria: dict, context: dict) -> dict:
    older_days, keep_newest, item_ids = _criteria(criteria)
    policy = f"保留最新 {keep_newest} 个快照，仅将年龄不少于 {older_days} 天的旧快照移入隔离区。"
    snapshots_root, storage_error = _snapshots_root(context)
    if snapshots_root is None:
        return _scan_result([], policy, ok=False, error=storage_error)
    if utils.is_reparse_point(snapshots_root):
        return _scan_result([], policy, ok=False, error="unsafe_snapshots_directory")
    try:
        if not snapshots_root.exists():
            return _scan_result([], policy)
        if not snapshots_root.is_dir():
            return _scan_result([], policy, ok=False, error="snapshots_directory_unreadable")
        children = list(snapshots_root.iterdir())
    except OSError:
        return _scan_result([], policy, ok=False, error="snapshots_directory_unreadable")

    entries: list[tuple[Path, os.stat_result]] = []
    for path in children:
        name = path.name
        if not (name.startswith("backup_") and name.endswith(".zip")):
            continue
        if utils.is_reparse_point(path):
            continue
        try:
            info = path.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        entries.append((path, info))

    sorted_entries = sorted(entries, key=lambda row: (-float(row[1].st_mtime), row[0].name))
    keep_rank = {path.name: index for index, (path, _info) in enumerate(sorted_entries)}
    items: list[dict] = []
    for path, info in entries:
        name = path.name
        item_id = f"snapshot:{name}"
        modified = float(info.st_mtime)
        protected = int(info.st_nlink) > 1
        if protected:
            reason = "shared_resource_hardlink"
            eligible = False
        else:
            reason = _retention_reason(
                item_id=item_id,
                modified=modified,
                now=now,
                older_days=older_days,
                keep_rank=keep_rank.get(name),
                keep_count=keep_newest,
                item_ids=item_ids,
            )
            eligible = not reason
            if eligible:
                reason = "eligible"
        items.append(
            _item(
                item_id=item_id,
                name=name,
                source=f"backups/project-snapshots/{name}",
                size=int(info.st_size),
                modified=modified,
                eligible=eligible,
                protected=protected,
                reason=reason,
                detail={},
                target=path,
            )
        )
    return _scan_result(items, policy)


def _execute_project_snapshot(root: Path, item: dict, *, now: float, context: dict) -> dict:
    item_id = str(item.get("id") or "")
    fresh, skip_error, detail = _recheck("project_snapshots", root, context, now, item_id)
    if skip_error:
        return _exec_result("skipped", error=skip_error, detail=detail)
    target = fresh.get("target")
    snapshots_root, storage_error = _snapshots_root(context)
    if snapshots_root is None:
        return _exec_result("failed", error=storage_error)
    if (
        not isinstance(target, Path)
        or target.parent != snapshots_root
        or not _safe_component(target.name)
        or not (target.name.startswith("backup_") and target.name.endswith(".zip"))
        or utils.is_reparse_point(target)
    ):
        return _exec_result("skipped", error="unsafe_target")
    quarantine_root = context.get("quarantine_root")
    if quarantine_root is None:
        return _exec_result("failed", error="quarantine_unavailable")
    try:
        payload = utils.quarantine_paths(
            quarantine_root=Path(quarantine_root),
            source_category="project_snapshots",
            paths=[target],
            total_bytes=int(fresh.get("sizeBytes") or 0),
            now=now,
            retention_days=SNAPSHOT_QUARANTINE_RETENTION_DAYS,
            description=target.name,
        )
    except ValueError as exc:
        return _exec_result("failed", error=_error_code(exc))
    except OSError as exc:
        return _exec_result("failed", error=_error_code(exc))
    return _exec_result(
        "quarantined",
        released=0,
        quarantine=int(payload.get("bytes") or 0),
        quarantine_id=str(payload.get("quarantineId") or ""),
    )


# ---------------------------------------------------------------------------
# hot_restart_failure_packages
# ---------------------------------------------------------------------------


def _scan_hot_restart_failure_packages(root: Path, *, now: float, criteria: dict, context: dict) -> dict:
    older_days, keep_newest, item_ids = _criteria(criteria)
    policy = f"保留最新 {keep_newest} 个失败诊断包，仅清理年龄不少于 {older_days} 天的旧诊断包。"
    runtime_raw = context.get("runtime")
    if runtime_raw is None:
        return _scan_result([], policy, ok=False, error="storage_unavailable")
    packages_root = Path(runtime_raw) / "runtime-manager" / "hot-restart" / "failure-packages"
    packages, error = _list_child_directories(packages_root)
    if error:
        return _scan_result([], policy, ok=False, error=f"unsafe_failure_packages_directory:{error}")
    candidates = [path for path in packages if not path.name.startswith(".")]
    sorted_candidates = sorted(candidates, key=lambda path: (-_mtime(path), path.name))
    keep_rank = {path.name: index for index, path in enumerate(sorted_candidates)}
    items: list[dict] = []
    for path in candidates:
        name = path.name
        item_id = f"failure-package:{name}"
        modified = _mtime(path)
        size, size_error = _safe_size(path)
        if size_error:
            protected = True
            reason = size_error
            eligible = False
        else:
            protected = False
            reason = _retention_reason(
                item_id=item_id,
                modified=modified,
                now=now,
                older_days=older_days,
                keep_rank=keep_rank.get(name),
                keep_count=keep_newest,
                item_ids=item_ids,
            )
            eligible = not reason
            if eligible:
                reason = "eligible"
        items.append(
            _item(
                item_id=item_id,
                name=name,
                source=f"runtime-manager/hot-restart/failure-packages/{name}",
                size=size,
                modified=modified,
                eligible=eligible,
                protected=protected,
                reason=reason,
                detail={},
                target=path,
            )
        )
    return _scan_result(items, policy)


def _execute_failure_package(root: Path, item: dict, *, now: float, context: dict) -> dict:
    item_id = str(item.get("id") or "")
    fresh, skip_error, detail = _recheck("hot_restart_failure_packages", root, context, now, item_id)
    if skip_error:
        return _exec_result("skipped", error=skip_error, detail=detail)
    target = fresh.get("target")
    runtime_raw = context.get("runtime")
    if runtime_raw is None or not isinstance(target, Path):
        return _exec_result("skipped", error="unsafe_target")
    packages_root = Path(runtime_raw) / "runtime-manager" / "hot-restart" / "failure-packages"
    if (
        target.parent != packages_root
        or not _safe_component(target.name)
        or target.name.startswith(".")
        or utils.is_reparse_point(target)
    ):
        return _exec_result("skipped", error="unsafe_target")
    try:
        released = utils.remove_path_safely(target)
    except ValueError as exc:
        code = _error_code(exc)
        if code in _SAFE_ERROR_CODES:
            return _exec_result("skipped", error=code, detail="revalidate_failed")
        return _exec_result("failed", error=code)
    except OSError as exc:
        return _exec_result("failed", error=_error_code(exc))
    return _exec_result("deleted", released=released)


# ---------------------------------------------------------------------------
# desktop_shell_packages
# ---------------------------------------------------------------------------


def _running_process_paths() -> list[str] | None:
    """Return path-like strings for running processes, or ``None`` if unknown."""
    try:
        import psutil
    except Exception:
        return None
    paths: list[str] = []
    try:
        iterator = psutil.process_iter(["pid", "exe", "cmdline", "cwd"])
        for process in iterator:
            try:
                info = process.info
            except Exception:
                continue
            if not isinstance(info, dict):
                continue
            for key in ("exe", "cwd"):
                value = info.get(key)
                if isinstance(value, str) and value.strip():
                    paths.append(value)
            cmdline = info.get("cmdline")
            if isinstance(cmdline, (list, tuple)):
                for part in cmdline:
                    if isinstance(part, str) and part:
                        paths.append(part)
            elif isinstance(cmdline, str) and cmdline:
                paths.append(cmdline)
    except Exception:
        return None
    return paths


def _managed_desktop_root() -> Path | None:
    try:
        from core.launcher import managed_desktop_package

        root = managed_desktop_package.managed_desktop_root()
        return Path(root) if root is not None else None
    except Exception:
        return None


def _process_references(path: Path, package_id: str, process_paths: list[str]) -> bool:
    path_text = os.path.normcase(str(path)).replace("\\", "/")
    id_text = package_id.casefold()
    for raw in process_paths:
        text = os.path.normcase(str(raw)).replace("\\", "/")
        if id_text and id_text in text:
            return True
        if path_text and path_text in text:
            return True
    return False


def _scan_desktop_shell_packages(root: Path, *, now: float, criteria: dict, context: dict) -> dict:
    older_days, keep_newest, item_ids = _criteria(criteria)
    policy = (
        f"保护活动托管包、被运行中进程引用的包与最新 {keep_newest} 个非活动包；"
        f"仅清理超出保留窗口且年龄不少于 {older_days} 天的托管包；"
        "staging 需超过 max(1, older_than_days) 天且不存在 publisher.lock。"
    )
    managed_root = _managed_desktop_root()
    if managed_root is None:
        return _scan_result([], policy, ok=False, error="desktop_root_unavailable")
    if utils.is_reparse_point(managed_root):
        return _scan_result([], policy, ok=False, error="unsafe_desktop_root")
    try:
        if not managed_root.exists():
            return _scan_result([], policy)
    except OSError:
        return _scan_result([], policy, ok=False, error="desktop_root_unavailable")

    active_id = ""
    active_ok = True
    active_path = managed_root / "active.json"
    try:
        if utils.is_reparse_point(active_path):
            active_ok = False
        elif active_path.exists():
            try:
                pointer = json.loads(active_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError, TypeError):
                pointer = None
            candidate = pointer.get("packageId") if isinstance(pointer, dict) else None
            if _safe_component(candidate):
                active_id = candidate
            else:
                active_ok = False
    except OSError:
        active_ok = False

    process_paths = _running_process_paths()
    process_unknown = process_paths is None
    normalized_paths = [str(value) for value in process_paths] if process_paths else []

    publisher_lock = managed_root / "publisher.lock"
    try:
        lock_present = publisher_lock.exists() or publisher_lock.is_symlink()
    except OSError:
        lock_present = True

    packages_dir = managed_root / "packages"
    package_paths, package_error = _list_child_directories(packages_dir)
    if package_error:
        return _scan_result([], policy, ok=False, error=f"unsafe_packages_directory:{package_error}")
    packages = [
        path for path in package_paths if _safe_component(path.name) and not path.name.startswith(".")
    ]

    staging_dir = managed_root / ".staging"
    stage_paths, stage_error = _list_child_directories(staging_dir)
    if stage_error:
        stages: list[Path] = []
    else:
        stages = [
            path for path in stage_paths if _safe_component(path.name) and not path.name.startswith(".")
        ]

    non_active = [path for path in packages if path.name != active_id]
    sorted_packages = sorted(non_active, key=lambda path: (-_mtime(path), path.name))
    package_keep_rank = {path.name: index for index, path in enumerate(sorted_packages)}

    items: list[dict] = []
    for path in packages:
        name = path.name
        item_id = f"desktop:package:{name}"
        modified = _mtime(path)
        size, size_error = _safe_size(path)
        detail = {"kind": "package", "active": name == active_id}
        protected = False
        reason = ""
        if not active_ok:
            protected, reason = True, "active_pointer_unreadable"
        elif process_unknown:
            protected, reason = True, "process_scan_unavailable"
        elif name == active_id:
            protected, reason = True, "active_package"
        elif _process_references(path, name, normalized_paths):
            protected, reason = True, "package_in_use"
        elif size_error:
            protected, reason = True, size_error
        if protected:
            eligible = False
        else:
            reason = _retention_reason(
                item_id=item_id,
                modified=modified,
                now=now,
                older_days=older_days,
                keep_rank=package_keep_rank.get(name),
                keep_count=keep_newest,
                item_ids=item_ids,
            )
            eligible = not reason
            if eligible:
                reason = "eligible"
        items.append(
            _item(
                item_id=item_id,
                name=name,
                source=f"Launcher/managed-desktop/packages/{name}",
                size=size,
                modified=modified,
                eligible=eligible,
                protected=protected,
                reason=reason,
                detail=detail,
                target=path,
            )
        )

    stage_grace_seconds = max(86400, older_days * 86400)
    for path in stages:
        name = path.name
        item_id = f"desktop:stage:{name}"
        modified = _mtime(path)
        size, size_error = _safe_size(path)
        detail = {"kind": "stage"}
        protected = False
        reason = ""
        if process_unknown:
            protected, reason = True, "process_scan_unavailable"
        elif lock_present:
            protected, reason = True, "publisher_lock_present"
        elif size_error:
            protected, reason = True, size_error
        if protected:
            eligible = False
        else:
            if item_ids is not None and item_id not in item_ids:
                reason = "not_selected"
            elif max(0.0, now - modified) < stage_grace_seconds:
                reason = "too_recent"
            else:
                reason = ""
            eligible = not reason
            if eligible:
                reason = "eligible"
        items.append(
            _item(
                item_id=item_id,
                name=name,
                source=f"Launcher/managed-desktop/.staging/{name}",
                size=size,
                modified=modified,
                eligible=eligible,
                protected=protected,
                reason=reason,
                detail=detail,
                target=path,
            )
        )
    return _scan_result(items, policy)


def _execute_desktop_shell_package(root: Path, item: dict, *, now: float, context: dict) -> dict:
    item_id = str(item.get("id") or "")
    fresh, skip_error, detail = _recheck("desktop_shell_packages", root, context, now, item_id)
    if skip_error:
        return _exec_result("skipped", error=skip_error, detail=detail)
    managed_root = _managed_desktop_root()
    if managed_root is None:
        return _exec_result("failed", error="desktop_root_unavailable")
    target = fresh.get("target")
    if not isinstance(target, Path):
        return _exec_result("skipped", error="unsafe_target")
    if item_id.startswith("desktop:package:"):
        expected_parent = managed_root / "packages"
        token = item_id[len("desktop:package:"):]
    elif item_id.startswith("desktop:stage:"):
        expected_parent = managed_root / ".staging"
        token = item_id[len("desktop:stage:"):]
    else:
        return _exec_result("skipped", error="invalid_item")
    if (
        not _safe_component(token)
        or target.parent != expected_parent
        or target.name != token
        or utils.is_reparse_point(target)
    ):
        return _exec_result("skipped", error="unsafe_target")
    try:
        released = utils.remove_path_safely(target)
    except ValueError as exc:
        code = _error_code(exc)
        if code in _SAFE_ERROR_CODES:
            return _exec_result("skipped", error=code, detail="revalidate_failed")
        return _exec_result("failed", error=code)
    except OSError as exc:
        return _exec_result("failed", error=_error_code(exc))
    return _exec_result("deleted", released=released)


# ---------------------------------------------------------------------------
# repo_desktop_staging
# ---------------------------------------------------------------------------

_REPO_STAGING_NAME = "desktop-staging"
_REPO_BUILD_PREFIX = ".desktop-shell-build-"
_DESKTOP_SHELL_LOCK_NAMES = (
    "desktop-shell-refresh.lock",
    "desktop-shell-prebuild.lock",
)
_SAFE_CODE_RE = re.compile(r"^[a-z0-9_]+$")


def _safe_failure_code(exc: BaseException, default: str = "execution_failed") -> str:
    if isinstance(exc, ValueError):
        text = str(exc).strip()
        if text and _SAFE_CODE_RE.fullmatch(text):
            return text
    return default


def _safe_staging_size(path: Path) -> tuple[int, str]:
    try:
        value = utils.path_size_bytes(path)
    except ValueError as exc:
        text = str(exc).strip()
        if text in _SAFE_ERROR_CODES or (text and _SAFE_CODE_RE.fullmatch(text)):
            return 0, text
        return 0, "size_unavailable"
    except OSError:
        return 0, "size_unavailable"
    except Exception:
        return 0, "size_unavailable"
    if type(value) is int and value >= 0:
        return value, ""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return int(value), ""
    return 0, "size_unavailable"


def _desktop_shell_build_gate(root: Path, context: dict) -> tuple[bool, str, Any]:
    """Return whether a live/pending desktop-shell build protects every target.

    The third element is the imported ``desktop_shell`` module when available.
    Missing imports, unreadable/reparse lock files and stale-check failures all
    fail closed so no staging tree is removed while build state is unknown.
    """
    try:
        from core.launcher import desktop_shell
    except Exception:
        return True, "desktop_shell_unavailable", None

    lock_paths: list[Path] = []
    seen: set[str] = set()

    def add_lock(base: Path, name: str) -> None:
        path = base / "launcher" / name
        try:
            key = os.path.normcase(os.path.abspath(str(path)))
        except (OSError, ValueError):
            key = str(path)
        if key in seen:
            return
        seen.add(key)
        lock_paths.append(path)

    for name in _DESKTOP_SHELL_LOCK_NAMES:
        add_lock(root / ".runtime", name)
    runtime_raw = context.get("runtime") if isinstance(context, dict) else None
    if runtime_raw is not None and str(runtime_raw).strip():
        try:
            runtime_path = Path(runtime_raw)
        except (TypeError, ValueError, OSError):
            return True, "build_lock_unreadable", desktop_shell
        for name in _DESKTOP_SHELL_LOCK_NAMES:
            add_lock(runtime_path, name)

    for lock in lock_paths:
        try:
            if utils.is_reparse_point(lock):
                return True, "build_lock_unreadable", desktop_shell
            info = lock.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return True, "build_lock_unreadable", desktop_shell
        if utils.is_reparse_point(lock) or stat.S_ISLNK(info.st_mode):
            return True, "build_lock_unreadable", desktop_shell
        if not stat.S_ISREG(info.st_mode):
            return True, "build_lock_unreadable", desktop_shell
        try:
            with lock.open("rb") as handle:
                handle.read(1)
        except OSError:
            return True, "build_lock_unreadable", desktop_shell
        try:
            stale_check = getattr(desktop_shell, "_refresh_lock_is_stale")
            stale = bool(stale_check(lock))
        except Exception:
            return True, "build_lock_unreadable", desktop_shell
        if not stale:
            return True, "build_lock_active", desktop_shell
    return False, "", desktop_shell


def _process_matches_staging_target(path: Path, process_paths: list[str]) -> bool:
    target_text = os.path.normcase(str(path)).replace("\\", "/").rstrip("/").casefold()
    name_text = os.path.normcase(path.name).replace("\\", "/").casefold()
    for raw in process_paths:
        if not isinstance(raw, str) or not raw:
            continue
        text = os.path.normcase(raw).replace("\\", "/").casefold()
        if target_text and target_text in text:
            return True
        if name_text and name_text in text:
            return True
    return False


def _scan_repo_desktop_staging(root: Path, *, now: float, criteria: dict, context: dict) -> dict:
    older_days, keep_newest, item_ids = _criteria(criteria)
    policy = (
        f"仅清理项目根 dist/desktop-staging 与 dist/.desktop-shell-build-* 目录，保留最新 {keep_newest} 个；"
        f"仅清理年龄不少于 {older_days} 天的目录；存在未完成桌面壳构建锁、待退役构建、运行中进程引用、"
        "链接/重解析点或无法完整核对时保持保护，整树删除且不扫描其他 dist 内容。"
    )
    dist_dir = root / "dist"
    try:
        if utils.is_reparse_point(dist_dir):
            return _scan_result([], policy, ok=False, error="unsafe_dist_directory")
        dist_info = dist_dir.lstat()
    except FileNotFoundError:
        return _scan_result([], policy)
    except OSError:
        return _scan_result([], policy, ok=False, error="dist_directory_unreadable")
    if utils.is_reparse_point(dist_dir) or stat.S_ISLNK(dist_info.st_mode):
        return _scan_result([], policy, ok=False, error="unsafe_dist_directory")
    if not stat.S_ISDIR(dist_info.st_mode):
        return _scan_result([], policy, ok=False, error="dist_directory_unreadable")
    try:
        children = list(dist_dir.iterdir())
    except OSError:
        return _scan_result([], policy, ok=False, error="dist_directory_unreadable")

    targets: list[Path] = []
    for child in children:
        name = child.name
        if not (name == _REPO_STAGING_NAME or name.startswith(_REPO_BUILD_PREFIX)):
            continue
        if not _safe_component(name):
            continue
        targets.append(child)
    if not targets:
        return _scan_result([], policy)

    lock_blocked, lock_reason, desktop_shell = _desktop_shell_build_gate(root, context)
    process_paths = _running_process_paths()
    process_unknown = process_paths is None
    normalized_process_paths = [str(value) for value in process_paths] if process_paths else []

    entries: list[dict[str, Any]] = []
    for path in sorted(targets, key=lambda item: item.name):
        name = path.name
        item_id = f"repo-staging:{name}"
        detail = {"kind": "staging" if name == _REPO_STAGING_NAME else "build_session"}
        modified = 0.0
        size = 0
        reason = ""
        if utils.is_reparse_point(path):
            reason = "unsafe_target"
        else:
            try:
                info = path.lstat()
            except OSError:
                reason = "stat_unavailable"
            else:
                if utils.is_reparse_point(path) or stat.S_ISLNK(info.st_mode):
                    reason = "unsafe_target"
                elif not stat.S_ISDIR(info.st_mode):
                    reason = "unsafe_target"
                    if stat.S_ISREG(info.st_mode):
                        modified = float(info.st_mtime)
                        size = int(info.st_size)
                else:
                    try:
                        modified = float(info.st_mtime)
                    except (TypeError, ValueError, OverflowError):
                        modified = 0.0
                    if not math.isfinite(modified):
                        reason = "stat_unavailable"
                    else:
                        size, size_error = _safe_staging_size(path)
                        if size_error:
                            reason = size_error
                        else:
                            try:
                                utils.safe_tree(path)
                            except Exception:
                                reason = "unsafe_tree"
        if not reason:
            if lock_blocked:
                reason = lock_reason
            elif process_unknown:
                reason = "process_scan_unavailable"
            elif _process_matches_staging_target(path, normalized_process_paths):
                reason = "target_in_use"
            elif desktop_shell is not None:
                try:
                    if desktop_shell._pending_build_retirement_for(root, cleanup_path=path):
                        reason = "pending_build_retirement"
                except Exception:
                    reason = "pending_retirement_unknown"
        entries.append(
            {
                "path": path,
                "name": name,
                "item_id": item_id,
                "detail": detail,
                "modified": modified,
                "size": size,
                "reason": reason,
            }
        )

    ordered = sorted(entries, key=lambda entry: (-entry["modified"], entry["name"]))
    keep_rank = {entry["name"]: index for index, entry in enumerate(ordered)}
    items: list[dict] = []
    for entry in entries:
        reason = entry["reason"]
        protected = bool(reason)
        eligible = False
        if not protected:
            reason = _retention_reason(
                item_id=entry["item_id"],
                modified=entry["modified"],
                now=now,
                older_days=older_days,
                keep_rank=keep_rank.get(entry["name"]),
                keep_count=keep_newest,
                item_ids=item_ids,
            )
            eligible = not reason
            if eligible:
                reason = "eligible"
        items.append(
            _item(
                item_id=entry["item_id"],
                name=entry["name"],
                source=f"dist/{entry['name']}",
                size=entry["size"],
                modified=entry["modified"],
                eligible=eligible,
                protected=protected,
                reason=reason,
                detail=entry["detail"],
                target=entry["path"],
            )
        )
    return _scan_result(items, policy)


def _execute_repo_desktop_staging(root: Path, item: dict, *, now: float, context: dict) -> dict:
    item_id = str(item.get("id") or "")
    prefix = "repo-staging:"
    if not item_id.startswith(prefix):
        return _exec_result("skipped", error="invalid_item")
    name = item_id[len(prefix):]
    if (
        not _safe_component(name)
        or not (name == _REPO_STAGING_NAME or name.startswith(_REPO_BUILD_PREFIX))
    ):
        return _exec_result("skipped", error="invalid_item")
    if item.get("protected") is True:
        return _exec_result("skipped", error="protected", detail=str(item.get("reason") or ""))
    if item.get("eligible") is False:
        return _exec_result(
            "skipped", error="not_eligible_anymore", detail=str(item.get("reason") or "")
        )
    fresh, skip_error, detail = _recheck("repo_desktop_staging", root, context, now, item_id)
    if skip_error:
        return _exec_result("skipped", error=skip_error, detail=detail)
    dist_dir = root / "dist"
    target = fresh.get("target")
    expected = dist_dir / name
    try:
        target_is_dir = isinstance(target, Path) and target.is_dir()
    except OSError:
        target_is_dir = False
    if (
        not isinstance(target, Path)
        or target != expected
        or target.parent != dist_dir
        or target.name != name
        or utils.is_reparse_point(target)
        or not target_is_dir
    ):
        return _exec_result("skipped", error="unsafe_target")
    provided_target = item.get("target")
    if isinstance(provided_target, Path) and provided_target != expected:
        return _exec_result("skipped", error="unsafe_target")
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
        code = _safe_failure_code(exc)
        if code in _SAFE_ERROR_CODES:
            return _exec_result("skipped", error=code, detail="revalidate_failed")
        return _exec_result("failed", error=code)
    except OSError:
        return _exec_result("failed", error="remove_failed")
    except Exception:
        return _exec_result("failed", error="execution_failed")
    return _exec_result("deleted", released=released)


# ---------------------------------------------------------------------------
# Public provider interface
# ---------------------------------------------------------------------------


def scan(root: Path, category: str, *, now: float, criteria: dict, context: dict) -> dict:
    """Scan one filesystem cleanup category and return filterable items."""
    root_path = Path(root)
    context_dict = context if isinstance(context, dict) else {}
    criteria_dict = criteria if isinstance(criteria, dict) else {}
    now_value = float(now)
    if category == "frontend_builds":
        return _scan_frontend_builds(root_path, now=now_value, criteria=criteria_dict, context=context_dict)
    if category == "runtime_scenes":
        return _scan_runtime_scenes(root_path, now=now_value, criteria=criteria_dict, context=context_dict)
    if category == "project_snapshots":
        return _scan_project_snapshots(root_path, now=now_value, criteria=criteria_dict, context=context_dict)
    if category == "hot_restart_failure_packages":
        return _scan_hot_restart_failure_packages(
            root_path, now=now_value, criteria=criteria_dict, context=context_dict
        )
    if category == "desktop_shell_packages":
        return _scan_desktop_shell_packages(root_path, now=now_value, criteria=criteria_dict, context=context_dict)
    if category == "repo_desktop_staging":
        return _scan_repo_desktop_staging(
            root_path, now=now_value, criteria=criteria_dict, context=context_dict
        )
    return {"ok": False, "error": "unknown_category", "items": [], "policy": ""}


def execute_item(root: Path, category: str, item: dict, *, now: float, context: dict) -> dict:
    """Revalidate and execute one fresh item produced by :func:`scan`."""
    if not isinstance(item, dict):
        return _exec_result("skipped", error="invalid_item")
    root_path = Path(root)
    context_dict = context if isinstance(context, dict) else {}
    now_value = float(now)
    if category == "frontend_builds":
        return _execute_frontend_builds(root_path, item, now=now_value, context=context_dict)
    if category == "runtime_scenes":
        return _execute_runtime_scene(root_path, item, now=now_value, context=context_dict)
    if category == "project_snapshots":
        return _execute_project_snapshot(root_path, item, now=now_value, context=context_dict)
    if category == "hot_restart_failure_packages":
        return _execute_failure_package(root_path, item, now=now_value, context=context_dict)
    if category == "desktop_shell_packages":
        return _execute_desktop_shell_package(root_path, item, now=now_value, context=context_dict)
    if category == "repo_desktop_staging":
        return _execute_repo_desktop_staging(
            root_path, item, now=now_value, context=context_dict
        )
    return _exec_result("failed", error="unknown_category")
