"""A sealed, reviewed frozen result may create only a new draft."""

import json

import pytest

from scripts import research_dawn_continuation as director
from scripts import research_dawn_return as returned
from tests.test_dawn_continuation import put, read, seed


@pytest.fixture
def frozen(tmp_path, monkeypatch):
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
    save("stats.json", **stats)
    for who in ("lead", "peer"):
        save(who + ".json", identity={"agent": who})
    result = save(
        "result.json",
        round=parent,
        release=release,
        measurement=stats,
        training=False,
        promote=False,
        updates=0,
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
            answer=json.dumps(answer),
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
        modelsUpdated=False,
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
                "operation": "dawn-frozen-test",
                "training": False,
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


def test_signed_frozen_result_drafts_once(tmp_path, frozen):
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
