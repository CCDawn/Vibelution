"""Resolve the portable in-repo branch workspace from any checkout.

The integration root is the Git common-dir parent. The only branch pool is
``<integration-root>/.worktrees``. Paths come from Git, never from a user
home directory or a hardcoded account name.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from core.infrastructure import git_process
from core.infrastructure.git_fileread import read_git_layout
from vibelution_storage import resolve_project_runtime_home
from core.infrastructure.instance_display_name import (
    assign_instance_display_names,
    current_instance_display,
    instance_short_name_base,
    launcher_window_title,
    workbench_window_title,
)

BRANCH_POOL_NAME = ".worktrees"
RETIRED_DIR_NAME = "_retired"
LEGACY_FIXED_SIBLING_NAME = "Vibelution-worktrees"
DIRTY_PARALLEL_THRESHOLD = 4

CheckoutRole = Literal["main", "task", "legacy_task", "retired", "unknown"]


class BranchWorkspaceError(RuntimeError):
    """Raised when a checkout cannot be resolved to a Git-backed workspace."""


@dataclass(frozen=True)
class BranchWorkspaceLayout:
    checkout: Path
    worktree_root: Path
    integration_root: Path
    git_common_dir: Path
    branch_pool: Path
    retired_pool: Path
    legacy_siblings: tuple[Path, ...]
    role: CheckoutRole
    slug: str

    @property
    def legacy_sibling(self) -> Path:
        return self.legacy_siblings[0]


def resolve_branch_workspace(checkout: Path | str) -> BranchWorkspaceLayout:
    """Resolve the branch-workspace layout for any path inside a checkout."""

    raw = Path(checkout)
    if not raw.exists():
        raise BranchWorkspaceError(f"checkout 不存在：{raw}")
    start = raw.resolve() if raw.is_dir() else raw.parent.resolve()
    # Fast path: the worktree root and common dir are plain ``.git`` entries,
    # so a normal or linked-worktree checkout resolves with zero git children.
    # Anything not derivable from files (env overrides, invalid pointer, cwd
    # inside a Git dir) keeps the authoritative git-command path below.
    file_layout = read_git_layout(start)
    if file_layout is not None:
        worktree_root = file_layout.worktree_root
        git_common_dir = file_layout.git_common_dir
    else:
        worktree_root = _git_path(start, "rev-parse", "--show-toplevel")
        git_common_dir = _resolve_git_common_dir(start)
    integration_root = (
        git_common_dir.parent if git_common_dir.name == ".git" else git_common_dir
    )
    branch_pool = integration_root / BRANCH_POOL_NAME
    retired_pool = branch_pool / RETIRED_DIR_NAME
    legacy_siblings = _legacy_sibling_roots(integration_root)
    role, slug = _classify_checkout(
        worktree_root,
        integration_root=integration_root,
        branch_pool=branch_pool,
        retired_pool=retired_pool,
        legacy_siblings=legacy_siblings,
    )
    return BranchWorkspaceLayout(
        checkout=start,
        worktree_root=worktree_root,
        integration_root=integration_root,
        git_common_dir=git_common_dir,
        branch_pool=branch_pool,
        retired_pool=retired_pool,
        legacy_siblings=legacy_siblings,
        role=role,
        slug=slug,
    )


def branch_pool_path(checkout: Path | str) -> Path:
    return resolve_branch_workspace(checkout).branch_pool


def branch_pool_write_root(checkout: Path | str) -> Path:
    """Return the in-repo pool even when the checkout is not a Git worktree."""

    start = Path(checkout).resolve()
    if _nearest_git_dir(start) is None:
        pool = start / BRANCH_POOL_NAME
    else:
        try:
            pool = resolve_branch_workspace(start).branch_pool
        except BranchWorkspaceError:
            pool = start / BRANCH_POOL_NAME
    pool.mkdir(parents=True, exist_ok=True)
    return pool


def allowed_worktree_roots(checkout: Path | str) -> list[Path]:
    """Writable/legacy roots that may host task worktrees."""

    start = Path(checkout).resolve()
    if _nearest_git_dir(start) is None:
        roots = [
            start / BRANCH_POOL_NAME,
            start.parent / LEGACY_FIXED_SIBLING_NAME,
            start.parent / f"{start.name}-worktrees",
        ]
    else:
        try:
            layout = resolve_branch_workspace(start)
            roots = [layout.branch_pool, *layout.legacy_siblings]
        except BranchWorkspaceError:
            roots = [
                start / BRANCH_POOL_NAME,
                start.parent / LEGACY_FIXED_SIBLING_NAME,
                start.parent / f"{start.name}-worktrees",
            ]
    unique: list[Path] = []
    seen: set[str] = set()
    for item in roots:
        key = _norm(item)
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def allocate_worktree_path(checkout: Path | str, slug: str) -> Path:
    pool = branch_pool_write_root(checkout)
    return (pool / _safe_slug(slug)).resolve()


def migrate_legacy_branch_workspaces(
    checkout: Path | str,
    *,
    skip_alive: bool = True,
) -> dict[str, Any]:
    """Move legacy sibling worktrees into ``.worktrees``; leftover shells go to ``_retired``."""

    layout = resolve_branch_workspace(checkout)
    layout.branch_pool.mkdir(parents=True, exist_ok=True)
    layout.retired_pool.mkdir(parents=True, exist_ok=True)
    moved: list[dict[str, str]] = []
    retired: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    registered_paths = {
        _norm(Path(str(entry.get("worktree") or "")))
        for entry in _registered_worktrees(layout.integration_root)
        if str(entry.get("worktree") or "").strip()
    }

    for entry in _registered_worktrees(layout.integration_root):
        source = Path(str(entry.get("worktree") or "")).resolve()
        if not str(source) or _same_path(source, layout.integration_root):
            continue
        if _is_relative_to(source, layout.branch_pool):
            continue
        if not any(_is_relative_to(source, sibling) for sibling in layout.legacy_siblings):
            skipped.append({"path": str(source), "reason": "not_legacy_sibling"})
            continue
        if skip_alive and bool(_runtime_observation(source).get("alive")):
            skipped.append({"path": str(source), "reason": "instance_alive"})
            continue
        slug = source.name
        destination = (layout.branch_pool / slug).resolve()
        if destination.exists():
            skipped.append({"path": str(source), "reason": "destination_exists", "destination": str(destination)})
            continue
        try:
            _run_git(
                layout.integration_root,
                "worktree",
                "move",
                str(source),
                str(destination),
            )
        except BranchWorkspaceError as exc:
            errors.append({"path": str(source), "reason": str(exc)})
            continue
        moved.append({"from": str(source), "to": str(destination), "slug": slug})

    for sibling in layout.legacy_siblings:
        if not sibling.is_dir():
            continue
        for child in sorted(sibling.iterdir(), key=lambda item: item.name.lower()):
            if not child.is_dir() or child.name == RETIRED_DIR_NAME:
                continue
            if _norm(child) in registered_paths:
                continue
            if (child / ".git").exists():
                continue
            destination = (layout.retired_pool / child.name).resolve()
            if destination.exists():
                skipped.append({"path": str(child), "reason": "retired_destination_exists"})
                continue
            try:
                shutil.move(str(child), str(destination))
            except OSError as exc:
                errors.append({"path": str(child), "reason": str(exc)})
                continue
            retired.append({"from": str(child), "to": str(destination)})
        _write_legacy_pointer(sibling, layout.branch_pool)

    return {
        "schemaVersion": 1,
        "integrationRoot": str(layout.integration_root),
        "branchPool": str(layout.branch_pool),
        "moved": moved,
        "retired": retired,
        "skipped": skipped,
        "errors": errors,
    }


def current_branch_instance_identity(checkout: Path | str) -> dict[str, Any]:
    """Read title identity without scanning checkout dirtiness or runtime status."""
    layout = resolve_branch_workspace(checkout)
    if layout.role == "main":
        return {
            "schemaVersion": 1,
            "currentId": "main",
            "currentShortName": "main",
            "currentWorkbenchTitle": workbench_window_title("main", path=str(layout.worktree_root)),
            "currentLauncherTitle": launcher_window_title("main"),
        }
    return list_branch_instances(checkout, identity_only=True)


def list_branch_instances(
    checkout: Path | str, *, identity_only: bool = False, include_dirty: bool = True
) -> dict[str, Any]:
    """List Git-governed branch instances for the Launcher first screen."""

    layout = resolve_branch_workspace(checkout)
    current_root = layout.worktree_root
    worktrees = _registered_worktrees(layout.integration_root)
    checked_out_branches: set[str] = set()
    items: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    seen_ids: set[str] = set()
    unique_worktrees: list[tuple[dict[str, str], Path]] = []
    for entry in worktrees:
        path = Path(str(entry.get("worktree") or "")).resolve()
        if not str(path) or _norm(path) in seen_paths:
            continue
        seen_paths.add(_norm(path))
        unique_worktrees.append((entry, path))
    roles: list[tuple[CheckoutRole, str]] = []
    dirty_scan_paths: list[Path] = []
    for entry, path in unique_worktrees:
        role, slug = _classify_checkout(
            path,
            integration_root=layout.integration_root,
            branch_pool=layout.branch_pool,
            retired_pool=layout.retired_pool,
            legacy_siblings=layout.legacy_siblings,
        )
        roles.append((role, slug))
        # Only Git-governed checkouts (main/task/legacy_task/retired) pay for a
        # ``git status`` scan. Pool-external registrations (role=unknown: PA
        # flows, external development lanes) are never scanned here — every
        # skipped scan is one fewer chained Launcher state refresh. Their dirty
        # fact is reported as unknown via ``dirtyUnknown`` instead.
        if role != "unknown" and not identity_only and include_dirty:
            dirty_scan_paths.append(path)
    dirty_by_path = {} if identity_only or not include_dirty else _worktree_dirty_map(dirty_scan_paths)

    for (entry, path), (role, slug) in zip(unique_worktrees, roles):
        branch = _display_branch(str(entry.get("branch") or ""))
        if str(entry.get("detached") or "") == "true" or not branch:
            branch = "detached"
        if branch != "detached":
            checked_out_branches.add(branch)
        head = _short_sha(str(entry.get("HEAD") or ""))
        kind = _instance_kind(role)
        # Pool-external checkouts (e.g. nested `<slug>/<repo>` worktrees under
        # .codex) share leaf dir names across siblings, so the id fallback must
        # be the normalized path — a bare path.name collides and merges
        # unrelated branches into one registry key.
        instance_id = _instance_id(kind, slug=slug or _norm(path), branch=branch)
        dirty = dirty_by_path.get(_norm(path), False)
        dirty_unknown = not identity_only and (role == "unknown" or not include_dirty)
        observation = {} if identity_only else _runtime_observation(path)
        item = _instance_payload(
            instance_id=instance_id,
            kind=kind,
            branch=branch,
            path=path,
            display_path=_display_path(path, layout.integration_root),
            head=head,
            current=_same_path(path, current_root),
            legacy=role == "legacy_task",
            dirty=dirty,
            dirty_unknown=dirty_unknown,
            checked_out=True,
            observation=observation,
        )
        items.append(item)
        seen_ids.add(instance_id)

    for branch, head in _local_branch_refs(layout.integration_root):
        if branch in checked_out_branches:
            continue
        instance_id = _instance_id("local_branch", branch=branch)
        if instance_id in seen_ids:
            continue
        items.append(
            _instance_payload(
                instance_id=instance_id,
                kind="local_branch",
                branch=branch,
                path=None,
                display_path="",
                head=head,
                current=False,
                legacy=False,
                dirty=False,
                checked_out=False,
                observation={},
            )
        )
        seen_ids.add(instance_id)

    for leftover in _unregistered_pool_dirs(layout):
        if _norm(leftover) in seen_paths:
            continue
        slug = leftover.name
        instance_id = _instance_id("retired", slug=slug)
        if instance_id in seen_ids:
            continue
        items.append(
            _instance_payload(
                instance_id=instance_id,
                kind="retired",
                branch="",
                path=leftover,
                display_path=_display_path(leftover, layout.integration_root),
                head="",
                current=False,
                legacy=_is_legacy_path(leftover, layout.legacy_siblings),
                dirty=False,
                checked_out=False,
                observation={},
            )
        )
        seen_ids.add(instance_id)

    if identity_only:
        # Only colliding names need alive ordering to preserve the full list's
        # suffix assignment (e.g. detached checkouts with the same leaf name).
        bases = [instance_short_name_base(kind=item["kind"], branch=item["branch"],
                                         path_name=Path(item["path"]).name if item["path"] else "")
                 for item in items]
        if len(set(bases)) != len(bases):
            # Alive ordering can also change generated-suffix collisions with
            # another base (foo-2), so preserve it for this exceptional case.
            for item in items:
                if item["checkedOut"]:
                    item["alive"] = bool(_runtime_observation(Path(item["path"])).get("alive"))
    items.sort(key=_instance_sort_key)
    assign_instance_display_names(items)
    current_id = next((item["id"] for item in items if item["current"]), "main")
    current_display = current_instance_display(items)
    identity = {
        "schemaVersion": 1,
        "currentId": current_id,
        "currentShortName": current_display["shortName"],
        "currentWorkbenchTitle": current_display["workbenchTitle"],
        "currentLauncherTitle": current_display["launcherTitle"],
    }
    if identity_only:
        return identity
    return {**identity, "integrationRoot": str(layout.integration_root),
            "branchPool": str(layout.branch_pool), "items": items}


def _legacy_sibling_roots(integration_root: Path) -> tuple[Path, ...]:
    parent = integration_root.parent
    roots = (
        parent / LEGACY_FIXED_SIBLING_NAME,
        parent / f"{integration_root.name}-worktrees",
    )
    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = _norm(root)
        if key in seen:
            continue
        seen.add(key)
        unique.append(root)
    return tuple(unique)


def _classify_checkout(
    worktree_root: Path,
    *,
    integration_root: Path,
    branch_pool: Path,
    retired_pool: Path,
    legacy_siblings: tuple[Path, ...],
) -> tuple[CheckoutRole, str]:
    if _same_path(worktree_root, integration_root):
        return "main", ""
    if _is_relative_to(worktree_root, retired_pool):
        return "retired", _relative_slug(worktree_root, retired_pool)
    if _is_relative_to(worktree_root, branch_pool):
        return "task", _relative_slug(worktree_root, branch_pool)
    for sibling in legacy_siblings:
        if _is_relative_to(worktree_root, sibling):
            return "legacy_task", _relative_slug(worktree_root, sibling)
    return "unknown", ""


def _relative_slug(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _resolve_git_common_dir(checkout: Path) -> Path:
    raw = _git_text(checkout, "rev-parse", "--git-common-dir")
    common = Path(raw)
    if not common.is_absolute():
        common = checkout / common
    return common.resolve()


def _git_path(checkout: Path, *args: str) -> Path:
    return Path(_git_text(checkout, *args)).resolve()


def _git_text(checkout: Path, *args: str) -> str:
    result = git_process.run_git(
        list(args),
        cwd=str(checkout),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        detail = str(result.stderr or result.stdout or "").strip()
        raise BranchWorkspaceError(
            f"无法从 {checkout} 解析 Git 工作区：{detail or 'git command failed'}"
        )
    value = str(result.stdout or "").strip()
    if not value:
        raise BranchWorkspaceError(f"Git {' '.join(args)} 返回空路径：{checkout}")
    return value


def _same_path(left: Path, right: Path) -> bool:
    return _norm(left) == _norm(right)


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _nearest_git_dir(start: Path) -> Path | None:
    current = Path(start).resolve()
    for _ in range(12):
        if (current / ".git").exists():
            return current
        parent = current.parent
        if parent == current:
            return None
        current = parent
    return None


def _norm(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _safe_slug(value: str) -> str:
    raw = str(value or "").strip().replace("\\", "/")
    path = Path(raw)
    if (
        not raw
        or path.is_absolute()
        or any(part in {"", ".", "..", RETIRED_DIR_NAME} for part in Path(raw).parts)
    ):
        raise BranchWorkspaceError(f"非法 worktree slug：{value or '<empty>'}")
    return Path(*Path(raw).parts).as_posix()


def _run_git(checkout: Path, *args: str) -> str:
    result = git_process.run_git(
        list(args),
        cwd=str(checkout),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        detail = str(result.stderr or result.stdout or "").strip()
        raise BranchWorkspaceError(
            f"无法从 {checkout} 执行 Git {' '.join(args)}：{detail or 'git command failed'}"
        )
    return str(result.stdout or "").strip()


def _write_legacy_pointer(sibling: Path, branch_pool: Path) -> None:
    remaining = [item for item in sibling.iterdir() if item.name not in {"MOVED.txt", "README.txt"}]
    if remaining:
        return
    notice = (
        "This legacy sibling worktree folder is no longer the write target.\n"
        f"New checkouts belong in: {branch_pool}\n"
    )
    (sibling / "MOVED.txt").write_text(notice, encoding="utf-8")


def _registered_worktrees(integration_root: Path) -> list[dict[str, str]]:
    result = git_process.run_git(
        ["worktree", "list", "--porcelain"],
        cwd=str(integration_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        detail = str(result.stderr or result.stdout or "").strip()
        raise BranchWorkspaceError(f"无法列出 worktree：{detail or 'git worktree list failed'}")
    entries: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for raw_line in str(result.stdout or "").splitlines():
        line = raw_line.strip()
        if not line:
            if current:
                entries.append(current)
                current = {}
            continue
        if " " not in line:
            current[line] = "true"
            continue
        key, value = line.split(" ", 1)
        current[key] = value.strip()
    if current:
        entries.append(current)
    return entries


def _local_branch_refs(integration_root: Path) -> list[tuple[str, str]]:
    # Git's unique abbreviation searches the object database for every ref.
    # These heads are display-only, just like registered worktree heads.
    result = git_process.run_git(
        ["for-each-ref", "--format=%(refname:short)%09%(objectname)", "refs/heads"],
        cwd=str(integration_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        detail = str(result.stderr or result.stdout or "").strip()
        raise BranchWorkspaceError(f"无法列出本地分支：{detail or 'git for-each-ref failed'}")
    refs: list[tuple[str, str]] = []
    for raw_line in str(result.stdout or "").splitlines():
        name, separator, head = raw_line.partition("\t")
        if not separator:
            name, _, head = raw_line.partition(" ")
        name = name.strip()
        head = head.strip()
        if name:
            refs.append((name, _short_sha(head)))
    return refs


def _unregistered_pool_dirs(layout: BranchWorkspaceLayout) -> list[Path]:
    leftovers: list[Path] = []
    roots = [layout.branch_pool, *layout.legacy_siblings]
    for root in roots:
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir(), key=lambda item: item.name.lower()):
            if _is_reparse_point(child):
                leftovers.append(child)
                continue
            if not child.is_dir():
                continue
            if child.name == RETIRED_DIR_NAME:
                for retired in sorted(child.iterdir(), key=lambda item: item.name.lower()):
                    if _is_reparse_point(retired):
                        leftovers.append(retired)
                    elif retired.is_dir() and not (retired / ".git").exists():
                        leftovers.append(retired.resolve())
                continue
            if (child / ".git").exists():
                continue
            leftovers.append(child.resolve())
    return leftovers


def _is_reparse_point(path: Path) -> bool:
    """Inspect a pool entry without following a symlink or Windows junction."""

    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        if callable(is_junction) and bool(is_junction()):
            return True
        attributes = int(getattr(path.lstat(), "st_file_attributes", 0) or 0)
        return bool(attributes & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return False


def _worktree_is_dirty(path: Path) -> bool:
    try:
        if not path.is_dir():
            return False
        result = git_process.run_git(
            ["status", "--porcelain=v1", "-z", "--untracked-files=no"],
            cwd=str(path),
            capture_output=True,
            check=False,
            timeout=15.0,
        )
    except subprocess.TimeoutExpired:
        return True
    except OSError:
        return False
    except Exception:
        return True
    if result.returncode != 0:
        return True
    return bool(result.stdout)


def _worktree_dirty_map(paths: list[Path]) -> dict[str, bool]:
    unique: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        key = _norm(path)
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(path)
    if not unique:
        return {}
    if len(unique) < DIRTY_PARALLEL_THRESHOLD:
        return {_norm(path): _worktree_is_dirty(path) for path in unique}

    found: dict[str, bool] = {}
    workers = min(8, len(unique))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_worktree_is_dirty, path): path for path in unique}
        for future in as_completed(futures):
            path = futures[future]
            try:
                found[_norm(path)] = bool(future.result())
            except Exception:
                found[_norm(path)] = True
    return found


def _runtime_observation(path: Path) -> dict[str, Any]:
    from .server_workbench import server_workbench
    server = server_workbench(path)
    if server:
        return {"observedState": "running", "port": server.port,
                "pids": {"backend": server.pid}, "alive": True}
    runtime_root = resolve_project_runtime_home(path)
    launcher_state = _read_json(runtime_root / "launcher" / "state.json")
    manager_state = _read_json(runtime_root / "runtime-manager" / "state.json")
    workbench = launcher_state.get("workbench") if isinstance(launcher_state.get("workbench"), dict) else {}
    observed_state = str(
        workbench.get("observedState")
        or launcher_state.get("observedState")
        or manager_state.get("runtimeState")
        or ""
    ).strip()
    backend_port = _positive_int(
        workbench.get("backendPort") or launcher_state.get("backendPort")
    )
    pids = {
        "backend": _live_pid(workbench.get("backendPid") or launcher_state.get("backendPid")),
        "window": _live_pid(
            workbench.get("browserWindowPid")
            or launcher_state.get("browserWindowPid")
            or launcher_state.get("windowPid")
        ),
        "manager": _live_pid(manager_state.get("managerPid") or launcher_state.get("managerPid")),
    }
    # Stale JSON often keeps observedState=open after this checkout died.
    # A leftover port number may now belong to another instance.
    alive = bool(pids["backend"])
    if not alive and observed_state.lower() in {"open", "running", "healthy"}:
        observed_state = "idle"
    return {
        "observedState": observed_state,
        "port": backend_port,
        "pids": pids,
        "alive": alive,
    }


def _live_pid(value: Any) -> int:
    pid = _positive_int(value)
    return pid if pid and _pid_is_alive(pid) else 0


def _pid_is_alive(pid: int) -> bool:
    if int(pid or 0) <= 0:
        return False
    if os.name == "nt":
        return _pid_is_alive_windows(int(pid))
    try:
        os.kill(int(pid), 0)
    except OSError:
        return False
    return True


def _pid_is_alive_windows(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = None
    for access in (0x1000, 0x0400):
        handle = kernel32.OpenProcess(access, False, int(pid))
        if handle:
            break
    if not handle:
        return False
    try:
        exit_code = wintypes.DWORD()
        if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) == 0:
            return False
        return int(exit_code.value) == 259
    finally:
        kernel32.CloseHandle(handle)


def _instance_payload(
    *,
    instance_id: str,
    kind: str,
    branch: str,
    path: Path | None,
    display_path: str,
    head: str,
    current: bool,
    legacy: bool,
    dirty: bool,
    checked_out: bool,
    observation: dict[str, Any],
    dirty_unknown: bool = False,
) -> dict[str, Any]:
    pids = observation.get("pids") if isinstance(observation.get("pids"), dict) else {}
    alive = bool(observation.get("alive"))
    return {
        "id": instance_id,
        "kind": kind,
        "branch": branch,
        "path": str(path) if path is not None else "",
        "displayPath": display_path,
        "head": head,
        "current": current,
        "legacy": legacy,
        # ``dirty`` stays a plain boolean (native bridge consumers do bool
        # extraction and must never see null). When the worktree was not
        # scanned (foreign checkout or runtime-only inventory), ``dirtyUnknown`` carries
        # the real semantics: the dirty fact is unknown, not clean.
        "dirty": dirty,
        "dirtyUnknown": bool(dirty_unknown),
        "checkedOut": checked_out,
        "alive": alive,
        "observedState": str(observation.get("observedState") or ""),
        "port": int(observation.get("port") or 0),
        "pids": {
            "backend": int(pids.get("backend") or 0),
            "window": int(pids.get("window") or 0),
            "manager": int(pids.get("manager") or 0),
        },
        # An unscanned worktree must never look promotable.
        "promotable": kind == "worktree" and checked_out and bool(head) and not dirty and not dirty_unknown,
    }


def _instance_id(kind: str, *, slug: str = "", branch: str = "") -> str:
    if kind == "main":
        return "main"
    if kind == "worktree":
        return f"worktree:{slug or branch or 'detached'}"
    if kind == "retired":
        return f"retired:{slug or 'unknown'}"
    return f"branch:{branch or 'unnamed'}"


def _instance_kind(role: CheckoutRole) -> str:
    if role == "main":
        return "main"
    if role == "retired":
        return "retired"
    return "worktree"


def _display_branch(branch_ref: str) -> str:
    text = str(branch_ref or "").strip()
    if text.startswith("refs/heads/"):
        return text.removeprefix("refs/heads/")
    return text


def _display_path(path: Path, integration_root: Path) -> str:
    resolved = path.resolve()
    try:
        relative = resolved.relative_to(integration_root.resolve())
        return "." if str(relative) == "." else relative.as_posix()
    except ValueError:
        pass
    try:
        relative = resolved.relative_to(integration_root.parent.resolve())
        return f"../{relative.as_posix()}"
    except ValueError:
        return resolved.as_posix()


def _short_sha(value: str) -> str:
    text = str(value or "").strip()
    return text[:12] if text else ""


def _positive_int(value: Any) -> int:
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, number)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _is_legacy_path(path: Path, legacy_siblings: tuple[Path, ...]) -> bool:
    return any(_is_relative_to(path, sibling) for sibling in legacy_siblings)


def _instance_sort_key(item: dict[str, Any]) -> tuple[int, int, str]:
    kind_rank = {"main": 0, "worktree": 1, "local_branch": 2, "retired": 3}.get(str(item.get("kind") or ""), 9)
    alive_rank = 0 if item.get("alive") else 1
    return (kind_rank, alive_rank, str(item.get("branch") or item.get("id") or "").lower())
