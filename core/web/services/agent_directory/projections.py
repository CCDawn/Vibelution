"""Agent directory list/get API projection helpers.

Claim scope: list/get agents, API hydration cache, runtime context block,
and agent-to-API summary/detail builders.

Late-bound facade keeps monkeypatches stable.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import threading
import time
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..agent_config_authority import (
    normalize_permission_preset,
    permission_runtime_contract,
)


def _copy_json_safe(value: Any) -> Any:
    """Deep-copy JSON-shaped values without ``copy.deepcopy`` memo bookkeeping.

    与 ``repair_store._copy_json_value`` 同思路的递归快拷，额外对非 JSON
    类型（tuple / 自定义对象等注册表状态不应出现的值）回落
    ``copy.deepcopy``，因此对任意输入与 ``copy.deepcopy`` 结果等价：
    dict/list 结构性新建，标量（str/int/float/bool/None）不可变直接共享。
    """

    if isinstance(value, dict):
        return {key: _copy_json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy_json_safe(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return copy.deepcopy(value)


def _service():
    from core.web.services import agent_directory_service

    return agent_directory_service


def _format_personal_episodes_context(episodes: list[dict[str, Any]]) -> list[str]:
    s = _service()
    from . import episodic_memory as episodic_memory_mod
    from .personal_memory_selection import (
        PROMPT_EPISODE_LIMIT,
        select_prompt_personal_episodes,
    )

    selected = select_prompt_personal_episodes(episodes)
    if not selected:
        return ["## 个人记忆", "无"]
    lines = [
        "## 个人记忆",
        "本轮必须使用。这是当前 Agent 的跨会话私有记忆，不是世代交接，也不是团队/公共知识。",
    ]
    for item in selected[:PROMPT_EPISODE_LIMIT]:
        episode_id = str(item.get("episodeId") or item.get("eventId") or "").strip()
        kind = str(item.get("kind") or "note").strip() or "note"
        text = s.trim_lines(str(item.get("text") or ""), max_lines=episodic_memory_mod.PROMPT_TEXT_LINES)
        lines.append(f"- episodeId={episode_id} kind={kind}")
        if text:
            lines.append(f"  text: {text}")
    return lines


_TEAM_KNOWLEDGE_ACCESS_MAX_IDS = 12

# agent → 四类可访问 KB id 的进程内解析缓存：
# - 现状是每回合（群聊 ×N agent）一次 list_knowledge_overview，对每个
#   owner×base 全量读 items/proposals/batches JSONL，而结果只渲染 ≤12 个 ID。
# - 失效签名 = (memoryPolicy 知识库授权字段 JSON) + (agent 注册表文件 stat)
#   + (teams.json stat) + (team knowledge 存储层文件集 stat 遍历)。
#   agent 记录/memoryPolicy/ steward 角色变化 → 注册表 stat；KB 新建/ACL/
#   权限与存储内容变化 → knowledge_bases.json 等 stat；成员/角色变化 →
#   teams.json stat。全部只 stat 不读内容。
# - 签名不可靠（stat/遍历异常、遍历超限）时绕过缓存走实时查询，不缓存失败
#   结果，保持只读渲染路径的失败开放语义。
_TEAM_KNOWLEDGE_ACCESS_CACHE_LOCK = threading.RLock()
_TEAM_KNOWLEDGE_ACCESS_CACHE: dict[str, tuple[tuple[object, ...], dict[str, list[str]]]] = {}
_TEAM_KNOWLEDGE_ACCESS_CACHE_LIMIT = 256
_TEAM_KNOWLEDGE_STORAGE_FILENAMES = frozenset(
    {
        "knowledge_bases.json",
        "items.jsonl",
        "refinement_proposals.jsonl",
        "batches.jsonl",
    }
)
_TEAM_KNOWLEDGE_WALK_ENTRY_LIMIT = 4096


def _reset_team_knowledge_access_cache() -> None:
    """测试专用：清空团队知识访问解析缓存。"""

    with _TEAM_KNOWLEDGE_ACCESS_CACHE_LOCK:
        _TEAM_KNOWLEDGE_ACCESS_CACHE.clear()


def _path_stat_signature(path: Path) -> tuple[str, bool, int, int]:
    try:
        stat = path.stat()
    except OSError:
        return (str(path), False, 0, 0)
    return (str(path), True, int(stat.st_mtime_ns), int(stat.st_size))


def _team_knowledge_storage_signature() -> tuple[object, ...] | None:
    """Stat-only signature over the knowledge store, teams index and agent registry.

    只 stat 不读内容、不触发 seeded 播种复制：teams index 路径用
    ``sandboxed_workspace_path``（seed=False 语义）重建，与 ``_teams_index_path``
    解析结果一致但无写副作用。

    四类存储文件只可能出现在 ``agents/<ownerId>/knowledge`` 与
    ``teams/<ownerId>/knowledge``（store 全部经 ``_knowledge_root*`` 构造），
    因此 walk 只覆盖这两个 owner 级 knowledge 子树。此前遍历整个 workspace：
    真实实例 2 万+ 条目导致 ``_TEAM_KNOWLEDGE_WALK_ENTRY_LIMIT`` 必然触顶返回
    None，访问缓存在生产上从未生效，每轮重付全量 overview 成本。
    """

    try:
        from core.infrastructure import developer_sandbox
        from core.web.services import agent_directory_service, team_knowledge_service, team_service

        parts: list[tuple[object, ...]] = []
        root = team_knowledge_service._route_team_knowledge_workspace_path(seed=False)
        parts.append(("root", str(root)))
        visited = 0
        for owner_scope in ("agents", "teams"):
            try:
                owner_ids = sorted(os.listdir(root / owner_scope))
            except OSError:
                owner_ids = []
            for owner_id in owner_ids:
                knowledge_dir = root / owner_scope / owner_id / "knowledge"
                if not knowledge_dir.is_dir():
                    continue
                for dirpath, dirnames, filenames in os.walk(knowledge_dir):
                    dirnames.sort()
                    for name in sorted(filenames):
                        visited += 1
                        if visited > _TEAM_KNOWLEDGE_WALK_ENTRY_LIMIT:
                            return None
                        if name in _TEAM_KNOWLEDGE_STORAGE_FILENAMES:
                            parts.append(("file", *_path_stat_signature(Path(dirpath) / name)))
        project_root = Path(team_service.PROJECT_ROOT).resolve()
        teams_index = developer_sandbox.sandboxed_workspace_path(project_root, "teams") / "teams.json"
        parts.append(("teamsIndex", *_path_stat_signature(teams_index)))
        parts.append(("agentRegistry", *_path_stat_signature(agent_directory_service.registry_path())))
        return tuple(parts)
    except Exception:
        return None


def _team_knowledge_access_cache_signature(
    agent_id: str,
    memory_policy: dict[str, Any] | None,
) -> tuple[object, ...] | None:
    policy = memory_policy if isinstance(memory_policy, dict) else {}
    policy_fields: dict[str, Any] = {
        action: [str(item or "").strip() for item in list(policy.get(f"{action}KnowledgeBaseIds") or [])]
        for action in ("read", "propose", "review", "rate")
    }
    policy_fields["enabled"] = bool(policy.get("enabled", True))
    try:
        policy_json = json.dumps(policy_fields, sort_keys=True, ensure_ascii=True)
    except (TypeError, ValueError):
        return None
    storage_signature = _team_knowledge_storage_signature()
    if storage_signature is None:
        return None
    return ("v1", policy_json, storage_signature)


# 提示词消费者会把这里的 knowledge_base_id 原样传给 knowledge 工具，而服务端按
# 精确 ID 解析；空策略绝不渲染形如 ID 的占位串（历史占位 "team-membership" 会被
# agent 照抄进 knowledge_ingestion_tool 并触发 TeamKnowledgeNotFoundError）。
_TEAM_KNOWLEDGE_ACCESS_EMPTY_GUIDANCE = {
    "read": "未配置可读知识库；不要猜测或编造 knowledge_base_id，先用 knowledge overview 或 knowledge_governance_tasks_tool 查询真实知识库 ID",
    "propose": "未配置提案知识库；不要猜测或编造 knowledge_base_id，先用 knowledge overview 或 knowledge_governance_tasks_tool 查询真实知识库 ID，再调用 knowledge_ingestion_tool",
    "review": "未配置审核知识库；审核资格由 Team 审核角色与知识库 ACL 决定，不要猜测 knowledge_base_id",
    "rate": "未配置评分知识库；评分资格由 Team 审核角色与知识库 ACL 决定，不要猜测 knowledge_base_id",
}
_TEAM_KNOWLEDGE_ACCESS_LABELS = {
    "read": "ReadKnowledgeBaseIds",
    "propose": "ProposeKnowledgeBaseIds",
    "review": "ReviewKnowledgeBaseIds",
    "rate": "RateKnowledgeBaseIds",
}


def _format_knowledge_base_id_list(values: list[str]) -> str:
    shown = [str(item or "").strip() for item in values[:_TEAM_KNOWLEDGE_ACCESS_MAX_IDS] if str(item or "").strip()]
    text = ", ".join(shown)
    overflow = len(values) - len(shown)
    if overflow > 0:
        text = f"{text}, …(+{overflow})"
    return text


def _resolve_agent_knowledge_base_ids_by_action(
    agent_id: str,
    memory_policy: dict[str, Any] | None = None,
) -> dict[str, list[str]]:
    """Resolve real knowledge base ids the agent can read/propose/review/rate."""

    resolved: dict[str, list[str]] = {"read": [], "propose": [], "review": [], "rate": []}
    normalized_agent_id = str(agent_id or "").strip()
    if not normalized_agent_id:
        return resolved
    signature = _team_knowledge_access_cache_signature(normalized_agent_id, memory_policy)
    if signature is not None:
        with _TEAM_KNOWLEDGE_ACCESS_CACHE_LOCK:
            entry = _TEAM_KNOWLEDGE_ACCESS_CACHE.get(normalized_agent_id)
        if entry is not None and entry[0] == signature:
            return {action: list(items) for action, items in entry[1].items()}
    try:
        from core.web.services import team_knowledge_service

        # 投影是只读渲染路径：必须以 sync_roots=False 跳过 _sync_roots，否则
        # 它会把 chat_room/agent_directory/team 服务的全局 PROJECT_ROOT 改写成
        # team_knowledge 的根，劫持调用方（群聊轮次、会话 journal）已解析的根。
        overview = team_knowledge_service.list_knowledge_overview(
            agent_id=normalized_agent_id,
            sync_roots=False,
        )
    except Exception:
        # 投影渲染必须失败开放：查询异常时退回指引文本，不阻塞提示词构建。
        # 失败结果不进缓存：签名不变的下一次调用仍走实时查询自愈。
        return resolved
    for base in list(overview.get("knowledgeBases") or []):
        if not isinstance(base, dict):
            continue
        scoped_id = str(base.get("scopedKnowledgeBaseId") or base.get("knowledgeBaseId") or "").strip()
        if not scoped_id:
            continue
        permissions = base.get("permissions") if isinstance(base.get("permissions"), dict) else {}
        for action in resolved:
            if permissions.get(f"can{action.capitalize()}"):
                resolved[action].append(scoped_id)
    if signature is not None:
        with _TEAM_KNOWLEDGE_ACCESS_CACHE_LOCK:
            _TEAM_KNOWLEDGE_ACCESS_CACHE[normalized_agent_id] = (signature, copy.deepcopy(resolved))
            while len(_TEAM_KNOWLEDGE_ACCESS_CACHE) > _TEAM_KNOWLEDGE_ACCESS_CACHE_LIMIT:
                _TEAM_KNOWLEDGE_ACCESS_CACHE.pop(next(iter(_TEAM_KNOWLEDGE_ACCESS_CACHE)))
    return resolved


def _team_knowledge_access_lines(agent_id: str, memory_policy: dict[str, Any]) -> list[str]:
    policy_ids = {
        action: [
            str(item or "").strip()
            for item in list(memory_policy.get(f"{action}KnowledgeBaseIds") or [])
            if str(item or "").strip()
        ]
        for action in ("read", "propose", "review", "rate")
    }
    resolved: dict[str, list[str]] = {}
    if any(not items for items in policy_ids.values()):
        resolved = _resolve_agent_knowledge_base_ids_by_action(agent_id, memory_policy)
    lines = ["TeamKnowledgeAccess:"]
    for action in ("read", "propose", "review", "rate"):
        values = policy_ids[action] or resolved.get(action) or []
        if values:
            lines.append(f"- {_TEAM_KNOWLEDGE_ACCESS_LABELS[action]}: {_format_knowledge_base_id_list(values)}")
        else:
            lines.append(f"- {_TEAM_KNOWLEDGE_ACCESS_LABELS[action]}: {_TEAM_KNOWLEDGE_ACCESS_EMPTY_GUIDANCE[action]}")
    return lines


# Tools the lint/test/git reserve lines tell the model to spend calls on.
# A non-empty allow-list that cannot call any of these skips that reserve.
# An empty allow-list stays full access and keeps the coding budget.
_CODING_BUDGET_TOOLS = frozenset({
    "code_symbol_tool",
    "grep_search_tool",
    "glob_tool",
    "read_file_tool",
    "python_lint_tool",
    "run_test_for_tool",
    "cli_tool",
    "get_git_status_summary_tool",
    "apply_patch_tool",
    "apply_diff_edit_tool",
    "write_file_tool",
})


def _runtime_tool_budget_lines(max_calls: int, allowed_tools: list[str] | None) -> list[str]:
    if max_calls <= 0:
        return []
    names = [str(item or "").strip() for item in (allowed_tools or []) if str(item or "").strip()]
    suppress_coding = bool(names) and set(names).isdisjoint(_CODING_BUDGET_TOOLS)
    if suppress_coding:
        return [
            f"ToolCallBudget: maxCallsPerTurn={max_calls}",
            f"- Explore/search budget soft cap: <= {max_calls}",
        ]
    reserve = max(2, min(3, max_calls // 8 or 2))
    explore_cap = max(1, max_calls - reserve)
    return [
        f"ToolCallBudget: maxCallsPerTurn={max_calls}",
        f"- Explore/search budget soft cap: <= {explore_cap}",
        f"- Reserve at least {reserve} calls for lint/test/git verification",
        "- After one shell failure of the same intent, switch to code_symbol_tool/grep_search_tool",
    ]


def build_agent_runtime_static_lines(
    agent_id: str,
    *,
    agent_snapshot: dict[str, Any] | None = None,
    memory_policy_snapshot: dict[str, Any] | None = None,
    tool_policy_snapshot: dict[str, Any] | None = None,
) -> list[str]:
    """Render the session-frozen (cache-prefix) half of the runtime block.

    身份 / 记忆根 / 额度 / 知识授权 / persona / task 行在会话内字节稳定；
    ContextEngine 把本函数放进冻结 produce 闭包，冻结命中时整段跳过。
    与 dynamic 半段（``build_agent_runtime_dynamic_lines``）拼接后必须与
    旧整块渲染逐字节一致；动态标记（个人记忆 / GroupContextEvents /
    AgentInboxMessages）只会出现在 dynamic 半段的首部。
    """
    s = _service()
    agent = dict(agent_snapshot) if isinstance(agent_snapshot, dict) else s.get_agent(agent_id)
    if not agent:
        return []
    memory_policy = (
        dict(memory_policy_snapshot)
        if isinstance(memory_policy_snapshot, dict)
        else s.resolve_memory_policy_for_agent(agent_id)
    )
    resolved_agent_id = str(agent.get("agentId") or agent_id or "").strip()
    tool_policy = (
        agent.get("toolPolicy")
        if isinstance(agent.get("toolPolicy"), dict)
        else (
            tool_policy_snapshot
            if isinstance(tool_policy_snapshot, dict)
            else s.resolve_tool_policy_for_agent(resolved_agent_id)
        )
    )
    allowed_tools: list[str] = []
    if isinstance(tool_policy, dict):
        raw_allowed = tool_policy.get("allowedTools")
        if isinstance(raw_allowed, list):
            allowed_tools = [str(item or "") for item in raw_allowed]
    # 额度数字必须与授权层一致：会话覆盖 > 模型家族 > 策略 base，
    # 不再直接引用 toolPolicy 的 base 值。
    from core.orchestration.tool_budget_text import resolve_agent_scoped_max_calls_per_turn

    max_calls, _budget_family = resolve_agent_scoped_max_calls_per_turn(
        agent,
        tool_policy if isinstance(tool_policy, dict) else None,
        agent_id=resolved_agent_id,
    )
    budget_lines = _runtime_tool_budget_lines(max_calls, allowed_tools)
    lines = [
        "## Agent Runtime Context",
        f"AgentId: {agent.get('agentId') or ''}",
        f"AgentCode: {agent.get('agentCode') or ''}",
        f"AgentName: {agent.get('displayName') or ''}",
        f"AgentWorkspace: {agent.get('workspacePath') or ''}",
        f"MemoryRoot: {memory_policy.get('privateMemoryRoot') or '(unconfigured)'}",
        f"ProjectMemoryUpdatesPath: {memory_policy.get('projectMemoryUpdatesPath') or '(unconfigured)'}",
        "- MemoryRoot 是 Agent 级文件记忆根（跨会话共享），由 consolidate_agent_memory_tool 按需创建；"
        "它不保存运行中的实例记忆，两者不要混用。",
        *budget_lines,
        *_team_knowledge_access_lines(resolved_agent_id, memory_policy),
        "- Knowledge bodies are tool-readable only; do not treat team knowledge as prompt-injected memory.",
    ]
    if (
        sys.platform == "linux"
        and agent.get("roleKey") != "personal_assistant"
        and "desktop_control_tool" in allowed_tools
        and "desktop_control_tool" not in (tool_policy.get("blockedTools") or ())
    ):
        lines.append(
            "- 通过 desktop_control_tool 操作 Chrome 网页时，使用 action=browser。"
            "用户已给控件名称时，首次调用直接传完整 steps，省略 screenshot，不先观察。"
            "同表单多项填写一次完成。用户要求搜索后滚动时，一次传 set_value、click、scroll。"
            "只列用户要求的动作，仍需审批。工具会自动核验并返回页面控件，证据足够就直接回答。"
            "被拒绝或输入中断时立即报告并结束，不换方式重试。"
        )
    persona_lines = s._format_persona_profile_context(agent.get("personaProfile"))
    if persona_lines:
        lines.extend(persona_lines)
    task_lines = s._format_task_profile_context(agent.get("taskProfile"))
    if task_lines:
        lines.extend(task_lines)
    return lines


def build_agent_runtime_dynamic_lines(
    agent_id: str,
    *,
    limit: int = 6,
    agent_snapshot: dict[str, Any] | None = None,
    group_events_snapshot: list[dict[str, Any]] | None = None,
    inbox_messages_snapshot: list[dict[str, Any]] | None = None,
    episodic_events_snapshot: list[dict[str, Any]] | None = None,
    memory_policy_snapshot: dict[str, Any] | None = None,
) -> list[str]:
    """Render the per-turn (volatile) half: episodes / group events / inbox / roster.

    只做已获取快照的纯格式化（快照缺省时按原语义现取），每回合新鲜渲染；
    首行必然命中动态标记之一，与 static 半段的边界和旧
    ``_split_agent_runtime_context_block`` 切分点一致。
    """
    s = _service()
    agent = dict(agent_snapshot) if isinstance(agent_snapshot, dict) else s.get_agent(agent_id)
    if not agent:
        return []
    events = (
        list(group_events_snapshot)
        if group_events_snapshot is not None
        else s.list_group_context_events_for_agent(agent_id, limit=limit, prompt_eligible_only=True)
    )
    inbox_messages = (
        list(inbox_messages_snapshot)
        if inbox_messages_snapshot is not None
        else s.list_agent_inbox_messages_for_agent(
            agent_id,
            limit=limit,
            status="pending",
            prompt_eligible_only=True,
        )
    )
    memory_policy = (
        dict(memory_policy_snapshot)
        if isinstance(memory_policy_snapshot, dict)
        else s.resolve_memory_policy_for_agent(agent_id)
    )
    from . import episodic_memory as episodic_memory_mod
    from .personal_memory_selection import select_prompt_personal_episodes

    from core.web.services.agent_perception.access import allows_personal_prefetch

    if bool(memory_policy.get("enabled", True)) and allows_personal_prefetch(agent):
        episodes = select_prompt_personal_episodes(
            list(episodic_events_snapshot)
            if episodic_events_snapshot is not None
            else episodic_memory_mod.list_episodic_events(
                agent_id, include_superseded=False
            )
        )
    else:
        # 记忆开关关闭：与个人记忆零接触——既不读 episodic JSONL，也不注入该段。
        episodes = []
    lines: list[Any] = []
    if bool(memory_policy.get("enabled", True)):
        lines.extend(_format_personal_episodes_context(episodes))
    if events:
        lines.append("GroupContextEvents:")
        for event in events[-limit:]:
            topic = s.trim_lines(str(event.get("topic") or ""), max_lines=1)
            summary = s.trim_lines(str(event.get("summary") or ""), max_lines=2)
            own = s.trim_lines(str(event.get("ownMessage") or ""), max_lines=2)
            peers = "; ".join(
                s.trim_lines(str(item or ""), max_lines=1)
                for item in list(event.get("peerHighlights") or [])[:3]
                if str(item or "").strip()
            )
            lines.append(f"- room={event.get('sourceRoomId') or ''} round={event.get('sourceRoundId') or ''}")
            if topic:
                lines.append(f"  topic: {topic}")
            if summary:
                lines.append(f"  summary: {summary}")
            if own:
                lines.append(f"  ownMessage: {own}")
            if peers:
                lines.append(f"  peerHighlights: {peers}")
    else:
        lines.append("GroupContextEvents: none")
    if inbox_messages:
        lines.append("AgentInboxMessages:")
        for message in inbox_messages[-limit:]:
            source_label = s._agent_message_source_label(message)
            content = s.trim_lines(str(message.get("content") or message.get("summary") or ""), max_lines=3)
            summary = s.trim_lines(str(message.get("summary") or ""), max_lines=2)
            lines.append(
                f"- messageId={message.get('messageId') or ''} from={source_label} status={message.get('status') or 'pending'}"
            )
            if content:
                lines.append(f"  content: {content}")
            if summary and summary != content:
                lines.append(f"  summary: {summary}")
            if message.get("sourceRoomId") or message.get("sourceRoundId"):
                lines.append(
                    f"  source: room={message.get('sourceRoomId') or ''} round={message.get('sourceRoundId') or ''}"
                )
    else:
        lines.append("AgentInboxMessages: none")
    from core.web.services import team_service

    lines.extend(team_service.build_team_roster_context_lines(str(agent.get("agentId") or agent_id or "").strip()))
    if (agent.get("metadata") or {}).get("financialAssistantProfile"):
        from ..financial_preferences.investment import build_investment_context_lines

        lines.extend(build_investment_context_lines(agent))
    return [line for line in lines if line is not None]


def build_agent_runtime_context_block(
    agent_id: str,
    *,
    limit: int = 6,
    agent_snapshot: dict[str, Any] | None = None,
    group_events_snapshot: list[dict[str, Any]] | None = None,
    inbox_messages_snapshot: list[dict[str, Any]] | None = None,
    episodic_events_snapshot: list[dict[str, Any]] | None = None,
    memory_policy_snapshot: dict[str, Any] | None = None,
) -> str:
    """Compatibility facade: static + dynamic halves joined byte-identically.

    生产路径（ContextEngine）直接分别调用两个渲染器，静态半段进会话冻结
    闭包；本函数保留旧整块语义，供既有调用方与等价性测试使用。
    """
    agent = dict(agent_snapshot) if isinstance(agent_snapshot, dict) else _service().get_agent(agent_id)
    if not agent:
        return ""
    static_lines = build_agent_runtime_static_lines(
        agent_id,
        agent_snapshot=agent,
        memory_policy_snapshot=memory_policy_snapshot,
    )
    dynamic_lines = build_agent_runtime_dynamic_lines(
        agent_id,
        limit=limit,
        agent_snapshot=agent,
        group_events_snapshot=group_events_snapshot,
        inbox_messages_snapshot=inbox_messages_snapshot,
        episodic_events_snapshot=episodic_events_snapshot,
        memory_policy_snapshot=memory_policy_snapshot,
    )
    return "\n".join(
        line for line in [*static_lines, *dynamic_lines] if line is not None
    ).strip()


def _agent_to_api(
    agent: dict[str, Any],
    *,
    hydration: Any | None = None,
    include_activity: bool = True,
    include_tool_governance: bool = False,
    include_inbox_pending_count: bool = False,
) -> dict[str, Any]:
    s = _service()
    workspace = str(agent.get("workspacePath") or "").strip()
    metadata = copy.deepcopy(agent.get("metadata") or {})
    avatar_path = s.resolve_agent_avatar_path_for_projection({**agent, "metadata": metadata})
    profileless_session_agent = s._is_profileless_session_agent({**agent, "metadata": metadata})
    if profileless_session_agent:
        metadata.pop("personaProfile", None)
        metadata.pop("taskProfile", None)
    persona_profile = {} if profileless_session_agent else s._persona_profile_for_agent({**agent, "metadata": metadata})
    task_profile = {} if profileless_session_agent else s._task_profile_for_agent({**agent, "metadata": metadata})
    agent_id = str(agent.get("agentId") or "").strip()
    tool_policy = s._tool_policy_for_agent(agent, hydration=hydration)
    agent_source_ref = s._source_authority_ref("agent", agent_id)
    agent_projection_edit = s._projection_edit_contract("agent", agent_id)
    conversation_index_classification = s.agent_conversation_index_classification({**agent, "metadata": metadata})
    conversation_index_visibility = s.agent_conversation_index_visibility({**agent, "metadata": metadata})
    prompt_binding = s._agent_prompt_template_binding({**agent, "metadata": metadata})
    return {
        "agentId": agent_id,
        "agentCode": s._normalize_agent_code(agent.get("agentCode"))
        or s._fallback_agent_code(agent.get("agentId")),
        "displayName": str(agent.get("displayName") or "").strip(),
        "kind": str(agent.get("kind") or s.DEFAULT_AGENT_KIND).strip() or s.DEFAULT_AGENT_KIND,
        "primaryMode": s._normalize_primary_mode(agent.get("primaryMode") or s._infer_agent_primary_mode(agent)),
        "roleKey": s._normalize_role_key(agent.get("roleKey") or s._infer_agent_role_key(agent)),
        "llmBindings": s.normalize_agent_llm_bindings(agent.get("llmBindings")),
        "contextCompressionPolicy": s.normalize_agent_context_compression_policy(
            agent.get("contextCompressionPolicy") if isinstance(agent.get("contextCompressionPolicy"), dict) else None
        ),
        "contextCompressionEffectivePolicy": s.effective_agent_context_compression_policy(
            agent,
            hydration.context_compression_base_policy if hydration is not None else None,
            context_window_limit=s._agent_context_window_limit(agent, hydration=hydration),
        ),
        "promptTemplateId": prompt_binding["promptTemplateId"],
        "defaultPromptTemplateId": prompt_binding["defaultPromptTemplateId"],
        "promptTemplateCustomized": prompt_binding["promptTemplateCustomized"],
        "directSessionId": str(agent.get("directSessionId") or "").strip(),
        "conversationIndexVisibility": conversation_index_visibility,
        "conversationIndexKind": str(conversation_index_classification.get("kind") or "").strip(),
        "conversationIndexErrors": list(conversation_index_classification.get("errors") or []),
        "workspacePath": workspace,
        "workspaceTerritory": s._agent_workspace_territory(agent),
        "toolPolicyId": str(agent.get("toolPolicyId") or s.DEFAULT_TOOL_POLICY_ID).strip() or s.DEFAULT_TOOL_POLICY_ID,
        "memoryPolicyId": str(agent.get("memoryPolicyId") or "").strip(),
        "avatarImagePath": avatar_path,
        "avatarImageUrl": s.agent_avatar_image_url(avatar_path),
        "personaProfile": persona_profile,
        "taskProfile": task_profile,
        "createdBy": str(agent.get("createdBy") or "").strip(),
        "status": str(agent.get("status") or "active").strip() or "active",
        "metadata": metadata,
        "createdAt": str(agent.get("createdAt") or "").strip(),
        "updatedAt": str(agent.get("updatedAt") or "").strip(),
        "configSchemaVersion": int(agent.get("configSchemaVersion") or 0),
        "configRevision": int(agent.get("configRevision") or 0),
        "configHash": str(agent.get("configHash") or "").strip(),
        "permissionPreset": str(agent.get("permissionPreset") or "").strip(),
        "runtimePermissions": (
            permission_runtime_contract(agent.get("permissionPreset"))
            if str(agent.get("permissionPreset") or "").strip()
            else None
        ),
        "memoryPolicy": s._memory_policy_for_agent(agent, hydration=hydration),
        "toolPolicy": tool_policy,
        "toolPolicySource": s._tool_policy_source_for_agent(agent, tool_policy),
        "toolGovernanceRequests": (
            s._tool_governance_requests_for_agent(agent_id, hydration=hydration, limit=6)
            if include_activity or include_tool_governance
            else []
        ),
        "groupContextEvents": s._group_context_events_for_agent(agent, hydration=hydration, limit=8) if include_activity else [],
        "agentInboxMessages": (
            s._agent_inbox_messages_for_agent(agent, hydration=hydration, limit=8, status="pending") if include_activity else []
        ),
        "agentInboxPendingCount": (
            s._agent_inbox_pending_count_for_agent(agent, hydration=hydration, status="pending")
            if include_activity or include_inbox_pending_count
            else 0
        ),
        "sourceRef": agent_source_ref,
        "projectionEdit": agent_projection_edit,
        "activityHydration": (
            "full"
            if include_activity
            else ("config" if include_tool_governance or include_inbox_pending_count else "deferred")
        ),
    }


def _build_agent_api_hydration_context(
    state: dict[str, Any],
    agents: list[dict[str, Any]],
    *,
    timings: dict[str, float] | None = None,
) -> Any:
    s = _service()
    timings_ref = timings if timings is not None else {}
    started = time.perf_counter()
    fast_signature = ("full", s._agent_api_hydration_fast_signature(agents))
    cached = s._get_agent_api_hydration_fast_cache(fast_signature, now=started)
    if cached is not None:
        timings_ref["cache_lookup"] = round((time.perf_counter() - started) * 1000, 1)
        timings_ref["cache_hit"] = 1.0
        timings_ref["cache_fast_hit"] = 1.0
        return cached
    signature: tuple[Any, ...] | None = None
    if s._agent_api_hydration_cache_matches_mode("full"):
        signature = ("full", s._agent_api_hydration_signature(agents))
        cached = s._get_agent_api_hydration_cache(signature)
        timings_ref["cache_lookup"] = round((time.perf_counter() - started) * 1000, 1)
        if cached is not None:
            timings_ref["cache_hit"] = 1.0
            timings_ref["cache_fast_hit"] = 0.0
            s._refresh_agent_api_hydration_fast_cache(fast_signature)
            return cached
    else:
        timings_ref["cache_lookup"] = round((time.perf_counter() - started) * 1000, 1)
    timings_ref["cache_hit"] = 0.0
    timings_ref["cache_fast_hit"] = 0.0
    started = time.perf_counter()
    tool_policies = s._tool_policies(state)
    timings_ref["tool_policies"] = round((time.perf_counter() - started) * 1000, 1)
    started = time.perf_counter()
    memory_policies = s._memory_policies(state)
    timings_ref["memory_policies"] = round((time.perf_counter() - started) * 1000, 1)
    started = time.perf_counter()
    context_compression_base_policy = s._context_compression_base_policy_for_agents()
    timings_ref["context_compression_policy"] = round((time.perf_counter() - started) * 1000, 1)
    started = time.perf_counter()
    model_context_window_limits = s._model_context_window_limits_for_agents(agents)
    timings_ref["model_context_windows"] = round((time.perf_counter() - started) * 1000, 1)
    started = time.perf_counter()
    tool_governance_requests_by_agent = s._load_recent_tool_governance_requests_for_agents(agents, limit=6)
    timings_ref["tool_governance_requests"] = round((time.perf_counter() - started) * 1000, 1)
    started = time.perf_counter()
    group_context_events_by_agent: dict[str, list[dict[str, Any]]] = {}
    for agent in agents:
        agent_id = str(agent.get("agentId") or "").strip()
        if not agent_id:
            continue
        group_context_events_by_agent[agent_id] = s._read_recent_jsonl(
            s._resolve_project_path(str(agent.get("workspacePath") or "")) / "events" / "group_context_events.jsonl",
            limit=8,
        )
    timings_ref["group_context_events"] = round((time.perf_counter() - started) * 1000, 1)
    started = time.perf_counter()
    agent_inbox_messages_by_agent: dict[str, list[dict[str, Any]]] = {}
    agent_inbox_pending_count_by_agent: dict[str, int] = {}
    for agent in agents:
        agent_id = str(agent.get("agentId") or "").strip()
        if not agent_id:
            continue
        path = s._agent_workspace_event_path(agent, "agent_inbox_messages.jsonl")
        recent, pending_count = s._read_recent_jsonl_with_count(
            path,
            limit=8,
            status="pending",
        )
        agent_inbox_messages_by_agent[agent_id] = recent
        agent_inbox_pending_count_by_agent[agent_id] = pending_count
    timings_ref["agent_inbox_messages"] = round((time.perf_counter() - started) * 1000, 1)
    context = s.AgentApiHydrationContext(
        state=state,
        tool_policies=tool_policies,
        memory_policies=memory_policies,
        context_compression_base_policy=context_compression_base_policy,
        model_context_window_limits_by_model_id=model_context_window_limits,
        tool_governance_requests_by_agent=tool_governance_requests_by_agent,
        group_context_events_by_agent=group_context_events_by_agent,
        agent_inbox_messages_by_agent=agent_inbox_messages_by_agent,
        agent_inbox_pending_count_by_agent=agent_inbox_pending_count_by_agent,
    )
    s._remember_agent_api_hydration_cache(signature, fast_signature, context)
    return context


def list_agents(
    *,
    include_archived: bool = False,
    detail: str = "full",
    project_root: Path | None = None,
) -> list[dict[str, Any]]:
    """List Agent API projections.

    ``project_root`` 为显式解析根；缺省回落模块级 ``PROJECT_ROOT``。并发
    调用方（如 research agent runner）必须显式传参，不得改写模块级根。
    """

    s = _service()
    with s.scoped_project_root(project_root):
        return _list_agents(include_archived=include_archived, detail=detail)


def _list_agents(*, include_archived: bool, detail: str) -> list[dict[str, Any]]:
    s = _service()
    started = time.perf_counter()
    timings: dict[str, float] = {}
    normalized_detail = str(detail or "full").strip().lower()
    if normalized_detail not in {"full", "summary", "config"}:
        normalized_detail = "full"
    repair_cache_hit = False
    lock_wait_started = time.perf_counter()
    with s._STATE_LOCK:
        timings["lock_wait"] = round((time.perf_counter() - lock_wait_started) * 1000, 1)
        stage_started = time.perf_counter()
        state, repair_cache_hit = s._load_repaired_state_for_read()
        timings["repair"] = round((time.perf_counter() - stage_started) * 1000, 1)
    stage_started = time.perf_counter()
    raw_agents = [
        item
        for item in state.get("agents") or []
        if isinstance(item, dict) and (include_archived or str(item.get("status") or "active") != "archived")
    ]
    timings["filter"] = round((time.perf_counter() - stage_started) * 1000, 1)
    hydration_timings: dict[str, float] = {}
    if normalized_detail == "summary":
        timings["hydrate"] = 0.0
        stage_started = time.perf_counter()
        avatar_url_cache: dict[str, str] = {}
        available_avatars = s._available_agent_avatar_filenames()
        agents = []
        summary_cache_hits = 0
        for item in raw_agents:
            projected, cache_hit = _agent_to_api_summary_cached(
                item,
                avatar_url_cache=avatar_url_cache,
                available_avatar_filenames=available_avatars,
            )
            summary_cache_hits += 1 if cache_hit else 0
            agents.append(projected)
        timings["to_api"] = round((time.perf_counter() - stage_started) * 1000, 1)
        timings["summary_cache"] = (
            round(summary_cache_hits / len(raw_agents), 3) if raw_agents else 1.0
        )
    elif normalized_detail == "config":
        stage_started = time.perf_counter()
        hydration = s._build_agent_api_config_hydration_context(state, raw_agents, timings=hydration_timings)
        timings["hydrate"] = round((time.perf_counter() - stage_started) * 1000, 1)
        hydration_timings["activity_hydration"] = 0.0
        stage_started = time.perf_counter()
        agents = [
            s._agent_to_api(
                item,
                hydration=hydration,
                include_activity=False,
                include_tool_governance=True,
                include_inbox_pending_count=True,
            )
            for item in raw_agents
        ]
        timings["to_api"] = round((time.perf_counter() - stage_started) * 1000, 1)
    else:
        stage_started = time.perf_counter()
        hydration = s._build_agent_api_hydration_context(state, raw_agents, timings=hydration_timings)
        timings["hydrate"] = round((time.perf_counter() - stage_started) * 1000, 1)
        stage_started = time.perf_counter()
        agents = [s._agent_to_api(item, hydration=hydration) for item in raw_agents]
        timings["to_api"] = round((time.perf_counter() - stage_started) * 1000, 1)
    stage_started = time.perf_counter()
    agents.sort(key=lambda item: str(item.get("updatedAt") or item.get("createdAt") or ""), reverse=True)
    timings["sort"] = round((time.perf_counter() - stage_started) * 1000, 1)
    timings["total"] = round((time.perf_counter() - started) * 1000, 1)
    s._record_agent_list_loaded(
        include_archived=include_archived,
        detail=normalized_detail,
        raw_agent_count=len(raw_agents),
        returned_agent_count=len(agents),
        timings=timings,
        hydration_timings=hydration_timings,
        repair_cache_hit=repair_cache_hit,
    )
    return agents


def count_active_agents(
    *,
    include_archived: bool = False,
    project_root: Path | None = None,
) -> int:
    """Count non-archived Agent records straight from the repaired registry.

    轮询类调用方（project-agent-bus 未读徽标）只需要数量：锁内取
    ``_load_repaired_state_for_read`` 的已修复共享引用后计数，不做
    ``_agent_to_api_summary`` 投影、不深拷贝整份 state。repair 缓存命中时
    这是一次 stat + O(n) 计数；过滤语义与 ``_list_agents`` 逐字一致
    （``status == "archived"``，``include_archived=True`` 时不过滤）。
    """

    s = _service()
    with s.scoped_project_root(project_root):
        with s._STATE_LOCK:
            state, _repair_cache_hit = s._load_repaired_state_for_read()
        agents = state.get("agents") or []
        return sum(
            1
            for item in agents
            if isinstance(item, dict)
            and (include_archived or str(item.get("status") or "active") != "archived")
        )


def find_agent_ids_by_metadata(
    metadata_key: str,
    metadata_value: Any,
    *,
    status: str = "active",
    project_root: Path | None = None,
) -> list[str]:
    """Find IDs without hydrating policies, copying registry records or building DTOs.

    Reuse the repaired-state authority used by count_active_agents. Return only
    detached scalar IDs, in the same recency order as list_agents.
    """
    s = _service()
    with s.scoped_project_root(project_root):
        with s._STATE_LOCK:
            state, _cache_hit = s._load_repaired_state_for_read()
            matches = []
            for agent in state.get("agents") or []:
                if not isinstance(agent, dict):
                    continue
                metadata = agent.get("metadata")
                if not isinstance(metadata, dict) or metadata.get(metadata_key) != metadata_value:
                    continue
                if (str(agent.get("status") or "active").strip() or "active") != status:
                    continue
                agent_id = str(agent.get("agentId") or "").strip()
                if agent_id:
                    recency = str(agent.get("updatedAt") or "").strip() or str(agent.get("createdAt") or "").strip()
                    matches.append((recency, agent_id))
            matches.sort(key=lambda row: row[0], reverse=True)
            return [agent_id for _recency, agent_id in matches]


def prewarm_registry_caches() -> dict[str, Any]:
    """Warm the repaired-state read cache and the summary projection cache.

    冷启动窗口内首个注册表读者会全程持 ``_STATE_LOCK`` 跑 repair
    （实测 p90≈2.6s），随后的 summary 投影重建也要秒级（to_api p50≈1.0s）。
    启动后台先暖 repair 层，再跑一次 ``list_agents(detail="summary")`` 把
    GET /api/agents?detail=summary 导航热点路径也变成缓存命中——此时 repair
    已命中，投影阶段不再持 ``_STATE_LOCK``，只是把一份必然发生的 CPU 成本
    挪到路由挂载等待期。返回计时供启动诊断记录。
    """

    s = _service()
    started = time.perf_counter()
    with s._STATE_LOCK:
        _state, repair_cache_hit = s._load_repaired_state_for_read()
    repair_ms = round((time.perf_counter() - started) * 1000, 1)
    summary_started = time.perf_counter()
    list_agents(detail="summary")
    summary_ms = round((time.perf_counter() - summary_started) * 1000, 1)
    return {
        "repairCacheHit": repair_cache_hit,
        "repairMs": repair_ms,
        "summaryPrewarmMs": summary_ms,
    }


def _agent_to_api_summary(
    agent: dict[str, Any],
    *,
    avatar_url_cache: dict[str, str] | None = None,
    available_avatar_filenames: list[str] | None = None,
) -> dict[str, Any]:
    s = _service()
    workspace = str(agent.get("workspacePath") or "").strip()
    # 源 agent 来自 repair 层共享快照，输出不得别名共享 metadata；JSON 快拷与
    # deepcopy 字节等价（_copy_json_safe 对非 JSON 类型回落 deepcopy），热点
    # 轮询路径免去 memo 簿记开销。
    metadata = _copy_json_safe(agent.get("metadata") or {})
    avatar_path = s.resolve_agent_avatar_path_for_projection(
        {**agent, "metadata": metadata},
        available_avatar_filenames=available_avatar_filenames,
    )
    profileless_session_agent = s._is_profileless_session_agent({**agent, "metadata": metadata})
    if profileless_session_agent:
        metadata.pop("personaProfile", None)
        metadata.pop("taskProfile", None)
    agent_id = str(agent.get("agentId") or "").strip()
    agent_source_ref = s._source_authority_ref("agent", agent_id)
    agent_projection_edit = s._projection_edit_contract("agent", agent_id)
    conversation_index_classification = s.agent_conversation_index_classification({**agent, "metadata": metadata})
    conversation_index_visibility = s.agent_conversation_index_visibility({**agent, "metadata": metadata})
    prompt_binding = s._agent_prompt_template_binding({**agent, "metadata": metadata})
    avatar_image_url = avatar_url_cache.get(avatar_path) if avatar_url_cache is not None and avatar_path else None
    if avatar_image_url is None:
        avatar_image_url = s.agent_avatar_image_url(avatar_path)
        if avatar_url_cache is not None and avatar_path:
            avatar_url_cache[avatar_path] = avatar_image_url
    return {
        "agentId": agent_id,
        "agentCode": s._normalize_agent_code(agent.get("agentCode"))
        or s._fallback_agent_code(agent.get("agentId")),
        "displayName": str(agent.get("displayName") or "").strip(),
        "kind": str(agent.get("kind") or s.DEFAULT_AGENT_KIND).strip() or s.DEFAULT_AGENT_KIND,
        "primaryMode": s._normalize_primary_mode(agent.get("primaryMode") or s._infer_agent_primary_mode(agent)),
        "roleKey": s._normalize_role_key(agent.get("roleKey") or s._infer_agent_role_key(agent)),
        "llmBindings": s.normalize_agent_llm_bindings(agent.get("llmBindings")),
        "contextCompressionPolicy": s.normalize_agent_context_compression_policy(
            agent.get("contextCompressionPolicy") if isinstance(agent.get("contextCompressionPolicy"), dict) else None
        ),
        "contextCompressionEffectivePolicy": s.effective_agent_context_compression_policy(
            agent,
            context_window_limit=s._agent_context_window_limit(agent),
        ),
        "promptTemplateId": prompt_binding["promptTemplateId"],
        "defaultPromptTemplateId": prompt_binding["defaultPromptTemplateId"],
        "promptTemplateCustomized": prompt_binding["promptTemplateCustomized"],
        "directSessionId": str(agent.get("directSessionId") or "").strip(),
        "conversationIndexVisibility": conversation_index_visibility,
        "conversationIndexKind": str(conversation_index_classification.get("kind") or "").strip(),
        "conversationIndexErrors": list(conversation_index_classification.get("errors") or []),
        "workspacePath": workspace,
        "workspaceTerritory": s._agent_workspace_territory(agent),
        "toolPolicyId": str(agent.get("toolPolicyId") or s.DEFAULT_TOOL_POLICY_ID).strip() or s.DEFAULT_TOOL_POLICY_ID,
        "memoryPolicyId": str(agent.get("memoryPolicyId") or "").strip(),
        "avatarImagePath": avatar_path,
        "avatarImageUrl": avatar_image_url,
        "personaProfile": {} if profileless_session_agent else s._persona_profile_for_agent({**agent, "metadata": metadata}),
        "taskProfile": {} if profileless_session_agent else s._task_profile_for_agent({**agent, "metadata": metadata}),
        "createdBy": str(agent.get("createdBy") or "").strip(),
        "status": str(agent.get("status") or "active").strip() or "active",
        "metadata": metadata,
        "createdAt": str(agent.get("createdAt") or "").strip(),
        "updatedAt": str(agent.get("updatedAt") or "").strip(),
        "configSchemaVersion": int(agent.get("configSchemaVersion") or 0),
        "configRevision": int(agent.get("configRevision") or 0),
        "configHash": str(agent.get("configHash") or "").strip(),
        "permissionPreset": str(agent.get("permissionPreset") or "").strip(),
        "runtimePermissions": (
            permission_runtime_contract(agent.get("permissionPreset"))
            if str(agent.get("permissionPreset") or "").strip()
            else None
        ),
        "sourceRef": agent_source_ref,
        "projectionEdit": agent_projection_edit,
    }


def _build_agent_api_config_hydration_context(
    state: dict[str, Any],
    agents: list[dict[str, Any]],
    *,
    timings: dict[str, float] | None = None,
) -> Any:
    s = _service()
    timings_ref = timings if timings is not None else {}
    started = time.perf_counter()
    fast_signature = ("config", s._agent_api_hydration_fast_signature(agents))
    cached = s._get_agent_api_hydration_fast_cache(fast_signature, now=started)
    if cached is not None:
        timings_ref["cache_lookup"] = round((time.perf_counter() - started) * 1000, 1)
        timings_ref["cache_hit"] = 1.0
        timings_ref["cache_fast_hit"] = 1.0
        return cached
    signature: tuple[Any, ...] | None = None
    if s._agent_api_hydration_cache_matches_mode("config"):
        signature = ("config", s._agent_api_config_hydration_signature(agents))
        cached = s._get_agent_api_hydration_cache(signature)
        timings_ref["cache_lookup"] = round((time.perf_counter() - started) * 1000, 1)
        if cached is not None:
            timings_ref["cache_hit"] = 1.0
            timings_ref["cache_fast_hit"] = 0.0
            s._refresh_agent_api_hydration_fast_cache(fast_signature)
            return cached
    else:
        timings_ref["cache_lookup"] = round((time.perf_counter() - started) * 1000, 1)
    timings_ref["cache_hit"] = 0.0
    timings_ref["cache_fast_hit"] = 0.0
    started = time.perf_counter()
    tool_policies = s._tool_policies(state)
    timings_ref["tool_policies"] = round((time.perf_counter() - started) * 1000, 1)
    started = time.perf_counter()
    memory_policies = s._memory_policies(state)
    timings_ref["memory_policies"] = round((time.perf_counter() - started) * 1000, 1)
    started = time.perf_counter()
    context_compression_base_policy = s._context_compression_base_policy_for_agents()
    timings_ref["context_compression_policy"] = round((time.perf_counter() - started) * 1000, 1)
    started = time.perf_counter()
    model_context_window_limits = s._model_context_window_limits_for_agents(agents)
    timings_ref["model_context_windows"] = round((time.perf_counter() - started) * 1000, 1)
    started = time.perf_counter()
    tool_governance_requests_by_agent = s._load_recent_tool_governance_requests_for_agents(agents, limit=6)
    timings_ref["tool_governance_requests"] = round((time.perf_counter() - started) * 1000, 1)
    started = time.perf_counter()
    agent_inbox_pending_count_by_agent = s._count_pending_agent_inbox_messages_for_agents(agents)
    timings_ref["agent_inbox_pending_counts"] = round((time.perf_counter() - started) * 1000, 1)
    timings_ref["group_context_events"] = 0.0
    timings_ref["agent_inbox_messages"] = 0.0
    context = s.AgentApiHydrationContext(
        state=state,
        tool_policies=tool_policies,
        memory_policies=memory_policies,
        context_compression_base_policy=context_compression_base_policy,
        model_context_window_limits_by_model_id=model_context_window_limits,
        tool_governance_requests_by_agent=tool_governance_requests_by_agent,
        group_context_events_by_agent={},
        agent_inbox_messages_by_agent={},
        agent_inbox_pending_count_by_agent=agent_inbox_pending_count_by_agent,
    )
    s._remember_agent_api_hydration_cache(signature, fast_signature, context)
    return context


def agent_conversation_index_classification(
    agent: dict[str, Any] | None,
    *,
    hidden_team_member_agent_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Return the strict conversation index classification for an Agent direct session."""
    s = _service()

    if not isinstance(agent, dict):
        return {"kind": s.CONVERSATION_INDEX_KIND_HIDDEN, "errors": []}
    if str(agent.get("kind") or s.DEFAULT_AGENT_KIND).strip() != s.DEFAULT_AGENT_KIND:
        return {"kind": s.CONVERSATION_INDEX_KIND_HIDDEN, "errors": []}
    if str(agent.get("status") or "active").strip().lower() == "archived":
        return {"kind": s.CONVERSATION_INDEX_KIND_HIDDEN, "errors": []}
    agent_id = str(agent.get("agentId") or "").strip()
    direct_session_id = str(agent.get("directSessionId") or "").strip()
    if not agent_id or not direct_session_id:
        return {"kind": s.CONVERSATION_INDEX_KIND_HIDDEN, "errors": []}

    metadata = agent.get("metadata") if isinstance(agent.get("metadata"), dict) else {}
    raw_kind = str(agent.get("conversationIndexKind") or metadata.get("conversationIndexKind") or "").strip()
    explicit_kind = s.normalize_conversation_index_kind(raw_kind)
    errors: list[str] = []
    if raw_kind and not explicit_kind:
        errors.append("invalid_conversation_index_kind")
    if not explicit_kind:
        errors.append("missing_conversation_index_kind")

    role_key = s._normalize_role_key(agent.get("roleKey") or s._infer_agent_role_key(agent))
    creation_spec = metadata.get("creationSpec") if isinstance(metadata.get("creationSpec"), dict) else {}
    created_by = str(agent.get("createdBy") or creation_spec.get("source") or "").strip()
    has_team_marker = bool(
        str(metadata.get("teamId") or "").strip()
        or str(metadata.get("challengeCupTeamId") or "").strip()
        or str(metadata.get("knowledgeExpansionTeamId") or "").strip()
        or (hidden_team_member_agent_ids and agent_id in hidden_team_member_agent_ids)
    )
    looks_team_owned = (
        has_team_marker
        or role_key.startswith(("challenge_cup_", "knowledge_expansion_"))
        or created_by in s.TEAM_PRIVATE_DIRECT_SESSION_CREATED_BY
    )
    if not explicit_kind and looks_team_owned:
        errors.append("team_agent_missing_conversation_index_kind")
    if not explicit_kind and created_by == "session_repair":
        errors.append("session_repair_missing_conversation_index_kind")
    if not explicit_kind and created_by in s.INTERNAL_RECOVERY_DIRECT_SESSION_CREATED_BY:
        errors.append("internal_recovery_missing_conversation_index_kind")

    kind = explicit_kind or s.CONVERSATION_INDEX_KIND_INVALID
    if kind == s.CONVERSATION_INDEX_KIND_HIDDEN:
        return {"kind": kind, "errors": errors}
    if kind == s.CONVERSATION_INDEX_KIND_USER_CHAT:
        errors.append("agent_direct_session_cannot_be_user_chat")
    if kind == s.CONVERSATION_INDEX_KIND_TEAM_AGENT and not has_team_marker:
        errors.append("team_agent_missing_team_id")
    if kind == s.CONVERSATION_INDEX_KIND_SYSTEM_ENTRY:
        errors.append("agent_direct_session_cannot_be_system_entry")
    if errors:
        kind = s.CONVERSATION_INDEX_KIND_INVALID
    return {"kind": kind, "errors": sorted(set(errors))}


