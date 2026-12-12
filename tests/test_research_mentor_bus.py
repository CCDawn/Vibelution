from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from core.research.mentor_bus import MentorBus


def test_mentor_bus_delivers_recovers_and_acknowledges_native_inbox(tmp_path):
    root = tmp_path / "bus"
    message = {
        "message_id": "round:1/check",
        "sender": "researcher",
        "recipient": "reviewer",
        "intent": "review_requested",
        "payload": {"evidence": [{"name": "对照", "scores": [0, 1]}], "passed": True},
    }
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(MentorBus(root).deliver, **message)
        second = executor.submit(MentorBus(root).deliver, **message)
        receipt = first.result()
        assert second.result() == receipt
    assert receipt["messageId"] == message["message_id"]
    assert receipt["recipient"] == message["recipient"]
    assert receipt["intent"] == message["intent"]
    assert receipt["payload"] == message["payload"]
    assert receipt["status"] == "pending"

    bus = MentorBus(root)
    assert bus.deliver(**message) == receipt
    with pytest.raises(ValueError, match="already belongs"):
        bus.deliver(**{**message, "payload": {"different": True}})
    with pytest.raises(ValueError, match="already belongs"):
        bus.ack(message_id=message["message_id"], recipient=message["sender"])

    acknowledged = bus.ack(message_id=message["message_id"], recipient=message["recipient"])
    assert acknowledged == {**receipt, "status": "consumed"}
    assert bus.ack(message_id=message["message_id"], recipient=message["recipient"]) == acknowledged
    assert bus.deliver(**message) == acknowledged

    workspace = root / "data" / "workspace"
    kernel_records = workspace / "agent_kernel" / "events.jsonl"
    index = kernel_records.with_name("index.json")
    index.rename(index.with_suffix(".saved"))
    assert bus.deliver(**message) == acknowledged

    rows = [json.loads(line) for line in kernel_records.read_text(encoding="utf-8").splitlines()]
    assert [(row["eventId"], row["deliveryPolicy"]["wakeTarget"]) for row in rows] == [
        (receipt["kernelEventId"], False)
    ]
    outcome_stream = kernel_records.with_name("outcomes.jsonl")
    outcome = json.loads(outcome_stream.read_text(encoding="utf-8"))
    assert outcome["taskId"] == receipt["kernelTaskId"]
    assert outcome["status"] == "succeeded"
    assert outcome["deliveries"][0]["wake"]["wakeStatus"] == "not_requested"
    inbox_files = list(workspace.rglob("agent_inbox_messages.jsonl"))
    assert len(inbox_files) == 1
    inbox = [json.loads(line) for line in inbox_files[0].read_text(encoding="utf-8").splitlines()]
    assert len(inbox) == 1
    assert inbox[0]["messageId"] == receipt["inboxMessageId"]
    assert inbox[0]["status"] == "consumed"
    assert inbox[0]["consumedAt"]
    assert inbox[0]["targetSessionId"] == inbox[0]["consumedBySessionId"] == ""
    assert inbox[0]["promptEligible"] is False


def test_mentor_bus_rejects_oversized_payload_before_creating_state(tmp_path):
    root = tmp_path / "bus"
    with pytest.raises(ValueError, match="6000-byte envelope limit"):
        MentorBus(root).deliver(
            message_id="large", sender="researcher", recipient="reviewer",
            intent="review_requested", payload={"text": "界" * 2200},
        )
    assert not root.exists()