"""Read-only projection of configured and observed Provider models for Agents."""

from __future__ import annotations

import copy
import re
import threading
import time
from pathlib import Path
from typing import Any

from config import public_config as public_config_module
from config.llm_credentials import resolve_credential_ref
from config.llm_identity import make_model_ref, provider_discovery_fingerprint
from config.model_catalog import load_model_catalog_state, resolve_model_capabilities
from config.paths import resolve_model_catalog_state_path
from config.public_config import (
    curated_catalog_capabilities,
    load_public_config,
    public_config_hash,
)
from core.llm.reasoning_effort import normalize_reasoning_effort


_AGENT_LLM_SLOTS = (
    "dialogue",
    "mentalModel",
    "summary",
    "subagentPlanning",
    "subagentExecution",
    "vision",
)
_NON_DIALOGUE_CONTRACTS = {
    "audio",
    "audio_generation",
    "embedding",
    "image_generation",
    "moderation",
    "realtime",
    "rerank",
    "speech",
    "transcription",
    "video_generation",
}
_NON_DIALOGUE_CAPABILITIES = (
    "audio_generation",
    "embedding",
    "image_generation",
    "moderation",
    "realtime",
    "rerank",
    "speech",
    "transcription",
    "video_generation",
)
_NON_DIALOGUE_MODEL_PATTERN = re.compile(
    r"(?:^|[-_/.])(?:audio|dall-e|embedding|gpt-image|image[0-9]+|imagen|moderation|realtime|rerank|"
    r"sora|speech|stable-diffusion|tts|video|whisper)(?:$|[-_/.])",
    re.IGNORECASE,
)
# Provider channel statuses flagged by the registry rail. Model-level call
# verification can establish availability when discovery has never run.
# "stale" stays usable (mild staleness only), and a provider without a catalog
# entry defaults to healthy, matching the frontend "configured" default.
_ABNORMAL_PROVIDER_STATUSES = frozenset(
    {"auth_failed", "discovery_failed", "blocked", "protocol_mismatch", "not_discovered"}
)
_REASONING_EFFORT_LABELS = {
    "none": "无",
    "minimal": "最小",
    "low": "低",
    "medium": "中",
    "high": "高",
    "xhigh": "超高",
"max": "最高",
    "ultra": "极高",
}
_REASONING_EFFORT_DESCRIPTIONS = {
    "none": "不使用额外推理预算",
    "minimal": "最快响应，适合简单任务",
    "low": "更快响应，适合直接问题",
    "medium": "平衡速度与推理深度",
    "high": "更深推理，适合复杂任务",
    "xhigh": "超高推理深度，适合高复杂度任务",
    "ultra": "极高推理深度，用于最棘手的问题",
    "max": "最高推理深度，耗时可能更长",
}
_REASONING_EFFORT_DISPLAY_ORDER = {
    "none": 0,
    "minimal": 1,
    "low": 2,
    "medium": 3,
    "high": 4,
    "xhigh": 5,
    "ultra": 6,
    "max": 7,
}

def reasoning_effort_options(values: list[str]) -> list[dict[str, str]]:
    """Return stable display metadata for a confirmed reasoning contract."""

    return [
        {
            "value": value,
            "label": _REASONING_EFFORT_LABELS.get(value, value),
            "description": _REASONING_EFFORT_DESCRIPTIONS.get(value, ""),
        }
# Do not trust configuration insertion order as a semantic intensity order.
        # Keep an input-position tie-breaker for any future recognized value.
        for _position, value in sorted(
            enumerate(values),
            key=lambda item: (_REASONING_EFFORT_DISPLAY_ORDER.get(item[1], len(_REASONING_EFFORT_DISPLAY_ORDER)), item[0]),
        )    ]


