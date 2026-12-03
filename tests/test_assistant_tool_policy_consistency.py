"""Tests for rescue tool registration and dual toolPolicy copy consistency."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from core.assistant_runtime import native as assistant_native
from core.web.services import agent_directory_service as directory
from core.web.services import tool_catalog
from core.web.services.agent_directory import policies as directory_policies
from tools.Key_Tools import build_key_tools


RESCUE_TOOLS = (
    "personal_assistant_git_tool",
    "personal_assistant_startup_diagnosis_tool",
)


def _registered_key_tool_names() -> set[str]:
    tools = build_key_tools()
    return {str(getattr(tool, "name", "") or "").strip() for tool in tools}


def test_rescue_tools_registered_in_key_tools_and_catalog() -> None:
    registered = _registered_key_tool_names()
    for name in RESCUE_TOOLS:
        assert name in registered, f"{name} missing from Key_Tools"
        assert name in tool_catalog.TOOL_CATALOG, f"{name} missing from TOOL_CATALOG"
        assert name in tool_catalog.EXPLICIT_ALLOW_TOOLS, f"{name} missing from EXPLICIT_ALLOW_TOOLS"

    assert tool_catalog.TOOL_CATALOG["personal_assistant_git_tool"]["permissionTier"] == tool_catalog.HIGH_PERMISSION_TIER
    assert (
        tool_catalog.TOOL_CATALOG["personal_assistant_startup_diagnosis_tool"]["permissionTier"]
        == tool_catalog.LOW_PERMISSION_TIER
    )


def test_project_tool_policy_keeps_registered_rescue_tools_and_guards_unregistered(monkeypatch) -> None:
    monkeypatch.setattr(assistant_native, "_STARTED", True)
    monkeypatch.setattr(assistant_native, "_AGENT_ID", "agent-assistant-1")
    policy = {
        "policyId": "tool-agent-assistant-1",
        "allowedTools": ["personal_assistant_action_tool", *RESCUE_TOOLS],
        "preferredTools": ["personal_assistant_action_tool", *RESCUE_TOOLS],
        "approvalOverrides": {"personal_assistant_git_tool": "on_request"},
    }

    registered = sorted(_registered_key_tool_names())
    projected = assistant_native.project_tool_policy("agent-assistant-1", policy, registered)
    assert projected is policy
    assert set(RESCUE_TOOLS).issubset(projected["allowedTools"])

    subset_projected = assistant_native.project_tool_policy(
        "agent-assistant-1",
        policy,
        ["personal_assistant_action_tool"],
    )
    assert subset_projected["allowedTools"] == ["personal_assistant_action_tool"]
    assert subset_projected["preferredTools"] == ["personal_assistant_action_tool"]
    assert "personal_assistant_git_tool" not in subset_projected["approvalOverrides"]


def test_update_agent_instance_syncs_private_tool_policy_to_top_level(tmp_path: Path, monkeypatch) -> None:
    registry = tmp_path / "agents.json"
    monkeypatch.setattr(directory, "registry_path", lambda: registry)
    directory.invalidate_registry_cache()

    created = directory.create_agent_instance(
        display_name="Assistant Sync Test",
        primary_mode="chat",
        role_key="personal_assistant",
        created_by="user_personal_assistant",
        tool_policy={
            "allowedTools": ["personal_assistant_action_tool"],
            "preferredTools": ["personal_assistant_action_tool"],
            "maxCallsPerTurn": 16,
        },
    )
    agent_id = created["agentId"]
    policy_id = f"tool-{agent_id}"

    directory.update_agent_instance(
        agent_id,
        tool_policy={
            "allowedTools": ["personal_assistant_action_tool", *RESCUE_TOOLS],
            "preferredTools": ["personal_assistant_action_tool", *RESCUE_TOOLS],
            "maxCallsPerTurn": 0,
        },
    )

    state = directory.load_state()
    agent = next(item for item in state["agents"] if item["agentId"] == agent_id)
    embedded = agent["toolPolicy"]
    top_level = state["toolPolicies"][policy_id]

    assert embedded["policyVersion"] == top_level["policyVersion"]
    assert embedded["allowedTools"] == top_level["allowedTools"]
    assert embedded["maxCallsPerTurn"] == top_level["maxCallsPerTurn"] == 0
    assert set(RESCUE_TOOLS).issubset(top_level["allowedTools"])


def test_tool_policy_for_agent_never_falls_back_to_stale_top_level_when_embedded_present() -> None:
    agent_id = "agent-20261026-032056-642068"
    policy_id = f"tool-{agent_id}"
    embedded = directory.normalize_tool_policy(
        {
            "policyVersion": 3,
            "allowedTools": ["personal_assistant_action_tool", *RESCUE_TOOLS],
            "preferredTools": ["personal_assistant_action_tool", *RESCUE_TOOLS],
            "maxCallsPerTurn": 0,
        },
        policy_id,
    )
    stale_top = directory.normalize_tool_policy(
        {
            "policyVersion": 1,
            "allowedTools": ["personal_assistant_action_tool"],
            "preferredTools": ["personal_assistant_action_tool"],
            "maxCallsPerTurn": 16,
        },
        policy_id,
    )
    agent = {
        "agentId": agent_id,
        "toolPolicyId": policy_id,
        "toolPolicy": embedded,
        "metadata": {},
    }
    hydration = SimpleNamespace(tool_policies={policy_id: stale_top})

    effective = directory_policies._tool_policy_for_agent(agent, hydration=hydration)
    assert effective["policyVersion"] == 3
    assert effective["maxCallsPerTurn"] == 0
    assert set(RESCUE_TOOLS).issubset(effective["allowedTools"])


def test_tool_policies_self_heals_stale_private_entry_without_touching_default_or_shared() -> None:
    agent_id = "agent-20261026-032056-642068"
    private_policy_id = f"tool-{agent_id}"
    shared_policy_id = "tool-shared-team"

    state = {
        "toolPolicies": {
            directory.DEFAULT_TOOL_POLICY_ID: directory.normalize_tool_policy(
                {"policyVersion": 1, "allowedTools": ["read_file"], "maxCallsPerTurn": 12},
                directory.DEFAULT_TOOL_POLICY_ID,
            ),
            private_policy_id: directory.normalize_tool_policy(
                {"policyVersion": 1, "allowedTools": ["personal_assistant_action_tool"], "maxCallsPerTurn": 16},
                private_policy_id,
            ),
            shared_policy_id: directory.normalize_tool_policy(
                {"policyVersion": 1, "allowedTools": ["read_file"], "maxCallsPerTurn": 8},
                shared_policy_id,
            ),
        },
        "agents": [
            {
                "agentId": agent_id,
                "toolPolicyId": private_policy_id,
                "toolPolicy": {
                    "policyId": private_policy_id,
                    "policyVersion": 3,
                    "allowedTools": ["personal_assistant_action_tool", *RESCUE_TOOLS],
                    "preferredTools": ["personal_assistant_action_tool", *RESCUE_TOOLS],
                    "maxCallsPerTurn": 0,
                },
            },
            {
                "agentId": "agent-shared-1",
                "toolPolicyId": shared_policy_id,
                "toolPolicy": {
                    "policyId": shared_policy_id,
                    "policyVersion": 5,
                    "allowedTools": ["read_file", "write_file"],
                    "maxCallsPerTurn": 99,
                },
            },
            {
                "agentId": "agent-default-1",
                "toolPolicyId": directory.DEFAULT_TOOL_POLICY_ID,
                "toolPolicy": {
                    "policyId": directory.DEFAULT_TOOL_POLICY_ID,
                    "policyVersion": 4,
                    "allowedTools": ["write_file"],
                    "maxCallsPerTurn": 99,
                },
            },
        ],
    }

    healed = directory_policies._tool_policies(state)
    assert healed[private_policy_id]["policyVersion"] == 3
    assert healed[private_policy_id]["maxCallsPerTurn"] == 0
    assert set(RESCUE_TOOLS).issubset(healed[private_policy_id]["allowedTools"])

    # Default and shared policies must remain untouched.
    assert healed[directory.DEFAULT_TOOL_POLICY_ID]["policyVersion"] == 1
    assert healed[directory.DEFAULT_TOOL_POLICY_ID]["maxCallsPerTurn"] == 12
    assert healed[shared_policy_id]["policyVersion"] == 1
    assert healed[shared_policy_id]["maxCallsPerTurn"] == 8


def test_tool_policies_skips_embedded_normalization_when_versions_match(monkeypatch) -> None:
    agent_id = "agent-steady-1"
    private_policy_id = f"tool-{agent_id}"
    top_entry = {
        "policyId": private_policy_id,
        "policyVersion": 3,
        "allowedTools": ["personal_assistant_action_tool", *RESCUE_TOOLS],
        "preferredTools": ["personal_assistant_action_tool", *RESCUE_TOOLS],
        "maxCallsPerTurn": 0,
    }
    embedded_entry = dict(top_entry)
    state = {
        "toolPolicies": {
            directory.DEFAULT_TOOL_POLICY_ID: {"policyVersion": 1, "allowedTools": ["read_file"]},
            private_policy_id: top_entry,
        },
        "agents": [
            {
                "agentId": agent_id,
                "toolPolicyId": private_policy_id,
                "toolPolicy": embedded_entry,
            }
        ],
    }

    original_normalize = directory.normalize_tool_policy
    calls: list[str] = []

    def counting_normalize(policy: dict, policy_id: str = "") -> dict:
        calls.append(policy_id)
        return original_normalize(policy, policy_id)

    monkeypatch.setattr(directory, "normalize_tool_policy", counting_normalize)

    healed = directory_policies._tool_policies(state)
    # Only the two top-level policies should be normalized; embedded is skipped.
    assert calls.count(private_policy_id) == 1
    assert len(calls) == 2
    assert healed[private_policy_id]["policyVersion"] == 3
