"""Persistent mailbox transport for a local research mentor run."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from core.infrastructure.file_lock import cross_process_file_lock
from core.infrastructure.owned_process import OwnedProcess

_SOURCE_ROOT = Path(__file__).resolve().parents[2]
_SOURCE = "research_mentor"
_MAX_ENVELOPE_BYTES = 6000


def _label(value: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 120:
        raise ValueError("Mentor message labels must be 1–120 characters without outer whitespace.")
    return value


def _encode(value: dict[str, Any]) -> str:
    return json.dumps(value, allow_nan=False, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


class MentorBus:
    """Send and acknowledge native Agent Kernel messages under a dedicated data root."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()

    def deliver(self, **task) -> dict[str, Any]:
        """Passive delivery remains available for non-waking reports."""
        return self._call("deliver", self._envelope(**task))

    def dispatch(self, task, *, run_id, number, data, parent, offline):
        """Start a private recipient process. Only an admitted signal can run a turn."""
        work = {"run": run_id, "number": number, "data": data, "parent": parent, "offline": offline}
        return self._call("wake", {"envelope": self._envelope(**task), "work": work})

    def _envelope(
        self, *, message_id: str, sender: str, recipient: str, intent: str, payload: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise TypeError("Mentor message payload must be a JSON object.")
        envelope = {
            "messageId": _label(message_id),
            "sender": _label(sender),
            "recipient": _label(recipient),
            "intent": _label(intent),
            "payload": payload,
        }
        body = _encode(envelope)
        if len(body.encode("utf-8")) > _MAX_ENVELOPE_BYTES:
            raise ValueError("Mentor message exceeds the 6000-byte envelope limit.")
        return envelope

    def ack(self, *, message_id: str, recipient: str) -> dict[str, Any]:
        """Mark a persisted inbox message consumed after recipient work completes."""
        return self._call("ack", {"messageId": _label(message_id), "recipient": _label(recipient)})

    def _call(self, action: str, envelope: dict[str, Any]) -> dict[str, Any]:
        # Native runtime paths are bound on import. Bind the private storage
        # before starting Python so the caller's Launcher state stays separate.
        env = dict(os.environ)
        env.pop("VIBELUTION_PROCESS_ROLE", None)
        env.pop("VIBELUTION_ASSISTANT_NATIVE_ROOT", None)
        env.update(
            PYTHONIOENCODING="utf-8",
            VIBELUTION_DATA_HOME=str(self.root / "data"),
            VIBELUTION_CONFIG_HOME=str(self.root / "config"),
            VIBELUTION_CONFIG_PATH=str(self.root / "config" / "config.toml"),
            VIBELUTION_PROJECTS_HOME=str(self.root / "projects"),
        )
        child = OwnedProcess.spawn(
            [sys.executable, "-m", "core.research.mentor_bus", action, str(self.root)],
            cwd=_SOURCE_ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, encoding="utf-8",
        )
        try:
            output, errors_text = child.process.communicate(_encode(envelope), timeout=245 if action == "wake" else 60)
            code = child.process.returncode
        finally:
            child.close()
        if code:
            # Expose only exception types and code locations, never mailbox contents.
            import re

            frames = re.findall(r'File "[^"]*[/\\]([\w.]+)", line (\d+)', errors_text)
            errors = re.findall(r"^([\w.]+(?:Error|Exception)):", errors_text, re.MULTILINE)
            detail = f"{errors[-1:]} {frames[-3:]}"
            raise RuntimeError(f"Mentor message {action} failed: child exited {code} {detail}")
        response = json.loads(output)
        if "conflict" in response:
            raise ValueError(response["conflict"])
        return response


def _ensure_agent(label: str) -> str:
    from core.web.services import agent_directory_service as directory

    for agent in directory.load_state()["agents"]:
        if agent.get("metadata", {}).get("researchMentorRole") == label:
            return agent["agentId"]
    return directory.create_agent_instance(
        display_name=label,
        created_by=_SOURCE,
        metadata={"researchMentorRole": label},
    )["agentId"]


def _read_inbox(agent_id: str, message_id: str) -> dict[str, Any]:
    from core.web.services import agent_directory_service as directory

    count = directory.count_agent_inbox_messages_for_agent(agent_id, status="")
    rows = directory.list_agent_inbox_messages_for_agent(agent_id, status="", limit=count)
    matches = [row for row in rows if row.get("messageId") == message_id]
    if len(matches) != 1:
        raise RuntimeError(f"Expected one native mentor inbox row, found {len(matches)}.")
    return matches[0]


def _run(action: str, root: Path, envelope: dict[str, Any], *, signal=None) -> dict[str, Any]:
    from vibelution_storage import resolve_active_project_storage_paths

    storage = resolve_active_project_storage_paths(_SOURCE_ROOT)
    paths = (root / "data", root / "config", storage.runtime, storage.logs, storage.memory)
    if not all(path.resolve().is_relative_to(root) for path in paths):
        raise RuntimeError("Native state paths resolve outside the private mentor data root.")

    from core.agent_kernel import service as kernel
    from core.agent_kernel.adapters import build_agent_message_event
    from core.agent_kernel.store import KernelJsonlStore
    from core.infrastructure import developer_sandbox

    kernel_root = developer_sandbox.route_workspace_path(_SOURCE_ROOT, "agent_kernel", "agent_kernel", seed=True)
    if not kernel_root.resolve().is_relative_to(root):
        raise RuntimeError("Native kernel resolves outside the private mentor data root.")
    store = KernelJsonlStore(kernel_root)
    inbox_id = "mentor-" + hashlib.sha256(envelope["messageId"].encode("utf-8")).hexdigest()
    with cross_process_file_lock(root / "mentor_bus"):
        try:
            event = kernel.get_kernel_event(inbox_id)
        except kernel.KernelNotFoundError:
            # The append-only event can outlive an interrupted index write.
            event = next((row for row in store.read_stream("events") if row["eventId"] == inbox_id), None)
        recovery = event is not None
        if event is None:
            if action == "ack":
                return {"conflict": "Cannot acknowledge an unknown mentor message."}
            event_payload = build_agent_message_event(
                source=_SOURCE,
                sender={"type": "agent", "id": _ensure_agent(envelope["sender"])},
                recipient_agent_ids=[_ensure_agent(envelope["recipient"])],
                content=_encode(envelope),
                source_id=inbox_id,
                event_id=inbox_id,
                idempotency_key=inbox_id,
                wake_target=signal is not None,
                metadata={"sourceMessageId": inbox_id, "inboxKind": _SOURCE, "promptEligible": False},
            )
            event = kernel.handle_kernel_event(event_payload, inbox_signal=signal)["event"]

        body = event["semanticPayload"]["payload"]["content"]
        stored = json.loads(body)
        if (action != "ack" and body != _encode(envelope)) or stored["recipient"] != envelope["recipient"]:
            return {"conflict": "Mentor message ID already belongs to another envelope or recipient."}

        agent_id = event["recipients"][0]
        row = _read_inbox(agent_id, inbox_id)
        if (
            row["content"] != body
            or row["targetAgentId"] != agent_id
            or row["sourceAgentId"] != event["senderAgentId"]
            or row["targetSessionId"]
            or row["promptEligible"]
        ):
            raise RuntimeError("Native mentor inbox does not match the kernel delivery.")
        if signal is not None:
            if (row["status"] != "pending" or _ensure_agent(stored["recipient"]) != agent_id
                    or _ensure_agent(stored["sender"]) != row["sourceAgentId"]):
                raise ValueError("Inactive or mismatched recipient")
            if recovery:
                # The original event may predate wake support. Requeue only the
                # matching durable pending row, without creating a second event.
                signal(row)
        if action == "ack":
            kernel.ack_agent_inbox_message(agent_id, inbox_id)
            row = _read_inbox(agent_id, inbox_id)
            if row["status"] != "consumed":
                raise RuntimeError("Native mentor inbox acknowledgment was not persisted.")
        return {
            **json.loads(row["content"]),
            **({"recovered": recovery} if signal is not None else {}),
            "kernelEventId": event["eventId"],
            "kernelTaskId": row["metadata"]["kernelTaskId"],
            "inboxMessageId": row["messageId"],
            "recipientAgentId": agent_id,
            "status": row["status"],
        }


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        action, root, request = sys.argv[1], Path(sys.argv[2]), json.load(sys.stdin)
        if action == "wake":
            from core.research.mentor_wake import receive

            receipt = receive(root, request, _run)
        else:
            receipt = _run(action, root, request)
    print(_encode(receipt))