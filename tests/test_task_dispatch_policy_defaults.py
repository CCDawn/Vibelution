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
