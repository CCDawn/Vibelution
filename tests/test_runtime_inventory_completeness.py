"""Runtime inventory completeness: idle managed sources, per-source aggregate
certification, and bounded tail examination of large native Journals."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.web.services.external_management import runtime_operations as operations


def write(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row), encoding="utf-8")


def compact_line(sid, tid, sequence, kind="turn_started"):
    """A minimal valid metadata line that stays under the tail threshold."""
    row = {"sessionId": sid, "turnId": tid, "sequence": sequence, "eventType": kind, "eventId": f"e{sequence}"}
    line = json.dumps(row, separators=(",", ":")).encode() + b"\n"
    assert len(line) < 128
    return line


# ---------------------------------------------------------------------------
# X1: an absent runtime manager must not degrade a fully observed idle source.
# ---------------------------------------------------------------------------


@pytest.fixture
def managed(tmp_path, monkeypatch):
    from core.runtime_manager import evolution_control

    folder = tmp_path / "evolution" / "supervised"
    gateway = SimpleNamespace(project_root=tmp_path)
    monkeypatch.setattr(operations, "_managed_store",
                        lambda gateway: SimpleNamespace(runs_dir=lambda kind: folder))
    monkeypatch.setattr(operations, "_native_managed_rows",
                        lambda gateway, kind, **kwargs: (_ for _ in ()).throw(
                            evolution_control.Unavailable("isolated test has no manager")))
    return SimpleNamespace(gateway=gateway, folder=folder, monkeypatch=monkeypatch,
                           evolution_control=evolution_control)


def test_absent_manager_keeps_a_fully_observed_empty_namespace_complete(managed):
    managed.folder.mkdir(parents=True)
    assert operations._managed_runs(managed.gateway, "supervised_run") == ([], True)
    missing = managed.folder / "self"
    assert operations._managed_runs(managed.gateway, "self_evolution_run") == ([], True)


@pytest.mark.parametrize("corrupt", [False, True])
def test_durable_rows_or_scan_gaps_stay_partial_without_a_manager(managed, corrupt):
    managed.folder.mkdir(parents=True)
    write(managed.folder / "managed-a.json", {"runId": "managed-a", "status": "running"})
    if corrupt:
        (managed.folder / "broken.json").write_bytes(b"{not-json")
    rows, complete = operations._managed_runs(managed.gateway, "supervised_run")
    assert [row["runId"] for row in rows] == ["managed-a"]
    assert all(row["_liveControl"] is False for row in rows)
    assert complete is False


def test_manager_observation_still_replaces_durable_rows_when_present(managed, monkeypatch):
    managed.folder.mkdir(parents=True)
    write(managed.folder / "shared-id.json", {"runId": "shared-id", "status": "paused"})
    native = [{"runId": "shared-id", "status": "running", "_nativeCAS": True,
               "_nativeCommands": ["stop", "pause"], "revision": "a" * 64}]
    monkeypatch.setattr(operations, "_native_managed_rows", lambda *args, **kwargs: native)
    rows, complete = operations._managed_runs(managed.gateway, "supervised_run")
    assert rows == native and complete is True


def test_manager_errors_other_than_unavailability_keep_propagating(managed, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("native endpoint failed")
    monkeypatch.setattr(operations, "_native_managed_rows", broken)
    with pytest.raises(OSError):
        operations._managed_runs(managed.gateway, "supervised_run")


# ---------------------------------------------------------------------------
# X2: the aggregate complete is derived from per-source coverage items only.
# ---------------------------------------------------------------------------


def scheduled_snapshot(**overrides):
    return {"entries": [], "invalidCount": 0, "truncated": False,
            "pendingAdmissionCount": 0, "externalReservationCount": 0, **overrides}


@pytest.fixture
def native(tmp_path, monkeypatch):
    from core.chat import turn_journal_inventory
    from core.web.services.session import runtime_inventory

    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setattr(turn_journal_inventory, "_authority_snapshot", lambda project: (root, lambda: None))
    holder = {"scheduled": scheduled_snapshot()}
    owner = SimpleNamespace(PROJECT_ROOT=tmp_path, _RUNNING_SESSIONS_LOCK=threading.Lock(),
        _RUNNING_SESSION_IDS=set(), _SESSION_ACTIVE_TURN_IDS={}, _SESSION_TURN_CONTROLS_LOCK=threading.Lock(),
        _SESSION_TURN_CONTROLS={},
        _SESSION_TURN_SCHEDULER=SimpleNamespace(
            snapshot_queued_turn_metadata=lambda **kwargs: dict(holder["scheduled"])))
    monkeypatch.setattr(runtime_inventory, "_service", lambda: owner)
    monkeypatch.setattr(runtime_inventory, "_queued_rows",
                        lambda *args, **kwargs: ([], runtime_inventory._coverage("persisted_queue")))
    return SimpleNamespace(root=tmp_path, sessions=root, inventory=runtime_inventory, owner=owner,
                           holder=holder)


def journal_event(sid, tid, sequence, kind="turn_started", pad=""):
    row = {"sessionId": sid, "turnId": tid, "sequence": sequence, "eventType": kind,
           "eventId": f"event-{sid}-{sequence}", "payload": {"pad": pad}}
    return json.dumps(row).encode() + b"\n"


def write_journal(root, sid, lines):
    from core.chat import turn_journal

    path = turn_journal.turn_journal_path(root, sid, journal_workspace_root=root)
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"".join(lines))
    return path


def coverage(result, source):
    return next(item for item in result["sourceCoverage"] if item["source"] == source)


def test_aggregate_complete_certifies_only_when_every_source_does(native):
    write_journal(native.sessions, "session-a", [journal_event("session-a", "turn-a", 1)])
    result = native.inventory.read_session_runtime_inventory(native.root)
    assert [item["turnId"] for item in result["turns"]] == ["turn-a"]
    assert all(item["complete"] for item in result["sourceCoverage"])
    assert result["complete"] is True and result["consistency"] == "non_atomic"


def test_one_incomplete_source_keeps_the_aggregate_explicitly_partial(native):
    write_journal(native.sessions, "session-a", [journal_event("session-a", "turn-a", 1)])
    native.holder["scheduled"] = scheduled_snapshot(truncated=True)
    result = native.inventory.read_session_runtime_inventory(native.root)
    assert coverage(result, "journal")["complete"] is True
    assert coverage(result, "scheduler")["complete"] is False
    assert result["complete"] is False and result["consistency"] == "non_atomic"


def test_live_only_summary_certifies_its_observed_sources_without_journal(native):
    result = native.inventory.read_session_runtime_inventory(native.root, include_journal=False)
    assert all(item["source"] != "journal" for item in result["sourceCoverage"])
    assert result["complete"] is True and result["consistency"] == "non_atomic"


# ---------------------------------------------------------------------------
# X3: bounded tail examination of large journals at real data volume.
# ---------------------------------------------------------------------------


@pytest.fixture
def journals(tmp_path, monkeypatch):
    from core.chat import turn_journal_inventory as inventory

    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setattr(inventory, "_authority_snapshot", lambda project: (root, lambda: None))
    monkeypatch.setattr(inventory, "TAIL_THRESHOLD_BYTES", 128)
    monkeypatch.setattr(inventory, "TAIL_INITIAL_BYTES", 32)
    return SimpleNamespace(root=root, inventory=inventory, monkeypatch=monkeypatch)


def read(env, **kwargs):
    return env.inventory.read_turn_journal_inventory(env.root.parent, **kwargs)


def measure_reads(env, monkeypatch):
    tail_reads, full_reads = [], []
    real = env.inventory._read_stable_region

    def measured(path, expected, window):
        raw = real(path, expected, window)
        (tail_reads if window is not None else full_reads).append((Path(path), len(raw)))
        return raw

    monkeypatch.setattr(env.inventory, "_read_stable_region", measured)
    return tail_reads, full_reads


def widening_ladder(size, initial, cap, *, distance):
    """Replicate the scanner's deterministic window growth plus verification."""
    windows = []
    window = min(initial, size)
    while window < distance and window < size:
        windows.append(window)
        widened = min(window * 4, cap, size)
        if widened <= window:
            return windows + [window]
        window = widened
    return windows + [window, window]


