"""Read-only binding of an issued frozen evaluation to a current ledger round."""

import re
from pathlib import Path

from core.research.workflow.dawn_continuation import digest, read, require
from core.web.services.research_ledger_service import ResearchLedgerService
from scripts import dawn_interrupt_probe as probe
from scripts import research_dawn_depth as depth
from scripts import research_dawn_feedback as feedback

ROUND = re.compile(r"rnd_[0-9a-f]{32}")


def _ledger(team):
    db = team / "ledger.sqlite3"
    require(db.is_file() and db.resolve() == db, "no local ledger")
    return ResearchLedgerService(db)


def _package(root, team, child, exp):
    eid = exp["experimentId"]
    spec = exp["spec"]
    filename = child + ".json"
    private = root / "dawn-p0/package-locations" / filename
    public = team / "iteration-packages" / filename
    require(
        private.resolve() == private and public.resolve() == public, "indirect package"
    )
    index = read(private)
    location = index["locations"][eid + "/result.json"]
    name, sep, tail = location.partition("/")
    require(
        feedback.BATCH.fullmatch(name) and sep and tail == "result.json",
        "invalid result location",
    )
    batch = root / name
    require(batch.resolve() == batch, "indirect batch")
    specialized = spec["operation"] == "interrupt-resume-flag"
    settled = read(batch / "settled.json")
    require(
        settled == {"child": child, "state": "review_ready", "result": index["seal"]},
        "foreign seal",
    )
    marker = read(batch / "issued.json")
    release = read(batch / "release.json", spec["release"])
    require(
        marker
        == {
            "batch": name,
            "child": child,
            "release": spec["release"],
            "experiment": eid,
            "revision": release["revision"],
            "source": spec["source"],
            "specDigest": exp["specDigest"],
        }
        and release["round"] == child
        and release["source"] == spec["source"]
        and feedback.HEX.fullmatch(spec["release"])
        and feedback.HEX.fullmatch(spec["source"]),
        "issue mismatch",
    )
    hashes = {
        "release.json": spec["release"],
        "result.json": index["seal"],
        **release["files"],
    }
    require(
        {"plan.json", "questions.json"} <= release["files"].keys()
        and not {"release.json", "result.json"}.intersection(release["files"])
        and all(re.fullmatch(r"[a-z][a-z0-9_-]*[.]json", k) for k in hashes)
        and read(batch / "package-verified.json") == hashes
        and index["locations"] == {eid + "/" + k: name + "/" + k for k in hashes},
        "wrong artifacts",
    )
    pub = read(public)
    [part] = pub["experiments"]
    require(
        pub["teamId"] == "dawn"
        and pub["roundId"] == child
        and part["experimentId"] == eid
        and part["mode"] == "evaluation"
        and len(part["entries"]) == len(hashes)
        and {e["name"]: e["sha256"] for e in part["entries"]} == hashes,
        "public index mismatch",
    )
    for k, pin in hashes.items():
        require(
            feedback.HEX.fullmatch(pin) and not (batch / k).is_symlink(),
            "invalid hash or path",
        )
    plan = read(batch / "plan.json", hashes["plan.json"])
    contract = plan if specialized else release
    require(
        contract["round"] == child
        and contract["operation"] == spec["operation"]
        and plan["parent"] == spec["parent"]
        and all(
            contract[k] is False and spec[k] is False
            for k in ("training", "rental", "promote")
        ),
        "wrong evaluation",
    )
    record = {
        "state": "awaiting_review",
        "child": child,
        "batch": name,
        "experiment": eid,
        "result": index["seal"],
    }
    if not specialized:
        # Bind the delivered bytes, but never apply the interrupt score to a new protocol.
        for key, pin in hashes.items():
            path = batch / key
            require(
                path.is_file()
                and path.stat().st_size <= 16 * 1024 * 1024
                and digest(path.read_bytes()) == pin,
                "changed package",
            )
        if spec["operation"] in depth.SCORERS:
            parent_batch = None
            if spec["operation"] == depth.ORDER:
                parent = spec["parent"]
                require(
                    parent != child and ROUND.fullmatch(parent), "wrong predecessor"
                )
                [prior] = _ledger(team).list_experiments(
                    team_id="dawn", round_id=parent
                )
                require(
                    prior["status"] == "accepted"
                    and prior["spec"]["operation"] == depth.DEPTH,
                    "unreviewed baseline",
                )
                before = _package(root, team, parent, prior)
                require(
                    read(batch / "references.json", hashes["references.json"])["origin"]
                    == before["result"],
                    "wrong parent result",
                )
                parent_batch = root / before["batch"]
            summary = depth.verified(batch, hashes, spec, child, parent_batch)
            return {**record, "protocol": spec["operation"], "summary": summary}
        if (
            spec["operation"] == "natural-end"
            and {"program.json", "references.json", "protocol.json"} <= hashes.keys()
        ):
            result = read(batch / "result.json", index["seal"])
            cases = read(batch / "questions.json", hashes["questions.json"])["cases"]
            summary = natural_end(result, cases, child, spec["release"])
            require(summary == read(batch / "measurement.json"), "changed measurement")
            return {**record, "protocol": "natural-end", "summary": summary}
        return record
    require(
        read(batch / "owner.json") == {"round": child, "release": spec["release"]}
        and set(release["files"]) == {"plan.json", "questions.json"},
        "unexpected draft owner",
    )
    result = read(batch / "result.json", hashes["result.json"])
    require(
        result["round"] == child
        and result["source"] == spec["source"]
        and result["updates"] == 0
        and result["unchanged"] == 115
        and result["weights"] == probe.WEIGHTS
        and release["scorer"] == digest(Path(probe.__file__).read_bytes()),
        "incompatible result",
    )
    cases = read(batch / "questions.json", hashes["questions.json"])["cases"]
    summary = probe.score(result, cases)
    require(
        result["measurement"] == summary == read(batch / "measurement.json")
        and read(batch / "completed.json")
        == {"record": marker, "result": index["seal"], "summary": summary},
        "recount failed",
    )
    return {**record, "summary": summary}


