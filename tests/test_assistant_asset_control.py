"""Operator asset changes reuse native owners and reject stale authority."""
from concurrent.futures import Future
from copy import deepcopy
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from core.web.services import agent_directory_service as directory, team_knowledge_service as knowledge
from core.web.services.agent_config_authority import canonical_agent_config_payload
from core.web.services.external_management import asset_contracts as contracts
from core.web.services.external_management.native import NativeAgentGateway
from core.web.services.external_management.service import ManagementError
from core.web.services.team_workflow.research_runtime.operator_authorization import server_operator_scope
from tests.test_agent_tool_policy_configuration import configured_agent as native_policy_agent, _registry_payload
from tests.test_team_knowledge_service import isolate_developer_sandbox_config, knowledge_env


def test_workspace_scope_contract_matches_native_policy():
    from typing import get_args
    assert get_args(contracts.Scope) == directory.TOOL_POLICY_WORKSPACE_SCOPES


@pytest.fixture
def configured_agent(native_policy_agent, monkeypatch):
    # Mutation tests supply an explicit native registry fixture. Real authority
    # routing and cold-read purity are exercised separately below.
    from core.web.services import tool_registry_service as registry
    from core.infrastructure import developer_sandbox
    directory.CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    directory.CONFIG_PATH.write_text("[launcher.developer_mode]\nenabled = false\n", encoding="utf-8")
    monkeypatch.setattr(developer_sandbox, "CONFIG_PATH", directory.CONFIG_PATH)
    monkeypatch.setattr(registry, "get_existing_tool_registry", lambda snapshot: registry.get_tool_registry())
    return native_policy_agent


class Native:
    _editable = NativeAgentGateway._editable

    def __init__(self, agent_id=None):
        self.project_root = directory.PROJECT_ROOT
        self.publications = []
        self.session_pins = {"existing-session": "old-revision"}
        raw = directory._find_agent(directory.load_state(), agent_id) if agent_id else None
        self.compiled = {"configRevisionId": "old-revision", "config": canonical_agent_config_payload(raw)}
        repository = SimpleNamespace(get_current_agent_config=lambda _id: deepcopy(self.compiled),
                                     compare_and_swap_agent_config=self.publish)
        self.store = SimpleNamespace(repository=repository)

    def _owners(self):
        return directory

    def _control_store(self):
        return self.store

    def publish(self, **values):
        assert values["expected_config_revision_id"] == self.compiled["configRevisionId"]
        self.publications.append(values)
        self.compiled = {"configRevisionId": "new-revision", "config": deepcopy(values["config"])}
        result = Future()
        result.set_result({"configRevisionId": "new-revision"})
        return result


def _control(native):
    from core.web.services.external_management.asset_control import AssetControl
    return AssetControl(native)


def test_policy_inspect_uses_native_validation_and_never_writes(configured_agent, monkeypatch):
    from core.web.services.external_management.configuration_discovery import ConfigurationDiscovery
    native = Native(configured_agent["agentId"])
    control = ConfigurationDiscovery(native)
    monkeypatch.setattr(control, "_agent", lambda agent_id: {"agentId": agent_id, "compiledMatches": True})
    # The existing fixture supplies the canonical Agent/registry authority.
    from core.web.services.external_management.agent_configuration import AgentConfigurationControl
    from contextlib import contextmanager
    @contextmanager
    def locked(_self):
        with directory._STATE_LOCK:
            yield directory
    monkeypatch.setattr(AgentConfigurationControl, "_locked", locked)
    def forbidden(*_args, **_kwargs):
        pytest.fail("Policy inspection invoked a writer")
    from core.web.services import tool_policy_configuration_service as policies
    monkeypatch.setattr(policies, "update_tool_policy_configuration", forbidden)
    monkeypatch.setattr(native, "publish", forbidden)
    result = control.inspect_policy(configured_agent["agentId"], '{"allowedTools":["missing_tool"]}')
    assert result["validation"]["valid"] is False
    assert result["preview"]["unknownTools"] == ["missing_tool"]
    assert result["candidates"] and result["current"]["compiledMatches"]
    assert "approvalGrants" not in str(result)


def _policy_parameters(snapshot, **updates):
    return {"agent_id": snapshot["agentId"], "expected_config_revision": snapshot["configRevision"],
            "expected_agent_updated_at": snapshot["agentUpdatedAt"],
            "expected_policy_fingerprint": snapshot["policyFingerprint"],
            "expected_registry_version": snapshot["registryVersion"],
            "expected_registry_fingerprint": snapshot["registryFingerprint"], "updates": updates}


