"""Content-addressed frontend build releases for local source workspaces.

``web/dist`` is retained as a compatibility fallback for packaged and older
workflows.  Source-workspace launchers publish verified builds below
``web/.vibelution-builds`` and atomically switch a small active-release record.
This keeps a running backend from observing a half-written Vite output.
"""

from __future__ import annotations

import argparse
import contextvars
import errno
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Lock, Thread
from typing import Any

from core.infrastructure.owned_process import OwnedProcess
from core.infrastructure.process_liveness import is_pid_alive
from core.runtime_manager.process_identity import inspect_process_identity
from vibelution_storage import (
    ProjectStorageMigrationStateError,
    resolve_project_runtime_home,
)

BUILD_SCHEMA_VERSION = 2
RELEASES_DIR_NAME = ".vibelution-builds"
ACTIVE_RELEASE_NAME = "active.json"
LOCK_DIR_NAME = "frontend-build.lockdir"
# One-shot handoff for the shell refresh helper. After the old window exits the
# replacement shell may serve the release that was prepared before the switch
# even if HEAD advanced during those few seconds. The pin never authorizes a
# different release and expires quickly, so ordinary restarts keep rebuilding.
FRONTEND_BUILD_PIN_ENV = "VIBELUTION_FRONTEND_BUILD_PIN"
FRONTEND_BUILD_PIN_EXPIRES_ENV = "VIBELUTION_FRONTEND_BUILD_PIN_EXPIRES_AT"
FRONTEND_BUILD_PIN_MAX_AGE_SECONDS = 300.0
FRONTEND_BUILD_PIN_MARKER_NAME = "frontend-build-pin.used"
# A concurrent task can touch web/ while a release builds. One bounded retry
# re-inspects the settled sources instead of failing the whole restart.
FRONTEND_BUILD_INPUT_RETRY_LIMIT = 2
LOCK_INITIALIZATION_GRACE_SECONDS = 5.0
# BuildKey fingerprint surface. Everything the production build consumes must
# be listed here or under ``_BUILD_INPUT_DIRS``; a consumed-but-unlisted input
# lets an edit leave the BuildKey unchanged, so the stale active release is
# judged "current" and the rebuild is skipped (the launcher then serves the old
# release indefinitely because frontend-only staleness is advisory).
#
# Scan version 2 (2026-11) widened the surface: ``scripts/`` (the ``npm run
# build`` entry ``parallelBuild.mjs`` and its siblings), ``probes/`` (consumed
# by ``vite.config.ts`` when ``VIBELUTION_PROBE_BUILD=1``),
# ``vite.config.node-shims.d.ts`` (``tsc -b`` via ``tsconfig.node.json``), and
# every local path ``vite.config.ts`` references (alias targets and
# ``resolve(webRoot, ...)`` / ``new URL("./...", import.meta.url)`` entries).
# Backward compatibility: a scan-version change alters every BuildKey, so the
# first ensure after upgrading judges the existing active release stale and
# performs one full rebuild. That single rebuild is intended; the contended
# reuse path (``_current_release_during_build_contention``) sees the same key
# mismatch and falls back to the locked path instead of reusing the old release.
_PRODUCTION_INPUT_SCAN_VERSION = 2
_BUILD_INPUT_DIRS = ("src", "public", "scripts", "probes")
_BUILD_INPUT_FILES = (
    "index.html",
    "package.json",
    "package-lock.json",
    "tsconfig.json",
    "tsconfig.app.json",
    "tsconfig.node.json",
    "vite.config.ts",
    "vite.config.node-shims.d.ts",
    ".env",
    ".env.local",
    ".env.production",
    ".env.production.local",
)
_VITE_CONFIG_NAME = "vite.config.ts"
# Local-path references inside vite.config.ts. Only string literals are
# followed: ``resolve(webRoot, "a", "b")`` joins its literal segments and
# ``new URL("./x", import.meta.url)`` keeps the relative target. Each resolves
# against the frontend root; targets outside it are not fingerprinted because
# the scan boundary (``_scan_production_inputs``) rejects them.
_VITE_CONFIG_RESOLVE_PATTERN = re.compile(
    r"resolve\(\s*webRoot\s*((?:,\s*[\"'][^\"']+[\"']\s*)+)\)"
)
_VITE_CONFIG_URL_PATTERN = re.compile(
    r"new\s+URL\(\s*[\"'](\.{1,2}/[^\"']+)[\"']\s*,\s*import\.meta\.url\s*\)"
)
_VITE_CONFIG_LITERAL_PATTERN = re.compile(r"[\"']([^\"']+)[\"']")
_BUILD_ENV_NAMES = ("VIBELUTION_PROBE_BUILD", "NODE_ENV")
_VITE_ENV_PREFIX = "VITE_"
_AUDIT_INPUT_NAMES = frozenset(("sourceCommit", "frontendTree"))
_TRANSIENT_INPUT_NAMES = frozenset(("productionInputStateDigest",))
# Toolchain patches are not part of a build's identity. Only the major version
# of node/npm is a real bundle-affecting input: a patch upgrade (24.15.0 ->
# 24.18.0, npm 11.12.1 -> 11.16.0) produces the same bytes, but keying on the
# full version strands every previously published release as permanently
# stale, so inspection reports "frontend_source_stale" on a source tree that
# never changed and the refresh loop can never converge. Major bumps still
# rebuild because they can change the emitted bundle.
_TOOLCHAIN_KEY_INPUT_NAMES = ("nodeVersion", "packageManagerVersion")
_TOOLCHAIN_KEY_VERSION_PATTERN = re.compile(r"^[vV]?(\d+)")
FRONTEND_PACKAGE_MANAGER_ENV = "VIBELUTION_FRONTEND_PM"
FRONTEND_RELEASE_RETENTION_SECONDS = 7 * 24 * 60 * 60
FRONTEND_STAGE_RETENTION_SECONDS = 60 * 60
FRONTEND_RELEASE_KEEP_COUNT = 5
SERVING_FRONTEND_LEASES_DIR_NAME = "serving-frontend-leases"
SERVING_FRONTEND_LEASE_SCHEMA_VERSION = 1
FRONTEND_PUBLISH_RETRY_TIMEOUT_SECONDS = 5.0
STORAGE_GC_STATE_RELATIVE = Path(".runtime") / "launcher" / "storage-gc-state.json"
FRONTEND_RELEASE_GC_MIN_INTERVAL_SECONDS = 60 * 60
DESKTOP_SHELL_BUILD_DIR_GC_MIN_INTERVAL_SECONDS = 10 * 60
_FRONTEND_PUBLISH_RETRY_INITIAL_DELAY_SECONDS = 0.05
_FRONTEND_PUBLISH_RETRY_MAX_DELAY_SECONDS = 0.25
FRONTEND_BUILD_TIMEOUT_SECONDS = 540.0
FRONTEND_BUILD_CLEANUP_TIMEOUT_SECONDS = 15.0
FRONTEND_BUILD_OUTPUT_TAIL_BYTES = 256 * 1024
FRONTEND_BUILD_OUTPUT_JOIN_TIMEOUT_SECONDS = 2.0
_FRONTEND_TREE_CACHE_LIMIT = 64
_FRONTEND_TREE_CACHE_LOCK = Lock()
_FRONTEND_TREE_CACHE: dict[tuple[str, str], str] = {}
_PENDING_BUILD_CLEANUPS_LOCK = Lock()
_PENDING_BUILD_CLEANUPS: dict[str, dict[str, Any]] = {}
_FRONTEND_BUILD_DEADLINE: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "frontend_build_deadline", default=None
)
_FRONTEND_BUILD_TIMINGS: contextvars.ContextVar[dict[str, float] | None] = contextvars.ContextVar(
    "frontend_build_timings", default=None
)


def _record_build_phase(name: str, started: float) -> None:
    timings = _FRONTEND_BUILD_TIMINGS.get()
    if timings is not None:
        timings[name] = round(timings.get(name, 0.0) + (time.perf_counter() - started) * 1000.0, 1)


@contextmanager
def _build_phase(name: str) -> Iterator[None]:
    started = time.perf_counter()
    try:
        yield
    finally:
        _record_build_phase(name, started)


def frontend_releases_dir(project_root: Path | str) -> Path:
    return Path(project_root) / "web" / RELEASES_DIR_NAME


def active_release_path(project_root: Path | str) -> Path:
    return frontend_releases_dir(project_root) / ACTIVE_RELEASE_NAME


def frontend_build_lock_path(project_root: Path | str) -> Path:
    return frontend_releases_dir(project_root) / LOCK_DIR_NAME


def frontend_build_pin_marker_path(project_root: Path | str) -> Path:
    """Marker proving the update handoff pin has already been consumed."""

    return Path(project_root) / ".runtime" / "tmp" / FRONTEND_BUILD_PIN_MARKER_NAME


def serving_frontend_leases_dir(project_root: Path | str) -> Path:
    """Governed lease write path under the active project runtime home.

    Identity-less or pre-governance instances resolve to checkout ``.runtime``
    because the shared storage resolver owns that fallback.  A present-but-
    invalid migration marker raises ``ProjectStorageMigrationStateError`` so
    lease writes fail closed instead of bypassing the boundary.
    """
    return resolve_project_runtime_home(project_root) / SERVING_FRONTEND_LEASES_DIR_NAME


