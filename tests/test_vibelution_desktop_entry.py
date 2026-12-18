from __future__ import annotations

import argparse
import builtins
import contextlib
import importlib.util
import json
import os
import subprocess
import sys
import time
import types
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

import scripts.vibelution_desktop_entry as desktop_entry


DESKTOP_ENTRY_PY = Path(__file__).parents[1] / "scripts" / "vibelution_desktop_entry.py"


def _load_desktop_entry_py():
    module_name = f"vibelution_desktop_entry_under_test_{time.time_ns()}"
    spec = importlib.util.spec_from_file_location(module_name, DESKTOP_ENTRY_PY)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_desktop_entry_direct_execution_loads_local_windowless_helper(tmp_path):
    result = subprocess.run(
        [sys.executable, str(DESKTOP_ENTRY_PY), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "Open the Vibelution Launcher without a console window." in result.stdout


def test_desktop_entry_imports_safely_on_non_windows(monkeypatch):
    fake_os = types.ModuleType("os")
    fake_os.name = "posix"
    fake_os.environ = os.environ
    monkeypatch.setitem(sys.modules, "os", fake_os)
    entry = _load_desktop_entry_py()

    # Windows-only shell identity structures must not be constructed off-Windows;
    # importing on POSIX previously raised ValueError from _GUID.from_buffer_copy.
    assert entry.PKEY_APPUSERMODEL_ID is None
    assert entry.PKEY_APPUSERMODEL_RELAUNCH_DISPLAY_NAME is None
    assert entry.PKEY_APPUSERMODEL_RELAUNCH_ICON_RESOURCE is None
    assert entry.IID_IPROPERTY_STORE is None
    result = entry._apply_managed_browser_app_identity(0, "launcher")
    assert result["applied"] is False
    assert result["reason"] == "non_windows"
    assert result["appUserModelId"] == "Vibelution.Launcher"


def test_append_log_rotates_the_bridge_log_before_it_exceeds_the_limit(tmp_path, monkeypatch):
    log_dir = tmp_path / "launcher-logs"
    log_path = log_dir / "desktop-entry-python.log"
    log_dir.mkdir()
    log_path.write_text("x" * 256, encoding="utf-8")
    monkeypatch.setattr(desktop_entry, "LAUNCHER_LOG_DIR", log_dir)
    monkeypatch.setattr(desktop_entry, "PYTHON_BRIDGE_LOG_PATH", log_path)
    monkeypatch.setattr(desktop_entry, "PYTHON_BRIDGE_LOG_MAX_BYTES", 128)
    monkeypatch.setattr(desktop_entry, "PYTHON_BRIDGE_LOG_BACKUP_COUNT", 2)

    desktop_entry._append_log("desktop_entry_python.test", level="info", value=1)

    assert (log_dir / "desktop-entry-python.log.1").read_text(encoding="utf-8") == "x" * 256
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["event"] == "desktop_entry_python.test"
    assert payload["fields"] == {"value": 1}


def test_python_bridge_log_lives_outside_the_watched_launcher_runtime_dir():
    """The bridge log must never be written into the Electron-watched runtime dir.

    Every launcher-api run appends 3-4 log lines. While the log lived in
    ``.runtime/launcher``, each state refresh logged inside the watched
    directory and re-triggered the next refresh (self-exciting storm). The log
    must live in a sibling directory of the launcher runtime dir instead.
    """

    assert desktop_entry.LAUNCHER_LOG_DIR.parent == desktop_entry.RUNTIME_DIR.parent
    assert desktop_entry.LAUNCHER_LOG_DIR != desktop_entry.RUNTIME_DIR
    assert desktop_entry.RUNTIME_DIR not in desktop_entry.PYTHON_BRIDGE_LOG_PATH.parents
    assert desktop_entry.LAUNCHER_LOG_DIR in desktop_entry.PYTHON_BRIDGE_LOG_PATH.parents
    assert desktop_entry.PYTHON_BRIDGE_LOG_PATH.name == "desktop-entry-python.log"


@pytest.mark.skipif(os.name != "nt", reason="Windows shell identity contract is Windows-only")
def test_desktop_entry_windows_identity_runtime_contract():
    entry = _load_desktop_entry_py()

    assert isinstance(entry.PKEY_APPUSERMODEL_ID, entry._PROPERTYKEY)
    assert isinstance(entry.PKEY_APPUSERMODEL_RELAUNCH_DISPLAY_NAME, entry._PROPERTYKEY)
    assert isinstance(entry.PKEY_APPUSERMODEL_RELAUNCH_ICON_RESOURCE, entry._PROPERTYKEY)
    assert entry.PKEY_APPUSERMODEL_ID.fmtid.Data1 == 0x9F4C2855
    assert entry.PKEY_APPUSERMODEL_ID.pid == 5
    assert entry.PKEY_APPUSERMODEL_RELAUNCH_DISPLAY_NAME.pid == 4
    assert entry.PKEY_APPUSERMODEL_RELAUNCH_ICON_RESOURCE.pid == 3
    assert isinstance(entry.IID_IPROPERTY_STORE, entry._GUID)
    assert bytes(entry.IID_IPROPERTY_STORE) == uuid.UUID("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99").bytes_le


def test_bootstrap_marks_untracked_healthy_launcher_port_as_attached(monkeypatch):
    states = iter(
        [
            {"launcherBackendPid": 0},
            {
                "launcherBackendPid": 0,
                "launcherControlPort": 8765,
                "sessionId": "launcher-session",
                "url": "http://127.0.0.1:8000",
            },
        ]
    )

    monkeypatch.setattr(desktop_entry, "_read_state", lambda: next(states))
    monkeypatch.setattr(desktop_entry, "_open_launcher", lambda args: None)
    monkeypatch.setattr(desktop_entry, "_launcher_control_port", lambda: 8765)
    monkeypatch.setattr(desktop_entry, "_launcher_control_url", lambda port: "http://127.0.0.1:8765/launcher")
    monkeypatch.setattr(desktop_entry, "_launcher_control_healthy", lambda port: True)

    result = desktop_entry._bootstrap_launcher(
        argparse.Namespace(workspace="", config="", no_browser=True, python_exe="")
    )

    assert result["mode"] == "attached"
    assert result["launcherBackendPid"] == 0


def test_electron_bootstrap_attaches_to_healthy_managed_launcher_without_replacing_it(monkeypatch):
    state = {
        "launcherAdapter": "python_headless",
        "launcherBackendPid": 4321,
        "launcherBackendLaunchPid": 4321,
        "launcherControlPort": 8765,
        "launcherControlSourceSignature": "older-source",
        "runtimeProjectRoot": str(desktop_entry.PROJECT_ROOT),
        "sessionId": "launcher-session",
        "url": "http://127.0.0.1:8002",
    }
    events: list[tuple[str, dict[str, object]]] = []

    monkeypatch.setattr(desktop_entry, "_read_state", lambda: dict(state))
    monkeypatch.setattr(desktop_entry, "_launcher_control_port", lambda: 8765)
    monkeypatch.setattr(desktop_entry, "_launcher_control_url", lambda port: "http://127.0.0.1:8765/launcher")
    monkeypatch.setattr(desktop_entry, "_launcher_control_healthy", lambda port: True)
    monkeypatch.setattr(desktop_entry, "_pid_alive", lambda pid: pid == 4321)
    monkeypatch.setattr(
        desktop_entry,
        "_open_launcher",
        lambda args: pytest.fail("healthy managed Launcher must not be replaced during Electron bootstrap"),
    )
    monkeypatch.setattr(
        desktop_entry,
        "_append_log",
        lambda event, **fields: events.append((event, fields)),
    )

    result = desktop_entry._bootstrap_launcher(
        argparse.Namespace(
            workspace=str(desktop_entry.PROJECT_ROOT),
            config="",
            no_browser=True,
            python_exe="",
            attach_healthy_launcher=True,
        )
    )

    assert result["mode"] == "attached"
    assert result["launcherBackendPid"] == 4321
    assert result["workbenchUrl"] == "http://127.0.0.1:8002"
    assert events == [
        (
            "desktop_entry_python.backend.attached_managed_healthy",
            {
                "port": 8765,
                "backend_pid": 4321,
                "reason": "electron_bootstrap",
                "source_signature_policy": "ignored_for_attach",
            },
        )
    ]


def test_electron_bootstrap_rejects_healthy_launcher_with_mismatched_workspace(monkeypatch):
    state = {
        "launcherAdapter": "python_headless",
        "launcherBackendPid": 4321,
        "launcherBackendLaunchPid": 4321,
        "launcherControlPort": 8765,
        "runtimeProjectRoot": "C:/different-project",
    }

    monkeypatch.setattr(desktop_entry, "_read_state", lambda: dict(state))
    monkeypatch.setattr(desktop_entry, "_launcher_control_port", lambda: 8765)
    monkeypatch.setattr(desktop_entry, "_launcher_control_healthy", lambda port: True)
    monkeypatch.setattr(desktop_entry, "_pid_alive", lambda pid: pid == 4321)
    monkeypatch.setattr(
        desktop_entry,
        "_open_launcher",
        lambda args: pytest.fail("identity mismatch must fail closed before ordinary bootstrap"),
    )

    with pytest.raises(RuntimeError, match="does not belong to this workspace"):
        desktop_entry._bootstrap_launcher(
            argparse.Namespace(
                workspace=str(desktop_entry.PROJECT_ROOT),
                config="",
                no_browser=True,
                python_exe="",
                attach_healthy_launcher=True,
            )
        )


def test_ordinary_bootstrap_keeps_existing_launcher_refresh_path(monkeypatch):
    states = iter(
        [
            {"launcherBackendPid": 4321},
            {
                "launcherBackendPid": 5678,
                "launcherControlPort": 8765,
                "sessionId": "replacement-launcher",
                "url": "http://127.0.0.1:8002",
            },
        ]
    )
    calls: list[argparse.Namespace] = []

    monkeypatch.setattr(desktop_entry, "_read_state", lambda: next(states))
    monkeypatch.setattr(desktop_entry, "_open_launcher", lambda args: calls.append(args))
    monkeypatch.setattr(desktop_entry, "_launcher_control_port", lambda: 8765)
    monkeypatch.setattr(desktop_entry, "_launcher_control_url", lambda port: "http://127.0.0.1:8765/launcher")
    monkeypatch.setattr(desktop_entry, "_launcher_control_healthy", lambda port: True)

    args = argparse.Namespace(workspace="", config="", no_browser=True, python_exe="")
    result = desktop_entry._bootstrap_launcher(args)

    assert calls == [args]
    assert result["mode"] == "started"
    assert result["launcherBackendPid"] == 5678


def test_ordinary_bootstrap_attaches_to_healthy_control_while_same_workspace_electron_is_active(monkeypatch):
    state = {
        "launcherAdapter": "python_headless",
        "launcherBackendPid": 4321,
        "launcherBackendLaunchPid": 4321,
        "launcherControlPort": 8765,
        "launcherControlSourceSignature": "older-source",
        "runtimeProjectRoot": str(desktop_entry.PROJECT_ROOT),
    }
    saved: list[dict[str, object]] = []
    events: list[tuple[str, dict[str, object]]] = []

    monkeypatch.setattr(desktop_entry, "_single_launcher_open_lock", lambda: contextlib.nullcontext(True))
    monkeypatch.setattr(desktop_entry, "_read_state", lambda: dict(state))
    monkeypatch.setattr(desktop_entry, "_launcher_control_port", lambda: 8765)
    monkeypatch.setattr(desktop_entry, "_launcher_control_healthy", lambda _port: True)
    monkeypatch.setattr(desktop_entry, "_pid_alive", lambda pid: pid == 4321)
    monkeypatch.setattr(desktop_entry, "_source_signature", lambda: "newer-source")
    monkeypatch.setattr(
        desktop_entry,
        "_active_electron_desktop_session_for_workspace",
        lambda _workspace: {"desktopSessionId": "electron-launcher-session-8952-msqairvx"},
    )
    monkeypatch.setattr(
        desktop_entry,
        "_replace_stale_launcher_control",
        lambda *_args, **_kwargs: pytest.fail("active Electron must keep the healthy control plane attached"),
    )
    monkeypatch.setattr(
        desktop_entry,
        "_save_launcher_state",
        lambda previous, **kwargs: saved.append({**previous, **kwargs}),
    )
    monkeypatch.setattr(desktop_entry, "_append_log", lambda event, **fields: events.append((event, fields)))

    desktop_entry._open_launcher(
        argparse.Namespace(
            workspace=str(desktop_entry.PROJECT_ROOT),
            config="",
            no_browser=True,
            python_exe="C:/Python/python.exe",
        )
    )

    assert saved[-1]["current_signature"] == "older-source"
    assert ("desktop_entry_python.backend.attached_active_electron", {
        "port": 8765,
        "backend_pid": 4321,
        "desktop_session_id": "electron-launcher-session-8952-msqairvx",
        "source_signature_policy": "preserved_until_controlled_restart",
    }) in events


def test_active_electron_session_helper_rejects_canonical_dead_process(monkeypatch):
    from core.launcher import desktop_session_store

    monkeypatch.setattr(
        desktop_session_store,
        "latest_active_desktop_session",
        lambda **_kwargs: {
            "desktopSessionId": "electron-launcher-session-8952-msqairvx",
            "revision": 33,
        },
    )
    monkeypatch.setattr(desktop_entry, "_pid_alive", lambda _pid: False)

    assert desktop_entry._active_electron_desktop_session_for_workspace(desktop_entry.PROJECT_ROOT) == {}


def test_launcher_state_records_workspace_identity_for_future_attach(tmp_path, monkeypatch):
    writes: list[dict[str, object]] = []

    monkeypatch.setattr(desktop_entry, "_write_state", lambda state: writes.append(dict(state)))
    monkeypatch.setattr(desktop_entry, "_select_no_console_python", lambda value: value)
    monkeypatch.setattr(desktop_entry, "LAUNCHER_BROWSER_PROFILE_DIR", tmp_path / "launcher-profile")

    desktop_entry._save_launcher_state(
        {},
        port=8765,
        backend_pid=4321,
        browser_pid=0,
        current_signature="signature",
        python_exe="C:/Python/python.exe",
    )

    assert writes[-1]["runtimeProjectRoot"] == str(desktop_entry.PROJECT_ROOT)


def test_workbench_port_prefers_ports_json_over_config(monkeypatch, tmp_path):
    ports_dir = tmp_path / ".runtime" / "launcher"
    ports_dir.mkdir(parents=True)
    (ports_dir / "ports.json").write_text('{"backendPort": 8002}', encoding="utf-8")

    monkeypatch.setattr(desktop_entry, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("VIBELUTION_PORT", raising=False)
    monkeypatch.delenv("AGENT_WORKBENCH_BACKEND_PORT", raising=False)
    monkeypatch.setattr(
        desktop_entry,
        "_config_section",
        lambda name: {"backend_port": 8000} if name == "workbench" else {},
    )

    assert desktop_entry._workbench_port() == 8002


def test_bootstrap_workbench_url_falls_back_to_workbench_port(monkeypatch):
    states = iter(
        [
            {"launcherBackendPid": 0},
            {
                "launcherBackendPid": 0,
                "launcherControlPort": 8765,
                "sessionId": "launcher-session",
                "url": "",
            },
        ]
    )

    monkeypatch.setattr(desktop_entry, "_read_state", lambda: next(states))
    monkeypatch.setattr(desktop_entry, "_open_launcher", lambda args: None)
    monkeypatch.setattr(desktop_entry, "_launcher_control_port", lambda: 8765)
    monkeypatch.setattr(desktop_entry, "_launcher_control_url", lambda port: "http://127.0.0.1:8765/launcher")
    monkeypatch.setattr(desktop_entry, "_launcher_control_healthy", lambda port: True)
    monkeypatch.setattr(desktop_entry, "_workbench_port", lambda: 8002)

    result = desktop_entry._bootstrap_launcher(
        argparse.Namespace(workspace="", config="", no_browser=True, python_exe="")
    )

    assert result["workbenchUrl"] == "http://127.0.0.1:8002"


def test_lifecycle_bridge_parses_operations():
    args = desktop_entry.parse_args(["--action", "lifecycle", "--lifecycle-operation", "restart"])
    assert args.lifecycle_operation == "restart"


def test_lifecycle_bridge_refuses_product_writes(monkeypatch):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "_append_log", lambda *a, **k: None)

    for operation in ("start", "stop", "force-stop", "restart", "rebuild-and-start", "shutdown"):
        payload = entry._run_lifecycle_bridge(argparse.Namespace(lifecycle_operation=operation))
        assert payload["accepted"] is False
        assert payload["code"] == "control_plane_is_electron"
        assert payload["operation"] == operation
        assert payload["schemaVersion"] == 1


def test_json_action_failure_prints_the_exception_message(monkeypatch, capsys):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "_append_log", lambda *args, **kwargs: None)

    def boom(_args):
        raise RuntimeError("EBUSY dist\\main.js")

    monkeypatch.setattr(entry, "_ensure_latest_launcher_bridge", boom)
    code = entry.main(["--action", "ensure-latest-launcher", "--output", "json", "--no-browser"])
    payload = json.loads(capsys.readouterr().out)

    assert code == 1
    assert payload["ok"] is False
    assert payload["errorType"] == "RuntimeError"
    assert "EBUSY dist\\main.js" in payload["message"]


def test_direct_lifecycle_actions_return_electron_takeover_error(monkeypatch, capsys):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "_append_log", lambda *a, **k: None)

    code = entry.main(["--action", "start", "--output", "json"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert code == 2
    assert payload["accepted"] is False
    assert payload["code"] == "control_plane_is_electron"
    assert "Electron main" in payload["message"]


def test_lifecycle_bridge_rejects_unknown_operation():
    entry = _load_desktop_entry_py()
    with pytest.raises(ValueError):
        entry._run_lifecycle_bridge(argparse.Namespace(lifecycle_operation="taskkill"))


def test_branch_instance_bridge_parses_operations():
    args = desktop_entry.parse_args(
        ["--action", "branch-instance", "--branch-instance-operation", "start", "--instance-id", "worktree:task"]
    )
    assert args.branch_instance_operation == "start"
    assert args.instance_id == "worktree:task"


def test_branch_instance_bridge_refuses_product_writes(monkeypatch):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "_append_log", lambda *a, **k: None)

    payload = entry._run_branch_instance_bridge(
        argparse.Namespace(branch_instance_operation="start", instance_id="worktree:task", trigger="")
    )
    assert payload["accepted"] is False
    assert payload["code"] == "control_plane_is_electron"
    assert payload["schemaVersion"] == 1
    assert payload["instanceId"] == "worktree:task"


def test_branch_instance_bridge_observe_is_also_retired(monkeypatch):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "_append_log", lambda *a, **k: None)
    payload = entry._run_branch_instance_bridge(
        argparse.Namespace(
            branch_instance_operation="observe-ready",
            instance_id="worktree:task",
            trigger="",
        )
    )
    assert payload["accepted"] is False
    assert payload["code"] == "control_plane_is_electron"


