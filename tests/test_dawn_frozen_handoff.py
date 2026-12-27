"""A sealed, reviewed frozen result may create only a new draft."""

import json

import pytest

from scripts import research_dawn_continuation as director
from scripts import research_dawn_return as returned
from tests.test_dawn_continuation import put, read, seed


@pytest.fixture
def frozen(tmp_path, monkeypatch, request):
    policy = getattr(request, "param", False)
    team, ledger, _, control, project = seed(tmp_path)
    hand = read(team / "automation.json")
    parent = hand["roundId"]
    batch = tmp_path / "r300a-20261227"
    put(tmp_path / "dispatch/active-return.json", round="rnd_" + "2" * 32)
    put(tmp_path / "dawn-p0/package-locations" / (parent + ".json"))
    marker = {"revision": 0}
    pins = {}

    def save(name, **data):
        pins[name] = put(batch / name, **data)
        return pins[name]

    program = save("program.json", sources=[])
    release = save("release.json", source=program)
    stats = {"updates": 0, "training": False, "promote": False}
    if policy:
        stats = {"promote": False, "qualified": False}
        save("measurement.json", **stats)
        save(
            "questions.json", train=[{"actions": ["wait"]}], holdout=[{"text": "test"}]
        )
        sources = ["1" * 64, "2" * 64]
        save("protocol.json", sha=sources)
        save(
            "admission.json",
            round=parent,
            release=release,
            verdict="accept",
            review="review",
            agent="lead",
            session="lead",
            review_agent="peer",
            review_session="peer",
        )
        lanes = []
        for i, source in enumerate(sources):
            raw = save(
                f"eval{i}-raw.json",
                round=parent,
                gpu=i,
                source=source,
                updates=1,
                weights="base",
                policy={"episodes": 1, "rows": 1},
                rows=[{"i": 0, "user": "test"}],
            )
            lanes.append(
                {"sha": raw, "exit": 0, "source": source, "ack": {"sha": source}}
            )
        save("remote-check.json", lanes=lanes)
    save("stats.json", **stats)
    for who in ("lead", "peer"):
        save(
            who + ".json",
            identity={"agent": who, "session": who},
            answer={"verdict": "accept", "release": release, "reason": "ok"},
        )
    result = save(
        "result.json",
        round=parent,
        release=release,
        measurement=stats,
        training=policy,
        promote=False,
        baseUpdated=False,
        weights={"common": {"weights": "base"}},
        updates=2 if policy else 0,
        sources=dict(pins),
    )
    put(batch / "completed.json", record=marker, result=result, summary=stats)
    reviews = []
    for who in ("lead", "peer"):
        role = "post-" + who
        d = batch / ("ds-" + role + "-1")
        subject = "a" * 64
        req = put(
            d / "request.json", content=subject + " " + result, agent=who, source=who
        )
        identity = {"session": who, "turn": who, "agent": who, "request": req}
        answer = {
            "result": result,
            "subject": subject,
            "verdict": "accept",
            "reason": "ok",
        }
        put(
            d / "accepted.json",
            **identity,
            answer=("```json\n" + json.dumps(answer) + "\n```")
            if policy
            else json.dumps(answer),
            usage={"source": "provider_usage", "totalTokens": 17, "llmModelId": "m"},
        )
        reviews.append(
            put(batch / (role + ".json"), identity=identity, answer=answer, model="m")
        )
    audit = save(
        "acceptance.json",
        round=parent,
        release=release,
        result=result,
        text="Check a new control",
        promote=False,
        review=reviews,
    )
    if policy:
        save("package-verified.json", release=release)
    proof = {
        "round": parent,
        "promote": False,
        "pins": pins,
        "summary": "Check a new control",
    }
    signoff = put(
        batch / "signoff.json",
        **proof,
        experiment="accepted",
        baseUpdated=False,
        modelsUpdated=policy,
    )
    put(batch / "evidence_receipt.json", **proof, signoff=signoff, review=audit)
    put(batch / "kb-receipt.json", round=parent, item=hand["knowledgeId"], audit=audit)
    # Keep the real SQLite transitions, draft binding and worker locks. Substitute only
    # the upstream signed experiment and its already checked archive.
    original = returned._experiment_snapshot

    def experiment(row):
        exp = original(row)
        exp.update(
            experimentId="accepted",
            reviewSummary=audit,
            spec={
                "operation": "dawn-idle-policy" if policy else "dawn-frozen-test",
                "training": policy,
                "review": "review",
                "rental": False,
                "promote": False,
            },
        )
        return exp

    monkeypatch.setattr(returned, "_experiment_snapshot", experiment)
    monkeypatch.setattr(
        returned,
        "_delivery",
        lambda *a, **kw: (batch, pins, {"source": program}, marker),
    )
    monkeypatch.setattr(
        director.subprocess, "run", lambda *a, **kw: pytest.fail("no launch")
    )
    return team, ledger, control, project, batch


