"""Self-authored, displayable write-dispatch arguments shared by execution and approval."""
from __future__ import annotations

import re
import unicodedata
import json

from pydantic import ConfigDict, Field, field_validator, model_validator

from .task_preflight import RequiredTools

MAX_WRITE_TASK_CHARS = 12000


class DispatchWrite(RequiredTools):
    model_config = ConfigDict(extra="forbid", strict=True)

    project_id: str = Field(min_length=1, max_length=160)
    agent_id: str = Field(min_length=1, max_length=160)
    dispatch_id: str = Field(min_length=1, max_length=120)
    retry_of: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,119}$",
        description="原派遣模型恢复编号。仍需传回原任务全文 task，并核对原任务未产生写入。")
    task: str = Field(min_length=1, max_length=MAX_WRITE_TASK_CHARS)
    title: str = Field(default="", max_length=160,
        description="简短可识别的任务名称，单行且不超过160字符；新任务应明确填写。")

    @model_validator(mode="after")
    def combined_approval_budget(self):
        if self.required_tools and len(json.dumps(self.model_dump(mode="json", exclude_unset=True),
                ensure_ascii=False, separators=(",", ":"))) > 16000:
            raise ValueError("Combined dispatch arguments exceed the 16000-character native approval budget; reduce the task or required tools")
        return self

    @field_validator("project_id", "agent_id", "dispatch_id")
    @classmethod
    def displayable_id(cls, value: str, info):
        pattern = r"[A-Za-z0-9][A-Za-z0-9_-]{0,119}" if info.field_name == "dispatch_id" else r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}"
        if re.fullmatch(pattern, value) is None:
            raise ValueError("Identity cannot be displayed safely")
        return value

    @field_validator("task", mode="before")
    @classmethod
    def displayable_task(cls, value):
        # The assistant authors the task text: outer whitespace is stripped
        # automatically, newlines and tabs are allowed, and every other
        # invisible control character is rejected so the approval card can
        # show the full text.
        if not isinstance(value, str):
            return value
        value = value.strip()
        if (not value or any(unicodedata.category(char) in {"Cc", "Cf", "Cs"}
                and char not in "\n\t" for char in value)):
            raise ValueError("Task cannot be displayed safely")
        return value

    @field_validator("title")
    @classmethod
    def displayable_title(cls, value: str):
        if (value != value.strip() or any(unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                for char in value)):
            raise ValueError("Title cannot be displayed safely on one line")
        return value


def dispatch_write_approval_summary(parameters: dict) -> dict:
    values = DispatchWrite.model_validate(parameters)
    return {
        "assistantAction": "dispatch_write",
        "assistantTargets": {"project_id": values.project_id, "agent_id": values.agent_id,
                             "dispatch_id": values.dispatch_id, **({"retry_of": values.retry_of} if values.retry_of else {})},
        "assistantRequestedPermission": "workspace_write",
        "assistantTask": values.task,
        **({"assistantTitle": values.title} if values.title else {}),
        **({"assistantRequiredTools": values.required_tools} if values.required_tools else {}),
    }
