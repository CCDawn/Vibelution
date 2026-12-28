"""Internal CPU execution entry point. Approval and promotion stay outside the worker.

Within a privileged operator scope, submit plan() to this campaign's ledger,
approve the experiment and start its round, then dispatch the original bytes.
Poll by job ID from any controller process until terminal. Repeat poll to retry
cleanup or ledger reconciliation. Only receipt() returns verified review data.
Checkpoint means the complete verified CSV, never a process or Python pickle.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from core.infrastructure.atomic_io import atomic_write_json
from core.infrastructure.canonical_json import sha256_hex
from core.research.kaggle import cpu, replay_67, squares
from core.web.services.research_batch_service import (
    ResearchBatchArtifactError,
    ResearchBatchConflictError,
    ResearchBatchLeaseError,
    ResearchBatchService,
)
from core.web.services.research_ledger_service import Actor, ResearchLedgerService, Role

from ..storage_durability import inter_process_lock
from . import campaigns, results

EXECUTOR = Actor("kaggle-cpu", Role.EXECUTOR)
_WORKER = "squares-cpu-v1"
_DEFAULT_LIMITS = cpu.Limits()
_TERMINAL = {"succeeded", "failed", "cancelled"}


def _fence(job):
    return {
        "team_id": job["teamId"],
        "job_id": job["jobId"],
        "worker_id": job["workerId"],
        "lease_id": job["leaseId"],
        "fencing_epoch": job["fencingEpoch"],
    }


def _code(code: bytes) -> str:
    if not isinstance(code, bytes) or not 0 < len(code) <= 256 * 1024 or b"\0" in code:
        raise ValueError("只接受不超过 256 KiB 的 UTF-8 求解程序")
    code.decode("utf-8")
    return results.digest(code)


class KaggleJobs:
    """One private batch queue per campaign, separate from the Dawn coordinator."""

    def __init__(self, team: str, project: str, campaign: str):
        self.team, self.project, self.campaign = team, project, campaign
        self.root = campaigns._root(team, project, campaign) / "cpu"
        self._view()
        self.root.mkdir(mode=0o700, exist_ok=True)
        self.ledger = ResearchLedgerService(self.root / "ledger.sqlite3")
        self.batch = ResearchBatchService(
            self.root / "batch.sqlite3",
            self.root / "artifacts",
            self.root / "staging",
            ledger=self.ledger,
            busy_timeout_ms=5000,
            max_artifact_bytes=squares.MAX_BYTES,
        )

    def _view(self):
        return campaigns.get_campaign(self.team, self.project, self.campaign)

    def _job(self, job_id):
        campaigns._root(self.team, self.project, self.campaign)
        return self.batch.get_job(team_id=self.team, job_id=job_id)

    def _experiment(self, experiment_id):
        return self.ledger.get_experiment(
            team_id=self.team, experiment_id=experiment_id
        )

    def _baseline(self, view, checkpoint_job, restart_job):
        if not view.localScoring or not view.latest:
            raise ValueError("缺少经本地评测的初始布局")
        if checkpoint_job is not None:
            if restart_job is not None:
                raise ValueError("不能同时恢复检查点和重新开始")
            receipt, report = results.review(
                self.batch, self.ledger, self._job(checkpoint_job)
            )
            if (
                receipt["snapshotId"] != view.snapshotId
                or receipt["scoringKey"] != view.snapshot.scoring_key
            ):
                raise ValueError("检查点与课题不匹配")
            return "checkpoint", report
        if restart_job is not None:
            parent = self._job(restart_job)
            if parent["status"] not in {"failed", "cancelled"}:
                raise ValueError("只有已失败或取消的作业可重新开始")
            return "restart", view.latest
        return "fresh", view.latest

    def plan(
        self,
        code: bytes,
        *,
        seed: int = 0,
        limits: cpu.Limits = _DEFAULT_LIMITS,
        checkpoint_job: str | None = None,
        restart_job: str | None = None,
    ) -> dict:
        """The caller must submit this exact specification to the research ledger."""
        view = self._view()
        mode, report = self._baseline(view, checkpoint_job, restart_job)
        if type(seed) is not int or not 0 <= seed < 2**31:
            raise ValueError("随机种子无效")
        return {
            "task": _WORKER,
            "teamId": self.team,
            "researchProjectId": self.project,
            "campaignId": self.campaign,
            "snapshotId": view.snapshotId,
            "scoringKey": view.snapshot.scoring_key,
            "evaluator": squares.EVALUATOR,
            "initialLayoutSha256": report.csvSha256,
            "covered": results.covered(report),
            "codeSha256": _code(code),
            "seed": seed,
            "limits": limits.model_dump(),
            "solver": "reviewed"
            if code == Path(replay_67.__file__).read_bytes()
            else "generated",
            "mode": mode,
            "parentJobId": checkpoint_job or restart_job,
        }

    def _prepare(self, experiment, code):
        plan = experiment["spec"]
        rnd = self.ledger.get_round(team_id=self.team, round_id=experiment["roundId"])
        if experiment["status"] != "approved" or rnd["status"] != "running":
            raise ValueError("需要已批准的实验和运行中的轮次")
        checkpoint = (
            plan.get("parentJobId") if plan.get("mode") == "checkpoint" else None
        )
        restart = plan.get("parentJobId") if plan.get("mode") == "restart" else None
        limits = cpu.Limits.model_validate(plan.get("limits"))
        expected = self.plan(
            code,
            seed=plan.get("seed"),
            limits=limits,
            checkpoint_job=checkpoint,
            restart_job=restart,
        )
        if sha256_hex(expected) != experiment["specDigest"] or plan != expected:
            raise ValueError("代码、初始解、快照或预算与审批不一致")
        if checkpoint:
            receipt = self.receipt(checkpoint)
            data = self.batch.read_artifact(
                team_id=self.team,
                job_id=checkpoint,
                artifact_id=receipt["csvArtifactId"],
            )
        else:
            data = (
                self.root.parent / "candidates" / (plan["initialLayoutSha256"] + ".csv")
            ).read_bytes()
        if results.digest(data) != plan["initialLayoutSha256"]:
            raise ValueError("初始解摘要不匹配")
        return limits, data

    def _create(self, experiment_id, experiment, action):
        plan = experiment["spec"]
        created = self.batch.create_job(
            team_id=self.team,
            actor=EXECUTOR,
            idempotency_key=action.name,
            experiment_id=experiment_id,
            expected_experiment_revision=experiment["revision"],
            code_commit="sha256:" + plan["codeSha256"],
            entrypoint="/solver.py",
            environment_fingerprint={
                "runtime": "linux-cpython3.12-bwrap-v1",
                "network": False,
            },
            config=plan,
            data_version=plan["snapshotId"],
            seed=plan["seed"],
            base_checkpoint_hash=plan["initialLayoutSha256"],
            resource_budget={"cpuCores": 1, "gpuCount": 0, **plan["limits"]},
            expected_outputs=[
                {"kind": k, "mediaType": v, "required": True}
                for k, v in results.OUTPUTS.items()
            ],
            failure_criteria={
                "independentEvaluator": squares.EVALUATOR,
                "preserveCoverage": True,
            },
        )
        atomic_write_json(action, {"jobId": created["jobId"]}, strict_replace=True)
        return self._job(created["jobId"])

    def dispatch(self, experiment_id: str, code: bytes) -> dict:
        return self.dispatch_group([(experiment_id, code)])[0]

    def dispatch_group(self, plans):
        """Stage both approved inputs before either detached CPU unit starts."""
        if not 1 <= len(plans) <= 2 or len({exp for exp, _ in plans}) != len(plans):
            raise ValueError("每批只能派发一到两个不同实验")
        with inter_process_lock(self.root / "dispatch", timeout_s=30):
            prepared = [self._admit(exp, code) for exp, code in plans]
            return [self._start(*entry) for entry in prepared]

    def _admit(self, experiment_id, code):
        action = self.root / "actions" / sha256_hex({"experiment": experiment_id})
        campaigns._root(self.team, self.project, self.campaign)
        experiment = self._experiment(experiment_id)
        job = None
        if action.exists():
            job = self._job(json.loads(action.read_bytes())["jobId"])
            plan = results.validate_spec(job, experiment)
            if (
                job["experimentId"] != experiment_id
                or _code(code) != plan["codeSha256"]
            ):
                raise ValueError("重放的实验与原作业不一致")
            if job["status"] != "queued" or job["attemptCount"]:
                return job, None, None, None
        limits, data = self._prepare(experiment, code)
        job = job or self._create(experiment_id, experiment, action)
        results.validate_spec(job, experiment)
        return job, limits, code, data

    def _start(self, job, limits, code, data):
        if limits is None:
            return job
        with self._lock(job):
            current = self._job(job["jobId"])
            if current["status"] != "queued" or current["attemptCount"]:
                return current
            self.batch.register_worker(
                team_id=self.team,
                worker_id=_WORKER,
                actor=EXECUTOR,
                capabilities=[_WORKER],
                lease_ttl_ms=600_000,
            )
            claimed = self.batch.claim_job(
                team_id=self.team, job_id=job["jobId"], worker_id=_WORKER
            )
            return self._launch(claimed, limits, code, data)

    def _lock(self, job):
        return inter_process_lock(self.root / "locks" / job["specHash"], timeout_s=90)

    def _paths(self, job):
        key = sha256_hex(
            {
                "root": str(self.root.resolve()),
                "jobId": job["jobId"],
                "spec": job["specHash"],
            }
        )
        return self.root / "attempts" / key, "vibe-kg-" + key[:40] + ".service"

    def _launch(self, job, limits, code, data):
        folder, unit = self._paths(job)
        path = folder / "work"
        try:
            path.mkdir(parents=True, mode=0o700)
            (path / "layout.csv").write_bytes(data)
            (path / "solver.py").write_bytes(code)
            (path / "submission.csv").touch(mode=0o600, exist_ok=False)
            atomic_write_json(
                path / "parameters.json",
                {"seed": job["spec"]["seed"]},
                strict_replace=True,
            )
            # Persist the fence before spawning. Never infer ownership from the latest lease.
            attempt = {"epoch": job["fencingEpoch"], "invocation": None}
            atomic_write_json(folder / "attempt.json", attempt, strict_replace=True)
            cpu.launch(unit, path, limits)
            state = cpu.inspect_unit(unit)
            if not state.invocation:
                raise cpu.Unavailable("未找到执行进程")
            attempt["invocation"] = state.invocation
            atomic_write_json(folder / "attempt.json", attempt, strict_replace=True)
        except (cpu.Unavailable, OSError) as exc:
            reason = (
                "resource_exhausted"
                if isinstance(exc, cpu.CapacityExceeded)
                else "sandbox_unavailable"
            )
            return self._fail(job, reason)
        campaigns._event(
            self.campaign,
            "solver_started",
            "succeeded",
            jobId=job["jobId"],
            mode=job["spec"]["config"]["mode"],
        )
        return job

    def _cleanup(self, job):
        folder, unit = self._paths(job)
        if not folder.is_dir():
            return
        if (folder / "attempt.json").is_file() and job[
            "failureCode"
        ] != "lost_invocation":
            try:
                cpu.stop(unit)
            except cpu.Unavailable:
                # Keep the private staging directory until a later poll confirms cleanup.
                campaigns._event(
                    self.campaign,
                    "solver_cleanup_pending",
                    "failed",
                    jobId=job["jobId"],
                )
                return
        shutil.rmtree(folder)

    def _fail(self, job, reason, detail=None):
        failed = self.batch.fail_job(
            **_fence(job), failure_code=reason, failure_reason=detail or reason
        )
        campaigns._event(
            self.campaign, "solver_failed", "failed", jobId=job["jobId"], reason=reason
        )
        self._cleanup(failed)
        return failed

    def cancel(self, job_id: str) -> dict:
        with self._lock(self._job(job_id)):
            job = self.batch.cancel_job(
                team_id=self.team, job_id=job_id, actor=EXECUTOR
            )
            self._cleanup(job)
            campaigns._event(
                self.campaign, "solver_cancelled", "succeeded", jobId=job_id
            )
            return job

    def _finish(self, job):
        self._cleanup(job)
        if job["status"] == "succeeded":
            results.verified(self.batch, job)
            results.validate_spec(job, self._experiment(job["experimentId"]))
            job = self.batch.reconcile_job_ledger(
                team_id=self.team, job_id=job["jobId"]
            )
        return job

    def poll(self, job_id: str) -> dict:
        """Reattach or collect, including after process restart. Never launch here."""
        with self._lock(self._job(job_id)):
            job = self._job(job_id)
            if job["status"] in _TERMINAL:
                return self._finish(job)
            if job["status"] != "running":
                if job["attemptCount"]:
                    reclaimed = self.batch.claim_job(
                        team_id=self.team, worker_id=_WORKER, job_id=job_id
                    )
                    return self._fail(reclaimed, "lease_released")
                return job
            folder, unit = self._paths(job)
            try:
                attempt = json.loads((folder / "attempt.json").read_bytes())
            except (FileNotFoundError, ValueError):
                return self._fail(job, "missing_attempt")
            if (
                not isinstance(attempt, dict)
                or "epoch" not in attempt
                or "invocation" not in attempt
            ):
                return self._fail(job, "missing_attempt")
            if attempt["epoch"] != job["fencingEpoch"] or job["workerId"] != _WORKER:
                raise ResearchBatchLeaseError(
                    "旧运行不能交付给新租约", reason="stale_epoch", job_id=job_id
                )
            try:
                self.batch.heartbeat(**_fence(job))
            except ResearchBatchLeaseError as exc:
                if exc.reason != "lease_expired":
                    raise
                reclaimed = self.batch.claim_job(
                    team_id=self.team, worker_id=_WORKER, job_id=job_id
                )
                return self._fail(reclaimed, "lease_expired")
            state = cpu.inspect_unit(unit)
            if state.status == "missing" or attempt["invocation"] not in (
                None,
                state.invocation,
            ):
                return self._fail(job, "lost_invocation")
            if state.status == "running":
                return self._job(job_id)
            if state.status != "done":
                return self._fail(job, state.status)
            return self._collect(job, folder, state)

    def _collect(self, job, folder, state):
        try:
            experiment = self._experiment(job["experimentId"])
            plan = results.validate_spec(job, experiment)
            if experiment["status"] not in {"approved", "running"}:
                return self._fail(job, "experiment_closed")
            view = self._view()
            if (
                not view.localScoring
                or view.snapshotId != plan["snapshotId"]
                or view.snapshot.scoring_key != plan["scoringKey"]
            ):
                return self._fail(job, "stale_snapshot")
            path = folder / "work" / "submission.csv"
            if (
                path.is_symlink()
                or not path.is_file()
                or path.stat().st_size > squares.MAX_BYTES
            ):
                raise ValueError("输出文件无效")
            from core.research.kaggle.algorithm_driver import diagnostic

            data = path.read_bytes()
            if hint := diagnostic(data):
                return self._fail(job, "invalid_output", hint)
            completed = results.publish(self.batch, job, _fence(job), data, state)
        except squares.CandidateError as exc:
            return self._fail(job, "invalid_output", str(exc)[:180])
        except ResearchBatchConflictError as exc:
            if exc.reason != "artifact_kind_conflict":
                raise
            return self._fail(job, "artifact_conflict")
        except (
            FileNotFoundError,
            PermissionError,
            IsADirectoryError,
            ValueError,
            ResearchBatchArtifactError,
            campaigns.CampaignConflict,
        ):
            return self._fail(job, "invalid_output")
        campaigns._event(
            self.campaign,
            "solver_evaluated",
            "succeeded",
            jobId=job["jobId"],
            manifest=completed["artifactManifestHash"],
        )
        return self._finish(completed)

    def receipt(self, job_id: str) -> dict:
        return results.review(self.batch, self.ledger, self._job(job_id))[0]
