from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from core.web.services import activity_snapshot, pet_activity_service

NOW = datetime(2026, 9, 8, 2, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def clear_completion_receipts():
    activity_snapshot._COMPLETION_RECEIPTS.clear()
    yield
    activity_snapshot._COMPLETION_RECEIPTS.clear()


def test_revisiting_old_success_does_not_create_a_new_completion(monkeypatch):
    session = {
        **_session("revisited", status="ready"),
        "terminalReason": "success",
        "lastTurnTerminalTurnId": "turn-completed-once",
    }
    monkeypatch.setattr(activity_snapshot.session_service, "list_sessions", lambda: [session])
    monkeypatch.setattr(activity_snapshot.session_service, "load_chat_turn_work_run_summary", lambda: {"activeItems": []})
    monkeypatch.setattr(activity_snapshot, "list_tool_approval_requests", lambda *_a, **_k: [])
    monkeypatch.setattr(
        activity_snapshot, "_read_completion_events",
        lambda _sid: [SimpleNamespace(
            turn_id="turn-completed-once", event_type="turn_completed", status="completed",
            timestamp=(NOW - timedelta(minutes=8)).isoformat(),
        )], raising=False,
    )

    assert pet_activity_service.get_pet_activity(now=NOW)["sessions"] == []


def test_paused_work_run_does_not_animate_output_or_replay_historical_success(monkeypatch):
    session = {**_session("paused", status="ready"), "terminalReason": "success"}
    monkeypatch.setattr(activity_snapshot.session_service, "list_sessions", lambda: [session])
    monkeypatch.setattr(activity_snapshot.session_service, "load_chat_turn_work_run_summary", lambda: {
        "activeItems": [{"sessionId": "paused", "status": "paused", "currentPhase": "thinking"}],
    })
    monkeypatch.setattr(activity_snapshot, "list_tool_approval_requests", lambda *_a, **_k: [])
    payload = pet_activity_service.get_pet_activity(now=NOW)
    assert payload["aggregateTone"] == "idle"
    assert payload["activeCount"] == 0
    assert payload["sessions"] == []


def _session(
    session_id: str,
    *,
    status: str,
    title: str | None = None,
    updated_at: datetime | None = None,
) -> dict[str, object]:
    return {
        "id": session_id,
        "title": title or f"Session {session_id}",
        "agentId": f"agent-{session_id}",
        "agentDisplayName": f"Agent {session_id}",
        "status": status,
        "currentPhase": status,
        "lastTurnTerminalTurnId": f"turn-{session_id}",
        "updatedAt": (updated_at or NOW).isoformat(),
    }


def test_pet_activity_aggregates_all_sessions_without_leaking_runtime_payloads(monkeypatch):
    sessions = [
        _session(
            "running",
            status="ready",
            title=r"Analyze C:\\Users\\Alice\\secret.txt sk-testsecret123456",
        ),
        _session("failed", status="failed_runtime"),
        _session("approval", status="tooling"),
        _session("idle", status="ready", updated_at=NOW - timedelta(hours=1)),
    ]
    monkeypatch.setattr(activity_snapshot.session_service, "list_sessions", lambda: sessions)
    monkeypatch.setattr(
        activity_snapshot.session_service,
        "load_chat_turn_work_run_summary",
        lambda: {
            "activeItems": [
                {
                    "sessionId": "running",
                    "currentPhase": "reading",
                    "userMessage": "must never escape",
                    "summary": "must never escape either",
                }
            ]
        },
    )
    monkeypatch.setattr(
        activity_snapshot,
        "list_tool_approval_requests",
        lambda session_id, status="": ([{"requestId": "approval-1", "toolArgs": "secret"}]
                                        if session_id == "approval" and status == "pending" else []),
    )

    payload = pet_activity_service.get_pet_activity(now=NOW)

    assert payload["schemaVersion"] == 1
    assert payload["aggregateTone"] == "approval"
    assert payload["animationState"] == "waiting"
    assert payload["activeCount"] == 2
    assert payload["attentionCount"] == 2
    assert [item["sessionId"] for item in payload["sessions"]] == ["approval", "failed", "running"]
    assert payload["sessions"][2]["phase"] == "reading"
    assert "secret.txt" not in payload["sessions"][2]["title"]
    assert "sk-testsecret" not in payload["sessions"][2]["title"]
    serialized = str(payload)
    assert "must never escape" not in serialized
    assert "toolArgs" not in serialized


def test_pet_activity_maps_running_phases_and_recent_completion(monkeypatch):
    sessions = [
        _session("thinking", status="thinking"),
        _session("tooling", status="editing"),
        _session("verifying", status="checking"),
        _session("answering", status="streaming"),
        _session("completed", status="completed", updated_at=NOW - timedelta(seconds=5)),
        _session("old-completed", status="completed", updated_at=NOW - timedelta(minutes=1)),
    ]
    monkeypatch.setattr(activity_snapshot.session_service, "list_sessions", lambda: sessions)
    monkeypatch.setattr(
        activity_snapshot.session_service,
        "load_chat_turn_work_run_summary",
        lambda: {"activeItems": []},
    )
    monkeypatch.setattr(activity_snapshot, "list_tool_approval_requests", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(
        activity_snapshot, "_read_completion_events",
        lambda sid: [SimpleNamespace(
            turn_id=f"turn-{sid}", event_type="turn_completed", status="completed",
            timestamp=next(s["updatedAt"] for s in sessions if s["id"] == sid),
        )],
    )

    payload = pet_activity_service.get_pet_activity(now=NOW)

    by_id = {item["sessionId"]: item for item in payload["sessions"]}
    assert by_id["thinking"]["phase"] == "thinking"
    assert by_id["tooling"]["phase"] == "tooling"
    assert by_id["verifying"]["phase"] == "verifying"
    assert by_id["answering"]["phase"] == "answering"
    assert by_id["completed"]["tone"] == "completed"
    assert by_id["completed"]["completionIdentity"] == "turn-completed"
    assert by_id["completed"]["completedAt"] == (NOW - timedelta(seconds=5)).isoformat()
    assert "old-completed" not in by_id


def test_pet_activity_returns_idle_when_no_visible_activity(monkeypatch):
    monkeypatch.setattr(
        activity_snapshot.session_service,
        "list_sessions",
        lambda: [_session("idle", status="ready", updated_at=NOW - timedelta(hours=1))],
    )
    monkeypatch.setattr(
        activity_snapshot.session_service,
        "load_chat_turn_work_run_summary",
        lambda: {"activeItems": []},
    )
    monkeypatch.setattr(activity_snapshot, "list_tool_approval_requests", lambda *_args, **_kwargs: [])

    payload = pet_activity_service.get_pet_activity(now=NOW)

    assert payload["aggregateTone"] == "idle"
    assert payload["animationState"] == "idle"
    assert payload["activeCount"] == 0
    assert payload["attentionCount"] == 0
    assert payload["sessions"] == []


@pytest.mark.parametrize("status", ["paused", "paused_limit", "stopped_by_user", "cancelled", "needs_continue", "superseded"])
def test_interrupted_turns_never_celebrate(status):
    assert activity_snapshot._resolve_tone(
        _session("s", status=status), runtime_running=False, needs_approval=False, now=NOW,
    ) == "idle"


def test_live_turn_overrides_previous_failure():
    assert activity_snapshot._resolve_tone(
        _session("s", status="failed_runtime"), runtime_running=True, needs_approval=False, now=NOW,
    ) == "running"


def test_ready_uses_actual_last_turn_outcome():
    session = _session("s", status="ready")
    session["lastTurnStatus"] = "completed"
    assert activity_snapshot._resolve_tone(
        session, runtime_running=False, needs_approval=False, now=NOW,
        completion_at=NOW.isoformat(),
    ) == "completed"
    # ``ready`` is the idle phase, never a turn outcome. Treating it as a
    # success made a settled session announce a completion it never had.
    session["lastTurnStatus"] = "ready"
    assert activity_snapshot._resolve_tone(session, runtime_running=False, needs_approval=False, now=NOW) == "idle"
    session["lastTurnStatus"] = "stopped_by_user"
    assert activity_snapshot._resolve_tone(session, runtime_running=False, needs_approval=False, now=NOW) == "idle"


def test_historical_errors_stay_accessible_without_masking_live_work(monkeypatch):
    sessions = [_session("old", status="failed_runtime", updated_at=NOW - timedelta(days=6)),
                _session("live", status="running")]
    monkeypatch.setattr(activity_snapshot.session_service, "list_sessions", lambda: sessions)
    monkeypatch.setattr(activity_snapshot.session_service, "load_chat_turn_work_run_summary", lambda: {"activeItems": []})
    monkeypatch.setattr(activity_snapshot, "list_tool_approval_requests", lambda *_a, **_k: [])
    result = pet_activity_service.get_pet_activity(now=NOW)
    assert result["aggregateTone"] == "running"
    assert result["attentionCount"] == 0
    assert [row["sessionId"] for row in result["sessions"]] == ["live", "old"]
    sessions.pop()
    assert pet_activity_service.get_pet_activity(now=NOW)["aggregateTone"] == "idle"


def test_legacy_local_timestamps_use_session_timebase():
    local_time = NOW.astimezone().replace(tzinfo=None)
    assert activity_snapshot._parse_timestamp(local_time.isoformat()) == NOW


def test_running_candidate_wins_over_stale_success_outcome():
    # A child session reports childStatus first and it can lag behind the rest of
    # the projection. When that stale "ready" was primary, the tone fell through
    # to the previous turn's success and fired a completion mid-turn.
    session = {
        **_session("s", status="streaming"),
        "sessionKind": "child",
        "childStatus": "ready",
        "lastTurnStatus": "completed",
    }
    assert activity_snapshot._resolve_tone(
        session, runtime_running=False, needs_approval=False, now=NOW,
    ) == "running"


def test_settled_success_still_reports_completion():
    # Guard the happy path: a genuinely settled success keeps its completion.
    session = {**_session("s", status="ready"), "lastTurnStatus": "completed"}
    assert activity_snapshot._resolve_tone(
        session, runtime_running=False, needs_approval=False, now=NOW,
        completion_at=NOW.isoformat(),
    ) == "completed"


@pytest.mark.parametrize("event_type,status", [
    ("turn_interrupted", "stopped_by_user"), ("turn_failed", "failed"),
    ("turn_completed", "future_status"),
])
def test_success_projection_requires_a_successful_journal_receipt(monkeypatch, event_type, status):
    session = {**_session("s", status="ready"), "terminalReason": "success"}
    monkeypatch.setattr(activity_snapshot.session_service, "list_sessions", lambda: [session])
    monkeypatch.setattr(activity_snapshot.session_service, "load_chat_turn_work_run_summary", lambda: {"activeItems": []})
    monkeypatch.setattr(activity_snapshot, "list_tool_approval_requests", lambda *_a, **_k: [])
    monkeypatch.setattr(
        activity_snapshot, "_read_completion_events",
        lambda _sid: [SimpleNamespace(
            turn_id="turn-s", event_type=event_type, status=status, timestamp=NOW.isoformat(),
        )],
    )
    assert pet_activity_service.get_pet_activity(now=NOW)["sessions"] == []


def test_unreadable_completion_receipt_stays_idle(monkeypatch):
    def unavailable(_sid):
        raise OSError("journal unavailable")

    monkeypatch.setattr(activity_snapshot, "_read_completion_events", unavailable)
    assert activity_snapshot._completion_receipt(_session("s", status="completed")) == {}
    assert activity_snapshot._completion_receipt({"id": "s"}) == {}


def test_completion_polls_reuse_small_receipts_and_refresh_only_new_turns(monkeypatch):
    sessions = [{**_session(str(i), status="ready"), "terminalReason": "success"} for i in range(65)]
    reads = []

    def terminal_events(sid):
        reads.append(sid)
        session = next(s for s in sessions if s["id"] == sid)
        return [SimpleNamespace(
            turn_id=session["lastTurnTerminalTurnId"], event_type="turn_completed", status="completed",
            timestamp=(NOW if len(reads) > 65 else NOW - timedelta(hours=1)).isoformat(),
        )]

    monkeypatch.setattr(activity_snapshot.session_service, "list_sessions", lambda: sessions)
    monkeypatch.setattr(activity_snapshot.session_service, "load_chat_turn_work_run_summary", lambda: {"activeItems": []})
    monkeypatch.setattr(activity_snapshot, "list_tool_approval_requests", lambda *_a, **_k: [])
    monkeypatch.setattr(activity_snapshot, "_read_completion_events", terminal_events)
    assert pet_activity_service.get_pet_activity(now=NOW)["sessions"] == []
    assert pet_activity_service.get_pet_activity(now=NOW)["sessions"] == []
    assert len(reads) == 65
    sessions[0]["lastTurnTerminalTurnId"] = "new-terminal-turn"
    rows = pet_activity_service.get_pet_activity(now=NOW)["sessions"]
    assert len(reads) == 66
    assert rows[0]["completionIdentity"] == "new-terminal-turn"
    sessions.pop(0)
    pet_activity_service.get_pet_activity(now=NOW)
    assert len(activity_snapshot._COMPLETION_RECEIPTS) == 64


def test_terminal_tail_reader_inherits_runtime_project_root(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(activity_snapshot.session_service, "PROJECT_ROOT", tmp_path)

    def bounded_reader(root, sid, *, limit):
        seen.append((root, sid, limit))
        return [], False, True

    monkeypatch.setattr(activity_snapshot, "load_latest_turn_events_for_preview", bounded_reader)
    assert activity_snapshot._read_completion_events("s") == []
    assert seen == [(tmp_path, "s", 128)]


def test_real_terminal_tail_projects_completion_receipt(monkeypatch, tmp_path):
    from core.chat.turn_journal import TurnJournalEvent, turn_journal_path

    journal_root = tmp_path / "workspace"
    path = turn_journal_path(tmp_path, "s", journal_workspace_root=journal_root)
    path.parent.mkdir(parents=True)
    event = TurnJournalEvent(
        schema_version=2, event_id="terminal-receipt", session_id="s", turn_id="turn-s",
        sequence=1, event_type="turn_completed", status="completed", timestamp=NOW.isoformat(),
        source="test", payload={},
    )
    path.write_text(json.dumps(event.to_dict()) + "\n", encoding="utf-8")
    reader = activity_snapshot.load_latest_turn_events_for_preview
    monkeypatch.setattr(activity_snapshot.session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        activity_snapshot, "load_latest_turn_events_for_preview",
        lambda root, sid, *, limit: reader(root, sid, limit=limit, journal_workspace_root=journal_root),
    )
    assert activity_snapshot._completion_receipt(_session("s", status="completed")) == {
        "completionIdentity": "turn-s", "completedAt": NOW.isoformat(),
    }


def test_previous_turn_running_is_not_current_execution():
    session = {**_session("s", status="ready"), "lastTurnStatus": "running"}
    assert activity_snapshot._resolve_tone(
        session, runtime_running=False, needs_approval=False, now=NOW,
    ) == "idle"


def test_explicit_unknown_current_status_does_not_fall_back_to_success():
    session = {**_session("s", status="future_status"), "lastTurnStatus": "completed"}
    assert activity_snapshot._resolve_tone(
        session, runtime_running=False, needs_approval=False, now=NOW,
    ) == "idle"


def test_live_status_only_work_run_does_not_hide_current_activity_phase():
    assert activity_snapshot._resolve_phase(
        _session("s", status="reading"), live_item={"status": "running", "currentPhase": "running"}, tone="running",
    ) == "reading"


def test_activity_snapshot_reads_sessions_and_work_runs_once(monkeypatch):
    scans = []
    sessions = [_session("live", status="running")]

    def read_sessions():
        scans.append("sessions")
        return sessions

    def read_runtime():
        scans.append("workRuns")
        return {"activeItems": []}

    monkeypatch.setattr(activity_snapshot.session_service, "list_sessions", read_sessions)
    monkeypatch.setattr(activity_snapshot.session_service, "load_chat_turn_work_run_summary", read_runtime)
    monkeypatch.setattr(
        activity_snapshot,
        "list_tool_approval_requests",
        lambda *_args, **_kwargs: scans.append("approvals") or [],
    )

    payload = pet_activity_service.get_pet_activity(now=NOW)

    assert scans == ["sessions", "workRuns", "approvals"]
    assert [row["sessionId"] for row in payload["sessions"]] == ["live"]


def test_pending_approval_wins_without_reading_a_completion_receipt(monkeypatch):
    session = {**_session("approval", status="completed"), "terminalReason": "success"}
    reads = []
    monkeypatch.setattr(activity_snapshot.session_service, "list_sessions", lambda: [session])
    monkeypatch.setattr(
        activity_snapshot.session_service,
        "load_chat_turn_work_run_summary",
        lambda: {"activeItems": []},
    )
    monkeypatch.setattr(
        activity_snapshot,
        "list_tool_approval_requests",
        lambda session_id, status="": [{"requestId": "approval-one"}]
        if session_id == "approval" and status == "pending"
        else [],
    )
    monkeypatch.setattr(
        activity_snapshot,
        "_read_completion_events",
        lambda session_id: reads.append(session_id) or [],
    )

    payload = pet_activity_service.get_pet_activity(now=NOW)

    assert reads == []
    assert payload["aggregateTone"] == "approval"
    assert payload["sessions"][0]["tone"] == "approval"
    assert payload["sessions"][0]["phase"] == "waiting"


def test_completion_receipt_cache_is_scoped_by_project_root(monkeypatch, tmp_path):
    reads = []

    def completion_events(session_id):
        reads.append((str(activity_snapshot.session_service.PROJECT_ROOT), session_id))
        return [SimpleNamespace(
            turn_id=f"turn-{session_id}",
            event_type="turn_completed",
            status="completed",
            timestamp=NOW.isoformat(),
        )]

    monkeypatch.setattr(activity_snapshot, "_read_completion_events", completion_events)
    monkeypatch.setattr(activity_snapshot.session_service, "PROJECT_ROOT", tmp_path / "one")
    first = activity_snapshot._completion_receipt(_session("s", status="completed"))
    monkeypatch.setattr(activity_snapshot.session_service, "PROJECT_ROOT", tmp_path / "two")
    second = activity_snapshot._completion_receipt(_session("s", status="completed"))

    assert first == second == {
        "completionIdentity": "turn-s",
        "completedAt": NOW.isoformat(),
    }
    assert reads == [(str(tmp_path / "one"), "s"), (str(tmp_path / "two"), "s")]


def test_completion_receipt_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(activity_snapshot, "_COMPLETION_RECEIPT_LIMIT", 3)
    reads = []

    def completion_events(session_id):
        reads.append(session_id)
        return [SimpleNamespace(
            turn_id=f"turn-{session_id}",
            event_type="turn_completed",
            status="completed",
            timestamp=NOW.isoformat(),
        )]

    monkeypatch.setattr(activity_snapshot, "_read_completion_events", completion_events)
    for index in range(6):
        activity_snapshot._completion_receipt(_session(str(index), status="completed"))

    assert len(reads) == 6
    assert len(activity_snapshot._COMPLETION_RECEIPTS) == 3


@pytest.mark.parametrize("warm", [True, False])
def test_completion_feed_uses_cached_or_indexed_rows_without_listing(monkeypatch, warm):
    sessions = [dict(_session("s", status="completed"), terminalReason="success")]
    service = activity_snapshot.session_service
    monkeypatch.setattr(service, "list_sessions", lambda: pytest.fail("unexpected full scan"))
    monkeypatch.setattr(service, "_session_list_source_signature", lambda: ("snapshot",))
    monkeypatch.setattr(service, "_get_session_list_cache", lambda **kw: (sessions, 0, 1, 1) if warm else None)
    monkeypatch.setattr(service, "load_chat_turn_work_run_summary", lambda: {})
    monkeypatch.setattr(activity_snapshot, "list_tool_approval_requests", lambda *a, **kw: [])
    def indexed_page(*, limit, sort):
        assert not warm and limit == 100 and sort == "updatedAt_desc"
        return {"items": sessions}
    monkeypatch.setattr(activity_snapshot.directory_bridge, "query_session_summaries", indexed_page)
    monkeypatch.setattr(activity_snapshot, "_read_completion_events", lambda sid: [
        SimpleNamespace(turn_id="turn-s", event_type="turn_completed", status="completed", timestamp=NOW.isoformat())
    ])
    # A turn settling just after the 30s attention cache refresh must still be
    # eligible on the next poll, after the desktop animation has expired.
    snapshot = activity_snapshot.get_activity_snapshot(now=NOW + timedelta(seconds=38), view="completions")
    expired = activity_snapshot.get_activity_snapshot(now=NOW + timedelta(seconds=61), view="completions")
    assert not expired.activity["sessions"]
    assert not activity_snapshot._is_recent_completion(NOW.isoformat(), now=NOW + timedelta(seconds=38))
    assert snapshot.sessions == sessions
    assert [row["completionIdentity"] for row in snapshot.activity["sessions"]] == ["turn-s"]
