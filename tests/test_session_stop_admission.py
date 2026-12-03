"""Stop, native turn identity and queue admission share one ordering boundary."""

from contextlib import contextmanager
from pathlib import Path
from threading import Event, Lock

import pytest

from core.chat.conversation_ledger import append_conversation_event, conversation_ledger_path, load_conversation_events
from core.runtime_manager.work_run_store import WorkRunStore
from core.ui.chat_state import load_session_chat_state, save_session_chat_state
from core.web.services import session_service as s
from core.web.services.session import control, live_output, queued_turns
from core.web.services.session_turn_scheduler import SessionTurnScheduler


@pytest.fixture
def isolated_session(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(s, "_WORK_RUN_STORE", WorkRunStore(root=tmp_path / "work_runs"))
    monkeypatch.setattr(s, "_record_chat_next_state_signal", lambda **kwargs: None)
    monkeypatch.setattr(control, "_record_session_stop_stage", lambda *args, **kwargs: None)
    monkeypatch.setattr(control, "_arm_stop_settlement_watchdog", lambda *args, **kwargs: None)
    save_session_chat_state(tmp_path, "session-stop-order", {
        "conversation_id": "session-stop-order", "queued_turns": [],
    })
    return "session-stop-order"


def test_public_stop_freezes_queue_before_waking_worker(isolated_session, monkeypatch):
    session_id = isolated_session
    controller = s.SessionTurnControl(session_id=session_id, turn_id="turn-a")
    monkeypatch.setattr(s, "_is_session_running", lambda sid: True)
    monkeypatch.setattr(s, "_get_session_turn_control", lambda sid: controller)
    monkeypatch.setattr(s, "_cancel_queued_session_turn", lambda *args: False)
    observed = []
    request_stop = controller.request_stop

    def worker_wakes(reason):
        observed.append(queued_turns.session_queue_hold_active(session_id))
        request_stop(reason)

    monkeypatch.setattr(controller, "request_stop", worker_wakes)
    result = control.request_stop_session_turn(
        session_id, expected_turn_id="turn-a", fast_ack=True, cascade=False, freeze_queue=True,
    )
    assert observed == [True]
    assert result["currentPhase"] == "stopping"
    assert result["activeTurnId"] == "turn-a"


def test_idle_stop_only_cancels_its_requested_native_turn(isolated_session, monkeypatch):
    monkeypatch.setattr(s, "_is_session_running", lambda sid: False)
    monkeypatch.setattr(s, "_get_session_turn_control", lambda sid: None)
    cancelled = []
    monkeypatch.setattr(s, "_cancel_queued_session_turn", lambda sid, tid: cancelled.append(tid) or True)
    result = control.request_stop_session_turn(
        isolated_session, expected_turn_id="turn-a", fast_ack=True, cascade=False,
    )
    assert cancelled == ["turn-a"]
    assert result["queuedTurnCancelled"] is True


def test_stale_stop_cannot_touch_new_controller_before_running_marker(isolated_session, monkeypatch):
    controller = s.SessionTurnControl(session_id=isolated_session, turn_id="turn-b")
    monkeypatch.setattr(s, "_is_session_running", lambda sid: False)
    monkeypatch.setattr(s, "_get_session_turn_control", lambda sid: controller)
    cancelled = []
    monkeypatch.setattr(s, "_cancel_queued_session_turn", lambda sid, tid: cancelled.append(tid) or True)
    with pytest.raises(s.SessionBusyError):
        control.request_stop_session_turn(
            isolated_session, expected_turn_id="turn-a", fast_ack=True, cascade=False,
        )
    assert cancelled == []
    assert not controller.stop_requested


def test_stop_cancellation_runs_inside_session_admission(isolated_session, monkeypatch):
    held = []

    @contextmanager
    def admit(sid):
        held.append(sid)
        try:
            yield
        finally:
            held.pop()

    monkeypatch.setattr(s, "_session_submit_admit_lock", admit)
    monkeypatch.setattr(s, "_is_session_running", lambda sid: False)
    monkeypatch.setattr(s, "_get_session_turn_control", lambda sid: None)

    def cancel(sid, tid):
        assert held == [sid]
        return True

    monkeypatch.setattr(s, "_cancel_queued_session_turn", cancel)
    control.request_stop_session_turn(isolated_session, expected_turn_id="turn-a", cascade=False)
    assert not held


def test_drain_rechecks_hold_after_acquiring_admission(isolated_session, monkeypatch):
    session_id = isolated_session
    claimed = []

    @contextmanager
    def stop_wins_admission(sid):
        queued_turns.set_session_queue_hold(sid, turn_id="turn-a")
        yield

    monkeypatch.setattr(s, "_session_submit_admit_lock", stop_wins_admission)
    monkeypatch.setattr(queued_turns, "_claim_drain_batch", lambda sid: claimed.append(sid) or [])
    monkeypatch.setattr(queued_turns, "_schedule_session_queued_turn_drain_continuation", lambda sid: None)
    assert queued_turns.drain_session_queued_turns(session_id) is False
    assert claimed == []
    assert load_session_chat_state(s.PROJECT_ROOT, session_id)["queued_turn_hold"]["turnId"] == "turn-a"


@pytest.mark.parametrize("b_admission", [s.EVENT_USER_MESSAGE, s.EVENT_TURN_STARTED])
@pytest.mark.parametrize("b_finished", [False, True])
def test_old_stop_snapshot_only_closes_its_turn_after_new_admission(
    isolated_session, monkeypatch, b_admission, b_finished,
):
    session_id = isolated_session
    append_conversation_event(s.PROJECT_ROOT, session_id, "turn-a", s.EVENT_TURN_STARTED, status="running")
    append_conversation_event(s.PROJECT_ROOT, session_id, "turn-b", b_admission, status="running")
    b_state = load_session_chat_state(s.PROJECT_ROOT, session_id)
    if b_finished:
        append_conversation_event(s.PROJECT_ROOT, session_id, "turn-b", s.EVENT_TURN_COMPLETED, status="completed")
        b_state.update(last_turn_status="ready", last_turn_terminal_turn_id="turn-b")
    else:
        b_state.update(last_turn_status="running")
    save_session_chat_state(s.PROJECT_ROOT, session_id, b_state)
    live_b = s.SessionLiveOutputState(session_id=session_id, turn_id="turn-b", content="B output")
    monkeypatch.setattr(live_output, "_SESSION_LIVE_OUTPUTS", {session_id: live_b})
    work_runs = []
    write_work_run = s._persist_chat_turn_work_run
    monkeypatch.setattr(s, "_persist_chat_turn_work_run", lambda **row: work_runs.append(row) or write_work_run(**row))
    monkeypatch.setattr(s, "_record_session_cycle_message", lambda *args, **kwargs: None)

    snapshot = {"turnId": "turn-a", "stopReason": "user_stop"}
    control._persist_session_interrupted_snapshot(session_id, snapshot, lang="en")
    assert load_session_chat_state(s.PROJECT_ROOT, session_id) == b_state
    assert s._snapshot_session_live_output(session_id) == live_b
    control._persist_session_interrupted_snapshot(session_id, snapshot, lang="en")

    events = load_conversation_events(s.PROJECT_ROOT, session_id)
    a_events = [event for event in events if event.turn_id == "turn-a"]
    assert [event.event_type for event in a_events] == [s.EVENT_TURN_STARTED, s.EVENT_TURN_INTERRUPTED]
    assert a_events[-1].status == "stopped"
    assert "B output" not in str(a_events[-1].payload)
    assert [(row["turn_id"], row["status"]) for row in work_runs] == [("turn-a", "stopped")]
    assert load_session_chat_state(s.PROJECT_ROOT, session_id) == b_state
    assert s._snapshot_session_live_output(session_id) == live_b


@pytest.mark.parametrize("location", ["current", "queued", "superseded"])
@pytest.mark.parametrize("failed_operation", ["journal_read", "terminal_append"])
def test_stop_snapshot_does_not_write_work_run_without_journal_evidence(
    isolated_session, monkeypatch, failed_operation, location,
):
    session_id = isolated_session
    append_conversation_event(s.PROJECT_ROOT, session_id, "turn-a", s.EVENT_TURN_STARTED, status="running")
    if location == "superseded":
        append_conversation_event(s.PROJECT_ROOT, session_id, "turn-b", s.EVENT_USER_MESSAGE, status="queued")
    elif location == "queued":
        live_a = s.SessionLiveOutputState(session_id=session_id, turn_id="turn-a", stage="queued")
        monkeypatch.setattr(live_output, "_SESSION_LIVE_OUTPUTS", {session_id: live_a})
    if failed_operation == "journal_read":
        def fail_journal_read(sid):
            raise OSError("Unavailable Journal")

        monkeypatch.setattr(s, "_load_session_conversation_events_cached", fail_journal_read)
        error = OSError
    else:
        append_event = s._append_session_conversation_event
        monkeypatch.setattr(s, "_append_session_conversation_event", lambda sid, tid, kind, **kwargs: (
            None if kind == s.EVENT_TURN_INTERRUPTED else append_event(sid, tid, kind, **kwargs)
        ))
        error = RuntimeError

    work_runs = []
    monkeypatch.setattr(s, "_persist_chat_turn_work_run", lambda **row: work_runs.append(row))
    stages = []
    monkeypatch.setattr(control, "_record_session_stop_stage", lambda sid, tid, stage, **kwargs: stages.append(stage))
    before = load_session_chat_state(s.PROJECT_ROOT, session_id)
    with pytest.raises(error):
        control._persist_session_interrupted_snapshot(session_id, {"turnId": "turn-a"}, lang="en")
    assert work_runs == []
    assert control.SESSION_STOP_STAGE_SNAPSHOT_PERSISTED not in stages
    assert load_session_chat_state(s.PROJECT_ROOT, session_id) == before
    assert all(event.event_type != s.EVENT_TURN_INTERRUPTED for event in load_conversation_events(s.PROJECT_ROOT, session_id))


@pytest.mark.parametrize("location", ["current", "queued", "superseded"])
def test_retry_stop_snapshot_repairs_work_run_after_terminal_commit(isolated_session, monkeypatch, location):
    session_id = isolated_session
    append_conversation_event(s.PROJECT_ROOT, session_id, "turn-a", s.EVENT_TURN_STARTED, status="running")
    s._persist_chat_turn_work_run(session_id=session_id, turn_id="turn-a", status="running")
    if location == "superseded":
        append_conversation_event(s.PROJECT_ROOT, session_id, "turn-b", s.EVENT_TURN_STARTED, status="running")
        s._persist_chat_turn_work_run(session_id=session_id, turn_id="turn-b", status="running")
    elif location == "queued":
        live_a = s.SessionLiveOutputState(session_id=session_id, turn_id="turn-a", stage="queued")
        monkeypatch.setattr(live_output, "_SESSION_LIVE_OUTPUTS", {session_id: live_a})
    before_b = s._WORK_RUN_STORE.load_snapshot("chat_turn", "turn-b")
    before_state = load_session_chat_state(s.PROJECT_ROOT, session_id)
    write_work_run = s._persist_chat_turn_work_run
    calls = []

    def fail_once(**row):
        calls.append(row["turn_id"])
        if len(calls) == 1:
            raise OSError("Unavailable WorkRun")
        write_work_run(**row)

    monkeypatch.setattr(s, "_persist_chat_turn_work_run", fail_once)
    snapshot = {"turnId": "turn-a", "stopReason": "user_stop"}
    with pytest.raises(OSError):
        control._persist_session_interrupted_snapshot(session_id, snapshot, lang="en")
    first_events = load_conversation_events(s.PROJECT_ROOT, session_id)
    assert sum(event.event_type == s.EVENT_TURN_INTERRUPTED for event in first_events) == 1
    assert s._WORK_RUN_STORE.load_snapshot("chat_turn", "turn-a")["status"] == "running"

    for _ in range(2):
        control._persist_session_interrupted_snapshot(session_id, snapshot, lang="en")

    assert load_conversation_events(s.PROJECT_ROOT, session_id) == first_events
    assert calls == ["turn-a", "turn-a"]
    assert s._WORK_RUN_STORE.load_snapshot("chat_turn", "turn-a")["status"] == "stopped"
    assert s._WORK_RUN_STORE.load_snapshot("chat_turn", "turn-b") == before_b
    if location == "superseded":
        assert load_session_chat_state(s.PROJECT_ROOT, session_id) == before_state
    elif location == "queued":
        row = load_session_chat_state(s.PROJECT_ROOT, session_id)
        assert [notice["turnId"] for notice in row["runtime_notices"]] == ["turn-a"]


@pytest.mark.parametrize("event_type,status", [(s.EVENT_TURN_COMPLETED, "completed"), (s.EVENT_TURN_FAILED, "failed")])
def test_stop_snapshot_preserves_existing_terminal_verdict(isolated_session, event_type, status):
    session_id = isolated_session
    append_conversation_event(s.PROJECT_ROOT, session_id, "turn-a", s.EVENT_TURN_STARTED, status="running")
    append_conversation_event(s.PROJECT_ROOT, session_id, "turn-a", event_type, status=status)
    s._persist_chat_turn_work_run(session_id=session_id, turn_id="turn-a", status=status)
    before_events = load_conversation_events(s.PROJECT_ROOT, session_id)
    before_work_run = s._WORK_RUN_STORE.load_snapshot("chat_turn", "turn-a")

    control._persist_session_interrupted_snapshot(session_id, {"turnId": "turn-a"}, lang="en")

    assert load_conversation_events(s.PROJECT_ROOT, session_id) == before_events
    assert s._WORK_RUN_STORE.load_snapshot("chat_turn", "turn-a") == before_work_run


def test_superseded_snapshot_preserves_other_backend_checkpoint(isolated_session, monkeypatch, tmp_path):
    session_id = isolated_session
    checkpoint_path = tmp_path / "live_output.json"
    monkeypatch.setattr(s, "_session_live_output_checkpoint_path", lambda sid: checkpoint_path)
    monkeypatch.setattr(s, "_persist_chat_turn_work_run", lambda **row: None)
    append_conversation_event(s.PROJECT_ROOT, session_id, "turn-a", s.EVENT_TURN_STARTED, status="running")
    append_conversation_event(s.PROJECT_ROOT, session_id, "turn-b", s.EVENT_TURN_STARTED, status="running")
    live_a = s.SessionLiveOutputState(session_id=session_id, turn_id="turn-a", content="A output")
    live_b = s.SessionLiveOutputState(session_id=session_id, turn_id="turn-b", content="B output")
    monkeypatch.setattr(live_output, "_SESSION_LIVE_OUTPUTS", {session_id: live_a})
    s._write_session_live_output_checkpoint(session_id, live_b, force=True)
    before = checkpoint_path.read_bytes()

    for _ in range(2):
        control._persist_session_interrupted_snapshot(session_id, {"turnId": "turn-a"}, lang="en")
        assert s._snapshot_session_live_output(session_id) is None
        assert checkpoint_path.read_bytes() == before


def test_snapshot_fences_live_read_and_mutation_with_admission(isolated_session, monkeypatch):
    session_id = isolated_session
    append_conversation_event(s.PROJECT_ROOT, session_id, "turn-a", s.EVENT_TURN_STARTED, status="running")
    entered = Event()
    real_admit = s._session_submit_admit_lock

    @contextmanager
    def admit(sid):
        with real_admit(sid):
            entered.set()
            try:
                yield
            finally:
                entered.clear()

    def snapshot(sid):
        assert entered.is_set()

    def work_run(**row):
        assert entered.is_set()

    monkeypatch.setattr(s, "_session_submit_admit_lock", admit)
    monkeypatch.setattr(s, "_snapshot_session_live_output", snapshot)
    monkeypatch.setattr(s, "_persist_chat_turn_work_run", work_run)
    monkeypatch.setattr(s, "_record_session_cycle_message", lambda *args, **kwargs: None)
    control._persist_session_interrupted_snapshot(session_id, {"turnId": "turn-a"}, lang="en")


@pytest.mark.parametrize("b_finished", [False, True])
def test_idle_public_stop_does_not_hold_queue_for_another_native_turn(
    isolated_session, monkeypatch, b_finished,
):
    session_id = isolated_session
    append_conversation_event(s.PROJECT_ROOT, session_id, "turn-a", s.EVENT_TURN_STARTED, status="running")
    append_conversation_event(s.PROJECT_ROOT, session_id, "turn-b", s.EVENT_USER_MESSAGE, status="queued")
    if b_finished:
        append_conversation_event(s.PROJECT_ROOT, session_id, "turn-b", s.EVENT_TURN_COMPLETED, status="completed")
    # B belongs to a different backend when it is still active. This backend
    # sees the shared native Journal and has neither its running flag nor control.
    monkeypatch.setattr(s, "get_session_detail", lambda sid: {"id": sid})
    monkeypatch.setattr(s, "_SESSION_TURN_SCHEDULER", _test_scheduler())
    with pytest.raises(s.SessionBusyError):
        control.request_stop_session_turn(
            session_id, expected_turn_id="turn-a", fast_ack=True, cascade=False, freeze_queue=True,
        )
    assert not queued_turns.session_queue_hold_active(session_id)


def test_worker_cleanup_between_initial_stop_reads_does_not_resurrect_turn(isolated_session, monkeypatch):
    session_id = isolated_session
    controller = s.SessionTurnControl(session_id=session_id, turn_id="turn-a")
    monkeypatch.setattr(s, "_RUNNING_SESSIONS_LOCK", Lock())
    monkeypatch.setattr(s, "_RUNNING_SESSION_IDS", {session_id})
    monkeypatch.setattr(s, "_SESSION_ACTIVE_TURN_IDS", {session_id: "turn-a"})
    monkeypatch.setattr(s, "_SESSION_ACTIVE_TURN_LEASES", {})
    monkeypatch.setattr(s, "_SESSION_TURN_CONTROLS", {session_id: controller})
    monkeypatch.setattr(s, "_schedule_session_queued_turn_drain", lambda sid: None)
    monkeypatch.setattr(s, "notify_parent_session_of_child_return", lambda *args, **kwargs: None)
    monkeypatch.setattr(s, "_active_chat_turn_id_for_session", lambda sid: "")
    monkeypatch.setattr(s, "get_session_detail", lambda sid: {"id": sid})
    append_conversation_event(s.PROJECT_ROOT, session_id, "turn-a", s.EVENT_TURN_STARTED, status="running")
    get_controller = s._get_session_turn_control

    def get_after_worker_cleanup(sid):
        append_conversation_event(s.PROJECT_ROOT, sid, "turn-a", s.EVENT_TURN_COMPLETED, status="completed")
        s._set_session_running(sid, False, turn_id="turn-a")
        s._clear_session_turn_control(sid, turn_id="turn-a")
        return get_controller(sid)

    monkeypatch.setattr(s, "_get_session_turn_control", get_after_worker_cleanup)
    try:
        control.request_stop_session_turn(
            session_id, expected_turn_id="turn-a", fast_ack=True, cascade=False, freeze_queue=True,
        )
    except s.SessionBusyError:
        pass
    assert not s._is_session_running(session_id)
    assert session_id not in s._SESSION_ACTIVE_TURN_IDS
    assert get_controller(session_id) is None
    assert not queued_turns.session_queue_hold_active(session_id)


@pytest.fixture
def missing_controller_session(isolated_session, monkeypatch):
    session_id = isolated_session
    append_conversation_event(s.PROJECT_ROOT, session_id, "historical", s.EVENT_TURN_STARTED, status="running")
    append_conversation_event(s.PROJECT_ROOT, session_id, "historical", s.EVENT_TURN_COMPLETED, status="completed")
    monkeypatch.setattr(s, "_RUNNING_SESSIONS_LOCK", Lock())
    monkeypatch.setattr(s, "_RUNNING_SESSION_IDS", {session_id})
    monkeypatch.setattr(s, "_SESSION_ACTIVE_TURN_IDS", {session_id: "turn-a"})
    monkeypatch.setattr(s, "_SESSION_ACTIVE_TURN_LEASES", {})
    monkeypatch.setattr(s, "_SESSION_TURN_CONTROLS", {})
    monkeypatch.setattr(s, "_schedule_session_queued_turn_drain", lambda sid: None)
    monkeypatch.setattr(s, "notify_parent_session_of_child_return", lambda *args, **kwargs: None)
    s._persist_chat_turn_work_run(session_id=session_id, turn_id="turn-a", status="running")

    pending = []
    monkeypatch.setattr(control, "_persist_interrupted_snapshot_async", lambda svc, sid, snapshot, *, lang: pending.append(snapshot))
    return session_id, pending


@pytest.mark.parametrize("new_admission", [None, s.EVENT_USER_MESSAGE, s.EVENT_TURN_STARTED])
def test_missing_controller_restored_against_historical_journal(missing_controller_session, new_admission):
    session_id, pending = missing_controller_session
    response = control.request_stop_session_turn(
        session_id, expected_turn_id="turn-a", fast_ack=True, cascade=False, freeze_queue=True,
    )
    assert response["activeTurnId"] == "turn-a"
    assert not s._is_session_running(session_id)
    assert s._get_session_turn_control(session_id).snapshot()["releasedToUser"]

    if new_admission is not None:
        with s._session_submit_admit_lock(session_id):
            append_conversation_event(s.PROJECT_ROOT, session_id, "turn-b", new_admission, status="running")
            newer_state = load_session_chat_state(s.PROJECT_ROOT, session_id)
            newer_state.update(last_turn_status="running", last_turn_terminal_turn_id="historical")
            save_session_chat_state(s.PROJECT_ROOT, session_id, newer_state)
    control._persist_session_interrupted_snapshot(session_id, pending[0], lang="en")

    events = [event for event in load_conversation_events(s.PROJECT_ROOT, session_id) if event.turn_id == "turn-a"]
    assert events[-1].event_type == s.EVENT_TURN_INTERRUPTED
    assert s._WORK_RUN_STORE.load_snapshot("chat_turn", "turn-a")["status"] == "stopped"
    if new_admission is None:
        assert [event.event_type for event in events] == [s.EVENT_ASSISTANT_MESSAGE, s.EVENT_TURN_INTERRUPTED]
        assert load_session_chat_state(s.PROJECT_ROOT, session_id)["last_turn_terminal_turn_id"] == "turn-a"
    else:
        assert [event.event_type for event in events] == [s.EVENT_TURN_INTERRUPTED]
        assert load_session_chat_state(s.PROJECT_ROOT, session_id) == newer_state


def test_recovery_cursor_keeps_watermark_after_empty_journal_rewrite(missing_controller_session):
    from core.chat.turn_journal import rewrite_turn_events

    session_id, _ = missing_controller_session
    cursor = control.latest_turn_sequence(s.PROJECT_ROOT, session_id, strict=True)
    assert cursor > 0
    rewrite_turn_events(s.PROJECT_ROOT, session_id, [])
    assert control.latest_turn_sequence(s.PROJECT_ROOT, session_id, strict=True) == cursor


@pytest.mark.parametrize("read_target", ["journal", "watermark"])
def test_missing_controller_journal_read_failure_is_retryable(missing_controller_session, monkeypatch, read_target):
    session_id, pending = missing_controller_session
    journal_path = conversation_ledger_path(s.PROJECT_ROOT, session_id)
    unreadable_path = journal_path if read_target == "journal" else journal_path.with_name(f"{journal_path.name}.watermark")
    before_events = load_conversation_events(s.PROJECT_ROOT, session_id)
    before_work_run = s._WORK_RUN_STORE.load_snapshot("chat_turn", "turn-a")
    path_open = Path.open
    failed_reads = []
    sent_signals = []
    monkeypatch.setattr(s, "_record_chat_next_state_signal", lambda **signal: sent_signals.append(signal))

    def deny_journal_read(path, mode="r", *args, **kwargs):
        if path == unreadable_path and mode.startswith("r"):
            failed_reads.append(path)
            assert not s._RUNNING_SESSIONS_LOCK.locked()
            assert s._get_session_turn_control(session_id) is None
            raise PermissionError("temporarily unavailable Journal")
        return path_open(path, mode, *args, **kwargs)

    def stop():
        return control.request_stop_session_turn(
            session_id, expected_turn_id="turn-a", fast_ack=True, cascade=False, freeze_queue=True,
        )

    with monkeypatch.context() as denied:
        denied.setattr(Path, "open", deny_journal_read)
        with pytest.raises(s.SessionBusyError) as exc_info:
            stop()

    assert failed_reads and isinstance(exc_info.value.__cause__, PermissionError)
    assert s._is_session_running(session_id)
    assert s._current_session_turn_id(session_id) == "turn-a"
    assert s._get_session_turn_control(session_id) is None
    assert not queued_turns.session_queue_hold_active(session_id)
    assert not pending and not sent_signals
    assert load_conversation_events(s.PROJECT_ROOT, session_id) == before_events
    assert s._WORK_RUN_STORE.load_snapshot("chat_turn", "turn-a") == before_work_run

    assert stop()["activeTurnId"] == "turn-a"
    assert len(pending) == 1 and len(sent_signals) == 1
    control._persist_session_interrupted_snapshot(session_id, pending[0], lang="en")
    events = [event for event in load_conversation_events(s.PROJECT_ROOT, session_id) if event.turn_id == "turn-a"]
    assert [event.event_type for event in events] == [s.EVENT_ASSISTANT_MESSAGE, s.EVENT_TURN_INTERRUPTED]
    assert s._WORK_RUN_STORE.load_snapshot("chat_turn", "turn-a")["status"] == "stopped"


@pytest.mark.parametrize("replacement", ["", "turn-b"])
def test_missing_controller_rechecks_registry_after_journal_read(missing_controller_session, monkeypatch, replacement):
    session_id, pending = missing_controller_session
    journal_path = conversation_ledger_path(s.PROJECT_ROOT, session_id)
    path_open = Path.open
    registry_changed = False

    def open_after_registry_change(path, mode="r", *args, **kwargs):
        nonlocal registry_changed
        if path == journal_path and mode == "rb" and not registry_changed:
            registry_changed = True
            assert not s._RUNNING_SESSIONS_LOCK.locked()
            if replacement:
                s._set_session_running(session_id, True, turn_id=replacement)
            else:
                s._set_session_running(session_id, False, turn_id="turn-a")
        return path_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_after_registry_change)
    with pytest.raises(s.SessionBusyError):
        control.request_stop_session_turn(
            session_id, expected_turn_id="turn-a", fast_ack=True, cascade=False, freeze_queue=True,
        )
    assert registry_changed
    assert s._current_session_turn_id(session_id) == replacement
    assert s._get_session_turn_control(session_id) is None
    assert not queued_turns.session_queue_hold_active(session_id)
    assert not pending


