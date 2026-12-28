"""Isolated Kaggle native admission, replay and experiment projection."""

import sys
from types import SimpleNamespace

import pytest

from core.infrastructure import developer_sandbox
from core.research.kaggle import competition, reader
from core.web.services import session_service
from core.web.services.external_management.native import NativeAgentGateway
from core.web.services.session import directory_runtime
from core.web.services.team.kaggle_research import TEAM_ID, ensure_team
from core.web.services.team_workflow.kaggle import (
    autonomy,
    campaigns,
    control,
    jobs,
    native_run,
    native_team,
)
from core.web.services.team_workflow.research_runtime.operator_authorization import (
    server_operator_scope,
)
from tests._support.team_workflow.helpers import _use_tmp_project_root as workflow_root
from tests.test_agent_llm_runtime import _config_with_agent_models
from tests.test_kaggle_autonomy import idea
from tests.test_kaggle_campaigns import DATA, SLUG, URL, responses
from tests.test_kaggle_jobs import units  # noqa: F401
from tests.test_team_service import _use_tmp_project_root


@pytest.fixture
def native_env(tmp_path, monkeypatch):
    workflow_root(tmp_path, monkeypatch)
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(developer_sandbox, "PROJECT_ROOT", tmp_path)
    config = _config_with_agent_models()
    config.llm.providers["default"].enabled = True
    config.llm.providers["default"].base_url = "http://127.0.0.1:1/v1"
    model_id = "default/dialogue-base"
    config.llm.model_library[model_id] = {
        **config.llm.model_library["dialogue-model"],
        "context_window": 128000,
    }
    monkeypatch.setattr(session_service, "get_config", lambda: config)
    scheduled = []
    monkeypatch.setattr(session_service, "_schedule_session_turn", scheduled.append)
    monkeypatch.setattr(
        session_service, "_enqueue_direct_session_submit_kernel_trace", lambda **_: None
    )
    monkeypatch.setattr(
        session_service,
        "_session_context_limit_payload",
        lambda _: {"limit": 128000, "source": "test"},
    )
    sched = directory_runtime.initialize_session_directory_runtime(
        project_root=tmp_path,
        migrate_legacy_chat_state=False,
    )
    assert directory_runtime.is_directory_store_open(), sched
    try:
        ensure_team()
        leader = native_run.lead_agent(TEAM_ID)
        with server_operator_scope("local", roles=("operator",)):
            project = native_team.resolve_project(TEAM_ID, SLUG)
            monkeypatch.setattr(
                reader,
                "fetch_snapshot",
                lambda slug: competition.parse_snapshot(SLUG, responses()),
            )
            view = campaigns.open_campaign(TEAM_ID, project, URL)
            campaigns.score_candidate(
                TEAM_ID, project, view.campaignId, view.snapshotId, DATA
            )
            yield (
                jobs.KaggleJobs(TEAM_ID, project, view.campaignId),
                leader,
                scheduled,
                config,
            )
    finally:
        for row in scheduled:
            session_service._clear_session_turn_control(
                row["session_id"], turn_id=row["turn_id"]
            )
        directory_runtime.shutdown_session_directory_runtime()


def test_real_roster_binds_and_admits_exactly_one_native_turn(native_env):
    queue, lead, scheduled, config = native_env
    binding = native_run.bind(TEAM_ID, lead)
    assert binding["modelId"] == "default/dialogue-base"
    run = autonomy.Research(queue)
    started = run.start(queue._view().snapshotId, "exact", native_agent_id=lead)
    result = run.step()
    assert len(scheduled) == 1, (
        result["status"],
        result["reason"],
        result.get("nativeDecision"),
    )
    attempt = result["nativeDecision"]
    assert attempt["sessionId"] == scheduled[0]["session_id"]
    assert attempt["turnId"] == scheduled[0]["turn_id"]
    assert native_run.lookup(attempt, result["reservation"]) == attempt["turnId"]
    assert NativeAgentGateway(session_service.PROJECT_ROOT).compiled(
        lead, attempt["sessionId"]
    )
    assert (
        run.start(queue._view().snapshotId, "exact", native_agent_id=lead)["runId"]
        == started["runId"]
    )
    config.llm.get_profile(profile_id="primary").fallback = "secondary"
    with pytest.raises(
        native_run.NativeDecisionError, match="native_model_fallback_enabled"
    ):
        native_run.bind(TEAM_ID, lead)


