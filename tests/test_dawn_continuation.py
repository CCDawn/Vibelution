"""Exercise real DawnControl, independent approvals and the SQLite handoff."""

import json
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


def test_review_session_shares_decision_definitions_and_keeps_roles_separate():
    from types import SimpleNamespace

    history = [{"action": "main", "branch": None}]

    class Review:
        def __init__(self, bridge, history, revision):
            self.bridge = bridge
            self.history = history
            self.revision = revision
            self.brief = "原始冻结证据。"
            self.evidence = "a" * 64
            self.snapshot = "snapshot"
            self.requests = []

        def ask(self, role, prompt, title):
            self.requests.append((role, prompt, title, self.brief))
            return prompt + "\n" + self.brief

    session = cycle.review_session(
        SimpleNamespace(Review=Review),
        SimpleNamespace(reviewer="review"),
        history,
        7,
    )
    prefix = "原始冻结证据。\n"
    assert session.brief.startswith(prefix)
    definition = session.brief.removeprefix(prefix)
    assert 0 < len(definition) <= 135
    assert "主要决策独立分类" in definition
    assert "main 直接检验" in definition
    assert "diagnose 定位" in definition
    assert "verify 按预定标准核对" in definition
    assert "可保留意见" in definition

    lead_prompt = "LEAD_ONLY_CLASS=main"
    review_prompt = "REVIEW_ONLY_CLASS=verify"
    lead = session.ask("lead", lead_prompt, "propose")
    review = session.ask("review", review_prompt, "review")
    assert lead == lead_prompt + "\n" + session.brief
    assert review == review_prompt + "\n" + session.brief
    assert lead.count(definition) == review.count(definition) == 1
    assert review_prompt not in lead and lead_prompt not in review
    assert session.requests == [
        ("lead", lead_prompt, "propose", session.brief),
        ("review", review_prompt, "review", session.brief),
    ]
    assert session.history is history
    assert session.revision == 7
    assert session.evidence == "a" * 64
    assert session.snapshot == "snapshot"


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


def recorded(
    root: Path,
    *,
    action="return_main",
    direction_ok=True,
    guidance="",
    batch_name="r101a-20260101",
):
    team = root / "team"
    team.mkdir()
    dispatch = root / "dispatch"
    dispatch.mkdir()
    control = cycle.DawnControl(dispatch / "control.db")
    if guidance:
        assert control.handle(
            {
                "action": "guide",
                "guidance": guidance,
                "expectedRevision": cycle.status(control)["revision"],
                "requestId": "synthetic-guide",
            }
        )["ok"]
    rid = "rnd_" + "1" * 32
    revision = cycle.status(control)["revision"]
    item = "synthetic-knowledge"
    folder = root / batch_name
    folder.mkdir()
    put(
        dispatch / "active-return.json",
        round="rnd_" + "2" * 32,
        revision=revision,
        batch="r000a-20260101",
    )
    measurement = put(folder / "measurement.json", synthetic=True)
    release = put(folder / "release.json", round=rid)
    proposal = put(folder / "post-lead/accepted.json", agent="author", session="p1")
    review_pin = put(folder / "post-review/accepted.json", agent="critic", session="p2")
    post = put(
        folder / "post-result.json",
        measurement=measurement,
        direction={
            "action": action,
            "agent": "author",
            "session": "p1",
            "review_agent": "critic",
            "review_session": "p2",
            "evidence": measurement,
        },
        proposal=proposal,
        review=review_pin,
        leadLabel="post-lead",
        reviewLabel="post-review",
        training=False,
        executedTraining=False,
        promote=False,
        followup=None,
    )
    admission_value = {
        "round": rid,
        "revision": revision,
        "release": release,
        "verdict": "accept",
        "action": "verify",
        "classification": "verify",
        "agent": "lead",
        "session": "s1",
        "review_agent": "critic",
        "review_session": "s2",
        "evidence": "1" * 64,
        "review": "2" * 64,
        "subject": "3" * 64,
    }
    admission = put(folder / "admission.json", **admission_value)
    review = dispatch / "control.db.reviews" / f"{rid}.{revision}.json"
    review.parent.mkdir(parents=True, exist_ok=True)
    review.write_text(json.dumps(admission_value, indent=2) + "\n", encoding="utf-8")
    assert control.claim(rid, revision, release_digest=release)
    assert control.finish(rid)
    current = cycle.status(control)["revision"]
    assert current == revision + 2
    resolution = put(
        folder / "resolution.json",
        measurement=measurement,
        raw=post,
        countsOk=True,
        directionOk=direction_ok,
        nextAction="record_only",
        autoLaunch=False,
        training=False,
        promote=False,
    )
    package_hashes = {
        "release.json": release,
        "admission.json": admission,
        "resolution.json": resolution,
        "post-result.json": post,
        "measurement.json": measurement,
    }
    package = put(folder / "package-verified.json", **package_hashes)
    pins = {
        **package_hashes,
        "package-verified.json": package,
        "post-lead/accepted.json": proposal,
        "post-review/accepted.json": review_pin,
    }
    signoff = put(
        folder / "signoff.json", round=rid, pins=pins, summary="synthetic record"
    )
    proof = put(
        folder / "evidence_receipt.json",
        round=rid,
        pins=pins,
        summary="synthetic record",
        signoff=signoff,
    )
    put(
        folder / "kb-receipt.json",
        round=rid,
        item=item,
        retrieved=True,
        knowledge=proof,
    )
    put(
        folder / "schedule.json",
        round=rid,
        status="recorded",
        nextAction="hold",
        autoLaunch=False,
        item=item,
        digest=release,
    )
    put(folder / "finish-control.json", active=None, mode="auto", revision=current)
    put(
        team / "automation.json",
        teamId="dawn",
        stage="recorded",
        roundId=rid,
        knowledgeId=item,
        nextRoundId="",
        completedLanes=1,
        totalLanes=1,
    )
    return {
        "team": team,
        "control": control,
        "folder": folder,
        "rid": rid,
        "current": current,
        "revision": revision,
        "pins": pins,
    }


