"""Closed Launcher-local actions over the existing assistant/config owners.

The canonical tool wrapper supplies the current assistant identity. Only its
native manage-tool path may set ``governed=True`` after authorization; this is
never a model parameter. Project object operations belong to project dispatch.
"""

from __future__ import annotations


_ASSISTANT_ACTIONS = (
    "assistant_settings", "assistant_settings_update", "assistant_model_set",
    "dialogue_settings", "dialogue_settings_update",
)
_CONFIG_ACTIONS = (
    "secret_request", "provider_catalog", "provider_add", "provider_update", "provider_remove",
    "provider_test", "provider_discover", "provider_models", "model_update",
    "model_details", "model_defaults", "model_remove", "model_default",
)
_PLATFORM_ACTIONS = ("settings_update", "model_add", "model_options")
_PLATFORM_WRITES = frozenset({"settings_update", "model_add"})
_REFERENCE_DELETIONS = frozenset({"model_remove", "provider_remove"})
_REFERENCE_GUARD_MESSAGE = "尚未完成全部项目及助理自身的模型引用校验；保留现有配置，不能按单项目零引用执行删除或停用。"


def contracts() -> dict:
    """Reuse native schemas and approval flags without exposing project actions."""
    from tools import pa_assistant_actions, pa_config_actions, pa_platform_actions

    result = {}
    from .conversations.actions import contracts as conversation_contracts
    result.update(conversation_contracts())
    from tools import pa_provider_onboarding
    result.update(pa_provider_onboarding.contracts())
    from . import provider_probe_actions
    result.update(provider_probe_actions.contracts())
    from . import model_steward_actions
    result.update(model_steward_actions.contracts())
    for names, source in (
        (_ASSISTANT_ACTIONS, pa_assistant_actions.contracts()),
        (_CONFIG_ACTIONS, pa_config_actions.contracts()),
    ):
        for name in names:
            result[name] = source[name]
    for name in _PLATFORM_ACTIONS:
        result[name] = {**pa_platform_actions.action_catalog(name),
                        "governed": name in _PLATFORM_WRITES}
    from . import discovery_actions
    result.update(discovery_actions.contracts())
    from . import operator_image_actions
    result.update(operator_image_actions.contracts())
    from . import attachments
    result.update(attachments.contracts())
    from . import history_actions
    result.update(history_actions.contracts())
    from . import affairs_conflict_actions
    result.update(affairs_conflict_actions.contracts())
    from . import episodic_conflict_actions
    result.update(episodic_conflict_actions.contracts())
    from . import personal_memory_actions
    result.update(personal_memory_actions.contracts())
    from . import legacy_memory_actions
    result.update(legacy_memory_actions.contracts())
    from core.web.services.local_assistant import branch_cleanup_actions
    result.update(branch_cleanup_actions.contracts())
    from core.web.services.local_assistant import platform_cleanup_actions
    result.update(platform_cleanup_actions.contracts())
    from . import server_team
    result.update(server_team.contracts())
    result["assistant_settings_update"] = {**result["assistant_settings_update"],
        "description": result["assistant_settings_update"]["description"] + " 当前轮结束后自动刷新生效，不要求用户手动刷新或重启。"}
    # This native read action predates describe support. Its empty arguments
    # are validated by the same Arguments model in execute_action.
    result["settings_catalog"] = {
        "action": "settings_catalog", "description": "读取 operator 普通设置、头像预设和壁纸选项。",
        "governed": False, "parameters": pa_platform_actions.Arguments.model_json_schema(),
    }
    for name in _REFERENCE_DELETIONS:
        from .configuration_control import available
        result[name] = {**result[name], "available": available(), "unavailableReason": "" if available() else _REFERENCE_GUARD_MESSAGE}
    result["provider_add"] = {**result["provider_add"], "description":
        result["provider_add"]["description"] + " 用户仅提供地址或文档时先用provider_prepare整理协议与目标；保存后用provider_model_resolve查询模型和失败补填，无需先索要准确模型ID。"}
    from .configuration_control import ReferenceQuery
    result["configuration_references"] = {"action": "configuration_references", "governed": False,
        "parameters": ReferenceQuery.model_json_schema(),
        "description": "只读核对全部已登记项目及助理自身对model/provider的元数据引用；仅返回覆盖与计数，不返回路径/提示词。缺失、离线或损坏来源明确未知；零引用还须原生删除临界区重新核验，不授予写权。"}
    return result


