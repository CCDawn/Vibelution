"""Bounded, on-demand model-configuration steward rounds.

This module owns the assistant-facing orchestration around the W3 steward
service and W4 Agent binding repair service:

* one in-process/atomic state store for the latest safe report;
* one serialized round runner invoked only when the personal assistant
  explicitly calls the governed check action;
* read-only status projection of the latest report.

There is no background timer, config watcher or call-failure auto-recheck.
Reports and persisted state never contain credentials, Authorization headers,
full URLs, response bodies or full configuration documents.
"""

from __future__ import annotations

import importlib
import inspect
import json
import os
import re
import secrets
import tempfile
import threading
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from core.infrastructure.file_lock import cross_process_file_lock


MODEL_STEWARD_ROUND_BUDGET = 20
MODEL_STEWARD_MAX_PROVIDER_IDS = 16
MODEL_STEWARD_MAX_PROBES_PER_MODEL = 3
MODEL_STEWARD_SUCCESS_CACHE_SECONDS = 6 * 60 * 60
MODEL_STEWARD_FAILURE_BACKOFF_SECONDS = (15 * 60, 60 * 60, 6 * 60 * 60)

_STATE_SCHEMA_VERSION = 1
_STATE_DIR_NAME = "assistant_runtime"
_STATE_SUBDIR_NAME = "model_steward"
_STATE_FILENAME = "status.json"

MAX_PROVIDERS = 32
MAX_MODELS = 40
MAX_CHANGES = 20
MAX_BINDING_CHANGES = 20
MAX_PROPOSALS = 10
MAX_UNRESOLVED = 20
MAX_DEFERRED = 20
MAX_WARNINGS = 10
MAX_ROLLBACK = 20
MAX_BINDING_CHECKS = 20
MAX_STRING_CHARS = 500
_MAX_DEPTH = 10
_MAX_DICT_ITEMS = 40

_ROUND_LOCK = threading.Lock()

_SAFE_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_URL_RE = re.compile(r"(?i)\b(?:https?|wss?|socks5?)://[^\s'\"<>]+")
_AUTH_HEADER_RE = re.compile(
    r"(?i)\bauthorization\b\s*[:=]\s*(?:bearer\s+|basic\s+)?[^\s,;'\"<>]+(?:\s+[^\s,;'\"<>]+)?"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{4,}")
_KNOWN_SECRET_RE = re.compile(
    r"(?i)\b(?:sk|pk|rk)-[A-Za-z0-9_-]{6,}\b"
    r"|\b(?:gh[pousr]_[A-Za-z0-9]{10,}|xox[baprs]-[A-Za-z0-9-]{8,})\b"
    r"|\bpending-secret:[A-Za-z0-9_-]+\b"
)
_SECRET_PAIR_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
    r"secret|password|token|authorization)\s*[:=]\s*[^\s,;'\"<>]+"
)
_PATH_RE = re.compile(
    r"(?i)(?:[A-Za-z]:\\[^\s'\"<>]+|/(?:home|users|tmp|var|etc|opt|private|mnt|root)/[^\s'\"<>]+)"
)

_DROP_KEYS = frozenset({
    "authorization",
    "headers",
    "requestheaders",
    "responseheaders",
    "cookie",
    "cookies",
    "setcookie",
    "apikey",
    "token",
    "accesstoken",
    "refreshtoken",
    "idtoken",
    "secret",
    "clientsecret",
    "password",
    "passwd",
    "credential",
    "credentials",
    "credentialref",
    "baseurl",
    "url",
    "endpoint",
    "requestbody",
    "responsebody",
    "rawbody",
    "body",
    "rawresponse",
    "response",
    "rawrequest",
    "request",
    "prompt",
    "systemprompt",
    "messages",
    "rawerror",
    "rawconfig",
    "fullconfig",
    "providerconfig",
    "config",
})

_LIMIT_BY_KEY = {
    "providers": MAX_PROVIDERS,
    "models": MAX_MODELS,
    "changes": MAX_CHANGES,
    "changed": MAX_BINDING_CHANGES,
    "bindingChanges": MAX_BINDING_CHANGES,
    "proposals": MAX_PROPOSALS,
    "unresolved": MAX_UNRESOLVED,
    "deferred": MAX_DEFERRED,
    "warnings": MAX_WARNINGS,
    "rollback": MAX_ROLLBACK,
    "bindingChecks": MAX_BINDING_CHECKS,
    "plannedChanges": MAX_CHANGES,
    "candidateChecks": MAX_CHANGES,
    "audit": MAX_CHANGES,
    "unverifiedPreserved": MAX_UNRESOLVED,
    "skipped": MAX_UNRESOLVED,
}


