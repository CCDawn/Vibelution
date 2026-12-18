"""Bounded, read-only observation of authorized native runtime metadata.

This checkpoint is not a runtime index: absence never settles an operation.
Only identities, status/progress fingerprints and observation times survive a
restart. All wakes still belong to LauncherPatrol and native Session admission.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import logging
import math
import re
import threading
import time

import anyio

from core.infrastructure.atomic_io import atomic_write_json
from .migration_io import check_path

_LOGGER = logging.getLogger(__name__)

KINDS = ("session_turn", "session_queue", "runtime_task", "external_task", "team_run", "supervised_run",
         "self_evolution_run", "research_run")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}\Z")
_REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_ERROR_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_SAFE_CODE_CHARS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*\Z")
_SHORT_REVISION = re.compile(r"[A-Za-z0-9._:/-]{1,12}\Z")
_FAILURES = {"failed", "error", "timed_out", "timeout", "incomplete", "budget_exhausted"}
_SUCCESS = {"done", "completed", "succeeded", "success"}
_TERMINAL = _FAILURES | _SUCCESS | {"stopped", "cancelled", "canceled",
                       "closed", "dropped", "exited", "stale", "superseded", "archived", "settled"}
_PASSIVE_HISTORY = _TERMINAL - _FAILURES
_ACTIVE = {"created", "queued", "starting", "sent", "running", "waiting_external", "stopping", "cancelling",
           "pausing", "pause_requested", "stop_unconfirmed"}
_ATTENTION = {"blocked", "reconciliation_required", "waiting", "waiting_human", "awaiting_approval",
              "needs_continue", "paused_limit"}
_ISSUES = {"terminal", "blocked", "attention_required", "no_progress", "read_failed", "coverage_unavailable", "control_settled"}
_FIELDS = ("runtimeKind", "resourceId", "sessionId", "teamId", "flowId")
_PAGE_SIZE = 3
_REFERENCE_PAGE_SIZE = 10
_CALLS = 7  # A management lane may use four reads, inside the shared time budget.
_BUDGET = 4.0
_MAX_ROWS = 8192
_FRESH_FOR = 60.0
_STALL_AFTER = 2 * 3600
_BLOCK_AFTER = 5 * 60
_FAIL_AFTER = 2 * 60
_WITHHELD_RETRY_SECONDS = 600
_BACKOFF_BASE_SECONDS = 60.0
_BACKOFF_MAX_SECONDS = 600.0
_READ_AUTHORITY_UNAVAILABLE = {"SCOPE_DENIED", "SUBJECT_DENIED", "SUBJECT_REVOKED", "UNKNOWN_MANAGEMENT_SUBJECT",
    "TARGET_BINDING_CHANGED", "AUTHORIZATION_CONFLICT", "ORIGINAL_MANAGEMENT_IDENTITY_UNAVAILABLE", "MANAGEMENT_IDENTITY_ROTATED",
    "RUNTIME_IDENTITY_MISMATCH"}
_SUBJECT_AUTHORITY_UNAVAILABLE = _READ_AUTHORITY_UNAVAILABLE - {"SCOPE_DENIED", "ORIGINAL_MANAGEMENT_IDENTITY_UNAVAILABLE"}


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def _sanitize_error_code(raw):
    if isinstance(raw, str):
        candidate = raw.strip()
        if _SAFE_CODE_CHARS.fullmatch(candidate):
            return candidate[:64]
    return None


def _error_code(error):
    for raw in (getattr(error, "code", None), type(error).__name__):
        code = _sanitize_error_code(raw)
        if code is not None:
            return code
    return "UNKNOWN_ERROR"


def _sanitize_revision_drift(raw) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    cleaned: dict[str, str] = {}
    for key in ("checkout", "info", "launcher"):
        value = raw.get(key)
        if not isinstance(value, str):
            return None
        stripped = re.sub(r"[^A-Za-z0-9._:/-]", "", value.strip())[:12]
        if not stripped or not _SHORT_REVISION.fullmatch(stripped):
            return None
        cleaned[key] = stripped
    return cleaned


def _accepts_allow_revision_drift(fn) -> bool:
    try:
        param = inspect.signature(fn).parameters.get("allow_revision_drift")
    except (TypeError, ValueError):
        return False
    return param is not None and param.kind in (
        inspect.Parameter.KEYWORD_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    )


def _backoff_delay(streak):
    return min(_BACKOFF_BASE_SECONDS * (2 ** min(max(streak, 1) - 1, 10)), _BACKOFF_MAX_SECONDS)


def _in_backoff(source, now):
    next_retry = source.get("nextRetryAt")
    if next_retry is None:
        return False
    last_failed = source.get("lastFailedAt")
    if last_failed is not None and now < last_failed:
        return False
    return now < next_retry and next_retry - now <= _BACKOFF_MAX_SECONDS


def is_quiet_session_terminal(event):
    """Normal stop/cancel/close of a session turn is not a failure wake."""
    return (event.get("kind") == "platform_runtime"
            and event.get("runtimeKind") == "session_turn"
            and event.get("issue") == "terminal"
            and event.get("status") in _TERMINAL
            and event.get("status") not in _FAILURES)


def _reference(project, row):
    kind, rid = row.get("kind"), row.get("resourceId")
    if kind not in KINDS or not isinstance(rid, str) or not _ID.fullmatch(rid):
        raise ValueError("runtime_watch_reference_invalid")
    ref = {"projectId": project, "runtimeKind": kind, "resourceId": rid}
    for key in ("sessionId", "teamId", "flowId"):
        value = row.get(key) or ""
        if not isinstance(value, str) or value and not _ID.fullmatch(value):
            raise ValueError("runtime_watch_reference_invalid")
        ref[key] = value
    if ((kind in {"session_turn", "session_queue"} and not ref["sessionId"])
            or (kind in {"team_run", "research_run"} and not ref["teamId"])):
        raise ValueError("runtime_watch_reference_invalid")
    if kind == "research_run" and not ref["flowId"]:
        raise ValueError("runtime_watch_reference_invalid")
    return ref


def runtime_event(row):
    """Closed, canonical event representation shared with the delivery ledger."""
    if row.get("kind") != "platform_runtime" or row.get("issue") not in _ISSUES:
        return None
    if any(not isinstance(row.get(key), str) or not _ID.fullmatch(row[key])
           for key in ("projectId", "status")) or not isinstance(row.get("episode"), str) or not _HASH.fullmatch(row["episode"]):
        return None
    try:
        ref = _reference(row["projectId"], {**row, "kind": row.get("runtimeKind")})
    except ValueError:
        return None
    event = {"kind": "platform_runtime", **ref,
             **{key: row[key] for key in ("issue", "status", "episode")}}
    return {**event, "eventId": _digest(event)}


def _management_reference(project, row):
    from core.web.services.external_management.contracts import ACTION_MODELS
    action, request = row.get("action"), row.get("requestId")
    if (action not in ACTION_MODELS or action == "team_run" or action.startswith("authorization_")
            or not isinstance(request, str) or not _REQUEST_ID.fullmatch(request)):
        raise ValueError("management_watch_reference_invalid")
    return {"projectId": project, "action": action, "requestId": request}


def management_event(row):
    """An unresolved original request, without inventing a native object."""
    if (row.get("kind") != "management_request" or type(row.get("schemaVersion")) is not int or row["schemaVersion"] != 2
            or row.get("issue") != "requires_review" or row.get("status") != "unknown"
            or not isinstance(row.get("projectId"), str) or not _ID.fullmatch(row["projectId"])
            or not isinstance(row.get("episode"), str) or not _HASH.fullmatch(row["episode"])):
        return None
    try:
        ref = _management_reference(row["projectId"], row)
    except (ValueError, TypeError):
        return None
    event = {"schemaVersion": 2, "kind": "management_request", **ref,
             **{key: row[key] for key in ("issue", "status", "episode")}}
    return {**event, "eventId": _digest(event)}


def dispatch_deletion_confirmed(dispatch, project, dispatch_id):
    # The writer persists its fence before unlinking the original record.
    # Keep patrol evidence while either proof is absent.
    from .dispatch import _read_dispatch_cleanup_marker

    try:
        record = dispatch._path(dispatch_id)
        marker_path = dispatch._root / "deleted" / record.name
        if not marker_path.is_file():
            return False
        check_path(record.parent)
        _, root = dispatch._project_read_binding(project)
        marker = _read_dispatch_cleanup_marker(marker_path, dispatch_id)
        if marker["projectId"] == project and marker["projectBinding"] == dispatch._binding(root):
            try:
                record.lstat()
            except FileNotFoundError:
                return True
    except (AttributeError, OSError, RuntimeError, ValueError):
        pass
    return False


class RuntimeWatchObserver:
    def __init__(self, dispatch, directory):
        self.dispatch = dispatch
        self._path = directory / "runtime-watch.json"
        self._lock = threading.RLock()
        self._fresh = {}
        self._dispatch_fresh = {}
        self._dispatch_failure_groups = {}
        self._cleaned_turns = {}
        self._runtime_fresh = set()
        self._runtime_denied = set()
        self._subject_denied = set()
        self._revision_drift: dict[str, dict[str, str]] = {}
        self._pass_guards = {}
        self._pending_management = None
        self.status = {"state": "unknown"}
        if self._path.exists() or self._path.is_symlink():
            check_path(self._path)
            if self._path.stat().st_size > 8 * 1024 * 1024:
                raise RuntimeError("runtime_watch_state_invalid")
            self._state = json.loads(self._path.read_text(encoding="utf-8"))
            self._validate()
            # A cached denial must not suppress the first authenticated connection
            # after an update. Keep the source unavailable until the real read.
            for source in self._state["sources"].values():
                if source.get("lastErrorCode") == "SCOPE_DENIED":
                    source.pop("lastErrorCode")
        else:
            self._state = {"schemaVersion": 1, "cursor": 0, "sources": {}, "rows": {}}
        self._persisted = None

    def _validate(self):
        state = self._state
        if (not isinstance(state, dict) or set(state) != {"schemaVersion", "cursor", "sources", "rows"}
                or state["schemaVersion"] != 1 or type(state["cursor"]) is not int or state["cursor"] < 0
                or any(not isinstance(state[key], dict) or len(state[key]) > _MAX_ROWS for key in ("sources", "rows"))):
            raise RuntimeError("runtime_watch_state_invalid")
        for category in ("sources", "rows"):
            for key, item in state[category].items():
                if not isinstance(item, dict) or not _HASH.fullmatch(key) or not isinstance(item.get("projectId"), str) or not _ID.fullmatch(item["projectId"]):
                    raise RuntimeError("runtime_watch_state_invalid")
                allowed = {"projectId", "runtimeKind", "binding", "offset", "snapshot", "failures", "failedAt", "coverage",
                           "ref", "status", "fingerprint", "changedAt", "lastSeen", "samples", "wasActive",
                           "scanSnapshot", "scanComplete", "scanFromZero", "baselineComplete", "groupedFailure",
                           "lastErrorCode", "lastFailedAt", "everAvailable", "backoffCount", "nextRetryAt", "notFound",
                           "dispatchId"}
                if set(item) - allowed or not _HASH.fullmatch(item.get("binding", "")):
                    raise RuntimeError("runtime_watch_state_invalid")
                if any(type(item[field]) is not bool for field in ("baselineComplete", "groupedFailure") if field in item):
                    raise RuntimeError("runtime_watch_state_invalid")
                for field in ("failedAt", "changedAt", "lastSeen", "lastFailedAt", "nextRetryAt"):
                    if field in item and (type(item[field]) not in (int, float) or not math.isfinite(item[field])):
                        raise RuntimeError("runtime_watch_state_invalid")
                for field in ("offset", "failures", "samples", "backoffCount", "notFound"):
                    if field in item and (type(item[field]) is not int or item[field] < 0):
                        raise RuntimeError("runtime_watch_state_invalid")
                if item.get("runtimeKind") not in (*KINDS, "commands", "management_request"):
                    raise RuntimeError("runtime_watch_state_invalid")
                for field in ("snapshot", "fingerprint", "scanSnapshot"):
                    if field in item and not _HASH.fullmatch(item[field]):
                        raise RuntimeError("runtime_watch_state_invalid")
                if "ref" in item:
                    try:
                        ref = (_management_reference(item["projectId"], item["ref"])
                               if item["runtimeKind"] == "management_request" else
                               _reference(item["projectId"], {**item["ref"], "kind": item["runtimeKind"]}))
                    except (ValueError, TypeError):
                        raise RuntimeError("runtime_watch_state_invalid") from None
                    if ref != item["ref"]:
                        raise RuntimeError("runtime_watch_state_invalid")
                if "dispatchId" in item and (category != "sources" or item["runtimeKind"] != "external_task"
                        or "ref" not in item or not isinstance(item["dispatchId"], str) or not _ID.fullmatch(item["dispatchId"])):
                    raise RuntimeError("runtime_watch_state_invalid")
                if "status" in item and (not isinstance(item["status"], str) or not _ID.fullmatch(item["status"])):
                    raise RuntimeError("runtime_watch_state_invalid")
                if "lastErrorCode" in item and (not isinstance(item["lastErrorCode"], str) or not _ERROR_CODE.fullmatch(item["lastErrorCode"])):
                    raise RuntimeError("runtime_watch_state_invalid")
                if "coverage" in item and item["coverage"] not in {"available", "partial", "unavailable", "unknown"}:
                    raise RuntimeError("runtime_watch_state_invalid")
                if "wasActive" in item and type(item["wasActive"]) is not bool:
                    raise RuntimeError("runtime_watch_state_invalid")
                if any(field in item and type(item[field]) is not bool for field in ("scanComplete", "scanFromZero", "everAvailable")):
                    raise RuntimeError("runtime_watch_state_invalid")

    def _save(self):
        encoded = json.dumps(self._state, sort_keys=True)
        if encoded != self._persisted:
            atomic_write_json(self._path, self._state, strict_replace=True)
            self._persisted = encoded

    def _binding(self, project):
        binding = self.dispatch._project_read_binding(project)
        # Registry generation is process-local. Persist only the admitted root
        # identity so an ordinary host restart cannot create a new episode.
        return _digest(str(binding[1]))

    def _guard(self, project):
        binding = self.dispatch._project_read_binding(project)
        return _digest([binding[0], str(binding[1])])

    def _authorized(self):
        projects = {}
        for project in self.dispatch.project_ids():
            if not isinstance(project, str) or not _ID.fullmatch(project):
                continue
            try:
                projects[project] = self._binding(project)
            except Exception:
                continue
        return projects

    def _prune(self, projects):
        for category in ("sources", "rows"):
            self._state[category] = {key: item for key, item in self._state[category].items()
                if projects.get(item["projectId"]) == item["binding"]
                and not (category == "rows" and item["runtimeKind"] in KINDS
                         and item.get("status") in _PASSIVE_HISTORY and not item.get("wasActive"))}
        self._fresh = {key: value for key, value in self._fresh.items()
                       if value[0]["projectId"] in projects and self.current(value[0])}
        self._runtime_fresh.intersection_update(self._fresh)
        self._dispatch_fresh = {key: value for key, value in self._dispatch_fresh.items() if key in self._fresh}
        self._dispatch_failure_groups = {key: value for key, value in self._dispatch_failure_groups.items()
                                         if key in self._fresh}
        self._revision_drift = {project: info for project, info in self._revision_drift.items() if project in projects}

    def current(self, event):
        with self._lock:
            observed = self._fresh.get(event["eventId"])
            try:
                if event["eventId"] in self._runtime_fresh and event["projectId"] in self._runtime_denied:
                    return False
                if event.get("kind") == "management_request" and event["projectId"] in self._subject_denied:
                    return False
                if event.get("kind") == "management_request" and self._observation_only(event):
                    return False
                if event.get("kind") == "platform_runtime" and self._runtime_observation_only(event):
                    return False
                if not (observed and observed[0] == event and time.monotonic() - observed[2] <= _FRESH_FOR
                        and self._guard(event["projectId"]) == observed[1]):
                    return False
                dispatch_id = self._dispatch_fresh.get(event["eventId"])
                if dispatch_id is not None:
                    group = self._dispatch_failure_groups.get(event["eventId"])
                    if group is not None and not self._same_dispatch_failure(dispatch_id, group[0]):
                        return False
                    # Recheck the original local reference at native admission.
                    # A later identity refusal must invalidate the earlier read
                    # failure without scanning the dispatch inventory or retrying.
                    row = self.dispatch._read(dispatch_id)
                    error = row.get("lastError")
                    return bool(row.get("projectId") == event["projectId"]
                                and row.get("nativeTaskId") == event["resourceId"]
                                and isinstance(error, dict) and error.get("code") != "RUNTIME_IDENTITY_MISMATCH")
                return True
            except Exception:
                return False

    def _observation_only(self, row):
        check = getattr(self.dispatch.management, "observation_only", None)
        try:
            return bool(callable(check) and check(row["projectId"], row["action"], row["requestId"]))
        except Exception:
            return True  # A vanished/corrupt local association cannot authorize a wake.

    def _runtime_observation_only(self, row):
        kind = row.get("runtimeKind", row.get("kind"))
        if kind != "team_run":
            return False
        check = getattr(self.dispatch.management, "runtime_observation_only", None)
        try:
            return bool(callable(check) and check(row["projectId"], kind, row["resourceId"],
                                                 row.get("teamId", ""), row.get("flowId", "")))
        except Exception:
            return True

    @staticmethod
    def _clear_backoff(source):
        source.pop("backoffCount", None)
        source.pop("nextRetryAt", None)

    @staticmethod
    def _record_backoff(source, code, now):
        if code == "BACKEND_UNAVAILABLE":
            streak = source.get("backoffCount", 0) + 1
            source["backoffCount"] = streak
            source["nextRetryAt"] = now + _backoff_delay(streak)
        else:
            source.pop("backoffCount", None)
            source.pop("nextRetryAt", None)

    @staticmethod
    def _mark_recovered(source):
        prev_code = source.get("lastErrorCode")
        prev_failures = source.get("failures", 0)
        source["everAvailable"] = True
        source["failures"] = 0
        source.pop("failedAt", None)
        source.pop("lastFailedAt", None)
        source.pop("lastErrorCode", None)
        source.pop("backoffCount", None)
        source.pop("nextRetryAt", None)
        if prev_code is not None or prev_failures > 0:
            _LOGGER.info(
                "runtime_watch source_recovered project=%s kind=%s previous_code=%s previous_failures=%d",
                source["projectId"],
                source["runtimeKind"],
                prev_code or "NONE",
                prev_failures,
            )

    def _deny_runtime_reads(self, project, code=None, *, now=None):
        self._runtime_denied.add(project)
        self._revision_drift.pop(project, None)
        if code in _SUBJECT_AUTHORITY_UNAVAILABLE:
            self._subject_denied.add(project)
            for event_id, observation in list(self._fresh.items()):
                if observation[0]["projectId"] == project and observation[0].get("kind") == "management_request":
                    self._fresh.pop(event_id, None)
        for event_id in list(self._runtime_fresh):
            observation = self._fresh.get(event_id)
            if observation and observation[0]["projectId"] == project:
                self._fresh.pop(event_id, None)
                self._runtime_fresh.discard(event_id)
        sanitized = _sanitize_error_code(code) if code is not None else None
        for source in self._state["sources"].values():
            if source["projectId"] == project and "ref" not in source and (
                    source["runtimeKind"] in KINDS or project in self._subject_denied and source["runtimeKind"] == "commands"):
                if source.get("coverage") == "available":
                    source["everAvailable"] = True
                prev_code = source.get("lastErrorCode")
                source.update(coverage="unavailable", failures=0)
                source.pop("failedAt", None)
                self._clear_backoff(source)
                if sanitized is not None:
                    source["lastErrorCode"] = sanitized
                    if now is not None:
                        source["lastFailedAt"] = now
                    if prev_code != sanitized:
                        _LOGGER.warning(
                            "runtime_watch source_denied project=%s kind=%s code=%s",
                            source["projectId"],
                            source["runtimeKind"],
                            sanitized,
                        )

    def _event(self, ref, issue, status, episode, binding, *, runtime_read=False):
        event = runtime_event({"kind": "platform_runtime", **ref, "issue": issue,
                               "status": status, "episode": _digest(episode)})
        if event is None:
            raise ValueError("runtime_watch_event_invalid")
        self._fresh[event["eventId"]] = event, self._pass_guards[ref["projectId"]], time.monotonic()
        if runtime_read:
            self._runtime_fresh.add(event["eventId"])
        return event

    def _observe(self, project, row, binding, now, *, baseline=False):
        return self._observe_page(project, [row], binding, now, baseline=baseline)

    def _observe_page(self, project, rows, binding, now, *, baseline=False):
        # Validate the whole page before advancing any episode or its grace period.
        pending, seen = [], set()
        for row in rows:
            ref = _reference(project, row)
            key = _digest(ref)
            if key in seen:
                raise ValueError("runtime_watch_page_invalid")
            seen.add(key)
            if self._runtime_observation_only(ref) or (key, binding) in self._cleaned_turns:
                continue
            status, revision = row.get("status"), row.get("revision")
            if (not isinstance(status, str) or not _ID.fullmatch(status)
                    or not isinstance(revision, str) or not 1 <= len(revision) <= 160):
                raise ValueError("runtime_watch_metadata_invalid")
            progress = row.get("progressFingerprint")
            if progress is not None and (not isinstance(progress, str) or not _HASH.fullmatch(progress)):
                raise ValueError("runtime_watch_progress_invalid")
            if status in _PASSIVE_HISTORY and key not in self._state["rows"]:
                continue
            pending.append((key, ref, status, progress))
        new_rows = sum(key not in self._state["rows"] for key, *_ in pending)
        if len(self._state["rows"]) + new_rows > _MAX_ROWS:
            raise ValueError("runtime_watch_capacity")
        events = []
        for key, ref, status, progress in pending:
            events.extend(self._record_observation(key, ref, status, progress, binding, now, baseline=baseline))
        return events

    def _record_observation(self, key, ref, status, progress, binding, now, *, baseline=False):
        project = ref["projectId"]
        # Control CAS versions and updatedAt can change on every heartbeat.
        # Without owner progress evidence only a status transition is progress.
        fingerprint = _digest([status, progress])
        previous = self._state["rows"].get(key)
        changed = previous is None or previous["fingerprint"] != fingerprint
        for event_id, observation in list(self._fresh.items()):
            if all(observation[0].get(field) == ref.get(field) for field in ("projectId", *_FIELDS)):
                self._fresh.pop(event_id, None)
        terminal_unchanged = bool(previous and not changed and status in _TERMINAL)
        item = {"projectId": project, "runtimeKind": ref["runtimeKind"], "binding": binding,
                "ref": ref, "status": status, "fingerprint": fingerprint,
                "changedAt": now if changed and not terminal_unchanged else previous["changedAt"], "lastSeen": now,
                "samples": 1 if changed else previous["samples"] + 1,
                "wasActive": status in _ACTIVE or bool(previous and previous["wasActive"])}
        # During the first inventory, report one example per session failure
        # status. A later transition (even on that same turn) always stands alone.
        if ref["runtimeKind"] == "session_turn" and status in _FAILURES:
            if previous is None and baseline:
                item["groupedFailure"] = any(
                    other.get("projectId") == project and other.get("runtimeKind") == "session_turn"
                    and other.get("status") == status and other.get("groupedFailure") is False
                    for other in self._state["rows"].values())
            elif not changed and "groupedFailure" in previous:
                item["groupedFailure"] = previous["groupedFailure"]
        self._state["rows"][key] = item
        # A successful session turn is a sample, not a second completion
        # notice. Dispatch receipts and conversation subscriptions own delivery.
        # Normal stop/cancel/close of a session turn (user stop, queue or
        # session cleanup) is not an incident either; only real failures wake.
        if ref["runtimeKind"] == "session_turn" and status in _TERMINAL and status not in _FAILURES:
            return []
        if item.get("groupedFailure"):
            return []
        issue = None
        if status in _FAILURES or status in _TERMINAL and item["wasActive"]:
            issue = "terminal"
        elif status in _ATTENTION and item["samples"] >= 2 and now - item["changedAt"] >= _BLOCK_AFTER:
            issue = "attention_required"
        elif status in _ACTIVE and item["samples"] >= 3 and now - item["changedAt"] >= _STALL_AFTER:
            issue = "no_progress"
        return [] if issue is None else [self._event(ref, issue, status, [key, issue, item["changedAt"]], binding, runtime_read=True)]

    def grouped_session_failures(self, event):
        if event.get("runtimeKind") != "session_turn" or event.get("issue") != "terminal":
            return 0
        with self._lock:
            ref = _reference(event["projectId"], {**event, "kind": "session_turn"})
            sample = self._state["rows"].get(_digest(ref), {})
            if sample.get("groupedFailure") is not False or not self.current(event):
                return 0
            return sum(1 for row in self._state["rows"].copy().values()
                       if row.get("groupedFailure") and row["projectId"] == event["projectId"]
                       and row["status"] == event["status"] and row["binding"] == sample["binding"])

    def forget_cleaned_session_turn(self, project, session, turn, *, project_binding):
        ref = _reference(project, {"kind": "session_turn", "sessionId": session, "resourceId": turn})
        key = _digest(ref)
        with self._lock:
            binding = _digest(str(project_binding))
            if self._binding(project) != binding:
                return False
            item = self._state["rows"].get(key)
            # Also invalidate an in-flight list response taken before cleanup.
            self._cleaned_turns[(key, binding)] = None
            if len(self._cleaned_turns) > _MAX_ROWS:
                self._cleaned_turns.pop(next(iter(self._cleaned_turns)))
            if item is not None and item["binding"] == binding:
                self._state["rows"].pop(key)
                self._save()
            for event_id, (event, _, _) in list(self._fresh.items()):
                if all(event.get(field) == value for field, value in ref.items()):
                    self._fresh.pop(event_id)
                    self._runtime_fresh.discard(event_id)
            return True

    def dispatch_failure_members(self, event):
        with self._lock:
            if not self.current(event):
                return ()
            _, members = self._dispatch_failure_groups.get(event["eventId"], (None, ()))
            return tuple((candidate["resourceId"], dispatch_id) for candidate, dispatch_id, status
                         in members
                         if self.current(candidate) and self._same_dispatch_failure(dispatch_id, status))

    def _same_dispatch_failure(self, dispatch_id, status):
        try:
            row = self.dispatch._read(dispatch_id)
            return (row.get("lastError", {}).get("code") == "BACKEND_UNAVAILABLE"
                    and row.get("receipt", {}).get("status") == status)
        except Exception:
            return False

    def _failure(self, source, now, *, coverage=False, error_code=None):
        prev_failures = source.get("failures", 0)
        prev_code = source.get("lastErrorCode")
        source["failures"] = prev_failures + 1
        source.setdefault("failedAt", now)
        source["lastFailedAt"] = now
        code = _sanitize_error_code(error_code) if error_code is not None else None
        if code is None:
            code = "COVERAGE_UNAVAILABLE" if coverage else "READ_FAILED"
        source["lastErrorCode"] = code
        if prev_failures == 0 or prev_code != code:
            backoff_s = int(max(0.0, source["nextRetryAt"] - now)) if "nextRetryAt" in source else 0
            _LOGGER.warning(
                "runtime_watch source_failed project=%s kind=%s code=%s failures=%d backoff_s=%d",
                source["projectId"],
                source["runtimeKind"],
                code,
                source["failures"],
                backoff_s,
            )
        if source["failures"] < 3 or now - source["failedAt"] < _FAIL_AFTER:
            return []
        if "ref" not in source:
            # Inventory coverage is a service condition, not a task receipt.
            # Project registrations can outlive their running workbenches;
            # keep coverage partial without inventing a paid model task.
            return []
        ref = source["ref"]
        issue = "coverage_unavailable" if coverage else "read_failed"
        return [self._event(ref, issue, "unavailable", [source["projectId"], source["runtimeKind"], issue,
                                                     ref["resourceId"], source["failedAt"]], source["binding"])]

    def _dispatch_errors(self, rows, projects, now):
        """A stale receipt with lastError cannot masquerade as a fresh terminal."""
        events, groups = [], {}
        deleted = {(source["projectId"], source["dispatchId"])
                   for source in self._state["sources"].values()
                   if "dispatchId" in source
                   and dispatch_deletion_confirmed(self.dispatch, source["projectId"], source["dispatchId"])}
        for key, source in list(self._state["sources"].items()):
            if (source["projectId"], source.get("dispatchId")) in deleted:
                self._state["sources"].pop(key)
        for event_id, dispatch_id in list(self._dispatch_fresh.items()):
            observed = self._fresh.get(event_id)
            if observed is not None and (observed[0]["projectId"], dispatch_id) in deleted:
                self._fresh.pop(event_id, None)
                self._dispatch_fresh.pop(event_id, None)
        for row in rows[:_MAX_ROWS]:
            if not isinstance(row, dict) or row.get("projectId") not in projects or row.get("stateInvalid"):
                continue
            project, task, dispatch_id = row["projectId"], row.get("nativeTaskId"), row.get("dispatchId")
            if (not isinstance(task, str) or not _ID.fullmatch(task)
                    or not isinstance(dispatch_id, str) or not _ID.fullmatch(dispatch_id)):
                continue
            if (project, dispatch_id) in deleted:
                continue
            key = _digest([project, "dispatch_read", task])
            identity_unavailable = (isinstance(row.get("lastError"), dict)
                                    and row["lastError"].get("code") == "RUNTIME_IDENTITY_MISMATCH")
            if row.get("lastError") is None or identity_unavailable:
                previous = self._state["sources"].pop(key, None)
                if (not identity_unavailable and previous is not None
                        and (previous.get("lastErrorCode") is not None or previous.get("failures", 0) > 0)):
                    _LOGGER.info(
                        "runtime_watch source_recovered project=%s kind=%s previous_code=%s previous_failures=%d",
                        previous["projectId"],
                        previous["runtimeKind"],
                        previous.get("lastErrorCode") or "NONE",
                        previous.get("failures", 0),
                    )
                for event_id, observation in list(self._fresh.items()):
                    if (observation[0]["projectId"] == project and observation[0].get("resourceId") == task
                            and observation[0]["issue"] == "read_failed"):
                        self._fresh.pop(event_id, None)
                        self._dispatch_fresh.pop(event_id, None)
                continue
            if not isinstance(row["lastError"], dict):
                continue
            if key not in self._state["sources"] and len(self._state["sources"]) >= _MAX_ROWS:
                continue
            source = self._state["sources"].setdefault(key, {"projectId": project, "runtimeKind": "external_task",
                "binding": projects[project], "ref": _reference(project, {"kind": "external_task", "resourceId": task}),
                "offset": 0, "coverage": "unknown", "failures": 0})
            source["dispatchId"] = dispatch_id
            code = _sanitize_error_code(row["lastError"].get("code")) or "DISPATCH_READ_FAILED"
            failures = self._failure(source, now, error_code=code)
            for event in failures:
                self._dispatch_fresh[event["eventId"]] = dispatch_id
                self._dispatch_failure_groups.pop(event["eventId"], None)
            receipt = row.get("receipt")
            status = receipt.get("status") if isinstance(receipt, dict) else None
            if code == "BACKEND_UNAVAILABLE" and isinstance(status, str) and status in _ACTIVE | _TERMINAL | _ATTENTION:
                groups.setdefault((project, status), []).extend(
                    (event, dispatch_id, status, source["failedAt"]) for event in failures)
            else:
                events.extend(failures)
        for candidates in groups.values():
            members = sorted((candidate for candidate in candidates
                              if self.current(candidate[0]) and self._same_dispatch_failure(candidate[1], candidate[2])),
                             key=lambda candidate: (candidate[3], candidate[1]))
            if not members:
                continue
            representative = members[0][0]
            self._dispatch_failure_groups[representative["eventId"]] = (members[0][2], tuple(
                (event, dispatch_id, status) for event, dispatch_id, status, _ in members[1:]))
            events.append(representative)
        return events

    async def _runtime_read(self, project, operation, **parameters):
        reader = self.dispatch.management.runtime
        if _accepts_allow_revision_drift(reader):
            return await reader(project, operation, allow_revision_drift=True, **parameters)
        return await reader(project, operation, **parameters)

    def _sync_revision_drift(self, project):
        getter = getattr(self.dispatch.management, "runtime_revision_drift", None)
        if not callable(getter):
            return
        try:
            raw = getter(project)
        except Exception:
            return
        sanitized = _sanitize_revision_drift(raw)
        previous = self._revision_drift.get(project)
        if sanitized is not None:
            self._revision_drift[project] = sanitized
            if previous != sanitized:
                _LOGGER.warning(
                    "runtime_watch backend_code_lagging project=%s checkout=%s info=%s launcher=%s",
                    project,
                    sanitized["checkout"],
                    sanitized["info"],
                    sanitized["launcher"],
                )
        elif previous is not None:
            self._revision_drift.pop(project, None)
            _LOGGER.info("runtime_watch backend_code_current project=%s", project)

    async def _page(self, project, kind, source, now):
        query = {"kind": kind, "state": "all", "offset": source.get("offset", 0), "limit": _PAGE_SIZE}
        if query["offset"] and source.get("snapshot"):
            query["expected_snapshot"] = source["snapshot"]
        page = await self._runtime_read(project, "list", **query)
        if self._guard(project) != self._pass_guards[project]:
            raise ValueError("runtime_watch_binding_changed")
        if (not isinstance(page, dict) or page.get("projectId") != project or page.get("offset") != query["offset"]
                or type(page.get("total")) is not int or page["total"] < query["offset"]
                or not isinstance(page.get("operations"), list) or len(page["operations"]) > _PAGE_SIZE
                or not isinstance(page.get("snapshot"), str) or not _HASH.fullmatch(page["snapshot"])):
            raise ValueError("runtime_watch_page_invalid")
        coverage = page.get("coverage")
        if (not isinstance(coverage, list) or len(coverage) != 1 or not isinstance(coverage[0], dict)
                or coverage[0].get("source") != kind or coverage[0].get("state") not in {"available", "partial", "unavailable"}
                or type(coverage[0].get("complete")) is not bool
                or coverage[0]["complete"] != (coverage[0]["state"] == "available")
                or page.get("complete") is not coverage[0]["complete"]):
            raise ValueError("runtime_watch_coverage_invalid")
        end, following = query["offset"] + len(page["operations"]), page.get("nextOffset")
        if (following is not None and (type(following) is not int or following != end or not query["offset"] < following < page["total"])
                or following is None and end != page["total"] or end > page["total"]):
            raise ValueError("runtime_watch_page_invalid")
        if query["offset"] and source.get("snapshot") and page["snapshot"] != source["snapshot"]:
            raise ValueError("runtime_watch_snapshot_changed")
        if any(not isinstance(row, dict) or row.get("kind") != kind for row in page["operations"]):
            raise ValueError("runtime_watch_page_invalid")
        with self._lock:
            events = self._observe_page(project, page["operations"], source["binding"], now,
                                        baseline=not source.get("baselineComplete") and page["complete"])
        source["offset"], source["snapshot"] = following or 0, page["snapshot"]
        if query["offset"] == 0:
            source["scanFromZero"], source["scanSnapshot"] = True, page["snapshot"]
        elif not query.get("expected_snapshot"):
            source["scanFromZero"] = False
        source["scanComplete"] = (following is None and source.get("scanFromZero") is True
                                   and source.get("scanSnapshot") == page["snapshot"])
        if source["scanComplete"] and page["complete"]:
            source["baselineComplete"] = True
        if source.get("coverage") == "available":
            source["everAvailable"] = True
        self._clear_backoff(source)
        source["coverage"] = coverage[0]["state"]
        source["lastSeen"] = now
        self._sync_revision_drift(project)
        if coverage[0]["complete"] is True and coverage[0]["state"] == "available" and page.get("complete") is True:
            self._mark_recovered(source)
            for event_id, observation in list(self._fresh.items()):
                if (observation[0]["projectId"] == project and observation[0].get("runtimeKind") == kind
                        and observation[0].get("resourceId") == "source-coverage"
                        and observation[0]["issue"] in {"read_failed", "coverage_unavailable"}):
                    self._fresh.pop(event_id, None)
        else:
            cov_code = "COVERAGE_" + coverage[0]["state"].upper()
            events.extend(self._failure(source, now, coverage=True, error_code=cov_code))
        return events

    def _clear_management_event(self, ref):
        for event_id, observation in list(self._fresh.items()):
            if observation[0].get("kind") == "management_request" and all(
                    observation[0].get(field) == value for field, value in ref.items()):
                self._fresh.pop(event_id, None)

    def _management_issue(self, item):
        # One unresolved episode covers both missing proof and sustained read
        # failure. Changing read availability must not generate repeated wakes.
        event = management_event({"schemaVersion": 2, "kind": "management_request", **item["ref"],
            "issue": "requires_review", "status": "unknown", "episode": _digest([item["ref"], item["changedAt"]])})
        self._fresh[event["eventId"]] = event, self._pass_guards[item["projectId"]], time.monotonic()
        return [event]

    def _management_failure(self, item, now):
        item["failures"] = item.get("failures", 0) + 1
        item.setdefault("failedAt", now)
        item["lastSeen"] = now
        if item.get("status") != "requires_review" and (item["failures"] < 3 or now - item["failedAt"] < _FAIL_AFTER):
            return []
        item["status"] = "requires_review"
        return self._management_issue(item)

    async def _request_receipt(self, project, ref):
        receipt = await self.dispatch.management.receipt(project, action=ref["action"], request_id=ref["requestId"])
        if (self._guard(project) != self._pass_guards[project] or not isinstance(receipt, dict)
                or any(receipt.get(key) != value for key, value in ref.items())
                or receipt.get("status") not in {"completed", "unknown"}
                or receipt.get("verified") is not (receipt["status"] == "completed")):
            raise ValueError("management_watch_receipt_invalid")
        return receipt

    async def _request(self, project, ref, item, now):
        receipt = await self._request_receipt(project, ref)
        if receipt["status"] == "unknown":
            from core.web.services.external_management.reconciliation_contracts import ReconciliationResponse
            result = await self.dispatch.management.reconciliation(project, action=ref["action"], request_id=ref["requestId"])
            if (self._guard(project) != self._pass_guards[project] or not isinstance(result, dict)
                    or any(result.get(key) != value for key, value in ref.items())):
                raise ValueError("management_watch_reconciliation_invalid")
            proof = ReconciliationResponse.model_validate({key: value for key, value in result.items() if key != "projectId"})
            if proof.state == "requires_review":
                item["status"], item["lastSeen"], item["failures"] = "requires_review", now, 0
                item.pop("failedAt", None)
                return self._management_issue(item)
            if proof.state == "unavailable":
                return self._management_failure(item, now)
            # Reconciliation metadata is no business result. Read the original
            # authoritative receipt again, including any runtime control target.
            receipt = await self._request_receipt(project, ref)
            if receipt["status"] != "completed":
                return self._management_failure(item, now)
        events = (await self._control_target(project, ref["requestId"], receipt, item, now)
                  if ref["action"] == "runtime_command" else [])
        self._clear_management_event(ref)
        item["status"], item["lastSeen"], item["failures"] = "confirmed", now, 0
        item.pop("failedAt", None)
        item.pop("notFound", None)
        return events

    async def _control_target(self, project, request_id, receipt, item, now):
        """A native command ACK is never the actual target's settlement."""
        result = receipt.get("operation")
        if not isinstance(result, dict) or not isinstance(result.get("operation"), dict):
            raise ValueError("runtime_watch_command_unconfirmed")
        ref = _reference(project, result["operation"])
        command = result.get("command")
        if command not in {"stop", "pause", "resume", "confirm", "retry"}:
            raise ValueError("runtime_watch_command_unconfirmed")
        # Queue withdrawal is an atomic deletion with an exact native ACK.
        # Its disappearance on a later read is not additional completion proof.
        if ref["runtimeKind"] == "session_queue":
            if (command != "stop" or result.get("accepted") is not True
                    or result.get("revisionCheck") != "native_cas" or result.get("stopRequested") is not False
                    or result["operation"].get("status") != "cancelled"):
                raise ValueError("runtime_watch_command_unconfirmed")
            return [self._event(ref, "control_settled", "cancelled", [request_id, command], item["binding"])]
        refs = {key: ref[field] for key, field in (("session_id", "sessionId"), ("team_id", "teamId"), ("flow_id", "flowId"))
                if ref[field] and (ref["runtimeKind"] in {"team_run", "research_run"} and field in {"teamId", "flowId"}
                                  or ref["runtimeKind"] in {"session_turn", "session_queue"} and field == "sessionId")}
        try:
            detail = await self._runtime_read(project, "get", kind=ref["runtimeKind"], resource_id=ref["resourceId"], **refs)
        except Exception as error:
            if getattr(error, "code", None) in _READ_AUTHORITY_UNAVAILABLE:
                self._deny_runtime_reads(project, error.code, now=now)
            raise
        if (not isinstance(detail, dict) or detail.get("projectId") != project or not isinstance(detail.get("operation"), dict)
                or _reference(project, detail["operation"]) != ref or self._guard(project) != self._pass_guards[project]):
            raise ValueError("runtime_watch_command_target_changed")
        self._sync_revision_drift(project)
        events = self._observe(project, detail["operation"], item["binding"], now)
        status = detail["operation"].get("status")
        settled = (status in _TERMINAL if command == "stop" else status == "paused" if command == "pause"
                   else status in {"running", "queued"} if command == "resume" else False)
        if settled:
            events.append(self._event(ref, "control_settled", status, [request_id, command], item["binding"], runtime_read=True))
        return events

    async def _commands(self, project, source, now):
        """Fairly inspect recorded refs; never invoke or replay a mutation."""
        from core.web.services.external_management.contracts import ACTION_MODELS
        offset = source.get("offset", 0)
        page = self.dispatch.management.list_requests(project_id=project, action="", offset=offset, limit=_REFERENCE_PAGE_SIZE)
        if (self._guard(project) != self._pass_guards[project] or not isinstance(page, dict)
                or page.get("offset") != offset or not isinstance(page.get("requests"), list)
                or len(page["requests"]) > _REFERENCE_PAGE_SIZE or type(page.get("total")) is not int or page["total"] < offset):
            source["offset"] = 0
            raise ValueError("runtime_watch_commands_invalid")
        end, following = offset + len(page["requests"]), page.get("nextOffset")
        if following is not None and (type(following) is not int or following != end or not offset < following < page["total"]):
            raise ValueError("runtime_watch_commands_invalid")
        if following is None and end != page["total"]:
            raise ValueError("runtime_watch_commands_invalid")
        # Advance before any target read: one unreadable request cannot keep
        # later references out of the lane, including across host restarts.
        source["offset"] = following or 0
        events, denied, denied_code = [], False, None
        for index, row in enumerate(page["requests"], start=offset + 1):
            if (not isinstance(row, dict) or set(row) != {"projectId", "action", "requestId"}
                    or row.get("projectId") != project or row.get("action") not in ACTION_MODELS
                    or not isinstance(row.get("requestId"), str) or not _REQUEST_ID.fullmatch(row["requestId"])):
                raise ValueError("runtime_watch_commands_invalid")
            if row["action"] == "team_run" or row["action"].startswith("authorization_"):
                continue
            if self._observation_only(row):
                continue
            ref = _management_reference(project, row)
            key = _digest(["management_request", ref])
            if key not in self._state["rows"] and len(self._state["rows"]) >= _MAX_ROWS:
                raise ValueError("runtime_watch_capacity")
            item = self._state["rows"].setdefault(key, {"projectId": project, "runtimeKind": "management_request",
                "binding": source["binding"], "ref": ref, "status": "observing", "changedAt": now, "failures": 0})
            if item["status"] == "unrecoverable" or item["status"] == "confirmed" and ref["action"] != "runtime_command":
                continue
            if item["status"] == "withheld" and 0 < item.get("nextRetryAt", 0) - now <= _WITHHELD_RETRY_SECONDS:
                continue
            # Skip settled references locally, but keep the one-target I/O budget.
            source["offset"] = index if index < page["total"] else 0
            self._pending_management = item
            try:
                events.extend(await self._request(project, ref, item, now))
            except Exception as error:
                code = _error_code(error)
                if code == "BACKEND_UNAVAILABLE":
                    # One offline backend is not a separate failed business
                    # outcome for each request. Keep every original reference.
                    source.update(coverage="unavailable", lastErrorCode=code, lastFailedAt=now)
                    self._record_backoff(source, code, now)
                    self._clear_management_event(ref)
                    self._pending_management = None
                    return []
                if code == "REQUEST_UNAVAILABLE":
                    # The current identity definitively has no such original
                    # record. Three observations settle it as unrecoverable
                    # history; this is never a service failure or a wake.
                    # Stale failure counts must not survive the observation,
                    # or a later budget cancel could still reach a paid wake.
                    item["notFound"] = item.get("notFound", 0) + 1
                    item.update(failures=0, lastSeen=now)
                    item.pop("failedAt", None)
                    self._clear_management_event(ref)
                    if item["notFound"] >= 3:
                        item["status"] = "unrecoverable"
                elif code in _READ_AUTHORITY_UNAVAILABLE:
                    if code == "SCOPE_DENIED":
                        # A scope this identity lacks withholds the single row,
                        # not the whole lane; recheck in ten minutes so a later
                        # scope upgrade re-evaluates it.
                        item.update(status="withheld", failures=0, lastSeen=now,
                                    nextRetryAt=now + _WITHHELD_RETRY_SECONDS)
                        item.pop("failedAt", None)
                        self._clear_management_event(ref)
                    else:
                        denied = True
                        denied_code = code
                        self._clear_management_event(ref)
                        item.update(status="unavailable", failures=0, lastSeen=now)
                        item.pop("failedAt", None)
                else:
                    events.extend(self._management_failure(item, now))
            self._pending_management = None
            break
        if source.get("coverage") == "available":
            source["everAvailable"] = True
        self._clear_backoff(source)
        source["coverage"] = "available" if not denied and page.get("status", "ok") == "ok" else "partial"
        source["lastSeen"] = now
        if source["coverage"] == "available":
            self._mark_recovered(source)
        else:
            source.pop("failedAt", None)
            source["failures"] = 0
            if denied and denied_code is not None:
                prev_code = source.get("lastErrorCode")
                source["lastErrorCode"] = denied_code
                source["lastFailedAt"] = now
                if prev_code != denied_code:
                    _LOGGER.warning(
                        "runtime_watch source_denied project=%s kind=%s code=%s",
                        source["projectId"],
                        source["runtimeKind"],
                        denied_code,
                    )
            else:
                # A partial directory without an identity denial is a service
                # condition; replace any stale denial code so it cannot outlive
                # its cause.
                prev_code = source.get("lastErrorCode")
                source["lastErrorCode"] = "DIRECTORY_PARTIAL"
                source["lastFailedAt"] = now
                if prev_code != "DIRECTORY_PARTIAL":
                    _LOGGER.warning(
                        "runtime_watch source_partial project=%s kind=%s code=DIRECTORY_PARTIAL",
                        source["projectId"],
                        source["runtimeKind"],
                    )
        return events

    async def refresh(self, *, now=None, dispatch_rows=()):
        observed = time.time() if now is None else float(now)
        if not callable(getattr(getattr(self.dispatch, "management", None), "runtime", None)) or not callable(getattr(self.dispatch, "project_ids", None)):
            self.status = {"state": "unavailable"}
            return []
        projects = self._authorized()
        self._runtime_denied.clear()
        self._subject_denied.clear()
        self._pass_guards = {}
        for project in list(projects):
            try:
                self._pass_guards[project] = self._guard(project)
            except Exception:
                projects.pop(project)
        with self._lock:
            self._prune(projects)
            # Native admission must never see a dispatch event before its
            # original reference is attached, including stale refresh snapshots.
            events = self._dispatch_errors(list(dispatch_rows), projects, observed)
        lanes = [(project, kind) for project in sorted(projects) for kind in (*KINDS, "commands")]
        if not lanes:
            self._revision_drift.clear()
            self._save()
            self.status = {"state": "ready", "authorizedProjects": 0, "backendCodeLagging": False,
                           "unrecoverableRequests": 0, "withheldRequests": 0}
            return []
        start = self._state["cursor"] % len(lanes)
        ordered = lanes[start:] + lanes[:start]
        due = []
        for idx, (project, kind) in enumerate(ordered):
            existing = self._state["sources"].get(_digest([project, kind]))
            if existing is not None and _in_backoff(existing, observed):
                continue
            due.append((idx + 1, project, kind))
            if len(due) >= _CALLS:
                break
        cursor_advance = 0
        source = None
        checked = set()
        with anyio.move_on_after(_BUDGET) as budget:
            for step_after, project, kind in due:
                cursor_advance = step_after
                self._pending_management = None
                if kind != "commands" and project in self._runtime_denied:
                    continue
                source_key = _digest([project, kind])
                source = self._state["sources"].setdefault(source_key, {"projectId": project, "runtimeKind": kind,
                    "binding": projects[project], "offset": 0, "failures": 0, "coverage": "unknown"})
                try:
                    if kind != "commands" and project not in checked:
                        checked.add(project)
                        probe = getattr(self.dispatch, "_authorize_receipt_observation", None)
                        if source.get("lastErrorCode") == "SCOPE_DENIED" and callable(probe):
                            # Only a proven missing scope can suppress a normal HTTP read.
                            try:
                                await anyio.to_thread.run_sync(probe, project, "operations:read")
                            except Exception as error:
                                if getattr(error, "code", None) == "SCOPE_DENIED":
                                    raise
                    events.extend(await (self._commands(project, source, observed) if kind == "commands"
                                         else self._page(project, kind, source, observed)))
                except Exception as error:
                    code = _error_code(error)
                    if source.get("coverage") == "available":
                        source["everAvailable"] = True
                    source.pop("snapshot", None)
                    source["coverage"] = "unknown"
                    source["scanFromZero"], source["scanComplete"] = False, False
                    # A moving snapshot is ordinary progress, not a failing source.
                    if getattr(error, "code", None) in _READ_AUTHORITY_UNAVAILABLE:
                        for denied_kind in KINDS:
                            self._state["sources"].setdefault(_digest([project, denied_kind]), {
                                "projectId": project, "runtimeKind": denied_kind, "binding": projects[project], "offset": 0})
                        self._deny_runtime_reads(project, error.code, now=observed)
                    elif getattr(error, "code", None) != "RUNTIME_SNAPSHOT_CHANGED":
                        if kind != "commands":
                            source["offset"] = 0
                        self._record_backoff(source, code, observed)
                        events.extend(self._failure(source, observed, error_code=code))
                    else:
                        self._clear_backoff(source)
        if budget.cancel_called and source is not None:
            if source.get("coverage") == "available":
                source["everAvailable"] = True
            source["coverage"] = "unknown"
            source["scanFromZero"], source["scanComplete"] = False, False
            self._clear_backoff(source)
            events.extend(self._failure(source, observed, error_code="WATCH_BUDGET_EXCEEDED"))
            if self._pending_management is not None:
                events.extend(self._management_failure(self._pending_management, observed))
        self._pending_management = None
        self._state["cursor"] += cursor_advance
        with self._lock:
            current = self._authorized()
            self._prune(current)
            events = [event for event in events if current.get(event["projectId"]) == projects[event["projectId"]]
                      and self.current(event)]
            self._save()
            sources = [item for item in self._state["sources"].values() if item["runtimeKind"] != "commands" and "ref" not in item]
            complete = len(sources) == len(current) * len(KINDS) and all(
                item["coverage"] == "available" and item.get("scanComplete") is True
                and observed - item.get("lastSeen", 0) <= _FRESH_FOR for item in sources)
            management_sources = [item for item in self._state["sources"].values() if item["runtimeKind"] == "commands"]
            complete = complete and len(management_sources) == len(current) and all(
                item["coverage"] == "available" and observed - item.get("lastSeen", 0) <= _FRESH_FOR
                for item in management_sources)
            revision_drift = {
                project: dict(info)
                for project, info in sorted(self._revision_drift.items())
                if project in current
            }
            settled = [item for item in self._state["rows"].values()
                       if item.get("runtimeKind") == "management_request" and item["projectId"] in current]
            self.status = {
                "state": "ready" if complete else "partial",
                "authorizedProjects": len(current),
                "sourcesObserved": len(sources),
                "sourcesExpected": len(current) * len(KINDS),
                "unavailableProjects": len({item["projectId"] for item in sources
                                            if item.get("lastErrorCode") == "BACKEND_UNAVAILABLE"
                                            and item.get("coverage") != "available"}),
                "groupedSessionFailures": sum(1 for item in self._state["rows"].values()
                                              if item.get("groupedFailure") and item["projectId"] not in self._runtime_denied),
                "backendCodeLagging": bool(revision_drift),
                "unrecoverableRequests": sum(1 for item in settled if item.get("status") == "unrecoverable"),
                "withheldRequests": sum(1 for item in settled if item.get("status") == "withheld"),
                **({"revisionDrift": revision_drift} if revision_drift else {}),
            }
        return events