def test_asset_models_reject_authority_and_policy_identity_injection():
    valid = {"agent_id": "agent-a", "expected_config_revision": 1, "expected_agent_updated_at": "now",
             "expected_policy_fingerprint": "a" * 64, "expected_registry_version": "1",
             "expected_registry_fingerprint": "a" * 64,
             "updates": {"allowedTools": ["cli_tool"]}}
    for extra in ({"confirmed": True}, {"governed": True}, {"actor_agent_id": "owner"}):
        with pytest.raises(ValidationError):
            contracts.ToolPolicyUpdate.model_validate({**valid, **extra})
    for update in ({"allowAllTools": True}, {"policyId": "shared"}, {"roleToolProfileId": "role"},
                   {"maxCallsPerTurn": True}, {"perToolRules": {"cli_tool": {"approvalGrants": []}}}):
        with pytest.raises(ValidationError):
            contracts.ToolPolicyUpdate.model_validate({**valid, "updates": update})
    with pytest.raises(ValidationError):
        contracts.KnowledgeACLMutation.model_validate({"knowledge_base_id": "kb-a", "target_agent_id": "agent-a",
            "permissions": ["*"], "expected_acl_fingerprint": "a" * 64})
    with pytest.raises(ValidationError):
        contracts.KnowledgeACLQuery.model_validate({"knowledge_base_id": "kb/other"})


def test_team_change_summary_contract_is_optional_strict_and_bounded():
    from core.web.services.external_management.platform_actions import native_result

    old_team_receipt = {"action": "team_update", "resourceId": "team-a",
        "fingerprint": "a" * 64, "verified": True, "untrustedContent": True}
    old = contracts.AssetMutationResponse.model_validate(old_team_receipt)
    assert old.model_dump(exclude_none=True) == old_team_receipt
    assert native_result("team_update", old_team_receipt) == old_team_receipt

    policy = contracts.AssetMutationResponse(action="agent_tool_policy_update",
        resourceId="agent-a", fingerprint="b" * 64, verified=True).model_dump()
    assert "changedFields" not in policy and "memberChanges" not in policy

    no_op = contracts.AssetMutationResponse(action="team_update", resourceId="team-a",
        fingerprint="c" * 64, verified=True, changedFields=[], memberChanges=[]).model_dump()
    assert no_op["changedFields"] == [] and no_op["memberChanges"] == []
    changed_receipt = {**old_team_receipt, "changedFields": ["name", "members"],
        "memberChanges": [{"memberId": "m-1", "fields": ["role"], "responsibilityNumbers": []}]}
    assert native_result("team_update", changed_receipt) == changed_receipt

    for invalid in (
        {"changedFields": ["purpose", "name"], "memberChanges": []},
        {"changedFields": ["members"], "memberChanges": []},
        {"changedFields": ["members"], "memberChanges": [
            {"memberId": "m-1", "fields": ["responsibilities"], "responsibilityNumbers": []}]},
        {"changedFields": ["members"], "memberChanges": [
            {"memberId": "m-1", "fields": ["responsibilities"], "responsibilityNumbers": [2, 2]}]},
        {"changedFields": ["members"], "memberChanges": [
            {"memberId": "m-1", "fields": ["responsibilities"], "responsibilityNumbers": [9]}]},
        {"changedFields": ["members"], "memberChanges": [
            {"memberId": "unsafe member id", "fields": ["role"], "responsibilityNumbers": []}]},
        {"changedFields": ["members"], "memberChanges": [
            {"memberId": "m-1", "fields": ["added", "role"], "responsibilityNumbers": []}]},
        {"changedFields": ["name"], "memberChanges": None},
    ):
        with pytest.raises(ValidationError):
            contracts.AssetMutationResponse(action="team_update", resourceId="team-a",
                fingerprint="d" * 64, verified=True, **invalid)
    with pytest.raises(ValidationError):
        contracts.AssetMutationResponse(action="knowledge_acl_grant", resourceId="kb-a",
            fingerprint="d" * 64, verified=True, changedFields=[], memberChanges=[])
    with pytest.raises(ValidationError):
        contracts.AssetMutationResponse(action="team_update", resourceId="team-a",
            fingerprint="d" * 64, verified=True, changedFields=["members"],
            memberChanges=[{"memberId": "m-1", "fields": ["role"],
                            "responsibilityNumbers": []}] * 241)


def test_tool_policy_requires_real_privileged_operator(configured_agent):
    control = _control(Native(configured_agent["agentId"]))
    with pytest.raises(ManagementError) as denied:
        control.read_tool_policy(configured_agent["agentId"])
    assert denied.value.code == "OPERATOR_CONTROL_REQUIRED"
    with server_operator_scope("reader", roles=("reader",)):
        with pytest.raises(ManagementError):
            control.read_tool_policy(configured_agent["agentId"])


def test_tool_policy_change_compiles_explicit_native_policy_without_repinning_sessions(configured_agent):
    native = Native(configured_agent["agentId"])
    control = _control(native)
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_tool_policy(configured_agent["agentId"])
        assert before["compiledMatches"] is True
        parameters = _policy_parameters(before, allowedTools=["exec_command"], preferredTools=[],
            readScopes=["private"], writeScopes=["private"], networkAccess="none",
            mutationAccess="workspace", delegationAccess="none", maxCallsPerTurn=7)
        result = control.update_tool_policy(parameters)
        after = control.read_tool_policy(configured_agent["agentId"])
    assert result["verified"] is True and result["action"] == "agent_tool_policy_update"
    assert result["revision"] == after["configRevision"] > before["configRevision"]
    assert result["fingerprint"] == after["policyFingerprint"]
    assert "policy" not in result and "updates" not in result
    assert after["policy"]["allowedTools"] == ["exec_command"]
    assert after["policy"]["writeScopes"] == ["private"]
    assert after["compiledMatches"] is True and len(native.publications) == 1
    assert native.session_pins == {"existing-session": "old-revision"}


