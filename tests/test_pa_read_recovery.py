"""Focused recovery tests for safe assistant directory reads."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

from core.assistant_runtime import dispatch as dispatch_mod
from core.assistant_runtime.actions import bind_actions, execute_action, unbind_actions
from core.assistant_runtime.dispatch import DispatchError, DispatchService
from core.external_agent.backend_client import BackendClientError


def _use_short_recovery_budget(
    monkeypatch: pytest.MonkeyPatch,
    *,
    max_wait: float = 0.35,
    backoff: tuple[float, ...] = (0.02, 0.03),
) -> None:
    monkeypatch.setattr(dispatch_mod, "_RECOVERY_WAIT_MAX_SECONDS", max_wait)
    monkeypatch.setattr(dispatch_mod, "_RECOVERY_FAST_FAIL_MAX_SECONDS", 0.2)
    monkeypatch.setattr(dispatch_mod, "_RECOVERY_BACKOFF_SECONDS", backoff)
    monkeypatch.setattr(dispatch_mod, "_RECOVERY_CANCEL_POLL_SECONDS", 0.005)


def _make_service(tmp_path: Path, factory: Any) -> DispatchService:
    project_root = tmp_path / "project"
    project_root.mkdir(parents=True, exist_ok=True)
    return DispatchService(
        tmp_path / "profile",
        {"project-a": project_root},
        client_factory=factory,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("read_kind", "code", "reason"),
    [
        ("agent_list", "RUNTIME_IDENTITY_MISMATCH", "runtime_revision_mismatch"),
        ("agent_list", "BACKEND_UNAVAILABLE", "runtime_descriptor_missing"),
        ("team_get", "RUNTIME_IDENTITY_MISMATCH", "runtime_revision_mismatch"),
        ("team_get", "BACKEND_UNAVAILABLE", "runtime_descriptor_missing"),
    ],
)
async def test_safe_directory_reads_revalidate_transient_version_switch_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    read_kind: str,
    code: str,
    reason: str,
) -> None:
    _use_short_recovery_budget(monkeypatch)
    state: dict[str, Any] = {"diag": 0, "action": 0, "drift_flags": []}

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self, **kwargs: Any) -> dict[str, Any]:
                state["diag"] += 1
                state["drift_flags"].append(bool(kwargs.get("allow_revision_drift")))
                if state["diag"] <= 2:
                    raise BackendClientError("switching versions", code=code, reason=reason)
                return {"status": "healthy"}

            async def management_agent_list(self, **_params: Any) -> dict[str, Any]:
                state["action"] += 1
                return {"agents": [{"agentId": "coder"}], "offset": 0, "total": 1}

            async def management_team(self, **params: Any) -> dict[str, Any]:
                state["action"] += 1
                return {"teamId": params["team_id"]}

        return Client()

    service = _make_service(tmp_path, factory)
    assert service.in_restart_recovery_window("project-a") is False

    if read_kind == "agent_list":
        result = await service.management.agent_list("project-a")
        assert result["agents"] == [{"agentId": "coder"}]
    else:
        result = await service.management.team("project-a", team_id="team-1")
        assert result["teamId"] == "team-1"

    assert result["projectId"] == "project-a"
    # Initial identity failure, one failed probe, one healthy probe, then the
    # single retried request's fresh strict diagnostics before the read action.
    assert state["diag"] == 4
    assert state["action"] == 1
    assert state["drift_flags"] == [False, False, False, False]
    assert service.in_restart_recovery_window("project-a") is False


@pytest.mark.asyncio
async def test_production_schedule_recovers_after_one_failed_revalidation(
    tmp_path: Path,
) -> None:
    # Deliberately leave production recovery constants untouched: the default
    # 1s + 2s probe schedule must get a second strict revalidation chance.
    state = {"diag": 0, "action": 0}

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                state["diag"] += 1
                if state["diag"] <= 2:
                    raise BackendClientError(
                        "switching versions",
                        code="RUNTIME_IDENTITY_MISMATCH",
                        reason="runtime_revision_mismatch",
                    )
                return {"status": "healthy"}

            async def management_agent_list(self, **_params: Any) -> dict[str, Any]:
                state["action"] += 1
                return {"agents": [{"agentId": "coder"}], "offset": 0, "total": 1}

        return Client()

    service = _make_service(tmp_path, factory)
    result = await service.management.agent_list("project-a")

    assert result["agents"] == [{"agentId": "coder"}]
    assert result["projectId"] == "project-a"
    assert state == {"diag": 4, "action": 1}
    assert service.in_restart_recovery_window("project-a") is False


@pytest.mark.asyncio
async def test_zero_budget_read_skips_active_flight_join_at_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_short_recovery_budget(monkeypatch, max_wait=0.8, backoff=(0.02, 0.03))
    probe_started = asyncio.Event()
    release_probe = asyncio.Event()
    state: dict[str, Any] = {
        "clients": 0,
        "runtime_diags": 0,
        "runtime_actions": 0,
        "agent_actions": 0,
        "saw_flight": False,
    }
    service_holder: dict[str, DispatchService] = {}

    def factory(_root: Path, **_kwargs: Any):
        state["clients"] += 1
        client_id = state["clients"]

        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                if client_id == 1:
                    raise BackendClientError(
                        "revision drift",
                        code="RUNTIME_IDENTITY_MISMATCH",
                        reason="runtime_revision_mismatch",
                    )
                if client_id == 2:
                    probe_started.set()
                    await release_probe.wait()
                    return {"status": "healthy"}
                if client_id == 3:
                    state["runtime_diags"] += 1
                    state["saw_flight"] = (
                        "project-a" in service_holder["service"]._recovery_flights
                    )
                return {"status": "healthy"}

            async def management_agent_list(self, **_params: Any) -> dict[str, Any]:
                state["agent_actions"] += 1
                return {"agents": [{"agentId": "coder"}], "offset": 0, "total": 1}

            async def management_runtime(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
                state["runtime_actions"] += 1
                return {"status": "ok"}

        return Client()

    service = _make_service(tmp_path, factory)
    service_holder["service"] = service
    agent_task = asyncio.create_task(
        service._call(
            "project-a",
            lambda client: client.management_agent_list(),
            operation="management.agent_list",
        )
    )
    try:
        await asyncio.wait_for(probe_started.wait(), timeout=1.0)
        assert "project-a" in service._recovery_flights
        runtime_result = await asyncio.wait_for(
            service._call(
                "project-a",
                lambda client: client.management_runtime("list"),
                retry_on_backend_recovery=True,
                operation="management.runtime",
            ),
            timeout=1.0,
        )
    finally:
        release_probe.set()
        agent_result = await asyncio.wait_for(agent_task, timeout=1.0)

    assert runtime_result == {"status": "ok"}
    assert agent_result["agents"] == [{"agentId": "coder"}]
    assert state == {
        "clients": 4,
        "runtime_diags": 1,
        "runtime_actions": 1,
        "agent_actions": 1,
        "saw_flight": True,
    }


@pytest.mark.asyncio
async def test_zero_budget_read_skips_flight_join_under_project_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_short_recovery_budget(monkeypatch, max_wait=0.8, backoff=(0.03, 0.03))
    agent_diag_entered = asyncio.Event()
    release_agent_diag = asyncio.Event()
    state: dict[str, Any] = {
        "clients": 0,
        "runtime_diags": 0,
        "runtime_actions": 0,
        "agent_actions": 0,
        "saw_flight": False,
    }
    service_holder: dict[str, DispatchService] = {}

    def factory(_root: Path, **_kwargs: Any):
        state["clients"] += 1
        client_id = state["clients"]

        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                if client_id == 1:
                    agent_diag_entered.set()
                    await release_agent_diag.wait()
                    raise BackendClientError(
                        "revision drift",
                        code="RUNTIME_IDENTITY_MISMATCH",
                        reason="runtime_revision_mismatch",
                    )
                if client_id == 2:
                    state["runtime_diags"] += 1
                    state["saw_flight"] = (
                        "project-a" in service_holder["service"]._recovery_flights
                    )
                return {"status": "healthy"}

            async def management_agent_list(self, **_params: Any) -> dict[str, Any]:
                state["agent_actions"] += 1
                return {"agents": [{"agentId": "coder"}], "offset": 0, "total": 1}

            async def management_runtime(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
                state["runtime_actions"] += 1
                return {"status": "ok"}

        return Client()

    service = _make_service(tmp_path, factory)
    service_holder["service"] = service
    agent_task = asyncio.create_task(
        service._call(
            "project-a",
            lambda client: client.management_agent_list(),
            operation="management.agent_list",
        )
    )
    runtime_task: asyncio.Task[dict[str, Any]] | None = None
    try:
        await asyncio.wait_for(agent_diag_entered.wait(), timeout=1.0)
        assert "project-a" not in service._recovery_flights
        runtime_task = asyncio.create_task(
            service._call(
                "project-a",
                lambda client: client.management_runtime("list"),
                retry_on_backend_recovery=True,
                operation="management.runtime",
            )
        )
        await asyncio.sleep(0)
        assert state["clients"] == 1
        assert runtime_task.done() is False
        release_agent_diag.set()
        runtime_result = await asyncio.wait_for(runtime_task, timeout=1.0)
        agent_result = await asyncio.wait_for(agent_task, timeout=1.0)
    finally:
        release_agent_diag.set()
        for task in (agent_task, runtime_task):
            if task is not None:
                if not task.done():
                    task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task

    assert runtime_result == {"status": "ok"}
    assert agent_result["agents"] == [{"agentId": "coder"}]
    assert state == {
        "clients": 4,
        "runtime_diags": 1,
        "runtime_actions": 1,
        "agent_actions": 1,
        "saw_flight": True,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "parameters"),
    [
        ("agent_list", {"project_id": "project-a"}),
        ("team_get", {"project_id": "project-a", "team_id": "team-1"}),
    ],
)
async def test_persistent_directory_mismatch_refuses_without_auto_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    parameters: dict[str, str],
) -> None:
    _use_short_recovery_budget(monkeypatch)
    state = {"diag": 0, "action": 0}

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                state["diag"] += 1
                raise BackendClientError(
                    "revision drift",
                    code="RUNTIME_IDENTITY_MISMATCH",
                    reason="runtime_revision_mismatch",
                )

            async def management_agent_list(self, **_params: Any) -> dict[str, Any]:
                state["action"] += 1
                return {}

            async def management_team(self, **_params: Any) -> dict[str, Any]:
                state["action"] += 1
                return {}

        return Client()

    service = _make_service(tmp_path, factory)

    class Broker:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, Any]]] = []

        async def invoke(self, action_name: str, request: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
            self.calls.append((action_name, dict(request)))
            return {}

    broker = Broker()
    bind_actions(service, asyncio.get_running_loop(), main_control=broker)
    try:
        result = await asyncio.to_thread(
            execute_action, action, parameters, runtime={"turnId": "turn-pa"}
        )
    finally:
        unbind_actions(service)

    assert result["ok"] is False
    assert result["code"] == "RUNTIME_IDENTITY_MISMATCH"
    assert result["recovery"]["operation"] == "restart"
    assert state["diag"] >= 2
    assert state["action"] == 0
    assert broker.calls == []
    assert service.in_restart_recovery_window("project-a") is False


@pytest.mark.asyncio
async def test_write_identity_failure_is_not_replayed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_short_recovery_budget(monkeypatch)
    state = {"diag": 0, "action": 0}

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                state["diag"] += 1
                return {"status": "healthy"}

            async def start_task(self, **_kwargs: Any) -> dict[str, Any]:
                state["action"] += 1
                raise BackendClientError(
                    "revision drift",
                    code="RUNTIME_IDENTITY_MISMATCH",
                    reason="runtime_revision_mismatch",
                )

        return Client()

    service = _make_service(tmp_path, factory)
    with pytest.raises(DispatchError) as caught:
        await service._call(
            "project-a",
            lambda client: client.start_task(task="write"),
            retry_on_backend_recovery=True,
            operation="dispatch.start_task",
        )

    assert caught.value.code == "RUNTIME_IDENTITY_MISMATCH"
    assert state == {"diag": 1, "action": 1}


@pytest.mark.asyncio
async def test_non_directory_reads_keep_outside_window_mismatch_fail_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_short_recovery_budget(monkeypatch)
    state = {"diag": 0, "action": 0}

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                state["diag"] += 1
                raise BackendClientError(
                    "revision drift",
                    code="RUNTIME_IDENTITY_MISMATCH",
                    reason="runtime_revision_mismatch",
                )

            async def management_runtime(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
                state["action"] += 1
                return {}

        return Client()

    service = _make_service(tmp_path, factory)
    with pytest.raises(DispatchError) as caught:
        await service._call(
            "project-a",
            lambda client: client.management_runtime("list"),
            retry_on_backend_recovery=True,
            operation="management.runtime",
        )

    assert caught.value.code == "RUNTIME_IDENTITY_MISMATCH"
    assert state == {"diag": 1, "action": 0}
    assert service.in_restart_recovery_window("project-a") is False
