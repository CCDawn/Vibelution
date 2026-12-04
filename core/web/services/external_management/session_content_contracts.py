"""Closed wire contracts for read-only session content summaries."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator


SESSION_CONTENT_SCOPE = "sessions:content:read"
DEFAULT_MAX_TURNS = 5
MAX_ALLOWED_TURNS = 20
DEFAULT_MAX_MESSAGE_CHARS = 300
DEFAULT_MAX_TOTAL_CHARS = 4000
MAX_ALLOWED_TOTAL_CHARS = 6000


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SessionContentSummaryQuery(_Closed):
    session_id: str = Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
    include_activity: StrictBool = False
    max_turns: int = Field(default=DEFAULT_MAX_TURNS, ge=1, le=MAX_ALLOWED_TURNS)
    max_message_chars: int = Field(default=DEFAULT_MAX_MESSAGE_CHARS, ge=40, le=800)
    max_total_chars: int = Field(default=DEFAULT_MAX_TOTAL_CHARS, ge=200, le=MAX_ALLOWED_TOTAL_CHARS)


class SessionMessageSummary(_Closed):
    role: Literal["user", "assistant"]
    text: str = Field(max_length=820)
    truncated: StrictBool = False
    createdAt: str = Field(default="", max_length=64)
    status: str = Field(default="", max_length=32)


class SessionTurnSummary(_Closed):
    turnId: str = Field(max_length=160)
    user: SessionMessageSummary | None = None
    assistant: SessionMessageSummary | None = None


class SessionContentActivity(_Closed):
    waitingForPerson: StrictBool
    launcherSubscriptionTurnIds: list[str] = Field(max_length=MAX_ALLOWED_TURNS)


class SessionContentSummaryResponse(_Closed):
    untrustedContent: Literal[True]
    sessionId: str = Field(min_length=1, max_length=160)
    agentId: str = Field(min_length=1, max_length=160)
    title: str = Field(max_length=160)
    totalTurns: int = Field(ge=0)
    returnedTurns: int = Field(ge=0, le=MAX_ALLOWED_TURNS)
    truncated: StrictBool = False
    redacted: StrictBool = False
    turns: list[SessionTurnSummary] = Field(default_factory=list, max_length=MAX_ALLOWED_TURNS)

    activity: SessionContentActivity | None = None

    @field_validator("untrustedContent", mode="before")
    @classmethod
    def explicitly_untrusted(cls, value: Any) -> Literal[True]:
        if value is not True:
            raise ValueError("Explicit untrusted marker required")
        return True