@pytest.mark.parametrize("field,value", [("expected_config_revision", 999), ("expected_agent_updated_at", "old"),
    ("expected_policy_fingerprint", "0" * 64), ("expected_registry_version", "old")])
def test_tool_policy_four_cas_checks_precede_native_write(configured_agent, field, value):
    native = Native(configured_agent["agentId"])
    control = _control(native)
    with server_operator_scope("operator-test", roles=("operator",)):
        snapshot = control.read_tool_policy(configured_agent["agentId"])
        parameters = {**_policy_parameters(snapshot, allowedTools=[]), field: value}
        with pytest.raises(ManagementError) as stale:
            control.update_tool_policy(parameters)
        assert stale.value.code == "STATE_CONFLICT"
        assert control.read_tool_policy(configured_agent["agentId"])["policyFingerprint"] == snapshot["policyFingerprint"]
    assert native.publications == []


def test_tool_policy_unknown_tools_and_missing_compiled_snapshot_never_write(configured_agent):
    native = Native(configured_agent["agentId"])
    control = _control(native)
    with server_operator_scope("operator-test", roles=("operator",)):
        snapshot = control.read_tool_policy(configured_agent["agentId"])
        with pytest.raises(ManagementError) as invalid:
            control.update_tool_policy(_policy_parameters(snapshot, allowedTools=["missing_tool"], preferredTools=[]))
        assert invalid.value.code == "INVALID_INPUT"
        native.store = None
        with pytest.raises(ManagementError) as unavailable:
            control.update_tool_policy(_policy_parameters(snapshot, allowedTools=[], preferredTools=[]))
        assert unavailable.value.code == "CONFIG_SNAPSHOT_UNAVAILABLE"
    assert native.publications == []


@pytest.mark.parametrize("updates", [{"perToolRules": {"missing_tool": {"approval": "always"}}},
    {"approvalOverrides": {"missing_tool": "always"}}])
def test_every_tool_policy_reference_uses_native_registry(configured_agent, updates):
    native = Native(configured_agent["agentId"])
    control = _control(native)
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_tool_policy(configured_agent["agentId"])
        with pytest.raises(ManagementError) as invalid:
            control.update_tool_policy(_policy_parameters(before, **updates))
        assert invalid.value.code == "INVALID_INPUT"
        assert control.read_tool_policy(configured_agent["agentId"])["policyFingerprint"] == before["policyFingerprint"]
    assert native.publications == []


def test_registry_change_during_validation_is_rejected_before_write(configured_agent, monkeypatch):
    from core.web.services import tool_policy_configuration_service as policies
    native = Native(configured_agent["agentId"])
    control = _control(native)
    registry = policies.tool_registry_service.get_tool_registry
    calls = []
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_tool_policy(configured_agent["agentId"])
        def changing_registry():
            calls.append(1)
            return {**registry(), "registryVersion": 1 if len(calls) == 1 else 2}
        monkeypatch.setattr(policies.tool_registry_service, "get_tool_registry", changing_registry)
        with pytest.raises(ManagementError) as stale:
            control.update_tool_policy(_policy_parameters(before, maxCallsPerTurn=9))
        assert stale.value.code == "STATE_CONFLICT"
    assert native.publications == []


@pytest.mark.parametrize("gated_tool", ["cli_agent_run_tool", "create_child_session_tool"])
@pytest.mark.parametrize("already_declared", [True, False])
def test_declared_policy_and_compiled_config_keep_gated_tools_without_delegation(
        configured_agent, monkeypatch, gated_tool, already_declared):
    from core.web.services import tool_policy_configuration_service as policies
    monkeypatch.setattr(policies.tool_registry_service, "get_tool_registry",
        lambda: _registry_payload(["cli_tool", gated_tool]))
    agent_id = configured_agent["agentId"]
    directory.update_agent_instance(agent_id, delegation_policy={"allowSubagents": False},
        tool_policy={"allowedTools": ["cli_tool", *([gated_tool] if already_declared else [])],
                     "preferredTools": ["cli_tool"], "blockedTools": []})
    native = Native(agent_id)
    control = _control(native)
    raw_before = deepcopy(directory._find_agent(directory.load_state(), agent_id))
    assert gated_tool not in directory.get_agent(agent_id)["toolPolicy"]["allowedTools"]
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_tool_policy(agent_id)
        assert before["compiledMatches"] is True
        assert (gated_tool in before["policy"]["allowedTools"]) is already_declared
        assert gated_tool not in before["executableTools"]
        updates = {"maxCallsPerTurn": 13} if already_declared else {"allowedTools": ["cli_tool", gated_tool]}
        result = control.update_tool_policy(_policy_parameters(before, **updates))
        after = control.read_tool_policy(agent_id)
    assert result["verified"] is True and after["compiledMatches"] is True
    raw_after = directory._find_agent(directory.load_state(), agent_id)
    assert gated_tool in raw_after["toolPolicy"]["allowedTools"]
    assert raw_after["metadata"]["delegationPolicy"] == raw_before["metadata"]["delegationPolicy"]
    assert gated_tool not in directory.get_agent(agent_id)["toolPolicy"]["allowedTools"]
    assert gated_tool not in after["executableTools"]
    assert native.compiled["config"] == canonical_agent_config_payload(raw_after)
    assert native.session_pins == {"existing-session": "old-revision"}
    if already_declared:
        expected_policy = {**raw_before["toolPolicy"], "maxCallsPerTurn": 13,
                           "policyVersion": raw_before["toolPolicy"]["policyVersion"] + 1}
        assert raw_after["toolPolicy"] == expected_policy