@contextmanager
def active_agent_runtime(
    agent_id: str = "",
    *,
    session_id: str = "",
    turn_id: str = "",
    room_id: str = "",
    round_id: str = "",
    supervised_role: str = "",
    runtime_tool_grants: Iterable[Any] | None = None,
    runtime_tool_source: str = "",
    turn_message_source: str = "",
    runtime_metadata: dict[str, Any] | None = None,
):
    s = _service()
    agent = s.get_agent(agent_id) if agent_id else None
    agent_snapshot = copy.deepcopy(agent) if isinstance(agent, dict) else {}
    normalized_supervised_role = str(supervised_role or "").strip()
    if runtime_tool_grants is not None:
        grants = s._tool_name_list(runtime_tool_grants)
    elif normalized_supervised_role:
        grants = s.supervised_role_runtime_tools(normalized_supervised_role)
    else:
        grants = []
    metadata = (
        agent_snapshot.get("metadata")
        if isinstance(agent_snapshot.get("metadata"), dict)
        else {}
    )
    delegation_policy = (
        s.normalize_delegation_policy(metadata.get("delegationPolicy"))
        if agent_snapshot
        else s.resolve_delegation_policy_for_agent(agent_id)
    )
    tool_policy = (
        s.normalize_tool_policy(
            agent_snapshot.get("toolPolicy"),
            str(agent_snapshot.get("toolPolicyId") or s.DEFAULT_TOOL_POLICY_ID),
        )
        if isinstance(agent_snapshot.get("toolPolicy"), dict)
        else s.resolve_tool_policy_for_agent(
            agent_id,
            session_id=session_id,
            turn_id=turn_id,
        )
    )
    tool_policy = s._with_temporary_tool_grants(
        tool_policy,
        agent_id=agent_id,
        session_id=session_id,
        turn_id=turn_id,
    )
    from core.infrastructure.native_runtime import is_launcher_assistant_process

    # A dedicated runtime supplies its own explicit grants (including an
    # intentionally empty set). A project session uses the ordinary tool set.
    # The bound policy owns the session even when a legacy inline copy
    # still carries the default template's id.
    policy_id = str(agent_snapshot.get("toolPolicyId") or tool_policy.get("policyId") or tool_policy.get("id") or "")
    if (
        policy_id.startswith("tool-")
        and session_id
        and runtime_tool_grants is None
        and not normalized_supervised_role
        and not is_launcher_assistant_process()
    ):
        from core.authorization.collaboration_mode import with_collaboration_controls

        tool_policy = with_collaboration_controls(tool_policy)
        grants = [*s.TASK_DISPATCH_DEFAULT_TOOL_NAMES, *s.SESSION_IMPROVEMENT_TOOLS, *s.SESSION_KNOWLEDGE_TOOLS]
    tool_policy = s._with_runtime_tool_grants(
        tool_policy,
        grants,
        source=str(runtime_tool_source or "").strip()
        or ("supervised_conversation_harness" if normalized_supervised_role else ""),
    )
    tool_policy = s._effective_agent_tool_policy(tool_policy, delegation_policy)
    tool_policy = s._with_extra_tool_policies(
        tool_policy,
        metadata.get("extraToolPolicyIds") if isinstance(metadata, dict) else (),
    )
    memory_policy = (
        copy.deepcopy(agent_snapshot.get("memoryPolicy"))
        if isinstance(agent_snapshot.get("memoryPolicy"), dict)
        else s.resolve_memory_policy_for_agent(agent_id)
    )
    if not bool(memory_policy.get("enabled", True)):
        # 生效层摘除：只改本回合运行时副本，绝不回写持久化 agent 记录。
        tool_policy = s._without_personal_memory_write_tools(tool_policy)
    supervision_policy = (
        s.normalize_supervision_policy(metadata.get("supervisionPolicy"))
        if agent_snapshot
        else s.resolve_supervision_policy_for_agent(agent_id)
    )
    permission_preset = _runtime_permission_preset(
        agent_snapshot.get("permissionPreset") if agent_snapshot else "",
        runtime_tool_source=str(runtime_tool_source or "").strip(),
    )
    permission_preset = _launcher_autonomy_permission_preset(
        permission_preset,
        agent_id=agent_id,
        agent_snapshot=agent_snapshot,
        runtime_tool_source=str(runtime_tool_source or "").strip(),
    )
    externally_blocked_tools: list[str] = []
    if agent_id:
        from core.agent_plugins.runtime_extensions import (
            blocked_agent_plugin_tool_names,
        )

        externally_blocked_tools = blocked_agent_plugin_tool_names(agent_id)
    context = {
        "agentId": str(agent_id or "").strip(),
        "sessionId": str(session_id or "").strip(),
        "turnId": str(turn_id or "").strip(),
        "roomId": str(room_id or "").strip(),
        "roundId": str(round_id or "").strip(),
        "supervisedRole": normalized_supervised_role,
        "agent": agent_snapshot,
        "agentConfigSnapshot": {
            "agentId": str(agent_snapshot.get("agentId") or agent_id or "").strip(),
            "configRevision": int(agent_snapshot.get("configRevision") or 0),
            "configHash": str(agent_snapshot.get("configHash") or "").strip(),
        },
        "permissionPreset": permission_preset,
        "runtimePermissions": (
            permission_runtime_contract(permission_preset)
            if permission_preset
            else None
        ),
        "runtimeToolSource": str(runtime_tool_source or "").strip(),
        "turnMessageSource": str(turn_message_source or "").strip(),
        "runtimeMetadata": copy.deepcopy(runtime_metadata)
        if isinstance(runtime_metadata, dict)
        else {},
        "toolPolicy": tool_policy,
        "externallyBlockedTools": externally_blocked_tools,
        "memoryPolicy": memory_policy,
        "delegationPolicy": delegation_policy,
        "supervisionPolicy": supervision_policy,
    }
    if str(runtime_tool_source or "").strip() == "launcher_assistant_task:workspace_write":
        # Windows has no verified workspace-only shell sandbox. This is an
        # authenticated local execution grant, not an OS sandbox claim; the
        # final executor still applies per-command task consent and asks for
        # destructive, external or out-of-worktree operations.
        context["runtimePermissions"] = {**context["runtimePermissions"], "sandboxMode": "danger_full_access"}
    if str(session_id or "").strip():
        try:
            from core.web.services.session import directory_runtime

            if directory_runtime.get_open_directory_store() is not None:
                from core.web.services.session.collaboration_mode import load_collaboration_state

                context["collaborationMode"] = load_collaboration_state(str(session_id).strip())
        except Exception:
            pass
    token = s._CURRENT_AGENT_RUNTIME.set(context)
    try:
        yield context
    finally:
        s._CURRENT_AGENT_RUNTIME.reset(token)


