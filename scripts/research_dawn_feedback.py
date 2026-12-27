"""Project the next human or team action from immutable Dawn evidence.

These records are advisory only. Neither a vote nor a knowledge receipt grants
permission to write the scientific ledger, promote a model, or start a job.
"""

import json
import re
from pathlib import Path

from core.research.workflow.dawn_continuation import canonical, digest, read, require
from scripts import research_dawn_depth as depth

BATCH = re.compile(r"r[0-9]+[a-z]?-[0-9]{8}")
HEX = re.compile(r"[0-9a-f]{64}")
INVALID = (KeyError, ValueError, TypeError, OSError, AttributeError, IndexError)


def _text(value):
    require(isinstance(value, str) and value.strip(), "empty evidence")
    return value.strip()


def _bound(path, pin):
    require(HEX.fullmatch(_text(pin)) and path.resolve() == path, "unsafe reference")
    return read(path, pin)


def _distinct(votes):
    require(len(votes) == 2, "incomplete review")
    for field in ("agent", "session", "turn"):
        require(
            len({_text(v[field]).casefold() for v in votes}) == 2, "shared identity"
        )


def revision_request(batch: Path):
    """Turn two verified decisions into an author checklist without re-submission."""
    held = read(batch / "hold.json")
    owner = read(batch / "owner.json")
    release = held["release"]
    manifest = _bound(batch / "release.json", release)
    child = manifest["round"]
    require(owner == {"round": child, "release": release}, "wrong proposal owner")
    plan = _bound(batch / "plan.json", manifest["files"]["plan.json"])
    require(
        plan["round"] == child and re.fullmatch("rnd_[0-9a-f]{32}", child),
        "wrong draft",
    )
    votes = held["votes"]
    _distinct(votes)
    issues = []
    for role, vote in zip(("lead", "review"), votes, strict=True):
        key = role + "-" + release[:16]
        require(
            read(batch / (key + ".json")) == vote and vote["release"] == release,
            "unbound decision",
        )
        receipt = read(batch / key / "accepted.json")
        request = _bound(batch / key / "request.json", vote["request"])
        answer = json.loads(
            _text(receipt["answer"]).removeprefix("```json").removesuffix("```").strip()
        )
        require(
            receipt["request"] == vote["request"]
            and all(vote[k] == receipt[k] for k in ("agent", "session", "turn"))
            and request["source"] == vote["session"]
            and request["agent"] == vote["agent"]
            and release in request["content"]
            and canonical(plan).decode() in request["content"]
            and all(answer[k] == vote[k] for k in ("verdict", "reason", "release"))
            and vote["verdict"] in {"accept", "hold"},
            "unverified vote",
        )
        if vote["verdict"] == "hold":
            issues.append(
                {
                    "role": role,
                    "decision": digest(canonical(vote)),
                    "reason": _text(vote["reason"]),
                }
            )
    require(issues, "no objection")
    return {
        "round": child,
        "release": release,
        "revision": manifest["revision"],
        "question": plan["question"],
        "falsifier": plan["falsifier"],
        "issues": issues,
        "action": "revise_plan",
        "requiresFreshReview": True,
        "execution": False,
    }


def held_review(root, child, revision):
    """Only consider live batches; archived decisions never block a new release."""
    matches = []
    for batch in root.iterdir():
        if not BATCH.fullmatch(batch.name) or batch.is_symlink() or not batch.is_dir():
            continue
        if not (batch / "hold.json").exists():
            continue
        try:
            owner = read(batch / "owner.json")
        except INVALID:
            continue
        if owner.get("round") == child:
            matches.append(batch)
    if not matches:
        return None, None
    conflict = {
        "state": "review_conflict",
        "child": child,
        "nextAction": "check_receipts",
    }
    if len(matches) != 1:
        return conflict, None
    batch = matches[0]
    try:
        request = revision_request(batch)
        require(
            request["round"] == child
            and request["revision"] == revision
            and not any(
                (batch / name).exists()
                for name in ("issued.json", "admission.json", "launch.json")
            ),
            "stale or issued",
        )
    except INVALID:
        return conflict, None
    action = {
        "state": "revision_required",
        "nextAction": "revise_plan",
        "child": child,
        "batch": batch.name,
        "release": request["release"],
        "issueCount": len(request["issues"]),
        "requestDigest": digest(canonical(request)),
        "execution": False,
    }
    return action, request["issues"]


