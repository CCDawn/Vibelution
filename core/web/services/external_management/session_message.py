"""Deliver one authenticated Launcher subscription message through native collaboration."""
from __future__ import annotations

import re
from contextlib import contextmanager

from core.chat.turn_journal import EVENT_USER_MESSAGE

from .service import ManagementError, build_default_service
from .store import digest
from .workspace import _validated_session_snapshot

_SOURCE = "launcher_assistant_subscription"


class SessionMessageDeferred(ManagementError):
    """This request stopped before the native collaboration owner was called."""

    def __init__(self):
        super().__init__("SESSION_WAITING_FOR_PERSON", 409)


def strict_target(project_root, directory, session_id, agent_id):
    """Use the ordinary Session ACL and disallow the Inbox's normal direct-session fallback."""
    if not session_id or not agent_id:
        raise ManagementError("SESSION_UNAVAILABLE", 404)
    _, row, _, agent = _validated_session_snapshot(project_root, directory, session_id, return_agent=True)
    previous_direct = (agent.get("metadata") or {}).get("previousDirectSessionId")
    if row["agentId"] != agent_id or previous_direct == session_id and agent.get("directSessionId") != session_id:
        raise ManagementError("SESSION_OWNER_CHANGED", 409)


def _message_id(marker):
    return "pa-session-" + marker["requestKey"]


def _origin(parameters, marker):
    return {
        "strictSubscriptionSession": True,
        "sourceKind": "launcher_assistant",
        "sourceSubjectId": "launcher-local",
        "targetProjectId": parameters["target_project_id"],
        "externalSourceAgentId": parameters["source_agent_id"],
        "sourceOperatorSubjectId": marker["subjectId"],
        "subscriptionBodyDigest": parameters.get("textDigest") or digest(parameters["text"]),
    }


def send(native, parameters, marker):
    from core.agent_kernel.adapters import build_agent_message_event
    from core.agent_kernel.service import handle_kernel_event, scoped_project_root

    directory = native._owners()
    session_id, agent_id = parameters["session_id"], parameters["agent_id"]
    strict_target(native.project_root, directory, session_id, agent_id)
    from core.web.services import session_service
    from core.web.services.session.managed_continuation import session_waits_for_person, waits_for_person_rail_enabled

    if waits_for_person_rail_enabled() and session_waits_for_person(session_service, session_id):
        raise SessionMessageDeferred()
    message_id = _message_id(marker)
    event = build_agent_message_event(
        source=_SOURCE,
        sender={"type": "launcher_assistant", "displayName": "个人助理"},
        recipient_agent_ids=[agent_id],
        content=parameters["text"],
        correlation_id=message_id,
        source_id=message_id,
        idempotency_key=message_id,
        event_id=message_id,
        metadata={
            "sourceSessionId": parameters["source_session_id"],
            "sourceMessageId": message_id,
            "targetSessionId": session_id,
            "inboxKind": "agent_direct_message",
            "inboxCreatedBy": _SOURCE,
            "promptEligible": False,
            "messageSummary": "个人助理订阅消息",
        },
    )
    with scoped_project_root(native.project_root):
        handle_kernel_event(event, session_subscription_origin=_origin(parameters, marker))


@contextmanager
def authorize_queued_message(project_root, message, message_id):
    """Revalidate the original grant under its revocation lock before admission."""
    metadata = message["metadata"]
    subject = metadata.get("sourceOperatorSubjectId")
    if not isinstance(subject, str) or not re.fullmatch(r"ops-[a-f0-9]{32}", subject):
        raise ManagementError("SUBJECT_DENIED")
    request_key = message_id.removeprefix("pa-session-")
    service = build_default_service(project_root)
    with service.store.lock("subjects", subject):
        grant = service.store.read(service.store.path("subjects", subject))
        if not grant or grant.get("subject_id") != subject:
            raise ManagementError("SUBJECT_DENIED")
        service._validate_current_grant(grant, subject, "sessions:message:send")
        if "sessions:read" not in grant.get("scopes", []):
            raise ManagementError("SCOPE_DENIED")
        record = service.store.read(service.store.path("requests", request_key))
        request_id = record.get("requestId") if record else None
        if (not isinstance(request_id, str) or service._request_key(subject, "session_message", request_id) != request_key
                or record.get("failure")):
            raise ManagementError("SUBSCRIPTION_INTENT_UNCONFIRMED", 409)
        service._verify_request_identity(record, binding=grant["binding"], action="session_message",
                                         request_id=request_id, subject=subject, key=request_key)
        parameters = {
            "session_id": message.get("targetSessionId"),
            "agent_id": message.get("targetAgentId"),
            "source_agent_id": metadata.get("externalSourceAgentId"),
            "source_session_id": message.get("sourceSessionId"),
            "target_project_id": grant["binding"]["projectId"],
            "textDigest": digest(str(message.get("content") or "").strip()),
        }
        if (parameters != record["parameters"] or metadata.get("targetProjectId") != parameters["target_project_id"]
                or metadata.get("subscriptionBodyDigest") != parameters["textDigest"]):
            raise ManagementError("SUBSCRIPTION_INTENT_UNCONFIRMED", 409)
        yield


def is_subscription_input(event, session_id, agent_id):
    metadata = event.payload.get("metadata")
    return (event.event_type == EVENT_USER_MESSAGE and event.session_id == session_id
            and event.source == "submit_session_message" and event.payload.get("source") == "agent_inbox"
            and isinstance(metadata, dict) and metadata.get("sourceKind") == "launcher_assistant"
            and metadata.get("sourceSubjectId") == "launcher-local"
            and metadata.get("targetSessionId") == session_id and metadata.get("targetAgentId") == agent_id
            and metadata.get("messageId") == event.correlation_id
            and re.fullmatch(r"pa-session-[a-f0-9]{64}", event.correlation_id or "") is not None)


def confirm_delivery(project_root, session_id, agent_id, message_id, origin):
    """Read the exact native input event shared by first delivery and replay."""
    from core.web.services.session.journal_bridge import load_session_conversation_events_by_correlation

    events = load_session_conversation_events_by_correlation(
        session_id, project_root=project_root, correlation_id=message_id, event_type=EVENT_USER_MESSAGE,
    )
    if len(events) != 1:
        return None
    event = events[0]
    metadata = event.payload.get("metadata")
    expected = {**origin, "targetSessionId": session_id, "targetAgentId": agent_id, "messageId": message_id}
    if (not is_subscription_input(event, session_id, agent_id) or not event.turn_id or not event.event_id
            or any(metadata.get(key) != value for key, value in expected.items())):
        return None
    return {"sessionId": session_id, "agentId": agent_id, "targetProjectId": origin["targetProjectId"],
            "messageId": message_id, "turnId": event.turn_id, "eventId": event.event_id}


def confirm(native, parameters, marker):
    directory = native._owners()
    session_id, agent_id = parameters["session_id"], parameters["agent_id"]
    strict_target(native.project_root, directory, session_id, agent_id)
    origin = _origin(parameters, marker)
    origin.pop("strictSubscriptionSession")
    origin["sourceSessionId"] = parameters["source_session_id"]
    return confirm_delivery(native.project_root, session_id, agent_id, _message_id(marker), origin)
