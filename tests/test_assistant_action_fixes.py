"""Regression tests for personal assistant action fixes (read-only retry allowlist, operator tier alignment, PA managed write contract)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from core.assistant_runtime import action_tiers, actions, local_actions
from core.assistant_runtime import dispatch as dispatch_mod
from core.assistant_runtime.actions import bind_actions, execute_action, unbind_actions
from core.assistant_runtime.dispatch import (
    READ_ONLY_RECOVERY_RETRY_OPERATIONS,
    DispatchService,
    can_retry_on_backend_recovery,
)
from core.external_agent.backend_client import BackendClientError
from tests.test_assistant_runtime_dispatch import ClientProbe, start

_NEW_READ_ONLY_OPERATIONS = (
    "management.flow",
    "management.source",
    "management.team_list",
    "management.team",
    "management.team_knowledge",
    "management.room_list",
    "management.room",
    "management.session",
    "management.session_parameters",
    "management.session_config",
    "management.session_config_compare",
    "dispatch.preview_approval",
)


def _fast_recovery_timings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dispatch_mod, "_RECOVERY_WAIT_MAX_SECONDS", 0.6)
    monkeypatch.setattr(dispatch_mod, "_RECOVERY_FAST_FAIL_MAX_SECONDS", 0.25)
    monkeypatch.setattr(dispatch_mod, "_RECOVERY_BACKOFF_SECONDS", (0.02, 0.04, 0.06))
    monkeypatch.setattr(dispatch_mod, "_RECOVERY_CANCEL_POLL_SECONDS", 0.01)


def _full_launcher_catalog() -> set[str]:
    return (
        set(actions._SCHEMAS)
        | set(actions._documentation_contracts())
        | set(actions._project_read_contracts())
        | set(local_actions.contracts())
        | set(actions._management_contracts())
        | set(actions._MAIN_SCHEMAS)
        | set(actions._APPEARANCE_SCHEMAS)
        | set(actions._BROWSER_SCHEMAS)
        | {
            "initial_migration_queue",
            "initial_migration_receipt",
            "knowledge_sync_queue",
            "knowledge_sync_receipt",
            "knowledge_sync_recover",
            "reminder_handoff_queue",
            "reminder_handoff_recover",
            "reminder_handoff_receipt",
        }
    )


def test_newly_allowlisted_read_only_operations_and_refresh_batch_exclusion() -> None:
    for op in _NEW_READ_ONLY_OPERATIONS:
        assert op in READ_ONLY_RECOVERY_RETRY_OPERATIONS
        assert can_retry_on_backend_recovery(op) is True

    # dispatch.refresh_batch performs heartbeat_task (POST) and record writes;
    # write/control operations must remain excluded.
    for forbidden in (
        "dispatch.refresh_batch",
        "dispatch.start_task",
        "dispatch.cancel",
        "dispatch.resolve_approval",
        "dispatch.decline_approval",
        "dispatch.decide_approval",
        "management.invoke",
        "management.invoke_receipt_check",
        "management.recover",
    ):
        assert forbidden not in READ_ONLY_RECOVERY_RETRY_OPERATIONS
        assert can_retry_on_backend_recovery(forbidden) is False


@pytest.mark.anyio
async def test_newly_allowlisted_management_reads_recover_on_transient_backend_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_recovery_timings(monkeypatch)
    project_root = tmp_path / "project"
    project_root.mkdir(parents=True, exist_ok=True)

    cases: list[tuple[str, Any, Any]] = [
        ("management_flow", lambda svc: svc.management.flow("project-a", "list", team_id="team-1"), {"flows": []}),
        (
            "management_source",
            lambda svc: svc.management.source("project-a", "read", path="a.py", line=1),
            {"path": "a.py", "line": 1, "charOffset": 0, "text": "x = 1", "truncated": False, "contentHash": "0" * 64},
        ),
        ("management_team_list", lambda svc: svc.management.team_list("project-a"), {"teams": []}),
        ("management_team", lambda svc: svc.management.team("project-a", team_id="team-1"), {"team": {"id": "team-1"}}),
        (
            "management_team_knowledge",
            lambda svc: svc.management.team_knowledge("project-a", team_id="team-1"),
            {"teamId": "team-1", "knowledgeBases": []},
        ),
        ("management_room_list", lambda svc: svc.management.room_list("project-a"), {"rooms": []}),
        ("management_room", lambda svc: svc.management.room("project-a", room_id="room-1"), {"room": {"id": "room-1"}}),
        ("management_session", lambda svc: svc.management.session("project-a", session_id="sess-1"), {"session": {"id": "sess-1"}}),
        (
            "management_session_parameters",
            lambda svc: svc.management.session_parameters("project-a", session_id="sess-1"),
            {"parameters": {"sessionId": "sess-1"}},
        ),
        (
            "management_session_config",
            lambda svc: svc.management.session_config("project-a", session_id="sess-1"),
            {"config": {"sessionId": "sess-1"}},
        ),
        (
            "management_session_config_compare",
            lambda svc: svc.management.session_config_compare("project-a", session_id="sess-1"),
            {"sessionId": "sess-1", "sameRevision": True},
        ),
    ]

    for index, (method_name, call_fn, payload) in enumerate(cases):
        state = {"diag_calls": 0, "read_calls": 0}

        def make_factory(bound_method: str, bound_payload: dict[str, Any], bound_state: dict[str, int]):
            def factory(_root: Path, **_kwargs: Any):
                class Client:
                    async def diagnostics(self) -> dict[str, Any]:
                        bound_state["diag_calls"] += 1
                        if bound_state["diag_calls"] == 1:
                            raise BackendClientError("restarting", code="BACKEND_UNAVAILABLE")
                        return {"status": "healthy"}

                async def _read(*_args: Any, **_kw: Any) -> dict[str, Any]:
                    bound_state["read_calls"] += 1
                    return dict(bound_payload)

                client = Client()
                setattr(client, bound_method, _read)
                return client

            return factory

        service = DispatchService(
            tmp_path / f"profile-{index}",
            {"project-a": project_root},
            client_factory=make_factory(method_name, payload, state),
        )
        result = await call_fn(service)
        assert result["projectId"] == "project-a"
        assert state["read_calls"] == 1
        assert state["diag_calls"] == 3  # initial failed diag + probe diag + retry diag


@pytest.mark.anyio
async def test_preview_bound_approval_retries_after_transient_backend_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_recovery_timings(monkeypatch)
    project_root = tmp_path / "project"
    project_root.mkdir(parents=True, exist_ok=True)
    probe = ClientProbe()
    state = {"fail_preview_once": True, "preview_calls": 0}
    preview_payload = {
        "taskId": "eat-1",
        "requestId": "approval-1",
        "agentId": "coder",
        "toolName": "exec_command",
        "revision": "a" * 64,
        "argumentsJson": "{}",
        "executionArgumentsJson": "{}",
    }

    def factory(root: Path, **kwargs: Any):
        client = probe.factory(root, **kwargs)

        async def get_preview(**_payload: Any) -> dict[str, Any]:
            state["preview_calls"] += 1
            if state["fail_preview_once"]:
                state["fail_preview_once"] = False
                raise BackendClientError("restarting", code="BACKEND_UNAVAILABLE")
            return dict(preview_payload)

        client.preview_bound_approval = get_preview
        return client

    service = DispatchService(tmp_path / "profile", {"project-a": project_root}, client_factory=factory)
    await start(service)
    result = await service.preview_bound_approval("dispatch-1", task_id="eat-1", approval_id="approval-1")
    assert result["requestId"] == "approval-1"
    assert state["preview_calls"] == 2


def test_operator_tier_actions_have_no_ghost_names_and_keep_real_session_controls(monkeypatch) -> None:
    # Include the opt-in Linux connector when constructing the full catalog.
    import sys
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("VIBELUTION_LAUNCHER_SERVER_TEAM", "test-team")
    monkeypatch.setenv("VIBELUTION_LAUNCHER_SERVER_FLOW", "test-flow@1")
    full_catalog = _full_launcher_catalog()
    ghosts = action_tiers.OPERATOR_TIER_ACTIONS - full_catalog
    assert ghosts == frozenset(), f"ghost operator-tier actions: {sorted(ghosts)}"
    assert "session_stop" not in action_tiers.OPERATOR_TIER_ACTIONS
    assert "session_delete" not in action_tiers.OPERATOR_TIER_ACTIONS
    assert "session_stop" not in full_catalog
    assert "session_delete" not in full_catalog

    managed = actions._management_contracts()
    for real_session_control in (
        "runtime_command",
        "task_session_cleanup",
        "agent_archive",
        "agent_purge",
        "agent_purge_batch",
        "team_archive",
    ):
        assert real_session_control in action_tiers.OPERATOR_TIER_ACTIONS
        assert managed[real_session_control][1]["governed"] is True


@pytest.mark.anyio
async def test_removed_ghost_names_report_unknown_action_even_when_operator_gate_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _MinimalDispatch:
        projects = {"test-project": "/private/source/path"}

        def project_ids(self):
            return list(self.projects)

    monkeypatch.setattr(action_tiers, "read_operator_config_snapshot", lambda: {})
    dispatch = _MinimalDispatch()
    bind_actions(dispatch, asyncio.get_running_loop())
    try:
        for ghost in ("session_stop", "session_delete"):
            with pytest.raises(ValueError, match="Unknown Launcher action"):
                await asyncio.to_thread(execute_action, ghost, {})
    finally:
        unbind_actions(dispatch)


def test_pa_managed_writes_in_process_contract_remains_disjoint_from_remote_action_models() -> None:
    from core.web.services.external_management.contracts import ACTION_MODELS, PA_MANAGED_WRITE_MODELS
    from tools import pa_managed_writes

    assert set(PA_MANAGED_WRITE_MODELS) == {"knowledge_ingest", "config_update"}
    assert set(pa_managed_writes.LAUNCHER_MANAGED_WRITE_ACTIONS) == set(PA_MANAGED_WRITE_MODELS)
    assert set(ACTION_MODELS).isdisjoint(PA_MANAGED_WRITE_MODELS)
