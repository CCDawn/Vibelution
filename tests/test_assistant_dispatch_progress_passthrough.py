"""Tests for bounded dispatch receipt progress validation and passthrough."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import anyio
import pytest

from core.assistant_runtime import dispatch as dispatch_mod
from core.assistant_runtime.actions import bind_actions, execute_action, unbind_actions
from core.assistant_runtime.dispatch import (
    DispatchService,
    _RECEIPT_FIELDS,
    _extract_receipt,
    _sanitize_receipt_progress,
)
from core.external_agent.contracts import TASK_TERMINAL_STATUSES


_VALID_PROGRESS: dict[str, Any] = {
    "phase": "tool_calling",
    "activeToolName": "mcp:repo.grep-search_v2",
    "completedToolCalls": 3,
    "lastActivityAt": "2026-12-01T10:00:05Z",
    "awaitingApproval": False,
}


def _base_receipt(
    *,
    task_id: str = "eat-1",
    status: str = "running",
    progress: Any = None,
    include_progress: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "taskId": task_id,
        "status": status,
        "effectivePermissionProfile": "read_only",
        "createdAt": "2026-12-01T10:00:00Z",
        "updatedAt": "2026-12-01T10:00:05Z",
        "completedAt": "2026-12-01T10:00:10Z" if status in TASK_TERMINAL_STATUSES else None,
        "resultSummary": "final output" if status in TASK_TERMINAL_STATUSES else "",
        "error": None,
        "pendingApprovals": [],
        "pollAfterMs": 0 if status in TASK_TERMINAL_STATUSES else 500,
        "shouldPoll": status not in TASK_TERMINAL_STATUSES,
        "guideUri": "vibelution://guide/mcp-managed-agent-gateway",
        "guideVersion": "0.3.3",
        "unexpectedExtra": "must-be-dropped",
    }
    if include_progress or progress is not None:
        payload["progress"] = progress
    return payload


class _SequenceProbe:
    """Fake backend client returning scripted task receipts across start/reconcile/heartbeat."""

    def __init__(
        self,
        *,
        start_receipt: dict[str, Any],
        get_receipts: list[dict[str, Any]],
    ) -> None:
        self.start_receipt = start_receipt
        self.get_receipts = list(get_receipts)
        self.get_index = 0
        self.capabilities: set[str] = set()
        self.calls: list[str] = []

    def factory(self, _project_root: Path, **_kwargs: Any):
        probe = self

        class Client:
            async def diagnostics(self) -> dict[str, Any]:
                probe.calls.append("diagnostics")
                return {"status": "healthy"}

            async def start_task(self, **kwargs: Any) -> dict[str, Any]:
                probe.calls.append("start")
                probe.capabilities.add(str(kwargs.get("client_request_id") or ""))
                return dict(probe.start_receipt)

            async def task_capability_present(self, *, client_request_id: str) -> bool:
                return str(client_request_id) in probe.capabilities

            async def heartbeat_task(self, *, task_id: str) -> dict[str, Any]:
                probe.calls.append(f"heartbeat:{task_id}")
                return {"taskId": task_id, "status": "running"}

            async def get_task(self, *, task_id: str) -> dict[str, Any]:
                probe.calls.append(f"get:{task_id}")
                idx = min(probe.get_index, len(probe.get_receipts) - 1)
                probe.get_index += 1
                return dict(probe.get_receipts[idx])

        return Client()


def _make_service(tmp_path: Path, probe: _SequenceProbe) -> DispatchService:
    project_root = tmp_path / "project"
    project_root.mkdir(exist_ok=True)
    return DispatchService(
        tmp_path / "profile",
        {"project-a": project_root},
        client_factory=probe.factory,
    )


def test_receipt_whitelist_includes_progress_and_accepts_valid_boundaries() -> None:
    assert "progress" in _RECEIPT_FIELDS

    for phase in ("thinking", "tool_calling", "answering", "awaiting_approval", "unknown"):
        candidate = {
            "phase": phase,
            "activeToolName": None,
            "completedToolCalls": 0,
            "lastActivityAt": None,
            "awaitingApproval": phase == "awaiting_approval",
        }
        cleaned = _sanitize_receipt_progress(candidate, status="running")
        assert cleaned == candidate

    max_tool_name = "a" * 80
    with_max_name = {
        "phase": "tool_calling",
        "activeToolName": max_tool_name,
        "completedToolCalls": 12,
        "lastActivityAt": "2026-12-01T10:00:05.123456+08:00",
        "awaitingApproval": False,
    }
    assert _sanitize_receipt_progress(with_max_name, status="running") == with_max_name


@pytest.mark.parametrize(
    "bad_progress",
    [
        "not-a-dict",
        123,
        [],
        None,
        # Missing field
        {
            "phase": "thinking",
            "activeToolName": None,
            "completedToolCalls": 0,
            "lastActivityAt": "2026-12-01T10:00:05Z",
        },
        # Extra field
        {**_VALID_PROGRESS, "thought": "leaked private chain of thought"},
        # Invalid phase
        {**_VALID_PROGRESS, "phase": "executing"},
        {**_VALID_PROGRESS, "phase": 1},
        # Invalid activeToolName
        {**_VALID_PROGRESS, "activeToolName": ""},
        {**_VALID_PROGRESS, "activeToolName": "."},
        {**_VALID_PROGRESS, "activeToolName": ".."},
        {**_VALID_PROGRESS, "activeToolName": "tool with space"},
        {**_VALID_PROGRESS, "activeToolName": "../escape"},
        {**_VALID_PROGRESS, "activeToolName": "x" * 81},
        {**_VALID_PROGRESS, "activeToolName": 42},
        # Invalid completedToolCalls (negative, bool, float, string)
        {**_VALID_PROGRESS, "completedToolCalls": -1},
        {**_VALID_PROGRESS, "completedToolCalls": True},
        {**_VALID_PROGRESS, "completedToolCalls": False},
        {**_VALID_PROGRESS, "completedToolCalls": 1.5},
        {**_VALID_PROGRESS, "completedToolCalls": "2"},
        # Invalid lastActivityAt
        {**_VALID_PROGRESS, "lastActivityAt": ""},
        {**_VALID_PROGRESS, "lastActivityAt": "not-a-timestamp"},
        {**_VALID_PROGRESS, "lastActivityAt": "2026-12-01"},
        {**_VALID_PROGRESS, "lastActivityAt": "2026-02-30T10:00:05Z"},
        {**_VALID_PROGRESS, "lastActivityAt": 1700000000},
        # Invalid awaitingApproval
        {**_VALID_PROGRESS, "awaitingApproval": 0},
        {**_VALID_PROGRESS, "awaitingApproval": "false"},
        {**_VALID_PROGRESS, "awaitingApproval": None},
        # Over 256-byte serialized budget
        {
            "phase": "awaiting_approval",
            "activeToolName": "t" * 80,
            "completedToolCalls": 10**60,
            "lastActivityAt": "2026-12-01T10:00:05.123456+00:00",
            "awaitingApproval": True,
        },
    ],
)
def test_invalid_progress_is_dropped_wholesale_without_affecting_other_receipt_fields(
    bad_progress: Any,
) -> None:
    payload = _base_receipt(status="running", progress=bad_progress, include_progress=True)
    receipt = _extract_receipt(payload)

    assert "progress" not in receipt
    assert "unexpectedExtra" not in receipt
    assert receipt["taskId"] == "eat-1"
    assert receipt["status"] == "running"
    assert receipt["effectivePermissionProfile"] == "read_only"
    assert receipt["pollAfterMs"] == 500
    assert receipt["shouldPoll"] is True
    assert receipt["guideUri"] == "vibelution://guide/mcp-managed-agent-gateway"
    assert receipt["guideVersion"] == "0.3.3"


@pytest.mark.parametrize("terminal_status", TASK_TERMINAL_STATUSES)
def test_terminal_receipts_never_retain_progress(terminal_status: str) -> None:
    payload = _base_receipt(
        status=terminal_status,
        progress=_VALID_PROGRESS,
        include_progress=True,
    )
    receipt = _extract_receipt(payload)

    assert "progress" not in receipt
    assert receipt["status"] == terminal_status
    assert receipt["resultSummary"] == "final output"
    assert receipt["shouldPoll"] is False


@pytest.mark.anyio
async def test_progress_persists_across_heartbeat_reconcile_and_clears_on_terminal(
    tmp_path: Path,
) -> None:
    step1 = {
        "phase": "thinking",
        "activeToolName": None,
        "completedToolCalls": 0,
        "lastActivityAt": "2026-12-01T10:00:01Z",
        "awaitingApproval": False,
    }
    step2 = {
        "phase": "tool_calling",
        "activeToolName": "read_file",
        "completedToolCalls": 2,
        "lastActivityAt": "2026-12-01T10:00:05Z",
        "awaitingApproval": False,
    }
    step3 = {
        "phase": "answering",
        "activeToolName": None,
        "completedToolCalls": 4,
        "lastActivityAt": "2026-12-01T10:00:09Z",
        "awaitingApproval": False,
    }
    probe = _SequenceProbe(
        start_receipt=_base_receipt(status="running", progress=step1),
        get_receipts=[
            _base_receipt(status="running", progress=step2),
            _base_receipt(status="running", progress=step3),
            _base_receipt(status="succeeded", progress=step3),
        ],
    )
    service = _make_service(tmp_path, probe)

    started = await service.dispatch(
        "project-a", agent_id="coder", task="inspect files", dispatch_id="disp-progress-1"
    )
    assert started["receipt"]["progress"] == step1

    # Heartbeat refreshes and persists the latest bounded 5-field progress to disk.
    hb_rows = await service.heartbeat()
    assert len(hb_rows) == 1
    assert hb_rows[0]["receipt"]["progress"] == step2
    stored_after_hb = json.loads(service._path("disp-progress-1").read_text(encoding="utf-8"))
    assert stored_after_hb["receipt"]["progress"] == step2
    assert set(stored_after_hb["receipt"]["progress"]) == {
        "phase",
        "activeToolName",
        "completedToolCalls",
        "lastActivityAt",
        "awaitingApproval",
    }
    assert service.list_dispatches()[0]["receipt"]["progress"] == step2

    # Reconcile updates and persists progress again.
    reconciled = await service.reconcile("disp-progress-1")
    assert reconciled["receipt"]["progress"] == step3
    stored_after_reconcile = json.loads(
        service._path("disp-progress-1").read_text(encoding="utf-8")
    )
    assert stored_after_reconcile["receipt"]["progress"] == step3

    # Transition to terminal clears progress from both returned receipt and persisted record.
    terminal = await service.reconcile("disp-progress-1")
    assert terminal["receipt"]["status"] == "succeeded"
    assert "progress" not in terminal["receipt"]
    assert terminal["receipt"]["resultSummary"] == "final output"
    stored_terminal = json.loads(service._path("disp-progress-1").read_text(encoding="utf-8"))
    assert "progress" not in stored_terminal["receipt"]

    # Patrol stale-terminal recheck (_refresh_batch with terminal_registry_generation)
    # also strips any progress returned on terminal payloads.
    patrol_rows = await service._refresh_batch(
        ["disp-progress-1"],
        include_terminal=True,
        terminal_registry_generation=service._registry_gate_generation,
    )
    assert len(patrol_rows) == 1
    assert patrol_rows[0]["receipt"]["status"] == "succeeded"
    assert "progress" not in patrol_rows[0]["receipt"]


@pytest.mark.anyio
async def test_wait_for_result_returns_updated_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orig_sleep = anyio.sleep

    async def fast_sleep(_seconds: float) -> None:
        await orig_sleep(0)

    monkeypatch.setattr(dispatch_mod.anyio, "sleep", fast_sleep)

    step1 = {
        "phase": "thinking",
        "activeToolName": None,
        "completedToolCalls": 0,
        "lastActivityAt": "2026-12-01T10:00:01Z",
        "awaitingApproval": False,
    }
    step2 = {
        "phase": "awaiting_approval",
        "activeToolName": "write_file",
        "completedToolCalls": 1,
        "lastActivityAt": "2026-12-01T10:00:04Z",
        "awaitingApproval": True,
    }
    probe = _SequenceProbe(
        start_receipt=_base_receipt(status="running", progress=step1),
        get_receipts=[_base_receipt(status="awaiting_approval", progress=step2)],
    )
    service = _make_service(tmp_path, probe)
    started = await service.dispatch(
        "project-a", agent_id="coder", task="check progress", dispatch_id="disp-wait-1"
    )
    assert started["receipt"]["progress"] == step1

    waited = await service.wait_for_result(started, 5.0)
    assert waited["receipt"]["status"] == "awaiting_approval"
    assert waited["receipt"]["progress"] == step2


@pytest.mark.asyncio
async def test_receipt_action_exposes_progress_and_describe_documents_fields(
    tmp_path: Path,
) -> None:
    probe = _SequenceProbe(
        start_receipt=_base_receipt(status="running", progress=_VALID_PROGRESS),
        get_receipts=[_base_receipt(status="running", progress=_VALID_PROGRESS)],
    )
    service = _make_service(tmp_path, probe)
    await service.dispatch(
        "project-a", agent_id="coder", task="check action", dispatch_id="disp-action-1"
    )

    bind_actions(service, asyncio.get_running_loop())
    try:
        contract = execute_action("describe", {"action": "receipt"})
        desc = contract["description"]
        for needle in (
            "receipt.progress",
            "phase",
            "activeToolName",
            "completedToolCalls",
            "lastActivityAt",
            "awaitingApproval",
        ):
            assert needle in desc

        result = await asyncio.to_thread(
            execute_action,
            "receipt",
            {"dispatch_id": "disp-action-1", "wait_for_result_seconds": 0},
        )
        assert result["receipt"]["status"] == "running"
        assert result["receipt"]["progress"] == _VALID_PROGRESS
        assert result["nextAction"]["action"] == "receipt"
    finally:
        unbind_actions(service)
