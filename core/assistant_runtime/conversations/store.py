"""Persist bounded bindings, observation cursors, and dispatch/report receipts."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import unicodedata
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path

from core.assistant_runtime.migration_io import (
    check_path,
    pinned_mutable_file,
    pinned_target_directory,
    read_stable_file,
    strict_json,
    validate_path,
)
from core.infrastructure.atomic_io import atomic_write_text
from core.infrastructure.file_lock import cross_process_file_lock, lock_path_for
from .events import CONVERSATION_SUBSCRIPTION, conversation_event

MAX_SUBSCRIPTIONS = 128
MAX_OUTBOX = 64
MAX_RECENT_RECEIPTS = 64
MAX_ARCHIVE_BYTES = 8192
MAX_REPORT_ARCHIVE_BYTES = 32 * 1024
MAX_EVENTS = 32
MAX_REPORTS = 128
MAX_GOAL = 2000
MAX_CRITERIA = 8
MAX_CRITERION_DESCRIPTION = 400
MAX_CRITERION_EVIDENCE = 512
MAX_TEXT = 8000
MAX_FACTS = 4000
MAX_EVIDENCE = 2000
MAX_STORAGE_BYTES = 16 * 1024 * 1024
_SCHEMA_VERSION = 4
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}")
CRITERION_ID_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}"
_CRITERION_ID = re.compile(CRITERION_ID_PATTERN)
_DIGEST = re.compile(r"[0-9a-f]{64}")
_EVENT_ID = re.compile(r"conversation-[0-9a-f]{64}")
_FOLLOWUP_ID = re.compile(r"acceptance-[0-9a-f]{64}")
_SEND_TRANSITIONS = {
    "queued": set(),
    "reserved": {"unknown", "delivered", "replied"},
    "unknown": {"delivered", "replied"},
    "delivered": {"replied"},
    "replied": set(),
    "cancelled": set(),
}
_FINAL_SEND_STATES = {"replied", "cancelled"}
_EVENT_STATES = {"pending", "superseded", "reported", "dismissed"}
_ASSESSMENT_OUTCOMES = {"progress", "milestone", "completed", "needs_user", "failed"}
_CRITERION_STATUSES = {"passed", "missing", "needs_user"}
_NOTICE_TITLES = {
    "milestone": "托管会话有关键进展",
    "completed": "托管会话目标已完成",
    "needs_user": "托管会话需要你决定",
    "failed": "托管会话遇到问题",
}
_NOTICE_OUTCOMES = {"shown", "failed", "unknown"}
_NOTICE_STATES = {"not_eligible", "pending", "reserved", *_NOTICE_OUTCOMES}
_TURN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}")


class SubscriptionStoreError(RuntimeError):
    """Stable diagnostic code without target content or system paths."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _require(condition: bool, code: str = "CONVERSATION_SUBSCRIPTION_INVALID") -> None:
    if not condition:
        raise SubscriptionStoreError(code)


def _identifier(value: str, pattern: re.Pattern = _ID) -> str:
    _require(isinstance(value, str) and pattern.fullmatch(value) is not None)
    return value


def _string(value: str, limit: int, *, allow_empty: bool = False, multiline: bool = False) -> str:
    allowed_controls = "\n\r\t" if multiline else ""
    _require(isinstance(value, str) and len(value) <= limit and (allow_empty or bool(value.strip()))
             and all(ord(char) >= 32 or char in allowed_controls for char in value)
             and "\x7f" not in value)
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise SubscriptionStoreError("CONVERSATION_SUBSCRIPTION_INVALID") from None
    return value


def _when(value: datetime | str | None = None) -> str:
    if value is None:
        return datetime.now(timezone.utc).isoformat()
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(_string(value, 64))
        _require(isinstance(value, datetime) and value.utcoffset() is not None)
        return value.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        raise SubscriptionStoreError("CONVERSATION_SUBSCRIPTION_INVALID") from None


def _validate_timestamp(value: str) -> None:
    _require(_when(_string(value, 64)) == value)


def _target(value: dict) -> dict:
    _require(isinstance(value, dict))
    kind = value.get("kind")
    if kind == "codex_desktop":
        required = {"kind", "app", "project", "title", "anchor"}
        _require(required <= set(value) <= required | {"windowHint"} and value["app"] == "codex")
        _string(value["project"], 512, allow_empty=True)
        _string(value["title"], 512)
        _string(value["anchor"], 512)
        if "windowHint" in value:
            _string(value["windowHint"], 512)
    elif kind == "native_session":
        _require(set(value) == {"kind", "projectId", "agentId", "sessionId"})
        for key in ("projectId", "agentId", "sessionId"):
            _string(value[key], 160)
            _require(value[key] == value[key].strip())
    elif kind == "cli_terminal":
        _require(set(value) == {"kind", "projectId", "sessionId", "terminalSessionId"})
        for key in ("projectId", "sessionId", "terminalSessionId"):
            _identifier(value[key])
    else:
        _require(False)
    return dict(value)


def _metadata(value: dict, limit: int) -> dict:
    """Snapshot plain JSON metadata with explicit size and nesting bounds."""
    _require(isinstance(value, dict))

    remaining = limit

    def verify(item, depth):
        nonlocal remaining
        remaining -= 1
        _require(depth <= 5 and remaining >= 0)
        if isinstance(item, dict):
            _require(len(item) <= 64)
            for key, entry in item.items():
                remaining -= len(_string(key, 100))
                verify(entry, depth + 1)
        elif isinstance(item, list):
            _require(len(item) <= 64)
            for entry in item:
                verify(entry, depth + 1)
        elif isinstance(item, str):
            remaining -= len(_string(item, limit, allow_empty=True, multiline=True))
            _require(remaining >= 0)
        elif type(item) is int:
            _require(-(2**63) <= item < 2**63)
        else:
            _require(item is None or type(item) in {bool, float})

    verify(value, 0)
    try:
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        raise SubscriptionStoreError("CONVERSATION_SUBSCRIPTION_INVALID") from None
    _require(len(raw) <= limit)
    return json.loads(raw)


def _event_id(agent_id: str, subscription_id: str, revision: int, fingerprint: str) -> str:
    payload = f"{agent_id}\0{subscription_id}\0{revision}\0{fingerprint}"
    return "conversation-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _cursor_token(subscription_id: str, revision: int, fingerprint: str | None) -> str | None:
    if fingerprint is None:
        return None
    return _event_id("", subscription_id, revision, fingerprint)


def _fields(value: dict, names: str) -> None:
    _require(isinstance(value, dict) and set(value) == set(names.split()))


_ROW_FIELDS = (
    "subscriptionId target goal status createdAt updatedAt cursor lastChangeAt "
    "observation baselinePending revision outbox events"
)


def validate_acceptance_criteria(criteria: list[dict]) -> None:
    _require(isinstance(criteria, list) and 1 <= len(criteria) <= MAX_CRITERIA)
    ids = set()
    for criterion in criteria:
        _fields(criterion, "id description")
        criterion_id = _identifier(criterion["id"], _CRITERION_ID)
        description = _string(criterion["description"], MAX_CRITERION_DESCRIPTION)
        _require(criterion_id not in ids and all(unicodedata.category(char) not in {"Cc", "Cf", "Zl", "Zp"}
                                                 for char in description))
        ids.add(criterion_id)


