"""Launcher-only adapter for an explicitly subscribed native Session."""
from __future__ import annotations

import hashlib
import json

from pydantic import ValidationError

from core.web.services.external_management.contracts import SessionMessage

from ..actions import execute_native_subscription
from ..dispatch import DispatchError
from .store import SubscriptionStoreError

_BUSY = {"running", "starting", "stopping", "queued", "interrupted", "awaiting_tool"}
_REPLIED = {"", "completed", "succeeded"}
_FINAL = _REPLIED | {"failed", "error", "stopped", "cancelled", "interrupted"}
_READ_SCOPES = {"sessions:read", "sessions:content:read"}
_SEND_SCOPE = "sessions:message:send"
NATIVE_PRE_DISPATCH_REASONS = frozenset({"CONVERSATION_SEND_CANCELLED", "SESSION_WAITING_FOR_PERSON"})


class NativeSubscriptionDeferred(RuntimeError):
    """Internal proof that this exact attempt did not reach native admission."""

    def __init__(self, reason: str, *, request_id: str | None = None):
        if reason not in NATIVE_PRE_DISPATCH_REASONS:
            raise ValueError("Invalid native subscription deferral")
        super().__init__(reason)
        self.reason = reason
        self.request_id = request_id


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _final_reply(turn):
    reply = turn.get("assistant")
    return reply if reply and reply.get("text") and reply.get("status", "") in _FINAL else None


def _meaningful_turns(turns, sent_turns):
    meaningful = []
    for turn in turns:
        assistant = _final_reply(turn)
        user = turn.get("user") if turn["turnId"] not in sent_turns else None
        if assistant or user:
            meaningful.append({"turnId": turn["turnId"], "user": user, "assistant": assistant})
    return meaningful[-3:]