def _runtime_permission_preset(
    value: Any,
    *,
    runtime_tool_source: str = "",
) -> str:
    if str(runtime_tool_source or "").strip().startswith("launcher_assistant_task:"):
        # 本地 Launcher 任务跟随 Agent 自己配置的权限档；外部委派任务仍钉死
        # request_approval，防止外部任务扩散本地信任。
        return normalize_permission_preset(value)
    if str(runtime_tool_source or "").strip().startswith("external_agent_task:"):
        return "request_approval"
    return normalize_permission_preset(value) if str(value or "").strip() else ""


def _launcher_autonomy_permission_preset(
    value: str,
    *,
    agent_id: str,
    agent_snapshot: Mapping[str, Any] | None,
    runtime_tool_source: str = "",
) -> str:
    """Make the Launcher's selected mode govern the assistant's own tool turns.

    The Launcher composer exposes only the management permission selector, so
    when it is set to full_access (auto-run) that level must also cover the
    assistant's direct-session tools and sandbox. Task and external runtimes
    keep their own pinned sources and never take this override.
    """
    if str(runtime_tool_source or "").strip():
        return value
    try:
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if not is_launcher_assistant_process():
            return value
        from core.assistant_runtime import native
        if not native._AGENT_ID or str(agent_id or "").strip() != native._AGENT_ID:
            return value
        if not isinstance(agent_snapshot, Mapping) or not isinstance(
            agent_snapshot.get("metadata"), Mapping
        ):
            return value
        from core.web.services.local_assistant.management_permissions import projection
        preset = str(projection(dict(agent_snapshot)).get("preset") or "").strip()
        return normalize_permission_preset(preset) if preset else value
    except Exception:
        return value


