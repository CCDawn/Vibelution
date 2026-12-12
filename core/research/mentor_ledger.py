"""Persistence for research mentor runs backed by the Workflow Ledger."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from .workflow.ledger import (
    EventRecord,
    IdempotencyConflictError,
    RunRecord,
    RunVersionConflictError,
    WorkflowLedgerConflictError,
    WorkflowLedgerStore,
    WorkflowLedgerUnitOfWork,
)
from .workflow.ledger.repository import WorkflowLedgerRepository

_WORKFLOW_ID = "dawn-research-mentor"


class MentorLedger:
    """A durable event stream for one mentor run."""

    def __init__(self, root: Path, run_id: str) -> None:
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("run_id must be a non-empty string")
        self._run_id = run_id
        self._store = WorkflowLedgerStore(root / "mentor-workflow.sqlite3")
        try:
            self._store.open()
            self._store.submit(self._open_run, force_flush=True).result()
        except BaseException:
            self._store.close()
            raise

    def _open_run(self, uow: WorkflowLedgerUnitOfWork) -> None:
        repository = uow.repository
        existing = repository.get_run(self._run_id)
        if existing is not None:
            if existing.workflow_id != _WORKFLOW_ID or existing.team_id != _WORKFLOW_ID:
                raise WorkflowLedgerConflictError("mentor_run_conflict", self._run_id)
            return

        now_ms = time.time_ns() // 1_000_000
        repository.insert_run(
            RunRecord(
                run_id=self._run_id,
                team_id=_WORKFLOW_ID,
                workflow_id=_WORKFLOW_ID,
                workflow_version_id="1",
                thread_id=self._run_id,
                project_id="dawn",
                question_id=self._run_id,
                status="created",
                run_version=1,
                last_event_sequence=0,
                input_snapshot_json="{}",
                input_snapshot_hash=hashlib.sha256(b"{}").hexdigest(),
                safety_limits_json="{}",
                binding_snapshot_set_id=_WORKFLOW_ID,
                active_node_id=None,
                parent_run_id=None,
                forked_from_checkpoint_id=None,
                completion_kind=None,
                terminal_reason=None,
                blocked_problem_json=None,
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
                completed_at_ms=None,
            )
        )

    def events(self) -> list[dict[str, Any]]:
        """Read the entire committed event stream in sequence order."""

        def read(repository: WorkflowLedgerRepository) -> list[dict[str, Any]]:
            last_sequence = repository.latest_event_sequence(self._run_id)
            records = repository.list_events(self._run_id, limit=last_sequence)
            events = []
            for record in records:
                payload = json.loads(record.payload_json)
                events.append({
                    "key": payload["key"],
                    "kind": record.event_type,
                    "data": payload["data"],
                })
            return events

        return self._store.read(read)

    def append(self, key: str, kind: str, data: dict[str, Any], expected: int) -> None:
        """Append at the expected event count, or acknowledge an identical retry."""
        if not isinstance(key, str) or not key.strip():
            raise ValueError("key must be a non-empty string")
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError("kind must be a non-empty string")
        if not isinstance(data, dict):
            raise TypeError("data must be a JSON object")
        if type(expected) is not int or expected < 0:
            raise ValueError("expected must be a non-negative integer")

        payload_json = json.dumps({"key": key, "data": data}, sort_keys=True, allow_nan=False)
        key_bytes = json.dumps([self._run_id, key]).encode("ascii")
        event_id = f"mentor-{hashlib.sha256(key_bytes).hexdigest()}"

        def write(uow: WorkflowLedgerUnitOfWork) -> None:
            repository = uow.repository
            existing = repository.get_event_by_id(event_id)
            if existing is not None:
                if existing.event_type != kind or existing.payload_json != payload_json:
                    raise IdempotencyConflictError()
                return

            now_ms = time.time_ns() // 1_000_000
            # A new run has version 1 and zero events. Each append advances both by one.
            bumped = repository.bump_run_version(
                self._run_id, _WORKFLOW_ID, expected + 1, event_count=1, now_ms=now_ms
            )
            if bumped is None:
                raise RunVersionConflictError("expected mentor event count is stale")

            run_version, sequence = bumped
            if repository.get_run(self._run_id).status == "created":
                repository.update_run_status(self._run_id, _WORKFLOW_ID, "running", now_ms)
            if kind == "research_finished":
                repository.update_run_status(
                    self._run_id, _WORKFLOW_ID, "succeeded", now_ms, completion_kind="completed"
                )
            repository.insert_event(
                EventRecord(
                    run_id=self._run_id,
                    sequence=sequence,
                    event_id=event_id,
                    run_version=run_version,
                    event_type=kind,
                    actor_json='{"actorType":"system","actorId":"dawn-research-mentor"}',
                    correlation_id=event_id,
                    causation_id=None,
                    payload_json=payload_json,
                    occurred_at_ms=now_ms,
                )
            )

        self._store.submit(write, force_flush=True).result()

    def close(self) -> None:
        self._store.close()
