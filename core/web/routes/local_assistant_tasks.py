"""Private Launcher transport; existing external routes retain their policy."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from hashlib import sha256
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from core.infrastructure.launcher_assistant_authority import verify_launcher_authority
from core.web.routes import external_agent
from core.web.services.local_assistant.preflight import MAX_REQUIRED_TOOLS, PermissionProfile, execution_profile
from core.web.services.local_assistant.service import build_local_service, route_service

LOCAL_ASSISTANT_LEASE_SECONDS = 300


def local_service():
    service = build_local_service(external_agent.PROJECT_ROOT)
    # The resident host can spend a full model turn between renewal cycles;
    # its transport must not inherit a short-lived third-party MCP lease.
    service.lease_seconds = LOCAL_ASSISTANT_LEASE_SECONDS
    return service


async def _local_principal(request: Request):
    external_agent._require_control(request)
    capability = request.headers.get("X-Vibelution-Management-Capability", "")
    if (request.headers.get("X-Vibelution-Management-Subject") != "launcher-local"
            or not verify_launcher_authority(capability)):
        raise HTTPException(status_code=403, detail={"code": "LAUNCHER_AUTHORITY_REQUIRED"})
    service = local_service()
    service.request_authority_fingerprint = sha256(capability.encode()).hexdigest()
    token = route_service.set(service)
    try:
        yield
    finally:
        route_service.reset(token)


router = APIRouter()
router.include_router(external_agent.router, prefix="/local-assistant", dependencies=[Depends(_local_principal)])


ToolName = Annotated[str, StringConstraints(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_:-]+$")]


class ExecutionProfileResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    agentId: str = Field(min_length=1, max_length=160)
    permissionProfile: PermissionProfile
    availableTools: list[ToolName] = Field(max_length=256)
    requiredTools: list[ToolName] = Field(max_length=MAX_REQUIRED_TOOLS)
    missingTools: list[ToolName] = Field(max_length=MAX_REQUIRED_TOOLS)
    ready: bool
    grantsPermission: Literal[False]
    snapshotOnly: Literal[True]
    approvalPolicy: Literal["native_per_call"]


@router.get("/local-assistant/v1/external-agent/agents/{agent_id}/execution-profile",
            dependencies=[Depends(_local_principal)], response_model=ExecutionProfileResponse)
def get_execution_profile(agent_id: str, response: Response, permission_profile: PermissionProfile,
                          required_tools: Annotated[list[ToolName] | None, Query()] = None):
    response.headers["Cache-Control"] = "no-store"
    try:
        return execution_profile(route_service.get(), agent_id=agent_id,
                                 permission_profile=permission_profile, required_tools=required_tools or [])
    except Exception as exc:
        raise external_agent._handle_service_error(exc) from exc


class ContactDeliveryPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    state: Literal["delivery_unknown", "received"]


class ContactReplyPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    content: str = Field(min_length=1, max_length=1000)


class ContactReceiptResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schemaVersion: Literal[1]
    taskId: str = Field(min_length=1, max_length=160)
    requestId: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    state: Literal["undelivered", "delivery_unknown", "received", "reply_unknown", "replied"]
    createdAt: float
    untrustedContent: Literal[True]
    businessCompletion: Literal["not_evaluated"]
    reply: str | None = Field(default=None, max_length=1000)
    changed: bool | None = None


class ContactRequestResponse(ContactReceiptResponse):
    content: str = Field(min_length=1, max_length=1000)
    sourceAgentId: str = Field(min_length=1, max_length=160)
    sourceSessionId: str = Field(min_length=1, max_length=160)


class ContactPageResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schemaVersion: Literal[1]
    taskId: str = Field(min_length=1, max_length=160)
    contacts: list[ContactRequestResponse] = Field(max_length=32)


def _contact_task(task_id, capability):
    from core.web.services.local_assistant.contact import owned_task
    return owned_task(route_service.get(), external_agent._require_header(capability, "external Agent task capability"), task_id)


@router.get("/local-assistant/v1/external-agent/tasks/{task_id}/contacts", dependencies=[Depends(_local_principal)],
            response_model=ContactPageResponse, response_model_exclude_none=True)
def list_task_contacts(task_id: str, response: Response,
    task_capability: Annotated[str, Header(alias=external_agent.TASK_CAPABILITY_HEADER)] = ""):
    from core.web.services.local_assistant.contact import contacts_for_project
    response.headers["Cache-Control"] = "no-store"
    try:
        task = _contact_task(task_id, task_capability)
        return contacts_for_project(route_service.get().project_root).pending(task)
    except Exception as exc:
        raise external_agent._handle_service_error(exc) from exc


@router.post("/local-assistant/v1/external-agent/tasks/{task_id}/contacts/{request_id}/delivery", dependencies=[Depends(_local_principal)],
             response_model=ContactReceiptResponse, response_model_exclude_none=True)
def mark_task_contact_delivery(task_id: str, request_id: str, payload: ContactDeliveryPayload, response: Response,
    task_capability: Annotated[str, Header(alias=external_agent.TASK_CAPABILITY_HEADER)] = ""):
    from core.web.services.local_assistant.contact import contacts_for_project
    response.headers["Cache-Control"] = "no-store"
    try:
        task = _contact_task(task_id, task_capability)
        return contacts_for_project(route_service.get().project_root).delivery(task, request_id, payload.state)
    except Exception as exc:
        raise external_agent._handle_service_error(exc) from exc


@router.post("/local-assistant/v1/external-agent/tasks/{task_id}/contacts/{request_id}/reply", dependencies=[Depends(_local_principal)],
             response_model=ContactReceiptResponse, response_model_exclude_none=True)
def reply_task_contact(task_id: str, request_id: str, payload: ContactReplyPayload, response: Response,
    task_capability: Annotated[str, Header(alias=external_agent.TASK_CAPABILITY_HEADER)] = ""):
    from core.web.services.local_assistant.contact import contacts_for_project, deliver_reply
    response.headers["Cache-Control"] = "no-store"
    try:
        task = _contact_task(task_id, task_capability)
        return contacts_for_project(route_service.get().project_root).reply(task, request_id, payload.content, deliver_reply)
    except Exception as exc:
        raise external_agent._handle_service_error(exc) from exc


class CleanupResource(BaseModel):
    kind: str
    count: int
    bytes: int


class CleanupRetained(BaseModel):
    kind: str
    reason: str
    bytes: int | None = None


class CleanupPreviewResponse(BaseModel):
    schemaVersion: Literal[1]
    taskId: str
    revision: int
    status: Literal["ready", "blocked"]
    alreadyDeleted: bool = False
    fingerprint: str
    estimatedBytes: int
    resources: list[CleanupResource]
    retained: list[CleanupRetained]


class CleanupTaskPayload(BaseModel):
    revision: int = Field(strict=True, ge=1)
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class CleanupTaskResponse(BaseModel):
    cleanedSessionId: str | None = None
    cleanedTurnId: str | None = None
    schemaVersion: Literal[1]
    taskId: str
    status: Literal["deleted", "partial", "blocked"]
    alreadyDeleted: bool = False
    releasedBytes: int
    storageDeltaBytes: int | None = None
    retained: list[CleanupRetained]
    failures: list[CleanupRetained]


class SessionCleanupPreviewResponse(CleanupPreviewResponse):
    sessionId: str


class SessionCleanupPayload(CleanupTaskPayload):
    model_config = ConfigDict(extra="forbid")

    sessionId: str = Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")


class SessionCleanupResponse(CleanupTaskResponse):
    sessionId: str


@router.post("/local-assistant/v1/external-agent/tasks/{task_id}/cleanup/preview",
             dependencies=[Depends(_local_principal)], response_model=CleanupPreviewResponse,
             response_model_exclude_none=True)
def preview_local_task_cleanup(task_id: str, response: Response,
    task_capability: Annotated[str, Header(alias=external_agent.TASK_CAPABILITY_HEADER)] = ""):
    from core.web.services.local_assistant.task_cleanup import preview_task_cleanup
    owner_id = external_agent._require_header(task_capability, "external Agent task capability")
    response.headers["Cache-Control"] = "no-store"
    try:
        return preview_task_cleanup(route_service.get(), owner_id=owner_id, task_id=task_id)
    except Exception as exc:
        raise external_agent._handle_service_error(exc) from exc


@router.post("/local-assistant/v1/external-agent/tasks/{task_id}/cleanup",
             dependencies=[Depends(_local_principal)], response_model=CleanupTaskResponse,
             response_model_exclude_none=True)
def cleanup_local_task(task_id: str, payload: CleanupTaskPayload, response: Response,
    task_capability: Annotated[str, Header(alias=external_agent.TASK_CAPABILITY_HEADER)] = ""):
    from core.web.services.local_assistant.task_cleanup import cleanup_task
    owner_id = external_agent._require_header(task_capability, "external Agent task capability")
    response.headers["Cache-Control"] = "no-store"
    try:
        return cleanup_task(route_service.get(), owner_id=owner_id, task_id=task_id,
                            revision=payload.revision, fingerprint=payload.fingerprint)
    except Exception as exc:
        raise external_agent._handle_service_error(exc) from exc


@router.post("/local-assistant/v1/external-agent/tasks/{task_id}/session-cleanup/preview",
             dependencies=[Depends(_local_principal)], response_model=SessionCleanupPreviewResponse,
             response_model_exclude_none=True)
def preview_local_task_session_cleanup(task_id: str, response: Response,
    task_capability: Annotated[str, Header(alias=external_agent.TASK_CAPABILITY_HEADER)] = ""):
    from core.web.services.local_assistant.task_cleanup import preview_task_session_cleanup
    owner_id = external_agent._require_header(task_capability, "external Agent task capability")
    response.headers["Cache-Control"] = "no-store"
    try:
        return preview_task_session_cleanup(route_service.get(), owner_id=owner_id, task_id=task_id)
    except Exception as exc:
        raise external_agent._handle_service_error(exc) from exc


@router.post("/local-assistant/v1/external-agent/tasks/{task_id}/session-cleanup",
             dependencies=[Depends(_local_principal)], response_model=SessionCleanupResponse,
             response_model_exclude_none=True)
def cleanup_local_task_session(task_id: str, payload: SessionCleanupPayload, response: Response,
    task_capability: Annotated[str, Header(alias=external_agent.TASK_CAPABILITY_HEADER)] = ""):
    from core.web.services.local_assistant.task_cleanup import cleanup_task_session
    owner_id = external_agent._require_header(task_capability, "external Agent task capability")
    response.headers["Cache-Control"] = "no-store"
    try:
        return cleanup_task_session(route_service.get(), owner_id=owner_id, task_id=task_id,
                                    session_id=payload.sessionId, revision=payload.revision,
                                    fingerprint=payload.fingerprint)
    except Exception as exc:
        raise external_agent._handle_service_error(exc) from exc


@router.post("/local-assistant/v1/external-agent/legacy-tasks/{task_id}/cleanup/preview",
             dependencies=[Depends(_local_principal)], response_model=CleanupPreviewResponse,
             response_model_exclude_none=True)
def preview_legacy_task_cleanup(task_id: str, response: Response,
    task_capability: Annotated[str, Header(alias=external_agent.TASK_CAPABILITY_HEADER)] = ""):
    from core.web.services.local_assistant.legacy_cleanup import build_legacy_cleanup_service
    from core.web.services.local_assistant.task_cleanup import preview_task_cleanup
    owner_id = external_agent._require_header(task_capability, "external Agent task capability")
    response.headers["Cache-Control"] = "no-store"
    try:
        return preview_task_cleanup(build_legacy_cleanup_service(route_service.get()), owner_id=owner_id, task_id=task_id)
    except Exception as exc:
        raise external_agent._handle_service_error(exc) from exc


@router.post("/local-assistant/v1/external-agent/legacy-tasks/{task_id}/cleanup",
             dependencies=[Depends(_local_principal)], response_model=CleanupTaskResponse,
             response_model_exclude_none=True)
def cleanup_legacy_task(task_id: str, payload: CleanupTaskPayload, response: Response,
    task_capability: Annotated[str, Header(alias=external_agent.TASK_CAPABILITY_HEADER)] = ""):
    from core.web.services.local_assistant.legacy_cleanup import build_legacy_cleanup_service
    from core.web.services.local_assistant.task_cleanup import cleanup_task
    owner_id = external_agent._require_header(task_capability, "external Agent task capability")
    response.headers["Cache-Control"] = "no-store"
    try:
        return cleanup_task(build_legacy_cleanup_service(route_service.get()), owner_id=owner_id, task_id=task_id,
                            revision=payload.revision, fingerprint=payload.fingerprint)
    except Exception as exc:
        raise external_agent._handle_service_error(exc) from exc
