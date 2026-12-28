"""I2 through the native team, Journal and experiment ledger with controlled model/CPU."""

import json
import sys
from types import SimpleNamespace

import pytest

from core.web.services import session_service
from core.web.services.team_workflow.kaggle import (
    autonomy,
    campaigns,
    control,
    layouts,
    native_run,
)
from tests.test_kaggle_native_run import native_env, units  # noqa: F401


def _reply(state, answer):
    task = state["nativeDecision"]
    for event, payload in [
        (session_service.EVENT_ASSISTANT_MESSAGE, {"content": json.dumps(answer)}),
        (
            session_service.EVENT_TURN_COMPLETED,
            {
                "llmUsage": {
                    "source": "provider_usage",
                    "model": "dialogue-base",
                    "llmModelId": task["modelId"],
                    "inputTokens": 21,
                    "outputTokens": 7,
                }
            },
        ),
    ]:
        session_service._append_session_conversation_event(
            task["sessionId"],
            task["turnId"],
            event,
            status="completed",
            payload=payload,
            source="test_native_transport",
        )


def _answer(role, evidence):
    routes = list(evidence["allowed"])
    return {
        "method": {
            "route": routes[0],
            "hypothesis": "角部可缩短边长",
            "falsifier": "角部边长未变",
        },
        "engineer": {
            "route": routes[-1],
            "hypothesis": "合并改变布局",
            "falsifier": "总分保持不变",
        },
        "critic": {
            "counterexample": "当角部饱和时难以压缩",
            "challenge": "B",
            "test": "比较同预算结果",
        },
        "reviewer": {
            "verdict": "A",
            "reason": "角部方案可测量",
            "test": "全题复核合法性",
        },
        "lead": {
            "choice": "A",
            "reason": "优先验证局部改善",
            "nextIfWin": "增加验证范围",
            "nextIfLoss": "探索斜带构造",
        },
    }[role]


def test_team_paired_trials_and_restart(request, monkeypatch):
    queue, _lead, scheduled, _ = request.getfixturevalue("native_env")
    request.getfixturevalue("units")

    def verify(q, s, job):
        return "proof-" + job["jobId"]

    monkeypatch.setitem(
        sys.modules,
        autonomy.__package__ + ".verification_workflow",
        SimpleNamespace(ensure_verified=verify),
    )
    run = autonomy.Research(queue)
    sid = queue._view().snapshotId
    run.start(sid, "team", team_mode=True)
    with pytest.raises(campaigns.CampaignConflict):
        run.start(sid, "team")
    for number in range(1, 4):
        for role in native_run.ROLES:
            active = run.step()
            task = active["nativeDecision"]
            assert task and task["role"] == role and task["turnId"], active["reason"]
            ev = active["reservation"]
            assert len(ev["history"]) == number - 1
            if role in {"method", "engineer"}:
                assert not ev["answers"]
            if role in {"critic", "reviewer"}:
                assert set(ev["answers"]) == {"method", "engineer"}
            answer = _answer(role, ev)
            if role == "lead" and number == 1:
                _reply(active, {**answer, "choice": "B"})
                retried = run.step()
                assert (
                    retried["pending"] is None
                    and retried["nativeAttempts"][-1]["failure"]
                    == "native_invalid_decision"
                )
                active = run.step()
                assert active["nativeDecision"]["role"] == "lead"
            _reply(active, answer)
            finished = autonomy.Research(queue).step()
            assert finished["status"] == "running", finished["reason"]
        assert finished["pending"]["arm"] == "adaptive"
        trial = run.step()["pending"]
        paired = run.step()
        assert paired["pending"]["arm"] == "fixed"
        assert paired["pending"]["input"] == trial["input"]
        assert paired["best"]["csvSha256"] == trial["input"]
        paused = run.command("pause", paired["revision"], "pause" + str(number))
        assert not run.step()["pending"]["jobId"]
        run.command("resume", paused["revision"], "resume" + str(number))
        fixed = run.step()
        assert fixed["pending"]["jobId"] != trial["jobId"]
        assert (
            native_run.find_dispatched_job(queue, fixed)["jobId"]
            == fixed["pending"]["jobId"]
        )
        settled = run.step()
        assert len(settled["history"]) == number
    end = run.step()
    assert end["status"] == "completed"
    assert len({r["sessionId"] for r in end["nativeAttempts"]}) == len(scheduled) == 16
    assert end["budget"]["outputTokens"] == 16 * 7
    assert end["budget"]["submissionLimit"] == 0
    assert end["budget"]["spentSeconds"] == end["budget"]["maxSolverSeconds"] == 180
    view = control.get(queue.team, queue.project, queue.campaign)
    assert not view["submissionEligible"] and "roleBindings" not in view
    assert view["council"]["phase"] == "done"
    for metric in view["council"]["metrics"].values():
        assert metric["trials"] == metric["verified"] == 3
    assert len(queue.batch.list_jobs(team_id=queue.team)) == 6
    args = (queue.team, queue.project, queue.campaign, end["runId"], sid)
    pair = layouts.pair(*args, 1, 0)
    assert 1 <= pair["puzzle"] <= 1000
    for arm in ("adaptive", "fixed"):
        assert len(pair[arm]["poses"]) == (pair["puzzle"] if pair[arm]["side"] else 0)
    assert layouts.pair(*args, 1, 1)["puzzle"] == 1
    with pytest.raises(ValueError):
        layouts.pair(*args, 1, 1001)
    with pytest.raises(campaigns.CampaignConflict):
        layouts.pair(*args, 4, 0)
    with pytest.raises(PermissionError):
        layouts.pair("other", *args[1:], 1, 0)
    follow = run.start(sid, "next", team_mode=True)
    with pytest.raises(campaigns.CampaignConflict):
        layouts.pair(*args, 1, 0)
    assert len(follow["memory"]) == 3
    assert len(run.step()["reservation"]["history"]) == 3


def test_duplicate_repair_and_stop(request):
    queue, *_ = request.getfixturevalue("native_env")
    run = autonomy.Research(queue)
    run.start(queue._view().snapshotId, "duplicate", team_mode=True)
    first = run.step()
    proposal = _answer("method", first["reservation"])
    _reply(first, proposal)
    run.step()
    other = run.step()
    _reply(other, proposal)
    run.step()
    retry = run.step()
    assert retry["reservation"]["role"] == "engineer"
    assert not retry["reservation"]["answers"]
    assert proposal["route"] not in retry["reservation"]["allowed"]
    run.command("stop", retry["revision"], "stop")
    _reply(retry, _answer("engineer", retry["reservation"]))
    end = run.step()
    assert end["status"] == "stopped" and not end["pending"]
    assert end["nativeAttempts"][-1]["status"] == "discarded"
