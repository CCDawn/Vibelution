"""Read-only verification of issued packages and signed research results."""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from core.research.workflow.dawn_continuation import digest, read, require
from core.web.services.research_ledger_service import (
    ResearchLedgerService,
    _dump_canonical,
    _experiment_snapshot,
)
from scripts import dawn_interrupt_probe as probe
from scripts import research_dawn_depth as depth
from scripts import research_dawn_feedback as feedback

ROUND = re.compile(r"rnd_[0-9a-f]{32}")


def _ledger(team):
    db = team / "ledger.sqlite3"
    require(db.is_file() and db.resolve() == db, "no local ledger")
    return ResearchLedgerService(db)


def _delivery(root, team, child, exp, *, training):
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
        feedback.BATCH.fullmatch(name.removesuffix("-live") if training else name)
        and sep
        and tail == "result.json",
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
    package = read(batch / "package-verified.json")
    if training:
        require(
            "measurement.json" not in hashes and not specialized,
            "invalid training package",
        )
        hashes["measurement.json"] = package["measurement.json"]
    require(
        {"plan.json", "questions.json"} <= release["files"].keys()
        and not {"release.json", "result.json"}.intersection(release["files"])
        and all(re.fullmatch(r"[a-z][a-z0-9_-]*[.]json", k) for k in hashes)
        and package == hashes
        and index["locations"] == {eid + "/" + k: name + "/" + k for k in hashes},
        "wrong artifacts",
    )
    pub = read(public)
    [part] = pub["experiments"]
    require(
        pub["teamId"] == "dawn"
        and pub["roundId"] == child
        and part["experimentId"] == eid
        and part["mode"] == ("training" if training else "evaluation")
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
        and contract["training"] is training
        and spec["training"] is training
        and all(
            contract[k] is False and spec[k] is False for k in ("rental", "promote")
        ),
        "wrong evaluation" if not training else "wrong training receipt",
    )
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
    return batch, hashes, release, marker


def _package(root, team, child, exp):
    batch, hashes, release, marker = _delivery(root, team, child, exp, training=False)
    name, eid, spec = batch.name, exp["experimentId"], exp["spec"]
    record = {
        "state": "awaiting_review",
        "child": child,
        "batch": name,
        "experiment": eid,
        "result": hashes["result.json"],
    }
    if spec["operation"] != "interrupt-resume-flag":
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
            result = read(batch / "result.json", hashes["result.json"])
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
        == {"record": marker, "result": hashes["result.json"], "summary": summary},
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


def _require_signed_decision(exp, parent, *, rejected=False):
    require(
        exp["teamId"] == "dawn"
        and exp["roundId"] == parent
        and exp["status"] == exp["decision"] == ("rejected" if rejected else "accepted")
        and exp["reviewVerdict"] == ("rejected" if rejected else "passed")
        and exp["reviewedRole"] == "independent_reviewer"
        and exp["decidedRole"] == "research_lead"
        and exp["executedRole"] == "executor"
        and len({exp["reviewedBy"], exp["decidedBy"], exp["executedBy"]}) == 3,
        "unsigned experiment",
    )


def _signed_retry(root, team, ledger, handoff):
    """Only recognize an existing successor. Never choose or create one from retries."""
    from scripts.research_dawn_continuation import parent_project

    parent = handoff["roundId"]
    rid = {"team_id": "dawn", "round_id": parent}
    attempts = ledger.list_experiments(**rid)
    accepted = [e for e in attempts if e["status"] == "accepted"]
    if len(attempts) < 2 or len(accepted) != 1:
        return False
    exp = accepted[0]
    spec = exp["spec"]
    if not all(
        e["decision"] == e["status"] in {"accepted", "rejected"}
        and digest(_dump_canonical(e["spec"]).encode()) == e["specDigest"]
        and e["spec"]["operation"] == spec["operation"]
        and e["spec"]["parent"] == spec["parent"]
        and all(e["spec"].get(k) is False for k in ("training", "rental", "promote"))
        for e in attempts
    ):
        return False
    _require_signed_decision(exp, parent)
    parent_project(
        team / "ledger.sqlite3", parent, created_child=handoff["nextRoundId"]
    )
    batch, hashes, _, _ = _delivery(root, team, parent, exp, training=False)
    _signed_evaluation(batch, hashes, handoff, exp)
    require(ledger.list_experiments(**rid) == attempts, "retry changed")
    return True


