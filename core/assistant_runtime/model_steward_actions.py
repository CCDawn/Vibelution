"""Assistant actions for model-configuration steward status and checks."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any

from pydantic import Field, ValidationError, field_validator

from tools.pa_config_actions import Arguments

from . import model_steward_loop as steward


_PROVIDER_ID_PATTERN = r"^[a-z][a-z0-9_-]{0,63}$"
_ACTION_STATUS = "model_steward_status"
_ACTION_CHECK = "model_steward_check"

_APPROVAL_GUIDANCE = {
    "ok": False,
    "status": "approval_required",
    "tool": "personal_assistant_manage_tool",
    "message": "使用 manage，action 保持不变，arguments_json 为这些参数的JSON；等待原生审批后执行。",
}

_STATUS_DESCRIPTION = (
    "只读读取最近一次个人助理模型配置体检（由个人助理按需发起）的安全报告："
    "状态（ready/unavailable/never_run）、最近尝试时间、预算、"
    "已应用的安全变更摘要、未解决项、需用户确认的高风险提案与错误分类。"
    "系统不会后台定时巡检；由个人助理根据用户请求或上下文主动判断是否先读取状态、"
    "是否需要发起检查。零网络请求、零写入；不返回密钥、授权头、完整 URL、响应体或完整配置。"
)
_CHECK_DESCRIPTION = (
    "由个人助理根据用户请求或上下文主动判断后，经原生审批立即执行一轮模型配置体检："
    "对已配置模型服务发起有界真实调用"
    "（单轮最多 20 次最小调用，单模型每轮最多 3 次探针，会消耗模型额度），检查可用性并按规则"
    "修复失效的 Agent 模型绑定。provider_ids 为空时执行全量到期检查并在 repair_bindings=true"
    "时修复 Agent 模型绑定；非空时只复检这些已配置服务（最多 16 个），并始终跳过全局 Agent "
    "模型绑定修复（返回 bindingRepair.skipped=true 与 reason=scoped_provider_recheck）。"
    "repair_bindings=false 时跳过绑定修复。"
    "系统不会后台定时巡检，也不会因调用失败自动复检；只在个人助理判断需要时经审批执行。"
    "不会自动停用或删除失败服务、不会自动切换默认模型；高风险事项只列为待确认提案。"
)


class ModelStewardStatusArguments(Arguments):
    """Strict empty-object DTO for the read-only status action."""


class ModelStewardCheckArguments(Arguments):
    provider_ids: list[Annotated[str, Field(pattern=_PROVIDER_ID_PATTERN)]] = Field(
        default_factory=list,
        max_length=steward.MODEL_STEWARD_MAX_PROVIDER_IDS,
        description=(
            "可选，只复检这些已配置的 provider id（最多16个）；空列表表示全量到期检查。"
            "传入非空列表时只复检指定服务，始终跳过全局 Agent 绑定修复；仍受单轮最多20次最小调用预算限制。"
        ),
    )
    repair_bindings: bool = Field(
        default=True,
        description=(
            "是否在全量体检后修复失效的 Agent 模型绑定；false 时只做服务与能力检查，不修改绑定。"
            "provider_ids 非空时为单服务复检，会跳过全局绑定修复。"
        ),
    )

    @field_validator("provider_ids")
    @classmethod
    def _dedupe_provider_ids(cls, value: list[str]) -> list[str]:
        ordered: list[str] = []
        for provider_id in value:
            if provider_id not in ordered:
                ordered.append(provider_id)
        return ordered


def contracts() -> dict[str, dict[str, Any]]:
    return {
        _ACTION_STATUS: {
            "action": _ACTION_STATUS,
            "description": _STATUS_DESCRIPTION,
            "governed": False,
            "parameters": ModelStewardStatusArguments.model_json_schema(),
        },
        _ACTION_CHECK: {
            "action": _ACTION_CHECK,
            "description": _CHECK_DESCRIPTION,
            "governed": True,
            "parameters": ModelStewardCheckArguments.model_json_schema(),
        },
    }


def action_names() -> frozenset[str]:
    return frozenset({_ACTION_STATUS, _ACTION_CHECK})


def validate_check_arguments(parameters: Any) -> dict[str, Any]:
    """Strict executable DTO validation shared by execution and approval."""
    try:
        values = ModelStewardCheckArguments.model_validate(parameters, strict=True).model_dump()
    except (ValidationError, TypeError, RecursionError) as exc:
        raise ValueError("Invalid model steward check arguments") from exc
    return values


def validate_status_arguments(parameters: Any) -> dict[str, Any]:
    try:
        return ModelStewardStatusArguments.model_validate(parameters, strict=True).model_dump()
    except (ValidationError, TypeError, RecursionError) as exc:
        raise ValueError("Invalid model steward status arguments") from exc


def model_steward_check_approval_summary(parameters: dict) -> dict[str, Any]:
    """Approval-only projection exposing the effective parameters verbatim."""
    values = validate_check_arguments(parameters)
    encoded = json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    provider_ids = list(values["provider_ids"])
    targets = {
        "provider_ids": ",".join(provider_ids) if provider_ids else "all_due",
        "repair_bindings": "true" if values["repair_bindings"] else "false",
        "round_budget": str(steward.MODEL_STEWARD_ROUND_BUDGET),
    }
    description = "按个人助理请求立即巡检已配置模型服务，单轮最多发出 20 次最小真实调用（单模型每轮最多 3 次）。"
    if provider_ids:
        description += (
            f"仅复检指定 {len(provider_ids)} 个服务，不修复 Agent 绑定（跳过全局绑定修复）。"
        )
    else:
        description += (
            "体检后会修复失效的 Agent 模型绑定。"
            if values["repair_bindings"]
            else "本次不修复 Agent 绑定。"
        )
        description += "覆盖全部已配置的到期服务。"
    description += "不会自动停用/删除服务或切换默认模型；高风险事项只列为待确认提案。"
    return {
        "assistantAction": _ACTION_CHECK,
        "assistantProviderPreviewVersion": 1,
        "assistantParametersDigest": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        "assistantTargets": targets,
        "assistantDetailsOmitted": False,
        "assistantOperationDescription": description,
    }


def _status_result(runtime: dict | None) -> dict[str, Any]:
    try:
        result = steward.read_model_steward_status()
    except Exception:
        result = {
            "ok": True,
            "action": _ACTION_STATUS,
            "status": "unavailable",
            "state": "unavailable",
            "checkedAt": None,
            "lastAttemptAt": None,
            "nextCheckAt": None,
            "error": "state_unavailable",
            "budget": steward._default_budget(),
            "summary": {},
            "changes": [],
            "proposals": [],
            "requiresConfirmation": False,
            "unresolved": [],
            "warnings": [],
            "providers": [],
            "errors": [{"component": "state", "ok": False, "error": "state_unavailable"}],
            "report": None,
        }
    if isinstance(result, dict):
        result.setdefault("action", _ACTION_STATUS)
        return result
    return {"ok": False, "action": _ACTION_STATUS, "status": "unavailable", "error": "status_unavailable"}


def _check_result(
    parameters: dict,
    runtime: dict | None,
    governed: bool,
    *,
    cancel_checker: Any = None,
) -> dict[str, Any]:
    if governed is not True:
        return {**_APPROVAL_GUIDANCE, "action": _ACTION_CHECK}
    values = validate_check_arguments(parameters)
    try:
        result = steward.run_model_steward_check(
            force_provider_ids=values["provider_ids"] or None,
            repair_bindings=bool(values["repair_bindings"]),
            round_budget=steward.MODEL_STEWARD_ROUND_BUDGET,
            source="manual",
            cancel_checker=cancel_checker,
        )
    except Exception:
        return {
            "ok": False,
            "action": _ACTION_CHECK,
            "status": "failed",
            "checkedAt": steward.iso_utc(),
            "summary": {},
            "serviceRound": {"ok": False, "error": "steward_unavailable"},
            "bindingRepair": {"ok": False, "error": "steward_unavailable"} if values["repair_bindings"] else {"ok": True, "skipped": True},
            "proposals": [],
            "errors": [{"component": "steward", "ok": False, "error": "steward_unavailable"}],
            "budget": steward._default_budget(),
        }
    if isinstance(result, dict):
        result.setdefault("action", _ACTION_CHECK)
        result.setdefault("requestedProviderIds", values["provider_ids"])
        result.setdefault("repairBindingsRequested", bool(values["repair_bindings"]))
        return result
    return {
        "ok": False,
        "action": _ACTION_CHECK,
        "status": "failed",
        "checkedAt": steward.iso_utc(),
        "error": "steward_result_invalid",
        "proposals": [],
    }


def execute(
    action: str,
    parameters: dict,
    runtime: dict,
    *,
    governed: bool = False,
    cancel_checker: Any = None,
) -> dict[str, Any]:
    if action == _ACTION_STATUS:
        validate_status_arguments(parameters)
        return _status_result(runtime)
    if action == _ACTION_CHECK:
        return _check_result(
            parameters,
            runtime,
            governed,
            cancel_checker=cancel_checker,
        )
    return {"ok": False, "status": "blocked", "error": "unknown_action"}


__all__ = [
    "ModelStewardCheckArguments",
    "ModelStewardStatusArguments",
    "action_names",
    "contracts",
    "execute",
    "model_steward_check_approval_summary",
    "validate_check_arguments",
    "validate_status_arguments",
]