@pytest.mark.parametrize(
    ("action", "direction_ok"),
    [("return_main", False), ("hold", True)],
)
def test_recorded_completed_batch_holds_without_dispatch(
    tmp_path, monkeypatch, action, direction_ok
):
    fixture = recorded(
        tmp_path,
        action=action,
        direction_ok=direction_ok,
        guidance="r101a synthetic history completed",
    )
    team = fixture["team"]

    def unavailable(*_args, **_kwargs):
        raise AssertionError("dispatch attempted")

    monkeypatch.setattr(cycle.subprocess, "run", unavailable)
    monkeypatch.setattr(cycle, "issue_package", unavailable)
    monkeypatch.setattr(cycle, "bind", unavailable)
    review = (
        tmp_path
        / "dispatch/control.db.reviews"
        / f"{fixture['rid']}.{fixture['revision']}.json"
    )
    assert digest(review.read_bytes()) != fixture["pins"]["admission.json"]
    before = (team / "automation.json").read_bytes()
    control_before = cycle.status(fixture["control"])
    expected = {
        "state": "hold",
        "reason": "record_only",
        "parent": fixture["rid"],
    }
    for _ in range(2):
        assert (
            cycle.run(
                tmp_path,
                team,
                execute=True,
                adapter_pin="synthetic-adapter",
                binding_pin="synthetic-binding",
            )
            == expected
        )
    assert (team / "automation.json").read_bytes() == before
    assert cycle.status(fixture["control"]) == control_before
    assert not (tmp_path / "dispatch/continuation").exists()


@pytest.mark.parametrize(
    "name",
    [
        "schedule.json",
        "post-lead/accepted.json",
        "post-review/accepted.json",
        "kb-receipt.json",
        "admission.json",
        "resolution.json",
        "package-verified.json",
    ],
)
def test_recorded_stop_rejects_missing_receipt(tmp_path, name):
    fixture = recorded(tmp_path, guidance="r101a synthetic")
    (fixture["folder"] / name).unlink()
    with pytest.raises(ValueError):
        cycle.run(tmp_path, fixture["team"], execute=True)


@pytest.mark.parametrize(
    "target", ["admission", "review", "package", "schedule", "resolution"]
)
def test_recorded_stop_rejects_tampered_receipt(tmp_path, target):
    fixture = recorded(tmp_path, guidance="r101a synthetic")
    folder = fixture["folder"]
    if target == "admission":
        put(folder / "admission.json", changed=True)
    elif target == "review":
        path = (
            tmp_path
            / "dispatch/control.db.reviews"
            / f"{fixture['rid']}.{fixture['revision']}.json"
        )
        put(path, **{**read(path), "verdict": "hold"})
    elif target == "package":
        put(folder / "package-verified.json", changed=True)
    elif target == "schedule":
        put(
            folder / "schedule.json",
            round=fixture["rid"],
            status="recorded",
            nextAction="launch",
            autoLaunch=False,
            item="synthetic-knowledge",
            digest=fixture["pins"]["release.json"],
        )
    else:
        put(folder / "resolution.json", changed=True)
    with pytest.raises(ValueError):
        cycle.run(tmp_path, fixture["team"], execute=True)


def test_recorded_stop_rejects_unsealed_package_entry(tmp_path):
    fixture = recorded(tmp_path, guidance="r101a synthetic")
    folder = fixture["folder"]
    pins = dict(fixture["pins"])
    package = read(folder / "package-verified.json")
    package["admission.json"] = "0" * 64
    pins["package-verified.json"] = put(folder / "package-verified.json", **package)
    signoff = put(
        folder / "signoff.json",
        round=fixture["rid"],
        pins=pins,
        summary="synthetic record",
    )
    proof = put(
        folder / "evidence_receipt.json",
        round=fixture["rid"],
        pins=pins,
        summary="synthetic record",
        signoff=signoff,
    )
    put(
        folder / "kb-receipt.json",
        round=fixture["rid"],
        item="synthetic-knowledge",
        retrieved=True,
        knowledge=proof,
    )
    with pytest.raises(ValueError, match="package"):
        cycle.run(tmp_path, fixture["team"], execute=True)