class _AbortRound(Exception):
    """Internal marker used when the host is stopping or fenced."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(value: datetime | None = None) -> str:
    moment = value or _utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    else:
        moment = moment.astimezone(timezone.utc)
    return moment.replace(microsecond=0).isoformat()


def _parse_iso(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _safe_code(value: Any, fallback: str = "other") -> str:
    text = str(value or "").strip()
    return text if _SAFE_CODE_RE.fullmatch(text) else fallback


def _safe_type_name(exc: BaseException) -> str:
    name = type(exc).__name__
    return name if _SAFE_CODE_RE.fullmatch(name) else "Exception"


def is_cancel_requested(value: Any) -> bool:
    """Shared cancellation predicate for callables, Events and stop tokens.

    Callable values may return a truthy value or a non-empty string; a raising
    callable fails closed (cancelled). ``threading.Event`` and tokens carrying
    a ``_vibelution_stop_event`` are inspected without calling the token/event
    object itself.
    """
    if value is None:
        return False
    try:
        if isinstance(value, threading.Event):
            return bool(value.is_set())
        nested = getattr(value, "_vibelution_stop_event", None)
        if nested is not None:
            if isinstance(nested, threading.Event):
                return bool(nested.is_set())
            nested_is_set = getattr(nested, "is_set", None)
            if callable(nested_is_set):
                return bool(nested_is_set())
        if callable(value):
            try:
                result = value()
            except Exception:
                return True
            if isinstance(result, str):
                return bool(result.strip())
            return bool(result)
        is_set = getattr(value, "is_set", None)
        if callable(is_set):
            return bool(is_set())
        return False
    except Exception:
        return True


def _safe_string(value: str, limit: int = MAX_STRING_CHARS) -> str:
    text = _URL_RE.sub("[redacted-url]", value)
    text = _AUTH_HEADER_RE.sub("[redacted-header]", text)
    text = _BEARER_RE.sub("Bearer [redacted]", text)
    text = _SECRET_PAIR_RE.sub("[redacted-credential]", text)
    text = _KNOWN_SECRET_RE.sub("[redacted-secret]", text)
    text = _PATH_RE.sub("[redacted-path]", text)
    if len(text) > limit:
        return text[: max(0, limit - 1)] + "…"
    return text


def _normalized_key(key: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key or "").lower())


def _is_sensitive_key(key: Any) -> bool:
    normalized = _normalized_key(key)
    if not normalized:
        return False
    if normalized in _DROP_KEYS:
        return True
    return (
        normalized.endswith("apikey")
        or normalized.endswith("secret")
        or normalized.endswith("password")
        or normalized.endswith("token")
    )


def _sanitize_value(value: Any, *, key: str = "", depth: int = 0) -> Any:
    """Return a bounded JSON-safe copy without secrets, URLs or full configs."""
    if depth > _MAX_DEPTH:
        return "…"
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
            return None
        return value
    if isinstance(value, datetime):
        return iso_utc(value)
    if isinstance(value, (str, bytes)):
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        return _safe_string(value)
    if isinstance(value, Mapping):
        limit = _LIMIT_BY_KEY.get(key)
        items = list(value.items())
        if limit is not None:
            items = items[:limit]
        items = items[:_MAX_DICT_ITEMS]
        result: dict[str, Any] = {}
        for raw_key, item in items:
            name = str(raw_key)
            if _is_sensitive_key(name):
                continue
            result[name] = _sanitize_value(item, key=name, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple, set, frozenset)):
        items = list(value)
        limit = _LIMIT_BY_KEY.get(key)
        if limit is not None:
            items = items[:limit]
        return [_sanitize_value(item, key="", depth=depth + 1) for item in items]
    return _safe_string(str(value), limit=200)


def _bounded_list(value: Any, limit: int) -> list[Any]:
    if not isinstance(value, (list, tuple)):
        return []
    return [_sanitize_value(item) for item in list(value)[:limit]]


def _default_budget(round_budget: int = MODEL_STEWARD_ROUND_BUDGET) -> dict[str, Any]:
    normalized = max(0, min(int(round_budget), MODEL_STEWARD_ROUND_BUDGET))
    return {
        "roundBudget": normalized,
        "maxCalls": normalized,
        "maxCallsPerRound": normalized,
        "maxProbesPerModel": MODEL_STEWARD_MAX_PROBES_PER_MODEL,
        "successCacheSeconds": MODEL_STEWARD_SUCCESS_CACHE_SECONDS,
        "failureBackoffSeconds": list(MODEL_STEWARD_FAILURE_BACKOFF_SECONDS),
    }


def resolve_model_steward_state_dir(config_path: str | os.PathLike[str] | None = None) -> Path:
    from config.paths import resolve_config_path

    return (
        resolve_config_path(config_path).parent
        / _STATE_DIR_NAME
        / _STATE_SUBDIR_NAME
    )


def resolve_model_steward_state_path(config_path: str | os.PathLike[str] | None = None) -> Path:
    return resolve_model_steward_state_dir(config_path) / _STATE_FILENAME


def _read_state_file(path: Path) -> tuple[dict[str, Any] | None, str]:
    if not path.exists():
        return None, "missing"
    try:
        raw = path.read_text(encoding="utf-8")
        if len(raw) > 2 * 1024 * 1024:
            return None, "corrupt"
        value = json.loads(raw)
    except (OSError, ValueError, UnicodeError):
        return None, "corrupt"
    if not isinstance(value, dict):
        return None, "corrupt"
    return value, ""


def load_model_steward_state(
    config_path: str | os.PathLike[str] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Read persisted state without creating directories or files."""
    try:
        path = resolve_model_steward_state_path(config_path)
    except Exception:
        return None, "unavailable"
    return _read_state_file(path)


