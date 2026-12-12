"""Mentor event stream contract against isolated Workflow Ledger databases."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from core.research.mentor_ledger import MentorLedger
from core.research.workflow.ledger import (
    IdempotencyConflictError,
    RunVersionConflictError,
    WorkflowLedgerStore,
)


def test_reopens_committed_events_from_workflow_ledger(tmp_path: Path) -> None:
    ledger = MentorLedger(tmp_path, "dawn-run")
    try:
        assert ledger.events() == []
        ledger.append("brief", "task_queued", {"question": "模型？", "priority": 1}, expected=0)
        ledger.append("receipt", "task_reviewed", {"status": "accepted"}, expected=1)
    finally:
        ledger.close()

    store = WorkflowLedgerStore(tmp_path / "mentor-workflow.sqlite3")
    store.open()
    try:
        run = store.get_run("dawn-run")
        assert run is not None
        assert (run.workflow_id, run.run_version, run.last_event_sequence) == (
            "dawn-research-mentor", 3, 2
        )
        assert [event.event_type for event in store.list_events("dawn-run")] == [
            "task_queued", "task_reviewed"
        ]
    finally:
        store.close()

    reopened = MentorLedger(tmp_path, "dawn-run")
    try:
        reopened.append("brief", "task_queued", {"priority": 1, "question": "模型？"}, expected=0)
        assert reopened.events() == [
            {"key": "brief", "kind": "task_queued", "data": {"question": "模型？", "priority": 1}},
            {"key": "receipt", "kind": "task_reviewed", "data": {"status": "accepted"}},
        ]
        with pytest.raises(IdempotencyConflictError):
            reopened.append("brief", "task_queued", {"priority": 2}, expected=0)
        with pytest.raises(IdempotencyConflictError):
            reopened.append("brief", "task_reviewed", {"priority": 1, "question": "模型？"}, expected=2)
        with pytest.raises(RunVersionConflictError):
            reopened.append("answer", "task_reviewed", {}, expected=1)
        reopened.append("answer", "task_reviewed", {}, expected=2)
        assert [event["key"] for event in reopened.events()] == ["brief", "receipt", "answer"]
    finally:
        reopened.close()


def test_same_key_is_independent_per_root_and_run(tmp_path: Path) -> None:
    ledgers = [
        MentorLedger(tmp_path / "project-a", "run-1"),
        MentorLedger(tmp_path / "project-a", "run-2"),
        MentorLedger(tmp_path / "project-b", "run-1"),
    ]
    try:
        for index, ledger in enumerate(ledgers):
            ledger.append("brief", "task_queued", {"index": index}, expected=0)
        for index, ledger in enumerate(ledgers):
            assert ledger.events() == [
                {"key": "brief", "kind": "task_queued", "data": {"index": index}}
            ]
    finally:
        for ledger in ledgers:
            ledger.close()


def test_one_writer_wins_at_the_same_expected_count(tmp_path: Path) -> None:
    ledgers = [MentorLedger(tmp_path, "dawn-run") for _ in range(2)]
    barrier = Barrier(2)

    def append(index: int) -> str | None:
        barrier.wait(timeout=5)
        key = f"task-{index}"
        try:
            ledgers[index].append(key, "task_queued", {}, expected=0)
        except RunVersionConflictError:
            return None
        return key

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(append, range(2)))
        assert results.count(None) == 1
        winner = next(key for key in results if key is not None)
        expected_events = [{"key": winner, "kind": "task_queued", "data": {}}]
        assert ledgers[0].events() == ledgers[1].events() == expected_events
    finally:
        for ledger in ledgers:
            ledger.close()
