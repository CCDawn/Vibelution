"""Safe, restart-durable continuation for unattended Dawn research turns.

This module intentionally depends only on the Python standard library so it can
be loaded from a dispatcher with importlib without bringing up the web app.

The wire contract mirrors the ordinary browser continuation path:

* snapshot fields come from ``GET /api/sessions/{session_id}``;
* the request goes to ``POST /api/sessions/{session_id}/messages`` with the
  fixed content ``继续`` and an exact four-field ``continuation`` object;
* ``turnMode`` is the ordinary message default (empty string), never the
  process-restart ``hot_restart_resume`` mode;
* attachments, references, queueing and model/budget overrides are absent.

The helper never starts a new task, changes limits, answers a question,
approves a tool, clears a stop, or retries an uncertain POST after a restart.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

WAIT = "wait"
TIMEOUT = "timeout"
TERMINAL = "terminal"
RESUMED = "resumed"
DUPLICATE = "duplicate"
MANUAL_REQUIRED = "manual_required"

ORDINARY_CONTINUATION_TURN_MODE = ""
CONTINUATION_CONTENT = "继续"

_UNCHECKED = object()
_MISSING = object()

_OUTCOMES = {
    "completed": "completed",
    "done": "completed",
    "success": "completed",
    "succeeded": "completed",
    "failed": "failed",
    "failure": "failed",
    "error": "failed",
    "failed_runtime": "failed",
    "failed_provider": "failed",
    "timeout": "failed",
    "timed_out": "failed",
    "blocked": "failed",
    "danger": "failed",
    "crashed": "failed",
    "unhealthy": "failed",
    "stopped": "stopped",
    "stopped_by_user": "stopped",
    "force_stopped": "stopped",
    "aborted": "stopped",
    "interrupted": "stopped",
    "stale_work_run_worker_gone": "stopped",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "superseded": "superseded",
    "needs_continue": "needs_continue",
    "paused_limit": "paused_limit",
}
_WAITING_EXECUTIONS = {
    "queued",
    "running",
    "active",
    "started",
    "starting",
    "in_progress",
    "resuming",
    "stopping",
    "force_stopping",
}
_ACTIVE_PHASES = {
    "thinking",
    "tooling",
    "answering",
    "planning",
    "reading",
    "editing",
    "verifying",
    "tool",
    "streaming",
    "checking",
    "working",
}
_RESTING = {"ready", "idle"}
_LIMIT_TOKENS = (
    "budget",
    "quota",
    "rate_limit",
    "iteration_limit",
    "max_iteration",
    "context_budget",
    "context_exhausted",
    "context_length",
    "token_limit",
    "cost_limit",
)
_PERMISSION_TOKENS = (
    "permission",
    "approval",
    "unauthorized",
    "forbidden",
    "auth_",
    "denied",
    "sandbox",
    "policy",
    "consent",
)
_STOP_TOKENS = ("user_pause", "paused_by_user", "user_stop", "stop_requested")


def _norm(value: object) -> str:
    return str(value or "").strip().lower().replace("-", "_")


def _non_empty_text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _has_pending(value: object) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, Mapping):
        for key in ("items", "approvals", "requests", "pending"):
            if key in value:
                return _has_pending(value[key])
        return bool(value)
    if isinstance(value, Sequence):
        return len(value) > 0
    return bool(value)


@dataclass(frozen=True)
class ContinuationSnapshot:
    turn_id: str
    head_id: str
    ledger_seq: int
    agent_id: str

    def as_api_dict(self) -> dict[str, Any]:
        return {
            "turnId": self.turn_id,
            "headId": self.head_id,
            "ledgerSeq": self.ledger_seq,
            "agentId": self.agent_id,
        }


@dataclass(frozen=True)
class SessionAssessment:
    action: str
    reason: str
    snapshot: ContinuationSnapshot | None = None


@dataclass(frozen=True)
class LeaseRequirement:
    team_id: str
    runtime_id: str
    holder_id: str
    fencing_epoch: int
    lease_id: str | None = None


@dataclass(frozen=True)
class LeaseValidation:
    ok: bool
    reason: str
    lease_id: str = ""
    fencing_epoch: int = 0


@dataclass(frozen=True)
class ControlStatusValidation:
    ok: bool
    reason: str
    active_task: str = ""
    revision: int = 0


@dataclass(frozen=True)
class _AuthorityStamp:
    kind: str
    reference: str
    revision: int


@dataclass(frozen=True)
class _AuthorityCheck:
    ok: bool
    reason: str
    stamp: _AuthorityStamp | None = None


@dataclass(frozen=True)
class ResumeDecision:
    kind: str
    reason: str
    session_id: str
    payload: Mapping[str, Any] | None = None
    response: Mapping[str, Any] | None = None

    @property
    def should_wait(self) -> bool:
        return self.kind == WAIT

    @property
    def is_terminal(self) -> bool:
        return self.kind == TERMINAL


@dataclass(frozen=True)
class AttemptRecord:
    continuation_key: str
    scope_id: str
    session_id: str
    agent_id: str
    turn_id: str
    head_id: str
    ledger_seq: int
    request_fingerprint: str
    client_submission_id: str
    lease_id: str
    fencing_epoch: int
    status: str
    reason: str
    created_at_ms: int
    updated_at_ms: int
    authority_kind: str = "lease"
    control_task: str = ""
    control_revision: int = 0


@dataclass(frozen=True)
class Reservation:
    outcome: str
    record: AttemptRecord | None
    reason: str = ""


def _snapshot_from_detail(
    detail: Mapping[str, Any],
) -> tuple[ContinuationSnapshot | None, str]:
    turn_id = _non_empty_text(detail.get("lastTurnTerminalTurnId"))
    head_id = _non_empty_text(detail.get("activeLeafId"))
    agent_id = _non_empty_text(detail.get("agentId"))
    ledger_seq = detail.get("ledgerSeq")
    if not turn_id:
        return None, "missing_turn_id"
    if len(turn_id) > 160:
        return None, "invalid_turn_id"
    if not head_id:
        return None, "missing_head_id"
    if len(head_id) > 200:
        return None, "invalid_head_id"
    if not agent_id:
        return None, "missing_agent_id"
    if len(agent_id) > 160:
        return None, "invalid_agent_id"
    if (
        isinstance(ledger_seq, bool)
        or not isinstance(ledger_seq, int)
        or ledger_seq < 1
    ):
        return None, "missing_or_invalid_ledger_seq"
    return ContinuationSnapshot(turn_id, head_id, ledger_seq, agent_id), ""


def _current_error_code(detail: Mapping[str, Any], turn_id: str) -> str:
    error = detail.get("lastTurnError") or detail.get("last_turn_error")
    if not isinstance(error, Mapping):
        return ""
    error_turn = _non_empty_text(error.get("turnId") or error.get("turn_id"))
    if error_turn and error_turn != turn_id:
        return ""
    return _norm(error.get("reasonCode") or error.get("reason_code"))


def _blocked_continue_reason(code: str) -> str:
    if not code:
        return ""
    if any(token in code for token in _LIMIT_TOKENS):
        return f"limit_or_budget_requires_human:{code}"
    if any(token in code for token in _PERMISSION_TOKENS):
        return f"permission_or_approval_requires_human:{code}"
    if any(token in code for token in _STOP_TOKENS):
        return f"user_stop_requires_human:{code}"
    return f"continuation_error_requires_review:{code}"


def assess_session(
    detail: object,
    session_id: str,
    *,
    pending_tool_approvals: object = _UNCHECKED,
) -> SessionAssessment:
    """Classify one official session-detail snapshot without side effects."""

    if not isinstance(detail, Mapping):
        return SessionAssessment(MANUAL_REQUIRED, "session_detail_invalid")
    detail_session_id = _non_empty_text(detail.get("id") or detail.get("sessionId"))
    if not session_id or detail_session_id != session_id:
        return SessionAssessment(MANUAL_REQUIRED, "session_identity_mismatch")

    queued = detail.get("queuedTurns")
    if _has_pending(queued):
        return SessionAssessment(WAIT, "queued_turn")

    status = _norm(detail.get("status"))
    phase = _norm(detail.get("currentPhase"))
    child = (
        _norm(detail.get("childStatus")) if detail.get("sessionKind") == "child" else ""
    )
    last_status = _norm(detail.get("lastTurnStatus"))
    terminal_reason = _norm(detail.get("terminalReason"))
    active_turn_id = _non_empty_text(detail.get("activeTurnId"))
    last_turn_id = _non_empty_text(detail.get("lastTurnTerminalTurnId"))

    outcome = ""
    for candidate in (terminal_reason, status, phase, last_status, child):
        if candidate in _OUTCOMES:
            outcome = _OUTCOMES[candidate]
            break

    if status == "queued":
        return SessionAssessment(WAIT, "queued_turn")
    if status in {"paused", "pausing"}:
        return SessionAssessment(MANUAL_REQUIRED, "user_paused")
    settled_owner = bool(active_turn_id and active_turn_id == last_turn_id and outcome)
    if (
        status in _WAITING_EXECUTIONS
        or phase in _ACTIVE_PHASES
        or (active_turn_id and not settled_owner)
        or detail.get("isRunning") is True
        or detail.get("running") is True
    ):
        return SessionAssessment(WAIT, "active_turn")

    known_status = status in _RESTING or bool(outcome)
    if status and not known_status:
        return SessionAssessment(WAIT, "activity_unknown")
    if not outcome:
        return SessionAssessment(MANUAL_REQUIRED, "session_outcome_unknown")

    if outcome == "completed":
        return SessionAssessment(TERMINAL, "completed")
    if outcome == "failed":
        return SessionAssessment(TERMINAL, "failed")
    if outcome == "cancelled":
        return SessionAssessment(TERMINAL, "cancelled")
    if outcome == "superseded":
        return SessionAssessment(TERMINAL, "superseded")
    if outcome == "stopped":
        raw = next(
            (
                value
                for value in (terminal_reason, status, phase, last_status, child)
                if value in _OUTCOMES and _OUTCOMES[value] == "stopped"
            ),
            "stopped",
        )
        return SessionAssessment(
            TERMINAL, "stopped_by_user" if raw == "stopped_by_user" else raw
        )
    if outcome == "paused_limit":
        snapshot, _ = _snapshot_from_detail(detail)
        code = _current_error_code(
            detail, snapshot.turn_id if snapshot else last_turn_id
        )
        suffix = f":{code}" if code else ""
        return SessionAssessment(
            MANUAL_REQUIRED, f"limit_reached_requires_human{suffix}"
        )

    # A partially settled transcript may still carry a stale continuation flag.
    if not isinstance(queued, list):
        return SessionAssessment(MANUAL_REQUIRED, "queue_state_unverified")
    for marker in (status, phase, child, last_status):
        if marker in {"paused", "pausing"} or _OUTCOMES.get(marker) in {
            "failed",
            "stopped",
            "cancelled",
            "superseded",
            "paused_limit",
        }:
            return SessionAssessment(MANUAL_REQUIRED, "conflicting_terminal_state")
    # Only an explicit needs_continue outcome can reach an unattended POST.
    if detail.get("readOnly") is True:
        return SessionAssessment(MANUAL_REQUIRED, "session_read_only")
    if detail.get("agentDirectSessionMismatch") is True:
        return SessionAssessment(MANUAL_REQUIRED, "agent_session_mismatch")
    if (
        detail.get("provisionalTranscript") is True
        or detail.get("selectedLightweight") is True
    ):
        return SessionAssessment(MANUAL_REQUIRED, "session_transcript_not_settled")
    if detail.get("stopRequested") is True:
        return SessionAssessment(MANUAL_REQUIRED, "stop_requested")
    if _has_pending(detail.get("queueHold")):
        return SessionAssessment(MANUAL_REQUIRED, "queue_hold")
    if _has_pending(detail.get("pendingQuestion")) or _has_pending(
        detail.get("pendingQuestions")
    ):
        return SessionAssessment(MANUAL_REQUIRED, "pending_user_question")
    if _has_pending(detail.get("pendingToolGovernanceRequests")):
        return SessionAssessment(MANUAL_REQUIRED, "pending_tool_approval")
    if pending_tool_approvals is not _UNCHECKED:
        if _has_pending(pending_tool_approvals):
            return SessionAssessment(MANUAL_REQUIRED, "pending_tool_approval")
    elif "pendingToolGovernanceRequests" not in detail:
        return SessionAssessment(MANUAL_REQUIRED, "tool_approval_status_unverified")

    snapshot, reason = _snapshot_from_detail(detail)
    if snapshot is None:
        return SessionAssessment(MANUAL_REQUIRED, reason)
    error_code = _current_error_code(detail, snapshot.turn_id)
    blocked = _blocked_continue_reason(error_code)
    if blocked:
        return SessionAssessment(MANUAL_REQUIRED, blocked)
    return SessionAssessment(RESUMED, "needs_continue", snapshot)


def build_continuation_payload(
    snapshot: ContinuationSnapshot,
    *,
    client_submission_id: str,
) -> dict[str, Any]:
    """Build the exact ordinary ``SessionMessagePayload`` subset used on wire."""

    submission_id = _non_empty_text(client_submission_id)
    if not submission_id or len(submission_id) > 128:
        raise ValueError("client_submission_id is invalid")
    if (
        not snapshot.turn_id
        or len(snapshot.turn_id) > 160
        or not snapshot.head_id
        or len(snapshot.head_id) > 200
        or not snapshot.agent_id
        or len(snapshot.agent_id) > 160
        or isinstance(snapshot.ledger_seq, bool)
        or not isinstance(snapshot.ledger_seq, int)
        or snapshot.ledger_seq < 1
    ):
        raise ValueError("continuation snapshot is invalid")
    return {
        "clientSubmissionId": submission_id,
        "content": CONTINUATION_CONTENT,
        "turnMode": ORDINARY_CONTINUATION_TURN_MODE,
        "queueIfBusy": False,
        "continuation": snapshot.as_api_dict(),
    }


def request_fingerprint(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def continuation_key(session_id: str, snapshot: ContinuationSnapshot) -> str:
    value = {
        "sessionId": session_id,
        "turnId": snapshot.turn_id,
        "headId": snapshot.head_id,
        "ledgerSeq": snapshot.ledger_seq,
        "agentId": snapshot.agent_id,
    }
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _field(source: object, name: str) -> object:
    if isinstance(source, Mapping):
        return source.get(name, _MISSING)
    return getattr(source, name, _MISSING)


def validate_control_lease(
    lease: object,
    requirement: LeaseRequirement,
    *,
    now_ms: int,
) -> LeaseValidation:
    """Validate the current ``DawnLeaseSnapshot`` signal for auto control."""

    if lease is None:
        return LeaseValidation(False, "control_lease_missing")
    if (
        not requirement.team_id
        or not requirement.runtime_id
        or not requirement.holder_id
    ):
        return LeaseValidation(False, "control_lease_requirement_incomplete")
    if isinstance(requirement.fencing_epoch, bool) or requirement.fencing_epoch < 1:
        return LeaseValidation(False, "control_lease_epoch_requirement_invalid")
    lease_id = _non_empty_text(_field(lease, "lease_id"))
    holder_id = _non_empty_text(_field(lease, "holder_id"))
    team_id = _non_empty_text(_field(lease, "team_id"))
    runtime_id = _non_empty_text(_field(lease, "runtime_id"))
    fencing_epoch = _field(lease, "fencing_epoch")
    expires_at_ms = _field(lease, "expires_at_ms")
    ended_at_ms = _field(lease, "ended_at_ms")
    active = _field(lease, "active")
    if not lease_id or not holder_id or not team_id or not runtime_id:
        return LeaseValidation(False, "control_lease_identity_incomplete")
    if (
        not isinstance(fencing_epoch, int)
        or isinstance(fencing_epoch, bool)
        or fencing_epoch < 1
    ):
        return LeaseValidation(False, "control_lease_epoch_invalid")
    if not isinstance(expires_at_ms, int) or isinstance(expires_at_ms, bool):
        return LeaseValidation(False, "control_lease_expiry_invalid")
    if ended_at_ms is not None:
        return LeaseValidation(False, "control_lease_ended", lease_id, fencing_epoch)
    if active is not True:
        return LeaseValidation(False, "control_lease_inactive", lease_id, fencing_epoch)
    if now_ms >= expires_at_ms:
        return LeaseValidation(False, "control_lease_expired", lease_id, fencing_epoch)
    if team_id != requirement.team_id or runtime_id != requirement.runtime_id:
        return LeaseValidation(
            False, "control_lease_scope_mismatch", lease_id, fencing_epoch
        )
    if holder_id != requirement.holder_id:
        return LeaseValidation(
            False, "control_lease_holder_mismatch", lease_id, fencing_epoch
        )
    if fencing_epoch != requirement.fencing_epoch:
        return LeaseValidation(
            False, "control_lease_fencing_mismatch", lease_id, fencing_epoch
        )
    if requirement.lease_id is not None and lease_id != requirement.lease_id:
        return LeaseValidation(
            False, "control_lease_id_mismatch", lease_id, fencing_epoch
        )
    return LeaseValidation(True, "control_lease_valid", lease_id, fencing_epoch)


def validate_control_status(
    status: object,
    *,
    active_task: str,
    expected_revision: int,
) -> ControlStatusValidation:
    """Validate one external DawnControl status response fail-closed."""

    if (
        not isinstance(active_task, str)
        or not active_task.strip()
        or type(expected_revision) is not int
        or expected_revision < 0
    ):
        return ControlStatusValidation(False, "control_requirement_invalid")
    if not isinstance(status, Mapping):
        return ControlStatusValidation(False, "control_status_invalid")
    if status.get("ok") is not True or bool(status.get("error")):
        return ControlStatusValidation(False, "control_status_not_ok")
    mode = status.get("mode")
    if not isinstance(mode, str) or mode != "auto":
        return ControlStatusValidation(False, "control_mode_not_auto")
    active = status.get("active")
    if not isinstance(active, str) or active != active_task:
        return ControlStatusValidation(False, "control_active_mismatch")
    revision = status.get("revision")
    if type(revision) is not int or revision < 0:
        return ControlStatusValidation(False, "control_revision_invalid")
    if revision != expected_revision:
        return ControlStatusValidation(False, "control_revision_mismatch")
    return ControlStatusValidation(True, "control_status_valid", active, revision)


class DurableResumeStore:
    """Small SQLite journal: one continuation per durable dispatcher scope."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.path), timeout=5.0)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS dawn_resume_attempts (
                    continuation_key TEXT PRIMARY KEY,
                    scope_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    turn_id TEXT NOT NULL,
                    head_id TEXT NOT NULL,
                    ledger_seq INTEGER NOT NULL,
                    request_fingerprint TEXT NOT NULL,
                    client_submission_id TEXT NOT NULL,
                    lease_id TEXT NOT NULL,
                    fencing_epoch INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL,
                    updated_at_ms INTEGER NOT NULL,
                    authority_kind TEXT NOT NULL DEFAULT 'lease',
                    control_task TEXT NOT NULL DEFAULT '',
                    control_revision INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS dawn_resume_scopes (
                    scope_id TEXT PRIMARY KEY,
                    continuation_key TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL
                );
                """
            )
            columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(dawn_resume_attempts)")
            }
            migrations = (
                ("authority_kind", "TEXT NOT NULL DEFAULT 'lease'"),
                ("control_task", "TEXT NOT NULL DEFAULT ''"),
                ("control_revision", "INTEGER NOT NULL DEFAULT 0"),
            )
            for name, declaration in migrations:
                if name not in columns:
                    connection.execute(
                        f"ALTER TABLE dawn_resume_attempts ADD COLUMN {name} {declaration}"
                    )

    @staticmethod
    def _record(row: sqlite3.Row) -> AttemptRecord:
        return AttemptRecord(
            continuation_key=str(row["continuation_key"]),
            scope_id=str(row["scope_id"]),
            session_id=str(row["session_id"]),
            agent_id=str(row["agent_id"]),
            turn_id=str(row["turn_id"]),
            head_id=str(row["head_id"]),
            ledger_seq=int(row["ledger_seq"]),
            request_fingerprint=str(row["request_fingerprint"]),
            client_submission_id=str(row["client_submission_id"]),
            lease_id=str(row["lease_id"]),
            fencing_epoch=int(row["fencing_epoch"]),
            status=str(row["status"]),
            reason=str(row["reason"]),
            created_at_ms=int(row["created_at_ms"]),
            updated_at_ms=int(row["updated_at_ms"]),
            authority_kind=str(row["authority_kind"]),
            control_task=str(row["control_task"]),
            control_revision=int(row["control_revision"]),
        )

    def lookup(
        self,
        *,
        scope_id: str,
        session_id: str,
        snapshot: ContinuationSnapshot,
        request_fp: str,
    ) -> Reservation | None:
        key = continuation_key(session_id, snapshot)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM dawn_resume_attempts WHERE continuation_key=?", (key,)
            ).fetchone()
            if row is not None:
                record = self._record(row)
                if record.scope_id != scope_id:
                    return Reservation(
                        "scope_conflict", record, "continuation_scope_conflict"
                    )
                if record.request_fingerprint != request_fp:
                    return Reservation(
                        "request_mismatch", record, "continuation_request_mismatch"
                    )
                return Reservation("existing", record)
            scope_row = connection.execute(
                "SELECT continuation_key FROM dawn_resume_scopes WHERE scope_id=?",
                (scope_id,),
            ).fetchone()
            if scope_row is not None:
                return Reservation("budget_exhausted", None, "resume_budget_exhausted")
        return None

    def reserve(
        self,
        *,
        scope_id: str,
        session_id: str,
        snapshot: ContinuationSnapshot,
        request_fp: str,
        client_submission_id: str,
        lease_id: str | None = None,
        fencing_epoch: int | None = None,
        now_ms: int,
        authority_kind: str = "lease",
        control_task: str | None = None,
        control_revision: int | None = None,
    ) -> Reservation:
        if authority_kind == "lease":
            if (
                not isinstance(lease_id, str)
                or not lease_id.strip()
                or type(fencing_epoch) is not int
                or fencing_epoch < 1
            ):
                raise ValueError("lease authority reservation is incomplete")
            stored_lease_id = lease_id
            stored_fencing_epoch = fencing_epoch
            stored_control_task = ""
            stored_control_revision = 0
        elif authority_kind == "dawn_control":
            if (
                not isinstance(control_task, str)
                or not control_task.strip()
                or type(control_revision) is not int
                or control_revision < 0
            ):
                raise ValueError("control authority reservation is incomplete")
            stored_lease_id = ""
            stored_fencing_epoch = 0
            stored_control_task = control_task
            stored_control_revision = control_revision
        else:
            raise ValueError("unknown resume authority kind")
        key = continuation_key(session_id, snapshot)
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM dawn_resume_attempts WHERE continuation_key=?", (key,)
            ).fetchone()
            if row is not None:
                record = self._record(row)
                connection.rollback()
                if record.scope_id != scope_id:
                    return Reservation(
                        "scope_conflict", record, "continuation_scope_conflict"
                    )
                if record.request_fingerprint != request_fp:
                    return Reservation(
                        "request_mismatch", record, "continuation_request_mismatch"
                    )
                return Reservation("existing", record)
            scope_row = connection.execute(
                "SELECT continuation_key FROM dawn_resume_scopes WHERE scope_id=?",
                (scope_id,),
            ).fetchone()
            if scope_row is not None:
                connection.rollback()
                return Reservation("budget_exhausted", None, "resume_budget_exhausted")
            connection.execute(
                "INSERT INTO dawn_resume_scopes(scope_id, continuation_key, created_at_ms) VALUES(?,?,?)",
                (scope_id, key, now_ms),
            )
            connection.execute(
                """
                INSERT INTO dawn_resume_attempts(
                    continuation_key, scope_id, session_id, agent_id, turn_id, head_id,
                    ledger_seq, request_fingerprint, client_submission_id, lease_id,
                    fencing_epoch, status, reason, created_at_ms, updated_at_ms,
                    authority_kind, control_task, control_revision
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    key,
                    scope_id,
                    session_id,
                    snapshot.agent_id,
                    snapshot.turn_id,
                    snapshot.head_id,
                    snapshot.ledger_seq,
                    request_fp,
                    client_submission_id,
                    stored_lease_id,
                    stored_fencing_epoch,
                    "prepared",
                    "reserved",
                    now_ms,
                    now_ms,
                    authority_kind,
                    stored_control_task,
                    stored_control_revision,
                ),
            )
            connection.commit()
            stored = connection.execute(
                "SELECT * FROM dawn_resume_attempts WHERE continuation_key=?", (key,)
            ).fetchone()
            return Reservation("reserved", self._record(stored))
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def mark(self, key: str, *, status: str, reason: str, now_ms: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE dawn_resume_attempts SET status=?, reason=?, updated_at_ms=? "
                "WHERE continuation_key=? AND status='prepared'",
                (status, reason, now_ms, key),
            )


