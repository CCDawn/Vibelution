"""Session-rotation safety and sealed deduplication for LauncherPatrol ledgers."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import hashlib
import json
from types import SimpleNamespace

import pytest

from core.assistant_runtime import host, legacy_reminder_receipts, native, patrol, reminders
from core.web.services import agent_directory_service as directory
from core.web.services.session import journal_bridge, proactive
from tests.test_assistant_runtime_patrol import journal_events, setup

_ = setup


def _dispatch_row(index: int, *, status: str = "succeeded", last_error=None) -> dict:
    return {
        "projectId": "project-a",
        "dispatchId": f"dispatch-{index}",
        "nativeTaskId": f"task-{index}",
        "lastError": last_error,
        "receipt": {"taskId": f"task-{index}", "status": status},
    }


def _team_row(index: int, *, status: str = "completed") -> dict:
    return {
        "kind": "team_run",
        "projectId": "project-a",
        "requestId": f"req-{index}",
        "teamId": f"team-{index}",
        "flowId": f"flow-{index}",
        "runId": f"run-{index}",
        "status": status,
    }


def _token(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _project_binding(project_root: str = "root") -> str:
    return hashlib.sha256(project_root.encode("utf-8")).hexdigest()


def _make_entry(
    row: dict,
    *,
    token_seed: str,
    state: str = "completed",
    created_at: float = 1000.0,
    extra: dict | None = None,
) -> dict:
    event = patrol._event(row)
    assert event is not None
    entry = {
        "event": event,
        "token": _token(token_seed),
        "state": state,
        "createdAt": created_at,
        "attempts": [created_at],
        "projectBinding": _project_binding(),
    }
    if extra:
        entry.update(extra)
    return entry


def _write_ledger(directory_path, *, session_id: str, entries: list[dict], schema_version: int = 2, max_entries: int = patrol._MAX_ENTRIES) -> list[dict]:
    directory_path.mkdir(parents=True, exist_ok=True)
    segments = []
    for index, start in enumerate(range(0, max(1, len(entries)), max_entries)):
        segment = {
            "schemaVersion": schema_version,
            "agentId": "pa",
            "sessionId": session_id,
            "entries": entries[start:start + max_entries],
        }
        target = directory_path / ("deliveries.json" if index == 0 else f"deliveries.{index:08d}.json")
        target.write_text(json.dumps(segment, sort_keys=True, indent=2), encoding="utf-8")
        segments.append(segment)
    return segments


def test_nonempty_completed_ledger_rotates_with_backup_and_deduplicates_old_events(setup, monkeypatch):
    root, _, dispatch = setup
    old_rows = [_dispatch_row(1), _dispatch_row(2)]
    old_team = _team_row(1)
    new_row = _dispatch_row(3)
    all_rows = [*old_rows, new_row]
    monkeypatch.setattr(dispatch, "list_dispatches", lambda project_id=None: list(all_rows))

    history_token = _token("old-history-1")
    old_entries = [
        _make_entry(old_rows[0], token_seed="old-1", state="completed", extra={
            "visibleReport": True,
            "priorTurnId": "turn-old-1",
            "history": [{"token": history_token, "state": "failed", "turnId": "turn-old-0"}],
        }),
        _make_entry(old_rows[1], token_seed="old-2", state="completed", extra={"visibleReport": True}),
        _make_entry(old_team, token_seed="old-team-1", state="completed", extra={"visibleReport": True}),
    ]
    patrol_dir = root / "assistant_patrol"
    original_segments = _write_ledger(patrol_dir, session_id="session-old", entries=old_entries)
    monkeypatch.setattr(native, "_PREVIOUS_SESSION_IDS", ("session-old",))

    calls = []
    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lambda **kw: calls.append(kw) or {"accepted": True})

    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert not any(runtime.reconcile().values())
    assert runtime.delivery_escalations == {"state": "clear", "unresolved": 0, "notice": ""}

    # Backup matches the exact pre-rotation ledger segment.
    backups = list(patrol_dir.glob("deliveries.rotated-*.json"))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding="utf-8")) == original_segments[0]

    # Active ledger is clean schemaVersion 2 bound to the new session.
    active_on_disk = json.loads((patrol_dir / "deliveries.json").read_text(encoding="utf-8"))
    assert active_on_disk == {"schemaVersion": 2, "agentId": "pa", "sessionId": "session", "entries": []}

    # Sealed history persists all prior eventIds, tokens (including history), and team keys.
    sealed_files = list(patrol_dir.glob("deliveries.sealed.*.json"))
    assert sealed_files == [patrol_dir / "deliveries.sealed.00000000.json"]
    sealed_doc = json.loads(sealed_files[0].read_text(encoding="utf-8"))
    assert sealed_doc["schemaVersion"] == 1
    assert sealed_doc["kind"] == "sealed_history"
    assert sealed_doc["agentId"] == "pa"
    assert len(sealed_doc["entries"]) == 3
    assert history_token in runtime._sealed_tokens

    # Historical dispatches are never re-delivered or re-checked as stale terminals.
    assert runtime.inspect(old_rows, now=10000)["wake"] == "none"
    assert calls == []
    stale_old = [{**old_rows[0], "lastError": {"code": "TEMP"}}]
    assert asyncio.run(runtime.refresh_stale_terminals(stale_old, now=100)) == {"attempted": 0}

    # Historical settled team_run stays in settled set passed to TeamPatrolObserver.
    captured_settled = []

    async def fake_team_refresh(*, settled, priority):
        captured_settled.append((set(settled), set(priority)))
        return []

    monkeypatch.setattr(runtime._teams, "refresh", fake_team_refresh)
    assert asyncio.run(runtime.refresh_team_runs()) == []
    assert captured_settled == [({("project-a", "team_run", "req-1")}, set())]

    # Brand-new dispatch in the new session IS admitted with a fresh token.
    assert runtime.inspect(all_rows, now=10000)["wake"] == "accepted"
    assert len(calls) == 1
    assert calls[0]["delivery_token"] not in runtime._sealed_tokens
    assert calls[0]["trigger_id"] == patrol._event(new_row)["eventId"]

    # Reopening keeps both sealed dedup and active entries without extra backups.
    runtime.close()
    reopened = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert len(reopened._sealed_entries) == 3
    assert len(reopened._state["entries"]) == 1
    assert reopened.inspect(old_rows, now=20000)["wake"] == "none"
    assert list(patrol_dir.glob("deliveries.rotated-*.json")) == backups


def test_multiple_rotations_preserve_cumulative_sealed_dedup(setup, monkeypatch):
    root, _, dispatch = setup
    row1, row2, row3 = _dispatch_row(1), _dispatch_row(2), _dispatch_row(3)
    monkeypatch.setattr(dispatch, "list_dispatches", lambda project_id=None: [row1, row2, row3])
    patrol_dir = root / "assistant_patrol"
    _write_ledger(patrol_dir, session_id="session-1", entries=[_make_entry(row1, token_seed="s1-1", state="completed")])

    # Rotate S1 -> S2
    monkeypatch.setattr(native, "_SESSION_ID", "session-2")
    monkeypatch.setattr(native, "_PREVIOUS_SESSION_IDS", ("session-1",))
    monkeypatch.setattr(native, "_projection", lambda: {"assistant": {"agentId": "pa", "directSessionId": "session-2"}})

    @contextmanager
    def cmd_s2():
        yield None, "session-2"

    monkeypatch.setattr(native, "_session_command", cmd_s2)
    calls = []
    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lambda **kw: calls.append(kw) or {"accepted": True})

    p2 = patrol.LauncherPatrol(root, "pa", "session-2", dispatch)
    assert p2.inspect([row1], now=10000)["wake"] == "none"
    assert p2.inspect([row1, row2], now=10000)["wake"] == "accepted"
    item2 = p2._state["entries"][0]
    item2["state"] = "completed"
    item2["visibleReport"] = True
    p2._save()
    p2.close()

    # Rotate S2 -> S3
    monkeypatch.setattr(native, "_SESSION_ID", "session-3")
    monkeypatch.setattr(native, "_PREVIOUS_SESSION_IDS", ("session-1", "session-2"))
    monkeypatch.setattr(native, "_projection", lambda: {"assistant": {"agentId": "pa", "directSessionId": "session-3"}})

    @contextmanager
    def cmd_s3():
        yield None, "session-3"

    monkeypatch.setattr(native, "_session_command", cmd_s3)

    p3 = patrol.LauncherPatrol(root, "pa", "session-3", dispatch)
    assert len(p3._sealed_entries) == 2
    assert p3.inspect([row1, row2], now=20000)["wake"] == "none"
    assert p3.inspect([row1, row2, row3], now=20000)["wake"] == "accepted"
    assert len(calls) == 2
    assert calls[-1]["trigger_id"] == patrol._event(row3)["eventId"]
    assert len(list(patrol_dir.glob("deliveries.rotated-*.json"))) == 2


def test_nonempty_ledger_with_unauthorized_session_id_raises_patrol_state_invalid(setup, monkeypatch):
    root, row, dispatch = setup
    patrol_dir = root / "assistant_patrol"
    _write_ledger(patrol_dir, session_id="stranger-session", entries=[_make_entry(row, token_seed="stranger-1")])
    raw_before = (patrol_dir / "deliveries.json").read_text(encoding="utf-8")
    monkeypatch.setattr(native, "_PREVIOUS_SESSION_IDS", ("session-old",))

    with pytest.raises(RuntimeError, match="^patrol_state_invalid$"):
        patrol.LauncherPatrol(root, "pa", "session", dispatch)

    assert (patrol_dir / "deliveries.json").read_text(encoding="utf-8") == raw_before
    assert not list(patrol_dir.glob("deliveries.rotated-*.json"))
    assert not list(patrol_dir.glob("deliveries.sealed*.json"))
    assert patrol.owner() is None


def test_corrupted_ledger_degrades_host_to_unavailable_without_blocking_chat(setup, monkeypatch):
    root, _, dispatch = setup
    patrol_dir = root / "assistant_patrol"
    patrol_dir.mkdir()
    monkeypatch.setattr(native, "_PREVIOUS_SESSION_IDS", ("session-old",))

    # Case 1: malformed entry inside an otherwise authorized rotated ledger.
    bad_ledger = {
        "schemaVersion": 2,
        "agentId": "pa",
        "sessionId": "session-old",
        "entries": [{"event": {}, "token": "not-a-hex-token", "state": "completed", "createdAt": 1}],
    }
    (patrol_dir / "deliveries.json").write_text(json.dumps(bad_ledger), encoding="utf-8")
    with pytest.raises(RuntimeError, match="^patrol_state_invalid$"):
        patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert not list(patrol_dir.glob("deliveries.rotated-*.json"))
    assert not list(patrol_dir.glob("deliveries.sealed*.json"))
    assert patrol.owner() is None

    # Case 2: corrupted sealed history file also fails closed.
    (patrol_dir / "deliveries.json").write_text(
        json.dumps({"schemaVersion": 2, "agentId": "pa", "sessionId": "session", "entries": []}),
        encoding="utf-8",
    )
    (patrol_dir / "deliveries.sealed.00000000.json").write_text(
        json.dumps({"schemaVersion": 1, "kind": "sealed_history", "agentId": "other", "entries": []}),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="^patrol_state_invalid$"):
        patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert patrol.owner() is None

    # Case 3: host lifespan degrades patrol to unavailable while chat still starts.
    class Store:
        def __init__(self, *args):
            pass

        def close(self):
            pass

    class Owner(host.NativeFacade):
        def bootstrap(self):
            self.assistant = {"agentId": "pa", "directSessionId": "session"}
            return {"assistant": self.assistant}

        def shutdown(self):
            return {"closed": True}

    class HostDispatch:
        async def heartbeat(self):
            return []

        def list_dispatches(self, project_id=None):
            return []

    monkeypatch.setattr(reminders, "LauncherReminders", Store)
    monkeypatch.setattr(legacy_reminder_receipts, "LegacyReminderReceipts", Store)
    app = host.create_app(native=Owner(root), token="private-test-token", dispatch=HostDispatch())

    async def run():
        async with app.router.lifespan_context(app):
            assert app.state.assistant == {"assistant": {"agentId": "pa", "directSessionId": "session"}}
            assert app.state.patrol is None
            assert app.state.patrol_status == {"state": "unavailable", "deliveryStates": {}}

    asyncio.run(run())


def test_empty_single_segment_ledger_keeps_existing_recovery_path(setup, monkeypatch):
    root, _, dispatch = setup
    patrol_dir = root / "assistant_patrol"
    patrol_dir.mkdir()
    original = {"schemaVersion": 2, "agentId": "pa", "sessionId": "unlisted-old-session", "entries": []}
    (patrol_dir / "deliveries.json").write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(native, "_PREVIOUS_SESSION_IDS", ())

    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert json.loads((patrol_dir / "deliveries.json").read_text(encoding="utf-8")) == {
        "schemaVersion": 2, "agentId": "pa", "sessionId": "session", "entries": [],
    }
    assert len(list(patrol_dir.glob("deliveries.empty-*.json"))) == 1
    assert not list(patrol_dir.glob("deliveries.rotated-*.json"))
    assert not list(patrol_dir.glob("deliveries.sealed*.json"))
    assert not any(runtime.reconcile().values())


def test_multi_segment_ledger_over_4096_entries_rotates_and_shards_sealed_history(setup, monkeypatch):
    root, _, dispatch = setup
    total = patrol._MAX_ENTRIES + 1  # 4097 entries across 2 segments
    rows = [_dispatch_row(i) for i in range(total)]
    entries = [_make_entry(rows[i], token_seed=f"seg-{i}", state="completed", created_at=1000.0 + i) for i in range(total)]
    patrol_dir = root / "assistant_patrol"
    original_segments = _write_ledger(patrol_dir, session_id="session-old", entries=entries)
    assert len(original_segments) == 2
    assert (patrol_dir / "deliveries.00000001.json").is_file()

    monkeypatch.setattr(native, "_PREVIOUS_SESSION_IDS", ("session-old",))
    new_row = _dispatch_row(total + 1)
    monkeypatch.setattr(dispatch, "list_dispatches", lambda project_id=None: [rows[0], rows[-1], new_row])
    calls = []
    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lambda **kw: calls.append(kw) or {"accepted": True})

    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert len(runtime._sealed_entries) == total
    assert len(runtime._sealed_event_ids) == total
    assert not (patrol_dir / "deliveries.00000001.json").exists()
    assert json.loads((patrol_dir / "deliveries.json").read_text(encoding="utf-8")) == {
        "schemaVersion": 2, "agentId": "pa", "sessionId": "session", "entries": [],
    }

    backups = sorted(patrol_dir.glob("deliveries.rotated-*.json"))
    assert len(backups) == 2
    backup_docs = [json.loads(path.read_text(encoding="utf-8")) for path in backups]
    assert all(seg in backup_docs for seg in original_segments)

    sealed_0 = patrol_dir / "deliveries.sealed.00000000.json"
    sealed_1 = patrol_dir / "deliveries.sealed.00000001.json"
    assert sealed_0.is_file() and sealed_1.is_file()
    assert len(json.loads(sealed_0.read_text(encoding="utf-8"))["entries"]) == patrol._MAX_ENTRIES
    assert len(json.loads(sealed_1.read_text(encoding="utf-8"))["entries"]) == 1

    # Both first and last historical entries are deduplicated; new entry wakes.
    assert runtime.inspect([rows[0], rows[-1]], now=10000)["wake"] == "none"
    assert runtime.inspect([rows[0], rows[-1], new_row], now=10000)["wake"] == "accepted"
    assert len(calls) == 1
    assert calls[0]["trigger_id"] == patrol._event(new_row)["eventId"]

    runtime.close()
    reopened = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert len(reopened._sealed_entries) == total
    assert len(reopened._state["entries"]) == 1


def test_non_terminal_entries_during_rotation_respect_old_journal_proof(setup, monkeypatch):
    root, _, dispatch = setup
    row_unsubmitted = _dispatch_row(1)
    row_cancelled_pre = _dispatch_row(2)
    row_recoverable = _dispatch_row(3)
    row_visible_failed = _dispatch_row(4)
    row_unknown = _dispatch_row(5)
    row_completed_in_journal = _dispatch_row(6)
    rows = [
        row_unsubmitted,
        row_cancelled_pre,
        row_recoverable,
        row_visible_failed,
        row_unknown,
        row_completed_in_journal,
    ]
    monkeypatch.setattr(dispatch, "list_dispatches", lambda project_id=None: list(rows))

    e_unsub = _make_entry(row_unsubmitted, token_seed="unsub", state="reserved", extra={"submissionStarted": False})
    e_cancel = _make_entry(row_cancelled_pre, token_seed="cancel", state="cancelled_pre_admission",
                           extra={"cancelProof": "not_submitted", "priorTurnId": ""})
    e_recov = _make_entry(row_recoverable, token_seed="recov", state="failed")
    e_vis_fail = _make_entry(row_visible_failed, token_seed="visfail", state="failed")
    e_unk = _make_entry(row_unknown, token_seed="unk", state="accepted")
    e_done = _make_entry(row_completed_in_journal, token_seed="done", state="accepted")

    patrol_dir = root / "assistant_patrol"
    _write_ledger(
        patrol_dir,
        session_id="session-old",
        entries=[e_unsub, e_cancel, e_recov, e_vis_fail, e_unk, e_done],
    )
    monkeypatch.setattr(native, "_PREVIOUS_SESSION_IDS", ("session-old",))

    old_journal = [
        *journal_events(e_recov["token"], e_recov["event"]["eventId"], "turn_failed", False),
        *journal_events(e_vis_fail["token"], e_vis_fail["event"]["eventId"], "turn_failed", True),
        *journal_events(e_done["token"], e_done["event"]["eventId"], "turn_completed", True),
    ]
    # Give each turn a distinct turn_id so _journal_state isolates them cleanly.
    for ev in old_journal[:3]:
        ev.turn_id = "turn-recov"
    for ev in old_journal[3:7]:
        ev.turn_id = "turn-visfail"
    for ev in old_journal[7:]:
        ev.turn_id = "turn-done"

    def load_journal(sid, *, project_root=None):
        if sid == "session-old":
            return list(old_journal)
        return []

    monkeypatch.setattr(journal_bridge, "load_session_conversation_events_cached", load_journal)
    calls = []
    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lambda **kw: calls.append(kw) or {"accepted": True})

    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    # All 6 prior tokens are sealed against reuse.
    for entry in (e_unsub, e_cancel, e_recov, e_vis_fail, e_unk, e_done):
        assert entry["token"] in runtime._sealed_tokens

    # Visible-failed, unknown, and journal-completed events are sealed and never replayed.
    assert runtime.inspect([row_visible_failed, row_unknown, row_completed_in_journal], now=10000)["wake"] == "none"
    assert calls == []

    # Never-admitted and provably recoverable entries are re-discovered and delivered with fresh tokens.
    assert runtime.inspect([row_unsubmitted], now=10000)["wake"] == "accepted"
    assert calls[-1]["delivery_token"] != e_unsub["token"]
    assert runtime.inspect([row_cancelled_pre], now=14000)["wake"] == "accepted"
    assert calls[-1]["delivery_token"] != e_cancel["token"]
    assert runtime.inspect([row_recoverable], now=18000)["wake"] == "accepted"
    assert calls[-1]["delivery_token"] != e_recov["token"]
    assert len(calls) == 3


def test_rotation_resumes_idempotently_after_mid_migration_write_failure(setup, monkeypatch):
    root, _, dispatch = setup
    monkeypatch.setattr(patrol, "_MAX_ENTRIES", 2)
    rows = [_dispatch_row(i) for i in range(3)]
    entries = [_make_entry(rows[i], token_seed=f"crash-{i}", state="completed") for i in range(3)]
    patrol_dir = root / "assistant_patrol"
    _write_ledger(patrol_dir, session_id="session-old", entries=entries, max_entries=2)
    monkeypatch.setattr(native, "_PREVIOUS_SESSION_IDS", ("session-old",))

    real_write = patrol.atomic_write_json
    active_path = patrol_dir / "deliveries.json"

    def fail_active_replace(target, *args, **kwargs):
        if target == active_path:
            raise OSError("simulated crash before active replace")
        return real_write(target, *args, **kwargs)

    monkeypatch.setattr(patrol, "atomic_write_json", fail_active_replace)
    with pytest.raises(OSError, match="simulated crash"):
        patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert patrol.owner() is None
    # Backups and sealed files were already written; segment 1 was already removed.
    assert len(list(patrol_dir.glob("deliveries.rotated-*.json"))) == 2
    assert (patrol_dir / "deliveries.sealed.00000000.json").is_file()
    assert (patrol_dir / "deliveries.sealed.00000001.json").is_file()
    assert not (patrol_dir / "deliveries.00000001.json").exists()

    # Recovery on next startup completes cleanly with zero duplicates and same backups.
    monkeypatch.setattr(patrol, "atomic_write_json", real_write)
    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert len(runtime._sealed_entries) == 3
    assert len(runtime._sealed_event_ids) == 3
    assert len(list(patrol_dir.glob("deliveries.rotated-*.json"))) == 2
    assert json.loads(active_path.read_text(encoding="utf-8")) == {
        "schemaVersion": 2, "agentId": "pa", "sessionId": "session", "entries": [],
    }


def test_extract_previous_direct_session_ids_and_directory_fallback(setup, monkeypatch):
    root, row, dispatch = setup
    assert native._extract_previous_direct_session_ids(
        {
            "agentId": "pa",
            "status": "active",
            "directSessionId": "session",
            "metadata": {
                "previousDirectSessionIds": ["session-1", "session", "bad\nid", "session-2", "session-1"],
                "directSessionRotation": {
                    "previousSessionId": "session-3",
                    "currentSessionId": "session",
                },
            },
        },
        agent_id="pa",
        session_id="session",
    ) == ("session-1", "session-2", "session-3")

    # Wrong agent, inactive, or mismatched directSessionId fail closed.
    assert native._extract_previous_direct_session_ids(
        {"agentId": "other", "status": "active", "directSessionId": "session",
         "metadata": {"previousDirectSessionIds": ["session-1"]}},
        agent_id="pa",
        session_id="session",
    ) == ()
    assert native._extract_previous_direct_session_ids(
        {"agentId": "pa", "status": "archived", "directSessionId": "session",
         "metadata": {"previousDirectSessionIds": ["session-1"]}},
        agent_id="pa",
        session_id="session",
    ) == ()

    # Directory fallback works when native._PREVIOUS_SESSION_IDS is empty and root matches.
    patrol_dir = root / "assistant_patrol"
    _write_ledger(patrol_dir, session_id="session-dir", entries=[_make_entry(row, token_seed="dir-1")])
    monkeypatch.setattr(native, "_PREVIOUS_SESSION_IDS", ())
    fake_registry = root / "agents.json"
    fake_registry.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(directory, "_active_project_root", lambda: root)
    monkeypatch.setattr(directory, "registry_path", lambda *a, **kw: fake_registry)
    monkeypatch.setattr(
        directory,
        "get_agent",
        lambda aid, include_archived=False: {
            "agentId": aid,
            "status": "active",
            "directSessionId": "session",
            "metadata": {"previousDirectSessionIds": ["session-dir"]},
        },
    )

    runtime = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert patrol._event(row)["eventId"] in runtime._sealed_event_ids
    assert len(list(patrol_dir.glob("deliveries.rotated-*.json"))) == 1


def test_bootstrap_tolerates_positional_only_or_failing_get_agent_for_previous_sessions(tmp_path, monkeypatch):
    assert native._extract_previous_direct_session_ids(None, agent_id="pa", session_id="session") == ()

    root = tmp_path.resolve()
    fake_runtime = SimpleNamespace(
        directory_store_project_root=lambda: None,
        initialize_session_directory_runtime=lambda **_kw: SimpleNamespace(status="ready"),
        shutdown_session_directory_runtime=lambda **_kw: None,
    )
    fake_sessions = SimpleNamespace(
        PROJECT_ROOT=root,
        begin_session_service_lifecycle=lambda: {"opened": True},
        shutdown_session_service=lambda **_kw: {"closed": True},
        default_session_llm_bindings=dict,
        SessionNotFoundError=RuntimeError,
    )
    state = {"session_id": "sess-old"}

    def _get_pa():
        return {"assistant": {"agentId": "pa-1", "directSessionId": state["session_id"]}}

    def _rotate(*, list_dispatches=None):
        state["session_id"] = "sess-new"
        return {"rotated": True, "assistant": {"agentId": "pa-1", "directSessionId": "sess-new"}}

    fake_personal = SimpleNamespace(
        get_personal_assistant=_get_pa,
        create_personal_assistant=lambda **_kw: _get_pa(),
        maybe_rotate_personal_assistant_session_on_bootstrap=_rotate,
    )

    monkeypatch.setattr(native, "assistant_native_root", lambda: root)
    monkeypatch.setattr(native, "_configure_tool_budgets", lambda: None)
    monkeypatch.setattr(
        "core.web.services.session.startup_recovery.recover_interrupted_session_turns_on_startup",
        lambda **_kw: None,
    )

    # Case 1: positional-only get_agent stub (no keyword args) populates _PREVIOUS_SESSION_IDS.
    fake_directory = SimpleNamespace(
        PROJECT_ROOT=root,
        get_agent=lambda _aid: {
            "agentId": _aid,
            "status": "active",
            "directSessionId": "sess-new",
            "metadata": {"previousDirectSessionIds": ["sess-old"]},
        },
    )
    monkeypatch.setattr(native, "_services", lambda: (fake_directory, fake_personal, fake_sessions, fake_runtime))
    monkeypatch.setattr(native, "_STARTED", False)
    monkeypatch.setattr(native, "_SESSION_ID", "")
    monkeypatch.setattr(native, "_AGENT_ID", "")
    monkeypatch.setattr(native, "_PREVIOUS_SESSION_IDS", ())
    monkeypatch.setattr(native, "_OFFLINE_MIGRATION", False)

    projected = native.bootstrap(root, list_dispatches=lambda: [])
    assert projected["assistant"]["directSessionId"] == "sess-new"
    assert native._PREVIOUS_SESSION_IDS == ("sess-old",)

    # Case 2: get_agent raising during previous-session lookup degrades to () without breaking bootstrap.
    state["session_id"] = "sess-old"
    get_calls = 0

    def _failing_get_agent(_aid):
        nonlocal get_calls
        get_calls += 1
        if get_calls >= 2:
            raise RuntimeError("directory temporarily unavailable")
        return None

    fake_directory.get_agent = _failing_get_agent
    monkeypatch.setattr(native, "_STARTED", False)
    monkeypatch.setattr(native, "_SESSION_ID", "")
    monkeypatch.setattr(native, "_AGENT_ID", "")
    monkeypatch.setattr(native, "_PREVIOUS_SESSION_IDS", ("stale-id",))
    monkeypatch.setattr(native, "_OFFLINE_MIGRATION", False)

    projected = native.bootstrap(root, list_dispatches=lambda: [])
    assert projected["assistant"]["directSessionId"] == "sess-new"
    assert native._PREVIOUS_SESSION_IDS == ()