def _criterion_results(criteria, results, outcome) -> list[dict]:
    _require(isinstance(results, list) and len(results) == len(criteria),
             "CONVERSATION_CRITERION_RESULTS_REQUIRED")
    by_id = {}
    ids = [criterion["id"] for criterion in criteria]
    for result in results:
        opted_in = isinstance(result, dict) and "followUp" in result
        _fields(result, "id status evidenceRef followUp" if opted_in else "id status evidenceRef")
        criterion_id = _identifier(result["id"], _CRITERION_ID)
        _require(criterion_id in ids and criterion_id not in by_id, "CONVERSATION_CRITERION_RESULT_INVALID")
        _require(isinstance(result["status"], str) and result["status"] in _CRITERION_STATUSES)
        _string(result["evidenceRef"], MAX_CRITERION_EVIDENCE)
        if opted_in:
            _require(result["followUp"] is True and result["status"] == "missing" and outcome != "needs_user",
                     "CONVERSATION_ACCEPTANCE_FOLLOWUP_INELIGIBLE")
        by_id[criterion_id] = result
    statuses = {result["status"] for result in results}
    _require(outcome != "completed" or statuses == {"passed"}, "CONVERSATION_ACCEPTANCE_INCOMPLETE")
    _require("needs_user" not in statuses or outcome == "needs_user", "CONVERSATION_ACCEPTANCE_NEEDS_USER")
    return [by_id[criterion_id] for criterion_id in ids]


def _followup_id(agent_id: str, subscription_id: str, criterion_id: str, evidence_ref: str) -> str:
    payload = json.dumps([agent_id, subscription_id, criterion_id, evidence_ref],
                         ensure_ascii=False, separators=(",", ":"))
    return "acceptance-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def send_eligible(row: dict, request_id: str, agent_id: str) -> bool:
    followups = row.get("acceptanceFollowups", {})
    criterion_id = next((key for key, value in followups.items() if request_id == value), None)
    if criterion_id is None:
        return True
    assessment = row["assessment"]
    if (assessment is None or assessment["cursor"] != row["cursor"]
            or assessment.get("revision") != row.get("revision")):
        return False
    return any(
        item["id"] == criterion_id and item.get("followUp") is True
        and request_id == _followup_id(agent_id, row["subscriptionId"], criterion_id, item["evidenceRef"])
        for item in assessment["criterionResults"]
    )


def _validate_assessment(assessment: dict, criteria: list[dict] | None) -> None:
    fields = "outcome evidenceRef cursor turnId revision"
    _fields(assessment, fields if criteria is None else fields + " criterionResults")
    _require(assessment["outcome"] in _ASSESSMENT_OUTCOMES
             and type(assessment["revision"]) is int and 1 <= assessment["revision"] < 2**53)
    _string(assessment["evidenceRef"], 512)
    _string(assessment["cursor"], 256)
    _identifier(assessment["turnId"], _TURN_ID)
    if criteria is not None:
        results = assessment["criterionResults"]
        _require(results == _criterion_results(criteria, results, assessment["outcome"]))


def _validate_report(report: dict, event_id: str, criteria: list[dict] | None) -> None:
    fields = "eventId reportRef assessment reportedAt unread noticeState"
    if isinstance(report, dict) and "archiveKey" in report:
        _identifier(report["archiveKey"], _DIGEST)
        fields += " archiveKey"
    _fields(report, fields)
    _identifier(event_id, _EVENT_ID)
    _require(report["eventId"] == event_id and type(report["unread"]) is bool
             and report["noticeState"] in _NOTICE_STATES)
    _string(report["reportRef"], 512)
    _validate_timestamp(report["reportedAt"])
    assessment = report["assessment"]
    if assessment is not None:
        _validate_assessment(assessment, criteria)
        _require(_matches_report_turn(report["reportRef"], assessment["turnId"]))
    critical = assessment is not None and assessment["outcome"] in _NOTICE_TITLES
    _require(critical == (report["noticeState"] != "not_eligible"))


def _matches_report_turn(report_ref: str, turn_id: str) -> bool:
    session, delimiter, report_turn = report_ref.rpartition("/")
    return bool(session and delimiter and report_turn == turn_id)


def _validate_send(request_id: str, send: dict) -> None:
    _identifier(request_id)
    _fields(send, "requestId state text contentHash evidence deliveryEvidence createdAt updatedAt")
    _require(send["requestId"] == request_id and send["state"] in _SEND_TRANSITIONS)
    content_hash = _identifier(send["contentHash"], _DIGEST)
    if send["state"] == "cancelled":
        _identifier(request_id, _FOLLOWUP_ID)
    if send["state"] in {"delivered", *_FINAL_SEND_STATES}:
        _require(send["text"] is None and bool(send["evidence"]))
    else:
        text = _string(send["text"], MAX_TEXT, multiline=True)
        _require(hashlib.sha256(text.encode("utf-8")).hexdigest() == content_hash)
    _metadata(send["evidence"], MAX_EVIDENCE)
    _metadata(send["deliveryEvidence"], MAX_EVIDENCE)
    _require(send["state"] == "replied" or not send["deliveryEvidence"])
    _validate_timestamp(send["createdAt"])
    _validate_timestamp(send["updatedAt"])