@pytest.mark.parametrize("kind", ["finish", "admission"])
def test_recorded_stop_rejects_old_control_version(tmp_path, kind):
    fixture = recorded(tmp_path, guidance="r101a synthetic")
    folder = fixture["folder"]
    if kind == "finish":
        put(
            folder / "finish-control.json",
            active=None,
            mode="auto",
            revision=fixture["current"] - 2,
        )
        assert cycle.run(tmp_path, fixture["team"], execute=True) == {
            "state": "waiting_return_ticket",
            "parent": fixture["rid"],
        }
        return
    else:
        (
            tmp_path
            / "dispatch/control.db.reviews"
            / f"{fixture['rid']}.{fixture['revision']}.json"
        ).unlink()
        put(
            tmp_path
            / "dispatch/control.db.reviews"
            / f"{fixture['rid']}.{fixture['revision'] - 2}.json",
            **read(folder / "admission.json"),
        )
    with pytest.raises(ValueError):
        cycle.run(tmp_path, fixture["team"], execute=True)


@pytest.mark.parametrize(
    ("stage", "next_round"),
    [
        ("recorded", "rnd_" + "3" * 32),
        ("drafted", "rnd_" + "3" * 32),
    ],
)
def test_recorded_stop_waits_for_successor(tmp_path, stage, next_round):
    fixture = recorded(tmp_path, guidance="r101a synthetic")
    path = fixture["team"] / "automation.json"
    put(path, **dict(read(path), stage=stage, nextRoundId=next_round))
    assert cycle.run(tmp_path, fixture["team"], execute=True) == {
        "state": "waiting_return_ticket",
        "parent": fixture["rid"],
    }
    assert not (tmp_path / "dispatch/continuation").exists()


def test_recorded_stop_leaves_active_control_busy(tmp_path):
    fixture = recorded(tmp_path, guidance="r101a synthetic")
    assert fixture["control"].claim("synthetic-active", fixture["current"])
    assert cycle.run(tmp_path, fixture["team"], execute=True) == {
        "state": "busy",
        "active": "synthetic-active",
    }
    assert not (tmp_path / "dispatch/continuation").exists()


@pytest.mark.parametrize("guidance", ["", "r202b completed in prose"])
def test_recorded_stop_requires_matching_guidance_hint(tmp_path, guidance):
    fixture = recorded(tmp_path, guidance=guidance)
    (fixture["folder"] / "admission.json").unlink()
    assert cycle.run(tmp_path, fixture["team"], execute=True) == {
        "state": "waiting_return_ticket",
        "parent": fixture["rid"],
    }


def test_recorded_stop_waits_for_unfinished_batch(tmp_path):
    fixture = recorded(tmp_path, guidance="r101a synthetic")
    (fixture["folder"] / "finish-control.json").unlink()
    assert cycle.run(tmp_path, fixture["team"], execute=True) == {
        "state": "waiting_return_ticket",
        "parent": fixture["rid"],
    }


def test_recorded_stop_rejects_ambiguous_batch_hint(tmp_path):
    fixture = recorded(tmp_path, guidance="r101a synthetic")
    (tmp_path / "r101a-20260102").mkdir()
    with pytest.raises(ValueError, match="recorded batch"):
        cycle.run(tmp_path, fixture["team"], execute=True)


def test_recorded_stop_rejects_symlinked_batch(tmp_path):
    fixture = recorded(
        tmp_path,
        guidance="r101a synthetic",
        batch_name="r102b-20260101",
    )
    link = tmp_path / "r101a-20260101"
    link.symlink_to(fixture["folder"], target_is_directory=True)
    with pytest.raises(ValueError, match="unsafe recorded batch"):
        cycle.run(tmp_path, fixture["team"], execute=True)


def test_recorded_stop_unrelated_folder_keeps_waiting(tmp_path):
    fixture = recorded(tmp_path, guidance="r101a unrelated")
    schedule = fixture["folder"] / "schedule.json"
    put(schedule, **dict(read(schedule), round="rnd_" + "3" * 32))
    (fixture["folder"] / "admission.json").unlink()
    assert (
        cycle.run(tmp_path, fixture["team"], execute=True)["state"]
        == "waiting_return_ticket"
    )


@pytest.mark.parametrize("changed", ["control", "handoff", "ticket"])
def test_recorded_stop_is_invalidated_during_verification(
    tmp_path, monkeypatch, changed
):
    from scripts import research_dawn_decisive as decisive

    fixture = recorded(tmp_path, guidance="r101a checking")
    signed = decisive.signed

    def advance(folder):
        proof = signed(folder)
        if changed == "control":
            assert fixture["control"].claim("new-task", fixture["current"])
        elif changed == "handoff":
            path = fixture["team"] / "automation.json"
            put(path, **dict(read(path), nextRoundId="rnd_" + "4" * 32))
        else:
            path = tmp_path / "dispatch/active-return.json"
            put(path, **dict(read(path), round=fixture["rid"]))
        return proof

    monkeypatch.setattr(decisive, "signed", advance)
    assert cycle.run(tmp_path, fixture["team"], execute=True)["state"] == "superseded"