def _signed_evaluation(batch, hashes, handoff, exp, *, readout=False):
    parent = handoff["roundId"]
    kb = read(batch / "kb-receipt.json")
    evidence = read(batch / "evidence_receipt.json")
    proof = feedback._bound(batch / "signoff.json", evidence["signoff"])
    audit = feedback._bound(batch / "acceptance.json", kb["audit"])
    require(
        kb["item"] == handoff["knowledgeId"]
        and kb["round"]
        == proof["round"]
        == evidence["round"]
        == audit["round"]
        == parent
        and proof["experiment"] == exp["experimentId"]
        and proof["baseUpdated"] is False
        and proof["modelsUpdated"] is readout
        and proof["promote"] is evidence["promote"] is audit["promote"] is False
        and proof["pins"] == evidence["pins"]
        and proof["pins"]["acceptance.json"] == kb["audit"]
        and kb["audit"] in exp["reviewSummary"]
        and all(
            proof["pins"][k + ".json"] == hashes[k + ".json"] == audit[k]
            for k in ("release", "result")
        ),
        "inconsistent evaluation handoff",
    )
    return proof, audit, evidence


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
        proposal = recorded_proposal(root, team, handoff, state)
        if proposal is None and not _signed_retry(root, team, ledger, handoff):
            return None
    else:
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
        and target["objective"].startswith("承接 " + handoff["knowledgeId"] + "。"),
        "unrelated successor",
    )
    if target["status"] != "draft" or ledger.list_experiments(**rid):
        return None
    held = feedback.held_action(root, child, state["revision"])
    if held:
        return held
    if record is None:
        from scripts.research_dawn_loop import review_handoff

        reviewed = review_handoff(root, team, child)
        if reviewed:
            return {"parent": parent, "knowledgeId": handoff["knowledgeId"], **reviewed}
    return {
        "state": "waiting_review",
        "parent": parent,
        "child": child,
        "nextAction": "review_plan",
        "knowledgeId": handoff["knowledgeId"],
        "execution": False,
    }


def _result_votes(batch, audit):
    identities = []
    subjects = set()
    for role, pin in zip(("lead", "peer"), audit["review"], strict=True):
        vote = feedback._bound(batch / f"post-{role}.json", pin)
        identity, answer = vote["identity"], vote["answer"]
        identities.append(identity)
        subjects.add(answer["subject"])
        require(
            answer["verdict"] == "accept"
            and answer["result"] == audit["result"]
            and feedback.HEX.fullmatch(answer["subject"])
            and identity["agent"] == read(batch / f"{role}.json")["identity"]["agent"],
            "wrong result review",
        )
        # An abandoned request may coexist with the accepted review. Match by hash.
        for path in batch.glob(f"ds-post-{role}-*/accepted.json"):
            require(path.resolve() == path, "indirect review")
            saved = read(path)
            if saved["request"] != identity["request"]:
                continue
            request = feedback._bound(path.parent / "request.json", identity["request"])
            usage = saved["usage"]
            require(
                all(saved[k] == identity[k] for k in ("session", "turn", "agent"))
                and request["agent"] == identity["agent"]
                and request["source"] == identity["session"]
                and answer["subject"] in request["content"]
                and answer["result"] in request["content"]
                and json.loads(
                    feedback._text(saved["answer"])
                    .removeprefix("```json")
                    .removesuffix("```")
                )
                == answer
                and usage["source"] == "provider_usage"
                and type(usage["totalTokens"]) is int
                and usage["totalTokens"] > 0
                and usage["llmModelId"] == feedback._text(vote["model"]),
                "invalid review delivery",
            )
            break
        else:
            raise ValueError("missing result review")
    feedback._distinct(identities)
    require(len(subjects) == 1, "different review subjects")


