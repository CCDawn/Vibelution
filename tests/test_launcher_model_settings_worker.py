"""Exercise the model settings protocol in a real, isolated subprocess."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from threading import Thread
import time
import tomllib

import pytest

from scripts.windowless_subprocess import no_window_subprocess_kwargs


_ROOT = Path(__file__).resolve().parents[1]
_WORKER = _ROOT / "scripts" / "launcher_model_settings_worker.py"
_FIXTURE = _ROOT / "tests" / "fixtures" / "config" / "llm_schema_v2_provider.toml"
_SECRET = "test-private-worker-value"
_ENV = "VIBELUTION_LLM_PROVIDER_WORKER_TEST_API_KEY"
_BOOTSTRAP = """
from contextlib import nullcontext
import os
from pathlib import Path
import runpy
import sys
import threading
import time
import traceback

if os.name == "nt":
    import ctypes
    import winreg
    winreg.CreateKey = lambda *_args: nullcontext(None)
    winreg.SetValueEx = lambda *_args: None
    ctypes.windll.user32.SendMessageTimeoutW = lambda *_args: None

marker = Path(os.environ["MODEL_SETTINGS_TEST_AUDIT"])
hang = os.environ["MODEL_SETTINGS_TEST_HANG"] == "1"
audit_lock = threading.Lock()

def audit(event, args):
    # urllib3 tries one ephemeral loopback bind to detect IPv6 support. It
    # neither connects nor listens on that socket.
    if event == "socket.bind" and args[1] == ("::1", 0):
        return
    network = event in {"socket.getaddrinfo", "socket.connect", "socket.bind", "socket.sendto"}
    if network or event in {"subprocess.Popen", "os.system", "os.startfile"}:
        with audit_lock, marker.open("a", encoding="utf-8") as out:
            out.write(event + "\\n")
            if not hang:
                out.write("".join(traceback.format_stack(limit=22)))
        if network and hang:
            threading.Event().wait(60)
        raise PermissionError("test denies external network and process starts")

sys.addaudithook(audit)
worker, *args = sys.argv[1:]
hold_stage = os.environ.get("MODEL_SETTINGS_TEST_HOLD_STAGE")
if hold_stage:
    workspace = args[args.index("--workspace") + 1]
    os.environ["VIBELUTION_CONFIG_PATH"] = args[args.index("--config") + 1]
    sys.path.insert(0, workspace)
    from core.web.services import config_service

    def hold_apply():
        (marker.parent / "apply-paused").touch()
        permit = marker.parent / "apply-permit"
        deadline = time.monotonic() + 12
        while not permit.exists():
            if time.monotonic() >= deadline:
                raise RuntimeError("test apply did not receive its permit")
            time.sleep(0.02)

    def write_credential(env, value):
        if hold_stage == "credential":
            hold_apply()
        os.environ[env] = value
        (marker.parent / "credential-written").touch()

    config_service._set_user_env_var = write_credential
    if hold_stage == "before-save":
        save = config_service._save_public_config_and_invalidate

        def pause_before_save(config):
            hold_apply()
            save(config)

        config_service._save_public_config_and_invalidate = pause_before_save
    elif hold_stage in {"oversize-reply", "handler-failure"}:
        apply = config_service.apply_config_workspace

        def apply_then_fail(*args, **kwargs):
            saved = apply(*args, **kwargs)
            if hold_stage == "handler-failure":
                raise RuntimeError("test-private-worker-value")
            saved["message"] = "x" * (8 * 1024 * 1024)
            return saved

        config_service.apply_config_workspace = apply_then_fail

