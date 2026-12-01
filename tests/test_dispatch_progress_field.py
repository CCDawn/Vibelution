from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from core.external_agent.contracts import GUIDE_URI, GUIDE_VERSION
from core.web.services.external_agent import service as external_agent_service
from core.web.services.external_agent.service import (
    ExternalAgentTaskService,
    ExternalAgentTaskServiceDependencies,
    _bound_progress_payload,
    default_dependencies,
)
from core.web.services.external_agent.store import ExternalAgentTaskStore
from core.web.services.session import live_output
from core.web.services.session.live_output import SessionLiveOutputState
from tests.test_external_agent_task_service import FakeRuntime, _service


_EXISTING_PUBLIC_TASK_KEYS = frozenset(
    {
        "taskId",
        "status",
        "effectivePermissionProfile",
        "createdAt",
        "updatedAt",
        "completedAt",
        "resultSummary",
        "error",
        "pendingApprovals",
        "pollAfterMs",
        "shouldPoll",
        "guideUri",
        "guideVersion",
    }
)
_ALLOWED_PROGRESS_KEYS = frozenset(
    {
        "phase",
        "activeToolName",
        "completedToolCalls",
        "lastActivityAt",
        "awaitingApproval",
    }
)


class _CountingRuntime(FakeRuntime):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.detail_calls = 0
        self.live_snapshots: dict[str, Any] = {}

    def get_detail(self, session_id: str, **_kwargs: Any) -> dict[str, Any] | None:
        self.detail_calls += 1
        return super().get_detail(session_id)

    def snapshot_live_output(self, session_id: str) -> Any | None:
        return self.live_snapshots.get(session_id)


def _make_service(
    tmp_path,
    runtime: _CountingRuntime,
    *,
    with_live_reader: bool = True,
) -> ExternalAgentTaskService:
    dependencies = ExternalAgentTaskServiceDependencies(
        list_agents=runtime.list_agents,
        get_agent=runtime.get_agent,
        active_team_lookup=runtime.active_team,
        create_session=runtime.create_session,
        submit_message=runtime.submit_message,
        get_session_detail=runtime.get_detail,
        list_approvals=runtime.list_approvals,
        resolve_approval=runtime.resolve_approval,
        stop_turn=runtime.stop_turn,
        record_event=runtime.record_event,
        snapshot_live_output=(
            runtime.snapshot_live_output if with_live_reader else None
        ),
    )
    return ExternalAgentTaskService(
        ExternalAgentTaskStore(tmp_path),
        dependencies=dependencies,
        operator_permission_ceiling="workspace_write",
        runtime_permission_ceiling="workspace_write",
        lease_seconds=30,
        approval_persist_enabled=True,
    )


def _start_task(
    service: ExternalAgentTaskService,
    *,
    request_id: str = "req-progress-1",
) -> dict[str, Any]:
    return service.start_task(
        owner_id="host-a",
        adapter_connection_id="conn-a",
        capabilities=set(),
        agent_id="coder",
        task="inspect repository state",
        permission_profile="read_only",
        client_request_id=request_id,
        title="progress check",
        runtime_revision="rev-1",
    )


def test_default_dependencies_wires_in_process_live_output_snapshot_reader() -> None:
    deps = default_dependencies()
    assert deps.snapshot_live_output is live_output.snapshot_session_live_output


def test_active_task_progress_prefers_live_snapshot_over_session_detail(tmp_path) -> None:
    runtime = _CountingRuntime()
    service = _make_service(tmp_path, runtime, with_live_reader=True)
    started = _start_task(service)
    record = service.store.get_task(started["taskId"])
    session_id = record["sessionId"]

    runtime.details[session_id] = {
        "sessionId": session_id,
        "phase": "running",
        "currentPhase": "thinking",
        "updatedAt": "2026-12-01T10:00:01Z",
        "messages": [],
    }
    runtime.live_snapshots[session_id] = SessionLiveOutputState(
        session_id=session_id,
        turn_id=record["turnId"],
        stage="working",
        thought="private chain of thought",
        tool_calls=[
            {"name": "read_file", "status": "done"},
            {"name": "mcp:repo.grep-search_v2", "status": "running"},
        ],
        updated_at="2026-12-01T10:00:05Z",
    )

    receipt = service.get_task(owner_id="host-a", task_id=record["taskId"])

    assert receipt["status"] == "running"
    assert runtime.detail_calls == 1
    assert set(receipt["progress"].keys()) == _ALLOWED_PROGRESS_KEYS
    assert receipt["progress"] == {
        "phase": "tool_calling",
        "activeToolName": "mcp:repo.grep-search_v2",
        "completedToolCalls": 1,
        "lastActivityAt": "2026-12-01T10:00:05Z",
        "awaitingApproval": False,
    }


