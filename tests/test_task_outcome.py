from types import SimpleNamespace as Obj

import pytest

from core.web.services import task_outcome as tasks


@pytest.fixture(autouse=True)
def clear_tool_receipt_cache():
    tasks._reset_tool_receipt_cache_for_tests()
    yield
    tasks._reset_tool_receipt_cache_for_tests()


def test_receipt_preserves_auth_failure_and_excludes_other_turns():
    def result(turn, key, **extra):
        return Obj(event_type="tool_result", turn_id=turn, payload={
            "toolCall": {"callId": key, "status": "done", "arguments": {"private": "no"}, **extra}
        })
    events = [result("old", "0"), result("t", "1", failureClass="approval_timeout"),
              result("t", "2", semanticStatus="degraded"), result("t", "3")]
    assert tasks.tool_receipt(events, "t", [{"callId": "1", "status": "done"}]) == {
        "failed": 1, "passed": 1, "degraded": 1}
    assert tasks.tool_receipt([], "t", [{"status": "done"}, {"status": "error"}]) == {"passed": 1, "failed": 1}


def test_pending_read_is_scoped_to_settled_terminal_and_counts_only(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(tasks, "_monotonic_now", lambda: clock[0])
    terminal = Obj(turn_id="t", event_type="turn_completed", payload={"toolReceipt": {"failed": 2}})
    calls = []
    def load(root, session, limit):
        calls.append((session, limit))
        return [terminal], False, True
    monkeypatch.setattr(tasks, "load_latest_turn_events_for_preview", load)
    row = dict(id="s", status="ready", lastTurnTerminalTurnId="t")
    rows = [dict(row), dict(row, activeTurnId="new"), dict(row, lastTurnTerminalTurnId="other")]
    tasks.attach_tool_receipts(rows, None)
    assert calls == [("s", 2), ("s", 2)]
    assert [r.get("toolReceipt") for r in rows] == [{"failed": 2}, None, None]
    terminal.payload["toolReceipt"] = {"passed": 1, "unfinished": 1, "checklistTotal": 2}
    current = dict(row)
    tasks.attach_tool_receipts([current], None)
    assert current["toolReceipt"] == terminal.payload["toolReceipt"]
    assert len(calls) == 3
    terminal.payload["toolReceipt"]["arguments"] = "private"
    cached = dict(row)
    tasks.attach_tool_receipts([cached], None)
    assert cached["toolReceipt"] == {"passed": 1, "unfinished": 1, "checklistTotal": 2}
    assert len(calls) == 3
    clock[0] += tasks.TOOL_RECEIPT_CACHE_TTL_SECONDS
    stale = dict(row)
    tasks.attach_tool_receipts([stale], None)
    assert "toolReceipt" not in stale
    assert len(calls) == 4
    retry = dict(row)
    tasks.attach_tool_receipts([retry], None)
    assert "toolReceipt" not in retry
    assert len(calls) == 5


def test_tool_receipt_cache_is_scoped_by_root_session_and_turn(monkeypatch, tmp_path):
    clock = [10.0]
    monkeypatch.setattr(tasks, "_monotonic_now", lambda: clock[0])
    root_a = tmp_path / "one"
    root_b = tmp_path / "two"
    current_turn = {}
    calls = []
    serial = 0

    def load(root, session, limit):
        nonlocal serial
        serial += 1
        calls.append((str(root), session))
        return [Obj(
            turn_id=current_turn[(str(root), session)],
            event_type="turn_completed",
            payload={"toolReceipt": {"passed": serial}},
        )], False, True

    monkeypatch.setattr(tasks, "load_latest_turn_events_for_preview", load)
    current_turn[(str(root_a), "s")] = "t1"
    first = {"id": "s", "status": "ready", "lastTurnTerminalTurnId": "t1"}
    tasks.attach_tool_receipts([first], root_a)
    assert first["toolReceipt"] == {"passed": 1}
    repeated = {"id": "s", "status": "ready", "lastTurnTerminalTurnId": "t1"}
    tasks.attach_tool_receipts([repeated], root_a)
    assert repeated["toolReceipt"] == {"passed": 1}
    assert len(calls) == 1
    first["toolReceipt"]["passed"] = 999
    copied = {"id": "s", "status": "ready", "lastTurnTerminalTurnId": "t1"}
    tasks.attach_tool_receipts([copied], root_a)
    assert copied["toolReceipt"] == {"passed": 1}

    current_turn[(str(root_b), "s")] = "t1"
    other_root = {"id": "s", "status": "ready", "lastTurnTerminalTurnId": "t1"}
    tasks.attach_tool_receipts([other_root], root_b)
    assert other_root["toolReceipt"] == {"passed": 2}

    current_turn[(str(root_a), "s2")] = "t1"
    other_session = {"id": "s2", "status": "ready", "lastTurnTerminalTurnId": "t1"}
    tasks.attach_tool_receipts([other_session], root_a)
    assert other_session["toolReceipt"] == {"passed": 3}

    current_turn[(str(root_a), "s")] = "t2"
    other_turn = {"id": "s", "status": "ready", "lastTurnTerminalTurnId": "t2"}
    tasks.attach_tool_receipts([other_turn], root_a)
    assert other_turn["toolReceipt"] == {"passed": 4}
    assert calls == [
        (str(root_a), "s"),
        (str(root_b), "s"),
        (str(root_a), "s2"),
        (str(root_a), "s"),
    ]


def test_same_session_reassigned_to_another_agent_refetches_counts(monkeypatch):
    reads = []
    def load(root, session, limit):
        reads.append(session)
        terminal = Obj(turn_id="t", event_type="turn_completed", payload={"toolReceipt": {"passed": len(reads)}})
        return [terminal], False, True
    monkeypatch.setattr(tasks, "load_latest_turn_events_for_preview", load)
    rows = [dict(id="s", agentId=agent, status="ready", lastTurnTerminalTurnId="t") for agent in ("a", "b")]
    tasks.attach_tool_receipts(rows, None)
    assert [r["toolReceipt"]["passed"] for r in rows] == [1, 2]


def test_active_session_skips_and_invalidates_cached_turn_receipt(monkeypatch):
    calls = []
    monkeypatch.setattr(tasks, "_monotonic_now", lambda: 10.0)

    def load(root, session, limit):
        calls.append(session)
        return [Obj(
            turn_id="t",
            event_type="turn_completed",
            payload={"toolReceipt": {"passed": len(calls)}},
        )], False, True

    monkeypatch.setattr(tasks, "load_latest_turn_events_for_preview", load)
    settled = {"id": "s", "status": "ready", "lastTurnTerminalTurnId": "t"}
    tasks.attach_tool_receipts([settled], None)
    assert settled["toolReceipt"] == {"passed": 1}
    active = {
        **settled,
        "status": "running",
        "activeTurnId": "live",
    }
    tasks.attach_tool_receipts([active], None)
    assert "toolReceipt" not in active
    assert calls == ["s"]
    resettled = {"id": "s", "status": "ready", "lastTurnTerminalTurnId": "t"}
    tasks.attach_tool_receipts([resettled], None)
    assert resettled["toolReceipt"] == {"passed": 2}
    assert calls == ["s", "s"]


def test_failed_or_invalid_receipt_reads_are_not_cached(monkeypatch):
    monkeypatch.setattr(tasks, "_monotonic_now", lambda: 10.0)
    calls = []
    responses = [
        OSError("journal unavailable"),
        ([], False, True),
        ([Obj(turn_id="other", event_type="turn_completed", payload={"toolReceipt": {"passed": 1}})], False, True),
        ([Obj(turn_id="t", event_type="turn_completed", payload={"toolReceipt": {"passed": 1}})], False, False),
        ([Obj(turn_id="t", event_type="turn_completed", payload={"toolReceipt": {"passed": 1, "arguments": "private"}})], False, True),
        ([Obj(turn_id="t", event_type="turn_completed", payload={"toolReceipt": {"passed": 1}})], False, True),
    ]

    def load(root, session, limit):
        calls.append(session)
        response = responses[len(calls) - 1]
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(tasks, "load_latest_turn_events_for_preview", load)
    for _ in range(5):
        row = {"id": "s", "status": "ready", "lastTurnTerminalTurnId": "t"}
        tasks.attach_tool_receipts([row], None)
        assert "toolReceipt" not in row
    assert len(calls) == 5

    recovered = {"id": "s", "status": "ready", "lastTurnTerminalTurnId": "t"}
    tasks.attach_tool_receipts([recovered], None)
    assert recovered["toolReceipt"] == {"passed": 1}
    assert len(calls) == 6
    cached = {"id": "s", "status": "ready", "lastTurnTerminalTurnId": "t"}
    tasks.attach_tool_receipts([cached], None)
    assert cached["toolReceipt"] == {"passed": 1}
    assert len(calls) == 6


def test_tool_receipt_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(tasks, "_monotonic_now", lambda: 10.0)
    monkeypatch.setattr(tasks, "TOOL_RECEIPT_CACHE_MAX_ENTRIES", 2)
    calls = []

    def load(root, session, limit):
        calls.append(session)
        return [Obj(
            turn_id="t",
            event_type="turn_completed",
            payload={"toolReceipt": {"passed": len(calls)}},
        )], False, True

    monkeypatch.setattr(tasks, "load_latest_turn_events_for_preview", load)
    for expected, session_id in enumerate(("s0", "s1", "s2"), start=1):
        row = {"id": session_id, "status": "ready", "lastTurnTerminalTurnId": "t"}
        tasks.attach_tool_receipts([row], None)
        assert row["toolReceipt"] == {"passed": expected}
    assert len(tasks._TOOL_RECEIPT_CACHE) == 2

    evicted = {"id": "s0", "status": "ready", "lastTurnTerminalTurnId": "t"}
    tasks.attach_tool_receipts([evicted], None)
    assert evicted["toolReceipt"] == {"passed": 4}
    assert len(tasks._TOOL_RECEIPT_CACHE) == 2


def test_native_file_error_does_not_count_as_success():
    from core.infrastructure.tool_result import extract_tool_result_semantics
    facts = extract_tool_result_semantics("[文件读取] 错误: 文件不存在 - demo.txt")
    assert facts["semanticStatus"] == "failed"
    assert tasks.tool_receipt([], "t", [{"status": "done", **facts}]) == {"failed": 1}
    assert extract_tool_result_semantics("正文\n[文件读取] 错误: 示例")["semanticStatus"] == "succeeded"


def test_batch_search_does_not_mask_failures_in_its_summary():
    from core.infrastructure.tool_result import extract_tool_result_semantics
    from tools.research_search_tools import _render_batch_result

    failed = ("query", "[错误] 公开搜索页总等待超时")
    good = ("other", "有可用结果")
    for rows, key in [([failed], "failed"), ([good, failed], "degraded"), ([good], "passed")]:
        report = _render_batch_result("批量公开搜索", rows)
        facts = extract_tool_result_semantics(report)
        assert tasks.tool_receipt([], "t", [{"status": "done", **facts}]) == {key: 1}


def test_only_latest_successful_todo_snapshot_contributes_counts():
    def checklist(*states, status="done"):
        return {"name": "todo_write", "status": status, "arguments": {"todos": [
            {"content": "private item", "activeForm": "private progress", "status": value} for value in states
        ]}}

    calls = [checklist("completed", "pending", "in_progress"), checklist("completed", status="failed")]
    assert tasks.tool_receipt([], "t", calls) == {"passed": 1, "failed": 1, "unfinished": 2, "checklistTotal": 3}
    assert tasks.tool_receipt([], "t", [*calls, checklist("completed")]) == {
        "passed": 2, "failed": 1, "checklistTotal": 1
    }
