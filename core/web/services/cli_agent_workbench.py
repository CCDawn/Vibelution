"""Explicit workbench launches over the existing CLI terminal owner."""
from __future__ import annotations

from . import cli_agent_service, cli_agent_terminal_service as terminals


def validate_source_session(source_session_id: str) -> None:
    from . import agent_directory_service
    from .external_management.workspace import _validated_session_snapshot
    from .external_management.service import ManagementError

    try:
        _validated_session_snapshot(cli_agent_service.PROJECT_ROOT.resolve(), agent_directory_service, source_session_id)
    except ManagementError as error:
        raise terminals.CliAgentTerminalError(error.code, "当前会话不可用于启动 CLI Agent。") from None


def launch(*, agent_type: str, source_session_id: str, cwd: str = "", mode: str = "readonly") -> dict:
    from .session_service import append_cli_agent_lifecycle_event

    if mode not in {"readonly", "worktree"}:
        raise terminals.CliAgentTerminalError("UNSUPPORTED_MODE", "请选择只读或工作树写入模式。")
    validate_source_session(source_session_id)
    arguments = dict(agent_type=agent_type, source_session_id=source_session_id, cwd=cwd, mode=mode,
                     send_initial_task=False, bind_source_session=True)
    # The existing terminal owner shares adapter/workspace scopes. Refuse to
    # attach a different source Session to that scope through this entry point.
    with terminals._RUNTIMES_LOCK:
        try:
            existing = terminals.ensure_cli_agent_terminal_session(**arguments, intent="view")
        except terminals.CliAgentTerminalError as error:
            if error.code != "TERMINAL_SESSION_NOT_FOUND":
                raise
        else:
            if existing.get("sourceSessionId") != source_session_id:
                raise terminals.CliAgentTerminalError(
                    "TERMINAL_SOURCE_CONFLICT", "此工作目录的 CLI 终端已属于另一会话，请进入原会话或选择独立工作树。",
                )
        session = terminals.ensure_cli_agent_terminal_session(**arguments, intent="start")
        if session.get("sourceSessionId") != source_session_id:
            raise terminals.CliAgentTerminalError("TERMINAL_SOURCE_CONFLICT", "CLI 终端来源会话不一致。")
    event = append_cli_agent_lifecycle_event(source_session_id, event="linked", terminal_session=session)
    if event is None:
        raise terminals.CliAgentTerminalError(
            "OPERATION_UNCONFIRMED", "终端已创建，但会话记录尚未确认。请重试以查询和关联原终端。",
            details={"terminalSessionId": session["terminalSessionId"]},
        )
    return {**session, "lifecycleEvent": event}
