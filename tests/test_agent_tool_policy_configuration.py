from __future__ import annotations

import pytest

from core.web.services import agent_directory_service, tool_policy_configuration_service
from tests.test_agent_config_workspace_service import (
    _mark_config_agent_instances_present,
    _use_tmp_project_root,
    client,
)


def _registry_payload(tool_names: list[str] | None = None):
    defaults = {
        "cli_tool": {
            "enabled": True,
            "runtimeActive": True,
            "llmVisible": True,
            "status": "validated",
            "permissionPolicy": {"requiresExplicitAllow": False},
            "descriptor": {"capabilities": ["command"], "risk": "read", "approval": "never"},
        },
        "dangerous_tool": {
            "enabled": True,
            "runtimeActive": True,
            "llmVisible": True,
            "status": "validated",
            "permissionPolicy": {"requiresExplicitAllow": True},
            "descriptor": {"capabilities": ["write"], "risk": "write", "approval": "on_request"},
        },
        "exec_command": {
            "enabled": True,
            "runtimeActive": True,
            "llmVisible": True,
            "status": "validated",
            "permissionPolicy": {"requiresExplicitAllow": False},
            "descriptor": {"capabilities": ["command"], "risk": "execute", "approval": "on_request"},
        },
        "offline_tool": {
            "enabled": True,
            "runtimeActive": False,
            "llmVisible": False,
            "status": "validated",
            "permissionPolicy": {"requiresExplicitAllow": False},
            "descriptor": {"capabilities": ["read"], "risk": "read", "approval": "never"},
        },
    }
    selected_names = list(defaults) if tool_names is None else tool_names
    tools = []
    descriptors = []
    for name in selected_names:
        definition = defaults.get(
            name,
            {
                "enabled": True,
                "runtimeActive": True,
                "llmVisible": True,
                "status": "validated",
                "permissionPolicy": {"requiresExplicitAllow": False},
                "descriptor": {"capabilities": ["read"], "risk": "read", "approval": "never"},
            },
        )
        tools.append({"name": name, **definition})
        descriptor = definition["descriptor"]
        descriptors.append({"name": name, "enabled": definition["enabled"], **descriptor})
    return {
        "registryVersion": 1,
        "registryFingerprint": "test-registry-v1",
        "tools": tools,
        "descriptors": descriptors,
    }


