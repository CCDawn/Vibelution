"""Platform cleanup providers: filesystem categories, session residue, dead instances."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import vibelution_storage
from core.assistant_runtime import platform_cleanup as engine
from core.assistant_runtime import platform_cleanup_files as files_provider
from core.assistant_runtime import platform_cleanup_instances as instances_provider
from core.assistant_runtime import platform_cleanup_sessions as sessions_provider
from core.launcher import frontend_build
from core.runtime_manager import instances_registry

NOW = 1_800_000_000.0
DAY = 86400.0


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(float(timestamp), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _set_mtime(path: Path, timestamp: float) -> None:
    if path.is_symlink():
        return
    if path.is_dir():
        for child in path.iterdir():
            _set_mtime(child, timestamp)
    os.utime(path, (timestamp, timestamp))


def _write_project_identity(root: Path, project_id: str = "cleanup-test-project") -> None:
    path = root / ".vibelution" / "project.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schemaVersion": 1, "projectId": project_id}), encoding="utf-8")


def _write_migration_marker(paths: vibelution_storage.ProjectStoragePaths) -> None:
    marker = vibelution_storage.storage_migration_state_path(paths)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "status": "completed",
                "projectId": paths.project_id,
                "instanceId": paths.instance_id,
            }
        ),
        encoding="utf-8",
    )


def _make_project(root: Path, projects_home: Path, project_id: str = "cleanup-test-project"):
    root.mkdir(parents=True, exist_ok=True)
    _write_project_identity(root, project_id)
    paths = vibelution_storage.resolve_project_storage_paths(root, projects_home=projects_home)
    _write_migration_marker(paths)
    return SimpleNamespace(root=root, projects_home=projects_home, paths=paths)


@pytest.fixture
def project(tmp_path, monkeypatch):
    state = _make_project(tmp_path / "project", tmp_path / "projects")
    state.tmp = tmp_path
    state.registry_path = tmp_path / "instances.json"
    state.leases = {"value": {"releases": [], "unknown": False}}
    monkeypatch.setattr(instances_registry, "instances_registry_path", lambda: state.registry_path)
    monkeypatch.setattr(files_provider, "_managed_desktop_root", lambda: tmp_path / "managed-desktop")
    monkeypatch.setattr(files_provider, "_running_process_paths", lambda: [])
    monkeypatch.setattr(
        frontend_build,
        "_serving_frontend_release_leases",
        lambda _root: state.leases["value"],
    )
    return state


def _context(project) -> dict:
    paths = project.paths
    cleanup_root = paths.data / ".cleanup"
    return {
        "root": project.root,
        "paths": paths,
        "data": paths.data,
        "runtime": paths.runtime,
        "logs": paths.logs,
        "projects_home": project.projects_home,
        "current_instance_id": paths.instance_id,
        "project_id": paths.project_id,
        "cleanup_root": cleanup_root,
        "quarantine_root": cleanup_root / "quarantine",
    }


def _by_name(result: dict) -> dict[str, dict]:
    return {item["name"]: item for item in result["items"]}


# ---------------------------------------------------------------------------
# frontend_builds
# ---------------------------------------------------------------------------


def _make_build(project, name: str, *, mtime: float, payload: bytes = b"<html>build</html>") -> Path:
    directory = project.root / "web" / ".vibelution-builds" / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "index.html").write_bytes(payload)
    _set_mtime(directory, mtime)
    return directory


def _set_active_build(project, release: str) -> None:
    path = project.root / "web" / ".vibelution-builds" / "active.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schemaVersion": 1, "release": release}), encoding="utf-8")


def test_frontend_builds_protection_gates_and_deletion(project):
    _make_build(project, "release-active", mtime=NOW - 60 * DAY)
    _make_build(project, "release-new", mtime=NOW - 2 * DAY)
    _make_build(project, "release-old1", mtime=NOW - 30 * DAY)
    _make_build(project, "release-old2", mtime=NOW - 40 * DAY)
    _make_build(project, "stage-new", mtime=NOW - 3600)
    _make_build(project, "stage-old", mtime=NOW - 40 * DAY)
    _set_active_build(project, "release-active")
    context = _context(project)
    criteria = {"older_than_days": 7, "keep_newest": 2, "item_ids": None}

    result = files_provider.scan(
        project.root, "frontend_builds", now=NOW, criteria=criteria, context=context,
    )
    assert result["ok"] is True
    items = _by_name(result)
    assert items["release-active"]["protected"] is True
    assert items["release-active"]["eligible"] is False
    assert items["release-active"]["reason"] == "active_release"
    assert items["release-new"]["protected"] is False
    assert items["release-new"]["eligible"] is False
    assert items["release-new"]["reason"] == "keep_newest"
    # release-new rank 0, release-old1 (-30d) rank 1 (kept by keep_newest=2),
    # release-old2 (-40d) rank 2 eligible; active is oldest but still protected.
    assert items["release-old1"]["reason"] == "keep_newest"
    assert items["release-old1"]["eligible"] is False
    assert items["release-old2"]["eligible"] is True
    assert items["release-old2"]["reason"] == "eligible"
    # Stage keeps exactly the newest one.
    assert items["stage-new"]["eligible"] is False
    assert items["stage-new"]["reason"] == "keep_newest"
    assert items["stage-old"]["eligible"] is True
    assert items["stage-old"]["reason"] == "eligible"
    assert all(item["sizeBytes"] > 0 for item in result["items"])

    project.leases["value"] = {"releases": ["release-old2"], "unknown": False}
    serving = _by_name(
        files_provider.scan(project.root, "frontend_builds", now=NOW, criteria=criteria, context=context)
    )
    assert serving["release-old2"]["protected"] is True
    assert serving["release-old2"]["eligible"] is False
    assert serving["release-old2"]["reason"] == "serving_release"
    assert serving["release-old2"]["detail"]["serving"] is True

    project.leases["value"] = {"releases": [], "unknown": True}
    unknown = files_provider.scan(project.root, "frontend_builds", now=NOW, criteria=criteria, context=context)
    releases = [item for item in unknown["items"] if item["name"].startswith("release-")]
    assert releases
    assert all(item["protected"] is True and item["eligible"] is False for item in releases)
    assert all(item["reason"] == "serving_lease_unknown" for item in releases)

    project.leases["value"] = {"releases": [], "unknown": False}
    plan = engine.plan_cleanup(
        project.root,
        [{"category": "frontend_builds", "older_than_days": 7, "keep_newest": 2}],
        now=NOW, projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    assert {sample["id"] for sample in plan["samples"]} == {
        "frontend:release-old2", "frontend:stage-old",
    }
    executed = engine.execute_cleanup(
        project.root, plan["planId"], plan["fingerprint"],
        now=NOW, projects_home=project.projects_home,
    )
    assert executed["ok"] is True and executed["status"] == "applied"
    assert executed["deletedCount"] == 2
    builds_root = project.root / "web" / ".vibelution-builds"
    assert not (builds_root / "release-old2").exists()
    assert not (builds_root / "stage-old").exists()
    for kept in ("release-active", "release-new", "release-old1", "stage-new"):
        assert (builds_root / kept).exists(), kept


# ---------------------------------------------------------------------------
# runtime_scenes
# ---------------------------------------------------------------------------


def _make_scene(project, name: str, *, mtime: float, manifest: dict | str | None):
    directory = project.paths.logs / "runtime_scenes" / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "events.jsonl").write_text('{"event":"started"}\n', encoding="utf-8")
    if manifest is not None:
        text = manifest if isinstance(manifest, str) else json.dumps(manifest)
        (directory / "manifest.json").write_text(text, encoding="utf-8")
    _set_mtime(directory, mtime)
    return directory


def test_runtime_scenes_protection_gates_and_deletion(project):
    state_path = project.paths.runtime / "launcher" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"runtimeSceneId": "scene-current"}), encoding="utf-8")

    _make_scene(project, "scene-keep-a", mtime=NOW - 15 * DAY, manifest={"status": "stopped"})
    _make_scene(project, "scene-keep-b", mtime=NOW - 16 * DAY, manifest={"status": "stopped"})
    _make_scene(project, "scene-running", mtime=NOW - 17 * DAY, manifest={"status": "running"})
    _make_scene(project, "scene-current", mtime=NOW - 18 * DAY, manifest={"status": "stopped"})
    _make_scene(project, "scene-nomanifest", mtime=NOW - 19 * DAY, manifest=None)
    _make_scene(project, "scene-badmanifest", mtime=NOW - 20 * DAY, manifest="{broken")
    _make_scene(project, "scene-old", mtime=NOW - 40 * DAY, manifest={"status": "stopped"})

    context = _context(project)
    criteria = {"older_than_days": 7, "keep_newest": 2, "item_ids": None}
    result = files_provider.scan(
        project.root, "runtime_scenes", now=NOW, criteria=criteria, context=context,
    )
    assert result["ok"] is True
    items = _by_name(result)
    for kept in ("scene-keep-a", "scene-keep-b"):
        assert items[kept]["protected"] is False
        assert items[kept]["eligible"] is False
        assert items[kept]["reason"] == "keep_newest"
    assert items["scene-running"]["protected"] is True
    assert items["scene-running"]["reason"] == "active_scene_status"
    assert items["scene-current"]["protected"] is True
    assert items["scene-current"]["reason"] == "current_runtime_scene"
    for broken in ("scene-nomanifest", "scene-badmanifest"):
        assert items[broken]["protected"] is True
        assert items[broken]["eligible"] is False
        assert items[broken]["reason"] == "manifest_unreadable"
    assert items["scene-old"]["protected"] is False
    assert items["scene-old"]["eligible"] is True
    assert items["scene-old"]["reason"] == "eligible"

    plan = engine.plan_cleanup(
        project.root,
        [{"category": "runtime_scenes", "older_than_days": 7, "keep_newest": 2}],
        now=NOW, projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    assert [sample["id"] for sample in plan["samples"]] == ["scene:scene-old"]
    executed = engine.execute_cleanup(
        project.root, plan["planId"], plan["fingerprint"],
        now=NOW, projects_home=project.projects_home,
    )
    assert executed["ok"] is True and executed["status"] == "applied"
    assert executed["deletedCount"] == 1
    scenes_root = project.paths.logs / "runtime_scenes"
    assert not (scenes_root / "scene-old").exists()
    for kept in (
        "scene-keep-a", "scene-keep-b", "scene-running", "scene-current",
        "scene-nomanifest", "scene-badmanifest",
    ):
        assert (scenes_root / kept).exists(), kept


# ---------------------------------------------------------------------------
# desktop_shell_packages
# ---------------------------------------------------------------------------


def _make_desktop_package(managed_root: Path, name: str, *, mtime: float) -> Path:
    directory = managed_root / "packages" / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "Vibelution.exe").write_bytes(b"binary-" + name.encode("utf-8"))
    _set_mtime(directory, mtime)
    return directory


def _make_desktop_stage(managed_root: Path, name: str, *, mtime: float) -> Path:
    directory = managed_root / ".staging" / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "partial.bin").write_bytes(b"partial")
    _set_mtime(directory, mtime)
    return directory


def test_desktop_shell_packages_protection_gates(project, tmp_path, monkeypatch):
    managed_root = tmp_path / "managed-desktop"
    managed_root.mkdir(parents=True, exist_ok=True)
    (managed_root / "active.json").write_text(
        json.dumps({"schemaVersion": 1, "packageId": "pkg-active"}), encoding="utf-8"
    )
    _make_desktop_package(managed_root, "pkg-active", mtime=NOW - 40 * DAY)
    _make_desktop_package(managed_root, "pkg-new", mtime=NOW - 1 * DAY)
    old_package = _make_desktop_package(managed_root, "pkg-old", mtime=NOW - 30 * DAY)
    in_use = _make_desktop_package(managed_root, "pkg-inuse", mtime=NOW - 35 * DAY)
    _make_desktop_stage(managed_root, "stage-new", mtime=NOW - 3600)
    _make_desktop_stage(managed_root, "stage-old", mtime=NOW - 30 * DAY)
    process_paths = [str(in_use / "Vibelution.exe")]
    monkeypatch.setattr(files_provider, "_managed_desktop_root", lambda: managed_root)
    monkeypatch.setattr(files_provider, "_running_process_paths", lambda: process_paths)
    context = _context(project)
    criteria = {"older_than_days": 7, "keep_newest": 1, "item_ids": None}

    result = files_provider.scan(
        project.root, "desktop_shell_packages", now=NOW, criteria=criteria, context=context,
    )
    assert result["ok"] is True
    items = _by_name(result)
    assert items["pkg-active"]["protected"] is True
    assert items["pkg-active"]["eligible"] is False
    assert items["pkg-active"]["reason"] == "active_package"
    assert items["pkg-new"]["protected"] is False
    assert items["pkg-new"]["eligible"] is False
    assert items["pkg-new"]["reason"] == "keep_newest"
    assert items["pkg-old"]["protected"] is False
    assert items["pkg-old"]["eligible"] is True
    assert items["pkg-old"]["reason"] == "eligible"
    assert items["pkg-inuse"]["protected"] is True
    assert items["pkg-inuse"]["eligible"] is False
    assert items["pkg-inuse"]["reason"] == "package_in_use"
    assert items["stage-new"]["reason"] == "too_recent"
    assert items["stage-old"]["eligible"] is True

    (managed_root / "publisher.lock").write_text("locked", encoding="utf-8")
    locked = _by_name(
        files_provider.scan(project.root, "desktop_shell_packages", now=NOW, criteria=criteria, context=context)
    )
    for stage in ("stage-new", "stage-old"):
        assert locked[stage]["protected"] is True
        assert locked[stage]["eligible"] is False
        assert locked[stage]["reason"] == "publisher_lock_present"
    assert locked["pkg-old"]["eligible"] is True
    assert old_package.exists()


def test_desktop_shell_packages_execute_deletes_old_unreferenced_package(project, tmp_path, monkeypatch):
    managed_root = tmp_path / "managed-desktop"
    managed_root.mkdir(parents=True, exist_ok=True)
    (managed_root / "active.json").write_text(
        json.dumps({"schemaVersion": 1, "packageId": "pkg-active"}), encoding="utf-8"
    )
    _make_desktop_package(managed_root, "pkg-active", mtime=NOW - 40 * DAY)
    _make_desktop_package(managed_root, "pkg-new", mtime=NOW - 1 * DAY)
    _make_desktop_package(managed_root, "pkg-old", mtime=NOW - 30 * DAY)
    _make_desktop_stage(managed_root, "stage-new", mtime=NOW - 3600)
    _make_desktop_stage(managed_root, "stage-old", mtime=NOW - 30 * DAY)
    monkeypatch.setattr(files_provider, "_managed_desktop_root", lambda: managed_root)
    monkeypatch.setattr(files_provider, "_running_process_paths", lambda: [])

    plan = engine.plan_cleanup(
        project.root,
        [{"category": "desktop_shell_packages", "older_than_days": 7, "keep_newest": 1}],
        now=NOW, projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    assert {sample["id"] for sample in plan["samples"]} == {
        "desktop:package:pkg-old", "desktop:stage:stage-old",
    }
    executed = engine.execute_cleanup(
        project.root, plan["planId"], plan["fingerprint"],
        now=NOW, projects_home=project.projects_home,
    )
    assert executed["ok"] is True and executed["status"] == "applied"
    assert executed["deletedCount"] == 2
    assert not (managed_root / "packages" / "pkg-old").exists()
    assert not (managed_root / ".staging" / "stage-old").exists()
    for kept in ("pkg-active", "pkg-new"):
        assert (managed_root / "packages" / kept).exists(), kept
    assert (managed_root / ".staging" / "stage-new").exists()
    assert executed["releasedBytes"] > 0


# ---------------------------------------------------------------------------
# deleted_session_residue
# ---------------------------------------------------------------------------


def _create_conversation_db(
    paths,
    *,
    active_id: str = "session-live",
    runtime_ids=("session-live",),
    archived_rows=(),
    unarchived_rows=(),
) -> Path:
    db_path = paths.data / "workspace" / "chat" / "conversations.sqlite3"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(db_path))
    try:
        connection.executescript(
            """
            CREATE TABLE workspace_chat_state (
                id INTEGER PRIMARY KEY,
                active_session_id TEXT
            );
            CREATE TABLE session_runtime_state (
                session_id TEXT PRIMARY KEY,
                position INTEGER,
                payload_json TEXT,
                experiment_binding_json TEXT DEFAULT '{}',
                updated_at_ms INTEGER
            );
            CREATE TABLE sessions (
                session_id TEXT PRIMARY KEY,
                archived_at_ms INTEGER
            );
            """
        )
        connection.execute(
            "INSERT INTO workspace_chat_state(id, active_session_id) VALUES (1, ?)",
            (active_id,),
        )
        for session_id in runtime_ids:
            connection.execute(
                "INSERT INTO session_runtime_state(session_id, position, payload_json, updated_at_ms) "
                "VALUES (?, 0, '{}', ?)",
                (session_id, int(NOW * 1000)),
            )
        for session_id, archived_at_ms in archived_rows:
            connection.execute(
                "INSERT INTO sessions(session_id, archived_at_ms) VALUES (?, ?)",
                (session_id, archived_at_ms),
            )
        for session_id in unarchived_rows:
            connection.execute(
                "INSERT INTO sessions(session_id, archived_at_ms) VALUES (?, NULL)",
                (session_id,),
            )
        connection.commit()
    finally:
        connection.close()
    return db_path


def _write_tombstone(directory: Path, session_id: str, deleted_at: str, *, deleted=True, raw: str | None = None) -> None:
    marker = directory / ".session_deleted"
    if raw is not None:
        marker.write_text(raw, encoding="utf-8")
        return
    marker.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "deleted": deleted,
                "sessionId": session_id,
                "deletedAt": deleted_at,
            }
        ),
        encoding="utf-8",
    )


def _make_session_dir(
    sessions_root: Path,
    name: str,
    *,
    mtime: float,
    tombstone: dict | None = None,
    raw_tombstone: str | None = None,
) -> Path:
    directory = sessions_root / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "turn_journal.jsonl").write_text('{"event":"user_message"}\n', encoding="utf-8")
    if tombstone is not None:
        _write_tombstone(directory, **tombstone)
    if raw_tombstone is not None:
        _write_tombstone(directory, "", "", raw=raw_tombstone)
    _set_mtime(directory, mtime)
    return directory


def test_deleted_session_residue_gates_and_quarantine(project):
    paths = project.paths
    db_path = _create_conversation_db(
        paths,
        active_id="session-live",
        runtime_ids=("session-live", "session-active-tomb"),
        archived_rows=(("session-archived", 1_700_000_000_000),),
        unarchived_rows=("session-unarchived",),
    )
    db_bytes = db_path.read_bytes()
    sessions_root = paths.data / "workspace" / "sessions"
    old_deleted_at = _iso(NOW - 40 * DAY)
    old_mtime = NOW - 40 * DAY

    deleted_old = _make_session_dir(
        sessions_root, "deleted_old", mtime=old_mtime,
        tombstone={"session_id": "session-deleted", "deleted_at": old_deleted_at},
    )
    _make_session_dir(sessions_root, "live_session", mtime=old_mtime)
    # Archived live sessions carry no tombstone and stay protected.
    _make_session_dir(sessions_root, "archived_session", mtime=old_mtime)
    _make_session_dir(
        sessions_root, "tombstoned_active", mtime=old_mtime,
        tombstone={"session_id": "session-active-tomb", "deleted_at": old_deleted_at},
    )
    _make_session_dir(
        sessions_root, "tombstoned_workspace_active", mtime=old_mtime,
        tombstone={"session_id": "session-live", "deleted_at": old_deleted_at},
    )
    _make_session_dir(
        sessions_root, "tombstoned_unarchived", mtime=old_mtime,
        tombstone={"session_id": "session-unarchived", "deleted_at": old_deleted_at},
    )
    _make_session_dir(
        sessions_root, "invalid_tombstone_false", mtime=old_mtime,
        tombstone={"session_id": "x", "deleted_at": old_deleted_at, "deleted": False},
    )
    _make_session_dir(
        sessions_root, "invalid_tombstone_json", mtime=old_mtime,
        raw_tombstone="{not-json",
    )
    _make_session_dir(
        sessions_root, "deleted_recent", mtime=NOW - 3600,
        tombstone={"session_id": "session-recent", "deleted_at": _iso(NOW - 3600)},
    )

    context = _context(project)
    criteria = {"older_than_days": 7, "keep_newest": 0, "item_ids": None}
    result = sessions_provider.scan(
        project.root, "deleted_session_residue", now=NOW, criteria=criteria, context=context,
    )
    assert result["ok"] is True and result["error"] == ""
    items = _by_name(result)
    assert items["deleted_old"]["protected"] is False
    assert items["deleted_old"]["eligible"] is True
    assert items["deleted_old"]["reason"] == "deleted_session_workspace"
    assert items["deleted_old"]["sizeBytes"] > 0
    for name, reason in (
        ("live_session", "not_deleted_tombstone"),
        ("archived_session", "not_deleted_tombstone"),
        ("tombstoned_active", "session_active"),
        ("tombstoned_workspace_active", "session_active"),
        ("tombstoned_unarchived", "session_active"),
        ("invalid_tombstone_false", "invalid_tombstone"),
        ("invalid_tombstone_json", "invalid_tombstone"),
        ("deleted_recent", "too_recent"),
    ):
        assert items[name]["protected"] is True, name
        assert items[name]["eligible"] is False, name
        assert items[name]["reason"] == reason, name

    plan = engine.plan_cleanup(
        project.root, [{"category": "deleted_session_residue"}],
        now=NOW, projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    assert [sample["id"] for sample in plan["samples"]] == ["session-residue:deleted_old"]
    assert "隔离区" in plan["quarantineNotice"] and "7" in plan["quarantineNotice"]
    executed = engine.execute_cleanup(
        project.root, plan["planId"], plan["fingerprint"],
        now=NOW, projects_home=project.projects_home,
    )
    assert executed["ok"] is True and executed["status"] == "applied"
    assert executed["quarantinedCount"] == 1
    assert executed["quarantinedBytes"] == plan["totalBytes"]
    assert executed["releasedBytes"] == 0
    assert not deleted_old.exists()
    quarantine_root = paths.data / ".cleanup" / "quarantine"
    entries = [entry for entry in quarantine_root.iterdir() if entry.is_dir()]
    assert len(entries) == 1
    manifest = json.loads((entries[0] / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["sourceCategory"] == "deleted_session_residue"
    assert manifest["status"] == "quarantined"
    assert manifest["retentionDays"] == 7
    assert manifest["expiresAt"] == _iso(NOW + 7 * DAY)
    original_path = manifest["items"][0]["originalPath"]
    assert os.path.normcase(original_path) == os.path.normcase(str(deleted_old.absolute()))
    assert manifest["items"][0]["name"] == "deleted_old"
    assert (entries[0] / "payload" / manifest["items"][0]["payloadName"]).is_dir()
    # The active/archived stores and remaining session workspaces are untouched.
    assert db_path.read_bytes() == db_bytes
    for kept in (
        "live_session", "archived_session", "tombstoned_active", "tombstoned_workspace_active",
        "tombstoned_unarchived", "invalid_tombstone_false", "invalid_tombstone_json", "deleted_recent",
    ):
        assert (sessions_root / kept).exists(), kept


def test_deleted_session_residue_legacy_root_degrades_without_blocking_governed(project):
    paths = project.paths
    db_path = _create_conversation_db(paths, active_id="session-live", runtime_ids=("session-live",))
    sessions_root = paths.data / "workspace" / "sessions"
    deleted_old = _make_session_dir(
        sessions_root, "deleted_old", mtime=NOW - 40 * DAY,
        tombstone={"session_id": "session-deleted", "deleted_at": _iso(NOW - 40 * DAY)},
    )
    legacy_root = project.root / "workspace" / "sessions"
    legacy_dir = _make_session_dir(
        legacy_root, "legacy_dir", mtime=NOW - 40 * DAY,
        tombstone={"session_id": "legacy-deleted", "deleted_at": _iso(NOW - 40 * DAY)},
    )
    # No legacy chat database: legacy entries stay protected, canonical still cleanable.
    assert not (project.root / "workspace" / "chat" / "conversations.sqlite3").exists()

    context = _context(project)
    result = sessions_provider.scan(
        project.root, "deleted_session_residue", now=NOW,
        criteria={"older_than_days": 7, "keep_newest": 0, "item_ids": None},
        context=context,
    )
    assert result["ok"] is True and result["error"] == ""
    items = _by_name(result)
    assert items["legacy_dir"]["protected"] is True
    assert items["legacy_dir"]["eligible"] is False
    assert items["legacy_dir"]["reason"] == "session_store_missing"
    assert items["legacy_dir"]["detail"]["rootKind"] == "legacy"
    assert items["deleted_old"]["eligible"] is True
    assert items["deleted_old"]["detail"]["rootKind"] == "governed"

    plan = engine.plan_cleanup(
        project.root, [{"category": "deleted_session_residue"}],
        now=NOW, projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    assert [sample["id"] for sample in plan["samples"]] == ["session-residue:deleted_old"]
    executed = engine.execute_cleanup(
        project.root, plan["planId"], plan["fingerprint"],
        now=NOW, projects_home=project.projects_home,
    )
    assert executed["ok"] is True and executed["status"] == "applied"
    assert executed["quarantinedCount"] == 1
    assert not deleted_old.exists()
    assert legacy_dir.exists()
    assert db_path.exists()


@pytest.mark.parametrize(("corrupt", "error"), [(False, "session_store_missing"), (True, "session_store_unreadable")])
def test_deleted_session_residue_canonical_store_failure_is_closed(project, corrupt, error):
    paths = project.paths
    sessions_root = paths.data / "workspace" / "sessions"
    _make_session_dir(
        sessions_root, "deleted_old", mtime=NOW - 40 * DAY,
        tombstone={"session_id": "session-deleted", "deleted_at": _iso(NOW - 40 * DAY)},
    )
    db_path = paths.data / "workspace" / "chat" / "conversations.sqlite3"
    if corrupt:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        db_path.write_bytes(b"this is not a sqlite database")
    else:
        assert not db_path.exists()

    result = sessions_provider.scan(
        project.root, "deleted_session_residue", now=NOW,
        criteria={"older_than_days": 7, "keep_newest": 0, "item_ids": None},
        context=_context(project),
    )
    assert result["ok"] is False
    assert result["error"] == error
    assert result["items"] == []
    blocked = engine.plan_cleanup(
        project.root, [{"category": "deleted_session_residue"}],
        now=NOW, projects_home=project.projects_home,
    )
    assert blocked["ok"] is False and blocked["status"] == "blocked"
    assert blocked["error"] == "category_unavailable"


# ---------------------------------------------------------------------------
# dead_instance_storage
# ---------------------------------------------------------------------------


def _make_instance(
    projects_home: Path,
    project_id: str,
    instance_id: str,
    *,
    project_root: Path | None,
    mtime: float,
    state_payload: dict | None = None,
    write_state: bool = True,
) -> Path:
    instance_dir = projects_home / project_id / "instances" / instance_id
    runtime_dir = instance_dir / "runtime" / "runtime-manager"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    if write_state:
        payload = state_payload if state_payload is not None else {"schemaVersion": 3, "projectRoot": str(project_root)}
        (runtime_dir / "state.json").write_text(json.dumps(payload), encoding="utf-8")
    else:
        (runtime_dir / "notes.txt").write_text("no state", encoding="utf-8")
    _set_mtime(instance_dir, mtime)
    return instance_dir


def _dead_instance_dir(projects_home: Path, project_id: str, dead_root: Path, *, age_days: float = 30.0):
    instance_id = vibelution_storage.instance_id_for_project(str(dead_root))
    instance_dir = _make_instance(
        projects_home, project_id, instance_id,
        project_root=dead_root, mtime=NOW - age_days * DAY,
    )
    return instance_id, instance_dir


def test_dead_instance_storage_scan_protection_rules(project, tmp_path):
    projects_home = project.projects_home
    # projectRoot still exists -> never proven dead.
    existing_root = tmp_path / "existing-dead-project"
    existing_root.mkdir()
    existing_id, _ = _dead_instance_dir(projects_home, "proj-existing", existing_root)

    dead_root = tmp_path / "gone-referenced-project"
    referenced_id, referenced_dir = _dead_instance_dir(projects_home, "proj-referenced", dead_root)
    project.registry_path.write_text(
        json.dumps(
            {
                "schemaVersion": 3,
                "instances": {
                    "other-instance": {"projectRoot": str(dead_root), "instanceId": "other"},
                },
            }
        ),
        encoding="utf-8",
    )

    no_state_id = "no-state-instance"
    no_state_dir = _make_instance(
        projects_home, "proj-nostate", no_state_id,
        project_root=dead_root, mtime=NOW - 30 * DAY, write_state=False,
    )

    result = instances_provider.scan(
        project.root, "dead_instance_storage", now=NOW,
        criteria={"older_than_days": 7, "keep_newest": 0, "item_ids": None},
        context=_context(project),
    )
    assert result["ok"] is True and result["error"] == ""
    items = {item["id"]: item for item in result["items"]}
    current_id = project.paths.instance_id
    current = items[f"instance:{project.paths.project_id}:{current_id}"]
    assert current["protected"] is True and current["eligible"] is False
    assert current["reason"] == "current_instance"

    existing = items[f"instance:proj-existing:{existing_id}"]
    assert existing["protected"] is True and existing["eligible"] is False
    assert existing["reason"] == "project_root_exists"

    referenced = items[f"instance:proj-referenced:{referenced_id}"]
    assert referenced["protected"] is True and referenced["eligible"] is False
    assert referenced["reason"] == "registry_referenced"
    assert referenced_dir.exists()

    no_state = items[f"instance:proj-nostate:{no_state_id}"]
    assert no_state["protected"] is True and no_state["eligible"] is False
    assert no_state["reason"] == "state_unproven"
    assert no_state_dir.exists()

    # Corrupt registry fails the whole category closed instead of guessing.
    project.registry_path.write_text("{corrupt", encoding="utf-8")
    corrupt = instances_provider.scan(
        project.root, "dead_instance_storage", now=NOW,
        criteria={"older_than_days": 7, "keep_newest": 0, "item_ids": None},
        context=_context(project),
    )
    assert corrupt["ok"] is False
    assert corrupt["error"] == "instances_registry_unreadable"
    assert corrupt["items"] == []
    blocked = engine.plan_cleanup(
        project.root, [{"category": "dead_instance_storage"}],
        now=NOW, projects_home=project.projects_home,
    )
    assert blocked["ok"] is False and blocked["error"] == "category_unavailable"


def test_dead_instance_scan_skips_tree_metrics_for_protected_instances(
    project, tmp_path, monkeypatch
):
    projects_home = project.projects_home
    existing_root = tmp_path / "existing-fast-project"
    existing_root.mkdir()
    existing_id, _ = _dead_instance_dir(projects_home, "proj-existing", existing_root)
    no_state_id = "no-state-fast"
    _make_instance(
        projects_home, "proj-nostate", no_state_id,
        project_root=tmp_path / "missing-fast-root",
        mtime=NOW - 30 * DAY, write_state=False,
    )
    dead_root = tmp_path / "gone-fast-project"
    dead_id, dead_dir = _dead_instance_dir(projects_home, "deadproj", dead_root)

    measured: list[str] = []
    original = instances_provider._tree_metrics

    def tracking_tree_metrics(instance_dir, utils, dir_stat):
        measured.append(instance_dir.name)
        return original(instance_dir, utils, dir_stat)

    monkeypatch.setattr(instances_provider, "_tree_metrics", tracking_tree_metrics)
    result = instances_provider.scan(
        project.root, "dead_instance_storage", now=NOW,
        criteria={"older_than_days": 7, "keep_newest": 0, "item_ids": None},
        context=_context(project),
    )
    assert result["ok"] is True and result["error"] == ""
    items = {item["id"]: item for item in result["items"]}
    assert items[f"instance:proj-existing:{existing_id}"]["reason"] == "project_root_exists"
    assert items[f"instance:proj-nostate:{no_state_id}"]["reason"] == "state_unproven"
    dead = items[f"instance:deadproj:{dead_id}"]
    assert dead["eligible"] is True and dead["reason"] == "proven_dead_instance"
    assert dead["sizeBytes"] > 0
    # Only the proven-dead candidate pays for the full tree walk.
    assert measured == [dead_id]
    assert dead_dir.exists()


def test_dead_instance_storage_execute_deletes_proven_dead_only(project, tmp_path):
    projects_home = project.projects_home
    dead_root = tmp_path / "gone-dead-project"
    assert not dead_root.exists()
    instance_id, instance_dir = _dead_instance_dir(projects_home, "deadproj", dead_root)

    plan = engine.plan_cleanup(
        project.root,
        [{"category": "dead_instance_storage", "older_than_days": 7, "keep_newest": 0}],
        now=NOW, projects_home=projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    assert [sample["id"] for sample in plan["samples"]] == [f"instance:deadproj:{instance_id}"]
    assert plan["totalBytes"] > 0
    executed = engine.execute_cleanup(
        project.root, plan["planId"], plan["fingerprint"],
        now=NOW, projects_home=projects_home,
    )
    assert executed["ok"] is True and executed["status"] == "applied"
    assert executed["deletedCount"] == 1
    assert executed["releasedBytes"] == plan["totalBytes"]
    assert not instance_dir.exists()
    # Current instance directory (holding this project's marker) is untouched.
    assert project.paths.instance_home.exists()
