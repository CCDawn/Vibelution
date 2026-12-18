"""Bounded runtime capability probes for configured LLM models.

The service collects the five core capabilities required by the personal
assistant configuration chain:

- ``chat``: minimal text call succeeded.
- ``tool_calling``: minimal tool request returned a tool call.
- ``reasoning_effort``: bounded probe of declared effort tiers.
- ``image_input``: tiny image request with reply-confirmed semantics.
- ``context_window``: declared value only; no large request is ever sent.

Runtime observations are written to the derived model catalog through
``config.model_catalog`` helpers. Declarations and catalog evidence are read
from the saved operator config / catalog with explicit provenance; unknown is
never treated as confirmed, and weak/failed observations never overwrite an
existing supported/unsupported confirmation (unless the provider fingerprint
changed). Secrets and full upstream URLs never enter results or catalog data.
"""

from __future__ import annotations

import copy
import queue
import re
import threading
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from config import AppConfig
from config.chatgpt_subscription import is_subscription_provider
from config.llm_credentials import resolve_credential_ref
from config.llm_identity import (
    make_model_ref,
    provider_discovery_fingerprint,
    split_model_ref,
    validate_provider_id,
)
from config.llm_projection import project_v2_llm_for_runtime
from config.llm_security import (
    coerce_llm_runtime_probe_timeout,
    redact_llm_probe_error,
    validate_llm_provider_target,
)
from config.model_catalog import (
    CAPABILITY_SOURCE_PRIORITY,
    CAPABILITY_VALUES,
    classify_capability_error,
    empty_model_catalog_state,
    load_model_catalog_state,
    record_model_capability_observation,
    record_model_context_window_observation,
    record_model_reasoning_contract,
    record_model_verification,
    save_model_catalog_state,
)
from config.paths import resolve_config_path, resolve_model_catalog_state_path
from config.protocol_families import apply_model_entry_family_defaults
from config.public_config import curated_catalog_capabilities, read_existing_config_snapshot
from config.runtime_capabilities import CONFIRMED_IMAGE_INPUT_CONFIDENCE
from core.llm import LLMInvocationContext, invoke_llm
from core.llm.image_input_feedback import extract_response_text, reply_confirms_image_content
from core.llm.reasoning_effort import normalize_reasoning_effort


CORE_CAPABILITIES = (
    "chat",
    "tool_calling",
    "reasoning_effort",
    "image_input",
    "context_window",
)
MAX_PROBES_PER_MODEL = 3
_PROBE_TIMEOUT_GRACE_SECONDS = 0.5
_PROBE_WORKER_SLOTS = threading.BoundedSemaphore(2)
_PROBE_MAX_OUTPUT_TOKENS = {
    "chat": 64,
    "tool_calling": 128,
    "image_input": 64,
    "reasoning_effort": 512,
}

_CAPABILITY_ALIASES = {
    "chat": "chat",
    "conversation": "chat",
    "dialogue": "chat",
    "chat_available": "chat",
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
    "thinking_effort": "reasoning_effort",
    "image_input": "image_input",
    "image": "image_input",
    "vision": "image_input",
    "multimodal": "image_input",
    "supports_image_input": "image_input",
    "context_window": "context_window",
    "context": "context_window",
    "context_length": "context_window",
    "max_context_window": "context_window",
}

_DECLARED_CAPABILITY_KEYS = {
    "chat": ("chat", "chat_available", "dialogue", "supports_chat"),
    "tool_calling": (
        "tool_calling",
        "supports_tool_calling",
        "tools",
        "toolCalling",
        "supportsToolCalling",
    ),
    "image_input": (
        "image_input",
        "supports_image_input",
        "imageInput",
        "supportsImageInput",
        "vision",
        "supports_vision",
    ),
    "reasoning_effort": (
        "reasoning_effort",
        "supports_reasoning_effort",
        "reasoningEffort",
        "supportsReasoningEffort",
    ),
}

_TOOL_PROBE_NAME = "capability_probe_ping"
_TOOL_PROBE_SCHEMA = {
    "type": "function",
    "function": {
        "name": _TOOL_PROBE_NAME,
        "description": "Report that tool calling works. Call this tool immediately.",
        "parameters": {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": "A short echo message such as ok",
                }
            },
            "required": [],
            "additionalProperties": False,
        },
    },
}
_TOOL_PROBE_MESSAGES = [
    {
        "role": "user",
        "content": (
            "Call the capability_probe_ping tool now with message \"ok\". "
            "Do not answer with plain text."
        ),
    }
]
_CHAT_PROBE_MESSAGES = [{"role": "user", "content": "Reply with the single word OK."}]
_IMAGE_INPUT_PROBE_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAe0lEQVR42rXNERfCUBgA0O/ZwzAcDsMwHIbDcDgcPgyH"
    "w3AYhmE4HIbDMNyvuOdcvymi5AgnRdbBQQdHHVQ6qHVw0sFZBxcdNDq46qDVwU0HnQ56HQw6KDq462DUwaSDhw5mHTx1"
    "8NLBWwcfHSw6WHXw1cGmg58O/jbYARzfPqF3HHsQAAAAAElFTkSuQmCC"
)
_IMAGE_INPUT_UNSUPPORTED_PATTERNS = (
    "no endpoints found that support image input",
    "does not support image input",
    "doesn't support image input",
    "unsupported image",
    "unsupported content type",
    "vision is not supported",
    "image input is not supported",
    "does not support vision",
)
_IMAGE_INPUT_MESSAGES = [
    {
        "role": "user",
        "content": [
            {
                "type": "text",
                "text": "In one short sentence, describe what you see in this image.",
            },
            {"type": "image_url", "image_url": {"url": _IMAGE_INPUT_PROBE_DATA_URL}},
        ],
    }
]
_REASONING_PROBE_MESSAGES = [{"role": "user", "content": "Reply with the single word OK."}]

_RECORDABLE_REASONING_VALUES = {
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
    "ultra",
}

_URL_PATTERN = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
_SECRET_HEADER_PATTERN = re.compile(
    r"(?i)\b(bearer|api[_-]?key|authorization|x-api-key)\s*[:=]\s*\S+"
)
_PENDING_SECRET_PATTERN = re.compile(r"(?i)pending-secret:[A-Za-z0-9_\-]+")

_CATALOG_CANDIDATE_PRIORITY = {
    "operator_override": 55,
    "runtime_probe": 45,
    "provider_endpoint": 30,
    "curated_snapshot": 20,
    "driver_default": 10,
}
_CONFIG_DECLARED_PRIORITY = 60
_VERIFIED_PROBE_PRIORITY = 100
_UNVERIFIED_PROBE_PRIORITY = 50
_HTTP_STATUS_DETAIL_KEYS = ("httpStatus", "http_status", "status_code", "statusCode")


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _probe_route_id(model_ref: str) -> str:
    safe = "".join(ch if ch.isalnum() else "_" for ch in str(model_ref or "").strip().lower()).strip("_")
    return f"__capability_probe_{safe or 'model'}"


def _normalize_capabilities(capabilities: list[str] | tuple[str, ...] | set[str] | str | None) -> list[str]:
    if capabilities is None:
        return list(CORE_CAPABILITIES)
    if isinstance(capabilities, str):
        raw_items: list[Any] = [capabilities]
    elif isinstance(capabilities, (list, tuple, set, frozenset)):
        raw_items = list(capabilities)
    else:
        raise ValueError("capabilities must be a list of capability names")
    normalized: list[str] = []
    for raw in raw_items:
        key = str(raw or "").strip().lower()
        canonical = _CAPABILITY_ALIASES.get(key)
        if canonical is None:
            raise ValueError(f"unsupported capability: {raw}")
        if canonical not in normalized:
            normalized.append(canonical)
    return normalized


