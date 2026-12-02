"""Bounded, versioned Python metadata index shared by codebase map consumers.

Only derived metadata is retained, never source text or AST trees. Stat checks
keep edits, atomic replacements and deletions visible without reparsing unchanged
files. The lock coalesces concurrent reads of an uncached file.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import stat
import sys
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

import vibelution_storage
from core.infrastructure.atomic_io import atomic_write_json

_MAX_ENTRIES = 8192
_SNAPSHOT_MAX_BYTES = 8 * 1024 * 1024
# Bump with changes to the on-disk format or to the AST metadata extractor.
_SNAPSHOT_SCHEMA = 1
_PYTHON_VERSION = f"{sys.implementation.name}-{sys.version.split()[0]}"
_COUNT_FIELDS = ("line_count", "n_classes", "n_tests")
_INFO_FIELDS = {*_COUNT_FIELDS, "docstring", "imports"}
_MAX_FILE_SIZE = (1 << 63) - 1

_FileEntry = tuple[tuple[int, ...], dict | None]
_cache: OrderedDict[str, _FileEntry] = OrderedDict()
_lock = threading.Lock()


@dataclass
class _Snapshot:
    root: Path
    identity: str
    path: Path
    versions: dict[str, tuple[int, ...]] = field(default_factory=dict)
    evaluated_versions: dict[str, tuple[int, ...]] | None = None


# Map builds serialize snapshot reads and writes. Keep one checkout hydrated
# per process; the per-file cache is independently bounded and synchronized.
_snapshot: _Snapshot | None = None


def _cache_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _read_snapshot(snapshot: _Snapshot) -> dict[str, _FileEntry]:
    try:
        file_stat = snapshot.path.lstat()
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_size > _SNAPSHOT_MAX_BYTES:
            return {}
        with snapshot.path.open("rb") as handle:
            data = handle.read(_SNAPSHOT_MAX_BYTES + 1)
        if len(data) > _SNAPSHOT_MAX_BYTES:
            return {}
        payload = json.loads(data)
        if (
            not isinstance(payload, dict)
            or payload.keys() != {"schema", "python", "root", "entries"}
            or type(payload["schema"]) is not int
            or payload["schema"] != _SNAPSHOT_SCHEMA
            or payload["python"] != _PYTHON_VERSION
            or payload["root"] != snapshot.identity
            or not isinstance(payload["entries"], dict)
            or len(payload["entries"]) > _MAX_ENTRIES
        ):
            return {}
        entries = {}
        for name, entry in payload["entries"].items():
            if (
                not name.endswith(".py")
                or any(char in name for char in ("\\", ":", "\0"))
                or any(part in ("", ".", "..") for part in name.split("/"))
                or not isinstance(entry, list)
                or len(entry) != 2
                or not isinstance(entry[0], list)
                or len(entry[0]) != 5
                or any(type(value) is not int for value in entry[0])
                or not 0 <= entry[0][2] <= _MAX_FILE_SIZE
                or not _valid_metadata(entry[1], entry[0][2])
            ):
                return {}
            entries[name] = (tuple(entry[0]), entry[1])
        return entries
    except (OSError, ValueError, RecursionError):
        return {}


def _valid_metadata(info: object, source_size: int) -> bool:
    if info is None:
        return True
    return (
        isinstance(info, dict)
        and info.keys() == _INFO_FIELDS
        and all(type(info[key]) is int and 0 <= info[key] <= source_size for key in _COUNT_FIELDS)
        and isinstance(info["docstring"], str)
        and "\n" not in info["docstring"]
        and isinstance(info["imports"], list)
        and all(
            isinstance(module, str)
            and module.startswith(("core", "tools", "config"))
            and all(part.isidentifier() for part in module.split("."))
            for module in info["imports"]
        )
    )


def _safe_snapshot_files(root: Path, files: list[Path]) -> set[Path]:
    """Check physical containment, resolving each directory only once."""
    safe = set()
    contained_dirs: dict[Path, bool] = {}
    for path in files:
        parent = path.parent
        if parent not in contained_dirs:
            try:
                contained_dirs[parent] = parent.resolve(strict=True).is_relative_to(root)
            except (OSError, ValueError, RuntimeError):
                contained_dirs[parent] = False
        if contained_dirs[parent]:
            try:
                # Opt out of persisting symbolic links; in-memory parsing
                # retains its existing behavior for those paths.
                if stat.S_ISREG(path.lstat().st_mode):
                    safe.add(path)
            except OSError:
                pass
    return safe


def load_python_snapshot(project_root: Path, files: list[Path]) -> _Snapshot | None:
    """Seed the process cache once from paths selected by the map's own scan."""
    global _snapshot
    try:
        root = project_root.resolve()
        if _snapshot is not None and _snapshot.root == root:
            return _snapshot
        identity = _cache_key(root)
        root_hash = hashlib.sha256(os.fsencode(identity)).hexdigest()
        cache_dir = vibelution_storage.resolve_project_cache_home(root) / "codebase-file-index"
        path = cache_dir / f"v{_SNAPSHOT_SCHEMA}-{_PYTHON_VERSION}-{root_hash}.json"
    except (OSError, ValueError, RuntimeError):
        return None

    snapshot = _Snapshot(root, identity, path)
    entries = _read_snapshot(snapshot)
    snapshot.versions = {name: entry[0] for name, entry in entries.items()}
    if entries:
        matched = [(file, entries.get(file.relative_to(project_root).as_posix())) for file in files]
        safe = _safe_snapshot_files(root, [file for file, entry in matched if entry is not None])
        seeds = [(_cache_key(file), entry) for file, entry in matched if file in safe]
        with _lock:
            for key, (version, info) in seeds:
                if key not in _cache:
                    _remember(key, version, info)
    _snapshot = snapshot
    return snapshot


