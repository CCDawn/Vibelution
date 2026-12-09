"""Exercise the workspace against real Git objects, remotes, and conflicts."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.development_workspace import sync

TARGET = "项目/需求.html"


@pytest.fixture
def git_home(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.upper().startswith("GIT_"):
            monkeypatch.delenv(name)
    home = tmp_path / "git-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    # This identity exists only in the pytest temporary home.
    (home / ".gitconfig").write_text("[user]\n\tname = Workspace Test\n\temail = workspace@example.test\n")
    return home


@pytest.fixture
def bare(tmp_path, git_home):
    remote = tmp_path / "remote.git"
    seed = tmp_path / "seed"
    seed.mkdir()
    sync.run_git(tmp_path, "init", "--bare", "--initial-branch=main", str(remote))
    sync.run_git(seed, "init", "--initial-branch=main")
    (seed / ".gitattributes").write_bytes(sync.ATTRIBUTES)
    write(seed, "记忆/指南.md", b"seed\r\n")
    sync.run_git(seed, "add", "--", ".")
    sync.run_git(seed, "commit", "-m", "Seed")
    sync.run_git(seed, "push", str(remote), "main")
    return remote


@pytest.fixture
def peers(tmp_path, bare):
    left, right = tmp_path / "left", tmp_path / "right"
    assert sync.initialize(left, str(bare), "left")["status"] == "synced"
    assert sync.initialize(right, str(bare), "right")["status"] == "synced"
    return left, right


def write(root: Path, relative: str, data: bytes):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def read(root: Path, relative: str) -> bytes:
    return (root / relative).read_bytes()


def repo(root: Path) -> Path:
    return root / ".workspace" / "repository"


def assert_synced(root: Path) -> dict:
    state = sync.sync_once(root)
    assert state["status"] == "synced", state
    assert state["localCommit"] == state["remoteCommit"]
    assert state["lastSuccessAt"]
    return state


def test_bidirectional_different_files_preserve_seed_and_bytes(peers):
    left, right = peers
    assert read(left, "记忆/指南.md") == b"seed\r\n"
    write(left, TARGET, b"first\r\nsecond\r\n")
    write(right, "进度/本周.md", b"progress\n")
    assert_synced(left)
    right_state = assert_synced(right)
    left_state = assert_synced(left)
    assert read(right, TARGET) == b"first\r\nsecond\r\n"
    assert read(left, "进度/本周.md") == b"progress\n"
    assert right_state["contentHash"] == left_state["contentHash"]


@pytest.mark.parametrize("already_exists", [True, False])
def test_binary_merge_conflict_reports_versions_and_can_resolve_edited(peers, already_exists):
    left, right = peers
    if already_exists:
        write(left, TARGET, b"heading\nparagraph\n")
        assert_synced(left)
        assert_synced(right)
    write(left, TARGET, b"left heading\nparagraph\n")
    write(right, TARGET, b"heading\nright paragraph\n")
    assert_synced(left)
    state = sync.sync_once(right)
    assert state["status"] == "conflict", state
    [conflict] = state["conflicts"]
    assert conflict["kind"] == "git"
    assert read(right, conflict["localCopy"]) == b"heading\nright paragraph\n"
    assert read(right, conflict["remoteCopy"]) == b"left heading\nparagraph\n"
    assert (conflict["baseCopy"] is not None) == already_exists
    assert sync.run_git(repo(right), "ls-files", "-u").stdout
    write(right, TARGET, b"left heading\r\nright paragraph\r\n")
    assert sync.sync_once(right)["conflicts"] == state["conflicts"]
    assert read(right, TARGET) == b"left heading\r\nright paragraph\r\n"
    resolved = sync.resolve(right, TARGET, "edited")
    assert resolved["status"] == "synced", resolved
    assert_synced(left)
    assert read(left, TARGET) == b"left heading\r\nright paragraph\r\n"


def test_delete_modify_preserves_absent_stage(peers):
    left, right = peers
    write(left, TARGET, b"base")
    assert_synced(left)
    assert_synced(right)
    (left / TARGET).unlink()
    write(right, TARGET, b"right")
    assert_synced(left)
    state = sync.sync_once(right)
    assert state["status"] == "conflict", state
    [conflict] = state["conflicts"]
    assert conflict["remoteCopy"] is None
    assert read(right, conflict["localCopy"]) == b"right"
    assert sync.resolve(right, TARGET, "remote")["status"] == "synced"
    assert not (right / TARGET).exists()
    assert b"right" in [entry.read_bytes() for entry in (right / "历史").glob("*/*")]


def test_offline_snapshot_committed_before_fetch_and_retries(peers, bare):
    left, right = peers
    absent = bare.with_name("remote-offline.git")
    bare.rename(absent)
    try:
        write(left, TARGET, b"offline")
        state = sync.sync_once(left)
        assert state["status"] == "offline", state
        assert state["message"] == "FETCH_FAILED"
        assert sync.run_git(repo(left), "show", f"HEAD:{TARGET}").stdout == b"offline"
        assert state["localCommit"] != state["remoteCommit"]
    finally:
        absent.rename(bare)
    assert_synced(left)
    assert_synced(right)
    assert read(right, TARGET) == b"offline"


def test_editor_rebuild_during_safe_publish_keeps_both_versions(peers, monkeypatch):
    left, right = peers
    write(left, TARGET, b"base")
    assert_synced(left)
    assert_synced(right)
    write(left, TARGET, b"remote")
    assert_synced(left)
    original_link = os.link

    def link_with_editor_save(source, destination, *args, **kwargs):
        if destination == right / TARGET:
            write(right, TARGET, b"editor draft")
        return original_link(source, destination, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sync.os, "link", link_with_editor_save)
        state = sync.sync_once(right)
    assert state["status"] == "conflict", state
    [conflict] = state["conflicts"]
    assert conflict["kind"] == "concurrent"
    assert read(right, TARGET) == b"editor draft"
    assert read(right, conflict["localCopy"]) == b"editor draft"
    assert read(right, conflict["remoteCopy"]) == b"remote"
    assert read(right, conflict["retainedCopy"]) == b"base"
    write(right, TARGET, b"latest editor draft")
    assert sync.sync_once(right)["status"] == "conflict"
    assert read(right, TARGET) == b"latest editor draft"
    assert sync.resolve(right, TARGET, "local")["status"] == "synced"
    assert_synced(left)
    assert read(left, TARGET) == b"latest editor draft"


@pytest.mark.skipif(os.name == "nt", reason="POSIX open descriptor remains writable across a rename")
def test_editor_open_handle_writes_to_retained_file_and_reports_conflict(peers, monkeypatch):
    left, right = peers
    write(left, TARGET, b"base")
    assert_synced(left)
    assert_synced(right)
    write(left, TARGET, b"remote")
    assert_synced(left)
    original_link = os.link

    with (right / TARGET).open("r+b", buffering=0) as editor:
        def link_after_editor_save(source, destination, *args, **kwargs):
            if destination == right / TARGET:
                editor.write(b"held-handle draft")
            return original_link(source, destination, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(sync.os, "link", link_after_editor_save)
            state = sync.sync_once(right)
    assert state["status"] == "conflict", state
    [conflict] = state["conflicts"]
    assert read(right, conflict["retainedCopy"]) == b"held-handle draft"
    assert read(right, conflict["localCopy"]) == b"held-handle draft"
    assert read(right, conflict["remoteCopy"]) == b"remote"
    assert sync.resolve(right, TARGET, "local")["status"] == "synced"
    assert_synced(left)
    assert read(left, TARGET) == b"held-handle draft"


def test_sync_and_resolve_share_process_lock(peers):
    left, _ = peers
    with sync._lock(left / ".workspace"):
        assert sync.sync_once(left)["message"] == "BUSY"
        assert sync.resolve(left, TARGET, "local")["message"] == "BUSY"
    assert_synced(left)


def test_retries_publication_after_interruption_without_committing_seed_deletion(peers, monkeypatch):
    left, right = peers
    write(left, TARGET, b"new remote document")
    assert_synced(left)
    publish = sync._publish_file

    def fail_on_publication(root, path, expected, data, retained):
        if path == TARGET:
            raise OSError("simulated interruption")
        return publish(root, path, expected, data, retained)

    with monkeypatch.context() as patch:
        patch.setattr(sync, "_publish_file", fail_on_publication)
        state = sync.sync_once(right)
    assert state["status"] == "error", state
    assert state["message"] == "FILESYSTEM_ERROR"
    assert not (right / TARGET).exists()
    assert_synced(right)
    assert_synced(left)
    assert read(right, TARGET) == b"new remote document"
    assert read(left, "记忆/指南.md") == b"seed\r\n"


def test_recovers_after_tree_read_fails_following_merge(peers, monkeypatch):
    left, right = peers
    write(left, TARGET, b"original")
    assert_synced(left)
    previous = assert_synced(right)["localCommit"]
    write(left, TARGET, b"incoming")
    incoming = assert_synced(left)["localCommit"]
    read_tree = sync._tree
    interrupted = False

    def fail_once_after_merge(repository, revision):
        nonlocal interrupted
        if not interrupted and repository == repo(right) and sync._rev(repository) == incoming:
            interrupted = True
            raise OSError("simulated tree read failure after merge")
        return read_tree(repository, revision)

    with monkeypatch.context() as patch:
        patch.setattr(sync, "_tree", fail_once_after_merge)
        state = sync.sync_once(right)
    assert interrupted
    assert state["status"] == "error", state
    assert state["message"] == "FILESYSTEM_ERROR"
    assert read(right, TARGET) == b"original"
    journal = json.loads((right / ".workspace" / "state.json").read_bytes())
    assert journal["_mergeStart"] == previous
    assert TARGET in journal["_mergeExpected"]
    assert assert_synced(right)["localCommit"] == incoming
    assert assert_synced(left)["localCommit"] == incoming
    assert read(right, TARGET) == read(left, TARGET) == b"incoming"


def crash_after_moving_document(root: Path, command: str, choice: str = "") -> Path:
    completed = subprocess.run(
        [
            sys.executable, "-c",
            """
