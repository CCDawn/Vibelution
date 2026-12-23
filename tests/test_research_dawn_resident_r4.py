"""Resident Dawn CPU fixture runner, durable journal, and supervisor tests."""

from __future__ import annotations

import hashlib
import json
import os
import stat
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
    (dawn / "dawn_core").mkdir(parents=True, exist_ok=True)
    (dawn / "scripts").mkdir(exist_ok=True)
    (dawn / "dawn_core" / "persistent_runtime.py").write_text("", encoding="utf-8")
    (dawn / "scripts" / "train_persistent_runtime.py").write_text("", encoding="utf-8")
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
    for item in records:
        for name in (
            "local_sequence",
            "applied_step_revision",
            "session_revision",
            "neural_head_revision",
            "previous_neural_head_revision",
            "parameter_epoch",
            "completed_reads",
        ):
            assert type(item[name]) is int
        for name in ("recovery_step", "neural_advanced", "sleep_requested"):
            assert type(item[name]) is bool
    assert len({item["event_id"] for item in records}) == len(records)
    revisions = [item["neural_head_revision"] for item in records]
    assert revisions == sorted(revisions)
    return records


def _sample_record(
    sequence: int,
    revision: int,
    event_id: str,
    *,
    previous_revision: int | None = None,
) -> dict:
    if previous_revision is None:
        previous_revision = 0 if sequence == 1 else revision - 1
    advanced = revision > previous_revision
    operation = "local-harness/" + hashlib.sha256(event_id.encode("utf-8")).hexdigest()
    return {
        "schema": resident.PROTOCOL_SCHEMA,
        "type": "step",
        "local_sequence": sequence,
        "event_id": event_id,
        "kind": "wake" if sequence > 1 else "material",
        "session_revision": revision,
        "neural_head_revision": revision,
        "applied_step_revision": sequence,
        "previous_neural_head_revision": previous_revision,
        "recovery_step": not advanced,
        "neural_advanced": advanced,
        "session_operation": operation,
        "dawn_receipt_sha256": hashlib.sha256(
            ("receipt-" + str(sequence)).encode("utf-8")
        ).hexdigest(),
        "neural_state_sha256": hashlib.sha256(
            ("digest-" + str(sequence)).encode("utf-8")
        ).hexdigest(),
        "parameter_epoch": 0,
        "completed_reads": 1,
        "sleep_requested": False,
        "result_status": "actor_partial" if sequence > 1 else "read_complete",
        "timestamp": "2026-12-23T00:00:00.000Z",
    }


def _ready_payload(
    workspace: Path,
    instance_id: str = "fake-resident",
    *,
    max_events: int | None = None,
    actor_segment_tokens: int = 8,
) -> dict:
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
            "applied_step_revision": 0,
            "session_revision": 0,
            "neural_head_revision": 0,
            "neural_state_sha256": "0" * 64,
            "parameter_epoch": 0,
            "completed_reads": 0,
        },
        "bootstrap_injected": False,
        "journal_path": resident.JOURNAL_FILENAME,
        "journal_recovered_bytes": 0,
        "journal_recovered_record": False,
        "max_events": max_events,
        "actor_segment_tokens": actor_segment_tokens,
        "timestamp": "2026-12-23T00:00:00.000Z",
    }