def _format_task_profile_context(profile: Any) -> list[str]:
    s = _service()
    normalized = s.normalize_task_profile(profile if isinstance(profile, dict) else {})
    if not s._task_profile_has_content(normalized):
        return []
    labels = {
        "mission": "Mission",
        "responsibilities": "Responsibilities",
        "preferredTasks": "PreferredTasks",
        "avoidTasks": "AvoidTasks",
        "successCriteria": "SuccessCriteria",
        "deliverables": "Deliverables",
        "constraints": "Constraints",
        "handoffNotes": "HandoffNotes",
    }
    lines = [
        "AgentTaskProfile:",
        "- Contract: descriptive task-fit and operating-scope guidance; do not use it as an automatic permission, routing, or scheduling gate.",
    ]
    task_types = [str(item or "").strip() for item in list(normalized.get("taskTypes") or []) if str(item or "").strip()]
    if task_types:
        lines.append(f"- TaskTypes: {', '.join(task_types[:16])}")
    for field in s.AGENT_TASK_PROFILE_TEXT_FIELDS:
        value = str(normalized.get(field) or "").strip()
        if value:
            lines.append(f"- {labels[field]}: {value}")
    return lines


def _format_persona_profile_context(profile: Any) -> list[str]:
    s = _service()
    normalized = s.normalize_persona_profile(profile if isinstance(profile, dict) else {})
    if not s._persona_profile_has_content(normalized):
        return []
    labels = {
        "gender": "Gender",
        "age": "Age",
        "pronouns": "Pronouns",
        "personality": "Personality",
        "communicationStyle": "CommunicationStyle",
        "background": "Background",
        "collaborationPreference": "CollaborationPreference",
        "identityNotes": "IdentityNotes",
    }
    lines = [
        "AgentPersonaProfile:",
        "- Contract: descriptive persona and collaboration guidance; do not use age/gender as capability, permission, or safety gates.",
    ]
    for field in s.AGENT_PERSONA_PROFILE_TEXT_FIELDS:
        value = str(normalized.get(field) or "").strip()
        if value:
            lines.append(f"- {labels[field]}: {value}")
    expertise = [str(item or "").strip() for item in list(normalized.get("expertise") or []) if str(item or "").strip()]
    if expertise:
        lines.append(f"- Expertise: {', '.join(expertise[:12])}")
    return lines


