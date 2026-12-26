"""Dawn-only persistent plan control.

The library is a trusted platform-side state machine. It never launches work,
reads research data, or talks to a model. Coordinator processes use claim/finish;
human control surfaces submit structured actions through handle().
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_BUSY_TIMEOUT_MS = 5000
MAX_REQUEST_ID_LENGTH = 128
MAX_GUIDANCE_LENGTH = 500

ACTIONS = frozenset({"status", "pause", "resume", "takeover", "return", "guide"})
MODES = ("auto", "pausing", "paused", "manual", "taking_over")
_REQUIRED_TABLES = frozenset({"dawn_control_state", "dawn_control_requests"})
_ALLOWED_FIELDS = frozenset({"action", "requestId", "expectedRevision", "guidance"})

_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE dawn_control_state (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        revision INTEGER NOT NULL CHECK (revision >= 0),
        mode TEXT NOT NULL CHECK (
            mode IN ('auto', 'pausing', 'paused', 'manual', 'taking_over')
        ),
        guidance TEXT NOT NULL,
        active TEXT
    )
    """,
    """
    CREATE TABLE dawn_control_requests (
        request_id TEXT PRIMARY KEY,
        fingerprint TEXT NOT NULL,
        response_json TEXT NOT NULL
    )
    """,
    """
    INSERT INTO dawn_control_state (
        singleton, revision, mode, guidance, active
    ) VALUES (1, 0, 'auto', '', NULL)
    """,
)


@dataclass(frozen=True, slots=True)
class _State:
    revision: int
    mode: str
    guidance: str
    active: str | None

    def response(self, *, ok: bool = True, error: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": ok,
            "revision": self.revision,
            "mode": self.mode,
            "guidance": self.guidance,
            "active": self.active,
        }
        if error:
            payload["error"] = error
        return payload


@dataclass(frozen=True, slots=True)
class _Request:
    action: str
    request_id: str
    expected_revision: int | None
    guidance: str | None


