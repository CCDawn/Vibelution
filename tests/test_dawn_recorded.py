"""Regression coverage for recorded handoffs drafting one pending successor."""

import pytest

from scripts import research_dawn_continuation as cycle
from scripts import research_dawn_return as returned
from tests.test_dawn_continuation import put, read, seed

STALE_ROUND = "rnd_" + "2" * 32


def fixture(root, monkeypatch, *, ticket):
    team, ledger, _, control, project = seed(root)
    path = team / "automation.json"
    handoff = read(path)
    state = cycle.status(control)
    assert state["mode"] == "auto"
    assert state["active"] is None

    pin = root / "dispatch/active-return.json"
    if ticket == "stale":
        put(
            pin,
            round=STALE_ROUND,
            revision=state["revision"],
            batch="r000a-20260101",
        )
    else:
        pin.unlink()

    proposal = {
        "parent": handoff["roundId"],
        "knowledge": handoff["knowledgeId"],
        "title": "synthetic recorded successor",
        "question": "Which bounded successor follows this recorded result?",
        "falsifier": "No draft is bound to the recorded parent.",
    }
    calls = []

    def recorded_proposal(*args, **kwargs):
        calls.append((args, kwargs))
        return proposal

    monkeypatch.setattr(returned, "recorded_proposal", recorded_proposal, raising=False)

    def forbidden_launch(*args, **kwargs):
        raise AssertionError("recorded draft must not launch")

    monkeypatch.setattr(cycle.subprocess, "run", forbidden_launch)
    return {
        "team": team,
        "ledger": ledger,
        "control": control,
        "project": project,
        "path": path,
        "pin": pin,
        "handoff": handoff,
        "proposal": proposal,
        "calls": calls,
    }


def snapshot(case):
    pin = case["pin"]
    parent = case["handoff"]["roundId"]
    return {
        "rounds": case["ledger"].list_rounds(
            team_id="dawn", project_id=case["project"]
        ),
        "experiments": case["ledger"].list_experiments(team_id="dawn", round_id=parent),
        "handoff": case["path"].read_bytes(),
        "ticket": pin.read_bytes() if pin.exists() else None,
        "control": cycle.status(case["control"]),
    }


@pytest.mark.parametrize("ticket", ["stale", "missing"])
def test_recorded_handoff_previews_then_drafts_once(tmp_path, monkeypatch, ticket):
    case = fixture(tmp_path, monkeypatch, ticket=ticket)
    before = snapshot(case)

    preview = cycle.run(tmp_path, case["team"])
    assert preview["state"] == "preview"
    assert case["calls"]
    assert snapshot(case) == before
    assert not (tmp_path / "dispatch/continuation").exists()
    assert not (tmp_path / "dispatch/continuation-status.json").exists()

    first = cycle.run(tmp_path, case["team"], execute=True)
    assert first["state"] == "drafted"
    child = first["child"]
    parent = case["handoff"]["roundId"]
    draft = case["ledger"].get_round(team_id="dawn", round_id=child)
    assert draft["projectId"] == case["project"]
    assert draft["status"] == "draft"
    assert draft["createdBy"] == cycle.OWNER.actor_id
    assert draft["title"] == case["proposal"]["title"]
    assert draft["roundId"] != parent

    handoff = read(case["path"])
    assert handoff["stage"] == "drafted"
    assert handoff["roundId"] == parent
    assert handoff["nextRoundId"] == child
    assert handoff["knowledgeId"] == case["handoff"]["knowledgeId"]
    rounds = case["ledger"].list_rounds(team_id="dawn", project_id=case["project"])
    assert len(rounds) == 2
    assert {item["roundId"] for item in rounds} == {parent, child}
    assert cycle.status(case["control"]) == before["control"]
    assert snapshot(case)["ticket"] == before["ticket"]

    after = snapshot(case)
    for execute in (False, True):
        repeat = cycle.run(tmp_path, case["team"], execute=execute)
        assert repeat.get("child") in (None, child)
        assert snapshot(case) == after
        assert cycle.status(case["control"]) == before["control"]
        assert (
            len(case["ledger"].list_rounds(team_id="dawn", project_id=case["project"]))
            == 2
        )
        assert not (tmp_path / "dispatch/continuation").exists()


