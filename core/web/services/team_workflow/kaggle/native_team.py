"""Native Team and long-lived research-project identity for Kaggle competitions."""

from __future__ import annotations

from core.research.kaggle.competition import parse_link
from core.web.services import team_service
from core.web.services.team.kaggle_research import TEAM_ID, TEAM_SOURCE, ensure_team

from .. import research_projects as projects
from ..research_runtime.operator_authorization import require_server_operator
from ..research_runtime.operator_permissions import operator_has_privileged_role
from ..storage_durability import inter_process_lock

__all__ = ["TEAM_ID", "ensure_team", "resolve_project"]


def resolve_project(team_id: str, slug: str) -> str:
    """Resolve the competition in the active native Team without selecting it."""

    if not operator_has_privileged_role(require_server_operator().roles):
        raise PermissionError("command_forbidden")
    if team_id != TEAM_ID:
        raise team_service.TeamNotFoundError("Kaggle research Team not found.")
    normalized_slug = slug.strip().lower()
    if (
        parse_link(f"https://www.kaggle.com/competitions/{normalized_slug}")
        != normalized_slug
    ):
        raise ValueError("无效的比赛标识")
    project_id = f"kaggle-{normalized_slug}"

    # Share the registry transaction with generic project updates. The file
    # lock also serializes two resolver processes writing this Team's index.
    with team_service._TEAM_LOCK:
        team = team_service._find_team(team_service._load_index(), team_id)
        if (
            not team
            or team.get("teamSource") != TEAM_SOURCE
            or team.get("status") != "active"
        ):
            raise team_service.TeamNotFoundError("Kaggle research Team not found.")
        with projects._STORE_LOCK, inter_process_lock(projects._store_path(team_id)):
            store = projects._load_store(team_id)
            if any(item["projectId"] == project_id for item in store["projects"]):
                return project_id
            store["projects"].append(
                projects._normalize_project(
                    {
                        "projectId": project_id,
                        "name": normalized_slug,
                        "topic": f"https://www.kaggle.com/competitions/{normalized_slug}",
                    },
                    fallback_now=projects._utc_now(),
                )
            )
            projects._persist_store(team_id, store)
    projects._record_project_event("research_project.created", team_id, project_id)
    return project_id
