"""Closed wire contracts for read-only platform overview snapshots."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator


OVERVIEW_SECTIONS: tuple[str, ...] = (
    "inventory",
    "freshness",
    "usage",
    "recent_errors",
    "dispatches",
)
OverviewSection = Literal["inventory", "freshness", "usage", "recent_errors", "dispatches"]
OVERVIEW_SCOPE = "platform:overview:read"
# Keep the raw overview payload comfortably below ACTION_RESULT_MODEL_CHARS (8000)
# after the action tool adds its source/projectId/untrustedContent envelope.
OVERVIEW_MAX_CHARS = 7200


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PlatformOverviewQuery(_Closed):
    sections: list[OverviewSection] | None = Field(default=None, min_length=1, max_length=len(OVERVIEW_SECTIONS))
    error_window_hours: int = Field(default=24, ge=1, le=168)

    @field_validator("sections")
    @classmethod
    def unique_sections(cls, value: list[OverviewSection] | None) -> list[OverviewSection] | None:
        if value is not None and len(set(value)) != len(value):
            raise ValueError("Duplicate overview sections are not accepted")
        return value


class PlatformOverviewResponse(_Closed):
    untrustedContent: Literal[True]
    observedAt: str = Field(min_length=1, max_length=64)
    sections: list[OverviewSection] = Field(min_length=1, max_length=len(OVERVIEW_SECTIONS))
    anomalies: list[str] = Field(default_factory=list, max_length=20)
    inventory: dict[str, Any] | None = None
    freshness: dict[str, Any] | None = None
    usage: dict[str, Any] | None = None
    recentErrors: dict[str, Any] | None = None
    dispatches: dict[str, Any] | None = None
    truncated: StrictBool = False
    truncatedFields: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("untrustedContent", mode="before")
    @classmethod
    def explicitly_untrusted(cls, value: Any) -> Literal[True]:
        if value is not True:
            raise ValueError("Explicit untrusted marker required")
        return True
