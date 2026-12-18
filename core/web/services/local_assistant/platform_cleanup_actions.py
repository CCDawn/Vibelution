"""Assistant-governed platform cleanup overview, plan and execute actions.

``platform_cleanup_overview`` and ``platform_cleanup_plan`` are read-only
views over the platform cleanup engine; ``platform_cleanup_execute`` is a
destructive action that only consumes a planId and fingerprint produced by the
current engine plan. Arbitrary paths are never accepted: the project root is
resolved from the host-authorized dispatch registry (then the machine
instances registry), and the redirected assistant profile ``PROJECT_ROOT`` is
never treated as a Git workspace.
"""
from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .branch_cleanup_actions import _dispatch_registered_roots, _registry_project_roots


CleanupCategory = Literal[
    "frontend_builds",
    "runtime_scenes",
    "project_snapshots",
    "hot_restart_failure_packages",
    "desktop_shell_packages",
    "repo_desktop_staging",
    "deleted_session_residue",
    "dead_instance_storage",
    "runtime_manager_results",
    "terminal_work_runs",
    "quarantine_expired",
]

_ITEM_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$"
_PLAN_ID_PATTERN = r"^pcp_[0-9a-f]{32}$"
_FINGERPRINT_PATTERN = r"^[0-9a-f]{64}$"
_MAX_RULES = 12
_MAX_ITEM_IDS = 200
_MAX_PLAN_BYTES = 20 * 1024 ** 3

ACTION_NAMES = frozenset({
    "platform_cleanup_overview",
    "platform_cleanup_plan",
    "platform_cleanup_execute",
})


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def _exact_optional_int(value: Any) -> Any:
    """Reject bools and other int-like values even under strict validation."""
    if value is not None and type(value) is not int:
        raise ValueError("must be an integer")
    return value


class PlatformCleanupOverview(Arguments):
    pass