def test_recorded_handoff_recovers_once_after_publish_interrupt(tmp_path, monkeypatch):
    case = fixture(tmp_path, monkeypatch, ticket="stale")
    before = snapshot(case)
    original = cycle.publish

    def interrupt(path, *args, **kwargs):
        if path.name == "automation.json":
            raise OSError("handoff publish interrupted")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(cycle, "publish", interrupt)
        with pytest.raises(OSError, match="handoff publish interrupted"):
            cycle.run(tmp_path, case["team"], execute=True)

    parent = case["handoff"]["roundId"]
    rounds = case["ledger"].list_rounds(team_id="dawn", project_id=case["project"])
    assert len(rounds) == 2
    [child] = [item["roundId"] for item in rounds if item["roundId"] != parent]
    assert case["path"].read_bytes() == before["handoff"]
    assert case["pin"].read_bytes() == before["ticket"]
    assert cycle.status(case["control"]) == before["control"]

    recovered = cycle.run(tmp_path, case["team"], execute=True)
    assert recovered["state"] == "drafted"
    assert recovered["child"] == child
    rounds = case["ledger"].list_rounds(team_id="dawn", project_id=case["project"])
    assert len(rounds) == 2
    assert {item["roundId"] for item in rounds} == {parent, child}
    assert read(case["path"])["nextRoundId"] == child
    assert cycle.status(case["control"]) == before["control"]
    assert case["pin"].read_bytes() == before["ticket"]

    again = cycle.run(tmp_path, case["team"], execute=True)
    assert again.get("child") in (None, child)
    assert (
        len(case["ledger"].list_rounds(team_id="dawn", project_id=case["project"])) == 2
    )
    assert case["pin"].read_bytes() == before["ticket"]


def test_recorded_handoff_never_races_another_writer(tmp_path, monkeypatch):
    case = fixture(tmp_path, monkeypatch, ticket="stale")
    before = snapshot(case)
    for name in (
        "dispatch/continuation.lock",
        "dispatch/autonomy.lock",
        "dawn-p0/worker.lock",
    ):
        with cycle.exclusive(tmp_path / name):
            assert cycle.run(tmp_path, case["team"], execute=True)["state"] == "locked"
        assert snapshot(case) == before
    assert case["control"].claim("other-task", before["control"]["revision"])
    active = snapshot(case)
    assert cycle.run(tmp_path, case["team"], execute=True)["state"] == "busy"
    assert snapshot(case) == active


def test_conflicting_draft_is_not_adopted_even_with_same_title(tmp_path, monkeypatch):
    case = fixture(tmp_path, monkeypatch, ticket="stale")
    case["ledger"].create_round(
        team_id="dawn",
        project_id=case["project"],
        actor=cycle.OWNER,
        idempotency_key="another-parent",
        title=case["proposal"]["title"],
        objective="承接 " + case["handoff"]["knowledgeId"] + "。另一个研究任务",
    )
    before = snapshot(case)
    for execute in (False, True):
        assert (
            cycle.run(tmp_path, case["team"], execute=execute)["state"]
            == "conflicting_draft"
        )
        assert snapshot(case) == before


def test_evidence_change_after_creation_blocks_pointer_until_reverified(
    tmp_path, monkeypatch
):
    case = fixture(tmp_path, monkeypatch, ticket="stale")
    original = cycle.ResearchLedgerService.create_round
    before = case["path"].read_bytes()

    def create_and_invalidate(*args, **kwargs):
        saved = original(*args, **kwargs)
        patch.setattr(returned, "recorded_proposal", lambda *_: None)
        return saved

    with monkeypatch.context() as patch:
        patch.setattr(
            cycle.ResearchLedgerService, "create_round", create_and_invalidate
        )
        with pytest.raises(ValueError, match="superseded"):
            cycle.run(tmp_path, case["team"], execute=True)
    assert case["path"].read_bytes() == before
    assert cycle.run(tmp_path, case["team"], execute=True)["state"] == "drafted"
    assert len(snapshot(case)["rounds"]) == 2


