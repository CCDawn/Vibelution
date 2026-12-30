"""Native project discovery and SDK must agree on the running release."""
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.infrastructure import server_workbench as sw
from core.infrastructure.branch_workspace import _runtime_observation
from core.assistant_runtime.local_project_client import LocalAssistantBackendClient


@pytest.fixture
def service(tmp_path, monkeypatch):
    import vibelution_storage

    home = tmp_path / ".local/share/vibelution-server"
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(sw.sys, "platform", "linux")
    root = home / "releases/vibe-aaaaaaaaa"
    root.mkdir(parents=True)
    config = home / "operator/server.toml"
    config.parent.mkdir()
    config.touch()
    (home / "runtime.env").write_text(
        f"VIBELUTION_CONFIG_PATH={config}\nVIBELUTION_PROJECTS_HOME={home}/projects\n"
        f"VIBELUTION_DATA_HOME={home}/state/data\n")
    monkeypatch.setattr(sw.subprocess, "check_output", lambda *args, **kw: b"61")
    conn = SimpleNamespace(status="LISTEN", laddr=("127.0.0.1", 8080))
    proc = SimpleNamespace(cwd=lambda: str(root), create_time=lambda: 234,
        cmdline=lambda: ["python", "scripts/web_workbench.py", "--host", "127.0.0.1", "--port", "8080"],
        net_connections=lambda kind: [conn])
    monkeypatch.setattr(sw.psutil, "Process", lambda pid: proc)
    monkeypatch.setattr(vibelution_storage, "resolve_project_storage_paths",
                        lambda *a, **kw: SimpleNamespace(runtime=home))
    marker = home / "running-code-fingerprint.json"
    marker.write_text(json.dumps(dict(projectRoot=str(root), pid=61, createTime=234, runningHead="a"*40)))
    return root, marker, conn


def test_live_service_has_one_native_route(service):
    root, _, _ = service
    assert _runtime_observation(root)["pids"]["backend"] == 61
    assert LocalAssistantBackendClient._runtime_descriptor(SimpleNamespace(project_root=root)) == {
        "baseUrl": "http://127.0.0.1:8080", "runtimeSourceRevision": "a"*40}


@pytest.mark.parametrize("key,value", [("pid", 76), ("createTime", 0), ("runningHead", "b"*40),
                                       ("projectRoot", "/another")])
def test_stale_fingerprint(service, key, value):
    root, marker, _ = service
    marker.write_text(json.dumps({**json.loads(marker.read_text()), key: value}))
    assert sw.server_workbench(root) is None


def test_other_listener_and_unrelated_checkout(service):
    root, _, conn = service
    conn.laddr = ("127.0.0.1", 8099)
    assert sw.server_workbench(root) is None
    assert sw.server_workbench(root.parent) is None


@pytest.fixture
def pinned_release(service, monkeypatch):
    from core.web.services import code_freshness

    first_root, marker, _ = service
    repo = Path.home() / "dev-projects/Vibelution-dev"
    repo.mkdir(parents=True)
    env = {
        "PATH": os.defpath,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Fixture",
        "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_NAME": "Fixture",
        "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    }

    def git(cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, env=env, text=True,
                              capture_output=True, check=True).stdout.strip()

    git(repo, "init", "--quiet")
    git(repo, "commit", "--allow-empty", "--quiet", "-m", "original release")
    anchor = git(repo, "rev-parse", "HEAD")
    root = first_root.with_name("vibe-" + anchor[:9])
    git(repo, "worktree", "add", "--quiet", "--detach", str(root), anchor)
    git(repo, "commit", "--allow-empty", "--quiet", "-m", "later release")
    revision = git(repo, "rev-parse", "HEAD")
    git(root, "switch", "--quiet", "--detach", revision)
    sw.psutil.Process(61).cwd = lambda: str(root)
    monkeypatch.setattr(sw.subprocess, "check_output", lambda *args, **kw: str(os.getpid()).encode())
    monkeypatch.setattr(code_freshness, "running_code_fingerprint_path", lambda _: marker)
    monkeypatch.setattr(code_freshness, "capture_process_identity", lambda _: {"createTime": 234})
    monkeypatch.setattr(code_freshness, "_capture_git_text", lambda cwd, args: git(cwd, *args))
    monkeypatch.setattr(code_freshness, "_dirty_tree_summary", lambda _: {"dirty": False, "dirtyTreeDigest": ""})

    def publish(pin):
        monkeypatch.setenv(sw.PINNED_RELEASE_HEAD_ENV, pin)
        assert code_freshness.write_running_code_fingerprint(project_root=root)["written"]

    return root, repo, revision, anchor, git, publish


def test_pinned_in_place_release_requires_the_service_startup_pin(pinned_release, service):
    root, _, revision, _, _, publish = pinned_release
    for pin in ("", revision[:9], "c" * 40):
        publish(pin)
        assert sw.server_workbench(root) is None
    publish(revision)
    assert sw.server_workbench(root).revision == revision
    assert _runtime_observation(root)["pids"]["backend"] == os.getpid()
    assert LocalAssistantBackendClient._runtime_descriptor(SimpleNamespace(project_root=root)) == {
        "baseUrl": "http://127.0.0.1:8080", "runtimeSourceRevision": revision}
    service[2].laddr = ("127.0.0.1", 8099)
    assert sw.server_workbench(root) is None


@pytest.mark.parametrize("mismatch", ["disk_head", "foreign_repo", "backlink", "unrelated_history", "symlink"])
def test_pinned_release_rejects_unverified_git_identity(pinned_release, mismatch):
    root, repo, revision, anchor, git, publish = pinned_release
    publish(revision)
    if mismatch == "disk_head":
        git(root, "switch", "--quiet", "--detach", anchor)
    elif mismatch == "foreign_repo":
        # The linked checkout remains valid Git but its common dir is no
        # longer at the one approved integration repository path.
        git_dir = Path(git(root, "rev-parse", "--absolute-git-dir"))
        foreign = repo.with_name("another-project")
        repo.rename(foreign)
        (root / ".git").write_text(f"gitdir: {foreign / git_dir.relative_to(repo)}\n")
        repo.mkdir()
        git(repo, "init", "--quiet")
    elif mismatch == "backlink":
        git_dir = Path(git(root, "rev-parse", "--absolute-git-dir"))
        (git_dir / "gitdir").write_text(str(repo / ".git"))
    elif mismatch == "unrelated_history":
        tree = git(root, "rev-parse", "HEAD^{tree}")
        unrelated = git(root, "commit-tree", tree, "-m", "unrelated release")
        git(root, "switch", "--quiet", "--detach", unrelated)
        publish(unrelated)
    else:
        moved = root.with_name("moved-checkout")
        root.rename(moved)
        root.symlink_to(moved, target_is_directory=True)
    assert sw.server_workbench(root) is None


def test_readback_uses_verified_instance_only(tmp_path, monkeypatch):
    import vibelution_storage
    from core.web.services.external_management.storage import management_home
    root = tmp_path / "repo"
    target = tmp_path / "projects/runtime"
    active = SimpleNamespace(project_root=root, data=tmp_path / "state/data", runtime=target)
    monkeypatch.setattr(sw, "server_workbench", lambda _: SimpleNamespace(home=tmp_path))
    monkeypatch.setattr(vibelution_storage, "resolve_project_storage_paths",
                        lambda root, projects_home=None: SimpleNamespace(
                            runtime=target if projects_home else tmp_path / "other"))
    assert management_home(root, active_paths=active) == target / "external_management"
    active.runtime = tmp_path / "wrong"
    with pytest.raises(ValueError):
        management_home(root, active_paths=active)
