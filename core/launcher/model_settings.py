"""Launcher-scoped entry to the operator model configuration workspace."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field

from config.llm_credentials import canonicalize_credential_ref
from config.llm_identity import split_model_ref
from config.lock_errors import ConfigEditLockBusy
from core.web.routes import config as config_routes
from core.web.services import config_service, provider_config_service
from core.web.services.model_reference_service import ModelReferenceConflictError


class _ModelSettingsRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def redact_invalid_request(request):
            try:
                return await handle(request)
            except RequestValidationError:
                raise HTTPException(status_code=422, detail="Invalid model settings request") from None

        return redact_invalid_request


router = APIRouter(route_class=_ModelSettingsRoute)


class ModelSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    body: dict[str, Any] = Field(default_factory=dict)
    providerId: str = ""
    modelKey: str = ""


# Reuse the Workbench DTOs and entry functions, with a fixed action allowlist.
_ACTIONS = {
    "preview": (config_routes.ConfigDraftPayload, config_routes.config_draft_preview),
    "suggestProviderId": (config_routes.ConfigProviderSuggestionPayload, config_routes.config_draft_provider_id_suggestion),
    "addProvider": (config_routes.ConfigProviderDraftPayload, config_routes.config_draft_add_provider),
    "updateProvider": (config_routes.ConfigProviderDraftPayload, config_routes.config_draft_update_provider),
    "deleteProvider": (config_routes.ConfigProviderDraftPayload, config_routes.config_draft_delete_provider),
    "previewProviderRoute": (config_routes.ConfigProviderDraftPayload, config_routes.config_draft_preview_provider_route),
    "discoverProvider": (config_routes.ConfigProviderDiscoveryPayload, config_routes.config_draft_discover_provider),
    "pinProviderModel": (config_routes.ConfigProviderModelPayload, config_routes.config_draft_pin_provider_model),
    "unpinProviderModel": (config_routes.ConfigProviderModelPayload, config_routes.config_draft_unpin_provider_model),
    "addModel": (config_routes.ConfigDraftAddModelPayload, config_routes.config_draft_add_model),
    "updateModel": (config_routes.ConfigDraftUpdateModelPayload, config_routes.config_draft_update_model),
    "deleteModel": (config_routes.ConfigDraftDeleteModelPayload, config_routes.config_draft_delete_model),
    "testLlm": (config_routes.ConfigDraftTestPayload, config_service.run_draft_llm_test),
    "checkModelCapabilities": (config_routes.ConfigDraftCapabilityPayload, config_service.draft_check_model_image_input_capabilities),
    "testDecisionModel": (config_routes.DecisionModelProbePayload, config_routes.config_test_decision_model),
    "apply": (config_routes.ConfigDraftPayload, config_service.apply_config_workspace),
}
_PROVIDER_PATH_ACTIONS = {
    "updateProvider", "deleteProvider", "previewProviderRoute", "discoverProvider",
    "pinProviderModel", "unpinProviderModel",
}
_NON_WORKSPACE_ACTIONS = {"suggestProviderId", "previewProviderRoute", "testLlm", "testDecisionModel"}

_WORKSPACE_FIELDS = {
    "message", "hash", "baseHash", "language", "envWriteFailureCount", "envWriteFailures",
    "modelLibraryCount", "modelAliasUsage", "schemaVersion", "providerOptions", "modelCatalog",
    "draftMeta", "modelPresetOptions", "decisionModelPresets", "providerPresetOptions",
    "modelOptions", "impactedRefs", "capabilityResults",
}
_SECRET_FIELDS = {
    "api_key", "apikey", "access_token", "refresh_token", "authorization",
    "proxy-authorization", "x-api-key", "api-key", "password", "secret",
}


def _public_base_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    return parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[-1], query="", fragment="").geturl()


def _redact_model_fields(value: Any) -> Any:
    if isinstance(value, dict):
        public: dict[str, Any] = {}
        for key, item in value.items():
            if key.lower() in _SECRET_FIELDS:
                public[key] = ""
            elif key in {"baseUrl", "base_url"} and isinstance(item, str):
                public[key] = _public_base_url(item)
            else:
                public[key] = _redact_model_fields(item)
        return public
    if isinstance(value, list):
        return [_redact_model_fields(item) for item in value]
    return value


def _project_workspace(workspace: dict[str, Any]) -> dict[str, Any]:
    public = workspace["publicConfig"]
    llm = public.get("llm", {})
    return {
        **_redact_model_fields({key: workspace[key] for key in _WORKSPACE_FIELDS if key in workspace}),
        "publicConfig": {"llm": _redact_model_fields(llm)},
        "configPath": "",
        "rawToml": "",
        "runtimeProfile": "",
        "defaultMode": "",
        "defaultRoute": "",
        "intakeMode": "",
        "modeAvailability": {},
        "domainAvailability": {},
        "modelLabels": {},
        "modelImageInputSupport": {},
        "blockingCount": 0,
        "warningCount": 0,
        "sections": [],
        "featureDecisions": {"configRevision": "", "source": "", "features": {}},
        "diagnosis": {"blocking_issues": [], "warnings": [], "suggested_actions": []},
        "summary": {},
        "editorSections": [
            section for section in workspace.get("editorSections", []) if section["path"].startswith("llm.")
        ],
        "editorMeta": {
            path: meta for path, meta in workspace.get("editorMeta", {}).items() if path.startswith("llm.")
        },
    }


def _credential_envs(public_config: dict[str, Any]) -> set[str]:
    providers = public_config.get("llm", {}).get("providers", {})
    if not isinstance(providers, dict):
        raise ValueError("Invalid provider configuration")
    envs: set[str] = set()
    for provider in providers.values():
        if isinstance(provider, dict):
            ref = canonicalize_credential_ref(str(provider.get("credential_ref") or "none"))
            if ref.startswith("env:"):
                envs.add(ref.removeprefix("env:"))
    return envs


def _validate_draft_meta(meta: dict[str, Any], submitted: dict[str, Any], saved: dict[str, Any]) -> None:
    pending = meta.get("pending_api_keys", {})
    cleared = meta.get("pending_cleared_api_keys", [])
    if (
        set(meta) - {"pending_api_keys", "pending_cleared_api_keys"}
        or not isinstance(pending, dict)
        or not isinstance(cleared, list)
    ):
        raise ValueError("Invalid credential draft metadata")
    submitted_envs = _credential_envs(submitted)
    if any(
        env not in submitted_envs or not isinstance(token, str)
        or config_service._resolve_pending_api_key(env, token) is None
        for env, token in pending.items()
    ):
        raise ValueError("Invalid pending credential")
    saved_envs = _credential_envs(saved)
    if any(not isinstance(env, str) or env not in saved_envs for env in cleared):
        raise ValueError("Invalid credential clear scope")


def _prepare_draft(payload: config_routes.ConfigDraftPayload, *, apply: bool) -> dict[str, Any]:
    for candidate in (payload.publicConfig, payload.baseConfig):
        if candidate is not None and (
            candidate.keys() - {"llm"} or ("llm" in candidate and not isinstance(candidate["llm"], dict))
        ):
            raise ValueError("Model settings require an LLM-only draft")
    saved = config_service._with_config_workspace_defaults(config_service.load_public_config())
    if apply and (not payload.baseHash or payload.baseHash != config_service.public_config_hash(saved)):
        raise config_service.ConfigConflictError("The saved config changed. Reload before saving.")
    if apply and "llm" not in payload.publicConfig:
        raise ValueError("Saving requires an LLM draft")
    submitted = {**saved, **payload.publicConfig}
    _validate_draft_meta(payload.draftMeta, submitted, saved)
    payload.publicConfig = submitted
    # Only the server's canonical snapshot is eligible to serve as a merge baseline.
    payload.baseConfig = saved if apply else None
    return saved


_PROVIDER_NON_ROUTE_FIELDS = {"models", "label", "enabled", "context_window"}


def _provider_route(provider: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in provider.items() if key not in _PROVIDER_NON_ROUTE_FIELDS}


def _probe_credential(
    payload: config_routes.ConfigDraftPayload,
    saved: dict[str, Any],
    provider_id: str,
    *,
    explicit: str = "",
    allow_pending: bool = True,
) -> tuple[str, str]:
    provider = payload.publicConfig.get("llm", {}).get("providers", {}).get(provider_id)
    if not isinstance(provider, dict):
        raise ValueError("Unknown model provider")
    ref = canonicalize_credential_ref(str(provider.get("credential_ref") or "none"))
    if allow_pending and ref.startswith("env:"):
        env = ref.removeprefix("env:")
        pending = payload.draftMeta.get("pending_api_keys", {})
        cleared = payload.draftMeta.get("pending_cleared_api_keys", [])
        if env in pending:
            secret = config_service._resolve_pending_api_key(env, pending[env])
            if not secret or env in cleared:
                raise ValueError("Pending model credential is unavailable")
            if not explicit:
                return secret, f"pending-env:{env}"
    if explicit and ref != "oauth:chatgpt":
        return explicit, ""
    if ref == "none" and provider.get("auth_kind") == "none" and provider.get("requires_credential", False) is False:
        return "", "not-required"

    saved_provider = saved.get("llm", {}).get("providers", {}).get(provider_id)
    if not isinstance(saved_provider, dict) or not config_service._config_values_equal(
        _provider_route(provider), _provider_route(saved_provider),
    ):
        raise ValueError("Saved credentials require the saved provider route")
    return "", ""


def _llm_probe_guard(
    payload: config_routes.ConfigDraftTestPayload | config_routes.ConfigDraftCapabilityPayload,
    saved: dict[str, Any],
) -> Callable[[str, str], None] | None:
    llm = payload.publicConfig["llm"]
    if int(llm.get("schema_version") or 2) != 2:
        if not config_service._config_values_equal(llm, saved["llm"]):
            raise ValueError("Legacy credential probes require the saved configuration")
        return None

    if isinstance(payload, config_routes.ConfigDraftCapabilityPayload):
        model_ids = [item.strip() for item in payload.modelIds if item.strip()]
        if not model_ids:
            model_ids = [
                option["model_id"] for option in config_service.list_llm_model_options(payload.publicConfig)
            ]
        provider_ids = {split_model_ref(model_id)[0] for model_id in model_ids}
    elif payload.modelId.strip():
        provider_ids = {split_model_ref(payload.modelId.strip())[0]}
    elif payload.profileId.strip():
        effective = config_service.build_effective_config(payload.publicConfig)
        profile = effective.llm.get_profile(profile_id=payload.profileId.strip())
        provider_ids = {profile.provider_id}
        if profile.fallback:
            fallback_provider_id = effective.llm.get_profile(profile_id=profile.fallback).provider_id
            _probe_credential(payload, saved, fallback_provider_id, allow_pending=False)
    else:
        raise ValueError("A model or profile is required")

    expected_sources = {
        provider_id: _probe_credential(payload, saved, provider_id)[1] for provider_id in provider_ids
    }

    def guard(provider_id: str, source: str) -> None:
        expected = expected_sources.get(provider_id)
        if expected is None or (expected and expected != source):
            raise ValueError("Model probe credentials changed before use")

    return guard


def _dispatch(request: ModelSettingsRequest) -> dict[str, Any]:
    if request.action == "workspace":
        if request.body or request.providerId or request.modelKey:
            raise ValueError("Workspace does not accept input")
        return _project_workspace(config_service.get_config_workspace())
    action = _ACTIONS.get(request.action)
    if action is None:
        raise ValueError("Unsupported model settings action")
    dto, handler = action
    if request.body.keys() - dto.model_fields.keys():
        raise ValueError("Unexpected model settings fields")
    payload = dto.model_validate(request.body)
    if request.action == "apply":
        with config_service._config_edit_lock(config_service.resolve_config_path()):
            _prepare_draft(payload, apply=True)
            result = handler(
                payload.publicConfig, base_config=payload.baseConfig, draft_meta=payload.draftMeta,
                base_hash=payload.baseHash, model_config_only=True,
            )
    else:
        if isinstance(payload, config_routes.ConfigDraftPayload):
            saved = _prepare_draft(payload, apply=False)
        if request.action in _PROVIDER_PATH_ACTIONS:
            if not request.providerId or request.providerId != payload.providerId:
                raise ValueError("Provider identity does not match")
            if request.action == "unpinProviderModel":
                if not request.modelKey or (
                    "modelKey" in payload.model_fields_set and payload.modelKey != request.modelKey
                ):
                    raise ValueError("Model identity does not match")
                result = handler(request.providerId, request.modelKey, payload)
            else:
                if request.action == "discoverProvider":
                    credential, _ = _probe_credential(
                        payload, saved, request.providerId, explicit=payload.credentialValue,
                    )
                    payload.credentialValue = credential
                result = handler(request.providerId, payload)
        elif request.action == "testLlm":
            result = handler(
                payload.publicConfig, draft_meta=payload.draftMeta, model_id=payload.modelId,
                profile_id=payload.profileId, capability=payload.capability,
                credential_guard=_llm_probe_guard(payload, saved),
            )
        elif request.action == "checkModelCapabilities":
            result = handler(
                payload.publicConfig, draft_meta=payload.draftMeta, base_hash=payload.baseHash,
                model_ids=payload.modelIds, credential_guard=_llm_probe_guard(payload, saved),
            )
        else:
            result = handler(payload)
    return result if request.action in _NON_WORKSPACE_ACTIONS else _project_workspace(result)


def _model_reference_conflict(impact: dict[str, Any]) -> HTTPException:
    detail = provider_config_service.project_model_reference_impact(impact)
    for field in ("liveReferences", "historicalReferences"):
        for reference in detail.get(field, []):
            reference.pop("sourcePath", None)
    return HTTPException(status_code=409, detail=detail)


@router.post("/api/launcher/settings/models")
def launcher_model_settings(payload: ModelSettingsRequest) -> dict[str, Any]:
    try:
        with config_service.model_settings_workspace_scope():
            return _dispatch(payload)
    except HTTPException as exc:
        # The Workbench handlers classify service errors; their detail may contain
        # arbitrary validation input. Only vetted structured errors pass through.
        detail = exc.detail
        if isinstance(detail, dict) and detail.get("code") == "provider_discovery_failed":
            safe_detail = {
                key: detail[key] for key in ("code", "providerId", "reasonCode", "retryable") if key in detail
            }
            raise HTTPException(status_code=exc.status_code, detail=safe_detail) from None
        if exc.status_code == 409:
            if isinstance(detail, dict) and "liveReferenceCount" in detail:
                raise _model_reference_conflict(detail) from None
            raise HTTPException(status_code=409, detail="Model settings changed or are in use. Reload and try again.") from None
        raise HTTPException(status_code=exc.status_code, detail="Model settings action failed") from None
    except ModelReferenceConflictError as exc:
        raise _model_reference_conflict(exc.impact) from None
    except (config_service.ConfigConflictError, ConfigEditLockBusy):
        raise HTTPException(status_code=409, detail="The saved config changed. Reload before saving.") from None
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid model settings request") from None
