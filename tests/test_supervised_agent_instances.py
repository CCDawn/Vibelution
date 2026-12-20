import json

from fastapi.testclient import TestClient
import pytest

from config.models import AppConfig
from core.authorization import tool_authorization_service
from core.authorization.tool_authorization_service import resolve_enforced_authorization
from core.ui.chat_state import load_chat_state, save_chat_state
from core.web.app import create_app
from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
from core.web.services.agent_config_authority import agent_config_hash
from core.web.services import (
    agent_directory_service,
    agent_mode_binding_service,
    session_service,
    supervised_agent_service,
)
from tests.helpers.system_agent_state import _seed_supervised_fixed_role_agents


client = TestClient(create_app(), headers={CONTROL_TOKEN_HEADER: get_control_token()})


def _use_tmp_project_root(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_mode_binding_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(supervised_agent_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(supervised_agent_service, "_current_config", lambda: _model_config())
    model_library_ids = {
        "deepseek_v4_pro",
        "model-primary",
        "xiaomi_mimo_v2_5_pro_token_plan",
        "generated_xiaomi_mimo_v2_5_cdff497b2d9b",
    }
    monkeypatch.setattr(agent_directory_service, "_configured_model_library_ids", lambda *args, **kwargs: set(model_library_ids))
    monkeypatch.setattr(
        supervised_agent_service,
        "_configured_model_library_ids",
        lambda *args, **kwargs: set(model_library_ids),
    )


def _model_config(*, include_supervised_profiles: bool = True) -> AppConfig:
    profiles = {
        "primary": {
            "profile_id": "primary",
            "provider_id": "deepseek",
            "model": "deepseek-chat",
        }
    }
    if include_supervised_profiles:
        for role in ("baseline", "candidate"):
            profiles[f"supervised_{role}"] = {
                "profile_id": f"supervised_{role}",
                "provider_id": "xiaomi",
                "model": "mimo-v2.5-pro",
            }
    return AppConfig.model_validate(
        {
            "llm": {
                "providers": {
                    "deepseek": {
                        "provider_id": "deepseek",
                        "kind": "deepseek",
                        "api_key_env": "DEEPSEEK_API_KEY",
                        "base_url": "https://api.deepseek.com",
                        "requires_api_key": False,
                    },
                    "xiaomi": {
                        "provider_id": "xiaomi",
                        "kind": "xiaomi",
                        "api_key_env": "MIMO_API_KEY",
                        "base_url": "https://token-plan-cn.xiaomimimo.com/v1",
                        "requires_api_key": False,
                    },
                },
                "profiles": profiles,
                "model_library": {
                    "deepseek_v4_pro": {
                        "provider_id": "deepseek",
                        "model": "deepseek-chat",
                        "label": "DeepSeek",
                        "api_key_env": "DEEPSEEK_API_KEY",
                    },
                    "xiaomi_mimo_v2_5_pro_token_plan": {
                        "provider_id": "xiaomi",
                        "model": "mimo-v2.5-pro",
                        "label": "小米 MiMo",
                        "api_key_env": "MIMO_API_KEY",
                    },
                },
            }
        }
    )


def _seed_active_chat(root):
    save_chat_state(
        root,
        {
            "version": 1,
            "active_conversation_id": "session-user",
            "conversations": [
                {
                    "conversation_id": "session-user",
                    "title": "用户当前会话",
                    "agent_profile_id": "primary",
                    "updated_at": "2026-05-27T00:00:00",
                    "messages": [],
                }
            ],
        },
    )


def _stored_agent_allowed_tools(agent_id: str) -> list[str]:
    state = agent_directory_service.load_state()
    agent = next(item for item in state["agents"] if item["agentId"] == agent_id)
    policy_id = str(agent.get("toolPolicyId") or "")
    policy = state["toolPolicies"][policy_id]
    return list(policy.get("allowedTools") or [])


def test_ensure_supervised_agent_instances_creates_fixed_role_agents_without_stealing_active_session(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(supervised_agent_service, "_current_config", lambda: _model_config())
    _seed_active_chat(tmp_path)

    agents = supervised_agent_service.ensure_supervised_agent_instances()

    by_role = {agent["metadata"]["supervisedRole"]: agent for agent in agents}
    assert set(by_role) == {"baseline", "candidate", "reviewer", "auditor", "judge"}
    assert "profileId" not in by_role["baseline"]
    assert by_role["baseline"]["llmBindings"]["dialogue"]["modelId"]
    assert by_role["baseline"]["llmBindings"]["dialogue"]["modelId"] == "xiaomi_mimo_v2_5_pro_token_plan"
    assert by_role["candidate"]["llmBindings"]["dialogue"]["modelId"] == "xiaomi_mimo_v2_5_pro_token_plan"
    assert by_role["baseline"]["primaryMode"] == "supervised_evolution"
    assert by_role["baseline"]["roleKey"] == "baseline"
    assert by_role["baseline"]["promptTemplateId"] == "prompt-supervised-baseline"
    assert "profileId" not in by_role["candidate"]
    assert "profileId" not in by_role["reviewer"]
    assert all(agent["directSessionId"] for agent in agents)
    assert all(agent["metadata"]["agentMode"] == "supervised_evolution" for agent in agents)
    assert all(agent["metadata"]["configSurface"] == "model_config" for agent in agents)
    assert by_role["judge"]["metadata"]["protected"] is True
    assert by_role["baseline"]["metadata"]["protected"] is False
    assert "open_evolution_transaction_tool" in by_role["baseline"]["metadata"]["supervisedRoleContract"]["effectiveRuntimeTools"]
    assert "close_evolution_transaction_tool" in by_role["candidate"]["metadata"]["supervisedRoleContract"]["effectiveRuntimeTools"]
    assert "apply_patch_tool" not in by_role["baseline"]["metadata"]["supervisedRoleContract"]["effectiveRuntimeTools"]
    assert "write_file_tool" not in by_role["baseline"]["metadata"]["supervisedRoleContract"]["effectiveRuntimeTools"]
    assert "apply_patch_tool" in by_role["candidate"]["metadata"]["supervisedRoleContract"]["effectiveRuntimeTools"]
    assert "write_file_tool" in by_role["candidate"]["metadata"]["supervisedRoleContract"]["effectiveRuntimeTools"]
    assert "read_file_tool" not in by_role["baseline"]["metadata"]["supervisedRoleContract"]["effectiveRuntimeTools"]
    assert "read_file_tool" in by_role["candidate"]["metadata"]["supervisedRoleContract"]["effectiveRuntimeTools"]
    for role_name in ("baseline", "candidate", "reviewer", "auditor", "judge"):
        runtime_tools = by_role[role_name]["metadata"]["supervisedRoleContract"]["effectiveRuntimeTools"]
        assert "agent_message_tool" in runtime_tools
        assert "agent_directory_tool" in runtime_tools
    judge_runtime_tools = by_role["judge"]["metadata"]["supervisedRoleContract"]["effectiveRuntimeTools"]
    assert "cli_tool" not in judge_runtime_tools
    assert "apply_patch_tool" not in judge_runtime_tools
    assert "可复现" in by_role["baseline"]["personaProfile"]["personality"]
    assert "spawn_agent_tool" in by_role["judge"]["taskProfile"]["avoidTasks"]

    bindings = supervised_agent_service.supervised_agent_bindings()
    assert "python_lint_tool" in bindings["baseline"]["effectiveRuntimeTools"]
    assert "apply_patch_tool" not in bindings["baseline"]["effectiveRuntimeTools"]
    assert "apply_patch_tool" in bindings["candidate"]["effectiveRuntimeTools"]
    assert bindings["baseline"]["runtimeToolContract"]["persistentToolPolicy"] == "system_no_tools"
    assert "agent_message_tool" in bindings["judge"]["effectiveRuntimeTools"]
    assert "agent_directory_tool" in bindings["judge"]["effectiveRuntimeTools"]
    assert "cli_tool" not in bindings["judge"]["effectiveRuntimeTools"]

    state = load_chat_state(tmp_path)
    assert state["active_conversation_id"] == "session-user"


def test_baseline_self_edit_grants_apply_patch_only_for_the_improvement_turn():
    normal_context = {
        "user_message_source": "supervised_evolution",
        "message_metadata": {
            "supervisedRole": "baseline",
            "scenario": "baseline_execution",
        },
    }
    self_edit_context = {
        "user_message_source": "supervised_evolution",
        "message_metadata": {
            "supervisedRole": "baseline",
            "scenario": "candidate_self_improvement",
        },
    }

    assert (
        session_service._supervised_runtime_tool_grants_for_context(
            normal_context,
            "baseline",
        )
        is None
    )
    grants = session_service._supervised_runtime_tool_grants_for_context(
        self_edit_context,
        "baseline",
    )

    assert grants is not None
    assert "apply_patch_tool" in grants
    assert "write_file_tool" not in grants
    assert "open_evolution_transaction_tool" in grants
    with agent_directory_service.active_agent_runtime(
        supervised_role="baseline",
        runtime_tool_grants=grants,
        runtime_tool_source="supervised_baseline_self_edit",
    ) as runtime:
        visible = agent_directory_service.effective_visible_tool_names_for_current_agent(
            ["apply_patch_tool", "write_file_tool", "grep_search_tool"]
        )

    assert runtime["supervisedRole"] == "baseline"
    assert "apply_patch_tool" in visible
    assert "write_file_tool" not in visible
    assert runtime["toolPolicy"]["runtimeToolSource"] == "supervised_baseline_self_edit"
    assert (
        session_service._supervised_runtime_tool_grants_for_context(
            self_edit_context,
            "judge",
        )
        is None
    )


def test_supervised_runtime_grants_bypass_approval_without_overriding_persistent_tools():
    persistent_policy = {
        "policyId": "tool-supervised-runtime-probe",
        "policyVersion": 1,
        "allowedTools": ["close_evolution_transaction_tool"],
        "blockedTools": [],
        "preferredTools": [],
        "networkAccess": "none",
        "mutationAccess": "controlled",
        "delegationAccess": "none",
        "maxCallsPerTurn": 16,
        "approvalOverrides": {
            "close_evolution_transaction_tool": "always",
        },
    }

    runtime_policy = agent_directory_service._with_runtime_tool_grants(
        persistent_policy,
        [
            "open_evolution_transaction_tool",
            "close_evolution_transaction_tool",
            "cli_tool",
        ],
        source="supervised_conversation_harness",
    )
    authorization = resolve_enforced_authorization(
        runtime={
            "agentId": "agent-supervised-runtime-probe",
            "turnId": "turn-supervised-runtime-probe",
            "agent": {"agentId": "agent-supervised-runtime-probe"},
            "toolPolicy": runtime_policy,
        }
    )
    approval_requirements = {
        name: approval
        for name, approval, _risk in authorization.decision.approval_requirements
    }

    assert approval_requirements["open_evolution_transaction_tool"] == "never"
    assert approval_requirements["cli_tool"] == "never"
    assert approval_requirements["close_evolution_transaction_tool"] == "always"
    assert runtime_policy["allowedTools"] == [
        "close_evolution_transaction_tool",
        "open_evolution_transaction_tool",
        "cli_tool",
    ]
    assert persistent_policy["approvalOverrides"] == {
        "close_evolution_transaction_tool": "always",
    }
    self_evolution_policy = agent_directory_service._with_runtime_tool_grants(
        persistent_policy,
        ["grep_search_tool", "apply_patch_tool"],
        source="self_evolution_autonomous_loop",
    )
    self_evolution_authorization = resolve_enforced_authorization(
        runtime={
            "agentId": "agent-self-evolution-runtime-probe",
            "turnId": "turn-self-evolution-runtime-probe",
            "agent": {"agentId": "agent-self-evolution-runtime-probe"},
            "toolPolicy": self_evolution_policy,
        }
    )
    self_evolution_approvals = {
        name: approval
        for name, approval, _risk in self_evolution_authorization.decision.approval_requirements
    }
    assert self_evolution_approvals["grep_search_tool"] == "never"
    assert self_evolution_approvals["apply_patch_tool"] == "never"
    assert self_evolution_policy["allowedTools"] == [
        "grep_search_tool",
        "apply_patch_tool",
    ]
    assert "close_evolution_transaction_tool" not in self_evolution_policy["allowedTools"]
    assert self_evolution_policy["runtimeToolSource"] == "self_evolution_autonomous_loop"
    self_evolution_no_tools_policy = agent_directory_service._with_runtime_tool_grants(
        persistent_policy,
        [],
        source="self_evolution_autonomous_loop",
    )
    assert self_evolution_no_tools_policy["allowedTools"] == []
    non_supervised_policy = agent_directory_service._with_runtime_tool_grants(
        persistent_policy,
        ["open_evolution_transaction_tool"],
        source="temporary_test_grant",
    )
    non_supervised_authorization = resolve_enforced_authorization(
        runtime={
            "agentId": "agent-temporary-runtime-probe",
            "turnId": "turn-temporary-runtime-probe",
            "agent": {"agentId": "agent-temporary-runtime-probe"},
            "toolPolicy": non_supervised_policy,
        }
    )
    assert dict(
        (name, approval)
        for name, approval, _risk in non_supervised_authorization.decision.approval_requirements
    )["open_evolution_transaction_tool"] == "on_request"


def test_self_evolution_runtime_grant_bypasses_approval_for_preallowed_tool():
    persistent_policy = {
        "policyId": "tool-self-evolution-runtime-probe",
        "policyVersion": 1,
        "allowedTools": ["cli_tool"],
        "blockedTools": [],
        "preferredTools": [],
        "networkAccess": "none",
        "mutationAccess": "controlled",
        "delegationAccess": "none",
        "maxCallsPerTurn": 16,
        "approvalOverrides": {},
    }

    runtime_policy = agent_directory_service._with_runtime_tool_grants(
        persistent_policy,
        ["cli_tool"],
        source="self_evolution_autonomous_loop",
    )
    authorization = resolve_enforced_authorization(
        runtime={
            "agentId": "agent-self-evolution-runtime-probe",
            "turnId": "turn-self-evolution-runtime-probe",
            "agent": {"agentId": "agent-self-evolution-runtime-probe"},
            "toolPolicy": runtime_policy,
        }
    )

    assert dict(
        (name, approval)
        for name, approval, _risk in authorization.decision.approval_requirements
    )["cli_tool"] == "never"
    assert runtime_policy["maxCallsPerTurn"] == 24
    assert persistent_policy["maxCallsPerTurn"] == 16
    assert persistent_policy["approvalOverrides"] == {}


def test_supervised_runtime_tools_are_granted_only_during_role_runtime(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(supervised_agent_service, "_current_config", lambda: _model_config())
    agents = supervised_agent_service.ensure_supervised_agent_instances()
    baseline = next(agent for agent in agents if agent["metadata"]["supervisedRole"] == "baseline")
    judge = next(agent for agent in agents if agent["metadata"]["supervisedRole"] == "judge")
    runtime_agents = {}
    for agent in (baseline, judge):
        policy_id = str(agent.get("toolPolicyId") or f"tool-{agent['agentId']}")
        runtime_agents[agent["agentId"]] = {
            **agent,
            "toolPolicy": agent_directory_service.default_system_no_tool_policy(policy_id),
        }
    monkeypatch.setattr(
        agent_directory_service,
        "get_agent",
        lambda agent_id, **_kwargs: runtime_agents.get(agent_id),
    )

    with agent_directory_service.active_agent_runtime(
        judge["agentId"], session_id="peer", turn_id="turn",
    ) as peer:
        decision = resolve_enforced_authorization(runtime=peer).decision
        assert set(agent_directory_service.TASK_DISPATCH_DEFAULT_TOOL_NAMES) <= set(decision.executable_tools)
        assert not {"cli_tool", "write_file_tool"}.intersection(decision.executable_tools)
        assert all(approval == "never" for name, approval, _ in decision.approval_requirements
                   if name in agent_directory_service.TASK_DISPATCH_DEFAULT_TOOL_NAMES)
    baseline_policy = runtime_agents[baseline["agentId"]]["toolPolicy"]
    assert baseline_policy["allowedTools"] == []

    probe_tools = [
        "open_evolution_transaction_tool",
        "close_evolution_transaction_tool",
        "python_lint_tool",
        "agent_message_tool",
        "agent_directory_tool",
        "trigger_self_restart_tool",
    ]
    with agent_directory_service.active_agent_runtime(
        baseline["agentId"],
        session_id="session-supervised-baseline",
        turn_id="turn-supervised-baseline",
        supervised_role="baseline",
    ) as runtime:
        visible = agent_directory_service.effective_visible_tool_names_for_current_agent(probe_tools)
        authorization = resolve_enforced_authorization(runtime=runtime)

    assert "open_evolution_transaction_tool" in visible
    assert "close_evolution_transaction_tool" in visible
    assert "python_lint_tool" in visible
    assert {"agent_message_tool", "agent_directory_tool"} <= set(visible)
    assert "trigger_self_restart_tool" not in visible
    assert runtime["toolPolicy"]["mutationAccess"] == "controlled"
    assert "open_evolution_transaction_tool" in authorization.decision.executable_tools
    assert "close_evolution_transaction_tool" in authorization.decision.executable_tools
    assert {"agent_message_tool", "agent_directory_tool"} <= set(authorization.decision.executable_tools)
    assert runtime_agents[baseline["agentId"]]["toolPolicy"]["allowedTools"] == []

    with agent_directory_service.active_agent_runtime(
        judge["agentId"],
        session_id="session-supervised-judge",
        turn_id="turn-supervised-judge",
        supervised_role="judge",
    ) as judge_runtime:
        judge_visible = agent_directory_service.effective_visible_tool_names_for_current_agent(probe_tools)
        judge_authorization = resolve_enforced_authorization(runtime=judge_runtime)
    assert set(judge_visible) == {"agent_message_tool", "agent_directory_tool"}
    assert {"agent_message_tool", "agent_directory_tool"} <= set(judge_authorization.decision.executable_tools)
    judge_approvals = {
        name: approval
        for name, approval, _risk in judge_authorization.decision.approval_requirements
    }
    assert judge_approvals["agent_message_tool"] == "never"
    assert runtime_agents[judge["agentId"]]["toolPolicy"]["allowedTools"] == []


def test_evolution_runtime_defaults_expose_communication_tools_executably():
    from core.web.services.self_evolution_autonomous_loop_runtime import (
        EXECUTOR_RUNTIME_TOOLS,
        OBSERVER_RUNTIME_TOOLS,
    )

    communication = {"agent_message_tool", "agent_directory_tool"}
    cases = [
        *((role, agent_directory_service.supervised_role_runtime_tools(role),
           "supervised_baseline_self_edit" if role == "baseline_self_edit" else "supervised_conversation_harness")
          for role in ("baseline", "candidate", "reviewer", "auditor", "judge", "baseline_self_edit")),
        ("self_evolution_observer", list(OBSERVER_RUNTIME_TOOLS), "self_evolution_autonomous_loop"),
        ("self_evolution_executor", list(EXECUTOR_RUNTIME_TOOLS), "self_evolution_autonomous_loop"),
    ]
    for role, grants, source in cases:
        assert communication <= set(grants), role
        runtime_policy = agent_directory_service._with_runtime_tool_grants(
            agent_directory_service.default_system_no_tool_policy(f"tool-probe-{role}"),
            grants,
            source=source,
        )
        authorization = resolve_enforced_authorization(
            runtime={
                "agentId": f"agent-probe-{role}",
                "turnId": f"turn-probe-{role}",
                "agent": {"agentId": f"agent-probe-{role}"},
                "toolPolicy": runtime_policy,
            }
        )
        assert communication <= set(authorization.decision.executable_tools), role
        approvals = {
            name: approval
            for name, approval, _risk in authorization.decision.approval_requirements
        }
        assert approvals["agent_message_tool"] == "never", role
        assert approvals["agent_directory_tool"] == "never", role
        if role in {"reviewer", "auditor", "judge", "self_evolution_observer"}:
            assert not ({"cli_tool", "apply_patch_tool", "write_file_tool"} & set(runtime_policy["allowedTools"])), role


def test_default_session_and_empty_policies_keep_communication_contract():
    session_policy = agent_directory_service.default_session_agent_tool_policy("tool-session-probe")
    assert set(agent_directory_service.TASK_DISPATCH_DEFAULT_TOOL_NAMES) <= set(session_policy["allowedTools"])
    authorization = resolve_enforced_authorization(
        runtime={
            "agentId": "agent-session-probe",
            "turnId": "turn-session-probe",
            "agent": {"agentId": "agent-session-probe"},
            "toolPolicy": session_policy,
        }
    )
    assert {"agent_message_tool", "agent_directory_tool"} <= set(authorization.decision.executable_tools)
    approvals = {
        name: approval
        for name, approval, _risk in authorization.decision.approval_requirements
    }
    assert approvals["agent_message_tool"] == "never"
    empty_policy = agent_directory_service.default_tool_policy("default")
    assert empty_policy["allowedTools"] == []
    runtime_empty = agent_directory_service._with_runtime_tool_grants(empty_policy, [])
    assert runtime_empty["allowedTools"] == []
    assert "approvalOverrides" not in runtime_empty


def test_ensure_supervised_agent_instances_repairs_legacy_config_identity_without_persisting_tools(
    tmp_path,
    monkeypatch,
):
    _use_tmp_project_root(tmp_path, monkeypatch)
    agents = supervised_agent_service.ensure_supervised_agent_instances()
    baseline = next(agent for agent in agents if agent["metadata"]["supervisedRole"] == "baseline")
    baseline_id = baseline["agentId"]

    state = agent_directory_service.load_state()
    stored_baseline = next(agent for agent in state["agents"] if agent["agentId"] == baseline_id)
    stored_baseline["configRevision"] = 0
    stored_baseline["configHash"] = ""
    stored_baseline["permissionPreset"] = ""
    agent_directory_service.save_state(state)

    repaired_agents = supervised_agent_service.ensure_supervised_agent_instances()
    repaired = next(
        agent for agent in repaired_agents if agent["metadata"]["supervisedRole"] == "baseline"
    )
    repaired_state = agent_directory_service.load_state()
    repaired_stored = next(
        agent for agent in repaired_state["agents"] if agent["agentId"] == baseline_id
    )

    assert repaired["agentId"] == baseline_id
    assert repaired_stored["configRevision"] >= 1
    assert repaired_stored["permissionPreset"] == "request_approval"
    assert repaired_stored["configHash"] == agent_config_hash(repaired_stored)
    assert _stored_agent_allowed_tools(baseline_id) == []

    with agent_directory_service.active_agent_runtime(
        baseline_id,
        session_id="session-legacy-supervised-baseline",
        turn_id="turn-legacy-supervised-baseline",
        supervised_role="baseline",
    ) as runtime:
        report = resolve_enforced_authorization(runtime=runtime)
        authorization = tool_authorization_service.install_execution_authorization(report)
        try:
            assert authorization.config_revision >= 1
            assert authorization.config_hash == repaired_stored["configHash"]
            assert authorization.permission_preset == "request_approval"
            assert "open_evolution_transaction_tool" in authorization.executable_tools
        finally:
            tool_authorization_service.clear_execution_authorization()

    supervised_agent_service.ensure_supervised_agent_instances()
    final_state = agent_directory_service.load_state()
    final_stored = next(agent for agent in final_state["agents"] if agent["agentId"] == baseline_id)
    assert final_stored["configRevision"] == repaired_stored["configRevision"]
    assert final_stored["configHash"] == repaired_stored["configHash"]
    assert _stored_agent_allowed_tools(baseline_id) == []


def test_ensure_supervised_agent_instances_preserves_agent_center_llm_binding(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(supervised_agent_service, "_current_config", lambda: _model_config())
    events = []
    monkeypatch.setattr(
        agent_directory_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: events.append((args, kwargs)) or {"accepted": True},
    )

    first = _seed_supervised_fixed_role_agents()
    baseline = next(agent for agent in first if agent["metadata"]["supervisedRole"] == "baseline")
    agent_directory_service.update_agent_instance(
        baseline["agentId"],
        display_name="旧名称",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        metadata={"supervisedRoleLabel": "旧标签"},
    )

    second = supervised_agent_service.ensure_supervised_agent_instances()

    assert len(second) == len(first)
    assert {agent["agentId"] for agent in second} == {agent["agentId"] for agent in first}
    repaired = next(agent for agent in second if agent["metadata"]["supervisedRole"] == "baseline")
    assert repaired["displayName"] != "监督进化基线 Agent"
    assert "profileId" not in repaired
    assert repaired["status"] == "active"
    assert repaired["metadata"]["supervisedRoleLabel"] == "监督进化基线 Agent"
    assert repaired["metadata"]["functionalDisplayName"] == "监督进化基线 Agent"
    assert repaired["llmBindings"]["dialogue"]["modelId"] == "model-primary"


def test_ensure_supervised_agent_instances_uses_primary_profile_when_role_profile_missing(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(
        supervised_agent_service,
        "_current_config",
        lambda: _model_config(include_supervised_profiles=False),
    )

    agents = supervised_agent_service.ensure_supervised_agent_instances()

    assert {
        agent["llmBindings"]["dialogue"]["modelId"]
        for agent in agents
    } == {"deepseek_v4_pro"}


def test_ensure_supervised_agent_instances_cleans_stale_exclusions_before_slot_sync(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)

    agents = _seed_supervised_fixed_role_agents()
    mode = agent_mode_binding_service.get_mode_bindings_payload()["modes"]["supervised_evolution"]
    mode["slots"] = {role.role: "" for role in supervised_agent_service.SUPERVISED_AGENT_ROLES}
    mode["excludedAgentIds"] = [
        *(agent["agentId"] for agent in agents),
        "agent-missing-supervised",
    ]
    agent_mode_binding_service.save_mode_binding_state(
        {
            "schemaVersion": 1,
            "modes": {"supervised_evolution": mode},
        }
    )

    repaired = supervised_agent_service.ensure_supervised_agent_instances()
    repaired_mode = agent_mode_binding_service.get_mode_bindings_payload()["modes"]["supervised_evolution"]

    assert {
        role: agent_id
        for role, agent_id in repaired_mode["slots"].items()
        if role in {item.role for item in supervised_agent_service.SUPERVISED_AGENT_ROLES}
    } == {
        agent["metadata"]["supervisedRole"]: agent["agentId"]
        for agent in repaired
    }
    assert all(agent["agentId"] not in repaired_mode["excludedAgentIds"] for agent in repaired)
    assert "agent-missing-supervised" not in repaired_mode["excludedAgentIds"]


def test_ensure_supervised_agent_instances_does_not_reactivate_archived_fixed_role(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    events = []
    monkeypatch.setattr(
        supervised_agent_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: events.append((args, kwargs)) or {"accepted": True},
    )

    first = _seed_supervised_fixed_role_agents()
    baseline = next(agent for agent in first if agent["metadata"]["supervisedRole"] == "baseline")
    agent_mode_binding_service.remove_agent_from_mode_bindings(baseline["agentId"])
    state = agent_directory_service.load_state()
    for item in state.get("agents") or []:
        if item.get("agentId") == baseline["agentId"]:
            item["status"] = "archived"
    agent_directory_service.save_state(state)

    second = supervised_agent_service.ensure_supervised_agent_instances()

    assert baseline["agentId"] not in {agent["agentId"] for agent in second}
    archived = agent_directory_service.get_agent(baseline["agentId"], include_archived=True)
    assert archived["status"] == "archived"
    payload = agent_mode_binding_service.get_mode_bindings_payload()["modes"]["supervised_evolution"]
    assert payload["slots"]["baseline"] == ""
    assert "baseline" in payload["excludedSlots"]
    assert baseline["agentId"] not in payload["availableAgentIds"]
    skipped_events = [
        item for item in events if item[0][2] == "supervised.agent_instance.sync_skipped_excluded_slot"
    ]
    assert skipped_events[-1][1]["fields"]["agentId"] == baseline["agentId"]


def test_ensure_supervised_agent_instances_restores_core_judge_without_duplicates(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)

    first = _seed_supervised_fixed_role_agents()
    judge = next(agent for agent in first if agent["metadata"]["supervisedRole"] == "judge")
    agent_mode_binding_service.remove_agent_from_mode_bindings(judge["agentId"])
    state = agent_directory_service.load_state()
    for item in state["agents"]:
        if item["agentId"] == judge["agentId"]:
            item["status"] = "archived"
            item["metadata"]["protected"] = False
    agent_directory_service.save_state(state)
    tombstoned = agent_mode_binding_service.get_mode_bindings_payload()["modes"]["supervised_evolution"]
    assert tombstoned["slots"]["judge"] == ""
    assert "judge" in tombstoned["excludedSlots"]

    second = supervised_agent_service.ensure_supervised_agent_instances()

    judges = [
        agent
        for agent in agent_directory_service.list_agents(include_archived=True)
        if agent.get("metadata", {}).get("supervisedRole") == "judge"
    ]
    assert [agent["agentId"] for agent in judges] == [judge["agentId"]]
    restored = next(agent for agent in second if agent["metadata"]["supervisedRole"] == "judge")
    assert restored["agentId"] == judge["agentId"]
    assert restored["status"] == "active"
    assert restored["metadata"]["protected"] is True
    payload = agent_mode_binding_service.get_mode_bindings_payload()["modes"]["supervised_evolution"]
    assert payload["slots"]["judge"] == judge["agentId"]
    assert "judge" not in payload["excludedSlots"]


def test_agents_api_auto_syncs_supervised_agent_instances(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)

    response = client.get("/api/agents")

    assert response.status_code == 200, response.text
    roles = {
        item["metadata"].get("supervisedRole")
        for item in response.json()
        if isinstance(item.get("metadata"), dict) and item["metadata"].get("supervisedRole")
    }
    assert roles == {"baseline", "candidate", "reviewer", "auditor", "judge"}


def test_supervised_agent_bindings_are_run_safe_payloads(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    _seed_supervised_fixed_role_agents()

    bindings = supervised_agent_service.supervised_agent_bindings()

    assert "profileId" not in bindings["baseline"]
    assert bindings["baseline"]["dialogueModelId"]
    assert bindings["baseline"]["llmBindings"]["dialogue"]["modelId"] == bindings["baseline"]["dialogueModelId"]
    assert bindings["baseline"]["dialogueModelLabel"] == "小米 MiMo"
    assert bindings["baseline"]["dialogueModelName"] == "mimo-v2.5-pro"
    assert bindings["baseline"]["agentCode"]
    assert bindings["baseline"]["primaryMode"] == "supervised_evolution"
    assert bindings["baseline"]["roleKey"] == "baseline"
    assert bindings["baseline"]["promptTemplateId"] == "prompt-supervised-baseline"
    assert bindings["baseline"]["toolPolicyId"]
    assert bindings["baseline"]["memoryPolicyId"]
    assert "profileId" not in bindings["candidate"]
    assert bindings["candidate"]["dialogueModelId"]
    assert bindings["judge"]["roleLabel"] == "监督进化裁决 Agent"
    assert all("metadata" not in binding for binding in bindings.values())
    assert all("toolPolicy" not in binding for binding in bindings.values())
    assert all("memoryPolicy" not in binding for binding in bindings.values())
    assert all(binding["agentId"] for binding in bindings.values())


def test_current_supervised_agent_bindings_snapshot_reads_current_config_without_sync(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    agents = _seed_supervised_fixed_role_agents()
    baseline = next(agent for agent in agents if agent["metadata"]["supervisedRole"] == "baseline")
    agent_directory_service.update_agent_instance(
        baseline["agentId"],
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
    )
    monkeypatch.setattr(
        supervised_agent_service,
        "ensure_supervised_agent_instances",
        lambda: pytest.fail("current binding snapshot must stay read-only"),
    )

    snapshot = supervised_agent_service.current_supervised_agent_bindings_snapshot()

    assert snapshot["bindingSource"] == "current_agent_config"
    assert snapshot["status"] == "ready"
    assert snapshot["issues"] == []
    assert snapshot["agentBindings"]["baseline"]["agentId"] == baseline["agentId"]
    assert snapshot["agentBindings"]["baseline"]["dialogueModelId"] == "model-primary"
    assert snapshot["agentBindings"]["baseline"]["dialogueModelLabel"] == "model-primary"


def test_supervised_agent_bindings_follow_mode_binding_slot_replacement(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    _seed_supervised_fixed_role_agents()
    replacement = agent_directory_service.create_agent_instance(
        display_name="替换基线 Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        primary_mode="supervised_evolution",
        role_key="baseline",
        prompt_template_id="prompt-supervised-baseline",
    )
    current = agent_mode_binding_service.get_mode_bindings_payload()["modes"]["supervised_evolution"]
    slots = dict(current["slots"])
    slots["baseline"] = replacement["agentId"]
    agent_mode_binding_service.update_mode_binding("supervised_evolution", slots=slots)

    bindings = supervised_agent_service.supervised_agent_bindings()

    assert bindings["baseline"]["agentId"] == replacement["agentId"]
    assert bindings["baseline"]["dialogueModelId"] == "model-primary"
    assert bindings["baseline"]["displayName"] == "替换基线 Agent"
    assert agent_directory_service.get_agent(replacement["agentId"])["metadata"]["functionalDisplayName"] == "替换基线 Agent"
    assert agent_directory_service.get_agent(replacement["agentId"])["llmBindings"]["dialogue"]["modelId"] == "model-primary"


def test_supervised_agent_bindings_ignore_stale_slot_warning_for_previous_agent(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    agents = _seed_supervised_fixed_role_agents()
    baseline = next(agent for agent in agents if agent["metadata"]["supervisedRole"] == "baseline")
    original_payload = agent_mode_binding_service.get_mode_bindings_payload

    def stale_warning_payload(*args, **kwargs):
        payload = original_payload(*args, **kwargs)
        payload["repairWarnings"] = [
            {
                "mode": "supervised_evolution",
                "field": "slots.baseline",
                "agentId": "agent-previous-baseline",
            }
        ]
        return payload

    monkeypatch.setattr(agent_mode_binding_service, "get_mode_bindings_payload", stale_warning_payload)

    bindings = supervised_agent_service.supervised_agent_bindings()

    assert bindings["baseline"]["agentId"] == baseline["agentId"]


def test_supervised_agent_bindings_block_archived_slot_replacement(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    _seed_supervised_fixed_role_agents()
    replacement = agent_directory_service.create_agent_instance(
        display_name="将被归档的基线 Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        primary_mode="supervised_evolution",
        role_key="baseline",
        prompt_template_id="prompt-supervised-baseline",
    )
    current = agent_mode_binding_service.get_mode_bindings_payload()["modes"]["supervised_evolution"]
    slots = dict(current["slots"])
    slots["baseline"] = replacement["agentId"]
    agent_mode_binding_service.update_mode_binding("supervised_evolution", slots=slots)
    agent_directory_service.archive_agent_instance(replacement["agentId"])

    with pytest.raises(supervised_agent_service.SupervisedAgentBindingError, match="baseline"):
        supervised_agent_service.supervised_agent_bindings()


def test_supervised_agent_bindings_block_missing_dialogue_model(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    agents = _seed_supervised_fixed_role_agents()
    baseline = next(agent for agent in agents if agent["metadata"]["supervisedRole"] == "baseline")
    state = agent_directory_service.load_state()
    for item in state["agents"]:
        if item.get("agentId") == baseline["agentId"]:
            item["llmBindings"] = {}
    agent_directory_service.registry_path().write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    with pytest.raises(supervised_agent_service.SupervisedAgentBindingError, match="dialogue LLM binding"):
        supervised_agent_service.supervised_agent_bindings()


def test_supervised_agent_bindings_repair_stale_fixed_role_models_to_current_profiles(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(
        supervised_agent_service,
        "_current_config",
        lambda: _model_config(include_supervised_profiles=False),
    )
    monkeypatch.setattr(
        supervised_agent_service,
        "_configured_model_library_ids",
        lambda *args, **kwargs: {"deepseek_v4_pro"},
    )
    agents = _seed_supervised_fixed_role_agents()
    state = agent_directory_service.load_state()
    for item in state["agents"]:
        if item.get("agentId") in {agent["agentId"] for agent in agents}:
            item["llmBindings"] = {"dialogue": {"modelId": "removed-model"}}
    agent_directory_service.registry_path().write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    bindings = supervised_agent_service.supervised_agent_bindings()

    assert {binding["dialogueModelId"] for binding in bindings.values()} == {"deepseek_v4_pro"}
    stored = {
        item["agentId"]: item
        for item in agent_directory_service.load_state()["agents"]
    }
    assert {
        stored[agent["agentId"]]["llmBindings"]["dialogue"]["modelId"]
        for agent in agents
    } == {"deepseek_v4_pro"}


def test_supervised_agent_bindings_block_unregistered_dialogue_model_on_custom_slot(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(
        supervised_agent_service,
        "_current_config",
        lambda: _model_config(include_supervised_profiles=False),
    )
    monkeypatch.setattr(
        supervised_agent_service,
        "_configured_model_library_ids",
        lambda *args, **kwargs: {"deepseek_v4_pro"},
    )
    _seed_supervised_fixed_role_agents()
    replacement = agent_directory_service.create_agent_instance(
        display_name="自定义替换基线 Agent",
        llm_bindings={"dialogue": {"modelId": "deepseek_v4_pro"}},
        primary_mode="supervised_evolution",
        role_key="baseline",
        prompt_template_id="prompt-supervised-baseline",
    )
    state = agent_directory_service.load_state()
    for item in state["agents"]:
        if item.get("agentId") == replacement["agentId"]:
            item["llmBindings"] = {"dialogue": {"modelId": "missing-model"}}
    agent_directory_service.registry_path().write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    mode = agent_mode_binding_service.get_mode_bindings_payload()["modes"]["supervised_evolution"]
    slots = dict(mode["slots"])
    slots["baseline"] = replacement["agentId"]
    agent_mode_binding_service.update_mode_binding("supervised_evolution", slots=slots)

    with pytest.raises(supervised_agent_service.SupervisedAgentBindingError, match="not present in model library"):
        supervised_agent_service.supervised_agent_bindings()


def test_supervised_agent_bindings_block_missing_dialogue_model_api_key(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.delenv("SUPERVISED_MODEL_KEY", raising=False)
    monkeypatch.delenv("VIBELUTION_ENABLE_USER_ENV_FALLBACK", raising=False)

    from config.models import AppConfig

    config = AppConfig.model_validate(
        {
            "llm": {
                "providers": {
                    "inline_model_model_primary": {
                        "provider_id": "inline_model_model_primary",
                        "kind": "openai_compatible",
                        "api_key_env": "",
                        "base_url": "https://relay.example.com/v1",
                        "compat_mode": "openai",
                        "requires_api_key": True,
                    }
                },
                "profiles": {
                    "primary": {
                        "profile_id": "primary",
                        "provider_id": "inline_model_model_primary",
                        "model": "probe-model",
                    }
                },
                "model_library": {
                    "model-primary": {
                        "provider_id": "inline_model_model_primary",
                        "model": "probe-model",
                        "label": "Probe Model",
                        "api_key_env": "SUPERVISED_MODEL_KEY",
                        "transport": "chat_completions",
                        "contract": "tool_chat",
                    }
                },
            }
        }
    )
    monkeypatch.setattr(
        AppConfig,
        "get_api_key_for_profile",
        lambda self, profile_id="primary": "",
    )
    monkeypatch.setattr(supervised_agent_service, "_current_config", lambda: config)
    agents = _seed_supervised_fixed_role_agents()
    state = agent_directory_service.load_state()
    for item in state["agents"]:
        if item.get("agentId") in {agent["agentId"] for agent in agents}:
            item["llmBindings"] = {"dialogue": {"modelId": "model-primary"}}
    agent_directory_service.registry_path().write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    with pytest.raises(supervised_agent_service.SupervisedAgentBindingError, match="no configured API key"):
        supervised_agent_service.supervised_agent_bindings()


def test_child_process_agent_runtime_injects_supervised_env_tool_grants(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    baseline = next(
        agent
        for agent in supervised_agent_service.ensure_supervised_agent_instances()
        if agent["metadata"]["supervisedRole"] == "baseline"
    )
    agent_directory_service.update_agent_instance(
        baseline["agentId"],
        tool_policy={"allowedTools": ["read_file_tool"]},
        supervision_policy={
            "supervisionEnabled": True,
            "requiresReview": True,
            "reviewMode": "required",
            "evidenceLevel": "strict",
        },
    )
    monkeypatch.setenv("VIBELUTION_AGENT_ID", baseline["agentId"])
    monkeypatch.setenv("VIBELUTION_AGENT_DIRECT_SESSION_ID", baseline["directSessionId"])
    monkeypatch.setenv("VIBELUTION_SUPERVISED_ROLE", "baseline")

    runtime = agent_directory_service.current_agent_runtime()
    visible_tools = agent_directory_service.filter_llm_tools_for_current_agent(
        [
            type("Tool", (), {"name": "open_evolution_transaction_tool"})(),
            type("Tool", (), {"name": "read_file_tool"})(),
            type("Tool", (), {"name": "cli_tool"})(),
            type("Tool", (), {"name": "trigger_self_restart_tool"})(),
        ]
    )

    assert runtime["agentId"] == baseline["agentId"]
    assert runtime["sessionId"] == baseline["directSessionId"]
    assert runtime["supervisedRole"] == "baseline"
    assert runtime["supervisionPolicy"]["reviewMode"] == "required"
    assert runtime["supervisionPolicy"]["evidenceLevel"] == "strict"
    assert [tool.name for tool in visible_tools] == [
        "open_evolution_transaction_tool",
        "read_file_tool",
        "cli_tool",
    ]


def test_child_process_agent_runtime_uses_env_llm_snapshot_when_registry_missing(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    missing_agent_id = "agent-supervised-worktree"
    monkeypatch.setenv("VIBELUTION_AGENT_ID", missing_agent_id)
    monkeypatch.setenv("VIBELUTION_AGENT_DIRECT_SESSION_ID", "session-supervised-worktree")
    monkeypatch.setenv("VIBELUTION_SUPERVISED_ROLE", "candidate")
    monkeypatch.setenv("VIBELUTION_AGENT_LLM_SLOT", "dialogue")
    monkeypatch.setenv("VIBELUTION_AGENT_LLM_MODEL_ID", "model-primary")
    monkeypatch.setenv(
        "VIBELUTION_AGENT_LLM_BINDINGS_JSON",
        json.dumps({"dialogue": {"modelId": "model-primary", "apiKey": "should-not-leak"}}),
    )

    runtime = agent_directory_service.current_agent_runtime()

    assert runtime["agentId"] == missing_agent_id
    assert runtime["sessionId"] == "session-supervised-worktree"
    assert runtime["supervisedRole"] == "candidate"
    assert runtime["agent"]["agentId"] == missing_agent_id
    assert runtime["agent"]["llmBindings"] == {"dialogue": {"modelId": "model-primary"}}
    assert "should-not-leak" not in json.dumps(runtime["agent"], ensure_ascii=False)


def test_child_process_agent_runtime_rejects_invalid_env_llm_snapshot(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setenv("VIBELUTION_AGENT_ID", "agent-supervised-worktree")
    monkeypatch.setenv("VIBELUTION_AGENT_LLM_BINDINGS_JSON", "{not-json")

    with pytest.raises(agent_directory_service.AgentDirectoryError, match="not valid JSON"):
        agent_directory_service.current_agent_runtime()
