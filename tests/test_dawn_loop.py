"""Real SQLite transitions and control. Only provider and sealed inputs are fixtures."""

import json

import pytest

from scripts import research_dawn_continuation as c
from scripts import research_dawn_loop as loop
from tests.test_dawn_continuation import lead, prepare, transition
from tests.test_dawn_feedback import put

AGENTS = {"author": "writer", "review": "peer", "lead": "chief"}
PLAN = {
    "operation": "interrupt-resume-flag",
    "method": "original intervention",
    "question": "what?",
    "falsifier": "no difference",
    "weights": "frozen",
    "sample": "development",
    "metrics": "paired",
    "budget": "60 cases",
}
POLICY = {
    "agents": AGENTS,
    "protocols": {
        PLAN["operation"]: {
            "weights": "frozen",
            "metrics": "paired",
            "budget": "60 cases",
        }
    },
    "history": [],
}


class Provider:
    def __init__(self, verdicts=(), methods=()):
        self.calls = []
        self.invocations = 0
        self.verdicts = iter(verdicts)
        self.methods = iter(methods)
        self.ids = {}

    def __call__(self, role, prompt):
        self.invocations += 1
        key = prompt.split("\nsubject=")[1].splitlines()[0]
        content = json.loads(prompt.split("\n材料=", 1)[1])["data"]
        if prompt not in self.ids:
            self.calls.append(role)
            turn = str(len(self.calls))
            if role == "author":
                answer = {
                    "method": next(self.methods, "intervention " + turn),
                    "question": "why " + turn,
                    "falsifier": "no paired gain",
                    "responses": {
                        i["decision"]: "changed control" for i in content["issues"]
                    },
                }
            else:
                answer = {
                    "verdict": next(self.verdicts, "accept"),
                    "reason": "verify controls",
                }
            self.ids[prompt] = (
                {
                    "agent": AGENTS[role],
                    "session": "s" + turn,
                    "turn": "t" + turn,
                    "request": key,
                },
                {"subject": key, **answer},
            )
        return self.ids[prompt]


def revise(folder, provider, history=()):
    used = set()

    def send(role, data, instruction):
        return loop.request(
            provider, lambda: None, AGENTS, role, {"data": data}, instruction, used
        )

    return loop.revise(
        {"round": "rnd", "release": "old"},
        PLAN,
        [{"decision": "old-vote", "reason": "control"}],
        history,
        send,
        folder,
    )


def test_reject_duplicate_then_hold_and_send_fresh_revision(tmp_path):
    provider = Provider(
        ["accept", "hold", "accept", "accept"], ["SAME!", "new control", "new cohort"]
    )
    history = [
        {"plan": {**PLAN, "method": "same"}, "round": "r0", "status": "completed"}
    ]
    result = revise(tmp_path, provider, history)
    assert result["state"] == "plan_reviewed" and result["attempt"] == 3
    assert provider.calls == [
        "author",
        "author",
        "lead",
        "review",
        "author",
        "lead",
        "review",
    ]
    assert c.read(tmp_path / "revision-1.json")["duplicate"] == "r0"
    assert (
        c.read(tmp_path / "revision-3.json")["subject"]["task"]["issues"][0]["reason"]
        == "verify controls"
    )
    assert not (tmp_path / "admission.json").exists()


@pytest.mark.parametrize(
    "verdict,expected", [("hold", "revision_limit"), ("stop", "safety_hold")]
)
def test_bounded(tmp_path, verdict, expected):
    provider = Provider([verdict] * 6)
    assert revise(tmp_path, provider)["state"] == expected
    assert len(provider.calls) <= 9
    assert not (tmp_path / "reviewed-plan.json").exists()


@pytest.mark.parametrize(
    "change", ["subject", "responses", "actor", "execution", "session"]
)
def test_no_reusing_or_expanding_approval(tmp_path, change):
    provider = Provider()

    def invalid(role, prompt):
        identity, answer = provider(role, prompt)
        if change == "actor":
            identity["agent"] = "owner"
        elif change == "session":
            identity["session"] = "shared"
        else:
            answer[change] = {}
        return identity, answer

    with pytest.raises(ValueError):
        revise(tmp_path, invalid)