def project_reasoning_contract(
    pinned: dict[str, Any],
    observed: dict[str, Any],
    *,
    current_provider_fingerprint: str,
) -> dict[str, Any]:
    """Project only operator-confirmed or current verified reasoning evidence."""

    defaults = pinned.get("defaults") if isinstance(pinned.get("defaults"), dict) else {}
    capabilities = pinned.get("capabilities") if isinstance(pinned.get("capabilities"), dict) else {}
    # Runtime profiles merge protocol family defaults; the candidate projection must
    # expose the same contract or pins that only declare model_protocol hide the
    # reasoning strength control in the Agent UI (official DeepSeek pins, for one).
    from config.protocol_families import resolve_model_entry_family_defaults

    family_resolved = resolve_model_entry_family_defaults({**capabilities, **pinned, **defaults})
    family_defaults = {
        key: family_resolved[key]
        for key in ("reasoning_effort_values", "default_reasoning_effort", "reasoning_effort_adapter")
        if key in family_resolved
    }
    explicit_defaults = defaults
    if family_defaults:
        defaults = {
            **family_defaults,
            **{
                key: value
                for key, value in defaults.items()
                if value not in (None, "", [], {})
            },
        }
    observed_contract = (
        observed.get("reasoningContract")
        if isinstance(observed.get("reasoningContract"), dict)
        else {}
    )
    observed_verified = (
        str(observed_contract.get("verificationStatus") or "").strip().lower() == "verified"
        and str(observed_contract.get("providerFingerprint") or "") == current_provider_fingerprint
    )
    operator_values = defaults.get("reasoning_effort_values") or capabilities.get(
        "reasoning_effort_values"
    )
    raw_values = operator_values or (
        observed_contract.get("effortValues") if observed_verified else []
    )
    values: list[str] = []
    for raw_value in raw_values if isinstance(raw_values, (list, tuple)) else []:
        normalized = normalize_reasoning_effort(raw_value)
        if normalized and normalized not in values:
            values.append(normalized)

    explicit_values = explicit_defaults.get("reasoning_effort_values") or capabilities.get(
        "reasoning_effort_values"
    )
    if explicit_values:
        source = "operator_override"
    elif family_defaults.get("reasoning_effort_values"):
        source = "protocol_family_default"
    elif observed_verified:
        source = str(observed_contract.get("source") or "unknown").strip() or "unknown"
    else:
        source = "unknown"
    requested_default = normalize_reasoning_effort(
        defaults.get("default_reasoning_effort")
        or (observed_contract.get("default") if observed_verified else "")
    )
    adapter = str(
        defaults.get("reasoning_effort_adapter")
        or (observed_contract.get("adapter") if observed_verified else "")
        or "none"
    ).strip()
    raw_mapping = defaults.get("reasoning_effort_map") or (
        observed_contract.get("map") if observed_verified else {}
    )
    mapping = (
        {
            str(key): str(value)
            for key, value in raw_mapping.items()
            if str(key).strip() and str(value).strip()
        }
        if isinstance(raw_mapping, dict)
        else {}
    )
    return {
        "supportsReasoningEffort": bool(values),
        "reasoningEffortValues": values,
        "reasoningEffortOptions": reasoning_effort_options(values),
        "defaultReasoningEffort": (
            requested_default if requested_default in values else (values[0] if values else "")
        ),
        "reasoningAdapter": adapter if values else "none",
        "reasoningEffortMap": mapping if values else {},
        "reasoningDefaultSource": source,
        "capabilityStatus": (
            "confirmed"
            if source == "operator_override" and values
            else "verified"
            if observed_verified and values
            else "unknown"
        ),
        "capabilitySource": source,
    }


def _capability_value(capabilities: Any, field: str) -> str:
    if not isinstance(capabilities, dict):
        return "unknown"
    raw = capabilities.get(field)
    if isinstance(raw, dict):
        raw = raw.get("value") or raw.get("capability_status")
    if isinstance(raw, bool):
        return "supported" if raw else "unsupported"
    value = str(raw or "unknown").strip().lower()
    return value if value in {"supported", "unsupported", "unknown"} else "unknown"


def _resolved_slot_capability(
    pinned: dict[str, Any],
    observed: dict[str, Any],
    field: str,
    curated: dict[str, Any] | None = None,
) -> str:
    pinned_capabilities = pinned.get("capabilities") if isinstance(pinned.get("capabilities"), dict) else {}
    if field in pinned_capabilities:
        return _capability_value(pinned_capabilities, field)
    observed_capabilities = (
        observed.get("capabilities") if isinstance(observed.get("capabilities"), dict) else {}
    )
    if field in observed_capabilities:
        return _capability_value(observed_capabilities, field)
    return _capability_value(curated if isinstance(curated, dict) else {}, field)


