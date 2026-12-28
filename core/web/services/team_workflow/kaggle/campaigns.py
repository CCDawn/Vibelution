"""Kaggle observations live with the research project, outside the run ledger."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from core.infrastructure.atomic_io import atomic_write_json, atomic_write_text
from core.infrastructure.canonical_json import sha256_hex
from core.research.kaggle import reader, squares
from core.research.kaggle.competition import Snapshot, parse_link
from core.web.services import team_workflow_orchestration_service as workflow
from core.web.services.runtime_scene_service import record_runtime_scene_event_quietly

from ..research_runtime.operator_authorization import require_server_operator
from ..research_runtime.operator_permissions import operator_has_privileged_role
from ..storage_durability import inter_process_lock


class CampaignConflict(Exception):
    """A stale request or damaged record cannot change the current snapshot."""


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schemaVersion: Literal[1] = 1
    teamId: str
    researchProjectId: str
    campaignId: str
    snapshotId: str = Field(pattern="^[a-f0-9]{64}$")
    latestDigest: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class Report(squares.Evaluation):
    snapshotId: str = Field(pattern="^[a-f0-9]{64}$")
    scoringKey: str
    metricVersion: int
    metricSha256: str


class Campaign(_Record):
    snapshot: Snapshot
    blockers: list[str]
    localScoring: bool
    submissionEligible: Literal[False] = False
    latest: Report | None


def _event(campaign_id: str, action: str, outcome: str, **fields) -> None:
    record_runtime_scene_event_quietly(
        "team_workflow_orchestration",
        "kaggle",
        action,
        outcome=outcome,
        fields={"campaignId": campaign_id, **fields},
    )


def _campaign_id(team: str, project: str, slug: str) -> str:
    return "kg-" + sha256_hex({"team": team, "project": project, "slug": slug})[:24]


def _root(team: str, project: str, campaign: str) -> Path:
    if not operator_has_privileged_role(require_server_operator().roles):
        raise PermissionError("command_forbidden")
    if not re.fullmatch(r"kg-[a-f0-9]{24}", campaign):
        raise ValueError("无效课题编号")
    if (
        not team.strip()
        or not project.strip()
        or team != team.strip()
        or project != project.strip()
    ):
        raise ValueError("缺少明确的团队与科研项目")
    workflow.get_research_project(team, project)
    return workflow._team_workflow_root(team, project) / "kaggle" / campaign


def _store(root: Path, folder: str, data: BaseModel) -> str:
    payload = data.model_dump(mode="json")
    digest = sha256_hex(payload)
    atomic_write_json(root / folder / f"{digest}.json", payload, strict_replace=True)
    return digest


def _load(root: Path, folder: str, digest: str, model: type[BaseModel]):
    obj = model.model_validate_json((root / folder / f"{digest}.json").read_bytes())
    if sha256_hex(obj.model_dump(mode="json")) != digest:
        raise CampaignConflict("课题记录摘要不一致")
    return obj


def _read(root: Path, team: str, project: str) -> Campaign:
    path = root / "campaign.json"
    if not path.is_file():
        raise FileNotFoundError("课题不存在")
    try:
        record = _Record.model_validate_json(path.read_bytes())
        snapshot = _load(root, "snapshots", record.snapshotId, Snapshot)
        expected = _campaign_id(team, project, snapshot.slug)
        if (record.teamId, record.researchProjectId, record.campaignId) != (
            team,
            project,
            expected,
        ) or expected != root.name:
            raise CampaignConflict("课题归属不匹配")
        report = None
        if record.latestDigest:
            report = _load(root, "evaluations", record.latestDigest, Report)
            origin = (
                snapshot
                if report.snapshotId == record.snapshotId
                else _load(
                    root,
                    "snapshots",
                    report.snapshotId,
                    Snapshot,
                )
            )
            if (
                report.scoringKey != origin.scoring_key
                or report.scoringKey != snapshot.scoring_key
                or report.evaluator != snapshot.localEvaluator
                or report.metricSha256 != snapshot.metricSha256
                or report.metricVersion != snapshot.metricVersion
                or not re.fullmatch("[0-9a-f]{64}", report.csvSha256)
            ):
                raise CampaignConflict("评测记录与课题版本不匹配")
            csv = root / "candidates" / f"{report.csvSha256}.csv"
            with csv.open("rb") as stream:
                if (
                    hashlib.file_digest(stream, "sha256").hexdigest()
                    != report.csvSha256
                ):
                    raise CampaignConflict("候选文件摘要不一致")
        return Campaign(
            **record.model_dump(),
            snapshot=snapshot,
            blockers=snapshot.blockers(),
            localScoring=snapshot.localScoring,
            latest=report,
        )
    except (ValidationError, FileNotFoundError) as exc:
        raise CampaignConflict("课题资料缺失或损坏") from exc


def _save_snapshot(
    root: Path,
    team: str,
    project: str,
    slug: str,
    prior: Campaign | None = None,
    *,
    snapshot_reader=None,
) -> Campaign:
    info = (snapshot_reader or reader.fetch_snapshot)(slug)
    if info.slug != slug or parse_link(info.url) != slug:
        raise CampaignConflict("比赛与请求不匹配")
    latest = None
    if prior and prior.latest and prior.latest.scoringKey == info.scoring_key:
        latest = prior.latestDigest
    record = _Record(
        campaignId=root.name,
        teamId=team,
        researchProjectId=project,
        snapshotId=_store(root, "snapshots", info),
        latestDigest=latest,
    )
    atomic_write_json(root / "campaign.json", record.model_dump(), strict_replace=True)
    _event(
        root.name,
        "snapshot_saved",
        "succeeded",
        snapshotId=record.snapshotId,
        blockers=info.blockers(),
    )
    return _read(root, team, project)


def open_campaign(
    team: str, project: str, url: str, *, snapshot_reader=None
) -> Campaign:
    slug = parse_link(url)
    root = _root(team, project, _campaign_id(team, project, slug))
    with inter_process_lock(root / "update", timeout_s=65):
        if (root / "campaign.json").exists():
            return _read(root, team, project)
        return _save_snapshot(
            root, team, project, slug, snapshot_reader=snapshot_reader
        )


def get_campaign(team: str, project: str, campaign: str) -> Campaign:
    return _read(_root(team, project, campaign), team, project)


def _expect(view: Campaign, snapshot_id: str) -> None:
    if view.snapshotId != snapshot_id:
        raise CampaignConflict("当前比赛快照已变更，请重新读取课题")


def refresh(team: str, project: str, campaign: str, snapshot_id: str) -> Campaign:
    root = _root(team, project, campaign)
    with inter_process_lock(root / "update", timeout_s=65):
        view = _read(root, team, project)
        _expect(view, snapshot_id)
        return _save_snapshot(root, team, project, view.snapshot.slug, prior=view)


def score_candidate(
    team: str,
    project: str,
    campaign: str,
    snapshot_id: str,
    data: bytes,
    *,
    only_if_empty: bool = False,
) -> Report:
    root = _root(team, project, campaign)
    with inter_process_lock(root / "update", timeout_s=65):
        view = _read(root, team, project)
        _expect(view, snapshot_id)
        if not view.localScoring:
            raise CampaignConflict("当前比赛或评分版本尚未支持本地评分")
        if only_if_empty and view.latest:
            return view.latest
        if (
            view.latest
            and view.latest.evaluator == squares.EVALUATOR
            and view.latest.csvSha256 == hashlib.sha256(data).hexdigest()
        ):
            return view.latest
        try:
            result = squares.evaluate(data)
        except squares.CandidateError:
            _event(campaign, "candidate_rejected", "failed", snapshotId=snapshot_id)
            raise
        report = Report(
            **result.model_dump(),
            snapshotId=snapshot_id,
            scoringKey=view.snapshot.scoring_key,
            metricVersion=squares.METRIC_VERSION,
            metricSha256=squares.SOURCE_SHA256,
        )
        path = root / "candidates" / f"{report.csvSha256}.csv"
        atomic_write_text(path, data.decode("utf-8"), strict_replace=True)
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != report.csvSha256:
                raise CampaignConflict("候选文件保存前后摘要不一致")
        record = _Record(
            campaignId=campaign,
            teamId=team,
            researchProjectId=project,
            snapshotId=snapshot_id,
            latestDigest=_store(root, "evaluations", report),
        )
        atomic_write_json(
            root / "campaign.json", record.model_dump(), strict_replace=True
        )
        _event(
            campaign,
            "local_evaluation_saved",
            "succeeded",
            snapshotId=snapshot_id,
            csvSha256=report.csvSha256,
            score=report.score,
        )
        return report
