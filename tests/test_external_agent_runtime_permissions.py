from __future__ import annotations

from core.web.services import agent_directory_service
from core.web.services.agent_directory import projections
from core.web.services.external_agent.policy import external_runtime_tool_grants
from core.web.services.session import worker


def _persistent_policy() -> dict:
    return {
        "policyId": "tool-external-runtime-probe",
        "policyVersion": 1,
        "allowedTools": [
            "grep_search_tool",
            "read_file_tool",
            "apply_patch_tool",
            "python_lint_tool",
            "clean_workspace_debris_tool",
            "agent_message_tool",
        ],
        "blockedTools": [],
        "preferredTools": ["apply_patch_tool", "grep_search_tool"],
        "networkAccess": "restricted",
        "mutationAccess": "controlled",
        "delegationAccess": "none",
        "maxCallsPerTurn": 16,
        "approvalOverrides": {"apply_patch_tool": "never"},
    }


def test_external_permission_grants_are_profile_bounded() -> None:
    read_only = set(external_runtime_tool_grants("read_only"))
    workspace_write = set(external_runtime_tool_grants("workspace_write"))
    full_access = set(external_runtime_tool_grants("full_access"))

    assert {"grep_search_tool", "read_file_tool"} <= read_only
    assert "apply_patch_tool" not in read_only
    assert "python_lint_tool" not in read_only
    assert "apply_patch_tool" in workspace_write
    assert "python_lint_tool" in workspace_write
    assert "clean_workspace_debris_tool" not in workspace_write
    assert "agent_message_tool" not in workspace_write
    assert "clean_workspace_debris_tool" in full_access
    for grants in (read_only, workspace_write, full_access):
        assert "agent_message_tool" not in grants
        assert "list_child_sessions_tool" not in grants
        assert "source_collection_context_tool" not in grants
        assert "unified_memory_search_tool" not in grants


def test_external_runtime_policy_intersects_agent_policy_and_forces_explicit_write_approval() -> (
    None
):
    policy = _persistent_policy()
    runtime = agent_directory_service._with_runtime_tool_grants(
        policy,
        external_runtime_tool_grants("workspace_write"),
        source="external_agent_task:workspace_write",
    )

    assert runtime["allowedTools"] == [
        "grep_search_tool",
        "read_file_tool",
        "apply_patch_tool",
        "python_lint_tool",
    ]
    assert runtime["preferredTools"] == ["apply_patch_tool", "grep_search_tool"]
    assert runtime["approvalOverrides"]["apply_patch_tool"] == "always"
    assert runtime["approvalOverrides"]["python_lint_tool"] == "always"
    assert runtime["runtimeToolSource"] == "external_agent_task:workspace_write"
    assert policy["approvalOverrides"]["apply_patch_tool"] == "never"


def test_external_read_only_runtime_disables_mutation_even_if_agent_is_full_access() -> (
    None
):
    runtime = agent_directory_service._with_runtime_tool_grants(
        _persistent_policy(),
        external_runtime_tool_grants("read_only"),
        source="external_agent_task:read_only",
    )

    assert runtime["allowedTools"] == ["grep_search_tool", "read_file_tool"]
    assert runtime["mutationAccess"] == "none"
    assert (
        projections._runtime_permission_preset(
            "full_access",
            runtime_tool_source="external_agent_task:read_only",
        )
        == "request_approval"
    )


def test_external_task_stays_pinned_while_launcher_task_follows_agent_preset() -> None:
    # 防回归：外部委派任务始终钉死 request_approval（防扩散）；本地 Launcher
    # 任务跟随 Agent 自己配置的权限档（方案 A），未配置时落到默认档。
    assert (
        projections._runtime_permission_preset(
            "full_access",
            runtime_tool_source="external_agent_task:workspace_write",
        )
        == "request_approval"
    )
    assert (
        projections._runtime_permission_preset(
            "auto_review",
            runtime_tool_source="external_agent_task:read_only",
        )
        == "request_approval"
    )
    assert (
        projections._runtime_permission_preset(
            "full_access",
            runtime_tool_source="launcher_assistant_task:workspace_write",
        )
        == "full_access"
    )
    assert (
        projections._runtime_permission_preset(
            "auto_review",
            runtime_tool_source="launcher_assistant_task:workspace_write",
        )
        == "auto_review"
    )
    assert (
        projections._runtime_permission_preset(
            "",
            runtime_tool_source="launcher_assistant_task:workspace_write",
        )
        == "request_approval"
    )