def _decision_from_record(record: AttemptRecord, session_id: str) -> ResumeDecision:
    if record.status == "accepted":
        return ResumeDecision(DUPLICATE, "already_accepted", session_id)
    if record.status in {"prepared", "uncertain"}:
        return ResumeDecision(
            MANUAL_REQUIRED, "submission_outcome_uncertain", session_id
        )
    if record.status in {"expired", "rejected"}:
        return ResumeDecision(
            MANUAL_REQUIRED,
            f"resume_snapshot_expired:{record.reason}"
            if record.reason
            else "resume_snapshot_expired",
            session_id,
        )
    return ResumeDecision(
        MANUAL_REQUIRED, f"resume_attempt_{record.status}", session_id
    )


def _lease_authority_probe(
    lease_provider: Callable[[], object | None],
    lease_requirement: LeaseRequirement,
    clock_provider: Callable[[], int] | None = None,
) -> Callable[[int | None], _AuthorityCheck]:
    clock = clock_provider or (lambda: int(time.time() * 1000))

    def probe(now_ms: int | None) -> _AuthorityCheck:
        try:
            lease = lease_provider()
        except Exception:  # noqa: BLE001 - Untrusted adapter failure must stop unattended writes.
            return _AuthorityCheck(False, "control_lease_unavailable")
        checked_at = clock() if now_ms is None else now_ms
        validation = validate_control_lease(lease, lease_requirement, now_ms=checked_at)
        if not validation.ok:
            return _AuthorityCheck(False, validation.reason)
        return _AuthorityCheck(
            True,
            validation.reason,
            _AuthorityStamp("lease", validation.lease_id, validation.fencing_epoch),
        )

    return probe


