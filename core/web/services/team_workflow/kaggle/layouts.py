"""Read one puzzle from an already verified pair. No client-supplied job paths."""

import csv
import io
import math

from core.research.kaggle import squares

from . import campaigns, native_run, results
from .autonomy import Research
from .jobs import KaggleJobs


def _verified(queue, state, arm):
    if not arm.get("verificationRunId") or arm.get("outcome") not in {
        "gain",
        "flat",
        "loss",
    }:
        raise campaigns.CampaignConflict("本轮尚未完成配对复核")
    receipt, report = results.review(
        queue.batch, queue.ledger, queue._job(arm["jobId"])
    )
    if (
        receipt["reviewStatus"] != "accepted"
        or receipt["snapshotId"] != state["snapshotId"]
        or receipt["initialLayoutSha256"] != arm["input"]
        or receipt["codeSha256"] != arm["codeSha256"]
        or report.score != arm["score"]
    ):
        raise campaigns.CampaignConflict("实验记录已改变")
    return receipt, report


def _layout(queue, arm, verified, n):
    receipt, report = verified
    side = report.sides[n - 1]
    poses = []
    if side is not None:
        data = queue.batch.read_artifact(
            team_id=queue.team,
            job_id=arm["jobId"],
            artifact_id=receipt["csvArtifactId"],
        )
        if results.digest(data) != report.csvSha256:
            raise campaigns.CampaignConflict("布局文件与评分记录不符")
        rows = csv.reader(
            io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig", newline="")
        )
        next(rows, None)
        for _, number, _, x, y, angle in rows:
            if int(number) == n:
                poses.append((float(x), float(y), float(angle)))
                if len(poses) == n:
                    break
        if len(poses) != n:
            raise campaigns.CampaignConflict("布局不完整")
    return {"side": side, "poses": poses, "covered": report.accepted}


def pair(team, project, campaign, run_id, snapshot, number, puzzle):
    if team != native_run.TEAM_ID:
        raise PermissionError("command_forbidden")
    if puzzle != 0 and puzzle not in squares.PUZZLES:
        raise ValueError("题号应在 1 至 1000 之间")
    queue = KaggleJobs(team, project, campaign)
    state = Research(queue).status()
    view = queue._view()
    if (
        state.get("runId") != run_id
        or state.get("snapshotId") != snapshot
        or view.snapshotId != snapshot
        or not view.localScoring
        or view.snapshot.slug != squares.SLUG
    ):
        raise campaigns.CampaignConflict("实验已切换，请刷新状态")
    row = next(
        (r for r in state.get("council", {}).get("rounds", []) if r["round"] == number),
        None,
    )
    if not row or not row.get("adaptive") or not row.get("fixed"):
        raise campaigns.CampaignConflict("本轮尚未完成配对复核")
    a, b = row["adaptive"], row["fixed"]
    if (a["input"], a["seed"]) != (b["input"], b["seed"]):
        raise campaigns.CampaignConflict("本轮实验起点不一致")
    left, right = _verified(queue, state, a), _verified(queue, state, b)
    gaps = {}
    for n, (x, y) in enumerate(zip(left[1].sides, right[1].sides, strict=True), 1):
        if x is not None or y is not None:
            fallback = math.ceil(math.sqrt(n))
            gaps[n] = ((x or fallback) - (y or fallback)) / math.sqrt(n)
    # Show the largest contribution to the gap, or a small solved example on ties.
    focus = max(gaps, key=lambda n: (abs(gaps[n]), n > 1, -n))
    n = puzzle or focus
    return {
        "puzzle": n,
        "focus": focus,
        "gap": gaps.get(n, 0),
        "adaptive": _layout(queue, a, left, n),
        "fixed": _layout(queue, b, right, n),
    }
