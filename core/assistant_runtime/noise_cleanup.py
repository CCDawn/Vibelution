"""Governed model access to Launcher whole-task cleanup."""
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import Field, ValidationError

from .task_cleanup import CleanupExecute, CleanupPreview, DispatchTarget, TeamTarget, _Closed


class _DispatchTarget(DispatchTarget):
    localOnly: Literal[False] = False


class _TeamTarget(TeamTarget):
    localOnly: Literal[False] = False


class NoiseCleanupPreview(_Closed):
    targets: list[Annotated[_DispatchTarget | _TeamTarget, Field(discriminator="kind")]] = Field(
        min_length=1, max_length=8)


class NoiseCleanupExecute(NoiseCleanupPreview):
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


async def noise_cleanup(dispatch, args, runtime, *, execute):
    cleanup = getattr(dispatch, "model_task_cleanup", None)
    if cleanup is None or not isinstance(runtime, dict):
        return {"ok": False, "status": "blocked", "code": "TASK_CLEANUP_IDENTITY_UNAVAILABLE"}
    identity = {"agentId": runtime.get("agentId"), "directSessionId": runtime.get("sessionId")}
    try:
        if execute:
            return await cleanup.execute(CleanupExecute(**identity, **args))
        result = await cleanup.preview(CleanupPreview(**identity, **args))
    except ValidationError:
        return {"ok": False, "status": "blocked", "code": "TASK_CLEANUP_IDENTITY_UNAVAILABLE"}
    except HTTPException as error:
        return {"ok": False, "status": "blocked", **error.detail}
    fingerprint = result.pop("fingerprint")
    if any(item["status"] == "ready" and not item.get("alreadyDeleted") for item in result["items"]):
        result["executeArguments"] = {**args, "fingerprint": fingerprint}
    return result