def _sanitize_probe_error(message: Any, *, api_key: str | None = None) -> str:
    text = redact_llm_probe_error(str(message or ""), api_key=api_key)
    text = _SECRET_HEADER_PATTERN.sub(lambda match: f"{match.group(1)}=[redacted]", text)
    text = _PENDING_SECRET_PATTERN.sub("pending-secret:[redacted]", text)

    def _redact_url(match: re.Match[str]) -> str:
        raw = match.group(0).rstrip(".,);")
        try:
            parsed = urlparse(raw)
            host = parsed.hostname or "redacted"
            return f"{parsed.scheme or 'https'}://{host}/[redacted]"
        except Exception:  # noqa: BLE001 - redaction must never raise
            return "[redacted-url]"

    text = _URL_PATTERN.sub(_redact_url, text)
    text = " ".join(text.strip().split())
    if len(text) > 240:
        text = f"{text[:237]}..."
    return text


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _coerce_http_status(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        status = value
    elif isinstance(value, str) and value.strip().isdigit():
        status = int(value.strip())
    else:
        return None
    return status if 100 <= status <= 599 else None


def _extract_exception_http_status(details: Any) -> int | None:
    if not isinstance(details, Mapping):
        return None
    for key in _HTTP_STATUS_DETAIL_KEYS:
        status = _coerce_http_status(details.get(key))
        if status is not None:
            return status
    return None


def _result_http_status(result: Any) -> int | None:
    if not isinstance(result, Mapping):
        return None
    for key in _HTTP_STATUS_DETAIL_KEYS:
        status = _coerce_http_status(result.get(key))
        if status is not None:
            return status
    return None


def _normalize_error_category(error: Any, category: Any) -> str:
    text = str(error or "").strip()
    if not text:
        return ""
    raw = " ".join(str(category or "").split())
    return raw[:64] if raw else "other"


def _failure_category(result: Mapping[str, Any], error: str, *, api_key: str | None) -> str:
    raw = str(result.get("error_category") or "").strip()
    if raw:
        sanitized = _sanitize_probe_error(raw, api_key=api_key)[:64]
        return sanitized or "other"
    if error:
        return classify_capability_error(error) or "other"
    return ""


def _cancel_reason(cancel_checker: Any) -> str:
    if not callable(cancel_checker):
        return ""
    try:
        value = cancel_checker()
    except Exception:  # noqa: BLE001 - cancellation check must not break probes
        value = ""
    if isinstance(value, str):
        return value.strip()
    event = getattr(cancel_checker, "_vibelution_stop_event", None)
    if isinstance(event, threading.Event) and event.is_set():
        return "stop_requested"
    return "cancelled" if value is True else ""


def _coerce_declared_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, dict):
        return _coerce_declared_bool(value.get("value"))
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"supported", "true", "yes", "on", "enabled"}:
            return True
        if normalized in {"unsupported", "false", "no", "off", "disabled"}:
            return False
    return None


def _read_declared_bool(entry: Any, keys: tuple[str, ...]) -> bool | None:
    if not isinstance(entry, dict):
        return None
    capabilities = entry.get("capabilities") if isinstance(entry.get("capabilities"), dict) else {}
    for scope in (capabilities, entry):
        for key in keys:
            if key in scope:
                parsed = _coerce_declared_bool(scope.get(key))
                if parsed is not None:
                    return parsed
    return None


def _resolve_model_key(
    provider_id: str,
    requested_ref: str,
    models: dict[str, Any],
    catalog_models: dict[str, Any],
) -> tuple[str, str]:
    provider_id_value = validate_provider_id(provider_id)
    requested = str(requested_ref or "").strip()
    if not requested:
        raise ValueError("model_ref is required")
    if "/" in requested:
        ref_provider, ref_key = split_model_ref(requested)
        if ref_provider != provider_id_value:
            raise ValueError(f"model_ref provider does not match provider_id: {requested}")
        lookup = ref_key
    else:
        lookup = requested
    if lookup in models and isinstance(models.get(lookup), dict):
        return lookup, ""
    for model_key, entry in models.items():
        if isinstance(entry, dict) and str(entry.get("upstream_id") or "").strip() == lookup:
            return str(model_key), ""
    if lookup in catalog_models and isinstance(catalog_models.get(lookup), dict):
        return lookup, ""
    for model_key, entry in catalog_models.items():
        if isinstance(entry, dict) and str(entry.get("upstreamId") or "").strip() == lookup:
            return str(model_key), ""
    raise ValueError(f"unknown model for provider `{provider_id_value}`: {requested}")


def _resolve_target(
    provider_id: str,
    model_ref: str,
    *,
    config_path: str | Path | None,
    catalog_path: str | Path | None,
) -> dict[str, Any]:
    provider_id_value = validate_provider_id(provider_id)
    config_file = resolve_config_path(config_path)
    raw_public = read_existing_config_snapshot(config_file)
    llm_raw = raw_public.get("llm") if isinstance(raw_public, dict) else None
    if not isinstance(llm_raw, dict):
        raise ValueError("llm config is required")
    try:
        schema_version = int(llm_raw.get("schema_version") or 2)
    except (TypeError, ValueError):
        schema_version = 0
    if schema_version != 2:
        raise ValueError("schema v2 LLM config is required for capability probes")
    providers = llm_raw.get("providers")
    if not isinstance(providers, dict):
        raise ValueError("llm.providers is required")
    provider_raw = providers.get(provider_id_value)
    if not isinstance(provider_raw, dict):
        raise ValueError(f"unknown LLM provider: {provider_id_value}")
    try:
        provider_fingerprint = provider_discovery_fingerprint(provider_raw)
    except ValueError as exc:
        raise ValueError("invalid provider configuration for capability probe") from exc

    catalog_file = (
        Path(catalog_path).expanduser().resolve()
        if catalog_path is not None
        else resolve_model_catalog_state_path(config_file)
    )
    catalog_unavailable = False
    try:
        catalog_state = load_model_catalog_state(catalog_file)
    except (OSError, ValueError):
        catalog_state = empty_model_catalog_state()
        catalog_unavailable = True
    catalog_providers = catalog_state.get("providers", {}) if isinstance(catalog_state, dict) else {}
    catalog_provider = (
        catalog_providers.get(provider_id_value, {}) if isinstance(catalog_providers, dict) else {}
    )
    catalog_provider = catalog_provider if isinstance(catalog_provider, dict) else {}
    catalog_models_raw = catalog_provider.get("models", {})
    catalog_models = catalog_models_raw if isinstance(catalog_models_raw, dict) else {}
    models_raw = provider_raw.get("models", {})
    models = models_raw if isinstance(models_raw, dict) else {}

    model_key, _unused = _resolve_model_key(
        provider_id_value,
        str(model_ref or "").strip(),
        models,
        catalog_models,
    )
    canonical_ref = make_model_ref(provider_id_value, model_key)
    model_raw = models.get(model_key) if isinstance(models.get(model_key), dict) else None
    catalog_model = (
        catalog_models.get(model_key) if isinstance(catalog_models.get(model_key), dict) else {}
    )

    probe_public = copy.deepcopy(raw_public)
    probe_llm = probe_public.setdefault("llm", {})
    probe_providers = probe_llm.setdefault("providers", {})
    probe_provider = probe_providers.get(provider_id_value)
    if not isinstance(probe_provider, dict):
        raise ValueError(f"unknown LLM provider: {provider_id_value}")
    probe_models = probe_provider.setdefault("models", {})
    if not isinstance(probe_models, dict):
        raise ValueError(f"llm.providers.{provider_id_value}.models must be an object")

    if model_raw is None:
        availability = str(catalog_model.get("availability") or "").strip().lower()
        catalog_provider_fp = str(catalog_provider.get("providerFingerprint") or "").strip()
        if (
            availability != "observed"
            or bool(catalog_provider.get("catalogStale"))
            or (catalog_provider_fp and catalog_provider_fp != provider_fingerprint)
        ):
            raise ValueError(
                f"model is not a configured or current observed provider model: {canonical_ref}"
            )
        upstream_id = str(catalog_model.get("upstreamId") or "").strip()
        if not upstream_id:
            raise ValueError(f"observed model is missing upstream id: {canonical_ref}")
        protocols = probe_provider.get("protocols") if isinstance(probe_provider.get("protocols"), dict) else {}
        model_raw = {
            "upstream_id": upstream_id,
            "label": str(catalog_model.get("label") or upstream_id),
            "enabled": True,
            "wire_protocol": str(protocols.get("default") or ""),
            "interaction_contract": "tool_chat",
            "defaults": {
                "max_output_tokens": 32,
                "timeout": 60,
                "connect_timeout": 10,
                "streaming": False,
                "tool_calling_mode": "auto",
            },
        }
        probe_models[model_key] = copy.deepcopy(model_raw)

    route_id = _probe_route_id(canonical_ref)
    profiles = probe_llm.setdefault("profiles", {})
    if not isinstance(profiles, dict):
        raise ValueError("llm.profiles must be an object")
    profiles[route_id] = {
        "label": "Model capability probe",
        "model_ref": canonical_ref,
        "overrides": {},
    }
    projected_public = project_v2_llm_for_runtime(probe_public)
    projected_llm = projected_public.get("llm", {}) if isinstance(projected_public, dict) else {}
    runtime_provider = (
        projected_llm.get("providers", {}).get(provider_id_value)
        if isinstance(projected_llm.get("providers"), dict)
        else {}
    )
    runtime_provider = runtime_provider if isinstance(runtime_provider, dict) else {}
    runtime_model = (
        projected_llm.get("model_library", {}).get(canonical_ref)
        if isinstance(projected_llm.get("model_library"), dict)
        else {}
    )
    runtime_model = runtime_model if isinstance(runtime_model, dict) else {}
    declaration_entry = apply_model_entry_family_defaults(runtime_model)

    setup_error = ""
    api_key: str | None = None
    api_key_source = "not-required"
    requires_api_key = bool(
        runtime_provider.get("requires_api_key", provider_raw.get("requires_credential", True))
    )
    if is_subscription_provider(provider_raw):
        api_key_source = "oauth:chatgpt"
    elif requires_api_key:
        credential_ref = str(
            provider_raw.get("credential_ref") or runtime_provider.get("credential_ref") or ""
        ).strip()
        resolution = None
        if credential_ref:
            try:
                resolution = resolve_credential_ref(credential_ref, resolve_secret=True)
            except ValueError:
                resolution = None
        secret = str(getattr(resolution, "secret", "") or "").strip() if resolution else ""
        if secret:
            api_key = secret
            api_key_source = str(getattr(resolution, "source", "") or credential_ref)
        else:
            setup_error = f"missing credential for provider `{provider_id_value}`"
    base_url = str(runtime_provider.get("base_url") or provider_raw.get("base_url") or "").strip()
    if not base_url and not setup_error:
        setup_error = f"missing base_url for provider `{provider_id_value}`"

    catalog_provider_fp = str(catalog_provider.get("providerFingerprint") or "").strip()
    catalog_stale = bool(catalog_provider.get("catalogStale")) or bool(
        catalog_provider_fp and catalog_provider_fp != provider_fingerprint
    )
    upstream_id = str(
        (model_raw or {}).get("upstream_id") or catalog_model.get("upstreamId") or model_key
    ).strip()
    label = str((model_raw or {}).get("label") or catalog_model.get("label") or upstream_id).strip()

    return {
        "provider_id": provider_id_value,
        "model_ref": canonical_ref,
        "model_key": model_key,
        "upstream_id": upstream_id,
        "label": label,
        "provider_fingerprint": provider_fingerprint,
        "raw_provider": provider_raw,
        "runtime_provider": runtime_provider,
        "raw_model": model_raw or {},
        "runtime_model": runtime_model,
        "declaration_entry": declaration_entry,
        "catalog_provider": catalog_provider,
        "catalog_model": catalog_model,
        "catalog_stale": catalog_stale,
        "projected_public_config": projected_public,
        "route_id": route_id,
        "api_key": api_key,
        "api_key_source": api_key_source,
        "setup_error": setup_error,
        "catalog_path": catalog_file,
        "catalog_state": catalog_state,
        "catalog_unavailable": catalog_unavailable,
        "config_path": config_file,
    }


