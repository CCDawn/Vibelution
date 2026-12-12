"""One isolated, event-driven A2A receiver. Nothing runs on ordinary inbox writes."""

from __future__ import annotations

import json
import os
from queue import SimpleQueue

from .mentor_codex import codex_turn
from .mentor_local import _fixture_turn, _read
from .mentor_loop import _ROLES, _process
from .workflow.contracts import sha256_hex


def receive(root, request, deliver):
    """Take exactly one pending assignment, after native delivery releases its locks."""
    envelope, work = request["envelope"], request["work"]
    run_id, number = work["run"], work["number"]
    role = envelope["recipient"]
    key = f"{number}.{role}"
    state = _read(root.parent, run_id)
    task = state[key + ".request"]
    scope = state["scope"]
    if (key in state or key + ".ack" in state or not 1 <= number <= scope["rounds"]
            or work["offline"] != scope.get("offline", False)
            or scope["data"] != sha256_hex(work["data"])
            or task["message_id"] != f"{run_id}-{key}" or task["message_id"] != envelope["messageId"]
            or task["recipient"] != role or task["sender"] != _ROLES[_ROLES.index(role) - 1]
            or any(task[k] != envelope[k] for k in ("intent", "sender", "payload"))):
        raise ValueError("Wake does not match the active assignment")
    prior = _ROLES[_ROLES.index(role) - 1]
    previous = f"{number - (role == 'mentor')}.{prior}"
    predecessor = None if key == "1.mentor" else state[previous + ".ack"]["inbox"]
    if key == "1.mentor" and scope.get("mode") == "micro":
        from .mentor_agenda import parent_cause

        link = work["data"].get("commission", {})
        if link != envelope["payload"].get("commission", {}):
            raise ValueError("agenda message mismatch")
        if link:
            agenda = _read(root.parent, "agenda-" + link["agenda"])
            issued = agenda.get(f"{link['index']}.issue")
            if "finished" in agenda or issued != {"run": run_id, "link": link}:
                raise ValueError("missing active commission")
        predecessor = parent_cause(root.parent, link)
    signals = SimpleQueue()
    receipt = deliver("wake", root, envelope, signal=signals.put)
    if "conflict" in receipt:
        return receipt
    if signals.qsize() != 1:
        raise RuntimeError("Missing or duplicate inbox wake")
    message = signals.get_nowait()
    if (receipt["status"] != "pending" or message["status"] != "pending"
            or message["messageId"] != receipt["inboxMessageId"]
            or message["targetAgentId"] != receipt["recipientAgentId"]
            or message["metadata"]["kernelEventId"] != receipt["kernelEventId"]
            or message["targetSessionId"] or message["promptEligible"]):
        raise ValueError("Wake receipt mismatch")
    delivered = json.loads(message["content"])
    if delivered != envelope:
        raise ValueError("Wake body mismatch")
    turns = _fixture_turn if work["offline"] else codex_turn
    if scope.get("mode") == "micro":
        from .mentor_micro import on_message

        value = on_message(root.parent.parent, run_id, role, delivered["payload"], work["data"])
    else:
        value = _process(run_id, number, role, delivered, work["data"], work["parent"], turns)
    value["kernelEventId"] = receipt["kernelEventId"]
    value["wake"] = {
        "agent": receipt["recipientAgentId"], "inbox": receipt["inboxMessageId"],
        "cause": predecessor, "source": "pending_recovery" if receipt["recovered"] else "kernel",
        "pid": os.getpid(), "task": receipt["kernelTaskId"],
    }
    return value