def _agent_api_hydration_signature(agents: list[dict[str, Any]]) -> tuple[Any, ...]:
    s = _service()
    agent_signatures: list[tuple[Any, ...]] = []
    for agent in agents:
        if not isinstance(agent, dict):
            continue
        agent_id = str(agent.get("agentId") or "").strip()
        workspace = str(agent.get("workspacePath") or "").strip()
        agent_signatures.append(
            (
                agent_id,
                workspace,
                s._jsonl_signature(s._agent_workspace_event_path(agent, "tool_governance_requests.jsonl")),
                s._jsonl_signature(s._agent_workspace_event_path(agent, "group_context_events.jsonl")),
                s._jsonl_signature(s._agent_workspace_event_path(agent, "agent_inbox_messages.jsonl")),
            )
        )
    return (s._registry_state_signature(), s._agent_api_hydration_event_version(), tuple(agent_signatures))


def _agent_api_config_hydration_signature(agents: list[dict[str, Any]]) -> tuple[Any, ...]:
    s = _service()
    agent_signatures: list[tuple[Any, ...]] = []
    for agent in agents:
        if not isinstance(agent, dict):
            continue
        agent_id = str(agent.get("agentId") or "").strip()
        workspace = str(agent.get("workspacePath") or "").strip()
        agent_signatures.append(
            (
                agent_id,
                workspace,
                s._jsonl_signature(s._agent_workspace_event_path(agent, "tool_governance_requests.jsonl")),
                s._jsonl_signature(s._agent_workspace_event_path(agent, "agent_inbox_messages.jsonl")),
            )
        )
    return (s._registry_state_signature(), s._agent_api_hydration_event_version(), tuple(agent_signatures))


