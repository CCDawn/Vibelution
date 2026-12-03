import json

import pytest

from core.web.services.session.tool_approvals import _assistant_management_summary


def _arguments():
    return {
        "project_id": "project-a", "request_id": "team-run-a", "name": "文档验证团队", "goal": "核对文档",
        "blueprint": {"members": [
            {"member_key": "research", "display_name": "资料员", "role": "查证", "mission": "找源材料",
             "model_id": "provider/research-model", "capability_preset": "research_v1"},
            {"member_key": "report", "display_name": "整理员", "role": "汇总", "mission": "整理最终结果",
             "model_id": "provider/report-model", "capability_preset": "analysis_v1", "max_calls_per_turn": 1},
        ]},
    }


def _summary(arguments):
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)
    return _assistant_management_summary({"action": "team_run", "arguments_json": raw})


def test_blueprint_approval_uses_the_exact_native_member_configuration(monkeypatch):
    from core.web.services.external_management.team_blueprint_contracts import TeamBlueprint, member_configuration

    monkeypatch.setattr("core.infrastructure.native_runtime.is_launcher_assistant_process", lambda: True)
    arguments = _arguments()
    summary = _summary(arguments)
    assert summary["assistantTargets"] == {"project_id": "project-a", "request_id": "team-run-a", "name": "文档验证团队"}
    assert summary["assistantDetailsOmitted"] is True
    plan = summary["assistantPlan"]
    assert {key: value for key, value in plan.items() if key != "members"} == {
        "blueprintVersion": 1, "memberCount": 2, "workflow": "查证 → 汇总", "goalPreview": "核对文档",
        "startsImmediately": True, "automaticRecovery": False, "localIntegration": False,
    }
    blueprint = TeamBlueprint.model_validate(arguments["blueprint"])
    for member, projected in zip(blueprint.members, plan["members"], strict=True):
        config = member_configuration(member.model_dump())
        assert projected == {
            "memberKey": member.member_key, "displayName": member.display_name, "role": member.role,
            "modelId": member.model_id, "capabilityPreset": member.capability_preset,
            "tools": config["tool_policy"]["allowedTools"], "permissionPreset": config["permission_preset"],
            "maxCallsPerTurn": config["tool_policy"]["maxCallsPerTurn"],
            "approvalOverrides": config["tool_policy"].get("approvalOverrides", {}),
        }
        assert "mission" not in projected
        assert member.mission not in json.dumps(summary, ensure_ascii=False)


def test_research_tools_are_executable_without_individual_native_approval():
    from core.authorization import TurnToolGrant, evaluate_tool_policy, normalize_legacy_tool_policy
    from core.web.services import tool_catalog
    from core.web.services.external_management.team_blueprint_contracts import member_configuration
    from core.web.services.session.tool_approvals import authorize_or_wait

    member = _arguments()["blueprint"]["members"][0]
    config = member_configuration(member)
    tool_policy = config["tool_policy"]
    descriptors = [tool_catalog.build_tool_descriptor(name, args_schema={"type": "object"})
                   for name in tool_policy["allowedTools"]]
    policy = normalize_legacy_tool_policy({"policyId": "research-policy", **tool_policy},
                                          registered_tool_names=tool_policy["allowedTools"])
    grant = TurnToolGrant(turn_id="turn-1", source="session", approval_mode="never", denied_tools=(),
                          allowed_capabilities=tuple(sorted({cap for item in descriptors for cap in item.capabilities})))
    decision = evaluate_tool_policy(agent_id="research-agent", policy=policy, grant=grant, descriptors=descriptors,
                                    registry_version=1, registry_fingerprint="current-registry")
    effective_approvals = {name: (approval, risk) for name, approval, risk in decision.approval_requirements}
    for tool in ("web_search_tool", "web_fetch_tool", "paper_search_tool"):
        assert tool in decision.executable_tools
        approval, risk = effective_approvals[tool]
        assert approval == "never"
        outcome = authorize_or_wait(session_id="session-a", turn_id="turn-1", agent_id="research-agent", call_id=tool,
                                    tool_name=tool, tool_args={}, approval=approval, risk=risk, decision_fingerprint="policy",
                                    config_revision=1, config_hash="config", permission_preset=config["permission_preset"])
        assert (outcome.allowed, outcome.code, outcome.request_id) == (True, "approval_not_required", "")


