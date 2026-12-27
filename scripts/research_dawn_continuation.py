"""One bounded Dawn scheduler tick for the msa2 user timer. Defaults to preview."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.research.workflow.dawn_continuation import (
    canonical,
    digest,
    paired_audit,
    plan,
    read,
    require,
    verified_post,
)
from core.research.workflow.dawn_control import DawnControl
from core.research.workflow.dawn_direction import decide
from core.research.workflow.dawn_director import status
from core.web.services.research_ledger_service import Actor, ResearchLedgerService, Role

TEAM = "dawn"
OWNER = Actor("dawn-continuation", Role.RESEARCH_LEAD)
EXEC = Actor("dawn-paired-replay", Role.EXECUTOR)


@contextmanager
def exclusive(path: Path):
    import fcntl

    with path.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def publish(path: Path, value: dict, *, replace: bool = False) -> None:
    """Do not leave partial receipts, overwrite other decisions or repeat notifications."""
    raw = canonical(value)
    if path.exists():
        if path.read_bytes() == raw:
            return
        require(replace, "receipt conflict")
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            if replace:
                tmp.replace(path)
            else:
                os.link(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def parent_project(db: Path, parent: str, *, created_child=None) -> str:
    connection = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.25)
    try:
        record = connection.execute(
            "SELECT r.project_id FROM research_rounds r JOIN research_projects p "
            "ON r.project_id=p.id AND r.team_id=p.team_id WHERE r.team_id=? AND r.id=? "
            "AND r.status='completed' AND p.status='active' AND EXISTS "
            "(SELECT 1 FROM experiment_specs e WHERE e.team_id=r.team_id "
            "AND e.round_id=r.id AND e.status='accepted')",
            (TEAM, parent),
        ).fetchone()
        require(record is not None, "parent not complete and accepted")
        if created_child is not None:
            receipt = connection.execute(
                "SELECT aggregate_id FROM idempotency_records WHERE team_id=? "
                "AND actor_id=? AND command_type='create_round' AND idempotency_key=?",
                (TEAM, OWNER.actor_id, "dawn-next-" + parent),
            ).fetchone()
            require(receipt == (created_child,), "wrong draft creation receipt")
        return record[0]
    finally:
        connection.close()


def draft_objective(proposal):
    return (
        f"承接 {proposal['knowledge']}。{proposal['question']} "
        f"判负条件为{proposal['falsifier']} 仅登记草案，执行须独立审批。"
    )


def bind(ledger, project, proposal, handoff, path, check):
    title = proposal["title"]
    existing = ledger.list_rounds(team_id=TEAM, project_id=project)
    if any(x["title"] == title and x["createdBy"] != OWNER.actor_id for x in existing):
        return {"state": "conflicting_draft"}
    objective = draft_objective(proposal)
    check()
    key = "dawn-next-" + proposal["parent"]
    record = ledger.create_round(
        team_id=TEAM,
        project_id=project,
        actor=OWNER,
        idempotency_key=key,
        title=title,
        objective=objective,
    )
    child = record["aggregateId"]
    updated = dict(
        handoff,
        stage="drafted",
        nextRoundId=child,
        updatedAt=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    )
    check()
    publish(path, updated, replace=True)
    return {"state": "drafted", "child": child}


def dispatch(ledger, project, child, proposal, folder, out, check, control, state):
    """Consume only an independently approved, exact local replay. Never run supplied code."""
    current = ledger.get_round(team_id=TEAM, round_id=child)
    require(
        current["projectId"] == project and child != proposal["parent"],
        "wrong successor",
    )
    if current["status"] not in {"ready", "running"}:
        return {"state": "waiting_review", "child": child}
    items = ledger.list_experiments(team_id=TEAM, round_id=child)
    items = [item for item in items if item["status"] != "rejected"]
    if len(items) != 1:
        return {"state": "waiting_spec", "child": child}
    exp = items[0]
    expected = replay_spec(proposal)
    if exp["spec"] != expected:
        return {"state": "external_executor", "child": child}
    if exp["status"] not in {"approved", "running", "awaiting_review"}:
        return {"state": "waiting_approval", "child": child}
    require(
        exp["approvedBy"]
        and exp["approvedBy"] not in (EXEC.actor_id, exp["proposedBy"]),
        "missing independent authorization",
    )
    exp_id = exp["experimentId"]
    key = "dawn-paired-" + exp_id
    result_path = out / (key + ".json")
    slot = out / (key + "-lease.json")
    if state["active"] and not slot.is_file():
        return {"state": "busy"}
    if exp["status"] != "approved":
        require(exp["executedBy"] == EXEC.actor_id, "foreign run")
    if exp["status"] == "awaiting_review":
        require(read(result_path)["specDigest"] == exp["specDigest"], "missing result")
        if state["active"] == child:
            require(
                read(slot)["revision"] + 1 == state["revision"]
                and control.finish(child),
                "failed to settle",
            )
        return {"state": "awaiting_review", "child": child}
    result = paired_audit(read(folder / "measurement.json", proposal["measurement"]))
    if not state["active"]:
        check()
        lease = {
            "revision": state["revision"],
            "release": exp["specDigest"],
            "child": child,
        }
        if not control.claim(
            child, state["revision"], release_digest=exp["specDigest"]
        ):
            return {"state": "waiting_release_review", "child": child}
        publish(slot, lease, replace=True)
        state.update(active=child, revision=state["revision"] + 1)
    lease = read(slot)
    require(
        lease
        == {
            "revision": state["revision"] - 1,
            "release": exp["specDigest"],
            "child": child,
        }
        and state["active"] == child,
        "unowned claim",
    )
    check()
    if current["status"] == "ready":
        check()
        ledger.start_round(
            team_id=TEAM,
            round_id=child,
            actor=EXEC,
            idempotency_key=key + "-round",
            expected_revision=current["revision"],
        )
    if exp["status"] == "approved":
        check()
        ledger.start_experiment(
            team_id=TEAM,
            experiment_id=exp_id,
            actor=EXEC,
            idempotency_key=key + "-start",
            expected_revision=exp["revision"],
        )
        exp = ledger.get_experiment(team_id=TEAM, experiment_id=exp_id)
    check()
    publish(
        result_path,
        {
            "child": child,
            "experiment": exp_id,
            "specDigest": exp["specDigest"],
            "measurement": proposal["measurement"],
            "result": result,
        },
    )
    check()
    ledger.submit_experiment_for_review(
        team_id=TEAM,
        experiment_id=exp_id,
        actor=EXEC,
        idempotency_key=key + "-submit",
        expected_revision=exp["revision"],
    )
    require(control.finish(child), "failed to settle")
    return {"state": "awaiting_review", "child": child}


def replay_spec(proposal: dict) -> dict:
    return {
        "operation": "dawn-frozen-pairs-v1",
        "parent": proposal["parent"],
        "proposal": digest(canonical(proposal)),
        "measurement": proposal["measurement"],
        "executionAuthorized": True,
        "training": False,
        "rental": False,
        "promote": False,
    }


def recent(folder: Path) -> list[Path]:
    """Trace up to three actual ancestors rather than sorting experiment names."""
    history = [folder]
    while len(history) < 3:
        previous = read(history[0] / "protocol.json").get("previous")
        if not previous:
            break
        candidates = [
            p.parent
            for p in folder.parent.glob("r*-*/evidence_receipt.json")
            if not p.parent.is_symlink()
            and not p.is_symlink()
            and p.stat().st_size <= 1024 * 1024
            and digest(p.read_bytes()) == previous
        ]
        require(
            len(candidates) == 1 and candidates[0] not in history, "unresolved ancestry"
        )
        history.insert(0, candidates[0])
    return history


def installed_review(folder, pin):
    """Use the installed Dawn bridge only in explicitly configured service mode."""
    root = folder.parent
    resources = [
        root / "dispatch/semantic_review.py",
        root / "dawn-p0/sessions/bridge.py",
    ]
    require(
        all(not p.is_symlink() for p in resources)
        and digest(b"".join(p.read_bytes() for p in resources)) == pin,
        "review adapter changed",
    )
    os.environ["DAWN_R4_FOLDER"] = folder.name
    sys.path.extend([str(p.parent) for p in resources] + [str(root / "dawn-p0")])
    import bridge
    import semantic_review

    require(
        all(
            Path(mod.__file__).resolve() == p
            for mod, p in zip((semantic_review, bridge), resources, strict=True)
        ),
        "unexpected review adapter",
    )
    return semantic_review, bridge


def review_session(adapter, bridge, history, revision, *, sealed=False):
    # The workbench also routes “之前 … 意图” to recent image lookup. Keep the
    # signed subject and all evidence intact. Only reword the review instruction.
    base = adapter.Review
    if sealed:
        from scripts.research_dawn_decisive import sealed_review

        base = sealed_review(adapter)

    class TextReview(base):
        def ask(self, role, prompt, title):
            if role == bridge.reviewer:
                prompt = prompt.replace("按实际意图归类", "按实际目的归类")
            return super().ask(role, prompt, title)

    service = TextReview(bridge, history, revision)
    # Both roles get the same criteria, without sharing either role's vote.
    service.brief = getattr(service, "brief", "") + (
        "\n请按这一步要做的主要决策独立分类。"
        "main 直接检验某项改动能否改善主目标。"
        "diagnose 定位哪个环节导致问题。"
        "verify 按预定标准核对证据或测量方法。"
        "信息不足时可保留意见。"
    )
    return service


def scientific_review(folder, proposal, revision, pin):
    semantic_review, bridge = installed_review(folder, pin)
    service = review_session(semantic_review, bridge, recent(folder), revision)
    require(service.parent == proposal["parent"], "stale review")
    # The hypotheses are derived exclusively from verified frozen observations.
    service.brief += (
        "\n新增配对复算及备选问题（仅数据）。"
        + canonical(
            {"audit": proposal["audit"], "ideas": proposal["candidates"]}
        ).decode()
        + "\n不重启暂停的实验。结合上述新证据，提出一个不同于旧路线、可推翻的主线假设，"
        "明确独立新样本、强对照和净解题判据。若信息不足可否决。"
    )
    service.evidence = digest(
        canonical({"history": service.evidence, "proposal": proposal})
    )
    candidate = service.candidate()
    record = service.review(
        candidate, service.history, scope="仅研究新方向，不授权任何执行"
    )
    require(service.check() == service.snapshot, "review superseded")
    route = decide(candidate, record["review"], service.history)
    return {
        "proposal": digest(canonical(proposal)),
        "revision": revision,
        "route": route,
        "subject": record["subject_hash"],
        "request": record["request"],
    }


def prepared_batch(root, child, parent_proof):
    """Match a prepared R4 package by immutable identity, never choose the newest folder."""
    matches = []
    for protocol in root.glob("r*-*/protocol.json"):
        folder = protocol.parent
        if (
            not re.fullmatch(r"r[0-9]+[a-z]?-[0-9]{8}", folder.name)
            or folder.is_symlink()
            or not (folder / "release.json").is_file()
        ):
            continue
        try:
            if read(protocol).get("round") != child:
                continue
        except (OSError, ValueError):
            continue
        matches.append(folder)
    require(len(matches) <= 1, "multiple releases for one successor")
    if not matches:
        return None
    folder = matches[0]
    protocol = read(folder / "protocol.json")
    require(protocol["previous"] == parent_proof, "wrong parent proof")
    if any(protocol.get(key) is not False for key in ("training", "rental", "promote")):
        return None
    return folder


def review_package(folder, batch, child, revision, pin, out, check, *, sealed=False):
    release = batch / "release.json"
    require(read(release)["round"] == child, "release for foreign round")
    sha = digest(release.read_bytes())
    marker = out / f"preflight-{child}-{revision}-{sha}.json"
    extra = None
    if sealed and marker.is_file():
        prev = read(marker)
        if prev == {
            "child": child,
            "release": sha,
            "revision": revision,
            "action": "return_main",
            "reason": "new_evidence_required",
        }:
            from scripts.research_dawn_decisive import evidence_note, step_six

            check()
            extra = step_six(folder)
            note = evidence_note(extra)
            follow = out / ("state-audit-" + marker.name)
            publish(follow, extra)
            marker = out / ("supplement-" + marker.name)
            if marker.is_file():
                require(
                    read(marker)["audit"] == digest(canonical(extra)),
                    "supplement changed",
                )
    if not marker.is_file():
        semantic_review, bridge = installed_review(folder, pin)
        check()
        service = review_session(
            semantic_review, bridge, recent(folder), revision, sealed=sealed
        )
        if extra is not None:
            service.brief += "\n" + note
            service.evidence = digest(
                canonical({"prior": service.evidence, "audit": extra})
            )
        route = service.prepare_release(batch, sha)
        if extra is not None:
            require(step_six(folder) == extra, "prior observations changed")
        check()
        require(digest(release.read_bytes()) == sha, "release changed during review")
        publish(
            marker,
            {
                "child": child,
                "release": sha,
                "revision": revision,
                "action": route["action"],
                "reason": route["reason_code"],
                **({"audit": digest(canonical(extra))} if extra is not None else {}),
            },
        )
    result = read(marker)
    if (
        extra is not None
        and result.get("action") == "return_main"
        and result.get("reason") == "new_evidence_required"
        and (batch / "wire-audit/formal-route.json").is_file()
    ):
        from scripts.research_dawn_decisive import wire_review

        check()
        return wire_review(batch, child, revision, sha)
    return dict(state="release_reviewed", **result)


def issue_package(ledger, batch, preflight, proposal, control, out, check):
    """Dispatch one registered local unit. No runner path or arguments from the batch."""
    child = preflight["child"]
    sha = preflight["release"]
    revision = preflight["revision"]
    issued = out / f"issued-{child}.json"
    accepted = out / f"submitted-{child}.json"
    if issued.exists():
        ticket = read(issued)
        require(
            ticket["release"] == sha, "successor already issued for another package"
        )
        return (
            "submitted"
            if accepted.exists() and read(accepted) == ticket
            else "reconcile"
        )
    if preflight["action"] not in ("main", "verify", "diagnose"):
        return "review_hold"
    current = ledger.get_round(team_id=TEAM, round_id=child)
    if current["status"] != "ready":
        return "waiting_approval"
    items = [
        e
        for e in ledger.list_experiments(team_id=TEAM, round_id=child)
        if e["status"] != "rejected"
    ]
    if len(items) != 1 or items[0]["status"] != "approved":
        return "waiting_approval"
    exp = items[0]
    expected = dict(replay_spec(proposal), operation="dawn-r4-frozen-v1", release=sha)
    if (
        exp["spec"] != expected
        or not exp["approvedBy"]
        or exp["approvedBy"] == exp["proposedBy"]
    ):
        return "external_executor"
    unit = "vibelution-dawn-job-" + sha + ".service"
    require(
        sys.platform == "linux" and re.fullmatch(r"[0-9a-f]{64}", sha), "invalid unit"
    )
    manager = ["/usr/bin/systemctl", "--user"]
    loaded = subprocess.run(
        [*manager, "show", unit, "-p", "LoadState", "--value"],
        timeout=8,
        capture_output=True,
        text=True,
        check=False,
    )
    if loaded.returncode or loaded.stdout.strip() != "loaded":
        return "waiting_registered_worker"
    release = read(batch / "release.json", sha)
    require(release["round"] == child and release["files"], "empty release")
    for name, expected_hash in release["files"].items():
        source = batch / name
        require(
            source.resolve().is_relative_to(batch)
            and not source.is_symlink()
            and source.is_file()
            and digest(source.read_bytes()) == expected_hash,
            "release file changed",
        )
    check()
    require(
        ledger.get_experiment(team_id=TEAM, experiment_id=exp["experimentId"]) == exp,
        "approval changed",
    )
    ticket = {
        "child": child,
        "release": sha,
        "revision": revision,
        "experiment": exp["experimentId"],
        "specDigest": exp["specDigest"],
        "unit": unit,
    }
    # Reserve before sending. Ambiguous delivery requires reconciliation, never blind replay.
    if not control.claim(child, revision, release_digest=sha):
        return "waiting_release_review"
    publish(issued, ticket)
    now = status(control)
    require(
        now["mode"] == "auto"
        and now["active"] == child
        and now["revision"] == revision + 1,
        "claim superseded",
    )
    subprocess.run([*manager, "start", "--no-block", unit], check=True, timeout=8)
    publish(accepted, ticket)
    return "submitted"


def recorded_stop(
    root: Path, handoff: dict, state: dict, control: DawnControl
) -> dict | None:
    """Show a signed stop despite a stale ticket. Never authorize a next step."""
    if handoff["stage"] != "recorded" or handoff.get("nextRoundId") or state["active"]:
        return None

    # Guidance is a lookup hint only. Do not scan historical batches for decisions.
    hint = re.match(r"^(r[0-9]+[a-z]) ", state.get("guidance") or "")
    if hint is None:
        return None
    batches = list(root.glob(hint[1] + "-" + "[0-9]" * 8))
    if not batches:
        return None
    require(len(batches) == 1, "ambiguous recorded batch")
    folder = batches[0]
    require(not folder.is_symlink() and folder.is_dir(), "unsafe recorded batch")

    # A handoff may become visible just before the controller writes its receipt.
    finish = folder / "finish-control.json"
    if not finish.exists():
        return None
    finished = read(finish)
    schedule = read(folder / "schedule.json")
    parent = handoff["roundId"]
    if schedule.get("round") != parent:
        return None
    current = state["revision"]
    if (
        current < 2
        or finished.get("mode") != "auto"
        or finished.get("active", True) is not None
        or type(finished.get("revision")) is not int
        or finished["revision"] != current
    ):
        return None

    from scripts import research_dawn_decisive as decisive

    try:
        kb, record = decisive.signed(folder)
        pins = record["pins"]
        require(
            all(
                isinstance(h, str) and re.fullmatch(r"[0-9a-f]{64}", h)
                for h in pins.values()
            ),
            "invalid recorded digest",
        )
        release = read(folder / "release.json", pins["release.json"])
        admission = read(folder / "admission.json", pins["admission.json"])
        post, package = verified_post(folder, pins)
        resolution = read(folder / "resolution.json", pins["resolution.json"])
    except (KeyError, TypeError) as error:
        raise ValueError("missing recorded evidence") from error

    require(
        kb["round"] == release.get("round") == schedule.get("round") == parent
        and isinstance(kb.get("item"), str)
        and kb["item"].strip()
        and kb["item"] == handoff.get("knowledgeId") == schedule.get("item")
        and schedule.get("status") == "recorded"
        and schedule.get("nextAction") == "hold"
        and schedule.get("autoLaunch") is False
        and schedule.get("digest") == pins["release.json"],
        "recorded handoff mismatch",
    )
    # Claim and finish each advance the revision once. Verify the original review
    # without reclaiming the task. The two JSON copies can differ in formatting.
    revision = current - 2
    review = root / "dispatch/control.db.reviews" / f"{parent}.{revision}.json"
    require(
        not review.parent.is_symlink()
        and read(review) == admission
        and control._review_matches(parent, revision, pins["release.json"]),
        "recorded admission mismatch",
    )
    direction = post.get("direction")
    executed = post.get("executedTraining")
    require(
        isinstance(direction, dict)
        and (executed is False or executed is True)
        and post.get("followup", True) is None,
        "recorded post-result mismatch",
    )
    if executed:
        signoff = read(folder / "signoff.json", record["signoff"])
        require(
            direction.get("action") == "hold"
            and post.get("training") is False
            and post.get("promote") is False
            and record.get("promote") is False
            and signoff.get("modelsUpdated") is True
            and signoff.get("baseUpdated") is False
            and signoff.get("promote") is False,
            "recorded post-result mismatch",
        )
        required = ("fit-check.json", "fit0-branch.pt", "fit1-branch.pt")
        require(
            all(name in pins and package.get(name) == pins[name] for name in required),
            "recorded package mismatch",
        )
        fit_check = read(folder / "fit-check.json", pins["fit-check.json"])
        expected = [pins["fit0-branch.pt"], pins["fit1-branch.pt"]]
        require(
            fit_check.get("checkpoints") == expected and expected[0] != expected[1],
            "recorded checkpoint mismatch",
        )
    else:
        require(
            direction.get("action") in ("return_main", "hold"),
            "recorded post-result mismatch",
        )
    # Consensus on a future direction is not required to record agreed counts.
    require(
        resolution.get("raw") == pins["post-result.json"]
        and resolution.get("countsOk") is True
        and type(resolution.get("directionOk")) is bool
        and resolution.get("nextAction") == "record_only"
        and resolution.get("autoLaunch") is False
        and resolution.get("training") is False
        and resolution.get("promote") is False
        and resolution.get("measurement") == pins["measurement.json"],
        "recorded resolution mismatch",
    )
    for name in (
        "release.json",
        "admission.json",
        "resolution.json",
        "post-result.json",
    ):
        require(package.get(name) == pins[name], "recorded package mismatch")
    return {"state": "hold", "reason": "record_only", "parent": parent}


def handed_draft(
    root: Path, team: Path, handoff: dict, state: dict
) -> dict | None:
    """Recognize an already-bound signed successor without authorizing it."""
    child = handoff.get("nextRoundId")
    if (
        handoff.get("stage") != "drafted"
        or state.get("active") is not None
        or not isinstance(child, str)
        or not child
    ):
        return None
    parent = handoff["roundId"]
    if (
        not re.fullmatch(r"rnd_[0-9a-f]{32}", parent)
        or not re.fullmatch(r"rnd_[0-9a-f]{32}", child)
        or child == parent
    ):
        return None

    matches = []
    for candidate in sorted(root.iterdir(), key=lambda path: path.name):
        if not re.fullmatch(r"r[0-9]+[a-z]?-[0-9]{8}", candidate.name):
            continue
        require(not candidate.is_symlink(), "unsafe follow batch")
        if not candidate.is_dir():
            continue
        result_path = candidate / "follow-result.json"
        if not result_path.exists() and not result_path.is_symlink():
            continue
        require(
            candidate.resolve().parent == root.resolve()
            and not result_path.is_symlink(),
            "unsafe follow batch",
        )
        try:
            result = read(result_path)
        except (OSError, ValueError):
            continue
        if result.get("parent") == parent:
            matches.append((candidate, result))
    require(len(matches) <= 1, "ambiguous follow batch")
    if not matches:
        return None
    folder, follow = matches[0]

    try:
        finished = read(folder / "finish-control.json")
        require(
            finished.get("mode") == "auto"
            and finished.get("active", True) is None
            and type(finished.get("revision")) is int
            and finished["revision"] == state["revision"],
            "follow controller mismatch",
        )
        protocol = read(folder / "protocol.json")
        require(
            protocol.get("training") is False
            and protocol.get("rental") is False
            and protocol.get("promote") is False
            and protocol.get("round") == parent,
            "follow protocol mismatch",
        )

        from scripts import research_dawn_decisive as decisive

        kb, record = decisive.signed(folder)
        pins = record.get("pins")
        require(
            isinstance(pins, dict)
            and pins
            and all(
                isinstance(value, str)
                and re.fullmatch(r"[0-9a-f]{64}", value)
                for value in pins.values()
            )
            and record.get("promote") is False,
            "follow receipt mismatch",
        )
        require(
            read(folder / "protocol.json", pins["protocol.json"]) == protocol,
            "unbound frozen protocol",
        )
        proof = read(folder / "signoff.json", record["signoff"])
        require(
            proof.get("modelsUpdated") is False
            and proof.get("baseUpdated") is False
            and proof.get("promote") is False,
            "follow signoff mismatch",
        )
        proposal = plan(folder, handoff)
        require(
            proposal.get("action") == "main"
            and isinstance(follow.get("knowledge"), str)
            and bool(follow["knowledge"].strip())
            and follow.get("parent") == parent
            and follow.get("child") == child
            and follow.get("status") == "drafted"
            and follow.get("knowledge") == handoff.get("knowledgeId") == proposal["knowledge"]
            and follow.get("proposal") == proposal
            and follow.get("execution") is False
            and follow.get("warnings") == []
            and all(
                isinstance(follow.get(key), str)
                and re.fullmatch(r"[0-9a-f]{64}", follow[key])
                for key in ("controller", "workflow")
            ),
            "follow evidence mismatch",
        )
        require(kb["round"] == parent, "follow parent mismatch")
        db = team / "ledger.sqlite3"
        project = parent_project(db, parent)
        current = ResearchLedgerService(db).get_round(
            team_id=TEAM, round_id=child
        )
        require(
            current.get("roundId") == child
            and current.get("teamId") == TEAM
            and current.get("projectId") == project
            and current.get("status") == "draft"
            and current.get("createdBy") == OWNER.actor_id
            and current.get("createdRole") == OWNER.role.value,
            "follow draft mismatch",
        )
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return None
    return {
        "result": {"state": "waiting_review", "parent": parent, "child": child},
        "folder": folder,
        "finished": finished,
        "follow": follow,
        "proof": proof,
        "record": record,
    }


_REVIEW_ERRORS = (ValueError, OSError, sqlite3.Error, KeyError, TypeError, AttributeError, IndexError)


def _return_ticket(path):
    # A missing legacy ticket is not a license to dispatch. Refuse broken symlinks.
    return read(path) if path.exists() or path.is_symlink() else None


def _recorded_handoff(root, team, handoff, control, state, ticket, execute):
    """Only bind a planning draft. Never synthesize an executor ticket."""
    from scripts import research_dawn_return as returned

    parent = handoff["roundId"]
    if state["active"] or handoff.get("nextRoundId") or not handoff.get("knowledgeId"):
        return None
    path = team / "automation.json"
    dispatch_dir = root / "dispatch"
    pin_path = dispatch_dir / "active-return.json"
    try:
        proposal = returned.recorded_proposal(root, team, handoff, state)
        if proposal is None:
            return None
        project = parent_project(team / "ledger.sqlite3", parent)
    except _REVIEW_ERRORS:
        return {"state": "review_conflict", "nextAction": "check_receipts"}
    info = {"parent": parent, "knowledgeId": handoff["knowledgeId"], "execution": False}
    db = team / "ledger.sqlite3"

    def conflicting_draft():
        # Only a create_round receipt under this exact parent key can be resumed.
        conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.25)
        try:
            return (
                conn.execute(
                    """SELECT 1 FROM research_rounds r
                   JOIN research_rounds p ON p.project_id=r.project_id AND p.team_id=r.team_id
                   LEFT JOIN idempotency_records i ON i.team_id=r.team_id
                     AND i.actor_id=? AND i.idempotency_key=? AND i.command_type='create_round'
                   WHERE p.team_id=? AND p.id=? AND r.id!=p.id
                     AND (r.created_at>=p.created_at OR instr(r.objective,?)=1)
                     AND (r.id IS NOT i.aggregate_id OR r.status!='draft' OR r.title!=?
                          OR r.created_by!=? OR EXISTS (
                            SELECT 1 FROM experiment_specs e WHERE e.round_id=r.id AND e.team_id=r.team_id))
                   LIMIT 1""",
                    (
                        OWNER.actor_id,
                        "dawn-next-" + parent,
                        TEAM,
                        parent,
                        f"承接 {handoff['knowledgeId']}。",
                        proposal["title"],
                        OWNER.actor_id,
                    ),
                ).fetchone()
                is not None
            )
        finally:
            conn.close()

    if not execute:
        return (
            dict(info, state="conflicting_draft")
            if conflicting_draft()
            else dict(info, state="preview", nextAction="draft_successor")
        )

    def check():
        # bind checks before creating the draft and again before publishing its ID.
        require(
            returned.recorded_proposal(root, team, handoff, state) == proposal
            and parent_project(db, parent) == project
            and not conflicting_draft()
            and status(control) == state
            and read(path) == handoff
            and _return_ticket(pin_path) == ticket,
            "superseded during recorded handoff",
        )

    # run() already holds continuation.lock, in the same order as the team writer.
    with (
        exclusive(dispatch_dir / "autonomy.lock"),
        exclusive(root / "dawn-p0/worker.lock"),
    ):
        if conflicting_draft():
            return dict(info, state="conflicting_draft")
        ledger = returned._ledger(team)
        return {**info, **bind(ledger, project, proposal, handoff, path, check)}


def tick(
    root: Path,
    team: Path,
    *,
    execute=False,
    adapter_pin=None,
    binding_pin=None,
    priority_pin=None,
) -> dict:
    dispatch_dir = root / "dispatch"
    control_path = dispatch_dir / "control.db"
    require(control_path.is_file(), "control unavailable")
    control = DawnControl(control_path, busy_timeout_ms=250)
    state = status(control)
    if state["mode"] != "auto":
        return {"state": state["mode"]}
    path = team / "automation.json"
    handoff = read(path)
    if state["active"] and state["active"] != handoff.get("nextRoundId"):
        return {"state": "busy", "active": state["active"]}
    if binding_pin and handoff["stage"] == "review_ready" and handoff["teamId"] == TEAM:
        child = handoff["roundId"]
        require(re.fullmatch(r"rnd_[0-9a-f]{32}", child), "invalid review handoff")
        receipt = dispatch_dir / "continuation" / f"binding-result-{child}.json"
        if receipt.is_file():
            completed = read(receipt)
            require(completed["record"]["child"] == child, "unbound result")
            return {
                "state": "awaiting_review",
                "child": child,
                "result": completed["result"],
            }
    if (
        handoff["stage"] == "review_ready"
        and handoff["teamId"] == TEAM
        and not state["active"]
    ):
        from scripts import research_dawn_feedback as feedback
        from scripts import research_dawn_return as returned

        try:
            record = returned.pending(root, team, handoff, state)
            progress = feedback.review_action(root, record) if record else None
        except _REVIEW_ERRORS:
            progress = {"state": "review_conflict", "nextAction": "check_receipts"}
        if status(control) != state or read(path) != handoff:
            return {"state": "superseded"}
        if progress:
            return progress
    if handoff["stage"] not in ("recorded", "drafted"):
        return {"state": "waiting_record"}
    require(
        handoff["teamId"] == TEAM
        and handoff["completedLanes"] == handoff["totalLanes"] > 0,
        "incomplete handoff",
    )
    if execute and priority_pin:
        from scripts import research_dawn_decisive as decisive

        result = decisive.priority(
            sys.modules[__name__],
            root,
            path,
            handoff,
            control,
            state,
            priority_pin,
            adapter_pin,
            binding_pin,
        )
        if result is not None:
            return result
    pin_path = dispatch_dir / "active-return.json"
    ticket = _return_ticket(pin_path)
    parent = handoff["roundId"]
    require(
        re.fullmatch(r"rnd_[0-9a-f]{32}", parent),
        "return and handoff disagree",
    )
    if ticket is None or ticket["round"] != parent:
        # A stale ticket may explain a handoff, but must never authorize execution.
        drafted = followup = None
        if handoff["stage"] == "recorded":
            followup = recorded_stop(root, handoff, state, control)
            if followup is None:
                followup = _recorded_handoff(root, team, handoff, control, state, ticket, execute)
                if followup and followup["state"] == "drafted":
                    return followup
        elif not state["active"]:
            if ticket and ticket.get("kind") == "completed_training":
                drafted = handed_draft(root, team, handoff, state)
            if drafted is not None:
                from scripts.research_dawn_feedback import held_action

                followup = held_action(root, handoff["nextRoundId"], state["revision"])
                followup = followup or drafted["result"]
            else:
                from scripts.research_dawn_return import successor

                try:
                    followup = successor(root, team, handoff, state)
                except _REVIEW_ERRORS:
                    followup = {"state": "review_conflict", "nextAction": "check_receipts"}
        try:
            if drafted is not None:
                folder = drafted["folder"]
                if (
                    read(folder / "finish-control.json") != drafted["finished"]
                    or read(folder / "follow-result.json") != drafted["follow"]
                    or read(folder / "signoff.json") != drafted["proof"]
                    or read(folder / "evidence_receipt.json") != drafted["record"]
                ):
                    return {"state": "superseded"}
            if status(control) != state or read(path) != handoff or _return_ticket(pin_path) != ticket:
                return {"state": "superseded"}
        except (OSError, ValueError):
            return {"state": "superseded"}
        return followup or {"state": "waiting_return_ticket", "parent": parent}
    require(re.fullmatch(r"r[0-9]+[a-z]?-[0-9]{8}", ticket["batch"]), "invalid batch")
    folder = root / ticket["batch"]
    require(
        not folder.is_symlink() and folder.resolve().parent == root.resolve(),
        "unsafe folder",
    )
    if not (folder / "finish-control.json").exists():
        return {"state": "waiting_finish"}
    finished = read(folder / "finish-control.json")
    if not (
        finished["active"] is None
        and finished["mode"] == "auto"
        and finished["revision"] == ticket["revision"] + 1
        and (finished["revision"] == state["revision"] or handoff.get("nextRoundId"))
    ):
        return {"state": "superseded"}
    db = team / "ledger.sqlite3"
    project = parent_project(db, parent)
    child = handoff["nextRoundId"]
    require((handoff["stage"] == "drafted") == bool(child), "inconsistent successor")
    if child:
        require(
            re.fullmatch(r"rnd_[a-f0-9]{32}", child) and child != parent,
            "invalid successor",
        )
        connection = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.25)
        try:
            existing = connection.execute(
                "SELECT created_by, status FROM research_rounds "
                "WHERE team_id=? AND id=? AND project_id=?",
                (TEAM, child, project),
            ).fetchone()
        finally:
            connection.close()
        require(existing is not None, "unbound successor")
        if existing[0] != OWNER.actor_id:
            return {
                "state": "external_owner",
                "parent": parent,
                "child": child,
                "stage": existing[1],
            }
    proposal = plan(folder, handoff)
    key = digest(canonical(proposal))
    info = {
        "parent": parent,
        "action": proposal["action"],
        "proposal": key,
        "candidates": len(proposal.get("candidates", [])),
    }
    if not execute:
        return dict(info, state="preview")
    out = dispatch_dir / "continuation"
    require(not out.is_symlink(), "unsafe output")
    out.mkdir(mode=0o700, exist_ok=True)

    def check():
        require(
            status(control) == state
            and read(path) == handoff
            and read(pin_path) == ticket
            and read(folder / "finish-control.json") == finished,
            "superseded during tick",
        )

    check()
    publish(out / (key + ".json"), proposal)
    receipt = out / (key + "-review.json")
    if proposal["action"] == "hold" and (
        not child or (binding_pin and receipt.is_file())
    ):
        if not info["candidates"]:
            return dict(info, state="no_new_evidence")
        if not adapter_pin:
            return dict(info, state="direction_review")
        if not receipt.exists():
            check()
            evaluation = scientific_review(
                folder, proposal, state["revision"], adapter_pin
            )
            check()
            publish(receipt, evaluation)
        evaluation = read(receipt)
        require(
            evaluation["proposal"] == key
            and evaluation["revision"]
            == (finished["revision"] if child else state["revision"]),
            "review no longer bound",
        )
        route = evaluation["route"]
        if binding_pin and ticket.get("kind") == "completed_training":
            from scripts import research_dawn_binding as binding

            if binding.eligible(route):
                result = binding.step(
                    sys.modules[__name__],
                    folder,
                    path,
                    project,
                    proposal,
                    evaluation,
                    ticket,
                    control,
                    state,
                    check,
                    binding_pin,
                    adapter_pin,
                )
                return dict(info, **result)
        accepted = route["action"] == "main" and route.get("review_verdict") == "accept"
        return dict(
            info,
            state="direction_ready" if accepted else "held_after_review",
            decision=route["action"],
            review=digest(canonical(evaluation)),
        )
    if child and (out / f"issued-{child}.json").exists():
        issued = read(out / f"issued-{child}.json")
        sent = out / f"submitted-{child}.json"
        phase = "submitted" if sent.exists() and read(sent) == issued else "reconcile"
        return dict(info, state=phase, child=child)
    if (
        child
        and adapter_pin
        and state["active"]
        and not any(out.glob("dawn-paired-*-lease.json"))
    ):
        return dict(info, state="busy", child=child)
    if child and adapter_pin and not state["active"]:
        batch = prepared_batch(root, child, proposal["evidence"])
        if batch:
            preflight = review_package(
                folder, batch, child, state["revision"], adapter_pin, out, check
            )
            with (
                exclusive(root / "dawn-p0/worker.lock"),
                exclusive(folder / "lease.lock"),
            ):
                check()
                preflight["state"] = issue_package(
                    ResearchLedgerService(db),
                    batch,
                    preflight,
                    proposal,
                    control,
                    out,
                    check,
                )
            return dict(info, **preflight)
    with exclusive(root / "dawn-p0/worker.lock"), exclusive(folder / "lease.lock"):
        check()
        ledger = ResearchLedgerService(db)
        if not child:
            result = bind(ledger, project, proposal, handoff, path, check)
        else:
            result = dispatch(
                ledger, project, child, proposal, folder, out, check, control, state
            )
    return dict(info, **result)


def run(
    root: Path,
    team: Path,
    *,
    execute=False,
    adapter_pin=None,
    binding_pin=None,
    priority_pin=None,
    loop_pin=None,
    first_review_pin=None,
    hour_pin=None,
) -> dict:
    if hour_pin is not None:
        require(not loop_pin and re.fullmatch(r"[a-f0-9]{64}", hour_pin), "invalid hour pin")
        from scripts import research_dawn_hour as hour

        try:
            if execute:
                with exclusive(root / "dispatch/hour.lock"):
                    action = hour.tick(root, team, hour_pin, True)
                    if action:
                        publish(root / "dispatch/continuation-status.json", action, replace=True)
                        return action
            else:
                action = hour.tick(root, team, hour_pin, False)
                if action:
                    return action
        except BlockingIOError:
            return {"state": "locked"}
    if first_review_pin is not None:
        require(not loop_pin and re.fullmatch(r"[a-f0-9]{64}", first_review_pin), "invalid first review pin")
    if loop_pin is not None:
        require(re.fullmatch(r"[a-f0-9]{64}", loop_pin), "missing loop policy digest")
        from scripts import research_dawn_loop as loop

        require(not (adapter_pin or binding_pin or priority_pin), "exclusive loop mode")
        try:
            result = loop.tick(root, team, loop_pin, execute=execute)
        except BlockingIOError:
            return {"state": "locked"}
        if execute:
            publish(root / "dispatch/loop-status.json", result, replace=True)
        return result
    if not execute:
        return tick(root, team)
    directory = root / "dispatch"
    try:
        with exclusive(directory / "continuation.lock"):
            result = tick(
                root,
                team,
                execute=True,
                adapter_pin=adapter_pin,
                binding_pin=binding_pin,
                priority_pin=priority_pin,
            )
            publish(directory / "continuation-status.json", result, replace=True)
        # Never hold the writer lock over model calls. A pinned first review
        # rechecks the unique child, signed source and ownership before each turn.
        if first_review_pin and result["state"] in ("drafted", "waiting_review"):
            from scripts import research_dawn_loop as loop

            try:
                scope = read(directory / "loop-policy.json", first_review_pin)["firstDraft"]
                if scope["parent"] != result.get("parent"):
                    return result
                review = loop.tick(root, team, first_review_pin, execute=True)
                if review.get("child") == result.get("child"):
                    publish(directory / "loop-status.json", review, replace=True)
                return review
            except BlockingIOError:
                return {"state": "locked"}
            except _REVIEW_ERRORS:
                return {"state": "review_conflict", "nextAction": "check_receipts"}
        return result
    except BlockingIOError:
        return {"state": "locked"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--team", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument(
        "--adapter-pin", help="SHA256 of the installed review + bridge sources"
    )
    parser.add_argument(
        "--binding-pin",
        help="Opt in to the registered frozen binding engine by manifest digest",
    )
    parser.add_argument(
        "--priority-pin", help="SHA256 of a single operator-approved diagnostic request"
    )
    parser.add_argument(
        "--loop-pin", help="SHA256 of dispatch/loop-policy.json, review only"
    )
    parser.add_argument(
        "--first-review-pin", help="Auto-review only the signed successor under this policy digest"
    )
    parser.add_argument("--hour-pin", help="Digest of one approved hour-format execution envelope")
    args = parser.parse_args()
    print(
        json.dumps(
            run(
                args.root.resolve(),
                args.team.resolve(),
                execute=args.execute,
                adapter_pin=args.adapter_pin,
                binding_pin=args.binding_pin,
                priority_pin=args.priority_pin,
                loop_pin=args.loop_pin,
                first_review_pin=args.first_review_pin,
                hour_pin=args.hour_pin,
            )
        )
    )


if __name__ == "__main__":
    main()