@pytest.fixture()
def configured_agent(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    _mark_config_agent_instances_present()
    monkeypatch.setattr(tool_policy_configuration_service.tool_registry_service, "get_tool_registry", _registry_payload)
    agent = agent_directory_service.create_agent_instance(display_name="Policy Agent", primary_mode="chat")
    return agent_directory_service.update_agent_instance(
        agent["agentId"],
        tool_policy={"allowedTools": ["cli_tool"], "preferredTools": ["cli_tool"], "blockedTools": []},
    )


def test_validate_projects_exact_effective_visibility_and_invalid_names(configured_agent):
    response = client.post(
        f"/api/agents/{configured_agent['agentId']}/tool-policy/validate",
        json={"toolPolicy": {**configured_agent["toolPolicy"], "allowedTools": ["cli_tool", "offline_tool", "missing_tool"], "preferredTools": ["cli_tool"]}},
    )
    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["validation"]["valid"] is False
    assert payload["preview"]["visibleTools"] == ["cli_tool"]
    assert payload["preview"]["unavailableTools"] == ["offline_tool"]
    assert payload["preview"]["unknownTools"] == ["missing_tool"]


def test_validate_preview_uses_canonical_descriptor_approval(configured_agent):
    response = client.post(
        f"/api/agents/{configured_agent['agentId']}/tool-policy/validate",
        json={
            "toolPolicy": {
                **configured_agent["toolPolicy"],
                "allowedTools": ["exec_command"],
                "preferredTools": ["exec_command"],
            }
        },
    )
    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["validation"]["valid"] is True
    assert payload["preview"]["visibleTools"] == ["exec_command"]
    assert payload["preview"]["executableTools"] == ["exec_command"]
    assert payload["preview"]["approvalRequiredTools"] == ["exec_command"]


def test_versioned_update_rejects_stale_policy_fingerprint(configured_agent):
    detail = client.get(f"/api/agents/{configured_agent['agentId']}/tool-policy").json()
    body = {
        "toolPolicy": {**detail["currentPolicy"], "blockedTools": ["cli_tool"], "allowedTools": [], "preferredTools": []},
        "expectedAgentUpdatedAt": detail["agent"]["updatedAt"],
        "expectedPolicyFingerprint": detail["policyFingerprint"],
        "confirmed": False,
    }
    updated = client.put(f"/api/agents/{configured_agent['agentId']}/tool-policy", json=body)
    stale = client.put(f"/api/agents/{configured_agent['agentId']}/tool-policy", json=body)
    assert updated.status_code == 200, updated.json()
    assert updated.json()["policyVersion"] == detail["policyVersion"] + 1
    assert stale.status_code == 409
    assert "changed after this editor was opened" in stale.json()["detail"]


def test_shared_or_high_risk_policy_requires_explicit_confirmation(configured_agent):
    second = agent_directory_service.create_agent_instance(display_name="Shared Policy Agent", primary_mode="chat")
    agent_directory_service.update_agent_instance(second["agentId"], tool_policy_id=configured_agent["toolPolicyId"])
    detail = client.get(f"/api/agents/{configured_agent['agentId']}/tool-policy").json()
    body = {
        "toolPolicy": {**detail["currentPolicy"], "allowedTools": ["cli_tool", "dangerous_tool"], "preferredTools": ["cli_tool"]},
        "expectedAgentUpdatedAt": detail["agent"]["updatedAt"],
        "expectedPolicyFingerprint": detail["policyFingerprint"],
        "confirmed": False,
    }
    blocked = client.put(f"/api/agents/{configured_agent['agentId']}/tool-policy", json=body)
    body["confirmed"] = True
    applied = client.put(f"/api/agents/{configured_agent['agentId']}/tool-policy", json=body)
    assert blocked.status_code == 409
    assert "affects 2 Agents" in blocked.json()["detail"]
    assert applied.status_code == 200, applied.json()
    assert applied.json()["impact"]["affectedAgentCount"] == 2
    assert "dangerous_tool" in applied.json()["preview"]["visibleTools"]


def test_fixed_research_role_preserves_versioned_call_budget_update(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    _mark_config_agent_instances_present()
    agent = agent_directory_service.create_agent_instance(
        display_name="Source Finder",
        primary_mode="research",
        role_key="source_finder",
    )
    policy = agent_directory_service.resolve_tool_policy_for_agent(agent["agentId"])
    monkeypatch.setattr(
        tool_policy_configuration_service.tool_registry_service,
        "get_tool_registry",
        lambda: _registry_payload(policy["allowedTools"]),
    )
    detail = client.get(f"/api/agents/{agent['agentId']}/tool-policy").json()

    response = client.put(
        f"/api/agents/{agent['agentId']}/tool-policy",
        json={
            "toolPolicy": {**detail["currentPolicy"], "maxCallsPerTurn": 64},
            "expectedAgentUpdatedAt": detail["agent"]["updatedAt"],
            "expectedPolicyFingerprint": detail["policyFingerprint"],
            "confirmed": True,
        },
    )

    assert response.status_code == 200, response.json()
    assert response.json()["currentPolicy"]["maxCallsPerTurn"] == 64
    assert response.json()["policyVersion"] == detail["policyVersion"] + 1
    persisted = client.get(f"/api/agents/{agent['agentId']}/tool-policy").json()
    assert persisted["currentPolicy"]["maxCallsPerTurn"] == 64


def test_editor_update_keeps_reset_policy_savable(configured_agent, monkeypatch):
    agent_id = configured_agent["agentId"]
    reset = agent_directory_service.reset_agent_instance(
        agent_id,
        clear_runtime_state=False,
        reset_direct_session=False,
        reset_tool_policy=True,
    )
    assert reset["resetSummary"]["resetToolPolicy"] is True
    record = agent_directory_service._find_agent(agent_directory_service.load_state(), agent_id)
    assert "toolPolicy" not in record

    detail = client.get(f"/api/agents/{agent_id}/tool-policy").json()
    monkeypatch.setattr(
        tool_policy_configuration_service.tool_registry_service,
        "get_tool_registry",
        lambda: _registry_payload(detail["currentPolicy"]["allowedTools"]),
    )
    response = client.put(
        f"/api/agents/{agent_id}/tool-policy",
        json={
            "toolPolicy": {**detail["currentPolicy"], "maxCallsPerTurn": 48},
            "expectedAgentUpdatedAt": detail["agent"]["updatedAt"],
            "expectedPolicyFingerprint": detail["policyFingerprint"],
            "confirmed": True,
        },
    )

    assert response.status_code == 200, response.json()
    assert response.json()["currentPolicy"]["maxCallsPerTurn"] == 48
    assert response.json()["policyVersion"] == detail["policyVersion"] + 1
    persisted = client.get(f"/api/agents/{agent_id}/tool-policy").json()
    assert persisted["currentPolicy"]["maxCallsPerTurn"] == 48


def test_validate_and_update_reject_invalid_enum_values_before_service(configured_agent):
    """Invalid networkAccess/mutationAccess values fail as request validation
    (422) instead of surfacing as ToolPolicyInvalidError (500) from the
    runtime evaluator; evaluator-accepted aliases stay valid."""
    invalid_network = client.post(
        f"/api/agents/{configured_agent['agentId']}/tool-policy/validate",
        json={"toolPolicy": {"networkAccess": "radio_free"}},
    )
    assert invalid_network.status_code == 422, invalid_network.text

    invalid_update = client.put(
        f"/api/agents/{configured_agent['agentId']}/tool-policy",
        json={
            "toolPolicy": {"mutationAccess": "everything", "delegationAccess": "all"},
            "expectedAgentUpdatedAt": "revision-1",
            "expectedPolicyFingerprint": "fingerprint-1",
        },
    )
    assert invalid_update.status_code == 422, invalid_update.text

    invalid_override = client.post(
        f"/api/agents/{configured_agent['agentId']}/tool-policy/validate",
        json={"toolPolicy": {"approvalOverrides": {"cli_tool": "sometimes"}}},
    )
    assert invalid_override.status_code == 422, invalid_override.text

    aliased = client.post(
        f"/api/agents/{configured_agent['agentId']}/tool-policy/validate",
        json={
            "toolPolicy": {
                "networkAccess": "controlled",
                "mutationAccess": "inherit",
                "delegationAccess": "assigned_only",
                "approvalOverrides": {"cli_tool": "always"},
            }
        },
    )
    assert aliased.status_code == 200, aliased.text


def test_preview_warns_about_visible_but_unusable_writes(configured_agent):
    preview = tool_policy_configuration_service.validate_tool_policy_configuration(
        configured_agent["agentId"],
        {"allowedTools": ["dangerous_tool"], "preferredTools": [], "writeScopes": []},
    )
    assert "dangerous_tool" in preview["preview"]["visibleTools"]
    assert "dangerous_tool" not in preview["preview"]["executableTools"]
    assert any("dangerous_tool" in warning for warning in preview["validation"]["warnings"])


def test_coding_bundle_includes_a_complete_edit_cycle():
    from core.web.services.tool_catalog import list_tool_bundles

    bundles = {bundle["bundleId"]: bundle for bundle in list_tool_bundles()}
    assert {"read_file_tool", "write_file_tool", "apply_patch_tool", "cli_tool"} <= set(bundles["coding"]["toolNames"])
    assert "read_file_tool" not in bundles["core"]["toolNames"]
    assert "cli_tool" not in bundles["core"]["toolNames"]
