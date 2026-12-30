"""Explicit work orders. Receipts by themselves never schedule work."""

from .client import check, digest, ident
from .ledger import now
from .notice import handoff, participants, receipt_hash


def dispatch(a, store, api, fields):
    """Route once to the existing native flow and track the manager separately."""
    key, team, cycle, name, flow = map(
        ident, (a.key, a.team, a.cycle, a.receipt, a.flow)
    )
    revision = int(a.revision)
    root, manager, reviewer, sender = participants(a.home, team)
    check(sender == reviewer, "reviewer_required")
    check(len(key) <= 64 and revision > 0, "invalid_order")
    check(
        isinstance(fields, dict) and all(isinstance(v, str) for v in fields.values()),
        "invalid_fields",
    )
    sha = receipt_hash(root, cycle, name)
    signature = digest([team, fields, flow, revision])
    prior = store.get("task", key)
    check(not prior or prior["signature"] == signature, "task_key_conflict")
    order = {
        "key": key,
        "team": team,
        "cycle": cycle,
        "receipt": name,
        "sha256": sha,
        "signature": signature,
        "manager": digest(manager),
    }
    # A second key must not duplicate a cycle's workflow, even after a timeout.
    slot = digest([team, cycle, flow])
    previous = store.get("order", slot)
    check(not previous or previous["identity"] == order, "cycle_order_conflict")
    check(
        not any(
            row["identity"]["key"] == key and row["identity"] != order
            for row in store.rows("order")
        ),
        "order_key_conflict",
    )
    if not previous:
        delivery = handoff(a, store, api)
        check(
            delivery["sha256"] == sha and delivery["state"] in ("stored", "received"),
            "invalid_handoff",
        )
        previous = store.put(
            "order",
            slot,
            {"identity": order, "delivery": delivery["id"], "created": now()},
        )
    # The existing task ledger persists an uncertain submission before any POST.
    task = store.start(api, key, team, fields, flow, revision)
    return status(previous, store, task)


def status(order, store, task):
    key = order["identity"]["key"]
    delivery = store.get("handoff", order["delivery"])
    receipt = delivery["state"] if delivery else "missing"
    elapsed = now() - order["created"]
    state = task["state"] if task else "not_submitted"
    sessions = len(task["sessions"]) if task else 0
    return {
        "key": key,
        "team": order["identity"]["team"],
        "cycle": order["identity"]["cycle"],
        "managerReceipt": receipt,
        "managerOverdue": receipt != "received" and elapsed >= 300,
        "workflow": state,
        "run": task.get("run") if task else None,
        "step": task.get("step") if task else None,
        "memberSessions": sessions,
        "startOverdue": not sessions
        and state in ("submitted", "running")
        and elapsed >= 300,
        "review": (task or {}).get("review"),
    }


def report(store):
    return [
        status(row, store, store.get("task", row["identity"]["key"]))
        for row in store.rows("order")
    ]


def patrol_orders(store):
    for order in report(store):
        if order["workflow"] == "not_submitted" or order["startOverdue"]:
            issue = "workflow_not_started"
        elif order["managerOverdue"]:
            issue = "manager_unread"
        else:
            issue = ""
        store.mark("order/" + order["key"], issue)
