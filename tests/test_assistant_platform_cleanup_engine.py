"""Platform cleanup engine: overview, bounded plans, execute gates and quarantine."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import vibelution_storage
from core.assistant_runtime import platform_cleanup as engine
from core.assistant_runtime import platform_cleanup_files as files_provider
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
    project_state = _make_project(tmp_path / "project", tmp_path / "projects")
    registry_path = tmp_path / "instances.json"
    monkeypatch.setattr(instances_registry, "instances_registry_path", lambda: registry_path)
    monkeypatch.setattr(files_provider, "_managed_desktop_root", lambda: tmp_path / "managed-desktop")
    monkeypatch.setattr(files_provider, "_running_process_paths", lambda: [])
    monkeypatch.setattr(
        frontend_build,
        "_serving_frontend_release_leases",
        lambda _root: {"releases": [], "unknown": False},
    )
    project_state.registry_path = registry_path
    project_state.tmp = tmp_path
    return project_state


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _strings(key)
            yield from _strings(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _strings(item)


def _assert_no_abs_path(payload, *paths: Path) -> None:
    needles = []
    for path in paths:
        text = str(path)
        needles.extend({text, os.path.normcase(text), text.replace("\\", "/")})
    for value in _strings(payload):
        folded = value.replace("\\", "/")
        for needle in needles:
            assert needle not in value, f"absolute path leaked: {value!r}"
            assert needle.replace("\\", "/") not in folded, f"absolute path leaked: {value!r}"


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


def _frontend_fixture(project) -> Path:
    """Default keep_newest=5 layout: 5 retained releases + active + 2 old releases."""
    _make_build(project, "release-active", mtime=NOW - 60 * DAY)
    _make_build(project, "release-new", mtime=NOW - 2 * DAY, payload=b"<html>new</html>")
    for index in range(1, 5):
        _make_build(project, f"release-keep{index}", mtime=NOW - (24 + index) * DAY, payload=b"<html>keep</html>")
    _make_build(project, "release-old1", mtime=NOW - 40 * DAY, payload=b"<html>old1</html>")
    _make_build(project, "release-old2", mtime=NOW - 41 * DAY, payload=b"<html>old2</html>")
    _make_build(project, "stage-new", mtime=NOW - 3600, payload=b"<html>stage new</html>")
    stage_old = project.root / "web" / ".vibelution-builds" / "stage-old"
    stage_old.mkdir(parents=True, exist_ok=True)
    (stage_old / "index.html").write_bytes(b"<html>stage old</html>")
    _set_mtime(stage_old, NOW - 40 * DAY)
    _set_active_build(project, "release-active")
    return stage_old


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------


def test_overview_is_read_only_lists_categories_and_leaks_no_absolute_paths(project):
    for index in range(7):
        _make_build(project, f"release-0{index}", mtime=NOW - 40 * DAY, payload=b"x" * (index + 1))
    _set_active_build(project, "release-00")

    result = engine.overview(project.root, now=NOW, projects_home=project.projects_home)

    assert result["ok"] is True
    assert result["status"] == "observed"
    assert result["action"] == "platform_cleanup_overview"
    assert result["generatedAt"] == _iso(NOW)
    assert result["projectId"] == "cleanup-test-project"
    assert [entry["category"] for entry in result["categories"]] == list(engine.CATEGORY_ORDER)
    assert len(result["categories"]) == 15
    assert "maxBytes" in result["quarantine"]
    assert result["quarantine"]["maxBytes"] == engine.MAX_QUARANTINE_BYTES
    assert set(result["totals"]) >= {
        "cleanableBytes", "directBytes", "quarantineBytes", "protectedBytes", "retainedCount",
    }
    # 7 releases with default keep_newest=5: active is rank 0, ranks 1-4 kept,
    # releases 05 and 06 are old enough to be cleanable.
    frontend = next(entry for entry in result["categories"] if entry["category"] == "frontend_builds")
    assert frontend["available"] is True
    assert frontend["eligibleCount"] == 2
    assert frontend["eligibleBytes"] > 0
    assert frontend["protectedCount"] >= 1
    assert frontend["samples"]
    assert result["totals"]["cleanableBytes"] >= frontend["eligibleBytes"]
    assert result["totals"]["directBytes"] == result["totals"]["cleanableBytes"]
    assert result["totals"]["quarantineBytes"] == 0
    assert isinstance(result["nextStep"], str) and result["nextStep"]
    assert result["lastRuns"] == []
    _assert_no_abs_path(result, project.tmp, project.root, project.projects_home, project.paths.data)
    # Overview never creates the cleanup area.
    assert not (project.paths.data / ".cleanup").exists()


def test_overview_reports_quarantine_summary_and_safe_policy(project):
    snapshot = project.paths.data / "backups" / "project-snapshots" / "backup_old.zip"
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    snapshot.write_bytes(b"snapshot-bytes")
    _set_mtime(snapshot, NOW - 40 * DAY)
    result = engine.overview(project.root, now=NOW, projects_home=project.projects_home)
    snapshots = next(entry for entry in result["categories"] if entry["category"] == "project_snapshots")
    assert snapshots["available"] is True
    assert snapshots["totalCount"] == 1
    assert snapshots["eligibleCount"] == 0
    assert snapshots["protectedCount"] == 0
    assert snapshots["retainedCount"] == 1
    assert result["quarantine"]["activeCount"] == 0
    assert result["quarantine"]["expiredCount"] == 0
    assert not (project.paths.data / ".cleanup").exists()


# ---------------------------------------------------------------------------
# Plan and direct-delete execute flow
# ---------------------------------------------------------------------------


def test_plan_and_execute_direct_delete_flow(project):
    _frontend_fixture(project)
    rules = [{"category": "frontend_builds"}]

    plan = engine.plan_cleanup(project.root, rules, now=NOW, projects_home=project.projects_home)

    assert plan["ok"] is True
    assert plan["status"] == "planned"
    assert plan["action"] == "platform_cleanup_plan"
    assert plan["expiresInSeconds"] == engine.PLAN_TTL_SECONDS == 1800
    assert plan["expiresAt"] == _iso(NOW + engine.PLAN_TTL_SECONDS)
    assert plan["planId"].startswith("pcp_") and len(plan["planId"]) == 36
    assert len(plan["fingerprint"]) == 64
    assert plan["itemCount"] == 3
    assert plan["deferredCount"] == 0
    assert plan["rules"] == [
        {
            "category": "frontend_builds",
            "olderThanDays": 7,
            "keepNewest": 5,
            "matchedCount": 3,
            "matchedBytes": plan["totalBytes"],
            "selectedCount": 3,
            "selectedBytes": plan["totalBytes"],
        }
    ]
    selected_ids = {sample["id"] for sample in plan["samples"]}
    assert selected_ids == {
        "frontend:release-old1", "frontend:release-old2", "frontend:stage-old",
    }
    assert plan["samples"]
    _assert_no_abs_path(plan, project.tmp, project.root, project.projects_home, project.paths.data)

    cleanup_root = project.paths.data / ".cleanup"
    plan_path = cleanup_root / "plans" / f"{plan['planId']}.json"
    stored = json.loads(plan_path.read_text(encoding="utf-8"))
    assert stored["status"] == "pending"
    assert stored["fingerprint"] == plan["fingerprint"]
    assert stored["projectRoot"] == str(project.root)

    builds_root = project.root / "web" / ".vibelution-builds"
    protected = ("release-active", "release-new", "stage-new")
    expected_released = plan["totalBytes"]
    result = engine.execute_cleanup(
        project.root, plan["planId"], plan["fingerprint"],
        now=NOW, projects_home=project.projects_home,
    )

    assert result["ok"] is True
    assert result["status"] == "applied"
    assert result["action"] == "platform_cleanup_execute"
    assert result["deletedCount"] == 3
    assert result["quarantinedCount"] == 0
    assert result["skippedCount"] == 0
    assert result["failedCount"] == 0
    assert result["releasedBytes"] == expected_released
    assert result["itemCount"] == 3
    assert result["items"] and all(item["status"] == "deleted" for item in result["items"])
    for name in ("release-old1", "release-old2", "stage-old"):
        assert not (builds_root / name).exists(), name
    for name in protected:
        assert (builds_root / name).exists(), name

    ledger_path = cleanup_root / "ledger.jsonl"
    ledger_lines = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(ledger_lines) == 1
    assert ledger_lines[0]["planId"] == plan["planId"]
    assert ledger_lines[0]["status"] == "applied"
    assert ledger_lines[0]["deletedCount"] == 3
    assert ledger_lines[0]["releasedBytes"] == expected_released
    assert ledger_lines[0]["categories"] == ["frontend_builds"]
    assert ledger_lines[0]["entryId"] == result["ledgerEntryId"]

    completed = json.loads(plan_path.read_text(encoding="utf-8"))
    assert completed["status"] == "completed"
    assert completed["completedAt"] == _iso(NOW)
    assert completed["receipt"]["status"] == "applied"
    assert completed["receipt"]["deletedCount"] == 3
    assert completed["receipt"]["entryId"] == result["ledgerEntryId"]

    again = engine.execute_cleanup(
        project.root, plan["planId"], plan["fingerprint"],
        now=NOW, projects_home=project.projects_home,
    )
    assert again["ok"] is False
    assert again["status"] == "blocked"
    assert again["error"] == "plan_already_used"
    assert again["receipt"]["entryId"] == result["ledgerEntryId"]
    assert len(ledger_path.read_text(encoding="utf-8").splitlines()) == 1


# ---------------------------------------------------------------------------
# Quarantine provider flow
# ---------------------------------------------------------------------------


def _snapshot_fixture(project) -> Path:
    snapshots = project.paths.data / "backups" / "project-snapshots"
    snapshots.mkdir(parents=True, exist_ok=True)
    old = snapshots / "backup_old.zip"
    old.write_bytes(b"old-snapshot-bytes")
    new = snapshots / "backup_new.zip"
    new.write_bytes(b"new-snapshot-bytes")
    _set_mtime(old, NOW - 40 * DAY)
    _set_mtime(new, NOW - 1 * DAY)
    return old


def test_quarantine_flow_manifest_retention_and_expiry(project):
    old = _snapshot_fixture(project)
    rules = [{"category": "project_snapshots", "older_than_days": 7, "keep_newest": 1}]
    plan = engine.plan_cleanup(project.root, rules, now=NOW, projects_home=project.projects_home)
    assert plan["ok"] is True and plan["status"] == "planned"
    assert plan["itemCount"] == 1
    assert plan["totalBytes"] == old.stat().st_size
    assert "隔离区" in plan["quarantineNotice"] and "14" in plan["quarantineNotice"]

    old_size = old.stat().st_size
    result = engine.execute_cleanup(
        project.root, plan["planId"], plan["fingerprint"],
        now=NOW, projects_home=project.projects_home,
    )
    assert result["ok"] is True and result["status"] == "applied"
    assert result["quarantinedCount"] == 1
    assert result["quarantinedBytes"] == old_size
    assert result["releasedBytes"] == 0
    assert result["deletedCount"] == 0
    assert not old.exists()
    assert (project.paths.data / "backups" / "project-snapshots" / "backup_new.zip").exists()

    quarantine_root = project.paths.data / ".cleanup" / "quarantine"
    entries = [entry for entry in quarantine_root.iterdir() if entry.is_dir()]
    assert len(entries) == 1
    entry_dir = entries[0]
    manifest_path = entry_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["schemaVersion"] == 1
    assert manifest["entryId"] == entry_dir.name
    assert manifest["sourceCategory"] == "project_snapshots"
    assert manifest["status"] == "quarantined"
    assert manifest["expiresAt"] == _iso(NOW + 14 * DAY)
    assert manifest["totalBytes"] == len(b"old-snapshot-bytes")
    assert manifest["items"][0]["originalPath"] == str(old.absolute())
    payload = entry_dir / "payload" / manifest["items"][0]["payloadName"]
    assert payload.read_bytes() == b"old-snapshot-bytes"

    # Active, unexpired quarantine entries are never selected by quarantine_expired.
    during = NOW + 1 * DAY
    overview = engine.overview(project.root, now=during, projects_home=project.projects_home)
    assert overview["quarantine"]["activeCount"] == 1
    assert overview["quarantine"]["activeBytes"] == manifest["totalBytes"]
    assert overview["quarantine"]["expiredCount"] == 0
    q_category = next(entry for entry in overview["categories"] if entry["category"] == "quarantine_expired")
    assert q_category["available"] is True
    assert q_category["eligibleCount"] == 0
    assert q_category["samples"] and q_category["samples"][0]["reason"] == "not_expired"
    not_yet = engine.plan_cleanup(
        project.root, [{"category": "quarantine_expired"}],
        now=during, projects_home=project.projects_home,
    )
    assert not_yet["ok"] is True and not_yet["status"] == "empty"
    assert "planId" not in not_yet
    assert entry_dir.exists()

    # After expiresAt the entry becomes cleanable and is physically deleted.
    later = NOW + 15 * DAY
    expired_overview = engine.overview(project.root, now=later, projects_home=project.projects_home)
    assert expired_overview["quarantine"]["activeCount"] == 0
    assert expired_overview["quarantine"]["expiredCount"] == 1
    assert expired_overview["quarantine"]["expiredBytes"] == manifest["totalBytes"]
    expired_plan = engine.plan_cleanup(
        project.root, [{"category": "quarantine_expired"}],
        now=later, projects_home=project.projects_home,
    )
    assert expired_plan["ok"] is True and expired_plan["status"] == "planned"
    assert expired_plan["itemCount"] == 1
    assert expired_plan["samples"][0]["id"] == f"quarantine:{entry_dir.name}"
    assert expired_plan["totalBytes"] == manifest["totalBytes"]
    entry_size = sum(
        item.stat().st_size for item in entry_dir.rglob("*") if item.is_file()
    )
    expired_result = engine.execute_cleanup(
        project.root, expired_plan["planId"], expired_plan["fingerprint"],
        now=later, projects_home=project.projects_home,
    )
    assert expired_result["ok"] is True and expired_result["status"] == "applied"
    assert expired_result["deletedCount"] == 1
    assert expired_result["quarantinedCount"] == 0
    assert expired_result["releasedBytes"] == entry_size
    assert expired_result["items"][0]["status"] == "deleted"
    assert not entry_dir.exists()


def test_quarantine_budget_exceeded_keeps_source(project, monkeypatch):
    old = _snapshot_fixture(project)
    rules = [{"category": "project_snapshots", "older_than_days": 7, "keep_newest": 1}]
    plan = engine.plan_cleanup(project.root, rules, now=NOW, projects_home=project.projects_home)
    assert plan["ok"] is True
    monkeypatch.setattr(engine, "MAX_QUARANTINE_BYTES", 8)
    result = engine.execute_cleanup(
        project.root, plan["planId"], plan["fingerprint"],
        now=NOW, projects_home=project.projects_home,
    )
    assert result["ok"] is False and result["status"] == "blocked"
    assert result["quarantinedCount"] == 0
    assert result["skippedCount"] == 1
    assert result["items"][0]["status"] == "skipped"
    assert result["items"][0]["error"] == "quarantine_budget_exceeded"
    assert old.exists()
    assert not (project.paths.data / ".cleanup" / "quarantine").exists()


# ---------------------------------------------------------------------------
# Execute safety gates
# ---------------------------------------------------------------------------


def _old_package_tree(project) -> list[Path]:
    root = project.paths.runtime / "runtime-manager" / "hot-restart" / "failure-packages"
    new = root / "pkg-new"
    new.mkdir(parents=True, exist_ok=True)
    (new / "log.txt").write_bytes(b"new")
    _set_mtime(new, NOW - 1 * DAY)
    old = root / "pkg-old"
    old.mkdir(parents=True, exist_ok=True)
    (old / "log.txt").write_bytes(b"old-package")
    _set_mtime(old, NOW - 30 * DAY)
    return [new, old]


def _package_plan(project):
    paths = _old_package_tree(project)
    plan = engine.plan_cleanup(
        project.root,
        [{"category": "hot_restart_failure_packages", "older_than_days": 7, "keep_newest": 1}],
        now=NOW, projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    return paths, plan


def test_execute_rejected_gate_errors(project, tmp_path):
    _, plan = _package_plan(project)
    plan_id, fingerprint = plan["planId"], plan["fingerprint"]

    unknown = engine.execute_cleanup(
        project.root, "pcp_" + "0" * 32, fingerprint, now=NOW, projects_home=project.projects_home,
    )
    assert unknown["ok"] is False and unknown["status"] == "blocked"
    assert unknown["error"] == "plan_not_found"

    wrong_fp = engine.execute_cleanup(
        project.root, plan_id, "0" * 64, now=NOW, projects_home=project.projects_home,
    )
    assert wrong_fp["ok"] is False and wrong_fp["error"] == "plan_tampered"

    expired = engine.execute_cleanup(
        project.root, plan_id, fingerprint, now=NOW + 1801, projects_home=project.projects_home,
    )
    assert expired["ok"] is False and expired["error"] == "plan_expired"

    other_home = tmp_path / "projects"
    other = _make_project(tmp_path / "other-project", other_home, project_id="cleanup-other-project")
    source_plan = project.paths.data / ".cleanup" / "plans" / f"{plan_id}.json"
    other_plan = other.paths.data / ".cleanup" / "plans" / f"{plan_id}.json"
    other_plan.parent.mkdir(parents=True, exist_ok=True)
    other_plan.write_text(source_plan.read_text(encoding="utf-8"), encoding="utf-8")
    mismatch = engine.execute_cleanup(
        other.root, plan_id, fingerprint, now=NOW, projects_home=other_home,
    )
    assert mismatch["ok"] is False and mismatch["error"] == "plan_mismatch"

    stored = json.loads(source_plan.read_text(encoding="utf-8"))
    stored["selected"][0]["sizeBytes"] += 1
    source_plan.write_text(json.dumps(stored), encoding="utf-8")
    tampered = engine.execute_cleanup(
        project.root, plan_id, fingerprint, now=NOW, projects_home=project.projects_home,
    )
    assert tampered["ok"] is False and tampered["error"] == "plan_tampered"

    invalid_id = engine.execute_cleanup(project.root, "bad", fingerprint, now=NOW, projects_home=project.projects_home)
    assert invalid_id["ok"] is False and invalid_id["error"] == "invalid_input"
    invalid_fp = engine.execute_cleanup(project.root, plan_id, "xyz", now=NOW, projects_home=project.projects_home)
    assert invalid_fp["ok"] is False and invalid_fp["error"] == "invalid_input"


def test_execute_skips_missing_and_newly_protected_items_without_affecting_others(project):
    _make_build(project, "release-keep-new", mtime=NOW - 2 * DAY)
    _make_build(project, "release-keep-old", mtime=NOW - 10 * DAY)
    _make_build(project, "release-missing", mtime=NOW - 30 * DAY)
    _make_build(project, "release-target", mtime=NOW - 31 * DAY)
    _make_build(project, "release-other", mtime=NOW - 32 * DAY)
    _make_build(project, "release-active", mtime=NOW - 60 * DAY)
    _set_active_build(project, "release-active")
    rules = [{"category": "frontend_builds", "older_than_days": 7, "keep_newest": 2}]
    plan = engine.plan_cleanup(project.root, rules, now=NOW, projects_home=project.projects_home)
    assert plan["itemCount"] == 3
    assert {sample["id"] for sample in plan["samples"]} == {
        "frontend:release-missing", "frontend:release-target", "frontend:release-other",
    }
    builds = project.root / "web" / ".vibelution-builds"
    # Planned items change before execution: one disappears, one becomes active/protected.
    import shutil

    shutil.rmtree(builds / "release-missing")
    _set_active_build(project, "release-target")

    result = engine.execute_cleanup(
        project.root, plan["planId"], plan["fingerprint"],
        now=NOW, projects_home=project.projects_home,
    )
    assert result["ok"] is True and result["status"] == "partial"
    assert result["deletedCount"] == 1
    assert result["skippedCount"] == 2
    assert result["failedCount"] == 0
    by_id = {item["id"]: item for item in result["items"]}
    assert by_id["frontend:release-missing"]["status"] == "skipped"
    assert by_id["frontend:release-missing"]["error"] == "item_missing"
    assert by_id["frontend:release-target"]["status"] == "skipped"
    assert by_id["frontend:release-target"]["error"] == "protected"
    assert by_id["frontend:release-other"]["status"] == "deleted"
    assert not (builds / "release-other").exists()
    assert (builds / "release-target").exists()
    assert (builds / "release-active").exists()
    assert (builds / "release-keep-new").exists()


def test_execute_skips_not_eligible_and_size_changed_items(project):
    packages = project.paths.runtime / "runtime-manager" / "hot-restart" / "failure-packages"
    for name, age, payload in (
        ("pkg-new", 1, b"new"),
        ("pkg-touch", 30, b"touch"),
        ("pkg-size", 31, b"small"),
        ("pkg-ok", 32, b"ok"),
    ):
        directory = packages / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "log.txt").write_bytes(payload)
        _set_mtime(directory, NOW - age * DAY)
    rules = [{"category": "hot_restart_failure_packages", "older_than_days": 7, "keep_newest": 1}]
    plan = engine.plan_cleanup(project.root, rules, now=NOW, projects_home=project.projects_home)
    assert {sample["id"] for sample in plan["samples"]} == {
        "failure-package:pkg-ok", "failure-package:pkg-size", "failure-package:pkg-touch",
    }
    # pkg-touch becomes recent (and is not the single keep-newest slot); pkg-size grows >1 MiB.
    _set_mtime(packages / "pkg-new", NOW - 3600)
    _set_mtime(packages / "pkg-touch", NOW - 7200)
    (packages / "pkg-size" / "big.bin").write_bytes(b"b" * (2 * 1024 * 1024))

    result = engine.execute_cleanup(
        project.root, plan["planId"], plan["fingerprint"],
        now=NOW, projects_home=project.projects_home,
    )
    assert result["ok"] is True and result["status"] == "partial"
    assert result["deletedCount"] == 1
    assert result["skippedCount"] == 2
    by_id = {item["id"]: item for item in result["items"]}
    assert by_id["failure-package:pkg-touch"]["error"] == "not_eligible_anymore"
    assert by_id["failure-package:pkg-size"]["error"] == "size_changed"
    assert by_id["failure-package:pkg-ok"]["status"] == "deleted"
    assert not (packages / "pkg-ok").exists()
    assert (packages / "pkg-size").exists()
    assert (packages / "pkg-touch").exists()


def test_plan_empty_result_and_invalid_rules(project):
    empty = engine.plan_cleanup(
        project.root, [{"category": "frontend_builds"}], now=NOW, projects_home=project.projects_home,
    )
    assert empty["ok"] is True and empty["status"] == "empty"
    assert empty["itemCount"] == 0 and empty["totalBytes"] == 0
    assert "planId" not in empty and "fingerprint" not in empty
    assert not (project.paths.data / ".cleanup").exists()

    quarantine_rule = engine.plan_cleanup(
        project.root,
        [{"category": "quarantine_expired", "item_ids": ["quarantine:q_example"]}],
        now=NOW, projects_home=project.projects_home,
    )
    assert quarantine_rule["ok"] is True and quarantine_rule["status"] == "empty"

    invalid_rules = [
        [],
        {"category": "frontend_builds"},
        ["frontend_builds"],
        [{"category": "unknown"}],
        [{"category": "frontend_builds"}, {"category": "frontend_builds"}],
        [{"category": "frontend_builds", "bogus": 1}],
        [{"category": "frontend_builds", "older_than_days": 0}],
        [{"category": "frontend_builds", "older_than_days": "7"}],
        [{"category": "frontend_builds", "older_than_days": True}],
        [{"category": "frontend_builds", "older_than_days": 4000}],
        [{"category": "frontend_builds", "keep_newest": -1}],
        [{"category": "frontend_builds", "keep_newest": "2"}],
        [{"category": "frontend_builds", "item_ids": []}],
        [{"category": "frontend_builds", "item_ids": ["../bad"]}],
        [{"category": "quarantine_expired", "older_than_days": -1}],
        [{"category": "quarantine_expired", "keep_newest": -1}],
        [{"category": "quarantine_expired", "keep_newest": 2}],
    ]
    for rules in invalid_rules:
        with pytest.raises(ValueError):
            engine.plan_cleanup(project.root, rules, now=NOW, projects_home=project.projects_home)
    for max_bytes in (0, -1, True, "10", engine.MAX_PLAN_MAX_BYTES + 1):
        with pytest.raises(ValueError):
            engine.plan_cleanup(
                project.root, [{"category": "frontend_builds"}],
                max_bytes=max_bytes, now=NOW, projects_home=project.projects_home,
            )


def test_plan_constants_ttl_and_budget_deferral(project):
    assert engine.PLAN_TTL_SECONDS == 1800
    assert engine.MAX_PLAN_ITEMS == 200
    assert engine.MAX_PLAN_RULES == 15
    assert engine.DEFAULT_PLAN_MAX_BYTES == 4 * 1024 ** 3
    assert engine.MAX_PLAN_MAX_BYTES == 20 * 1024 ** 3
    assert engine.MAX_QUARANTINE_BYTES == 8 * 1024 ** 3

    packages = project.paths.runtime / "runtime-manager" / "hot-restart" / "failure-packages"
    for name, age, size in (("pkg-new", 1, 10), ("pkg-a", 30, 1000), ("pkg-b", 31, 1000), ("pkg-c", 32, 1000)):
        directory = packages / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "data.bin").write_bytes(b"z" * size)
        _set_mtime(directory, NOW - age * DAY)
    plan = engine.plan_cleanup(
        project.root,
        [{"category": "hot_restart_failure_packages", "older_than_days": 7, "keep_newest": 1}],
        max_bytes=2000, now=NOW, projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    assert plan["itemCount"] == 2
    assert plan["totalBytes"] == 2000
    assert plan["deferredCount"] == 1
    assert plan["deferredBytes"] == 1000
    assert [sample["id"] for sample in plan["samples"]] == [
        "failure-package:pkg-c", "failure-package:pkg-b",
    ]
    summary = plan["rules"][0]
    assert summary["matchedCount"] == 3 and summary["matchedBytes"] == 3000
    assert summary["selectedCount"] == 2 and summary["selectedBytes"] == 2000
    stored = json.loads(
        (project.paths.data / ".cleanup" / "plans" / f"{plan['planId']}.json").read_text(encoding="utf-8")
    )
    assert stored["createdAt"] == _iso(NOW)
    assert stored["expiresAt"] == _iso(NOW + 1800)
    assert stored["maxBytes"] == 2000


# ---------------------------------------------------------------------------
# Fail-closed storage resolution
# ---------------------------------------------------------------------------


def test_missing_migration_marker_fails_closed_for_data_categories(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    _write_project_identity(root, "cleanup-no-marker")
    projects_home = tmp_path / "projects"
    paths = vibelution_storage.resolve_project_storage_paths(root, projects_home=projects_home)
    # External data home override must never be read; both it and the planned
    # instance data location carry old snapshots that must stay untouched.
    env_data = tmp_path / "env-data"
    for base in (paths.data, env_data):
        snapshot = base / "backups" / "project-snapshots" / "backup_old.zip"
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(b"snapshot")
        _set_mtime(snapshot, NOW - 40 * DAY)
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(env_data))
    registry_path = tmp_path / "instances.json"
    monkeypatch.setattr(instances_registry, "instances_registry_path", lambda: registry_path)
    monkeypatch.setattr(files_provider, "_managed_desktop_root", lambda: tmp_path / "managed-desktop")
    monkeypatch.setattr(files_provider, "_running_process_paths", lambda: [])
    monkeypatch.setattr(
        frontend_build, "_serving_frontend_release_leases",
        lambda _root: {"releases": [], "unknown": False},
    )
    legacy_package = root / ".runtime" / "runtime-manager" / "hot-restart" / "failure-packages" / "pkg-legacy"
    legacy_package.mkdir(parents=True, exist_ok=True)
    (legacy_package / "log.txt").write_bytes(b"legacy")
    _set_mtime(legacy_package, NOW - 40 * DAY)

    overview = engine.overview(root, now=NOW, projects_home=projects_home)
    categories = {entry["category"]: entry for entry in overview["categories"]}
    for category in (
        "project_snapshots", "deleted_session_residue", "dead_instance_storage", "quarantine_expired",
    ):
        assert categories[category]["available"] is False, category
        assert categories[category]["error"] == "storage_migration_incomplete", category
        assert categories[category]["eligibleCount"] == 0, category
        assert categories[category]["totalCount"] == 0, category
    assert overview["totals"]["quarantineBytes"] == 0
    # Runtime/logs keep their project-local locations before migration.
    assert categories["hot_restart_failure_packages"]["available"] is True
    assert categories["hot_restart_failure_packages"]["totalCount"] == 1

    blocked = engine.plan_cleanup(
        root, [{"category": "project_snapshots"}], now=NOW, projects_home=projects_home,
    )
    assert blocked["ok"] is False and blocked["status"] == "blocked"
    assert blocked["error"] == "category_unavailable"
    assert "storage_migration_incomplete" in blocked["message"]
    # No cleanup root was created and both old snapshots stayed untouched.
    assert not (paths.data / ".cleanup").exists()
    assert not (env_data / ".cleanup").exists()
    assert (paths.data / "backups" / "project-snapshots" / "backup_old.zip").exists()
    assert (env_data / "backups" / "project-snapshots" / "backup_old.zip").exists()
