"""Exercise commissioning with real Workflow Ledgers and no model or network."""

from copy import deepcopy

import pytest

from core.research import mentor_agenda as a, mentor_micro as micro
from core.research.mentor_ledger import MentorLedger
from core.research.mentor_local import _read
from core.research.workflow.contracts import sha256_hex


def snapshot(link):
    return {"commission": link, "memory": {"notes": [], "excluded": []}}


@pytest.mark.parametrize("reason", ["veto", "budget", "samples", "topics"])
def test_outlook_blocks_unsafe_commissions(reason):
    data = snapshot({"remaining": 0 if reason == "budget" else 2})
    if reason == "samples":
        data["memory"]["excluded"] = [0] * 1248
    if reason == "topics":
        data["memory"]["notes"] = [
            {"development": {"task": t, "ticks": d}} for t in ("last", "equal") for d in a.DELAYS
        ]
    view = a.outlook(data, {"task": "first"}, {"decision": "veto" if reason == "veto" else "accept"})
    assert view["stopReason"] == reason
    assert view["eligible"] == {}


def test_no_recent_repeat_or_same_task():
    data = snapshot({"remaining": 1})
    data["memory"]["notes"] = [{"development": {"task": "last", "ticks": 8}}]
    assert 8 not in a.choices(data)["last"]
    assert "first" not in a.outlook(data, {"task": "first"}, {"decision": "accept"})["eligible"]


@pytest.mark.parametrize("name,limit", [("../x", 1), ("task", 7), ("q", 0), ("q", True)])
def test_invalid_limits_never_open_ledger(tmp_path, name, limit):
    with pytest.raises(ValueError):
        a.agenda(tmp_path, tmp_path, name, limit)
    assert not list(tmp_path.iterdir())


def test_no_bypass_of_admission(tmp_path):
    with pytest.raises(ValueError, match="agenda"):
        micro.study(tmp_path, tmp_path, "micro-auto-demo-01")


def fake_study(home, dawn, rid, *, commission):
    link = commission
    root = home / "state"
    ledger = MentorLedger(root, rid)
    try:
        if ledger.events():
            return
        first = link["index"] == 1
        data = snapshot(link)
        log = {
            "scope": {"snapshot": data, "data": sha256_hex(data)},
            "1.mentor": {
                "answer": {"question": "why", "task": link.get("task", "first"), "ticks": 2,
                           "memory": "older/1" if first else link["parent"] + "/1"},
                "memoryEvidence": link.get("evidence"), "wake": {"cause": link.get("inbox")},
            },
            "1.reviewer": {"answer": {"decision": "accept"}},
            "1.director": {
                "answer": {"next_task": "equal" if first else "stop", "next_question": "compare", "reason": "test"},
                "kernelEventId": "inbox-" + rid, "evidence": rid,
            },
            "1.director.ack": {"inbox": "inbox-" + rid},
            "finished": {"run": rid, "ruling": "negative", "evidence": rid},
        }
        for i, (key, value) in enumerate(log.items()):
            ledger.append(key, "research_finished" if key == "finished" else "test", value, expected=i)
    finally:
        ledger.close()


def test_resume_after_child_commission_without_duplicate_or_budget_change(tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir()

    def interrupted(*args, commission):
        if commission["index"] == 2:
            raise InterruptedError
        fake_study(*args, commission=commission)

    monkeypatch.setattr(micro, "study", interrupted)
    with pytest.raises(InterruptedError):
        a.agenda(tmp_path, tmp_path, "demo", 2)
    before = _read(root, "agenda-demo")
    assert "2.issue" in before and "2.settled" not in before
    monkeypatch.setattr(micro, "study", fake_study)
    result = a.agenda(tmp_path, tmp_path, "demo", 2)
    assert result["finished"]["reason"] == "budget"
    assert len(result["studies"]) == 2
    assert result["studies"][1]["cause"] == result["studies"][0]["inbox"]
    assert a.agenda(tmp_path, tmp_path, "demo", 2) == result
    with pytest.raises(ValueError, match="scope"):
        a.agenda(tmp_path, tmp_path, "demo", 3)
    for field in ("inbox", "evidence", "task", "question"):
        link = deepcopy(before["2.issue"]["link"])
        link[field] = "forged"
        with pytest.raises(ValueError, match="receipt"):
            a.parent_cause(root, link)

def test_director_can_stop_early_and_veto_cannot_be_overridden(tmp_path, monkeypatch):
    (tmp_path / "state").mkdir()

    def stop(home, dawn, rid, *, commission):
        assert commission["index"] == 1
        real = MentorLedger.append

        def replace_vote(self, key, kind, data, expected):
            if key == "1.director":
                data["answer"]["next_task"] = "stop"
            return real(self, key, kind, data, expected)

        with monkeypatch.context() as m:
            m.setattr(MentorLedger, "append", replace_vote)
            fake_study(home, dawn, rid, commission=commission)

    monkeypatch.setattr(micro, "study", stop)
    result = a.agenda(tmp_path, tmp_path, "early", 3)
    assert result["finished"]["reason"] == "director"
    assert result["issued"] == ["micro-auto-early-01"]

    link = {"agenda": "bad", "index": 1, "remaining": 1}
    fake_study(tmp_path, tmp_path, "bad", commission=link)
    state = _read(tmp_path / "state", "bad")
    state["1.reviewer"]["answer"]["decision"] = "veto"
    monkeypatch.setattr(a, "_read", lambda *_: state)
    with pytest.raises(ValueError, match="agenda decision"):
        a.settlement(tmp_path / "state", "bad", link)


def test_followup_topic_is_bound_to_parent_and_single_screen():
    data = snapshot({"parent": "micro-p", "task": "last"})
    data["cards"] = {}
    data["memory"]["negativeIds"] = []
    assignment = micro.assignment(None, "child", "mentor", {}, data)
    assert list(assignment["tasks"]) == ["last"]
    assert "ONE seed" in assignment["protocol"]

def test_wake_requires_active_issue_before_delivery(tmp_path, monkeypatch):
    from core.research import mentor_wake

    rid = "micro-auto-demo-01"
    link = {"agenda": "demo", "index": 1, "remaining": 1}
    data = snapshot(link)
    msg = rid + "-1.mentor"
    task = {"intent": "task_assignment", "sender": "director", "recipient": "mentor",
            "payload": {"commission": link}}
    state = {"scope": {"rounds": 1, "mode": "micro", "data": sha256_hex(data)},
             "1.mentor.request": dict(task, message_id=msg)}
    ledger = {"1.issue": {"run": rid, "link": link}}
    monkeypatch.setattr(mentor_wake, "_read", lambda _, key: state if key == rid else ledger)
    request = {"envelope": dict(task, messageId=msg),
               "work": {"run": rid, "number": 1, "offline": False, "data": data}}

    def deliver(*args, **kwargs):
        return {"conflict": "delivery reached"}

    assert mentor_wake.receive(tmp_path, request, deliver)["conflict"] == "delivery reached"
    ledger["finished"] = {"reason": "budget"}
    with pytest.raises(ValueError, match="active commission"):
        mentor_wake.receive(tmp_path, request, deliver)
    ledger.clear()
    with pytest.raises(ValueError, match="active commission"):
        mentor_wake.receive(tmp_path, request, deliver)