class NativeSessionAdapter:
    def __init__(self, runtime):
        if runtime.get("sourceKind") != "launcher_assistant":
            raise SubscriptionStoreError("ASSISTANT_IDENTITY_INVALID")
        self._origin = {key: runtime[key] for key in ("agentId", "sessionId", "sourceKind")}

    def _request_id(self, target, request_id):
        return "pa-session-" + _digest([self._origin, target, request_id])

    def _call(self, operation, target, *, cancelled, **parameters):
        result = execute_native_subscription(operation, target, cancelled=cancelled, **parameters)
        if not isinstance(result, dict) or result.get("projectId") != target["projectId"]:
            raise SubscriptionStoreError("CONVERSATION_TARGET_BINDING_CHANGED")
        return result

    def _payload(self, target, text):
        return SessionMessage(
            session_id=target["sessionId"], agent_id=target["agentId"], text=text,
            source_agent_id=self._origin["agentId"], source_session_id=self._origin["sessionId"],
        )

    @staticmethod
    def _message_evidence(result, target, receipt_id):
        value = result.get("sessionMessage")
        if (result.get("requestId") != receipt_id or result.get("action") != "session_message"
                or result.get("status") != "completed" or result.get("verified") is not True
                or not isinstance(value, dict) or value.get("sessionId") != target["sessionId"]
                or value.get("agentId") != target["agentId"]
                or value.get("targetProjectId") != target["projectId"]
                or not all(isinstance(value.get(key), str) and value[key] for key in ("messageId", "turnId", "eventId"))):
            return None
        return {"source": "native-session-journal", **value}

    @staticmethod
    def _activity(result, target):
        session, summary = result["session"], result["summary"]
        if (session.get("id") != target["sessionId"] or session.get("agentId") != target["agentId"]
                or summary.get("sessionId") != target["sessionId"] or summary.get("agentId") != target["agentId"]
                or session.get("archived") is not False or summary.get("untrustedContent") is not True):
            raise SubscriptionStoreError("CONVERSATION_TARGET_BINDING_CHANGED")
        status = session.get("status", "").lower()
        activity = summary.get("activity")
        if not isinstance(activity, dict) or type(activity.get("waitingForPerson")) is not bool:
            raise SubscriptionStoreError("SESSION_CONTENT_UNAVAILABLE")
        return status in _BUSY, activity["waitingForPerson"], summary

    def observe(self, target, outbox, *, cancelled):
        try:
            result = self._call("observe", target, cancelled=cancelled)
        except DispatchError as error:
            if error.code in {"SCOPE_DENIED", "SESSION_UNAVAILABLE", "PROJECT_NOT_AUTHORIZED",
                              "RUNTIME_IDENTITY_MISMATCH", "MANAGEMENT_BINDING_REQUIRED",
                              "MANAGEMENT_RECOVERY_REQUIRED", "MANAGEMENT_NOT_BOUND"}:
                return {"fingerprint": _digest([target, error.code]), "baseline": True, "receipts": [],
                        "facts": {"state": "offline", "code": error.code, "untrustedContent": True}}
            raise
        busy, waiting, summary = self._activity(result, target)
        turns = summary["turns"]
        replies = {turn["turnId"] for turn in turns if _final_reply(turn) is not None
                   and turn["assistant"].get("status", "") in _REPLIED}
        receipts, deferred = [], []
        sent_turns = set(summary["activity"]["launcherSubscriptionTurnIds"])
        for item in outbox:
            if item["state"] not in {"reserved", "unknown", "delivered", "replied"} or cancelled():
                continue
            receipt_id = self._request_id(target, item["requestId"])
            evidence = item.get("deliveryEvidence") or {}
            if item["state"] in {"reserved", "unknown"}:
                try:
                    if isinstance(item.get("text"), str):
                        payload = self._payload(target, item["text"])
                        result = self._call("recover_receipt", target, receipt_id=receipt_id, message=payload.text,
                                            origin=self._origin, cancelled=cancelled)
                    else:
                        result = self._call("receipt", target, receipt_id=receipt_id, cancelled=cancelled)
                except NativeSubscriptionDeferred as proof:
                    deferred.append(NativeSubscriptionDeferred(proof.reason, request_id=item["requestId"]))
                    continue
                except (DispatchError, ValidationError):
                    continue  # The original request is unresolved. Observation never resends it.
                evidence = self._message_evidence(result, target, receipt_id) or {}
            turn_id = evidence.get("turnId")
            if not turn_id:
                continue
            sent_turns.add(turn_id)
            state = "replied" if turn_id in replies else "delivered"
            if item["state"] != state and item["state"] != "replied":
                receipts.append({"requestId": item["requestId"], "state": state, "evidence": evidence})

        meaningful = _meaningful_turns(turns, sent_turns)
        facts = {"state": "waiting_human" if waiting else "busy" if busy else "idle",
                 "busy": busy, "waiting": waiting, "turns": meaningful, "untrustedContent": True}
        if any(item["state"] == "queued" for item in outbox) and not cancelled():
            scopes = set(self._call("authorization", target, cancelled=cancelled).get("scopes", []))
            if _SEND_SCOPE not in scopes:
                facts["sendCode"] = "SCOPE_DENIED"
        return {"fingerprint": _digest([target, waiting, meaningful]), "facts": facts, "receipts": receipts,
                "deferred": deferred}

    def send(self, target, text, request_id, reserve, *, cancelled, observation_matches=None):
        if cancelled():
            return {"state": "queued"}
        try:
            payload = self._payload(target, text)
        except ValidationError:
            return {"state": "queued", "evidence": {"reason": "INVALID_INPUT"}}
        scopes = set(self._call("authorization", target, cancelled=cancelled).get("scopes", []))
        if not (_READ_SCOPES | {_SEND_SCOPE}) <= scopes:
            return {"state": "queued", "evidence": {"reason": "SCOPE_DENIED"}}
        result = self._call("observe", target, cancelled=cancelled)
        busy, waiting, summary = self._activity(result, target)
        if busy or waiting or cancelled():
            return {"state": "queued"}
        if observation_matches is not None:
            meaningful = _meaningful_turns(summary["turns"], set(summary["activity"]["launcherSubscriptionTurnIds"]))
            if not observation_matches(_digest([target, waiting, meaningful])):
                return {"state": "observation_changed"}
        if reserve().get("acquired") is not True:
            return {"state": "queued"}
        receipt_id = self._request_id(target, request_id)
        try:
            result = self._call("send", target, receipt_id=receipt_id, message=payload.text,
                                origin=self._origin, cancelled=cancelled)
        except NativeSubscriptionDeferred as deferred:
            return deferred
        evidence = self._message_evidence(result, target, receipt_id)
        return {"state": "delivered", "evidence": evidence} if evidence else {"state": "unknown"}
