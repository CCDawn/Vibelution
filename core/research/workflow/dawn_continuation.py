"""Dawn continuation decisions. Evidence is data, never a command or a grant."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value: dict) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True
    ).encode()


def read(path: Path, expected: str | None = None) -> dict:
    require(not path.is_symlink() and path.is_file(), "missing or indirect receipt")
    require(path.stat().st_size <= 16 * 1024 * 1024, "oversize receipt")
    raw = path.read_bytes()
    require(expected is None or digest(raw) == expected, "receipt digest mismatch")
    data = json.loads(raw)
    require(isinstance(data, dict), "invalid receipt")
    return data


def paired_audit(measurement: dict) -> dict:
    """Recount complete counterfactual families; never treat rows as independent."""
    rows = measurement["details"]
    require(0 < len(rows) <= 50000, "unusable sample")
    arms = set(measurement["full"])
    require("base" in arms and 2 <= len(arms) <= 64, "missing control")
    families = defaultdict(dict)
    seen = set()
    for row in rows:
        versions = families[row["parent"]]
        require(
            row["id"] not in seen and row["version"] not in versions,
            "duplicate observation",
        )
        require(
            set(row["answers"]) == arms and row["gold"] and set(row["cut"]) <= arms,
            "inconsistent answers",
        )
        seen.add(row["id"])
        versions[row["version"]] = row
    require(
        all(set(group) == {0, 1} for group in families.values()),
        "unpaired observations",
    )
    scores = {}
    for arm in sorted(arms):

        def hit(row: dict, name: str = arm) -> bool:
            return name not in row["cut"] and row["answers"][name] == row["gold"]

        total = sum(hit(row) for row in rows)
        require(total == measurement["full"][arm], "recount mismatch")
        both = split = 0
        for group in families.values():
            count = sum(hit(row) for row in group.values())
            both += count == 2
            split += count == 1
        scores[arm] = {
            "correct": total,
            "both": both,
            "split": split,
            "truncated": sum(arm in row["cut"] for row in rows),
        }
    return {"rows": len(rows), "pairs": len(families), "scores": scores}


def explore(measurement: dict) -> tuple[dict, list[dict]]:
    """Rank different follow-up hypotheses by observed failure modes, not significance."""
    audit = paired_audit(measurement)
    scores = audit["scores"]
    base = scores["base"]
    options = []

    def offer(branch: str, support: int, question: str, falsifier: str) -> None:
        if support > 0:
            options.append(
                {
                    "branch": branch,
                    "affected": support,
                    "question": question,
                    "falsifier": falsifier,
                }
            )

    offer(
        "rename",
        base["split"],
        "固定关系结构，换用未见过的实体名，检验答案是否依赖名字。",
        "同一关系的两种换名同时答对的比例没有提高，或净解题数下降。",
    )
    offer(
        "length",
        base["truncated"],
        "把答案放在解释之前，分离截断与状态追踪错误。",
        "相同输出预算下截断未减少，或排除截断后净解题数不增。",
    )
    offer(
        "binding",
        audit["pairs"] - base["both"] - base["split"],
        "用未见过的等长关系链，交换关键一步和无关一步，区分绑定错误与表面线索。",
        "关键交换与无关交换对两版均正确率的影响无差异，或净解题数不增。",
    )
    if {"common", "early"} <= scores.keys():
        gap = scores["common"]["both"] - scores["early"]["both"]
        offer(
            "shared",
            gap,
            "固定扰动幅度，用独立样本估计共同偏移，检验题目特异信息。",
            "在未参与选题的新样本上，题目特异方向不胜共同方向和等幅随机对照。",
        )
    return audit, sorted(options, key=lambda x: (-x["affected"], x["branch"]))


def verified_post(folder: Path, pins: dict) -> tuple[dict, dict]:
    """Bind the recorded decision to its measurement and two independent receipts."""
    package = read(folder / "package-verified.json", pins["package-verified.json"])
    post = read(folder / "post-result.json", pins["post-result.json"])
    direction = post["direction"]
    require(
        package.get("measurement.json") == pins["measurement.json"]
        and package.get("post-result.json") == pins["post-result.json"]
        and direction["evidence"] == post["measurement"] == pins["measurement.json"],
        "unbound decision",
    )
    require(
        direction["agent"]
        and direction["review_agent"]
        and direction["session"]
        and direction["review_session"]
        and direction["agent"] != direction["review_agent"]
        and direction["session"] != direction["review_session"],
        "review not independent",
    )
    for key, label in (("review", "reviewLabel"), ("proposal", "leadLabel")):
        name = post[label]
        require(
            re.fullmatch(r"post-[a-z-]+", name) and not (folder / name).is_symlink(),
            "invalid reviewer path",
        )
        relative = name + "/accepted.json"
        require(post[key] == pins[relative], "review digest mismatch")
        receipt = read(folder / relative, post[key])
        prefix = "review_" if key == "review" else ""
        require(
            receipt["agent"] == direction[prefix + "agent"]
            and receipt["session"] == direction[prefix + "session"],
            "reviewer mismatch",
        )
    require(post["training"] is False and post["promote"] is False, "outside scope")
    return post, package


def plan(folder: Path, handoff: dict) -> dict:
    """Resolve the recorded parent from the return ticket and verified knowledge."""
    schedule = read(folder / "schedule.json")
    kb = read(folder / "kb-receipt.json")
    parent = handoff["roundId"]
    require(
        parent == schedule["round"] == kb["round"] and schedule["status"] == "recorded",
        "parent mismatch",
    )
    require(
        kb["retrieved"] is True
        and kb["item"] == handoff["knowledgeId"] == schedule["item"]
        and kb["item"],
        "unverified knowledge",
    )
    evidence = read(folder / "evidence_receipt.json", kb["knowledge"])
    pins = evidence["pins"]
    require(
        evidence["round"] == parent and pins["release.json"] == schedule["digest"],
        "wrong evidence",
    )
    read(folder / "release.json", schedule["digest"])
    measurement = read(folder / "measurement.json", pins["measurement.json"])
    post, package = verified_post(folder, pins)
    direction = post["direction"]
    result = {
        "parent": parent,
        "knowledge": kb["item"],
        "evidence": kb["knowledge"],
        "measurement": post["measurement"],
        "action": direction["action"],
        "autoLaunch": False,
        "training": False,
        "rental": False,
        "promote": False,
    }
    if direction["action"] == "hold":
        ruling = read(folder / "resolution.json", pins["resolution.json"])
        require(
            ruling["nextAction"] == "record_only"
            and ruling["autoLaunch"] is False
            and ruling["measurement"] == post["measurement"]
            and not post["followup"]
            and ruling["raw"] == pins["post-result.json"],
            "inconsistent hold",
        )
        require(
            ruling["reason"] == "joint_hold"
            and ruling["countsOk"] is True
            and ruling["directionOk"] is True,
            "integrity hold requires investigation",
        )
        audit, candidates = explore(measurement)
        return dict(result, audit=audit, candidates=candidates, reviewRequired=True)
    require(
        direction["action"] == "main"
        and direction["review_verdict"] == "accept"
        and direction["metric"] == "net_solved"
        and post["followup"],
        "no reviewed route",
    )
    draft = read(folder / "next-draft.json", post["followup"])
    draft_hash = post["followup"]
    if (folder / "reviewed-draft.json").exists() or "reviewed-draft.json" in package:
        draft_hash = package["reviewed-draft.json"]
        bound = read(folder / "reviewed-draft.json", draft_hash)
        require(
            bound["post"] == pins["post-result.json"]
            and bound["status"] == "draft"
            and bound["replaces"] == post["followup"],
            "unverified amendment",
        )
        draft = bound["draft"]
        require(draft["source"] == post["followup"], "wrong amendment")
        for role in ("lead", "review"):
            base = folder / ("bound-" + role)
            require(not base.is_symlink(), "indirect review")
            read(base / "accepted.json", bound["receipts"][role])
    require(
        draft["measurement"] == post["measurement"]
        and all(
            draft[key] is False
            for key in ("autoLaunch", "rental", "training", "promote")
        ),
        "invalid draft",
    )
    for key in ("title", "objective", "falsifier"):
        require(isinstance(draft[key], str) and draft[key].strip(), "incomplete draft")
    return dict(
        result,
        title=draft["title"],
        question=draft["objective"],
        falsifier=draft["falsifier"],
        draftReceipt=draft_hash,
    )
