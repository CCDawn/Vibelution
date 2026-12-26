"""Bounded, evidence-driven continuation for Dawn.

The research ledger owns results. A director consumes verified observations and
can choose only registered, reviewed operations. It never evaluates model code,
leases GPUs directly, or accepts an operator command from a model.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol


class Control(Protocol):
    def handle(self, request: dict) -> dict: ...
    def claim(self, task_id: str, revision: int) -> bool: ...
    def finish(self, task_id: str) -> bool: ...


@dataclass(frozen=True)
class Evidence:
    goal: str
    question: str
    revision: str
    refs: tuple[str, ...]

    def key(self) -> str:
        values = (self.goal, self.question, self.revision, *self.refs)
        if not self.refs or any(not isinstance(v, str) or not v.strip() for v in values):
            raise ValueError("missing objective or reviewed evidence")
        return hashlib.sha256(json.dumps(values).encode()).hexdigest()


@dataclass(frozen=True)
class Choice:
    action: str
    context: str
    reason: str
    falsifier: str


@dataclass(frozen=True)
class Operation:
    run: Callable[[str], None]
    # Reconnect must observe the original operation without dispatching again.
    verified: Callable[[str], bool]


def status(control: Control) -> dict:
    state = control.handle({"action": "status", "requestId": "director"})
    if not state.get("ok"):
        raise RuntimeError("control state unavailable")
    return state


def advance(
    control: Control,
    evidence: Evidence,
    options: Mapping[str, Operation],
    choose: Callable[[Evidence, str, tuple[str, ...]], Choice],
) -> str:
    """Advance at most one reviewed operation per wake, with a durable safe point.

    Keep the same observation and options until the active operation has a
    validated receipt. A transport failure does not release the claim.
    """
    state = status(control)
    prefix = evidence.key()
    allowed = {"probe", "diagnose", "review", "retrieve", "replicate", "synthesize"}
    if not options or not set(options) <= allowed:
        raise ValueError("unsafe or empty candidate set")
    active = state["active"]
    if active is not None:
        for name, operation in options.items():
            if active == f"{name}:{prefix}":
                return _settle(control, operation, active)
        return "unresolved"
    if state["mode"] != "auto":
        return state["mode"]

    choice = choose(evidence, state["guidance"], tuple(sorted(options)))
    if choice.context != prefix or not choice.reason.strip() or not choice.falsifier.strip():
        raise ValueError("unbound or unfalsifiable decision")
    if choice.action == "hold":
        return "hold"
    if choice.action not in options:
        raise ValueError("decision outside reviewed scope")
    operation = options[choice.action]
    key = f"{choice.action}:{prefix}"
    if operation.verified(key):
        return "recorded"
    if not control.claim(key, state["revision"]):
        return "superseded"
    operation.run(key)
    return _settle(control, operation, key)


def _settle(control: Control, operation: Operation, key: str) -> str:
    if not operation.verified(key):
        return "pending"
    if not control.finish(key):
        return "superseded"
    return "verified"