def natural_end(result, cases, child, release):
    """Recount late EOS on the original trajectory, without extrapolating ability."""
    summary = result["measurement"]
    rows = result["rows"]
    require(
        result["round"] == child
        and result["release"] == release
        and result["updates"] == 0
        and len(cases) == len(rows) == summary["clusters"] == 12
        and summary["generations"] == 108
        and summary["controls"] == 36
        and {r["id"] for r in rows} == {c["id"] for c in cases}
        and len({r["id"] for r in rows}) == 12,
        "wrong evaluation sample",
    )
    views = {"plain", "tag", "neutral"}
    require(
        set(summary["views"]) == views and all(set(r["data"]) == views for r in rows),
        "incomplete views",
    )
    for name in views:
        records = [r["data"][name] for r in rows]
        require(
            all(
                set(r) == {"off", "base", "on"} and r["base"] == r["off"]
                for r in records
            ),
            "failed zero control",
        )
        for arm in ("on", "off", "base"):
            scores = summary["views"][name][arm]
            tokens = [r[arm] for r in records]
            require(
                all(
                    0 < t["tokens"] == len(t["ids"]) <= 256
                    and (
                        t["stop"] == "eos"
                        or (t["stop"] == "limit" and t["tokens"] == 256)
                    )
                    for t in tokens
                ),
                "invalid stop",
            )
            for n in (64, 128, 256):
                require(
                    scores[f"eos{n}"]
                    == sum(t["stop"] == "eos" and t["tokens"] <= n for t in tokens),
                    "wrong EOS count",
                )
            require(
                scores["late"] == scores["eos256"] - scores["eos64"]
                and scores["limit"] == 12 - scores["eos256"],
                "wrong stop count",
            )
    require(
        summary["primary"] == summary["views"]["plain"]["on"]["late"], "wrong primary"
    )
    return summary


def _current(root, team, ledger, child, status):
    require(ROUND.fullmatch(child), "invalid round")
    rid = {"team_id": "dawn", "round_id": child}
    items = ledger.list_experiments(**rid)
    if not any(x["spec"].get("operation") == "interrupt-resume-flag" for x in items):
        if len(items) != 1 or (
            status != "awaiting_review"
            and not (
                status == "accepted"
                and items[0]["spec"].get("operation") in {"natural-end", *depth.SCORERS}
            )
        ):
            return None
        spec = items[0]["spec"]
        if not spec.get("operation") or not all(
            spec.get(k) is False for k in ("training", "promote", "rental")
        ):
            return None
        if not (root / "dawn-p0/package-locations" / (child + ".json")).is_file():
            return None
    [exp] = items
    require(
        exp["roundId"] == child
        and exp["teamId"] == "dawn"
        and exp["executedBy"]
        and (
            exp["spec"]["operation"] != "interrupt-resume-flag"
            or exp["executedBy"] == "dawn-interrupt-frozen"
        )
        and exp["status"] == status,
        "unexpected ledger state",
    )
    record = _package(root, team, child, exp)
    require(ledger.list_experiments(**rid) == items, "experiment changed")
    return record


def pending(root, team, handoff, state):
    if (
        state["mode"] != "auto"
        or state["active"]
        or handoff["stage"] != "review_ready"
        or handoff["teamId"] != "dawn"
    ):
        return None
    if (
        handoff.get("nextRoundId")
        or handoff.get("completedLanes") != 1
        or handoff.get("totalLanes") != 1
    ):
        return None
    return _current(root, team, _ledger(team), handoff["roundId"], "awaiting_review")


def successor(root, team, handoff, state):
    """Recognize team-managed successors without impersonating their controller."""
    if handoff["stage"] != "drafted" or state["mode"] != "auto" or state["active"]:
        return None
    parent, child = handoff["roundId"], handoff["nextRoundId"]
    if not ROUND.fullmatch(child) or child == parent or not handoff.get("knowledgeId"):
        return None
    if (
        not ROUND.fullmatch(parent)
        or not (root / "dawn-p0/package-locations" / (parent + ".json")).is_file()
    ):
        return None
    ledger = _ledger(team)
    record = _current(root, team, ledger, parent, "accepted")
    if record is None:
        return None
    progress = feedback.review_action(root, record)
    require(
        progress["nextAction"] == "record_review"
        and progress["knowledgeId"] == handoff["knowledgeId"],
        "knowledge chain changed",
    )
    source = ledger.get_round(team_id="dawn", round_id=parent)
    rid = {"team_id": "dawn", "round_id": child}
    target = ledger.get_round(**rid)
    require(
        source["status"] == "completed"
        and target["projectId"] == source["projectId"]
        and target["createdBy"] == "dawn-continuation"
        and target["createdRole"] == "research_lead"
        and target["objective"].startswith("承接 " + progress["knowledgeId"] + "。"),
        "unrelated successor",
    )
    if target["status"] != "draft" or ledger.list_experiments(**rid):
        return None
    held = feedback.held_action(root, child, state["revision"])
    return held or {
        "state": "waiting_review",
        "parent": parent,
        "child": child,
        "nextAction": "review_plan",
        "knowledgeId": progress["knowledgeId"],
        "execution": False,
    }
