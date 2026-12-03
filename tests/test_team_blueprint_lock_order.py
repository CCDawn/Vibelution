"""Native blueprint lifecycle races with a real conversation store."""

from concurrent.futures import Future
from contextlib import contextmanager
import threading
from types import SimpleNamespace

import pytest

from core.web.routes.agents import agent_archive
from core.web.services import agent_operation_service
from core.web.services.external_management.store import digest
from core.web.services.external_management.team_blueprint_contracts import member_configuration
from core.web.services.session import journal_bridge
from core.web.services.session.admission_lock import SessionAdmissionLock
from core.web.services.team_workflow.generic import native
from tests.helpers.web_chat_state import _reset_seeded_session_runtime
from tests.test_configured_agent_creation import configured_env  # noqa: F401
from tests.test_team_blueprint_native import blueprint_env  # noqa: F401


def _configured_owner(parameters, index=0):
    member = parameters["blueprint"]["members"][index]
    return agent_operation_service.create_configured_agent_with_session(
        **member_configuration(member),
        session_idempotency_key=f"blueprint-race-owner-{index}",
    )


def _pinned_session(gateway, owner):
    attempt = {"agentId": owner["agentId"], "key": "gw-" + "e" * 48}
    attempt["sessionId"] = native.create(
        attempt, {"flow": {"name": "Evidence team"}}, {"label": "Analysis"},
    )
    compiled = gateway.native.agents.compiled(attempt["agentId"], attempt["sessionId"])
    assert compiled
    return attempt, digest(compiled)


def _race(archive, competing, *, archive_held, competing_entered, release_archive):
    def worker(name, callback):
        result = Future()

        def run():
            try:
                result.set_result(callback())
            except BaseException as exc:
                result.set_exception(exc)

        return threading.Thread(name=name, target=run, daemon=True), result

    archiver, archive_result = worker("blueprint-archive", archive)
    contender, contender_result = worker("blueprint-contender", competing)
    archiver.start()
    try:
        assert archive_held.wait(5), "Archive did not reach the held native lock."
        contender.start()
        assert competing_entered.wait(5), "Contender did not reach the competing lock."
    finally:
        release_archive.set()
        archiver.join(10)
        if contender.ident is not None:
            contender.join(10)
    assert not archiver.is_alive(), "Archive failed to release its native locks."
    assert not contender.is_alive(), "Contender failed to release its native locks."
    return archive_result.result(), contender_result.result()


def test_archive_and_pinned_submit_make_progress_on_the_same_session(blueprint_env, monkeypatch):
    env, gateway, parameters, _ = blueprint_env
    sessions = env["sessions"]
    owner = _configured_owner(parameters)
    attempt, pin = _pinned_session(gateway, owner)
    target = sessions._session_submit_admit_lock(attempt["sessionId"]).path
    scheduled = []
    monkeypatch.setattr(sessions, "_schedule_session_turn", scheduled.append)
    archive_held, competing_entered, release_archive = (threading.Event() for _ in range(3))
    original_acquire = SessionAdmissionLock.acquire
    original_lifecycle = sessions.session_agent_lifecycle_transaction

    def observe_admission(lock, *, timeout=30.0):
        if lock.path == target:
            actor = threading.current_thread().name
            if actor == "blueprint-contender":
                competing_entered.set()
                return original_acquire(lock, timeout=min(timeout, 5.0))
            if actor == "blueprint-archive":
                acquired = original_acquire(lock, timeout=timeout)
                archive_held.set()
                if not release_archive.wait(6):
                    lock.release()
                    raise AssertionError("Archive admission gate was never released.")
                return acquired
        return original_acquire(lock, timeout=timeout)

    def bound_archive_lifecycle(*, timeout=None):
        if threading.current_thread().name == "blueprint-archive":
            timeout = min(timeout, 2.0) if timeout is not None else 2.0
        return original_lifecycle(timeout=timeout)

    monkeypatch.setattr(SessionAdmissionLock, "acquire", observe_admission)
    monkeypatch.setattr(sessions, "session_agent_lifecycle_transaction", bound_archive_lifecycle)

    def submit():
        with pytest.raises(native.WorkflowError, match="Agent执行配置与原团队计划不一致"):
            native.submit_pinned(attempt, "Check the evidence.", pin)

    try:
        archived, _ = _race(
            lambda: agent_archive(owner["agentId"]), submit,
            archive_held=archive_held, competing_entered=competing_entered, release_archive=release_archive,
        )
        assert archived["status"] == "archived"
        assert sessions.get_session_detail(attempt["sessionId"], read_only=True)["readOnly"] is True
        assert not _pinned_user_events(env, attempt)
        assert scheduled == []
    finally:
        _reset_seeded_session_runtime(attempt["sessionId"])


