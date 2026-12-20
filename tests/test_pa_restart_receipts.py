"""Same-turn restart receipt guard regressions."""

import asyncio

import pytest

from core.assistant_runtime.actions import bind_actions, execute_action, unbind_actions
from core.assistant_runtime import actions


class Registry:
    def __init__(self, root=None):
        self.root = root

    def project_ids(self):
        return ("p:main",)

    def _project(self, project_id, require_available=True):
        if project_id != "p:main":
            raise ValueError("Project is not authorized")
        return self.root


class ScriptedBroker:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def invoke(self, action, request, **kwargs):
        self.calls.append((action, dict(request)))
        if not self.responses:
            raise AssertionError("unexpected main_control invocation")
        return self.responses.pop(0)


def _runtime(turn_id="turn-1"):
    return {"agentId": "a", "sessionId": "s", "turnId": turn_id}


def _args(request_id):
    return {"project_id": "p:main", "operation": "restart", "request_id": request_id}


def _result(request_id, state, code, **extra):
    return {"schemaVersion": 1, "projectId": "p:main", "operation": "restart",
            "requestId": request_id, "state": state, "code": code, **extra}


@pytest.mark.anyio
async def test_same_turn_lifecycle_failed_blocks_changed_id_and_points_to_original_receipt():
    service = Registry()
    broker = ScriptedBroker([
        _result("restart-1", "rejected", "lifecycle_failed"),
        _result("restart-2", "completed", "accepted", accepted=True),
    ])
    bind_actions(service, asyncio.get_running_loop(), main_control=broker)
    runtime = _runtime()
    try:
        first = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-1"), runtime=runtime, governed=True)
        assert first["ok"] is False and first["state"] == "rejected" and first["code"] == "lifecycle_failed"
        assert first["receiptAction"] == {"action": "project_lifecycle_receipt", "parameters": {
            "project_id": "p:main", "operation": "restart", "request_id": "restart-1"}}
        assert len(broker.calls) == 1

        second = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-2"), runtime=runtime, governed=True)
        assert second["ok"] is False and second["code"] == "restart_outcome_unconfirmed"
        assert second["requestId"] == "restart-1" and second["originalRequestId"] == "restart-1"
        assert second["requestedRequestId"] == "restart-2" and second["state"] == "unknown"
        assert second["priorState"] == "rejected" and second["priorCode"] == "lifecycle_failed"
        assert second["receiptAction"]["parameters"]["request_id"] == "restart-1"
        assert second["nextAction"]["action"] == "project_lifecycle_receipt"
        assert len(broker.calls) == 1

        unapproved = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-3"), runtime=runtime)
        assert unapproved["status"] == "approval_required" and len(broker.calls) == 1

        other_turn = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-2"), runtime=_runtime("turn-2"), governed=True)
        assert other_turn["state"] == "completed" and len(broker.calls) == 2
        assert broker.calls[-1][1]["requestId"] == "restart-2"
    finally:
        unbind_actions(service)


@pytest.mark.anyio
async def test_queued_and_unbound_receipt_stay_pending_until_receipt_completes():
    service = Registry()
    broker = ScriptedBroker([
        _result("restart-1", "queued", "restart_queued", accepted=True),
        _result("restart-1", "unknown", "request_unbound"),
        _result("restart-1", "completed", "accepted", accepted=True),
        _result("restart-2", "completed", "accepted", accepted=True),
    ])
    bind_actions(service, asyncio.get_running_loop(), main_control=broker)
    runtime = _runtime()
    try:
        queued = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-1"), runtime=runtime, governed=True)
        assert queued["state"] == "queued" and queued["code"] == "restart_queued"
        assert "ok" not in queued

        blocked = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-2"), runtime=runtime, governed=True)
        assert blocked["ok"] is False and blocked["requestId"] == "restart-1"
        assert blocked["priorState"] == "queued" and "queued" in blocked["message"]
        assert "queued" in blocked["nextStep"]
        assert len(broker.calls) == 1

        receipt = await asyncio.to_thread(
            execute_action, "project_lifecycle_receipt", _args("restart-1"), runtime=runtime)
        assert receipt["ok"] is False and receipt["state"] == "unknown" and receipt["code"] == "request_unbound"
        assert receipt["receiptAction"]["parameters"]["request_id"] == "restart-1"
        assert len(broker.calls) == 2

        completed = await asyncio.to_thread(
            execute_action, "project_lifecycle_receipt", _args("restart-1"), runtime=runtime)
        assert completed == _result("restart-1", "completed", "accepted", accepted=True)
        assert len(broker.calls) == 3

        retried = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-2"), runtime=runtime, governed=True)
        assert retried["state"] == "completed" and len(broker.calls) == 4
    finally:
        unbind_actions(service)


@pytest.mark.anyio
async def test_lifecycle_unknown_blocks_new_id_but_original_id_can_join():
    service = Registry()
    broker = ScriptedBroker([
        _result("restart-1", "unknown", "control_unavailable"),
        _result("restart-1", "completed", "accepted", accepted=True),
        _result("restart-2", "completed", "accepted", accepted=True),
    ])
    bind_actions(service, asyncio.get_running_loop(), main_control=broker)
    runtime = _runtime()
    try:
        first = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-1"), runtime=runtime, governed=True)
        assert first["ok"] is False and first["state"] == "unknown"
        blocked = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-2"), runtime=runtime, governed=True)
        assert blocked["ok"] is False and len(broker.calls) == 1

        joined = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-1"), runtime=runtime, governed=True)
        assert joined["state"] == "completed" and len(broker.calls) == 2
        after = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-2"), runtime=runtime, governed=True)
        assert after["state"] == "completed" and len(broker.calls) == 3
    finally:
        unbind_actions(service)