@pytest.mark.parametrize("change_during_native_write", [False, True])
def test_same_registry_schema_with_changed_content_fingerprint_never_writes(
        configured_agent, monkeypatch, change_during_native_write):
    from core.web.services import tool_policy_configuration_service as policies
    registry = policies.tool_registry_service.get_tool_registry
    monkeypatch.setattr(policies.tool_registry_service, "get_tool_registry",
        lambda: {**registry(), "registryFingerprint": "a" * 64})
    native = Native(configured_agent["agentId"])
    control = _control(native)
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_tool_policy(configured_agent["agentId"])
        raw_before = deepcopy(directory._find_agent(directory.load_state(), configured_agent["agentId"]))
        compiled_before = deepcopy(native.compiled)
        calls = []
        def changed_registry():
            calls.append(1)
            fingerprint = "a" * 64 if change_during_native_write and len(calls) < 3 else "b" * 64
            return {**registry(), "registryFingerprint": fingerprint}
        monkeypatch.setattr(policies.tool_registry_service, "get_tool_registry", changed_registry)
        parameters = {**_policy_parameters(before, maxCallsPerTurn=23), "expected_registry_fingerprint": "a" * 64}
        with pytest.raises(ManagementError) as stale:
            control.update_tool_policy(parameters)
        assert stale.value.code == "STATE_CONFLICT"
    assert native.publications == [] and native.compiled == compiled_before
    assert directory._find_agent(directory.load_state(), configured_agent["agentId"]) == raw_before


@pytest.mark.parametrize("failure", ["cas_failure", "lost_ack", "value_error", "type_error"])
def test_policy_write_cas_failure_and_lost_ack_stay_unconfirmed(configured_agent, monkeypatch, failure):
    native = Native(configured_agent["agentId"])
    control = _control(native)
    def fail(**values):
        if failure == "lost_ack":
            native.publish(**values)
            raise TimeoutError("compiled acknowledgement lost")
        if failure == "value_error":
            raise ValueError("publication failed after registry mutation")
        if failure == "type_error":
            raise TypeError("publication failed after registry mutation")
        raise RuntimeError("compiled CAS rejected")
    monkeypatch.setattr(native.store.repository, "compare_and_swap_agent_config", fail)
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_tool_policy(configured_agent["agentId"])
        with pytest.raises(ManagementError) as unknown:
            control.update_tool_policy(_policy_parameters(before, maxCallsPerTurn=19))
        assert unknown.value.code == "OPERATION_UNCONFIRMED"
        after = control.read_tool_policy(configured_agent["agentId"])
    assert after["policy"]["maxCallsPerTurn"] == 19
    assert after["compiledMatches"] is (failure == "lost_ack")


@pytest.mark.parametrize("field,value", [
    ("role", "R" * 161),
    ("purpose", "P" * 1001),
    ("responsibilities", ["D" * 1001]),
])
def test_team_read_accepts_native_roster_text_without_expanding_writes(knowledge_env, monkeypatch, field, value):
    from core.web.services import team_service
    from core.web.services.team.team_crud import team_record_fingerprint
    from core.assistant_runtime.management_projection import project_management_asset

    row = deepcopy(knowledge_env["team"])
    member = {**row["members"][0], field: value}
    row["members"] = team_service._normalize_members([member], require_active=True)
    assert row["members"][0][field] == value
    control = _control(Native())
    monkeypatch.setattr(control, "_team_snapshot", lambda *_: deepcopy(row))
    with server_operator_scope("operator-test", roles=("operator",)):
        observed = control.read_team(row["teamId"])
    assert observed["members"][0][field] == value
    assert observed["fingerprint"] == team_record_fingerprint(row)
    pointer = f"/asset/members/0/{field}" + ("/0" if isinstance(value, list) else "")
    text = value[0] if isinstance(value, list) else value
    page = project_management_asset("team_asset_get", observed, "project-a",
        {"document_pointer": pointer, "limit": 100})
    assert page["value"] == text[:100]
    assert page["nextOffset"] == 100
    assert page["untrustedContent"] is True
    with pytest.raises(ValidationError):
        contracts.TeamUpdate.model_validate({"team_id": row["teamId"],
            "expected_team_fingerprint": observed["fingerprint"], "updates": {"members": [member]}})


def test_team_assignment_checks_partial_patch_against_native_roster(knowledge_env, monkeypatch):
    control = _control(Native())
    row = deepcopy(knowledge_env["team"])
    member = row["members"][0]
    member.update(agentCode="Z823", responsibilities=["只核验回执，不参与科研判断"])
    monkeypatch.setattr(control, "_team_snapshot", lambda *_: deepcopy(row))
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_team(row["teamId"])
        with pytest.raises(ManagementError) as blocked:
            control.update_team({"team_id": row["teamId"], "expected_team_fingerprint": before["fingerprint"],
                                 "updates": {"purpose": "科研判断归 Z823。"}})
        assert blocked.value.code == "TEAM_ROLE_RESEARCH_JUDGMENT_CONFLICT"
        assert control.read_team(row["teamId"]) == before


