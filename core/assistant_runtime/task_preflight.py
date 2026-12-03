"""Closed, non-authorizing execution requirements for Launcher dispatch."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ToolName = Annotated[str, Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_:-]+$")]


class RequiredTools(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    required_tools: list[ToolName] = Field(default_factory=list, max_length=32,
        description="任务必须具备的工具；需要命令执行时填写 cli_tool。缺项会在创建执行任务前拒绝，不能据此自动扩权。")

    @field_validator("required_tools")
    @classmethod
    def canonical_tools(cls, tools):
        if len(set(tools)) != len(tools):
            raise ValueError("Required tools must be unique")
        return sorted(tools)


class ExecutionProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    agentId: str = Field(min_length=1, max_length=160)
    permissionProfile: Literal["read_only", "workspace_write"]
    availableTools: list[ToolName] = Field(max_length=256)
    requiredTools: list[ToolName] = Field(max_length=32)
    missingTools: list[ToolName] = Field(max_length=32)
    ready: bool
    grantsPermission: Literal[False]
    snapshotOnly: Literal[True]
    approvalPolicy: Literal["native_per_call"]

    @model_validator(mode="after")
    def consistent(self):
        from core.web.services.local_assistant.policy import local_runtime_tool_grants

        if not set(self.availableTools).issubset(local_runtime_tool_grants(self.permissionProfile)):
            raise ValueError("Execution profile exceeds its permission ceiling")
        for tools in (self.availableTools, self.requiredTools, self.missingTools):
            if tools != sorted(set(tools)):
                raise ValueError("Execution profile tools must be canonical")
        missing = sorted(set(self.requiredTools) - set(self.availableTools))
        if self.missingTools != missing or self.ready != (not missing):
            raise ValueError("Execution profile contradicts its tool requirements")
        return self
