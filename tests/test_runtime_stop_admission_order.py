"""Restart harvest and ordinary submission acquire Session locks in one order."""

from contextlib import contextmanager
from threading import Event, RLock, Thread, current_thread

import pytest

from core.chat import turn_journal
from core.web.services import runtime_service, session_service


@pytest.mark.parametrize("terminal_exists", [False, True])
def test_restart_stop_never_waits_for_admission_while_holding_chat_lock(monkeypatch, terminal_exists):
    admission, chat = RLock(), RLock()
    ordinary_owns_admission, harvest_needs_admission = Event(), Event()
    ordinary_saved, harvest_saved = Event(), Event()
    errors = []

    @contextmanager
    def admit(session_id):
        if current_thread().name == "test-harvest":
            harvest_needs_admission.set()
        if not admission.acquire(timeout=1):
            raise RuntimeError("Session admission/chat lock inversion")
        try:
            yield
        finally:
            admission.release()

    controller = session_service.SessionTurnControl(session_id="session-lock-order", turn_id="turn-a")
    monkeypatch.setattr(session_service, "_session_submit_admit_lock", admit)
    monkeypatch.setattr(session_service, "_CHAT_STATE_LOCK", chat)
    monkeypatch.setattr(session_service, "_get_session_turn_control", lambda sid: controller)
    monkeypatch.setattr(session_service, "_is_session_turn_current", lambda sid, tid: True)
    monkeypatch.setattr(session_service, "_set_session_running", lambda *args, **kwargs: None)
    monkeypatch.setattr(turn_journal, "turn_has_terminal_event", lambda *args: terminal_exists)
    monkeypatch.setattr(runtime_service, "request_stop_session_turn", lambda *args, **kwargs: None)

    def persist(sid, snapshot, **kwargs):
        with admit(sid), chat:
            harvest_saved.set()

    monkeypatch.setattr(session_service, "_persist_session_interrupted_snapshot", persist)

    def ordinary_submit():
        with admit("session-lock-order"):
            ordinary_owns_admission.set()
            if not harvest_needs_admission.wait(2):
                return
            with chat:
                ordinary_saved.set()

    def harvest():
        try:
            runtime_service._stop_and_persist_chat_turn_for_restart("session-lock-order")
        except Exception as exc:
            errors.append(exc)

    ordinary = Thread(target=ordinary_submit, name="test-submit", daemon=True)
    stopper = Thread(target=harvest, name="test-harvest", daemon=True)
    ordinary.start()
    assert ordinary_owns_admission.wait(2)
    stopper.start()
    stopper.join(3)
    ordinary.join(3)
    assert not stopper.is_alive() and not ordinary.is_alive()
    assert not errors
    assert ordinary_saved.is_set() and harvest_saved.is_set()
