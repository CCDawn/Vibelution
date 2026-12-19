"""Host-owned runtime drift maintenance: deterministic restarts, receipts and bounds."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from core.assistant_runtime.host import create_app
from core.assistant_runtime.runtime_maintenance import RuntimeMaintenance


DRIFT = {
    "checkout": "checkout0001",
    "info": "info00000001",
    "launcher": "launcher0001",
}


class FakeDispatch:
    def __init__(self, projects=("project-a",), probes=None):
        self.projects = tuple(projects)
        self.probes = dict(probes or {})
        self.recorded: list[str] = []

    def runtime_maintenance_project_ids(self):
        return self.projects

    async def probe_runtime_drift(self, project_id):
        probe = self.probes[project_id]
        if callable(probe):
            value = probe()
            return await value if asyncio.iscoroutine(value) else value
        if isinstance(probe, BaseException):
            raise probe
        return deepcopy(probe)

    def record_restart_window(self, project_id):
        self.recorded.append(project_id)


class FakeMainControl:
    def __init__(self, *results):
        self.results = list(results)
        self.calls: list[tuple[str, dict]] = []

    async def invoke(self, action, request):
        self.calls.append((action, dict(request)))
        if not self.results:
            raise AssertionError("unexpected main-control invocation")
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def request_id(project_id: str, drift: dict[str, str], attempt: int) -> str:
    key = "|".join(drift[name] for name in ("checkout", "info", "launcher"))
    material = "\0".join((
        "assistant-runtime-maintenance", project_id, "restart", key, str(attempt),
    )).encode("utf-8")
    return "maint-restart-" + hashlib.sha256(material).hexdigest()[:32]


def make_maintenance(dispatch, main_control, **overrides):
    options = {
        "agent_id": "local-assistant",
        "permission_reader": lambda: "full_access",
        "operator_tier_reader": lambda: True,
        "probe_timeout_seconds": 0.5,
        "invoke_timeout_seconds": 0.5,
        "retry_base_seconds": 120.0,
        "retry_max_seconds": 600.0,
        "queued_retry_after_seconds": 600.0,
        "max_attempts": 3,
        "clock": lambda: 0.0,
        "logger": logging.getLogger("tests.runtime_maintenance"),
    }
    options.update(overrides)
    return RuntimeMaintenance(dispatch, main_control, **options)


@pytest.mark.anyio
async def test_full_access_restart_is_deterministic_bounded_and_clears_when_current():
    clock = [0.0]
    dispatch = FakeDispatch(probes={"project-a": {"state": "lagging", "revisionDrift": dict(DRIFT)}})
    main_control = FakeMainControl(
        {"state": "completed", "code": "accepted"},
        {"state": "completed", "code": "accepted"},
    )
    maintenance = make_maintenance(dispatch, main_control, clock=lambda: clock[0])

    status = await maintenance.run_once()
    first_id = request_id("project-a", DRIFT, 1)
    assert main_control.calls == [(
        "project_lifecycle",
        {"projectId": "project-a", "operation": "restart", "requestId": first_id},
    )]
    assert dispatch.recorded == ["project-a"]
    assert status["state"] == "ready"
    assert status["observedProjects"] == 1
    assert status["laggingProjects"] == 1
    assert status["pendingRestarts"] == 0
    assert status["blockedProjects"] == 0
    assert status["projects"] == {
        "project-a": {
            "observed": "lagging",
            "action": "completed",
            "code": "accepted",
            "attempts": 1,
            "revisionDrift": DRIFT,
        },
    }

    # Retry backoff suppresses a duplicate request for the same drift tuple.
    await maintenance.run_once()
    assert len(main_control.calls) == 1

    clock[0] = 120.0
    status = await maintenance.run_once()
    assert main_control.calls[1] == (
        "project_lifecycle",
        {"projectId": "project-a", "operation": "restart",
         "requestId": request_id("project-a", DRIFT, 2)},
    )
    assert main_control.calls[0][1]["requestId"] != main_control.calls[1][1]["requestId"]
    assert status["projects"]["project-a"]["attempts"] == 2

    dispatch.probes["project-a"] = {"state": "current"}
    status = await maintenance.run_once()
    assert status == {
        "state": "ready",
        "observedProjects": 1,
        "laggingProjects": 0,
        "pendingRestarts": 0,
        "blockedProjects": 0,
        "projects": {},
    }


@pytest.mark.anyio
async def test_queued_restart_waits_then_uses_a_new_attempt_after_timeout():
    clock = [0.0]
    dispatch = FakeDispatch(probes={"project-a": {"state": "lagging", "revisionDrift": dict(DRIFT)}})
    main_control = FakeMainControl(
        {"state": "queued", "code": "restart_queued"},
        {"state": "completed", "code": "accepted"},
    )
    maintenance = make_maintenance(dispatch, main_control, clock=lambda: clock[0])

    status = await maintenance.run_once()
    assert status["pendingRestarts"] == 1
    assert status["projects"]["project-a"]["action"] == "queued"
    assert main_control.calls[0][1]["requestId"] == request_id("project-a", DRIFT, 1)

    clock[0] = 599.0
    status = await maintenance.run_once()
    assert len(main_control.calls) == 1
    assert status["projects"]["project-a"]["action"] == "queued"

    clock[0] = 600.0
    status = await maintenance.run_once()
    assert main_control.calls[1][1]["requestId"] == request_id("project-a", DRIFT, 2)
    assert status["pendingRestarts"] == 0
    assert status["projects"]["project-a"]["action"] == "completed"
    assert status["projects"]["project-a"]["attempts"] == 2
    assert dispatch.recorded == ["project-a"]


@pytest.mark.anyio
async def test_unknown_outcome_only_reconciles_its_original_request_id():
    dispatch = FakeDispatch(probes={"project-a": {"state": "lagging", "revisionDrift": dict(DRIFT)}})
    main_control = FakeMainControl(
        {"state": "unknown", "code": "control_timeout"},
        {"state": "unknown", "code": "request_unbound"},
        {"state": "completed", "code": "accepted"},
    )
    maintenance = make_maintenance(dispatch, main_control)
    original = request_id("project-a", DRIFT, 1)

    first = await maintenance.run_once()
    assert main_control.calls == [(
        "project_lifecycle",
        {"projectId": "project-a", "operation": "restart", "requestId": original},
    )]
    assert first["pendingRestarts"] == 1
    assert first["projects"]["project-a"]["action"] == "unknown"

    second = await maintenance.run_once()
    assert second["pendingRestarts"] == 1
    assert second["projects"]["project-a"]["action"] == "unknown"
    third = await maintenance.run_once()
    assert third["pendingRestarts"] == 0
    assert third["projects"]["project-a"]["action"] == "completed"
    assert [action for action, _ in main_control.calls] == [
        "project_lifecycle", "project_lifecycle_receipt", "project_lifecycle_receipt",
    ]
    assert [request["requestId"] for _, request in main_control.calls] == [original, original, original]
    assert dispatch.recorded == ["project-a"]


@pytest.mark.anyio
async def test_unknown_receipt_rejected_permanently_blocks_without_a_fresh_attempt():
    dispatch = FakeDispatch(probes={"project-a": {"state": "lagging", "revisionDrift": dict(DRIFT)}})
    main_control = FakeMainControl(
        {"state": "unknown", "code": "control_timeout"},
        {"state": "rejected", "code": "project_unavailable"},
    )
    maintenance = make_maintenance(dispatch, main_control)
    await maintenance.run_once()
    status = await maintenance.run_once()
    assert status["blockedProjects"] == 1
    assert status["projects"]["project-a"]["action"] == "blocked"
    assert status["projects"]["project-a"]["code"] == "project_unavailable"
    assert len(main_control.calls) == 2
    await maintenance.run_once()
    assert len(main_control.calls) == 2


@pytest.mark.anyio
async def test_permanent_rejection_blocks_until_the_drift_tuple_changes():
    changed = {**DRIFT, "info": "info00000002"}
    dispatch = FakeDispatch(probes={"project-a": {"state": "lagging", "revisionDrift": dict(DRIFT)}})
    main_control = FakeMainControl(
        {"state": "rejected", "code": "project_unavailable"},
        {"state": "completed", "code": "accepted"},
    )
    maintenance = make_maintenance(dispatch, main_control)

    status = await maintenance.run_once()
    assert status["blockedProjects"] == 1
    assert status["projects"]["project-a"]["action"] == "blocked"
    assert status["projects"]["project-a"]["code"] == "project_unavailable"
    await maintenance.run_once()
    assert len(main_control.calls) == 1

    dispatch.probes["project-a"] = {"state": "lagging", "revisionDrift": dict(changed)}
    status = await maintenance.run_once()
    assert main_control.calls[1][1]["requestId"] == request_id("project-a", changed, 1)
    assert status["projects"]["project-a"]["action"] == "completed"
    assert status["projects"]["project-a"]["attempts"] == 1
    assert status["projects"]["project-a"]["revisionDrift"] == changed


@pytest.mark.anyio
async def test_retryable_rejection_backs_off_and_exhausts_attempts():
    clock = [0.0]
    dispatch = FakeDispatch(probes={"project-a": {"state": "lagging", "revisionDrift": dict(DRIFT)}})
    main_control = FakeMainControl(
        {"state": "rejected", "code": "control_busy"},
        {"state": "rejected", "code": "control_busy"},
    )
    maintenance = make_maintenance(
        dispatch, main_control, clock=lambda: clock[0],
        max_attempts=2, retry_base_seconds=100.0, retry_max_seconds=100.0,
    )

    status = await maintenance.run_once()
    assert status["blockedProjects"] == 0
    assert status["projects"]["project-a"]["action"] == "rejected"
    clock[0] = 50.0
    await maintenance.run_once()
    assert len(main_control.calls) == 1

    clock[0] = 100.0
    status = await maintenance.run_once()
    assert main_control.calls[1][1]["requestId"] == request_id("project-a", DRIFT, 2)
    assert status["blockedProjects"] == 1
    assert status["projects"]["project-a"]["action"] == "exhausted"
    assert status["projects"]["project-a"]["attempts"] == 2

    clock[0] = 10_000.0
    await maintenance.run_once()
    assert len(main_control.calls) == 2


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("preset", "operator_tier", "permission_error", "tier_error", "expected_code"),
    [
        ("request_approval", True, False, False, "MANAGEMENT_PERMISSION_REQUIRED"),
        ("auto_review", True, False, False, "MANAGEMENT_PERMISSION_REQUIRED"),
        ("full_access", False, False, False, "OPERATOR_TIER_DISABLED"),
        ("full_access", True, True, False, "MANAGEMENT_PERMISSION_UNAVAILABLE"),
        ("full_access", True, False, True, "OPERATOR_TIER_DISABLED"),
    ],
)
async def test_auto_restart_requires_full_access_and_an_open_operator_tier(
    preset, operator_tier, permission_error, tier_error, expected_code,
):
    dispatch = FakeDispatch(probes={"project-a": {"state": "lagging", "revisionDrift": dict(DRIFT)}})
    main_control = FakeMainControl()

    def read_permission():
        if permission_error:
            raise RuntimeError("private settings failure")
        return preset

    def read_tier():
        if tier_error:
            raise RuntimeError("private config failure")
        return operator_tier

    maintenance = make_maintenance(
        dispatch, main_control,
        permission_reader=read_permission, operator_tier_reader=read_tier,
    )
    status = await maintenance.run_once()
    assert main_control.calls == []
    assert status["blockedProjects"] == 1
    assert status["projects"]["project-a"]["action"] == "blocked"
    assert status["projects"]["project-a"]["code"] == expected_code
    assert status["projects"]["project-a"]["observed"] == "lagging"
    assert status["projects"]["project-a"]["revisionDrift"] == DRIFT


@pytest.mark.anyio
async def test_management_permission_upgrade_unblocks_a_waiting_drift():
    current = {"preset": "request_approval"}
    dispatch = FakeDispatch(probes={"project-a": {"state": "lagging", "revisionDrift": dict(DRIFT)}})
    main_control = FakeMainControl({"state": "completed", "code": "accepted"})
    maintenance = make_maintenance(
        dispatch, main_control, permission_reader=lambda: current["preset"],
    )

    blocked = await maintenance.run_once()
    assert blocked["projects"]["project-a"]["action"] == "blocked"
    assert main_control.calls == []

    current["preset"] = "full_access"
    completed = await maintenance.run_once()
    assert completed["projects"]["project-a"]["action"] == "completed"
    assert len(main_control.calls) == 1
    assert main_control.calls[0][0] == "project_lifecycle"


@pytest.mark.anyio
async def test_identity_mismatch_blocks_without_a_restart_request():
    dispatch = FakeDispatch(probes={
        "project-a": {
            "state": "identity_mismatch",
            "code": "RUNTIME_IDENTITY_MISMATCH",
            "reason": "protocol_mismatch",
        },
    })
    main_control = FakeMainControl()
    maintenance = make_maintenance(dispatch, main_control)

    status = await maintenance.run_once()
    assert main_control.calls == []
    assert status["laggingProjects"] == 0
    assert status["blockedProjects"] == 1
    assert status["projects"]["project-a"]["observed"] == "identity_mismatch"
    assert status["projects"]["project-a"]["action"] == "blocked"
    assert status["projects"]["project-a"]["code"] == "protocol_mismatch"


@pytest.mark.anyio
async def test_probe_failures_are_isolated_and_never_start_restarts():
    async def slow():
        await asyncio.sleep(1)
        return {"state": "lagging", "revisionDrift": dict(DRIFT)}

    dispatch = FakeDispatch(
        projects=("broken", "invalid", "slow", "current"),
        probes={
            "broken": RuntimeError("private probe text"),
            "invalid": {"state": "unexpected"},
            "slow": slow,
            "current": {"state": "current"},
        },
    )
    main_control = FakeMainControl()
    maintenance = make_maintenance(
        dispatch, main_control, probe_timeout_seconds=0.01,
    )
    status = await maintenance.run_once()
    assert main_control.calls == []
    assert status["state"] == "ready"
    assert status["observedProjects"] == 4
    assert status["laggingProjects"] == 0
    assert status["blockedProjects"] == 0
    assert status["projects"] == {}


@pytest.mark.anyio
async def test_probe_result_with_invalid_drift_does_not_restart():
    dispatch = FakeDispatch(probes={
        "project-a": {"state": "lagging", "revisionDrift": {"checkout": "bad value with spaces", "info": "x", "launcher": "y"}},
    })
    main_control = FakeMainControl()
    maintenance = make_maintenance(dispatch, main_control)
    status = await maintenance.run_once()
    assert main_control.calls == []
    assert status["observedProjects"] == 1
    assert status["laggingProjects"] == 0


@pytest.mark.anyio
async def test_incomplete_controller_stays_unavailable_without_invocation():
    class IncompleteMainControl:
        async def invoke(self, action, request):
            raise AssertionError("not ready")

    maintenance = make_maintenance(FakeDispatch(), IncompleteMainControl())
    maintenance._dispatch = object()
    status = await maintenance.run_once()
    assert status == {
        "state": "unavailable",
        "observedProjects": 0,
        "laggingProjects": 0,
        "pendingRestarts": 0,
        "blockedProjects": 0,
        "projects": {},
    }


@pytest.mark.anyio
async def test_run_loop_survives_a_failed_pass_and_stops_cleanly_on_cancel():
    calls = 0
    maintenance = make_maintenance(FakeDispatch(), FakeMainControl(), initial_delay_seconds=0.0, interval_seconds=0.01)

    async def fake_run_once():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("private pass failure")
        return {}

    maintenance.run_once = fake_run_once
    task = asyncio.create_task(maintenance.run())
    for _ in range(100):
        if calls >= 2:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls >= 2


def test_host_serves_runtime_maintenance_status_and_cancels_it_on_shutdown():
    started = threading.Event()
    cancelled = threading.Event()

    class HostNative:
        assistant = {"agentId": "local-assistant", "directSessionId": "native-session"}

        def bootstrap(self):
            return {"assistant": self.assistant}

        def shutdown(self):
            return {"closed": True}

    class FakeRuntimeMaintenance:
        status = {
            "state": "ready",
            "observedProjects": 1,
            "laggingProjects": 0,
            "pendingRestarts": 0,
            "blockedProjects": 0,
            "projects": {},
        }

        async def run(self):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    token = "private-test-token"
    headers = {"Authorization": f"Bearer {token}"}
    app = create_app(
        native=HostNative(), token=token, runtime_maintenance=FakeRuntimeMaintenance(),
    )
    with TestClient(app, base_url="http://127.0.0.1", headers=headers) as client:
        response = client.get("/api/assistant")
        assert response.status_code == 200
        assert response.json()["runtimeMaintenance"] == FakeRuntimeMaintenance.status
        assert started.wait(2)
    assert cancelled.wait(2)


def test_host_injects_host_maintenance_for_native_facade_and_cancels_it_last(
    tmp_path, monkeypatch, reset_singletons,
):
    from core.assistant_runtime import host, legacy_reminder_receipts, patrol, reminders
    from core.assistant_runtime import runtime_maintenance as maintenance_module
    from core.assistant_runtime.dispatch import DispatchService

    created = []

    class FakePatrol:
        team_observation = {}
        platform_observation = {}
        delivery_escalations = {}

        def __init__(self, *args, **kwargs):
            pass

        def reconcile(self):
            return {}

        async def refresh_stale_terminals(self, rows):
            return {}

        async def refresh_team_runs(self):
            return []

        async def refresh_platform_runs(self):
            return []

        async def inspect(self, rows):
            return {"deliveryStates": {}, "deliveryEscalations": {}}

        def close(self):
            pass

    class Store:
        def __init__(self, *args, **kwargs):
            pass

        def close(self):
            pass

    class Owner(host.NativeFacade):
        def bootstrap(self):
            self.assistant = {"agentId": "local-assistant", "directSessionId": "native-session"}
            return {"assistant": self.assistant}

        def identity(self):
            return {"assistant": dict(self.assistant)}

        def shutdown(self):
            return {"closed": True}

    class FakeRuntimeMaintenance:
        def __init__(self, dispatch, main_control, *, agent_id=""):
            self.dispatch = dispatch
            self.main_control = main_control
            self.agent_id = agent_id
            self.status = {
                "state": "ready",
                "observedProjects": 0,
                "laggingProjects": 0,
                "pendingRestarts": 0,
                "blockedProjects": 0,
                "projects": {},
            }
            self.started = threading.Event()
            self.cancelled = threading.Event()
            created.append(self)

        async def run(self):
            self.started.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.cancelled.set()

    class FakeMainControl:
        def __init__(self):
            self.closed = False

        async def invoke(self, action, request):
            raise AssertionError("maintenance fake must not invoke")

        def close(self):
            self.closed = True

    config_path = tmp_path / "operator" / "config.toml"
    config_path.parent.mkdir()
    config_path.write_text("", encoding="utf-8")
    monkeypatch.setenv("VIBELUTION_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("VIBELUTION_CONFIG_HOME", str(config_path.parent))
    from config import settings

    monkeypatch.setattr(settings, "_settings", None)
    monkeypatch.setattr(settings, "_config_path", str(config_path))
    monkeypatch.setattr(patrol, "LauncherPatrol", FakePatrol)
    monkeypatch.setattr(reminders, "LauncherReminders", Store)
    monkeypatch.setattr(legacy_reminder_receipts, "LegacyReminderReceipts", Store)
    monkeypatch.setattr(maintenance_module, "RuntimeMaintenance", FakeRuntimeMaintenance)

    dispatch = DispatchService(tmp_path / "profile", {})
    main_control = FakeMainControl()
    token = "private-test-token"
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(
        create_app(native=Owner(tmp_path), token=token, dispatch=dispatch, main_control=main_control),
        base_url="http://127.0.0.1", headers=headers,
    ) as client:
        assert len(created) == 1
        maintenance = created[0]
        assert maintenance.dispatch is dispatch
        assert maintenance.main_control is main_control
        assert maintenance.agent_id == "local-assistant"
        assert maintenance.started.wait(2)
        assert client.get("/api/assistant").json()["runtimeMaintenance"] == maintenance.status
    assert maintenance.cancelled.wait(2)
    assert main_control.closed is True