def test_archive_and_configured_owner_creation_make_progress(blueprint_env, monkeypatch):
    env, _, parameters, _ = blueprint_env
    sessions, directory = env["sessions"], env["directory"]
    owner = _configured_owner(parameters)
    archive_held, competing_entered, release_archive = (threading.Event() for _ in range(3))
    original_lifecycle = directory.agent_session_lifecycle_transaction
    chat_lock = sessions._CHAT_STATE_LOCK
    original_chat_enter = chat_lock._enter

    @contextmanager
    def observe_lifecycle(*, timeout=None):
        actor = threading.current_thread().name
        if actor == "blueprint-archive" and not archive_held.is_set():
            # Archive already owns chat state when it asks for Agent lifecycle.
            archive_held.set()
            assert release_archive.wait(6), "Archive chat-state gate was never released."
            timeout = min(timeout, 2.0) if timeout is not None else 2.0
        with original_lifecycle(timeout=timeout):
            if actor == "blueprint-contender":
                # The old creator takes Agent lifecycle before touching chat.
                competing_entered.set()
            yield

    def observe_chat_enter(timeout=None):
        if threading.current_thread().name == "blueprint-contender":
            competing_entered.set()
            timeout = min(timeout, 5.0) if timeout is not None else 5.0
        return original_chat_enter(timeout)

    monkeypatch.setattr(directory, "agent_session_lifecycle_transaction", observe_lifecycle)
    monkeypatch.setattr(chat_lock, "_enter", observe_chat_enter)
    archived, created = _race(
        lambda: agent_archive(owner["agentId"]), lambda: _configured_owner(parameters, index=1),
        archive_held=archive_held, competing_entered=competing_entered, release_archive=release_archive,
    )
    assert archived["status"] == "archived"
    assert created["status"] == "active"
    row = env["store"].repository.get_session(created["directSessionId"])
    assert row["agentId"] == created["agentId"]


def _pinned_user_events(env, attempt):
    return journal_bridge.load_session_conversation_events_by_correlation(
        attempt["sessionId"], event_type=env["sessions"].EVENT_USER_MESSAGE,
        correlation_id=attempt["key"], project_root=env["root"],
    )


def test_pinned_submit_reads_session_identity_without_repair(blueprint_env, monkeypatch):
    env, gateway, parameters, _ = blueprint_env
    sessions = env["sessions"]
    attempt, pin = _pinned_session(gateway, _configured_owner(parameters))
    identity_reads = []
    scheduled = []
    original_detail = sessions.get_session_detail

    def observe_detail(session_id, **kwargs):
        if session_id == attempt["sessionId"] and kwargs.get("message_limit") == 1:
            identity_reads.append(kwargs.get("read_only", False))
        return original_detail(session_id, **kwargs)

    monkeypatch.setattr(sessions, "get_session_detail", observe_detail)
    monkeypatch.setattr(sessions, "_resolve_session_agent_llm", lambda *_: SimpleNamespace(
        model_ref="model-primary", reasoning_effort_requested="",
    ))
    monkeypatch.setattr(sessions, "_session_context_limit_payload", lambda _: {"limit": 128000, "source": "test"})
    monkeypatch.setattr(sessions, "_schedule_session_turn", scheduled.append)
    monkeypatch.setattr(sessions, "_enqueue_direct_session_submit_kernel_trace", lambda **_: None)

    try:
        turn_id = native.submit_pinned(attempt, "Check the evidence.", pin)
        assert identity_reads and all(identity_reads)
        assert [context["turn_id"] for context in scheduled] == [turn_id]
        assert [event.turn_id for event in _pinned_user_events(env, attempt)] == [turn_id]
    finally:
        _reset_seeded_session_runtime(attempt["sessionId"])