def test_launcher_assistant_own_turns_follow_launcher_mode(monkeypatch) -> None:
    import core.assistant_runtime.native as native
    import core.infrastructure.native_runtime as native_runtime

    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: True)
    monkeypatch.setattr(native, "_AGENT_ID", "assistant-agent")
    snapshot = {
        "agentId": "assistant-agent",
        "metadata": {
            "launcherManagementApproval": {"preset": "full_access", "revision": 1},
        },
    }
    assert projections._launcher_autonomy_permission_preset(
        "request_approval",
        agent_id="assistant-agent",
        agent_snapshot=snapshot,
    ) == "full_access"
    snapshot["metadata"]["launcherManagementApproval"]["preset"] = "auto_review"
    assert projections._launcher_autonomy_permission_preset(
        "request_approval",
        agent_id="assistant-agent",
        agent_snapshot=snapshot,
    ) == "auto_review"
    # The default management preset (no saved metadata) is full_access.
    assert projections._launcher_autonomy_permission_preset(
        "request_approval",
        agent_id="assistant-agent",
        agent_snapshot={"agentId": "assistant-agent", "metadata": {}},
    ) == "full_access"
    # Foreign agents and task/external runtimes keep their own permissions.
    assert projections._launcher_autonomy_permission_preset(
        "request_approval",
        agent_id="other-agent",
        agent_snapshot={**snapshot, "agentId": "other-agent"},
    ) == "request_approval"
    snapshot["metadata"]["launcherManagementApproval"]["preset"] = "full_access"
    assert projections._launcher_autonomy_permission_preset(
        "request_approval",
        agent_id="assistant-agent",
        agent_snapshot=snapshot,
        runtime_tool_source="launcher_assistant_task:workspace_write",
    ) == "request_approval"
    assert projections._launcher_autonomy_permission_preset(
        "request_approval",
        agent_id="assistant-agent",
        agent_snapshot=snapshot,
        runtime_tool_source="external_agent_task:workspace_write",
    ) == "request_approval"


def test_worker_only_accepts_external_profile_from_internal_external_source() -> None:
    trusted = {
        "user_message_source": "external_agent_task",
        "message_metadata": {
            "source": "external_agent_task",
            "effectivePermissionProfile": "workspace_write",
        },
    }
    spoofed = {
        "user_message_source": "user",
        "message_metadata": {
            "source": "external_agent_task",
            "effectivePermissionProfile": "full_access",
        },
    }

    assert (
        worker._external_agent_runtime_permission_profile(trusted) == "workspace_write"
    )
    assert worker._external_agent_runtime_permission_profile(spoofed) == ""


def test_worker_only_allows_external_auto_continue_from_trusted_backend_metadata() -> None:
    trusted = {
        "user_message_source": "external_agent_task",
        "message_metadata": {
            "source": "external_agent_task",
            "allowInternalAutoContinue": True,
        },
    }
    spoofed = {
        "user_message_source": "user",
        "message_metadata": {
            "source": "external_agent_task",
            "allowInternalAutoContinue": True,
        },
    }

    assert worker._session_context_allows_internal_auto_continue(trusted) is True
    assert worker._session_context_allows_internal_auto_continue(spoofed) is False


def test_active_agent_runtime_applies_external_profile_end_to_end(monkeypatch) -> None:
    agent = {
        "agentId": "coder",
        "permissionPreset": "full_access",
        "toolPolicyId": "tool-external-runtime-probe",
        "toolPolicy": _persistent_policy(),
        "metadata": {},
    }
    monkeypatch.setattr(
        agent_directory_service,
        "get_agent",
        lambda agent_id, **_kwargs: agent if agent_id == "coder" else None,
    )

    with agent_directory_service.active_agent_runtime(
        "coder",
        session_id="session-external",
        turn_id="turn-external",
        runtime_tool_grants=external_runtime_tool_grants("workspace_write"),
        runtime_tool_source="external_agent_task:workspace_write",
    ) as runtime:
        visible = agent_directory_service.effective_visible_tool_names_for_current_agent(
            [
                "read_file_tool",
                "apply_patch_tool",
                "clean_workspace_debris_tool",
                "agent_message_tool",
            ]
        )

    assert runtime["permissionPreset"] == "request_approval"
    assert "apply_patch_tool" in runtime["toolPolicy"]["allowedTools"]
    assert "agent_message_tool" not in runtime["toolPolicy"]["allowedTools"]
    # workspace_write 授权含只读工具（read_only capabilityTag），且 8261485be 起重新放行
    # read_file_tool，故可见集合是持久 policy 与授权交集后的 read_file + apply_patch。
    assert visible == ["read_file_tool", "apply_patch_tool"]
    assert runtime["toolPolicy"]["approvalOverrides"]["apply_patch_tool"] == "always"
    assert runtime["toolPolicy"]["runtimeToolSource"] == (
        "external_agent_task:workspace_write"
    )
