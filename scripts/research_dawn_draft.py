"""Timer-driven, pinned frozen experiments from independently signed Dawn drafts."""

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.research.workflow.dawn_continuation import canonical, digest, read, require
from scripts import dawn_interrupt_probe as probe
from scripts import research_dawn_binding as binding
from scripts import research_dawn_continuation as cycle

EXECUTOR = cycle.Actor("dawn-interrupt-frozen", cycle.Role.EXECUTOR)
OPERATION = "interrupt-resume-flag"
NAME = "eval1"


def validate_reviews(lead, reviewer, release):
    require(
        isinstance(release, str) and re.fullmatch("[a-f0-9]{64}", release),
        "invalid release",
    )
    for vote in (lead, reviewer):
        require(
            isinstance(vote, dict)
            and vote.get("verdict") == "accept"
            and vote.get("release") == release,
            "release not accepted",
        )
        for key in ("agent", "session", "reason"):
            require(
                isinstance(vote.get(key), str) and vote[key].strip(),
                "missing review field",
            )
    for key in ("agent", "session"):
        require(
            lead[key].strip().casefold() != reviewer[key].strip().casefold(),
            "shared reviewer",
        )


def verify_file(path, pin):
    require(
        not path.is_symlink()
        and path.resolve() == path
        and digest(path.read_bytes()) == pin,
        "adapter drift",
    )


