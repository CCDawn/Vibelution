"""Fixed-step Dawn CPU fixture adapter: parent protocol and real resume smoke."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from core.web.services import research_dawn_worker as worker


class _FakeProcess:
    def __init__(self, command, options, behavior, calls):
        self.command = command
        self.options = options
        self.behavior = behavior
        self.returncode = None
        self.killed = False
        self.timeouts = []
        self.communicate_count = 0
        calls.append(self)

    def communicate(self, timeout=None):
        self.timeouts.append(timeout)
        self.communicate_count += 1
        return self.behavior(self, timeout)

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


def _install_fake_popen(monkeypatch, behavior):
    calls = []

    def fake_popen(command, **options):
        return _FakeProcess(command, options, behavior, calls)

    monkeypatch.setattr(worker.subprocess, "Popen", fake_popen)
    return calls


def _make_fake_dawn(tmp_path: Path):
    dawn = tmp_path / "Dawn"
    (dawn / "dawn_core").mkdir(parents=True)
    (dawn / "scripts").mkdir()
    (dawn / "dawn_core" / "persistent_runtime.py").write_text("", encoding="utf-8")
    (dawn / "scripts" / "train_persistent_runtime.py").write_text("", encoding="utf-8")
    python_executable = tmp_path / "dawn-python.exe"
    python_executable.write_bytes(b"")
    return dawn, python_executable


def _arg(command, flag):
    return command[command.index(flag) + 1]


def _valid_payload(
    workspace: Path,
    *,
    instance_id,
    steps,
    before_revision=0,
    after_revision=4,
    real_ling=False,
    include_snapshot=True,
):
    session_root = workspace / "session"
    snapshots_root = session_root / "snapshots"
    snapshots_root.mkdir(parents=True, exist_ok=True)
    database = session_root / "session.sqlite3"
    database.write_bytes(b"sqlite-session-evidence")
    artifacts = [
        {
            "path": "session/session.sqlite3",
            "sha256": hashlib.sha256(database.read_bytes()).hexdigest(),
            "size": database.stat().st_size,
        }
    ]
    if include_snapshot:
        snapshot = snapshots_root / f"{after_revision:08d}-{'a' * 32}.pt"
        snapshot.write_bytes(f"snapshot-{steps}".encode("ascii"))
        artifacts.append(
            {
                "path": snapshot.relative_to(workspace).as_posix(),
                "sha256": hashlib.sha256(snapshot.read_bytes()).hexdigest(),
                "size": snapshot.stat().st_size,
            }
        )
    return {
        "schema": worker.SCHEMA,
        "instance_id": instance_id,
        "steps": steps,
        "steps_executed": steps,
        "real_ling": real_ling,
        "synthetic_fixture": True,
        "fixture": "tests.test_source_session.agent_fixture",
        "before": {
            "revision": before_revision,
            "neural_state_sha256": "0" * 64,
            "parameter_epoch": 0,
            "completed_reads": 0,
        },
        "after": {
            "revision": after_revision,
            "neural_state_sha256": "1" * 64,
            "parameter_epoch": 0,
            "completed_reads": steps,
        },
        "event_ids": [f"event-{index}" for index in range(1, steps + 1)],
        "step_evidence": [
            {"index": index, "processed_event_id": f"event-{index}"}
            for index in range(1, steps + 1)
        ],
        "artifacts": artifacts,
        "runtime": {
            "python": "3.12.10",
            "torch": "2.15.0+cpu",
            "device": "cpu",
            "allow_gpu": False,
        },
        "elapsed_ms": 17,
    }


def _write_result_from_command(proc, payload):
    result_file = Path(_arg(proc.command, "--result-file"))
    result_file.write_text(json.dumps(payload), encoding="utf-8")
    proc.returncode = 0
    return "child stdout noise", ""


def test_run_launches_isolated_child_and_returns_serializable_evidence(
    tmp_path, monkeypatch
):
    dawn, python_executable = _make_fake_dawn(tmp_path)
    workspace_root = tmp_path / "work"
    runner = worker.DawnCpuFixtureRunner(
        dawn_root=dawn,
        python_executable=python_executable,
        workspace_root=workspace_root,
    )
    workspace = workspace_root / "batch-one"

    def behavior(proc, timeout):
        payload = _valid_payload(
            Path(_arg(proc.command, "--workspace")),
            instance_id=_arg(proc.command, "--instance-id"),
            steps=int(_arg(proc.command, "--steps")),
        )
        return _write_result_from_command(proc, payload)

    calls = _install_fake_popen(monkeypatch, behavior)
    evidence = runner.run(
        workspace, "batch-instance", 2, 17.5, writer_generation="a" * 32,
    )

    assert len(calls) == 1
    proc = calls[0]
    assert proc.command[0] == str(python_executable.absolute())
    assert proc.command[1:5] == ["-I", "-B", "-X", "utf8"]
    assert Path(proc.command[5]) == Path(worker.__file__).resolve()
    assert _arg(proc.command, "--dawn-root") == str(dawn.resolve())
    assert _arg(proc.command, "--workspace") == str(workspace.resolve())
    assert _arg(proc.command, "--instance-id") == "batch-instance"
    assert _arg(proc.command, "--writer-generation") == "a" * 32
    assert _arg(proc.command, "--steps") == "2"
    result_file = Path(_arg(proc.command, "--result-file"))
    assert result_file.parent == workspace.resolve()
    assert result_file.name.startswith(worker._RESULT_PREFIX)
    assert not result_file.exists()

    assert proc.options["cwd"] == str(workspace.resolve())
    assert proc.options["stdin"] is subprocess.DEVNULL
    assert proc.options["stdout"] is subprocess.PIPE
    assert proc.options["stderr"] is subprocess.PIPE
    assert proc.options["text"] is True
    assert proc.options["encoding"] == "utf-8"
    assert proc.options["errors"] == "replace"
    assert proc.options["env"]["CUDA_VISIBLE_DEVICES"] == ""
    assert proc.options["env"]["OMP_NUM_THREADS"] == "1"
    assert proc.options["env"]["MKL_NUM_THREADS"] == "1"
    if os.name == "nt":
        assert proc.options["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert proc.timeouts == [17.5]

    assert evidence.instance_id == "batch-instance"
    assert evidence.steps == evidence.steps_executed == 2
    assert evidence.real_ling is False
    assert evidence.synthetic_fixture is True
    assert evidence.before.revision == 0
    assert evidence.after.revision == 4
    assert evidence.before.neural_state_sha256 == "0" * 64
    assert evidence.after.neural_state_sha256 == "1" * 64
    assert evidence.to_dict()["real_ling"] is False
    assert len(evidence.event_ids) == 2
    assert any(
        item.path.startswith("session/snapshots/") for item in evidence.artifacts
    )
    json.dumps(evidence.to_dict(), allow_nan=False)


def test_timeout_kills_and_reaps_the_child_process(tmp_path, monkeypatch):
    dawn, python_executable = _make_fake_dawn(tmp_path)
    runner = worker.DawnCpuFixtureRunner(
        dawn_root=dawn,
        python_executable=python_executable,
        workspace_root=tmp_path,
    )

    def behavior(proc, timeout):
        if proc.communicate_count == 1:
            raise subprocess.TimeoutExpired(
                proc.command, timeout, stderr="still running"
            )
        return "", "still running"

    calls = _install_fake_popen(monkeypatch, behavior)
    with pytest.raises(worker.DawnCpuFixtureTimeout, match="timed out after 0.25s"):
        runner.run(tmp_path / "timeout-workspace", "timeout-case", 1, 0.25)

    proc = calls[0]
    assert proc.killed is True
    assert proc.communicate_count == 2
    assert proc.timeouts == [0.25, None]
    result_file = Path(_arg(proc.command, "--result-file"))
    assert not result_file.exists()


def test_nonzero_exit_includes_exit_code_and_stderr(tmp_path, monkeypatch):
    dawn, python_executable = _make_fake_dawn(tmp_path)
    runner = worker.DawnCpuFixtureRunner(
        dawn_root=dawn,
        python_executable=python_executable,
        workspace_root=tmp_path,
    )

    def behavior(proc, timeout):
        proc.returncode = 7
        return "noise", "fatal fixture boom"

    calls = _install_fake_popen(monkeypatch, behavior)
    with pytest.raises(worker.DawnCpuFixtureProcessError) as captured:
        runner.run(tmp_path / "failed-workspace", "failed-case", 1, 10)
    message = str(captured.value)
    assert "code 7" in message
    assert "fatal fixture boom" in message
    result_file = Path(_arg(calls[0].command, "--result-file"))
    assert not result_file.exists()


def test_invalid_json_is_rejected(tmp_path, monkeypatch):
    dawn, python_executable = _make_fake_dawn(tmp_path)
    runner = worker.DawnCpuFixtureRunner(
        dawn_root=dawn,
        python_executable=python_executable,
        workspace_root=tmp_path,
    )

    def behavior(proc, timeout):
        Path(_arg(proc.command, "--result-file")).write_text(
            "{broken", encoding="utf-8"
        )
        proc.returncode = 0
        return "", ""

    _install_fake_popen(monkeypatch, behavior)
    with pytest.raises(worker.DawnCpuFixtureProtocolError, match="invalid JSON"):
        runner.run(tmp_path / "bad-json", "bad-json-case", 1, 10)


def _set_real_ling(payload):
    payload["real_ling"] = True


def _stall_revision(payload):
    payload["after"]["revision"] = payload["before"]["revision"]


def _drop_snapshot(payload):
    payload["artifacts"] = [
        item
        for item in payload["artifacts"]
        if not item["path"].startswith("session/snapshots/")
    ]


def _wrong_step_count(payload):
    payload["steps_executed"] = payload["steps"] + 1


def _bad_digest(payload):
    payload["after"]["neural_state_sha256"] = "not-a-digest"


def _wrong_instance(payload):
    payload["instance_id"] = "another-instance"


def _escaping_artifact_path(payload):
    payload["artifacts"][0]["path"] = "session/../escaped.sqlite3"


@pytest.mark.parametrize(
    "mutate",
    [
        _set_real_ling,
        _stall_revision,
        _drop_snapshot,
        _wrong_step_count,
        _bad_digest,
        _wrong_instance,
        _escaping_artifact_path,
    ],
    ids=[
        "real-ling",
        "stalled-revision",
        "missing-snapshot",
        "wrong-step-count",
        "bad-digest",
        "wrong-instance",
        "escaping-artifact-path",
    ],
)
def test_invalid_child_evidence_is_rejected(tmp_path, monkeypatch, mutate):
    dawn, python_executable = _make_fake_dawn(tmp_path)
    runner = worker.DawnCpuFixtureRunner(
        dawn_root=dawn,
        python_executable=python_executable,
        workspace_root=tmp_path,
    )

    def behavior(proc, timeout):
        payload = _valid_payload(
            Path(_arg(proc.command, "--workspace")),
            instance_id=_arg(proc.command, "--instance-id"),
            steps=int(_arg(proc.command, "--steps")),
        )
        mutate(payload)
        return _write_result_from_command(proc, payload)

    _install_fake_popen(monkeypatch, behavior)
    with pytest.raises(worker.DawnCpuFixtureProtocolError):
        runner.run(tmp_path / "bad-evidence", "evidence-case", 1, 10)


def test_rejects_invalid_steps_timeout_and_instance_id_before_spawn(
    tmp_path, monkeypatch
):
    def fail_popen(*args, **kwargs):
        raise AssertionError("subprocess must not be started for invalid input")

    monkeypatch.setattr(worker.subprocess, "Popen", fail_popen)
    runner = worker.DawnCpuFixtureRunner()
    workspace = tmp_path / "never-created"

    for bad_steps in (0, -1, True, 1.5, "2"):
        with pytest.raises(worker.DawnCpuFixtureValidationError, match="steps"):
            runner.run(workspace, "safe-id", bad_steps, 10)
    for bad_timeout in (0, -1, True, math.nan, math.inf, "10"):
        with pytest.raises(worker.DawnCpuFixtureValidationError, match="timeout"):
            runner.run(workspace, "safe-id", 1, bad_timeout)
    for bad_instance in ("", "../escape", "a/b", "a\\b", "bad id", "..", "x:y"):
        with pytest.raises(worker.DawnCpuFixtureValidationError, match="instance_id"):
            runner.run(workspace, bad_instance, 1, 10)
    assert not workspace.exists()


def test_rejects_workspace_escape_and_dawn_tree_writes(tmp_path, monkeypatch):
    dawn, python_executable = _make_fake_dawn(tmp_path)
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    outside = tmp_path / "outside"
    runner = worker.DawnCpuFixtureRunner(
        dawn_root=dawn,
        python_executable=python_executable,
        workspace_root=sandbox,
    )
    calls = _install_fake_popen(
        monkeypatch, lambda proc, timeout: pytest.fail("unexpected child launch")
    )

    with pytest.raises(
        worker.DawnCpuFixtureValidationError, match="escapes workspace_root"
    ):
        runner.run(outside, "safe-id", 1, 10)
    assert not outside.exists()

    traversal = sandbox / "nested" / ".." / "escape"
    with pytest.raises(
        worker.DawnCpuFixtureValidationError, match="parent-directory traversal"
    ):
        runner.run(traversal, "safe-id", 1, 10)

    inside_dawn = dawn / "runs" / "must-not-exist"
    bare_runner = worker.DawnCpuFixtureRunner(
        dawn_root=dawn, python_executable=python_executable
    )
    with pytest.raises(worker.DawnCpuFixtureValidationError, match="isolated"):
        bare_runner.run(inside_dawn, "safe-id", 1, 10)
    assert not (dawn / "runs").exists()
    assert calls == []


def test_ephemeral_workspace_is_removed_after_evidence_collection(
    tmp_path, monkeypatch
):
    dawn, python_executable = _make_fake_dawn(tmp_path)
    workspace_root = tmp_path / "ephemeral-root"
    runner = worker.DawnCpuFixtureRunner(
        dawn_root=dawn,
        python_executable=python_executable,
        workspace_root=workspace_root,
    )

    def behavior(proc, timeout):
        payload = _valid_payload(
            Path(_arg(proc.command, "--workspace")),
            instance_id=_arg(proc.command, "--instance-id"),
            steps=int(_arg(proc.command, "--steps")),
        )
        return _write_result_from_command(proc, payload)

    calls = _install_fake_popen(monkeypatch, behavior)
    evidence = runner.run(None, "ephemeral-case", 1, 10)
    workspace = Path(_arg(calls[0].command, "--workspace"))
    assert workspace.parent == workspace_root.resolve()
    assert workspace.name.startswith(worker._WORKSPACE_PREFIX + "ephemeral-case-")
    assert not workspace.exists()
    assert evidence.instance_id == "ephemeral-case"


def _local_dawn_environment():
    configured_root = os.environ.get("VIBELUTION_DAWN_ROOT")
    dawn_root = (
        Path(configured_root).expanduser()
        if configured_root
        else Path.home() / "Desktop" / "Dawn"
    )
    configured_python = os.environ.get("VIBELUTION_DAWN_PYTHON")
    if configured_python:
        python_executable = Path(configured_python).expanduser()
    elif os.name == "nt":
        python_executable = dawn_root / ".venv-dawn" / "Scripts" / "python.exe"
    else:
        python_executable = dawn_root / ".venv-dawn" / "bin" / "python"
    return dawn_root, python_executable


def _snapshot_artifacts(run):
    return [
        item
        for item in run.artifacts
        if item.path.startswith("session/snapshots/") and item.path.endswith(".pt")
    ]


@pytest.mark.slow
@pytest.mark.serial
def test_real_dawn_cpu_fixture_two_steps_then_resume_one(tmp_path):
    dawn_root, python_executable = _local_dawn_environment()
    if not dawn_root.is_dir() or not python_executable.is_file():
        pytest.skip("local Dawn .venv-dawn CPU fixture environment is unavailable")

    runner = worker.DawnCpuFixtureRunner(
        dawn_root=dawn_root,
        python_executable=python_executable,
        workspace_root=tmp_path,
    )
    workspace = tmp_path / "real-dawn-workspace"
    started = time.perf_counter()
    try:
        first = runner.run(workspace, "r3c-real-smoke", 2, 90)
        assert first.real_ling is False
        assert first.synthetic_fixture is True
        assert first.fixture == "tests.test_source_session.agent_fixture"
        assert first.steps == first.steps_executed == 2
        assert first.before.revision == 0
        assert first.after.revision > first.before.revision
        assert first.after.completed_reads == 2
        assert first.after.parameter_epoch == first.before.parameter_epoch

        first_snapshot = _snapshot_artifacts(first)[0]
        first_snapshot_path = workspace / first_snapshot.path
        assert first_snapshot.size > 0
        assert first_snapshot_path.is_file()
        assert first_snapshot_path.stat().st_size == first_snapshot.size
        assert (
            hashlib.sha256(first_snapshot_path.read_bytes()).hexdigest()
            == first_snapshot.sha256
        )

        second = runner.run(workspace, "r3c-real-smoke", 1, 90)
        elapsed = time.perf_counter() - started
        assert second.real_ling is False
        assert second.steps == second.steps_executed == 1
        assert second.before.revision == first.after.revision
        assert second.before.neural_state_sha256 == first.after.neural_state_sha256
        assert second.before.parameter_epoch == first.after.parameter_epoch
        assert second.before.completed_reads == first.after.completed_reads
        assert second.after.revision > second.before.revision
        assert second.after.completed_reads == second.before.completed_reads + 1
        assert second.after.parameter_epoch == second.before.parameter_epoch

        assert len(first.event_ids) == len(set(first.event_ids)) == 2
        assert len(second.event_ids) == len(set(second.event_ids)) == 1
        for step in (*first.step_evidence, *second.step_evidence):
            assert step["status"] == "read_complete"
            assert step["processed_event_id"] == step["submitted_event_id"]

        second_snapshot = _snapshot_artifacts(second)[0]
        second_snapshot_path = workspace / second_snapshot.path
        assert second_snapshot.size > 0
        assert second_snapshot_path.is_file()
        assert second_snapshot_path.stat().st_size == second_snapshot.size
        assert (
            hashlib.sha256(second_snapshot_path.read_bytes()).hexdigest()
            == second_snapshot.sha256
        )
        session_database = workspace / "session" / "session.sqlite3"
        assert session_database.is_file() and session_database.stat().st_size > 0
        assert any(item.path == "session/session.sqlite3" for item in second.artifacts)
    finally:
        if workspace.exists():
            shutil.rmtree(workspace)
    assert not workspace.exists()

    sqlite_artifact = next(
        item for item in second.artifacts if item.path == "session/session.sqlite3"
    )
    print(
        "REAL_DAWN_SMOKE "
        f"first={first.before.revision}->{first.after.revision} "
        f"resume={second.before.revision}->{second.after.revision} "
        f"first_digest={first.after.neural_state_sha256} "
        f"resume_before_digest={second.before.neural_state_sha256} "
        f"final_digest={second.after.neural_state_sha256} "
        f"artifacts={len(second.artifacts)} "
        f"sqlite={sqlite_artifact.path} size={sqlite_artifact.size} "
        f"sqlite_sha256={sqlite_artifact.sha256} "
        f"snapshot={second_snapshot.path} size={second_snapshot.size} "
        f"sha256={second_snapshot.sha256} "
        f"elapsed_s={elapsed:.2f}"
    )