def _config_reasoning_contract(entry: dict[str, Any]) -> dict[str, Any]:
    caps = entry.get("capabilities") if isinstance(entry.get("capabilities"), dict) else {}
    scopes = (entry, caps)

    def _first(keys: tuple[str, ...]) -> Any:
        for scope in scopes:
            if not isinstance(scope, dict):
                continue
            for key in keys:
                value = scope.get(key)
                if value not in (None, "", [], {}):
                    return value
        return None

    raw_values = _first(("reasoning_effort_values",))
    values: list[str] = []
    if isinstance(raw_values, (list, tuple)):
        for raw in raw_values:
            normalized = normalize_reasoning_effort(raw)
            if normalized and normalized not in values:
                values.append(normalized)
    default = normalize_reasoning_effort(_first(("default_reasoning_effort",)))
    adapter = str(_first(("reasoning_effort_adapter",)) or "").strip().lower()
    raw_map = _first(("reasoning_effort_map",))
    mapping: dict[str, str] = {}
    if isinstance(raw_map, dict):
        for key, value in raw_map.items():
            normalized_key = normalize_reasoning_effort(key) or str(key or "").strip().lower()
            normalized_value = str(value or "").strip().lower()
            if normalized_key and normalized_value:
                mapping[normalized_key] = normalized_value
    return {
        "values": values,
        "default": default if default in values else "",
        "adapter": adapter,
        "map": mapping,
    }


def _config_declarations(target: dict[str, Any]) -> dict[str, Any]:
    entry = target["declaration_entry"]
    reasoning_contract = _config_reasoning_contract(entry)
    if not reasoning_contract["values"]:
        raw_contract = _config_reasoning_contract(target.get("raw_model") or {})
        if raw_contract["values"]:
            reasoning_contract = raw_contract
    model_window = None
    for scope in (
        entry,
        target.get("runtime_model") or {},
        target.get("raw_model") or {},
        (target.get("raw_model") or {}).get("defaults")
        if isinstance((target.get("raw_model") or {}).get("defaults"), dict)
        else {},
    ):
        if not isinstance(scope, dict):
            continue
        for key in ("context_window", "contextWindow", "max_model_len", "context_length"):
            candidate = _positive_int(scope.get(key))
            if candidate is not None:
                model_window = candidate
                break
        if model_window is not None:
            break
    provider_window = None
    for scope in (target.get("runtime_provider") or {}, target.get("raw_provider") or {}):
        if not isinstance(scope, dict):
            continue
        for key in ("context_window", "contextWindow"):
            candidate = _positive_int(scope.get(key))
            if candidate is not None:
                provider_window = candidate
                break
        if provider_window is not None:
            break
    return {
        "chat": _read_declared_bool(entry, _DECLARED_CAPABILITY_KEYS["chat"]),
        "tool_calling": _read_declared_bool(entry, _DECLARED_CAPABILITY_KEYS["tool_calling"]),
        "image_input": _read_declared_bool(entry, _DECLARED_CAPABILITY_KEYS["image_input"]),
        "reasoning_effort": _read_declared_bool(
            entry, _DECLARED_CAPABILITY_KEYS["reasoning_effort"]
        ),
        "reasoning_values": reasoning_contract["values"],
        "reasoning_default": reasoning_contract["default"],
        "reasoning_adapter": reasoning_contract["adapter"],
        "reasoning_map": reasoning_contract["map"],
        "model_context_window": model_window,
        "provider_context_window": provider_window,
    }


def _candidate(
    *,
    value: Any,
    source: str,
    priority: int,
    verification_status: str,
    checked_at: str,
    error: str = "",
    error_category: str = "",
    http_status: Any = None,
    extras: dict[str, Any] | None = None,
) -> dict[str, Any]:
    bounded_error = str(error or "")[:240]
    return {
        "value": value,
        "source": source,
        "priority": priority,
        "verificationStatus": verification_status,
        "checkedAt": checked_at,
        "error": bounded_error,
        "errorCategory": _normalize_error_category(bounded_error, error_category),
        "httpStatus": _coerce_http_status(http_status),
        "extras": dict(extras or {}),
    }


def _config_bool_candidate(capability: str, declarations: dict[str, Any], checked_at: str) -> dict[str, Any] | None:
    declared = declarations.get(capability)
    if not isinstance(declared, bool):
        return None
    return _candidate(
        value="supported" if declared else "unsupported",
        source="config_declared",
        priority=_CONFIG_DECLARED_PRIORITY,
        verification_status="declared",
        checked_at=checked_at,
    )


def _catalog_record_candidate(
    capability: str,
    target: dict[str, Any],
    checked_at: str,
) -> dict[str, Any] | None:
    capabilities = target["catalog_model"].get("capabilities")
    if not isinstance(capabilities, dict):
        return None
    record = capabilities.get(capability)
    if not isinstance(record, dict):
        return None
    value = str(record.get("value") or "").strip().lower()
    source = str(record.get("source") or "").strip()
    if value not in CAPABILITY_VALUES or source not in CAPABILITY_SOURCE_PRIORITY:
        return None
    confidence = str(record.get("confidence") or "").strip()
    if (
        capability == "image_input"
        and value == "supported"
        and source == "runtime_probe"
        and confidence != CONFIRMED_IMAGE_INPUT_CONFIDENCE
    ):
        # Lenient-era runtime records without content confirmation degrade on read.
        value = "unknown"
    record_fingerprint = str(
        record.get("provider_fingerprint") or record.get("providerFingerprint") or ""
    ).strip()
    stale = bool(target["catalog_stale"]) or bool(
        record_fingerprint and record_fingerprint != target["provider_fingerprint"]
    )
    record_checked_at = str(record.get("checked_at") or "").strip() or checked_at
    record_error = str(record.get("error") or "").strip()
    if stale:
        verification_status = "stale"
        error = "stale catalog"
        if value in {"supported", "unsupported"}:
            value = "unknown"
    elif value in {"supported", "unsupported"}:
        verification_status = "verified" if source == "runtime_probe" else "declared"
        error = ""
    else:
        verification_status = "failed" if source == "runtime_probe" and record_error else "unverified"
        error = record_error
    error_category = ""
    if error:
        error_category = classify_capability_error(error) or "other"
    output_source = "config_declared" if source == "operator_override" else "model_catalog"
    extras: dict[str, Any] = {}
    if confidence and capability == "image_input":
        extras["confidence"] = confidence
    return _candidate(
        value=value,
        source=output_source,
        priority=_CATALOG_CANDIDATE_PRIORITY.get(source, 20),
        verification_status=verification_status,
        checked_at=record_checked_at,
        error=error,
        error_category=error_category,
        extras=extras,
    )


def _curated_image_candidate(target: dict[str, Any], checked_at: str) -> dict[str, Any] | None:
    curated = curated_catalog_capabilities(str(target.get("upstream_id") or ""))
    declared = curated.get("image_input")
    if not isinstance(declared, bool):
        return None
    return _candidate(
        value="supported" if declared else "unsupported",
        source="model_catalog",
        priority=_CATALOG_CANDIDATE_PRIORITY["curated_snapshot"],
        verification_status="declared",
        checked_at=checked_at,
    )


