"""Operator commands and read-only projections for the local Kaggle workbench."""

from __future__ import annotations

import json
import logging
from contextvars import copy_context
from itertools import chain
from pathlib import Path
from threading import Thread

from core.research.kaggle import proposals

from ..research_runtime.operator_authorization import (
    local_control_operator,
    server_operator_scope,
)
from ..research_runtime.operator_permissions import operator_has_privileged_role
from . import campaigns, submissions
from .autonomy import Research
from .jobs import KaggleJobs

# One valid block gives the same score as the all-grid fallback. No remote dataset.
_GRID = b"id,n,square_id,x,y,angle\n0,1,0,0.5,0.5,0\n"


def _schedule(run):
    # The HTTP response and the lifetime of the tab do not own this worker.
    context = copy_context()
    Thread(
        target=context.run, args=(run.drive,), name="kaggle-research", daemon=True
    ).start()


def recover_active(teams_root: Path, should_stop):
    """Only resume this operator's existing grants. Never create a series on boot."""
    actor = local_control_operator()
    if not operator_has_privileged_role(actor.roles):
        return 0
    suffix = "kaggle/kg-*/cpu/research/current.json"
    paths = chain(
        teams_root.glob("*/" + suffix),
        teams_root.glob("*/research_projects/*/workspace/" + suffix),
    )
    resumed = 0
    with server_operator_scope(actor.operator_id, roles=actor.roles):
        try:
            submissions.recover(teams_root, should_stop)
        except (OSError, ValueError, KeyError, campaigns.CampaignConflict) as exc:
            logging.getLogger(__name__).warning(
                "Skipped submission recovery (%s)", type(exc).__name__
            )
        for path in paths:
            if should_stop():
                break
            try:
                if (
                    path.is_symlink()
                    or path.resolve() != path.absolute()
                    or not path.resolve().is_relative_to(teams_root.resolve())
                ):
                    continue
                state = json.loads(path.read_bytes())["state"]
                if not isinstance(state, dict):
                    continue
                if (
                    state.get("authorizedBy") != actor.operator_id
                    or state.get("provider") != proposals.PROVIDER
                ):
                    continue
                if state["status"] != "running" and not (
                    state["status"] == "paused"
                    and (state["pending"] or {}).get("jobId")
                ):
                    continue
                run = Research(
                    KaggleJobs(
                        state["teamId"], state["researchProjectId"], state["campaignId"]
                    )
                )
                if run.file.resolve() != path or run.status() != state:
                    continue
                _schedule(run)
                resumed += 1
            except (
                OSError,
                KeyError,
                TypeError,
                ValueError,
                campaigns.CampaignConflict,
                PermissionError,
            ) as exc:
                logging.getLogger(__name__).warning(
                    "Skipped competition controller (%s)", type(exc).__name__
                )
    return resumed


def _project(s):
    fields = (
        "revision",
        "runId",
        "status",
        "reason",
        "baseline",
        "best",
        "budget",
        "validation",
        "stopDecision",
        "updatedAt",
    )
    summary = {k: s[k] for k in fields if k in s}

    def row(trial):
        keys = (
            "round",
            "decision",
            "jobId",
            "score",
            "before",
            "delta",
            "changedCount",
            "outcome",
            "failure",
            "cpuNs",
            "targetDelta",
            "codeSha256",
            "diagnostic",
            "promotionBlocked",
            "validationChange",
        )
        data = {k: trial[k] for k in keys if k in trial}
        if feedback := trial["evidence"].get("officialFeedback"):
            data["officialFeedback"] = feedback
        return data

    summary["history"] = [row(r) for r in s.get("history", [])]
    summary["pending"] = row(s["pending"]) if s.get("pending") else None
    summary["thinking"] = bool(s.get("reservation"))
    summary["submissionEligible"] = False
    return summary


def get(team, project, campaign):
    return _project(Research(KaggleJobs(team, project, campaign)).status())


def command(team, project, campaign, action, revision, key, snapshot):
    q = KaggleJobs(team, project, campaign)
    research = Research(q)
    if action == "start":
        view = q._view()
        campaigns._expect(view, snapshot)
        if not view.latest:
            campaigns.score_candidate(
                team, project, campaign, snapshot, _GRID, only_if_empty=True
            )
        state = research.start(snapshot, key, expected_revision=revision)
    else:
        state = research.status()
        if action == "resume" and state.get("snapshotId") != snapshot:
            raise campaigns.CampaignConflict("运行绑定的比赛版本已变更")
        state = research.command(action, revision, key)
    if state["status"] == "running" or (
        state["status"] == "paused" and state["pending"] and state["pending"]["jobId"]
    ):
        _schedule(research)
    return _project(state)
