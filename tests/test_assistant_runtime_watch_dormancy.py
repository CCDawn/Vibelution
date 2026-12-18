"""Tests for runtime_watch failure visibility, transition logging, and BACKEND_UNAVAILABLE backoff."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from copy import deepcopy
from pathlib import Path

import pytest

from core.assistant_runtime import runtime_watch
from core.assistant_runtime.runtime_watch import RuntimeWatchObserver, _digest


class CodedError(RuntimeError):
    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        if code is not None:
            self.code = code


def _operation(kind: str = "external_task", resource: str = "external-1", status: str = "failed", revision: str = "1"):
    return {
        "kind": kind,
        "resourceId": resource,
        "status": status,
        "revision": revision,
        "sessionId": "session-1" if kind in {"session_turn", "session_queue"} else "",
        "teamId": "team-1" if kind in {"team_run", "research_run"} else "",
        "flowId": "flow-1" if kind in {"team_run", "research_run"} else "",
    }


class StubManagement:
    def __init__(self):
        self.rows: dict[tuple[str, str], list[dict]] = {}
        self.errors: dict[tuple[str, str], Exception] = {}
        self.coverage: dict[tuple[str, str], str] = {}
        self.calls: list[tuple[str, str, dict]] = []

    async def runtime(self, project: str, mode: str, **query):
        self.calls.append((project, mode, deepcopy(query)))
        kind = query["kind"]
        err = self.errors.get((project, kind)) or self.errors.get(("*", kind)) or self.errors.get((project, "*"))
        if err is not None:
            raise err
        rows = deepcopy(self.rows.get((project, kind), []))
        offset, limit = query["offset"], query["limit"]
        snapshot = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
        end = min(offset + limit, len(rows))
        state = self.coverage.get((project, kind), "available")
        return {
            "projectId": project,
            "operations": rows[offset:end],
            "offset": offset,
            "total": len(rows),
            "nextOffset": end if end < len(rows) else None,
            "snapshot": snapshot,
            "coverage": [{"source": kind, "state": state, "complete": state == "available"}],
            "complete": state == "available",
        }

    def list_requests(self, *, project_id: str, action: str, offset: int, limit: int):
        assert action == ""
        return {"requests": [], "offset": offset, "total": 0, "nextOffset": None}


class StubDispatch:
    def __init__(self, root: Path, projects: tuple[str, ...] = ("project-a",)):
        self.root = root
        self.projects = projects
        self.management = StubManagement()

    def project_ids(self):
        return self.projects

    def _project_read_binding(self, project: str):
        return (1, self.root / project)


def _refresh(observer: RuntimeWatchObserver, now: float, *, dispatch_rows=()):
    return asyncio.run(observer.refresh(now=now, dispatch_rows=dispatch_rows))


def _source(observer: RuntimeWatchObserver, project: str, kind: str) -> dict:
    return observer._state["sources"][_digest([project, kind])]


def test_error_code_extraction_and_sanitization():
    assert runtime_watch._error_code(CodedError("SECRET detail", code="BACKEND_UNAVAILABLE")) == "BACKEND_UNAVAILABLE"
    assert runtime_watch._error_code(RuntimeError("SECRET C:\\Users\\me\\secret.txt")) == "RuntimeError"
    assert runtime_watch._error_code(CodedError("msg", code="C:/Users/secret/path")) == "CodedError"
    assert runtime_watch._error_code(CodedError("msg", code="has spaces")) == "CodedError"
    assert runtime_watch._error_code(CodedError("msg", code="")) == "CodedError"
    long_code = "E" * 80
    extracted = runtime_watch._error_code(CodedError("msg", code=long_code))
    assert extracted == "E" * 64 and len(extracted) == 64


def test_never_available_and_previously_available_sources_track_visibility_and_preserve_inventory_policy(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_watch, "_CALLS", len(runtime_watch.KINDS) + 1)
    dispatch = StubDispatch(tmp_path)
    dispatch.management.errors[("project-a", "external_task")] = RuntimeError("SECRET payload")
    observer = RuntimeWatchObserver(dispatch, tmp_path)

    for now in (10000.0, 10061.0, 10122.0):
        assert _refresh(observer, now) == []

    src = _source(observer, "project-a", "external_task")
    assert src["lastErrorCode"] == "RuntimeError"
    assert src["lastFailedAt"] == 10122.0
    assert src["failures"] == 3
    assert not src.get("everAvailable")
    assert observer.status["state"] == "partial"
    assert "SECRET" not in observer._path.read_text(encoding="utf-8")

    # Source becomes healthy: error metadata cleared and everAvailable set.
    dispatch.management.errors.clear()
    assert _refresh(observer, 10200.0) == []
    src = _source(observer, "project-a", "external_task")
    assert src["coverage"] == "available"
    assert src["everAvailable"] is True
    assert src["failures"] == 0
    assert "lastErrorCode" not in src
    assert "lastFailedAt" not in src
    assert observer.status["state"] == "ready"

    # Restart preserves everAvailable; subsequent failure keeps everAvailable=True and records error code.
    restarted = RuntimeWatchObserver(dispatch, tmp_path)
    dispatch.management.errors[("project-a", "external_task")] = CodedError("down", code="OPERATION_SOURCE_UNAVAILABLE")
    for now in (10300.0, 10361.0, 10422.0):
        assert _refresh(restarted, now) == []
    src_after = _source(restarted, "project-a", "external_task")
    assert src_after["everAvailable"] is True
    assert src_after["lastErrorCode"] == "OPERATION_SOURCE_UNAVAILABLE"
    assert src_after["lastFailedAt"] == 10422.0
    assert restarted.status["state"] == "partial"

    # Dispatch receipt read error (has ref) still emits read_failed and records lastErrorCode.
    dispatch.management.errors.clear()
    stale = {
        "projectId": "project-a",
        "dispatchId": "dispatch-1",
        "nativeTaskId": "task-1",
        "lastError": {"code": "BACKEND_UNAVAILABLE"},
    }
    monkeypatch.setattr(dispatch, "_read", lambda dispatch_id: deepcopy(stale), raising=False)
    assert _refresh(restarted, 10500.0, dispatch_rows=[stale]) == []
    assert _refresh(restarted, 10561.0, dispatch_rows=[stale]) == []
    events = _refresh(restarted, 10622.0, dispatch_rows=[stale])
    assert [e["issue"] for e in events] == ["read_failed"]
    dispatch_src = restarted._state["sources"][_digest(["project-a", "dispatch_read", "task-1"])]
    assert dispatch_src["lastErrorCode"] == "BACKEND_UNAVAILABLE"
    assert dispatch_src["lastFailedAt"] == 10622.0


def test_legacy_available_source_without_ever_available_flag_preserves_flag_on_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_watch, "_CALLS", len(runtime_watch.KINDS) + 1)
    dispatch = StubDispatch(tmp_path)
    binding = _digest(str(tmp_path / "project-a"))
    key = _digest(["project-a", "external_task"])
    state_file = tmp_path / "runtime-watch.json"
    state_file.write_text(
        json.dumps({
            "schemaVersion": 1,
            "cursor": 0,
            "sources": {
                key: {
                    "projectId": "project-a",
                    "runtimeKind": "external_task",
                    "binding": binding,
                    "offset": 0,
                    "failures": 0,
                    "coverage": "available",
                }
            },
            "rows": {},
        }),
        encoding="utf-8",
    )
    observer = RuntimeWatchObserver(dispatch, tmp_path)
    dispatch.management.errors[("project-a", "external_task")] = RuntimeError("broken")
    _refresh(observer, 20000.0)
    src = _source(observer, "project-a", "external_task")
    assert src["everAvailable"] is True
    assert src["lastErrorCode"] == "RuntimeError"


def test_backend_unavailable_backoff_schedule_cap_persistence_and_reset(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_watch, "_CALLS", len(runtime_watch.KINDS) + 1)
    dispatch = StubDispatch(tmp_path)
    dispatch.management.errors[("project-a", "external_task")] = CodedError("offline", code="BACKEND_UNAVAILABLE")
    observer = RuntimeWatchObserver(dispatch, tmp_path)

    def external_calls() -> int:
        return sum(1 for proj, _, q in dispatch.management.calls if proj == "project-a" and q["kind"] == "external_task")

    expected_delays = [60.0, 120.0, 240.0, 480.0, 600.0, 600.0]
    now = 10000.0
    for idx, delay in enumerate(expected_delays, start=1):
        before = external_calls()
        _refresh(observer, now)
        assert external_calls() == before + 1
        src = _source(observer, "project-a", "external_task")
        assert src["backoffCount"] == idx
        assert src["nextRetryAt"] == now + delay
        assert src["lastErrorCode"] == "BACKEND_UNAVAILABLE"

        # Calls strictly before nextRetryAt must be skipped.
        _refresh(observer, now + 10.0)
        _refresh(observer, now + delay - 0.5)
        assert external_calls() == before + 1
        now += delay

    # Backoff survives restart.
    restarted = RuntimeWatchObserver(dispatch, tmp_path)
    before_restart_call = external_calls()
    _refresh(restarted, now - 10.0)
    assert external_calls() == before_restart_call

    # Recovery clears backoff completely.
    dispatch.management.errors.clear()
    _refresh(restarted, now)
    assert external_calls() == before_restart_call + 1
    src = _source(restarted, "project-a", "external_task")
    assert "backoffCount" not in src
    assert "nextRetryAt" not in src
    assert "lastErrorCode" not in src
    assert "lastFailedAt" not in src
    assert src["failures"] == 0

    # New BACKEND_UNAVAILABLE starts back at 60s.
    dispatch.management.errors[("project-a", "external_task")] = CodedError("offline again", code="BACKEND_UNAVAILABLE")
    _refresh(restarted, now + 100.0)
    src = _source(restarted, "project-a", "external_task")
    assert src["backoffCount"] == 1
    assert src["nextRetryAt"] == now + 160.0

    # Clock moving backward does not trap the source in backoff.
    before_skew = external_calls()
    dispatch.management.errors.clear()
    _refresh(restarted, now + 50.0)
    assert external_calls() == before_skew + 1


def test_backoff_skips_offline_project_without_starving_healthy_project(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_watch, "_CALLS", 3)
    dispatch = StubDispatch(tmp_path, projects=("project-a", "project-b"))
    dispatch.management.errors[("project-a", "*")] = CodedError("offline", code="BACKEND_UNAVAILABLE")
    observer = RuntimeWatchObserver(dispatch, tmp_path)

    # First 3 ticks touch project-a's 8 runtime kinds (commands succeeds locally) so all 8 enter 60s backoff.
    for tick in range(3):
        _refresh(observer, 10000.0 + tick)

    a_runtime_calls_before = sum(1 for p, _, _ in dispatch.management.calls if p == "project-a")
    b_runtime_calls_before = sum(1 for p, _, _ in dispatch.management.calls if p == "project-b")

    # Next 4 ticks wrap past project-a's 8 backed-off lanes, making 0 runtime calls to project-a while serving project-b.
    for tick in range(4):
        _refresh(observer, 10010.0 + tick)

    a_runtime_calls_after = sum(1 for p, _, _ in dispatch.management.calls if p == "project-a")
    b_runtime_calls_after = sum(1 for p, _, _ in dispatch.management.calls if p == "project-b")
    assert a_runtime_calls_after == a_runtime_calls_before
    assert b_runtime_calls_after >= b_runtime_calls_before + len(runtime_watch.KINDS) + 2


def test_one_runtime_denial_then_local_grant_probe_and_automatic_resume(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_watch, "_CALLS", len(runtime_watch.KINDS) + 1)
    dispatch = StubDispatch(tmp_path)
    denied = CodedError("missing", code="SCOPE_DENIED")
    dispatch.management.errors[("project-a", "*")] = denied
    observer = RuntimeWatchObserver(dispatch, tmp_path)
    assert _refresh(observer, 10000) == []
    assert len(dispatch.management.calls) == 1

    def probe(project, scope):
        assert (project, scope) == ("project-a", "operations:read")
        raise denied

    monkeypatch.setattr(dispatch, "_authorize_receipt_observation", probe, raising=False)
    assert _refresh(observer, 10020) == []
    assert len(dispatch.management.calls) == 1
    assert _source(observer, "project-a", "commands")["lastSeen"] == 10020
    dispatch.management.errors.clear()
    dispatch._authorize_receipt_observation = lambda *_: "verified"
    assert _refresh(observer, 10040) == []
    assert observer.status["state"] == "ready"


def test_transition_logging_and_denied_main_project_recovery(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(runtime_watch, "_CALLS", len(runtime_watch.KINDS) + 1)
    dispatch = StubDispatch(tmp_path)
    dispatch.management.errors[("project-a", "*")] = CodedError("SECRET missing scope", code="SCOPE_DENIED")
    observer = RuntimeWatchObserver(dispatch, tmp_path)

    with caplog.at_level(logging.INFO, logger=runtime_watch.__name__):
        assert _refresh(observer, 10000.0) == []
        denied_count_first = sum(1 for r in caplog.records if "source_denied" in r.getMessage())
        assert denied_count_first >= 1

        # Repeated cycles with same SCOPE_DENIED must not spam logs.
        assert _refresh(observer, 10010.0) == []
        assert _refresh(observer, 10020.0) == []
        denied_count_after = sum(1 for r in caplog.records if "source_denied" in r.getMessage())
        assert denied_count_after == denied_count_first

        src = _source(observer, "project-a", "external_task")
        assert src["coverage"] == "unavailable"
        assert src["lastErrorCode"] == "SCOPE_DENIED"
        assert src["lastFailedAt"] == 10020.0

        # Switch to BACKEND_UNAVAILABLE: logs once on transition, not every retry.
        dispatch.management.errors[("project-a", "*")] = CodedError("SECRET offline", code="BACKEND_UNAVAILABLE")
        assert _refresh(observer, 10030.0) == []
        failed_first = sum(1 for r in caplog.records if "source_failed" in r.getMessage())
        assert failed_first == len(runtime_watch.KINDS)

        assert _refresh(observer, 10095.0) == []
        failed_second = sum(1 for r in caplog.records if "source_failed" in r.getMessage())
        assert failed_second == failed_first

        # Main-project-like source recovers: logs source_recovered and resumes real task event emission.
        dispatch.management.errors.clear()
        dispatch.management.rows[("project-a", "external_task")] = [_operation(status="failed")]
        events = _refresh(observer, 10300.0)
        assert any(e["runtimeKind"] == "external_task" and e["issue"] == "terminal" for e in events)
        recovered_logs = [r.getMessage() for r in caplog.records if "source_recovered" in r.getMessage()]
        assert len(recovered_logs) >= len(runtime_watch.KINDS)
        src_recovered = _source(observer, "project-a", "external_task")
        assert "lastErrorCode" not in src_recovered
        assert "lastFailedAt" not in src_recovered
        assert src_recovered["everAvailable"] is True

        # Secrets never leak into logs.
        assert all("SECRET" not in r.getMessage() for r in caplog.records)


def test_state_validation_accepts_new_fields_and_rejects_invalid_or_unknown_fields(tmp_path):
    dispatch = StubDispatch(tmp_path)
    binding = _digest(str(tmp_path / "project-a"))
    key = _digest(["project-a", "external_task"])
    state_file = tmp_path / "runtime-watch.json"

    def write_source(extra: dict):
        base = {
            "projectId": "project-a",
            "runtimeKind": "external_task",
            "binding": binding,
            "offset": 0,
            "failures": 2,
            "coverage": "unknown",
            **extra,
        }
        state_file.write_text(
            json.dumps({"schemaVersion": 1, "cursor": 0, "sources": {key: base}, "rows": {}}),
            encoding="utf-8",
        )

    # Valid new fields load cleanly.
    write_source({
        "lastErrorCode": "BACKEND_UNAVAILABLE",
        "lastFailedAt": 12345.5,
        "everAvailable": False,
        "backoffCount": 3,
        "nextRetryAt": 12585.5,
        "notFound": 2,
    })
    observer = RuntimeWatchObserver(dispatch, tmp_path)
    assert observer._state["sources"][key]["lastErrorCode"] == "BACKEND_UNAVAILABLE"
    assert observer._state["sources"][key]["notFound"] == 2

    # Legacy file without new fields still loads cleanly.
    write_source({})
    observer = RuntimeWatchObserver(dispatch, tmp_path)
    assert "lastErrorCode" not in observer._state["sources"][key]

    # Unknown or invalid field values are rejected.
    invalid_cases = [
        {"unknownField": "nope"},
        {"lastErrorCode": ""},
        {"lastErrorCode": "A" * 65},
        {"lastErrorCode": "C:/secret/path"},
        {"lastErrorCode": "has space"},
        {"lastErrorCode": 123},
        {"lastFailedAt": True},
        {"lastFailedAt": "12345"},
        {"everAvailable": 1},
        {"everAvailable": "true"},
        {"backoffCount": -1},
        {"backoffCount": True},
        {"backoffCount": 1.5},
        {"nextRetryAt": True},
        {"nextRetryAt": "999"},
        {"notFound": -1},
        {"notFound": True},
        {"notFound": 1.5},
        {"notFound": "3"},
    ]
    for bad in invalid_cases:
        write_source(bad)
        with pytest.raises(RuntimeError, match="runtime_watch_state_invalid"):
            RuntimeWatchObserver(dispatch, tmp_path)


@pytest.mark.parametrize("status", ["needs_continue", "paused_limit"])
def test_resting_session_surfaces_after_grace_without_replay(tmp_path, monkeypatch, status):
    monkeypatch.setattr(runtime_watch, "_CALLS", len(runtime_watch.KINDS) + 1)
    dispatch = StubDispatch(tmp_path)
    key = ("project-a", "session_turn")
    dispatch.management.rows[key] = [_operation("session_turn", status="running")]
    observer = RuntimeWatchObserver(dispatch, tmp_path)
    assert _refresh(observer, 10000) == []
    dispatch.management.rows[key] = [_operation("session_turn", status=status)]
    assert _refresh(observer, 10100) == []
    due = 10100 + runtime_watch._BLOCK_AFTER
    events = _refresh(observer, due)
    assert [(e["issue"], e["status"]) for e in events] == [("attention_required", status)]
    assert _refresh(RuntimeWatchObserver(dispatch, tmp_path), due + 80) == events
    dispatch.management.rows[key] = [_operation("session_turn", status="running")]
    assert _refresh(observer, due + 180) == []


def test_platform_followup_distinguishes_same_id_across_owners_and_projects(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_watch, "_CALLS", 2 * (len(runtime_watch.KINDS) + 1))
    dispatch = StubDispatch(tmp_path, ("project-a", "project-b"))
    row = _operation("session_queue", "q", "blocked")
    dispatch.management.rows["project-a", "session_queue"] = [row, dict(row, sessionId="other")]
    dispatch.management.rows["project-b", "session_queue"] = [row]
    observer = RuntimeWatchObserver(dispatch, tmp_path)
    assert not _refresh(observer, 10000)
    events = _refresh(observer, 10400)
    assert {(e["projectId"], e["sessionId"]) for e in events} == {
        ("project-a", "session-1"), ("project-a", "other"), ("project-b", "session-1")}
    assert len({e["eventId"] for e in events}) == 3
    assert observer.status["state"] == "ready"


@pytest.mark.parametrize("bad", [{}, {"sessionId": "other", "revision": ""}])
def test_platform_followup_bad_page_cannot_seed_a_false_episode(tmp_path, monkeypatch, bad):
    monkeypatch.setattr(runtime_watch, "_CALLS", len(runtime_watch.KINDS) + 1)
    dispatch = StubDispatch(tmp_path)
    row = _operation("session_queue", "q", "blocked")
    dispatch.management.rows["project-a", "session_queue"] = [row, dict(row, **bad)]
    observer = RuntimeWatchObserver(dispatch, tmp_path)
    assert not _refresh(observer, 10000)
    assert observer.status["state"] == "partial"
    assert not observer._state["rows"]
    dispatch.management.rows["project-a", "session_queue"] = [row]
    assert not _refresh(observer, 10400)


def test_platform_followup_history_leaves_room_for_live_operations(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_watch, "_CALLS", len(runtime_watch.KINDS) + 1)
    dispatch = StubDispatch(tmp_path)
    rows = [_operation("runtime_task", str(i), "completed") for i in range(10)]
    dispatch.management.rows["project-a", "runtime_task"] = rows + [_operation("runtime_task", "live", "running")]
    observer = RuntimeWatchObserver(dispatch, tmp_path)
    monkeypatch.setattr(runtime_watch, "_MAX_ROWS", 10)
    for tick in range(4):
        assert not _refresh(observer, 10000 + tick)
    assert observer.status["state"] == "ready"
    assert len(observer._state["rows"]) == 1
    dispatch.management.rows["project-a", "runtime_task"] = [_operation("runtime_task", "live", "completed")]
    events = _refresh(observer, 10100)
    assert [(e["resourceId"], e["issue"]) for e in events] == [("live", "terminal")]
