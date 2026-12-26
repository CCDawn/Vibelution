"""Exercise real DawnControl, independent approvals and the SQLite handoff."""

from pathlib import Path

import pytest

from core.research.workflow.dawn_continuation import canonical, digest, read
from core.web.services.research_ledger_service import Actor, Role
from scripts import research_dawn_continuation as cycle

lead = Actor("human", Role.RESEARCH_LEAD)
author = Actor("proposal", Role.RESEARCH_MENTOR)
reviewer = Actor("review", Role.INDEPENDENT_REVIEWER)


def put(path, **data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(canonical(data))
    return digest(path.read_bytes())


def transition(ledger, where, method, actor, **fields):
    key, value = where.popitem()
    get = ledger.get_round if key == "round_id" else ledger.get_experiment
    target = {key: value, "team_id": "dawn"}
    revision = get(**target)["revision"]
    getattr(ledger, method)(
        **target,
        actor=actor,
        expected_revision=revision,
        idempotency_key=method + value,
        **fields,
    )


def prepare(ledger, rid, spec, *, approve=True):
    transition(ledger, {"round_id": rid}, "approve_round", lead)
    eid = ledger.propose_experiment(
        team_id="dawn",
        round_id=rid,
        actor=author,
        idempotency_key="spec-" + rid,
        title="pairs",
        spec=spec,
    )["aggregateId"]
    if approve:
        transition(ledger, {"experiment_id": eid}, "approve_experiment", lead)
    return eid


def seed(root: Path, *, hold=False):
    team = root / "team"
    team.mkdir()
    (root / "dawn-p0").mkdir()
    folder = root / "r999q-20261225"
    ledger = cycle.ResearchLedgerService(team / "ledger.sqlite3")
    pid = ledger.create_project(
        team_id="dawn",
        actor=lead,
        idempotency_key="project",
        title="Dawn",
        research_direction="pairs",
    )["aggregateId"]
    rid = ledger.create_round(
        team_id="dawn",
        project_id=pid,
        actor=lead,
        idempotency_key="parent",
        title="parent",
        objective="test",
    )["aggregateId"]
    eid = prepare(ledger, rid, {"hypothesis": "base"})
    transition(ledger, {"round_id": rid}, "start_round", cycle.EXEC)
    for method in ("start_experiment", "submit_experiment_for_review"):
        transition(ledger, {"experiment_id": eid}, method, cycle.EXEC)
    transition(
        ledger, {"experiment_id": eid}, "review_experiment", reviewer, verdict="passed"
    )
    transition(
        ledger, {"experiment_id": eid}, "decide_experiment", lead, decision="accepted"
    )
    transition(ledger, {"round_id": rid}, "submit_round_for_review", cycle.EXEC)
    transition(ledger, {"round_id": rid}, "complete_round", lead)
    control = cycle.DawnControl(root / "dispatch/control.db")
    (root / "dispatch").mkdir()
    assert control.claim("seed", 0) and control.finish("seed")
    put(root / "dispatch/active-return.json", round=rid, revision=1, batch=folder.name)
    put(folder / "finish-control.json", active=None, mode="auto", revision=2)
    release = put(folder / "release.json", round=rid)
    put(
        folder / "schedule.json", round=rid, status="recorded", digest=release, item="k"
    )
    put(
        team / "automation.json",
        teamId="dawn",
        stage="recorded",
        roundId=rid,
        knowledgeId="k",
        nextRoundId="",
        completedLanes=1,
        totalLanes=1,
    )
    rows = [
        {
            "parent": "q",
            "version": i,
            "id": str(i),
            "cut": [],
            "gold": "A",
            "answers": {"base": "AB"[i], "keep": "A"},
        }
        for i in range(2)
    ]
    m = put(folder / "measurement.json", details=rows, full={"base": 1, "keep": 2})
    dr = (
        None
        if hold
        else put(
            folder / "next-draft.json",
            measurement=m,
            autoLaunch=False,
            rental=False,
            training=False,
            promote=False,
            title="successor",
            objective="check paired gain",
            falsifier="no gain",
        )
    )
    direction = {
        "action": "hold" if hold else "main",
        "agent": "a",
        "review_agent": "b",
        "session": "s1",
        "review_session": "s2",
        "evidence": m,
        "metric": "net_solved",
        "review_verdict": "hold" if hold else "accept",
    }
    a = put(folder / "post-lead/accepted.json", agent="a", session="s1")
    b = put(folder / "post-review/accepted.json", agent="b", session="s2")
    post = put(
        folder / "post-result.json",
        measurement=m,
        direction=direction,
        followup=dr,
        proposal=a,
        review=b,
        leadLabel="post-lead",
        reviewLabel="post-review",
        training=False,
        promote=False,
    )
    pins = {
        "post-lead/accepted.json": a,
        "post-review/accepted.json": b,
        "release.json": release,
        "post-result.json": post,
        "measurement.json": m,
    }
    if hold:
        pins["resolution.json"] = put(
            folder / "resolution.json",
            measurement=m,
            raw=post,
            reason="joint_hold",
            nextAction="record_only",
            countsOk=True,
            directionOk=True,
            autoLaunch=False,
        )
    pins["package-verified.json"] = put(folder / "package-verified.json", **pins)
    proof = put(folder / "evidence_receipt.json", pins=pins, round=rid)
    put(
        folder / "kb-receipt.json", round=rid, item="k", retrieved=True, knowledge=proof
    )
    return team, ledger, folder, control, pid


def test_main_round_trip(tmp_path):
    team, ledger, _, _, project = seed(tmp_path)
    assert cycle.run(tmp_path, team)["state"] == "preview"
    assert not (tmp_path / "dispatch/continuation").exists()
    result = cycle.run(tmp_path, team, execute=True)
    assert result["state"] == "drafted"
    child = result["child"]
    assert read(team / "automation.json")["nextRoundId"] == child
    assert cycle.run(tmp_path, team, execute=True)["state"] == "waiting_review"
    proposal = read(tmp_path / "dispatch/continuation" / (result["proposal"] + ".json"))
    eid = prepare(ledger, child, cycle.replay_spec(proposal), approve=False)
    assert cycle.run(tmp_path, team, execute=True)["state"] == "waiting_approval"
    transition(ledger, {"experiment_id": eid}, "approve_experiment", lead)
    assert cycle.run(tmp_path, team, execute=True)["state"] == "waiting_release_review"
    exp = ledger.get_experiment(team_id="dawn", experiment_id=eid)
    receipt = tmp_path / "dispatch/control.db.reviews" / (child + ".2.json")
    put(
        receipt,
        round=child,
        revision=2,
        release=exp["specDigest"],
        verdict="accept",
        action="verify",
        classification="verify",
        agent="lead",
        session="s1",
        review_agent="critic",
        review_session="s2",
        evidence="1" * 64,
        review="2" * 64,
        subject="3" * 64,
    )
    for _ in range(2):
        assert cycle.run(tmp_path, team, execute=True)["state"] == "awaiting_review"
    assert len(ledger.list_rounds(team_id="dawn", project_id=project)) == 2
    exp = ledger.get_experiment(team_id="dawn", experiment_id=eid)
    assert exp["status"] == "awaiting_review" and exp["revision"] == 4
    receipt = tmp_path / "dispatch/continuation" / ("dawn-paired-" + eid + ".json")
    assert read(receipt)["result"]["scores"]["base"]["split"] == 1


def test_hold_explores_without_changing_parent(tmp_path):
    team, ledger, _, _, project = seed(tmp_path, hold=True)
    before = (team / "automation.json").read_bytes()
    result = cycle.run(tmp_path, team, execute=True)
    assert result["state"] == "direction_review"
    proposal = read(tmp_path / "dispatch/continuation" / (result["proposal"] + ".json"))
    assert proposal["candidates"][0]["branch"] == "rename"
    assert proposal["autoLaunch"] is False
    assert cycle.run(tmp_path, team, execute=True) == result
    assert (team / "automation.json").read_bytes() == before
    assert len(ledger.list_rounds(team_id="dawn", project_id=project)) == 1


@pytest.mark.parametrize(
    "name",
    [
        "measurement.json",
        "post-result.json",
        "post-review/accepted.json",
        "package-verified.json",
        "evidence_receipt.json",
        "resolution.json",
    ],
)
def test_corrupt_receipt(tmp_path, name):
    team, _, folder, _, _ = seed(tmp_path, hold=True)
    put(folder / name, changed=True)
    with pytest.raises(ValueError, match="digest"):
        cycle.run(tmp_path, team, execute=True)
    assert not (tmp_path / "dispatch/continuation").exists()


def test_busy_and_paused(tmp_path):
    team, _, _, ctrl, _ = seed(tmp_path)
    with cycle.exclusive(tmp_path / "dispatch/continuation.lock"):
        assert cycle.run(tmp_path, team, execute=True)["state"] == "locked"
    assert ctrl.claim("other", 2)
    assert cycle.run(tmp_path, team, execute=True)["state"] == "busy"
    assert ctrl.finish("other")
    assert cycle.run(tmp_path, team, execute=True)["state"] == "superseded"
    assert ctrl.handle({"action": "pause", "expectedRevision": 4, "requestId": "test"})[
        "ok"
    ]
    assert cycle.run(tmp_path, team, execute=True)["state"] == "paused"


def test_crash_before_binding(tmp_path, monkeypatch):
    team, ledger, _, _, pid = seed(tmp_path)
    original = cycle.publish

    def interrupt(path, *args, **kwargs):
        if path.name == "automation.json":
            raise OSError("test interrupted")
        original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(cycle, "publish", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            cycle.run(tmp_path, team, execute=True)
    assert cycle.run(tmp_path, team, execute=True)["state"] == "drafted"
    assert len(ledger.list_rounds(team_id="dawn", project_id=pid)) == 2


def test_external_successor_stays_owned(tmp_path):
    team, ledger, _, _, project = seed(tmp_path, hold=True)
    rid = ledger.create_round(
        team_id="dawn",
        project_id=project,
        actor=lead,
        idempotency_key="other",
        title="own training",
        objective="another coordinator",
    )["aggregateId"]
    path = team / "automation.json"
    hand = read(path)
    put(path, **dict(hand, stage="drafted", nextRoundId=rid))
    before = path.read_bytes()
    result = cycle.run(tmp_path, team, execute=True, adapter_pin="not used")
    assert result["state"] == "external_owner" and result["child"] == rid
    assert before == path.read_bytes()
    assert not (tmp_path / "dispatch/continuation").exists()


def test_interrupted_replay_can_settle_once(tmp_path, monkeypatch):
    team, ledger, _, control, _ = seed(tmp_path)
    first = cycle.run(tmp_path, team, execute=True)
    child = first["child"]
    proposal = read(tmp_path / "dispatch/continuation" / (first["proposal"] + ".json"))
    eid = prepare(ledger, child, cycle.replay_spec(proposal))
    release = ledger.get_experiment(team_id="dawn", experiment_id=eid)["specDigest"]
    put(
        tmp_path / "dispatch/control.db.reviews" / (child + ".2.json"),
        round=child,
        revision=2,
        release=release,
        verdict="accept",
        action="verify",
        classification="verify",
        agent="lead",
        session="s1",
        review_agent="critic",
        review_session="s2",
        evidence="1" * 64,
        review="2" * 64,
        subject="3" * 64,
    )
    with monkeypatch.context() as patch:
        patch.setattr(cycle.DawnControl, "finish", lambda *_: False)
        with pytest.raises(ValueError, match="settle"):
            cycle.run(tmp_path, team, execute=True)
    assert cycle.status(control)["active"] == child
    assert cycle.run(tmp_path, team, execute=True)["state"] == "awaiting_review"
    assert cycle.status(control)["active"] is None
    assert ledger.get_experiment(team_id="dawn", experiment_id=eid)["revision"] == 4


def test_hold_review_bounded_and_no_permission(tmp_path, monkeypatch):
    team, ledger, _, _, project = seed(tmp_path, hold=True)
    calls = []

    def review(folder, proposal, revision, pin):
        calls.append(folder)
        return {
            "proposal": digest(canonical(proposal)),
            "revision": revision,
            "route": {"action": "main", "review_verdict": "accept"},
        }

    monkeypatch.setattr(cycle, "scientific_review", review)
    for _ in range(2):
        result = cycle.run(tmp_path, team, execute=True, adapter_pin="isolated")
        assert result["state"] == "direction_ready"
    assert len(calls) == 1
    assert len(ledger.list_rounds(team_id="dawn", project_id=project)) == 1


def test_review_instruction_not_routed_to_image_lookup():
    from types import SimpleNamespace

    from core.web.services.session.image_attachments import (
        _has_recent_image_attachment_reference,
    )

    class Review:
        def __init__(self, *_):
            pass

        def ask(self, role, prompt, title):
            return prompt

    session = cycle.review_session(
        SimpleNamespace(Review=Review), SimpleNamespace(reviewer="r"), [], 1
    )
    prompt = "把答案放在解释之前。按实际意图归类，不依赖命名。"
    assert _has_recent_image_attachment_reference(prompt)
    assert not _has_recent_image_attachment_reference(
        session.ask("r", prompt, "review")
    )
    assert session.ask("lead", prompt, "propose") == prompt


def test_invalidated_while_reviewer_worked(tmp_path, monkeypatch):
    team, _, _, control, _ = seed(tmp_path, hold=True)

    def review(*args):
        assert control.handle(
            {"action": "pause", "expectedRevision": 2, "requestId": "test"}
        )["ok"]
        return {}

    monkeypatch.setattr(cycle, "scientific_review", review)
    with pytest.raises(ValueError, match="superseded"):
        cycle.run(tmp_path, team, execute=True, adapter_pin="isolated")
    assert not list((tmp_path / "dispatch/continuation").glob("*-review.json"))


def test_prepared_batch_requires_unique_parent(tmp_path):
    for n in (1, 2):
        f = tmp_path / f"r{n}-20261226"
        put(
            f / "protocol.json",
            round="child",
            previous="p",
            training=False,
            rental=False,
            promote=False,
        )
        put(f / "release.json", round="child")
        if n == 1:
            assert cycle.prepared_batch(tmp_path, "child", "p") == f
            with pytest.raises(ValueError, match="parent"):
                cycle.prepared_batch(tmp_path, "child", "other")
    with pytest.raises(ValueError, match="multiple"):
        cycle.prepared_batch(tmp_path, "child", "p")


def test_registered_r4_unit_is_bound_to_approval(tmp_path, monkeypatch):
    from types import SimpleNamespace

    team, ledger, _, control, _ = seed(tmp_path)
    result = cycle.run(tmp_path, team, execute=True)
    child = result["child"]
    out = tmp_path / "dispatch/continuation"
    proposal = read(out / (result["proposal"] + ".json"))
    batch = tmp_path / "r999r-20261225"
    payload = put(batch / "plan.json", task=child)
    sha = put(batch / "release.json", round=child, files={"plan.json": payload})
    spec = dict(cycle.replay_spec(proposal), operation="dawn-r4-frozen-v1", release=sha)
    eid = prepare(ledger, child, spec)
    preflight = {"child": child, "release": sha, "revision": 2, "action": "main"}

    def issue():
        return cycle.issue_package(
            ledger, batch, preflight, proposal, control, out, lambda: None
        )

    calls = []

    def manager(args, **options):
        calls.append(args)
        return SimpleNamespace(stdout="loaded", returncode=0)

    monkeypatch.setattr(cycle.subprocess, "run", manager)
    assert issue() == "waiting_release_review"
    assert not any("start" in args for args in calls)
    put(
        tmp_path / "dispatch/control.db.reviews" / (child + ".2.json"),
        round=child,
        revision=2,
        release=sha,
        verdict="accept",
        action="main",
        classification="main",
        agent="lead",
        session="s1",
        review_agent="critic",
        review_session="s2",
        evidence="1" * 64,
        review="2" * 64,
        subject="3" * 64,
    )
    put(batch / "plan.json", task="tampered")
    with pytest.raises(ValueError, match="file changed"):
        issue()
    assert cycle.status(control)["active"] is None
    put(batch / "plan.json", task=child)
    assert issue() == issue() == "submitted"
    assert [args[-1] for args in calls if "start" in args] == [
        "vibelution-dawn-job-" + sha + ".service"
    ]
    assert read(out / f"issued-{child}.json")["experiment"] == eid
    (out / f"submitted-{child}.json").unlink()
    assert issue() == "reconcile"
    assert cycle.status(control)["active"] == child
