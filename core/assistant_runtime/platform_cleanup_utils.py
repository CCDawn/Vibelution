"""Shared filesystem safety helpers for personal-assistant platform cleanup.

Every destructive path is validated without following symlinks, Windows
junctions or reparse points. Quarantine moves entries on the same volume only
and never copies user data across devices.
"""
from __future__ import annotations

import errno
import json
import os
import secrets
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

__all__ = [
    "atomic_write_json",
    "is_reparse_point",
    "last_write_seconds",
    "path_size_bytes",
    "quarantine_paths",
    "remove_path_safely",
    "safe_tree",
]


class _QuarantineCrossDeviceError(Exception):
    """Internal marker for EXDEV during a quarantine move."""


def _is_reparse_info(info: os.stat_result | Any) -> bool:
    mode = int(getattr(info, "st_mode", 0) or 0)
    if stat.S_ISLNK(mode):
        return True
    attributes = int(getattr(info, "st_file_attributes", 0) or 0)
    return bool(attributes & 0x400)


def is_reparse_point(path: Path) -> bool:
    """Return whether ``path`` is a symlink, Windows junction or reparse point."""
    try:
        target = Path(path)
        if target.is_symlink():
            return True
        is_junction = getattr(target, "is_junction", None)
        if callable(is_junction) and bool(is_junction()):
            return True
        attributes = int(getattr(target.lstat(), "st_file_attributes", 0) or 0)
        return bool(attributes & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return False


def path_size_bytes(path: Path, *, max_entries: int = 50000) -> int:
    """Sum regular-file bytes below ``path`` without following links.

    Returns ``0`` for a missing path. Raises ``ValueError("scan_budget_exceeded")``
    when the scan visits more than ``max_entries`` entries. Reparse points and
    special files are skipped without traversal.
    """
    target = Path(path)
    visited = 0

    def _size(current: Path) -> int:
        nonlocal visited
        if is_reparse_point(current):
            return 0
        try:
            info = current.lstat()
        except FileNotFoundError:
            return 0
        except OSError:
            return 0
        if stat.S_ISREG(info.st_mode):
            return int(info.st_size)
        if not stat.S_ISDIR(info.st_mode):
            return 0
        total = 0
        try:
            iterator = os.scandir(current)
        except OSError:
            return 0
        with iterator:
            for entry in iterator:
                visited += 1
                if visited > max_entries:
                    raise ValueError("scan_budget_exceeded")
                try:
                    child_info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if _is_reparse_info(child_info):
                    continue
                if stat.S_ISDIR(child_info.st_mode):
                    total += _size(Path(entry.path))
                elif stat.S_ISREG(child_info.st_mode):
                    total += int(child_info.st_size)
        return total

    return _size(target)


def last_write_seconds(path: Path) -> float:
    """Return the newest file mtime below ``path`` or the path's own mtime."""
    target = Path(path)
    try:
        info = target.lstat()
    except OSError:
        return 0.0
    if _is_reparse_info(info) or stat.S_ISREG(info.st_mode):
        return float(info.st_mtime)
    if not stat.S_ISDIR(info.st_mode):
        return 0.0
    latest: float | None = None
    stack = [target]
    while stack:
        current = stack.pop()
        try:
            iterator = os.scandir(current)
        except OSError:
            continue
        with iterator:
            for entry in iterator:
                try:
                    child_info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if _is_reparse_info(child_info):
                    continue
                if stat.S_ISDIR(child_info.st_mode):
                    stack.append(Path(entry.path))
                elif stat.S_ISREG(child_info.st_mode):
                    value = float(child_info.st_mtime)
                    if latest is None or value > latest:
                        latest = value
    if latest is None:
        return float(info.st_mtime)
    return latest


def safe_tree(root: Path) -> list[tuple[Path, int, int, int]]:
    """Validate a regular tree and return ``(path, size, mtime_ns, inode)`` rows.

    Mirrors ``task_cleanup._safe_tree``: links/junctions, path aliases,
    hardlinked files and special files are refused instead of traversed.
    """
    root = Path(root).absolute()
    for ancestor in (root, *root.parents):
        if is_reparse_point(ancestor):
            raise ValueError("unsafe_resource_link")
    if root.resolve() != root:
        raise ValueError("unsafe_resource_path")
    if not root.exists():
        return []
    result: list[tuple[Path, int, int, int]] = []
    if root.is_file():
        info = root.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise ValueError("unsafe_resource_type")
        return [(root, info.st_size, info.st_mtime_ns, info.st_ino)]
    root_info = root.lstat()
    if not stat.S_ISDIR(root_info.st_mode):
        raise ValueError("unsafe_resource_type")
    for entry in sorted(root.iterdir()):
        if is_reparse_point(entry):
            raise ValueError("unsafe_resource_link")
        if entry.is_dir():
            result.extend(safe_tree(entry))
        elif entry.is_file():
            info = entry.lstat()
            if info.st_nlink > 1:
                raise ValueError("shared_resource_hardlink")
            result.append((entry, info.st_size, info.st_mtime_ns, info.st_ino))
        else:
            raise ValueError("unsafe_resource_type")
    return result


def remove_path_safely(path: Path) -> int:
    """Remove one file or directory tree after ``safe_tree`` validation."""
    target = Path(path)
    tree = safe_tree(target)
    if not target.exists():
        return 0
    if is_reparse_point(target):
        raise ValueError("unsafe_resource_link")
    if target.is_file():
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise ValueError("unsafe_resource_type")
        size = int(info.st_size)
        target.unlink()
        return size
    if not target.is_dir():
        raise ValueError("unsafe_resource_type")

    def _remove_dir(directory: Path) -> int:
        total = 0
        for entry in sorted(directory.iterdir()):
            if is_reparse_point(entry):
                raise ValueError("unsafe_resource_link")
            info = entry.lstat()
            if stat.S_ISDIR(info.st_mode):
                total += _remove_dir(entry)
                entry.rmdir()
            elif stat.S_ISREG(info.st_mode):
                if info.st_nlink > 1:
                    raise ValueError("shared_resource_hardlink")
                total += int(info.st_size)
                entry.unlink()
            else:
                raise ValueError("unsafe_resource_type")
        return total

    del tree
    total = _remove_dir(target)
    target.rmdir()
    return total


def atomic_write_json(path: Path, payload: dict) -> None:
    """Atomically write UTF-8 canonical JSON (sorted keys, compact separators)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, sort_keys=True, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _iso_utc(timestamp: float) -> str:
    return datetime.fromtimestamp(float(timestamp), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_cross_device_error(error: OSError) -> bool:
    if getattr(error, "errno", None) == errno.EXDEV:
        return True
    return getattr(error, "winerror", None) == 17  # ERROR_NOT_SAME_DEVICE


def _overlaps(first: Path, second: Path) -> bool:
    first_text = os.path.normcase(str(first))
    second_text = os.path.normcase(str(second))
    try:
        common = os.path.commonpath([first_text, second_text])
    except ValueError:
        return False
    return common == first_text or common == second_text


def quarantine_paths(
    *,
    quarantine_root: Path,
    source_category: str,
    paths: list[Path],
    total_bytes: int,
    now: float,
    retention_days: int,
    description: str,
) -> dict:
    """Move verified sources into a same-volume quarantine with a manifest.

    The manifest is written as ``quarantining`` before any rename and updated
    to ``quarantined`` only after every source moved. Failures roll back moved
    items and never copy across devices.
    """
    qroot = Path(quarantine_root)
    sources = [Path(item) for item in paths]
    if not sources:
        raise ValueError("quarantine_empty_sources")
    if type(retention_days) is not int or retention_days < 0:
        raise ValueError("invalid_retention_days")
    now_value = float(now)
    if is_reparse_point(qroot):
        raise ValueError("unsafe_resource_link")
    try:
        qroot_abs = qroot.resolve(strict=False)
    except OSError:
        qroot_abs = qroot.absolute()

    validated: list[tuple[Path, str, int, str]] = []
    resolved_sources: list[Path] = []
    seen: set[str] = set()
    for raw in sources:
        source = Path(raw)
        source_abs = source.absolute()
        tree = safe_tree(source)
        if not source_abs.exists():
            raise FileNotFoundError(str(source_abs))
        try:
            resolved_source = source_abs.resolve()
        except OSError as exc:
            raise ValueError("unsafe_resource_path") from exc
        key = os.path.normcase(str(resolved_source))
        if key in seen:
            raise ValueError("duplicate_quarantine_source")
        seen.add(key)
        for other in resolved_sources:
            if _overlaps(resolved_source, other):
                raise ValueError("unsafe_resource_path")
        if _overlaps(resolved_source, qroot_abs):
            raise ValueError("unsafe_resource_path")
        resolved_sources.append(resolved_source)
        name = source_abs.name
        if not name or name in {".", ".."}:
            raise ValueError("invalid_source_name")
        size = sum(int(item[1]) for item in tree)
        validated.append((source_abs, name, size, str(source_abs)))

    description_text = str(description if description is not None else "")[:200]
    expires_at = now_value + int(retention_days) * 86400
    created_iso = _iso_utc(now_value)
    expires_iso = _iso_utc(expires_at)
    stamp = datetime.fromtimestamp(now_value, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    entry_id = f"q_{stamp}_{secrets.token_hex(6)}"
    entry_dir = qroot / entry_id
    if entry_dir.exists() or entry_dir.is_symlink():
        raise ValueError("quarantine_target_exists")
    payload_dir = entry_dir / "payload"
    manifest_path = entry_dir / "manifest.json"

    items = []
    move_pairs: list[tuple[Path, Path]] = []
    for index, (source, name, size, original) in enumerate(validated):
        payload_name = f"item-{index}-{name}"
        items.append(
            {
                "name": name,
                "payloadName": payload_name,
                "sizeBytes": int(size),
                "originalPath": original,
            }
        )
        move_pairs.append((source, payload_dir / payload_name))

    manifest: dict[str, Any] = {
        "schemaVersion": 1,
        "entryId": entry_id,
        "sourceCategory": str(source_category),
        "createdAt": created_iso,
        "expiresAt": expires_iso,
        "retentionDays": int(retention_days),
        "totalBytes": int(total_bytes),
        "description": description_text,
        "status": "quarantining",
        "sourceLabel": "; ".join(item["name"] for item in items)[:200],
        "items": items,
    }

    moved: list[tuple[Path, Path]] = []
    created_here = False

    def _rollback() -> bool:
        all_restored = True
        for source, destination in reversed(moved):
            try:
                if source.exists() or source.is_symlink():
                    all_restored = False
                    continue
                if not destination.exists() and not destination.is_symlink():
                    all_restored = False
                    continue
                os.rename(destination, source)
            except OSError:
                all_restored = False
        return all_restored

    try:
        qroot.mkdir(parents=True, exist_ok=True)
        try:
            entry_dir.mkdir(exist_ok=False)
        except FileExistsError as exc:
            raise ValueError("quarantine_target_exists") from exc
        created_here = True
        payload_dir.mkdir()
        atomic_write_json(manifest_path, manifest)
        for source, destination in move_pairs:
            if destination.exists() or destination.is_symlink():
                raise ValueError("quarantine_target_exists")
            if is_reparse_point(source):
                raise ValueError("unsafe_resource_link")
            if not source.exists() and not source.is_symlink():
                raise FileNotFoundError(str(source))
            try:
                os.rename(source, destination)
            except OSError as exc:
                if _is_cross_device_error(exc):
                    raise _QuarantineCrossDeviceError() from exc
                raise
            moved.append((source, destination))
        manifest["status"] = "quarantined"
        atomic_write_json(manifest_path, manifest)
    except BaseException as exc:
        restored = _rollback()
        if created_here:
            try:
                if restored:
                    try:
                        remove_path_safely(entry_dir)
                    except (OSError, ValueError):
                        manifest["status"] = "failed"
                        try:
                            atomic_write_json(manifest_path, manifest)
                        except OSError:
                            pass
                elif entry_dir.exists() and not is_reparse_point(entry_dir):
                    manifest["status"] = "failed"
                    try:
                        atomic_write_json(manifest_path, manifest)
                    except OSError:
                        pass
            except OSError:
                pass
        if isinstance(exc, _QuarantineCrossDeviceError):
            raise ValueError("quarantine_cross_device") from exc
        raise

    return {
        "quarantineId": entry_id,
        "bytes": int(total_bytes),
        "entryDir": str(entry_dir),
        "expiresAt": expires_iso,
        "retentionDays": int(retention_days),
    }