def test_launcher_api_bridge_dispatches_consolidated_state_refresh(monkeypatch):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "_append_log", lambda *a, **k: None)
    launcher_module = _fake_launcher_service_module()
    state_refresh_module = types.ModuleType("core.launcher.state_refresh")
    seen = {}

    def build_launcher_state_refresh(*, electron_window_instance_ids=()):
        seen["window_ids"] = list(electron_window_instance_ids)
        return {"schemaVersion": 1, "status": {}, "branchInstances": {"items": []}, "cleanup": {}}

    state_refresh_module.build_launcher_state_refresh = build_launcher_state_refresh
    monkeypatch.setitem(sys.modules, "core.launcher", types.ModuleType("core.launcher"))
    monkeypatch.setitem(sys.modules, "core.launcher.service", launcher_module)
    monkeypatch.setitem(sys.modules, "core.launcher.state_refresh", state_refresh_module)

    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(
            launcher_api_path="state-refresh",
            launcher_api_method="POST",
            launcher_api_body=json.dumps({"electronWindowInstanceIds": ["main", "worktree:task"]}),
        )
    )

    assert payload["ok"] is True
    assert payload["payload"]["schemaVersion"] == 1
    assert seen["window_ids"] == ["main", "worktree:task"]


def test_branch_instance_bridge_rejects_unknown_operation():
    entry = _load_desktop_entry_py()
    with pytest.raises(ValueError):
        entry._run_branch_instance_bridge(
            argparse.Namespace(branch_instance_operation="explode", instance_id="x", trigger="")
        )


def _fake_launcher_service_module():
    launcher_module = types.ModuleType("core.launcher.service")
    launcher_module.LauncherActiveWorkBlocked = type("LauncherActiveWorkBlocked", (Exception,), {})

    def record(marker):
        return lambda *args, **kwargs: {"marker": marker}

    for path, marker in [
        ("settings/workbench-window", "workbench_window"),
        ("settings/startup", "startup"),
        ("developer-mode", "developer_mode"),
        ("developer-mode/noise-overview", "noise"),
        ("developer-mode/cleanup/preview", "cleanup_preview"),
        ("developer-mode/cleanup/apply", "cleanup_apply"),
        ("maintenance/reset/summary", "maintenance_summary"),
        ("maintenance/reset/preview", "maintenance_preview"),
        ("maintenance/reset/apply", "maintenance_apply"),
    ]:
        setattr(launcher_module, f"_{path}", record(marker))
    launcher_module.get_workbench_window_mode_setting = record("workbench_window")
    launcher_module.update_workbench_window_mode = record("workbench_window_put")
    launcher_module.get_launcher_startup_settings = record("startup")
    launcher_module.update_launcher_startup_settings = record("startup_put")
    launcher_module.get_launcher_developer_mode_setting = record("developer_mode")
    launcher_module.update_launcher_developer_mode = record("developer_mode_put")
    launcher_module.reset_launcher_developer_sandbox = record("reset_sandbox")
    launcher_module.get_launcher_developer_noise_overview = record("noise")
    launcher_module.preview_launcher_developer_cleanup = record("cleanup_preview")
    launcher_module.apply_launcher_developer_cleanup = record("cleanup_apply")
    launcher_module.get_launcher_maintenance_summary = record("maintenance_summary")
    launcher_module.preview_launcher_maintenance_plan = record("maintenance_preview")
    launcher_module.apply_launcher_maintenance_plan = record("maintenance_apply")
    launcher_module.get_launcher_status = record("status")
    launcher_module.get_launcher_active_work_status = record("active_work")
    launcher_module.get_launcher_freshness = record("freshness")
    launcher_module.list_launcher_branch_instances = record("branch_instances")
    launcher_module.lookup_launcher_cleanup_merge = record("cleanup_merge")
    launcher_module.cleanup_launcher_branch_instances = record("branch_cleanup")
    return launcher_module


def test_launcher_api_bridge_dispatches_settings_and_maintenance(monkeypatch):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "_append_log", lambda *a, **k: None)
    monkeypatch.setitem(sys.modules, "core.launcher", types.ModuleType("core.launcher"))
    monkeypatch.setitem(sys.modules, "core.launcher.service", _fake_launcher_service_module())
    freshness_module = types.ModuleType("core.launcher.freshness")
    freshness_module.get_launcher_freshness = lambda: {"marker": "freshness"}
    monkeypatch.setitem(sys.modules, "core.launcher.freshness", freshness_module)

    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(launcher_api_path="settings/workbench-window", launcher_api_method="GET", launcher_api_body="")
    )
    assert payload["ok"] is True
    assert payload["payload"]["marker"] == "workbench_window"

    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(
            launcher_api_path="maintenance/reset/apply",
            launcher_api_method="POST",
            launcher_api_body=json.dumps({"profileId": "clean_start"}),
        )
    )
    assert payload["ok"] is True
    assert payload["payload"]["marker"] == "maintenance_apply"

    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(launcher_api_path="status", launcher_api_method="GET", launcher_api_body="")
    )
    assert payload["ok"] is True
    assert payload["payload"]["marker"] == "status"

    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(launcher_api_path="active-work", launcher_api_method="GET", launcher_api_body="")
    )
    assert payload["ok"] is True
    assert payload["payload"]["marker"] == "active_work"

    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(launcher_api_path="freshness", launcher_api_method="GET", launcher_api_body="")
    )
    assert payload["ok"] is True
    assert payload["payload"]["marker"] == "freshness"

    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(launcher_api_path="branch-instances", launcher_api_method="GET", launcher_api_body="")
    )
    assert payload["ok"] is True
    assert payload["payload"]["marker"] == "branch_instances"

    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(
            launcher_api_path="branch-instances?cleanupMetadata=1",
            launcher_api_method="GET",
            launcher_api_body="",
        )
    )
    assert payload["ok"] is True
    assert payload["payload"]["marker"] == "branch_instances"


def test_launcher_api_bridge_freshness_does_not_import_service(monkeypatch):
    entry = _load_desktop_entry_py()
    logs = []
    monkeypatch.setattr(entry, "_append_log", lambda event, **fields: logs.append((event, fields)))
    monkeypatch.setitem(sys.modules, "core.launcher", types.ModuleType("core.launcher"))
    freshness_module = types.ModuleType("core.launcher.freshness")
    expected = {"schemaVersion": 1, "stale": False, "startedHead": "abc123", "currentHead": "abc123"}
    freshness_module.get_launcher_freshness = lambda: expected
    monkeypatch.setitem(sys.modules, "core.launcher.freshness", freshness_module)
    original_import = builtins.__import__

    def reject_service_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "core.launcher.service" or (name == "core.launcher" and "service" in fromlist):
            pytest.fail("freshness must not import the Launcher service")
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", reject_service_import)

    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(launcher_api_path="freshness?probe=1", launcher_api_method="GET", launcher_api_body="")
    )

    assert payload == {"schemaVersion": 1, "ok": True, "payload": expected}
    assert logs == [
        ("desktop_entry_python.launcher_api.started", {"method": "GET", "path": "freshness?probe=1"}),
        ("desktop_entry_python.launcher_api.succeeded", {"method": "GET", "path": "freshness"}),
    ]


