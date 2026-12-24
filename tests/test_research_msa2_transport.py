"""Offline end-to-end tests for the trusted SSH research transport.

The fake SSH executable never opens a socket.  It accepts the real OpenSSH
argument list, reads the upload framing from stdin, writes files into a fresh
local directory, runs the real GPU executor with a fake GPU probe, and streams
the protocol response from stdout.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import stat
import sys
import threading
import time
from pathlib import Path

import pytest

from scripts import research_dawn_gpu_exec as gpu
from scripts import research_msa2_transport as transport

REPO_ROOT = Path(__file__).resolve().parents[1]
OK_SCRIPT = '''\
import argparse, json, sys
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--input", required=True)
parser.add_argument("--output-dir", required=True)
parser.add_argument("--checkpoint", required=True)
parser.add_argument("--max-seconds", required=True)
args = parser.parse_args()
out = Path(args.output_dir)
(out / "metrics.json").write_text('{"loss": 0.125, "step": 4}', encoding="utf-8")
(out / "checkpoint.pt").write_bytes(b"trained-checkpoint")
print("dawn stdout")
print("dawn stderr", file=sys.stderr)
'''

SLEEP_SCRIPT = '''\
import time
from pathlib import Path
Path("spawned.marker").write_text("spawned", encoding="utf-8")
time.sleep(30)
'''

FAIL_SCRIPT = '''\
import sys
print("RAW_DAWN_FAILURE_MARKER", file=sys.stderr)
raise SystemExit(7)
'''

REMOTE_EXECUTOR = r'''
import sys
from pathlib import Path
repo, job, experiment, output, limit, stop = sys.argv[1:7]
sys.path.insert(0, repo)
from scripts import research_dawn_gpu_exec as gpu
try:
    gpu.execute_job(
        Path(job), Path(experiment), Path(output), int(limit),
        stop_file=Path(stop), gpu_probe=lambda model, count: None,
    )
except gpu.DawnGpuExecError as exc:
    raise SystemExit(exc.exit_code)
except Exception:
    raise SystemExit(2)
'''

FAKE_SSH = r'''
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

STATE = Path(__file__).resolve().parent
CONFIG = json.loads((STATE / "scenario.json").read_text(encoding="utf-8"))
sys.path.insert(0, CONFIG["repo_root"])
from scripts import research_msa2_transport as transport


def read_exact(stream, amount):
    data = bytearray()
    while len(data) < amount:
        chunk = stream.read(amount - len(data))
        if not chunk:
            raise EOFError
        data.extend(chunk)
    return bytes(data)


class FdSource:
    def __init__(self, fd):
        self.fd = fd

    def read(self, amount):
        return os.read(self.fd, amount)


def send_frame(stream, payload):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    stream.write(len(raw).to_bytes(8, "big") + raw)
    stream.flush()


args = sys.argv[1:]
destination = command = None
index = 0
while index < len(args):
    item = args[index]
    if item == "--":
        destination, command = args[index + 1], args[index + 2]
        break
    if item in {"-F", "-i", "-l", "-p", "-o"}:
        index += 2
    else:
        index += 1
if destination is None:
    raise SystemExit(90)

if CONFIG.get("stderr_marker"):
    sys.stderr.write(CONFIG["stderr_marker"] + "\n")
    sys.stderr.flush()

source = FdSource(sys.stdin.fileno())
sink = sys.stdout.buffer
magic = bytearray()
while len(magic) <= len(transport.MAGIC):
    byte = source.read(1)
    if not byte:
        raise SystemExit(91)
    magic.extend(byte)
    if byte == b"\n":
        break
if bytes(magic) != transport.MAGIC:
    raise SystemExit(91)
amount = int.from_bytes(read_exact(source, 8), "big")
header = json.loads(read_exact(source, amount).decode("utf-8"))
remote_root = STATE / "remote"
remote_root.mkdir(exist_ok=True)
workspace = Path(tempfile.mkdtemp(prefix="fake-remote-", dir=str(remote_root)))
os.chmod(workspace, 0o700)
uploaded = []
for spec in header["files"]:
    name = spec["name"]
    if ".." in name.split("/") or name.startswith("/") or "\\" in name:
        raise SystemExit(92)
    path = workspace.joinpath(*name.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    data = read_exact(source, spec["size"])
    if hashlib.sha256(data).hexdigest() != spec["sha256"]:
        raise SystemExit(93)
    path.write_bytes(data)
    uploaded.append(name)

record = {
    "args": args,
    "destination": destination,
    "command": command,
    "remote_dir": str(workspace),
    "files": uploaded,
    "max_seconds": header["maxSeconds"],
    "env_keys": sorted(os.environ.keys()),
}
sink.write(transport.MAGIC)
sink.flush()
send_frame(sink, {"type": "started"})
(STATE / f"call-{CONFIG['call_id']}.json").write_text(
    json.dumps(record, ensure_ascii=False), encoding="utf-8"
)

stop_event = threading.Event()


def watch():
    try:
        source.read(1)
    except Exception:
        pass
    finally:
        stop_event.set()


threading.Thread(target=watch, daemon=True).start()
mode = CONFIG["mode"]
if mode == "hang":
    while True:
        time.sleep(0.2)

stop_path = workspace / "remote-stop.request"
helper = [
    sys.executable, str(STATE / "remote_executor.py"), CONFIG["repo_root"],
    str(workspace / transport.CLAIMED_MEMBER), str(workspace / "experiment"),
    str(workspace / "fresh-output"), str(header["maxSeconds"]), str(stop_path),
]
helper_env = os.environ.copy()
helper_env["HOME"] = str(workspace)
helper_env["USERPROFILE"] = str(workspace)
child = subprocess.Popen(
    helper, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=helper_env
)
stop_written = False
while child.poll() is None:
    if stop_event.is_set() and not stop_written:
        stop_path.write_bytes(b"stop\n")
        stop_written = True
    time.sleep(0.02)
return_code = child.wait()
if stop_event.is_set() and return_code == 0:
    return_code = 4
if return_code == 4:
    send_frame(sink, {"type": "error", "code": "cancelled"})
    raise SystemExit(0)
if return_code == 124:
    send_frame(sink, {"type": "error", "code": "timeout"})
    raise SystemExit(0)
if return_code != 0:
    send_frame(sink, {"type": "error", "code": "failed"})
    raise SystemExit(0)

output_root = workspace / "fresh-output"
if mode == "tamper_checkpoint":
    with (output_root / "result" / "checkpoint.pt").open("ab") as handle:
        handle.write(b"tampered")
elif mode == "tamper_log":
    with (output_root / "execution.log").open("ab") as handle:
        handle.write(b"tampered")
elif mode == "tamper_report":
    report_path = output_root / "report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["checkpointHash"] = "0" * 64
    report_path.write_text(json.dumps(report), encoding="utf-8")

artifacts = [
    ("report.json", output_root / "report.json"),
    ("execution.log", output_root / "execution.log"),
    ("result/checkpoint.pt", output_root / "result" / "checkpoint.pt"),
]
manifest = []
payloads = []
for name, path in artifacts:
    data = path.read_bytes()
    payloads.append(data)
    manifest.append({"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
send_frame(sink, {"type": "files", "files": manifest})
for data in payloads:
    sink.write(data)
sink.flush()
'''


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Case:
    def __init__(self, root: Path, *, script: str = OK_SCRIPT):
        self.root = root
        self.experiment = root / "experiment"
        (self.experiment / "checkpoints").mkdir(parents=True)
        self.base_checkpoint = self.experiment / "checkpoints" / "base.pt"
        self.base_checkpoint.write_bytes(b"base-checkpoint-bytes")
        self.entrypoint = self.experiment / "run_dawn.py"
        self.entrypoint.write_text(script, encoding="utf-8")
        self.quote_digest = "b" * 64
        image = "registry.example/dawn:verified-1"
        self.spec = {
            "teamId": "team-1",
            "experimentId": "exp-1",
            "experimentRevision": 2,
            "experimentStatus": "approved",
            "experimentSpecDigest": None,
            "approvalEvidence": {"approvedBy": "operator"},
            "codeCommit": "a" * 40,
            "entrypoint": "dawn-p13",
            "environmentFingerprint": {"image": image},
            "config": {"provider": "autodl", "scheduler": "msa2"},
            "dataVersion": "dataset-样本-v3",
            "baseCheckpointHash": _sha(self.base_checkpoint.read_bytes()),
            "seed": 17,
            "resourceBudget": {
                "gpu_model": "RTX 4090",
                "gpu_count": 1,
                "region": "west-b",
                "image": image,
                "base_image_uuid": "",
                "duration_hours": 2,
                "max_hourly_cents": 500,
            },
            "expectedOutputs": [
                {"kind": "dawn-gpu-report", "mediaType": "application/json", "required": True}
            ],
            "failureCriteria": {"missingReport": True, "invalidDigest": True},
        }
        self.claimed = {
            "jobId": "job-001",
            "teamId": "team-1",
            "experimentId": "exp-1",
            "experimentRevision": 2,
            "status": "running",
            "leaseId": "lease_001",
            "fencingEpoch": 1,
            "workerId": "msa2-autodl-" + self.quote_digest,
            "specHash": _sha(_canonical(self.spec).encode("utf-8")),
            "spec": self.spec,
        }
        manifest = {
            "schema": gpu.DEPLOYMENT_SCHEMA,
            "jobId": "job-001",
            "teamId": "team-1",
            "specHash": self.claimed["specHash"],
            "quoteDigest": self.quote_digest,
            "codeCommit": "a" * 40,
            "seed": 17,
            "dataVersion": "dataset-样本-v3",
            "baseCheckpointHash": self.spec["baseCheckpointHash"],
            "checkpointPath": "checkpoints/base.pt",
            "entrypointSha256": _sha(self.entrypoint.read_bytes()),
            "image": image,
            "gpuModel": "RTX 4090",
            "gpuCount": 1,
        }
        (self.experiment / gpu.MANIFEST_NAME).write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )
        self.claimed_file = root / "claimed.json"
        self.claimed_file.write_text(json.dumps(self.claimed, ensure_ascii=False, indent=2), encoding="utf-8")
        self.identity = root / "test_identity"
        self.identity.write_text("not-a-real-key\n", encoding="utf-8")
        self.known_hosts = root / "known_hosts"
        self.known_hosts.write_text("gpu.example.test ssh-ed25519 AAAAdummy\n", encoding="utf-8")
        self.target = {
            "host": "gpu.example.test",
            "port": 2222,
            "user": "root",
            "identity_file": str(self.identity),
            "known_hosts": str(self.known_hosts),
        }
        self.output = root / "download-output"
        self.stop = root / "stop.request"


def _install_fake_ssh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "fake-ssh"
    (state / "remote").mkdir(parents=True)
    (state / "remote_executor.py").write_text(REMOTE_EXECUTOR, encoding="utf-8")
    fake_alias = state / "ssh.exe"
    fake_alias.write_text(FAKE_SSH, encoding="utf-8")
    monkeypatch.setattr(transport, "SSH_COMMAND", (sys.executable, str(fake_alias)))
    return state


def _scenario(state: Path, mode: str, call_id: str, **extra) -> None:
    payload = {"mode": mode, "call_id": call_id, "repo_root": str(REPO_ROOT), **extra}
    (state / "scenario.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _call(state: Path, call_id: str) -> dict:
    return json.loads((state / f"call-{call_id}.json").read_text(encoding="utf-8"))


def _invoke(case: Case, *, max_seconds: int = 10):
    return transport.run_remote(
        target=case.target,
        claimed_file=case.claimed_file,
        experiment_dir=case.experiment,
        output_dir=case.output,
        stop_file=case.stop,
        max_seconds=max_seconds,
    )


def test_success_transfers_exact_files_hardens_ssh_and_verifies_artifacts(tmp_path, monkeypatch):
    case = Case(tmp_path)
    state = _install_fake_ssh(tmp_path, monkeypatch)
    _scenario(state, "success", "ok-1")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/should-not-leak.sock")
    monkeypatch.setenv("HF_TOKEN", "should-not-leak-token")

    report = _invoke(case)

    report_file = case.output / "report.json"
    log_file = case.output / "execution.log"
    checkpoint = case.output / "result" / "checkpoint.pt"
    assert report == json.loads(report_file.read_text(encoding="utf-8"))
    assert report["specHash"] == case.claimed["specHash"]
    assert report["quoteDigest"] == case.quote_digest
    assert report["logHash"] == _sha(log_file.read_bytes())
    assert report["checkpointHash"] == _sha(checkpoint.read_bytes())
    assert "dawn stdout" in log_file.read_text(encoding="utf-8")

    call = _call(state, "ok-1")
    assert call["files"] == [
        transport.EXECUTOR_MEMBER,
        transport.CLAIMED_MEMBER,
        "experiment/checkpoints/base.pt",
        "experiment/deployment-manifest.json",
        "experiment/run_dawn.py",
    ]
    assert call["destination"] == "gpu.example.test"
    assert call["max_seconds"] == 10
    args = call["args"]
    assert args[0] == "-F" and args[1] == os.devnull
    assert "StrictHostKeyChecking=yes" in args
    assert "BatchMode=yes" in args
    assert "ClearAllForwardings=yes" in args
    assert "ForwardAgent=no" in args
    assert "PermitLocalCommand=no" in args
    assert "ProxyCommand=none" in args
    assert "ProxyJump=none" in args
    assert "IdentitiesOnly=yes" in args
    assert any(arg.startswith("UserKnownHostsFile=") for arg in args)
    assert any(arg.startswith("GlobalKnownHostsFile=") for arg in args)
    assert args[args.index("-i") + 1] == str(case.identity.resolve())
    assert args[args.index("-l") + 1] == "root"
    assert args[args.index("-p") + 1] == "2222"
    tokens = shlex.split(call["command"])
    assert tokens[:4] == [transport.DEFAULT_REMOTE_PYTHON, "-E", "-B", "-c"]
    assert "base64.b64decode" in tokens[4]
    assert "SSH_AUTH_SOCK" not in call["env_keys"]
    assert "HF_TOKEN" not in call["env_keys"]
    assert Path(call["remote_dir"]).is_dir()
    if os.name == "posix":
        assert stat.S_IMODE(Path(call["remote_dir"]).stat().st_mode) == 0o700
        assert stat.S_IMODE(case.output.stat().st_mode) == 0o700


def test_custom_trusted_python_and_unique_remote_output_directories(tmp_path, monkeypatch):
    case = Case(tmp_path)
    state = _install_fake_ssh(tmp_path, monkeypatch)
    case.target["python"] = "/opt/vibelution/bin/python3.12"
    first_output = case.output
    _scenario(state, "success", "unique-1")
    _invoke(case)
    first = _call(state, "unique-1")
    assert shlex.split(first["command"])[:4] == [
        "/opt/vibelution/bin/python3.12", "-E", "-B", "-c"
    ]

    case.output = tmp_path / "download-output-2"
    _scenario(state, "success", "unique-2")
    _invoke(case)
    second = _call(state, "unique-2")
    assert Path(first["remote_dir"]).name != Path(second["remote_dir"]).name
    assert first_output != case.output and first_output.exists() and case.output.exists()
    assert Path(first["remote_dir"]).exists() and Path(second["remote_dir"]).exists()


def test_remote_timeout_raises_sanitized_exception_without_output(tmp_path, monkeypatch):
    case = Case(tmp_path, script=SLEEP_SCRIPT)
    state = _install_fake_ssh(tmp_path, monkeypatch)
    _scenario(state, "success", "timeout", stderr_marker="RAW_SSH_SECRET_MARKER")
    started = time.monotonic()
    with pytest.raises(transport.ResearchTransportTimeout) as caught:
        _invoke(case, max_seconds=1)
    assert time.monotonic() - started < 7
    assert not case.output.exists() and not case.stop.exists()
    message = str(caught.value)
    assert message == "remote execution timed out"
    assert "gpu.example.test" not in message and "RAW_SSH_SECRET_MARKER" not in message
    call = _call(state, "timeout")
    assert (Path(call["remote_dir"]) / "fresh-output" / "result" / "spawned.marker").exists()


def test_local_watchdog_kills_remote_that_ignores_execution_limit(tmp_path, monkeypatch):
    case = Case(tmp_path)
    state = _install_fake_ssh(tmp_path, monkeypatch)
    _scenario(state, "hang", "hang")
    monkeypatch.setattr(transport, "EXECUTION_GRACE_SECONDS", 0.15)
    monkeypatch.setattr(transport, "PROCESS_KILL_GRACE_SECONDS", 0.05)
    started = time.monotonic()
    with pytest.raises(transport.ResearchTransportTimeout):
        _invoke(case, max_seconds=1)
    assert time.monotonic() - started < 3.5
    assert not case.output.exists()


def test_external_stop_file_cancels_running_remote_and_is_preserved(tmp_path, monkeypatch):
    case = Case(tmp_path, script=SLEEP_SCRIPT)
    state = _install_fake_ssh(tmp_path, monkeypatch)
    _scenario(state, "success", "cancel")
    errors: list[BaseException] = []

    def worker():
        try:
            _invoke(case, max_seconds=20)
        except BaseException as exc:  # noqa: BLE001 - asserted below
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    deadline = time.monotonic() + 8
    call_file = state / "call-cancel.json"
    while time.monotonic() < deadline and not call_file.exists():
        time.sleep(0.02)
    assert call_file.exists(), "fake remote never started"
    case.stop.write_text("operator stop\n", encoding="utf-8")
    thread.join(timeout=8)
    assert not thread.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], transport.ResearchTransportCancelled)
    assert str(errors[0]) == "remote execution cancelled"
    assert case.stop.read_text(encoding="utf-8") == "operator stop\n"
    assert not case.output.exists()
    call = _call(state, "cancel")
    assert (Path(call["remote_dir"]) / "remote-stop.request").exists()


@pytest.mark.parametrize("mode", ["tamper_checkpoint", "tamper_log", "tamper_report"])
def test_tampered_downloads_fail_verification(tmp_path, monkeypatch, mode):
    case = Case(tmp_path)
    state = _install_fake_ssh(tmp_path, monkeypatch)
    _scenario(state, mode, mode, stderr_marker="RAW_TAMPER_SECRET_MARKER")
    with pytest.raises(transport.ResearchTransportVerificationError) as caught:
        _invoke(case)
    assert str(caught.value) == "remote result verification failed"
    assert "gpu.example.test" not in str(caught.value)
    assert "RAW_TAMPER_SECRET_MARKER" not in str(caught.value)


def test_remote_execution_failure_is_sanitized(tmp_path, monkeypatch):
    case = Case(tmp_path, script=FAIL_SCRIPT)
    state = _install_fake_ssh(tmp_path, monkeypatch)
    _scenario(state, "success", "failure", stderr_marker="RAW_SSH_FAILURE_MARKER")
    with pytest.raises(transport.ResearchTransportError) as caught:
        _invoke(case)
    assert not isinstance(caught.value, (transport.ResearchTransportTimeout, transport.ResearchTransportCancelled))
    assert str(caught.value) == "remote execution failed"
    assert "RAW_SSH_FAILURE_MARKER" not in str(caught.value)
    assert "RAW_DAWN_FAILURE_MARKER" not in str(caught.value)
    assert not case.output.exists()


def test_invalid_targets_claims_paths_and_symlinks_fail_before_ssh(tmp_path, monkeypatch):
    case = Case(tmp_path)
    state = _install_fake_ssh(tmp_path, monkeypatch)
    _scenario(state, "success", "never")

    bad_targets = []
    bad = dict(case.target); bad["proxy_command"] = "evil"; bad_targets.append(bad)
    bad = dict(case.target); bad["host"] = "-oProxyCommand=evil"; bad_targets.append(bad)
    bad = dict(case.target); bad["user"] = "root -o"; bad_targets.append(bad)
    bad = dict(case.target); bad["port"] = True; bad_targets.append(bad)
    bad = dict(case.target); bad["identity_file"] = "relative-key"; bad_targets.append(bad)
    bad = dict(case.target); bad["python"] = "/usr/bin/python -c evil"; bad_targets.append(bad)
    for target in bad_targets:
        with pytest.raises(transport.ResearchTransportError):
            transport.run_remote(
                target=target, claimed_file=case.claimed_file, experiment_dir=case.experiment,
                output_dir=case.output, stop_file=case.stop, max_seconds=10,
            )

    case.claimed["spec"]["seed"] = 999
    case.claimed_file.write_text(json.dumps(case.claimed), encoding="utf-8")
    with pytest.raises(transport.ResearchTransportError, match="claimed snapshot is invalid"):
        _invoke(case)

    case.claimed["spec"]["seed"] = 17
    case.claimed_file.write_text(json.dumps(case.claimed), encoding="utf-8")
    case.output.mkdir()
    with pytest.raises(transport.ResearchTransportError, match="output directory already exists"):
        _invoke(case)
    case.output.rmdir()

    case.stop.write_text("already stopped", encoding="utf-8")
    with pytest.raises(transport.ResearchTransportCancelled):
        _invoke(case)
    case.stop.unlink()

    try:
        os.symlink(case.claimed_file, case.experiment / "escaped.json")
    except (OSError, NotImplementedError):
        pass
    else:
        with pytest.raises(transport.ResearchTransportError, match="symlink"):
            _invoke(case)
    assert not (state / "call-never.json").exists()


def test_stop_file_inside_experiment_is_rejected(tmp_path, monkeypatch):
    case = Case(tmp_path)
    state = _install_fake_ssh(tmp_path, monkeypatch)
    _scenario(state, "success", "never")
    with pytest.raises(transport.ResearchTransportError, match="stop file path is unsafe"):
        transport.run_remote(
            target=case.target, claimed_file=case.claimed_file, experiment_dir=case.experiment,
            output_dir=case.output, stop_file=case.experiment / "stop.request", max_seconds=10,
        )
    assert not (state / "call-never.json").exists()
