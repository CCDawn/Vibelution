"""Closed PA contracts for a Codex terminal bound to an ordinary Session."""
from __future__ import annotations

import unicodedata
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


CLI_AGENT_TYPE = "codex_code"
CLI_READ_SCOPES = ("sessions:read", "sessions:content:read")

_ID = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$"
_REQUEST_ID = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,95}$"
_HASH = r"^[0-9a-f]{64}$"
_CURSOR = r"^[0-9a-f]{64}\.[0-9]{1,5}$"
Identity = Annotated[str, Field(pattern=_ID)]
TerminalMode = Literal["readonly", "worktree"]
CliAction = Literal["cli_terminal_start", "cli_terminal_task", "cli_terminal_stop"]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CliTerminalStart(_Closed):
    source_session_id: Identity
    mode: TerminalMode = "readonly"
    cwd: str = Field(default="", max_length=512)

    @field_validator("cwd")
    @classmethod
    def displayable_cwd(cls, value: str) -> str:
        if any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in value):
            raise ValueError("Invalid terminal working directory")
        return value.strip()

    @model_validator(mode="after")
    def explicit_worktree(self):
        if self.mode == "worktree" and not self.cwd:
            raise ValueError("Writable Codex needs an existing managed worktree")
        return self


class CliTerminalReference(_Closed):
    source_session_id: Identity
    terminal_session_id: Identity


class CliTerminalTask(CliTerminalReference):
    task: str = Field(min_length=1, max_length=4000)

    @field_validator("task")
    @classmethod
    def plain_prompt(cls, value: str) -> str:
        if any(unicodedata.category(char) in {"Cc", "Cs"} and char not in "\n\r\t" for char in value):
            raise ValueError("Invalid Codex task text")
        value = value.strip()
        if not value or value.startswith(("!", "/")):
            raise ValueError("Send a Codex task in natural language")
        return value


class CliTerminalReadQuery(CliTerminalReference):
    cursor: str = Field(default="", pattern=r"^(?:[0-9a-f]{64}\.[0-9]{1,5})?$")
    limit: int = Field(default=1000, ge=0, le=1400, description="Maximum characters of the latest terminal tail or cursor continuation.")
    task_request_id: str = Field(default="", pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9_-]{0,95})?$")


class CliTerminalIdentity(_Closed):
    sourceSessionId: Identity
    terminalSessionId: Identity
    agentType: Literal["codex_code"]
    mode: TerminalMode
    status: Identity
    alive: bool


class CliTerminalReceipt(CliTerminalIdentity):
    action: CliAction
    taskId: Identity | None = None
    lifecycleEventId: Identity | None = None

    @model_validator(mode="after")
    def action_fields(self):
        if (self.taskId is not None) != (self.action == "cli_terminal_task"):
            raise ValueError("Task acceptance requires its native task ID")
        if self.lifecycleEventId is not None and self.action != "cli_terminal_start":
            raise ValueError("Lifecycle event belongs to the original start")
        return self


class CliTerminalTaskStatus(_Closed):
    taskId: Identity
    sourceRequestId: str | None = Field(default=None, pattern=_REQUEST_ID)
    status: Identity


class CliTerminalReadResponse(CliTerminalIdentity):
    projectId: Identity
    output: str = Field(max_length=1400)
    nextCursor: str | None = Field(default=None, pattern=_CURSOR)
    outputReset: bool
    busy: bool
    waiting: Literal["ready", "busy", "unknown", "closed"]
    task: CliTerminalTaskStatus | None = None
    fingerprint: str = Field(pattern=_HASH)
    untrustedContent: Literal[True]


CLI_ACTION_MODELS = {
    "cli_terminal_start": CliTerminalStart,
    "cli_terminal_task": CliTerminalTask,
    "cli_terminal_stop": CliTerminalReference,
}

CLI_ACTION_HELP = {
    "cli_terminal_start": "经当前原生审批在授权项目的普通会话中启动内嵌 Codex CLI。默认 readonly。worktree 必须传已有受管工作树 cwd；目录由目标项目校验。返回 sourceSessionId 和 terminalSessionId，供 cli_terminal_read 及后续任务使用。unknown 只读原 management_receipt，保留原 request_id。",
    "cli_terminal_task": "经当前原生审批向同一普通会话绑定的 Codex 终端提交一个自然语言任务。用启动或读取回执的 sourceSessionId 与 terminalSessionId；确认 waiting=ready 后提交；忙时等待原任务。completed 只表示原生任务已受理。unknown 只读原 management_receipt，保留原 request_id。用 cli_terminal_read 的 task_request_id 跟踪原生任务。",
    "cli_terminal_stop": "经当前原生审批停止普通会话绑定的 Codex 终端。使用同一 sourceSessionId 和 terminalSessionId。若仍处于 stopping，用 cli_terminal_read 等待实际退出。unknown 只读原 management_receipt，保留原 request_id。",
}