@pytest.mark.parametrize("failure_stage", ["import", "call"])
def test_launcher_api_bridge_freshness_preserves_owner_error_envelope(monkeypatch, failure_stage):
    entry = _load_desktop_entry_py()
    logs = []
    monkeypatch.setattr(entry, "_append_log", lambda event, **fields: logs.append((event, fields)))
    monkeypatch.setitem(sys.modules, "core.launcher", types.ModuleType("core.launcher"))
    freshness_module = types.ModuleType("core.launcher.freshness")

    def fail_freshness():
        raise ValueError("freshness owner failed")

    freshness_module.get_launcher_freshness = fail_freshness
    monkeypatch.setitem(sys.modules, "core.launcher.freshness", freshness_module)
    launcher_module = _fake_launcher_service_module()

    def service_freshness():
        from core.launcher.freshness import get_launcher_freshness

        return get_launcher_freshness()

    launcher_module.get_launcher_freshness = service_freshness
    monkeypatch.setitem(sys.modules, "core.launcher.service", launcher_module)
    original_import = builtins.__import__

    def fail_owner_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "core.launcher.freshness":
            raise ImportError("freshness owner failed")
        return original_import(name, globals, locals, fromlist, level)

    if failure_stage == "import":
        monkeypatch.setattr(builtins, "__import__", fail_owner_import)

    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(launcher_api_path="freshness?probe=1", launcher_api_method="GET", launcher_api_body="")
    )

    assert payload == {
        "schemaVersion": 1,
        "ok": False,
        "code": "launcher_api_bridge_failed",
        "message": "freshness owner failed",
    }
    assert logs == [
        ("desktop_entry_python.launcher_api.started", {"method": "GET", "path": "freshness?probe=1"}),
        (
            "desktop_entry_python.launcher_api.failed",
            {
                "level": "error",
                "method": "GET",
                "path": "freshness",
                "error_type": "ImportError" if failure_stage == "import" else "ValueError",
                "error": "freshness owner failed",
            },
        ),
    ]


@pytest.mark.parametrize(
    "query",
    ["runtimeOnly=1", "runtimeOnly=true&cleanupMetadata=0", "runtimeOnly=yes&cleanupMetadata=false"],
)
def test_launcher_api_bridge_runtime_inventory_does_not_import_service_or_filter_rows(monkeypatch, query):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "_append_log", lambda *a, **k: None)
    monkeypatch.setitem(sys.modules, "core.launcher", types.ModuleType("core.launcher"))
    lifecycle_module = types.ModuleType("core.launcher.branch_instance_lifecycle")
    rows = [{"id": "main", "current": True}]
    rows.extend(
        {"id": f"worktree:{state}", "current": False, "runtime": {"status": state}}
        for state in ("live", "closed", "unknown", "inflight", "legacy", "unregistered")
    )
    inventories = [{"currentId": "main", "items": rows, "observation": observation} for observation in (1, 2)]
    snapshots = [json.dumps(payload, sort_keys=True) for payload in inventories]
    calls = []

    def list_overlayed_branch_instances(**kwargs):
        calls.append(kwargs)
        return inventories[len(calls) - 1]

    lifecycle_module.list_overlayed_branch_instances = list_overlayed_branch_instances
    monkeypatch.setitem(sys.modules, "core.launcher.branch_instance_lifecycle", lifecycle_module)
    original_import = builtins.__import__

    def reject_service_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "core.launcher.service" or (name == "core.launcher" and "service" in fromlist):
            pytest.fail("runtime inventory must not import the Launcher service")
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", reject_service_import)

    for expected in inventories:
        payload = entry._run_launcher_api_bridge(
            argparse.Namespace(
                launcher_api_path=f"branch-instances?{query}",
                launcher_api_method="GET", launcher_api_body="",
            )
        )
        assert payload == {"schemaVersion": 1, "ok": True, "payload": expected}
        assert payload["payload"] is expected

    assert calls == [{"include_dirty": False}, {"include_dirty": False}]
    assert [json.dumps(payload, sort_keys=True) for payload in inventories] == snapshots


@pytest.mark.parametrize("current_identity", [{"currentId": "worktree:task"}, {"currentId": None}, {"currentId": ""}, {}])
def test_launcher_api_bridge_runtime_inventory_non_main_identity_uses_original_service(monkeypatch, current_identity):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "_append_log", lambda *a, **k: None)
    monkeypatch.setitem(sys.modules, "core.launcher", types.ModuleType("core.launcher"))
    lifecycle_module = types.ModuleType("core.launcher.branch_instance_lifecycle")
    events = []
    inventory = {**current_identity, "items": [{"id": "worktree:task", "current": True}]}
    expected = {
        "currentId": "worktree:task",
        "items": [{"id": "worktree:task", "current": True, "runtime": {"backend": {"healthy": True}}}],
        "authoritativeBundle": True,
    }

    def list_overlayed_branch_instances(**kwargs):
        events.append(("overlay", kwargs))
        return inventory

    def list_launcher_branch_instances(**kwargs):
        events.append(("service_call", kwargs))
        return expected

    lifecycle_module.list_overlayed_branch_instances = list_overlayed_branch_instances
    launcher_module = _fake_launcher_service_module()
    launcher_module.list_launcher_branch_instances = list_launcher_branch_instances
    monkeypatch.setitem(sys.modules, "core.launcher.branch_instance_lifecycle", lifecycle_module)
    monkeypatch.setitem(sys.modules, "core.launcher.service", launcher_module)
    original_import = builtins.__import__

    def record_service_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "core.launcher" and "service" in fromlist:
            events.append(("service_import", None))
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", record_service_import)
    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(
            launcher_api_path="branch-instances?runtimeOnly=true", launcher_api_method="GET", launcher_api_body="",
        )
    )

    assert payload == {"schemaVersion": 1, "ok": True, "payload": expected}
    assert payload["payload"] is expected
    assert events == [
        ("overlay", {"include_dirty": False}),
        ("service_import", None),
        ("service_call", {"runtime_only": True}),
    ]


@pytest.mark.parametrize("failure_stage", ["import", "call"])
def test_launcher_api_bridge_runtime_inventory_preserves_owner_error_envelope(monkeypatch, failure_stage):
    entry = _load_desktop_entry_py()
    logs = []
    monkeypatch.setattr(entry, "_append_log", lambda event, **fields: logs.append((event, fields)))
    monkeypatch.setitem(sys.modules, "core.launcher", types.ModuleType("core.launcher"))
    lifecycle_module = types.ModuleType("core.launcher.branch_instance_lifecycle")

    def fail_inventory(**kwargs):
        assert kwargs == {"include_dirty": False}
        raise ValueError("runtime inventory owner failed")

    lifecycle_module.list_overlayed_branch_instances = fail_inventory
    monkeypatch.setitem(sys.modules, "core.launcher.branch_instance_lifecycle", lifecycle_module)
    monkeypatch.setitem(sys.modules, "core.launcher.service", _fake_launcher_service_module())
    original_import = builtins.__import__

    def fail_owner_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "core.launcher.branch_instance_lifecycle":
            raise ImportError("runtime inventory owner failed")
        return original_import(name, globals, locals, fromlist, level)

    if failure_stage == "import":
        monkeypatch.setattr(builtins, "__import__", fail_owner_import)

    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(
            launcher_api_path="branch-instances?runtimeOnly=1",
            launcher_api_method="GET", launcher_api_body="",
        )
    )
    assert payload == {
        "schemaVersion": 1,
        "ok": False,
        "code": "launcher_api_bridge_failed",
        "message": "runtime inventory owner failed",
    }
    assert logs == [
        ("desktop_entry_python.launcher_api.started", {"method": "GET", "path": "branch-instances?runtimeOnly=1"}),
        (
            "desktop_entry_python.launcher_api.failed",
            {
                "level": "error",
                "method": "GET",
                "path": "branch-instances",
                "error_type": "ImportError" if failure_stage == "import" else "ValueError",
                "error": "runtime inventory owner failed",
            },
        ),
    ]


@pytest.mark.parametrize(
    "path,method,marker",
    [
        ("branch-instances?runtimeOnly=1", "POST", None),
        ("status?runtimeOnly=1", "GET", "status"),
        ("branch-instances/cleanup-metadata?runtimeOnly=1", "POST", "cleanup_merge"),
        ("branch-instances/cleanup?runtimeOnly=1", "POST", "branch_cleanup"),
    ],
)
def test_launcher_api_bridge_runtime_inventory_shortcut_requires_exact_get_path(monkeypatch, path, method, marker):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "_append_log", lambda *a, **k: None)
    monkeypatch.setitem(sys.modules, "core.launcher", types.ModuleType("core.launcher"))
    monkeypatch.setitem(sys.modules, "core.launcher.service", _fake_launcher_service_module())
    original_import = builtins.__import__
    service_imports = []

    def record_service_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "core.launcher" and "service" in fromlist:
            service_imports.append(name)
        if name == "core.launcher.branch_instance_lifecycle":
            pytest.fail("other API paths must retain the Launcher service")
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", record_service_import)
    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(launcher_api_path=path, launcher_api_method=method, launcher_api_body="{}")
    )
    assert service_imports == ["core.launcher"]
    if marker is None:
        assert payload == {
            "schemaVersion": 1,
            "ok": False,
            "code": "launcher_api_bridge_failed",
            "message": "Unsupported launcher api path: POST branch-instances",
        }
    else:
        assert payload == {"schemaVersion": 1, "ok": True, "payload": {"marker": marker}}


def test_launcher_api_bridge_branch_instances_cleanup_metadata_is_opt_in(monkeypatch):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "_append_log", lambda *a, **k: None)
    launcher_module = _fake_launcher_service_module()
    seen: list[dict[str, object]] = []

    def capture_list(*args, **kwargs):
        seen.append({"args": args, "kwargs": kwargs})
        return {"items": []}

    launcher_module.list_launcher_branch_instances = capture_list
    monkeypatch.setitem(sys.modules, "core.launcher", types.ModuleType("core.launcher"))
    monkeypatch.setitem(sys.modules, "core.launcher.service", launcher_module)
    lifecycle_module = types.ModuleType("core.launcher.branch_instance_lifecycle")
    overlay_calls = []

    def capture_overlay(**kwargs):
        overlay_calls.append(kwargs)
        return {"currentId": "main", "items": [], "runtimeInventory": True}

    lifecycle_module.list_overlayed_branch_instances = capture_overlay
    monkeypatch.setitem(sys.modules, "core.launcher.branch_instance_lifecycle", lifecycle_module)

    default_payload = entry._run_launcher_api_bridge(
        argparse.Namespace(launcher_api_path="branch-instances", launcher_api_method="GET", launcher_api_body="")
    )
    annotated_payload = entry._run_launcher_api_bridge(
        argparse.Namespace(
            launcher_api_path="branch-instances?cleanupMetadata=1",
            launcher_api_method="GET",
            launcher_api_body="",
        )
    )
    assert default_payload["ok"] is True
    assert annotated_payload["ok"] is True
    assert seen[0]["kwargs"] == {}
    assert seen[1]["kwargs"] == {"include_cleanup_metadata": True}

    for query, expected_kwargs in [
        ("runtimeOnly=0&cleanupMetadata=0", {}),
        ("runtimeOnly=1&cleanupMetadata=1", {"include_cleanup_metadata": True}),
        ("runtimeOnly=true&cleanupMetadata=yes", {"include_cleanup_metadata": True}),
    ]:
        runtime_payload = entry._run_launcher_api_bridge(
            argparse.Namespace(
                launcher_api_path=f"branch-instances?{query}",
                launcher_api_method="GET", launcher_api_body="",
            )
        )
        assert runtime_payload["ok"] is True
        assert runtime_payload["payload"] == {"items": []}
        assert seen[-1]["kwargs"] == expected_kwargs

    assert overlay_calls == []
    service_calls = len(seen)
    runtime_payload = entry._run_launcher_api_bridge(
        argparse.Namespace(
            launcher_api_path="branch-instances?runtimeOnly=true", launcher_api_method="GET", launcher_api_body="",
        )
    )
    assert runtime_payload == {
        "schemaVersion": 1, "ok": True, "payload": {"currentId": "main", "items": [], "runtimeInventory": True},
    }
    assert len(seen) == service_calls
    assert overlay_calls == [{"include_dirty": False}]

    merge_payload = entry._run_launcher_api_bridge(
        argparse.Namespace(
            launcher_api_path="branch-instances/cleanup-metadata",
            launcher_api_method="POST",
            launcher_api_body=json.dumps({"items": [{"id": "worktree:task", "head": "abc1234"}]}),
        )
    )
    assert merge_payload["ok"] is True
    assert merge_payload["payload"]["marker"] == "cleanup_merge"
    assert overlay_calls == [{"include_dirty": False}]


