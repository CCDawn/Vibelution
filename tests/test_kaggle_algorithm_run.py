"""I3 state, provenance and repair with isolated native receipts and CPU fixtures."""

import sys
from types import SimpleNamespace

import pytest

from core.research.kaggle import algorithm_driver
from core.web.services.team_workflow.kaggle import (
    autonomy,
    campaigns,
    control,
    native_run,
    results,
)
from tests.test_kaggle_council_run import _answer, _reply
from tests.test_kaggle_native_run import native_env, units  # noqa: F401


def _program(n):
    return {
        "route": f"hybrid{n}",
        "hypothesis": "改变角度并测量边长",
        "falsifier": "总分持平停止",
        "targets": [5],
        "solver": f"def solve(layout, seed):\n    steps = {n}\n    return {{}}",
    }


def test_code_authorization_and_pair_repair(monkeypatch, request):
    q, _, scheduled, _ = request.getfixturevalue("native_env")
    processes = request.getfixturevalue("units")
    monkeypatch.setitem(
        sys.modules,
        autonomy.__package__ + ".verification_workflow",
        SimpleNamespace(ensure_verified=lambda q, s, j: "review-" + j["jobId"]),
    )
    monkeypatch.setattr(control, "_schedule", lambda run: None)
    sid = q._view().snapshotId
    view = control.command(
        q.team, q.project, q.campaign, "start_code", 0, "launch-code", sid
    )
    assert view["council"]["mode"] == "code" and not view["submissionEligible"]
    run = autonomy.Research(q)
    with pytest.raises(campaigns.CampaignConflict):
        run.start(sid, "launch-code", team_mode=True)
    parent = None
    for number in (1, 2, 3):
        for role in native_run.ROLES:
            active = run.step()
            ev = active["reservation"]
            assert ev["mode"] == "code" and ev["role"] == role
            if role in ("method", "engineer"):
                assert not ev["answers"]
                if number == 2:
                    assert "ZeroDivisionError" in ev["history"][0]["diagnostic"]
                    assert ev["history"][0]["sha256"] == parent
                if number == 1:
                    bad = (
                        {**_program(7), "solver": "def solve("}
                        if role == "method"
                        else _program(1)
                    )
                    _reply(active, bad)
                    retry = run.step()
                    assert not retry["pending"] and not processes
                    assert (
                        "draft" not in control._project(retry)["council"]["rounds"][0]
                    )
                    active = autonomy.Research(q).step()
                    assert (
                        active["reservation"]["retry"]
                        and active["reservation"]["draft"]
                    )
                answer = _program(number if role == "method" else number + 5)
            else:
                assert "solver" in ev["answers"]["engineer"]
                if role in ("reviewer", "critic"):
                    assert set(ev["answers"]) == {"method", "engineer"}
                answer = _answer(role, {"allowed": ["a", "b"]})
                if role == "lead" and number == 1:
                    _reply(active, {**answer, "choice": "B"})
                    assert run.step()["pending"] is None
                    active = run.step()
                    assert active["reservation"]["role"] == "lead"
            _reply(active, answer)
            state = run.step()
            assert state["status"] == "running", state["reason"]
        row = state["council"]["rounds"][-1]
        program = row["programs"]["method"]
        assert program.get("parent") == parent
        parent = program["sha256"]
        assert results.digest(program["source"].encode()) == parent
        pending = run.step()["pending"]
        path = next(iter(processes.values()))
        src = (path / "solver.py").read_bytes()
        assert src.startswith(algorithm_driver.prepare(program["source"], [5]).encode())
        assert results.digest(src) == pending["codeSha256"]
        if number == 1:
            (path / "submission.csv").write_bytes(b"KG_DEBUG ZeroDivisionError 2")
        pair = run.step()
        assert pair["pending"]["arm"] == "fixed"
        assert pair["pending"]["input"] == pending["input"]
        run.step()
        end = autonomy.Research(q).step()
        assert len(end["history"]) == number
    final = run.step()
    assert final["status"] == "completed" and final["reason"] == "budget_exhausted"
    assert final["budget"]["calls"] == len(scheduled) == 18
    assert final["budget"]["submissionLimit"] == 0
    assert final["best"] == final["baseline"]
    assert final["history"][0]["outcome"] == "failed"
    assert control._project(final)["council"]["metrics"]["adaptive"]["verified"] == 2


def test_debug_never_returns_freeform_output():
    assert not algorithm_driver.diagnostic(b"KG_DEBUG ValueError 1\nexample")
    assert not algorithm_driver.diagnostic(b"X" * 200)
    assert "第 12 行" in algorithm_driver.diagnostic(b"KG_DEBUG NameError 12")


@pytest.mark.parametrize("drift", ["effort", "permissions", "model"])
def test_code_session_sync_keeps_prior_pin(request, drift):
    from core.web.services import session_service as sessions
    from core.web.services.external_management.native import NativeAgentGateway
    from core.web.services.external_management.store import digest

    q, _, scheduled, _ = request.getfixturevalue("native_env")
    agent = native_run.role_agent(q.team, "method")
    gateway = NativeAgentGateway(sessions.PROJECT_ROOT)
    initial = native_run.bind(q.team, agent, "method")
    old = native_run.create({**initial, "key": "old-kaggle-pin", "round": 1})
    current = gateway.current_compiled(agent)
    assert digest(current) == initial["configHash"]
    directory = gateway._owners()
    directory.update_agent_instance(agent, reasoning_effort_by_slot={"dialogue": "low"})
    updated = native_run.bind(q.team, agent, "method")
    assert initial["configHash"] != updated["configHash"]
    if drift != "effort":
        repo = gateway._control_store().repository
        before = repo.get_current_agent_config(agent)
        alien = {
            **current,
            **({"toolPolicy": {}} if drift == "permissions" else {"llmBindings": {}}),
        }
        repo.compare_and_swap_agent_config(
            agent_id=agent,
            expected_config_revision_id=before["configRevisionId"],
            display_name=current["displayName"],
            kind="assistant",
            status="active",
            config=alien,
            source="test",
        ).result(3)
    run = autonomy.Research(q)
    run.start(
        q._view().snapshotId,
        "sync",
        native_agent_id=native_run.lead_agent(q.team),
        team_mode=True,
        code_mode=True,
    )
    state = run.step()
    if drift != "effort":
        assert state["reason"] == "native_binding_changed" and not scheduled
        assert gateway.current_compiled(agent) == alien
        return
    assert len(scheduled) == 1, state["reason"]
    assert (
        digest(gateway.compiled(agent, scheduled[0]["session_id"]))
        == updated["configHash"]
    )
    repo = gateway._control_store().repository
    old_id = repo.get_session(old, include_archived=True)["agentConfigRevisionId"]
    assert repo.get_agent_config_revision(agent, old_id)["config"] == current