def _verify_slot_repair(batch, hashes, result, rejected, remote, protocol):
    """Bind the reused lane to the original rejected run and the signed repair."""
    evidence = read(batch / "evidence.json", hashes["evidence.json"])
    control = feedback._bound(
        batch / "control.json", evidence["sources"]["control.json"]
    )
    spec = rejected["spec"]
    require(
        control["experiment"] == rejected["experimentId"]
        and control["release"] == spec["release"]
        and feedback.HEX.fullmatch(control["failed"])
        and rejected["reviewSummary"].endswith(control["failed"]),
        "wrong failed experiment",
    )
    matches = [
        p
        for p in batch.parent.glob("r*/failed-slots.json")
        if feedback.BATCH.fullmatch(p.parent.name)
        and p.resolve() == p
        and p.stat().st_size <= 1024 * 1024
        and digest(p.read_bytes()) == control["failed"]
    ]
    require(len(matches) == 1, "missing or ambiguous rejection")
    original = matches[0].parent
    failure = read(matches[0], control["failed"])
    release = feedback._bound(original / "release.json", spec["release"])
    lanes = failure["snapshot"]["lanes"]
    launch = read(batch / "launch.json", result["sources"]["launch.json"])
    require(
        original != batch
        and failure["release"] == spec["release"]
        and release["round"] == result["round"]
        and release["source"] == spec["source"]
        and release["operation"] == spec["operation"]
        and all(
            release["files"][k] == hashes[k] for k in ("questions.json", "weights.json")
        )
        and protocol["runLanes"] == [0]
        and launch["release"] == result["release"]
        and launch["reused"] == remote["reused"] == [1]
        and len(lanes) == len(launch["receipts"]) == 2
        and type(lanes[0]["exit"]) is int
        and lanes[0]["exit"] != 0
        and lanes[1] == remote["lanes"][1]
        and control["receipt"] == lanes[1]["ack"] == launch["receipts"][1]
        and launch["receipts"][0] == remote["lanes"][0]["ack"]
        and protocol["reuseControl"]
        == control["reused"]
        == result["sources"]["eval1-raw.json"],
        "unverified reused control",
    )


def _verify_readout(batch, hashes, result, pins, review, rejected=None):
    """One fit per fresh lane, with no base update or execution authority."""
    from scripts.research_dawn_draft import validate_reviews

    sources = result["sources"]
    feedback._bound(batch / "package-verified.json", pins["package-verified.json"])
    require(
        result["baseUpdated"] is False
        and result["updates"] == (1 if rejected else 2)
        and {"eval0-raw.json", "eval1-raw.json", "remote-check.json", "admission.json"}
        <= sources.keys()
        and read(batch / "measurement.json", hashes["measurement.json"])
        == result["measurement"],
        "invalid readout measurement",
    )
    admission = feedback._bound(batch / "admission.json", sources["admission.json"])
    votes = []
    for role, prefix in (("lead", ""), ("peer", "review_")):
        name = role + ".json"
        vote = feedback._bound(batch / name, sources[name])
        identity = vote["identity"]
        require(
            all(identity[k] == admission[prefix + k] for k in ("agent", "session")),
            "wrong release reviewers",
        )
        votes.append({**vote["answer"], **identity})
    validate_reviews(*votes, result["release"])
    questions = read(batch / "questions.json", hashes["questions.json"])
    protocol = read(batch / "protocol.json", hashes["protocol.json"])
    programs = protocol["sha"]
    remote = feedback._bound(batch / "remote-check.json", sources["remote-check.json"])
    lanes = remote["lanes"]
    if rejected:
        _verify_slot_repair(batch, hashes, result, rejected, remote, protocol)
    require(
        admission["round"] == result["round"]
        and admission["release"] == result["release"]
        and admission["review"] == review
        and admission["verdict"] == "accept"
        and len(lanes) == len(programs) == 2
        and questions["train"]
        and questions["holdout"],
        "wrong readout admission",
    )
    for gpu, lane in enumerate(lanes):
        pin = sources[f"eval{gpu}-raw.json"]
        raw = feedback._bound(batch / f"eval{gpu}-raw.json", pin)
        require(
            lane["exit"] == 0
            and lane["sha"] == pin
            and lane["ack"]["sha"] == lane["source"] == raw["source"] == programs[gpu]
            and raw["round"] == result["round"]
            and raw["gpu"] == gpu
            and raw["weights"] == result["weights"]["common"]["weights"]
            and type(raw["updates"]) is int
            and raw["updates"] == 1
            and raw["policy"]["episodes"] == len(questions["train"])
            and raw["policy"]["rows"]
            == sum(len(x["actions"]) for x in questions["train"])
            and [(x["i"], x["user"]) for x in raw["rows"]]
            == list(enumerate(x["text"] for x in questions["holdout"])),
            "inconsistent readout lane",
        )


