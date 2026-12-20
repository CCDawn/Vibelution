"""Tools for task-based dispatch between peer sessions."""

from __future__ import annotations

from typing import Any


def _current_source_session_id() -> str:
    try:
        from core.web.services.agent_directory_service import current_agent_runtime

        runtime = current_agent_runtime() or {}
        return str(runtime.get("sessionId") or "").strip()
    except Exception:
        return ""


def dispatch_task_tool(
    agent_id: str = "",
    instruction: str = "",
    title: str = "",
    request_id: str = "",
    task_id: str = "",
) -> dict[str, Any]:
    from core.web.services.session.dispatch_tasks import dispatch_task

    return dispatch_task(
        _current_source_session_id(),
        agent_id=agent_id,
        instruction=instruction,
        title=title,
        request_id=request_id,
        task_id=task_id,
    )


def list_tasks_tool(task_id: str = "") -> dict[str, Any]:
    from core.web.services.session.dispatch_tasks import get_tasks

    return get_tasks(_current_source_session_id(), task_id=task_id)


def wait_task_tool(task_id: str, timeout_seconds: float = 5) -> dict[str, Any]:
    from core.web.services.session.dispatch_tasks import wait_task

    return wait_task(
        _current_source_session_id(),
        task_id,
        timeout_seconds=timeout_seconds,
    )


def cancel_task_tool(task_id: str) -> dict[str, Any]:
    from core.web.services.session.dispatch_tasks import cancel_task

    return cancel_task(_current_source_session_id(), task_id)


def finish_task_tool(task_id: str) -> dict[str, Any]:
    from core.web.services.session.dispatch_tasks import finish_task

    return finish_task(_current_source_session_id(), task_id)