def last_boundary_distance(path, marker):
    raw = path.read_bytes()
    return path.stat().st_size - (raw.rfind(b"\n", 0, raw.find(marker)) + 1)


def test_tail_boundary_decides_a_large_journal_without_any_full_read(journals, monkeypatch):
    path = write_journal(journals.root, "session-a", [
        journal_event("session-a", "turn-a", 1, pad="SECRET head"),
        journal_event("session-a", "turn-a", 2, "turn_completed", pad="SECRET settled"),
        journal_event("session-a", "turn-b", 3, pad="SECRET open"),
        journal_event("session-a", "turn-b", 4, "user_message", pad="SECRET body"),
    ])
    tail_reads, full_reads = measure_reads(journals, monkeypatch)
    result = read(journals)
    assert [item["turnId"] for item in result["turns"]] == ["turn-b"]
    assert result["complete"] is True and result["invalidCount"] == 0
    assert "SECRET" not in json.dumps(result)
    expected = widening_ladder(path.stat().st_size, 32, 4 * 1024 * 1024,
                               distance=last_boundary_distance(path, b"SECRET open"))
    assert [size for _, size in tail_reads] == expected
    assert full_reads == []


def test_tail_closed_latest_turn_reports_no_open_turn(journals):
    write_journal(journals.root, "session-a", [
        journal_event("session-a", "turn-a", 1, pad="x" * 40),
        journal_event("session-a", "turn-a", 2, "turn_completed", pad="x" * 40),
        journal_event("session-a", "turn-b", 3, pad="x" * 40),
        journal_event("session-a", "turn-b", 4, "turn_completed", pad="x" * 40),
    ])
    result = read(journals)
    assert result["turns"] == [] and result["complete"] is True and result["invalidCount"] == 0