def _control_authority_probe(
    control_status: Callable[[], object],
    active_task: str,
    expected_revision: int,
) -> Callable[[int | None], _AuthorityCheck]:
    def probe(_now_ms: int | None) -> _AuthorityCheck:
        try:
            status = control_status()
        except Exception:  # noqa: BLE001 - Untrusted adapter failure must stop unattended writes.
            return _AuthorityCheck(False, "control_status_unavailable")
        validation = validate_control_status(
            status,
            active_task=active_task,
            expected_revision=expected_revision,
        )
        if not validation.ok:
            return _AuthorityCheck(False, validation.reason)
        return _AuthorityCheck(
            True,
            validation.reason,
            _AuthorityStamp(
                "dawn_control", validation.active_task, validation.revision
            ),
        )

    return probe


def _legacy_receipt_reason(
    response: object,
    payload: Mapping[str, Any],
    session_id: str,
    snapshot: ContinuationSnapshot,
) -> str:
    del payload, session_id, snapshot
    if (
        not isinstance(response, Mapping)
        or response.get("accepted") is False
        or response.get("ok") is False
        or bool(response.get("error"))
    ):
        return "submission_response_invalid"
    return ""


def _strict_202_receipt_reason(
    response: object,
    payload: Mapping[str, Any],
    session_id: str,
    snapshot: ContinuationSnapshot,
) -> str:
    if not isinstance(response, Mapping):
        return "receipt_not_object"
    if "ok" in response and response.get("ok") is not True:
        return "receipt_rejected"
    if bool(response.get("error")):
        return "receipt_rejected"
    if response.get("accepted") is not True:
        return "receipt_not_accepted"
    returned_session_id = response.get("sessionId")
    if not isinstance(returned_session_id, str) or returned_session_id != session_id:
        return "receipt_session_mismatch"
    expected_submission_id = payload.get("clientSubmissionId")
    returned_submission_id = response.get("clientSubmissionId")
    if (
        not isinstance(expected_submission_id, str)
        or not expected_submission_id
        or not isinstance(returned_submission_id, str)
        or returned_submission_id != expected_submission_id
    ):
        return "receipt_client_submission_mismatch"
    turn_id = response.get("turnId")
    if not isinstance(turn_id, str) or not turn_id.strip():
        return "receipt_turn_id_missing"
    if turn_id != turn_id.strip():
        return "receipt_turn_id_invalid"
    if turn_id == snapshot.turn_id:
        return "receipt_turn_id_not_new"
    return ""


