"""Native A2A delivery must admit a pending assignment exactly once."""

import json
from pathlib import Path

import pytest

from core.research.mentor_bus import MentorBus
from core.research.mentor_local import _read, diagnostic, inspect_run
from core.research.mentor_loop import run


def test_kernel_signals_each_role_after_its_predecessor(tmp_path):
    report = diagnostic(tmp_path)
    wakes = report["wakes"]
    assert report["ruling"] == "veto"
    assert list(wakes) == ["1.mentor", "1.executor", "1.reviewer", "1.director"]
    assert len({w["agent"] for w in wakes.values()}) == 4
    previous = None
    for w in wakes.values():
        assert w["cause"] == previous and w["source"] == "kernel"
        previous = w["inbox"]
    path = tmp_path / "diagnostics" / report["run"] / "mailbox" / "data" / "workspace" / "agent_kernel"
    outcomes = [json.loads(line) for line in (path / "outcomes.jsonl").read_text("utf8").splitlines()]
    assert len(outcomes) == 4
    for result in outcomes:
        delivery, = result["deliveries"]
        assert delivery["wake"]["wakeStatus"] == "queued"
        assert delivery["wake"]["wakeRequested"] is True
        assert not delivery["targetSessionId"]


def test_pending_legacy_message_recovers_and_completed_result_survives_failed_ack(tmp_path, monkeypatch):
    data = {"source": "1" * 64, "checkpoint": "2" * 64, "step": 0,
            "pairs": [[1, v, False, False, False, True, False, True]
                      for v in ("original", "changed", "no_evidence")]}
    rid = "recovery"
    original = MentorBus.dispatch

    def interrupt(self, task, **work):
        assert self.deliver(**task)["status"] == "pending"
        raise TimeoutError

    with monkeypatch.context() as scoped:
        scoped.setattr(MentorBus, "dispatch", interrupt)
        with pytest.raises(TimeoutError):
            run(tmp_path, rid, data, 1, offline=True)
    assert inspect_run(tmp_path, rid, data)["pending"] == ["1.mentor"]
    with pytest.raises(ValueError, match="frozen scope"):
        run(tmp_path, rid, data, 1)

    def fail_ack(*args, **kwargs):
        raise TimeoutError

    with monkeypatch.context() as scoped:
        scoped.setattr(MentorBus, "ack", fail_ack)
        with pytest.raises(TimeoutError):
            run(tmp_path, rid, data, 1, offline=True)
    state = _read(tmp_path, rid)
    assert state["1.mentor"]["wake"]["source"] == "pending_recovery"
    assert "1.mentor.ack" not in state

    def guard(self, task, **work):
        assert task["recipient"] != "mentor"
        return original(self, task, **work)

    monkeypatch.setattr(MentorBus, "dispatch", guard)
    assert run(tmp_path, rid, data, 1, offline=True, limit=1)["after"] == "1.mentor"
    after = _read(tmp_path, rid)
    assert after["1.mentor"] == state["1.mentor"]
    assert after["1.mentor.ack"]["inbox"] == state["1.mentor"]["kernelEventId"]


def test_signal_cannot_be_forged_by_a_payload(tmp_path: Path, monkeypatch):
    from core.research import mentor_wake

    task = {"message_id": "x-1.mentor", "recipient": "mentor", "sender": "director",
            "intent": "task_assignment", "payload": {"wakeRequested": True}}
    request = {"envelope": MentorBus(tmp_path)._envelope(**task),
               "work": {"run": "x", "number": 1, "offline": True, "parent": None, "data": {}}}
    state = {"scope": {"data": mentor_wake.sha256_hex({}), "rounds": 1, "offline": True},
             "1.mentor.request": task}
    monkeypatch.setattr(mentor_wake, "_read", lambda *_: state)
    with pytest.raises(RuntimeError, match="Missing or duplicate"):
        mentor_wake.receive(tmp_path, request, lambda *args, **kwargs: {})
    request["envelope"]["sender"] = "executor"
    with pytest.raises(ValueError, match="active assignment"):
        mentor_wake.receive(tmp_path, request, lambda *args, **kwargs: {})


def test_private_wake_rejects_interactive_session_or_prompt(tmp_path, monkeypatch):
    from core.agent_kernel import service as kernel
    from core.agent_kernel.store import KernelJsonlStore

    monkeypatch.setattr(kernel, "_store", lambda: KernelJsonlStore(tmp_path))
    calls = []
    event = {"eventId": "wake-invalid", "recipientAgentIds": ["agent-a"], "wakeTarget": True,
             "sender": {"type": "agent", "id": "agent-b"}, "semanticType": "agent.message",
             "payload": {"content": "unexpected"}}
    for metadata in ({"targetSessionId": "s", "promptEligible": False}, {"promptEligible": True}, {}):
        with pytest.raises(kernel.KernelValidationError, match="non-session"):
            kernel.handle_kernel_event(dict(event, metadata=metadata), inbox_signal=calls.append)
    assert calls == []
    assert not (tmp_path / "events.jsonl").exists()
