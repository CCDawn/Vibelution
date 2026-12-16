import pytest
import json
import time
from dataclasses import replace

from core.web.services import agent_directory_service
from core.web.services import tool_catalog
from core.web.services import tool_registry_service as registry


@pytest.fixture(autouse=True)
def _isolate_data_home(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path))


def _is_explicitly_allowed_tool(name: str) -> bool:
    return str(name or "").strip() in tool_catalog.explicit_allow_tool_names()


def test_tool_registry_exposes_one_stable_secret_safe_descriptor_per_llm_tool(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    first = registry.get_tool_registry()
    second = registry.get_tool_registry()
    descriptors = {item["name"]: item for item in first["descriptors"]}
    llm_visible_names = {item["name"] for item in first["tools"] if item["llmVisible"]}

    assert first["descriptorSchemaVersion"] == tool_catalog.TOOL_DESCRIPTOR_SCHEMA_VERSION
    assert first["registryVersion"] == tool_catalog.TOOL_REGISTRY_VERSION
    assert first["registryFingerprint"] == second["registryFingerprint"]
    assert len(descriptors) == len(first["descriptors"])
    assert llm_visible_names.issubset(descriptors)
    assert first["counts"]["descriptors"] == len(descriptors)

    grep_descriptor = descriptors["grep_search_tool"]
    assert grep_descriptor["schemaVersion"] == tool_catalog.TOOL_DESCRIPTOR_SCHEMA_VERSION
    assert len(grep_descriptor["schemaHash"]) == 64
    assert grep_descriptor["schemaHash"] == {
        item["name"]: item for item in second["descriptors"]
    }["grep_search_tool"]["schemaHash"]
    assert grep_descriptor["capabilities"] == ["codebase", "read_only", "search"]
    assert grep_descriptor["risk"] == "read"
    assert grep_descriptor["concurrency"] == "safe"
    assert grep_descriptor["scopes"] == ["workspace"]
    assert grep_descriptor["approval"] == "never"
    assert grep_descriptor["availability"] == {"platforms": [], "requiredConfig": []}
    assert "argsSchema" not in grep_descriptor


def test_long_tool_description_is_truncated_with_ellipsis(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    payload = registry.get_tool_registry()
    tools_by_name = {item["name"]: item for item in payload["tools"]}

    assert all(
        len(item["description"]) <= registry.MAX_DESCRIPTION_CHARS
        for item in payload["tools"]
    )
    assert tools_by_name["cli_tool"]["description"].endswith("…")
    assert not tools_by_name["agent_message_tool"]["description"].endswith("…")


def test_exact_chat_room_context_tool_is_registered_but_requires_a_room_runtime_grant(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    payload = registry.get_tool_registry()
    tool = next(
        item for item in payload["tools"] if item["name"] == "read_chat_room_context_refs"
    )
    descriptor = next(
        item
        for item in payload["descriptors"]
        if item["name"] == "read_chat_room_context_refs"
    )

    assert tool["llmVisible"] is True
    assert tool["permissionPolicy"]["requiresExplicitAllow"] is True
    assert descriptor["capabilities"] == [
        "conversation_history",
        "exact_refs",
        "read_only",
        "room_scoped",
    ]
    assert descriptor["risk"] == "read"
    assert "read_chat_room_context_refs" not in (
        agent_directory_service.DEFAULT_SESSION_AGENT_ALLOWED_TOOLS
    )


def test_tool_descriptor_schema_hash_is_order_independent():
    first = tool_catalog.build_tool_descriptor(
        "grep_search_tool",
        args_schema={
            "type": "object",
            "properties": {"path": {"type": "string"}, "limit": {"type": "integer"}},
        },
    )
    second = tool_catalog.build_tool_descriptor(
        "grep_search_tool",
        args_schema={
            "properties": {"limit": {"type": "integer"}, "path": {"type": "string"}},
            "type": "object",
        },
    )

    assert first.schema_hash == second.schema_hash
    assert tool_catalog.registry_descriptor_fingerprint((first,)) == tool_catalog.registry_descriptor_fingerprint((second,))


def test_tool_descriptor_validation_rejects_unknown_duplicate_and_ambiguous_tools():
    descriptor = tool_catalog.build_tool_descriptor("grep_search_tool", args_schema={"type": "object"})
    cli_descriptor = tool_catalog.build_tool_descriptor("cli_tool", args_schema={"type": "object"})

    with pytest.raises(tool_catalog.ToolDescriptorError, match="no catalog metadata"):
        tool_catalog.build_tool_descriptor("unknown_builtin_tool", args_schema={})
    with pytest.raises(tool_catalog.ToolDescriptorError, match="Duplicate canonical tool name"):
        tool_catalog.validate_tool_descriptors((descriptor, descriptor))
    with pytest.raises(tool_catalog.ToolDescriptorError, match="Invalid capability"):
        tool_catalog.validate_tool_descriptors((replace(descriptor, capabilities=("Bad Capability",)),))
    with pytest.raises(tool_catalog.ToolDescriptorError, match="alias collides"):
        tool_catalog.validate_tool_descriptors((replace(descriptor, aliases=("cli_tool",)), cli_descriptor))


def test_terminal_session_tools_have_explicit_high_risk_catalog_descriptors():
    exec_metadata = tool_catalog.metadata_for_tool("exec_command")
    stdin_metadata = tool_catalog.metadata_for_tool("write_stdin")
    operations_bundle = next(
        bundle for bundle in tool_catalog.TOOL_BUNDLE_DEFINITIONS if bundle["bundleId"] == "operations"
    )

    assert exec_metadata["category"] == "task_runtime"
    assert exec_metadata["capabilityTags"] == ["command", "shell", "terminal_session"]
    assert exec_metadata["permissionTier"] == tool_catalog.HIGH_PERMISSION_TIER
    assert stdin_metadata["capabilityTags"] == ["command", "terminal_session", "stdin"]
    assert {"exec_command", "write_stdin"}.issubset(operations_bundle["toolNames"])


def test_tool_registry_rejects_duplicate_active_builtin_names(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    builtins = registry._builtin_tool_items()
    monkeypatch.setattr(registry, "_builtin_tool_items", lambda: [*builtins, dict(builtins[0])])
    monkeypatch.setattr(registry, "_load_generated_tools", lambda: [])

    with pytest.raises(registry.ToolRegistryError, match="Duplicate canonical tool name"):
        registry.get_tool_registry()


def test_tool_registry_lists_builtins_as_protected(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    payload = registry.get_tool_registry()
    explicit_allow_tools = tool_catalog.explicit_allow_tool_names()

    builtin = next(item for item in payload["tools"] if item["name"] == "grep_search_tool")
    safe_builtin = next(item for item in payload["tools"] if item["name"] == "get_git_status_summary_tool")
    image_tool = next(item for item in payload["tools"] if item["name"] == "image2_generate_tool")
    assert builtin["source"] == "built_in"
    assert builtin["deleteAllowed"] is False
    assert builtin["llmVisible"] is True
    assert builtin["category"] == "workspace_read"
    assert builtin["categoryLabel"] == "Workspace read"
    assert "core" in builtin["bundleIds"]
    assert "research" in builtin["bundleIds"]
    assert "coding" in builtin["bundleIds"]
    assert builtin["capabilityTags"] == ["search", "codebase", "read_only"]
    assert builtin["permissionTier"] == "low"
    assert builtin["testPolicy"]["mode"] == "blocked"
    assert safe_builtin["testPolicy"]["mode"] == "safe_builtin_fixture"
    assert safe_builtin["testPolicy"]["argsPreview"] == {"limit": 3}
    assert safe_builtin["permissionPolicy"]["requiresExplicitAllow"] is False
    assert image_tool["category"] == "media_research"
    assert image_tool["permissionTier"] == "high"
    assert "model_cost" in image_tool["riskTags"]
    directory_tool = next(item for item in payload["tools"] if item["name"] == "agent_directory_tool")
    directory_descriptor = next(item for item in payload["descriptors"] if item["name"] == "agent_directory_tool")
    assert directory_descriptor["risk"] == "read"
    assert "session_data_access" in directory_tool["riskTags"]
    assert directory_tool["permissionPolicy"]["requiresExplicitAllow"] is True
    edge_tool = next(item for item in payload["tools"] if item["name"] == "research_communication_edge_proposal_tool")
    assert edge_tool["category"] == "agent_collaboration"
    assert edge_tool["permissionTier"] == "high"
    assert edge_tool["permissionPolicy"]["requiresExplicitAllow"] is _is_explicitly_allowed_tool("research_communication_edge_proposal_tool")
    creation_tool = next(item for item in payload["tools"] if item["name"] == "research_agent_creation_proposal_tool")
    assert creation_tool["category"] == "agent_collaboration"
    assert creation_tool["permissionTier"] == "high"
    assert creation_tool["permissionPolicy"]["requiresExplicitAllow"] is _is_explicitly_allowed_tool("research_agent_creation_proposal_tool")
    apply_tool = next(item for item in payload["tools"] if item["name"] == "research_proposal_apply_tool")
    assert apply_tool["category"] == "agent_collaboration"
    assert apply_tool["permissionTier"] == "high"
    assert apply_tool["permissionPolicy"]["requiresExplicitAllow"] is _is_explicitly_allowed_tool("research_proposal_apply_tool")
    child_tool = next(item for item in payload["tools"] if item["name"] == "create_child_session_tool")
    assert child_tool["category"] == "agent_collaboration"
    assert child_tool["permissionTier"] == "high"
    assert "session_state_write" in child_tool["riskTags"]
    list_child_tool = next(item for item in payload["tools"] if item["name"] == "list_child_sessions_tool")
    assert list_child_tool["category"] == "agent_collaboration"
    assert list_child_tool["permissionTier"] == "medium"
    bundles = {item["bundleId"]: item for item in payload["toolBundles"]}
    assert {
        "core",
        "research",
        "source_collection_stage",
        "challenge_cup_experiment",
        "challenge_cup_iteration",
        "knowledge_steward",
        "coding",
        "collaboration",
    }.issubset(bundles)
    assert "grep_search_tool" in bundles["core"]["toolNames"]
    assert "research_knowledge_query_tool" in bundles["research"]["toolNames"]
    assert "unified_memory_search_tool" in bundles["research"]["toolNames"]
    assert "web_search_tool" not in bundles["research"]["toolNames"]
    assert "knowledge_proposal_tool" not in bundles["research"]["toolNames"]
    assert "knowledge_ingestion_tool" not in bundles["research"]["toolNames"]
    assert "source_collection_stage_writeback_tool" not in bundles["research"]["toolNames"]
    assert "challenge_cup_experiment_writeback_tool" not in bundles["research"]["toolNames"]
    assert "challenge_cup_iteration_writeback_tool" not in bundles["research"]["toolNames"]
    research_search_tools = {
        "batch_web_search_tool",
        "paper_search_tool",
        "project_search_tool",
        "news_search_tool",
        "search_summarize_sources_tool",
    }
    assert research_search_tools.issubset(set(bundles["research"]["toolNames"]))
    assert {
        "source_collection_context_tool",
        "source_collection_stage_writeback_tool",
        "task_list_tool",
        "task_create_tool",
        "task_update_tool",
    }.issubset(set(bundles["source_collection_stage"]["toolNames"]))
    assert bundles["source_collection_stage"]["preferredToolNames"][:4] == [
        "task_list_tool",
        "task_create_tool",
        "task_update_tool",
        "source_collection_context_tool",
    ]
    assert {
        "knowledge_proposal_tool",
        "knowledge_proposal_review_tool",
        "knowledge_ingestion_tool",
        "knowledge_governance_tasks_tool",
    }.issubset(set(bundles["knowledge_steward"]["toolNames"]))
    assert {"batch_web_search_tool", "paper_search_tool", "search_summarize_sources_tool"}.issubset(
        set(bundles["research"]["preferredToolNames"])
    )
    assert "unified_memory_search_tool" in bundles["memory_context"]["toolNames"]
    assert "research_agent_creation_proposal_tool" in bundles["collaboration"]["toolNames"]
    assert "research_communication_edge_proposal_tool" in bundles["collaboration"]["toolNames"]
    assert "research_proposal_apply_tool" in bundles["collaboration"]["toolNames"]
    assert "create_child_session_tool" in bundles["collaboration"]["toolNames"]
    assert "list_child_sessions_tool" in bundles["collaboration"]["toolNames"]
    assert bundles["research"]["explicitAllowToolCount"] == len(
        [name for name in bundles["research"]["toolNames"] if name in explicit_allow_tools]
    )
    assert bundles["collaboration"]["explicitAllowToolCount"] == len(
        [name for name in bundles["collaboration"]["toolNames"] if name in explicit_allow_tools]
    )
    assert bundles["memory_context"]["explicitAllowToolCount"] == len(
        [name for name in bundles["memory_context"]["toolNames"] if name in explicit_allow_tools]
    )
    assert bundles["coding"]["highRiskToolCount"] >= 1
    assert bundles["core"]["label"] == "会话 Agent 基础包"
    assert "conversation_log_inspect_tool" in bundles["core"]["toolNames"]
    log_tool = next(item for item in payload["tools"] if item["name"] == "conversation_log_inspect_tool")
    assert log_tool["category"] == "workspace_read"
    assert log_tool["permissionTier"] == "low"
    assert log_tool["permissionPolicy"]["requiresExplicitAllow"] is False
    assert bundles["research"]["label"] == "科研工具包"
    paper_tool = next(item for item in payload["tools"] if item["name"] == "paper_search_tool")
    assert paper_tool["category"] == "web_research"
    assert paper_tool["permissionTier"] == "high"
    assert "no_quota_api" in paper_tool["capabilityTags"]
    summarize_tool = next(item for item in payload["tools"] if item["name"] == "search_summarize_sources_tool")
    assert summarize_tool["category"] == "web_research"
    assert summarize_tool["permissionTier"] == "low"
    assert summarize_tool["riskTags"] == []
    stage_context_tool = next(item for item in payload["tools"] if item["name"] == "source_collection_context_tool")
    assert stage_context_tool["source"] == "built_in"
    assert stage_context_tool["category"] == "media_research"
    assert "no_quota_api" in stage_context_tool["capabilityTags"]
    assert stage_context_tool["permissionTier"] == "medium"
    context_args = stage_context_tool["argsSchema"]["properties"]
    assert {"record_offset", "record_limit", "candidate_offset", "candidate_limit", "context_mode"}.issubset(context_args)
    assert context_args["context_mode"]["default"] == "compact"
    assert set(context_args["context_mode"]["enum"]) == {
        "compact",
        "full",
        "minimal",
        "evidence",
        "retry_missing",
        "retry_evidence",
    }
    stage_writeback_tool = next(item for item in payload["tools"] if item["name"] == "source_collection_stage_writeback_tool")
    assert stage_writeback_tool["source"] == "built_in"
    assert stage_writeback_tool["category"] == "media_research"
    assert stage_writeback_tool["permissionTier"] == "high"
    experiment_context_tool = next(item for item in payload["tools"] if item["name"] == "challenge_cup_experiment_context_tool")
    assert experiment_context_tool["category"] == "media_research"
    assert experiment_context_tool["permissionTier"] == "medium"
    experiment_writeback_tool = next(item for item in payload["tools"] if item["name"] == "challenge_cup_experiment_writeback_tool")
    assert experiment_writeback_tool["category"] == "media_research"
    assert experiment_writeback_tool["permissionTier"] == "high"
    iteration_context_tool = next(item for item in payload["tools"] if item["name"] == "challenge_cup_iteration_context_tool")
    assert iteration_context_tool["permissionTier"] == "medium"
    versioning_writeback_tool = next(item for item in payload["tools"] if item["name"] == "challenge_cup_versioning_writeback_tool")
    assert versioning_writeback_tool["permissionTier"] == "high"
    assert {
        "challenge_cup_experiment_context_tool",
        "challenge_cup_experiment_writeback_tool",
    }.issubset(set(bundles["challenge_cup_experiment"]["toolNames"]))
    assert {
        "challenge_cup_iteration_context_tool",
        "challenge_cup_iteration_writeback_tool",
        "challenge_cup_versioning_context_tool",
        "challenge_cup_versioning_writeback_tool",
    }.issubset(set(bundles["challenge_cup_iteration"]["toolNames"]))


def test_builtin_memberships_use_one_catalog_pass(monkeypatch):
    calls = []

    def catalog(**kwargs):
        calls.append(tool_catalog.list_tool_bundles(**kwargs))
        return calls[-1]

    monkeypatch.setattr(registry, "list_tool_bundles", catalog)
    tools = registry._builtin_tool_items()
    assert len(calls) == 1
    assert len(tools) > 1
    for tool in tools:
        assert tool["bundleIds"] == [
            bundle["bundleId"] for bundle in calls[0] if tool["name"] in bundle["toolNames"]
        ]


def test_tool_registry_exposes_tool_bundle_membership_without_duplicating_generated_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    created = registry.create_generated_tool(
        {
            "name": "custom_probe_tool",
            "description": "Custom probe tool that is not assigned to a built-in package.",
            "argsSchema": {"type": "object", "properties": {}},
        }
    )
    payload = registry.get_tool_registry()

    read_file = next(item for item in payload["tools"] if item["name"] == "read_file_tool")
    generated = next(item for item in payload["tools"] if item["name"] == created["name"])

    assert read_file["source"] == "built_in"
    assert read_file["bundleIds"] == ["coding"]
    assert generated["bundleIds"] == []


def test_tool_registry_lists_unified_memory_search_tool_as_agent_facing(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    payload = registry.get_tool_registry()
    bundles = {item["bundleId"]: item for item in payload["toolBundles"]}

    tool = next(item for item in payload["tools"] if item["name"] == "research_knowledge_query_tool")
    assert tool["source"] == "built_in"
    assert tool["llmVisible"] is True
    assert tool["permissionPolicy"]["requiresExplicitAllow"] is _is_explicitly_allowed_tool("research_knowledge_query_tool")

    names = {item["name"] for item in payload["tools"]}
    assert "knowledge_query_tool" not in names
    assert "knowledge_rag_retrieve_tool" not in names
    assert "unified_knowledge_search_tool" not in names
    unified_tool = next(item for item in payload["tools"] if item["name"] == "unified_memory_search_tool")
    assert unified_tool["source"] == "built_in"
    assert unified_tool["llmVisible"] is True
    assert unified_tool["category"] == "memory_context"
    assert "unified_search" in unified_tool["capabilityTags"]
    assert "rag_retrieval" in unified_tool["capabilityTags"]
    assert unified_tool["permissionPolicy"]["requiresExplicitAllow"] is _is_explicitly_allowed_tool("unified_memory_search_tool")
    assert unified_tool["permissionTier"] == "high"
    assert unified_tool["permissionPolicy"]["requiresExplicitAllow"] is True
    properties = unified_tool["argsSchema"]["properties"]
    assert "include_user_content" in properties
    assert properties["include_user_content"]["default"] is False
    assert "user_content_space_ids" in properties
    assert properties["user_content_space_ids"]["default"] == ""

    private_search = next(item for item in payload["tools"] if item["name"] == "search_agent_private_memory_tool")
    private_descriptor = next(item for item in payload["descriptors"] if item["name"] == "search_agent_private_memory_tool")
    private_properties = private_search["argsSchema"]["properties"]
    assert private_search["llmVisible"] is True
    assert private_search["permissionTier"] == "low"
    assert private_search["permissionPolicy"]["requiresExplicitAllow"] is False
    assert private_descriptor["risk"] == "read"
    assert private_descriptor["approval"] == "never"
    assert set(private_properties) == {"query", "query_mode", "limit", "max_context_chars"}
    assert agent_directory_service.DEFAULT_SESSION_AGENT_ALLOWED_TOOLS.count("search_agent_private_memory_tool") == 1
    assert "search_agent_private_memory_tool" in bundles["memory_context"]["toolNames"]

    attachment_stage = next(item for item in payload["tools"] if item["name"] == "knowledge_stage_session_attachment_tool")
    attachment_descriptor = next(item for item in payload["descriptors"] if item["name"] == "knowledge_stage_session_attachment_tool")
    assert attachment_stage["llmVisible"] is True
    assert attachment_stage["permissionTier"] == "high"
    assert attachment_stage["permissionPolicy"]["requiresExplicitAllow"] is True
    assert attachment_descriptor["risk"] == "write"
    assert attachment_descriptor["approval"] == "on_request"
    assert set(attachment_stage["argsSchema"]["properties"]) == {"attachment_id", "team_id", "title", "summary"}
    assert "knowledge_stage_session_attachment_tool" in agent_directory_service.DEFAULT_SESSION_AGENT_ALLOWED_TOOLS
    assert "knowledge_stage_session_attachment_tool" in bundles["memory_context"]["toolNames"]

    proposal_review = next(item for item in payload["tools"] if item["name"] == "knowledge_proposal_review_tool")
    review_descriptor = next(item for item in payload["descriptors"] if item["name"] == "knowledge_proposal_review_tool")
    assert proposal_review["permissionTier"] == "high"
    assert proposal_review["permissionPolicy"]["requiresExplicitAllow"] is True
    assert review_descriptor["risk"] == "write"
    assert review_descriptor["approval"] == "on_request"
    assert "knowledge_proposal_review_tool" in bundles["knowledge_steward"]["toolNames"]
    assert "knowledge_proposal_review_tool" not in agent_directory_service.DEFAULT_SESSION_AGENT_ALLOWED_TOOLS


def test_tool_registry_marks_web_search_not_llm_visible_when_autoglm_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    monkeypatch.setattr(
        "tools.Key_Tools._is_autoglm_search_tool_available",
        lambda: False,
    )
    monkeypatch.setattr(
        "tools.web_search_tool.autoglm_search_tool_availability",
        lambda: {
            "available": False,
            "dependency": "autoglm_token_service",
            "stage": "token_fetch",
            "status": "unavailable",
            "tokenUrl": "http://127.0.0.1:53699/get_token",
            "searchApiCalled": False,
            "blockReason": "AutoGLM token 服务不可用，web_search_tool 已临时禁用。",
        },
        raising=False,
    )

    payload = registry.get_tool_registry()

    web_search = next(item for item in payload["tools"] if item["name"] == "web_search_tool")
    batch_search = next(item for item in payload["tools"] if item["name"] == "batch_web_search_tool")
    assert web_search["llmVisible"] is False
    assert web_search["dependencyStatus"]["available"] is False
    assert "临时禁用" in web_search["blockReason"]
    assert web_search["agentScopes"]["subagent_default"]["visible"] is False
    assert batch_search["llmVisible"] is True


def test_tool_registry_exposes_agent_scoped_tool_views(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    payload = registry.get_tool_registry()

    scopes = {scope["id"]: scope for scope in payload["agentScopes"]}
    assert {"main_agent", "subagent_default", "subagent_explorer", "subagent_worker"}.issubset(scopes)
    assert scopes["subagent_explorer"]["isSubagent"] is True
    assert scopes["subagent_explorer"]["mode"] == "readonly"

    grep_tool = next(item for item in payload["tools"] if item["name"] == "grep_search_tool")
    apply_tool = next(item for item in payload["tools"] if item["name"] == "apply_diff_edit_tool")
    spawn_tool_names = {item["name"] for item in payload["tools"]}

    assert "spawn_agent_tool" not in spawn_tool_names
    assert grep_tool["agentScopes"]["subagent_explorer"]["visible"] is True
    assert grep_tool["agentScopes"]["subagent_explorer"]["callable"] is True
    assert apply_tool["agentScopes"]["subagent_explorer"]["visible"] is True
    assert apply_tool["agentScopes"]["subagent_explorer"]["callable"] is False
    assert "只读" in apply_tool["agentScopes"]["subagent_explorer"]["blockReason"] or "read-only" in apply_tool["agentScopes"]["subagent_explorer"]["blockReason"]
    assert scopes["subagent_explorer"]["counts"]["visible"] > 0
    assert scopes["subagent_explorer"]["counts"]["blocked"] > 0


def test_generated_tool_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    created = registry.create_generated_tool(
        {
            "name": "summarize_notes_tool",
            "description": "Summarize a short note payload for later controlled runtime integration.",
            "argsSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                },
                "required": ["text"],
            },
        }
    )
    enabled = registry.set_generated_tool_enabled("summarize_notes_tool", True)
    deleted = registry.delete_generated_tool("summarize_notes_tool")

    assert created["source"] == "generated"
    assert created["category"] == "custom_generated"
    assert created["permissionTier"] == "generated"
    assert created["riskTags"] == ["custom_tool"]
    assert created["validated"] is True
    assert created["enabled"] is False
    assert created["llmVisible"] is False
    assert enabled["enabled"] is True
    assert enabled["runtimeActive"] is False
    assert deleted["deleted"] is True
    assert registry.get_tool_registry()["counts"]["generated"] == 0


def test_generated_tool_cannot_override_builtin(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    with pytest.raises(registry.ToolRegistryConflictError):
        registry.create_generated_tool(
            {
                "name": "grep_search_tool",
                "description": "Attempt to replace the built-in search tool.",
                "argsSchema": {"type": "object", "properties": {}},
            }
        )


def test_delete_tool_blocks_builtin(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    with pytest.raises(registry.ToolRegistryPermissionError):
        registry.delete_tool("grep_search_tool")


def test_generated_tool_rejects_unsafe_schema_keyword(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    with pytest.raises(registry.ToolRegistryError):
        registry.create_generated_tool(
            {
                "name": "unsafe_schema_tool",
                "description": "Contains a schema keyword that is intentionally unsupported.",
                "argsSchema": {
                    "type": "object",
                    "properties": {},
                    "$ref": "#/definitions/hidden",
                },
            }
        )


def test_generated_tool_manifest_test_does_not_execute_code(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    registry.create_generated_tool(
        {
            "name": "manifest_probe_tool",
            "description": "Probe the generated tool manifest test path.",
            "argsSchema": {"type": "object", "properties": {}},
            "responseTemplate": "manifest probe response",
        }
    )

    result = registry.test_tool("manifest_probe_tool", args={"value": "x"})

    assert result["status"] == "succeeded"
    assert result["called"] is True
    assert result["source"] == "generated"
    assert result["resultPreview"] == "manifest probe response"
    assert result["argsUsed"] == {"value": "x"}
    assert result["testPolicy"]["mode"] == "generated_manifest_simulation"
    assert result["testPolicy"]["runtimeCall"] is False
    assert result["agentCompatibility"]["status"] == "succeeded"
    assert result["agentCompatibility"]["toolCall"]["name"] == "manifest_probe_tool"
    assert result["agentCompatibility"]["argsParsed"] == {"value": "x"}
    assert result["agentCompatibility"]["messageType"] == "tool"


def test_generated_tool_manifest_test_flags_failure_result_text(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    registry.create_generated_tool(
        {
            "name": "manifest_fail_tool",
            "description": "Generate a manifest whose template indicates failure.",
            "argsSchema": {"type": "object", "properties": {}},
            "responseTemplate": json.dumps({"status": "failed", "message": "template says failed"}),
        }
    )

    result = registry.test_tool("manifest_fail_tool")

    assert result["status"] == "failed"
    assert result["called"] is True
    assert result["callable"] is False
    assert result["resultPreview"] == '{"status": "failed", "message": "template says failed"}'
    assert result["agentCompatibility"]["status"] == "failed"
    assert result["agentCompatibility"]["callable"] is False


def test_generated_tool_agent_compatibility_rejects_missing_required_arg(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    registry.create_generated_tool(
        {
            "name": "requires_text_tool",
            "description": "Requires text so agent-call compatibility can catch invalid args.",
            "argsSchema": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
            "responseTemplate": "ok",
        }
    )

    result = registry.test_tool("requires_text_tool", args={})

    assert result["status"] == "failed"
    assert result["called"] is False
    assert result["agentCompatibility"]["status"] == "failed"
    assert result["agentCompatibility"]["callable"] is False
    assert "text" in result["agentCompatibility"]["message"]


def test_builtin_tool_test_blocks_non_allowlisted_tool(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    result = registry.test_tool("grep_search_tool")

    assert result["status"] == "blocked"
    assert result["called"] is False
    assert result["callable"] is False
    assert result["testPolicy"]["mode"] == "blocked"
    assert result["agentCompatibility"]["status"] == "blocked"
    assert result["agentCompatibility"]["callable"] is False


def test_subagent_scope_test_blocks_readonly_mutating_tool(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    result = registry.test_tool("apply_diff_edit_tool", agent_scope="subagent_explorer")

    assert result["status"] == "blocked"
    assert result["called"] is False
    assert result["agentScope"]["id"] == "subagent_explorer"
    assert result["agentCompatibility"]["status"] == "blocked"
    assert result["agentCompatibility"]["callable"] is False
    assert "只读" in result["message"] or "read-only" in result["message"]


def test_builtin_tool_test_runs_allowlisted_tool(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    result = registry.test_tool("get_current_goal_tool")

    assert result["status"] in {"succeeded", "failed"}
    assert result["called"] is True
    assert result["callable"] is True
    assert result["source"] == "built_in"
    assert result["testPolicy"]["mode"] == "safe_builtin_fixture"
    assert result["testPolicy"]["runtimeCall"] is True
    assert result["agentCompatibility"]["status"] in {"succeeded", "failed"}
    assert result["agentCompatibility"]["toolCall"]["name"] == "get_current_goal_tool"


@pytest.mark.parametrize("status", ["blocked", "policy_blocked", "failed", "failure", "fail", "cancelled", "no_result", "timed_out"])
def test_builtin_tool_test_marks_structured_failure_status_as_failed(tmp_path, monkeypatch, status):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    monkeypatch.setattr(
        "core.infrastructure.tool_executor.ToolExecutor.execute",
        lambda self, tool_name, tool_args: (json.dumps({"status": status}), None),
    )

    result = registry.test_tool("get_current_goal_tool")

    assert result["status"] == "failed"
    assert json.loads(result["resultPreview"])["status"] == status
    assert result["called"] is True
    assert result["agentCompatibility"]["status"] in {"succeeded", "failed"}


@pytest.mark.parametrize("status", ["submitted", "in_progress"])
def test_builtin_tool_test_passes_through_accepted_pending_status(tmp_path, monkeypatch, status):
    # Accepted/pending statuses are deliberate non-failures (see
    # ACCEPTED_PENDING_STATUSES): flagging them as tool failures induces
    # upstream retries and duplicate submissions of async receipts.
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    monkeypatch.setattr(
        "core.infrastructure.tool_executor.ToolExecutor.execute",
        lambda self, tool_name, tool_args: (json.dumps({"status": status}), None),
    )

    result = registry.test_tool("get_current_goal_tool")

    assert result["status"] != "failed"
    assert json.loads(result["resultPreview"])["status"] == status
    assert result["called"] is True


@pytest.mark.parametrize(
    "result,status,semantic_status",
    [
        ({"status": "fail"}, "failed", "failed"),
        ({"status": "blocked"}, "failed", "blocked"),
        ({"status": "policy_blocked"}, "failed", "policy_blocked"),
        ({"status": "error"}, "failed", "failed"),
        ({"ok": False}, "failed", "failed"),
        ({"status": "succeeded"}, "succeeded", "succeeded"),
        ({"status": "success"}, "succeeded", "succeeded"),
        (None, "failed", "failed"),
        ("[错误] binary failure".encode("utf-8"), "failed", "failed"),
        (b"done", "succeeded", "succeeded"),
    ],
)
def test_builtin_tool_test_marks_structured_result_object_as_failure_when_applicable(tmp_path, monkeypatch, result, status, semantic_status):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    monkeypatch.setattr(
        "core.infrastructure.tool_executor.ToolExecutor.execute",
        lambda self, tool_name, tool_args: (result, None),
    )

    tested = registry.test_tool("get_current_goal_tool")

    assert tested["status"] == status
    assert tested["resultFacts"]["semanticStatus"] == semantic_status
    assert tested["agentCompatibility"]["resultFacts"]["semanticStatus"] == status
    assert tested["called"] is True
    if isinstance(result, (bytes, bytearray)):
        assert tested["resultPreview"].startswith("[错误]") if status == "failed" else tested["resultPreview"] == "done"
    if status == "failed":
        assert tested["agentCompatibility"]["status"] in {"failed", "timeout"}
    else:
        assert tested["agentCompatibility"]["status"] == "succeeded"


def test_builtin_tool_test_uses_fixed_args_for_allowlisted_tool(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    captured = {}

    def fake_execute(self, tool_name, tool_args):
        captured["tool_name"] = tool_name
        captured["tool_args"] = dict(tool_args)
        return ("ok", None)

    monkeypatch.setattr("core.infrastructure.tool_executor.ToolExecutor.execute", fake_execute)

    result = registry.test_tool("get_git_status_summary_tool", args={"limit": 999})

    assert result["status"] == "succeeded"
    assert result["called"] is True
    assert result["argsUsed"] == {"limit": 3}
    assert captured == {
        "tool_name": "get_git_status_summary_tool",
        "tool_args": {"limit": 3},
    }


def test_tool_test_respects_selected_agent_tool_policy_blocks(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "record_runtime_scene_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(registry, "_record_registry_event", lambda *args, **kwargs: None)
    agent = agent_directory_service.create_agent_instance(
        display_name="Blocked Tool Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
    )
    agent_directory_service.update_agent_instance(
        agent["agentId"],
        tool_policy={"blockedTools": ["get_current_goal_tool"]},
    )

    executed = {"called": False}

    def fail_execute(self, tool_name, tool_args):
        executed["called"] = True
        return ("ran despite blocked policy", None)

    monkeypatch.setattr("core.infrastructure.tool_executor.ToolExecutor.execute", fail_execute)

    result = registry.test_tool("get_current_goal_tool", agent_id=agent["agentId"])

    assert result["status"] == "blocked"
    assert result["called"] is False
    assert result["callable"] is False
    assert result["agent"]["agentId"] == agent["agentId"]
    assert result["agentCompatibility"]["status"] == "blocked"
    assert "ToolPolicy" in result["message"]
    assert result["resultPreview"] == ""
    assert executed["called"] is False


def test_tool_test_runs_safe_builtin_inside_selected_agent_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "record_runtime_scene_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(registry, "_record_registry_event", lambda *args, **kwargs: None)
    agent = agent_directory_service.create_agent_instance(
        display_name="Allowed Tool Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
    )
    agent_directory_service.update_agent_instance(
        agent["agentId"],
        tool_policy={"allowedTools": ["get_current_goal_tool"]},
    )
    captured = {}

    def fake_execute(self, tool_name, tool_args):
        captured["tool_name"] = tool_name
        captured["tool_args"] = dict(tool_args)
        captured["agent_id"] = agent_directory_service.current_agent_runtime().get("agentId")
        return ("ok", None)

    monkeypatch.setattr("core.infrastructure.tool_executor.ToolExecutor.execute", fake_execute)

    result = registry.test_tool("get_current_goal_tool", agent_id=agent["agentId"])

    assert result["status"] == "succeeded"
    assert result["called"] is True
    assert result["agent"]["agentId"] == agent["agentId"]
    assert result["agentCompatibility"]["status"] == "succeeded"
    assert captured == {
        "tool_name": "get_current_goal_tool",
        "tool_args": {},
        "agent_id": agent["agentId"],
    }


def test_project_operation_tools_have_governed_registry_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")

    payload = registry.get_tool_registry()
    descriptors = {item["name"]: item for item in payload["descriptors"]}
    bundles = {item["bundleId"]: item for item in payload["toolBundles"]}
    project_operation_tools = (
        "agent_create_tool",
        "agent_update_tool",
        "agent_archive_tool",
        "agent_reset_tool",
        "session_create_tool",
        "session_update_tool",
        "session_stop_tool",
        "session_delete_tool",
        "agent_inbox_list_tool",
        "agent_message_consume_tool",
        "agent_messages_consume_all_tool",
        "knowledge_base_acl_grant_tool",
    )

    for tool_name in project_operation_tools:
        item = next(entry for entry in payload["tools"] if entry["name"] == tool_name)
        descriptor = descriptors[tool_name]
        assert tool_name in bundles["collaboration"]["toolNames"]
        if tool_name == "agent_inbox_list_tool":
            assert item["category"] == "agent_collaboration"
            assert item["permissionTier"] == "medium"
            assert descriptor["risk"] == "read"
            assert descriptor["approval"] == "never"
            assert descriptor["concurrency"] == "safe"
        elif tool_name in {"agent_archive_tool", "agent_reset_tool", "session_delete_tool"}:
            assert item["category"] == "agent_collaboration"
            assert item["permissionTier"] == "high"
            assert descriptor["risk"] == "destructive"
            assert descriptor["approval"] == "always"
            assert descriptor["concurrency"] == "serialized"
        else:
            expected_category = "memory_context" if tool_name == "knowledge_base_acl_grant_tool" else "agent_collaboration"
            assert item["category"] == expected_category
            assert item["permissionTier"] == "high"
            assert descriptor["risk"] == "write"
            assert descriptor["approval"] == "on_request"
            assert descriptor["concurrency"] == "serialized"


@pytest.mark.slow
def test_builtin_tool_test_times_out_without_waiting_for_slow_tool(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    monkeypatch.setattr(registry, "TOOL_TEST_TIMEOUT_SECONDS", 0.05)

    def slow_execute(self, tool_name, tool_args):
        time.sleep(0.25)
        return ("late", None)

    monkeypatch.setattr("core.infrastructure.tool_executor.ToolExecutor.execute", slow_execute)

    result = registry.test_tool("get_current_goal_tool")

    assert result["status"] == "timeout"
    assert result["called"] is False
    assert result["callable"] is False
    assert result["timeout"]["timedOut"] is True
    assert result["timeout"]["durationMs"] < 250
    assert result["agentCompatibility"]["status"] == "timeout"
    assert result["resultFacts"]["semanticStatus"] == "timeout"
    assert result["resultFacts"]["timedOut"] is True
    assert result["agentCompatibility"]["resultFacts"]["semanticStatus"] == "timeout"


# ---------------------------------------------------------------------------
# TTFT 批五任务 C：registry 内容签名缓存矩阵（命中/失效/等价）。
# ---------------------------------------------------------------------------


def _reset_registry_cache_state():
    registry.invalidate_tool_registry_cache()
    for attribute in ("durationMs", "cacheHit", "recordedAtMonotonic"):
        try:
            delattr(registry._REGISTRY_TIMING, attribute)
        except AttributeError:
            pass


def _last_registry_cache_hit() -> bool:
    timing = registry.last_tool_registry_timing()
    assert timing is not None
    return bool(timing["toolRegistryCacheHit"])


def _pin_dependency_probes(monkeypatch, *, available: bool = True):
    """固定依赖探测返回值，隔离 autoglm 后台异步刷新对 registry 内容的翻转。

    autoglm 探针首次调用会启动后台刷新线程，几秒后 status 从 "checking"
    翻到真实值；registry 内容（dependencyStatus 字符串）随之异步变化，
    会让跨重建的 payload 等价断言在刷新恰好落进测试窗口时随机失败。
    """

    import tools.financial_report_tools as financial_report_tools
    import tools.web_search_tool as web_search_tool

    monkeypatch.setattr(
        web_search_tool,
        "autoglm_search_tool_availability",
        lambda **kwargs: {
            "available": available,
            "dependency": "autoglm_token_service",
            "stage": "token_fetch",
            "status": "available" if available else "unavailable",
            "availabilityProvisional": False,
        },
    )
    monkeypatch.setattr(
        financial_report_tools,
        "financial_report_availability",
        lambda **kwargs: {
            "available": False,
            "status": "not_configured",
            "blockReason": "financial report probe pinned for test",
        },
    )


def test_tool_registry_signature_cache_hit_is_equivalent_and_independent(tmp_path, monkeypatch):
    _pin_dependency_probes(monkeypatch)
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    _reset_registry_cache_state()

    first = registry.get_tool_registry()
    assert _last_registry_cache_hit() is False
    second = registry.get_tool_registry()
    assert _last_registry_cache_hit() is True
    # 等价性硬门：缓存命中与全量重建的 registry 内容完全一致。
    assert second == first

    # 命中返回独立对象：调用方突变不污染缓存。
    second["tools"][0]["name"] = "mutated_tool_name"
    third = registry.get_tool_registry()
    assert third == first

    # 显式失效入口：下一次调用重建。
    registry.invalidate_tool_registry_cache()
    rebuilt = registry.get_tool_registry()
    assert _last_registry_cache_hit() is False
    assert rebuilt == first


def test_tool_registry_signature_cache_invalidates_on_generated_tools_file_change(tmp_path, monkeypatch):
    _pin_dependency_probes(monkeypatch)
    generated_path = tmp_path / "generated_tools.json"
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", generated_path)
    _reset_registry_cache_state()

    generated_path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "updatedAt": "2026-07-14T00:00:00Z",
                "tools": [
                    {
                        "id": "cache_probe_tool",
                        "name": "cache_probe_tool",
                        "description": "cache probe",
                        "argsSchema": {"type": "object", "properties": {}},
                        "responseTemplate": "probe",
                        "source": "generated",
                        "status": "validated",
                        "enabled": True,
                        "validated": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    first = registry.get_tool_registry()
    assert _last_registry_cache_hit() is False
    assert any(item["name"] == "cache_probe_tool" for item in first["tools"])
    again = registry.get_tool_registry()
    assert _last_registry_cache_hit() is True

    # 外部改写（绕过 _save_generated_tools 的显式失效）也要被 stat 签名兜住。
    later = time.time() + 5
    import os

    os.utime(generated_path, (later, later))
    generated_path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "updatedAt": "2026-07-14T00:01:00Z",
                "tools": [
                    {
                        "id": "cache_probe_two_tool",
                        "name": "cache_probe_two_tool",
                        "description": "cache probe two",
                        "argsSchema": {"type": "object", "properties": {}},
                        "responseTemplate": "probe",
                        "source": "generated",
                        "status": "validated",
                        "enabled": True,
                        "validated": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    after_change = registry.get_tool_registry()
    assert _last_registry_cache_hit() is False
    assert any(item["name"] == "cache_probe_two_tool" for item in after_change["tools"])
    assert not any(item["name"] == "cache_probe_tool" for item in after_change["tools"])


def test_tool_registry_signature_cache_invalidates_when_content_entry_is_patched(tmp_path, monkeypatch):
    _pin_dependency_probes(monkeypatch)
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    _reset_registry_cache_state()

    baseline = registry.get_tool_registry()
    assert _last_registry_cache_hit() is False
    assert registry.get_tool_registry() is not None
    assert _last_registry_cache_hit() is True

    # 测试 monkeypatch 场景：内容入口函数被替换后签名必须变化并触发重建。
    original_loader = registry._load_generated_tools
    extra_record = {
        "id": "patched_probe_tool",
        "name": "patched_probe_tool",
        "description": "patched probe",
        "argsSchema": {"type": "object", "properties": {}},
        "responseTemplate": "probe",
        "source": "generated",
        "status": "validated",
        "enabled": True,
        "validated": True,
    }
    try:
        registry._load_generated_tools = lambda: [dict(extra_record)]
        patched = registry.get_tool_registry()
        assert _last_registry_cache_hit() is False
        assert any(item["name"] == "patched_probe_tool" for item in patched["tools"])
    finally:
        registry._load_generated_tools = original_loader

    # 还原后内容回到基线。
    restored = registry.get_tool_registry()
    assert restored == baseline


def test_tool_registry_signature_cache_invalidates_on_availability_probe_change(tmp_path, monkeypatch):
    _pin_dependency_probes(monkeypatch)
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    _reset_registry_cache_state()

    before = registry.get_tool_registry()
    before_web_search = next(item for item in before["tools"] if item["name"] == "web_search_tool")

    monkeypatch.setattr(
        "tools.web_search_tool.autoglm_search_tool_availability",
        lambda **kwargs: {
            "available": False,
            "dependency": "autoglm_token_service",
            "status": "unavailable",
            "blockReason": "probe patched",
        },
    )
    after = registry.get_tool_registry()
    assert _last_registry_cache_hit() is False
    after_web_search = next(item for item in after["tools"] if item["name"] == "web_search_tool")
    # 探测翻转为不可用后 registry 必须反映：llmVisible 关闭且带 blockReason。
    assert after_web_search["llmVisible"] is False
    assert after_web_search["blockReason"] == "probe patched"
    if before_web_search["llmVisible"]:
        assert after_web_search != before_web_search


def test_peek_cached_tool_registry_returns_signature_validated_shared_payload(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    _reset_registry_cache_state()

    assert registry.peek_cached_tool_registry() is None
    built = registry.get_tool_registry()
    peeked = registry.peek_cached_tool_registry()
    assert isinstance(peeked, dict)
    assert peeked == built

    registry.invalidate_tool_registry_cache()
    assert registry.peek_cached_tool_registry() is None


def test_tool_registry_signature_ignores_probe_status_string_but_not_availability_flip(
    tmp_path, monkeypatch
):
    """探针 status 字符串抖动（checking↔available）不再触发重建；布尔翻转仍触发。"""

    import tools.financial_report_tools as financial_report_tools
    import tools.web_search_tool as web_search_tool

    monkeypatch.setattr(
        financial_report_tools,
        "financial_report_availability",
        lambda **kwargs: {"available": False, "status": "not_configured", "blockReason": "pinned"},
    )
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    _reset_registry_cache_state()

    state = {"available": True, "status": "checking"}

    def fake_availability(*, force: bool = False):
        return dict(state)

    monkeypatch.setattr(web_search_tool, "autoglm_search_tool_availability", fake_availability)

    registry.get_tool_registry()
    assert _last_registry_cache_hit() is False

    # 诊断字符串在 "checking" ↔ "available" 间抖动，available 不变：必须命中。
    state["status"] = "available"
    assert registry.get_tool_registry() is not None
    assert _last_registry_cache_hit() is True
    state["status"] = "checking"
    assert registry.get_tool_registry() is not None
    assert _last_registry_cache_hit() is True

    # 行为面翻转（available False）必须立即失效重建。
    state["available"] = False
    rebuilt = registry.get_tool_registry()
    assert _last_registry_cache_hit() is False
    web_items = [item for item in rebuilt["tools"] if item.get("name") == "web_search_tool"]
    for item in web_items:
        assert item.get("llmVisible") is False


def test_every_registered_builtin_tool_has_catalog_metadata(tmp_path, monkeypatch):
    """Key_Tools 注册的每个内置工具都必须有 TOOL_CATALOG 元数据。

    回归背景（2026-11-12）：新增内置工具只注册进 Key_Tools 而漏登记
    TOOL_CATALOG 时，注册表构建整体抛 ToolRegistryError，工具授权层
    静默降级为零工具，会话 Agent 变成"只能说一句话就停"。该测试把
    「注册清单 ⊆ 目录清单」钉成机器门。
    """
    monkeypatch.setattr(registry, "GENERATED_TOOLS_PATH", tmp_path / "generated_tools.json")
    from tools.Key_Tools import _build_key_tools

    payload = registry.get_tool_registry()
    registered = {str(getattr(tool, "name", "") or "").strip() for tool in _build_key_tools()}
    registered.discard("")
    catalog_names = set(tool_catalog.TOOL_CATALOG)

    missing = sorted(registered - catalog_names)
    assert not missing, f"Key_Tools 已注册但 TOOL_CATALOG 缺少登记: {missing}"
    assert "consolidate_agent_memory_tool" in catalog_names
    assert "consolidate_agent_memory_tool" in registered
