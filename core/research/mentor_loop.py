"""Receipt-driven local mentor worker. The ledger is authoritative, the inbox wakes one role."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from core.infrastructure.file_lock import cross_process_file_lock

from .mentor_bus import MentorBus
from .mentor_experiment import check_evidence, execute, paired_metrics
from .mentor_ledger import MentorLedger
from .workflow.contracts import sha256_hex

_ROLES = ("mentor", "executor", "reviewer", "director")
_METHODS = ("linear", "residual", "gated")


def verify_input(data):
    if set(data) != {"source", "checkpoint", "step", "pairs"} or type(data["step"]) is not int:
        raise ValueError("input must contain anonymous observations only")
    paired_metrics(data)


def decide(bundle, proposal, review, director):
    """A director can decline a qualified toy candidate but cannot override a veto."""
    evidence = bundle["result"]["receipt"]["evidenceHash"]
    threads = {proposal["thread"], review["thread"], director["thread"]}
    if not all(threads) or len(threads) != 3:
        raise ValueError("independent sessions required")
    if review["evidence"] != evidence or sha256_hex(proposal["answer"]) != bundle["contract"]["proposalDigest"]:
        raise ValueError("stale review or proposal")
    if director.get("evidence") != evidence:
        raise ValueError("director evaluated different evidence")
    gate = check_evidence(bundle)
    if gate == "veto" or review["answer"]["decision"] != "accept":
        return "veto"
    if gate == "analysis_only":
        return "finding"
    return "inherit" if director["answer"]["decision"] in ("inherit", "inherit_stop") else "archive"


def _payload(role, number, record, context):
    prefix = f"{number}."
    if role == "mentor":
        return context
    proposal = record[prefix + "mentor"]["answer"]
    if role == "executor":
        return {"proposal": proposal, "parent": context["parent"], "data": context["data"]}
    bundle = record[prefix + "executor"]
    result = bundle["result"]
    report = {"kind": context["scope"],
              "method": proposal["method"], "evidence": result["receipt"]["evidenceHash"],
              "gate": check_evidence(bundle)}
    if "matched" in bundle["artifact"]:
        report["matched"] = bundle["artifact"]["matched"]
    if proposal["method"] != "paired":
        report["splitRule"] = ("Mentor and director counts are development only. Reviewer tests blind scores. "
                               "Counts across splits are not expected to match. No blind scores in feedback.")
        checkpoint = bundle["artifact"]["checkpoint"]["sha256"]
        for i in range(1, number):
            earlier = record[f"{i}.executor"]["artifact"]["checkpoint"]
            if earlier and earlier["sha256"] == checkpoint:
                report["duplicateOfRound"] = i
                report["gate"] = "veto"
                break
    if role == "reviewer":
        if "item_scores" in bundle["artifact"]:
            report["development"] = bundle["artifact"]["development_metrics"]
            report["itemBits"] = bundle["artifact"]["item_scores"]
            report["bitKey"] = "Same index within split. 1 = conflict for mask, correct for model."
            report["blind"] = result["metrics"]
        else:
            report["metrics"] = result["metrics"]
        return dict(report, claim=proposal["reason"], prediction=proposal["next_question"],
                    rule="Synthetic promotion requires strict gain over parent and linear control, no old loss. "
                         "Paired cap_exact_p is descriptive only. Same-group variants are dependent.")
    return dict(report, next_scope="synthetic binary recall only, no further Dawn observations",
                review=record[prefix + "reviewer"]["answer"],
                development=bundle["artifact"].get("development_metrics", result["metrics"]),
                remaining=context["remaining"])


def _options(role, number, payload):
    if role == "mentor":
        return ["paired"] if number == 1 else list(_METHODS)
    if role == "reviewer":
        return ["accept", "veto"]
    options = ["stop"]
    if payload["remaining"]:
        options.insert(0, "continue")
    if payload["gate"] == "eligible" and payload["review"]["decision"] == "accept":
        options.append("inherit" if payload["remaining"] else "inherit_stop")
    return options


def _process(run_id, number, role, message, data, parent, turns):
    payload = message["payload"]
    if role == "executor":
        if payload["data"] != sha256_hex(data) or payload["parent"] != sha256_hex(parent):
            raise ValueError("input changed during dispatch")
        return execute(run_id, number, payload["proposal"], data, parent)
    options = _options(role, number, payload)
    result = turns(role, payload, options)
    choice = result["answer"]["method" if role == "mentor" else "decision"]
    if choice not in options:
        raise ValueError("choice outside allowed role or evidence scope")
    if role in ("reviewer", "director"):
        result["evidence"] = payload["evidence"]
    return result


def _drive(ledger, bus, run_id, data, rounds, offline, limit):
    events = ledger.events()
    state = {event["key"]: event["data"] for event in events}

    def save(key, kind, value):
        ledger.append(key, kind, value, expected=len(state))
        state[key] = value

    config = {"rounds": rounds, "data": sha256_hex(data), "schema": 1}
    if offline:
        config["offline"] = True
    if "scope" not in state:
        save("scope", "scope_frozen", config)
    if config != state["scope"]:
        raise ValueError("run input or budget differs from frozen scope")
    if "finished" in state:
        return state["finished"]
    parent = None
    feedback = {"question": "Audit paired 0/64-step correctness, first token and truncation. Check group-level reversals."}
    completed = 0
    for number in range(1, rounds + 1):
        context = dict(feedback, remaining=rounds-number, data=config["data"], parent=sha256_hex(parent),
                       scope="paired replay of anonymized observations, not a new inference" if number == 1 else
                       "synthetic binary recall, linear control; development only. Avoid identical method/rate repeats.")
        prefix = f"{number}."
        for i, role in enumerate(_ROLES):
            key = prefix + role
            if key + ".ack" in state:
                continue
            assignment = key + ".request"
            if assignment not in state:
                save(assignment, "assignment_pending", {
                    "message_id": f"{run_id}-{key}", "sender": _ROLES[i-1], "recipient": role,
                    "intent": "decision_request" if role == "director" else "task_assignment",
                    "payload": _payload(role, number, state, context)})
            task = state[assignment]
            if role in {"reviewer", "director"}:
                bundle = state[prefix + "executor"]
                check_evidence(bundle)
                if task["payload"]["evidence"] != bundle["result"]["receipt"]["evidenceHash"]:
                    raise ValueError("stale assignment evidence")
            if key not in state:
                value = bus.dispatch(task, run_id=run_id, number=number, data=data,
                                     parent=parent, offline=offline)
                if not value["kernelEventId"] or value["wake"]["inbox"] != value["kernelEventId"]:
                    raise ValueError("unbound wake receipt")
                save(key, "work_completed", value)
            ack = bus.ack(message_id=task["message_id"], recipient=role)
            if ack["status"] != "consumed" or ack["inboxMessageId"] != state[key]["kernelEventId"]:
                raise RuntimeError("inbox acknowledgment pending")
            save(key + ".ack", "message_consumed", {"inbox": ack["inboxMessageId"]})
            completed += 1
            if completed == limit:
                return {"status": "paused", "after": key}
        proposal, bundle, review, director = [state[prefix + role] for role in _ROLES]
        # Pre-migration directors were linked through their immutable inbox assignment.
        bound = state[prefix + "director.request"]["payload"]
        if bound["review"] != review["answer"] or bound["evidence"] != review["evidence"]:
            raise ValueError("director assignment mismatch")
        director = {"evidence": bound["evidence"], **director}
        ruling = decide(bundle, proposal, review, director)
        if bound["gate"] == "veto":
            ruling = "veto"
        if ruling == "inherit":
            parent = bundle["artifact"]["checkpoint"]
        action = director["answer"]["decision"]
        decision = {"ruling": ruling, "action": action, "parent": sha256_hex(parent),
                    "evidence": review["evidence"], "round": number}
        if prefix + "decision" not in state:
            save(prefix + "decision", "decision_committed", decision)
        if state[prefix + "decision"] != decision:
            raise ValueError("inconsistent decision")
        if action in ("stop", "inherit_stop") or number == rounds:
            break
        feedback = {"question": director["answer"]["next_question"], "ruling": ruling,
                    "priorMethod": proposal["answer"]["method"], "priorRate": proposal["answer"]["rate"],
                    "development": bundle["artifact"].get("development_metrics", bundle["result"]["metrics"])}
    summary = {"status": "finished", "run": run_id, "rounds": number, "parent": sha256_hex(parent),
               "lastQuestion": director["answer"]["next_question"], "productionPromotion": False}
    save("finished", "research_finished", summary)
    return summary


def run(root, run_id, data, rounds=3, *, offline=False, limit=None):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", run_id) or not 1 <= rounds <= 20:
        raise ValueError("invalid run ID or round count")
    verify_input(data)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with cross_process_file_lock(root / run_id, timeout=2):
        ledger = MentorLedger(root, run_id)
        try:
            return _drive(ledger, MentorBus(root / "mailbox"), run_id, data, rounds, offline, limit)
        finally:
            ledger.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--pause-after", type=int)
    args = parser.parse_args()
    body = args.input.read_bytes()
    if hashlib.sha256(body).hexdigest() != args.sha256:
        raise ValueError("source bytes differ from the requested identity")
    print(json.dumps(run(args.root.resolve(), args.run, json.loads(body), args.rounds,
                         limit=args.pause_after), ensure_ascii=False))


if __name__ == "__main__":
    main()