def held_action(root, child, revision):
    action, _ = held_review(root, child, revision)
    return action


def _post_review(root, record, summary):
    name = record["batch"]
    require(BATCH.fullmatch(name), "invalid batch")
    batch = root / name
    science = root / "reviews" / (name.split("-")[0] + "-science")
    note_path = science / "verified-result-note.json"
    kb_path = science / "kb-result-receipt.json"
    require(
        not note_path.is_symlink() and not kb_path.is_symlink(), "indirect post receipt"
    )
    if not note_path.exists() and not kb_path.exists():
        return {"nextAction": "independent_review"}
    require(science.resolve() == science, "indirect science folder")
    note = read(note_path)
    require(note["parent"] == record["child"], "wrong parent")
    official = note["official"]
    require(official["result.json"] == record["result"], "unrelated experiment")
    for key in (
        "release.json",
        "result.json",
        "measurement.json",
        "settled.json",
        "plan.json",
        "package-verified.json",
        "questions.json",
    ):
        _bound(batch / key, official[key])
    pins = note["pins"]
    if record.get("protocol") in depth.SCORERS:
        tally = _bound(science / "recount.json", pins["recount.json"])
        require(
            tally["result"] == record["result"]
            and canonical(tally["measurement"]) == canonical(summary),
            "independent paired recount disagreement",
        )
        return _signatures(
            science,
            pins,
            note,
            kb_path,
            note_path,
            roles=("post-primary", "post-review"),
        )
    if record.get("protocol") == "natural-end":
        tally = _bound(science / "recount.json", pins["recount.json"])
        require(
            tally["result"] == record["result"]
            and tally["primary"] == summary["primary"]
            and tally["overview"]
            == {
                k: {arm: counts[arm] for arm in ("base", "on")}
                for k, counts in summary["views"].items()
            },
            "independent recount disagreement",
        )
        return _signatures(
            science,
            pins,
            note,
            kb_path,
            note_path,
            roles=("post-primary-2", "post-review-2"),
        )
    audit = _bound(science / "paired-result.json", pins["paired-result.json"])
    # The independent tally omits the optional reverse-order diagnostic.
    _paired(summary, audit, official, record)
    return _signatures(science, pins, note, kb_path, note_path)


def _paired(summary, audit, official, record):
    fields = {"both", "holder", "repeated", "first", "fake", "truncated", "gate"}
    require(set(audit["results"]) == set(summary["stats"]), "missing control")
    for arm, counts in summary["stats"].items():
        for official_row, check in zip(counts, audit["results"][arm], strict=True):
            require(
                fields <= check.keys()
                and all(
                    type(check[k]) is int and check[k] == official_row[k]
                    for k in fields
                ),
                "independent control counts differ",
            )
    paired = audit["paired"]["pending"]
    require(
        audit["source"] == record["result"]
        and audit["release"] == official["release.json"]
        and audit["controls"] is summary["controls"]
        and audit["threshold"] is summary["threshold"]
        and all(
            paired[a] == summary[b]
            for a, b in (
                ("n", "pairs"),
                ("win", "wins"),
                ("loss", "losses"),
                ("delta", "net"),
                ("p", "p"),
            )
        )
        and [paired["off"], paired["on"]]
        == [arm["both"] for arm in summary["stats"]["test"][:2]],
        "independent recount disagreement",
    )