def test_source_instructions_checked_before_team_write(knowledge_env):
    control = _control(Native())
    team_id = knowledge_env["team"]["teamId"]
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_team(team_id)
        params = {"team_id": team_id, "expected_team_fingerprint": before["fingerprint"]}
        with pytest.raises(ManagementError) as blocked:
            control.update_team({**params, "updates": {"description": "空库首条提案可直接引用原始资料。"}})
        assert blocked.value.code == "TEAM_PROPOSAL_SOURCE_REGISTRATION_REQUIRED"
        assert control.read_team(team_id) == before
        corrected = "空库首条提案也要登记与中央来源关联的来源记录，使用记录 ID 提交。"
        assert control.update_team({**params, "updates": {"description": corrected}})["verified"]
        assert control.read_team(team_id)["description"] == corrected


def test_team_change_reuses_native_roster_rules_and_exact_fingerprint(knowledge_env):
    control = _control(Native())
    team_id = knowledge_env["team"]["teamId"]
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_team(team_id)
        result = control.update_team({"team_id": team_id, "expected_team_fingerprint": before["fingerprint"],
                                      "updates": {"name": "Maintained Team"}})
        assert result["verified"] is True
        assert control.read_team(team_id)["name"] == "Maintained Team"
        with pytest.raises(ManagementError) as stale:
            control.update_team({"team_id": team_id, "expected_team_fingerprint": before["fingerprint"],
                                 "updates": {"name": "stale overwrite"}})
        assert stale.value.code == "STATE_CONFLICT"


def test_team_update_summary_uses_saved_delta_and_hides_member_text(knowledge_env):
    control = _control(Native())
    team_id = knowledge_env["team"]["teamId"]
    unchanged_purpose = "未变目的绝密文本-ALPHA"
    team_purpose = "团队目的未变-ZETA"
    old_duty = "旧职责绝密文本-BETA"
    new_duty = "新职责绝密文本-GAMMA"
    kept_duty = "保持不变的职责-DELTA"
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_team(team_id)
        baseline_members = deepcopy(before["members"])
        baseline_members[0]["purpose"] = unchanged_purpose
        baseline_members[0]["responsibilities"] = [kept_duty]
        baseline_members[1]["purpose"] = "成员目的不变-EPSILON"
        baseline_members[1]["responsibilities"] = [kept_duty, old_duty]
        seeded = control.update_team({"team_id": team_id,
            "expected_team_fingerprint": before["fingerprint"],
            "updates": {"purpose": team_purpose, "members": baseline_members}})
        assert seeded["changedFields"] == ["purpose", "members"]
        baseline = control.read_team(team_id)
        assert baseline["purpose"] == team_purpose

        no_op = control.update_team({"team_id": team_id,
            "expected_team_fingerprint": baseline["fingerprint"],
            "updates": {"name": baseline["name"], "purpose": baseline["purpose"],
                        "description": baseline["description"], "members": baseline["members"]}})
        assert no_op["verified"] is True
        assert no_op["changedFields"] == [] and no_op["memberChanges"] == []

        current = control.read_team(team_id)
        members = deepcopy(current["members"])
        members[1]["responsibilities"][1] = new_duty
        result = control.update_team({"team_id": team_id,
            "expected_team_fingerprint": current["fingerprint"],
            "updates": {"name": current["name"], "purpose": current["purpose"],
                        "description": current["description"], "members": members}})
    assert result["changedFields"] == ["members"]
    assert result["memberChanges"] == [{"memberId": members[1]["memberId"],
        "fields": ["responsibilities"], "responsibilityNumbers": [2]}]
    rendered = json.dumps(result, ensure_ascii=False)
    for text in (team_purpose, unchanged_purpose, old_duty, new_duty, kept_duty, "成员目的不变-EPSILON"):
        assert text not in rendered


def test_team_update_summary_matches_real_members_across_reorder(knowledge_env):
    control = _control(Native())
    team_id = knowledge_env["team"]["teamId"]
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_team(team_id)
        first, second = deepcopy(before["members"])
        revised_second = {**second, "memberId": "renamed-coordinator",
                          "role": "coordinator", "purpose": "检查交付清单"}
        result = control.update_team({"team_id": team_id,
            "expected_team_fingerprint": before["fingerprint"],
            "updates": {"members": [revised_second, first]}})
    assert result["changedFields"] == ["members"]
    assert result["memberChanges"] == [
        {"memberId": "renamed-coordinator",
         "fields": ["memberId", "role", "purpose", "reordered"], "responsibilityNumbers": []},
        {"memberId": first["memberId"], "fields": ["reordered"], "responsibilityNumbers": []},
    ]
    assert "检查交付清单" not in json.dumps(result, ensure_ascii=False)


