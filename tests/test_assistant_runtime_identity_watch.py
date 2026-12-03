"""A runtime identity refusal is a read boundary, never a new paid task."""
from __future__ import annotations

import asyncio
import threading
from copy import deepcopy

import pytest

from core.assistant_runtime import patrol
from core.web.services.session import proactive
from tests.test_assistant_platform_watch import operation, platform as platform_setup
from tests.test_assistant_runtime_patrol import setup as dispatch_setup


@pytest.fixture
def platform(platform_setup, monkeypatch):
    _, dispatch, _ = platform_setup
    monkeypatch.setattr(dispatch, "_read", lambda dispatch_id: deepcopy(dispatch.row), raising=False)
    return platform_setup


def refresh(runtime, now, rows=()):
    return asyncio.run(runtime._runtime.refresh(now=now, dispatch_rows=rows))


def mismatch():
    error = RuntimeError("SECRET wrong runtime identity")
    error.code = "RUNTIME_IDENTITY_MISMATCH"
    return error


@pytest.mark.parametrize("phase", ["receipt", "reconciliation"])
def test_management_runtime_mismatch_keeps_original_request_without_paid_review(platform, monkeypatch, phase):
    _, dispatch, runtime = platform
    ref = {"projectId": "project-a", "action": "flow_save", "requestId": "original-request"}
    dispatch.management.requests = [ref]
    original = dispatch.management.receipt
    if phase == "reconciliation":
        async def unknown(*args, **kwargs):
            return {**ref, "verified": False, "status": "unknown"}
        monkeypatch.setattr(dispatch.management, "receipt", unknown)

    async def refused(*args, **kwargs):
        raise mismatch()

    monkeypatch.setattr(dispatch.management, phase, refused, raising=False)
    calls = []
    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lambda **kw: calls.append(kw))
    for now in (10000, 10200, 10600, 11200):
        events = refresh(runtime, now)
        assert events == []
        assert runtime.inspect(events, now=now)["wake"] == "none"
    assert not calls
    assert dispatch.management.requests == [ref]
    item = next(row for row in runtime._runtime._state["rows"].values() if row["ref"] == ref)
    assert item["status"] == "unavailable" and item["failures"] == 0
    assert "failedAt" not in item
    monkeypatch.setattr(dispatch.management, "receipt", original)
    assert refresh(runtime, 12000) == []
    assert item["status"] == "confirmed"


@pytest.mark.parametrize("refresh_before_inspect", [True, False])
def test_dispatch_mismatch_retracts_stale_read_failure_across_restart(platform, monkeypatch, refresh_before_inspect):
    root, dispatch, runtime = platform
    row = {"projectId": "project-a", "dispatchId": "dispatch-original", "nativeTaskId": "task-original",
           "lastError": {"code": "NETWORK_ERROR"}, "receipt": {"taskId": "task-original", "status": "succeeded"}}
    dispatch.row = row
    for now in (10000, 10200):
        assert refresh(runtime, now, [row]) == []
    stale = refresh(runtime, 10400, [row])[0]
    assert runtime._runtime.current(stale)
    row["lastError"] = {"code": "RUNTIME_IDENTITY_MISMATCH"}
    frozen = deepcopy(row)
    calls = []
    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lambda **kw: calls.append(kw) or {"accepted": True})
    for now in (10600, 11000, 11400):
        if refresh_before_inspect:
            assert refresh(runtime, now, [row]) == []
        assert not runtime._runtime.current(stale)
        assert runtime.inspect([stale], now=now)["wake"] == "none"
    assert row == frozen and not calls
    runtime.close()
    restarted = patrol.LauncherPatrol(root, "pa", "session", dispatch)
    assert refresh(restarted, 12000, [row]) == []
    assert restarted.inspect([stale], now=12000)["wake"] == "none"
    assert not calls and row == frozen
    row["lastError"] = None
    assert refresh(restarted, 12400, [row]) == []
    assert restarted.inspect([row], now=12400)["wake"] == "accepted"
    assert len(calls) == 1
    restarted.close()


