"""Regression coverage for R3 background ledger reconciliation pagination."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from core.web.services.research_r3_runtime import ResearchR3Runtime

TEAM_ID = "team-r3-reconcile-pagination"
WORKER_ID = "reconcile-worker"
WORKER_ACTOR_ID = "reconcile-worker-actor"
PAGE_SIZE = 100


def _succeeded_job(
    index: int,
    *,
    start_status: str = "synced",
    submit_status: str = "synced",
) -> dict[str, Any]:
    return {
        "teamId": TEAM_ID,
        "jobId": f"job-{index:04d}",
        "status": "succeeded",
        "createdAt": "2026-01-01T00:00:00.000Z",
        "spec": {"config": {"coordinator": {"operationId": f"op-{index:04d}"}}},
        "ledgerSync": {
            "start": {"status": start_status},
            "submit": {"status": submit_status},
        },
    }


class _PagingBatch:
    def __init__(self, jobs: list[dict[str, Any]]) -> None:
        self._jobs = list(jobs)
        self.requests: list[tuple[str | None, int, str | None]] = []

    def get_worker(self, *, team_id: str, worker_id: str) -> dict[str, Any]:
        return {"actorId": WORKER_ACTOR_ID, "active": False}

    def expire_leases(self, *, team_id: str) -> list[dict[str, Any]]:
        return []

    def list_jobs(
        self,
        *,
        team_id: str,
        status: str | None = None,
        limit: int = 100,
        after_job_id: str | None = None,
    ) -> list[dict[str, Any]]:
        assert team_id == TEAM_ID
        self.requests.append((status, limit, after_job_id))
        ordered = sorted(
            self._jobs, key=lambda item: (item["createdAt"], item["jobId"])
        )
        if status is not None:
            ordered = [item for item in ordered if item["status"] == status]
        if after_job_id is not None:
            cursor_index = next(
                (
                    index
                    for index, item in enumerate(ordered)
                    if item["jobId"] == after_job_id
                ),
                None,
            )
            assert cursor_index is not None, f"unknown job cursor: {after_job_id}"
            ordered = ordered[cursor_index + 1 :]
        return [self._snapshot(item) for item in ordered[:limit]]

    @staticmethod
    def _snapshot(job: dict[str, Any]) -> dict[str, Any]:
        return {
            "jobId": job["jobId"],
            "status": job["status"],
            "spec": job["spec"],
            "ledgerSync": {
                "start": dict(job["ledgerSync"]["start"]),
                "submit": dict(job["ledgerSync"]["submit"]),
            },
        }

    def add_unsynced_job(self, index: int) -> None:
        self._jobs.append(
            _succeeded_job(index, start_status="failed", submit_status="pending")
        )

    def mark_synced(self, job_id: str) -> None:
        job = next(item for item in self._jobs if item["jobId"] == job_id)
        job["ledgerSync"]["start"]["status"] = "synced"
        job["ledgerSync"]["submit"]["status"] = "synced"

    def is_synced(self, job_id: str) -> bool:
        job = next(item for item in self._jobs if item["jobId"] == job_id)
        sync = job["ledgerSync"]
        return (
            sync["start"]["status"] == "synced"
            and sync["submit"]["status"] == "synced"
        )


class _RecordingCoordinator:
    def __init__(
        self, batch: _PagingBatch, *, fail_once_job_id: str | None = None
    ) -> None:
        self._batch = batch
        self._fail_once_job_id = fail_once_job_id
        self._failed_job_ids: set[str] = set()
        self.calls: list[tuple[str, str, str]] = []

    def reconcile_job_ledger(
        self, *, team_id: str, operation_id: str, job_id: str
    ) -> dict[str, Any]:
        self.calls.append((team_id, operation_id, job_id))
        if job_id == self._fail_once_job_id and job_id not in self._failed_job_ids:
            self._failed_job_ids.add(job_id)
            raise RuntimeError("transient ledger sync failure")
        self._batch.mark_synced(job_id)
        return {}


def _runtime_for(
    batch: _PagingBatch, coordinator: _RecordingCoordinator
) -> ResearchR3Runtime:
    runtime = ResearchR3Runtime(
        SimpleNamespace(
            team_ids=[TEAM_ID],
            worker_id=WORKER_ID,
            worker_actor_id=WORKER_ACTOR_ID,
            lease_ttl_ms=5_000,
            poll_interval_seconds=0.05,
        )
    )
    runtime._contexts[TEAM_ID] = SimpleNamespace(
        team_id=TEAM_ID,
        batch=batch,
        coordinator=coordinator,
    )
    return runtime


def test_reconcile_succeeded_crosses_pages_and_retries_after_wrap() -> None:
    jobs = [_succeeded_job(index) for index in range(1, 251)]
    jobs[202] = _succeeded_job(203, start_status="failed")
    jobs[228] = _succeeded_job(229, submit_status="failed")
    jobs[249] = _succeeded_job(250, start_status="pending", submit_status="pending")
    batch = _PagingBatch(jobs)
    coordinator = _RecordingCoordinator(batch, fail_once_job_id="job-0229")
    runtime = _runtime_for(batch, coordinator)

    runtime.tick_once(team_id=TEAM_ID)
    runtime.tick_once(team_id=TEAM_ID)
    assert coordinator.calls == []
    assert batch.requests == [
        ("succeeded", PAGE_SIZE, None),
        ("succeeded", PAGE_SIZE, "job-0100"),
    ]

    runtime.tick_once(team_id=TEAM_ID)
    assert coordinator.calls == [
        (TEAM_ID, "op-0203", "job-0203"),
        (TEAM_ID, "op-0229", "job-0229"),
        (TEAM_ID, "op-0250", "job-0250"),
    ]
    assert "RuntimeError: transient ledger sync failure" in runtime.status()["lastError"]
    assert not batch.is_synced("job-0229")
    assert batch.is_synced("job-0203")
    assert batch.is_synced("job-0250")
    assert batch.requests[-1] == ("succeeded", PAGE_SIZE, "job-0200")

    batch.add_unsynced_job(251)
    for _ in range(3):
        runtime.tick_once(team_id=TEAM_ID)
    assert coordinator.calls[3:] == [
        (TEAM_ID, "op-0229", "job-0229"),
        (TEAM_ID, "op-0251", "job-0251"),
    ]
    assert batch.is_synced("job-0229")
    assert batch.is_synced("job-0251")
    assert batch.requests[3:] == [
        ("succeeded", PAGE_SIZE, None),
        ("succeeded", PAGE_SIZE, "job-0100"),
        ("succeeded", PAGE_SIZE, "job-0200"),
    ]

    runtime.tick_once(team_id=TEAM_ID)
    assert len(coordinator.calls) == 5
    assert batch.requests[-1] == ("succeeded", PAGE_SIZE, None)
