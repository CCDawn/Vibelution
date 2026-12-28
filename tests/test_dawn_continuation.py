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
    assert not _has_recent_image_attachment_reference(prompt)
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
    copy_training=False,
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
        executedTraining=copy_training,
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
    if copy_training:
        checkpoints = {}
        for name in ("fit0-branch.pt", "fit1-branch.pt"):
            checkpoint = folder / name
            checkpoint.write_bytes(("synthetic " + name).encode())
            checkpoints[name] = digest(checkpoint.read_bytes())
        fit_check = put(
            folder / "fit-check.json",
            checkpoints=[
                checkpoints["fit0-branch.pt"],
                checkpoints["fit1-branch.pt"],
            ],
        )
        package_hashes.update(
            {
                "fit-check.json": fit_check,
                **checkpoints,
            }
        )
    package = put(folder / "package-verified.json", **package_hashes)
    pins = {
        **package_hashes,
        "package-verified.json": package,
        "post-lead/accepted.json": proposal,
        "post-review/accepted.json": review_pin,
    }
    signoff = put(
        folder / "signoff.json",
        round=rid,
        pins=pins,
        summary="synthetic record",
        **(
            {"modelsUpdated": True, "baseUpdated": False, "promote": False}
            if copy_training
            else {}
        ),
    )
    proof = put(
        folder / "evidence_receipt.json",
        round=rid,
        pins=pins,
        summary="synthetic record",
        signoff=signoff,
        **({"promote": False} if copy_training else {}),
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


def reseal(
    fixture,
    *,
    package=None,
    pins_update=None,
    signoff_update=None,
    record_update=None,
    remove_pins=(),
    remove_signoff=(),
):
    folder = fixture["folder"]
    pins = dict(fixture["pins"])
    if package is not None:
        pins["package-verified.json"] = put(folder / "package-verified.json", **package)
    if pins_update:
        pins.update(pins_update)
    for name in remove_pins:
        pins.pop(name, None)
    signoff = read(folder / "signoff.json")
    if signoff_update:
        signoff.update(signoff_update)
    for name in remove_signoff:
        signoff.pop(name, None)
    signoff.update(round=fixture["rid"], pins=pins, summary="synthetic record")
    signoff_pin = put(folder / "signoff.json", **signoff)
    record = read(folder / "evidence_receipt.json")
    if record_update:
        record.update(record_update)
    record.update(pins=pins, signoff=signoff_pin)
    proof = put(folder / "evidence_receipt.json", **record)
    put(
        folder / "kb-receipt.json",
        round=fixture["rid"],
        item="synthetic-knowledge",
        retrieved=True,
        knowledge=proof,
    )
    fixture["pins"] = pins
    return pins


def copy_recorded(root):
    return recorded(
        root,
        action="hold",
        direction_ok=True,
        guidance="r101a synthetic copy training",
        copy_training=True,
    )


@pytest.mark.parametrize(
    ("action", "direction_ok", "copy_training"),
    [
        ("return_main", False, False),
        ("hold", True, False),
        ("hold", True, True),
        ("hold", False, True),
    ],
)
def test_recorded_completed_batch_holds_without_dispatch(
    tmp_path, monkeypatch, action, direction_ok, copy_training
):
    fixture = recorded(
        tmp_path,
        action=action,
        direction_ok=direction_ok,
        guidance="r101a synthetic history completed",
        copy_training=copy_training,
    )
    team = fixture["team"]

    def unavailable(*_args, **_kwargs):
        raise AssertionError("dispatch attempted")

    monkeypatch.setattr(cycle.subprocess, "run", unavailable)
    monkeypatch.setattr(cycle, "issue_package", unavailable)
    monkeypatch.setattr(cycle, "bind", unavailable)
    monkeypatch.setattr(cycle, "dispatch", unavailable)
    review = (
        tmp_path
        / "dispatch/control.db.reviews"
        / f"{fixture['rid']}.{fixture['revision']}.json"
    )
    assert digest(review.read_bytes()) != fixture["pins"]["admission.json"]
    folder = fixture["folder"]

    def snapshot():
        return {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    saved = snapshot()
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
    assert snapshot() == saved
    assert not (tmp_path / "dispatch/continuation").exists()


def test_recorded_stop_keeps_legacy_zero_training_record(tmp_path):
    fixture = recorded(
        tmp_path,
        action="hold",
        direction_ok=True,
        guidance="r101a synthetic legacy",
    )
    folder = fixture["folder"]
    assert "fit-check.json" not in fixture["pins"]
    record = read(folder / "evidence_receipt.json")
    signoff = read(folder / "signoff.json")
    assert set(record) == {"pins", "round", "signoff", "summary"}
    assert set(signoff) == {"pins", "round", "summary"}
    assert cycle.run(tmp_path, fixture["team"], execute=True) == {
        "state": "hold",
        "reason": "record_only",
        "parent": fixture["rid"],
    }
    assert not (tmp_path / "dispatch/continuation").exists()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("modelsUpdated", False),
        ("baseUpdated", True),
        ("promote", True),
        ("modelsUpdated", None),
        ("baseUpdated", None),
        ("promote", None),
    ],
)
def test_recorded_stop_rejects_unverified_training_copy_signoff_fields(
    tmp_path, field, value
):
    fixture = copy_recorded(tmp_path)
    if value is None:
        reseal(fixture, remove_signoff=(field,))
    else:
        reseal(fixture, signoff_update={field: value})
    with pytest.raises(ValueError, match="recorded post-result mismatch"):
        cycle.run(tmp_path, fixture["team"], execute=True)
    assert not (tmp_path / "dispatch/continuation").exists()