def _validate_row(row: dict, subscription_id: str, agent_id: str) -> None:
    fields = _ROW_FIELDS + " assessment reports receipts"
    if isinstance(row, dict) and "acceptanceCriteria" in row:
        fields += " acceptanceCriteria"
        if "acceptanceFollowups" in row:
            fields += " acceptanceFollowups"
    _fields(row, fields)
    criteria = row.get("acceptanceCriteria")
    if "acceptanceCriteria" in row:
        validate_acceptance_criteria(criteria)
    if "acceptanceFollowups" in row:
        followups = row["acceptanceFollowups"]
        _require(isinstance(followups, dict) and set(followups) <= {criterion["id"] for criterion in criteria})
        for request_id in followups.values():
            _identifier(request_id, _FOLLOWUP_ID)
    _require(row["subscriptionId"] == subscription_id)
    _target(row["target"])
    _string(row["goal"], MAX_GOAL, multiline=True)
    _require(row["status"] in {"active", "paused", "cancelled"})
    _validate_timestamp(row["createdAt"])
    _validate_timestamp(row["updatedAt"])
    _require(type(row["baselinePending"]) is bool
             and type(row["revision"]) is int and 0 <= row["revision"] < 2**53)
    if row["cursor"] is None:
        _require(row["observation"] is None and row["lastChangeAt"] is None and not row["revision"])
    else:
        _string(row["cursor"], 256)
        _require(row["lastChangeAt"] is not None)
        _validate_timestamp(row["lastChangeAt"])
        observation = row["observation"]
        _fields(observation, "facts observedAt")
        _metadata(observation["facts"], MAX_FACTS)
        _validate_timestamp(observation["observedAt"])

    _require(isinstance(row["outbox"], dict) and len(row["outbox"]) <= MAX_OUTBOX)
    _require(isinstance(row["receipts"], dict) and len(row["receipts"]) <= MAX_RECENT_RECEIPTS)
    _require(not row["outbox"].keys() & row["receipts"].keys())
    for request_id, send in row["outbox"].items():
        _validate_send(request_id, send)
        _require(send["state"] not in _FINAL_SEND_STATES)
    for request_id, send in row["receipts"].items():
        _validate_send(request_id, send)
        _require(send["state"] in _FINAL_SEND_STATES)

    _require(isinstance(row["events"], dict) and len(row["events"]) <= MAX_EVENTS)
    pending = 0
    for event_id, event in row["events"].items():
        _fields(event, "eventId fingerprint revision state createdAt reportRef reportTurn reportAdmitted assessment")
        _require(type(event["reportAdmitted"]) is bool and (not event["reportAdmitted"] or bool(event["reportTurn"])))
        if event["reportTurn"]:
            _identifier(event["reportTurn"], _TURN_ID)
        else:
            _require(event["reportTurn"] == "")
        if event["assessment"] is not None:
            _validate_assessment(event["assessment"], criteria)
            _require(event["assessment"]["turnId"] == event["reportTurn"]
                     and event["assessment"]["cursor"] == event["fingerprint"]
                     and event["assessment"]["revision"] == event["revision"])
        _require(event["eventId"] == event_id and event["state"] in _EVENT_STATES
                 and type(event["revision"]) is int and 1 <= event["revision"] <= row["revision"])
        _string(event["fingerprint"], 256)
        _require(event_id == _event_id(agent_id, subscription_id, event["revision"], event["fingerprint"]))
        _validate_timestamp(event["createdAt"])
        _string(event["reportRef"], 512, allow_empty=event["state"] != "reported")
        _require(event["state"] in {"reported", "dismissed"} or not event["reportRef"])
        if event["state"] == "pending":
            pending += 1
            _require(row["status"] == "active" and not row["baselinePending"]
                     and event["revision"] == row["revision"] and event["fingerprint"] == row["cursor"])
    _require(pending <= 1)
    if row["assessment"] is not None:
        _validate_assessment(row["assessment"], criteria)
        _require(row["assessment"]["revision"] <= row["revision"])
    _require(isinstance(row["reports"], dict) and len(row["reports"]) <= MAX_REPORTS)
    for event_id, report in row["reports"].items():
        _validate_report(report, event_id, criteria)
        assessment = report["assessment"]
        if assessment is not None:
            _require(event_id == _event_id(agent_id, subscription_id, assessment["revision"], assessment["cursor"]))
        if event_id in row["events"]:
            event = row["events"][event_id]
            _require(event["state"] == "reported" and event["reportRef"] == report["reportRef"])


def _report_view(report: dict) -> dict:
    assessment = report["assessment"]
    view = {
        "eventId": report["eventId"], "reportRef": report["reportRef"],
        "outcome": assessment["outcome"] if assessment is not None else None,
        "reportedAt": report["reportedAt"], "unread": report["unread"],
        "noticeState": report["noticeState"],
    }
    if assessment is not None and "criterionResults" in assessment:
        view["criterionResults"] = assessment["criterionResults"]
    return view


def _report_order(report: dict) -> tuple[datetime, str]:
    return datetime.fromisoformat(report["reportedAt"]), report["eventId"]


def _evictable(report: dict) -> bool:
    return not report["unread"] and report["noticeState"] not in {"pending", "reserved"}


def _report_space(reports: dict) -> bool:
    return len(reports) < MAX_REPORTS or any(_evictable(report) for report in reports.values())


def _public_row(row: dict) -> dict:
    view = {key: value for key, value in row.items()
            if key not in {"assessment", "events", "reports", "revision", "baselinePending", "receipts"}}
    view["fingerprint"] = row["cursor"]
    view["cursor"] = _cursor_token(row["subscriptionId"], row["revision"], row["cursor"])
    assessment = row["assessment"]
    view["assessment"] = None if assessment is None else {
        "outcome": assessment["outcome"], "evidenceRef": assessment["evidenceRef"], "turnId": assessment["turnId"],
        "cursor": _cursor_token(row["subscriptionId"], assessment["revision"], assessment["cursor"]),
    }
    if assessment is not None and "criterionResults" in assessment:
        view["assessment"]["criterionResults"] = assessment["criterionResults"]
    view["reports"] = [_report_view(report) for report in sorted(row["reports"].values(), key=_report_order, reverse=True)]
    return view


def _all_reports(subscriptions: dict):
    for row in subscriptions.values():
        yield from row["reports"].values()


def _report_counts(subscriptions: dict) -> dict:
    reports = list(_all_reports(subscriptions))
    unread = sorted((report for report in reports if report["unread"]), key=_report_order, reverse=True)
    return {"unread": len(unread), "total": len(reports), "unreadIds": [report["eventId"] for report in unread]}


def _upgrade_state(state: dict) -> None:
    """Retain pre-release reports without granting permission for old toasts."""
    version = state["schemaVersion"]
    _require(type(version) is int and version in {1, 2, 3, _SCHEMA_VERSION})
    if version == _SCHEMA_VERSION:
        return
    if version == 3:
        for row in state["subscriptions"].values():
            _fields(row, _ROW_FIELDS + " assessment reports receipts")
        state["schemaVersion"] = _SCHEMA_VERSION
        return
    for row in state["subscriptions"].values():
        _fields(row, _ROW_FIELDS + (" assessment reports" if version == 2 else ""))
        old_outbox = row["outbox"]
        _require(isinstance(old_outbox, dict) and len(old_outbox) <= MAX_OUTBOX)
        row["receipts"] = {request_id: send for request_id, send in old_outbox.items() if send["state"] == "replied"}
        row["outbox"] = {request_id: send for request_id, send in old_outbox.items() if send["state"] != "replied"}
        if version == 1:
            row["assessment"] = None
            row["reports"] = {
                event_id: {"eventId": event_id, "reportRef": event["reportRef"],
                           "assessment": None, "reportedAt": event["createdAt"],
                           "unread": True, "noticeState": "not_eligible"}
                for event_id, event in row["events"].items() if event["state"] == "reported"
            }
        for event in row["events"].values():
            _fields(event, "eventId fingerprint revision state createdAt reportRef")
            assessment = row["assessment"]
            captured = (assessment if event["state"] in {"pending", "superseded"} and assessment is not None
                        and assessment["revision"] == event["revision"]
                        and assessment["cursor"] == event["fingerprint"] else None)
            event["assessment"] = captured
            event["reportTurn"] = captured["turnId"] if captured is not None else ""
            event["reportAdmitted"] = False
    state["schemaVersion"] = _SCHEMA_VERSION


