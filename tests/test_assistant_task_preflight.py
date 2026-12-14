"""Execution requirements restrict native dispatch without widening authority."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from core.assistant_runtime.dispatch import DispatchError, DispatchService
from core.assistant_runtime.local_project_client import LocalAssistantBackendClient
from core.assistant_runtime.task_preflight import RequiredTools
from core.external_agent.backend_client import BackendClientError, ManagedAgentBackendClient


def setup(tmp_path, *, available=None, supported=True, corrupt=False):
    calls = []
    starts = []

    def factory(root, **kwargs):
        async def diagnostics():
            return {"status": "healthy"}

        async def preflight(**request):
            calls.append(deepcopy(request))
            tools = available if available is not None else (
                ["cli_tool", "read_file_tool"] if request["permission_profile"] == "workspace_write"
                else ["read_file_tool"])
            required = request["required_tools"]
            missing = sorted(set(required) - set(tools))
            return {"agentId": request["agent_id"], "permissionProfile": request["permission_profile"],
                "availableTools": sorted(tools), "requiredTools": required, "missingTools": missing,
                "ready": not missing if not corrupt else True, "grantsPermission": False,
                "snapshotOnly": True, "approvalPolicy": "native_per_call"}

        async def start(**request):
            starts.append(request)
            return {"taskId": "native-original", "status": "running"}

        async def minted(**request):
            return bool(starts)

        client = SimpleNamespace(diagnostics=diagnostics, start_task=start, task_capability_present=minted)
        if supported:
            client.execution_profile = preflight
        return client

    return DispatchService(tmp_path / "profile", {"project": tmp_path}, client_factory=factory), calls, starts


@pytest.mark.anyio
async def test_read_only_cli_requirement_denies_before_any_native_start(tmp_path):
    service, calls, starts = setup(tmp_path)
    with pytest.raises(DispatchError) as error:
        await service.dispatch("project", agent_id="worker", dispatch_id="original", task="compute a baseline",
            required_tools=["cli_tool"])
    assert error.value.code == "REQUIRED_TOOLS_UNAVAILABLE"
    assert len(calls) == 1 and not starts
    row = service._read("original")
    assert row["capabilityMinted"] is False and row["nativeTaskId"] == ""
    assert row["requiredTools"] == ["cli_tool"]
    assert row["lastError"]["code"] == "REQUIRED_TOOLS_UNAVAILABLE"


@pytest.mark.anyio
@pytest.mark.parametrize("options,code", [
    ({"available": []}, "REQUIRED_TOOLS_UNAVAILABLE"),
    ({"supported": False}, "EXECUTION_PREFLIGHT_UNAVAILABLE"),
    ({"available": [], "corrupt": True}, "BACKEND_PROTOCOL_ERROR"),
])
async def test_missing_or_unverified_tools_cannot_submit(tmp_path, options, code):
    service, _, starts = setup(tmp_path, **options)
    with pytest.raises(DispatchError) as error:
        await service.dispatch("project", agent_id="worker", dispatch_id="original", task="compute",
            permission_profile="workspace_write", required_tools=["cli_tool"])
    assert error.value.code == code and not starts
    assert service._read("original")["capabilityMinted"] is False


@pytest.mark.anyio
async def test_verified_requirement_replays_only_original_receipt_and_binds_digest(tmp_path):
    service, calls, starts = setup(tmp_path)
    arguments = dict(agent_id="worker", dispatch_id="original", task="compute", permission_profile="workspace_write")
    first = await service.dispatch("project", **arguments, required_tools=["read_file_tool", "cli_tool"])
    again = await service.dispatch("project", **arguments, required_tools=["cli_tool", "read_file_tool"])
    assert first["nativeTaskId"] == again["nativeTaskId"] == "native-original"
    assert len(calls) == len(starts) == 1
    with pytest.raises(DispatchError) as error:
        await service.dispatch("project", **arguments, required_tools=["read_file_tool"])
    assert error.value.code == "DISPATCH_CONFLICT"
    assert len(starts) == 1


@pytest.mark.anyio
async def test_preview_does_not_create_a_dispatch_or_grant_permission(tmp_path):
    service, _, starts = setup(tmp_path)
    result = await service.execution_profile("project", agent_id="worker", required_tools=["cli_tool"])
    assert not result["ready"] and result["missingTools"] == ["cli_tool"]
    assert not result["grantsPermission"] and result["snapshotOnly"]
    assert not list(service._root.glob("records/*.json")) and not starts


@pytest.mark.anyio
async def test_empty_requirements_preserve_legacy_dispatch_digest_and_client_support(tmp_path):
    service, calls, starts = setup(tmp_path, supported=False)
    arguments = dict(agent_id="worker", dispatch_id="legacy", task="read a file")
    first = await service.dispatch("project", **arguments)
    second = await service.dispatch("project", **arguments, required_tools=[])
    assert first == second and len(starts) == 1 and not calls


@pytest.mark.parametrize("tools", [["cli_tool", "cli_tool"], ["bad/name"], ["x" * 121], ["t" + str(i) for i in range(33)], "cli_tool"])
def test_invalid_tool_requirements_are_closed(tools):
    with pytest.raises(ValidationError):
        RequiredTools(required_tools=tools)


@pytest.mark.anyio
async def test_sdk_preflight_has_no_task_capability_or_management_enrollment(monkeypatch, tmp_path):
    calls = []

    async def request(self, method, path, **kwargs):
        calls.append((method, path, kwargs))
        return {"agentId": "worker", "permissionProfile": "read_only", "availableTools": ["read_file_tool"],
            "requiredTools": ["cli_tool"], "missingTools": ["cli_tool"], "ready": False,
            "grantsPermission": False, "snapshotOnly": True, "approvalPolicy": "native_per_call"}

    monkeypatch.setattr(ManagedAgentBackendClient, "_request_json", request)
    state = tmp_path / "not-created.json"
    client = LocalAssistantBackendClient(tmp_path, capability="a" * 40, state_path=state)
    result = await client.execution_profile(agent_id="worker", permission_profile="read_only", required_tools=["cli_tool"])
    assert not result["ready"] and len(calls) == 1
    assert calls[0][0] == "GET" and calls[0][1].startswith("/api/local-assistant/v1/external-agent/agents/worker/execution-profile?")
    assert calls[0][2] == {"task_capability": "", "management_auth": ("launcher-local", "a" * 40),
        "json_payload": None, "timeout_seconds": None, "max_response_bytes": None, "allow_revision_drift": False}
    assert not state.exists()
    denied = LocalAssistantBackendClient(tmp_path, capability="", state_path=state)
    with pytest.raises(BackendClientError) as error:
        await denied.execution_profile(agent_id="worker", permission_profile="read_only", required_tools=[])
    assert error.value.code == "LAUNCHER_AUTHORITY_REQUIRED" and len(calls) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("lookup_error", [None, "TASK_NOT_FOUND", "BACKEND_TIMEOUT", "UNKNOWN_REQUEST"])
@pytest.mark.parametrize("saved_flag", [True, False])
async def test_lost_ack_recovers_original_before_changed_policy_without_another_post(tmp_path, lookup_error, saved_flag):
    service, preflights, starts = setup(tmp_path)
    factory = service._client_factory
    lookups = []

    def recovering_factory(root, **kwargs):
        client = factory(root, **kwargs)
        original_start = client.start_task

        async def lost_ack(**request):
            await original_start(**request)
            raise BackendClientError("response lost", code="BACKEND_TIMEOUT")

        async def lookup(**request):
            lookups.append(request)
            if lookup_error:
                raise BackendClientError("original state unavailable", code=lookup_error)
            return {"taskId": "native-original", "status": "running"}

        client.start_task = lost_ack
        client.get_task_for_request = lookup
        if starts:
            async def unavailable(**request):
                raise AssertionError("New policy must not block original receipt recovery")
            client.execution_profile = unavailable
        return client

    service._client_factory = recovering_factory
    arguments = dict(agent_id="worker", dispatch_id="original", task="compute",
        permission_profile="workspace_write", required_tools=["cli_tool"])
    with pytest.raises(DispatchError):
        await service.dispatch("project", **arguments)
    record = service._read("original")
    assert record["capabilityMinted"]
    record["capabilityMinted"] = saved_flag  # Simulate a crash before flag publication.
    service._save(record)
    if lookup_error:
        with pytest.raises(DispatchError) as error:
            await service.dispatch("project", **arguments)
        assert error.value.code == lookup_error
        assert not service._read("original")["nativeTaskId"]
    else:
        result = await service.dispatch("project", **arguments)
        assert result["nativeTaskId"] == "native-original"
    assert len(starts) == len(preflights) == len(lookups) == 1


def test_preflight_permission_plan_needs_no_management_scope():
    from core.assistant_runtime.management_scopes import plan_project_scopes
    assert plan_project_scopes(["dispatch_preflight"]) == {"dispatch_preflight": []}


@pytest.mark.anyio
async def test_response_claiming_cli_in_read_only_is_rejected_before_start(tmp_path):
    service, _, starts = setup(tmp_path, available=["cli_tool"])
    with pytest.raises(DispatchError) as error:
        await service.dispatch("project", agent_id="worker", dispatch_id="original", task="compute",
            required_tools=["cli_tool"])
    assert error.value.code == "BACKEND_PROTOCOL_ERROR" and not starts


@pytest.mark.parametrize("derived", [False, True])
def test_combined_write_approval_budget_includes_tools_and_derived_fields(derived):
    from core.assistant_runtime.dispatch_approval import DispatchWrite
    from core.assistant_runtime.delegation import DerivedDispatch
    schema = DerivedDispatch if derived else DispatchWrite
    tools = [f"t{i:02d}" + "x" * 117 for i in range(32)]
    values = dict(project_id="p" * 160, agent_id="a" * 160, dispatch_id="d" * 120,
        title="t" * 160, task="x" * 12000, required_tools=tools)
    if derived:
        values.update(goal_id="g" * 96, permission_profile="workspace_write")
    with pytest.raises(ValidationError, match="16000-character"):
        schema.model_validate(values)
    values["task"] = "Run an experiment"
    assert schema.model_validate(values).required_tools == tools


def test_compact_approval_within_native_raw_budget_is_not_rejected_for_defaults():
    import json
    from core.assistant_runtime.dispatch_approval import DispatchWrite
    values = dict(project_id="p" * 160, agent_id="a" * 160, dispatch_id="d" * 120,
        task="x" * 12000, required_tools=[f"t{i:02d}" + "x" * 117 for i in range(32)])
    length = len(json.dumps(values, separators=(",", ":")))
    values["task"] = values["task"][:12000 - (length - 15999)]
    assert len(json.dumps(values, separators=(",", ":"))) == 15999
    assert DispatchWrite.model_validate(values).title == ""


@pytest.mark.anyio
@pytest.mark.parametrize("minted", [False, True])
async def test_explicit_receipt_heals_unpublished_capability_without_submission(tmp_path, minted):
    service, calls, starts = setup(tmp_path, available=[])
    with pytest.raises(DispatchError):
        await service.dispatch("project", agent_id="worker", dispatch_id="original", task="compute",
            permission_profile="workspace_write", required_tools=["cli_tool"])
    factory = service._client_factory
    queries = []

    def recovering_factory(root, **kwargs):
        client = factory(root, **kwargs)
        async def present(**request):
            return minted
        async def find(**request):
            queries.append(request)
            return {"taskId": "native-original", "status": "succeeded"}
        async def get(**request):
            return {"taskId": "native-original", "status": "succeeded"}
        async def heartbeat(**request):
            return {}
        client.task_capability_present = present
        client.get_task_for_request = find
        client.get_task = get
        client.heartbeat_task = heartbeat
        return client

    service._client_factory = recovering_factory
    value = await service.reconcile("original")
    assert value["nativeTaskId"] == ("native-original" if minted else "")
    assert len(queries) == int(minted)
    assert len(calls) == 1 and not starts


@pytest.mark.asyncio
async def test_derived_action_preserves_omitted_defaults_across_approval_budget(tmp_path):
    import asyncio
    import json
    from core.assistant_runtime.actions import bind_actions, execute_action, unbind_actions
    from core.assistant_runtime.autonomy_approval import approval_summary
    from core.assistant_runtime.delegation import DerivedDispatch

    service, _, starts = setup(tmp_path)
    values = dict(goal_id="goal", project_id="project", agent_id="worker", dispatch_id="original",
        task="x" * 12000, required_tools=[f"t{i:02d}" + "x" * 117 for i in range(32)])
    raw = len(json.dumps(values, separators=(",", ":")))
    values["task"] = values["task"][:12000 - (raw - 15999)]
    assert len(json.dumps(values, separators=(",", ":"))) == 15999
    assert approval_summary("dispatch_derived", values)["assistantAction"] == "dispatch_derived"
    received = []
    async def derived(args, runtime):
        received.append(args)
        assert DerivedDispatch.model_validate(args).permission_profile == "read_only"
        return {"dispatchId": args["dispatch_id"]}
    service.delegation = SimpleNamespace(derived=derived)
    bind_actions(service, asyncio.get_running_loop())
    try:
        result = await asyncio.to_thread(execute_action, "dispatch_derived", values,
            governed=True, runtime={"turnId": "operator-turn"})
        assert result["dispatchId"] == "original"
        assert "permission_profile" not in received[0] and "title" not in received[0]
        assert not starts
    finally:
        unbind_actions(service)


@pytest.mark.asyncio
async def test_write_action_forwards_nonempty_canonical_requirements(tmp_path):
    import asyncio
    from core.assistant_runtime.actions import bind_actions, execute_action, unbind_actions
    calls = []
    async def dispatch(project_id, **args):
        calls.append((project_id, args))
        return {"dispatchId": args["dispatch_id"]}
    service = SimpleNamespace(project_ids=lambda: ["project"], dispatch_write_from_source=dispatch)
    bind_actions(service, asyncio.get_running_loop())
    try:
        await asyncio.to_thread(execute_action, "dispatch_write", dict(project_id="project",
            agent_id="worker", dispatch_id="original", task="compute",
            required_tools=["read_file_tool", "cli_tool"]), governed=True, runtime={"turnId": "operator"})
        assert calls[0][1]["required_tools"] == ["cli_tool", "read_file_tool"]
    finally:
        unbind_actions(service)


def test_local_actions_are_not_missing_remote_grants():
    from core.assistant_runtime.management_scopes import ORIGINAL_REFERENCE_ACTIONS, plan_project_scopes
    from core.web.services.external_management.contracts import PA_MANAGED_WRITE_MODELS

    cleanup = {"task_cleanup_preview", "task_cleanup"}
    names = [*PA_MANAGED_WRITE_MODELS, *cleanup]
    assert plan_project_scopes(names) == dict.fromkeys(names, [])
    assert cleanup <= ORIGINAL_REFERENCE_ACTIONS
    with pytest.raises(ValueError):
        plan_project_scopes(["unknown_action"])