def _test_scheduler():
    return SessionTurnScheduler(
        agent_key_for_context=lambda context: "agent",
        max_active_per_agent=1,
        now=lambda: 1.0,
        record_event=lambda *args: None,
        mark_queued=lambda *args: None,
        mark_dequeued=lambda *args: None,
        is_session_running=lambda sid: False,
        is_session_turn_current=lambda sid, tid: True,
    )


def test_trusted_idle_stop_cancels_jobs_behind_released_controller(isolated_session, monkeypatch):
    session_id = isolated_session
    released_a = s.SessionTurnControl(session_id=session_id, turn_id="turn-a")
    released_a.mark_released_to_user()
    monkeypatch.setattr(s, "_SESSION_TURN_CONTROLS", {session_id: released_a})
    monkeypatch.setattr(s, "get_session_detail", lambda sid: {"id": sid})
    scheduler = _test_scheduler()
    monkeypatch.setattr(s, "_SESSION_TURN_SCHEDULER", scheduler)

    def enqueue(sid, tid):
        scheduler.schedule({"session_id": sid, "turn_id": tid}, submit=lambda row: None, release=lambda row: None)

    enqueue("session-blocker", "turn-blocker")
    enqueue(session_id, "turn-b")
    details = control.request_stop_session_turn(session_id, cascade=False)

    assert details["queuedTurnCancelled"] is True
    assert not scheduler.cancel_session_turn(session_id, "turn-b")
    assert not released_a.stop_requested