def save_python_snapshot(snapshot: _Snapshot | None, project_root: Path, files: list[Path]) -> None:
    """Publish changed derived metadata in one best-effort atomic write."""
    if snapshot is None:
        return
    candidates = [(file.relative_to(project_root).as_posix(), _cache_key(file), file) for file in files]
    with _lock:
        cached = [(name, file, _cache[key]) for name, key, file in candidates if key in _cache]

    candidate_versions = {name: entry[0] for name, _, entry in cached}
    if candidate_versions == snapshot.evaluated_versions:
        return
    # A stable excluded entry or failed write should not repeat the same
    # filesystem and serialization work on every new task view.
    snapshot.evaluated_versions = candidate_versions
    if candidate_versions == snapshot.versions:
        return
    entries = {}
    try:
        payload = {
            "schema": _SNAPSHOT_SCHEMA,
            "python": _PYTHON_VERSION,
            "root": snapshot.identity,
            "entries": entries,
        }
        # The atomic writer uses the same JSON settings. Measure the envelope
        # and each entry before adding it, keeping even serialization bounded.
        size = len(json.dumps(payload))
        safe = _safe_snapshot_files(snapshot.root, [file for _, file, _ in cached])
        for name, file, entry in cached:
            if file not in safe:
                continue
            info = entry[1]
            # One non-BMP character can expand to twelve ASCII bytes.
            if info is not None and (
                len(info["docstring"]) + sum(map(len, info["imports"])) > _SNAPSHOT_MAX_BYTES // 12
            ):
                continue
            entry_size = len(json.dumps({name: entry})) + (0 if not entries else 2) - 2
            if size + entry_size > _SNAPSHOT_MAX_BYTES:
                continue
            size += entry_size
            entries[name] = entry
        versions = {name: entry[0] for name, entry in entries.items()}
        if versions == snapshot.versions:
            return
        atomic_write_json(
            snapshot.path,
            payload,
            indent=None,
            ensure_ascii=True,
            ensure_fsync=False,
            retry_timeout_seconds=0,
            lock_timeout_seconds=0.05,
            strict_replace=True,
        )
        snapshot.versions = versions
    except (OSError, ValueError, RuntimeError):
        pass


def file_version(path: Path) -> tuple[int, ...] | None:
    try:
        stat = path.stat()
        return (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_dev, stat.st_ino)
    except OSError:
        return None


def _copy_metadata(info: dict | None) -> dict | None:
    return {**info, "imports": list(info["imports"])} if info is not None else None


def _remember(key: str, version: tuple[int, ...], info: dict | None) -> None:
    _cache[key] = (version, info)
    while len(_cache) > _MAX_ENTRIES:
        _cache.popitem(last=False)


def scan_python_file(path: Path) -> dict | None:
    key = _cache_key(path)
    with _lock:
        version = file_version(path)
        if version is None:
            _cache.pop(key, None)
            return None
        cached = _cache.get(key)
        if cached is not None and cached[0] == version:
            _cache.move_to_end(key)
            return _copy_metadata(cached[1])
        _cache.pop(key, None)
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
            doc = ast.get_docstring(tree)
            imports: list[str] = []
            classes = functions = methods = 0
            for node in ast.iter_child_nodes(tree):
                if isinstance(node, ast.ClassDef):
                    classes += 1
                    methods += sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) for n in node.body)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    functions += 1
                if isinstance(node, ast.Import):
                    imports.extend(alias.name for alias in node.names if alias.name.startswith(("core", "tools", "config")))
                elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(("core", "tools", "config")):
                    imports.append(node.module)
            info = {
                "line_count": len(source.splitlines()),
                "docstring": doc.split("\n")[0].strip() if doc else "",
                "imports": list(dict.fromkeys(imports)),
                "n_classes": classes,
                "n_tests": methods + functions,
            }
            # Do not publish metadata parsed while a writer changed this file.
            if file_version(path) != version:
                return None
            _remember(key, version, info)
            return _copy_metadata(info)
        except (SyntaxError, UnicodeError):
            # Malformed source is also versioned: fixtures should not be parsed
            # on every scoring pass; fixing the file invalidates this entry.
            if file_version(path) == version:
                _remember(key, version, None)
            return None
        except Exception:
            return None
