"""Dawn review transitions use bound files, never infer permission from progress."""

import json

import pytest

from scripts import research_dawn_continuation as cycle
from scripts import research_dawn_feedback as feedback

CHILD = "rnd_" + "a" * 32
BATCH = "r123a-20260101"


def put(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(cycle.canonical(data))
    return cycle.digest(path.read_bytes())


def make_hold(root, verdicts=("hold", "accept")):
    b = root / BATCH
    plan = {"round": CHILD, "question": "what?", "falsifier": "no effect"}
    sha = put(b / "plan.json", plan)
    release = put(
        b / "release.json",
        {"revision": 42, "round": CHILD, "files": {"plan.json": sha}},
    )
    put(b / "owner.json", {"round": CHILD, "release": release})
    votes = []
    for role, verdict in zip(("lead", "review"), verdicts, strict=True):
        key = role + "-" + release[:16]
        req = put(
            b / key / "request.json",
            {
                "agent": role,
                "source": role,
                "content": release + cycle.canonical(plan).decode(),
            },
        )
        answer = {"release": release, "verdict": verdict, "reason": "Untrusted example"}
        binding = {"agent": role, "session": role, "turn": role, "request": req}
        put(b / key / "accepted.json", {**binding, "answer": json.dumps(answer)})
        vote = {**binding, **answer}
        votes.append(vote)
        put(b / (key + ".json"), vote)
    put(b / "hold.json", {"release": release, "votes": votes})
    return b


@pytest.mark.parametrize(
    "votes,n", [(("hold", "hold"), 2), (("accept", "hold"), 1), (("hold", "accept"), 1)]
)
def test_only_objections_become_work(tmp_path, votes, n):
    b = make_hold(tmp_path, votes)
    request = feedback.revision_request(b)
    assert len(request["issues"]) == n
    assert request["requiresFreshReview"] and not request["execution"]
    status = feedback.held_action(tmp_path, CHILD, 42)
    assert status["state"] == "revision_required" and status["issueCount"] == n
    assert "Untrusted" not in str(status)
    assert status == feedback.held_action(tmp_path, CHILD, 42)
    assert feedback.held_action(tmp_path, "another", 42) is None
    assert feedback.held_action(tmp_path, CHILD, 43)["state"] == "review_conflict"


@pytest.mark.parametrize(
    "corruption",
    ["issued", "reason", "duplicate", "other", "missing", "request", "archive"],
)
def test_conflict_never_becomes_permission(tmp_path, corruption):
    b = make_hold(tmp_path)
    held = cycle.read(b / "hold.json")
    if corruption == "issued":
        put(b / "issued.json", {})
    elif corruption == "reason":
        held["votes"][0]["reason"] = "changed"
        put(b / "hold.json", held)
    elif corruption == "duplicate":
        held["votes"][0]["session"] = "review"
        put(b / "hold.json", held)
    elif corruption == "other":
        make_hold(tmp_path, ("accept", "accept"))
    elif corruption == "missing":
        (b / "plan.json").unlink()
    elif corruption == "request":
        put(next(b.glob("lead-*/request.json")), {})
    else:
        (tmp_path / "archive").mkdir()
        b.rename(tmp_path / "archive" / BATCH)
        assert feedback.held_action(tmp_path, CHILD, 42) is None
        return
    assert feedback.held_action(tmp_path, CHILD, 42)["state"] == "review_conflict"


def review_fixture(root):
    b = root / BATCH
    science = root / "reviews" / "r123a-science"
    summary = {
        "pairs": 60,
        "wins": 0,
        "losses": 0,
        "net": 0,
        "p": 1,
        "controls": False,
        "threshold": False,
        "stats": {"test": [{"both": 0}, {"both": 0}], "plain": [{"truncated": 60}]},
    }
    files = {
        k: put(b / k, {"evidence": k})
        for k in (
            "release.json",
            "result.json",
            "measurement.json",
            "settled.json",
            "plan.json",
            "package-verified.json",
            "questions.json",
        )
    }
    record = {
        "child": CHILD,
        "batch": BATCH,
        "result": files["result.json"],
        "state": "awaiting_review",
        "experiment": "exp_123",
        "summary": summary,
    }
    note = {"official": files, "parent": CHILD, "pins": {}}
    for group in summary["stats"].values():
        for arm in group:
            for name in (
                "both",
                "holder",
                "repeated",
                "first",
                "fake",
                "truncated",
                "gate",
            ):
                arm.setdefault(name, 0)
    audit = {
        "results": summary["stats"],
        "release": files["release.json"],
        "source": record["result"],
        "controls": False,
        "threshold": False,
        "paired": {
            "pending": {
                "n": 60,
                "off": 0,
                "on": 0,
                "win": 0,
                "loss": 0,
                "delta": 0,
                "p": 1,
            }
        },
    }
    note["pins"]["paired-result.json"] = put(science / "paired-result.json", audit)
    for k in ("post-audit-v1", "post-disambiguation-v1"):
        req = put(
            science / k / "request.json",
            {"agent": k, "source": k, "model": {"modelId": "m"}},
        )
        acc = {
            "agent": k,
            "turn": k,
            "session": k,
            "request": req,
            "answer": json.dumps({"verdict": "accept"}),
            "usage": {"llmModelId": "m", "source": "provider_usage", "totalTokens": 12},
        }
        note["pins"][k + "/accepted.json"] = put(science / k / "accepted.json", acc)
    return science, record, note


def test_advance_when_proofs_arrive_and_reject_conflicts(tmp_path):
    science, record, note = review_fixture(tmp_path)

    def action():
        return feedback.review_action(tmp_path, record)

    assert action()["nextAction"] == "independent_review"
    note_hash = put(science / "verified-result-note.json", note)
    assert action()["nextAction"] == "record_knowledge"
    put(
        science / "kb-result-receipt.json",
        {"item": "kitem-123", "knowledge": note_hash},
    )
    status = action()
    assert (
        status["nextAction"] == "record_review"
        and status["finding"] == "no_natural_completion"
    )
    assert status["reviewCount"] == 2 and not status["threshold"]
    assert not status["execution"] and not status["promote"]
    assert "answer" not in str(status)
    record["summary"]["stats"]["plain"][0]["fake"] = 1
    assert action()["state"] == "review_conflict"
    record["summary"]["stats"]["plain"][0]["fake"] = 0
    record["summary"]["p"] = 0.01
    assert action()["state"] == "review_conflict"
    record["summary"]["p"] = 1
    put(science / "post-audit-v1/request.json", {})
    assert action()["state"] == "review_conflict"


@pytest.mark.parametrize("case", ["stale", "corrupt", "unmatched", "new", "paused"])
def test_director_projects_only_stable_returns(tmp_path, monkeypatch, case):
    from scripts import research_dawn_return as returned

    team = tmp_path / "team"
    _, record, _ = review_fixture(tmp_path)
    ctrl = tmp_path / "dispatch/control.db"
    ctrl.parent.mkdir()
    ctrl.touch()
    put(
        team / "automation.json",
        {"stage": "review_ready", "teamId": "dawn", "roundId": CHILD},
    )
    state = {
        "mode": "paused" if case == "paused" else "auto",
        "revision": 1,
        "active": None,
    }
    monkeypatch.setattr(cycle, "DawnControl", lambda *args, **kwargs: None)
    monkeypatch.setattr(cycle, "status", lambda _: dict(state))

    def pending(*_):
        if case == "paused":
            pytest.fail("paused director must not query review")
        if case == "stale":
            state["revision"] += 1
        if case == "corrupt":
            raise ValueError("bad receipt")
        return None if case == "unmatched" else record

    monkeypatch.setattr(returned, "pending", pending)
    result = cycle.run(tmp_path, team)
    assert (
        result["state"]
        == {
            "stale": "superseded",
            "corrupt": "review_conflict",
            "unmatched": "waiting_record",
            "new": "awaiting_review",
            "paused": "paused",
        }[case]
    )
    assert not (ctrl.parent / "continuation-status.json").exists()


def delivery_fixture(tmp_path, monkeypatch, alter=None):
    import sys
    from types import SimpleNamespace

    b = make_hold(tmp_path)
    plan = cycle.read(b / "plan.json")
    manifest = cycle.read(b / "release.json")
    (b / "hold.json").unlink()
    path = tmp_path / "dawn-p0/sessions/delivery.py"
    pin = put(path, {})

    def receive(key, agent, prompt):
        accepted = b / key / "accepted.json"
        if not accepted.exists():
            request = put(b / key / "request.json", {"agent": agent, "content": prompt})
            reply = {
                "agent": agent,
                "session": "s-" + agent,
                "turn": "s-" + agent,
                "request": request,
                "answer": json.dumps({"verdict": "accept", "reason": "bound"}),
            }
            if alter:
                alter(reply)
            put(accepted, reply)
        return cycle.read(accepted)

    delivery = SimpleNamespace(
        __file__=str(path),
        receive=receive,
        accept_detail=lambda sid, *_: {"turn": sid},
    )
    bridge = SimpleNamespace(
        u=b,
        reader="author",
        lead="lead",
        reviewer="review",
        ds="test",
        api=lambda path: path.rsplit("/", 1)[1],
        sha=lambda p: cycle.digest(p.read_bytes()),
    )
    adapter = SimpleNamespace(parsed=lambda r: json.loads(r["answer"]))
    monkeypatch.setitem(sys.modules, "delivery", delivery)
    monkeypatch.setattr(cycle, "installed_review", lambda *_: (adapter, bridge))
    recipe = {"delivery": pin, "adapter": "0" * 64}
    return b, recipe, plan, manifest


def test_hold_writes_verified_checklist_before_stopping(tmp_path, monkeypatch):
    from scripts import research_dawn_draft as draft

    b, recipe, plan, manifest = delivery_fixture(tmp_path, monkeypatch)
    assert draft.review(b, recipe, plan, manifest, lambda: None) is None
    assert cycle.read(b / "revision-request.json") == feedback.revision_request(b)
    assert not (b / "admission.json").exists()
    assert not (b / "issued.json").exists()


@pytest.mark.parametrize("bad", [None, "turn", "request", "agent"])
def test_native_binds_review_reply(tmp_path, monkeypatch, bad):
    from scripts import research_dawn_loop as loop

    def alter(reply):
        if bad == "turn":
            reply["turn"] = "other-turn"
        elif bad == "request":
            reply["request"] = "0" * 64
        elif bad == "agent":
            reply["agent"] = "other-agent"

    b, recipe, _, _ = delivery_fixture(tmp_path, monkeypatch, alter if bad else None)
    policy = {
        **recipe,
        "agents": {"author": "author", "lead": "lead", "review": "review"},
    }
    prompt = "review this prompt"
    ask = loop.native(b, policy)
    if bad:
        with pytest.raises(ValueError):
            ask("lead", prompt)
        return
    identity, answer = ask("lead", prompt)
    assert identity == {
        "agent": "lead",
        "session": "s-lead",
        "turn": "s-lead",
        "request": cycle.digest(cycle.canonical({"agent": "lead", "content": prompt})),
    }
    assert answer == {"verdict": "accept", "reason": "bound"}
