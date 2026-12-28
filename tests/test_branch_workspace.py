from __future__ import annotations

import os
import inspect
import json
import subprocess
from pathlib import Path

import pytest

from core.infrastructure import branch_workspace as workspace
from core.infrastructure.git_fileread import read_git_identity, read_git_layout
from core.infrastructure.branch_workspace import (
    BranchWorkspaceError,
    allocate_worktree_path,
    list_branch_instances,
    migrate_legacy_branch_workspaces,
    resolve_branch_workspace,
)
from core.launcher import branch_instance_cleanup as cleanup


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr or result.stdout)
    return result.stdout.strip()


def _init_repo(root: Path) -> Path:
    root.mkdir(parents=True)
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "workspace@example.local")
    _git(root, "config", "user.name", "Workspace Test")
    (root / "README.md").write_text("base\n", encoding="utf-8")
    nested = root / "pkg"
    nested.mkdir()
    (nested / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "base")
    return root


def test_resolve_from_main_uses_in_repo_pool(tmp_path):
    project = _init_repo(tmp_path / "OtherApp")

    layout = resolve_branch_workspace(project)

    assert layout.role == "main"
    assert layout.slug == ""
    assert layout.integration_root == project.resolve()
    assert layout.branch_pool == project.resolve() / ".worktrees"
    assert layout.retired_pool == project.resolve() / ".worktrees" / "_retired"
    assert layout.legacy_sibling == tmp_path / "Vibelution-worktrees"


def test_three_checkouts_share_the_same_branch_pool(tmp_path):
    project = _init_repo(tmp_path / "OtherApp")
    in_pool = project / ".worktrees" / "feat-task"
    legacy_fixed = tmp_path / "Vibelution-worktrees" / "legacy-fixed"
    legacy_named = tmp_path / "OtherApp-worktrees" / "legacy-named"
    in_pool.parent.mkdir(parents=True)
    legacy_fixed.parent.mkdir(parents=True)
    legacy_named.parent.mkdir(parents=True)
    _git(project, "worktree", "add", "-b", "codex/feat-task", str(in_pool))
    _git(project, "worktree", "add", "-b", "codex/legacy-fixed", str(legacy_fixed))
    _git(project, "worktree", "add", "-b", "codex/legacy-named", str(legacy_named))

    from_main = resolve_branch_workspace(project)
    from_nested = resolve_branch_workspace(project / "pkg")
    from_task = resolve_branch_workspace(in_pool)
    from_legacy_fixed = resolve_branch_workspace(legacy_fixed)
    from_legacy_named = resolve_branch_workspace(legacy_named)

    pools = {
        from_main.branch_pool,
        from_nested.branch_pool,
        from_task.branch_pool,
        from_legacy_fixed.branch_pool,
        from_legacy_named.branch_pool,
    }
    roots = {
        from_main.integration_root,
        from_nested.integration_root,
        from_task.integration_root,
        from_legacy_fixed.integration_root,
        from_legacy_named.integration_root,
    }
    assert pools == {project.resolve() / ".worktrees"}
    assert roots == {project.resolve()}
    assert from_main.role == "main"
    assert from_nested.role == "main"
    assert from_task.role == "task"
    assert from_task.slug == "feat-task"
    assert from_legacy_fixed.role == "legacy_task"
    assert from_legacy_fixed.slug == "legacy-fixed"
    assert from_legacy_named.role == "legacy_task"
    assert from_legacy_named.slug == "legacy-named"


def test_retired_checkout_is_classified_but_not_a_task(tmp_path):
    project = _init_repo(tmp_path / "OtherApp")
    retired = project / ".worktrees" / "_retired" / "old-task"
    retired.parent.mkdir(parents=True)
    _git(project, "worktree", "add", "-b", "codex/old-task", str(retired))

    layout = resolve_branch_workspace(retired)

    assert layout.role == "retired"
    assert layout.slug == "old-task"
    assert layout.branch_pool == project.resolve() / ".worktrees"


