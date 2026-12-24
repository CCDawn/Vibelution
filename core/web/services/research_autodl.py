"""Dawn GPU jobs use the R1 experiment ledger and R3 batch semantics, with a
separate queue so the synthetic CPU worker can never consume cloud work.

Only job specifications and receipts cross this boundary. There is no provider
credential, shell, payment approval or power-control privilege in the web app.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from core.web.services import research_r3_runtime
from core.web.services.research_batch_service import (
    ResearchBatchConflictError,
    ResearchBatchService,
)
from core.web.services.research_ledger_service import Actor, ResearchLedgerService, Role

WORKER = "msa2-autodl"
REPORT = "dawn-gpu-report"
ENTRYPOINT = "dawn-p13"
JSON = "application/json"


class AutoDLJobs:
    def __init__(self, team_id: str):
        cfg = research_r3_runtime.load_research_r3_runtime_config()
        paths = research_r3_runtime.resolve_research_r3_storage_paths(
            team_id, data_dir=cfg.data_dir, artifact_dir=cfg.artifact_dir
        )
        self.team = team_id
        self.ledger = ResearchLedgerService(paths.ledger_database)
        self.batch = ResearchBatchService(
            paths.team_root / "autodl.sqlite3",
            paths.artifact_store / "autodl",
            paths.staging / "autodl",
            ledger=self.ledger,
        )

    def enqueue(
        self,
        actor: Actor,
        *,
        experiment_id: str,
        revision: int,
        commit: str,
        checkpoint: str,
        data: str,
        seed: int,
        resources: dict[str, Any],
    ) -> dict[str, Any]:
        # One immutable job per experiment revision. Parallel arms have their own
        # experiment IDs so an early finish cannot submit sibling arms for review.
        return self.batch.create_job(
            team_id=self.team,
            actor=actor,
            idempotency_key=f"autodl-{experiment_id}-{revision}",
            experiment_id=experiment_id,
            expected_experiment_revision=revision,
            code_commit=commit,
            entrypoint=ENTRYPOINT,
            environment_fingerprint={"image": resources["image"]},
            config={"provider": "autodl", "scheduler": "msa2"},
            data_version=data,
            base_checkpoint_hash=checkpoint,
            seed=seed,
            resource_budget=resources,
            expected_outputs=[{"kind": REPORT, "mediaType": JSON, "required": True}],
            failure_criteria={"missingReport": True, "invalidDigest": True},
        )

    def get(self, job_id: str) -> dict[str, Any]:
        return self.batch.get_job(team_id=self.team, job_id=job_id)

    def _eligible(self, job_id: str) -> dict[str, Any]:
        job = self.get(job_id)
        experiment = self.ledger.get_experiment(
            team_id=self.team, experiment_id=job["experimentId"]
        )
        if (
            job["status"] != "queued"
            or experiment["status"] not in ("approved", "running")
            or experiment["revision"] != job["experimentRevision"]
        ):
            raise ResearchBatchConflictError(
                "job or experiment changed", reason="not_eligible"
            )
        return job

    def quote_request(self, job_ids: list[str]) -> dict[str, Any]:
        if len(set(job_ids)) != len(job_ids):
            raise ValueError("duplicate job")
        jobs = [self._eligible(job_id) for job_id in sorted(job_ids)]
        if len({job["experimentId"] for job in jobs}) != len(jobs):
            raise ValueError("duplicate experiment")
        digest = hashlib.sha256(
            json.dumps(
                [(job["jobId"], job["specHash"]) for job in jobs], separators=(",", ":")
            ).encode()
        ).hexdigest()
        return {
            "schema_version": 1,
            "team_id": self.team
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}", self.team)
            else hashlib.sha256(self.team.encode()).hexdigest(),
            "batch_id": digest,
            "jobs": [
                {
                    "job_id": job["jobId"],
                    "experiment_spec_summary": job["specHash"],
                    **job["spec"]["resourceBudget"],
                }
                for job in jobs
            ],
        }

    def claim(self, job_id: str, spec_hash: str, quote_digest: str) -> dict[str, Any]:
        # An expired lease can only be reclaimed for the same quoted work.
        # A crash does not authorize another quote or a new rental.
        job = self.get(job_id)
        worker = f"{WORKER}-{quote_digest}"
        if job["specHash"] != spec_hash:
            raise ResearchBatchConflictError("spec changed", reason="spec_hash")
        if job["status"] == "queued":
            self._eligible(job_id)
        elif job["status"] != "running" or job["workerId"] != worker:
            raise ResearchBatchConflictError(
                "job or quote changed", reason="not_eligible"
            )
        else:
            experiment = self.ledger.get_experiment(
                team_id=self.team, experiment_id=job["experimentId"]
            )
            if experiment["status"] != "running":
                raise ResearchBatchConflictError(
                    "experiment closed", reason="not_eligible"
                )
        self.batch.register_worker(
            team_id=self.team,
            worker_id=worker,
            actor=Actor(WORKER, Role.EXECUTOR),
            capabilities=["autodl"],
            lease_ttl_ms=120_000,
        )
        self.batch.claim_job(team_id=self.team, job_id=job_id, worker_id=worker)
        return self.batch.reconcile_job_ledger(team_id=self.team, job_id=job_id)

    def report(self, job_id: str) -> dict[str, Any]:
        if self.get(job_id)["status"] != "succeeded":
            raise ResearchBatchConflictError("job not complete", reason="no_report")
        artifacts = self.batch.list_artifacts(team_id=self.team, job_id=job_id)
        item = next(obj for obj in artifacts if obj["kind"] == REPORT)
        return json.loads(
            self.batch.read_artifact(
                team_id=self.team, job_id=job_id, artifact_id=item["artifactId"]
            )
        )

    def finish(self, fence: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
        job_id = fence["job_id"]
        job = self.get(job_id)
        if (
            report["specHash"] != job["specHash"]
            or f"{WORKER}-{report['quoteDigest']}" != job["workerId"]
        ):
            raise ResearchBatchConflictError("spec changed", reason="spec_hash")
        receipt = {"teamId": self.team, "jobId": job_id, **report}
        self.batch.publish_artifact(
            **fence,
            kind=REPORT,
            media_type=JSON,
            source=json.dumps(receipt, sort_keys=True, allow_nan=False).encode(),
        )
        self.batch.complete_job(**fence)
        return self.batch.reconcile_job_ledger(team_id=self.team, job_id=job_id)