@pytest.mark.anyio
async def test_status_unavailable_and_unbound_receipt_return_ok_false():
    service = Registry()
    broker = ScriptedBroker([
        {"schemaVersion": 1, "projectId": "p:main", "operation": "status",
         "accepted": False, "code": "status_unavailable"},
        _result("restart-9", "unknown", "request_unbound"),
    ])
    bind_actions(service, asyncio.get_running_loop(), main_control=broker)
    runtime = _runtime()
    try:
        status = await asyncio.to_thread(
            execute_action, "project_status", {"project_id": "p:main"}, runtime=runtime)
        assert status["ok"] is False and status["code"] == "status_unavailable"
        receipt = await asyncio.to_thread(
            execute_action, "project_lifecycle_receipt", _args("restart-9"), runtime=runtime)
        assert receipt["ok"] is False and receipt["code"] == "request_unbound"
        assert receipt["receiptAction"]["parameters"]["request_id"] == "restart-9"
        assert len(broker.calls) == 2
    finally:
        unbind_actions(service)


@pytest.mark.anyio
async def test_definite_rejection_and_completed_restart_do_not_latch():
    service = Registry()
    broker = ScriptedBroker([
        _result("restart-a", "rejected", "busy"),
        _result("restart-b", "completed", "accepted", accepted=True),
        _result("restart-c", "completed", "accepted", accepted=True),
    ])
    bind_actions(service, asyncio.get_running_loop(), main_control=broker)
    runtime = _runtime()
    try:
        rejected = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-a"), runtime=runtime, governed=True)
        assert rejected["state"] == "rejected" and rejected["code"] == "busy"
        completed = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-b"), runtime=runtime, governed=True)
        assert completed["state"] == "completed"
        again = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-c"), runtime=runtime, governed=True)
        assert again["state"] == "completed" and len(broker.calls) == 3
        assert [call[1]["requestId"] for call in broker.calls] == ["restart-a", "restart-b", "restart-c"]
    finally:
        unbind_actions(service)


@pytest.mark.anyio
@pytest.mark.parametrize("code", [
    "lifecycle_failed", "cancelled", "request_unbound", "receipt_unavailable",
])
async def test_unknown_attempted_codes_never_trigger_drift_fallback(tmp_path, monkeypatch, code):
    spawn_calls = []
    monkeypatch.setattr(actions.subprocess, "run", lambda *a, **k: spawn_calls.append((a, k)))
    exe = tmp_path / "VibelutionLauncher.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(actions, "_launcher_executable", lambda: exe)
    service = Registry(tmp_path)
    broker = ScriptedBroker([_result("restart-1", "unknown", code)])
    actions._arm_identity_drift("p:main")
    bind_actions(service, asyncio.get_running_loop(), main_control=broker)
    runtime = _runtime()
    try:
        first = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-1"), runtime=runtime, governed=True)
        assert first["ok"] is False and first["state"] == "unknown" and first["code"] == code
        assert first["receiptAction"]["parameters"]["request_id"] == "restart-1"
        assert spawn_calls == []
        blocked = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-2"), runtime=runtime, governed=True)
        assert blocked["ok"] is False and blocked["requestId"] == "restart-1"
        assert blocked["priorCode"] == code and len(broker.calls) == 1
        assert spawn_calls == []
    finally:
        unbind_actions(service)


@pytest.mark.anyio
async def test_receipt_queries_for_other_id_or_non_restart_keep_original_pending():
    service = Registry()
    broker = ScriptedBroker([
        _result("restart-1", "unknown", "lifecycle_failed"),
        _result("restart-9", "unknown", "request_unbound"),
        _result("restart-2", "unknown", "request_unbound"),
    ])
    bind_actions(service, asyncio.get_running_loop(), main_control=broker)
    runtime = _runtime()
    try:
        first = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-1"), runtime=runtime, governed=True)
        assert first["ok"] is False

        stop_receipt = await asyncio.to_thread(
            execute_action, "project_lifecycle_receipt",
            {"project_id": "p:main", "operation": "stop", "request_id": "restart-9"}, runtime=runtime)
        assert stop_receipt["ok"] is False and "receiptAction" not in stop_receipt

        other_receipt = await asyncio.to_thread(
            execute_action, "project_lifecycle_receipt", _args("restart-2"), runtime=runtime)
        assert other_receipt["ok"] is False and len(broker.calls) == 3

        blocked = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-2"), runtime=runtime, governed=True)
        assert blocked["ok"] is False and blocked["requestId"] == "restart-1"
        assert blocked["originalRequestId"] == "restart-1" and len(broker.calls) == 3
    finally:
        unbind_actions(service)


@pytest.mark.anyio
async def test_timeout_without_fallback_locks_original_request_id(monkeypatch):
    service = Registry()
    broker = ScriptedBroker([])
    bind_actions(service, asyncio.get_running_loop(), main_control=broker)
    runtime = _runtime()

    def expire(coroutine, loop):
        coroutine.close()

        class Future:
            def result(self, timeout):
                raise TimeoutError()

            def cancel(self):
                return False

        return Future()

    monkeypatch.setattr(actions.asyncio, "run_coroutine_threadsafe", expire)
    try:
        with pytest.raises(ValueError, match="原生请求尚未确认"):
            await asyncio.to_thread(
                execute_action, "project_lifecycle", _args("restart-1"), runtime=runtime, governed=True)
        blocked = await asyncio.to_thread(
            execute_action, "project_lifecycle", _args("restart-2"), runtime=runtime, governed=True)
        assert blocked["ok"] is False and blocked["requestId"] == "restart-1"
        assert blocked["priorState"] == "unknown" and blocked["priorCode"] == "timeout"
        assert broker.calls == []
    finally:
        unbind_actions(service)