def _catalog_reasoning_contract_candidate(
    target: dict[str, Any],
    checked_at: str,
) -> dict[str, Any] | None:
    contract = target["catalog_model"].get("reasoningContract")
    if not isinstance(contract, dict):
        return None
    values: list[str] = []
    raw_values = contract.get("effortValues")
    if isinstance(raw_values, (list, tuple)):
        for raw in raw_values:
            normalized = normalize_reasoning_effort(raw)
            if normalized and normalized not in values:
                values.append(normalized)
    if not values:
        return None
    contract_fp = str(contract.get("providerFingerprint") or "").strip()
    status = str(contract.get("verificationStatus") or "").strip().lower()
    stale = (
        bool(target["catalog_stale"])
        or status != "verified"
        or not contract_fp
        or contract_fp != target["provider_fingerprint"]
    )
    default = normalize_reasoning_effort(contract.get("default"))
    adapter = str(contract.get("adapter") or "none").strip().lower() or "none"
    contract_checked_at = str(contract.get("checkedAt") or "").strip() or checked_at
    extras = {
        "effortValues": values,
        "defaultEffort": default if default in values else values[0],
        "adapter": adapter,
    }
    if stale:
        return _candidate(
            value="unknown",
            source="model_catalog",
            priority=_CATALOG_CANDIDATE_PRIORITY["runtime_probe"],
            verification_status="stale",
            checked_at=contract_checked_at,
            error="stale reasoning contract",
            error_category="other",
            extras={"effortValues": values},
        )
    return _candidate(
        value="supported",
        source="model_catalog",
        priority=_CATALOG_CANDIDATE_PRIORITY["runtime_probe"] - 1,
        verification_status="verified",
        checked_at=contract_checked_at,
        extras=extras,
    )


def _select_capability_result(
    *,
    candidates: list[dict[str, Any]],
    checked_at: str,
    default_status: str,
    fatal_error: str = "",
) -> dict[str, Any]:
    confirmed = [
        item for item in candidates if item.get("value") in {"supported", "unsupported"}
    ]
    unknown = [item for item in candidates if item.get("value") == "unknown"]
    pool = confirmed or unknown
    if not pool:
        default_error = fatal_error or ("cancelled" if default_status == "cancelled" else "")
        default_category = (
            "cancelled"
            if default_status == "cancelled" and not fatal_error
            else _normalize_error_category(default_error, "")
        )
        return {
            "value": "unknown",
            "source": "unknown",
            "verificationStatus": default_status,
            "checkedAt": checked_at,
            "error": str(default_error)[:240],
            "errorCategory": default_category,
        }
    selected = max(pool, key=lambda item: int(item.get("priority", 0)))
    selected_status = str(selected.get("verificationStatus") or default_status)
    bounded_error = str(selected.get("error") or "")[:240]
    result: dict[str, Any] = {
        "value": selected.get("value"),
        "source": str(selected.get("source") or "unknown"),
        "verificationStatus": selected_status,
        "checkedAt": str(selected.get("checkedAt") or checked_at),
        "error": bounded_error,
        "errorCategory": _normalize_error_category(
            bounded_error, selected.get("errorCategory") or ""
        ),
    }
    http_status = _coerce_http_status(selected.get("httpStatus"))
    if http_status is not None:
        result["httpStatus"] = http_status
    for key, value in dict(selected.get("extras") or {}).items():
        if key not in result:
            result[key] = copy.deepcopy(value)
    return result


def _extract_tool_call_names(response: Any) -> list[str]:
    names: list[str] = []

    def _add(item: Any) -> None:
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            function = item.get("function") if isinstance(item.get("function"), dict) else {}
            name = str(item.get("name") or function.get("name") or "").strip()
        else:
            name = str(getattr(item, "name", "") or getattr(item, "tool_name", "") or "").strip()
        if name:
            names.append(name)

    raw: Any = None
    if isinstance(response, dict):
        raw = response.get("tool_calls")
        if raw is None and isinstance(response.get("message"), dict):
            raw = response["message"].get("tool_calls")
        if raw is None:
            raw = response.get("toolCalls")
    else:
        raw = getattr(response, "tool_calls", None)
        if raw is None:
            additional = getattr(response, "additional_kwargs", None)
            if isinstance(additional, dict):
                outcome = additional.get("turn_outcome")
                if outcome is not None:
                    raw = getattr(outcome, "tool_calls", None)
                if raw is None:
                    raw = additional.get("tool_calls")
    if raw:
        if isinstance(raw, (list, tuple)):
            for item in raw:
                _add(item)
        else:
            _add(raw)
    return names


def _response_has_completion(response: Any) -> bool:
    return bool(extract_response_text(response).strip()) or bool(_extract_tool_call_names(response))


def _probe_outcome(
    *,
    value: str,
    verification_status: str,
    error: str = "",
    error_category: str = "",
    confidence: str = "",
    probed: bool = True,
    cancelled: bool = False,
    http_status: Any = None,
    extras: dict[str, Any] | None = None,
) -> dict[str, Any]:
    bounded_error = str(error or "")[:240]
    outcome = {
        "value": value,
        "verificationStatus": verification_status,
        "error": bounded_error,
        "errorCategory": _normalize_error_category(bounded_error, error_category),
        "confidence": confidence,
        "probed": probed,
        "cancelled": cancelled,
    }
    status = _coerce_http_status(http_status)
    if status is not None:
        outcome["httpStatus"] = status
    if extras:
        outcome.update(copy.deepcopy(extras))
    return outcome


def _probe_call_failure_outcome(
    result: dict[str, Any],
    *,
    api_key: str | None,
    unsupported_when,
) -> dict[str, Any]:
    if result.get("cancelled"):
        return _probe_outcome(
            value="unknown",
            verification_status="cancelled",
            error="cancelled",
            error_category="cancelled",
            cancelled=True,
            http_status=_result_http_status(result),
        )
    error = _sanitize_probe_error(result.get("error") or "probe failed", api_key=api_key)
    category = _failure_category(result, error, api_key=api_key)
    http_status = _result_http_status(result)
    if unsupported_when(category, error):
        return _probe_outcome(
            value="unsupported",
            verification_status="verified",
            error=error,
            error_category=category,
            http_status=http_status,
        )
    return _probe_outcome(
        value="unknown",
        verification_status="failed",
        error=error,
        error_category=category,
        http_status=http_status,
    )


def _is_chat_unsupported(category: str, error: str) -> bool:
    lowered = str(error or "").lower()
    if category in {"unsupported", "capability_error"}:
        return True
    return any(
        marker in lowered
        for marker in (
            "not support",
            "unsupported",
            "does not exist",
            "model not found",
            "unknown model",
            "invalid model",
            "no such model",
            "model_not_found",
        )
    )


def _is_tool_unsupported(category: str, error: str, error_type: str = "") -> bool:
    lowered = str(error or "").lower()
    if category in {"unsupported", "capability_error"}:
        # Local capability gate (profile does not support tool calling) is a
        # probe-setup issue rather than an upstream model rejection; callers
        # force the probe profile open, so treat explicit gate output as unsupported.
        return True
    if "tool" not in lowered and "function" not in lowered and error_type != "capability_error":
        return False
    return any(
        marker in lowered
        for marker in (
            "not support",
            "unsupported",
            "not allowed",
            "invalid",
            "rejected",
            "unrecognized",
            "unknown parameter",
        )
    )


def _is_image_input_unsupported(category: str, error: str) -> bool:
    lowered = str(error or "").lower()
    if any(pattern in lowered for pattern in _IMAGE_INPUT_UNSUPPORTED_PATTERNS):
        return True
    return category == "unsupported"


def _is_reasoning_unsupported(category: str, error: str) -> bool:
    lowered = str(error or "").lower()
    if category in {"unsupported", "capability_error"}:
        return True
    return any(
        marker in lowered
        for marker in (
            "reasoning_effort",
            "reasoning effort",
            "unsupported parameter",
            "does not support parameters",
            "not support",
        )
    ) and ("not support" in lowered or "unsupported" in lowered or "invalid" in lowered)


def _probe_chat_call(
    target: dict[str, Any],
    *,
    cancel_checker: Any,
) -> dict[str, Any]:
    api_key = target.get("api_key")
    result = _execute_probe_call(
        target,
        capability="chat",
        messages=_CHAT_PROBE_MESSAGES,
        tools=[],
        cancel_checker=cancel_checker,
    )
    if result.get("cancelled"):
        return _probe_call_failure_outcome(result, api_key=api_key, unsupported_when=_is_chat_unsupported)
    if not result.get("ok"):
        return _probe_call_failure_outcome(result, api_key=api_key, unsupported_when=_is_chat_unsupported)
    response = result.get("response")
    if _response_has_completion(response):
        return _probe_outcome(value="supported", verification_status="verified")
    return _probe_outcome(value="unknown", verification_status="unverified")


