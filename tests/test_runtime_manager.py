import http.client
import io
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.infrastructure import atomic_io
from core.launcher import desktop_session_store
from core.runtime_manager import cli as runtime_cli
from core.runtime_manager import command_queue


from core.runtime_manager import daemon
from core.runtime_manager import constants
from core.runtime_manager import evolution_store
from core.runtime_manager import process_identity
from core.runtime_manager import process_inventory
from core.runtime_manager import scene_logging
from core.runtime_manager import state_store
from core.runtime_manager import work_run_store
from core.runtime_manager import workbench_controller
from core.runtime_manager.work_run_store import WorkRunStore

pytestmark = pytest.mark.serial


@pytest.mark.parametrize(("result", "expected"), [({}, None), ({"ok": None}, None), ({"ok": "false"}, None), ({"ok": False}, False), ({"ok": True}, True)])
def test_command_result_event_preserves_unknown_operation_result(tmp_path, monkeypatch, result, expected):
    for name in ("INBOX_DIR", "PROCESSING_DIR", "RESULTS_DIR"):
        path = tmp_path / name.lower()
        path.mkdir()
        monkeypatch.setattr(command_queue, name, path)
    events_path = tmp_path / "events.jsonl"
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "clear_lifecycle_interrupt", lambda *_: None)
    monkeypatch.setattr(command_queue, "record_runtime_manager_scene_event", lambda *args, **kwargs: None)
    path = tmp_path / "command.json"
    path.write_text(json.dumps({"commandId": "contract", "type": "open_workbench"}), encoding="utf-8")
    command_queue.complete_command(path, {"commandId": "contract", "completed": True, **result})
    event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert event["payload"]["ok"] is expected


@pytest.fixture(autouse=True)
def _isolate_live_desktop_session(monkeypatch):
    """Keep unit observations independent of a concurrently running Electron shell."""

    monkeypatch.setattr(desktop_session_store, "latest_active_window_provider_projection", lambda **_kwargs: {})


@pytest.fixture(autouse=True)
def _stub_frontend_build_preflight(monkeypatch):
    """Keep open-workbench unit cases from invoking the real Node toolchain.

    The production path validates/builds the content-addressed release before
    every open.  These lifecycle tests already mock process/window behavior;
    the builder contract is covered by ``test_frontend_build.py``.
    """

    monkeypatch.setattr(
        daemon,
        "_preflight_frontend_build_for_restart",
        lambda command_id, *, force=False, project_root=None: {
            "ok": True,
            "skipped": True,
            "rebuilt": False,
            "completedSteps": [],
        },
    )


@pytest.fixture(autouse=True)
def _isolate_live_backend_freshness(monkeypatch):
    """Keep simulated open requests from restarting the real workbench."""
    monkeypatch.setattr(daemon, "_resolve_backend_freshness_for_open", lambda: {"available": False})


@pytest.fixture(autouse=True)
def _stub_live_process_inventory(monkeypatch):
    """Keep lifecycle tests off a full psutil walk of every python/node process.

    Snapshot and reconcile call that walk even when the test already replaced
    the payload. Tests that assert a specific process row replace these stubs.
    Classification tests call process_inventory directly with a fake process list.
    """

    monkeypatch.setattr(daemon, "list_repo_runtime_processes", lambda **_kwargs: [])
    monkeypatch.setattr(
        daemon,
        "residual_process_payload",
        lambda **_kwargs: {"count": 0, "items": []},
    )


def _repeat_last(items):
    values = list(items)
    iterator = iter(values)
    last = values[-1]

    def next_value():
        nonlocal last
        try:
            last = next(iterator)
        except StopIteration:
            pass
        return dict(last)

    return next_value


def _event_payload(events, event_type):
    return next(payload for current_type, payload in events if current_type == event_type)


def _patch_command_queue_events(monkeypatch, events_path):
    def append_event(event_type, payload, *, events_path=None, ensure_dirs=None, suppress_io_errors=True):
        target_path = events_path or events_path
        if target_path is None:
            target_path = events_path
        target_path.open("a", encoding="utf-8").write(
            json.dumps({"type": event_type, "payload": payload}, ensure_ascii=False) + "\n"
        )
        return ""

    monkeypatch.setattr(command_queue, "append_runtime_manager_file_event", append_event)
    monkeypatch.setattr(command_queue, "record_runtime_manager_scene_event", lambda *args, **kwargs: None)


def _patch_daemon_ownership_available(monkeypatch):
    monkeypatch.setattr(daemon, "_claim_daemon_ownership", lambda pid: True)
    monkeypatch.setattr(daemon, "_release_daemon_ownership", lambda pid: None)


def _patch_process_inventory_processes(monkeypatch, process_infos):
    """Model psutil's cheap process snapshot and later detail lookup separately."""

    class FakeProc:
        def __init__(self, info):
            self._info = dict(info)

        @property
        def info(self):
            return {key: self._info[key] for key in ("pid", "ppid", "name")}

        def as_dict(self, attrs):
            return {key: self._info.get(key) for key in attrs}

    processes = [FakeProc(info) for info in process_infos]
    by_pid = {proc.info["pid"]: proc for proc in processes}

    # The fixture supplies its own parent relationships, never the live OS table.
    monkeypatch.setattr(process_inventory.psutil, "_ppid_map", None, raising=False)

    def process_iter(attrs):
        assert attrs == ["pid", "ppid", "name"]
        return iter(processes)

    monkeypatch.setattr(process_inventory.psutil, "process_iter", process_iter)
    monkeypatch.setattr(process_inventory.psutil, "Process", lambda pid: by_pid[pid])


def test_safe_command_args_keeps_launcher_request_audit_bounded():
    args = {
        "reason": "launcher_stop_button",
        "source": "launcher_api",
        "requestAudit": {
            "operation": "stop",
            "trigger": "launcher_route_stop_button",
            "endpoint": "/api/launcher/stop",
            "refererPath": "/launcher",
            "secret": {"nested": "ignored"},
        },
        "unsafeToken": "should-not-be-logged",
    }

    safe = scene_logging.safe_command_args(args)

    assert safe["reason"] == "launcher_stop_button"
    assert safe["requestAudit"] == {
        "endpoint": "/api/launcher/stop",
        "operation": "stop",
        "refererPath": "/launcher",
        "trigger": "launcher_route_stop_button",
    }
    assert "unsafeToken" not in safe
    assert safe["argKeys"] == ["source", "unsafeToken"]


def test_open_request_ready_accepts_an_electron_managed_window():
    observation = {
        "observedState": "open",
        "backendHealthy": True,
        "backendObserved": True,
        "windowProvider": "electron",
        "windowManaged": True,
        "browserManaged": False,
        "browserWindowAlive": True,
    }

    assert daemon._open_request_ready(observation, no_browser=False) is True
    assert daemon._open_request_ready(
        {**observation, "windowManaged": False}, no_browser=False
    ) is False


def test_open_request_ready_rejects_edge_app_as_product_window():
    observation = {
        "observedState": "open",
        "backendHealthy": True,
        "backendObserved": True,
        "windowProvider": "edge_app",
        "windowManaged": True,
        "browserManaged": True,
        "browserWindowAlive": True,
        "launcherStatePresent": True,
    }

    assert daemon._open_window_ready(observation) is False
    assert daemon._open_request_ready(observation, no_browser=False) is False
    assert daemon._open_request_already_satisfied(observation, no_browser=False) is False


def test_open_request_ready_no_browser_accepts_backend_without_window():
    observation = {
        "observedState": "partial",
        "backendHealthy": True,
        "backendObserved": True,
        "windowProvider": "electron",
        "windowManaged": False,
        "browserManaged": False,
        "browserWindowAlive": False,
    }

    assert daemon._open_request_ready(observation, no_browser=True) is True
    assert daemon._open_request_ready(observation, no_browser=False) is False


def test_compose_observed_state_requires_backend_and_window_for_open():
    from core.runtime_manager.window_provider_state import compose_observed_state

    assert compose_observed_state(backend_ready=True, window_ready=True) == "open"
    assert compose_observed_state(backend_ready=True, window_ready=False) == "partial"
    assert compose_observed_state(backend_ready=False, window_ready=True) == "partial"
    assert compose_observed_state(backend_ready=False, window_ready=False) == "closed"


@pytest.fixture(autouse=True)
def _block_real_process_termination(monkeypatch, tmp_path):
    events_path = tmp_path / "runtime-manager-events.jsonl"
    monkeypatch.setattr(daemon, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(daemon, "record_runtime_manager_scene_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(command_queue, "record_runtime_manager_scene_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(daemon, "terminate_process_descendants", lambda *args, **kwargs: {"terminated": [], "remaining": []})
    monkeypatch.setattr(
        daemon,
        "terminate_unmanaged_workbench_processes",
        lambda *args, **kwargs: {"supported": True, "requested": [], "terminated": [], "remaining": []},
    )
    monkeypatch.setattr(
        daemon,
        "terminate_workbench_processes",
        lambda *args, **kwargs: {"supported": True, "requested": [], "terminated": [], "remaining": []},
    )


def test_print_status_reports_stale_runtime_manager_source(capsys):
    runtime_cli._print_status(
        {
            "daemonRunning": True,
            "managerPid": 100,
            "projectRoot": "C:/project",
            "statePath": "C:/project/.runtime/runtime-manager/state.json",
            "workbench": {
                "desiredState": "open",
                "observedState": "open",
                "phase": "steady",
                "backendPid": 200,
                "browserWindowPid": 300,
                "url": "http://127.0.0.1:8766",
            },
            "runtimeManager": {"sourceMatches": False},
        }
    )

    output = capsys.readouterr().out
    assert "source changed" in output


def test_daemon_entry_enables_user_env_fallback(monkeypatch):
    # Daemon 进程入口必须与 web_workbench.main 一样启用 HKCU 优先的 user env
    # fallback，否则 supervised run / 命令链路读到旧会话块遗留的同名 env 值。
    enabled_labels = []

    # Spy must not delegate to the real helper: setting the env flag here would
    # leak into the process environment (monkeypatch does not revert direct
    # os.environ writes) and pollute later tests.
    def spy_enable(*, context_label: str = "backend") -> None:
        enabled_labels.append(context_label)

    monkeypatch.setattr(daemon, "enable_user_env_fallback", spy_enable)

    class _StubDaemon:
        def __init__(self) -> None:
            self.run_forever_called = False

        def run_forever(self) -> None:
            self.run_forever_called = True

    stub = _StubDaemon()
    monkeypatch.setattr(daemon, "RuntimeManagerDaemon", lambda: stub)

    daemon.run_daemon()

    assert enabled_labels and "daemon" in enabled_labels[0]
    assert stub.run_forever_called is True


def test_cli_command_forwards_stop_manager(monkeypatch):
    calls = []

    monkeypatch.setattr(runtime_cli, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_cli,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by))
        or {"commandId": "cmd-stop-manager"},
    )

    exit_code = runtime_cli.main(["command", "close_workbench", "--reason", "launcher_stop", "--stop-manager"])

    assert exit_code == 0
    assert calls == [
        "ensure",
        ("close_workbench", {"reason": "launcher_stop", "stopManager": True}, "cli"),
    ]


def test_cli_command_forwards_no_browser_without_stop_manager(monkeypatch):
    calls = []

    monkeypatch.setattr(runtime_cli, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_cli,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by))
        or {"commandId": "cmd-no-browser"},
    )

    exit_code = runtime_cli.main(["command", "open_workbench", "--reason", "launcher_start", "--no-browser"])

    assert exit_code == 0
    assert calls == [
        "ensure",
        ("open_workbench", {"reason": "launcher_start", "noBrowser": True}, "cli"),
    ]


def test_cli_command_forwards_run_id(monkeypatch):
    calls = []

    monkeypatch.setattr(runtime_cli, "ensure_daemon_running", lambda: calls.append("ensure"))
    monkeypatch.setattr(
        runtime_cli,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": calls.append((command_type, args, requested_by))
        or {"commandId": "cmd-run-id"},
    )

    exit_code = runtime_cli.main(
        ["command", "restart_self_evolution_run", "--run-id", "web-self-123", "--reason", "code_update"]
    )

    assert exit_code == 0
    assert calls == [
        "ensure",
        ("restart_self_evolution_run", {"reason": "code_update", "runId": "web-self-123"}, "cli"),
    ]


def test_supervised_llm_key_env_sync_patches_stale_runtime_manager_env(monkeypatch):
    model_env = "VIBELUTION_LLM_MODEL_UNIT_SYNC_API_KEY"
    provider_env = "VIBELUTION_LLM_PROVIDER_UNIT_SYNC_API_KEY"
    canonical_env = "MIMO_API_KEY"
    alias_env = "XIAOMI_MIMO_API_KEY"
    secret = "unit-model-secret"
    canonical_secret = "unit-provider-secret"

    monkeypatch.delenv(model_env, raising=False)
    monkeypatch.setenv(provider_env, "already-present")
    monkeypatch.delenv(canonical_env, raising=False)
    monkeypatch.delenv(alias_env, raising=False)
    monkeypatch.setattr(
        daemon,
        "load_public_config",
        lambda: {
            "llm": {
                "model_library": {
                    "unit_model": {
                        "api_key_env": model_env,
                    }
                },
                "providers": {
                    "unit_xiaomi": {
                        "kind": "xiaomi",
                        "api_key_env": provider_env,
                    }
                },
            }
        },
    )
    monkeypatch.setattr(
        daemon,
        "read_persisted_user_env_var",
        lambda name: {
            model_env: secret,
            canonical_env: canonical_secret,
        }.get(name, ""),
    )

    payload = daemon._sync_llm_key_env_from_persisted_user_env(command_type="start_supervised_run")

    assert payload["ok"] is True
    assert payload["envCount"] == 4
    assert payload["alreadyPresentCount"] == 1
    assert payload["syncedCount"] == 2
    assert payload["missingCount"] == 1
    assert model_env in payload["syncedEnvNames"]
    assert canonical_env in payload["syncedEnvNames"]
    assert alias_env in payload["missingEnvNames"]
    assert daemon.os.environ[model_env] == secret
    assert daemon.os.environ[canonical_env] == canonical_secret
    assert secret not in json.dumps(payload)
    assert canonical_secret not in json.dumps(payload)


def test_shared_llm_key_env_sync_uses_public_config_without_leaking_values(monkeypatch):
    from config import llm_key_env

    model_env = "VIBELUTION_LLM_MODEL_CHAT_UNIT_API_KEY"
    provider_env = "VIBELUTION_LLM_PROVIDER_OPENAI_UNIT_API_KEY"
    nested_provider_env = "VIBELUTION_LLM_PROVIDER_NESTED_UNIT_API_KEY"
    canonical_env = "OPENAI_API_KEY"
    secret = "unit-chat-model-secret"
    nested_provider_secret = "unit-chat-nested-provider-secret"
    canonical_secret = "unit-chat-provider-secret"

    monkeypatch.delenv(model_env, raising=False)
    monkeypatch.delenv(provider_env, raising=False)
    monkeypatch.delenv(nested_provider_env, raising=False)
    monkeypatch.delenv(canonical_env, raising=False)
    monkeypatch.setattr(
        llm_key_env,
        "read_persisted_user_env_var",
        lambda name: {
            model_env: secret,
            nested_provider_env: nested_provider_secret,
            canonical_env: canonical_secret,
        }.get(name, ""),
    )

    payload = llm_key_env.sync_llm_key_env_from_persisted_user_env(
        public_config={
            "llm": {
                "model_library": {
                    "chat_unit_model": {
                        "api_key_env": model_env,
                        "provider": {
                            "kind": "openai_compatible",
                            "api_key_env": nested_provider_env,
                        },
                    }
                },
                "providers": {
                    "openai_unit": {
                        "kind": "openai",
                        "api_key_env": provider_env,
                    }
                },
            }
        },
        context="chat_turn",
    )

    assert payload["ok"] is True
    assert payload["envCount"] == 4
    assert payload["alreadyPresentCount"] == 0
    assert payload["syncedCount"] == 3
    assert payload["missingCount"] == 1
    assert model_env in payload["syncedEnvNames"]
    assert nested_provider_env in payload["syncedEnvNames"]
    assert canonical_env in payload["syncedEnvNames"]
    assert provider_env in payload["missingEnvNames"]
    assert llm_key_env.os.environ[model_env] == secret
    assert llm_key_env.os.environ[nested_provider_env] == nested_provider_secret
    assert llm_key_env.os.environ[canonical_env] == canonical_secret
    assert secret not in json.dumps(payload)
    assert nested_provider_secret not in json.dumps(payload)
    assert canonical_secret not in json.dumps(payload)


def test_start_supervised_run_syncs_llm_key_env_before_launch(monkeypatch):
    calls: list[object] = []
    monkeypatch.setattr(
        daemon,
        "_require_fresh_source_for_supervised_run",
        lambda: calls.append("fresh") or {"sourceFresh": True},
    )
    monkeypatch.setattr(
        daemon,
        "_sync_llm_key_env_from_persisted_user_env",
        lambda *, command_type: calls.append(("sync", command_type)) or {"ok": True, "syncedCount": 1},
    )
    monkeypatch.setattr(
        daemon.supervised_control_service,
        "_LOCAL_START_SUPERVISED_RUN",
        lambda payload: calls.append(("start", payload)) or {"runId": "web-supervised-unit"},
    )
    monkeypatch.setattr(
        daemon.RuntimeManagerDaemon,
        "_finish_command",
        lambda self, command_id, ok, message, result_data=None, **kwargs: {
            "commandId": command_id,
            "ok": ok,
            "message": message,
            **(result_data or {}),
        },
    )

    result = daemon.RuntimeManagerDaemon()._handle_start_supervised_run(
        command_id="cmd-unit",
        args={"payload": {"sourceKind": "bundle", "bundleName": "unit_bundle"}},
    )

    assert calls == [
        "fresh",
        ("sync", "start_supervised_run"),
        ("start", {"sourceKind": "bundle", "bundleName": "unit_bundle"}),
    ]
    assert result["ok"] is True
    assert result["llmKeyEnvSync"] == {"ok": True, "syncedCount": 1}


def test_backend_health_probe_treats_connection_reset_as_unhealthy(monkeypatch):
    def fake_open_backend_health_url(*args, **kwargs):
        raise ConnectionResetError(10054, "An existing connection was forcibly closed")

    monkeypatch.setattr(workbench_controller, "_open_backend_health_url", fake_open_backend_health_url)

    assert workbench_controller._is_backend_healthy("http://127.0.0.1:8000") is False


@pytest.mark.skipif(os.name != "nt", reason="listener precheck in _is_backend_healthy is Windows-only")
def test_backend_health_probe_skips_http_when_port_has_no_listener(monkeypatch):
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port_win32", lambda _port: 0)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda _port: False)

    def fail_if_http_attempted(*_args, **_kwargs):
        raise AssertionError("HTTP probe must not run when no listener owns the port")

    monkeypatch.setattr(workbench_controller, "_open_backend_health_url", fail_if_http_attempted)

    assert workbench_controller._is_backend_healthy("http://127.0.0.1:8000") is False


def test_backend_health_probe_treats_http_protocol_error_as_unhealthy(monkeypatch):
    def fake_open_backend_health_url(*args, **kwargs):
        raise workbench_controller.http.client.HTTPException("bad status line")

    monkeypatch.setattr(workbench_controller, "_open_backend_health_url", fake_open_backend_health_url)

    assert workbench_controller._is_backend_healthy("http://127.0.0.1:8000") is False


def test_backend_health_probe_bypasses_environment_proxies(monkeypatch):
    calls = []

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class FakeOpener:
        def open(self, url, *, timeout):
            calls.append(("open", url, timeout))
            return FakeResponse()

    def fake_build_opener(*handlers):
        calls.append(("build_opener", handlers))
        return FakeOpener()

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:7890")
    monkeypatch.setattr(workbench_controller.urllib.request, "build_opener", fake_build_opener)
    # The dead-port gate must yield to a live listener before the HTTP leg.
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port_win32", lambda _port: 32168)

    assert workbench_controller._is_backend_healthy("http://127.0.0.1:8000") is True

    assert calls[0][0] == "build_opener"
    handlers = calls[0][1]
    assert len(handlers) == 1
    assert isinstance(handlers[0], workbench_controller.urllib.request.ProxyHandler)
    assert handlers[0].proxies == {}
    assert calls[1] == ("open", "http://127.0.0.1:8000/api/health", 2.0)


def test_launcher_action_passes_runtime_manager_process_protection(monkeypatch, tmp_path):
    calls = []
    events: list[tuple[str, dict]] = []

    monkeypatch.setattr(workbench_controller, "LAUNCHER_SCRIPT_PATH", tmp_path / "launcher.ps1")
    monkeypatch.setattr(workbench_controller, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(workbench_controller, "configured_backend_port", lambda: 8000)
    monkeypatch.setattr(workbench_controller.os, "getpid", lambda: 29960)
    monkeypatch.setattr(workbench_controller.os, "getppid", lambda: 31096)
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda event_type, payload, **kwargs: events.append((event_type, payload)) or "2026-05-19T09:00:00+00:00",
    )

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            calls.append({"args": args, "kwargs": kwargs})
            stdout_handle = kwargs["stdout"]
            stderr_handle = kwargs["stderr"]
            stdout_handle.write(b"[Vibelution] ok\n")
            stderr_handle.write(b"")

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(workbench_controller.subprocess, "Popen", FakeProcess)

    result = workbench_controller.run_launcher_action("internal-stop")

    assert result.returncode == 0
    assert calls
    env = calls[0]["kwargs"]["env"]
    assert env["VIBELUTION_PROTECTED_PROCESS_IDS"] == "29960;31096"
    assert env["VIBELUTION_RUNTIME_MANAGER_INTERNAL_LAUNCHER"] == "1"
    assert [event_type for event_type, _payload in events] == [
        "launcher.action.requested",
        "launcher.action.completed",
        "launcher.action.startup_summary",
    ]
    assert events[0][1]["internalAction"] is True
    assert events[0][1]["internalLauncherEnvSet"] is True
    assert events[0][1]["protectedProcessIdsSet"] is True
    assert _event_payload(events, "launcher.action.completed")["returnCode"] == 0


def test_launcher_command_uses_python_adapter_on_posix(monkeypatch, tmp_path):
    launcher_path = tmp_path / "vibelution_launcher.py"
    monkeypatch.setattr(workbench_controller.os, "name", "posix", raising=False)
    monkeypatch.setattr(workbench_controller, "PYTHON_LAUNCHER_SCRIPT_PATH", launcher_path)
    monkeypatch.setattr(workbench_controller.sys, "executable", "/usr/bin/python3")

    args = workbench_controller._launcher_command_args("internal-start", no_browser=True)

    assert args == [
        "/usr/bin/python3",
        str(launcher_path),
        "--action",
        "internal-start",
        "--no-browser",
    ]


@pytest.mark.skipif(os.name != "nt", reason="monkeypatches os.name=nt; pathlib still dispatches PosixPath on macOS")
def test_launcher_command_uses_python_no_console_adapter_on_windows(monkeypatch, tmp_path):
    launcher_path = tmp_path / "vibelution_launcher.py"
    python_exe = tmp_path / "python.exe"
    pythonw_exe = tmp_path / "pythonw.exe"
    python_exe.write_text("console python", encoding="utf-8")
    pythonw_exe.write_text("no console python", encoding="utf-8")
    monkeypatch.setattr(workbench_controller.os, "name", "nt", raising=False)
    monkeypatch.setattr(workbench_controller, "PYTHON_LAUNCHER_SCRIPT_PATH", launcher_path)
    monkeypatch.setattr(workbench_controller.sys, "executable", str(python_exe))

    args = workbench_controller._launcher_command_args("internal-stop", no_browser=True)

    assert args == [
        str(pythonw_exe),
        str(launcher_path),
        "--action",
        "internal-stop",
        "--no-browser",
    ]


def test_focus_workbench_uses_non_destructive_internal_focus(monkeypatch):
    calls: list[dict[str, object]] = []

    def fake_run_launcher_action(action: str, *, no_browser: bool):
        calls.append({"action": action, "no_browser": no_browser})
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="focused", stderr="")

    monkeypatch.setattr(workbench_controller, "run_launcher_action", fake_run_launcher_action)

    result = workbench_controller.focus_workbench()

    assert result.returncode == 0
    assert calls == [{"action": "internal-focus", "no_browser": False}]


@pytest.mark.skipif(os.name != "nt", reason="monkeypatches os.name=nt; pathlib still dispatches PosixPath on macOS")
def test_python_launcher_adapter_prefers_pythonw_for_background_services(tmp_path, monkeypatch):
    import importlib.util

    launcher_path = constants.PROJECT_ROOT / "scripts" / "vibelution_launcher.py"
    spec = importlib.util.spec_from_file_location("vibelution_launcher_background_test", launcher_path)
    assert spec and spec.loader
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)

    scripts_dir = tmp_path / "Scripts"
    python_exe = scripts_dir / "python.exe"
    pythonw_exe = scripts_dir / "pythonw.exe"
    scripts_dir.mkdir()
    python_exe.write_text("", encoding="utf-8")
    pythonw_exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(launcher.os, "name", "nt", raising=False)

    selected = launcher._select_background_python(str(python_exe))

    assert selected["pythonExecutable"] == str(pythonw_exe.resolve())
    assert selected["sourcePythonExecutable"] == str(python_exe)
    assert selected["noConsolePythonExecutable"] == str(pythonw_exe.resolve())
    assert selected["consoleFallbackReason"] == ""
    assert selected["pythonLaunchPolicy"] == "pythonw_no_console_background_service"


def test_python_launcher_managed_edge_args_respect_windowed_config(tmp_path, monkeypatch):
    import importlib.util

    launcher_path = constants.PROJECT_ROOT / "scripts" / "vibelution_launcher.py"
    spec = importlib.util.spec_from_file_location("vibelution_launcher_window_config_test", launcher_path)
    assert spec and spec.loader
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)

    config_path = tmp_path / "config.toml"
    config_path.write_text('[workbench]\nwindow_mode = "windowed"\nwindow_size = "1280x720"\n', encoding="utf-8")
    monkeypatch.setenv("VIBELUTION_CONFIG_PATH", str(config_path))

    args = launcher._managed_edge_args("http://127.0.0.1:8000", tmp_path / "profile")

    assert "--start-fullscreen" not in args
    assert "--window-size=1280,720" in args


def test_python_launcher_preserves_launcher_control_state():
    import importlib.util

    launcher_path = constants.PROJECT_ROOT / "scripts" / "vibelution_launcher.py"
    spec = importlib.util.spec_from_file_location("vibelution_launcher_preserve_control_test", launcher_path)
    assert spec and spec.loader
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)

    preserved = launcher._preserved_launcher_control_state(
        {
            "launcherBackendPid": 101,
            "launcherBrowserWindowPid": 202,
            "backendPid": 303,
            "browserWindowPid": 404,
        }
    )

    assert preserved == {"launcherBackendPid": 101, "launcherBrowserWindowPid": 202}


def test_python_launcher_allows_lan_hosts_when_binding_wildcard(monkeypatch):
    import importlib.util

    launcher_path = constants.PROJECT_ROOT / "scripts" / "vibelution_launcher.py"
    spec = importlib.util.spec_from_file_location("vibelution_launcher_for_test", launcher_path)
    assert spec and spec.loader
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)

    monkeypatch.delenv("VIBELUTION_TRUSTED_WEB_HOSTS", raising=False)
    monkeypatch.setattr(launcher, "_local_lan_addresses", lambda: ["192.168.20.30"])

    env = launcher._backend_environment("0.0.0.0")

    assert env["VIBELUTION_TRUSTED_WEB_HOSTS"] == "192.168.20.30"


def test_python_launcher_discovers_lan_address_from_udp_route(monkeypatch):
    import importlib.util

    launcher_path = constants.PROJECT_ROOT / "scripts" / "vibelution_launcher.py"
    spec = importlib.util.spec_from_file_location("vibelution_launcher_for_udp_test", launcher_path)
    assert spec and spec.loader
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)

    class FakeSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def connect(self, _target):
            return None

        def getsockname(self):
            return ("192.168.20.30", 53124)

    monkeypatch.setattr(launcher.socket, "getaddrinfo", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(launcher.socket, "socket", lambda *_args, **_kwargs: FakeSocket())

    assert launcher._local_lan_addresses() == ["192.168.20.30"]


def test_python_launcher_rejects_unauthorized_internal_action(monkeypatch):
    import importlib.util

    launcher_path = constants.PROJECT_ROOT / "scripts" / "vibelution_launcher.py"
    spec = importlib.util.spec_from_file_location("vibelution_launcher_for_internal_auth_test", launcher_path)
    assert spec and spec.loader
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)

    monkeypatch.delenv("VIBELUTION_RUNTIME_MANAGER_INTERNAL_LAUNCHER", raising=False)

    with pytest.raises(RuntimeError, match="Runtime Manager"):
        launcher._assert_internal_action_authorized("internal-stop")

    launcher._assert_internal_action_authorized("stop")


def test_python_launcher_allows_authorized_internal_action(monkeypatch):
    import importlib.util

    launcher_path = constants.PROJECT_ROOT / "scripts" / "vibelution_launcher.py"
    spec = importlib.util.spec_from_file_location("vibelution_launcher_for_internal_allowed_test", launcher_path)
    assert spec and spec.loader
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)

    monkeypatch.setenv("VIBELUTION_RUNTIME_MANAGER_INTERNAL_LAUNCHER", "1")

    launcher._assert_internal_action_authorized("internal-restart")
    launcher._assert_internal_action_authorized("internal-focus")


def test_python_launcher_internal_focus_is_non_destructive(monkeypatch, capsys):
    import importlib.util

    launcher_path = constants.PROJECT_ROOT / "scripts" / "vibelution_launcher.py"
    spec = importlib.util.spec_from_file_location("vibelution_launcher_for_focus_test", launcher_path)
    assert spec and spec.loader
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)

    calls: list[str] = []
    monkeypatch.setenv("VIBELUTION_RUNTIME_MANAGER_INTERNAL_LAUNCHER", "1")
    monkeypatch.setattr(launcher, "_read_state", lambda: {"backendPid": 24680})
    monkeypatch.setattr(launcher, "_pid_alive", lambda pid: int(pid) == 24680)
    monkeypatch.setattr(launcher, "_backend_healthy", lambda port, host: port == 8000 and host == "127.0.0.1")
    monkeypatch.setattr(launcher, "_start_backend", lambda *_args, **_kwargs: calls.append("start") or {})
    monkeypatch.setattr(launcher, "_stop_backend", lambda: calls.append("stop") or {})

    exit_code = launcher.main(
        ["--action", "internal-focus", "--host", "127.0.0.1", "--port", "8000"],
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "already running" in captured.out
    assert calls == []


def test_python_launcher_main_rejects_unauthorized_internal_stop_before_action(monkeypatch, tmp_path, capsys):
    import importlib.util

    launcher_path = constants.PROJECT_ROOT / "scripts" / "vibelution_launcher.py"
    spec = importlib.util.spec_from_file_location("vibelution_launcher_for_internal_main_test", launcher_path)
    assert spec and spec.loader
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)

    writes: list[dict] = []
    stop_calls: list[str] = []
    monkeypatch.delenv("VIBELUTION_RUNTIME_MANAGER_INTERNAL_LAUNCHER", raising=False)
    monkeypatch.setattr(launcher, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(launcher, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(launcher, "_read_state", lambda: {})
    monkeypatch.setattr(launcher, "_write_state", lambda state: writes.append(state))
    monkeypatch.setattr(launcher, "_stop_backend", lambda: stop_calls.append("stop") or {})

    exit_code = launcher.main(["--action", "internal-stop"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "Runtime Manager" in captured.err
    assert stop_calls == []
    assert writes[-1]["phase"] == "failed"
    assert "Runtime Manager" in writes[-1]["failureMessage"]


def test_launcher_error_detail_prioritizes_stderr_over_progress_stdout():
    detail = daemon._launcher_error_detail(
        subprocess.CompletedProcess(
            args=[],
            returncode=1,
            stdout="[Vibelution] Stopping Vibelution session (runtime manager stop)...\n",
            stderr="actual failure",
        ),
        "fallback",
    )

    assert "actual failure" in detail
    assert "Launcher progress before exit" in detail
    assert "Launcher exit code: 1" in detail


def test_workbench_controller_trusts_only_launcher_marked_backend(monkeypatch):
    processes = {
        22416: process_inventory.RuntimeProcess(
            pid=22416,
            parent_pid=1,
            kind="managed_workbench_backend",
            name="pythonw.exe",
            command_line="pythonw scripts/web_workbench.py --port 8000 --no-browser --managed-by-launcher",
            cwd="C:/workspace",
            port=8000,
        ),
        49780: process_inventory.RuntimeProcess(
            pid=49780,
            parent_pid=1,
            kind="unmanaged_workbench",
            name="python.exe",
            command_line="python scripts/web_workbench.py --port 8000 --no-browser",
            cwd="C:/workspace",
            port=8000,
        ),
    }
    monkeypatch.setattr(
        workbench_controller,
        "repo_runtime_process_for_pid",
        lambda pid, *, project_root: processes.get(pid),
    )

    assert workbench_controller._pid_is_repo_workbench_backend(22416) is True
    assert workbench_controller._pid_is_repo_workbench_backend(49780) is False


def test_observe_workbench_keeps_launcher_control_surface_out_of_project_lifecycle(tmp_path, monkeypatch):
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "sessionRole": "launcher_control_surface",
                "sessionId": "launcher-session",
                "url": "http://127.0.0.1:8000",
                "backendPid": 0,
                "browserWindowPid": 0,
                "launcherBrowserWindowPid": 4500,
                "browserManaged": True,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", launcher_state_path)
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: int(pid) == 4500)
    monkeypatch.setattr(workbench_controller, "_is_browser_window_alive", lambda pid: int(pid) == 4500)
    monkeypatch.setattr(workbench_controller, "_is_backend_healthy", lambda url: False)
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 0)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: False)
    monkeypatch.setattr(workbench_controller, "_repo_workbench_backend_kind", lambda pid: "")

    snapshot = workbench_controller.observe_workbench()

    assert snapshot["sessionRole"] == "launcher_control_surface"
    assert snapshot["observedState"] == "closed"
    assert snapshot["backendHealthy"] is False
    assert snapshot["browserWindowAlive"] is False
    assert snapshot["launcherBrowserWindowAlive"] is True
    assert snapshot["frontendOrphaned"] is False


def test_observe_workbench_reclassifies_launcher_surface_with_managed_backend_as_partial(tmp_path, monkeypatch):
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"
    launcher_state_path.parent.mkdir(parents=True, exist_ok=True)
    launcher_state_path.write_text(
        json.dumps(
            {
                "sessionRole": "launcher_control_surface",
                "sessionId": "launcher-session",
                "url": "http://127.0.0.1:8000",
                "backendPid": 0,
                "browserWindowPid": 0,
                "launcherBrowserWindowPid": 4500,
                "browserManaged": True,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", launcher_state_path)
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: int(pid) in {4500, 52396})
    monkeypatch.setattr(workbench_controller, "_is_browser_window_alive", lambda pid: int(pid) == 4500)
    monkeypatch.setattr(workbench_controller, "_is_backend_healthy", lambda url: True)
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 52396)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: True)
    monkeypatch.setattr(
        workbench_controller,
        "_repo_workbench_backend_kind",
        lambda pid: "managed_workbench_backend" if int(pid) == 52396 else "",
    )

    snapshot = workbench_controller.observe_workbench()

    assert snapshot["sourceSessionRole"] == "launcher_control_surface"
    assert snapshot["sessionRole"] == "workbench"
    assert snapshot["observedState"] == "partial"
    assert snapshot["backendPid"] == 52396
    assert snapshot["backendAlive"] is True
    assert snapshot["backendObserved"] is True
    assert snapshot["backendPortOwnerTrusted"] is True
    assert snapshot["browserWindowAlive"] is False
    assert snapshot["launcherBrowserWindowAlive"] is True
    assert snapshot["lifecycleConsistency"] == "browser_missing"


def test_load_runtime_snapshot_aligns_legacy_open_session(monkeypatch):
    saved_states: list[dict] = []

    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "stateVersion": 3,
            "workbench": {
                "desiredState": "closed",
                "observedState": "closed",
                "phase": "steady",
            },
            "command": {"activeCommandId": ""},
        },
    )
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "open",
            "backendPid": 3200,
            "browserLaunchPid": 0,
            "browserWindowPid": 4500,
            "browserManaged": True,
            "sessionId": "legacy-session",
            "url": "http://127.0.0.1:8000",
        },
    )
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: False)
    monkeypatch.setattr(daemon, "load_pid", lambda: 0)
    monkeypatch.setattr(daemon, "save_state", lambda state: saved_states.append(json.loads(json.dumps(state))) or state)

    snapshot = daemon.load_runtime_snapshot()

    assert snapshot["runtimeState"] == "idle"
    assert snapshot["workbench"]["desiredState"] == "open"
    assert snapshot["workbench"]["observedState"] == "open"
    assert snapshot["workbench"]["phase"] == "steady"


def test_load_runtime_snapshot_persists_stale_running_state_as_closed(monkeypatch):
    saved_states: list[dict] = []

    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "runtimeState": "running",
            "managerPid": 9912,
            "daemonRunning": True,
            "workbench": {
                "desiredState": "open",
                "observedState": "open",
                "phase": "steady",
                "backendPid": 3200,
                "browserWindowPid": 4500,
                "backendAlive": True,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPortListening": True,
                "statusLine": "Workbench is open (backend PID=3200, window PID=4500)",
            },
            "command": {"activeCommandId": ""},
        },
    )
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "closed",
            "backendPid": 0,
            "browserLaunchPid": 0,
            "browserWindowPid": 0,
            "browserManaged": True,
            "backendAlive": False,
            "backendHealthy": False,
            "backendObserved": False,
            "backendPort": 8000,
            "backendPortListening": False,
            "backendPortOwnerPid": 0,
            "backendPortOwnerTrusted": False,
            "backendPortConflict": False,
            "browserWindowAlive": False,
            "sessionId": "",
            "url": "http://127.0.0.1:8000",
            "lifecycleConsistency": "consistent",
        },
    )
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: False)
    monkeypatch.setattr(daemon, "load_pid", lambda: 0)
    monkeypatch.setattr(daemon, "save_state", lambda state: saved_states.append(json.loads(json.dumps(state))) or state)

    snapshot = daemon.load_runtime_snapshot()

    assert snapshot["runtimeState"] == "idle"
    assert snapshot["managerPid"] == 0
    assert snapshot["daemonRunning"] is False
    assert snapshot["workbench"]["desiredState"] == "closed"
    assert snapshot["workbench"]["observedState"] == "closed"
    assert snapshot["workbench"]["backendPid"] == 0
    assert snapshot["workbench"]["browserWindowPid"] == 0
    assert snapshot["workbench"]["statusLine"] == "Workbench is closed."
    assert snapshot["lastError"] == {"scope": "", "message": "", "at": ""}
    assert saved_states
    assert saved_states[-1]["runtimeState"] == "idle"
    assert saved_states[-1]["workbench"]["observedState"] == "closed"


def test_load_runtime_snapshot_clears_completed_active_close_command(monkeypatch):
    saved_states: list[dict] = []
    events: list[tuple[str, dict]] = []

    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "runtimeState": "running",
            "managerPid": 49544,
            "daemonRunning": True,
            "workbench": {
                "desiredState": "closed",
                "observedState": "open",
                "phase": "closing",
                "backendPid": 29804,
                "browserWindowPid": 4736,
            },
            "command": {
                "activeCommandId": "cmd_20260618T020433Z_6dbd6e51",
                "activeType": "close_workbench",
                "requestedBy": "launcher_api",
                "startedAt": "2026-06-18T02:04:33+00:00",
                "stopManager": False,
            },
        },
    )
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "closed",
            "backendPid": 0,
            "browserLaunchPid": 0,
            "browserWindowPid": 0,
            "browserManaged": True,
            "backendAlive": False,
            "backendHealthy": False,
            "backendObserved": False,
            "backendPort": 8000,
            "backendPortListening": False,
            "backendPortOwnerPid": 0,
            "backendPortOwnerTrusted": False,
            "backendPortConflict": False,
            "browserWindowAlive": False,
            "sessionId": "",
            "url": "http://127.0.0.1:8000",
            "lifecycleConsistency": "consistent",
        },
    )
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: False)
    monkeypatch.setattr(daemon, "load_pid", lambda: 0)
    monkeypatch.setattr(daemon, "_command_result_is_completed", lambda command_id: command_id.startswith("cmd_"))
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "save_state", lambda state: saved_states.append(json.loads(json.dumps(state))) or state)

    snapshot = daemon.load_runtime_snapshot()

    assert snapshot["command"]["activeCommandId"] == ""
    assert snapshot["command"]["activeType"] == ""
    assert snapshot["workbench"]["desiredState"] == "closed"
    assert snapshot["workbench"]["observedState"] == "closed"
    assert snapshot["workbench"]["phase"] == "steady"
    assert saved_states
    assert saved_states[-1]["command"]["activeCommandId"] == ""
    assert (
        "command.active_completed_cleared",
        {
            "commandId": "cmd_20260618T020433Z_6dbd6e51",
            "activeType": "close_workbench",
            "requestedBy": "launcher_api",
        },
    ) in events


def test_load_runtime_snapshot_marks_missing_managed_window_as_partial(monkeypatch):
    saved_states: list[dict] = []

    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "runtimeState": "running",
            "managerPid": 9912,
            "daemonRunning": True,
            "workbench": {
                "desiredState": "open",
                "observedState": "open",
                "phase": "steady",
                "backendPid": 3200,
                "browserWindowPid": 4500,
                "backendAlive": True,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPortListening": True,
                "statusLine": "Workbench is open (backend PID=3200, window PID=4500)",
            },
            "command": {"activeCommandId": ""},
        },
    )
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "partial",
            "backendPid": 3200,
            "browserLaunchPid": 0,
            "browserWindowPid": 4500,
            "browserManaged": True,
            "backendAlive": True,
            "backendHealthy": True,
            "backendObserved": True,
            "backendPort": 8000,
            "backendPortListening": True,
            "backendPortOwnerPid": 3200,
            "backendPortOwnerTrusted": True,
            "backendPortConflict": False,
            "browserWindowAlive": False,
            "sessionId": "managed-session",
            "url": "http://127.0.0.1:8000",
            "lifecycleConsistency": "browser_missing",
        },
    )
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: True)
    monkeypatch.setattr(daemon, "load_pid", lambda: 9912)
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **kwargs: {"count": 0, "items": []})
    monkeypatch.setattr(daemon, "save_state", lambda state: saved_states.append(json.loads(json.dumps(state))) or state)

    snapshot = daemon.load_runtime_snapshot()

    workbench = snapshot["workbench"]
    assert snapshot["runtimeState"] == "running"
    assert workbench["desiredState"] == "open"
    assert workbench["observedState"] == "partial"
    assert workbench["phase"] == "steady"
    assert workbench["backendAlive"] is True
    assert workbench["browserWindowAlive"] is False
    assert workbench["lifecycleConsistency"] == "browser_missing"
    assert "window is closed" in workbench["statusLine"]
    assert saved_states
    assert saved_states[-1]["workbench"]["observedState"] == "partial"


def test_load_runtime_snapshot_preserves_failed_close_state(monkeypatch):
    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "stateVersion": 8,
            "workbench": {
                "desiredState": "closed",
                "observedState": "open",
                "phase": "failed",
                "failureMessage": "stop failed",
            },
            "command": {"activeCommandId": ""},
            "lastError": {
                "scope": "close_workbench",
                "message": "stop failed",
                "at": "2026-08-11T13:15:30+00:00",
            },
        },
    )
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "open",
            "backendPid": 3200,
            "browserLaunchPid": 0,
            "browserWindowPid": 4500,
            "browserManaged": True,
            "sessionId": "legacy-session",
            "url": "http://127.0.0.1:8000",
        },
    )
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: True)
    monkeypatch.setattr(daemon, "load_pid", lambda: 9912)

    snapshot = daemon.load_runtime_snapshot()

    assert snapshot["runtimeState"] == "running"
    assert snapshot["workbench"]["desiredState"] == "closed"
    assert snapshot["workbench"]["phase"] == "failed"
    assert snapshot["workbench"]["failureMessage"] == "stop failed"


def test_load_runtime_snapshot_clears_stale_failed_close_after_successful_reopen(monkeypatch):
    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "stateVersion": 8,
            "workbench": {
                "desiredState": "closed",
                "observedState": "open",
                "phase": "failed",
                "failureMessage": "stop failed",
            },
            "command": {"activeCommandId": ""},
            "lastError": {"scope": "", "message": "", "at": ""},
        },
    )
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "open",
            "backendPid": 3200,
            "browserLaunchPid": 0,
            "browserWindowPid": 4500,
            "browserManaged": True,
            "backendAlive": True,
            "backendHealthy": True,
            "backendObserved": True,
            "backendPort": 8000,
            "backendPortListening": True,
            "backendPortOwnerPid": 3200,
            "backendPortOwnerTrusted": True,
            "backendPortConflict": False,
            "browserWindowAlive": True,
            "windowProvider": "electron",
            "windowManaged": True,
            "sessionId": "managed-session",
            "url": "http://127.0.0.1:8000",
        },
    )
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: True)
    monkeypatch.setattr(daemon, "load_pid", lambda: 9912)
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")

    snapshot = daemon.load_runtime_snapshot()

    assert snapshot["workbench"]["desiredState"] == "open"
    assert snapshot["workbench"]["observedState"] == "open"
    assert snapshot["workbench"]["phase"] == "steady"
    assert snapshot["workbench"]["failureMessage"] == ""
    assert "Workbench is open" in snapshot["workbench"]["statusLine"]


def test_load_runtime_snapshot_keeps_lifecycle_restart_failure_while_still_open(monkeypatch):
    """Preflight can fail before close; desired==observed==open must not erase the failure."""
    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "stateVersion": 12,
            "workbench": {
                "desiredState": "open",
                "observedState": "open",
                "phase": "failed",
                "failureMessage": "Restart preflight failed before closing the workbench.\nerror TS2304",
            },
            "command": {"activeCommandId": ""},
            "lastError": {
                "scope": "restart_workbench",
                "message": "Restart preflight failed before closing the workbench.\nerror TS2304",
                "at": "2026-08-04T05:02:11+00:00",
            },
        },
    )
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "open",
            "backendPid": 4200,
            "browserLaunchPid": 0,
            "browserWindowPid": 5100,
            "browserManaged": True,
            "backendAlive": True,
            "backendHealthy": True,
            "backendObserved": True,
            "backendPort": 8002,
            "backendPortListening": True,
            "backendPortOwnerPid": 4200,
            "backendPortOwnerTrusted": True,
            "backendPortConflict": False,
            "browserWindowAlive": True,
            "windowProvider": "electron",
            "windowManaged": True,
            "sessionId": "managed-session",
            "url": "http://127.0.0.1:8002",
        },
    )
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: True)
    monkeypatch.setattr(daemon, "load_pid", lambda: 9912)
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")

    snapshot = daemon.load_runtime_snapshot()

    assert snapshot["workbench"]["phase"] == "failed"
    assert "Restart preflight failed" in snapshot["workbench"]["failureMessage"]
    assert "TS2304" in snapshot["workbench"]["failureMessage"]


def test_workbench_failure_should_stick_lifecycle_even_when_observed_matches_desired():
    state = {
        "lastError": {
            "scope": "restart_workbench",
            "message": "preflight failed",
            "at": "2026-08-04T05:02:11+00:00",
        }
    }
    assert (
        daemon._workbench_failure_should_stick(state, desired_state="open", observed_state="open") is True
    )
    assert (
        daemon._workbench_failure_should_stick(
            {"lastError": {"scope": "stop_supervised_run", "message": "x", "at": "t"}},
            desired_state="open",
            observed_state="open",
        )
        is False
    )


def test_load_runtime_snapshot_recovers_failed_non_lifecycle_error_when_observation_matches(monkeypatch):
    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "stateVersion": 9,
            "workbench": {
                "desiredState": "open",
                "observedState": "open",
                "phase": "failed",
                "failureMessage": "missing supervised run",
            },
            "command": {"activeCommandId": ""},
            "lastError": {
                "scope": "stop_supervised_run",
                "message": "missing supervised run",
                "at": "2026-05-19T08:00:00+00:00",
            },
        },
    )
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "open",
            "backendPid": 3200,
            "browserLaunchPid": 0,
            "browserWindowPid": 4500,
            "browserManaged": True,
            "sessionId": "managed-session",
            "url": "http://127.0.0.1:8000",
        },
    )
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: True)
    monkeypatch.setattr(daemon, "load_pid", lambda: 9912)
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")

    snapshot = daemon.load_runtime_snapshot()

    assert snapshot["workbench"]["phase"] == "steady"
    assert snapshot["workbench"]["failureMessage"] == ""
    assert "Workbench is open" in snapshot["workbench"]["statusLine"]


def test_handle_start_supervised_run_returns_snapshot(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    scene_events: list[tuple[str, dict]] = []
    monkeypatch.setattr(daemon, "load_state", lambda: {"command": {}, "workbench": {}})
    monkeypatch.setattr(daemon, "save_state", lambda state: state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-05-19T08:00:00+00:00")
    monkeypatch.setattr(daemon, "observe_workbench", lambda: {"observedState": "closed"})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "_disk_source_signature", lambda: "sig-current")
    monkeypatch.setattr(
        daemon,
        "record_runtime_manager_scene_event",
        lambda event_type, payload, **kwargs: scene_events.append((event_type, payload)),
    )
    monkeypatch.setattr(
        daemon,
        "_sync_llm_key_env_from_persisted_user_env",
        lambda *, command_type: {"ok": True, "commandType": command_type, "syncedCount": 0},
    )
    # Command finalization reconciles the runtime snapshot; without this stub
    # the reconcile scans real host processes and can emit
    # workbench.consistency.closed_residual_cleanup_* events on machines that
    # host unmanaged dev servers, making the expected event stream ambiguous.
    monkeypatch.setattr(
        daemon,
        "residual_process_payload",
        lambda *args, **kwargs: {"count": 0, "items": []},
    )
    monkeypatch.setattr(
        daemon.supervised_control_service,
        "_LOCAL_START_SUPERVISED_RUN",
        lambda payload: {"runId": "web-supervised-managed", "status": "queued", "payload": payload},
    )

    result = runtime_daemon._handle_start_supervised_run(
        command_id="cmd-1",
        args={"payload": {"sourceKind": "bundle", "bundleName": "managed_bundle"}},
    )

    assert result["ok"] is True
    assert result["runId"] == "web-supervised-managed"
    assert result["snapshot"]["status"] == "queued"
    assert result["sourceFreshness"]["sourceFresh"] is True
    assert result["llmKeyEnvSync"] == {"ok": True, "commandType": "start_supervised_run", "syncedCount": 0}
    assert scene_events == [
        (
            "supervised_run.preflight.source_fresh",
            {
                "processSourceSignature": "sig-current",
                "diskSourceSignature": "sig-current",
                "sourceFresh": True,
                "signaturePathsCount": len(daemon._SOURCE_SIGNATURE_PATHS),
            },
        )
    ]


def test_runtime_manager_source_signature_includes_supervised_harness_files():
    paths = set(daemon._SOURCE_SIGNATURE_PATHS)

    assert Path("scripts/evolution_harness.py") in paths
    assert Path("core/evaluation/dataset_adapters.py") in paths
    assert Path("core/evaluation/dataset_environment.py") in paths
    assert Path("core/evaluation/supervised_evolution.py") in paths
    assert Path("core/evaluation/supervised_workbench.py") in paths
    assert Path("core/evaluation/dataset_registry.py") in paths
    assert Path("core/orchestration/turn_runtime.py") in paths


def test_handle_start_supervised_run_blocks_stale_supervised_source(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    scene_events: list[tuple[str, dict]] = []
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-old")
    monkeypatch.setattr(daemon, "_disk_source_signature", lambda: "sig-new")
    monkeypatch.setattr(
        daemon,
        "record_runtime_manager_scene_event",
        lambda event_type, payload, **kwargs: scene_events.append((event_type, payload)),
    )

    def fail_if_called(payload):
        raise AssertionError("_LOCAL_START_SUPERVISED_RUN should not run with stale runtime manager source")

    monkeypatch.setattr(daemon.supervised_control_service, "_LOCAL_START_SUPERVISED_RUN", fail_if_called)

    with pytest.raises(daemon.RuntimeManagerStaleSourceError, match="源码已过期"):
        runtime_daemon._handle_start_supervised_run(
            command_id="cmd-stale",
            args={"payload": {"sourceKind": "bundle", "bundleName": "managed_bundle"}},
        )

    assert scene_events == [
        (
            "supervised_run.preflight.stale_runtime_manager_source",
            {
                "processSourceSignature": "sig-old",
                "diskSourceSignature": "sig-new",
                "sourceFresh": False,
                "signaturePathsCount": len(daemon._SOURCE_SIGNATURE_PATHS),
            },
        )
    ]


def test_runtime_manager_active_work_runs_collects_destructive_guard_sources(tmp_path, monkeypatch):
    events: list[tuple[str, dict]] = []
    store = daemon.work_run_store.WorkRunStore(root=tmp_path)
    store.persist_snapshot(
        "self_evolution_run",
        {"runId": "self-live", "runKind": "self_evolution_run", "status": "running"},
        active_run_id="self-live",
    )
    store.persist_snapshot(
        "chat_turn",
        {"runId": "chat-live", "runKind": "chat_turn", "sessionId": "session-a", "status": "running"},
        active_run_id="chat-live",
    )
    store.persist_snapshot(
        "chat_room_round",
        {"runId": "round-live", "roundId": "round-live", "runKind": "chat_room_round", "status": "running"},
        active_run_id="round-live",
    )
    store.persist_snapshot(
        "supervised_worktree_evolution_run",
        {"runId": "worktree-live", "runKind": "supervised_worktree_evolution_run", "status": "queued"},
        active_run_id="worktree-live",
    )
    monkeypatch.setattr(daemon.work_run_store, "WORK_RUNS_DIR", tmp_path)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    active = daemon._runtime_manager_active_work_runs()

    assert active == [
        {"kind": "self_evolution_run", "runId": "self-live", "status": "running", "sessionId": ""},
        {"kind": "chat_turn", "runId": "chat-live", "status": "running", "sessionId": "session-a"},
        {"kind": "chat_room_round", "runId": "round-live", "status": "running", "sessionId": ""},
        {
            "kind": "supervised_worktree_evolution_run",
            "runId": "worktree-live",
            "status": "queued",
            "sessionId": "",
        },
    ]
    assert events == []


def test_runtime_manager_active_work_runs_ignores_needs_continue_chat_turn(tmp_path, monkeypatch):
    store = daemon.work_run_store.WorkRunStore(root=tmp_path)
    store.persist_snapshot(
        "chat_turn",
        {"runId": "chat-waiting", "runKind": "chat_turn", "sessionId": "session-a", "status": "needs_continue"},
        active_run_id="chat-waiting",
    )
    monkeypatch.setattr(daemon.work_run_store, "WORK_RUNS_DIR", tmp_path)

    active = daemon._runtime_manager_active_work_runs()

    assert active == []


def test_runtime_manager_active_work_runs_fails_closed_for_missing_active_snapshot(tmp_path, monkeypatch):
    store = daemon.work_run_store.WorkRunStore(root=tmp_path)
    store.save_run_index("chat_turn", active_run_id="chat-missing", latest_run_id="chat-missing")
    monkeypatch.setattr(daemon.work_run_store, "WORK_RUNS_DIR", tmp_path)

    with pytest.raises(daemon.ActiveWorkProbeFailed) as error:
        daemon._runtime_manager_active_work_runs()

    assert error.value.source == "work_run_store:chat_turn"
    assert error.value.error_type == "MissingActiveWorkSnapshot"


def test_handle_retry_supervised_run_returns_new_snapshot(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    scene_events: list[tuple[str, dict]] = []
    monkeypatch.setattr(daemon, "load_state", lambda: {"command": {}, "workbench": {}})
    monkeypatch.setattr(daemon, "save_state", lambda state: state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-05-19T08:00:00+00:00")
    monkeypatch.setattr(daemon, "observe_workbench", lambda: {"observedState": "closed"})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "_disk_source_signature", lambda: "sig-current")
    monkeypatch.setattr(
        daemon,
        "record_runtime_manager_scene_event",
        lambda event_type, payload, **kwargs: scene_events.append((event_type, payload)),
    )
    monkeypatch.setattr(
        daemon,
        "_sync_llm_key_env_from_persisted_user_env",
        lambda *, command_type: {"ok": True, "commandType": command_type, "syncedCount": 0},
    )
    # Command finalization reconciles the runtime snapshot; without this stub
    # the reconcile scans real host processes and can emit
    # workbench.consistency.closed_residual_cleanup_* events on machines that
    # host unmanaged dev servers, making the expected event stream ambiguous.
    monkeypatch.setattr(
        daemon,
        "residual_process_payload",
        lambda *args, **kwargs: {"count": 0, "items": []},
    )
    monkeypatch.setattr(
        daemon.supervised_control_service,
        "_LOCAL_RETRY_SUPERVISED_RUN",
        lambda run_id: {"runId": "web-supervised-retry", "status": "queued", "retryOfRunId": run_id},
    )

    result = runtime_daemon._handle_retry_supervised_run(
        command_id="cmd-retry",
        args={"runId": "web-supervised-old"},
    )

    assert result["ok"] is True
    assert result["runId"] == "web-supervised-retry"
    assert result["snapshot"]["retryOfRunId"] == "web-supervised-old"
    assert result["sourceFreshness"]["sourceFresh"] is True
    assert result["llmKeyEnvSync"] == {"ok": True, "commandType": "retry_supervised_run", "syncedCount": 0}
    assert scene_events == [
        (
            "supervised_run.preflight.source_fresh",
            {
                "processSourceSignature": "sig-current",
                "diskSourceSignature": "sig-current",
                "sourceFresh": True,
                "signaturePathsCount": len(daemon._SOURCE_SIGNATURE_PATHS),
            },
        )
    ]


def test_handle_retry_supervised_run_blocks_stale_supervised_source(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    scene_events: list[tuple[str, dict]] = []
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-old")
    monkeypatch.setattr(daemon, "_disk_source_signature", lambda: "sig-new")
    monkeypatch.setattr(
        daemon,
        "record_runtime_manager_scene_event",
        lambda event_type, payload, **kwargs: scene_events.append((event_type, payload)),
    )

    def fail_if_called(run_id):
        raise AssertionError("_LOCAL_RETRY_SUPERVISED_RUN should not run with stale runtime manager source")

    monkeypatch.setattr(daemon.supervised_control_service, "_LOCAL_RETRY_SUPERVISED_RUN", fail_if_called)

    with pytest.raises(daemon.RuntimeManagerStaleSourceError, match="源码已过期"):
        runtime_daemon._handle_retry_supervised_run(
            command_id="cmd-retry-stale",
            args={"runId": "web-supervised-old"},
        )

    assert scene_events == [
        (
            "supervised_run.preflight.stale_runtime_manager_source",
            {
                "processSourceSignature": "sig-old",
                "diskSourceSignature": "sig-new",
                "sourceFresh": False,
                "signaturePathsCount": len(daemon._SOURCE_SIGNATURE_PATHS),
            },
        )
    ]


def test_run_forever_refreshes_manager_started_at(monkeypatch):
    class StopLoop(Exception):
        pass

    runtime_daemon = daemon.RuntimeManagerDaemon()
    saved_states: list[dict] = []
    timestamps = iter(["2026-05-19T08:00:00+00:00", "2026-05-19T08:00:01+00:00"])

    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    _patch_daemon_ownership_available(monkeypatch)
    monkeypatch.setattr(daemon, "recover_processing_queue", lambda: None)
    monkeypatch.setattr(daemon, "save_pid", lambda pid: None)
    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "startedAt": "2026-05-18T01:00:00+00:00",
            "command": {},
            "workbench": {},
        },
    )
    monkeypatch.setattr(daemon, "now_iso", lambda: next(timestamps))
    monkeypatch.setattr(daemon, "observe_workbench", lambda: {"observedState": "closed"})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "save_state", lambda state: saved_states.append(json.loads(json.dumps(state))) or state)

    def stop_after_startup():
        raise StopLoop()

    monkeypatch.setattr(daemon, "claim_next_command", stop_after_startup)

    with pytest.raises(StopLoop):
        runtime_daemon.run_forever()

    assert saved_states[0]["startedAt"] == "2026-05-19T08:00:00+00:00"
    assert saved_states[0]["runtimeManager"]["sourceSignature"] == "sig-current"


def test_run_forever_recovers_processing_queue_after_marking_daemon_running(monkeypatch):
    class StopLoop(Exception):
        pass

    runtime_daemon = daemon.RuntimeManagerDaemon()
    state_store = {
        "runtimeState": "stopping",
        "managerPid": 7711,
        "daemonRunning": True,
        "startedAt": "2026-06-04T09:03:15+00:00",
        "command": {
            "activeCommandId": "cmd-old-close",
            "activeType": "close_workbench",
            "requestedBy": "web_ui",
            "stopManager": True,
        },
        "workbench": {
            "desiredState": "closed",
            "observedState": "open",
            "phase": "closing",
        },
    }
    recovered_states: list[dict] = []

    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    _patch_daemon_ownership_available(monkeypatch)
    monkeypatch.setattr(daemon, "save_pid", lambda pid: None)
    monkeypatch.setattr(daemon, "load_state", lambda: json.loads(json.dumps(state_store)))
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-06-04T09:20:24+00:00")
    monkeypatch.setattr(daemon, "observe_workbench", lambda: {"observedState": "closed"})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")

    def fake_save_state(state):
        state_store.clear()
        state_store.update(json.loads(json.dumps(state)))
        return state

    def fake_recover_processing_queue():
        recovered_states.append(json.loads(json.dumps(state_store)))

    monkeypatch.setattr(daemon, "save_state", fake_save_state)
    monkeypatch.setattr(daemon, "recover_processing_queue", fake_recover_processing_queue)
    monkeypatch.setattr(daemon, "claim_next_command", lambda: (_ for _ in ()).throw(StopLoop()))
    monkeypatch.setattr(daemon, "clear_pid", lambda pid: None)

    with pytest.raises(StopLoop):
        runtime_daemon.run_forever()

    assert recovered_states
    recovered = recovered_states[0]
    assert recovered["runtimeState"] == "running"
    assert recovered["managerPid"] == runtime_daemon._pid
    assert recovered["daemonRunning"] is True
    assert recovered["workbench"]["desiredState"] == "closed"
    assert recovered["workbench"]["observedState"] == "open"
    assert recovered["workbench"]["phase"] == "closing"


def test_run_forever_claims_lifecycle_command_before_startup_reconcile(monkeypatch, tmp_path):
    class StopLoop(Exception):
        pass

    runtime_daemon = daemon.RuntimeManagerDaemon()
    events = []
    claimed = {"value": False}
    claim_calls = {"count": 0}
    command_path = tmp_path / "cmd-close.json"
    command_payload = {
        "commandId": "cmd-close",
        "type": "close_workbench",
        "requestedBy": "launcher_api",
        "args": {"reason": "launcher_stop_button"},
    }

    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    _patch_daemon_ownership_available(monkeypatch)
    monkeypatch.setattr(daemon, "save_pid", lambda pid: None)
    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "runtimeState": "idle",
            "managerPid": 0,
            "daemonRunning": False,
            "command": {},
            "workbench": {"desiredState": "closed", "observedState": "open", "phase": "closing"},
        },
    )
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-06-27T07:30:00+00:00")
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "save_state", lambda state: events.append("save_state") or state)
    monkeypatch.setattr(daemon, "recover_processing_queue", lambda: events.append("recover"))
    monkeypatch.setattr(daemon, "complete_command", lambda path, result: events.append(("complete", path, result)))
    monkeypatch.setattr(daemon, "clear_pid", lambda pid: None)

    def fake_reconcile(self, state, *, observation=None):
        if not claimed["value"]:
            raise AssertionError("startup reconcile must not run before a pending lifecycle command is claimed")
        events.append("reconcile_after_claim")
        return state

    def fake_claim_next_command():
        claim_calls["count"] += 1
        if claim_calls["count"] == 1:
            claimed["value"] = True
            events.append("claim")
            return command_path, dict(command_payload)
        if claim_calls["count"] == 2:
            return None
        raise StopLoop()

    monkeypatch.setattr(type(runtime_daemon), "_reconcile_observation", fake_reconcile)
    monkeypatch.setattr(daemon, "claim_next_command", fake_claim_next_command)
    monkeypatch.setattr(
        type(runtime_daemon),
        "_handle_command",
        lambda self, payload: events.append(("handle", payload))
        or {"commandId": payload["commandId"], "ok": True, "message": "ok"},
    )

    with pytest.raises(StopLoop):
        runtime_daemon.run_forever()

    assert "reconcile_after_claim" not in events
    assert ("handle", command_payload) in events


def test_run_forever_startup_grace_claims_command_after_first_miss(monkeypatch, tmp_path):
    class StopLoop(Exception):
        pass

    runtime_daemon = daemon.RuntimeManagerDaemon()
    events = []
    claimed = {"value": False}
    claim_calls = {"count": 0}
    command_path = tmp_path / "cmd-open.json"
    command_payload = {
        "commandId": "cmd-open",
        "type": "open_workbench",
        "requestedBy": "launcher_api",
        "args": {"reason": "launcher_start_button"},
    }

    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    _patch_daemon_ownership_available(monkeypatch)
    monkeypatch.setattr(daemon, "save_pid", lambda pid: None)
    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "runtimeState": "idle",
            "managerPid": 0,
            "daemonRunning": False,
            "command": {},
            "workbench": {"desiredState": "closed", "observedState": "closed", "phase": "steady"},
        },
    )
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-06-27T08:40:00+00:00")
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "save_state", lambda state: events.append("save_state") or state)
    monkeypatch.setattr(daemon, "recover_processing_queue", lambda: events.append("recover"))
    monkeypatch.setattr(daemon, "complete_command", lambda path, result: events.append(("complete", path, result)))
    monkeypatch.setattr(daemon, "clear_pid", lambda pid: None)
    monkeypatch.setattr(daemon.time, "sleep", lambda seconds: events.append(("sleep", seconds)))

    def fake_reconcile(self, state, *, observation=None):
        if not claimed["value"]:
            raise AssertionError("startup grace must poll for commands before startup reconcile")
        events.append("reconcile_after_claim")
        return state

    def fake_claim_next_command():
        claim_calls["count"] += 1
        if claim_calls["count"] == 1:
            events.append("initial_miss")
            return None
        if claim_calls["count"] == 2:
            claimed["value"] = True
            events.append("claim_after_miss")
            return command_path, dict(command_payload)
        raise StopLoop()

    monkeypatch.setattr(type(runtime_daemon), "_reconcile_observation", fake_reconcile)
    monkeypatch.setattr(daemon, "claim_next_command", fake_claim_next_command)
    monkeypatch.setattr(
        type(runtime_daemon),
        "_handle_command",
        lambda self, payload: events.append(("handle", payload))
        or {"commandId": payload["commandId"], "ok": True, "message": "ok"},
    )

    with pytest.raises(StopLoop):
        runtime_daemon.run_forever()

    assert "reconcile_after_claim" not in events
    assert events.index("initial_miss") < events.index("claim_after_miss")
    assert ("handle", command_payload) in events


def test_run_forever_emits_command_loop_ready_before_startup_reconcile(monkeypatch):
    class StopLoop(Exception):
        pass

    runtime_daemon = daemon.RuntimeManagerDaemon()
    order: list[str] = []

    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    _patch_daemon_ownership_available(monkeypatch)
    monkeypatch.setattr(daemon, "save_pid", lambda pid: None)
    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "runtimeState": "idle",
            "managerPid": 0,
            "daemonRunning": False,
            "command": {},
            "workbench": {"desiredState": "closed", "observedState": "open", "phase": "closing"},
        },
    )
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-06-27T08:15:00+00:00")
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "save_state", lambda state: state)
    monkeypatch.setattr(daemon, "recover_processing_queue", lambda: order.append("recover"))
    monkeypatch.setattr(daemon, "clear_pid", lambda pid: None)
    monkeypatch.setattr(daemon, "claim_next_command", lambda: order.append("claim") or (_ for _ in ()).throw(StopLoop()))

    def fake_append_event(event_type, payload):
        if event_type == "daemon.command_loop_ready":
            order.append("ready")
            assert payload["managerPid"] == runtime_daemon._pid
            assert payload["startupReconcileDeferred"] is True

    def fake_reconcile(self, state, *, observation=None):
        order.append("reconcile")
        return state

    monkeypatch.setattr(daemon, "_append_event", fake_append_event)
    monkeypatch.setattr(daemon.RuntimeManagerDaemon, "_reconcile_observation", fake_reconcile)

    with pytest.raises(StopLoop):
        runtime_daemon.run_forever()

    assert order.index("recover") < order.index("ready") < order.index("claim")
    assert "reconcile" not in order


def test_idle_reconcile_probe_collects_process_inventory_off_command_loop(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    probe_started = threading.Event()
    release_probe = threading.Event()
    observation = {"observedState": "closed", "backendPid": 0}

    def blocking_residual_process_payload(**kwargs):
        probe_started.set()
        assert release_probe.wait(timeout=2.0)
        return {"count": 0, "items": [], "projectRoot": str(kwargs["project_root"])}

    monkeypatch.setattr(daemon, "_snapshot_residual_excluded_pids", lambda *_args, **_kwargs: set())
    monkeypatch.setattr(daemon, "residual_process_payload", blocking_residual_process_payload)

    assert runtime_daemon._start_idle_reconcile_probe(observation) is True
    assert probe_started.wait(timeout=1.0)
    assert runtime_daemon._take_idle_reconcile_probe() is None

    release_probe.set()
    deadline = time.time() + 2.0
    result = None
    while result is None and time.time() < deadline:
        result = runtime_daemon._take_idle_reconcile_probe()
        time.sleep(0.01)

    assert result is not None
    assert result["observation"] == observation
    assert result["residualProcesses"]["count"] == 0


def test_idle_reconcile_probe_discards_result_after_lifecycle_command(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    probe_started = threading.Event()
    release_probe = threading.Event()

    def blocking_residual_process_payload(**_kwargs):
        probe_started.set()
        assert release_probe.wait(timeout=2.0)
        return {"count": 1, "items": [{"pid": 1234}]}

    monkeypatch.setattr(daemon, "_snapshot_residual_excluded_pids", lambda *_args, **_kwargs: set())
    monkeypatch.setattr(daemon, "residual_process_payload", blocking_residual_process_payload)

    assert runtime_daemon._start_idle_reconcile_probe({"observedState": "closed"}) is True
    assert probe_started.wait(timeout=1.0)
    runtime_daemon._invalidate_idle_reconcile_probe()
    release_probe.set()

    deadline = time.time() + 2.0
    while runtime_daemon._idle_reconcile_probe_running() and time.time() < deadline:
        time.sleep(0.01)

    assert runtime_daemon._take_idle_reconcile_probe() is None


def test_idle_reconcile_probe_recovers_missing_browser_off_command_loop(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    full_probe_started = threading.Event()
    release_full_probe = threading.Event()
    calls: list[bool] = []

    def fake_observe_workbench(*, recover_browser_window=True):
        calls.append(recover_browser_window)
        if not recover_browser_window:
            return {"observedState": "partial", "lifecycleConsistency": "browser_missing"}
        full_probe_started.set()
        assert release_full_probe.wait(timeout=2.0)
        return {"observedState": "open", "lifecycleConsistency": "consistent", "browserWindowAlive": True}

    monkeypatch.setattr(daemon, "observe_workbench", fake_observe_workbench)
    monkeypatch.setattr(daemon, "_snapshot_residual_excluded_pids", lambda *_args, **_kwargs: set())
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **_kwargs: {"count": 0, "items": []})

    observation = runtime_daemon._idle_reconcile_observation()
    assert calls == [False]
    assert runtime_daemon._start_idle_reconcile_probe(observation) is True
    assert full_probe_started.wait(timeout=1.0)
    assert runtime_daemon._take_idle_reconcile_probe() is None

    release_full_probe.set()
    deadline = time.time() + 2.0
    result = None
    while result is None and time.time() < deadline:
        result = runtime_daemon._take_idle_reconcile_probe()
        time.sleep(0.01)

    assert calls == [False, True]
    assert result is not None
    assert result["observation"]["lifecycleConsistency"] == "consistent"


def test_run_forever_claims_command_while_idle_process_probe_is_running(monkeypatch, tmp_path):
    class StopLoop(Exception):
        pass

    runtime_daemon = daemon.RuntimeManagerDaemon()
    probe_started = threading.Event()
    release_probe = threading.Event()
    events: list[object] = []
    claim_calls = {"count": 0}
    command_path = tmp_path / "cmd-open.json"
    command_payload = {
        "commandId": "cmd-open",
        "type": "open_workbench",
        "requestedBy": "launcher_api",
        "args": {},
    }

    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    _patch_daemon_ownership_available(monkeypatch)
    monkeypatch.setattr(daemon, "load_state", lambda: {"command": {}, "workbench": {}})
    monkeypatch.setattr(daemon, "save_state", lambda state: state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-08-13T02:00:00+00:00")
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "recover_processing_queue", lambda: None)
    monkeypatch.setattr(daemon, "clear_pid", lambda _pid: None)
    monkeypatch.setattr(daemon, "enforce_runtime_scene_retention_on_startup", dict)
    monkeypatch.setattr(daemon, "_append_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(runtime_daemon, "_claim_startup_grace_command", lambda: None)
    monkeypatch.setattr(runtime_daemon, "_idle_reconcile_observation", lambda: {"observedState": "closed"})
    monkeypatch.setattr(daemon, "_snapshot_residual_excluded_pids", lambda *_args, **_kwargs: set())
    monkeypatch.setattr(daemon.time, "sleep", lambda _seconds: None)

    def blocking_residual_process_payload(**_kwargs):
        probe_started.set()
        assert release_probe.wait(timeout=2.0)
        return {"count": 0, "items": []}

    def fake_claim_next_command():
        claim_calls["count"] += 1
        if claim_calls["count"] == 1:
            return None
        if claim_calls["count"] == 2:
            assert probe_started.wait(timeout=1.0)
            events.append("command_claimed_while_probe_running")
            return command_path, command_payload
        raise StopLoop()

    monkeypatch.setattr(daemon, "residual_process_payload", blocking_residual_process_payload)
    monkeypatch.setattr(daemon, "claim_next_command", fake_claim_next_command)
    monkeypatch.setattr(
        runtime_daemon,
        "_process_claimed_command",
        lambda path, payload: events.append((path, payload, runtime_daemon._idle_reconcile_probe_running())) or False,
    )

    try:
        with pytest.raises(StopLoop):
            runtime_daemon.run_forever()
    finally:
        release_probe.set()

    assert events[0] == "command_claimed_while_probe_running"
    assert events[1] == (command_path, command_payload, True)


def test_daemon_unexpected_exit_marks_manager_not_running(monkeypatch):
    saved_states: list[dict] = []

    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "runtimeState": "running",
            "managerPid": 9912,
            "daemonRunning": True,
            "command": {"activeCommandId": ""},
            "workbench": {"desiredState": "open", "observedState": "open", "phase": "steady"},
        },
    )
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-05-24T08:00:00+00:00")
    monkeypatch.setattr(daemon, "save_state", lambda state: saved_states.append(json.loads(json.dumps(state))) or state)

    daemon._mark_daemon_not_running_after_exit(manager_pid=9912)

    assert saved_states[-1]["runtimeState"] == "idle"
    assert saved_states[-1]["managerPid"] == 0
    assert saved_states[-1]["daemonRunning"] is False
    assert saved_states[-1]["lastStoppedAt"] == "2026-05-24T08:00:00+00:00"
    assert saved_states[-1]["lastStoppedManagerPid"] == 9912


def test_daemon_unexpected_exit_does_not_overwrite_newer_manager(monkeypatch):
    saved_states: list[dict] = []

    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "runtimeState": "running",
            "managerPid": 2000,
            "daemonRunning": True,
            "command": {},
            "workbench": {},
        },
    )
    monkeypatch.setattr(daemon, "save_state", lambda state: saved_states.append(state) or state)

    daemon._mark_daemon_not_running_after_exit(manager_pid=9912)

    assert saved_states == []


def test_run_forever_cleans_descendants_before_completing_stop_daemon(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    order: list[str] = []

    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    _patch_daemon_ownership_available(monkeypatch)
    monkeypatch.setattr(daemon, "recover_processing_queue", lambda: None)
    monkeypatch.setattr(daemon, "save_pid", lambda pid: None)
    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "startedAt": "2026-05-18T01:00:00+00:00",
            "command": {},
            "workbench": {},
        },
    )
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-05-19T08:00:00+00:00")
    monkeypatch.setattr(daemon, "observe_workbench", lambda: {"observedState": "closed"})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "save_state", lambda state: state)

    commands = iter(
        [
            (
                "cmd-path",
                {
                    "commandId": "cmd-stop",
                    "type": "close_workbench",
                    "requestedBy": "test",
                    "args": {"stopManager": True},
                },
            )
        ]
    )
    monkeypatch.setattr(daemon, "claim_next_command", lambda: next(commands))
    monkeypatch.setattr(
        runtime_daemon,
        "_handle_command",
        lambda payload: {
            "commandId": payload["commandId"],
            "accepted": True,
            "completed": True,
            "ok": True,
            "message": "closed",
            "stopDaemon": True,
        },
    )
    monkeypatch.setattr(
        daemon,
        "_prepare_daemon_shutdown",
        lambda: order.append("cleanup") or {"closedEvolutionRuns": [], "descendantCleanup": {"terminated": [991]}},
    )
    monkeypatch.setattr(
        daemon,
        "complete_command",
        lambda path, result: order.append(f"complete:{result['descendantCleanup']['terminated'][0]}"),
    )
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: order.append(event_type))
    monkeypatch.setattr(daemon, "clear_pid", lambda pid: order.append("clear_pid"))
    def fake_exit(code: int = 0):
        order.append(f"exit:{code}")
        raise SystemExit(code)

    monkeypatch.setattr(daemon, "_exit_current_process", fake_exit)

    with pytest.raises(SystemExit) as exit_info:
        runtime_daemon.run_forever()

    assert "cleanup" in order
    assert "daemon.stopped" in order
    assert "complete:991" in order
    assert order.index("cleanup") < order.index("complete:991")
    assert order.index("daemon.stopped") < order.index("complete:991")
    assert order[-3:] == ["clear_pid", "exit:0", "clear_pid"]
    assert exit_info.value.code == 0


def test_run_forever_marks_runtime_stopping_then_finalizes_idle_before_exit(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    saved_states: list[dict] = []
    loaded_state = {
        "runtimeState": "running",
        "startedAt": "2026-05-18T01:00:00+00:00",
        "command": {},
        "workbench": {},
    }

    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    _patch_daemon_ownership_available(monkeypatch)
    monkeypatch.setattr(daemon, "recover_processing_queue", lambda: None)
    monkeypatch.setattr(daemon, "save_pid", lambda pid: None)
    monkeypatch.setattr(daemon, "load_state", lambda: json.loads(json.dumps(loaded_state)))
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-05-19T08:00:00+00:00")
    monkeypatch.setattr(daemon, "observe_workbench", lambda: {"observedState": "closed"})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")

    def fake_save_state(state):
        loaded_state.clear()
        loaded_state.update(json.loads(json.dumps(state)))
        saved_states.append(json.loads(json.dumps(state)))
        return state

    monkeypatch.setattr(daemon, "save_state", fake_save_state)
    monkeypatch.setattr(
        daemon,
        "claim_next_command",
        lambda: (
            "cmd-path",
            {
                "commandId": "cmd-stop",
                "type": "close_workbench",
                "requestedBy": "test",
                "args": {"stopManager": True},
            },
        ),
    )
    monkeypatch.setattr(
        runtime_daemon,
        "_handle_command",
        lambda payload: {
            "commandId": payload["commandId"],
            "accepted": True,
            "completed": True,
            "ok": True,
            "message": "closed",
            "stopDaemon": True,
        },
    )
    monkeypatch.setattr(daemon, "_prepare_daemon_shutdown", lambda: {"closedEvolutionRuns": [], "descendantCleanup": {}})
    monkeypatch.setattr(daemon, "complete_command", lambda path, result: None)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: None)
    monkeypatch.setattr(daemon, "clear_pid", lambda pid: None)

    def fake_exit(code: int = 0):
        raise SystemExit(code)

    monkeypatch.setattr(daemon, "_exit_current_process", fake_exit)

    with pytest.raises(SystemExit):
        runtime_daemon.run_forever()

    assert any(state.get("runtimeState") == "stopping" for state in saved_states)
    assert saved_states[-1]["runtimeState"] == "idle"
    assert saved_states[-1]["managerPid"] == 0
    assert saved_states[-1]["daemonRunning"] is False
    assert saved_states[-1]["lastStoppedManagerPid"] == runtime_daemon._pid
    assert saved_states[-1]["workbench"]["desiredState"] == "closed"
    assert saved_states[-1]["workbench"]["observedState"] == "closed"
    assert saved_states[-1]["workbench"]["phase"] == "steady"


def test_exit_current_process_raises_instead_of_killing_pytest_process():
    """回归守卫：pytest 进程内的 daemon 退出必须显式抛 SystemExit。

    修复前是 os._exit 静默杀掉 pytest/xdist worker 且不留崩溃记录，整套
    测试随控制器死等已死节点悬挂到死。
    """
    with pytest.raises(SystemExit) as exit_info:
        daemon._exit_current_process(3)

    assert exit_info.value.code == 3


def test_reconcile_observation_keeps_daemon_running_true_and_preserves_stopping(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()

    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "closed",
            "backendPid": 0,
            "browserLaunchPid": 0,
            "browserWindowPid": 0,
            "backendAlive": False,
            "backendHealthy": False,
            "backendObserved": False,
            "backendPort": 8000,
            "backendPortListening": False,
            "backendPortOwnerPid": 0,
            "backendPortOwnerTrusted": False,
            "backendPortConflict": False,
            "browserWindowAlive": False,
            "browserManaged": True,
            "sessionId": "",
            "url": "http://127.0.0.1:8000",
        },
    )
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **kwargs: {"count": 0, "items": []})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")

    state = runtime_daemon._reconcile_observation(
        {
            "runtimeState": "stopping",
            "daemonRunning": False,
            "command": {},
            "workbench": {"desiredState": "closed", "observedState": "closed", "phase": "steady"},
        }
    )

    assert state["runtimeState"] == "stopping"
    assert state["daemonRunning"] is True
    assert state["managerPid"] == runtime_daemon._pid


def test_reconcile_observation_clears_stale_failed_close_after_successful_reopen(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()

    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "open",
            "backendPid": 3200,
            "browserLaunchPid": 4500,
            "browserWindowPid": 4500,
            "backendAlive": True,
            "backendHealthy": True,
            "backendObserved": True,
            "backendPort": 8000,
            "backendPortListening": True,
            "backendPortOwnerPid": 3200,
            "backendPortOwnerTrusted": True,
            "backendPortConflict": False,
            "browserWindowAlive": True,
            "windowProvider": "electron",
            "windowManaged": True,
            "browserManaged": True,
            "sessionId": "managed-session",
            "url": "http://127.0.0.1:8000",
            "lifecycleConsistency": "consistent",
        },
    )
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **kwargs: {"count": 0, "items": []})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")

    state = runtime_daemon._reconcile_observation(
        {
            "runtimeState": "running",
            "daemonRunning": True,
            "command": {"activeCommandId": ""},
            "lastError": {"scope": "", "message": "", "at": ""},
            "workbench": {
                "desiredState": "closed",
                "observedState": "open",
                "phase": "failed",
                "failureMessage": "stop failed",
            },
        }
    )

    workbench = state["workbench"]
    assert workbench["desiredState"] == "open"
    assert workbench["observedState"] == "open"
    assert workbench["phase"] == "steady"
    assert workbench["failureMessage"] == ""
    assert "Workbench is open" in workbench["statusLine"]


def test_reconcile_observation_cleans_up_orphaned_browser(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    events: list[tuple[str, dict]] = []
    observations = _repeat_last(
        [
            {
                "observedState": "open",
                "backendPid": 0,
                "browserLaunchPid": 12132,
                "browserWindowPid": 12132,
                "backendAlive": False,
                "backendHealthy": False,
                "backendObserved": False,
                "backendPort": 8000,
                "backendPortListening": False,
                "backendPortOwnerPid": 0,
                "backendPortOwnerTrusted": False,
                "backendPortConflict": False,
                "browserWindowAlive": True,
                "windowProvider": "electron",
                "windowManaged": True,
                "browserManaged": True,
                "backendMissing": True,
                "frontendOrphaned": True,
                "lifecycleConsistency": "orphaned_browser",
                "sessionId": "stale-session",
                "url": "http://127.0.0.1:8000",
            },
            {
                "observedState": "closed",
                "backendPid": 0,
                "browserLaunchPid": 0,
                "browserWindowPid": 0,
                "backendAlive": False,
                "backendHealthy": False,
                "backendObserved": False,
                "backendPort": 8000,
                "backendPortListening": False,
                "backendPortOwnerPid": 0,
                "backendPortOwnerTrusted": False,
                "backendPortConflict": False,
                "browserWindowAlive": False,
                "browserManaged": True,
                "backendMissing": False,
                "frontendOrphaned": False,
                "lifecycleConsistency": "consistent",
                "sessionId": "",
                "url": "http://127.0.0.1:8000",
            },
        ]
    )

    monkeypatch.setattr(daemon, "observe_workbench", observations)
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **kwargs: {"count": 0, "items": []})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "close_workbench", lambda: subprocess.CompletedProcess(args=[], returncode=0, stdout="closed", stderr=""))

    state = runtime_daemon._reconcile_observation(
        {
            "runtimeState": "running",
            "command": {"activeCommandId": ""},
            "workbench": {"desiredState": "open", "observedState": "open", "phase": "steady"},
        }
    )

    workbench = state["workbench"]
    assert workbench["desiredState"] == "closed"
    assert workbench["observedState"] == "closed"
    assert workbench["phase"] == "steady"
    assert workbench["frontendOrphaned"] is False
    assert workbench["lifecycleConsistency"] == "consistent"
    assert workbench["failureMessage"] == ""
    assert [event_type for event_type, _ in events] == [
        "workbench.consistency.orphaned_browser_detected",
        "workbench.consistency.orphaned_browser_cleanup_requested",
        "workbench.consistency.orphaned_browser_cleanup_succeeded",
        "workbench.observed_state_changed",
    ]
    assert events[0][1]["browserWindowPid"] == 12132


def test_reconcile_observation_does_not_fail_opening_orphaned_browser(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    events: list[tuple[str, dict]] = []

    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "open",
            "backendPid": 0,
            "browserLaunchPid": 12132,
            "browserWindowPid": 12132,
            "backendAlive": False,
            "backendHealthy": False,
            "backendObserved": False,
            "backendPort": 8000,
            "backendPortListening": False,
            "backendPortOwnerPid": 0,
            "backendPortOwnerTrusted": False,
            "backendPortConflict": False,
            "browserWindowAlive": True,
            "windowProvider": "electron",
            "windowManaged": True,
            "browserManaged": True,
            "backendMissing": True,
            "frontendOrphaned": True,
            "lifecycleConsistency": "orphaned_browser",
            "sessionId": "starting-session",
            "url": "http://127.0.0.1:8000",
        },
    )
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **kwargs: {"count": 0, "items": []})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    state = runtime_daemon._reconcile_observation(
        {
            "runtimeState": "running",
            "command": {"activeCommandId": "cmd-open", "activeType": "open_workbench"},
            "workbench": {
                "desiredState": "open",
                "observedState": "closed",
                "phase": "opening",
                "failureMessage": "",
            },
        }
    )

    workbench = state["workbench"]
    assert workbench["desiredState"] == "open"
    assert workbench["observedState"] == "open"
    assert workbench["phase"] == "opening"
    assert workbench["frontendOrphaned"] is True
    assert workbench["lifecycleConsistency"] == "orphaned_browser"
    assert workbench["failureMessage"] == ""
    # Only the idle-reconcile transition log may fire here; no cleanup or
    # failure events are allowed while an open command is still in flight.
    assert [event_type for event_type, _ in events] == ["workbench.observed_state_changed"]


def test_reconcile_observation_gives_up_orphaned_cleanup_after_max_attempts(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    events: list[tuple[str, str]] = []
    close_calls: list[int] = []

    orphan_observation = {
        "observedState": "open",
        "backendPid": 0,
        "browserLaunchPid": 0,
        "browserWindowPid": 29004,
        "backendAlive": False,
        "backendHealthy": False,
        "backendObserved": False,
        "backendPort": 8000,
        "backendPortListening": False,
        "backendPortOwnerPid": 0,
        "backendPortOwnerTrusted": False,
        "backendPortConflict": False,
        "browserWindowAlive": True,
        "windowProvider": "electron",
        "windowManaged": True,
        "browserManaged": True,
        "backendMissing": True,
        "frontendOrphaned": True,
        "lifecycleConsistency": "orphaned_browser",
        "sessionId": "stale-session",
        "url": "http://127.0.0.1:8000",
    }

    def failing_close_workbench():
        close_calls.append(1)
        return subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="failed")

    monkeypatch.setattr(daemon, "observe_workbench", lambda: orphan_observation)
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **kwargs: {"count": 0, "items": []})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "close_workbench", failing_close_workbench)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, str(payload))))

    state = {"runtimeState": "running", "command": {"activeCommandId": ""}, "workbench": {}}
    for _ in range(daemon._ORPHANED_CLEANUP_MAX_ATTEMPTS + 1):
        state = runtime_daemon._reconcile_observation(state)
    assert len(close_calls) == daemon._ORPHANED_CLEANUP_MAX_ATTEMPTS
    assert state["workbench"]["phase"] == "failed"
    assert state["lastError"]["scope"] == "workbench"

    # One more reconcile must not spawn another close attempt after give-up.
    state = runtime_daemon._reconcile_observation(state)
    assert len(close_calls) == daemon._ORPHANED_CLEANUP_MAX_ATTEMPTS
    assert "workbench.consistency.orphaned_browser_cleanup_gave_up" in [t for t, _ in events]


def test_reconcile_observation_resets_orphaned_cleanup_attempts_on_success(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    close_calls: list[int] = []

    orphan_observation = {
        "observedState": "open",
        "backendPid": 0,
        "browserLaunchPid": 0,
        "browserWindowPid": 29004,
        "backendAlive": False,
        "backendHealthy": False,
        "backendObserved": False,
        "backendPort": 8000,
        "backendPortListening": False,
        "backendPortOwnerPid": 0,
        "backendPortOwnerTrusted": False,
        "backendPortConflict": False,
        "browserWindowAlive": True,
        "windowProvider": "electron",
        "windowManaged": True,
        "browserManaged": True,
        "backendMissing": True,
        "frontendOrphaned": True,
        "lifecycleConsistency": "orphaned_browser",
        "sessionId": "stale-session",
        "url": "http://127.0.0.1:8000",
    }
    closed_observation = {
        **orphan_observation,
        "observedState": "closed",
        "browserWindowAlive": False,
        "frontendOrphaned": False,
        "lifecycleConsistency": "consistent",
    }

    monkeypatch.setattr(daemon, "observe_workbench", _repeat_last([orphan_observation, closed_observation]))
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **kwargs: {"count": 0, "items": []})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: None)
    monkeypatch.setattr(
        daemon,
        "close_workbench",
        lambda: close_calls.append(1) or subprocess.CompletedProcess(args=[], returncode=0, stdout="stopped", stderr=""),
    )

    state = runtime_daemon._reconcile_observation(
        {
            "runtimeState": "running",
            "command": {"activeCommandId": ""},
            "workbench": {"desiredState": "open", "observedState": "open", "phase": "steady"},
        }
    )
    assert len(close_calls) == 1
    assert state["workbench"]["orphanedCleanupAttempts"] == 0
    assert state["workbench"]["phase"] == "steady"
    assert state["workbench"]["failureMessage"] == ""


def test_load_runtime_snapshot_clears_orphaned_message_when_consistent(monkeypatch):
    monkeypatch.setattr(daemon, "load_state", lambda: {
        "runtimeState": "running",
        "command": {"activeCommandId": ""},
        "workbench": {
            "desiredState": "closed",
            "observedState": "closed",
            "phase": "steady",
            "frontendOrphaned": False,
            "failureMessage": "Workbench frontend window is still open, but no backend service is reachable. "
            "browserWindowPid=29004 backendPid=0 backendPort=8000",
        },
        "lastError": {"scope": "workbench", "message": "sticky unrelated lifecycle error", "at": "now"},
    })
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "closed",
            "backendPid": 0,
            "browserLaunchPid": 0,
            "browserWindowPid": 0,
            "backendAlive": False,
            "backendHealthy": False,
            "backendObserved": False,
            "backendPort": 8000,
            "backendPortListening": False,
            "backendPortOwnerPid": 0,
            "backendPortOwnerTrusted": False,
            "backendPortConflict": False,
            "browserWindowAlive": False,
            "browserManaged": True,
            "backendMissing": False,
            "frontendOrphaned": False,
            "lifecycleConsistency": "consistent",
            "sessionId": "",
            "url": "http://127.0.0.1:8000",
        },
    )
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **kwargs: {"count": 0, "items": []})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: True)
    monkeypatch.setattr(daemon, "load_pid", lambda: 6476)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: None)
    # The reconciliation materializes managerPid/daemonRunning/failureMessage,
    # so load_runtime_snapshot persists. Keep the write in-test exactly like the
    # sibling snapshot tests; the conftest isolation pins the path as well.
    monkeypatch.setattr(daemon, "save_state", lambda state: state)

    snapshot = daemon.load_runtime_snapshot()
    assert snapshot["workbench"]["failureMessage"] == ""


def test_load_runtime_snapshot_never_writes_the_live_state_path(monkeypatch, tmp_path):
    """Regression: a synthetic load_state fixture once overwrote the operator's
    live runtime-manager state.json through the real save_state side effect."""
    from core.runtime_manager import constants, state_store

    assert state_store.STATE_PATH != constants.STATE_PATH
    assert str(tmp_path) in str(state_store.STATE_PATH)

    monkeypatch.setattr(daemon, "load_state", lambda: {
        "runtimeState": "running",
        "command": {"activeCommandId": ""},
        "workbench": {
            "desiredState": "closed",
            "observedState": "closed",
            "phase": "steady",
            "frontendOrphaned": False,
            "failureMessage": "Workbench frontend window is still open, but no backend service is reachable. "
            "browserWindowPid=29004 backendPid=0 backendPort=8000",
        },
        "lastError": {"scope": "workbench", "message": "sticky unrelated lifecycle error", "at": "now"},
    })
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "closed",
            "backendPid": 0,
            "browserLaunchPid": 0,
            "browserWindowPid": 0,
            "backendAlive": False,
            "backendHealthy": False,
            "backendObserved": False,
            "backendPort": 8000,
            "backendPortListening": False,
            "backendPortOwnerPid": 0,
            "backendPortOwnerTrusted": False,
            "backendPortConflict": False,
            "browserWindowAlive": False,
            "browserManaged": True,
            "backendMissing": False,
            "frontendOrphaned": False,
            "lifecycleConsistency": "consistent",
            "sessionId": "",
            "url": "http://127.0.0.1:8000",
        },
    )
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **kwargs: {"count": 0, "items": []})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: True)
    monkeypatch.setattr(daemon, "load_pid", lambda: 6476)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: None)

    snapshot = daemon.load_runtime_snapshot()
    assert snapshot["workbench"]["failureMessage"] == ""

    persisted = json.loads(state_store.STATE_PATH.read_text(encoding="utf-8"))
    assert persisted["managerPid"] == 6476
    assert persisted["daemonRunning"] is True
    assert persisted["workbench"]["failureMessage"] == ""


def test_reconcile_observation_cleans_closed_residual_processes(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    events: list[tuple[str, dict]] = []
    observations = _repeat_last(
        [
            {
                "observedState": "closed",
                "backendPid": 0,
                "browserLaunchPid": 0,
                "browserWindowPid": 0,
                "backendAlive": False,
                "backendHealthy": False,
                "backendObserved": False,
                "backendPort": 8000,
                "backendPortListening": True,
                "backendPortOwnerPid": 53180,
                "backendPortOwnerKind": "unmanaged_workbench",
                "backendPortOwnerTrusted": False,
                "backendPortOwnerResidual": True,
                "backendPortConflict": False,
                "browserWindowAlive": False,
                "browserManaged": True,
                "backendMissing": False,
                "frontendOrphaned": False,
                "lifecycleConsistency": "residual_backend",
                "sessionId": "",
                "url": "http://127.0.0.1:8000",
            },
            {
                "observedState": "closed",
                "backendPid": 0,
                "browserLaunchPid": 0,
                "browserWindowPid": 0,
                "backendAlive": False,
                "backendHealthy": False,
                "backendObserved": False,
                "backendPort": 8000,
                "backendPortListening": False,
                "backendPortOwnerPid": 0,
                "backendPortOwnerKind": "",
                "backendPortOwnerTrusted": False,
                "backendPortOwnerResidual": False,
                "backendPortConflict": False,
                "browserWindowAlive": False,
                "browserManaged": True,
                "backendMissing": False,
                "frontendOrphaned": False,
                "lifecycleConsistency": "consistent",
                "sessionId": "",
                "url": "http://127.0.0.1:8000",
            },
        ]
    )
    residual_payloads = iter(
        [
            {
                "count": 2,
                "items": [
                    {"pid": 11956, "kind": "unmanaged_frontend_dev_server", "port": 5173},
                    {"pid": 53180, "kind": "unmanaged_workbench", "port": 8000},
                ],
            },
            {"count": 0, "items": []},
        ]
    )

    monkeypatch.setattr(daemon, "observe_workbench", observations)
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **kwargs: next(residual_payloads))
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(
        runtime_daemon,
        "_cleanup_residual_workbench_processes",
        lambda: {
            "supported": True,
            "requested": [11956, 53180],
            "terminated": [11956, 53180],
            "remaining": [],
        },
    )

    state = runtime_daemon._reconcile_observation(
        {
            "runtimeState": "running",
            "command": {"activeCommandId": ""},
            "workbench": {"desiredState": "closed", "observedState": "closed", "phase": "steady"},
        }
    )

    assert state["workbench"]["desiredState"] == "closed"
    assert state["residualProcesses"] == {"count": 0, "items": []}
    assert [event_type for event_type, _payload in events] == [
        "workbench.consistency.closed_residual_cleanup_requested",
        "workbench.consistency.closed_residual_cleanup_succeeded",
    ]
    assert events[0][1]["residualProcesses"]["count"] == 2
    assert events[1][1]["cleanup"]["terminated"] == [11956, 53180]


def test_reconcile_observation_clears_completed_active_command(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    events: list[tuple[str, dict]] = []

    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "open",
            "backendPid": 6288,
            "browserLaunchPid": 49564,
            "browserWindowPid": 49564,
            "backendAlive": True,
            "backendHealthy": True,
            "backendObserved": True,
            "backendPort": 8000,
            "backendPortListening": True,
            "backendPortOwnerPid": 6288,
            "backendPortOwnerKind": "managed_workbench_backend",
            "backendPortOwnerTrusted": True,
            "backendPortOwnerResidual": False,
            "backendPortConflict": False,
            "browserWindowAlive": True,
            "windowProvider": "electron",
            "windowManaged": True,
            "browserManaged": True,
            "backendMissing": False,
            "frontendOrphaned": False,
            "lifecycleConsistency": "consistent",
            "sessionId": "managed-session",
            "url": "http://127.0.0.1:8000",
        },
    )
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **kwargs: {"count": 0, "items": []})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "_command_result_is_completed", lambda command_id: command_id == "cmd-open")
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    state = runtime_daemon._reconcile_observation(
        {
            "runtimeState": "running",
            "command": {
                "activeCommandId": "cmd-open",
                "activeType": "open_workbench",
                "requestedBy": "codex",
                "startedAt": "2026-05-26T07:13:22+00:00",
            },
            "workbench": {"desiredState": "open", "observedState": "open", "phase": "steady"},
        }
    )

    assert state["command"]["activeCommandId"] == ""
    assert state["command"]["activeType"] == ""
    assert events == [
        (
            "command.active_completed_cleared",
            {"commandId": "cmd-open", "activeType": "open_workbench", "requestedBy": "codex"},
        )
    ]


def test_submit_command_defers_open_while_runtime_manager_is_stopping(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "record_runtime_manager_scene_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(
        command_queue,
        "create_restart_intent",
        lambda *args, **kwargs: {
            "intentId": "intent-reopen",
            "target": args[0],
            "reason": kwargs.get("reason", ""),
            "payload": kwargs.get("payload", {}),
        },
    )
    monkeypatch.setattr(command_queue, "load_pid", lambda: 9912)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: True)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 42,
            "runtimeState": "stopping",
            "managerPid": 9912,
            "command": {
                "activeCommandId": "",
                "activeType": "",
                "stopManager": False,
            },
        },
    )

    command = command_queue.submit_command("open_workbench", args={"reason": "launcher_start"}, requested_by="launcher_ps")
    result_path = results_dir / f"{command['commandId']}.json"

    assert list(inbox_dir.glob("*.json")) == []
    result = json.loads(result_path.read_text(encoding="utf-8"))
    assert result["ok"] is True
    assert result["deferredUntilShutdownComplete"] is True
    assert result["restartIntentId"] == "intent-reopen"
    assert result["runtimeManagerStopping"] is True
    assert result["stateVersion"] == 42
    event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert event["type"] == "command_queue.open_deferred_until_shutdown_complete"
    assert event["payload"]["managerPid"] == 9912


def test_build_command_records_content_addressed_args_hash():
    """Every queued command records a canonical-JSON args hash: equal args
    hash equal regardless of dict order; different args hash differently."""
    command = command_queue.build_command("open_workbench", args={"reason": "b", "noBrowser": True}, requested_by="test")
    twin = command_queue.build_command("open_workbench", args={"noBrowser": True, "reason": "b"}, requested_by="test")
    different = command_queue.build_command("open_workbench", args={"reason": "a", "noBrowser": True}, requested_by="test")
    no_args = command_queue.build_command("open_workbench")

    assert command["argsHash"] == twin["argsHash"]
    assert command["argsHash"] != different["argsHash"]
    assert len(command["argsHash"]) == 16
    assert no_args["argsHash"] == command_queue.command_args_hash({})
    # The hash covers args only: identity and timestamps stay beside it.
    assert command["requestedBy"] == "test"
    assert command["args"] == {"reason": "b", "noBrowser": True}


def test_has_recent_lifecycle_command_dedupes_on_matching_args_hash(tmp_path, monkeypatch):
    """Content-strengthened dedup: a pending lifecycle command whose recorded
    argsHash matches counts as recent even with unreadable timestamps, while
    a different-args command in the same window does not content-join."""
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", tmp_path / "events.jsonl")
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)

    matching_hash = command_queue.command_args_hash({"reason": "operator"})
    stale_pending = {
        "commandId": "cmd_pending",
        "type": "close_workbench",
        "argsHash": matching_hash,
        "requestedBy": "test",
        # Every time source unreadable: no claimedAt/startedAt/requestedAt.
        "args": {"reason": "operator"},
    }
    (inbox_dir / "cmd_pending.json").write_text(json.dumps(stale_pending), encoding="utf-8")

    # now far past every file timestamp: the time window alone is expired,
    # so only the content join can report the identical pending intent.
    now = datetime.now(timezone.utc) + timedelta(hours=1)
    assert (
        command_queue.has_recent_lifecycle_command(
            grace_seconds=5.0, now=now, args_hash=matching_hash
        )
        is True
    )
    assert (
        command_queue.has_recent_lifecycle_command(
            grace_seconds=5.0,
            now=now,
            args_hash=command_queue.command_args_hash({"reason": "other"}),
        )
        is False
    )
    # Legacy time-window behavior is unchanged without content matching.
    assert command_queue.has_recent_lifecycle_command(grace_seconds=5.0, now=now) is False

    # Inside the window the plain time scan still reports any lifecycle file.
    fresh_now = datetime.now(timezone.utc)
    assert command_queue.has_recent_lifecycle_command(grace_seconds=5.0, now=fresh_now) is True


def test_submit_command_ignores_stale_shutdown_state_from_previous_runtime_manager(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 9912)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: True)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 99,
            "runtimeState": "stopping",
            "managerPid": 7711,
            "command": {
                "activeCommandId": "cmd-old-close",
                "activeType": "close_workbench",
                "stopManager": True,
            },
        },
    )

    command = command_queue.submit_command("open_workbench", args={"reason": "launcher_start"}, requested_by="launcher_ps")

    queued = list(inbox_dir.glob("*.json"))
    assert len(queued) == 1
    assert queued[0].name == f"{command['commandId']}.json"
    assert list(results_dir.glob("*.json")) == []
    queued_payload = json.loads(queued[0].read_text(encoding="utf-8"))
    assert queued_payload["type"] == "open_workbench"
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    event = next(item for item in events if item["type"] == "command_queue.stale_shutdown_state_ignored")
    assert event["type"] == "command_queue.stale_shutdown_state_ignored"
    assert event["payload"]["stateManagerPid"] == 7711
    assert event["payload"]["currentManagerPid"] == 9912


def test_command_queue_preserves_queued_file_event_and_projects_claimed_result_events(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    scene_events: list[tuple[str, dict, dict]] = []

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 0)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: False)
    monkeypatch.setattr(
        command_queue,
        "record_runtime_manager_scene_event",
        lambda event_type, payload, **kwargs: scene_events.append((event_type, payload, kwargs)) or True,
    )

    command = command_queue.submit_command(
        "open_workbench",
        args={"reason": "launcher_start", "token": "secret-value", "noBrowser": True},
        requested_by="launcher_ps",
    )
    claimed = command_queue.claim_next_command()
    assert claimed is not None
    processing_path, claimed_payload = claimed
    command_queue.complete_command(
        processing_path,
        {
            "commandId": claimed_payload["commandId"],
            "ok": True,
            "completed": True,
            "message": "Workbench opened.",
        },
    )

    file_events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    assert [event["type"] for event in file_events] == [
        "command_queue.command_queued",
        "command_queue.command_claimed",
        "command_queue.command_result_written",
    ]
    queued_payload = file_events[0]["payload"]
    assert queued_payload["commandId"] == command["commandId"]
    assert queued_payload["args"] == {"argKeys": ["token"], "noBrowser": True, "reason": "launcher_start"}
    assert file_events[1]["payload"]["queuePath"] == f"{command['commandId']}.json"
    assert file_events[2]["payload"]["type"] == "open_workbench"
    assert file_events[2]["payload"]["requestedBy"] == "launcher_ps"
    assert file_events[2]["payload"]["resultPath"] == f"{command['commandId']}.json"
    assert file_events[2]["payload"]["ok"] is True
    assert [event_type for event_type, _, _ in scene_events] == [
        "command_queue.command_claimed",
        "command_queue.command_result_written",
    ]
    assert {kwargs["phase"] for _, _, kwargs in scene_events} == {"queue"}
    assert all(kwargs["occurred_at"] for _, _, kwargs in scene_events)


def test_claim_next_command_logs_debug_when_claim_move_fails(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    (inbox_dir / "cmd-ready.json").write_text(
        json.dumps(
            {
                "commandId": "cmd-ready",
                "type": "open_workbench",
                "requestedBy": "launcher_ps",
                "args": {"reason": "launcher_start"},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)

    debug_calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        command_queue,
        "_COMMAND_QUEUE_LOGGER",
        SimpleNamespace(debug=lambda event, *, extra=None, **_kwargs: debug_calls.append((event, dict(extra or {})))),
        raising=False,
    )
    monkeypatch.setattr(command_queue.os, "replace", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("busy")))

    claimed = command_queue.claim_next_command()

    assert claimed is None
    assert debug_calls
    assert debug_calls[0][0] == "command_queue.claim_move_failed"
    assert debug_calls[0][1]["path"].endswith("cmd-ready.json")
    assert debug_calls[0][1]["errorType"] == "OSError"


def test_submit_close_interrupts_active_open_command(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    interrupts_dir = tmp_path / "interrupts"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir, interrupts_dir):
        path.mkdir(parents=True)

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "INTERRUPTS_DIR", interrupts_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 4242)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: int(pid or 0) == 4242)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 17,
            "managerPid": 4242,
            "command": {
                "activeCommandId": "cmd-active-open",
                "activeType": "open_workbench",
            },
        },
    )
    monkeypatch.setattr(command_queue, "record_runtime_manager_scene_event", lambda *args, **kwargs: None)

    close_command = command_queue.submit_command(
        "force_close_workbench",
        args={"reason": "launcher_force_stop_button"},
        requested_by="launcher_api",
    )

    interrupt = json.loads((interrupts_dir / "cmd-active-open.json").read_text(encoding="utf-8"))
    assert interrupt["interruptedCommandId"] == "cmd-active-open"
    assert interrupt["interruptedType"] == "open_workbench"
    assert interrupt["closeCommandId"] == close_command["commandId"]
    assert interrupt["closeCommandType"] == "force_close_workbench"
    assert interrupt["operation"] == "force_close"
    queued = json.loads((inbox_dir / f"{close_command['commandId']}.json").read_text(encoding="utf-8"))
    assert queued["type"] == "force_close_workbench"
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    assert "command_queue.active_lifecycle_interrupt_requested" in [event["type"] for event in events]
    queued_event = next(event for event in events if event["type"] == "command_queue.command_queued")
    assert queued_event["payload"]["activeCommandInterrupt"]["interruptedCommandId"] == "cmd-active-open"


def test_claim_next_command_skips_restart_deferred_until_future(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    (inbox_dir / "cmd-deferred.json").write_text(
        json.dumps(
            {
                "commandId": "cmd-deferred",
                "type": "restart_workbench",
                "requestedBy": "web_ui",
                "args": {
                    "reason": "web_restart_button",
                    "deferredUntilActiveWorkClear": True,
                    "deferUntil": "2999-01-01T00:00:00+00:00",
                },
            }
        ),
        encoding="utf-8",
    )
    ready_command = {
        "commandId": "cmd-ready",
        "type": "open_workbench",
        "requestedBy": "launcher_ps",
        "args": {"reason": "launcher_start"},
    }
    (inbox_dir / "cmd-ready.json").write_text(json.dumps(ready_command), encoding="utf-8")

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)

    claimed = command_queue.claim_next_command()

    assert claimed is not None
    processing_path, payload = claimed
    assert payload["commandId"] == "cmd-ready"
    assert processing_path.name == "cmd-ready.json"
    assert (inbox_dir / "cmd-deferred.json").exists()


def test_defer_processing_command_for_active_work_requeues_and_logs(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    processing_path = processing_dir / "cmd-restart.json"
    command = {
        "commandId": "cmd-restart",
        "type": "restart_workbench",
        "requestedBy": "web_ui",
        "args": {"reason": "web_restart_button", "activeWorkDeferCount": 1},
    }
    processing_path.write_text(json.dumps(command), encoding="utf-8")

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "record_runtime_manager_scene_event", lambda *args, **kwargs: None)

    command_queue.defer_processing_command_for_active_work(
        processing_path,
        command,
        active_work_runs=[{"kind": "chat_turn", "runId": "turn-live"}],
        delay_seconds=1,
    )

    queued = json.loads((inbox_dir / "cmd-restart.json").read_text(encoding="utf-8"))
    assert not processing_path.exists()
    assert queued["args"]["activeWorkDeferCount"] == 2
    assert queued["args"]["lastActiveWorkCount"] == 1
    assert queued["args"]["lastActiveWorkRuns"][0]["runId"] == "turn-live"
    assert queued["args"]["deferUntil"]
    event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert event["type"] == "command_queue.command_deferred_active_work"
    assert event["payload"]["attemptCount"] == 2
    assert event["payload"]["activeWorkCount"] == 1


def test_recover_processing_queue_completes_stale_satisfied_stop_manager_close(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    old_close = {
        "commandId": "cmd_20260525T125402Z_4e072b74",
        "type": "close_workbench",
        "requestedBy": "web_ui",
        "requestedAt": "2026-05-25T12:54:02.877170+00:00",
        "args": {"reason": "web_close_button", "stopManager": True},
    }
    new_open = {
        "commandId": "cmd_20260525T141736Z_38094da2",
        "type": "open_workbench",
        "requestedBy": "launcher_ps",
        "requestedAt": "2026-05-25T14:17:36.134373+00:00",
        "args": {"reason": "launcher_start"},
    }
    (processing_dir / f"{old_close['commandId']}.json").write_text(json.dumps(old_close), encoding="utf-8")
    (inbox_dir / f"{new_open['commandId']}.json").write_text(json.dumps(new_open), encoding="utf-8")

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 5857,
            "runtimeState": "idle",
            "managerPid": 0,
            "daemonRunning": False,
            "workbench": {"desiredState": "closed", "observedState": "closed", "phase": "steady"},
        },
    )

    command_queue.recover_processing_queue()
    claimed = command_queue.claim_next_command()

    assert claimed is not None
    _, claimed_payload = claimed
    assert claimed_payload["commandId"] == new_open["commandId"]
    skipped_result = json.loads((results_dir / f"{old_close['commandId']}.json").read_text(encoding="utf-8"))
    assert skipped_result["ok"] is True
    assert skipped_result["completed"] is True
    assert skipped_result["staleRecoveredCommand"] is True
    assert skipped_result["stopDaemon"] is False
    assert not (processing_dir / f"{old_close['commandId']}.json").exists()
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    assert "command_queue.recovered_stale_close_completed" in [event["type"] for event in events]


def test_recover_processing_queue_completes_stale_satisfied_launcher_close_from_live_observation(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    stale_close = {
        "commandId": "cmd_20260618T020433Z_6dbd6e51",
        "type": "close_workbench",
        "requestedBy": "launcher_api",
        "requestedAt": "2026-06-18T02:04:33.573938+00:00",
        "args": {"reason": "launcher_stop_button", "source": "launcher_api", "stopManager": False},
    }
    (processing_dir / f"{stale_close['commandId']}.json").write_text(json.dumps(stale_close), encoding="utf-8")

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 146987,
            "runtimeState": "running",
            "managerPid": 49544,
            "daemonRunning": True,
            "command": {"activeCommandId": stale_close["commandId"], "activeType": "close_workbench"},
            "workbench": {"desiredState": "closed", "observedState": "open", "phase": "closing"},
        },
    )
    monkeypatch.setattr(
        workbench_controller,
        "observe_workbench",
        lambda recover_browser_window_for_backend_observed=False: {
            "observedState": "closed",
            "backendAlive": False,
            "backendObserved": False,
            "backendPortListening": False,
            "backendPortOwnerPid": 0,
            "browserWindowAlive": False,
            "browserWindowPid": 0,
        },
    )

    command_queue.recover_processing_queue()

    recovered_result = json.loads((results_dir / f"{stale_close['commandId']}.json").read_text(encoding="utf-8"))
    assert recovered_result["ok"] is True
    assert recovered_result["completed"] is True
    assert recovered_result["staleRecoveredCommand"] is True
    assert recovered_result["recoverySource"] == "live_observation"
    assert not (processing_dir / f"{stale_close['commandId']}.json").exists()
    assert list(inbox_dir.glob("*.json")) == []
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    assert "command_queue.recovered_stale_close_completed" in [event["type"] for event in events]


def test_recover_processing_queue_live_close_check_skips_browser_recovery(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    stale_close = {
        "commandId": "cmd-stale-close-no-browser-recovery",
        "type": "close_workbench",
        "requestedBy": "launcher_api",
        "requestedAt": "2026-06-19T06:19:09+00:00",
        "args": {"reason": "launcher_stop_button", "source": "launcher_api"},
    }
    (processing_dir / f"{stale_close['commandId']}.json").write_text(json.dumps(stale_close), encoding="utf-8")
    observed_kwargs: list[dict] = []

    def observe_workbench(**kwargs):
        observed_kwargs.append(kwargs)
        return {
            "observedState": "closed",
            "backendAlive": False,
            "backendObserved": False,
            "backendPortListening": False,
            "browserWindowAlive": False,
        }

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 146987,
            "runtimeState": "running",
            "managerPid": 50012,
            "daemonRunning": True,
            "command": {"activeCommandId": stale_close["commandId"], "activeType": "close_workbench"},
            "workbench": {"desiredState": "closed", "observedState": "open", "phase": "closing"},
        },
    )
    monkeypatch.setattr(workbench_controller, "observe_workbench", observe_workbench)

    command_queue.recover_processing_queue()

    assert observed_kwargs == [{"recover_browser_window": False, "recover_browser_window_for_backend_observed": False}]
    assert not (processing_dir / f"{stale_close['commandId']}.json").exists()
    assert (results_dir / f"{stale_close['commandId']}.json").exists()


def test_recover_processing_queue_completes_stale_satisfied_pending_close(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    pending_close = {
        "commandId": "cmd_20260618T020437Z_c89d34be",
        "type": "close_workbench",
        "requestedBy": "launcher_api",
        "requestedAt": "2026-06-18T02:04:37.016547+00:00",
        "args": {"reason": "launcher_stop_button", "source": "launcher_api", "stopManager": False},
    }
    (inbox_dir / f"{pending_close['commandId']}.json").write_text(json.dumps(pending_close), encoding="utf-8")

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 146988,
            "runtimeState": "idle",
            "managerPid": 0,
            "daemonRunning": False,
            "workbench": {"desiredState": "closed", "observedState": "closed", "phase": "steady"},
        },
    )

    command_queue.recover_processing_queue()

    recovered_result = json.loads((results_dir / f"{pending_close['commandId']}.json").read_text(encoding="utf-8"))
    assert recovered_result["ok"] is True
    assert recovered_result["completed"] is True
    assert recovered_result["staleRecoveredCommand"] is True
    assert recovered_result["recoverySource"] == "state"
    assert list(inbox_dir.glob("*.json")) == []
    assert list(processing_dir.glob("*.json")) == []
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    assert "command_queue.recovered_stale_close_completed" in [event["type"] for event in events]


def test_recover_processing_queue_preserves_completed_result_without_requeue(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    command = {
        "commandId": "cmd-completed-restart",
        "type": "restart_workbench",
        "requestedBy": "web_ui",
        "requestedAt": "2026-06-11T05:20:00+00:00",
        "args": {"reason": "web_restart_button"},
    }
    (processing_dir / "cmd-completed-restart.json").write_text(json.dumps(command), encoding="utf-8")
    (results_dir / "cmd-completed-restart.json").write_text(
        json.dumps(
            {
                "commandId": "cmd-completed-restart",
                "accepted": True,
                "completed": True,
                "ok": True,
                "message": "Workbench restarted.",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "record_runtime_manager_scene_event", lambda *args, **kwargs: None)

    command_queue.recover_processing_queue()

    assert list(inbox_dir.glob("*.json")) == []
    assert not (processing_dir / "cmd-completed-restart.json").exists()
    assert (results_dir / "cmd-completed-restart.json").exists()
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    assert events[-1]["type"] == "command_queue.recovered_processing_result_preserved"
    assert events[-1]["payload"]["resultCompleted"] is True


def test_recover_processing_queue_does_not_discard_unfinished_result(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    command = {
        "commandId": "cmd-unfinished-restart",
        "type": "restart_workbench",
        "requestedBy": "web_ui",
        "requestedAt": "2026-06-11T05:21:00+00:00",
        "args": {"reason": "web_restart_button"},
    }
    (processing_dir / "cmd-unfinished-restart.json").write_text(json.dumps(command), encoding="utf-8")
    (results_dir / "cmd-unfinished-restart.json").write_text(
        json.dumps(
            {
                "commandId": "cmd-unfinished-restart",
                "accepted": True,
                "completed": False,
                "ok": False,
                "message": "Deferred until active work clears.",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "record_runtime_manager_scene_event", lambda *args, **kwargs: None)

    command_queue.recover_processing_queue()

    queued = json.loads((inbox_dir / "cmd-unfinished-restart.json").read_text(encoding="utf-8"))
    assert queued["commandId"] == "cmd-unfinished-restart"
    assert not (processing_dir / "cmd-unfinished-restart.json").exists()
    assert (results_dir / "cmd-unfinished-restart.json").exists()
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    assert events[-1]["type"] == "command_queue.processing_recovered"


def test_submit_command_treats_duplicate_stop_manager_close_as_idempotent(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 9912)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: True)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 43,
            "runtimeState": "running",
            "managerPid": 9912,
            "command": {
                "activeCommandId": "cmd-active-close",
                "activeType": "close_workbench",
                "stopManager": True,
            },
        },
    )

    command = command_queue.submit_command(
        "close_workbench",
        args={"reason": "launcher_stop", "stopManager": True},
        requested_by="launcher_ps",
    )
    result = json.loads((results_dir / f"{command['commandId']}.json").read_text(encoding="utf-8"))

    assert list(inbox_dir.glob("*.json")) == []
    assert result["ok"] is True
    assert result["runtimeManagerStopping"] is True
    assert result["message"] == "Runtime manager shutdown is already in progress."


def test_complete_command_logs_debug_when_processing_cleanup_fails(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    processing_path = processing_dir / "cmd-processing.json"
    processing_path.write_text(
        json.dumps(
            {
                "commandId": "cmd-processing",
                "type": "open_workbench",
                "requestedBy": "launcher_ps",
                "requestedAt": "2026-06-28T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "record_runtime_manager_scene_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(command_queue, "clear_lifecycle_interrupt", lambda _command_id: None)

    debug_calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        command_queue,
        "_COMMAND_QUEUE_LOGGER",
        SimpleNamespace(debug=lambda event, *, extra=None, **_kwargs: debug_calls.append((event, dict(extra or {})))),
        raising=False,
    )

    path_type = type(processing_path)
    original_unlink = path_type.unlink

    def failing_unlink(self, missing_ok=False):
        if self == processing_path:
            raise OSError("locked")
        return original_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(path_type, "unlink", failing_unlink)

    command_queue.complete_command(
        processing_path,
        {
            "commandId": "cmd-processing",
            "ok": True,
            "completed": True,
            "message": "Workbench opened.",
        },
    )

    assert (results_dir / "cmd-processing.json").exists()
    assert debug_calls
    assert debug_calls[0][0] == "command_queue.command_result_cleanup_failed"
    assert debug_calls[0][1]["commandId"] == "cmd-processing"
    assert debug_calls[0][1]["errorType"] == "OSError"


def test_submit_command_joins_active_close_workbench_without_stop_manager(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 9912)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: True)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 44,
            "runtimeState": "running",
            "managerPid": 9912,
            "command": {
                "activeCommandId": "cmd-active-close",
                "activeType": "close_workbench",
                "stopManager": False,
            },
        },
    )

    command = command_queue.submit_command(
        "close_workbench",
        args={"reason": "launcher_stop_button", "stopManager": False},
        requested_by="launcher_api",
    )

    assert command["commandId"] == "cmd-active-close"
    assert list(inbox_dir.glob("*.json")) == []
    assert list(results_dir.glob("*.json")) == []
    event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert event["type"] == "command_queue.close_joined"
    assert event["payload"]["commandId"] == "cmd-active-close"


def test_submit_command_joins_pending_close_workbench_without_stop_manager(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    (inbox_dir / "cmd-pending-close.json").write_text(
        json.dumps(
            {
                "commandId": "cmd-pending-close",
                "type": "close_workbench",
                "requestedBy": "launcher_api",
                "args": {"reason": "launcher_stop_button", "stopManager": False},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 9912)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: True)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 45,
            "runtimeState": "running",
            "managerPid": 9912,
            "command": {},
        },
    )

    command = command_queue.submit_command(
        "close_workbench",
        args={"reason": "launcher_stop_button", "stopManager": False},
        requested_by="launcher_api",
    )

    assert command["commandId"] == "cmd-pending-close"
    assert len(list(inbox_dir.glob("*.json"))) == 1
    assert list(results_dir.glob("*.json")) == []
    event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert event["type"] == "command_queue.close_joined"
    assert event["payload"]["commandId"] == "cmd-pending-close"


def test_submit_force_close_joins_active_close_workbench(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 9912)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: True)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 46,
            "runtimeState": "running",
            "managerPid": 9912,
            "command": {
                "activeCommandId": "cmd-active-close",
                "activeType": "close_workbench",
                "stopManager": False,
            },
        },
    )

    command = command_queue.submit_command(
        "force_close_workbench",
        args={"reason": "launcher_force_stop_button", "stopManager": False},
        requested_by="launcher_api",
    )

    assert command["commandId"] == "cmd-active-close"
    assert list(inbox_dir.glob("*.json")) == []
    assert list(results_dir.glob("*.json")) == []
    event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert event["type"] == "command_queue.force_close_joined"
    assert event["payload"]["commandId"] == "cmd-active-close"


def test_submit_force_close_joins_pending_force_close_workbench(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    (inbox_dir / "cmd-pending-force-close.json").write_text(
        json.dumps(
            {
                "commandId": "cmd-pending-force-close",
                "type": "force_close_workbench",
                "requestedBy": "launcher_api",
                "args": {"reason": "launcher_force_stop_button", "stopManager": False},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 9912)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: True)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 47,
            "runtimeState": "running",
            "managerPid": 9912,
            "command": {},
        },
    )

    command = command_queue.submit_command(
        "force_close_workbench",
        args={"reason": "launcher_force_stop_button", "stopManager": False},
        requested_by="launcher_api",
    )

    assert command["commandId"] == "cmd-pending-force-close"
    assert [path.name for path in inbox_dir.glob("*.json")] == ["cmd-pending-force-close.json"]
    assert list(results_dir.glob("*.json")) == []
    event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert event["type"] == "command_queue.force_close_joined"
    assert event["payload"]["commandId"] == "cmd-pending-force-close"


def test_submit_command_joins_active_open_workbench(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 9912)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: True)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 51,
            "runtimeState": "running",
            "managerPid": 9912,
            "command": {
                "activeCommandId": "cmd-active-open",
                "activeType": "open_workbench",
                "noBrowser": False,
            },
        },
    )

    command = command_queue.submit_command("open_workbench", args={"reason": "launcher_start"}, requested_by="launcher_ps")

    assert command["commandId"] == "cmd-active-open"
    assert list(inbox_dir.glob("*.json")) == []
    assert list(results_dir.glob("*.json")) == []
    event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert event["type"] == "command_queue.open_joined"
    assert event["payload"]["commandId"] == "cmd-active-open"


def test_submit_open_joins_active_restart_workbench(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 9912)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: True)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 51,
            "runtimeState": "running",
            "managerPid": 9912,
            "command": {
                "activeCommandId": "cmd-active-restart",
                "activeType": "restart_workbench",
                "noBrowser": False,
            },
        },
    )

    command = command_queue.submit_command(
        "open_workbench",
        args={"reason": "launcher_start", "noBrowser": False},
        requested_by="launcher_api",
    )

    assert command["commandId"] == "cmd-active-restart"
    assert list(inbox_dir.glob("*.json")) == []
    event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert event["type"] == "command_queue.open_joined"
    assert event["payload"]["joinedCommandType"] == "restart_workbench"


def test_submit_command_joins_pending_open_workbench(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    (inbox_dir / "cmd-pending-open.json").write_text(
        json.dumps(
            {
                "commandId": "cmd-pending-open",
                "type": "open_workbench",
                "requestedBy": "launcher_ps",
                "args": {"reason": "launcher_start"},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 9912)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: True)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 52,
            "runtimeState": "running",
            "managerPid": 9912,
            "command": {"activeCommandId": "", "activeType": ""},
        },
    )

    command = command_queue.submit_command("open_workbench", args={"reason": "launcher_start"}, requested_by="launcher_ps")

    assert command["commandId"] == "cmd-pending-open"
    assert [path.name for path in inbox_dir.glob("*.json")] == ["cmd-pending-open.json"]
    assert list(results_dir.glob("*.json")) == []


def test_submit_command_does_not_join_headless_open_when_browser_is_requested(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    (inbox_dir / "cmd-headless-open.json").write_text(
        json.dumps(
            {
                "commandId": "cmd-headless-open",
                "type": "open_workbench",
                "requestedBy": "launcher_ps",
                "args": {"reason": "launcher_start", "noBrowser": True},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 9912)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: True)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 53,
            "runtimeState": "running",
            "managerPid": 9912,
            "command": {"activeCommandId": "", "activeType": ""},
        },
    )

    command = command_queue.submit_command("open_workbench", args={"reason": "launcher_start"}, requested_by="launcher_ps")

    queued = sorted(path.name for path in inbox_dir.glob("*.json"))
    assert command["commandId"] != "cmd-headless-open"
    assert queued == ["cmd-headless-open.json", f"{command['commandId']}.json"]


def test_submit_command_joins_active_restart_workbench(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 9912)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: True)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 54,
            "runtimeState": "running",
            "managerPid": 9912,
            "command": {
                "activeCommandId": "cmd-active-restart",
                "activeType": "restart_workbench",
                "noBrowser": False,
            },
        },
    )

    command = command_queue.submit_command("restart_workbench", args={"reason": "launcher_restart"}, requested_by="launcher_ps")

    assert command["commandId"] == "cmd-active-restart"
    assert list(inbox_dir.glob("*.json")) == []
    assert list(results_dir.glob("*.json")) == []
    event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert event["type"] == "command_queue.restart_joined"
    assert event["payload"]["commandId"] == "cmd-active-restart"


def test_submit_command_joins_pending_restart_workbench(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    (inbox_dir / "cmd-pending-restart.json").write_text(
        json.dumps(
            {
                "commandId": "cmd-pending-restart",
                "type": "restart_workbench",
                "requestedBy": "launcher_ps",
                "args": {"reason": "launcher_restart"},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 9912)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: True)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 55,
            "runtimeState": "running",
            "managerPid": 9912,
            "command": {"activeCommandId": "", "activeType": ""},
        },
    )

    command = command_queue.submit_command("restart_workbench", args={"reason": "launcher_restart"}, requested_by="launcher_ps")

    assert command["commandId"] == "cmd-pending-restart"
    assert [path.name for path in inbox_dir.glob("*.json")] == ["cmd-pending-restart.json"]
    assert list(results_dir.glob("*.json")) == []
    event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert event["type"] == "command_queue.restart_joined"


def test_submit_open_joins_pending_restart_workbench(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    (inbox_dir / "cmd-pending-restart.json").write_text(
        json.dumps(
            {
                "commandId": "cmd-pending-restart",
                "type": "restart_workbench",
                "requestedBy": "launcher_api",
                "args": {"reason": "launcher_restart", "noBrowser": False},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 9912)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: True)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 55,
            "runtimeState": "running",
            "managerPid": 9912,
            "command": {"activeCommandId": "", "activeType": ""},
        },
    )

    command = command_queue.submit_command(
        "open_workbench",
        args={"reason": "launcher_start", "noBrowser": False},
        requested_by="launcher_api",
    )

    assert command["commandId"] == "cmd-pending-restart"
    assert [path.name for path in inbox_dir.glob("*.json")] == ["cmd-pending-restart.json"]
    event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert event["type"] == "command_queue.open_joined"
    assert event["payload"]["joinedCommandType"] == "restart_workbench"


def test_close_workbench_supersedes_pending_open_workbench(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    (inbox_dir / "cmd-pending-open.json").write_text(
        json.dumps(
            {
                "commandId": "cmd-pending-open",
                "type": "open_workbench",
                "requestedBy": "launcher_ps",
                "args": {"reason": "launcher_start"},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 0)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: False)
    monkeypatch.setattr(command_queue, "load_state", lambda: {"stateVersion": 61})

    close_command = command_queue.submit_command(
        "close_workbench",
        args={"reason": "web_close_button", "stopManager": True},
        requested_by="web_ui",
    )

    assert sorted(path.name for path in inbox_dir.glob("*.json")) == [f"{close_command['commandId']}.json"]
    superseded_result = json.loads((results_dir / "cmd-pending-open.json").read_text(encoding="utf-8"))
    assert superseded_result["ok"] is False
    assert superseded_result["completed"] is True
    assert superseded_result["errorType"] == "SupersededByCloseWorkbench"
    assert superseded_result["supersededByCommandId"] == close_command["commandId"]
    assert superseded_result["stateVersion"] == 61
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    supersede_event = next(event for event in events if event["type"] == "command_queue.pending_open_superseded_by_close")
    queued_event = next(event for event in events if event["type"] == "command_queue.command_queued")
    assert supersede_event["payload"]["commandId"] == close_command["commandId"]
    assert supersede_event["payload"]["commands"] == [
        {"commandId": "cmd-pending-open", "type": "open_workbench", "status": "superseded"}
    ]
    assert queued_event["payload"]["supersededPendingCommands"] == supersede_event["payload"]["commands"]


@pytest.mark.parametrize("superseding_type", ["open_workbench", "restart_workbench"])
def test_open_or_restart_workbench_supersedes_older_pending_close_workbench(tmp_path, monkeypatch, superseding_type):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    old_close = {
        "commandId": "cmd-old-close",
        "type": "close_workbench",
        "requestedBy": "web_ui",
        "requestedAt": "2026-08-07T12:00:00+00:00",
        "args": {"reason": "web_close_button", "stopManager": False},
    }
    (inbox_dir / "cmd-old-close.json").write_text(json.dumps(old_close), encoding="utf-8")

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 0)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: False)
    monkeypatch.setattr(command_queue, "load_state", lambda: {"stateVersion": 64})

    new_command = command_queue.submit_command(
        superseding_type,
        args={"reason": "launcher_start" if superseding_type == "open_workbench" else "launcher_restart"},
        requested_by="launcher_api",
    )

    assert [path.name for path in inbox_dir.glob("*.json")] == [f"{new_command['commandId']}.json"]
    superseded_result = json.loads((results_dir / "cmd-old-close.json").read_text(encoding="utf-8"))
    assert superseded_result["ok"] is False
    assert superseded_result["completed"] is True
    assert superseded_result["errorType"] == "SupersededByOpenWorkbench"
    assert superseded_result["supersededByCommandId"] == new_command["commandId"]
    assert superseded_result["supersededByCommandType"] == superseding_type
    assert superseded_result["stateVersion"] == 64
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    supersede_event = next(event for event in events if event["type"] == "command_queue.pending_close_superseded_by_open")
    assert supersede_event["payload"]["commandId"] == new_command["commandId"]
    assert supersede_event["payload"]["type"] == superseding_type
    assert supersede_event["payload"]["commands"] == [
        {"commandId": "cmd-old-close", "type": "close_workbench", "status": "superseded"}
    ]


def test_recover_processing_queue_supersedes_stale_close_when_newer_open_is_pending(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    old_close = {
        "commandId": "cmd-recovered-old-close",
        "type": "close_workbench",
        "requestedBy": "web_ui",
        "requestedAt": "2026-08-07T12:00:00+00:00",
        "args": {"reason": "web_close_button", "stopManager": False},
    }
    new_open = {
        "commandId": "cmd-new-open",
        "type": "open_workbench",
        "requestedBy": "launcher_api",
        "requestedAt": "2026-08-08T12:00:00+00:00",
        "args": {"reason": "launcher_start"},
    }
    (processing_dir / "cmd-recovered-old-close.json").write_text(json.dumps(old_close), encoding="utf-8")
    (inbox_dir / "cmd-new-open.json").write_text(json.dumps(new_open), encoding="utf-8")

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(
        command_queue,
        "load_state",
        lambda: {
            "stateVersion": 65,
            "runtimeState": "running",
            "workbench": {"desiredState": "open", "observedState": "open", "phase": "steady"},
        },
    )
    monkeypatch.setattr(command_queue, "_live_observation_says_workbench_closed", lambda: False)

    command_queue.recover_processing_queue()
    claimed = command_queue.claim_next_command()

    assert claimed is not None
    _, claimed_payload = claimed
    assert claimed_payload["commandId"] == new_open["commandId"]
    superseded_result = json.loads((results_dir / "cmd-recovered-old-close.json").read_text(encoding="utf-8"))
    assert superseded_result["ok"] is False
    assert superseded_result["completed"] is True
    assert superseded_result["errorType"] == "SupersededByOpenWorkbench"
    assert superseded_result["supersededByCommandId"] == new_open["commandId"]
    assert not (processing_dir / "cmd-recovered-old-close.json").exists()
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    recovered_event = next(event for event in events if event["type"] == "command_queue.recovered_close_superseded_by_open")
    assert recovered_event["payload"]["supersededByCommandId"] == new_open["commandId"]


def test_close_workbench_supersedes_pending_restart_workbench(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    (inbox_dir / "cmd-pending-restart.json").write_text(
        json.dumps(
            {
                "commandId": "cmd-pending-restart",
                "type": "restart_workbench",
                "requestedBy": "web_ui",
                "args": {"reason": "launcher_restart"},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 0)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: False)
    monkeypatch.setattr(command_queue, "load_state", lambda: {"stateVersion": 62})

    close_command = command_queue.submit_command(
        "close_workbench",
        args={"reason": "web_close_button", "stopManager": True},
        requested_by="web_ui",
    )

    assert sorted(path.name for path in inbox_dir.glob("*.json")) == [f"{close_command['commandId']}.json"]
    superseded_result = json.loads((results_dir / "cmd-pending-restart.json").read_text(encoding="utf-8"))
    assert superseded_result["ok"] is False
    assert superseded_result["completed"] is True
    assert superseded_result["errorType"] == "SupersededByCloseWorkbench"
    assert superseded_result["supersededByCommandId"] == close_command["commandId"]
    assert superseded_result["stateVersion"] == 62
    event_types = [json.loads(line)["type"] for line in events_path.read_text(encoding="utf-8").splitlines()]
    assert "command_queue.pending_open_superseded_by_close" in event_types


def test_force_close_workbench_supersedes_pending_lifecycle_commands(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    events_path = tmp_path / "events.jsonl"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    for command_id, command_type in (
        ("cmd-pending-open", "open_workbench"),
        ("cmd-pending-restart", "restart_workbench"),
        ("cmd-pending-close", "close_workbench"),
    ):
        (inbox_dir / f"{command_id}.json").write_text(
            json.dumps(
                {
                    "commandId": command_id,
                    "type": command_type,
                    "requestedBy": "web_ui",
                    "args": {"reason": command_type},
                }
            ),
            encoding="utf-8",
        )

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", processing_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(command_queue, "load_pid", lambda: 0)
    monkeypatch.setattr(command_queue, "_process_is_alive", lambda pid: False)
    monkeypatch.setattr(command_queue, "load_state", lambda: {"stateVersion": 63})

    force_command = command_queue.submit_command(
        "force_close_workbench",
        args={"reason": "launcher_force_stop_button", "stopManager": False},
        requested_by="launcher_api",
    )

    assert sorted(path.name for path in inbox_dir.glob("*.json")) == [f"{force_command['commandId']}.json"]
    for command_id in ("cmd-pending-open", "cmd-pending-restart", "cmd-pending-close"):
        superseded_result = json.loads((results_dir / f"{command_id}.json").read_text(encoding="utf-8"))
        assert superseded_result["ok"] is False
        assert superseded_result["completed"] is True
        assert superseded_result["errorType"] == "SupersededByForceCloseWorkbench"
        assert superseded_result["supersededByCommandId"] == force_command["commandId"]
        assert superseded_result["stateVersion"] == 63
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    supersede_event = next(event for event in events if event["type"] == "command_queue.pending_lifecycle_superseded_by_force_close")
    queued_event = next(event for event in events if event["type"] == "command_queue.command_queued")
    assert supersede_event["payload"]["commandId"] == force_command["commandId"]
    assert {item["type"] for item in supersede_event["payload"]["commands"]} == {
        "open_workbench",
        "restart_workbench",
        "close_workbench",
    }
    assert queued_event["payload"]["supersededPendingCommands"] == supersede_event["payload"]["commands"]


def test_reject_pending_commands_for_shutdown_removes_stale_open_from_inbox(tmp_path, monkeypatch):
    inbox_dir = tmp_path / "inbox"
    processing_dir = tmp_path / "processing"
    results_dir = tmp_path / "results"
    for path in (inbox_dir, processing_dir, results_dir):
        path.mkdir(parents=True)
    command_path = inbox_dir / "cmd-open.json"
    command_path.write_text(
        json.dumps(
            {
                "commandId": "cmd-open",
                "type": "open_workbench",
                "requestedBy": "launcher_ps",
                "args": {"reason": "launcher_start"},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(command_queue, "INBOX_DIR", inbox_dir)
    monkeypatch.setattr(command_queue, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)

    cleanup = command_queue.reject_pending_commands_for_shutdown(shutdown_state={"stateVersion": 44})

    assert cleanup["count"] == 1
    assert cleanup["items"] == [{"commandId": "cmd-open", "type": "open_workbench", "status": "completed"}]
    assert list(inbox_dir.glob("*.json")) == []
    result = json.loads((results_dir / "cmd-open.json").read_text(encoding="utf-8"))
    assert result["ok"] is False
    assert result["errorType"] == "RuntimeManagerStoppingError"
    assert result["stateVersion"] == 44


def test_prepare_daemon_shutdown_records_rejected_pending_commands(monkeypatch):
    events: list[tuple[str, dict]] = []

    monkeypatch.setattr(daemon, "_close_active_evolution_runs_for_shutdown", lambda: [])
    monkeypatch.setattr(daemon, "terminate_process_descendants", lambda *args, **kwargs: {"terminated": []})
    monkeypatch.setattr(daemon, "load_state", lambda: {"stateVersion": 45})
    monkeypatch.setattr(
        daemon,
        "reject_pending_commands_for_shutdown",
        lambda shutdown_state=None: {
            "count": 2,
            "items": [
                {"commandId": "cmd-open", "type": "open_workbench", "status": "completed"},
                {"commandId": "cmd-bad", "type": "restart_workbench", "status": "failed", "error": "locked"},
            ],
        },
    )
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    cleanup = daemon._prepare_daemon_shutdown()

    assert cleanup["rejectedPendingCommands"]["count"] == 2
    assert events == [
        (
            "daemon.shutdown.rejected_pending_commands",
            {
                "count": 2,
                "commands": [
                    {"commandId": "cmd-open", "type": "open_workbench", "status": "completed"},
                    {"commandId": "cmd-bad", "type": "restart_workbench", "status": "failed"},
                ],
            },
        )
    ]


def test_handle_command_reports_exception_type(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    monkeypatch.setattr(daemon, "load_state", lambda: {"command": {}, "workbench": {}})
    monkeypatch.setattr(daemon, "save_state", lambda state: state)
    monkeypatch.setattr(daemon, "observe_workbench", lambda: {"observedState": "closed"})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})

    def boom(*, command_id: str, args: dict):
        raise ValueError("bad payload")

    monkeypatch.setattr(runtime_daemon, "_handle_start_supervised_run", boom)

    result = runtime_daemon._handle_command(
        {
            "commandId": "cmd-err",
            "type": "start_supervised_run",
            "requestedBy": "test",
            "args": {},
        }
    )

    assert result["ok"] is False
    assert result["errorType"] == "ValueError"


def test_non_lifecycle_command_failure_does_not_mark_workbench_failed(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    saved_states: list[dict] = []
    state = {
        "command": {"activeCommandId": "cmd-err", "activeType": "stop_supervised_run"},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
            "failureMessage": "",
        },
    }
    monkeypatch.setattr(daemon, "load_state", lambda: json.loads(json.dumps(state)))
    monkeypatch.setattr(daemon, "save_state", lambda payload: saved_states.append(payload) or payload)
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "open",
            "backendPid": 3200,
            "browserLaunchPid": 0,
            "browserWindowPid": 4500,
            "browserManaged": True,
        },
    )
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})

    def boom(*, command_id: str, args: dict):
        raise daemon.supervised_control_service.SupervisedRunNotFoundError("missing supervised run")

    monkeypatch.setattr(runtime_daemon, "_handle_stop_supervised_run", boom)

    result = runtime_daemon._handle_command(
        {
            "commandId": "cmd-err",
            "type": "stop_supervised_run",
            "requestedBy": "test",
            "args": {"runId": "missing"},
        }
    )

    assert result["ok"] is False
    assert result["errorType"] == "SupervisedRunNotFoundError"
    assert saved_states[-1]["lastError"]["scope"] == "stop_supervised_run"
    assert saved_states[-1]["workbench"]["phase"] == "steady"
    assert saved_states[-1]["workbench"]["failureMessage"] == ""


@pytest.mark.slow
def test_is_process_alive_windows_with_real_process():
    import os
    import sys
    import time

    if os.name != "nt":
        return

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2)"])
    try:
        deadline = time.time() + 2.0
        while time.time() < deadline and not daemon._is_process_alive(proc.pid):
            time.sleep(0.05)
        assert daemon._is_process_alive(proc.pid) is True
    finally:
        proc.terminate()
        proc.wait(timeout=5)

    assert daemon._is_process_alive(proc.pid) is False


def test_daemon_append_event_mirrors_runtime_scene_event(tmp_path, monkeypatch):
    events_path = tmp_path / "events.jsonl"
    scene_events: list[tuple[str, dict, dict]] = []

    monkeypatch.setattr(daemon, "EVENTS_PATH", events_path)
    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(
        daemon,
        "record_runtime_manager_scene_event",
        lambda event_type, payload, **kwargs: scene_events.append((event_type, payload, kwargs)) or True,
    )

    daemon._append_event(
        "workbench.open.verification_succeeded",
        {"commandId": "cmd-open", "ok": True, "backendPid": 1234},
    )

    file_event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert file_event["type"] == "workbench.open.verification_succeeded"
    assert file_event["payload"]["commandId"] == "cmd-open"
    assert scene_events == [
        (
            "workbench.open.verification_succeeded",
            {"commandId": "cmd-open", "ok": True, "backendPid": 1234},
            {"phase": "open", "occurred_at": file_event["at"]},
        )
    ]


def test_queue_enqueue_event_defers_scene_projection_but_keeps_durable_audit(tmp_path, monkeypatch):
    events_path = tmp_path / "events.jsonl"
    scene_events: list[tuple[str, dict, dict]] = []

    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(command_queue, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(
        command_queue,
        "record_runtime_manager_scene_event",
        lambda event_type, payload, **kwargs: scene_events.append((event_type, payload, kwargs)) or True,
    )

    command_queue._append_queue_event(
        "command_queue.command_queued",
        {"commandId": "cmd-open", "type": "open_workbench"},
    )

    file_event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert file_event["type"] == "command_queue.command_queued"
    assert file_event["payload"]["commandId"] == "cmd-open"
    assert scene_events == []

    command_queue._append_queue_event(
        "command_queue.command_claimed",
        {"commandId": "cmd-open", "type": "open_workbench"},
    )

    claimed_file_event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
    assert scene_events == [
        (
            "command_queue.command_claimed",
            {"commandId": "cmd-open", "type": "open_workbench"},
            {"phase": "queue", "occurred_at": claimed_file_event["at"]},
        )
    ]


def test_runtime_manager_scene_event_backfills_recent_queue_events(tmp_path, monkeypatch):
    events_path = tmp_path / "events.jsonl"
    scene_dir = tmp_path / "logs" / "runtime_scenes" / "20260524T104120Z__scene-runtime"
    (scene_dir / "events").mkdir(parents=True)
    scene_dir.joinpath("manifest.json").write_text(
        json.dumps({"runtime_scene_id": "scene-runtime"}),
        encoding="utf-8",
    )
    events_path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "command_queue.command_queued",
                        "at": "2026-05-24T10:40:40+00:00",
                        "payload": {"commandId": "cmd-other", "type": "open_workbench"},
                    }
                ),
                json.dumps(
                    {
                        "type": "command_queue.command_queued",
                        "at": "2026-05-24T10:40:43+00:00",
                        "payload": {"commandId": "cmd-open", "type": "open_workbench"},
                    }
                ),
                json.dumps(
                    {
                        "type": "command_queue.command_claimed",
                        "at": "2026-05-24T10:40:52+00:00",
                        "payload": {"commandId": "cmd-open", "type": "open_workbench"},
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    recorded: list[dict] = []

    class FakeRuntimeSceneService:
        @staticmethod
        def _resolve_current_runtime_scene_dir():
            return scene_dir

        @staticmethod
        def _resolve_recent_completed_runtime_scene_dir():
            raise AssertionError("queued events should not use recent completed package fallback")

        @staticmethod
        def record_runtime_scene_event(component, phase, event_code, **kwargs):
            recorded.append(
                {
                    "component": component,
                    "phase": phase,
                    "eventCode": event_code,
                    "kwargs": kwargs,
                }
            )
            return {"accepted": True, "runtimeSceneId": "scene-runtime"}

    monkeypatch.setattr(scene_logging, "EVENTS_PATH", events_path)
    monkeypatch.setattr(scene_logging, "_BACKFILLED_SCENE_KEYS", set())
    monkeypatch.setattr(scene_logging, "_runtime_scene_service", lambda: FakeRuntimeSceneService)

    accepted = scene_logging.record_runtime_manager_scene_event(
        "command.completed",
        {"commandId": "cmd-open", "type": "open_workbench", "ok": True},
        phase="command",
        occurred_at="2026-05-24T10:41:27+00:00",
    )

    assert accepted is True
    assert [event["eventCode"] for event in recorded] == [
        "command_queue.command_queued",
        "command_queue.command_claimed",
        "command.completed",
    ]
    assert [event["phase"] for event in recorded] == ["queue", "queue", "command"]
    assert recorded[0]["kwargs"]["occurred_at"] == "2026-05-24T10:40:43+00:00"
    assert recorded[0]["kwargs"]["fields"]["runtimeManagerBackfill"] is True
    assert recorded[-1]["kwargs"]["fields"]["runtimeManagerEventAt"] == "2026-05-24T10:41:27+00:00"
    assert all(event["kwargs"]["refresh_package_if_due"] is False for event in recorded)


def test_runtime_manager_event_backfill_reads_only_recent_file_tail(monkeypatch):
    old_event = json.dumps(
        {
            "type": "command_queue.command_queued",
            "at": "2026-05-24T10:00:00+00:00",
            "payload": {"commandId": "cmd-old"},
        }
    ).encode("utf-8")
    recent_events = [
        {
            "type": "command_queue.command_queued",
            "at": "2026-05-24T10:40:43+00:00",
            "payload": {"commandId": "cmd-open"},
        },
        {
            "type": "command_queue.command_claimed",
            "at": "2026-05-24T10:40:52+00:00",
            "payload": {"commandId": "cmd-open"},
        },
    ]
    raw = b"x" * 100_000 + b"\n" + old_event + b"\n" + b"\n".join(
        json.dumps(row).encode("utf-8") for row in recent_events
    ) + b"\n"
    read_bytes = {"count": 0}

    class CountingBytesIO(io.BytesIO):
        def read(self, size=-1):
            data = super().read(size)
            read_bytes["count"] += len(data)
            return data

    class CountingEventPath:
        def open(self, mode):
            assert mode == "rb"
            return CountingBytesIO(raw)

    monkeypatch.setattr(scene_logging, "EVENTS_PATH", CountingEventPath())
    monkeypatch.setattr(scene_logging, "_EVENT_BACKFILL_READ_CHUNK_BYTES", 256)

    rows = scene_logging._read_runtime_manager_file_events(
        earliest_at=datetime(2026, 5, 24, 10, 30, tzinfo=timezone.utc),
        latest_at=datetime(2026, 5, 24, 10, 41, tzinfo=timezone.utc),
    )

    assert [row["type"] for row in rows] == [
        "command_queue.command_queued",
        "command_queue.command_claimed",
    ]
    assert read_bytes["count"] < len(raw) // 2


def test_runtime_manager_queue_event_does_not_target_recent_completed_package(tmp_path, monkeypatch):
    events_path = tmp_path / "events.jsonl"
    scene_dir = tmp_path / "logs" / "runtime_scenes" / "20260524T111509Z__scene-failed"
    (scene_dir / "events").mkdir(parents=True)
    events_path.write_text("", encoding="utf-8")
    recorded: list[dict] = []

    class FakeRuntimeSceneService:
        @staticmethod
        def _resolve_current_runtime_scene_dir():
            return None

        @staticmethod
        def _resolve_recent_completed_runtime_scene_dir():
            return scene_dir

        @staticmethod
        def record_runtime_scene_event(component, phase, event_code, **kwargs):
            recorded.append({"phase": phase, "eventCode": event_code, "kwargs": kwargs})
            return {"accepted": False, "reason": "no_runtime_scene"}

    monkeypatch.setattr(scene_logging, "EVENTS_PATH", events_path)
    monkeypatch.setattr(scene_logging, "_BACKFILLED_SCENE_KEYS", set())
    monkeypatch.setattr(scene_logging, "_runtime_scene_service", lambda: FakeRuntimeSceneService)

    accepted = scene_logging.record_runtime_manager_scene_event(
        "command_queue.command_queued",
        {"commandId": "cmd-new", "type": "open_workbench"},
        phase="queue",
        occurred_at="2026-05-24T11:19:55+00:00",
    )

    assert accepted is False
    assert recorded == [
        {
            "phase": "queue",
            "eventCode": "command_queue.command_queued",
            "kwargs": {
                "message": "Runtime manager queue event: command_queue.command_queued",
                "level": "info",
                "outcome": "queued",
                "fields": {
                    "commandId": "cmd-new",
                    "type": "open_workbench",
                    "runtimeManagerEventAt": "2026-05-24T11:19:55+00:00",
                },
                "lifecycle": True,
                "occurred_at": "2026-05-24T11:19:55+00:00",
                "allow_recent_completed": False,
                "refresh_package_if_due": False,
            },
        }
    ]


def test_runtime_manager_scene_event_backfills_to_recent_completed_package(tmp_path, monkeypatch):
    events_path = tmp_path / "events.jsonl"
    scene_dir = tmp_path / "logs" / "runtime_scenes" / "20260524T111509Z__scene-failed"
    (scene_dir / "events").mkdir(parents=True)
    scene_dir.joinpath("manifest.json").write_text(
        json.dumps({"runtime_scene_id": "scene-failed", "status": "failed"}),
        encoding="utf-8",
    )
    events_path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "command_queue.command_queued",
                        "at": "2026-05-24T11:14:37+00:00",
                        "payload": {"commandId": "cmd-failed", "type": "open_workbench"},
                    }
                ),
                json.dumps(
                    {
                        "type": "command_queue.command_queued",
                        "at": "2026-05-24T11:14:38+00:00",
                        "payload": {"commandId": "cmd-other", "type": "open_workbench"},
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    recorded: list[dict] = []

    class FakeRuntimeSceneService:
        @staticmethod
        def _resolve_current_runtime_scene_dir():
            return None

        @staticmethod
        def _resolve_recent_completed_runtime_scene_dir():
            return scene_dir

        @staticmethod
        def record_runtime_scene_event(component, phase, event_code, **kwargs):
            recorded.append({"phase": phase, "eventCode": event_code, "kwargs": kwargs})
            return {"accepted": True, "runtimeSceneId": "scene-failed"}

    monkeypatch.setattr(scene_logging, "EVENTS_PATH", events_path)
    monkeypatch.setattr(scene_logging, "_BACKFILLED_SCENE_KEYS", set())
    monkeypatch.setattr(scene_logging, "_runtime_scene_service", lambda: FakeRuntimeSceneService)

    accepted = scene_logging.record_runtime_manager_scene_event(
        "command.failed",
        {"commandId": "cmd-failed", "type": "open_workbench", "ok": False},
        phase="command",
        occurred_at="2026-05-24T11:15:17+00:00",
    )

    assert accepted is True
    assert [event["eventCode"] for event in recorded] == ["command_queue.command_queued", "command.failed"]
    assert recorded[0]["kwargs"]["fields"]["runtimeManagerBackfill"] is True
    assert all(event["kwargs"]["fields"]["commandId"] == "cmd-failed" for event in recorded)
    assert all(event["kwargs"]["refresh_package_if_due"] is False for event in recorded)


def test_ensure_daemon_running_restarts_stale_source_signature(monkeypatch, tmp_path):
    events: list[tuple[str, dict]] = []
    terminated: list[int] = []
    popen_calls: list[list[str]] = []
    running_checks = iter([False, True])

    monkeypatch.setattr(daemon, "load_pid", lambda: 12345)
    monkeypatch.setattr(daemon, "_is_process_alive", lambda pid: pid == 12345)
    monkeypatch.setattr(daemon, "_is_runtime_manager_process", lambda pid: pid == 12345)
    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "runtimeManager": {"sourceSignature": "old-signature"},
            "command": {"activeCommandId": "", "startedAt": ""},
        },
    )
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "new-signature")
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "_terminate_daemon_process", lambda pid: terminated.append(pid))
    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: next(running_checks))
    monkeypatch.setattr(daemon, "DAEMON_STDOUT_PATH", tmp_path / "daemon.out.log")
    monkeypatch.setattr(daemon, "DAEMON_STDERR_PATH", tmp_path / "daemon.err.log")
    monkeypatch.setattr(
        daemon.subprocess,
        "Popen",
        lambda args, **kwargs: popen_calls.append(args) or type("Proc", (), {"pid": 24680})(),
    )
    expected_runtime = daemon._select_daemon_python_runtime("python-test")

    assert daemon.ensure_daemon_running(python_executable="python-test") is True
    assert terminated == [12345]
    assert events == [
        ("daemon.restart_requested", {"pid": 12345, "reason": "runtime_manager_source_changed"}),
        (
            "daemon.start_requested",
            {
                "launchPid": 24680,
                "pythonExecutable": expected_runtime["pythonExecutable"],
                "sourcePythonExecutable": expected_runtime["sourcePythonExecutable"],
                "noConsolePythonExecutable": expected_runtime["noConsolePythonExecutable"],
                "consoleWindowSuppressed": expected_runtime["consoleWindowSuppressed"],
                "consoleSuppressionMode": expected_runtime["consoleSuppressionMode"],
                "consoleFallbackReason": expected_runtime["consoleFallbackReason"],
                "pythonLaunchPolicy": expected_runtime["pythonLaunchPolicy"],
                "creationFlagNames": expected_runtime["creationFlagNames"],
            },
        ),
    ]
    assert popen_calls == [["python-test", "-m", "core.runtime_manager.cli", "daemon"]]


def test_is_daemon_running_rejects_reused_foreign_pid(monkeypatch):
    monkeypatch.setattr(daemon, "load_pid", lambda: 25820)
    monkeypatch.setattr(daemon, "_is_process_alive", lambda pid: pid == 25820)
    monkeypatch.setattr(
        daemon,
        "_runtime_manager_command_line_for_pid",
        lambda pid: "C:\\Users\\17533\\AppData\\Local\\Feishu\\app\\Feishu.exe --type=endsec",
    )

    assert daemon.is_daemon_running() is False


def test_runtime_manager_process_identity_matches_only_daemon_command():
    assert process_identity.command_line_is_runtime_manager_daemon(
        "python.exe -m core.runtime_manager.cli daemon"
    )
    assert process_identity.command_line_is_runtime_manager_daemon(
        "python /repo/core/runtime_manager/cli.py daemon"
    )
    assert not process_identity.command_line_is_runtime_manager_daemon(
        "C:\\Users\\17533\\AppData\\Local\\Feishu\\app\\Feishu.exe --type=endsec"
    )
    assert not process_identity.command_line_is_runtime_manager_daemon(
        "python.exe -m core.runtime_manager.cli status"
    )


def test_ensure_daemon_running_ignores_reused_foreign_pid(monkeypatch, tmp_path):
    events: list[tuple[str, dict]] = []
    cleared: list[int] = []
    popen_calls: list[list[str]] = []
    running_checks = iter([False, True])

    monkeypatch.setattr(daemon, "load_pid", lambda: 25820)
    monkeypatch.setattr(daemon, "_is_process_alive", lambda pid: pid == 25820)
    monkeypatch.setattr(daemon, "_is_runtime_manager_process", lambda pid: False)
    monkeypatch.setattr(daemon, "clear_pid", lambda expected_pid=None: cleared.append(int(expected_pid or 0)))
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: next(running_checks))
    monkeypatch.setattr(daemon, "DAEMON_STDOUT_PATH", tmp_path / "daemon.out.log")
    monkeypatch.setattr(daemon, "DAEMON_STDERR_PATH", tmp_path / "daemon.err.log")
    monkeypatch.setattr(
        daemon.subprocess,
        "Popen",
        lambda args, **kwargs: popen_calls.append(args) or type("Proc", (), {"pid": 24680})(),
    )

    assert daemon.ensure_daemon_running(python_executable="python-test") is True
    assert cleared == [25820]
    assert ("daemon.stale_pid_ignored", {"pid": 25820, "reason": "pid_reused_by_foreign_process"}) in events
    assert popen_calls == [["python-test", "-m", "core.runtime_manager.cli", "daemon"]]


def test_ensure_daemon_running_defers_source_restart_for_recent_lifecycle_queue(monkeypatch):
    events: list[tuple[str, dict]] = []
    terminated: list[int] = []

    monkeypatch.setattr(daemon, "load_pid", lambda: 12345)
    monkeypatch.setattr(daemon, "_is_process_alive", lambda pid: pid == 12345)
    monkeypatch.setattr(daemon, "_is_runtime_manager_process", lambda pid: pid == 12345)
    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "runtimeManager": {"sourceSignature": "old-signature"},
            "command": {"activeCommandId": "", "startedAt": ""},
        },
    )
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "new-signature")
    monkeypatch.setattr(daemon, "_has_recent_lifecycle_queue_command", lambda: True)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "_terminate_daemon_process", lambda pid: terminated.append(pid))

    assert daemon.ensure_daemon_running(python_executable="python-test") is False
    assert terminated == []
    assert events == [
        (
            "daemon.restart_deferred_lifecycle_command",
            {"pid": 12345, "reason": "recent_lifecycle_command"},
        )
    ]


def test_claim_daemon_ownership_blocks_existing_live_pid(monkeypatch, tmp_path):
    events: list[tuple[str, dict]] = []
    lock_path = tmp_path / "daemon.lock"

    monkeypatch.setattr(daemon, "DAEMON_LOCK_PATH", lock_path)
    monkeypatch.setattr(daemon, "load_pid", lambda: 12345)
    monkeypatch.setattr(daemon, "_is_process_alive", lambda pid: int(pid) == 12345)
    monkeypatch.setattr(daemon, "_is_runtime_manager_process", lambda pid: int(pid) == 12345)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "save_pid", lambda pid: (_ for _ in ()).throw(AssertionError("must not replace live owner")))

    assert daemon._claim_daemon_ownership(24680) is False
    assert events == [
        (
            "daemon.start_blocked_existing_owner",
            {"pid": 24680, "ownerPid": 12345, "source": "pid_file"},
        )
    ]
    assert not lock_path.exists()


def test_claim_daemon_ownership_ignores_reused_foreign_pid_file(monkeypatch, tmp_path):
    events: list[tuple[str, dict]] = []
    saved: list[int] = []
    cleared: list[int] = []
    lock_path = tmp_path / "daemon.lock"

    monkeypatch.setattr(daemon, "DAEMON_LOCK_PATH", lock_path)
    monkeypatch.setattr(daemon, "load_pid", lambda: 25820)
    monkeypatch.setattr(daemon, "_is_process_alive", lambda pid: int(pid) == 25820)
    monkeypatch.setattr(daemon, "_is_runtime_manager_process", lambda pid: False)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "save_pid", lambda pid: saved.append(pid))
    monkeypatch.setattr(daemon, "clear_pid", lambda expected_pid=None: cleared.append(int(expected_pid or 0)))

    assert daemon._claim_daemon_ownership(24680) is True
    assert saved == [24680]
    assert cleared == [25820]
    assert lock_path.read_text(encoding="utf-8") == "24680"
    assert events == [
        (
            "daemon.stale_pid_ignored",
            {"pid": 25820, "reason": "pid_reused_by_foreign_process", "source": "pid_file"},
        )
    ]


def test_claim_daemon_ownership_recovers_reused_foreign_lock_pid(monkeypatch, tmp_path):
    events: list[tuple[str, dict]] = []
    saved: list[int] = []
    lock_path = tmp_path / "daemon.lock"
    lock_path.write_text("25820", encoding="utf-8")

    monkeypatch.setattr(daemon, "DAEMON_LOCK_PATH", lock_path)
    monkeypatch.setattr(daemon, "load_pid", lambda: 0)
    monkeypatch.setattr(daemon, "_is_process_alive", lambda pid: int(pid) == 25820)
    monkeypatch.setattr(daemon, "_is_runtime_manager_process", lambda pid: False)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "save_pid", lambda pid: saved.append(pid))

    assert daemon._claim_daemon_ownership(24680) is True
    assert saved == [24680]
    assert lock_path.read_text(encoding="utf-8") == "24680"
    assert events == [
        (
            "daemon.stale_pid_ignored",
            {"pid": 25820, "reason": "pid_reused_by_foreign_process", "source": "lock_file"},
        )
    ]


def test_claim_daemon_ownership_recovers_stale_lock(monkeypatch, tmp_path):
    events: list[tuple[str, dict]] = []
    saved: list[int] = []
    lock_path = tmp_path / "daemon.lock"
    lock_path.write_text("12345", encoding="utf-8")

    monkeypatch.setattr(daemon, "DAEMON_LOCK_PATH", lock_path)
    monkeypatch.setattr(daemon, "load_pid", lambda: 0)
    monkeypatch.setattr(daemon, "_is_process_alive", lambda pid: False)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "save_pid", lambda pid: saved.append(pid))

    assert daemon._claim_daemon_ownership(24680) is True
    assert lock_path.read_text(encoding="utf-8") == "24680"
    assert saved == [24680]
    assert events == []

    daemon._release_daemon_ownership(24680)
    assert not lock_path.exists()


def test_claim_daemon_ownership_settles_empty_lock_instead_of_deleting_fresh_lock(monkeypatch, tmp_path):
    # Regression: a concurrent start used to delete the freshly created lock while
    # the owner had not written its pid yet, letting two daemons both claim
    # ownership and both drive the shared state file.
    events: list[tuple[str, dict]] = []
    saved: list[int] = []
    lock_path = tmp_path / "daemon.lock"
    lock_path.write_text("", encoding="utf-8")
    reads = iter([0, 24680, 24680])

    monkeypatch.setattr(daemon, "DAEMON_LOCK_PATH", lock_path)
    monkeypatch.setattr(daemon, "load_pid", lambda: 0)
    monkeypatch.setattr(daemon, "_is_process_alive", lambda pid: int(pid) == 24680)
    monkeypatch.setattr(daemon, "_is_runtime_manager_process", lambda pid: int(pid) == 24680)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "save_pid", lambda pid: saved.append(pid))
    monkeypatch.setattr(daemon, "_DAEMON_LOCK_SETTLE_SECONDS", 0.0)
    monkeypatch.setattr(daemon, "_read_daemon_lock_pid", lambda: next(reads))

    # First read finds an empty lock (owner still writing its pid), the settle
    # re-read finds the real owner 24680 alive -> the new daemon must be blocked,
    # and the fresh lock must survive.
    assert daemon._claim_daemon_ownership(24681) is False
    assert saved == []
    assert lock_path.exists()
    assert events[-1][0] == "daemon.start_blocked_existing_owner"


def test_claim_daemon_ownership_recovers_lock_still_empty_after_settle(monkeypatch, tmp_path):
    events: list[tuple[str, dict]] = []
    saved: list[int] = []
    lock_path = tmp_path / "daemon.lock"
    lock_path.write_text("", encoding="utf-8")

    monkeypatch.setattr(daemon, "DAEMON_LOCK_PATH", lock_path)
    monkeypatch.setattr(daemon, "load_pid", lambda: 0)
    monkeypatch.setattr(daemon, "_is_process_alive", lambda pid: False)
    monkeypatch.setattr(daemon, "_is_runtime_manager_process", lambda pid: False)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "save_pid", lambda pid: saved.append(pid))
    monkeypatch.setattr(daemon, "_DAEMON_LOCK_SETTLE_SECONDS", 0.0)
    monkeypatch.setattr(daemon, "_read_daemon_lock_pid", lambda: 0)

    # Empty lock that stays empty after the settle window is a crashed starter:
    # recover it instead of blocking forever.
    assert daemon._claim_daemon_ownership(24680) is True
    assert saved == [24680]
    assert lock_path.read_text(encoding="utf-8") == "24680"
    assert any(event_type == "daemon.start_lock_settle_wait" for event_type, _ in events)


def test_rotate_daemon_log_file_rotates_when_exceeding_max_bytes(monkeypatch, tmp_path):
    log_path = tmp_path / "daemon.out.log"
    log_path.write_text("seed", encoding="utf-8")

    result = daemon._rotate_daemon_log_file(log_path, max_bytes=3, backup_count=2)
    assert result["rotated"] is True
    assert result["action"] == "rotated"
    assert result["sizeBytes"] == 4
    assert result["backupPath"] == str(log_path.with_name("daemon.out.log.1"))
    assert log_path.exists()
    assert log_path.stat().st_size == 0
    assert log_path.with_name("daemon.out.log.1").read_text(encoding="utf-8") == "seed"
    assert not log_path.with_name("daemon.out.log.2").exists()


def test_rotate_daemon_log_file_truncates_when_backup_disabled(monkeypatch, tmp_path):
    log_path = tmp_path / "daemon.err.log"
    log_path.write_text("very-long-content", encoding="utf-8")

    result = daemon._rotate_daemon_log_file(log_path, max_bytes=3, backup_count=0)
    assert result["rotated"] is True
    assert result["action"] == "truncated"
    assert log_path.exists()
    assert log_path.stat().st_size == 0


def test_rotate_daemon_logs_before_launch_emits_events(monkeypatch, tmp_path):
    stdout = tmp_path / "daemon.out.log"
    stderr = tmp_path / "daemon.err.log"
    stdout.write_text("seed", encoding="utf-8")
    stderr.write_text("seed", encoding="utf-8")
    monkeypatch.setattr(daemon, "DAEMON_STDOUT_PATH", stdout)
    monkeypatch.setattr(daemon, "DAEMON_STDERR_PATH", stderr)
    monkeypatch.setattr(daemon, "DAEMON_LOG_MAX_BYTES", 3)

    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    daemon._rotate_daemon_logs_before_launch()

    assert events
    assert all(event_type == "daemon.log_rotation.completed" for event_type, _ in events)
    assert {payload["path"] for _, payload in events} == {str(stdout), str(stderr)}


def test_ensure_daemon_running_rotates_large_daemon_logs_before_launch(monkeypatch, tmp_path):
    events: list[tuple[str, dict]] = []
    popen_calls: list[list[str]] = []
    running_checks = iter([False, True])
    stdout_path = tmp_path / "daemon.out.log"
    stderr_path = tmp_path / "daemon.err.log"
    stdout_path.write_text("x" * 32, encoding="utf-8")
    stderr_path.write_text("y" * 28, encoding="utf-8")
    (tmp_path / "daemon.out.log.1").write_text("older stdout", encoding="utf-8")

    monkeypatch.setattr(daemon, "load_pid", lambda: 0)
    monkeypatch.setattr(daemon, "_is_process_alive", lambda pid: False)
    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: next(running_checks))
    monkeypatch.setattr(daemon, "DAEMON_STDOUT_PATH", stdout_path)
    monkeypatch.setattr(daemon, "DAEMON_STDERR_PATH", stderr_path)
    monkeypatch.setattr(daemon, "DAEMON_LOG_MAX_BYTES", 10)
    monkeypatch.setattr(daemon, "DAEMON_LOG_BACKUP_COUNT", 2)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(
        daemon.subprocess,
        "Popen",
        lambda args, **kwargs: popen_calls.append(args) or type("Proc", (), {"pid": 24680})(),
    )

    assert daemon.ensure_daemon_running(python_executable="python-test") is True

    assert stdout_path.read_text(encoding="utf-8") == ""
    assert stderr_path.read_text(encoding="utf-8") == ""
    assert (tmp_path / "daemon.out.log.1").read_text(encoding="utf-8") == "x" * 32
    assert (tmp_path / "daemon.out.log.2").read_text(encoding="utf-8") == "older stdout"
    assert (tmp_path / "daemon.err.log.1").read_text(encoding="utf-8") == "y" * 28
    assert [event_type for event_type, _ in events] == [
        "daemon.log_rotation.completed",
        "daemon.log_rotation.completed",
        "daemon.start_requested",
    ]
    assert events[0][1]["path"] == str(stdout_path)
    assert events[0][1]["sizeBytes"] == 32
    assert events[0][1]["backupPath"] == str(tmp_path / "daemon.out.log.1")
    assert popen_calls == [["python-test", "-m", "core.runtime_manager.cli", "daemon"]]


def test_ensure_daemon_running_keeps_current_source_signature(monkeypatch):
    monkeypatch.setattr(daemon, "load_pid", lambda: 12345)
    monkeypatch.setattr(daemon, "_is_process_alive", lambda pid: True)
    monkeypatch.setattr(
        daemon,
        "load_state",
        lambda: {
            "runtimeManager": {"sourceSignature": "same-signature"},
            "command": {"activeCommandId": "", "startedAt": ""},
        },
    )
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "same-signature")

    assert daemon.ensure_daemon_running() is False


def test_ensure_daemon_running_prefers_pythonw_for_no_console_background_service(tmp_path, monkeypatch):
    python_exe = tmp_path / "Scripts" / "python.exe"
    pythonw_exe = tmp_path / "Scripts" / "pythonw.exe"
    python_exe.parent.mkdir()
    python_exe.write_text("", encoding="utf-8")
    pythonw_exe.write_text("", encoding="utf-8")
    running_checks = iter([False, True])
    popen_calls = []
    events: list[tuple[str, dict]] = []

    monkeypatch.setattr(daemon, "load_pid", lambda: 0)
    monkeypatch.setattr(daemon, "_is_process_alive", lambda pid: False)
    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: next(running_checks))
    monkeypatch.setattr(daemon, "DAEMON_STDOUT_PATH", tmp_path / "daemon.out.log")
    monkeypatch.setattr(daemon, "DAEMON_STDERR_PATH", tmp_path / "daemon.err.log")
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(
        daemon.subprocess,
        "Popen",
        lambda args, **kwargs: popen_calls.append(args) or type("Proc", (), {"pid": 13579})(),
    )
    expected_runtime = daemon._select_daemon_python_runtime(str(python_exe))

    assert daemon.ensure_daemon_running(python_executable=str(python_exe)) is True

    assert popen_calls == [[expected_runtime["pythonExecutable"], "-m", "core.runtime_manager.cli", "daemon"]]
    if daemon.os.name == "nt":
        assert expected_runtime["pythonExecutable"] == str(pythonw_exe.resolve())
        assert expected_runtime["sourcePythonExecutable"] == str(python_exe)
        assert expected_runtime["noConsolePythonExecutable"] == str(pythonw_exe.resolve())
        assert expected_runtime["consoleFallbackReason"] == ""
        assert expected_runtime["pythonLaunchPolicy"] == "pythonw_no_console_background_service"
    assert events == [
        (
            "daemon.start_requested",
            {
                "launchPid": 13579,
                "pythonExecutable": expected_runtime["pythonExecutable"],
                "sourcePythonExecutable": expected_runtime["sourcePythonExecutable"],
                "noConsolePythonExecutable": expected_runtime["noConsolePythonExecutable"],
                "consoleWindowSuppressed": expected_runtime["consoleWindowSuppressed"],
                "consoleSuppressionMode": expected_runtime["consoleSuppressionMode"],
                "consoleFallbackReason": expected_runtime["consoleFallbackReason"],
                "pythonLaunchPolicy": expected_runtime["pythonLaunchPolicy"],
                "creationFlagNames": expected_runtime["creationFlagNames"],
            },
        )
    ]


def test_ensure_daemon_running_uses_python_exe_even_when_pythonw_missing(tmp_path, monkeypatch):
    python_exe = tmp_path / "Scripts" / "python.exe"
    python_exe.parent.mkdir()
    python_exe.write_text("", encoding="utf-8")
    running_checks = iter([False, True])
    popen_calls = []
    events: list[tuple[str, dict]] = []

    monkeypatch.setattr(daemon, "load_pid", lambda: 0)
    monkeypatch.setattr(daemon, "_is_process_alive", lambda pid: False)
    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: next(running_checks))
    monkeypatch.setattr(daemon, "DAEMON_STDOUT_PATH", tmp_path / "daemon.out.log")
    monkeypatch.setattr(daemon, "DAEMON_STDERR_PATH", tmp_path / "daemon.err.log")
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(
        daemon.subprocess,
        "Popen",
        lambda args, **kwargs: popen_calls.append(args) or type("Proc", (), {"pid": 13579})(),
    )
    expected_runtime = daemon._select_daemon_python_runtime(str(python_exe))

    assert daemon.ensure_daemon_running(python_executable=str(python_exe)) is True

    assert popen_calls == [[expected_runtime["pythonExecutable"], "-m", "core.runtime_manager.cli", "daemon"]]
    if daemon.os.name == "nt":
        assert expected_runtime["pythonExecutable"] == str(python_exe.resolve())
        assert expected_runtime["noConsolePythonExecutable"] == ""
        assert expected_runtime["consoleFallbackReason"] == "pythonw_missing"
        assert expected_runtime["pythonLaunchPolicy"] == "source_python_hidden_creation_flags_fallback"
    assert events == [
        (
            "daemon.start_requested",
            {
                "launchPid": 13579,
                "pythonExecutable": expected_runtime["pythonExecutable"],
                "sourcePythonExecutable": expected_runtime["sourcePythonExecutable"],
                "noConsolePythonExecutable": expected_runtime["noConsolePythonExecutable"],
                "consoleWindowSuppressed": expected_runtime["consoleWindowSuppressed"],
                "consoleSuppressionMode": expected_runtime["consoleSuppressionMode"],
                "consoleFallbackReason": expected_runtime["consoleFallbackReason"],
                "pythonLaunchPolicy": expected_runtime["pythonLaunchPolicy"],
                "creationFlagNames": expected_runtime["creationFlagNames"],
            },
        )
    ]


def test_load_launcher_state_supports_utf8_bom(tmp_path, monkeypatch):
    launcher_state_path = tmp_path / "state.json"
    launcher_state_path.write_text(
        json.dumps({"backendPid": 28888, "browserManaged": False}),
        encoding="utf-8-sig",
    )
    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", launcher_state_path)

    state = workbench_controller._load_launcher_state()

    assert state["backendPid"] == 28888
    assert state["browserManaged"] is False


def test_observe_workbench_drops_stale_backend_pid(monkeypatch):
    monkeypatch.setattr(
        workbench_controller,
        "_load_launcher_state",
        lambda: {
            "url": "http://127.0.0.1:8000",
            "backendPid": 40904,
            "browserLaunchPid": 0,
            "browserWindowPid": 0,
            "browserManaged": False,
            "sessionId": "stale-no-browser",
        },
    )
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: False)
    monkeypatch.setattr(workbench_controller, "_is_backend_healthy", lambda url: False)
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 0)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: False)

    observation = workbench_controller.observe_workbench()

    assert observation["observedState"] == "closed"
    assert observation["backendPid"] == 0
    assert observation["backendAlive"] is False
    assert observation["backendObserved"] is False


def test_observe_workbench_fast_closes_stale_workbench_state_without_slow_probes(monkeypatch):
    monkeypatch.setattr(
        workbench_controller,
        "_load_launcher_state",
        lambda: {
            "sessionRole": "workbench",
            "url": "http://127.0.0.1:8000",
            "backendPid": 24932,
            "backendLaunchPid": 24932,
            "browserLaunchPid": 49816,
            "browserWindowPid": 49816,
            "workbenchBrowserLaunchPid": 49816,
            "workbenchBrowserWindowPid": 49816,
            "browserManaged": True,
            "launcherBrowserLaunchPid": 28296,
            "launcherBrowserWindowPid": 28296,
            "sessionId": "stale-workbench",
        },
    )
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: int(pid) == 28296)
    monkeypatch.setattr(workbench_controller, "_is_browser_window_alive", lambda pid: int(pid) == 28296)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: False)
    monkeypatch.setattr(
        workbench_controller,
        "_is_backend_healthy",
        lambda url: (_ for _ in ()).throw(AssertionError("stale closed state must not probe backend health")),
    )
    monkeypatch.setattr(
        workbench_controller,
        "_listening_pid_for_port",
        lambda port: (_ for _ in ()).throw(AssertionError("stale closed state must not scan port owner")),
    )
    monkeypatch.setattr(
        workbench_controller,
        "_recover_managed_browser_window_pid",
        lambda profile_dir: (_ for _ in ()).throw(AssertionError("stale closed state must not scan browser profile")),
    )

    observation = workbench_controller.observe_workbench(recover_browser_window=False)

    assert observation["observedState"] == "closed"
    assert observation["sessionRole"] == "launcher_control_surface"
    assert observation["sourceSessionRole"] == "workbench"
    assert observation["backendPid"] == 0
    assert observation["browserWindowPid"] == 0
    assert observation["backendPortListening"] is False
    assert observation["launcherBrowserWindowAlive"] is True
    assert observation["observationFastPath"] == "stale_workbench_pids_closed"


def test_observe_workbench_reports_orphaned_browser(monkeypatch):
    monkeypatch.setattr(
        workbench_controller,
        "_load_launcher_state",
        lambda: {
            "url": "http://127.0.0.1:8000",
            "backendPid": 42608,
            "backendLaunchPid": 42608,
            "browserLaunchPid": 12132,
            "browserWindowPid": 12132,
            "browserManaged": True,
            "sessionId": "orphaned-browser",
        },
    )
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: pid == 12132)
    monkeypatch.setattr(workbench_controller, "_is_browser_window_alive", lambda pid: int(pid) == 12132)
    monkeypatch.setattr(workbench_controller, "_is_backend_healthy", lambda url: False)
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 0)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: False)

    observation = workbench_controller.observe_workbench()

    assert observation["observedState"] == "open"
    assert observation["backendObserved"] is False
    assert observation["browserWindowAlive"] is True
    assert observation["backendMissing"] is True
    assert observation["frontendOrphaned"] is True
    assert observation["lifecycleConsistency"] == "orphaned_browser"


def test_observe_workbench_reports_managed_browser_missing_as_partial(monkeypatch):
    monkeypatch.setattr(
        workbench_controller,
        "_load_launcher_state",
        lambda: {
            "url": "http://127.0.0.1:8000",
            "backendPid": 25744,
            "backendLaunchPid": 25744,
            "browserLaunchPid": 39880,
            "browserWindowPid": 39880,
            "browserManaged": True,
            "sessionId": "managed-browser-missing",
        },
    )
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: int(pid) == 25744)
    monkeypatch.setattr(workbench_controller, "_is_backend_healthy", lambda url: True)
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 25744)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: True)
    monkeypatch.setattr(workbench_controller, "_repo_workbench_backend_kind", lambda pid: "managed_workbench_backend")
    monkeypatch.setattr(workbench_controller, "_recover_managed_browser_window_pid", lambda profile_dir: 0)

    observation = workbench_controller.observe_workbench()

    assert observation["observedState"] == "partial"
    assert observation["backendObserved"] is True
    assert observation["backendMissing"] is False
    assert observation["frontendOrphaned"] is False
    assert observation["browserManaged"] is True
    assert observation["windowProvider"] in {"none", "edge_app", "electron"}
    assert isinstance(observation["windowManaged"], bool)
    assert observation["browserManaged"] == (
        observation["windowProvider"] == "edge_app" and observation["windowManaged"]
    )
    assert observation["windowProfileDir"] == observation["browserProfileDir"]
    assert observation["windowId"] == 0
    assert observation["rendererProcessId"] == 0
    assert observation["browserWindowAlive"] is False
    assert observation["lifecycleConsistency"] == "browser_missing"


def test_observe_workbench_reports_backend_launch_pid(monkeypatch):
    monkeypatch.setattr(
        workbench_controller,
        "_load_launcher_state",
        lambda: {
            "url": "http://127.0.0.1:8000",
            "backendPid": 25744,
            "backendLaunchPid": 43460,
            "browserLaunchPid": 39880,
            "browserWindowPid": 39880,
            "browserManaged": True,
            "sessionId": "managed-browser",
        },
    )
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: pid in {25744, 39880})
    monkeypatch.setattr(workbench_controller, "_is_browser_window_alive", lambda pid: int(pid) == 39880)
    monkeypatch.setattr(workbench_controller, "_is_backend_healthy", lambda url: True)
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 25744)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: True)

    observation = workbench_controller.observe_workbench()

    assert observation["observedState"] == "open"
    assert observation["backendPid"] == 25744
    assert observation["backendLaunchPid"] == 43460


def test_observe_workbench_recovers_managed_browser_window_from_profile(monkeypatch, tmp_path):
    profile_dir = tmp_path / "workbench-app-profile"
    profile_dir.mkdir()
    monkeypatch.setattr(
        workbench_controller,
        "_load_launcher_state",
        lambda: {
            "url": "http://127.0.0.1:8000",
            "backendPid": 25744,
            "backendLaunchPid": 43460,
            "browserLaunchPid": 4500,
            "browserWindowPid": 4500,
            "workbenchBrowserProfileDir": str(profile_dir),
            "browserManaged": True,
            "sessionId": "managed-browser-remap",
        },
    )
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: pid in {25744, 4600})
    monkeypatch.setattr(workbench_controller, "_is_browser_window_alive", lambda pid: int(pid) == 4600)
    monkeypatch.setattr(workbench_controller, "_is_backend_healthy", lambda url: True)
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 25744)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: True)
    monkeypatch.setattr(
        workbench_controller,
        "managed_browser_process_payload",
        lambda **kwargs: {
            "supported": True,
            "profileDir": str(profile_dir),
            "count": 2,
            "items": [
                {
                    "pid": 4600,
                    "parentPid": 1,
                    "name": "msedge.exe",
                    "type": "browser",
                    "subtype": "",
                    "workingSetMB": 100,
                    "privateMB": 90,
                    "commandLinePreview": f"msedge.exe --user-data-dir={profile_dir} --app=http://127.0.0.1:8000",
                },
                {
                    "pid": 4601,
                    "parentPid": 4600,
                    "name": "msedge.exe",
                    "type": "renderer",
                    "subtype": "",
                    "workingSetMB": 60,
                    "privateMB": 50,
                    "commandLinePreview": "msedge.exe --type=renderer",
                },
            ],
        },
    )

    observation = workbench_controller.observe_workbench()

    assert observation["observedState"] == "open"
    assert observation["browserWindowPid"] == 4600
    assert observation["browserWindowAlive"] is True
    assert observation["browserWindowRecoveredPid"] == 4600
    assert observation["browserWindowRecoverySource"] == "managed_profile"
    assert observation["lifecycleConsistency"] == "consistent"


def test_observe_workbench_can_skip_backend_observed_browser_recovery(monkeypatch, tmp_path):
    profile_dir = tmp_path / "workbench-app-profile"
    profile_dir.mkdir()
    recovery_calls: list[str] = []
    monkeypatch.setattr(
        workbench_controller,
        "_load_launcher_state",
        lambda: {
            "url": "http://127.0.0.1:8000",
            "backendPid": 25744,
            "backendLaunchPid": 25744,
            "browserLaunchPid": 39880,
            "browserWindowPid": 39880,
            "workbenchBrowserProfileDir": str(profile_dir),
            "browserManaged": True,
            "sessionId": "managed-browser-missing",
        },
    )
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: int(pid) == 25744)
    monkeypatch.setattr(workbench_controller, "_is_backend_healthy", lambda url: True)
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 25744)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: True)
    monkeypatch.setattr(workbench_controller, "_repo_workbench_backend_kind", lambda pid: "managed_workbench_backend")

    def recover_browser_window(profile_dir: str) -> int:
        recovery_calls.append(profile_dir)
        return 4600

    monkeypatch.setattr(workbench_controller, "_recover_managed_browser_window_pid", recover_browser_window)

    observation = workbench_controller.observe_workbench(recover_browser_window_for_backend_observed=False)

    assert observation["observedState"] == "partial"
    assert observation["backendObserved"] is True
    assert observation["browserWindowAlive"] is False
    assert observation["browserWindowRecoveredPid"] == 0
    assert observation["browserWindowRecoverySource"] == ""
    assert recovery_calls == []


def test_observe_workbench_still_recovers_orphaned_browser_in_close_mode(monkeypatch, tmp_path):
    profile_dir = tmp_path / "workbench-app-profile"
    profile_dir.mkdir()
    monkeypatch.setattr(
        workbench_controller,
        "_load_launcher_state",
        lambda: {
            "url": "http://127.0.0.1:8000",
            "backendPid": 25744,
            "backendLaunchPid": 25744,
            "browserLaunchPid": 4500,
            "browserWindowPid": 4500,
            "workbenchBrowserProfileDir": str(profile_dir),
            "browserManaged": True,
            "sessionId": "managed-browser-orphaned",
        },
    )
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: int(pid) == 4600)
    monkeypatch.setattr(workbench_controller, "_is_browser_window_alive", lambda pid: int(pid) == 4600)
    monkeypatch.setattr(workbench_controller, "_is_backend_healthy", lambda url: False)
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 0)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: False)
    monkeypatch.setattr(workbench_controller, "_repo_workbench_backend_kind", lambda pid: "")
    monkeypatch.setattr(workbench_controller, "_recover_managed_browser_window_pid", lambda profile_dir: 4600)

    observation = workbench_controller.observe_workbench(recover_browser_window_for_backend_observed=False)

    assert observation["observedState"] == "open"
    assert observation["backendObserved"] is False
    assert observation["browserWindowAlive"] is True
    assert observation["browserWindowRecoveredPid"] == 4600
    assert observation["browserWindowRecoverySource"] == "managed_profile"
    assert observation["lifecycleConsistency"] == "orphaned_browser"


def test_score_browser_window_prefers_titled_workbench_over_blank_shell():
    titled_small = {
        "hwnd": 101,
        "title": "Vibelution 工作台",
        "visible": True,
        "iconic": False,
        "width": 320,
        "height": 240,
    }
    blank_large = {
        "hwnd": 202,
        "title": "",
        "visible": True,
        "iconic": False,
        "width": 1536,
        "height": 808,
    }
    assert workbench_controller._score_browser_window(titled_small) > workbench_controller._score_browser_window(blank_large)


def test_converge_browser_windows_closes_blank_shell_and_keeps_workbench(monkeypatch):
    candidates = [
        {
            "hwnd": 202,
            "title": "",
            "visible": True,
            "iconic": False,
            "width": 1536,
            "height": 808,
        },
        {
            "hwnd": 101,
            "title": "Vibelution 工作台",
            "visible": True,
            "iconic": False,
            "width": 320,
            "height": 240,
        },
    ]
    closed: list[int] = []
    focused: list[int] = []
    monkeypatch.setattr(workbench_controller.os, "name", "nt", raising=False)
    monkeypatch.setattr(workbench_controller, "_iter_browser_candidate_windows", lambda pid: list(candidates))
    monkeypatch.setattr(
        workbench_controller,
        "_close_browser_window_hwnd",
        lambda hwnd: closed.append(int(hwnd)) or True,
    )
    monkeypatch.setattr(
        workbench_controller,
        "_focus_browser_window_hwnd",
        lambda hwnd: focused.append(int(hwnd)) or True,
    )

    result = workbench_controller._converge_browser_windows(39060, focus_kept=True)

    assert result["keptHwnd"] == 101
    assert result["keptTitle"] == "Vibelution 工作台"
    assert result["closedHwnds"] == [202]
    assert result["candidateCount"] == 2
    assert result["changed"] is True
    assert focused == [101]


def test_is_browser_window_alive_converges_dual_frames(monkeypatch):
    monkeypatch.setattr(workbench_controller.os, "name", "nt", raising=False)
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: int(pid) == 39060)
    monkeypatch.setattr(
        workbench_controller,
        "_visible_top_level_window_handles",
        lambda pid: [202, 101] if int(pid) == 39060 else [],
    )
    converge_calls: list[int] = []

    def fake_converge(pid, focus_kept=True):
        converge_calls.append(int(pid))
        return {
            "pid": int(pid),
            "keptHwnd": 101,
            "keptTitle": "Vibelution 工作台",
            "closedHwnds": [202],
            "candidateCount": 2,
            "changed": True,
        }

    monkeypatch.setattr(workbench_controller, "_converge_browser_windows", fake_converge)

    assert workbench_controller._is_browser_window_alive(39060) is True
    assert converge_calls == [39060]


def test_is_browser_window_alive_accepts_minimized_titled_workbench_without_restoring(monkeypatch):
    minimized_workbench = {
        "hwnd": 303,
        "title": "Vibelution 工作台",
        "visible": True,
        "iconic": True,
        "width": 133,
        "height": 365,
    }
    monkeypatch.setattr(workbench_controller.os, "name", "nt", raising=False)
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: int(pid) == 40856)
    monkeypatch.setattr(
        workbench_controller,
        "_iter_browser_candidate_windows",
        lambda pid: [minimized_workbench] if int(pid) == 40856 else [],
    )
    monkeypatch.setattr(
        workbench_controller,
        "_restore_hidden_browser_windows",
        lambda pid: (_ for _ in ()).throw(AssertionError("minimized workbench must not be restored")),
    )

    assert workbench_controller._is_browser_window_alive(40856) is True


def test_snapshot_residual_excluded_pids_includes_backend_launch_tree_root():
    excluded = daemon._snapshot_residual_excluded_pids(
        {
            "backendPid": 25744,
            "backendLaunchPid": 43460,
            "backendPortOwnerPid": 25744,
            "browserLaunchPid": 39880,
            "browserWindowPid": 39880,
        },
        manager_pid=45904,
    )

    assert {25744, 43460, 39880, 45904}.issubset(excluded)


def test_snapshot_residual_excluded_pids_includes_active_backend_parent(monkeypatch):
    monkeypatch.setattr(
        daemon,
        "list_repo_runtime_processes",
        lambda project_root=None: [
            process_inventory.RuntimeProcess(
                pid=44052,
                parent_pid=48240,
                kind="unmanaged_workbench",
                name="python.exe",
                command_line="python scripts/web_workbench.py --port 8000 --no-browser",
                cwd="C:/repo",
                port=8000,
            ),
            process_inventory.RuntimeProcess(
                pid=32344,
                parent_pid=44052,
                kind="unmanaged_workbench",
                name="python.exe",
                command_line="python scripts/web_workbench.py --port 8000 --no-browser",
                cwd="C:/repo",
                port=8000,
            ),
        ],
    )

    excluded = daemon._snapshot_residual_excluded_pids(
        {
            "backendPid": 32344,
            "backendLaunchPid": 32344,
            "backendPortOwnerPid": 32344,
            "browserWindowPid": 37160,
        },
        manager_pid=26360,
    )

    assert {32344, 44052, 37160, 26360}.issubset(excluded)


def test_terminate_workbench_processes_reports_cleanup_stage_timings(monkeypatch, tmp_path):
    class FakeProc:
        def __init__(self, pid):
            self.pid = pid
            self.terminated = False
            self.killed = False

        def parent(self):
            return None

        def terminate(self):
            self.terminated = True

        def kill(self):
            self.killed = True

        def name(self):
            return f"proc-{self.pid}"

    root = tmp_path / "repo"
    profile_dir = tmp_path / "profile"
    repo_proc = process_inventory.RuntimeProcess(
        pid=101,
        parent_pid=1,
        kind="managed_workbench_backend",
        name="pythonw.exe",
        command_line="pythonw scripts/web_workbench.py --managed-by-launcher --port 8000",
        cwd=str(root),
        port=8000,
    )
    live_processes = {101: FakeProc(101), 202: FakeProc(202)}

    monkeypatch.setattr(process_inventory, "list_repo_runtime_processes", lambda project_root=None: [repo_proc])
    monkeypatch.setattr(
        process_inventory,
        "managed_browser_process_payload",
        lambda profile_dir, command_preview_chars=220: {
            "items": [{"pid": 202, "name": "msedge.exe", "kind": "managed_workbench_browser"}]
        },
    )
    monkeypatch.setattr(
        process_inventory,
        "_target_process_tree_pids",
        lambda candidates, *, excluded: {item.pid for item in candidates if item.pid not in excluded},
    )
    live_scan_count = {"value": 0}

    def fake_live_processes(pids):
        live_scan_count["value"] += 1
        if live_scan_count["value"] == 1:
            return [live_processes[pid] for pid in sorted(pids) if pid in live_processes]
        return []

    monkeypatch.setattr(process_inventory, "_live_processes", fake_live_processes)
    monkeypatch.setattr(process_inventory.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(process_inventory.psutil, "wait_procs", lambda processes, timeout: (list(processes), []))

    result = process_inventory.terminate_workbench_processes(
        project_root=root,
        browser_profile_dir=profile_dir,
        timeout_seconds=0.1,
        verify_remaining_with_inventory=False,
    )

    assert result["requested"] == [101, 202]
    assert result["terminated"] == [101, 202]
    assert result["processCounts"] == {
        "repoCandidates": 1,
        "browserCandidates": 1,
        "targetProcesses": 2,
        "liveTargets": 2,
        "remaining": 0,
    }
    assert {
        "candidateScanMs",
        "liveProcessCollectMs",
        "terminateSignalMs",
        "terminateWaitMs",
        "remainingCheckMs",
        "totalMs",
    } <= set(result["timingsMs"])
    assert result["timingsMs"]["totalMs"] >= 0


def test_terminate_workbench_processes_can_include_runtime_manager_daemon(monkeypatch, tmp_path):
    class FakeProc:
        def __init__(self, pid):
            self.pid = pid

        def parent(self):
            return None

        def terminate(self):
            return None

        def kill(self):
            return None

        def children(self, recursive=True):
            return []

    root = tmp_path / "repo"
    workbench = process_inventory.RuntimeProcess(
        pid=101,
        parent_pid=1,
        kind="managed_workbench_backend",
        name="pythonw.exe",
        command_line="pythonw scripts/web_workbench.py --managed-by-launcher --port 8000",
        cwd=str(root),
        port=8000,
    )
    daemon_proc = process_inventory.RuntimeProcess(
        pid=202,
        parent_pid=1,
        kind="runtime_manager_daemon",
        name="pythonw.exe",
        command_line="pythonw -m core.runtime_manager.cli daemon",
        cwd=str(root),
        port=0,
    )
    live = {101: FakeProc(101), 202: FakeProc(202)}
    monkeypatch.setattr(process_inventory, "list_repo_runtime_processes", lambda project_root=None, exclude_pids=None: [workbench, daemon_proc])
    monkeypatch.setattr(process_inventory, "_live_processes", lambda pids: [live[pid] for pid in sorted(pids) if pid in live])
    monkeypatch.setattr(process_inventory.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(process_inventory.psutil, "wait_procs", lambda processes, timeout: (list(processes), []))
    monkeypatch.setattr(process_inventory.psutil, "Process", lambda pid: live[int(pid)])

    kept = process_inventory.terminate_workbench_processes(project_root=root, timeout_seconds=0.1)
    recycled = process_inventory.terminate_workbench_processes(
        project_root=root,
        timeout_seconds=0.1,
        include_runtime_manager=True,
    )

    assert kept["requested"] == [101]
    assert recycled["requested"] == [101, 202]


def test_terminate_workbench_processes_uses_known_pids_without_inventory_scan(monkeypatch, tmp_path):
    class FakeChild:
        def __init__(self, pid):
            self.pid = pid

    class FakeProc:
        def __init__(self, pid, children=()):
            self.pid = pid
            self._children = [FakeChild(child) for child in children]
            self.terminated = False

        def children(self, recursive=True):
            return list(self._children)

        def parent(self):
            return None

        def terminate(self):
            self.terminated = True

        def kill(self):
            return None

        def name(self):
            return f"proc-{self.pid}"

    root = tmp_path / "repo"
    live = {4242: FakeProc(4242, children=(4243,)), 4243: FakeProc(4243)}

    def fail_inventory(**kwargs):
        raise AssertionError("known-pid close must not scan every process")

    monkeypatch.setattr(process_inventory, "list_repo_runtime_processes", fail_inventory)
    monkeypatch.setattr(
        process_inventory,
        "repo_runtime_process_for_pid",
        lambda pid, project_root=None: process_inventory.RuntimeProcess(
            pid=int(pid),
            parent_pid=1,
            kind="managed_workbench_backend",
            name="pythonw.exe",
            command_line="pythonw scripts/web_workbench.py --managed-by-launcher",
            cwd=str(root),
            port=8002,
        ),
    )
    monkeypatch.setattr(process_inventory.psutil, "Process", lambda pid: live[int(pid)])
    live_scan_count = {"value": 0}

    def fake_live_processes(pids):
        live_scan_count["value"] += 1
        if live_scan_count["value"] == 1:
            return [live[pid] for pid in sorted(pids) if pid in live]
        return []

    monkeypatch.setattr(process_inventory, "_live_processes", fake_live_processes)
    monkeypatch.setattr(process_inventory.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(process_inventory.psutil, "wait_procs", lambda processes, timeout: (list(processes), []))

    result = process_inventory.terminate_workbench_processes(
        project_root=root,
        known_pids=[4242],
        timeout_seconds=0.1,
        verify_remaining_with_inventory=False,
    )

    assert result["requested"] == [4242, 4243]
    assert result["terminated"] == [4242, 4243]
    assert result["processCounts"]["targetProcesses"] == 2
    assert result["candidateScan"] == "known_pids"


def test_terminate_workbench_processes_known_pids_include_runtime_manager_without_inventory_scan(monkeypatch, tmp_path):
    class FakeProc:
        def __init__(self, pid, children=()):
            self.pid = pid
            self._children = list(children)
            self.terminated = False

        def children(self, recursive=True):
            return list(self._children)

        def parent(self):
            return None

        def terminate(self):
            self.terminated = True

        def kill(self):
            return None

        def name(self):
            return f"proc-{self.pid}"

    root = tmp_path / "repo"
    live = {4242: FakeProc(4242), 5151: FakeProc(5151)}
    inventory_calls = {"count": 0}

    def fail_inventory(**kwargs):
        inventory_calls["count"] += 1
        raise AssertionError("known runtime-manager pid must not trigger full inventory scan")

    def classify_pid(pid, project_root=None):
        if int(pid) == 4242:
            return process_inventory.RuntimeProcess(
                pid=4242,
                parent_pid=1,
                kind="managed_workbench_backend",
                name="pythonw.exe",
                command_line="pythonw scripts/web_workbench.py --managed-by-launcher",
                cwd=str(root),
                port=8002,
            )
        if int(pid) == 5151:
            return process_inventory.RuntimeProcess(
                pid=5151,
                parent_pid=1,
                kind="runtime_manager_daemon",
                name="pythonw.exe",
                command_line="pythonw -m core.runtime_manager.cli daemon",
                cwd=str(root),
                port=0,
            )
        return None

    monkeypatch.setattr(process_inventory, "list_repo_runtime_processes", fail_inventory)
    monkeypatch.setattr(process_inventory, "repo_runtime_process_for_pid", classify_pid)
    monkeypatch.setattr(process_inventory.psutil, "Process", lambda pid: live[int(pid)])
    monkeypatch.setattr(process_inventory, "_live_processes", lambda pids: [live[pid] for pid in sorted(pids) if pid in live])
    monkeypatch.setattr(process_inventory.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(process_inventory.psutil, "wait_procs", lambda processes, timeout: (list(processes), []))

    result = process_inventory.terminate_workbench_processes(
        project_root=root,
        known_pids=[4242, 5151],
        include_runtime_manager=True,
        timeout_seconds=0.1,
        verify_remaining_with_inventory=False,
    )

    assert inventory_calls["count"] == 0
    assert result["candidateScan"] == "known_pids"
    assert result["requested"] == [4242, 5151]


@pytest.fixture
def no_active_electron_desktop_session(monkeypatch):
    monkeypatch.setattr(workbench_controller, "_latest_active_electron_desktop_session", lambda: None)
    monkeypatch.setattr(workbench_controller, "_packaged_electron_desktop_executable", lambda: None)
    monkeypatch.setattr(workbench_controller, "_checkout_electron_launch_command", lambda **_kwargs: None)
    monkeypatch.setattr(workbench_controller, "_live_electron_owner_pid", lambda: 0)
    monkeypatch.setattr(workbench_controller, "_electron_main_orchestrates_windows", lambda: False)


def test_packaged_electron_launch_requests_workbench_from_primary_instance(monkeypatch, tmp_path):
    captured: dict[str, object] = {}

    class FakeProcess:
        pass

    def fake_popen(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return FakeProcess()

    executable = tmp_path / "Vibelution.exe"
    monkeypatch.setattr(workbench_controller.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(workbench_controller, "_electron_bootstrap_python_executable", lambda: "python.exe")

    process = workbench_controller._launch_packaged_electron_desktop(executable=executable, env={"BASE": "1"})

    assert isinstance(process, FakeProcess)
    assert captured["args"] == [
        str(executable),
        "--workspace",
        str(workbench_controller.PROJECT_ROOT),
        "--open-workbench",
    ]
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["env"]["VIBELUTION_WORKSPACE_ROOT"] == str(workbench_controller.PROJECT_ROOT)
    assert kwargs["env"]["VIBELUTION_PYTHON_PATH"] == "python.exe"
    assert kwargs["env"]["VIBELUTION_INSTANCE_SHORT_NAME"]
    assert kwargs["shell"] is False
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL


def test_packaged_electron_bootstrap_collects_stage_timings_without_persisting_each_stage(monkeypatch, tmp_path):
    events: list[tuple[str, dict]] = []

    class FakeProcess:
        pid = 43210

        @staticmethod
        def poll():
            return None

    monkeypatch.setattr(
        workbench_controller,
        "_packaged_electron_desktop_executable",
        lambda: tmp_path / "Vibelution.exe",
    )
    monkeypatch.setattr(
        workbench_controller,
        "_launch_packaged_electron_desktop",
        lambda **_kwargs: FakeProcess(),
    )
    monkeypatch.setattr(
        workbench_controller,
        "_await_electron_desktop_session",
        lambda _process: {"desktopSessionId": "desktop-session-1"},
    )
    monkeypatch.setattr(
        workbench_controller,
        "_submit_electron_window_action",
        lambda **_kwargs: {"status": "accepted"},
    )
    monkeypatch.setattr(
        workbench_controller,
        "_await_electron_workbench_open",
        lambda _process, **_kwargs: {"desktopSessionId": "desktop-session-1", "revision": 7},
    )
    monkeypatch.setattr(
        workbench_controller,
        "_record_launcher_action_event",
        lambda event_type, **payload: events.append((event_type, payload)),
    )
    telemetry = {
        "startupTraceId": "startup-test-1",
        "timingsMs": {},
        "failureStage": "",
    }

    result = workbench_controller._bootstrap_packaged_electron_workbench(
        env={"VIBELUTION_STARTUP_TRACE_ID": "startup-test-1"},
        action="internal-start",
        no_browser=True,
        startup_telemetry=telemetry,
    )

    assert result["desktopSessionId"] == "desktop-session-1"
    assert result["desktopSessionRevision"] == 7
    assert telemetry["failureStage"] == ""
    assert {
        "electronProcessSpawnMs",
        "desktopSessionRegistrationMs",
        "desktopActionSubmitMs",
        "workbenchWindowOpenMs",
        "electronFirstStartTotalMs",
    }.issubset(telemetry["timingsMs"])
    assert events == []


def test_packaged_electron_bootstrap_collects_failure_stage_without_persisting_before_cleanup(monkeypatch, tmp_path):
    events: list[tuple[str, dict]] = []
    terminated: list[int] = []

    class FakeProcess:
        pid = 43211

        @staticmethod
        def poll():
            return None

    monkeypatch.setattr(
        workbench_controller,
        "_packaged_electron_desktop_executable",
        lambda: tmp_path / "Vibelution.exe",
    )
    monkeypatch.setattr(
        workbench_controller,
        "_launch_packaged_electron_desktop",
        lambda **_kwargs: FakeProcess(),
    )
    monkeypatch.setattr(
        workbench_controller,
        "_await_electron_desktop_session",
        lambda _process: (_ for _ in ()).throw(RuntimeError("desktop session timeout")),
    )
    monkeypatch.setattr(
        workbench_controller,
        "_terminate_packaged_electron_after_failed_bootstrap",
        lambda process: terminated.append(process.pid),
    )
    monkeypatch.setattr(
        workbench_controller,
        "_record_launcher_action_event",
        lambda event_type, **payload: events.append((event_type, payload)),
    )
    telemetry = {
        "startupTraceId": "startup-test-failure",
        "timingsMs": {},
        "failureStage": "",
    }

    with pytest.raises(RuntimeError, match="desktop session timeout"):
        workbench_controller._bootstrap_packaged_electron_workbench(
            env={"VIBELUTION_STARTUP_TRACE_ID": "startup-test-failure"},
            action="internal-start",
            no_browser=True,
            startup_telemetry=telemetry,
        )

    assert telemetry["failureStage"] == "desktop_session_registration"
    assert terminated == [43211]
    assert events == []


def test_electron_session_bootstrap_waits_for_primary_instance_handoff(monkeypatch):
    sessions = iter([None, {"desktopSessionId": "electron-primary"}])

    class ExitedSecondInstance:
        returncode = 0

        @staticmethod
        def poll():
            return 0

    monkeypatch.setattr(
        workbench_controller,
        "_latest_active_electron_desktop_session",
        lambda: next(sessions),
    )
    monkeypatch.setattr(workbench_controller.time, "sleep", lambda _seconds: None)

    session = workbench_controller._await_electron_desktop_session(
        ExitedSecondInstance(),
        timeout_seconds=0.1,
    )

    assert session["desktopSessionId"] == "electron-primary"


def test_electron_workbench_open_waits_for_primary_instance_after_handoff(monkeypatch):
    sessions = iter(
        [
            {"windows": {"workbench": {"open": False}}},
            {"desktopSessionId": "electron-primary", "windows": {"workbench": {"open": True}}},
        ]
    )

    class ExitedSecondInstance:
        returncode = 0

        @staticmethod
        def poll():
            return 0

    monkeypatch.setattr(desktop_session_store, "get_desktop_session", lambda _session_id: next(sessions))
    monkeypatch.setattr(workbench_controller.time, "sleep", lambda _seconds: None)

    session = workbench_controller._await_electron_workbench_open(
        ExitedSecondInstance(),
        desktop_session_id="electron-primary",
        timeout_seconds=0.1,
    )

    assert session["desktopSessionId"] == "electron-primary"


def test_run_launcher_action_passes_configured_port_to_launcher_env(monkeypatch, no_active_electron_desktop_session):
    captured = {}
    events: list[tuple[str, dict]] = []

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            captured["kwargs"] = kwargs
            kwargs["stdout"].write(b"ok\n")
            kwargs["stdout"].flush()

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(workbench_controller, "configured_backend_port", lambda: 9101)
    monkeypatch.setattr(workbench_controller.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda event_type, payload, **_kwargs: events.append((event_type, payload)),
    )

    result = workbench_controller.run_launcher_action("internal-start", no_browser=True)

    assert result.returncode == 0
    assert captured["kwargs"]["env"]["VIBELUTION_PORT"] == "9101"
    assert captured["kwargs"]["env"]["VIBELUTION_STARTUP_TRACE_ID"].startswith("launcher-startup-")
    requested = _event_payload(events, "launcher.action.requested")
    completed = _event_payload(events, "launcher.action.completed")
    summary = _event_payload(events, "launcher.action.startup_summary")
    assert requested["startupTraceId"] == completed["startupTraceId"] == summary["startupTraceId"]
    assert completed["durationMs"] >= 0
    assert summary["outcome"] == "succeeded"
    assert summary["failureStage"] == ""
    assert summary["timingsMs"]["launcherControlPlaneBackendReadyMs"] >= 0
    assert [event_type for event_type, _payload in events].count("launcher.action.startup_summary") == 1
    assert "command" not in summary
    assert "prompt" not in summary
    assert result.startup_telemetry["startupTraceId"] == summary["startupTraceId"]


def test_run_launcher_action_emits_final_summary_when_control_plane_bootstrap_fails(
    monkeypatch,
    no_active_electron_desktop_session,
):
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        workbench_controller,
        "_run_captured_launcher_process",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("bootstrap failed")),
    )
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda event_type, payload, **_kwargs: events.append((event_type, payload)),
    )

    with pytest.raises(RuntimeError, match="bootstrap failed"):
        workbench_controller.run_launcher_action("internal-start", no_browser=True)

    summary = _event_payload(events, "launcher.action.startup_summary")
    assert summary["outcome"] == "failed"
    assert summary["failureStage"] == "launcher_control_plane_backend_ready"
    assert summary["errorType"] == "RuntimeError"
    assert summary["durationMs"] >= 0


def test_run_launcher_action_routes_active_electron_session_to_desktop_action(monkeypatch):
    captured = {}
    events: list[tuple[str, dict]] = []
    submitted: list[dict] = []

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            kwargs["stdout"].write(b"ok\n")
            kwargs["stdout"].flush()

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(
        workbench_controller,
        "_latest_active_electron_desktop_session",
        lambda: {"desktopSessionId": "electron-session-1"},
    )
    # ``inspect_desktop_shell`` shells out to git; the FakeProcess below replaces
    # the shared subprocess.Popen, so pin the packaged probe instead of letting a
    # git child land in the fake.
    monkeypatch.setattr(workbench_controller, "_packaged_electron_desktop_executable", lambda: None)
    monkeypatch.setattr(workbench_controller, "_electron_main_orchestrates_windows", lambda: False)
    monkeypatch.setattr(workbench_controller, "_live_electron_owner_pid", lambda: 0)
    monkeypatch.setattr(
        workbench_controller,
        "observe_workbench",
        lambda **_kwargs: {
            "backendHealthy": False,
            "backendObserved": False,
            "backendPortConflict": False,
        },
    )
    monkeypatch.setattr(
        workbench_controller,
        "_submit_electron_window_action",
        lambda **kwargs: submitted.append(kwargs)
        or {"status": "accepted", "action": kwargs["action"], "intentId": "intent-open-runtime"},
    )
    monkeypatch.setattr(
        workbench_controller,
        "_await_electron_window_action_confirmed",
        lambda **_kwargs: {"desktopSessionId": "electron-session-1", "revision": 2},
    )
    monkeypatch.setattr(workbench_controller.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda event_type, payload, **_kwargs: events.append((event_type, payload)),
    )

    result = workbench_controller.run_launcher_action("internal-start")

    assert result.returncode == 0
    assert "--no-browser" in captured["args"][0]
    assert submitted == [
        {
            "action": "open_workbench",
            "reason": "internal-start:electron_window_provider",
            "session": {"desktopSessionId": "electron-session-1"},
        }
    ]
    assert [event_type for event_type, _payload in events] == [
        "launcher.action.requested",
        "launcher.action.electron_desktop_action_submitted",
        "launcher.action.completed",
        "launcher.action.startup_summary",
    ]


def test_desktop_shell_visible_window_route_prefers_live_shell_then_packaged_entry(monkeypatch, tmp_path):
    exe = tmp_path / "Vibelution.exe"
    exe.write_text("", encoding="utf-8")

    monkeypatch.setattr(workbench_controller, "_latest_active_electron_desktop_session", lambda: {})
    monkeypatch.setattr(workbench_controller, "_live_electron_owner_pid", lambda: 4321)
    monkeypatch.setattr(workbench_controller, "_resolve_live_electron_executable", lambda _session=None: exe)

    route = workbench_controller.desktop_shell_visible_window_route()
    assert route["available"] is True
    assert route["reason"] == "live_desktop_shell"
    assert route["executable"] == str(exe)

    monkeypatch.setattr(workbench_controller, "_live_electron_owner_pid", lambda: 0)
    monkeypatch.setattr(workbench_controller, "_packaged_electron_desktop_executable", lambda: exe)
    monkeypatch.setattr(workbench_controller, "_packaged_electron_is_current_checkout", lambda: True)

    route = workbench_controller.desktop_shell_visible_window_route()
    assert route["available"] is True
    assert route["reason"] == "packaged_shell_bootstrap"
    assert route["executable"] == str(exe)

    monkeypatch.setattr(workbench_controller, "_packaged_electron_is_current_checkout", lambda: False)

    route = workbench_controller.desktop_shell_visible_window_route()
    assert route["available"] is False
    assert route["reason"] == "packaged_shell_launch_blocking"

    monkeypatch.setattr(workbench_controller, "_packaged_electron_desktop_executable", lambda: None)

    route = workbench_controller.desktop_shell_visible_window_route()
    assert route["available"] is False
    assert route["reason"] == "packaged_entry_missing"


def test_open_workbench_window_prefers_the_live_shell_action_channel(monkeypatch, tmp_path):
    exe = tmp_path / "Vibelution.exe"
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        workbench_controller,
        "desktop_shell_visible_window_route",
        lambda: {"available": True, "reason": "live_desktop_shell", "executable": str(exe)},
    )
    monkeypatch.setattr(
        workbench_controller,
        "_latest_active_electron_desktop_session",
        lambda: {"desktopSessionId": "electron-4242-abcd", "revision": 4},
    )
    submitted: list[dict] = []
    monkeypatch.setattr(
        workbench_controller,
        "_submit_electron_window_action",
        lambda **kwargs: submitted.append(kwargs) or {"status": "accepted", "intentId": "intent-live-open"},
    )
    monkeypatch.setattr(
        workbench_controller,
        "_await_electron_window_action_confirmed",
        lambda **_kwargs: {"desktopSessionId": "electron-4242-abcd", "revision": 5},
    )
    monkeypatch.setattr(
        workbench_controller,
        "_signal_live_electron_open_workbench",
        lambda **_kwargs: pytest.fail("a live shell that confirms the action must not be signaled again"),
    )

    result = workbench_controller.open_workbench_window_via_desktop_shell()

    assert result["opened"] is True
    assert result["reason"] == "live_desktop_shell:desktop_action"
    assert [entry["action"] for entry in submitted] == ["open_workbench"]


def test_open_workbench_window_falls_back_to_the_signal_when_the_action_is_unconfirmed(monkeypatch, tmp_path):
    exe = tmp_path / "Vibelution.exe"
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        workbench_controller,
        "desktop_shell_visible_window_route",
        lambda: {"available": True, "reason": "live_desktop_shell", "executable": str(exe)},
    )
    monkeypatch.setattr(
        workbench_controller,
        "_latest_active_electron_desktop_session",
        lambda: {"desktopSessionId": "electron-4242-abcd", "revision": 4},
    )
    monkeypatch.setattr(
        workbench_controller,
        "_submit_electron_window_action",
        lambda **_kwargs: {"status": "accepted", "intentId": "intent-live-open"},
    )
    monkeypatch.setattr(
        workbench_controller,
        "_await_electron_window_action_confirmed",
        lambda **_kwargs: (_ for _ in ()).throw(TimeoutError("no ack")),
    )
    signaled: list[Path] = []
    monkeypatch.setattr(
        workbench_controller,
        "_signal_live_electron_open_workbench",
        lambda *, executable, **_kwargs: signaled.append(executable),
    )

    result = workbench_controller.open_workbench_window_via_desktop_shell()

    # A shell that never claims the action (for example before its control plane
    # attaches) must still be reachable through the argv handoff.
    assert result["opened"] is True
    assert signaled == [exe]


def test_open_workbench_window_skips_the_action_channel_without_a_live_session(monkeypatch, tmp_path):
    exe = tmp_path / "Vibelution.exe"
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        workbench_controller,
        "desktop_shell_visible_window_route",
        lambda: {"available": True, "reason": "packaged_shell_bootstrap", "executable": str(exe)},
    )
    monkeypatch.setattr(workbench_controller, "_latest_active_electron_desktop_session", dict)
    monkeypatch.setattr(
        workbench_controller,
        "_submit_electron_window_action",
        lambda **_kwargs: pytest.fail("no live shell can claim a desktop action"),
    )
    signaled: list[Path] = []
    monkeypatch.setattr(
        workbench_controller,
        "_signal_live_electron_open_workbench",
        lambda *, executable, **_kwargs: signaled.append(executable),
    )

    result = workbench_controller.open_workbench_window_via_desktop_shell()

    assert result["opened"] is True
    assert signaled == [exe]


def test_open_workbench_window_via_desktop_shell_reports_a_refused_signal(monkeypatch, tmp_path):
    exe = tmp_path / "Vibelution.exe"
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        workbench_controller,
        "desktop_shell_visible_window_route",
        lambda: {"available": True, "reason": "live_desktop_shell", "executable": str(exe)},
    )
    monkeypatch.setattr(workbench_controller, "_latest_active_electron_desktop_session", dict)
    monkeypatch.setattr(
        workbench_controller,
        "_signal_live_electron_open_workbench",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("exit code 3")),
    )

    result = workbench_controller.open_workbench_window_via_desktop_shell()

    assert result["opened"] is False
    assert result["reason"] == "desktop_shell_signal_failed:RuntimeError"
    assert result["executable"] == str(exe)


def test_run_launcher_action_degrades_to_headless_when_no_desktop_shell_can_own_a_window(
    monkeypatch,
    no_active_electron_desktop_session,
):
    """2026-11-10: a missing/stale shell used to abort the whole start.

    ``internal-start`` must still bring the backend up and record why the visible
    window was skipped: the tray and the assistant window poll that backend, and
    failing closed here is what left the product unable to run at all.
    """

    events: list[tuple[str, dict]] = []
    captured: dict = {}

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            kwargs["stdout"].write(b"ok\n")
            kwargs["stdout"].flush()

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(workbench_controller.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda event_type, payload, **_kwargs: events.append((event_type, payload)),
    )

    result = workbench_controller.run_launcher_action("internal-start")

    assert result.returncode == 0
    assert "--no-browser" in captured["args"][0]
    degraded = _event_payload(events, "launcher.action.electron_window_degraded")
    assert degraded["electronWindowGuardReason"] == "packaged_entry_missing"
    summary = _event_payload(events, "launcher.action.startup_summary")
    assert summary["electronWindowDegraded"] is True
    assert summary["electronWindowGuardReason"] == "packaged_entry_missing"
    assert summary["outcome"] == "succeeded"
    assert result.startup_telemetry["electronWindowDegraded"] is True


def test_run_launcher_action_preserves_explicit_port_env_override(monkeypatch, no_active_electron_desktop_session):
    captured = {}
    events: list[tuple[str, dict]] = []

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            captured["kwargs"] = kwargs
            kwargs["stdout"].write(b"ok\n")
            kwargs["stdout"].flush()

        def wait(self, timeout=None):
            return 0

    monkeypatch.setenv("VIBELUTION_PORT", "9123")
    monkeypatch.setattr(workbench_controller, "configured_backend_port", lambda: 9101)
    monkeypatch.setattr(workbench_controller.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda event_type, payload, **_kwargs: events.append((event_type, payload)),
    )

    result = workbench_controller.run_launcher_action("internal-start", no_browser=True)

    assert result.returncode == 0
    assert captured["kwargs"]["env"]["VIBELUTION_PORT"] == "9123"
    completed = _event_payload(events, "launcher.action.completed")
    assert completed["portSet"] is True


def test_run_launcher_action_falls_back_to_configured_port_when_explicit_env_invalid(
    monkeypatch, no_active_electron_desktop_session
):
    captured = {}

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            captured["kwargs"] = kwargs
            kwargs["stdout"].write(b"ok\n")
            kwargs["stdout"].flush()

        def wait(self, timeout=None):
            return 0

    monkeypatch.setenv("VIBELUTION_PORT", "not-a-port")
    monkeypatch.setattr(workbench_controller, "configured_backend_port", lambda: 9101)
    monkeypatch.setattr(workbench_controller.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda event_type, payload, **_kwargs: None,
    )

    result = workbench_controller.run_launcher_action("internal-start", no_browser=True)

    assert result.returncode == 0
    assert captured["kwargs"]["env"]["VIBELUTION_PORT"] == "9101"


@pytest.mark.skipif(os.name != "nt", reason="monkeypatches os.name=nt; pathlib still dispatches PosixPath on macOS")
def test_run_launcher_action_uses_python_adapter_without_detached_process(
    monkeypatch, no_active_electron_desktop_session
):
    captured = {}

    class DummyStartupInfo:
        def __init__(self):
            self.dwFlags = 0
            self.wShowWindow = -1

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            captured["kwargs"] = kwargs
            kwargs["stdout"].write(b"ok\n")
            kwargs["stdout"].flush()

        def wait(self, timeout=None):
            captured["wait_called"] = True
            return 0

    monkeypatch.setattr(workbench_controller.os, "name", "nt", raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "DETACHED_PROCESS", 0x00000008, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "STARTF_USESHOWWINDOW", 0x00000001, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "SW_HIDE", 0, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "STARTUPINFO", DummyStartupInfo, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "Popen", FakeProcess)

    result = workbench_controller.run_launcher_action("internal-start", no_browser=True)

    assert result.returncode == 0
    assert captured["wait_called"] is True
    assert not captured["kwargs"]["creationflags"] & 0x00000008
    assert captured["kwargs"]["creationflags"] & 0x00000200
    assert captured["kwargs"]["creationflags"] & 0x08000000
    startupinfo = captured["kwargs"]["startupinfo"]
    assert isinstance(startupinfo, DummyStartupInfo)
    assert startupinfo.dwFlags & 0x00000001
    assert startupinfo.wShowWindow == 0


@pytest.mark.skipif(os.name != "nt", reason="monkeypatches os.name=nt; pathlib still dispatches PosixPath on macOS")
def test_run_launcher_action_events_report_hidden_waitable_launch(monkeypatch, no_active_electron_desktop_session):
    events: list[tuple[str, dict]] = []

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            kwargs["stdout"].write(b"ok\n")
            kwargs["stdout"].flush()

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(workbench_controller.os, "name", "nt", raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "DETACHED_PROCESS", 0x00000008, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda event_type, payload, **_kwargs: events.append((event_type, payload)),
    )

    result = workbench_controller.run_launcher_action("internal-start", no_browser=True)

    assert result.returncode == 0
    requested = _event_payload(events, "launcher.action.requested")
    completed = _event_payload(events, "launcher.action.completed")
    assert requested["adapter"] == "python"
    assert requested["launcherLaunchApi"] == "python_no_console_waitable_popen"
    assert "DETACHED_PROCESS" not in requested["creationFlagNames"]
    assert completed["adapter"] == "python"
    assert completed["launcherLaunchApi"] == "python_no_console_waitable_popen"
    assert "DETACHED_PROCESS" not in completed["creationFlagNames"]


@pytest.mark.skipif(os.name != "nt", reason="monkeypatches os.name=nt; pathlib still dispatches PosixPath on macOS")
def test_run_launcher_action_cancelable_path_remains_waitable_on_windows(
    monkeypatch, no_active_electron_desktop_session
):
    captured = {}

    class DummyStartupInfo:
        def __init__(self):
            self.dwFlags = 0
            self.wShowWindow = -1

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            self._poll_count = 0
            kwargs["stdout"].write(b"ready\n")
            kwargs["stdout"].flush()

        def poll(self):
            self._poll_count += 1
            return None if self._poll_count == 1 else 0

        def terminate(self):
            raise AssertionError("process should not be terminated")

        def kill(self):
            raise AssertionError("process should not be killed")

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(workbench_controller.os, "name", "nt", raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "DETACHED_PROCESS", 0x00000008, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "STARTF_USESHOWWINDOW", 0x00000001, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "SW_HIDE", 0, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "STARTUPINFO", DummyStartupInfo, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(workbench_controller.time, "sleep", lambda _seconds: None)

    result = workbench_controller.run_launcher_action("internal-start", no_browser=True, cancel_check=lambda: False)

    assert result.returncode == 0
    assert result.stdout == "ready\n"
    assert not captured["kwargs"]["creationflags"] & 0x00000008
    assert captured["kwargs"]["creationflags"] & 0x00000200
    assert captured["kwargs"]["creationflags"] & 0x08000000
    startupinfo = captured["kwargs"]["startupinfo"]
    assert isinstance(startupinfo, DummyStartupInfo)
    assert startupinfo.dwFlags & 0x00000001
    assert startupinfo.wShowWindow == 0


def test_listening_pid_probe_hides_powershell_adapter_without_detached_process(monkeypatch):
    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="12345\n", stderr="")

    monkeypatch.setattr(workbench_controller.os, "name", "nt", raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "DETACHED_PROCESS", 0x00000008, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(workbench_controller.subprocess, "run", fake_run)

    pid = workbench_controller._listening_pid_for_port_windows(8000)

    assert pid == 12345
    assert captured["args"][:5] == ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command"]
    # CREATE_NO_WINDOW must not be paired with DETACHED_PROCESS (MSDN ignores it).
    assert not (captured["kwargs"]["creationflags"] & 0x00000008)
    assert captured["kwargs"]["creationflags"] & 0x00000200
    assert captured["kwargs"]["creationflags"] & 0x08000000
    assert captured["kwargs"]["stdin"] is subprocess.DEVNULL


def test_handle_open_workbench_restarts_headless_session(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-05-19T09:00:00+00:00")
    observations = _repeat_last(
        [
            {
                "observedState": "open",
                "launcherStatePresent": True,
                "browserManaged": False,
                "browserWindowAlive": False,
                "backendPid": 28888,
                "browserLaunchPid": 0,
                "browserWindowPid": 0,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPortListening": True,
                "backendPortOwnerPid": 28888,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "sessionId": "headless-session",
                "url": "http://127.0.0.1:8000",
            },
            {
                "observedState": "open",
                "launcherStatePresent": True,
                "browserManaged": True,
                "browserWindowAlive": True,
                "windowProvider": "electron",
                "windowManaged": True,
                "backendPid": 28888,
                "browserLaunchPid": 4500,
                "browserWindowPid": 4500,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPortListening": True,
                "backendPortOwnerPid": 28888,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "sessionId": "browser-session",
                "url": "http://127.0.0.1:8000",
            },
            {
                "observedState": "open",
                "launcherStatePresent": True,
                "browserManaged": True,
                "browserWindowAlive": True,
                "windowProvider": "electron",
                "windowManaged": True,
                "backendPid": 28888,
                "browserLaunchPid": 4500,
                "browserWindowPid": 4500,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPortListening": True,
                "backendPortOwnerPid": 28888,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "sessionId": "browser-session",
                "url": "http://127.0.0.1:8000",
            },
        ]
    )
    monkeypatch.setattr(daemon, "observe_workbench", observations)
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})

    opened = {}
    events = []
    launcher_state_syncs = []

    def fake_open_workbench(*, no_browser: bool, cancel_check=None):
        opened["no_browser"] = no_browser
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        completed.startup_telemetry = {
            "startupTraceId": "launcher-startup-test",
            "outcome": "succeeded",
            "failureStage": "",
            "timingsMs": {
                "launcherControlPlaneBackendReadyMs": 12.5,
                "desktopSessionRegistrationMs": 4.0,
            },
        }
        return completed

    monkeypatch.setattr(daemon, "open_workbench", fake_open_workbench)
    monkeypatch.setattr(
        daemon,
        "persist_workbench_launcher_state_after_open",
        lambda observation, **kwargs: launcher_state_syncs.append((dict(observation), kwargs))
        or {"updatedState": True, "reason": "workbench_open"},
    )
    monkeypatch.setattr(daemon, "_start_background_thread", lambda **kwargs: None)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    result = runtime_daemon._handle_open_workbench(command_id="cmd-open", args={})

    assert result["ok"] is True
    assert result["message"] == "Workbench opened."
    assert opened == {"no_browser": False}
    assert result["lifecycleTimingsMs"]["frontendBuildPreflight"]["skipped"] is True
    assert result["lifecycleTimingsMs"]["launcherStartup"] == {
        "startupTraceId": "launcher-startup-test",
        "outcome": "succeeded",
        "failureStage": "",
        "timingsMs": {
            "launcherControlPlaneBackendReadyMs": 12.5,
            "desktopSessionRegistrationMs": 4.0,
        },
    }
    success_payload = _event_payload(events, "workbench.open.verification_succeeded")
    assert success_payload | {
        "attempts": 1,
        "commandId": "cmd-open",
        "noBrowser": False,
        "observedState": "open",
        "launcherStatePresent": True,
        "backendPid": 28888,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPort": 0,
        "backendPortListening": True,
        "backendPortOwnerPid": 28888,
        "backendPortOwnerTrusted": True,
        "backendPortConflict": False,
        "browserManaged": True,
        "browserWindowPid": 4500,
        "browserWindowAlive": True,
        "url": "http://127.0.0.1:8000",
        "healthUrl": "",
        "backendReady": True,
        "backendReadySource": "health_probe",
    } == success_payload
    backup_event = _event_payload(events, "workbench.stable_backup.queued")
    assert backup_event["commandId"] == "cmd-open"
    assert backup_event["reason"] == "launcher_open_success"
    assert result["stableBackup"]["status"] == "queued"
    assert result["stableBackup"]["mode"] == "background"
    assert result["launcherStateSync"]["updatedState"] is True
    assert launcher_state_syncs[0][0]["sessionId"] == "browser-session"
    assert launcher_state_syncs[0][1] == {
        "last_reason": "explicit_open",
        "last_source": "runtime_manager",
    }


def test_handle_open_workbench_restarts_when_frontend_release_was_published(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }
    observation = {
        "observedState": "open",
        "launcherStatePresent": True,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPortListening": True,
        "backendPortOwnerTrusted": True,
        "backendPortConflict": False,
        "browserManaged": False,
        "browserWindowAlive": False,
    }
    calls = []
    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", lambda: dict(observation))
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(
        daemon,
        "_preflight_frontend_build_for_restart",
        lambda *_args, **_kwargs: {"skipped": False, "buildKey": "new-build"},
    )
    monkeypatch.setattr(
        runtime_daemon,
        "_block_lifecycle_command_if_active_work",
        lambda **kwargs: calls.append(("guard", kwargs)) or None,
    )
    monkeypatch.setattr(
        runtime_daemon,
        "_perform_restart_workbench",
        lambda **kwargs: calls.append(("restart", kwargs)) or {"closeStrategy": "verified"},
    )
    monkeypatch.setattr(
        daemon,
        "open_workbench",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("published release must not use open fast path")),
    )

    result = runtime_daemon._handle_open_workbench(command_id="cmd-open", args={})

    assert result["ok"] is True
    assert result["message"] == "Workbench restarted after publishing the latest frontend release."
    assert calls[0][0] == "guard"
    assert calls[0][1]["command_type"] == "restart_workbench"
    assert calls[1][0] == "restart"
    assert calls[1][1]["args"]["skipFrontendBuildPreflight"] is True
    assert result["buildPreflight"]["skipped"] is False


def test_handle_open_workbench_restarts_when_probe_lags_behind_open_workbench(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }
    calls = []
    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", lambda *args, **kwargs: {"observedState": "closed"})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(
        daemon,
        "_preflight_frontend_build_for_restart",
        lambda *_args, **_kwargs: {"skipped": False, "buildKey": "new-build"},
    )
    monkeypatch.setattr(
        runtime_daemon,
        "_block_lifecycle_command_if_active_work",
        lambda **kwargs: calls.append(("guard", kwargs)) or None,
    )
    monkeypatch.setattr(
        runtime_daemon,
        "_perform_restart_workbench",
        lambda **kwargs: calls.append(("restart", kwargs)) or {"closeStrategy": "verified"},
    )
    monkeypatch.setattr(
        daemon,
        "open_workbench",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("published release must not use open fast path")),
    )

    result = runtime_daemon._handle_open_workbench(command_id="cmd-open", args={})

    assert result["ok"] is True
    assert result["message"] == "Workbench restarted after publishing the latest frontend release."
    assert calls[0][0] == "guard"
    assert calls[0][1]["command_type"] == "restart_workbench"
    assert calls[1][0] == "restart"
    assert calls[1][1]["args"]["skipFrontendBuildPreflight"] is True


def test_handle_open_workbench_refuses_release_restart_while_active_work_is_present(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }
    observation = {
        "observedState": "open",
        "launcherStatePresent": True,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPortListening": True,
        "backendPortOwnerTrusted": True,
        "backendPortConflict": False,
        "browserManaged": False,
        "browserWindowAlive": False,
    }
    blocked = {"ok": False, "message": "有进行中的任务，无法重启 Vibelution。"}
    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", lambda: dict(observation))
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(
        daemon,
        "_preflight_frontend_build_for_restart",
        lambda *_args, **_kwargs: {"skipped": False, "buildKey": "new-build"},
    )
    monkeypatch.setattr(runtime_daemon, "_block_lifecycle_command_if_active_work", lambda **_kwargs: blocked)
    monkeypatch.setattr(
        runtime_daemon,
        "_perform_restart_workbench",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("active work must block restart")),
    )

    result = runtime_daemon._handle_open_workbench(command_id="cmd-open", args={})

    assert result is blocked


def test_handle_open_workbench_fails_when_launcher_exits_before_workbench_is_ready(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "closed",
            "observedState": "closed",
            "phase": "steady",
        },
    }
    saved_states = []
    events = []
    closed_observation = {
        "observedState": "closed",
        "launcherStatePresent": False,
        "browserManaged": True,
        "browserWindowAlive": False,
        "backendPid": 0,
        "browserLaunchPid": 0,
        "browserWindowPid": 0,
        "backendHealthy": False,
        "backendObserved": False,
        "backendPort": 8000,
        "backendPortListening": False,
        "backendPortOwnerPid": 0,
        "backendPortOwnerTrusted": False,
        "backendPortConflict": False,
        "sessionId": "",
        "url": "http://127.0.0.1:8000",
    }
    observations = _repeat_last([closed_observation, closed_observation])

    monkeypatch.setattr(daemon, "electron_owns_main_line_queue", lambda: False)
    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: saved_states.append(next_state) or next_state)
    monkeypatch.setattr(daemon, "observe_workbench", observations)
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    def fail_if_failure_finalization_reconciles(**kwargs):
        raise AssertionError("open failure finalization must not synchronously rescan residual processes")

    monkeypatch.setattr(daemon, "residual_process_payload", fail_if_failure_finalization_reconciles)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "_OPEN_VERIFICATION_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(
        daemon,
        "open_workbench",
        lambda *, no_browser, cancel_check=None: subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )

    result = runtime_daemon._handle_command(
        {
            "commandId": "cmd-open",
            "type": "open_workbench",
            "requestedBy": "test",
            "args": {"reason": "launcher_start"},
        }
    )

    assert result["ok"] is False
    assert result["errorType"] == "RuntimeError"
    assert "not ready" in result["message"]
    assert saved_states[-1]["workbench"]["phase"] == "failed"
    assert saved_states[-1]["workbench"]["desiredState"] == "open"
    assert saved_states[-1]["workbench"]["observedState"] == "closed"
    assert saved_states[-1]["command"]["activeCommandId"] == ""
    assert any(event_type == "workbench.open.verification_failed" for event_type, _payload in events)
    assert any(event_type == "command.failed" for event_type, _payload in events)
    failed_payload = next(payload for event_type, payload in events if event_type == "workbench.open.verification_failed")
    assert failed_payload["commandId"] == "cmd-open"
    assert failed_payload["attempts"] == 1
    assert failed_payload["launcher"]["returnCode"] == 0


def test_handle_open_command_skips_prelaunch_reconcile(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "closed",
            "observedState": "closed",
            "phase": "steady",
        },
    }
    saved_states: list[dict] = []
    events: list[tuple[str, dict]] = []

    monkeypatch.setattr(daemon, "electron_owns_main_line_queue", lambda: False)
    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: saved_states.append(json.loads(json.dumps(next_state))) or next_state)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(
        type(runtime_daemon),
        "_reconcile_observation",
        lambda self, next_state: pytest.fail("open_workbench must not reconcile before launching"),
    )
    monkeypatch.setattr(
        runtime_daemon,
        "_handle_open_workbench",
        lambda *, command_id, args: {
            "commandId": command_id,
            "accepted": True,
            "completed": True,
            "ok": True,
            "message": "Workbench opened.",
        },
    )

    result = runtime_daemon._handle_command(
        {
            "commandId": "cmd-open",
            "type": "open_workbench",
            "requestedBy": "test",
            "args": {"reason": "launcher_start"},
        }
    )

    assert result["ok"] is True
    assert saved_states[0]["command"]["activeCommandId"] == "cmd-open"
    assert saved_states[0]["runtimeState"] == "running"
    assert _event_payload(events, "command.active_marked_fast_path")["commandId"] == "cmd-open"


def test_handle_close_command_skips_prehandler_reconcile(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }
    saved_states: list[dict] = []
    events: list[tuple[str, dict]] = []

    monkeypatch.setattr(daemon, "electron_owns_main_line_queue", lambda: False)
    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: saved_states.append(json.loads(json.dumps(next_state))) or next_state)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(
        type(runtime_daemon),
        "_reconcile_observation",
        lambda self, next_state: pytest.fail("close_workbench must not reconcile before the fast-close handler"),
    )
    monkeypatch.setattr(
        runtime_daemon,
        "_handle_close_workbench",
        lambda *, command_id, args: {
            "commandId": command_id,
            "accepted": True,
            "completed": True,
            "ok": True,
            "message": "Workbench closed.",
        },
    )

    result = runtime_daemon._handle_command(
        {
            "commandId": "cmd-close",
            "type": "close_workbench",
            "requestedBy": "test",
            "args": {"reason": "launcher_stop_button"},
        }
    )

    assert result["ok"] is True
    assert saved_states[0]["command"]["activeCommandId"] == "cmd-close"
    payload = _event_payload(events, "command.active_marked_fast_path")
    assert payload["commandId"] == "cmd-close"
    assert payload["type"] == "close_workbench"
    assert payload["reason"] == "close_workbench_avoids_prehandler_reconcile"


def test_perform_restart_workbench_does_not_reconcile(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-restart"},
        "workbench": {"desiredState": "open", "observedState": "open", "phase": "steady"},
    }

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-07-23T02:00:00+00:00")
    monkeypatch.setattr(daemon, "observe_workbench", lambda: {"observedState": "closed", "backendPid": 101, "backendLaunchPid": 100})
    monkeypatch.setattr(daemon, "_append_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(daemon, "_active_lifecycle_interrupt", lambda command_id: None)
    monkeypatch.setattr(daemon, "_lifecycle_interrupt_cancel_check", lambda command_id: None)
    monkeypatch.setattr(
        type(runtime_daemon),
        "_reconcile_observation",
        lambda self, next_state, observation=None: pytest.fail("restart success path must not reconcile"),
    )
    monkeypatch.setattr(
        daemon,
        "_preflight_frontend_build_for_restart",
        lambda command_id, *, force=False: {"ok": True, "skipped": True, "completedSteps": []},
    )
    monkeypatch.setattr(
        runtime_daemon,
        "_close_workbench_with_fast_path",
        lambda **kwargs: {
            "cleanupResult": {},
            "verification": {"observedState": "closed"},
            "verificationAttempts": 0,
            "launcherResult": subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
            "closeStrategy": "runtime_manager_fast_path",
            "closed": True,
            "lifecycleTimingsMs": {},
        },
    )
    monkeypatch.setattr(
        daemon,
        "open_workbench",
        lambda **kwargs: subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        daemon,
        "_wait_for_open_verification",
        lambda **kwargs: (True, {"observedState": "open", "backendHealthy": True}, 1),
    )
    monkeypatch.setattr(daemon, "persist_workbench_launcher_state_after_open", lambda *args, **kwargs: {})

    result = runtime_daemon._perform_restart_workbench(
        command_id="cmd-restart",
        args={"reason": "launcher_restart_button", "source": "launcher_api"},
    )

    assert result["buildPreflight"]["skipped"] is True


def test_handle_open_workbench_skips_initial_observation_when_cached_closed(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "closed",
            "observedState": "closed",
            "phase": "steady",
            "lastRequestAudit": {"operation": "stop", "trigger": "stale_close"},
            "cleanupProof": {"schemaVersion": 1, "valid": True},
        },
    }
    events: list[tuple[str, dict]] = []
    saved_states: list[dict] = []
    observe_calls = 0

    ready_observation = {
        "observedState": "open",
        "launcherStatePresent": True,
        "browserManaged": True,
        "browserWindowAlive": True,
        "windowProvider": "electron",
        "windowManaged": True,
        "backendPid": 28888,
        "browserLaunchPid": 4500,
        "browserWindowPid": 4500,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPortListening": True,
        "backendPortOwnerPid": 28888,
        "backendPortOwnerTrusted": True,
        "backendPortConflict": False,
        "sessionId": "browser-session",
        "url": "http://127.0.0.1:8000",
    }

    def fake_observe_workbench():
        nonlocal observe_calls
        observe_calls += 1
        return dict(ready_observation)

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: saved_states.append(json.loads(json.dumps(next_state))) or next_state)
    monkeypatch.setattr(daemon, "observe_workbench", fake_observe_workbench)
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_start_background_thread", lambda **kwargs: None)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(
        daemon,
        "open_workbench",
        lambda *, no_browser, cancel_check=None: subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )

    result = runtime_daemon._handle_open_workbench(command_id="cmd-open", args={"reason": "launcher_start_button", "source": "launcher_api"})

    assert result["ok"] is True
    assert observe_calls == 1
    assert saved_states[0]["workbench"]["lastRequestAudit"] == {}
    assert saved_states[0]["workbench"]["cleanupProof"] == {}
    assert _event_payload(events, "workbench.open.fast_path_started")["prelaunchProbeSkipped"] is True


def test_open_observation_skips_browser_recovery_after_electron_close_authorized(monkeypatch):
    calls: list[dict[str, object]] = []

    def fake_observe_workbench(**kwargs):
        calls.append(dict(kwargs))
        return {"observedState": "closed", "lifecycleConsistency": "consistent"}

    monkeypatch.setattr(daemon, "observe_workbench", fake_observe_workbench)

    observation = daemon._observe_workbench_for_open(
        {
            "desiredState": "closed",
            "observedState": "partial",
            "phase": "closing",
            "externalWindowOwner": "electron",
            "closePhase": "window_close_authorized",
        }
    )

    assert observation["observedState"] == "closed"
    assert calls == [
        {
            "recover_browser_window": False,
            "recover_browser_window_for_backend_observed": False,
        }
    ]


def test_open_observation_keeps_browser_recovery_for_unverified_partial_state(monkeypatch):
    calls: list[dict[str, object]] = []

    def fake_observe_workbench(**kwargs):
        calls.append(dict(kwargs))
        return {"observedState": "partial", "lifecycleConsistency": "backend_running_browser_missing"}

    monkeypatch.setattr(daemon, "observe_workbench", fake_observe_workbench)

    daemon._observe_workbench_for_open(
        {
            "desiredState": "open",
            "observedState": "partial",
            "phase": "steady",
        }
    )

    assert calls == [{}]


def test_successful_open_stable_backup_runs_in_background(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    events: list[tuple[str, dict]] = []
    started: dict[str, object] = {}

    def fake_start_background_thread(*, name, target):
        started["name"] = name
        started["target"] = target
        return None

    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "_start_background_thread", fake_start_background_thread)

    result = runtime_daemon._queue_stable_backup_after_successful_open(
        command_id="cmd-open",
        reason="launcher_open_success",
    )

    assert result == {"status": "queued", "mode": "background", "reason": "launcher_open_success"}
    queued_payload = _event_payload(events, "workbench.stable_backup.queued")
    assert queued_payload["commandId"] == "cmd-open"
    assert queued_payload["mode"] == "background"
    assert started["name"] == "vibelution-stable-backup-cmd-open"
    assert callable(started["target"])


def test_handle_open_workbench_retries_stale_browser_only_session(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "closed",
            "observedState": "closed",
            "phase": "steady",
        },
    }
    events: list[tuple[str, dict]] = []
    open_calls: list[bool] = []
    observations = _repeat_last(
        [
            {
                "observedState": "open",
                "launcherStatePresent": True,
                "browserManaged": True,
                "browserWindowAlive": True,
                "windowProvider": "electron",
                "windowManaged": True,
                "backendPid": 0,
                "browserLaunchPid": 38028,
                "browserWindowPid": 38028,
                "backendHealthy": False,
                "backendObserved": False,
                "backendPort": 8000,
                "backendPortListening": False,
                "backendPortOwnerPid": 0,
                "backendPortOwnerTrusted": False,
                "backendPortConflict": False,
                "sessionId": "stale-browser-session",
                "url": "http://127.0.0.1:8000",
                "healthUrl": "http://127.0.0.1:8000/api/health",
            },
            {
                "observedState": "open",
                "launcherStatePresent": True,
                "browserManaged": True,
                "browserWindowAlive": True,
                "windowProvider": "electron",
                "windowManaged": True,
                "backendPid": 49972,
                "browserLaunchPid": 33676,
                "browserWindowPid": 33676,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPort": 8000,
                "backendPortListening": True,
                "backendPortOwnerPid": 51780,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "sessionId": "fresh-browser-session",
                "url": "http://127.0.0.1:8000",
                "healthUrl": "http://127.0.0.1:8000/api/health",
            },
        ]
    )

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", observations)
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "_OPEN_VERIFICATION_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(daemon, "_start_background_thread", lambda **kwargs: None)

    def fake_open_workbench(*, no_browser: bool, cancel_check=None):
        open_calls.append(no_browser)
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

    monkeypatch.setattr(daemon, "open_workbench", fake_open_workbench)

    result = runtime_daemon._handle_open_workbench(command_id="cmd-open", args={})

    assert result["ok"] is True
    assert result["message"] == "Workbench opened."
    assert open_calls == [False, False]
    assert [event_type for event_type, _payload in events if event_type != "workbench.open.fast_path_started"][:2] == [
        "workbench.open.stale_session_retry",
        "workbench.open.verification_succeeded",
    ]
    retry_payload = _event_payload(events, "workbench.open.stale_session_retry")
    assert retry_payload["commandId"] == "cmd-open"
    assert retry_payload["backendHealthy"] is False
    assert retry_payload["browserWindowAlive"] is True
    assert retry_payload["attempts"] == 1
    success_payload = _event_payload(events, "workbench.open.verification_succeeded")
    assert success_payload["backendHealthy"] is True
    assert success_payload["browserWindowPid"] == 33676
    assert success_payload["retry"] == "stale_session_cleanup"
    backup_event = _event_payload(events, "workbench.stable_backup.queued")
    assert backup_event["commandId"] == "cmd-open"
    assert backup_event["reason"] == "launcher_open_retry_success"
    assert result["stableBackup"]["status"] == "queued"


def test_handle_open_workbench_restarts_browser_missing_session(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "closed",
            "observedState": "closed",
            "phase": "steady",
        },
    }
    events: list[tuple[str, dict]] = []
    open_calls: list[bool] = []
    restart_calls: list[bool] = []
    observations = _repeat_last(
        [
            {
                "observedState": "partial",
                "launcherStatePresent": True,
                "browserManaged": True,
                "browserWindowAlive": False,
                "backendPid": 28888,
                "browserLaunchPid": 5168,
                "browserWindowPid": 5168,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPort": 8000,
                "backendPortListening": True,
                "backendPortOwnerPid": 28888,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "lifecycleConsistency": "browser_missing",
                "sessionId": "browser-missing-session",
                "url": "http://127.0.0.1:8000",
                "healthUrl": "http://127.0.0.1:8000/api/health",
            },
            {
                "observedState": "open",
                "launcherStatePresent": True,
                "browserManaged": True,
                "browserWindowAlive": True,
                "windowProvider": "electron",
                "windowManaged": True,
                "backendPid": 28888,
                "browserLaunchPid": 4500,
                "browserWindowPid": 4500,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPort": 8000,
                "backendPortListening": True,
                "backendPortOwnerPid": 28888,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "lifecycleConsistency": "consistent",
                "sessionId": "fresh-browser-session",
                "url": "http://127.0.0.1:8000",
                "healthUrl": "http://127.0.0.1:8000/api/health",
            },
        ]
    )

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", observations)
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "_OPEN_VERIFICATION_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(daemon, "_start_background_thread", lambda **kwargs: None)

    def fake_open_workbench(*, no_browser: bool, cancel_check=None):
        open_calls.append(no_browser)
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

    def fake_restart_workbench(*, no_browser: bool, cancel_check=None):
        restart_calls.append(no_browser)
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

    monkeypatch.setattr(daemon, "open_workbench", fake_open_workbench)
    monkeypatch.setattr(daemon, "restart_workbench", fake_restart_workbench)

    result = runtime_daemon._handle_open_workbench(command_id="cmd-open", args={})

    assert result["ok"] is True
    assert result["message"] == "Workbench opened."
    assert open_calls == [False]
    assert restart_calls == [False]
    restart_payload = _event_payload(events, "workbench.open.browser_missing_restart")
    assert restart_payload["commandId"] == "cmd-open"
    assert restart_payload["backendHealthy"] is True
    assert restart_payload["browserWindowAlive"] is False
    assert restart_payload["lifecycleConsistency"] == "browser_missing"
    success_payload = _event_payload(events, "workbench.open.verification_succeeded")
    assert success_payload["browserWindowPid"] == 4500
    assert success_payload["retry"] == "browser_missing_restart"


def test_handle_open_workbench_accepts_trusted_backend_when_health_probe_lags(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "closed",
            "observedState": "closed",
            "phase": "steady",
        },
    }
    events: list[tuple[str, dict]] = []
    observations = _repeat_last(
        [
            {
                "observedState": "closed",
                "launcherStatePresent": False,
                "browserManaged": True,
                "browserWindowAlive": False,
                "backendPid": 0,
                "browserLaunchPid": 0,
                "browserWindowPid": 0,
                "backendHealthy": False,
                "backendObserved": False,
                "backendPort": 8000,
                "backendPortListening": False,
                "backendPortOwnerPid": 0,
                "backendPortOwnerTrusted": False,
                "backendPortConflict": False,
                "sessionId": "",
                "url": "http://127.0.0.1:8000",
            },
            {
                "observedState": "closed",
                "launcherStatePresent": False,
                "browserManaged": True,
                "browserWindowAlive": False,
                "backendPid": 0,
                "browserLaunchPid": 0,
                "browserWindowPid": 0,
                "backendHealthy": False,
                "backendObserved": False,
                "backendPort": 8000,
                "backendPortListening": False,
                "backendPortOwnerPid": 0,
                "backendPortOwnerTrusted": False,
                "backendPortConflict": False,
                "sessionId": "",
                "url": "http://127.0.0.1:8000",
            },
            {
                "observedState": "open",
                "launcherStatePresent": True,
                "browserManaged": True,
                "browserWindowAlive": True,
                "windowProvider": "electron",
                "windowManaged": True,
                "backendPid": 31216,
                "browserLaunchPid": 36760,
                "browserWindowPid": 36760,
                "backendHealthy": False,
                "backendObserved": True,
                "backendPort": 8000,
                "backendPortListening": True,
                "backendPortOwnerPid": 31216,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "backendPortOwnerKind": "managed_workbench_backend",
                "sessionId": "fresh-session",
                "url": "http://127.0.0.1:8000",
                "healthUrl": "http://127.0.0.1:8000/api/health",
            },
        ]
    )

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", observations)
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(
        daemon,
        "open_workbench",
        lambda *, no_browser, cancel_check=None: subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )

    result = runtime_daemon._handle_open_workbench(command_id="cmd-open", args={})

    assert result["ok"] is True
    assert result["message"] == "Workbench opened."
    success_payload = _event_payload(events, "workbench.open.verification_succeeded")
    assert success_payload["backendHealthy"] is False
    assert success_payload["backendReady"] is True
    assert success_payload["backendReadySource"] == "launcher_confirmed_port"


def test_handle_open_workbench_no_browser_succeeds_when_backend_is_ready(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "closed",
            "observedState": "closed",
            "phase": "steady",
        },
    }
    observations = _repeat_last(
        [
            {
                "observedState": "open",
                "launcherStatePresent": True,
                "browserManaged": False,
                "browserWindowAlive": False,
                "backendPid": 28888,
                "browserLaunchPid": 0,
                "browserWindowPid": 0,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPort": 8000,
                "backendPortListening": True,
                "backendPortOwnerPid": 28888,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "sessionId": "headless-session",
                "url": "http://127.0.0.1:8000",
            },
            {
                "observedState": "open",
                "launcherStatePresent": True,
                "browserManaged": False,
                "browserWindowAlive": False,
                "backendPid": 28888,
                "browserLaunchPid": 0,
                "browserWindowPid": 0,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPort": 8000,
                "backendPortListening": True,
                "backendPortOwnerPid": 28888,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "sessionId": "headless-session",
                "url": "http://127.0.0.1:8000",
            },
        ]
    )

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", observations)
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    events = []
    monkeypatch.setattr(
        daemon,
        "open_workbench",
        lambda *, no_browser, cancel_check=None: subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    result = runtime_daemon._handle_open_workbench(command_id="cmd-open", args={"noBrowser": True})

    assert result["ok"] is True
    assert result["message"] == "Workbench opened."
    success_payload = _event_payload(events, "workbench.open.verification_succeeded")
    assert success_payload["commandId"] == "cmd-open"
    assert success_payload["noBrowser"] is True
    assert success_payload["attempts"] == 1


def test_open_verification_timeout_is_extended_for_slow_startups():
    assert daemon._OPEN_VERIFICATION_TIMEOUT_SECONDS >= 45


def test_handle_open_workbench_waits_for_delayed_backend_observation(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "closed",
            "observedState": "closed",
            "phase": "steady",
        },
    }
    observations = _repeat_last(
        [
            {
                "observedState": "closed",
                "launcherStatePresent": False,
                "browserManaged": True,
                "browserWindowAlive": False,
                "backendPid": 0,
                "browserLaunchPid": 0,
                "browserWindowPid": 0,
                "backendHealthy": False,
                "backendObserved": False,
                "backendPort": 8000,
                "backendPortListening": False,
                "backendPortOwnerPid": 0,
                "backendPortOwnerTrusted": False,
                "backendPortConflict": False,
                "sessionId": "",
                "url": "http://127.0.0.1:8000",
            },
            {
                "observedState": "closed",
                "launcherStatePresent": False,
                "browserManaged": True,
                "browserWindowAlive": False,
                "backendPid": 0,
                "browserLaunchPid": 0,
                "browserWindowPid": 0,
                "backendHealthy": False,
                "backendObserved": False,
                "backendPort": 8000,
                "backendPortListening": False,
                "backendPortOwnerPid": 0,
                "backendPortOwnerTrusted": False,
                "backendPortConflict": False,
                "sessionId": "",
                "url": "http://127.0.0.1:8000",
            },
            {
                "observedState": "closed",
                "launcherStatePresent": False,
                "browserManaged": True,
                "browserWindowAlive": False,
                "backendPid": 0,
                "browserLaunchPid": 0,
                "browserWindowPid": 0,
                "backendHealthy": False,
                "backendObserved": False,
                "backendPort": 8000,
                "backendPortListening": False,
                "backendPortOwnerPid": 0,
                "backendPortOwnerTrusted": False,
                "backendPortConflict": False,
                "sessionId": "",
                "url": "http://127.0.0.1:8000",
            },
            {
                "observedState": "open",
                "launcherStatePresent": True,
                "browserManaged": False,
                "browserWindowAlive": False,
                "backendPid": 28888,
                "browserLaunchPid": 0,
                "browserWindowPid": 0,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPort": 8000,
                "backendPortListening": True,
                "backendPortOwnerPid": 28888,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "sessionId": "headless-session",
                "url": "http://127.0.0.1:8000",
            },
        ]
    )
    sleeps = []

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", observations)
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    fake_time = type(
        "FakeTime",
        (),
        {"monotonic": staticmethod(lambda: 0.0), "sleep": staticmethod(lambda seconds: sleeps.append(seconds))},
    )
    monkeypatch.setattr(daemon, "time", fake_time)
    monkeypatch.setattr(
        daemon,
        "open_workbench",
        lambda *, no_browser, cancel_check=None: subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )
    events = []
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    result = runtime_daemon._handle_open_workbench(command_id="cmd-open", args={"noBrowser": True})

    assert result["ok"] is True
    assert result["message"] == "Workbench opened."
    assert sleeps
    assert all(value == daemon._OPEN_VERIFICATION_POLL_INTERVAL_SECONDS for value in sleeps)
    assert _event_payload(events, "workbench.open.verification_succeeded")["attempts"] == len(sleeps) + 1


def test_handle_open_workbench_restarts_healthy_headless_session_when_browser_requested(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-05-19T09:00:00+00:00")
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        _repeat_last(
            [
                {
                    "observedState": "open",
                    "launcherStatePresent": True,
                    "browserManaged": False,
                    "browserWindowAlive": False,
                    "backendPid": 28888,
                    "browserLaunchPid": 0,
                    "browserWindowPid": 0,
                    "backendHealthy": True,
                    "backendObserved": True,
                    "backendPortListening": True,
                    "backendPortOwnerPid": 28888,
                    "backendPortOwnerTrusted": True,
                    "backendPortConflict": False,
                    "sessionId": "headless-session",
                    "url": "http://127.0.0.1:8000",
                },
                {
                    "observedState": "open",
                    "launcherStatePresent": True,
                    "browserManaged": True,
                    "browserWindowAlive": True,
                    "windowProvider": "electron",
                    "windowManaged": True,
                    "backendPid": 28888,
                    "browserLaunchPid": 4500,
                    "browserWindowPid": 4500,
                    "backendHealthy": True,
                    "backendObserved": True,
                    "backendPortListening": True,
                    "backendPortOwnerPid": 28888,
                    "backendPortOwnerTrusted": True,
                    "backendPortConflict": False,
                    "sessionId": "browser-session",
                    "url": "http://127.0.0.1:8000",
                },
            ]
        ),
    )
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})

    opened = {}
    events = []

    def fake_open_workbench(*, no_browser: bool, cancel_check=None):
        opened["no_browser"] = no_browser
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

    monkeypatch.setattr(daemon, "open_workbench", fake_open_workbench)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    result = runtime_daemon._handle_open_workbench(command_id="cmd-open", args={})

    assert result["ok"] is True
    assert result["message"] == "Workbench opened."
    assert opened == {"no_browser": False}
    assert _event_payload(events, "workbench.open.verification_succeeded")["commandId"] == "cmd-open"


def test_handle_open_workbench_interrupts_launcher_when_close_is_requested(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    events: list[tuple[str, dict]] = []
    state_holder = {
        "value": {
            "command": {"activeCommandId": "cmd-open", "activeType": "open_workbench"},
            "workbench": {"desiredState": "closed", "observedState": "closed", "phase": "steady"},
        }
    }
    interrupt_holder: dict[str, dict] = {"value": {}}
    interrupt = {
        "interruptedCommandId": "cmd-open",
        "interruptedType": "open_workbench",
        "closeCommandId": "cmd-force",
        "closeCommandType": "force_close_workbench",
        "operation": "force_close",
    }

    monkeypatch.setattr(daemon, "load_state", lambda: json.loads(json.dumps(state_holder["value"])))
    monkeypatch.setattr(
        daemon,
        "save_state",
        lambda next_state: state_holder.update({"value": json.loads(json.dumps(next_state))}) or next_state,
    )
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-06-12T09:40:00+00:00")
    monkeypatch.setattr(daemon, "observe_workbench", lambda: {"observedState": "closed"})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(
        daemon,
        "lifecycle_interrupt_requested",
        lambda command_id: interrupt_holder["value"] if command_id == "cmd-open" else None,
    )
    cleared: list[str] = []
    monkeypatch.setattr(daemon, "clear_lifecycle_interrupt", lambda command_id: cleared.append(command_id))

    def fake_open_workbench(*, no_browser: bool, cancel_check=None):
        assert no_browser is False
        interrupt_holder["value"] = interrupt
        assert cancel_check is not None and cancel_check()
        return subprocess.CompletedProcess(
            args=[],
            returncode=daemon.LAUNCHER_ACTION_CANCELLED_RETURN_CODE,
            stdout="",
            stderr="cancelled",
        )

    monkeypatch.setattr(daemon, "open_workbench", fake_open_workbench)
    monkeypatch.setattr(
        daemon,
        "_wait_for_open_verification",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("interrupted open must not verify")),
    )

    result = runtime_daemon._handle_open_workbench(command_id="cmd-open", args={})

    assert result["ok"] is False
    assert result["errorType"] == "SupersededByForceCloseWorkbench"
    assert result["interruptedByClose"] is True
    assert result["supersededByCommandId"] == "cmd-force"
    assert result["launcher"]["returnCode"] == daemon.LAUNCHER_ACTION_CANCELLED_RETURN_CODE
    assert cleared == ["cmd-open"]
    assert "workbench.open.interrupted_by_close" in [event_type for event_type, _ in events]
    assert state_holder["value"]["workbench"]["phase"] != "failed"


def test_handle_open_workbench_refocuses_existing_browser_session(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "open",
            "launcherStatePresent": True,
            "browserManaged": True,
            "browserWindowAlive": True,
            "windowProvider": "electron",
            "windowManaged": True,
            "backendPid": 28888,
            "browserLaunchPid": 4500,
            "browserWindowPid": 4500,
            "backendHealthy": True,
            "backendObserved": True,
            "backendPortListening": True,
            "backendPortOwnerPid": 28888,
            "backendPortOwnerTrusted": True,
            "backendPortConflict": False,
            "sessionId": "browser-session",
            "url": "http://127.0.0.1:8000",
        },
    )

    focused = {}
    events: list[tuple[str, dict]] = []

    def fake_focus_workbench():
        focused["called"] = True
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="Focused existing workbench.\n", stderr="")

    monkeypatch.setattr(daemon, "focus_workbench", fake_focus_workbench)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    result = runtime_daemon._handle_open_workbench(command_id="cmd-open", args={})

    assert result["ok"] is True
    assert result["message"] == "Workbench is already open."
    assert focused == {"called": True}
    lifecycle_events = [
        event for event in events if not event[0].startswith("workbench.stable_backup.")
    ]
    assert lifecycle_events == [
        (
            "workbench.open.already_satisfied",
            {
                "commandId": "cmd-open",
                "noBrowser": False,
                "focusRequested": True,
                "observedState": "open",
                "backendPid": 28888,
                "backendHealthy": True,
                "backendObserved": True,
                "browserManaged": True,
                "browserWindowPid": 4500,
                "browserWindowAlive": True,
                "sessionId": "browser-session",
                "url": "http://127.0.0.1:8000",
            },
        ),
        (
            "workbench.open.focus_requested",
            {
                "commandId": "cmd-open",
                "returnCode": 0,
                "stdout": "Focused existing workbench.",
                "stderr": "",
            },
        ),
    ]


def test_handle_open_workbench_logs_focus_failure_for_existing_browser_session(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }
    observation = {
        "observedState": "open",
        "launcherStatePresent": True,
        "browserManaged": True,
        "browserWindowAlive": True,
        "windowProvider": "electron",
        "windowManaged": True,
        "backendPid": 28888,
        "browserLaunchPid": 4500,
        "browserWindowPid": 4500,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPortListening": True,
        "backendPortOwnerPid": 28888,
        "backendPortOwnerTrusted": True,
        "backendPortConflict": False,
        "sessionId": "browser-session",
        "url": "http://127.0.0.1:8000",
    }
    events: list[tuple[str, dict]] = []

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", lambda: observation)
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(
        daemon,
        "focus_workbench",
        lambda: subprocess.CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr="No managed browser window was available to focus.",
        ),
    )
    monkeypatch.setattr(
        daemon,
        "open_workbench",
        lambda **_kwargs: subprocess.CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr="Fallback open failed.",
        ),
    )

    with pytest.raises(RuntimeError, match="Fallback open failed"):
        runtime_daemon._handle_open_workbench(command_id="cmd-open", args={})

    lifecycle_events = [
        event for event in events if not event[0].startswith("workbench.stable_backup.")
    ]
    assert [event_type for event_type, _ in lifecycle_events] == [
        "workbench.open.already_satisfied",
        "workbench.open.focus_failed_fallback_open",
        "workbench.open.fast_path_started",
    ]
    assert lifecycle_events[1][1] == {
        "commandId": "cmd-open",
        "returnCode": 1,
        "detail": "No managed browser window was available to focus.\nLauncher exit code: 1",
    }


def test_handle_open_workbench_falls_back_when_verified_focus_raises(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {},
        "workbench": {"desiredState": "open", "observedState": "open", "phase": "steady"},
    }
    observation = {
        "observedState": "open",
        "launcherStatePresent": True,
        "windowProvider": "electron",
        "windowManaged": True,
        "browserManaged": False,
        "browserWindowAlive": True,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPortListening": True,
        "backendPortConflict": False,
        "desktopSessionId": "electron-session-1",
    }
    events: list[tuple[str, dict]] = []

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", lambda: observation)
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "focus_workbench", lambda: (_ for _ in ()).throw(RuntimeError("focus ack timeout")))
    monkeypatch.setattr(
        daemon,
        "open_workbench",
        lambda **_kwargs: subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="fallback failed"),
    )

    with pytest.raises(RuntimeError, match="fallback failed"):
        runtime_daemon._handle_open_workbench(command_id="cmd-open", args={})

    assert [event_type for event_type, _payload in events if event_type.startswith("workbench.open.")][:3] == [
        "workbench.open.already_satisfied",
        "workbench.open.focus_failed_fallback_open",
        "workbench.open.fast_path_started",
    ]
    assert events[1][1]["detail"] == "focus ack timeout"


def test_run_launcher_action_uses_devnull_stdio(monkeypatch, no_active_electron_desktop_session):
    captured = {}
    events: list[tuple[str, dict]] = []

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            kwargs["stdout"].write(b"launcher stdout\n")
            kwargs["stdout"].flush()
            kwargs["stderr"].write(b"launcher stderr\n")
            kwargs["stderr"].flush()

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(workbench_controller.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda event_type, payload, **kwargs: events.append((event_type, payload)) or "2026-05-19T09:00:00+00:00",
    )

    result = workbench_controller.run_launcher_action("internal-start", no_browser=True)

    assert result.returncode == 0
    assert result.stdout == "launcher stdout\n"
    assert result.stderr == "launcher stderr\n"
    assert captured["args"][0][-2:] == ["internal-start", "--no-browser"]
    assert captured["kwargs"]["stdin"] is subprocess.DEVNULL
    assert "capture_output" not in captured["kwargs"]
    assert "text" not in captured["kwargs"]
    assert captured["kwargs"]["stdout"] is not None
    assert captured["kwargs"]["stderr"] is not None
    completed = _event_payload(events, "launcher.action.completed")
    assert completed["stdoutTail"] == "launcher stdout\n"
    assert completed["stderrTail"] == "launcher stderr\n"
    assert events[-1][0] == "launcher.action.startup_summary"


def test_restart_force_frontend_rebuild_propagates_dirty_launch_opt_in(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-restart"},
        "workbench": {"desiredState": "open", "observedState": "open", "phase": "steady"},
    }
    preflight_calls: list[tuple[str, bool]] = []
    open_calls: list[dict[str, object]] = []

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-07-23T02:00:00+00:00")
    monkeypatch.setattr(daemon, "observe_workbench", lambda: {"observedState": "closed"})
    monkeypatch.setattr(daemon, "_append_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(daemon, "_active_lifecycle_interrupt", lambda command_id: None)
    monkeypatch.setattr(daemon, "_lifecycle_interrupt_cancel_check", lambda command_id: None)
    monkeypatch.setattr(
        daemon,
        "_preflight_frontend_build_for_restart",
        lambda command_id, *, force=False: preflight_calls.append((command_id, force))
        or {"ok": True, "completedSteps": ["tsc -b", "vite build"]},
    )
    monkeypatch.setattr(
        runtime_daemon,
        "_close_workbench_with_fast_path",
        lambda **kwargs: {
            "cleanupResult": {},
            "verification": {"observedState": "closed"},
            "verificationAttempts": 1,
            "launcherResult": subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
            "closeStrategy": "launcher",
            "closed": True,
            "lifecycleTimingsMs": {},
        },
    )

    def fake_open_workbench(**kwargs):
        open_calls.append(dict(kwargs))
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

    monkeypatch.setattr(daemon, "open_workbench", fake_open_workbench)
    monkeypatch.setattr(
        daemon,
        "_wait_for_open_verification",
        lambda **kwargs: (True, {"observedState": "open", "backendHealthy": True}, 1),
    )
    monkeypatch.setattr(daemon, "persist_workbench_launcher_state_after_open", lambda *args, **kwargs: {})

    result = runtime_daemon._perform_restart_workbench(
        command_id="cmd-restart",
        args={"forceFrontendRebuild": True, "reason": "tray_rebuild_and_start", "source": "launcher_tray"},
    )

    assert preflight_calls == [("cmd-restart", True)]
    assert open_calls == [{"no_browser": False, "cancel_check": None, "allow_dirty_launch": True}]
    assert result["buildPreflight"]["completedSteps"] == ["tsc -b", "vite build"]


@pytest.mark.parametrize(
    "observation",
    [
        {"observedState": "closed", "backendAlive": False, "browserWindowAlive": False},
        {"observedState": "open", "backendAlive": False, "browserWindowAlive": True},
        {"observedState": "open", "backendAlive": True, "browserWindowAlive": False},
    ],
)
def test_restart_build_preflight_does_not_depend_on_runtime_health(observation):
    assert daemon._restart_should_preflight_frontend_build(observation, args={}) is True
    assert (
        daemon._restart_should_preflight_frontend_build(
            observation,
            args={"skipFrontendBuildPreflight": True},
        )
        is False
    )


def test_runtime_manager_run_forever_requeues_deferred_restart(monkeypatch, tmp_path):
    class StopLoop(Exception):
        pass

    runtime_daemon = daemon.RuntimeManagerDaemon()
    command_path = tmp_path / "cmd-restart.json"
    command_payload = {
        "commandId": "cmd-restart",
        "type": "restart_workbench",
        "requestedBy": "web_ui",
        "args": {"deferredUntilActiveWorkClear": True},
    }
    defer_calls: list[dict[str, object]] = []
    completed: list[dict[str, object]] = []
    saved_states: list[dict[str, object]] = []

    monkeypatch.setattr(daemon, "ensure_runtime_manager_dirs", lambda: None)
    _patch_daemon_ownership_available(monkeypatch)
    monkeypatch.setattr(daemon, "save_pid", lambda pid: None)
    monkeypatch.setattr(daemon, "clear_pid", lambda pid: None)
    monkeypatch.setattr(daemon, "_mark_daemon_not_running_after_exit", lambda manager_pid: None)
    monkeypatch.setattr(daemon, "load_state", lambda: {"stateVersion": 1, "command": {}})
    monkeypatch.setattr(daemon, "save_state", lambda state: saved_states.append(dict(state)) or state)
    monkeypatch.setattr(daemon, "recover_processing_queue", lambda: None)
    monkeypatch.setattr(type(runtime_daemon), "_reconcile_observation", lambda self, state: state)
    monkeypatch.setattr(daemon, "claim_next_command", lambda: (command_path, command_payload))
    monkeypatch.setattr(
        type(runtime_daemon),
        "_handle_command",
        lambda self, payload: {
            "commandId": "cmd-restart",
            "deferCommandUntilActiveWorkClear": True,
            "activeWorkRuns": [{"kind": "chat_turn", "runId": "turn-live"}],
        },
    )
    monkeypatch.setattr(
        daemon,
        "defer_processing_command_for_active_work",
        lambda path, command, *, active_work_runs, delay_seconds: defer_calls.append(
            {
                "path": path,
                "commandId": command["commandId"],
                "activeWorkRuns": active_work_runs,
                "delaySeconds": delay_seconds,
            }
        ),
    )
    monkeypatch.setattr(type(runtime_daemon), "_clear_active_command", lambda self: (_ for _ in ()).throw(StopLoop()))
    monkeypatch.setattr(daemon, "complete_command", lambda path, result: completed.append(result))

    with pytest.raises(StopLoop):
        runtime_daemon.run_forever()

    assert defer_calls == [
        {
            "path": command_path,
            "commandId": "cmd-restart",
            "activeWorkRuns": [{"kind": "chat_turn", "runId": "turn-live"}],
            "delaySeconds": daemon._DEFERRED_RESTART_ACTIVE_WORK_POLL_SECONDS,
        }
    ]
    assert completed == []
    assert saved_states[0]["runtimeState"] == "running"


def test_hot_restart_without_requester_records_restart_resume_marker(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    settles: list[str] = []

    monkeypatch.setattr(
        daemon,
        "_runtime_manager_active_work_runs",
        lambda: [{"kind": "chat_turn", "runId": "turn-live", "status": "running", "sessionId": "session-a"}],
    )
    monkeypatch.setattr(
        daemon,
        "_settle_active_work_for_lifecycle_stop",
        lambda *, exclude_turn_ids=None: settles.append("settle") or {},
    )
    monkeypatch.setattr(daemon, "_append_event", lambda *_args, **_kwargs: None)

    blocked = runtime_daemon._block_lifecycle_command_if_active_work(
        command_id="cmd-hot",
        command_type="hot_restart_workbench",
        args={"reason": "code_update"},
    )

    assert blocked is None
    assert settles == ["settle"]


def test_hot_restart_with_requester_keeps_wake_owned_recovery(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    settles: list[set[str] | None] = []

    monkeypatch.setattr(
        daemon,
        "_runtime_manager_active_work_runs",
        lambda: [{"kind": "chat_turn", "runId": "turn-live", "status": "running", "sessionId": "session-a"}],
    )
    monkeypatch.setattr(
        daemon,
        "_settle_active_work_for_lifecycle_stop",
        lambda *, exclude_turn_ids=None: settles.append(exclude_turn_ids) or {},
    )
    monkeypatch.setattr(daemon, "_append_event", lambda *_args, **_kwargs: None)

    blocked = runtime_daemon._block_lifecycle_command_if_active_work(
        command_id="cmd-hot",
        command_type="hot_restart_workbench",
        args={
            "reason": "code_update",
            "allowActiveSessionId": "session-a",
            "allowActiveRunId": "turn-live",
        },
    )

    assert blocked is None
    # The requester's own turn stays wake-owned, but the marker must still
    # cover every other turn the same restart interrupted.
    assert settles == [{"turn-live"}]


def test_hot_restart_allows_only_requester_active_chat_turn(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-hot", "activeType": "hot_restart_workbench"},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }
    events: list[tuple[str, dict]] = []

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", lambda: {"observedState": "open"})
    monkeypatch.setattr(
        daemon,
        "_runtime_manager_active_work_runs",
        lambda: [{"kind": "chat_turn", "runId": "turn-live", "status": "running", "sessionId": "session-a"}],
    )
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "latest_stable_backup", lambda: {"backupId": "stable-1", "archivePath": "snapshot.zip"})
    monkeypatch.setattr(
        runtime_daemon,
        "_perform_restart_workbench",
        lambda command_id, args: {"residualCleanup": {}, "requestedNoBrowser": False, "effectiveNoBrowser": False},
    )
    monkeypatch.setattr(daemon, "create_stable_backup", lambda **_kwargs: {"backupId": "stable-2"})
    monkeypatch.setattr(
        runtime_daemon,
        "_wake_hot_restart_session",
        lambda **_kwargs: {"wakeStatus": "delivered", "turnId": "turn-resume"},
    )

    result = runtime_daemon._handle_hot_restart_workbench(
        command_id="cmd-hot",
        args={
            "reason": "code_update",
            "allowActiveSessionId": "session-a",
            "allowActiveRunId": "turn-live",
            "hotRestart": {"sessionId": "session-a", "runId": "turn-live"},
        },
    )

    assert result["ok"] is True
    assert result["hotRestart"]["status"] == "completed"
    assert events[0][0] == "workbench.hot_restart.allowed_requester_active_work"


def test_hot_restart_blocks_other_active_work(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-hot", "activeType": "hot_restart_workbench"},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }
    events: list[tuple[str, dict]] = []

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", lambda: {"observedState": "open"})
    monkeypatch.setattr(
        daemon,
        "_runtime_manager_active_work_runs",
        lambda: [
            {"kind": "chat_turn", "runId": "turn-live", "status": "running", "sessionId": "session-a"},
            {"kind": "chat_turn", "runId": "turn-other", "status": "running", "sessionId": "session-b"},
        ],
    )
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    result = runtime_daemon._handle_hot_restart_workbench(
        command_id="cmd-hot",
        args={
            "reason": "code_update",
            "allowActiveSessionId": "session-a",
            "allowActiveRunId": "turn-live",
            "hotRestart": {"sessionId": "session-a", "runId": "turn-live"},
        },
    )

    assert result["ok"] is False
    assert result["errorType"] == "ActiveWorkBlocked"
    assert result["activeWorkRuns"]["count"] == 1
    assert result["activeWorkRuns"]["items"][0]["sessionId"] == "session-b"
    assert result["activeWorkRuns"]["allowedItems"][0]["sessionId"] == "session-a"
    assert events[0][0] == "workbench.hot_restart.blocked_active_work"


def _hot_restart_args(session_id: str = "session-a", run_id: str = "turn-live") -> dict:
    return {
        "reason": "code_update",
        "hotRestart": {"sessionId": session_id, "runId": run_id},
    }


def _stub_hot_restart_env(monkeypatch, runtime_daemon, events):
    state = {
        "command": {"activeCommandId": "cmd-hot", "activeType": "hot_restart_workbench"},
        "workbench": {"desiredState": "open", "observedState": "open", "phase": "steady"},
    }
    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", lambda: {"observedState": "open"})
    monkeypatch.setattr(daemon, "_runtime_manager_active_work_runs", lambda: [])
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "latest_stable_backup", lambda: {"backupId": "stable-1", "archivePath": "snapshot.zip"})
    monkeypatch.setattr(daemon, "create_stable_backup", lambda **_kwargs: {"backupId": "stable-2"})
    monkeypatch.setattr(
        runtime_daemon,
        "_perform_restart_workbench",
        lambda command_id, args: {"residualCleanup": {}, "requestedNoBrowser": False, "effectiveNoBrowser": False},
    )


def test_hot_restart_wake_transient_failure_retries_without_rollback(monkeypatch):
    """A transient wake conflict (busy/lease 409) retries with backoff and never rolls back."""

    runtime_daemon = daemon.RuntimeManagerDaemon()
    events: list[tuple[str, dict]] = []
    wake_calls: list[dict] = []

    def fake_wake(**kwargs):
        wake_calls.append(kwargs)
        if len(wake_calls) == 1:
            return {
                "wakeStatus": "failed",
                "errorType": "SessionBusyError",
                "failureClass": "transient",
                "reason": "SessionBusyError: resource lease conflict",
            }
        return {"wakeStatus": "delivered", "turnId": "turn-resume"}

    _stub_hot_restart_env(monkeypatch, runtime_daemon, events)
    monkeypatch.setattr(
        daemon,
        "restore_stable_backup",
        lambda backup: pytest.fail("transient wake failure must not roll back"),
    )
    monkeypatch.setattr(daemon, "create_failure_package", lambda **_kwargs: {"packageId": "pkg-x"})
    monkeypatch.setattr(runtime_daemon, "_wake_hot_restart_session", fake_wake)
    monkeypatch.setattr(daemon, "_HOT_RESTART_WAKE_RETRY_DELAY_SECONDS", (0.0, 0.0))

    result = runtime_daemon._handle_hot_restart_workbench(
        command_id="cmd-hot",
        args=_hot_restart_args(),
    )

    assert result["ok"] is True
    assert result["hotRestart"]["status"] == "completed"
    assert len(wake_calls) == 2
    event_types = [name for name, _payload in events]
    assert "workbench.hot_restart.session_wake_retry_scheduled" in event_types
    assert "workbench.hot_restart.rollback_restored" not in event_types
    retry_succeeded = [
        payload for name, payload in events if name == "workbench.hot_restart.session_wake_retry_succeeded"
    ]
    assert retry_succeeded and retry_succeeded[0]["attempt"] == 2


def test_hot_restart_wake_permanent_failure_rolls_back_without_retry(monkeypatch):
    """A permanent wake failure skips retries and goes straight to the full rollback."""

    runtime_daemon = daemon.RuntimeManagerDaemon()
    events: list[tuple[str, dict]] = []
    wake_calls: list[dict] = []
    restore_calls: list[dict] = []

    def fake_wake(**_kwargs):
        wake_calls.append(_kwargs)
        return {
            "wakeStatus": "failed",
            "errorType": "SessionValidationError",
            "failureClass": "permanent",
            "reason": "SessionValidationError: bad resume payload",
        }

    def fake_restore(backup):
        restore_calls.append(backup)
        return {"backupId": "restored-1"}

    _stub_hot_restart_env(monkeypatch, runtime_daemon, events)
    monkeypatch.setattr(daemon, "restore_stable_backup", fake_restore)
    monkeypatch.setattr(daemon, "create_failure_package", lambda **_kwargs: {"packageId": "pkg-y"})
    monkeypatch.setattr(runtime_daemon, "_wake_hot_restart_session", fake_wake)
    monkeypatch.setattr(daemon, "_HOT_RESTART_WAKE_RETRY_DELAY_SECONDS", (0.0, 0.0))

    result = runtime_daemon._handle_hot_restart_workbench(
        command_id="cmd-hot",
        args=_hot_restart_args(),
    )

    assert result["ok"] is False
    assert result["hotRestart"]["status"] == "rolled_back"
    # One wake attempt (no retries for a permanent failure) plus the rollback
    # path's own notification wake with the failure package.
    assert len(wake_calls) == 2
    assert wake_calls[1]["metadata"]["hotRestartStatus"] == "rolled_back"
    assert len(restore_calls) == 1
    event_types = [name for name, _payload in events]
    assert "workbench.hot_restart.session_wake_retry_scheduled" not in event_types
    assert "workbench.hot_restart.rollback_restored" in event_types


def test_hot_restart_wake_transient_exhaustion_rolls_back(monkeypatch):
    """Retries exhausted on a still-conflicting transient failure finally roll back."""

    runtime_daemon = daemon.RuntimeManagerDaemon()
    events: list[tuple[str, dict]] = []
    wake_calls: list[dict] = []
    restore_calls: list[dict] = []

    def fake_wake(**_kwargs):
        wake_calls.append(_kwargs)
        return {
            "wakeStatus": "failed",
            "errorType": "SessionBusyError",
            "failureClass": "transient",
            "reason": "SessionBusyError: resource lease conflict",
        }

    def fake_restore(backup):
        restore_calls.append(backup)
        return {"backupId": "restored-1"}

    _stub_hot_restart_env(monkeypatch, runtime_daemon, events)
    monkeypatch.setattr(daemon, "restore_stable_backup", fake_restore)
    monkeypatch.setattr(daemon, "create_failure_package", lambda **_kwargs: {"packageId": "pkg-z"})
    monkeypatch.setattr(runtime_daemon, "_wake_hot_restart_session", fake_wake)
    monkeypatch.setattr(daemon, "_HOT_RESTART_WAKE_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(daemon, "_HOT_RESTART_WAKE_RETRY_DELAY_SECONDS", (0.0, 0.0))

    result = runtime_daemon._handle_hot_restart_workbench(
        command_id="cmd-hot",
        args=_hot_restart_args(),
    )

    assert result["ok"] is False
    assert result["hotRestart"]["status"] == "rolled_back"
    # The primary wake burns the full budget (2) and the rollback path's own
    # wake is classified with the same budget (2 more) before reporting.
    assert len(wake_calls) == 4
    assert wake_calls[0]["metadata"]["hotRestartStatus"] == "completed"
    assert wake_calls[2]["metadata"]["hotRestartStatus"] == "rolled_back"
    assert len(restore_calls) == 1
    event_types = [name for name, _payload in events]
    assert "workbench.hot_restart.session_wake_retry_exhausted" in event_types
    assert "workbench.hot_restart.rollback_restored" in event_types


def test_hot_restart_wake_restores_interrupted_turn_intent(tmp_path, monkeypatch):
    """The wake reads the interrupted turn's journal intent and submits with it."""

    from core.chat.turn_journal import EVENT_TURN_STARTED, EVENT_USER_MESSAGE, append_turn_event
    from core.web.services import session_service

    monkeypatch.setattr(session_service, "PROJECT_ROOT", Path(tmp_path))
    monkeypatch.setattr(session_service, "_is_session_running", lambda session_id: False)
    submit_calls: list[dict] = []

    def fake_submit(session_id, content, **kwargs):
        submit_calls.append({"session_id": session_id, "content": content, **kwargs})
        return {"startedTurnId": "turn-wake"}

    monkeypatch.setattr(session_service, "submit_session_message", fake_submit)

    append_turn_event(
        tmp_path,
        "session-a",
        "turn-open",
        EVENT_TURN_STARTED,
        status="running",
        payload={"leases": ["worktree_write", "memory_write"]},
        source="submit",
    )
    append_turn_event(
        tmp_path,
        "session-a",
        "turn-open",
        EVENT_USER_MESSAGE,
        payload={
            "content": "帮我实现导出功能",
            "metadata": {
                "modelSelection": {
                    "modelId": "glm-5",
                    "modelRef": "glm-5",
                    "providerId": "zhipu",
                    "reasoningEffort": "high",
                }
            },
        },
        source="submit",
    )

    runtime_daemon = daemon.RuntimeManagerDaemon()
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    delivery = runtime_daemon._wake_hot_restart_session(
        session_id="session-a",
        message="热重启已完成，请继续。",
        command_id="cmd-wake",
    )

    assert delivery["wakeStatus"] == "delivered"
    assert delivery["resumeTurnId"] == "turn-open"
    assert delivery["resumeWriteIntent"] is True
    assert delivery["resumeModelSelected"] is True
    call = submit_calls[0]
    assert call["write_intent"] is True
    assert call["model_selection"]["modelId"] == "glm-5"
    assert call["model_selection"]["reasoningEffort"] == "high"
    delivered = [payload for name, payload in events if name == "workbench.hot_restart.session_wake_delivered"]
    assert delivered and delivered[0]["resumeWriteIntent"] is True


def test_handle_close_workbench_records_shutdown_source(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    saved_states: list[dict] = []
    events: list[tuple[str, dict]] = []
    state = {
        "command": {"activeCommandId": "cmd-close"},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: saved_states.append(json.loads(json.dumps(next_state))) or next_state)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-05-19T09:00:00+00:00")
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        _repeat_last(
            [
                {
                    "observedState": "open",
                    "launcherStatePresent": True,
                    "browserManaged": True,
                    "browserWindowAlive": True,
                    "windowProvider": "electron",
                    "windowManaged": True,
                    "backendPid": 28888,
                    "browserLaunchPid": 29999,
                    "browserWindowPid": 29999,
                    "backendAlive": True,
                    "backendHealthy": True,
                    "backendObserved": True,
                    "backendPortListening": True,
                    "backendPortOwnerPid": 28888,
                    "sessionId": "managed-session",
                    "url": "http://127.0.0.1:8000",
                },
                {
                    "observedState": "closed",
                    "launcherStatePresent": False,
                    "browserManaged": True,
                    "browserWindowAlive": False,
                    "backendPid": 0,
                    "browserLaunchPid": 0,
                    "browserWindowPid": 0,
                    "backendAlive": False,
                    "backendHealthy": False,
                    "backendObserved": False,
                    "backendPortListening": False,
                    "backendPortOwnerPid": 0,
                    "sessionId": "",
                    "url": "http://127.0.0.1:8000",
                },
            ]
        ),
    )
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(
        daemon,
        "close_workbench",
        lambda: subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )
    closed_calls = []
    monkeypatch.setattr(
        daemon,
        "_close_active_evolution_runs_for_shutdown",
        lambda: closed_calls.append("closed") or [],
    )
    request_audit = {
        "operation": "stop",
        "trigger": "app_shell_shutdown_button",
        "endpoint": "/api/launcher/stop",
        "method": "POST",
        "refererPath": "/launcher",
        "secret": "ignored",
    }

    result = runtime_daemon._handle_close_workbench(
        command_id="cmd-close",
        args={"reason": "web_close_button", "source": "web_ui", "requestAudit": request_audit},
    )

    assert result["ok"] is True
    assert closed_calls == ["closed"]
    assert saved_states[0]["workbench"]["lastReason"] == "web_close_button"
    assert saved_states[0]["workbench"]["lastSource"] == "web_ui"
    assert saved_states[0]["workbench"]["lastRequestAudit"] == {
        "operation": "stop",
        "trigger": "app_shell_shutdown_button",
        "endpoint": "/api/launcher/stop",
        "method": "POST",
        "refererPath": "/launcher",
    }
    requested_payload = _event_payload(events, "workbench.close.requested")
    assert requested_payload["requestAudit"]["trigger"] == "app_shell_shutdown_button"
    assert requested_payload["reason"] == "web_close_button"
    succeeded_payload = _event_payload(events, "workbench.close.verification_succeeded")
    assert succeeded_payload["requestAudit"]["endpoint"] == "/api/launcher/stop"
    assert result["closeRequest"]["requestAudit"]["operation"] == "stop"


def test_handle_close_workbench_uses_runtime_manager_fast_path(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-close"},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }
    events: list[tuple[str, dict]] = []
    cleanup_calls: list[dict] = []
    state_cleanup_calls: list[str] = []
    open_observation = {
        "observedState": "open",
        "launcherStatePresent": True,
        "browserManaged": True,
        "browserWindowAlive": True,
        "windowProvider": "electron",
        "windowManaged": True,
        "backendPid": 28888,
        "backendLaunchPid": 28888,
        "backendAlive": True,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPort": 8000,
        "backendPortListening": True,
        "backendPortOwnerPid": 28888,
        "backendPortOwnerTrusted": True,
        "backendPortConflict": False,
        "browserProfileDir": "C:/tmp/vibelution-workbench-profile",
        "browserLaunchPid": 29999,
        "browserWindowPid": 29999,
        "sessionId": "managed-session",
        "url": "http://127.0.0.1:8000",
    }
    closed_observation = {
        "observedState": "closed",
        "launcherStatePresent": False,
        "browserManaged": True,
        "browserWindowAlive": False,
        "backendPid": 0,
        "backendLaunchPid": 0,
        "backendAlive": False,
        "backendHealthy": False,
        "backendObserved": False,
        "backendPort": 8000,
        "backendPortListening": False,
        "backendPortOwnerPid": 0,
        "backendPortOwnerTrusted": False,
        "backendPortConflict": False,
        "browserLaunchPid": 0,
        "browserWindowPid": 0,
        "sessionId": "",
        "url": "http://127.0.0.1:8000",
    }

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-06-12T10:40:00+00:00")
    monkeypatch.setattr(daemon, "observe_workbench", lambda: dict(open_observation))
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_runtime_manager_active_work_runs", lambda: [])
    monkeypatch.setattr(daemon, "_close_active_evolution_runs_for_shutdown", lambda: [])
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "_wait_for_close_verification", lambda: (True, dict(closed_observation), 1))
    monkeypatch.setattr(
        daemon,
        "close_workbench",
        lambda: (_ for _ in ()).throw(AssertionError("fast path should not invoke PowerShell launcher close")),
    )
    monkeypatch.setattr(
        daemon,
        "clear_workbench_launcher_state_after_close",
        lambda: state_cleanup_calls.append("state") or {"preservedLauncherControlState": True, "removedState": False},
    )

    def fake_cleanup(self, observation=None):
        cleanup_calls.append(dict(observation or {}))
        return {"supported": True, "requested": [28888, 29999], "terminated": [28888, 29999], "remaining": []}

    monkeypatch.setattr(daemon.RuntimeManagerDaemon, "_force_cleanup_workbench_processes", fake_cleanup)

    result = runtime_daemon._handle_close_workbench(command_id="cmd-close", args={"reason": "web_close_button"})

    assert result["ok"] is True
    assert result["closeStrategy"] == "runtime_manager_fast_path"
    assert result["residualCleanup"]["terminated"] == [28888, 29999]
    assert "launcher_action_ms" not in result["lifecycleTimingsMs"]
    assert result["lifecycleTimingsMs"]["fast_cleanup_ms"] >= 0
    assert cleanup_calls[0]["backendPid"] == 28888
    assert state_cleanup_calls == ["state"]
    assert any(event_type == "workbench.close.fast_path_succeeded" for event_type, _payload in events)
    succeeded = next(payload for event_type, payload in events if event_type == "workbench.close.verification_succeeded")
    assert succeeded["closeStrategy"] == "runtime_manager_fast_path"


def test_force_cleanup_uses_trusted_browser_pid_without_profile_inventory(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    cleanup_calls: list[dict[str, object]] = []
    profile_checks: list[tuple[int, str]] = []

    def fake_profile_match(pid, *, profile_dir):
        profile_checks.append((int(pid), str(profile_dir)))
        return int(pid) == 29999

    monkeypatch.setattr(daemon, "managed_browser_pid_matches_profile", fake_profile_match, raising=False)
    monkeypatch.setattr(
        daemon,
        "terminate_workbench_processes",
        lambda **kwargs: cleanup_calls.append(dict(kwargs))
        or {"supported": True, "requested": sorted(kwargs["known_pids"]), "terminated": [], "remaining": []},
    )

    result = runtime_daemon._force_cleanup_workbench_processes(
        {
            "backendPid": 28888,
            "backendLaunchPid": 27777,
            "browserWindowPid": 29999,
            "browserLaunchPid": 26666,
            "browserProfileDir": "C:/tmp/vibelution-workbench-profile",
        }
    )

    assert result["supported"] is True
    assert profile_checks == [
        (26666, "C:/tmp/vibelution-workbench-profile"),
        (29999, "C:/tmp/vibelution-workbench-profile"),
    ]
    assert cleanup_calls[0]["known_pids"] == {27777, 28888, 29999}
    assert cleanup_calls[0]["browser_profile_dir"] == ""


def test_force_cleanup_keeps_profile_inventory_fallback_for_untrusted_browser_pids(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    cleanup_calls: list[dict[str, object]] = []

    monkeypatch.setattr(
        daemon,
        "managed_browser_pid_matches_profile",
        lambda _pid, *, profile_dir: False,
    )
    monkeypatch.setattr(
        daemon,
        "terminate_workbench_processes",
        lambda **kwargs: cleanup_calls.append(dict(kwargs))
        or {"supported": True, "requested": [], "terminated": [], "remaining": []},
    )

    runtime_daemon._force_cleanup_workbench_processes(
        {
            "backendPid": 28888,
            "browserWindowPid": 29999,
            "browserProfileDir": "C:/tmp/vibelution-workbench-profile",
        }
    )

    assert cleanup_calls[0]["known_pids"] == {28888}
    assert cleanup_calls[0]["browser_profile_dir"] == "C:/tmp/vibelution-workbench-profile"


def test_handle_close_workbench_uses_light_observation_and_reuses_it(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-close"},
        "workbench": {
            "desiredState": "open",
            "observedState": "partial",
            "phase": "steady",
        },
    }
    open_observation = {
        "observedState": "partial",
        "launcherStatePresent": True,
        "browserManaged": True,
        "browserWindowAlive": False,
        "backendPid": 28888,
        "backendLaunchPid": 28888,
        "backendAlive": True,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPort": 8000,
        "backendPortListening": True,
        "backendPortOwnerPid": 28888,
        "backendPortOwnerTrusted": True,
        "backendPortConflict": False,
        "browserProfileDir": "C:/tmp/vibelution-workbench-profile",
        "browserLaunchPid": 29999,
        "browserWindowPid": 29999,
        "sessionId": "managed-session",
        "url": "http://127.0.0.1:8000",
        "lifecycleConsistency": "browser_missing",
    }
    observation_calls: list[dict] = []

    def fake_observe_workbench(**kwargs):
        observation_calls.append(dict(kwargs))
        return dict(open_observation)

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-06-12T10:40:00+00:00")
    monkeypatch.setattr(daemon, "observe_workbench", fake_observe_workbench)
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_runtime_manager_active_work_runs", lambda: [])
    monkeypatch.setattr(daemon, "_close_active_evolution_runs_for_shutdown", lambda: [])
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: None)
    monkeypatch.setattr(
        daemon,
        "residual_process_payload",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("fast close must reuse bounded residual evidence")
        ),
    )
    monkeypatch.setattr(daemon, "_backend_port_is_closed_for_fast_close", lambda port: True)
    monkeypatch.setattr(
        daemon,
        "clear_workbench_launcher_state_after_close",
        lambda: {"preservedLauncherControlState": True, "removedState": False},
    )
    monkeypatch.setattr(
        daemon.RuntimeManagerDaemon,
        "_force_cleanup_workbench_processes",
        lambda self, observation=None: {
            "supported": True,
            "requested": [28888],
            "terminated": [28888],
            "remaining": [],
        },
    )

    result = runtime_daemon._handle_close_workbench(command_id="cmd-close", args={"reason": "web_close_button"})

    assert result["ok"] is True
    assert result["closeStrategy"] == "runtime_manager_fast_path"
    assert observation_calls == [{"recover_browser_window_for_backend_observed": False}]
    assert state["workbench"]["cleanupProof"] == {
        "schemaVersion": 1,
        "valid": True,
        "projectRoot": str(daemon.PROJECT_ROOT.resolve()),
        "cleanupMode": "runtime_manager_fast_path",
        "reason": "web_close_button",
        "verifiedAt": "2026-06-12T10:40:00+00:00",
    }


def test_handle_close_workbench_falls_back_to_launcher_when_fast_path_is_unavailable(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-close"},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }
    close_calls: list[str] = []
    open_observation = {
        "observedState": "open",
        "launcherStatePresent": True,
        "browserManaged": True,
        "browserWindowAlive": True,
        "windowProvider": "electron",
        "windowManaged": True,
        "backendPid": 28888,
        "backendAlive": True,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPort": 8000,
        "backendPortListening": True,
        "backendPortOwnerPid": 28888,
        "browserWindowPid": 29999,
        "sessionId": "managed-session",
        "url": "http://127.0.0.1:8000",
    }
    closed_observation = {
        "observedState": "closed",
        "launcherStatePresent": False,
        "browserManaged": True,
        "browserWindowAlive": False,
        "backendPid": 0,
        "backendAlive": False,
        "backendHealthy": False,
        "backendObserved": False,
        "backendPort": 8000,
        "backendPortListening": False,
        "backendPortOwnerPid": 0,
        "browserWindowPid": 0,
        "sessionId": "",
        "url": "http://127.0.0.1:8000",
    }

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", lambda: dict(open_observation))
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_runtime_manager_active_work_runs", lambda: [])
    monkeypatch.setattr(daemon, "_close_active_evolution_runs_for_shutdown", lambda: [])
    monkeypatch.setattr(daemon, "_wait_for_close_verification", lambda: (True, dict(closed_observation), 1))
    monkeypatch.setattr(
        daemon.RuntimeManagerDaemon,
        "_force_cleanup_workbench_processes",
        lambda self, observation=None: {"supported": False, "requested": [], "terminated": [], "remaining": []},
    )
    monkeypatch.setattr(
        daemon,
        "close_workbench",
        lambda: close_calls.append("launcher") or subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )

    result = runtime_daemon._handle_close_workbench(command_id="cmd-close", args={})

    assert result["ok"] is True
    assert result["closeStrategy"] == "launcher_internal_stop"
    assert result["lifecycleTimingsMs"]["launcher_action_ms"] >= 0
    assert result["lifecycleTimingsMs"]["fast_close_path_ms"] >= 0
    assert result["lifecycleTimingsMs"]["close_verification_attempts"] == 1
    assert close_calls == ["launcher"]


def test_clear_workbench_launcher_state_after_fast_close_preserves_launcher_control(tmp_path, monkeypatch):
    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps(
            {
                "sessionRole": "workbench",
                "sessionId": "session-workbench",
                "backendPid": 5000,
                "backendLaunchPid": 5001,
                "launcherBackendPid": 4100,
                "launcherBackendLaunchPid": 4101,
                "launcherControlPort": 8765,
                "launcherControlUrl": "http://127.0.0.1:8765/launcher",
                "browserManaged": True,
                "browserProfileDir": "workbench-profile",
                "workbenchBrowserProfileDir": "workbench-profile",
                "launcherBrowserProfileDir": "launcher-profile",
                "browserLaunchPid": 5200,
                "browserWindowPid": 5200,
                "workbenchBrowserLaunchPid": 5200,
                "workbenchBrowserWindowPid": 5200,
                "launcherBrowserLaunchPid": 4200,
                "launcherBrowserWindowPid": 4200,
                "supervisorPid": 5300,
                "runtimeSceneId": "scene-workbench",
                "runtimeSceneDir": "logs/runtime_scenes/scene-workbench",
                "launcherControlStartedAt": "2026-06-12T10:30:00+00:00",
                "startedAt": "2026-06-12T10:31:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", state_path)
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: int(pid) in {4100, 4200})

    result = workbench_controller.clear_workbench_launcher_state_after_close()
    saved = json.loads(state_path.read_text(encoding="utf-8"))

    assert result["preservedLauncherControlState"] is True
    assert result["removedState"] is False
    assert saved["sessionRole"] == "launcher_control_surface"
    assert saved["backendPid"] == 0
    assert saved["backendLaunchPid"] == 0
    assert saved["browserProfileDir"] == "launcher-profile"
    assert saved["browserLaunchPid"] == 4200
    assert saved["browserWindowPid"] == 4200
    assert saved["workbenchBrowserLaunchPid"] == 0
    assert saved["workbenchBrowserWindowPid"] == 0
    assert saved["supervisorPid"] == 0
    assert saved["runtimeSceneId"] is None
    assert saved["runtimeSceneDir"] is None
    assert saved["startedAt"] == "2026-06-12T10:30:00+00:00"


def test_persist_workbench_launcher_state_after_open_replaces_control_surface_snapshot(tmp_path, monkeypatch):
    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps(
            {
                "sessionRole": "launcher_control_surface",
                "sessionId": "control-session",
                "desiredState": "open",
                "observedState": "open",
                "phase": "steady",
                "backendPid": 0,
                "backendLaunchPid": 0,
                "launcherBackendPid": 38312,
                "launcherBackendLaunchPid": 38312,
                "launcherControlPort": 8765,
                "launcherControlUrl": "http://127.0.0.1:8765/launcher",
                "browserManaged": True,
                "browserProfileDir": "launcher-profile",
                "workbenchBrowserProfileDir": "workbench-profile",
                "launcherBrowserProfileDir": "launcher-profile",
                "browserLaunchPid": 3300,
                "browserWindowPid": 3300,
                "workbenchBrowserLaunchPid": 0,
                "workbenchBrowserWindowPid": 0,
                "launcherBrowserLaunchPid": 3300,
                "launcherBrowserWindowPid": 3300,
                "url": "http://127.0.0.1:8000",
                "statusLine": "Workbench is running.",
                "lastReason": "python_launcher_start",
                "lastSource": "python_launcher",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", state_path)
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda event_type, payload, **_kwargs: events.append((event_type, payload)),
    )

    result = workbench_controller.persist_workbench_launcher_state_after_open(
        {
            "sessionId": "workbench-session",
            "backendPid": 54856,
            "backendLaunchPid": 54856,
            "backendPort": 8000,
            "backendObserved": True,
            "backendHealthy": True,
            "browserManaged": True,
            "browserWindowAlive": True,
            "windowProvider": "electron",
            "windowManaged": True,
            "browserLaunchPid": 59400,
            "browserWindowPid": 59400,
            "browserProfileDir": "workbench-profile",
            "url": "http://127.0.0.1:8000",
        },
        last_reason="launcher_restart_button",
        last_source="launcher_api",
    )
    saved = json.loads(state_path.read_text(encoding="utf-8"))

    assert result["updatedState"] is True
    assert saved["sessionRole"] == "workbench"
    assert saved["sessionId"] == "workbench-session"
    assert saved["backendPid"] == 54856
    assert saved["backendLaunchPid"] == 54856
    assert saved["browserProfileDir"] == "workbench-profile"
    assert saved["browserWindowPid"] == 59400
    assert saved["workbenchBrowserLaunchPid"] == 59400
    assert saved["workbenchBrowserWindowPid"] == 59400
    assert saved["launcherBackendPid"] == 38312
    assert saved["launcherBrowserWindowPid"] == 3300
    assert saved["lastReason"] == "launcher_restart_button"
    assert saved["lastSource"] == "launcher_api"
    assert saved["observedState"] == "open"
    assert saved["lifecycleConsistency"] == "consistent"
    assert saved["statusLine"] == "Workbench is running."
    assert events[-1][0] == "launcher.state.workbench_open_persisted"


def test_persist_workbench_launcher_state_after_open_keeps_backend_only_as_partial(tmp_path, monkeypatch):
    state_path = tmp_path / "state.json"
    state_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", state_path)
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda *_args, **_kwargs: None,
    )

    result = workbench_controller.persist_workbench_launcher_state_after_open(
        {
            "sessionId": "backend-only",
            "backendPid": 27700,
            "backendLaunchPid": 27700,
            "backendPort": 8002,
            "backendObserved": True,
            "backendAlive": True,
            "backendHealthy": True,
            "browserManaged": False,
            "browserWindowAlive": False,
            "browserLaunchPid": 0,
            "browserWindowPid": 0,
            "windowProvider": "electron",
            "url": "http://127.0.0.1:8002",
        },
        last_reason="electron_main_restart",
        last_source="runtime_manager",
    )
    saved = json.loads(state_path.read_text(encoding="utf-8"))

    assert result["updatedState"] is True
    assert saved["observedState"] == "partial"
    assert saved["browserWindowPid"] == 0
    assert saved["lifecycleConsistency"] == "browser_missing"
    assert saved["statusLine"] == "Workbench window is closed; backend is still running."


def test_persist_workbench_launcher_state_after_open_keeps_window_only_as_partial(tmp_path, monkeypatch):
    state_path = tmp_path / "state.json"
    state_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", state_path)
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda *_args, **_kwargs: None,
    )

    result = workbench_controller.persist_workbench_launcher_state_after_open(
        {
            "sessionId": "window-only",
            "backendPid": 0,
            "backendObserved": False,
            "backendHealthy": False,
            "browserManaged": True,
            "browserWindowAlive": True,
            "windowProvider": "electron",
            "windowManaged": True,
            "browserLaunchPid": 29100,
            "browserWindowPid": 29100,
            "url": "http://127.0.0.1:8003",
        },
        last_reason="electron_window_recovered",
        last_source="runtime_manager",
    )
    saved = json.loads(state_path.read_text(encoding="utf-8"))

    assert result["updatedState"] is True
    assert saved["observedState"] == "partial"
    assert saved["backendMissing"] is True
    assert saved["frontendOrphaned"] is True
    assert saved["lifecycleConsistency"] == "backend_missing"
    assert saved["statusLine"] == "Workbench window is open; backend is unavailable."


def test_persist_workbench_launcher_state_after_open_does_not_treat_pids_as_readiness(tmp_path, monkeypatch):
    state_path = tmp_path / "state.json"
    state_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", state_path)
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda *_args, **_kwargs: None,
    )

    result = workbench_controller.persist_workbench_launcher_state_after_open(
        {
            "sessionId": "stale-pids",
            "backendPid": 30100,
            "browserManaged": True,
            "browserWindowPid": 30200,
        }
    )
    saved = json.loads(state_path.read_text(encoding="utf-8"))

    assert result["updatedState"] is True
    assert saved["observedState"] == "closed"
    assert saved["statusLine"] == "Workbench is unavailable."


def test_persist_workbench_launcher_state_after_open_normalizes_url_to_origin(tmp_path, monkeypatch):
    """SCI-049: state.json stores the app entrypoint origin, never a deep path."""

    state_path = tmp_path / "state.json"
    state_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", state_path)
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda *_args, **_kwargs: None,
    )

    workbench_controller.persist_workbench_launcher_state_after_open(
        {
            "sessionId": "pinned-url",
            "backendPid": 31100,
            "backendLaunchPid": 31100,
            "backendPort": 8000,
            "backendObserved": True,
            "backendHealthy": True,
            "browserManaged": True,
            "browserWindowAlive": True,
            "windowProvider": "electron",
            "windowManaged": True,
            "browserLaunchPid": 31200,
            "browserWindowPid": 31200,
            "url": "http://127.0.0.1:8000/chat?session=abc&tab=1",
        }
    )
    saved = json.loads(state_path.read_text(encoding="utf-8"))

    assert saved["url"] == "http://127.0.0.1:8000"


def test_persist_workbench_launcher_state_after_open_normalizes_previous_state_url(tmp_path, monkeypatch):
    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps({"url": "http://localhost:8000/teams?questionId=Q-1#node"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", state_path)
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda *_args, **_kwargs: None,
    )

    workbench_controller.persist_workbench_launcher_state_after_open(
        {
            "sessionId": "window-only-dirty-state",
            "backendPid": 0,
            "browserManaged": True,
            "browserWindowAlive": True,
            "windowProvider": "electron",
            "windowManaged": True,
            "browserLaunchPid": 31300,
            "browserWindowPid": 31300,
        }
    )
    saved = json.loads(state_path.read_text(encoding="utf-8"))

    assert saved["url"] == "http://localhost:8000"


def test_persist_workbench_launcher_state_after_open_fail_open_on_unparseable_url(tmp_path, monkeypatch):
    """SCI-049: normalization must never block persistence; keep the raw value."""

    state_path = tmp_path / "state.json"
    state_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", state_path)
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        workbench_controller,
        "append_runtime_manager_file_event",
        lambda event_type, payload, **_kwargs: events.append((event_type, payload)),
    )

    workbench_controller.persist_workbench_launcher_state_after_open(
        {
            "sessionId": "unparseable-url",
            "backendPid": 31400,
            "backendLaunchPid": 31400,
            "backendPort": 8000,
            "backendObserved": True,
            "backendHealthy": True,
            "browserManaged": True,
            "browserWindowAlive": True,
            "windowProvider": "electron",
            "windowManaged": True,
            "browserLaunchPid": 31500,
            "browserWindowPid": 31500,
            "url": "http://[::1:bad",
        }
    )
    saved = json.loads(state_path.read_text(encoding="utf-8"))

    assert saved["url"] == "http://[::1:bad"
    normalize_events = [item for item in events if item[0] == "workbench.url.origin_normalize_failed"]
    assert normalize_events
    assert normalize_events[-1][1]["context"] == "persist_workbench_launcher_state_after_open"
    assert normalize_events[-1][1]["reason"] == "url_parse_failed"


def test_reconcile_workbench_endpoint_normalizes_state_url_to_origin(monkeypatch):
    """SCI-049: observation endpoints inherit the origin-only entrypoint."""

    listening_ports = {8000}
    monkeypatch.setattr(
        workbench_controller,
        "_port_is_listening_socket",
        lambda port: port in listening_ports,
    )

    listening_url, listening_port = workbench_controller._reconcile_workbench_endpoint(
        "http://127.0.0.1:8000/chat?session=abc",
        0,
        {},
    )
    assert listening_url == "http://127.0.0.1:8000"
    assert listening_port == 8000

    listening_ports.clear()
    listening_ports.add(8002)
    fallback_url, fallback_port = workbench_controller._reconcile_workbench_endpoint(
        "http://127.0.0.1:8000/chat?session=abc",
        0,
        {"backendPort": 8002},
    )
    assert fallback_url == "http://127.0.0.1:8002"
    assert fallback_port == 8002

    listening_ports.clear()
    dead_url, dead_port = workbench_controller._reconcile_workbench_endpoint(
        "http://127.0.0.1:8000/chat?session=abc",
        0,
        {"backendPort": 8003},
    )
    assert dead_url == "http://127.0.0.1:8000"
    assert dead_port == 8000


def test_handle_force_close_workbench_marks_work_runs_and_verifies_close(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    saved_states: list[dict] = []
    events: list[tuple[str, dict]] = []
    cleanup_calls: list[dict] = []
    state_cleanup_calls: list[str] = []
    state_holder = {
        "value": {
            "command": {"activeCommandId": "cmd-force"},
            "workbench": {
                "desiredState": "open",
                "observedState": "open",
                "phase": "steady",
            },
        },
    }
    open_observation = {
        "observedState": "open",
        "launcherStatePresent": True,
        "browserManaged": True,
        "browserWindowAlive": True,
        "windowProvider": "electron",
        "windowManaged": True,
        "backendPid": 28888,
        "browserLaunchPid": 29999,
        "browserWindowPid": 29999,
        "backendAlive": True,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPortListening": True,
        "backendPortOwnerPid": 28888,
        "sessionId": "managed-session",
        "url": "http://127.0.0.1:8000",
        "browserProfileDir": "C:/tmp/vibelution-workbench-profile",
    }
    closed_observation = {
        "observedState": "closed",
        "launcherStatePresent": False,
        "browserManaged": True,
        "browserWindowAlive": False,
        "backendPid": 0,
        "browserLaunchPid": 0,
        "browserWindowPid": 0,
        "backendAlive": False,
        "backendHealthy": False,
        "backendObserved": False,
        "backendPortListening": False,
        "backendPortOwnerPid": 0,
        "sessionId": "",
        "url": "http://127.0.0.1:8000",
        "browserProfileDir": "C:/tmp/vibelution-workbench-profile",
    }

    monkeypatch.setattr(daemon, "load_state", lambda: json.loads(json.dumps(state_holder["value"])))

    def fake_save_state(next_state):
        persisted = json.loads(json.dumps(next_state))
        state_holder["value"] = persisted
        saved_states.append(persisted)
        return persisted

    monkeypatch.setattr(daemon, "save_state", fake_save_state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-06-09T08:00:00+00:00")
    monkeypatch.setattr(daemon, "observe_workbench", _repeat_last([open_observation, closed_observation, closed_observation]))
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(
        daemon,
        "_runtime_manager_active_work_runs",
        lambda: (_ for _ in ()).throw(AssertionError("force close must not use regular active-work block")),
    )
    monkeypatch.setattr(
        daemon,
        "_persistent_active_work_run_snapshots",
        lambda: [{"runKind": "chat_turn", "runId": "chat-live", "status": "running", "sessionId": "session-live"}],
    )
    monkeypatch.setattr(
        daemon,
        "_mark_persistent_active_work_runs_force_stopped",
        lambda reason: [{"kind": "chat_turn", "runId": "chat-live", "status": "stopped_by_user", "reason": reason}],
    )
    monkeypatch.setattr(
        daemon,
        "_close_active_evolution_runs_for_shutdown",
        lambda: [{"kind": "self_evolution_run", "runId": "self-live", "status": "cancelled"}],
    )
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(
        daemon,
        "_wait_for_close_verification",
        lambda: (True, dict(closed_observation), 1),
    )
    monkeypatch.setattr(daemon, "_cleanup_result_confirms_workbench_closed", lambda cleanup_result, observation: False)
    monkeypatch.setattr(
        daemon,
        "clear_workbench_launcher_state_after_close",
        lambda: state_cleanup_calls.append("cleanup") or {"preservedLauncherControlState": True, "reason": "launcher_control_process_alive"},
    )

    def fake_cleanup(self, observation=None):
        cleanup_calls.append(dict(observation or {}))
        return {"supported": True, "requested": [28888, 29999], "terminated": [28888, 29999], "remaining": []}

    monkeypatch.setattr(daemon.RuntimeManagerDaemon, "_force_cleanup_workbench_processes", fake_cleanup)

    result = runtime_daemon._handle_force_close_workbench(
        command_id="cmd-force",
        args={"reason": "launcher_force_stop_button", "source": "launcher_api"},
    )

    assert result["ok"] is True
    assert result["message"] == "Workbench force closed."
    assert result["residualCleanup"]["terminated"] == [28888, 29999]
    assert result["launcherStateCleanup"]["reason"] == "launcher_control_process_alive"
    assert result["closedEvolutionRuns"] == [{"kind": "self_evolution_run", "runId": "self-live", "status": "cancelled"}]
    assert result["forceStoppedWorkRuns"] == [
        {"kind": "chat_turn", "runId": "chat-live", "status": "stopped_by_user", "reason": "launcher_force_stop_button"}
    ]
    assert cleanup_calls[0]["browserWindowPid"] == 29999
    assert state_cleanup_calls == ["cleanup"]
    assert saved_states[0]["workbench"]["desiredState"] == "closed"
    assert saved_states[0]["workbench"]["phase"] == "force_stopping"
    assert saved_states[0]["workbench"]["lastReason"] == "launcher_force_stop_button"
    assert saved_states[0]["workbench"]["lastSource"] == "launcher_api"
    assert saved_states[-1]["workbench"]["desiredState"] == "closed"
    assert saved_states[-1]["workbench"]["phase"] == "steady"
    requested_event = next(payload for event_type, payload in events if event_type == "workbench.force_close.requested")
    succeeded_event = next(payload for event_type, payload in events if event_type == "workbench.force_close.verification_succeeded")
    assert requested_event["activeWorkCount"] == 1
    assert succeeded_event["attempts"] == 1


def test_handle_force_close_workbench_uses_cleanup_result_as_verification(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state_holder = {
        "value": {
            "command": {"activeCommandId": "cmd-force"},
            "workbench": {
                "desiredState": "open",
                "observedState": "open",
                "phase": "steady",
            },
        },
    }
    saved_states: list[dict] = []
    events: list[tuple[str, dict]] = []
    state_cleanup_calls: list[str] = []
    open_observation = {
        "observedState": "open",
        "launcherStatePresent": True,
        "browserManaged": True,
        "browserWindowAlive": True,
        "windowProvider": "electron",
        "windowManaged": True,
        "backendPid": 28888,
        "browserLaunchPid": 29999,
        "browserWindowPid": 29999,
        "backendAlive": True,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPort": 0,
        "backendPortListening": False,
        "backendPortOwnerPid": 0,
        "sessionId": "managed-session",
        "url": "http://127.0.0.1:8000",
        "browserProfileDir": "C:/tmp/vibelution-workbench-profile",
    }

    monkeypatch.setattr(daemon, "load_state", lambda: json.loads(json.dumps(state_holder["value"])))

    def fake_save_state(next_state):
        persisted = json.loads(json.dumps(next_state))
        state_holder["value"] = persisted
        saved_states.append(persisted)
        return persisted

    monkeypatch.setattr(daemon, "save_state", fake_save_state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-06-27T08:45:00+00:00")
    monkeypatch.setattr(daemon, "observe_workbench", lambda: dict(open_observation))
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_persistent_active_work_run_snapshots", lambda: [])
    monkeypatch.setattr(daemon, "_mark_persistent_active_work_runs_force_stopped", lambda reason: [])
    monkeypatch.setattr(daemon, "_close_active_evolution_runs_for_shutdown", lambda: [])
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(
        daemon,
        "_wait_for_close_verification",
        lambda: (_ for _ in ()).throw(AssertionError("cleanup result should skip close verification polling")),
    )
    monkeypatch.setattr(
        daemon,
        "clear_workbench_launcher_state_after_close",
        lambda: state_cleanup_calls.append("cleanup") or {"preservedLauncherControlState": True},
    )

    def fake_cleanup(self, observation=None):
        return {"supported": True, "requested": [28888, 29999], "terminated": [28888, 29999], "remaining": []}

    monkeypatch.setattr(daemon.RuntimeManagerDaemon, "_force_cleanup_workbench_processes", fake_cleanup)

    result = runtime_daemon._handle_force_close_workbench(
        command_id="cmd-force",
        args={"reason": "launcher_force_stop_button", "source": "launcher_api"},
    )

    assert result["ok"] is True
    assert result["message"] == "Workbench force closed."
    assert result["residualCleanup"]["terminated"] == [28888, 29999]
    assert result["lifecycleTimingsMs"]["force_cleanup_ms"] >= 0
    assert result["lifecycleTimingsMs"]["close_verification_attempts"] == 0
    assert state_cleanup_calls == ["cleanup"]
    assert saved_states[-1]["workbench"]["phase"] == "steady"
    succeeded_event = next(payload for event_type, payload in events if event_type == "workbench.force_close.verification_succeeded")
    assert succeeded_event["attempts"] == 0
    assert succeeded_event["verificationSource"] == "cleanup_result"


def test_handle_force_close_workbench_cleans_launcher_state_when_already_satisfied(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-force"},
        "workbench": {
            "desiredState": "closed",
            "observedState": "closed",
            "phase": "steady",
        },
    }
    state_cleanup_calls: list[str] = []

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-06-15T01:45:00+00:00")
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "closed",
            "backendAlive": False,
            "backendHealthy": False,
            "backendObserved": False,
            "backendPortListening": False,
            "backendPortOwnerPid": 0,
            "backendPortOwnerResidual": False,
            "lifecycleConsistency": "consistent",
            "browserWindowAlive": False,
        },
    )
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_persistent_active_work_run_snapshots", lambda: [])
    monkeypatch.setattr(daemon, "_mark_persistent_active_work_runs_force_stopped", lambda reason: [])
    monkeypatch.setattr(daemon, "_close_active_evolution_runs_for_shutdown", lambda: [])
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: None)
    monkeypatch.setattr(
        daemon,
        "clear_workbench_launcher_state_after_close",
        lambda: state_cleanup_calls.append("cleanup") or {"preservedLauncherControlState": True, "reason": "launcher_control_process_alive"},
    )
    monkeypatch.setattr(
        runtime_daemon,
        "_force_cleanup_workbench_processes",
        lambda observation=None: (_ for _ in ()).throw(AssertionError("already-satisfied force close should not scan processes")),
    )

    result = runtime_daemon._handle_force_close_workbench(
        command_id="cmd-force",
        args={"reason": "launcher_force_stop_button", "source": "launcher_api"},
    )

    assert result["ok"] is True
    assert result["message"] == "Workbench is already closed."
    assert result["alreadySatisfied"] is True
    assert result["launcherStateCleanup"]["reason"] == "launcher_control_process_alive"
    assert state_cleanup_calls == ["cleanup"]


def test_force_close_marks_parallel_persistent_work_runs(tmp_path, monkeypatch):
    work_runs_dir = tmp_path / ".runtime" / "runtime-manager" / "work_runs"
    stale_at = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    store = WorkRunStore(root=work_runs_dir)
    store.persist_snapshot(
        "chat_turn",
        {
            "runId": "chat-alpha",
            "runKind": "chat_turn",
            "sessionId": "session-alpha",
            "status": "running",
            "updatedAt": stale_at,
        },
        active_run_id="chat-alpha",
    )
    store.persist_snapshot(
        "chat_turn",
        {
            "runId": "chat-beta",
            "runKind": "chat_turn",
            "sessionId": "session-beta",
            "status": "queued",
        },
        active_run_id="chat-alpha",
    )
    store.persist_snapshot(
        "chat_turn",
        {
            "runId": "chat-stale",
            "runKind": "chat_turn",
            "sessionId": "session-stale",
            "status": "running",
            "updatedAt": stale_at,
        },
        active_run_id="chat-alpha",
    )
    store.persist_snapshot(
        "chat_turn",
        {
            "runId": "chat-routed",
            "runKind": "chat_turn",
            "sessionId": "session-routed",
            "status": "routed",
        },
        active_run_id="chat-alpha",
    )
    store.persist_snapshot(
        "chat_turn",
        {
            "runId": "chat-partial",
            "runKind": "chat_turn",
            "sessionId": "session-partial",
            "status": "partial",
        },
        active_run_id="chat-alpha",
    )
    store.persist_snapshot(
        "chat_turn",
        {
            "runId": "chat-done",
            "runKind": "chat_turn",
            "sessionId": "session-done",
            "status": "completed",
            "finishedAt": "2026-06-09T08:00:00+00:00",
        },
        active_run_id="chat-alpha",
    )
    monkeypatch.setattr(work_run_store, "WORK_RUNS_DIR", work_runs_dir)

    stopped = daemon._mark_persistent_active_work_runs_force_stopped("launcher_force_stop_button")

    assert {item["runId"] for item in stopped} == {"chat-alpha", "chat-beta"}
    alpha = store.load_snapshot("chat_turn", "chat-alpha")
    beta = store.load_snapshot("chat_turn", "chat-beta")
    stale = store.load_snapshot("chat_turn", "chat-stale")
    routed = store.load_snapshot("chat_turn", "chat-routed")
    partial = store.load_snapshot("chat_turn", "chat-partial")
    done = store.load_snapshot("chat_turn", "chat-done")
    assert alpha and alpha["status"] == "stopped"
    assert beta and beta["status"] == "stopped"
    assert alpha["currentPhase"] == beta["currentPhase"] == ""
    assert alpha["terminalReason"] == beta["terminalReason"] == "force_stopped"
    assert alpha["rawStatus"] == beta["rawStatus"] == "force_stopped"
    assert "runtimeStatus" not in alpha
    assert beta["forceStopReason"] == "launcher_force_stop_button"
    assert stale and stale["status"] == "running"
    assert routed and routed["status"] == "routed"
    assert partial and partial["status"] == "partial"
    assert done and done["status"] == "completed"
    assert store.load_run_index("chat_turn")["activeRunId"] == ""


@pytest.mark.parametrize("kind", ["chat_turn", "self_evolution_run", "formal_run"])
def test_force_stop_snapshots_share_canonical_lifecycle_fields_for_every_kind(tmp_path, monkeypatch, kind):
    work_runs_dir = tmp_path / "work_runs"
    snapshot = {"runId": "force-run", "runKind": kind, "status": "running", "currentPhase": "reading", "runtimeStatus": "running"}
    monkeypatch.setattr(work_run_store, "WORK_RUNS_DIR", work_runs_dir)
    monkeypatch.setattr(daemon, "_persistent_active_work_run_snapshots", lambda: [snapshot])
    result = daemon._mark_persistent_active_work_runs_force_stopped("test-force-stop")
    stored = WorkRunStore(root=work_runs_dir).load_snapshot(kind, "force-run")
    assert result == [{"kind": kind, "runId": "force-run", "status": "stopped"}]
    assert stored["status"] == "stopped"
    assert stored["currentPhase"] == ""
    assert stored["terminalReason"] == stored["rawStatus"] == "force_stopped"
    assert stored["finishedAt"]
    assert "runtimeStatus" not in stored


def test_lifecycle_commands_interrupt_active_work_instead_of_blocking():
    runs = [
        {"kind": "chat_turn", "runId": "chat-live", "status": "running", "sessionId": "session-a"},
        {"kind": "formal_run", "runId": "formal-live", "status": "running"},
    ]

    blocked, allowed = daemon._filter_active_work_for_lifecycle_command(
        runs,
        command_type="close_workbench",
        args={"reason": "launcher_stop"},
    )

    assert blocked == []
    assert allowed == runs


def test_settle_active_work_records_chat_turn_resume_before_stop(monkeypatch):
    from core.web.services import session_service

    calls: list[dict] = []
    monkeypatch.setattr(
        session_service,
        "record_restart_resume_pending",
        lambda **kwargs: calls.append(kwargs),
    )
    monkeypatch.setattr(
        daemon,
        "_close_active_evolution_runs_for_shutdown",
        lambda: [{"kind": "self_evolution_run", "runId": "evo-live", "status": "stopped"}],
    )

    result = daemon._settle_active_work_for_lifecycle_stop()

    assert calls == [{"replace": False, "exclude_turn_ids": None}]
    assert result["closedEvolutionRuns"][0]["runId"] == "evo-live"


@pytest.mark.parametrize(
    ("freshness", "expected"),
    [
        ({"available": True, "reason": "", "behind": False}, True),
        ({"available": True, "reason": "", "behind": True}, False),
        ({"available": False, "reason": "no_running_fingerprint"}, False),
        ({"available": False, "reason": "git_probe_failed"}, True),
    ],
)
def test_electron_window_open_reuses_backend_only_when_it_runs_current_code(
    monkeypatch, freshness, expected
):
    monkeypatch.setattr(
        workbench_controller,
        "observe_workbench",
        lambda **kwargs: {
            "backendHealthy": True,
            "backendObserved": True,
            "backendPortConflict": False,
        },
    )
    monkeypatch.setattr(
        "core.web.services.code_freshness.resolve_backend_freshness",
        lambda **kwargs: freshness,
    )

    reused = workbench_controller._can_reuse_backend_for_electron_window_open(
        action="internal-start",
        session={"desktopSessionId": "desktop-live"},
    )

    assert reused is expected


def test_electron_window_open_does_not_reuse_unhealthy_backend(monkeypatch):
    monkeypatch.setattr(
        workbench_controller,
        "observe_workbench",
        lambda **kwargs: {
            "backendHealthy": False,
            "backendObserved": True,
            "backendPortConflict": False,
        },
    )

    assert (
        workbench_controller._can_reuse_backend_for_electron_window_open(
            action="internal-start",
            session={"desktopSessionId": "desktop-live"},
        )
        is False
    )


def test_handle_close_workbench_closes_active_evolution_runs(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-close"},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-05-19T09:00:00+00:00")
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        _repeat_last(
            [
                {
                    "observedState": "open",
                    "launcherStatePresent": True,
                    "browserManaged": True,
                    "browserWindowAlive": True,
                    "windowProvider": "electron",
                    "windowManaged": True,
                    "backendPid": 28888,
                    "browserLaunchPid": 29999,
                    "browserWindowPid": 29999,
                    "backendAlive": True,
                    "backendHealthy": True,
                    "backendObserved": True,
                    "backendPortListening": True,
                    "backendPortOwnerPid": 28888,
                    "sessionId": "managed-session",
                    "url": "http://127.0.0.1:8000",
                },
                {
                    "observedState": "closed",
                    "launcherStatePresent": False,
                    "browserManaged": True,
                    "browserWindowAlive": False,
                    "backendPid": 0,
                    "browserLaunchPid": 0,
                    "browserWindowPid": 0,
                    "backendAlive": False,
                    "backendHealthy": False,
                    "backendObserved": False,
                    "backendPortListening": False,
                    "backendPortOwnerPid": 0,
                    "sessionId": "",
                    "url": "http://127.0.0.1:8000",
                },
            ]
        ),
    )
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(
        daemon,
        "close_workbench",
        lambda: subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        daemon,
        "_close_active_evolution_runs_for_shutdown",
        lambda: [
            {"kind": "self_evolution_run", "runId": "web-self-active", "status": "cancelled"},
            {"kind": "supervised_evolution_run", "runId": "web-supervised-active", "status": "cancelled"},
        ],
    )

    result = runtime_daemon._handle_close_workbench(command_id="cmd-close", args={"stopManager": True})

    assert result["ok"] is True
    assert result["closedEvolutionRuns"] == [
        {"kind": "self_evolution_run", "runId": "web-self-active", "status": "cancelled"},
        {"kind": "supervised_evolution_run", "runId": "web-supervised-active", "status": "cancelled"},
    ]
    assert result["stopDaemon"] is True


def test_handle_close_workbench_claims_deferred_reopen_intent(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-close"},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }
    events: list[tuple[str, dict]] = []
    intent = {
        "intentId": "intent-reopen",
        "target": "workbench",
        "reason": "launcher_start",
        "requestedBy": "launcher_ps",
        "sourceCommandId": "cmd-open",
        "payload": {"action": "reopen_after_close", "noBrowser": True},
    }

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-05-19T09:00:00+00:00")
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        _repeat_last(
            [
                {
                    "observedState": "open",
                    "launcherStatePresent": True,
                    "browserManaged": True,
                    "browserWindowAlive": True,
                    "windowProvider": "electron",
                    "windowManaged": True,
                    "backendPid": 28888,
                    "browserLaunchPid": 29999,
                    "browserWindowPid": 29999,
                    "backendAlive": True,
                    "backendHealthy": True,
                    "backendObserved": True,
                    "backendPortListening": True,
                    "backendPortOwnerPid": 28888,
                    "sessionId": "managed-session",
                    "url": "http://127.0.0.1:8000",
                },
                {
                    "observedState": "closed",
                    "launcherStatePresent": False,
                    "browserManaged": True,
                    "browserWindowAlive": False,
                    "backendPid": 0,
                    "browserLaunchPid": 0,
                    "browserWindowPid": 0,
                    "backendAlive": False,
                    "backendHealthy": False,
                    "backendObserved": False,
                    "backendPortListening": False,
                    "backendPortOwnerPid": 0,
                    "sessionId": "",
                    "url": "http://127.0.0.1:8000",
                },
            ]
        ),
    )
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(
        daemon,
        "close_workbench",
        lambda: subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(daemon, "_close_active_evolution_runs_for_shutdown", lambda: [])
    monkeypatch.setattr(daemon, "_claim_workbench_reopen_intent", lambda: intent)
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    result = runtime_daemon._handle_close_workbench(command_id="cmd-close", args={"stopManager": True})

    assert result["ok"] is True
    assert result["stopDaemon"] is False
    assert result["runDeferredWorkbenchOpen"] is True
    assert result["restartIntent"]["intentId"] == "intent-reopen"
    assert ("workbench.reopen_after_close.claimed", daemon._workbench_reopen_intent_event_payload(intent, command_id="cmd-close")) in events


def test_handle_restart_self_evolution_run_creates_restart_intent(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-restart"},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "open",
            "backendPid": 28888,
            "backendAlive": True,
            "backendHealthy": True,
            "backendObserved": True,
            "backendPortListening": True,
            "backendPortOwnerPid": 28888,
            "browserManaged": True,
            "browserWindowAlive": True,
            "windowProvider": "electron",
            "windowManaged": True,
            "browserWindowPid": 29999,
        },
    )
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(
        daemon.self_evolution_control_service,
        "_LOCAL_REQUEST_SELF_EVOLUTION_RESTART",
        lambda run_id="", reason="": {
            "intentId": "intent-self",
            "target": "self_evolution_run",
            "reason": reason,
            "snapshot": {"runId": run_id, "status": "running"},
        },
    )

    result = runtime_daemon._handle_restart_self_evolution_run(
        command_id="cmd-restart",
        args={"runId": "web-self-123", "payload": {"reason": "code_update"}},
    )

    assert result["ok"] is True
    assert result["runId"] == "web-self-123"
    assert result["restartIntent"]["intentId"] == "intent-self"
    assert result["restartIntent"]["reason"] == "code_update"


def test_daemon_processes_pending_self_evolution_restart_intent(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    events: list[tuple[str, dict]] = []
    completions: list[tuple[str, str, str]] = []
    intent = {
        "intentId": "intent-self",
        "target": "self_evolution_run",
        "reason": "code_update",
        "payload": {"runId": "web-self-123"},
    }

    monkeypatch.setattr(daemon, "claim_next_restart_intent", lambda target="": intent if target == "self_evolution_run" else None)
    monkeypatch.setattr(
        daemon.self_evolution_control_service,
        "_LOCAL_FULFILL_SELF_EVOLUTION_RESTART",
        lambda claimed: {
            "runId": "web-self-123",
            "message": "queued",
            "snapshot": {"runId": "web-self-123", "status": "queued"},
        },
    )
    monkeypatch.setattr(
        daemon,
        "complete_restart_intent",
        lambda intent_id, status="completed", message="": completions.append((intent_id, status, message)) or {},
    )
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    runtime_daemon._process_self_evolution_restart_intent()

    assert completions == [("intent-self", "completed", "queued")]
    assert events == [
        (
            "self_evolution.restarted_from_intent",
            {
                "intentId": "intent-self",
                "runId": "web-self-123",
                "status": "queued",
                "reason": "code_update",
            },
        )
    ]


def test_self_evolution_restart_intent_still_processed_when_electron_owns_queue(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    events: list[tuple[str, dict]] = []
    completions: list[tuple[str, str, str]] = []
    claims: list[str] = []
    intent = {
        "intentId": "intent-self-electron",
        "target": "self_evolution_run",
        "reason": "code_update",
        "payload": {"runId": "web-self-456"},
    }

    monkeypatch.setattr(daemon, "electron_owns_main_line_queue", lambda: True)
    monkeypatch.setattr(
        daemon,
        "claim_next_restart_intent",
        lambda target="": claims.append(target) or (intent if target == "self_evolution_run" else None),
    )
    monkeypatch.setattr(
        daemon.self_evolution_control_service,
        "_LOCAL_FULFILL_SELF_EVOLUTION_RESTART",
        lambda claimed: {
            "runId": "web-self-456",
            "message": "queued",
            "snapshot": {"runId": "web-self-456", "status": "queued"},
        },
    )
    monkeypatch.setattr(
        daemon,
        "complete_restart_intent",
        lambda intent_id, status="completed", message="": completions.append((intent_id, status, message)) or {},
    )
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))

    runtime_daemon._process_self_evolution_restart_intent()

    assert claims == ["self_evolution_run"]
    assert completions == [("intent-self-electron", "completed", "queued")]
    assert events and events[0][0] == "self_evolution.restarted_from_intent"


def test_handle_close_workbench_does_not_short_circuit_when_backend_port_is_still_owned(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-close"},
        "workbench": {
            "desiredState": "closed",
            "observedState": "closed",
            "phase": "steady",
        },
    }
    close_calls = []
    cleanup_calls: list[dict] = []

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-05-19T09:00:00+00:00")
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        _repeat_last(
            [
                {
                    "observedState": "closed",
                    "launcherStatePresent": True,
                    "browserManaged": True,
                    "browserWindowAlive": False,
                    "backendPid": 19964,
                    "backendAlive": False,
                    "backendHealthy": False,
                    "backendObserved": True,
                    "backendPort": 8766,
                    "backendPortListening": True,
                    "backendPortOwnerPid": 52396,
                    "browserLaunchPid": 5168,
                    "browserWindowPid": 5168,
                    "sessionId": "managed-session",
                    "url": "http://127.0.0.1:8766",
                },
                {
                    "observedState": "closed",
                    "launcherStatePresent": False,
                    "browserManaged": True,
                    "browserWindowAlive": False,
                    "backendPid": 0,
                    "backendAlive": False,
                    "backendHealthy": False,
                    "backendObserved": False,
                    "backendPort": 8766,
                    "backendPortListening": False,
                    "backendPortOwnerPid": 0,
                    "browserLaunchPid": 0,
                    "browserWindowPid": 0,
                    "sessionId": "",
                    "url": "http://127.0.0.1:8766",
                },
            ]
        ),
    )
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})

    def fake_close_workbench():
        close_calls.append("close")
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

    monkeypatch.setattr(daemon, "close_workbench", fake_close_workbench)
    monkeypatch.setattr(
        daemon.RuntimeManagerDaemon,
        "_force_cleanup_workbench_processes",
        lambda self, observation=None: cleanup_calls.append(dict(observation or {}))
        or {"supported": True, "requested": [52396], "terminated": [52396], "remaining": []},
    )

    result = runtime_daemon._handle_close_workbench(command_id="cmd-close", args={})

    assert result["ok"] is True
    assert result["message"] == "Workbench closed."
    assert result["closeStrategy"] == "runtime_manager_fast_path"
    assert cleanup_calls[0]["backendPortOwnerPid"] == 52396
    assert close_calls == []


def test_handle_close_workbench_cleans_residual_processes_and_can_stop_daemon(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-close"},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }
    cleanup_calls: list[dict] = []

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-05-19T09:00:00+00:00")
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "closed",
            "launcherStatePresent": False,
            "browserManaged": True,
            "browserWindowAlive": False,
            "backendPid": 0,
            "backendAlive": False,
            "backendHealthy": False,
            "backendObserved": False,
            "backendPort": 8766,
            "backendPortListening": False,
            "backendPortOwnerPid": 0,
            "browserLaunchPid": 0,
            "browserWindowPid": 0,
            "sessionId": "",
            "url": "http://127.0.0.1:8766",
        },
    )
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(
        daemon,
        "close_workbench",
        lambda: subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )

    def fake_cleanup(**kwargs):
        cleanup_calls.append(kwargs)
        return {"supported": True, "requested": [49780], "terminated": [49780], "remaining": []}

    monkeypatch.setattr(daemon, "terminate_unmanaged_workbench_processes", fake_cleanup)

    result = runtime_daemon._handle_close_workbench(
        command_id="cmd-close",
        args={"stopManager": True},
    )

    assert result["ok"] is True
    assert result["stopDaemon"] is True
    assert result["residualCleanup"]["terminated"] == [49780]
    assert cleanup_calls
    assert runtime_daemon._pid in cleanup_calls[0]["exclude_pids"]


def test_handle_close_workbench_includes_active_backend_in_residual_cleanup(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-close"},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }
    cleanup_calls: list[dict] = []
    observations = _repeat_last(
        [
            {
                "observedState": "open",
                "launcherStatePresent": True,
                "browserManaged": False,
                "browserWindowAlive": False,
                "backendPid": 2748,
                "backendLaunchPid": 2748,
                "backendAlive": True,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPort": 8000,
                "backendPortListening": True,
                "backendPortOwnerPid": 33556,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "browserLaunchPid": 0,
                "browserWindowPid": 0,
                "sessionId": "managed-session",
                "url": "http://127.0.0.1:8000",
            },
            {
                "observedState": "closed",
                "launcherStatePresent": False,
                "browserManaged": False,
                "browserWindowAlive": False,
                "backendPid": 0,
                "backendLaunchPid": 0,
                "backendAlive": False,
                "backendHealthy": False,
                "backendObserved": False,
                "backendPort": 8000,
                "backendPortListening": False,
                "backendPortOwnerPid": 0,
                "backendPortOwnerTrusted": False,
                "backendPortConflict": False,
                "browserLaunchPid": 0,
                "browserWindowPid": 0,
                "sessionId": "",
                "url": "http://127.0.0.1:8000",
            },
        ]
    )

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", observations)
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(
        daemon,
        "close_workbench",
        lambda: subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )

    def fake_cleanup(self, observation=None):
        cleanup_calls.append(dict(observation or {}))
        return {"supported": True, "requested": [2748, 33556], "terminated": [2748, 33556], "remaining": []}

    monkeypatch.setattr(daemon.RuntimeManagerDaemon, "_force_cleanup_workbench_processes", fake_cleanup)

    result = runtime_daemon._handle_close_workbench(command_id="cmd-close", args={})

    assert result["ok"] is True
    assert cleanup_calls
    assert cleanup_calls[0]["backendPid"] == 2748
    assert cleanup_calls[0]["backendPortOwnerPid"] == 33556
    assert result["closeStrategy"] == "runtime_manager_fast_path"


def test_handle_close_workbench_fails_when_post_close_verification_still_sees_browser(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-close"},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }
    observations = _repeat_last(
        [
            {
                "observedState": "open",
                "launcherStatePresent": True,
                "browserManaged": True,
                "browserWindowAlive": True,
                "windowProvider": "electron",
                "windowManaged": True,
                "backendPid": 6544,
                "backendLaunchPid": 6544,
                "backendAlive": True,
                "backendHealthy": True,
                "backendObserved": True,
                "backendPort": 8000,
                "backendPortListening": True,
                "backendPortOwnerPid": 14916,
                "backendPortOwnerTrusted": True,
                "backendPortConflict": False,
                "browserLaunchPid": 40736,
                "browserWindowPid": 40736,
                "sessionId": "managed-session",
                "url": "http://127.0.0.1:8000",
            },
            {
                "observedState": "open",
                "launcherStatePresent": True,
                "browserManaged": True,
                "browserWindowAlive": True,
                "windowProvider": "electron",
                "windowManaged": True,
                "backendPid": 0,
                "backendLaunchPid": 6544,
                "backendAlive": False,
                "backendHealthy": False,
                "backendObserved": False,
                "backendPort": 8000,
                "backendPortListening": False,
                "backendPortOwnerPid": 0,
                "backendPortOwnerTrusted": False,
                "backendPortConflict": False,
                "browserLaunchPid": 40736,
                "browserWindowPid": 40736,
                "sessionId": "managed-session",
                "url": "http://127.0.0.1:8000",
            },
        ]
    )
    events: list[tuple[str, dict]] = []

    monkeypatch.setattr(daemon, "electron_owns_main_line_queue", lambda: False)
    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-05-24T05:30:00+00:00")
    monkeypatch.setattr(daemon, "observe_workbench", observations)
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload: events.append((event_type, payload)))
    monkeypatch.setattr(daemon, "_CLOSE_VERIFICATION_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(
        daemon,
        "close_workbench",
        lambda: subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        runtime_daemon,
        "_cleanup_residual_workbench_processes",
        lambda: {"supported": True, "requested": [], "terminated": [], "remaining": []},
    )

    result = runtime_daemon._handle_command(
        {
            "commandId": "cmd-close",
            "type": "close_workbench",
            "requestedBy": "test",
            "args": {},
        }
    )

    assert result["ok"] is False
    assert result["errorType"] == "RuntimeError"
    assert "not fully stopped" in result["message"]
    assert any(event_type == "workbench.close.verification_failed" for event_type, _payload in events)
    failed_payload = next(payload for event_type, payload in events if event_type == "workbench.close.verification_failed")
    assert failed_payload["commandId"] == "cmd-close"
    assert failed_payload["browserWindowPid"] == 40736
    assert failed_payload["attempts"] == 1


def test_electron_owned_normal_close_stops_backend_without_terminating_window_owner(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-electron-close"},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
        },
    }
    observation = {
        "observedState": "open",
        "backendPid": 41001,
        "backendLaunchPid": 41001,
        "backendAlive": True,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPort": 8002,
        "backendPortListening": True,
        "backendPortOwnerPid": 41001,
        "backendPortOwnerTrusted": True,
        "browserManaged": True,
        "browserLaunchPid": 52001,
        "browserWindowPid": 52002,
        "browserWindowAlive": True,
        "windowProvider": "electron",
        "windowManaged": True,
        "sessionId": "desktop-session-1",
    }
    cleanup_calls: list[dict] = []
    state_cleanup_calls: list[str] = []

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", lambda **_kwargs: dict(observation))
    monkeypatch.setattr(
        daemon,
        "residual_process_payload",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("verified Electron backend cleanup must not trigger a second residual process scan")
        ),
    )
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_append_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(daemon, "_backend_port_is_closed_for_fast_close", lambda _port: True)
    monkeypatch.setattr(
        daemon,
        "close_workbench",
        lambda: (_ for _ in ()).throw(AssertionError("Electron-owned close must not use the legacy window close path")),
    )
    monkeypatch.setattr(
        daemon,
        "terminate_workbench_processes",
        lambda **kwargs: cleanup_calls.append(kwargs)
        or {"supported": True, "requested": [41001], "terminated": [41001], "remaining": []},
    )
    monkeypatch.setattr(
        daemon,
        "clear_workbench_launcher_state_after_close",
        lambda: state_cleanup_calls.append("cleanup") or {"removedState": True, "reason": "no_launcher_control_process_alive"},
    )

    result = runtime_daemon._handle_close_workbench(
        command_id="cmd-electron-close",
        args={"externalWindowOwner": "electron", "desktopSessionId": "desktop-session-1"},
    )

    assert result["ok"] is True
    assert result["externalWindowOwner"] == "electron"
    assert result["closePhase"] == "window_close_authorized"
    assert result["backendClosed"] is True
    assert state_cleanup_calls == ["cleanup"]
    assert result["launcherStateCleanup"]["reason"] == "no_launcher_control_process_alive"
    assert state["workbench"]["desiredState"] == "closed"
    assert state["workbench"]["observedState"] == "partial"
    assert state["workbench"]["phase"] == "closing"
    assert state["workbench"]["externalWindowOwner"] == "electron"
    assert state["workbench"]["closePhase"] == "window_close_authorized"
    assert state["residualProcesses"] == {"count": 0, "items": []}
    assert cleanup_calls[0]["browser_profile_dir"] == ""
    assert {runtime_daemon._pid, 52001, 52002}.issubset(set(cleanup_calls[0]["exclude_pids"]))


def test_electron_owned_force_close_preserves_window_owner_and_records_force_stop(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-electron-force"},
        "workbench": {"desiredState": "open", "observedState": "open", "phase": "steady"},
    }
    observation = {
        "observedState": "open",
        "backendPid": 42001,
        "backendAlive": True,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPort": 8002,
        "backendPortListening": True,
        "backendPortOwnerPid": 42001,
        "backendPortOwnerTrusted": True,
        "browserManaged": True,
        "browserLaunchPid": 53001,
        "browserWindowPid": 53002,
        "browserWindowAlive": True,
        "windowProvider": "electron",
        "windowManaged": True,
    }
    cleanup_calls: list[dict] = []
    state_cleanup_calls: list[str] = []

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", lambda **_kwargs: dict(observation))
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **_kwargs: {"count": 0, "items": []})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_append_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(daemon, "_persistent_active_work_run_snapshots", lambda: [{"runId": "chat-run-1"}])
    monkeypatch.setattr(daemon, "_close_active_evolution_runs_for_shutdown", list)
    monkeypatch.setattr(daemon, "_mark_persistent_active_work_runs_force_stopped", lambda _reason: [{"runId": "chat-run-1"}])
    monkeypatch.setattr(daemon, "_backend_port_is_closed_for_fast_close", lambda _port: True)
    monkeypatch.setattr(
        daemon,
        "terminate_workbench_processes",
        lambda **kwargs: cleanup_calls.append(kwargs)
        or {"supported": True, "requested": [42001], "terminated": [42001], "remaining": []},
    )
    monkeypatch.setattr(
        daemon,
        "clear_workbench_launcher_state_after_close",
        lambda: state_cleanup_calls.append("cleanup") or {"removedState": True, "reason": "no_launcher_control_process_alive"},
    )

    result = runtime_daemon._handle_force_close_workbench(
        command_id="cmd-electron-force",
        args={"externalWindowOwner": "electron", "desktopSessionId": "desktop-session-1"},
    )

    assert result["ok"] is True
    assert result["externalWindowOwner"] == "electron"
    assert result["activeWorkRuns"] == [{"runId": "chat-run-1"}]
    assert result["forceStoppedWorkRuns"] == [{"runId": "chat-run-1"}]
    assert state_cleanup_calls == ["cleanup"]
    assert result["launcherStateCleanup"]["reason"] == "no_launcher_control_process_alive"
    assert {runtime_daemon._pid, 53001, 53002}.issubset(set(cleanup_calls[0]["exclude_pids"]))


def test_runtime_snapshot_keeps_electron_owned_backend_close_pending_until_window_is_gone(monkeypatch):
    state = {
        "runtimeState": "running",
        "daemonRunning": True,
        "managerPid": 61001,
        "command": {},
        "workbench": {
            "desiredState": "closed",
            "observedState": "partial",
            "phase": "closing",
            "externalWindowOwner": "electron",
            "closePhase": "window_close_authorized",
        },
    }
    observation = {
        "observedState": "partial",
        "backendPid": 0,
        "backendAlive": False,
        "backendHealthy": False,
        "backendObserved": False,
        "backendPort": 8002,
        "backendPortListening": False,
        "backendPortOwnerPid": 0,
        "browserManaged": True,
        "browserWindowPid": 62002,
        "browserWindowAlive": True,
        "windowProvider": "electron",
        "windowManaged": True,
        "lifecycleConsistency": "orphaned_browser",
    }

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", lambda: dict(observation))
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: True)
    monkeypatch.setattr(daemon, "load_pid", lambda: 61001)
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **_kwargs: {"count": 0, "items": []})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "_append_event", lambda *_args, **_kwargs: None)

    snapshot = daemon.load_runtime_snapshot()

    assert snapshot["workbench"]["desiredState"] == "closed"
    assert snapshot["workbench"]["observedState"] == "partial"
    assert snapshot["workbench"]["phase"] == "closing"
    assert snapshot["workbench"]["externalWindowOwner"] == "electron"
    assert snapshot["workbench"]["closePhase"] == "window_close_authorized"
    assert snapshot["workbench"]["frontendOrphaned"] is False
    assert snapshot["workbench"]["lifecycleConsistency"] == "external_window_owner_pending_ack"


def test_runtime_snapshot_completes_electron_owned_close_after_window_exit(monkeypatch):
    state = {
        "runtimeState": "running",
        "daemonRunning": True,
        "managerPid": 61001,
        "command": {},
        "workbench": {
            "desiredState": "closed",
            "observedState": "partial",
            "phase": "closing",
            "externalWindowOwner": "electron",
            "closePhase": "window_close_authorized",
        },
    }
    observation = {
        "observedState": "closed",
        "backendPid": 0,
        "backendAlive": False,
        "backendHealthy": False,
        "backendObserved": False,
        "backendPort": 8002,
        "backendPortListening": False,
        "backendPortOwnerPid": 0,
        "browserManaged": True,
        "browserWindowPid": 0,
        "browserWindowAlive": False,
        "lifecycleConsistency": "consistent",
    }

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(daemon, "observe_workbench", lambda: dict(observation))
    monkeypatch.setattr(daemon, "is_daemon_running", lambda: True)
    monkeypatch.setattr(daemon, "load_pid", lambda: 61001)
    monkeypatch.setattr(daemon, "residual_process_payload", lambda **_kwargs: {"count": 0, "items": []})
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")
    monkeypatch.setattr(daemon, "_append_event", lambda *_args, **_kwargs: None)

    snapshot = daemon.load_runtime_snapshot()

    assert snapshot["workbench"]["desiredState"] == "closed"
    assert snapshot["workbench"]["observedState"] == "closed"
    assert snapshot["workbench"]["phase"] == "steady"
    assert snapshot["workbench"]["externalWindowOwner"] == ""
    assert snapshot["workbench"]["closePhase"] == "window_closed_observed"


def test_handle_close_workbench_skips_residual_cleanup_for_plain_close_when_already_closed_without_residual(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-close"},
        "workbench": {
            "desiredState": "closed",
            "observedState": "closed",
            "phase": "steady",
        },
    }
    close_calls = []
    state_cleanup_calls = []

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "closed",
            "backendAlive": False,
            "backendHealthy": False,
            "backendObserved": False,
            "backendPortListening": False,
            "backendPortOwnerPid": 0,
            "backendPortOwnerResidual": False,
            "lifecycleConsistency": "consistent",
            "browserWindowAlive": False,
        },
    )
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(
        daemon,
        "residual_process_payload",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("already-closed clean path must reuse bounded residual evidence")
        ),
    )
    monkeypatch.setattr(
        daemon,
        "close_workbench",
        lambda: close_calls.append("close") or subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        runtime_daemon,
        "_cleanup_residual_workbench_processes",
        lambda: (_ for _ in ()).throw(AssertionError("already-closed clean path should not scan residual processes")),
    )
    monkeypatch.setattr(
        daemon,
        "clear_workbench_launcher_state_after_close",
        lambda: state_cleanup_calls.append("cleanup") or {"preservedLauncherControlState": True, "reason": "launcher_control_process_alive"},
    )

    result = runtime_daemon._handle_close_workbench(
        command_id="cmd-close",
        args={"stopManager": False},
    )

    assert result["ok"] is True
    assert result["message"] == "Workbench is already closed."
    assert result["stopDaemon"] is False
    assert result["residualCleanup"]["skipped"] == "already_closed_no_residual"
    assert result["launcherStateCleanup"]["reason"] == "launcher_control_process_alive"
    assert state["workbench"]["cleanupProof"]["valid"] is True
    assert state_cleanup_calls == ["cleanup"]
    assert close_calls == []


def test_handle_close_workbench_cleans_residual_processes_when_already_closed_with_residual(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    state = {
        "command": {"activeCommandId": "cmd-close"},
        "workbench": {
            "desiredState": "closed",
            "observedState": "closed",
            "phase": "steady",
        },
    }
    cleanup_calls = []
    close_calls = []
    state_cleanup_calls = []

    monkeypatch.setattr(daemon, "load_state", lambda: state)
    monkeypatch.setattr(daemon, "save_state", lambda next_state: next_state)
    monkeypatch.setattr(
        daemon,
        "observe_workbench",
        lambda: {
            "observedState": "closed",
            "backendAlive": False,
            "backendHealthy": False,
            "backendObserved": False,
            "backendPortListening": False,
            "backendPortOwnerPid": 0,
            "backendPortOwnerResidual": True,
            "lifecycleConsistency": "residual_backend",
            "browserWindowAlive": False,
        },
    )
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(
        daemon,
        "close_workbench",
        lambda: close_calls.append("close") or subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        runtime_daemon,
        "_cleanup_residual_workbench_processes",
        lambda: cleanup_calls.append("cleanup") or {"supported": True, "requested": [49128], "terminated": [49128], "remaining": []},
    )
    monkeypatch.setattr(
        daemon,
        "clear_workbench_launcher_state_after_close",
        lambda: state_cleanup_calls.append("cleanup") or {"preservedLauncherControlState": True, "reason": "launcher_control_process_alive"},
    )

    result = runtime_daemon._handle_close_workbench(
        command_id="cmd-close",
        args={"stopManager": True},
    )

    assert result["ok"] is True
    assert result["message"] == "Workbench is already closed."
    assert result["stopDaemon"] is True
    assert result["residualCleanup"]["terminated"] == [49128]
    assert result["launcherStateCleanup"]["reason"] == "launcher_control_process_alive"
    assert cleanup_calls == ["cleanup"]
    assert state_cleanup_calls == ["cleanup"]
    assert close_calls == []


def test_observe_workbench_marks_trusted_backend_partial_when_managed_window_is_missing(tmp_path, monkeypatch):
    launcher_state_path = tmp_path / "state.json"
    launcher_state_path.write_text(
        json.dumps(
            {
                "backendPid": 19964,
                "browserWindowPid": 5168,
                "browserManaged": True,
                "url": "http://127.0.0.1:8766",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", launcher_state_path)
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: False)
    monkeypatch.setattr(workbench_controller, "_is_backend_healthy", lambda url: False)
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 52396)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: False)
    monkeypatch.setattr(
        workbench_controller,
        "_repo_workbench_backend_kind",
        lambda pid: "managed_workbench_backend" if pid == 52396 else "",
    )

    observation = workbench_controller.observe_workbench()

    assert observation["observedState"] == "partial"
    assert observation["backendObserved"] is True
    assert observation["backendPortListening"] is True
    assert observation["backendPortOwnerPid"] == 52396
    assert observation["backendPortOwnerKind"] == "managed_workbench_backend"
    assert observation["backendPortOwnerTrusted"] is True
    assert observation["backendPortOwnerResidual"] is False
    assert observation["backendPortConflict"] is False
    assert observation["browserWindowAlive"] is False
    assert observation["lifecycleConsistency"] == "browser_missing"


def test_observe_workbench_treats_trusted_headless_backend_as_open_when_tracked_pid_is_dead(tmp_path, monkeypatch):
    launcher_state_path = tmp_path / "state.json"
    launcher_state_path.write_text(
        json.dumps(
            {
                "backendPid": 19964,
                "browserWindowPid": 0,
                "browserManaged": False,
                "url": "http://127.0.0.1:8766",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", launcher_state_path)
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: False)
    monkeypatch.setattr(workbench_controller, "_is_backend_healthy", lambda url: False)
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 52396)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: False)
    monkeypatch.setattr(
        workbench_controller,
        "_repo_workbench_backend_kind",
        lambda pid: "managed_workbench_backend" if pid == 52396 else "",
    )

    observation = workbench_controller.observe_workbench()

    assert observation["observedState"] == "open"
    assert observation["backendObserved"] is True
    assert observation["browserManaged"] is False
    assert observation["browserWindowAlive"] is False
    assert observation["lifecycleConsistency"] == "consistent"


def test_observe_workbench_does_not_treat_external_port_owner_as_open(tmp_path, monkeypatch):
    launcher_state_path = tmp_path / "state.json"
    launcher_state_path.write_text(
        json.dumps(
            {
                "backendPid": 19964,
                "browserWindowPid": 0,
                "browserManaged": True,
                "url": "http://127.0.0.1:8766",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", launcher_state_path)
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: False)
    monkeypatch.setattr(workbench_controller, "_is_backend_healthy", lambda url: True)
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 52396)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: True)
    monkeypatch.setattr(workbench_controller, "_repo_workbench_backend_kind", lambda pid: "")

    observation = workbench_controller.observe_workbench()

    assert observation["observedState"] == "closed"
    assert observation["backendObserved"] is False
    assert observation["backendPortListening"] is True
    assert observation["backendPortOwnerPid"] == 52396
    assert observation["backendPortOwnerKind"] == ""
    assert observation["backendPortOwnerTrusted"] is False
    assert observation["backendPortOwnerResidual"] is False
    assert observation["backendPortConflict"] is True


def test_observe_workbench_reports_unmanaged_repo_port_owner_as_residual(tmp_path, monkeypatch):
    launcher_state_path = tmp_path / "state.json"
    launcher_state_path.write_text(
        json.dumps(
            {
                "backendPid": 19964,
                "browserWindowPid": 0,
                "browserManaged": True,
                "url": "http://127.0.0.1:8766",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(workbench_controller, "LAUNCHER_STATE_PATH", launcher_state_path)
    monkeypatch.setattr(workbench_controller, "_is_process_alive", lambda pid: False)
    monkeypatch.setattr(workbench_controller, "_is_backend_healthy", lambda url: True)
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port", lambda port: 52396)
    monkeypatch.setattr(workbench_controller, "_port_is_listening_socket", lambda port: True)
    monkeypatch.setattr(
        workbench_controller,
        "_repo_workbench_backend_kind",
        lambda pid: "unmanaged_workbench" if pid == 52396 else "",
    )

    observation = workbench_controller.observe_workbench()

    assert observation["observedState"] == "closed"
    assert observation["backendObserved"] is False
    assert observation["backendHealthy"] is True
    assert observation["backendPortListening"] is True
    assert observation["backendPortOwnerPid"] == 52396
    assert observation["backendPortOwnerKind"] == "unmanaged_workbench"
    assert observation["backendPortOwnerTrusted"] is False
    assert observation["backendPortOwnerResidual"] is True
    assert observation["backendPortConflict"] is False
    assert observation["lifecycleConsistency"] == "residual_backend"


def test_snapshot_residual_exclusions_keep_untrusted_residual_port_owner(monkeypatch):
    monkeypatch.setattr(daemon.os, "getpid", lambda: 700)
    monkeypatch.setattr(daemon, "list_repo_runtime_processes", lambda project_root: [])

    excluded = daemon._snapshot_residual_excluded_pids(
        {
            "backendPid": 0,
            "backendLaunchPid": 0,
            "backendPortOwnerPid": 52396,
            "backendPortOwnerTrusted": False,
            "backendPortOwnerResidual": True,
            "browserLaunchPid": 0,
            "browserWindowPid": 0,
        },
        manager_pid=701,
    )

    assert 700 in excluded
    assert 701 in excluded
    assert 52396 not in excluded


def test_snapshot_residual_exclusions_keep_trusted_port_owner_out_of_residuals(monkeypatch):
    monkeypatch.setattr(daemon.os, "getpid", lambda: 700)
    monkeypatch.setattr(daemon, "list_repo_runtime_processes", lambda project_root: [])

    excluded = daemon._snapshot_residual_excluded_pids(
        {
            "backendPid": 0,
            "backendLaunchPid": 0,
            "backendPortOwnerPid": 52396,
            "backendPortOwnerTrusted": True,
            "backendPortOwnerResidual": False,
            "browserLaunchPid": 0,
            "browserWindowPid": 0,
        },
        manager_pid=701,
    )

    assert 52396 in excluded


def test_listening_pid_for_port_prefers_psutil(monkeypatch):
    class LocalAddress:
        port = 8766

    class Connection:
        laddr = LocalAddress()
        status = "LISTEN"
        pid = 52396

    class FakePsutil:
        @staticmethod
        def net_connections(kind):
            assert kind == "tcp"
            return [Connection()]

    monkeypatch.setitem(sys.modules, "psutil", FakePsutil)
    monkeypatch.setattr(workbench_controller.os, "name", "nt", raising=False)
    monkeypatch.setattr(workbench_controller, "_listening_pid_for_port_windows", lambda port: 0)

    assert workbench_controller._listening_pid_for_port(8766) == 52396


def test_residual_process_payload_reports_only_unmanaged_workbench(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    _patch_process_inventory_processes(
        monkeypatch,
        [
            {
                "pid": 49780,
                "ppid": 1,
                "name": "python.exe",
                "cmdline": ["python", "scripts/web_workbench.py", "--port", "8001", "--no-browser"],
                "cwd": str(repo),
            },
            {
                "pid": 18860,
                "ppid": 1,
                "name": "python.exe",
                "cmdline": ["python", "-m", "core.runtime_manager.cli", "daemon"],
                "cwd": str(repo),
            },
            {
                "pid": 3000,
                "ppid": 1,
                "name": "python.exe",
                "cmdline": ["python", "scripts/web_workbench.py", "--port", "9001", "--no-browser"],
                "cwd": str(other),
            },
        ],
    )

    payload = process_inventory.residual_process_payload(project_root=repo, exclude_pids={18860})

    assert payload["count"] == 1
    assert payload["items"][0]["pid"] == 49780
    assert payload["items"][0]["port"] == 8001


def test_residual_process_payload_uses_configured_port_for_workbench_without_port_arg(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(process_inventory, "configured_backend_port", lambda: 8000)
    _patch_process_inventory_processes(
        monkeypatch,
        [
            {
                "pid": 31832,
                "ppid": 50404,
                "name": "python.exe",
                "cmdline": ["python", "scripts/web_workbench.py", "--no-browser"],
                "cwd": str(repo),
            },
        ],
    )

    payload = process_inventory.residual_process_payload(project_root=repo)

    assert payload["count"] == 1
    assert payload["items"][0]["pid"] == 31832
    assert payload["items"][0]["kind"] == "unmanaged_workbench"
    assert payload["items"][0]["port"] == 8000


def test_residual_process_payload_ignores_launcher_managed_backend(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _patch_process_inventory_processes(
        monkeypatch,
        [
            {
                "pid": 22416,
                "ppid": 1,
                "name": "pythonw.exe",
                "cmdline": [
                    str(repo / ".venv" / "Scripts" / "pythonw.exe"),
                    "scripts/web_workbench.py",
                    "--port",
                    "8001",
                    "--no-browser",
                    "--managed-by-launcher",
                ],
                "cwd": str(repo),
            },
            {
                "pid": 49780,
                "ppid": 1,
                "name": "python.exe",
                "cmdline": ["python", "scripts/web_workbench.py", "--port", "8001", "--no-browser"],
                "cwd": str(repo),
            },
        ],
    )

    payload = process_inventory.residual_process_payload(project_root=repo)
    processes = process_inventory.list_repo_runtime_processes(project_root=repo)

    assert {item.kind for item in processes} == {"managed_workbench_backend", "unmanaged_workbench"}
    assert payload["count"] == 1
    assert payload["items"][0]["pid"] == 49780


def test_managed_browser_process_payload_groups_profile_children(monkeypatch, tmp_path):
    class MemoryInfo:
        def __init__(self, rss, private):
            self.rss = rss
            self.private = private

    profile_dir = tmp_path / "repo" / ".runtime" / "launcher" / "edge-app-profile"
    profile_dir.mkdir(parents=True)
    ordinary_profile = tmp_path / "Edge" / "User Data"
    ordinary_profile.mkdir(parents=True)
    mib = 1024 * 1024

    _patch_process_inventory_processes(
        monkeypatch,
        [
            {
                "pid": 100,
                "ppid": 1,
                "name": "msedge.exe",
                "cmdline": ["msedge.exe", f"--user-data-dir={profile_dir}", "--app=http://127.0.0.1:8000"],
                "memory_info": MemoryInfo(200 * mib, 180 * mib),
            },
            {
                "pid": 101,
                "ppid": 100,
                "name": "msedge.exe",
                "cmdline": ["msedge.exe", "--type=gpu-process"],
                "memory_info": MemoryInfo(120 * mib, 110 * mib),
            },
            {
                "pid": 102,
                "ppid": 100,
                "name": "msedge.exe",
                "cmdline": [
                    "msedge.exe",
                    "--type=renderer",
                    "--renderer-sub-type=extension",
                    f"--user-data-dir={profile_dir}",
                ],
                "memory_info": MemoryInfo(90 * mib, 80 * mib),
            },
            {
                "pid": 200,
                "ppid": 1,
                "name": "msedge.exe",
                "cmdline": ["msedge.exe", f"--user-data-dir={ordinary_profile}"],
                "memory_info": MemoryInfo(500 * mib, 450 * mib),
            },
        ],
    )

    payload = process_inventory.managed_browser_process_payload(profile_dir=profile_dir)

    assert payload["supported"] is True
    assert payload["count"] == 3
    assert payload["totalWorkingSetMB"] == 410
    assert payload["totalPrivateMB"] == 370
    assert {item["pid"] for item in payload["items"]} == {100, 101, 102}
    assert {item["type"] for item in payload["items"]} == {"browser", "gpu-process", "renderer"}
    assert any(item["subtype"] == "extension" for item in payload["items"])


def test_unmanaged_backend_cleanup_payload_leaves_frontend_dev_servers_out(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _patch_process_inventory_processes(
        monkeypatch,
        [
            {
                "pid": 49780,
                "ppid": 1,
                "name": "python.exe",
                "cmdline": ["python", "scripts/web_workbench.py", "--port", "8013", "--no-browser"],
                "cwd": str(repo),
            },
            {
                "pid": 51518,
                "ppid": 1,
                "name": "node.exe",
                "cmdline": ["node", "node_modules/.bin/vite", "--host", "127.0.0.1"],
                "cwd": str(repo),
            },
        ],
    )

    payload = process_inventory.unmanaged_workbench_process_payload(project_root=repo)
    residual = process_inventory.residual_process_payload(project_root=repo)

    assert payload["count"] == 1
    assert payload["items"][0]["pid"] == 49780
    assert residual["count"] == 2


def test_residual_process_payload_ignores_descendants_of_active_backend(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _patch_process_inventory_processes(
        monkeypatch,
        [
            {
                "pid": 13492,
                "ppid": 1,
                "name": "cmd.exe",
                "cmdline": [
                    "cmd.exe",
                    "/d",
                    "/s",
                    "/c",
                    str(repo / ".venv" / "Scripts" / "python.exe"),
                    "scripts/web_workbench.py",
                    "--port",
                    "8000",
                    "--no-browser",
                ],
                "cwd": str(repo),
            },
            {
                "pid": 31408,
                "ppid": 13492,
                "name": "python.exe",
                "cmdline": [
                    str(repo / ".venv" / "Scripts" / "python.exe"),
                    "scripts/web_workbench.py",
                    "--port",
                    "8000",
                    "--no-browser",
                ],
                "cwd": str(repo),
            },
            {
                "pid": 41160,
                "ppid": 31408,
                "name": "python.exe",
                "cmdline": [
                    "python.exe",
                    "scripts/web_workbench.py",
                    "--port",
                    "8000",
                    "--no-browser",
                ],
                "cwd": str(repo),
            },
            {
                "pid": 49780,
                "ppid": 1,
                "name": "python.exe",
                "cmdline": ["python", "scripts/web_workbench.py", "--port", "8001", "--no-browser"],
                "cwd": str(repo),
            },
        ],
    )

    payload = process_inventory.residual_process_payload(project_root=repo, exclude_pids={13492, 31408})

    assert payload["count"] == 1
    assert payload["items"][0]["pid"] == 49780


def test_residual_process_payload_reports_unmanaged_frontend_dev_server(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _patch_process_inventory_processes(
        monkeypatch,
        [
            {
                "pid": 51517,
                "ppid": 1,
                "name": "python.exe",
                "cmdline": ["python", "-m", "http.server", "5173", "-d", "frontend"],
                "cwd": str(repo),
            },
            {
                "pid": 51518,
                "ppid": 1,
                "name": "node.exe",
                "cmdline": ["node", "node_modules/.bin/vite", "--host", "127.0.0.1"],
                "cwd": str(repo),
            },
        ],
    )

    payload = process_inventory.residual_process_payload(project_root=repo)

    assert payload["count"] == 2
    assert {item["kind"] for item in payload["items"]} == {"unmanaged_frontend_dev_server"}
    assert {item["pid"] for item in payload["items"]} == {51517, 51518}
    assert {item["port"] for item in payload["items"]} == {5173}


def test_residual_process_payload_reports_bun_frontend_dev_server(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    web = repo / "web"
    web.mkdir(parents=True)
    _patch_process_inventory_processes(
        monkeypatch,
        [
            {
                "pid": 51522,
                "ppid": 1,
                "name": "bun.exe",
                "cmdline": ["bun", "run", "bun:dev", "--host", "127.0.0.1"],
                "cwd": str(web),
            },
        ],
    )

    payload = process_inventory.residual_process_payload(project_root=repo)

    assert payload["count"] == 1
    assert payload["items"][0]["kind"] == "unmanaged_frontend_dev_server"
    assert payload["items"][0]["pid"] == 51522
    assert payload["items"][0]["port"] == 5173


def test_residual_process_payload_ignores_one_shot_frontend_build(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    web = repo / "web"
    web.mkdir(parents=True)
    _patch_process_inventory_processes(
        monkeypatch,
        [
            {
                "pid": 51520,
                "ppid": 1,
                "name": "cmd.exe",
                "cmdline": ["cmd.exe", "/d", "/s", "/c", "tsc", "-b", "&&", "vite", "build"],
                "cwd": str(web),
            },
            {
                "pid": 51521,
                "ppid": 51520,
                "name": "node.exe",
                "cmdline": ["node", "node_modules/.bin/vite", "build"],
                "cwd": str(web),
            },
            {
                "pid": 51523,
                "ppid": 1,
                "name": "bun.exe",
                "cmdline": ["bun", "run", "bun:build"],
                "cwd": str(web),
            },
        ],
    )

    payload = process_inventory.residual_process_payload(project_root=repo)

    assert payload == {"count": 0, "items": []}


def test_residual_process_payload_ignores_inline_diagnostics_mentioning_frontend_tools(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _patch_process_inventory_processes(
        monkeypatch,
        [
            {
                "pid": 51519,
                "ppid": 1,
                "name": "python.exe",
                "cmdline": [
                    "python",
                    "-c",
                    "print('diagnose http.server vite 5173 frontend')",
                ],
                "cwd": str(repo),
            },
        ],
    )

    payload = process_inventory.residual_process_payload(project_root=repo)

    assert payload == {"count": 0, "items": []}


def test_residual_process_payload_ignores_adjacent_repo_prefix_match(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    adjacent_repo = tmp_path / "repo-backup"
    adjacent_repo.mkdir()
    _patch_process_inventory_processes(
        monkeypatch,
        [
            {
                "pid": 49780,
                "ppid": 1,
                "name": "python.exe",
                "cmdline": [
                    "python",
                    str(adjacent_repo / "scripts" / "web_workbench.py"),
                    "--port",
                    "8001",
                    "--no-browser",
                ],
                "cwd": "",
            },
        ],
    )

    payload = process_inventory.residual_process_payload(project_root=repo)

    assert payload == {"count": 0, "items": []}


def test_residual_process_payload_uses_command_line_path_when_cwd_is_unavailable(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    script_path = repo / "scripts" / "web_workbench.py"
    script_path.parent.mkdir(parents=True)
    script_path.write_text("", encoding="utf-8")
    _patch_process_inventory_processes(
        monkeypatch,
        [
            {
                "pid": 49780,
                "ppid": 1,
                "name": "python.exe",
                "cmdline": ["python", str(script_path), "--port", "8001", "--no-browser"],
                "cwd": "",
            },
        ],
    )

    payload = process_inventory.residual_process_payload(project_root=repo)

    assert payload["count"] == 1
    assert payload["items"][0]["pid"] == 49780
    assert payload["items"][0]["port"] == 8001


def test_atomic_write_text_retries_permission_error(tmp_path, monkeypatch):
    target_path = tmp_path / "state.json"
    replace_calls = {"count": 0}
    sleep_calls = []
    real_replace = state_store.os.replace

    monkeypatch.setattr(state_store, "ensure_runtime_manager_dirs", lambda: None)

    def flaky_replace(src: str, dst: str):
        replace_calls["count"] += 1
        if replace_calls["count"] == 1:
            raise PermissionError("locked")
        return real_replace(src, dst)

    monkeypatch.setattr(state_store.os, "replace", flaky_replace)
    monkeypatch.setattr(state_store.time, "sleep", lambda seconds: sleep_calls.append(seconds))

    state_store._atomic_write_text(target_path, "hello")

    assert target_path.read_text(encoding="utf-8") == "hello"
    assert replace_calls["count"] == 2
    assert sleep_calls == [0.05]


def test_atomic_write_text_waits_out_longer_permission_error(tmp_path, monkeypatch):
    target_path = tmp_path / "state.json"
    replace_calls = {"count": 0}
    sleep_calls = []
    real_replace = state_store.os.replace

    monkeypatch.setattr(state_store, "ensure_runtime_manager_dirs", lambda: None)

    def flaky_replace(src: str, dst: str):
        replace_calls["count"] += 1
        if replace_calls["count"] <= 8:
            raise PermissionError("locked")
        return real_replace(src, dst)

    monkeypatch.setattr(state_store.os, "replace", flaky_replace)
    monkeypatch.setattr(state_store.time, "sleep", lambda seconds: sleep_calls.append(seconds))

    state_store._atomic_write_text(target_path, "hello")

    assert target_path.read_text(encoding="utf-8") == "hello"
    assert replace_calls["count"] == 9
    assert sleep_calls[:3] == [0.05, 0.1, 0.15000000000000002]
    assert sleep_calls[-1] == 0.25


def test_atomic_write_text_falls_back_to_in_place_write_after_replace_timeout(tmp_path, monkeypatch):
    target_path = tmp_path / "state.json"
    replace_calls = {"count": 0}
    monotonic_values = iter((0.0, state_store.WRITE_RETRY_TIMEOUT_SECONDS + 0.1))
    last_monotonic = 0.0

    def monotonic() -> float:
        nonlocal last_monotonic
        # Teardown can read the clock after the timeout path returns. Keep the
        # last sample instead of raising StopIteration out of a fixture generator.
        last_monotonic = next(monotonic_values, last_monotonic)
        return last_monotonic

    monkeypatch.setattr(state_store, "ensure_runtime_manager_dirs", lambda: None)
    monkeypatch.setattr(state_store.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(state_store.time, "monotonic", monotonic)

    def always_locked_replace(src: str, dst: str):
        replace_calls["count"] += 1
        raise PermissionError("locked")

    monkeypatch.setattr(state_store.os, "replace", always_locked_replace)

    state_store._atomic_write_text(target_path, "hello")

    assert target_path.read_text(encoding="utf-8") == "hello"
    assert replace_calls["count"] == 1


def test_load_state_retries_transient_json_decode_error(tmp_path, monkeypatch):
    state_path = tmp_path / "state.json"
    state_path.write_text('{"runtimeState": "running"}', encoding="utf-8")
    real_json_loads = state_store.json.loads
    load_calls = {"count": 0}
    sleep_calls = []

    monkeypatch.setattr(state_store, "STATE_PATH", state_path)
    monkeypatch.setattr(state_store.time, "sleep", lambda seconds: sleep_calls.append(seconds))

    def flaky_json_loads(raw: str):
        load_calls["count"] += 1
        if load_calls["count"] == 1:
            raise json.JSONDecodeError("transient", raw, 0)
        return real_json_loads(raw)

    monkeypatch.setattr(state_store.json, "loads", flaky_json_loads)

    payload = state_store.load_state()

    assert payload["runtimeState"] == "running"
    assert load_calls["count"] == 2
    assert sleep_calls == [0.05]


def test_evolution_store_atomic_write_retries_permission_error(tmp_path, monkeypatch):
    target_path = tmp_path / "snapshot.json"
    replace_calls = {"count": 0}
    sleep_calls = []
    real_replace = atomic_io.os.replace

    monkeypatch.setattr(evolution_store, "ensure_evolution_store_dirs", lambda: None)

    def flaky_replace(src: str, dst: str):
        replace_calls["count"] += 1
        if replace_calls["count"] <= 3:
            raise PermissionError("locked")
        return real_replace(src, dst)

    monkeypatch.setattr(atomic_io.os, "replace", flaky_replace)
    monkeypatch.setattr(atomic_io.time, "sleep", lambda seconds: sleep_calls.append(seconds))

    evolution_store._atomic_write_json(target_path, {"ok": True})

    assert json.loads(target_path.read_text(encoding="utf-8")) == {"ok": True}
    assert replace_calls["count"] == 4
    assert sleep_calls == [0.05, 0.1, 0.15000000000000002]


def test_evolution_store_is_isolated_from_real_runtime_during_pytest():
    real_runtime_root = constants.PROJECT_ROOT / ".runtime" / "runtime-manager"
    run_id = "pytest-runtime-store-isolation-sentinel"
    original_index = evolution_store.load_run_index("self")
    target_path = real_runtime_root / "evolution" / "self" / "runs" / f"{run_id}.json"
    assert not target_path.exists()

    try:
        evolution_store.persist_run_snapshot(
            "self",
            {
                "runId": run_id,
                "status": "queued",
                "startedAt": "2026-05-21T00:00:00Z",
                "updatedAt": "2026-05-21T00:00:00Z",
            },
            active_run_id=run_id,
        )

        assert not target_path.exists()
    finally:
        if target_path.exists():
            target_path.unlink()
        evolution_store.save_run_index(
            "self",
            active_run_id=str(original_index.get("activeRunId") or ""),
            latest_run_id=str(original_index.get("latestRunId") or ""),
        )


def test_evolution_store_delete_snapshot_clears_active_and_repoints_latest(tmp_path, monkeypatch):
    store = work_run_store.WorkRunStore(root=tmp_path / "evolution")
    monkeypatch.setattr(evolution_store, "_WORK_RUN_STORE", store)
    runs_dir = tmp_path / "evolution" / "supervised" / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)

    old = {
        "runId": "old-run",
        "status": "cancelled",
        "startedAt": "2026-05-18T11:00:00Z",
        "updatedAt": "2026-05-18T11:00:00Z",
    }
    active = {
        "runId": "active-run",
        "status": "queued",
        "startedAt": "2026-05-18T12:00:00Z",
        "updatedAt": "2026-05-18T12:00:00Z",
    }
    evolution_store.persist_run_snapshot("supervised", old, active_run_id="")
    evolution_store.persist_run_snapshot("supervised", active, active_run_id="active-run")

    result = evolution_store.delete_run_snapshot("supervised", "active-run")

    assert result["deleted"] is True
    assert result["clearedActive"] is True
    assert result["clearedLatest"] is True
    assert result["activeRunId"] == ""
    assert result["latestRunId"] == "old-run"
    assert evolution_store.load_run_snapshot("supervised", "active-run") is None
    assert evolution_store.load_latest_run_snapshot("supervised")["runId"] == "old-run"


def test_evolution_store_delete_corrupt_index_only_run_clears_index(tmp_path, monkeypatch):
    store = work_run_store.WorkRunStore(root=tmp_path / "evolution")
    monkeypatch.setattr(evolution_store, "_WORK_RUN_STORE", store)
    runs_dir = tmp_path / "evolution" / "supervised" / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)

    evolution_store.save_run_index("supervised", active_run_id="missing-run", latest_run_id="missing-run")

    result = evolution_store.delete_run_snapshot("supervised", "missing-run")

    assert result["deleted"] is False
    assert result["clearedActive"] is True
    assert result["clearedLatest"] is True
    assert result["activeRunId"] == ""
    assert result["latestRunId"] == ""


def test_clear_pid_keeps_newer_owner(tmp_path, monkeypatch):
    pid_path = tmp_path / "daemon.pid"
    monkeypatch.setattr(state_store, "PID_PATH", pid_path)

    state_store.save_pid(200)
    state_store.clear_pid(100)
    assert pid_path.read_text(encoding="utf-8") == "200"

    state_store.clear_pid(200)
    assert not pid_path.exists()


def test_daemon_exit_marks_matching_manager_not_running(monkeypatch):
    state = {
        "runtimeState": "running",
        "managerPid": 321,
        "daemonRunning": True,
    }
    saved_states = []

    monkeypatch.setattr(daemon, "load_state", lambda: dict(state))
    monkeypatch.setattr(daemon, "save_state", lambda next_state: saved_states.append(dict(next_state)))
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-05-24T15:00:00+00:00")

    daemon._mark_daemon_not_running_after_exit(manager_pid=321)

    assert saved_states[-1]["runtimeState"] == "idle"
    assert saved_states[-1]["managerPid"] == 0
    assert saved_states[-1]["daemonRunning"] is False
    assert saved_states[-1]["lastStoppedManagerPid"] == 321


def test_daemon_exit_keeps_newer_manager_owner(monkeypatch):
    state = {
        "runtimeState": "running",
        "managerPid": 654,
        "daemonRunning": True,
    }
    saved_states = []

    monkeypatch.setattr(daemon, "load_state", lambda: dict(state))
    monkeypatch.setattr(daemon, "save_state", lambda next_state: saved_states.append(dict(next_state)))

    daemon._mark_daemon_not_running_after_exit(manager_pid=321)

    assert saved_states == []


def test_backend_health_probe_treats_low_level_http_errors_as_unhealthy(monkeypatch):
    def raise_http_exception(*_args, **_kwargs):
        raise http.client.HTTPException("connection closed")

    monkeypatch.setattr(workbench_controller, "_open_backend_health_url", raise_http_exception)

    assert workbench_controller._is_backend_healthy("http://127.0.0.1:8766") is False


def test_maybe_auto_close_on_browser_missing_schedules_and_submits_after_grace(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    timestamps = iter(
        [
            "2026-08-10T10:00:00+00:00",
            "2026-08-10T10:00:02+00:00",
            "2026-08-10T10:00:11+00:00",
        ]
    )
    submitted = []
    events = []
    monkeypatch.delenv("VIBELUTION_ELECTRON_MAIN_ORCHESTRATES_WINDOWS", raising=False)
    monkeypatch.setattr(daemon, "now_iso", lambda: next(timestamps))
    monkeypatch.setattr(
        daemon,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": submitted.append((command_type, args, requested_by))
        or {"commandId": "cmd-auto-close"},
    )
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload=None: events.append(event_type))

    state = {
        "command": {},
        "workbench": {
            "desiredState": "open",
            "observedState": "partial",
            "phase": "steady",
            "lifecycleConsistency": "browser_missing",
        },
    }

    first = runtime_daemon._maybe_auto_close_on_browser_missing(state)
    assert first["browserMissingSince"] == "2026-08-10T10:00:00+00:00"
    assert submitted == []

    second = runtime_daemon._maybe_auto_close_on_browser_missing(first)
    assert "browserMissingSince" in second
    assert submitted == []

    third = runtime_daemon._maybe_auto_close_on_browser_missing(second)
    assert "browserMissingSince" not in third
    assert submitted == [
        (
            "close_workbench",
            {
                "reason": "browser_missing_auto_close",
                "source": "runtime_manager_daemon",
                "stopManager": False,
            },
            "runtime_manager_daemon",
        )
    ]
    assert "workbench.auto_close.browser_missing_scheduled" in events
    assert "workbench.auto_close.browser_missing_submitted" in events


def test_maybe_auto_close_on_browser_missing_clears_when_window_returns(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    monkeypatch.delenv("VIBELUTION_ELECTRON_MAIN_ORCHESTRATES_WINDOWS", raising=False)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-08-10T10:00:00+00:00")
    monkeypatch.setattr(daemon, "submit_command", lambda *a, **k: {"commandId": "cmd"})
    monkeypatch.setattr(daemon, "_append_event", lambda *a, **k: None)

    state = {
        "command": {},
        "workbench": {
            "desiredState": "open",
            "observedState": "partial",
            "phase": "steady",
            "lifecycleConsistency": "browser_missing",
        },
    }
    scheduled = runtime_daemon._maybe_auto_close_on_browser_missing(state)
    assert "browserMissingSince" in scheduled

    restored = dict(scheduled)
    restored["workbench"] = {
        "desiredState": "open",
        "observedState": "open",
        "phase": "steady",
        "lifecycleConsistency": "consistent",
    }
    cleared = runtime_daemon._maybe_auto_close_on_browser_missing(restored)
    assert "browserMissingSince" not in cleared


def test_maybe_auto_close_on_browser_missing_skips_when_command_active(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    monkeypatch.delenv("VIBELUTION_ELECTRON_MAIN_ORCHESTRATES_WINDOWS", raising=False)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-08-10T10:00:00+00:00")
    submitted = []
    monkeypatch.setattr(
        daemon,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": submitted.append(command_type) or {"commandId": "cmd"},
    )
    monkeypatch.setattr(daemon, "_append_event", lambda *a, **k: None)

    state = {
        "command": {"activeCommandId": "cmd-running"},
        "workbench": {
            "desiredState": "open",
            "observedState": "partial",
            "phase": "steady",
            "lifecycleConsistency": "browser_missing",
        },
    }
    result = runtime_daemon._maybe_auto_close_on_browser_missing(state)
    assert "browserMissingSince" not in result
    assert submitted == []


def test_maybe_auto_close_on_browser_missing_skips_when_electron_owns_window(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    timestamps = iter(
        [
            "2026-08-10T10:00:00+00:00",
            "2026-08-10T10:00:11+00:00",
        ]
    )
    submitted = []
    events = []
    monkeypatch.delenv("VIBELUTION_ELECTRON_MAIN_ORCHESTRATES_WINDOWS", raising=False)
    monkeypatch.setattr(daemon, "now_iso", lambda: next(timestamps))
    monkeypatch.setattr(
        daemon,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": submitted.append(command_type) or {"commandId": "cmd"},
    )
    monkeypatch.setattr(daemon, "_append_event", lambda event_type, payload=None: events.append(event_type))

    state = {
        "command": {},
        "workbench": {
            "desiredState": "open",
            "observedState": "partial",
            "phase": "steady",
            "lifecycleConsistency": "browser_missing",
            "windowProvider": "electron",
        },
    }
    first = runtime_daemon._maybe_auto_close_on_browser_missing(state)
    assert "browserMissingSince" not in first
    later = runtime_daemon._maybe_auto_close_on_browser_missing(first)
    assert "browserMissingSince" not in later
    assert submitted == []
    assert events == ["workbench.auto_close.browser_missing_skipped"]


def test_maybe_auto_close_on_browser_missing_electron_skip_logged_once_per_episode(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    events = []
    monkeypatch.delenv("VIBELUTION_ELECTRON_MAIN_ORCHESTRATES_WINDOWS", raising=False)
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-08-10T10:00:00+00:00")
    monkeypatch.setattr(daemon, "submit_command", lambda *a, **k: {"commandId": "cmd"})
    monkeypatch.setattr(
        daemon,
        "_append_event",
        lambda event_type, payload=None: events.append((event_type, payload)),
    )

    state = {
        "command": {},
        "workbench": {
            "desiredState": "open",
            "observedState": "partial",
            "phase": "steady",
            "lifecycleConsistency": "browser_missing",
            "windowProvider": "electron",
        },
    }

    def skip_event_count():
        return len([e for e in events if e[0] == "workbench.auto_close.browser_missing_skipped"])

    runtime_daemon._maybe_auto_close_on_browser_missing(state)
    assert skip_event_count() == 1
    runtime_daemon._maybe_auto_close_on_browser_missing(state)
    assert skip_event_count() == 1
    skip_payload = next(e[1] for e in events if e[0] == "workbench.auto_close.browser_missing_skipped")
    assert skip_payload["reason"] == "electron_window_owner"
    assert skip_payload["windowProvider"] == "electron"

    state["workbench"]["observedState"] = "open"
    state["workbench"]["lifecycleConsistency"] = "consistent"
    runtime_daemon._maybe_auto_close_on_browser_missing(state)
    assert "browserMissingSkipNotified" not in state

    state["workbench"]["observedState"] = "partial"
    state["workbench"]["lifecycleConsistency"] = "browser_missing"
    runtime_daemon._maybe_auto_close_on_browser_missing(state)
    assert skip_event_count() == 2


def test_reconcile_observation_emits_observed_state_transition_event_once(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    events = []
    monkeypatch.setattr(
        daemon,
        "_append_event",
        lambda event_type, payload=None: events.append((event_type, payload)),
    )
    monkeypatch.setattr(daemon, "build_evolution_summary", lambda: {"self": {}, "supervised": {}})
    monkeypatch.setattr(daemon, "_process_source_signature", lambda: "sig-current")

    observation = {
        "observedState": "partial",
        "lifecycleConsistency": "browser_missing",
        "sessionRole": "workbench",
        "backendPid": 39428,
        "backendAlive": True,
        "backendHealthy": True,
        "backendObserved": True,
        "backendPort": 8002,
        "backendPortListening": True,
        "backendPortOwnerPid": 39428,
        "backendPortOwnerTrusted": True,
        "backendPortConflict": False,
        "browserWindowAlive": False,
        "browserManaged": True,
        "sessionId": "managed-session",
        "url": "http://127.0.0.1:8002",
        "windowProvider": "electron",
    }
    state = {
        "runtimeState": "running",
        "daemonRunning": True,
        "command": {},
        "workbench": {
            "desiredState": "open",
            "observedState": "open",
            "phase": "steady",
            "lifecycleConsistency": "consistent",
        },
    }

    first = runtime_daemon._reconcile_observation(
        state,
        observation=observation,
        residual_processes={"count": 0, "items": []},
    )
    transitions = [e for e in events if e[0] == "workbench.observed_state_changed"]
    assert len(transitions) == 1
    payload = transitions[0][1]
    assert payload["previousObservedState"] == "open"
    assert payload["observedState"] == "partial"
    assert payload["previousLifecycleConsistency"] == "consistent"
    assert payload["lifecycleConsistency"] == "browser_missing"
    assert payload["desiredState"] == "open"
    assert payload["backendPid"] == 39428
    assert payload["backendHealthy"] is True
    assert payload["browserWindowAlive"] is False
    assert payload["windowProvider"] == "electron"

    runtime_daemon._reconcile_observation(
        first,
        observation=observation,
        residual_processes={"count": 0, "items": []},
    )
    assert len([e for e in events if e[0] == "workbench.observed_state_changed"]) == 1


def test_maybe_auto_close_on_browser_missing_skips_when_electron_orchestrates(monkeypatch):
    runtime_daemon = daemon.RuntimeManagerDaemon()
    submitted = []
    monkeypatch.setenv("VIBELUTION_ELECTRON_MAIN_ORCHESTRATES_WINDOWS", "1")
    monkeypatch.setattr(daemon, "now_iso", lambda: "2026-08-10T10:00:00+00:00")
    monkeypatch.setattr(
        daemon,
        "submit_command",
        lambda command_type, args=None, requested_by="unknown": submitted.append(command_type) or {"commandId": "cmd"},
    )
    monkeypatch.setattr(daemon, "_append_event", lambda *a, **k: None)

    state = {
        "command": {},
        "workbench": {
            "desiredState": "open",
            "observedState": "partial",
            "phase": "steady",
            "lifecycleConsistency": "browser_missing",
        },
    }
    result = runtime_daemon._maybe_auto_close_on_browser_missing(state)
    assert "browserMissingSince" not in result
    assert submitted == []


def _isolate_cancel_queue_dirs(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime-manager"
    for name in ("inbox", "processing", "results", "interrupts"):
        (runtime_dir / name).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(command_queue, "INBOX_DIR", runtime_dir / "inbox")
    monkeypatch.setattr(command_queue, "PROCESSING_DIR", runtime_dir / "processing")
    monkeypatch.setattr(command_queue, "RESULTS_DIR", runtime_dir / "results")
    monkeypatch.setattr(command_queue, "INTERRUPTS_DIR", runtime_dir / "interrupts")
    events_path = runtime_dir / "events.jsonl"
    monkeypatch.setattr(command_queue, "EVENTS_PATH", events_path)
    monkeypatch.setattr(
        command_queue,
        "record_runtime_manager_scene_event",
        lambda *_args, **_kwargs: True,
    )
    return runtime_dir


def test_cancel_reports_completed_command_instead_of_not_found(tmp_path, monkeypatch):
    _isolate_cancel_queue_dirs(tmp_path, monkeypatch)
    (command_queue.RESULTS_DIR / "cmd-done.json").write_text(
        json.dumps(
            {
                "commandId": "cmd-done",
                "accepted": True,
                "completed": True,
                "ok": False,
                "errorType": "ElectronControlPlaneHandoffFailed",
            }
        ),
        encoding="utf-8",
    )

    response = command_queue.cancel_lifecycle_command(
        command_id="cmd-done",
        operation="restart",
        requested_by="web_ui",
    )

    assert response["cancelled"] is False
    assert response["status"] == "already_completed"
    assert "nothing left to cancel" in response["message"]


def test_cancel_active_restart_requests_safe_point_interrupt(tmp_path, monkeypatch):
    runtime_dir = _isolate_cancel_queue_dirs(tmp_path, monkeypatch)
    (command_queue.PROCESSING_DIR / "cmd-live.json").write_text(
        json.dumps({"commandId": "cmd-live", "type": "restart_workbench", "requestedBy": "web_ui", "args": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(command_queue, "load_state", lambda: {"stateVersion": 9})

    response = command_queue.cancel_lifecycle_command(
        command_id="cmd-live",
        operation="restart",
        requested_by="web_ui",
    )

    assert response["cancelled"] is False
    assert response["status"] == "interrupt_requested"
    interrupt = json.loads((runtime_dir / "interrupts" / "cmd-live.json").read_text(encoding="utf-8"))
    assert interrupt["interruptedCommandId"] == "cmd-live"
    assert interrupt["cancelRequested"] is True
    # The safe-point check the running handler consults must now fire.
    assert command_queue.lifecycle_interrupt_requested("cmd-live") == interrupt


def test_cancel_active_close_stays_refused(tmp_path, monkeypatch):
    _isolate_cancel_queue_dirs(tmp_path, monkeypatch)
    (command_queue.PROCESSING_DIR / "cmd-close.json").write_text(
        json.dumps({"commandId": "cmd-close", "type": "close_workbench", "requestedBy": "web_ui", "args": {}}),
        encoding="utf-8",
    )

    response = command_queue.cancel_lifecycle_command(
        command_id="cmd-close",
        operation="stop",
        requested_by="web_ui",
    )

    assert response["status"] == "already_active"
    assert not (tmp_path / "runtime-manager" / "interrupts" / "cmd-close.json").exists()


def test_forward_lifecycle_command_rejects_unmapped_type():
    result = workbench_controller.forward_lifecycle_command_to_electron("open_workbench")
    assert result["ok"] is False
    assert result["forwardable"] is False


def test_forward_lifecycle_command_runs_hidden_second_instance(monkeypatch):
    popen_calls: list[dict] = []

    class FakeProcess:
        def __init__(self) -> None:
            self.pid = 4321

        def wait(self, timeout=None):
            return 0

    def fake_popen(args, **kwargs):
        popen_calls.append({"args": [str(item) for item in args], **kwargs})
        return FakeProcess()

    import core.launcher.desktop_shell as desktop_shell

    monkeypatch.setattr(
        desktop_shell,
        "resolve_desktop_shell_launch",
        lambda project_root, *, then_lifecycle="": {
            "schemaVersion": 1,
            "kind": "unpackaged",
            "args": ["C:/fake/electron.exe", "--workspace", str(project_root), then_lifecycle],
            "cwd": str(project_root),
        },
    )
    monkeypatch.setattr(workbench_controller.subprocess, "Popen", fake_popen)

    result = workbench_controller.forward_lifecycle_command_to_electron("restart_workbench")

    assert result["ok"] is True
    assert result["desktopLifecycle"] == "restart"
    assert result["exitCode"] == 0
    call = popen_calls[-1]
    assert call["args"][-1] == "restart"
    creation_flags_value = call["creationflags"]
    hidden = call["startupinfo"]
    assert os.name != "nt" or (creation_flags_value and hidden is not None)
    assert call["stdin"] == subprocess.DEVNULL
    assert call["stdout"] == subprocess.DEVNULL
    assert call["stderr"] == subprocess.DEVNULL
    assert call["shell"] is False


def test_forward_lifecycle_command_times_out_as_assumed_delivery(monkeypatch):
    class SlowProcess:
        def __init__(self) -> None:
            self.pid = 99

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(cmd="electron", timeout=timeout)

    import core.launcher.desktop_shell as desktop_shell

    monkeypatch.setattr(
        desktop_shell,
        "resolve_desktop_shell_launch",
        lambda project_root, *, then_lifecycle="": {"args": ["C:/fake/electron.exe", "--project", str(project_root)], "cwd": ""},
    )
    monkeypatch.setattr(workbench_controller.subprocess, "Popen", lambda args, **kwargs: SlowProcess())

    result = workbench_controller.forward_lifecycle_command_to_electron(
        "close_workbench",
        timeout_seconds=2,
    )

    assert result["ok"] is True
    assert result.get("assumedDelivered") is True


def test_forward_lifecycle_command_surfaces_nonzero_exit(monkeypatch):
    class FailedProcess:
        pid = 5

        def wait(self, timeout=None):
            return 3

    import core.launcher.desktop_shell as desktop_shell

    monkeypatch.setattr(
        desktop_shell,
        "resolve_desktop_shell_launch",
        lambda project_root, *, then_lifecycle="": {"args": ["C:/fake/electron.exe"], "cwd": str(project_root)},
    )
    monkeypatch.setattr(workbench_controller.subprocess, "Popen", lambda args, **kwargs: FailedProcess())

    result = workbench_controller.forward_lifecycle_command_to_electron("toggle_workbench")

    assert result["ok"] is False
    assert result["exitCode"] == 3
    assert "rejected" in result["reason"]


def test_forward_close_workbench_without_stop_manager_maps_to_window_intent(monkeypatch):
    """close_workbench without stopManager forwards a window-level close intent.

    Mapping it to the app-shell "stop" made every queued web window-close
    abort in-flight restarts; the window-level intent plus provenance argv is
    the python-side contract the Electron owner routes to its close
    transaction. The forward itself stays a hidden, console-free spawn.
    """

    popen_calls: list[dict] = []

    class FakeProcess:
        pid = 77

        def wait(self, timeout=None):
            return 0

    def fake_popen(args, **kwargs):
        popen_calls.append({"args": [str(item) for item in args], **kwargs})
        return FakeProcess()

    import core.launcher.desktop_shell as desktop_shell

    monkeypatch.setattr(
        desktop_shell,
        "resolve_desktop_shell_launch",
        lambda project_root, *, then_lifecycle="": {
            "args": ["C:/fake/electron.exe", "--workspace", str(project_root), then_lifecycle],
            "cwd": str(project_root),
        },
    )
    monkeypatch.setattr(workbench_controller.subprocess, "Popen", fake_popen)

    result = workbench_controller.forward_lifecycle_command_to_electron(
        "close_workbench",
        args={"reason": "web_close_button", "source": "web_ui", "stopManager": False},
    )

    assert result["ok"] is True
    assert result["desktopLifecycle"] == "close-window"
    call = popen_calls[-1]
    assert call["args"][-5:] == [
        "close-window",
        "--lifecycle-source",
        "web_ui",
        "--lifecycle-reason",
        "web_close_button",
    ]
    assert call["env"]["VIBELUTION_LIFECYCLE_SOURCE"] == "web_ui"
    assert call["env"]["VIBELUTION_LIFECYCLE_REASON"] == "web_close_button"
    assert "VIBELUTION_LIFECYCLE_STOP_MANAGER" not in call["env"]
    creation_flags_value = call["creationflags"]
    hidden = call["startupinfo"]
    assert os.name != "nt" or (creation_flags_value and hidden is not None)
    assert call["stdin"] == subprocess.DEVNULL
    assert call["stdout"] == subprocess.DEVNULL
    assert call["stderr"] == subprocess.DEVNULL
    assert call["shell"] is False


def test_forward_close_workbench_with_stop_manager_maps_to_stop(monkeypatch):
    popen_calls: list[dict] = []

    class FakeProcess:
        pid = 78

        def wait(self, timeout=None):
            return 0

    def fake_popen(args, **kwargs):
        popen_calls.append({"args": [str(item) for item in args], **kwargs})
        return FakeProcess()

    import core.launcher.desktop_shell as desktop_shell

    monkeypatch.setattr(
        desktop_shell,
        "resolve_desktop_shell_launch",
        lambda project_root, *, then_lifecycle="": {
            "args": ["C:/fake/electron.exe", "--workspace", str(project_root), then_lifecycle],
            "cwd": str(project_root),
        },
    )
    monkeypatch.setattr(workbench_controller.subprocess, "Popen", fake_popen)

    result = workbench_controller.forward_lifecycle_command_to_electron(
        "close_workbench",
        args={"reason": "operator_stop", "source": "operator", "stopManager": True},
    )

    assert result["ok"] is True
    assert result["desktopLifecycle"] == "stop"
    call = popen_calls[-1]
    assert call["args"][-7:] == [
        "stop",
        "--lifecycle-source",
        "operator",
        "--lifecycle-reason",
        "operator_stop",
        "--lifecycle-stop-manager",
        "1",
    ]
    assert call["env"]["VIBELUTION_LIFECYCLE_STOP_MANAGER"] == "1"
