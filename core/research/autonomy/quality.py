"""Shared checks for bounded research calls and paired experimental decisions."""

from core.infrastructure.canonical_json import sha256_hex

REPAIR = (
    "上次输出被截断或格式无效。直接返回一个最短合规 JSON，理由限 35 字，不输出分析。"
)
DECISION = (
    '在最外层加两个字段："evidence" 完整复制 facts（不要加字段），'
    '"falsifier" 用一句话写明什么可观测结果会推翻判断（80字内）。'
)


def truncated(error, turn_id):
    """A newer projection, a quota error or an unknown failure never permits replay."""
    return bool(
        turn_id
        and error.get("turnId") == turn_id
        and not error.get("httpStatus")
        and "quota_error" not in str(error.get("message", ""))
        and str(error.get("reasonDetail", "")).partition(":")[0] == "output_truncated"
    )


def facts(tested, before, after):
    """Aligned costs, lower is better. Never count a missing arm as a measured loss."""
    pairs = list(zip(before, after, strict=True))
    if not pairs or len(tested) != len(set(tested)):
        raise ValueError("样本为空或候选重复")
    return {
        "tested": sorted(tested),
        "samples": len(pairs),
        "improved": sum(x > y for x, y in pairs),
        "worse": sum(x < y for x, y in pairs),
    }


def normalize(reply):
    """Accept a misplaced condition only when both copies, if present, agree."""
    evidence = reply.get("evidence")
    if not isinstance(evidence, dict) or "falsifier" not in evidence:
        return reply
    evidence = dict(evidence)
    condition = evidence.pop("falsifier")
    if "falsifier" in reply and reply["falsifier"] != condition:
        raise ValueError("推翻条件不一致")
    return {**reply, "evidence": evidence, "falsifier": condition}


def grounded(reply, expected):
    condition = reply.get("falsifier")
    return (
        isinstance(condition, str)
        and condition.isprintable()
        and 0 < len(condition.strip()) <= 80
        and sha256_hex(reply.get("evidence")) == sha256_hex(expected)
    )


def prefer_unseen(available, history, family):
    """Order only authorized candidates, preferring a mechanism absent from both misses."""
    tried = {family(row["candidate"]) for row in history[-2:]}
    return sorted(available, key=lambda name: family(name) in tried)
