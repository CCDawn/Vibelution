"""Exercise native sessions, durable CPU dispatch, independent scoring and recovery."""

import sys
from types import SimpleNamespace

import pytest

from core.web.services.team_workflow.kaggle import (
    autonomy,
    campaigns,
    control,
    native_run,
)
from tests.test_kaggle_algorithm_run import _program
from tests.test_kaggle_council_run import _answer, _reply
from tests.test_kaggle_native_run import native_env, units  # noqa: F401


@pytest.fixture
def experiment(monkeypatch, request):
    q, _, _, _ = request.getfixturevalue("native_env")
    active = request.getfixturevalue("units")
    monkeypatch.setattr(control, "_schedule", lambda run: None)
    monkeypatch.setitem(
        sys.modules,
        autonomy.__package__ + ".verification_workflow",
        SimpleNamespace(ensure_verified=lambda q, s, j: "wf-" + j["jobId"]),
    )
    view = control.command(
        q.team, q.project, q.campaign, "start_evolution", 0, "i4", q._view().snapshotId
    )
    assert view["council"]["evolution"] and view["council"]["library"] == []
    run = autonomy.Research(q)
    with pytest.raises(campaigns.CampaignConflict):
        run.start(q._view().snapshotId, "i4", team_mode=True, code_mode=True)
    return run, active


def _plan(run, n=1, verdict="both"):
    for role in native_run.ROLES:
        step = run.step()
        assert step["reservation"]["role"] == role
        if role in ("method", "engineer"):
            assert not step["reservation"]["answers"]
            answer = _program(n if role == "method" else n + 3)
        else:
            answer = _answer(role, {"allowed": ["a", "b"]})
            if role == "reviewer":
                answer["verdict"] = verdict
        _reply(step, answer)
        state = run.step()
        assert state["status"] == "running", state["reason"]
    assert state["pending"]["choice"] == "A"
    return state


def _unchanged(paths):
    for folder in paths.values():
        (folder / "submission.csv").write_bytes((folder / "layout.csv").read_bytes())


def test_evolve_both_choose_measured_not_preference_and_recall(experiment):
    run, active = experiment
    for n in (1, 2, 3):
        state = _plan(run, n)
        assert state["budget"]["reservedSeconds"] == 90
        launched = run.step()
        assert len(active) == 2
        a, b = launched["pending"], launched["peer"]
        assert a["jobId"] != b["jobId"]
        assert a["seed"] == b["seed"] and a["input"] == b["input"]
        assert all(
            c["status"] == "running"
            for c in launched["council"]["rounds"][-1]["candidates"].values()
        )
        _unchanged(active)
        first, second = active.values()
        if n == 1:
            poses = [
                (0.5, 0.5, 0),
                (0.5, 2.3, 0),
                (2.3, 0.5, 0),
                (2.3, 2.3, 0),
                (1.4, 1.4, 0.7853981634),
            ]
            (second / "submission.csv").write_bytes(
                (second / "layout.csv").read_bytes()
                + "".join(
                    f"{i + 1},5,{i},{x},{y},{angle}\n"
                    for i, (x, y, angle) in enumerate(poses)
                ).encode()
            )
        elif n == 2:
            (first / "submission.csv").write_bytes(b"KG_DEBUG ZeroDivisionError 2")
        run = autonomy.Research(run.q)
        one = run.step()
        assert len(active) == 1 and one["pending"]["choice"] == "B"
        assert one["best"] == launched["best"]
        two = run.step()
        assert not active and two["pending"]["arm"] == "fixed"
        assert two["best"] == launched["best"]
        assert (
            two["pending"]["input"] == a["input"]
            and two["pending"]["seed"] == a["seed"]
        )
        run.step()
        _unchanged(active)
        end = run.step()
        row = end["council"]["rounds"][-1]
        assert row["winner"] == ("A" if n == 3 else "B")
        assert end["best"]["jobId"] == end["history"][0]["jobId"]
        assert row["adaptive"]["jobId"] == end["history"][-1]["jobId"]
        assert end["budget"]["reservedSeconds"] == 0
        if n == 2:
            assert "ZeroDivisionError" in row["candidates"]["A"]["diagnostic"]
    final = run.step()
    metrics = control._project(final)["council"]["metrics"]["adaptive"]
    assert metrics["trials"] == 6 and metrics["verified"] == 5
    assert metrics["gain"] == final["baseline"]["score"] - final["best"]["score"]
    assert final["status"] == "completed" and final["budget"]["calls"] == 15
    assert (
        final["budget"]["spentSeconds"] == 270
        and final["budget"]["submissionLimit"] == 0
    )
    next_batch = run.start(
        final["snapshotId"],
        "again",
        team_mode=True,
        code_mode=True,
        evolution_mode=True,
    )
    library = next_batch["council"]["library"]
    assert len(library) == 6 and all(x["runId"] == final["runId"] for x in library)
    assert any(x["outcome"] == "failed" for x in library)
    assert next_batch["best"] == final["best"]


def test_veto_and_pause(experiment):
    run, active = experiment
    state = _plan(run, verdict="A")
    assert state["council"]["rounds"][0]["candidates"]["B"]["status"] == "rejected"
    paused = run.command("pause", state["revision"], "p")
    assert run.step()["status"] == "paused" and not active
    run.command("resume", paused["revision"], "r")
    run.step()
    assert len(active) == 1
    assert run.step()["pending"]["arm"] == "fixed"
    run.step()
    end = run.step()
    assert end["budget"]["spentSeconds"] == 60
    assert not end["alternatives"]


def test_lost_pair_ack_reattach_and_stop(experiment, monkeypatch):
    run, active = experiment
    _plan(run)
    dispatch = run.q.dispatch_group

    def lose_ack(plans):
        dispatch(plans)
        raise OSError("lost ack")

    monkeypatch.setattr(run.q, "dispatch_group", lose_ack)
    with pytest.raises(OSError):
        run.step()
    assert len(active) == 2
    alive = set(active)
    monkeypatch.setattr(run.q, "dispatch_group", dispatch)
    run = autonomy.Research(run.q)
    after = run.step()
    assert after["pending"]["jobId"] and after["peer"]["jobId"]
    assert alive == set(active)
    stop = run.command("stop", after["revision"], "s")
    assert stop["status"] == "stopped" and not active
    assert (
        stop["budget"]["spentSeconds"] == 60 and not stop["budget"]["reservedSeconds"]
    )
    assert not stop["history"] and not stop.get("peer")