def _evaluation_proposal(root, team, handoff, state, exp, *, readout, rejected=None):
    batch, hashes, release, marker = _delivery(
        root, team, handoff["roundId"], exp, training=readout
    )
    proof, audit, evidence = _signed_evaluation(
        batch, hashes, handoff, exp, readout=readout
    )
    seal = hashes["result.json"]
    result = read(batch / "result.json", seal)
    stats = feedback._bound(batch / "stats.json", proof["pins"]["stats.json"])
    require(
        evidence["review"] == proof["pins"]["acceptance.json"]
        and proof["summary"] == evidence["summary"] == audit["text"]
        and release["source"] == hashes["program.json"]
        and result["round"] == handoff["roundId"]
        and result["release"] == hashes["release.json"]
        and result["training"] is readout
        and result["promote"] is stats["promote"] is False
        and type(result["updates"]) is int
        and result["measurement"] == stats
        and {"lead.json", "peer.json", "stats.json"} <= result["sources"].keys()
        and read(batch / "completed.json")
        == {"record": marker, "result": seal, "summary": result["measurement"]},
        "unbound evaluation result",
    )
    for name, pin in result["sources"].items():
        path = batch / name
        require(
            re.fullmatch(r"[a-z][a-z0-9_-]*[.](json|py)", name)
            and proof["pins"][name] == pin
            and path.is_file()
            and not path.is_symlink()
            and path.stat().st_size <= 16 * 1024 * 1024
            and digest(path.read_bytes()) == pin,
            "changed evaluation input",
        )
    if readout:
        _verify_readout(
            batch, hashes, result, proof["pins"], exp["spec"]["review"], rejected
        )
    else:
        require(
            result["updates"] == 0
            and stats["training"] is False
            and type(stats["updates"]) is int
            and stats["updates"] == 0,
            "not frozen",
        )
    _result_votes(batch, audit)
    _check_return(root, batch, seal, marker, state)
    return _planning_draft(
        batch.name.split("-")[0],
        handoff["roundId"],
        handoff["knowledgeId"],
        audit["text"],
    )


def recorded_proposal(root, team, handoff, state):
    """Derive a planning draft from a signed result, never an execution spec."""
    parent = handoff["roundId"]
    require(ROUND.fullmatch(parent), "invalid recorded round")
    index = root / "dawn-p0/package-locations" / (parent + ".json")
    if not index.is_file():
        return None
    db = team / "ledger.sqlite3"
    require(db.resolve() == db, "indirect ledger")
    # Avoid initializing a ledger or taking a write transaction for preview.
    with closing(
        sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.25)
    ) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM experiment_specs WHERE team_id='dawn' AND round_id=? ORDER BY proposed_at LIMIT 3",
            (parent,),
        ).fetchall()
    if not rows or len(rows) > 2:
        return None
    exp = _experiment_snapshot(rows[-1])
    spec = exp["spec"]
    rejected = None
    if len(rows) == 2:
        if spec.get("operation") != "dawn-idle-slot-repair":
            return None
        rejected = _experiment_snapshot(rows[0])
        _require_signed_decision(rejected, parent, rejected=True)
        old = rejected["spec"]
        require(
            old["operation"] == "dawn-idle-slot-policy"
            and old["parent"] == spec["parent"]
            and old["training"] is spec["training"] is True
            and old["rental"] is old["promote"] is False
            and rejected["decidedAt"] < exp["proposedAt"]
            and digest(rows[0]["spec_json"].encode()) == rejected["specDigest"],
            "invalid repair sequence",
        )
    elif spec.get("operation") == "dawn-idle-slot-repair":
        return None
    frozen = spec.get("training") is False and str(spec.get("operation")).startswith(
        "dawn-frozen-"
    )
    if not frozen and spec.get("training") is not True:
        return None
    require(
        handoff["teamId"] == "dawn"
        and handoff["completedLanes"] == handoff["totalLanes"] == 1
        and state["mode"] == "auto"
        and state["active"] is None
        and digest(rows[-1]["spec_json"].encode()) == exp["specDigest"],
        "invalid recorded handoff",
    )
    _require_signed_decision(exp, parent)
    readout = rejected is not None or (
        spec.get("operation") == "dawn-idle-policy" and spec.get("training") is True
    )
    if frozen or readout:
        return _evaluation_proposal(
            root, team, handoff, state, exp, readout=readout, rejected=rejected
        )
    batch, hashes, release, marker = _delivery(root, team, parent, exp, training=True)
    seal = hashes["result.json"]
    require(release["source"] == hashes["program.json"], "wrong training code")
    _check_return(root, batch, seal, marker, state)
    label = batch.name.split("-")[0]
    if spec["operation"] == "dawn-ctm-autonomy":
        from scripts.research_dawn_astra import verified_ctm

        summary = verified_ctm(batch, hashes, exp, handoff)
        if "scope-direction.json" in read(batch / "result.json", seal)["sources"]:
            return _directed_draft(batch, label, handoff, seal, state)
        return _planning_draft(label, parent, handoff["knowledgeId"], summary)
    science = root / "reviews" / (label + "-science")
    note_path = science / "verified-result-note.json"
    kb_path = science / "kb-result-receipt.json"
    kb = read(batch / "kb-receipt.json")
    evidence = read(batch / "evidence_receipt.json")
    audit = evidence["review"]
    require(
        feedback.HEX.fullmatch(audit)
        and audit in exp["reviewSummary"]
        and science.resolve() == science
        and kb["audit"] == audit
        and kb["source"] == read(kb_path)["source"]
        and kb["round"] == evidence["round"] == parent
        and kb["item"] == handoff["knowledgeId"],
        "unbound knowledge",
    )
    note = read(note_path, audit)
    pins = note["pins"]
    official = note["official"]
    proof = feedback._bound(batch / "signoff.json", evidence["signoff"])
    require(
        note["parent"] == proof["round"] == parent
        and proof["experiment"] == exp["experimentId"]
        and proof["baseUpdated"] is proof["promote"] is evidence["promote"] is False
        and proof["pins"] == official == evidence["pins"]
        and proof["summary"] == evidence["summary"] == note["content"]
        and proof["technicalReview"]
        == feedback._bound(science / "post-review.json", pins["post-review.json"]),
        "invalid training signoff",
    )
    for key in (
        "result.json",
        "plan.json",
        "measurement.json",
        "questions.json",
        "release.json",
    ):
        require(official[key] == hashes[key], "changed signed package")
    for key in ("package-verified.json", "settled.json"):
        feedback._bound(batch / key, official[key])
    tally = feedback._bound(science / "recount.json", pins["recount.json"])
    result = read(batch / "result.json", seal)
    cards = read(batch / "measurement.json", hashes["measurement.json"])["cards"]
    require(
        tally["result"] == seal
        and result["round"] == parent
        and result["release"] == hashes["release.json"]
        and result["measurement"] == cards
        and tally["measurement"]["updates"] == result["updates"]
        and read(batch / "completed.json")
        == {"record": marker, "result": seal, "summary": cards},
        "unbound recount",
    )
    verified = feedback._signatures(
        science, pins, note, kb_path, note_path, roles=("post-primary", "post-review")
    )
    require(
        verified["nextAction"] == "record_review"
        and verified["reviewEvidence"] == audit
        and verified["knowledgeId"] == kb["item"],
        "unconfirmed result",
    )
    return _planning_draft(label, parent, kb["item"], note["content"])