def _remember_agent_api_hydration_cache(
    signature: tuple[Any, ...] | None,
    fast_signature: tuple[Any, ...],
    context: Any,
) -> None:
    s = _service()
    with s._AGENT_API_HYDRATION_CACHE_LOCK:
        s._AGENT_API_HYDRATION_CACHE_SIGNATURE = signature
        s._AGENT_API_HYDRATION_CACHE_FAST_SIGNATURE = fast_signature
        s._AGENT_API_HYDRATION_CACHE_VALIDATED_AT = time.perf_counter()
        s._AGENT_API_HYDRATION_CACHE = context


def _get_agent_api_hydration_fast_cache(
    fast_signature: tuple[Any, ...],
    *,
    now: float,
) -> Any | None:
    s = _service()
    with s._AGENT_API_HYDRATION_CACHE_LOCK:
        if s._AGENT_API_HYDRATION_CACHE is None:
            return None
        if s._AGENT_API_HYDRATION_CACHE_FAST_SIGNATURE != fast_signature:
            return None
        if now - s._AGENT_API_HYDRATION_CACHE_VALIDATED_AT > s._AGENT_API_HYDRATION_FAST_TTL_SECONDS:
            return None
        return s._AGENT_API_HYDRATION_CACHE


def record_agent_api_hydration_event_file_changed(path: Path | str) -> None:
    """Invalidate the fast Agent API hydration cache when Agent event logs change."""
    s = _service()

    try:
        filename = Path(path).name
    except TypeError:
        filename = ""
    if filename not in s._AGENT_API_HYDRATION_EVENT_FILENAMES:
        return
    with s._AGENT_API_HYDRATION_CACHE_LOCK:
        s._AGENT_API_HYDRATION_EVENT_VERSION += 1


