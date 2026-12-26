from types import SimpleNamespace as Obj
from core.web.services import task_outcome as tasks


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
    terminal.payload["toolReceipt"]["arguments"] = "private"
    tasks.attach_tool_receipts([row], None)
    assert "toolReceipt" not in row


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