def test_active_task_progress_falls_back_to_session_detail_when_live_unavailable(
    tmp_path,
) -> None:
    runtime = _CountingRuntime()
    service = _make_service(tmp_path, runtime, with_live_reader=False)
    started = _start_task(service)
    record = service.store.get_task(started["taskId"])
    session_id = record["sessionId"]

    runtime.details[session_id] = {
        "sessionId": session_id,
        "phase": "running",
        "currentPhase": "running",
        "updatedAt": "2026-12-01T10:05:00Z",
        "messages": [
            {
                "role": "assistant",
                "turnId": record["turnId"],
                "content": "Streaming final summary...",
                "toolCalls": [
                    {"name": "read_file", "status": "done"},
                    {"name": "list_dir", "status": "succeeded"},
                ],
                "timestamp": "2026-12-01T10:05:02Z",
            }
        ],
    }

    receipt = service.get_task(owner_id="host-a", task_id=record["taskId"])

    assert runtime.detail_calls == 1
    assert receipt["progress"] == {
        "phase": "answering",
        "activeToolName": None,
        "completedToolCalls": 2,
        "lastActivityAt": "2026-12-01T10:05:02Z",
        "awaitingApproval": False,
    }


def test_awaiting_approval_task_progress_matches_pending_approvals(tmp_path) -> None:
    runtime = _CountingRuntime()
    service = _make_service(tmp_path, runtime, with_live_reader=True)
    started = _start_task(service)
    record = service.store.get_task(started["taskId"])
    session_id = record["sessionId"]

    runtime.live_snapshots[session_id] = SessionLiveOutputState(
        session_id=session_id,
        turn_id=record["turnId"],
        stage="working",
        tool_calls=[
            {"name": "read_file", "status": "done"},
            {"name": "grep_search", "status": "done"},
        ],
        updated_at="2026-12-01T10:10:00Z",
    )
    runtime.approvals[session_id] = [
        {
            "requestId": "approval-1",
            "turnId": record["turnId"],
            "toolName": "write_file_tool",
            "risk": "write",
            "argumentSummary": {"paths": ["D:/secret/path.py"]},
            "arguments": {"content": "SECRET_APPROVAL_CONTENT"},
            "configRevision": 3,
            "decisionFingerprint": "fp-1",
            "status": "pending",
            "updatedAt": "2026-12-01T10:10:05Z",
        }
    ]

    receipt = service.get_task(owner_id="host-a", task_id=record["taskId"])

    assert receipt["status"] == "awaiting_approval"
    assert runtime.detail_calls == 0
    assert bool(receipt["pendingApprovals"]) is True
    assert receipt["progress"] == {
        "phase": "awaiting_approval",
        "activeToolName": "write_file_tool",
        "completedToolCalls": 2,
        "lastActivityAt": "2026-12-01T10:10:05Z",
        "awaitingApproval": True,
    }


@pytest.mark.parametrize(
    ("detail_update", "expected_status"),
    [
        (
            {
                "phase": "ready",
                "running": False,
                "terminalReason": "success",
                "messages": [{"role": "assistant", "content": "Done."}],
            },
            "succeeded",
        ),
        (
            {
                "phase": "ready",
                "running": False,
                "terminalReason": "failed_provider",
                "messages": [{"role": "assistant", "content": "Provider failed."}],
            },
            "failed",
        ),
        (
            {
                "phase": "ready",
                "running": False,
                "terminalReason": "stopped_by_user",
                "messages": [],
            },
            "cancelled",
        ),
    ],
)
def test_terminal_tasks_omit_progress_field(
    tmp_path, detail_update: dict[str, Any], expected_status: str
) -> None:
    runtime = _CountingRuntime()
    service = _make_service(tmp_path, runtime, with_live_reader=True)
    started = _start_task(service)
    record = service.store.get_task(started["taskId"])
    session_id = record["sessionId"]

    runtime.details[session_id] = {
        "sessionId": session_id,
        "lastTurnTerminalTurnId": record["turnId"],
        "lastTurnStatus": "ready",
        **detail_update,
    }

    receipt = service.get_task(owner_id="host-a", task_id=record["taskId"])

    assert receipt["status"] == expected_status
    assert "progress" not in receipt
    assert set(receipt.keys()) == _EXISTING_PUBLIC_TASK_KEYS
    assert record["taskId"] not in service._progress_cache


