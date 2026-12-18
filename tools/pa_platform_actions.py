"""Object-shaped, bounded everyday platform actions for the canonical assistant.

Identity and ToolPolicy are enforced by the public tool wrapper. These adapters
never accept a URL, command, provider secret, or permission-policy update.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from core.web.services import agent_directory_service as directory


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AgentCreate(Arguments):
    display_name: str = Field(min_length=1, max_length=120)
    request_id: str = Field(min_length=1, max_length=96, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    model_id: str = Field(default="", max_length=200)
    mission: str = Field(default="", max_length=2000)


class AgentUpdate(Arguments):
    agent_id: str = Field(min_length=1, max_length=128)
    updates: dict[str, Any]
    expected_config_revision: int | None = Field(default=None, ge=0)


class AgentAvatar(Arguments):
    agent_id: str = Field(min_length=1, max_length=128)
    avatar_image_path: str = Field(default="", max_length=256)
    reset_to_default: bool = False


class SettingsUpdate(Arguments):
    updates: list[dict[str, Any]] = Field(min_length=1, max_length=20)


class ModelAdd(Arguments):
    provider_id: str = Field(min_length=1, max_length=80)
    upstream_id: str = Field(min_length=1, max_length=200)
    model_key: str = Field(default="", max_length=120)
    label: str = Field(default="", max_length=120)


class ModelOptions(Arguments):
    query: str = Field(default="", max_length=200)
    model_id: str = Field(default="", max_length=200)
    offset: int = Field(default=0, ge=0, le=50000)
    limit: int = Field(default=20, ge=1, le=30)


class TeamStatus(Arguments):
    team_id: str | int = ""
    run_id: str = Field(min_length=1, max_length=128)
    wait_seconds: int = Field(default=0, ge=0, le=30)


SAFE_AGENT_FIELDS = frozenset({
    "displayName", "llmBindings", "personaProfile", "taskProfile",
    "reasoningEffortBySlot", "contextCompressionPolicy", "promptTemplateId",
})

_CONTRACTS = {
    "agent_create": (AgentCreate, "创建可接收派遣的普通 Agent；默认沿用助理对话模型，权限固定为消息协作，不授予文件/命令/授权管理。"),
    "agent_update": (AgentUpdate, "修改名称、模型、提示词、人物/任务档案或压缩设置；updates 使用 API camelCase 字段。权限、身份和生命周期变更走 manage。"),
    "agent_avatar": (AgentAvatar, "使用 avatar_options 中的现有图片或恢复模型默认头像。"),
    "settings_update": (SettingsUpdate, "更新应用用户名、头像预设、壁纸与普通设置；先 settings_catalog 取得 section/key/选项。写入经 personal_assistant_manage_tool 按原生审批策略执行。"),
    "model_add": (ModelAdd, "为已配置 Provider 添加模型；不接收密钥或新网络地址。写入经 personal_assistant_manage_tool 按原生审批策略执行。"),
    "model_options": (ModelOptions, "精简分页模型目录；始终返回助理当前模型及其 providerId/upstreamId。可 query 搜索、model_id 精确查询，offset/limit 翻页。"),
    "team_status": (TeamStatus, "用 run_id 读取自己所建团队的状态和完成产物；team_id 可省略，将从自己的创建记录定位。可 wait_seconds 最多30秒。"),
}
_GOVERNED_ACTIONS = frozenset({"settings_update", "model_add"})


def extension_modules() -> tuple:
    from tools import pa_assistant_actions, pa_config_actions, pa_workspace_actions, pa_provider_onboarding
    return (pa_assistant_actions, pa_config_actions, pa_workspace_actions, pa_provider_onboarding)


def extension_contracts() -> dict:
    result = {}
    for module in extension_modules():
        for name, contract in module.contracts().items():
            if name in result or name in _CONTRACTS:
                raise RuntimeError("Duplicate assistant action contract")
            result[name] = contract
    return result


def legacy_manage_contracts() -> dict:
    """Describe existing native dispatch signatures without a second executor."""
    import inspect
    from tools import project_operation_tools as native, pa_managed_writes
    from tools.pa_team_actions import team_run
    targets = {"agent_archive": native.agent_archive_tool, "session_create": native.session_create_tool,
               "session_update": native.session_update_tool, "session_stop": native.session_stop_tool,
               "session_delete": native.session_delete_tool, "knowledge_acl_grant": native.knowledge_base_acl_grant_tool,
               "team_create": pa_managed_writes.team_create_tool, "team_run": team_run,
               "knowledge_ingest": pa_managed_writes.knowledge_ingest_tool, "config_update": pa_managed_writes.config_update_tool}
    result = {}
    for name, target in targets.items():
        properties, required = {}, []
        for parameter in inspect.signature(target).parameters.values():
            annotation = str(parameter.annotation).replace("<class '", "").replace("'>", "")
            kind = {"str": "string", "int": "integer", "bool": "boolean", "float": "number", "list": "array", "dict": "object"}.get(annotation, "string")
            field = {"type": kind}
            if parameter.default is inspect.Parameter.empty:
                required.append(parameter.name)
            else:
                field["default"] = parameter.default
            properties[parameter.name] = field
        result[name] = {"action": name, "governed": True,
                        "description": (inspect.getdoc(target) or name).split("\n\n")[0][:400],
                        "parameters": {"type": "object", "properties": properties, "required": required, "additionalProperties": False}}
    return result


def execute_extension(action: str, parameters: dict, runtime: dict, *, governed: bool = False) -> dict:
    for module in extension_modules():
        contract = module.contracts().get(action)
        if contract:
            if contract.get("governed") and not governed:
                return {"ok": False, "status": "approval_required", "action": action,
                        "tool": "personal_assistant_manage_tool",
                        "message": "使用 manage，action 保持不变，arguments_json 为这些参数的JSON；等待原生审批后执行。"}
            return module.execute(action, parameters, runtime, governed=governed)
    raise ValueError("未知操作，请先 index/describe 查询可执行动作。")


def action_catalog(action: str = "") -> dict:
    extended = {**extension_contracts(), **legacy_manage_contracts()}
    if action:
        if action in extended:
            return extended[action]
        if action not in _CONTRACTS:
            raise ValueError("未知操作。先 action=index 查看可用操作。")
        model, description = _CONTRACTS[action]
        result = {"action": action, "description": description,
                  "governed": action in _GOVERNED_ACTIONS,
                  "parameters": model.model_json_schema()}
        if action == "agent_update":
            from core.web.routes.agents import AgentUpdatePayload
            schema = AgentUpdatePayload.model_json_schema()
            result["updatesSchema"] = {
                **schema,
                "properties": {key: value for key, value in schema["properties"].items() if key in SAFE_AGENT_FIELDS},
                "additionalProperties": False,
            }
            result["example"] = {"agent_id": "<从概览取得>", "updates": {"displayName": "新名字"}}
        return result
    return {
        "actions": ([{"action": key, "description": item[1], "governed": key in _GOVERNED_ACTIONS} for key, item in _CONTRACTS.items()]
                    + [{key: value for key, value in item.items() if key in {"action", "description", "governed"}}
                       for item in extended.values()]),
        "readActions": ["index", "describe", "settings_catalog", "model_options", "avatar_options"],
        "governedActions": {"tool": "personal_assistant_manage_tool", "actions": ["team_run", "agent_archive", "session_create", "session_update", "session_stop", "session_delete", "knowledge_acl_grant", "restart"]
                            + [name for name in _CONTRACTS if name in _GOVERNED_ACTIONS]
                            + [name for name, item in extended.items() if item.get("governed") and name not in {"team_run", "agent_archive", "session_create", "session_update", "session_stop", "session_delete", "knowledge_acl_grant", "restart"}]},
        "hint": "describe 的 parameters 是对象；直接传 parameters，不要嵌套 JSON 字符串。创建时使用稳定 request_id，结果未知先核验，不换 key 重建。",
    }


def _agent_receipt(agent: dict, *, reused: bool = False) -> dict:
    return {"ok": True, "verified": True, "status": "completed", "agentId": agent["agentId"],
            "directSessionId": agent.get("directSessionId", ""),
            "displayName": agent.get("displayName", ""),
            "avatarImagePath": agent.get("avatarImagePath", ""),
            "modelId": directory.agent_dialogue_model_id(agent), "reused": reused}


def _model_binding_failure(error: str, message: str) -> dict:
    return {"ok": False, "status": "blocked", "error": error, "message": message}


def _validate_target_llm_bindings(llm_bindings: Any) -> dict | None:
    """Reject Agent bindings that the canonical candidate selection surface rejects.

    Reuses the candidate projection for provider enablement/health, pinned-model
    availability and slot compatibility so the update path shares one rule set
    with the Agent picker and model-promotion preflight.
    """
    from config import public_config as public_config_module
    from config.llm_identity import split_model_ref
    from config.model_catalog import load_model_catalog_state
    from config.paths import resolve_model_catalog_state_path
    from config.public_config import load_public_config
    from core.llm.agent_runtime import normalize_agent_llm_bindings
    from core.web.services.agent_model_candidate_service import project_agent_model_candidates

    normalized = normalize_agent_llm_bindings(llm_bindings)
    if not normalized:
        return None
    try:
        config_path = Path(public_config_module.CONFIG_PATH).expanduser().resolve()
        public_config = load_public_config(config_path)
        catalog_state = load_model_catalog_state(
            resolve_model_catalog_state_path(config_path)
        )
        candidates = {
            str(item.get("modelRef") or ""): item
            for item in project_agent_model_candidates(public_config, catalog_state)
        }
    except Exception:
        return _model_binding_failure(
            "model_config_unavailable",
            "无法读取当前模型配置，本次模型绑定未写入。",
        )
    for slot, binding in normalized.items():
        model_id = str(binding.get("modelId") or "").strip()
        try:
            provider_id, model_key = split_model_ref(model_id)
        except ValueError:
            return _model_binding_failure(
                "model_unavailable",
                "目标模型引用无效，本次模型绑定未写入。",
            )
        candidate = candidates.get(f"{provider_id}/{model_key}")
        if (
            not isinstance(candidate, dict)
            or candidate.get("providerEnabled") is not True
            or candidate.get("providerHealthy") is not True
            or candidate.get("runtimeSelectable") is not True
        ):
            return _model_binding_failure(
                "model_unavailable",
                "目标模型当前不可用：服务商或模型未启用、凭据缺失或通道异常，本次模型绑定未写入。",
            )
        compatibility = candidate.get("slotCompatibility")
        decision = (
            compatibility.get(slot) if isinstance(compatibility, dict) else None
        )
        if not isinstance(decision, dict) or decision.get("allowed") is not True:
            return _model_binding_failure(
                "slot_incompatible",
                "目标模型与所选 Agent 槽位不兼容，本次模型绑定未写入。",
            )
    return None


def _model_options(args: ModelOptions, runtime: dict) -> dict:
    from core.web.services.config_service import get_agent_model_options_workspace

    current_id = directory.agent_dialogue_model_id(directory.get_agent(runtime["agentId"]) or {})
    options = []
    for raw in get_agent_model_options_workspace().get("modelOptions", []):
        # The native UI DTO includes routing/configuration details. Only project
        # the public identifiers needed for model selection into tool context.
        options.append({
            "modelId": str(raw.get("model_id") or "")[:200],
            "providerId": str(raw.get("provider_id") or "")[:80],
            "upstreamId": str(raw.get("model") or "")[:200],
            "label": str(raw.get("label") or "")[:200],
            "supportsImageInput": raw.get("supports_image_input") if type(raw.get("supports_image_input")) is bool else None,
        })
    current = next((item for item in options if item["modelId"] == current_id), None)
    query = args.query.casefold().strip()
    matches = [item for item in options if (not args.model_id or item["modelId"] == args.model_id)
               and (not query or query in " ".join(str(value) for value in item.values()).casefold())]
    page = matches[args.offset:args.offset + args.limit]
    return {"ok": True, "currentModelId": current_id, "currentModel": current,
            "modelOptions": page, "total": len(matches), "offset": args.offset,
            "limit": args.limit, "truncated": args.offset + len(page) < len(matches)}


def _create(args: AgentCreate, runtime: dict) -> dict:
    from core.infrastructure.atomic_io import atomic_write_json
    from core.infrastructure.file_lock import cross_process_file_lock
    from core.web.services.agent_operation_service import create_agent_from_catalog_request

    if not args.display_name.strip():
        raise ValueError("Agent 名称不能为空。")
    identity = [runtime["agentId"], runtime["sessionId"], args.request_id]
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    fingerprint = hashlib.sha256(args.model_dump_json().encode()).hexdigest()
    path = directory._workspace_path("personal-assistant-actions", "agents", key + ".json")
    with cross_process_file_lock(path.with_suffix(".admission"), timeout=5):
        if path.exists():
            previous = json.loads(path.read_text(encoding="utf-8"))
            if previous.get("fingerprint") != fingerprint:
                raise ValueError("request_id 已用于不同创建参数。")
            if previous.get("agentId"):
                agent = directory.get_agent(previous["agentId"])
                if agent and previous.get("status") == "completed":
                    return _agent_receipt(agent, reused=True)
                return {"ok": False, "status": "partial", "agentId": previous["agentId"],
                        "message": "Agent 已创建但配置未确认；请核验对象，不要重复创建。"}
            return {"ok": False, "status": "unknown", "message": "上次创建未确认；请核验现有 Agent，不要自动更换 request_id 重建。"}
        model_id = args.model_id.strip()
        if not model_id:
            actor = directory.get_agent(runtime["agentId"])
            model_id = directory.agent_dialogue_model_id(actor or {})
        if not model_id:
            raise ValueError("没有可用对话模型，请先配置模型。")
        atomic_write_json(path, {"fingerprint": fingerprint, "status": "pending"})
        try:
            agent = create_agent_from_catalog_request(
                display_name=args.display_name.strip(), primary_mode="chat", role_key="assistant_worker",
                prompt_template_id="prompt-chat-default", llm_bindings={"dialogue": {"modelId": model_id}},
                task_profile={
                    "mission": args.mission or "执行用户或个人助理明确交办的任务，报告结果和依据。",
                    "responsibilities": "接到派遣后执行并核验任务。使用 agent_message_tool 回复原消息的来源会话，wake_target=false，thread_id沿用原消息。"
                    "metadata_json 包含 replyToMessageId=原派遣messageId，以及 personalAssistantTask={schemaVersion:1,dispatchMessageId:原派遣messageId,"
                    "status:completed,evidenceRefs:[session:自身sessionId#turn:当前turnId]}。仅在实际完成且有依据时使用completed；未完成报告blocked或failed。"
                    "身份、原消息ID和turnId取自原生上下文，不得猜造；拿不到所需ID时明确报告缺口。",
                },
                tool_policy={"allowedTools": ["agent_message_tool"], "preferredTools": ["agent_message_tool"],
                             "networkAccess": "none", "mutationAccess": "controlled", "writeScopes": ["private"],
                             "approvalOverrides": {"agent_message_tool": "never"}, "maxCallsPerTurn": 8},
                metadata={"personalAssistantCreatedBy": runtime["agentId"], "personalAssistantRequestKey": key},
                source="personal_assistant_action",
            )
            atomic_write_json(path, {"fingerprint": fingerprint, "status": "pending", "agentId": agent["agentId"]})
            # Native target admission and approval remain authoritative.
            agent = directory.update_agent_instance(agent["agentId"],
                permission_preset="request_approval",
                delegation_policy={"allowSubagents": False, "allowWakeMessages": True})
            observed = directory.get_agent(agent["agentId"])
            if not observed:
                return {"ok": False, "status": "unknown", "agentId": agent["agentId"], "message": "创建后未能核验对象，请先读取状态。"}
            atomic_write_json(path, {"fingerprint": fingerprint, "status": "completed", "agentId": agent["agentId"]})
            return _agent_receipt(observed)
        except Exception:
            return {"ok": False, "status": "unknown", "message": "创建未确认，已保留幂等记录；请核验平台对象后处理，不要自动重复创建。"}


def execute_action(action: str, parameters: dict, runtime: dict) -> dict:
    serialized = json.dumps(parameters, ensure_ascii=False, allow_nan=False)
    if len(serialized) > 16000:
        raise ValueError("操作参数过长。")
    # Provider tool arguments are canonical immutable JSON: arrays arrive as
    # tuples and mappings can be frozen dict subclasses. Restore JSON container
    # shapes at this adapter boundary before strict DTO validation; do not relax
    # scalar types or change the native Session/LLM representation.
    parameters = json.loads(serialized)
    if action == "index":
        Arguments.model_validate(parameters)
        return {"ok": True, **action_catalog()}
    if action == "describe":
        if set(parameters) != {"action"} or not isinstance(parameters["action"], str):
            raise ValueError("describe 只接受 {action: 操作名}。")
        return {"ok": True, **action_catalog(parameters["action"])}
    if action == "model_options":
        return _model_options(ModelOptions.model_validate(parameters), runtime)
    if action in {"settings_catalog", "avatar_options"}:
        Arguments.model_validate(parameters)
        if action == "settings_catalog":
            from tools.pa_settings_actions import settings_catalog
            return {"ok": True, **settings_catalog()}
        if action == "avatar_options":
            return {"ok": True, **directory.list_agent_avatar_options()}
    contract = _CONTRACTS.get(action)
    if not contract:
        return execute_extension(action, parameters, runtime)
    args = contract[0].model_validate(parameters)
    if action == "agent_create":
        return _create(args, runtime)
    if action in {"agent_update", "agent_avatar"}:
        current = directory.get_agent(args.agent_id)
        if not current or current.get("status") != "active":
            raise ValueError("目标 Agent 不存在或已归档。")
        if (current.get("metadata") or {}).get("personalAssistantProfile") or current.get("roleKey") == "personal_assistant":
            raise ValueError("个人助理自身配置请使用对应设置；身份和授权不可通过日常更新变更。")
        if action == "agent_avatar":
            if bool(args.avatar_image_path) == args.reset_to_default:
                raise ValueError("请选择现有头像路径或 reset_to_default=true。")
            agent = directory.update_agent_avatar(args.agent_id, avatar_image_path=args.avatar_image_path, reset_to_default=args.reset_to_default)
        else:
            if not args.updates or set(args.updates) - SAFE_AGENT_FIELDS:
                raise ValueError("更新仅接受普通配置字段；权限、角色身份及生命周期变更需要原生审批。")
            from core.web.routes.agents import AgentUpdatePayload
            from core.web.services.agent_operation_service import update_agent_from_catalog_request
            validated = AgentUpdatePayload.model_validate(args.updates).model_dump(exclude_unset=True)
            if any(value is None for value in validated.values()):
                raise ValueError("普通更新不能使用 null 清除配置。")
            if "llmBindings" in validated:
                binding_failure = _validate_target_llm_bindings(validated["llmBindings"])
                if binding_failure is not None:
                    return binding_failure
            from core.web.services.agent_directory.profiles import AGENT_PERSONA_PROFILE_FIELDS, AGENT_TASK_PROFILE_FIELDS
            for field, allowed in (("personaProfile", AGENT_PERSONA_PROFILE_FIELDS), ("taskProfile", AGENT_TASK_PROFILE_FIELDS)):
                if field in validated:
                    if directory._is_profileless_session_agent(current):
                        raise ValueError("无角色的普通会话不使用人物或任务档案，请选择有角色的 Agent。")
                    if set(validated[field]) - set(allowed):
                        raise ValueError("档案中包含未知字段，请 describe 查询 API schema 或平台字段定义。")
                    validated[field] = {**current.get(field, {}), **validated[field]}
            agent = update_agent_from_catalog_request(args.agent_id, updates=validated,
                expected_config_revision=(args.expected_config_revision if args.expected_config_revision is not None
                                          else int(current.get("configRevision") or 0)), source="personal_assistant_action")
        observed = directory.get_agent(agent["agentId"])
        if not observed:
            return {"ok": False, "status": "unknown", "agentId": agent["agentId"], "message": "写入后未能读取对象，请先核验。"}
        return _agent_receipt(observed)
    if action == "settings_update":
        from tools.pa_settings_actions import settings_update
        return settings_update(args.updates)
    if action == "model_add":
        from tools.pa_settings_actions import model_add
        return model_add(**args.model_dump())
    from tools.pa_team_actions import team_run_status
    return team_run_status(**args.model_dump())
