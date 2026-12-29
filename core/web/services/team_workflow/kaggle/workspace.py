"""Project-scoped competition discovery for the built-in research team."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel

from core.research.kaggle import competition, reader
from core.web.services import team_service
from core.web.services.team.kaggle_research import TEAM_ID as TEAM
from core.web.services.team.kaggle_research import TEAM_SOURCE

from .. import research_projects
from . import campaigns


class Project(BaseModel):
    researchProjectId: str
    campaignId: str
    slug: str
    name: str


def _active_team() -> None:
    # Discovery must not hydrate the full Team or repair its archived members.
    with team_service._TEAM_LOCK:
        team = team_service._find_team(team_service._load_index(), TEAM)
        if team is None:
            raise team_service.TeamNotFoundError("Kaggle research Team not found.")
    if team.get("teamSource") != TEAM_SOURCE or team.get("status") != "active":
        raise PermissionError("archived_team")


def projects() -> list[Project]:
    """Only surface validated campaigns. Reading never opens a competition."""
    _active_team()
    rows = []
    for project in research_projects.read_research_projects_snapshot(TEAM)["projects"]:
        pid = project["projectId"]
        root = research_projects.resolve_research_project_workspace_root(TEAM, pid)
        folder = root / "kaggle"
        if folder.is_symlink():
            continue
        for entry in sorted(folder.glob("kg-*/campaign.json")):
            if entry.parent.is_symlink() or entry.is_symlink():
                continue
            try:
                view = campaigns.get_campaign(TEAM, pid, entry.parent.name)
            except (OSError, ValueError, campaigns.CampaignConflict):
                # Isolate a broken legacy record from other projects.
                continue
            rows.append(
                Project(
                    researchProjectId=pid,
                    campaignId=view.campaignId,
                    slug=view.snapshot.slug,
                    name=project["name"],
                )
            )
    return rows


def metadata(slug: str) -> competition.Snapshot:
    """An operator can pin public contest metadata for local-only workstations."""
    folder = os.environ.get("VIBELUTION_KAGGLE_SNAPSHOTS")
    if folder and slug in competition.SUPPORTED:
        path = Path(folder) / (slug + ".json")
        if path.is_file():
            if path.is_symlink() or path.stat().st_size > 2_000_000:
                raise ValueError("比赛资料快照无效")
            info = competition.Snapshot.model_validate_json(path.read_bytes())
            if info.slug != slug or competition.parse_link(info.url) != slug:
                raise ValueError("比赛资料快照不匹配")
            # A saved snapshot is never evidence about the current user or quota.
            return info.model_copy(
                update={"userHasEntered": None, "numAllowedNow": None}
            )
    return reader.fetch_snapshot(slug, profile="local")


def resolve(url: str) -> campaigns.Campaign:
    from .native_team import resolve_project

    slug = competition.parse_link(url)
    _active_team()
    pid = resolve_project(TEAM, slug)
    return campaigns.open_campaign(TEAM, pid, url, snapshot_reader=metadata)
