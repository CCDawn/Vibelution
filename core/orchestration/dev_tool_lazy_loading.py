"""Launcher personal-assistant lazy loading for development tools.

Only the model-visible tool schema is delayed. Policy membership, authorization,
approval classification and execution stay on their existing owners. Activation
is process-local, keyed by (agentId, sessionId, turnId), and expires when the
turn changes; nothing here is persisted.
"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any


LAUNCHER_DEV_TOOLBOX_TOOL_NAME = "personal_assistant_dev_toolbox_tool"

# Concise directory returned by the toolbox `index` action. Entries deliberately
# omit argument schemas; the model sees full schemas only after loading tools.
# The 15 names must stay equal to
# core.web.services.personal_assistant_service.DEV_TOOLS (guarded by tests).
DEV_TOOL_CATALOG: dict[str, dict[str, str]] = {
    "grep_search_tool": {
        "group": "搜索",
        "purpose": "按文本或正则表达式搜索仓库文件内容",
        "risk": "read",
    },
    "glob_tool": {
        "group": "搜索",
        "purpose": "按路径通配模式查找仓库文件",
        "risk": "read",
    },
    "code_symbol_tool": {
        "group": "搜索",
        "purpose": "查询代码符号定义、引用与影响范围",
        "risk": "read",
    },
    "read_file_tool": {
        "group": "读取",
        "purpose": "读取指定文件的文本内容",
        "risk": "read",
    },
    "apply_patch_tool": {
        "group": "编辑",
        "purpose": "按补丁文本修改文件内容",
        "risk": "write",
    },
    "apply_diff_edit_tool": {
        "group": "编辑",
        "purpose": "按行级差异修改文件内容",
        "risk": "write",
    },
    "write_file_tool": {
        "group": "编辑",
        "purpose": "写入或覆盖指定文件内容",
        "risk": "write",
    },
    "cli_tool": {
        "group": "执行",
        "purpose": "运行受控的命令行命令",
        "risk": "execute",
    },
    "python_lint_tool": {
        "group": "质量",
        "purpose": "运行 Python 静态检查",
        "risk": "read",
    },
    "run_test_for_tool": {
        "group": "质量",
        "purpose": "运行映射到源码位置的测试用例",
        "risk": "execute",
    },
    "dev_task_board_tool": {
        "group": "任务",
        "purpose": "读写开发团队任务板状态",
        "risk": "write",
    },
    "get_git_status_summary_tool": {
        "group": "Git",
        "purpose": "查看工作区 Git 状态摘要",
        "risk": "read",
    },
    "get_recent_changes_tool": {
        "group": "Git",
        "purpose": "查看近期代码变更摘要",
        "risk": "read",
    },
    "personal_assistant_git_tool": {
        "group": "Git",
        "purpose": "在当前项目执行受限 Git 读写动作",
        "risk": "write",
    },
    "personal_assistant_startup_diagnosis_tool": {
        "group": "诊断",
        "purpose": "汇总启动与运行诊断摘要",
        "risk": "read",
    },
}
LAZY_DEV_TOOL_NAMES: tuple[str, ...] = tuple(DEV_TOOL_CATALOG)
LAZY_DEV_TOOL_NAME_SET: frozenset[str] = frozenset(LAZY_DEV_TOOL_NAMES)

_LAZY_ACTIVATION_MAX_ENTRIES = 128
_LAZY_ACTIVATION_LOCK = threading.RLock()
_LAZY_ACTIVATIONS: "OrderedDict[tuple[str, str, str], frozenset[str]]" = OrderedDict()


def lazy_dev_tool_loading_enabled() -> bool:
    """Only the dedicated Launcher assistant process delays these schemas."""

    from core.infrastructure.native_runtime import is_launcher_assistant_process

    return bool(is_launcher_assistant_process())


def _clean(value: Any) -> str:
    return str(value or "").strip()


def resolve_active_turn_identity(
    *,
    fallback_agent_id: str = "",
    fallback_session_id: str = "",
    fallback_turn_id: str = "",
) -> tuple[str, str, str]:
    """Resolve (agentId, sessionId, turnId) from the active turn or runtime env.

    The explicit binding wins over an unrelated active context; when the binding
    matches (or is empty), the active turn context is authoritative so the
    loader tool and the Agent runtime share one key.
    """

    candidate_agent = _clean(fallback_agent_id)
    candidate_session = _clean(fallback_session_id)
    candidate_turn = _clean(fallback_turn_id)
    runtime: Mapping[str, Any] = {}
    try:
        from core.web.services.agent_directory_service import current_agent_runtime

        value = current_agent_runtime()
        if isinstance(value, Mapping):
            runtime = value
    except Exception:  # noqa: BLE001 - optional context must not break unit callers.
        runtime = {}
    runtime_agent = _clean(runtime.get("agentId"))
    runtime_session = _clean(runtime.get("sessionId"))
    runtime_turn = _clean(runtime.get("turnId"))
    if (
        runtime_agent
        and runtime_session
        and runtime_turn
        and (not candidate_agent or candidate_agent == runtime_agent)
        and (not candidate_session or candidate_session == runtime_session)
    ):
        return runtime_agent, runtime_session, runtime_turn
    agent_id = (
        candidate_agent
        or runtime_agent
        or _clean(os.environ.get("VIBELUTION_TURN_AGENT_ID"))
        or _clean(os.environ.get("VIBELUTION_AGENT_ID"))
    )
    session_id = (
        candidate_session
        or runtime_session
        or _clean(os.environ.get("VIBELUTION_TURN_SESSION_ID"))
        or _clean(os.environ.get("VIBELUTION_AGENT_DIRECT_SESSION_ID"))
    )
    turn_id = (
        candidate_turn
        or runtime_turn
        or _clean(os.environ.get("VIBELUTION_TURN_RUN_ID"))
    )
    return agent_id, session_id, turn_id


def active_dev_tool_names(identity: tuple[str, str, str]) -> frozenset[str]:
    """Return the active lazy dev tools for one complete turn identity."""

    agent_id, session_id, turn_id = identity
    if not agent_id or not session_id or not turn_id:
        return frozenset()
    with _LAZY_ACTIVATION_LOCK:
        return _LAZY_ACTIVATIONS.get((agent_id, session_id, turn_id), frozenset())


def is_lazy_dev_tool_loaded(tool_name: str, identity: tuple[str, str, str]) -> bool:
    """True for non-lazy tools and for lazy dev tools loaded in this turn."""

    name = _clean(tool_name)
    if name not in LAZY_DEV_TOOL_NAME_SET:
        return True
    return name in active_dev_tool_names(identity)


def filter_inactive_lazy_dev_tools(
    tools: Sequence[Any],
    identity: tuple[str, str, str],
) -> list[Any]:
    """Keep tool order while dropping lazy dev tools not loaded this turn."""

    active = active_dev_tool_names(identity)
    if not active:
        return [
            tool
            for tool in tools
            if _clean(getattr(tool, "name", "")) not in LAZY_DEV_TOOL_NAME_SET
        ]
    return [
        tool
        for tool in tools
        if _clean(getattr(tool, "name", "")) not in LAZY_DEV_TOOL_NAME_SET
        or _clean(getattr(tool, "name", "")) in active
    ]


def load_dev_tools(
    requested: Sequence[Any],
    *,
    executable_tools: Iterable[str],
    identity: tuple[str, str, str],
) -> dict[str, Any]:
    """Activate an authorized subset for one turn, rejecting everything else."""

    agent_id, session_id, turn_id = (_clean(part) for part in identity)
    identity_ready = bool(agent_id and session_id and turn_id)
    executable = {_clean(name) for name in executable_tools if _clean(name)}
    requested_names: list[str] = []
    for item in requested:
        name = _clean(item)
        if name and name not in requested_names:
            requested_names.append(name)
    loaded: list[str] = []
    rejected: list[dict[str, str]] = []
    for name in requested_names:
        if name not in LAZY_DEV_TOOL_NAME_SET:
            rejected.append({"name": name, "reason": "unknown_tool"})
            continue
        if name not in executable:
            rejected.append({"name": name, "reason": "not_executable_this_turn"})
            continue
        if not identity_ready:
            rejected.append({"name": name, "reason": "turn_identity_unavailable"})
            continue
        loaded.append(name)
    if loaded:
        key = (agent_id, session_id, turn_id)
        with _LAZY_ACTIVATION_LOCK:
            merged = _LAZY_ACTIVATIONS.get(key, frozenset()) | frozenset(loaded)
            _LAZY_ACTIVATIONS[key] = merged
            _LAZY_ACTIVATIONS.move_to_end(key)
            # A newer turn for the same agent/session supersedes older state.
            for other_key in [
                item
                for item in _LAZY_ACTIVATIONS
                if item[0] == agent_id and item[1] == session_id and item[2] != turn_id
            ]:
                _LAZY_ACTIVATIONS.pop(other_key, None)
            while len(_LAZY_ACTIVATIONS) > _LAZY_ACTIVATION_MAX_ENTRIES:
                _LAZY_ACTIVATIONS.popitem(last=False)
    active = sorted(active_dev_tool_names((agent_id, session_id, turn_id)))
    return {
        "loaded": loaded,
        "rejected": rejected,
        "activeTools": active,
        "loadedCount": len(active),
    }


def _dev_tool_catalog_entries(active: frozenset[str]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for name in LAZY_DEV_TOOL_NAMES:
        metadata = DEV_TOOL_CATALOG[name]
        entries.append(
            {
                "name": name,
                "group": metadata["group"],
                "purpose": metadata["purpose"],
                "risk": metadata["risk"],
                "loaded": name in active,
            }
        )
    return entries


def _current_execution_authorization() -> Any:
    try:
        from core.authorization.tool_authorization_service import current_execution_authorization

        return current_execution_authorization()
    except Exception:  # noqa: BLE001 - missing authorization fails closed below.
        return None


def execute_dev_toolbox_tool(action: str = "index", tools: Sequence[Any] | None = None) -> dict[str, Any]:
    """Execute the Launcher toolbox index/load action without granting rights."""

    normalized_action = _clean(action).lower() or "index"
    identity = resolve_active_turn_identity()
    active = active_dev_tool_names(identity)
    if normalized_action == "index":
        return {
            "ok": True,
            "status": "index",
            "tools": _dev_tool_catalog_entries(active),
            "activeTools": sorted(active),
            "loadedCount": len(active),
            "note": "用 action=load 和 tools 数组激活本轮需要的工具；未加载的工具调用会被拒绝；加载不授予或扩大权限，写入和执行仍走原生授权与审批。",
        }
    if normalized_action != "load":
        return {
            "ok": False,
            "status": "invalid_action",
            "error": "action 只支持 index 或 load",
            "allowedActions": ["index", "load"],
        }
    if tools is None or isinstance(tools, (str, bytes, bytearray, Mapping)):
        return {
            "ok": False,
            "status": "invalid_arguments",
            "error": "tools 必须是工具名数组",
        }
    requested = list(tools)
    if not requested:
        return {
            "ok": False,
            "status": "invalid_arguments",
            "error": "tools 不能为空数组",
        }
    context = _current_execution_authorization()
    if context is None:
        return {
            "ok": False,
            "status": "authorization_unavailable",
            "error": "当前回合缺少工具授权决策，不能加载工具",
        }
    context_agent = _clean(getattr(context, "agent_id", ""))
    context_turn = _clean(getattr(context, "turn_id", ""))
    agent_id, session_id, turn_id = identity
    identity = (
        agent_id or context_agent,
        session_id,
        turn_id or context_turn,
    )
    agent_id, session_id, turn_id = identity
    if context_agent and agent_id != context_agent:
        return {
            "ok": False,
            "status": "identity_mismatch",
            "error": "当前工具授权决策不属于该 Agent",
        }
    if context_turn and turn_id and turn_id != context_turn:
        return {
            "ok": False,
            "status": "identity_mismatch",
            "error": "当前工具授权决策不属于该回合",
        }
    executable = tuple(_clean(name) for name in (getattr(context, "executable_tools", ()) or ()))
    result = load_dev_tools(requested, executable_tools=executable, identity=identity)
    loaded = result["loaded"]
    rejected = result["rejected"]
    status = "loaded" if not rejected else ("partial" if loaded else "rejected")
    return {
        "ok": not rejected,
        "status": status,
        **result,
        "note": "已加载工具在本轮后续模型迭代中可用，并继续走原生 ToolExecutor、授权与审批；未加载或未授权工具不能调用。",
    }


def reset_lazy_dev_tool_state() -> None:
    """Clear process-local activation state (tests and lifecycle shutdown)."""

    with _LAZY_ACTIVATION_LOCK:
        _LAZY_ACTIVATIONS.clear()
