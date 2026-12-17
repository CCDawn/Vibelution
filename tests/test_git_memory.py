#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import os
import sqlite3
import subprocess
from contextlib import contextmanager
from pathlib import Path, PosixPath

import pytest
from core.infrastructure.agent_session import get_session_state, reset_session_state
from core.infrastructure.event_bus import EventNames
from core.infrastructure import git_process
from core.infrastructure.git_memory import GitMemoryService, WorkingTreeFile, WorkingTreeSnapshot
from tools.git_tools import (
    get_git_status_summary_tool,
    open_evolution_transaction_tool,
    close_evolution_transaction_tool,
)

pytestmark = pytest.mark.slow


class FakeWorkspace:
    def __init__(self, project_root: Path, db_path: Path):
        self.project_root = project_root
        self._db_path = db_path

    @contextmanager
    def get_db_connection(self):
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


def _run(cmd: str, cwd: Path) -> None:
    import subprocess

    subprocess.run(cmd, cwd=str(cwd), shell=True, check=True, capture_output=True, text=True)


def test_git_memory_service_run_git_hides_console_windows_on_windows(monkeypatch, tmp_path):
    import subprocess

    from core.infrastructure import no_console_git as ncg

    calls = []
    install_root = tmp_path / "Git"
    cmd_git = install_root / "cmd" / "git.exe"
    direct_git = install_root / "mingw64" / "bin" / "git.exe"
    true_exe = install_root / "usr" / "bin" / "true.exe"
    cmd_git.parent.mkdir(parents=True)
    direct_git.parent.mkdir(parents=True)
    true_exe.parent.mkdir(parents=True)
    # Real mingw binary must exceed size floor used by no_console_git.
    direct_git.write_bytes(b"0" * 250_000)
    cmd_git.write_bytes(b"wrapper")
    true_exe.write_bytes(b"true")

    service = GitMemoryService.__new__(GitMemoryService)
    service._project_root = tmp_path

    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("ProgramW6432", raising=False)
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("LocalAppData", raising=False)
    if os.name != "nt":
        # Simulated Windows on a POSIX host: pathlib.Path() dispatches on
        # os.name at call time (Python 3.12+), so re-bind the module's Path
        # to PosixPath to keep path construction instantiable. A real
        # Windows host keeps its native flavour; assertions are unchanged.
        monkeypatch.setattr(ncg, "Path", PosixPath)
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(ncg.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    # Hostile process env that previously caused visible cmd flash.
    monkeypatch.setenv("GIT_EDITOR", r"C:\Windows\System32\cmd.exe /c exit 0")
    monkeypatch.setenv("GIT_PAGER", "")
    ncg.clear_git_executable_cache()

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(git_process.subprocess, "run", fake_run)

    try:
        service._run_git(["status", "--porcelain=1"])
    finally:
        ncg.clear_git_executable_cache()

    assert calls[0][0][0] == str(direct_git.resolve()) or calls[0][0][0] == str(direct_git)
    assert calls[0][0][1:] == ["status", "--porcelain=1"]
    assert calls[0][1]["creationflags"] & 0x08000000
    env = calls[0][1]["env"]
    assert env["GIT_PAGER"] == "cat"
    assert env["GCM_INTERACTIVE"] == "never"
    assert "cmd.exe" not in str(env.get("GIT_EDITOR", "")).lower()


def _init_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _run("git init", repo)
    _run('git config user.email "tests@example.com"', repo)
    _run('git config user.name "Tests"', repo)
    (repo / "sample.py").write_text(
        "def alpha():\n    return 1\n\n\nclass Beta:\n    def gamma(self):\n        return 2\n",
        encoding="utf-8",
    )
    _run("git add sample.py", repo)
    _run('git commit -m "initial commit"', repo)
    return repo


class TestGitMemoryService:
    def test_scan_working_tree_skips_git_dir_preflight(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

            def subscribe(self, name, handler, priority=0):
                return True

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        calls = []

        # Polling scans default to --no-optional-locks (see scan_working_tree).
        polled_status = ["--no-optional-locks", "status", "--porcelain=1"]

        def fake_run_git(args):
            calls.append(args)
            if args == polled_status:
                return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")
            if args == ["rev-parse", "HEAD"]:
                return subprocess.CompletedProcess(args=args, returncode=0, stdout="abcdef\n", stderr="")
            raise AssertionError(f"unexpected git command: {args}")

        monkeypatch.setattr(service, "_run_git", fake_run_git)

        snapshot = service.scan_working_tree(store=False)

        assert snapshot.available is True
        assert snapshot.base_rev == "abcdef"
        assert calls == [polled_status, ["rev-parse", "HEAD"]]

    def test_scan_working_tree_force_keeps_ordinary_lock_mode(self, tmp_path, monkeypatch):
        """Prewarm/explicit refresh (force=True) keeps ordinary mode so the index can flush."""
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

            def subscribe(self, name, handler, priority=0):
                return True

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        assert service.scan_working_tree(store=False, no_optional_locks=False).available is True

    def test_polling_refresh_scan_uses_no_optional_locks_but_prewarm_does_not(self, tmp_path, monkeypatch):
        """force=False (polling) argv carries --no-optional-locks; force=True (prewarm) does not."""
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

            def subscribe(self, name, handler, priority=0):
                return True

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        git_calls: list[list[str]] = []
        original_run_git = git_process.run_git

        def tracked_run_git(args, **kwargs):
            git_calls.append([str(part) for part in args])
            return original_run_git(args, **kwargs)

        monkeypatch.setattr(git_process, "run_git", tracked_run_git)

        state = service.refresh_git_memory(force=False)
        assert state.available is True
        assert ["--no-optional-locks", "status", "--porcelain=1"] in git_calls

        git_calls.clear()
        state = service.refresh_git_memory(force=True)
        assert state.available is True
        assert ["status", "--porcelain=1"] in git_calls
        assert not any(args[:1] == ["--no-optional-locks"] for args in git_calls)

    def test_concurrent_refresh_shares_single_scan(self, tmp_path, monkeypatch):
        """Concurrent refresh calls merge into one in-flight scan (no double status)."""
        import threading
        import time as time_module

        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

            def subscribe(self, name, handler, priority=0):
                return True

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        scans = []
        original_scan = service.scan_working_tree
        scan_started = threading.Event()

        def slow_scan(*args, **kwargs):
            scans.append((args, kwargs))
            scan_started.set()
            time_module.sleep(0.5)
            return original_scan(*args, **kwargs)

        monkeypatch.setattr(service, "scan_working_tree", slow_scan)

        results: list = []

        def worker():
            results.append(service.refresh_git_memory(force=False))

        first = threading.Thread(target=worker)
        first.start()
        assert scan_started.wait(timeout=5)
        second_thread = threading.Thread(target=worker)
        second_thread.start()
        first.join(timeout=10)
        second_thread.join(timeout=10)

        assert len(results) == 2
        assert all(state.available for state in results)
        assert len(scans) == 1

    def test_run_git_timeout_degrades_without_raising(self, tmp_path, monkeypatch):
        """Git hangs must not raise TimeoutExpired into agent main-loop refresh."""
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

            def subscribe(self, name, handler, priority=0):
                return True

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()

        def fake_run_git(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd=kwargs.get("args") or args, timeout=kwargs.get("timeout", 20))

        monkeypatch.setattr(git_process, "run_git", fake_run_git)

        result = service._run_git(["status", "--porcelain=1"])
        assert result.returncode == -1
        assert "timed out" in (result.stderr or "").lower()

        state = service.refresh_git_memory(force=True)
        assert state.available is False
        assert state.error
        assert "timed out" in str(state.error).lower() or "timeout" in str(state.error).lower() or "git" in str(state.error).lower()

    def test_refresh_indexes_commits_and_worktree(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        published = []

        class FakeBus:
            def publish(self, name, data=None, source=None):
                published.append((name, data, source))

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        state = service.refresh_git_memory(force=True)

        assert state.available is True
        changes = service.get_recent_project_changes(limit=5)
        assert changes
        assert any(change.path == "sample.py" for change in changes)
        assert any(event[0] == EventNames.GIT_INDEX_UPDATED for event in published)

    def test_refresh_reuses_index_and_identical_clean_snapshot(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

            def subscribe(self, name, handler, priority=0):
                return True

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        service.refresh_git_memory(force=True)

        git_calls = []
        original_run_git = service._run_git

        def tracked_run_git(args):
            git_calls.append(args)
            return original_run_git(args)

        stored_snapshots = []
        original_store_snapshot = service._store_worktree_snapshot

        def tracked_store_snapshot(snapshot):
            stored_snapshots.append(snapshot)
            return original_store_snapshot(snapshot)

        monkeypatch.setattr(service, "_run_git", tracked_run_git)
        monkeypatch.setattr(service, "_store_worktree_snapshot", tracked_store_snapshot)

        state = service.refresh_git_memory(force=True)

        assert state.available is True
        assert state.dirty is False
        assert git_calls == [["status", "--porcelain=1"], ["rev-parse", "HEAD"]]
        assert stored_snapshots == []

    def test_refresh_recovers_from_missing_indexed_base_without_remote_revision_range(self, tmp_path, monkeypatch):
        """A stale GitCommit entry must not make a live status refresh wait on Git remotes."""
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

            def subscribe(self, name, handler, priority=0):
                return True

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        stale_base = "missing-indexed-base"
        with fake_workspace.get_db_connection() as conn:
            conn.execute(
                """
                INSERT INTO GitCommit(commit_sha, parent_sha, author_time, subject, indexed_at)
                VALUES (?, NULL, '2099-01-01T00:00:00+00:00', 'stale index', '2099-01-01T00:00:00+00:00')
                """,
                (stale_base,),
            )

        git_calls = []
        original_run_git = git_process.run_git

        def tracked_run_git(args, **kwargs):
            git_calls.append((list(args), dict(kwargs)))
            return original_run_git(args, **kwargs)

        monkeypatch.setattr(git_process, "run_git", tracked_run_git)

        state = service.refresh_git_memory(force=True)

        assert state.available is True
        assert state.head_rev is not None
        assert service._is_commit_indexed(state.head_rev) is True
        verification = [
            kwargs
            for args, kwargs in git_calls
            if args == ["rev-parse", "--verify", "--quiet", f"{stale_base}^{{commit}}"]
        ]
        assert verification
        assert verification[0]["env"]["GIT_NO_LAZY_FETCH"] == "1"
        assert any(args == ["rev-list", "--reverse", "--max-count", "20", "HEAD"] for args, _ in git_calls)
        assert not any(args == ["rev-list", "--reverse", f"{stale_base}..HEAD"] for args, _ in git_calls)

    def test_read_only_refresh_skips_indexing_but_keeps_live_recent_changes(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

            def subscribe(self, name, handler, priority=0):
                return True

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        monkeypatch.setattr(service, "index_recent_changes", lambda *args, **kwargs: pytest.fail("must not index"))

        state = service.refresh_git_memory(force=True, index_recent_changes=False)
        bundle = service.build_worktree_status_bundle(limit=3, live_recent_changes=True)
        summary = json.loads(bundle["git_status_summary"])

        assert state.available is True
        assert state.indexed_head_rev is None
        assert summary["dirty_summary"] == "工作区干净"
        assert summary["recent_changes"][0]["path"] == "sample.py"

    def test_worktree_snapshot_retention_prunes_old_worktree_rows(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

            def subscribe(self, name, handler, priority=0):
                return True

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService(worktree_snapshot_retention_limit=2)
        with fake_workspace.get_db_connection() as conn:
            conn.execute(
                """
                INSERT INTO GitEntityChange(
                    commit_sha, path, entity_ref, entity_type, change_type, is_worktree, created_at
                ) VALUES ('commit-a', 'sample.py', 'alpha', 'function', 'modified', 0, '2026-01-01T00:00:00')
                """
            )

        for index in range(4):
            service._store_worktree_snapshot(
                WorkingTreeSnapshot(
                    snapshot_id=f"wt-test-{index}",
                    created_at=f"2026-01-01T00:00:0{index}",
                    base_rev="abcdef",
                    has_staged=False,
                    has_unstaged=True,
                    has_untracked=False,
                    files=[
                        WorkingTreeFile(
                            path="sample.py",
                            status=" M",
                            unstaged=True,
                        )
                    ],
                )
            )

        with fake_workspace.get_db_connection() as conn:
            cursor = conn.cursor()
            snapshot_ids = [
                row["snapshot_id"]
                for row in cursor.execute(
                    "SELECT snapshot_id FROM GitWorkingTreeSnapshot ORDER BY created_at"
                ).fetchall()
            ]
            worktree_file_rows = cursor.execute(
                "SELECT COUNT(*) AS count FROM GitFileChange WHERE is_worktree = 1"
            ).fetchone()["count"]
            worktree_entity_rows = cursor.execute(
                "SELECT COUNT(*) AS count FROM GitEntityChange WHERE is_worktree = 1"
            ).fetchone()["count"]
            commit_entity_rows = cursor.execute(
                "SELECT COUNT(*) AS count FROM GitEntityChange WHERE is_worktree = 0"
            ).fetchone()["count"]

        assert snapshot_ids == ["wt-test-2", "wt-test-3"]
        assert worktree_file_rows == 2
        assert worktree_entity_rows == 6
        assert commit_entity_rows == 1

    def test_prune_worktree_snapshots_can_vacuum_after_deleting_rows(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

            def subscribe(self, name, handler, priority=0):
                return True

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService(worktree_snapshot_retention_limit=10)
        for index in range(3):
            service._store_worktree_snapshot(
                WorkingTreeSnapshot(
                    snapshot_id=f"wt-vacuum-{index}",
                    created_at=f"2026-01-01T00:00:0{index}",
                    base_rev="abcdef",
                    has_staged=False,
                    has_unstaged=True,
                    has_untracked=False,
                    files=[
                        WorkingTreeFile(
                            path="sample.py",
                            status=" M",
                            unstaged=True,
                        )
                    ],
                )
            )

        stats = service.prune_worktree_snapshots(keep_latest=1, vacuum=True)

        with fake_workspace.get_db_connection() as conn:
            snapshot_count = conn.execute(
                "SELECT COUNT(*) AS count FROM GitWorkingTreeSnapshot"
            ).fetchone()["count"]

        assert stats["snapshots_deleted"] == 2
        assert stats["file_rows_deleted"] == 2
        assert stats["entity_rows_deleted"] == 6
        assert stats["vacuumed"] is True
        assert snapshot_count == 1

    def test_note_file_modified_tracks_entities(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        service.note_file_modified("sample.py")
        attention = get_session_state().get_attention_snapshot()

        assert "sample.py" in attention["modified_paths"]
        assert "alpha" in attention["modified_entities"]
        assert "Beta.gamma" in attention["modified_entities"]

    def test_open_and_close_evolution_transaction_tools(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        monkeypatch.setattr("tools.git_tools.get_git_memory_service", lambda: service)
        session = reset_session_state()

        opened = open_evolution_transaction_tool("touch core loop")
        assert "txn_id" in opened
        import json
        txn_id = json.loads(opened)["txn_id"]
        assert session.get_active_evolution_txn() == txn_id

        closed = close_evolution_transaction_tool(txn_id=txn_id, status="failed", summary="test failed")
        payload = json.loads(closed)
        assert payload["transaction_status"] == "failed"
        assert session.get_active_evolution_txn() is None

    def test_open_evolution_transaction_reuses_active_transaction(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        monkeypatch.setattr("tools.git_tools.get_git_memory_service", lambda: service)
        reset_session_state()

        import json

        first = json.loads(open_evolution_transaction_tool("first"))
        second = json.loads(open_evolution_transaction_tool("duplicate"))

        assert second["txn_id"] == first["txn_id"]
        assert second["reused"] is True
        with fake_workspace.get_db_connection() as conn:
            open_count = conn.execute(
                "SELECT COUNT(*) FROM EvolutionTransaction WHERE status = 'open'"
            ).fetchone()[0]
        assert open_count == 1

    def test_close_evolution_transaction_recreates_missing_table_and_reports_missing_txn(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        txn_id = service.open_evolution_transaction("schema loss probe")
        with fake_workspace.get_db_connection() as conn:
            conn.execute("DROP TABLE EvolutionTransaction")

        try:
            service.close_evolution_transaction(txn_id=txn_id, status="success", summary="should diagnose")
        except ValueError as exc:
            assert txn_id in str(exc)
            assert "not found" in str(exc)
        else:
            raise AssertionError("missing transaction close should be diagnosed")

        with fake_workspace.get_db_connection() as conn:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'EvolutionTransaction'"
            ).fetchone()

        assert row is not None

    def test_validation_event_does_not_auto_close_active_evolution_transaction(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def __init__(self):
                self.handlers = {}

            def publish(self, name, data=None, source=None):
                for handler in self.handlers.get(name, []):
                    handler(type("Evt", (), {"data": data or {}, "source": source})())

            def subscribe(self, name, handler, priority=0):
                self.handlers.setdefault(name, []).append(handler)
                return True

        fake_bus = FakeBus()
        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: fake_bus)

        service = GitMemoryService()
        session = reset_session_state()
        txn_id = service.open_evolution_transaction("explicit close required")
        session.set_active_evolution_txn(txn_id)

        fake_bus.publish(
            EventNames.VALIDATION_COMPLETED,
            {"kind": "lint", "passed": True, "message": "ruff lint passed"},
            source="test",
        )

        assert session.get_active_evolution_txn() == txn_id
        with fake_workspace.get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT status, closed_at FROM EvolutionTransaction WHERE txn_id = ?", (txn_id,))
            row = cursor.fetchone()

        assert row is not None
        assert row["status"] == "open"
        assert row["closed_at"] is None

    def test_validation_event_syncs_attention_cache(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def __init__(self):
                self.handlers = {}

            def publish(self, name, data=None, source=None):
                for handler in self.handlers.get(name, []):
                    handler(type("Evt", (), {"data": data or {}, "source": source})())

            def subscribe(self, name, handler, priority=0):
                self.handlers.setdefault(name, []).append(handler)
                return True

        fake_bus = FakeBus()
        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: fake_bus)

        GitMemoryService()
        session = get_session_state()
        session.record_validation_result("Environment smoke passed", True)

        fake_bus.publish(
            EventNames.VALIDATION_COMPLETED,
            {"kind": "environment", "passed": True, "message": "Environment smoke passed"},
            source="test",
        )

        with fake_workspace.get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT last_validation_summary FROM GitAttentionCache WHERE session_id = ?", ("default",))
            row = cursor.fetchone()

        assert row is not None
        assert row["last_validation_summary"] == "Environment smoke passed"

    def test_get_git_status_summary_tool_accepts_string_limit(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

            def subscribe(self, name, handler, priority=0):
                return True

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        service.refresh_git_memory(force=True)
        monkeypatch.setattr("tools.git_tools.get_git_memory_service", lambda: service)

        import json

        payload = json.loads(get_git_status_summary_tool(limit="5"))
        assert payload["dirty_summary"] == "工作区干净"
        assert isinstance(payload["recent_changes"], list)
        assert len(payload["recent_changes"]) <= 5
        assert payload["recent_changes"][0]["path"] == "sample.py"

    def test_clean_refresh_clears_stale_attention_but_keeps_validation(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

            def subscribe(self, name, handler, priority=0):
                return True

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        session = get_session_state()
        session.record_modified_path("sample.py")
        session.record_modified_entities("sample.py", ["alpha"])
        session.record_validation_result("All tests passed", True)

        state = service.refresh_git_memory(force=True)
        attention = session.get_attention_snapshot()

        assert state.dirty is False
        assert attention["modified_paths"] == []
        assert attention["modified_entities"] == []
        assert attention["last_validation_summary"] == "All tests passed"

    def test_note_file_modified_tracks_risky_path_without_opening_txn(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def __init__(self):
                self.handlers = {}

            def publish(self, name, data=None, source=None):
                for handler in self.handlers.get(name, []):
                    handler(type("Evt", (), {"data": data or {}, "source": source})())

            def subscribe(self, name, handler, priority=0):
                self.handlers.setdefault(name, []).append(handler)
                return True

        fake_bus = FakeBus()
        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: fake_bus)

        service = GitMemoryService()
        session = get_session_state()

        service.note_file_modified("core/example.py")

        assert session.get_active_evolution_txn() is None

        fake_bus.publish(
            EventNames.VALIDATION_COMPLETED,
            {"kind": "tests", "passed": True, "message": "All tests passed"},
            source="test",
        )

        assert session.get_active_evolution_txn() is None

        with fake_workspace.get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) AS count FROM EvolutionTransaction")
            row = cursor.fetchone()

        assert row is not None
        assert row["count"] == 0


class TestGitFileChangeDeduplication:
    def test_repeated_refresh_does_not_duplicate_commit_file_changes(self, tmp_path, monkeypatch):
        repo = _init_git_repo(tmp_path)
        db_path = tmp_path / "brain.db"
        fake_workspace = FakeWorkspace(repo, db_path)

        class FakeBus:
            def publish(self, name, data=None, source=None):
                return None

            def subscribe(self, name, handler, priority=0):
                return True

        monkeypatch.setattr("core.infrastructure.git_memory.get_workspace", lambda: fake_workspace)
        monkeypatch.setattr("core.infrastructure.git_memory.get_event_bus", lambda: FakeBus())

        service = GitMemoryService()
        first = service.index_recent_changes(base_rev="")
        assert first["indexed_commits"]
        first_count = self._file_change_count(db_path)

        # A stale/unusable base makes the fallback re-list recent commits,
        # which previously re-inserted duplicate GitFileChange rows because
        # the UNIQUE constraint cannot deduplicate NULL old_path values.
        stale_base = "0" * 40
        second = service.index_recent_changes(base_rev=stale_base)
        assert second["indexed_commits"]
        second_count = self._file_change_count(db_path)

        assert first_count > 0
        assert second_count == first_count

    @staticmethod
    def _file_change_count(db_path: Path) -> int:
        conn = sqlite3.connect(str(db_path))
        try:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM GitFileChange WHERE is_worktree = 0"
                ).fetchone()[0]
            )
        finally:
            conn.close()