def _state_ready_status(report: Mapping[str, Any]) -> str:
    explicit = str(report.get("stateStatus") or "").strip().lower()
    if explicit in {"ready", "unavailable"}:
        return explicit
    if report.get("ok") is True:
        return "ready"
    status = str(report.get("status") or "").strip().lower()
    if status in {"ready", "completed", "ok"}:
        return "ready"
    return "unavailable"


def save_model_steward_report(
    report: Mapping[str, Any],
    *,
    config_path: str | os.PathLike[str] | None = None,
    next_check_at: str | None = None,
) -> dict[str, Any]:
    """Atomically replace the latest safe report under a cross-process lock."""
    try:
        path = resolve_model_steward_state_path(config_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        safe_report = _sanitize_value(dict(report))
        if not isinstance(safe_report, dict):
            return {"saved": False, "error": "state_report_invalid"}
        state_status = _state_ready_status(safe_report)
        payload = dict(safe_report)
        payload["schemaVersion"] = _STATE_SCHEMA_VERSION
        payload["stateStatus"] = state_status
        payload["savedAt"] = iso_utc()
        if next_check_at:
            payload["nextCheckAt"] = _safe_string(str(next_check_at), 80)
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
        with cross_process_file_lock(path, timeout=5):
            temp_path: Path | None = None
            try:
                fd, temp_name = tempfile.mkstemp(
                    prefix=f".{path.name}.",
                    suffix=".tmp",
                    dir=str(path.parent),
                )
                temp_path = Path(temp_name)
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp_path, path)
                temp_path = None
            finally:
                if temp_path is not None:
                    with suppress(OSError):
                        temp_path.unlink()
        return {"saved": True, "path": str(path)}
    except Exception as exc:
        return {"saved": False, "error": "state_write_failed", "errorType": _safe_type_name(exc)}


def _failure_category_counts(
    service_round: Mapping[str, Any],
    binding_repair: Mapping[str, Any],
) -> dict[str, int]:
    counts: dict[str, int] = {}

    def add(value: Any) -> None:
        code = _safe_code(value, fallback="")
        if not code:
            return
        counts[code] = counts.get(code, 0) + 1

    for provider in service_round.get("providers") or []:
        if isinstance(provider, Mapping):
            status = str(provider.get("status") or "").strip().lower()
            failure_kind = str(provider.get("failureKind") or "").strip()
            if failure_kind or status in {"unhealthy", "config_error", "failed", "error", "unavailable"} or provider.get("ok") is False:
                add(failure_kind or provider.get("reason") or provider.get("error") or status or "provider_failure")
    for change in service_round.get("changes") or []:
        if isinstance(change, Mapping) and change.get("ok") is False:
            add(change.get("error") or "change_failed")
    for item in binding_repair.get("unresolved") or []:
        if isinstance(item, Mapping):
            add(item.get("error") or item.get("status") or "binding_unresolved")
    error = service_round.get("error")
    if error:
        add(error if isinstance(error, str) else "service_round_failed")
    error = binding_repair.get("error")
    if error:
        add(error if isinstance(error, str) else "binding_repair_failed")
    return counts


def _record_round_event(
    report: Mapping[str, Any],
    *,
    service_round: Mapping[str, Any],
    binding_repair: Mapping[str, Any],
) -> None:
    try:
        from core.web.services.runtime_scene_service import record_runtime_scene_event_quietly

        failures = _failure_category_counts(service_round, binding_repair)
        outcome = (
            "completed" if report.get("ok") is True
            else "partial" if report.get("status") == "partial"
            else "failed"
        )
        record_runtime_scene_event_quietly(
            "config",
            "model_steward",
            "config.model_steward.round_completed",
            message="Assistant model steward configuration round completed.",
            level="info" if outcome == "completed" else "warning",
            outcome=outcome,
            fields={
                "roundId": str(report.get("roundId") or ""),
                "source": str(report.get("source") or ""),
                "budget": report.get("budget") or {},
                "providerCount": len(report.get("providers") or []),
                "changeCount": len(report.get("changes") or []) + len(report.get("bindingChanges") or []),
                "proposalCount": len(report.get("proposals") or []),
                "unresolvedCount": len(report.get("unresolved") or []),
                "failureCount": sum(failures.values()),
                "failureCategories": failures,
            },
            lifecycle=True,
        )
    except Exception:
        pass


def _call_with_supported_kwargs(function: Callable[..., Any], kwargs: dict[str, Any]) -> Any:
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        return function(**kwargs)
    parameters = signature.parameters
    if any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()):
        return function(**kwargs)
    allowed = {
        name
        for name, parameter in parameters.items()
        if parameter.kind in {
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        }
    }
    return function(**{key: value for key, value in kwargs.items() if key in allowed})