def _run_with_authority(
    *,
    session_id: str,
    scope_id: str,
    fetch_session: Callable[[str], Mapping[str, Any]],
    submit_message: Callable[[str, Mapping[str, Any]], Mapping[str, Any]],
    store: DurableResumeStore,
    authority_probe: Callable[[int | None], _AuthorityCheck],
    authority_changed_reason: str,
    receipt_validator: Callable[
        [object, Mapping[str, Any], str, ContinuationSnapshot],
        str,
    ],
    invalid_receipt_reason: str,
    pending_tool_approvals: object = _UNCHECKED,
    now_ms: Callable[[], int] | None = None,
    sleep: Callable[[float], None] | None = None,
    wait_timeout_ms: int = 30_000,
    poll_interval_ms: int = 500,
) -> ResumeDecision:
    if not _non_empty_text(scope_id):
        return ResumeDecision(MANUAL_REQUIRED, "scope_id_required", session_id)
    if isinstance(wait_timeout_ms, bool) or wait_timeout_ms < 0:
        raise ValueError("wait_timeout_ms must be >= 0")
    if isinstance(poll_interval_ms, bool) or poll_interval_ms < 1:
        raise ValueError("poll_interval_ms must be >= 1")
    clock = now_ms or (lambda: int(time.time() * 1000))
    sleeper = sleep or time.sleep
    started_ms = clock()

    while True:
        try:
            detail = fetch_session(session_id)
        except Exception:  # noqa: BLE001 - Untrusted adapter failure must stop unattended writes.
            return ResumeDecision(MANUAL_REQUIRED, "session_fetch_failed", session_id)
        assessment = assess_session(
            detail, session_id, pending_tool_approvals=pending_tool_approvals
        )
        if assessment.action == WAIT:
            now = clock()
            elapsed = max(0, now - started_ms)
            if elapsed >= wait_timeout_ms:
                return ResumeDecision(TIMEOUT, assessment.reason, session_id)
            sleep_ms = min(poll_interval_ms, wait_timeout_ms - elapsed)
            sleeper(sleep_ms / 1000.0)
            continue
        if assessment.action in {TERMINAL, MANUAL_REQUIRED}:
            return ResumeDecision(assessment.action, assessment.reason, session_id)
        break

    snapshot = assessment.snapshot
    if snapshot is None:
        return ResumeDecision(
            MANUAL_REQUIRED, "continuation_snapshot_missing", session_id
        )
    key = continuation_key(session_id, snapshot)
    client_submission_id = (
        "dawn-resume-" + hashlib.sha256(f"{scope_id}\0{key}".encode()).hexdigest()[:48]
    )
    payload = build_continuation_payload(
        snapshot, client_submission_id=client_submission_id
    )
    request_fp = request_fingerprint(payload)

    previous = store.lookup(
        scope_id=scope_id,
        session_id=session_id,
        snapshot=snapshot,
        request_fp=request_fp,
    )
    if previous is not None:
        if previous.record is not None and previous.outcome in {
            "existing",
            "scope_conflict",
            "request_mismatch",
        }:
            if previous.outcome != "existing":
                return ResumeDecision(MANUAL_REQUIRED, previous.reason, session_id)
            return _decision_from_record(previous.record, session_id)
        return ResumeDecision(MANUAL_REQUIRED, previous.reason, session_id)

    now = clock()
    initial_authority = authority_probe(now)
    if not initial_authority.ok:
        return ResumeDecision(MANUAL_REQUIRED, initial_authority.reason, session_id)
    stamp = initial_authority.stamp
    if stamp is None:
        return ResumeDecision(
            MANUAL_REQUIRED, "resume_authority_unverified", session_id
        )

    reservation = store.reserve(
        scope_id=scope_id,
        session_id=session_id,
        snapshot=snapshot,
        request_fp=request_fp,
        client_submission_id=client_submission_id,
        lease_id=stamp.reference if stamp.kind == "lease" else None,
        fencing_epoch=stamp.revision if stamp.kind == "lease" else None,
        now_ms=now,
        authority_kind=stamp.kind,
        control_task=stamp.reference if stamp.kind == "dawn_control" else None,
        control_revision=stamp.revision if stamp.kind == "dawn_control" else None,
    )
    if reservation.outcome != "reserved" or reservation.record is None:
        if reservation.record is not None and reservation.outcome == "existing":
            return _decision_from_record(reservation.record, session_id)
        return ResumeDecision(
            MANUAL_REQUIRED,
            reservation.reason or "resume_reservation_rejected",
            session_id,
        )

    # Re-read both authorities immediately before the POST. A reservation is
    # deliberately burned if either changed; this helper never retries it.
    try:
        fresh_detail = fetch_session(session_id)
    except Exception:  # noqa: BLE001 - Untrusted adapter failure must stop unattended writes.
        store.mark(
            key, status="expired", reason="preflight_refetch_failed", now_ms=clock()
        )
        return ResumeDecision(MANUAL_REQUIRED, "preflight_refetch_failed", session_id)
    fresh_assessment = assess_session(
        fresh_detail, session_id, pending_tool_approvals=pending_tool_approvals
    )
    if fresh_assessment.action != RESUMED or fresh_assessment.snapshot != snapshot:
        store.mark(
            key,
            status="expired",
            reason="continuation_snapshot_changed",
            now_ms=clock(),
        )
        return ResumeDecision(
            MANUAL_REQUIRED, "continuation_snapshot_changed", session_id
        )
    fresh_authority = authority_probe(None)
    if not fresh_authority.ok:
        store.mark(key, status="expired", reason=fresh_authority.reason, now_ms=clock())
        return ResumeDecision(MANUAL_REQUIRED, fresh_authority.reason, session_id)
    if fresh_authority.stamp != stamp:
        store.mark(
            key,
            status="expired",
            reason=authority_changed_reason,
            now_ms=clock(),
        )
        return ResumeDecision(MANUAL_REQUIRED, authority_changed_reason, session_id)

    try:
        response = submit_message(session_id, payload)
    except TimeoutError:
        store.mark(key, status="uncertain", reason="submission_timeout", now_ms=clock())
        return ResumeDecision(
            MANUAL_REQUIRED,
            "submission_timeout_uncertain",
            session_id,
            payload,
        )
    except Exception:  # noqa: BLE001 - Untrusted adapter failure must stop unattended writes.
        store.mark(
            key, status="uncertain", reason="submission_exception", now_ms=clock()
        )
        return ResumeDecision(
            MANUAL_REQUIRED,
            "submission_outcome_uncertain",
            session_id,
            payload,
        )
    receipt_reason = receipt_validator(response, payload, session_id, snapshot)
    if receipt_reason:
        store.mark(key, status="uncertain", reason=receipt_reason, now_ms=clock())
        return ResumeDecision(
            MANUAL_REQUIRED, invalid_receipt_reason, session_id, payload
        )
    store.mark(key, status="accepted", reason="accepted", now_ms=clock())
    return ResumeDecision(RESUMED, "accepted", session_id, payload, dict(response))