def test_timed_out_terminal_task_omits_progress_field(tmp_path) -> None:
    runtime = _CountingRuntime()
    service = _make_service(tmp_path, runtime, with_live_reader=False)
    started = _start_task(service)
    record = service.store.get_task(started["taskId"])
    service.store.transition(
        record["taskId"],
        status="running",
        fields={"deadlineAt": "2000-01-01T00:00:00Z"},
    )
    runtime.details[record["sessionId"]]["phase"] = "stopped"
    service.reconcile(now_iso="2026-12-01T12:00:00Z")

    receipt = service.get_task(owner_id="host-a", task_id=record["taskId"])
    assert receipt["status"] == "timed_out"
    assert "progress" not in receipt


@pytest.mark.parametrize(
    ("raw_tool_name", "expected_tool_name"),
    [
        ("read_file", "read_file"),
        ("mcp:vibelution.search-v1_0", "mcp:vibelution.search-v1_0"),
        ("a" * 80, "a" * 80),
        ("", None),
        ("a" * 81, None),
        ("read_file /etc/passwd", None),
        ("C:\\Users\\admin\\secret.py", None),
        ("bash -c 'cat /etc/shadow'", None),
        ("tool\ninjection", None),
        ("..", None),
        ("中文工具", None),
    ],
)
def test_active_tool_name_sanitization(
    tmp_path, raw_tool_name: str, expected_tool_name: str | None
) -> None:
    runtime = _CountingRuntime()
    service = _make_service(tmp_path, runtime, with_live_reader=True)
    started = _start_task(service)
    record = service.store.get_task(started["taskId"])
    session_id = record["sessionId"]

    runtime.live_snapshots[session_id] = SessionLiveOutputState(
        session_id=session_id,
        turn_id=record["turnId"],
        stage="working",
        tool_calls=[{"name": raw_tool_name, "status": "running"}],
        updated_at="2026-12-01T10:15:00Z",
    )

    receipt = service.get_task(owner_id="host-a", task_id=record["taskId"])
    assert receipt["progress"]["phase"] == "tool_calling"
    assert receipt["progress"]["activeToolName"] == expected_tool_name


def test_progress_never_leaks_arguments_outputs_cot_paths_or_commands(tmp_path) -> None:
    runtime = _CountingRuntime()
    service = _make_service(tmp_path, runtime, with_live_reader=False)
    started = _start_task(service)
    record = service.store.get_task(started["taskId"])
    session_id = record["sessionId"]

    sentinels = [
        "SENTINEL_TOOL_ARG_SECRET",
        "SENTINEL_TOOL_OUTPUT_BODY",
        "SENTINEL_COT_REASONING_TEXT",
        "SENTINEL_ASSISTANT_BODY_TEXT",
        "C:\\private\\SENTINEL_FILE_PATH\\vault.txt",
        "powershell -Command SENTINEL_SHELL_CMD",
        "SENTINEL_BAD_TOOL_PATH",
    ]

    runtime.details[session_id] = {
        "sessionId": session_id,
        "phase": "running",
        "currentPhase": "running",
        "updatedAt": "not-a-timestamp-SENTINEL_TOOL_ARG_SECRET",
        "activeTask": {
            "title": "SENTINEL_COT_REASONING_TEXT",
            "readFiles": ["C:\\private\\SENTINEL_FILE_PATH\\vault.txt"],
            "changedFiles": ["C:\\private\\SENTINEL_FILE_PATH\\vault.txt"],
            "updatedAt": "2026-12-01T10:20:00Z",
        },
        "messages": [
            {
                "role": "assistant",
                "turnId": record["turnId"],
                "thought": "SENTINEL_COT_REASONING_TEXT",
                "content": "SENTINEL_ASSISTANT_BODY_TEXT",
                "toolCalls": [
                    {
                        "name": "run_shell",
                        "status": "done",
                        "arguments": {
                            "command": "powershell -Command SENTINEL_SHELL_CMD",
                            "secret": "SENTINEL_TOOL_ARG_SECRET",
                        },
                        "resultPreview": "SENTINEL_TOOL_OUTPUT_BODY",
                        "formattedOutput": "SENTINEL_TOOL_OUTPUT_BODY",
                        "tracePath": "C:\\private\\SENTINEL_FILE_PATH\\vault.txt",
                    },
                    {
                        "name": "powershell -Command SENTINEL_BAD_TOOL_PATH",
                        "status": "running",
                        "arguments": {"path": "C:\\private\\SENTINEL_FILE_PATH\\vault.txt"},
                    },
                ],
                "timestamp": "2026-12-01T10:20:05Z",
            }
        ],
    }

    receipt = service.get_task(owner_id="host-a", task_id=record["taskId"])
    progress = receipt["progress"]
    serialized = json.dumps(progress, ensure_ascii=False)

    assert set(progress.keys()) == _ALLOWED_PROGRESS_KEYS
    assert progress["phase"] == "tool_calling"
    assert progress["activeToolName"] is None
    assert progress["completedToolCalls"] == 1
    assert progress["lastActivityAt"] == "2026-12-01T10:20:05Z"
    assert progress["awaitingApproval"] is False
    for sentinel in sentinels:
        assert sentinel not in serialized
    assert len(serialized.encode("utf-8")) <= 256


