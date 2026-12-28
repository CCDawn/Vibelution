"""One-time installation of the editable Kaggle research Team and its roster."""

from __future__ import annotations

import threading
from typing import Any

from core.web.services import agent_directory_service

TEAM_ID = "kaggle-research"
TEAM_SOURCE = "kaggle_research"
TEAM_NAME = "Kaggle 科研团队"
LEAD_ROLE = "kaggle_lead"
_TEXT_ONLY_POLICY = {
    "allowedTools": [],
    "preferredTools": [],
    "networkAccess": "none",
    "mutationAccess": "none",
    "maxCallsPerTurn": 0,
}
_ROLES = (
    (LEAD_ROLE, "科研负责人", "维护比赛目标、试验优先级与停止条件。"),
    (
        "kaggle_method_researcher",
        "方法研究员",
        "查阅允许的公开资料，提出相对基线的新机制。",
    ),
    ("kaggle_critic", "质疑者", "先独立寻找反例，再审查提案的可证伪性。"),
    (
        "kaggle_experiment_engineer",
        "实验工程师",
        "把获选方案做成可以复跑的代码和作业。",
    ),
    ("kaggle_reviewer", "独立评审员", "检查数据泄漏、独立复算与结论边界。"),
)
_INSTALL_LOCK = threading.Lock()


def team_missing() -> bool:
    from core.web.services import team_service

    with team_service._TEAM_LOCK:
        return team_service._find_team(team_service._load_index(), TEAM_ID) is None


def _configured_dialogue_bindings() -> dict[str, dict[str, str]]:
    from core.web.services import session_service

    # The ordinary session default can pick the first library entry when the
    # primary profile has no model mapping. Leave these roles unbound instead.
    try:
        llm = session_service.get_config().llm
        profile = llm.get_profile(profile_id="primary")
        if profile.model_ref:
            model_id = llm.resolve_model_ref(profile.model_ref)
            entry = llm.model_library.get(model_id)
        else:
            model_id, entry = llm.get_model_library_entry_for_profile(profile)
    except (OSError, ValueError, KeyError):
        return {}
    if not model_id or not entry or not entry.get("model"):
        return {}
    provider = llm.providers.get(entry.get("provider_id"))
    if provider is None or not provider.enabled:
        return {}
    return {"dialogue": {"modelId": model_id}}


def ensure_team() -> dict[str, Any]:
    """Install once and retain any existing Team data, including archival."""

    from core.web.services import session_service, team_service

    with _INSTALL_LOCK:
        if not team_missing():
            return team_service.get_team(TEAM_ID)

        # These markers are written with each Agent so a failed installation can
        # resume without adopting unrelated Agents or duplicating completed roles.
        installed = {}
        for agent in agent_directory_service.list_agents(
            include_archived=True, detail="summary"
        ):
            metadata = agent.get("metadata") or {}
            if (
                agent.get("createdBy") == TEAM_SOURCE
                and metadata.get("teamId") == TEAM_ID
            ):
                installed[metadata.get("kaggleResearchRole")] = agent

        members = []
        llm_bindings = _configured_dialogue_bindings()
        for role, label, responsibility in _ROLES:
            agent = installed.get(role)
            if agent is None:
                agent = agent_directory_service.create_agent_instance(
                    display_name=label,
                    llm_bindings=llm_bindings,
                    primary_mode="research",
                    role_key=role,
                    created_by=TEAM_SOURCE,
                    initial_tool_policy=_TEXT_ONLY_POLICY
                    if role == LEAD_ROLE
                    else None,
                    metadata={
                        "teamId": TEAM_ID,
                        "kaggleResearchRole": role,
                        "configSurface": "team",
                        "conversationIndexKind": agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT,
                        "conversationIndexVisibility": agent_directory_service.CONVERSATION_INDEX_VISIBILITY_TEAM_PRIVATE,
                        "showInSessionIndex": False,
                        "delegationPolicy": {"allowSubagents": False},
                        "taskProfile": {"mission": responsibility},
                    },
                )
            if agent["status"] == "archived":
                raise team_service.TeamServiceError(
                    f"Kaggle Team role Agent is archived: {role}"
                )
            if not agent.get("directSessionId"):
                session_service.ensure_agent_direct_session(
                    agent_id=agent["agentId"],
                    title=agent["displayName"],
                    created_by=TEAM_SOURCE,
                    conversation_index_kind=agent_directory_service.CONVERSATION_INDEX_KIND_TEAM_AGENT,
                )
            members.append(
                {
                    "memberId": role,
                    "agentId": agent["agentId"],
                    "role": role,
                    "purpose": label,
                    "responsibilities": [responsibility],
                }
            )
        return team_service.create_team(
            name=TEAM_NAME,
            description="为 Kaggle 比赛保留长期科研项目与可复核的实验记录。",
            purpose="组织比赛研究、实验和独立复核。",
            team_category="科研团队",
            team_source=TEAM_SOURCE,
            members=members,
            _builtin_team_id=TEAM_ID,
        )