def test_native_keeps_existing_submission_and_constrains_new_answers(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    roles = SimpleNamespace(reader="writer", lead="chief", reviewer="peer")
    monkeypatch.setattr(
        loop.draft,
        "review_delivery",
        lambda *_: (roles, lambda key, agent, prompt: (key, prompt)),
    )
    ask = loop.native(tmp_path, POLICY)
    prompt = "Dawn lead。\nsubject=abc\n材料={}"
    key = "loop-lead-" + loop.digest(prompt.encode())[:24]
    (tmp_path / key).mkdir()
    assert ask("lead", prompt) == (key, prompt)
    for role, field in (("author", "responses"), ("review", "verdict")):
        new_key, text = ask(role, prompt)
        assert field in text and text.endswith("\nsubject=abc\n材料={}")
        assert new_key == "loop-" + role + "-" + loop.digest(text.encode())[:24]
        (tmp_path / new_key).mkdir()
        assert ask(role, prompt) == (new_key, text)


def test_detailed_hold_is_preserved_and_returned_for_revision(tmp_path):
    provider = Provider(["hold", "accept", "accept", "accept"])
    details = {
        "stop": False,
        "safety": "safe",
        "checks": {"cost": "high"},
        "blocking_issues": ["8 conditions"],
        "required_fixes": ["use 4"],
    }

    def detailed(role, prompt):
        identity, answer = provider(role, prompt)
        if answer.get("verdict") == "hold":
            answer.update(details)
        return identity, answer

    assert revise(tmp_path, detailed)["attempt"] == 2
    vote = c.read(tmp_path / "revision-1.json")["votes"][0]
    assert vote["answer"]["verdict"] == "hold"
    assert all(vote["answer"][k] == v for k, v in details.items())
    [issue] = c.read(tmp_path / "revision-2.json")["subject"]["task"]["issues"]
    assert issue["decision"] == loop.sha(vote)
    assert issue["required_fixes"] == ["use 4"]
    assert issue["blocking_issues"] == ["8 conditions"]
    with pytest.raises(ValueError, match="invalid decision"):
        loop.panel(lambda *_: vote, {}, result=True)


@pytest.mark.parametrize(
    "extra",
    [
        {"verdict": "accept", "stop": False},
        {"stop": True},
        {"stop": 0},
        {"execution": True},
        {"required_fixes": [{"admit": True}]},
        {"checks": {"cost": False}},
        {"safety": "x" * 9000},
    ],
)
def test_detailed_hold_cannot_grant_approval_or_hide_stop(extra):
    def send(*_):
        return {
            "answer": {"subject": "same", "verdict": "hold", "reason": "cost", **extra}
        }

    with pytest.raises(ValueError, match="invalid decision"):
        loop.panel(send, {})


def fixture(root, monkeypatch):
    team = root / "team"
    team.mkdir()
    (root / "dawn-p0").mkdir()
    (root / "dispatch").mkdir()
    control = c.DawnControl(root / "dispatch/control.db")
    assert control.claim("seed", 0) and control.finish("seed")
    pin = put(root / "dispatch/loop-policy.json", POLICY)
    ledger = c.ResearchLedgerService(team / "ledger.sqlite3")

    def new(method, **kw):
        return method(
            team_id="dawn",
            actor=lead,
            idempotency_key="new" + method.__name__,
            title="Dawn",
            **kw,
        )["aggregateId"]

    project = new(ledger.create_project, research_direction="diagnose")
    rid = new(ledger.create_round, project_id=project, objective="test")
    batch = root / "r221a-20261227"
    plan = {**PLAN, "training": False, "promote": False, "rental": False}
    files = {
        "plan.json": put(batch / "plan.json", plan),
        "questions.json": put(batch / "questions.json", {"cases": []}),
    }
    release = put(batch / "release.json", {"files": files, "round": rid, "revision": 0})
    eid = prepare(ledger, rid, {"operation": PLAN["operation"], "release": release})
    transition(ledger, {"round_id": rid}, "start_round", c.EXEC)
    for method in ("start_experiment", "submit_experiment_for_review"):
        transition(ledger, {"experiment_id": eid}, method, c.EXEC)
    put(batch / "issued.json", {"revision": 0})
    put(
        team / "automation.json",
        {
            "teamId": "dawn",
            "roundId": rid,
            "stage": "review_ready",
            "knowledgeId": "",
            "nextRoundId": "",
            "completedLanes": 1,
            "totalLanes": 1,
        },
    )
    action = {
        "state": "awaiting_review",
        "child": rid,
        "experiment": eid,
        "result": "a" * 64,
        "batch": batch.name,
        "reviewEvidence": "b" * 64,
        "reviewers": ["peer", "chief"],
        "knowledgeId": "kitem-12",
        "finding": "threshold_not_met",
        "nextAction": "record_review",
    }
    monkeypatch.setattr(
        loop.returned,
        "_package",
        lambda *args: {"batch": batch.name, "summary": {"pairs": 60}},
    )
    monkeypatch.setattr(loop.feedback, "review_action", lambda *_: action)
    provider = Provider()
    monkeypatch.setattr(loop, "native", lambda *_: provider)

    def go(execute=True):
        return c.run(root, team, loop_pin=pin, execute=execute)

    return go, ledger, team, action, provider, control


def test_negative_measurement_carries_evidence_once_after_crash(tmp_path, monkeypatch):
    go, ledger, team, action, provider, _ = fixture(tmp_path, monkeypatch)
    assert go(False)["state"] == "prepare_successor"
    assert not provider.calls and not (tmp_path / "dispatch/loop").exists()
    original = c.ResearchLedgerService.complete_round

    def crash(*args, **kwargs):
        raise InterruptedError

    monkeypatch.setattr(c.ResearchLedgerService, "complete_round", crash)
    with pytest.raises(InterruptedError):
        go()
    monkeypatch.setattr(c.ResearchLedgerService, "complete_round", original)
    result = go()
    assert (
        result["state"] == "drafted"
        and not result["execution"]
        and not result["promote"]
    )
    current = ledger.get_experiment(team_id="dawn", experiment_id=action["experiment"])
    assert current["status"] == "accepted" and "不晋级" in current["reviewSummary"]
    handoff = c.read(team / "automation.json")
    assert (
        handoff["nextRoundId"] == result["child"]
        and handoff["knowledgeId"] == action["knowledgeId"]
    )
    child = ledger.get_round(team_id="dawn", round_id=result["child"])
    assert child["status"] == "draft" and action["knowledgeId"] in child["objective"]
    assert go()["state"] == "waiting_review"
    assert len(ledger.list_rounds(team_id="dawn", project_id=child["projectId"])) == 2
    assert provider.calls == ["author", "lead", "review"]


def test_review_does_not_replace_recount_or_knowledge(tmp_path, monkeypatch):
    go, ledger, _, action, provider, _ = fixture(tmp_path, monkeypatch)
    action["nextAction"] = "independent_review"
    first = go()
    [final] = (tmp_path / "dispatch/loop").glob("*/final.json")
    assert first["state"] == "awaiting_recount" and c.read(final) == first
    assert go() == first
    assert provider.calls == ["lead", "review"] and provider.invocations == 2
    assert (
        ledger.get_experiment(team_id="dawn", experiment_id=action["experiment"])[
            "status"
        ]
        == "awaiting_review"
    )
    action["nextAction"] = "record_knowledge"
    assert go()["nextAction"] == "record_knowledge"


def test_control_or_policy_change_stops_before_writing(tmp_path, monkeypatch):
    go, ledger, _, action, provider, control = fixture(tmp_path, monkeypatch)

    def busy(role, prompt):
        assert control.claim("worker", 2)
        return provider(role, prompt)

    monkeypatch.setattr(loop, "native", lambda *_: busy)
    with pytest.raises(ValueError, match="control"):
        go()
    assert go()["state"] == "busy"
    assert (
        ledger.get_experiment(team_id="dawn", experiment_id=action["experiment"])[
            "status"
        ]
        == "awaiting_review"
    )
    put(tmp_path / "dispatch/loop-policy.json", {})
    with pytest.raises(ValueError, match="digest"):
        go()


def held_fixture(tmp_path, monkeypatch):
    go, ledger, team, action, provider, _ = fixture(tmp_path, monkeypatch)
    child = go()["child"]
    b = tmp_path / "r221b-20261227"
    plan = {
        **PLAN,
        "round": child,
        "parent": action["child"],
        "training": False,
        "promote": False,
        "rental": False,
    }
    files = {
        "plan.json": put(b / "plan.json", plan),
        "questions.json": put(b / "questions.json", {"cases": []}),
    }
    release = put(b / "release.json", {"revision": 2, "round": child, "files": files})
    put(b / "owner.json", {"round": child, "release": release})
    votes = []
    for role in ("lead", "review"):
        key = role + "-" + release[:16]
        req = put(
            b / key / "request.json",
            {
                "agent": role,
                "source": role,
                "content": release + c.canonical(plan).decode(),
            },
        )
        answer = {
            "release": release,
            "verdict": "hold",
            "reason": "add control " + role,
        }
        identity = {"agent": role, "session": role, "turn": role, "request": req}
        put(b / key / "accepted.json", {**identity, "answer": json.dumps(answer)})
        votes.append({**identity, **answer})
        put(b / (key + ".json"), votes[-1])
    put(b / "hold.json", {"release": release, "votes": votes})
    return go, ledger, team, provider, b, child


def test_held_preview_reads_each_signed_response_once(tmp_path, monkeypatch):
    go, *_ = held_fixture(tmp_path, monkeypatch)
    read = loop.feedback.read
    receipts = []

    def tracked(path, *args):
        if path.name == "accepted.json":
            receipts.append(path.parent.name.split("-")[0])
        return read(path, *args)

    monkeypatch.setattr(loop.feedback, "read", tracked)
    assert go(False)["state"] == "revise_plan"
    assert sorted(receipts) == ["lead", "review"]


def test_hold_changed_during_re_review_blocks_handoff(tmp_path, monkeypatch):
    go, ledger, team, provider, batch, child = held_fixture(tmp_path, monkeypatch)
    before = c.read(team / "automation.json")

    def change_vote(role, prompt):
        if role == "review":
            [receipt] = batch.glob("lead-*/accepted.json")
            put(receipt, {**c.read(receipt), "turn": "changed"})
        return provider(role, prompt)

    monkeypatch.setattr(loop, "native", lambda *_: change_vote)
    with pytest.raises(ValueError, match="review evidence changed"):
        go()
    assert c.read(team / "automation.json") == before
    assert not ledger.list_experiments(team_id="dawn", round_id=child)


def test_held_round_uses_original_objections_and_never_issues(tmp_path, monkeypatch):
    go, ledger, team, provider, b, child = held_fixture(tmp_path, monkeypatch)
    result = go()
    assert result["state"] == "plan_reviewed" and not result["execution"]
    with monkeypatch.context() as replay:
        replay.setattr(loop, "history", lambda *_: pytest.fail("rescanned history"))
        assert go() == result
    assert len(provider.calls) == provider.invocations == 6
    assert not (b / "issued.json").exists() and not ledger.list_experiments(
        team_id="dawn", round_id=child
    )
    assert c.read(team / "automation.json")["nextRoundId"] == child
    put(b / "issued.json", {})
    assert go()["state"] == "review_conflict"


def test_measurement_stop_cannot_be_overridden_by_later_receipt(tmp_path, monkeypatch):
    go, ledger, _, action, provider, _ = fixture(tmp_path, monkeypatch)
    provider.verdicts = iter(["accept", "stop"])
    action["nextAction"] = "independent_review"
    assert go()["state"] == "result_hold"
    action["nextAction"] = "record_review"
    assert go()["state"] == "result_hold"
    assert (
        ledger.get_experiment(team_id="dawn", experiment_id=action["experiment"])[
            "status"
        ]
        == "awaiting_review"
    )


def test_natural_end_recounts_eos_and_rejects_false_primary():
    cases = [{"id": i} for i in range(12)]
    seq = {"ids": [1] * 65, "tokens": 65, "stop": "eos"}
    data = {
        v: {arm: seq for arm in ("on", "off", "base")}
        for v in ("plain", "neutral", "tag")
    }
    counts = {"eos64": 0, "eos128": 12, "eos256": 12, "late": 12, "limit": 0}
    summary = {
        "primary": 12,
        "generations": 108,
        "clusters": 12,
        "controls": 36,
        "views": {v: {a: counts for a in data[v]} for v in data},
    }
    result = {
        "release": "r",
        "round": "round",
        "updates": 0,
        "rows": [{**item, "data": data} for item in cases],
        "measurement": summary,
    }
    assert loop.returned.natural_end(result, cases, "round", "r") == summary
    summary["primary"] = 11
    with pytest.raises(ValueError, match="primary"):
        loop.returned.natural_end(result, cases, "round", "r")


def test_empty_pin_cannot_fall_back_to_the_launch_path(tmp_path):
    with pytest.raises(ValueError, match="policy digest"):
        c.run(tmp_path, tmp_path, loop_pin="", execute=True)


def test_history_during_review_rejects_duplicate_plan(tmp_path, monkeypatch):
    go, ledger, team, action, provider, _ = fixture(tmp_path, monkeypatch)
    rid = action["child"]
    before_round = ledger.get_round(team_id="dawn", round_id=rid)
    before_exp = ledger.get_experiment(
        team_id="dawn", experiment_id=action["experiment"]
    )
    before_handoff = c.read(team / "automation.json")
    history_rounds = []

    def add_history():
        history_rid = ledger.create_round(
            team_id="dawn",
            project_id=before_round["projectId"],
            actor=lead,
            idempotency_key="history-round",
            title="Dawn history",
            objective="concurrent duplicate",
        )["aggregateId"]
        batch = tmp_path / "r220a-20261227"
        plan = {
            **PLAN,
            "method": "shared intervention",
            "training": False,
            "promote": False,
            "rental": False,
        }
        files = {
            "plan.json": put(batch / "plan.json", plan),
            "questions.json": put(batch / "questions.json", {"cases": []}),
        }
        release = put(
            batch / "release.json",
            {"files": files, "round": history_rid, "revision": 0},
        )
        experiment = prepare(
            ledger,
            history_rid,
            {"operation": PLAN["operation"], "release": release},
        )
        transition(ledger, {"round_id": history_rid}, "start_round", c.EXEC)
        put(
            tmp_path / "dawn-p0/package-locations" / (history_rid + ".json"),
            {"locations": {experiment + "/result.json": batch.name + "/result.json"}},
        )
        history_rounds.append(history_rid)

    def during_review(role, prompt):
        if role == "review" and not history_rounds:
            add_history()
        return provider(role, prompt)

    provider.methods = iter(["shared intervention"])
    monkeypatch.setattr(loop, "native", lambda *_: during_review)
    with pytest.raises(ValueError, match="new duplicate"):
        go()
    [history_rid] = history_rounds
    current = ledger.get_round(team_id="dawn", round_id=history_rid)
    assert current["status"] == "running"
    assert (
        ledger.get_experiment(team_id="dawn", experiment_id=action["experiment"])
        == before_exp
    )
    assert ledger.get_round(team_id="dawn", round_id=rid) == before_round
    assert c.read(team / "automation.json") == before_handoff
    assert provider.calls == ["author", "lead", "review"]
    [reviewed] = (tmp_path / "dispatch/loop").glob("*/reviewed-plan.json")
    assert (reviewed.parent / "revision-1.json").is_file()
    assert not (reviewed.parent / "record.json").exists()
    assert not (reviewed.parent / "final.json").exists()
    rounds = ledger.list_rounds(team_id="dawn", project_id=before_round["projectId"])
    assert len(rounds) == 2


def initial_draft(root, monkeypatch):
    from tests.test_dawn_recorded import fixture as recorded

    case = recorded(root, monkeypatch, ticket="stale")
    team = case["team"]
    child = c.run(root, team, execute=True)["child"]
    scope = {
        "parent": case["handoff"]["roundId"],
        "child": child,
        "revision": c.status(case["control"])["revision"],
        "batch": "r301a-20261227",
        "operation": PLAN["operation"],
        "sample": PLAN["sample"],
    }
    (root / scope["batch"]).mkdir()
    policy = {**POLICY, "firstDraft": scope}
    provider = Provider(["hold", "accept", "accept", "accept"])
    monkeypatch.setattr(loop, "native", lambda *_: provider)

    def go(execute=True):
        pin = put(root / "dispatch/loop-policy.json", policy)
        return c.run(root, team, loop_pin=pin, execute=execute)

    return go, case, policy, provider


def test_first_draft_author_panel_revision_and_replay(tmp_path, monkeypatch):
    from tests.test_dawn_recorded import snapshot

    go, case, policy, provider = initial_draft(tmp_path, monkeypatch)
    before = snapshot(case)
    scope = policy.pop("firstDraft")
    assert go()["state"] == "waiting_review"
    policy["firstDraft"] = scope
    assert go(False)["state"] == "prepare_plan"
    assert not provider.calls
    result = go()
    assert result["state"] == "plan_reviewed" and result["attempt"] == 2
    assert result["child"] == scope["child"]
    assert all(result[k] is False for k in loop.BOUNDARY)
    assert provider.calls == ["author", "lead", "review"] * 2
    folder = tmp_path / "dispatch/loop" / result["ticket"]
    first = c.read(folder / "revision-1.json")
    final = c.read(folder / "reviewed-plan.json")
    assert final["subject"]["task"]["issues"] == [
        {"decision": loop.sha(first["votes"][0]), "reason": "verify controls"}
    ]
    assert final["subject"]["plan"]["sample"] == scope["sample"]
    assert go() == result and provider.invocations == 6
    assert snapshot(case) == before
    assert not case["ledger"].list_experiments(team_id="dawn", round_id=scope["child"])
    assert not (tmp_path / scope["batch"] / "issued.json").exists()


def test_first_draft_keeps_signed_structured_reply_during_resubmission(
    tmp_path, monkeypatch
):
    go, _, _, provider = initial_draft(tmp_path, monkeypatch)
    replies = []

    def structured(role, prompt):
        identity, answer = provider(role, prompt)
        if role == "author":
            decision, handling = next(iter(answer["responses"].items()))
            replies.append(
                {decision[:12]: {"decision": decision, "handling": handling}}
            )
            answer = {**answer, "responses": replies[-1]}
        return identity, answer

    monkeypatch.setattr(loop, "native", lambda *_: structured)
    result = go()
    assert result["state"] == "plan_reviewed" and result["attempt"] == 2
    folder = tmp_path / "dispatch/loop" / result["ticket"]
    for number, original in enumerate(replies, 1):
        subject = c.read(folder / f"revision-{number}.json")["subject"]
        assert subject["author"]["answer"]["responses"] == original
    assert go() == result and provider.calls == ["author", "lead", "review"] * 2


def test_reply_requires_exact_decisions_and_one_nonempty_handling_per_issue():
    first, second = "a" * 64, "a" * 63 + "b"
    issues = [{"decision": first}, {"decision": second}]
    reply = {"decision": first, "handling": "new control"}
    short = first[:12]
    assert loop.answers_issues({short: reply, second: "updated"}, issues)
    for invalid in (
        {short: "prefix alone", second: "updated"},
        {short: reply, first: "duplicate"},
        {short: {**reply, "decision": "a" * 63 + "c"}, second: "updated"},
        {"b" * 12: reply, second: "updated"},
        {short: {**reply, "execution": True}, second: "updated"},
        {short: {**reply, "handling": " "}, second: "updated"},
        {short: {**reply, "handling": "x" * 2401}, second: "updated"},
        {short: reply},
    ):
        assert not loop.answers_issues(invalid, issues)


@pytest.mark.parametrize("field", ["parent", "child", "revision"])
def test_first_draft_scope_does_not_follow_another_handoff(
    tmp_path, monkeypatch, field
):
    go, _, policy, provider = initial_draft(tmp_path, monkeypatch)
    policy["firstDraft"][field] = 123 if field == "revision" else "rnd_" + "5" * 32
    assert go() == {"state": "superseded", "execution": False}
    assert not provider.calls


def test_first_draft_rejects_copied_round(tmp_path, monkeypatch):
    go, case, policy, provider = initial_draft(tmp_path, monkeypatch)
    scope = policy["firstDraft"]
    ledger = case["ledger"]
    target = ledger.get_round(team_id="dawn", round_id=scope["child"])
    scope["child"] = ledger.create_round(
        team_id="dawn",
        project_id=case["project"],
        actor=c.OWNER,
        idempotency_key="other-parent-key",
        title=target["title"],
        objective=target["objective"],
    )["aggregateId"]
    put(case["path"], {**c.read(case["path"]), "nextRoundId": scope["child"]})
    with pytest.raises(ValueError, match="creation receipt"):
        go()
    assert not provider.calls


def test_first_draft_rejects_unverified_replay(tmp_path, monkeypatch):
    go, _, _, provider = initial_draft(tmp_path, monkeypatch)
    result = go()
    assert go(False) == result
    folder = tmp_path / "dispatch/loop" / result["ticket"]
    path = folder / "reviewed-plan.json"
    prior = c.read(path)
    put(path, {**prior, "votes": []})
    with pytest.raises(ValueError, match="reviewed plan"):
        go()
    put(path, prior)
    put(folder / "final.json", {**result, "execution": True})
    with pytest.raises(ValueError, match="review receipt"):
        go()
    assert provider.invocations == 6


def test_first_draft_stop_and_concurrent_takeover(tmp_path, monkeypatch):
    go, case, policy, provider = initial_draft(tmp_path, monkeypatch)
    scope = policy["firstDraft"]
    provider.verdicts = iter(["accept", "stop"])
    result = go()
    assert result["state"] == "safety_hold"
    assert go() == result
    assert len(provider.calls) == 3
    transition(case["ledger"], {"round_id": scope["child"]}, "approve_round", lead)
    assert go()["state"] == "review_conflict"
    assert provider.invocations == 3


def test_first_draft_no_foreign_batch_or_drift(tmp_path, monkeypatch):
    go, _, policy, provider = initial_draft(tmp_path, monkeypatch)
    batch = tmp_path / policy["firstDraft"]["batch"]
    put(batch / "issued.json", {})
    with pytest.raises(ValueError, match="dedicated"):
        go()
    assert not provider.calls
    (batch / "issued.json").unlink()

    def take_over(role, prompt):
        if role == "lead":
            put(batch / "owner.json", {})
        return provider(role, prompt)

    monkeypatch.setattr(loop, "native", lambda *_: take_over)
    with pytest.raises(ValueError, match="dedicated"):
        go()
    assert not list((tmp_path / "dispatch/loop").glob("*/final.json"))


def test_first_draft_stops_before_sending_again_when_taken_over(tmp_path, monkeypatch):
    go, case, policy, provider = initial_draft(tmp_path, monkeypatch)

    def take_over(role, prompt):
        if role == "author":
            transition(
                case["ledger"],
                {"round_id": policy["firstDraft"]["child"]},
                "approve_round",
                lead,
            )
        return provider(role, prompt)

    monkeypatch.setattr(loop, "native", lambda *_: take_over)
    with pytest.raises(ValueError, match="draft changed"):
        go()
    assert provider.calls == ["author"]
    assert not list((tmp_path / "dispatch/loop").glob("*/reviewed-plan.json"))


def test_first_draft_cannot_take_a_claimed_batch(tmp_path, monkeypatch):
    go, _, policy, provider = initial_draft(tmp_path, monkeypatch)
    put(
        tmp_path / "r301b-20261227/owner.json", {"round": policy["firstDraft"]["child"]}
    )
    assert go()["state"] == "review_conflict"
    assert not provider.calls


@pytest.mark.parametrize("change", ["valid", "claimed", "digest", "parent", "missing"])
def test_director_first_review_after_handoff(tmp_path, monkeypatch, change):
    from tests.test_dawn_recorded import snapshot

    _, case, policy, provider = initial_draft(tmp_path, monkeypatch)
    before = snapshot(case)
    scope = policy["firstDraft"]
    child = scope.pop("child")
    scope["proposalDigest"] = loop.sha(case["proposal"])
    if change == "claimed":
        put(tmp_path / "r900-20261227/draft.json", {"child": child})
    if change == "digest":
        scope["proposalDigest"] = "0" * 64
    if change == "parent":
        scope["parent"] = "rnd_" + "8" * 32
    if change == "missing":
        policy.pop("firstDraft")
    pin = put(tmp_path / "dispatch/loop-policy.json", policy)
    put(tmp_path / "dawn-p0/package-locations" / (scope["parent"] + ".json"), {})
    result = c.run(tmp_path, case["team"], first_review_pin=pin, execute=True)
    if change == "valid":
        assert result["state"] == "plan_reviewed" and result["attempt"] == 2
        assert result["child"] == child
        assert provider.calls == ["author", "lead", "review"] * 2
        assert c.read(tmp_path / "dispatch/loop-status.json") == result
        assert result["execution"] is False
    else:
        assert not provider.calls and result["state"] != "plan_reviewed"
    assert before == snapshot(case)