sys.argv = [worker, *args]
runpy.run_path(worker, run_name="__main__")
"""


class _Worker:
    def __init__(self, process: subprocess.Popen[bytes], *, close_output_after=None):
        self.process = process
        self.close_output_after = close_output_after
        self.replies: Queue[bytes] = Queue()
        self.reader = Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        for index, line in enumerate(self.process.stdout, start=1):
            self.replies.put(line)
            if index == self.close_output_after:
                self.process.stdout.close()
                return

    def write(self, frame: bytes):
        self.process.stdin.write(frame)
        self.process.stdin.flush()

    def send(self, request_id: str, action: str, *, body=None, **identities):
        payload = {"action": action, **identities}
        if body is not None:
            payload["body"] = body
        self.write(json.dumps({"id": request_id, "payload": payload}).encode("utf-8") + b"\n")

    def receive(self) -> dict:
        raw = self.replies.get(timeout=12)
        assert _SECRET.encode() not in raw
        return json.loads(raw)

    def call(self, request_id: str, action: str, *, body=None, **identities) -> dict:
        self.send(request_id, action, body=body, **identities)
        reply = self.receive()
        assert reply["id"] == request_id
        return reply


@contextmanager
def _start_worker(
    tmp_path: Path, config_path: Path, *, hang: bool = False, hold_stage: str = "", close_output_after=None,
):
    marker = tmp_path / "worker-audit.log"
    env = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith("GIT_") and not key.upper().endswith("_PROXY")
    }
    env.update(
        PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1",
        VIBELUTION_CONFIG_HOME=str(tmp_path),
        VIBELUTION_ENABLE_USER_ENV_FALLBACK="false",
        VIBELUTION_DATA_HOME=str(tmp_path / "data"),
        USERPROFILE=str(tmp_path),
        HOME=str(tmp_path),
        APPDATA=str(tmp_path / "AppData" / "Roaming"),
        LOCALAPPDATA=str(tmp_path / "AppData" / "Local"),
        MODEL_SETTINGS_TEST_AUDIT=str(marker),
        MODEL_SETTINGS_TEST_HANG="1" if hang else "0",
        MODEL_SETTINGS_TEST_HOLD_STAGE=hold_stage,
    )
    env.pop(_ENV, None)
    process = subprocess.Popen(
        [sys.executable, "-c", _BOOTSTRAP, str(_WORKER), "--workspace", str(_ROOT), "--config", str(config_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=tmp_path,
        env=env,
        **no_window_subprocess_kwargs(),
    )
    worker = _Worker(process, close_output_after=close_output_after)
    try:
        yield worker, marker
    finally:
        if hold_stage:
            (tmp_path / "apply-permit").touch()
        if process.poll() is None:
            process.stdin.close()
            try:
                assert process.wait(timeout=5) == 0
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
        worker.reader.join(timeout=2)
        assert process.stderr.read() == b""
        process.stdin.close()
        process.stdout.close()
        process.stderr.close()


@pytest.fixture
def config_path(tmp_path):
    path = tmp_path / "operator.toml"
    path.write_text(
        _FIXTURE.read_text(encoding="utf-8") + '\n[ui]\nlanguage = "zh"\n',
        encoding="utf-8",
    )
    return path


def _draft(workspace: dict, base: dict) -> dict:
    return {
        "publicConfig": workspace["publicConfig"],
        "baseConfig": base["publicConfig"],
        "draftMeta": workspace["draftMeta"],
        "baseHash": base["baseHash"],
    }


def _add_credential_draft(worker: _Worker, workspace: dict) -> dict:
    provider = {
        **workspace["publicConfig"]["llm"]["providers"]["pixel_relay"],
        "base_url": "https://worker-relay.example/v1",
        "label": "Worker Test Relay",
        "credential_ref": f"env:{_ENV}",
        "models": {},
    }
    reply = worker.call(
        "draft", "addProvider",
        body={**_draft(workspace, workspace), "providerId": "worker_test", "provider": provider, "credentialValue": _SECRET},
    )
    assert reply["ok"], reply
    draft = _draft(reply["payload"], workspace)
    assert draft["draftMeta"]["pending_api_keys"][_ENV]
    return draft


def test_worker_reuses_the_pending_credential_through_apply_without_starting_platform(config_path, tmp_path):
    before = config_path.read_bytes()
    with _start_worker(tmp_path, config_path) as (worker, marker):
        reply = worker.call("load", "workspace")
        assert reply["ok"], reply
        workspace = reply["payload"]
        draft = _add_credential_draft(worker, workspace)
        assert config_path.read_bytes() == before
        saved = worker.call("save", "apply", body=draft)
        assert saved["ok"], saved
        assert saved["payload"]["envWriteFailureCount"] == 0
        assert saved["payload"]["draftMeta"]["pending_api_keys"] == {}
        text = config_path.read_text(encoding="utf-8")
        assert _SECRET not in text
        assert tomllib.loads(text)["llm"]["providers"]["worker_test"]["label"] == "Worker Test Relay"
    assert not marker.exists(), marker.read_text(encoding="utf-8") if marker.exists() else ""


def test_worker_rejects_invalid_and_oversize_frames_and_keeps_protocol_usable(config_path, tmp_path):
    with _start_worker(tmp_path, config_path) as (worker, marker):
        malformed = b'{"invalid":' + _SECRET.encode() + b"\n"
        oversized = b" " * (2 * 1024 * 1024) + _SECRET.encode() + b"\n"
        for frame, status in ((malformed, 422), (oversized, 413)):
            worker.write(frame)
            reply = worker.receive()
            assert reply["id"] is None
            assert reply["error"]["code"] == f"LAUNCHER_IPC_HTTP_{status}"
        reply = worker.call("invalid", "workspace", body={"credentialValue": _SECRET})
        assert reply["error"]["code"] == "LAUNCHER_IPC_HTTP_422"
        assert worker.call("following", "workspace")["ok"]
    assert not marker.exists()


def test_worker_preserves_safe_structured_error_detail_as_an_ipc_string(config_path, tmp_path):
    with _start_worker(tmp_path, config_path) as (worker, marker):
        workspace = worker.call("load", "workspace")["payload"]
        response = worker.call(
            "discover", "discoverProvider", providerId="pixel_relay",
            body={**_draft(workspace, workspace), "providerId": "pixel_relay"},
        )
        assert response["error"]["code"] == "LAUNCHER_IPC_HTTP_422"
        detail = json.loads(response["error"]["message"])
        assert detail["code"] == "provider_discovery_failed"
        assert detail["providerId"] == "pixel_relay"
        assert marker.read_text(encoding="utf-8").startswith("socket.getaddrinfo\n")


def test_worker_pending_credential_does_not_survive_a_process_crash(config_path, tmp_path):
    original = config_path.read_bytes()
    with _start_worker(tmp_path, config_path) as (worker, marker):
        load = worker.call("load", "workspace")
        assert load["ok"], load
        draft = _add_credential_draft(worker, load["payload"])
        worker.process.kill()
        assert worker.process.wait(timeout=5) != 0
    with _start_worker(tmp_path, config_path) as (worker, _):
        rejected = worker.call("save", "apply", body=draft)
        assert rejected["error"]["code"] == "LAUNCHER_IPC_HTTP_422"
    assert config_path.read_bytes() == original
    assert not marker.exists()


def test_worker_bounds_in_flight_probes_and_exits_on_eof(config_path, tmp_path):
    with _start_worker(tmp_path, config_path, hang=True) as (worker, marker):
        for index in range(9):
            worker.send(f"probe-{index}", "testDecisionModel", body={"baseUrl": "http://127.0.0.1:1", "modelId": "probe"})
        rejected = [worker.receive() for _ in range(5)]
        assert {reply["id"] for reply in rejected} == {f"probe-{index}" for index in range(4, 9)}
        assert all(reply["error"]["code"] == "LAUNCHER_IPC_HTTP_429" for reply in rejected)
        assert worker.call("read-during-probes", "workspace")["ok"]

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if marker.exists() and len(marker.read_text(encoding="utf-8").splitlines()) == 4:
                break
            time.sleep(0.04)
        assert len(marker.read_text(encoding="utf-8").splitlines()) == 4
        worker.process.stdin.close()
        assert worker.process.wait(timeout=3) == 0


def _wait_for_path(path: Path) -> None:
    deadline = time.monotonic() + 8
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert path.exists()


@pytest.mark.parametrize("blocked_probes", [0, 4])
def test_worker_finishes_accepted_apply_on_eof(config_path, tmp_path, blocked_probes):
    with _start_worker(tmp_path, config_path, hang=bool(blocked_probes), hold_stage="credential") as (worker, marker):
        workspace = worker.call("load", "workspace")["payload"]
        draft = _add_credential_draft(worker, workspace)
        for index in range(blocked_probes):
            worker.send(f"probe-{index}", "testDecisionModel", body={"baseUrl": "http://127.0.0.1:1", "modelId": "probe"})
        if blocked_probes:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                if marker.exists() and len(marker.read_text(encoding="utf-8").splitlines()) == blocked_probes:
                    break
                time.sleep(0.02)
            assert len(marker.read_text(encoding="utf-8").splitlines()) == blocked_probes
        worker.send("save", "apply", body=draft)
        _wait_for_path(tmp_path / "apply-paused")
        assert "worker_test" in tomllib.loads(config_path.read_text(encoding="utf-8"))["llm"]["providers"]
        assert not (tmp_path / "credential-written").exists()

        worker.process.stdin.close()
        with pytest.raises(subprocess.TimeoutExpired):
            worker.process.wait(timeout=0.1)
        (tmp_path / "apply-permit").touch()
        saved = worker.receive()
        assert saved["id"] == "save" and saved["ok"], saved
        assert saved["payload"]["draftMeta"]["pending_api_keys"] == {}
        assert saved["payload"]["envWriteFailureCount"] == 0
        assert worker.process.wait(timeout=3) == 0
    assert (tmp_path / "credential-written").exists()
    assert not list(tmp_path.rglob("config-edit.lock"))


def test_worker_finishes_accepted_apply_when_reply_pipe_breaks(config_path, tmp_path):
    with _start_worker(tmp_path, config_path, hold_stage="credential", close_output_after=2) as (worker, _):
        workspace = worker.call("load", "workspace")["payload"]
        draft = _add_credential_draft(worker, workspace)
        worker.reader.join(timeout=2)
        assert worker.process.stdout.closed
        worker.send("save", "apply", body=draft)
        _wait_for_path(tmp_path / "apply-paused")
        worker.send("broken-reply", "testDecisionModel", body={})
        with pytest.raises(subprocess.TimeoutExpired):
            worker.process.wait(timeout=0.1)
        (tmp_path / "apply-permit").touch()
        assert worker.process.wait(timeout=3) == 0
    assert (tmp_path / "credential-written").exists()
    assert "worker_test" in tomllib.loads(config_path.read_text(encoding="utf-8"))["llm"]["providers"]
    assert not list(tmp_path.rglob("config-edit.lock"))


def test_worker_draft_credential_replacement_cannot_invalidate_in_flight_apply(config_path, tmp_path):
    with _start_worker(tmp_path, config_path, hold_stage="before-save") as (worker, marker):
        workspace = worker.call("load", "workspace")["payload"]
        draft = _add_credential_draft(worker, workspace)
        worker.send("save", "apply", body=draft)
        _wait_for_path(tmp_path / "apply-paused")
        worker.send(
            "replace", "updateProvider", providerId="worker_test",
            body={
                **draft,
                "providerId": "worker_test",
                "provider": draft["publicConfig"]["llm"]["providers"]["worker_test"],
                "credentialValue": "replacement-worker-test-key",
            },
        )
        worker.send("barrier", "testDecisionModel", body={})
        assert worker.receive()["id"] == "barrier"
        with pytest.raises(Empty):
            worker.replies.get(timeout=0.1)
        (tmp_path / "apply-permit").touch()
        saved, rejected = worker.receive(), worker.receive()
        assert saved["id"] == "save" and saved["ok"], saved
        assert saved["payload"]["draftMeta"]["pending_api_keys"] == {}
        assert saved["payload"]["envWriteFailureCount"] == 0
        assert rejected["id"] == "replace"
        assert rejected["error"]["code"] == "LAUNCHER_IPC_HTTP_422"
    assert (tmp_path / "credential-written").exists()
    assert not marker.exists()


@pytest.mark.parametrize("failure", ["oversize-reply", "handler-failure"])
def test_worker_apply_failure_after_store_prompts_reload_without_replaying(config_path, tmp_path, failure):
    with _start_worker(tmp_path, config_path, hold_stage=failure) as (worker, marker):
        workspace = worker.call("load", "workspace")["payload"]
        draft = _add_credential_draft(worker, workspace)
        reply = worker.call("save", "apply", body=draft)
        assert reply["error"] == {
            "code": "LAUNCHER_IPC_HTTP_500",
            "message": "Model settings save result is unknown. Reload model settings before retrying.",
        }
        assert "worker_test" in tomllib.loads(config_path.read_text(encoding="utf-8"))["llm"]["providers"]
        assert worker.call("refresh", "workspace")["ok"]
    assert (tmp_path / "credential-written").exists()
    assert not marker.exists()
