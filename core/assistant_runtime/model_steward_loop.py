"""Bounded model-configuration steward rounds and background maintenance loop.

This module owns the assistant-facing orchestration around the W3 steward
service and W4 Agent binding repair service:

* one in-process/atomic state store for the latest safe report;
* one serialized round runner used by both the manual action and the loop;
* a cancellable asyncio maintenance loop (startup round, then every 6 hours);
* low-frequency provider-config fingerprint watching for single-service
  rechecks (and call-failure notifications).

Reports and persisted state never contain credentials, Authorization headers,
full URLs, response bodies or full configuration documents.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import inspect
import json
import os
import re
import secrets
import tempfile
import threading
import time
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from core.infrastructure.file_lock import cross_process_file_lock


MODEL_STEWARD_INTERVAL_SECONDS = 6 * 60 * 60
MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS = 60.0
MODEL_STEWARD_STARTUP_DELAY_SECONDS = 3.0
MODEL_STEWARD_BLOCKED_POLL_SECONDS = 5.0
MODEL_STEWARD_ERROR_RETRY_SECONDS = 30.0
MODEL_STEWARD_BUSY_RETRY_SECONDS = 30.0
MODEL_STEWARD_SHUTDOWN_WAIT_SECONDS = 2.0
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


def _call_with_positional_and_kwargs(
    function: Callable[..., Any],
    first: Any,
    kwargs: dict[str, Any],
) -> Any:
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        return function(first, **kwargs)
    parameters = list(signature.parameters.values())
    accepts_extra = any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters)
    if accepts_extra:
        return function(first, **kwargs)
    allowed = {
        parameter.name
        for parameter in parameters
        if parameter.kind in {inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY}
    }
    filtered = {key: value for key, value in kwargs.items() if key in allowed}
    if not parameters or parameters[0].kind in {
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.VAR_POSITIONAL,
    }:
        return function(first, **filtered)
    return function(**{"provider_id": first, **filtered})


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


def _request_provider_recheck(
    provider_id: str,
    *,
    reason: str,
    config_path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    module = importlib.import_module("core.web.services.model_config_steward_service")
    function = getattr(module, "request_provider_recheck")
    kwargs: dict[str, Any] = {"reason": reason}
    if config_path is not None:
        kwargs["config_path"] = config_path
    if now is not None:
        kwargs["now"] = now
    return _call_with_positional_and_kwargs(function, provider_id, kwargs)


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
            next_due = finished + timedelta(seconds=MODEL_STEWARD_INTERVAL_SECONDS)
            if source_name == "config_changed":
                existing, problem = _read_state_file(resolve_model_steward_state_path(config_path))
                if not problem and isinstance(existing, Mapping) and _parse_iso(existing.get("nextCheckAt")):
                    next_due = _parse_iso(existing.get("nextCheckAt")) or next_due
            next_check = iso_utc(next_due)
        else:
            parsed = _parse_iso(next_check_at)
            next_check = iso_utc(parsed) if parsed else iso_utc(finished + timedelta(seconds=MODEL_STEWARD_INTERVAL_SECONDS))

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


_FINGERPRINT_SECRET_KEYS = frozenset({
    "apikey",
    "token",
    "accesstoken",
    "refreshtoken",
    "idtoken",
    "secret",
    "clientsecret",
    "password",
    "passwd",
    "authorization",
    "headers",
    "requestheaders",
    "responseheaders",
    "cookie",
    "cookies",
    "setcookie",
})


def _is_fingerprint_secret_key(key: Any) -> bool:
    normalized = _normalized_key(key)
    if not normalized:
        return False
    if normalized in _FINGERPRINT_SECRET_KEYS:
        return True
    return (
        normalized.endswith("apikey")
        or normalized.endswith("secret")
        or normalized.endswith("password")
        or normalized.endswith("token")
    )


def _canonical_fingerprint_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 20:
        return "[depth-limit]"
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return value
    if isinstance(value, datetime):
        return iso_utc(value)
    if isinstance(value, Mapping):
        items: list[tuple[str, Any]] = []
        for raw_key, item in value.items():
            name = str(raw_key)
            if _is_fingerprint_secret_key(name):
                continue
            items.append((name, _canonical_fingerprint_value(item, depth=depth + 1)))
        items.sort(key=lambda pair: pair[0])
        return {name: item for name, item in items}
    if isinstance(value, (list, tuple)):
        return [_canonical_fingerprint_value(item, depth=depth + 1) for item in value]
    if isinstance(value, (set, frozenset)):
        items = [_canonical_fingerprint_value(item, depth=depth + 1) for item in value]
        return sorted(items, key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True, default=str))
    return str(value)


def _local_provider_config_fingerprint(provider: Mapping[str, Any]) -> str:
    canonical = _canonical_fingerprint_value(provider)
    encoded = json.dumps(
        canonical,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=str,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _external_provider_config_fingerprint() -> Callable[[Any], Any] | None:
    try:
        module = importlib.import_module("core.web.services.model_config_steward_service")
        function = getattr(module, "provider_config_fingerprint", None)
    except Exception:
        return None
    return function if callable(function) else None


def provider_config_fingerprint(provider: Mapping[str, Any]) -> str:
    """Stable hash of provider + models, ignoring secret-bearing keys.

    Prefer W3's exported ``provider_config_fingerprint`` when available so the
    config watch and W3 state cache invalidate on exactly the same changes.
    """
    if not isinstance(provider, Mapping):
        raise ValueError("provider must be a mapping")
    external = _external_provider_config_fingerprint()
    if external is not None:
        try:
            value = external(provider)
        except Exception:
            value = ""
        if isinstance(value, str) and value.strip():
            return value.strip()
    return _local_provider_config_fingerprint(provider)


def read_provider_fingerprints(
    config_path: str | os.PathLike[str] | None = None,
) -> dict[str, str]:
    """Return providerId -> model-aware provider config fingerprint.

    The hash covers the whole provider entry including its models (upstream_id,
    enabled, label, protocols, connection identity), while excluding realistic
    secret-bearing keys. Credentials, base URLs and full provider entries are
    never returned or logged. Read failures raise so callers can preserve their
    previous fingerprint map.
    """
    from config import llm_identity
    from config import paths as config_paths
    from config import public_config as public_config_module

    path = config_paths.resolve_config_path(config_path)
    snapshot = public_config_module.read_existing_config_snapshot(path)
    llm = snapshot.get("llm") if isinstance(snapshot, Mapping) else None
    providers = llm.get("providers") if isinstance(llm, Mapping) else None
    if not isinstance(providers, Mapping):
        return {}
    external = _external_provider_config_fingerprint()
    result: dict[str, str] = {}
    for raw_provider_id, provider in list(providers.items())[:MAX_PROVIDERS]:
        if not isinstance(provider, Mapping):
            continue
        try:
            provider_id = llm_identity.validate_provider_id(str(raw_provider_id))
            fingerprint = ""
            if external is not None:
                try:
                    value = external(provider)
                    if isinstance(value, str) and value.strip():
                        fingerprint = value.strip()
                except Exception:
                    fingerprint = ""
            if not fingerprint:
                fingerprint = _local_provider_config_fingerprint(provider)
            result[provider_id] = fingerprint
        except Exception:
            continue
    return result


def resolve_service_state_path(
    config_path: str | os.PathLike[str] | None = None,
) -> Path:
    """Resolve W3's own steward state path (``model-steward-state.json``)."""
    from config.paths import resolve_model_steward_state_path as resolve_w3_state_path

    return resolve_w3_state_path(config_path)


