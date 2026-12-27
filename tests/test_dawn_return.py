"""Exercise package and ledger boundaries without importing a live research service."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import research_dawn_continuation as c
from scripts import research_dawn_return as returned

PARENT = "rnd_" + "a" * 32
CHILD = "rnd_" + "b" * 32
EID = "exp_" + "c" * 32
NAME = "r205m-20260228"


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(c.canonical(data))
    return c.digest(path.read_bytes())


@pytest.fixture
def package(tmp_path, monkeypatch):
    team = tmp_path / "team"
    batch = tmp_path / NAME
    spec = {
        "operation": "interrupt-resume-flag",
        "parent": "rnd_" + "d" * 32,
        "source": "1" * 64,
        "training": False,
        "rental": False,
        "promote": False,
    }
    files = {
        "plan.json": put(batch / "plan.json", {**spec, "round": PARENT}),
        "questions.json": put(batch / "questions.json", {"cases": ["case"]}),
    }
    manifest = {
        "round": PARENT,
        "revision": 14,
        "files": files,
        "source": spec["source"],
        "scorer": c.digest(Path(returned.probe.__file__).read_bytes()),
    }
    spec["release"] = put(batch / "release.json", manifest)
    put(batch / "owner.json", {"round": PARENT, "release": spec["release"]})
    summary = {"net": 0}
    result = put(
        batch / "result.json",
        {
            "round": PARENT,
            "source": spec["source"],
            "weights": returned.probe.WEIGHTS,
            "updates": 0,
            "unchanged": 115,
            "measurement": summary,
        },
    )
    marker = {
        "batch": NAME,
        "child": PARENT,
        "release": spec["release"],
        "experiment": EID,
        "revision": 14,
        "source": spec["source"],
        "specDigest": "3" * 64,
    }
    put(batch / "issued.json", marker)
    put(batch / "measurement.json", summary)
    put(
        batch / "completed.json",
        {"record": marker, "result": result, "summary": summary},
    )
    put(
        batch / "settled.json",
        {"child": PARENT, "result": result, "state": "review_ready"},
    )
    entries = {**files, "release.json": spec["release"], "result.json": result}
    put(batch / "package-verified.json", entries)
    private = tmp_path / "dawn-p0/package-locations" / (PARENT + ".json")
    public = team / "iteration-packages" / (PARENT + ".json")
    put(
        private,
        {"seal": result, "locations": {EID + "/" + k: NAME + "/" + k for k in entries}},
    )
    put(
        public,
        {
            "teamId": "dawn",
            "roundId": PARENT,
            "experiments": [
                {
                    "experimentId": EID,
                    "mode": "evaluation",
                    "entries": [{"name": k, "sha256": v} for k, v in entries.items()],
                }
            ],
        },
    )
    exp = {
        "teamId": "dawn",
        "roundId": PARENT,
        "experimentId": EID,
        "executedBy": "dawn-interrupt-frozen",
        "status": "awaiting_review",
        "spec": spec,
        "specDigest": marker["specDigest"],
    }
    ledger = SimpleNamespace(
        list_experiments=lambda team_id, round_id: [exp] if round_id == PARENT else []
    )
    monkeypatch.setattr(returned, "_ledger", lambda _: ledger)
    monkeypatch.setattr(
        returned.probe,
        "score",
        lambda actual, cases: summary if cases == ["case"] else None,
    )
    hand = {
        "stage": "review_ready",
        "roundId": PARENT,
        "nextRoundId": "",
        "teamId": "dawn",
        "completedLanes": 1,
        "totalLanes": 1,
    }
    state = {"mode": "auto", "revision": 16, "active": None}
    return SimpleNamespace(
        team=team,
        private=private,
        public=public,
        batch=batch,
        ledger=ledger,
        exp=exp,
        hand=hand,
        state=state,
        check=lambda: returned.pending(tmp_path, team, hand, state),
    )


def test_pending_returns_verified_package_only(package):
    x = package
    r = x.check()
    assert (
        r["state"] == "awaiting_review"
        and r["experiment"] == EID
        and r["summary"] == {"net": 0}
    )
    x.state["active"] = CHILD
    assert x.check() is None
    x.state["active"] = None
    x.exp["spec"]["training"] = True
    x.exp["spec"]["operation"] = "other"
    assert x.check() is None


@pytest.mark.parametrize(
    "case",
    [
        "escape",
        "indirect",
        "measurement",
        "owner",
        "public",
        "program",
        "assignment",
        "extra",
        "stale",
    ],
)
def test_reject_drift(package, case):
    x = package
    if case == "escape":
        private = c.read(x.private)
        private["locations"][EID + "/result.json"] = "../result.json"
        put(x.private, private)
    elif case == "indirect":
        original = x.batch / "result.json"
        changed = x.batch / "alias.json"
        original.rename(changed)
        original.symlink_to(changed)
    elif case == "measurement":
        put(x.batch / "measurement.json", {"net": 2})
    elif case == "owner":
        put(x.batch / "owner.json", {"round": CHILD})
    elif case == "public":
        index = c.read(x.public)
        index["experiments"][0]["entries"].pop()
        put(x.public, index)
    elif case == "program":
        x.exp["spec"]["source"] = "bad"
    elif case == "assignment":
        x.exp["executedBy"] = "other"
    elif case == "extra":
        x.ledger.list_experiments = lambda **_: [x.exp, x.exp]
    else:
        x.exp["status"] = "accepted"
    with pytest.raises(ValueError):
        x.check()


def test_recognize_signed_external_draft_without_starting_it(
    tmp_path, package, monkeypatch
):
    x = package
    x.exp["status"] = "accepted"
    x.hand.update(stage="drafted", nextRoundId=CHILD, knowledgeId="kitem-receipt")

    def get_round(team_id, round_id):
        if round_id == PARENT:
            return {"status": "completed", "projectId": "p"}
        return {
            "status": "draft",
            "projectId": "p",
            "createdBy": "dawn-continuation",
            "createdRole": "research_lead",
            "objective": "承接 kitem-receipt。subject",
        }

    x.ledger.get_round = get_round
    monkeypatch.setattr(
        returned.feedback,
        "review_action",
        lambda *_: {"nextAction": "record_review", "knowledgeId": "kitem-receipt"},
    )
    status = returned.successor(tmp_path, x.team, x.hand, x.state)
    assert (
        status["child"] == CHILD
        and status["nextAction"] == "review_plan"
        and not status["execution"]
    )
    x.hand.update(knowledgeId="kitem-another")
    with pytest.raises(ValueError):
        returned.successor(tmp_path, x.team, x.hand, x.state)


def test_different_frozen_protocol_binds_files_without_reusing_score(
    package, monkeypatch
):
    x = package
    x.exp["executedBy"] = "other-frozen"
    x.exp["spec"]["operation"] = "natural-end"
    batch = x.batch
    manifest = c.read(batch / "release.json")
    manifest.update(
        operation="natural-end", training=False, rental=False, promote=False
    )
    manifest["files"]["protocol.json"] = put(batch / "protocol.json", {"version": 1})
    release = put(batch / "release.json", manifest)
    x.exp["spec"]["release"] = release
    marker = c.read(batch / "issued.json")
    marker["release"] = release
    put(batch / "issued.json", marker)
    hashes = c.read(batch / "package-verified.json")
    hashes["release.json"] = release
    hashes.update(manifest["files"])
    put(batch / "package-verified.json", hashes)
    index = c.read(x.private)
    index["locations"][EID + "/protocol.json"] = NAME + "/protocol.json"
    put(x.private, index)
    public = c.read(x.public)
    public["experiments"][0]["entries"] = [
        {"name": k, "sha256": v} for k, v in hashes.items()
    ]
    put(x.public, public)
    monkeypatch.setattr(
        returned.probe, "score", lambda *_: pytest.fail("foreign scorer")
    )
    status = returned.feedback.review_action(batch.parent, x.check())
    assert (
        status["verification"] == "package_only"
        and status["nextAction"] == "independent_review"
    )
    assert "threshold" not in status and not status["execution"]
    put(batch / "protocol.json", {"version": 2})
    with pytest.raises(ValueError, match="changed package"):
        x.check()