def test_launcher_api_bridge_rejects_unknown_paths(monkeypatch):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "_append_log", lambda *a, **k: None)
    monkeypatch.setitem(sys.modules, "core.launcher", types.ModuleType("core.launcher"))
    monkeypatch.setitem(sys.modules, "core.launcher.service", _fake_launcher_service_module())

    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(launcher_api_path="workbench-close-transactions", launcher_api_method="GET", launcher_api_body="")
    )
    assert payload["ok"] is False
    assert "Unsupported launcher api path" in str(payload["message"])


def test_launcher_api_bridge_surfaces_service_errors(monkeypatch):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "_append_log", lambda *a, **k: None)
    launcher_module = _fake_launcher_service_module()
    launcher_module.apply_launcher_maintenance_plan = lambda body: (_ for _ in ()).throw(ValueError("active work blocks reset"))
    monkeypatch.setitem(sys.modules, "core.launcher", types.ModuleType("core.launcher"))
    monkeypatch.setitem(sys.modules, "core.launcher.service", launcher_module)

    payload = entry._run_launcher_api_bridge(
        argparse.Namespace(launcher_api_path="maintenance/reset/apply", launcher_api_method="POST", launcher_api_body="{}")
    )
    assert payload["ok"] is False
    assert payload["code"] == "launcher_api_bridge_failed"
    assert "active work blocks reset" in str(payload["message"])


def test_desktop_shell_status_bridge_uses_workspace_root(monkeypatch, tmp_path):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "_append_log", lambda *a, **k: None)
    seen = {}

    def fake_inspect(root):
        seen["root"] = Path(root)
        return {"schemaVersion": 1, "stale": True, "reason": "provenance_mismatch"}

    import core.launcher.desktop_shell as shell

    monkeypatch.setattr(shell, "inspect_desktop_shell", fake_inspect)
    payload = entry._desktop_shell_status_bridge(argparse.Namespace(workspace=str(tmp_path)))
    assert payload["stale"] is True
    assert seen["root"] == tmp_path.resolve()


def test_parse_args_accepts_desktop_shell_refresh_flags():
    args = desktop_entry.parse_args(
        [
            "--action",
            "schedule-desktop-shell-refresh",
            "--wait-pid",
            "12",
            "--then-lifecycle",
            "start",
            "--scheduled-owner-token",
            "owner-token",
        ]
    )
    assert args.action == "schedule-desktop-shell-refresh"
    assert args.wait_pid == 12
    assert args.then_lifecycle == "start"
    assert args.scheduled_owner_token == "owner-token"


@pytest.mark.parametrize(
    ("action", "lock_relative", "bridge_name"),
    [
        ("refresh-desktop-shell", ".runtime/launcher/desktop-shell-refresh.lock", "_refresh_desktop_shell_bridge"),
        ("prebuild-desktop-shell", ".runtime/launcher/desktop-shell-prebuild.lock", "_prebuild_desktop_shell_bridge"),
    ],
)
def test_scheduled_desktop_shell_entry_claims_lock_before_business(
    monkeypatch,
    capsys,
    tmp_path,
    action,
    lock_relative,
    bridge_name,
):
    import core.launcher.desktop_shell as shell

    events: list[str] = []

    def claim(root, *, lock_relative, lock_token):
        events.append("claim")
        assert Path(root) == tmp_path.resolve()
        assert str(lock_relative).replace("\\", "/") == lock_relative_expected
        assert lock_token == "owner-token"
        return True

    lock_relative_expected = lock_relative
    monkeypatch.setattr(shell, "_claim_scheduled_desktop_shell_helper_lock", claim)
    monkeypatch.setattr(desktop_entry, "_append_log", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        desktop_entry,
        bridge_name,
        lambda _args: events.append("business") or {"schemaVersion": 1, "ok": True},
    )

    result = desktop_entry.main(
        [
            "--action",
            action,
            "--output",
            "json",
            "--workspace",
            str(tmp_path),
            "--scheduled-owner-token",
            "owner-token",
        ]
    )
    assert result == 0
    assert events == ["claim", "business"]
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_scheduled_desktop_shell_entry_stops_when_lock_claim_fails(monkeypatch, capsys, tmp_path):
    import core.launcher.desktop_shell as shell

    monkeypatch.setattr(shell, "_claim_scheduled_desktop_shell_helper_lock", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(desktop_entry, "_append_log", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        desktop_entry,
        "_refresh_desktop_shell_bridge",
        lambda _args: pytest.fail("refresh must not run without a successful lock claim"),
    )

    result = desktop_entry.main(
        [
            "--action",
            "refresh-desktop-shell",
            "--output",
            "json",
            "--workspace",
            str(tmp_path),
            "--scheduled-owner-token",
            "wrong-token",
        ]
    )
    assert result == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "scheduled_helper_lock_claim_failed"


def test_parse_args_accepts_launch_desktop_shell_flags():
    args = desktop_entry.parse_args(
        ["--action", "launch-desktop-shell", "--then-lifecycle", "start", "--open-workbench", "--workspace", r"C:\repo"]
    )
    assert args.action == "launch-desktop-shell"
    assert args.then_lifecycle == "start"
    assert args.open_workbench is True
    assert args.workspace == r"C:\repo"


def test_parse_args_hidden_presentation_defaults_off_and_requires_explicit_flag():
    default_args = desktop_entry.parse_args(
        ["--action", "launch-desktop-shell", "--then-lifecycle", "start"]
    )
    assert default_args.hidden_presentation is False
    hidden_args = desktop_entry.parse_args(
        ["--action", "launch-desktop-shell", "--then-lifecycle", "start", "--hidden-presentation"]
    )
    assert hidden_args.hidden_presentation is True


def test_launch_desktop_shell_action_dispatches_to_desktop_shell(monkeypatch, capsys, tmp_path):
    captured: dict[str, object] = {}
    order: list[str] = []

    def fake_launch(*, project_root, then_lifecycle, open_workbench, hidden_presentation=False, launch_request_id=""):
        order.append("launch")
        captured["project_root"] = project_root
        captured["then_lifecycle"] = then_lifecycle
        captured["open_workbench"] = open_workbench
        captured["hidden_presentation"] = hidden_presentation
        return {"schemaVersion": 1, "kind": "unpackaged", "pid": 9, "thenLifecycle": then_lifecycle, "openWorkbench": open_workbench}

    def fake_wait(workspace_root, operation, *, baseline_command_id="", **_kwargs):
        captured["settle_workspace"] = str(workspace_root)
        captured["settle_operation"] = operation
        captured["settle_baseline_command_id"] = baseline_command_id
        return {
            "operation": operation,
            "observed": "queue_settlement",
            "settled": True,
            "accepted": True,
            "ok": True,
            "commandId": "cmd_test_settled",
            "code": "",
            "message": "Main-line lifecycle command settled successfully.",
            "resultsPath": "",
        }

    monkeypatch.setattr("core.launcher.desktop_shell.launch_desktop_shell", fake_launch)
    monkeypatch.setattr(
        desktop_entry,
        "_capture_lifecycle_settlement_baseline",
        lambda _root: order.append("baseline") or {"kind": "main_line", "commandId": "cmd_before_launch"},
    )
    monkeypatch.setattr(desktop_entry, "wait_for_main_line_launch_request", fake_wait)
    result = desktop_entry.main(
        [
            "--action",
            "launch-desktop-shell",
            "--output",
            "json",
            "--then-lifecycle",
            "start",
            "--open-workbench",
            "--workspace",
            str(tmp_path),
        ]
    )
    assert result == 0
    assert captured["then_lifecycle"] == "start"
    assert captured["open_workbench"] is True
    assert captured["hidden_presentation"] is False
    assert captured["settle_operation"] == "start"
    assert captured["settle_workspace"] == str(tmp_path)
    assert captured["settle_baseline_command_id"] == "cmd_before_launch"
    assert order == ["baseline", "launch"]
    payload = json.loads(capsys.readouterr().out)
    assert payload["kind"] == "unpackaged"
    assert payload["pid"] == 9
    assert payload["ok"] is True
    assert payload["lifecycleSettlement"]["observed"] == "queue_settlement"


def test_launch_desktop_shell_bridge_forwards_hidden_presentation_flag(monkeypatch, capsys, tmp_path):
    captured: dict[str, object] = {}

    def fake_launch(*, project_root, then_lifecycle, open_workbench, hidden_presentation=False, launch_request_id=""):
        captured["hidden_presentation"] = hidden_presentation
        return {"schemaVersion": 1, "kind": "unpackaged", "pid": 9, "thenLifecycle": then_lifecycle, "openWorkbench": open_workbench}

    monkeypatch.setattr("core.launcher.desktop_shell.launch_desktop_shell", fake_launch)
    monkeypatch.setattr(
        desktop_entry,
        "_capture_lifecycle_settlement_baseline",
        lambda _root: {"kind": "main_line", "commandId": "cmd_before_launch"},
    )
    monkeypatch.setattr(
        desktop_entry,
        "wait_for_main_line_launch_request",
        lambda _root, _op, **_kwargs: {
            "operation": _op, "observed": "queue_settlement", "settled": True, "accepted": True,
            "ok": True, "commandId": "cmd_test_settled", "code": "", "message": "", "resultsPath": "",
        },
    )
    result = desktop_entry.main(
        [
            "--action",
            "launch-desktop-shell",
            "--output",
            "json",
            "--then-lifecycle",
            "start",
            "--hidden-presentation",
            "--workspace",
            str(tmp_path),
        ]
    )
    assert result == 0
    assert captured["hidden_presentation"] is True


def test_resolve_workbench_port_owner_reports_inventory_trusted_backend(monkeypatch, capsys):
    from core.runtime_manager import state_store, workbench_controller

    monkeypatch.setattr(state_store, "load_state", lambda: {"workbench": {"backendPid": 0}})
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 4321)
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: True)
    monkeypatch.setattr(
        workbench_controller, "_repo_workbench_backend_kind", lambda pid: "managed_workbench_backend"
    )
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: True)

    result = desktop_entry.main(
        [
            "--action",
            "resolve-workbench-port-owner",
            "--output",
            "json",
            "--workspace",
            ".",
            "--port",
            "8123",
        ]
    )
    assert result == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["port"] == 8123
    assert payload["pid"] == 4321
    assert payload["kind"] == "managed_workbench_backend"
    assert payload["trusted"] is True
    assert payload["listening"] is True
    assert payload["residual"] is False
    assert payload["conflict"] is False


def test_resolve_workbench_port_owner_flags_unmanaged_occupant_as_residual(monkeypatch, capsys):
    from core.runtime_manager import state_store, workbench_controller

    monkeypatch.setattr(state_store, "load_state", lambda: {"workbench": {"backendPid": 0}})
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 4321)
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: True)
    monkeypatch.setattr(workbench_controller, "_repo_workbench_backend_kind", lambda pid: "unmanaged_workbench")
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: True)

    result = desktop_entry.main(
        [
            "--action",
            "resolve-workbench-port-owner",
            "--output",
            "json",
            "--workspace",
            ".",
            "--port",
            "8123",
        ]
    )
    assert result == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["trusted"] is False
    assert payload["residual"] is True
    assert payload["conflict"] is False


def test_identified_launch_does_not_reexecute_an_unacknowledged_request(monkeypatch, capsys, tmp_path):
    launches: list[dict[str, object]] = []
    wait_kwargs: list[dict[str, object]] = []

    def fake_launch(*, project_root, then_lifecycle, open_workbench, hidden_presentation=False, launch_request_id=""):
        launches.append({"then_lifecycle": then_lifecycle})
        return {
            "schemaVersion": 1,
            "kind": "unpackaged",
            "pid": 100 + len(launches),
            "thenLifecycle": then_lifecycle,
            "openWorkbench": open_workbench,
        }

    def fake_wait(workspace_root, operation, *, baseline_command_id="", **kwargs):
        wait_kwargs.append(dict(kwargs))
        if len(wait_kwargs) == 1:
            return {
                "operation": operation,
                "observed": "intent_not_consumed",
                "settled": False,
                "accepted": False,
                "ok": False,
                "commandId": "",
                "code": "",
                "message": "Launcher 生命周期命令 restart 未被消费。",
                "resultsPath": "",
            }
        return {
            "operation": operation,
            "observed": "queue_settlement",
            "settled": True,
            "accepted": True,
            "ok": True,
            "commandId": "cmd_retry_settled",
            "code": "",
            "message": "Main-line lifecycle command settled successfully.",
            "resultsPath": "",
        }

    monkeypatch.setattr("core.launcher.desktop_shell.launch_desktop_shell", fake_launch)
    monkeypatch.setattr(desktop_entry, "wait_for_main_line_launch_request", fake_wait)

    result = desktop_entry.main(
        [
            "--action",
            "launch-desktop-shell",
            "--output",
            "json",
            "--then-lifecycle",
            "restart",
            "--workspace",
            str(tmp_path),
        ]
    )
    assert result == desktop_entry._LIFECYCLE_SETTLE_EXIT_FAILED
    assert len(launches) == 1
    payload = json.loads(capsys.readouterr().out)
    assert "settlementAttempts" not in payload
    assert payload["lifecycleSettlement"]["accepted"] is False