def _public_event(row: dict, event: dict) -> dict:
    facts = row["observation"]["facts"] if event["revision"] == row["revision"] else {}
    return {**{key: value for key, value in event.items() if key not in {"assessment", "reportTurn", "reportAdmitted"}},
            "subscriptionId": row["subscriptionId"], "facts": facts}


def patrol_event(row: dict) -> dict | None:
    # The persisted revision distinguishes separate episodes of one fingerprint.
    encoded = json.dumps([row["fingerprint"], row["revision"]], separators=(",", ":"))
    return conversation_event({
        "kind": CONVERSATION_SUBSCRIPTION,
        "subscriptionId": row["subscriptionId"],
        "revision": hashlib.sha256(encoded.encode()).hexdigest(),
        "issue": row["fingerprint"].partition(":")[0],
    })


def _supersede_pending(row: dict) -> None:
    for event in row["events"].values():
        if event["state"] == "pending":
            event["state"] = "superseded"


class SubscriptionStore:
    """One atomic store inside a frozen Launcher profile.

    Persist an outbox reservation before crossing the input boundary. A fresh
    host recovers old reservations once, after acquiring the profile's lease.
    """

    def __init__(self, root: Path, agent_id: str):
        self.agent_id = _identifier(agent_id)
        try:
            self.path = validate_path(root) / "conversation_subscriptions" / "state.json"
        except (OSError, ValueError, TypeError):
            raise SubscriptionStoreError("CONVERSATION_SUBSCRIPTION_STORAGE_UNAVAILABLE") from None

    @staticmethod
    def _is_regular_file(path: Path) -> bool:
        check_path(path, missing_ok=True)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return False
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                 "CONVERSATION_SUBSCRIPTION_STORAGE_UNAVAILABLE")
        return True

    def _read(self) -> tuple[dict, str | None]:
        if not self._is_regular_file(self.path):
            return {"schemaVersion": _SCHEMA_VERSION, "agentId": self.agent_id, "subscriptions": {}}, None
        raw = read_stable_file(self.path, MAX_STORAGE_BYTES).raw
        try:
            state = strict_json(raw)
            _fields(state, "schemaVersion agentId subscriptions")
            _identifier(state["agentId"])
            subscriptions = state["subscriptions"]
            _require(isinstance(subscriptions, dict) and len(subscriptions) <= MAX_SUBSCRIPTIONS)
            _upgrade_state(state)
            for subscription_id, row in subscriptions.items():
                _identifier(subscription_id)
                _validate_row(row, subscription_id, state["agentId"])
        except (SubscriptionStoreError, TypeError, ValueError, KeyError, AttributeError, RecursionError, OverflowError):
            raise SubscriptionStoreError("CONVERSATION_SUBSCRIPTION_STORAGE_INVALID") from None
        _require(state["agentId"] == self.agent_id, "CONVERSATION_SUBSCRIPTION_OWNER_CHANGED")
        return state, raw.decode("utf-8")

    @staticmethod
    def _encode(state: dict) -> str:
        return json.dumps(state, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

    @contextmanager
    def _state(self, *, write: bool = False, create: bool = False):
        directory = self.path.parent
        try:
            check_path(directory, missing_ok=True)
            if not directory.exists() and not create:
                state, _ = self._read()
                yield state["subscriptions"]
                return
            if os.name != "nt" and create:
                directory.mkdir(parents=True, exist_ok=True)
            pinned = pinned_target_directory(directory, create=create) if os.name == "nt" else nullcontext()
            with pinned:
                check_path(directory)
                lock = lock_path_for(self.path)
                self._is_regular_file(lock)
                pinned_lock = pinned_mutable_file(lock) if os.name == "nt" else nullcontext()
                with pinned_lock, cross_process_file_lock(self.path, timeout=5):
                    state, before = self._read()
                    yield state["subscriptions"]
                    if write:
                        raw = self._encode(state)
                        if raw != before:
                            _require(len(raw.encode("utf-8")) <= MAX_STORAGE_BYTES,
                                     "CONVERSATION_SUBSCRIPTION_CAPACITY")
                            self._is_regular_file(self.path)
                            atomic_write_text(self.path, raw, strict_replace=True, ensure_parent_dir=False,
                                              lock_timeout_seconds=5)
        except (OSError, ValueError, TypeError, OverflowError):
            raise SubscriptionStoreError("CONVERSATION_SUBSCRIPTION_STORAGE_UNAVAILABLE") from None

    @staticmethod
    def _row(state: dict, subscription_id: str) -> dict:
        row = state.get(_identifier(subscription_id))
        _require(row is not None, "CONVERSATION_SUBSCRIPTION_NOT_FOUND")
        return row

    def subscribe(self, subscription_id: str, target: dict, goal: str, now=None, *,
                  acceptance_criteria: list[dict] | None = None) -> dict:
        subscription_id, target = _identifier(subscription_id), _target(target)
        goal, now = _string(goal, MAX_GOAL, multiline=True), _when(now)
        if acceptance_criteria is not None:
            validate_acceptance_criteria(acceptance_criteria)
            acceptance_criteria = [dict(criterion) for criterion in acceptance_criteria]
        with self._state(write=True, create=True) as subscriptions:
            existed = subscriptions.get(subscription_id)
            if existed is not None:
                _require(existed["target"] == target and existed["goal"] == goal
                         and existed.get("acceptanceCriteria") == acceptance_criteria,
                         "CONVERSATION_SUBSCRIPTION_CONFLICT")
                return _public_row(existed)
            _require(len(subscriptions) < MAX_SUBSCRIPTIONS, "CONVERSATION_SUBSCRIPTION_CAPACITY")
            row = {
                "subscriptionId": subscription_id, "target": target, "goal": goal, "status": "active",
                "createdAt": now, "updatedAt": now, "cursor": None, "lastChangeAt": None,
                "observation": None, "baselinePending": False, "revision": 0, "outbox": {}, "events": {},
                "assessment": None, "reports": {}, "receipts": {},
            }
            if acceptance_criteria is not None:
                row["acceptanceCriteria"] = acceptance_criteria
            subscriptions[subscription_id] = row
            return _public_row(row)

    def list(self) -> list[dict]:
        with self._state() as subscriptions:
            return [_public_row(row) for row in subscriptions.values()]

    def get(self, subscription_id: str) -> dict:
        with self._state() as subscriptions:
            return _public_row(self._row(subscriptions, subscription_id))

    def control(self, subscription_id: str, command: str, now=None) -> dict:
        _require(isinstance(command, str) and command in {"pause", "resume", "cancel"})
        now = _when(now)
        target_status = {"pause": "paused", "resume": "active", "cancel": "cancelled"}[command]
        with self._state(write=True) as subscriptions:
            row = self._row(subscriptions, subscription_id)
            if row["status"] == target_status:
                return _public_row(row)
            _require(row["status"] != "cancelled", "CONVERSATION_SUBSCRIPTION_CANCELLED")
            row["status"] = target_status
            row["updatedAt"] = now
            row["baselinePending"] = target_status == "active"
            _supersede_pending(row)
            return _public_row(row)

    def observe(self, subscription_id: str, fingerprint: str, facts: dict, now=None, *,
                baseline: bool = False) -> dict:
        fingerprint = _string(fingerprint, 256)
        facts, now = _metadata(facts, MAX_FACTS), _when(now)
        _require(type(baseline) is bool)
        with self._state(write=True) as subscriptions:
            row = self._row(subscriptions, subscription_id)
            _require(row["status"] != "cancelled", "CONVERSATION_SUBSCRIPTION_CANCELLED")
            event_id = None
            changed = row["cursor"] != fingerprint
            if changed:
                if row["cursor"] is not None and row["status"] == "active":
                    reporting_pending = any(event["state"] == "pending" for event in row["events"].values())
                    if reporting_pending or not (baseline or row["baselinePending"]):
                        _require(_report_space(row["reports"]), "CONVERSATION_REPORT_CAPACITY")
                _supersede_pending(row)
                row["revision"] += 1
                _require(row["revision"] < 2**53, "CONVERSATION_SUBSCRIPTION_CAPACITY")
                if row["cursor"] is not None and row["status"] == "active" and not (baseline or row["baselinePending"]):
                    event_id = self._append_event(row, fingerprint, now)
                row["cursor"] = fingerprint
                row["lastChangeAt"] = now
            if changed or row["observation"]["facts"] != facts:
                row["observation"] = {"facts": facts, "observedAt": now}
                row["updatedAt"] = now
            row["baselinePending"] = False
            return {**_public_row(row), "eventId": event_id}

    def _append_event(self, row: dict, fingerprint: str, now: str) -> str:
        events = row["events"]
        if len(events) >= MAX_EVENTS:
            discard = next((key for key, event in events.items()
                            if event["state"] != "pending"
                            and (event["state"] != "superseded" or not event["reportTurn"])), None)
            _require(discard is not None, "CONVERSATION_REPORT_CAPACITY")
            del events[discard]
        event_id = _event_id(self.agent_id, row["subscriptionId"], row["revision"], fingerprint)
        events[event_id] = {"eventId": event_id, "fingerprint": fingerprint, "revision": row["revision"],
                            "createdAt": now, "state": "pending", "reportRef": "",
                            "reportTurn": "", "reportAdmitted": False, "assessment": None}
        return event_id

    def queue_send(self, subscription_id: str, request_id: str, text: str, now=None) -> dict:
        return self._record_send(subscription_id, request_id, text, now, reserve=False)

    def reserve_send(self, subscription_id: str, request_id: str, text: str, now=None) -> dict:
        return self._record_send(subscription_id, request_id, text, now, reserve=True)

    def _record_send(self, subscription_id: str, request_id: str, text: str, now, *, reserve: bool) -> dict:
        request_id, text, now = _identifier(request_id), _string(text, MAX_TEXT, multiline=True), _when(now)
        content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with self._state(write=True) as subscriptions:
            row = self._row(subscriptions, subscription_id)
            existing = self._find_send(row, request_id)
            if existing is not None:
                _require(existing["contentHash"] == content_hash, "CONVERSATION_SEND_CONFLICT")
                if not reserve or existing["state"] != "queued":
                    return {**existing, "acquired": False}
                if not send_eligible(row, request_id, self.agent_id):
                    return {**existing, "acquired": False}
            _require(row["status"] == "active", "CONVERSATION_SUBSCRIPTION_INACTIVE")
            _require(not (reserve and row["baselinePending"]), "CONVERSATION_SUBSCRIPTION_OBSERVATION_REQUIRED")
            if existing is None:
                existing = self._queue_new_send(row, request_id, text, content_hash, now)
            if reserve:
                existing["state"] = "reserved"
                existing["updatedAt"] = now
            row["updatedAt"] = now
            return {**existing, "acquired": reserve}

    @staticmethod
    def _queue_new_send(row, request_id, text, content_hash, now):
        outbox = row["outbox"]
        _require(not any(item["state"] in {"reserved", "unknown"} and item["contentHash"] == content_hash
                         for item in outbox.values()), "CONVERSATION_SEND_RECONCILE_ORIGINAL")
        _require(len(outbox) < MAX_OUTBOX, "CONVERSATION_OUTBOX_CAPACITY")
        send = {"requestId": request_id, "state": "queued", "text": text,
                "contentHash": content_hash, "evidence": {}, "deliveryEvidence": {},
                "createdAt": now, "updatedAt": now}
        outbox[request_id] = send
        return send

    def requeue_native_send(self, subscription_id: str, snapshot: dict, reason: str) -> bool:
        request_id = _identifier(snapshot["requestId"])
        with self._state(write=True) as subscriptions:
            row = self._row(subscriptions, subscription_id)
            send = row["outbox"].get(request_id)
            kind = row["target"]["kind"]
            known_unsent = kind == "native_session" or (kind == "cli_terminal" and reason == "CONVERSATION_SEND_CANCELLED")
            if (not known_unsent or send is None or send["state"] not in {"reserved", "unknown"}
                    or send["state"] != snapshot["state"] or send["deliveryEvidence"]
                    or send["updatedAt"] != snapshot["updatedAt"] or send["contentHash"] != snapshot["contentHash"]):
                return False
            send["state"] = "queued"
            send["evidence"] = {"reason": reason}
            send["updatedAt"] = row["updatedAt"] = _when()
            return True

    def transition_send(self, subscription_id: str, request_id: str, state: str,
                        evidence: dict | None = None) -> dict:
        request_id = _identifier(request_id)
        _require(isinstance(state, str) and state in _SEND_TRANSITIONS)
        if evidence is not None:
            evidence = _metadata(evidence, MAX_EVIDENCE)
        with self._state(write=True) as subscriptions:
            row = self._row(subscriptions, subscription_id)
            send = self._find_send(row, request_id)
            _require(send is not None, "CONVERSATION_SEND_NOT_FOUND")
            if send["state"] == state:
                return dict(send)
            _require(state in _SEND_TRANSITIONS[send["state"]], "CONVERSATION_SEND_TRANSITION_INVALID")
            if state in {"delivered", "replied"}:
                _require(bool(evidence), "CONVERSATION_SEND_EVIDENCE_REQUIRED")
                send["text"] = None
            if send["state"] == "delivered":
                send["deliveryEvidence"] = send["evidence"]
            if evidence is not None:
                send["evidence"] = evidence
            send["state"] = state
            now = _when()
            send["updatedAt"] = row["updatedAt"] = now
            if state == "replied":
                self._finalize_send(row, request_id)
            return dict(send)

    def _finalize_send(self, row: dict, request_id: str) -> None:
        recent = row["receipts"]
        if len(recent) >= MAX_RECENT_RECEIPTS:
            oldest = next(iter(recent))
            self._archive_send(row["subscriptionId"], recent[oldest])
            del recent[oldest]
        recent[request_id] = row["outbox"].pop(request_id)

    def _archive_path(self, subscription_id: str, request_id: str) -> Path:
        digest = hashlib.sha256(f"{subscription_id}\0{request_id}".encode("utf-8")).hexdigest()
        return self.path.parent / "receipts" / digest[:2] / f"{digest}.json"

    def _read_archive(self, subscription_id: str, request_id: str) -> dict | None:
        path = self._archive_path(subscription_id, request_id)
        if not self._is_regular_file(path):
            return None
        try:
            record = strict_json(read_stable_file(path, MAX_ARCHIVE_BYTES).raw)
            _fields(record, "agentId subscriptionId receipt")
            _require(record["agentId"] == self.agent_id and record["subscriptionId"] == subscription_id)
            receipt = record["receipt"]
            _validate_send(request_id, receipt)
            _require(receipt["state"] in _FINAL_SEND_STATES)
            return receipt
        except (SubscriptionStoreError, TypeError, ValueError, KeyError, RecursionError, OverflowError):
            raise SubscriptionStoreError("CONVERSATION_SEND_ARCHIVE_INVALID") from None

    def _archive_send(self, subscription_id: str, receipt: dict) -> None:
        request_id = receipt["requestId"]
        path = self._archive_path(subscription_id, request_id)
        existing = self._read_archive(subscription_id, request_id)
        if existing is not None:
            _require(existing == receipt, "CONVERSATION_SEND_ARCHIVE_INVALID")
            return
        # This receipt was already committed in the hot set. A crash before the
        # hot-set eviction leaves two identical copies and permits a safe retry.
        self._write_archive(path, {"agentId": self.agent_id, "subscriptionId": subscription_id,
                                   "receipt": receipt})

    def _write_archive(self, path: Path, record: dict, *, max_bytes: int = MAX_ARCHIVE_BYTES) -> None:
        if os.name != "nt":
            path.parent.mkdir(parents=True, exist_ok=True)
        pinned = pinned_target_directory(path.parent, create=True) if os.name == "nt" else nullcontext()
        with pinned:
            check_path(path.parent)
            lock = lock_path_for(path)
            self._is_regular_file(lock)
            protected_lock = pinned_mutable_file(lock) if os.name == "nt" else nullcontext()
            with protected_lock:
                encoded = self._encode(record)
                _require(len(encoded.encode("utf-8")) <= max_bytes)
                atomic_write_text(path, encoded, ensure_parent_dir=False, strict_replace=True, lock_timeout_seconds=5)

    def _find_send(self, row: dict, request_id: str) -> dict | None:
        return (row["outbox"].get(request_id) or row["receipts"].get(request_id)
                or self._read_archive(row["subscriptionId"], request_id))

    def send_receipts(self, subscription_id: str, *, request_id=None, offset=0, limit=8) -> tuple[list[dict], int | None]:
        with self._state() as subscriptions:
            row = self._row(subscriptions, subscription_id)
            if request_id is not None:
                receipt = self._find_send(row, _identifier(request_id))
                _require(receipt is not None, "CONVERSATION_SEND_NOT_FOUND")
                return [receipt], None
            receipts = [*row["outbox"].values(), *reversed(row["receipts"].values())]
            next_offset = offset + limit
            return receipts[offset:next_offset], next_offset if next_offset < len(receipts) else None

    def acceptance_followups(self, subscription_id: str) -> dict:
        with self._state() as subscriptions:
            row = self._row(subscriptions, subscription_id)
            followups = {}
            for criterion_id, request_id in row.get("acceptanceFollowups", {}).items():
                receipt = self._find_send(row, request_id)
                _require(receipt is not None, "CONVERSATION_SUBSCRIPTION_STORAGE_INVALID")
                followups[criterion_id] = {"requestId": request_id, "state": receipt["state"]}
            return followups

    def _queue_acceptance_followups(self, row: dict, results: list[dict], now: str) -> None:
        if not any(result.get("followUp") for result in results):
            return
        if any(send["state"] in {"reserved", "unknown"} for send in row["outbox"].values()):
            return
        followups = row.setdefault("acceptanceFollowups", {})
        descriptions = {criterion["id"]: criterion["description"] for criterion in row["acceptanceCriteria"]}
        for result in results:
            if not result.get("followUp"):
                continue
            criterion_id = result["id"]
            request_id = _followup_id(self.agent_id, row["subscriptionId"], criterion_id, result["evidenceRef"])
            prior_id = followups.get(criterion_id)
            if prior_id is not None:
                prior = self._find_send(row, prior_id)
                _require(prior is not None, "CONVERSATION_SUBSCRIPTION_STORAGE_INVALID")
                if prior_id == request_id:
                    continue
                if prior["state"] == "queued":
                    self._cancel_queued_send(row, prior_id, "newer_evidence", now)
                elif prior["state"] not in _FINAL_SEND_STATES:
                    continue
            if self._find_send(row, request_id) is not None:
                continue
            text = ("请继续处理原任务，并仅补齐下面已约定的验收项所需的产物或证据。"
                    "若需要用户选择或另行授权，请说明所需决定并等待。\n"
                    f"{criterion_id}: {descriptions[criterion_id]}")
            self._queue_new_send(row, request_id, text, hashlib.sha256(text.encode("utf-8")).hexdigest(), now)
            followups[criterion_id] = request_id

    def _retire_unsent_acceptance_followups(self, row: dict, assessment: dict, now: str) -> None:
        for result in assessment["criterionResults"]:
            if assessment["outcome"] != "needs_user" and result["status"] != "passed":
                continue
            request_id = row.get("acceptanceFollowups", {}).get(result["id"])
            reason = "needs_user" if assessment["outcome"] == "needs_user" else "criterion_passed"
            self._cancel_queued_send(row, request_id, reason, now)

    def _cancel_queued_send(self, row: dict, request_id: str | None, reason: str, now: str) -> None:
        send = row["outbox"].get(request_id)
        if send is None or send["state"] != "queued":
            return
        send.update(state="cancelled", text=None, updatedAt=now, evidence={"reason": reason})
        self._finalize_send(row, request_id)

    def record_assessment(self, subscription_id: str, outcome: str, evidence_ref: str,
                          expected_cursor: str, turn_id: str, *, criterion_results: list[dict] | None = None) -> dict:
        _require(isinstance(outcome, str) and outcome in _ASSESSMENT_OUTCOMES)
        expected_cursor = _identifier(expected_cursor, _EVENT_ID)
        evidence_ref, turn_id = _string(evidence_ref, 512), _identifier(turn_id, _TURN_ID)
        with self._state(write=True) as subscriptions:
            row = self._row(subscriptions, subscription_id)
            _require(row["status"] == "active" and not row["baselinePending"],
                     "CONVERSATION_SUBSCRIPTION_INACTIVE")
            _require(expected_cursor == _cursor_token(subscription_id, row["revision"], row["cursor"]),
                     "CONVERSATION_ASSESSMENT_STALE")
            captured = {"outcome": outcome, "evidenceRef": evidence_ref, "cursor": row["cursor"],
                        "turnId": turn_id, "revision": row["revision"]}
            criteria = row.get("acceptanceCriteria")
            if criteria is None:
                _require(criterion_results is None, "CONVERSATION_CRITERION_RESULTS_UNEXPECTED")
            else:
                _require(isinstance(criterion_results, list) and len(criterion_results) == len(criteria),
                         "CONVERSATION_CRITERION_RESULTS_REQUIRED")
                results = []
                for result in criterion_results:
                    opted_in = isinstance(result, dict) and "follow_up" in result
                    _fields(result, "id status evidence_ref follow_up" if opted_in else "id status evidence_ref")
                    captured_result = {"id": result["id"], "status": result["status"],
                                       "evidenceRef": result["evidence_ref"]}
                    if opted_in:
                        _require(type(result["follow_up"]) is bool)
                        if result["follow_up"]:
                            captured_result["followUp"] = True
                    results.append(captured_result)
                captured["criterionResults"] = _criterion_results(criteria, results, outcome)
            prior = row["assessment"]
            if prior is not None and prior["turnId"] == turn_id and prior["revision"] == row["revision"]:
                _require(prior == captured, "CONVERSATION_ASSESSMENT_CONFLICT")
            else:
                row["assessment"], row["updatedAt"] = captured, _when()
            if criteria is not None:
                self._retire_unsent_acceptance_followups(row, captured, row["updatedAt"])
                self._queue_acceptance_followups(row, captured["criterionResults"], row["updatedAt"])
            event = row["events"].get(_event_id(self.agent_id, subscription_id, row["revision"], row["cursor"]))
            if event is not None and event["state"] == "pending" and event["reportTurn"] in ("", turn_id):
                event["reportTurn"], event["assessment"] = turn_id, captured
            return _public_row(row)["assessment"]

    def report_turn(self, subscription_id: str, event_id: str, turn_id: str, *, replace_turn_id=None) -> bool:
        event_id, turn_id = _identifier(event_id, _EVENT_ID), _identifier(turn_id, _TURN_ID)
        if replace_turn_id is not None:
            replace_turn_id = _identifier(replace_turn_id, _TURN_ID)
        with self._state(write=True) as subscriptions:
            row = self._row(subscriptions, subscription_id)
            event = row["events"].get(event_id)
            if event is None or event["state"] not in {"pending", "superseded"}:
                return False
            if event["reportTurn"] != turn_id:
                if event["reportAdmitted"] and event["reportTurn"] != replace_turn_id:
                    return False
                event["reportTurn"], event["assessment"] = turn_id, None
            event["reportAdmitted"] = True
            return True

    def _report_archive_path(self, key: str) -> Path:
        key = _identifier(key, _DIGEST)
        return self.path.parent / "report_episodes" / key[:2] / f"{key}.json"

    def _read_report_archive(self, row: dict, key: str) -> dict | None:
        path = self._report_archive_path(key)
        if not self._is_regular_file(path):
            return None
        record = strict_json(read_stable_file(path, MAX_REPORT_ARCHIVE_BYTES).raw)
        _fields(record, "agentId sessionId subscriptionId event")
        _require(record["agentId"] == self.agent_id and record["subscriptionId"] == row["subscriptionId"])
        _identifier(record["sessionId"])
        event = record["event"]
        _fields(event, "eventId fingerprint revision state createdAt reportRef reportTurn reportAdmitted assessment")
        _string(event["fingerprint"], 256)
        _require(type(event["revision"]) is int and 1 <= event["revision"] <= row["revision"]
                 and event["eventId"] == _event_id(self.agent_id, row["subscriptionId"],
                                                   event["revision"], event["fingerprint"])
                 and event["state"] == "superseded" and event["reportRef"] == ""
                 and event["reportAdmitted"] is True)
        _validate_timestamp(event["createdAt"])
        _identifier(event["reportTurn"], _TURN_ID)
        if event["assessment"] is not None:
            _validate_assessment(event["assessment"], row.get("acceptanceCriteria"))
            _require(event["assessment"]["turnId"] == event["reportTurn"]
                     and event["assessment"]["cursor"] == event["fingerprint"]
                     and event["assessment"]["revision"] == event["revision"])
        canonical = patrol_event(_public_event(row, event))
        _require(canonical is not None and key == canonical["eventId"])
        return record

    def defer_report(self, subscription_id: str, event_id: str, key: str, session_id: str) -> bool:
        _identifier(session_id)
        with self._state(write=True) as subscriptions:
            row = self._row(subscriptions, subscription_id)
            event = row["events"].get(event_id)
            if event is None or event["state"] != "superseded" or not event["reportAdmitted"]:
                return False
            canonical = patrol_event(_public_event(row, event))
            _require(canonical is not None and key == canonical["eventId"])
            record = {"agentId": self.agent_id, "sessionId": session_id,
                      "subscriptionId": subscription_id, "event": event}
            existing = self._read_report_archive(row, key)
            if existing is None:
                self._write_archive(self._report_archive_path(key), record, max_bytes=MAX_REPORT_ARCHIVE_BYTES)
            else:
                _require(existing == record)
            # The cold copy precedes the hot-state commit. A crash may leave
            # both; the hot episode wins until the next successful eviction.
            del row["events"][event_id]
            return True

    def retire_report(self, subscription_id: str, event_id: str, turn_id: str) -> bool:
        with self._state(write=True) as subscriptions:
            row = self._row(subscriptions, subscription_id)
            event = row["events"].get(event_id)
            if (event is None or not event["reportAdmitted"] or event["reportTurn"] != turn_id):
                return False
            if event["state"] == "dismissed":
                return True
            if event["state"] != "superseded":
                return False
            self._discard_provisional_archive(row, event)
            event["state"] = "dismissed"
            return True

    def settle_deferred_report(self, subscription_id: str, key: str, session_id: str, turn_id: str,
                               *, publish: bool) -> bool:
        with self._state(write=True) as subscriptions:
            row = self._row(subscriptions, subscription_id)
            report_ref = f"{session_id}/{turn_id}"
            prior = next((report for report in row["reports"].values() if report.get("archiveKey") == key), None)
            if prior is not None:
                return publish and prior["reportRef"] == report_ref
            record = self._read_report_archive(row, key)
            if record is None:
                return not publish
            if record["sessionId"] != session_id:
                return False
            event = record["event"]
            if event["reportTurn"] != turn_id or event["eventId"] in row["events"]:
                return False
            prior = row["reports"].get(event["eventId"])
            if prior is not None:
                return publish and prior["reportRef"] == report_ref
            if publish:
                self._record_report(row, event, report_ref, _when(), archive_key=key)
            else:
                self._remove_report_archive(key)
            return True

    def _remove_report_archive(self, key: str) -> None:
        path = self._report_archive_path(key)
        pinned = pinned_target_directory(path.parent) if os.name == "nt" else nullcontext()
        with pinned:
            if self._is_regular_file(path):
                path.unlink()

    def _discard_provisional_archive(self, row: dict, event: dict) -> None:
        canonical = patrol_event(_public_event(row, event))
        if canonical is not None:
            key = canonical["eventId"]
            record = self._read_report_archive(row, key)
            if record is not None:
                _require(record["event"] == event)
                self._remove_report_archive(key)

    def reports_for(self, subscription_id: str) -> list[dict]:
        with self._state() as subscriptions:
            row = subscriptions.get(_identifier(subscription_id))
            if row is None:
                return []
            return [{**_public_event(row, event), "reportTurn": event["reportTurn"],
                     "assessed": event["assessment"] is not None}
                    for event in row["events"].values()]

    def report_events(self) -> tuple[list[dict], list[dict]]:
        """Read bindings and exact unacknowledged reporting episodes together."""
        with self._state() as subscriptions:
            rows = [{"subscriptionId": row["subscriptionId"], "target": row["target"]}
                    for row in subscriptions.values()]
            events = [{**_public_event(row, event), "reportAdmitted": event["reportAdmitted"]}
                      for row in subscriptions.values()
                      for event in row["events"].values()
                      if event["state"] == "pending"
                      or (event["state"] == "superseded" and event["reportTurn"])]
            return rows, events

    def recover_reserved(self, now=None) -> int:
        """Resolve interrupted input and notice submissions on exclusive host startup."""
        now = _when(now)
        recovered = 0
        with self._state(write=True) as subscriptions:
            for row in subscriptions.values():
                for send in row["outbox"].values():
                    if send["state"] == "reserved":
                        send["state"] = "unknown"
                        send["evidence"] = {"reason": "host_interrupted"}
                        send["updatedAt"] = row["updatedAt"] = now
                        recovered += 1
                for report in row["reports"].values():
                    if report["noticeState"] == "reserved":
                        report["noticeState"] = "unknown"
        return recovered

    def pending_events(self, limit: int = 8) -> list[dict]:
        _require(type(limit) is int and 0 <= limit <= MAX_SUBSCRIPTIONS)
        with self._state() as subscriptions:
            events = [_public_event(row, event) for row in subscriptions.values()
                      for event in row["events"].values() if event["state"] == "pending"]
            return sorted(events, key=lambda event: (event["createdAt"], event["eventId"]))[:limit]

    def ack_event(self, event_id: str, state: str, report_ref: str = "") -> dict:
        event_id = _identifier(event_id, _EVENT_ID)
        _require(isinstance(state, str) and state in {"reported", "dismissed"})
        report_ref = _string(report_ref, 512, allow_empty=state != "reported")
        with self._state(write=True) as subscriptions:
            for row in subscriptions.values():
                event = row["events"].get(event_id)
                if event is None:
                    prior = row["reports"].get(event_id)
                    if prior is not None:
                        _require(state == "reported" and prior["reportRef"] == report_ref,
                                 "CONVERSATION_EVENT_TRANSITION_INVALID")
                        return {**_report_view(prior), "subscriptionId": row["subscriptionId"],
                                "state": "reported", "facts": {}}
                    continue
                if event["state"] == state and event["reportRef"] == report_ref:
                    return _public_event(row, event)
                pending = event["state"] == "pending"
                exact_turn = bool(event["reportTurn"] and _matches_report_turn(report_ref, event["reportTurn"]))
                _require(pending or (state == "reported" and event["state"] == "superseded" and exact_turn),
                         "CONVERSATION_EVENT_TRANSITION_INVALID")
                now = _when()
                if state == "reported":
                    self._record_report(row, event, report_ref, now)
                    if event["state"] == "superseded":
                        self._discard_provisional_archive(row, event)
                event["state"], event["reportRef"] = state, report_ref
                row["updatedAt"] = now
                return _public_event(row, event)
            raise SubscriptionStoreError("CONVERSATION_EVENT_NOT_FOUND")

    def _record_report(self, row: dict, event: dict, report_ref: str, now: str, *, archive_key=None) -> None:
        reports = row["reports"]
        if len(reports) >= MAX_REPORTS:
            oldest = min((report for report in reports.values() if _evictable(report)),
                         key=_report_order, default=None)
            _require(oldest is not None, "CONVERSATION_REPORT_CAPACITY")
            if "archiveKey" in oldest:
                # Once a report is durable, the cold episode is no longer a
                # recovery source. Remove it before dropping its last receipt
                # so stale replays cannot recreate an evicted notice.
                key = oldest["archiveKey"]
                record = self._read_report_archive(row, key)
                if record is not None:
                    archived = record["event"]
                    _require(archived["eventId"] == oldest["eventId"]
                             and oldest["reportRef"] == f"{record['sessionId']}/{archived['reportTurn']}")
                    self._remove_report_archive(key)
            del reports[oldest["eventId"]]
        assessment = event["assessment"]
        if assessment is not None and not _matches_report_turn(report_ref, assessment["turnId"]):
            assessment = None
        critical = assessment is not None and assessment["outcome"] in _NOTICE_TITLES
        reports[event["eventId"]] = {
            "eventId": event["eventId"], "reportRef": report_ref, "assessment": assessment,
            "reportedAt": now, "unread": True, "noticeState": "pending" if critical else "not_eligible",
        }
        if archive_key is not None:
            reports[event["eventId"]]["archiveKey"] = archive_key

    def claim_notice(self) -> dict | None:
        """Reserve the one permitted OS submission before exposing its payload."""
        with self._state(write=True) as subscriptions:
            report = min((report for report in _all_reports(subscriptions) if report["noticeState"] == "pending"),
                         key=_report_order, default=None)
            if report is None:
                return None
            report["noticeState"] = "reserved"
            outcome = report["assessment"]["outcome"]
            return {"eventId": report["eventId"], "reportRef": report["reportRef"],
                    "outcome": outcome, "title": _NOTICE_TITLES[outcome]}

    def settle_notice(self, event_id: str, state: str) -> dict:
        event_id = _identifier(event_id, _EVENT_ID)
        _require(isinstance(state, str) and state in _NOTICE_OUTCOMES)
        with self._state(write=True) as subscriptions:
            for report in _all_reports(subscriptions):
                if report["eventId"] != event_id:
                    continue
                prior = report["noticeState"]
                _require(prior == state or prior in {"reserved", "unknown"},
                         "CONVERSATION_NOTICE_TRANSITION_INVALID")
                report["noticeState"] = state
                return _report_view(report)
            raise SubscriptionStoreError("CONVERSATION_EVENT_NOT_FOUND")

    def status_summary(self) -> tuple[list[dict], dict]:
        with self._state() as subscriptions:
            rows = [{"subscriptionId": row["subscriptionId"], "status": row["status"], "kind": row["target"]["kind"]}
                    for row in subscriptions.values()]
            return rows, _report_counts(subscriptions)

    def report_counts(self) -> dict:
        with self._state() as subscriptions:
            return _report_counts(subscriptions)

    def mark_reports_read(self, event_ids: list[str]) -> dict:
        _require(isinstance(event_ids, list) and len(event_ids) <= MAX_REPORTS * MAX_SUBSCRIPTIONS)
        supplied = {_identifier(event_id, _EVENT_ID) for event_id in event_ids}
        with self._state(write=True) as subscriptions:
            for report in _all_reports(subscriptions):
                if report["eventId"] in supplied:
                    report["unread"] = False
            return _report_counts(subscriptions)