def test_clone_without_extra_worktrees_still_points_at_in_repo_pool(tmp_path):
    project = _init_repo(tmp_path / "portable-clone")

    layout = resolve_branch_workspace(project)

    assert layout.branch_pool == project.resolve() / ".worktrees"
    assert not any(
        part.lower() == "desktop" for part in layout.branch_pool.parts
    )
    assert "Vibelution-worktrees" not in layout.branch_pool.parts


def test_missing_or_non_git_checkout_raises(tmp_path):
    missing = tmp_path / "missing"
    plain = tmp_path / "plain"
    plain.mkdir()

    with pytest.raises(BranchWorkspaceError, match="checkout 不存在"):
        resolve_branch_workspace(missing)
    with pytest.raises(BranchWorkspaceError, match="无法从"):
        resolve_branch_workspace(plain)


@pytest.mark.parametrize(
    ("role", "slug", "branch", "short_name", "instance_id"),
    [
        ("main", "", "main", "main", "main"),
        ("task", "test", "codex/test", "branch+codex/test", "worktree:test"),
        ("retired", "old", "codex/old", "retired+codex/old", "retired:old"),
        ("task", "test", "HEAD", "branch+checkout", "worktree:test"),
    ],
)
def test_current_identity_skips_dirty_and_runtime_scans(
    tmp_path, monkeypatch, role, slug, branch, short_name, instance_id,
):
    root = tmp_path / "checkout"
    layout = workspace.BranchWorkspaceLayout(
        checkout=root, worktree_root=root, integration_root=tmp_path,
        git_common_dir=tmp_path / ".git", branch_pool=tmp_path / ".worktrees",
        retired_pool=tmp_path / ".worktrees" / "_retired",
        legacy_siblings=(), role=role, slug=slug,
    )
    monkeypatch.setattr(workspace, "resolve_branch_workspace", lambda checkout: layout)
    calls = []

    def no_inventory(*args, **kwargs):
        raise AssertionError("window title must not scan dirty state or runtime")

    entry = {"worktree": str(root), "branch": f"refs/heads/{branch}"}
    if branch == "HEAD":
        entry = {"worktree": str(root), "detached": "true"}
    monkeypatch.setattr(workspace, "_registered_worktrees", lambda root: calls.append(root) or [entry])
    monkeypatch.setattr(workspace, "_local_branch_refs", lambda root: [])
    monkeypatch.setattr(workspace, "_unregistered_pool_dirs", lambda layout: [])
    monkeypatch.setattr(workspace, "_classify_checkout", lambda *args, **kwargs: (role, slug))
    for name in ("_worktree_dirty_map", "_runtime_observation"):
        monkeypatch.setattr(workspace, name, no_inventory)
    identity = workspace.current_branch_instance_identity(root)
    assert identity["currentId"] == instance_id
    assert identity["currentShortName"] == short_name
    assert identity["currentWorkbenchTitle"] == workspace.workbench_window_title(short_name)
    assert identity["currentLauncherTitle"] == "Vibelution 启动管理"
    assert "items" not in identity
    assert len(calls) == (0 if role == "main" else 1)


def test_identity_preserves_detached_and_generated_suffix_collisions(tmp_path, monkeypatch):
    paths = [tmp_path / "a" / "repo", tmp_path / "b" / "repo", tmp_path / "c" / "other"]
    layout = workspace.BranchWorkspaceLayout(
        checkout=paths[1], worktree_root=paths[1], integration_root=tmp_path,
        git_common_dir=tmp_path / ".git", branch_pool=tmp_path / ".worktrees",
        retired_pool=tmp_path / ".worktrees" / "_retired",
        legacy_siblings=(), role="unknown", slug="",
    )
    monkeypatch.setattr(workspace, "resolve_branch_workspace", lambda checkout: layout)
    monkeypatch.setattr(workspace, "_registered_worktrees", lambda root: [
        {"worktree": str(paths[0]), "detached": "true"},
        {"worktree": str(paths[1]), "detached": "true"},
        {"worktree": str(paths[2]), "branch": "refs/heads/repo-2"},
    ])
    monkeypatch.setattr(workspace, "_classify_checkout", lambda *args, **kwargs: ("unknown", ""))
    monkeypatch.setattr(workspace, "_local_branch_refs", lambda root: [])
    monkeypatch.setattr(workspace, "_unregistered_pool_dirs", lambda layout: [])
    monkeypatch.setattr(workspace, "_worktree_dirty_map", lambda paths: {})
    monkeypatch.setattr(workspace, "_runtime_observation", lambda path: {"alive": path == paths[2]})
    full = list_branch_instances(paths[1])
    assert full["currentShortName"] == "branch+repo-3"

    def no_dirty(*args):
        raise AssertionError("even colliding titles must not scan dirtiness")

    monkeypatch.setattr(workspace, "_worktree_dirty_map", no_dirty)
    identity = workspace.current_branch_instance_identity(paths[1])
    assert identity == {key: full[key] for key in identity}