def _probe_tool_call(
    target: dict[str, Any],
    *,
    cancel_checker: Any,
) -> dict[str, Any]:
    api_key = target.get("api_key")
    result = _execute_probe_call(
        target,
        capability="tool_calling",
        messages=_TOOL_PROBE_MESSAGES,
        tools=[_TOOL_PROBE_SCHEMA],
        profile_updates={"tool_calling_mode": "auto", "contract": "tool_chat"},
        capability_overrides={"supports_tool_calling": True},
        cancel_checker=cancel_checker,
    )
    if result.get("cancelled"):
        return _probe_call_failure_outcome(result, api_key=api_key, unsupported_when=_is_tool_unsupported)
    if not result.get("ok"):
        error = _sanitize_probe_error(result.get("error") or "probe failed", api_key=api_key)
        category = _failure_category(result, error, api_key=api_key)
        http_status = _result_http_status(result)
        if _is_tool_unsupported(category, error, str(result.get("error_type") or "")):
            return _probe_outcome(
                value="unsupported",
                verification_status="verified",
                error=error,
                error_category=category,
                http_status=http_status,
            )
        return _probe_outcome(
            value="unknown",
            verification_status="failed",
            error=error,
            error_category=category,
            http_status=http_status,
        )
    response = result.get("response")
    if _extract_tool_call_names(response):
        return _probe_outcome(
            value="supported",
            verification_status="verified",
            confidence="tool_call_observed",
            extras={"chatEvidence": True},
        )
    if extract_response_text(response).strip():
        # Accepted the tool definition but returned plain text only: accepted-only
        # evidence cannot assert tool-calling support.
        return _probe_outcome(
            value="unknown",
            verification_status="unverified",
            extras={"chatEvidence": True},
        )
    return _probe_outcome(
        value="unknown",
        verification_status="unverified",
        extras={"chatEvidence": False},
    )


def _chat_outcome_from_tool_result(tool_outcome: dict[str, Any]) -> dict[str, Any] | None:
    if tool_outcome.get("cancelled"):
        return _probe_outcome(
            value="unknown",
            verification_status="cancelled",
            error="cancelled",
            error_category="cancelled",
            cancelled=True,
        )
    if tool_outcome.get("chatEvidence") is True and tool_outcome.get("verificationStatus") in {
        "verified",
        "unverified",
    }:
        # A valid completion (including a tool call) proves the chat route works.
        return _probe_outcome(value="supported", verification_status="verified")
    return None


def _probe_image_call(
    target: dict[str, Any],
    *,
    cancel_checker: Any,
) -> dict[str, Any]:
    api_key = target.get("api_key")
    result = _execute_probe_call(
        target,
        capability="image_input",
        messages=_IMAGE_INPUT_MESSAGES,
        tools=[],
        profile_updates={"supports_image_input": True},
        capability_overrides={"supports_image_input": True},
        cancel_checker=cancel_checker,
    )
    if result.get("cancelled"):
        return _probe_call_failure_outcome(
            result, api_key=api_key, unsupported_when=_is_image_input_unsupported
        )
    if not result.get("ok"):
        error = _sanitize_probe_error(result.get("error") or "probe failed", api_key=api_key)
        category = _failure_category(result, error, api_key=api_key)
        http_status = _result_http_status(result)
        if _is_image_input_unsupported(category, error):
            return _probe_outcome(
                value="unsupported",
                verification_status="verified",
                error=error,
                error_category=category,
                http_status=http_status,
            )
        return _probe_outcome(
            value="unknown",
            verification_status="failed",
            error=error,
            error_category=category,
            http_status=http_status,
        )
    response = result.get("response")
    if reply_confirms_image_content(extract_response_text(response)):
        return _probe_outcome(
            value="supported",
            verification_status="verified",
            confidence=CONFIRMED_IMAGE_INPUT_CONFIDENCE,
        )
    # Bare success is accepted-only evidence: a relay may silently drop the image.
    return _probe_outcome(value="unknown", verification_status="unverified")


def _reasoning_probe_plan(declarations: dict[str, Any]) -> dict[str, Any] | None:
    values = [
        value
        for value in list(declarations.get("reasoning_values") or [])
        if value in _RECORDABLE_REASONING_VALUES
    ]
    if not values:
        return None
    adapter = str(declarations.get("reasoning_adapter") or "").strip().lower()
    if adapter not in {"reasoning_object", "reasoning_effort"}:
        return None
    default = str(declarations.get("reasoning_default") or "").strip().lower()
    if default not in values:
        default = ""
    probe_values: list[str] = []
    if default:
        probe_values.append(default)
    if "high" in values and "high" not in probe_values:
        probe_values.append("high")
    for value in values:
        if value not in probe_values:
            probe_values.append(value)
        if len(probe_values) >= 2:
            break
    probe_values = probe_values[:2]
    if not probe_values:
        return None
    declared_map = declarations.get("reasoning_map") or {}
    full_mapping: dict[str, str] = {}
    for value in list(declarations.get("reasoning_values") or []):
        target_value = str(declared_map.get(value) or value).strip().lower()
        if target_value not in _RECORDABLE_REASONING_VALUES:
            return None
        full_mapping[value] = target_value
    mapping: dict[str, str] = {value: full_mapping[value] for value in probe_values}
    default_for_contract = default if default in probe_values else probe_values[0]
    return {
        "probeValues": probe_values,
        "mapping": mapping,
        "fullMapping": full_mapping,
        "adapter": adapter,
        "defaultEffort": default_for_contract,
        "declaredDefault": default or probe_values[0],
        "declaredValues": list(declarations.get("reasoning_values") or []),
    }


def _probe_reasoning(
    target: dict[str, Any],
    plan: dict[str, Any],
    *,
    cancel_checker: Any,
) -> dict[str, Any]:
    api_key = target.get("api_key")
    results: list[tuple[str, dict[str, Any]]] = []
    cancelled = False
    unsupported_error = ""
    unsupported_category = ""
    unsupported_http_status: int | None = None
    failure_error = ""
    failure_category = ""
    failure_http_status: int | None = None
    for effort in plan["probeValues"]:
        reason = _cancel_reason(cancel_checker)
        if reason:
            cancelled = True
            break
        profile_updates = {
            "reasoning_effort_values": list(plan["declaredValues"]),
            "default_reasoning_effort": plan["declaredDefault"],
            "reasoning_effort_adapter": plan["adapter"],
            "reasoning_effort_map": dict(plan["fullMapping"]),
            "reasoning_effort": effort,
        }
        result = _execute_probe_call(
            target,
            capability="reasoning_effort",
            messages=_REASONING_PROBE_MESSAGES,
            tools=[],
            profile_updates=profile_updates,
            capability_overrides={"supports_reasoning_effort": True},
            cancel_checker=cancel_checker,
        )
        results.append((effort, result))
        if result.get("cancelled"):
            cancelled = True
            break
        if not result.get("ok"):
            error = _sanitize_probe_error(result.get("error") or "probe failed", api_key=api_key)
            category = _failure_category(result, error, api_key=api_key)
            http_status = _result_http_status(result)
            if _is_reasoning_unsupported(category, error):
                unsupported_error = error
                unsupported_category = category
                unsupported_http_status = http_status
            else:
                failure_error = error
                failure_category = category
                failure_http_status = http_status
            break
    probes_used = len(results)
    if cancelled:
        outcome = _probe_outcome(
            value="unknown",
            verification_status="cancelled",
            error="cancelled",
            error_category="cancelled",
            cancelled=True,
        )
        outcome["probesUsed"] = probes_used
        return outcome
    if unsupported_error:
        outcome = _probe_outcome(
            value="unsupported",
            verification_status="verified",
            error=unsupported_error,
            error_category=unsupported_category,
            http_status=unsupported_http_status,
        )
        outcome["probesUsed"] = probes_used
        return outcome
    if failure_error:
        outcome = _probe_outcome(
            value="unknown",
            verification_status="failed",
            error=failure_error,
            error_category=failure_category,
            http_status=failure_http_status,
        )
        outcome["probesUsed"] = probes_used
        return outcome
    if len(results) != len(plan["probeValues"]):
        outcome = _probe_outcome(
            value="unknown",
            verification_status="failed",
            error="probe failed",
            error_category="other",
        )
        outcome["probesUsed"] = probes_used
        return outcome
    outcome = _probe_outcome(
        value="supported",
        verification_status="verified",
        confidence="contract_verified",
        extras={
            "reasoningContract": {
                "effortValues": list(plan["probeValues"]),
                "defaultEffort": plan["defaultEffort"],
                "adapter": plan["adapter"],
                "mapping": dict(plan["mapping"]),
            },
            "effortValues": list(plan["probeValues"]),
            "defaultEffort": plan["defaultEffort"],
            "adapter": plan["adapter"],
        },
    )
    outcome["probesUsed"] = probes_used
    return outcome


class _ProbeConfig:
    """Runtime config facade that pins the saved credential for one probe route."""

    def __init__(self, wrapped: AppConfig, route_id: str, api_key: str | None) -> None:
        self._wrapped = wrapped
        self.llm = wrapped.llm
        self._route_id = route_id
        self._api_key = api_key

    def __getattr__(self, name: str) -> Any:
        return getattr(self._wrapped, name)

    def get_api_key_for_profile(self, profile_id=None, role="primary"):
        if str(profile_id or "").strip() == self._route_id:
            return self._api_key
        return self._wrapped.get_api_key_for_profile(profile_id=profile_id, role=role)