def test_progress_serialized_size_never_exceeds_256_bytes(tmp_path) -> None:
    runtime = _CountingRuntime()
    service = _make_service(tmp_path, runtime, with_live_reader=True)
    started = _start_task(service)
    record = service.store.get_task(started["taskId"])
    session_id = record["sessionId"]

    runtime.live_snapshots[session_id] = SessionLiveOutputState(
        session_id=session_id,
        turn_id=record["turnId"],
        stage="working",
        tool_calls=[
            {"name": "t", "status": "done"} for _ in range(500)
        ]
        + [{"name": "x" * 80, "status": "running"}],
        updated_at="2026-12-01T10:25:00.987654Z",
    )
    runtime.approvals[session_id] = [
        {
            "requestId": "approval-max",
            "turnId": record["turnId"],
            "toolName": "x" * 80,
            "risk": "write",
            "status": "pending",
            "updatedAt": "2026-12-01T10:25:00.987654Z",
        }
    ]

    receipt = service.get_task(owner_id="host-a", task_id=record["taskId"])
    serialized = json.dumps(receipt["progress"], ensure_ascii=False).encode("utf-8")
    assert len(serialized) <= 256
    assert receipt["progress"]["activeToolName"] == "x" * 80

    # Defensive stress check even with absurdly large completedToolCalls.
    extreme = _bound_progress_payload(
        phase="awaiting_approval",
        active_tool_name="x" * 80,
        completed_tool_calls=10**80,
        last_activity_at="2026-12-01T10:25:00.987654Z",
        awaiting_approval=True,
    )
    assert len(json.dumps(extreme, ensure_ascii=False).encode("utf-8")) <= 256


def test_throttle_cache_reuses_progress_without_new_session_detail_calls(
    tmp_path, monkeypatch
) -> None:
    now = [100.0]
    monkeypatch.setattr(external_agent_service, "_monotonic", lambda: now[0])

    runtime = _CountingRuntime()
    service = _make_service(tmp_path, runtime, with_live_reader=True)
    started = _start_task(service)
    record = service.store.get_task(started["taskId"])
    session_id = record["sessionId"]

    runtime.live_snapshots[session_id] = SessionLiveOutputState(
        session_id=session_id,
        turn_id=record["turnId"],
        stage="model_thinking",
        thought="planning step 1",
        updated_at="2026-12-01T10:30:00Z",
    )

    first = service.get_task(owner_id="host-a", task_id=record["taskId"])
    assert runtime.detail_calls == 1
    assert first["progress"]["phase"] == "thinking"

    # Repeat reads within the 2.5s window with unchanged updatedAt hit throttle
    # and trigger zero additional get_session_detail calls.
    now[0] = 101.2
    second = service.get_task(owner_id="host-a", task_id=record["taskId"])
    now[0] = 102.4
    third = service.get_task(owner_id="host-a", task_id=record["taskId"])
    assert runtime.detail_calls == 1
    assert second["progress"] == first["progress"]
    assert third["progress"] == first["progress"]

    # Heartbeat also reuses cached progress without triggering get_session_detail.
    hb = service.heartbeat(
        owner_id="host-a",
        task_id=record["taskId"],
        lease_id=record["leaseId"],
        adapter_connection_id="conn-a",
    )
    assert runtime.detail_calls == 1
    assert hb["progress"] == first["progress"]

    # When live snapshot updatedAt advances, throttle invalidates immediately.
    now[0] = 102.45
    runtime.live_snapshots[session_id] = SessionLiveOutputState(
        session_id=session_id,
        turn_id=record["turnId"],
        stage="working",
        tool_calls=[{"name": "read_file", "status": "running"}],
        updated_at="2026-12-01T10:30:02Z",
    )
    fourth = service.get_task(owner_id="host-a", task_id=record["taskId"])
    assert runtime.detail_calls == 2
    assert fourth["progress"]["phase"] == "tool_calling"
    assert fourth["progress"]["activeToolName"] == "read_file"

    # After TTL expires (2.5s+), even with unchanged updatedAt it refreshes.
    now[0] = 106.0
    fifth = service.get_task(owner_id="host-a", task_id=record["taskId"])
    assert runtime.detail_calls == 3
    assert fifth["progress"]["phase"] == "tool_calling"

    # If live snapshot clears (turn finished) inside TTL, settle immediately.
    now[0] = 106.2
    runtime.live_snapshots.pop(session_id, None)
    runtime.details[session_id] = {
        "sessionId": session_id,
        "phase": "ready",
        "running": False,
        "lastTurnTerminalTurnId": record["turnId"],
        "lastTurnStatus": "ready",
        "terminalReason": "success",
        "messages": [{"role": "assistant", "content": "Finished."}],
    }
    settled = service.get_task(owner_id="host-a", task_id=record["taskId"])
    assert runtime.detail_calls == 4
    assert settled["status"] == "succeeded"
    assert "progress" not in settled


