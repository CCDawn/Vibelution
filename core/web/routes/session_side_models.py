"""Public contracts for leftover session side routes.

Child-create returns a large parent/child pair; tool-approvals and review
candidates are still evolving. Only identity fields are required. Extras must
pass through. Routes must use response_model_exclude_unset=True so missing
optional fields stay absent instead of being filled with empty defaults.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SessionExternalToolApprovalPreviewResponse(BaseModel):
    """Bound preview for a session-owned external task approval.

    Only the frozen, whitelisted approval facts cross to the workbench; task
    capability/owner/lease fields stay on the backend.
    """

    model_config = ConfigDict(extra="ignore")

    taskId: str
    sessionId: str
    agentId: str
    requestId: str
    turnId: str
    callId: str
    toolName: str
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    approval: str
    risk: str
    permissionPreset: str
    decisionFingerprint: str
    configRevision: int
    configHash: str
    argumentsJson: str
    executionArgumentsJson: str


class SessionChildCreateResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    childSessionId: str = ""
    parentSessionId: str = ""
    status: str = ""


class SessionToolApprovalItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    requestId: str = ""
    sessionId: str = ""


class SessionToolBundleResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    sessionId: str = ""
    requestId: str = ""


class SessionChatReviewCandidateResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    candidateId: str = ""
    sessionId: str = ""


class SessionMessageCurationPayload(BaseModel):
    model_config = ConfigDict(extra="allow")

    action: str = ""


class SessionMessageCurationResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    sessionId: str = ""
    messageId: str = ""
    action: str = ""
    status: str = ""
    candidateId: str = ""
    caseId: str = ""
    modelId: str = ""
    datasetName: str = ""
    summary: str = ""


class SessionMessageCurationStateResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    sessionId: str = ""
    captureEnabled: bool = False
    items: list[dict[str, Any]] = []
    countsByModel: list[dict[str, Any]] = []
