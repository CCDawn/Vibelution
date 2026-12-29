"""F2: real graph dispatch and team/CPU/ledger stores with isolated model turns."""

import pytest

from core.research.autonomy.contracts import Mission
from core.research.workflow.autonomous_round_definition import STAGES
from core.web.services.team_workflow.autonomous import checkpoints, formal, service
from core.web.services.team_workflow.generic import store
from core.web.services.team_workflow.research_runtime import autonomous_round
from tests.test_autonomy_multiround import lab  # noqa: F401
from tests.test_autonomy_service import roster  # noqa: F401
from tests.test_research_experiment_runtime import runtime  # noqa: F401


def launch():
    mission = Mission(
        goal="两轮独立复核", mode="native", domain="retrieval", maxRounds=2, maxTrials=3
    )
    return service.start("lab", mission, service.preview("lab", mission).planHash, "f2")


@pytest.fixture()
def engine(runtime, monkeypatch):  # noqa: F811
    from core.web.services.team_workflow.research_runtime.adapter_dispatch_worker import (
        outbox_api,
    )

    # Keep real outbox lease/claim/requeue semantics without sleeping for model polls.
    requeue = outbox_api.requeue_action

    def immediate(*args, **kwargs):
        return requeue(*args, **{**kwargs, "retry_at_ms": 0})

    monkeypatch.setattr(outbox_api, "requeue_action", immediate)
    monkeypatch.setattr(service, "_step", lambda *_: pytest.fail("dual dispatch"))
    return runtime


def drive(engine, until=lambda view: view.status != "running"):
    for _ in range(100):
        service.reconcile("lab")
        view = checkpoints.recent("lab")[0]
        if until(view):
            return view
        engine.claim_and_run_one()
    pytest.fail(f"timeout {view.stage} {view.reason}")


def test_only_graph_dispatches_and_verifies_both_rounds(engine, lab):  # noqa: F811
    first = launch()
    assert first.engine == "formal"
    for _ in range(3):
        service.reconcile("lab")
    assert first == launch() and not lab.calls
    current = drive(
        engine, lambda view: view.modelCalls == 2 or view.status != "running"
    )
    assert current.modelCalls == 2, current.reason
    scope = {
        "team_id": "lab",
        "project_id": first.runId,
        "round_number": 1,
        "plan_hash": first.plan.planHash,
        "stage": "plan",
        "run_id": first.workflowRunId,
    }
    assert formal.advance_stage(**scope) == formal.stage_receipt(**scope)
    with pytest.raises(store.Conflict):
        formal.advance_stage(**{**scope, "plan_hash": "f" * 64})
    with pytest.raises(store.Conflict):
        formal.advance_stage(**{**scope, "stage": "review"})
    assert len(lab.calls) == 2
    done = drive(engine)
    assert done.status == "completed", (done.stage, done.reason)
    assert done == launch() and done.workflowRunId != first.workflowRunId
    assert len(lab.calls) == done.modelCalls == done.modelLimit == 12
    assert [len(r.trials) for r in done.rounds] == [2, 1]
    assert done.rounds[0].critic != done.rounds[1].critic
    for run in (first, done):
        run_id = run.workflowRunId
        assert engine.store.get_run(run_id).status == "succeeded"
        assert {a.node_id for a in engine.store.list_attempts(run_id)} == set(STAGES)
        assert (
            len(
                engine.store.read(
                    lambda repo, rid=run_id: repo.list_artifact_receipts_for_run(rid)
                )
            )
            == 7
        )
    with pytest.raises(store.Conflict):
        formal.advance_stage(**scope)


def test_stop_fences_both_owners(engine, lab):  # noqa: F811
    first = launch()
    view = drive(engine, lambda view: view.modelCalls == 2 or view.status != "running")
    assert len(lab.calls) == 2
    stopped = service.command("lab", view.runId, view.revision, stop=True)
    assert stopped.status == "stopped"
    assert drive(engine) == stopped
    assert autonomous_round.round_status("lab", first.workflowRunId) == "cancelled"
    assert len(lab.calls) == 2


def test_block_and_resume_same_turns_after_roster_drift(engine, lab):  # noqa: F811
    launch()
    drive(engine, lambda view: view.modelCalls == 2 or view.status != "running")
    removed = lab.team["members"].pop()
    blocked = drive(engine)
    assert blocked.status == "blocked" and len(lab.calls) == 2
    assert autonomous_round.round_status("lab", blocked.workflowRunId) == "blocked"
    with pytest.raises(store.Conflict):
        service.command("lab", blocked.runId, blocked.revision, stop=False)
    lab.team["members"].append(removed)
    service.command("lab", blocked.runId, blocked.revision, stop=False)
    assert drive(engine).status == "completed"
    assert len(lab.calls) == 12


def test_boot_race_and_early_stop_without_a_second_run(engine, lab, monkeypatch):  # noqa: F811
    from core.web.services.team_workflow.research_runtime.formal_read_runtime import (
        FormalReadRuntimeUnavailable,
    )

    first = launch()
    with monkeypatch.context() as patch:

        def pending(*args):
            raise FormalReadRuntimeUnavailable()

        patch.setattr(autonomous_round, "round_status", pending)
        service.reconcile("lab")
        assert checkpoints.recent("lab") == [first]
    lab.stop = True
    view = drive(engine)
    assert view.status == "completed" and len(view.rounds) == 1 and len(lab.calls) == 6
    assert view.workflowRunId == first.workflowRunId


def test_formal_blind_decode_counts(engine, lab, monkeypatch):  # noqa: F811
    from core.web.services.team_workflow.autonomous import advice

    mission = Mission(
        goal="无损复测", mode="native", domain="compression", maxRounds=2, maxTrials=3
    )
    service.start("lab", mission, service.preview("lab", mission).planHash, "decode")
    request = advice.request
    reviews = []

    def check_review(state, role, agent, prompt, pin):
        if role.endswith(":review:reviewer"):
            import json

            payload = json.loads(prompt.split("\n", 1)[1])
            assert "proposals" not in payload and "blind-sentinel" not in prompt
            assert all(
                row["byteExactDecodedSamples"] == 3 and len(row["receipt"]) == 64
                for row in payload["observations"]
            )
            reviews.append(payload)
        return request(state, role, agent, prompt, pin)

    monkeypatch.setattr(advice, "request", check_review)
    lab.veto = lab.stop = True
    done = drive(engine)
    assert (
        reviews and done.decision == "reject" and "仅晋级为本地候选" not in done.review
    )
