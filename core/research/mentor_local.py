"""Local controls. Status is read-only; checks never use the research mailbox."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from .mentor_experiment import check_evidence
from .mentor_loop import run, verify_input
from .workflow.contracts import sha256_hex


def _read(root, run_id):
    uri = (root / "mentor-workflow.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        rows = db.execute(
            "SELECT payload_json FROM workflow_events WHERE run_id=? ORDER BY sequence", (run_id,)
        )
        events = [json.loads(row[0]) for row in rows]
    state = {e["key"]: e["data"] for e in events}
    if not state or len(events) != len(state):
        raise ValueError("missing or inconsistent run")
    return state


def inspect_run(root, run_id, data):
    verify_input(data)
    state = _read(root, run_id)
    scope = state["scope"]
    if scope["data"] != sha256_hex(data):
        raise ValueError("input differs from frozen scope")
    pending = []
    reviews = {}
    for key, value in state.items():
        if key.endswith(".request") and key.removesuffix(".request") + ".ack" not in state:
            pending.append(key.removesuffix(".request"))
        if key.endswith(".executor"):
            check_evidence(value)
            if value["contract"]["dataHash"] != scope["data"]:
                raise ValueError("executor used different observations")
        if key.endswith(".reviewer"):
            reviews[key] = value["answer"]["decision"]
    wakes = {k: v["wake"] for k, v in state.items() if "wake" in v}
    for key, wake in wakes.items():
        if (wake["inbox"] != state[key]["kernelEventId"]
                or (key + ".ack" in state and wake["inbox"] != state[key + ".ack"]["inbox"])):
            raise ValueError("wake and acknowledgment differ")
    decisions = [v for k, v in state.items() if k.endswith(".decision")]
    return {"run": run_id, "events": len(state), "rounds": scope["rounds"], "wakes": wakes,
            "decisions": decisions,
            "acks": sum(k.endswith(".ack") for k in state), "pending": pending, "reviews": reviews,
            "finished": "finished" in state, "productionPromotion": False}


def _fixture_turn(role, payload, options):
    answer = {"reason": "offline diagnostic", "next_question": "stop"}
    if role == "mentor":
        answer.update(method="paired", rate=0.02)
    else:
        answer["decision"] = "veto" if role == "reviewer" else "stop"
    return {"thread": "fixture-" + role, "answer": answer}


def diagnostic(home, *, online=False):
    """Exercise real local storage and kernel with three invented pairs. No model weights."""
    run_id = "check-" + uuid4().hex[:12]
    root = home / "diagnostics" / run_id
    data = {"source": "0" * 64, "checkpoint": "0" * 64, "step": 0,
            "pairs": [[1, v, False, False, True, False, False, True]
                      for v in ("original", "changed", "no_evidence")]}
    paused = run(root, run_id, data, 1, offline=not online, limit=2)
    before = _read(root, run_id)
    if paused != {"status": "paused", "after": "1.executor"}:
        raise RuntimeError("diagnostic failed to pause")
    run(root, run_id, data, 1, offline=not online)
    after = _read(root, run_id)
    report = inspect_run(root, run_id, data)
    if (not report["finished"] or report["acks"] != 4 or len(report["wakes"]) != 4 or report["pending"]
            or any(after[k] != v for k, v in before.items())
            or (not online and after["1.decision"]["ruling"] != "veto")):
        raise RuntimeError("diagnostic failed to resume or settle")
    report.update(mode="codex" if online else "offline", resumed=True,
                  ruling=after["1.decision"]["ruling"], syntheticInput=True)
    (root / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "check", "codex-check", "resume", "audit"))
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("--run")
    parser.add_argument("--sha256")
    args = parser.parse_args()
    home = args.home.resolve()
    if args.action in {"check", "codex-check"}:
        report = diagnostic(home, online=args.action == "codex-check")
    else:
        body = (home / "inputs" / "paired.json").read_bytes()
        if hashlib.sha256(body).hexdigest() != args.sha256:
            raise ValueError("research input hash mismatch")
        data = json.loads(body)
        root = home / "state"
        if args.action == "audit":
            # One separate, idempotent follow-up. Never extend a director's stopped campaign.
            args.run = args.run + "-audit"
            run(root, args.run, data, 1)
        report = inspect_run(root, args.run, data)
        if args.action == "resume" and not report["finished"]:
            run(root, args.run, data, report["rounds"])
            report = inspect_run(root, args.run, data)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
