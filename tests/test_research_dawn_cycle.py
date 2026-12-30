"""Dawn 有界自主科研循环的真实 R1/R3 隔离验收测试。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from core.web.services.research_batch_service import ResearchBatchService
from core.web.services.research_dawn_cycle import (
    ResearchDawnCycleValidationError,
    advance_cycle,
    load_manifest,
    open_existing_batch_jobs,
    status_cycle,
)
from core.web.services.research_ledger_service import (
    Actor,
    ResearchLedgerIllegalTransitionError,
    ResearchLedgerPermissionError,
    ResearchLedgerService,
    Role,
)

TEAM = "team-dawn-test"
LEAD = Actor("lead-1", Role.RESEARCH_LEAD)
ASSISTANT = Actor("assistant-1", Role.RESEARCH_ASSISTANT)
MENTOR = Actor("mentor-1", Role.RESEARCH_MENTOR)
EXECUTOR = Actor("executor-1", Role.EXECUTOR)
REVIEWER = Actor("reviewer-1", Role.INDEPENDENT_REVIEWER)
REPO_ROOT = Path(__file__).resolve().parents[1]
CLI = REPO_ROOT / "scripts" / "research_dawn_cycle.py"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _create_project(ledger: ResearchLedgerService, *, key: str = "project-1") -> str:
    return ledger.create_project(
        team_id=TEAM,
        actor=LEAD,
        idempotency_key=key,
        title="Dawn multi-arm cycle",
        research_direction="Verify bounded scientific progress",
        expected_revision=0,
    )["aggregateId"]


def _create_ready_scope(
    ledger: ResearchLedgerService, *, project_key: str = "project-1"
) -> tuple[str, str]:
    project_id = _create_project(ledger, key=project_key)
    created = ledger.create_round(
        team_id=TEAM,
        project_id=project_id,
        actor=LEAD,
        idempotency_key=f"round-{project_key}",
        title="Round 1",
        objective="Prepare bounded proposals",
        expected_revision=0,
    )
    round_id = created["aggregateId"]
    ledger.approve_round(
        team_id=TEAM,
        round_id=round_id,
        actor=LEAD,
        idempotency_key=f"approve-{project_key}",
        expected_revision=1,
    )
    return project_id, round_id


def _write_asset(
    tmp_path: Path, *, name: str = "asset.bin", data: bytes = b"dataset-v1"
) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _asset_descriptor(
    path: Path,
    *,
    data: bytes,
    relative_to: Path,
    asset_id: str = "dataset-v1",
    sha256: str | None = None,
    size_bytes: int | None = None,
    raw_path: str | None = None,
) -> dict[str, Any]:
    return {
        "assetId": asset_id,
        "kind": "dataset",
        "path": raw_path or path.relative_to(relative_to).as_posix(),
        "sha256": sha256 or _sha256(data),
        "sizeBytes": len(data) if size_bytes is None else size_bytes,
    }


def _ready_arm(
    *,
    asset: dict[str, Any],
    arm_id: str = "arm-a",
    title: str = "Frozen experiment arm",
    spec: dict[str, Any] | None = None,
    authorization: dict[str, Any] | None = None,
    assets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "armId": arm_id,
        "title": title,
        "spec": spec or {"hypothesis": "bounded state carry", "steps": 8},
        "readiness": {
            "assets": [asset] if assets is None else assets,
            "authorization": authorization
            if authorization is not None
            else {
                "proposalAuthorized": True,
                "scope": "proposal_only",
                "authorizedBy": "user",
                "reference": "approval-thread-1",
            },
        },
    }


def _write_manifest(
    path: Path,
    *,
    project_id: str,
    round_id: str,
    arms: list[dict[str, Any]],
    actor_id: str = ASSISTANT.actor_id,
    role: str = Role.RESEARCH_ASSISTANT.value,
) -> Path:
    path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "teamId": TEAM,
                "projectId": project_id,
                "roundId": round_id,
                "actor": {"actorId": actor_id, "role": role},
                "arms": arms,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def _write_spec(
    path: Path,
    *,
    arm: dict[str, Any],
) -> Path:
    path.write_text(json.dumps(arm, ensure_ascii=False), encoding="utf-8")
    return path


def _run_cli(*args: str, cwd: Path) -> tuple[int, dict[str, Any]]:
    completed = subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert completed.stdout.strip(), completed.stderr
    return completed.returncode, json.loads(completed.stdout)


def test_dry_run_is_zero_write_and_execute_uses_real_r1_once(tmp_path: Path) -> None:
    db_path = tmp_path / "ledger.sqlite3"
    ledger = ResearchLedgerService(db_path)
    project_id, round_id = _create_ready_scope(ledger)
    data = b"verified-dataset-v1"
    asset_path = _write_asset(tmp_path, data=data)
    manifest = _write_manifest(
        tmp_path / "manifest.json",
        project_id=project_id,
        round_id=round_id,
        arms=[
            _ready_arm(
                asset=_asset_descriptor(asset_path, data=data, relative_to=tmp_path)
            )
        ],
    )

    request = load_manifest(manifest)
    events_before = ledger.list_events(team_id=TEAM, limit=500)
    outbox_before = ledger.list_pending_outbox(team_id=TEAM, limit=500)

    dry = advance_cycle(ledger, request)
    assert dry["mode"] == "dry_run"
    assert dry["result"] == "planned"
    assert dry["summary"]["wouldPropose"] == 1
    assert dry["summary"]["created"] == 0
    assert dry["arms"][0]["phase"] == "would_propose"
    assert dry["safety"]["automaticApproval"] is False
    assert dry["safety"]["automaticExecution"] is False
    assert dry["safety"]["acknowledgesOutbox"] is False
    assert ledger.list_experiments(team_id=TEAM, round_id=round_id) == []
    assert ledger.list_events(team_id=TEAM, limit=500) == events_before
    assert ledger.list_pending_outbox(team_id=TEAM, limit=500) == outbox_before

    executed = advance_cycle(ledger, request, dry_run=False)
    assert executed["mode"] == "execute"
    assert executed["result"] == "proposed"
    assert executed["summary"]["created"] == 1
    arm = executed["arms"][0]
    assert arm["outcome"] == "created"
    assert arm["phase"] == "pending_approval"
    assert arm["nextAction"]["code"] == "await_lead_approval"
    assert arm["nextAction"]["automatic"] is False

    experiments = ledger.list_experiments(team_id=TEAM, round_id=round_id)
    assert len(experiments) == 1
    experiment = experiments[0]
    assert experiment["experimentId"] == arm["experimentId"]
    assert experiment["status"] == "proposed"
    assert experiment["proposedBy"] == ASSISTANT.actor_id
    assert experiment["proposedRole"] == Role.RESEARCH_ASSISTANT.value
    metadata = experiment["spec"]["researchDawnCycle"]
    assert metadata["armId"] == "arm-a"
    assert metadata["assets"][0]["sha256"] == _sha256(data)
    assert "path" not in metadata["assets"][0]

    events_after = ledger.list_events(team_id=TEAM, limit=500)
    assert len(events_after) == len(events_before) + 1
    experiment_events = ledger.list_events(
        team_id=TEAM,
        aggregate_type="experiment",
        aggregate_id=experiment["experimentId"],
        limit=500,
    )
    assert [event["eventType"] for event in experiment_events] == [
        "experiment.proposed"
    ]
    outbox_after = ledger.list_pending_outbox(team_id=TEAM, limit=500)
    assert len(outbox_after) == len(outbox_before) + 1
    assert executed["outbox"]["roundPendingByTopic"]["experiment.proposed"] == 1

    serialized = json.dumps(executed, ensure_ascii=False)
    assert str(asset_path.resolve()) not in serialized
    assert "asset.bin" not in serialized

    replayed = advance_cycle(ledger, request, dry_run=False)
    assert replayed["result"] == "replayed"
    assert replayed["summary"]["replayed"] == 1
    assert replayed["summary"]["created"] == 0
    assert replayed["arms"][0]["experimentId"] == experiment["experimentId"]
    assert len(ledger.list_experiments(team_id=TEAM, round_id=round_id)) == 1
    assert len(ledger.list_events(team_id=TEAM, limit=500)) == len(events_after)
    assert len(ledger.list_pending_outbox(team_id=TEAM, limit=500)) == len(outbox_after)


def test_missing_assets_bad_digest_and_unauthorized_block_without_writes(
    tmp_path: Path,
) -> None:
    ledger = ResearchLedgerService(tmp_path / "ledger.sqlite3")
    project_id, round_id = _create_ready_scope(ledger)
    data = b"expected-bytes"
    asset_path = _write_asset(tmp_path, data=b"changed-bytes")
    valid_asset = _asset_descriptor(
        asset_path,
        data=data,
        relative_to=tmp_path,
        sha256=_sha256(data),
        size_bytes=len(data),
    )
    missing_asset = _asset_descriptor(
        asset_path,
        data=data,
        relative_to=tmp_path,
        asset_id="missing-v1",
        raw_path="missing.bin",
    )
    unauthorized = _ready_arm(
        asset=valid_asset,
        arm_id="arm-unauthorized",
        authorization={
            "proposalAuthorized": False,
            "scope": "proposal_only",
            "authorizedBy": "user",
            "reference": "denied",
        },
    )
    manifest = _write_manifest(
        tmp_path / "blocked.json",
        project_id=project_id,
        round_id=round_id,
        arms=[
            _ready_arm(asset=valid_asset, arm_id="arm-digest"),
            _ready_arm(asset=missing_asset, arm_id="arm-missing"),
            unauthorized,
        ],
    )
    events_before = ledger.list_events(team_id=TEAM, limit=500)
    outbox_before = ledger.list_pending_outbox(team_id=TEAM, limit=500)

    result = advance_cycle(ledger, load_manifest(manifest), dry_run=False)
    assert result["ok"] is False
    assert result["result"] == "blocked"
    assert result["summary"]["blocked"] == 3
    expected_codes = [
        "asset_digest_mismatch",
        "asset_path_invalid",
        "proposal_not_authorized",
    ]
    for arm, code in zip(result["arms"], expected_codes, strict=True):
        assert arm["outcome"] == "blocked"
        assert arm["phase"] == "blocked"
        assert code in arm["blockedReasons"]
        assert arm["nextAction"]["automatic"] is False
        assert arm["nextAction"]["waitForHuman"] is True
    assert ledger.list_experiments(team_id=TEAM, round_id=round_id) == []
    assert ledger.list_events(team_id=TEAM, limit=500) == events_before
    assert ledger.list_pending_outbox(team_id=TEAM, limit=500) == outbox_before

    bad_role_manifest = _write_manifest(
        tmp_path / "bad-role.json",
        project_id=project_id,
        round_id=round_id,
        arms=[_ready_arm(asset=valid_asset, arm_id="arm-role")],
        role=Role.RESEARCH_LEAD.value,
    )
    with pytest.raises(ResearchDawnCycleValidationError) as role_error:
        load_manifest(bad_role_manifest)
    assert role_error.value.code == "proposer_role_required"

    other_project = _create_project(ledger, key="project-other")
    mismatch = _write_manifest(
        tmp_path / "mismatch.json",
        project_id=other_project,
        round_id=round_id,
        arms=[_ready_arm(asset=valid_asset, arm_id="arm-scope")],
    )
    with pytest.raises(ResearchDawnCycleValidationError) as scope_error:
        advance_cycle(ledger, load_manifest(mismatch), dry_run=True)
    assert scope_error.value.code == "round_project_mismatch"


def test_multiple_arms_run_in_parallel_and_restart_without_duplicates(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "ledger.sqlite3"
    ledger = ResearchLedgerService(db_path)
    project_id, round_id = _create_ready_scope(ledger)
    data = b"shared-verified-dataset"
    asset_path = _write_asset(tmp_path, data=data)
    descriptor = _asset_descriptor(asset_path, data=data, relative_to=tmp_path)
    arms = [
        _ready_arm(
            asset=descriptor,
            arm_id=f"arm-{index}",
            title=f"Parallel arm {index}",
            spec={"hypothesis": f"carry-{index}", "steps": index + 1},
        )
        for index in range(4)
    ]
    manifest = _write_manifest(
        tmp_path / "parallel.json",
        project_id=project_id,
        round_id=round_id,
        arms=arms,
    )

    result = advance_cycle(
        ledger, load_manifest(manifest), dry_run=False, max_workers=4
    )
    assert result["result"] == "proposed"
    assert result["summary"]["created"] == 4
    assert len({arm["experimentId"] for arm in result["arms"]}) == 4
    assert all(arm["phase"] == "pending_approval" for arm in result["arms"])
    experiments_before = ledger.list_experiments(team_id=TEAM, round_id=round_id)
    events_before = ledger.list_events(team_id=TEAM, limit=500)
    outbox_before = ledger.list_pending_outbox(team_id=TEAM, limit=500)
    assert len(experiments_before) == 4

    restarted = ResearchLedgerService(db_path)
    replayed = advance_cycle(
        restarted,
        load_manifest(manifest),
        dry_run=False,
        max_workers=4,
    )
    assert replayed["result"] == "replayed"
    assert replayed["summary"]["replayed"] == 4
    assert replayed["summary"]["created"] == 0
    assert len(restarted.list_experiments(team_id=TEAM, round_id=round_id)) == 4
    assert len(restarted.list_events(team_id=TEAM, limit=500)) == len(events_before)
    assert len(restarted.list_pending_outbox(team_id=TEAM, limit=500)) == len(
        outbox_before
    )


class _FlakyLedger:
    """真实账本代理：第二次提案模拟一次可重试的写锁失败。"""

    def __init__(self, inner: ResearchLedgerService) -> None:
        self.inner = inner
        self.calls = 0
        self.failed_once = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def propose_experiment(self, **kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        if self.calls == 2 and not self.failed_once:
            self.failed_once = True
            raise sqlite3.OperationalError("database is locked")
        return self.inner.propose_experiment(**kwargs)


def test_partial_write_fault_recovers_with_same_manifest_and_conflicts_block(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "ledger.sqlite3"
    ledger = ResearchLedgerService(db_path)
    project_id, round_id = _create_ready_scope(ledger)
    data = b"recovery-dataset"
    asset_path = _write_asset(tmp_path, data=data)
    descriptor = _asset_descriptor(asset_path, data=data, relative_to=tmp_path)
    arms = [
        _ready_arm(
            asset=descriptor,
            arm_id=f"recover-{index}",
            title=f"Recovery arm {index}",
            spec={"hypothesis": f"recover-{index}"},
        )
        for index in range(3)
    ]
    manifest = _write_manifest(
        tmp_path / "recover.json",
        project_id=project_id,
        round_id=round_id,
        arms=arms,
    )
    request = load_manifest(manifest)

    flaky = _FlakyLedger(ledger)
    partial = advance_cycle(flaky, request, dry_run=False, max_workers=1)
    assert partial["ok"] is False
    assert partial["result"] == "partial"
    assert partial["summary"]["created"] == 2
    assert partial["summary"]["blocked"] == 1
    failed_arm = partial["arms"][1]
    assert failed_arm["outcome"] == "blocked"
    assert failed_arm["blockers"][0]["code"] == "ledger_write_failed"
    assert failed_arm["blockers"][0]["retryable"] is True
    assert failed_arm["nextAction"]["code"] == "retry_same_manifest"
    assert len(ledger.list_experiments(team_id=TEAM, round_id=round_id)) == 2

    restarted = ResearchLedgerService(db_path)
    recovered = advance_cycle(
        restarted,
        load_manifest(manifest),
        dry_run=False,
        max_workers=1,
    )
    assert recovered["ok"] is True
    assert recovered["result"] == "proposed"
    assert recovered["summary"]["created"] == 1
    assert recovered["summary"]["replayed"] == 2
    assert len(restarted.list_experiments(team_id=TEAM, round_id=round_id)) == 3

    events_before_conflict = restarted.list_events(team_id=TEAM, limit=500)
    changed_arms = json.loads(json.dumps(arms))
    changed_arms[0]["spec"]["steps"] = 999
    changed_manifest = _write_manifest(
        tmp_path / "recover-changed.json",
        project_id=project_id,
        round_id=round_id,
        arms=changed_arms,
    )
    conflict = advance_cycle(
        restarted,
        load_manifest(changed_manifest),
        dry_run=False,
        max_workers=1,
    )
    assert conflict["ok"] is False
    assert conflict["result"] == "partial"
    assert conflict["arms"][0]["phase"] == "blocked"
    assert conflict["arms"][0]["blockers"][0]["code"] == "arm_definition_conflict"
    assert (
        conflict["arms"][0]["nextAction"]["code"] == "resolve_arm_definition_conflict"
    )
    assert len(restarted.list_experiments(team_id=TEAM, round_id=round_id)) == 3
    assert len(restarted.list_events(team_id=TEAM, limit=500)) == len(
        events_before_conflict
    )


def test_independent_approval_rejection_and_completed_states_never_auto_advance(
    tmp_path: Path,
) -> None:
    ledger = ResearchLedgerService(tmp_path / "ledger.sqlite3")
    project_id, round_id = _create_ready_scope(ledger)
    data = b"review-dataset"
    asset_path = _write_asset(tmp_path, data=data)
    descriptor = _asset_descriptor(asset_path, data=data, relative_to=tmp_path)
    manifest_a = _write_manifest(
        tmp_path / "arm-a.json",
        project_id=project_id,
        round_id=round_id,
        arms=[_ready_arm(asset=descriptor, arm_id="arm-a")],
    )
    proposed = advance_cycle(ledger, load_manifest(manifest_a), dry_run=False)
    exp_a = proposed["arms"][0]["experimentId"]

    pending = status_cycle(
        ledger, team_id=TEAM, project_id=project_id, round_id=round_id
    )
    assert pending["arms"][0]["phase"] == "pending_approval"
    assert pending["nextActions"][0]["code"] == "await_lead_approval"

    with pytest.raises(ResearchLedgerPermissionError):
        ledger.approve_experiment(
            team_id=TEAM,
            experiment_id=exp_a,
            actor=ASSISTANT,
            idempotency_key="self-approve-a",
            expected_revision=1,
        )

    approved = ledger.approve_experiment(
        team_id=TEAM,
        experiment_id=exp_a,
        actor=LEAD,
        idempotency_key="approve-a",
        expected_revision=1,
    )
    assert approved["status"] == "approved"
    approved_view = status_cycle(
        ledger, team_id=TEAM, project_id=project_id, round_id=round_id
    )
    assert approved_view["arms"][0]["phase"] == "awaiting_execution"
    assert approved_view["nextActions"][0]["automatic"] is False
    assert any(
        item.get("code") == "start_round" for item in approved_view["roundNextActions"]
    )

    events_before_replay = ledger.list_events(team_id=TEAM, limit=500)
    no_auto = advance_cycle(ledger, load_manifest(manifest_a), dry_run=False)
    assert no_auto["result"] == "replayed"
    assert no_auto["arms"][0]["ledgerStatus"] == "approved"
    assert len(ledger.list_events(team_id=TEAM, limit=500)) == len(events_before_replay)

    ledger.start_round(
        team_id=TEAM,
        round_id=round_id,
        actor=EXECUTOR,
        idempotency_key="start-round-a",
        expected_revision=2,
    )
    ledger.start_experiment(
        team_id=TEAM,
        experiment_id=exp_a,
        actor=EXECUTOR,
        idempotency_key="start-a",
        expected_revision=2,
    )
    ledger.submit_experiment_for_review(
        team_id=TEAM,
        experiment_id=exp_a,
        actor=EXECUTOR,
        idempotency_key="submit-a",
        expected_revision=3,
    )
    reviewing = status_cycle(
        ledger, team_id=TEAM, project_id=project_id, round_id=round_id
    )
    assert reviewing["arms"][0]["phase"] == "awaiting_independent_review"

    ledger.review_experiment(
        team_id=TEAM,
        experiment_id=exp_a,
        actor=REVIEWER,
        idempotency_key="reject-review-a",
        expected_revision=4,
        verdict="rejected",
        summary="Independent review rejected the claim",
    )
    review_rejected = status_cycle(
        ledger, team_id=TEAM, project_id=project_id, round_id=round_id
    )
    arm_a = review_rejected["arms"][0]
    assert arm_a["phase"] == "review_rejected"
    assert arm_a["gates"]["independentReviewCompleted"] is True
    assert arm_a["gates"]["independentReviewPassed"] is False
    assert arm_a["nextAction"]["code"] == "confirm_review_rejection"

    with pytest.raises(ResearchLedgerIllegalTransitionError):
        ledger.decide_experiment(
            team_id=TEAM,
            experiment_id=exp_a,
            actor=LEAD,
            idempotency_key="illegal-accept-a",
            expected_revision=5,
            decision="accepted",
        )
    ledger.decide_experiment(
        team_id=TEAM,
        experiment_id=exp_a,
        actor=LEAD,
        idempotency_key="reject-a",
        expected_revision=5,
        decision="rejected",
    )

    data_b = b"second-review-dataset"
    asset_b = _write_asset(tmp_path, name="asset-b.bin", data=data_b)
    manifest_b = _write_manifest(
        tmp_path / "arm-b.json",
        project_id=project_id,
        round_id=round_id,
        arms=[
            _ready_arm(
                asset=_asset_descriptor(asset_b, data=data_b, relative_to=tmp_path),
                arm_id="arm-b",
                title="Second arm",
                spec={"hypothesis": "second arm accepted"},
            )
        ],
    )
    proposed_b = advance_cycle(ledger, load_manifest(manifest_b), dry_run=False)
    exp_b = proposed_b["arms"][0]["experimentId"]
    ledger.approve_experiment(
        team_id=TEAM,
        experiment_id=exp_b,
        actor=LEAD,
        idempotency_key="approve-b",
        expected_revision=1,
    )
    ledger.start_experiment(
        team_id=TEAM,
        experiment_id=exp_b,
        actor=EXECUTOR,
        idempotency_key="start-b",
        expected_revision=2,
    )
    ledger.submit_experiment_for_review(
        team_id=TEAM,
        experiment_id=exp_b,
        actor=EXECUTOR,
        idempotency_key="submit-b",
        expected_revision=3,
    )
    ledger.review_experiment(
        team_id=TEAM,
        experiment_id=exp_b,
        actor=REVIEWER,
        idempotency_key="pass-review-b",
        expected_revision=4,
        verdict="passed",
        summary="Evidence matches frozen specification",
    )
    ledger.decide_experiment(
        team_id=TEAM,
        experiment_id=exp_b,
        actor=LEAD,
        idempotency_key="accept-b",
        expected_revision=5,
        decision="accepted",
    )

    final = status_cycle(ledger, team_id=TEAM, project_id=project_id, round_id=round_id)
    by_arm = {arm["armId"]: arm for arm in final["arms"]}
    assert by_arm["arm-a"]["phase"] == "rejected"
    assert by_arm["arm-b"]["phase"] == "completed"
    assert by_arm["arm-b"]["gates"]["independentReviewPassed"] is True
    assert by_arm["arm-b"]["gates"]["finalDecisionCompleted"] is True
    assert final["summary"]["completed"] == 1
    assert final["summary"]["rejected"] == 1
    round_after = ledger.get_round(team_id=TEAM, round_id=round_id)
    assert round_after["status"] == "running"
    assert any(
        item.get("code") == "submit_round_for_review"
        for item in final["roundNextActions"]
    )


def test_real_r3_failed_job_is_reported_read_only(tmp_path: Path) -> None:
    ledger = ResearchLedgerService(tmp_path / "ledger.sqlite3")
    project_id, round_id = _create_ready_scope(ledger)
    data = b"batch-dataset"
    asset_path = _write_asset(tmp_path, data=data)
    manifest = _write_manifest(
        tmp_path / "batch-arm.json",
        project_id=project_id,
        round_id=round_id,
        arms=[
            _ready_arm(
                asset=_asset_descriptor(asset_path, data=data, relative_to=tmp_path),
                arm_id="arm-batch",
            )
        ],
    )
    request = load_manifest(manifest)
    proposed = advance_cycle(ledger, request, dry_run=False)
    experiment_id = proposed["arms"][0]["experimentId"]
    ledger.approve_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=LEAD,
        idempotency_key="approve-batch",
        expected_revision=1,
    )
    ledger.start_round(
        team_id=TEAM,
        round_id=round_id,
        actor=EXECUTOR,
        idempotency_key="start-batch-round",
        expected_revision=2,
    )
    ledger.start_experiment(
        team_id=TEAM,
        experiment_id=experiment_id,
        actor=EXECUTOR,
        idempotency_key="start-batch-exp",
        expected_revision=2,
    )

    batch_root = tmp_path / "batch"
    batch_db = batch_root / "batch.sqlite3"
    batch = ResearchBatchService(
        batch_db,
        batch_root / "artifacts",
        batch_root / "staging",
        ledger=ledger,
    )
    job = batch.create_job(
        team_id=TEAM,
        actor=EXECUTOR,
        idempotency_key="real-failing-job",
        experiment_id=experiment_id,
        expected_experiment_revision=3,
        code_commit="abc1234def",
        entrypoint={"module": "train"},
        environment_fingerprint={"python": "3.12.10"},
        config={"steps": 4},
        data_version={"dataset": "v1"},
        base_checkpoint_hash="a" * 64,
        seed=7,
        resource_budget={"gpuCount": 1, "wallMinutes": 1},
        expected_outputs=["metrics.json"],
        failure_criteria={"maxLoss": 5.0},
    )
    batch.register_worker(
        team_id=TEAM,
        worker_id="worker-1",
        actor=EXECUTOR,
        capabilities=["cpu"],
        lease_ttl_ms=60_000,
    )
    claimed = batch.claim_job(team_id=TEAM, job_id=job["jobId"], worker_id="worker-1")
    failed = batch.fail_job(
        team_id=TEAM,
        job_id=job["jobId"],
        worker_id="worker-1",
        lease_id=claimed["leaseId"],
        fencing_epoch=claimed["fencingEpoch"],
        failure_code="runtime_error",
        failure_reason="deterministic synthetic failure for status display",
    )
    assert failed["status"] == "failed"

    reader = open_existing_batch_jobs(batch_db)
    events_before = ledger.list_events(team_id=TEAM, limit=500)
    outbox_before = ledger.list_pending_outbox(team_id=TEAM, limit=500)
    status = status_cycle(
        ledger,
        team_id=TEAM,
        project_id=project_id,
        round_id=round_id,
        batch=reader,
    )
    arm = status["arms"][0]
    assert arm["phase"] == "failed"
    assert arm["failure"]["source"] == "R3ResearchBatch"
    assert arm["failure"]["code"] == "runtime_error"
    assert arm["nextAction"]["code"] == "investigate_failure_and_prepare_new_arm"
    assert arm["nextAction"]["automatic"] is False
    assert arm["jobs"][0]["jobId"] == job["jobId"]
    assert arm["jobs"][0]["status"] == "failed"

    replayed = advance_cycle(
        ledger, request, batch=reader, dry_run=False, max_workers=1
    )
    assert replayed["ok"] is True
    assert replayed["result"] == "replayed"
    assert replayed["arms"][0]["phase"] == "failed"
    assert (
        ledger.get_experiment(team_id=TEAM, experiment_id=experiment_id)["status"]
        == "running"
    )
    assert len(ledger.list_events(team_id=TEAM, limit=500)) == len(events_before)
    assert len(ledger.list_pending_outbox(team_id=TEAM, limit=500)) == len(
        outbox_before
    )
    assert [item["status"] for item in reader.list_jobs(team_id=TEAM)] == ["failed"]


def test_cli_defaults_to_dry_run_requires_existing_db_and_supports_spec_files(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "ledger.sqlite3"
    ledger = ResearchLedgerService(db_path)
    project_id, round_id = _create_ready_scope(ledger)
    data = b"cli-dataset"
    asset_path = _write_asset(tmp_path, data=data)
    descriptor = _asset_descriptor(asset_path, data=data, relative_to=tmp_path)
    manifest = _write_manifest(
        tmp_path / "cli-manifest.json",
        project_id=project_id,
        round_id=round_id,
        arms=[_ready_arm(asset=descriptor, arm_id="cli-arm-a")],
    )

    missing_db = tmp_path / "must-not-exist.sqlite3"
    code, missing = _run_cli(
        "advance",
        "--ledger-db",
        str(missing_db),
        "--manifest",
        str(manifest),
        cwd=tmp_path,
    )
    assert code == 2
    assert missing["ok"] is False
    assert missing["error"]["code"] == "local_file_unavailable"
    assert not missing_db.exists()

    empty_db = tmp_path / "empty.sqlite3"
    empty_db.write_bytes(b"")
    code, not_a_ledger = _run_cli(
        "advance",
        "--ledger-db",
        str(empty_db),
        "--manifest",
        str(manifest),
        cwd=tmp_path,
    )
    assert code == 2
    assert not_a_ledger["error"]["code"] == "ledger_db_schema_unsupported"
    assert empty_db.stat().st_size == 0

    code, dry = _run_cli(
        "advance",
        "--ledger-db",
        str(db_path),
        "--manifest",
        str(manifest),
        cwd=tmp_path,
    )
    assert code == 0
    assert dry["mode"] == "dry_run"
    assert dry["result"] == "planned"
    assert ledger.list_experiments(team_id=TEAM, round_id=round_id) == []

    code, executed = _run_cli(
        "advance",
        "--ledger-db",
        str(db_path),
        "--manifest",
        str(manifest),
        "--execute",
        cwd=tmp_path,
    )
    assert code == 0
    assert executed["mode"] == "execute"
    assert executed["result"] == "proposed"
    assert executed["summary"]["created"] == 1

    code, status = _run_cli(
        "status",
        "--ledger-db",
        str(db_path),
        "--team-id",
        TEAM,
        "--project-id",
        project_id,
        "--round-id",
        round_id,
        cwd=tmp_path,
    )
    assert code == 0
    assert status["result"] == "status"
    assert status["arms"][0]["phase"] == "pending_approval"

    spec_arm_b = _ready_arm(
        asset=descriptor,
        arm_id="cli-arm-b",
        title="Mentor spec arm",
        spec={"hypothesis": "mentor proposal"},
    )
    spec_arm_c = _ready_arm(
        asset=descriptor,
        arm_id="cli-arm-c",
        title="Mentor spec arm C",
        spec={"hypothesis": "second mentor proposal"},
    )
    spec_file_b = _write_spec(tmp_path / "spec-b.json", arm=spec_arm_b)
    spec_file_c = _write_spec(tmp_path / "spec-c.json", arm=spec_arm_c)
    code, from_spec = _run_cli(
        "advance",
        "--ledger-db",
        str(db_path),
        "--team-id",
        TEAM,
        "--project-id",
        project_id,
        "--round-id",
        round_id,
        "--actor-id",
        MENTOR.actor_id,
        "--role",
        Role.RESEARCH_MENTOR.value,
        "--spec-file",
        str(spec_file_b),
        "--spec-file",
        str(spec_file_c),
        "--max-workers",
        "2",
        "--execute",
        cwd=tmp_path,
    )
    assert code == 0
    assert from_spec["summary"]["created"] == 2
    created_spec = ledger.get_experiment(
        team_id=TEAM, experiment_id=from_spec["arms"][0]["experimentId"]
    )
    assert created_spec["proposedBy"] == MENTOR.actor_id
    assert created_spec["proposedRole"] == Role.RESEARCH_MENTOR.value

    blocked_arm = _ready_arm(
        asset=descriptor,
        arm_id="cli-arm-blocked",
        authorization={
            "proposalAuthorized": False,
            "scope": "proposal_only",
            "authorizedBy": "user",
            "reference": "not-approved",
        },
    )
    blocked_manifest = _write_manifest(
        tmp_path / "cli-blocked.json",
        project_id=project_id,
        round_id=round_id,
        arms=[blocked_arm],
    )
    code, blocked = _run_cli(
        "advance",
        "--ledger-db",
        str(db_path),
        "--manifest",
        str(blocked_manifest),
        "--execute",
        cwd=tmp_path,
    )
    assert code == 2
    assert blocked["ok"] is False
    assert blocked["result"] == "blocked"
    assert blocked["arms"][0]["phase"] == "blocked"


def test_pending_summary_filters_round_before_limiting(tmp_path: Path) -> None:
    from core.web.services.research_dawn_cycle import _outbox_summary

    ledger = ResearchLedgerService(tmp_path / "ledger.sqlite3")
    for i in range(501):
        _create_project(ledger, key=f"old-{i}")
    _, rid = _create_ready_scope(ledger)
    for i in range(100):
        ledger.propose_experiment(
            team_id=TEAM, round_id=rid, actor=ASSISTANT,
            idempotency_key=f"probe-{i}", title="Frozen probe", spec={"probe": i},
        )
    report = _outbox_summary(ledger, team_id=TEAM, round_id=rid)
    assert report["teamPendingCount"] == 604
    assert not report["teamPendingTruncated"]
    assert report["roundPendingCount"] == 102
    assert report["roundPendingByTopic"]["experiment.proposed"] == 100
    assert len(report["roundPending"]) == 100
    assert report["roundPendingTruncated"]
    assert report["roundPending"][0]["aggregateId"] == rid
    assert _outbox_summary(ledger, team_id="other", round_id=rid)["roundPendingCount"] == 0
    assert ledger.list_pending_outbox(team_id=TEAM, limit=1)[0]["sequence"] == 1
