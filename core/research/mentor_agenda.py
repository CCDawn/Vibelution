"""Commission independent studies from accepted director receipts, without a timer."""

from __future__ import annotations

import re

from core.infrastructure.file_lock import cross_process_file_lock

from .mentor_ledger import MentorLedger
from .mentor_local import _read
from .workflow.contracts import sha256_hex

DELAYS = (1, 2, 4, 8, 12, 16)


def choices(data):
    """Never reuse a task/delay pair in the chain or recent research memory."""
    from .mentor_micro import TASKS

    history = data["memory"]["notes"]
    used = {(n["development"].get("task"), n["development"].get("ticks")) for n in history}
    return {
        task: [t for t in DELAYS if (task, t) not in used]
        for task in TASKS if any((task, t) not in used for t in DELAYS)
    }


def outlook(data, proposal, review):
    """The decision about another study is independent of promotion."""
    from .mentor_micro import TASKS

    link = data["commission"]
    other = {t: TASKS[t] for t in choices(data) if t != proposal["task"]}
    reason = None
    if review["decision"] != "accept":
        reason = "veto"
    elif link["remaining"] == 0:
        reason = "budget"
    elif len(data["memory"]["excluded"]) + 96 > 6**4:
        reason = "samples"
    elif not other:
        reason = "topics"
    return {"remaining": link["remaining"], "stopReason": reason, "eligible": {} if reason else other}


def parent_cause(root, link):
    """Validate the originating director vote again inside the recipient process."""
    if not link.get("parent"):
        return None
    s = _read(root, link["parent"])
    previous = s["scope"]["snapshot"]["commission"]
    director = s["1.director"]
    token = director["kernelEventId"]
    if (
        previous["agenda"] != link["agenda"]
        or previous["remaining"] != link["remaining"] + 1
        or previous["index"] + 1 != link["index"]
        or s["finished"]["run"] != link["parent"]
        or s["finished"]["ruling"] not in ("negative", "screen_pass")
        or s["1.reviewer"]["answer"]["decision"] != "accept"
        or director["answer"]["next_task"] != link["task"]
        or link["task"] == "stop"
        or director["answer"]["next_question"] != link["question"]
        or not director["evidence"] == s["finished"]["evidence"] == link["evidence"]
        or not token == s["1.director.ack"]["inbox"] == link["inbox"]
    ):
        raise ValueError("invalid commissioning receipt")
    return token


def settlement(root, rid, link):
    s = _read(root, rid)
    data = s["scope"]["snapshot"]
    mentor = s["1.mentor"]
    director = s["1.director"]
    review = s["1.reviewer"]["answer"]
    proposal = mentor["answer"]
    policy = outlook(data, proposal, review)
    answer = director["answer"]
    target = answer["next_task"]
    if (
        data["commission"] != link
        or s["scope"]["data"] != sha256_hex(data)
        or s["finished"]["run"] != rid
        or s["finished"]["evidence"] != director["evidence"]
        or s["1.director.ack"]["inbox"] != director["kernelEventId"]
        or mentor["wake"]["cause"] != parent_cause(root, link)
        or proposal["ticks"] not in choices(data).get(proposal["task"], [])
        or (target != "stop" and (target not in policy["eligible"] or not answer["next_question"].strip()))
    ):
        raise ValueError("invalid agenda decision")
    if link.get("parent") and (
        proposal["task"] != link["task"]
        or proposal["memory"] != link["parent"] + "/1"
        or mentor["memoryEvidence"] != link["evidence"]
    ):
        raise ValueError("unbound child study")
    return {
        "run": rid, "topic": proposal["question"], "task": proposal["task"],
        "ticks": proposal["ticks"], "memory": proposal["memory"],
        "evidence": director["evidence"], "ruling": s["finished"]["ruling"],
        "inbox": director["kernelEventId"], "cause": mentor["wake"]["cause"],
        "next": target, "question": answer["next_question"], "reason": answer["reason"],
        "stop": (policy["stopReason"] or "director") if target == "stop" else None,
    }


def agenda_status(home, name):
    s = _read(home / "state", "agenda-" + name)
    return {
        "agenda": name, "limit": s["scope"]["limit"],
        "issued": [v["run"] for k, v in s.items() if k.endswith(".issue")],
        "studies": [v for k, v in s.items() if k.endswith(".settled")],
        "finished": s.get("finished"),
    }


def agenda(home, dawn, name, limit):
    from .mentor_micro import study

    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,17}", name) or type(limit) is not int or not 1 <= limit <= 6:
        raise ValueError("invalid agenda name or study limit")
    root = home / "state"
    key = "agenda-" + name
    with cross_process_file_lock(root / "micro-admission", timeout=2):
        ledger = MentorLedger(root, key)
        try:
            state = {e["key"]: e["data"] for e in ledger.events()}

            def record(label, kind, item):
                if label not in state:
                    ledger.append(label, kind, item, expected=len(state))
                    state[label] = item
                if item != state[label]:
                    raise ValueError("agenda scope or receipt changed")

            record("scope", "agenda_opened", {"mode": "agenda", "limit": limit, "dawn": str(dawn)})
            previous = None
            for i in range(1, limit + 1):
                rid = f"micro-auto-{name}-{i:02d}"
                link = {"agenda": name, "index": i, "remaining": limit - i}
                if previous:
                    link.update(parent=previous["run"], evidence=previous["evidence"],
                                inbox=previous["inbox"], question=previous["question"], task=previous["next"])
                    parent_cause(root, link)
                record(f"{i}.issue", "study_commissioned", {"run": rid, "link": link})
                study(home, dawn, rid, commission=link)
                previous = settlement(root, rid, link)
                record(f"{i}.settled", "study_received", previous)
                if previous["stop"]:
                    record("finished", "research_finished", {
                        "count": i, "reason": previous["stop"], "last": rid,
                        "productionPromotion": False,
                    })
                    break
        finally:
            ledger.close()
    return agenda_status(home, name)
