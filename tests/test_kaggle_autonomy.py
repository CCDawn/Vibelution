"""Autonomy policy and interruption checks. No live model in this suite."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from core.research.autonomy.decisions import Decision, compare
from core.web.services.team_workflow.kaggle import autonomy, campaigns, control
from tests.test_kaggle_campaigns import PATH, URL, api  # noqa: F401
from tests.test_kaggle_jobs import isolated_queue, server_operator_scope, units  # noqa: F401


def idea(evidence, i):
    return Decision(
        evidence=evidence["id"],
        question="哪个单元限制了外框？",
        observation="参考本轮独立评测",
        alternatives=["移动中心", "旋转外缘"],
        mechanism=f"旋转外缘 {i}",
        change="比较固定角度与旋转",
        prediction="缩短边长",
        falsifier="不降则拒绝",
        nextIfWin="扩大规模",
        nextIfLoss="更换构型",
        purpose="explore",
        reason="验证边界效应",
        targets=[1],
        validation="full",
        solver=f"def solve(layout, seed):\n    return {{1: [({i}.5, .5, 0)]}}\n",
    )


def test_direction_and_version_guard():
    assert compare(1.0, 2.0, "minimize", "a", "a") == "loss"
    assert compare(1.0, 2.0, "maximize", "a", "a") == "gain"
    assert compare(1.0, 1.0, "minimize", "a", "a") == "flat"
    assert compare(1.0, 0.1, "minimize", "a", "b") == "incomparable"
    with pytest.raises(ValueError):
        compare(1.0, float("nan"), "minimize", "a", "a")


def test_autonomous_run_reconnect_and_plateau(queue, request):
    active = request.getfixturevalue("units")
    calls = []

    def model(evidence):
        calls.append(evidence)
        return idea(evidence, len(calls)), {"input_tokens": 20, "output_tokens": 30}

    q = queue
    run = autonomy.Research(q, model)
    started = run.start(q._view().snapshotId, "run-key", rounds=3)
    run.step()
    run.step()
    assert len(active) == 1
    run = autonomy.Research(q, model)
    run.drive()
    final = run.status()
    assert final["status"] == "completed" and len(final["history"]) == 3
    assert len(calls) == 3 and calls[1]["last"]["outcome"] == "flat"
    assert calls[1]["last"]["jobId"] == final["history"][0]["jobId"]
    assert final["budget"]["calls"] == 3 and final["budget"]["outputTokens"] == 90
    assert final["best"]["jobId"] is None
    assert (
        run.start(q._view().snapshotId, "run-key", rounds=3)["runId"]
        == started["runId"]
    )
    run.drive()
    assert len(calls) == 3 and not active


def test_repeated_proposal_does_not_dispatch_again(queue, request):
    request.getfixturevalue("units")
    run = autonomy.Research(
        queue, lambda e: (idea(e, 1), {"input_tokens": 10, "output_tokens": 5})
    )
    run.start(queue._view().snapshotId, "duplicate", rounds=2)
    run.drive()
    s = run.status()
    assert s["reason"] == "budget_exhausted" and len(s["declined"]) == 2
    assert s["budget"]["calls"] == 3
    assert len(s["history"]) == len(queue.batch.list_jobs(team_id=queue.team)) == 1


def test_pause_during_inference_and_race_for_last_reservation(queue, request):
    active = request.getfixturevalue("units")
    started = threading.Event()
    resume = threading.Event()
    calls = []

    def wait(e):
        calls.append(e)
        started.set()
        assert resume.wait(10)
        return idea(e, 1), {"input_tokens": 10, "output_tokens": 5}

    run = autonomy.Research(queue, wait)
    run.start(queue._view().snapshotId, "race", rounds=1)

    def drive():
        with server_operator_scope("local", roles=("operator",)):
            run.drive()

    with ThreadPoolExecutor(2) as pool:
        future = pool.submit(drive)
        assert started.wait(5)
        pool.submit(drive).result(timeout=5)
        rev = run.status()["revision"]
        with pytest.raises(campaigns.CampaignConflict):
            run.command("pause", rev - 1, "stale")
        paused = run.command("pause", rev, "pause")
        assert run.command("pause", rev, "pause") == paused
        resume.set()
        future.result(timeout=10)
    assert not active and run.status()["status"] == "paused" and len(calls) == 1
    run.command("resume", run.status()["revision"], "resume")
    job = run.step()
    assert len(active) == 1
    done = run.command("stop", job["revision"], "stop")
    assert not active and done["status"] == "stopped"
    assert done["budget"]["reservedSeconds"] == 0
    assert queue.batch.list_jobs(team_id=queue.team)[0]["status"] == "cancelled"


def test_switch_validation_requires_comparable_baseline(queue, request):
    request.getfixturevalue("units")

    def model(e):
        choice = idea(e, e["round"])
        if e["round"] == 1:
            choice = choice.model_copy(update={"validation": "paired"})
        else:
            assert e["validation"] == "paired" and e["last"]["targetDelta"] == 0
        return choice, {"input_tokens": 10, "output_tokens": 5}

    run = autonomy.Research(queue, model)
    run.start(queue._view().snapshotId, "validation", rounds=2)
    run.drive()
    a, b = run.status()["history"]
    assert a["validationChange"] == {
        "from": "full",
        "to": "paired",
        "baseline": a["input"],
    }
    assert (
        b["validationChange"]["from"] == "paired"
        and b["validationChange"]["to"] == "full"
    )
    assert a["pairedBefore"] == a["pairedAfter"] and b["outcome"] == "flat"


def test_no_fabricated_result_after_interruption(queue):
    def interrupted(_):
        raise InterruptedError

    run = autonomy.Research(queue, interrupted)
    run.start(queue._view().snapshotId, "interrupt")
    with pytest.raises(InterruptedError):
        run.step()
    state = run.step()
    assert state["status"] == "blocked" and state["reason"] == "unknown_model_result"
    assert state["budget"]["calls"] == 1 and not state["history"]


def test_expired_budget_and_wrong_evidence_never_reach_worker(queue, monkeypatch):
    def bad(e):
        return idea(e, 1).model_copy(update={"evidence": "stale"}), {
            "input_tokens": 1,
            "output_tokens": 1,
        }

    run = autonomy.Research(queue, bad)
    run.start(queue._view().snapshotId, "wrong")
    assert run.step()["reason"] == "unbound_decision"
    run.command("stop", run.status()["revision"], "stop")
    s = run.start(queue._view().snapshotId, "expired")
    monkeypatch.setattr(autonomy.time, "time", lambda: s["budget"]["deadline"] + 1)
    assert run.step()["reason"] == "budget_exhausted"
    assert run.status()["budget"]["calls"] == 0
    assert queue.batch.list_jobs(team_id=queue.team) == []


def test_control_commands_bound_to_scope_and_revision(request, monkeypatch):
    client, scope, _ = request.getfixturevalue("api")
    view = client.post(PATH, json={**scope, "url": URL}).json()
    path = PATH + "/" + view["campaignId"]
    scheduled = []
    monkeypatch.setattr(control, "_schedule", scheduled.append)
    start = {
        **scope,
        "snapshotId": view["snapshotId"],
        "expectedRevision": 0,
        "action": "start",
        "key": "one",
    }

    def command(**kwargs):
        return client.post(path + "/commands", json={**start, **kwargs})

    assert command(code="unsafe", approved=True).status_code == 422
    assert command(snapshotId="b" * 64).status_code == 409
    monkeypatch.setenv("VIBELUTION_RESEARCH_OPERATOR_ROLES", "viewer")
    assert command().status_code == 403
    monkeypatch.setenv("VIBELUTION_RESEARCH_OPERATOR_ROLES", "operator")
    assert not scheduled
    launched = command().json()
    assert launched["status"] == "running" and launched["submissionEligible"] is False
    assert command().json()["runId"] == launched["runId"]
    assert command(key="conflict").status_code == 409
    assert command(action="pause", key="old").status_code == 409
    paused = command(
        action="pause", key="pause", expectedRevision=launched["revision"]
    ).json()
    assert paused["status"] == "paused"
    assert client.get(path + "/research", params=scope).json() == paused
    assert (
        command(action="stop", key="stop", expectedRevision=paused["revision"]).json()[
            "status"
        ]
        == "stopped"
    )
    assert client.get(path, params=scope).json()["latest"]["accepted"] == 1


def test_boot_reattaches_only_owner_and_only_active_run(queue, monkeypatch):
    run = autonomy.Research(queue)
    root = next(p for p in queue.root.parents if p.name == "teams")
    started = run.start(queue._view().snapshotId, "recover")
    scheduled = []
    monkeypatch.setattr(control, "_schedule", scheduled.append)

    def recover():
        return control.recover_active(root, lambda: False)

    monkeypatch.setenv("VIBELUTION_RESEARCH_OPERATOR_ID", "different")
    assert recover() == 0
    monkeypatch.setenv("VIBELUTION_RESEARCH_OPERATOR_ID", "local")
    assert recover() == 1 and scheduled[0].status()["runId"] == started["runId"]
    run.command("pause", started["revision"], "pause")
    assert recover() == 0
