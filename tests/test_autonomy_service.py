"""U1 joins the actual Team store, workflow checkpoints, CPU and R1."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from core.research.autonomy.contracts import ROLES, Mission
from core.web.routes.autonomous_research import register_autonomous_research_routes
from core.web.services.team import team_admission
from core.web.services.team_workflow.autonomous import (
    advice,
    checkpoints,
    ledger,
    service,
)
from core.web.services.team_workflow.generic import native, runtime, store


@pytest.fixture()
def roster(tmp_path, monkeypatch):
    team = {
        "teamId": "lab",
        "members": [{"agentId": "id-" + role, "role": role} for role in ROLES],
    }
    teams = [team, dict(team, teamId="lab2")]
    monkeypatch.setattr(store.team_store, "_teams_root", lambda: tmp_path / "teams")
    monkeypatch.setattr(store.team_store, "_load_index", lambda: {"teams": teams})
    monkeypatch.setattr(native, "validate_owner", lambda *args: None)
    monkeypatch.setattr(runtime, "_ADMITTING", True)
    monkeypatch.setattr(runtime, "_STOP", threading.Event())
    monkeypatch.setattr(runtime, "wake", lambda: None)
    return team


def start(mode="local", key="test", domain="retrieval"):
    mission = Mission(domain=domain, goal="检验算法", mode=mode)
    plan = service.preview("lab", mission)
    return service.start("lab", mission, plan.planHash, key)


def drive(steps=24):
    for _ in range(steps):
        runtime.reconcile_all()
        current = checkpoints.recent("lab")[0]
        if current.status != "running":
            break
    return current


@pytest.mark.parametrize("domain", ["retrieval", "compression"])
def test_cpu_cycle_reopens_ledgers_without_poll_side_effects(roster, domain):
    assert not checkpoints.recent("lab")
    assert not checkpoints.database("lab").parent.exists()
    with ThreadPoolExecutor(3) as pool:
        runs = list(pool.map(lambda _: start(domain=domain), range(3)))
    assert len({r.runId for r in runs}) == 1
    assert checkpoints.recent("lab") == runs[:1]
    with pytest.raises(store.Conflict):
        start(key="other")
    with pytest.raises(store.NotFound):
        checkpoints.read("lab2", runs[0].runId)
    done = drive()
    assert done.status == "completed" and done.decision == "promote"
    assert len(done.trials) == 3 and done.revision == 9
    assert start(domain=domain) == done
    db = ledger.ResearchLedgerService(
        checkpoints.database("lab").with_name("science.sqlite3")
    )
    assert db.get_round(team_id="lab", round_id=done.roundId)["status"] == "completed"
    assert (
        db.get_experiment(team_id="lab", experiment_id=done.experimentId)["status"]
        == "accepted"
    )
    assert drive() == done


def test_membership_drift_blocks_resume_until_corrected(roster):
    run = start()
    reviewer = roster["members"].pop()
    blocked = drive()
    assert blocked.status == "blocked" and blocked.revision == 2
    with pytest.raises(store.WorkflowError):
        service.command("lab", run.runId, blocked.revision, stop=False)
    roster["members"].append(reviewer)
    with pytest.raises(store.Conflict):
        start(key="another")
    with pytest.raises(store.Conflict):
        service.command("lab", run.runId, 1, stop=False)
    service.command("lab", run.runId, 2, stop=False)
    assert drive().status == "completed"


def test_stop_after_execution_closes_round_and_fences_archive(
    roster, monkeypatch, tmp_path
):
    start()
    run = drive(4)
    from core.web.services import team_service

    monkeypatch.setattr(team_service, "_teams_root", lambda: tmp_path / "teams")
    with pytest.raises(team_service.TeamLockedError):
        team_admission._require_settled_workflows(team_service, "lab")
    stopped = service.command("lab", run.runId, run.revision, stop=True)
    assert stopped.status == "stopped" and len(stopped.trials) == 1
    assert drive() == stopped
    db = ledger.ResearchLedgerService(
        checkpoints.database("lab").with_name("science.sqlite3")
    )
    assert db.get_round(team_id="lab", round_id=run.roundId)["status"] == "closed"
    team_admission._require_settled_workflows(team_service, "lab")
    with pytest.raises(store.Conflict):
        service.command("lab", run.runId, stopped.revision, stop=False)


@pytest.fixture()
def journal(roster, monkeypatch):
    prompts = {}
    monkeypatch.setattr(
        advice, "pins", lambda p: {m.role: m.agentId for m in p.members}
    )
    monkeypatch.setattr(native, "create", lambda a, *_: a["agentId"])

    def submit(attempt, prompt, pin):
        assert pin == attempt["agentId"]
        prompts.setdefault(attempt["key"], (pin, prompt))
        assert prompts[attempt["key"]] == (pin, prompt)
        return pin

    def snapshot(a):
        reply = {
            "id-proposer": {"options": ["bm25"], "reason": "blind-sentinel"},
            "id-reviewer": {"vote": "reject", "reason": "复测样本不足"},
            "id-lead": {"vote": "promote", "reason": "扩大样本"},
        }
        t = a["turnId"]
        return {
            "terminal": True,
            "terminalStatus": "ready",
            "completionSource": "turn_journal",
            "turnId": t,
            "assistantTurnId": t,
            "assistantText": json.dumps(reply[t]),
        }

    monkeypatch.setattr(native, "submit_pinned", submit)
    monkeypatch.setattr(native, "snapshot", snapshot)
    return prompts


def test_native_replay_uses_stable_key_and_independent_veto(journal, monkeypatch):
    start("native")
    drive(2)
    original = checkpoints.append
    with monkeypatch.context() as m:
        m.setattr(
            checkpoints,
            "append",
            lambda *args: (_ for _ in ()).throw(OSError("lost ack")),
        )
        with pytest.raises(OSError):
            service.reconcile("lab")
    assert checkpoints.append == original
    done = drive()
    assert done.status == "completed" and done.decision == "reject"
    assert len(journal) == 3
    assert "blind-sentinel" not in dict(journal.values())["id-reviewer"]
    assert "blind-sentinel" in dict(journal.values())["id-lead"]


def test_stop_pending_cannot_resume_or_create_another_task(journal, monkeypatch):
    start("native")
    run = drive(3)
    stops = []
    monkeypatch.setattr(native, "snapshot", lambda a: {"terminal": False})
    monkeypatch.setattr(native, "stop", lambda a: stops.append(a["turnId"]))
    blocked = service.command("lab", run.runId, run.revision, stop=True)
    assert blocked.status == "blocked" and stops == ["id-proposer"]
    with pytest.raises(store.Conflict):
        service.command("lab", run.runId, blocked.revision, stop=False)
    monkeypatch.setattr(native, "snapshot", lambda a: {"terminal": True})
    assert (
        service.command("lab", run.runId, blocked.revision, stop=True).status
        == "stopped"
    )


def test_http_does_not_trust_unprivileged_command(roster, monkeypatch):
    app = FastAPI()
    router = APIRouter()
    register_autonomous_research_routes(router)
    app.include_router(router)
    monkeypatch.setattr("core.web.control.validate_control_request", lambda r: "denied")
    with TestClient(app) as client:
        base = "/teams/lab/autonomous-research"
        mission = {"goal": "检查权限", "domain": "retrieval"}
        assert client.get(base + "/runs").json() == {"runs": []}
        response = client.post(base + "/preview", json=mission)
        assert response.status_code == 200
        payload = {
            "mission": mission,
            "planHash": response.json()["planHash"],
            "requestId": "r",
        }
        assert client.post(base + "/runs", json=payload).status_code == 403
    assert not checkpoints.database("lab").exists()


def test_invalid_model_choice_never_reaches_cpu(journal, monkeypatch):
    start("native")

    def invalid(a):
        t = a["turnId"]
        return {
            "terminal": True,
            "terminalStatus": "ready",
            "completionSource": "turn_journal",
            "turnId": t,
            "assistantTurnId": t,
            "assistantText": '{"options":["unknown"],"reason":"bad"}',
        }

    monkeypatch.setattr(native, "snapshot", invalid)
    run = drive()
    assert run.status == "blocked" and run.stage == "propose"
    assert not run.experimentId and not run.trials
    assert not checkpoints.database("lab").with_name("science.sqlite3").exists()


def test_no_dispatch_with_stale_protocol_or_after_shutdown(roster, monkeypatch):
    first = start()
    monkeypatch.setattr(service.benchmarks, "protocol_digest", lambda domain: "bad")
    runtime._STOP.set()
    assert drive(1) == first
    runtime._STOP.clear()
    run = drive()
    assert run.status == "blocked" and run.stage == "plan"
    assert not run.experimentId


def test_read_old_checkpoint_preserves_pending_cancellation(roster):
    run = start()
    data = checkpoints.read("lab", run.runId).model_dump()
    data["cancelling"] = True
    data["view"].pop("stopping")
    data["view"]["status"] = "blocked"
    upgraded = checkpoints.Checkpoint.model_validate(data)
    assert upgraded.view.stopping
    assert "cancelling" not in upgraded.model_dump()
