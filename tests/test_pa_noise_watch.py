from __future__ import annotations

import asyncio
import json

import pytest

from core.assistant_runtime.dispatch import DispatchService
from tests.test_assistant_platform_watch import dispatch_setup as dispatch_setup
from tests.test_assistant_platform_watch import operation
from tests.test_assistant_platform_watch import platform as platform


def _dispatch(dispatch_id, status="running", code="BACKEND_UNAVAILABLE"):
    task = f"task-{dispatch_id}"
    return {"dispatchId": dispatch_id, "projectId": "project-a", "nativeTaskId": task,
            "receipt": {"taskId": task, "status": status}, "lastError": {"code": code}}


def _observe(observer, rows, now):
    return asyncio.run(observer.refresh(now=now, dispatch_rows=list(rows.values())))


def test_groups_only_proven_shared_backend_failure_and_keeps_members(platform, monkeypatch):
    _, dispatch, runtime = platform
    observer = runtime._runtime
    rows = {row["dispatchId"]: row for row in (
        _dispatch("a"), _dispatch("b"), _dispatch("c", "succeeded"),
        _dispatch("d", code="READ_FAILED"), _dispatch("e", code="READ_FAILED"),
    )}
    monkeypatch.setattr(dispatch, "_read", rows.__getitem__, raising=False)
    assert _observe(observer, rows, 10000) == []
    assert _observe(observer, rows, 10061) == []
    events = {item["resourceId"]: item for item in _observe(observer, rows, 10122)}
    assert set(events) == {"task-a", "task-c", "task-d", "task-e"}
    assert observer.dispatch_failure_members(events["task-a"]) == (("task-b", "b"),)
    rows["b"]["lastError"] = None
    assert observer.dispatch_failure_members(events["task-a"]) == ()


def test_only_matching_completed_dispatch_deletion_clears_watch_checkpoint(platform, monkeypatch, tmp_path):
    root, dispatch, runtime = platform
    observer = runtime._runtime
    rows = {"dispatch-1": _dispatch("dispatch-1")}
    monkeypatch.setattr(dispatch, "_read", rows.__getitem__, raising=False)
    monkeypatch.setattr(dispatch, "_root", tmp_path, raising=False)
    monkeypatch.setattr(dispatch, "_binding", DispatchService._binding, raising=False)
    records = tmp_path / "records"
    records.mkdir()
    record = records / "dispatch-1.json"
    record.write_text("{}")
    monkeypatch.setattr(dispatch, "_path", lambda dispatch_id: records / f"{dispatch_id}.json", raising=False)
    marker = tmp_path / "deleted" / record.name
    marker.parent.mkdir()
    _observe(observer, rows, 10000)
    _observe(observer, {}, 10061)
    assert any(source.get("dispatchId") == "dispatch-1" for source in observer._state["sources"].values())
    proof = {"schemaVersion": 1, "kind": "dispatch", "dispatchId": "dispatch-1", "projectId": "project-a",
             "agentId": "pa", "directSessionId": "session", "projectBinding": dispatch._binding(root),
             "requestDigest": "a" * 64, "localOnly": True}
    marker.write_text(json.dumps(proof))
    _observe(observer, {}, 10122)
    assert any(source.get("dispatchId") == "dispatch-1" for source in observer._state["sources"].values())
    record.unlink()
    marker.write_text(json.dumps({**proof, "projectBinding": "b" * 64}))
    _observe(observer, {}, 10183)
    assert any(source.get("dispatchId") == "dispatch-1" for source in observer._state["sources"].values())
    marker.write_text(json.dumps(proof))
    _observe(observer, rows, 10244)
    assert not any(source.get("dispatchId") == "dispatch-1" for source in observer._state["sources"].values())


def test_confirmed_session_cleanup_invalidates_observation_and_stale_snapshot(platform):
    root, dispatch, runtime = platform
    observer = runtime._runtime
    dispatch.management.rows["session_turn"] = [operation("session_turn", "turn-1", "failed")]
    event, = _observe(observer, {}, 10000)
    assert observer.current(event)
    assert runtime.forget_cleaned_session_turn("project-a", "session-1", "turn-1", project_binding=root)
    assert not observer.current(event)
    assert _observe(observer, {}, 10061) == []
    assert not any(row.get("ref", {}).get("resourceId") == "turn-1" for row in observer._state["rows"].values())

@pytest.mark.parametrize(("status", "cleaned_session", "retired"), [
    ("deleted", "session-1", True),
    ("partial", "session-1", False),
    ("deleted", "another-session", False),
    ("deleted", None, False),
])
def test_session_cleanup_only_retires_exact_deleted_turn(platform, monkeypatch, status, cleaned_session, retired):
    from core.assistant_runtime.task_session_cleanup import task_session_cleanup

    root, dispatch, runtime = platform
    observer = runtime._runtime
    dispatch.management.rows["session_turn"] = [operation("session_turn", "turn-1", "failed")]
    event, = _observe(observer, {}, 10000)
    dispatch_row = {**dispatch.row, "projectBinding": DispatchService._binding(root)}
    monkeypatch.setattr(dispatch, "_read", lambda _dispatch_id: dispatch_row, raising=False)
    monkeypatch.setattr(dispatch, "_dispatch_lock", lambda _dispatch_id: asyncio.Lock(), raising=False)
    monkeypatch.setattr(dispatch, "_binding", DispatchService._binding, raising=False)

    async def call(_project, _cleanup):
        return {"taskId": "task-1", "sessionId": "session-1", "status": status,
                "cleanedSessionId": cleaned_session, "cleanedTurnId": "turn-1"}

    monkeypatch.setattr(dispatch, "_call", call, raising=False)
    result = asyncio.run(task_session_cleanup(dispatch, {"project_id": "project-a", "dispatch_id": "dispatch-1",
        "native_task_id": "task-1", "session_id": "session-1", "expected_revision": 1, "fingerprint": "a" * 64},
        execute=True))
    assert result["status"] == status
    assert observer.current(event) is not retired
    assert "cleanedSessionId" not in result and "cleanedTurnId" not in result


def test_history_separates_detached_bindings_without_erasing_ledger(platform, monkeypatch):
    import hashlib
    root, dispatch, runtime = platform
    monkeypatch.setattr(dispatch, "_admitted_projects", lambda: {"project-a": root})
    binding = hashlib.sha256(str(root).encode()).hexdigest()
    entries = [{"event": {"projectId": project}, "projectBinding": digest} for project, digest in [
        ("project-a", binding), ("old", binding), ("project-a", "b" * 64), ("old", None)]]
    runtime._state["entries"] = entries
    assert runtime.platform_observation["deliveryHistory"] == {"current": 1, "archived": 2, "unverified": 1}
    assert len(entries) == 4
    runtime._state["entries"] = []
