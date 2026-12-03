"""Versioned input and capability presets for native Team blueprints."""
from __future__ import annotations

from typing import Literal
import unicodedata

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class BlueprintMember(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    member_key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")
    display_name: str = Field(min_length=1, max_length=120)
    role: str = Field(min_length=1, max_length=80)
    mission: str = Field(min_length=1, max_length=2000)
    model_id: str = Field(min_length=1, max_length=200)
    capability_preset: Literal["analysis_v1", "research_v1", "workspace_execution_v1"]
    max_calls_per_turn: int = Field(default=12, ge=1, le=32)

    @field_validator("display_name", "role", "model_id")
    @classmethod
    def single_line(cls, value: str) -> str:
        if not value.strip() or any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in value):
            raise ValueError("Expected a nonblank single line")
        return value.strip()

    @field_validator("mission")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip() or any(unicodedata.category(c) == "Cs"
                                    or unicodedata.category(c) == "Cc" and c not in "\t\r\n" for c in value):
            raise ValueError("Expected a nonblank mission")
        return value.strip().replace("\r\n", "\n").replace("\r", "\n")


class TeamBlueprint(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal[1] = 1
    members: list[BlueprintMember] = Field(min_length=1, max_length=8)

    @field_validator("version", mode="before")
    @classmethod
    def integer_version(cls, value):
        if type(value) is not int:
            raise ValueError("Expected an integer version")
        return value

    @model_validator(mode="after")
    def unique_member_keys(self):
        if len({member.member_key for member in self.members}) != len(self.members):
            raise ValueError("Blueprint member keys must be unique")
        return self


_READ_TOOLS = ("glob_tool", "grep_search_tool", "read_file_tool")
_EXTRA_TOOLS = {
    "analysis_v1": (),
    "research_v1": ("web_search_tool", "web_fetch_tool", "paper_search_tool"),
    # The native CLI grants writes at the project workspace boundary; this
    # capability does not admit a project-wide shell command surface.
    "workspace_execution_v1": ("write_file_tool", "apply_diff_edit_tool"),
}


def member_configuration(member: dict) -> dict:
    """Return the explicit kwargs for configured Agent creation."""
    item = BlueprintMember.model_validate(member)
    can_write = item.capability_preset == "workspace_execution_v1"
    can_research = item.capability_preset == "research_v1"
    extra_tools = _EXTRA_TOOLS[item.capability_preset]
    return {
        "display_name": item.display_name,
        "primary_mode": "chat",
        "role_key": "assistant_worker",
        "prompt_template_id": "prompt-chat-default",
        "llm_bindings": {"dialogue": {"modelId": item.model_id}},
        "task_profile": {"mission": item.mission},
        "tool_policy": {
            "allowedTools": [*_READ_TOOLS, *extra_tools],
            "preferredTools": [],
            "readScopes": ["private", "shared"],
            "writeScopes": ["private"] if can_write else [],
            "networkAccess": "controlled" if can_research else "none",
            "mutationAccess": "restricted" if can_write else "none",
            "maxCallsPerTurn": item.max_calls_per_turn,
            **({"approvalOverrides": dict.fromkeys(extra_tools, "never")} if can_research else {}),
        },
        "permission_preset": "auto_review",
        "delegation_policy": {"allowSubagents": False, "allowWakeMessages": False},
    }