class CleanupRule(Arguments):
    category: CleanupCategory
    older_than_days: int | None = Field(default=None, ge=0, le=3650)
    keep_newest: int | None = Field(default=None, ge=0, le=1000)
    item_ids: list[Annotated[str, Field(pattern=_ITEM_ID_PATTERN)]] | None = Field(
        default=None, min_length=1, max_length=_MAX_ITEM_IDS
    )

    @field_validator("older_than_days", "keep_newest", mode="before")
    @classmethod
    def _strict_int(cls, value: Any) -> Any:
        return _exact_optional_int(value)

    @field_validator("item_ids")
    @classmethod
    def _dedupe_item_ids(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        seen: set[str] = set()
        unique: list[str] = []
        for item in value:
            if item not in seen:
                seen.add(item)
                unique.append(item)
        return unique

    @model_validator(mode="after")
    def _validate_quarantine_rule(self) -> "CleanupRule":
        if self.category == "quarantine_expired":
            if self.older_than_days not in (None, 0):
                raise ValueError("quarantine_expired only allows older_than_days 0 or null")
            if self.keep_newest not in (None, 0):
                raise ValueError("quarantine_expired only allows keep_newest 0 or null")
        elif self.older_than_days == 0:
            raise ValueError("older_than_days must be at least 1")
        return self


class PlatformCleanupPlan(Arguments):
    rules: list[CleanupRule] = Field(min_length=1, max_length=_MAX_RULES)
    max_bytes: int | None = Field(default=None, ge=1, le=_MAX_PLAN_BYTES)

    @field_validator("max_bytes", mode="before")
    @classmethod
    def _strict_max_bytes(cls, value: Any) -> Any:
        return _exact_optional_int(value)

    @model_validator(mode="after")
    def _unique_categories(self) -> "PlatformCleanupPlan":
        seen: set[str] = set()
        for rule in self.rules:
            if rule.category in seen:
                raise ValueError("duplicate rule category")
            seen.add(rule.category)
        return self


class PlatformCleanupExecute(Arguments):
    plan_id: str = Field(pattern=_PLAN_ID_PATTERN)
    fingerprint: str = Field(pattern=_FINGERPRINT_PATTERN)


def contracts() -> dict[str, dict[str, Any]]:
    """Closed descriptors for the launcher-local allowlist."""
    return {
        "platform_cleanup_overview": {
            "action": "platform_cleanup_overview",
            "governed": False,
            "description": (
                "只读查看平台清理总览（按类别返回可清理/受保护数量与字节、策略、样本、最近清理记录、隔离区占用），"
                "不删除、不接受路径；类别覆盖旧前端构建、运行现场日志、项目快照、热重启失败包、桌面壳旧包、"
                "项目桌面壳暂存、已删除会话残留、已确证死亡实例存储、运行控制面旧回执、终态工作运行快照与到期隔离区；"
                "由个人助理根据用户请求或对话上下文主动使用"
                "（用户提到磁盘/卡顿/清理/旧文件/旧任务，或刚完成一批分支/任务/版本更新时），"
                "系统没有后台定时巡检；用户目标及影响明确时沿用当前有效授权。"
            ),
            "parameters": PlatformCleanupOverview.model_json_schema(),
        },
        "platform_cleanup_plan": {
            "action": "platform_cleanup_plan",
            "governed": False,
            "description": (
                "只读制定一次平台清理计划（不删除），按已登记类别与条件"
                "（older_than_days、keep_newest、item_ids、max_bytes）选择有界条目，"
                "含项目桌面壳暂存、运行控制面旧回执、终态工作运行快照等新增类别；"
                "返回 planId、fingerprint、30 分钟过期时间、预计释放/隔离摘要与规则统计；"
                "不接受任意路径；归档/活跃会话、当前构建/运行现场、待处理队列引用或未终结的运行记录、"
                "存活实例和隔离期内条目不会被选中；"
                "由个人助理按需主动判断使用，没有后台定时巡检。"
            ),
            "parameters": PlatformCleanupPlan.model_json_schema(),
        },
        "platform_cleanup_execute": {
            "action": "platform_cleanup_execute",
            "governed": True,
            "description": (
                "经原生审批策略执行一次性清理计划，只接受 plan_id 与 fingerprint"
                "（来自当前有效 platform_cleanup_plan）；"
                "执行前重验未过期/未使用/指纹一致并重扫每条是否仍可清理、未受保护且大小未明显变化；"
                "按类别删除或移入同盘隔离区（隔离区仅用于项目快照 14 天、已删除会话残留 7 天，上限 8 GiB）；"
                "项目桌面壳暂存、运行控制面旧回执与终态工作运行快照直接删除而不进入隔离区；"
                "不能传任意路径，不清归档/活跃会话、当前活跃构建/运行现场、存活实例或隔离期内条目；"
                "结果未知或已使用时不会重跑，应重新总览/制定计划；"
                "没有后台定时巡检，由个人助理按用户请求或上下文主动判断后调用。"
            ),
            "parameters": PlatformCleanupExecute.model_json_schema(),
        },
    }


_APPROVAL_GUIDANCE = {
    "ok": False,
    "status": "approval_required",
    "tool": "personal_assistant_manage_tool",
    "message": "使用 manage，action 保持不变，arguments_json 为这些参数的JSON；等待原生审批后执行。",
}

_MODELS: dict[str, type[Arguments]] = {
    "platform_cleanup_overview": PlatformCleanupOverview,
    "platform_cleanup_plan": PlatformCleanupPlan,
    "platform_cleanup_execute": PlatformCleanupExecute,
}

_DEFAULT_STATUS = {
    "platform_cleanup_overview": "observed",
    "platform_cleanup_plan": "planned",
    "platform_cleanup_execute": "applied",
}


def execute(action: str, parameters: dict, runtime: dict, *, governed: bool = False) -> dict:
    """Validate the closed DTO, resolve the root, then call the cleanup engine."""
    if action not in ACTION_NAMES:
        return {"ok": False, "status": "blocked", "error": "unknown_action"}
    if not isinstance(parameters, dict):
        return _invalid_input(action)
    try:
        args = _MODELS[action].model_validate(parameters)
    except (ValueError, TypeError):
        return _invalid_input(action)
    if action == "platform_cleanup_execute" and governed is not True:
        return {**_APPROVAL_GUIDANCE, "action": action, "error": "native_approval_required",
                "nextAction": action}
    root, failure = _resolve_project_root(runtime)
    if failure is not None:
        return {**failure, "action": action}
    if root is None:
        return {**_root_failure(
            "project_root_unavailable",
            "无法确定当前工作台项目根：宿主进程没有已登记的主线项目根可用；请先在 Launcher 打开项目后重试，不把助理目录当作 Git 工作区。",
        ), "action": action}
    try:
        from core.assistant_runtime import platform_cleanup as engine

        if action == "platform_cleanup_overview":
            result = engine.overview(root)
        elif action == "platform_cleanup_plan":
            rules = [rule.model_dump() for rule in args.rules]
            result = engine.plan_cleanup(root, rules, max_bytes=args.max_bytes)
        else:
            result = engine.execute_cleanup(root, args.plan_id, args.fingerprint)
    except Exception:
        return {
            "ok": False,
            "status": "failed",
            "action": action,
            "error": "cleanup_engine_failed",
            "message": "清理操作失败；未确认的结果不要自动重试。",
        }
    return _engine_result(action, result)


def _invalid_input(action: str) -> dict:
    return {
        "ok": False,
        "status": "blocked",
        "action": action,
        "error": "invalid_input",
        "message": f"参数不符合 {action} 的 schema；请重新 describe 并按其 parameters 传参。",
    }


def _root_failure(error: str, message: str) -> dict:
    return {"ok": False, "status": "unavailable", "error": error, "message": message}


def _resolve_project_root(runtime: dict | None) -> tuple[Path | None, dict | None]:
    """Resolve the managed main-line project root without model input.

    The host-authorized dispatch project registry is authoritative; the
    machine instances registry is a last fallback (main-line rows only). Zero
    or ambiguous roots stay fail-closed, and the redirected assistant profile
    ``PROJECT_ROOT`` is never guessed as a workspace.
    """
    roots = _dispatch_registered_roots()
    if len(roots) == 1:
        return roots[0], None
    if len(roots) > 1:
        return None, _root_failure(
            "project_root_ambiguous",
            "宿主登记了多个主线项目根（真多项目工作台），无法确定要清理哪个工作台；请先在 Launcher 聚焦目标项目后重试，不自动猜测。",
        )
    roots = _registry_project_roots()
    if len(roots) == 1:
        return roots[0], None
    if len(roots) > 1:
        return None, _root_failure(
            "project_root_ambiguous",
            "本机实例注册表存在多个主线候选项目根，无法确定目标工作台；请先在 Launcher 打开目标项目后重试，不自动猜测。",
        )
    return None, _root_failure(
        "project_root_unavailable",
        "无法确定当前工作台项目根：宿主进程没有已登记的主线项目根可用；请先在 Launcher 打开项目后重试，不把助理目录当作 Git 工作区。",
    )


def _engine_result(action: str, result: Any) -> dict:
    payload = dict(result) if isinstance(result, dict) else {}
    payload.setdefault("action", action)
    if type(payload.get("ok")) is not bool:
        payload["ok"] = False
    if not isinstance(payload.get("status"), str) or not payload["status"]:
        payload["status"] = _DEFAULT_STATUS[action] if payload["ok"] else "failed"
    return payload