def test_launch_desktop_shell_does_not_retry_an_unsettled_intent(monkeypatch, capsys, tmp_path):
    launches: list[dict[str, object]] = []

    def fake_launch(*, project_root, then_lifecycle, open_workbench, hidden_presentation=False, launch_request_id=""):
        launches.append({"then_lifecycle": then_lifecycle})
        return {
            "schemaVersion": 1,
            "kind": "unpackaged",
            "pid": 200,
            "thenLifecycle": then_lifecycle,
            "openWorkbench": open_workbench,
        }

    def fake_wait(workspace_root, operation, *, baseline_command_id="", **kwargs):
        return {
            "operation": operation,
            "observed": "intent_unsettled",
            "settled": False,
            "accepted": False,
            "ok": False,
            "commandId": "cmd_still_running",
            "code": "",
            "message": "Launcher 生命周期命令 restart 在 90s 内未结算。",
            "resultsPath": "",
        }

    monkeypatch.setattr("core.launcher.desktop_shell.launch_desktop_shell", fake_launch)
    monkeypatch.setattr(desktop_entry, "wait_for_main_line_launch_request", fake_wait)

    result = desktop_entry.main(
        [
            "--action",
            "launch-desktop-shell",
            "--output",
            "json",
            "--then-lifecycle",
            "restart",
            "--workspace",
            str(tmp_path),
        ]
    )
    assert result == desktop_entry._LIFECYCLE_SETTLE_EXIT_FAILED
    assert len(launches) == 1
    payload = json.loads(capsys.readouterr().out)
    assert "settlementAttempts" not in payload
    assert payload["lifecycleSettlement"]["observed"] == "intent_unsettled"


_ACTIVE_WORK_RESTART_BLOCK_MESSAGE = "有进行中的任务，无法重启 Vibelution。请等待任务完成或先停止任务。"


def _make_settlement_runtime(monkeypatch, tmp_path):
    runtime_manager_dir = tmp_path / "runtime-manager"
    (runtime_manager_dir / "results").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(desktop_entry, "_runtime_manager_dir_for", lambda _root: runtime_manager_dir)
    return runtime_manager_dir


def _write_intent(runtime_manager_dir, *, operation, command_id):
    payload = {
        "schemaVersion": 1,
        "desiredState": "open" if operation in {"start", "restart", "rebuild-and-start"} else "closed",
        "operation": operation,
        "commandId": command_id,
        "updatedAt": "2026-08-28T18:29:31.522Z",
    }
    (runtime_manager_dir / "main_line_intent.json").write_text(
        json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def _write_settlement(runtime_manager_dir, command_id, *, accepted, code="", message=""):
    payload = {
        "schemaVersion": 1,
        "source": "electron_main",
        "commandId": command_id,
        "type": "open",
        "operation": "start",
        "accepted": accepted,
        "ok": accepted,
        "completed": accepted,
        "message": message,
    }
    if code:
        payload["code"] = code
    (runtime_manager_dir / "results" / f"{command_id}.json").write_text(
        json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def _advance_clock(clock):
    def _sleep(seconds):
        clock[0] += float(seconds)

    return _sleep


@pytest.mark.parametrize("matching_root,routes_ready,expected", [(True, True, True), (False, True, False), (True, False, False)])
def test_start_reuse_health_requires_requested_workspace(monkeypatch, tmp_path, matching_root, routes_ready, expected):
    root = tmp_path / "task"
    monkeypatch.setattr(desktop_entry, "resolve_active_project_storage_paths", lambda _: types.SimpleNamespace(runtime=tmp_path))
    monkeypatch.setattr(desktop_entry, "_read_json_object", lambda _: {"backendPort": 8123})

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return json.dumps({"workspaceRoot": str(root if matching_root else tmp_path / "main"), "routesReady": routes_ready}).encode()

    monkeypatch.setattr(desktop_entry.urllib.request, "urlopen", lambda *_args, **_kwargs: Response())
    assert desktop_entry._workbench_health_ok(root) is expected


def test_start_reuse_without_instance_port_does_not_probe_main(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop_entry, "resolve_active_project_storage_paths", lambda _: types.SimpleNamespace(runtime=tmp_path))
    monkeypatch.setattr(desktop_entry, "_read_json_object", lambda _: {})
    monkeypatch.setattr("core.runtime_manager.instances_registry.find_instance_by_project_root", lambda _: {})
    monkeypatch.setattr(desktop_entry, "_workbench_port", lambda: pytest.fail("must not fall back to main port"))
    monkeypatch.setattr(desktop_entry.urllib.request, "urlopen", lambda *_args, **_kwargs: pytest.fail("no instance port to probe"))
    assert desktop_entry._workbench_health_ok(tmp_path) is False


def test_start_reuse_health_reads_isolated_registry_port(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop_entry, "resolve_active_project_storage_paths", lambda _: types.SimpleNamespace(runtime=tmp_path))
    monkeypatch.setattr(desktop_entry, "_read_json_object", lambda _: {})
    monkeypatch.setattr("core.runtime_manager.instances_registry.find_instance_by_project_root", lambda _: {"port": 8124})
    urls = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return json.dumps({"workspaceRoot": str(tmp_path), "routesReady": True}).encode()

    monkeypatch.setattr(desktop_entry.urllib.request, "urlopen", lambda url, **_: urls.append(url) or Response())
    assert desktop_entry._workbench_health_ok(tmp_path) is True
    assert urls == ["http://127.0.0.1:8124/api/health"]


def test_capture_lifecycle_settlement_baseline_uses_branch_registry_for_a_worktree(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "core.launcher.desktop_shell.resolve_desktop_shell_launch_roots",
        lambda _root: (tmp_path / "main", tmp_path),
    )
    monkeypatch.setattr(
        desktop_entry,
        "_read_branch_instance_snapshot",
        lambda _root: {"generation": 12, "commandId": "cmd_branch"},
    )

    assert desktop_entry._capture_lifecycle_settlement_baseline(tmp_path) == {
        "kind": "branch_instance",
        "generation": 12,
        "commandId": "cmd_branch",
    }


def test_wait_for_lifecycle_settlement_reports_accepted_queue_settlement(monkeypatch, tmp_path):
    runtime_manager_dir = _make_settlement_runtime(monkeypatch, tmp_path)
    _write_intent(runtime_manager_dir, operation="start", command_id="cmd_settled_ok")
    clock = [0.0]

    def sleep_then_write_results(_seconds):
        clock[0] += 0.5
        _write_settlement(runtime_manager_dir, "cmd_settled_ok", accepted=True, message="settled successfully")

    settlement = desktop_entry.wait_for_lifecycle_settlement(
        tmp_path,
        "start",
        baseline_command_id="cmd_baseline",
        timeout_seconds=10.0,
        sleep=sleep_then_write_results,
        monotonic=lambda: clock[0],
    )

    assert settlement["observed"] == "queue_settlement"
    assert settlement["settled"] is True
    assert settlement["accepted"] is True
    assert settlement["commandId"] == "cmd_settled_ok"
    assert settlement["resultsPath"].endswith("cmd_settled_ok.json")


def test_wait_for_lifecycle_settlement_surfaces_active_work_rejection_verbatim(monkeypatch, tmp_path):
    runtime_manager_dir = _make_settlement_runtime(monkeypatch, tmp_path)
    _write_intent(runtime_manager_dir, operation="restart", command_id="cmd_blocked")
    _write_settlement(
        runtime_manager_dir,
        "cmd_blocked",
        accepted=False,
        code="active_work_blocked",
        message=_ACTIVE_WORK_RESTART_BLOCK_MESSAGE,
    )
    clock = [0.0]

    settlement = desktop_entry.wait_for_lifecycle_settlement(
        tmp_path,
        "restart",
        baseline_command_id="cmd_baseline",
        timeout_seconds=10.0,
        sleep=_advance_clock(clock),
        monotonic=lambda: clock[0],
    )

    assert settlement["observed"] == "queue_settlement"
    assert settlement["accepted"] is False
    assert settlement["code"] == "active_work_blocked"
    assert settlement["message"] == _ACTIVE_WORK_RESTART_BLOCK_MESSAGE


def test_wait_for_lifecycle_settlement_prefixes_other_rejections(monkeypatch, tmp_path):
    runtime_manager_dir = _make_settlement_runtime(monkeypatch, tmp_path)
    _write_intent(runtime_manager_dir, operation="stop", command_id="cmd_reject")
    _write_settlement(
        runtime_manager_dir,
        "cmd_reject",
        accepted=False,
        code="backend_retire_incomplete",
        message="retirement pending",
    )
    clock = [0.0]

    settlement = desktop_entry.wait_for_lifecycle_settlement(
        tmp_path,
        "stop",
        baseline_command_id="cmd_baseline",
        timeout_seconds=10.0,
        sleep=_advance_clock(clock),
        monotonic=lambda: clock[0],
    )

    assert settlement["accepted"] is False
    assert settlement["message"] == "Launcher 命令被拒绝：retirement pending"


def test_wait_for_lifecycle_settlement_fails_visibly_when_intent_not_consumed(monkeypatch, tmp_path):
    runtime_manager_dir = _make_settlement_runtime(monkeypatch, tmp_path)
    clock = [0.0]

    settlement = desktop_entry.wait_for_lifecycle_settlement(
        tmp_path,
        "start",
        baseline_command_id="cmd_baseline",
        timeout_seconds=1.0,
        sleep=_advance_clock(clock),
        monotonic=lambda: clock[0],
        health_probe=lambda: False,
    )

    assert settlement["observed"] == "intent_not_consumed"
    assert settlement["settled"] is False
    assert settlement["accepted"] is False
    assert "未被消费" in settlement["message"]
    assert str(runtime_manager_dir / "results") in settlement["message"]


def test_wait_for_lifecycle_settlement_accepts_healthy_start_reuse(monkeypatch, tmp_path):
    _make_settlement_runtime(monkeypatch, tmp_path)
    probes: list[bool] = []

    settlement = desktop_entry.wait_for_lifecycle_settlement(
        tmp_path,
        "start",
        baseline_command_id="cmd_baseline",
        timeout_seconds=10.0,
        reuse_grace_seconds=0.0,
        sleep=lambda _seconds: None,
        monotonic=time.monotonic,
        health_probe=lambda: (probes.append(True) or True),
    )

    assert settlement["observed"] == "reuse_backend_healthy"
    assert settlement["settled"] is True
    assert settlement["accepted"] is True
    assert probes == [True]


def test_wait_for_lifecycle_settlement_ignores_stale_intent_and_matches_fresh_one(monkeypatch, tmp_path):
    runtime_manager_dir = _make_settlement_runtime(monkeypatch, tmp_path)
    # A stranded intent from an earlier launch (stale updatedAt) must never be
    # mistaken for this launch's settlement.
    _write_intent(runtime_manager_dir, operation="start", command_id="cmd_stale")
    clock = [0.0]
    replaced = {"done": False}
    request_epoch = datetime(2026, 11, 3, 8, 11, tzinfo=timezone.utc).timestamp()

    def sleep_then_replace(_seconds):
        clock[0] += 0.5
        if replaced["done"]:
            return
        replaced["done"] = True
        _write_intent(runtime_manager_dir, operation="start", command_id="cmd_fresh")
        (runtime_manager_dir / "main_line_intent.json").write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "desiredState": "open",
                    "operation": "start",
                    "commandId": "cmd_fresh",
                    "updatedAt": datetime.fromtimestamp(request_epoch + 1, timezone.utc).isoformat(),
                }
            )
            + "\n",
            encoding="utf-8",
        )
        _write_settlement(runtime_manager_dir, "cmd_fresh", accepted=True, message="settled")

    settlement = desktop_entry.wait_for_lifecycle_settlement(
        tmp_path,
        "start",
        baseline_command_id="cmd_baseline",
        not_before_epoch=request_epoch,
        timeout_seconds=10.0,
        sleep=sleep_then_replace,
        monotonic=lambda: clock[0],
    )

    assert settlement["commandId"] == "cmd_fresh"
    assert settlement["accepted"] is True


