"""Exercise multi-round decisions against real workflow, CPU and science stores."""

import json
from types import SimpleNamespace

import pytest

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy.contracts import Mission, RunView
from core.web.services.team_workflow.autonomous import (
    advice,
    checkpoints,
    ledger,
    service,
)
from core.web.services.team_workflow.generic import native, store
from tests.test_autonomy_service import drive, roster  # noqa: F401


@pytest.fixture
def lab(roster, monkeypatch):  # noqa: F811
    roster["members"].extend(
        {"agentId": k, "role": role}
        for k, role in (
            ("p1", "proposer"),
            ("p2", "proposer"),
            ("c1", "critic"),
            ("c2", "critic"),
        )
    )
    calls = {}
    controls = SimpleNamespace(
        calls=calls, malformed=False, over=False, stop=False, veto=False, team=roster
    )
    monkeypatch.setattr(
        advice,
        "pins",
        lambda plan: {m.agentId: m.agentId for m in plan.members + plan.pool},
    )
    monkeypatch.setattr(native, "create", lambda attempt, *_: attempt["key"])

    def submit(a, prompt, pin):
        assert a["agentId"] == pin
        head, body = prompt.split("\n", 1)
        facts = json.loads(body)
        row = pin, head, facts
        assert calls.setdefault(a["key"], row) == row
        return a["key"]

    def snapshot(a):
        key = a["turnId"]
        pin, _, data = calls[key]
        if "focus" in data:
            assert "proposals" not in data
            i = int("反例" in data["focus"])
            option = data["available"][i % len(data["available"])]
            reply = {
                "candidate": "invented" if controls.malformed and i == 0 else option,
                "reason": "blind-sentinel",
            }
        elif pin.startswith("c"):
            assert data["proposals"][0]["reason"] == "blind-sentinel"
            reply = {"reason": "challenge-sentinel"}
        elif "slots" in data:
            assert data["challenge"] == "challenge-sentinel"
            options = [p["candidate"] for p in data["proposals"]]
            reply = {
                "options": options if controls.over else options[: data["slots"]],
                "reason": "admission",
            }
        elif pin == "id-reviewer":
            assert set(data) - {"facts"} == {
                "mission",
                "round",
                "observations",
                "protocol",
                "sampleResults",
            }
            assert data["protocol"]["baseline"] in data["sampleResults"]
            assert all(
                len(series) == data["protocol"]["samples"]
                for series in data["sampleResults"].values()
            )
            assert "sentinel" not in str(data)
            reply = {
                "vote": "reject" if controls.veto else "pass",
                "reason": "reviewed",
                "evidence": data.get("facts"),
                "falsifier": "逐样本复测不一致",
            }
        else:
            reply = {
                "vote": "promote",
                "continue": not controls.stop,
                "reason": "inspect next direction",
                "evidence": data.get("facts"),
                "falsifier": "独立样本排序退化",
            }
        return {
            "terminal": True,
            "terminalStatus": "completed",
            "completionSource": "turn_journal",
            "turnId": key,
            "assistantTurnId": key,
            "assistantText": json.dumps(reply),
        }

    monkeypatch.setattr(native, "submit_pinned", submit)
    monkeypatch.setattr(native, "snapshot", snapshot)
    return controls


def launch(rounds=2, budget=3):
    mission = Mission(
        goal="验证检索",
        mode="native",
        domain="retrieval",
        maxRounds=rounds,
        maxTrials=budget,
    )
    # Seed an already-admitted U2 stream. New admissions now use the formal graph.
    plan, pins = service._plan("lab", mission)
    if not checkpoints.recent("lab"):
        view = RunView(
            runId="ar-" + sha256_hex(["lab", "run"])[:40],
            plan=plan,
            status="running",
            stage="plan",
            modelLimit=rounds * 6,
            revision=1,
            createdAt="2026-12-28T00:00:00Z",
        )
        checkpoints.append(checkpoints.Checkpoint(view=view, pins=pins), new=True)
    return service.start("lab", mission, plan.planHash, "run")


