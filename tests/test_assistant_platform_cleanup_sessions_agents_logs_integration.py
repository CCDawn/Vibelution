"""Integration checks for session/Agent/log platform cleanup categories."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

import vibelution_storage
from core.assistant_runtime import actions as runtime_actions
from core.assistant_runtime import platform_cleanup as engine
from core.assistant_runtime import platform_cleanup_files as files_provider
from core.launcher import frontend_build
from core.runtime_manager import instances_registry
from core.web.services.local_assistant import platform_cleanup_actions as cleanup_actions

NOW = 1_800_000_000.0
DAY = 86400.0


def _write_project_identity(root: Path, project_id: str) -> None:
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


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir(parents=True, exist_ok=True)
    _write_project_identity(root, "cleanup-integration-project")
    paths = vibelution_storage.resolve_project_storage_paths(root, projects_home=tmp_path / "projects")
    _write_migration_marker(paths)
    registry_path = tmp_path / "instances.json"
    monkeypatch.setattr(instances_registry, "instances_registry_path", lambda: registry_path)
    monkeypatch.setattr(files_provider, "_managed_desktop_root", lambda: tmp_path / "managed-desktop")
    monkeypatch.setattr(files_provider, "_running_process_paths", lambda: [])
    monkeypatch.setattr(
        frontend_build,
        "_serving_frontend_release_leases",
        lambda _root: {"releases": [], "unknown": False},
    )
    return root, paths


def test_new_categories_have_expected_defaults_and_rule_limits():
    assert engine.MAX_PLAN_RULES == 15
    assert cleanup_actions._MAX_RULES == 15
    assert engine.CATEGORY_ORDER.index("archived_sessions") > engine.CATEGORY_ORDER.index("deleted_session_residue")
    assert engine.CATEGORY_ORDER.index("stale_session_records") > engine.CATEGORY_ORDER.index("archived_sessions")
    assert engine.CATEGORY_ORDER.index("archived_agents") > engine.CATEGORY_ORDER.index("stale_session_records")
    assert engine.CATEGORY_ORDER.index("log_files") > engine.CATEGORY_ORDER.index("terminal_work_runs")

    archived = engine.CATEGORY_SPECS["archived_sessions"]
    assert archived["cleanupMode"] == "quarantine"
    assert archived["defaultOlderThanDays"] == 7

    stale = engine.CATEGORY_SPECS["stale_session_records"]
    assert stale["cleanupMode"] == "delete"
    assert stale["defaultOlderThanDays"] == 3

    agents = engine.CATEGORY_SPECS["archived_agents"]
    assert agents["cleanupMode"] == "delete"
    assert agents["defaultOlderThanDays"] == 3

    logs = engine.CATEGORY_SPECS["log_files"]
    assert logs["cleanupMode"] == "delete"
    assert logs["defaultOlderThanDays"] == 7
    assert logs["defaultKeepNewest"] == 5


def test_scan_category_forwards_provider_summary_and_rejects_non_dict(tmp_path, monkeypatch):
    module = types.ModuleType("test_cleanup_integration_provider")
    module.scan = lambda root, category, *, now, criteria, context: {
        "ok": True,
        "items": [],
        "policy": "policy",
        "summary": {"totalFiles": 2, "groups": [{"name": "logs", "bytes": 12}]},
    }
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setitem(engine._PROVIDER_MODULES, "logs", module.__name__)

    result = engine._scan_category(
        "log_files",
        root=tmp_path,
        context={},
        criteria={"older_than_days": 7, "keep_newest": 0, "item_ids": None},
        now=NOW,
        errors={},
    )
    assert result["ok"] is True
    assert result["summary"] == {"totalFiles": 2, "groups": [{"name": "logs", "bytes": 12}]}

    module.scan = lambda root, category, *, now, criteria, context: {
        "ok": True,
        "items": [],
        "policy": "policy",
        "summary": ["not", "a", "dict"],
    }
    invalid = engine._scan_category(
        "log_files",
        root=tmp_path,
        context={},
        criteria={"older_than_days": 7, "keep_newest": 0, "item_ids": None},
        now=NOW,
        errors={},
    )
    assert invalid["ok"] is True
    assert invalid["summary"] == {}


def test_execute_category_item_forwards_project_ops_context(tmp_path, monkeypatch):
    captured = {}
    module = types.ModuleType("test_cleanup_integration_execute_provider")

    def execute_item(root, category, item, *, now, context):
        captured["category"] = category
        captured["project_ops"] = context.get("project_ops")
        return {"status": "deleted", "releasedBytes": int(item.get("sizeBytes") or 0)}

    module.execute_item = execute_item
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setitem(engine._PROVIDER_MODULES, "logs", module.__name__)
    ops = {"purge_archived_agent": lambda agent_id, expected_config_revision=None: {"ok": True}}
    fresh = {
        "id": "log:fake:1",
        "name": "old.log.1",
        "source": "runtime/launcher/old.log.1",
        "sizeBytes": 10,
        "modifiedAt": NOW - 10 * DAY,
        "eligible": True,
        "protected": False,
        "reason": "",
        "detail": {},
        "target": tmp_path / "old.log.1",
    }
    result = engine._execute_category_item(
        "log_files",
        root=tmp_path,
        context={"project_ops": ops},
        fresh=fresh,
        now=NOW,
    )
    assert result["status"] == "deleted"
    assert captured["category"] == "log_files"
    assert captured["project_ops"] is ops


def test_execute_cleanup_passes_project_ops_to_provider_without_persisting(project, monkeypatch):
    root, paths = project
    captured = {}
    item = {
        "id": "log:fake:1",
        "name": "old.log.1",
        "source": "runtime/launcher/old.log.1",
        "sizeBytes": 10,
        "modifiedAt": NOW - 10 * DAY,
        "eligible": True,
        "protected": False,
        "reason": "",
        "detail": {},
        "target": root / "old.log.1",
    }
    module = types.ModuleType("test_cleanup_integration_flow_provider")
    module.scan = lambda scan_root, category, *, now, criteria, context: {
        "ok": True,
        "items": [dict(item)],
        "policy": "policy",
        "summary": {"totalFiles": 1},
    }

    def execute_item(exec_root, category, fresh, *, now, context):
        captured["project_ops"] = context.get("project_ops")
        return {"status": "deleted", "releasedBytes": 10}

    module.execute_item = execute_item
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setitem(engine._PROVIDER_MODULES, "logs", module.__name__)

    plan = engine.plan_cleanup(
        root,
        [{"category": "log_files", "older_than_days": 7, "keep_newest": 0}],
        now=NOW,
        projects_home=paths.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    plan_file = paths.data / ".cleanup" / "plans" / f"{plan['planId']}.json"
    stored = json.loads(plan_file.read_text(encoding="utf-8"))
    assert "projectOps" not in stored and "project_ops" not in stored

    ops = {"delete_archived_session": lambda session_id: {"ok": True}}
    executed = engine.execute_cleanup(
        root,
        plan["planId"],
        plan["fingerprint"],
        now=NOW + 60,
        projects_home=paths.projects_home,
        project_ops=ops,
    )
    assert executed["ok"] is True
    assert executed["deletedCount"] == 1
    assert captured["project_ops"] is ops


def test_project_operations_binding_mapping_and_fail_closed(monkeypatch, tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    calls = []

    class Service:
        def main_project_binding(self):
            return ("project-1", root)

    monkeypatch.setattr(runtime_actions, "_binding", (Service(), object(), None))
    monkeypatch.setattr(
        runtime_actions,
        "call_platform_project_operation",
        lambda project_id, operation, arguments, *, timeout_seconds=60.0: calls.append(
            (project_id, operation, arguments, timeout_seconds)
        )
        or {"schemaVersion": 1, "ok": True, "status": "deleted"},
    )

    ops = cleanup_actions._project_operations(root)
    assert set(ops) == {
        "delete_archived_session",
        "purge_retired_session_record",
        "purge_archived_agent",
    }
    ops["delete_archived_session"]("s-1")
    ops["purge_retired_session_record"]("s-2")
    ops["purge_archived_agent"]("a-1", 7)
    ops["purge_archived_agent"]("a-2")
    assert calls == [
        ("project-1", "delete_archived_session", {"sessionId": "s-1"}, 45.0),
        ("project-1", "purge_retired_session_record", {"sessionId": "s-2"}, 45.0),
        (
            "project-1",
            "purge_archived_agent",
            {"agentId": "a-1", "expectedConfigRevision": 7},
            120.0,
        ),
        (
            "project-1",
            "purge_archived_agent",
            {"agentId": "a-2", "expectedConfigRevision": None},
            120.0,
        ),
    ]

    assert cleanup_actions._project_operations(tmp_path / "other") is None
    monkeypatch.setattr(runtime_actions, "_binding", None)
    assert cleanup_actions._project_operations(root) is None
    monkeypatch.setattr(runtime_actions, "_binding", (object(), object(), None))
    assert cleanup_actions._project_operations(root) is None