def test_manual_approval_uses_the_frozen_summary_and_rejects_invalid_arguments(monkeypatch):
    from core.web.services.session import tool_approvals

    monkeypatch.setattr("core.infrastructure.native_runtime.is_launcher_assistant_process", lambda: True)
    monkeypatch.setattr(tool_approvals, "_REQUESTS", {})
    monkeypatch.setattr(tool_approvals, "_REQUEST_IDS_BY_CALL", {})
    monkeypatch.setattr(tool_approvals, "_record_approval_event", lambda *args, **kwargs: None)

    def request(arguments, call_id):
        tool_args = {"action": "team_run", "arguments_json": json.dumps(arguments)}
        tool = "personal_assistant_manage_tool"
        return tool_approvals._get_or_create_request(
            session_id="session-a", turn_id="turn-a", agent_id="assistant-a", call_id=call_id, tool_name=tool,
            approval="always", risk="execute", arguments_hash=tool_approvals._arguments_hash(tool_args),
            argument_summary=tool_approvals._argument_summary(tool, tool_args), session_grant_scope={}, session_grant_key="",
            host_grant_scope={}, decision_fingerprint="policy", config_revision=1, config_hash="config",
            permission_preset="request_approval", timeout_seconds=60,
        )

    arguments = _arguments()
    original = request(arguments, "valid")
    public = original.public_projection()
    public["argumentSummary"]["assistantPlan"]["members"][0]["modelId"] = "forged-model"
    assert original.public_projection()["argumentSummary"]["assistantPlan"]["members"][0]["modelId"] == "provider/research-model"
    arguments["blueprint"]["members"][0]["permission_preset"] = "full_access"
    invalid = request(arguments, "invalid")
    with pytest.raises(tool_approvals.ToolApprovalConflictError, match="cannot be verified"):
        tool_approvals.resolve_tool_approval_request("session-a", invalid.request_id, decision="accept")
    assert invalid.status == "pending"
    assert tool_approvals.resolve_tool_approval_request("session-a", invalid.request_id, decision="decline")["status"] == "declined"


@pytest.mark.parametrize("mutation", ["duplicate_member", "extra_member_permission", "invalid_preset", "invalid_budget",
    "blank_model", "unsafe_role", "unsafe_team_name", "unsafe_goal", "invalid_project", "missing_request", "duplicate_json_key",
    "unexpected_summary_fields"])
def test_blueprint_approval_rejects_malformed_or_unshowable_scope(monkeypatch, mutation):
    monkeypatch.setattr("core.infrastructure.native_runtime.is_launcher_assistant_process", lambda: True)
    arguments = _arguments()
    members = arguments["blueprint"]["members"]
    if mutation == "duplicate_member":
        members[1]["member_key"] = members[0]["member_key"]
    elif mutation == "extra_member_permission":
        members[0]["permission_preset"] = "read_only"
    elif mutation == "invalid_preset":
        members[0]["capability_preset"] = "unknown"
    elif mutation == "invalid_budget":
        members[0]["max_calls_per_turn"] = True
    elif mutation == "blank_model":
        members[0]["model_id"] = "   "
    elif mutation == "unsafe_role":
        members[0]["role"] = "恶意\u202e文字"
    elif mutation == "unsafe_team_name":
        arguments["name"] = "团队\u202e"
    elif mutation == "unsafe_goal":
        arguments["goal"] = "目标\u202e"
    elif mutation == "invalid_project":
        arguments["project_id"] = "project-a\n"
    elif mutation == "missing_request":
        del arguments["request_id"]
    elif mutation == "duplicate_json_key":
        arguments = '{"name":"another",' + json.dumps(arguments)[1:]
    elif mutation == "unexpected_summary_fields":
        arguments["assistantPlan"] = {"memberCount": 1}
    assert _summary(arguments) == {"assistantAction": "team_run", "assistantArgumentsInvalid": True}


@pytest.mark.parametrize("launcher", [False, True])
def test_legacy_team_run_keeps_the_original_template_approval(monkeypatch, launcher):
    monkeypatch.setattr("core.infrastructure.native_runtime.is_launcher_assistant_process", lambda: launcher)
    arguments = {"request_id": "team-run-a", "name": "验收组", "goal": "核对目标"}
    if launcher:
        arguments["project_id"] = "project-a"
    summary = _summary(arguments)
    assert summary["assistantTargets"]["template_id"] == "dev-team"
    assert summary["assistantPlan"] == {"memberCount": 4, "workflow": "planner, developer_a, developer_b, reviewer",
        "goalPreview": "核对目标", "startsImmediately": True, "automaticRecovery": False, "localIntegration": False}