def run_once(
    *,
    session_id: str,
    scope_id: str,
    fetch_session: Callable[[str], Mapping[str, Any]],
    submit_message: Callable[[str, Mapping[str, Any]], Mapping[str, Any]],
    store: DurableResumeStore,
    lease_provider: Callable[[], object | None],
    lease_requirement: LeaseRequirement,
    pending_tool_approvals: object = _UNCHECKED,
    now_ms: Callable[[], int] | None = None,
    sleep: Callable[[float], None] | None = None,
    wait_timeout_ms: int = 30_000,
    poll_interval_ms: int = 500,
) -> ResumeDecision:
    """Observe a session until settled, then continue at most once per scope.

    scope_id is the durable identity of one dispatcher/WorkRun cycle. Once a
    POST is reserved for that scope no second continuation is allowed, even if
    a later turn reaches needs_continue again. This path always requires a
    real, currently valid control lease.
    """

    return _run_with_authority(
        session_id=session_id,
        scope_id=scope_id,
        fetch_session=fetch_session,
        submit_message=submit_message,
        store=store,
        authority_probe=_lease_authority_probe(
            lease_provider, lease_requirement, now_ms
        ),
        authority_changed_reason="control_lease_changed",
        receipt_validator=_legacy_receipt_reason,
        invalid_receipt_reason="submission_response_invalid",
        pending_tool_approvals=pending_tool_approvals,
        now_ms=now_ms,
        sleep=sleep,
        wait_timeout_ms=wait_timeout_ms,
        poll_interval_ms=poll_interval_ms,
    )


