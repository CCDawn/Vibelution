"""Project scopes used by Launcher assistant permission planning."""


# These action names alone cannot determine the original request's scope.
ORIGINAL_REFERENCE_ACTIONS = frozenset({
    "management_receipt", "management_reconcile", "task_cleanup_preview", "task_cleanup",
    "task_session_cleanup_preview", "task_session_cleanup",
})

# Handled by the Launcher main process under native approval, never a remote project grant.
LAUNCHER_MAIN_ACTIONS = frozenset({
    "project_status", "project_lifecycle", "project_lifecycle_receipt",
})


def read_scopes(action: str) -> list[str] | None:
    return {
        "task_list": ["tasks:read"], "source_read": ["source:read"], "source_search": ["source:read"],
        "agent_get": ["agents:read"], "agent_purge_preview": ["agents:read"], "avatar_options": ["agents:read"],
        "agent_list": ["agents:directory:read"],
        "session_list": ["sessions:read"], "session_get": ["sessions:read"],
        "session_config_get": ["sessions:read"], "session_config_compare": ["sessions:read"],
        "cli_terminal_read": ["sessions:read", "sessions:content:read"],
        "session_content_summary": ["sessions:read", "sessions:content:read"],
        "session_parameters_get": ["sessions:parameters:read", "sessions:read"],
        "team_list": ["teams:directory:read"], "team_get": ["teams:directory:read"],
        "team_result": ["teams:results:read"], "flow_result": ["teams:results:read"],
        "runtime_list": ["operations:read"], "runtime_get": ["operations:read"],
        "research_get": ["operations:read"], "team_recovery_get": ["operations:read"], "knowledge_list": ["knowledge:catalog:read"],
        "team_asset_get": ["teams:manage:read"], "team_archive_preview": ["teams:manage:read"],
        "team_status": ["teams:read"],
        "agent_tool_policy_get": ["agents:tool-policy:read"],
        "agent_tool_policy_inspect": ["agents:tool-policy:read"],
        "agent_config_get": ["agents:configuration:read"], "agent_prompt_get": ["agents:configuration:read"],
        "agent_dispatch_access_get": ["agents:dispatch-access:read"],
        "knowledge_acl_get": ["knowledge:acl:read"],
        "flow_list": ["teams:flows:read"], "flow_get": ["teams:flows:read"],
        "team_knowledge_list": ["knowledge:catalog:read", "teams:directory:read"],
        "room_list": ["rooms:read"], "room_get": ["rooms:read"],
        "legacy_observers": ["legacy:receipts:read"], "legacy_receipts": ["legacy:receipts:read"],
        "api_catalog": ["platform:describe"], "api_describe": ["platform:describe"],
        "platform_overview": ["platform:overview:read"],
    }.get(action)


def action_variants(action: str, parameters: dict) -> dict[str, str]:
    if action == "team_run" and parameters.get("blueprint") is not None:
        return {action: "blueprint"}
    if action == "agent_create" and parameters.get("capability_preset") == "project_files_v1":
        return {action: "project_files_v1"}
    return {}


def plan_project_scopes(actions: list[str], action_variants: dict[str, str] | None = None) -> dict[str, list[str]]:
    from core.web.services.external_management.contracts import ACTION_SCOPES, PA_MANAGED_WRITE_MODELS

    required = {}
    for name in actions:
        scopes = read_scopes(name)
        if scopes is None:
            # Launcher-local writes use their native approval, not a remote project grant.
            if name in LAUNCHER_MAIN_ACTIONS or name in PA_MANAGED_WRITE_MODELS or name in ORIGINAL_REFERENCE_ACTIONS or name in {
                "personal_knowledge_search", "personal_knowledge_ensure",
                "agents", "dispatch", "dispatch_preflight", "dispatch_list", "receipt",
                "dispatch_write", "contact_requests", "contact_reply",
            }:
                scopes = []
            elif name in ACTION_SCOPES:
                scope = ACTION_SCOPES[name]
                scopes = [scope] if scope else []
                if name == "team_archive":
                    scopes.append("agents:archive")
            else:
                raise ValueError(f"无法核对动作 {name[:64]}。请使用实时动作目录的原名，派只读任务用 dispatch，取回结果用 receipt。")
        if name == "team_run" and (action_variants or {}).get(name) == "blueprint":
            scopes.append("teams:run:blueprint")
        if name == "agent_create" and (action_variants or {}).get(name) == "project_files_v1":
            scopes.append("agents:create:files")
        required[name] = scopes
    return required