import os
from pathlib import Path
import sys
from scripts.development_workspace import sync

root, command, relative, choice = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
original = os.replace
def exit_after_move(source, target, *args, **kwargs):
    original(source, target, *args, **kwargs)
    if source == root / relative and Path(target).parent.parent == root / "历史":
        os._exit(71)

sync.os.replace = exit_after_move
if command == "resolve":
    sync.resolve(root, relative, choice)
else:
    sync.sync_once(root)
""",
            str(root), command, TARGET, choice,
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert completed.returncode == 71
    state = json.loads((root / ".workspace" / "state.json").read_bytes())
    journal = state["_pending"]["publication"]
    assert journal["path"] == TARGET
    assert not (root / TARGET).exists()
    retained = root / journal["retained"]
    assert retained.is_file()
    return retained


@pytest.mark.parametrize(
    "choice, expected",
    [(None, b"remote"), ("local", b"late draft"), ("edited", b"edited draft"), ("remote", b"remote")],
)
def test_process_exit_after_archive_move_is_recoverable(peers, choice, expected):
    left, right = peers
    write(left, TARGET, b"original")
    assert_synced(left)
    assert_synced(right)
    write(left, TARGET, b"remote")
    assert_synced(left)
    retained = crash_after_moving_document(right, "sync")
    assert retained.read_bytes() == b"original"
    if choice is None:
        assert_synced(right)
    else:
        # The editor used the original inode after it had been moved to history.
        retained.write_bytes(b"late draft")
        state = sync.sync_once(right)
        assert state["status"] == "conflict", state
        [conflict] = state["conflicts"]
        assert right / conflict["retainedCopy"] == retained
        assert read(right, conflict["localCopy"]) == b"late draft"
        if choice == "edited":
            assert sync.resolve(right, TARGET, "edited")["message"] == "EDITED_FILE_REQUIRED"
            write(right, TARGET, b"edited draft")
        state = sync.resolve(right, TARGET, choice)
        assert state["status"] == "synced", state
        assert retained.read_bytes() == b"late draft"
    assert read(right, TARGET) == expected
    assert_synced(left)
    assert read(left, TARGET) == expected


def test_process_exit_during_resolution_resumes_without_deleting_local_draft(peers):
    left, right = peers
    write(left, TARGET, b"original")
    assert_synced(left)
    assert_synced(right)
    write(left, TARGET, b"remote")
    assert_synced(left)
    original = crash_after_moving_document(right, "sync")
    write(right, TARGET, b"editor replacement")
    state = sync.sync_once(right)
    assert state["status"] == "conflict", state
    assert read(right, state["conflicts"][0]["retainedCopy"]) == b"original"
    retained = crash_after_moving_document(right, "resolve", "remote")
    assert retained.read_bytes() == b"editor replacement"
    assert_synced(right)
    assert_synced(left)
    assert read(right, TARGET) == read(left, TARGET) == b"remote"
    assert original.read_bytes() == b"original"
    assert retained.read_bytes() == b"editor replacement"


def test_initialization_preserves_existing_local_documents_and_collisions(tmp_path, bare):
    root = tmp_path / "existing"
    write(root, "记忆/指南.md", b"my guide")
    write(root, TARGET, b"my requirement")
    state = sync.initialize(root, str(bare), "existing")
    assert state["status"] == "conflict", state
    [conflict] = state["conflicts"]
    assert read(root, conflict["remoteCopy"]) == b"seed\r\n"
    assert read(root, "记忆/指南.md") == b"my guide"
    assert read(root, TARGET) == b"my requirement"
    assert sync.resolve(root, "记忆/指南.md", "remote")["status"] == "synced"
    assert read(root, "记忆/指南.md") == b"seed\r\n"
    assert read(root, TARGET) == b"my requirement"


@pytest.mark.parametrize("kind, error", [("symlink", "UNSUPPORTED_GIT_MODE"), ("case", "PATH_CASE_COLLISION")])
def test_invalid_inbound_git_tree_is_not_materialized(peers, bare, tmp_path, kind, error):
    _, right = peers
    author = tmp_path / "author"
    sync.run_git(tmp_path, "clone", str(bare), str(author))
    if kind == "symlink":
        blob = sync.run_git(author, "hash-object", "-w", "--stdin", input=b"../../private").stdout.decode().strip()
        sync.run_git(author, "update-index", "--add", "--cacheinfo", "120000", blob, TARGET)
    else:
        sync._stage(author, "项目/Specifications/a.html", b"one")
        sync._stage(author, "项目/specifications/b.html", b"two")
    sync.run_git(author, "commit", "-m", "Invalid incoming tree")
    sync.run_git(author, "push", "origin", "main")
    initial = sync.get_status(right)["localCommit"]
    state = sync.sync_once(right)
    assert state["status"] == "error", state
    assert state["message"] == error
    assert state["localCommit"] == initial
    assert not list((right / "项目").iterdir())


def test_symlink_ancestor_is_rejected(tmp_path, bare):
    outside = tmp_path / "outside"
    outside.mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks require an OS privilege")
    assert sync.initialize(alias / "inner", str(bare), "device")["message"] == "UNSAFE_LINK"
    assert not list(outside.iterdir())


def test_symlink_in_public_and_private_parent_is_rejected(peers, tmp_path):
    left, right = peers
    outside = tmp_path / "outside-files"
    outside.mkdir()
    write(outside, "foreign.html", b"out-of-scope")
    redirect = left / "项目" / "local-link"
    try:
        redirect.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks require an OS privilege")
    assert sync.sync_once(left)["message"] == "UNSAFE_LINK"
    repo(right).rename(repo(right).with_name("original"))
    repo(right).symlink_to(repo(left), target_is_directory=True)
    assert sync.sync_once(right)["message"] == "UNSAFE_LINK"
    assert read(outside, "foreign.html") == b"out-of-scope"


def test_public_helpers_reject_links_and_track_new_asset_types(peers, tmp_path):
    left, right = peers
    path = sync.document_path(left, "项目/原型/图.webp", parents=True)
    path.write_bytes(b"webp bytes")
    assert sync.read_file(path) == b"webp bytes"
    assert_synced(left)
    assert_synced(right)
    assert read(right, "项目/原型/图.webp") == b"webp bytes"
    alias = tmp_path / "source-link"
    try:
        alias.symlink_to(path.parent, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks require an OS privilege")
    with pytest.raises(sync.SyncError, match="UNSAFE_LINK"):
        sync.read_file(alias / path.name)


def test_initialization_without_identity_allows_reading_and_blocks_unattributed_commits(
    tmp_path, bare, git_home, monkeypatch,
):
    (git_home / ".gitconfig").unlink()
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Do not use me")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "fake@example.test")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Do not use me")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "fake@example.test")
    monkeypatch.setenv("GIT_DIR", str(bare))
    root = tmp_path / "identity-required"
    state = sync.initialize(root, str(bare), "device")
    assert state["status"] == "synced", state
    assert read(root, "记忆/指南.md") == b"seed\r\n"
    seed_commit = state["localCommit"]
    write(root, TARGET, b"editor draft")
    state = sync.sync_once(root)
    assert state["status"] == "error", state
    assert state["message"] == "GIT_IDENTITY_REQUIRED"
    assert sync._rev(repo(root)) == seed_commit
    assert read(root, TARGET) == b"editor draft"
    sync.run_git(repo(root), "config", "--local", "user.name", "Workspace Test")
    sync.run_git(repo(root), "config", "--local", "user.email", "workspace@example.test")
    assert_synced(root)
    assert sync.run_git(repo(root), "show", "-s", "--format=%an <%ae>").stdout.strip() == (
        b"Workspace Test <workspace@example.test>"
    )
    assert sync.run_git(repo(root), "show", f"HEAD:{TARGET}").stdout == b"editor draft"


@pytest.mark.parametrize("name", ["auth.json", "凭据.md", "密码.md", "密钥.md", "私钥.md"])
def test_sensitive_filenames_are_blocked_before_capture(peers, name):
    left, right = peers
    write(left, f"记忆/{name}", b"blocked fixture")
    state = sync.sync_once(left)
    assert state["status"] == "error", state
    assert state["message"] == "UNSUPPORTED_PATH"
    assert_synced(right)
    assert not (right / "记忆" / name).exists()


def test_git_invocation_reuses_hidden_noninteractive_helper(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DIR", "other-repository")
    monkeypatch.setenv("GIT_EDITOR", "interactive-editor")
    monkeypatch.setattr(sync, "resolve_git_executable", lambda: "resolved-git")
    monkeypatch.setattr(sync, "no_console_subprocess_kwargs", lambda: {"creationflags": 123})

    def check_options(args, **kwargs):
        assert args[0] == "resolved-git"
        assert kwargs["creationflags"] == 123
        assert kwargs["timeout"] == 90
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert "GIT_DIR" not in kwargs["env"]
        assert kwargs["env"]["GIT_EDITOR"] != "interactive-editor"
        assert kwargs["env"]["GCM_INTERACTIVE"] == "never"
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(sync.subprocess, "run", check_options)
    assert sync.run_git(tmp_path, "--version").returncode == 0