def test_detail_only_mode_adds_no_extra_detail_calls_and_preserves_existing_fields(
    tmp_path, monkeypatch
) -> None:
    now = [200.0]
    monkeypatch.setattr(external_agent_service, "_monotonic", lambda: now[0])

    runtime = _CountingRuntime()
    service = _make_service(tmp_path, runtime, with_live_reader=False)
    started = _start_task(service)
    record = service.store.get_task(started["taskId"])
    session_id = record["sessionId"]

    runtime.details[session_id] = {
        "sessionId": session_id,
        "phase": "running",
        "currentPhase": "thinking",
        "updatedAt": "2026-12-01T10:40:00Z",
        "messages": [],
    }

    build_calls = 0
    original_build = service._build_progress

    def counting_build(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal build_calls
        build_calls += 1
        return original_build(*args, **kwargs)

    monkeypatch.setattr(service, "_build_progress", counting_build)

    first = service.get_task(owner_id="host-a", task_id=record["taskId"])
    assert runtime.detail_calls == 1
    assert build_calls == 1
    assert set(first.keys()) == _EXISTING_PUBLIC_TASK_KEYS | {"progress"}
    assert first["taskId"] == record["taskId"]
    assert first["status"] == "running"
    assert first["effectivePermissionProfile"] == "read_only"
    assert first["createdAt"] == record["createdAt"]
    assert first["updatedAt"] == record["updatedAt"]
    assert first["completedAt"] is None
    assert first["resultSummary"] == ""
    assert first["error"] is None
    assert first["pendingApprovals"] == []
    assert first["pollAfterMs"] == 500
    assert first["shouldPoll"] is True
    assert first["guideUri"] == GUIDE_URI
    assert first["guideVersion"] == GUIDE_VERSION

    # Repeat get_task with same detail updatedAt reuses cached progress computation.
    now[0] = 201.0
    second = service.get_task(owner_id="host-a", task_id=record["taskId"])
    assert build_calls == 1
    assert second["progress"] == first["progress"]

    # Heartbeat reuses cached progress with zero session detail calls.
    hb_calls_before = runtime.detail_calls
    hb = service.heartbeat(
        owner_id="host-a",
        task_id=record["taskId"],
        lease_id=record["leaseId"],
        adapter_connection_id="conn-a",
    )
    assert runtime.detail_calls == hb_calls_before
    assert hb["progress"] == first["progress"]


def test_existing_service_helper_backwards_compatible_without_live_reader(tmp_path) -> None:
    runtime = FakeRuntime()
    service = _service(tmp_path, runtime)
    started = _start_task(service)
    fetched = service.get_task(owner_id="host-a", task_id=started["taskId"])
    assert fetched["status"] == "running"
    assert set(fetched["progress"].keys()) == _ALLOWED_PROGRESS_KEYS
    assert fetched["progress"]["phase"] == "unknown"
    assert fetched["progress"]["awaitingApproval"] is False