def serving_frontend_leases_read_dirs(project_root: Path | str) -> list[Path]:
    """Lease directories to scan: governed first, plus pre-migration fallback."""
    try:
        governed = [resolve_project_runtime_home(project_root) / SERVING_FRONTEND_LEASES_DIR_NAME]
    except ProjectStorageMigrationStateError:
        # Fail-closed marker boundary: do not route this read to checkout
        # storage either; the caller's "unknown" handling stays conservative.
        return []
    dirs = list(governed)
    # Resolve both sides so Windows short-path aliases (ADMINI~1 vs the long
    # user directory) cannot report the same physical directory as two homes.
    legacy = Path(project_root).resolve() / ".runtime" / SERVING_FRONTEND_LEASES_DIR_NAME
    if os.path.normcase(str(legacy)) != os.path.normcase(str(Path(dirs[0]).resolve())):
        dirs.append(legacy)
    return dirs


def serving_frontend_lease_path(
    project_root: Path | str,
    *,
    pid: int,
    create_time: float,
) -> Path:
    # The stable identity is part of the filename so a reused PID cannot
    # overwrite a previous generation's lease.
    identity_key = f"{int(round(float(create_time) * 1000))}"
    return serving_frontend_leases_dir(project_root) / f"lease-{int(pid)}-{identity_key}.json"


def legacy_frontend_dist(project_root: Path | str) -> Path:
    return Path(project_root) / "web" / "dist"


def _validate_release_assets(path: Path) -> None:
    index = path / "index.html"
    if not index.is_file() or index.stat().st_size <= 0:
        raise RuntimeError("Frontend release did not produce a usable index.html.")
    content = index.read_text(encoding="utf-8", errors="replace")
    assets = re.findall(r"(?:src|href)=[\"']/assets/([^\"']+)[\"']", content)
    for asset in assets:
        candidate = path / "assets" / asset
        if not candidate.is_file():
            raise RuntimeError("Frontend release references a missing asset.")


def _is_complete_release(
    path: Path, *, build_key: str | None = None, allow_legacy_key: bool = False
) -> bool:
    try:
        _validate_release_assets(path)
        provenance = json.loads((path / ".vibelution-build.json").read_text(encoding="utf-8"))
    except (OSError, RuntimeError, ValueError, TypeError):
        return False
    if not isinstance(provenance, dict) or int(provenance.get("schemaVersion") or 0) != BUILD_SCHEMA_VERSION:
        return False
    if build_key is None:
        return True
    if str(provenance.get("buildKey") or "") == build_key:
        return True
    # Releases published before the toolchain-normalization policy carry a key
    # hashed over full node/npm versions. Re-hash their own recorded inputs so a
    # patch bump does not discard a byte-identical release; a genuine source or
    # major-toolchain change still fails here. Publishing keeps the strict
    # comparison: only inspection may admit a legacy key.
    return allow_legacy_key and release_build_key_matches(provenance, build_key)


def frontend_package_manager(package_manager: str | None = None) -> str:
    value = str(package_manager or os.environ.get(FRONTEND_PACKAGE_MANAGER_ENV) or "").strip().lower()
    return "bun" if value == "bun" else "npm"


_LOGGER = logging.getLogger(__name__)

SERVING_SOURCE_RELEASE = "release"
SERVING_SOURCE_LEGACY_DIST = "legacy-dist"
SERVING_SOURCE_MISSING = "missing"

# One warning per (checkout, reason). Serving is resolved on every shell mount,
# so an un-deduplicated warning would drown the log it is supposed to explain.
_SERVING_FALLBACKS_WARNED: set[tuple[str, str]] = set()
_SERVING_FALLBACKS_WARNED_LOCK = Lock()


def _warn_serving_fallback(root: Path, reason: str, dist: Path) -> None:
    key = (os.path.normcase(str(root)), reason)
    with _SERVING_FALLBACKS_WARNED_LOCK:
        if key in _SERVING_FALLBACKS_WARNED:
            return
        _SERVING_FALLBACKS_WARNED.add(key)
    _LOGGER.warning(
        "frontend serving resolved to %s (%s); rebuild or restart publishes a new active release",
        dist,
        reason,
    )


def _complete_release_candidates(releases: Path) -> list[Path]:
    """Structurally complete releases, newest first.

    Used only when the active pointer is unusable. Identity is checked against
    the recorded provenance by ``inspect_frontend_build``; this helper answers
    "which published bytes are still on disk", not "are they current".
    """

    if not releases.is_dir():
        return []
    candidates: list[Path] = []
    for child in releases.iterdir():
        if not child.is_dir() or not child.name.startswith("release-"):
            continue
        if _is_complete_release(child):
            candidates.append(child)
    def _mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0
    candidates.sort(key=_mtime, reverse=True)
    return candidates


def resolve_frontend_serving_target(project_root: Path | str) -> dict[str, Any]:
    """Resolve the directory this checkout actually serves, and why.

    The active pointer is authoritative. When it is missing, malformed, or
    names a release that no longer validates, the newest structurally complete
    release is served instead of silently dropping to the legacy ``web/dist``
    tree. A legacy fallback still happens when nothing was ever published, but
    it is reported through ``source``/``fallbackReason`` and logged once, so
    "the page did not update" stops being an unexplained observation.
    """

    root = Path(project_root)
    releases = frontend_releases_dir(root)
    pointer: dict[str, Any] = {}
    pointer_error = ""
    try:
        decoded = json.loads(active_release_path(root).read_text(encoding="utf-8"))
    except FileNotFoundError:
        decoded = None
        pointer_error = "active_release_missing"
    except (OSError, ValueError, TypeError):
        decoded = None
        pointer_error = "active_release_unreadable"
    if isinstance(decoded, dict):
        pointer = decoded
    elif not pointer_error:
        pointer_error = "active_release_unreadable"

    release_name = str(pointer.get("release") or "").strip()
    build_key = str(pointer.get("buildKey") or "").strip()
    published_at = pointer.get("publishedAt")

    def payload(
        dist: Path,
        *,
        source: str,
        fallback: str,
        name: str = "",
        key: str = "",
        published: object = None,
        recoverable: str = "",
    ) -> dict[str, Any]:
        numeric = float(published) if isinstance(published, (int, float)) else None
        return {
            "dist": str(dist),
            "source": source,
            "release": name,
            "buildKey": key,
            "publishedAt": numeric,
            "fallbackReason": fallback,
            "recoverableRelease": recoverable,
        }

    reason = pointer_error
    if release_name and Path(release_name).name == release_name and release_name.startswith("release-"):
        candidate = releases / release_name
        try:
            if (
                candidate.resolve().is_relative_to(releases.resolve())
                and _is_complete_release(candidate, build_key=build_key or None)
            ):
                return payload(
                    candidate,
                    source=SERVING_SOURCE_RELEASE,
                    fallback="",
                    name=release_name,
                    key=build_key,
                    published=published_at,
                )
        except OSError:
            pass
        reason = "active_release_invalid"

    # A structurally complete release may still be on disk while the pointer is
    # unusable. It is reported, never served implicitly: the active pointer
    # stays the only authority for what runs, so recovering the checkout is a
    # rebuild/restart (which republishes and rewrites the pointer), not a read
    # path that quietly adopts an unreferenced directory.
    recoverable = _complete_release_candidates(releases)

    legacy = legacy_frontend_dist(root)
    resolved_reason = reason or "no_published_release"
    if releases.is_dir() or pointer_error:
        _warn_serving_fallback(root, resolved_reason, legacy)
    return payload(
        legacy,
        source=SERVING_SOURCE_LEGACY_DIST if legacy.is_dir() else SERVING_SOURCE_MISSING,
        fallback=resolved_reason,
        recoverable=recoverable[0].name if recoverable else "",
    )


def resolve_active_frontend_dist(project_root: Path | str) -> Path:
    """Resolve the directory the workbench serves for this checkout.

    Pointer validation and the legacy fallback live in
    ``resolve_frontend_serving_target``; callers that need to know *why* this
    directory was chosen (and whether it is the compatibility tree) read that
    instead of re-deriving it from the path.
    """

    return Path(str(resolve_frontend_serving_target(project_root)["dist"]))


def _is_test_path(relative: Path) -> bool:
    parts = {part.lower() for part in relative.parts}
    name = relative.name.lower()
    return "__tests__" in parts or "__mocks__" in parts or name.endswith((".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx"))


