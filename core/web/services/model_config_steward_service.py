"""Autonomous configuration steward for configured LLM providers and models.

W3 of the personal-assistant configuration chain. One round:

1. Reads only the operator config's configured providers/models and the derived
   model catalog. Environment variables are never scanned for providers.
2. Verifies each credentialed provider with one representative-model probe
   (``["chat", "tool_calling"]``; W2 derives chat from a successful tool call
   and falls back to a chat call when the tool probe fails).
3. Verifies requested candidate models and active Agent binding models within a
   shared round budget (default 20 real calls) and a per-model per-round cap (3).
4. Enables only providers/models verified healthy now or within the 6-hour
   success cache; pins only explicitly requested observed candidate models.
5. Never disables, deletes, or changes defaults automatically. Those high-risk
   actions are returned as proposals for the assistant/user to confirm.

State lives in an independent derived JSON file next to the config
(``model-steward-state.json``), read-modify-written under a short cross-process
lock. Network probes never run while the state lock is held.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tomllib
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from config.chatgpt_subscription import is_subscription_provider
from config.llm_credentials import resolve_credential_ref
from config.llm_identity import (
    make_model_ref,
    provider_discovery_fingerprint,
    split_model_ref,
    validate_provider_id,
)
from config.llm_provider_registry import pin_llm_model
from config.model_catalog import (
    empty_model_catalog_state,
    load_model_catalog_state,
)
from config.operator_config_transaction import (
    OperatorConfigTransactionError,
    TransactionParticipant,
    append_toml_table,
    apply_operator_config_transaction,
    prepare_operator_config_transaction,
    remove_toml_table_tree,
)
from config.paths import (
    resolve_config_path,
    resolve_model_catalog_state_path,
    resolve_model_steward_state_path,
)
from config.public_config import public_config_hash, read_existing_config_snapshot
from core.infrastructure.atomic_io import atomic_write_json
from core.infrastructure.file_lock import cross_process_file_lock
from core.llm.agent_runtime import normalize_agent_llm_bindings
from core.llm.errors import CHINESE_RATE_LIMIT_PHRASES
from core.web.services.agent_directory_service import list_agents
from core.web.services.model_capability_probe_service import (
    MAX_PROBES_PER_MODEL,
    probe_model_capabilities,
)


MODEL_STEWARD_STATE_SCHEMA_VERSION = 1
SUCCESS_CACHE_SECONDS = 6 * 60 * 60
BACKOFF_STEPS_SECONDS = (15 * 60, 60 * 60, 6 * 60 * 60)
MAX_AUDIT_ENTRIES = 100
MAX_ERROR_TEXT = 240
DEFAULT_ROUND_BUDGET = 20
DEFAULT_CANDIDATE_CAPABILITIES = ("chat", "tool_calling", "reasoning_effort")
PROVIDER_HEALTH_CAPABILITIES = ("chat", "tool_calling")
ROUND_LOCK_FILENAME = "model-steward-round"
ROUND_LOCK_TIMEOUT_SECONDS = 0.0
CORE_CAPABILITIES_ORDER = (
    "chat",
    "tool_calling",
    "reasoning_effort",
    "image_input",
    "context_window",
)
FAILURE_KINDS = frozenset(
    {
        "auth",
        "balance",
        "rate_limit",
        "network",
        "timeout",
        "protocol",
        "model_missing",
        "unsupported",
        "config",
        "busy",
        "unknown",
    }
)

_CAPABILITY_ALIASES = {
    "chat": "chat",
    "conversation": "chat",
    "dialogue": "chat",
    "text": "chat",
    "tool_calling": "tool_calling",
    "tool_call": "tool_calling",
    "toolcalling": "tool_calling",
    "tools": "tool_calling",
    "tool": "tool_calling",
    "function_calling": "tool_calling",
    "reasoning_effort": "reasoning_effort",
    "reasoning": "reasoning_effort",
    "thinking": "reasoning_effort",
    "image_input": "image_input",
    "image": "image_input",
    "vision": "image_input",
    "multimodal": "image_input",
    "context_window": "context_window",
    "context": "context_window",
    "context_length": "context_window",
}

_ABNORMAL_CATALOG_STATUSES = frozenset(
    {"auth_failed", "discovery_failed", "blocked", "protocol_mismatch"}
)
_FAILED_VERIFICATION_STATUSES = frozenset(
    {"failed", "cancelled", "not_tested", "budget_exhausted"}
)

_URL_PATTERN = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_SECRET_HEADER_PATTERN = re.compile(
    r"(?i)\b(authorization|x-api-key|api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|password)"
    r"\s*[:=]\s*[\"']?[^\s,;\"']+"
)
_PENDING_SECRET_PATTERN = re.compile(r"(?i)pending-secret:[A-Za-z0-9_\-]+")
_KNOWN_SECRET_PATTERN = re.compile(
    r"(?i)\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{6,}\b"
    r"|\bgh[pousr]_[A-Za-z0-9]{10,}\b"
    r"|\bxox[baprs]-[A-Za-z0-9-]{8,}\b"
)
_STRUCTURED_HTTP_STATUS_PATTERN = re.compile(
    r"\bHTTP\s+([1-5][0-9]{2})\b"
    r"|['\"]?status_code['\"]?\s*[:=]\s*([1-5][0-9]{2})\b"
    r"|\bcode\s*[=:]\s*([1-5][0-9]{2})\b"
    r"|\bstatus\s*[:=]\s*([1-5][0-9]{2})\b",
    re.IGNORECASE,
)
_LOOSE_HTTP_STATUS_PATTERN = re.compile(r"(?<![0-9])([1-5][0-9]{2})(?![0-9])")
_MODEL_MISSING_MARKERS = (
    "model_not_found",
    "model not found",
    "unknown model",
    "invalid model",
    "no such model",
    "does not exist",
    "model does not exist",
    "model unavailable",
    "unknown model for provider",
    "模型不存在",
    "未知模型",
    "找不到模型",
)
_CONFIG_MARKERS = (
    "missing credential",
    "missing_credential",
    "missing base_url",
    "missing_base_url",
    "configuration_error",
    "configuration error",
    "invalid_provider_target",
    "invalid provider",
    "unknown llm provider",
    "schema v2",
    "missing profile",
    "missing provider",
    "credential_ref",
)
_BALANCE_MARKERS = (
    "insufficient balance",
    "insufficient_balance",
    "insufficient quota",
    "insufficient_quota",
    "insufficient credit",
    "insufficient_credits",
    "credits exhausted",
    "quota",
    "billing",
    "payment required",
    "balance",
    "欠费",
    "余额不足",
    "额度不足",
    "充值",
)
_AUTH_MARKERS = (
    "unauthorized",
    "unauthorised",
    "authentication",
    "auth error",
    "invalid api key",
    "invalid_api_key",
    "api key not valid",
    "incorrect api key",
    "invalid token",
    "missing api key",
    "forbidden",
    "permission denied",
    "access denied",
    "认证失败",
    "鉴权",
)
_UNSUPPORTED_MARKERS = (
    "not support",
    "unsupported",
    "does not support",
    "不支持",
)
_TIMEOUT_MARKERS = (
    "timeout",
    "timed out",
    "time out",
    "deadline exceeded",
    "超时",
)
_BUSY_MARKERS = (
    "probe_busy",
    "another model capability probe is still running",
    "overloaded",
    "over capacity",
    "server is busy",
    "service is busy",
    "temporarily unavailable",
    "service unavailable",
    "too many concurrent",
    "并发",
    "繁忙",
    "暂不可用",
    "busy",
)
_NETWORK_MARKERS = (
    "connection",
    "connecterror",
    "network",
    "getaddrinfo",
    "dns",
    "failed to resolve",
    "resolve host",
    "unreachable",
    "refused",
    "connection reset",
    "remote end closed",
    "peer closed",
    "unexpected eof",
    "ssl",
    "socket",
    "proxy",
    "no route",
    "无法连接",
    "网络",
)
_PROTOCOL_MARKERS = (
    "protocol",
    "schema",
    "decode",
    "json",
    "malformed",
    "invalid response",
    "unexpected response",
    "missing choices",
    "parse",
    "bad request",
    "invalid params",
    "invalid_request",
    "payload_protocol_error",
)
_RATE_LIMIT_MARKERS = (
    "rate limit",
    "rate_limit",
    "ratelimit",
    "too many requests",
    "rate limited",
    "限流",
    "请求过于频繁",
) + tuple(CHINESE_RATE_LIMIT_PHRASES)


# ---------------------------------------------------------------------------
# Basic coercion, sanitization and state helpers
# ---------------------------------------------------------------------------


def _iso_utc(value: datetime) -> str:
    current = value
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    else:
        current = current.astimezone(timezone.utc)
    return current.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_utc(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.replace(microsecond=0)


def _coerce_now(now: Any) -> tuple[datetime, str]:
    if now is None:
        current = datetime.now(timezone.utc)
    elif isinstance(now, datetime):
        current = now
    elif isinstance(now, str):
        parsed = _parse_utc(now)
        if parsed is None:
            raise ValueError("now must be an ISO timestamp or datetime")
        current = parsed
    else:
        raise ValueError("now must be an ISO timestamp or datetime")
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    else:
        current = current.astimezone(timezone.utc)
    current = current.replace(microsecond=0)
    return current, _iso_utc(current)


def _is_cancelled(cancel_checker: Any) -> bool:
    """Best-effort cancellation probe compatible with callables and stop events."""

    if cancel_checker is None:
        return False
    try:
        if callable(cancel_checker):
            value = cancel_checker()
            if isinstance(value, str):
                return bool(value.strip())
            return bool(value)
        event = cancel_checker
        if isinstance(event, (str, bytes, bytearray)):
            return False
        nested = getattr(event, "_vibelution_stop_event", None)
        if nested is not None:
            try:
                is_set = getattr(nested, "is_set", None)
                if callable(is_set):
                    return bool(is_set())
            except Exception:  # noqa: BLE001
                return True
        is_set = getattr(event, "is_set", None)
        if callable(is_set):
            return bool(is_set())
    except Exception:  # noqa: BLE001 - cancellation checks must fail closed
        return True
    return False


def _coerce_round_budget(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return DEFAULT_ROUND_BUDGET
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return DEFAULT_ROUND_BUDGET
    return max(0, min(parsed, DEFAULT_ROUND_BUDGET))


_FINGERPRINT_SECRET_KEYS = frozenset(
    {
        "apikey",
        "apikeys",
        "authorization",
        "authheader",
        "accesstoken",
        "refreshtoken",
        "idtoken",
        "bearer",
        "token",
        "secret",
        "clientsecret",
        "password",
        "passwd",
        "privatekey",
        "cookie",
        "cookies",
        "setcookie",
        "headers",
        "extraheaders",
        "requestheaders",
        "responseheaders",
    }
)


def _fingerprint_key_is_secret(key: Any) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", str(key or "").lower())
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


def _fingerprint_canonical_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 20:
        return "[depth-limit]"
    if isinstance(value, Mapping):
        canonical: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            if _fingerprint_key_is_secret(key):
                continue
            canonical[key] = _fingerprint_canonical_value(item, depth=depth + 1)
        return canonical
    if isinstance(value, (list, tuple)):
        return [
            _fingerprint_canonical_value(item, depth=depth + 1) for item in value
        ]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def provider_config_fingerprint(provider: Mapping[str, Any]) -> str:
    """Stable fingerprint of a provider and every configured model definition.

    Covers endpoint, driver, auth references, protocols, and all model entries
    (upstream id, enabled state, labels, profiles, overrides, etc.) without
    resolving or embedding real credentials.
    """

    if not isinstance(provider, Mapping):
        raise ValueError("provider must be a mapping")
    canonical = _fingerprint_canonical_value(provider)
    encoded = json.dumps(
        canonical,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(f"provider-config:v1:{encoded}".encode("utf-8")).hexdigest()


def _empty_state() -> dict[str, Any]:
    return {
        "schemaVersion": MODEL_STEWARD_STATE_SCHEMA_VERSION,
        "providers": {},
        "models": {},
        "pendingRechecks": {},
        "audit": [],
        "updatedAt": "",
    }


def _sanitize_text(value: Any, *, secrets: tuple[str, ...] | list[str] = (), limit: int = MAX_ERROR_TEXT) -> str:
    text = str(value or "")
    for secret in sorted({str(item) for item in secrets if len(str(item)) >= 4}, key=len, reverse=True):
        text = text.replace(secret, "[redacted]")
    text = _BEARER_PATTERN.sub("[redacted]", text)
    text = _PENDING_SECRET_PATTERN.sub("pending-secret:[redacted]", text)
    text = _SECRET_HEADER_PATTERN.sub("[redacted]", text)
    text = _KNOWN_SECRET_PATTERN.sub("[redacted]", text)

    def _redact_url(match: re.Match[str]) -> str:
        raw = match.group(0)
        trailing = ""
        core = raw.rstrip(".,);]'\"")
        trailing = raw[len(core):]
        try:
            parsed = urlparse(core)
            host = parsed.hostname or "redacted"
            return f"{parsed.scheme or 'https'}://{host}/[redacted]{trailing}"
        except Exception:  # noqa: BLE001 - redaction must never raise
            return f"[redacted-url]{trailing}"

    text = _URL_PATTERN.sub(_redact_url, text)
    text = " ".join(text.strip().split())
    if len(text) > limit:
        if limit <= 3:
            return text[:limit]
        text = f"{text[: limit - 3]}..."
    return text


def _collect_redaction_secrets(providers: dict[str, Any]) -> tuple[str, ...]:
    """Collect configured env/OAuth secrets only for in-memory redaction.

    Values are never persisted, returned, or logged. OAuth tokens are only
    fetched when the subscription credential reports itself configured; an
    unconfigured or expired credential is skipped best-effort.
    """

    secrets: set[str] = set()
    for raw in providers.values():
        if not isinstance(raw, dict):
            continue
        credential_ref = str(raw.get("credential_ref") or "").strip()
        if not credential_ref or credential_ref == "none":
            continue
        try:
            resolution = resolve_credential_ref(credential_ref, resolve_secret=True)
        except Exception:  # noqa: BLE001 - redaction collection must be best-effort
            continue
        secret = str(getattr(resolution, "secret", "") or "").strip()
        if len(secret) >= 4:
            secrets.add(secret)
    return tuple(sorted(secrets, key=len, reverse=True))


def _clean_capability_summary(value: Any, *, secrets: tuple[str, ...] = ()) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict):
        return {}
    summary: dict[str, dict[str, Any]] = {}
    for capability in CORE_CAPABILITIES_ORDER:
        entry = value.get(capability)
        if not isinstance(entry, dict):
            continue
        summary[capability] = {
            "value": str(entry.get("value") or "unknown"),
            "source": str(entry.get("source") or ""),
            "verificationStatus": str(entry.get("verificationStatus") or entry.get("verification_status") or ""),
            "checkedAt": str(entry.get("checkedAt") or entry.get("checked_at") or ""),
            "error": _sanitize_text(entry.get("error") or "", secrets=secrets),
        }
    return summary


def _clean_provider_state(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    result: dict[str, Any] = {}
    for key in (
        "fingerprint",
        "lastCheckedAt",
        "lastSuccessAt",
        "status",
        "failureKind",
        "message",
        "backoffUntil",
        "representativeModel",
    ):
        raw = value.get(key)
        result[key] = str(raw) if isinstance(raw, str) or raw is None else str(raw)
        result[key] = (result[key] or "")[:240]
    try:
        result["consecutiveFailures"] = max(0, int(value.get("consecutiveFailures") or 0))
    except (TypeError, ValueError):
        result["consecutiveFailures"] = 0
    return result


def _clean_model_state(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    result: dict[str, Any] = {}
    for key in (
        "providerFingerprint",
        "lastCheckedAt",
        "lastSuccessAt",
        "failureKind",
        "message",
        "backoffUntil",
    ):
        raw = value.get(key)
        result[key] = str(raw) if isinstance(raw, str) or raw is None else str(raw)
        result[key] = (result[key] or "")[:240]
    try:
        result["consecutiveFailures"] = max(0, int(value.get("consecutiveFailures") or 0))
    except (TypeError, ValueError):
        result["consecutiveFailures"] = 0
    try:
        result["probesUsed"] = max(0, int(value.get("probesUsed") or 0))
    except (TypeError, ValueError):
        result["probesUsed"] = 0
    result["capabilities"] = _clean_capability_summary(value.get("capabilities"))
    return result


def _load_state_file(path: Path, warnings: list[str]) -> dict[str, Any]:
    if not path.exists():
        return _empty_state()
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError:
        warnings.append("state_file_unreadable")
        return _empty_state()
    try:
        payload = json.loads(raw_text)
    except (ValueError, TypeError):
        warnings.append("state_file_corrupted")
        return _empty_state()
    if (
        not isinstance(payload, dict)
        or payload.get("schemaVersion") != MODEL_STEWARD_STATE_SCHEMA_VERSION
        or not isinstance(payload.get("providers", {}), dict)
        or not isinstance(payload.get("models", {}), dict)
        or not isinstance(payload.get("pendingRechecks", {}), dict)
        or not isinstance(payload.get("audit", []), list)
    ):
        warnings.append("state_file_corrupted")
        return _empty_state()
    state = _empty_state()
    providers = payload.get("providers", {})
    for provider_id, entry in providers.items():
        if not isinstance(provider_id, str):
            continue
        cleaned = _clean_provider_state(entry)
        if cleaned is not None:
            state["providers"][provider_id] = cleaned
    models = payload.get("models", {})
    for model_ref, entry in models.items():
        if not isinstance(model_ref, str):
            continue
        cleaned = _clean_model_state(entry)
        if cleaned is not None:
            state["models"][model_ref] = cleaned
    pending = payload.get("pendingRechecks", {})
    for provider_id, entry in pending.items():
        if not isinstance(provider_id, str) or not isinstance(entry, dict):
            continue
        state["pendingRechecks"][provider_id] = {
            "reason": _sanitize_text(entry.get("reason") or "explicit_recheck", limit=200),
            "requestedAt": str(entry.get("requestedAt") or entry.get("requested_at") or "")[:64],
        }
    audit = payload.get("audit", [])
    state["audit"] = [copy.deepcopy(item) for item in audit if isinstance(item, dict)][-MAX_AUDIT_ENTRIES:]
    state["updatedAt"] = str(payload.get("updatedAt") or "")[:64]
    return state


def _save_state_file(path: Path, state: dict[str, Any]) -> tuple[bool, str]:
    try:
        atomic_write_json(path, state, indent=2, sort_keys=True, strict_replace=True)
        return True, ""
    except Exception:  # noqa: BLE001 - keep old state file intact on failure
        return False, "state_file_write_failed"


# ---------------------------------------------------------------------------
# Capability-list and probe outcome helpers
# ---------------------------------------------------------------------------


def _canonical_capabilities(capabilities: list[str] | tuple[str, ...] | set[str]) -> list[str]:
    present = set(capabilities)
    ordered = [cap for cap in CORE_CAPABILITIES_ORDER if cap in present]
    ordered.extend(sorted(present - set(ordered)))
    return ordered


def _normalize_capabilities(
    raw: Any,
    *,
    default: tuple[str, ...] | list[str] = DEFAULT_CANDIDATE_CAPABILITIES,
) -> list[str]:
    if raw is None:
        return _canonical_capabilities(list(default))
    if isinstance(raw, str):
        raw_items: list[Any] = [raw]
    elif isinstance(raw, (list, tuple, set, frozenset)):
        raw_items = list(raw)
    else:
        return _canonical_capabilities(list(default))
    normalized: list[str] = []
    for item in raw_items:
        key = str(item or "").strip().lower()
        canonical = _CAPABILITY_ALIASES.get(key)
        if canonical and canonical not in normalized:
            normalized.append(canonical)
    if not normalized:
        return _canonical_capabilities(list(default))
    return _canonical_capabilities(normalized)


def _merge_capabilities(first: list[str], second: list[str]) -> list[str]:
    merged = list(first)
    for capability in second:
        if capability not in merged:
            merged.append(capability)
    return _canonical_capabilities(merged)


def _estimate_probes(capabilities: list[str]) -> int:
    capset = set(capabilities)
    cost = 0
    if "tool_calling" in capset:
        cost += 1
        if "chat" in capset:
            cost += 1
    elif "chat" in capset:
        cost += 1
    if "image_input" in capset:
        cost += 1
    if "reasoning_effort" in capset:
        cost += 2
    return min(cost, MAX_PROBES_PER_MODEL)


class _RoundBudget:
    def __init__(self, max_calls: int) -> None:
        self.max_calls = max(0, int(max_calls))
        self.used_calls = 0
        self.by_model: dict[str, int] = {}

    @property
    def remaining(self) -> int:
        return max(0, self.max_calls - self.used_calls)

    def can_spend(self, model_ref: str, estimated: int) -> bool:
        estimated = max(0, int(estimated))
        if estimated == 0:
            return True
        if estimated > self.max_calls:
            return False
        if estimated > self.remaining:
            return False
        if self.by_model.get(model_ref, 0) + estimated > MAX_PROBES_PER_MODEL:
            return False
        return True

    def record(self, model_ref: str, used: Any) -> int:
        try:
            amount = int(used)
        except (TypeError, ValueError):
            amount = 0
        amount = max(0, amount)
        self.used_calls += amount
        if model_ref and amount:
            self.by_model[model_ref] = self.by_model.get(model_ref, 0) + amount
        return amount


def _extract_http_status(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return None
        return parsed if 100 <= parsed <= 599 else None
    match = _STRUCTURED_HTTP_STATUS_PATTERN.search(str(value))
    if match:
        for group in match.groups():
            if group:
                return int(group)
    return None


def _http_status_from_message(message: str) -> int | None:
    if not message:
        return None
    match = _STRUCTURED_HTTP_STATUS_PATTERN.search(message)
    if match:
        for group in match.groups():
            if group:
                return int(group)
    for candidate in _LOOSE_HTTP_STATUS_PATTERN.findall(message):
        status = int(candidate)
        if status in {400, 401, 402, 403, 404, 408, 409, 422, 429, 500, 502, 503, 504, 529}:
            return status
    return None


def _classify_failure(
    *,
    error_category: Any = "",
    http_status: Any = None,
    message: Any = "",
    default: str = "unknown",
) -> str:
    """Map probe errors to a stable failureKind."""

    category = str(error_category or "").strip().lower()
    text = str(message or "").strip().lower()
    status = _extract_http_status(http_status)
    if status is None:
        status = _http_status_from_message(text)

    # Hard HTTP status evidence first.
    if status in {401, 403}:
        return "auth"
    if status == 402:
        return "balance"
    if status == 429:
        return "rate_limit"
    if status in {408, 504}:
        return "timeout"
    if status in {500, 502, 503, 529}:
        return "busy"
    if status == 404:
        if any(marker in text for marker in _MODEL_MISSING_MARKERS):
            return "model_missing"
        return "config" if "url" in text or "endpoint" in text else "protocol"

    # Configuration/setup failures should not be confused with upstream auth.
    if category in {"configuration_error", "invalid_provider_target", "config_error", "config"}:
        if any(marker in text for marker in _NETWORK_MARKERS):
            return "network"
        return "config"
    if any(marker in text for marker in ("missing credential", "missing_credential", "missing base_url", "missing_base_url")):
        return "config"

    # Model-not-found evidence can arrive with generic protocol categories.
    if category in {"model_missing", "model_not_found", "unknown_model"}:
        return "model_missing"
    if any(marker in text for marker in _MODEL_MISSING_MARKERS):
        return "model_missing"

    category_map = {
        "auth": "auth",
        "auth_error": "auth",
        "auth_failed": "auth",
        "authentication_error": "auth",
        "unauthorized": "auth",
        "permission_denied": "auth",
        "blocked": "auth",
        "balance": "balance",
        "quota_error": "balance",
        "billing_error": "balance",
        "insufficient_quota": "balance",
        "rate_limit": "rate_limit",
        "rate_limited": "rate_limit",
        "rate_limit_error": "rate_limit",
        "too_many_requests": "rate_limit",
        "network": "network",
        "network_error": "network",
        "connection_error": "network",
        "upstream_unavailable": "network",
        "timeout": "timeout",
        "request_timeout": "timeout",
        "busy": "busy",
        "probe_busy": "busy",
        "overloaded": "busy",
        "server_error": "busy",
        "service_unavailable": "busy",
        "unsupported": "unsupported",
        "capability_error": "unsupported",
        "protocol": "protocol",
        "protocol_mismatch": "protocol",
        "provider_protocol_error": "protocol",
        "payload_protocol_error": "protocol",
        "tool_protocol_error": "protocol",
        "context_length_error": "unsupported",
        "empty_content_error": "protocol",
    }
    if category in category_map:
        mapped = category_map[category]
        if mapped == "protocol" and any(marker in text for marker in _UNSUPPORTED_MARKERS):
            return "unsupported"
        return mapped

    if any(marker in text for marker in _CONFIG_MARKERS):
        return "config"
    if any(marker in text for marker in _BALANCE_MARKERS):
        return "balance"
    if any(marker in text for marker in _RATE_LIMIT_MARKERS):
        return "rate_limit"
    if any(marker in text for marker in _AUTH_MARKERS):
        return "auth"
    if any(marker in text for marker in _UNSUPPORTED_MARKERS):
        return "unsupported"
    if any(marker in text for marker in _TIMEOUT_MARKERS):
        return "timeout"
    if any(marker in text for marker in _BUSY_MARKERS):
        return "busy"
    if any(marker in text for marker in _NETWORK_MARKERS):
        return "network"
    if any(marker in text for marker in _PROTOCOL_MARKERS):
        return "protocol"
    return default if default in FAILURE_KINDS else "unknown"


def _normalize_probe_result(
    raw: Any,
    *,
    fallback_probes: int,
    secrets: tuple[str, ...],
) -> dict[str, Any]:
    result = raw if isinstance(raw, dict) else {}
    capabilities = result.get("capabilities") if isinstance(result.get("capabilities"), dict) else {}
    summary: dict[str, dict[str, Any]] = {}
    for capability in CORE_CAPABILITIES_ORDER:
        entry = capabilities.get(capability)
        if not isinstance(entry, dict):
            continue
        summary[capability] = {
            "value": str(entry.get("value") or "unknown"),
            "source": str(entry.get("source") or ""),
            "verificationStatus": str(
                entry.get("verificationStatus") or entry.get("verification_status") or ""
            ),
            "checkedAt": str(entry.get("checkedAt") or entry.get("checked_at") or ""),
            "error": _sanitize_text(entry.get("error") or "", secrets=secrets),
            "errorCategory": str(
                entry.get("errorCategory")
                or entry.get("error_category")
                or entry.get("category")
                or ""
            ),
            "httpStatus": entry.get("httpStatus") if entry.get("httpStatus") is not None else entry.get("http_status"),
        }
    has_probes_key = isinstance(raw, dict) and "probesUsed" in raw
    used_value = result.get("probesUsed") if has_probes_key else None
    if isinstance(used_value, bool) or used_value is None:
        try:
            used = max(0, min(int(fallback_probes), MAX_PROBES_PER_MODEL))
        except (TypeError, ValueError):
            used = 0
    else:
        try:
            used = max(0, int(used_value))
        except (TypeError, ValueError):
            used = 0
    if raw is None:
        used = 0
    error_text = _sanitize_text(
        result.get("error") or result.get("message") or "",
        secrets=secrets,
    )
    error_category = str(
        result.get("errorCategory")
        or result.get("error_category")
        or result.get("category")
        or ""
    )
    raw_status = result.get("httpStatus") if result.get("httpStatus") is not None else result.get("http_status")
    reported_ok = result.get("ok") if isinstance(result.get("ok"), bool) else None
    return {
        "called": True,
        "deferred": False,
        "reason": "",
        "probesUsed": used,
        "reportedOk": reported_ok,
        "error": error_text,
        "errorCategory": error_category,
        "httpStatus": _extract_http_status(raw_status),
        "capabilities": summary,
        "providerFingerprint": str(
            result.get("providerFingerprint") or result.get("provider_fingerprint") or ""
        ),
        "cancelled": bool(result.get("cancelled")),
        "raisedValueError": False,
    }


def _probe_used_fallback(estimate: int) -> int:
    return max(0, min(int(estimate), MAX_PROBES_PER_MODEL))


def _invoke_probe(
    *,
    budget: _RoundBudget,
    model_ref_key: str,
    provider_id: str,
    model_ref: str,
    capabilities: list[str],
    estimate: int,
    config_path: Path,
    catalog_path: Path,
    secrets: tuple[str, ...],
    cancel_checker: Any = None,
) -> dict[str, Any]:
    if not budget.can_spend(model_ref_key, estimate):
        return {
            "called": False,
            "deferred": True,
            "reason": "insufficient_round_budget",
            "requiredProbes": estimate,
            "remainingBudget": budget.remaining,
            "probesUsed": 0,
            "reportedOk": None,
            "error": "",
            "errorCategory": "",
            "httpStatus": None,
            "capabilities": {},
            "providerFingerprint": "",
            "cancelled": False,
            "raisedValueError": False,
        }
    raised_value_error = False
    try:
        raw = probe_model_capabilities(
            provider_id,
            model_ref,
            capabilities=list(capabilities),
            config_path=config_path,
            catalog_path=catalog_path,
            cancel_checker=cancel_checker,
        )
    except ValueError as exc:
        raised_value_error = True
        raw = {
            "ok": False,
            "error": str(exc) or "invalid probe target",
            "errorCategory": "configuration_error",
            "probesUsed": 0,
            "capabilities": {},
        }
    except Exception as exc:  # noqa: BLE001 - defensive probe boundary
        status = getattr(exc, "status_code", None)
        raw = {
            "ok": False,
            "error": str(exc) or type(exc).__name__,
            "errorCategory": str(getattr(exc, "category", "") or ""),
            "httpStatus": status,
            "probesUsed": 0,
            "capabilities": {},
        }
    normalized = _normalize_probe_result(
        raw,
        fallback_probes=_probe_used_fallback(estimate),
        secrets=secrets,
    )
    normalized["raisedValueError"] = raised_value_error
    used = budget.record(model_ref_key, normalized.get("probesUsed", 0))
    normalized["probesUsed"] = used
    return normalized


def _capability_source(entry: dict[str, Any]) -> str:
    return str(entry.get("source") or "").strip().lower()


def _capability_verification(entry: dict[str, Any]) -> str:
    return str(
        entry.get("verificationStatus")
        or entry.get("verification_status")
        or ""
    ).strip().lower()


def _capability_value(entry: dict[str, Any]) -> str:
    return str(entry.get("value") or "unknown").strip().lower()


def _runtime_verified_supported(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    if _capability_value(entry) != "supported":
        return False
    if _capability_source(entry) != "runtime_probe":
        return False
    if _capability_verification(entry) != "verified":
        return False
    # A runtime-verified success must not carry an error payload/category.
    if str(entry.get("error") or "").strip():
        return False
    if str(entry.get("errorCategory") or entry.get("error_category") or "").strip():
        return False
    return True


def _runtime_verified_unsupported(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    return (
        _capability_value(entry) == "unsupported"
        and _capability_source(entry) == "runtime_probe"
        and _capability_verification(entry) == "verified"
    )


def _capability_failure_details(
    entry: dict[str, Any],
    *,
    default_kind: str,
    secrets: tuple[str, ...],
    fallback_category: Any = "",
    fallback_status: Any = None,
    fallback_error: Any = "",
    unverified_reason: str = "",
) -> tuple[str, str]:
    entry_error = _sanitize_text(entry.get("error") or "", secrets=secrets)
    fallback_text = _sanitize_text(fallback_error or "", secrets=secrets)
    error = entry_error or fallback_text
    category = entry.get("errorCategory") or entry.get("error_category") or fallback_category or ""
    status = (
        entry.get("httpStatus")
        if entry.get("httpStatus") is not None
        else entry.get("http_status")
        if entry.get("http_status") is not None
        else fallback_status
    )
    value = _capability_value(entry) if isinstance(entry, dict) else "unknown"
    kind = _classify_failure(
        error_category=category,
        http_status=status,
        message=error,
        default=default_kind if default_kind in FAILURE_KINDS else "unknown",
    )
    if not error:
        if value == "unsupported":
            error = "capability_unsupported"
        elif unverified_reason:
            error = unverified_reason
        elif value == "unknown":
            error = "capability_unverified"
        else:
            error = kind
    return kind, _sanitize_text(error, secrets=secrets)


def _merged_failure_entry(
    capabilities: dict[str, Any],
    preferred_keys: list[str],
) -> dict[str, Any]:
    """Merge error hints across preferred/requested capabilities in order."""

    ordered: list[str] = []
    for key in preferred_keys:
        if key and key not in ordered:
            ordered.append(key)
    for key in CORE_CAPABILITIES_ORDER:
        if key not in ordered:
            ordered.append(key)
    for key in capabilities:
        if str(key) not in ordered:
            ordered.append(str(key))
    merged: dict[str, Any] = {}
    primary_entry: dict[str, Any] | None = None
    for key in ordered:
        entry = capabilities.get(key)
        if not isinstance(entry, dict):
            continue
        if primary_entry is None:
            primary_entry = entry
            merged.update(entry)
            continue
        if not str(merged.get("error") or "").strip() and str(entry.get("error") or "").strip():
            merged["error"] = entry.get("error")
        if not (merged.get("errorCategory") or merged.get("error_category")):
            category = entry.get("errorCategory") or entry.get("error_category")
            if category:
                merged["errorCategory"] = category
        if merged.get("httpStatus") is None and merged.get("http_status") is None:
            status = entry.get("httpStatus") if entry.get("httpStatus") is not None else entry.get("http_status")
            if status is not None:
                merged["httpStatus"] = status
    return merged


def _probe_outcome_cancelled(
    normalized: dict[str, Any],
    requested_caps: list[str] | None = None,
    *,
    cancel_checker: Any = None,
) -> bool:
    if _is_cancelled(cancel_checker):
        return True
    if normalized.get("cancelled") is True:
        return True
    error_text = str(normalized.get("error") or "").strip().lower()
    error_category = str(normalized.get("errorCategory") or "").strip().lower()
    if error_text == "cancelled" or error_category == "cancelled":
        return True
    capabilities = normalized.get("capabilities") if isinstance(normalized.get("capabilities"), dict) else {}
    keys = list(requested_caps or []) + [key for key in capabilities if key not in (requested_caps or [])]
    for key in keys:
        entry = capabilities.get(key)
        if isinstance(entry, dict) and _capability_verification(entry) == "cancelled":
            return True
    return False


def _evaluate_provider_probe(normalized: dict[str, Any], *, secrets: tuple[str, ...]) -> tuple[bool, str, str]:
    """Return (healthy, failure_kind, sanitized_message).

    Only this round's runtime probe evidence can make a provider healthy. A
    declared/catalog fallback (even with value=supported) is never healthy.
    """

    error = normalized.get("error") or ""
    reported_ok = normalized.get("reportedOk")
    capabilities = normalized.get("capabilities")
    if error or reported_ok is False:
        kind = _classify_failure(
            error_category=normalized.get("errorCategory"),
            http_status=normalized.get("httpStatus"),
            message=error,
            default="unknown",
        )
        message = _sanitize_text(error or kind, secrets=secrets)
        return False, kind, message

    if not isinstance(capabilities, dict) or not capabilities:
        kind = _classify_failure(
            error_category=normalized.get("errorCategory"),
            http_status=normalized.get("httpStatus"),
            message="",
            default="unknown",
        )
        return False, kind, _sanitize_text(
            normalized.get("error") or "capability_unverified", secrets=secrets
        )

    chat = capabilities.get("chat") if isinstance(capabilities.get("chat"), dict) else None
    if _runtime_verified_supported(chat):
        return True, "", "ok"

    chat_value = _capability_value(chat) if isinstance(chat, dict) else "unknown"
    if (
        isinstance(chat, dict)
        and chat_value == "unsupported"
        and _capability_source(chat) == "runtime_probe"
        and _capability_verification(chat) == "verified"
    ):
        failure_entry = dict(chat)
        default_kind = "unsupported"
    else:
        failure_entry = _merged_failure_entry(capabilities, ["chat", "tool_calling"])
        default_kind = "unsupported" if chat_value == "unsupported" else "unknown"
    kind, message = _capability_failure_details(
        failure_entry,
        default_kind=default_kind,
        secrets=secrets,
        fallback_category=normalized.get("errorCategory"),
        fallback_status=normalized.get("httpStatus"),
        fallback_error=normalized.get("error"),
        unverified_reason="runtime_probe_verification_missing",
    )
    return False, kind, message


_RUNTIME_REQUIRED_CAPABILITIES = frozenset({"chat", "tool_calling", "image_input"})
_DECLARED_ALLOWED_CAPABILITIES = frozenset({"reasoning_effort"})


def _capability_is_clean_supported(entry: dict[str, Any], *, sources: frozenset[str], verifications: frozenset[str]) -> bool:
    if not isinstance(entry, dict):
        return False
    if _capability_value(entry) != "supported":
        return False
    if _capability_source(entry) not in sources:
        return False
    if _capability_verification(entry) not in verifications:
        return False
    if str(entry.get("error") or "").strip():
        return False
    if str(entry.get("errorCategory") or entry.get("error_category") or "").strip():
        return False
    return True


def _context_window_value_valid(entry: dict[str, Any]) -> bool:
    raw = entry.get("value")
    if isinstance(raw, bool) or raw is None:
        return False
    if isinstance(raw, (int, float)):
        return raw > 0
    if isinstance(raw, str):
        text = raw.strip()
        if not text or text.lower() in {"unknown", "unsupported", "none", "null"}:
            return False
        try:
            return float(text.replace(",", "")) > 0
        except ValueError:
            return False
    return False


def _capability_satisfies_request(capability: str, entry: Any) -> bool:
    """Whether one capability result proves the requested capability is usable.

    chat/tool_calling/image_input require this round's runtime_probe/verified/
    supported evidence. reasoning_effort may be declared supported by config
    or model catalog (never unsupported/unknown/failed). context_window allows
    a declared positive numeric value from a known source.
    """

    if not isinstance(entry, dict):
        return False
    cap = str(capability or "").strip().lower()
    if cap in _RUNTIME_REQUIRED_CAPABILITIES:
        return _runtime_verified_supported(entry)
    if cap in _DECLARED_ALLOWED_CAPABILITIES:
        if _runtime_verified_supported(entry):
            return True
        return _capability_is_clean_supported(
            entry,
            sources=frozenset({"config_declared", "model_catalog"}),
            verifications=frozenset({"declared", "verified"}),
        )
    if cap == "context_window":
        if str(entry.get("error") or "").strip():
            return False
        if str(entry.get("errorCategory") or entry.get("error_category") or "").strip():
            return False
        source = _capability_source(entry)
        verification = _capability_verification(entry)
        if not source or source == "unknown":
            return False
        if verification in _FAILED_VERIFICATION_STATUSES or verification in {"unverified", "unknown", "stale"}:
            return False
        return _context_window_value_valid(entry)
    # Unknown future capabilities fail closed unless runtime-verified.
    return _runtime_verified_supported(entry)


def _normalize_requested_capabilities(requested_caps: list[str] | None) -> list[str]:
    requested: list[str] = []
    for raw in requested_caps or []:
        key = str(raw or "").strip().lower()
        if key and key not in requested:
            requested.append(key)
    return requested or ["chat"]


def _capability_cache_covers(
    requested_caps: list[str] | tuple[str, ...] | set[str] | None,
    capabilities: Any,
) -> bool:
    """Whether cached capability evidence covers every current request."""

    if not isinstance(capabilities, dict) or not capabilities:
        return False
    requested = _normalize_requested_capabilities(list(requested_caps or []))
    return all(
        _capability_satisfies_request(capability, capabilities.get(capability))
        for capability in requested
    )


def _evaluate_model_probe(
    normalized: dict[str, Any],
    requested_caps: list[str],
    strict_caps: list[str] | None = None,
    *,
    secrets: tuple[str, ...],
) -> tuple[bool, str, str]:
    """Return (call_ok, failure_kind, sanitized_message) for one model probe.

    Only ``strict_caps`` (default: all requested caps, for compatibility) are
    hard requirements: chat/tool_calling/image_input require runtime_probe/
    verified/supported this round; reasoning_effort allows declared config/
    catalog supported; context_window allows a declared positive numeric
    value. Probe-only capabilities outside strict_caps are recorded but their
    unknown/unverified/unsupported results never fail the probe.
    """

    error = normalized.get("error") or ""
    reported_ok = normalized.get("reportedOk")
    capabilities = normalized.get("capabilities")
    requested = _normalize_requested_capabilities(requested_caps)
    strict = _normalize_requested_capabilities(
        strict_caps if strict_caps is not None else requested
    )

    if error or reported_ok is False:
        kind = _classify_failure(
            error_category=normalized.get("errorCategory"),
            http_status=normalized.get("httpStatus"),
            message=error,
            default="unknown",
        )
        return False, kind, _sanitize_text(error or kind, secrets=secrets)

    if not isinstance(capabilities, dict) or not capabilities:
        kind = _classify_failure(
            error_category=normalized.get("errorCategory"),
            http_status=normalized.get("httpStatus"),
            message="",
            default="unknown",
        )
        return False, kind, _sanitize_text(
            normalized.get("error") or "runtime_probe_verification_missing", secrets=secrets
        )

    # Any strict capability with unsupported evidence fails before success.
    for capability in strict:
        entry = capabilities.get(capability)
        if isinstance(entry, dict) and _capability_value(entry) == "unsupported":
            kind, message = _capability_failure_details(
                entry,
                default_kind="unsupported",
                secrets=secrets,
                fallback_category=normalized.get("errorCategory"),
                fallback_status=normalized.get("httpStatus"),
                fallback_error=normalized.get("error"),
                unverified_reason="capability_unsupported",
            )
            return False, kind, message

    for capability in strict:
        entry = capabilities.get(capability)
        if isinstance(entry, dict) and _capability_satisfies_request(capability, entry):
            continue
        failure_entry = entry if isinstance(entry, dict) else {}
        failure_value = _capability_value(failure_entry) if failure_entry else "unknown"
        default_kind = "unsupported" if failure_value == "unsupported" else "unknown"
        kind, message = _capability_failure_details(
            failure_entry,
            default_kind=default_kind,
            secrets=secrets,
            fallback_category=normalized.get("errorCategory"),
            fallback_status=normalized.get("httpStatus"),
            fallback_error=normalized.get("error"),
            unverified_reason="runtime_probe_verification_missing",
        )
        return False, kind, message

    return True, "", "ok"


# ---------------------------------------------------------------------------
# Config/model/agent inspection helpers
# ---------------------------------------------------------------------------


def _at(config: Any, path: tuple[str, ...], default: Any = None) -> Any:
    node = config
    for part in path:
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def _select_representative_key(provider_raw: dict[str, Any]) -> str:
    models = provider_raw.get("models") if isinstance(provider_raw.get("models"), dict) else {}
    keys = [str(key) for key, entry in models.items() if isinstance(entry, dict)]
    for key in keys:
        entry = models[key]
        if entry.get("enabled", True) is True:
            return key
    return keys[0] if keys else ""


def _provider_credential_status(provider_raw: dict[str, Any]) -> dict[str, Any]:
    """Classify credential availability without resolving secrets for output."""

    if is_subscription_provider(provider_raw):
        return {
            "credentialReady": True,
            "state": "ok",
            "subscription": True,
            "message": "",
        }
    credential_ref = str(provider_raw.get("credential_ref") or "").strip()
    auth_kind = str(provider_raw.get("auth_kind") or "api_key").strip().lower()
    if "requires_credential" in provider_raw:
        requires = bool(provider_raw.get("requires_credential"))
    else:
        requires = auth_kind != "none"
    if auth_kind == "none" and "requires_credential" not in provider_raw:
        requires = False
    if credential_ref and credential_ref != "none":
        try:
            resolution = resolve_credential_ref(credential_ref, resolve_secret=False)
        except ValueError:
            return {
                "credentialReady": False,
                "state": "config_error",
                "subscription": False,
                "message": "invalid_credential_ref",
            }
        if requires and resolution.state != "configured":
            return {
                "credentialReady": False,
                "state": "missing_credential",
                "subscription": False,
                "message": "missing_credential",
            }
        return {
            "credentialReady": True,
            "state": "ok",
            "subscription": False,
            "message": "",
        }
    if requires:
        return {
            "credentialReady": False,
            "state": "config_error",
            "subscription": False,
            "message": "missing_credential_ref",
        }
    return {
        "credentialReady": True,
        "state": "ok",
        "subscription": False,
        "message": "",
    }


def _resolve_model_lookup(
    provider_raw: dict[str, Any],
    catalog_provider: dict[str, Any],
    provider_fingerprint: str,
    lookup: str,
) -> dict[str, Any]:
    models = provider_raw.get("models") if isinstance(provider_raw.get("models"), dict) else {}
    catalog_models = (
        catalog_provider.get("models") if isinstance(catalog_provider.get("models"), dict) else {}
    )
    configured_key = ""
    configured_entry: dict[str, Any] = {}
    if lookup in models and isinstance(models.get(lookup), dict):
        configured_key = lookup
        configured_entry = models[lookup]
    else:
        for key, entry in models.items():
            if isinstance(entry, dict) and str(entry.get("upstream_id") or "").strip() == lookup:
                configured_key = str(key)
                configured_entry = entry
                break
    observed_key = ""
    observed_entry: dict[str, Any] = {}
    if lookup in catalog_models and isinstance(catalog_models.get(lookup), dict):
        observed_key = lookup
        observed_entry = catalog_models[lookup]
    else:
        for key, entry in catalog_models.items():
            if isinstance(entry, dict) and str(entry.get("upstreamId") or "").strip() == lookup:
                observed_key = str(key)
                observed_entry = entry
                break
    canonical_key = configured_key or observed_key or lookup
    observed_eligible = False
    observed_reason = ""
    if observed_entry:
        availability = str(observed_entry.get("availability") or "").strip().lower()
        upstream_id = str(observed_entry.get("upstreamId") or "").strip()
        catalog_stale = bool(catalog_provider.get("catalogStale")) if isinstance(catalog_provider, dict) else False
        catalog_fp = str(catalog_provider.get("providerFingerprint") or "").strip() if isinstance(catalog_provider, dict) else ""
        catalog_status = str(catalog_provider.get("status") or "").strip().lower() if isinstance(catalog_provider, dict) else ""
        if availability != "observed":
            observed_reason = "observed_not_available"
        elif not upstream_id:
            observed_reason = "observed_missing_upstream_id"
        elif catalog_stale:
            observed_reason = "observed_catalog_stale"
        elif catalog_status in _ABNORMAL_CATALOG_STATUSES:
            observed_reason = "observed_provider_abnormal"
        elif catalog_fp and provider_fingerprint and catalog_fp != provider_fingerprint:
            observed_reason = "observed_fingerprint_mismatch"
        else:
            observed_eligible = True
    return {
        "lookup": lookup,
        "modelKey": canonical_key,
        "configured": bool(configured_key),
        "configuredKey": configured_key,
        "configuredEntry": configured_entry,
        "observed": bool(observed_entry),
        "observedKey": observed_key,
        "observedEntry": observed_entry,
        "observedEligible": observed_eligible,
        "observedReason": observed_reason,
        "upstreamId": str(
            configured_entry.get("upstream_id")
            or observed_entry.get("upstreamId")
            or canonical_key
        ).strip(),
        "label": str(
            configured_entry.get("label")
            or observed_entry.get("label")
            or canonical_key
        ).strip(),
    }


def _catalog_capability_summary(catalog_model: dict[str, Any], *, secrets: tuple[str, ...] = ()) -> dict[str, dict[str, Any]]:
    if not isinstance(catalog_model, dict):
        return {}
    capabilities = catalog_model.get("capabilities")
    if not isinstance(capabilities, dict):
        return {}
    summary: dict[str, dict[str, Any]] = {}
    for capability in CORE_CAPABILITIES_ORDER:
        entry = capabilities.get(capability)
        if not isinstance(entry, dict):
            continue
        value = entry.get("value")
        if value is None:
            value = entry.get("capability_status")
        summary[capability] = {
            "value": str(value or "unknown"),
            "source": str(entry.get("source") or entry.get("capability_source") or ""),
            "verificationStatus": str(
                entry.get("verification_status")
                or entry.get("verificationStatus")
                or ""
            ),
            "checkedAt": str(entry.get("checked_at") or entry.get("checkedAt") or ""),
            "error": _sanitize_text(entry.get("error") or "", secrets=secrets),
        }
    return summary


def _safe_model_ref(provider_id: str, model_key: str) -> str:
    try:
        return make_model_ref(provider_id, model_key)
    except ValueError:
        return ""


def _parse_model_ref(value: Any) -> tuple[str, str] | None:
    ref = str(value or "").strip()
    if not ref:
        return None
    try:
        provider_id, model_key = split_model_ref(ref)
    except ValueError:
        return None
    return provider_id, model_key


def _parse_candidates_argument(candidates: Any, warnings: list[str], *, secrets: tuple[str, ...]) -> list[dict[str, Any]]:
    if candidates is None:
        return []
    if isinstance(candidates, dict):
        candidates = [candidates]
    if not isinstance(candidates, (list, tuple)):
        warnings.append("candidates_argument_invalid")
        return []
    parsed: list[dict[str, Any]] = []
    for item in candidates:
        if not isinstance(item, dict):
            warnings.append("candidate_entry_invalid")
            continue
        provider_id = str(item.get("providerId") or item.get("provider_id") or "").strip()
        model_ref = str(item.get("modelRef") or item.get("model_ref") or item.get("modelId") or item.get("model_id") or "").strip()
        if not model_ref:
            warnings.append("candidate_model_ref_missing")
            continue
        ref_parts = _parse_model_ref(model_ref)
        if ref_parts is None:
            warnings.append(f"candidate_model_ref_invalid:{_sanitize_text(model_ref, secrets=secrets, limit=120)}")
            continue
        ref_provider, ref_key = ref_parts
        if provider_id and provider_id != ref_provider:
            warnings.append(f"candidate_provider_mismatch:{_sanitize_text(model_ref, secrets=secrets, limit=120)}")
            continue
        has_capabilities_field = "capabilities" in item or "capability" in item
        raw_capabilities = (
            item.get("capabilities") if "capabilities" in item else item.get("capability")
        )
        explicit_capabilities = bool(
            has_capabilities_field
            and raw_capabilities is not None
            and not (isinstance(raw_capabilities, str) and not raw_capabilities.strip())
            and not (isinstance(raw_capabilities, (list, tuple, set)) and len(raw_capabilities) == 0)
        )
        capabilities = _normalize_capabilities(
            raw_capabilities,
            default=DEFAULT_CANDIDATE_CAPABILITIES,
        )
        strict_capabilities = capabilities if explicit_capabilities else ["chat"]
        parsed.append(
            {
                "providerId": ref_provider,
                "modelRef": f"{ref_provider}/{ref_key}",
                "lookup": ref_key,
                "capabilities": capabilities,
                "strictCapabilities": _canonical_capabilities(strict_capabilities),
                "explicitCapabilities": explicit_capabilities,
                "raw": item,
            }
        )
    return parsed


def _parse_force_provider_ids(force_provider_ids: Any, warnings: list[str]) -> set[str]:
    if force_provider_ids is None:
        return set()
    if isinstance(force_provider_ids, str):
        raw_items: list[Any] = [item for item in re.split(r"[,\s]+", force_provider_ids) if item.strip()]
    elif isinstance(force_provider_ids, (list, tuple, set, frozenset)):
        raw_items = list(force_provider_ids)
    else:
        warnings.append("force_provider_ids_invalid")
        return set()
    forced: set[str] = set()
    for raw in raw_items:
        value = str(raw or "").strip()
        if not value:
            continue
        try:
            forced.add(validate_provider_id(value))
        except ValueError:
            warnings.append(f"invalid_forced_provider_id:{_sanitize_text(value, limit=80)}")
    return forced


# ---------------------------------------------------------------------------
# Transaction commit helper
# ---------------------------------------------------------------------------


def _rollback_info(operation_id: str, manifest_path: str) -> dict[str, Any]:
    manifest = str(manifest_path or "")
    backup_dir = str(Path(manifest).parent) if manifest else ""
    before_backup = (
        str(Path(backup_dir) / f"operator-config-transaction-{operation_id}.before.bin")
        if backup_dir and operation_id
        else ""
    )
    after_backup = (
        str(Path(backup_dir) / f"operator-config-transaction-{operation_id}.after.bin")
        if backup_dir and operation_id
        else ""
    )
    return {
        "method": "operator_config_transaction",
        "operationId": operation_id,
        "manifestPath": manifest,
        "backupId": operation_id,
        "beforeBackup": before_backup,
        "afterBackup": after_backup,
        "description": (
            "Restore the operator config from the transaction before backup using "
            "the transaction manifest."
        ),
    }


def _commit_provider_changes(
    *,
    config_path: Path,
    provider_id: str,
    expected_fingerprint: str,
    enable_provider: bool,
    enable_model_key: str,
    pins: list[dict[str, Any]],
    reason_provider: str,
    reason_model: str,
    now_iso: str,
    secrets: tuple[str, ...],
) -> dict[str, Any]:
    failure_base = {
        "ok": False,
        "changes": [],
        "audit": [],
        "error": "",
        "message": "",
        "operationId": "",
        "manifestPath": "",
        "hash": "",
        "status": "failed",
    }
    try:
        fresh = read_existing_config_snapshot(config_path)
    except Exception as exc:  # noqa: BLE001
        return {
            **failure_base,
            "error": "config_read_failed",
            "message": _sanitize_text(str(exc) or "config read failed", secrets=secrets),
        }
    providers = _at(fresh, ("llm", "providers"))
    if not isinstance(providers, dict) or provider_id not in providers or not isinstance(providers.get(provider_id), dict):
        return {
            **failure_base,
            "error": "provider_missing",
            "message": "provider is no longer configured",
        }
    before_provider = providers[provider_id]
    try:
        fresh_fingerprint = provider_config_fingerprint(before_provider)
    except Exception:  # noqa: BLE001
        fresh_fingerprint = ""
    if not expected_fingerprint or fresh_fingerprint != expected_fingerprint:
        return {
            **failure_base,
            "conflict": True,
            "deferred": True,
            "status": "conflict",
            "error": "provider_config_changed",
            "message": "provider configuration changed while probing; commit aborted",
            "expectedFingerprint": expected_fingerprint,
            "freshFingerprint": fresh_fingerprint,
        }
    candidate = copy.deepcopy(fresh)
    try:
        candidate_provider = _at(candidate, ("llm", "providers", provider_id))
        if not isinstance(candidate_provider, dict):
            raise ValueError("provider missing")
        planned: list[dict[str, Any]] = []

        if enable_provider and before_provider.get("enabled") is not True:
            candidate_provider["enabled"] = True
            planned.append(
                {
                    "action": "enable_provider",
                    "providerId": provider_id,
                    "modelRef": "",
                    "target": provider_id,
                    "before": {"enabled": before_provider.get("enabled") is True},
                    "after": {"enabled": True},
                    "reason": reason_provider,
                }
            )

        models_before = (
            before_provider.get("models") if isinstance(before_provider.get("models"), dict) else {}
        )
        models_candidate = candidate_provider.setdefault("models", {})
        if not isinstance(models_candidate, dict):
            raise ValueError("provider models must be an object")
        if enable_model_key:
            model_before = models_before.get(enable_model_key)
            model_candidate = models_candidate.get(enable_model_key)
            if isinstance(model_before, dict) and isinstance(model_candidate, dict):
                if model_before.get("enabled", True) is not True:
                    model_candidate["enabled"] = True
                    model_ref = _safe_model_ref(provider_id, enable_model_key)
                    planned.append(
                        {
                            "action": "enable_model",
                            "providerId": provider_id,
                            "modelRef": model_ref,
                            "target": model_ref,
                            "modelKey": enable_model_key,
                            "before": {"enabled": model_before.get("enabled", True) is True},
                            "after": {"enabled": True},
                            "reason": reason_model,
                        }
                    )

        pinned_keys: set[str] = set()
        for pin in pins:
            model_key = str(pin.get("modelKey") or "").strip()
            if not model_key:
                continue
            if model_key in pinned_keys:
                continue
            if isinstance(models_before.get(model_key), dict):
                # Already configured (perhaps by another writer); do not duplicate work.
                continue
            current_candidate_models = (
                _at(candidate, ("llm", "providers", provider_id, "models"), {})
            )
            if isinstance(current_candidate_models, dict) and isinstance(
                current_candidate_models.get(model_key), dict
            ):
                # A previous pin in this same transaction already added this model.
                continue
            pinned_keys.add(model_key)
            upstream_id = str(pin.get("upstreamId") or "").strip()
            if not upstream_id:
                raise ValueError("pin requires upstream_id")
            candidate = pin_llm_model(
                candidate,
                provider_id,
                upstream_id=upstream_id,
                label=str(pin.get("label") or upstream_id),
                model_key=model_key,
            )
            candidate_provider = _at(candidate, ("llm", "providers", provider_id))
            if not isinstance(candidate_provider, dict):
                raise ValueError("provider missing after pin")
            pinned_entry = (candidate_provider.get("models") or {}).get(model_key)
            if not isinstance(pinned_entry, dict):
                raise ValueError("pinned model missing after pin")
            model_ref = _safe_model_ref(provider_id, model_key)
            planned.append(
                {
                    "action": "pin_model",
                    "providerId": provider_id,
                    "modelRef": model_ref,
                    "target": model_ref,
                    "modelKey": model_key,
                    "upstreamId": upstream_id,
                    "before": {"configured": False, "observed": True},
                    "after": {
                        "configured": True,
                        "enabled": pinned_entry.get("enabled", True) is True,
                    },
                    "reason": "requested_candidate_verified",
                }
            )

        if not planned:
            return {
                "ok": True,
                "changes": [],
                "audit": [],
                "error": "",
                "message": "",
                "operationId": "",
                "manifestPath": "",
                "hash": "",
                "status": "noop",
                "noop": True,
            }

        def mutate_text(text: str) -> str:
            updated = remove_toml_table_tree(text, ("llm", "providers", provider_id))
            provider_values = _at(candidate, ("llm", "providers", provider_id))
            if not isinstance(provider_values, dict):
                raise ValueError("provider candidate missing")
            updated = append_toml_table(updated, ("llm", "providers", provider_id), provider_values)
            if tomllib.loads(updated) != candidate:
                raise ValueError("unexpected config mutation")
            return updated

        try:
            prepared = prepare_operator_config_transaction(
                operation_kind="model_config_steward",
                expected_base_hash=public_config_hash(fresh),
                mutate_text=mutate_text,
                config_path=config_path,
            )
        except Exception as exc:  # noqa: BLE001
            return {
                **failure_base,
                "error": "transaction_prepare_failed",
                "message": _sanitize_text(str(exc) or "transaction prepare failed", secrets=secrets),
                "status": "prepare_failed",
            }

        def verify_readback() -> None:
            observed = read_existing_config_snapshot(config_path)
            if observed != candidate:
                raise RuntimeError("model_config_steward_readback_mismatch")

        participant = TransactionParticipant(
            name="model_config_steward_readback",
            apply=lambda: None,
            verify=verify_readback,
            rollback=lambda: None,
        )
        try:
            tx_result = apply_operator_config_transaction(prepared, participants=[participant])
        except Exception as exc:  # noqa: BLE001
            operation_id = str(
                getattr(exc, "operation_id", "") or getattr(prepared, "operation_id", "")
            )
            manifest_path = str(
                getattr(exc, "manifest_path", "") or getattr(prepared, "manifest_path", "")
            )
            status = str(getattr(exc, "status", "failed") or "failed")
            return {
                **failure_base,
                "error": "transaction_failed",
                "message": _sanitize_text(str(exc) or type(exc).__name__, secrets=secrets),
                "operationId": operation_id,
                "manifestPath": manifest_path,
                "status": status,
                "planned": planned,
            }

        try:
            observed = read_existing_config_snapshot(config_path)
        except Exception as exc:  # noqa: BLE001
            return {
                **failure_base,
                "error": "readback_failed",
                "message": _sanitize_text(str(exc) or "readback failed", secrets=secrets),
                "operationId": str(tx_result.get("operationId") or getattr(prepared, "operation_id", "")),
                "manifestPath": str(tx_result.get("manifestPath") or getattr(prepared, "manifest_path", "")),
                "hash": str(tx_result.get("hash") or ""),
                "status": "readback_failed",
                "planned": planned,
            }
        if observed != candidate:
            return {
                **failure_base,
                "error": "readback_mismatch",
                "message": "config readback did not match the transaction candidate",
                "operationId": str(tx_result.get("operationId") or getattr(prepared, "operation_id", "")),
                "manifestPath": str(tx_result.get("manifestPath") or getattr(prepared, "manifest_path", "")),
                "hash": str(tx_result.get("hash") or ""),
                "status": "readback_mismatch",
                "planned": planned,
            }

        hash_value = str(tx_result.get("hash") or "")
        operation_id = str(tx_result.get("operationId") or getattr(prepared, "operation_id", ""))
        manifest_path = str(tx_result.get("manifestPath") or getattr(prepared, "manifest_path", ""))
        rollback = _rollback_info(operation_id, manifest_path)
        transaction_meta = {
            "hash": hash_value,
            "operationId": operation_id,
            "manifestPath": manifest_path,
            "backupId": operation_id,
        }
        changes: list[dict[str, Any]] = []
        audit: list[dict[str, Any]] = []
        for item in planned:
            change = {
                **item,
                "transactionHash": hash_value,
                "hash": hash_value,
                "transaction": copy.deepcopy(transaction_meta),
                "rollback": copy.deepcopy(rollback),
                "verified": True,
                "status": "applied",
                "at": now_iso,
            }
            changes.append(change)
            audit.append(
                {
                    "at": now_iso,
                    "action": item["action"],
                    "providerId": item["providerId"],
                    "modelRef": item.get("modelRef") or "",
                    "target": item.get("target") or "",
                    "before": copy.deepcopy(item.get("before") or {}),
                    "after": copy.deepcopy(item.get("after") or {}),
                    "reason": item.get("reason") or "",
                    "transactionHash": hash_value,
                    "transaction": copy.deepcopy(transaction_meta),
                    "rollback": copy.deepcopy(rollback),
                    "verified": True,
                }
            )
        return {
            "ok": True,
            "changes": changes,
            "audit": audit,
            "error": "",
            "message": "",
            "operationId": operation_id,
            "manifestPath": manifest_path,
            "hash": hash_value,
            "status": "completed",
        }
    except Exception as exc:  # noqa: BLE001 - defensive mutation boundary
        return {
            **failure_base,
            "error": "mutation_failed",
            "message": _sanitize_text(str(exc) or type(exc).__name__, secrets=secrets),
            "status": "failed",
        }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _run_config_steward_round_body(
    *,
    apply: bool = True,
    config_path: str | Path | None = None,
    catalog_path: str | Path | None = None,
    now: str | datetime | None = None,
    force_provider_ids: list[str] | tuple[str, ...] | set[str] | str | None = None,
    candidates: list[dict[str, Any]] | dict[str, Any] | None = None,
    round_budget: int = DEFAULT_ROUND_BUDGET,
    cancel_checker: Any = None,
) -> dict[str, Any]:
    """Run one steward round over configured providers and models."""

    apply = bool(apply)
    max_calls = _coerce_round_budget(round_budget)
    warnings: list[str] = []
    result: dict[str, Any] = {
        "ok": True,
        "status": "completed",
        "cancelled": False,
        "skipped": False,
        "mode": "apply" if apply else "plan",
        "startedAt": "",
        "finishedAt": "",
        "budget": {"maxCalls": max_calls, "usedCalls": 0, "remainingCalls": max_calls},
        "providers": [],
        "changes": [],
        "proposals": [],
        "bindingChecks": [],
        "deferred": [],
        "warnings": warnings,
        "audit": [],
        "plannedChanges": [],
        "candidateChecks": [],
        "models": [],
    }
    try:
        now_dt, now_iso = _coerce_now(now)
    except ValueError as exc:
        result["ok"] = False
        result["error"] = "invalid_now"
        result["message"] = str(exc)
        return result
    result["startedAt"] = now_iso
    result["finishedAt"] = now_iso

    try:
        resolved_config_path = resolve_config_path(config_path)
        resolved_catalog_path = (
            Path(catalog_path).expanduser().resolve()
            if catalog_path is not None
            else resolve_model_catalog_state_path(resolved_config_path)
        )
        state_path = resolve_model_steward_state_path(resolved_config_path)
    except Exception as exc:  # noqa: BLE001
        result["ok"] = False
        result["error"] = "path_resolution_failed"
        result["message"] = _sanitize_text(str(exc) or type(exc).__name__)
        return result

    try:
        config = read_existing_config_snapshot(resolved_config_path)
    except Exception as exc:  # noqa: BLE001
        result["ok"] = False
        result["error"] = "config_unavailable"
        result["message"] = _sanitize_text(str(exc) or "config unavailable")
        warnings.append("config_unavailable")
        return result

    llm = config.get("llm") if isinstance(config, dict) else None
    try:
        schema_version = int(llm.get("schema_version") or 0) if isinstance(llm, dict) else 0
    except (TypeError, ValueError):
        schema_version = 0
    if not isinstance(llm, dict) or schema_version != 2 or not isinstance(llm.get("providers"), dict):
        result["ok"] = False
        result["error"] = "config_schema_invalid"
        warnings.append("schema_v2_required")
        return result
    providers_raw: dict[str, Any] = llm.get("providers") or {}
    secrets = _collect_redaction_secrets(providers_raw)

    try:
        catalog_state = load_model_catalog_state(resolved_catalog_path)
    except Exception:  # noqa: BLE001
        catalog_state = empty_model_catalog_state()
        warnings.append("model_catalog_unavailable")
    catalog_providers = (
        catalog_state.get("providers") if isinstance(catalog_state.get("providers"), dict) else {}
    )

    state_lock_timeout = 10.0
    if apply:
        try:
            with cross_process_file_lock(state_path, timeout=state_lock_timeout):
                state = _load_state_file(state_path, warnings)
        except Exception:  # noqa: BLE001
            warnings.append("state_lock_failed")
            state = _load_state_file(state_path, warnings)
    else:
        state = _load_state_file(state_path, warnings)
    state_recovered = any(
        item in {"state_file_corrupted", "state_file_unreadable"} for item in warnings
    )

    explicit_force_requested = False
    if isinstance(force_provider_ids, str):
        explicit_force_requested = bool(force_provider_ids.strip())
    elif isinstance(force_provider_ids, (list, tuple, set, frozenset)):
        explicit_force_requested = any(str(item or "").strip() for item in force_provider_ids)
    explicit_force_ids = _parse_force_provider_ids(force_provider_ids, warnings)
    forced_ids = set(explicit_force_ids)
    # An explicit non-empty force_provider_ids narrows the whole round to the
    # named configured providers (single-service recheck). Pending recheck
    # entries merged into a full round stay forced but do not narrow scope.
    explicit_scope_ids: set[str] | None = (
        explicit_force_ids if explicit_force_requested else None
    )
    pending_rechecks = (
        state.get("pendingRechecks") if isinstance(state.get("pendingRechecks"), dict) else {}
    )
    pending_snapshots: dict[str, Any] = {}
    pending_in_scope_ids: set[str] = set()
    for provider_id in list(pending_rechecks.keys()):
        if provider_id in providers_raw:
            if explicit_scope_ids is None or provider_id in explicit_scope_ids:
                forced_ids.add(provider_id)
                pending_in_scope_ids.add(provider_id)
                pending_snapshots[provider_id] = copy.deepcopy(pending_rechecks[provider_id])
    for provider_id in sorted(forced_ids):
        if provider_id not in providers_raw:
            warnings.append(f"unknown_forced_provider:{provider_id}")

    # ------------------------------------------------------------------
    # Build provider and model probe plans from config/catalog read-only.
    # ------------------------------------------------------------------
    provider_plans: list[dict[str, Any]] = []
    provider_plan_by_id: dict[str, dict[str, Any]] = {}
    for raw_provider_id, raw_provider in providers_raw.items():
        provider_id = str(raw_provider_id)
        plan: dict[str, Any] = {
            "providerId": provider_id,
            "raw": raw_provider if isinstance(raw_provider, dict) else None,
            "label": "",
            "fingerprint": "",
            "discoveryFingerprint": "",
            "credentialReady": False,
            "credential": {"state": "ok", "message": "", "subscription": False},
            "enabledBefore": False,
            "representativeKey": "",
            "representativeModel": "",
            "catalogProvider": (
                catalog_providers.get(provider_id)
                if isinstance(catalog_providers.get(provider_id), dict)
                else {}
            ),
            "configError": "",
            "basicStatus": "ok",
        }
        if not isinstance(raw_provider, dict):
            plan["configError"] = "provider_entry_invalid"
            plan["basicStatus"] = "config_error"
            provider_plans.append(plan)
            provider_plan_by_id[provider_id] = plan
            continue
        try:
            validate_provider_id(provider_id)
        except ValueError:
            plan["configError"] = "invalid_provider_id"
            plan["basicStatus"] = "config_error"
            provider_plans.append(plan)
            provider_plan_by_id[provider_id] = plan
            continue
        plan["label"] = _sanitize_text(
            raw_provider.get("label") or provider_id, secrets=secrets, limit=120
        )
        plan["enabledBefore"] = raw_provider.get("enabled") is True
        base_url = str(raw_provider.get("base_url") or "").strip()
        if not base_url:
            plan["configError"] = "missing_base_url"
            plan["basicStatus"] = "config_error"
        try:
            plan["fingerprint"] = provider_config_fingerprint(raw_provider)
            plan["discoveryFingerprint"] = provider_discovery_fingerprint(raw_provider)
        except ValueError:
            if not plan["configError"]:
                plan["configError"] = "invalid_base_url" if base_url else "missing_base_url"
            plan["basicStatus"] = "config_error"
        models_raw = raw_provider.get("models") if isinstance(raw_provider.get("models"), dict) else {}
        rep_key = _select_representative_key(raw_provider)
        plan["representativeKey"] = rep_key
        plan["representativeModel"] = _safe_model_ref(provider_id, rep_key) if rep_key else ""
        if not rep_key:
            if not plan["configError"]:
                plan["configError"] = "no_configured_models"
            plan["basicStatus"] = "config_error"
        credential = _provider_credential_status(raw_provider)
        plan["credential"] = credential
        plan["credentialReady"] = bool(credential.get("credentialReady"))
        if credential.get("state") == "config_error":
            if not plan["configError"]:
                plan["configError"] = str(credential.get("message") or "invalid_credential_ref")
            plan["basicStatus"] = "config_error"
        elif credential.get("state") == "missing_credential" and plan["basicStatus"] == "ok":
            plan["basicStatus"] = "missing_credential"
        provider_plans.append(plan)
        provider_plan_by_id[provider_id] = plan

    model_plan: dict[str, dict[str, Any]] = {}

    def _ensure_model_plan(
        provider_id: str,
        model_key: str,
        lookup: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        ref = _safe_model_ref(provider_id, model_key)
        if not ref:
            return None
        entry = model_plan.get(ref)
        if entry is None:
            entry = {
                "modelRef": ref,
                "providerId": provider_id,
                "modelKey": model_key,
                "configured": False,
                "observed": False,
                "observedEligible": False,
                "observedEntry": {},
                "upstreamId": str(
                    (lookup or {}).get("upstreamId") or model_key
                ),
                "label": str((lookup or {}).get("label") or model_key),
                "capabilities": [],
                "strictCapabilities": [],
                "roles": [],
                "candidateRowIndexes": [],
                "bindingRowIndexes": [],
            }
            model_plan[ref] = entry
        if lookup:
            if lookup.get("configured"):
                entry["configured"] = True
                entry["modelKey"] = lookup.get("configuredKey") or entry["modelKey"]
                entry["upstreamId"] = str(lookup.get("upstreamId") or entry["upstreamId"])
                entry["label"] = str(lookup.get("label") or entry["label"])
            if lookup.get("observed"):
                entry["observed"] = True
                entry["observedEntry"] = copy.deepcopy(lookup.get("observedEntry") or {})
                entry["observedEligible"] = bool(lookup.get("observedEligible"))
                if not entry["configured"]:
                    entry["upstreamId"] = str(lookup.get("upstreamId") or entry["upstreamId"])
                    entry["label"] = str(lookup.get("label") or entry["label"])
        return entry

    # Provider representative models always join the model plan with the
    # health-check capabilities so a later binding/candidate probe on the same
    # model is folded into a single call.
    for plan in provider_plans:
        if plan["basicStatus"] == "config_error" or not plan["representativeKey"]:
            continue
        entry = model_plan.get(plan["representativeModel"]) or _ensure_model_plan(
            plan["providerId"], plan["representativeKey"]
        )
        if entry is not None:
            entry["configured"] = True
            if "provider_representative" not in entry["roles"]:
                entry["roles"].append("provider_representative")
            entry["capabilities"] = _merge_capabilities(
                entry["capabilities"], list(PROVIDER_HEALTH_CAPABILITIES)
            )
            entry["strictCapabilities"] = _merge_capabilities(
                entry["strictCapabilities"], ["chat"]
            )

    # Explicit candidate requests.
    candidate_rows: list[dict[str, Any]] = []
    for spec in _parse_candidates_argument(candidates, warnings, secrets=secrets):
        provider_id = spec["providerId"]
        lookup_key = spec["lookup"]
        row: dict[str, Any] = {
            "providerId": provider_id,
            "modelRef": spec["modelRef"],
            "capabilities": list(spec["capabilities"]),
            "configured": False,
            "observed": False,
            "observedEligible": False,
            "pinned": False,
            "verified": False,
            "status": "pending",
            "reason": "",
        }
        provider_plan = provider_plan_by_id.get(provider_id)
        if provider_plan is None or provider_plan.get("raw") is None:
            row["status"] = "rejected"
            row["reason"] = "unknown_provider"
            warnings.append(f"candidate_unknown_provider:{_sanitize_text(spec['modelRef'], secrets=secrets, limit=120)}")
            candidate_rows.append(row)
            continue
        lookup = _resolve_model_lookup(
            provider_plan["raw"],
            provider_plan.get("catalogProvider") or {},
            provider_plan.get("discoveryFingerprint") or "",
            lookup_key,
        )
        canonical_key = lookup["modelKey"]
        canonical_ref = _safe_model_ref(provider_id, canonical_key)
        if not canonical_ref:
            row["status"] = "rejected"
            row["reason"] = "invalid_model_key"
            candidate_rows.append(row)
            continue
        row["modelKey"] = canonical_key
        row["canonicalModelRef"] = canonical_ref
        row["configured"] = lookup["configured"]
        row["observed"] = lookup["observed"]
        row["observedEligible"] = lookup["observedEligible"]
        if not lookup["configured"] and not (lookup["observed"] and lookup["observedEligible"]):
            row["status"] = "rejected"
            if lookup["observed"] and lookup["observedReason"]:
                row["reason"] = lookup["observedReason"]
                warnings.append(
                    f"candidate_not_eligible:{_sanitize_text(canonical_ref, secrets=secrets, limit=120)}:{lookup['observedReason']}"
                )
            else:
                row["reason"] = "model_not_found"
                warnings.append(f"candidate_model_not_found:{_sanitize_text(canonical_ref, secrets=secrets, limit=120)}")
            candidate_rows.append(row)
            continue
        entry = _ensure_model_plan(provider_id, canonical_key, lookup)
        if entry is None:
            row["status"] = "rejected"
            row["reason"] = "invalid_model_key"
            candidate_rows.append(row)
            continue
        if entry["modelKey"] != canonical_key:
            entry = model_plan.get(_safe_model_ref(provider_id, entry["modelKey"])) or entry
        entry["capabilities"] = _merge_capabilities(entry["capabilities"], spec["capabilities"])
        entry["strictCapabilities"] = _merge_capabilities(
            entry["strictCapabilities"], list(spec.get("strictCapabilities") or ["chat"])
        )
        if "candidate" not in entry["roles"]:
            entry["roles"].append("candidate")
        row_index = len(candidate_rows)
        entry["candidateRowIndexes"].append(row_index)
        row["_planRef"] = entry["modelRef"]
        row["status"] = "pending_probe"
        candidate_rows.append(row)

    # Active Agent binding models.
    raw_agents: list[Any] = []
    try:
        raw_agents = list_agents(include_archived=False, detail="full") or []
    except Exception:  # noqa: BLE001
        warnings.append("agent_directory_unavailable")
        raw_agents = []
    binding_rows: list[dict[str, Any]] = []
    for agent in raw_agents:
        if not isinstance(agent, dict):
            continue
        if str(agent.get("status") or "active").strip() == "archived":
            continue
        agent_id = str(agent.get("agentId") or "").strip()
        if not agent_id:
            continue
        bindings = normalize_agent_llm_bindings(agent.get("llmBindings"))
        for slot, binding in bindings.items():
            model_id = str(binding.get("modelId") or "").strip()
            if not model_id:
                continue
            binding_rows.append(
                {
                    "agentId": agent_id,
                    "slot": slot,
                    "modelRef": model_id,
                    "providerId": "",
                    "modelKey": "",
                    "canonicalModelRef": "",
                }
            )

    binding_slots_by_model: dict[str, set[str]] = {}
    binding_canonical_map: dict[str, str] = {}
    for row in binding_rows:
        parsed = _parse_model_ref(row["modelRef"])
        if parsed is None:
            row["invalid"] = True
            continue
        provider_id, lookup_key = parsed
        row["providerId"] = provider_id
        provider_plan = provider_plan_by_id.get(provider_id)
        if provider_plan is None or provider_plan.get("raw") is None:
            row["providerMissing"] = True
            continue
        lookup = _resolve_model_lookup(
            provider_plan["raw"],
            provider_plan.get("catalogProvider") or {},
            provider_plan.get("discoveryFingerprint") or "",
            lookup_key,
        )
        canonical_key = lookup["modelKey"]
        canonical_ref = _safe_model_ref(provider_id, canonical_key)
        row["modelKey"] = canonical_key
        row["canonicalModelRef"] = canonical_ref
        row["configured"] = lookup["configured"]
        row["observed"] = lookup["observed"]
        row["observedEligible"] = lookup["observedEligible"]
        row["lookupResolved"] = lookup
        binding_canonical_map[row["modelRef"]] = canonical_ref
        if lookup["configured"] or (lookup["observed"] and lookup["observedEligible"]):
            entry = _ensure_model_plan(provider_id, canonical_key, lookup)
            if entry is not None:
                binding_slots_by_model.setdefault(entry["modelRef"], set()).add(row["slot"])
                if "binding" not in entry["roles"]:
                    entry["roles"].append("binding")
                if row not in binding_rows:
                    pass
                row["_planRef"] = entry["modelRef"]
                if binding_rows.index(row) not in entry["bindingRowIndexes"]:
                    entry["bindingRowIndexes"].append(binding_rows.index(row))
    for ref, entry in model_plan.items():
        slots = binding_slots_by_model.get(ref)
        if not slots:
            continue
        if "vision" in slots:
            if slots == {"vision"}:
                binding_caps = ["image_input"]
                binding_strict_caps = ["image_input"]
            else:
                binding_caps = ["chat", "image_input"]
                binding_strict_caps = ["chat", "image_input"]
        else:
            binding_caps = list(DEFAULT_CANDIDATE_CAPABILITIES)
            binding_strict_caps = ["chat"]
        entry["capabilities"] = _merge_capabilities(entry["capabilities"], binding_caps)
        entry["strictCapabilities"] = _merge_capabilities(
            entry["strictCapabilities"], binding_strict_caps
        )

    # Canonical ordered capability lists / estimates.
    for entry in model_plan.values():
        entry["capabilities"] = _canonical_capabilities(entry["capabilities"])
        entry["strictCapabilities"] = _canonical_capabilities(
            entry.get("strictCapabilities") or ["chat"]
        )
        entry["estimate"] = _estimate_probes(entry["capabilities"])

    # ------------------------------------------------------------------
    # Execute provider/model probes within budget.
    # ------------------------------------------------------------------
    budget = _RoundBudget(max_calls)
    provider_results: list[dict[str, Any]] = []
    provider_results_by_id: dict[str, dict[str, Any]] = {}
    model_outcomes: dict[str, dict[str, Any]] = {}
    provider_updates: dict[str, dict[str, Any]] = {}
    model_updates: dict[str, dict[str, Any]] = {}
    audit_additions: list[dict[str, Any]] = []
    round_ok = True
    failed_provider_ids: set[str] = set()
    failed_model_refs: set[str] = set()
    pending_terminal_ids: set[str] = set()
    committed_fingerprint_updates: dict[str, dict[str, str]] = {}
    planned_changes: list[dict[str, Any]] = []

    def _state_effective_provider(provider_id: str, fingerprint: str) -> dict[str, Any]:
        prev = state.get("providers", {}).get(provider_id)
        if not isinstance(prev, dict):
            return {}
        if fingerprint and str(prev.get("fingerprint") or "") != fingerprint:
            return {}
        return prev

    def _state_effective_model(model_ref: str, fingerprint: str) -> dict[str, Any]:
        prev = state.get("models", {}).get(model_ref)
        if not isinstance(prev, dict):
            return {}
        if fingerprint and str(prev.get("providerFingerprint") or "") != fingerprint:
            return {}
        return prev

    def _record_provider_state(provider_id: str, entry: dict[str, Any]) -> None:
        provider_updates[provider_id] = entry
        state.setdefault("providers", {})[provider_id] = entry

    def _record_model_state(model_ref: str, entry: dict[str, Any]) -> None:
        model_updates[model_ref] = entry
        state.setdefault("models", {})[model_ref] = entry

    def _build_proposal_disable_provider(provider_id: str, *, enabled_before: bool, failure_kind: str) -> None:
        result["proposals"].append(
            {
                "action": "disable_provider",
                "target": provider_id,
                "providerId": provider_id,
                "failureKind": failure_kind,
                "reason": f"provider_{failure_kind or 'unhealthy'}",
                "risk": "high",
                "requiresConfirmation": True,
                "executed": False,
                "before": {"enabled": bool(enabled_before)},
                "after": {"enabled": False},
                "detail": "Provider verification failed; disabling requires confirmation and was not applied.",
            }
        )

    def _add_planned_change(item: dict[str, Any]) -> None:
        if not apply:
            planned_changes.append({**item, "planned": True, "executed": False})

    def _populate_unprobed_models(
        provider_id: str,
        fingerprint: str,
        *,
        reason: str,
        provider_healthy: bool,
    ) -> None:
        """Fill model outcomes from cache/catalog when no probe runs."""

        for entry in model_plan.values():
            if entry.get("providerId") != provider_id:
                continue
            ref = entry["modelRef"]
            if ref in model_outcomes:
                continue
            mprev = _state_effective_model(ref, fingerprint)
            summary = _clean_capability_summary(mprev.get("capabilities") or {}, secrets=secrets)
            if not summary:
                summary = _catalog_capability_summary(
                    entry.get("observedEntry") or {}, secrets=secrets
                )
            failure_kind = str(mprev.get("failureKind") or "") if mprev else ""
            m_last_success = _parse_utc(mprev.get("lastSuccessAt")) if mprev else None
            cached_capabilities = _clean_capability_summary(
                mprev.get("capabilities") or {}, secrets=secrets
            )
            cache_strict_caps = entry.get("strictCapabilities") or ["chat"]
            cache_success = bool(
                provider_healthy
                and mprev
                and not failure_kind
                and m_last_success is not None
                and m_last_success + timedelta(seconds=SUCCESS_CACHE_SECONDS) > now_dt
                and _capability_cache_covers(cache_strict_caps, cached_capabilities)
            )
            outcome = {
                "source": "plan" if not apply else "skipped",
                "success": bool(cache_success),
                "called": False,
                "cacheHit": bool(cache_success),
                "probesUsed": 0,
                "capabilities": summary,
                "failureKind": failure_kind if not cache_success else "",
                "message": "cached_healthy" if cache_success else reason,
                "providerHealthy": provider_healthy,
                "skipped": not cache_success,
            }
            model_outcomes[ref] = outcome
            if (
                not apply
                and provider_healthy
                and outcome.get("success")
                and "candidate" in entry.get("roles", [])
                and entry.get("observed")
                and not entry.get("configured")
            ):
                _add_planned_change(
                    {
                        "action": "pin_model",
                        "providerId": provider_id,
                        "modelRef": ref,
                        "target": ref,
                        "before": {"configured": False, "observed": True},
                        "after": {"configured": True, "enabled": True},
                        "reason": "requested_candidate_verified",
                    }
                )

    def _provider_plan_sort_key(pair: tuple[int, dict[str, Any]]) -> tuple[int, int, float, int]:
        index, plan = pair
        provider_id = str(plan.get("providerId") or "")
        in_scope = explicit_scope_ids is None or provider_id in explicit_scope_ids
        scope_rank = 0 if in_scope else 2
        forced_rank = 0 if provider_id in forced_ids else 1
        prev = _state_effective_provider(provider_id, str(plan.get("fingerprint") or ""))
        timestamp = 0.0
        if prev:
            parsed = _parse_utc(prev.get("lastCheckedAt"))
            if parsed is not None:
                timestamp = parsed.timestamp()
        return (scope_rank, forced_rank, timestamp, index)

    provider_plans = [
        plan for _, plan in sorted(enumerate(provider_plans), key=_provider_plan_sort_key)
    ]

    def _model_plan_sort_key(provider_id: str, fingerprint: str, pair: tuple[int, dict[str, Any]]) -> tuple[float, int, int]:
        index, entry = pair
        prev = _state_effective_model(entry["modelRef"], fingerprint)
        timestamp = 0.0
        if prev:
            parsed = _parse_utc(prev.get("lastCheckedAt"))
            if parsed is not None:
                timestamp = parsed.timestamp()
        roles = set(entry.get("roles") or [])
        if "provider_representative" in roles:
            role_rank = 0
        elif "candidate" in roles:
            role_rank = 1
        elif "binding" in roles:
            role_rank = 2
        else:
            role_rank = 3
        return (timestamp, role_rank, index)

    for plan in provider_plans:
        provider_id = plan["providerId"]
        label = plan["label"] or provider_id
        fingerprint = plan["fingerprint"]
        enabled_before = bool(plan["enabledBefore"])
        representative_ref = plan["representativeModel"]
        presult: dict[str, Any] = {
            "providerId": provider_id,
            "label": label,
            "fingerprint": fingerprint,
            "credentialReady": bool(plan["credentialReady"]),
            "enabledBefore": enabled_before,
            "enabledAfter": enabled_before,
            "status": "skipped",
            "representativeModel": representative_ref,
            "probesUsed": 0,
            "failureKind": "",
            "message": "",
            "backoffUntil": "",
            "nextCheckAt": "",
            "cacheHit": False,
            "changed": False,
            "forcedRecheck": provider_id in forced_ids,
        }
        provider_results.append(presult)
        provider_results_by_id[provider_id] = presult

        if explicit_scope_ids is not None and provider_id not in explicit_scope_ids:
            presult["status"] = "skipped"
            presult["message"] = "out_of_scope"
            presult["nextCheckAt"] = ""
            _populate_unprobed_models(
                provider_id,
                fingerprint,
                reason="out_of_scope",
                provider_healthy=False,
            )
            continue

        if _is_cancelled(cancel_checker):
            result["cancelled"] = True
            result["status"] = "cancelled"
            presult["status"] = "skipped"
            presult["message"] = "cancelled"
            presult["failureKind"] = ""
            presult["nextCheckAt"] = ""
            _populate_unprobed_models(
                provider_id,
                fingerprint,
                reason="cancelled",
                provider_healthy=False,
            )
            continue

        if plan["basicStatus"] == "config_error":
            message = plan["configError"] or "config_error"
            presult["status"] = "config_error"
            presult["failureKind"] = "config"
            presult["message"] = _sanitize_text(message, secrets=secrets)
            presult["nextCheckAt"] = ""
            prev = _state_effective_provider(provider_id, fingerprint)
            _record_provider_state(
                provider_id,
                {
                    "fingerprint": fingerprint,
                    "lastCheckedAt": now_iso,
                    "lastSuccessAt": str(prev.get("lastSuccessAt") or ""),
                    "status": "config_error",
                    "failureKind": "config",
                    "message": presult["message"],
                    "consecutiveFailures": int(prev.get("consecutiveFailures") or 0),
                    "backoffUntil": "",
                    "representativeModel": representative_ref,
                },
            )
            if enabled_before:
                _build_proposal_disable_provider(
                    provider_id, enabled_before=enabled_before, failure_kind="config"
                )
            failed_provider_ids.add(provider_id)
            pending_terminal_ids.add(provider_id)
            _populate_unprobed_models(
                provider_id,
                fingerprint,
                reason="provider_config_error",
                provider_healthy=False,
            )
            continue

        if plan["basicStatus"] == "missing_credential":
            message = str(plan["credential"].get("message") or "missing_credential")
            presult["status"] = "skipped"
            presult["failureKind"] = "config"
            presult["message"] = _sanitize_text(message, secrets=secrets)
            prev = _state_effective_provider(provider_id, fingerprint)
            _record_provider_state(
                provider_id,
                {
                    "fingerprint": fingerprint,
                    "lastCheckedAt": now_iso,
                    "lastSuccessAt": str(prev.get("lastSuccessAt") or ""),
                    "status": "skipped",
                    "failureKind": "config",
                    "message": presult["message"],
                    "consecutiveFailures": int(prev.get("consecutiveFailures") or 0),
                    "backoffUntil": "",
                    "representativeModel": representative_ref,
                },
            )
            pending_terminal_ids.add(provider_id)
            _populate_unprobed_models(
                provider_id,
                fingerprint,
                reason="missing_credential",
                provider_healthy=False,
            )
            continue

        prev = _state_effective_provider(provider_id, fingerprint)
        prev_last_success = _parse_utc(prev.get("lastSuccessAt"))
        prev_failure_kind = str(prev.get("failureKind") or "")
        prev_backoff = _parse_utc(prev.get("backoffUntil"))
        prev_rep = str(prev.get("representativeModel") or "")
        forced = provider_id in forced_ids
        cache_success = bool(
            prev
            and not prev_failure_kind
            and prev_last_success is not None
            and prev_last_success + timedelta(seconds=SUCCESS_CACHE_SECONDS) > now_dt
            and prev_rep in {"", representative_ref}
        )
        backoff_active = bool(
            prev
            and prev_failure_kind
            and prev_backoff is not None
            and prev_backoff > now_dt
        )
        if cache_success:
            presult["nextCheckAt"] = _iso_utc(
                prev_last_success + timedelta(seconds=SUCCESS_CACHE_SECONDS)
            )

        rep_entry = model_plan.get(representative_ref)
        provider_caps = (
            list(rep_entry["capabilities"])
            if rep_entry is not None and rep_entry.get("capabilities")
            else list(PROVIDER_HEALTH_CAPABILITIES)
        )
        if "chat" not in provider_caps:
            provider_caps = _merge_capabilities(provider_caps, ["chat"])
        rep_strict_caps = (
            list(rep_entry.get("strictCapabilities") or ["chat"])
            if rep_entry is not None
            else ["chat"]
        )
        provider_estimate = _estimate_probes(provider_caps)
        provider_probed_this_round = False

        if not apply:
            if cache_success and not forced:
                presult["status"] = "healthy"
                presult["cacheHit"] = True
                presult["message"] = "cached_healthy"
                presult["nextCheckAt"] = _iso_utc(
                    prev_last_success + timedelta(seconds=SUCCESS_CACHE_SECONDS)
                )
                if enabled_before is not True:
                    _add_planned_change(
                        {
                            "action": "enable_provider",
                            "providerId": provider_id,
                            "modelRef": "",
                            "target": provider_id,
                            "before": {"enabled": enabled_before},
                            "after": {"enabled": True},
                            "reason": "provider_verified_cached_healthy",
                        }
                    )
                rep_key = plan["representativeKey"]
                if rep_key:
                    models_before = (
                        plan["raw"].get("models") if isinstance(plan["raw"].get("models"), dict) else {}
                    )
                    rep_model = models_before.get(rep_key)
                    if isinstance(rep_model, dict) and rep_model.get("enabled", True) is not True:
                        ref = _safe_model_ref(provider_id, rep_key)
                        rep_entry = model_plan.get(ref) or {}
                        rep_prev = _state_effective_model(ref, fingerprint)
                        rep_cached_caps = _clean_capability_summary(
                            rep_prev.get("capabilities") or {}, secrets=secrets
                        )
                        if _capability_cache_covers(
                            rep_entry.get("strictCapabilities") or ["chat"],
                            rep_cached_caps,
                        ):
                            _add_planned_change(
                                {
                                    "action": "enable_model",
                                    "providerId": provider_id,
                                    "modelRef": ref,
                                    "target": ref,
                                    "before": {"enabled": rep_model.get("enabled", True) is True},
                                    "after": {"enabled": True},
                                    "reason": "representative_model_verified_cached_healthy",
                                }
                            )
                        else:
                            _add_planned_change(
                                {
                                    "action": "probe_model",
                                    "providerId": provider_id,
                                    "modelRef": ref,
                                    "target": ref,
                                    "capabilities": list(rep_entry.get("capabilities") or []),
                                    "estimatedProbes": int(rep_entry.get("estimate") or 1),
                                    "reason": "model_cache_capability_missing",
                                }
                            )
            elif backoff_active:
                presult["status"] = "skipped"
                presult["failureKind"] = prev_failure_kind
                presult["message"] = "backoff_active"
                presult["backoffUntil"] = _iso_utc(prev_backoff)
                presult["nextCheckAt"] = _iso_utc(prev_backoff)
                presult["cacheHit"] = True
                if prev_failure_kind in FAILURE_KINDS:
                    failed_provider_ids.add(provider_id)
            else:
                presult["status"] = "skipped"
                presult["message"] = "plan_only"
                presult["failureKind"] = prev_failure_kind if not cache_success else ""
                presult["nextCheckAt"] = now_iso
                if representative_ref:
                    _add_planned_change(
                        {
                            "action": "probe_provider_representative",
                            "providerId": provider_id,
                            "modelRef": representative_ref,
                            "target": representative_ref,
                            "capabilities": provider_caps,
                            "estimatedProbes": provider_estimate,
                            "reason": "plan_only_provider_health_check",
                        }
                        )
            if cache_success and not forced:
                _populate_unprobed_models(
                    provider_id,
                    fingerprint,
                    reason="plan_only",
                    provider_healthy=True,
                )
            elif backoff_active:
                _populate_unprobed_models(
                    provider_id,
                    fingerprint,
                    reason="backoff_active",
                    provider_healthy=False,
                )
            else:
                _populate_unprobed_models(
                    provider_id,
                    fingerprint,
                    reason="plan_only",
                    provider_healthy=False,
                )
            continue

        if cache_success and not forced:
            presult["status"] = "healthy"
            presult["cacheHit"] = True
            presult["message"] = "cached_healthy"
            presult["nextCheckAt"] = _iso_utc(
                prev_last_success + timedelta(seconds=SUCCESS_CACHE_SECONDS)
            )
            provider_verified_healthy = True
        elif backoff_active:
            backoff_iso = _iso_utc(prev_backoff)
            presult["status"] = "skipped"
            presult["failureKind"] = prev_failure_kind
            presult["message"] = "backoff_active"
            presult["backoffUntil"] = backoff_iso
            presult["nextCheckAt"] = backoff_iso
            presult["cacheHit"] = True
            if prev_failure_kind in FAILURE_KINDS:
                failed_provider_ids.add(provider_id)
                if enabled_before:
                    _build_proposal_disable_provider(
                        provider_id,
                        enabled_before=enabled_before,
                        failure_kind=prev_failure_kind,
                    )
            provider_verified_healthy = False
        else:
            if _is_cancelled(cancel_checker):
                result["cancelled"] = True
                result["status"] = "cancelled"
                presult["status"] = "skipped"
                presult["message"] = "cancelled"
                presult["failureKind"] = ""
                presult["nextCheckAt"] = ""
                provider_verified_healthy = False
                pending_terminal_ids.discard(provider_id)
                _populate_unprobed_models(
                    provider_id,
                    fingerprint,
                    reason="cancelled",
                    provider_healthy=False,
                )
            elif not budget.can_spend(representative_ref, provider_estimate):
                presult["status"] = "deferred"
                presult["message"] = "insufficient_round_budget"
                presult["failureKind"] = prev_failure_kind if prev and prev_failure_kind in FAILURE_KINDS else ""
                presult["nextCheckAt"] = now_iso
                result["deferred"].append(
                    {
                        "providerId": provider_id,
                        "modelRef": representative_ref,
                        "kind": "provider",
                        "reason": "insufficient_round_budget",
                        "requiredProbes": provider_estimate,
                        "remainingBudget": budget.remaining,
                    }
                )
                provider_verified_healthy = False
            else:
                outcome = _invoke_probe(
                    budget=budget,
                    model_ref_key=representative_ref,
                    provider_id=provider_id,
                    model_ref=representative_ref,
                    capabilities=provider_caps,
                    estimate=provider_estimate,
                    config_path=resolved_config_path,
                    catalog_path=resolved_catalog_path,
                    secrets=secrets,
                    cancel_checker=cancel_checker,
                )
                if _probe_outcome_cancelled(
                    outcome, provider_caps, cancel_checker=cancel_checker
                ):
                    result["cancelled"] = True
                    result["status"] = "cancelled"
                    presult["status"] = "skipped"
                    presult["message"] = "cancelled"
                    presult["failureKind"] = ""
                    presult["probesUsed"] = int(outcome.get("probesUsed") or 0)
                    presult["nextCheckAt"] = ""
                    summary = _clean_capability_summary(
                        outcome.get("capabilities") or {}, secrets=secrets
                    )
                    model_outcomes[representative_ref] = {
                        "source": "cancelled",
                        "success": False,
                        "called": not bool(outcome.get("deferred")),
                        "cacheHit": False,
                        "probesUsed": int(outcome.get("probesUsed") or 0),
                        "capabilities": summary,
                        "failureKind": "",
                        "message": "cancelled",
                        "providerHealthy": False,
                        "skipped": True,
                    }
                    provider_verified_healthy = False
                    pending_terminal_ids.discard(provider_id)
                    _populate_unprobed_models(
                        provider_id,
                        fingerprint,
                        reason="cancelled",
                        provider_healthy=False,
                    )
                elif outcome.get("deferred"):
                    presult["status"] = "deferred"
                    presult["message"] = "insufficient_round_budget"
                    presult["failureKind"] = prev_failure_kind if prev_failure_kind in FAILURE_KINDS else ""
                    presult["nextCheckAt"] = now_iso
                    result["deferred"].append(
                        {
                            "providerId": provider_id,
                            "modelRef": representative_ref,
                            "kind": "provider",
                            "reason": "insufficient_round_budget",
                            "requiredProbes": provider_estimate,
                            "remainingBudget": budget.remaining,
                        }
                    )
                    provider_verified_healthy = False
                else:
                    provider_probed_this_round = True
                    presult["probesUsed"] = int(outcome.get("probesUsed") or 0)
                    success, failure_kind, message = _evaluate_provider_probe(
                        outcome, secrets=secrets
                    )
                    summary = _clean_capability_summary(
                        outcome.get("capabilities") or {}, secrets=secrets
                    )
                    if success:
                        presult["status"] = "healthy"
                        presult["failureKind"] = ""
                        presult["message"] = "verified"
                        presult["nextCheckAt"] = _iso_utc(
                            now_dt + timedelta(seconds=SUCCESS_CACHE_SECONDS)
                        )
                        _record_provider_state(
                            provider_id,
                            {
                                "fingerprint": fingerprint,
                                "lastCheckedAt": now_iso,
                                "lastSuccessAt": now_iso,
                                "status": "healthy",
                                "failureKind": "",
                                "message": "verified",
                                "consecutiveFailures": 0,
                                "backoffUntil": "",
                                "representativeModel": representative_ref,
                            },
                        )
                        model_ok, model_failure, model_message = _evaluate_model_probe(
                            outcome,
                            provider_caps,
                            strict_caps=rep_strict_caps,
                            secrets=secrets,
                        )
                        if model_ok:
                            model_success_entry = {
                                "providerFingerprint": fingerprint,
                                "lastCheckedAt": now_iso,
                                "lastSuccessAt": now_iso,
                                "failureKind": "",
                                "message": "verified",
                                "consecutiveFailures": 0,
                                "backoffUntil": "",
                                "capabilities": summary,
                                "probesUsed": int(outcome.get("probesUsed") or 0),
                            }
                            _record_model_state(representative_ref, model_success_entry)
                            model_outcomes[representative_ref] = {
                                "source": "provider_probe",
                                "success": True,
                                "called": True,
                                "cacheHit": False,
                                "probesUsed": int(outcome.get("probesUsed") or 0),
                                "capabilities": summary,
                                "failureKind": "",
                                "message": "verified",
                                "providerHealthy": True,
                            }
                        else:
                            model_failure = model_failure if model_failure in FAILURE_KINDS else "unknown"
                            model_message = _sanitize_text(
                                model_message or model_failure, secrets=secrets
                            )
                            model_prev = _state_effective_model(representative_ref, fingerprint)
                            model_consecutive = (
                                int(model_prev.get("consecutiveFailures") or 0) + 1
                            )
                            model_delay = BACKOFF_STEPS_SECONDS[
                                min(model_consecutive - 1, len(BACKOFF_STEPS_SECONDS) - 1)
                            ]
                            model_backoff = _iso_utc(now_dt + timedelta(seconds=model_delay))
                            _record_model_state(
                                representative_ref,
                                {
                                    "providerFingerprint": fingerprint,
                                    "lastCheckedAt": now_iso,
                                    "lastSuccessAt": str(model_prev.get("lastSuccessAt") or ""),
                                    "failureKind": model_failure,
                                    "message": model_message,
                                    "consecutiveFailures": model_consecutive,
                                    "backoffUntil": model_backoff,
                                    "capabilities": summary,
                                    "probesUsed": int(outcome.get("probesUsed") or 0),
                                },
                            )
                            model_outcomes[representative_ref] = {
                                "source": "provider_probe",
                                "success": False,
                                "called": True,
                                "cacheHit": False,
                                "probesUsed": int(outcome.get("probesUsed") or 0),
                                "capabilities": summary,
                                "failureKind": model_failure,
                                "message": model_message,
                                "providerHealthy": True,
                                "backoffUntil": model_backoff,
                            }
                            failed_model_refs.add(representative_ref)
                        provider_verified_healthy = True
                        pending_terminal_ids.add(provider_id)
                    else:
                        status_value = "config_error" if failure_kind == "config" else "unhealthy"
                        presult["status"] = status_value
                        presult["failureKind"] = failure_kind if failure_kind in FAILURE_KINDS else "unknown"
                        if presult["failureKind"] != "busy":
                            pending_terminal_ids.add(provider_id)
                        presult["message"] = _sanitize_text(message or presult["failureKind"], secrets=secrets)
                        prev_consecutive = int(prev.get("consecutiveFailures") or 0) if prev else 0
                        consecutive = prev_consecutive + 1
                        delay = BACKOFF_STEPS_SECONDS[
                            min(consecutive - 1, len(BACKOFF_STEPS_SECONDS) - 1)
                        ]
                        backoff_iso = _iso_utc(now_dt + timedelta(seconds=delay))
                        presult["backoffUntil"] = backoff_iso
                        presult["nextCheckAt"] = backoff_iso
                        _record_provider_state(
                            provider_id,
                            {
                                "fingerprint": fingerprint,
                                "lastCheckedAt": now_iso,
                                "lastSuccessAt": str(prev.get("lastSuccessAt") or "") if prev else "",
                                "status": status_value,
                                "failureKind": presult["failureKind"],
                                "message": presult["message"],
                                "consecutiveFailures": consecutive,
                                "backoffUntil": backoff_iso,
                                "representativeModel": representative_ref,
                            },
                        )
                        model_prev = _state_effective_model(representative_ref, fingerprint)
                        model_consecutive = (
                            int(model_prev.get("consecutiveFailures") or 0) + 1
                        )
                        model_delay = BACKOFF_STEPS_SECONDS[
                            min(model_consecutive - 1, len(BACKOFF_STEPS_SECONDS) - 1)
                        ]
                        model_backoff = _iso_utc(now_dt + timedelta(seconds=model_delay))
                        model_failure_entry = {
                            "providerFingerprint": fingerprint,
                            "lastCheckedAt": now_iso,
                            "lastSuccessAt": str(model_prev.get("lastSuccessAt") or ""),
                            "failureKind": presult["failureKind"],
                            "message": presult["message"],
                            "consecutiveFailures": model_consecutive,
                            "backoffUntil": model_backoff,
                            "capabilities": summary,
                            "probesUsed": int(outcome.get("probesUsed") or 0),
                        }
                        _record_model_state(representative_ref, model_failure_entry)
                        model_outcomes[representative_ref] = {
                            "source": "provider_probe",
                            "success": False,
                            "called": True,
                            "cacheHit": False,
                            "probesUsed": int(outcome.get("probesUsed") or 0),
                            "capabilities": summary,
                            "failureKind": presult["failureKind"],
                            "message": presult["message"],
                            "providerHealthy": False,
                        }
                        provider_verified_healthy = False
                        failed_provider_ids.add(provider_id)
                        failed_model_refs.add(representative_ref)
                        _build_proposal_disable_provider(
                            provider_id,
                            enabled_before=enabled_before,
                            failure_kind=presult["failureKind"],
                        )

        # --------------------------------------------------------------
        # Verify models planned for this provider (candidates + bindings).
        # --------------------------------------------------------------
        provider_entry_models = [
            entry
            for _, entry in sorted(
                (
                    (index, candidate_entry)
                    for index, candidate_entry in enumerate(model_plan.values())
                    if candidate_entry.get("providerId") == provider_id
                ),
                key=lambda pair: _model_plan_sort_key(provider_id, fingerprint, pair),
            )
        ]
        pins_for_provider: list[dict[str, Any]] = []
        provider_healthy = presult["status"] == "healthy"
        for entry in provider_entry_models:
            ref = entry["modelRef"]
            if ref in model_outcomes:
                continue
            if _is_cancelled(cancel_checker):
                result["cancelled"] = True
                result["status"] = "cancelled"
                pending_terminal_ids.discard(provider_id)
                model_outcomes[ref] = {
                    "source": "cancelled",
                    "success": False,
                    "called": False,
                    "cacheHit": False,
                    "probesUsed": 0,
                    "capabilities": _catalog_capability_summary(
                        entry.get("observedEntry") or {}, secrets=secrets
                    ),
                    "failureKind": "",
                    "message": "cancelled",
                    "providerHealthy": provider_healthy,
                    "skipped": True,
                }
                continue
            requested_caps = list(entry.get("capabilities") or [])
            if not requested_caps:
                requested_caps = _merge_capabilities(requested_caps, ["chat"])
            strict_caps = list(entry.get("strictCapabilities") or ["chat"])
            estimate = _estimate_probes(requested_caps)
            if not apply:
                # Plan mode: existing cached state / catalog only.
                mprev = _state_effective_model(ref, fingerprint)
                cache_caps = _clean_capability_summary(mprev.get("capabilities") or {}, secrets=secrets)
                if not cache_caps:
                    cache_caps = _catalog_capability_summary(
                        entry.get("observedEntry") or {}, secrets=secrets
                    )
                m_failure = str(mprev.get("failureKind") or "") if mprev else ""
                m_last_success = _parse_utc(mprev.get("lastSuccessAt")) if mprev else None
                m_cached_capabilities = _clean_capability_summary(
                    mprev.get("capabilities") or {}, secrets=secrets
                )
                m_strict_caps = entry.get("strictCapabilities") or ["chat"]
                m_cache_ok = bool(
                    provider_healthy
                    and mprev
                    and not m_failure
                    and m_last_success is not None
                    and m_last_success + timedelta(seconds=SUCCESS_CACHE_SECONDS) > now_dt
                    and _capability_cache_covers(m_strict_caps, m_cached_capabilities)
                )
                model_outcomes[ref] = {
                    "source": "plan",
                    "success": m_cache_ok,
                    "called": False,
                    "cacheHit": m_cache_ok,
                    "probesUsed": 0,
                    "capabilities": cache_caps,
                    "failureKind": m_failure if not m_cache_ok else "",
                    "message": "plan_only",
                    "providerHealthy": provider_healthy,
                    "deferred": False,
                    "skipped": not m_cache_ok,
                }
                if entry.get("observed") and not entry.get("configured"):
                    _add_planned_change(
                        {
                            "action": "probe_model",
                            "providerId": provider_id,
                            "modelRef": ref,
                            "target": ref,
                            "capabilities": requested_caps,
                            "estimatedProbes": estimate,
                            "reason": "plan_only_candidate_check",
                        }
                    )
                continue

            if not provider_healthy:
                reason = (
                    "provider_deferred"
                    if presult["status"] == "deferred"
                    else "provider_unavailable"
                )
                mprev = _state_effective_model(ref, fingerprint)
                cache_caps = _clean_capability_summary(mprev.get("capabilities") or {}, secrets=secrets)
                if not cache_caps:
                    cache_caps = _catalog_capability_summary(
                        entry.get("observedEntry") or {}, secrets=secrets
                    )
                model_outcomes[ref] = {
                    "source": "skipped",
                    "success": False,
                    "called": False,
                    "cacheHit": False,
                    "probesUsed": 0,
                    "capabilities": cache_caps,
                    "failureKind": str(presult.get("failureKind") or ""),
                    "message": reason,
                    "providerHealthy": False,
                    "deferred": presult["status"] == "deferred",
                    "skipped": True,
                }
                if presult["status"] == "deferred":
                    result["deferred"].append(
                        {
                            "providerId": provider_id,
                            "modelRef": ref,
                            "kind": "binding" if "binding" in entry["roles"] else "candidate",
                            "reason": "provider_deferred",
                            "requiredProbes": estimate,
                            "remainingBudget": budget.remaining,
                        }
                    )
                continue

            mprev = _state_effective_model(ref, fingerprint)
            m_last_success = _parse_utc(mprev.get("lastSuccessAt")) if mprev else None
            m_failure_kind = str(mprev.get("failureKind") or "") if mprev else ""
            m_backoff = _parse_utc(mprev.get("backoffUntil")) if mprev else None
            model_cached_capabilities = _clean_capability_summary(
                mprev.get("capabilities") or {}, secrets=secrets
            )
            strict_caps = list(entry.get("strictCapabilities") or ["chat"])
            model_cache_success = bool(
                mprev
                and not m_failure_kind
                and m_last_success is not None
                and m_last_success + timedelta(seconds=SUCCESS_CACHE_SECONDS) > now_dt
                and _capability_cache_covers(strict_caps, model_cached_capabilities)
            )
            model_backoff_active = bool(
                mprev and m_failure_kind and m_backoff is not None and m_backoff > now_dt
            )
            if model_cache_success:
                summary = _clean_capability_summary(mprev.get("capabilities") or {}, secrets=secrets)
                if not summary:
                    summary = _catalog_capability_summary(
                        entry.get("observedEntry") or {}, secrets=secrets
                    )
                model_outcomes[ref] = {
                    "source": "cache",
                    "success": True,
                    "called": False,
                    "cacheHit": True,
                    "probesUsed": 0,
                    "capabilities": summary,
                    "failureKind": "",
                    "message": "cached_healthy",
                    "providerHealthy": True,
                }
                if (
                    "candidate" in entry.get("roles", [])
                    and entry.get("observed")
                    and not entry.get("configured")
                ):
                    pins_for_provider.append(
                        {
                            "modelKey": entry["modelKey"],
                            "modelRef": ref,
                            "upstreamId": entry.get("upstreamId")
                            or str((entry.get("observedEntry") or {}).get("upstreamId") or ""),
                            "label": entry.get("label") or ref,
                        }
                    )
                continue
            if model_backoff_active:
                summary = _clean_capability_summary(mprev.get("capabilities") or {}, secrets=secrets)
                model_outcomes[ref] = {
                    "source": "cache",
                    "success": False,
                    "called": False,
                    "cacheHit": True,
                    "probesUsed": 0,
                    "capabilities": summary,
                    "failureKind": m_failure_kind,
                    "message": "backoff_active",
                    "providerHealthy": True,
                    "backoffUntil": _iso_utc(m_backoff),
                    "skipped": True,
                }
                continue
            if not budget.can_spend(ref, estimate):
                result["deferred"].append(
                    {
                        "providerId": provider_id,
                        "modelRef": ref,
                        "kind": "binding" if "binding" in entry["roles"] else "candidate",
                        "reason": "insufficient_round_budget",
                        "requiredProbes": estimate,
                        "remainingBudget": budget.remaining,
                    }
                )
                summary = _catalog_capability_summary(
                    entry.get("observedEntry") or {}, secrets=secrets
                )
                model_outcomes[ref] = {
                    "source": "deferred",
                    "success": False,
                    "called": False,
                    "cacheHit": False,
                    "probesUsed": 0,
                    "capabilities": summary,
                    "failureKind": "",
                    "message": "insufficient_round_budget",
                    "providerHealthy": True,
                    "deferred": True,
                }
                continue

            outcome = _invoke_probe(
                budget=budget,
                model_ref_key=ref,
                provider_id=provider_id,
                model_ref=ref,
                capabilities=requested_caps,
                estimate=estimate,
                config_path=resolved_config_path,
                catalog_path=resolved_catalog_path,
                secrets=secrets,
                cancel_checker=cancel_checker,
            )
            if _probe_outcome_cancelled(
                outcome, requested_caps, cancel_checker=cancel_checker
            ):
                result["cancelled"] = True
                result["status"] = "cancelled"
                pending_terminal_ids.discard(provider_id)
                model_outcomes[ref] = {
                    "source": "cancelled",
                    "success": False,
                    "called": not bool(outcome.get("deferred")),
                    "cacheHit": False,
                    "probesUsed": int(outcome.get("probesUsed") or 0),
                    "capabilities": _clean_capability_summary(
                        outcome.get("capabilities") or {}, secrets=secrets
                    ),
                    "failureKind": "",
                    "message": "cancelled",
                    "providerHealthy": provider_healthy,
                    "skipped": True,
                }
                continue
            elif outcome.get("deferred"):
                result["deferred"].append(
                    {
                        "providerId": provider_id,
                        "modelRef": ref,
                        "kind": "binding" if "binding" in entry["roles"] else "candidate",
                        "reason": "insufficient_round_budget",
                        "requiredProbes": estimate,
                        "remainingBudget": budget.remaining,
                    }
                )
                summary = _catalog_capability_summary(
                    entry.get("observedEntry") or {}, secrets=secrets
                )
                model_outcomes[ref] = {
                    "source": "deferred",
                    "success": False,
                    "called": False,
                    "cacheHit": False,
                    "probesUsed": 0,
                    "capabilities": summary,
                    "failureKind": "",
                    "message": "insufficient_round_budget",
                    "providerHealthy": True,
                    "deferred": True,
                }
                continue
            summary = _clean_capability_summary(
                outcome.get("capabilities") or {}, secrets=secrets
            )
            if outcome.get("raisedValueError"):
                failure_kind = _classify_failure(
                    error_category="",
                    http_status=outcome.get("httpStatus"),
                    message=outcome.get("error") or "",
                    default="config",
                )
                success = False
                message = _sanitize_text(outcome.get("error") or failure_kind, secrets=secrets)
            else:
                success, failure_kind, message = _evaluate_model_probe(
                    outcome,
                    requested_caps,
                    strict_caps=strict_caps,
                    secrets=secrets,
                )
            if success:
                m_consecutive = 0
                m_backoff = ""
                model_state_entry = {
                    "providerFingerprint": fingerprint,
                    "lastCheckedAt": now_iso,
                    "lastSuccessAt": now_iso,
                    "failureKind": "",
                    "message": "verified",
                    "consecutiveFailures": m_consecutive,
                    "backoffUntil": m_backoff,
                    "capabilities": summary,
                    "probesUsed": int(outcome.get("probesUsed") or 0),
                }
                _record_model_state(ref, model_state_entry)
                model_outcomes[ref] = {
                    "source": "probe",
                    "success": True,
                    "called": True,
                    "cacheHit": False,
                    "probesUsed": int(outcome.get("probesUsed") or 0),
                    "capabilities": summary,
                    "failureKind": "",
                    "message": "verified",
                    "providerHealthy": True,
                }
                if (
                    "candidate" in entry.get("roles", [])
                    and entry.get("observed")
                    and not entry.get("configured")
                ):
                    pins_for_provider.append(
                        {
                            "modelKey": entry["modelKey"],
                            "modelRef": ref,
                            "upstreamId": entry.get("upstreamId")
                            or str((entry.get("observedEntry") or {}).get("upstreamId") or ""),
                            "label": entry.get("label") or ref,
                        }
                    )
            else:
                failure_kind = failure_kind if failure_kind in FAILURE_KINDS else "unknown"
                message = _sanitize_text(message or failure_kind, secrets=secrets)
                model_consecutive = int(mprev.get("consecutiveFailures") or 0) + 1 if mprev else 1
                delay = BACKOFF_STEPS_SECONDS[
                    min(model_consecutive - 1, len(BACKOFF_STEPS_SECONDS) - 1)
                ]
                m_backoff = _iso_utc(now_dt + timedelta(seconds=delay))
                model_state_entry = {
                    "providerFingerprint": fingerprint,
                    "lastCheckedAt": now_iso,
                    "lastSuccessAt": str(mprev.get("lastSuccessAt") or "") if mprev else "",
                    "failureKind": failure_kind,
                    "message": message,
                    "consecutiveFailures": model_consecutive,
                    "backoffUntil": m_backoff,
                    "capabilities": summary,
                    "probesUsed": int(outcome.get("probesUsed") or 0),
                }
                _record_model_state(ref, model_state_entry)
                model_outcomes[ref] = {
                    "source": "probe",
                    "success": False,
                    "called": True,
                    "cacheHit": False,
                    "probesUsed": int(outcome.get("probesUsed") or 0),
                    "capabilities": summary,
                    "failureKind": failure_kind,
                    "message": message,
                    "providerHealthy": True,
                    "backoffUntil": m_backoff,
                }
                failed_model_refs.add(ref)
                if entry.get("configured"):
                    result["proposals"].append(
                        {
                            "action": "disable_model",
                            "target": ref,
                            "providerId": provider_id,
                            "modelRef": ref,
                            "failureKind": failure_kind,
                            "reason": f"model_{failure_kind}",
                            "risk": "high",
                            "requiresConfirmation": True,
                            "executed": False,
                            "before": {
                                "enabled": (
                                    (entry.get("configuredEntry") or {}).get("enabled", True) is True
                                )
                            },
                            "after": {"enabled": False},
                            "detail": "Model verification failed; disabling requires confirmation and was not applied.",
                        }
                    )

        # --------------------------------------------------------------
        # Apply enable/pin changes for a verified healthy provider.
        # --------------------------------------------------------------
        if provider_healthy:
            need_enable_provider = enabled_before is not True
            rep_key = plan["representativeKey"]
            models_before = (
                plan["raw"].get("models") if isinstance(plan["raw"].get("models"), dict) else {}
            )
            rep_model = models_before.get(rep_key) if rep_key else None
            rep_outcome = model_outcomes.get(representative_ref) or {}
            need_enable_model = bool(
                rep_key
                and isinstance(rep_model, dict)
                and rep_model.get("enabled", True) is not True
                and rep_outcome.get("success")
            )
            if not apply:
                if need_enable_provider:
                    _add_planned_change(
                        {
                            "action": "enable_provider",
                            "providerId": provider_id,
                            "modelRef": "",
                            "target": provider_id,
                            "before": {"enabled": enabled_before},
                            "after": {"enabled": True},
                            "reason": "provider_verified_healthy",
                        }
                    )
                if need_enable_model:
                    ref = _safe_model_ref(provider_id, rep_key)
                    _add_planned_change(
                        {
                            "action": "enable_model",
                            "providerId": provider_id,
                            "modelRef": ref,
                            "target": ref,
                            "before": {"enabled": rep_model.get("enabled", True) is True},
                            "after": {"enabled": True},
                            "reason": "representative_model_verified_healthy",
                        }
                    )
                for pin in pins_for_provider:
                    _add_planned_change(
                        {
                            "action": "pin_model",
                            "providerId": provider_id,
                            "modelRef": pin["modelRef"],
                            "target": pin["modelRef"],
                            "before": {"configured": False, "observed": True},
                            "after": {"configured": True, "enabled": True},
                            "reason": "requested_candidate_verified",
                        }
                    )
            elif need_enable_provider or need_enable_model or pins_for_provider:
                reason_provider = (
                    "provider_verified_cached_healthy"
                    if presult["cacheHit"]
                    else "provider_verified_healthy"
                )
                reason_model = (
                    "representative_model_verified_cached_healthy"
                    if presult["cacheHit"]
                    else "representative_model_verified_healthy"
                )
                if _is_cancelled(cancel_checker):
                    result["cancelled"] = True
                    result["status"] = "cancelled"
                    presult["status"] = "skipped"
                    presult["message"] = "cancelled"
                    presult["failureKind"] = ""
                    presult["nextCheckAt"] = ""
                    presult["cacheHit"] = False
                    presult["changed"] = False
                    presult["enabledAfter"] = enabled_before
                    for entry in provider_entry_models:
                        outcome = model_outcomes.get(entry["modelRef"])
                        if outcome:
                            outcome["deferred"] = False
                            outcome["skipped"] = True
                            outcome["success"] = False
                            outcome["message"] = "cancelled"
                            outcome["failureKind"] = ""
                    pending_terminal_ids.discard(provider_id)
                    continue
                commit = _commit_provider_changes(
                    config_path=resolved_config_path,
                    provider_id=provider_id,
                    expected_fingerprint=fingerprint,
                    enable_provider=need_enable_provider,
                    enable_model_key=rep_key if need_enable_model else "",
                    pins=pins_for_provider,
                    reason_provider=reason_provider,
                    reason_model=reason_model,
                    now_iso=now_iso,
                    secrets=secrets,
                )
                if commit.get("ok"):
                    result["changes"].extend(commit.get("changes") or [])
                    audit_additions.extend(commit.get("audit") or [])
                    if commit.get("changes"):
                        presult["changed"] = True
                        for change in commit["changes"]:
                            if change.get("action") == "enable_provider":
                                presult["enabledAfter"] = True
                    pinned_refs = {
                        change.get("modelRef")
                        for change in commit.get("changes") or []
                        if change.get("action") == "pin_model"
                    }
                    for pin in pins_for_provider:
                        if pin["modelRef"] in pinned_refs:
                            model_outcomes.setdefault(pin["modelRef"], {})["pinned"] = True
                    if commit.get("changes"):
                        post_fingerprint = ""
                        try:
                            post_config = read_existing_config_snapshot(resolved_config_path)
                            post_provider = _at(post_config, ("llm", "providers", provider_id))
                            if isinstance(post_provider, dict):
                                post_fingerprint = provider_config_fingerprint(post_provider)
                        except Exception:  # noqa: BLE001 - keep old fingerprint if re-read fails
                            post_fingerprint = ""
                        if post_fingerprint and post_fingerprint != fingerprint:
                            committed_fingerprint_updates[provider_id] = {
                                "old": fingerprint,
                                "new": post_fingerprint,
                            }
                            presult["fingerprint"] = post_fingerprint
                            if provider_id in provider_updates and isinstance(
                                provider_updates[provider_id], dict
                            ):
                                provider_updates[provider_id]["fingerprint"] = post_fingerprint
                            if isinstance(
                                state.get("providers", {}).get(provider_id), dict
                            ):
                                state["providers"][provider_id]["fingerprint"] = post_fingerprint
                            for ref, mstate in list(model_updates.items()):
                                if (
                                    isinstance(mstate, dict)
                                    and str(ref).split("/", 1)[0] == provider_id
                                ):
                                    mstate["providerFingerprint"] = post_fingerprint
                            for ref, mstate in list(
                                (state.get("models") or {}).items()
                            ):
                                if (
                                    isinstance(mstate, dict)
                                    and str(ref).split("/", 1)[0] == provider_id
                                ):
                                    mstate["providerFingerprint"] = post_fingerprint
                elif commit.get("conflict") or commit.get("deferred"):
                    presult["message"] = "provider_config_changed"
                    presult["changed"] = False
                    warnings.append(f"provider_config_changed:{provider_id}")
                    result["deferred"].append(
                        {
                            "providerId": provider_id,
                            "modelRef": representative_ref,
                            "kind": "commit",
                            "reason": "provider_config_changed",
                        }
                    )
                    for entry in provider_entry_models:
                        outcome = model_outcomes.get(entry["modelRef"])
                        if outcome:
                            outcome["deferred"] = True
                            outcome["message"] = "provider_config_changed"
                    try:
                        after_conflict = read_existing_config_snapshot(resolved_config_path)
                        raw_provider = _at(after_conflict, ("llm", "providers", provider_id))
                        if isinstance(raw_provider, dict):
                            presult["enabledAfter"] = raw_provider.get("enabled") is True
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    round_ok = False
                    result.setdefault("errors", []).append(
                        {
                            "providerId": provider_id,
                            "error": commit.get("error") or "transaction_failed",
                            "message": _sanitize_text(
                                commit.get("message") or "", secrets=secrets
                            ),
                            "operationId": commit.get("operationId") or "",
                            "manifestPath": commit.get("manifestPath") or "",
                        }
                    )
                    warnings.append(f"provider_transaction_failed:{provider_id}")
                    # Reflect actual on-disk state after a failed rollback/verify.
                    try:
                        after_failed = read_existing_config_snapshot(resolved_config_path)
                        raw_provider = _at(after_failed, ("llm", "providers", provider_id))
                        if isinstance(raw_provider, dict):
                            presult["enabledAfter"] = raw_provider.get("enabled") is True
                    except Exception:  # noqa: BLE001
                        pass

        # For observed candidates that were not pinned, annotate why afterwards.
        for entry in provider_entry_models:
            if not entry.get("observed") or entry.get("configured"):
                continue
            ref = entry["modelRef"]
            outcome = model_outcomes.get(ref)
            if not outcome:
                continue
            if outcome.get("pinned") or outcome.get("success") and outcome.get("source") in {"probe", "cache"}:
                # success + observed + provider healthy should have scheduled a pin;
                # if pin succeeded it is marked above, otherwise treat as not pinned.
                if not outcome.get("pinned"):
                    outcome["pinSkipped"] = True
            elif presult["status"] == "deferred":
                outcome["deferred"] = True

    # ------------------------------------------------------------------
    # Candidate check reporting.
    # ------------------------------------------------------------------
    for row in candidate_rows:
        if row["status"] == "rejected":
            result["candidateChecks"].append(row)
            continue
        ref = row.get("_planRef") or row.get("canonicalModelRef") or row["modelRef"]
        outcome = model_outcomes.get(ref) or {}
        provider_result = provider_results_by_id.get(row["providerId"], {})
        row["verified"] = bool(outcome.get("success"))
        row["failureKind"] = str(outcome.get("failureKind") or "")
        row["message"] = str(outcome.get("message") or "")
        if outcome.get("pinned"):
            row["pinned"] = True
            row["status"] = "pinned"
            row["reason"] = "verified_and_pinned"
        elif row.get("configured"):
            if outcome.get("success"):
                row["status"] = "verified"
                row["reason"] = "configured_model_verified"
            elif outcome.get("deferred"):
                row["status"] = "deferred"
                row["reason"] = outcome.get("message") or "insufficient_round_budget"
            elif outcome.get("skipped"):
                row["status"] = "skipped"
                row["reason"] = outcome.get("message") or "provider_unavailable"
            elif outcome:
                row["status"] = "failed"
                row["reason"] = outcome.get("failureKind") or outcome.get("message") or "probe_failed"
            else:
                row["status"] = "skipped"
                row["reason"] = "not_probed"
        else:
            if outcome.get("deferred") or provider_result.get("status") == "deferred":
                row["status"] = "deferred"
                row["reason"] = outcome.get("message") or "insufficient_round_budget"
            elif outcome.get("success") and provider_result.get("status") != "healthy":
                row["status"] = "rejected"
                row["reason"] = "provider_not_healthy"
            elif outcome.get("failureKind"):
                row["status"] = "failed"
                row["reason"] = outcome.get("failureKind")
            elif outcome.get("success") and provider_result.get("status") == "healthy":
                row["status"] = "pin_failed"
                row["reason"] = "pin_not_applied"
            else:
                row["status"] = "not_pinned"
                row["reason"] = outcome.get("message") or "provider_not_verified"
        row.pop("_planRef", None)
        result["candidateChecks"].append(row)

    # ------------------------------------------------------------------
    # Binding checks (read-only; W4 owns Agent binding repair).
    # ------------------------------------------------------------------
    final_config = config
    if apply and result["changes"]:
        try:
            final_config = read_existing_config_snapshot(resolved_config_path)
        except Exception:  # noqa: BLE001
            final_config = config
    for row in binding_rows:
        model_ref = row["modelRef"]
        slot = row["slot"]
        agent_id = row["agentId"]
        provider_id = row.get("providerId") or ""
        model_key = row.get("modelKey") or ""
        canonical_ref = row.get("canonicalModelRef") or ""
        provider_result = provider_results_by_id.get(provider_id, {})
        provider_present = bool(provider_result)
        provider_enabled = bool(provider_result.get("enabledAfter")) if provider_present else False
        credential_ready = bool(provider_result.get("credentialReady")) if provider_present else False
        provider_healthy = provider_result.get("status") == "healthy"
        provider_failure = str(provider_result.get("failureKind") or "")
        reasons: list[str] = []
        if row.get("invalid"):
            model_exists = False
            model_configured = False
            model_enabled = False
            reasons.append("invalid_model_ref")
        elif row.get("providerMissing"):
            model_exists = False
            model_configured = False
            model_enabled = False
            reasons.append("provider_missing")
        else:
            lookup = row.get("lookupResolved") or {}
            model_configured = bool(lookup.get("configured"))
            model_exists = bool(
                model_configured
                or (lookup.get("observed") and lookup.get("observedEligible"))
            )
            if not model_exists:
                reasons.append(
                    "model_not_found"
                    if not lookup.get("observed")
                    else (lookup.get("observedReason") or "model_not_available")
                )
            final_provider = _at(final_config, ("llm", "providers", provider_id))
            model_entry = (
                (final_provider.get("models") or {}).get(model_key)
                if isinstance(final_provider, dict)
                and isinstance(final_provider.get("models"), dict)
                else None
            )
            model_enabled = bool(isinstance(model_entry, dict) and model_entry.get("enabled", True) is not False)
            if model_exists and not model_configured:
                reasons.append("model_not_configured")
                model_enabled = False
            if model_configured and not model_enabled:
                reasons.append("model_disabled")
        if provider_present and not provider_enabled:
            reasons.append("provider_disabled")
        if provider_present and not credential_ready:
            reasons.append("credential_missing")
        if provider_present and not provider_healthy:
            if provider_result.get("status") in {"unhealthy", "config_error"} or (
                provider_result.get("message") == "backoff_active"
            ):
                reasons.append("provider_unhealthy")
        outcome = model_outcomes.get(canonical_ref) or model_outcomes.get(model_ref) or {}
        capabilities = _clean_capability_summary(
            outcome.get("capabilities") or {}, secrets=secrets
        )
        if not capabilities:
            observed_entry = (row.get("lookupResolved") or {}).get("observedEntry")
            capabilities = _catalog_capability_summary(
                observed_entry if isinstance(observed_entry, dict) else {},
                secrets=secrets,
            )
        plan_entry = model_plan.get(canonical_ref) or model_plan.get(model_ref) or {}
        required_caps = list(plan_entry.get("strictCapabilities") or [])
        if not required_caps:
            required_caps = ["image_input"] if slot == "vision" else ["chat"]
        for capability in required_caps:
            entry = capabilities.get(capability)
            if not isinstance(entry, dict):
                continue
            value = str(entry.get("value") or "").lower()
            verification = str(entry.get("verificationStatus") or "").lower()
            if value == "unsupported" or verification in _FAILED_VERIFICATION_STATUSES:
                reasons.append(
                    f"{capability}_unsupported"
                    if value == "unsupported"
                    else f"{capability}_failed"
                )
        outcome_failure = str(outcome.get("failureKind") or "")
        if outcome_failure and outcome_failure not in FAILURE_KINDS:
            outcome_failure = "unknown"
        if outcome_failure and not any(
            reason.startswith("provider_") for reason in reasons
        ):
            reasons.append("model_probe_failed")
        # dedupe reasons preserving order
        deduped_reasons: list[str] = []
        for reason in reasons:
            if reason not in deduped_reasons:
                deduped_reasons.append(reason)
        needs_repair = bool(deduped_reasons)
        result["bindingChecks"].append(
            {
                "agentId": agent_id,
                "slot": slot,
                "modelRef": model_ref,
                "canonicalModelRef": canonical_ref,
                "modelExists": bool(model_exists),
                "modelConfigured": bool(model_configured),
                "modelEnabled": bool(model_enabled),
                "providerId": provider_id,
                "providerPresent": provider_present,
                "providerEnabled": provider_enabled,
                "credentialReady": credential_ready,
                "providerCredentialReady": credential_ready,
                "providerHealthy": provider_healthy,
                "capabilities": capabilities,
                "capabilitySummary": capabilities,
                "requiredCapabilities": required_caps,
                "failureKind": outcome_failure or provider_failure,
                "needsRepair": needs_repair,
                "reasons": deduped_reasons,
                "changedBinding": False,
            }
        )

    result["plannedChanges"] = planned_changes

    # ------------------------------------------------------------------
    # High-risk proposals for failed defaults (never executed).
    # ------------------------------------------------------------------
    failed_provider_set = set(failed_provider_ids)
    failed_model_set = set(failed_model_refs)
    healthy_refs: list[str] = []
    for ref, outcome in model_outcomes.items():
        if outcome.get("success"):
            healthy_refs.append(ref)

    def _is_failed_ref(model_ref: str) -> bool:
        parsed = _parse_model_ref(model_ref)
        if parsed is None:
            return False
        provider_id, key = parsed
        if provider_id in failed_provider_set:
            return True
        if model_ref in failed_model_set:
            return True
        provider_result = provider_results_by_id.get(provider_id, {})
        if provider_result.get("status") in {"unhealthy", "config_error"}:
            return True
        return False

    profiles = _at(final_config, ("llm", "profiles"), {})
    if isinstance(profiles, dict):
        for profile_id, profile in profiles.items():
            if not isinstance(profile, dict):
                continue
            model_ref = str(profile.get("model_ref") or "").strip()
            if model_ref and _is_failed_ref(model_ref):
                result["proposals"].append(
                    {
                        "action": "change_default_model",
                        "target": f"llm.profiles.{profile_id}",
                        "profileId": str(profile_id),
                        "currentModelRef": model_ref,
                        "suggestedModelRefs": sorted(set(healthy_refs))[:5],
                        "reason": "default_profile_references_failed_model",
                        "risk": "high",
                        "requiresConfirmation": True,
                        "executed": False,
                    }
                )
    for target_name, path in (
        ("image2", ("tools", "image2")),
        ("git", ("git",)),
    ):
        node = _at(final_config, path, {})
        if not isinstance(node, dict):
            continue
        key = "default_model_ref" if target_name == "image2" else "commit_message_model_ref"
        model_ref = str(node.get(key) or "").strip()
        if model_ref and _is_failed_ref(model_ref):
            result["proposals"].append(
                {
                    "action": "change_default_model",
                    "target": ".".join((*path, key)),
                    "currentModelRef": model_ref,
                    "suggestedModelRefs": sorted(set(healthy_refs))[:5],
                    "reason": f"{target_name}_default_references_failed_model",
                    "risk": "high",
                    "requiresConfirmation": True,
                    "executed": False,
                }
            )

    # ------------------------------------------------------------------
    # Persist state (apply only) under short cross-process lock.
    # ------------------------------------------------------------------
    if apply:
        try:
            with cross_process_file_lock(state_path, timeout=state_lock_timeout):
                latest_warnings: list[str] = []
                latest = _load_state_file(state_path, latest_warnings)
                for warning in latest_warnings:
                    if warning not in warnings:
                        warnings.append(warning)
                providers_target = latest.setdefault("providers", {})
                if not isinstance(providers_target, dict):
                    providers_target = {}
                    latest["providers"] = providers_target
                providers_target.update(provider_updates)
                models_target = latest.setdefault("models", {})
                if not isinstance(models_target, dict):
                    models_target = {}
                    latest["models"] = models_target
                models_target.update(model_updates)
                for committed_provider_id, fingerprint_info in committed_fingerprint_updates.items():
                    committed_fingerprint = str(fingerprint_info.get("new") or "")
                    if not committed_fingerprint:
                        continue
                    provider_target = providers_target.get(committed_provider_id)
                    if isinstance(provider_target, dict):
                        provider_target["fingerprint"] = committed_fingerprint
                    for ref, model_target in models_target.items():
                        if (
                            isinstance(model_target, dict)
                            and str(ref).split("/", 1)[0] == committed_provider_id
                        ):
                            model_target["providerFingerprint"] = committed_fingerprint
                pending_target = latest.setdefault("pendingRechecks", {})
                if not isinstance(pending_target, dict):
                    pending_target = {}
                    latest["pendingRechecks"] = pending_target
                pending_remove_ids = pending_in_scope_ids & pending_terminal_ids
                for provider_id in sorted(pending_remove_ids):
                    consumed_entry = pending_snapshots.get(provider_id)
                    if provider_id in pending_target and pending_target.get(provider_id) == consumed_entry:
                        pending_target.pop(provider_id, None)
                new_audit = [
                    item
                    for item in (latest.get("audit") if isinstance(latest.get("audit"), list) else [])
                    if isinstance(item, dict)
                ] + audit_additions
                latest["audit"] = new_audit[-MAX_AUDIT_ENTRIES:]
                latest["schemaVersion"] = MODEL_STEWARD_STATE_SCHEMA_VERSION
                latest["updatedAt"] = now_iso
                if (
                    provider_updates
                    or model_updates
                    or pending_remove_ids
                    or audit_additions
                    or committed_fingerprint_updates
                    or state_recovered
                ):
                    saved, save_error = _save_state_file(state_path, latest)
                    if not saved:
                        warnings.append(save_error or "state_file_write_failed")
        except Exception:  # noqa: BLE001
            warnings.append("state_lock_failed")
    result["audit"] = audit_additions
    result["providers"] = provider_results
    result["models"] = [
        {
            "modelRef": ref,
            "providerId": entry["providerId"],
            "roles": list(entry.get("roles") or []),
            "capabilities": _clean_capability_summary(
                (model_outcomes.get(ref) or {}).get("capabilities") or {}, secrets=secrets
            ),
            "probesUsed": int((model_outcomes.get(ref) or {}).get("probesUsed") or 0),
            "status": (
                "verified"
                if (model_outcomes.get(ref) or {}).get("success")
                else "deferred"
                if (model_outcomes.get(ref) or {}).get("deferred")
                else "skipped"
                if (model_outcomes.get(ref) or {}).get("skipped")
                else "failed"
                if (model_outcomes.get(ref) or {}).get("failureKind")
                else "planned"
            ),
            "failureKind": str((model_outcomes.get(ref) or {}).get("failureKind") or ""),
            "cacheHit": bool((model_outcomes.get(ref) or {}).get("cacheHit")),
            "message": str((model_outcomes.get(ref) or {}).get("message") or ""),
            "backoffUntil": str(
                (model_outcomes.get(ref) or {}).get("backoffUntil")
                or (state.get("models", {}).get(ref) or {}).get("backoffUntil")
                or ""
            ),
            "nextCheckAt": str(
                (state.get("models", {}).get(ref) or {}).get("nextCheckAt")
                or (
                    _iso_utc(
                        (_parse_utc((state.get("models", {}).get(ref) or {}).get("lastSuccessAt")) or now_dt)
                        + timedelta(seconds=SUCCESS_CACHE_SECONDS)
                    )
                    if (state.get("models", {}).get(ref) or {}).get("lastSuccessAt")
                    else ""
                )
            ),
            "pinned": bool((model_outcomes.get(ref) or {}).get("pinned")),
        }
        for ref, entry in model_plan.items()
    ]
    result["budget"] = {
        "maxCalls": max_calls,
        "usedCalls": budget.used_calls,
        "remainingCalls": budget.remaining,
    }
    if result.get("cancelled"):
        result["status"] = "cancelled"
        result["partial"] = bool(budget.used_calls > 0 or result.get("changes"))
    result["ok"] = bool(result.get("ok")) and round_ok
    result["finishedAt"] = now_iso
    return result


def _round_in_progress_result(
    now: Any,
    round_budget: Any,
) -> dict[str, Any]:
    max_calls = _coerce_round_budget(round_budget)
    try:
        _, now_iso = _coerce_now(now)
    except ValueError:
        now_iso = ""
    return {
        "ok": True,
        "status": "skipped",
        "skipped": True,
        "reason": "round_in_progress",
        "cancelled": False,
        "mode": "apply",
        "startedAt": now_iso,
        "finishedAt": now_iso,
        "budget": {"maxCalls": max_calls, "usedCalls": 0, "remainingCalls": max_calls},
        "providers": [],
        "models": [],
        "changes": [],
        "proposals": [],
        "bindingChecks": [],
        "deferred": [],
        "warnings": ["round_in_progress"],
        "audit": [],
        "plannedChanges": [],
        "candidateChecks": [],
    }


def run_config_steward_round(
    *,
    apply: bool = True,
    config_path: str | Path | None = None,
    catalog_path: str | Path | None = None,
    now: str | datetime | None = None,
    force_provider_ids: list[str] | tuple[str, ...] | set[str] | str | None = None,
    candidates: list[dict[str, Any]] | dict[str, Any] | None = None,
    round_budget: int = DEFAULT_ROUND_BUDGET,
    cancel_checker: Any = None,
) -> dict[str, Any]:
    """Run one steward round under a non-blocking cross-process round lock."""

    apply_flag = bool(apply)
    if not apply_flag:
        return _run_config_steward_round_body(
            apply=False,
            config_path=config_path,
            catalog_path=catalog_path,
            now=now,
            force_provider_ids=force_provider_ids,
            candidates=candidates,
            round_budget=round_budget,
            cancel_checker=cancel_checker,
        )
    try:
        resolved_config_path = resolve_config_path(config_path)
        state_path = resolve_model_steward_state_path(resolved_config_path)
        round_lock_target = state_path.with_name(ROUND_LOCK_FILENAME)
    except Exception:  # noqa: BLE001 - let body surface path errors consistently
        return _run_config_steward_round_body(
            apply=True,
            config_path=config_path,
            catalog_path=catalog_path,
            now=now,
            force_provider_ids=force_provider_ids,
            candidates=candidates,
            round_budget=round_budget,
            cancel_checker=cancel_checker,
        )

    try:
        lock_cm = cross_process_file_lock(
            round_lock_target, timeout=ROUND_LOCK_TIMEOUT_SECONDS
        )
        lock_cm.__enter__()
    except Exception:  # noqa: BLE001 - contention or lock setup failure fails closed
        return _round_in_progress_result(now, round_budget)
    try:
        return _run_config_steward_round_body(
            apply=True,
            config_path=config_path,
            catalog_path=catalog_path,
            now=now,
            force_provider_ids=force_provider_ids,
            candidates=candidates,
            round_budget=round_budget,
            cancel_checker=cancel_checker,
        )
    finally:
        try:
            lock_cm.__exit__(None, None, None)
        except Exception:  # noqa: BLE001 - never mask the round result on release
            pass


def request_provider_recheck(
    provider_id: str,
    *,
    reason: str = "explicit_recheck",
    config_path: str | Path | None = None,
    now: str | datetime | None = None,
) -> dict[str, Any]:
    """Queue an explicit single-provider recheck for the next steward round."""

    warnings: list[str] = []
    response: dict[str, Any] = {
        "ok": False,
        "providerId": str(provider_id or "").strip(),
        "queued": False,
        "recheckQueued": False,
        "reason": "",
        "requestedAt": "",
        "warnings": warnings,
    }
    try:
        canonical_provider_id = validate_provider_id(provider_id)
    except ValueError:
        response["error"] = "invalid_provider_id"
        return response
    response["providerId"] = canonical_provider_id
    try:
        now_dt, now_iso = _coerce_now(now)
    except ValueError as exc:
        response["error"] = "invalid_now"
        response["message"] = str(exc)
        return response
    response["requestedAt"] = now_iso
    _ = now_dt
    try:
        resolved_config_path = resolve_config_path(config_path)
        state_path = resolve_model_steward_state_path(resolved_config_path)
    except Exception as exc:  # noqa: BLE001
        response["error"] = "path_resolution_failed"
        response["message"] = _sanitize_text(str(exc) or type(exc).__name__)
        return response
    try:
        config = read_existing_config_snapshot(resolved_config_path)
    except Exception as exc:  # noqa: BLE001
        response["error"] = "config_unavailable"
        response["message"] = _sanitize_text(str(exc) or "config unavailable")
        return response
    providers_raw = _at(config, ("llm", "providers"))
    if not isinstance(providers_raw, dict) or not isinstance(providers_raw.get(canonical_provider_id), dict):
        response["error"] = "unknown_provider"
        return response
    secrets = _collect_redaction_secrets(providers_raw)
    safe_reason = _sanitize_text(
        reason or "explicit_recheck", secrets=secrets, limit=200
    ) or "explicit_recheck"
    response["reason"] = safe_reason
    try:
        with cross_process_file_lock(state_path, timeout=10.0):
            state = _load_state_file(state_path, warnings)
            pending = state.setdefault("pendingRechecks", {})
            if not isinstance(pending, dict):
                pending = {}
                state["pendingRechecks"] = pending
            pending[canonical_provider_id] = {
                "reason": safe_reason,
                "requestedAt": now_iso,
            }
            state["schemaVersion"] = MODEL_STEWARD_STATE_SCHEMA_VERSION
            state["updatedAt"] = now_iso
            saved, save_error = _save_state_file(state_path, state)
            if not saved:
                response["error"] = "state_write_failed"
                response["message"] = save_error
                return response
    except Exception as exc:  # noqa: BLE001
        response["error"] = "state_lock_failed"
        response["message"] = _sanitize_text(str(exc) or type(exc).__name__)
        return response
    response["ok"] = True
    response["queued"] = True
    response["recheckQueued"] = True
    response["queuedAt"] = now_iso
    response["pendingCount"] = len(state.get("pendingRechecks") or {})
    return response


__all__ = [
    "BACKOFF_STEPS_SECONDS",
    "DEFAULT_CANDIDATE_CAPABILITIES",
    "DEFAULT_ROUND_BUDGET",
    "FAILURE_KINDS",
    "MAX_AUDIT_ENTRIES",
    "MODEL_STEWARD_STATE_SCHEMA_VERSION",
    "PROVIDER_HEALTH_CAPABILITIES",
    "ROUND_LOCK_FILENAME",
    "ROUND_LOCK_TIMEOUT_SECONDS",
    "SUCCESS_CACHE_SECONDS",
    "provider_config_fingerprint",
    "request_provider_recheck",
    "run_config_steward_round",
]