def _agent_api_hydration_fast_signature(agents: list[dict[str, Any]]) -> tuple[Any, ...]:
    s = _service()
    agent_keys: list[tuple[str, str]] = []
    for agent in agents:
        if not isinstance(agent, dict):
            continue
        agent_keys.append(
            (
                str(agent.get("agentId") or "").strip(),
                str(agent.get("workspacePath") or "").strip(),
            )
        )
    return (s._registry_state_signature(), s._agent_api_hydration_event_version(), tuple(agent_keys))


def get_agent(
    agent_id: str,
    *,
    include_archived: bool = True,
    include_activity: bool = True,
    project_root: Path | None = None,
) -> dict[str, Any] | None:
    """Return one Agent API projection under the explicit (or default) root."""

    s = _service()
    with s.scoped_project_root(project_root):
        return _get_agent(agent_id, include_archived=include_archived, include_activity=include_activity)


def _get_agent(agent_id: str, *, include_archived: bool, include_activity: bool = True) -> dict[str, Any] | None:
    s = _service()
    normalized = str(agent_id or "").strip()
    if not normalized:
        return None
    with s._STATE_LOCK:
        state, _ = s._load_repaired_state_for_read()
        agent = s._find_agent(state, normalized)
    if not agent:
        return None
    if not include_archived and str(agent.get("status") or "") == "archived":
        return None
    return s._agent_to_api(agent, include_activity=include_activity)