def _run_config_steward_round(
    *,
    config_path: str | os.PathLike[str] | None = None,
    catalog_path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
    force_provider_ids: list[str] | None = None,
    round_budget: int = MODEL_STEWARD_ROUND_BUDGET,
    cancel_checker: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    module = importlib.import_module("core.web.services.model_config_steward_service")
    function = getattr(module, "run_config_steward_round")
    kwargs: dict[str, Any] = {
        "apply": True,
        "force_provider_ids": list(force_provider_ids) if force_provider_ids else None,
        "round_budget": int(round_budget),
    }
    if config_path is not None:
        kwargs["config_path"] = config_path
    if catalog_path is not None:
        kwargs["catalog_path"] = catalog_path
    if now is not None:
        kwargs["now"] = now
    if cancel_checker is not None:
        kwargs["cancel_checker"] = cancel_checker
    return _call_with_supported_kwargs(function, kwargs)


def _repair_agent_bindings(
    *,
    config_path: str | os.PathLike[str] | None = None,
    catalog_path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
    cancel_checker: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    module = importlib.import_module("core.web.services.agent_model_binding_repair_service")
    function = getattr(module, "repair_agent_bindings")
    kwargs: dict[str, Any] = {"apply": True}
    if config_path is not None:
        kwargs["config_path"] = config_path
    if catalog_path is not None:
        kwargs["catalog_path"] = catalog_path
    if now is not None:
        kwargs["now"] = now
    if cancel_checker is not None:
        kwargs["cancel_checker"] = cancel_checker
    return _call_with_supported_kwargs(function, kwargs)


def _component_failure(component: str, kind: str, exc: BaseException | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": False,
        "applied": False,
        "error": f"{component}_unavailable" if kind == "unavailable" else f"{component}_failed",
    }
    if exc is not None:
        result["errorType"] = _safe_type_name(exc)
    return result


def _call_service_round_isolated(**kwargs: Any) -> dict[str, Any]:
    try:
        value = _run_config_steward_round(**kwargs)
    except ImportError as exc:
        return _component_failure("service_round", "unavailable", exc)
    except Exception as exc:
        return _component_failure("service_round", "failed", exc)
    if not isinstance(value, dict):
        return {"ok": False, "applied": False, "error": "service_round_invalid"}
    return value


def _call_binding_repair_isolated(**kwargs: Any) -> dict[str, Any]:
    try:
        value = _repair_agent_bindings(**kwargs)
    except ImportError as exc:
        return _component_failure("binding_repair", "unavailable", exc)
    except Exception as exc:
        return _component_failure("binding_repair", "failed", exc)
    if not isinstance(value, dict):
        return {"ok": False, "applied": False, "error": "binding_repair_invalid"}
    return value


def _normalize_force_provider_ids(values: Iterable[str] | None) -> list[str]:
    from config.llm_identity import validate_provider_id

    ordered: list[str] = []
    seen: set[str] = set()
    for raw in values or []:
        provider_id = validate_provider_id(raw)
        if provider_id not in seen:
            seen.add(provider_id)
            ordered.append(provider_id)
        if len(ordered) >= MODEL_STEWARD_MAX_PROVIDER_IDS:
            break
    return ordered


def _service_rollback_entries(service_round: Mapping[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for item in service_round.get("changes") or []:
        if not isinstance(item, Mapping):
            continue
        rollback = item.get("rollback")
        transaction = item.get("transaction")
        if not isinstance(rollback, Mapping) and not isinstance(transaction, Mapping):
            continue
        rollback = rollback if isinstance(rollback, Mapping) else {}
        transaction = transaction if isinstance(transaction, Mapping) else {}
        operation_id = rollback.get("operationId") or transaction.get("operationId") or item.get("operationId")
        backup_id = rollback.get("backupId") or operation_id
        if not operation_id:
            continue
        entry = {
            "source": "serviceRound",
            "providerId": item.get("providerId"),
            "modelRef": item.get("modelRef"),
            "action": item.get("action"),
            "before": item.get("before"),
            "after": item.get("after"),
            "applied": item.get("applied", True),
            "rollbackMethod": rollback.get("method") or "operator_config_transaction",
            "operationId": operation_id,
            "backupId": backup_id,
            "transactionHash": item.get("transactionHash") or item.get("hash") or transaction.get("hash"),
        }
        entries.append(_sanitize_value(entry))
        if len(entries) >= MAX_ROLLBACK:
            return entries
    return entries


def _rollback_entries(binding_repair: Mapping[str, Any], service_round: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = _service_rollback_entries(service_round or {})
    for group in ("changed", "unresolved"):
        for item in binding_repair.get(group) or []:
            if not isinstance(item, Mapping):
                continue
            rollback = item.get("rollback")
            if not isinstance(rollback, Mapping):
                continue
            entry = {
                "source": "bindingRepair",
                "agentId": item.get("agentId"),
                "slot": item.get("slot"),
                "status": item.get("status"),
                "applied": item.get("applied"),
                "originalModelRef": rollback.get("originalModelRef"),
                "originalBindings": rollback.get("originalBindings"),
                "bindingRestoreMethod": rollback.get("bindingRestoreMethod"),
                "previousOperatorConfigHash": rollback.get("previousOperatorConfigHash"),
                "operatorConfigHashAfter": rollback.get("operatorConfigHashAfter"),
            }
            if rollback.get("status"):
                entry["restoreStatus"] = rollback.get("status")
            if rollback.get("reason"):
                entry["restoreReason"] = rollback.get("reason")
            entries.append(_sanitize_value(entry))
            if len(entries) >= MAX_ROLLBACK:
                return entries
    return entries


def _annotate_proposals(value: Any) -> list[dict[str, Any]]:
    proposals: list[dict[str, Any]] = []
    if not isinstance(value, (list, tuple)):
        return proposals
    for raw in list(value)[:MAX_PROPOSALS]:
        if not isinstance(raw, Mapping):
            continue
        proposal = dict(_sanitize_value(dict(raw)))
        # High-risk proposals are never applied by this round; they always need
        # explicit user confirmation and are listed for status/report only.
        proposal["requiresConfirmation"] = True
        proposal["applied"] = False
        proposals.append(proposal)
    return proposals


def _error_entries(
    service_round: Mapping[str, Any],
    binding_repair: Mapping[str, Any],
    *,
    repair_requested: bool,
) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    if service_round.get("ok") is not True:
        item: dict[str, Any] = {
            "component": "serviceRound",
            "ok": False,
            "error": _safe_code(service_round.get("error") or "service_round_failed"),
        }
        if service_round.get("detail"):
            item["detail"] = _sanitize_value(service_round.get("detail"))
        if service_round.get("errorType"):
            item["errorType"] = _safe_code(service_round.get("errorType"))
        errors.append(item)
    if repair_requested and binding_repair.get("ok") is not True:
        item = {
            "component": "bindingRepair",
            "ok": False,
            "error": _safe_code(binding_repair.get("error") or "binding_repair_failed"),
        }
        if binding_repair.get("detail"):
            item["detail"] = _sanitize_value(binding_repair.get("detail"))
        errors.append(item)
    return _sanitize_value(errors)


def run_model_steward_check(
    *,
    config_path: str | os.PathLike[str] | None = None,
    catalog_path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
    force_provider_ids: Iterable[str] | None = None,
    repair_bindings: bool = True,
    round_budget: int = MODEL_STEWARD_ROUND_BUDGET,
    source: str = "manual",
    next_check_at: datetime | str | None = None,
    should_abort: Callable[[], bool] | None = None,
    stop_event: threading.Event | None = None,
    cancel_checker: Callable[[], Any] | None = None,
    report_extra: Mapping[str, Any] | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Run W3 and (optionally) W4 once and persist the bounded safe report.

    Failures are isolated per component: a failed W3 service round still lets
    W4 run and vice versa, and the result reports ``status="partial"`` or
    ``"failed"`` without ever raising a raw exception to the caller.
    Provider-scoped runs (non-empty ``force_provider_ids``) never run the
    global Agent binding repair, so they cannot alter other providers' bindings.
    Cancellation stops W4 and subsequent state writes.
    """
    started = now or _utcnow()
    checked_at = iso_utc(started)
    round_id = secrets.token_hex(8)
    source_name = _safe_code(source, fallback="manual")

    def caller_cancelled() -> bool:
        return is_cancel_requested(cancel_checker)

    def abort_requested() -> bool:
        try:
            return bool(
                (stop_event is not None and is_cancel_requested(stop_event))
                or (should_abort is not None and is_cancel_requested(should_abort))
                or caller_cancelled()
            )
        except Exception:
            return True

    def service_cancel_checker() -> bool:
        return True if abort_requested() else False

    try:
        force_ids = _normalize_force_provider_ids(force_provider_ids)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "status": "failed",
            "checkedAt": checked_at,
            "roundId": round_id,
            "source": source_name,
            "error": "invalid_provider_ids",
            "budget": _default_budget(round_budget),
        }
    budget_cap = max(0, min(int(round_budget), MODEL_STEWARD_ROUND_BUDGET))
    scoped_recheck = bool(force_ids)

    acquired = False
    while not acquired:
        if abort_requested():
            return {
                "ok": True,
                "status": "skipped",
                "skipped": True,
                "reason": "blocked_or_stopping",
                "checkedAt": checked_at,
                "roundId": round_id,
                "source": source_name,
                "budget": _default_budget(budget_cap),
            }
        acquired = _ROUND_LOCK.acquire(timeout=0.2)
    try:
        if abort_requested():
            return {
                "ok": True,
                "status": "skipped",
                "skipped": True,
                "reason": "blocked_or_stopping",
                "checkedAt": checked_at,
                "roundId": round_id,
                "source": source_name,
                "budget": _default_budget(budget_cap),
            }
        service_round = _call_service_round_isolated(
            config_path=config_path,
            catalog_path=catalog_path,
            now=now,
            force_provider_ids=force_ids or None,
            round_budget=budget_cap,
            cancel_checker=service_cancel_checker,
        )
        service_skipped_in_progress = bool(
            str(service_round.get("status") or "").strip().lower() == "skipped"
            and str(
                service_round.get("reason")
                or service_round.get("skippedReason")
                or ""
            ).strip() == "round_in_progress"
        )
        if service_skipped_in_progress:
            # W3 is already running a round in another process/lock holder.
            # This is a terminal skip, not a healthy service round: do not run
            # W4, record a round event, or overwrite the last useful report.
            finished = _utcnow()
            skipped_budget = service_round.get("budget")
            if not isinstance(skipped_budget, (dict, int)):
                skipped_budget = _default_budget(budget_cap)
            return {
                "ok": True,
                "status": "skipped",
                "skipped": True,
                "reason": "round_in_progress",
                "skippedReason": "round_in_progress",
                "checkedAt": iso_utc(finished),
                "lastAttemptAt": iso_utc(finished),
                "roundId": round_id,
                "source": source_name,
                "budget": _sanitize_value(skipped_budget),
                "requestedProviderIds": force_ids,
                "repairBindingsRequested": bool(repair_bindings),
                "serviceRound": _sanitize_value(service_round),
            }
        service_ok = service_round.get("ok") is True
        service_cancelled = bool(
            service_round.get("cancelled") is True
            or service_round.get("cancelReason")
            or service_round.get("cancelledReason")
        )

        binding_repair_ran = False
        binding_repair: dict[str, Any]
        if scoped_recheck:
            # A provider-scoped recheck must never run the global Agent binding
            # repair, which could otherwise change bindings for other providers.
            binding_repair = {
                "ok": True,
                "applied": False,
                "skipped": True,
                "reason": "scoped_provider_recheck",
                "skippedReason": "scoped_provider_recheck",
                "mode": "skipped",
            }
            binding_ok = True
        elif not repair_bindings:
            binding_repair = {
                "ok": True,
                "applied": False,
                "skipped": True,
                "reason": "repair_bindings_disabled",
                "skippedReason": "repair_bindings_disabled",
                "mode": "skipped",
            }
            binding_ok = True
        elif abort_requested() or service_cancelled:
            binding_repair = {
                "ok": False,
                "applied": False,
                "skipped": True,
                "error": "aborted",
                "reason": "blocked_or_stopping",
                "cancelled": True,
            }
            binding_ok = False
        else:
            binding_repair = _call_binding_repair_isolated(
                config_path=config_path,
                catalog_path=catalog_path,
                now=now,
                cancel_checker=service_cancel_checker,
            )
            binding_repair_ran = True
            binding_ok = binding_repair.get("ok") is True

        binding_cancelled = bool(
            binding_repair.get("cancelled") is True
            or binding_repair.get("cancelReason")
            or binding_repair.get("cancelledReason")
        )
        cancelled_run = bool(
            abort_requested() or service_cancelled or binding_cancelled
        )

        if repair_bindings and not scoped_recheck:
            passed = int(service_ok) + int(binding_ok)
            status = "completed" if passed == 2 else "partial" if passed == 1 else "failed"
        else:
            status = "completed" if service_ok else "failed"
        if cancelled_run:
            status = "partial" if service_ok else "failed"
        ok = status == "completed"

        finished = _utcnow()
        checked_at = iso_utc(finished)
        service_safe = _sanitize_value(service_round)
        binding_safe = _sanitize_value(binding_repair)
        providers_raw = service_safe.get("providers") if isinstance(service_safe, dict) else None
        if isinstance(providers_raw, Mapping):
            provider_items = [
                {"providerId": key, **value} if isinstance(value, Mapping) else {"providerId": key, "value": value}
                for key, value in list(providers_raw.items())[:MAX_PROVIDERS]
            ]
        elif isinstance(providers_raw, list):
            provider_items = providers_raw[:MAX_PROVIDERS]
        else:
            provider_items = []
        service_changes = _bounded_list(service_safe.get("changes") if isinstance(service_safe, dict) else [], MAX_CHANGES)
        binding_changes = _bounded_list(
            binding_safe.get("changed") if isinstance(binding_safe, dict) else [], MAX_BINDING_CHANGES
        )
        service_unresolved = _bounded_list(
            service_safe.get("unresolved") if isinstance(service_safe, dict) else [], MAX_UNRESOLVED
        )
        binding_unresolved = _bounded_list(
            binding_safe.get("unresolved") if isinstance(binding_safe, dict) else [], MAX_UNRESOLVED
        )
        unresolved = (service_unresolved + binding_unresolved)[:MAX_UNRESOLVED]
        proposals = _annotate_proposals(service_safe.get("proposals") if isinstance(service_safe, dict) else [])
        warnings = _bounded_list(service_safe.get("warnings") if isinstance(service_safe, dict) else [], MAX_WARNINGS)
        deferred = _bounded_list(service_safe.get("deferred") if isinstance(service_safe, dict) else [], MAX_DEFERRED)
        binding_checks = service_safe.get("bindingChecks") if isinstance(service_safe, dict) else None
        if isinstance(binding_checks, list):
            binding_checks = binding_checks[:MAX_BINDING_CHECKS]
        else:
            binding_checks = _sanitize_value(binding_checks)
        service_models = _bounded_list(service_safe.get("models") if isinstance(service_safe, dict) else [], MAX_MODELS)
        rollback = _rollback_entries(
            binding_safe if isinstance(binding_safe, dict) else {},
            service_safe if isinstance(service_safe, dict) else {},
        )
        errors = _error_entries(
            service_safe if isinstance(service_safe, dict) else {},
            binding_safe if isinstance(binding_safe, dict) else {},
            repair_requested=binding_repair_ran,
        )
        applied_changes: list[dict[str, Any]] = []
        for item in service_changes + binding_changes:
            if not isinstance(item, Mapping) or item.get("applied") is False:
                continue
            entry = dict(item)
            entry.setdefault("applied", True)
            applied_changes.append(_sanitize_value(entry))
            if len(applied_changes) >= MAX_CHANGES:
                break
        applied_service_count = len([
            item for item in service_changes
            if isinstance(item, Mapping) and item.get("applied") is not False
        ])
        applied_binding_count = len([
            item for item in binding_changes
            if isinstance(item, Mapping) and item.get("applied") is not False
        ])
        safe_budget = service_safe.get("budget") if isinstance(service_safe, dict) and service_safe.get("budget") is not None else None
        if not isinstance(safe_budget, (dict, int)):
            safe_budget = None
        budget = safe_budget if safe_budget is not None else _default_budget(budget_cap)
        if next_check_at is None:
            next_due = finished + timedelta(seconds=MODEL_STEWARD_SUCCESS_CACHE_SECONDS)
            next_check = iso_utc(next_due)
        else:
            parsed = _parse_iso(next_check_at)
            next_check = iso_utc(parsed) if parsed else iso_utc(
                finished + timedelta(seconds=MODEL_STEWARD_SUCCESS_CACHE_SECONDS)
            )

        summary: dict[str, Any] = {
            "appliedChangeCount": applied_service_count,
            "appliedBindingChangeCount": applied_binding_count,
            "providerCount": len(provider_items),
            "modelCount": len(service_models),
            "proposalCount": len(proposals),
            "unresolvedCount": len(unresolved),
            "warningCount": len(warnings),
            "errorCount": len(errors),
            "failedComponents": [item.get("component") for item in errors if isinstance(item, Mapping)],
        }
        if scoped_recheck:
            summary["bindingRepairSkipped"] = True
            summary["bindingRepairSkippedReason"] = "scoped_provider_recheck"
            summary["notes"] = [
                "scoped_provider_recheck: only the specified providers were checked; global Agent binding repair was skipped."
            ]
        report: dict[str, Any] = {
            "ok": ok,
            "status": status,
            "stateStatus": "ready" if ok else "unavailable",
            "roundId": round_id,
            "source": source_name,
            "startedAt": iso_utc(started),
            "finishedAt": iso_utc(finished),
            "checkedAt": checked_at,
            "lastAttemptAt": checked_at,
            "nextCheckAt": next_check,
            "budget": _sanitize_value(budget),
            "limits": _default_budget(budget_cap),
            "requestedProviderIds": force_ids,
            "repairBindingsRequested": bool(repair_bindings),
            "summary": summary,
            "serviceRound": service_safe,
            "bindingRepair": binding_safe,
            "providers": provider_items,
            "models": service_models,
            "changes": service_changes,
            "bindingChanges": binding_changes,
            "appliedChanges": _sanitize_value(applied_changes),
            "proposals": proposals,
            "unresolved": unresolved,
            "deferred": deferred,
            "warnings": warnings,
            "bindingChecks": binding_checks,
            "rollback": rollback,
            "errors": errors,
            "failureCategories": _failure_category_counts(
                service_safe if isinstance(service_safe, dict) else {},
                binding_safe if isinstance(binding_safe, dict) else {},
            ),
            "requiresConfirmation": bool(proposals),
        }
        if cancelled_run:
            report["cancelled"] = True
        if isinstance(report_extra, Mapping):
            protected = {
                "ok",
                "status",
                "stateStatus",
                "roundId",
                "source",
                "startedAt",
                "finishedAt",
                "checkedAt",
                "lastAttemptAt",
                "nextCheckAt",
                "budget",
                "limits",
                "summary",
                "serviceRound",
                "bindingRepair",
                "errors",
                "rollback",
            }
            for key, value in report_extra.items():
                if key not in protected:
                    report[key] = value
        report = _sanitize_value(report)
        if persist and not cancelled_run and not abort_requested():
            saved = save_model_steward_report(
                report,
                config_path=config_path,
                next_check_at=next_check,
            )
            report["stateSaved"] = bool(saved.get("saved"))
            if not saved.get("saved"):
                report["stateSaveError"] = _safe_code(saved.get("error") or "state_write_failed")
        _record_round_event(
            report,
            service_round=service_safe if isinstance(service_safe, dict) else {},
            binding_repair=binding_safe if isinstance(binding_safe, dict) else {},
        )
        return report
    finally:
        if acquired:
            with suppress(RuntimeError):
                _ROUND_LOCK.release()


def _status_view_from_report(report: Mapping[str, Any]) -> dict[str, Any]:
    safe = _sanitize_value(dict(report))
    if not isinstance(safe, dict):
        safe = {}
    ready_status = _state_ready_status(safe)
    proposals = safe.get("proposals") if isinstance(safe.get("proposals"), list) else []
    return {
        "ok": True,
        "action": "model_steward_status",
        "status": ready_status,
        "state": ready_status,
        "checkedAt": safe.get("checkedAt") or safe.get("lastAttemptAt"),
        "lastAttemptAt": safe.get("lastAttemptAt") or safe.get("checkedAt"),
        "nextCheckAt": safe.get("nextCheckAt"),
        "source": safe.get("source"),
        "roundId": safe.get("roundId"),
        "budget": safe.get("budget"),
        "limits": safe.get("limits") or _default_budget(),
        "summary": safe.get("summary") or {},
        "appliedChanges": (safe.get("appliedChanges") if isinstance(safe.get("appliedChanges"), list) else [])[:MAX_CHANGES],
        "changes": (safe.get("changes") if isinstance(safe.get("changes"), list) else [])[:MAX_CHANGES],
        "bindingChanges": (safe.get("bindingChanges") if isinstance(safe.get("bindingChanges"), list) else [])[:MAX_BINDING_CHANGES],
        "proposals": proposals[:MAX_PROPOSALS],
        "requiresConfirmation": bool(proposals),
        "unresolved": (safe.get("unresolved") if isinstance(safe.get("unresolved"), list) else [])[:MAX_UNRESOLVED],
        "deferred": (safe.get("deferred") if isinstance(safe.get("deferred"), list) else [])[:MAX_DEFERRED],
        "warnings": (safe.get("warnings") if isinstance(safe.get("warnings"), list) else [])[:MAX_WARNINGS],
        "providers": (safe.get("providers") if isinstance(safe.get("providers"), list) else [])[:MAX_PROVIDERS],
        "models": (safe.get("models") if isinstance(safe.get("models"), list) else [])[:MAX_MODELS],
        "errors": (safe.get("errors") if isinstance(safe.get("errors"), list) else [])[:MAX_UNRESOLVED],
        "rollback": (safe.get("rollback") if isinstance(safe.get("rollback"), list) else [])[:MAX_ROLLBACK],
        "bindingChecks": safe.get("bindingChecks"),
        "report": safe,
    }


def read_model_steward_status(
    config_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Read-only status projection; never creates or modifies state files."""
    try:
        state, problem = load_model_steward_state(config_path)
    except Exception:
        state, problem = None, "unavailable"
    if problem == "missing":
        return {
            "ok": True,
            "action": "model_steward_status",
            "status": "never_run",
            "state": "never_run",
            "checkedAt": None,
            "lastAttemptAt": None,
            "nextCheckAt": None,
            "source": None,
            "budget": _default_budget(),
            "limits": _default_budget(),
            "summary": {"appliedChangeCount": 0, "appliedBindingChangeCount": 0, "providerCount": 0, "modelCount": 0, "proposalCount": 0, "unresolvedCount": 0, "warningCount": 0, "errorCount": 0, "failedComponents": []},
            "appliedChanges": [],
            "changes": [],
            "bindingChanges": [],
            "proposals": [],
            "requiresConfirmation": False,
            "unresolved": [],
            "deferred": [],
            "warnings": [],
            "providers": [],
            "models": [],
            "errors": [],
            "rollback": [],
            "bindingChecks": None,
            "report": None,
        }
    if problem:
        return {
            "ok": True,
            "action": "model_steward_status",
            "status": "unavailable",
            "state": "unavailable",
            "checkedAt": None,
            "lastAttemptAt": None,
            "nextCheckAt": None,
            "source": None,
            "error": "state_unavailable" if problem == "unavailable" else "state_corrupt",
            "budget": _default_budget(),
            "limits": _default_budget(),
            "summary": {"appliedChangeCount": 0, "appliedBindingChangeCount": 0, "providerCount": 0, "modelCount": 0, "proposalCount": 0, "unresolvedCount": 0, "warningCount": 0, "errorCount": 1, "failedComponents": ["state"]},
            "appliedChanges": [],
            "changes": [],
            "bindingChanges": [],
            "proposals": [],
            "requiresConfirmation": False,
            "unresolved": [],
            "deferred": [],
            "warnings": [],
            "providers": [],
            "models": [],
            "errors": [{"component": "state", "ok": False, "error": "state_corrupt" if problem == "corrupt" else "state_unavailable"}],
            "rollback": [],
            "bindingChecks": None,
            "report": None,
        }
    return _status_view_from_report(state or {})


__all__ = [
    "MODEL_STEWARD_FAILURE_BACKOFF_SECONDS",
    "MODEL_STEWARD_MAX_PROBES_PER_MODEL",
    "MODEL_STEWARD_MAX_PROVIDER_IDS",
    "MODEL_STEWARD_ROUND_BUDGET",
    "MODEL_STEWARD_SUCCESS_CACHE_SECONDS",
    "is_cancel_requested",
    "iso_utc",
    "load_model_steward_state",
    "read_model_steward_status",
    "resolve_model_steward_state_dir",
    "resolve_model_steward_state_path",
    "run_model_steward_check",
    "save_model_steward_report",
]
