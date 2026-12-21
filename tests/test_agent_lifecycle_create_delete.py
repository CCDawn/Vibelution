import json
from types import SimpleNamespace

import pytest

from core.web.services import agent_role_tool_profile_service

from tests.test_agent_config_workspace_service import (
    ProviderConfig,
    _fake_config_workspace,
    _mark_config_agent_instances_present,
    _raw_mode_binding,
    _seed_supervised_fixed_role_agent,
    _use_tmp_project_root,
    agent_bulk_delete_service,
    agent_config_workspace_service,
    agent_directory_service,
    agent_mode_binding_service,
    agent_tool_governance_service,
    agents_route,
    chat_room_service,
    client,
    config_package,
    config_service,
    context_engine,
    prompt_template_service,
    self_evolution_control_service,
    session_service,
    supervised_agent_service,
    team_service,
)

def test_agent_create_api_adds_direct_agent_with_safe_defaults(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(config_service, "get_config_workspace", _fake_config_workspace)

    response = client.post(
        "/api/agents",
        json={
            "displayName": "新增研究 Agent",
            "llmBindings": {"dialogue": {"modelId": "model-primary"}},
            "primaryMode": "research",
            "roleKey": "research_broad",
            "promptTemplateId": "prompt-research-broad",
            "personaProfile": {"personality": "冷静、细致，优先核对证据。"},
            "taskProfile": {"mission": "负责复核研究结论。", "taskTypes": ["research_broad"]},
            "toolPolicy": {"allowedTools": ["agent_message_tool"], "preferredTools": ["agent_message_tool"]},
        },
    )

    assert response.status_code == 201, response.text
    agent = response.json()
    assert agent["agentId"]
    assert agent["displayName"] == "新增研究 Agent"
    assert agent["metadata"]["functionalDisplayName"] == "新增研究 Agent"
    assert agent["metadata"]["displayNameSource"] == "responsibility"
    assert agent["primaryMode"] == "research"
    assert agent["roleKey"] == "research_broad"
    assert agent["promptTemplateId"] == "prompt-research-broad"
    assert agent["contextCompressionPolicy"]["mode"] == "custom"
    assert agent["contextCompressionPolicy"]["enabled"] is True
    assert agent["contextCompressionPolicy"]["maxTokenLimit"] == 262_144
    assert agent["contextCompressionEffectivePolicy"]["source"] == "agent"
    assert agent["directSessionId"]
    assert agent["conversationIndexKind"] == agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT
    direct_session = session_service.get_session_detail(agent["directSessionId"])
    assert direct_session["title"] in {"新会话", "New session"}
    assert direct_session["conversationIndexKind"] == agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT
    assert direct_session["conversationIndexVisibility"] == agent_directory_service.CONVERSATION_INDEX_VISIBILITY_USER_VISIBLE
    assert agent["directSessionId"] in {item["id"] for item in session_service.list_sessions()}
    workspace = agent_config_workspace_service.get_agent_config_workspace()
    assert agent["agentId"] in {item["agentId"] for item in workspace["agents"]}
    created = next(item for item in workspace["agents"] if item["agentId"] == agent["agentId"])
    assert created["metadata"]["creationSpec"]["source"] == "api_agents"
    assert created["metadata"]["onboardingStatus"] == "complete"
    assert created["metadata"]["onboardingMissing"] == []
    assert not any(item["code"] == "agent_onboarding_incomplete" for item in created["health"])
    assert created["toolPolicy"]["allowedTools"] == ["agent_message_tool"]


def test_agent_index_repair_promotes_legacy_api_agent_to_personal_conversation(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)

    legacy = session_service.create_chat_session(
        title="遗留会话 Agent",
        created_by="api_agents",
    )
    agent_id = legacy["agentId"]

    assert session_service.get_session_detail(legacy["id"])["conversationIndexKind"] == (
        agent_directory_service.CONVERSATION_INDEX_KIND_USER_CHAT
    )

    repair = session_service.repair_conversation_index_records()

    assert repair["changed"] is True
    assert repair["agentCount"] == 1
    assert repair["conversationCount"] == 1
    repaired = session_service.get_session_detail(legacy["id"])
    assert repaired["conversationIndexKind"] == agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT
    assert repaired["conversationIndexVisibility"] == agent_directory_service.CONVERSATION_INDEX_VISIBILITY_USER_VISIBLE
    stored_agent = agent_directory_service.get_agent(agent_id)
    assert stored_agent["conversationIndexKind"] == agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT


def test_agent_index_repair_promotes_legacy_user_chat_agent_to_personal_conversation(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)

    legacy = session_service.create_chat_session(
        title="旧用户会话 Agent",
        created_by="user",
    )
    agent_id = legacy["agentId"]
    state = agent_directory_service.load_state()
    stored_agent = next(item for item in state["agents"] if item["agentId"] == agent_id)
    metadata = dict(stored_agent.get("metadata") or {})
    metadata.pop("conversationIndexKind", None)
    metadata.pop("conversationIndexVisibility", None)
    stored_agent["metadata"] = metadata
    agent_directory_service.save_state(state)

    chat_state = session_service.load_chat_state(tmp_path)
    conversation = next(
        item for item in chat_state["conversations"]
        if item["conversation_id"] == legacy["id"]
    )
    conversation.pop("conversationIndexKind", None)
    conversation.pop("conversationIndexVisibility", None)
    session_service.save_chat_state(tmp_path, chat_state)

    repair = session_service.repair_conversation_index_records()

    assert repair["changed"] is True
    assert repair["agentCount"] == 1
    assert repair["conversationCount"] == 1
    repaired = session_service.get_session_detail(legacy["id"])
    assert repaired["conversationIndexKind"] == agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT
    assert repaired["conversationIndexVisibility"] == agent_directory_service.CONVERSATION_INDEX_VISIBILITY_USER_VISIBLE
    repaired_agent = agent_directory_service.get_agent(agent_id)
    assert repaired_agent["conversationIndexKind"] == agent_directory_service.CONVERSATION_INDEX_KIND_PERSONAL_AGENT


def test_agent_create_api_allows_work_session_without_persona_task_or_role(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(config_service, "get_config_workspace", _fake_config_workspace)

    response = client.post(
        "/api/agents",
        json={
            "displayName": "项目实现会话",
            "llmBindings": {"dialogue": {"modelId": "model-primary"}},
            "primaryMode": "chat",
            "promptTemplateId": "prompt-chat-default",
        },
    )

    assert response.status_code == 201, response.text
    agent = response.json()
    assert agent["primaryMode"] == "chat"
    assert agent["roleKey"] == ""
    assert not agent_directory_service.agent_persona_profile_has_content(agent["personaProfile"])
    assert not agent_directory_service.agent_task_profile_has_content(agent["taskProfile"])
    workspace = agent_config_workspace_service.get_agent_config_workspace()
    created = next(item for item in workspace["agents"] if item["agentId"] == agent["agentId"])
    assert created["agentBoundary"]["type"] == "work_session"
    assert created["agentBoundary"]["requiresPersonaProfile"] == "false"
    assert created["agentBoundary"]["requiresTaskProfile"] == "false"
    assert created["toolPolicyId"].startswith("tool-")
    assert created["toolPolicy"]["allowedTools"] == list(agent_directory_service.DEFAULT_SESSION_AGENT_ALLOWED_TOOLS)
    assert created["toolPolicy"]["preferredTools"] == list(agent_directory_service.DEFAULT_SESSION_AGENT_PREFERRED_TOOLS)
    assert "read_file_tool" in created["toolPolicy"]["allowedTools"]
    assert "grep_search_tool" in created["toolPolicy"]["allowedTools"]
    assert "glob_tool" in created["toolPolicy"]["allowedTools"]
    assert "cli_tool" in created["toolPolicy"]["allowedTools"]
    assert "run_test_for_tool" in created["toolPolicy"]["allowedTools"]
    assert "python_lint_tool" in created["toolPolicy"]["allowedTools"]
    assert "apply_patch_tool" in created["toolPolicy"]["allowedTools"]
    assert "write_file_tool" in created["toolPolicy"]["allowedTools"]
    assert "web_search_tool" not in created["toolPolicy"]["allowedTools"]
    assert "image2_generate_tool" not in created["toolPolicy"]["allowedTools"]
    assert "cli_agent_run_tool" not in created["toolPolicy"]["allowedTools"]
    assert "search_memory_tool" not in created["toolPolicy"]["allowedTools"]
    assert "search_error_archive_tool" not in created["toolPolicy"]["allowedTools"]
    assert "record_learning_tool" not in created["toolPolicy"]["allowedTools"]
    assert "code_symbol_tool" in created["toolPolicy"]["allowedTools"]
    assert "research_knowledge_query_tool" not in created["toolPolicy"]["allowedTools"]
    assert "knowledge_proposal_tool" not in created["toolPolicy"]["allowedTools"]
    assert "research_agent_creation_proposal_tool" not in created["toolPolicy"]["allowedTools"]
    assert "create_child_session_tool" not in created["toolPolicy"]["allowedTools"]
    assert "list_child_sessions_tool" not in created["toolPolicy"]["allowedTools"]
    assert "agent_message_tool" in created["toolPolicy"]["allowedTools"]
    assert "agent_tool_permission_request_tool" in created["toolPolicy"]["allowedTools"]
    assert not any(item["code"] == "agent_onboarding_incomplete" for item in created["health"])


def test_virtual_human_chat_agent_keeps_persona_without_affecting_plain_work_sessions(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(config_service, "get_config_workspace", _fake_config_workspace)

    response = client.post(
        "/api/agents",
        json={
            "displayName": "独立生活人物",
            "llmBindings": {"dialogue": {"modelId": "model-primary"}},
            "primaryMode": "chat",
            "promptTemplateId": "prompt-chat-default",
            "personaProfile": {
                "personality": "温柔、好奇，有自己的判断。",
                "identityNotes": "我是一个独立生活的虚拟人。",
            },
            "metadata": {"creationToolBundleIds": ["virtual_human_life"]},
        },
    )

    assert response.status_code == 201, response.text
    agent = response.json()
    assert agent["primaryMode"] == "chat"
    assert agent["roleKey"] == ""
    assert agent["personaProfile"]["personality"] == "温柔、好奇，有自己的判断。"
    assert agent["personaProfile"]["identityNotes"] == "我是一个独立生活的虚拟人。"

    persisted = agent_directory_service.get_agent(agent["agentId"])
    assert persisted is not None
    assert persisted["personaProfile"] == agent["personaProfile"]
    prompt_context = agent_directory_service.build_agent_runtime_context_block(agent["agentId"])
    assert "AgentPersonaProfile:" in prompt_context
    assert "IdentityNotes: 我是一个独立生活的虚拟人。" in prompt_context


def test_agent_create_api_allows_work_session_with_explicit_no_tools_policy(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(config_service, "get_config_workspace", _fake_config_workspace)

    response = client.post(
        "/api/agents",
        json={
            "displayName": "纯聊天会话",
            "llmBindings": {"dialogue": {"modelId": "model-primary"}},
            "primaryMode": "chat",
            "promptTemplateId": "prompt-chat-default",
            "toolPolicy": {
                "allowedTools": [],
                "preferredTools": [],
                "blockedTools": [],
            },
        },
    )

    assert response.status_code == 201, response.text
    agent = response.json()
    assert agent["toolPolicyId"].startswith("tool-")
    assert agent["toolPolicy"]["allowedTools"] == []
    assert agent["toolPolicy"]["preferredTools"] == []
    assert agent["toolPolicy"]["blockedTools"] == []
    workspace = agent_config_workspace_service.get_agent_config_workspace()
    created = next(item for item in workspace["agents"] if item["agentId"] == agent["agentId"])
    assert not any(item["code"] == "agent_onboarding_incomplete" for item in created["health"])


def test_repair_adds_session_default_tools_to_legacy_work_session_agent(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    agent = agent_directory_service.create_agent_instance(
        display_name="Legacy Session Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        primary_mode="chat",
        prompt_template_id="prompt-chat-default",
    )
    state = agent_directory_service.load_state()
    raw_agent = next(item for item in state["agents"] if item["agentId"] == agent["agentId"])
    raw_agent["toolPolicyId"] = agent_directory_service.DEFAULT_TOOL_POLICY_ID
    state["toolPolicies"][agent_directory_service.DEFAULT_TOOL_POLICY_ID] = agent_directory_service.default_tool_policy()
    agent_directory_service.save_state(state)

    repaired = agent_directory_service.repair_agent_directory()
    repaired_agent = next(item for item in repaired["agents"] if item["agentId"] == agent["agentId"])
    policy = repaired["toolPolicies"][repaired_agent["toolPolicyId"]]

    assert repaired_agent["toolPolicyId"].startswith("tool-")
    assert policy["allowedTools"] == list(agent_directory_service.DEFAULT_SESSION_AGENT_ALLOWED_TOOLS)
    assert policy["preferredTools"] == list(agent_directory_service.DEFAULT_SESSION_AGENT_PREFERRED_TOOLS)
    assert "read_file_tool" in policy["allowedTools"]
    assert "grep_search_tool" in policy["allowedTools"]
    assert "glob_tool" in policy["allowedTools"]
    assert "cli_tool" in policy["allowedTools"]
    assert "cli_agent_run_tool" not in policy["allowedTools"]
    assert "search_memory_tool" not in policy["allowedTools"]
    assert "search_error_archive_tool" not in policy["allowedTools"]
    assert "record_learning_tool" not in policy["allowedTools"]
    assert "code_symbol_tool" in policy["allowedTools"]
    assert "create_child_session_tool" not in policy["allowedTools"]
    assert "list_child_sessions_tool" not in policy["allowedTools"]
    assert "agent_message_tool" in policy["allowedTools"]
    assert "agent_tool_permission_request_tool" in policy["allowedTools"]
    assert repaired_agent["metadata"]["onboardingStatus"] == "complete"


def test_repair_preserves_session_agent_explicit_tool_overrides(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    agent = agent_directory_service.create_agent_instance(
        display_name="Custom Session Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        primary_mode="chat",
        prompt_template_id="prompt-chat-default",
    )
    state = agent_directory_service.load_state()
    raw_agent = next(item for item in state["agents"] if item["agentId"] == agent["agentId"])
    raw_agent["toolPolicyId"] = f"tool-{agent['agentId']}"
    state["toolPolicies"][raw_agent["toolPolicyId"]] = {
        **agent_directory_service.default_tool_policy(raw_agent["toolPolicyId"]),
        "allowedTools": ["read_file_tool"],
        "preferredTools": ["read_file_tool"],
        "blockedTools": ["get_core_context_tool"],
    }
    agent_directory_service.save_state(state)

    repaired = agent_directory_service.repair_agent_directory()
    repaired_agent = next(item for item in repaired["agents"] if item["agentId"] == agent["agentId"])
    policy = repaired["toolPolicies"][repaired_agent["toolPolicyId"]]

    assert repaired_agent["toolPolicyId"] == f"tool-{agent['agentId']}"
    assert policy["allowedTools"] == ["read_file_tool"]
    assert policy["preferredTools"] == ["read_file_tool"]
    assert policy["blockedTools"] == ["get_core_context_tool"]
    assert "conversation_log_inspect_tool" not in policy["allowedTools"]
    assert "get_core_context_tool" not in policy["allowedTools"]


def test_repair_adds_explicit_no_tools_policy_to_fixed_evolution_agent(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(config_service, "get_config_workspace", _fake_config_workspace)
    agent = agent_directory_service.create_agent_instance(
        display_name="Legacy Supervised Baseline",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        primary_mode="supervised_evolution",
        role_key="baseline",
        prompt_template_id="prompt-supervised-baseline",
        metadata={"fixedRole": True, "supervisedRole": "baseline"},
    )
    state = agent_directory_service.load_state()
    raw_agent = next(item for item in state["agents"] if item["agentId"] == agent["agentId"])
    raw_agent["toolPolicyId"] = agent_directory_service.DEFAULT_TOOL_POLICY_ID
    state["toolPolicies"][agent_directory_service.DEFAULT_TOOL_POLICY_ID] = agent_directory_service.default_tool_policy()
    agent_directory_service.save_state(state)

    repaired = agent_directory_service.repair_agent_directory()
    repaired_agent = next(item for item in repaired["agents"] if item["agentId"] == agent["agentId"])
    policy = repaired["toolPolicies"][repaired_agent["toolPolicyId"]]
    workspace = agent_config_workspace_service.get_agent_config_workspace()
    workspace_agent = next(item for item in workspace["agents"] if item["agentId"] == agent["agentId"])

    assert repaired_agent["toolPolicyId"] == f"tool-{agent['agentId']}"
    assert policy["allowedTools"] == []
    assert policy["networkAccess"] == "none"
    assert policy["mutationAccess"] == "none"
    assert not any(item["code"] == "default_empty_tool_policy_for_fixed_role" for item in workspace_agent["health"])


def test_repair_archives_retired_self_evolution_summarizer_agent(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(config_service, "get_config_workspace", _fake_config_workspace)
    agent = agent_directory_service.create_agent_instance(
        display_name="自进化总结 Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        primary_mode="self_evolution",
        role_key="summarizer",
        prompt_template_id="prompt-self-summarizer",
        metadata={
            "fixedRole": True,
            "agentMode": "self_evolution",
            "selfEvolutionRole": "summarizer",
            "selfEvolutionRoleLabel": "自进化总结 Agent",
        },
    )

    repaired = agent_directory_service.repair_agent_directory()
    repaired_agent = next(item for item in repaired["agents"] if item["agentId"] == agent["agentId"])
    active_retired = [
        item
        for item in agent_directory_service.list_agents()
        if item["agentId"] == agent["agentId"]
    ]

    assert repaired_agent["status"] == "archived"
    assert active_retired == []
    assert repaired_agent["metadata"]["retiredRole"] == "summarizer"
    assert repaired_agent["metadata"]["retiredReason"] == "self_evolution_role_retired"


def test_repair_retires_legacy_evolution_fixed_roles_without_touching_user_assets(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(config_service, "get_config_workspace", _fake_config_workspace)
    legacy_roles = [
        ("selfEvolutionRole", "executor", "self_evolution", "prompt-self-executor"),
        ("selfEvolutionRole", "reviewer", "self_evolution", "prompt-self-reviewer"),
        ("selfEvolutionRole", "observer", "self_evolution", ""),
        ("supervisedRole", "baseline", "supervised_evolution", "prompt-supervised-baseline"),
        ("supervisedRole", "candidate", "supervised_evolution", "prompt-supervised-candidate"),
        ("supervisedRole", "reviewer", "supervised_evolution", "prompt-supervised-reviewer"),
        ("supervisedRole", "auditor", "supervised_evolution", "prompt-supervised-auditor"),
        ("supervisedRole", "judge", "supervised_evolution", "prompt-supervised-judge"),
    ]
    legacy_agents = [
        agent_directory_service.create_agent_instance(
            display_name=f"legacy-{metadata_key}-{role}",
            llm_bindings={"dialogue": {"modelId": "model-primary"}},
            primary_mode=primary_mode,
            role_key=role,
            prompt_template_id=prompt_template_id or "prompt-chat-default",
            metadata={metadata_key: role},
        )
        for metadata_key, role, primary_mode, prompt_template_id in legacy_roles
    ]
    user_agent = agent_directory_service.create_agent_instance(
        display_name="自进化执行 Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        primary_mode="self_evolution",
        role_key="executor",
        prompt_template_id="prompt-self-executor",
        metadata={"fixedRole": True, "protected": True, "userOwned": True},
    )
    for agent in [*legacy_agents, user_agent]:
        workspace = tmp_path / str(agent.get("workspacePath") or "")
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "user-asset.txt").write_text("keep", encoding="utf-8")

    repaired = agent_directory_service.repair_agent_directory()
    by_id = {item["agentId"]: item for item in repaired["agents"]}

    for agent, (_, role, _, _) in zip(legacy_agents, legacy_roles):
        archived = by_id[agent["agentId"]]
        assert archived["status"] == "archived"
        assert archived["metadata"]["retiredRole"] == role
        assert archived["metadata"]["retiredReason"] == "self_evolution_role_retired"
    assert by_id[user_agent["agentId"]]["status"] == "active"
    active_ids = {item["agentId"] for item in agent_directory_service.list_agents()}
    archived_ids = {item["agentId"] for item in agent_directory_service.list_agents(include_archived=True)}
    assert user_agent["agentId"] in active_ids
    assert all(agent["agentId"] not in active_ids for agent in legacy_agents)
    assert all(agent["agentId"] in archived_ids for agent in legacy_agents)
    for agent in [*legacy_agents, user_agent]:
        assert (tmp_path / str(agent["workspacePath"]) / "user-asset.txt").read_text(encoding="utf-8") == "keep"


def test_retired_evolution_ensure_entrypoints_never_create_agents(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(config_service, "get_config_workspace", _fake_config_workspace)

    assert supervised_agent_service.ensure_supervised_agent_instances() == []
    assert self_evolution_control_service.ensure_self_evolution_agent_instances() == []
    assert agent_directory_service.load_state()["agents"] == []


def test_repair_tightens_ai_search_source_role_tool_policy(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(config_service, "get_config_workspace", _fake_config_workspace)
    agent = agent_directory_service.create_agent_instance(
        display_name="Signal Quality Gate",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        primary_mode="research",
        role_key="signal_quality_gate",
        prompt_template_id="prompt-chat-default",
        metadata={"fixedRole": True},
    )
    state = agent_directory_service.load_state()
    raw_agent = next(item for item in state["agents"] if item["agentId"] == agent["agentId"])
    raw_agent["toolPolicyId"] = f"tool-{agent['agentId']}"
    state["toolPolicies"][raw_agent["toolPolicyId"]] = agent_directory_service.default_session_agent_tool_policy(raw_agent["toolPolicyId"])
    agent_directory_service.save_state(state)

    repaired = agent_directory_service.repair_agent_directory()
    repaired_agent = next(item for item in repaired["agents"] if item["agentId"] == agent["agentId"])
    policy = repaired["toolPolicies"][repaired_agent["toolPolicyId"]]
    workspace = agent_config_workspace_service.get_agent_config_workspace()
    workspace_agent = next(item for item in workspace["agents"] if item["agentId"] == agent["agentId"])

    assert policy["allowedTools"] == list(agent_directory_service.RESEARCH_SOURCE_ALLOWED_TOOLS)
    assert "apply_patch_tool" not in policy["allowedTools"]
    assert "cli_tool" not in policy["allowedTools"]
    assert "write_file_tool" not in policy["allowedTools"]
    assert policy["networkAccess"] == "controlled"
    assert policy["mutationAccess"] == "restricted"
    assert policy["writeScopes"] == []
    from core.authorization.tool_authorization_service import resolve_enforced_authorization
    from core.web.services.tool_registry_service import get_tool_registry

    decision = resolve_enforced_authorization(
        runtime={"agentId": agent["agentId"], "turnId": "tool-policy-preview:" + agent["agentId"],
                 "agent": repaired_agent, "toolPolicy": policy},
        registry_payload=get_tool_registry(),
    ).decision
    assert "agent_message_tool" in decision.executable_tools
    assert {"write_file_tool", "apply_patch_tool", "cli_tool"}.isdisjoint(decision.executable_tools)
    assert not any(item["code"] == "research_source_tool_policy_too_broad" for item in workspace_agent["health"])


@pytest.mark.parametrize(
    "role_key,primary_mode",
    [
        ("source_finder", "research"),
        ("source_extractor", "research"),
        ("source_relation_mapper", "research"),
        ("source_ingestor", "research"),
        ("knowledge_steward", "general"),
    ],
)
def test_challenge_stage_task_roles_include_context_and_writeback_tools(tmp_path, monkeypatch, role_key, primary_mode):
    _use_tmp_project_root(tmp_path, monkeypatch)
    from tools.Key_Tools import create_llm_facing_tools

    if role_key == "knowledge_steward":
        agent_directory_service.repair_agent_directory()
        agent = agent_directory_service.get_agent(agent_directory_service.KNOWLEDGE_STEWARD_AGENT_ID)
    else:
        agent = agent_directory_service.create_agent_instance(
            display_name=role_key,
            primary_mode=primary_mode,
            role_key=role_key,
            metadata={"fixedRole": True},
        )
        agent_directory_service.repair_agent_directory()

    policy = agent_directory_service.resolve_tool_policy_for_agent(agent["agentId"])
    visibility = agent_directory_service.compute_effective_tool_visibility(
        create_llm_facing_tools(),
        policy=policy,
    )

    assert "source_collection_context_tool" in policy["allowedTools"]
    assert "source_collection_stage_writeback_tool" in policy["allowedTools"]
    assert "source_collection_context_tool" in visibility.visible_tools
    assert "source_collection_stage_writeback_tool" in visibility.visible_tools
    expected_policy = agent_role_tool_profile_service.resolve_role_tool_policy(
        role_key=role_key,
        primary_mode=primary_mode,
        metadata={"systemRole": role_key} if role_key == "knowledge_steward" else None,
        policy_id=policy["policyId"],
    )
    assert expected_policy is not None
    assert policy["preferredTools"] == expected_policy["preferredTools"]
    assert "source_collection_context_tool" in policy["preferredTools"]
    assert "source_collection_stage_writeback_tool" in policy["preferredTools"]
    assert policy["writeScopes"] == expected_policy["writeScopes"]
    assert policy["mutationAccess"] == expected_policy["mutationAccess"]


def test_agent_create_api_rejects_incomplete_onboarding_payload(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(config_service, "get_config_workspace", _fake_config_workspace)

    response = client.post(
        "/api/agents",
        json={
            "displayName": "半成品 Agent",
            "llmBindings": {"dialogue": {"modelId": "model-primary"}},
            "primaryMode": "research",
            "promptTemplateId": "prompt-research-broad",
        },
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "Agent 创建信息不完整" in detail
    assert "角色键" in detail
    assert "人物档案" in detail
    assert "任务档案" in detail
    assert "工具包" in detail


def test_agent_create_api_rejects_blank_display_name(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)

    response = client.post("/api/agents", json={"displayName": "   ", "llmBindings": {"dialogue": {"modelId": "model-primary"}}})

    assert response.status_code == 422
    assert "功能名" in response.json()["detail"]


def test_agent_onboarding_health_clears_after_required_profiles_and_tools(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(config_service, "get_config_workspace", _fake_config_workspace)
    agent = agent_directory_service.create_agent_instance(
        display_name="完整 Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        primary_mode="research",
        role_key="research_full",
        prompt_template_id="prompt-research-broad",
    )

    response = client.patch(
        f"/api/agents/{agent['agentId']}",
        json={
            "personaProfile": {"communicationStyle": "先给结论，再列证据。"},
            "taskProfile": {"mission": "负责研究复核。", "taskTypes": ["research_review"]},
            "toolPolicy": {
                "allowedTools": ["agent_message_tool"],
                "preferredTools": ["agent_message_tool"],
                "writeScopes": ["private"],
            },
        },
    )

    assert response.status_code == 200, response.text
    workspace = agent_config_workspace_service.get_agent_config_workspace()
    created = next(item for item in workspace["agents"] if item["agentId"] == agent["agentId"])
    assert created["metadata"]["onboardingStatus"] == "complete"
    assert created["metadata"]["onboardingMissing"] == []
    assert not any(item["code"] == "agent_onboarding_incomplete" for item in created["health"])
