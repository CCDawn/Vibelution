from core.web.services import agent_directory_service, tool_catalog


TASK_TOOLS = (
    "agent_directory_tool",
    "dispatch_task_tool",
    "list_tasks_tool",
    "wait_task_tool",
    "cancel_task_tool",
    "finish_task_tool",
    "agent_message_tool",
)


def _ordinary_agent(allowed_tools):
    return {
        "agentId": "agent-existing",
        "agentCode": "A001",
        "displayName": "Existing ordinary agent",
        "primaryMode": "chat",
        "roleKey": "",
        "toolPolicyId": "tool-agent-existing",
        "toolPolicy": {
            "policyId": "tool-agent-existing",
            "allowedTools": list(allowed_tools),
            "preferredTools": [],
            "writeScopes": ["private"],
            "mutationAccess": "inherit",
        },
        "metadata": {"delegationPolicy": {"allowSubagents": False}},
    }


def test_new_ordinary_agent_defaults_include_task_collaboration_tools():
    policy = agent_directory_service.default_session_agent_tool_policy("tool-new-agent")

    for name in TASK_TOOLS:
        assert name in policy["allowedTools"]
    assert "cli_agent_run_tool" not in policy["allowedTools"]
    assert "spawn_agent_tool" not in policy["allowedTools"]


def test_existing_ordinary_agent_default_gains_task_tools_despite_legacy_flag():
    agent = _ordinary_agent(agent_directory_service._PRE_TASK_DISPATCH_SESSION_AGENT_ALLOWED_TOOLS)

    policy = agent_directory_service._tool_policy_for_agent(agent)

    for name in TASK_TOOLS:
        assert name in policy["allowedTools"]
    assert policy["allowedTools"] == list(agent_directory_service.DEFAULT_SESSION_AGENT_ALLOWED_TOOLS)


def test_explicit_restricted_profile_is_preserved():
    agent = _ordinary_agent(["read_file_tool"])

    policy = agent_directory_service._tool_policy_for_agent(agent)

    assert policy["allowedTools"] == ["read_file_tool"]


def test_task_tool_catalog_and_collaboration_bundle_replace_legacy_child_tools():
    legacy_tools = {"create_child_session_tool", "list_child_sessions_tool", "spawn_agent_tool"}
    assert legacy_tools.isdisjoint(tool_catalog.TOOL_CATALOG)
    bundle = next(item for item in tool_catalog.list_tool_bundles() if item["bundleId"] == "collaboration")
    assert legacy_tools.isdisjoint(bundle["toolNames"])
    assert legacy_tools.isdisjoint(bundle["preferredToolNames"])
    assert {"dispatch_task_tool", "list_tasks_tool", "wait_task_tool", "cancel_task_tool", "agent_message_tool"}.issubset(
        set(bundle["toolNames"])
    )
    for name in ("dispatch_task_tool", "list_tasks_tool", "wait_task_tool", "cancel_task_tool"):
        descriptor = tool_catalog.build_tool_descriptor(name, args_schema={"type": "object"})
        assert descriptor.approval == "never"



def test_existing_configured_session_loads_dispatch_at_runtime_without_rewriting_policy(monkeypatch):
    agent = _ordinary_agent(["read_file_tool"])
    agent["toolPolicy"]["blockedTools"] = ["agent_message_tool"]
    monkeypatch.setattr(agent_directory_service, "get_agent", lambda *a, **kw: agent)
    with agent_directory_service.active_agent_runtime(agent["agentId"], session_id="one"):
        policy = agent_directory_service.current_agent_runtime()["toolPolicy"]
        assert set(TASK_TOOLS) - {"agent_message_tool"} <= set(policy["allowedTools"])
        assert "agent_message_tool" not in policy["allowedTools"]
    assert agent["toolPolicy"]["allowedTools"] == ["read_file_tool"]


def test_peer_improvement_runtime_uses_common_tools_without_changing_role_or_storage(monkeypatch):
    from core.authorization.tool_authorization_service import resolve_enforced_authorization
    from core.infrastructure import native_runtime

    d = agent_directory_service
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: False)
    monkeypatch.setattr(d, "_with_temporary_tool_grants", lambda policy, **kwargs: policy)
    agent = _ordinary_agent(["read_file_tool"])
    agent["toolPolicy"]["mutationAccess"] = "none"
    agent["toolPolicy"]["blockedTools"] = ["run_test_for_tool"]
    monkeypatch.setattr(d, "get_agent", lambda _: agent)
    for mode in ("chat", "general", "research"):
        agent["primaryMode"] = mode
        agent["toolPolicy"]["policyId"] = "default" if mode == "chat" else agent["toolPolicyId"]
        with d.active_agent_runtime(agent["agentId"], session_id="peer", turn_id="turn") as rt:
            decision = resolve_enforced_authorization(runtime=rt).decision
            expected = set(TASK_TOOLS + d.SESSION_IMPROVEMENT_TOOLS) - {"run_test_for_tool"}
            assert expected <= set(decision.executable_tools)
            assert not {"run_test_for_tool", "apply_patch_tool", "cli_tool"}.intersection(decision.executable_tools)
            assert all(approval == "never" for name, approval, _ in decision.approval_requirements
                       if name in {"dispatch_task_tool", "open_evolution_transaction_tool", "close_evolution_transaction_tool"})
        assert agent["toolPolicy"]["allowedTools"] == ["read_file_tool"]
        with d.active_agent_runtime(agent["agentId"], session_id="peer", runtime_tool_grants=[],
                                    runtime_tool_source="launcher_assistant_task:read_only") as rt:
            assert rt["toolPolicy"]["allowedTools"] == []