def _vite_config_local_references(web_dir: Path) -> list[Path]:
    """Local paths ``vite.config.ts`` references through string literals.

    Returns lexical (unresolved) candidates below ``web_dir`` that exist on
    disk. Files are returned as-is; directories are expanded to their
    non-test files. Candidates already below a ``_BUILD_INPUT_DIRS`` root are
    skipped because the directory scan fingerprints them.
    """
    config = web_dir / _VITE_CONFIG_NAME
    try:
        text = config.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    relative_targets: list[str] = []
    for match in _VITE_CONFIG_RESOLVE_PATTERN.finditer(text):
        segments = _VITE_CONFIG_LITERAL_PATTERN.findall(match.group(1))
        if segments:
            relative_targets.append("/".join(segments))
    relative_targets.extend(_VITE_CONFIG_URL_PATTERN.findall(text))
    scanned_roots = tuple((web_dir / name) for name in _BUILD_INPUT_DIRS)
    web_depth = len(web_dir.parts)
    references: list[Path] = []
    seen: set[str] = set()
    for target in relative_targets:
        normalized = target.replace("\\", "/").strip()
        if not normalized or normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
            continue
        candidate = (web_dir / normalized)
        # Lexical containment only: resolution happens in the caller's scan so
        # link targets are judged by the same boundary as every other input.
        try:
            candidate_relative = candidate.relative_to(web_dir)
        except ValueError:
            continue
        if os.pardir in candidate_relative.parts:
            continue
        if any(candidate == root or root in candidate.parents for root in scanned_roots):
            continue
        key = candidate.as_posix().lower()
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_file():
            references.append(candidate)
        elif candidate.is_dir():
            references.extend(
                path for path in candidate.rglob("*")
                if path.is_file() and not _is_test_path(Path(*path.parts[web_depth:]))
            )
    return references


