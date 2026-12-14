"""Tests for bounded read-only backend recovery retry and restart window awareness."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any

import anyio
import pytest

from core.assistant_runtime import actions as actions_mod
from core.assistant_runtime import dispatch as dispatch_mod
from core.assistant_runtime.actions import bind_actions, execute_action, unbind_actions
from core.assistant_runtime.contact_observer import AssistantTaskContacts
from core.assistant_runtime.dispatch import (
    READ_ONLY_RECOVERY_RETRY_OPERATIONS,
    DispatchError,
    DispatchService,
    can_retry_on_backend_recovery,
    recovery_cancel_scope,
)
from core.external_agent.backend_client import BackendClientError


def _fast_recovery_timings(
    monkeypatch: pytest.MonkeyPatch,
    *,
    max_wait: float = 0.6,
    fast_fail: float = 0.25,
    backoff: tuple[float, ...] = (0.02, 0.04, 0.06),
    cancel_poll: float = 0.01,
) -> None:
    monkeypatch.setattr(dispatch_mod, "_RECOVERY_WAIT_MAX_SECONDS", max_wait)
    monkeypatch.setattr(dispatch_mod, "_RECOVERY_FAST_FAIL_MAX_SECONDS", fast_fail)
    monkeypatch.setattr(dispatch_mod, "_RECOVERY_BACKOFF_SECONDS", backoff)
    monkeypatch.setattr(dispatch_mod, "_RECOVERY_CANCEL_POLL_SECONDS", cancel_poll)


def _make_service(tmp_path: Path, factory: Any, *, project_id: str = "project-a") -> DispatchService:
    project_root = tmp_path / "project"
    project_root.mkdir(parents=True, exist_ok=True)
    return DispatchService(
        tmp_path / "profile",
        {project_id: project_root},
        client_factory=factory,
    )


def test_centralized_allowlist_defaults_and_forbidden_writes() -> None:
    assert dispatch_mod._RESTART_RECOVERY_WINDOW_SECONDS == 60.0
    assert dispatch_mod._RECOVERY_WAIT_MAX_SECONDS == 10.0
    assert dispatch_mod._RECOVERY_BACKOFF_SECONDS == (1.0, 2.0, 3.0)
    assert dispatch_mod._RECOVERY_FAST_FAIL_MAX_SECONDS <= 3.0

    # Allowed pure-read operations
    for op in (
        "management.bound_read",
        "management.runtime",
        "management.platform_overview",
        "management.team_recovery",
        "management.knowledge_catalog",
        "management.reconciliation",
        "management.research",
        "management.asset",
        "management.session_content_summary",
        "management.agent_list",
        "management.agent",
        "management.agent_purge_preview",
        "management.flow",
        "management.source",
        "management.team_list",
        "management.team",
        "management.team_knowledge",
        "management.room_list",
        "management.room",
        "management.session_list",
        "management.session",
        "management.session_parameters",
        "management.session_config",
        "management.session_config_compare",
        "management.active_tasks",
        "management.avatar_options",
        "management.receipt",
        "management.team_result",
        "management.flow_result",
        "management.documentation",
        "management.authorization_status_read_only",
        "management.legacy_observers",
        "management.legacy_receipts",
        "dispatch.discover",
        "dispatch.execution_profile",
        "dispatch.available_projects",
        "dispatch.reconcile_read_only",
        "dispatch.preview_approval",
    ):
        assert op in READ_ONLY_RECOVERY_RETRY_OPERATIONS
        assert can_retry_on_backend_recovery(op) is True

    # Write and side-effecting operations must NEVER be in the allowlist
    for forbidden in (
        None,
        "",
        "management.invoke",
        "management.invoke_receipt_check",
        "management.recover",
        "dispatch.start_task",
        "dispatch.cancel",
        "dispatch.resolve_approval",
        "dispatch.decline_approval",
        "dispatch.decide_approval",
        "dispatch.reconcile_unconfirmed",
        "dispatch.refresh_batch",
        "contact_reply",
        "project_lifecycle",
    ):
        assert forbidden not in READ_ONLY_RECOVERY_RETRY_OPERATIONS
        assert can_retry_on_backend_recovery(forbidden) is False


@pytest.mark.anyio
async def test_read_only_recovers_after_transient_backend_unavailable_and_retries_at_most_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_recovery_timings(monkeypatch)
    state = {"diag_calls": 0, "list_calls": 0, "fail_diag_until": 1}

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                state["diag_calls"] += 1
                if state["diag_calls"] <= state["fail_diag_until"]:
                    raise BackendClientError("restarting", code="BACKEND_UNAVAILABLE")
                return {"status": "healthy"}

            async def management_agent_list(self, **_params: Any) -> dict[str, Any]:
                state["list_calls"] += 1
                return {"agents": [{"agentId": "coder"}], "total": 1, "offset": 0, "nextOffset": None}

            async def management_platform_overview(self, **_params: Any) -> dict[str, Any]:
                return {"status": "ok", "sections": {}}

            async def list_agents(self, **_params: Any) -> dict[str, Any]:
                return {"agents": [{"agentId": "coder"}], "count": 1}

        return Client()

    service = _make_service(tmp_path, factory)

    # 1. Transient failure in diagnostics -> probe succeeds -> 1 retry succeeds.
    result = await service.management.agent_list("project-a")
    assert result["projectId"] == "project-a"
    assert result["agents"] == [{"agentId": "coder"}]
    assert state["list_calls"] == 1
    # Initial failed diagnostics + 1 probe diagnostics + 1 retry diagnostics.
    assert state["diag_calls"] == 3

    # 2. Failure during side-effect-free read phase (after diagnostics succeeds)
    #    retries at most once and does NOT loop if the retry attempt also fails.
    read_attempts = 0

    def always_fail_read_factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                return {"status": "healthy"}

            async def management_platform_overview(self, **_params: Any) -> dict[str, Any]:
                nonlocal read_attempts
                read_attempts += 1
                raise BackendClientError("read dropped", code="BACKEND_UNAVAILABLE")

        return Client()

    service2 = _make_service(tmp_path / "s2", always_fail_read_factory)
    with pytest.raises(DispatchError) as exc:
        await service2.management.platform_overview("project-a")
    assert exc.value.code == "BACKEND_UNAVAILABLE"
    assert read_attempts == 2  # initial attempt + exactly 1 retry


@pytest.mark.anyio
async def test_read_only_reconcile_and_available_projects_recover_in_restart_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_recovery_timings(monkeypatch)
    phase = {"down": False, "diag_calls": 0, "get_calls": 0}

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                phase["diag_calls"] += 1
                if phase["down"]:
                    # Recover on the very next probe after initial failure.
                    phase["down"] = False
                    raise BackendClientError(
                        "old rev",
                        code="RUNTIME_IDENTITY_MISMATCH",
                        reason="runtime_revision_mismatch",
                    )
                return {"status": "healthy"}

            async def start_task(self, **_kwargs: Any) -> dict[str, Any]:
                return {"taskId": "eat-1", "status": "running", "pollAfterMs": 500}

            async def task_capability_present(self, *, client_request_id: str) -> bool:
                return True

            async def heartbeat_task(self, *, task_id: str) -> dict[str, Any]:
                return {"taskId": task_id, "status": "running"}

            async def get_task(self, *, task_id: str) -> dict[str, Any]:
                phase["get_calls"] += 1
                return {"taskId": task_id, "status": "succeeded", "resultSummary": "done"}

        return Client()

    service = _make_service(tmp_path, factory)
    await service.dispatch("project-a", agent_id="coder", task="work", dispatch_id="disp-1")

    service.record_restart_window("project-a")
    phase["down"] = True
    reconciled = await service.reconcile("disp-1")
    assert reconciled["receipt"]["status"] == "succeeded"
    assert phase["get_calls"] == 1

    # available_projects also recovers inside the restart window.
    phase["down"] = True
    projects_page = await service.available_projects()
    assert projects_page["projects"] == [{"projectId": "project-a"}]
    assert projects_page["skippedProjects"] == []


@pytest.mark.anyio
async def test_write_operations_and_pending_recovery_never_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_recovery_timings(monkeypatch)
    counters: dict[str, int] = {
        "diag": 0,
        "start_task": 0,
        "management_action": 0,
        "management_recover": 0,
        "management_auth_status": 0,
        "contact_reply": 0,
    }
    pending_recovery_flag = {"active": False}
    fail_every_diag = {"active": False}

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            def __init__(self) -> None:
                self._state: dict[str, Any] = {
                    "management": (
                        {
                            "pendingRecovery": {
                                "request_id": "rec-1",
                                "scopes": ["agents:read"],
                                "challenge": "c" * 64,
                            }
                        }
                        if pending_recovery_flag["active"]
                        else {}
                    )
                }

            async def diagnostics(self) -> dict[str, Any]:
                counters["diag"] += 1
                if fail_every_diag["active"]:
                    raise BackendClientError("backend restarting", code="BACKEND_UNAVAILABLE")
                return {"status": "healthy"}

            async def start_task(self, **_kwargs: Any) -> dict[str, Any]:
                counters["start_task"] += 1
                if counters["start_task"] == 1:
                    return {"taskId": "eat-contact", "status": "running"}
                raise BackendClientError("unavailable", code="BACKEND_UNAVAILABLE")

            async def task_capability_present(self, *, client_request_id: str) -> bool:
                return True

            async def management_action(self, **_kwargs: Any) -> dict[str, Any]:
                counters["management_action"] += 1
                raise BackendClientError("unavailable", code="BACKEND_UNAVAILABLE")

            async def management_recover(self, **_kwargs: Any) -> dict[str, Any]:
                counters["management_recover"] += 1
                raise BackendClientError("unavailable", code="BACKEND_UNAVAILABLE")

            async def management_authorization_status(self, **_kwargs: Any) -> dict[str, Any]:
                counters["management_auth_status"] += 1
                raise BackendClientError("unavailable", code="BACKEND_UNAVAILABLE")

            async def task_contacts(self, task_id: str, **kwargs: Any) -> dict[str, Any]:
                if kwargs.get("operation") == "reply":
                    counters["contact_reply"] += 1
                    raise BackendClientError("unavailable", code="BACKEND_UNAVAILABLE")
                return {"taskId": task_id, "contacts": []}

        return Client()

    service = _make_service(tmp_path, factory)
    # Seed one dispatched task so contact_reply can reference it.
    await service.dispatch("project-a", agent_id="coder", task="seed", dispatch_id="disp-seed")

    # Even inside an active restart window, writes MUST NEVER auto-retry.
    service.record_restart_window("project-a")

    # 1. management.invoke (all mutations / create / delete / team_run)
    diag_before = counters["diag"]
    with pytest.raises(DispatchError) as inv_err:
        await service.management.invoke(
            "project-a",
            action="team_run",
            request_id="req-write-1",
            parameters={"goal": "run once"},
        )
    assert inv_err.value.code == "BACKEND_UNAVAILABLE"
    assert counters["management_action"] == 1
    assert counters["diag"] == diag_before + 1

    # 2. start_task (dispatch / dispatch_write)
    diag_before = counters["diag"]
    with pytest.raises(DispatchError) as start_err:
        await service.dispatch(
            "project-a", agent_id="coder", task="write task", dispatch_id="disp-write-1"
        )
    assert start_err.value.code == "BACKEND_UNAVAILABLE"
    assert counters["start_task"] == 2  # 1 seed + 1 failed attempt (no retry)
    assert counters["diag"] == diag_before + 1

    # 3. contact_reply
    contacts = AssistantTaskContacts(service, "assistant", "direct-session")
    diag_before = counters["diag"]
    with pytest.raises(DispatchError) as reply_err:
        await contacts.reply("disp-seed", "req-c1", "hello")
    assert reply_err.value.code == "BACKEND_UNAVAILABLE"
    assert counters["contact_reply"] == 1
    assert counters["diag"] == diag_before + 1

    # 4. direct management.recover
    service.management._recovery_plans[("project-a", "turn-1")] = (["agents:read"], "c" * 64)
    diag_before = counters["diag"]
    with pytest.raises(DispatchError) as rec_err:
        await service.management.recover(
            "project-a", turn_id="turn-1", request_id="rec-1", scopes=["agents:read"]
        )
    assert rec_err.value.code == "BACKEND_UNAVAILABLE"
    assert counters["management_recover"] == 1
    assert counters["diag"] == diag_before + 1

    # 5. authorization_status WITH pendingRecovery (both in diagnostics and read phase)
    pending_recovery_flag["active"] = True
    diag_before = counters["diag"]
    with pytest.raises(DispatchError) as auth_err:
        await service.management.authorization_status("project-a")
    assert auth_err.value.code == "BACKEND_UNAVAILABLE"
    assert counters["management_auth_status"] == 1
    assert counters["diag"] == diag_before + 1

    # Also verify diagnostics failure with pendingRecovery never probes/retries.
    fail_every_diag["active"] = True
    diag_before = counters["diag"]
    with pytest.raises(DispatchError) as auth_diag_err:
        await service.management.authorization_status("project-a")
    assert auth_diag_err.value.code == "BACKEND_UNAVAILABLE"
    assert counters["diag"] == diag_before + 1  # zero recovery probes

    # 6. authorization_status WITHOUT pendingRecovery DOES retry once.
    pending_recovery_flag["active"] = False
    fail_every_diag["active"] = False
    counters["management_auth_status"] = 0
    with pytest.raises(DispatchError) as auth_ro_err:
        await service.management.authorization_status("project-a")
    assert auth_ro_err.value.code == "BACKEND_UNAVAILABLE"
    assert counters["management_auth_status"] == 2  # initial + 1 retry

    # 7. Default _call(..., retry_on_backend_recovery=False) never retries.
    raw_calls = 0

    async def raw_action(_client: Any) -> dict[str, Any]:
        nonlocal raw_calls
        raw_calls += 1
        raise BackendClientError("unavailable", code="BACKEND_UNAVAILABLE")

    with pytest.raises(DispatchError):
        await service._call("project-a", raw_action)
    assert raw_calls == 1


@pytest.mark.anyio
async def test_pending_recovery_persisted_on_disk_disables_authorization_status_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_recovery_timings(monkeypatch)
    diag_calls = 0

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                nonlocal diag_calls
                diag_calls += 1
                raise BackendClientError("unavailable", code="BACKEND_UNAVAILABLE")

        return Client()

    service = _make_service(tmp_path, factory)
    service.record_restart_window("project-a")
    project_root = service._project("project-a")
    state_path = service._credential_path("project-a", project_root)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps({"management": {"pendingRecovery": {"request_id": "rec-disk"}}}),
        encoding="utf-8",
    )

    with pytest.raises(DispatchError) as exc:
        await service.management.authorization_status("project-a")
    assert exc.value.code == "BACKEND_UNAVAILABLE"
    assert diag_calls == 1


@pytest.mark.anyio
async def test_five_concurrent_read_only_requests_share_one_singleflight_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_recovery_timings(
        monkeypatch, max_wait=2.0, fast_fail=1.5, backoff=(0.05, 0.05, 0.05)
    )
    lock_gate = anyio.Event()
    diag_down_calls = 0
    probe_calls_seen: list[int] = []
    list_calls = 0
    backend_down = True

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                nonlocal diag_down_calls, backend_down
                if backend_down:
                    diag_down_calls += 1
                    # First call fails and initiates singleflight; the first
                    # singleflight probe flips the backend back to healthy.
                    if diag_down_calls >= 2:
                        probe_calls_seen.append(diag_down_calls)
                        backend_down = False
                        return {"status": "healthy"}
                    raise BackendClientError("restarting", code="BACKEND_UNAVAILABLE")
                return {"status": "healthy"}

            async def management_agent_list(self, **_params: Any) -> dict[str, Any]:
                nonlocal list_calls
                list_calls += 1
                return {"agents": [{"agentId": "coder"}], "total": 1, "offset": 0, "nextOffset": None}

        return Client()

    service = _make_service(tmp_path, factory)
    service.record_restart_window("project-a")
    results: list[dict[str, Any]] = []

    async def worker() -> None:
        await lock_gate.wait()
        results.append(await service.management.agent_list("project-a"))

    with anyio.fail_after(1.5):
        async with anyio.create_task_group() as group:
            for _ in range(5):
                group.start_soon(worker)
            await anyio.sleep(0.01)
            lock_gate.set()

    assert len(results) == 5
    assert all(row["agents"] == [{"agentId": "coder"}] for row in results)
    assert list_calls == 5
    # Exactly 1 initial failure + 1 shared singleflight probe while down (no 5x amplification).
    assert diag_down_calls == 2
    assert len(probe_calls_seen) == 1
    assert service._recovery_flights == {}


@pytest.mark.anyio
async def test_recovery_wait_releases_project_lock_and_does_not_block_same_project_short_ops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_recovery_timings(
        monkeypatch, max_wait=2.0, fast_fail=1.5, backoff=(0.08, 0.08, 0.08)
    )
    entered_wait = anyio.Event()
    allow_recovery = anyio.Event()
    short_op_completed_during_wait = False
    project_lock_was_free_during_wait = False
    read_failed_once = False

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                nonlocal read_failed_once
                if not read_failed_once:
                    read_failed_once = True
                    raise BackendClientError("restarting", code="BACKEND_UNAVAILABLE")
                if not allow_recovery.is_set():
                    entered_wait.set()
                    raise BackendClientError("still restarting", code="BACKEND_UNAVAILABLE")
                return {"status": "healthy"}

            async def management_agent(self, *, agent_id: str) -> dict[str, Any]:
                return {"agentId": agent_id}

        return Client()

    service = _make_service(tmp_path, factory)
    service.record_restart_window("project-a")

    async def slow_read() -> dict[str, Any]:
        return await service.management.agent("project-a", agent_id="coder")

    async def short_same_project_op() -> None:
        nonlocal short_op_completed_during_wait, project_lock_was_free_during_wait
        await entered_wait.wait()
        project_lock = service._project_locks["project-a"]
        project_lock_was_free_during_wait = not project_lock.locked()
        # Acquiring the same project's lock must succeed immediately while
        # slow_read is waiting in lock-free singleflight recovery.
        with anyio.fail_after(0.2):
            async with project_lock:
                short_op_completed_during_wait = True
        allow_recovery.set()

    outcome: list[dict[str, Any]] = []

    async def run_read() -> None:
        outcome.append(await slow_read())

    with anyio.fail_after(1.5):
        async with anyio.create_task_group() as group:
            group.start_soon(run_read)
            group.start_soon(short_same_project_op)

    assert project_lock_was_free_during_wait is True
    assert short_op_completed_during_wait is True
    assert outcome == [{"agentId": "coder", "projectId": "project-a"}]
    assert service._recovery_flights == {}


@pytest.mark.asyncio
async def test_restart_window_perception_drift_inside_recovers_and_outside_fails_fast_preserving_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_recovery_timings(
        monkeypatch, max_wait=0.8, fast_fail=0.3, backoff=(0.02, 0.04, 0.06)
    )
    diag_calls = 0
    drift_mode = {"fail_count": 999}

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                nonlocal diag_calls
                diag_calls += 1
                if diag_calls <= drift_mode["fail_count"]:
                    raise BackendClientError(
                        "revision drift",
                        code="RUNTIME_IDENTITY_MISMATCH",
                        reason="runtime_revision_mismatch",
                    )
                return {"status": "healthy"}

            async def list_agents(self, **_kwargs: Any) -> dict[str, Any]:
                return {"agents": [{"agentId": "coder"}], "count": 1}

        return Client()

    class _RestartBroker:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, Any]]] = []
            self.next_state = "completed"

        async def invoke(self, action: str, request: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
            self.calls.append((action, dict(request)))
            return {
                "schemaVersion": 1,
                "projectId": request["projectId"],
                "operation": request["operation"],
                "requestId": request["requestId"],
                "state": self.next_state,
                "code": "accepted" if self.next_state == "completed" else "busy",
            }

    service = _make_service(tmp_path, factory, project_id="p:main")
    broker = _RestartBroker()
    bind_actions(service, asyncio.get_running_loop(), main_control=broker)
    try:
        # 0. A rejected restart must NOT open a recovery window.
        broker.next_state = "rejected"
        rejected = await asyncio.to_thread(
            execute_action,
            "project_lifecycle",
            {"project_id": "p:main", "operation": "restart", "request_id": "rst-rejected"},
            governed=True,
        )
        assert rejected["state"] == "rejected"
        assert service.in_restart_recovery_window("p:main") is False
        broker.calls.clear()
        broker.next_state = "completed"

        # 1. Outside restart window: true drift fails fast (no probe amplification),
        #    preserves structured recovery, arms escape hatch, and does not
        #    trigger project_lifecycle or touch _fallback_attempted_requests.
        started = time.monotonic()
        outside = await asyncio.to_thread(execute_action, "agents", {"project_id": "p:main"}, runtime={"turnId": "turn-1"})
        elapsed_outside = time.monotonic() - started
        assert outside["ok"] is False
        assert outside["code"] == "RUNTIME_IDENTITY_MISMATCH"
        assert outside["recovery"] == {
            "action": "project_lifecycle",
            "operation": "restart",
            "projectId": "p:main",
            "tool": "personal_assistant_manage_tool",
            "receiptAction": "project_lifecycle_receipt",
            "bypassesProjectBackend": True,
            "reason": "runtime_revision_mismatch",
        }
        assert outside["nextAction"]["tool"] == "personal_assistant_manage_tool"
        assert outside["nextAction"]["parameters"] == outside["receiptAction"]["parameters"]
        assert outside["nextAction"]["parameters"]["operation"] == "restart"
        assert outside["receiptAction"]["action"] == "project_lifecycle_receipt"
        assert elapsed_outside < 1.0
        assert diag_calls == 1
        assert broker.calls == []
        assert "p:main" in actions_mod._drift_armed_projects
        assert actions_mod._fallback_attempted_requests == set()

        # 2. Approved project_lifecycle(operation=restart) opens the ~60s recovery window
        #    and is never auto-retried itself.
        lifecycle = await asyncio.to_thread(
            execute_action,
            "project_lifecycle",
            {"project_id": "p:main", "operation": "restart", "request_id": "rst-1"},
            governed=True,
        )
        assert lifecycle["state"] == "completed"
        assert len(broker.calls) == 1
        assert service.in_restart_recovery_window("p:main") is True

        # 3. Inside restart window: transient drift waits and recovers once backend catches up.
        diag_calls = 0
        drift_mode["fail_count"] = 2  # initial call + 1st probe fail; 2nd probe succeeds
        recovered = await asyncio.to_thread(execute_action, "agents", {"project_id": "p:main"})
        assert recovered["projectId"] == "p:main"
        assert recovered["agents"] == [{"agentId": "coder"}]
        assert actions_mod._fallback_attempted_requests == set()

        # 4. Inside restart window timeout still surfaces RUNTIME_IDENTITY_MISMATCH + recovery
        #    and never consumes _fallback_attempted_requests.
        diag_calls = 0
        drift_mode["fail_count"] = 999
        monkeypatch.setattr(dispatch_mod, "_RECOVERY_WAIT_MAX_SECONDS", 0.12)
        timed_out = await asyncio.to_thread(execute_action, "agents", {"project_id": "p:main"})
        assert timed_out["ok"] is False
        assert timed_out["code"] == "RUNTIME_IDENTITY_MISMATCH"
        assert timed_out["recovery"]["operation"] == "restart"
        assert actions_mod._fallback_attempted_requests == set()
        assert len(broker.calls) == 1  # read-only retry never triggers restart
    finally:
        unbind_actions(service)


@pytest.mark.asyncio
async def test_cancel_checker_aborts_recovery_wait_promptly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_recovery_timings(
        monkeypatch, max_wait=5.0, fast_fail=2.5, backoff=(1.0, 2.0, 3.0), cancel_poll=0.01
    )

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                raise BackendClientError("down", code="BACKEND_UNAVAILABLE")

            async def management_agent_list(self, **_params: Any) -> dict[str, Any]:
                return {"agents": [], "total": 0, "offset": 0, "nextOffset": None}

        return Client()

    service = _make_service(tmp_path, factory)
    service.record_restart_window("project-a")
    cancelled = threading.Event()

    def checker() -> str:
        return "user_cancelled" if cancelled.is_set() else ""

    bind_actions(service, asyncio.get_running_loop())
    try:
        timer = threading.Timer(0.06, cancelled.set)
        timer.start()
        started = time.monotonic()
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    execute_action,
                    "agent_list",
                    {"project_id": "project-a"},
                    cancel_checker=checker,
                ),
                timeout=1.5,
            )
        finally:
            timer.cancel()
        elapsed = time.monotonic() - started
        assert result["ok"] is False
        assert result["code"] == "BACKEND_UNAVAILABLE"
        assert elapsed < 0.5
        assert service._recovery_flights == {}
    finally:
        unbind_actions(service)


@pytest.mark.anyio
async def test_recovery_wait_respects_hard_budget_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_recovery_timings(
        monkeypatch, max_wait=0.18, fast_fail=0.12, backoff=(0.05, 0.08, 0.10), cancel_poll=0.01
    )
    diag_calls = 0

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                nonlocal diag_calls
                diag_calls += 1
                raise BackendClientError(
                    "still drifted",
                    code="RUNTIME_IDENTITY_MISMATCH",
                    reason="runtime_revision_mismatch",
                )

            async def list_agents(self, **_kwargs: Any) -> dict[str, Any]:
                return {"agents": [], "count": 0}

        return Client()

    service = _make_service(tmp_path, factory)
    service.record_restart_window("project-a")

    started = time.monotonic()
    with anyio.fail_after(1.0):
        with pytest.raises(DispatchError) as exc:
            await service.discover("project-a")
    elapsed = time.monotonic() - started

    assert exc.value.code == "RUNTIME_IDENTITY_MISMATCH"
    assert exc.value.recovery is not None
    assert exc.value.recovery["operation"] == "restart"
    assert diag_calls >= 2
    assert elapsed < 0.45
    assert service._recovery_flights == {}


@pytest.mark.anyio
async def test_cancelled_leader_hands_off_singleflight_to_remaining_waiter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_recovery_timings(
        monkeypatch, max_wait=2.0, fast_fail=1.5, backoff=(0.08, 0.04, 0.04), cancel_poll=0.01
    )
    diag_calls = 0
    leader_cancel = False

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                nonlocal diag_calls
                diag_calls += 1
                if diag_calls == 1:
                    raise BackendClientError("restarting", code="BACKEND_UNAVAILABLE")
                return {"status": "healthy"}

            async def list_agents(self, **_kwargs: Any) -> dict[str, Any]:
                return {"agents": [{"agentId": "coder"}], "count": 1}

        return Client()

    service = _make_service(tmp_path, factory)
    service.record_restart_window("project-a")
    outcomes: dict[str, Any] = {}

    async def first_waiter() -> None:
        with recovery_cancel_scope(lambda: "cancel" if leader_cancel else ""):
            try:
                outcomes["first"] = await service.discover("project-a")
            except DispatchError as exc:
                outcomes["first"] = exc.code

    async def second_waiter() -> None:
        await anyio.sleep(0.01)
        outcomes["second"] = await service.discover("project-a")

    async def cancel_leader_once_both_joined() -> None:
        nonlocal leader_cancel
        with anyio.fail_after(1.0):
            while True:
                flight = service._recovery_flights.get("project-a")
                if flight is not None and flight.waiters >= 2:
                    leader_cancel = True
                    return
                await anyio.sleep(0.005)

    with anyio.fail_after(1.5):
        async with anyio.create_task_group() as group:
            group.start_soon(first_waiter)
            group.start_soon(second_waiter)
            group.start_soon(cancel_leader_once_both_joined)

    assert outcomes["first"] == "BACKEND_UNAVAILABLE"
    assert outcomes["second"]["agents"] == [{"agentId": "coder"}]
    assert service._recovery_flights == {}


@pytest.mark.anyio
async def test_hanging_probe_respects_cancel_checker_and_hard_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_recovery_timings(
        monkeypatch, max_wait=0.2, fast_fail=0.15, backoff=(0.01, 0.02, 0.04), cancel_poll=0.01
    )
    probe_started = anyio.Event()
    diag_calls = 0

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                nonlocal diag_calls
                diag_calls += 1
                if diag_calls == 1:
                    raise BackendClientError("restarting", code="BACKEND_UNAVAILABLE")
                probe_started.set()
                await anyio.sleep_forever()

            async def list_agents(self, **_kwargs: Any) -> dict[str, Any]:
                return {"agents": [], "count": 0}

        return Client()

    service = _make_service(tmp_path, factory)
    service.record_restart_window("project-a")

    # 1. Hanging probe aborts promptly when cancel_checker fires.
    cancelled = False

    async def trigger_cancel() -> None:
        nonlocal cancelled
        await probe_started.wait()
        cancelled = True

    started = time.monotonic()
    with anyio.fail_after(1.0):
        async with anyio.create_task_group() as group:
            group.start_soon(trigger_cancel)
            with recovery_cancel_scope(lambda: "stop" if cancelled else ""):
                with pytest.raises(DispatchError) as exc:
                    await service.discover("project-a")
                assert exc.value.code == "BACKEND_UNAVAILABLE"
    assert time.monotonic() - started < 0.5
    assert service._recovery_flights == {}

    # 2. Hanging probe without cancel_checker still terminates within hard budget.
    diag_calls = 0
    probe_started = anyio.Event()
    started = time.monotonic()
    with anyio.fail_after(1.0):
        with pytest.raises(DispatchError) as exc2:
            await service.discover("project-a")
    assert exc2.value.code == "BACKEND_UNAVAILABLE"
    assert time.monotonic() - started < 0.5
    assert service._recovery_flights == {}


@pytest.mark.anyio
async def test_multi_leader_handoff_chain_completes_within_budget_without_leaking_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_recovery_timings(
        monkeypatch, max_wait=2.0, fast_fail=1.5, backoff=(0.06, 0.04, 0.04), cancel_poll=0.01
    )
    diag_calls = 0
    cancel_first = False
    cancel_second = False

    def factory(_root: Path, **_kwargs: Any):
        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                nonlocal diag_calls
                diag_calls += 1
                if diag_calls == 1:
                    raise BackendClientError("restarting", code="BACKEND_UNAVAILABLE")
                return {"status": "healthy"}

            async def list_agents(self, **_kwargs: Any) -> dict[str, Any]:
                return {"agents": [{"agentId": "coder"}], "count": 1}

        return Client()

    service = _make_service(tmp_path, factory)
    service.record_restart_window("project-a")
    outcomes: dict[str, Any] = {}

    async def waiter(name: str, delay: float, checker: Any) -> None:
        if delay:
            await anyio.sleep(delay)
        with recovery_cancel_scope(checker):
            try:
                outcomes[name] = await service.discover("project-a")
            except DispatchError as exc:
                outcomes[name] = exc.code

    async def orchestrate_cancellations() -> None:
        nonlocal cancel_first, cancel_second
        with anyio.fail_after(1.0):
            while True:
                flight = service._recovery_flights.get("project-a")
                if flight is not None and flight.waiters >= 3:
                    break
                await anyio.sleep(0.005)
        cancel_first = True
        with anyio.fail_after(1.0):
            while True:
                flight = service._recovery_flights.get("project-a")
                if flight is not None and flight.waiters <= 2:
                    break
                await anyio.sleep(0.005)
        cancel_second = True

    with anyio.fail_after(1.5):
        async with anyio.create_task_group() as group:
            group.start_soon(waiter, "first", 0.0, lambda: "stop-1" if cancel_first else "")
            group.start_soon(waiter, "second", 0.01, lambda: "stop-2" if cancel_second else "")
            group.start_soon(waiter, "third", 0.01, None)
            group.start_soon(orchestrate_cancellations)

    assert outcomes["first"] == "BACKEND_UNAVAILABLE"
    assert outcomes["second"] == "BACKEND_UNAVAILABLE"
    assert outcomes["third"]["agents"] == [{"agentId": "coder"}]
    assert service._recovery_flights == {}


@pytest.mark.anyio
async def test_management_adapter_keeps_legacy_two_arg_call_compatible(tmp_path: Path) -> None:
    from core.assistant_runtime.management import ManagementAdapter

    seen: list[str] = []

    class _Client:
        async def management_team_list(self, **_params: Any) -> dict[str, Any]:
            return {"teams": [], "total": 0, "offset": 0, "nextOffset": None}

    async def call(project_id: str, operation: Any) -> dict[str, Any]:
        seen.append(project_id)
        return await operation(_Client())

    adapter = ManagementAdapter(tmp_path / "profile", {"p": tmp_path}, call)
    assert adapter._call_accepts_retry is False
    assert adapter._call_accepts_operation is False
    result = await adapter.team_list("p")
    assert result["projectId"] == "p"
    assert seen == ["p"]