def test_boundary_beyond_the_per_file_cap_stays_explicitly_truncated(journals, monkeypatch):
    monkeypatch.setattr(journals.inventory, "MAX_FILE_BYTES", 96)
    capped = write_journal(journals.root, "capped", [
        journal_event("capped", "turn-capped", 1, pad="x" * 40),
        journal_event("capped", "turn-capped", 2, "user_message", pad="x" * 200),
    ])
    healthy = write_journal(journals.root, "healthy",
                            [compact_line("healthy", "turn-healthy", 1)])
    assert capped.stat().st_size > 128 > healthy.stat().st_size
    original_iterdir = Path.iterdir
    monkeypatch.setattr(Path, "iterdir", lambda path: iter([capped.parent, healthy.parent])
                        if path == journals.root else original_iterdir(path))
    result = read(journals)
    assert result["truncated"] is True and result["complete"] is False
    assert result["invalidCount"] == 0 and result["reason"] == "budget_exceeded"
    assert [item["turnId"] for item in result["turns"]] == ["turn-healthy"]


def test_boundary_free_large_journal_certifies_an_idle_journal(journals, monkeypatch):
    path = write_journal(journals.root, "session-a", [
        journal_event("session-a", "chat-room-1", 1, "user_message", pad="x" * 80),
        journal_event("session-a", "chat-room-1", 2, "user_message", pad="x" * 80),
    ])
    tail_reads, _ = measure_reads(journals, monkeypatch)
    result = read(journals)
    assert result["turns"] == [] and result["complete"] is True and result["invalidCount"] == 0
    assert [size for _, size in tail_reads] == widening_ladder(
        path.stat().st_size, 32, 4 * 1024 * 1024, distance=path.stat().st_size)


def test_tail_reads_stay_charged_including_the_verification_read(journals, monkeypatch):
    small = write_journal(journals.root, "small", [compact_line("small", "turn-small", 1)])
    large = write_journal(journals.root, "large", [
        journal_event("large", "turn-a", 1, pad="x" * 60),
        journal_event("large", "turn-a", 2, "turn_completed", pad="x" * 60),
        journal_event("large", "turn-b", 3, pad="x" * 60),
    ])
    tail_reads, full_reads = measure_reads(journals, monkeypatch)
    budget = 100_000
    result = read(journals, max_bytes=budget)
    assert result["complete"] is True and len(result["turns"]) == 2
    assert [size for _, size in full_reads] == [small.stat().st_size] * 2
    expected = widening_ladder(large.stat().st_size, 32, 4 * 1024 * 1024,
                               distance=last_boundary_distance(large, b'"turn-b"'))
    assert [size for _, size in tail_reads] == expected
    assert sum(size for _, size in tail_reads) + sum(size for _, size in full_reads) <= budget
    truncated = read(journals, max_bytes=1)
    assert truncated["truncated"] is True and truncated["turns"] == []
    assert truncated["reason"] == "budget_exceeded"