def _production_input_paths(web_dir: Path) -> list[Path]:
    paths: list[Path] = []
    for name in _BUILD_INPUT_DIRS:
        root = web_dir / name
        if root.is_dir():
            # walk uses directory entries to classify files. Prune test
            # subtrees before issuing any per-file stats on the startup path.
            for directory, dirs, files in os.walk(root):
                dirs[:] = [d for d in dirs if d.lower() not in {"__tests__", "__mocks__"}]
                parent = Path(directory)
                paths.extend(parent / file for file in files if not _is_test_path(Path(file)))
    paths.extend(_vite_config_local_references(web_dir))
    resolved_paths: set[Path] = set()
    resolved_parents: dict[Path, Path] = {}
    for path in paths:
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode) or (
            getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            if path.is_file():
                resolved_paths.add(path.resolve())
            continue
        if not stat.S_ISREG(metadata.st_mode):
            continue
        # walk yields the on-disk filename. Ordinary sibling files share the
        # same canonical parent, so resolve it once in this scan. Links and
        # Windows reparse points still need their complete target resolved.
        parent = resolved_parents.get(path.parent)
        if parent is None:
            parent = path.parent.resolve()
            resolved_parents[path.parent] = parent
        resolved_paths.add(parent / path.name)
    for relative in _BUILD_INPUT_FILES:
        candidate = web_dir / relative
        if candidate.is_file():
            # Explicit names may differ in casing on a case-insensitive FS.
            resolved_paths.add(candidate.resolve())
    return sorted(resolved_paths, key=lambda item: item.as_posix().lower())


def _scan_production_inputs(web_dir: Path) -> tuple[str, int, str]:
    """Read each build input once for both content and mutation fingerprints.

    The content digest determines the BuildKey.  The stat digest detects
    save-and-revert edits while a build is running, so keep sampling metadata
    after each file read and compare a fresh scan before publication.
    """

    source_digest = hashlib.sha256()
    state_digest = hashlib.sha256()
    input_count = 0
    resolved_web_dir = web_dir.resolve()
    for path in _production_input_paths(web_dir):
        relative_native = os.path.relpath(path, resolved_web_dir)
        if relative_native == os.pardir or relative_native.startswith(os.pardir + os.sep):
            raise ValueError(f"Build input is outside the frontend root: {path}")
        relative = relative_native.replace(os.sep, "/")
        relative_bytes = relative.encode("utf-8")
        source_digest.update(relative_bytes)
        source_digest.update(b"\0")
        source_digest.update(path.read_bytes())
        source_digest.update(b"\0")

        stat = path.stat()
        state_digest.update(relative_bytes)
        state_digest.update(b"\0")
        state_digest.update(str(stat.st_size).encode("ascii"))
        state_digest.update(b"\0")
        state_digest.update(str(stat.st_mtime_ns).encode("ascii"))
        state_digest.update(b"\0")
        input_count += 1
    return source_digest.hexdigest(), input_count, state_digest.hexdigest()


def _build_environment_inputs() -> dict[str, Any]:
    values = {name: str(os.environ.get(name) or "") for name in _BUILD_ENV_NAMES}
    values.update(
        {
            name: str(value)
            for name, value in os.environ.items()
            if name.startswith(_VITE_ENV_PREFIX)
        }
    )
    canonical = json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {"names": sorted(values), "digest": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}


def _run_version_command(command: list[str]) -> str:
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
            **_hidden_subprocess_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return "unavailable"
    if int(result.returncode or 0) != 0:
        return "unavailable"
    return str(result.stdout or result.stderr or "").strip() or "unavailable"


def _run_version(command: str) -> str:
    return _run_version_command([command, "--version"])


def _hidden_subprocess_kwargs() -> dict[str, object]:
    if os.name != "nt":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": subprocess.CREATE_NO_WINDOW, "startupinfo": startupinfo}


def _capture_git(root: Path, args: list[str]) -> str:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(root),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
            **_hidden_subprocess_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return str(result.stdout or "").strip() if int(result.returncode or 0) == 0 else ""


def _frontend_tree_for_commit(root: Path, commit: str) -> str:
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
        return _capture_git(root, ["rev-parse", "HEAD:web"])
    key = (str(root.resolve()), commit)
    with _FRONTEND_TREE_CACHE_LOCK:
        cached = _FRONTEND_TREE_CACHE.get(key)
    if cached is not None:
        return cached
    # A Git object ID pins immutable contents. Never cache HEAD, failures, or
    # working-tree fingerprints, and do not hold the lock while running Git.
    tree = _capture_git(root, ["rev-parse", f"{commit}:web"])
    if re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", tree):
        with _FRONTEND_TREE_CACHE_LOCK:
            _FRONTEND_TREE_CACHE[key] = tree
            if len(_FRONTEND_TREE_CACHE) > _FRONTEND_TREE_CACHE_LIMIT:
                _FRONTEND_TREE_CACHE.pop(next(iter(_FRONTEND_TREE_CACHE)))
    return tree


def _git_audit_inputs(root: Path) -> dict[str, str]:
    commit = _capture_git(root, ["rev-parse", "HEAD"])
    return {"sourceCommit": commit, "frontendTree": _frontend_tree_for_commit(root, commit)}


def _toolchain_versions(command: str, manager: str) -> tuple[str, str]:
    with _build_phase("toolchainMs"):
        node_version = _run_version(command)
        if manager == "bun":
            manager_version = _run_version("bun")
        else:
            try:
                manager_version = _npm_package_version(command)
            except RuntimeError:
                manager_version = "unavailable"
    return node_version, manager_version


def _npm_package_version(node_command: str) -> str:
    """Read npm's own version source without starting its command runtime."""
    npm_cli = _npm_cli(node_command)
    try:
        metadata_path = Path(npm_cli).resolve().parent.parent / "package.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        version = str(metadata.get("version") or "").strip() if isinstance(metadata, dict) else ""
        if (isinstance(metadata, dict) and metadata.get("name") == "npm"
            and re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?", version)):
            return version
    except (OSError, UnicodeError, ValueError):
        pass
    # Keep custom/incomplete installations on their existing selected entry.
    return _run_version_command([node_command, npm_cli, "--version"])


def build_inputs(project_root: Path | str, *, package_manager: str | None = None) -> dict[str, Any]:
    root = Path(project_root).resolve()
    web_dir = root / "web"
    manager = frontend_package_manager(package_manager)
    command = shutil.which("bun" if manager == "bun" else ("node.exe" if os.name == "nt" else "node")) or (
        "bun" if manager == "bun" else ("node.exe" if os.name == "nt" else "node")
    )
    # Git provenance is independent of the working-file/toolchain fingerprint.
    # Keep its dependent queries pinned to one commit. Toolchain probes are
    # independent too, so overlap both with the full uncached source scan.
    # Copy the timing context and join every worker on failures as well; none
    # may outlive the build lock or publication's final mutation check.
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="frontend-inspection") as inspection_pool:
        audit = inspection_pool.submit(_git_audit_inputs, root)
        versions = inspection_pool.submit(contextvars.copy_context().run, _toolchain_versions, command, manager)
        with _build_phase("sourceScanMs"):
            source_digest, input_count, input_state_digest = _scan_production_inputs(web_dir)
        node_version, manager_version = versions.result()
        with _build_phase("gitAuditWaitMs"):
            git_inputs = audit.result()
    return {
        "productionInputScanVersion": _PRODUCTION_INPUT_SCAN_VERSION,
        "productionInputDigest": source_digest,
        "productionInputCount": input_count,
        "productionInputStateDigest": input_state_digest,
        "nodeVersion": node_version,
        "packageManager": manager,
        "buildCommand": (
            "bun x tsc -b && bun x vite build --config vite.config.ts --outDir <staging>"
            if manager == "bun"
            else "node tsc -b && node vite build --config vite.config.ts --outDir <staging>"
        ),
        "environment": _build_environment_inputs(),
        **git_inputs,
        "packageManagerVersion": manager_version,
    }


def _toolchain_key_version(value: Any) -> str:
    """Reduce a toolchain version probe to the major version used by the key.

    Values that are not recognisable versions (custom builds, ``unavailable``)
    stay verbatim so they still distinguish themselves instead of collapsing
    into one bucket.
    """

    text = str(value or "").strip()
    match = _TOOLCHAIN_KEY_VERSION_PATTERN.match(text)
    return f"v{int(match.group(1))}" if match is not None else text


def compute_build_key(inputs: dict[str, Any]) -> str:
    excluded = _AUDIT_INPUT_NAMES | _TRANSIENT_INPUT_NAMES
    key_inputs = {name: value for name, value in inputs.items() if name not in excluded}
    for name in _TOOLCHAIN_KEY_INPUT_NAMES:
        if name in key_inputs:
            key_inputs[name] = _toolchain_key_version(key_inputs[name])
    canonical = json.dumps(key_inputs, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def release_build_key_matches(provenance: dict[str, Any], build_key: str) -> bool:
    """Does a release/package provenance describe the build identified by key?

    Accepts both the current key and a key recorded before toolchain versions
    were normalized, by re-hashing the provenance's own build inputs.
    """

    if not isinstance(provenance, dict) or not build_key:
        return False
    if str(provenance.get("buildKey") or provenance.get("frontendBuildKey") or "") == build_key:
        return True
    recorded = provenance.get("buildInputs")
    if not isinstance(recorded, dict):
        return False
    return compute_build_key(recorded) == build_key


def package_build_key_matches(
    packaged: dict[str, Any], active: dict[str, Any], build_key: str
) -> bool:
    """Does a desktop package provenance describe the build identified by key?

    A package cut before toolchain normalization keeps the same legacy key as
    the release it was built from and stores no build inputs to re-hash, so
    agreement between the two records is the strongest statement its
    provenance can still make. The caller remains responsible for the byte
    level content/tree/commit proof.
    """

    if release_build_key_matches(packaged, build_key):
        return True
    if not isinstance(packaged, dict) or not isinstance(active, dict):
        return False
    active_key = str(active.get("buildKey") or "").strip()
    return bool(active_key) and str(packaged.get("frontendBuildKey") or "").strip() == active_key


def read_active_provenance(project_root: Path | str) -> dict[str, Any]:
    dist = resolve_active_frontend_dist(project_root)
    try:
        payload = json.loads((dist / ".vibelution-build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _consume_frontend_build_pin(project_root: Path | str, build_key: str) -> bool:
    """Allow exactly one startup preflight to use the handoff pin.

    A failed backend retry or a user restart inside the pin window must not
    keep serving the release prepared before the switch. The first consumer
    creates the marker; every later caller falls back to the normal build.
    """

    marker = frontend_build_pin_marker_path(project_root)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    except OSError:
        # An unwritable marker must not turn into an unbounded pin.
        return False
    try:
        os.write(descriptor, build_key.encode("utf-8"))
    finally:
        os.close(descriptor)
    return True


def pinned_frontend_release(project_root: Path | str) -> dict[str, Any] | None:
    """Return the active release named by a short-lived update handoff pin.

    The desktop shell refresh helper sets the pin right before it launches the
    replacement shell. Both startup preflight call sites then reuse the release
    that was already prepared instead of rebuilding it after the old window has
    gone away. The pin only matches an already-published, complete release and
    is consumed once, so a retried startup or a later manual restart rebuilds
    from current source instead of serving the pre-switch release again.
    """

    build_key = os.environ.get(FRONTEND_BUILD_PIN_ENV, "").strip()
    if not build_key:
        return None
    try:
        expires_at = float(os.environ.get(FRONTEND_BUILD_PIN_EXPIRES_ENV) or 0)
    except (TypeError, ValueError):
        expires_at = 0.0
    if expires_at <= 0 or time.time() > expires_at:
        return None
    root = Path(project_root)
    dist = resolve_active_frontend_dist(root)
    if not _is_complete_release(dist, build_key=build_key, allow_legacy_key=True):
        return None
    try:
        provenance = json.loads((dist / ".vibelution-build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(provenance, dict):
        return None
    if not _consume_frontend_build_pin(root, build_key):
        return None
    return {
        "current": True,
        "reason": "serving the frontend release prepared before the update switch",
        "buildKey": str(provenance.get("buildKey") or build_key).strip(),
        "buildInputs": {},
        "dist": str(dist),
        "provenance": provenance,
    }


def inspect_frontend_build(project_root: Path | str, *, package_manager: str | None = None) -> dict[str, Any]:
    inputs = build_inputs(project_root, package_manager=package_manager)
    key = compute_build_key(inputs)
    dist = resolve_active_frontend_dist(project_root)
    provenance = read_active_provenance(project_root)
    current = _is_complete_release(dist, build_key=key, allow_legacy_key=True)
    recorded_key = str(provenance.get("buildKey") or "").strip() if current else ""
    if recorded_key:
        # Report the identity the active release actually carries. A release
        # published before toolchain normalization keeps its legacy key in
        # ``.vibelution-build.json`` and in the active pointer, and every
        # consumer (desktop packaging, shell freshness, build identity) compares
        # against that same record. Handing out the freshly hashed key instead
        # would make a byte-identical, already-current release look like it was
        # swapped mid-build.
        key = recorded_key
    return {
        "current": current,
        "reason": "frontend build is current" if current else "frontend build key differs from active release",
        "buildKey": key,
        "buildInputs": inputs,
        "dist": str(dist),
        "provenance": provenance,
    }


def _pid_is_alive(pid: int) -> bool:
    """Report whether a build-lock holder pid still owns a live process.

    Delegates to the shared liveness probe: ``os.kill(pid, 0)`` cannot answer
    this on Windows because signal 0 maps to ``GenerateConsoleCtrlEvent`` and
    raises ``OSError`` (WinError 87/6) for dead and live pids alike inside the
    console-less runtime process.  The kernel32 implementation and its
    conservative ``ACCESS_DENIED`` handling live in
    :mod:`core.infrastructure.process_liveness`.
    """
    return is_pid_alive(pid)


def _release_build_lock(path: Path, token: str) -> bool:
    if not path.exists():
        return True
    try:
        holder = json.loads((path / "holder.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return False
    if not isinstance(holder, dict) or holder.get("token") != token:
        # The path no longer belongs to this build; never delete a replacement owner.
        return True
    try:
        shutil.rmtree(path)
    except OSError:
        return False
    return not path.exists()


@contextmanager
def frontend_build_lock(project_root: Path | str, *, timeout_seconds: float = 180.0) -> Iterator[dict[str, Any]]:
    path = frontend_build_lock_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    waited = False

    def claim_holder() -> dict[str, Any] | None:
        holder = {"pid": os.getpid(), "startedAt": time.time(), "token": uuid.uuid4().hex}
        staging = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            # POSIX rename() silently replaces an empty lockdir, which would
            # bypass the grace-period recovery for unfinished claims; treat an
            # existing lockdir as held, with rename() remaining the atomic
            # arbiter for genuine races between concurrent claimants.
            if path.exists():
                return None
            staging.mkdir()
            with (staging / "holder.json").open("x", encoding="utf-8") as handle:
                json.dump(holder, handle)
            try:
                # Publish only after the holder is complete.  A waiter can
                # observe either no lockdir or a fully described lockdir.
                staging.rename(path)
            except FileExistsError:
                return None
            except OSError as error:
                # POSIX rename() onto an existing non-empty lockdir reports
                # ENOTEMPTY instead of EEXIST; that is the same
                # "lockdir already published" race, so hand control to the
                # stale-holder recovery below instead of crashing waiters.
                if error.errno != errno.ENOTEMPTY:
                    raise
                return None
            return holder
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)

    def read_holder() -> dict[str, Any] | None:
        try:
            holder = json.loads((path / "holder.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        if not isinstance(holder, dict):
            return None
        try:
            holder_pid = int(holder.get("pid") or 0)
        except (TypeError, ValueError):
            return None
        if holder_pid <= 0:
            return None
        return holder

    owned_holder: dict[str, Any] | None = None

    while True:
        claimed = claim_holder()
        if claimed is not None:
            owned_holder = claimed
            break

        waited = True
        holder = read_holder()
        holder_pid = int(holder.get("pid") or 0) if holder else 0
        if holder_pid > 0 and not _pid_is_alive(holder_pid):
            try:
                shutil.rmtree(path)
            except OSError:
                pass
            else:
                continue
        if holder_pid <= 0:
            try:
                lock_age = max(0.0, time.time() - path.stat().st_mtime)
            except OSError:
                lock_age = 0.0
            if lock_age >= LOCK_INITIALIZATION_GRACE_SECONDS:
                try:
                    shutil.rmtree(path)
                except OSError:
                    pass
                else:
                    continue

        if time.monotonic() >= deadline:
            raise TimeoutError("Timed out waiting for the frontend build lock.")
        time.sleep(0.1)
    lock_state = {"waited": waited, "path": str(path), "token": owned_holder["token"]}
    try:
        yield lock_state
    finally:
        if not lock_state.get("_retain"):
            if not _release_build_lock(path, str(owned_holder["token"])):
                # Publication/reuse has already completed. Keep its result intact
                # and retry only this token-owned cleanup before the next build.
                _retain_pending_build_cleanup(
                    Path(project_root).resolve(),
                    lock_state,
                    stage=None,
                    owner=None,
                )


def create_staging_release(project_root: Path | str) -> Path:
    releases = frontend_releases_dir(project_root)
    releases.mkdir(parents=True, exist_ok=True)
    path = releases / f"stage-{uuid.uuid4().hex}"
    path.mkdir()
    return path


def _serving_frontend_release_leases(project_root: Path | str) -> dict[str, Any]:
    """Read all serving leases and verify their process identities.

    A single ``running-code-fingerprint.json`` cannot represent two isolated
    backends.  Newer processes write one identity-bound lease per generation
    under the governed runtime home.  Both lease directories (governed and the
    pre-governance checkout ``.runtime`` copy) are scanned, and both fingerprint
    copies are still inspected, so an older live process never becomes invisible
    to GC across the storage migration.  Unknown or mismatched identity is
    deliberately conservative: no release is deleted in that scan.
    """

    from core.web.services.code_freshness import running_code_fingerprint_read_paths

    root = Path(project_root).resolve()
    lease_paths: list[Path] = []
    for lease_dir in serving_frontend_leases_read_dirs(root):
        try:
            lease_paths.extend(path for path in lease_dir.iterdir() if path.is_file() and path.name.endswith(".json"))
        except OSError:
            pass
    # Fingerprints double as legacy-style leases but are never unlinked here:
    # freshness owns their lifecycle and a stale-but-dead snapshot is rewritten
    # by the next backend start anyway.
    protected_lease_keys: set[str] = set()
    for fingerprint_path in running_code_fingerprint_read_paths(root):
        if fingerprint_path.is_file():
            lease_paths.append(fingerprint_path)
            protected_lease_keys.add(str(fingerprint_path.resolve()).lower())

    releases: set[str] = set()
    unknown = False
    active: list[dict[str, Any]] = []
    stale: list[str] = []
    seen_paths: set[str] = set()
    for path in lease_paths:
        key = str(path.resolve()).lower()
        if key in seen_paths:
            continue
        seen_paths.add(key)
        is_protected_fingerprint = key in protected_lease_keys
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            unknown = True
            continue
        if not isinstance(payload, dict):
            unknown = True
            continue
        if not is_protected_fingerprint:
            try:
                lease_schema = int(payload.get("schemaVersion") or 0)
            except (TypeError, ValueError):
                lease_schema = 0
            if lease_schema != SERVING_FRONTEND_LEASE_SCHEMA_VERSION:
                unknown = True
                continue
        release = str(payload.get("servingFrontendRelease") or payload.get("release") or "").strip()
        try:
            pid = int(payload.get("pid") or 0)
            create_time = float(payload.get("createTime") or 0)
        except (TypeError, ValueError):
            pid = 0
            create_time = 0.0
        executable = str(payload.get("executable") or "").strip()
        if not release or pid <= 0 or create_time <= 0 or not executable:
            unknown = True
            continue
        identity = {"pid": pid, "createTime": create_time, "executable": executable}
        status = inspect_process_identity(identity)
        status_name = str(status.get("status") or "unknown")
        if status_name == "match":
            releases.add(release)
            active.append({"path": str(path), "release": release, "pid": pid})
            continue
        if status_name == "dead":
            stale.append(str(path))
            if not is_protected_fingerprint:
                try:
                    path.unlink()
                except OSError:
                    pass
            continue
        # PID reuse, permission errors and unavailable identity are all
        # ambiguous from GC's perspective. Keep every release this pass.
        unknown = True

    return {
        "releases": sorted(releases),
        "unknown": unknown,
        "active": active,
        "stale": stale,
    }


def gc_frontend_releases(
    project_root: Path | str,
    *,
    now: float | None = None,
    release_retention_seconds: float = FRONTEND_RELEASE_RETENTION_SECONDS,
    stage_retention_seconds: float = FRONTEND_STAGE_RETENTION_SECONDS,
    keep_release_count: int = FRONTEND_RELEASE_KEEP_COUNT,
) -> dict[str, Any]:
    """Bound frontend build storage without deleting a live serving release.

    ``active.json`` and the running backend fingerprint are both treated as
    leases.  A release is eligible only when it is old enough, outside the
    recent keep window, and not named by either lease.  Staging directories
    are disposable only after the grace period, so a concurrent build gets a
    full window to publish or clean itself up.
    """

    root = Path(project_root).resolve()
    releases_dir = frontend_releases_dir(root)
    if not releases_dir.is_dir():
        return {"removed": [], "skipped": [], "active": "", "serving": ""}
    current_time = time.time() if now is None else float(now)

    def safe_mtime_ns(path: Path) -> int:
        # A concurrent cleanup/build may remove an entry between directory
        # enumeration and sorting.  Treat that entry as oldest instead of
        # allowing a harmless GC race to fail the publish path.
        try:
            return int(path.stat().st_mtime_ns)
        except OSError:
            return -1

    active_release = ""
    try:
        pointer = json.loads(active_release_path(root).read_text(encoding="utf-8"))
        if isinstance(pointer, dict):
            active_release = str(pointer.get("release") or "").strip()
    except (OSError, ValueError, TypeError):
        pass
    serving_leases = _serving_frontend_release_leases(root)
    serving_releases = set(str(item).strip() for item in serving_leases.get("releases") or [] if str(item).strip())
    serving_release = sorted(serving_releases)[0] if serving_releases else ""

    try:
        release_children = list(releases_dir.iterdir())
    except OSError:
        return {"removed": [], "skipped": [], "active": active_release, "serving": serving_release}
    release_entries = sorted(
        (path for path in release_children if path.is_dir() and path.name.startswith("release-")),
        key=safe_mtime_ns,
        reverse=True,
    )
    # If any lease cannot be tied to a live process identity, preserve every
    # release for this scan.  A false negative here can break a backend that is
    # still serving an immutable directory, while retaining one extra release
    # is recoverable by the next verified GC pass.
    if bool(serving_leases.get("unknown")):
        return {
            "removed": [],
            "skipped": [path.name for path in release_entries],
            "active": active_release,
            "serving": serving_release,
            "servingReleases": sorted(serving_releases),
            "leaseStatus": "unknown",
            "servingLeases": serving_leases.get("active") or [],
        }
    keep_names = {name for name in ({active_release} | serving_releases) if name}
    keep_names.update(path.name for path in release_entries[: max(0, int(keep_release_count))])
    removed: list[str] = []
    skipped: list[str] = []
    for path in release_entries:
        if path.name in keep_names:
            skipped.append(path.name)
            continue
        try:
            age = max(0.0, current_time - path.stat().st_mtime)
        except OSError:
            skipped.append(path.name)
            continue
        if age < max(0.0, float(release_retention_seconds)):
            skipped.append(path.name)
            continue
        try:
            shutil.rmtree(path)
            removed.append(path.name)
        except OSError:
            skipped.append(path.name)

    stage_paths = sorted(
        (path for path in release_children if path.is_dir() and path.name.startswith("stage-")),
        key=lambda path: path.name,
    )
    for path in stage_paths:
        try:
            age = max(0.0, current_time - path.stat().st_mtime)
        except OSError:
            skipped.append(path.name)
            continue
        if age < max(0.0, float(stage_retention_seconds)):
            skipped.append(path.name)
            continue
        try:
            shutil.rmtree(path)
            removed.append(path.name)
        except OSError:
            skipped.append(path.name)
    return {
        "removed": removed,
        "skipped": skipped,
        "active": active_release,
        "serving": serving_release,
        "servingReleases": sorted(serving_releases),
        "leaseStatus": "verified",
        "servingLeases": serving_leases.get("active") or [],
    }


def validate_staging_release(path: Path) -> None:
    _validate_release_assets(path)


def is_complete_release(path: Path, *, build_key: str | None = None) -> bool:
    """Public completeness check for a published release directory.

    Mirrors the publish-path definition: usable ``index.html`` with every
    referenced asset present, plus schema-current provenance (and, when a
    build key is given, a matching recorded key — legacy keys admitted like
    inspection admits them).  The frontend hot-switch safety gate uses this so
    "complete" has exactly one meaning across publish and switch.
    """
    return _is_complete_release(path, build_key=build_key)


def _retryable_frontend_publish_error(error: PermissionError) -> bool:
    """Return whether Windows reported a transient sharing/access conflict."""
    return getattr(error, "winerror", None) in {None, 5, 32}


def _publish_staging_directory(staging: Path, release: Path) -> None:
    """Atomically publish a completed staging directory without a fallback path."""
    deadline = time.monotonic() + FRONTEND_PUBLISH_RETRY_TIMEOUT_SECONDS
    delay = _FRONTEND_PUBLISH_RETRY_INITIAL_DELAY_SECONDS
    while True:
        try:
            os.replace(staging, release)
            return
        except PermissionError as exc:
            if not _retryable_frontend_publish_error(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, _FRONTEND_PUBLISH_RETRY_MAX_DELAY_SECONDS)


def _copy_staging_release(staging: Path, releases: Path, *, build_key: str) -> tuple[str, Path]:
    """Copy a verified staging release to an unreferenced immutable entry."""
    while True:
        release_name = f"release-{build_key[:16]}-{uuid.uuid4().hex[:12]}"
        release = releases / release_name
        if release.exists():
            continue
        try:
            shutil.copytree(staging, release)
        except FileExistsError:
            # Another writer won this random name before copytree created it.
            continue
        except Exception:
            if release.exists():
                shutil.rmtree(release, ignore_errors=True)
            raise
        else:
            break
    try:
        validate_staging_release(release)
        if not _is_complete_release(release, build_key=build_key):
            raise RuntimeError("Copied frontend release failed validation.")
        shutil.rmtree(staging)
        return release_name, release
    except Exception:
        if release.exists():
            shutil.rmtree(release, ignore_errors=True)
        raise


def publish_staging_release(project_root: Path | str, staging: Path, *, build_key: str, build_inputs_value: dict[str, Any]) -> dict[str, Any]:
    root = Path(project_root).resolve()
    validate_staging_release(staging)
    # Keep publication paths shorter than stage-<uuid>. The full identity stays
    # in provenance and is checked before reuse, including prefix collisions.
    release_name = f"release-{build_key[:16]}"
    release = frontend_releases_dir(root) / release_name
    provenance = {
        "schemaVersion": BUILD_SCHEMA_VERSION,
        "buildKey": build_key,
        "buildInputs": build_inputs_value,
        "sourceCommit": build_inputs_value.get("sourceCommit") or "",
        "frontendTree": build_inputs_value.get("frontendTree") or "",
        "builtFromCommit": build_inputs_value.get("sourceCommit") or "",
        "publishedAt": time.time(),
    }
    (staging / ".vibelution-build.json").write_text(json.dumps(provenance, ensure_ascii=False, indent=2), encoding="utf-8")
    if release.exists() and not _is_complete_release(release, build_key=build_key):
        # Preserve the damaged immutable entry for running readers; publish the
        # repaired bytes under a distinct release name before switching active.
        release_name = f"release-{build_key[:16]}-{uuid.uuid4().hex[:12]}"
        release = frontend_releases_dir(root) / release_name
    if release.exists():
        shutil.rmtree(staging)
    else:
        try:
            _publish_staging_directory(staging, release)
        except PermissionError as error:
            if not _retryable_frontend_publish_error(error):
                raise
            release_name, release = _copy_staging_release(staging, frontend_releases_dir(root), build_key=build_key)
    pointer = {"schemaVersion": BUILD_SCHEMA_VERSION, "release": release_name, "buildKey": build_key, "publishedAt": time.time()}
    pointer_path = active_release_path(root)
    temporary = pointer_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(pointer, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, pointer_path)
    gc = gc_frontend_releases(root)
    return {"release": str(release), "provenance": provenance, "gc": gc}


def _node_command() -> str:
    resolved = shutil.which("node.exe" if os.name == "nt" else "node")
    if resolved:
        return resolved
    if os.name == "nt":
        candidates: list[Path] = []
        for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
            root = str(os.environ.get(env_name) or "").strip()
            if root:
                candidates.append(Path(root) / "nodejs" / "node.exe")
        local_app_data = str(os.environ.get("LOCALAPPDATA") or "").strip()
        if local_app_data:
            candidates.append(Path(local_app_data) / "Programs" / "nodejs" / "node.exe")
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    return "node.exe" if os.name == "nt" else "node"


def _npm_cli(node_command: str) -> str:
    candidates: list[Path] = []
    for name in (("npm.cmd", "npm") if os.name == "nt" else ("npm",)):
        resolved = shutil.which(name)
        if resolved:
            npm_path = Path(resolved)
            resolved_path = npm_path.resolve()
            if resolved_path.is_file() and resolved_path.name == "npm-cli.js":
                return str(resolved_path)
            candidates.extend((npm_path.parent, npm_path.parent.parent, resolved_path.parent, resolved_path.parent.parent))
    node_path = Path(node_command)
    candidates.extend((node_path.parent, node_path.parent.parent))
    for parent in candidates:
        for relative in (
            Path("node_modules") / "npm" / "bin" / "npm-cli.js",
            Path("lib") / "node_modules" / "npm" / "bin" / "npm-cli.js",
        ):
            candidate = parent / relative
            if candidate.is_file():
                return str(candidate)
    raise RuntimeError("npm-cli.js was not found next to Node.js/npm.")


class _BuildOutputTail:
    """Drain a build pipe continuously while retaining only its bounded tail."""

    def __init__(self, limit: int) -> None:
        self.limit = max(1, int(limit))
        self.data = bytearray()
        self.error: str | None = None
        self._lock = Lock()

    def drain(self, pipe: Any) -> None:
        try:
            while chunk := pipe.read(8192):
                with self._lock:
                    self.data.extend(chunk)
                    if len(self.data) > self.limit:
                        del self.data[:-self.limit]
        except (OSError, ValueError) as exc:
            self.error = type(exc).__name__
        finally:
            try:
                pipe.close()
            except (OSError, ValueError) as exc:
                self.error = type(exc).__name__

    def snapshot(self) -> str:
        with self._lock:
            return bytes(self.data).decode("utf-8", errors="replace")


class _PendingBuildCleanupError(RuntimeError):
    def __init__(self, message: str, *, owner: OwnedProcess, readers: list[Thread]) -> None:
        super().__init__(message)
        self.owner = owner
        self.readers = readers


class FrontendInputsChangedError(RuntimeError):
    """Sources changed between inspection and publication.

    Refusing to publish a mixed release is correct; failing the restart is
    not, because a merge or checkout landing mid-build is routine. The caller
    re-inspects and rebuilds against the settled sources.
    """


def _retire_build_process(owner: OwnedProcess | None, readers: list[Thread], *, timeout: float) -> bool:
    deadline = time.monotonic() + max(0.0, timeout)
    try:
        if owner is not None:
            # Leave a small bounded window for pipe readers after the process
            # tree is gone. The Job owns descendants even if the root exited.
            terminate_budget = max(0.0, timeout - FRONTEND_BUILD_OUTPUT_JOIN_TIMEOUT_SECONDS)
            if not owner.terminate(timeout=min(terminate_budget, max(0.0, deadline - time.monotonic()))):
                return False
        for reader in readers:
            if reader.ident is not None:
                reader.join(
                    timeout=min(
                        FRONTEND_BUILD_OUTPUT_JOIN_TIMEOUT_SECONDS,
                        max(0.0, deadline - time.monotonic()),
                    )
                )
        if any(reader.is_alive() for reader in readers):
            return False
        if owner is not None:
            for pipe in (owner.process.stdout, owner.process.stderr):
                if pipe is not None:
                    pipe.close()
            owner.close(timeout=max(0.0, deadline - time.monotonic()))
            if owner.process.stdin is not None:
                owner.process.stdin.close()
        return True
    except Exception:
        return False


def _pending_build_cleanup_key(project_root: Path | str) -> str:
    return os.path.normcase(str(Path(project_root).resolve()))


def _retain_pending_build_cleanup(
    project_root: Path,
    lock_state: dict[str, Any],
    *,
    stage: Path | None,
    owner: OwnedProcess | None,
    readers: list[Thread] | None = None,
) -> None:
    lock_state["_retain"] = True
    key = _pending_build_cleanup_key(project_root)
    entry = {
        "root": str(project_root),
        "stage": stage,
        "owner": owner,
        "readers": list(readers or []),
        "lockPath": Path(str(lock_state["path"])),
        "lockToken": str(lock_state["token"]),
        "retryLock": Lock(),
        "retired": owner is None,
    }
    with _PENDING_BUILD_CLEANUPS_LOCK:
        _PENDING_BUILD_CLEANUPS[key] = entry


def _retry_pending_build_cleanup(project_root: Path, *, timeout_seconds: float) -> None:
    key = _pending_build_cleanup_key(project_root)
    with _PENDING_BUILD_CLEANUPS_LOCK:
        entry = _PENDING_BUILD_CLEANUPS.get(key)
    if entry is None:
        return
    retry_lock = entry["retryLock"]
    if not retry_lock.acquire(blocking=False):
        raise RuntimeError("A previous frontend build cleanup is still in progress.")
    try:
        owner = entry.get("owner")
        readers = list(entry.get("readers") or [])
        if not entry.get("retired"):
            if not _retire_build_process(owner, readers, timeout=max(0.0, timeout_seconds)):
                raise RuntimeError("A previous frontend build process tree is still awaiting cleanup.")
            entry["retired"] = True
        stage = entry.get("stage")
        if isinstance(stage, Path) and stage.exists():
            try:
                shutil.rmtree(stage)
            except OSError as exc:
                raise RuntimeError("A previous frontend build staging directory is still awaiting cleanup.") from exc
            if stage.exists():
                raise RuntimeError("A previous frontend build staging directory is still awaiting cleanup.")
            entry["stage"] = None
        if not _release_build_lock(entry["lockPath"], str(entry["lockToken"])):
            raise RuntimeError("A previous frontend build lock is still awaiting cleanup.")
        with _PENDING_BUILD_CLEANUPS_LOCK:
            if _PENDING_BUILD_CLEANUPS.get(key) is entry:
                del _PENDING_BUILD_CLEANUPS[key]
    finally:
        retry_lock.release()


def _run_checked(command: list[str], *, cwd: Path, label: str) -> str:
    deadline = _FRONTEND_BUILD_DEADLINE.get()
    if deadline is None:
        deadline = time.monotonic() + FRONTEND_BUILD_TIMEOUT_SECONDS
    remaining = max(0.0, deadline - time.monotonic())
    if remaining <= 0:
        raise RuntimeError(f"{label} failed: TimeoutExpired: frontend build deadline expired")

    try:
        owner = OwnedProcess.spawn(
            command,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **_hidden_subprocess_kwargs(),
        )
    except OSError as exc:
        raise RuntimeError(f"{label} failed: {type(exc).__name__}: {exc}") from exc

    tails = [_BuildOutputTail(FRONTEND_BUILD_OUTPUT_TAIL_BYTES) for _ in range(2)]
    readers = [
        Thread(target=tail.drain, args=(pipe,), name=f"frontend-build-output-{index}", daemon=True)
        for index, (tail, pipe) in enumerate(zip(tails, (owner.process.stdout, owner.process.stderr)))
        if pipe is not None
    ]
    timed_out = False
    reader_error = False
    try:
        for reader in readers:
            reader.start()
        try:
            owner.process.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            timed_out = True
        for reader in readers:
            if reader.ident is not None:
                reader.join(timeout=max(0.0, deadline - time.monotonic()))
        if any(reader.is_alive() for reader in readers):
            # A child can outlive an already-exited root while keeping a pipe
            # open. Include pipe EOF in command completion, not just root exit.
            timed_out = True
        reader_error = any(tail.error for tail in tails)
    except Exception:
        reader_error = True

    stdout, stderr = (tail.snapshot() for tail in tails)
    return_code = owner.process.poll()
    if timed_out:
        failure = f"{label} failed: TimeoutExpired: frontend build exceeded {FRONTEND_BUILD_TIMEOUT_SECONDS:g} seconds"
    elif reader_error:
        failure = f"{label} failed: build output could not be read"
    elif int(return_code or 0) != 0:
        detail = str(stderr or stdout or "").strip()[-1200:]
        failure = f"{label} failed with exit code {return_code}: {detail}"
    else:
        failure = ""

    if failure:
        if not _retire_build_process(owner, readers, timeout=FRONTEND_BUILD_CLEANUP_TIMEOUT_SECONDS):
            raise _PendingBuildCleanupError(
                f"{failure}; process-tree cleanup is pending",
                owner=owner,
                readers=readers,
            )
        raise RuntimeError(failure)

    remaining = max(0.0, deadline - time.monotonic())
    if not _retire_build_process(owner, readers, timeout=remaining):
        if not _retire_build_process(owner, readers, timeout=FRONTEND_BUILD_CLEANUP_TIMEOUT_SECONDS):
            raise _PendingBuildCleanupError(
                f"{label} completed but process-tree cleanup is pending",
                owner=owner,
                readers=readers,
            )
    return stdout


def _require_frontend_build_time(deadline: float, phase: str) -> None:
    if time.monotonic() >= deadline:
        raise RuntimeError(f"Frontend build deadline expired during {phase}.")


def _build_frontend_release(
    root: Path,
    web_dir: Path,
    manager: str,
    lock: dict[str, Any],
    inspection: dict[str, Any],
    *,
    deadline: float,
) -> dict[str, Any]:
    stage: Path | None = None
    try:
        _require_frontend_build_time(deadline, "build setup")
        if manager == "bun":
            bun = shutil.which("bun") or "bun"
            if (
                not (web_dir / "node_modules").is_dir()
                or not (web_dir / "node_modules" / ".bin" / "tsc").exists()
                or not (web_dir / "node_modules" / ".bin" / "vite").exists()
            ):
                _run_checked([bun, "install"], cwd=web_dir, label="bun install")
            _require_frontend_build_time(deadline, "dependency installation")
            stage = create_staging_release(root)
            commands = [
                ("tsc -b", [bun, "x", "tsc", "-b"]),
                ("vite build", [bun, "x", "vite", "build", "--config", "vite.config.ts", "--outDir", str(stage)]),
            ]
        else:
            node = _node_command()
            if (
                not (web_dir / "node_modules").is_dir()
                or not (web_dir / "node_modules" / "typescript" / "bin" / "tsc").is_file()
                or not (web_dir / "node_modules" / "vite" / "bin" / "vite.js").is_file()
            ):
                _run_checked([node, _npm_cli(node), "ci"], cwd=web_dir, label="node npm-cli.js ci")
            _require_frontend_build_time(deadline, "dependency installation")
            stage = create_staging_release(root)
            commands = [
                ("tsc -b", [node, str(web_dir / "node_modules" / "typescript" / "bin" / "tsc"), "-b"]),
                ("vite build", [node, str(web_dir / "node_modules" / "vite" / "bin" / "vite.js"), "build", "--config", "vite.config.ts", "--outDir", str(stage)]),
            ]
        outputs: dict[str, str] = {}
        # TypeScript and Vite read the same sources and write disjoint outputs
        # (tsbuildinfo vs the staging release), so overlap them instead of
        # serializing the shorter leg behind the longer one. Every worker gets
        # its own copy of the build context so the deadline still applies, and
        # the pool joins both legs even when one fails before publication.
        with ThreadPoolExecutor(max_workers=max(1, len(commands)), thread_name_prefix="frontend-build") as pool:
            futures: list[tuple[str, Any]] = []
            for label, command in commands:
                _require_frontend_build_time(deadline, label)
                context = contextvars.copy_context()
                futures.append((label, pool.submit(
                    context.run, _run_checked, command, cwd=web_dir, label=label
                )))
            failure: Exception | None = None
            for label, future in futures:
                try:
                    outputs[label] = future.result()
                except Exception as exc:  # noqa: BLE001 - re-raise the first build failure after both legs join
                    if failure is None:
                        failure = exc
            _require_frontend_build_time(deadline, "build steps")
            if failure is not None:
                raise failure

        # Recompute after build: toolchain/source drift must not be stamped as current.
        _require_frontend_build_time(deadline, "final build inspection")
        final = inspect_frontend_build(root, package_manager=manager)
        _require_frontend_build_time(deadline, "final build inspection")
        if (
            str(final["buildKey"]) != str(inspection["buildKey"])
            or str(final["buildInputs"].get("productionInputStateDigest") or "")
            != str(inspection["buildInputs"].get("productionInputStateDigest") or "")
        ):
            raise FrontendInputsChangedError(
                "Frontend inputs changed while building; refusing to publish a mixed release."
            )
        _require_frontend_build_time(deadline, "publication")
        assert stage is not None
        published = publish_staging_release(
            root,
            stage,
            build_key=str(final["buildKey"]),
            build_inputs_value=dict(final["buildInputs"]),
        )
    except _PendingBuildCleanupError as exc:
        _retain_pending_build_cleanup(
            root,
            lock,
            stage=stage,
            owner=exc.owner,
            readers=exc.readers,
        )
        raise
    except Exception as exc:
        if stage is not None and stage.exists():
            try:
                shutil.rmtree(stage)
            except OSError as cleanup_error:
                _retain_pending_build_cleanup(root, lock, stage=stage, owner=None)
                raise RuntimeError("Frontend build failed and staging cleanup is pending.") from cleanup_error
            if stage.exists():
                _retain_pending_build_cleanup(root, lock, stage=stage, owner=None)
                raise RuntimeError("Frontend build failed and staging cleanup is pending.") from exc
        raise
    return {
        "rebuilt": True,
        "skipped": False,
        "lock": lock,
        "buildKey": final["buildKey"],
        "buildInputs": final["buildInputs"],
        "dist": published["release"],
        "provenance": published["provenance"],
        "gc": published.get("gc") or {},
        "outputs": outputs,
    }


def _current_release_during_build_contention(root: Path, manager: str) -> dict[str, Any] | None:
    """Observe one complete immutable release without borrowing a builder's lock.

    A changed pointer or missing release falls back to the normal locked check.
    This is an admission snapshot, not a serving lease: the backend still pins
    its own release when it starts, as it does after the locked path returns.
    """
    try:
        pointer_path = active_release_path(root)
        before = json.loads(pointer_path.read_text(encoding="utf-8"))
        if not isinstance(before, dict):
            return None
        name = str(before.get("release") or "")
        if not name.startswith("release-") or Path(name).name != name:
            return None
        releases = frontend_releases_dir(root).resolve()
        dist = (releases / name).resolve()
        if dist.parent != releases:
            return None
        inspection = inspect_frontend_build(root, package_manager=manager)
        key = str(inspection["buildKey"])
        if (not inspection["current"] or Path(inspection["dist"]).resolve() != dist
                or str(before.get("buildKey") or "") != key):
            return None
        # Read provenance from this exact dist, never from a second pointer read.
        provenance = json.loads((dist / ".vibelution-build.json").read_text(encoding="utf-8"))
        if not _is_complete_release(dist, build_key=key):
            return None
        after = json.loads(pointer_path.read_text(encoding="utf-8"))
        if before != after:
            return None
        return {**inspection, "provenance": provenance}
    except (OSError, ValueError, TypeError):
        return None


def storage_gc_due(
    project_root: Path | str,
    key: str,
    min_interval_seconds: float,
    *,
    now: float | None = None,
) -> bool:
    """Whether a periodic storage sweep is due before paying for the scan."""

    path = Path(project_root).resolve() / STORAGE_GC_STATE_RELATIVE
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return True
    last = state.get(key) if isinstance(state, dict) else None
    if not isinstance(last, (int, float)) or isinstance(last, bool):
        return True
    current = time.time() if now is None else float(now)
    return (current - float(last)) >= min_interval_seconds


def mark_storage_gc(
    project_root: Path | str,
    key: str,
    *,
    now: float | None = None,
) -> None:
    """Remember a completed sweep; a failed write only costs one extra scan."""

    path = Path(project_root).resolve() / STORAGE_GC_STATE_RELATIVE
    current = time.time() if now is None else float(now)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    state[key] = current
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def ensure_frontend_build(
    project_root: Path | str,
    *,
    package_manager: str | None = None,
    lock_timeout_seconds: float = 180.0,
) -> dict[str, Any]:
    """Build a verified release only when its complete BuildKey is not active.

    The old active pointer is deliberately left intact until both TypeScript and
    Vite complete and the staging output passes validation. One deadline covers
    cleanup retry, lock acquisition, dependency installation, and both builds.
    """

    started = time.perf_counter()
    timings: dict[str, float] = {}
    timings_token = _FRONTEND_BUILD_TIMINGS.set(timings)
    deadline = time.monotonic() + FRONTEND_BUILD_TIMEOUT_SECONDS
    deadline_token = _FRONTEND_BUILD_DEADLINE.set(deadline)
    try:
        root = Path(project_root).resolve()
        web_dir = root / "web"
        manager = frontend_package_manager(package_manager)
        pinned = pinned_frontend_release(root)
        if pinned is not None:
            # The refresh helper prepared this exact release before the old
            # shell exited. Reuse it instead of building again behind a closed
            # window; freshness reporting will still show any newer HEAD.
            return {
                **pinned,
                "rebuilt": False,
                "skipped": True,
                "pinned": True,
                "timingsMs": timings,
                "lock": {"acquired": False, "waited": False, "path": str(frontend_build_lock_path(root))},
            }
        with _build_phase("cleanupMs"):
            _retry_pending_build_cleanup(
                root,
                timeout_seconds=min(FRONTEND_BUILD_CLEANUP_TIMEOUT_SECONDS, max(0.0, deadline - time.monotonic())),
            )
        # A builder can hold the mutation lock for minutes. Already verified
        # current assets need no mutation, so avoid queueing a startup behind it.
        # Without contention keep the original single-inspection path.
        if frontend_build_lock_path(root).exists():
            _require_frontend_build_time(deadline, "reuse inspection")
            with _build_phase("reuseInspectionMs"):
                current = _current_release_during_build_contention(root, manager)
            _require_frontend_build_time(deadline, "reuse inspection")
            if current is not None:
                return {
                    **current, "rebuilt": False, "skipped": True, "timingsMs": timings,
                    "lock": {"acquired": False, "waited": False, "path": str(frontend_build_lock_path(root))},
                }
        remaining = max(0.0, deadline - time.monotonic())
        _require_frontend_build_time(deadline, "lock acquisition")
        lock_started = time.perf_counter()
        with frontend_build_lock(
            root,
            timeout_seconds=min(max(0.0, float(lock_timeout_seconds)), remaining),
        ) as lock:
            _record_build_phase("lockWaitMs", lock_started)
            _require_frontend_build_time(deadline, "initial build inspection")
            with _build_phase("inspectionMs"):
                inspection = inspect_frontend_build(root, package_manager=manager)
            _require_frontend_build_time(deadline, "initial build inspection")
            if bool(inspection["current"]):
                # A current release needs no rebuild, but its storage still
                # has to be bounded. Release GC otherwise runs only right
                # after a publish, so a project that stops rebuilding keeps
                # every stale release forever.
                if storage_gc_due(root, "frontendReleases", FRONTEND_RELEASE_GC_MIN_INTERVAL_SECONDS):
                    with _build_phase("gcMs"):
                        gc = gc_frontend_releases(root)
                    mark_storage_gc(root, "frontendReleases")
                else:
                    gc = {"removed": [], "skipped": [], "throttled": True}
                return {
                    "rebuilt": False, "skipped": True, "lock": lock,
                    "timingsMs": timings, "gc": gc, **inspection,
                }
            attempts = 0
            while True:
                attempts += 1
                try:
                    with _build_phase("buildMs"):
                        result = _build_frontend_release(
                            root, web_dir, manager, lock, inspection, deadline=deadline
                        )
                    return {**result, "timingsMs": timings, "inputRetries": attempts - 1}
                except FrontendInputsChangedError:
                    if attempts > FRONTEND_BUILD_INPUT_RETRY_LIMIT:
                        raise
                    _require_frontend_build_time(deadline, "input retry inspection")
                    with _build_phase("inspectionMs"):
                        inspection = inspect_frontend_build(root, package_manager=manager)
                    _require_frontend_build_time(deadline, "input retry inspection")
                    if bool(inspection["current"]):
                        return {
                            "rebuilt": False,
                            "skipped": True,
                            "lock": lock,
                            "timingsMs": timings,
                            "inputRetries": attempts,
                            **inspection,
                        }
    finally:
        _record_build_phase("totalMs", started)
        _FRONTEND_BUILD_TIMINGS.reset(timings_token)
        _FRONTEND_BUILD_DEADLINE.reset(deadline_token)


def frontend_build_status(project_root: Path | str) -> dict[str, Any]:
    """Single authoritative answer: what is served, and is it current.

    ``current``/``reason`` come from the same build-key comparison the launcher
    gates rebuilds on; ``source``/``release``/``publishedAt`` describe which
    published bytes are actually served. Diagnostics must read this instead of
    comparing ``web/dist`` timestamps, which only ever describe the legacy tree.
    """

    target = resolve_frontend_serving_target(project_root)
    inspected = inspect_frontend_build(project_root)
    published_at = target.get("publishedAt")
    published_iso = ""
    if isinstance(published_at, (int, float)):
        published_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(float(published_at)))
    return {
        "schemaVersion": 1,
        "current": bool(inspected.get("current")),
        "reason": str(inspected.get("reason") or ""),
        "dist": str(target.get("dist") or ""),
        "source": str(target.get("source") or ""),
        "release": str(target.get("release") or ""),
        "publishedAt": published_at,
        "publishedAtISO": published_iso,
        "buildKey": str(inspected.get("buildKey") or ""),
        "servedBuildKey": str(target.get("buildKey") or ""),
        "fallbackReason": str(target.get("fallbackReason") or ""),
        "recoverableRelease": str(target.get("recoverableRelease") or ""),
        "legacyDist": str(legacy_frontend_dist(project_root)),
        "legacyDistUsed": str(target.get("source") or "") == SERVING_SOURCE_LEGACY_DIST,
    }


def _build_command(project_root: Path | str, *, as_json: bool) -> int:
    """Publish the release this checkout should serve, then report it."""

    try:
        result = ensure_frontend_build(project_root)
    except Exception as error:  # noqa: BLE001 - a CLI must name the failure, not dump a traceback
        print(f"frontend build failed: {error}", file=sys.stderr)
        return 1
    status = frontend_build_status(project_root)
    if as_json:
        print(
            json.dumps(
                {**status, "build": result}, ensure_ascii=False, indent=2, sort_keys=True
            )
        )
        return 0 if status["current"] else 1
    action = "rebuilt" if result.get("rebuilt") else "reused"
    print(f"frontend build: {action}")
    print(f"  buildKey: {status['buildKey'] or '-'}")
    print(f"  served: {status['source']} {status['release'] or '-'}")
    print(f"  dist: {status['dist']}")
    if status["fallbackReason"]:
        print(f"  fallback: {status['fallbackReason']}")
    return 0 if status["current"] else 1


def main(argv: list[str] | None = None) -> int:
    """Report what this checkout serves, or build the release it should serve.

    ``status`` answers which bytes run; ``build`` produces those bytes through
    the same lock, BuildKey and atomic publish the Launcher uses, so a manual
    build reaches the workbench instead of only refreshing ``web/dist``.
    """

    parser = argparse.ArgumentParser(description="Report or build the frontend release this checkout serves.")
    parser.add_argument("command", nargs="?", default="status", choices=("status", "build"))
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
    parser.add_argument("--json", action="store_true", help="Print the raw payload.")
    args = parser.parse_args(argv)
    if args.command == "build":
        return _build_command(args.project_root, as_json=args.json)
    status = frontend_build_status(args.project_root)
    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if status["current"] else 1
    state = "current" if status["current"] else "stale"
    print(f"frontend: {state} ({status['reason']})")
    print(f"  source: {status['source']}   release: {status['release'] or '-'}")
    print(f"  dist: {status['dist']}")
    if status["publishedAtISO"]:
        print(f"  published: {status['publishedAtISO']}")
    if status["fallbackReason"]:
        print(f"  fallback: {status['fallbackReason']}")
    return 0 if status["current"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