@pytest.mark.parametrize("promote", [True, None])
def test_recorded_stop_rejects_unverified_training_copy_outer_promote(
    tmp_path, promote
):
    fixture = copy_recorded(tmp_path)
    reseal(fixture, record_update={"promote": promote})
    with pytest.raises(ValueError, match="recorded post-result mismatch"):
        cycle.run(tmp_path, fixture["team"], execute=True)
    assert not (tmp_path / "dispatch/continuation").exists()


def test_recorded_stop_rejects_outer_training_copy_flags_without_signoff_fields(
    tmp_path,
):
    fixture = copy_recorded(tmp_path)
    reseal(
        fixture,
        remove_signoff=("modelsUpdated", "baseUpdated", "promote"),
        record_update={"modelsUpdated": True, "baseUpdated": False},
    )
    with pytest.raises(ValueError, match="recorded post-result mismatch"):
        cycle.run(tmp_path, fixture["team"], execute=True)
    assert not (tmp_path / "dispatch/continuation").exists()


def test_recorded_stop_rejects_training_copy_successor_route(tmp_path):
    fixture = recorded(
        tmp_path,
        action="return_main",
        direction_ok=False,
        guidance="r101a synthetic copy training",
        copy_training=True,
    )
    with pytest.raises(ValueError, match="recorded post-result mismatch"):
        cycle.run(tmp_path, fixture["team"], execute=True)
    assert not (tmp_path / "dispatch/continuation").exists()


@pytest.mark.parametrize(
    "case",
    [
        "missing pin fit-check",
        "missing pin checkpoint",
        "missing package fit-check",
        "missing package checkpoint",
        "package digest mismatch",
        "missing fit-check file",
        "tampered fit-check",
    ],
)
def test_recorded_stop_rejects_unsealed_training_copy_artifacts(tmp_path, case):
    fixture = copy_recorded(tmp_path)
    folder = fixture["folder"]
    if case == "missing pin fit-check":
        reseal(fixture, remove_pins=("fit-check.json",))
    elif case == "missing pin checkpoint":
        reseal(fixture, remove_pins=("fit0-branch.pt",))
    elif case == "missing package fit-check":
        package = read(folder / "package-verified.json")
        package.pop("fit-check.json")
        reseal(fixture, package=package)
    elif case == "missing package checkpoint":
        package = read(folder / "package-verified.json")
        package.pop("fit1-branch.pt")
        reseal(fixture, package=package)
    elif case == "package digest mismatch":
        package = read(folder / "package-verified.json")
        package["fit1-branch.pt"] = "0" * 64
        reseal(fixture, package=package)
    elif case == "missing fit-check file":
        (folder / "fit-check.json").unlink()
    else:
        put(folder / "fit-check.json", checkpoints=[])
    with pytest.raises(ValueError):
        cycle.run(tmp_path, fixture["team"], execute=True)
    assert not (tmp_path / "dispatch/continuation").exists()


