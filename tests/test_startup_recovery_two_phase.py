"""Two-phase startup recovery sweep: screen everything, stagger only real resumes.

The old sweep paid the fixed 7s submission stagger for every candidate, so a
workbench with ~85 mostly-idle sessions waited ~10 minutes before a session
that genuinely needed a resume got one. These tests lock the two-phase
contract:

- phase one screens every candidate read-only and concurrently (no stagger,
  no submission, no model call), bounded by a per-candidate timeout and a
  total deadline; a failing screen is skipped without touching the others,
  while a timed-out screen is inconclusive and its candidate still falls
  through to the acting pass so no resume is ever lost;
- phase two submits only the flagged candidates: priority sessions first
  without the stagger, regular candidates newest-ledger-first across the
  fixed stagger;
- the existing skip rules keep their counters even when the candidate is
  screened out instead of acted on.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from core.chat.turn_journal import (
    EVENT_TURN_INTERRUPTED,
    EVENT_TURN_STARTED,
    EVENT_USER_MESSAGE,
    append_turn_event,
)
from core.infrastructure import developer_sandbox
from core.runtime_manager.work_run_store import WorkRunStore
from core.ui.chat_state import save_chat_state
from core.web.services import session_service
from core.web.services.session import startup_recovery


@pytest.fixture(autouse=True)
def _isolated_data_home(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "operator-data"))
    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: False)


@pytest.fixture(autouse=True)
def _reset_sweep_guards():
    startup_recovery._RESUMED_TURN_KEYS.clear()
    with startup_recovery._SWEEP_LOCK:
        startup_recovery._SWEEP_IN_FLIGHT = False
    yield
    startup_recovery._RESUMED_TURN_KEYS.clear()
    with startup_recovery._SWEEP_LOCK:
        startup_recovery._SWEEP_IN_FLIGHT = False


@pytest.fixture
def work_run_store(tmp_path, monkeypatch) -> WorkRunStore:
    store = WorkRunStore(root=tmp_path / "work-runs")
    monkeypatch.setattr(session_service, "_WORK_RUN_STORE", store)
    return store


@pytest.fixture
def recovery_env(tmp_path, monkeypatch, work_run_store):
    """Isolated session runtime: PROJECT_ROOT, idle registry, no companions."""
    monkeypatch.setattr(session_service, "PROJECT_ROOT", Path(tmp_path))
    monkeypatch.setattr(session_service, "_is_session_running", lambda session_id: False)
    monkeypatch.setattr(
        session_service,
        "_publish_session_detail_snapshot",
        lambda session_id, **_kwargs: None,
    )
    monkeypatch.setattr(
        session_service.agent_directory_service,
        "list_agents",
        lambda include_archived=False, detail="full": [],
    )
    monkeypatch.setattr(
        startup_recovery, "is_session_recovery_enabled", lambda *args, **kwargs: True
    )
    monkeypatch.setattr(
        startup_recovery, "session_recovery_max_auto_retries", lambda *args, **kwargs: 2
    )
    return work_run_store


@pytest.fixture
def submit_events(monkeypatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_submit(session_id, content, **kwargs):
        calls.append({"session_id": session_id, "content": content, **kwargs})
        return {
            "accepted": True,
            "sessionId": session_id,
            "turnId": f"resume-{session_id}",
            "startedTurnId": f"resume-{session_id}",
            "status": "running",
        }

    monkeypatch.setattr(session_service, "submit_session_message", fake_submit)
    return calls


@pytest.fixture
def drain_calls(monkeypatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(
        session_service,
        "_schedule_session_queued_turn_drain",
        lambda session_id: calls.append(str(session_id)),
    )
    return calls


@pytest.fixture
def action_timeline(monkeypatch) -> list[tuple]:
    """Record phase-two acting submissions and stagger sleeps in issue order.

    The acting pass runs on pool workers, so execution order would race; this
    records the deterministic submission-side facts instead: the sweep thread
    submits each acted session and issues the stagger sleep between adjacent
    regular submissions, all on one thread. Screen-pool submissions are
    filtered out by the closure name.
    """

    import concurrent.futures

    events: list[tuple] = []
    real_submit = concurrent.futures.ThreadPoolExecutor.submit

    def recorded_submit(executor, fn, *args, **kwargs):
        if getattr(fn, "__name__", "") == "run_one" and args:
            events.append(("submit", args[0]))
        return real_submit(executor, fn, *args, **kwargs)

    monkeypatch.setattr(
        concurrent.futures.ThreadPoolExecutor, "submit", recorded_submit
    )
    monkeypatch.setattr(
        startup_recovery, "_stagger_sleep", lambda seconds: events.append(("sleep", seconds))
    )
    return events


def _seed_conversations(tmp_path, session_ids: list[str], **conversation_extra) -> None:
    save_chat_state(
        tmp_path,
        {
            "version": 1,
            "active_conversation_id": session_ids[0],
            "conversations": [
                {"conversation_id": session_id, "title": "Two phase sweep", **conversation_extra}
                for session_id in session_ids
            ],
        },
    )


def _seed_queued_turn(session_id: str) -> dict[str, Any]:
    return {
        "id": f"queued-{session_id}",
        "content": "排队消息",
        "status": "queued",
        "attachments": [],
        "references": [],
    }


def _seed_open_turn(
    tmp_path,
    session_id: str,
    turn_id: str,
    prompt: str = "继续帮我导出",
    *,
    metadata: dict[str, Any] | None = None,
    message_source: str = "submit",
    payload_source: str = "",
) -> None:
    append_turn_event(tmp_path, session_id, turn_id, EVENT_TURN_STARTED, status="running", payload={}, source="submit")
    payload: dict[str, Any] = {"content": prompt, "metadata": dict(metadata or {})}
    if payload_source:
        payload["source"] = payload_source
    append_turn_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_USER_MESSAGE,
        payload=payload,
        source=message_source,
    )


def _seed_active_snapshot(store: WorkRunStore, session_id: str, turn_id: str) -> None:
    store.persist_snapshot(
        "chat_turn",
        {
            "runId": turn_id,
            "runKind": "chat_turn",
            "status": "running",
            "sessionId": session_id,
            "finishedAt": "",
        },
        active_run_id=turn_id,
    )


def _seed_restart_interrupted(tmp_path, session_id: str, turn_id: str, prompt: str = "继续帮我导出") -> None:
    """Hard-kill state: open turn closed by a recent ``process_restarted`` stamp."""

    _seed_open_turn(tmp_path, session_id, turn_id, prompt=prompt)
    append_turn_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_TURN_INTERRUPTED,
        payload={"reason": "process_restarted"},
        source="turn_journal_reconcile",
    )


def test_screen_phase_skips_all_idle_candidates_without_stagger(
    recovery_env, tmp_path, submit_events, monkeypatch
):
    """85 idle candidates screen immediately: no stagger wait, no submission."""

    session_ids = [f"idle-{index}" for index in range(85)]
    _seed_conversations(tmp_path, session_ids)
    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: session_ids
    )
    sleeps: list[float] = []
    monkeypatch.setattr(
        startup_recovery, "_stagger_sleep", lambda seconds: sleeps.append(seconds)
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert sleeps == []
    assert submit_events == []
    assert summary["candidateCount"] == 85
    assert summary["screenNeedsResumeCount"] == 0
    assert summary["screenNeedsDrainCount"] == 0
    assert summary["resumedCount"] == 0
    # The screen keeps the existing skip accounting for the candidates the
    # acting pass never revisits.
    assert summary["scannedSessionCount"] == 85
    assert summary["tailSkippedCount"] == 85
    assert summary["noInterruptedTurnCount"] == 85
    assert summary["noActiveTurnSkipCount"] == 85
    assert summary["screenSkipReasons"]["no_open_turn"] == 85
    assert summary["screenedSessionCount"] == 85


def test_priority_first_then_regulars_newest_mtime_with_stagger(
    recovery_env, tmp_path, submit_events, work_run_store, action_timeline, monkeypatch
):
    """One priority + two regular resumes: priority first, then mtime order."""

    session_ids = ["session-new", "session-priority", "session-old"]
    _seed_conversations(tmp_path, session_ids)
    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: session_ids
    )
    _seed_open_turn(tmp_path, "session-priority", "turn-p")
    _seed_active_snapshot(work_run_store, "session-priority", "turn-p")
    _seed_restart_interrupted(tmp_path, "session-new", "turn-n")
    _seed_restart_interrupted(tmp_path, "session-old", "turn-o")
    now_ns = time.time_ns()
    mtimes = {
        "session-new": now_ns - 1_000_000_000,
        "session-priority": now_ns - 2_000_000_000,
        "session-old": now_ns - 5_000_000_000,
    }
    monkeypatch.setattr(
        startup_recovery,
        "_ledger_modified_ns",
        lambda _s, session_id, **_kwargs: mtimes[session_id],
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert action_timeline == [
        ("submit", "session-priority"),
        ("submit", "session-new"),
        ("sleep", startup_recovery._RECOVERY_STAGGER_SECONDS),
        ("submit", "session-old"),
    ]
    assert summary["screenNeedsResumeCount"] == 3
    assert summary["priorityCandidateCount"] == 1
    assert summary["resumedCount"] == 3
    assert {call["session_id"] for call in submit_events} == set(session_ids)


def test_stagger_spreads_adjacent_acted_regulars_on_the_pool(
    recovery_env, tmp_path, submit_events, monkeypatch
):
    """N acted regular candidates keep exactly N-1 fixed stagger sleeps."""

    session_ids = [f"resume-{index}" for index in range(4)]
    _seed_conversations(tmp_path, session_ids)
    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: session_ids
    )
    for index, session_id in enumerate(session_ids):
        _seed_restart_interrupted(tmp_path, session_id, f"turn-{index}")
    now_ns = time.time_ns()
    mtimes = {
        session_id: now_ns - (index + 1) * 1_000_000_000
        for index, session_id in enumerate(session_ids)
    }
    monkeypatch.setattr(
        startup_recovery,
        "_ledger_modified_ns",
        lambda _s, session_id, **_kwargs: mtimes[session_id],
    )
    sleeps: list[float] = []
    monkeypatch.setattr(
        startup_recovery, "_stagger_sleep", lambda seconds: sleeps.append(seconds)
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert sleeps == [startup_recovery._RECOVERY_STAGGER_SECONDS] * 3
    assert summary["screenNeedsResumeCount"] == 4
    assert summary["resumedCount"] == 4
    assert {call["session_id"] for call in submit_events} == set(session_ids)


def test_screen_error_skips_only_that_candidate(
    recovery_env, tmp_path, submit_events, monkeypatch
):
    """One exploding screen never blocks the other candidates."""

    session_ids = ["bad-screen", "good-resume"]
    _seed_conversations(tmp_path, session_ids)
    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: session_ids
    )
    _seed_restart_interrupted(tmp_path, "good-resume", "turn-good")
    real_screen = startup_recovery._screen_session_recovery_target

    def flaky_screen(s, session_id, **kwargs):
        if session_id == "bad-screen":
            raise RuntimeError("screen boom")
        return real_screen(s, session_id, **kwargs)

    monkeypatch.setattr(startup_recovery, "_screen_session_recovery_target", flaky_screen)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["screenErrorCount"] == 1
    assert summary["errorCount"] == 1
    assert summary["screenSkipReasons"]["error"] == 1
    assert summary["screenNeedsResumeCount"] == 1
    assert summary["resumedCount"] == 1
    assert {call["session_id"] for call in submit_events} == {"good-resume"}


def test_screen_timeout_still_reaches_the_acting_pass(
    recovery_env, tmp_path, submit_events, monkeypatch
):
    """A candidate past the per-candidate timeout is still acted, not dropped.

    The screen was inconclusive, so the acting pass re-decides on fresh
    state: this healthy slow candidate is screened out again there, while the
    other candidate's resume is never blocked.
    """

    monkeypatch.setattr(
        startup_recovery, "_screen_per_candidate_timeout_seconds", lambda: 0.3
    )
    session_ids = ["slow-screen", "good-resume"]
    _seed_conversations(tmp_path, session_ids)
    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: session_ids
    )
    _seed_restart_interrupted(tmp_path, "good-resume", "turn-good")
    sleeps: list[float] = []
    monkeypatch.setattr(
        startup_recovery, "_stagger_sleep", lambda seconds: sleeps.append(seconds)
    )
    real_screen = startup_recovery._screen_session_recovery_target

    def slow_screen(s, session_id, **kwargs):
        if session_id == "slow-screen":
            time.sleep(1.5)
        return real_screen(s, session_id, **kwargs)

    monkeypatch.setattr(startup_recovery, "_screen_session_recovery_target", slow_screen)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    # The timed-out candidate was accounted, and the acting pass still
    # processed it (scannedSessionCount covers both acted sessions).
    assert summary["screenTimeoutCount"] == 1
    assert summary["screenSkipReasons"]["candidate_timeout"] == 1
    assert summary["scannedSessionCount"] == 2
    assert summary["screenNeedsResumeCount"] == 1
    assert summary["resumedCount"] == 1
    assert {call["session_id"] for call in submit_events} == {"good-resume"}


def test_screen_timeout_candidate_with_resumable_turn_is_still_resumed(
    recovery_env, tmp_path, submit_events, monkeypatch
):
    """A slow-screening candidate that truly needs a resume still gets one."""

    monkeypatch.setattr(
        startup_recovery, "_screen_per_candidate_timeout_seconds", lambda: 0.3
    )
    session_ids = ["slow-resume", "good-resume"]
    _seed_conversations(tmp_path, session_ids)
    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: session_ids
    )
    _seed_restart_interrupted(tmp_path, "slow-resume", "turn-slow")
    _seed_restart_interrupted(tmp_path, "good-resume", "turn-good")
    sleeps: list[float] = []
    monkeypatch.setattr(
        startup_recovery, "_stagger_sleep", lambda seconds: sleeps.append(seconds)
    )
    real_screen = startup_recovery._screen_session_recovery_target

    def slow_screen(s, session_id, **kwargs):
        if session_id == "slow-resume":
            time.sleep(1.5)
        return real_screen(s, session_id, **kwargs)

    monkeypatch.setattr(startup_recovery, "_screen_session_recovery_target", slow_screen)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    # Phase one could not finish screening slow-resume (only good-resume was
    # counted as needing resume), but the acting pass re-decided on fresh
    # state and the turn was recovered anyway.
    assert summary["screenTimeoutCount"] == 1
    assert summary["screenNeedsResumeCount"] == 1
    assert summary["resumedCount"] == 2
    assert {call["session_id"] for call in submit_events} == {"slow-resume", "good-resume"}


def test_screen_total_deadline_bounds_the_screen_phase(
    recovery_env, tmp_path, submit_events, monkeypatch
):
    """Past the total deadline the rest time out and fall through to acting.

    The acting pass re-decides every timed-out candidate on fresh state, so
    the deadline bounds the screen without ever dropping a candidate.
    """

    monkeypatch.setattr(
        startup_recovery, "_screen_total_deadline_seconds", lambda: 0.3
    )
    monkeypatch.setattr(
        startup_recovery, "_screen_per_candidate_timeout_seconds", lambda: 30.0
    )
    session_ids = [f"slow-{index}" for index in range(6)]
    _seed_conversations(tmp_path, session_ids)
    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: session_ids
    )
    sleeps: list[float] = []
    monkeypatch.setattr(
        startup_recovery, "_stagger_sleep", lambda seconds: sleeps.append(seconds)
    )
    real_screen = startup_recovery._screen_session_recovery_target

    def slow_screen(s, session_id, **kwargs):
        time.sleep(0.5)
        return real_screen(s, session_id, **kwargs)

    monkeypatch.setattr(startup_recovery, "_screen_session_recovery_target", slow_screen)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["screenDeadlineExceeded"] is True
    assert summary["screenTimeoutCount"] == 6
    assert summary["screenSkipReasons"]["screen_deadline"] == 6
    assert summary["screenNeedsResumeCount"] == 0
    # Every timed-out candidate still reached the acting pass (which re-
    # screened all six healthy sessions) and none was resumed.
    assert summary["scannedSessionCount"] == 6
    assert summary["resumedCount"] == 0
    assert submit_events == []
    assert len(sleeps) == 5


def test_screening_completes_before_any_resume_submit(
    recovery_env, tmp_path, submit_events, monkeypatch
):
    """Phase one submits nothing: both screens precede the single resume."""

    session_ids = ["needs-resume"]
    _seed_conversations(tmp_path, session_ids)
    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: session_ids
    )
    _seed_restart_interrupted(tmp_path, "needs-resume", "turn-1")

    timeline: list[str] = []
    timeline_lock = threading.Lock()
    real_screen = startup_recovery._screen_session_recovery_target

    def recording_screen(s, session_id, **kwargs):
        result = real_screen(s, session_id, **kwargs)
        with timeline_lock:
            timeline.append("screen")
        return result

    real_submit = session_service.submit_session_message

    def recording_submit(*args, **kwargs):
        result = real_submit(*args, **kwargs)
        with timeline_lock:
            timeline.append("submit")
        return result

    monkeypatch.setattr(startup_recovery, "_screen_session_recovery_target", recording_screen)
    monkeypatch.setattr(session_service, "submit_session_message", recording_submit)

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    # The screen runs once in phase one and once inside the acting pass, both
    # before the resume submit fires; nothing submits during screening.
    assert timeline == ["screen", "screen", "submit"]
    assert summary["screenNeedsResumeCount"] == 1
    assert summary["resumedCount"] == 1


def test_companion_candidate_is_never_acted_even_for_drain(
    recovery_env, tmp_path, submit_events, drain_calls, monkeypatch
):
    """A Companion session with queued rows keeps its full skip, no drain."""

    monkeypatch.setattr(
        session_service.agent_directory_service,
        "list_agents",
        lambda include_archived=False, detail="full": [
            {
                "agentId": "agent-companion",
                "directSessionId": "companion-session",
                "metadata": {"virtualHumanCompanion": True},
            }
        ],
    )
    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: ["companion-session"]
    )
    _seed_conversations(tmp_path, ["companion-session"], queued_turns=[_seed_queued_turn("companion-session")])

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["screenSkipReasons"]["companion"] == 1
    assert summary["screenNeedsDrainCount"] == 0
    assert summary["companionSkipCount"] == 1
    assert drain_calls == []
    assert submit_events == []


@pytest.mark.parametrize("running", [True, False])
def test_only_idle_session_with_queued_rows_schedules_drain(
    recovery_env, tmp_path, submit_events, drain_calls, monkeypatch, running
):
    """A live worker releases its queue on settlement. Only idle queues need a kick."""

    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: ["running-session"]
    )
    _seed_conversations(tmp_path, ["running-session"], queued_turns=[_seed_queued_turn("running-session")])
    monkeypatch.setattr(
        session_service, "_is_session_running", lambda session_id: running
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["screenNeedsDrainCount"] == 1
    assert summary["screenSkipReasons"] == {}
    assert summary["queuedDrainScheduledCount"] == (0 if running else 1)
    assert drain_calls == ([] if running else ["running-session"])
    assert submit_events == []


def test_external_session_screen_recovers_ordinary_user_turn(
    recovery_env, tmp_path, submit_events, work_run_store, monkeypatch
):
    session_id = "external-user"
    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: [session_id]
    )
    _seed_conversations(
        tmp_path,
        [session_id],
        metadata={"source": "external_agent_task", "externalTaskId": "task-1"},
    )
    _seed_open_turn(
        tmp_path,
        session_id,
        "turn-user",
        message_source="submit_session_message",
        payload_source="raw",
    )
    _seed_active_snapshot(work_run_store, session_id, "turn-user")

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["screenNeedsResumeCount"] == 1
    assert summary["resumedCount"] == 1
    assert len(submit_events) == 1
    assert submit_events[0]["session_id"] == session_id
    assert submit_events[0]["message_metadata"]["recoveredTurnId"] == "turn-user"


def test_external_session_screen_drains_user_row_and_skips_machine_rows(
    recovery_env, tmp_path, submit_events, drain_calls, monkeypatch
):
    session_id = "external-queue"
    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: [session_id]
    )
    _seed_conversations(
        tmp_path,
        [session_id],
        metadata={"source": "external_agent_task", "externalTaskId": "task-1"},
        queued_turns=[
            {"id": "machine", "kind": "task_notification", "content": "notice", "status": "queued"},
            {"id": "user", "kind": "user", "content": "queued input", "status": "queued"},
        ],
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["screenNeedsDrainCount"] == 1
    assert summary["queuedDrainScheduledCount"] == 1
    assert drain_calls == [session_id]
    assert submit_events == []


def test_external_session_screen_ignores_machine_only_queue(
    recovery_env, tmp_path, submit_events, drain_calls, monkeypatch
):
    session_id = "external-machine"
    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: [session_id]
    )
    _seed_conversations(
        tmp_path,
        [session_id],
        metadata={"source": "external_agent_task", "externalTaskId": "task-1"},
        queued_turns=[
            {"id": "notice", "kind": "task_notification", "content": "notice", "status": "queued"},
            {"id": "control", "kind": "control_notice", "content": "control", "status": "queued"},
        ],
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["screenNeedsDrainCount"] == 0
    assert summary["queuedDrainScheduledCount"] == 0
    assert drain_calls == []
    assert submit_events == []


def test_watermark_dirty_session_without_active_snapshot_is_reinspected(
    recovery_env, tmp_path, submit_events, monkeypatch
):
    """A session dirtied in flight is forced even when it has no active snapshot."""

    from core.web.services.session import recovery_sweep_state

    session_id = "dirty-session"
    _seed_conversations(tmp_path, [session_id])
    _seed_restart_interrupted(tmp_path, session_id, "turn-dirty")
    monkeypatch.setattr(
        session_service, "list_session_runtime_ids", lambda _root: [session_id]
    )
    now_ns = time.time_ns()
    recovery_sweep_state.record_sweep_watermark(
        recovery_env,
        started_at_ns=now_ns,
        completed_at_ns=now_ns + 1_000_000_000,
        dirty_session_ids=[session_id],
        scanned_session_count=1,
        resumed_count=0,
    )

    summary = startup_recovery.recover_interrupted_session_turns_on_startup()

    assert summary["prefilterSkippedCount"] == 0
    assert summary["candidateCount"] == 1
    assert summary["resumedCount"] == 1
    assert len(submit_events) == 1