def test_team_change_summary_marks_add_remove_reorder_and_responsibility_positions():
    from core.web.services.external_management.team_change_summary import team_change_summary

    before = {"name": "Old", "purpose": "same-purpose", "description": "old-description",
        "members": [
            {"memberId": "m-a", "agentId": "agent-a", "role": "旧角色绝密",
             "purpose": "旧目的绝密", "responsibilities": ["保留", "旧条目绝密", "尾项绝密"]},
            {"memberId": "m-b", "agentId": "agent-b", "role": "旧成员绝密",
             "purpose": "", "responsibilities": []},
            {"memberId": "m-c", "agentId": "agent-c", "role": "", "purpose": "",
             "responsibilities": []},
        ]}
    after = {"name": "New", "purpose": "same-purpose", "description": "new-description",
        "members": [
            {"memberId": "m-c", "agentId": "agent-c", "role": "", "purpose": "",
             "responsibilities": []},
            {"memberId": "m-d", "agentId": "agent-d", "role": "新增角色绝密",
             "purpose": "新增目的绝密", "responsibilities": ["新增职责绝密"]},
            {"memberId": "m-a", "agentId": "agent-a", "role": "旧角色绝密",
             "purpose": "旧目的绝密", "responsibilities": ["保留", "新条目绝密"]},
        ]}
    summary = team_change_summary(before, after)
    assert summary == {
        "changedFields": ["name", "description", "members"],
        "memberChanges": [
            {"memberId": "m-c", "fields": ["reordered"], "responsibilityNumbers": []},
            {"memberId": "m-d", "fields": ["added"], "responsibilityNumbers": []},
            {"memberId": "m-a", "fields": ["responsibilities", "reordered"],
             "responsibilityNumbers": [2, 3]},
            {"memberId": "m-b", "fields": ["removed"], "responsibilityNumbers": []},
        ],
    }
    rendered = json.dumps(summary, ensure_ascii=False)
    for text in ("旧角色绝密", "旧目的绝密", "旧条目绝密", "尾项绝密", "旧成员绝密",
                 "新增角色绝密", "新增目的绝密", "新增职责绝密", "新条目绝密"):
        assert text not in rendered


def test_team_roster_change_still_obeys_native_archive_lease(knowledge_env):
    from core.web.services.team.team_admission import archive_admission
    control = _control(Native())
    team_id = knowledge_env["team"]["teamId"]
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_team(team_id)
        with archive_admission(team_id):
            with pytest.raises(ManagementError) as locked:
                control.update_team({"team_id": team_id, "expected_team_fingerprint": before["fingerprint"],
                                     "updates": {"members": []}})
        assert locked.value.code == "TEAM_LOCKED"
        assert control.read_team(team_id)["members"] == before["members"]


def test_team_post_write_followup_failure_is_unconfirmed(knowledge_env, monkeypatch):
    from core.web.services import team_service
    control = _control(Native())
    team_id = knowledge_env["team"]["teamId"]
    def lost_detail(*_args, **_kwargs):
        raise ValueError("detail follow-up failed after Team index commit")
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_team(team_id)
        monkeypatch.setattr(team_service, "get_team", lost_detail)
        with pytest.raises(ManagementError) as unknown:
            control.update_team({"team_id": team_id, "expected_team_fingerprint": before["fingerprint"],
                                 "updates": {"name": "Already persisted"}})
        assert unknown.value.code == "OPERATION_UNCONFIRMED"
        assert control.read_team(team_id)["name"] == "Already persisted"


def test_acl_write_requires_exact_canonical_scoped_reference(knowledge_env):
    control = _control(Native())
    alias = knowledge_env["base"]["knowledgeBaseId"]
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_knowledge_acl(alias)
        assert before["scopedKnowledgeBaseId"] != alias
        parameters = {"knowledge_base_id": alias, "target_agent_id": knowledge_env["outsider"]["agentId"],
                      "permissions": ["read"], "expected_acl_fingerprint": before["fingerprint"]}
        for mutate in (control.grant_knowledge_acl, control.revoke_knowledge_acl):
            with pytest.raises(ManagementError) as rejected:
                mutate(parameters)
            assert rejected.value.code == "INVALID_INPUT"
        assert control.read_knowledge_acl(alias)["fingerprint"] == before["fingerprint"]


