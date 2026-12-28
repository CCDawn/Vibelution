"""Score provenance. A public score is evidence, never a local checkpoint."""

from __future__ import annotations

import hashlib
import re
from decimal import Decimal

from . import squares
from .competition import ATTRITION, SANTA, Snapshot

PENDING = {"sending", "unknown", "pending"}
SCORED = {"scored", "mismatch"}


def settle(row: dict, reply: dict, *, verified_mark: str | None = None) -> dict:
    """Merge a connector observation. Never guess an ID or lower a final state."""
    if row["status"] not in PENDING:
        return row
    result = dict(row)
    status = reply.get("status")
    ref = reply.get("ref")
    if status == "rejected" and row["status"] == "sending" and not ref:
        return {**result, "status": "rejected"}
    # Kaggle's UI sometimes shows a unique exact description without a numeric id.
    # Only an explicitly verified Santa browser match can use that evidence.
    by_mark = (
        ref is None
        and row.get("ref") is None
        and row["slug"] == SANTA
        and verified_mark
        and verified_mark == row.get("mark")
    )
    if not by_mark and (
        type(ref) is not int or ref <= 0 or row.get("ref") not in (None, ref)
    ):
        return {**result, "status": "unknown"}
    if status not in {"accepted", "pending", "complete", "error"}:
        return {**result, "status": "unknown"}
    result.update(ref=ref, status="pending")
    if status == "error":
        return {**result, "status": "failed"}
    if status != "complete":
        return result
    score = reply.get("score")
    pattern = (
        r"\d{1,7}(?:\.0{1,18})?" if row["slug"] == SANTA else r"\d{1,5}(?:\.\d{1,18})?"
    )
    if not isinstance(score, str) or not re.fullmatch(pattern, score):
        return {**result, "status": "unknown"}
    official = Decimal(score)
    if row["slug"] == ATTRITION:
        if official > 1:
            return {**result, "status": "unknown"}
        comparison = "hidden_labels"
    elif row["slug"] == SANTA:
        if official > 4096000:
            return {**result, "status": "unknown"}
        delta = abs(official - row["localScore"])
        comparison = "exact" if not delta else "outside_tolerance"
        result.update(absoluteDifference=str(delta), displayUnit="1")
    elif row["slug"] == squares.SLUG:
        local = Decimal(str(row["localScore"]))
        precision = Decimal(1).scaleb(official.as_tuple().exponent)
        delta = abs(local - official)
        comparison = (
            "matches_display"
            if delta <= precision / 2 + Decimal("1e-8")
            else "outside_tolerance"
        )
        result.update(absoluteDifference=str(delta), displayUnit=str(precision))
    else:
        raise ValueError("未支持的计分协议")
    result.update(
        status="mismatch" if comparison == "outside_tolerance" else "scored",
        publicScore=score,
        comparison=comparison,
    )
    return result


def feedback(row: dict) -> dict:
    guidance = {
        "exact": "逐题复算总指令数与官方分完全一致。",
        "matches_display": "本地分与公开分在显示精度内相符，继续按独立全量评分寻找新机制，不重复提交。",
        "outside_tolerance": "公开分与复算分不一致。暂停晋级和后续提交，先复核版本、文件和逐题差异。",
        "hidden_labels": "隐藏测试集仅提供外部观测。保持固定验证集，优先验证泛化，禁止用榜单成绩替代本地验证。",
    }
    return {
        key: row[key]
        for key in (
            "source",
            "slug",
            "ref",
            "csvSha256",
            "localScore",
            "publicScore",
            "comparison",
            "scoringKey",
        )
    } | {"guidance": guidance[row["comparison"]]}


def simulate(snapshot: Snapshot, candidate: dict | None = None) -> dict:
    """Stateless demonstration, without an account, submission ledger or real labels."""
    if snapshot.slug == ATTRITION:
        page = snapshot.pages.get("evaluation", "")
        if "id,attrition" not in page:
            raise ValueError("缺少官方 CSV 样例")
        samples = re.findall(r"(?m)^\s*(\d+),(0\.\d+)\s*$", page)
        if len(samples) < 3 or len({n for n, _ in samples[:3]}) != 3:
            raise ValueError("样例不足")
        csv = (
            "id,attrition\n" + "".join(f"{n},{p}\n" for n, p in samples[:3])
        ).encode()
        summary = {
            "localScore": None,
            "csvSha256": hashlib.sha256(csv).hexdigest(),
            "rows": 3,
            "metric": "ROC AUC",
        }
        # Synthetic labels [1, 0, 0], never inferred from hidden Kaggle targets.
        positive, *negatives = [Decimal(p) for _, p in samples[:3]]
        auc = sum((positive > p) + 0.5 * (positive == p) for p in negatives) / len(
            negatives
        )
        score = f"{auc:.5f}"
    elif snapshot.localScoring and candidate:
        summary = {key: candidate[key] for key in ("localScore", "csvSha256", "rows")}
        summary["metric"] = "Squares"
        score = f"{candidate['localScore']:.6f}"
    else:
        raise ValueError("需要可独立核验的候选")
    row = {
        **summary,
        "slug": snapshot.slug,
        "scoringKey": snapshot.scoring_key,
        "source": "simulation",
        "status": "sending",
    }
    waiting = settle(row, {"status": "accepted", "ref": 1})
    final = settle(waiting, {"status": "complete", "ref": 1, "score": score})
    return {**final, "next": feedback(final)["guidance"]}