def test_list_branch_instances_covers_worktrees_and_local_refs(tmp_path):
    project = _init_repo(tmp_path / "OtherApp")
    in_pool = project / ".worktrees" / "feat-task"
    leftover = project / ".worktrees" / "shell-only"
    in_pool.parent.mkdir(parents=True)
    leftover.mkdir()
    _git(project, "worktree", "add", "-b", "codex/feat-task", str(in_pool))
    _git(project, "branch", "codex/not-open")
    (in_pool / ".runtime" / "launcher").mkdir(parents=True)
    (in_pool / ".runtime" / "launcher" / "state.json").write_text(
        '{"observedState":"open","workbench":{"backendPort":8011,"backendPid":4242}}',
        encoding="utf-8",
    )

    payload = list_branch_instances(project)
    by_id = {item["id"]: item for item in payload["items"]}

    assert payload["branchPool"] == str((project / ".worktrees").resolve())
    assert payload["currentId"] == "main"
    assert {item["id"] for item in payload["items"]} >= {
        "main",
        "worktree:feat-task",
        "branch:codex/not-open",
        "retired:shell-only",
    }
    assert by_id["main"]["kind"] == "main"
    assert by_id["main"]["current"] is True
    assert by_id["main"]["shortName"] == "main"
    assert by_id["main"]["workbenchTitle"] == "Vibelution 工作台"
    assert by_id["main"]["launcherTitle"] == "Vibelution 启动管理"
    assert by_id["worktree:feat-task"]["shortName"] == "branch+codex/feat-task"
    assert by_id["worktree:feat-task"]["workbenchTitle"] == "Vibelution 测试工作台"
    assert payload["currentShortName"] == "main"
    assert payload["currentWorkbenchTitle"] == "Vibelution 工作台"
    assert by_id["worktree:feat-task"]["legacy"] is False
    assert by_id["worktree:feat-task"]["alive"] is False
    assert by_id["worktree:feat-task"]["observedState"] == "idle"
    assert by_id["worktree:feat-task"]["port"] == 8011
    assert by_id["worktree:feat-task"]["pids"]["backend"] == 0
    assert by_id["worktree:feat-task"]["promotable"] is True
    assert by_id["branch:codex/not-open"]["checkedOut"] is False
    assert by_id["branch:codex/not-open"]["head"] == _git(project, "rev-parse", "codex/not-open")[:12]
    assert by_id["retired:shell-only"]["promotable"] is False
    assert len(payload["items"]) == len({item["id"] for item in payload["items"]})


def test_local_branch_refs_do_not_search_the_object_database_for_abbreviations(tmp_path, monkeypatch):
    commit = "1234567890abcdef1234567890abcdef12345678"
    calls = []

    def run_git(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, f"codex/task\t{commit}\n", "")

    monkeypatch.setattr(workspace.git_process, "run_git", run_git)

    assert workspace._local_branch_refs(tmp_path) == [("codex/task", commit[:12])]
    assert calls == [["for-each-ref", "--format=%(refname:short)%09%(objectname)", "refs/heads"]]