def test_parallel_ideas_through_final_decision(lab, monkeypatch):
    launch()
    running = drive(3)
    assert running.modelCalls == len(lab.calls) == 2
    assert len({x[0] for x in lab.calls.values()}) == 2
    assert checkpoints.recent("lab") == [running]
    with monkeypatch.context() as m:
        snapshot = native.snapshot
        m.setattr(
            native,
            "snapshot",
            lambda a: {"terminal": False} if a["agentId"] == "p1" else snapshot(a),
        )
        partial = drive(2)
        assert (
            partial.stage == "propose"
            and sum(bool(p.candidate) for p in partial.rounds[0].proposals) == 1
        )
    done = drive(60)
    assert (
        done.status == "completed"
        and len(done.trials) == 3
        and done.decision == "promote"
    )
    assert done.modelCalls == done.modelLimit == len(lab.calls) == 12
    first, second = done.rounds
    assert first.critic != second.critic
    assert first.proposals[1].agentId != second.proposals[1].agentId
    assert [len(r.trials) for r in done.rounds] == [2, 1]
    assert len({t.candidate for t in done.trials}) == 3
    assert (
        len(
            [
                d
                for _, _, d in lab.calls.values()
                if "focus" in d and len(d["observations"]) == 2
            ]
        )
        == 2
    )
    assert launch() == done and drive() == done
    science = ledger.ResearchLedgerService(
        checkpoints.database("lab").with_name("science.sqlite3")
    )
    assert len(science.list_rounds(team_id="lab", project_id=done.projectId)) == 2


def test_dynamic_reserve_and_review_veto(lab):
    lab.veto = True
    launch(3, 3)
    done = drive(90)
    assert done.status == "completed" and done.modelCalls == 18
    assert [r.decision for r in done.rounds] == ["reject"] * 3
    assert done.decision == "reject"
    assert all(len(r.trials) == 1 for r in done.rounds)


def test_bad_proposal_forfeits_one_slot_and_lead_can_stop(lab):
    lab.malformed = lab.stop = True
    launch()
    done = drive(30)
    assert done.status == "completed" and len(done.trials) == 1
    assert done.rounds[0].proposals[0].error and done.modelCalls == 6
    assert "提前" in done.reason


def test_overallocation_never_runs_and_cannot_duplicate_dispatch(lab):
    lab.over = True
    launch(2, 2)
    run = drive(30)
    assert run.status == "blocked" and run.stage == "allocate" and not run.trials
    service.command("lab", run.runId, run.revision, stop=False)
    assert drive().status == "blocked" and len(lab.calls) == 4
    assert not checkpoints.database("lab").with_name("science.sqlite3").exists()


def test_rotation_pool_drift_and_joint_stop(lab, monkeypatch):
    launch()
    drive(3)
    lab.team["members"].pop()
    run = drive()
    assert run.status == "blocked"
    with pytest.raises(store.Conflict):
        service.command("lab", run.runId, run.revision, stop=False)
    stops = []
    monkeypatch.setattr(native, "snapshot", lambda a: {"terminal": False})
    monkeypatch.setattr(native, "stop", lambda a: stops.append(a["agentId"]))
    stopping = service.command("lab", run.runId, run.revision, stop=True)
    assert stopping.stopping and len(set(stops)) == 2
    monkeypatch.setattr(native, "snapshot", lambda a: {"terminal": True})
    assert (
        service.command("lab", run.runId, stopping.revision, stop=True).status
        == "stopped"
    )


def test_stop_recovers_lost_begin_receipt(lab, monkeypatch):
    launch()
    for _ in range(25):
        run = drive(1)
        if run.stage == "execute":
            break
        assert run.status == "running" and run.revision < 25
    ids = []
    begin = ledger.begin

    def forget(db, view):
        ids.append(begin(db, view))
        raise OSError("lost")

    monkeypatch.setattr(ledger, "begin", forget)
    blocked = drive(1)
    assert not blocked.roundId and blocked.status == "blocked"
    assert (
        service.command("lab", run.runId, blocked.revision, stop=True).status
        == "stopped"
    )
    science = ledger.ResearchLedgerService(
        checkpoints.database("lab").with_name("science.sqlite3")
    )
    assert science.get_round(team_id="lab", round_id=ids[0][1])["status"] == "closed"


def test_quota_stop_only_shows_reason_for_matching_turn(lab, monkeypatch):
    launch()
    drive(3)
    monkeypatch.setattr(
        native,
        "snapshot",
        lambda a: {
            "terminal": True,
            "terminalStatus": "failed_runtime",
            "completionSource": "turn_journal",
            "turnId": a["turnId"],
        },
    )
    monkeypatch.setattr(
        native,
        "_detail",
        lambda a, **kw: {
            "lastTurnError": {
                "turnId": a["turnId"],
                "message": "quota_error private message",
            }
        },
    )
    run = drive(2)
    assert run.status == "blocked" and "模型额度不足" in run.reason
    assert "private" not in run.reason
    monkeypatch.setattr(
        native,
        "_detail",
        lambda a, **kw: {"lastTurnError": {"turnId": "other", "httpStatus": 402}},
    )
    service.command("lab", run.runId, run.revision, stop=False)
    assert "模型额度不足" not in drive(1).reason
    assert len(lab.calls) == 2
