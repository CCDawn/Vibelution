"""Private Launcher transport for native platform-cleanup operations."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.web.routes.local_assistant_tasks import _local_principal

_SESSION_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$"


class ArchivedSessionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    sessionId: str = Field(min_length=1, max_length=160, pattern=_SESSION_ID_PATTERN)


class ArchivedAgentPurgePayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    agentId: str = Field(min_length=1, max_length=160, pattern=_SESSION_ID_PATTERN)
    expectedConfigRevision: int | None = Field(default=None, ge=1)

    @field_validator("expectedConfigRevision", mode="before")
    @classmethod
    def _reject_bool_revision(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("expectedConfigRevision must be an integer")
        return value


router = APIRouter()


def _failed_result() -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "ok": False,
        "status": "failed",
        "error": "operation_failed",
    }


def _execute(callback) -> dict[str, Any]:
    try:
        result = callback()
    except Exception:
        return _failed_result()
    return result if isinstance(result, dict) else _failed_result()


@router.post(
    "/local-assistant/v1/platform-cleanup/sessions/archived/delete",
    dependencies=[Depends(_local_principal)],
)
def delete_archived_session_for_cleanup_route(
    payload: ArchivedSessionPayload,
    response: Response,
) -> dict[str, Any]:
    from core.web.services.local_assistant import platform_cleanup_native

    response.headers["Cache-Control"] = "no-store"
    return _execute(
        lambda: platform_cleanup_native.delete_archived_session(payload.sessionId)
    )


@router.post(
    "/local-assistant/v1/platform-cleanup/sessions/retired/purge",
    dependencies=[Depends(_local_principal)],
)
def purge_retired_session_record_route(
    payload: ArchivedSessionPayload,
    response: Response,
) -> dict[str, Any]:
    from core.web.services.local_assistant import platform_cleanup_native

    response.headers["Cache-Control"] = "no-store"
    return _execute(
        lambda: platform_cleanup_native.purge_retired_session_record(payload.sessionId)
    )


@router.post(
    "/local-assistant/v1/platform-cleanup/agents/archived/purge",
    dependencies=[Depends(_local_principal)],
)
def purge_archived_agent_route(
    payload: ArchivedAgentPurgePayload,
    response: Response,
) -> dict[str, Any]:
    from core.web.services.local_assistant import platform_cleanup_native

    response.headers["Cache-Control"] = "no-store"
    return _execute(
        lambda: platform_cleanup_native.purge_archived_agent(
            payload.agentId,
            expected_config_revision=payload.expectedConfigRevision,
        )
    )
