"""Resident Dawn CPU fixture runner, durable journal, and supervisor tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from core.web.services import research_dawn_resident as resident


DAWN_ROOT = Path(r"C:\Users\Administrator\Desktop\Dawn")
DAWN_PYTHON = DAWN_ROOT / ".venv-dawn" / "Scripts" / "python.exe"
REAL_DAWN_AVAILABLE = DAWN_ROOT.is_dir() and DAWN_PYTHON.is_file()
REAL_DAWN_SKIP = pytest.mark.skipif(
    not REAL_DAWN_AVAILABLE,
    reason="desktop Dawn CPU fixture virtual environment is unavailable",
)
BOOTSTRAP_TAIL = "Dawn R4 resident fixture initial observation."


def _make_fake_dawn(tmp_path: Path) -> tuple[Path, Path]:
    dawn = tmp_path / "fake-dawn"
    (dawn / "dawn_core").mkdir(parents=True)
    (dawn / "scripts").mkdir()
    (dawn / "dawn_core" / "persistent_runtime.py").write_text(
        "", encoding="utf-8"
    )
    (dawn / "scripts" / "train_persistent_runtime.py").write_text(
        "", encoding="utf-8"
    )
    return dawn, Path(sys.executable)


def _read_journal(path: Path) -> list[dict]:
    raw = path.read_bytes()
    assert raw.endswith(b"\n")
    records = [json.loads(line) for line in raw.splitlines()]
    assert records
    assert [item["local_sequence"] for item in records] == list(
        range(1, len(records) + 1)
    )
    assert all(set(item) == resident._JOURNAL_FIELDS for item in records)
    assert all(
        type(value) in (str, int, bool)
        for item in records
        for value in item.values()
    )
    assert len({item["event_id"] for item in records}) == len(records)
    revisions = [item["session_revision"] for item in records]
    assert revisions == sorted(set(revisions))
    return records


def _sample_record(sequence: int, revision: int, event_id: str) -> dict:
    return {
        "schema": resident.PROTOCOL_SCHEMA,
        "type": "step",
        "local_sequence": sequence,
        "event_id": event_id,
        "kind": "wake" if sequence > 1 else "material",
        "session_revision": revision,
        "neural_state_sha256": f"{sequence:064x}",
        "parameter_epoch": 0,
        "completed_reads": 1,
        "sleep_requested": False,
        "result_status": "actor_partial" if sequence > 1 else "read_complete",
        "timestamp": f"2026-12-23T00:00:0{sequence}.000Z",
    }


def _ready_payload(workspace: Path, instance_id: str = "fake-resident") -> dict:
    return {
        "schema": resident.PROTOCOL_SCHEMA,
        "type": "ready",
        "instance_id": instance_id,
        "workspace": str(workspace),
        "identity": {
            "real_ling": False,
            "synthetic_fixture": True,
            "fixture": "tests.fake.agent_fixture",
        },
        "real_ling": False,
        "synthetic_fixture": True,
        "runtime": {
            "python": "3.12.10",
            "torch": "test",
            "device": "cpu",
            "allow_gpu": False,
        },
        "state": {
            "local_sequence": 0,
            "session_revision": 0,
            "neural_state_sha256": "0" * 64,
            "parameter_epoch": 0,
            "completed_reads": 0,
        },
        "bootstrap_injected": False,
        "journal_path": resident.JOURNAL_FILENAME,
        "timestamp": "2026-12-23T00:00:00.000Z",
    }


def _write_fake_child(tmp_path: Path) -> Path:
    script = tmp_path / "fake_resident_child.py"
    source = r'''
import argparse, json, pathlib, sys, time

parser = argparse.ArgumentParser()
parser.add_argument("--mode", required=True)
parser.add_argument("--workspace", required=True)
parser.add_argument("--stop-file", required=True)
args = parser.parse_args()
workspace = pathlib.Path(args.workspace)
ready = {
    "schema": "vibelution-dawn-resident-protocol-v1",
    "type": "ready",
    "instance_id": "fake-resident",
    "workspace": str(workspace),
    "identity": {
        "real_ling": False,
        "synthetic_fixture": True,
        "fixture": "tests.fake.agent_fixture",
    },
    "real_ling": False,
    "synthetic_fixture": True,
    "runtime": {
        "python": "3.12.10",
        "torch": "test",
        "device": "cpu",
        "allow_gpu": False,
    },
    "state": {
        "local_sequence": 0,
        "session_revision": 0,
        "neural_state_sha256": "0" * 64,
        "parameter_epoch": 0,
        "completed_reads": 0,
    },
    "bootstrap_injected": False,
    "journal_path": "resident-journal.jsonl",
    "timestamp": "2026-12-23T00:00:00.000Z",
}

if args.mode == "ready-hang":
    print(json.dumps(ready), flush=True)
    time.sleep(60)
elif args.mode == "malformed":
    print("not-json", flush=True)
elif args.mode == "oversized":
    print("{" + ("x" * 20000) + "}", flush=True)
    time.sleep(60)
elif args.mode == "exit7":
    print("boom from fake child", file=sys.stderr, flush=True)
    sys.exit(7)
else:
    raise SystemExit(9)
'''
    script.write_text(source, encoding="utf-8")
    return script


def _bind_fake_child(
    monkeypatch: pytest.MonkeyPatch,
    supervisor: resident.DawnResidentSupervisor,
    script: Path,
    mode: str,
) -> None:
    def build(plan: resident._ChildLaunchPlan) -> list[str]:
        return [
            sys.executable,
            "-I",
            "-B",
            "-X",
            "utf8",
            str(script),
            "--mode",
            mode,
            "--workspace",
            str(plan.workspace),
            "--stop-file",
            str(plan.stop_file),
        ]

    monkeypatch.setattr(supervisor, "_build_child_command", build)


@REAL_DAWN_SKIP
def test_real_fixture_continuous_resume_cancel_and_journal_recovery(tmp_path: Path):
    workspace = tmp_path / "resident"
    supervisor = resident.DawnResidentSupervisor(
        dawn_root=DAWN_ROOT,
        python_executable=DAWN_PYTHON,
        default_idle_timeout=30.0,
        default_total_timeout=120.0,
    )
    observed_steps: list[dict] = []
    observed_batches: list[list[int]] = []

    first = supervisor.run(
        workspace,
        instance_id="r4-real-continuity",
        max_events=4,
        actor_segment_tokens=2,
        on_step=observed_steps.append,
        on_batch=lambda batch: observed_batches.append(
            [item["local_sequence"] for item in batch]
        ),
        batch_size=2,
    )

    assert first.status == "max_events"
    assert first.returncode == 0
    assert first.ready is not None
    assert first.ready["real_ling"] is False
    assert first.ready["synthetic_fixture"] is True
    assert first.ready["identity"]["real_ling"] is False
    assert first.ready["identity"]["synthetic_fixture"] is True
    assert first.ready["runtime"]["device"] == "cpu"
    assert first.ready["runtime"]["allow_gpu"] is False
    assert first.ready["bootstrap_injected"] is True
    assert len(first.steps) == 4
    assert [item["local_sequence"] for item in first.steps] == [1, 2, 3, 4]
    assert [item["event_id"] for item in first.steps] == [
        item["event_id"] for item in observed_steps
    ]
    assert observed_batches == [[1, 2], [3, 4]]
    revisions = [item["session_revision"] for item in first.steps]
    assert revisions == sorted(set(revisions))
    assert first.steps[0]["event_id"] == resident.BOOTSTRAP_EVENT_ID
    assert first.steps[0]["kind"] == "material"
    assert first.steps[0]["result_status"] == "read_complete"
    assert all(
        item["kind"] == "wake"
        and item["event_id"].startswith("continue/")
        and item["result_status"] == "actor_partial"
        and item["sleep_requested"] is False
        for item in first.steps[1:]
    )

    journal_path = workspace / resident.JOURNAL_FILENAME
    initial_records = _read_journal(journal_path)
    assert len(initial_records) == 4
    assert [item["event_id"] for item in initial_records] == [
        item["event_id"] for item in first.steps
    ]

    # The second process reopens the exact committed state.  Cancel it after
    # its first newly committed step to leave a durable, recoverable prefix.
    cancel_event = threading.Event()
    reopened_ready: dict | None = None
    cancelled_steps: list[dict] = []
    cancel_started = time.monotonic()
    with pytest.raises(resident.DawnResidentCancelled) as captured:
        with supervisor.start(
            workspace,
            instance_id="r4-real-continuity",
            max_events=5,
            actor_segment_tokens=2,
            cancel_event=cancel_event,
        ) as session:
            for event in session:
                if event["type"] == "ready":
                    reopened_ready = event
                elif event["type"] == "step":
                    cancelled_steps.append(event)
                    cancel_event.set()
    cancel_elapsed = time.monotonic() - cancel_started
    cancelled = captured.value
    assert reopened_ready is not None
    assert reopened_ready["bootstrap_injected"] is False
    assert reopened_ready["state"]["local_sequence"] == 4
    assert reopened_ready["state"]["session_revision"] == initial_records[-1]["session_revision"]
    assert (
        reopened_ready["state"]["neural_state_sha256"]
        == initial_records[-1]["neural_state_sha256"]
    )
    assert len(cancelled_steps) == 1
    assert cancelled_steps[0]["local_sequence"] == 5
    assert cancelled.reaped is True
    assert cancelled.pid > 0
    assert cancel_elapsed < 30.0

    prefix_after_cancel = _read_journal(journal_path)
    assert len(prefix_after_cancel) >= 5
    scan = resident.scan_resident_journal(journal_path)
    assert scan.count == len(prefix_after_cancel)
    assert scan.truncated_bytes == 0
    prefix_count = len(prefix_after_cancel)

    resumed = supervisor.run(
        workspace,
        instance_id="r4-real-continuity",
        max_events=2,
        actor_segment_tokens=2,
    )
    assert resumed.status == "max_events"
    assert resumed.returncode == 0
    assert resumed.ready is not None
    assert resumed.ready["bootstrap_injected"] is False
    assert resumed.ready["state"]["local_sequence"] == prefix_count
    assert (
        resumed.ready["state"]["session_revision"]
        == prefix_after_cancel[-1]["session_revision"]
    )
    assert (
        resumed.ready["state"]["neural_state_sha256"]
        == prefix_after_cancel[-1]["neural_state_sha256"]
    )
    assert [item["local_sequence"] for item in resumed.steps] == [
        prefix_count + 1,
        prefix_count + 2,
    ]
    final_records = _read_journal(journal_path)
    assert len(final_records) == prefix_count + 2
    assert final_records[:prefix_count] == prefix_after_cancel
    assert len({item["event_id"] for item in final_records}) == len(final_records)
    assert resumed.journal_sequence == len(final_records)


@REAL_DAWN_SKIP
def test_real_fixture_sleep_request_boundary_waits_without_revision_progress(
    tmp_path: Path,
):
    workspace = tmp_path / "sleep-resident"
    supervisor = resident.DawnResidentSupervisor(
        dawn_root=DAWN_ROOT,
        python_executable=DAWN_PYTHON,
        default_idle_timeout=30.0,
        default_total_timeout=120.0,
    )

    # This longer real bootstrap deterministically reaches Dawn's own DEFER
    # sleep boundary on the CPU fixture.  No fake runtime or model is used.
    first = supervisor.run(
        workspace,
        instance_id="r4-real-sleep",
        max_events=10,
        actor_segment_tokens=2,
        bootstrap_text=BOOTSTRAP_TAIL,
    )
    assert first.status == "sleep_blocked"
    assert first.returncode == 0
    assert len(first.steps) == 2
    assert [item["result_status"] for item in first.steps] == [
        "read_complete",
        "DEFER",
    ]
    assert first.steps[-1]["sleep_requested"] is True
    assert first.sleep_request is not None
    assert first.sleep_request["resumed"] is False
    assert first.sleep_request["waiting"] is True
    assert first.sleep_request["state"]["session_revision"] == first.steps[-1][
        "session_revision"
    ]
    request = first.sleep_request["requests"][0]
    assert request["activity"] == "sleep"
    assert request["resolution"] is None
    journal_path = workspace / resident.JOURNAL_FILENAME
    journal_after_first = journal_path.read_bytes()
    first_records = _read_journal(journal_path)
    assert len(first_records) == 2
    assert first_records[-1]["sleep_requested"] is True

    second = supervisor.run(
        workspace,
        instance_id="r4-real-sleep",
        max_events=10,
        actor_segment_tokens=2,
        bootstrap_text="ignored because the workspace already exists",
    )
    assert second.status == "sleep_blocked"
    assert second.returncode == 0
    assert second.steps == ()
    assert second.ready is not None
    assert second.ready["bootstrap_injected"] is False
    assert second.sleep_request is not None
    assert second.sleep_request["resumed"] is True
    assert second.sleep_request["waiting"] is True
    assert second.journal_sequence == first.journal_sequence
    assert second.session_revision == first.session_revision
    assert second.sleep_request["state"]["session_revision"] == first.session_revision
    assert journal_path.read_bytes() == journal_after_first


def test_journal_partial_tail_recovery_and_single_writer_process_lock(
    tmp_path: Path,
):
    workspace = tmp_path / "journal-workspace"
    workspace.mkdir()
    journal_path = workspace / resident.JOURNAL_FILENAME
    lock_path = workspace / resident.JOURNAL_LOCK_FILENAME

    with resident.DawnResidentWorkspaceLock(lock_path):
        with pytest.raises(resident.DawnResidentWorkspaceBusy):
            with resident.DawnResidentWorkspaceLock(lock_path):
                pass
        with resident.DawnResidentJournal.open(journal_path) as journal:
            journal.append_step(
                event_id="bootstrap",
                kind="material",
                session_revision=2,
                neural_state_sha256="a" * 64,
                parameter_epoch=0,
                completed_reads=1,
                sleep_requested=False,
                result_status="read_complete",
            )
            journal.append_step(
                event_id="continue/one",
                kind="wake",
                session_revision=4,
                neural_state_sha256="b" * 64,
                parameter_epoch=0,
                completed_reads=1,
                sleep_requested=False,
                result_status="actor_partial",
            )

        with journal_path.open("ab") as handle:
            handle.write(b'{"local_sequence":3,"event_id":"half-written"')
        recovered = resident.scan_resident_journal(journal_path)
        assert recovered.count == 2
        assert recovered.truncated_bytes > 0
        assert journal_path.read_bytes().endswith(b"\n")

        checker = (
            "import sys\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
            "from core.web.services.research_dawn_resident import "
            "DawnResidentWorkspaceBusy, DawnResidentWorkspaceLock\n"
            "try:\n"
            f"    with DawnResidentWorkspaceLock(Path({str(lock_path)!r})):\n"
            "        raise SystemExit(0)\n"
            "except DawnResidentWorkspaceBusy:\n"
            "    raise SystemExit(42)\n"
        )
        attempted = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", "-c", checker],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert attempted.returncode == 42

        with resident.DawnResidentJournal.open(journal_path) as journal:
            assert journal.next_sequence == 3
            journal.append_step(
                event_id="continue/two",
                kind="wake",
                session_revision=5,
                neural_state_sha256="c" * 64,
                parameter_epoch=0,
                completed_reads=1,
                sleep_requested=False,
                result_status="actor_partial",
            )

    records = _read_journal(journal_path)
    assert [item["local_sequence"] for item in records] == [1, 2, 3]

    corrupt_path = tmp_path / "corrupt-interior.jsonl"
    lines = journal_path.read_bytes().splitlines(keepends=True)
    corrupt_path.write_bytes(lines[0] + b"{broken}\n" + lines[2])
    before = corrupt_path.read_bytes()
    with pytest.raises(resident.DawnResidentJournalError):
        resident.scan_resident_journal(corrupt_path)
    assert corrupt_path.read_bytes() == before


def test_protocol_validator_and_command_keep_cpu_fixture_identity(tmp_path: Path):
    workspace = tmp_path / "protocol-workspace"
    validator = resident.ResidentProtocolValidator()
    ready = _ready_payload(workspace)
    validator.accept(ready)
    step = _sample_record(1, 2, "continue/one")
    validator.accept(step)

    duplicate_sequence = _sample_record(1, 3, "continue/two")
    with pytest.raises(resident.DawnResidentProtocolError):
        validator.accept(duplicate_sequence)
    same_revision = _sample_record(2, 2, "continue/two")
    with pytest.raises(resident.DawnResidentProtocolError):
        validator.accept(same_revision)

    forged_ling = _ready_payload(workspace)
    forged_ling["real_ling"] = True
    with pytest.raises(resident.DawnResidentProtocolError):
        resident.ResidentProtocolValidator().accept(forged_ling)
    forged_gpu = _ready_payload(workspace)
    forged_gpu["runtime"]["allow_gpu"] = True
    with pytest.raises(resident.DawnResidentProtocolError):
        resident.ResidentProtocolValidator().accept(forged_gpu)

    dawn, python_executable = _make_fake_dawn(tmp_path)
    supervisor = resident.DawnResidentSupervisor(
        dawn_root=dawn,
        python_executable=python_executable,
    )
    plan = resident._ChildLaunchPlan(
        dawn_root=dawn,
        python_executable=python_executable,
        workspace=workspace,
        instance_id="protocol-check",
        max_events=None,
        actor_segment_tokens=8,
        bootstrap_text=resident.BOOTSTRAP_TEXT,
        stop_file=workspace / resident.STOP_FILENAME,
    )
    command = supervisor._build_child_command(plan)
    assert command[0] == str(python_executable)
    assert command[1:5] == ["-I", "-B", "-X", "utf8"]
    assert Path(command[5]) == Path(resident.__file__).resolve()
    parser_args = resident._parse_cli(
        [
            "--dawn-root",
            str(dawn),
            "--workspace",
            str(workspace),
            "--instance-id",
            "parser-check",
        ]
    )
    assert parser_args.max_events is None


def test_invalid_workspace_paths_and_reparse_points_are_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    dawn, _ = _make_fake_dawn(tmp_path)
    inside_dawn = dawn / "resident-workspace"
    with pytest.raises(resident.DawnResidentValidationError):
        resident.validate_resident_workspace(inside_dawn, dawn, create=True)
    assert not inside_dawn.exists()

    traversal = tmp_path / "safe" / ".." / "traversal"
    with pytest.raises(resident.DawnResidentValidationError):
        resident.validate_resident_workspace(traversal, dawn, create=True)

    allowed_root = tmp_path / "allowed-root"
    with pytest.raises(resident.DawnResidentValidationError):
        resident.validate_resident_workspace(
            tmp_path / "outside-root",
            dawn,
            workspace_root=allowed_root,
            create=True,
        )

    target = tmp_path / "target"
    target.mkdir()
    linked = tmp_path / "linked-workspace"
    created_link = False
    try:
        os.symlink(target, linked, target_is_directory=True)
        created_link = True
    except OSError:
        created_link = False
    if created_link:
        with pytest.raises(resident.DawnResidentValidationError):
            resident.validate_resident_workspace(linked, dawn, create=True)
    else:
        simulated_link = tmp_path / "simulated-link-workspace"
        simulated_link.mkdir()
        original_reparse = resident._is_reparse_point
        monkeypatch.setattr(
            resident,
            "_is_reparse_point",
            lambda path: path == simulated_link or original_reparse(path),
        )
        with pytest.raises(resident.DawnResidentValidationError):
            resident.validate_resident_workspace(simulated_link, dawn, create=True)

    simulated_junction = tmp_path / "junction-workspace"
    simulated_junction.mkdir()
    original_junction = resident._is_junction
    monkeypatch.setattr(
        resident,
        "_is_junction",
        lambda path: path == simulated_junction or original_junction(path),
    )
    with pytest.raises(resident.DawnResidentValidationError):
        resident.validate_resident_workspace(simulated_junction, dawn, create=True)

    valid_workspace = tmp_path / "contained-workspace"
    resident.validate_resident_workspace(valid_workspace, dawn, create=True)
    with pytest.raises(resident.DawnResidentValidationError):
        resident._validate_contained_file(
            tmp_path / "outside.stop", valid_workspace, label="stop_file"
        )
    archive = valid_workspace / "archive"
    archive.mkdir()
    monkeypatch.setattr(
        resident,
        "_is_junction",
        lambda path: path == archive or original_junction(path),
    )
    with pytest.raises(resident.DawnResidentValidationError):
        resident._validate_child_workspace_entries(valid_workspace)


def test_supervisor_rejects_malformed_oversized_protocol_and_bad_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    dawn, python_executable = _make_fake_dawn(tmp_path)
    script = _write_fake_child(tmp_path)
    supervisor = resident.DawnResidentSupervisor(
        dawn_root=dawn,
        python_executable=python_executable,
        default_idle_timeout=5.0,
        default_total_timeout=10.0,
    )

    _bind_fake_child(monkeypatch, supervisor, script, "malformed")
    with pytest.raises(resident.DawnResidentProtocolError) as malformed:
        supervisor.run(tmp_path / "malformed-ws")
    assert malformed.value.reaped is True
    assert "invalid JSON" in str(malformed.value)

    _bind_fake_child(monkeypatch, supervisor, script, "oversized")
    with pytest.raises(resident.DawnResidentProtocolError) as oversized:
        supervisor.run(tmp_path / "oversized-ws")
    assert oversized.value.reaped is True
    assert "line length limit" in str(oversized.value)

    _bind_fake_child(monkeypatch, supervisor, script, "exit7")
    with pytest.raises(resident.DawnResidentProcessError) as failed:
        supervisor.run(tmp_path / "exit-ws")
    assert failed.value.returncode == 7
    assert failed.value.reaped is True
    assert "code 7" in str(failed.value)
    assert "boom from fake child" in str(failed.value)
    assert len(str(failed.value)) < resident.MAX_ERROR_DETAIL + 1000


def test_supervisor_idle_total_timeout_stop_marker_and_terminate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    dawn, python_executable = _make_fake_dawn(tmp_path)
    script = _write_fake_child(tmp_path)
    supervisor = resident.DawnResidentSupervisor(
        dawn_root=dawn,
        python_executable=python_executable,
    )
    _bind_fake_child(monkeypatch, supervisor, script, "ready-hang")

    started = time.monotonic()
    with pytest.raises(resident.DawnResidentTimeout) as idle:
        supervisor.run(
            tmp_path / "idle-ws",
            idle_timeout=0.35,
            total_timeout=5.0,
        )
    assert idle.value.kind == "idle"
    assert idle.value.reaped is True
    assert time.monotonic() - started < 4.0

    with pytest.raises(resident.DawnResidentTimeout) as total:
        supervisor.run(
            tmp_path / "total-ws",
            idle_timeout=5.0,
            total_timeout=0.45,
        )
    assert total.value.kind == "total"
    assert total.value.reaped is True

    session = supervisor.start(tmp_path / "marker-ws")
    assert next(session)["type"] == "ready"
    session.stop_file.parent.mkdir(parents=True, exist_ok=True)
    session.stop_file.write_text("stop", encoding="utf-8")
    marker_result = session.wait()
    assert marker_result.status == "stopped_by_marker"
    assert marker_result.returncode is not None
    assert session.finished is True

    session = supervisor.start(tmp_path / "terminate-ws")
    assert next(session)["type"] == "ready"
    assert supervisor.terminate() is True
    terminated_result = session.wait()
    assert terminated_result.status == "terminated"
    assert terminated_result.returncode is not None
    assert supervisor.terminate() is False


@REAL_DAWN_SKIP
def test_second_real_child_cannot_write_a_locked_workspace(tmp_path: Path):
    workspace = tmp_path / "locked-workspace"
    resident.validate_resident_workspace(workspace, DAWN_ROOT, create=True)
    lock_path = workspace / resident.JOURNAL_LOCK_FILENAME
    supervisor = resident.DawnResidentSupervisor(
        dawn_root=DAWN_ROOT,
        python_executable=DAWN_PYTHON,
        default_idle_timeout=10.0,
        default_total_timeout=15.0,
    )
    with resident.DawnResidentWorkspaceLock(lock_path):
        with pytest.raises(resident.DawnResidentWorkspaceBusy):
            supervisor.run(workspace, instance_id="r4-lock", max_events=1)