def test_operator_acl_grant_revoke_is_versioned_audited_and_preserves_agent_gate(knowledge_env):
    control = _control(Native())
    base_id = knowledge_env["base"]["knowledgeBaseId"]
    outsider = knowledge_env["outsider"]["agentId"]
    target = knowledge_env["member"]["agentId"]
    with pytest.raises(knowledge.TeamKnowledgePermissionError):
        knowledge.read_operator_knowledge_base_acl(base_id)
    with server_operator_scope("operator-test", roles=("operator",)):
        before = control.read_knowledge_acl(base_id)
        with pytest.raises(knowledge.TeamKnowledgePermissionError):
            knowledge.grant_knowledge_base_access(base_id, target, permissions=["review"], actor_agent_id=outsider)
        parameters = {"knowledge_base_id": before["scopedKnowledgeBaseId"], "target_agent_id": outsider, "permissions": ["read", "propose"],
                      "expected_acl_fingerprint": before["fingerprint"]}
        granted = control.grant_knowledge_acl(parameters)
        after = control.read_knowledge_acl(base_id)
        assert granted["verified"] is True and outsider in after["acl"]["grants"]["read"]
        with pytest.raises(ManagementError) as stale:
            control.revoke_knowledge_acl(parameters)
        assert stale.value.code == "STATE_CONFLICT"
        revoked = control.revoke_knowledge_acl({**parameters, "expected_acl_fingerprint": after["fingerprint"]})
        assert revoked["verified"] is True
        assert outsider not in control.read_knowledge_acl(base_id)["acl"]["grants"]["read"]
    owner, _ = knowledge._require_base_with_owner(base_id)
    rows = knowledge._read_jsonl(knowledge._audit_path_for_owner(owner))
    operator_rows = [row for row in rows if row.get("actorOperatorId") == "operator-test"]
    assert [row["action"] for row in operator_rows] == ["knowledge_base.operator_access_granted", "knowledge_base.operator_access_revoked"]
    assert all(not row.get("actorAgentId") for row in operator_rows)
    with pytest.raises(knowledge.TeamKnowledgePermissionError):
        knowledge.grant_knowledge_base_access(base_id, target, permissions=["review"], actor_agent_id=outsider)


@pytest.mark.parametrize("resource,condition", [
    (resource, condition) for resource in ("team", "policy", "acl_scoped", "acl_alias")
    for condition in ("existing", "missing", "bad_json", "bad_shape", "developer_no_active", "developer_missing_workspace", "developer_missing_authority")
] + [("policy", condition) for condition in (
    "missing_registry", "bad_registry", "registry_source_changed", "missing_registry_source_changed",
    "broken_registry_leaf_symlink", "linked_registry_parent_missing_file", "registry_deleted_during_read")])