def test_runtime_identity_change_invalidates_stale_runtime_reads(platform, monkeypatch):
    _, dispatch, runtime = platform
    dispatch.management.rows["external_task"] = [operation(status="failed")]
    stale = refresh(runtime, 10000)[0]
    original = dispatch.management.runtime

    async def refused(project, mode, **query):
        if query["kind"] == "team_run":
            raise mismatch()
        return await original(project, mode, **query)

    monkeypatch.setattr(dispatch.management, "runtime", refused)
    calls = []
    monkeypatch.setattr(proactive, "submit_session_proactive_turn", lambda **kw: calls.append(kw))
    assert refresh(runtime, 10200) == []
    assert not runtime._runtime.current(stale)
    assert runtime.inspect([stale], now=10200)["wake"] == "none"
    assert not calls and runtime.platform_observation["state"] == "partial"


def test_identity_mismatch_does_not_suppress_another_dispatch_read_failure(platform, monkeypatch):
    _, dispatch, runtime = platform
    rows = [
        {"projectId": "project-a", "dispatchId": "identity-dispatch", "nativeTaskId": "identity-task",
         "lastError": {"code": "RUNTIME_IDENTITY_MISMATCH"}},
        {"projectId": "project-a", "dispatchId": "network-dispatch", "nativeTaskId": "network-task",
         "lastError": {"code": "BACKEND_UNAVAILABLE"}},
    ]
    monkeypatch.setattr(dispatch, "_read", lambda dispatch_id: deepcopy(next(
        row for row in rows if row["dispatchId"] == dispatch_id)))
    frozen = deepcopy(rows)
    assert refresh(runtime, 10000, rows) == []
    assert refresh(runtime, 10200, rows) == []
    events = refresh(runtime, 10400, rows)
    assert [(event["resourceId"], event["issue"]) for event in events] == [("network-task", "read_failed")]
    assert rows == frozen


def test_stale_dispatch_identity_guard_reads_one_reference_without_inventory_scan(platform, monkeypatch):
    _, dispatch, runtime = platform
    row = {"projectId": "project-a", "dispatchId": "dispatch-original", "nativeTaskId": "task-original",
           "lastError": {"code": "NETWORK_ERROR"}}
    dispatch.row = row
    refresh(runtime, 10000, [row])
    refresh(runtime, 10200, [row])
    event = refresh(runtime, 10400, [row])[0]
    reads = []

    def read(dispatch_id):
        reads.append(dispatch_id)
        return deepcopy(row)

    monkeypatch.setattr(dispatch, "_read", read)
    monkeypatch.setattr(dispatch, "list_dispatches", lambda *a: pytest.fail("Full dispatch scan at admission"))
    row["lastError"] = {"code": "RUNTIME_IDENTITY_MISMATCH"}
    assert runtime.inspect([event], now=10600)["wake"] == "none"
    assert reads and set(reads) == {"dispatch-original"}


def test_stale_snapshot_cannot_publish_unbound_dispatch_candidate(platform, monkeypatch):
    _, dispatch, runtime = platform
    row = {"projectId": "project-a", "dispatchId": "dispatch-original", "nativeTaskId": "task-original",
           "lastError": {"code": "NETWORK_ERROR"}}
    dispatch.row = row
    refresh(runtime, 10000, [row])
    refresh(runtime, 10200, [row])
    stale_event = refresh(runtime, 10400, [row])[0]
    stale_snapshot = deepcopy(row)
    row["lastError"] = {"code": "RUNTIME_IDENTITY_MISMATCH"}
    observer = runtime._runtime
    published = observer._event
    attempted, completed = threading.Event(), threading.Event()
    admissions, workers, exposed = [], [], []

    def admit():
        # Probe the same lock used by current(), making the publication gap
        # deterministic without racing a scheduler or relying on a sleep.
        acquired = observer._lock.acquire(blocking=False)
        exposed.append(acquired)
        attempted.set()
        try:
            admissions.append(observer.current(stale_event))
        finally:
            if acquired:
                observer._lock.release()
            completed.set()

    def during_publication(*args, **kwargs):
        event = published(*args, **kwargs)
        if event["eventId"] == stale_event["eventId"]:
            worker = threading.Thread(target=admit)
            workers.append(worker)
            worker.start()
            assert attempted.wait(2)
            # If the lock was free, admission must finish before the dispatch
            # binding is attached. Otherwise it resumes after atomic publication.
            if exposed[0]:
                assert completed.wait(2)
        return event

    monkeypatch.setattr(observer, "_event", during_publication)
    try:
        assert refresh(runtime, 10600, [stale_snapshot]) == []
    finally:
        for worker in workers:
            worker.join(timeout=2)
    assert workers and completed.is_set()
    assert admissions == [False]