def _main_request_receipt(monkeypatch, tmp_path, **overrides):
    request_id = "launch_" + "c" * 32
    path = tmp_path / "request.json"
    monkeypatch.setattr(desktop_entry, "_launch_request_receipt_path", lambda *_args: path)
    receipt = {"schemaVersion": 1, "requestId": request_id, "projectRoot": str(tmp_path),
               "operation": "restart", "status": "completed", "shellPid": 456, "accepted": True,
               "updatedAt": "2026-11-03T08:14:31Z", "commandId": "cmd_exact_request",
               "completion": {"ownerPid": 456, "commandId": "cmd_exact_request", "ready": True,
                              "readyAt": "2026-11-03T08:14:31Z"}}
    path.write_text(json.dumps({**receipt, **overrides}), encoding="utf-8")
    return request_id, path


def _wait_main_request(tmp_path, request_id, **kwargs):
    clock = [0.0]
    return desktop_entry.wait_for_main_line_launch_request(tmp_path, "restart", request_id,
        not_before_epoch=datetime(2026, 11, 3, 8, 11, tzinfo=timezone.utc).timestamp(),
        timeout_seconds=2, monotonic=lambda: clock[0], sleep=_advance_clock(clock), **kwargs)


def test_main_line_request_requires_its_exact_completed_ready_owner(monkeypatch, tmp_path):
    request_id, _path = _main_request_receipt(monkeypatch, tmp_path)
    result = _wait_main_request(tmp_path, request_id, baseline_command_id="cmd_old")
    assert result["accepted"] is True
    assert result["observed"] == "launch_request_completed"
    assert result["commandId"] == "cmd_exact_request"


@pytest.mark.parametrize("override", [
    {"status": "received"}, {"status": "dispatched"}, {"status": "handoff"},
    {"requestId": "launch_" + "d" * 32}, {"operation": "start"}, {"updatedAt": ""},
    {"updatedAt": "2026-11-03T08:10:59Z"}, {"completion": {}},
    {"completion": {"ownerPid": 123, "commandId": "cmd_exact_request", "ready": True, "readyAt": "2026-11-03T08:14:31Z"}},
    {"completion": {"ownerPid": 456, "commandId": "cmd_other", "ready": True, "readyAt": "2026-11-03T08:14:31Z"}},
    {"completion": {"ownerPid": 456, "commandId": "cmd_exact_request", "ready": False, "readyAt": "2026-11-03T08:14:31Z"}},
    {"completion": {"ownerPid": 456, "commandId": "cmd_exact_request", "ready": True, "readyAt": ""}},
])
def test_main_line_request_does_not_accept_handoff_old_or_unrelated_success(monkeypatch, tmp_path, override):
    request_id, path = _main_request_receipt(monkeypatch, tmp_path, **override)
    result = _wait_main_request(tmp_path, request_id)
    assert result["accepted"] is False
    assert result["observed"] != "intent_not_consumed"
    assert path.exists()  # Timeout cannot destroy the replacement's handoff evidence.


def test_main_line_request_rejection_is_immediate_and_keeps_original_message(monkeypatch, tmp_path):
    request_id, _path = _main_request_receipt(monkeypatch, tmp_path,
        status="failed", code="active_work_blocked", message=_ACTIVE_WORK_RESTART_BLOCK_MESSAGE)
    result = _wait_main_request(tmp_path, request_id)
    assert result["accepted"] is False
    assert result["settled"] is True
    assert result["code"] == "active_work_blocked"
    assert result["message"] == _ACTIVE_WORK_RESTART_BLOCK_MESSAGE


def test_main_line_request_rejects_baseline_command_even_with_fresh_ready(monkeypatch, tmp_path):
    request_id, _path = _main_request_receipt(monkeypatch, tmp_path)
    assert _wait_main_request(tmp_path, request_id, baseline_command_id="cmd_exact_request")["accepted"] is False