@pytest.mark.parametrize(
    "case",
    [
        "reversed",
        "duplicate",
        "missing",
        "object",
        "filename",
        "wrong digest",
        "not list",
    ],
)
def test_recorded_stop_rejects_invalid_training_copy_checkpoints(tmp_path, case):
    fixture = copy_recorded(tmp_path)
    folder = fixture["folder"]
    fit0 = fixture["pins"]["fit0-branch.pt"]
    fit1 = fixture["pins"]["fit1-branch.pt"]
    if case == "reversed":
        checkpoints = [fit1, fit0]
    elif case == "duplicate":
        checkpoints = [fit0, fit0]
    elif case == "missing":
        checkpoints = [fit0]
    elif case == "object":
        checkpoints = [
            {"name": "fit0-branch.pt", "sha256": fit0},
            {"name": "fit1-branch.pt", "sha256": fit1},
        ]
    elif case == "filename":
        checkpoints = ["fit0-branch.pt", "fit1-branch.pt"]
    elif case == "wrong digest":
        checkpoints = [fit0, "0" * 64]
    else:
        checkpoints = {"fit0-branch.pt": fit0}
    fit_check = put(folder / "fit-check.json", checkpoints=checkpoints)
    package = read(folder / "package-verified.json")
    package["fit-check.json"] = fit_check
    reseal(fixture, package=package, pins_update={"fit-check.json": fit_check})
    with pytest.raises(ValueError, match="recorded checkpoint"):
        cycle.run(tmp_path, fixture["team"], execute=True)
    assert not (tmp_path / "dispatch/continuation").exists()


def test_recorded_stop_rejects_duplicate_pinned_training_copy_digests(tmp_path):
    fixture = copy_recorded(tmp_path)
    folder = fixture["folder"]
    shared = fixture["pins"]["fit0-branch.pt"]
    fit_check = put(folder / "fit-check.json", checkpoints=[shared, shared])
    package = read(folder / "package-verified.json")
    package.update(
        {
            "fit-check.json": fit_check,
            "fit0-branch.pt": shared,
            "fit1-branch.pt": shared,
        }
    )
    reseal(
        fixture,
        package=package,
        pins_update={
            "fit-check.json": fit_check,
            "fit1-branch.pt": shared,
        },
    )
    with pytest.raises(ValueError, match="recorded checkpoint"):
        cycle.run(tmp_path, fixture["team"], execute=True)
    assert not (tmp_path / "dispatch/continuation").exists()


