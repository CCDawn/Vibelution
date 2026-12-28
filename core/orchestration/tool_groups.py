"""Project a single Agent attempt's visible tools, never its execution registry."""

from __future__ import annotations

import json
from copy import copy
from dataclasses import dataclass, replace
from typing import Any

from langchain_core.messages import AIMessage, ToolMessage

from core.llm.types import CanonicalToolCall, TurnOutcome
from core.orchestration.tool_authorization_binding import EXECUTION_DENY_HINT_PREFIX

# The keys below are model vocabulary only. A key is offered iff its native
# tool survived binding for this attempt. No group is a grantable tool.
_GROUPS = {
    "terminal_tool": (
        "执行本地命令或继续已有终端会话",
        {
            "run": "cli_tool",
            "start": "exec_command",
            "stdin": "write_stdin",
        },
    ),
    "workspace_edit_tool": (
        "编辑文件",
        {
            "replace": "apply_diff_edit_tool",
            "patch": "apply_patch_tool",
            "write": "write_file_tool",
        },
    ),
    "git_inspect_tool": (
        "只读查看 Git 状态、历史或工作树",
        {
            "status": "get_git_status_summary_tool",
            "changes": "get_recent_changes_tool",
            "worktree": "explain_current_worktree_tool",
        },
    ),
    "knowledge_governance_tool": (
        "只读查看知识库治理信息",
        {
            "plan": "knowledge_governance_plan_tool",
            "tasks": "knowledge_governance_tasks_tool",
            "recommendations": "knowledge_steward_recommendations_tool",
            "workbench": "knowledge_steward_workbench_tool",
            "health": "knowledge_operations_health_tool",
        },
    ),
    "memory_lookup_tool": (
        "只读检索记忆或知识，按所需范围选择一项",
        {
            "lookup": "unified_memory_search_tool",
            "research": "research_knowledge_query_tool",
            "long_term": "search_memory_tool",
            "private": "search_agent_private_memory_tool",
        },
    ),
    "public_search_tool": (
        "搜索公开资料，按来源选择一项",
        {
            "web": "batch_web_search_tool",
            "papers": "paper_search_tool",
            "projects": "project_search_tool",
            "news": "news_search_tool",
            "single": "web_search_tool",
        },
    ),
}


def is_group_name(name: str) -> bool:
    return name in _GROUPS


def _description(label: str, properties: dict) -> str:
    # Show an envelope using only operations available on this attempt.
    first = next(iter(properties))
    example = {"query": "关键词"} if "query" in properties[first]["properties"] else {}
    shape = json.dumps({first: example}, ensure_ascii=False)
    return (
        f"{label}。操作名任选一个：{', '.join(properties)}。"
        f"外层格式示例 {shape}。按所选操作的参数说明填写内层对象，无参数传 {{}}。"
        "禁止把操作参数直接放在顶层。"
    )


@dataclass(frozen=True)
class AttemptToolGroups:
    routes: dict[str, dict[str, str]]

    def _decode(self, call: CanonicalToolCall) -> CanonicalToolCall:
        # Invalid envelopes remain unregistered calls for the existing hidden
        # tool guard. Never guess a default or use a caller-supplied tool name.
        routes = self.routes.get(call.name)
        if not routes or len(call.arguments) != 1:
            return call
        ((action, args),) = call.copy_arguments().items()
        native = routes.get(action)
        if not native or not isinstance(args, dict):
            return call
        return replace(call, name=native, arguments=args)

    def restore(self, outcome: TurnOutcome) -> TurnOutcome:
        if not self.routes or not outcome.tool_calls:
            return outcome
        return replace(
            outcome, tool_calls=tuple(self._decode(c) for c in outcome.tool_calls)
        )

    def history(self, messages: list) -> list:
        """Copy only affected messages. The journal and provider replay stay native."""
        if not self.routes:
            return messages
        reverse = {
            name: (group, key)
            for group, ops in self.routes.items()
            for key, name in ops.items()
        }
        result = []
        for message in messages:
            if isinstance(message, AIMessage) and any(
                c["name"] in reverse for c in message.tool_calls
            ):
                calls = []
                for call in message.tool_calls:
                    if call["name"] in reverse:
                        group, key = reverse[call["name"]]
                        call = {**call, "name": group, "args": {key: call["args"]}}
                    calls.append(call)
                message = message.model_copy(update={"tool_calls": calls})
            elif isinstance(message, ToolMessage) and message.name in reverse:
                message = message.model_copy(update={"name": reverse[message.name][0]})
            result.append(message)
        return result


def _name(tool: Any) -> str:
    if isinstance(tool, dict):
        return (tool.get("function") or {}).get("name", "")
    return getattr(tool, "name", "")


def group_attempt_tools(client: Any) -> tuple[Any, AttemptToolGroups]:
    """Use a shallow client view so cached clients and concurrent turns are isolated."""
    tools = getattr(client, "bound_tools", None) or ()
    by_name = {_name(t): t for t in tools}
    routes = {}
    replacements = {}
    denied = set()
    for group, (label, members) in _GROUPS.items():
        if group in by_name:
            continue  # A real tool with this name must keep its original meaning.
        actions = {}
        properties = {}
        for key, name in members.items():
            tool = by_name.get(name)
            schema = getattr(tool, "args_schema", None)
            if not hasattr(schema, "model_json_schema"):
                continue
            description = tool.description or ""
            if EXECUTION_DENY_HINT_PREFIX.strip() in description:
                # Keep the original denial on the bound client for diagnostics,
                # but do not advertise an unusable alternative to the model.
                denied.add(name)
                continue
            params = schema.model_json_schema()
            actions[key] = name
            properties[key] = {**params, "description": description}
        if not actions:
            continue
        routes[group] = actions
        function = {
            "name": group,
            "description": _description(label, properties),
            "parameters": {
                "type": "object",
                "properties": properties,
                "additionalProperties": False,
                "minProperties": 1,
                "maxProperties": 1,
            },
        }
        for name in actions.values():
            replacements[name] = function
    if not routes and not denied:
        return client, AttemptToolGroups({})
    projected = []
    emitted = set()
    for tool in tools:
        name = _name(tool)
        if name in denied:
            continue
        function = replacements.get(name)
        if function is None:
            projected.append(tool)
        elif function["name"] not in emitted:
            projected.append({"type": "function", "function": function})
            emitted.add(function["name"])
    view = copy(client)
    view.bound_tools = projected
    return view, AttemptToolGroups(routes)