def test_operator_asset_reads_never_initialize_repair_or_seed(tmp_path, monkeypatch, resource, condition):
    from core.infrastructure import developer_sandbox
    from core.web.services import team_service, tool_registry_service as registry
    from core.web.services.external_management.asset_control import AssetControl

    root, workspace, config = tmp_path / "project", tmp_path / "formal/workspace", tmp_path / "operator.toml"
    root.mkdir()
    workspace.mkdir(parents=True)
    developer = condition.startswith("developer_")
    config.write_text("[launcher.developer_mode]\nenabled = " + ("true" if developer else "false") + "\n", encoding="utf-8")
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "data"))
    for module in (directory, team_service, knowledge, registry, developer_sandbox):
        monkeypatch.setattr(module, "PROJECT_ROOT", root)
    monkeypatch.setattr(directory, "CONFIG_PATH", config)
    monkeypatch.setattr(developer_sandbox, "CONFIG_PATH", config)
    monkeypatch.setattr(developer_sandbox, "formal_workspace_path", lambda _root, *parts: workspace.joinpath(*parts))
    if condition in {"developer_missing_workspace", "developer_missing_authority"}:
        active = developer_sandbox._active_state_path(root)
        active.parent.mkdir(parents=True, exist_ok=True)
        active.write_text(json.dumps({"schemaVersion": 1, "sandboxId": "sandbox-existing"}), encoding="utf-8")
        if condition == "developer_missing_authority":
            (developer_sandbox._sandbox_root(root, "sandbox-existing") / "workspace").mkdir(parents=True)
    raw = {"agentId": "agent-a", "agentCode": "AG-A", "displayName": "A", "status": "active",
        "kind": "persistent", "roleKey": "assistant_worker", "configRevision": 1, "updatedAt": "2026-01-01T00:00:00Z",
        "toolPolicyId": "tool-a", "toolPolicy": {**directory.default_tool_policy("tool-a"), "allowedTools": ["cli_tool"]},
        "metadata": {"delegationPolicy": {"allowSubagents": False}}}
    team = {"teamId": "team-a", "name": "A", "description": "", "purpose": "", "status": "active", "members": [], "updatedAt": "now"}
    base = {"knowledgeBaseId": "kb-a", "status": "active", "updatedAt": "now", "acl": {}}
    files = {"agents/agents.json": {"schemaVersion": 1, "agents": [raw]},
             "teams/teams.json": {"schemaVersion": 1, "teams": [team]},
             "teams/team-a/knowledge/knowledge_bases.json": {"schemaVersion": 1, "knowledgeBases": [base]},
             "tool_registry/generated_tools.json": {"schemaVersion": 1, "tools": []}}
    for name, value in files.items():
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")
    authority = workspace / ({"team": "teams/teams.json", "policy": "agents/agents.json",
        "acl_scoped": "teams/team-a/knowledge/knowledge_bases.json", "acl_alias": "teams/team-a/knowledge/knowledge_bases.json"}[resource])
    if condition == "missing":
        authority.unlink()
    elif condition == "bad_json":
        authority.write_text("{broken", encoding="utf-8")
    elif condition == "bad_shape":
        value = json.loads(authority.read_text(encoding="utf-8"))
        if resource == "team":
            value["teams"][0]["members"] = "invalid"
        elif resource == "policy":
            value["agents"][0]["toolPolicy"] = "invalid"
        else:
            value["knowledgeBases"][0]["acl"] = "invalid"
        authority.write_text(json.dumps(value), encoding="utf-8")
    generated = workspace / "tool_registry/generated_tools.json"
    if condition in {"missing_registry", "missing_registry_source_changed"}:
        generated.unlink()
    elif condition == "bad_registry":
        generated.write_text("{broken", encoding="utf-8")
    elif condition in {"broken_registry_leaf_symlink", "linked_registry_parent_missing_file"}:
        generated.unlink()
        try:
            if condition == "broken_registry_leaf_symlink":
                generated.symlink_to(generated.parent / "missing-manifest.json")
                assert generated.is_symlink() and not generated.exists()
            else:
                generated.parent.rmdir()
                target = workspace / "registry-link-target"
                target.mkdir()
                generated.parent.symlink_to(target, target_is_directory=True)
                assert generated.parent.is_symlink() and not generated.exists()
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("Windows symbolic-link creation requires an unavailable privilege")
            raise
    native = SimpleNamespace(project_root=root, _owners=lambda: directory,
        _editable=lambda agent: NativeAgentGateway._editable(None, agent),
        _control_store=lambda: SimpleNamespace(repository=SimpleNamespace(
            get_current_agent_config=lambda _id: {"configRevisionId": "current", "config": canonical_agent_config_payload(raw)})))
    control = AssetControl(native)
    def forbidden(*_args, **_kwargs):
        pytest.fail("Operator read invoked native hydration, initialization, seeding or a writer")
    for name in ("get_agent", "list_agents", "load_state", "save_state", "repair_agent_directory"):
        monkeypatch.setattr(directory, name, forbidden)
    monkeypatch.setattr(team_service, "_load_index", forbidden)
    monkeypatch.setattr(team_service, "list_teams_compact", forbidden)
    monkeypatch.setattr(developer_sandbox, "_ensure_active_state", forbidden)
    monkeypatch.setattr(developer_sandbox, "seeded_sandbox_workspace_path", forbidden)
    monkeypatch.setattr(developer_sandbox, "sandboxed_workspace_path", forbidden)
    # Keep real snapshot/path/authority reading and native descriptor assembly;
    # dependency probes are facts, not permission to start background refresh.
    import tools.web_search_tool as web_search
    monkeypatch.setattr(web_search, "autoglm_search_tool_availability", forbidden)
    def inventory():
        result = {}
        for path in tmp_path.rglob("*"):
            info = path.lstat()
            content = (os.readlink(path) if stat.S_ISLNK(info.st_mode)
                       else path.read_bytes() if stat.S_ISREG(info.st_mode) else None)
            result[str(path.relative_to(tmp_path))] = (info.st_mode, info.st_mtime_ns, content)
        return result
    def after_manifest_mutation(previous):
        current = inventory()
        allowed = {str(path.relative_to(tmp_path)) for path in (generated, generated.parent)}
        assert {key: value for key, value in current.items() if key not in allowed} == {
            key: value for key, value in previous.items() if key not in allowed}
        return current
    before = inventory()
    deleted = []
    if condition == "registry_deleted_during_read":
        original_open = Path.open
        def delete_manifest_on_open(path, *args, **kwargs):
            nonlocal before
            mode = args[0] if args else kwargs.get("mode", "r")
            # Match the lexical file; resolving would erase precisely the alias
            # boundary exercised by the other optional-catalog cases.
            if path == generated and mode == "rb" and not deleted:
                assert path.is_file()
                path.unlink()
                deleted.append(path)
                before = after_manifest_mutation(before)
            return original_open(path, *args, **kwargs)
        monkeypatch.setattr(Path, "open", delete_manifest_on_open)
    operation = {"team": lambda: control.read_team("team-a"),
        "policy": lambda: control.read_tool_policy("agent-a"),
        "acl_scoped": lambda: control.read_knowledge_acl("team:team-a:kb-a"),
        "acl_alias": lambda: control.read_knowledge_acl("kb-a")}[resource]
    with server_operator_scope("operator-test", roles=("operator",)):
        if condition in {"registry_source_changed", "missing_registry_source_changed"}:
            first = operation()
            assert inventory() == before
            assert "cli_tool" in first["visibleTools"]
            generated.write_text(json.dumps({"schemaVersion": 1, "tools": [{"id": "dynamic_tool",
                "name": "dynamic_tool", "status": "validated", "validated": True, "enabled": True,
                "argsSchema": {"type": "object", "properties": {}}}]}), encoding="utf-8")
            before = after_manifest_mutation(before)
            second = operation()
            assert inventory() == before
            assert second["registryVersion"] == first["registryVersion"]
            assert second["registryFingerprint"] != first["registryFingerprint"]
            with pytest.raises(ManagementError) as stale:
                control.update_tool_policy(_policy_parameters(first, maxCallsPerTurn=27))
            assert stale.value.code == "STATE_CONFLICT"
        elif condition in {"existing", "missing_registry"}:
            result = operation()
            assert result["untrustedContent"] is True
            if condition == "missing_registry":
                assert "cli_tool" in result["visibleTools"]
                assert not generated.exists()
        else:
            with pytest.raises(ManagementError) as unavailable:
                operation()
            assert unavailable.value.code.endswith("UNAVAILABLE")
    if condition == "registry_deleted_during_read":
        assert deleted == [generated]
    assert inventory() == before