@pytest.mark.parametrize("unrelated_operation", ["start", "restart"])
def test_unacknowledged_old_owner_exits_short_window_without_accepting_global_intent(monkeypatch, tmp_path, unrelated_operation):
    runtime = _make_settlement_runtime(monkeypatch, tmp_path)
    _write_intent(runtime, operation=unrelated_operation, command_id="cmd_other_request")
    intent_path = runtime / "main_line_intent.json"
    intent = json.loads(intent_path.read_text(encoding="utf-8"))
    intent_path.write_text(json.dumps({**intent, "updatedAt": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
    _write_settlement(runtime, "cmd_other_request", accepted=True, message="An unrelated request succeeded.")
    request_id = "launch_" + "e" * 32
    monkeypatch.setattr(desktop_entry, "_launch_request_receipt_path", lambda *_args: tmp_path / "missing.json")
    clock = [0.0]
    result = desktop_entry.wait_for_main_line_launch_request(tmp_path, "restart", request_id,
        not_before_epoch=time.time() - 1, timeout_seconds=810, monotonic=lambda: clock[0], sleep=_advance_clock(clock))
    assert clock[0] == desktop_entry.MAIN_LINE_LAUNCH_ACK_TIMEOUT_SECONDS
    assert result["observed"] == "launch_request_unacknowledged"
    assert result["accepted"] is False
    assert "结果未知" in result["message"]
    assert "未重新执行" in result["message"]


def test_acknowledged_request_keeps_full_prepare_and_ready_deadline(monkeypatch, tmp_path):
    request_id, path = _main_request_receipt(monkeypatch, tmp_path)
    completed = json.loads(path.read_text(encoding="utf-8"))
    path.unlink()
    clock = [0.0]

    def prepare_then_ready(_seconds):
        clock[0] += 0.5
        if clock[0] == 10:
            path.write_text(json.dumps({**completed, "status": "received"}), encoding="utf-8")
        elif clock[0] == 60:
            path.write_text(json.dumps(completed), encoding="utf-8")

    result = desktop_entry.wait_for_main_line_launch_request(tmp_path, "restart", request_id,
        not_before_epoch=datetime(2026, 11, 3, 8, 11, tzinfo=timezone.utc).timestamp(), timeout_seconds=100,
        monotonic=lambda: clock[0], sleep=prepare_then_ready)
    assert clock[0] == 60
    assert result["observed"] == "launch_request_completed"
    assert result["accepted"] is True


def test_wait_for_branch_instance_settlement_requires_a_fresh_ready_generation(monkeypatch, tmp_path):
    snapshots = [
        {
            "generation": 4,
            "commandId": "cmd_old",
            "desiredState": "open",
            "status": "steady",
            "spawnPid": 100,
        },
        {
            "generation": 5,
            "commandId": "cmd_new",
            "desiredState": "open",
            "status": "steady",
            "spawnPid": 200,
        },
    ]
    reads = []

    def read_snapshot(_root):
        reads.append(True)
        return snapshots[min(len(reads) - 1, len(snapshots) - 1)]

    clock = [0.0]
    monkeypatch.setattr(desktop_entry, "_read_branch_instance_snapshot", read_snapshot)
    settlement = desktop_entry.wait_for_branch_instance_settlement(
        tmp_path,
        "start",
        baseline_generation=4,
        baseline_command_id="cmd_old",
        timeout_seconds=5.0,
        reuse_grace_seconds=5.0,
        sleep=_advance_clock(clock),
        monotonic=lambda: clock[0],
        health_probe=lambda: True,
    )

    assert len(reads) == 2
    assert settlement["observed"] == "instance_registry_settlement"
    assert settlement["settled"] is True
    assert settlement["accepted"] is True
    assert settlement["commandId"] == "cmd_new"


def test_wait_for_branch_instance_settlement_requires_closed_state_and_cleared_runtime_pids(
    monkeypatch, tmp_path
):
    snapshots = [
        {
            "generation": 8,
            "commandId": "cmd_stop",
            "desiredState": "closed",
            "status": "closed",
            "spawnPid": 321,
        },
        {
            "generation": 8,
            "commandId": "cmd_stop",
            "desiredState": "closed",
            "status": "closed",
            "spawnPid": 0,
            "backendPid": 0,
            "controlPid": 0,
        },
    ]
    reads = []

    def read_snapshot(_root):
        reads.append(True)
        return snapshots[min(len(reads) - 1, len(snapshots) - 1)]

    clock = [0.0]
    monkeypatch.setattr(desktop_entry, "_read_branch_instance_snapshot", read_snapshot)
    settlement = desktop_entry.wait_for_branch_instance_settlement(
        tmp_path,
        "stop",
        baseline_generation=7,
        timeout_seconds=5.0,
        sleep=_advance_clock(clock),
        monotonic=lambda: clock[0],
    )

    assert len(reads) == 2
    assert settlement["observed"] == "instance_registry_settlement"
    assert settlement["accepted"] is True
    assert settlement["commandId"] == "cmd_stop"


def test_wait_for_branch_instance_settlement_surfaces_fresh_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(
        desktop_entry,
        "_read_branch_instance_snapshot",
        lambda _root: {
            "generation": 3,
            "commandId": "cmd_failed",
            "desiredState": "open",
            "status": "failed",
            "failureMessage": "backend exited before readiness",
        },
    )
    settlement = desktop_entry.wait_for_branch_instance_settlement(
        tmp_path,
        "restart",
        baseline_generation=2,
        timeout_seconds=5.0,
        sleep=lambda _seconds: None,
        monotonic=time.monotonic,
        health_probe=lambda: pytest.fail("failed state must not probe health"),
    )

    assert settlement["observed"] == "instance_registry_settlement"
    assert settlement["settled"] is True
    assert settlement["accepted"] is False
    assert settlement["code"] == "branch_instance_failed"
    assert settlement["message"] == "backend exited before readiness"


def test_await_launch_lifecycle_settlement_routes_worktrees_to_instance_registry(monkeypatch, tmp_path):
    captured = {}

    def fake_branch_wait(workspace_root, operation, **kwargs):
        captured.update({"workspaceRoot": workspace_root, "operation": operation, **kwargs})
        return {
            "operation": operation,
            "observed": "instance_registry_settlement",
            "settled": True,
            "accepted": True,
            "ok": True,
            "commandId": "cmd_branch_new",
            "code": "",
            "message": "ready",
            "resultsPath": "",
        }

    monkeypatch.setattr(desktop_entry, "wait_for_branch_instance_settlement", fake_branch_wait)
    monkeypatch.setattr(
        desktop_entry,
        "wait_for_lifecycle_settlement",
        lambda *_args, **_kwargs: pytest.fail("worktree lifecycle must not use the main-line queue"),
    )
    payload = desktop_entry._await_launch_lifecycle_settlement(
        argparse.Namespace(workspace=str(tmp_path), lifecycle_settle_timeout=7.0),
        {"thenLifecycle": "start"},
        baseline={"kind": "branch_instance", "generation": 9, "commandId": "cmd_branch_old"},
    )

    assert payload["ok"] is True
    assert captured["workspaceRoot"] == tmp_path.resolve()
    assert captured["operation"] == "start"
    assert captured["baseline_generation"] == 9
    assert captured["baseline_command_id"] == "cmd_branch_old"
    assert captured["timeout_seconds"] == 7.0


@pytest.mark.parametrize("build_done,ready_at", [(85, 110), (540, 700), (1, None)])
def test_launch_settlement_allows_cold_preparation_before_ready_generation(monkeypatch, tmp_path, build_done, ready_at):
    clock = [0.0]
    wait = desktop_entry.wait_for_branch_instance_settlement

    def snapshot(_root):
        if clock[0] < build_done:
            return {}
        return {
            "generation": 1,
            "commandId": "cold_start",
            "desiredState": "open",
            "status": "steady" if ready_at is not None and clock[0] >= ready_at else "starting",
            "spawnPid": 200,
        }

    def observe(workspace_root, operation, **kwargs):
        return wait(
            workspace_root, operation, **kwargs,
            sleep=_advance_clock(clock), monotonic=lambda: clock[0],
            health_probe=lambda: ready_at is not None and clock[0] >= ready_at,
        )

    monkeypatch.setattr(desktop_entry, "_read_branch_instance_snapshot", snapshot)
    monkeypatch.setattr(desktop_entry, "wait_for_branch_instance_settlement", observe)
    monkeypatch.setattr(desktop_entry, "_append_log", lambda *_args, **_kwargs: None)
    args = desktop_entry.parse_args(["--workspace", str(tmp_path), "--action", "launch-desktop-shell"])
    payload = desktop_entry._await_launch_lifecycle_settlement(
        args, {"thenLifecycle": "start"}, baseline={"kind": "branch_instance", "generation": 0}
    )
    assert payload["ok"] is (ready_at is not None)
    assert payload["lifecycleSettlement"]["commandId"] == "cold_start"
    if ready_at is None:
        assert payload["lifecycleSettlement"]["observed"] == "instance_registry_unsettled"
        assert payload["lifecycleSettlement"]["settled"] is False
        assert clock[0] == desktop_entry.DEFAULT_START_LIFECYCLE_SETTLE_TIMEOUT_SECONDS
    else:
        assert clock[0] == ready_at


@pytest.mark.parametrize("kind", ["main", "branch_instance"])
@pytest.mark.parametrize("operation,budget", [
    ("start", 810.0), ("restart", 810.0), ("rebuild-and-start", 810.0),
    ("stop", 90.0), ("force-stop", 90.0),
])
def test_default_launch_settlement_budget_depends_on_operation(monkeypatch, tmp_path, kind, operation, budget):
    captured = {}

    def observe(_root, _operation, **kwargs):
        captured.update(kwargs)
        return {"accepted": True}

    monkeypatch.setattr(desktop_entry, "wait_for_branch_instance_settlement", observe)
    monkeypatch.setattr(desktop_entry, "wait_for_lifecycle_settlement", observe)
    monkeypatch.setattr(desktop_entry, "_append_log", lambda *_args, **_kwargs: None)
    args = desktop_entry.parse_args(["--workspace", str(tmp_path), "--action", "launch-desktop-shell"])
    desktop_entry._await_launch_lifecycle_settlement(
        args, {"thenLifecycle": operation}, baseline={"kind": kind, "generation": 0}
    )
    assert captured["timeout_seconds"] == budget


def test_received_preparation_failure_is_reported_before_generation(monkeypatch, tmp_path):
    clock = [0.0]
    monkeypatch.setattr(desktop_entry, "_read_branch_instance_snapshot", lambda _root: {})
    result = desktop_entry.wait_for_branch_instance_settlement(
        tmp_path, "start", timeout_seconds=810,
        sleep=_advance_clock(clock), monotonic=lambda: clock[0],
        health_probe=lambda: False,
        receipt_probe=lambda: {"status": "failed", "code": "frontend_preparation_failed",
                               "message": "Frontend preparation failed."} if clock[0] >= 2 else {"status": "received"},
    )
    assert clock[0] == 2
    assert result["observed"] == "launch_request_failed"
    assert result["code"] == "frontend_preparation_failed"
    assert result["accepted"] is False
    assert result["settled"] is True


@pytest.mark.parametrize("receipt", [{"status": "received"}, {"status": "dispatched"}])
def test_received_launch_without_ready_generation_is_unsettled_not_retryable(monkeypatch, tmp_path, receipt):
    clock = [0.0]
    monkeypatch.setattr(desktop_entry, "_read_branch_instance_snapshot", lambda _root: {})
    result = desktop_entry.wait_for_branch_instance_settlement(
        tmp_path, "start", timeout_seconds=3,
        sleep=_advance_clock(clock), monotonic=lambda: clock[0],
        health_probe=lambda: False, receipt_probe=lambda: receipt,
    )
    assert result["observed"] == "launch_request_unsettled"
    assert result["accepted"] is False
    assert result["settled"] is False


def test_bridge_reports_preparation_failure_without_relaunch_and_preserves_dedupe(monkeypatch, tmp_path):
    calls = []
    path = tmp_path / "receipt.json"
    monkeypatch.setattr(desktop_entry, "_launch_request_receipt_path", lambda *_args: path)
    monkeypatch.setattr(desktop_entry, "_capture_lifecycle_settlement_baseline", lambda _root: {"kind": "branch_instance", "generation": 0})
    monkeypatch.setattr(desktop_entry, "_read_branch_instance_snapshot", lambda _root: {})
    monkeypatch.setattr(desktop_entry, "_append_log", lambda *_args, **_kwargs: None)

    def launch(**kwargs):
        calls.append(kwargs)
        path.write_text(json.dumps({
            "schemaVersion": 1, "requestId": kwargs["launch_request_id"],
            "operation": "start", "projectRoot": str(tmp_path), "status": "failed",
            "code": "frontend_preparation_failed", "message": "Frontend preparation failed.",
        }), encoding="utf-8")
        return {"thenLifecycle": "start"}

    monkeypatch.setattr("core.launcher.desktop_shell.launch_desktop_shell", launch)
    args = desktop_entry.parse_args(["--workspace", str(tmp_path), "--action", "launch-desktop-shell", "--then-lifecycle", "start"])
    result = desktop_entry._launch_desktop_shell_bridge(args)
    assert len(calls) == 1
    assert result["ok"] is False
    assert result["lifecycleSettlement"]["code"] == "frontend_preparation_failed"
    assert path.exists()


def test_unacknowledged_branch_launch_does_not_reexecute(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(desktop_entry, "_capture_lifecycle_settlement_baseline", lambda _root: {"kind": "branch_instance", "generation": 0})
    monkeypatch.setattr(desktop_entry, "_launch_request_receipt_path", lambda *_args: tmp_path / "missing.json")
    monkeypatch.setattr(desktop_entry, "_append_log", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("core.launcher.desktop_shell.launch_desktop_shell", lambda **kwargs: calls.append(kwargs) or {"thenLifecycle": "start"})
    monkeypatch.setattr(desktop_entry, "_await_launch_lifecycle_settlement", lambda *_args, **_kwargs: {"lifecycleSettlement": {"observed": "intent_not_consumed"}})
    args = desktop_entry.parse_args(["--workspace", str(tmp_path), "--action", "launch-desktop-shell", "--then-lifecycle", "start"])
    result = desktop_entry._launch_desktop_shell_bridge(args)
    assert len(calls) == 1
    assert "settlementAttempts" not in result


@pytest.mark.parametrize("override", [
    {"requestId": "launch_" + "b" * 32}, {"operation": "stop"},
    {"projectRoot": "another-workspace"}, {"schemaVersion": 2}, {"status": "unknown"},
])
def test_launch_receipt_rejects_unrelated_or_invalid_result(monkeypatch, tmp_path, override):
    path = tmp_path / "receipt.json"
    request_id = "launch_" + "a" * 32
    monkeypatch.setattr(desktop_entry, "_launch_request_receipt_path", lambda *_args: path)
    receipt = {"schemaVersion": 1, "requestId": request_id, "projectRoot": str(tmp_path), "operation": "start", "status": "failed"}
    path.write_text(json.dumps({**receipt, **override}), encoding="utf-8")
    assert desktop_entry._read_launch_request_receipt(tmp_path, request_id, "start") == {}


def test_launch_desktop_shell_waits_for_settlement_and_reports_visible_failure(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(
        "core.launcher.desktop_shell.launch_desktop_shell",
        lambda *, project_root, then_lifecycle, open_workbench, hidden_presentation=False, launch_request_id="": {
            "schemaVersion": 1,
            "kind": "unpackaged",
            "pid": 9,
            "thenLifecycle": then_lifecycle,
            "openWorkbench": open_workbench,
        },
    )
    monkeypatch.setattr(
        desktop_entry,
        "wait_for_main_line_launch_request",
        lambda workspace_root, operation, **_kwargs: {
            "operation": operation,
            "observed": "queue_settlement",
            "settled": True,
            "accepted": False,
            "ok": False,
            "commandId": "cmd_blocked",
            "code": "active_work_blocked",
            "message": _ACTIVE_WORK_RESTART_BLOCK_MESSAGE,
            "resultsPath": "",
        },
    )
    result = desktop_entry.main(
        [
            "--action",
            "launch-desktop-shell",
            "--output",
            "json",
            "--then-lifecycle",
            "start",
            "--open-workbench",
            "--workspace",
            str(tmp_path),
        ]
    )
    assert result == desktop_entry._LIFECYCLE_SETTLE_EXIT_FAILED
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["lifecycleSettlement"]["message"] == _ACTIVE_WORK_RESTART_BLOCK_MESSAGE


def test_launch_desktop_shell_skips_settlement_wait_for_non_lifecycle_ops(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(
        "core.launcher.desktop_shell.launch_desktop_shell",
        lambda *, project_root, then_lifecycle, open_workbench, hidden_presentation=False, launch_request_id="": {
            "schemaVersion": 1,
            "kind": "unpackaged",
            "pid": 9,
            "thenLifecycle": then_lifecycle,
            "openWorkbench": open_workbench,
        },
    )

    def fail_wait(*_args, **_kwargs):
        raise AssertionError("settlement wait must not run for non-lifecycle operations")

    monkeypatch.setattr(desktop_entry, "wait_for_lifecycle_settlement", fail_wait)
    result = desktop_entry.main(
        [
            "--action",
            "launch-desktop-shell",
            "--output",
            "json",
            "--then-lifecycle",
            "open",
            "--open-workbench",
            "--workspace",
            str(tmp_path),
        ]
    )
    assert result == 0
    payload = json.loads(capsys.readouterr().out)
    assert "lifecycleSettlement" not in payload


@pytest.mark.parametrize("shell_kind", ["packaged", "unpackaged"])
def test_ensure_latest_launcher_action_dispatches_to_desktop_shell(monkeypatch, capsys, shell_kind):
    captured: dict[str, object] = {}
    payload = {
        "schemaVersion": 1,
        "ok": True,
        "electron": {"rebuilt": False, "reason": "current"},
        "frontend": {"skipped": True, "ok": True, "reason": "frontend build is current"},
    }
    phases = ["desktop", "frontend"] if shell_kind == "unpackaged" else ["frontend", "package"]
    progress_flushes = []
    original_print = builtins.print

    def capture_print(*args, **kwargs):
        if kwargs.get("file") is sys.stderr:
            progress_flushes.append(kwargs.get("flush"))
        original_print(*args, **kwargs)

    def fake_ensure(root, *, shell_kind, on_progress):
        captured["root"] = root
        captured["kind"] = shell_kind
        for phase in phases:
            on_progress(phase)
        return payload

    monkeypatch.setattr(builtins, "print", capture_print)
    monkeypatch.setattr(desktop_entry, "_append_log", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("core.launcher.desktop_shell.ensure_latest_launcher", fake_ensure)
    result = desktop_entry.main(["--action", "ensure-latest-launcher", "--output", "json", "--shell-kind", shell_kind])
    assert result == 0
    output = capsys.readouterr()
    assert len(output.out.splitlines()) == 1
    assert json.loads(output.out) == payload
    assert [json.loads(line) for line in output.err.splitlines()] == [
        {"event": "launcher-update-progress", "phase": phase} for phase in phases
    ]
    assert progress_flushes == [True] * len(phases)
    assert captured["root"] is not None
    assert captured["kind"] == shell_kind


def test_ensure_latest_launcher_failure_keeps_progress_out_of_stdout(monkeypatch, capsys):
    def fake_ensure(root, *, shell_kind, on_progress):
        on_progress("desktop")
        raise RuntimeError("desktop failed")

    monkeypatch.setattr(desktop_entry, "_append_log", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("core.launcher.desktop_shell.ensure_latest_launcher", fake_ensure)
    assert desktop_entry.main(["--action", "ensure-latest-launcher", "--output", "json"]) == 1
    output = capsys.readouterr()
    assert len(output.out.splitlines()) == 1
    assert json.loads(output.out) == {
        "schemaVersion": 1, "ok": False, "errorType": "RuntimeError", "message": "desktop failed",
    }
    assert [json.loads(line) for line in output.err.splitlines()] == [
        {"event": "launcher-update-progress", "phase": "desktop"},
    ]


def test_ensure_latest_launcher_text_mode_does_not_attach_progress_observer(monkeypatch, capsys):
    def fake_ensure(root, *, shell_kind):
        assert shell_kind == "unpackaged"
        return {"electron": {"rebuilt": False}, "frontend": {"skipped": True}}

    monkeypatch.setattr(desktop_entry, "_append_log", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("core.launcher.desktop_shell.ensure_latest_launcher", fake_ensure)
    assert desktop_entry.main(["--action", "ensure-latest-launcher"]) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert "Latest launcher ensured electronRebuilt=False frontendSkipped=True" in output.out


def test_ensure_frontend_build_action_uses_shared_release_builder(monkeypatch, tmp_path, capsys):
    captured: dict[str, object] = {}

    def fake_ensure(root):
        captured["root"] = root
        return {"skipped": False, "rebuilt": True, "buildKey": "key-1", "dist": str(tmp_path / "release-key-1")}

    monkeypatch.setattr("core.launcher.frontend_build.ensure_frontend_build", fake_ensure)
    result = desktop_entry.main(
        ["--action", "ensure-frontend-build", "--workspace", str(tmp_path), "--output", "json"]
    )

    assert result == 0
    assert captured["root"] == tmp_path.resolve()
    assert json.loads(capsys.readouterr().out) == {
        "schemaVersion": 1,
        "ok": True,
        "skipped": False,
        "rebuilt": True,
        "reason": "frontend build release published",
        "buildKey": "key-1",
        "release": str(tmp_path / "release-key-1"),
    }


def test_parse_args_accepts_state_owned_backend_pid_flag():
    args = desktop_entry.parse_args(
        ["--action", "stop-launcher", "--use-state-owned-backend-pid", "--workspace", r"C:\repo"]
    )
    assert args.action == "stop-launcher"
    assert args.use_state_owned_backend_pid is True
    assert args.workspace == r"C:\repo"


def test_launcher_control_git_current_parses_false_payload(monkeypatch):
    class FakeResponse:
        status = 200

        def read(self) -> bytes:
            return b'{"schemaVersion":1,"current":false}'

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb) -> bool:
            return False

    monkeypatch.setattr(desktop_entry.urllib.request, "urlopen", lambda *args, **kwargs: FakeResponse())
    assert desktop_entry._launcher_control_git_current(8765) is False


def test_stop_launcher_uses_state_owned_pid_when_workspace_matches(monkeypatch, capsys, tmp_path):
    bridge = _load_desktop_entry_py()
    state = {
        "sessionRole": "launcher_control_surface",
        "launcherBackendPid": 111,
        "launcherBackendLaunchPid": 111,
        "launcherBackendCreateTime": 1.0,
        "launcherBackendExecutable": r"C:\\Python\\pythonw.exe",
        "launcherBackendLaunchCreateTime": 1.0,
        "launcherBackendLaunchExecutable": r"C:\\Python\\pythonw.exe",
        "launcherBrowserWindowPid": 222,
        "launcherBrowserLaunchPid": 222,
        "launcherBrowserWindowCreateTime": 2.0,
        "launcherBrowserWindowExecutable": r"C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
        "launcherBrowserLaunchCreateTime": 2.0,
        "launcherBrowserLaunchExecutable": r"C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
        "launcherControlPort": 8765,
        "runtimeProjectRoot": str(tmp_path),
        "browserManaged": True,
    }
    terminated: list[int] = []
    saved_states: list[dict[str, object]] = []

    monkeypatch.setattr(bridge, "_append_log", lambda *args, **kwargs: None)
    monkeypatch.setattr(bridge, "_read_state", lambda: dict(state))
    monkeypatch.setattr(bridge, "_write_state", lambda next_state: saved_states.append(dict(next_state)))
    monkeypatch.setattr(bridge, "_terminate_pid", lambda pid: terminated.append(pid))
    monkeypatch.setattr(bridge, "_wait_for_launcher_control_stopped", lambda port: True)
    monkeypatch.setattr(bridge, "inspect_process_identity", lambda expected: {"status": "match", "reason": "identity_match"})

    result = bridge.main(
        [
            "--action",
            "stop-launcher",
            "--output",
            "json",
            "--use-state-owned-backend-pid",
            "--workspace",
            str(tmp_path),
        ]
    )

    assert result == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "stopped"
    assert payload["expectedBackendPid"] == 111
    assert payload["terminatedPids"] == [111, 222]
    assert terminated == [111, 222]
    assert saved_states[-1]["launcherBackendPid"] == 0


def test_stop_launcher_state_owned_pid_rejects_reused_process_identity(monkeypatch, capsys, tmp_path):
    bridge = _load_desktop_entry_py()
    state = {
        "sessionRole": "launcher_control_surface",
        "launcherBackendPid": 111,
        "launcherBackendLaunchPid": 111,
        "launcherBackendCreateTime": 1.0,
        "launcherBackendExecutable": r"C:\\Python\\pythonw.exe",
        "launcherBackendLaunchCreateTime": 1.0,
        "launcherBackendLaunchExecutable": r"C:\\Python\\pythonw.exe",
        "launcherControlPort": 8765,
        "runtimeProjectRoot": str(tmp_path),
    }
    terminated: list[int] = []

    monkeypatch.setattr(bridge, "_append_log", lambda *args, **kwargs: None)
    monkeypatch.setattr(bridge, "_read_state", lambda: dict(state))
    monkeypatch.setattr(bridge, "_write_state", lambda next_state: pytest.fail("mismatched identity must retain state"))
    monkeypatch.setattr(bridge, "_terminate_pid", lambda pid: terminated.append(pid))
    monkeypatch.setattr(
        bridge,
        "inspect_process_identity",
        lambda expected: {"status": "mismatch", "reason": "create_time_mismatch"},
    )

    result = bridge.main(
        [
            "--action",
            "stop-launcher",
            "--output",
            "json",
            "--use-state-owned-backend-pid",
            "--workspace",
            str(tmp_path),
        ]
    )

    assert result == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "skipped"
    assert payload["reason"] == "state_owned_process_identity_mismatch"
    assert terminated == []


def test_save_launcher_state_captures_pid_create_time_and_executable(monkeypatch):
    bridge = _load_desktop_entry_py()
    saved_states: list[dict[str, object]] = []

    monkeypatch.setattr(
        bridge,
        "capture_process_identity",
        lambda pid: {
            "pid": pid,
            "createTime": float(pid),
            "executable": rf"C:\\managed\\{pid}.exe",
        },
    )
    monkeypatch.setattr(bridge, "_write_state", lambda state: saved_states.append(dict(state)))

    bridge._save_launcher_state(
        {},
        port=8765,
        backend_pid=111,
        browser_pid=222,
        current_signature="sig",
        python_exe=r"C:\\Python\\python.exe",
    )

    persisted = saved_states[-1]
    assert persisted["launcherBackendCreateTime"] == 111.0
    assert persisted["launcherBackendExecutable"] == r"C:\\managed\\111.exe"
    assert persisted["launcherBackendLaunchCreateTime"] == 111.0
    assert persisted["launcherBrowserWindowCreateTime"] == 222.0
    assert persisted["launcherBrowserLaunchExecutable"] == r"C:\\managed\\222.exe"


def test_stop_launcher_state_owned_pid_skips_workspace_mismatch(monkeypatch, capsys, tmp_path):
    bridge = _load_desktop_entry_py()
    state = {
        "sessionRole": "launcher_control_surface",
        "launcherBackendPid": 111,
        "launcherBackendLaunchPid": 111,
        "launcherControlPort": 8765,
        "runtimeProjectRoot": str(tmp_path / "other"),
    }
    terminated: list[int] = []

    monkeypatch.setattr(bridge, "_append_log", lambda *args, **kwargs: None)
    monkeypatch.setattr(bridge, "_read_state", lambda: dict(state))
    monkeypatch.setattr(bridge, "_write_state", lambda next_state: pytest.fail("mismatch must not write state"))
    monkeypatch.setattr(bridge, "_terminate_pid", lambda pid: terminated.append(pid))

    result = bridge.main(
        [
            "--action",
            "stop-launcher",
            "--output",
            "json",
            "--use-state-owned-backend-pid",
            "--workspace",
            str(tmp_path),
        ]
    )

    assert result == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "skipped"
    assert payload["reason"] == "workspace_mismatch"
    assert terminated == []


def test_open_launcher_replaces_git_stale_backend_when_source_signature_matches(monkeypatch):
    bridge = _load_desktop_entry_py()
    state = {
        "sessionRole": "launcher_control_surface",
        "launcherBackendPid": 111,
        "launcherBackendLaunchPid": 111,
        "launcherBrowserWindowPid": 222,
        "launcherControlSourceSignature": "same-source-sig",
    }
    terminated: list[int] = []
    replace_logs: list[dict[str, object]] = []

    @contextlib.contextmanager
    def fake_lock():
        yield True

    def capture_log(event, **fields):
        if event == "desktop_entry_python.stale_launcher_control.replacing":
            replace_logs.append(fields)

    monkeypatch.setattr(bridge, "_append_log", capture_log)
    monkeypatch.setattr(bridge, "_single_launcher_open_lock", fake_lock)
    monkeypatch.setattr(bridge, "_read_state", lambda: dict(state))
    monkeypatch.setattr(bridge, "_write_state", lambda next_state: None)
    monkeypatch.setattr(bridge, "_source_signature", lambda: "same-source-sig")
    monkeypatch.setattr(bridge, "_launcher_control_port", lambda: 8765)
    monkeypatch.setattr(bridge, "_active_electron_desktop_session_for_workspace", lambda workspace_root: {})
    monkeypatch.setattr(bridge, "_launcher_control_git_current", lambda port: False)
    health_results = iter([True, False, False])
    monkeypatch.setattr(bridge, "_launcher_control_healthy", lambda port: next(health_results))
    monkeypatch.setattr(bridge, "_wait_for_launcher_control_stopped", lambda port: True)
    monkeypatch.setattr(bridge, "_terminate_pid", lambda pid: terminated.append(pid))
    monkeypatch.setattr(bridge, "_start_launcher_backend", lambda python_exe, port: 333)
    monkeypatch.setattr(bridge, "_open_launcher_window", lambda url: 444)
    monkeypatch.setattr(bridge, "_pid_alive", lambda pid: False)

    result = bridge.main(["--action", "launcher"])

    assert result == 0
    assert terminated == [111, 222]
    assert replace_logs[0]["reason"] == "git_freshness"


def test_open_launcher_keeps_backend_when_git_freshness_unknown_and_source_current(monkeypatch):
    bridge = _load_desktop_entry_py()
    state = {
        "sessionRole": "launcher_control_surface",
        "launcherBackendPid": 111,
        "launcherBackendLaunchPid": 111,
        "launcherBrowserWindowPid": 222,
        "launcherControlSourceSignature": "same-source-sig",
    }
    terminated: list[int] = []

    @contextlib.contextmanager
    def fake_lock():
        yield True

    monkeypatch.setattr(bridge, "_append_log", lambda *args, **kwargs: None)
    monkeypatch.setattr(bridge, "_single_launcher_open_lock", fake_lock)
    monkeypatch.setattr(bridge, "_read_state", lambda: dict(state))
    monkeypatch.setattr(bridge, "_write_state", lambda next_state: None)
    monkeypatch.setattr(bridge, "_source_signature", lambda: "same-source-sig")
    monkeypatch.setattr(bridge, "_launcher_control_port", lambda: 8765)
    monkeypatch.setattr(bridge, "_active_electron_desktop_session_for_workspace", lambda workspace_root: {})
    monkeypatch.setattr(bridge, "_launcher_control_git_current", lambda port: None)
    monkeypatch.setattr(bridge, "_launcher_control_healthy", lambda port: True)
    monkeypatch.setattr(bridge, "_terminate_pid", lambda pid: terminated.append(pid))
    monkeypatch.setattr(
        bridge,
        "_start_launcher_backend",
        lambda python_exe, port: pytest.fail("unknown freshness must not start a replacement backend"),
    )
    monkeypatch.setattr(bridge, "_open_launcher_window", lambda url: 444)
    monkeypatch.setattr(bridge, "_pid_alive", lambda pid: True)

    result = bridge.main(["--action", "launcher"])

    assert result == 0
    assert terminated == []


def test_desktop_entry_source_signature_uses_racy_cache_and_full_rehashes(monkeypatch, tmp_path):
    import hashlib

    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "PROJECT_ROOT", tmp_path)
    source = tmp_path / "core" / "launcher" / "developer_mode.py"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"bbbb")
    original_mtime = 1_700_000_000_000_000_000
    os.utime(source, ns=(original_mtime, original_mtime))
    cache_path = entry._source_digest_cache_path(tmp_path)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    entry_key = os.path.normcase(os.path.realpath(str(source)))
    stale_sha = hashlib.sha256(b"aaaa").hexdigest()
    actual_sha = hashlib.sha256(b"bbbb").hexdigest()

    def write_cache_entry(sha256: str, recorded_at_ns: int) -> None:
        cache_path.write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "entries": {
                        entry_key: {
                            "size": 4,
                            "mtime_ns": original_mtime,
                            "sha256": sha256,
                            "recorded_at_ns": recorded_at_ns,
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

    # File mtime equals the cache write timestamp: racy, so rehash catches the
    # stale digest despite matching size+mtime.
    write_cache_entry(stale_sha, original_mtime)
    racy = entry._source_signature()
    healed = json.loads(cache_path.read_text(encoding="utf-8"))
    assert healed["entries"][entry_key]["sha256"] == actual_sha

    # Outside the racy window the matching stat is reused; full=True bypasses
    # the cache and sees the real content again.
    write_cache_entry(stale_sha, original_mtime + 1_000_000)
    reused = entry._source_signature()
    assert reused != racy
    forced = entry._source_signature(full=True)
    assert forced == racy


def test_desktop_entry_source_signature_self_heals_corrupt_digest_cache(monkeypatch, tmp_path):
    entry = _load_desktop_entry_py()
    monkeypatch.setattr(entry, "PROJECT_ROOT", tmp_path)
    source = tmp_path / "core" / "launcher" / "app.py"
    source.parent.mkdir(parents=True)
    source.write_text("app = 1\n", encoding="utf-8")
    cache_path = entry._source_digest_cache_path(tmp_path)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text("{broken", encoding="utf-8")

    signature = entry._source_signature()

    assert len(signature) == 64
    healed = json.loads(cache_path.read_text(encoding="utf-8"))
    assert healed["schemaVersion"] == 1
    assert healed["entries"]