def test_pool_external_nested_worktrees_get_distinct_ids(tmp_path):
    project = _init_repo(tmp_path / "OtherApp")
    one = tmp_path / "codex-wt" / "chat-preview" / "Vibelution"
    two = tmp_path / "codex-wt" / "nav-preview" / "Vibelution"
    one.parent.parent.mkdir(parents=True, exist_ok=True)
    two.parent.parent.mkdir(parents=True, exist_ok=True)
    _git(project, "worktree", "add", "-b", "codex/chat-preview", str(one))
    _git(project, "worktree", "add", "-b", "codex/nav-preview", str(two))

    payload = list_branch_instances(project)
    by_branch = {item["branch"]: item for item in payload["items"] if item.get("branch")}

    chat = by_branch["codex/chat-preview"]
    nav = by_branch["codex/nav-preview"]
    # Nested sibling checkouts share the leaf dir name; ids must still be
    # distinct (path-derived fallback), or registry overlays merge unrelated
    # branches into one key and the launcher renders duplicate rows.
    assert chat["id"] != nav["id"]
    assert chat["id"].startswith("worktree:")
    assert "chat-preview" in chat["id"].lower()
    assert "nav-preview" in nav["id"].lower()
    assert len(payload["items"]) == len({item["id"] for item in payload["items"]})
    # Display names stay branch-driven regardless of the path-derived id.
    assert chat["shortName"] == "branch+codex/chat-preview"
    assert nav["shortName"] == "branch+codex/nav-preview"


def test_window_titles_follow_environment_without_changing_checkout_identity(tmp_path):
    project = _init_repo(tmp_path / "Vibelution-dev")
    short = _git(project, "rev-parse", "--short=9", "HEAD")
    release = tmp_path / "releases" / f"vibe-{short}"
    task = project / ".worktrees" / "sample"
    _git(project, "worktree", "add", "--detach", str(release))
    _git(project, "worktree", "add", "-b", release.name, str(task))

    inventory = list_branch_instances(project)
    for root, expected in (
        (project, "Vibelution 开发工作台"),
        (release, "Vibelution 工作台"),
        (task, "Vibelution 测试工作台"),
    ):
        row = next(item for item in inventory["items"] if item["path"] == str(root))
        identity = workspace.current_branch_instance_identity(root)
        assert row["workbenchTitle"] == identity["currentWorkbenchTitle"] == expected
        assert row["id"] == identity["currentId"]
        assert row["shortName"] == identity["currentShortName"]
        assert identity["currentLauncherTitle"] == "Vibelution 启动管理"


def test_pool_external_detached_checkout_short_name_stays_leaf(tmp_path):
    project = _init_repo(tmp_path / "OtherApp")
    external = tmp_path / "codex-wt" / "spike-detached" / "Vibelution"
    external.parent.parent.mkdir(parents=True, exist_ok=True)
    _git(project, "worktree", "add", "--detach", str(external))

    payload = list_branch_instances(project)
    detached = next(
        item for item in payload["items"] if item.get("branch") == "detached"
    )

    # The id fallback is a normalized absolute path; the display name must be
    # built from the checkout's leaf directory name instead of the id.
    assert detached["id"].startswith("worktree:")
    assert "codex-wt" in detached["id"].lower()
    short_name = detached["shortName"]
    assert short_name == "branch+Vibelution"
    assert "/" not in short_name
    assert ":" not in short_name
    assert "\\" not in short_name
    assert detached["workbenchTitle"] == "Vibelution 测试工作台"
    assert detached["launcherTitle"] == "Vibelution 启动管理"


