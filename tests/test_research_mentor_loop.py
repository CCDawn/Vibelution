"""Local bounded research worker recovery and evidence checks."""

import json
from contextlib import closing
from sqlite3 import connect

import pytest

from core.research.mentor_codex import _read_turn, _spec
from core.research.mentor_local import _fixture_turn, _read, inspect_run
from core.research.mentor_loop import decide, run


@pytest.fixture
def observations():
    return {"source": "a" * 64, "checkpoint": "b" * 64, "step": 10,
            "pairs": [[0, variant, False, False, False, True, False, True]
                      for variant in ("original", "changed", "no_evidence")]}


def test_reopen_during_assignment_and_veto(tmp_path, observations, monkeypatch):
    from core.research import mentor_loop

    class Bus:
        def __init__(self, root):
            self.root = root

        def dispatch(self, task, *, run_id, number, data, parent, offline):
            value = mentor_loop._process(run_id, number, task["recipient"], task, data, parent, turn)
            return dict(value, kernelEventId=task["message_id"], wake={"inbox": task["message_id"]})

        def ack(self, *, message_id, recipient):
            return {"status": "consumed", "inboxMessageId": message_id}

    monkeypatch.setattr(mentor_loop, "MentorBus", Bus)
    roles = []

    def turn(role, payload, options):
        response = _fixture_turn(role, payload, options)
        if role == "reviewer" and role not in roles:
            roles.append(role)
            raise TimeoutError
        roles.append(role)
        if role == "director":
            assert "inherit" not in options and "inherit_stop" not in options
            if payload["remaining"]:
                response["answer"]["decision"] = "continue"
        if role == "mentor" and "gated" in options:
            response["answer"]["method"] = "gated"
        return response

    def resume():
        return run(tmp_path, "resume", observations, 2)

    with pytest.raises(TimeoutError):
        resume()
    assert inspect_run(tmp_path, "resume", observations)["pending"] == ["1.reviewer"]
    with pytest.raises(ValueError, match="frozen scope"):
        run(tmp_path, "resume", observations, 1)
    before = _read(tmp_path, "resume")
    result = resume()
    assert resume() == result
    assert roles == ["mentor", "reviewer", "reviewer", "director", "mentor", "reviewer", "director"]
    state = _read(tmp_path, "resume")
    assert before["1.executor"] == state["1.executor"]
    assert state["2.decision"]["ruling"] == "veto"
    assert state["2.decision"]["parent"] == state["1.decision"]["parent"]
    assert result["productionPromotion"] is False
    with closing(connect(tmp_path / "mentor-workflow.sqlite3")) as db:
        assert db.execute("SELECT status FROM workflow_runs").fetchone() == ("succeeded",)
    bundle, proposal, review, director = [state["2." + k] for k in ("executor", "mentor", "reviewer", "director")]
    with pytest.raises(ValueError, match="independent"):
        decide(bundle, proposal, review, dict(director, thread=review["thread"]))
    with pytest.raises(ValueError, match="different evidence"):
        decide(bundle, proposal, review, dict(director, evidence="unrelated"))
    bundle["artifact"]["metrics"]["old_correct"] = -1
    with pytest.raises(ValueError, match="receipt"):
        decide(bundle, proposal, review, director)


def test_status_never_creates_a_run(tmp_path, observations):
    import sqlite3

    with pytest.raises(sqlite3.OperationalError):
        inspect_run(tmp_path, "missing", observations)
    assert not list(tmp_path.iterdir())


def test_codex_does_not_accept_tool_actions_or_unavailable_choices():
    schema = _spec("director", ["stop"])
    answer = {"decision": "inherit", "reason": "x", "next_question": "y"}
    events = [{"type": "thread.started", "thread_id": "t"},
              {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(answer)}},
              {"type": "turn.completed"}]

    def parse():
        return _read_turn("\n".join(map(json.dumps, events)), schema)

    with pytest.raises(ValueError, match="choice"):
        parse()
    events[1]["item"]["type"] = "command_execution"
    with pytest.raises(RuntimeError, match="tool action"):
        parse()


def test_codex_stop_can_end_without_a_question():
    def parse(decision, reason):
        answer = {"decision": decision, "reason": reason, "next_question": ""}
        events = [{"type": "thread.started", "thread_id": "t"},
                  {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(answer)}},
                  {"type": "turn.completed"}]
        return _read_turn("\n".join(map(json.dumps, events)), _spec("director", ["stop", "continue"]))

    assert parse("stop", "no follow-up")["answer"]["next_question"] == ""
    with pytest.raises(ValueError, match="next_question"):
        parse("continue", "new data")
    with pytest.raises(ValueError, match="reason"):
        parse("stop", "")


def test_reviewer_receives_separate_aligned_splits_and_duplicates_cannot_advance(tmp_path):
    from core.research.mentor_bus import MentorBus
    from core.research.mentor_experiment import execute
    from core.research.mentor_loop import _options, _payload

    proposal = {"method": "gated", "rate": 0.08, "reason": "development", "next_question": "test"}
    bundle = execute("signals", 2, proposal, {}, None)
    state = {"1.executor": {"artifact": {"checkpoint": None}}, "2.executor": bundle,
             "2.mentor": {"answer": proposal}, "2.reviewer": {"answer": {"decision": "accept"}}}
    ctx = {"scope": "synthetic", "remaining": 1}
    review = _payload("reviewer", 2, state, ctx)
    for split in ("development", "blind"):
        bits = review["itemBits"][split]
        assert bits["candidate"].count("1") == review[split]["candidate_correct"]
        assert bits["linear"].count("1") == review[split]["baseline_correct"]
        assert len(bits["conflict"]) == review[split]["total"]
    MentorBus(tmp_path)._envelope(message_id="r", sender="executor", recipient="reviewer",
                                  intent="task_assignment", payload=review)
    director = _payload("director", 2, state, ctx)
    assert "blind" not in director and "itemBits" not in director
    state.update({"3.executor": bundle, "3.mentor": state["2.mentor"], "3.reviewer": state["2.reviewer"]})
    duplicate = _payload("director", 3, state, {"scope": "synthetic", "remaining": 0})
    assert duplicate["gate"] == "veto" and duplicate["duplicateOfRound"] == 2
    assert _options("director", 3, duplicate) == ["stop"]