def _build_probe_runtime_config(
    target: dict[str, Any],
    *,
    capability: str,
    profile_updates: dict[str, Any] | None = None,
    capability_overrides: dict[str, bool] | None = None,
) -> AppConfig:
    payload = copy.deepcopy(target["projected_public_config"])
    llm = payload.setdefault("llm", {})
    route_id = target["route_id"]
    profiles = llm.get("profiles")
    if not isinstance(profiles, dict) or not isinstance(profiles.get(route_id), dict):
        raise ValueError("probe profile is missing")
    profile = profiles[route_id]
    profile.update(
        {
            "max_output_tokens": _PROBE_MAX_OUTPUT_TOKENS.get(capability, 64),
            "streaming": False,
            "retry_policy": {"max_attempts": 1, "backoff_base_seconds": 0.1},
        }
    )
    if profile_updates:
        profile.update(copy.deepcopy(profile_updates))
    probe_timeout = coerce_llm_runtime_probe_timeout(
        target.get("raw_provider"),
        profile.get("connect_timeout", 30),
        profile.get("timeout", 60),
    )
    profile["timeout"] = probe_timeout
    try:
        connect_timeout = int(profile.get("connect_timeout") or probe_timeout)
    except (TypeError, ValueError):
        connect_timeout = probe_timeout
    profile["connect_timeout"] = max(1, min(connect_timeout, probe_timeout))
    if capability == "image_input":
        profile["supports_image_input"] = True
    model_entry = (llm.get("model_library") or {}).get(target["model_ref"])
    if isinstance(model_entry, dict) and capability_overrides:
        capabilities = (
            dict(model_entry.get("capabilities"))
            if isinstance(model_entry.get("capabilities"), dict)
            else {}
        )
        for key, value in capability_overrides.items():
            capabilities[key] = bool(value)
        model_entry["capabilities"] = capabilities
        if capability == "image_input":
            model_entry["supports_image_input"] = True
    return AppConfig.model_validate(payload)


def _execute_probe_call(
    target: dict[str, Any],
    *,
    capability: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    profile_updates: dict[str, Any] | None = None,
    capability_overrides: dict[str, bool] | None = None,
    cancel_checker: Any = None,
) -> dict[str, Any]:
    """Run exactly one bounded probe request through the shared LLMClient path."""

    api_key = target.get("api_key")
    reason = _cancel_reason(cancel_checker)
    if reason:
        return {
            "ok": False,
            "response": None,
            "error": "cancelled",
            "error_category": "cancelled",
            "error_type": "cancelled",
            "http_status": None,
            "cancelled": True,
        }
    try:
        probe_config = _build_probe_runtime_config(
            target,
            capability=capability,
            profile_updates=profile_updates,
            capability_overrides=capability_overrides,
        )
    except Exception as exc:  # noqa: BLE001 - setup failure is reported as a failed probe
        raw_category = str(getattr(exc, "category", "") or "").strip()
        category = _sanitize_probe_error(raw_category, api_key=api_key)[:64] if raw_category else ""
        return {
            "ok": False,
            "response": None,
            "error": _sanitize_probe_error(str(exc), api_key=api_key),
            "error_category": category or "configuration_error",
            "error_type": type(exc).__name__,
            "http_status": _extract_exception_http_status(getattr(exc, "details", None)),
            "cancelled": False,
        }
    try:
        provider = probe_config.llm.get_provider(target["provider_id"])
        profile = probe_config.llm.get_profile(target["route_id"])
        validate_llm_provider_target(provider, context="probe", resolve_dns=True)
    except Exception as exc:  # noqa: BLE001 - invalid target is a probe setup failure
        raw_category = str(getattr(exc, "category", "") or "").strip()
        category = _sanitize_probe_error(raw_category, api_key=api_key)[:64] if raw_category else ""
        return {
            "ok": False,
            "response": None,
            "error": _sanitize_probe_error(str(exc), api_key=api_key),
            "error_category": category or "invalid_provider_target",
            "error_type": type(exc).__name__,
            "http_status": _extract_exception_http_status(getattr(exc, "details", None)),
            "cancelled": False,
        }
    if not _PROBE_WORKER_SLOTS.acquire(blocking=False):
        return {
            "ok": False,
            "response": None,
            "error": "another model capability probe is still running",
            "error_category": "probe_busy",
            "error_type": "busy",
            "http_status": None,
            "busy": True,
            "cancelled": False,
        }
    probe_timeout = coerce_llm_runtime_probe_timeout(
        provider, profile.connect_timeout, profile.timeout
    )
    result_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

    def _run_probe() -> None:
        client = None
        try:
            from core.llm.client import llm_cancel_context

            with llm_cancel_context(
                cancel_checker,
                enable_chat_provider_abort=cancel_checker is not None,
            ):
                from core.llm import LLMClient

                wrapper = _ProbeConfig(probe_config, target["route_id"], api_key)
                client = LLMClient(config=wrapper, profile_id=target["route_id"])
                context = LLMInvocationContext(
                    surface="config_model_capability_probe",
                    run_kind="non_conversation_probe",
                    agent_id="config_service",
                    llm_slot="vision" if capability == "image_input" else "dialogue",
                    model_id=target["model_ref"],
                    cache_scope="config_probe",
                    cache_partition=f"config-capability-probe-{target['route_id']}-{capability}",
                    prompt_purpose=f"{capability}_probe",
                    conversation_bound=False,
                )
                response = invoke_llm(
                    client,
                    messages,
                    tools=list(tools or []),
                    context=context,
                    metadata={
                        "disableAutomaticRetries": True,
                        "probeCapability": capability,
                    },
                )
            result_queue.put(("ok", response))
        except Exception as exc:  # noqa: BLE001 - reported as normalized probe failure
            result_queue.put(("error", exc))
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:  # noqa: BLE001 - close must not mask probe result
                    pass
            _PROBE_WORKER_SLOTS.release()

    thread = threading.Thread(
        target=_run_probe,
        name="config-model-capability-probe",
        daemon=True,
    )
    thread.start()
    try:
        kind, value = result_queue.get(timeout=probe_timeout + _PROBE_TIMEOUT_GRACE_SECONDS)
    except queue.Empty:
        return {
            "ok": False,
            "response": None,
            "error": f"probe timed out after {probe_timeout}s",
            "error_category": "timeout",
            "error_type": "timeout",
            "http_status": None,
            "timeout": True,
            "cancelled": False,
        }
    if kind == "error":
        exc = value
        cancelled = type(exc).__name__ == "LLMCancelledError" or bool(
            _cancel_reason(cancel_checker)
        )
        category = str(getattr(exc, "category", "") or "").strip()
        if category:
            category = _sanitize_probe_error(category, api_key=api_key)[:64]
        if cancelled and not category:
            category = "cancelled"
        return {
            "ok": False,
            "response": None,
            "error": _sanitize_probe_error(str(exc), api_key=api_key),
            "error_category": category,
            "error_type": type(exc).__name__,
            "http_status": _extract_exception_http_status(getattr(exc, "details", None)),
            "cancelled": cancelled,
        }
    return {
        "ok": True,
        "response": value,
        "error": "",
        "error_category": "",
        "error_type": "",
        "http_status": None,
        "cancelled": False,
    }


def _probe_outcome_candidate(outcome: dict[str, Any], checked_at: str) -> dict[str, Any]:
    if outcome.get("cancelled") or outcome.get("verificationStatus") == "cancelled":
        return _candidate(
            value="unknown",
            source="unknown",
            priority=5,
            verification_status="cancelled",
            checked_at=checked_at,
            error="cancelled",
            error_category="cancelled",
        )
    value = str(outcome.get("value") or "unknown")
    verification_status = str(outcome.get("verificationStatus") or "failed")
    verified_conclusion = value in {"supported", "unsupported"} and verification_status == "verified"
    extras: dict[str, Any] = {}
    if outcome.get("confidence"):
        extras["confidence"] = outcome["confidence"]
    for key in ("effortValues", "defaultEffort", "adapter"):
        if key in outcome:
            extras[key] = copy.deepcopy(outcome[key])
    return _candidate(
        value=value,
        source="runtime_probe",
        priority=_VERIFIED_PROBE_PRIORITY if verified_conclusion else _UNVERIFIED_PROBE_PRIORITY,
        verification_status=verification_status,
        checked_at=checked_at,
        error=str(outcome.get("error") or ""),
        error_category=str(outcome.get("errorCategory") or ""),
        http_status=outcome.get("httpStatus"),
        extras=extras,
    )


def _catalog_context_window(
    target: dict[str, Any],
    checked_at: str,
) -> dict[str, Any] | None:
    catalog_model = target["catalog_model"]
    catalog_window = _positive_int(catalog_model.get("contextWindow"))
    if catalog_window is None:
        limits = catalog_model.get("limits")
        if isinstance(limits, dict):
            for key in ("context_window", "contextWindow", "max_model_len", "context_length"):
                catalog_window = _positive_int(limits.get(key))
                if catalog_window is not None:
                    break
    if catalog_window is None:
        return None
    observation = catalog_model.get("contextWindowObservation")
    observation = observation if isinstance(observation, dict) else {}
    observation_fp = str(observation.get("providerFingerprint") or "").strip()
    stale = bool(target["catalog_stale"]) or bool(
        observation_fp and observation_fp != target["provider_fingerprint"]
    )
    observation_checked_at = str(observation.get("checkedAt") or "").strip() or checked_at
    if stale:
        return {
            "value": None,
            "source": "model_catalog",
            "verificationStatus": "stale",
            "checkedAt": observation_checked_at,
            "error": "stale catalog",
            "errorCategory": "other",
        }
    return {
        "value": catalog_window,
        "source": "model_catalog",
        "verificationStatus": "declared",
        "checkedAt": observation_checked_at,
        "error": "",
        "errorCategory": "",
    }