@pytest.mark.parametrize(
    "frozen", [False, True], indirect=True, ids=["frozen", "policy"]
)
def test_signed_result_drafts_once(tmp_path, frozen):
    team, ledger, control, project, _ = frozen
    state = director.status(control)
    assert director.run(tmp_path, team)["state"] == "preview"
    run = director.run(tmp_path, team, execute=True)
    assert run["state"] == "drafted" and run["execution"] is False
    child = run["child"]
    assert ledger.get_round(team_id="dawn", round_id=child)["status"] == "draft"
    assert director.run(tmp_path, team, execute=True)["state"] == "waiting_review"
    assert len(ledger.list_rounds(team_id="dawn", project_id=project)) == 2
    assert not ledger.list_experiments(team_id="dawn", round_id=child)
    assert director.status(control) == state


@pytest.mark.parametrize(
    "bad",
    [
        "hold.json",
        "acceptance.json",
        "post-peer.json",
        "ds-post-peer-1/accepted.json",
        "ds-post-lead-1/request.json",
        "stats.json",
        "completed.json",
        "kb-receipt.json",
    ],
)
def test_unsigned_frozen_result_stays_recorded(tmp_path, frozen, bad):
    team, ledger, _, project, batch = frozen
    put(batch / bad, wrong=True)
    handoff = (team / "automation.json").read_bytes()
    assert director.run(tmp_path, team, execute=True)["state"] == "review_conflict"
    assert (team / "automation.json").read_bytes() == handoff
    assert len(ledger.list_rounds(team_id="dawn", project_id=project)) == 1


def test_missing_provider_usage_never_issues_draft(tmp_path, frozen):
    team, ledger, _, project, batch = frozen
    path = batch / "ds-post-peer-1/accepted.json"
    saved = read(path)
    saved["usage"]["totalTokens"] = 0
    put(path, **saved)
    assert director.run(tmp_path, team, execute=True)["state"] == "review_conflict"
    assert len(ledger.list_rounds(team_id="dawn", project_id=project)) == 1


def test_control_revision_and_pauses_take_precedence(tmp_path, frozen):
    team, ledger, control, project, _ = frozen
    assert control.claim("already-running", 2)
    assert director.run(tmp_path, team, execute=True)["state"] == "busy"
    assert control.finish("already-running")
    assert director.run(tmp_path, team, execute=True)["state"] == "review_conflict"
    assert control.handle(
        {"action": "pause", "expectedRevision": 4, "requestId": "test"}
    )["ok"]
    assert director.run(tmp_path, team, execute=True)["state"] == "paused"
    assert len(ledger.list_rounds(team_id="dawn", project_id=project)) == 1


@pytest.mark.parametrize("frozen", [True], indirect=True)
@pytest.mark.parametrize(
    "bad",
    [
        "measurement.json",
        "eval0-raw.json",
        "remote-check.json",
        "post-peer.json",
        "admission.json",
    ],
)
def test_policy_training_requires_bound_evidence(tmp_path, frozen, bad):
    team, ledger, _, project, batch = frozen
    put(batch / bad, wrong=True)
    assert director.run(tmp_path, team, execute=True)["state"] == "review_conflict"
    assert len(ledger.list_rounds(team_id="dawn", project_id=project)) == 1


@pytest.mark.parametrize(
    "bad", ["", "signed", "control", "receipt", "retry", "missing", "failed"]
)
def test_slot_repair_binds_the_only_reused_lane(tmp_path, bad):
    old = tmp_path / "r920-20261227"
    batch = tmp_path / "r921-20261227"
    files = {"weights.json": "1" * 64, "questions.json": "2" * 64}
    release = put(
        old / "release.json",
        round="parent",
        operation="dawn-idle-slot-policy",
        source="src",
        files=files,
    )
    reused = "3" * 64
    ack = {"name": "eval1", "sha": "program"}
    lanes = [
        {"exit": 1 if bad != "failed" else 0},
        {"ack": ack, "sha": reused, "exit": 0},
    ]
    failed = put(old / "failed-slots.json", release=release, snapshot={"lanes": lanes})
    prior = {
        "spec": read(old / "release.json") | {"release": release},
        "experimentId": "old",
        "reviewSummary": "closed " + (failed if bad != "signed" else "unknown"),
    }
    control = put(
        batch / "control.json",
        release=release,
        failed=failed,
        receipt=ack,
        experiment="old",
        reused=reused,
    )
    evidence = put(batch / "evidence.json", sources={"control.json": control})
    launch = put(
        batch / "launch.json",
        release="new",
        reused=[1],
        receipts=[{"name": "eval0"}, ack if bad != "receipt" else {}],
    )
    result = {
        "round": "parent",
        "release": "new",
        "sources": {"launch.json": launch, "eval1-raw.json": reused},
    }
    protocol = {"reuseControl": reused, "runLanes": [0, 1] if bad == "retry" else [0]}
    remote = {"reused": [1], "lanes": [{"ack": {"name": "eval0"}}, lanes[1]]}
    if bad == "control":
        remote["lanes"][1] = dict(lanes[1], sha="4" * 64)
    if bad == "missing":
        (old / "failed-slots.json").unlink()

    def check():
        returned._verify_slot_repair(
            batch, {**files, "evidence.json": evidence}, result, prior, remote, protocol
        )

    if bad:
        with pytest.raises(ValueError):
            check()
    else:
        check()
