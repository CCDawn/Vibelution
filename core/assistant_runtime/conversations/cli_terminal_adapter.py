"""Launcher subscription adapter for a project-bound Codex CLI terminal."""

from __future__ import annotations

from pydantic import ValidationError

from core.web.services.external_management.cli_terminal_contracts import (
    CLI_READ_SCOPES,
    CliTerminalReadResponse,
    CliTerminalReceipt,
    CliTerminalTask,
)

from ..dispatch import DispatchError
from .native_adapter import NativeSubscriptionDeferred, _digest
from .store import SubscriptionStoreError

_TASK_ACTION = "cli_terminal_task"
_REQUIRED_SCOPES = {*CLI_READ_SCOPES, "operations:control"}
_WAITING_STATES = {"ready": "idle", "busy": "busy", "unknown": "waiting_idle", "closed": "closed"}


class CliTerminalAdapter:
    def __init__(self, runtime):
        if runtime.get("sourceKind") != "launcher_assistant":
            raise SubscriptionStoreError("ASSISTANT_IDENTITY_INVALID")
        self._origin = {key: runtime[key] for key in ("agentId", "sessionId", "sourceKind")}

    def _request_id(self, target, request_id):
        return "pa-cli-" + _digest([self._origin, target, request_id])

    def _call(self, operation, target, *, cancelled, **parameters):
        from ..actions import execute_cli_terminal_subscription

        result = execute_cli_terminal_subscription(
            operation, target, origin=self._origin, cancelled=cancelled, **parameters,
        )
        if not isinstance(result, dict) or result.get("projectId") != target["projectId"]:
            raise SubscriptionStoreError("CONVERSATION_TARGET_BINDING_CHANGED")
        return result

    def _read(self, target, *, cancelled, receipt_id=None):
        result = self._call("observe", target, cancelled=cancelled, receipt_id=receipt_id)
        if (result.get("sourceSessionId"), result.get("terminalSessionId"), result.get("agentType")) != (
            target["sessionId"], target["terminalSessionId"], "codex_code",
        ):
            raise SubscriptionStoreError("CONVERSATION_TARGET_BINDING_CHANGED")
        try:
            terminal = CliTerminalReadResponse.model_validate(result)
        except ValidationError:
            raise SubscriptionStoreError("CONVERSATION_OBSERVATION_INVALID") from None
        if terminal.task is not None and terminal.task.sourceRequestId not in {None, receipt_id}:
            raise SubscriptionStoreError("CONVERSATION_TARGET_BINDING_CHANGED")
        return terminal

    @staticmethod
    def _waiting(terminal):
        if not terminal.alive or terminal.waiting == "closed":
            return "closed"
        if terminal.busy or terminal.waiting == "busy":
            return "busy"
        return terminal.waiting

    @staticmethod
    def _task_evidence(result, terminal, receipt_id):
        if (result.get("requestId"), result.get("action"), result.get("status")) != (
            receipt_id, _TASK_ACTION, "completed",
        ) or result.get("verified") is not True:
            return None
        try:
            receipt = CliTerminalReceipt.model_validate(result.get("cliTerminal"))
        except ValidationError:
            return None
        if (receipt.sourceSessionId, receipt.terminalSessionId, receipt.mode, receipt.action) != (
            terminal.sourceSessionId, terminal.terminalSessionId, terminal.mode, _TASK_ACTION,
        ):
            return None
        return {"source": "native-cli-task", "requestId": receipt_id, "taskId": receipt.taskId,
                "terminalSessionId": receipt.terminalSessionId, "mode": receipt.mode, "taskStatus": receipt.status}

    @staticmethod
    def validate_task(target, text):
        try:
            return CliTerminalTask(source_session_id=target["sessionId"], terminal_session_id=target["terminalSessionId"],
                                   task=text).task
        except ValidationError:
            raise SubscriptionStoreError("INVALID_INPUT") from None

    def observe(self, target, outbox, *, cancelled):
        terminal = self._read(target, cancelled=cancelled)
        waiting = self._waiting(terminal)
        facts = {"state": _WAITING_STATES[waiting], "busy": waiting == "busy", "waiting": waiting != "ready",
                 "terminalWaiting": waiting, "status": terminal.status, "alive": terminal.alive,
                 "mode": terminal.mode, "output": terminal.output, "outputReset": terminal.outputReset,
                 "nextCursor": terminal.nextCursor, "untrustedContent": True}
        if terminal.task is not None:
            facts["task"] = terminal.task.model_dump()
        receipts = []
        for item in outbox:
            state = item["state"]
            if state not in {"reserved", "unknown", "delivered"} or cancelled():
                continue
            request_id = item["requestId"]
            receipt_id = self._request_id(target, request_id)
            evidence = item.get("evidence") or {}
            try:
                if state != "delivered":
                    receipt = self._call("receipt", target, receipt_id=receipt_id, cancelled=cancelled)
                    evidence = self._task_evidence(receipt, terminal, receipt_id)
                    if evidence is None:
                        continue
            except DispatchError:
                continue  # Resolve only the original request, even if receipt is unavailable.
            reconciled = "delivered" if state != "delivered" else None
            if evidence.get("taskId") and evidence.get("mode") == terminal.mode and not cancelled():
                try:
                    readback = self._read(target, receipt_id=receipt_id, cancelled=cancelled)
                    task = readback.task if readback.mode == terminal.mode else None
                except DispatchError:
                    task = None  # Accepted work remains delivered while native status is unavailable.
                if task is not None and (task.taskId, task.sourceRequestId) == (evidence["taskId"], receipt_id):
                    facts["task"] = task.model_dump()
                    if task.status == "completed":
                        evidence = {**evidence, "taskStatus": task.status}
                        reconciled = "replied"
            if reconciled is not None:
                receipts.append({"requestId": request_id, "state": reconciled, "evidence": evidence})
        return {"fingerprint": terminal.fingerprint, "facts": facts, "receipts": receipts}

    def send(self, target, text, request_id, reserve, *, cancelled, observation_matches=None):
        if cancelled():
            return {"state": "queued"}
        try:
            message = self.validate_task(target, text)
        except SubscriptionStoreError:
            return {"state": "queued", "evidence": {"reason": "INVALID_INPUT"}}
        scopes = set(self._call("authorization", target, cancelled=cancelled).get("scopes", []))
        if not _REQUIRED_SCOPES <= scopes:
            return {"state": "queued", "evidence": {"reason": "SCOPE_DENIED"}}
        terminal = self._read(target, cancelled=cancelled)
        if self._waiting(terminal) != "ready" or cancelled():
            return {"state": "waiting_idle"}
        if observation_matches is not None and not observation_matches(terminal.fingerprint):
            return {"state": "observation_changed"}
        if reserve().get("acquired") is not True:
            return {"state": "queued"}
        receipt_id = self._request_id(target, request_id)
        try:
            result = self._call("send", target, receipt_id=receipt_id, message=message, cancelled=cancelled)
        except NativeSubscriptionDeferred as proof:
            return proof
        evidence = self._task_evidence(result, terminal, receipt_id)
        return {"state": "delivered", "evidence": evidence} if evidence else {"state": "unknown"}