def _build_context_window_result(target: dict[str, Any], declarations: dict[str, Any], checked_at: str) -> dict[str, Any]:
    model_window = declarations.get("model_context_window")
    provider_window = declarations.get("provider_context_window")
    if model_window is not None:
        return {
            "value": int(model_window),
            "source": "config_declared",
            "verificationStatus": "declared",
            "checkedAt": checked_at,
            "error": "",
            "errorCategory": "",
        }
    if provider_window is not None:
        return {
            "value": int(provider_window),
            "source": "config_declared",
            "verificationStatus": "declared",
            "checkedAt": checked_at,
            "error": "",
            "errorCategory": "",
        }
    catalog_result = _catalog_context_window(target, checked_at)
    if catalog_result is not None:
        return catalog_result
    return {
        "value": None,
        "source": "unknown",
        "verificationStatus": "unknown",
        "checkedAt": checked_at,
        "error": "",
        "errorCategory": "",
    }


def _config_reasoning_candidate(
    declarations: dict[str, Any],
    checked_at: str,
) -> dict[str, Any] | None:
    values = list(declarations.get("reasoning_values") or [])
    declared = declarations.get("reasoning_effort")
    if declared is False and not values:
        return _candidate(
            value="unsupported",
            source="config_declared",
            priority=_CONFIG_DECLARED_PRIORITY,
            verification_status="declared",
            checked_at=checked_at,
        )
    if values:
        default = str(declarations.get("reasoning_default") or "") or values[0]
        adapter = str(declarations.get("reasoning_adapter") or "").strip() or "none"
        return _candidate(
            value="supported",
            source="config_declared",
            priority=_CONFIG_DECLARED_PRIORITY,
            verification_status="declared",
            checked_at=checked_at,
            extras={
                "effortValues": values,
                "defaultEffort": default if default in values else values[0],
                "adapter": adapter,
            },
        )
    if declared is True:
        return _candidate(
            value="supported",
            source="config_declared",
            priority=_CONFIG_DECLARED_PRIORITY,
            verification_status="declared",
            checked_at=checked_at,
        )
    if declared is False:
        return _candidate(
            value="unsupported",
            source="config_declared",
            priority=_CONFIG_DECLARED_PRIORITY,
            verification_status="declared",
            checked_at=checked_at,
        )
    return None


def _build_reasoning_result(
    target: dict[str, Any],
    declarations: dict[str, Any],
    outcome: dict[str, Any] | None,
    *,
    checked_at: str,
    default_status: str,
    fatal_error: str,
) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = []
    config_candidate = _config_reasoning_candidate(declarations, checked_at)
    if config_candidate is not None:
        candidates.append(config_candidate)
    catalog_record = _catalog_record_candidate("reasoning_effort", target, checked_at)
    if catalog_record is not None:
        candidates.append(catalog_record)
    catalog_contract = _catalog_reasoning_contract_candidate(target, checked_at)
    if catalog_contract is not None:
        candidates.append(catalog_contract)
    if outcome is not None:
        candidates.append(_probe_outcome_candidate(outcome, checked_at))
    result = _select_capability_result(
        candidates=candidates,
        checked_at=checked_at,
        default_status=default_status,
        fatal_error=fatal_error,
    )
    if not result.get("effortValues"):
        contract_values: list[str] = []
        for source in (
            declarations.get("reasoning_values") or [],
            (
                (target["catalog_model"].get("reasoningContract") or {}).get("effortValues")
                if isinstance(target["catalog_model"].get("reasoningContract"), dict)
                else []
            ),
            (outcome or {}).get("effortValues") or [],
        ):
            for raw in source if isinstance(source, (list, tuple)) else []:
                normalized = normalize_reasoning_effort(raw)
                if normalized and normalized not in contract_values:
                    contract_values.append(normalized)
        if contract_values:
            result["effortValues"] = contract_values
    if "defaultEffort" not in result:
        contract = target["catalog_model"].get("reasoningContract")
        contract = contract if isinstance(contract, dict) else {}
        default = normalize_reasoning_effort(
            declarations.get("reasoning_default") or contract.get("default")
        )
        values = list(result.get("effortValues") or [])
        if default in values:
            result["defaultEffort"] = default
        elif values:
            result["defaultEffort"] = values[0]
    if "adapter" not in result:
        contract = target["catalog_model"].get("reasoningContract")
        contract = contract if isinstance(contract, dict) else {}
        adapter = str(
            declarations.get("reasoning_adapter") or contract.get("adapter") or "none"
        ).strip() or "none"
        result["adapter"] = adapter
    return result


def _probe_call_succeeded(capability: str, outcome: dict[str, Any]) -> bool:
    if not isinstance(outcome, dict) or outcome.get("cancelled"):
        return False
    value = str(outcome.get("value") or "").strip().lower()
    status = str(outcome.get("verificationStatus") or "").strip().lower()
    if value == "supported" and status == "verified":
        return True
    if capability == "tool_calling" and outcome.get("chatEvidence") is True and status in {
        "verified",
        "unverified",
    }:
        # A valid text completion proves the route is callable even when the
        # model did not emit a tool call.
        return True
    return False


def _verified_chat_unsupported(outcome: Any) -> bool:
    return bool(
        isinstance(outcome, dict)
        and not outcome.get("cancelled")
        and outcome.get("value") == "unsupported"
        and outcome.get("verificationStatus") == "verified"
    )


def _verification_error_type(outcome: dict[str, Any]) -> str:
    category = str(outcome.get("errorCategory") or "").strip().lower()
    error = str(outcome.get("error") or "").strip().lower()
    if category in {"not_found", "model_not_found", "model_missing"}:
        return "not_found"
    if any(
        marker in error
        for marker in (
            "model not found",
            "model_not_found",
            "model_missing",
            "no such model",
            "unknown model",
            "invalid model",
            "does not exist",
            "not found",
        )
    ):
        return "not_found"
    return "unsupported"


def _verification_observation_for_probes(
    probe_outcomes: dict[str, dict[str, Any]],
    *,
    target: dict[str, Any],
) -> dict[str, Any] | None:
    for capability, outcome in probe_outcomes.items():
        if _probe_call_succeeded(capability, outcome):
            return {
                "ok": True,
                "error_type": "",
                "http_status": None,
                "message": "ok",
            }
    chat_outcome = probe_outcomes.get("chat")
    if _verified_chat_unsupported(chat_outcome):
        chat_outcome = chat_outcome or {}
        error_text = _sanitize_probe_error(
            chat_outcome.get("error") or "model unavailable",
            api_key=target.get("api_key"),
        )[:240]
        return {
            "ok": False,
            "error_type": _verification_error_type(chat_outcome),
            "http_status": _coerce_http_status(chat_outcome.get("httpStatus")),
            "message": error_text,
        }
    return None