def run_controlled_once(
    *,
    session_id: str,
    scope_id: str,
    fetch_session: Callable[[str], Mapping[str, Any]],
    submit_message: Callable[[str, Mapping[str, Any]], Mapping[str, Any]],
    store: DurableResumeStore,
    control_status: Callable[[], object],
    active_task: str,
    expected_revision: int,
    pending_tool_approvals: object = _UNCHECKED,
    now_ms: Callable[[], int] | None = None,
    sleep: Callable[[float], None] | None = None,
    wait_timeout_ms: int = 30_000,
    poll_interval_ms: int = 500,
) -> ResumeDecision:
    """Continue once only while an external DawnControl auto task is verified.

    control_status must return the current DawnControl status response. Both
    the pre-reservation read and the immediate pre-submit read must prove
    ok is True with exact mode auto, active equal to active_task, and revision
    equal to expected_revision. A submission is accepted only with a strict
    HTTP 202 receipt identity and a new, non-empty turn id. Any result that
    cannot prove acceptance is persisted as uncertain and never replayed.
    """

    return _run_with_authority(
        session_id=session_id,
        scope_id=scope_id,
        fetch_session=fetch_session,
        submit_message=submit_message,
        store=store,
        authority_probe=_control_authority_probe(
            control_status,
            active_task,
            expected_revision,
        ),
        authority_changed_reason="control_state_changed",
        receipt_validator=_strict_202_receipt_reason,
        invalid_receipt_reason="submission_outcome_uncertain",
        pending_tool_approvals=pending_tool_approvals,
        now_ms=now_ms,
        sleep=sleep,
        wait_timeout_ms=wait_timeout_ms,
        poll_interval_ms=poll_interval_ms,
    )