def execute(action: str, parameters: dict, runtime: dict, *, governed: bool = False, cancel_checker=None) -> dict:
    """Reject everything outside the local allowlist before native execution."""
    contract = contracts().get(action)
    if contract is None:
        raise ValueError("未知的 Launcher 本地操作，请先 index/describe 查询。")
    if contract["governed"] and governed is not True:
        return {"ok": False, "status": "approval_required", "action": action,
                "error": "native_approval_required", "nextAction": action,
                "tool": "personal_assistant_manage_tool",
                "message": "使用 manage，action 保持不变，arguments_json 为这些参数的JSON；等待原生审批后执行。"}
    from .conversations.actions import contracts as conversation_contracts, execute as execute_conversation
    if action in ("server_team_run", "server_team_result"):
        from . import server_team
        return server_team.workflow(action, parameters, cancel_checker)
    if action == "server_team":
        from . import server_team
        return server_team.read(parameters)
    if action in conversation_contracts():
        return execute_conversation(action, parameters, runtime, governed=governed)
    if action in {"provider_test_batch_plan", "provider_test_batch", "provider_test_batch_status"}:
        from . import provider_probe_actions
        return provider_probe_actions.execute(action, parameters, runtime, governed=governed, cancel_checker=cancel_checker)
    if action in {"model_steward_status", "model_steward_check"}:
        from . import model_steward_actions
        return model_steward_actions.execute(
            action,
            parameters,
            runtime,
            governed=governed,
            cancel_checker=cancel_checker,
        )
    if action in {"provider_prepare", "provider_model_resolve"}:
        from tools import pa_provider_onboarding
        return pa_provider_onboarding.execute(action, parameters, runtime, governed=governed)
    if action == "configuration_references":
        from .configuration_control import inspect
        return inspect(parameters, runtime)
    if action in {"branch_cleanup_plan", "branch_cleanup_execute"}:
        from core.web.services.local_assistant import branch_cleanup_actions
        return branch_cleanup_actions.execute(action, parameters, runtime, governed=governed)
    if action in {"platform_cleanup_overview", "platform_cleanup_plan", "platform_cleanup_execute"}:
        from core.web.services.local_assistant import platform_cleanup_actions
        return platform_cleanup_actions.execute(action, parameters, runtime, governed=governed)
    if action in {"preference_proposals", "preference_proposal_accept", "preference_proposal_reject", "dispatch_list", "management_requests",
                  "personal_knowledge_search", "personal_knowledge_ensure"}:
        from .discovery_actions import execute as execute_discovery
        return execute_discovery(action, parameters, runtime, governed=governed)
    if action in {"attachment_list", "attachment_read"}:
        from . import attachments
        return attachments.execute(action, parameters, runtime)
    if action in {"history_list", "history_read", "history_search", "history_commentary_read"}:
        from .history_actions import execute as execute_history
        return execute_history(action, parameters)
    if action in {"affairs_conflict_sets", "affairs_conflict_list", "affairs_conflict_read", "affairs_sync_receipt"}:
        from .affairs_conflict_actions import execute as execute_conflict
        return execute_conflict(action, parameters, runtime)
    if action in {"episodic_conflict_review", "episodic_sync_receipt"}:
        from .episodic_conflict_actions import execute as execute_episodic_conflict
        return execute_episodic_conflict(action, parameters, runtime)
    if action == "personal_memory_list":
        from .personal_memory_actions import execute as execute_personal_memory
        return execute_personal_memory(action, parameters, runtime)
    if action in {"legacy_memory_list", "legacy_memory_read"}:
        from .legacy_memory_actions import execute as execute_legacy_memory
        return execute_legacy_memory(action, parameters, runtime)
    # The reused config owner currently checks one project. A packaged source
    # tree is not the project registry, and unreadable stores cannot prove that
    # references are absent. Native approval does not fill that evidence gap.
    disabling = (action == "provider_update" and parameters.get("enabled") is False) or (
        action == "model_update" and isinstance(parameters.get("updates"), dict)
        and parameters["updates"].get("enabled") is False)
    if action in _REFERENCE_DELETIONS or disabling:
        from .configuration_control import available, mutate
        if available():
            return mutate(action, parameters, runtime, governed=governed)
        return {"ok": False, "status": "unavailable", "action": action,
                "error": "cross_project_reference_validation_unavailable", "message": _REFERENCE_GUARD_MESSAGE}
    from tools import pa_platform_actions

    if action in {"operator_image_options", "operator_image_select"}:
        from .operator_image_actions import execute as execute_image
        return execute_image(action, parameters, governed=governed)
    if contract["governed"]:
        if action in _PLATFORM_WRITES:
            # The platform owner still performs its original strict DTO and
            # transaction; manage-tool dispatch already passed the native gate.
            return pa_platform_actions.execute_action(action, parameters, runtime)
        return pa_platform_actions.execute_extension(action, parameters, runtime, governed=True)
    # Native dispatch normalizes immutable JSON arguments, validates the native
    # DTO, and returns its approval_required guidance before a sensitive write.
    return pa_platform_actions.execute_action(action, parameters, runtime)