def _is_non_dialogue_model(
    upstream_id: str,
    pinned: dict[str, Any],
    observed: dict[str, Any],
) -> bool:
    contract = str(
        pinned.get("interaction_contract")
        or pinned.get("model_type")
        or observed.get("interactionContract")
        or observed.get("modelType")
        or ""
    ).strip().lower()
    if contract in _NON_DIALOGUE_CONTRACTS:
        return True
    if _resolved_slot_capability(pinned, observed, "text_output") == "unsupported":
        return True
    if any(
        _resolved_slot_capability(pinned, observed, capability) == "supported"
        for capability in _NON_DIALOGUE_CAPABILITIES
    ):
        return True
    # This is a conservative slot-safety classification only. It never writes a
    # confirmed capability or reasoning contract into the candidate DTO.
    return bool(_NON_DIALOGUE_MODEL_PATTERN.search(str(upstream_id or "").strip()))


def project_slot_compatibility(
    upstream_id: str,
    pinned: dict[str, Any],
    observed: dict[str, Any],
    *,
    curated: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Project stable slot decisions without promoting catalog observations."""

    non_dialogue = _is_non_dialogue_model(upstream_id, pinned, observed)
    image_input = _resolved_slot_capability(pinned, observed, "image_input", curated)
    result: dict[str, dict[str, Any]] = {}
    for slot in _AGENT_LLM_SLOTS:
        if non_dialogue:
            result[slot] = {"allowed": False, "reasonCode": "non_dialogue_model"}
        elif slot == "vision" and image_input != "supported":
            result[slot] = {
                "allowed": False,
                "reasonCode": (
                    "image_input_unsupported"
                    if image_input == "unsupported"
                    else "image_input_unknown"
                ),
            }
        else:
            result[slot] = {"allowed": True, "reasonCode": ""}
    return result


def _provider_credential_compatibility(provider: dict[str, Any]) -> dict[str, Any]:
    credential_ref = str(provider.get("credential_ref") or "none").strip()
    resolution = resolve_credential_ref(credential_ref)
    requires = bool(provider.get("requires_credential", True)) and str(
        provider.get("auth_kind") or "api_key"
    ).strip().lower() != "none"
    configured = not requires or resolution.state == "configured"
    canonical_ref = str(resolution.reference or "none")
    return {
        "apiKeyEnv": canonical_ref.removeprefix("env:") if canonical_ref.startswith("env:") else "",
        "apiKeyConfigured": configured,
        "apiKeyState": str(resolution.state or "unknown"),
        "requiresApiKey": requires,
        "missingApiKey": requires and not configured,
    }


def _provider_channel_health(
    provider_catalog: dict[str, Any],
    credential_compatibility: dict[str, Any],
    *,
    provider_enabled: bool,
    verified_pinned_model: bool,
) -> dict[str, Any]:
    """Project the provider channel health signal onto candidates (read-only).

    Require an enabled provider and usable credentials. A current, successful
    call check can establish health for its pinned model before discovery runs.
    """

    status = str(provider_catalog.get("status") or "").strip()
    credential_ready = not bool(credential_compatibility.get("missingApiKey"))
    usable = status not in _ABNORMAL_PROVIDER_STATUSES or (
        status == "not_discovered" and verified_pinned_model
    )
    healthy = provider_enabled and credential_ready and usable
    return {"providerStatus": status, "providerHealthy": healthy}


def _safe_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def model_channel_evidence(
    pinned: dict[str, Any],
    observed: dict[str, Any],
    provider_catalog: dict[str, Any],
    current_provider_fingerprint: str,
) -> dict[str, Any]:
    """Use the same per-model call evidence for the settings and Agent pickers."""
    has_pinned = bool(pinned)
    verification = observed.get("verification") if isinstance(observed.get("verification"), dict) else {}
    fingerprint_stale = bool(
        verification
        and str(verification.get("providerFingerprint") or "") != current_provider_fingerprint
    )
    catalog_fingerprint = str(provider_catalog.get("providerFingerprint") or "")
    catalog_stale = bool(
        provider_catalog.get("catalogStale")
        or (catalog_fingerprint and catalog_fingerprint != current_provider_fingerprint)
    )
    runtime_selectable = has_pinned and pinned.get("enabled", True) is not False
    availability = str(observed.get("availability") or ("pinned" if has_pinned else "unknown"))
    verification_status = (
        "stale" if fingerprint_stale else str(verification.get("status") or "unverified")
    )
    return {
        "runtimeSelectable": runtime_selectable,
        "availability": availability,
        "catalogStale": catalog_stale,
        "verificationStatus": verification_status,
        "verifiedPinned": bool(
            current_provider_fingerprint
            and runtime_selectable
            and availability in {"pinned", "observed"}
            and verification_status == "verified"
            and not catalog_stale
        ),
    }


def _candidate(
    *,
    provider_id: str,
    provider: dict[str, Any],
    model_key: str,
    pinned: dict[str, Any],
    observed: dict[str, Any],
    provider_catalog: dict[str, Any],
    credential_compatibility: dict[str, Any],
    current_provider_fingerprint: str,
) -> dict[str, Any]:
    model_ref = make_model_ref(provider_id, model_key)
    has_pinned = bool(pinned)
    has_observed = bool(observed)
    upstream_id = str(pinned.get("upstream_id") or observed.get("upstreamId") or model_key).strip()
    curated_capabilities = curated_catalog_capabilities(upstream_id)
    capabilities = resolve_model_capabilities(
        operator=pinned.get("capabilities", {}),
        runtime_probe={},
        provider_metadata=observed.get("capabilities", {}),
        curated_snapshot=curated_capabilities,
        driver_default={},
    )
    image_input = capabilities.get("image_input") if isinstance(capabilities.get("image_input"), dict) else {}
    defaults = pinned.get("defaults") if isinstance(pinned.get("defaults"), dict) else {}
    limits = observed.get("limits") if isinstance(observed.get("limits"), dict) else {}
    protocols = provider.get("protocols") if isinstance(provider.get("protocols"), dict) else {}
    provider_enabled = provider.get("enabled") is True
    channel = model_channel_evidence(pinned, observed, provider_catalog, current_provider_fingerprint)
    provider_channel_health = _provider_channel_health(
        provider_catalog,
        credential_compatibility,
        provider_enabled=provider_enabled,
        verified_pinned_model=channel["verifiedPinned"],
    )
    # Protocol-default reasoning for OpenAI Responses pins (same contract as pin/list projection).
    from config.llm_projection import _default_v2_reasoning_effort_defaults

    synthetic_reasoning = _default_v2_reasoning_effort_defaults(provider, pinned, defaults)
    pinned_for_reasoning = pinned
    if synthetic_reasoning:
        merged_defaults = {**defaults, **{k: v for k, v in synthetic_reasoning.items() if k not in defaults}}
        pinned_for_reasoning = {**pinned, "defaults": merged_defaults}
    reasoning = project_reasoning_contract(
        pinned_for_reasoning,
        observed,
        current_provider_fingerprint=current_provider_fingerprint,
    )
    return {
        "modelId": model_ref,
        "modelRef": model_ref,
        "modelKey": model_key,
        "upstreamId": upstream_id,
        "label": str(pinned.get("label") or observed.get("label") or upstream_id).strip(),
        "model": upstream_id,
        "contextWindow": _safe_int(
            pinned.get("context_window")
            or defaults.get("context_window")
            or observed.get("contextWindow")
            or limits.get("context_window")
            or provider.get("context_window")
        ),
        "providerId": provider_id,
        "providerLabel": str(provider.get("label") or provider_id).strip(),
        "providerKind": str(provider.get("driver") or "").strip(),
        "providerBaseUrl": str(provider.get("base_url") or "").strip(),
        "transport": str(pinned.get("wire_protocol") or protocols.get("default") or "").strip(),
        "source": "both" if has_pinned and has_observed else "pinned" if has_pinned else "discovered",
        "runtimeSelectable": channel["runtimeSelectable"],
        "availability": channel["availability"],
        "catalogStale": channel["catalogStale"],
        "providerStatus": provider_channel_health["providerStatus"],
        "providerHealthy": provider_channel_health["providerHealthy"],
        "providerEnabled": provider_enabled,
        "verificationStatus": channel["verificationStatus"],
        "capabilities": capabilities,
        "supportsImageInput": (
            True
            if image_input.get("value") == "supported"
            else False
            if image_input.get("value") == "unsupported"
            else None
        ),
        "slotCompatibility": project_slot_compatibility(
            upstream_id,
            pinned,
            observed,
            curated=curated_capabilities,
        ),
        **credential_compatibility,
        **reasoning,
    }


def project_agent_model_candidates(
    public_config: dict[str, Any],
    catalog_state: dict[str, Any],
) -> list[dict[str, Any]]:
    """Union pinned and observed models for configured Providers only."""

    llm = public_config.get("llm") if isinstance(public_config.get("llm"), dict) else {}
    providers = llm.get("providers") if isinstance(llm.get("providers"), dict) else {}
    catalog_providers = (
        catalog_state.get("providers") if isinstance(catalog_state.get("providers"), dict) else {}
    )
    candidates: dict[str, dict[str, Any]] = {}
    for raw_provider_id, raw_provider in providers.items():
        provider_id = str(raw_provider_id)
        if not isinstance(raw_provider, dict):
            continue
        provider = raw_provider
        provider_catalog = catalog_providers.get(provider_id, {})
        if not isinstance(provider_catalog, dict):
            provider_catalog = {}
        pinned_models = provider.get("models") if isinstance(provider.get("models"), dict) else {}
        observed_models = (
            provider_catalog.get("models")
            if isinstance(provider_catalog.get("models"), dict)
            else {}
        )
        credential_compatibility = _provider_credential_compatibility(provider)
        current_provider_fingerprint = provider_discovery_fingerprint(provider)
        for raw_model_key in sorted(set(pinned_models) | set(observed_models), key=str):
            model_key = str(raw_model_key)
            pinned = pinned_models.get(raw_model_key, {})
            observed = observed_models.get(raw_model_key, {})
            if not isinstance(pinned, dict):
                pinned = {}
            if not isinstance(observed, dict):
                observed = {}
            try:
                make_model_ref(provider_id, model_key)
            except ValueError:
                continue
            candidate = _candidate(
                provider_id=provider_id,
                provider=provider,
                model_key=model_key,
                pinned=pinned,
                observed=observed,
                provider_catalog=provider_catalog,
                credential_compatibility=credential_compatibility,
                current_provider_fingerprint=current_provider_fingerprint,
            )
            candidates[candidate["modelRef"]] = candidate
    return sorted(
        candidates.values(),
        key=lambda item: (
            str(item.get("providerLabel") or "").casefold(),
            str(item.get("label") or "").casefold(),
            str(item.get("modelRef") or "").casefold(),
        ),
    )


def _legacy_model_options(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the old pinned-only workspace field derived from the same snapshot."""

    options: list[dict[str, Any]] = []
    for candidate in candidates:
        if candidate.get("runtimeSelectable") is not True:
            continue
        # Selection options follow the same enablement and health gates as the
        # Agent picker; disabled or unhealthy providers stay visible only in
        # the full candidate payload for diagnostics.
        if candidate.get("providerEnabled") is not True:
            continue
        if candidate.get("providerHealthy") is not True:
            continue
        provider = {
            "id": candidate["providerId"],
            "provider_id": candidate["providerId"],
            "label": candidate["providerLabel"],
            "kind": candidate["providerKind"],
            "driver": candidate["providerKind"],
            "base_url": candidate["providerBaseUrl"],
            "requires_api_key": candidate["requiresApiKey"],
        }
        details = {
            "capabilities": candidate["capabilities"],
            "reasoning_effort_values": list(candidate.get("reasoningEffortValues") or []),
            "default_reasoning_effort": str(candidate.get("defaultReasoningEffort") or ""),
            "reasoning_effort_adapter": str(candidate.get("reasoningAdapter") or "none"),
            "reasoning_effort_map": dict(candidate.get("reasoningEffortMap") or {}),
        }
        options.append(
            {
                "model_ref": candidate["modelRef"],
                "provider_id": candidate["providerId"],
                "upstream_id": candidate["upstreamId"],
                "model_id": candidate["modelRef"],
                "source": "provider_model",
                "provider": provider,
                "contextWindow": candidate["contextWindow"],
                "provider_kind": candidate["providerKind"],
                "model": candidate["upstreamId"],
                "label": candidate["label"],
                "details": details,
                "transport": candidate["transport"],
                "api_key_env": candidate["apiKeyEnv"],
                "api_key_configured": candidate["apiKeyConfigured"],
                "api_key_state": candidate["apiKeyState"],
                "supports_image_input": candidate["supportsImageInput"],
                "capability_status": candidate["capabilityStatus"],
                "capability_source": candidate["capabilitySource"],
            }
        )
    return options


_AGENT_MODEL_CANDIDATES_CACHE_TTL_SECONDS = 90.0
_AGENT_MODEL_CANDIDATES_CACHE_LOCK = threading.Lock()
_AGENT_MODEL_CANDIDATES_CACHE: tuple[tuple[Any, ...], float, dict[str, Any]] | None = None


def _agent_model_candidates_file_signature(path: Path) -> tuple[str, int, int] | None:
    """Same (path, mtime_ns, size) stat signature as the public_config cache."""

    try:
        stat = path.stat()
    except OSError:
        return None
    return (str(path), stat.st_mtime_ns, stat.st_size)


def _agent_model_candidates_cache_signature() -> tuple[Any, ...]:
    """Signature of everything the candidate payload is derived from.

    Mirrors config_service._config_result_cache_signature: the bound loader
    callables are part of the key so rebinding them (tests, alternative config
    paths) always misses, and the file stats catch operator edits to
    config.toml / model-catalog-state.json without needing a write hook. Path
    strings are part of each stat signature so pytest tmp dirs never share an
    entry, and the config path is read through the public_config module
    attribute at call time so monkeypatched CONFIG_PATH is honored.
    """
    return (
        load_public_config,
        load_model_catalog_state,
        public_config_hash,
        _agent_model_candidates_file_signature(
            Path(str(public_config_module.CONFIG_PATH)).expanduser().resolve()
        ),
        _agent_model_candidates_file_signature(resolve_model_catalog_state_path()),
    )


def _build_agent_model_candidates_payload() -> dict[str, Any]:
    public_config = load_public_config()
    catalog_state = load_model_catalog_state()
    candidates = project_agent_model_candidates(public_config, catalog_state)
    return {
        "operatorConfigHash": public_config_hash(public_config),
        "candidates": candidates,
        "modelOptions": _legacy_model_options(candidates),
    }


def list_agent_model_candidates() -> dict[str, Any]:
    """Load each canonical source once and project one consistent workspace payload.

    The projected payload is cached at process level keyed on
    ``_agent_model_candidates_cache_signature``; the signature check is two
    stats, so operator edits invalidate without any write hook. Callers always
    receive a private deep copy (cache hit and rebuild alike) and may mutate
    the payload without affecting other callers.
    """

    signature = _agent_model_candidates_cache_signature()
    now = time.monotonic()
    global _AGENT_MODEL_CANDIDATES_CACHE
    with _AGENT_MODEL_CANDIDATES_CACHE_LOCK:
        cached = _AGENT_MODEL_CANDIDATES_CACHE
        if cached is not None and cached[0] == signature and now < cached[1]:
            return copy.deepcopy(cached[2])
    payload = _build_agent_model_candidates_payload()
    with _AGENT_MODEL_CANDIDATES_CACHE_LOCK:
        _AGENT_MODEL_CANDIDATES_CACHE = (
            signature,
            time.monotonic() + _AGENT_MODEL_CANDIDATES_CACHE_TTL_SECONDS,
            copy.deepcopy(payload),
        )
    return payload


__all__ = [
    "list_agent_model_candidates",
    "project_agent_model_candidates",
    "project_reasoning_contract",
    "project_slot_compatibility",
    "reasoning_effort_options",
]