def _write_fake_child(tmp_path: Path) -> Path:
    script = tmp_path / "fake_resident_child.py"
    source = r'''
import argparse, hashlib, json, os, pathlib, sys, time

parser = argparse.ArgumentParser()
parser.add_argument("--mode", required=True)
parser.add_argument("--workspace", required=True)
parser.add_argument("--stop-file", required=True)
parser.add_argument("--instance-id", default="vibelution-dawn-resident")
parser.add_argument("--max-events", type=int, default=None)
parser.add_argument("--actor-segment-tokens", type=int, default=8)
args = parser.parse_args()
workspace = pathlib.Path(args.workspace)
stop_file = pathlib.Path(args.stop_file)
SCHEMA = "vibelution-dawn-resident-protocol-v1"

state = {
    "local_sequence": 0,
    "applied_step_revision": 0,
    "session_revision": 0,
    "neural_head_revision": 0,
    "neural_state_sha256": "0" * 64,
    "parameter_epoch": 0,
    "completed_reads": 0,
}

def ready_payload(**overrides):
    payload = {
        "schema": SCHEMA,
        "type": "ready",
        "instance_id": args.instance_id,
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
        "state": dict(state),
        "bootstrap_injected": False,
        "journal_path": "resident-journal.jsonl",
        "journal_recovered_bytes": 0,
        "journal_recovered_record": False,
        "max_events": args.max_events,
        "actor_segment_tokens": args.actor_segment_tokens,
        "timestamp": "2026-12-23T00:00:00.000Z",
    }
    payload.update(overrides)
    return payload

def emit(payload):
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()

def emit_stopped(reason):
    emit({
        "schema": SCHEMA,
        "type": "stopped",
        "reason": reason,
        "state": dict(state),
        "timestamp": "2026-12-23T00:00:00.000Z",
    })

def next_step():
    sequence = state["local_sequence"] + 1
    previous = state["neural_head_revision"]
    revision = previous + 1
    event_id = "continue/fake-%d" % sequence
    operation = "local-harness/" + hashlib.sha256(event_id.encode("utf-8")).hexdigest()
    digest = hashlib.sha256(("state-%d" % sequence).encode("utf-8")).hexdigest()
    receipt_sha = hashlib.sha256(("receipt-%d" % sequence).encode("utf-8")).hexdigest()
    payload = {
        "schema": SCHEMA,
        "type": "step",
        "local_sequence": sequence,
        "applied_step_revision": sequence,
        "event_id": event_id,
        "kind": "material" if sequence == 1 else "wake",
        "session_revision": revision,
        "neural_head_revision": revision,
        "previous_neural_head_revision": previous,
        "recovery_step": False,
        "neural_advanced": True,
        "session_operation": operation,
        "dawn_receipt_sha256": receipt_sha,
        "neural_state_sha256": digest,
        "parameter_epoch": 0,
        "completed_reads": 1,
        "sleep_requested": False,
        "result_status": "read_complete" if sequence == 1 else "actor_partial",
        "timestamp": "2026-12-23T00:00:00.000Z",
    }
    state.update({
        "local_sequence": sequence,
        "applied_step_revision": sequence,
        "session_revision": revision,
        "neural_head_revision": revision,
        "neural_state_sha256": digest,
        "parameter_epoch": 0,
        "completed_reads": 1,
    })
    return payload

mode = args.mode
if mode == "malformed":
    sys.stdout.write("not-json\n")
    sys.stdout.flush()
elif mode == "oversized":
    sys.stdout.write("{" + ("x" * 20000) + "}\n")
    sys.stdout.flush()
    time.sleep(60)
elif mode == "oversized-multibyte":
    raw = (json.dumps({"schema": SCHEMA, "type": "ready", "pad": "\u6c49" * 6000}, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()
elif mode == "duplicate-key":
    sys.stdout.write("{\"schema\":\"" + SCHEMA + "\",\"type\":\"ready\",\"type\":\"ready\"}\n")
    sys.stdout.flush()
elif mode == "bad-type":
    emit(ready_payload(state={
        "local_sequence": True,
        "applied_step_revision": True,
        "session_revision": 0,
        "neural_head_revision": 0,
        "neural_state_sha256": "0" * 64,
        "parameter_epoch": 0,
        "completed_reads": 0,
    }))
elif mode == "wrong-ready-instance":
    emit(ready_payload(instance_id="another-instance"))
elif mode == "wrong-ready-workspace":
    emit(ready_payload(workspace=str(workspace / "elsewhere")))
elif mode == "wrong-ready-maxevents":
    emit(ready_payload(max_events=99 if args.max_events != 99 else 98))
elif mode == "wrong-ready-actor":
    emit(ready_payload(actor_segment_tokens=args.actor_segment_tokens + 1))
elif mode == "ready-hang":
    emit(ready_payload())
    time.sleep(60)
elif mode == "ready-then-exit":
    emit(ready_payload())
    emit_stopped("stop_file")
elif mode == "env-check":
    if os.environ.get("VIBELUTION_TEST_SECRET") is not None:
        raise SystemExit(23)
    emit(ready_payload())
    emit_stopped("stop_file")
elif mode == "extra-after-stopped":
    emit(ready_payload())
    emit_stopped("stop_file")
    sys.stdout.write("not-json-after-stopped\n")
    sys.stdout.flush()
elif mode == "extra-valid-after-stopped":
    emit(ready_payload())
    emit_stopped("stop_file")
    emit(next_step())
elif mode == "steady-steps":
    emit(ready_payload())
    limit = args.max_events if args.max_events is not None else 100000
    for _ in range(limit):
        emit(next_step())
    emit_stopped("max_events" if args.max_events is not None else "stop_file")
elif mode == "slow-steps":
    emit(ready_payload())
    limit = args.max_events if args.max_events is not None else 100000
    for _ in range(limit):
        emit(next_step())
        time.sleep(0.05)
    emit_stopped("max_events" if args.max_events is not None else "stop_file")
elif mode == "stop-file-watcher":
    emit(ready_payload())
    while not stop_file.exists():
        time.sleep(0.02)
    emit_stopped("stop_file")
elif mode == "exit7":
    sys.stderr.write("boom from fake child\n")
    sys.stderr.flush()
    raise SystemExit(7)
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
        command = [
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
            "--instance-id",
            plan.instance_id,
            "--actor-segment-tokens",
            str(plan.actor_segment_tokens),
        ]
        if plan.max_events is not None:
            command.extend(["--max-events", str(plan.max_events)])
        return command

    monkeypatch.setattr(supervisor, "_build_child_command", build)


def _seed_journal(workspace: Path, entries: list[dict]) -> None:
    workspace.mkdir(parents=True, exist_ok=True)
    lock = resident.DawnResidentWorkspaceLock(workspace / resident.JOURNAL_LOCK_FILENAME)
    with lock, resident.DawnResidentJournal.open(
        workspace / resident.JOURNAL_FILENAME, recovery_lock=lock
    ) as journal:
        for entry in entries:
            journal.append_step(**entry)


def _journal_entry(
    sequence: int,
    revision: int,
    previous_revision: int,
    *,
    event_id: str | None = None,
    kind: str | None = None,
    status: str | None = None,
    digest: str | None = None,
    completed_reads: int = 1,
    sleep_requested: bool = False,
    operation: str | None = None,
    receipt_sha: str | None = None,
) -> dict:
    event_id = event_id or f"event-{sequence}"
    return {
        "event_id": event_id,
        "kind": kind or ("material" if sequence == 1 else "wake"),
        "session_revision": revision,
        "neural_state_sha256": digest or hashlib.sha256(
            f"digest-{revision}".encode()
        ).hexdigest(),
        "parameter_epoch": 0,
        "completed_reads": completed_reads,
        "sleep_requested": sleep_requested,
        "result_status": status or ("read_complete" if sequence == 1 else "actor_partial"),
        "previous_neural_head_revision": previous_revision,
        "session_operation": operation
        or ("local-harness/" + hashlib.sha256(event_id.encode("utf-8")).hexdigest()),
        "dawn_receipt_sha256": receipt_sha or hashlib.sha256(
            f"receipt-{sequence}".encode()
        ).hexdigest(),
    }


def _wait_until(predicate, *, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def _prepare_owned_workspace(tmp_path: Path, name: str, dawn: Path) -> Path:
    workspace = tmp_path / name
    resident.validate_resident_workspace(workspace, dawn, create=True)
    lock = resident.DawnResidentWorkspaceLock(
        workspace / resident.SUPERVISOR_LOCK_FILENAME
    )
    with lock:
        resident._ensure_owned_workspace(workspace, lock)
    return workspace


def _fake_supervisor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    *,
    idle_timeout: float = 10.0,
    total_timeout: float = 30.0,
) -> tuple[resident.DawnResidentSupervisor, Path]:
    dawn, python_executable = _make_fake_dawn(tmp_path)
    script = _write_fake_child(tmp_path)
    supervisor = resident.DawnResidentSupervisor(
        dawn_root=dawn,
        python_executable=python_executable,
        default_idle_timeout=idle_timeout,
        default_total_timeout=total_timeout,
    )
    _bind_fake_child(monkeypatch, supervisor, script, mode)
    return supervisor, dawn


def _authority_fixture(
    specs: list[dict],
    *,
    active: bool = False,
) -> tuple[list[dict], resident._DawnAuthority]:
    entries = [_journal_entry(**spec) for spec in specs]
    rows: list[dict] = []
    committed: list[tuple[dict, dict, str]] = []
    neural_rows: dict[int, tuple[str, int]] = {0: ("0" * 64, 0)}
    read_boundaries: dict[str, int] = {}
    covered_boundaries: list[int] = []
    cursor_operations: dict[str, dict] = {}
    for index, entry in enumerate(entries):
        receipt = {
            "event_id": entry["event_id"],
            "kind": entry["kind"],
            "session_operation": entry["session_operation"],
            "result": {"status": entry["result_status"]},
        }
        if entry["sleep_requested"]:
            receipt["sleep_requested"] = True
        receipt_raw = json.dumps(
            receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        receipt_sha = hashlib.sha256(receipt_raw.encode("utf-8")).hexdigest()
        entry["dawn_receipt_sha256"] = receipt_sha
        row = {
            "sequence": index + 1,
            "event_id": entry["event_id"],
            "kind": entry["kind"],
            "started_at": 1.0,
            "receipt": receipt_raw,
        }
        rows.append(row)
        committed.append((row, receipt, receipt_sha))
        neural_rows[entry["session_revision"]] = (
            entry["neural_state_sha256"],
            entry["parameter_epoch"],
        )
        if entry["kind"] == "material":
            read_event_id = f"source-event-{index + 1}"
            read_boundaries[read_event_id] = entry["session_revision"]
            covered_boundaries.append(entry["session_revision"])
            cursor_operations[entry["session_operation"]] = {
                "complete": True,
                "event_id": read_event_id,
            }
    if active:
        rows.append(
            {
                "sequence": len(rows) + 1,
                "event_id": "continue/active",
                "kind": "wake",
                "started_at": 2.0,
                "receipt": None,
            }
        )
    head_revision = entries[-1]["session_revision"] if entries else 0
    head_digest, head_epoch = neural_rows[head_revision]
    authority = resident._DawnAuthority(
        all_rows=tuple(rows),
        committed=tuple(committed),
        active=active,
        head_revision=head_revision,
        head_state_digest=head_digest,
        head_parameter_epoch=head_epoch,
        neural_rows=neural_rows,
        read_boundaries=read_boundaries,
        view_start_revisions={},
        covered_boundaries=tuple(sorted(set(covered_boundaries))),
        cursor_operations=cursor_operations,
    )
    return entries, authority


def _seed_journal_records(workspace: Path, entries: list[dict]) -> Path:
    _seed_journal(
        workspace,
        [
            {
                key: value
                for key, value in entry.items()
                if key != "local_sequence"
            }
            for entry in entries
        ],
    )
    return workspace / resident.JOURNAL_FILENAME


@REAL_DAWN_SKIP
def test_real_fixture_continuous_restart_replays_sequence_without_new_material(
    tmp_path: Path,
):
    workspace = tmp_path / "continuous-resident"
    supervisor = resident.DawnResidentSupervisor(
        dawn_root=DAWN_ROOT,
        python_executable=DAWN_PYTHON,
        default_idle_timeout=30.0,
        default_total_timeout=120.0,
    )
    observed: list[dict] = []
    batches: list[list[int]] = []

    first = supervisor.run(
        workspace,
        instance_id="r4-real-continuity",
        max_events=3,
        actor_segment_tokens=2,
        on_step=observed.append,
        on_batch=lambda batch: batches.append(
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
    assert [item["local_sequence"] for item in first.steps] == [1, 2, 3]
    assert batches == [[1, 2], [3]]
    assert [item["event_id"] for item in observed] == [
        item["event_id"] for item in first.steps
    ]
    assert first.steps[0]["event_id"] == resident.BOOTSTRAP_EVENT_ID
    assert first.steps[0]["kind"] == "material"
    assert all(item["kind"] == "wake" for item in first.steps[1:])
    revisions = [item["neural_head_revision"] for item in first.steps]
    assert revisions == sorted(set(revisions))
    assert first.recovery_step_count == 0
    assert first.applied_step_revision == 3

    journal_path = workspace / resident.JOURNAL_FILENAME
    initial_bytes = journal_path.read_bytes()
    initial_records = _read_journal(journal_path)
    assert [item["event_id"] for item in initial_records] == [
        item["event_id"] for item in first.steps
    ]
    assert resident.read_resident_applied_watermark(workspace) == 3

    first_page = resident.read_resident_journal_page(
        workspace, after_sequence=0, limit=2
    )
    assert [item["local_sequence"] for item in first_page.records] == [1, 2]
    assert first_page.next_after_sequence == 2
    assert first_page.has_more is True
    assert first_page.total_records == 3

    resumed_observed: list[dict] = []
    resumed = supervisor.run(
        workspace,
        instance_id="r4-real-continuity",
        max_events=2,
        actor_segment_tokens=2,
        on_step=resumed_observed.append,
    )
    assert resumed.status == "max_events"
    assert resumed.ready is not None
    assert resumed.ready["bootstrap_injected"] is False
    assert resumed.ready["state"]["local_sequence"] == 3
    assert resumed.ready["state"]["applied_step_revision"] == 3
    assert resumed.ready["state"]["neural_head_revision"] == revisions[-1]
    assert resumed.ready["state"]["neural_state_sha256"] == initial_records[-1][
        "neural_state_sha256"
    ]
    assert [item["local_sequence"] for item in resumed.steps] == [4, 5]
    assert [item["event_id"] for item in resumed_observed] == [
        item["event_id"] for item in resumed.steps
    ]
    final_bytes = journal_path.read_bytes()
    assert final_bytes.startswith(initial_bytes)
    final_records = _read_journal(journal_path)
    assert [item["local_sequence"] for item in final_records] == [1, 2, 3, 4, 5]
    assert final_records[:3] == initial_records
    assert resident.read_resident_applied_watermark(workspace) == 5
    second_page = resident.read_resident_journal_page(
        workspace, after_sequence=3, limit=10
    )
    assert [item["local_sequence"] for item in second_page.records] == [4, 5]
    assert second_page.has_more is False


@REAL_DAWN_SKIP
def test_real_fixture_recovers_neural_commit_before_runtime_receipt(tmp_path: Path):
    workspace = tmp_path / "neural-ahead-resident"
    supervisor = resident.DawnResidentSupervisor(
        dawn_root=DAWN_ROOT,
        python_executable=DAWN_PYTHON,
        default_idle_timeout=30.0,
        default_total_timeout=120.0,
    )

    with pytest.raises(resident.DawnResidentProcessError):
        supervisor.run(
            workspace,
            instance_id="r4-real-neural-fault",
            max_events=1,
            actor_segment_tokens=2,
            fault_point="after_neural_before_runtime_commit",
        )
    journal_path = workspace / resident.JOURNAL_FILENAME
    assert resident.scan_resident_journal(journal_path).count == 0

    observed: list[dict] = []
    recovered = supervisor.run(
        workspace,
        instance_id="r4-real-neural-fault",
        max_events=2,
        actor_segment_tokens=2,
        on_step=observed.append,
    )

    assert recovered.status == "max_events"
    assert recovered.ready is not None
    ready_state = recovered.ready["state"]
    assert ready_state["local_sequence"] == 0
    assert ready_state["applied_step_revision"] == 0
    neural_head = ready_state["neural_head_revision"]
    assert neural_head > 0
    assert recovered.recovery_step_count == 1
    assert len(recovered.steps) == 2
    recovery_step = recovered.steps[0]
    assert recovery_step["local_sequence"] == 1
    assert recovery_step["applied_step_revision"] == 1
    assert recovery_step["neural_head_revision"] == neural_head
    assert recovery_step["previous_neural_head_revision"] == neural_head
    assert recovery_step["recovery_step"] is True
    assert recovery_step["neural_advanced"] is False
    assert recovery_step["result_status"] == "read_complete"
    assert observed[0] == recovery_step
    assert recovered.steps[1]["local_sequence"] == 2
    assert recovered.steps[1]["neural_head_revision"] > neural_head
    assert recovered.steps[1]["recovery_step"] is False
    assert _read_journal(journal_path)[0] == {
        key: value
        for key, value in recovery_step.items()
        if key in resident._JOURNAL_FIELDS
    }
    assert resident.read_resident_applied_watermark(workspace) == 2


@REAL_DAWN_SKIP
def test_real_fixture_reconciles_single_receipt_without_duplicate_callback(
    tmp_path: Path,
):
    workspace = tmp_path / "runtime-receipt-resident"
    supervisor = resident.DawnResidentSupervisor(
        dawn_root=DAWN_ROOT,
        python_executable=DAWN_PYTHON,
        default_idle_timeout=30.0,
        default_total_timeout=120.0,
    )

    with pytest.raises(resident.DawnResidentProcessError):
        supervisor.run(
            workspace,
            instance_id="r4-real-receipt-fault",
            max_events=1,
            actor_segment_tokens=2,
            fault_point="after_runtime_commit",
        )
    journal_path = workspace / resident.JOURNAL_FILENAME
    assert resident.scan_resident_journal(journal_path).count == 0

    delivered: list[dict] = []
    resumed = supervisor.run(
        workspace,
        instance_id="r4-real-receipt-fault",
        max_events=1,
        actor_segment_tokens=2,
        on_step=delivered.append,
    )
    assert resumed.status == "max_events"
    assert resumed.ready is not None
    assert resumed.ready["journal_recovered_record"] is True
    assert resumed.ready["state"]["local_sequence"] == 1
    assert resumed.ready["state"]["applied_step_revision"] == 1
    assert len(resumed.steps) == 1
    assert resumed.steps[0]["local_sequence"] == 2
    assert [item["event_id"] for item in delivered] == [
        resumed.steps[0]["event_id"]
    ]
    records = _read_journal(journal_path)
    assert [item["local_sequence"] for item in records] == [1, 2]
    assert records[0]["event_id"] == resident.BOOTSTRAP_EVENT_ID
    assert len({item["event_id"] for item in records}) == 2
    assert resident.read_resident_applied_watermark(workspace) == 2


@REAL_DAWN_SKIP
def test_real_fixture_sleep_boundary_waits_without_revision_progress(
    tmp_path: Path,
):
    workspace = tmp_path / "sleep-resident"
    supervisor = resident.DawnResidentSupervisor(
        dawn_root=DAWN_ROOT,
        python_executable=DAWN_PYTHON,
        default_idle_timeout=30.0,
        default_total_timeout=120.0,
    )
    first = supervisor.run(
        workspace,
        instance_id="r4-real-sleep",
        max_events=10,
        actor_segment_tokens=2,
        bootstrap_text=BOOTSTRAP_TAIL,
    )
    assert first.status == "sleep_blocked"
    assert first.returncode == 0
    assert [item["result_status"] for item in first.steps] == [
        "read_complete",
        "DEFER",
    ]
    assert first.steps[-1]["sleep_requested"] is True
    assert first.sleep_request is not None
    assert first.sleep_request["resumed"] is False
    assert first.sleep_request["waiting"] is True
    assert first.sleep_request["requests"][0]["resolution"] is None
    journal_path = workspace / resident.JOURNAL_FILENAME
    before_bytes = journal_path.read_bytes()
    assert len(_read_journal(journal_path)) == 2

    second = supervisor.run(
        workspace,
        instance_id="r4-real-sleep",
        max_events=10,
        actor_segment_tokens=2,
        bootstrap_text="ignored because the workspace already exists",
    )
    assert second.status == "sleep_blocked"
    assert second.steps == ()
    assert second.ready is not None
    assert second.ready["bootstrap_injected"] is False
    assert second.sleep_request is not None
    assert second.sleep_request["resumed"] is True
    assert second.sleep_request["waiting"] is True
    assert second.journal_sequence == first.journal_sequence
    assert second.session_revision == first.session_revision
    assert journal_path.read_bytes() == before_bytes


@REAL_DAWN_SKIP
def test_real_fixture_callback_failure_replays_durable_prefix(tmp_path: Path):
    workspace = tmp_path / "callback-replay-resident"
    supervisor = resident.DawnResidentSupervisor(
        dawn_root=DAWN_ROOT,
        python_executable=DAWN_PYTHON,
        default_idle_timeout=30.0,
        default_total_timeout=120.0,
    )

    class CallbackFailure(RuntimeError):
        pass

    def fail_on_second(event: dict) -> None:
        if event["local_sequence"] == 2:
            raise CallbackFailure("control-plane acknowledgement failed")

    with pytest.raises(CallbackFailure):
        supervisor.run(
            workspace,
            instance_id="r4-real-replay",
            max_events=4,
            actor_segment_tokens=2,
            on_step=fail_on_second,
        )
    assert resident.read_resident_applied_watermark(workspace) == 1

    durable = _read_journal(workspace / resident.JOURNAL_FILENAME)
    assert len(durable) >= 2
    replayed: list[int] = []
    after = resident.read_resident_applied_watermark(workspace)
    while True:
        page = resident.read_resident_journal_page(
            workspace, after_sequence=after, limit=2
        )
        replayed.extend(item["local_sequence"] for item in page.records)
        if page.records:
            after = page.next_after_sequence
            assert resident.mark_resident_applied(workspace, after) == after
        if not page.has_more:
            break
    assert replayed == list(range(2, len(durable) + 1))
    assert resident.read_resident_applied_watermark(workspace) == len(durable)

    continued = supervisor.run(
        workspace,
        instance_id="r4-real-replay",
        max_events=1,
        actor_segment_tokens=2,
    )
    assert continued.steps[0]["local_sequence"] == len(durable) + 1
    assert len(_read_journal(workspace / resident.JOURNAL_FILENAME)) == len(durable) + 1


def test_public_journal_scan_is_read_only_and_locked_open_trims_only_partial_tail(
    tmp_path: Path,
):
    workspace = tmp_path / "journal-workspace"
    workspace.mkdir()
    journal_path = workspace / resident.JOURNAL_FILENAME
    lock = resident.DawnResidentWorkspaceLock(workspace / resident.JOURNAL_LOCK_FILENAME)
    with lock, resident.DawnResidentJournal.open(
        journal_path, recovery_lock=lock
    ) as journal:
        journal.append_step(**_journal_entry(1, 2, 0))
        journal.append_step(**_journal_entry(2, 4, 2))

    partial = b'{"local_sequence":3,"event_id":"half-written"'
    with journal_path.open("ab") as handle:
        handle.write(partial)
    before = journal_path.read_bytes()
    public = resident.scan_resident_journal(journal_path)
    assert public.count == 2
    assert public.truncated_bytes == len(partial)
    assert journal_path.read_bytes() == before
    page = resident.read_resident_journal_page(workspace, after_sequence=0, limit=10)
    assert [item["local_sequence"] for item in page.records] == [1, 2]
    assert journal_path.read_bytes() == before

    with lock, resident.DawnResidentJournal.open(
        journal_path, recovery_lock=lock
    ) as journal:
        assert journal.truncated_bytes == len(partial)
        assert journal.count == 2
        assert journal_path.read_bytes() == before[:-len(partial)]
        journal.append_step(**_journal_entry(3, 5, 4))

    oversized_fragment = b"x" * 5000
    with journal_path.open("ab") as handle:
        handle.write(oversized_fragment)
    before = journal_path.read_bytes()
    assert resident.scan_resident_journal(journal_path).truncated_bytes == 5000
    assert journal_path.read_bytes() == before
    with lock, resident.DawnResidentJournal.open(
        journal_path, recovery_lock=lock
    ) as journal:
        assert journal.truncated_bytes == 5000
        assert journal.count == 3

    bad_complete_line = b'{"local_sequence":4,"event_id":"complete-but-bad"}\n'
    with journal_path.open("ab") as handle:
        handle.write(bad_complete_line)
    corrupted = journal_path.read_bytes()
    with pytest.raises(resident.DawnResidentJournalError):
        resident.scan_resident_journal(journal_path)
    assert journal_path.read_bytes() == corrupted
    with lock, pytest.raises(resident.DawnResidentJournalError):
        resident.DawnResidentJournal.open(journal_path, recovery_lock=lock)
    assert journal_path.read_bytes() == corrupted
    assert corrupted.endswith(bad_complete_line)


def test_single_writer_lock_is_process_wide_and_append_fsyncs(tmp_path: Path):
    workspace = tmp_path / "lock-workspace"
    workspace.mkdir()
    lock_path = workspace / resident.JOURNAL_LOCK_FILENAME
    journal_path = workspace / resident.JOURNAL_FILENAME
    with resident.DawnResidentWorkspaceLock(lock_path) as lock:
        with (
            pytest.raises(resident.DawnResidentWorkspaceBusy),
            resident.DawnResidentWorkspaceLock(lock_path),
        ):
            pass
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
        with resident.DawnResidentJournal.open(
            journal_path, recovery_lock=lock
        ) as journal:
            original_fsync = os.fsync
            fsync_calls: list[int] = []
            os.fsync = lambda fd: (fsync_calls.append(fd), original_fsync(fd))[1]
            try:
                journal.append_step(**_journal_entry(1, 2, 0))
            finally:
                os.fsync = original_fsync
            assert len(fsync_calls) == 1


def test_reconcile_rejects_equal_length_prefix_replacement(
    tmp_path: Path,
):
    specs = [
        {"sequence": 1, "revision": 2, "previous_revision": 0},
        {"sequence": 2, "revision": 4, "previous_revision": 2},
    ]
    entries, authority = _authority_fixture(specs)
    workspace = tmp_path / "replaced-prefix"
    journal_path = _seed_journal_records(workspace, entries)
    lines = journal_path.read_bytes().splitlines(keepends=True)
    first = resident._strict_json_loads(lines[0][:-1])
    first["result_status"] = "forged_complete"
    lines[0] = (
        json.dumps(first, ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\n"
    )
    journal_path.write_bytes(b"".join(lines))
    before = journal_path.read_bytes()
    lock = resident.DawnResidentWorkspaceLock(
        workspace / resident.JOURNAL_LOCK_FILENAME
    )
    with lock, resident.DawnResidentJournal.open(
        journal_path, recovery_lock=lock
    ) as journal, pytest.raises(resident.DawnResidentJournalError):
        resident._reconcile_journal_with_dawn(journal, authority)
    assert journal_path.read_bytes() == before


def test_reconcile_rejects_bad_receipt_and_preserves_files(tmp_path: Path):
    entries, authority = _authority_fixture(
        [{"sequence": 1, "revision": 2, "previous_revision": 0}]
    )
    workspace = tmp_path / "bad-receipt"
    journal_path = _seed_journal_records(workspace, entries)
    before = journal_path.read_bytes()
    row, receipt, receipt_sha = authority.committed[0]
    bad_receipt = dict(receipt)
    bad_receipt["result"] = []
    corrupted_authority = resident._DawnAuthority(
        all_rows=authority.all_rows,
        committed=((row, bad_receipt, receipt_sha),),
        active=authority.active,
        head_revision=authority.head_revision,
        head_state_digest=authority.head_state_digest,
        head_parameter_epoch=authority.head_parameter_epoch,
        neural_rows=authority.neural_rows,
        read_boundaries=authority.read_boundaries,
        view_start_revisions=authority.view_start_revisions,
        covered_boundaries=authority.covered_boundaries,
        cursor_operations=authority.cursor_operations,
    )
    lock = resident.DawnResidentWorkspaceLock(
        workspace / resident.JOURNAL_LOCK_FILENAME
    )
    with lock, resident.DawnResidentJournal.open(
        journal_path, recovery_lock=lock
    ) as journal, pytest.raises(resident.DawnResidentJournalError):
        resident._reconcile_journal_with_dawn(journal, corrupted_authority)
    assert journal_path.read_bytes() == before

    class Rows:
        @staticmethod
        def fetchall():
            return [
                {
                    "sequence": 1,
                    "event_id": "event-1",
                    "kind": "material",
                    "started_at": 1.0,
                    "receipt": "{not-json",
                }
            ]

    class DB:
        @staticmethod
        def execute(statement):
            assert "ORDER BY sequence" in statement
            return Rows()

    fake_runtime = type("Runtime", (), {"_db": DB()})()
    with pytest.raises(resident.DawnResidentJournalError):
        resident._load_dawn_authority(fake_runtime, object())


def test_reconcile_appends_only_the_single_uniquely_implied_receipt(tmp_path: Path):
    entries, authority = _authority_fixture(
        [{"sequence": 1, "revision": 2, "previous_revision": 0}]
    )
    workspace = tmp_path / "unique-gap"
    workspace.mkdir()
    lock = resident.DawnResidentWorkspaceLock(
        workspace / resident.JOURNAL_LOCK_FILENAME
    )
    journal_path = workspace / resident.JOURNAL_FILENAME
    with lock, resident.DawnResidentJournal.open(
        journal_path, recovery_lock=lock
    ) as journal:
        assert resident._reconcile_journal_with_dawn(journal, authority) is True
        assert resident._reconcile_journal_with_dawn(journal, authority) is False
    repaired = _read_journal(journal_path)
    assert len(repaired) == 1
    assert repaired[0]["event_id"] == entries[0]["event_id"]
    assert repaired[0]["neural_head_revision"] == 2
    assert repaired[0]["dawn_receipt_sha256"] == entries[0]["dawn_receipt_sha256"]

    _two_entries, two_authority = _authority_fixture(
        [
            {"sequence": 1, "revision": 2, "previous_revision": 0},
            {"sequence": 2, "revision": 4, "previous_revision": 2},
        ]
    )
    ambiguous = tmp_path / "too-many-missing"
    ambiguous.mkdir()
    ambiguous_path = ambiguous / resident.JOURNAL_FILENAME
    lock = resident.DawnResidentWorkspaceLock(
        ambiguous / resident.JOURNAL_LOCK_FILENAME
    )
    with lock, resident.DawnResidentJournal.open(
        ambiguous_path, recovery_lock=lock
    ) as journal, pytest.raises(resident.DawnResidentJournalError):
        resident._reconcile_journal_with_dawn(journal, two_authority)
    assert ambiguous_path.read_bytes() == b""

    _, active_authority = _authority_fixture(
        [{"sequence": 1, "revision": 2, "previous_revision": 0}], active=True
    )
    active_dir = tmp_path / "active-gap"
    active_dir.mkdir()
    active_path = active_dir / resident.JOURNAL_FILENAME
    lock = resident.DawnResidentWorkspaceLock(
        active_dir / resident.JOURNAL_LOCK_FILENAME
    )
    with lock, resident.DawnResidentJournal.open(
        active_path, recovery_lock=lock
    ) as journal, pytest.raises(resident.DawnResidentJournalError):
        resident._reconcile_journal_with_dawn(journal, active_authority)
    assert active_path.read_bytes() == b""

    _, stalled_authority = _authority_fixture(
        [
            {
                "sequence": 1,
                "revision": 0,
                "previous_revision": 0,
                "kind": "wake",
                "status": "DEFER",
                "sleep_requested": True,
                "completed_reads": 0,
            }
        ]
    )
    stalled_dir = tmp_path / "no-new-head"
    stalled_dir.mkdir()
    stalled_path = stalled_dir / resident.JOURNAL_FILENAME
    lock = resident.DawnResidentWorkspaceLock(
        stalled_dir / resident.JOURNAL_LOCK_FILENAME
    )
    with lock, resident.DawnResidentJournal.open(
        stalled_path, recovery_lock=lock
    ) as journal, pytest.raises(resident.DawnResidentJournalError):
        resident._reconcile_journal_with_dawn(journal, stalled_authority)
    assert stalled_path.read_bytes() == b""

    ahead_entries, _ = _authority_fixture(
        [{"sequence": 1, "revision": 2, "previous_revision": 0}]
    )
    _, empty_authority = _authority_fixture([])
    ahead_dir = tmp_path / "journal-ahead"
    ahead_path = _seed_journal_records(ahead_dir, ahead_entries)
    before = ahead_path.read_bytes()
    lock = resident.DawnResidentWorkspaceLock(
        ahead_dir / resident.JOURNAL_LOCK_FILENAME
    )
    with lock, resident.DawnResidentJournal.open(
        ahead_path, recovery_lock=lock
    ) as journal, pytest.raises(resident.DawnResidentJournalError):
        resident._reconcile_journal_with_dawn(journal, empty_authority)
    assert ahead_path.read_bytes() == before


def test_page_and_applied_watermark_are_bounded_monotonic_and_validate_inputs(
    tmp_path: Path,
):
    workspace = tmp_path / "pagination"
    entries, _ = _authority_fixture(
        [
            {"sequence": 1, "revision": 2, "previous_revision": 0},
            {"sequence": 2, "revision": 4, "previous_revision": 2},
            {"sequence": 3, "revision": 5, "previous_revision": 4},
            {"sequence": 4, "revision": 6, "previous_revision": 5},
            {"sequence": 5, "revision": 7, "previous_revision": 6},
        ]
    )
    _seed_journal_records(workspace, entries)
    assert resident.read_resident_applied_watermark(workspace) == 0
    page = resident.read_resident_journal_page(workspace, after_sequence=1, limit=2)
    assert [item["local_sequence"] for item in page.records] == [2, 3]
    assert page.next_after_sequence == 3
    assert page.has_more is True
    assert page.total_records == 5
    tail = resident.read_resident_journal_page(workspace, after_sequence=3, limit=2)
    assert [item["local_sequence"] for item in tail.records] == [4, 5]
    assert tail.has_more is False
    empty = resident.read_resident_journal_page(workspace, after_sequence=5, limit=2)
    assert empty.records == ()
    assert resident.read_resident_applied_watermark(workspace) == 0

    assert resident.mark_resident_applied(workspace, 2) == 2
    assert resident.mark_resident_applied(workspace, 2) == 2
    assert resident.mark_resident_applied(workspace, 4) == 4
    with pytest.raises(resident.DawnResidentValidationError):
        resident.mark_resident_applied(workspace, 3)
    with pytest.raises(resident.DawnResidentJournalError):
        resident.mark_resident_applied(workspace, 6)
    with pytest.raises(resident.DawnResidentValidationError):
        resident.read_resident_journal_page(workspace, after_sequence=-1)
    with pytest.raises(resident.DawnResidentValidationError):
        resident.read_resident_journal_page(
            workspace, limit=resident.MAX_JOURNAL_PAGE_SIZE + 1
        )
    with pytest.raises(resident.DawnResidentValidationError):
        resident.read_resident_journal_page(workspace, after_sequence=99)


def test_protocol_validator_binds_launch_parameters_and_types():
    workspace = Path(r"C:\resident-bound-workspace")
    ready = _ready_payload(workspace, instance_id="bound", max_events=3, actor_segment_tokens=8)
    validator = resident.ResidentProtocolValidator(
        expected_workspace=workspace,
        expected_instance_id="bound",
        expected_max_events=3,
        expected_actor_segment_tokens=8,
    )
    validator.accept(ready)

    wrong_workspace = _ready_payload(
        workspace / "other", instance_id="bound", max_events=3
    )
    with pytest.raises(resident.DawnResidentProtocolError):
        resident.ResidentProtocolValidator(
            expected_workspace=workspace,
            expected_instance_id="bound",
            expected_max_events=3,
            expected_actor_segment_tokens=8,
        ).accept(wrong_workspace)
    wrong_instance = _ready_payload(workspace, instance_id="other", max_events=3)
    with pytest.raises(resident.DawnResidentProtocolError):
        resident.ResidentProtocolValidator(
            expected_workspace=workspace,
            expected_instance_id="bound",
            expected_max_events=3,
            expected_actor_segment_tokens=8,
        ).accept(wrong_instance)
    wrong_budget = _ready_payload(workspace, instance_id="bound", max_events=4)
    with pytest.raises(resident.DawnResidentProtocolError):
        resident.ResidentProtocolValidator(
            expected_workspace=workspace,
            expected_instance_id="bound",
            expected_max_events=3,
            expected_actor_segment_tokens=8,
        ).accept(wrong_budget)
    wrong_actor = _ready_payload(
        workspace, instance_id="bound", max_events=3, actor_segment_tokens=9
    )
    with pytest.raises(resident.DawnResidentProtocolError):
        resident.ResidentProtocolValidator(
            expected_workspace=workspace,
            expected_instance_id="bound",
            expected_max_events=3,
            expected_actor_segment_tokens=8,
        ).accept(wrong_actor)

    for field, value in (
        ("local_sequence", True),
        ("local_sequence", 1.0),
        ("applied_step_revision", False),
        ("session_revision", 2.0),
    ):
        bad_ready = _ready_payload(workspace)
        bad_ready["state"][field] = value
        if field == "local_sequence" and type(value) is bool:
            bad_ready["state"]["applied_step_revision"] = value
        with pytest.raises(resident.DawnResidentProtocolError):
            resident.ResidentProtocolValidator().accept(bad_ready)

    forged = _ready_payload(workspace)
    forged["real_ling"] = True
    with pytest.raises(resident.DawnResidentProtocolError):
        resident.ResidentProtocolValidator().accept(forged)
    forged = _ready_payload(workspace)
    forged["runtime"]["allow_gpu"] = True
    with pytest.raises(resident.DawnResidentProtocolError):
        resident.ResidentProtocolValidator().accept(forged)

    bad_step = _sample_record(1, 2, "continue/bad-epoch")
    bad_step["parameter_epoch"] = False
    with pytest.raises(resident.DawnResidentProtocolError):
        validator.accept(bad_step)


def test_protocol_validator_accepts_recovery_step_without_revision_advance():
    workspace = Path(r"C:\resident-recovery-workspace")
    digest = "a" * 64
    ready = _ready_payload(workspace)
    ready["state"].update(
        local_sequence=0,
        applied_step_revision=0,
        session_revision=2,
        neural_head_revision=2,
        neural_state_sha256=digest,
        completed_reads=1,
    )
    validator = resident.ResidentProtocolValidator(expected_workspace=workspace)
    validator.accept(ready)
    recovery = _sample_record(
        1, 2, resident.BOOTSTRAP_EVENT_ID, previous_revision=2
    )
    recovery.update(
        neural_state_sha256=digest,
        completed_reads=1,
        result_status="read_complete",
    )
    accepted = validator.accept(recovery)
    assert accepted["recovery_step"] is True
    assert accepted["neural_advanced"] is False
    assert validator.current_state["applied_step_revision"] == 1
    assert validator.current_state["neural_head_revision"] == 2

    changed_digest = dict(
        _sample_record(1, 2, resident.BOOTSTRAP_EVENT_ID, previous_revision=2),
        neural_state_sha256="b" * 64,
    )
    second_validator = resident.ResidentProtocolValidator()
    second_validator.accept(
        _ready_payload(workspace)
        | {
            "state": _ready_payload(workspace)["state"]
            | {
                "session_revision": 2,
                "neural_head_revision": 2,
                "neural_state_sha256": digest,
                "completed_reads": 1,
            }
        }
    )
    with pytest.raises(resident.DawnResidentProtocolError):
        second_validator.accept(changed_digest)

    normal = _sample_record(2, 3, "continue/next", previous_revision=2)
    normal.update(neural_state_sha256="c" * 64, result_status="actor_partial")
    assert validator.accept(normal)["neural_advanced"] is True


def test_protocol_writer_limits_raw_utf8_bytes():
    class Sink:
        def __init__(self):
            self.writes = []

        def write(self, value):
            self.writes.append(value)

        def flush(self):
            pass

    sink = Sink()
    with pytest.raises(resident.DawnResidentProtocolError):
        resident._write_protocol_line(sink, {"pad": "\u6c49" * 6000})
    assert sink.writes == []
    assert len("\u6c49" * 6000) < resident.MAX_PROTOCOL_LINE_BYTES
    assert len(("\u6c49" * 6000).encode("utf-8")) > resident.MAX_PROTOCOL_LINE_BYTES


def test_supervisor_rejects_malformed_oversized_and_duplicate_frames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    for mode, fragment in (
        ("malformed", "invalid JSON"),
        ("oversized", "line length limit"),
        ("oversized-multibyte", "line length limit"),
        ("duplicate-key", "invalid JSON"),
        ("bad-type", "local_sequence"),
    ):
        supervisor, _ = _fake_supervisor(tmp_path, monkeypatch, mode)
        with pytest.raises(resident.DawnResidentProtocolError) as captured:
            supervisor.run(tmp_path / f"protocol-{mode}")
        assert captured.value.reaped is True
        assert fragment in str(captured.value)


def test_supervisor_binds_ready_to_launch_and_scrubs_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    for mode in (
        "wrong-ready-instance",
        "wrong-ready-workspace",
        "wrong-ready-maxevents",
        "wrong-ready-actor",
    ):
        supervisor, _ = _fake_supervisor(tmp_path, monkeypatch, mode)
        with pytest.raises(resident.DawnResidentProtocolError) as captured:
            supervisor.run(
                tmp_path / f"bound-{mode}",
                instance_id="expected-instance",
                max_events=2,
                actor_segment_tokens=8,
            )
        assert captured.value.reaped is True
        assert "does not match" in str(captured.value)

    monkeypatch.setenv("VIBELUTION_TEST_SECRET", "must-not-leak")
    supervisor, _ = _fake_supervisor(tmp_path, monkeypatch, "env-check")
    result = supervisor.run(tmp_path / "scrubbed-env")
    assert result.status == "stop_file"
    assert result.returncode == 0


def test_supervisor_rejects_any_frame_after_stopped_before_reporting_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    for mode in ("extra-after-stopped", "extra-valid-after-stopped"):
        supervisor, _ = _fake_supervisor(tmp_path, monkeypatch, mode)
        with pytest.raises(resident.DawnResidentProtocolError) as captured:
            supervisor.run(tmp_path / f"after-stop-{mode}")
        assert captured.value.reaped is True


def test_supervisor_reports_bad_exit_with_bounded_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    supervisor, _ = _fake_supervisor(tmp_path, monkeypatch, "exit7")
    with pytest.raises(resident.DawnResidentProcessError) as captured:
        supervisor.run(tmp_path / "exit-ws")
    assert captured.value.returncode == 7
    assert captured.value.reaped is True
    assert "code 7" in str(captured.value)
    assert "boom from fake child" in captured.value.stderr_tail
    assert len(captured.value.stderr_tail) <= resident.MAX_ERROR_DETAIL


def test_invalid_paths_reparse_and_untrusted_trees_fail_before_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    supervisor, dawn = _fake_supervisor(tmp_path, monkeypatch, "ready-hang")
    spawn_calls: list[object] = []

    def forbidden_popen(*args, **kwargs):
        spawn_calls.append((args, kwargs))
        raise AssertionError("Popen must not be reached")

    monkeypatch.setattr(resident.subprocess, "Popen", forbidden_popen)
    inside_dawn = dawn / "resident-workspace"
    with pytest.raises(resident.DawnResidentValidationError):
        resident.validate_resident_workspace(inside_dawn, dawn, create=True)
    assert not inside_dawn.exists()

    with pytest.raises(resident.DawnResidentValidationError):
        resident.validate_resident_workspace(
            tmp_path / "safe" / ".." / "traversal", dawn, create=True
        )
    allowed_root = tmp_path / "allowed-root"
    with pytest.raises(resident.DawnResidentValidationError):
        resident.validate_resident_workspace(
            tmp_path / "outside-root",
            dawn,
            workspace_root=allowed_root,
            create=True,
        )

    untrusted = tmp_path / "untrusted-tree"
    untrusted.mkdir()
    (untrusted / "foreign.txt").write_text("not service owned", encoding="utf-8")
    with pytest.raises(resident.DawnResidentValidationError):
        supervisor.start(untrusted)
    assert spawn_calls == []
    assert supervisor._active_session is None
    assert supervisor._reserved_token is None

    owned = _prepare_owned_workspace(tmp_path, "owned-source", dawn)
    forged = tmp_path / "copied-owner"
    forged.mkdir()
    (forged / resident.OWNER_FILENAME).write_bytes(
        (owned / resident.OWNER_FILENAME).read_bytes()
    )
    with pytest.raises(resident.DawnResidentValidationError):
        supervisor.start(forged)
    assert spawn_calls == []

    unmarked = tmp_path / "unmarked-dawn-data"
    (unmarked / "archive").mkdir(parents=True)
    with pytest.raises(resident.DawnResidentValidationError):
        supervisor.start(unmarked)
    assert spawn_calls == []

    target = tmp_path / "symlink-target"
    target.mkdir()
    linked = tmp_path / "linked-workspace"
    try:
        os.symlink(target, linked, target_is_directory=True)
    except OSError:
        linked.mkdir()
        original_reparse = resident._is_reparse_point
        monkeypatch.setattr(
            resident,
            "_is_reparse_point",
            lambda path: Path(path) == linked or original_reparse(path),
        )
    with pytest.raises(resident.DawnResidentValidationError):
        supervisor.start(linked)
    assert spawn_calls == []

    workspace = _prepare_owned_workspace(tmp_path, "contained", dawn)
    with pytest.raises(resident.DawnResidentValidationError):
        resident._validate_contained_file(
            tmp_path / "outside.stop", workspace, label="stop_file"
        )


def test_every_windows_reparse_tag_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    candidate = tmp_path / "arbitrary-reparse"
    candidate.write_bytes(b"x")
    original_lstat = resident.os.lstat
    fake_stat = type(
        "FakeReparseStat",
        (),
        {
            "st_mode": stat.S_IFREG | 0o600,
            "st_file_attributes": 0x0400,
            "st_reparse_tag": 0x9000001A,
        },
    )()
    monkeypatch.setattr(
        resident.os,
        "lstat",
        lambda path: fake_stat if Path(path) == candidate else original_lstat(path),
    )
    assert resident._is_reparse_point(candidate) is True
    with pytest.raises(resident.DawnResidentValidationError):
        resident._reject_reparse_components(candidate, label="workspace")


def test_dawn_written_files_sidecars_locks_and_directories_reject_reparse_before_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    supervisor, dawn = _fake_supervisor(tmp_path, monkeypatch, "ready-hang")
    spawn_calls: list[object] = []

    def forbidden_popen(*args, **kwargs):
        spawn_calls.append((args, kwargs))
        raise AssertionError("Popen must not be reached")

    monkeypatch.setattr(resident.subprocess, "Popen", forbidden_popen)
    targets = [
        resident.JOURNAL_FILENAME,
        resident.JOURNAL_LOCK_FILENAME,
        resident.SUPERVISOR_LOCK_FILENAME,
        resident.STOP_FILENAME,
        resident.APPLIED_FILENAME,
        resident.APPLIED_LOCK_FILENAME,
        "archive/source-archive.sqlite3",
        "archive/source-archive.sqlite3-wal",
        "archive/source-archive.sqlite3-shm",
        "archive/source-archive.sqlite3-journal",
        "session/.source-session.lock",
        "session/harness.sqlite3",
        "session/harness.sqlite3-wal",
        "session/harness.sqlite3-shm",
        "session/harness.sqlite3-journal",
        "session/session.sqlite3",
        "session/session.sqlite3-wal",
        "session/session.sqlite3-shm",
        "session/session.sqlite3-journal",
        "archive",
        "session",
        "session/snapshots",
        "session/views",
        "session/generations",
    ]
    original_reparse = resident._is_reparse_point
    for index, relative in enumerate(targets):
        workspace = _prepare_owned_workspace(tmp_path, f"reparse-{index}", dawn)
        target = workspace / relative
        if relative in ("archive", "session", "session/snapshots", "session/views", "session/generations"):
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"placeholder")
        monkeypatch.setattr(
            resident,
            "_is_reparse_point",
            lambda path, target=target: Path(path).resolve(strict=False)
            == target.resolve(strict=False)
            or original_reparse(path),
        )
        with pytest.raises(resident.DawnResidentValidationError):
            supervisor.start(workspace)
        assert spawn_calls == []
        assert supervisor._active_session is None
        assert supervisor._reserved_token is None
        monkeypatch.setattr(resident, "_is_reparse_point", original_reparse)


def test_workspace_lock_pins_directory_identity_and_rejects_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    workspace = tmp_path / "pinned-workspace"
    workspace.mkdir()
    lock_path = workspace / resident.JOURNAL_LOCK_FILENAME
    original_identity = resident._path_identity
    with resident.DawnResidentWorkspaceLock(lock_path) as lock:
        identity = original_identity(workspace)
        lock.verify_workspace()
        monkeypatch.setattr(
            resident,
            "_path_identity",
            lambda path: (identity[0], identity[1] + 1),
        )
        with pytest.raises(resident.DawnResidentValidationError):
            lock.verify_workspace()
        monkeypatch.setattr(resident, "_path_identity", original_identity)
        lock.verify_workspace()


def test_supervisor_reserves_before_spawn_and_keeps_exited_unfinalized_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    supervisor, dawn = _fake_supervisor(tmp_path, monkeypatch, "ready-hang")
    workspace = tmp_path / "reserved-workspace"
    first = supervisor.start(workspace, idle_timeout=10.0, total_timeout=30.0)
    assert next(first)["type"] == "ready"
    original_popen = resident.subprocess.Popen

    spawn_calls: list[object] = []

    def forbidden_popen(*args, **kwargs):
        spawn_calls.append((args, kwargs))
        raise AssertionError("second child was spawned")

    monkeypatch.setattr(resident.subprocess, "Popen", forbidden_popen)
    with pytest.raises(resident.DawnResidentError):
        supervisor.start(workspace)
    other = resident.DawnResidentSupervisor(
        dawn_root=dawn,
        python_executable=Path(sys.executable),
    )
    with pytest.raises(resident.DawnResidentWorkspaceBusy):
        other.start(workspace)
    assert spawn_calls == []
    assert supervisor._active_session is first

    supervisor.terminate()
    assert first.wait().status == "terminated"
    assert supervisor._active_session is None

    monkeypatch.setattr(resident.subprocess, "Popen", original_popen)
    script = tmp_path / "fake_resident_child.py"
    _bind_fake_child(monkeypatch, supervisor, script, "ready-then-exit")
    second_workspace = tmp_path / "exited-not-finalized"
    second = supervisor.start(second_workspace)
    monkeypatch.setattr(resident.subprocess, "Popen", forbidden_popen)
    assert _wait_until(
        lambda: second._stdout_done and second._process.poll() is not None
    )
    assert second.finished is False
    assert supervisor._active_session is second
    with pytest.raises(resident.DawnResidentError):
        supervisor.start(second_workspace)
    with pytest.raises(resident.DawnResidentWorkspaceBusy):
        other.start(second_workspace)
    assert spawn_calls == []
    result = second.wait()
    assert result.status == "stop_file"
    assert second.reaped is True
    assert supervisor._active_session is None


def test_start_does_not_publish_a_session_finalized_during_construction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    supervisor, _ = _fake_supervisor(tmp_path, monkeypatch, "ready-hang")
    original_start_readers = resident.DawnResidentSession._start_readers

    def race_abort_during_start(self):
        original_start_readers(self)
        self._set_abort("protocol_error", "abort during construction")
        assert _wait_until(lambda: self.finished, timeout=3.0)

    monkeypatch.setattr(
        resident.DawnResidentSession,
        "_start_readers",
        race_abort_during_start,
    )
    with pytest.raises(resident.DawnResidentProtocolError):
        supervisor.start(tmp_path / "construction-race")
    assert supervisor._active_session is None
    assert supervisor._reserved_token is None

    monkeypatch.setattr(
        resident.DawnResidentSession, "_start_readers", original_start_readers
    )
    healthy = supervisor.start(
        tmp_path / "after-construction-race",
        idle_timeout=10.0,
        total_timeout=30.0,
    )
    assert next(healthy)["type"] == "ready"
    supervisor.terminate()
    assert healthy.wait().status == "terminated"


def test_cancel_and_stop_event_reap_child_while_callback_is_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    supervisor, _ = _fake_supervisor(tmp_path, monkeypatch, "slow-steps")
    workspace = _prepare_owned_workspace(
        tmp_path, "blocked-callback", supervisor.dawn_root
    )
    _seed_journal(
        workspace,
        [_journal_entry(index, index, index - 1) for index in range(1, 101)],
    )
    cancel_event = threading.Event()
    entered = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []
    holder: dict[str, object] = {}

    def blocking_callback(event: dict) -> None:
        holder["session"] = supervisor._active_session
        entered.set()
        assert release.wait(timeout=10.0)

    def run_supervisor() -> None:
        try:
            supervisor.run(
                workspace,
                max_events=100,
                actor_segment_tokens=2,
                cancel_event=cancel_event,
                idle_timeout=10.0,
                total_timeout=30.0,
                on_step=blocking_callback,
            )
        except (resident.DawnResidentError, AssertionError) as exc:
            errors.append(exc)

    worker = threading.Thread(target=run_supervisor)
    worker.start()
    assert entered.wait(timeout=8.0)
    session = holder["session"]
    assert isinstance(session, resident.DawnResidentSession)
    cancel_event.set()
    assert _wait_until(lambda: session.finished and session.reaped, timeout=5.0)
    assert supervisor._active_session is None
    assert release.is_set() is False
    release.set()
    worker.join(timeout=5.0)
    assert not worker.is_alive()
    assert len(errors) == 1
    assert isinstance(errors[0], resident.DawnResidentCancelled)
    assert errors[0].reaped is True


def test_cancel_idle_total_and_stop_event_are_independent_of_consumption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    supervisor, _ = _fake_supervisor(tmp_path, monkeypatch, "slow-steps")
    cancel_event = threading.Event()
    cancelled = supervisor.start(
        tmp_path / "cancel-no-read",
        max_events=100,
        cancel_event=cancel_event,
        idle_timeout=10.0,
        total_timeout=30.0,
    )
    assert _wait_until(lambda: cancelled.ready is not None)
    cancel_event.set()
    assert _wait_until(lambda: cancelled.finished, timeout=5.0)
    assert cancelled.reaped is True
    with pytest.raises(resident.DawnResidentCancelled) as captured:
        cancelled.wait()
    assert captured.value.reaped is True

    stop_event = threading.Event()
    stopped = supervisor.start(
        tmp_path / "stop-event-no-read",
        max_events=100,
        stop_event=stop_event,
        idle_timeout=10.0,
        total_timeout=30.0,
    )
    assert _wait_until(lambda: stopped.ready is not None)
    stop_event.set()
    assert _wait_until(lambda: stopped.finished, timeout=5.0)
    stopped_result = stopped.wait()
    assert stopped_result.status == "stop_requested"
    assert stopped.reaped is True

    hanging, _ = _fake_supervisor(tmp_path / "idle-case", monkeypatch, "ready-hang")
    idle_started = time.monotonic()
    with pytest.raises(resident.DawnResidentTimeout) as idle:
        hanging.run(
            tmp_path / "idle-timeout",
            idle_timeout=0.3,
            total_timeout=5.0,
        )
    assert idle.value.kind == "idle"
    assert idle.value.reaped is True
    assert time.monotonic() - idle_started < 5.0

    slow, _ = _fake_supervisor(tmp_path / "total-case", monkeypatch, "slow-steps")
    with pytest.raises(resident.DawnResidentTimeout) as total:
        slow.run(
            tmp_path / "total-timeout",
            max_events=1000,
            idle_timeout=10.0,
            total_timeout=0.3,
        )
    assert total.value.kind == "total"
    assert total.value.reaped is True


def test_stop_file_is_safe_boundary_and_parent_terminate_is_hard_reap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    supervisor, _ = _fake_supervisor(tmp_path, monkeypatch, "stop-file-watcher")
    workspace = tmp_path / "safe-marker"
    session = supervisor.start(workspace)
    assert next(session)["type"] == "ready"
    session.stop_file.write_text("stop at safe boundary", encoding="utf-8")
    result = session.wait()
    assert result.status == "stop_file"
    assert result.returncode == 0
    assert session.reaped is True

    hard_workspace = tmp_path / "hard-terminate"
    hard = supervisor.start(hard_workspace)
    assert next(hard)["type"] == "ready"
    assert supervisor.terminate() is True
    hard_result = hard.wait()
    assert hard_result.status == "terminated"
    assert hard_result.returncode is not None
    assert hard.reaped is True
    assert not (hard_workspace / resident.STOP_FILENAME).exists()
    assert supervisor.terminate() is False


def test_slow_consumer_queues_and_retained_history_are_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    supervisor, _ = _fake_supervisor(tmp_path, monkeypatch, "steady-steps")
    session = supervisor.start(
        tmp_path / "bounded-output", max_events=400, actor_segment_tokens=2
    )
    assert _wait_until(lambda: len(session._queue) == resident.MAX_STDOUT_QUEUE)
    assert len(session._queue) <= resident.MAX_STDOUT_QUEUE
    assert len(session._events) <= resident.MAX_RETAINED_EVENTS
    seen_while_paused = session._seen_events
    assert seen_while_paused <= resident.MAX_STDOUT_QUEUE
    events: list[dict] = []
    for event in session:
        events.append(event)
        assert len(session._queue) <= resident.MAX_STDOUT_QUEUE
        assert len(session._events) <= resident.MAX_RETAINED_EVENTS
    result = session.result
    assert result is not None
    assert result.status == "max_events"
    assert result.events_truncated is True
    assert len(result.events) <= resident.MAX_RETAINED_EVENTS
    assert len(result.steps) <= resident.MAX_RETAINED_EVENTS
    assert len(events) == 402


def test_reader_join_timeout_and_process_wait_timeout_retain_ownership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    supervisor, _ = _fake_supervisor(tmp_path, monkeypatch, "ready-hang")
    session = supervisor.start(tmp_path / "reader-reap", idle_timeout=10.0)
    assert next(session)["type"] == "ready"
    gate = threading.Event()
    blocker = threading.Thread(target=gate.wait, daemon=True)
    blocker.start()
    session._reader_threads.append(blocker)
    session._reader_join_timeout = 0.05
    with pytest.raises(resident.DawnResidentReapError) as reader_error:
        session.terminate()
    assert reader_error.value.finalized is False
    assert session.finished is False
    assert session.reaped is False
    assert supervisor._active_session is session
    assert session._streams_closed is False
    gate.set()
    blocker.join(timeout=2.0)
    session.terminate()
    assert session.finished is True
    assert session.reaped is True
    assert supervisor._active_session is None
    assert session._streams_closed is True

    process_session = supervisor.start(tmp_path / "process-reap", idle_timeout=10.0)
    assert next(process_session)["type"] == "ready"
    original_wait = process_session._process.wait

    def stalled_wait(timeout=None):
        raise subprocess.TimeoutExpired("fake-child", timeout)

    process_session._terminate_timeout = 0.02
    process_session._kill_timeout = 0.02
    process_session._process.wait = stalled_wait
    with pytest.raises(resident.DawnResidentReapError) as process_error:
        process_session.terminate()
    assert process_error.value.finalized is False
    assert process_session.finished is False
    assert process_session.reaped is False
    assert supervisor._active_session is process_session
    process_session._process.wait = original_wait
    process_session.terminate()
    assert process_session.finished is True
    assert process_session.reaped is True
    assert supervisor._active_session is None