def _finish_native(attempt, evidence, *, result_status="completed", has_usage=True):
    session_id, turn_id = attempt["sessionId"], attempt["turnId"]
    session_service._append_session_conversation_event(
        session_id,
        turn_id,
        session_service.EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={"content": idea(evidence, evidence["round"]).model_dump_json()},
        source="test_native_model_transport",
    )
    session_service._append_session_conversation_event(
        session_id,
        turn_id,
        session_service.EVENT_TURN_COMPLETED,
        status=result_status,
        payload={
            "llmUsage": {
                "source": "provider_usage" if has_usage else "missing",
                "model": "dialogue-base",
                "llmModelId": attempt["modelId"],
                "inputTokens": 20,
                "outputTokens": 30,
            }
        },
        source="test_native_model_transport",
    )


def test_three_rounds_recover_lost_ack_and_wait_for_verification(
    native_env, request, monkeypatch
):
    solver_units = request.getfixturevalue("units")
    queue, lead, scheduled, _config = native_env
    verified = []
    allowed = set()

    def gate(_queue, state, job):
        verified.append(job["jobId"])
        return "proof-" + job["jobId"] if state["pending"]["round"] in allowed else None

    monkeypatch.setitem(
        sys.modules,
        autonomy.__package__ + ".verification_workflow",
        SimpleNamespace(ensure_verified=gate),
    )
    run = autonomy.Research(queue)
    run.start(queue._view().snapshotId, "three", native_agent_id=lead)
    original = native_run.submit

    def lost_ack(*args):
        original(*args)
        raise InterruptedError

    with monkeypatch.context() as fault:
        fault.setattr(native_run, "submit", lost_ack)
        interrupted = run.step()
    assert interrupted["status"] == "blocked"
    assert not interrupted["nativeDecision"]["turnId"]
    assert len(scheduled) == 1
    run = autonomy.Research(queue)
    resumed = run.command("resume", interrupted["revision"], "recover")
    assert resumed["status"] == "running"

    for number in range(1, 4):
        pending = run.step()
        attempt, evidence = pending["nativeDecision"], pending["reservation"]
        assert evidence["round"] == number and len(scheduled) == number
        if number > 1:
            assert evidence["last"]["jobId"] == pending["history"][-1]["jobId"]
        _finish_native(attempt, evidence)
        planned = run.step()
        assert planned["pending"]["nativeReceipt"]["taskId"] == attempt["taskId"]
        job = run.step()["pending"]["jobId"]
        waiting = run.step()
        assert waiting["pending"]["jobId"] == job and verified[-1] == job
        assert len(waiting["history"]) == number - 1
        allowed.add(number)
        assert len(run.step()["history"]) == number
    done = run.step()
    view = control.get(queue.team, queue.project, queue.campaign)
    assert done["reason"] == "budget_exhausted"
    assert view["budget"]["calls"] == len(scheduled) == 3
    assert view["budget"]["outputTokens"] == 90
    assert verified == [row["jobId"] for row in view["history"] for _ in range(2)]
    assert len({row["nativeReceipt"]["taskId"] for row in view["history"]}) == 3
    assert all(
        row["verificationRunId"] == "proof-" + row["jobId"] for row in view["history"]
    )
    assert len(queue.batch.list_jobs(team_id=TEAM_ID)) == 3 and not solver_units


def test_pause_and_stop_discard_late_native_receipt(native_env, monkeypatch):
    queue, lead, scheduled, _config = native_env
    run = autonomy.Research(queue)
    run.start(queue._view().snapshotId, "late", native_agent_id=lead)
    active = run.step()
    paused = run.command("pause", active["revision"], "pause")
    assert run.step()["status"] == "paused"
    assert len(scheduled) == 1
    assert run.status() == paused
    resumed = run.command("resume", paused["revision"], "resume")
    stopped = run.command("stop", resumed["revision"], "stop")
    cancelled = []
    monkeypatch.setattr(
        native_run, "stop", lambda attempt: cancelled.append(attempt["turnId"])
    )
    drained = run.step()
    assert cancelled == [drained["nativeDecision"]["turnId"]]
    assert stopped["status"] == "stopped"
    _finish_native(drained["nativeDecision"], drained["reservation"])
    terminal = run.step()
    assert terminal["nativeAttempts"][0]["status"] == "discarded"
    assert terminal["budget"]["outputTokens"] == 30
    assert (
        terminal["pending"] is None and not terminal["history"] and len(scheduled) == 1
    )