def _check_return(root, batch, seal, marker, state):
    require(
        type(marker["revision"]) is int
        and marker["revision"] + 2 == state["revision"]
        and not (root / "dispatch/loop" / ("hold-" + seal + ".json")).exists()
        and not (batch / "hold.json").exists(),
        "superseded or held return",
    )


def _planning_draft(label, parent, knowledge, content):
    # Quote the signed limits/recommendations as data. A future plan still needs review.
    context = feedback._text(content)
    if len(context) > 380:
        tail = context[-380:]
        context = tail.partition("。")[2].strip() or "…" + tail
    return {
        "parent": parent,
        "knowledge": knowledge,
        "title": f"Dawn · {label} 后续验证",
        "question": "从已签收结论中选取尚未证实的判断，设计能区分不同解释的新对照。上轮记录摘录：「"
        + context
        + "」",
        "falsifier": "未增加可区分的新证据、重复原实验或对照无法排除替代解释时，退回改案。",
    }

def _directed_draft(batch, label, handoff, seal, state):
    """Turn two independent, current recommendations into a planning-only handoff."""
    from scripts.research_dawn_astra import direction

    record = read(batch / "next-action.json")
    require(record["autoLaunch"] is False and record["parent"] == handoff["roundId"]
            and record["result"] == seal and record["revision"] == state["revision"],
            "stale direction")
    review = read(batch / "next-direction.json", record["review"])
    votes = review["votes"]
    facts = review["facts"]
    require(facts["result"] == seal and facts["item"] == handoff["knowledgeId"],
            "unrelated direction evidence")
    action = direction(state, facts, votes)
    if action in ("stop", "hold"):
        return None
    steps = [v["review"]["next_step"] for v in votes]
    require(review["action"] == action == record["action"] and steps == record["options"],
            "direction changed")
    kind = {"diagnose": "机制诊断", "experiment": "实验验证",
            "architecture": "结构调整", "search": "补查资料"}[action]
    return {
        "parent": handoff["roundId"], "knowledge": handoff["knowledgeId"],
        "title": f"Dawn · {label} 后续{kind}",
        "question": f"双助理建议{kind}。负责人提议「{steps[0]}」。Launcher 提议「{steps[1]}」。",
        "falsifier": "不能同时满足两份审查中的条件，或无新增证据及可改变的决策，停止执行并重新审查。",
    }