def transport(folder, recipe):
    path = folder / "joint_remote.py"
    link = folder.parent / "r201u-20261226/transport.py"
    verify_file(path, recipe["remote"])
    verify_file(link, recipe["transport"])
    spec = importlib.util.spec_from_file_location("frozen_transfer", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    require(Path(module.dm.__file__).resolve() == link, "wrong transport")
    module.target = module.target.parent / ("diagnostic-" + recipe["batch"])
    return module


def remote_check(remote, collecting=False):
    # All paths are derived from the installed adapter and a restricted batch ID.
    query = f"""from pathlib import Path
import socket,subprocess
assert socket.gethostname()=='vrmm-System-Product-Name'
p=Path({str(remote.target)!r})
assert p.resolve()==p
if {collecting!r}:
 print('done' if (p/'eval1/exit').is_file() else 'pending')
else:
 assert not p.exists()
 usage=subprocess.check_output(['nvidia-smi','-i','1','--query-gpu=memory.used,utilization.gpu','--format=csv,noheader,nounits'],text=True)
 mb,busy=map(int,usage.split(','))
 print('idle' if mb<256 and busy==0 else 'busy')
"""
    result = subprocess.run(
        remote.dm.remote_argv(remote.dm.CONNECTION, "python3 -B -"),
        input=query.encode(),
        capture_output=True,
        check=False,
        timeout=25,
    )
    require(result.returncode == 0, "worker unavailable or destination occupied")
    return result.stdout.decode().strip()


def design(proposal, recipe, pin, source, cases):
    name = recipe["batch"].split("-")[0]
    require(
        proposal["title"] == name + " · " + OPERATION
        and proposal["action"] == "main"
        and all(
            proposal[k] is False
            for k in ("training", "promote", "rental", "autoLaunch")
        ),
        "unregistered design or permission",
    )
    plan = {
        "operation": OPERATION,
        "question": proposal["question"],
        "falsifier": proposal["falsifier"],
        "method": probe.DESIGN,
        "weights": probe.WEIGHTS,
        "training": False,
        "rental": False,
        "promote": False,
        "parent": proposal["parent"],
        "round": recipe["child"],
        "evidence": proposal["evidence"],
    }
    files = {"plan.json": plan, "questions.json": {"cases": cases}}
    require(
        digest(canonical(files["questions.json"]))
        == "692cf487bcc15aac208c4fe855a44c0f28b5d9ce464f1674ba82f927ca1f211c",
        "changed preregistered sample",
    )
    manifest = {
        "round": recipe["child"],
        "revision": recipe["revision"],
        "recipe": pin,
        "proposal": digest(canonical(proposal)),
        "source": digest(source.encode()),
        "scorer": digest(Path(probe.__file__).read_bytes()),
        "coordinator": digest(Path(__file__).read_bytes()),
        "files": {k: digest(canonical(v)) for k, v in files.items()},
    }
    return files, manifest


def review_delivery(batch, pins):
    """Verify the installed transport and bind replies to their session and request."""
    delivery_path = batch.parent / "dawn-p0/sessions/delivery.py"
    verify_file(delivery_path, pins["delivery"])
    adapter, bridge = cycle.installed_review(batch, pins["adapter"])
    import delivery

    require(
        Path(delivery.__file__).resolve() == delivery_path and bridge.u == batch,
        "misrouted session",
    )

    def receive(key, agent, prompt):
        require((batch / key).resolve() == batch / key, "indirect request")
        reply = delivery.receive(key, agent, prompt)
        sid = reply["session"]
        live = delivery.accept_detail(
            bridge.api("/api/sessions/" + sid), sid, agent, prompt, bridge.ds
        )
        require(
            live
            and all(reply[k] == v for k, v in live.items())
            and reply["agent"] == agent
            and reply["request"] == bridge.sha(batch / key / "request.json"),
            "unverified response",
        )
        identity = {k: reply[k] for k in ("agent", "session", "turn", "request")}
        return identity, adapter.parsed(reply)

    return bridge, receive


def review(batch, recipe, plan, manifest, check):
    release = digest(canonical(manifest))
    bridge, receive = review_delivery(batch, recipe)
    votes = []
    for role, agent in (("lead", bridge.lead), ("review", bridge.reviewer)):
        check()
        prompt = (
            "你是Dawn的"
            + ("研究负责人" if role == "lead" else "独立复核人")
            + "。请独立审查这一份冻结诊断是否科学可执行、符合原草案及安全边界。"
            "这是执行前审查，不能视为结果通过。拒绝或需修改就给hold。禁止调用工具。"
            "只返回JSON，verdict为accept或hold，reason用中文说明理由，release原样返回下列发布摘要。"
            "\nrelease="
            + release
            + "\n实验单="
            + canonical(plan).decode()
            + "\n发布清单="
            + canonical(manifest).decode()
        )
        key = role + "-" + release[:16]
        identity, parsed = receive(key, agent, prompt)
        vote = {
            **identity,
            "verdict": parsed.get("verdict"),
            "reason": parsed.get("reason"),
            "release": parsed.get("release"),
        }
        cycle.publish(batch / (key + ".json"), vote)
        votes.append(vote)
    lead, peer = votes
    if any(vote.get("verdict") != "accept" for vote in votes):
        from scripts import research_dawn_feedback as feedback

        cycle.publish(batch / "hold.json", {"release": release, "votes": votes})
        # A malformed reply is still a stop. Never turn it into a revision instruction.
        try:
            request = feedback.revision_request(batch)
        except feedback.INVALID:
            return None
        cycle.publish(batch / "revision-request.json", request)
        return None
    validate_reviews(lead, peer, release)
    return {
        "round": recipe["child"],
        "revision": recipe["revision"],
        "release": release,
        "action": "main",
        "classification": "main",
        "verdict": "accept",
        "evidence": plan["evidence"],
        "subject": digest(canonical(lead)),
        "review": digest(canonical(peer)),
        "agent": lead["agent"],
        "session": lead["session"],
        "review_agent": peer["agent"],
        "review_session": peer["session"],
    }


def guard(control, expected, path, handoff):
    state = cycle.status(control)
    require(
        state["mode"] == "auto"
        and state["active"] == expected["active"]
        and state["revision"] == expected["revision"]
        and read(path) == handoff,
        "control or handoff changed",
    )


def issue(root, team, batch, control, ledger, manifest, title, admission, check, *, operation=OPERATION, executor=EXECUTOR):
    child, revision = manifest["round"], manifest["revision"]
    release = digest(canonical(manifest))
    require(
        admission["round"] == child
        and admission["revision"] == revision
        and admission["release"] == release
        and admission["verdict"] == "accept",
        "review drift",
    )
    require(operation == OPERATION or (operation == "dawn-frozen-slot-hour-format" and manifest["operation"] == operation), "unregistered frozen operation")
    spec = {
        "operation": operation,
        "release": release,
        "review": admission["review"],
        "parent": read(batch / "plan.json", manifest["files"]["plan.json"])["parent"],
        "source": manifest["source"],
        "training": False,
        "promote": False,
        "rental": False,
    }
    ticket = root / "dispatch/control.db.reviews" / f"{child}.{revision}.json"
    with (
        cycle.exclusive(root / "dispatch/continuation.lock"),
        cycle.exclusive(root / "dispatch/autonomy.lock"),
        cycle.exclusive(root / "dawn-p0/worker.lock"),
    ):
        check()
        require(
            not ticket.parent.is_symlink() and not ticket.is_symlink(),
            "invalid ticket path",
        )
        cycle.publish(ticket, admission)
        exp = binding.authorize(
            ledger, child, admission, spec, check, title=title, executor=executor
        )
        record = {
            "child": child,
            "revision": revision,
            "release": release,
            "experiment": exp["experimentId"],
            "source": manifest["source"],
            "specDigest": exp["specDigest"],
            "batch": batch.name,
        }
        check()
        require(control.claim(child, revision, release_digest=release), "claim lost")
        check(True)
        cycle.publish(batch / "issued.json", record)
        rid = {"team_id": "dawn", "round_id": child}
        ids = {"team_id": "dawn", "experiment_id": exp["experimentId"]}
        require(ledger.get_experiment(**ids) == exp, "experiment changed")
        ledger.start_round(
            **rid,
            actor=executor,
            idempotency_key="draft-start-" + child,
            expected_revision=ledger.get_round(**rid)["revision"],
        )
        check(True)
        ledger.start_experiment(
            **ids,
            actor=executor,
            idempotency_key="draft-run-" + child,
            expected_revision=exp["revision"],
        )
        check(True)
        return record


def projection(child, done):
    return {
        "teamId": "dawn",
        "roundId": child,
        "stage": "review_ready" if done else "collecting",
        "nextRoundId": "",
        "knowledgeId": "",
        "completedLanes": int(done),
        "totalLanes": 1,
        "updatedAt": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }


def verify_launch(launch, manifest):
    require(
        launch["name"] == NAME
        and launch["sha"] == manifest["source"]
        and type(launch["pid"]) is int
        and launch["pid"] > 1,
        "worker launch mismatch",
    )


def collect(
    root, team, batch, remote, manifest, cases, parents, control, ledger, expected_deps
):
    child = manifest["round"]
    path = team / "automation.json"
    marker = read(batch / "issued.json")
    require(
        marker["release"] == digest(canonical(manifest))
        and marker["child"] == child
        and marker["revision"] == manifest["revision"]
        and marker["source"] == manifest["source"],
        "issue drift",
    )
    if not (batch / "launch.json").is_file():
        return "reconcile"
    launch = read(batch / "launch.json")
    verify_launch(launch, manifest)
    ids = {"team_id": "dawn", "experiment_id": marker["experiment"]}
    expected = {"active": child, "revision": marker["revision"] + 1}
    handoff = read(batch / "collecting.json")
    require(
        handoff["stage"] == "collecting" and handoff["roundId"] == child,
        "projection mismatch",
    )
    guard(control, expected, path, handoff)
    if remote_check(remote, True) != "done":
        return "running"
    require(
        json.loads(remote.fetch(NAME, "launch.json")) == launch
        and digest(remote.fetch(NAME, "run.py")) == marker["source"],
        "unexpected worker",
    )
    code = remote.fetch(NAME, "exit").strip()
    cycle.publish(batch / "exit.json", {"code": int(code), "source": marker["source"]})
    require(code == b"0", "worker failed, no replay")
    result = json.loads(remote.fetch(NAME, "result.json"))
    require(
        result["round"] == child
        and result["source"] == marker["source"]
        and result["weights"] == probe.WEIGHTS
        and result["updates"] == 0
        and result["unchanged"] == 115
        and result["parents"] == parents
        and result["deps"] == expected_deps
        and result["gpu"] == 1,
        "unbound result",
    )
    summary = probe.score(result, cases)
    result["measurement"] = summary
    cycle.publish(batch / "result.json", result)
    cycle.publish(batch / "measurement.json", summary)
    completed = {
        "record": marker,
        "result": digest(canonical(result)),
        "summary": summary,
    }
    cycle.publish(batch / "completed.json", completed)
    with (
        cycle.exclusive(root / "dispatch/continuation.lock"),
        cycle.exclusive(root / "dispatch/autonomy.lock"),
        cycle.exclusive(root / "dawn-p0/worker.lock"),
    ):
        guard(control, expected, path, handoff)
        exp = ledger.get_experiment(**ids)
        require(
            exp["roundId"] == child
            and exp["specDigest"] == marker["specDigest"]
            and exp["executedBy"] == EXECUTOR.actor_id
            and exp["status"] in {"running", "awaiting_review"},
            "ledger changed",
        )
        require(
            probe.score(read(batch / "result.json", completed["result"]), cases)
            == summary,
            "recount mismatch",
        )
        if exp["status"] == "running":
            ledger.submit_experiment_for_review(
                **ids,
                actor=EXECUTOR,
                idempotency_key="draft-submit-" + child,
                expected_revision=exp["revision"],
            )
        require(
            ledger.get_experiment(**ids)["status"] == "awaiting_review", "not submitted"
        )
        binding.publish_package(cycle, team, batch, marker, manifest, completed, False)
        guard(control, expected, path, handoff)
        require(control.finish(child), "lost slot")
        guard(
            control, {"active": None, "revision": marker["revision"] + 2}, path, handoff
        )
        cycle.publish(path, projection(child, True), replace=True)
        cycle.publish(
            batch / "settled.json",
            {"child": child, "result": completed["result"], "state": "review_ready"},
        )
    return "review_ready"


def tick(root, team, recipe_path, pin, execute=False):
    require(
        re.fullmatch("[a-f0-9]{64}", pin) and not sys.flags.optimize, "pin required"
    )
    recipe = read(recipe_path, pin)
    require(
        recipe["parent"] == "r202t-20261227"
        and re.fullmatch(r"r[0-9]+[a-z]-[0-9]{8}", recipe["batch"])
        and recipe["batch"] != recipe["parent"],
        "invalid template binding",
    )
    folder, batch = root / recipe["parent"], root / recipe["batch"]
    require(folder.resolve() == folder and batch.resolve() == batch, "indirect batch")
    path = team / "automation.json"
    child, revision = recipe["child"], recipe["revision"]
    follow = read(folder / "follow-result.json", recipe["follow"])
    require(
        follow["child"] == child and re.fullmatch(r"rnd_[a-f0-9]{32}", child),
        "wrong successor",
    )
    proposal = follow["proposal"]
    source, cases, parents = probe.build(recipe, follow["parent"], child)
    files, manifest = design(proposal, recipe, pin, source, cases)
    release = digest(canonical(manifest))
    owner = {"release": release, "round": child}
    if batch.exists():
        require(read(batch / "owner.json") == owner, "foreign batch")
        if (batch / "hold.json").exists():
            return "hold"
        if (batch / "settled.json").exists():
            return "settled"
    control = cycle.DawnControl(root / "dispatch/control.db", busy_timeout_ms=250)
    ledger = cycle.ResearchLedgerService(team / "ledger.sqlite3")
    state = cycle.status(control)
    if state["mode"] != "auto":
        return state["mode"]
    parent_result = read(
        folder / "eval1.json",
        "3db6e1c44d19e51525e93d9bf98a45b37d1ded0202c1faec74b3591db867d7d5",
    )
    require(
        parent_result["source"] == probe.BASE
        and parent_result["weights"] == probe.WEIGHTS,
        "parent mismatch",
    )
    if (batch / "issued.json").exists():
        if not execute:
            return "issued"
        read(batch / "release.json", release)
        return collect(
            root,
            team,
            batch,
            transport(folder, recipe),
            manifest,
            cases,
            parents,
            control,
            ledger,
            parent_result["deps"],
        )
    if state["active"] is not None or state["revision"] != revision:
        return "superseded"
    handoff = read(path, recipe["handoff"])
    require(
        handoff["teamId"] == "dawn"
        and handoff["nextRoundId"] == child
        and handoff["completedLanes"] == handoff["totalLanes"] > 0,
        "incomplete handoff",
    )
    rid = {"team_id": "dawn", "round_id": child}

    def pending():
        draft = cycle.handed_draft(root, team, handoff, cycle.status(control))
        require(
            draft
            and draft["folder"] == folder
            and draft["follow"] == follow
            and cycle.run(root, team) == draft["result"]
            and ledger.get_round(**rid)["title"] == proposal["title"]
            and not ledger.list_experiments(**rid),
            "not a unique pending draft",
        )
        return draft

    draft = pending()
    if not execute:
        return "planned"
    if not batch.exists():
        batch.mkdir(mode=0o700)
        cycle.publish(batch / "owner.json", owner)
    for name, value in files.items():
        cycle.publish(batch / name, value)
    cycle.publish(batch / "release.json", manifest)
    cycle.publish(batch / "program.json", {"source": source})

    def check(claimed=False):
        guard(
            control,
            {"active": child if claimed else None, "revision": revision + int(claimed)},
            path,
            handoff,
        )
        require(
            read(recipe_path, pin) == recipe
            and read(folder / "follow-result.json", recipe["follow"]) == follow
            and read(folder / "signoff.json") == draft["proof"]
            and read(folder / "evidence_receipt.json") == draft["record"]
            and read(folder / "finish-control.json") == draft["finished"]
            and read(batch / "program.json") == {"source": source}
            and read(batch / "release.json", release) == manifest,
            "release drift",
        )
        for name, sha in manifest["files"].items():
            read(batch / name, sha)
        verify_file(Path(probe.__file__), manifest["scorer"])
        verify_file(Path(__file__), manifest["coordinator"])
        verify_file(folder / "joint_remote.py", recipe["remote"])
        verify_file(root / "r201u-20261226/transport.py", recipe["transport"])

    check()
    remote = transport(folder, recipe)
    admission = review(batch, recipe, files["plan.json"], manifest, check)
    if admission is None:
        return "hold"
    cycle.publish(batch / "admission.json", admission)
    if remote_check(remote) != "idle":
        return "waiting_idle"
    check()
    require(pending() == draft, "draft changed")
    issue(
        root,
        team,
        batch,
        control,
        ledger,
        manifest,
        proposal["title"],
        admission,
        check,
    )
    check(True)
    launch = remote.dispatch(NAME, source)
    verify_launch(launch, manifest)
    cycle.publish(batch / "launch.json", launch)
    with cycle.exclusive(root / "dawn-p0/worker.lock"):
        check(True)
        active = projection(child, False)
        cycle.publish(batch / "collecting.json", active)
        cycle.publish(path, active, replace=True)
    return "started"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "team", "recipe"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--pin", required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    params = (args.root, args.team, args.recipe, args.pin)
    if args.execute:
        with cycle.exclusive(args.root / "dispatch/draft-plan.lock"):
            state = tick(*params, execute=True)
    else:
        state = tick(*params)
    print(json.dumps({"state": state}), flush=True)


if __name__ == "__main__":
    main()