class _RequestFailure(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _StoreFailure(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


_INITIAL_STATE = _State(revision=0, mode="auto", guidance="", active=None)


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _valid_text(value: Any, *, max_length: int | None = None) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    if max_length is not None and len(value) > max_length:
        return False
    try:
        value.encode("utf-8", "strict")
    except UnicodeEncodeError:
        return False
    return True


def _validate_state(row: tuple[Any, ...]) -> _State:
    if len(row) != 4:
        raise sqlite3.DatabaseError("invalid state row")
    revision, mode, guidance, active = row
    if type(revision) is not int or revision < 0:
        raise sqlite3.DatabaseError("invalid revision")
    if mode not in MODES or not isinstance(guidance, str):
        raise sqlite3.DatabaseError("invalid mode or guidance")
    if active is not None and (not isinstance(active, str) or not active.strip()):
        raise sqlite3.DatabaseError("invalid active task")
    if mode in {"paused", "manual"} and active is not None:
        raise sqlite3.DatabaseError("inactive mode has active task")
    if mode in {"pausing", "taking_over"} and active is None:
        raise sqlite3.DatabaseError("transition mode has no active task")
    return _State(revision=revision, mode=mode, guidance=guidance, active=active)


def _validate_stored_response(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise sqlite3.DatabaseError("stored response is not an object")
    if not isinstance(value.get("ok"), bool):
        raise sqlite3.DatabaseError("stored response has invalid ok")
    revision = value.get("revision")
    if type(revision) is not int or revision < 0:
        raise sqlite3.DatabaseError("stored response has invalid revision")
    if value.get("mode") not in MODES or not isinstance(value.get("guidance"), str):
        raise sqlite3.DatabaseError("stored response has invalid state")
    active = value.get("active")
    if active is not None and not isinstance(active, str):
        raise sqlite3.DatabaseError("stored response has invalid active")
    if "error" in value and not isinstance(value["error"], str):
        raise sqlite3.DatabaseError("stored response has invalid error")
    return value


def _parse_request(payload: Any) -> _Request:
    if not isinstance(payload, Mapping):
        raise _RequestFailure("invalid_request")
    if any(key not in _ALLOWED_FIELDS for key in payload):
        raise _RequestFailure("unsupported_field")

    action = payload.get("action")
    if not isinstance(action, str) or action not in ACTIONS:
        raise _RequestFailure("unsupported_action")

    request_id = payload.get("requestId")
    if not _valid_text(request_id, max_length=MAX_REQUEST_ID_LENGTH):
        raise _RequestFailure("invalid_request_id")

    if action != "guide" and "guidance" in payload:
        raise _RequestFailure("unexpected_guidance")

    guidance: str | None = None
    if action == "guide":
        raw_guidance = payload.get("guidance")
        if not _valid_text(raw_guidance, max_length=MAX_GUIDANCE_LENGTH):
            raise _RequestFailure("invalid_guidance")
        guidance = raw_guidance

    has_expected = "expectedRevision" in payload
    expected_raw = payload.get("expectedRevision")
    if has_expected:
        if type(expected_raw) is not int or expected_raw < 0:
            raise _RequestFailure("invalid_expected_revision")
        expected_revision: int | None = expected_raw
    else:
        expected_revision = None

    if action != "status" and expected_revision is None:
        raise _RequestFailure("missing_expected_revision")

    return _Request(
        action=action,
        request_id=request_id,
        expected_revision=expected_revision,
        guidance=guidance,
    )


def _request_fingerprint(request: _Request) -> str:
    normalized = {
        "action": request.action,
        "expectedRevision": request.expected_revision,
        "guidance": request.guidance if request.action == "guide" else None,
    }
    return hashlib.sha256(_canonical_json(normalized).encode("utf-8")).hexdigest()


def _is_busy_error(error: BaseException) -> bool:
    detail = str(error).lower()
    return "locked" in detail or "busy" in detail


class DawnControl:
    """SQLite-backed control authority for Dawn research plans."""

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    ) -> None:
        raw = os.fspath(path)
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("DawnControl requires a filesystem path")
        cleaned = raw.strip()
        if cleaned == ":memory:" or cleaned.lower().startswith("file:"):
            raise ValueError("DawnControl requires a persistent filesystem path")
        if type(busy_timeout_ms) is not int or busy_timeout_ms <= 0:
            raise ValueError("busy_timeout_ms must be a positive integer")
        self.path = Path(raw).expanduser().resolve(strict=False)
        self.busy_timeout_ms = busy_timeout_ms

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        """Apply one human control request and return one response object."""
        try:
            parsed = _parse_request(request)
        except _RequestFailure as error:
            return self._safe_state().response(ok=False, error=error.code)

        if parsed.action == "status":
            try:
                return self._read_current_state().response()
            except _StoreFailure as error:
                return _INITIAL_STATE.response(ok=False, error=error.code)

        try:
            return self._write_transaction(
                lambda connection, state: self._execute_command(
                    connection, state, parsed
                )
            )
        except _StoreFailure as error:
            return self._safe_state().response(ok=False, error=error.code)
        except Exception:  # noqa: BLE001 - API always returns one response object
            return self._safe_state().response(ok=False, error="store_error")

    def _review_matches(
        self, task_id: str, revision: int, release_digest: str | None
    ) -> bool:
        """Match the trusted coordinator's review receipt, never caller-supplied JSON.

        Only the coordinator writes this private sibling directory, after
        verifying both platform sessions and the complete release manifest.
        Receipts are immutable and invalidated by any control revision change.
        """
        if not re.fullmatch(r"rnd_[0-9a-f]{32}", task_id):
            return False
        if not isinstance(release_digest, str) or not re.fullmatch(
            r"[0-9a-f]{64}", release_digest
        ):
            return False
        folder = self.path.with_name(self.path.name + ".reviews")
        path = folder / f"{task_id}.{revision}.json"
        if folder.is_symlink() or path.is_symlink() or not path.is_file():
            return False
        with path.open("rb") as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            return False
        receipt = json.loads(raw)
        return (
            receipt["round"] == task_id
            and type(receipt["revision"]) is int
            and receipt["revision"] == revision
            and receipt["release"] == release_digest
            and receipt["verdict"] == "accept"
            and receipt["action"] in {"main", "diagnose", "verify"}
            and receipt["classification"] == receipt["action"]
            and all(
                isinstance(receipt[key], str)
                and re.fullmatch(r"[0-9a-f]{64}", receipt[key])
                for key in ("evidence", "subject", "review")
            )
            and all(
                _valid_text(receipt[a])
                and _valid_text(receipt[b])
                and receipt[a].strip().casefold() != receipt[b].strip().casefold()
                for a, b in (("agent", "review_agent"), ("session", "review_session"))
            )
        )

    def claim(
        self, task_id: str, revision: int, *, release_digest: str | None = None
    ) -> bool:
        """Claim a coordinator slot. R4 round IDs require the reviewed release."""
        if not _valid_text(task_id):
            return False
        if type(revision) is not int or revision < 0:
            return False

        def apply(connection: sqlite3.Connection, state: _State) -> bool:
            if (
                state.revision != revision
                or state.mode != "auto"
                or state.active is not None
            ):
                return False
            if task_id.strip().casefold().startswith("rnd_") and not self._review_matches(
                task_id, revision, release_digest
            ):
                return False
            updated = _State(
                revision=state.revision + 1,
                mode="auto",
                guidance=state.guidance,
                active=task_id,
            )
            self._save_state(connection, updated)
            return True

        try:
            return bool(self._write_transaction(apply))
        except Exception:  # noqa: BLE001 - bool APIs fail closed
            return False

    def finish(self, task_id: str) -> bool:
        """Confirm the matching task reached a safe point and release it."""
        if not _valid_text(task_id):
            return False

        def apply(connection: sqlite3.Connection, state: _State) -> bool:
            if state.active is None or state.active != task_id:
                return False
            if state.mode == "auto":
                next_mode = "auto"
            elif state.mode == "pausing":
                next_mode = "paused"
            elif state.mode == "taking_over":
                next_mode = "manual"
            else:
                return False
            updated = _State(
                revision=state.revision + 1,
                mode=next_mode,
                guidance=state.guidance,
                active=None,
            )
            self._save_state(connection, updated)
            return True

        try:
            return bool(self._write_transaction(apply))
        except Exception:  # noqa: BLE001 - bool APIs fail closed
            return False

    def _safe_state(self) -> _State:
        try:
            return self._read_current_state()
        except Exception:  # noqa: BLE001 - status fallback rejects faults
            return _INITIAL_STATE

    def _readonly_connection(self) -> sqlite3.Connection:
        uri = self.path.as_uri() + "?mode=ro"
        connection = sqlite3.connect(
            uri,
            uri=True,
            timeout=self.busy_timeout_ms / 1000.0,
            isolation_level=None,
            check_same_thread=False,
        )
        try:
            connection.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
            connection.execute("PRAGMA query_only = ON")
        except Exception:
            connection.close()
            raise
        return connection

    def _write_connection(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            str(self.path),
            timeout=self.busy_timeout_ms / 1000.0,
            isolation_level=None,
            check_same_thread=False,
        )
        try:
            connection.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA synchronous = FULL")
            connection.execute("PRAGMA temp_store = MEMORY")
        except Exception:
            connection.close()
            raise
        return connection

    def _classify_store(
        self, connection: sqlite3.Connection
    ) -> tuple[str, _State | None]:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if version == 0 and not tables:
            return "empty", None
        if version != SCHEMA_VERSION or not _REQUIRED_TABLES.issubset(tables):
            return "foreign", None
        rows = connection.execute(
            "SELECT revision, mode, guidance, active "
            "FROM dawn_control_state WHERE singleton = 1"
        ).fetchall()
        if len(rows) != 1:
            raise sqlite3.DatabaseError("missing control state")
        return "valid", _validate_state(tuple(rows[0]))

    def _read_current_state(self) -> _State:
        try:
            if self.path.stat().st_size == 0:
                return _INITIAL_STATE
        except FileNotFoundError:
            return _INITIAL_STATE
        except OSError as error:
            raise _StoreFailure("store_error") from error

        try:
            connection = self._readonly_connection()
        except sqlite3.OperationalError as error:
            if _is_busy_error(error):
                raise _StoreFailure("store_busy") from error
            raise _StoreFailure("store_error") from error
        try:
            kind, state = self._classify_store(connection)
            if kind == "empty":
                return _INITIAL_STATE
            if kind == "foreign" or state is None:
                raise _StoreFailure("unsupported_store")
            return state
        except _StoreFailure:
            raise
        except sqlite3.OperationalError as error:
            if _is_busy_error(error):
                raise _StoreFailure("store_busy") from error
            raise _StoreFailure("store_error") from error
        except (sqlite3.Error, OSError, ValueError) as error:
            raise _StoreFailure("store_error") from error
        finally:
            connection.close()

    def _preflight_existing_store(self) -> None:
        try:
            stat = self.path.stat()
            if stat.st_size == 0:
                return
        except FileNotFoundError:
            return
        except OSError as error:
            raise _StoreFailure("store_error") from error

        try:
            connection = self._readonly_connection()
        except sqlite3.OperationalError as error:
            if _is_busy_error(error):
                raise _StoreFailure("store_busy") from error
            raise _StoreFailure("store_error") from error
        try:
            kind, _ = self._classify_store(connection)
            if kind == "foreign":
                raise _StoreFailure("unsupported_store")
        except _StoreFailure:
            raise
        except sqlite3.Error as error:
            if _is_busy_error(error):
                raise _StoreFailure("store_busy") from error
            raise _StoreFailure("store_error") from error
        finally:
            connection.close()

    def _ensure_writable_schema(
        self, connection: sqlite3.Connection
    ) -> _State:
        kind, state = self._classify_store(connection)
        if kind == "foreign":
            raise _StoreFailure("unsupported_store")
        if kind == "valid" and state is not None:
            return state
        for statement in _SCHEMA_STATEMENTS:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return _INITIAL_STATE

    def _write_transaction(self, operation: Callable[..., Any]) -> Any:
        try:
            self._preflight_existing_store()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = self._write_connection()
        except _StoreFailure:
            raise
        except sqlite3.OperationalError as error:
            if _is_busy_error(error):
                raise _StoreFailure("store_busy") from error
            raise _StoreFailure("store_error") from error
        except (sqlite3.Error, OSError) as error:
            raise _StoreFailure("store_error") from error

        try:
            connection.execute("BEGIN IMMEDIATE")
            state = self._ensure_writable_schema(connection)
            result = operation(connection, state)
            connection.execute("COMMIT")
            return result
        except _StoreFailure:
            self._rollback_quietly(connection)
            raise
        except sqlite3.OperationalError as error:
            self._rollback_quietly(connection)
            if _is_busy_error(error):
                raise _StoreFailure("store_busy") from error
            raise _StoreFailure("store_error") from error
        except (sqlite3.Error, OSError, ValueError) as error:
            self._rollback_quietly(connection)
            raise _StoreFailure("store_error") from error
        finally:
            connection.close()

    @staticmethod
    def _rollback_quietly(connection: sqlite3.Connection) -> None:
        if not connection.in_transaction:
            return
        try:
            connection.execute("ROLLBACK")
        except sqlite3.Error:
            pass

    @staticmethod
    def _save_state(connection: sqlite3.Connection, state: _State) -> None:
        cursor = connection.execute(
            "UPDATE dawn_control_state "
            "SET revision = ?, mode = ?, guidance = ?, active = ? "
            "WHERE singleton = 1",
            (state.revision, state.mode, state.guidance, state.active),
        )
        if cursor.rowcount != 1:
            raise sqlite3.DatabaseError("control state was not updated")

    def _execute_command(
        self,
        connection: sqlite3.Connection,
        state: _State,
        request: _Request,
    ) -> dict[str, Any]:
        fingerprint = _request_fingerprint(request)
        existing = connection.execute(
            "SELECT fingerprint, response_json "
            "FROM dawn_control_requests WHERE request_id = ?",
            (request.request_id,),
        ).fetchone()
        if existing is not None:
            if existing[0] != fingerprint:
                return state.response(ok=False, error="request_id_conflict")
            try:
                stored = _validate_stored_response(json.loads(existing[1]))
            except (TypeError, ValueError, sqlite3.Error) as error:
                raise _StoreFailure("store_error") from error
            return stored

        if request.expected_revision != state.revision:
            response = state.response(ok=False, error="stale_revision")
        else:
            transition = self._transition(state, request)
            if isinstance(transition, str):
                response = state.response(ok=False, error=transition)
            else:
                mode, guidance, active = transition
                updated = _State(
                    revision=state.revision + 1,
                    mode=mode,
                    guidance=guidance,
                    active=active,
                )
                self._save_state(connection, updated)
                response = updated.response()

        response_json = _canonical_json(response)
        connection.execute(
            "INSERT INTO dawn_control_requests "
            "(request_id, fingerprint, response_json) VALUES (?, ?, ?)",
            (request.request_id, fingerprint, response_json),
        )
        return response

    @staticmethod
    def _transition(
        state: _State, request: _Request
    ) -> tuple[str, str, str | None] | str:
        action = request.action
        if action == "guide":
            assert request.guidance is not None
            return state.mode, request.guidance, state.active

        if action == "pause":
            if state.mode != "auto":
                return "invalid_transition"
            next_mode = "paused" if state.active is None else "pausing"
            return next_mode, state.guidance, state.active

        if action == "resume":
            if state.mode != "paused" or state.active is not None:
                return "invalid_transition"
            return "auto", state.guidance, None

        if action == "takeover":
            if state.mode == "auto":
                if state.active is None:
                    return "manual", state.guidance, None
                return "taking_over", state.guidance, state.active
            if state.mode == "pausing":
                if state.active is None:
                    return "manual", state.guidance, None
                return "taking_over", state.guidance, state.active
            if state.mode == "paused" and state.active is None:
                return "manual", state.guidance, None
            return "invalid_transition"

        if action == "return":
            if state.mode == "manual" and state.active is None:
                return "auto", state.guidance, None
            return "invalid_transition"

        return "invalid_transition"


__all__ = [
    "ACTIONS",
    "DEFAULT_BUSY_TIMEOUT_MS",
    "MAX_GUIDANCE_LENGTH",
    "MAX_REQUEST_ID_LENGTH",
    "MODES",
    "SCHEMA_VERSION",
    "DawnControl",
]
