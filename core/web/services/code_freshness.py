"""Running-code freshness detection.

The workbench backend snapshots the git commit it was started from
(``running-code-fingerprint.json`` under the governed project runtime home).
``resolve_code_freshness`` compares that snapshot with the current disk HEAD
so the UI can tell the user the running instance is behind the repository and
a restart is needed.  Reads fall back to the legacy checkout-relative
``.runtime/`` location so a backend that started before the storage migration
(or an in-flight upgrade) stays visible until its own next snapshot.  The
personal assistant host publishes its own fingerprint into the desktop-shell
assistant profile root, giving the verdict a fourth ``assistantHost`` layer
(reload belongs to the Electron supervisor, never to the host itself).

Git calls go through ``core.infrastructure.no_console_git`` (CREATE_NO_WINDOW +
GIT_OPTIONAL_LOCKS=0), matching the Windows no-console red line and the
GitHub-Desktop convention of not competing with user git operations.

The combined resolver keeps a short-TTL verdict cache guarded by pure file
observation (``.git/HEAD`` text + fingerprint file stamps), so the 120s UI
polling loop usually spawns no git process at all; dirty-tree walks run on an
independent, longer throttle.  See ``resolve_code_freshness``.  Concurrent
full resolutions for one project root collapse into a single flight (the
startup prewarm and an early frontend poll share one git-backed walk instead
of paying it twice).
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.infrastructure.no_console_git import run_git
from core.infrastructure.process_liveness import is_pid_alive
from core.runtime_manager.process_identity import capture_process_identity
from vibelution_storage import (
    ProjectStorageMigrationStateError,
    resolve_project_runtime_home,
)

FINGERPRINT_SCHEMA_VERSION = 1
FINGERPRINT_NAME = "running-code-fingerprint.json"
# Pre-governance checkout-relative snapshot location.  Writes go to the active
# runtime home instead; this stays readable for pre-migration instances.
# Kept as a plain forward-slash string: a module-level Path() would dispatch
# WindowsPath during import when a test has patched os.name to "nt" on POSIX,
# which raises NotImplementedError before any test setup can run.
LEGACY_FINGERPRINT_RELATIVE = f".runtime/{FINGERPRINT_NAME}"
GIT_TIMEOUT_SECONDS = 10
# Polling reads never compete with user git operations for the index lock:
# ``--no-optional-locks`` is the argv form of the GIT_OPTIONAL_LOCKS=0 env that
# no_console_git already sets, kept explicit so the polling contract is visible
# in spawn logs and test assertions.
POLL_GIT_GLOBAL_ARGS = ["--no-optional-locks"]
# Fast-path TTL for the combined verdict.  The UI polls every 120s while this
# only bounds staleness of inputs the HEAD/fingerprint observation cannot see
# (frontend provenance files); a full resolution costs seconds, so a TTL below
# the poll interval made every poll a miss.  300s keeps the hot path at zero
# git processes between unrelated changes and at most one poll behind.
FRESHNESS_FAST_PATH_TTL_SECONDS = 300.0
# Verdicts computed while the on-disk HEAD no longer matches the head the
# running process recorded used to skip the cache write entirely, so every
# poll during active development re-paid the full git-backed walk (7-19s per
# request on 2026-11-16).  Such a verdict is still computed from that exact
# observation, so replaying it is sound; the shorter window bounds how long a
# stale disk head can be surfaced, and any new observation misses anyway.
FRESHNESS_HEAD_DRIFT_TTL_SECONDS = 30.0
# Dirty-tree recheck throttle.  ``status --untracked-files=all`` walks the whole
# tree and dominates the request cost, but the restart banner only needs a
# eventually-consistent dirty flag, so it is refreshed at most every 5 minutes
# and immediately whenever HEAD or the fingerprint file changes.
DIRTY_RECHECK_INTERVAL_SECONDS = 300.0

# Buckets for the changed-path classification behind ``restartRequired``.  A
# version-projection commit (closeout appends one per merge) moves HEAD without
# touching runtime code, so "running HEAD != disk HEAD" alone must not demand a
# restart.  Classification is conservative: anything unrecognized lands in the
# ``backend`` bucket, which keeps requiring a restart (and, through the shared
# runtime code it covers, also marks the assistant host stale).
CHANGED_PATH_BUCKETS = (
    "frontend",
    "desktop_shell",
    "version_projection",
    "non_runtime",
    "assistant_host",
    "backend",
)
# The exact version-ledger projection set closeout writes (see the release
# commit pattern in scripts/task_closeout.py and core.platform_version.ledger).
VERSION_PROJECTION_PATHS = frozenset(
    {
        "CHANGELOG.md",
        "VERSION",
        "web/package.json",
        "web/package-lock.json",
    }
)
NON_RUNTIME_TOP_LEVEL_DIRS = frozenset({"tests", "docs", ".changelog", ".github"})

# Restart-required actions for the layered verdict.  Priority is shell, then
# backend, then assistant host, then frontend: a stale desktop shell makes
# every cheaper action pointless, a backend restart reloads the page anyway,
# and a frontend reload is only worth asking for when every process layer is
# already current.
REQUIRED_ACTION_NONE = "none"
REQUIRED_ACTION_RELOAD_PAGE = "reload_page"
REQUIRED_ACTION_RESTART_BACKEND = "restart_backend"
REQUIRED_ACTION_REPLACE_SHELL = "replace_shell"
REQUIRED_ACTION_RELOAD_ASSISTANT_HOST = "reload_assistant_host"

# --- assistant host fingerprint ------------------------------------------------
#
# The personal assistant host is a separate pythonw process supervised by
# Electron main (ADR 0012/0013): it runs the checkout source in the developer
# shape, so merged backend-side code only reaches it when main stops and
# restarts the host.  The host snapshots the git identity it booted from with
# the same capture helper the workbench backend uses, publishes it at ready,
# and every reader (host, workbench backend, offline report script) locates
# the file through the fixed desktop-shell assistant profile root — no shared
# environment or process state.
ASSISTANT_HOST_FINGERPRINT_SCHEMA_VERSION = 1
ASSISTANT_HOST_FINGERPRINT_NAME = "assistant-host-fingerprint.json"
ASSISTANT_HOST_ROLE = "launcher_assistant"
# Test/isolated-install override for the profile root below; the host process
# itself passes its root explicitly and never depends on this variable.
ASSISTANT_HOST_PROFILE_ROOT_ENV = "VIBELUTION_ASSISTANT_PROFILE_ROOT"

_freshness_cache_lock = threading.Lock()
# key -> {"at": monotonic, "observation": tuple, "response": dict}
_freshness_cache: dict[str, dict[str, Any]] = {}
# key -> {"at": monotonic, "head_text": str, "fingerprint": str, "dirty": dict}
_dirty_summary_cache: dict[str, dict[str, Any]] = {}
# (root_key, from_head, to_head) -> {"available": bool, "counts": dict}
_changed_paths_cache: dict[tuple[str, str, str], dict[str, Any]] = {}
_CHANGED_PATHS_CACHE_LIMIT = 8
# desktopShell panel cache: observation key -> panel payload.  Keyed by the
# cheap file stamps (HEAD text + bundle/asar mtimes), never by TTL alone, so a
# rebuilt shell publishes immediately instead of within a TTL window.
_desktop_shell_cache: dict[str, dict[str, Any]] = {}
_DESKTOP_SHELL_CACHE_LIMIT = 4
# (root_key, commit) -> exists.  Existence is monotonic per checkout; the cap
# only bounds how long a "missing" answer can outlive a fetch that added it.
_commit_exists_cache: dict[tuple[str, str], bool] = {}
_COMMIT_EXISTS_CACHE_LIMIT = 64

# Per-project-root single-flight gate: same-root concurrent full resolutions
# share one compute.  Modeled on config_service._config_result_cache_single_flight
# (Condition + generation: waiters share a successful compute through the
# normal fast-path cache, a failed compute is never shared and every waiter
# falls through to its own resolution).  The TTL fast-path hit stays entirely
# outside this gate (zero contention on the hot path); only the git-backed
# full-resolution path enters it.  The gate guards only the flight bookkeeping
# below — never the caches themselves — so cache writes stay lock-free.
_FRESHNESS_FLIGHT_WAIT_TIMEOUT_SECONDS = 30.0
_FRESHNESS_FLIGHTS: dict[str, dict[str, Any]] = {}
_FRESHNESS_FLIGHT_LOCK = threading.Condition()


def _monotonic() -> float:
    return time.monotonic()


def reset_freshness_caches_for_tests() -> None:
    """Drop the module-level freshness caches (test isolation helper)."""
    with _freshness_cache_lock:
        _freshness_cache.clear()
        _dirty_summary_cache.clear()
        _changed_paths_cache.clear()
        _desktop_shell_cache.clear()
        _commit_exists_cache.clear()
    with _FRESHNESS_FLIGHT_LOCK:
        _FRESHNESS_FLIGHTS.clear()


def invalidate_freshness_for_serving_change(project_root: Path | str) -> None:
    """Drop cached verdicts after the serving frontend release changed.

    The fingerprint rewrite already changes the file observation, but a failed
    or skipped rewrite (storage fail-closed, read-only home) must not leave a
    pre-switch verdict cached for the full fast-path TTL, so the switch path
    calls this unconditionally after applying an in-memory repin.
    """
    prefix = _freshness_root_flight_key(project_root)
    with _freshness_cache_lock:
        for key in [key for key in _freshness_cache if key.startswith(prefix + "|")]:
            _freshness_cache.pop(key, None)
        _desktop_shell_cache.clear()


def _freshness_root_flight_key(project_root: Path | str) -> str:
    try:
        return os.path.normcase(str(Path(project_root).resolve()))
    except OSError:
        return os.path.normcase(str(project_root))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _capture_git_text(project_root: Path | str, args: list[str]) -> str:
    try:
        result = run_git([*POLL_GIT_GLOBAL_ARGS, *args], cwd=str(project_root), timeout=GIT_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return ""
    if int(result.returncode or 0) != 0:
        return ""
    return str(result.stdout or "").strip()


def _dirty_tree_summary(project_root: Path | str) -> dict[str, Any]:
    raw = _capture_git_text(project_root, ["status", "--porcelain=v1", "--untracked-files=all"])
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    return {
        "dirty": bool(normalized),
        "dirtyTreeDigest": hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
    }


def _short_sha(value: str) -> str:
    text = str(value or "").strip()
    return text[:12] if text else ""


def _read_git_head_text(project_root: Path | str) -> str:
    """Read the current HEAD text with pure file I/O, spawning no git process.

    Adapted from ``core.external_agent.backend_client._checkout_revision``:
    handles the ``.git`` gitdir pointer file, detached HEAD, and linked
    worktrees (refs resolved against ``commondir`` when the per-worktree path
    misses).  Returns "" on any failure so callers fall back to the full git
    path instead of trusting a partially read state.
    """
    root = Path(project_root)
    git_entry = root / ".git"
    git_dir = git_entry
    try:
        if git_entry.is_file():
            text = git_entry.read_text(encoding="utf-8", errors="replace").strip()
            if not text.lower().startswith("gitdir:"):
                return ""
            git_dir = Path(text.split(":", 1)[1].strip())
            if not git_dir.is_absolute():
                git_dir = (root / git_dir).resolve()
        head_path = git_dir / "HEAD"
        if not head_path.is_file():
            return ""
        head = head_path.read_text(encoding="utf-8", errors="replace").strip()
        if not head.startswith("ref:"):
            return head
        ref = head.split(":", 1)[1].strip()
        candidates = [git_dir / ref]
        common_dir_path = git_dir / "commondir"
        if common_dir_path.is_file():
            common_dir = Path(common_dir_path.read_text(encoding="utf-8").strip())
            if not common_dir.is_absolute():
                common_dir = (git_dir / common_dir).resolve()
            candidates.append(common_dir / ref)
        for candidate in candidates:
            if candidate.is_file():
                return candidate.read_text(encoding="utf-8", errors="replace").strip()
        return ""
    except OSError:
        return ""


def _fingerprint_stamps(project_root: Path | str) -> tuple[tuple[str, int, int], ...]:
    """Cheap (path, mtime_ns, size) stamps for the snapshot read candidates.

    The assistant host's snapshot joins the observation on purpose: a host
    restart rewrites its fingerprint at ready, and the changed stamp must
    invalidate cached verdicts immediately so the new host generation is
    judged right away instead of within the fast-path TTL.
    """
    stamps: list[tuple[str, int, int]] = []
    for path in running_code_fingerprint_read_paths(project_root):
        try:
            stat = path.stat()
        except OSError:
            continue
        stamps.append((str(path), stat.st_mtime_ns, stat.st_size))
    # Present/absent must both be observable, so a missing file still yields a
    # stable stamp (a pure absence would make every observation look equal).
    assistant_path = assistant_host_fingerprint_path()
    try:
        assistant_stat = assistant_path.stat()
        stamps.append((str(assistant_path), assistant_stat.st_mtime_ns, assistant_stat.st_size))
    except OSError:
        stamps.append((f"assistant-host:{ASSISTANT_HOST_FINGERPRINT_NAME}:missing", 0, 0))
    return tuple(stamps)


def _observe_freshness_inputs(project_root: Path | str) -> tuple[str, tuple[tuple[str, int, int], ...]]:
    """Zero-process change observation for the freshness fast path."""
    return _read_git_head_text(project_root), _fingerprint_stamps(project_root)


def _freshness_cache_key(project_root: Path | str, fallback_snapshot: dict[str, Any] | None) -> str:
    root = _freshness_root_flight_key(project_root)
    if isinstance(fallback_snapshot, dict) and fallback_snapshot:
        signature = "|".join(
            [
                str(fallback_snapshot.get("runningHead") or ""),
                str(fallback_snapshot.get("dirtyTreeDigest") or ""),
            ]
        )
    else:
        signature = "none"
    return f"{root}|{signature}"


def running_code_fingerprint_path(project_root: Path | str) -> Path:
    """Governed snapshot write path under the active project runtime home.

    Identity-less or pre-governance instances resolve to the checkout
    ``.runtime`` location because the shared storage resolver owns that
    fallback.  A present-but-invalid migration marker raises
    ``ProjectStorageMigrationStateError`` (fail closed) so callers never route
    this file into storage the boundary rejects.
    """
    return resolve_project_runtime_home(project_root) / FINGERPRINT_NAME


def legacy_running_code_fingerprint_path(project_root: Path | str) -> Path:
    """Pre-governance checkout location, kept readable during migration."""
    return Path(project_root) / LEGACY_FINGERPRINT_RELATIVE


def running_code_fingerprint_read_paths(project_root: Path | str) -> list[Path]:
    """Snapshot locations to inspect: governed first, then the legacy copy."""
    try:
        governed = [resolve_project_runtime_home(project_root) / FINGERPRINT_NAME]
    except ProjectStorageMigrationStateError:
        # A present-but-invalid marker fails closed on reads too; do not
        # quietly redirect this read to checkout storage instead.
        return []
    paths = list(governed)
    # Resolve both sides so Windows short-path aliases (ADMINI~1 vs the long
    # user directory) cannot report the same physical file as two candidates.
    legacy = legacy_running_code_fingerprint_path(project_root).resolve()
    if os.path.normcase(str(legacy)) != os.path.normcase(str(Path(paths[0]).resolve())):
        paths.append(legacy)
    return paths


def serving_frontend_lease_path(project_root: Path | str, *, pid: int, create_time: float) -> Path:
    from core.launcher.frontend_build import serving_frontend_lease_path as _lease_path

    return _lease_path(project_root, pid=pid, create_time=create_time)


def frontend_build_provenance_path(project_root: Path | str) -> Path:
    from core.launcher.frontend_build import resolve_active_frontend_dist

    return resolve_active_frontend_dist(project_root) / ".vibelution-build.json"


def capture_running_code_identity(project_root: Path | str) -> dict[str, Any]:
    """Capture the git identity a process is running from, for both fingerprints.

    Shared capture step behind ``write_running_code_fingerprint`` (workbench
    backend) and ``write_assistant_host_fingerprint`` (assistant host): the
    same git invocations in the same order, so both fingerprints describe one
    checkout identically.  ``runningHead`` is "" when the root is not a
    readable git checkout (packaged payload, unavailable git) and each writer
    decides what that means for its own payload shape.
    """
    root = Path(project_root)
    head = _capture_git_text(root, ["rev-parse", "HEAD"])
    branch = _capture_git_text(root, ["branch", "--show-current"])
    dirty = _dirty_tree_summary(root)
    return {
        "runningHead": head,
        "runningBranch": branch,
        "dirty": bool(dirty["dirty"]),
        "dirtyTreeDigest": str(dirty["dirtyTreeDigest"]),
    }


def write_running_code_fingerprint(
    *,
    project_root: Path | str,
    source: str = "web_workbench_lifespan",
    serving_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Snapshot the git commit this backend process was started from.

    Best effort: a failed write must never block or crash startup, so the
    payload reports ``written`` and callers treat a missing snapshot as
    ``unknown`` freshness rather than an error.
    """
    root = Path(project_root)
    code_identity = capture_running_code_identity(root)
    head = code_identity["runningHead"]
    branch = code_identity["runningBranch"]
    dirty = {"dirty": code_identity["dirty"], "dirtyTreeDigest": code_identity["dirtyTreeDigest"]}
    identity = capture_process_identity(os.getpid())
    frontend_value = serving_metadata.get("frontend") if isinstance(serving_metadata, dict) else {}
    backend_value = serving_metadata.get("backend") if isinstance(serving_metadata, dict) else {}
    frontend = frontend_value if isinstance(frontend_value, dict) else {}
    backend = backend_value if isinstance(backend_value, dict) else {}
    started_at = str((backend or {}).get("startedAt") or _now_iso())
    payload: dict[str, Any] = {
        "schemaVersion": FINGERPRINT_SCHEMA_VERSION,
        "projectRoot": str(root.resolve()),
        "runningHead": head,
        "runningBranch": branch,
        "dirty": bool(dirty["dirty"]),
        "dirtyTreeDigest": str(dirty["dirtyTreeDigest"]),
        "pid": int(os.getpid()),
        "createTime": identity.get("createTime") or (backend or {}).get("createTime"),
        "executable": str(identity.get("executable") or (backend or {}).get("executable") or ""),
        "startedAt": started_at,
        "source": source,
    }
    # Capture the one startup pin without inspecting the service environment
    # from the Launcher or exposing unrelated environment values.
    from core.infrastructure.server_workbench import PINNED_RELEASE_HEAD_ENV

    if re.fullmatch(r"[0-9a-f]{40}", head) and os.environ.get(PINNED_RELEASE_HEAD_ENV) == head:
        payload["pinnedReleaseHead"] = head
    if isinstance(serving_metadata, dict) and isinstance(frontend_value, dict):
        payload.update(
            {
                "servingFrontendBuildKey": str(frontend.get("buildKey") or ""),
                "servingFrontendRelease": str(frontend.get("release") or ""),
                "servingFrontendDist": str(frontend.get("dist") or ""),
                "servingFrontendBuiltFromCommit": str(frontend.get("builtFromCommit") or ""),
            }
        )
    if isinstance(serving_metadata, dict):
        payload["apiContractVersion"] = str(serving_metadata.get("apiContractVersion") or "v1")
    try:
        path = running_code_fingerprint_path(root)
    except ProjectStorageMigrationStateError as exc:
        # Fail closed: a present-but-invalid migration marker must not route
        # the snapshot (or its lease) back into checkout storage. Best-effort
        # contract: report the failure instead of crashing startup.
        payload["written"] = False
        payload["errorType"] = type(exc).__name__
        payload["errorMessage"] = str(exc)
        return payload
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # The fingerprint path is shared by every backend serving this project
        # root, so the tmp name must be process-unique: a fixed ".tmp" name let
        # two concurrent handover writes tear each other's snapshot inside the
        # write->replace window (same hardening as desktop/electron
        # workbenchBackend.ts). ``os.replace`` stays the single atomic publish
        # step, so a successful write leaves no tmp behind; only a failed write
        # or replace can leave one, and the cleanup below removes it.
        tmp_path = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_path.replace(path)
        except OSError:
            try:
                tmp_path.unlink()
            except OSError:
                pass
            raise
        payload["written"] = True
        payload["path"] = str(path)
        lease_release = str(payload.get("servingFrontendRelease") or "").strip()
        try:
            lease_create_time = float(payload.get("createTime") or 0)
        except (TypeError, ValueError):
            lease_create_time = 0.0
        lease_executable = str(payload.get("executable") or "").strip()
        if lease_release and lease_create_time > 0 and lease_executable:
            try:
                lease_path = serving_frontend_lease_path(
                    root,
                    pid=int(payload["pid"]),
                    create_time=lease_create_time,
                )
                lease_path.parent.mkdir(parents=True, exist_ok=True)
                lease_payload = {
                    "schemaVersion": 1,
                    "projectRoot": str(root.resolve()),
                    "pid": int(payload["pid"]),
                    "createTime": lease_create_time,
                    "executable": lease_executable,
                    "servingFrontendBuildKey": str(payload.get("servingFrontendBuildKey") or ""),
                    "servingFrontendRelease": lease_release,
                    "startedAt": started_at,
                }
                lease_tmp = lease_path.with_suffix(lease_path.suffix + ".tmp")
                lease_tmp.write_text(json.dumps(lease_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                lease_tmp.replace(lease_path)
                payload["servingLeasePath"] = str(lease_path)
            except (OSError, ProjectStorageMigrationStateError) as exc:
                payload["servingLeaseErrorType"] = type(exc).__name__
    except OSError as exc:
        payload["written"] = False
        payload["errorType"] = type(exc).__name__
        payload["errorMessage"] = str(exc)
    return payload


def read_running_code_fingerprint(project_root: Path | str) -> dict[str, Any] | None:
    """Read the governed snapshot first, falling back to the legacy copy."""
    for path in running_code_fingerprint_read_paths(project_root):
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (
            isinstance(parsed, dict)
            and int(parsed.get("schemaVersion") or 0) == FINGERPRINT_SCHEMA_VERSION
        ):
            return parsed
    return None


def read_frontend_build_provenance(project_root: Path | str) -> dict[str, Any] | None:
    """Return provenance from the atomically activated frontend release."""
    from core.launcher.frontend_build import read_active_provenance

    parsed = read_active_provenance(project_root)
    return parsed if parsed else None


def _inspect_active_frontend_build(project_root: Path | str) -> dict[str, Any]:
    from core.launcher.frontend_build import inspect_frontend_build

    return inspect_frontend_build(project_root)


def _parse_behind_count(value: str) -> int | None:
    text = str(value or "").strip()
    if not text.isdigit():
        return None
    parsed = int(text)
    return parsed if parsed >= 0 else None


def _normalize_changed_path(value: Any) -> str:
    """Normalize one repo-relative path to forward-slash form for classification."""
    text = str(value or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.strip("/")


def classify_changed_paths(paths: Any) -> dict[str, list[str]]:
    """Bucket repo-relative changed paths by which runtime layer they affect.

    Pure function: no git, no filesystem.  Order matters and is deliberate:
    test files are non-runtime wherever they live (``web/src/x.spec.ts`` never
    enters the built bundle and ``core/y.test.py`` never enters the running
    process), then the exact version-ledger projections win over their parent
    buckets, then the known non-backend source surfaces, then the non-runtime
    top-level directories.  ``assistant_host`` only takes paths that serve the
    personal assistant host alone (``core/assistant_runtime/``, its entry
    script); everything unrecognized is conservative ``backend`` — an unknown
    path must keep demanding a restart.
    """
    buckets: dict[str, list[str]] = {bucket: [] for bucket in CHANGED_PATH_BUCKETS}
    for raw in paths if isinstance(paths, (list, tuple, set)) else []:
        normalized = _normalize_changed_path(raw)
        if not normalized:
            continue
        name = normalized.rsplit("/", 1)[-1]
        if ".test." in name or ".spec." in name:
            buckets["non_runtime"].append(normalized)
        elif normalized in VERSION_PROJECTION_PATHS:
            buckets["version_projection"].append(normalized)
        elif normalized.startswith("web/"):
            buckets["frontend"].append(normalized)
        elif normalized.startswith("desktop/electron/"):
            buckets["desktop_shell"].append(normalized)
        elif normalized.split("/", 1)[0] in NON_RUNTIME_TOP_LEVEL_DIRS:
            buckets["non_runtime"].append(normalized)
        elif normalized.startswith("core/assistant_runtime/") or normalized == "scripts/assistant_host.py":
            buckets["assistant_host"].append(normalized)
        else:
            buckets["backend"].append(normalized)
    return buckets


def _empty_changed_path_counts() -> dict[str, int]:
    return {bucket: 0 for bucket in CHANGED_PATH_BUCKETS}


def _git_changed_paths_between(
    project_root: Path | str, *, from_head: str, to_head: str
) -> list[str] | None:
    """Repo-relative paths changed between two commits, or None when git fails.

    ``_capture_git_text`` cannot be reused here: an empty (but successful)
    diff is a valid answer and must not be conflated with a git failure, so
    this helper inspects the return code itself.
    """
    try:
        result = run_git(
            [*POLL_GIT_GLOBAL_ARGS, "diff", "--name-only", f"{from_head}..{to_head}"],
            cwd=str(project_root),
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if int(result.returncode or 0) != 0:
        return None
    normalized = str(result.stdout or "").replace("\r\n", "\n").replace("\r", "\n")
    return [line for line in normalized.split("\n") if line.strip()]


def git_commit_exists(project_root: Path | str, commit: str) -> bool:
    """True when the commit object exists in this repository.

    Cached per (project root, commit): the switch gate asks this twice per
    frontend-stale resolution, and existence is monotonic for a checkout's
    lifetime.  A negative answer is only ever conservative here (the switch
    gate refuses and falls back to a restart), and the small cap keeps a
    long-lived process from pinning stale negatives forever.
    """
    candidate = str(commit or "").strip()
    if not candidate:
        return False
    cache_key = (_freshness_root_flight_key(project_root), candidate)
    with _freshness_cache_lock:
        cached = _commit_exists_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = run_git(
            [*POLL_GIT_GLOBAL_ARGS, "rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"],
            cwd=str(project_root),
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    exists = int(result.returncode or 0) == 0
    with _freshness_cache_lock:
        if len(_commit_exists_cache) >= _COMMIT_EXISTS_CACHE_LIMIT:
            _commit_exists_cache.clear()
        _commit_exists_cache[cache_key] = exists
    return exists


def _changed_path_classification(
    project_root: Path | str, *, from_head: str, to_head: str
) -> dict[str, Any]:
    """Classify the changed paths between two commits, cached per commit pair.

    The diff for a given (from, to) pair is deterministic, so the cache needs
    no TTL; the small cap only bounds memory across long-lived processes.
    """
    root_key = _freshness_root_flight_key(project_root)
    cache_key = (root_key, str(from_head), str(to_head))
    with _freshness_cache_lock:
        cached = _changed_paths_cache.get(cache_key)
        if cached is not None:
            return copy.deepcopy(cached)
    paths = _git_changed_paths_between(project_root, from_head=from_head, to_head=to_head)
    if paths is None:
        payload = {"available": False, "counts": _empty_changed_path_counts()}
    else:
        buckets = classify_changed_paths(paths)
        payload = {
            "available": True,
            "counts": {bucket: len(paths_in_bucket) for bucket, paths_in_bucket in buckets.items()},
        }
    with _freshness_cache_lock:
        if len(_changed_paths_cache) >= _CHANGED_PATHS_CACHE_LIMIT:
            _changed_paths_cache.clear()
        _changed_paths_cache[cache_key] = copy.deepcopy(payload)
    return payload


def fallback_snapshot_from_serving_metadata(serving_metadata: Any) -> dict[str, Any] | None:
    """Map the startup-pinned ``app.state.serving_metadata`` backend identity
    into a fingerprint-shaped snapshot.

    The fingerprint file is the primary freshness input, but its write is
    best-effort (storage fail-closed, migration races, legacy processes), so a
    missing file used to silently downgrade the whole verdict to ``unknown``
    and the UI showed nothing (2026-09-11 SCI-049 incident).  The pinned
    serving metadata in ``app.state`` is the authoritative immutable snapshot
    of the code this process mounted, so it is a safe same-event fallback.
    """

    backend = serving_metadata.get("backend") if isinstance(serving_metadata, dict) else None
    if not isinstance(backend, dict):
        return None
    head = str(backend.get("head") or "").strip()
    digest = str(backend.get("dirtyTreeDigest") or "").strip()
    if not head or not digest:
        return None
    try:
        pid = int(backend.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    return {
        "runningHead": head,
        "runningBranch": "",
        "dirty": bool(backend.get("dirty")),
        "dirtyTreeDigest": digest,
        "pid": pid,
        "createTime": backend.get("createTime"),
        "executable": str(backend.get("executable") or ""),
        "startedAt": str(backend.get("startedAt") or ""),
        "source": "serving_metadata_fallback",
    }


def _throttled_dirty_summary(
    project_root: Path | str,
    *,
    head_text: str,
    fingerprint_stamp: str,
) -> dict[str, Any]:
    """Reuse the last known dirty summary unless HEAD/fingerprint changed.

    ``status --untracked-files=all`` walks the whole worktree and dominates the
    freshness cost, but the restart banner does not need a per-poll dirty flag.
    The digest therefore keeps its last known value and is recomputed only when
    HEAD moved, the fingerprint file changed, or the 5-minute throttle elapsed.
    """
    key = _freshness_cache_key(project_root, None)
    now = _monotonic()
    with _freshness_cache_lock:
        cached = _dirty_summary_cache.get(key)
        if (
            cached
            and now - float(cached["at"]) <= DIRTY_RECHECK_INTERVAL_SECONDS
            and cached["head_text"] == head_text
            and cached["fingerprint"] == fingerprint_stamp
        ):
            return dict(cached["dirty"])
    dirty = _dirty_tree_summary(project_root)
    with _freshness_cache_lock:
        _dirty_summary_cache[key] = {
            "at": now,
            "head_text": head_text,
            "fingerprint": fingerprint_stamp,
            "dirty": dict(dirty),
        }
    return dirty


def resolve_backend_freshness(
    *,
    project_root: Path | str,
    fallback_snapshot: dict[str, Any] | None = None,
    dirty_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare the running snapshot with the current disk HEAD.

    Pure decision inputs keep this function unit-testable; git reads are the
    only side effect and they never lock (--no-optional-locks).
    ``fallback_snapshot`` (from the startup-pinned serving metadata) keeps the
    verdict decidable when the on-disk fingerprint file is missing or unreadable.
    ``dirty_summary`` lets the combined resolver inject the throttled dirty
    summary instead of paying for a fresh ``status`` walk on every call.
    """
    root = Path(project_root)
    running = read_running_code_fingerprint(root)
    snapshot_source = "fingerprint_file"
    if running is None and isinstance(fallback_snapshot, dict) and fallback_snapshot:
        running = fallback_snapshot
        snapshot_source = str(fallback_snapshot.get("source") or "serving_metadata_fallback")
    disk_head = _capture_git_text(root, ["rev-parse", "HEAD"])
    disk_branch = _capture_git_text(root, ["branch", "--show-current"])
    if isinstance(dirty_summary, dict) and dirty_summary:
        disk_dirty = dict(dirty_summary)
    else:
        disk_dirty = _dirty_tree_summary(root)

    running_head = str((running or {}).get("runningHead") or "").strip()
    if not running_head:
        return {
            "available": False,
            "reason": "no_running_fingerprint",
            "running": None,
            "disk": {"head": disk_head, "branch": disk_branch},
        }
    if not disk_head:
        return {
            "available": False,
            "reason": "git_unavailable",
            "running": {
                "head": running_head,
                "branch": str((running or {}).get("runningBranch") or "").strip(),
                "startedAt": str((running or {}).get("startedAt") or "").strip(),
            },
            "disk": {"head": "", "branch": "", **disk_dirty},
        }

    behind_count: int | None = None
    running_dirty_digest = str((running or {}).get("dirtyTreeDigest") or "").strip()
    dirty_differs = bool(running_dirty_digest) and running_dirty_digest != str(disk_dirty["dirtyTreeDigest"])
    if running_head != disk_head:
        behind_count = _parse_behind_count(
            _capture_git_text(root, ["rev-list", "--count", f"{running_head}..{disk_head}"])
        )
    if not running_dirty_digest:
        return {
            "available": False,
            "reason": "running_fingerprint_missing_dirty_digest",
            "running": {
                "head": running_head,
                "branch": str((running or {}).get("runningBranch") or "").strip(),
                "startedAt": str((running or {}).get("startedAt") or "").strip(),
                "pid": int((running or {}).get("pid") or 0),
            },
            "disk": {"head": disk_head, "branch": disk_branch, **disk_dirty},
        }
    # Layered restart decision: classify what actually changed between the
    # running commit and disk HEAD.  Identical heads classify trivially (no
    # diff, no restart).  An unavailable diff (missing commit, broken repo)
    # degrades to the old behindCount signal and is reported as such via
    # ``pathClassification`` instead of silently claiming confidence.
    if running_head == disk_head:
        classification: dict[str, Any] = {"available": True, "counts": _empty_changed_path_counts()}
    else:
        classification = _changed_path_classification(
            root, from_head=running_head, to_head=disk_head
        )
    if bool(classification.get("available")):
        restart_required = bool(int(classification["counts"].get("backend", 0)) > 0)
        path_classification = "available"
    else:
        restart_required = bool((behind_count or 0) > 0)
        path_classification = "unavailable"
    return {
        "available": True,
        "reason": "",
        "source": snapshot_source,
        "behind": running_head != disk_head or dirty_differs,
        "behindCount": behind_count,
        "changedPathCounts": classification.get("counts") or _empty_changed_path_counts(),
        "restartRequired": restart_required,
        "pathClassification": path_classification,
        "running": {
            "head": running_head,
            "branch": str((running or {}).get("runningBranch") or "").strip(),
            "startedAt": str((running or {}).get("startedAt") or "").strip(),
            "dirty": bool((running or {}).get("dirty")),
            "dirtyTreeDigest": running_dirty_digest,
            "pid": int((running or {}).get("pid") or 0),
            "createTime": (running or {}).get("createTime"),
            "executable": str((running or {}).get("executable") or ""),
        },
        "disk": {"head": disk_head, "branch": disk_branch, **disk_dirty},
    }


def resolve_frontend_freshness(*, project_root: Path | str) -> dict[str, Any]:
    """Compare the active release with the exact inputs that determine its bytes."""
    root = Path(project_root)
    try:
        inspection = _inspect_active_frontend_build(root)
    except OSError:
        inspection = {}
    provenance = inspection.get("provenance") if isinstance(inspection.get("provenance"), dict) else {}
    if not provenance:
        return {
            "available": False,
            "reason": "no_provenance",
            "builtFromCommit": "",
            "frontendTree": "",
            "buildKey": "",
        }
    built_from = str(provenance.get("builtFromCommit") or "").strip()
    frontend_tree = str(provenance.get("frontendTree") or "").strip()
    active_build_key = str(provenance.get("buildKey") or "").strip()
    running = read_running_code_fingerprint(root) or {}
    serving_build_key = str(running.get("servingFrontendBuildKey") or "").strip()
    serving_release = str(running.get("servingFrontendRelease") or "").strip()
    active_release = ""
    try:
        from core.launcher.frontend_build import active_release_path

        pointer = json.loads(active_release_path(root).read_text(encoding="utf-8"))
        if isinstance(pointer, dict):
            active_release = str(pointer.get("release") or "").strip()
    except (OSError, ValueError, TypeError):
        active_release = ""
    serving_metadata_present = bool(
        str(running.get("servingFrontendBuildKey") or "").strip()
        and str(running.get("servingFrontendRelease") or "").strip()
    )
    if not serving_metadata_present:
        return {
            "available": False,
            "reason": "serving_metadata_missing",
            "stale": True,
            "builtFromCommit": built_from,
            "frontendTree": frontend_tree,
            "buildKey": active_build_key,
            "servingBuildKey": serving_build_key,
            "servingRelease": serving_release,
            "activeRelease": active_release,
        }
    serving_mismatch = bool(
        serving_metadata_present
        and (
            not serving_build_key
            or serving_build_key != active_build_key
            or (serving_release and active_release and serving_release != active_release)
        )
    )
    return {
        "available": True,
        "reason": "serving release differs from active release" if serving_mismatch else str(inspection.get("reason") or ""),
        "stale": not bool(inspection.get("current")) or serving_mismatch,
        "builtFromCommit": built_from,
        "frontendTree": frontend_tree,
        "buildKey": active_build_key,
        "servingBuildKey": serving_build_key,
        "servingRelease": serving_release,
        "activeRelease": active_release,
    }


# --- desktop shell panel -----------------------------------------------------
#
# Single authority for "is the desktop shell current", shared by the combined
# workbench verdict and the launcher freshness payload (``shellStale``).  The
# unpackaged branch reproduces the launcher's historical owner gate exactly:
# a raw stale inspection only counts when the recorded shell owner executable
# is the checkout Electron binary, and a missing binary is an environment gap,
# never a prompt.  The packaged shell governs only when there is positive
# evidence (the owner executable is the packaged exe) that it is the shell the
# user runs, so the unified panel never introduces a new nag path for dev
# checkout users whose owner record is absent.


def _desktop_shell_observation(project_root: Path) -> str:
    """Cheap file stamps that change when the installed shell bytes change."""
    stamps: list[str] = []
    try:
        from core.launcher.desktop_shell import (
            packaged_asar_path,
            packaged_desktop_exe,
            unpackaged_electron_executable,
            unpackaged_main_js,
        )
    except ImportError:
        return "unavailable"
    for path in (
        unpackaged_electron_executable(project_root),
        unpackaged_main_js(project_root),
        packaged_desktop_exe(project_root),
        packaged_asar_path(project_root),
    ):
        if path is None:
            stamps.append("absent")
            continue
        try:
            stat = path.stat()
            stamps.append(f"{stat.st_mtime_ns}:{stat.st_size}")
        except OSError:
            stamps.append("missing")
    return "|".join(stamps)


# The build gate may need to regenerate missing files. This alone cannot
# establish a version difference for a running desktop.
_MISSING_SHELL_IDENTITY = {"missing_binary", "missing_bundle", "missing_package", "missing_provenance"}


def _inspect_unpackaged_shell_with_owner_gate(project_root: Path) -> dict[str, Any]:
    """Unpackaged Electron staleness under the historical launcher owner gate."""
    from core.launcher.desktop_shell import (
        inspect_unpackaged_electron,
        unpackaged_electron_executable,
    )
    from core.launcher.desktop_shell_owner import read_desktop_shell_owner

    status = inspect_unpackaged_electron(project_root)
    reason = str(status.get("reason") or "")
    owner = read_desktop_shell_owner(project_root) or {}
    electron_bin = unpackaged_electron_executable(project_root)
    owner_exe = str(owner.get("executable") or "").strip()
    owner_matches = False
    if electron_bin is not None and owner_exe:
        try:
            owner_matches = Path(owner_exe).resolve() == electron_bin.resolve()
        except OSError:
            owner_matches = False
    gated_stale = bool(
        reason not in _MISSING_SHELL_IDENTITY
        and status.get("stale")
        and owner_matches
    )
    return {
        "available": electron_bin is not None,
        "stale": gated_stale,
        "rawStale": bool(status.get("stale")),
        "rawReason": reason,
        "reason": reason if gated_stale else ("current" if not status.get("stale") else reason),
        "ownerMatchesElectron": owner_matches,
        "electronExecutable": str(electron_bin or ""),
    }


def _not_inspected_unpackaged_panel(project_root: Path) -> dict[str, Any]:
    """Placeholder unpackaged panel when the packaged shell governs instead.

    Only the cheap binary-path lookup runs; no git, no bundle hashing.  The
    shape matches a real inspection so consumers can treat the field
    uniformly, while ``reason: not_inspected`` marks it as not measured.
    """
    try:
        from core.launcher.desktop_shell import unpackaged_electron_executable

        electron_bin = unpackaged_electron_executable(project_root)
    except ImportError:
        electron_bin = None
    return {
        "available": electron_bin is not None,
        "stale": False,
        "rawStale": False,
        "rawReason": "not_inspected",
        "reason": "not_inspected",
        "ownerMatchesElectron": False,
        "electronExecutable": str(electron_bin or ""),
    }


def _resolve_desktop_shell_kind(project_root: Path, owner_exe: str) -> str:
    try:
        from core.launcher.desktop_shell import (
            packaged_desktop_exe,
            unpackaged_electron_executable,
        )
    except ImportError:
        return "unpackaged"
    if owner_exe:
        try:
            if packaged_desktop_exe(project_root).resolve() == Path(owner_exe).resolve():
                return "packaged"
        except OSError:
            pass
        try:
            electron_bin = unpackaged_electron_executable(project_root)
            if electron_bin is not None and electron_bin.resolve() == Path(owner_exe).resolve():
                return "unpackaged"
        except OSError:
            pass
    # No owner record: keep the historical default (the launcher freshness has
    # only ever judged the unpackaged checkout shell).
    return "unpackaged"


def _packaged_shell_installed(project_root: Path) -> bool:
    try:
        from core.launcher.desktop_shell import (
            packaged_asar_path,
            packaged_desktop_exe,
        )

        return (
            packaged_desktop_exe(project_root).is_file()
            and packaged_asar_path(project_root).is_file()
        )
    except (OSError, ImportError):
        return False


def _compute_desktop_shell_freshness(project_root: Path) -> dict[str, Any]:
    """One full desktop-shell freshness computation.

    Inspection is per-governing-shell: the owner record decides the shell
    kind first (cheap path comparisons), and only that shell's inspection
    runs.  A machine that has a packaged shell installed but runs the dev
    checkout shell (the normal developer setup) therefore never pays the
    packaged asar + embedded-frontend hash during HEAD drift, which would
    otherwise stall every launcher control-plane poll after each merge.
    """
    try:
        from core.launcher.desktop_shell_owner import read_desktop_shell_owner

        owner = read_desktop_shell_owner(project_root) or {}
    except (OSError, ImportError):
        owner = {}
    kind = _resolve_desktop_shell_kind(
        project_root, str(owner.get("executable") or "").strip()
    )
    packaged_installed = _packaged_shell_installed(project_root)

    if kind == "packaged":
        packaged_panel: dict[str, Any]
        packaged_raw: dict[str, Any] = {}
        inspected = False
        if packaged_installed:
            # Heavy (asar + packaged frontend hashing + electron source walk)
            # and only paid by the process whose owner really is the package.
            try:
                from core.launcher.desktop_shell import inspect_desktop_shell

                packaged_raw = inspect_desktop_shell(project_root)
                inspected = bool(packaged_raw)
            except (OSError, RuntimeError, ValueError, TypeError, ImportError):
                packaged_raw = {}
        if packaged_installed and inspected:
            packaged_panel = {
                "installed": True,
                "inspected": True,
                "stale": bool(packaged_raw.get("stale") and packaged_raw.get("reason") not in _MISSING_SHELL_IDENTITY),
                "reason": str(packaged_raw.get("reason") or ""),
            }
            stale = bool(packaged_panel["stale"])
            reason = packaged_panel["reason"]
            available = True
        elif packaged_installed:
            packaged_panel = {
                "installed": True,
                "inspected": False,
                "stale": False,
                "reason": "inspection_failed",
            }
            stale = False
            reason = "inspection_failed"
            available = False
        else:
            packaged_panel = {
                "installed": False,
                "inspected": False,
                "stale": False,
                "reason": "packaged_shell_missing",
            }
            stale = False
            reason = "packaged_shell_missing"
            available = False
        unpackaged_panel = _not_inspected_unpackaged_panel(project_root)
    else:
        # The governing shell is the unpackaged checkout bundle: the packaged
        # install stays unreported ("not_inspected") instead of being hashed
        # on every poll for a shell this user is not even running.
        packaged_panel = {
            "installed": packaged_installed,
            "inspected": False,
            "stale": False,
            "reason": "not_inspected" if packaged_installed else "packaged_shell_missing",
        }
        unpackaged_panel = _inspect_unpackaged_shell_with_owner_gate(project_root)
        stale = bool(unpackaged_panel.get("stale"))
        reason = str(unpackaged_panel.get("reason") or "")
        available = bool(unpackaged_panel.get("available"))
    return {
        "schemaVersion": 1,
        "available": available,
        "shellKind": kind,
        "stale": stale,
        "current": bool(available and not stale and reason not in _MISSING_SHELL_IDENTITY),
        "reason": reason,
        "action": REQUIRED_ACTION_REPLACE_SHELL if (available and stale) else REQUIRED_ACTION_NONE,
        "unpackaged": unpackaged_panel,
        "packaged": packaged_panel,
    }


def resolve_desktop_shell_freshness(*, project_root: Path | str) -> dict[str, Any]:
    """Desktop-shell freshness panel with observation-keyed caching.

    Polling must not re-hash the packaged frontend or re-walk electron sources
    on every read, so the full inspection is cached under the cheap HEAD text
    plus bundle/asar file stamps; any byte-level shell change misses the key
    and recomputes immediately.  Failures compute a conservative panel instead
    of raising: a freshness read must never break its caller.
    """
    root = Path(project_root)
    head_text = _read_git_head_text(root)
    observation = _desktop_shell_observation(root)
    cache_key = f"{_freshness_root_flight_key(root)}|{head_text}|{observation}"
    with _freshness_cache_lock:
        cached = _desktop_shell_cache.get(cache_key)
        if cached is not None:
            return copy.deepcopy(cached)
    panel = _compute_desktop_shell_freshness(root)
    with _freshness_cache_lock:
        if len(_desktop_shell_cache) >= _DESKTOP_SHELL_CACHE_LIMIT:
            _desktop_shell_cache.clear()
        _desktop_shell_cache[cache_key] = copy.deepcopy(panel)
    return copy.deepcopy(panel)


# --- assistant host panel -----------------------------------------------------


def assistant_host_profile_root() -> Path:
    """Machine-level assistant profile root (Electron's ``--profile-root``).

    Electron main launches the host with ``--profile-root
    %LOCALAPPDATA%\\Vibelution\\DesktopShell\\assistant\\profile`` (its pinned
    shared DesktopShell userData plus ``assistant/profile``).  The workbench
    backend and the offline report script resolve the host's snapshot through
    this same fixed root, so the three processes never share environment or
    process state.  The override exists for isolated tests and non-default
    installs; the host itself passes its root explicitly when writing.
    """
    override = str(os.environ.get(ASSISTANT_HOST_PROFILE_ROOT_ENV) or "").strip()
    if override:
        return Path(override)
    local_app_data = str(os.environ.get("LOCALAPPDATA") or "").strip()
    if local_app_data:
        base = Path(local_app_data)
    else:
        home = str(os.environ.get("USERPROFILE") or os.environ.get("HOME") or "").strip()
        base = (Path(home) / "AppData" / "Local") if home else Path.home()
    return base / "Vibelution" / "DesktopShell" / "assistant" / "profile"


def assistant_host_fingerprint_path() -> Path:
    """Snapshot location the host writes and every reader resolves."""
    return assistant_host_profile_root() / ASSISTANT_HOST_FINGERPRINT_NAME


def write_assistant_host_fingerprint(
    *,
    profile_root: Path | str,
    source_root: Path | str,
    instance_id: str = "",
    started_at: str = "",
    identity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Publish the code version the assistant host process is running.

    The host captures ``identity`` with ``capture_running_code_identity`` early
    at startup and passes it in here when it becomes ready, so a slow or failed
    bootstrap never publishes a half-known version.  A source root without a
    readable git HEAD is the packaged payload shape: ``packaged`` is true and
    the head/digest stay empty strings.  Best effort like every fingerprint
    write: a failed write is reported and must never block host readiness.
    """
    source = Path(source_root)
    captured = identity if isinstance(identity, dict) and identity else capture_running_code_identity(source)
    running_head = str(captured.get("runningHead") or "").strip()
    packaged = not running_head
    payload: dict[str, Any] = {
        "schemaVersion": ASSISTANT_HOST_FINGERPRINT_SCHEMA_VERSION,
        "role": ASSISTANT_HOST_ROLE,
        "runningHead": "" if packaged else running_head,
        "dirtyTreeDigest": "" if packaged else str(captured.get("dirtyTreeDigest") or ""),
        "sourceRoot": str(source.resolve()),
        "pid": int(os.getpid()),
        "instanceId": str(instance_id or ""),
        "startedAt": str(started_at or _now_iso()),
        "packaged": packaged,
    }
    result = dict(payload)
    path = Path(profile_root) / ASSISTANT_HOST_FINGERPRINT_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Process-unique tmp name + os.replace: the same atomic publish step as
        # the backend fingerprint (an overlapping host generation must never
        # tear the snapshot inside the write->replace window).
        tmp_path = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_path.replace(path)
        except OSError:
            try:
                tmp_path.unlink()
            except OSError:
                pass
            raise
        result["written"] = True
        result["path"] = str(path)
    except OSError as exc:
        result["written"] = False
        result["errorType"] = type(exc).__name__
        result["errorMessage"] = str(exc)
    return result


def resolve_assistant_host_freshness(
    *,
    project_root: Path | str,
    dirty_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assistant-host freshness panel: is the running host code current?

    The host is a separate process only Electron main may stop and restart
    (ADR 0012/0013), so this panel only judges and reports; the reload action
    belongs to the supervisor.  A packaged payload runs the desktop shell's
    own verified bundle, which updates with the shell itself, so the panel
    affirms ``covered_by_desktop_shell`` instead of adding an unknown line —
    the desktopShell layer already judges those bytes.  ``packaged_or_other_
    source`` stays for a foreign checkout running its own repository host.
    Shared runtime code (session, tools, config, ...) ships in the
    ``backend`` bucket, so backend-bucket drift marks the host stale too —
    restarting the backend alone would leave the host on old code.
    ``dirty_summary`` lets the combined resolver reuse its throttled dirty
    walk instead of paying a second one per poll.
    """
    root = Path(project_root)
    current_head = _capture_git_text(root, ["rev-parse", "HEAD"])
    observed_at = _now_iso()

    def unavailable(reason: str, *, fingerprint: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "available": False,
            "reason": reason,
            "stale": False,
            "runningHead": None,
            "currentHead": current_head,
            "sourceRoot": str((fingerprint or {}).get("sourceRoot") or "").strip() or None,
            "pid": None,
            "startedAt": None,
            "observedAt": observed_at,
            "changedPathCounts": _empty_changed_path_counts(),
        }

    path = assistant_host_fingerprint_path()
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError:
        return unavailable("host_not_running")
    try:
        parsed = json.loads(raw_text)
    except ValueError:
        return unavailable("fingerprint_unreadable")
    try:
        schema_ok = (
            isinstance(parsed, dict)
            and int(parsed.get("schemaVersion") or 0) == ASSISTANT_HOST_FINGERPRINT_SCHEMA_VERSION
        )
    except (TypeError, ValueError):
        schema_ok = False
    if not schema_ok or str((parsed or {}).get("role") or "") != ASSISTANT_HOST_ROLE:
        return unavailable("fingerprint_unreadable")
    source_root = str(parsed.get("sourceRoot") or "").strip()
    try:
        recorded_pid = int(parsed.get("pid") or 0)
    except (TypeError, ValueError):
        recorded_pid = 0

    def panel(*, reason: str | None, stale: bool, counts: dict[str, int]) -> dict[str, Any]:
        return {
            "available": True,
            "reason": reason,
            "stale": stale,
            "runningHead": running_head,
            "currentHead": current_head,
            "sourceRoot": source_root or None,
            "pid": recorded_pid or None,
            "startedAt": str(parsed.get("startedAt") or "").strip() or None,
            "observedAt": observed_at,
            "instanceId": str(parsed.get("instanceId") or "").strip() or None,
            "changedPathCounts": dict(counts),
        }

    if bool(parsed.get("packaged")):
        # The packaged host runs the desktop shell's own verified payload, so
        # its code updates exactly when the shell does — already judged by the
        # desktopShell layer.  Affirm that coverage rather than reporting an
        # ambiguous "unknown" line on every packaged-machine report.
        running_head = None
        return panel(reason="covered_by_desktop_shell", stale=False, counts=_empty_changed_path_counts())
    try:
        same_source = bool(source_root) and os.path.normcase(
            str(Path(source_root).resolve())
        ) == os.path.normcase(str(root.resolve()))
    except OSError:
        same_source = False
    if not same_source:
        # Not packaged, yet running a different checkout than this backend:
        # this repository cannot judge that host, so stay quiet.
        return unavailable("packaged_or_other_source", fingerprint=parsed)
    if recorded_pid <= 0 or not is_pid_alive(recorded_pid):
        # Missing file and a dead PID mean the same thing for the user: there
        # is no host to reload, so no prompt.  An inconclusive probe keeps the
        # fingerprint readable; PID reuse self-corrects because a restarted
        # host rewrites the whole snapshot at ready.
        return unavailable("host_not_running")
    running_head = str(parsed.get("runningHead") or "").strip()
    running_digest = str(parsed.get("dirtyTreeDigest") or "").strip()
    if not running_head:
        return unavailable("fingerprint_unreadable", fingerprint=parsed)

    head_missing = running_head != current_head and not git_commit_exists(root, running_head)
    if head_missing:
        # The running commit was rebased away: the host cannot be compared
        # against anything, which is exactly a "reload to become judgeable"
        # state (aligned with the backend panel's commit handling).
        return panel(reason="running_head_missing", stale=True, counts=_empty_changed_path_counts())
    if running_head == current_head:
        classification: dict[str, Any] = {"available": True, "counts": _empty_changed_path_counts()}
    else:
        classification = _changed_path_classification(root, from_head=running_head, to_head=current_head)
    counts = (
        classification.get("counts")
        if isinstance(classification.get("counts"), dict)
        else _empty_changed_path_counts()
    )
    if isinstance(dirty_summary, dict) and dirty_summary:
        disk_digest = str(dirty_summary.get("dirtyTreeDigest") or "")
    else:
        disk_digest = str(_dirty_tree_summary(root).get("dirtyTreeDigest") or "")
    digest_differs = bool(running_digest) and running_digest != disk_digest
    if bool(classification.get("available")):
        stale = (
            int(counts.get("backend", 0)) > 0
            or int(counts.get("assistant_host", 0)) > 0
            or digest_differs
        )
    else:
        # Diff unavailable (broken git): unproven drift must not claim current.
        stale = running_head != current_head or digest_differs
    return panel(reason=None, stale=stale, counts=counts)


# --- frontend release switch decision ----------------------------------------


def _serving_frontend_from_fingerprint(project_root: Path) -> dict[str, Any]:
    fingerprint = read_running_code_fingerprint(project_root) or {}
    return {
        "buildKey": str(fingerprint.get("servingFrontendBuildKey") or "").strip(),
        "release": str(fingerprint.get("servingFrontendRelease") or "").strip(),
        "dist": str(fingerprint.get("servingFrontendDist") or "").strip(),
        "builtFromCommit": str(fingerprint.get("servingFrontendBuiltFromCommit") or "").strip(),
    }


def evaluate_frontend_switch(
    *,
    project_root: Path | str,
    running_head: str | None = None,
    serving_frontend: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Decide whether the backend can switch its serving frontend release to
    the active one without a restart.  Pure decision: no state mutation.

    ``status`` values: ``already_current`` (serving == active), ``ready``
    (all three safety checks pass), ``restart_required`` (records exist but a
    check failed), ``unavailable`` (cannot even evaluate).  ``available`` is
    True only for ``ready``/``already_current`` — it is the "switch capability
    is real in this process" signal the layered verdict maps to reload_page.
    """
    root = Path(project_root)
    serving = serving_frontend if isinstance(serving_frontend, dict) else _serving_frontend_from_fingerprint(root)
    serving_release = str(serving.get("release") or "").strip()
    serving_build_key = str(serving.get("buildKey") or "").strip()
    serving_built_from = str(serving.get("builtFromCommit") or "").strip()
    try:
        from core.launcher.frontend_build import (
            active_release_path,
            frontend_releases_dir,
            is_complete_release,
        )

        pointer = {}
        try:
            decoded = json.loads(active_release_path(root).read_text(encoding="utf-8"))
            if isinstance(decoded, dict):
                pointer = decoded
        except (OSError, ValueError, TypeError):
            pointer = {}
        active_release = str(pointer.get("release") or "").strip()
        active_build_key = str(pointer.get("buildKey") or "").strip()
    except ImportError:
        return {
            "available": False,
            "status": "unavailable",
            "reason": "frontend_build_module_unavailable",
            "servingRelease": serving_release,
            "activeRelease": "",
        }
    if not serving_release or not serving_build_key:
        return {
            "available": False,
            "status": "unavailable",
            "reason": "serving_release_unrecorded",
            "servingRelease": serving_release,
            "activeRelease": active_release,
        }
    if not active_release:
        return {
            "available": False,
            "status": "unavailable",
            "reason": "active_release_missing",
            "servingRelease": serving_release,
            "activeRelease": "",
        }
    if serving_release == active_release:
        return {
            "available": True,
            "status": "already_current",
            "reason": "",
            "servingRelease": serving_release,
            "activeRelease": active_release,
        }
    # Safety check 3: the target release must be structurally complete.
    target_dir = frontend_releases_dir(root) / active_release
    if not is_complete_release(target_dir, build_key=active_build_key or None):
        return {
            "available": False,
            "status": "restart_required",
            "reason": "target_release_incomplete",
            "servingRelease": serving_release,
            "activeRelease": active_release,
        }
    # Safety check 1: both sides must record the commit they were built from,
    # and those commits must exist in this repository.
    try:
        target_provenance = json.loads((target_dir / ".vibelution-build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        target_provenance = {}
    target_built_from = ""
    if isinstance(target_provenance, dict):
        target_built_from = str(target_provenance.get("builtFromCommit") or target_provenance.get("sourceCommit") or "").strip()
    if not serving_built_from or not target_built_from:
        return {
            "available": False,
            "status": "restart_required",
            "reason": "build_source_commit_unrecorded",
            "servingRelease": serving_release,
            "activeRelease": active_release,
        }
    if not git_commit_exists(root, serving_built_from) or not git_commit_exists(root, target_built_from):
        return {
            "available": False,
            "status": "restart_required",
            "reason": "build_source_commit_missing",
            "servingRelease": serving_release,
            "activeRelease": active_release,
        }
    # Safety check 2: no backend bucket change between the running process's
    # commit and the target release's build source commit.
    effective_running_head = str(running_head or "").strip() or serving_built_from
    classification = _changed_path_classification(
        root, from_head=effective_running_head, to_head=target_built_from
    )
    if not bool(classification.get("available")):
        return {
            "available": False,
            "status": "restart_required",
            "reason": "changed_paths_unavailable",
            "servingRelease": serving_release,
            "activeRelease": active_release,
        }
    backend_changed = int(classification["counts"].get("backend", 0)) > 0
    if backend_changed:
        return {
            "available": False,
            "status": "restart_required",
            "reason": "backend_code_changed",
            "servingRelease": serving_release,
            "activeRelease": active_release,
        }
    return {
        "available": True,
        "status": "ready",
        "reason": "",
        "servingRelease": serving_release,
        "activeRelease": active_release,
    }


def update_serving_frontend_release(
    project_root: Path | str,
    *,
    release: str,
    build_key: str,
    dist: str,
    built_from_commit: str,
) -> dict[str, Any]:
    """Rewrite the fingerprint's serving frontend fields after a hot switch.

    The backend process did not restart, so ``runningHead`` and identity stay
    exactly as captured at startup; only the pinned serving release identity
    moves.  Best effort like every fingerprint write: a failed rewrite is
    reported, never raised.  The per-process serving lease file is left
    untouched on purpose — it still names the release this process switched
    away from, which is precisely the release open tabs keep loading, so GC
    keeps it protected until this process exits.
    """
    root = Path(project_root)
    fingerprint = read_running_code_fingerprint(root)
    if not isinstance(fingerprint, dict):
        return {"updated": False, "reason": "no_fingerprint"}
    fingerprint.update(
        {
            "servingFrontendBuildKey": str(build_key or "").strip(),
            "servingFrontendRelease": str(release or "").strip(),
            "servingFrontendDist": str(dist or "").strip(),
            "servingFrontendBuiltFromCommit": str(built_from_commit or "").strip(),
        }
    )
    try:
        path = running_code_fingerprint_path(root)
    except ProjectStorageMigrationStateError as exc:
        return {"updated": False, "reason": type(exc).__name__}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp_path.write_text(json.dumps(fingerprint, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_path.replace(path)
        except OSError:
            try:
                tmp_path.unlink()
            except OSError:
                pass
            raise
    except OSError as exc:
        return {"updated": False, "reason": type(exc).__name__, "errorMessage": str(exc)}
    return {"updated": True, "reason": "", "path": str(path)}


def _freshness_fast_path_hit(
    project_root: Path | str,
    fallback_snapshot: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Return the cached verdict when the TTL + file observation still hold.

    Zero git processes, one short lock block, and no flight bookkeeping: this
    is the polling hot path and must never queue behind a full resolution.
    """

    cache_key = _freshness_cache_key(project_root, fallback_snapshot)
    observation = _observe_freshness_inputs(project_root)
    now = _monotonic()
    with _freshness_cache_lock:
        cached = _freshness_cache.get(cache_key)
        if (
            cached
            and now - float(cached["at"])
            <= float(cached.get("ttl", FRESHNESS_FAST_PATH_TTL_SECONDS))
            and cached["observation"] == observation
        ):
            return copy.deepcopy(cached["response"])
    return None


def _compute_freshness_response(
    *,
    project_root: Path | str,
    fallback_snapshot: dict[str, Any] | None,
) -> dict[str, Any]:
    """Run one full git-backed freshness resolution and refresh the cache."""

    cache_key = _freshness_cache_key(project_root, fallback_snapshot)
    # Observe at compute time (not caller arrival): after a single-flight wait
    # the inputs may have moved, and the cache write must key off the inputs
    # of the actual run so the next poll's observation can match it.
    observation = _observe_freshness_inputs(project_root)

    dirty = _throttled_dirty_summary(
        project_root,
        head_text=observation[0],
        fingerprint_stamp=repr(observation[1]),
    )
    backend = resolve_backend_freshness(
        project_root=project_root,
        fallback_snapshot=fallback_snapshot,
        dirty_summary=dirty,
    )
    frontend = resolve_frontend_freshness(project_root=project_root)
    assistant_host = resolve_assistant_host_freshness(project_root=project_root, dirty_summary=dirty)

    backend_behind = bool(backend.get("behind"))
    backend_available = bool(backend.get("available"))
    frontend_available = bool(frontend.get("available"))
    frontend_stale_raw = bool(frontend.get("stale"))
    # Only a confirmed frontend verdict may drive the combined verdict; an
    # unavailable frontend panel (e.g. serving_metadata_missing) reports
    # stale=True as "cannot confirm", not as proven behind. The response keeps
    # the raw stale flag so callers can distinguish the two.
    frontend_stale = frontend_available and frontend_stale_raw

    if backend_behind and frontend_stale:
        verdict = "backend_and_frontend_behind"
    elif backend_behind:
        verdict = "backend_behind"
    elif frontend_stale:
        verdict = "frontend_behind"
    elif backend_available and frontend_available:
        verdict = "current"
    else:
        verdict = "unknown"

    backend_changed_path_counts = backend.get("changedPathCounts")
    if not isinstance(backend_changed_path_counts, dict) or not backend_changed_path_counts:
        backend_changed_path_counts = _empty_changed_path_counts()
    backend_restart_required_raw = backend.get("restartRequired")
    if backend_restart_required_raw is None:
        # Panel unavailable or pre-layer payload: fall back to the behind
        # count exactly like the classification fallback inside the panel.
        backend_restart_required = bool((backend.get("behindCount") or 0) > 0)
    else:
        backend_restart_required = bool(backend_restart_required_raw)
    backend_path_classification = str(backend.get("pathClassification") or "unavailable")
    # Layered verdict.  ``current`` is a confidence statement: an unavailable
    # layer is never claimed current, and its action stays "none" because an
    # unknown layer cannot justify an action (the legacy ``verdict`` above
    # keeps carrying the combined unknown for those consumers).
    backend_current = backend_available and not backend_restart_required
    shell_panel = resolve_desktop_shell_freshness(project_root=project_root)
    shell_available = bool(shell_panel.get("available"))
    shell_stale = bool(shell_panel.get("stale"))
    shell_current = bool(shell_panel.get("current"))
    switch_decision = None
    frontend_current = frontend_available and not frontend_stale_raw
    if frontend_available and frontend_stale_raw:
        # The reload action exists only while this process can actually move
        # the serving release; otherwise the historical restart advice stands.
        switch_decision = evaluate_frontend_switch(
            project_root=project_root,
            running_head=str((backend.get("running") or {}).get("head") or ""),
        )
        switch_ready = switch_decision.get("status") == "ready"
        frontend_action = REQUIRED_ACTION_RELOAD_PAGE if switch_ready else REQUIRED_ACTION_RESTART_BACKEND
    else:
        frontend_action = REQUIRED_ACTION_NONE
    backend_action = (
        REQUIRED_ACTION_RESTART_BACKEND if backend_available and backend_restart_required else REQUIRED_ACTION_NONE
    )
    assistant_stale = bool(assistant_host.get("stale"))
    assistant_action = REQUIRED_ACTION_RELOAD_ASSISTANT_HOST if assistant_stale else REQUIRED_ACTION_NONE
    # The host panel judges a process only Electron main can restart; an
    # unavailable panel (host not running, packaged payload) must stay quiet:
    # stale=False there, and the layer reads as current with no action.
    assistant_current = not assistant_stale
    # Priority shell > backend > assistant host > frontend: a shell
    # replacement subsumes the other three (it restarts everything), a backend
    # restart also reaches the host's shared runtime code, and a frontend
    # reload is only worth asking for once the process layers are current.
    if shell_available and shell_stale:
        required_action = REQUIRED_ACTION_REPLACE_SHELL
    elif backend_available and backend_restart_required:
        required_action = REQUIRED_ACTION_RESTART_BACKEND
    elif assistant_stale:
        required_action = REQUIRED_ACTION_RELOAD_ASSISTANT_HOST
    elif frontend_available and frontend_stale_raw:
        required_action = frontend_action
    else:
        required_action = REQUIRED_ACTION_NONE

    response = {
        "schemaVersion": FINGERPRINT_SCHEMA_VERSION,
        "verdict": verdict,
        "backend": {
            "available": backend_available,
            "behind": backend_behind,
            "behindCount": backend.get("behindCount"),
            "changedPathCounts": backend_changed_path_counts,
            "restartRequired": backend_restart_required,
            "pathClassification": backend_path_classification,
            "reason": backend.get("reason") or "",
            "source": backend.get("source") or "",
            "running": backend.get("running"),
            "disk": backend.get("disk"),
        },
        "frontend": {
            "available": frontend_available,
            "stale": frontend_stale_raw,
            "reason": frontend.get("reason") or "",
            "builtFromCommit": _short_sha(str(frontend.get("builtFromCommit") or "")),
            "frontendTree": str(frontend.get("frontendTree") or ""),
            "buildKey": _short_sha(str(frontend.get("buildKey") or "")),
            "servingBuildKey": _short_sha(str(frontend.get("servingBuildKey") or "")),
            "servingRelease": str(frontend.get("servingRelease") or ""),
            "activeRelease": str(frontend.get("activeRelease") or ""),
        },
        "desktopShell": shell_panel,
        "assistantHost": assistant_host,
        "layers": {
            "frontend": {"current": frontend_current, "action": frontend_action},
            "backend": {"current": backend_current, "action": backend_action},
            "desktopShell": {"current": shell_current, "action": str(shell_panel.get("action") or REQUIRED_ACTION_NONE)},
            "assistantHost": {"current": assistant_current, "action": assistant_action},
        },
        "requiredAction": required_action,
    }
    # An empty observation means the refs layout could not be read cheaply
    # (odd refs / packed-refs-only), so the full path stays uncached there.
    # A readable HEAD is enough to guard the verdict: the cache entry carries
    # the observation it was computed from and any movement misses it.
    observed_head = observation[0]
    disk_head = str((backend.get("disk") or {}).get("head") or "")
    if observed_head:
        cache_ttl = (
            FRESHNESS_FAST_PATH_TTL_SECONDS
            if observed_head == disk_head
            else FRESHNESS_HEAD_DRIFT_TTL_SECONDS
        )
        with _freshness_cache_lock:
            _freshness_cache[cache_key] = {
                "at": _monotonic(),
                "ttl": cache_ttl,
                "observation": observation,
                "response": copy.deepcopy(response),
            }
    return response


def _freshness_resolve_single_flight(
    *,
    project_root: Path | str,
    fallback_snapshot: dict[str, Any] | None,
) -> dict[str, Any]:
    """Collapse same-root concurrent full resolutions into one compute.

    Modeled on config_service._config_result_cache_single_flight: the first
    full-path miss becomes the flight leader; same-root concurrent callers
    wait (bounded), then replay the leader's verdict through the normal fast
    path so TTL/observation rules still apply.  A leader failure is never
    shared — waiters fall through and compute their own verdict, and the
    leader's exception propagates to the leader only.  A caller whose cache
    key differs from the leader's (different fallback snapshot) also falls
    through: sharing stays keyed by the same verdict inputs, never merged.
    """

    flight_key = _freshness_root_flight_key(project_root)
    with _FRESHNESS_FLIGHT_LOCK:
        flight = _FRESHNESS_FLIGHTS.setdefault(
            flight_key, {"inflight": False, "generation": 0}
        )
        arrival_generation = flight["generation"]
        if flight["inflight"]:
            deadline = _monotonic() + _FRESHNESS_FLIGHT_WAIT_TIMEOUT_SECONDS
            while flight["inflight"]:
                remaining = deadline - _monotonic()
                if remaining <= 0:
                    break
                _FRESHNESS_FLIGHT_LOCK.wait(remaining)
            if flight["generation"] != arrival_generation:
                # The leader finished successfully and refreshed the verdict
                # cache; hand its payload out through the normal fast path so
                # signature/TTL rules still apply.
                shared = _freshness_fast_path_hit(project_root, fallback_snapshot)
                if shared is not None:
                    return shared
            # Leader failed, hit its own timeout window, or its verdict does
            # not cover this caller's cache key: fall through and compute.
        flight["inflight"] = True
    succeeded = False
    try:
        response = _compute_freshness_response(
            project_root=project_root,
            fallback_snapshot=fallback_snapshot,
        )
        succeeded = True
        return response
    finally:
        with _FRESHNESS_FLIGHT_LOCK:
            flight["inflight"] = False
            if succeeded:
                flight["generation"] += 1
            _FRESHNESS_FLIGHT_LOCK.notify_all()


def resolve_code_freshness(
    *,
    project_root: Path | str,
    fallback_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Combine backend + frontend freshness into one verdict for the UI.

    A behind verdict is never suppressed by the other panel being unknown:
    before the 2026-09-11 fix, a missing backend fingerprint forced the whole
    verdict to ``unknown`` even when the frontend panel independently proved
    the serving build was behind, and the UI rendered ``unknown`` as a neutral
    chip with no stale warning at all.

    Hot path (zero git processes): the cached verdict is replayed whenever the
    HEAD text read straight from ``.git/HEAD`` (the VS Code DotGitWatcher
    approach of watching the HEAD file instead of spawning git) and the
    fingerprint file stamps are unchanged and the TTL has not elapsed.  Any
    HEAD/fingerprint/TTL change falls back to the full git-backed verdict and
    refreshes the cache.  Cached responses are deep-copied on the way in and
    out so callers cannot mutate the shared cache.  Concurrent full
    resolutions for one project root (e.g. the startup prewarm racing the
    frontend's first poll) collapse into a single flight instead of each
    paying the full git-backed walk.
    """
    hit = _freshness_fast_path_hit(project_root, fallback_snapshot)
    if hit is not None:
        return hit
    return _freshness_resolve_single_flight(
        project_root=project_root,
        fallback_snapshot=fallback_snapshot,
    )