def _persist_probe_results(
    target: dict[str, Any],
    requested: list[str],
    results: dict[str, dict[str, Any]],
    probe_outcomes: dict[str, dict[str, Any]],
    *,
    checked_at: str,
) -> dict[str, Any]:
    if target.get("catalog_unavailable"):
        return {"persisted": False, "error": "model catalog unavailable"}
    state = copy.deepcopy(target["catalog_state"])
    changed = False
    persist_error = ""

    def _apply(updated: dict[str, Any]) -> None:
        nonlocal state, changed
        if updated != state:
            state = updated
            changed = True

    for capability in requested:
        outcome = probe_outcomes.get(capability)
        if not outcome or not outcome.get("probed") or outcome.get("cancelled"):
            continue
        if capability not in {"chat", "tool_calling", "image_input", "reasoning_effort"}:
            continue
        try:
            _apply(
                record_model_capability_observation(
                    state,
                    model_ref=target["model_ref"],
                    field=capability,
                    value=str(outcome.get("value") or "unknown"),
                    source="runtime_probe",
                    checked_at=checked_at,
                    provider_fingerprint=target["provider_fingerprint"],
                    confidence=str(outcome.get("confidence") or ""),
                    error=str(outcome.get("errorCategory") or outcome.get("error") or ""),
                    verification_status=str(outcome.get("verificationStatus") or ""),
                    upstream_id=target["upstream_id"],
                    label=target["label"],
                )
            )
        except (OSError, ValueError):
            persist_error = "model catalog write failed"
            break
        contract = outcome.get("reasoningContract")
        if (
            capability == "reasoning_effort"
            and isinstance(contract, dict)
            and outcome.get("value") == "supported"
        ):
            try:
                _apply(
                    record_model_reasoning_contract(
                        state,
                        model_ref=target["model_ref"],
                        provider_fingerprint=target["provider_fingerprint"],
                        checked_at=checked_at,
                        effort_values=list(contract.get("effortValues") or []),
                        default_effort=str(contract.get("defaultEffort") or ""),
                        adapter=str(contract.get("adapter") or ""),
                        mapping=dict(contract.get("mapping") or {}),
                        source="runtime_probe",
                        ok=True,
                    )
                )
            except (OSError, ValueError):
                persist_error = "model catalog write failed"
                break

    if not persist_error:
        verification = _verification_observation_for_probes(
            probe_outcomes,
            target=target,
        )
        if verification is not None:
            try:
                _apply(
                    record_model_verification(
                        state,
                        model_ref=target["model_ref"],
                        provider_fingerprint=target["provider_fingerprint"],
                        checked_at=checked_at,
                        ok=bool(verification["ok"]),
                        error_type=str(verification.get("error_type") or ""),
                        http_status=verification.get("http_status"),
                        message=str(verification.get("message") or ""),
                    )
                )
            except (OSError, ValueError):
                persist_error = "model catalog write failed"

    if not persist_error and "context_window" in requested:
        context_result = results.get("context_window") or {}
        context_value = context_result.get("value")
        if (
            isinstance(context_value, int)
            and not isinstance(context_value, bool)
            and context_value > 0
        ):
            try:
                _apply(
                    record_model_context_window_observation(
                        state,
                        model_ref=target["model_ref"],
                        context_window=int(context_value),
                        source=str(context_result.get("source") or "unknown"),
                        checked_at=checked_at,
                        provider_fingerprint=target["provider_fingerprint"],
                        verification_status=str(context_result.get("verificationStatus") or ""),
                        error=str(
                            context_result.get("errorCategory")
                            or context_result.get("error")
                            or ""
                        ),
                        upstream_id=target["upstream_id"],
                        label=target["label"],
                    )
                )
            except (OSError, ValueError):
                persist_error = "model catalog write failed"

    if persist_error:
        return {"persisted": False, "error": persist_error}
    if changed:
        try:
            save_model_catalog_state(state, target["catalog_path"])
        except (OSError, ValueError):
            return {"persisted": False, "error": "model catalog write failed"}
    return {"persisted": True, "error": ""}


def probe_model_capabilities(
    provider_id: str,
    model_ref: str,
    *,
    capabilities: list[str] | None = None,
    config_path: str | Path | None = None,
    catalog_path: str | Path | None = None,
    cancel_checker: Any = None,
) -> dict[str, Any]:
    """Probe one configured/observed model for core capabilities with bounded calls.

    At most ``MAX_PROBES_PER_MODEL`` (3) upstream calls are made per invocation.
    Chat and tool-calling share one tool request when both are requested; if the
    tool request cannot establish chat, a separate chat call is made if budget
    remains. Image input uses one call. Reasoning effort probes declared tiers
    only when enough budget remains for the bounded contract; otherwise the
    declared values are preserved with ``config_declared`` provenance.
    """

    requested = _normalize_capabilities(capabilities)
    checked_at = _utcnow_iso()
    target = _resolve_target(
        provider_id,
        model_ref,
        config_path=config_path,
        catalog_path=catalog_path,
    )
    declarations = _config_declarations(target)
    fatal_error = str(target.get("setup_error") or "")
    cancelled = False
    remaining = MAX_PROBES_PER_MODEL
    probes_used = 0
    probe_outcomes: dict[str, dict[str, Any]] = {}
    requested_set = set(requested)

    # Tool and chat probes share the same request when both are requested.
    if requested_set & {"chat", "tool_calling"} and not fatal_error and not cancelled:
        if "tool_calling" in requested_set:
            if _cancel_reason(cancel_checker):
                cancelled = True
            elif remaining > 0:
                outcome = _probe_tool_call(target, cancel_checker=cancel_checker)
                probe_outcomes["tool_calling"] = outcome
                probes_used += 1
                remaining -= 1
                if outcome.get("cancelled"):
                    cancelled = True
        if "chat" in requested_set and not cancelled and not fatal_error:
            if "tool_calling" in requested_set and "tool_calling" in probe_outcomes:
                derived_chat = _chat_outcome_from_tool_result(probe_outcomes["tool_calling"])
                if derived_chat is not None:
                    probe_outcomes["chat"] = derived_chat
            if "chat" not in probe_outcomes and remaining > 0:
                if _cancel_reason(cancel_checker):
                    cancelled = True
                else:
                    outcome = _probe_chat_call(target, cancel_checker=cancel_checker)
                    probe_outcomes["chat"] = outcome
                    probes_used += 1
                    remaining -= 1
                    if outcome.get("cancelled"):
                        cancelled = True

    if "image_input" in requested_set and not fatal_error and not cancelled:
        if _cancel_reason(cancel_checker):
            cancelled = True
        elif remaining > 0:
            outcome = _probe_image_call(target, cancel_checker=cancel_checker)
            probe_outcomes["image_input"] = outcome
            probes_used += 1
            remaining -= 1
            if outcome.get("cancelled"):
                cancelled = True

    reasoning_skipped_for_budget = False
    if "reasoning_effort" in requested_set and not fatal_error and not cancelled:
        plan = _reasoning_probe_plan(declarations)
        if plan is not None:
            if remaining >= len(plan["probeValues"]) and remaining > 0:
                if _cancel_reason(cancel_checker):
                    cancelled = True
                else:
                    outcome = _probe_reasoning(
                        target,
                        plan,
                        cancel_checker=cancel_checker,
                    )
                    probe_outcomes["reasoning_effort"] = outcome
                    used = int(outcome.get("probesUsed") or len(plan["probeValues"]))
                    probes_used += used
                    remaining = max(0, remaining - used)
                    if outcome.get("cancelled"):
                        cancelled = True
            else:
                reasoning_skipped_for_budget = True

    if not fatal_error and not cancelled:
        for outcome in probe_outcomes.values():
            if outcome.get("cancelled"):
                continue
            if str(outcome.get("errorCategory") or "") in {
                "invalid_provider_target",
                "configuration_error",
            }:
                fatal_error = str(outcome.get("error") or "probe setup failed")
                break

    capability_results: dict[str, dict[str, Any]] = {}
    for capability in requested:
        if capability == "context_window":
            context_result = _build_context_window_result(target, declarations, checked_at)
            context_entry = {
                "value": context_result["value"],
                "source": context_result["source"],
                "verificationStatus": context_result["verificationStatus"],
                "checkedAt": context_result["checkedAt"],
                "error": context_result["error"],
                "errorCategory": _normalize_error_category(
                    context_result.get("error"),
                    context_result.get("errorCategory", ""),
                ),
            }
            context_status = _coerce_http_status(context_result.get("httpStatus"))
            if context_status is not None:
                context_entry["httpStatus"] = context_status
            capability_results[capability] = context_entry
            continue
        if capability == "reasoning_effort":
            if cancelled:
                default_status = "cancelled"
            elif fatal_error:
                default_status = "not_tested"
            elif reasoning_skipped_for_budget:
                default_status = "budget_exhausted"
            else:
                default_status = "unknown"
            capability_results[capability] = _build_reasoning_result(
                target,
                declarations,
                probe_outcomes.get("reasoning_effort"),
                checked_at=checked_at,
                default_status=default_status,
                fatal_error=fatal_error,
            )
            continue
        candidates: list[dict[str, Any]] = []
        config_candidate = _config_bool_candidate(capability, declarations, checked_at)
        if config_candidate is not None:
            candidates.append(config_candidate)
        catalog_candidate = _catalog_record_candidate(capability, target, checked_at)
        if catalog_candidate is not None:
            candidates.append(catalog_candidate)
        if capability == "image_input":
            curated_candidate = _curated_image_candidate(target, checked_at)
            if curated_candidate is not None:
                candidates.append(curated_candidate)
        outcome = probe_outcomes.get(capability)
        if outcome is not None:
            candidates.append(_probe_outcome_candidate(outcome, checked_at))
        if cancelled:
            default_status = "cancelled"
        elif fatal_error:
            default_status = "not_tested"
        elif capability in {"chat", "tool_calling", "image_input"} and remaining == 0 and outcome is None:
            default_status = "budget_exhausted"
        else:
            default_status = "unknown"
        capability_results[capability] = _select_capability_result(
            candidates=candidates,
            checked_at=checked_at,
            default_status=default_status,
            fatal_error=fatal_error,
        )

    persistence = _persist_probe_results(
        target,
        requested,
        capability_results,
        probe_outcomes,
        checked_at=checked_at,
    )
    if cancelled:
        fatal_error = fatal_error or "cancelled"
    return {
        "ok": not bool(fatal_error),
        "modelRef": target["model_ref"],
        "providerId": target["provider_id"],
        "providerFingerprint": target["provider_fingerprint"],
        "checkedAt": checked_at,
        "capabilities": capability_results,
        "probesUsed": probes_used,
        "probeBudget": MAX_PROBES_PER_MODEL,
        "persisted": bool(persistence.get("persisted")),
        "error": fatal_error,
        **(
            {"persistError": str(persistence.get("error") or "")}
            if persistence.get("error")
            else {}
        ),
    }


__all__ = [
    "CORE_CAPABILITIES",
    "MAX_PROBES_PER_MODEL",
    "probe_model_capabilities",
]