def _signatures(science, pins, note, kb_path, note_path, *, roles=None):
    verify_post = roles is not None
    roles = roles or ("post-audit-v1", "post-disambiguation-v1")
    receipts = []
    for role in roles:
        key = role + "/accepted.json"
        receipt = _bound(science / key, pins[key])
        req = _bound(science / role / "request.json", receipt["request"])
        usage = receipt["usage"]
        require(
            req["agent"] == receipt["agent"]
            and req["source"] == receipt["session"]
            and usage["source"] == "provider_usage"
            and usage["totalTokens"] > 0
            and usage["llmModelId"] == req["model"]["modelId"],
            "unverified reviewer",
        )
        receipts.append(receipt)
    _distinct(receipts)
    decisions = [json.loads(r["answer"]) for r in receipts]
    if verify_post:
        post = _bound(science / "post-review.json", pins["post-review.json"])
        require(
            post["result"] == note["official"]["result.json"]
            and post["audit"] == pins["recount.json"],
            "wrong review subject",
        )
        for role, saved, receipt, answer in zip(
            roles, post["votes"], receipts, decisions, strict=True
        ):
            require(
                saved["receipt"] == pins[role + "/accepted.json"]
                and saved["session"] == receipt["session"]
                and saved["agent"] == receipt["agent"]
                and saved["verdict"] == answer["verdict"]
                and saved["reason"] == answer["reason"],
                "changed review",
            )
    if any(d["verdict"] != "accept" for d in decisions):
        return {"nextAction": "resolve_review", "reviewCount": 2}
    if not kb_path.exists():
        return {"nextAction": "record_knowledge", "reviewCount": 2}
    kb = read(kb_path)
    require(
        _bound(note_path, kb["knowledge"]) == note
        and re.fullmatch(r"kitem-[a-zA-Z0-9_-]+", kb["item"]),
        "knowledge receipt mismatch",
    )
    return {
        "nextAction": "record_review",
        "reviewCount": 2,
        "knowledgeId": kb["item"],
        "reviewEvidence": kb["knowledge"],
        "reviewers": [r["agent"] for r in receipts],
    }


def review_action(root, record):
    """Small status for the director. Never publish free-form model messages."""
    status = {k: record[k] for k in ("state", "child", "batch", "experiment", "result")}
    status.update(execution=False, promote=False)
    if "summary" not in record:
        return {
            **status,
            "nextAction": "independent_review",
            "verification": "package_only",
        }
    summary = record["summary"]
    try:
        if record.get("protocol") in depth.SCORERS:
            wins, losses, net = summary["primary"]
            status.update(
                operation=record["protocol"],
                pairs=16,
                wins=wins,
                losses=losses,
                net=net,
                generations=summary["generations"],
                finding="descriptive_only",
            )
            status.update(_post_review(root, record, summary))
            return status
        if record.get("protocol") == "natural-end":
            status.update(
                primary=summary["primary"],
                clusters=summary["clusters"],
                finding="descriptive_only",
            )
            status.update(_post_review(root, record, summary))
            return status
        status.update(
            pairs=summary["pairs"],
            net=summary["net"],
            controls=summary["controls"],
            threshold=summary["threshold"],
        )
        if summary["controls"] is False:
            status["finding"] = "control_failed"
            if summary["stats"]["plain"][0]["truncated"] == summary["pairs"]:
                status["finding"] = "no_natural_completion"
        elif summary["threshold"] is False:
            status["finding"] = "threshold_not_met"
        else:
            status["finding"] = "threshold_met"
        status["baselineSuccess"] = summary["stats"]["test"][0]["both"]
        status["variantSuccess"] = summary["stats"]["test"][1]["both"]
        status["baselineTruncated"] = summary["stats"]["plain"][0]["truncated"]
        status.update(_post_review(root, record, summary))
    except INVALID:
        status.update(state="review_conflict", nextAction="check_receipts")
    return status