def test_pool_reparse_entry_is_removed_without_touching_external_target(tmp_path):
    project = _init_repo(tmp_path / "OtherApp")
    pool_entry = project / ".worktrees" / "external-link"
    external = tmp_path / "external-data"
    sentinel = external / "must-survive.txt"
    pool_entry.parent.mkdir(parents=True)
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("keep", encoding="utf-8")
    try:
        pool_entry.symlink_to(external, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory reparse link unavailable: {exc}")

    layout = resolve_branch_workspace(project)
    leftovers = workspace._unregistered_pool_dirs(layout)
    assert pool_entry in leftovers
    assert external not in leftovers

    cleanup._remove_worktree(project, pool_entry)

    assert not os.path.lexists(str(pool_entry))
    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_allocate_worktree_path_uses_in_repo_pool(tmp_path):
    project = _init_repo(tmp_path / "OtherApp")

    allocated = allocate_worktree_path(project, "feat-task")

    assert allocated == (project / ".worktrees" / "feat-task").resolve()
    assert allocated.parent.is_dir()


def test_migrate_moves_legacy_worktree_and_retires_shell_dirs(tmp_path):
    project = _init_repo(tmp_path / "OtherApp")
    legacy = tmp_path / "Vibelution-worktrees" / "feat-task"
    leftover = tmp_path / "Vibelution-worktrees" / "dead-shell"
    leftover.mkdir(parents=True)
    _git(project, "worktree", "add", "-b", "codex/feat-task", str(legacy))

    report = migrate_legacy_branch_workspaces(project, skip_alive=True)

    moved = project / ".worktrees" / "feat-task"
    retired = project / ".worktrees" / "_retired" / "dead-shell"
    assert moved.is_dir()
    assert retired.is_dir()
    assert not legacy.exists()
    assert not leftover.exists()
    assert any(item["to"] == str(moved.resolve()) for item in report["moved"])
    assert any(item["to"] == str(retired.resolve()) for item in report["retired"])
    listed = _git(project, "worktree", "list", "--porcelain").replace("\\", "/")
    assert moved.resolve().as_posix() in listed
    assert (tmp_path / "Vibelution-worktrees" / "MOVED.txt").is_file()


def test_migrate_skips_alive_legacy_worktree(tmp_path, monkeypatch):
    project = _init_repo(tmp_path / "OtherApp")
    legacy = tmp_path / "Vibelution-worktrees" / "live-task"
    _git(project, "worktree", "add", "-b", "codex/live-task", str(legacy))
    state = legacy / ".runtime" / "launcher"
    state.mkdir(parents=True)
    (state / "state.json").write_text('{"observedState":"open","backendPid":99}', encoding="utf-8")
    monkeypatch.setattr(workspace, "_pid_is_alive", lambda pid: int(pid) == 99)

    report = migrate_legacy_branch_workspaces(project, skip_alive=True)

    assert legacy.is_dir()
    assert not (project / ".worktrees" / "live-task").exists()
    assert any(item["reason"] == "instance_alive" for item in report["skipped"])


def test_stale_runtime_json_is_not_alive(tmp_path):
    project = _init_repo(tmp_path / "OtherApp")
    in_pool = project / ".worktrees" / "stale-task"
    in_pool.parent.mkdir(parents=True)
    _git(project, "worktree", "add", "-b", "codex/stale-task", str(in_pool))
    (in_pool / ".runtime" / "launcher").mkdir(parents=True)
    (in_pool / ".runtime" / "launcher" / "state.json").write_text(
        '{"observedState":"open","backendPid":99,"backendPort":8011}',
        encoding="utf-8",
    )

    payload = list_branch_instances(project)
    item = next(entry for entry in payload["items"] if entry["id"] == "worktree:stale-task")

    assert item["alive"] is False
    assert item["observedState"] == "idle"
    assert item["pids"]["backend"] == 0


def test_resolver_source_does_not_hardcode_user_or_desktop_paths():
    source = inspect.getsource(workspace)
    assert "Path.home" not in source
    assert "expanduser" not in source
    assert "Desktop" not in source
    assert "Users\\" not in source
    assert "Users/" not in source
    assert "USERPROFILE" not in source


def test_worktree_is_dirty_skips_invalid_cwd(tmp_path, monkeypatch):
    missing = tmp_path / "not-a-dir"
    file_path = tmp_path / "not-a-dir.txt"
    file_path.write_text("x", encoding="utf-8")

    def boom(*_args, **_kwargs):
        raise NotADirectoryError(267, "目录名称无效")

    monkeypatch.setattr(workspace.git_process, "run_git", boom)

    assert workspace._worktree_is_dirty(missing) is False
    assert workspace._worktree_is_dirty(file_path) is False
    assert workspace._worktree_is_dirty(tmp_path) is False


def test_worktree_dirty_map_dedupes_paths_and_parallelizes(tmp_path, monkeypatch):
    calls: list[str] = []

    def fake_dirty(path):
        calls.append(str(path))
        return False

    monkeypatch.setattr(workspace, "_worktree_is_dirty", fake_dirty)
    first = tmp_path / "one"
    second = tmp_path / "two"
    third = tmp_path / "three"
    fourth = tmp_path / "four"
    for path in (first, second, third, fourth):
        path.mkdir()

    sequential = workspace._worktree_dirty_map([first, first, first])
    assert sequential[workspace._norm(first)] is False
    assert calls.count(str(first)) == 1

    calls.clear()
    monkeypatch.setattr(workspace, "DIRTY_PARALLEL_THRESHOLD", 2)
    parallel = workspace._worktree_dirty_map([first, second, third, fourth, first])
    assert set(parallel) == {
        workspace._norm(first),
        workspace._norm(second),
        workspace._norm(third),
        workspace._norm(fourth),
    }
    assert len(calls) == 4


def test_worktree_is_dirty_fail_closed_on_timeout(tmp_path, monkeypatch):
    import subprocess

    root = tmp_path / "tree"
    root.mkdir()
    called = {"n": 0}

    def boom(*_args, **_kwargs):
        called["n"] += 1
        raise subprocess.TimeoutExpired(cmd="git status", timeout=15)

    monkeypatch.setattr(workspace.git_process, "run_git", boom)
    assert workspace._worktree_is_dirty(root) is True
    assert called["n"] == 1


def test_runtime_only_listing_skips_dirty_scan_but_keeps_checkout_runtime(tmp_path, monkeypatch):
    project = tmp_path / "OtherApp"
    task = project / ".worktrees" / "task"
    legacy_pool = tmp_path / "Vibelution-worktrees"
    legacy = legacy_pool / "legacy"
    foreign = tmp_path / "external" / "OtherApp"
    paths = [project, task, legacy, foreign]
    for path in paths:
        path.mkdir(parents=True, exist_ok=True)
        state = path / ".runtime" / "launcher" / "state.json"
        state.parent.mkdir(parents=True)
        state.write_text(
            json.dumps({"workbench": {
                "observedState": "open", "backendPort": 8007,
                "backendPid": os.getpid(), "browserWindowPid": os.getpid(),
            }}),
            encoding="utf-8",
        )
    layout = workspace.BranchWorkspaceLayout(
        checkout=project, worktree_root=project, integration_root=project,
        git_common_dir=project / ".git", branch_pool=project / ".worktrees",
        retired_pool=project / ".worktrees" / "_retired",
        legacy_siblings=(legacy_pool,), role="main", slug="",
    )
    branches = ["main", "codex/task", "codex/legacy", "codex/external"]
    monkeypatch.setattr(workspace, "resolve_branch_workspace", lambda _checkout: layout)
    monkeypatch.setattr(workspace, "_registered_worktrees", lambda _root: [
        {"worktree": str(path), "branch": f"refs/heads/{branch}", "HEAD": "a" * 40}
        for path, branch in zip(paths, branches)
    ])
    monkeypatch.setattr(workspace, "_local_branch_refs", lambda _root: [])
    monkeypatch.setattr(workspace, "_unregistered_pool_dirs", lambda _layout: [])
    monkeypatch.setattr(workspace, "resolve_project_runtime_home", lambda path: path / ".runtime")

    def no_dirty_scan(_paths):
        raise AssertionError("runtime-only listing must not scan checkout dirtiness")

    monkeypatch.setattr(workspace, "_worktree_dirty_map", no_dirty_scan)
    observed: list[Path] = []
    real_observation = workspace._runtime_observation

    def observe(path):
        observed.append(path)
        return real_observation(path)

    monkeypatch.setattr(workspace, "_runtime_observation", observe)
    payload = list_branch_instances(project, include_dirty=False)

    assert payload["currentId"] == "main"
    assert payload["integrationRoot"] == str(project)
    assert set(observed) == set(paths)
    by_branch = {item["branch"]: item for item in payload["items"]}
    assert by_branch["main"]["id"] == "main"
    assert by_branch["codex/task"]["id"] == "worktree:task"
    assert by_branch["codex/legacy"]["id"] == "worktree:legacy"
    assert by_branch["codex/legacy"]["legacy"] is True
    assert len({item["id"] for item in by_branch.values()}) == len(paths)
    for path, branch in zip(paths, branches):
        item = by_branch[branch]
        assert item["path"] == str(path)
        assert item["dirtyUnknown"] is True
        assert item["promotable"] is False
        assert item["alive"] is True
        assert item["observedState"] == "open"
        assert item["port"] == 8007
        assert item["pids"]["backend"] == os.getpid()
        assert item["pids"]["window"] == os.getpid()


def test_dirty_scan_skips_foreign_worktrees_and_reports_dirty_unknown(tmp_path):
    project = _init_repo(tmp_path / "OtherApp")
    in_pool = project / ".worktrees" / "feat-task"
    foreign = tmp_path / "codex-wt" / "pa-flow" / "Vibelution"
    foreign.parent.parent.mkdir(parents=True, exist_ok=True)
    _git(project, "worktree", "add", "-b", "codex/feat-task", str(in_pool))
    _git(project, "worktree", "add", "-b", "codex/pa-flow", str(foreign))
    # Dirty means tracked changes: the dirty scan ignores untracked files.
    (in_pool / "README.md").write_text("dirty\n", encoding="utf-8")
    (foreign / "README.md").write_text("dirty\n", encoding="utf-8")

    scanned: list[Path] = []
    real_dirty = workspace._worktree_is_dirty

    def spy_dirty(path: Path) -> bool:
        scanned.append(path)
        return real_dirty(path)

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(workspace, "_worktree_is_dirty", spy_dirty)
        payload = list_branch_instances(project)
    finally:
        monkeypatch.undo()

    by_branch = {item["branch"]: item for item in payload["items"] if item.get("branch")}
    task = by_branch["codex/feat-task"]
    foreign_item = by_branch["codex/pa-flow"]

    # Only Git-governed checkouts (main + task) pay for a git status scan; the
    # foreign PA-lane worktree must never be scanned.
    scanned_norm = {workspace._norm(path) for path in scanned}
    assert workspace._norm(project) in scanned_norm
    assert workspace._norm(in_pool) in scanned_norm
    assert workspace._norm(foreign) not in scanned_norm

    assert task["dirty"] is True
    assert task["dirtyUnknown"] is False
    assert task["promotable"] is False
    # The foreign checkout keeps dirty=False (payload stays boolean for native
    # consumers); dirtyUnknown carries the real "not scanned" semantics.
    assert foreign_item["dirty"] is False
    assert foreign_item["dirtyUnknown"] is True
    assert foreign_item["promotable"] is False
    assert by_branch["main"]["dirtyUnknown"] is False


# --- pure file-read layout fast path ---------------------------------------


def _clear_git_discovery_env(monkeypatch) -> None:
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(name, raising=False)


def _forbid_git_children(monkeypatch) -> None:
    _clear_git_discovery_env(monkeypatch)

    def no_git(*_args, **_kwargs):
        raise AssertionError("the file-read fast path must not spawn a git child")

    monkeypatch.setattr(workspace.git_process, "run_git", no_git)


def _git_common_dir(root: Path) -> Path:
    raw = Path(_git(root, "rev-parse", "--git-common-dir"))
    return (raw if raw.is_absolute() else root / raw).resolve()


def test_resolve_layout_from_files_matches_git_for_main_and_linked_worktree(tmp_path, monkeypatch):
    project = _init_repo(tmp_path / "OtherApp")
    in_pool = project / ".worktrees" / "feat-task"
    in_pool.parent.mkdir(parents=True)
    _git(project, "worktree", "add", "-b", "codex/feat-task", str(in_pool))
    # A linked worktree keeps a `.git` pointer file + `commondir`, the main
    # checkout a `.git` directory: both shapes must resolve from files alone.
    assert (in_pool / ".git").is_file()
    assert (project / ".git").is_dir()
    expected = {
        start: (
            Path(_git(start, "rev-parse", "--show-toplevel")).resolve(),
            _git_common_dir(start),
        )
        for start in (project, project / "pkg", in_pool)
    }
    task_commit = _git(in_pool, "rev-parse", "HEAD")
    _forbid_git_children(monkeypatch)

    for start, (toplevel, common_dir) in expected.items():
        layout = resolve_branch_workspace(start)
        assert layout.worktree_root == toplevel
        assert layout.git_common_dir == common_dir
        assert layout.integration_root == project.resolve()
        assert layout.branch_pool == project.resolve() / ".worktrees"
    assert resolve_branch_workspace(project).role == "main"
    assert resolve_branch_workspace(in_pool).role == "task"
    assert resolve_branch_workspace(in_pool).slug == "feat-task"
    # The linked worktree's branch ref lives in the common dir, not in its own
    # per-worktree Git dir: the identity read must follow `commondir`.
    assert read_git_identity(in_pool) == {"headCommit": task_commit, "branchName": "codex/feat-task"}


def test_resolve_layout_from_files_survives_packed_only_refs(tmp_path, monkeypatch):
    project = _init_repo(tmp_path / "OtherApp")
    expected_commit = _git(project, "rev-parse", "HEAD")
    _git(project, "pack-refs", "--all")
    loose_ref = project / ".git" / "refs" / "heads" / "main"
    if loose_ref.exists():
        loose_ref.unlink()
    _clear_git_discovery_env(monkeypatch)

    # Layout needs no ref at all, so the fast path still hits; the identity
    # read cannot see a packed-only ref and steps aside for git.
    assert read_git_identity(project) is None
    assert _git(project, "rev-parse", "HEAD") == expected_commit
    _forbid_git_children(monkeypatch)
    layout = resolve_branch_workspace(project)
    assert layout.role == "main"
    assert layout.worktree_root == project.resolve()
    assert layout.git_common_dir == (project / ".git").resolve()


def test_resolve_layout_from_files_detached_head_has_empty_branch_name(tmp_path, monkeypatch):
    project = _init_repo(tmp_path / "OtherApp")
    _git(project, "checkout", "--detach", "HEAD")
    expected_commit = _git(project, "rev-parse", "HEAD")
    assert _git(project, "branch", "--show-current") == ""
    _forbid_git_children(monkeypatch)

    layout = resolve_branch_workspace(project)
    assert layout.role == "main"
    assert layout.worktree_root == project.resolve()
    assert read_git_identity(project) == {"headCommit": expected_commit, "branchName": ""}


def test_git_env_overrides_step_aside_to_the_git_fallback(tmp_path, monkeypatch):
    project = _init_repo(tmp_path / "OtherApp")
    _clear_git_discovery_env(monkeypatch)
    monkeypatch.setenv("GIT_DIR", str(project / ".git"))

    # GIT_DIR changes git's own discovery; the file walk refuses to answer and
    # the authoritative git commands still resolve the same layout.
    assert read_git_layout(project) is None
    assert read_git_identity(project) is None
    layout = resolve_branch_workspace(project)
    assert layout.worktree_root == project.resolve()
    assert layout.git_common_dir == (project / ".git").resolve()
    assert layout.role == "main"


@pytest.mark.parametrize(
    "shape",
    ["missing", "plain_dir", "garbage_pointer", "empty_pointer", "dir_without_head", "inside_git_dir"],
)
def test_git_fileread_reports_unknown_instead_of_raising(tmp_path, monkeypatch, shape):
    _clear_git_discovery_env(monkeypatch)
    target = tmp_path / "checkout"
    if shape == "plain_dir":
        target.mkdir()
    elif shape == "garbage_pointer":
        target.mkdir()
        (target / ".git").write_text("not a gitdir pointer\n", encoding="utf-8")
    elif shape == "empty_pointer":
        target.mkdir()
        (target / ".git").write_text("gitdir: \n", encoding="utf-8")
    elif shape == "dir_without_head":
        (target / ".git").mkdir(parents=True)
    elif shape == "inside_git_dir":
        project = _init_repo(tmp_path / "OtherApp")
        target = project / ".git" / "refs"

    assert read_git_layout(target) is None
    assert read_git_identity(target) is None
