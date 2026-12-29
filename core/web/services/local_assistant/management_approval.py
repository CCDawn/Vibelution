"""Native-only management consent; project ACLs and execution remain authoritative."""
from __future__ import annotations

from collections.abc import Mapping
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
                          "branch_cleanup_execute", "platform_cleanup_execute",
                          "task_cleanup", "task_session_cleanup"})
_READS = frozenset({"delegation_goal_get", "delegation_goal_list", "branch_cleanup_plan",
                    "platform_cleanup_overview", "platform_cleanup_plan",
                    "task_cleanup_preview", "task_session_cleanup_preview"})


def management_arguments_json(raw: object) -> str:
    """Normalize decoded host calls without skipping size or schema checks."""
    if isinstance(raw, str):
        return raw
    if not isinstance(raw, Mapping) or not all(isinstance(key, str) for key in raw):
        raise ValueError("Invalid management arguments")
    try:
        return json.dumps(dict(raw), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("Invalid management arguments") from exc


def parse_arguments(raw: object) -> dict:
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

    raw = management_arguments_json(raw)
    if len(raw) > 16000:
        raise ValueError("Invalid management arguments")
    try:
        value = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)
    except (TypeError, RecursionError) as exc:
        raise ValueError("Invalid management arguments") from exc
    if not isinstance(value, dict):
        raise ValueError("Management arguments must be an object")
    return value


def settings_update_fields(parameters: dict) -> list[str]:
    """Validate one ordinary settings batch without reading or echoing values."""
    from tools import pa_managed_writes as managed, pa_settings_actions as settings
    from tools.pa_platform_actions import SettingsUpdate

    values = SettingsUpdate.model_validate(parameters, strict=True).model_dump()
    labels: list[str] = []
    seen: set[str] = set()
    for item in values["updates"]:
        if not isinstance(item, dict) or set(item) != {"section", "key", "value"}:
            raise ValueError("Invalid settings update shape")
        section, key, value = item["section"], item["key"], item["value"]
        if not isinstance(section, str) or not isinstance(key, str) or not section or not key:
            raise ValueError("Invalid settings update key")
        if section == "ui" and key in {settings._THEME_IMAGE, settings._THEME_READABILITY}:
            if key == settings._THEME_IMAGE:
                if not isinstance(value, str) or len(value) > 240:
                    raise ValueError("Invalid wallpaper value")
            elif value not in settings._READABILITY:
                raise ValueError("Invalid readability value")
            target = f"{section}.{key}"
        else:
            if key not in settings._PREFERENCE_KEYS.get(section, ()):
                raise ValueError("Not an ordinary preference")
            if not (section == "user_profile" and key in {"display_name", "bio"}
                    and isinstance(value, str) and not value.strip()):
                managed._validate_one_update(section, key, value)
                if key == "avatar_preset" and value not in settings._avatar_options():
                    raise ValueError("Unknown avatar preset")
                if key == "preferences" and any(not isinstance(entry, str) for entry in value):
                    raise ValueError("Invalid preference type")
            target = f"{section}.{key}"
        if target in seen:
            raise ValueError("Duplicate settings update target")
        seen.add(target)
        labels.append(target)
    return labels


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
    elif action in {"platform_cleanup_overview", "platform_cleanup_plan", "platform_cleanup_execute"}:
        from core.web.services.local_assistant import platform_cleanup_actions as cleanup
        model = {"platform_cleanup_overview": cleanup.PlatformCleanupOverview,
                 "platform_cleanup_plan": cleanup.PlatformCleanupPlan,
                 "platform_cleanup_execute": cleanup.PlatformCleanupExecute}[action]
    elif action == "settings_update":
        settings_update_fields(parameters)
        return "explicit"
    elif action == "model_add":
        from tools.pa_platform_actions import ModelAdd
        ModelAdd.model_validate(parameters, strict=True)
        return "explicit"
    elif action == "assistant_settings_update":
        from tools.pa_assistant_actions import SettingsUpdate
        values = SettingsUpdate.model_validate(parameters, strict=True)
        patch = values.model_dump(exclude_unset=True)
        if not patch or any(value is None for value in patch.values()):
            raise ValueError("Empty assistant settings patch")
        if values.preferences is not None:
            preferences = values.preferences.model_dump(exclude_unset=True)
            if not preferences or any(value is None for value in preferences.values()):
                raise ValueError("Empty assistant preferences patch")
        return "explicit"
    elif action == "assistant_model_set":
        from tools.pa_assistant_actions import ModelSet
        ModelSet.model_validate(parameters, strict=True)
        return "explicit"
    elif action == "dialogue_settings_update":
        from tools.pa_assistant_actions import DialogueUpdate
        values = DialogueUpdate.model_validate(parameters, strict=True)
        patch = values.model_dump(exclude_unset=True)
        if not patch or any(value is None for value in patch.values()):
            raise ValueError("Empty dialogue settings patch")
        return "explicit"
    elif action == "model_update":
        from tools.pa_config_actions import ModelEdits, ModelUpdate
        values = ModelUpdate.model_validate(parameters, strict=True)
        edits = ModelEdits.model_validate(values.updates, strict=True).model_dump(exclude_unset=True)
        if not edits or any(value is None and field != "context_window" for field, value in edits.items()):
            raise ValueError("Empty or invalid model update")
        return "explicit"
    elif action == "operator_image_select":
        from core.assistant_runtime.operator_image_actions import ImageSelect
        ImageSelect.model_validate(parameters, strict=True)
        return "explicit"
    elif action == "launcher_theme_set":
        actions.LauncherTheme.model_validate(parameters, strict=True)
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
