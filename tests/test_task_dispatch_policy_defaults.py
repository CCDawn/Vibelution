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
KNOWLEDGE_TOOLS = (
    "unified_memory_search_tool",
    "search_agent_private_memory_tool",
    "read_knowledge_item_tool",
    "write_agent_private_knowledge_tool",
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


def test_knowledge_tools_are_shared_session_defaults_without_repeated_approval():
    d = agent_directory_service
    assert set(KNOWLEDGE_TOOLS) <= set(d.SESSION_KNOWLEDGE_TOOLS)
    for name in KNOWLEDGE_TOOLS:
        descriptor = tool_catalog.build_tool_descriptor(name, args_schema={"type": "object"})
        assert descriptor.approval == "never"


def test_private_knowledge_write_is_independent_of_workspace_write_scope(monkeypatch):
    from core.authorization.tool_authorization_service import resolve_enforced_authorization

    d = agent_directory_service
    private = "write_agent_private_knowledge_tool"
    team = "knowledge_ingestion_tool"
    agent = _ordinary_agent([team])
    agent["toolPolicy"].update(writeScopes=[], mutationAccess="restricted")
    monkeypatch.setattr(d, "get_agent", lambda *args, **kwargs: agent)
    monkeypatch.setattr(d, "_with_temporary_tool_grants", lambda policy, **kwargs: policy)
    descriptor = tool_catalog.build_tool_descriptor(private, args_schema={})
    assert descriptor.risk == "write" and not descriptor.write_scope_gated
    assert tool_catalog.build_tool_descriptor(team, args_schema={}).write_scope_gated
    with d.active_agent_runtime(agent["agentId"], session_id="private", turn_id="note") as runtime:
        decision = resolve_enforced_authorization(runtime=runtime).decision
        assert private in decision.executable_tools
        assert team not in decision.executable_tools
    agent["toolPolicy"]["blockedTools"] = [private]
    with d.active_agent_runtime(agent["agentId"], session_id="private", turn_id="blocked") as runtime:
        assert private not in resolve_enforced_authorization(runtime=runtime).decision.executable_tools


def test_project_ordinary_and_fixed_roles_inherit_knowledge_tools(monkeypatch):
    from core.authorization.tool_authorization_service import resolve_enforced_authorization
    from core.infrastructure import native_runtime

    d = agent_directory_service
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: False)
    monkeypatch.setattr(d, "_with_temporary_tool_grants", lambda policy, **kwargs: policy)

    ordinary = _ordinary_agent(["read_file_tool"])
    ordinary["toolPolicy"]["blockedTools"] = ["read_knowledge_item_tool"]
    steward = _ordinary_agent(["read_file_tool"])
    steward.update({
        "agentId": "agent-knowledge-steward",
        "roleKey": "knowledge_steward",
        "primaryMode": "general",
        "toolPolicyId": "tool-agent-knowledge-steward",
    })
    steward["toolPolicy"]["policyId"] = steward["toolPolicyId"]
    coordinator = _ordinary_agent(["read_file_tool"])
    coordinator.update({
        "agentId": "agent-coordinator",
        "roleKey": "challenge_cup_coordinator",
        "primaryMode": "research",
        "toolPolicyId": "tool-agent-coordinator",
    })
    coordinator["toolPolicy"]["policyId"] = coordinator["toolPolicyId"]
    agents = {agent["agentId"]: agent for agent in (ordinary, steward, coordinator)}
    monkeypatch.setattr(d, "get_agent", lambda agent_id, **_kwargs: agents.get(agent_id))

    with d.active_agent_runtime(ordinary["agentId"], session_id="ordinary", turn_id="turn") as runtime:
        decision = resolve_enforced_authorization(runtime=runtime).decision
        allowed = set(runtime["toolPolicy"]["allowedTools"])
    assert set(KNOWLEDGE_TOOLS) - {"read_knowledge_item_tool"} <= set(decision.executable_tools)
    assert "read_knowledge_item_tool" not in allowed
    approvals = {name: approval for name, approval, _risk in decision.approval_requirements}
    assert all(approvals[name] == "never" for name in set(KNOWLEDGE_TOOLS) - {"read_knowledge_item_tool"})
    assert ordinary["toolPolicy"]["allowedTools"] == ["read_file_tool"]

    with d.active_agent_runtime(steward["agentId"], session_id="steward", turn_id="turn") as runtime:
        steward_decision = resolve_enforced_authorization(runtime=runtime).decision
    assert set(KNOWLEDGE_TOOLS) <= set(steward_decision.executable_tools)
    steward_approvals = {name: approval for name, approval, _risk in steward_decision.approval_requirements}
    assert all(steward_approvals[name] == "never" for name in KNOWLEDGE_TOOLS)

    with d.active_agent_runtime(coordinator["agentId"], session_id="coordinator", turn_id="turn") as runtime:
        coordinator_decision = resolve_enforced_authorization(runtime=runtime).decision
    assert set(KNOWLEDGE_TOOLS) <= set(coordinator_decision.executable_tools)
    assert "knowledge_ingestion_tool" not in set(coordinator_decision.executable_tools)

    with d.active_agent_runtime(
        steward["agentId"], session_id="dedicated", turn_id="turn",
        runtime_tool_grants=["agent_directory_tool"], runtime_tool_source="launcher_assistant_task:read_only",
    ) as runtime:
        dedicated_decision = resolve_enforced_authorization(runtime=runtime).decision
    assert "agent_directory_tool" in set(dedicated_decision.executable_tools)
    assert not set(KNOWLEDGE_TOOLS) & set(dedicated_decision.executable_tools)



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
            expected = set(TASK_TOOLS + d.SESSION_IMPROVEMENT_TOOLS + d.SESSION_KNOWLEDGE_TOOLS) - {"run_test_for_tool"}
            assert expected <= set(decision.executable_tools)
            assert not {"run_test_for_tool", "apply_patch_tool", "cli_tool"}.intersection(decision.executable_tools)
            assert all(approval == "never" for name, approval, _ in decision.approval_requirements
                       if name in {"dispatch_task_tool", "open_evolution_transaction_tool", "close_evolution_transaction_tool"})
        assert agent["toolPolicy"]["allowedTools"] == ["read_file_tool"]
        with d.active_agent_runtime(agent["agentId"], session_id="peer", runtime_tool_grants=[],
                                    runtime_tool_source="launcher_assistant_task:read_only") as rt:
            assert rt["toolPolicy"]["allowedTools"] == []
