"""Fenced Squares execution against real campaign, ledger and artifact stores."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from core.research.kaggle import competition, cpu, reader
from core.web.services import team_service
from core.web.services import team_workflow_orchestration_service as workflow
from core.web.services.research_batch_service import (
    ResearchBatchArtifactError,
    ResearchBatchLeaseError,
)
from core.web.services.research_ledger_service import Actor, Role
from core.web.services.team_workflow.kaggle import campaigns, jobs
from core.web.services.team_workflow.research_runtime.operator_authorization import (
    server_operator_scope,
)
from tests._support.team_workflow.helpers import _use_tmp_project_root
from tests.test_kaggle_campaigns import DATA, SLUG, URL, responses

LEAD = Actor("lead", Role.RESEARCH_LEAD)
MENTOR = Actor("mentor", Role.RESEARCH_MENTOR)
CODE = b"open('/submission.csv','wb').write(open('/layout.csv','rb').read())"
CHANGED = DATA.replace(b".5,.5", b"1.5,.5")


def campaign(tmp_path, monkeypatch, snapshot, data):
    _use_tmp_project_root(tmp_path, monkeypatch)
    team = team_service.create_team(name="Squares CPU")["teamId"]
    project = workflow.get_active_research_project(team)["projectId"]
    monkeypatch.setattr(reader, "fetch_snapshot", lambda slug: snapshot)
    view = campaigns.open_campaign(team, project, URL)
    campaigns.score_candidate(team, project, view.campaignId, view.snapshotId, data)
    return jobs.KaggleJobs(team, project, view.campaignId)


def propose(q, plan, key="one", *, approved=True):
    ledger = q.ledger
    scope = {"team_id": q.team}
    project = ledger.create_project(
        **scope,
        actor=LEAD,
        idempotency_key="project",
        title="Squares",
        research_direction="pack",
        expected_revision=0,
    )
    rnd = ledger.create_round(
        **scope,
        actor=LEAD,
        idempotency_key=key + "-round",
        title=key,
        objective="verify",
        project_id=project["aggregateId"],
        expected_revision=0,
    )
    scope["round_id"] = rnd["aggregateId"]
    ledger.approve_round(
        **scope, actor=LEAD, idempotency_key=key + "-approve", expected_revision=1
    )
    exp = ledger.propose_experiment(
        **scope,
        actor=MENTOR,
        idempotency_key=key,
        title=key,
        spec=plan,
        expected_revision=0,
    )["aggregateId"]
    if approved:
        ledger.approve_experiment(
            team_id=q.team,
            experiment_id=exp,
            actor=LEAD,
            idempotency_key=key + "-ok",
            expected_revision=1,
        )
        ledger.start_round(
            **scope,
            actor=jobs.EXECUTOR,
            idempotency_key=key + "-start",
            expected_revision=2,
        )
    return exp


@pytest.fixture(name="queue")
def isolated_queue(tmp_path, monkeypatch):
    with server_operator_scope("local", roles=("operator",)):
        yield campaign(
            tmp_path, monkeypatch, competition.parse_snapshot(SLUG, responses()), DATA
        )


@pytest.fixture
def units(monkeypatch):
    active = {}

    def start(unit, path, limits):
        assert unit not in active
        active[unit] = path
        (path / "submission.csv").write_bytes(CHANGED)

    monkeypatch.setattr(cpu, "launch", start)
    monkeypatch.setattr(
        cpu,
        "inspect_unit",
        lambda unit: (
            cpu.State("done", "a" * 32) if unit in active else cpu.State("missing")
        ),
    )
    monkeypatch.setattr(cpu, "stop", lambda unit: active.pop(unit, None))
    return active


def test_approval_applies_to_exact_code_and_initial_layout(queue, units):
    q = queue
    plan = q.plan(CODE)
    with pytest.raises(ValueError):
        q.dispatch(propose(q, plan, approved=False), CODE)
    exp = propose(q, plan, "approved")
    with pytest.raises(ValueError):
        q.dispatch(exp, CODE + b"\n")
    with pytest.raises(ValueError):
        q.dispatch(propose(q, {**plan, "initialLayoutSha256": "0" * 64}, "wrong"), CODE)
    assert q.batch.list_jobs(team_id=q.team) == []
    assert not units


def test_concurrent_dispatch_reattach_and_verified_checkpoint(queue, units):
    q = queue
    exp = propose(q, q.plan(CODE))

    def submit(_):
        with server_operator_scope("local", roles=("operator",)):
            return q.dispatch(exp, CODE)["jobId"]

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(submit, range(2))
    assert first == second and len(units) == len(q.batch.list_jobs(team_id=q.team)) == 1
    q = jobs.KaggleJobs(q.team, q.project, q.campaign)
    assert q.poll(first)["status"] == "succeeded"
    receipt = q.receipt(first)
    assert not units
    assert q.dispatch(exp, CODE)["jobId"] == first and not units
    assert q.poll(first)["ledgerSync"]["submit"]["eventId"] == receipt["eventId"]
    assert (
        q.ledger.get_experiment(team_id=q.team, experiment_id=exp)["status"]
        == "awaiting_review"
    )
    assert (
        campaigns.get_campaign(q.team, q.project, q.campaign).latest.csvSha256
        == receipt["initialLayoutSha256"]
    )
    assert receipt["csvSha256"] != receipt["initialLayoutSha256"]
    plan = q.plan(CODE, checkpoint_job=first)
    assert plan["initialLayoutSha256"] == receipt["csvSha256"]
    child = q.dispatch(propose(q, plan, "child"), CODE)
    assert (next(iter(units.values())) / "layout.csv").read_bytes() == CHANGED
    assert q.poll(child["jobId"])["status"] == "succeeded"
    assert q.receipt(child["jobId"])["mode"] == "checkpoint"
    for blob in (q.root / "artifacts").rglob("*"):
        if blob.is_file() and blob.read_bytes() == CHANGED:
            blob.write_bytes(b"broken")
    with pytest.raises(ResearchBatchArtifactError):
        q.receipt(first)
    with pytest.raises(ResearchBatchArtifactError):
        q.plan(CODE, checkpoint_job=first)


def test_corrupt_output_cannot_reach_review(queue, units):
    q = queue
    exp = propose(q, q.plan(CODE))
    job = q.dispatch(exp, CODE)
    (next(iter(units.values())) / "submission.csv").write_bytes(b"broken")
    assert q.poll(job["jobId"])["failureCode"] == "invalid_output"
    assert not units
    with pytest.raises(ValueError):
        q.receipt(job["jobId"])
    assert (
        q.ledger.get_experiment(team_id=q.team, experiment_id=exp)["status"]
        != "awaiting_review"
    )


def test_cancel_and_restart_have_distinct_identity(queue, units):
    q = queue
    job = q.dispatch(propose(q, q.plan(CODE)), CODE)
    assert q.cancel(job["jobId"])["status"] == "cancelled"
    assert not units
    plan = q.plan(CODE, restart_job=job["jobId"])
    restarted = q.dispatch(propose(q, plan, "restart"), CODE)
    assert restarted["jobId"] != job["jobId"]
    q.poll(restarted["jobId"])
    assert q.receipt(restarted["jobId"])["mode"] == "restart"


def test_late_epoch_cannot_publish(queue, units):
    q = queue
    job = q.dispatch(propose(q, q.plan(CODE)), CODE)
    scope = {"team_id": q.team, "job_id": job["jobId"], "worker_id": job["workerId"]}
    old = dict(**scope, lease_id=job["leaseId"], fencing_epoch=job["fencingEpoch"])
    q.batch.release_lease(**old)
    q.batch.claim_job(**scope)
    with pytest.raises(ResearchBatchLeaseError):
        q.batch.complete_job(**old)
    with pytest.raises(ResearchBatchLeaseError):
        q.poll(job["jobId"])
    assert q.batch.list_artifacts(team_id=q.team, job_id=job["jobId"]) == []


def test_real_lease_expiry_requires_new_approval(queue, units, monkeypatch):
    q = queue
    now = datetime.now(UTC)
    monkeypatch.setattr(q.batch, "_clock", lambda: now)
    exp = propose(q, q.plan(CODE))
    job = q.dispatch(exp, CODE)
    now += timedelta(minutes=11)
    assert q.poll(job["jobId"])["failureCode"] == "lease_expired"
    assert q.dispatch(exp, CODE)["status"] == "failed"
    assert not units
    assert q.batch.list_artifacts(team_id=q.team, job_id=job["jobId"]) == []


@pytest.mark.parametrize("phase", ["publish", "sync"])
def test_replay_after_interrupted_publication(queue, units, monkeypatch, phase):
    q = queue
    job = q.dispatch(propose(q, q.plan(CODE)), CODE)
    key = job["jobId"]
    publish = q.batch.publish_artifact

    def interrupt(**kwargs):
        if kwargs.get("kind") == "submission.csv":
            return publish(**kwargs)
        raise InterruptedError("controller interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(
            q.batch,
            "publish_artifact" if phase == "publish" else "reconcile_job_ledger",
            interrupt,
        )
        with pytest.raises(InterruptedError):
            q.poll(key)
    assert q.poll(key)["status"] == "succeeded"
    assert q.receipt(key)["eventId"]
    assert len(q.batch.list_artifacts(team_id=q.team, job_id=key)) == 2
    assert not units


def test_missing_unit_and_unavailable_backend_do_not_launch_again(
    queue, units, monkeypatch
):
    q = queue
    exp = propose(q, q.plan(CODE))
    job = q.dispatch(exp, CODE)
    units.clear()
    assert q.poll(job["jobId"])["failureCode"] == "lost_invocation"
    assert q.dispatch(exp, CODE)["status"] == "failed"
    assert not units

    def unavailable(*args):
        raise cpu.Unavailable("offline")

    monkeypatch.setattr(cpu, "launch", unavailable)
    failed = q.dispatch(propose(q, q.plan(CODE), "backend"), CODE)
    assert failed["failureCode"] == "sandbox_unavailable"


def test_losing_a_whole_puzzle_fails_even_for_valid_csv(queue, units):
    q = queue
    layout = DATA + b"1,2,0,0,0,0\r\n2,2,1,2,0,0\r\n"
    campaigns.score_candidate(
        q.team, q.project, q.campaign, q._view().snapshotId, layout
    )
    job = q.dispatch(propose(q, q.plan(CODE)), CODE)
    assert q.poll(job["jobId"])["failureCode"] == "invalid_output"


def test_new_snapshot_during_solve_blocks_review(queue, units, monkeypatch):
    q = queue
    job = q.dispatch(propose(q, q.plan(CODE)), CODE)
    new = responses()
    new["metric"]["version"] += 1
    monkeypatch.setattr(
        reader, "fetch_snapshot", lambda slug: competition.parse_snapshot(slug, new)
    )
    campaigns.refresh(q.team, q.project, q.campaign, q._view().snapshotId)
    assert q.poll(job["jobId"])["failureCode"] == "stale_snapshot"