def _agent_api_hydration_cache_matches_mode(mode: str) -> bool:
    s = _service()
    normalized_mode = str(mode or "").strip()
    if not normalized_mode:
        return False
    with s._AGENT_API_HYDRATION_CACHE_LOCK:
        for signature in (s._AGENT_API_HYDRATION_CACHE_FAST_SIGNATURE, s._AGENT_API_HYDRATION_CACHE_SIGNATURE):
            if isinstance(signature, tuple) and signature and signature[0] == normalized_mode:
                return True
    return False


def _refresh_agent_api_hydration_fast_cache(fast_signature: tuple[Any, ...]) -> None:
    s = _service()
    with s._AGENT_API_HYDRATION_CACHE_LOCK:
        s._AGENT_API_HYDRATION_CACHE_FAST_SIGNATURE = fast_signature
        s._AGENT_API_HYDRATION_CACHE_VALIDATED_AT = time.perf_counter()


def _get_agent_api_hydration_cache(signature: tuple[Any, ...]) -> Any | None:
    s = _service()
    with s._AGENT_API_HYDRATION_CACHE_LOCK:
        if s._AGENT_API_HYDRATION_CACHE_SIGNATURE == signature:
            return s._AGENT_API_HYDRATION_CACHE
    return None


# summary 投影进程内缓存（per-agent 粒度）：
# - GET /agents?detail=summary 是导航热点路径。summary 虽无活动 hydration，
#   但重建要跑 85-agent 全量规范化扫描（repair miss 时叠加秒级 repair）加
#   每 agent 投影（十几 service 调用 + metadata 拷贝）；UI 轮询反复驱动时，
#   旧整表缓存（key = 注册表文件签名）只要任一 agent 写入（如
#   agent.model_parameters.updated 重写注册表）就整体失效，54-125 个 agent
#   全量重投影（活体日志 to_api 单日 14838s）。
# - 现按 agent 下沉条目：key = (agentId, agent 记录内容签名 sha256)。内容
#   签名不变（包括其他 agent 写入导致的注册表重写与重新 parse）即命中，
#   单个 agent 的参数更新只重投影该 agent；注册表内容不变时连 repair 都
#   命中共享快照，签名计算只剩每 agent 一次 canonical json.dumps。
# - 失效语义：内容变化 → 签名变化自动失效；短 TTL（与旧整表缓存一致 5s）
#   兜底 avatar 目录内容、avatar 图片版本参数、模型库上下文窗口等不写
#   注册表的外部输入。
# - 命中返回快照的独立副本（``_copy_json_safe``），保持 list_agents 调用方
#   可自由修改返回值的历史语义；缓存条目存入后不可变，副本在锁外拷贝。
_AGENT_SUMMARY_CACHE_LOCK = threading.RLock()
_AGENT_SUMMARY_CACHE: dict[
    tuple[str, str],
    tuple[dict[str, Any], float],
] = {}
_AGENT_SUMMARY_CACHE_LIMIT = 1024
_AGENT_SUMMARY_CACHE_TTL_SECONDS = 5.0


def _reset_agent_summary_cache() -> None:
    """测试专用：清空 summary 投影缓存。"""

    with _AGENT_SUMMARY_CACHE_LOCK:
        _AGENT_SUMMARY_CACHE.clear()


def _agent_summary_content_signature(agent: dict[str, Any]) -> str:
    """Content signature over one agent record for per-agent summary caching.

    注册表状态来自 JSON parse，仅含 JSON 类型；``default=str`` 只是为进程内
    注入的异常值兜底防 TypeError。序列化或摘要失败返回空串，调用方视为
    签名不可用，绕过缓存走实时投影（失败开放，不缓存失败结果）。
    """

    try:
        payload = json.dumps(agent, sort_keys=True, ensure_ascii=True, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
    except (TypeError, ValueError):
        return ""


def _agent_to_api_summary_cached(
    agent: dict[str, Any],
    *,
    avatar_url_cache: dict[str, str] | None = None,
    available_avatar_filenames: list[str] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Per-agent cached ``_agent_to_api_summary``; returns (summary, cache_hit).

    key = (agentId, 内容签名)：无关 agent 的注册表写入不改变本 agent 的
    内容签名，缓存条目继续命中，命中在锁外快拷返回独立副本。签名不可用
    时绕过缓存实时投影，不缓存失败结果。
    """

    s = _service()
    now = time.perf_counter()
    agent_id = str(agent.get("agentId") or "").strip()
    signature = _agent_summary_content_signature(agent) if agent_id else ""
    if signature:
        with _AGENT_SUMMARY_CACHE_LOCK:
            entry = _AGENT_SUMMARY_CACHE.get((agent_id, signature))
            cached_summary = entry[0] if entry is not None else None
            cache_valid = entry is not None and now - entry[1] <= _AGENT_SUMMARY_CACHE_TTL_SECONDS
            if cache_valid:
                # 滑动续期：键含内容签名，条目有效性不随龄增长而变化；TTL 只负责
                # 回收不再被访问的垃圾条目，命中即续期让稳态轮询不会在 >TTL 间隙
                # 后全量重投影。
                _AGENT_SUMMARY_CACHE[(agent_id, signature)] = (entry[0], now)
        if cache_valid:
            return _copy_json_safe(cached_summary), True
    projected = s._agent_to_api_summary(
        agent,
        avatar_url_cache=avatar_url_cache,
        available_avatar_filenames=available_avatar_filenames,
    )
    if signature:
        with _AGENT_SUMMARY_CACHE_LOCK:
            _AGENT_SUMMARY_CACHE[(agent_id, signature)] = (
                _copy_json_safe(projected),
                time.perf_counter(),
            )
            while len(_AGENT_SUMMARY_CACHE) > _AGENT_SUMMARY_CACHE_LIMIT:
                oldest_key = min(_AGENT_SUMMARY_CACHE, key=lambda key: _AGENT_SUMMARY_CACHE[key][1])
                _AGENT_SUMMARY_CACHE.pop(oldest_key, None)
    return projected, False


def _agent_api_hydration_event_version() -> int:
    s = _service()
    with s._AGENT_API_HYDRATION_CACHE_LOCK:
        return s._AGENT_API_HYDRATION_EVENT_VERSION