def read_model_steward_service_state(
    config_path: str | os.PathLike[str] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Read W3 steward state fault-tolerantly without writing anything."""
    try:
        path = resolve_service_state_path(config_path)
    except Exception:
        return None, "unavailable"
    return _read_state_file(path)


def _pending_recheck_ids(state: Mapping[str, Any]) -> list[str]:
    from config.llm_identity import validate_provider_id

    pending = state.get("pendingRechecks") if isinstance(state, Mapping) else None
    raw_ids: list[Any] = []
    if isinstance(pending, Mapping):
        raw_ids = list(pending.keys())
    elif isinstance(pending, (list, tuple)):
        raw_ids = list(pending)
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in raw_ids:
        try:
            provider_id = validate_provider_id(str(raw))
        except Exception:
            continue
        if provider_id not in seen:
            seen.add(provider_id)
            ordered.append(provider_id)
        if len(ordered) >= MODEL_STEWARD_MAX_PROVIDER_IDS:
            break
    return ordered


def _entry_due(entry: Any, now: datetime, *, allow_derive_cache: bool) -> tuple[bool, bool]:
    """Return (is_due, blocked_by_future_backoff) for one W3 state entry."""
    if not isinstance(entry, Mapping):
        return False, False
    backoff = _parse_iso(entry.get("backoffUntil"))
    if backoff is not None:
        if backoff <= now:
            return True, False
        return False, True
    next_check = _parse_iso(entry.get("nextCheckAt"))
    if next_check is not None:
        return next_check <= now, False
    if allow_derive_cache:
        failure_kind = str(entry.get("failureKind") or "").strip()
        last_success = _parse_iso(entry.get("lastSuccessAt"))
        if not failure_kind and last_success is not None:
            return (
                last_success + timedelta(seconds=MODEL_STEWARD_SUCCESS_CACHE_SECONDS) <= now,
                False,
            )
    return False, False


def _due_provider_ids(state: Mapping[str, Any], *, now: datetime | None = None) -> list[str]:
    from config.llm_identity import validate_provider_id

    moment = now or _utcnow()
    providers = state.get("providers") if isinstance(state, Mapping) else None
    models = state.get("models") if isinstance(state, Mapping) else None
    due: list[str] = []
    blocked: set[str] = set()
    seen: set[str] = set()

    def add(provider_id: str) -> None:
        if provider_id in seen or len(due) >= MODEL_STEWARD_MAX_PROVIDER_IDS:
            return
        seen.add(provider_id)
        due.append(provider_id)

    if isinstance(providers, Mapping):
        for raw_provider_id, entry in providers.items():
            try:
                provider_id = validate_provider_id(str(raw_provider_id))
            except Exception:
                continue
            is_due, future_backoff = _entry_due(entry, moment, allow_derive_cache=True)
            if is_due:
                add(provider_id)
            elif future_backoff:
                blocked.add(provider_id)

    if isinstance(models, Mapping):
        for raw_model_ref, entry in models.items():
            if not isinstance(entry, Mapping):
                continue
            raw_provider_id = entry.get("providerId")
            if not raw_provider_id:
                ref = str(raw_model_ref)
                raw_provider_id = ref.split("/", 1)[0] if "/" in ref else ""
            try:
                provider_id = validate_provider_id(str(raw_provider_id))
            except Exception:
                continue
            if provider_id in blocked:
                continue
            is_due, _future = _entry_due(entry, moment, allow_derive_cache=False)
            if is_due:
                add(provider_id)
    return sorted(due)


def _future_backoff_provider_ids(
    state: Mapping[str, Any],
    *,
    now: datetime | None = None,
) -> list[str]:
    from config.llm_identity import validate_provider_id

    moment = now or _utcnow()
    providers = state.get("providers") if isinstance(state, Mapping) else None
    ids: list[str] = []
    seen: set[str] = set()
    if not isinstance(providers, Mapping):
        return ids
    for raw_provider_id, entry in providers.items():
        if not isinstance(entry, Mapping):
            continue
        try:
            provider_id = validate_provider_id(str(raw_provider_id))
        except Exception:
            continue
        backoff = _parse_iso(entry.get("backoffUntil"))
        if backoff is None or backoff <= moment:
            continue
        if provider_id not in seen:
            seen.add(provider_id)
            ids.append(provider_id)
        if len(ids) >= MODEL_STEWARD_MAX_PROVIDER_IDS:
            break
    return ids


def _next_due_at(
    state: Mapping[str, Any],
    *,
    now: datetime | None = None,
) -> str | None:
    moment = now or _utcnow()
    future: list[datetime] = []
    providers = state.get("providers") if isinstance(state, Mapping) else None
    models = state.get("models") if isinstance(state, Mapping) else None
    for group in (providers, models):
        if not isinstance(group, Mapping):
            continue
        for entry in group.values():
            if not isinstance(entry, Mapping):
                continue
            for key in ("backoffUntil", "nextCheckAt"):
                parsed = _parse_iso(entry.get(key))
                if parsed is not None and parsed > moment:
                    future.append(parsed)
    if not future:
        return None
    return iso_utc(min(future))


def _service_provider_fingerprints(state: Mapping[str, Any]) -> dict[str, str]:
    from config.llm_identity import validate_provider_id

    providers = state.get("providers") if isinstance(state, Mapping) else None
    result: dict[str, str] = {}
    if not isinstance(providers, Mapping):
        return result
    for raw_provider_id, entry in providers.items():
        if not isinstance(entry, Mapping):
            continue
        try:
            provider_id = validate_provider_id(str(raw_provider_id))
        except Exception:
            continue
        fingerprint = entry.get("fingerprint")
        if isinstance(fingerprint, str) and fingerprint.strip():
            result[provider_id] = fingerprint.strip()
        if len(result) >= MAX_PROVIDERS:
            break
    return result


def read_model_steward_watch_state(
    config_path: str | os.PathLike[str] | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Safe summary of W3 pending/due/backoff entries and processed fingerprints."""
    state, problem = read_model_steward_service_state(config_path)
    if problem or not isinstance(state, Mapping):
        return {
            "ok": False,
            "state": "missing" if problem == "missing" else "unavailable",
            "pendingProviderIds": [],
            "dueProviderIds": [],
            "backoffProviderIds": [],
            "nextDue": None,
            "providerFingerprints": {},
        }
    return {
        "ok": True,
        "state": "ready",
        "pendingProviderIds": _pending_recheck_ids(state),
        "dueProviderIds": _due_provider_ids(state, now=now),
        "backoffProviderIds": _future_backoff_provider_ids(state, now=now),
        "nextDue": _next_due_at(state, now=now),
        "providerFingerprints": _service_provider_fingerprints(state),
    }


def changed_provider_ids(
    previous: Mapping[str, str] | None,
    current: Mapping[str, str],
) -> list[str]:
    """Only configured providers whose fingerprint changed or appeared."""
    if not isinstance(previous, Mapping):
        return []
    changed: list[str] = []
    for provider_id in sorted(current):
        if previous.get(provider_id) != current.get(provider_id):
            changed.append(provider_id)
        if len(changed) >= MODEL_STEWARD_MAX_PROVIDER_IDS:
            break
    return changed


def unprocessed_changed_provider_ids(
    previous: Mapping[str, str] | None,
    current: Mapping[str, str],
    service_provider_fingerprints: Mapping[str, str] | None = None,
) -> list[str]:
    """Changed configured providers not already processed by W3 state.

    Removed providers are excluded (only keys in ``current`` can be pending
    external changes). When W3's state already records the current provider
    fingerprint, that configuration version was already handled by a steward
    round (including manual actions) and must not trigger a second recheck.
    """
    processed = service_provider_fingerprints if isinstance(service_provider_fingerprints, Mapping) else {}
    result: list[str] = []
    for provider_id in changed_provider_ids(previous, current):
        if provider_id not in current:
            continue
        current_fingerprint = str(current.get(provider_id) or "").strip()
        state_fingerprint = str(processed.get(provider_id) or "").strip()
        if current_fingerprint and state_fingerprint == current_fingerprint:
            continue
        result.append(provider_id)
        if len(result) >= MODEL_STEWARD_MAX_PROVIDER_IDS:
            break
    return result


def request_provider_recheck_safely(
    provider_id: str,
    *,
    reason: str,
    config_path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Request one provider recheck through W3; never raises."""
    try:
        from config.llm_identity import validate_provider_id

        normalized = validate_provider_id(provider_id)
    except Exception:
        return {"ok": False, "providerId": "", "reason": reason, "error": "invalid_provider_id"}
    try:
        result = _request_provider_recheck(
            normalized,
            reason=reason,
            config_path=config_path,
            now=now,
        )
    except ImportError:
        return {"ok": False, "providerId": normalized, "reason": reason, "error": "steward_service_unavailable"}
    except Exception:
        return {"ok": False, "providerId": normalized, "reason": reason, "error": "recheck_request_failed"}
    if isinstance(result, Mapping):
        safe_result = _sanitize_value(dict(result))
        safe_result.setdefault("providerId", normalized)
        safe_result.setdefault("reason", reason)
        safe_result.setdefault("ok", False)
        return safe_result
    return {"ok": False, "providerId": normalized, "reason": reason, "error": "recheck_request_invalid"}


def _model_steward_call_failure_gate_open(
    config_path: str | os.PathLike[str] | None = None,
) -> bool:
    """Only queue call-failure rechecks when the steward state is active.

    This prevents ordinary unit tests or unrelated processes that exercise a
    provider failure from creating steward state in a real operator config.
    Existing W5 status file or W3 steward state file counts as active; a bare
    pre-created directory is not enough. Callers may also explicitly inject
    ``config_path`` or ``active``.
    """
    try:
        path = resolve_model_steward_state_path(config_path)
        if path.exists():
            return True
    except Exception:
        pass
    try:
        service_path = resolve_service_state_path(config_path)
        if service_path.exists():
            return True
    except Exception:
        pass
    return False


def notify_model_call_failure(
    model_ref: str,
    *,
    error_type: str = "",
    config_path: str | os.PathLike[str] | None = None,
    active: bool | None = None,
) -> dict[str, Any]:
    """Best-effort, non-raising entry for call-failure single-service rechecks.

    Parses only a canonical ``provider/model`` reference and asks W3 to record
    a ``call_failure`` recheck. It performs no probes and never raises to the
    caller, so failure paths can call it without changing turn outcomes.

    By default the hook only queues when the steward state is already active
    (or ``config_path``/``active=True`` was explicitly injected); otherwise it
    returns a safe skipped result without touching the config.
    """
    try:
        raw = model_ref.strip() if isinstance(model_ref, str) else ""
        if not raw or len(raw) > 200:
            return {"ok": False, "scheduled": False, "reason": "call_failure", "error": "invalid_model_ref"}
        from config.llm_identity import split_model_ref

        provider_id, _model_key = split_model_ref(raw)
    except Exception:
        return {"ok": False, "scheduled": False, "reason": "call_failure", "error": "invalid_model_ref"}
    if active is True:
        gate_open = True
    elif active is False:
        gate_open = False
    elif config_path is not None:
        gate_open = True
    else:
        gate_open = _model_steward_call_failure_gate_open(config_path)
    safe_error_type = ""
    if isinstance(error_type, str) and error_type.strip():
        safe_error_type = _safe_code(error_type.strip(), fallback="")
    if not gate_open:
        response = {
            "ok": True,
            "scheduled": False,
            "skipped": True,
            "providerId": provider_id,
            "reason": "call_failure",
            "gate": "steward_inactive",
        }
        if safe_error_type:
            response["errorType"] = safe_error_type
        return response
    result = request_provider_recheck_safely(
        provider_id,
        reason="call_failure",
        config_path=config_path,
    )
    ok = isinstance(result, Mapping) and result.get("ok") is True
    response = {
        "ok": ok,
        "scheduled": ok,
        "providerId": provider_id,
        "reason": "call_failure",
    }
    if not ok:
        response["error"] = _safe_code(result.get("error") if isinstance(result, Mapping) else "", fallback="recheck_request_failed")
    if safe_error_type:
        response["errorType"] = safe_error_type
    return response


def handle_config_changes(
    provider_ids: Iterable[str],
    *,
    config_path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
    next_check_at: datetime | str | None = None,
    should_abort: Callable[[], bool] | None = None,
    stop_event: threading.Event | None = None,
    cancel_checker: Callable[[], Any] | None = None,
    report_extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Record W3 rechecks for changed providers and run one bounded round."""
    try:
        changed = _normalize_force_provider_ids(provider_ids)
    except (TypeError, ValueError):
        changed = []
    if not changed:
        return {
            "ok": True,
            "status": "skipped",
            "skipped": True,
            "reason": "no_provider_changes",
            "checkedAt": iso_utc(now),
            "source": "config_changed",
            "budget": _default_budget(),
        }

    def stop_requested() -> bool:
        try:
            return bool(
                (stop_event is not None and is_cancel_requested(stop_event))
                or (should_abort is not None and is_cancel_requested(should_abort))
                or (cancel_checker is not None and is_cancel_requested(cancel_checker))
            )
        except Exception:
            return True

    if stop_requested():
        return {
            "ok": True,
            "status": "skipped",
            "skipped": True,
            "reason": "blocked_or_stopping",
            "checkedAt": iso_utc(now),
            "source": "config_changed",
            "budget": _default_budget(),
        }
    requests: list[dict[str, Any]] = []
    for provider_id in changed:
        if stop_requested():
            break
        requests.append(
            request_provider_recheck_safely(
                provider_id,
                reason="config_changed",
                config_path=config_path,
                now=now,
            )
        )
    extra: dict[str, Any] = dict(report_extra) if isinstance(report_extra, Mapping) else {}
    extra["recheckRequests"] = requests
    extra["changedProviderIds"] = changed
    result = run_model_steward_check(
        config_path=config_path,
        now=now,
        force_provider_ids=changed,
        repair_bindings=False,
        round_budget=MODEL_STEWARD_ROUND_BUDGET,
        source="config_changed",
        next_check_at=next_check_at,
        should_abort=should_abort,
        stop_event=stop_event,
        cancel_checker=cancel_checker,
        report_extra=extra,
    )
    if isinstance(result, dict):
        result.setdefault("recheckRequests", _sanitize_value(requests))
        result.setdefault("changedProviderIds", changed)
    return result


def _scoped_next_check_at(
    next_full_due: float,
    clock: Callable[[], float],
) -> str:
    try:
        remaining = max(0.0, float(next_full_due) - float(clock()))
    except Exception:
        remaining = float(MODEL_STEWARD_INTERVAL_SECONDS)
    return iso_utc(_utcnow() + timedelta(seconds=remaining))


async def maintain_model_steward(
    *,
    blocked: Callable[[], bool] | None = None,
    publish: Callable[[dict[str, Any]], None] | None = None,
    config_path: str | os.PathLike[str] | None = None,
    stop_event: threading.Event | None = None,
    sleep: Callable[[float], Any] | None = None,
    to_thread: Callable[..., Any] | None = None,
    clock: Callable[[], float] | None = None,
) -> None:
    """Background steward loop: startup round, then every 6 hours.

    Every low-frequency config-watch tick also reads W3's steward state and
    consumes queued ``pendingRechecks`` or expired backoff/cache due entries as
    a provider-scoped recheck (never a full probe round). The loop never raises
    into the host: round failures are isolated into safe status, cancellation
    sets the shared stop event and waits briefly for an in-flight worker before
    propagating, and migration/write fences skip work without blocking
    shutdown.
    """
    blocked = blocked or (lambda: False)
    publish = publish or (lambda _status: None)
    sleep = sleep or asyncio.sleep
    to_thread = to_thread or asyncio.to_thread
    clock = clock or time.monotonic
    stop_event = stop_event or threading.Event()
    state_lock = threading.Lock()
    in_flight_done = threading.Event()
    in_flight_done.set()

    def is_blocked() -> bool:
        try:
            return bool(blocked())
        except Exception:
            return True

    def cancel_requested() -> bool:
        try:
            return bool(is_cancel_requested(stop_event) or is_blocked())
        except Exception:
            return True

    async def call_worker(function: Callable[[], Any]) -> Any:
        """Run a blocking round in a thread while tracking in-flight exit."""
        started = threading.Event()
        in_flight_done.clear()

        def wrapped() -> Any:
            started.set()
            try:
                return function()
            finally:
                in_flight_done.set()

        try:
            return await to_thread(wrapped)
        except asyncio.CancelledError:
            if not started.is_set():
                in_flight_done.set()
            stop_event.set()
            raise
        finally:
            if not started.is_set():
                in_flight_done.set()

    async def wait_for_in_flight() -> None:
        if in_flight_done.is_set():
            return
        deadline = time.monotonic() + MODEL_STEWARD_SHUTDOWN_WAIT_SECONDS
        while not in_flight_done.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)

    def safe_publish(value: dict[str, Any]) -> None:
        try:
            with state_lock:
                publish(value)
        except Exception:
            pass

    def emit_report(report: dict[str, Any]) -> None:
        try:
            safe_publish(_status_view_from_report(report))
        except Exception:
            pass

    def read_fingerprints() -> dict[str, str]:
        if config_path is None:
            return read_provider_fingerprints()
        return read_provider_fingerprints(config_path)

    def read_watch_state() -> dict[str, Any]:
        if config_path is None:
            return read_model_steward_watch_state()
        return read_model_steward_watch_state(config_path)

    def is_terminal_skip_report(report: Mapping[str, Any] | None) -> bool:
        if not isinstance(report, Mapping):
            return False
        status = str(report.get("status") or "").strip().lower()
        reason = str(report.get("reason") or report.get("skippedReason") or "").strip()
        return status == "skipped" and reason in {
            "round_in_progress",
            "blocked_or_stopping",
        }

    last_watch: float | None = None
    fingerprints: dict[str, str] | None = None
    fingerprints_initialized = False
    scope_retry_key: tuple[str, ...] | None = None
    scope_retry_until = 0.0

    async def refresh_fingerprints_after_round() -> None:
        nonlocal fingerprints, fingerprints_initialized
        try:
            latest = await call_worker(read_fingerprints)
        except Exception:
            # A failed post-round read preserves the previous map and never
            # blocks the maintenance loop or the next scheduled check.
            return
        if isinstance(latest, Mapping):
            fingerprints = dict(latest)
            fingerprints_initialized = True

    try:
        if MODEL_STEWARD_STARTUP_DELAY_SECONDS > 0:
            await sleep(MODEL_STEWARD_STARTUP_DELAY_SECONDS)
        next_full_due = clock()

        while not stop_event.is_set():
            try:
                if is_blocked():
                    await sleep(MODEL_STEWARD_BLOCKED_POLL_SECONDS)
                    continue
                now_mono = clock()
                if now_mono >= next_full_due:
                    result = await call_worker(
                        lambda: run_model_steward_check(
                            config_path=config_path,
                            repair_bindings=True,
                            round_budget=MODEL_STEWARD_ROUND_BUDGET,
                            source="background",
                            should_abort=is_blocked,
                            stop_event=stop_event,
                            cancel_checker=cancel_requested,
                        )
                    )
                    if isinstance(result, dict):
                        if not is_terminal_skip_report(result):
                            emit_report(result)
                            next_full_due = clock() + MODEL_STEWARD_INTERVAL_SECONDS
                        else:
                            next_full_due = clock() + MODEL_STEWARD_ERROR_RETRY_SECONDS
                    else:
                        next_full_due = clock() + MODEL_STEWARD_INTERVAL_SECONDS
                    await refresh_fingerprints_after_round()
                    last_watch = clock()
                    continue

                if last_watch is None or now_mono - last_watch >= MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS:
                    current_fp: dict[str, str] | None = None
                    try:
                        current_fp = await call_worker(read_fingerprints)
                    except Exception:
                        # Keep old fingerprints; retry on the next low-frequency tick.
                        current_fp = None
                    watch_state: Mapping[str, Any] | None = None
                    try:
                        watch_state = await call_worker(read_watch_state)
                    except Exception:
                        # W3 state reads are best-effort and must never stop the loop.
                        watch_state = None
                    changed: list[str] = []
                    if current_fp is not None:
                        if not fingerprints_initialized:
                            fingerprints = dict(current_fp)
                            fingerprints_initialized = True
                        else:
                            state_fingerprints = (
                                watch_state.get("providerFingerprints")
                                if isinstance(watch_state, Mapping)
                                else None
                            )
                            changed = unprocessed_changed_provider_ids(
                                fingerprints,
                                current_fp,
                                state_fingerprints,
                            )
                    pending_ids = (
                        list(watch_state.get("pendingProviderIds") or [])
                        if isinstance(watch_state, Mapping)
                        else []
                    )
                    due_ids = (
                        list(watch_state.get("dueProviderIds") or [])
                        if isinstance(watch_state, Mapping)
                        else []
                    )
                    backoff_ids = set(
                        watch_state.get("backoffProviderIds") or []
                    ) if isinstance(watch_state, Mapping) else set()
                    configured_ids: set[str] | None = None
                    if current_fp is not None:
                        configured_ids = set(current_fp)
                    elif fingerprints_initialized and isinstance(fingerprints, Mapping):
                        configured_ids = set(fingerprints)
                    if configured_ids is None:
                        pending_ids = []
                        due_ids = []
                    else:
                        pending_ids = [
                            provider_id
                            for provider_id in pending_ids
                            if provider_id in configured_ids and provider_id not in backoff_ids
                        ]
                        due_ids = [
                            provider_id
                            for provider_id in due_ids
                            if provider_id in configured_ids and provider_id not in backoff_ids
                        ]
                    if changed:
                        scoped_next = _scoped_next_check_at(next_full_due, clock)
                        result = await call_worker(
                            lambda: handle_config_changes(
                                changed,
                                config_path=config_path,
                                next_check_at=scoped_next,
                                should_abort=is_blocked,
                                stop_event=stop_event,
                                cancel_checker=cancel_requested,
                            )
                        )
                        if isinstance(result, dict) and not is_terminal_skip_report(result):
                            emit_report(result)
                        await refresh_fingerprints_after_round()
                        last_watch = clock()
                        continue
                    scope_ids = pending_ids or due_ids
                    if scope_ids:
                        scope_key = tuple(sorted(scope_ids))
                        if scope_retry_key == scope_key and clock() < scope_retry_until:
                            if current_fp is not None:
                                fingerprints = dict(current_fp)
                            last_watch = clock()
                            continue
                        scoped_next = _scoped_next_check_at(next_full_due, clock)
                        result = await call_worker(
                            lambda: run_model_steward_check(
                                config_path=config_path,
                                force_provider_ids=list(scope_ids),
                                repair_bindings=False,
                                round_budget=MODEL_STEWARD_ROUND_BUDGET,
                                source="recheck_due",
                                next_check_at=scoped_next,
                                should_abort=is_blocked,
                                stop_event=stop_event,
                                cancel_checker=cancel_requested,
                            )
                        )
                        if isinstance(result, dict):
                            if not is_terminal_skip_report(result):
                                emit_report(result)
                            reason = str(
                                result.get("reason")
                                or result.get("skippedReason")
                                or ""
                            ).strip()
                            if (
                                str(result.get("status") or "").strip().lower() == "skipped"
                                and reason in {"round_in_progress", "blocked_or_stopping"}
                            ):
                                # Pending entries remain owned by W3; back off the
                                # scope retry so a busy round does not busy-spin.
                                scope_retry_key = scope_key
                                scope_retry_until = clock() + MODEL_STEWARD_BUSY_RETRY_SECONDS
                            else:
                                scope_retry_key = None
                                scope_retry_until = 0.0
                        await refresh_fingerprints_after_round()
                        last_watch = clock()
                        continue
                    if current_fp is not None:
                        fingerprints = dict(current_fp)
                    last_watch = clock()
                    continue

                next_watch_due = last_watch + MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS
                wait_for = min(next_full_due, next_watch_due) - clock()
                await sleep(max(0.01, wait_for))
            except asyncio.CancelledError:
                stop_event.set()
                raise
            except Exception:
                safe_publish({
                    "ok": True,
                    "action": "model_steward_status",
                    "status": "unavailable",
                    "state": "unavailable",
                    "checkedAt": iso_utc(),
                    "lastAttemptAt": iso_utc(),
                    "nextCheckAt": None,
                    "error": "maintenance_loop_error",
                    "budget": _default_budget(),
                    "summary": {
                        "appliedChangeCount": 0,
                        "appliedBindingChangeCount": 0,
                        "providerCount": 0,
                        "proposalCount": 0,
                        "unresolvedCount": 0,
                        "warningCount": 0,
                        "errorCount": 1,
                        "failedComponents": ["loop"],
                    },
                    "changes": [],
                    "bindingChanges": [],
                    "proposals": [],
                    "requiresConfirmation": False,
                    "unresolved": [],
                    "deferred": [],
                    "warnings": [],
                    "providers": [],
                    "errors": [{"component": "loop", "ok": False, "error": "maintenance_loop_error"}],
                    "rollback": [],
                    "report": None,
                })
                try:
                    await sleep(MODEL_STEWARD_ERROR_RETRY_SECONDS)
                except asyncio.CancelledError:
                    stop_event.set()
                    raise
    except asyncio.CancelledError:
        stop_event.set()
        with suppress(asyncio.CancelledError):
            await wait_for_in_flight()
        raise


__all__ = [
    "MODEL_STEWARD_BLOCKED_POLL_SECONDS",
    "MODEL_STEWARD_BUSY_RETRY_SECONDS",
    "MODEL_STEWARD_CONFIG_WATCH_INTERVAL_SECONDS",
    "MODEL_STEWARD_ERROR_RETRY_SECONDS",
    "MODEL_STEWARD_FAILURE_BACKOFF_SECONDS",
    "MODEL_STEWARD_INTERVAL_SECONDS",
    "MODEL_STEWARD_MAX_PROBES_PER_MODEL",
    "MODEL_STEWARD_MAX_PROVIDER_IDS",
    "MODEL_STEWARD_ROUND_BUDGET",
    "MODEL_STEWARD_SHUTDOWN_WAIT_SECONDS",
    "MODEL_STEWARD_STARTUP_DELAY_SECONDS",
    "MODEL_STEWARD_SUCCESS_CACHE_SECONDS",
    "changed_provider_ids",
    "handle_config_changes",
    "is_cancel_requested",
    "iso_utc",
    "load_model_steward_state",
    "maintain_model_steward",
    "notify_model_call_failure",
    "provider_config_fingerprint",
    "read_model_steward_service_state",
    "read_model_steward_status",
    "read_model_steward_watch_state",
    "read_provider_fingerprints",
    "request_provider_recheck_safely",
    "resolve_model_steward_state_dir",
    "resolve_model_steward_state_path",
    "resolve_service_state_path",
    "run_model_steward_check",
    "save_model_steward_report",
    "unprocessed_changed_provider_ids",
]