def test_tail_verification_detects_source_changes_like_full_reads(journals, monkeypatch):
    path = write_journal(journals.root, "session-a", [
        journal_event("session-a", "turn-a", 1, pad="x" * 60),
        journal_event("session-a", "turn-a", 2, "turn_completed", pad="x" * 60),
        journal_event("session-a", "turn-b", 3, pad="x" * 60),
    ])
    real_region = journals.inventory._read_stable_region
    seen = {}

    def change_before_verification(path, expected, window):
        if seen.get(str(path)) == window:
            with Path(path).open("ab") as stream:
                stream.write(journal_event("session-a", "turn-b", 4, "user_message", pad="late"))
        else:
            seen[str(path)] = window
        return real_region(path, expected, window)

    monkeypatch.setattr(journals.inventory, "_read_stable_region", change_before_verification)
    result = read(journals)
    assert result["turns"] == [] and result["invalidCount"] == 1
    assert result["reason"] == "source_changed" and result["complete"] is False


def test_payload_quoting_the_marker_falls_back_to_the_real_boundary(journals):
    quoted = json.dumps({"note": "say \"turn_started\" out loud"})
    path = write_journal(journals.root, "session-a", [
        journal_event("session-a", "turn-a", 1, pad="x" * 40),
        journal_event("session-a", "turn-a", 2, "turn_completed", pad="x" * 40),
        journal_event("session-a", "turn-b", 3, pad="x" * 40),
        ('{"sessionId":"session-a","turnId":"turn-b","sequence":4,"eventType":"tool_result",'
        '"eventId":"event-tool","payload":' + quoted + '}\n').encode(),
    ])
    raw = path.read_bytes()
    assert raw.rfind(b'"turn_started"') > raw.rfind(b'"turnId": "turn-b"')
    result = read(journals)
    assert [item["turnId"] for item in result["turns"]] == ["turn-b"]
    assert result["complete"] is True and result["invalidCount"] == 0


def test_boundary_free_journal_with_only_a_quoted_marker_certifies_idle(journals):
    quoted = json.dumps({"note": "never say \"turn_started\" here"})
    write_journal(journals.root, "session-a", [
        journal_event("session-a", "chat-room-1", 1, "user_message", pad="x" * 60),
        ('{"sessionId":"session-a","turnId":"chat-room-1","sequence":2,"eventType":"tool_result",'
        '"eventId":"event-tool","payload":' + quoted + '}\n').encode(),
    ])
    result = read(journals)
    assert result["turns"] == [] and result["complete"] is True and result["invalidCount"] == 0


def test_tail_budget_exhaustion_stops_the_namespace_walk(journals, monkeypatch):
    small = write_journal(journals.root, "small", [compact_line("small", "turn-small", 1)])
    write_journal(journals.root, "large", [
        journal_event("large", "turn-a", 1, pad="x" * 60),
        journal_event("large", "turn-b", 2, pad="x" * 60),
    ])
    (journals.root / "third").mkdir()
    original_iterdir = Path.iterdir
    visited = []

    def bounded_entries(path):
        if path == journals.root:
            entries = list(original_iterdir(path))
            assert len(entries) == 3
            visited.extend(entries)
            yield small.parent
            yield journals.root / "large"
            pytest.fail("traversed the namespace after the tail budget was exhausted")
        yield from original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", bounded_entries)
    result = read(journals, max_bytes=small.stat().st_size * 2 + 1)
    assert len(visited) == 3 and result["truncated"] is True
    assert result["reason"] == "budget_exceeded"
    assert [item["turnId"] for item in result["turns"]] == ["turn-small"]
