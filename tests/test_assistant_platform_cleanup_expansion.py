"""Platform cleanup expansion: desktop staging, runtime results, terminal work runs."""

from __future__ import annotations

import importlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import vibelution_storage
from core.assistant_runtime import platform_cleanup as engine
from core.assistant_runtime import platform_cleanup_files as files_provider
from core.assistant_runtime import platform_cleanup_utils as utils
from core.launcher import desktop_shell, frontend_build
from core.runtime_manager import instances_registry, work_run_store
from core.web.services.local_assistant import platform_cleanup_actions as cleanup_actions
from core.web.services.local_assistant.management_approval import _risk

NOW = 1_800_000_000.0
DAY = 86400.0
HOUR = 3600.0

NEW_CATEGORIES = ("repo_desktop_staging", "runtime_manager_results", "terminal_work_runs")
SESSION_AGENT_LOG_CATEGORIES = (
    "archived_sessions",
    "stale_session_records",
    "archived_agents",
    "log_files",
)
EXPECTED_CATEGORY_ORDER = (
    "frontend_builds",
    "runtime_scenes",
    "project_snapshots",
    "hot_restart_failure_packages",
    "desktop_shell_packages",
    "repo_desktop_staging",
    "deleted_session_residue",
    "archived_sessions",
    "stale_session_records",
    "archived_agents",
    "dead_instance_storage",
    "runtime_manager_results",
    "terminal_work_runs",
    "log_files",
    "quarantine_expired",
)


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(float(timestamp), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _set_mtime(path: Path, timestamp: float) -> None:
    if path.is_symlink():
        return
    if path.is_dir():
        for child in path.iterdir():
            _set_mtime(child, timestamp)
    os.utime(path, (timestamp, timestamp))


def _write_project_identity(root: Path, project_id: str = "cleanup-expansion-project") -> None:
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


def _make_project(root: Path, projects_home: Path, project_id: str = "cleanup-expansion-project"):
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
    monkeypatch.setattr(instances_registry, "instances_registry_path", lambda: state.registry_path)
    monkeypatch.setattr(files_provider, "_managed_desktop_root", lambda: tmp_path / "managed-desktop")
    monkeypatch.setattr(files_provider, "_running_process_paths", lambda: [])
    monkeypatch.setattr(
        frontend_build,
        "_serving_frontend_release_leases",
        lambda _root: {"releases": [], "unknown": False},
    )
    monkeypatch.setattr(desktop_shell, "_PENDING_BUILD_RETIREMENTS", [])
    return state


@pytest.fixture(autouse=True)
def quiet_work_run_events(monkeypatch):
    monkeypatch.setattr(work_run_store, "_record_work_run_event", lambda *args, **kwargs: None)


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


def _scan_category(project, category: str, criteria: dict, *, now: float = NOW) -> dict:
    root, context, errors = engine._build_context(project.root, project.projects_home)
    assert not errors.get(category), errors.get(category)
    provider = engine.CATEGORY_SPECS[category]["provider"]
    module = importlib.import_module(engine._PROVIDER_MODULES[provider])
    return module.scan(root, category, now=now, criteria=criteria, context=context)


def _provider_module(category: str):
    provider = engine.CATEGORY_SPECS[category]["provider"]
    return importlib.import_module(engine._PROVIDER_MODULES[provider])


def _category_entry(overview: dict, category: str) -> dict:
    return next(entry for entry in overview["categories"] if entry["category"] == category)


def _item_text(item: dict) -> str:
    return " ".join(str(item.get(key) or "") for key in ("id", "name", "source"))


def _item_for_token(items: list[dict], token: str) -> dict:
    exact = [
        item
        for item in items
        if str(item.get("name") or "") == token
        or Path(str(item.get("name") or "")).name == token
    ]
    if len(exact) == 1:
        return exact[0]
    matches = [item for item in items if token in _item_text(item)]
    assert len(matches) == 1, f"expected one item for {token!r}, got {len(matches)}"
    return matches[0]


# ---------------------------------------------------------------------------
# Category registry, contracts and action validation
# ---------------------------------------------------------------------------


def test_expansion_category_order_and_specs():
    assert engine.CATEGORY_ORDER == EXPECTED_CATEGORY_ORDER
    assert len(engine.CATEGORY_ORDER) == 15
    expected_specs = {
        "repo_desktop_staging": {
            "provider": "files",
            "cleanupMode": "delete",
            "defaultOlderThanDays": 2,
            "minOlderThanDays": 1,
            "defaultKeepNewest": 0,
            "minKeepNewest": 0,
        },
        "runtime_manager_results": {
            "provider": "runtime",
            "cleanupMode": "delete",
            "defaultOlderThanDays": 30,
            "minOlderThanDays": 7,
            "defaultKeepNewest": 100,
            "minKeepNewest": 10,
        },
        "terminal_work_runs": {
            "provider": "runtime",
            "cleanupMode": "delete",
            "defaultOlderThanDays": 30,
            "minOlderThanDays": 7,
            "defaultKeepNewest": 20,
            "minKeepNewest": 1,
        },
    }
    for category, values in expected_specs.items():
        spec = engine.CATEGORY_SPECS[category]
        assert spec["provider"] == values["provider"]
        assert spec["cleanupMode"] == values["cleanupMode"]
        assert spec["defaultOlderThanDays"] == values["defaultOlderThanDays"]
        assert spec["minOlderThanDays"] == values["minOlderThanDays"]
        assert spec["defaultKeepNewest"] == values["defaultKeepNewest"]
        assert spec["minKeepNewest"] == values["minKeepNewest"]
        assert "quarantineRetentionDays" not in spec
        assert spec["title"] and spec["description"]


def test_cleanup_rule_actions_and_contracts_accept_expansion_categories(tmp_path, monkeypatch):
    for category in (*NEW_CATEGORIES, *SESSION_AGENT_LOG_CATEGORIES):
        rule = cleanup_actions.CleanupRule.model_validate({"category": category})
        assert rule.category == category
        assert rule.older_than_days is None and rule.keep_newest is None and rule.item_ids is None

    plan_model = cleanup_actions.PlatformCleanupPlan.model_validate(
        {"rules": [{"category": category} for category in (*NEW_CATEGORIES, *SESSION_AGENT_LOG_CATEGORIES)]}
    )
    assert [rule.category for rule in plan_model.rules] == [*NEW_CATEGORIES, *SESSION_AGENT_LOG_CATEGORIES]
    execute_model = cleanup_actions.PlatformCleanupExecute.model_validate(
        {"plan_id": "pcp_" + "a" * 32, "fingerprint": "b" * 64}
    )
    assert execute_model.plan_id.startswith("pcp_")

    # The quarantine-only rule exception still rejects age/keep customization.
    with pytest.raises(ValueError):
        cleanup_actions.CleanupRule.model_validate({"category": "quarantine_expired", "keep_newest": 1})
    with pytest.raises(ValueError):
        cleanup_actions.CleanupRule.model_validate({"category": "quarantine_expired", "older_than_days": 1})

    contracts = cleanup_actions.contracts()
    for action_name in (
        "platform_cleanup_overview",
        "platform_cleanup_plan",
        "platform_cleanup_execute",
    ):
        assert "没有后台定时巡检" in contracts[action_name]["description"]

    plan_schema = contracts["platform_cleanup_plan"]["parameters"]
    definitions = plan_schema.get("$defs") or plan_schema.get("definitions") or {}
    category_enum = definitions["CleanupRule"]["properties"]["category"]["enum"]
    assert set(category_enum) == set(engine.CATEGORY_ORDER)
    execute_schema = contracts["platform_cleanup_execute"]["parameters"]
    assert execute_schema["required"] == ["plan_id", "fingerprint"]

    assert _risk("platform_cleanup_plan", {"rules": [{"category": "terminal_work_runs"}]}) == "read"
    assert _risk("platform_cleanup_execute", {"plan_id": "pcp_" + "a" * 32, "fingerprint": "b" * 64}) == "destructive"

    captured = []

    def fake_plan(project_root, rules, *, max_bytes=None):
        captured.append((project_root, rules, max_bytes))
        return {"ok": True, "status": "planned", "planId": "pcp_" + "a" * 32, "fingerprint": "b" * 64}

    monkeypatch.setattr(cleanup_actions, "_resolve_project_root", lambda runtime: (tmp_path, None))
    monkeypatch.setattr(engine, "plan_cleanup", fake_plan)
    result = cleanup_actions.execute(
        "platform_cleanup_plan",
        {"rules": [{"category": category, "older_than_days": 10} for category in NEW_CATEGORIES]},
        {"agentId": "assistant"},
    )
    assert result["ok"] is True and result["action"] == "platform_cleanup_plan"
    assert captured[-1][0] == tmp_path.resolve() or captured[-1][0] == tmp_path
    assert [rule["category"] for rule in captured[-1][1]] == list(NEW_CATEGORIES)
    assert all(rule["older_than_days"] == 10 for rule in captured[-1][1])


# ---------------------------------------------------------------------------
# repo_desktop_staging
# ---------------------------------------------------------------------------


def _make_repo_desktop_dir(project, name: str, *, mtime: float, payload: bytes = b"staged") -> Path:
    directory = project.root / "dist" / name
    directory.mkdir(parents=True, exist_ok=True)
    if name == "desktop-staging":
        nested = directory / "win-unpacked"
        nested.mkdir(parents=True, exist_ok=True)
        (nested / "Vibelution.exe").write_bytes(payload)
    else:
        (directory / "artifact.bin").write_bytes(payload)
    _set_mtime(directory, mtime)
    return directory


def test_repo_desktop_staging_scan_and_execute_delete_only_targets(project):
    staging = _make_repo_desktop_dir(
        project, "desktop-staging", mtime=NOW - 5 * DAY, payload=b"staging-payload"
    )
    build_old = _make_repo_desktop_dir(
        project, ".desktop-shell-build-old", mtime=NOW - 3 * DAY, payload=b"old-build-payload"
    )
    build_recent = _make_repo_desktop_dir(
        project, ".desktop-shell-build-recent", mtime=NOW - HOUR, payload=b"recent-build"
    )
    keep_file = project.root / "dist" / "keep.txt"
    keep_file.write_bytes(b"keep-me")
    live_package = project.root / "dist" / "desktop" / "win-unpacked" / "Vibelution.exe"
    live_package.parent.mkdir(parents=True, exist_ok=True)
    live_package.write_bytes(b"live-package")
    _set_mtime(keep_file, NOW - 40 * DAY)
    _set_mtime(live_package, NOW - 40 * DAY)

    raw = _scan_category(
        project,
        "repo_desktop_staging",
        {"older_than_days": 2, "keep_newest": 0, "item_ids": None},
    )
    assert raw["ok"] is True
    staging_item = _item_for_token(raw["items"], "desktop-staging")
    old_item = _item_for_token(raw["items"], ".desktop-shell-build-old")
    recent_item = _item_for_token(raw["items"], ".desktop-shell-build-recent")
    assert staging_item["protected"] is False and staging_item["eligible"] is True
    assert staging_item["reason"] == "eligible"
    assert old_item["protected"] is False and old_item["eligible"] is True
    assert recent_item["eligible"] is False and recent_item["reason"] == "too_recent"

    overview = engine.overview(project.root, now=NOW, projects_home=project.projects_home)
    category = _category_entry(overview, "repo_desktop_staging")
    assert category["available"] is True
    assert category["cleanupMode"] == "delete"
    assert category["eligibleCount"] == 2
    assert category["totalCount"] == 3
    assert category["eligibleBytes"] > 0
    assert category["protectedBytes"] == 0

    plan = engine.plan_cleanup(
        project.root,
        [{"category": "repo_desktop_staging"}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    assert plan["itemCount"] == 2
    sample_names = {str(sample.get("name") or "") for sample in plan["samples"]}
    assert sample_names == {"desktop-staging", ".desktop-shell-build-old"}
    summary = plan["rules"][0]
    assert summary["category"] == "repo_desktop_staging"
    assert summary["olderThanDays"] == 2
    assert summary["keepNewest"] == 0
    assert summary["selectedCount"] == 2
    _assert_no_abs_path(plan, project.tmp, project.root, project.projects_home, project.paths.data)

    executed = engine.execute_cleanup(
        project.root,
        plan["planId"],
        plan["fingerprint"],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert executed["ok"] is True and executed["status"] == "applied"
    assert executed["deletedCount"] == 2
    assert executed["skippedCount"] == 0
    assert executed["failedCount"] == 0
    assert executed["releasedBytes"] == plan["totalBytes"] > 0
    assert not staging.exists()
    assert not build_old.exists()
    assert build_recent.exists()
    assert keep_file.read_bytes() == b"keep-me"
    assert live_package.read_bytes() == b"live-package"
    _assert_no_abs_path(executed, project.tmp, project.root, project.projects_home, project.paths.data)

    ledger_path = project.paths.data / ".cleanup" / "ledger.jsonl"
    ledger = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(ledger) == 1
    assert ledger[0]["categories"] == ["repo_desktop_staging"]
    assert ledger[0]["deletedCount"] == 2
    assert ledger[0]["releasedBytes"] == plan["totalBytes"]
    _assert_no_abs_path(ledger, project.tmp, project.root, project.projects_home, project.paths.data)

    after = engine.overview(project.root, now=NOW, projects_home=project.projects_home)
    assert _category_entry(after, "repo_desktop_staging")["eligibleCount"] == 0
    _assert_no_abs_path(after, project.tmp, project.root, project.projects_home, project.paths.data)


def test_repo_desktop_staging_keep_newest_and_too_recent_are_not_selected(project):
    keep = _make_repo_desktop_dir(project, ".desktop-shell-build-keep", mtime=NOW - 3 * DAY)
    middle = _make_repo_desktop_dir(project, ".desktop-shell-build-middle", mtime=NOW - 4 * DAY)
    oldest = _make_repo_desktop_dir(project, ".desktop-shell-build-oldest", mtime=NOW - 5 * DAY)

    criteria = {"older_than_days": 2, "keep_newest": 1, "item_ids": None}
    raw = _scan_category(project, "repo_desktop_staging", criteria)
    assert raw["ok"] is True
    keep_item = _item_for_token(raw["items"], ".desktop-shell-build-keep")
    assert keep_item["protected"] is False
    assert keep_item["eligible"] is False
    assert keep_item["reason"] == "keep_newest"
    for token in (".desktop-shell-build-middle", ".desktop-shell-build-oldest"):
        assert _item_for_token(raw["items"], token)["eligible"] is True

    keep_plan = engine.plan_cleanup(
        project.root,
        [{"category": "repo_desktop_staging", "older_than_days": 2, "keep_newest": 1}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert keep_plan["ok"] is True and keep_plan["status"] == "planned"
    keep_names = {str(sample.get("name") or "") for sample in keep_plan["samples"]}
    assert keep_names == {".desktop-shell-build-middle", ".desktop-shell-build-oldest"}

    recent = _make_repo_desktop_dir(project, ".desktop-shell-build-recent", mtime=NOW - HOUR)
    recent_raw = _scan_category(
        project,
        "repo_desktop_staging",
        {"older_than_days": 2, "keep_newest": 0, "item_ids": None},
    )
    assert recent_raw["ok"] is True
    recent_item = _item_for_token(recent_raw["items"], ".desktop-shell-build-recent")
    assert recent_item["protected"] is False
    assert recent_item["eligible"] is False
    assert recent_item["reason"] == "too_recent"
    for token in (".desktop-shell-build-keep", ".desktop-shell-build-middle", ".desktop-shell-build-oldest"):
        assert _item_for_token(recent_raw["items"], token)["eligible"] is True

    recent_plan = engine.plan_cleanup(
        project.root,
        [{"category": "repo_desktop_staging", "older_than_days": 2, "keep_newest": 0}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert recent_plan["ok"] is True and recent_plan["status"] == "planned"
    recent_names = {str(sample.get("name") or "") for sample in recent_plan["samples"]}
    assert recent_names == {
        ".desktop-shell-build-keep",
        ".desktop-shell-build-middle",
        ".desktop-shell-build-oldest",
    }
    assert keep.exists() and middle.exists() and oldest.exists() and recent.exists()


@pytest.mark.parametrize(
    "lock_relative",
    [
        ".runtime/launcher/desktop-shell-refresh.lock",
        ".runtime/launcher/desktop-shell-prebuild.lock",
    ],
)
def test_repo_desktop_staging_active_shell_lock_protects_all(project, monkeypatch, lock_relative):
    staging = _make_repo_desktop_dir(project, "desktop-staging", mtime=NOW - 5 * DAY)
    build = _make_repo_desktop_dir(project, ".desktop-shell-build-old", mtime=NOW - 3 * DAY)
    lock_path = project.root / lock_relative
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(json.dumps({"pid": 4242}), encoding="utf-8")
    monkeypatch.setattr(desktop_shell, "_refresh_lock_is_stale", lambda *_args, **_kwargs: False)

    raw = _scan_category(
        project,
        "repo_desktop_staging",
        {"older_than_days": 2, "keep_newest": 0, "item_ids": None},
    )
    assert raw["ok"] is True
    assert raw["items"]
    assert all(item["protected"] is True and item["eligible"] is False for item in raw["items"])
    plan = engine.plan_cleanup(
        project.root,
        [{"category": "repo_desktop_staging"}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "empty"

    # A stale lock no longer blocks cleanup.
    monkeypatch.setattr(desktop_shell, "_refresh_lock_is_stale", lambda *_args, **_kwargs: True)
    stale = _scan_category(
        project,
        "repo_desktop_staging",
        {"older_than_days": 2, "keep_newest": 0, "item_ids": None},
    )
    assert stale["ok"] is True
    assert _item_for_token(stale["items"], "desktop-staging")["eligible"] is True
    assert _item_for_token(stale["items"], ".desktop-shell-build-old")["eligible"] is True
    assert staging.exists() and build.exists()


def test_repo_desktop_staging_lock_probe_error_protects_all(project, monkeypatch):
    _make_repo_desktop_dir(project, "desktop-staging", mtime=NOW - 5 * DAY)
    lock_path = project.root / ".runtime/launcher/desktop-shell-refresh.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text("locked", encoding="utf-8")

    def broken_probe(*_args, **_kwargs):
        raise RuntimeError("lock probe failed")

    monkeypatch.setattr(desktop_shell, "_refresh_lock_is_stale", broken_probe)
    raw = _scan_category(
        project,
        "repo_desktop_staging",
        {"older_than_days": 2, "keep_newest": 0, "item_ids": None},
    )
    assert raw["ok"] is True
    assert raw["items"]
    assert all(item["protected"] is True and item["eligible"] is False for item in raw["items"])
    plan = engine.plan_cleanup(
        project.root,
        [{"category": "repo_desktop_staging"}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "empty"


def test_repo_desktop_staging_process_and_unknown_process_gates(project, monkeypatch):
    staging = _make_repo_desktop_dir(project, "desktop-staging", mtime=NOW - 5 * DAY)
    build = _make_repo_desktop_dir(project, ".desktop-shell-build-old", mtime=NOW - 3 * DAY)
    process_paths = [
        str(staging / "win-unpacked" / "Vibelution.exe"),
        str(build / "artifact.bin"),
    ]
    monkeypatch.setattr(files_provider, "_running_process_paths", lambda: process_paths)
    raw = _scan_category(
        project,
        "repo_desktop_staging",
        {"older_than_days": 2, "keep_newest": 0, "item_ids": None},
    )
    assert raw["ok"] is True
    assert all(item["protected"] is True and item["eligible"] is False for item in raw["items"])
    referenced_plan = engine.plan_cleanup(
        project.root,
        [{"category": "repo_desktop_staging"}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert referenced_plan["ok"] is True and referenced_plan["status"] == "empty"

    monkeypatch.setattr(files_provider, "_running_process_paths", lambda: None)
    unknown = _scan_category(
        project,
        "repo_desktop_staging",
        {"older_than_days": 2, "keep_newest": 0, "item_ids": None},
    )
    assert unknown["ok"] is True
    assert all(item["protected"] is True and item["eligible"] is False for item in unknown["items"])
    unknown_plan = engine.plan_cleanup(
        project.root,
        [{"category": "repo_desktop_staging"}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert unknown_plan["ok"] is True and unknown_plan["status"] == "empty"
    assert staging.exists() and build.exists()


def test_repo_desktop_staging_pending_build_retirement_is_protected(project, monkeypatch):
    build = _make_repo_desktop_dir(project, ".desktop-shell-build-pending", mtime=NOW - 5 * DAY)
    pending = SimpleNamespace(
        project_root=project.root.resolve(),
        cleanup_paths=(build.resolve(),),
        lock_relative=desktop_shell.PREBUILD_LOCK_RELATIVE,
        lock_snapshot=None,
        owner=None,
    )
    monkeypatch.setattr(desktop_shell, "_PENDING_BUILD_RETIREMENTS", [pending])
    raw = _scan_category(
        project,
        "repo_desktop_staging",
        {"older_than_days": 2, "keep_newest": 0, "item_ids": None},
    )
    assert raw["ok"] is True
    item = _item_for_token(raw["items"], ".desktop-shell-build-pending")
    assert item["protected"] is True and item["eligible"] is False
    plan = engine.plan_cleanup(
        project.root,
        [{"category": "repo_desktop_staging"}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "empty"
    assert build.exists()


def _patch_reparse_point(monkeypatch, target: Path, *modules):
    original = utils.is_reparse_point
    target_norm = os.path.normcase(os.path.abspath(str(target)))

    def fake(path):
        try:
            normalized = os.path.normcase(os.path.abspath(os.fspath(path)))
        except Exception:
            normalized = ""
        if normalized == target_norm:
            return True
        return original(path)

    monkeypatch.setattr(utils, "is_reparse_point", fake)
    for module in modules:
        if hasattr(module, "is_reparse_point"):
            monkeypatch.setattr(module, "is_reparse_point", fake)


def test_repo_desktop_staging_dist_reparse_root_fails_closed(project, monkeypatch):
    staging = _make_repo_desktop_dir(project, "desktop-staging", mtime=NOW - 5 * DAY)
    _patch_reparse_point(monkeypatch, project.root / "dist", _provider_module("repo_desktop_staging"))

    raw = _scan_category(
        project,
        "repo_desktop_staging",
        {"older_than_days": 2, "keep_newest": 0, "item_ids": None},
    )
    assert raw["ok"] is False
    assert raw["error"]
    overview = engine.overview(project.root, now=NOW, projects_home=project.projects_home)
    category = _category_entry(overview, "repo_desktop_staging")
    assert category["available"] is False
    assert category["error"]
    assert category["eligibleCount"] == 0
    blocked = engine.plan_cleanup(
        project.root,
        [{"category": "repo_desktop_staging"}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert blocked["ok"] is False and blocked["status"] == "blocked"
    assert blocked["error"] == "category_unavailable"
    assert staging.exists()


def test_repo_desktop_staging_reparse_target_is_not_eligible(project, monkeypatch):
    staging = _make_repo_desktop_dir(project, "desktop-staging", mtime=NOW - 5 * DAY)
    _patch_reparse_point(monkeypatch, staging, _provider_module("repo_desktop_staging"))

    raw = _scan_category(
        project,
        "repo_desktop_staging",
        {"older_than_days": 2, "keep_newest": 0, "item_ids": None},
    )
    if raw["ok"]:
        matches = [item for item in raw["items"] if "desktop-staging" in _item_text(item)]
        assert all(item["protected"] is True and item["eligible"] is False for item in matches)
        assert not any(item["eligible"] for item in raw["items"])
    else:
        assert raw["error"]
    overview = engine.overview(project.root, now=NOW, projects_home=project.projects_home)
    category = _category_entry(overview, "repo_desktop_staging")
    assert category["eligibleCount"] == 0
    plan = engine.plan_cleanup(
        project.root,
        [{"category": "repo_desktop_staging"}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert (plan["ok"] is True and plan["status"] == "empty") or (
        plan["ok"] is False
        and plan["status"] == "blocked"
        and plan["error"] == "category_unavailable"
    )
    assert staging.exists()


# ---------------------------------------------------------------------------
# runtime_manager_results
# ---------------------------------------------------------------------------


def _runtime_root(project) -> Path:
    return project.paths.runtime / "runtime-manager"


def _results_root(project) -> Path:
    return _runtime_root(project) / "results"


def _write_result_file(
    directory: Path,
    filename: str,
    *,
    mtime: float,
    command_id: str | None = None,
    payload: dict | None = None,
    raw: str | None = None,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    if raw is not None:
        path.write_text(raw, encoding="utf-8")
    else:
        content = {
            "commandId": path.stem if command_id is None else command_id,
            "accepted": True,
            "completed": True,
            "ok": True,
            "message": "done",
        }
        if payload:
            content.update(payload)
        path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    _set_mtime(path, mtime)
    return path


def test_runtime_manager_results_defaults_keep_newest_and_execute(project):
    results = _results_root(project)
    files = {}
    for index in range(102):
        name = f"cmd_result_{index:03d}"
        message = "中文结果内容" if index in (100, 101) else f"english result {index}"
        files[index] = _write_result_file(
            results,
            f"{name}.json",
            mtime=NOW - (31 + index) * DAY,
            payload={"message": message},
        )

    overview = engine.overview(project.root, now=NOW, projects_home=project.projects_home)
    category = _category_entry(overview, "runtime_manager_results")
    assert category["available"] is True
    assert category["cleanupMode"] == "delete"
    assert category["totalCount"] == 102
    assert category["eligibleCount"] == 2
    assert category["eligibleBytes"] == files[100].stat().st_size + files[101].stat().st_size

    plan = engine.plan_cleanup(
        project.root,
        [{"category": "runtime_manager_results"}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    assert plan["itemCount"] == 2
    assert plan["totalBytes"] == files[100].stat().st_size + files[101].stat().st_size
    summary = plan["rules"][0]
    assert summary["olderThanDays"] == 30
    assert summary["keepNewest"] == 100
    assert summary["matchedCount"] == 2 and summary["selectedCount"] == 2
    samples = json.dumps(plan["samples"], ensure_ascii=False)
    assert "cmd_result_100" in samples
    assert "cmd_result_101" in samples
    assert "cmd_result_000" not in samples
    _assert_no_abs_path(plan, project.tmp, project.root, project.projects_home, project.paths.data)

    executed = engine.execute_cleanup(
        project.root,
        plan["planId"],
        plan["fingerprint"],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert executed["ok"] is True and executed["status"] == "applied"
    assert executed["deletedCount"] == 2
    assert executed["skippedCount"] == 0
    assert executed["failedCount"] == 0
    assert executed["releasedBytes"] == plan["totalBytes"]
    assert not files[100].exists()
    assert not files[101].exists()
    assert files[0].exists() and files[99].exists()
    assert len(list(results.glob("*.json"))) == 100
    _assert_no_abs_path(executed, project.tmp, project.root, project.projects_home, project.paths.data)

    ledger_path = project.paths.data / ".cleanup" / "ledger.jsonl"
    ledger = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert ledger[0]["categories"] == ["runtime_manager_results"]
    assert ledger[0]["deletedCount"] == 2
    assert ledger[0]["releasedBytes"] == plan["totalBytes"]
    _assert_no_abs_path(ledger, project.tmp, project.root, project.projects_home, project.paths.data)


def test_runtime_manager_results_keep_newest_minimum_and_mtime_boundary(project):
    results = _results_root(project)
    files = {}
    for index in range(12):
        files[index] = _write_result_file(
            results, f"cmd_keep_{index:02d}.json", mtime=NOW - (31 + index) * DAY
        )
    plan = engine.plan_cleanup(
        project.root,
        [{"category": "runtime_manager_results", "older_than_days": 30, "keep_newest": 3}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    assert plan["rules"][0]["keepNewest"] == 10  # minKeepNewest clamps keep_newest=3
    assert plan["itemCount"] == 2
    samples = json.dumps(plan["samples"], ensure_ascii=False)
    assert "cmd_keep_10" in samples and "cmd_keep_11" in samples
    for index in range(10):
        assert f"cmd_keep_{index:02d}" not in samples

    boundary = _write_result_file(
        results, "cmd_boundary.json", mtime=NOW - 30 * DAY
    )
    recent = _write_result_file(
        results, "cmd_recent.json", mtime=NOW - 30 * DAY + 1.0
    )
    raw = _scan_category(
        project,
        "runtime_manager_results",
        {"older_than_days": 30, "keep_newest": 0, "item_ids": None},
    )
    assert raw["ok"] is True
    boundary_item = _item_for_token(raw["items"], "cmd_boundary")
    recent_item = _item_for_token(raw["items"], "cmd_recent")
    assert boundary_item["eligible"] is True
    assert boundary_item["reason"] == "eligible"
    assert recent_item["eligible"] is False
    assert recent_item["reason"] == "too_recent"
    assert boundary.stat().st_size > 0 and recent.stat().st_size > 0


def test_runtime_manager_results_pending_references_and_bad_files_are_protected(project):
    runtime_root = _runtime_root(project)
    results = runtime_root / "results"
    inbox = runtime_root / "inbox"
    processing = runtime_root / "processing"
    valid_paths = {}
    for index in range(12):
        valid_paths[index] = _write_result_file(
            results, f"cmd_valid_{index:02d}.json", mtime=NOW - (31 + index) * DAY
        )

    protected_paths = {}
    # Inbox filename reference.
    _write_result_file(results, "cmd_inbox_filename.json", mtime=NOW - 60 * DAY)
    _write_result_file(inbox, "cmd_inbox_filename.json", mtime=NOW - DAY)
    protected_paths["cmd_inbox_filename"] = results / "cmd_inbox_filename.json"
    # Inbox payload commandId reference under a different filename.
    _write_result_file(results, "cmd_inbox_payload.json", mtime=NOW - 61 * DAY)
    _write_result_file(inbox, "inbox_alias.json", mtime=NOW - DAY, command_id="cmd_inbox_payload")
    protected_paths["cmd_inbox_payload"] = results / "cmd_inbox_payload.json"
    # Processing filename reference.
    _write_result_file(results, "cmd_processing_filename.json", mtime=NOW - 62 * DAY)
    _write_result_file(processing, "cmd_processing_filename.json", mtime=NOW - DAY)
    protected_paths["cmd_processing_filename"] = results / "cmd_processing_filename.json"
    # Processing payload commandId reference under a different filename.
    _write_result_file(results, "cmd_processing_payload.json", mtime=NOW - 63 * DAY)
    _write_result_file(processing, "processing_alias.json", mtime=NOW - DAY, command_id="cmd_processing_payload")
    protected_paths["cmd_processing_payload"] = results / "cmd_processing_payload.json"
    # Unparseable JSON and commandId/filename mismatch.
    protected_paths["broken_result"] = _write_result_file(
        results,
        "broken_result.json",
        mtime=NOW - 64 * DAY,
        raw='{"commandId": "broken_result", "message": "中文未闭合',
    )
    protected_paths["mismatch_id"] = _write_result_file(
        results,
        "mismatch_id.json",
        mtime=NOW - 65 * DAY,
        command_id="different_command",
        payload={"message": "中文与英文 mixed receipt"},
    )
    protected_paths["cmd_missing_id"] = _write_result_file(
        results, "cmd_missing_id.json", mtime=NOW - 66 * DAY, payload={"commandId": ""}
    )

    raw = _scan_category(
        project,
        "runtime_manager_results",
        {"older_than_days": 30, "keep_newest": 0, "item_ids": None},
    )
    assert raw["ok"] is True
    for token in protected_paths:
        item = _item_for_token(raw["items"], token)
        assert item["protected"] is True, token
        assert item["eligible"] is False, token

    plan = engine.plan_cleanup(
        project.root,
        [{"category": "runtime_manager_results", "older_than_days": 30, "keep_newest": 10}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    sample_text = json.dumps(plan["samples"], ensure_ascii=False)
    for token in protected_paths:
        assert token not in sample_text, token
    assert any(f"cmd_valid_{index:02d}" in sample_text for index in range(12))

    executed = engine.execute_cleanup(
        project.root,
        plan["planId"],
        plan["fingerprint"],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert executed["ok"] is True
    assert executed["deletedCount"] >= 1
    for path in protected_paths.values():
        assert path.exists(), path
    for index in range(10):
        assert valid_paths[index].exists()
    assert (inbox / "cmd_inbox_filename.json").exists()
    assert (inbox / "inbox_alias.json").exists()
    assert (processing / "cmd_processing_filename.json").exists()
    assert (processing / "processing_alias.json").exists()


def test_runtime_manager_results_missing_directory_is_empty(project):
    results = _results_root(project)
    assert not results.exists()
    overview = engine.overview(project.root, now=NOW, projects_home=project.projects_home)
    category = _category_entry(overview, "runtime_manager_results")
    assert category["available"] is True
    assert category["error"] == ""
    assert category["totalCount"] == 0
    assert category["eligibleCount"] == 0
    plan = engine.plan_cleanup(
        project.root,
        [{"category": "runtime_manager_results"}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "empty"
    assert "planId" not in plan
    assert not results.exists()


def test_runtime_manager_results_unreadable_and_linked_directory_fail_closed(project, monkeypatch):
    runtime_root = _runtime_root(project)
    results = runtime_root / "results"
    runtime_root.mkdir(parents=True, exist_ok=True)
    results.write_text("not a directory", encoding="utf-8")

    raw = _scan_category(
        project,
        "runtime_manager_results",
        {"older_than_days": 30, "keep_newest": 0, "item_ids": None},
    )
    assert raw["ok"] is False and raw["error"]
    overview = engine.overview(project.root, now=NOW, projects_home=project.projects_home)
    category = _category_entry(overview, "runtime_manager_results")
    assert category["available"] is False and category["error"]
    assert category["eligibleCount"] == 0
    blocked = engine.plan_cleanup(
        project.root,
        [{"category": "runtime_manager_results"}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert blocked["ok"] is False and blocked["status"] == "blocked"
    assert blocked["error"] == "category_unavailable"

    results.unlink()
    results.mkdir()
    old = _write_result_file(results, "cmd_old.json", mtime=NOW - 40 * DAY)
    _patch_reparse_point(monkeypatch, results, _provider_module("runtime_manager_results"))
    linked = _scan_category(
        project,
        "runtime_manager_results",
        {"older_than_days": 30, "keep_newest": 0, "item_ids": None},
    )
    assert linked["ok"] is False and linked["error"]
    blocked_link = engine.plan_cleanup(
        project.root,
        [{"category": "runtime_manager_results"}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert blocked_link["ok"] is False and blocked_link["error"] == "category_unavailable"
    assert old.exists()


def test_runtime_manager_results_item_ids_filter(project):
    results = _results_root(project)
    files = {}
    for index in range(12):
        files[index] = _write_result_file(
            results, f"cmd_item_{index:02d}.json", mtime=NOW - (31 + index) * DAY
        )
    raw = _scan_category(
        project,
        "runtime_manager_results",
        {"older_than_days": 30, "keep_newest": 10, "item_ids": None},
    )
    assert raw["ok"] is True
    target_item = _item_for_token(raw["items"], "cmd_item_11")
    assert target_item["eligible"] is True
    target_id = target_item["id"]
    plan = engine.plan_cleanup(
        project.root,
        [
            {
                "category": "runtime_manager_results",
                "older_than_days": 30,
                "keep_newest": 10,
                "item_ids": [target_id],
            }
        ],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    assert plan["itemCount"] == 1
    samples = json.dumps(plan["samples"], ensure_ascii=False)
    assert "cmd_item_11" in samples
    assert "cmd_item_10" not in samples
    executed = engine.execute_cleanup(
        project.root,
        plan["planId"],
        plan["fingerprint"],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert executed["ok"] is True and executed["deletedCount"] == 1
    assert not files[11].exists()
    assert files[10].exists()


# ---------------------------------------------------------------------------
# terminal_work_runs
# ---------------------------------------------------------------------------


def _work_runs_root(project) -> Path:
    return _runtime_root(project) / "work_runs"


def _snapshot_payload(run_id: str, kind: str, *, mtime: float, **overrides) -> dict:
    payload = {
        "runId": run_id,
        "runKind": kind,
        "status": "completed",
        "currentPhase": "completed",
        "updatedAt": _iso(mtime),
        "finishedAt": _iso(mtime),
    }
    payload.update(overrides)
    return payload


def _write_snapshot(
    root: Path,
    kind: str,
    run_id: str,
    *,
    mtime: float,
    payload: dict | None = None,
    raw: str | None = None,
) -> Path:
    runs_dir = root / kind / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    path = runs_dir / f"{run_id}.json"
    if raw is not None:
        path.write_text(raw, encoding="utf-8")
    else:
        content = payload if payload is not None else _snapshot_payload(run_id, kind, mtime=mtime)
        path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    _set_mtime(path, mtime)
    return path


def _write_index(
    root: Path,
    kind: str,
    *,
    active_ids=(),
    latest: str = "",
    recent=(),
    updated_at: str = "2020-01-01T00:00:00+00:00",
) -> Path:
    path = root / kind / "index.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    active = [str(item) for item in active_ids]
    payload = {
        "version": 1,
        "updatedAt": updated_at,
        "activeRunId": active[-1] if active else "",
        "activeRunIds": active,
        "latestRunId": latest,
        "recentRunIds": [str(item) for item in recent],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_terminal_work_runs_scan_protects_index_live_malformed_and_fresh(project):
    root = _work_runs_root(project)
    kind = "chat_turn"
    _write_index(
        root,
        kind,
        active_ids=["run-active"],
        latest="run-latest",
        recent=["run-recent-index"],
    )
    _write_snapshot(root, kind, "run-old", mtime=NOW - 40 * DAY)
    _write_snapshot(root, kind, "run-active", mtime=NOW - 41 * DAY)
    _write_snapshot(root, kind, "run-latest", mtime=NOW - 42 * DAY)
    _write_snapshot(root, kind, "run-recent-index", mtime=NOW - 43 * DAY)
    _write_snapshot(
        root,
        kind,
        "run-running",
        mtime=NOW - 44 * DAY,
        payload=_snapshot_payload(
            "run-running", kind, mtime=NOW - 44 * DAY, status="running", finishedAt=""
        ),
    )
    _write_snapshot(
        root,
        kind,
        "run-missing-id",
        mtime=NOW - 45 * DAY,
        payload={
            "runKind": kind,
            "status": "completed",
            "updatedAt": _iso(NOW - 45 * DAY),
            "finishedAt": _iso(NOW - 45 * DAY),
        },
    )
    _write_snapshot(
        root,
        kind,
        "run-mismatch",
        mtime=NOW - 46 * DAY,
        payload=_snapshot_payload("other-run-id", kind, mtime=NOW - 46 * DAY),
    )
    _write_snapshot(root, kind, "run-fresh", mtime=NOW - 2 * HOUR)
    fresh_payload_file = _write_snapshot(
        root,
        kind,
        "run-payload-fresh",
        mtime=NOW - 50 * DAY,
        payload=_snapshot_payload("run-payload-fresh", kind, mtime=NOW - 2 * HOUR),
    )

    raw = _scan_category(
        project,
        "terminal_work_runs",
        {"older_than_days": 7, "keep_newest": 0, "item_ids": None},
    )
    assert raw["ok"] is True
    old_item = _item_for_token(raw["items"], "run-old")
    assert old_item["protected"] is False and old_item["eligible"] is True
    assert old_item["reason"] == "eligible"
    for token in (
        "run-active",
        "run-latest",
        "run-recent-index",
        "run-running",
        "run-missing-id",
        "run-mismatch",
    ):
        item = _item_for_token(raw["items"], token)
        assert item["protected"] is True, token
        assert item["eligible"] is False, token
    fresh_item = _item_for_token(raw["items"], "run-fresh")
    assert fresh_item["eligible"] is False
    fresh_payload_item = _item_for_token(raw["items"], "run-payload-fresh")
    assert fresh_payload_item["eligible"] is False
    assert fresh_payload_file.exists()


def test_terminal_work_runs_lifecycle_blocker_protects_settled_snapshot(project, monkeypatch):
    root = _work_runs_root(project)
    kind = "chat_turn"
    _write_index(root, kind)
    target = _write_snapshot(root, kind, "run-would-settle", mtime=NOW - 40 * DAY)
    criteria = {"older_than_days": 7, "keep_newest": 0, "item_ids": None}
    normal = _scan_category(project, "terminal_work_runs", criteria)
    assert normal["ok"] is True
    normal_item = _item_for_token(normal["items"], "run-would-settle")
    assert normal_item["eligible"] is True

    provider = _provider_module("terminal_work_runs")

    def blocks(_payload):
        return True

    monkeypatch.setattr(work_run_store, "active_work_payload_blocks_lifecycle", blocks)
    if hasattr(provider, "active_work_payload_blocks_lifecycle"):
        monkeypatch.setattr(provider, "active_work_payload_blocks_lifecycle", blocks)
    if hasattr(provider, "snapshot_is_settled"):
        monkeypatch.setattr(provider, "snapshot_is_settled", lambda _payload: False)

    blocked = _scan_category(project, "terminal_work_runs", criteria)
    assert blocked["ok"] is True
    blocked_item = _item_for_token(blocked["items"], "run-would-settle")
    assert blocked_item["protected"] is True and blocked_item["eligible"] is False
    assert target.exists()


@pytest.mark.parametrize("index_mode", ["missing", "corrupt"])
def test_terminal_work_runs_invalid_index_protects_whole_kind(project, index_mode):
    root = _work_runs_root(project)
    kind = "chat_turn"
    _write_snapshot(root, kind, "run-one", mtime=NOW - 40 * DAY)
    _write_snapshot(root, kind, "run-two", mtime=NOW - 41 * DAY)
    if index_mode == "corrupt":
        index_path = root / kind / "index.json"
        index_path.write_text("{broken", encoding="utf-8")

    other = "chat_room_round"
    _write_index(root, other)
    _write_snapshot(root, other, "round-new", mtime=NOW - 31 * DAY)
    _write_snapshot(root, other, "round-old", mtime=NOW - 45 * DAY)

    raw = _scan_category(
        project,
        "terminal_work_runs",
        {"older_than_days": 7, "keep_newest": 0, "item_ids": None},
    )
    assert raw["ok"] is True
    for token in ("run-one", "run-two"):
        item = _item_for_token(raw["items"], token)
        assert item["protected"] is True, token
        assert item["eligible"] is False, token
    assert _item_for_token(raw["items"], "round-new")["eligible"] is True
    assert _item_for_token(raw["items"], "round-old")["eligible"] is True

    plan = engine.plan_cleanup(
        project.root,
        [{"category": "terminal_work_runs", "older_than_days": 7, "keep_newest": 1}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    samples = json.dumps(plan["samples"], ensure_ascii=False)
    assert "round-old" in samples
    assert "round-new" not in samples
    assert "run-one" not in samples and "run-two" not in samples


def test_terminal_work_runs_keep_newest_is_per_kind(project):
    root = _work_runs_root(project)
    kinds = ("chat_turn", "chat_room_round")
    names = {}
    for kind in kinds:
        _write_index(root, kind)
        names[kind] = []
        for index, age_days in enumerate((31, 32, 33, 34)):
            run_id = f"{kind}_run_{index}"
            _write_snapshot(root, kind, run_id, mtime=NOW - age_days * DAY)
            names[kind].append(run_id)

    raw = _scan_category(
        project,
        "terminal_work_runs",
        {"older_than_days": 30, "keep_newest": 1, "item_ids": None},
    )
    assert raw["ok"] is True
    for kind in kinds:
        newest = _item_for_token(raw["items"], names[kind][0])
        assert newest["protected"] is False
        assert newest["eligible"] is False
        assert newest["reason"] == "keep_newest"
        for run_id in names[kind][1:]:
            assert _item_for_token(raw["items"], run_id)["eligible"] is True

    plan = engine.plan_cleanup(
        project.root,
        [{"category": "terminal_work_runs", "older_than_days": 30, "keep_newest": 1}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    assert plan["itemCount"] == 6
    samples = json.dumps(plan["samples"], ensure_ascii=False)
    for kind in kinds:
        assert names[kind][0] not in samples
        for run_id in names[kind][1:]:
            assert run_id in samples


def test_terminal_work_runs_execute_deletes_via_store_and_syncs_index(project, monkeypatch):
    root = _work_runs_root(project)
    kind = "chat_turn"
    index_path = _write_index(
        root,
        kind,
        active_ids=["run-active"],
        latest="run-latest",
        recent=["run-latest"],
        updated_at="2020-01-01T00:00:00+00:00",
    )
    paths = {
        "run-keep-new": _write_snapshot(root, kind, "run-keep-new", mtime=NOW - 31 * DAY),
        "run-old-a": _write_snapshot(root, kind, "run-old-a", mtime=NOW - 40 * DAY),
        "run-old-b": _write_snapshot(root, kind, "run-old-b", mtime=NOW - 41 * DAY),
        "run-active": _write_snapshot(root, kind, "run-active", mtime=NOW - 42 * DAY),
        "run-latest": _write_snapshot(root, kind, "run-latest", mtime=NOW - 43 * DAY),
    }
    before_index = json.loads(index_path.read_text(encoding="utf-8"))
    calls = []
    original_delete = work_run_store.WorkRunStore.delete_snapshot

    def recording_delete(self, run_kind, run_id, *, expected_snapshot=None):
        calls.append((self.root, run_kind, run_id, expected_snapshot is not None))
        return original_delete(self, run_kind, run_id, expected_snapshot=expected_snapshot)

    monkeypatch.setattr(work_run_store.WorkRunStore, "delete_snapshot", recording_delete)
    plan = engine.plan_cleanup(
        project.root,
        [{"category": "terminal_work_runs", "older_than_days": 30, "keep_newest": 1}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned"
    assert plan["itemCount"] == 2
    samples = json.dumps(plan["samples"], ensure_ascii=False)
    assert "run-old-a" in samples and "run-old-b" in samples
    assert "run-keep-new" not in samples
    assert "run-active" not in samples and "run-latest" not in samples

    executed = engine.execute_cleanup(
        project.root,
        plan["planId"],
        plan["fingerprint"],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert executed["ok"] is True and executed["status"] == "applied"
    assert executed["deletedCount"] == 2
    assert executed["skippedCount"] == 0
    assert executed["failedCount"] == 0
    assert executed["releasedBytes"] == plan["totalBytes"] > 0
    assert {call[2] for call in calls} == {"run-old-a", "run-old-b"}
    for call_root, call_kind, _run_id, had_expected in calls:
        assert os.path.normcase(os.path.abspath(str(call_root))) == os.path.normcase(
            os.path.abspath(str(root))
        )
        assert call_kind == kind
        assert had_expected is True
    assert not paths["run-old-a"].exists()
    assert not paths["run-old-b"].exists()
    for run_id in ("run-keep-new", "run-active", "run-latest"):
        assert paths[run_id].exists(), run_id

    updated = json.loads(index_path.read_text(encoding="utf-8"))
    assert updated["activeRunIds"] == ["run-active"]
    assert updated["activeRunId"] == "run-active"
    assert updated["latestRunId"] == "run-latest"
    assert "run-old-a" not in updated["activeRunIds"]
    assert "run-old-b" not in updated["activeRunIds"]
    assert updated["updatedAt"] != before_index["updatedAt"]
    assert not (project.paths.logs / "runtime_scenes").exists()


def test_terminal_work_runs_execute_expected_snapshot_change_is_skipped(project, monkeypatch):
    root = _work_runs_root(project)
    kind = "chat_turn"
    _write_index(root, kind)
    _write_snapshot(root, kind, "run-keep", mtime=NOW - 31 * DAY)
    target = _write_snapshot(root, kind, "run-target", mtime=NOW - 40 * DAY)
    plan = engine.plan_cleanup(
        project.root,
        [{"category": "terminal_work_runs", "older_than_days": 30, "keep_newest": 1}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned" and plan["itemCount"] == 1
    original_delete = work_run_store.WorkRunStore.delete_snapshot

    def racing_delete(self, run_kind, run_id, *, expected_snapshot=None):
        if run_id == "run-target":
            path = self.runs_dir(run_kind) / f"{run_id}.json"
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["summary"] = "changed before delete"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            _set_mtime(path, NOW - 40 * DAY)
        return original_delete(self, run_kind, run_id, expected_snapshot=expected_snapshot)

    monkeypatch.setattr(work_run_store.WorkRunStore, "delete_snapshot", racing_delete)
    executed = engine.execute_cleanup(
        project.root,
        plan["planId"],
        plan["fingerprint"],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert executed["ok"] is False and executed["status"] == "blocked"
    item = executed["items"][0]
    assert item["status"] in {"skipped", "failed"}
    assert item["error"]
    assert target.exists()
    assert "changed before delete" in target.read_text(encoding="utf-8")


def test_terminal_work_runs_execute_delete_error_is_failed(project, monkeypatch):
    root = _work_runs_root(project)
    kind = "chat_turn"
    _write_index(root, kind)
    _write_snapshot(root, kind, "run-keep", mtime=NOW - 31 * DAY)
    target = _write_snapshot(root, kind, "run-target", mtime=NOW - 40 * DAY)
    plan = engine.plan_cleanup(
        project.root,
        [{"category": "terminal_work_runs", "older_than_days": 30, "keep_newest": 1}],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert plan["ok"] is True and plan["status"] == "planned" and plan["itemCount"] == 1
    calls = []

    def failing_delete(self, run_kind, run_id, *, expected_snapshot=None):
        calls.append((run_kind, run_id, expected_snapshot is not None))
        raise OSError("simulated delete failure")

    monkeypatch.setattr(work_run_store.WorkRunStore, "delete_snapshot", failing_delete)
    executed = engine.execute_cleanup(
        project.root,
        plan["planId"],
        plan["fingerprint"],
        now=NOW,
        projects_home=project.projects_home,
    )
    assert calls and calls[-1][0] == kind and calls[-1][1] == "run-target"
    assert executed["ok"] is False and executed["status"] == "blocked"
    item = executed["items"][0]
    assert item["status"] == "failed"
    assert item["error"]
    assert target.exists()