@pytest.mark.parametrize(
    "change",
    ["none", "ambiguous", "active", "different", "unsigned", "knowledge", "unbound"],
)
def test_existing_draft_after_rejected_attempt_is_read_only(
    tmp_path, monkeypatch, change
):
    case = fixture(tmp_path, monkeypatch, ticket="stale")
    team, ledger = case["team"], case["ledger"]
    child = cycle.run(tmp_path, team, execute=True)["child"]
    parent = case["handoff"]["roundId"]
    put(tmp_path / "dawn-p0/package-locations" / (parent + ".json"))
    batch = tmp_path / "r9999-20261227"
    pins = {"result.json": "1" * 64, "release.json": "2" * 64}
    audit = put(
        batch / "acceptance.json",
        round=parent,
        result=pins["result.json"],
        release=pins["release.json"],
        promote=False,
    )
    proof = {
        "round": parent,
        "promote": False,
        "pins": {**pins, "acceptance.json": audit},
    }
    signoff = put(
        batch / "signoff.json",
        **proof,
        experiment="accepted-id",
        modelsUpdated=False,
        baseUpdated=False,
    )
    put(batch / "evidence_receipt.json", **proof, signoff=signoff)
    put(
        batch / "kb-receipt.json",
        round=parent,
        audit=audit,
        item="wrong" if change == "knowledge" else case["handoff"]["knowledgeId"],
    )
    accepted = {
        "experimentId": "accepted-id",
        "teamId": "dawn",
        "roundId": parent,
        "status": "accepted",
        "decision": "accepted",
        "reviewVerdict": "passed",
        "reviewSummary": audit,
        "reviewedBy": "peer",
        "decidedBy": "lead",
        "executedBy": "worker",
        "reviewedRole": "independent_reviewer",
        "decidedRole": "research_lead",
        "executedRole": "executor",
        "spec": {
            "operation": "frozen",
            "parent": "prior",
            "training": False,
            "rental": False,
            "promote": False,
        },
    }
    accepted["specDigest"] = cycle.digest(
        returned._dump_canonical(accepted["spec"]).encode()
    )
    status = {"ambiguous": "accepted", "active": "running"}.get(change, "rejected")
    earlier = dict(accepted, experimentId="previous-id", status=status, decision=status)
    if change == "different":
        earlier["spec"] = {**accepted["spec"], "parent": "unrelated"}
        earlier["specDigest"] = cycle.digest(
            returned._dump_canonical(earlier["spec"]).encode()
        )
    if change == "unsigned":
        accepted["reviewSummary"] = "other"
    if change == "unbound":
        put(case["path"], **{**read(case["path"]), "nextRoundId": "rnd_" + "9" * 32})
    monkeypatch.setattr(returned, "_ledger", lambda _: ledger)
    monkeypatch.setattr(
        ledger,
        "list_experiments",
        lambda *, team_id, round_id: [earlier, accepted] if round_id == parent else [],
    )
    monkeypatch.setattr(returned, "recorded_proposal", lambda *_: None)
    monkeypatch.setattr(returned, "_delivery", lambda *a, **kw: (batch, pins, {}, {}))
    before = snapshot(case)
    result = cycle.run(tmp_path, team, execute=True)
    assert snapshot(case) == before
    if change == "none":
        assert result["state"] == "waiting_review" and result["child"] == child
        assert result["nextAction"] == "review_plan" and result["execution"] is False
    else:
        assert result["state"] in {"waiting_return_ticket", "review_conflict"}
        assert not result.get("execution")