def test_unknown_usage_fails_closed(native_env):
    q, lead, scheduled, _config = native_env
    run = autonomy.Research(q)
    run.start(q._view().snapshotId, "unknown", native_agent_id=lead)
    active = run.step()
    _finish_native(active["nativeDecision"], active["reservation"], has_usage=False)
    s = run.step()
    assert s["status"] == "blocked" and s["reason"] == "native_usage_unknown"
    assert s["budget"]["outputTokens"] == 0 and s["pending"] is None
    with pytest.raises(campaigns.CampaignConflict, match="用量"):
        run.command("resume", s["revision"], "resume")
    assert len(scheduled) == 1


def test_boot_recovers_admitted_turn_without_another_submit(native_env, monkeypatch):
    queue, _lead, scheduled, _config = native_env
    run = autonomy.Research(queue)
    state = run.start(queue._view().snapshotId, "boot")
    original = native_run.submit

    class SimulatedProcessExit(BaseException):
        pass

    def crash_after_submit(*args):
        original(*args)
        raise SimulatedProcessExit

    with monkeypatch.context() as fault:
        fault.setattr(native_run, "submit", crash_after_submit)
        with pytest.raises(SimulatedProcessExit):
            run.step()
    assert len(scheduled) == 1 and run.status()["status"] == "running"
    assert not run.status()["nativeDecision"]["turnId"]
    resumed = []
    monkeypatch.setattr(control, "_schedule", resumed.append)
    root = next(parent for parent in queue.root.parents if parent.name == "teams")
    monkeypatch.setenv("VIBELUTION_RESEARCH_OPERATOR_ID", "other")
    assert control.recover_active(root, lambda: False) == 0
    monkeypatch.setenv("VIBELUTION_RESEARCH_OPERATOR_ID", "local")
    assert control.recover_active(root, lambda: False) == 1
    reattached = resumed[0].step()
    assert reattached["runId"] == state["runId"]
    assert reattached["nativeDecision"]["turnId"] == scheduled[0]["turn_id"]
    assert reattached["budget"]["calls"] == len(scheduled) == 1


def test_cancel_recovers_launched_solver_when_job_ack_was_lost(
    native_env, request, monkeypatch
):
    solver_units = request.getfixturevalue("units")
    queue, _lead, _scheduled, _config = native_env
    run = autonomy.Research(queue)
    run.start(queue._view().snapshotId, "solver-ack")
    active = run.step()
    _finish_native(active["nativeDecision"], active["reservation"])
    run.step()
    original = autonomy.trials.dispatch

    def lost_ack(*args):
        original(*args)
        raise InterruptedError

    with monkeypatch.context() as fault:
        fault.setattr(autonomy.trials, "dispatch", lost_ack)
        with pytest.raises(InterruptedError):
            run.step()
    saved = run.status()
    assert saved["pending"]["jobId"] is None and len(solver_units) == 1
    recovered = autonomy.Research(queue).command("stop", saved["revision"], "cancel")
    (job,) = queue.batch.list_jobs(team_id=queue.team)
    assert job["status"] == "cancelled" and not solver_units
    assert recovered["interrupted"]["jobId"] == job["jobId"]
    assert recovered["budget"]["spentSeconds"] == autonomy.trials.SECONDS


def test_expired_series_never_dispatches_a_native_task(native_env, monkeypatch):
    queue, _lead, scheduled, _config = native_env
    run = autonomy.Research(queue)
    started = run.start(queue._view().snapshotId, "expired")
    monkeypatch.setattr(
        autonomy.time, "time", lambda: started["budget"]["deadline"] + 1
    )
    result = run.step()
    assert result["status"] == "completed" and result["reason"] == "budget_exhausted"
    assert result["budget"]["calls"] == 0 and scheduled == []