@pytest.mark.parametrize(
    "name",
    [
        "schedule.json",
        "post-lead/accepted.json",
        "post-review/accepted.json",
        "kb-receipt.json",
        "signoff.json",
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
    "target",
    ["admission", "review", "package", "schedule", "resolution", "signoff"],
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
    elif target == "signoff":
        put(folder / "signoff.json", changed=True)
    else:
        put(folder / "resolution.json", changed=True)
    with pytest.raises(ValueError):
        cycle.run(tmp_path, fixture["team"], execute=True)


def test_recorded_stop_rejects_unsealed_package_entry(tmp_path):
    fixture = recorded(tmp_path, guidance="r101a synthetic")
    folder = fixture["folder"]
    package = read(folder / "package-verified.json")
    package["admission.json"] = "0" * 64
    reseal(fixture, package=package)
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


def followed_draft(root: Path, *, mutate=None):
    team, ledger, folder, control, project = seed(root)
    rid = read(team / "automation.json")["roundId"]
    pins = read(folder / "evidence_receipt.json")["pins"]
    pins["protocol.json"] = put(
        folder / "protocol.json", round=rid, training=False, rental=False, promote=False
    )
    signoff = put(
        folder / "signoff.json",
        round=rid,
        pins=pins,
        summary="synthetic frozen",
        modelsUpdated=False,
        baseUpdated=False,
        promote=False,
    )
    proof = put(
        folder / "evidence_receipt.json",
        round=rid,
        pins=pins,
        summary="synthetic frozen",
        signoff=signoff,
        promote=False,
    )
    put(
        folder / "kb-receipt.json",
        round=rid,
        item="k",
        retrieved=True,
        knowledge=proof,
    )
    child = ledger.create_round(
        team_id="dawn",
        project_id=project,
        actor=cycle.OWNER,
        idempotency_key="handed-draft",
        title="successor",
        objective="synthetic successor draft",
    )["aggregateId"]
    path = team / "automation.json"
    handoff = dict(
        read(path),
        stage="drafted",
        nextRoundId=child,
        completedLanes=1,
        totalLanes=1,
    )
    put(path, **handoff)
    state = cycle.status(control)
    put(
        root / "dispatch/active-return.json",
        round="rnd_" + "2" * 32,
        revision=state["revision"],
        batch="r000a-20260101",
        kind="completed_training",
    )
    put(folder / "finish-control.json", active=None, mode="auto", revision=state["revision"])
    proposal = cycle.plan(folder, handoff)
    follow = {
        "parent": rid,
        "child": child,
        "status": "drafted",
        "controller": digest(canonical({"controller": "synthetic"})),
        "workflow": digest(canonical(proposal)),
        "knowledge": "k",
        "proposal": proposal,
        "execution": False,
        "warnings": [],
    }
    put(folder / "follow-result.json", **follow)
    fixture = {
        "team": team,
        "ledger": ledger,
        "folder": folder,
        "control": control,
        "project": project,
        "path": path,
        "rid": rid,
        "child": child,
        "proposal": proposal,
        "follow": follow,
    }
    if mutate is not None:
        mutate(fixture)
    return fixture


def test_handed_draft_waits_for_review_without_mutation(tmp_path, monkeypatch):
    fixture = followed_draft(tmp_path)
    team = fixture["team"]
    folder = fixture["folder"]
    state = cycle.status(fixture["control"])
    handoff = (team / "automation.json").read_bytes()
    ticket = (tmp_path / "dispatch/active-return.json").read_bytes()
    receipts = {p: p.read_bytes() for p in folder.iterdir() if p.is_file()}
    child = fixture["ledger"].get_round(team_id="dawn", round_id=fixture["child"])
    rounds = fixture["ledger"].list_rounds(
        team_id="dawn", project_id=fixture["project"]
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("handoff recognition attempted execution")

    for name in (
        "bind",
        "dispatch",
        "prepared_batch",
        "review_package",
        "issue_package",
    ):
        monkeypatch.setattr(cycle, name, forbidden)

    expected = {
        "state": "waiting_review",
        "parent": fixture["rid"],
        "child": fixture["child"],
    }
    for run in (False, True):
        assert cycle.run(tmp_path, team, execute=run, adapter_pin="unused") == expected
    assert cycle.status(fixture["control"]) == state
    assert (team / "automation.json").read_bytes() == handoff
    assert (tmp_path / "dispatch/active-return.json").read_bytes() == ticket
    assert {p: p.read_bytes() for p in folder.iterdir() if p.is_file()} == receipts
    assert (
        fixture["ledger"].get_round(team_id="dawn", round_id=fixture["child"])
        == child
    )
    assert (
        fixture["ledger"].list_rounds(
            team_id="dawn", project_id=fixture["project"]
        )
        == rounds
    )
    assert not (tmp_path / "dispatch/continuation").exists()


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "warnings",
        "execution",
        "status",
        "proposal",
        "knowledge",
        "controller",
        "workflow",
        "protocol",
        "finish-active",
        "finish-mode",
        "finish-revision",
        "models",
        "base",
        "signoff-promote",
        "receipt-promote",
        "unsealed",
        "ticket-kind",
        "changed-protocol",
    ],
)
def test_handed_draft_mismatch_keeps_waiting_return_ticket(tmp_path, change):
    def mutate(fixture):
        folder = fixture["folder"]
        follow_path = folder / "follow-result.json"
        follow = dict(fixture["follow"])
        if change == "missing":
            follow_path.unlink()
            return
        if change == "changed-protocol":
            protocol = folder / "protocol.json"
            put(protocol, **dict(read(protocol), note="unsealed edit"))
            return
        if change == "ticket-kind":
            path = fixture["team"].parent / "dispatch/active-return.json"
            put(path, **dict(read(path), kind="synthetic_other"))
            return
        if change == "warnings":
            follow["warnings"] = ["synthetic warning"]
        elif change == "execution":
            follow["execution"] = True
        elif change == "status":
            follow["status"] = "ready"
        elif change == "proposal":
            follow["proposal"] = dict(follow["proposal"], title="changed")
        elif change == "knowledge":
            follow["knowledge"] = "other"
        elif change == "controller":
            follow["controller"] = "not-a-digest"
        elif change == "workflow":
            follow["workflow"] = "not-a-digest"
        elif change == "protocol":
            put(folder / "protocol.json", round=fixture["rid"], training=True)
            return
        elif change.startswith("finish-"):
            finished = read(folder / "finish-control.json")
            key = {
                "finish-active": "active",
                "finish-mode": "mode",
                "finish-revision": "revision",
            }[change]
            finished[key] = {
                "active": "synthetic-active",
                "mode": "manual",
                "revision": finished["revision"] + 1,
            }[key]
            put(folder / "finish-control.json", **finished)
            return
        else:
            signoff = read(folder / "signoff.json")
            record = read(folder / "evidence_receipt.json")
            if change == "models":
                signoff["modelsUpdated"] = True
            elif change == "base":
                signoff["baseUpdated"] = True
            elif change == "signoff-promote":
                signoff["promote"] = True
            elif change == "receipt-promote":
                record["promote"] = True
            elif change == "unsealed":
                put(folder / "signoff.json", **dict(signoff, summary="tampered"))
                return
            if change != "receipt-promote":
                signoff_pin = put(folder / "signoff.json", **signoff)
                record["signoff"] = signoff_pin
            proof = put(folder / "evidence_receipt.json", **record)
            put(
                folder / "kb-receipt.json",
                round=fixture["rid"],
                item="k",
                retrieved=True,
                knowledge=proof,
            )
            return
        put(follow_path, **follow)

    fixture = followed_draft(tmp_path, mutate=mutate)
    assert cycle.tick(tmp_path, fixture["team"], execute=True) == {
        "state": "waiting_return_ticket",
        "parent": fixture["rid"],
    }
    assert not (tmp_path / "dispatch/continuation").exists()


@pytest.mark.parametrize("kind", ["foreign_owner", "ready_child", "foreign_project"])
def test_handed_draft_requires_owned_native_draft(tmp_path, kind):
    fixture = followed_draft(tmp_path)
    ledger = fixture["ledger"]
    if kind == "foreign_owner":
        child = ledger.create_round(
            team_id="dawn",
            project_id=fixture["project"],
            actor=lead,
            idempotency_key="foreign-child",
            title="foreign",
            objective="foreign successor",
        )["aggregateId"]
    elif kind == "ready_child":
        child = fixture["child"]
        transition(ledger, {"round_id": child}, "approve_round", lead)
    else:
        project = ledger.create_project(
            team_id="dawn",
            actor=lead,
            idempotency_key="other-project",
            title="Other",
            research_direction="pairs",
        )["aggregateId"]
        child = ledger.create_round(
            team_id="dawn",
            project_id=project,
            actor=cycle.OWNER,
            idempotency_key="foreign-child",
            title="foreign",
            objective="foreign successor",
        )["aggregateId"]
    handoff = dict(read(fixture["path"]), nextRoundId=child)
    put(fixture["path"], **handoff)
    put(
        fixture["folder"] / "follow-result.json",
        **dict(fixture["follow"], child=child),
    )
    assert cycle.tick(tmp_path, fixture["team"], execute=True) == {
        "state": "waiting_return_ticket",
        "parent": fixture["rid"],
    }


def test_handed_draft_rejects_ambiguous_folder(tmp_path):
    fixture = followed_draft(tmp_path)
    other = tmp_path / "r998q-20261225"
    put(other / "follow-result.json", **fixture["follow"])
    with pytest.raises(ValueError, match="ambiguous"):
        cycle.tick(tmp_path, fixture["team"], execute=True)


def test_handed_draft_rejects_symlinked_folder(tmp_path):
    fixture = followed_draft(tmp_path)
    link = tmp_path / "r997q-20261225"
    link.symlink_to(fixture["folder"], target_is_directory=True)
    with pytest.raises(ValueError, match="unsafe"):
        cycle.tick(tmp_path, fixture["team"], execute=True)


@pytest.mark.parametrize("changed", ["control", "handoff", "ticket", "finish", "follow"])
def test_handed_draft_is_invalidated_during_verification(
    tmp_path, monkeypatch, changed
):
    from scripts import research_dawn_decisive as decisive

    fixture = followed_draft(tmp_path)
    signed = decisive.signed

    def advance(folder):
        proof = signed(folder)
        if changed == "control":
            assert fixture["control"].claim(
                "new-task", cycle.status(fixture["control"])["revision"]
            )
        elif changed == "handoff":
            put(
                fixture["path"],
                **dict(read(fixture["path"]), nextRoundId="rnd_" + "4" * 32),
            )
        elif changed == "ticket":
            put(
                tmp_path / "dispatch/active-return.json",
                **dict(read(tmp_path / "dispatch/active-return.json"), round=fixture["rid"]),
            )
        elif changed == "finish":
            put(
                folder / "finish-control.json",
                **dict(
                    read(folder / "finish-control.json"),
                    revision=cycle.status(fixture["control"])["revision"] + 1,
                ),
            )
        else:
            put(
                folder / "follow-result.json",
                **dict(read(folder / "follow-result.json"), warnings=["late"]),
            )
        return proof

    monkeypatch.setattr(decisive, "signed", advance)
    assert cycle.tick(tmp_path, fixture["team"], execute=True) == {
        "state": "superseded"
    }


def test_ticket_change_while_reading_hold_supersedes_draft(tmp_path, monkeypatch):
    from scripts import research_dawn_feedback as feedback

    fixture = followed_draft(tmp_path)
    ticket = tmp_path / "dispatch/active-return.json"

    def change_ticket(*_args):
        put(ticket, **dict(read(ticket), round=fixture["rid"]))
        return {"state": "revision_required"}

    monkeypatch.setattr(feedback, "held_action", change_ticket)
    assert cycle.tick(tmp_path, fixture["team"]) == {"state": "superseded"}

@pytest.mark.parametrize("message,expected", [
    ("上一版有歧义，请区分事实和待办意图。", False),
    ("解释这个用户意图。", False),
    ("按意图归类，再对比刚才的截图。", True),
    ("看看之前的示意图。", True),
    ("请看前面那份创意图。", True),
    ("请注意图片上刚才标出的点。", True),
    ("看上一张图，说明用户的意图。", True),
])
def test_text_intent_does_not_swallow_image_references(message, expected):
    from core.web.services.session.image_attachments import _has_recent_image_attachment_reference

    assert _has_recent_image_attachment_reference(message) is expected
