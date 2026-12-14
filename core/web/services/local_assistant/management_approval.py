"""Native-only management consent; project ACLs and execution remain authoritative."""
from __future__ import annotations

import json

from pydantic import ValidationError


# Classify approvals for the presets that require a decision.
_ROUTINE = frozenset({
    "agent_create", "agent_update", "agent_avatar", "session_pin", "team_create",
    "team_member_add", "team_member_remove", "team_update", "team_run", "flow_save",
    "flow_start", "personal_knowledge_ensure", "knowledge_ingest", "knowledge_acl_revoke", "dispatch_write",
    "dispatch_cancel", "dispatch_derived", "delegation_goal_create", "delegation_goal_revoke",
    "authorization_reduce", "authorization_revoke",
    "agent_parameters_update", "agent_prompt_update", "session_create",
})
_DESTRUCTIVE = frozenset({"agent_archive", "team_archive", "project_lifecycle",
                          "branch_cleanup_execute", "task_cleanup", "task_session_cleanup"})
_READS = frozenset({"delegation_goal_get", "delegation_goal_list", "branch_cleanup_plan",
                    "task_cleanup_preview", "task_session_cleanup_preview"})


def parse_arguments(raw: str) -> dict:
    """Use the same unambiguous object for consent and native execution."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate management argument")
            result[key] = value
        return result

    def invalid_constant(_value):
        raise ValueError("Non-finite management argument")

    if not isinstance(raw, str) or len(raw) > 16000:
        raise ValueError("Invalid management arguments")
    try:
        value = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)
    except (TypeError, RecursionError) as exc:
        raise ValueError("Invalid management arguments") from exc
    if not isinstance(value, dict):
        raise ValueError("Management arguments must be an object")
    return value


def _risk(action: str, parameters: dict, runtime: dict | None = None) -> str:
    from core.assistant_runtime import actions
    from core.assistant_runtime.provider_approval import PROVIDER_APPROVAL_ACTIONS, provider_approval_summary
    from core.assistant_runtime.conversations.actions import contracts as conversation_contracts, consent_risk

    if action in conversation_contracts():
        return consent_risk(action, parameters, runtime)

    if action in PROVIDER_APPROVAL_ACTIONS:
        provider_approval_summary(action, parameters)
        return "write"

    managed = actions._management_contracts()
    if action in managed:
        model = managed[action][0]
    elif action in {"project_lifecycle", "history_import", "affairs_sync", "episodic_sync"}:
        model = actions._MAIN_SCHEMAS[action]
    elif action in {"knowledge_sync_queue", "reminder_handoff_queue", "reminder_handoff_recover"}:
        model = actions.HistoryImport
    elif action == "initial_migration_queue":
        model = actions.InitialMigrationQueue
    elif action == "knowledge_sync_recover":
        model = actions.KnowledgeSyncRecover
    elif action == "browser_interact":
        model = actions._BROWSER_SCHEMAS[action]
    elif action == "operator_image_upload":
        model = actions._APPEARANCE_SCHEMAS[action]
    elif action in {"branch_cleanup_plan", "branch_cleanup_execute"}:
        from core.web.services.local_assistant import branch_cleanup_actions
        model = (branch_cleanup_actions.BranchCleanupPlan if action == "branch_cleanup_plan"
                 else branch_cleanup_actions.BranchCleanupExecute)
    elif action == "model_update":
        from tools.pa_config_actions import ModelEdits, ModelUpdate
        edits = ModelEdits.model_validate(ModelUpdate.model_validate(parameters).updates)
        if edits.enabled is not False:
            raise ValueError("Only model deactivation uses the management tool")
        return "explicit"
    else:
        from core.assistant_runtime.discovery_actions import _ACTIONS as discovery_actions
        from tools.pa_config_actions import _CONTRACTS as config_actions
        contract = discovery_actions.get(action) or config_actions.get(action)
        if contract is None or not contract[1]:
            raise ValueError("Unclassified management action")
        model = contract[0]
    values = model.model_validate(parameters, strict=True).model_dump()
    # These existing projections additionally validate complete, displayable
    # identities and exact cascade scopes before any mode can skip a prompt.
    if action in {"agent_archive", "agent_purge", "agent_purge_batch"}:
        getattr(actions, f"{action}_approval_summary")(parameters)
    from core.assistant_runtime.platform_approval import PLATFORM_MANAGEMENT_ACTIONS, platform_management_approval_summary
    if action in PLATFORM_MANAGEMENT_ACTIONS:
        platform_management_approval_summary(action, parameters)
    if action in _READS:
        return "read"
    if action in _DESTRUCTIVE:
        return "destructive"
    if action == "runtime_command":
        return "explicit" if values["command"] == "confirm" else "execute"
    if action == "research_command":
        return "explicit" if values["command"] == "resolve_human_task" else "execute"
    if action == "agent_dispatch_access_set":
        return "explicit" if values["enabled"] else "execute"
    if action in _ROUTINE:
        return "destructive" if action == "agent_create" and values.get("capability_preset") else "execute"
    # These actions still require a destructive decision in narrower presets.
    return "explicit"


def approval_requirement(runtime: dict, tool_args: dict) -> tuple[str, str] | None:
    """Snapshot policy at entry; already pending requests still need a decision.

    This only removes the native manage-tool consent requirement. Neither this
    function nor a saved mode grants project scopes or authorizes side effects.
    """
    try:
        if set(tool_args) != {"action", "arguments_json"} or not isinstance(tool_args["action"], str):
            raise ValueError("Invalid management call")
        risk = _risk(tool_args["action"], parse_arguments(tool_args["arguments_json"]), runtime)
    except (ValueError, TypeError, KeyError, RuntimeError, RecursionError, ValidationError):
        return "always", "destructive"
    if risk in {"read", "delegated"}:
        return None
    # Recovery consumes a one-time proof created by accepting the native
    # approval request. The standing preset cannot supply that proof.
    if tool_args["action"] == "reminder_handoff_recover":
        return "always", "destructive"
    try:
        from .management_permissions import read
        mode = read(runtime.get("agentId", ""))["preset"]
    except (ValueError, TypeError, KeyError, RuntimeError, OSError):
        mode = "request_approval"
    if mode == "full_access":
        return None
    if risk == "explicit":
        return "always", "destructive"
    if mode == "auto_review" and risk == "execute":
        return None
    return "always", risk
