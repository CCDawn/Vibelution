from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from core.web.services import agent_directory_service
from core.web.services.session import dispatch_tasks
from tools import session_task_tools


@pytest.fixture
def runtime_session(monkeypatch):
    monkeypatch.setattr(
        agent_directory_service,
        "current_agent_runtime",
        lambda: {"sessionId": " source-session ", "turnId": "ignored"},
    )
    return "source-session"


def test_dispatch_task_tool_uses_runtime_source_and_forwards_args(
    monkeypatch, runtime_session,
):
    calls = []

    def fake_dispatch(source_session_id, **kwargs):
        calls.append((source_session_id, kwargs))
        return {"ok": True, "taskId": "task-1"}

    monkeypatch.setattr(dispatch_tasks, "dispatch_task", fake_dispatch)
    result = session_task_tools.dispatch_task_tool(
        "agent-1",
        "finish the task",
        title="Task title",
        request_id="req-1",
        task_id="task-1",
    )

    assert result == {"ok": True, "taskId": "task-1"}
    assert calls == [
        (
            runtime_session,
            {
                "agent_id": "agent-1",
                "instruction": "finish the task",
                "title": "Task title",
                "request_id": "req-1",
                "task_id": "task-1",
            },
        )
    ]


def test_query_wait_cancel_use_runtime_source_and_return_dicts(
    monkeypatch, runtime_session,
):
    calls = []

    def fake_get(source_session_id, task_id=""):
        calls.append(("get_tasks", source_session_id, task_id))
        return {"ok": True, "tasks": []}

    def fake_wait(source_session_id, task_id, timeout_seconds=5):
        calls.append(("wait_task", source_session_id, task_id, timeout_seconds))
        return {"ok": True, "pending": False}

    def fake_cancel(source_session_id, task_id):
        calls.append(("cancel_task", source_session_id, task_id))
        return {"ok": True, "cancelled": True}

    monkeypatch.setattr(dispatch_tasks, "get_tasks", fake_get)
    monkeypatch.setattr(dispatch_tasks, "wait_task", fake_wait)
    monkeypatch.setattr(dispatch_tasks, "cancel_task", fake_cancel)

    assert session_task_tools.list_tasks_tool() == {"ok": True, "tasks": []}
    assert session_task_tools.list_tasks_tool("task-1") == {"ok": True, "tasks": []}
    assert session_task_tools.wait_task_tool("task-1") == {
        "ok": True,
        "pending": False,
    }
    assert session_task_tools.wait_task_tool("task-1", 2.5) == {
        "ok": True,
        "pending": False,
    }
    assert session_task_tools.cancel_task_tool("task-1") == {
        "ok": True,
        "cancelled": True,
    }
    assert calls == [
        ("get_tasks", runtime_session, ""),
        ("get_tasks", runtime_session, "task-1"),
        ("wait_task", runtime_session, "task-1", 5),
        ("wait_task", runtime_session, "task-1", 2.5),
        ("cancel_task", runtime_session, "task-1"),
    ]


def test_public_task_tool_signatures_are_fixed():
    expected = {
        "dispatch_task_tool": ["agent_id", "instruction", "title", "request_id", "task_id"],
        "list_tasks_tool": ["task_id"],
        "wait_task_tool": ["task_id", "timeout_seconds"],
        "cancel_task_tool": ["task_id"],
        "finish_task_tool": ["task_id"],
    }
    for name, parameter_names in expected.items():
        function = getattr(session_task_tools, name)
        assert list(inspect.signature(function).parameters) == parameter_names

    tree = ast.parse(Path("tools/Key_Tools.py").read_text(encoding="utf-8-sig"))
    wrapper_parameters = {
        node.name: [arg.arg for arg in node.args.args]
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name in expected
    }
    assert wrapper_parameters == expected
