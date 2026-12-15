import base64
import copy
import json
import struct
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from config import models as config_models
from config import public_config as public_config_module
from config.llm_identity import provider_discovery_fingerprint
from config.model_catalog import save_model_catalog_state
from config.models import LLMProfile, ProviderConfig
from config.public_config import (
    LLM_MODEL_PRESETS,
    UNCONFIGURED_MODEL_REF,
    load_public_config as load_operator_public_config,
    public_config_hash,
)
from config.runtime_capabilities import MODEL_CAPABILITY_CACHE_ENV
from core.web.app import create_app, ensure_web_routes_registered
from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
from core.web.services.model_reference_service import ModelReferenceConflictError
from core.web.services import (
    config_editor_schema,
    config_service,
    diagnostics_service,
    log_service,
    provider_config_service,
    runtime_scene_service,
    runtime_service,
    self_evolution_control_service,
    self_evolution_service,
    session_service,
    supervised_control_service,
    workbench_contract_service,
)
import core.web.services.avatar_image_service as avatar_image_service
import core.web.services.theme_background_service as theme_background_service
from tests.helpers.web_chat_state import _seed_chat_state
from tests.helpers.web_runtime_scene import _seed_runtime_scene_bundle

pytestmark = pytest.mark.serial


client = TestClient(create_app(), headers={CONTROL_TOKEN_HEADER: get_control_token()})


def _walk_json(value):
    yield value
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _walk_json(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_json(item)


def test_provider_discovery_route_returns_only_controlled_failure_details(monkeypatch) -> None:
    submitted = {
        "llm": {
            "schema_version": 2,
            "providers": {
                "relay_a": {
                    "label": "Relay A",
                    "service_class": "relay",
                    "vendor": "multi_model",
                    "driver": "openai",
                    "base_url": "https://relay.example/v1",
                    "auth_kind": "none",
                    "credential_ref": "none",
                    "requires_credential": False,
                    "protocols": {"default": "responses", "allowed": ["responses"]},
                    "discovery": {"mode": "auto", "adapter": "openai_compatible", "cache_ttl_seconds": 0},
                    "models": {
                        "model-a": {
                            "upstream_id": "model-a",
                            "label": "Model A",
                            "enabled": True,
                        }
                    },
                }
            },
            "profiles": {
                "primary": {
                    "model_ref": "relay_a/model-a",
                    "overrides": {},
                }
            },
            "model_aliases": {},
        }
    }
    monkeypatch.setattr(provider_config_service, "load_public_config", lambda: copy.deepcopy(submitted))
    monkeypatch.setattr(
        provider_config_service,
        "discover_provider_models",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            TimeoutError("secret-value https://relay.example/models?api_key=secret-value")
        ),
    )

    response = client.post(
        "/api/config/draft/providers/relay_a/discover",
        json={
            "publicConfig": submitted,
            "draftMeta": {},
            "baseHash": public_config_hash(submitted),
            "providerId": "relay_a",
            "credentialValue": "secret-value",
        },
    )

    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {
        "code": "provider_discovery_failed",
        "providerId": "relay_a",
        "reasonCode": "timeout",
        "retryable": True,
    }
    assert "secret-value" not in response.text
    assert "relay.example" not in response.text


def _sensitive_model_reference_impact() -> dict:
    return {
        "modelId": "relay_a/model-a",
        "liveReferences": [
            {
                "source": "agent_registry",
                "sourcePath": "pending-secret:token"
                if index == 0
                else "workspace/agents.json",
                "path": f"agents[{index}].modelId",
                "field": "modelId",
                "ownerType": "agent",
                "ownerId": f"agent-{index}",
                "label": {"credential_ref": "env:SECRET"}
                if index == 0
                else f"Agent {index}",
                "historical": False,
                "rawPayload": "pending-secret:token",
                "nested": {"credential_ref": "env:SECRET"},
            }
            for index in range(55)
        ],
        "historicalReferences": [],
        "liveReferenceCount": 73,
        "historicalReferenceCount": 0,
        "blocking": True,
        "rawPayload": "pending-secret:token",
        "credential_ref": "env:SECRET",
    }


def test_provider_create_route_returns_full_workspace_without_submitted_secret(
    monkeypatch,
) -> None:
    submitted = {
        "llm": {
            "schema_version": 2,
            "providers": {
                "relay_a": {
                    "label": "Relay A",
                    "service_class": "relay",
                    "vendor": "multi_model",
                    "driver": "openai",
                    "base_url": "https://relay-a.example/v1",
                    "auth_kind": "none",
                    "credential_ref": "none",
                    "requires_credential": False,
                    "protocols": {"default": "responses", "allowed": ["responses"]},
                    "discovery": {"mode": "manual", "adapter": "manual", "cache_ttl_seconds": 0},
                    "models": {
                        "base-model": {
                            "upstream_id": "base-model",
                            "label": "Base Model",
                            "enabled": True,
                        }
                    },
                }
            },
            "profiles": {
                "primary": {"model_ref": "relay_a/base-model", "overrides": {}}
            },
            "model_aliases": {},
        }
    }
    provider = {
        "label": "Relay B",
        "service_class": "relay",
        "vendor": "multi_model",
        "driver": "openai",
        "base_url": "https://relay.example/v1",
        "auth_kind": "api_key",
        "credential_ref": "env:VIBELUTION_LLM_PROVIDER_RELAY_B_API_KEY",
        "requires_credential": True,
        "protocols": {"default": "responses", "allowed": ["responses"]},
        "discovery": {
            "mode": "auto",
            "adapter": "openai_compatible",
            "cache_ttl_seconds": 3600,
        },
        "models": {},
    }
    monkeypatch.setattr(
        provider_config_service,
        "load_public_config",
        lambda: copy.deepcopy(submitted),
    )
    response = client.post(
        "/api/config/draft/providers",
        json={
            "publicConfig": submitted,
            "baseHash": public_config_hash(submitted),
            "providerId": "relay_b",
            "provider": provider,
            "credentialValue": "secret-value",
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert {
        "publicConfig",
        "draftMeta",
        "editorSections",
        "hash",
        "providerOptions",
        "modelCatalog",
    } <= set(payload)
    assert payload["publicConfig"]["llm"]["providers"]["relay_b"]["credential_ref"] == (
        "env:VIBELUTION_LLM_PROVIDER_RELAY_B_API_KEY"
    )
    pending_token = payload["draftMeta"]["pending_api_keys"][
        "VIBELUTION_LLM_PROVIDER_RELAY_B_API_KEY"
    ]
    assert pending_token.startswith("pending-secret:")
    assert payload["providerOptions"][0]["base_url"] == "https://relay-a.example/v1"
    assert "secret-value" not in response.text


def test_provider_create_discover_and_pin_routes_chain_full_workspace(
    monkeypatch,
) -> None:
    provider = {
        "label": "Relay B",
        "service_class": "relay",
        "vendor": "multi_model",
        "driver": "openai",
        "base_url": "https://relay-b.example/v1",
        "auth_kind": "api_key",
        "credential_ref": "env:VIBELUTION_LLM_PROVIDER_RELAY_B_API_KEY",
        "requires_credential": True,
        "protocols": {"default": "responses", "allowed": ["responses"]},
        "discovery": {
            "mode": "auto",
            "adapter": "openai_compatible",
            "cache_ttl_seconds": 3600,
        },
        "models": {},
    }
    submitted = {
        "llm": {
            "schema_version": 2,
            "providers": {
                "relay_a": {
                    **copy.deepcopy(provider),
                    "label": "Relay A",
                    "credential_ref": "none",
                    "requires_credential": False,
                    "auth_kind": "none",
                    "models": {
                        "base-model": {
                            "upstream_id": "base-model",
                            "label": "Base Model",
                            "enabled": True,
                        }
                    },
                }
            },
            "profiles": {
                "primary": {
                    "model_ref": "relay_a/base-model",
                    "overrides": {},
                }
            },
            "model_aliases": {},
        }
    }
    base_hash = public_config_hash(submitted)
    monkeypatch.setattr(
        provider_config_service,
        "load_public_config",
        lambda: copy.deepcopy(submitted),
    )
    monkeypatch.setattr(
        provider_config_service,
        "discover_provider_models",
        lambda _public_config, provider_id, **_kwargs: SimpleNamespace(
            provider_id=provider_id,
            adapter_id="openai_compatible",
            attempted_endpoints=("models",),
            discovered_at="2026-07-11T00:00:00+00:00",
            models=(SimpleNamespace(upstream_id="gpt-b"),),
        ),
    )

    created_response = client.post(
        "/api/config/draft/providers",
        json={
            "publicConfig": submitted,
            "draftMeta": {},
            "baseHash": base_hash,
            "providerId": "relay_b",
            "provider": provider,
            "credentialValue": "secret-value",
        },
    )
    assert created_response.status_code == 200, created_response.text
    created = created_response.json()

    discovered_response = client.post(
        "/api/config/draft/providers/relay_b/discover",
        json={
            "publicConfig": created["publicConfig"],
            "draftMeta": created["draftMeta"],
            "baseHash": base_hash,
            "providerId": "relay_b",
        },
    )
    assert discovered_response.status_code == 200, discovered_response.text
    discovered = discovered_response.json()

    pinned_response = client.post(
        "/api/config/draft/providers/relay_b/models",
        json={
            "publicConfig": discovered["publicConfig"],
            "draftMeta": discovered["draftMeta"],
            "baseHash": base_hash,
            "providerId": "relay_b",
            "upstreamId": "gpt-b",
        },
    )
    assert pinned_response.status_code == 200, pinned_response.text
    pinned = pinned_response.json()

    for workspace in (created, discovered, pinned):
        assert {
            "publicConfig",
            "draftMeta",
            "editorSections",
            "hash",
            "providerOptions",
            "modelCatalog",
        } <= set(workspace)
        assert workspace["draftMeta"]["pending_api_keys"]
    assert pinned["publicConfig"]["llm"]["providers"]["relay_b"]["models"][
        "gpt-b"
    ]["upstream_id"] == "gpt-b"
    assert "secret-value" not in created_response.text
    assert "secret-value" not in discovered_response.text
    assert "secret-value" not in pinned_response.text


def test_provider_create_and_discover_routes_redact_catalog_capability_provenance(
    monkeypatch,
    tmp_path,
) -> None:
    submitted = {
        "llm": {
            "schema_version": 2,
            "providers": {
                "relay_a": {
                    "label": "Relay A",
                    "service_class": "relay",
                    "vendor": "multi_model",
                    "driver": "openai",
                    "base_url": "https://relay-a.example/v1",
                    "auth_kind": "none",
                    "credential_ref": "none",
                    "requires_credential": False,
                    "protocols": {"default": "responses", "allowed": ["responses"]},
                    "discovery": {"mode": "manual", "adapter": "manual", "cache_ttl_seconds": 0},
                    "models": {
                        "base-model": {
                            "upstream_id": "base-model",
                            "label": "Base Model",
                            "enabled": True,
                        }
                    },
                }
            },
            "profiles": {
                "primary": {"model_ref": "relay_a/base-model", "overrides": {}}
            },
            "model_aliases": {},
        }
    }
    save_model_catalog_state(
        {
            "schemaVersion": 2,
            "providers": {
                "relay_a": {
                    "status": "reachable",
                    "catalogStale": False,
                    "models": {
                        "base-model": {
                            "upstreamId": "base-model",
                            "label": "Base Model",
                            "availability": "observed",
                            "capabilities": {
                                "image_input": {
                                    "value": "supported",
                                    "source": "runtime_probe",
                                    "confidence": "high",
                                    "checked_at": "2026-07-11T10:00:00Z",
                                    "error": "Bearer secret-value",
                                    "rawMetadata": {"token": "secret-value"},
                                    "unknownNested": {"secret": "secret-value"},
                                },
                                "tool_calling": {
                                    "value": "unsupported",
                                    "source": "provider_endpoint",
                                    "confidence": "medium",
                                    "checked_at": "2026-07-11T09:00:00Z",
                                },
                                "reasoning": {
                                    "value": "unknown",
                                    "source": "driver_default",
                                    "confidence": "low",
                                    "checked_at": "2026-07-11T08:00:00Z",
                                },
                                "credential_ref": {
                                    "value": "supported",
                                    "source": "operator_override",
                                },
                                "raw_payload": {
                                    "value": "unknown",
                                    "source": "runtime_probe",
                                },
                            },
                        }
                    },
                    "warnings": [],
                }
            },
            "metadata": {"legacyCapabilityImportCompleted": False},
        },
        tmp_path / "model-catalog-state.json",
    )
    monkeypatch.setenv("VIBELUTION_CONFIG_PATH", str(tmp_path / "config.toml"))
    monkeypatch.setattr(
        provider_config_service,
        "load_public_config",
        lambda: copy.deepcopy(submitted),
    )
    monkeypatch.setattr(
        provider_config_service,
        "discover_provider_models",
        lambda _public_config, provider_id, **_kwargs: SimpleNamespace(
            provider_id=provider_id,
            adapter_id="manual",
            attempted_endpoints=(),
            discovered_at="2026-07-11T10:05:00Z",
            models=(),
        ),
    )

    response = client.post(
        "/api/config/draft/providers",
        json={
            "publicConfig": submitted,
            "baseHash": public_config_hash(submitted),
            "providerId": "relay_b",
            "provider": {
                "label": "Relay B",
                "service_class": "relay",
                "vendor": "multi_model",
                "driver": "openai",
                "base_url": "https://relay-b.example/v1",
                "auth_kind": "none",
                "credential_ref": "none",
                "requires_credential": False,
                "protocols": {"default": "responses", "allowed": ["responses"]},
                "discovery": {"mode": "manual", "adapter": "manual", "cache_ttl_seconds": 0},
                "models": {},
            },
        },
    )

    assert response.status_code == 200, response.text
    created = response.json()
    discovered_response = client.post(
        "/api/config/draft/providers/relay_a/discover",
        json={
            "publicConfig": created["publicConfig"],
            "draftMeta": created["draftMeta"],
            "baseHash": public_config_hash(submitted),
            "providerId": "relay_a",
        },
    )
    assert discovered_response.status_code == 200, discovered_response.text

    for route_response in (response, discovered_response):
        workspace = route_response.json()
        assert {"publicConfig", "draftMeta", "editorSections"} <= set(workspace)
        model = workspace["modelCatalog"]["providers"]["relay_a"]["models"][
            "base-model"
        ]
        assert model["capabilities"] == {
            "image_input": {
                "value": "supported",
                "source": "runtime_probe",
                "confidence": "high",
                "checked_at": "2026-07-11T10:00:00Z",
            },
            "tool_calling": {
                "value": "unsupported",
                "source": "provider_endpoint",
                "confidence": "medium",
                "checked_at": "2026-07-11T09:00:00Z",
            },
            "reasoning": {
                "value": "unknown",
                "source": "driver_default",
                "confidence": "low",
                "checked_at": "2026-07-11T08:00:00Z",
            },
        }
        serialized = json.dumps(model["capabilities"])
        for forbidden in (
            "Bearer secret-value",
            "rawMetadata",
            "unknownNested",
            "credential_ref",
            "raw_payload",
            "secret-value",
            '"error"',
        ):
            assert forbidden not in serialized
        assert "secret-value" not in route_response.text


def test_provider_route_preview_projects_bounded_redacted_impacts(monkeypatch) -> None:
    monkeypatch.setattr(
        provider_config_service,
        "preview_draft_provider_route",
        lambda *_args, **_kwargs: {
            "providerId": "relay_a",
            "routeChanged": True,
            "routePreviewToken": "a" * 64,
            "modelRefs": ["relay_a/model-a"],
            "impactedRefs": [_sensitive_model_reference_impact()],
            "rawPayload": "pending-secret:token",
        },
    )
    response = client.post(
        "/api/config/draft/providers/relay_a/route-preview",
        json={
            "providerId": "relay_a",
            "publicConfig": {},
            "baseHash": "base-hash",
            "provider": {},
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert set(payload) == {
        "impactedRefs",
        "modelRefs",
        "providerId",
        "routeChanged",
        "routePreviewToken",
    }
    impact = payload["impactedRefs"][0]
    assert impact["liveReferenceCount"] == 73
    assert len(impact["liveReferences"]) == 50
    assert impact["liveReferences"][0]["ownerId"] == "agent-0"
    flattened = [str(item) for item in _walk_json(payload)]
    assert "credential_ref" not in flattened
    assert "rawPayload" not in flattened
    assert not any("pending-secret:" in item for item in flattened)


def test_provider_route_preview_rejects_nested_and_sensitive_allowed_values(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        provider_config_service,
        "preview_draft_provider_route",
        lambda *_args, **_kwargs: {
            "providerId": {"credential_ref": "env:SECRET"},
            "routeChanged": {"rawPayload": True},
            "routePreviewToken": "pending-secret:token",
            "modelRefs": [
                "relay_a/model-a",
                {"credential_ref": "env:SECRET"},
                ["relay_a/model-b"],
                "pending-secret:token",
                "INVALID",
                "relay_a/bad/model",
            ],
            "impactedRefs": [],
            "rawPayload": "pending-secret:token",
        },
    )
    response = client.post(
        "/api/config/draft/providers/relay_a/route-preview",
        json={
            "providerId": "relay_a",
            "publicConfig": {},
            "baseHash": "base-hash",
            "provider": {},
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["providerId"] == ""
    assert payload["routeChanged"] is False
    assert payload["routePreviewToken"] == ""
    assert payload["modelRefs"] == ["relay_a/model-a"]
    flattened = [str(item) for item in _walk_json(payload)]
    assert "credential_ref" not in flattened
    assert "rawPayload" not in flattened
    assert not any("pending-secret:" in item for item in flattened)


def test_provider_reference_conflict_409_projects_redacted_detail(monkeypatch) -> None:
    def fail_with_sensitive_impact(*_args, **_kwargs):
        raise provider_config_service.ModelReferenceConflictError(
            _sensitive_model_reference_impact()
        )

    monkeypatch.setattr(
        provider_config_service,
        "draft_unpin_provider_model",
        fail_with_sensitive_impact,
    )
    response = client.request(
        "DELETE",
        "/api/config/draft/providers/relay_a/models/model-a",
        json={
            "providerId": "relay_a",
            "upstreamId": "model-a",
            "publicConfig": {},
            "baseHash": "base-hash",
        },
    )
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["modelId"] == "relay_a/model-a"
    assert detail["liveReferenceCount"] == 73
    assert len(detail["liveReferences"]) == 50
    assert detail["liveReferences"][0]["source"] == "agent_registry"
    flattened = [str(item) for item in _walk_json(detail)]
    assert "credential_ref" not in flattened
    assert "rawPayload" not in flattened
    assert not any("pending-secret:" in item for item in flattened)


@pytest.fixture(autouse=True)
def isolate_http_tests_from_terminal_ui(monkeypatch):
    from importlib import import_module

    # These routes exercise HTTP/config behavior, not the interactive terminal.
    # Log forwarding must not construct a shared CLI singleton mid-request.
    monkeypatch.setattr(import_module("core.logging.logger"), "_get_ui", lambda: None)


@pytest.fixture(autouse=True)
def disable_runtime_manager_live_control(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(supervised_control_service, "_runtime_manager_live_control_enabled", lambda: False)
    monkeypatch.setattr(self_evolution_control_service, "_runtime_manager_live_control_enabled", lambda: False)


@pytest.fixture(autouse=True)
def isolate_evolution_live_state():
    self_evolution_service.invalidate_self_evolution_overview_cache()
    with supervised_control_service._RUN_STATE_LOCK:
        supervised_control_service._RUN_STATES.clear()
        supervised_control_service._RUN_CONTROLLERS.clear()
        supervised_control_service._ACTIVE_RUN_ID = None
    with supervised_control_service._RUN_SUBSCRIBERS_LOCK:
        supervised_control_service._RUN_SUBSCRIBERS.clear()
    with self_evolution_control_service._RUN_STATE_LOCK:
        self_evolution_control_service._RUN_STATES.clear()
        self_evolution_control_service._RUN_INTERNALS.clear()
        self_evolution_control_service._ACTIVE_RUN_ID = None
    with self_evolution_control_service._RUN_SUBSCRIBERS_LOCK:
        self_evolution_control_service._RUN_SUBSCRIBERS.clear()
    yield
    self_evolution_service.invalidate_self_evolution_overview_cache()
    with supervised_control_service._RUN_STATE_LOCK:
        supervised_control_service._RUN_STATES.clear()
        supervised_control_service._RUN_CONTROLLERS.clear()
        supervised_control_service._ACTIVE_RUN_ID = None
    with supervised_control_service._RUN_SUBSCRIBERS_LOCK:
        supervised_control_service._RUN_SUBSCRIBERS.clear()
    with self_evolution_control_service._RUN_STATE_LOCK:
        self_evolution_control_service._RUN_STATES.clear()
        self_evolution_control_service._RUN_INTERNALS.clear()
        self_evolution_control_service._ACTIVE_RUN_ID = None
    with self_evolution_control_service._RUN_SUBSCRIBERS_LOCK:
        self_evolution_control_service._RUN_SUBSCRIBERS.clear()


def _ensure_preset_model(public_config: dict, preset_id: str) -> dict:
    preset = LLM_MODEL_PRESETS[preset_id]
    model_entry = copy.deepcopy(preset["model"])
    model_entry["provider"] = copy.deepcopy(preset["provider"])
    model_entry.setdefault("label", str(preset.get("label") or model_entry.get("model") or preset_id))
    model_entry.setdefault("api_key_env", f"VIBELUTION_LLM_MODEL_{preset_id.upper()}_API_KEY")
    public_config.setdefault("llm", {}).setdefault("model_library", {})[preset_id] = model_entry
    return model_entry


def load_public_config() -> dict:
    """Return a stable schema-v1 fixture for legacy ConfigRoute behavior tests."""

    public_config = copy.deepcopy(load_operator_public_config())
    public_config["llm"] = {
        "schema_version": 1,
        "model_library": {},
        "profiles": {},
    }
    for preset_id in LLM_MODEL_PRESETS:
        if preset_id in {"custom_openai_compatible_relay", "custom_opencode_relay", "custom_relay_responses"}:
            continue
        _ensure_preset_model(public_config, preset_id)
    primary_model_ref = "openai_gpt_5_5"
    public_config["llm"]["profiles"] = {
        "primary": {"model_ref": primary_model_ref},
    }
    public_config.setdefault("git", {})["commit_message_model_ref"] = primary_model_ref
    public_config.setdefault("tools", {}).setdefault("image2", {})["default_model_ref"] = "relay_image2"
    return public_config


def _replace_with_v1_model_library(
    public_config: dict,
    model_library: dict,
    *,
    primary_model_ref: str,
    providers: dict | None = None,
) -> None:
    """Keep legacy model-library tests independent from the operator schema version."""

    public_config["llm"] = {
        "schema_version": 1,
        "providers": copy.deepcopy(providers or {}),
        "model_library": copy.deepcopy(model_library),
        "profiles": {"primary": {"model_ref": primary_model_ref}},
    }
    public_config.setdefault("git", {})["commit_message_model_ref"] = primary_model_ref
    public_config.setdefault("tools", {}).setdefault("image2", {})["default_model_ref"] = primary_model_ref


def test_config_summary_exposes_language():
    response = client.get("/api/config/public")
    assert response.status_code == 200
    payload = response.json()
    assert payload["language"] in {"zh", "en"}


@pytest.fixture
def bootstrap_config(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config.setdefault("ui", {})["language"] = "en"
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    config_service._invalidate_config_result_cache()
    yield public_config
    config_service._invalidate_config_result_cache()


def test_config_bootstrap_skips_diagnostics_editor_and_tool_construction(monkeypatch, bootstrap_config):
    import sys
    from types import ModuleType
    import tools

    def unexpected(*_args, **_kwargs):
        pytest.fail("bootstrap must not run diagnostics, editor setup, or construct tools")

    monkeypatch.setattr(config_service, "inspect_public_config", unexpected)
    monkeypatch.setattr(config_service, "build_editor_sections", unexpected)
    # Keep the regression guard cold: importing the real toolbox here would
    # initialize unrelated CLI/UI singletons inside this HTTP test process.
    toolbox = ModuleType("tools.Key_Tools")
    toolbox.create_llm_facing_tools = unexpected
    monkeypatch.setitem(sys.modules, "tools.Key_Tools", toolbox)
    monkeypatch.setattr(tools, "Key_Tools", toolbox, raising=False)

    response = client.get("/api/config/bootstrap")

    assert response.status_code == 200
    payload = response.json()
    assert payload["language"] == "en"
    assert not {"blockingCount", "warningCount", "sections"} & payload.keys()
    assert payload["defaultRoute"] == config_service.get_workbench_contract(bootstrap_config)["defaultRoute"]


def test_config_bootstrap_matches_full_summary_and_preserves_diagnostics(monkeypatch, bootstrap_config):
    calls = []

    def inspect(public_config):
        calls.append("diagnostics")
        return {"diagnosis": {"blocking_issues": ["a", "b"], "warnings": ["c"]}}

    def editor(public_config, language):
        calls.append("editor")
        return []

    monkeypatch.setattr(config_service, "inspect_public_config", inspect)
    monkeypatch.setattr(config_service, "build_editor_sections", editor)
    bootstrap = client.get("/api/config/bootstrap").json()
    assert calls == []
    summary = client.get("/api/config/public").json()

    assert bootstrap == {key: summary[key] for key in bootstrap}
    assert set(summary) - set(bootstrap) == {"blockingCount", "warningCount", "sections"}
    assert summary["blockingCount"] == 2
    assert summary["warningCount"] == 1
    assert summary["sections"]
    assert calls == ["diagnostics", "editor"]


def test_config_bootstrap_http_schema_requires_typed_fields():
    # A fresh worker has no preceding HTTP request to register lazy routes.
    ensure_web_routes_registered(client.app)
    schema = client.app.openapi()
    response = schema["paths"]["/api/config/bootstrap"]["get"]["responses"]["200"]
    response_schema = response["content"]["application/json; charset=utf-8"]["schema"]
    assert response_schema["$ref"].endswith("/ConfigBootstrapResponse")
    model = schema["components"]["schemas"]["ConfigBootstrapResponse"]
    assert set(model["required"]) == set(model["properties"])
    assert model["additionalProperties"] is False
    assert model["properties"]["modelLibraryCount"]["type"] == "integer"
    assert model["properties"]["modeAvailability"]["additionalProperties"]["type"] == "boolean"
    assert not {"blockingCount", "warningCount", "sections"} & model["properties"].keys()


@pytest.mark.parametrize("writer", ["_save_public_config_and_invalidate", "_save_model_catalog_state_and_invalidate"])
def test_config_bootstrap_write_invalidates_cached_fields(monkeypatch, bootstrap_config, writer):
    first = config_service.get_config_bootstrap()
    bootstrap_config["ui"]["language"] = "zh"
    monkeypatch.setattr(config_service, "save_public_config", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(config_service, "save_model_catalog_state", lambda *_args, **_kwargs: None)
    assert config_service.get_config_bootstrap() == first

    getattr(config_service, writer)({})
    refreshed = config_service.get_config_bootstrap()
    assert refreshed["language"] == "zh"
    assert refreshed["hash"] != first["hash"]


def test_config_bootstrap_cache_signature_ttl_and_copy_isolation(monkeypatch, bootstrap_config, tmp_path):
    signature_file = tmp_path / "config.toml"
    signature_file.write_text("one", encoding="utf-8")
    monkeypatch.setattr(config_service, "CONFIG_PATH", signature_file)
    first = config_service.get_config_bootstrap()
    first["modelLabels"]["modified"] = "should not persist"
    assert "modified" not in config_service.get_config_bootstrap()["modelLabels"]

    bootstrap_config["ui"]["language"] = "zh"
    signature_file.write_text("changed length", encoding="utf-8")
    assert config_service.get_config_bootstrap()["language"] == "zh"
    bootstrap_config["ui"]["language"] = "en"
    entry = config_service._CONFIG_RESULT_CACHE["bootstrap"]
    monkeypatch.setattr(config_service.time, "monotonic", lambda: entry.expires_at + 1)
    assert config_service.get_config_bootstrap()["language"] == "en"


def test_config_bootstrap_concurrent_misses_share_one_build(monkeypatch, bootstrap_config):
    started = threading.Event()
    release = threading.Event()
    calls = []
    original = config_service._build_config_bootstrap

    def build():
        calls.append(1)
        started.set()
        assert release.wait(5)
        return original()

    monkeypatch.setattr(config_service, "_build_config_bootstrap", build)
    with ThreadPoolExecutor(max_workers=4) as executor:
        leader = executor.submit(config_service.get_config_bootstrap)
        assert started.wait(5)
        waiters = [executor.submit(config_service.get_config_bootstrap) for _ in range(3)]
        release.set()
        payloads = [future.result(timeout=5) for future in [leader, *waiters]]
    assert calls == [1]
    assert all(payload == payloads[0] for payload in payloads)


def test_config_summary_exposes_model_labels(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    model_library = {
        "gpt_5_5_gpt_5_5": {
            "provider": {"kind": "relay", "api": "openai", "base_url": "https://example.test/v1"},
            "model": "gpt-5.5",
            "label": "gpt-5.5-share",
        },
        "raw_model": {
            "provider": {"kind": "relay", "api": "openai", "base_url": "https://example.test/v1"},
            "model": "raw-model",
        },
    }
    _replace_with_v1_model_library(
        public_config,
        model_library,
        primary_model_ref="gpt_5_5_gpt_5_5",
    )

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.get("/api/config/public")

    assert response.status_code == 200
    payload = response.json()
    assert payload["modelLabels"]["gpt_5_5_gpt_5_5"] == "gpt-5.5-share"
    assert payload["modelLabels"]["raw_model"] == "raw-model"


def test_config_summary_exposes_model_image_input_support(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    providers = {
        "xiaomi_provider": {"kind": "xiaomi", "api": "openai", "base_url": "https://example.test/v1"},
    }
    model_library = {
        "vision_model": {
            "provider": {"kind": "relay", "api": "openai", "base_url": "https://example.test/v1"},
            "model": "vision-model",
            "supports_image_input": True,
        },
        "text_model": {
            "provider": {"kind": "relay", "api": "openai", "base_url": "https://example.test/v1"},
            "model": "text-model",
            "capability_status": "unsupported",
        },
        "mimo_model": {
            "provider": {"kind": "xiaomi", "api": "openai", "base_url": "https://example.test/v1"},
            "model": "mimo-v2.5",
        },
        "provider_ref_mimo_model": {
            "provider_id": "xiaomi_provider",
            "model": "mimo-v2.5",
        },
        "blocked_vision_hint_model": {
            "provider": {"kind": "relay", "api": "openai", "base_url": "https://example.test/v1"},
            "model": "gpt-5.5-vision-like",
            "capability_status": "unsupported",
        },
        "unknown_model": {
            "provider": {"kind": "relay", "api": "openai", "base_url": "https://example.test/v1"},
            "model": "unknown-model",
        },
    }
    _replace_with_v1_model_library(
        public_config,
        model_library,
        primary_model_ref="vision_model",
        providers=providers,
    )

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.get("/api/config/public")

    assert response.status_code == 200
    payload = response.json()
    assert payload["modelImageInputSupport"]["vision_model"] is True
    assert payload["modelImageInputSupport"]["text_model"] is False
    assert payload["modelImageInputSupport"]["mimo_model"] is True
    assert payload["modelImageInputSupport"]["provider_ref_mimo_model"] is True
    assert payload["modelImageInputSupport"]["blocked_vision_hint_model"] is False
    assert payload["modelImageInputSupport"]["unknown_model"] is None


def test_config_workspace_exposes_unified_config_payload(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config.setdefault("ui", {})["language"] = "en"

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.get("/api/config/workspace")

    assert response.status_code == 200
    payload = response.json()
    assert payload["language"] == "en"
    assert payload["publicConfig"]["ui"]["language"] == "en"
    assert "rawToml" in payload
    assert "diagnosis" in payload
    preset_options = {item["preset_id"]: item for item in payload["modelPresetOptions"]}
    relay_preset = preset_options["relay_gpt_5_6_luna"]
    assert relay_preset["category"] == "relay"
    assert relay_preset["provider"]["kind"] == "relay"
    assert relay_preset["provider"]["base_url"] == "https://ai-pixel.online"
    assert relay_preset["model"]["transport"] == "responses"
    assert relay_preset["model"]["contract"] == "tool_chat"
    image2_preset = preset_options["relay_image2"]
    assert image2_preset["category"] == "relay"
    assert image2_preset["provider"]["kind"] == "relay"
    assert image2_preset["provider"]["base_url"] == "https://ai-pixel.online"
    assert not image2_preset["provider"]["base_url"].endswith("/v1")
    assert image2_preset["model"]["model"] == "image2"
    assert image2_preset["model"]["streaming"] is False
    assert image2_preset["model"]["tool_calling_mode"] == "disabled"
    assert preset_options["custom_openai_compatible_relay"]["category"] == "openai_compatible"
    assert preset_options["custom_openai_compatible_relay"]["provider"]["kind"] == "openai_compatible"
    assert preset_options["custom_relay_responses"]["category"] == "relay"
    assert preset_options["custom_relay_responses"]["model"]["transport"] == "responses"
    assert preset_options["custom_opencode_relay"]["category"] == "relay"
    assert preset_options["custom_opencode_relay"]["provider"]["kind"] == "relay"
    assert preset_options["custom_opencode_relay"]["provider"]["api"] == "opencode-go"
    assert preset_options["custom_opencode_relay"]["model"]["wire_protocol"] == "responses"
    assert preset_options["xiaomi_mimo_v2_5_pro_token_plan"]["category"] == "official"
    assert preset_options["xiaomi_mimo_v2_5_pro_token_plan"]["provider"]["kind"] == "xiaomi"
    assert preset_options["xiaomi_mimo_v2_5_pro_token_plan"]["provider"]["base_url"] == (
        "https://token-plan-cn.xiaomimimo.com/v1"
    )
    assert preset_options["xiaomi_mimo_v2_5_pro_token_plan"]["model"]["model"] == "mimo-v2.5-pro"
    assert preset_options["xiaomi_mimo_v2_5_pro_token_plan"]["model"]["supports_image_input"] is False
    assert preset_options["xiaomi_mimo_v2_5_pro_token_plan"]["model"]["capability_status"] == "unsupported"
    assert preset_options["xiaomi_mimo_v2_5_multimodal"]["category"] == "official"
    assert preset_options["xiaomi_mimo_v2_5_multimodal"]["provider"]["kind"] == "xiaomi"
    assert preset_options["xiaomi_mimo_v2_5_multimodal"]["provider"]["base_url"] == "https://api.xiaomimimo.com/v1"
    assert preset_options["xiaomi_mimo_v2_5_multimodal"]["model"]["model"] == "mimo-v2.5"
    assert preset_options["xiaomi_mimo_v2_5_multimodal"]["model"]["supports_image_input"] is True
    assert preset_options["deepseek_v4_pro"]["model"]["supports_image_input"] is False
    assert preset_options["deepseek_v4_pro"]["model"]["capability_status"] == "unsupported"
    assert preset_options["deepseek_v4_flash"]["model"]["supports_image_input"] is False
    assert preset_options["deepseek_v4_flash"]["model"]["capability_status"] == "unsupported"
    provider_options = {item["provider_preset_id"]: item for item in payload["providerPresetOptions"]}
    assert provider_options["openai_main"]["vendor_label"] == "OpenAI"
    assert provider_options["openai_main"]["label"] == "OpenAI 官方 API"
    assert provider_options["openai_main"]["provider"]["kind"] == "openai"
    assert provider_options["xiaomi_mimo_token_plan_cn"]["vendor_label"] == "小米 MiMo"
    assert provider_options["xiaomi_mimo_token_plan_cn"]["label"] == "MiMo Token Plan CN"
    assert provider_options["xiaomi_mimo_api_cn"]["label"] == "MiMo 官方 API CN"
    assert provider_options["relay_openai"]["vendor_label"] == "中转站 / Relay"
    assert len([item for item in payload["providerPresetOptions"] if item["provider_preset_id"] == "openai_main"]) == 1
    assert "modelOptions" in payload
    assert "profileCards" not in payload
    assert "profileCount" not in payload


def test_config_workspace_exposes_editor_schema_without_launcher_owned_startup_settings(monkeypatch):
    public_config = config_models.AppConfig().model_dump(
        mode="json",
        exclude={"workspace_path", "effective_api_base"},
    )
    model_fixture = load_public_config()
    public_config["llm"] = copy.deepcopy(model_fixture["llm"])
    public_config["git"] = {
        "commit_message_model_ref": model_fixture["git"]["commit_message_model_ref"],
    }
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.get("/api/config/workspace")

    assert response.status_code == 200
    payload = response.json()
    editor_sections = {section["id"]: section for section in payload["editorSections"]}
    editor_meta = payload["editorMeta"]

    assert "runtime" not in editor_sections
    assert "workbench" not in editor_sections
    assert "tools" not in editor_sections
    assert "context-compression" in editor_sections
    assert "analysis" in editor_sections
    assert "prompt" not in editor_sections
    assert "llm-profiles" not in editor_sections
    assert "agent" not in editor_sections
    assert "evolution" not in editor_sections
    assert "memory" not in editor_sections
    assert "strategy" not in editor_sections
    sections_by_id = {section["id"]: section for section in payload["sections"]}
    assert "runtime" not in sections_by_id
    assert "workbench" not in sections_by_id
    assert "profiles" not in sections_by_id
    assert sections_by_id["models"]["title"] == "模型服务"
    assert "模型资产" in sections_by_id["models"]["summary"]
    assert sections_by_id["draft"]["title"] == "高级配置检查"
    assert "JSON" not in sections_by_id["draft"]["title"]
    assert "JSON" not in sections_by_id["draft"]["summary"]
    assert "草稿" not in sections_by_id["draft"]["summary"]
    assert editor_sections["context-compression"]["title"] == "上下文压缩"
    assert "git" not in editor_sections
    assert editor_sections["git-commit-model"]["path"] == "git.commit_message_model_ref"
    assert editor_sections["git-commit-model"]["title"] == "Git 提交模型"
    assert editor_sections["git-commit-model"]["fieldCount"] == 1
    assert editor_sections["git-commit-prompt"]["path"] == "git.commit_message_prompt"
    assert editor_sections["git-commit-prompt"]["title"] == "Git 提交提示词"
    assert editor_sections["git-commit-prompt"]["fieldCount"] == 1
    assert "user-profile" in editor_sections
    assert editor_sections["user-profile"]["path"] == "user_profile"
    assert editor_sections["user-profile"]["title"] == "用户信息"
    assert payload["publicConfig"]["runtime"] == public_config["runtime"]
    assert payload["publicConfig"]["workbench"] == public_config["workbench"]
    assert "runtime.profile" not in editor_meta
    assert "runtime.preflight_doctor" not in editor_meta
    assert "runtime.require_venv" not in editor_meta
    assert "workbench.backend_port" not in editor_meta
    assert "workbench.frontend_port" not in editor_meta
    assert "workbench.window_mode" not in editor_meta
    assert editor_meta["user_profile.display_name"]["kind"] == "text"
    assert editor_meta["user_profile.display_name"]["label"] == "用户显示名"
    assert editor_meta["user_profile.bio"]["kind"] == "multiline"
    assert editor_meta["user_profile.preferences"]["kind"] == "string_list"
    assert editor_meta["user_profile.avatar_preset"]["kind"] == "select"
    assert editor_meta["user_profile.avatar_preset"]["options"]
    assert editor_meta["user_profile.avatar_image_path"]["kind"] == "image"
    assert "本地图片" in editor_meta["user_profile.avatar_image_path"]["hint"]
    assert editor_meta["ui.workbench_theme.background_image_path"]["kind"] == "background_image"
    assert "项目外配置资源目录" in editor_meta["ui.workbench_theme.background_image_path"]["hint"]
    background_options = editor_meta["ui.workbench_theme.background_image_path"]["options"]
    assert background_options[0]["value"] == theme_background_service.DEFAULT_THEME_BACKGROUND_PATH
    assert background_options[0]["label"] == "石墨命令中心"
    assert {option["value"] for option in background_options} >= {
        "theme_backgrounds/default-graphite-command-center.png",
        "theme_backgrounds/default-midnight-glass.png",
        "theme_backgrounds/default-sunrise-research.png",
        "theme_backgrounds/default-glass-observatory.png",
        "theme_backgrounds/default-promptsref-candid-lifestyle.png",
        "theme_backgrounds/default-promptsref-mirror-cosplay.png",
        "theme_backgrounds/default-promptsref-sunlit-street.png",
        "theme_backgrounds/default-promptsref-negative-film-street.png",
        "theme_backgrounds/default-promptsref-tokyo-shadow-snap.png",
        "theme_backgrounds/default-wallpaper-football-editorial.png",
        "theme_backgrounds/default-wallpaper-storm-manga-warrior.png",
        "theme_backgrounds/default-wallpaper-neon-hunter-stage.png",
        "theme_backgrounds/default-wallpaper-golden-stadium.png",
        "theme_backgrounds/default-wallpaper-neon-casino-lounge.png",
        "theme_backgrounds/prompt-trend-wallpaper-01-mountain-observatory.png",
        "theme_backgrounds/prompt-trend-wallpaper-02-memory-atrium.png",
        "theme_backgrounds/prompt-trend-wallpaper-03-pixel-skyline.png",
        "theme_backgrounds/prompt-trend-wallpaper-04-floating-archive-islands.png",
        "theme_backgrounds/prompt-trend-wallpaper-05-eco-cyber-city.png",
    }
    assert editor_meta["ui.workbench_theme.background_readability"]["kind"] == "select"
    assert [option["value"] for option in editor_meta["ui.workbench_theme.background_readability"]["options"]] == [
        "soft",
        "standard",
        "strong",
    ]
    assert "可读" in editor_meta["ui.workbench_theme.background_readability"]["hint"]
    assert editor_meta["network.proxy_enabled"]["kind"] == "boolean"
    assert editor_meta["network.proxy_enabled"]["label"] == "启用代理"
    assert editor_meta["network.proxy_url"]["kind"] == "url"
    assert editor_meta["network.proxy_url"]["label"] == "代理地址"
    assert "科研调研" in editor_meta["network.proxy_enabled"]["hint"]
    assert editor_meta["log.level"]["kind"] == "select"
    assert [option["value"] for option in editor_meta["log.level"]["options"]] == [
        "DEBUG",
        "INFO",
        "WARNING",
        "ERROR",
        "CRITICAL",
    ]
    assert editor_meta["log.format"]["kind"] == "text"
    assert editor_meta["log.date_format"]["kind"] == "text"
    assert editor_meta["log.file_path"]["kind"] == "path"
    assert editor_meta["log.third_party.urllib3"]["kind"] == "select"
    assert [option["value"] for option in editor_meta["log.third_party.urllib3"]["options"]] == [
        "DEBUG",
        "INFO",
        "WARNING",
        "ERROR",
        "CRITICAL",
    ]
    assert "tools.file.editable_extensions" not in editor_meta
    assert "tools.image2.default_model_ref" not in editor_meta
    assert "prompt.sections" not in editor_meta
    assert "llm.profiles.primary.model_ref" not in editor_meta
    assert "llm.profiles.primary.provider.kind" not in editor_meta
    assert "llm.profiles.primary.provider.base_url" not in editor_meta
    assert "commit_message_profile" not in payload["publicConfig"]["git"]
    assert "commit_message_model_ref" in payload["publicConfig"]["git"]
    assert "{diff}" in payload["publicConfig"]["git"]["commit_message_prompt"]
    assert editor_meta["git.commit_message_model_ref"]["kind"] == "select"
    assert editor_meta["git.commit_message_model_ref"]["label"] == "Git 提交使用的模型"
    assert "profile" not in editor_meta["git.commit_message_model_ref"]["hint"].lower()
    assert editor_meta["git.commit_message_prompt"]["kind"] == "multiline"
    assert "系统提示词模板" in editor_meta["git.commit_message_prompt"]["hint"]
    assert sections_by_id["health-diagnostics"]["title"] == "健康诊断"
    assert any(section["id"] == "overview" for section in payload["sections"])
    assert any(section["id"] == "shell" for section in payload["sections"])
    assert any(section["id"] == "shortcuts" for section in payload["sections"])


def test_user_avatar_editor_hint_describes_config_adjacent_storage():
    assert "主配置文件旁" in config_editor_schema.field_hint("user_profile.avatar_image_path", "zh")
    assert "beside the main config file" in config_editor_schema.field_hint(
        "user_profile.avatar_image_path",
        "en",
    )


def test_config_public_summary_exposes_theme_background_url(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config.setdefault("ui", {}).setdefault("workbench_theme", {})[
        "background_image_path"
    ] = "theme_backgrounds/custom-background.png"
    public_config["ui"]["workbench_theme"]["background_readability"] = "strong"
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.get("/api/config/public")

    assert response.status_code == 200
    payload = response.json()
    assert payload["themeBackgroundImagePath"] == "theme_backgrounds/custom-background.png"
    assert payload["themeBackgroundImageUrl"] == "/api/config/theme-background-image/custom-background.png"
    assert payload["themeBackgroundReadability"] == "strong"


def test_config_public_summary_defaults_to_bundled_theme_background(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config.setdefault("ui", {}).setdefault("workbench_theme", {}).pop("background_image_path", None)
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.get("/api/config/public")

    assert response.status_code == 200
    payload = response.json()
    assert payload["themeBackgroundImagePath"] == theme_background_service.DEFAULT_THEME_BACKGROUND_PATH
    assert payload["themeBackgroundImageUrl"] == "/api/config/theme-background-image/default-graphite-command-center.png"


def test_config_avatar_image_upload_stores_safe_config_adjacent_file(monkeypatch, tmp_path):
    config_path = tmp_path / "config" / "config.toml"
    monkeypatch.setattr(avatar_image_service, "CONFIG_PATH", config_path, raising=False)
    events = []
    monkeypatch.setattr(
        avatar_image_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: events.append((args, kwargs)),
    )
    png_payload = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16

    response = client.post(
        "/api/config/avatar-image",
        json={
            "filename": "my avatar.png",
            "contentType": "image/png",
            "dataBase64": base64.b64encode(png_payload).decode("ascii"),
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["path"].startswith("workspace/user_avatars/avatar-")
    assert payload["path"].endswith(".png")
    assert payload["url"].startswith("/api/config/avatar-image/avatar-")
    saved_files = list((config_path.parent / "avatars").glob("*.png"))
    assert len(saved_files) == 1
    assert saved_files[0].read_bytes() == png_payload

    image_response = client.get(payload["url"])
    assert image_response.status_code == 200
    assert image_response.headers["content-type"].startswith("image/png")
    assert image_response.content == png_payload
    uploaded_event = next(item for item in events if item[0][2] == "config.avatar_image.uploaded")
    assert uploaded_event[1]["fields"]["storageScope"] == "config_adjacent"


def test_config_avatar_image_resolver_keeps_legacy_workspace_file_readable(monkeypatch, tmp_path):
    config_path = tmp_path / "config" / "config.toml"
    legacy_dir = tmp_path / "legacy-user-avatars"
    legacy_dir.mkdir(parents=True)
    legacy_file = legacy_dir / "avatar-legacy.png"
    legacy_file.write_bytes(b"\x89PNG\r\n\x1a\nlegacy")
    monkeypatch.setattr(avatar_image_service, "CONFIG_PATH", config_path, raising=False)
    monkeypatch.setattr(avatar_image_service, "_legacy_user_avatar_dir", lambda: legacy_dir)

    assert avatar_image_service.resolve_user_avatar_file("avatar-legacy.png") == legacy_file


def test_config_avatar_upload_never_overwrites_legacy_collision(monkeypatch, tmp_path):
    config_path = tmp_path / "config" / "config.toml"
    legacy_dir = tmp_path / "legacy-user-avatars"
    legacy_dir.mkdir(parents=True)
    output_name = "avatar-123-deadbeef-custom.png"
    legacy_file = legacy_dir / output_name
    legacy_file.write_bytes(b"\x89PNG\r\n\x1a\nlegacy")
    monkeypatch.setattr(avatar_image_service, "CONFIG_PATH", config_path, raising=False)
    monkeypatch.setattr(avatar_image_service, "_legacy_user_avatar_dir", lambda: legacy_dir)
    monkeypatch.setattr(avatar_image_service.time, "time", lambda: 123)
    monkeypatch.setattr(avatar_image_service.secrets, "token_hex", lambda _size: "deadbeef")

    uploaded = avatar_image_service.store_user_avatar_image(
        filename="custom.png",
        content_type="image/png",
        data_base64="iVBORw0KGgphdmF0YXI=",
    )

    custom_file = config_path.parent / "avatars" / output_name
    assert uploaded["path"] == f"workspace/user_avatars/{output_name}"
    assert custom_file.read_bytes() == b"\x89PNG\r\n\x1a\navatar"
    assert legacy_file.read_bytes() == b"\x89PNG\r\n\x1a\nlegacy"


def test_config_avatar_image_upload_rejects_disguised_image(monkeypatch, tmp_path):
    config_path = tmp_path / "config" / "config.toml"
    monkeypatch.setattr(avatar_image_service, "CONFIG_PATH", config_path, raising=False)

    response = client.post(
        "/api/config/avatar-image",
        json={
            "filename": "not-image.png",
            "contentType": "image/png",
            "dataBase64": base64.b64encode(b"not a png").decode("ascii"),
        },
    )

    assert response.status_code == 422
    assert not (config_path.parent / "avatars").exists()


def test_config_avatar_image_upload_rejects_oversized_image(monkeypatch, tmp_path):
    config_path = tmp_path / "config" / "config.toml"
    monkeypatch.setattr(avatar_image_service, "CONFIG_PATH", config_path, raising=False)
    monkeypatch.setattr(avatar_image_service, "MAX_USER_AVATAR_IMAGE_BYTES", 8)

    response = client.post(
        "/api/config/avatar-image",
        json={
            "filename": "avatar.png",
            "contentType": "image/png",
            "dataBase64": base64.b64encode(b"\x89PNG\r\n\x1a\nextra").decode("ascii"),
        },
    )

    assert response.status_code == 422
    assert not (config_path.parent / "avatars").exists()


def test_config_theme_background_image_upload_stores_external_config_resource(monkeypatch, tmp_path):
    monkeypatch.setattr(theme_background_service, "CONFIG_PATH", tmp_path / "config.toml")
    png_payload = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16

    response = client.post(
        "/api/config/theme-background-image",
        json={
            "filename": "my background.png",
            "contentType": "image/png",
            "dataBase64": base64.b64encode(png_payload).decode("ascii"),
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["path"].startswith("theme_backgrounds/background-")
    assert payload["path"].endswith(".png")
    assert payload["url"].startswith("/api/config/theme-background-image/background-")
    saved_files = list((tmp_path / "theme_backgrounds").glob("*.png"))
    assert len(saved_files) == 1
    assert saved_files[0].read_bytes() == png_payload

    image_response = client.get(payload["url"])
    assert image_response.status_code == 200
    assert image_response.headers["content-type"].startswith("image/png")
    assert image_response.content == png_payload


def test_config_theme_background_image_upload_rejects_disguised_image(monkeypatch, tmp_path):
    monkeypatch.setattr(theme_background_service, "CONFIG_PATH", tmp_path / "config.toml")

    response = client.post(
        "/api/config/theme-background-image",
        json={
            "filename": "not-image.png",
            "contentType": "image/png",
            "dataBase64": base64.b64encode(b"not a png").decode("ascii"),
        },
    )

    assert response.status_code == 422
    assert not (tmp_path / "theme_backgrounds").exists()


def test_config_theme_background_image_route_serves_bundled_default(monkeypatch, tmp_path):
    monkeypatch.setattr(theme_background_service, "CONFIG_PATH", tmp_path / "config.toml")

    response = client.get(
        f"/api/config/theme-background-image/{theme_background_service.DEFAULT_THEME_BACKGROUND_FILENAME}"
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/png")
    assert response.content == (
        theme_background_service.BUNDLED_THEME_BACKGROUND_DIR
        / theme_background_service.DEFAULT_THEME_BACKGROUND_FILENAME
    ).read_bytes()


def test_health_diagnostics_endpoint_returns_log_helpers(tmp_path, monkeypatch):
    _seed_chat_state(tmp_path, task_status="done")
    runtime_log = tmp_path / "logs" / "agent_realtime.log"
    runtime_log.parent.mkdir(parents=True, exist_ok=True)
    runtime_log.write_text("runtime line\n", encoding="utf-8")
    conversation_log = tmp_path / "log_info" / "conversation_debug.jsonl"
    conversation_log.parent.mkdir(parents=True, exist_ok=True)
    conversation_log.write_text('{"type":"external_request"}\n', encoding="utf-8")

    _seed_runtime_scene_bundle(tmp_path, scene_id="scene-health", status="failed")
    monkeypatch.setattr(log_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    session_service._invalidate_session_list_cache()

    response = client.get("/api/diagnostics/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "blocked"
    session_helpers = {item["id"]: item for item in payload["sessionHelpers"]}
    assert session_helpers["chat_sessions"]["sessionCount"] >= 1
    assert session_helpers["chat_sessions"]["activeSessionId"] == "session-live"
    assert session_helpers["chat_sessions"]["route"] == "/chat?session=session-live"
    assert session_helpers["chat_sessions"]["protected"] is True
    helpers = {item["id"]: item for item in payload["logHelpers"]}
    assert set(helpers) == {
        "runtime_scenes",
        "launcher_runtime",
        "runtime_logs",
        "workspace_logs",
        "conversation_logs",
    }
    assert helpers["runtime_scenes"]["route"] == "/logs?root=runtime_scenes"
    assert helpers["runtime_scenes"]["resetItemId"] == "stopped_runtime_scenes"
    assert helpers["runtime_scenes"]["protected"] is True
    assert helpers["runtime_logs"]["route"] == "/logs?root=runtime_logs"
    assert helpers["conversation_logs"]["resetItemId"] == "conversation_logs"
    assert helpers["workspace_logs"]["status"] == "warning"
    assert payload["findings"][0]["id"] == "runtime_scene_failed"
    assert payload["findings"][0]["severity"] == "blocked"
    assert payload["findings"][0]["route"] == "/logs?root=runtime_scenes"
    assert helpers["runtime_scenes"]["primaryFindingId"] == "runtime_scene_failed"
    assert any(item["source"] == "reset" and item["protected"] is True for item in payload["findings"])
    assert payload["quickActions"][0]["findingId"] == "runtime_scene_failed"
    assert any(item["resetItemId"] == "stopped_runtime_scenes" for item in payload["quickActions"])


def test_health_diagnostics_failed_finding_routes_to_failed_session(tmp_path, monkeypatch):
    runtime_log = tmp_path / "logs" / "agent_realtime.log"
    runtime_log.parent.mkdir(parents=True, exist_ok=True)
    runtime_log.write_text("runtime line\n", encoding="utf-8")
    monkeypatch.setattr(log_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        diagnostics_service,
        "list_sessions",
        lambda *, repair_collisions: [
            {
                "id": "session-live",
                "title": "活跃会话",
                "status": "ready",
                "currentPhase": "ready",
                "activeSessionId": "session-live",
                "updatedAt": "2026-05-18T12:00:00",
            },
            {
                "id": "session-broken",
                "title": "失败会话",
                "status": "failed",
                "currentPhase": "failed",
                "activeSessionId": "",
                "updatedAt": "2026-05-18T11:00:00",
            },
        ],
    )

    response = client.get("/api/diagnostics/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "blocked"
    session_helpers = {item["id"]: item for item in payload["sessionHelpers"]}
    assert session_helpers["chat_sessions"]["sessionCount"] == 2
    assert session_helpers["chat_sessions"]["failedCount"] == 1
    assert session_helpers["chat_sessions"]["failedSessionId"] == "session-broken"
    assert session_helpers["chat_sessions"]["activeSessionId"] == "session-live"
    assert session_helpers["chat_sessions"]["route"] == "/chat?session=session-live"
    failed_finding = next(item for item in payload["findings"] if item["id"] == "session_failed")
    assert failed_finding["severity"] == "blocked"
    assert failed_finding["route"] == "/chat?session=session-broken"
    assert any(
        item["label"] == "失败会话" and item["value"] == "session-broken"
        for item in failed_finding["evidence"]
    )
    assert payload["quickActions"][0]["route"] == "/chat?session=session-broken"


def test_config_workspace_surfaces_llm_security_diagnostics_without_blocking_read(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config["llm"] = {
        "schema_version": 1,
        "model_library": {},
        "profiles": {
            "primary": {
                "provider": {
                    "kind": "openai",
                    "api_key_env": "OPENAI_API_KEY",
                    "base_url": "file:///C:/Windows/win.ini",
                    "compat_mode": "openai",
                    "requires_api_key": True,
                    "context_window": 100000,
                },
                "model": "gpt-5.5",
            }
        },
    }

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.get("/api/config/workspace")

    assert response.status_code == 200
    payload = response.json()
    assert payload["blockingCount"] >= 1
    assert any("LLM security guard" in item for item in payload["diagnosis"]["blocking_issues"])


def test_config_workspace_draft_delete_model_rejects_primary_profile_model(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config["llm"]["profiles"]["primary"] = {
        "model_ref": "relay_gpt_5_6_luna",
        "overrides": {},
    }
    scene_events = []

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(
        config_service,
        "_record_config_scene_event",
        lambda phase, event_code, **kwargs: scene_events.append((phase, event_code, kwargs)),
    )

    response = client.post(
        "/api/config/draft/delete-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelId": "relay_gpt_5_6_luna",
        },
    )

    assert response.status_code == 422
    assert "primary" in response.json()["detail"]
    assert scene_events[-1][1] == "config.llm_model.delete_rejected"
    assert scene_events[-1][2]["fields"]["reason"] == "primary_profile_ref"


def test_config_workspace_draft_delete_model_rejects_git_commit_model(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config.setdefault("git", {})["commit_message_model_ref"] = "relay_gpt_5_6_luna"
    scene_events = []

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(
        config_service,
        "_record_config_scene_event",
        lambda phase, event_code, **kwargs: scene_events.append((phase, event_code, kwargs)),
    )

    response = client.post(
        "/api/config/draft/delete-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelId": "relay_gpt_5_6_luna",
        },
    )

    assert response.status_code == 422
    assert "Git commit" in response.json()["detail"]
    assert scene_events[-1][1] == "config.llm_model.delete_rejected"
    assert scene_events[-1][2]["fields"]["reason"] == "git_commit_model_ref"


def test_config_workspace_apply_allows_deleted_non_primary_profile_model(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    _ensure_preset_model(public_config, "deepseek_v4_pro")
    public_config["llm"]["profiles"]["primary"] = {
        "model_ref": "deepseek_v4_pro",
        "overrides": {},
    }
    public_config.setdefault("git", {})["commit_message_model_ref"] = "deepseek_v4_pro"
    public_config["llm"]["profiles"]["mental_model"] = {
        "model_ref": "relay_gpt_5_6_luna",
        "overrides": {},
    }

    saved_configs = []
    scene_events = []
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(config_service, "save_public_config", lambda payload: saved_configs.append(copy.deepcopy(payload)))
    monkeypatch.setattr(config_service, "reload_config", lambda path: config_service.build_effective_config(saved_configs[-1]))
    monkeypatch.setattr(
        config_service,
        "_record_config_scene_event",
        lambda phase, event_code, **kwargs: scene_events.append((phase, event_code, kwargs)),
    )

    delete_response = client.post(
        "/api/config/draft/delete-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelId": "relay_gpt_5_6_luna",
        },
    )

    assert delete_response.status_code == 200, delete_response.json()
    draft_payload = delete_response.json()
    assert draft_payload["publicConfig"]["llm"]["profiles"]["mental_model"]["model_ref"] == UNCONFIGURED_MODEL_REF

    apply_response = client.put(
        "/api/config/apply",
        json={
            "publicConfig": draft_payload["publicConfig"],
            "draftMeta": draft_payload["draftMeta"],
            "baseHash": public_config_hash(public_config),
        },
    )

    assert apply_response.status_code == 200, apply_response.json()
    assert saved_configs
    assert "relay_gpt_5_6_luna" not in saved_configs[-1]["llm"]["model_library"]
    assert any(event_code == "config.llm_profiles.optional_missing_allowed" for _, event_code, _ in scene_events)


def test_config_open_environment_opens_system_ui_without_returning_keys(monkeypatch):
    launched_commands = []
    focused_windows = []

    def fake_run(command, **kwargs):
        launched_commands.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(config_service.os, "name", "nt")
    monkeypatch.setattr(config_service.subprocess, "run", fake_run)
    monkeypatch.setattr(config_service, "_focus_environment_variables_window", lambda: focused_windows.append("focused") or True)
    monkeypatch.setenv("VIBELUTION_SECRET_TEST_KEY", "should-not-leak")

    response = client.post("/api/config/open-environment", json={})

    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["opened"] is True
    assert payload["method"] == "interactive-scheduled-task"
    assert payload["focused"] is True
    assert payload["cleanup_ok"] is True
    assert payload["cleanup_error"] is None
    assert launched_commands
    assert focused_windows == ["focused"]
    assert [command[0][1] for command in launched_commands] == ["/Delete", "/Create", "/Run", "/Delete"]
    create_command = launched_commands[1][0]
    assert "/IT" in create_command
    assert "rundll32.exe sysdm.cpl,EditEnvironmentVariables" in create_command
    assert "should-not-leak" not in response.text
    assert "VIBELUTION_SECRET_TEST_KEY" not in response.text


def test_config_open_environment_reports_cleanup_failure(monkeypatch):
    launched_commands = []

    def fake_run(command, **kwargs):
        launched_commands.append(command)
        if command[1] == "/Delete" and len(launched_commands) == 4:
            return SimpleNamespace(returncode=1, stdout="", stderr="delete denied")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(config_service.os, "name", "nt")
    monkeypatch.setattr(config_service.subprocess, "run", fake_run)
    monkeypatch.setattr(config_service, "_focus_environment_variables_window", lambda: True)

    response = client.post("/api/config/open-environment", json={})

    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["opened"] is True
    assert payload["cleanup_ok"] is False
    assert payload["cleanup_error"] == "delete denied"


def test_config_open_environment_reports_unsupported_platform(monkeypatch):
    monkeypatch.setattr(config_service.os, "name", "posix")

    response = client.post("/api/config/open-environment", json={})

    assert response.status_code == 422
    assert "Windows" in response.json()["detail"]


def test_config_open_environment_reports_launch_failure(monkeypatch):
    def fake_run(command, **kwargs):
        if command[1] == "/Create":
            return SimpleNamespace(returncode=1, stdout="", stderr="blocked")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(config_service.os, "name", "nt")
    monkeypatch.setattr(config_service.subprocess, "run", fake_run)

    response = client.post("/api/config/open-environment", json={})

    assert response.status_code == 422
    assert "无法打开系统环境变量窗口" in response.json()["detail"]


def test_config_open_environment_focuses_detected_window(monkeypatch):
    focused_handles = []

    monkeypatch.setattr(config_service.os, "name", "nt")
    monkeypatch.setattr(config_service, "_find_environment_variables_window", lambda: 12345)
    monkeypatch.setattr(config_service, "_focus_window", lambda hwnd: focused_handles.append(hwnd) or True)

    assert config_service._focus_environment_variables_window(timeout_seconds=0.01) is True
    assert focused_handles == [12345]


def test_config_open_environment_promotes_window_when_foreground_is_blocked(monkeypatch):
    calls = []

    class FakeUser32:
        def GetForegroundWindow(self):
            return 0

        def GetWindowThreadProcessId(self, hwnd, process_id):
            return 222 if hwnd == 12345 else 0

        def AttachThreadInput(self, current_thread, target_thread, attach):
            calls.append(("AttachThreadInput", current_thread, target_thread, attach))
            return True

        def ShowWindow(self, hwnd, mode):
            calls.append(("ShowWindow", hwnd, mode))
            return True

        def BringWindowToTop(self, hwnd):
            calls.append(("BringWindowToTop", hwnd))
            return True

        def SetActiveWindow(self, hwnd):
            calls.append(("SetActiveWindow", hwnd))
            return hwnd

        def SetFocus(self, hwnd):
            calls.append(("SetFocus", hwnd))
            return hwnd

        def SetForegroundWindow(self, hwnd):
            calls.append(("SetForegroundWindow", hwnd))
            return False

        def SwitchToThisWindow(self, hwnd, alt_tab):
            calls.append(("SwitchToThisWindow", hwnd, alt_tab))
            return None

        def SetWindowPos(self, hwnd, insert_after, x, y, cx, cy, flags):
            calls.append(("SetWindowPos", hwnd, insert_after, flags))
            return True

    class FakeKernel32:
        def GetCurrentThreadId(self):
            return 111

    monkeypatch.setattr(
        config_service.ctypes,
        "windll",
        SimpleNamespace(user32=FakeUser32(), kernel32=FakeKernel32()),
        raising=False,
    )

    assert config_service._focus_window(12345) is False
    assert ("AttachThreadInput", 111, 222, True) in calls
    assert ("AttachThreadInput", 111, 222, False) in calls
    assert ("SetWindowPos", 12345, config_service._HWND_TOPMOST, config_service._SWP_NOMOVE | config_service._SWP_NOSIZE | config_service._SWP_SHOWWINDOW) in calls
    assert ("SetWindowPos", 12345, config_service._HWND_NOTOPMOST, config_service._SWP_NOMOVE | config_service._SWP_NOSIZE | config_service._SWP_SHOWWINDOW) in calls


def test_config_workspace_test_llm_uses_pending_draft_key(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    _ensure_preset_model(public_config, "deepseek_v4_pro")
    deepseek_env = public_config["llm"]["model_library"]["deepseek_v4_pro"]["api_key_env"]
    public_config["llm"]["profiles"]["subagent_explorer"] = {
        "model_ref": "deepseek_v4_pro",
        "overrides": {},
    }
    monkeypatch.delenv("VIBELUTION_LLM_DEEPSEEK_V4_PRO_API_KEY", raising=False)
    monkeypatch.delenv(deepseek_env, raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("VIBELUTION_LLM_MODEL_RELAY_GPT_5_6_LUNA_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    def fake_runtime_probe(provider, profile, api_key=None):
        assert api_key == "draft-secret"
        return {"ok": True, "message": "ok", "runtime_route": f"{profile.transport}:{profile.model}"}

    monkeypatch.setattr("config.public_config._probe_llm_runtime", fake_runtime_probe)

    draft_response = client.post(
        "/api/config/draft/update-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelId": "deepseek_v4_pro",
            "provider": public_config["llm"]["model_library"]["deepseek_v4_pro"]["provider"],
            "model": "deepseek-v4-pro",
            "label": "DeepSeek V4 Pro",
            "details": public_config["llm"]["model_library"]["deepseek_v4_pro"],
            "apiKeyEnv": deepseek_env,
            "apiKey": "draft-secret",
        },
    )

    assert draft_response.status_code == 200
    draft_payload = draft_response.json()
    pending_token = draft_payload["draftMeta"]["pending_api_keys"][deepseek_env]
    assert pending_token != "draft-secret"
    assert pending_token.startswith("pending-secret:")

    response = client.post(
        "/api/config/test-llm",
        json={
            "publicConfig": draft_payload["publicConfig"],
            "draftMeta": draft_payload["draftMeta"],
            "profileId": "subagent_explorer",
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["ok"] is True
    assert payload["model_id"] == "deepseek_v4_pro"
    assert payload["api_key_source"] == f"pending-env:{deepseek_env}"
    assert payload["config_scope"] == "draft"
    assert payload["requires_api_key"] is True
    assert payload["transport"] == "chat_completions"
    assert payload["contract"] == "reasoning_chat"


def test_config_workspace_test_llm_can_target_model_library_model(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    _ensure_preset_model(public_config, "deepseek_v4_pro")
    deepseek_env = public_config["llm"]["model_library"]["deepseek_v4_pro"]["api_key_env"]
    monkeypatch.delenv("VIBELUTION_LLM_DEEPSEEK_V4_PRO_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setenv(deepseek_env, "model-secret")
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    calls = []

    def fake_runtime_probe(provider, profile, api_key=None):
        calls.append((provider.kind, profile.profile_id, profile.model, api_key))
        return {"ok": True, "message": "ok", "runtime_route": f"{profile.transport}:{profile.model}"}

    monkeypatch.setattr("config.public_config._probe_llm_runtime", fake_runtime_probe)

    response = client.post(
        "/api/config/test-llm",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "modelId": "deepseek_v4_pro",
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["ok"] is True
    assert payload["model_id"] == "deepseek_v4_pro"
    assert payload["provider_kind"] == "deepseek"
    assert payload["api_key_source"] == f"model-env:{deepseek_env}"
    assert calls == [("deepseek", "__capability_probe_deepseek_v4_pro", "deepseek-v4-pro", "model-secret")]


def test_config_workspace_test_llm_can_target_schema_v2_canonical_model_ref(monkeypatch):
    public_config = {
        "llm": {
            "schema_version": 2,
            "providers": {
                "relay_a": {
                    "label": "Relay A",
                    "service_class": "relay",
                    "vendor": "multi_model",
                    "driver": "openai",
                    "base_url": "https://relay-a.example/v1",
                    "auth_kind": "api_key",
                    "credential_ref": "env:VIBELUTION_LLM_PROVIDER_RELAY_A_API_KEY",
                    "requires_credential": True,
                    "protocols": {"default": "responses", "allowed": ["responses"]},
                    "discovery": {"mode": "manual", "adapter": "openai_compatible", "cache_ttl_seconds": 0},
                    "models": {
                        "gpt-a": {
                            "upstream_id": "gpt-a",
                            "label": "GPT A",
                            "enabled": True,
                            "wire_protocol": "responses",
                            "interaction_contract": "tool_chat",
                            "defaults": {
                                "temperature": 0.3,
                                "max_output_tokens": 32,
                                "timeout": 20,
                                "connect_timeout": 5,
                                "streaming": False,
                                "tool_calling_mode": "auto",
                            },
                        }
                    },
                }
            },
            "profiles": {"primary": {"model_ref": "relay_a/gpt-a", "overrides": {}}},
            "model_aliases": {},
        }
    }
    monkeypatch.setenv("VIBELUTION_LLM_PROVIDER_RELAY_A_API_KEY", "relay-secret")
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    calls = []
    probe_results = iter(
        [
            {"ok": False, "message": "Service temporarily unavailable"},
            {"ok": True, "message": "ok"},
        ]
    )

    def fake_runtime_probe(provider, profile, api_key=None):
        calls.append((provider.provider_id, profile.profile_id, profile.model, profile.transport, api_key))
        return next(probe_results)

    saved_catalogs = []
    monkeypatch.setattr("config.public_config._probe_llm_runtime", fake_runtime_probe)
    monkeypatch.setattr(config_service, "load_model_catalog_state", lambda: {"schemaVersion": 2, "providers": {}, "metadata": {}})
    monkeypatch.setattr(config_service, "save_model_catalog_state", lambda state: saved_catalogs.append(copy.deepcopy(state)))

    response = client.post(
        "/api/config/test-llm",
        json={"publicConfig": public_config, "draftMeta": {}, "modelId": "relay_a/gpt-a"},
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is False
    assert payload["model_id"] == "relay_a/gpt-a"
    assert payload["provider_id"] == "relay_a"
    assert payload["verification_status"] == "failed"
    assert payload["verification_error_type"] == "service_unavailable"
    assert saved_catalogs[-1]["providers"]["relay_a"]["models"]["gpt-a"]["verification"]["status"] == "failed"
    assert saved_catalogs[-1]["providers"]["relay_a"]["models"]["gpt-a"]["verification"][
        "providerFingerprint"
    ] == provider_discovery_fingerprint(public_config["llm"]["providers"]["relay_a"])

    second_response = client.post(
        "/api/config/test-llm",
        json={"publicConfig": public_config, "draftMeta": {}, "modelId": "relay_a/gpt-a"},
    )
    assert second_response.status_code == 200, second_response.text
    assert second_response.json()["verification_status"] == "verified"
    assert saved_catalogs[-1]["providers"]["relay_a"]["models"]["gpt-a"]["verification"]["status"] == "verified"
    assert calls == [
        ("relay_a", "__capability_probe_relay_a_gpt_a", "gpt-a", "responses", "relay-secret"),
        ("relay_a", "__capability_probe_relay_a_gpt_a", "gpt-a", "responses", "relay-secret"),
    ]


def test_model_option_capability_probe_preserves_schema_v2_responses_route(monkeypatch):
    public_config = {
        "llm": {
            "schema_version": 2,
            "providers": {
                "relay_a": {
                    "label": "Relay A",
                    "service_class": "relay",
                    "vendor": "multi_model",
                    "driver": "openai",
                    "base_url": "https://relay-a.example/v1",
                    "auth_kind": "api_key",
                    "credential_ref": "env:VIBELUTION_LLM_PROVIDER_RELAY_A_API_KEY",
                    "requires_credential": True,
                    "protocols": {"default": "responses", "allowed": ["responses"]},
                    "discovery": {"mode": "manual", "adapter": "openai_compatible", "cache_ttl_seconds": 0},
                    "models": {
                        "gpt-a": {
                            "upstream_id": "gpt-a",
                            "label": "GPT A",
                            "enabled": True,
                            "wire_protocol": "responses",
                            "interaction_contract": "tool_chat",
                            "defaults": {
                                "temperature": 0.3,
                                "max_output_tokens": 32,
                                "timeout": 20,
                                "connect_timeout": 5,
                                "streaming": False,
                                "tool_calling_mode": "auto",
                            },
                        }
                    },
                }
            },
            "profiles": {"primary": {"model_ref": "relay_a/gpt-a", "overrides": {}}},
            "model_aliases": {},
        }
    }
    monkeypatch.setenv("VIBELUTION_LLM_PROVIDER_RELAY_A_API_KEY", "relay-secret")

    target = config_service._model_option_test_target(
        public_config,
        {
            "model_id": "relay_a/gpt-a",
            "model": "gpt-a",
            "provider": {"kind": "openai"},
            "details": {},
        },
    )

    assert target["profile"].transport == "responses"
    assert target["profile"].contract == "tool_chat"
    assert target["provider"].provider_id == "relay_a"
    assert target["api_key"] == "relay-secret"


def _credential_ref_probe_provider() -> ProviderConfig:
    # Mirrors the reported opencode_go shape: credential_ref present, no kind
    # (defaults to "openai"), so kind-based vendor env must not win the probe.
    return ProviderConfig.model_validate(
        {
            "provider_id": "opencode_probe",
            "label": "OpenCode Probe",
            "service_class": "relay",
            "vendor": "multi_model",
            "driver": "openai",
            "base_url": "https://opencode.example/v1",
            "auth_kind": "api_key",
            "credential_ref": "env:VIBELUTION_LLM_TEST_OPENCODE_KEY",
            "requires_credential": True,
        }
    )


def _isolate_probe_env(monkeypatch) -> None:
    # Hermetic resolution: keep the HKCU fallback out so a real operator key
    # (e.g. an actual OPENAI_API_KEY in the registry) can never leak into an
    # assertion or outrank the fake process-env values under test.
    monkeypatch.delenv("VIBELUTION_ENABLE_USER_ENV_FALLBACK", raising=False)
    monkeypatch.setattr("config.models._read_windows_user_env_var", lambda name: None)


def test_resolve_model_option_api_key_prefers_provider_credential_ref(monkeypatch):
    _isolate_probe_env(monkeypatch)
    provider = _credential_ref_probe_provider()
    profile = LLMProfile(profile_id="__probe", provider_id=provider.provider_id, model="kimi-k2")
    monkeypatch.setenv("VIBELUTION_LLM_TEST_OPENCODE_KEY", "opencode-fake-key")
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-openai-fake-key")

    api_key, api_key_source = config_service._resolve_model_option_api_key(provider, profile, None)

    assert api_key == "opencode-fake-key"
    assert api_key_source == "credential-ref:env:VIBELUTION_LLM_TEST_OPENCODE_KEY"


def test_resolve_model_option_api_key_falls_back_when_credential_ref_unresolved(monkeypatch):
    _isolate_probe_env(monkeypatch)
    provider = _credential_ref_probe_provider()
    profile = LLMProfile(profile_id="__probe", provider_id=provider.provider_id, model="kimi-k2")
    monkeypatch.delenv("VIBELUTION_LLM_TEST_OPENCODE_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "openai-fallback-fake-key")

    api_key, api_key_source = config_service._resolve_model_option_api_key(provider, profile, None)

    assert api_key == "openai-fallback-fake-key"
    assert api_key_source == "provider-env:OPENAI_API_KEY"


def test_resolve_model_option_api_key_pending_draft_beats_credential_ref(monkeypatch):
    _isolate_probe_env(monkeypatch)
    provider = _credential_ref_probe_provider()
    profile = LLMProfile(profile_id="__probe", provider_id=provider.provider_id, model="kimi-k2")
    monkeypatch.setenv("VIBELUTION_LLM_TEST_OPENCODE_KEY", "persisted-fake-key")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    draft_meta = config_service._with_pending_api_key({}, "VIBELUTION_LLM_TEST_OPENCODE_KEY", "draft-fake-key")

    api_key, api_key_source = config_service._resolve_model_option_api_key(provider, profile, draft_meta)

    assert api_key == "draft-fake-key"
    assert api_key_source == "pending-env:VIBELUTION_LLM_TEST_OPENCODE_KEY"


def test_decorate_model_options_reports_credential_ref_state(monkeypatch):
    _isolate_probe_env(monkeypatch)
    public_config = {
        "llm": {
            "schema_version": 2,
            "providers": {
                "opencode_go": {
                    "label": "OpenCode",
                    "service_class": "relay",
                    "vendor": "multi_model",
                    "driver": "openai",
                    "base_url": "https://opencode.example/v1",
                    "auth_kind": "api_key",
                    "credential_ref": "env:VIBELUTION_LLM_TEST_OPENCODE_KEY",
                    "requires_credential": True,
                    "protocols": {"default": "responses", "allowed": ["responses"]},
                    "discovery": {"mode": "manual", "adapter": "openai_compatible", "cache_ttl_seconds": 0},
                    "models": {
                        "kimi-k2": {
                            "upstream_id": "kimi-k2",
                            "label": "Kimi",
                            "enabled": True,
                        }
                    },
                }
            },
            "profiles": {"primary": {"model_ref": "opencode_go/kimi-k2", "overrides": {}}},
            "model_aliases": {},
        }
    }
    monkeypatch.setenv("VIBELUTION_LLM_TEST_OPENCODE_KEY", "opencode-fake-key")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    options = config_service._decorate_model_options(public_config, None)
    option = next(item for item in options if item.get("model_id") == "opencode_go/kimi-k2")

    assert option["api_key_configured"] is True
    assert option["api_key_state"] == "configured"
    assert option["api_key_source"] == "credential-ref:env:VIBELUTION_LLM_TEST_OPENCODE_KEY"


def test_image_capability_runtime_view_does_not_add_legacy_library_to_schema_v2():
    public_config = {
        "llm": {
            "schema_version": 2,
            "providers": {},
            "profiles": {},
            "model_aliases": {},
        }
    }

    config_service._apply_image_input_capability_details_to_runtime_view(
        public_config,
        "relay_a/gpt-a",
        {
            "supports_image_input": True,
            "capability_status": "supported",
            "capability_source": "runtime_probe",
            "capability_checked_at": "2026-07-18T00:00:00Z",
        },
    )

    assert "model_library" not in public_config["llm"]


def test_config_workspace_reasoning_probe_verifies_observed_schema_v2_model(monkeypatch):
    public_config = {
        "llm": {
            "schema_version": 2,
            "providers": {
                "relay_a": {
                    "label": "Relay A",
                    "service_class": "relay",
                    "vendor": "multi_model",
                    "driver": "openai",
                    "base_url": "https://relay-a.example/v1",
                    "auth_kind": "api_key",
                    "credential_ref": "env:VIBELUTION_LLM_PROVIDER_RELAY_A_API_KEY",
                    "requires_credential": True,
                    "protocols": {"default": "responses", "allowed": ["responses"]},
                    "discovery": {"mode": "manual", "adapter": "openai_compatible", "cache_ttl_seconds": 0},
                    "models": {
                        "gpt-stable": {
                            "upstream_id": "gpt-stable",
                            "label": "GPT Stable",
                            "enabled": True,
                            "wire_protocol": "responses",
                            "interaction_contract": "tool_chat",
                            "defaults": {},
                        }
                    },
                }
            },
            "profiles": {"primary": {"model_ref": "relay_a/gpt-stable", "overrides": {}}},
            "model_aliases": {},
        }
    }
    catalog = {
        "schemaVersion": 2,
        "providers": {
            "relay_a": {
                "providerFingerprint": provider_discovery_fingerprint(public_config["llm"]["providers"]["relay_a"]),
                "status": "reachable",
                "catalogStale": False,
                "lastAttemptAt": "2026-07-13T08:00:00Z",
                "lastSuccessAt": "2026-07-13T08:00:00Z",
                "lastErrorType": "",
                "models": {
                    "gpt-a": {
                        "upstreamId": "gpt-a",
                        "label": "GPT A",
                        "availability": "observed",
                        "capabilities": {},
                    }
                },
                "warnings": [],
            }
        },
        "metadata": {},
    }
    monkeypatch.setenv("VIBELUTION_LLM_PROVIDER_RELAY_A_API_KEY", "relay-secret")
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(config_service, "load_model_catalog_state", lambda: copy.deepcopy(catalog))
    saved_catalogs = []
    monkeypatch.setattr(config_service, "save_model_catalog_state", lambda state: saved_catalogs.append(copy.deepcopy(state)))
    calls = []

    def fake_runtime_probe(provider, profile, api_key=None):
        calls.append((profile.model, profile.reasoning_effort, profile.reasoning_effort_adapter, api_key))
        return {"ok": True, "message": "ok"}

    monkeypatch.setattr("config.public_config._probe_llm_runtime", fake_runtime_probe)

    response = client.post(
        "/api/config/test-llm",
        json={"modelId": "relay_a/gpt-a", "capability": "reasoning_effort"},
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    assert payload["capability"] == "reasoning_effort"
    assert payload["reasoning_effort_values"] == ["low", "high"]
    assert payload["default_reasoning_effort"] == "high"
    assert payload["reasoning_contract_persisted"] is True
    assert calls == [
        ("gpt-a", "low", "reasoning_object", "relay-secret"),
        ("gpt-a", "high", "reasoning_object", "relay-secret"),
    ]
    contract = saved_catalogs[-1]["providers"]["relay_a"]["models"]["gpt-a"]["reasoningContract"]
    assert contract["verificationStatus"] == "verified"
    assert contract["effortValues"] == ["low", "high"]
    assert contract["default"] == "high"
    assert contract["adapter"] == "reasoning_object"
    summary = config_service.summarize_model_catalog(
        saved_catalogs[-1],
        public_config=public_config,
    )
    projected = summary["providers"]["relay_a"]["models"]["gpt-a"]
    assert projected["reasoningVerificationStatus"] == "verified"
    assert projected["reasoningEffortValues"] == ["low", "high"]
    assert projected["defaultReasoningEffort"] == "high"


def test_model_verification_classifies_missing_credentials_separately() -> None:
    verification = config_service._model_verification_summary(
        {"ok": False, "message": "missing API key for provider `relay_a`"}
    )
    assert verification["status"] == "failed"
    assert verification["error_type"] == "missing_credential"
    assert verification["http_status"] is None


def test_model_verification_classifies_missing_upstream_model() -> None:
    verification = config_service._model_verification_summary(
        {"ok": False, "message": "NotFoundError: File Not Found"}
    )
    assert verification["error_type"] == "not_found"


def test_config_workspace_test_llm_ignores_forged_pending_draft_key(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    _ensure_preset_model(public_config, "deepseek_v4_pro")
    deepseek_env = public_config["llm"]["model_library"]["deepseek_v4_pro"]["api_key_env"]
    config_service._PENDING_API_KEY_SECRETS.clear()
    config_service._PENDING_CLEAR_ENVS.clear()
    llm_config = public_config.get("llm", {})
    for provider in (llm_config.get("providers") or {}).values():
        if isinstance(provider, dict):
            provider["api_key"] = ""
    for model in (llm_config.get("model_library") or {}).values():
        if not isinstance(model, dict):
            continue
        model["api_key"] = ""
        provider = model.get("provider")
        if isinstance(provider, dict):
            provider["api_key"] = ""
    public_config["llm"]["profiles"]["subagent_explorer"] = {
        "model_ref": "deepseek_v4_pro",
        "overrides": {},
    }
    monkeypatch.delenv("VIBELUTION_LLM_DEEPSEEK_V4_PRO_API_KEY", raising=False)
    monkeypatch.delenv(deepseek_env, raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("VIBELUTION_LLM_MODEL_RELAY_GPT_5_6_LUNA_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(config_service, "_read_env_var", lambda _name: "")
    monkeypatch.setattr(public_config_module, "_read_env_var", lambda _name: "")
    monkeypatch.setattr(config_models, "_read_env_var", lambda _name: "")

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    def fake_runtime_probe(provider, profile, api_key=None):
        assert api_key is None
        return {"ok": False, "message": "missing"}

    monkeypatch.setattr("config.public_config._probe_llm_runtime", fake_runtime_probe)

    response = client.post(
        "/api/config/test-llm",
        json={
            "publicConfig": public_config,
            "draftMeta": {
                "pending_api_keys": {"VIBELUTION_LLM_DEEPSEEK_V4_PRO_API_KEY": "forged-secret"},
                "pending_cleared_api_keys": [],
            },
            "profileId": "subagent_explorer",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is False
    assert payload["model_id"] == "deepseek_v4_pro"
    assert payload["api_key_source"] == "missing"


def test_config_workspace_test_llm_reports_local_draft_route_clearly(monkeypatch):
    saved_config = copy.deepcopy(load_public_config())
    draft_config = copy.deepcopy(saved_config)
    draft_config.setdefault("llm", {}).setdefault("profiles", {})["primary"] = {
        "provider": {
            "kind": "local",
            "base_url": "http://localhost:11434/v1",
            "compat_mode": "openai",
            "requires_api_key": False,
            "context_window": 128000,
        },
        "model": "local-test-model",
        "transport": "chat_completions",
        "contract": "tool_chat",
        "strict_compatibility": False,
    }
    monkeypatch.delenv("VIBELUTION_LLM_DEEPSEEK_V4_PRO_API_KEY", raising=False)

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(saved_config))

    def fake_runtime_probe(provider, profile, api_key=None):
        assert provider.kind == "local"
        assert provider.base_url == "http://localhost:11434/v1"
        return {"ok": False, "message": "<urlopen error [WinError 10061] connection refused>"}

    monkeypatch.setattr("config.public_config._probe_llm_runtime", fake_runtime_probe)

    response = client.post(
        "/api/config/test-llm",
        json={
            "publicConfig": draft_config,
            "draftMeta": {},
            "profileId": "primary",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is False
    assert payload["provider_kind"] == "local"
    assert payload["base_url"] == "http://localhost:11434/v1"
    assert payload["config_scope"] == "draft"
    assert payload["requires_api_key"] is False
    assert payload["api_key_source"] == "not-required"


def test_config_workspace_llm_http_fallback_uses_anthropic_messages(monkeypatch):
    provider = ProviderConfig(
        provider_id="anthropic_test",
        kind="anthropic",
        api_key_env="ANTHROPIC_API_KEY",
        base_url="https://www.atpify.cn",
        compat_mode="native",
        requires_api_key=True,
        context_window=200000,
    )
    profile = LLMProfile(
        profile_id="primary",
        provider_id="anthropic_test",
        model="claude-opus-4-7",
        temperature=0.7,
        max_output_tokens=4096,
        timeout=60,
        connect_timeout=10,
    )
    captured: dict[str, object] = {}

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    class FakeOpener:
        def open(self, request, timeout=0):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            captured["timeout"] = timeout
            return FakeResponse()

    monkeypatch.setattr(public_config_module.urllib.request, "build_opener", lambda *_args, **_kwargs: FakeOpener())
    # The probe's target validator resolves DNS for real; a unit test must stay
    # hermetic regardless of the machine's current network/proxy environment.
    monkeypatch.setattr(public_config_module, "validate_llm_provider_target", lambda *_args, **_kwargs: None)

    result = public_config_module._probe_llm_http(provider, profile, "anthropic-secret")

    assert result["ok"] is True
    assert captured["url"] == "https://www.atpify.cn/v1/messages"
    assert captured["payload"]["model"] == "claude-opus-4-7"
    assert "temperature" not in captured["payload"]
    assert captured["headers"]["Anthropic-version"] == "2023-06-01"
    assert captured["headers"]["X-api-key"] == "anthropic-secret"


def test_config_workspace_llm_http_fallback_uses_primary_openai_chat_completion(monkeypatch):
    provider = ProviderConfig(
        provider_id="primary",
        kind="xiaomi",
        api_key_env="XIAOMI_API_KEY",
        base_url="https://token-plan-cn.xiaomimimo.com/v1",
        compat_mode="openai",
        requires_api_key=True,
    )
    profile = LLMProfile(
        profile_id="primary",
        provider_id="primary",
        model="mimo-v2.5",
        transport="chat_completions",
        contract="tool_chat",
        temperature=0.7,
    )
    captured: dict[str, object] = {}

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    class FakeOpener:
        def open(self, request, timeout=0):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            captured["timeout"] = timeout
            return FakeResponse()

    monkeypatch.setattr(public_config_module.urllib.request, "build_opener", lambda *_args, **_kwargs: FakeOpener())
    # Hermetic unit test: skip the probe's real-DNS target validation.
    monkeypatch.setattr(public_config_module, "validate_llm_provider_target", lambda *_args, **_kwargs: None)

    result = public_config_module._probe_llm_http(provider, profile, "token-plan-secret")

    assert result["ok"] is True
    assert captured["url"] == "https://token-plan-cn.xiaomimimo.com/v1/chat/completions"
    assert captured["payload"]["model"] == "mimo-v2.5"
    assert captured["payload"]["temperature"] == profile.temperature
    assert captured["headers"]["Authorization"] == "Bearer token-plan-secret"


def test_config_workspace_test_llm_rejects_metadata_service_base_url(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    target = public_config["llm"]["profiles"]["primary"]
    target["provider"] = {
        "kind": "openai",
        "api_key_env": "OPENAI_API_KEY",
        "base_url": "http://169.254.169.254/v1",
        "compat_mode": "openai",
        "requires_api_key": True,
        "context_window": 100000,
    }
    target["model"] = "gpt-5.5"

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(load_public_config()))

    response = client.post(
        "/api/config/test-llm",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "profileId": "primary",
        },
    )

    assert response.status_code == 422
    assert "base_url" in response.json()["detail"]


def test_config_workspace_test_llm_rejects_file_base_url(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    target = public_config["llm"]["profiles"]["primary"]
    target["provider"] = {
        "kind": "openai",
        "api_key_env": "OPENAI_API_KEY",
        "base_url": "file:///C:/Windows/win.ini",
        "compat_mode": "openai",
        "requires_api_key": True,
        "context_window": 100000,
    }
    target["model"] = "gpt-5.5"

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(load_public_config()))

    response = client.post(
        "/api/config/test-llm",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "profileId": "primary",
        },
    )

    assert response.status_code == 422
    assert "http(s)" in response.json()["detail"]


def test_config_workspace_test_llm_allows_localhost_for_local_provider(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config.setdefault("llm", {}).setdefault("model_library", {})["local_loopback_model"] = {
        "provider": {
            "kind": "local",
            "api_key_env": "",
            "base_url": "http://127.0.0.1:11434/v1",
            "compat_mode": "openai",
            "requires_api_key": False,
            "context_window": 65536,
        },
        "model": "llama3.2",
        "label": "Local Loopback Model",
    }
    public_config.setdefault("llm", {}).setdefault("profiles", {}).setdefault("primary", {})["model_ref"] = "local_loopback_model"

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(load_public_config()))

    def fake_runtime_probe(provider, profile, api_key=None):
        assert provider.kind in {"local", "llamacpp"}
        assert provider.base_url.startswith("http://")
        assert api_key is None
        return {"ok": True, "message": "local-ok"}

    monkeypatch.setattr("config.public_config._probe_llm_runtime", fake_runtime_probe)

    response = client.post(
        "/api/config/test-llm",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "profileId": "primary",
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["ok"] is True
    assert payload["provider_kind"] in {"local", "llamacpp"}


def test_config_workspace_test_llm_allows_private_lan_local_model(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config.setdefault("llm", {}).setdefault("model_library", {})["lan_local_model"] = {
        "provider": {
            "kind": "local",
            "api_key_env": "",
            "base_url": "http://192.168.20.46:8081/v1",
            "compat_mode": "openai",
            "requires_api_key": False,
            "context_window": 65536,
        },
        "model": "qwen-local",
        "label": "LAN Local Model",
    }
    public_config.setdefault("llm", {}).setdefault("profiles", {}).setdefault("primary", {})["model_ref"] = "lan_local_model"

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(load_public_config()))

    def fake_runtime_probe(provider, profile, api_key=None):
        assert provider.kind == "local"
        assert provider.base_url == "http://192.168.20.46:8081/v1"
        assert api_key is None
        return {"ok": True, "message": "lan-local-ok"}

    monkeypatch.setattr("config.public_config._probe_llm_runtime", fake_runtime_probe)

    response = client.post(
        "/api/config/test-llm",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "profileId": "primary",
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["ok"] is True
    assert payload["provider_kind"] == "local"
    assert payload["base_url"] == "http://192.168.20.46:8081/v1"
    assert payload["api_key_source"] == "not-required"


def test_config_workspace_test_llm_extends_private_lan_local_probe_timeout():
    provider = ProviderConfig(
        provider_id="local_model_server_b",
        kind="local",
        api_key_env="VIBELUTION_LLM_MODEL_LOCAL_MODEL_SERVER_B_API_KEY",
        base_url="http://192.168.20.63:8000/v1",
        compat_mode="openai",
        requires_api_key=True,
        context_window=128000,
    )
    profile = LLMProfile(
        profile_id="__capability_probe_local_model_server_b",
        provider_id="local_model_server_b",
        model="Qwen3-32B-AWQ",
        temperature=0.3,
        max_output_tokens=4096,
        timeout=120,
        connect_timeout=20,
    )

    assert config_service._llm_test_probe_timeout_seconds(provider, profile) == 30


def test_config_workspace_test_llm_keeps_remote_probe_timeout_short():
    provider = ProviderConfig(
        provider_id="deepseek",
        kind="deepseek",
        api_key_env="DEEPSEEK_API_KEY",
        base_url="https://api.deepseek.com",
        compat_mode="native",
        requires_api_key=True,
        context_window=65536,
    )
    profile = LLMProfile(
        profile_id="primary",
        provider_id="deepseek",
        model="deepseek-v4-pro",
        temperature=0.3,
        max_output_tokens=4096,
        timeout=120,
        connect_timeout=60,
    )

    # Remote probe cap was relaxed 10s -> 30s: slow-handshake / slow-reasoning
    # upstreams used to be reported as probe failures. The cap stays bounded
    # (effective timeout = min(connect, timeout, cap), so profile values above
    # the cap still clamp to 30s).
    assert config_service._llm_test_probe_timeout_seconds(provider, profile) == 30


def test_config_image_input_probe_status_avoids_generic_vision_overmatch():
    assert config_service._image_input_probe_status("vision") == (None, "unknown")
    assert config_service._image_input_probe_status("vision is not supported by this route") == (False, "unsupported")
    assert config_service._image_input_probe_status("model does not support vision") == (False, "unsupported")


def test_config_image_input_probe_uses_non_degenerate_png():
    data_url = config_service._IMAGE_INPUT_PROBE_DATA_URL
    assert data_url.startswith("data:image/png;base64,")
    png = base64.b64decode(data_url.split(",", 1)[1])
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", png[16:24])
    assert width >= 32
    assert height >= 32


def test_config_workspace_test_llm_image_input_reports_unsupported(monkeypatch, tmp_path):
    monkeypatch.setenv(MODEL_CAPABILITY_CACHE_ENV, str(tmp_path / "model-capabilities.json"))
    public_config = copy.deepcopy(load_public_config())
    public_config["llm"]["model_library"]["local_image_probe"] = {
        "provider": {
            "kind": "local",
            "api_key_env": "",
            "base_url": "http://127.0.0.1:11434/v1",
            "compat_mode": "openai",
            "requires_api_key": False,
            "context_window": 65536,
        },
        "model": "llama3.2",
        "label": "Local Image Probe",
    }
    public_config["llm"]["profiles"]["primary"] = {"model_ref": "local_image_probe"}
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    recorded_scene_events: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        config_service,
        "record_runtime_scene_event",
        lambda *args, **kwargs: recorded_scene_events.append((args, kwargs)) or {"accepted": True},
    )

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def invoke(self, messages, tools=None, metadata=None):
            assert messages[0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
            raise RuntimeError("connection refused")

    monkeypatch.setattr("core.llm.LLMClient", FakeClient)

    response = client.post(
        "/api/config/test-llm",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "profileId": "primary",
            "capability": "image_input",
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["ok"] is False
    assert payload["capability"] == "image_input"
    assert payload["capability_status"] == "unknown"
    assert payload["supports_image_input"] is None
    assert payload["api_key_source"] == "not-required"
    assert payload["requires_api_key"] is False
    assert recorded_scene_events
    fields = recorded_scene_events[-1][1]["fields"]
    assert fields["capability"] == "image_input"
    assert fields["supportsImageInput"] is None
    assert "base64" not in str(fields).lower()


def test_config_workspace_test_llm_image_input_maps_provider_unsupported(monkeypatch, tmp_path):
    monkeypatch.setenv(MODEL_CAPABILITY_CACHE_ENV, str(tmp_path / "model-capabilities.json"))
    public_config = copy.deepcopy(load_public_config())
    public_config["llm"]["model_library"]["local_image_probe"] = {
        "provider": {
            "kind": "local",
            "api_key_env": "",
            "base_url": "http://127.0.0.1:11434/v1",
            "compat_mode": "openai",
            "requires_api_key": False,
            "context_window": 65536,
        },
        "model": "llama3.2",
        "label": "Local Image Probe",
    }
    public_config["llm"]["profiles"]["primary"] = {"model_ref": "local_image_probe"}
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def invoke(self, messages, tools=None, metadata=None):
            assert messages[0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
            raise RuntimeError("OpenAIException - No endpoints found that support image input")

    monkeypatch.setattr("core.llm.LLMClient", FakeClient)

    response = client.post(
        "/api/config/test-llm",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "profileId": "primary",
            "capability": "image_input",
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["ok"] is False
    assert payload["capability_status"] == "unsupported"
    assert payload["supports_image_input"] is False
    assert payload["message"] == "image input is not supported by this model route"


def test_config_workspace_batch_image_capability_persists_model_only(monkeypatch, tmp_path):
    monkeypatch.setenv(MODEL_CAPABILITY_CACHE_ENV, str(tmp_path / "model-capabilities.json"))
    public_config = copy.deepcopy(load_public_config())
    public_config["llm"]["model_library"]["local_vision_probe"] = {
        "provider": {
            "kind": "local",
            "api_key_env": "",
            "base_url": "http://127.0.0.1:11434/v1",
            "compat_mode": "openai",
            "requires_api_key": False,
            "context_window": 65536,
        },
        "model": "local-vision",
        "label": "Local Vision",
        "api_key_env": "",
        "transport": "chat_completions",
        "contract": "tool_chat",
        "streaming": True,
        "tool_calling_mode": "auto",
        "discovery_enabled": True,
        "supports_image_input": False,
    }
    public_config["llm"]["profiles"]["primary"] = {"model_ref": "local_vision_probe"}
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    class FakeClient:
        def __init__(self, *args, **kwargs):
            config = kwargs["config"]
            profile_id = kwargs["profile_id"]
            profile = config.llm.get_profile(profile_id=profile_id)
            assert config.llm.get_provider(profile.provider_id).provider_id
            assert profile.supports_image_input is True
            model_entry = config.llm.get_model_library_entry_for_profile(profile)[1]
            assert model_entry["model"] == "local-vision"
            assert model_entry["supports_image_input"] is True

        def invoke(self, messages, tools=None, metadata=None):
            assert metadata["probeCapability"] == "image_input"
            assert metadata["llmInvocationSurface"] == "config_image_input_probe"
            data_url = messages[0]["content"][1]["image_url"]["url"]
            assert data_url.startswith("data:image/png;base64,")
            png = base64.b64decode(data_url.split(",", 1)[1])
            assert png.startswith(b"\x89PNG\r\n\x1a\n")
            width, height = struct.unpack(">II", png[16:24])
            assert width >= 32
            assert height >= 32
            # The reply must reference the image content for the probe to
            # assert support; bare success is accepted-only evidence.
            return {"content": "The image shows a small grey square."}

    monkeypatch.setattr("core.llm.LLMClient", FakeClient)

    response = client.post(
        "/api/config/draft/check-model-capabilities",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelIds": ["local_vision_probe"],
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    model = payload["publicConfig"]["llm"]["model_library"]["local_vision_probe"]
    profile = payload["publicConfig"]["llm"]["profiles"]["primary"]
    assert model["supports_image_input"] is True
    assert model["capability_status"] == "supported"
    assert model["capability_source"] == "runtime_probe"
    assert "capability_checked_at" in model
    assert "capability_error" not in model
    assert "supports_image_input" not in profile
    assert "capability_status" not in profile
    assert "capability_source" not in profile
    assert "capability_checked_at" not in profile
    assert payload["capabilityResults"][0]["supportsImageInput"] is True


def test_config_workspace_batch_image_capability_stays_unknown_without_reply_confirmation(monkeypatch, tmp_path):
    monkeypatch.setenv(MODEL_CAPABILITY_CACHE_ENV, str(tmp_path / "model-capabilities.json"))
    public_config = copy.deepcopy(load_public_config())
    public_config["llm"]["model_library"]["local_quiet_probe"] = {
        "provider": {
            "kind": "local",
            "api_key_env": "",
            "base_url": "http://127.0.0.1:11434/v1",
            "compat_mode": "openai",
            "requires_api_key": False,
            "context_window": 65536,
        },
        "model": "local-quiet",
        "label": "Local Quiet",
        "api_key_env": "",
        "transport": "chat_completions",
        "contract": "tool_chat",
        "streaming": True,
        "tool_calling_mode": "auto",
        "discovery_enabled": True,
        "supports_image_input": False,
    }
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def invoke(self, messages, tools=None, metadata=None):
            # A relay that silently dropped the image would reply like this.
            return {"ok": True}

    monkeypatch.setattr("core.llm.LLMClient", FakeClient)

    response = client.post(
        "/api/config/draft/check-model-capabilities",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelIds": ["local_quiet_probe"],
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    model = payload["publicConfig"]["llm"]["model_library"]["local_quiet_probe"]
    # Accepted-only evidence keeps the explicit declaration untouched.
    assert model["supports_image_input"] is False
    assert model["capability_status"] == "unknown"
    assert model["capability_source"] == "runtime_probe"
    assert payload["capabilityResults"][0]["supportsImageInput"] is None


def test_config_workspace_batch_image_capability_records_unsupported(monkeypatch, tmp_path):
    monkeypatch.setenv(MODEL_CAPABILITY_CACHE_ENV, str(tmp_path / "model-capabilities.json"))
    public_config = copy.deepcopy(load_public_config())
    public_config["llm"]["model_library"]["local_text_probe"] = {
        "provider": {
            "kind": "local",
            "api_key_env": "",
            "base_url": "http://127.0.0.1:11434/v1",
            "compat_mode": "openai",
            "requires_api_key": False,
            "context_window": 65536,
        },
        "model": "local-text",
        "label": "Local Text",
        "api_key_env": "",
        "transport": "chat_completions",
        "contract": "tool_chat",
        "streaming": True,
        "tool_calling_mode": "auto",
        "discovery_enabled": True,
    }
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def invoke(self, messages, tools=None, metadata=None):
            raise RuntimeError("No endpoints found that support image input")

    monkeypatch.setattr("core.llm.LLMClient", FakeClient)

    response = client.post(
        "/api/config/draft/check-model-capabilities",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelIds": ["local_text_probe"],
        },
    )

    assert response.status_code == 200, response.json()
    model = response.json()["publicConfig"]["llm"]["model_library"]["local_text_probe"]
    assert model["supports_image_input"] is False
    assert model["capability_status"] == "unsupported"
    assert model["capability_source"] == "runtime_probe"
    assert model["capability_error"] == "image input is not supported by this model route"


def test_config_workspace_draft_model_ignores_submitted_api_key_env(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    _ensure_preset_model(public_config, "deepseek_v4_pro")

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.post(
        "/api/config/draft/update-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelId": "deepseek_v4_pro",
            "provider": public_config["llm"]["model_library"]["deepseek_v4_pro"]["provider"],
            "model": "deepseek-v4-pro",
            "label": "DeepSeek V4 Pro",
            "details": public_config["llm"]["model_library"]["deepseek_v4_pro"],
            "apiKeyEnv": "PATH",
            "apiKey": "draft-secret",
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    updated = payload["publicConfig"]["llm"]["model_library"]["deepseek_v4_pro"]
    assert updated["api_key_env"] == "VIBELUTION_LLM_MODEL_DEEPSEEK_V4_PRO_API_KEY"
    assert "PATH" not in payload["draftMeta"]["pending_api_keys"]
    assert "VIBELUTION_LLM_MODEL_DEEPSEEK_V4_PRO_API_KEY" in payload["draftMeta"]["pending_api_keys"]


def test_config_workspace_draft_model_persists_manual_image_input_support(monkeypatch, tmp_path):
    monkeypatch.setenv(MODEL_CAPABILITY_CACHE_ENV, str(tmp_path / "model-capabilities.json"))
    public_config = copy.deepcopy(load_public_config())
    public_config["llm"]["model_library"]["local_manual_image_probe"] = {
        "provider": {
            "kind": "local",
            "api_key_env": "",
            "base_url": "http://127.0.0.1:11434/v1",
            "compat_mode": "openai",
            "requires_api_key": False,
            "context_window": 65536,
        },
        "model": "local-vision",
        "label": "Local Vision",
        "api_key_env": "",
        "transport": "chat_completions",
        "contract": "tool_chat",
        "streaming": True,
        "tool_calling_mode": "auto",
        "supports_image_input": False,
    }
    target = public_config["llm"]["model_library"]["local_manual_image_probe"]

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.post(
        "/api/config/draft/update-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelId": "local_manual_image_probe",
            "provider": target["provider"],
            "model": "local-vision",
            "label": "Local Vision",
            "details": {
                **target,
                "supports_image_input": True,
                "capability_status": "supported",
                "capability_source": "manual",
            },
            "apiKeyEnv": "",
            "apiKey": "",
        },
    )

    assert response.status_code == 200, response.json()
    model = response.json()["publicConfig"]["llm"]["model_library"]["local_manual_image_probe"]
    assert model["supports_image_input"] is True
    assert model["capability_status"] == "supported"
    assert model["capability_source"] == "manual"
def test_config_workspace_draft_model_allows_custom_public_relay_host(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    target = public_config["llm"]["model_library"]["relay_gpt_5_6_luna"]
    provider = copy.deepcopy(target["provider"])
    provider["base_url"] = "https://relay.example.com/v1"

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.post(
        "/api/config/draft/update-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelId": "relay_gpt_5_6_luna",
            "provider": provider,
            "model": "gpt-5.6-luna",
            "label": "Relay GPT-5.6 Luna",
            "details": target,
            "apiKeyEnv": "VIBELUTION_LLM_MODEL_RELAY_GPT_5_6_LUNA_API_KEY",
            "apiKey": "",
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    updated = payload["publicConfig"]["llm"]["model_library"]["relay_gpt_5_6_luna"]
    assert updated["provider"]["base_url"] == "https://relay.example.com/v1"


def test_config_workspace_draft_model_allows_custom_openai_compatible_relay(monkeypatch):
    public_config = copy.deepcopy(load_public_config())

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.post(
        "/api/config/draft/add-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "presetId": "custom_openai_compatible_relay",
            "modelId": "custom_relay",
            "provider": {
                "kind": "openai_compatible",
                "api_key_env": "OPENAI_API_KEY",
                "base_url": "https://relay.example.com/v1",
                "compat_mode": "openai",
                "requires_api_key": True,
                "context_window": 65536,
            },
            "model": "custom-gpt",
            "label": "Custom Relay",
            "details": {
                "transport": "chat_completions",
                "contract": "tool_chat",
                "streaming": True,
            },
            "apiKeyEnv": "VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY",
            "apiKey": "draft-secret",
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    updated = payload["publicConfig"]["llm"]["model_library"]["custom_relay"]
    assert updated["provider"]["kind"] == "openai_compatible"
    assert updated["provider"]["base_url"] == "https://relay.example.com/v1"
    assert updated["prompt_cache"] == {"mode": "automatic"}
    assert updated["api_key_env"] == "VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY"
    assert "VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY" in payload["draftMeta"]["pending_api_keys"]


def test_config_workspace_draft_update_model_preserves_prompt_cache_when_details_omit_it(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config["llm"]["model_library"]["custom_relay"] = {
        "provider": {
            "kind": "openai_compatible",
            "api_key_env": "OPENAI_API_KEY",
            "base_url": "https://relay.example.com/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 65536,
        },
        "model": "custom-gpt",
        "label": "Custom Relay",
        "transport": "chat_completions",
        "contract": "tool_chat",
        "prompt_cache": {"mode": "unsupported"},
        "api_key_env": "VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY",
    }

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.post(
        "/api/config/draft/update-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelId": "custom_relay",
            "provider": public_config["llm"]["model_library"]["custom_relay"]["provider"],
            "model": "custom-gpt",
            "label": "Custom Relay",
            "details": {
                "transport": "chat_completions",
                "contract": "tool_chat",
                "streaming": True,
            },
            "apiKeyEnv": "VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY",
            "apiKey": "",
        },
    )

    assert response.status_code == 200, response.json()
    updated = response.json()["publicConfig"]["llm"]["model_library"]["custom_relay"]
    assert updated["prompt_cache"] == {"mode": "unsupported"}


def test_config_workspace_draft_model_allows_custom_relay_responses(monkeypatch):
    public_config = copy.deepcopy(load_public_config())

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.post(
        "/api/config/draft/add-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "presetId": "custom_relay_responses",
            "modelId": "custom_relay_responses_model",
            "provider": {
                "kind": "relay",
                "api_key_env": "OPENAI_API_KEY",
                "base_url": "https://ai-pixel.online",
                "compat_mode": "openai",
                "requires_api_key": True,
                "context_window": 1000000,
            },
            "model": "gpt-5.5",
            "label": "Custom Relay Responses",
            "details": {
                "transport": "responses",
                "contract": "tool_chat",
                "streaming": True,
            },
            "apiKeyEnv": "VIBELUTION_LLM_MODEL_CUSTOM_RELAY_RESPONSES_MODEL_API_KEY",
            "apiKey": "draft-secret",
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    updated = payload["publicConfig"]["llm"]["model_library"]["custom_relay_responses_model"]
    assert updated["provider"]["kind"] == "relay"
    assert updated["provider"]["base_url"] == "https://ai-pixel.online"
    assert updated["transport"] == "responses"
    assert updated["api_key_env"] == "VIBELUTION_LLM_MODEL_CUSTOM_RELAY_RESPONSES_MODEL_API_KEY"


def test_config_workspace_draft_model_rejects_unknown_model_id(monkeypatch):
    public_config = copy.deepcopy(load_public_config())

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.post(
        "/api/config/draft/update-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelId": "generated_from_profile",
            "provider": public_config["llm"]["model_library"]["relay_gpt_5_6_luna"]["provider"],
            "model": "gpt-5.6-luna",
            "label": "Generated from profile",
            "details": public_config["llm"]["model_library"]["relay_gpt_5_6_luna"],
            "apiKeyEnv": "VIBELUTION_LLM_MODEL_RELAY_GPT_5_6_LUNA_API_KEY",
            "apiKey": "",
        },
    )

    assert response.status_code == 422
    assert "unknown LLM model" in response.json()["detail"]


def test_config_workspace_draft_update_model_migrates_to_unique_model_key(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config["llm"]["model_library"]["custom_relay"] = {
        "provider": {
            "kind": "openai_compatible",
            "api_key_env": "OPENAI_API_KEY",
            "base_url": "https://relay.example.com/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 65536,
        },
        "model": "custom-gpt",
        "label": "Custom Relay",
        "api_key_env": "VIBELUTION_LLM_CUSTOM_RELAY_API_KEY",
    }

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setenv("VIBELUTION_LLM_CUSTOM_RELAY_API_KEY", "legacy-secret")
    monkeypatch.delenv("VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY", raising=False)

    response = client.post(
        "/api/config/draft/update-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelId": "custom_relay",
            "provider": public_config["llm"]["model_library"]["custom_relay"]["provider"],
            "model": "custom-gpt",
            "label": "Custom Relay",
            "details": {},
            "apiKeyEnv": "VIBELUTION_LLM_CUSTOM_RELAY_API_KEY",
            "apiKey": "",
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    updated = payload["publicConfig"]["llm"]["model_library"]["custom_relay"]
    assert updated["api_key_env"] == "VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY"
    assert "VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY" in payload["draftMeta"]["pending_api_keys"]
    assert payload["draftMeta"]["pending_cleared_api_keys"] == ["VIBELUTION_LLM_CUSTOM_RELAY_API_KEY"]


def test_config_workspace_draft_model_auto_generates_custom_relay_model_id(monkeypatch):
    public_config = copy.deepcopy(load_public_config())

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.post(
        "/api/config/draft/add-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "presetId": "custom_openai_compatible_relay",
            "modelId": "",
            "provider": {
                "kind": "openai_compatible",
                "api_key_env": "OPENAI_API_KEY",
                "base_url": "https://example.com/v1",
                "compat_mode": "openai",
                "requires_api_key": True,
                "context_window": 65536,
            },
            "model": "gpt-5.5",
            "label": "GPT-5.5",
            "details": {
                "transport": "chat_completions",
                "contract": "tool_chat",
                "streaming": True,
            },
            "apiKeyEnv": "",
            "apiKey": "",
        },
    )

    assert response.status_code == 200, response.json()
    model_library = response.json()["publicConfig"]["llm"]["model_library"]
    assert "gpt_5_5" in model_library
    assert "custom_openai_compatible_relay" not in model_library
    assert model_library["gpt_5_5"]["api_key_env"] == "VIBELUTION_LLM_MODEL_GPT_5_5_API_KEY"


def test_config_workspace_draft_model_rejects_custom_relay_localhost(monkeypatch):
    public_config = copy.deepcopy(load_public_config())

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.post(
        "/api/config/draft/add-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "presetId": "custom_openai_compatible_relay",
            "modelId": "custom_relay",
            "provider": {
                "kind": "openai_compatible",
                "api_key_env": "OPENAI_API_KEY",
                "base_url": "http://127.0.0.1:11434/v1",
                "compat_mode": "openai",
                "requires_api_key": True,
                "context_window": 65536,
            },
            "model": "custom-gpt",
            "label": "Custom Relay",
            "details": {
                "transport": "chat_completions",
                "contract": "tool_chat",
                "streaming": True,
            },
            "apiKeyEnv": "VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY",
            "apiKey": "",
        },
    )

    assert response.status_code == 422
    assert "localhost" in response.json()["detail"] or "https" in response.json()["detail"]


def test_config_workspace_draft_model_rejects_custom_responses_relay_localhost(monkeypatch):
    public_config = copy.deepcopy(load_public_config())

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.post(
        "/api/config/draft/add-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "presetId": "custom_relay_responses",
            "modelId": "custom_relay_responses_model",
            "provider": {
                "kind": "relay",
                "api_key_env": "OPENAI_API_KEY",
                "base_url": "https://127.0.0.1:11434/v1",
                "compat_mode": "openai",
                "requires_api_key": True,
                "context_window": 1000000,
            },
            "model": "gpt-5.5",
            "label": "Custom Relay Responses",
            "details": {
                "transport": "responses",
                "contract": "tool_chat",
                "streaming": True,
            },
            "apiKeyEnv": "VIBELUTION_LLM_MODEL_CUSTOM_RELAY_RESPONSES_MODEL_API_KEY",
            "apiKey": "",
        },
    )

    assert response.status_code == 422
    assert "localhost" in response.json()["detail"]


def test_config_workspace_draft_model_allows_private_lan_local_provider(monkeypatch):
    public_config = copy.deepcopy(load_public_config())

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.post(
        "/api/config/draft/add-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "presetId": "local_openai_compatible",
            "modelId": "lan_local_model",
            "provider": {
                "kind": "local",
                "api_key_env": "",
                "base_url": "http://192.168.20.46:8081/v1",
                "compat_mode": "openai",
                "requires_api_key": False,
                "context_window": 65536,
            },
            "model": "qwen-local",
            "label": "LAN Local Model",
            "details": {
                "transport": "chat_completions",
                "contract": "basic_chat",
                "streaming": True,
            },
            "apiKeyEnv": "",
            "apiKey": "",
        },
    )

    assert response.status_code == 200, response.json()
    model_library = response.json()["publicConfig"]["llm"]["model_library"]
    assert model_library["lan_local_model"]["provider"]["kind"] == "local"
    assert model_library["lan_local_model"]["provider"]["base_url"] == "http://192.168.20.46:8081/v1"
    assert model_library["lan_local_model"]["provider"]["requires_api_key"] is False


def test_config_workspace_draft_model_rejects_private_lan_remote_provider(monkeypatch):
    public_config = copy.deepcopy(load_public_config())

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.post(
        "/api/config/draft/add-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "presetId": "custom_openai_compatible_relay",
            "modelId": "lan_remote_model",
            "provider": {
                "kind": "openai_compatible",
                "api_key_env": "OPENAI_API_KEY",
                "base_url": "http://192.168.20.46:8081/v1",
                "compat_mode": "openai",
                "requires_api_key": True,
                "context_window": 65536,
            },
            "model": "qwen-local",
            "label": "LAN Remote Model",
            "details": {
                "transport": "chat_completions",
                "contract": "tool_chat",
                "streaming": True,
            },
            "apiKeyEnv": "VIBELUTION_LLM_MODEL_LAN_REMOTE_MODEL_API_KEY",
            "apiKey": "",
        },
    )

    assert response.status_code == 422
    assert "https" in response.json()["detail"] or "non-public" in response.json()["detail"]


def test_config_workspace_draft_model_rejects_link_local_metadata_for_local_provider(monkeypatch):
    public_config = copy.deepcopy(load_public_config())

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.post(
        "/api/config/draft/add-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "presetId": "local_openai_compatible",
            "modelId": "metadata_local_model",
            "provider": {
                "kind": "local",
                "api_key_env": "",
                "base_url": "http://169.254.169.254/v1",
                "compat_mode": "openai",
                "requires_api_key": False,
                "context_window": 65536,
            },
            "model": "metadata-model",
            "label": "Metadata Local Model",
            "details": {
                "transport": "chat_completions",
                "contract": "basic_chat",
                "streaming": True,
            },
            "apiKeyEnv": "",
            "apiKey": "",
        },
    )

    assert response.status_code == 422
    assert "localhost" in response.json()["detail"] or "private LAN" in response.json()["detail"]


def _mock_model_discovery_public_dns(monkeypatch):
    monkeypatch.setattr(
        "config.llm_security.socket.getaddrinfo",
        lambda host, port, type=None: [(None, None, None, None, ("8.8.8.8", port))],
    )


def test_config_workspace_discovers_custom_openai_compatible_models(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    seen = {}

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    _mock_model_discovery_public_dns(monkeypatch)

    def fake_discover_model_list(api_base, *, api_key="", timeout=10, api_key_source=""):
        seen["api_base"] = api_base
        seen["api_key"] = api_key
        seen["api_key_source"] = api_key_source
        seen["timeout"] = timeout
        return [
            {"id": "gpt-5.5", "label": "GPT-5.5", "context_window": 1000000},
            {"id": "gpt-5.5-mini", "label": "GPT-5.5 Mini", "context_window": 128000},
        ]

    monkeypatch.setattr(config_service, "_discover_openai_compatible_model_list", fake_discover_model_list)

    response = client.post(
        "/api/config/discover-models",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "provider": {
                "kind": "openai_compatible",
                "api_key_env": "OPENAI_API_KEY",
                "base_url": "https://example.com/v1",
                "compat_mode": "openai",
                "requires_api_key": True,
                "context_window": 65536,
            },
            "apiKey": "draft-secret",
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["models"][0]["id"] == "gpt-5.5"
    assert payload["models"][0]["contextWindow"] == 1000000
    assert payload["models"][1]["id"] == "gpt-5.5-mini"
    assert seen == {
        "api_base": "https://example.com/v1",
        "api_key": "draft-secret",
        "api_key_source": "手动输入",
        "timeout": config_service._MODEL_DISCOVERY_DEFAULT_TIMEOUT_SECONDS,
    }


def test_config_workspace_read_never_performs_model_discovery_http(monkeypatch, tmp_path):
    import tools.Key_Tools as key_tools

    # get_config_workspace opportunistically sweeps the derived model-catalog
    # state file; pin the state path into tmp so the suite never rewrites
    # operator data even when the real config/state pair has drifted.
    monkeypatch.setenv("VIBELUTION_CONFIG_PATH", str(tmp_path / "config.toml"))
    public_config = copy.deepcopy(load_public_config())
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(key_tools, "_is_autoglm_search_tool_available", lambda: False)
    monkeypatch.setattr(
        httpx.Client,
        "get",
        lambda *args, **kwargs: pytest.fail("workspace read performed model discovery HTTP"),
    )
    workspace = config_service.get_config_workspace()
    assert workspace["publicConfig"]


def test_v2_config_discovery_delegates_by_canonical_provider_id(monkeypatch, tmp_path):
    config = {
        "llm": {
            "schema_version": 2,
            "providers": {
                "lab": {
                    "service_class": "self_hosted",
                    "vendor": "custom",
                    "driver": "openai",
                    "base_url": "https://models.example/v1",
                    "credential_ref": "none",
                    "requires_credential": False,
                    "discovery": {"adapter": "manual"},
                    "models": {},
                }
            },
        }
    }
    seen = {}

    def fake_discover(public_config, provider_id, **kwargs):
        seen.update({"public_config": public_config, "provider_id": provider_id, **kwargs})
        return SimpleNamespace(
            provider_id="lab",
            adapter_id="manual",
            attempted_endpoints=(),
            discovered_at="2026-07-11T00:00:00+00:00",
            models=(),
        )

    monkeypatch.setattr(config_service, "discover_provider_models", fake_discover, raising=False)
    result = config_service.discover_config_models(config, provider_id="lab", api_key="one-time")
    assert seen["provider_id"] == "lab"
    assert seen["credential_override"] == "one-time"
    assert result["providerId"] == "lab"
    assert result["adapterId"] == "manual"


def test_v2_config_discovery_requires_provider_id() -> None:
    with pytest.raises(ValueError, match="provider_id is required"):
        config_service.discover_config_models({"llm": {"schema_version": 2, "providers": {}}})


def test_config_workspace_public_relay_discovery_uses_manual_key(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    seen = {}

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    _mock_model_discovery_public_dns(monkeypatch)

    def fake_discover_model_list(api_base, *, api_key="", timeout=10, api_key_source=""):
        seen["api_base"] = api_base
        seen["api_key"] = api_key
        seen["api_key_source"] = api_key_source
        seen["timeout"] = timeout
        return [{"id": "gpt-5.5", "label": "GPT-5.5", "context_window": 1000000}]

    monkeypatch.setattr(config_service, "_discover_openai_compatible_model_list", fake_discover_model_list)

    response = client.post(
        "/api/config/discover-models",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "provider": {
                "kind": "relay",
                "api_key_env": "OPENAI_API_KEY",
                "base_url": "https://relay.example.com/v1",
                "compat_mode": "openai",
                "requires_api_key": True,
                "context_window": 1000000,
            },
            "apiKey": "draft-secret",
        },
    )

    assert response.status_code == 200, response.json()
    assert response.json()["providerKind"] == "relay"
    assert response.json()["baseUrl"] == "https://relay.example.com/v1"
    assert response.json()["models"][0]["id"] == "gpt-5.5"
    assert seen == {
        "api_base": "https://relay.example.com/v1",
        "api_key": "draft-secret",
        "api_key_source": "手动输入",
        "timeout": config_service._MODEL_DISCOVERY_DEFAULT_TIMEOUT_SECONDS,
    }


def test_config_workspace_discovers_custom_public_relay_models(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    seen = {}

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    _mock_model_discovery_public_dns(monkeypatch)

    def fake_discover_model_list(api_base, *, api_key="", timeout=10, api_key_source=""):
        seen["api_base"] = api_base
        seen["api_key"] = api_key
        seen["api_key_source"] = api_key_source
        seen["timeout"] = timeout
        return [{"id": "gpt-5.5", "label": "GPT-5.5", "context_window": 1000000}]

    monkeypatch.setattr(config_service, "_discover_openai_compatible_model_list", fake_discover_model_list)

    response = client.post(
        "/api/config/discover-models",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "provider": {
                "kind": "relay",
                "api_key_env": "OPENAI_API_KEY",
                "base_url": "https://relay.example.com/v1",
                "compat_mode": "openai",
                "requires_api_key": True,
                "context_window": 1000000,
            },
            "apiKey": "draft-secret",
        },
    )

    assert response.status_code == 200, response.json()
    assert response.json()["providerKind"] == "relay"
    assert response.json()["baseUrl"] == "https://relay.example.com/v1"
    assert response.json()["models"][0]["id"] == "gpt-5.5"
    assert seen == {
        "api_base": "https://relay.example.com/v1",
        "api_key": "draft-secret",
        "api_key_source": "手动输入",
        "timeout": config_service._MODEL_DISCOVERY_DEFAULT_TIMEOUT_SECONDS,
    }


def test_config_workspace_model_discovery_uses_configured_environment_key(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    seen = {}

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    _mock_model_discovery_public_dns(monkeypatch)
    monkeypatch.setenv("VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY", "env-secret")

    def fake_discover_model_list(api_base, *, api_key="", timeout=10, api_key_source=""):
        seen["api_base"] = api_base
        seen["api_key"] = api_key
        seen["api_key_source"] = api_key_source
        return [{"id": "relay-model", "label": "Relay Model"}]

    monkeypatch.setattr(config_service, "_discover_openai_compatible_model_list", fake_discover_model_list)

    response = client.post(
        "/api/config/discover-models",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "provider": {
                "kind": "openai_compatible",
                "api_key_env": "VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY",
                "base_url": "https://example.com/v1",
                "compat_mode": "openai",
                "requires_api_key": True,
                "context_window": 65536,
            },
            "apiKey": "",
        },
    )

    assert response.status_code == 200, response.json()
    assert response.json()["apiKeySource"] == "系统环境变量 VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY"
    assert seen == {
        "api_base": "https://example.com/v1",
        "api_key": "env-secret",
        "api_key_source": "系统环境变量 VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY",
    }


def test_config_workspace_model_discovery_prefers_model_key_env(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    seen = {}

    public_config["llm"]["model_library"]["custom_relay"] = {
        "provider": {
            "kind": "openai_compatible",
            "api_key_env": "OPENAI_API_KEY",
            "base_url": "https://example.com/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 65536,
        },
        "model": "custom-gpt",
        "label": "Custom Relay",
        "api_key_env": "VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY",
    }
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    _mock_model_discovery_public_dns(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "provider-secret")
    monkeypatch.setenv("VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY", "model-secret")

    def fake_discover_model_list(api_base, *, api_key="", timeout=10, api_key_source=""):
        seen["api_base"] = api_base
        seen["api_key"] = api_key
        seen["api_key_source"] = api_key_source
        return [{"id": "relay-model", "label": "Relay Model"}]

    monkeypatch.setattr(config_service, "_discover_openai_compatible_model_list", fake_discover_model_list)

    response = client.post(
        "/api/config/discover-models",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "provider": {
                "kind": "openai_compatible",
                "api_key_env": "OPENAI_API_KEY",
                "base_url": "https://example.com/v1",
                "compat_mode": "openai",
                "requires_api_key": True,
                "context_window": 65536,
            },
            "modelId": "custom_relay",
            "apiKey": "",
        },
    )

    assert response.status_code == 200, response.json()
    assert response.json()["apiKeySource"] == "系统环境变量 VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY"
    assert seen == {
        "api_base": "https://example.com/v1",
        "api_key": "model-secret",
        "api_key_source": "系统环境变量 VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY",
    }


def test_config_workspace_model_discovery_uses_submitted_model_key_env(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    seen = {}

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    _mock_model_discovery_public_dns(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "provider-secret")
    monkeypatch.setenv("VIBELUTION_LLM_MODEL_NEW_RELAY_API_KEY", "new-model-secret")

    def fake_discover_model_list(api_base, *, api_key="", timeout=10, api_key_source=""):
        seen["api_key"] = api_key
        seen["api_key_source"] = api_key_source
        return [{"id": "new-model", "label": "New Model"}]

    monkeypatch.setattr(config_service, "_discover_openai_compatible_model_list", fake_discover_model_list)

    response = client.post(
        "/api/config/discover-models",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "provider": {
                "kind": "openai_compatible",
                "api_key_env": "OPENAI_API_KEY",
                "base_url": "https://example.com/v1",
                "compat_mode": "openai",
                "requires_api_key": True,
                "context_window": 65536,
            },
            "modelId": "new_relay",
            "apiKeyEnv": "VIBELUTION_LLM_MODEL_NEW_RELAY_API_KEY",
            "apiKey": "",
        },
    )

    assert response.status_code == 200, response.json()
    assert seen == {
        "api_key": "new-model-secret",
        "api_key_source": "系统环境变量 VIBELUTION_LLM_MODEL_NEW_RELAY_API_KEY",
    }


def test_config_workspace_model_discovery_url_candidates_do_not_duplicate_v1():
    assert config_service._model_discovery_urls("https://ai-pixel.online") == [
        "https://ai-pixel.online/models",
        "https://ai-pixel.online/v1/models",
    ]
    assert config_service._model_discovery_urls("https://ai-pixel.online/v1") == [
        "https://ai-pixel.online/v1/models",
    ]
    assert config_service._model_discovery_urls("https://ai-pixel.online/v1/models") == [
        "https://ai-pixel.online/v1/models",
    ]


def test_config_workspace_model_discovery_uses_fast_fail_timeout(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    seen = {}

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    def fake_discover_model_list(api_base, *, api_key="", timeout=10, api_key_source=""):
        seen["timeout"] = timeout
        return [{"id": "fast-model", "label": "Fast Model"}]

    monkeypatch.setattr(config_service, "_discover_openai_compatible_model_list", fake_discover_model_list)

    response = client.post(
        "/api/config/discover-models",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "provider": {
                "kind": "openai_compatible",
                "api_key_env": "OPENAI_API_KEY",
                "base_url": "https://example.com/v1",
                "compat_mode": "openai",
                "requires_api_key": True,
                "context_window": 65536,
            },
            "apiKey": "draft-secret",
        },
    )

    assert response.status_code == 200, response.json()
    assert seen["timeout"] == config_service._MODEL_DISCOVERY_DEFAULT_TIMEOUT_SECONDS


def test_config_workspace_model_discovery_caches_recent_failures(monkeypatch):
    calls = []
    events = []

    config_service._MODEL_DISCOVERY_NEGATIVE_CACHE.clear()
    monkeypatch.setattr(config_service, "_model_discovery_urls", lambda api_base: ["https://example.com/models"])
    monkeypatch.setattr(config_service, "record_runtime_scene_event", lambda *args, **kwargs: events.append((args, kwargs)))

    def fake_discover_model_url(url, *, headers, timeout):
        calls.append((url, timeout))
        return url, 404, 12, [], httpx.HTTPStatusError(
            "not found",
            request=httpx.Request("GET", url),
            response=httpx.Response(404, request=httpx.Request("GET", url)),
        )

    monkeypatch.setattr(config_service, "_discover_model_url", fake_discover_model_url)

    with pytest.raises(ValueError) as first_error:
        config_service._discover_openai_compatible_model_list(
            "https://example.com",
            api_key="secret",
            timeout=10,
            api_key_source="手动输入",
        )
    with pytest.raises(ValueError) as second_error:
        config_service._discover_openai_compatible_model_list(
            "https://example.com",
            api_key="secret",
            timeout=10,
            api_key_source="手动输入",
        )

    assert len(calls) == 1
    assert calls[0][1] == config_service._MODEL_DISCOVERY_DEFAULT_TIMEOUT_SECONDS
    assert str(first_error.value) == str(second_error.value)
    assert any(args[2] == "config.model_discovery.cached_failure" for args, _ in events)


def test_config_workspace_model_discovery_rejects_localhost(monkeypatch):
    public_config = copy.deepcopy(load_public_config())

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.post(
        "/api/config/discover-models",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "provider": {
                "kind": "openai_compatible",
                "api_key_env": "OPENAI_API_KEY",
                "base_url": "http://127.0.0.1:11434/v1",
                "compat_mode": "openai",
                "requires_api_key": True,
                "context_window": 65536,
            },
            "apiKey": "",
        },
    )

    assert response.status_code == 422
    assert "localhost" in response.json()["detail"] or "https" in response.json()["detail"]


def test_config_workspace_apply_rejects_stale_base_hash(monkeypatch):
    original = copy.deepcopy(load_public_config())
    # Normalize the fixture language: the stale-hash contrast below must not be
    # washed out when the live operator config already carries ui.language="en".
    original.setdefault("ui", {})["language"] = "zh"
    stale_hash = public_config_hash(original)
    external = copy.deepcopy(original)
    external["ui"]["language"] = "en"
    public_config = external

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    response = client.put(
        "/api/config/apply",
        json={
            "publicConfig": original,
            "draftMeta": {},
            "baseHash": stale_hash,
        },
    )

    assert response.status_code == 409
    assert "重新加载" in response.json()["detail"]


def test_config_workspace_apply_rejects_externally_rewritten_disk_config(monkeypatch, tmp_path):
    """Real-filesystem check: an external rewrite of the operator config
    (fresh mtime/size signature) must be caught by the real disk reload in
    the apply staleness gate, not only by a patched load_public_config symbol.
    """

    config_path = tmp_path / "config.toml"
    original = copy.deepcopy(load_public_config())
    original.setdefault("ui", {})["language"] = "zh"
    public_config_module.ensure_global_config_initialized(config_path)
    public_config_module.save_public_config(original, config_path)
    monkeypatch.setattr(public_config_module, "CONFIG_PATH", config_path)
    public_config_module._reset_public_config_cache()
    try:
        stale_hash = public_config_hash(original)

        # Simulate another process rewriting the file on the real filesystem.
        external = copy.deepcopy(original)
        external["ui"]["language"] = "en"
        public_config_module.save_public_config(external, config_path)

        response = client.put(
            "/api/config/apply",
            json={
                "publicConfig": original,
                "draftMeta": {},
                "baseHash": stale_hash,
            },
        )

        assert response.status_code == 409
        assert "重新加载" in response.json()["detail"]
    finally:
        public_config_module._reset_public_config_cache()


def test_llm_v2_migration_preview_route_projects_allowlisted_fields(monkeypatch):
    monkeypatch.setattr(
        provider_config_service,
        "preview_llm_v2_migration",
        lambda: {
            "previewId": "preview-a",
            "baseHash": "hash-a",
            "status": "READY",
            "providers": [
                {
                    "provider_id": "relay_a",
                    "label": "Relay A",
                    "service_class": "relay",
                    "vendor": "multi_model",
                    "driver": "openai",
                    "base_url": "https://relay.example/v1",
                    "credential_ref": "env:SECRET",
                    "credential_state": "configured",
                    "models": {"gpt-a": {"upstream_id": "gpt-a"}},
                }
            ],
            "modelRefMap": {"legacy": "relay_a/gpt-a"},
            "referenceImpact": {"liveReferenceCount": 1, "historicalReferenceCount": 2},
            "conflicts": [
                {
                    "code": "same_secret_different_reference",
                    "severity": "suggestion",
                    "proposedProviderId": "relay_a",
                    "credentialReferences": ["env:SECRET_A", "env:SECRET_B"],
                },
                {
                    "code": "provider_artifact_path_conflict",
                    "modelIds": ["model-a", "model-b"],
                    "artifactPath": "C:/private/sentinel-model.gguf",
                },
            ],
            "proposedPublicConfig": {"secret": "forbidden"},
        },
    )

    response = client.post("/api/config/migration/llm-v2/preview", json={})

    assert response.status_code == 200, response.text
    payload = response.json()
    assert set(payload) == {
        "baseHash",
        "conflicts",
        "modelRefMap",
        "previewId",
        "providers",
        "referenceImpact",
        "status",
    }
    assert set(payload["providers"][0]) == {
        "baseUrl",
        "credentialState",
        "driver",
        "label",
        "modelRefs",
        "providerId",
        "serviceClass",
        "vendor",
    }
    assert "SECRET" not in response.text
    assert "proposedPublicConfig" not in response.text
    assert payload["conflicts"] == [
        {
            "code": "same_secret_different_reference",
            "severity": "suggestion",
            "proposedProviderId": "relay_a",
        },
        {
            "code": "provider_artifact_path_conflict",
            "modelIds": ["model-a", "model-b"],
        },
    ]
    assert "sentinel-model.gguf" not in response.text


def test_llm_v2_migration_preview_route_passes_artifact_resolutions(monkeypatch) -> None:
    received: list[object] = []

    def fake_preview(*, artifact_resolutions=None):
        received.append(artifact_resolutions)
        return {
            "previewId": "preview-a",
            "baseHash": "hash-a",
            "status": "READY",
            "providers": [],
            "modelRefMap": {},
            "referenceImpact": {},
            "conflicts": [],
        }

    monkeypatch.setattr(provider_config_service, "preview_llm_v2_migration", fake_preview)

    empty = client.post("/api/config/migration/llm-v2/preview", json={})
    no_body = client.post("/api/config/migration/llm-v2/preview")
    resolutions = [
        {"modelId": "local-model", "decision": "preserve_upstream_id"},
        {
            "modelId": "remote-model",
            "decision": "split_deployment_artifact",
            "upstreamId": "remote-upstream",
        },
    ]
    resolved = client.post(
        "/api/config/migration/llm-v2/preview",
        json={"artifactResolutions": resolutions},
    )

    assert empty.status_code == 200, empty.text
    assert no_body.status_code == 200, no_body.text
    assert resolved.status_code == 200, resolved.text
    assert received == [None, None, resolutions]


@pytest.mark.parametrize(
    "payload",
    [
        {"unexpected": True},
        {
            "artifactResolutions": [
                {
                    "modelId": "model-a",
                    "decision": "preserve_upstream_id",
                    "unexpected": True,
                }
            ]
        },
        {"artifactResolutions": [{"modelId": "model-a", "decision": "unknown"}]},
        {
            "artifactResolutions": [
                {"modelId": "model-a", "decision": "split_deployment_artifact"}
            ]
        },
        {
            "artifactResolutions": [
                {
                    "modelId": "model-a",
                    "decision": "preserve_upstream_id",
                    "upstreamId": "forbidden",
                }
            ]
        },
    ],
)
def test_llm_v2_migration_preview_rejects_invalid_resolution_shapes(payload) -> None:
    response = client.post("/api/config/migration/llm-v2/preview", json=payload)
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("endpoint", "payload"),
    [
        (
            "/api/config/migration/llm-v2/preview",
            {
                "artifactResolutions": [
                    {
                        "modelId": "model-a",
                        "decision": "preserve_upstream_id",
                        "upstreamId": "sentinel-upstream-id",
                        "artifactPath": "C:/sentinel/private-model.gguf",
                        "credentialRef": "env:SENTINEL_CREDENTIAL_REF",
                        "secret": "sentinel-secret-value",
                        "Authorization": "Bearer sentinel-authorization",
                    }
                ]
            },
        ),
        (
            "/api/config/migration/llm-v2/apply",
            {
                "previewId": "preview-a",
                "baseHash": "hash-a",
                "artifactResolutions": [
                    {
                        "upstreamId": "sentinel-upstream-id",
                        "artifactPath": "C:/sentinel/private-model.gguf",
                        "credentialRef": "env:SENTINEL_CREDENTIAL_REF",
                        "secret": "sentinel-secret-value",
                        "Authorization": "Bearer sentinel-authorization",
                    }
                ],
            },
        ),
    ],
)
def test_llm_v2_migration_validation_errors_do_not_echo_request_input(
    endpoint: str,
    payload: dict,
) -> None:
    response = client.post(endpoint, json=payload)

    assert response.status_code == 422
    errors = response.json()["detail"]
    assert errors
    assert all(set(error) <= {"loc", "type", "msg"} for error in errors)
    for forbidden in (
        "sentinel-upstream-id",
        "private-model.gguf",
        "SENTINEL_CREDENTIAL_REF",
        "sentinel-secret-value",
        "sentinel-authorization",
        "artifactPath",
        "credentialRef",
        "Authorization",
    ):
        assert forbidden not in response.text


@pytest.mark.parametrize(
    ("error", "resolutions"),
    [
        (
            "duplicate artifact resolution modelId",
            [
                {"modelId": "model-a", "decision": "preserve_upstream_id"},
                {"modelId": "model-a", "decision": "preserve_upstream_id"},
            ],
        ),
        (
            "unknown artifact resolution modelId",
            [{"modelId": "unknown-model", "decision": "preserve_upstream_id"}],
        ),
    ],
)
def test_llm_v2_migration_preview_maps_resolution_value_errors_to_422(
    monkeypatch,
    error: str,
    resolutions: list[dict],
) -> None:
    monkeypatch.setattr(
        provider_config_service,
        "preview_llm_v2_migration",
        lambda **_kwargs: (_ for _ in ()).throw(ValueError(error)),
    )

    response = client.post(
        "/api/config/migration/llm-v2/preview",
        json={"artifactResolutions": resolutions},
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    "upstream_id",
    ["file:///srv/models/sentinel-model", "~/models/sentinel-model"],
)
def test_llm_v2_migration_preview_rejects_path_like_split_upstream_id_without_echo(
    monkeypatch,
    upstream_id: str,
) -> None:
    monkeypatch.setattr(
        provider_config_service,
        "load_public_config",
        lambda: {
            "llm": {
                "schema_version": 1,
                "model_library": {
                    "local-model": {
                        "model": r"C:\private\artifact.gguf",
                        "provider": {
                            "kind": "local",
                            "base_url": "http://127.0.0.1:8080/v1",
                        },
                    }
                },
            }
        },
    )

    response = client.post(
        "/api/config/migration/llm-v2/preview",
        json={
            "artifactResolutions": [
                {
                    "modelId": "local-model",
                    "decision": "split_deployment_artifact",
                    "upstreamId": upstream_id,
                }
            ]
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == {
        "code": "migration_request_rejected",
        "errorType": "ValueError",
    }
    assert "sentinel-model" not in response.text


@pytest.mark.parametrize(
    ("service_name", "endpoint", "payload", "exception", "status_code", "code"),
    [
        (
            "preview_llm_v2_migration",
            "/api/config/migration/llm-v2/preview",
            {},
            ValueError("preview sentinel Authorization C:/private/model.gguf"),
            422,
            "migration_request_rejected",
        ),
        (
            "apply_llm_v2_migration",
            "/api/config/migration/llm-v2/apply",
            {"previewId": "preview-a", "baseHash": "hash-a"},
            ValueError("stale config hash apply sentinel secret"),
            409,
            "migration_state_conflict",
        ),
        (
            "rollback_llm_v2_migration",
            "/api/config/migration/llm-v2/migration-a/rollback",
            {"migrationId": "migration-a", "baseHash": "hash-a"},
            RuntimeError("rollback sentinel credentialRef upstreamId"),
            422,
            "migration_request_rejected",
        ),
    ],
)
def test_llm_v2_migration_routes_project_safe_stable_errors(
    monkeypatch,
    service_name: str,
    endpoint: str,
    payload: dict,
    exception: Exception,
    status_code: int,
    code: str,
) -> None:
    monkeypatch.setattr(
        provider_config_service,
        service_name,
        lambda **_kwargs: (_ for _ in ()).throw(exception),
    )

    response = client.post(endpoint, json=payload)

    assert response.status_code == status_code
    assert response.json()["detail"] == {
        "code": code,
        "errorType": type(exception).__name__,
    }
    for forbidden in (
        "sentinel",
        "Authorization",
        "private/model.gguf",
        "secret",
        "credentialRef",
        "upstreamId",
    ):
        assert forbidden not in response.text


def test_llm_v2_migration_reference_conflict_keeps_safe_409_impact(monkeypatch) -> None:
    impact = {
        "modelId": "provider/model-a",
        "liveReferenceCount": 2,
        "historicalReferenceCount": 1,
        "artifactPath": "C:/private/sentinel.gguf",
        "secret": "sentinel-secret",
    }
    monkeypatch.setattr(
        provider_config_service,
        "apply_llm_v2_migration",
        lambda **_kwargs: (_ for _ in ()).throw(ModelReferenceConflictError(impact)),
    )

    response = client.post(
        "/api/config/migration/llm-v2/apply",
        json={"previewId": "preview-a", "baseHash": "hash-a"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "migration_reference_conflict",
        "errorType": "ModelReferenceConflictError",
        "referenceImpact": {
            "modelId": "provider/model-a",
            "liveReferenceCount": 2,
            "historicalReferenceCount": 1,
            "liveReferences": [],
            "historicalReferences": [],
        },
    }
    assert "sentinel" not in response.text


def test_llm_v2_migration_apply_requires_preview_and_hash() -> None:
    response = client.post("/api/config/migration/llm-v2/apply", json={})
    assert response.status_code == 422


@pytest.mark.parametrize("extra_field", ["artifactResolutions", "override", "bypass"])
def test_llm_v2_migration_apply_rejects_bypass_fields(extra_field: str) -> None:
    response = client.post(
        "/api/config/migration/llm-v2/apply",
        json={"previewId": "preview-a", "baseHash": "hash-a", extra_field: True},
    )

    assert response.status_code == 422


def test_llm_v2_migration_apply_maps_stale_hash_to_conflict(monkeypatch) -> None:
    monkeypatch.setattr(
        provider_config_service,
        "apply_llm_v2_migration",
        lambda **_kwargs: (_ for _ in ()).throw(ValueError("stale config hash")),
    )
    response = client.post(
        "/api/config/migration/llm-v2/apply",
        json={"previewId": "preview-a", "baseHash": "stale"},
    )
    assert response.status_code == 409


def test_llm_v2_migration_rollback_requires_matching_id_and_hash(monkeypatch) -> None:
    monkeypatch.setattr(
        provider_config_service,
        "rollback_llm_v2_migration",
        lambda **kwargs: {"migrationId": kwargs["migration_id"], "status": "rolled_back", "hash": "old"},
    )
    mismatch = client.post(
        "/api/config/migration/llm-v2/migration-a/rollback",
        json={"migrationId": "migration-b", "baseHash": "hash-a"},
    )
    assert mismatch.status_code == 409
    response = client.post(
        "/api/config/migration/llm-v2/migration-a/rollback",
        json={"migrationId": "migration-a", "baseHash": "hash-a"},
    )
    assert response.status_code == 200


@pytest.mark.parametrize("exception_type", [RuntimeError, ValueError])
def test_llm_v2_migration_rollback_failure_emits_bounded_event(monkeypatch, exception_type) -> None:
    events = []
    monkeypatch.setattr(
        provider_config_service,
        "rollback_v1_to_v2",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(exception_type("secret-token raw rollback")),
    )
    monkeypatch.setattr(
        provider_config_service,
        "_record_migration_event",
        lambda event_code, *, outcome, fields: events.append((event_code, outcome, fields)),
    )

    response = client.post(
        "/api/config/migration/llm-v2/migration-a/rollback",
        json={"migrationId": "migration-a", "baseHash": "hash-a"},
    )

    assert response.status_code == 422
    assert "secret-token" not in response.text
    assert events == [
        (
            "config.schema.migration_rolled_back",
            "failed",
            {
                "migrationId": "migration-a",
                "phase": "rollback",
                "errorType": exception_type.__name__,
                "elapsedMs": events[0][2]["elapsedMs"],
            },
        )
    ]
    assert set(events[0][2]) == {"migrationId", "phase", "errorType", "elapsedMs"}


def test_config_workspace_apply_persists_changes_and_pending_env(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    _ensure_preset_model(public_config, "deepseek_v4_pro")
    # Normalize the fixture language: ui.language's only legitimate writer is
    # the dedicated language endpoint, and the whole-config apply guard restores
    # whatever the stored config carries. Pinning "en" here keeps this test's
    # focus (env var writes) independent of the live operator config's language.
    public_config.setdefault("ui", {})["language"] = "en"
    writes = []
    deletes = []
    reloads = []
    scene_events = []

    def fake_load_public_config():
        return copy.deepcopy(public_config)

    def fake_save_public_config(updated_public_config):
        public_config.clear()
        public_config.update(copy.deepcopy(updated_public_config))

    monkeypatch.setattr(config_service, "load_public_config", fake_load_public_config)
    monkeypatch.setattr(config_service, "save_public_config", fake_save_public_config)
    monkeypatch.setattr(config_service, "_set_user_env_var", lambda name, value: writes.append((name, value)))
    monkeypatch.setattr(config_service, "_delete_user_env_var", lambda name: deletes.append(name))
    monkeypatch.setattr(
        config_service,
        "reload_config",
        lambda config_path=None: reloads.append((config_path, copy.deepcopy(public_config)))
        or config_service.build_effective_config(public_config),
    )
    monkeypatch.setattr(config_service, "_record_config_scene_event", lambda *args, **kwargs: scene_events.append((args, kwargs)))

    payload = copy.deepcopy(public_config)
    payload.setdefault("ui", {})["language"] = "en"

    draft_response = client.post(
        "/api/config/draft/update-model",
        json={
            "publicConfig": payload,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelId": "deepseek_v4_pro",
            "provider": payload["llm"]["model_library"]["deepseek_v4_pro"]["provider"],
            "model": "deepseek-v4-pro",
            "label": "DeepSeek V4 Pro",
            "details": payload["llm"]["model_library"]["deepseek_v4_pro"],
            "apiKeyEnv": "VIBELUTION_LLM_DEEPSEEK_V4_PRO_API_KEY",
            "apiKey": "draft-secret",
        },
    )

    assert draft_response.status_code == 200
    draft_payload = draft_response.json()

    response = client.put(
        "/api/config/apply",
        json={
            "publicConfig": draft_payload["publicConfig"],
            "draftMeta": draft_payload["draftMeta"],
            "baseHash": public_config_hash(public_config),
        },
    )

    assert response.status_code == 200
    persisted = response.json()
    assert public_config["ui"]["language"] == "en"
    assert writes == [("VIBELUTION_LLM_MODEL_DEEPSEEK_V4_PRO_API_KEY", "draft-secret")]
    assert deletes == []
    assert persisted["baseHash"] == persisted["hash"]
    assert len(reloads) == 1
    assert reloads[0][0] == str(config_service.CONFIG_PATH)
    assert reloads[0][1]["ui"]["language"] == "en"
    applied_event = scene_events[-1][1]["fields"]
    assert applied_event["runtimeConfigReloaded"] is True
    assert applied_event["primaryProviderKind"]
    assert applied_event["primaryTransport"]
    assert applied_event["primaryModel"] == config_service.build_effective_config(public_config).llm.get_profile(role="primary").model


def test_config_workspace_apply_deletes_removed_model_key(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config["llm"]["model_library"]["custom_relay"] = {
        "provider": {
            "kind": "openai_compatible",
            "api_key_env": "OPENAI_API_KEY",
            "base_url": "https://relay.example.com/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 65536,
        },
        "model": "custom-gpt",
        "label": "Custom Relay",
        "api_key_env": "VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY",
    }
    writes = []
    deletes = []

    def fake_load_public_config():
        return copy.deepcopy(public_config)

    def fake_save_public_config(updated_public_config):
        public_config.clear()
        public_config.update(copy.deepcopy(updated_public_config))

    monkeypatch.setattr(config_service, "load_public_config", fake_load_public_config)
    monkeypatch.setattr(config_service, "save_public_config", fake_save_public_config)
    monkeypatch.setattr(config_service, "_set_user_env_var", lambda name, value: writes.append((name, value)))
    monkeypatch.setattr(config_service, "_delete_user_env_var", lambda name: deletes.append(name))
    monkeypatch.setattr(
        config_service,
        "reload_config",
        lambda config_path=None: config_service.build_effective_config(public_config),
    )
    monkeypatch.setattr(config_service, "_record_config_scene_event", lambda *args, **kwargs: None)

    draft_response = client.post(
        "/api/config/draft/delete-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelId": "custom_relay",
        },
    )
    assert draft_response.status_code == 200, draft_response.json()

    response = client.put(
        "/api/config/apply",
        json={
            "publicConfig": draft_response.json()["publicConfig"],
            "draftMeta": draft_response.json()["draftMeta"],
            "baseHash": public_config_hash(public_config),
        },
    )

    assert response.status_code == 200, response.json()
    assert writes == []
    assert deletes == ["VIBELUTION_LLM_MODEL_CUSTOM_RELAY_API_KEY"]
    assert "custom_relay" not in public_config["llm"]["model_library"]


def test_config_workspace_apply_rejects_missing_git_commit_model(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    _ensure_preset_model(public_config, "deepseek_v4_pro")
    public_config["llm"]["model_library"]["git_commit_model"] = copy.deepcopy(
        public_config["llm"]["model_library"]["deepseek_v4_pro"]
    )
    public_config.setdefault("git", {})["commit_message_model_ref"] = "git_commit_model"
    payload = copy.deepcopy(public_config)
    payload["llm"]["model_library"].pop("git_commit_model", None)
    scene_events = []

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(config_service, "save_public_config", lambda updated: pytest.fail("invalid config should not be saved"))
    monkeypatch.setattr(
        config_service,
        "_record_config_scene_event",
        lambda phase, event_code, **kwargs: scene_events.append((phase, event_code, kwargs)),
    )

    response = client.put(
        "/api/config/apply",
        json={
            "publicConfig": payload,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
        },
    )

    assert response.status_code == 422
    assert "unknown Git commit message model" in response.json()["detail"]
    assert scene_events[-1][1] == "config.git_commit_model_ref.rejected"


def test_config_workspace_apply_rejects_invalid_git_commit_prompt(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    payload = copy.deepcopy(public_config)
    payload.setdefault("git", {})["commit_message_prompt"] = "Summary only: {summary}"
    scene_events = []

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(config_service, "save_public_config", lambda updated: pytest.fail("invalid config should not be saved"))
    monkeypatch.setattr(
        config_service,
        "_record_config_scene_event",
        lambda phase, event_code, **kwargs: scene_events.append((phase, event_code, kwargs)),
    )

    response = client.put(
        "/api/config/apply",
        json={
            "publicConfig": payload,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
        },
    )

    assert response.status_code == 422
    assert "{files}" in response.json()["detail"]
    assert "{diff}" in response.json()["detail"]
    assert scene_events[-1][1] == "config.git_commit_prompt.rejected"


def test_config_workspace_apply_ignores_forged_pending_env(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    writes = []

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(config_service, "save_public_config", lambda updated: None)
    monkeypatch.setattr(config_service, "_set_user_env_var", lambda name, value: writes.append((name, value)))

    response = client.put(
        "/api/config/apply",
        json={
            "publicConfig": public_config,
            "draftMeta": {
                "pending_api_keys": {"VIBELUTION_LLM_DEEPSEEK_V4_PRO_API_KEY": "forged-secret"},
                "pending_cleared_api_keys": [],
            },
            "baseHash": public_config_hash(public_config),
        },
    )

    assert response.status_code == 200
    assert writes == []


def test_config_and_evolution_share_intake_mode(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config.setdefault("evolution", {})["intake_mode"] = "auto"

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(workbench_contract_service, "load_public_config", lambda: copy.deepcopy(public_config))

    config_response = client.get("/api/config/public")
    overview_response = client.get("/api/evolution/overview")

    assert config_response.status_code == 200
    assert overview_response.status_code == 200
    assert config_response.json()["intakeMode"] == "auto"
    assert overview_response.json()["intakeMode"] == "auto"


def test_chat_disable_redirects_home_contract_to_evolution(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    agent_cfg = public_config.setdefault("agent", {})
    modes_cfg = agent_cfg.setdefault("modes", {})
    modes_cfg["chat_enabled"] = False
    modes_cfg["self_evolution_enabled"] = True
    modes_cfg["supervised_evolution_enabled"] = True
    modes_cfg["default_shell_mode"] = "chat"
    public_config.setdefault("evolution", {})["enabled"] = True

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(runtime_service, "load_public_config", lambda: copy.deepcopy(public_config))

    config_response = client.get("/api/config/public")
    runtime_response = client.get("/api/runtime/summary")

    assert config_response.status_code == 200
    assert runtime_response.status_code == 200

    config_payload = config_response.json()
    runtime_payload = runtime_response.json()

    assert config_payload["defaultRoute"] == "/self-evolution"
    assert runtime_payload["defaultRoute"] == "/self-evolution"
    assert config_payload["defaultMode"] == "self_evolution"
    assert runtime_payload["mode"] == "self_evolution"
    assert config_payload["domainAvailability"]["chat"] is False
    assert config_payload["domainAvailability"]["evolution"] is True
    assert runtime_payload["domainAvailability"]["chat"] is False
    assert runtime_payload["domainAvailability"]["evolution"] is True


def test_updating_intake_mode_refreshes_config_and_evolution(monkeypatch):
    public_config = copy.deepcopy(load_public_config())

    def fake_load_public_config():
        return copy.deepcopy(public_config)

    def fake_save_public_config(updated_public_config):
        public_config.clear()
        public_config.update(copy.deepcopy(updated_public_config))

    monkeypatch.setattr(config_service, "load_public_config", fake_load_public_config)
    monkeypatch.setattr(config_service, "save_public_config", fake_save_public_config)
    monkeypatch.setattr(workbench_contract_service, "load_public_config", fake_load_public_config)

    update_response = client.put("/api/config/intake-mode", json={"intakeMode": "auto"})
    config_response = client.get("/api/config/public")
    overview_response = client.get("/api/evolution/overview")

    assert update_response.status_code == 200
    assert config_response.status_code == 200
    assert overview_response.status_code == 200
    assert update_response.json()["intakeMode"] == "auto"
    assert config_response.json()["intakeMode"] == "auto"
    assert overview_response.json()["intakeMode"] == "auto"


def test_updating_language_refreshes_config_summary(monkeypatch):
    public_config = copy.deepcopy(load_public_config())
    public_config.setdefault("ui", {})["language"] = "zh"

    def fake_load_public_config():
        return copy.deepcopy(public_config)

    def fake_save_public_config(updated_public_config, **_kwargs):
        # update_language 走显式 override 落盘，替身需接受 ui_language_override。
        public_config.clear()
        public_config.update(copy.deepcopy(updated_public_config))

    monkeypatch.setattr(config_service, "load_public_config", fake_load_public_config)
    monkeypatch.setattr(config_service, "save_public_config", fake_save_public_config)
    monkeypatch.setattr("core.web.services.i18n.get_public_config_snapshot", fake_load_public_config)

    update_response = client.put("/api/config/language", json={"language": "en"})
    config_response = client.get("/api/config/public")

    assert update_response.status_code == 200
    assert config_response.status_code == 200
    assert update_response.json()["language"] == "en"
    assert config_response.json()["language"] == "en"


def test_provider_merge_routes_forward_strict_payloads(monkeypatch) -> None:
    monkeypatch.setattr(
        provider_config_service,
        "preview_duplicate_provider_merge",
        lambda **kwargs: {"status": "READY", **kwargs},
    )
    monkeypatch.setattr(
        provider_config_service,
        "apply_duplicate_provider_merge",
        lambda **kwargs: {"status": "applied", "migrationId": "merge-1", **kwargs},
    )
    monkeypatch.setattr(
        provider_config_service,
        "rollback_duplicate_provider_merge",
        lambda **kwargs: {"status": "rolled_back", **kwargs},
    )

    preview = client.post(
        "/api/config/migration/providers/merge/preview",
        json={
            "canonicalProviderId": "ai-pixel",
            "duplicateProviderIds": ["ai-pixel-copy"],
            "credentialDecisions": {"ai-pixel-copy": "use_canonical"},
        },
    )
    applied = client.post(
        "/api/config/migration/providers/merge/apply",
        json={"previewId": "preview-1", "baseHash": "hash-1", "confirmed": True},
    )
    rolled_back = client.post(
        "/api/config/migration/providers/merge/merge-1/rollback",
        json={"migrationId": "merge-1", "baseHash": "hash-2"},
    )

    assert preview.status_code == 200
    assert preview.json()["credential_decisions"] == {"ai-pixel-copy": "use_canonical"}
    assert applied.status_code == 200
    assert applied.json()["confirmed"] is True
    assert rolled_back.status_code == 200
    assert rolled_back.json()["status"] == "rolled_back"


def test_provider_merge_preview_rejects_unknown_fields() -> None:
    response = client.post(
        "/api/config/migration/providers/merge/preview",
        json={
            "canonicalProviderId": "ai-pixel",
            "duplicateProviderIds": ["ai-pixel-copy"],
            "credentialDecisions": {},
            "apiKey": "must-not-be-accepted",
        },
    )

    assert response.status_code == 422
    assert "must-not-be-accepted" not in response.text


# ---------------------------------------------------------------------------
# B 线回归：cleared 名单跨重启有界信任、apply 单 env 写失败不中断、验证摘要
# 只认结构化状态码、LLM 探测异常 scene 事件脱敏。
# ---------------------------------------------------------------------------


def test_config_workspace_apply_trusts_cleared_env_names_across_restart(monkeypatch):
    # 后端在 UI 清除与 apply 之间重启后，_PENDING_CLEAR_ENVS 进程注册已丢失；
    # draft_meta 携带的 cleared 名单经黑名单/格式/前缀校验后仍须执行 HKCU 删除。
    public_config = copy.deepcopy(load_public_config())
    _ensure_preset_model(public_config, "deepseek_v4_pro")
    cleared_env = "VIBELUTION_LLM_MODEL_DEEPSEEK_V4_PRO_API_KEY"
    writes = []
    deletes = []
    scene_events = []

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(config_service, "save_public_config", lambda updated: None)
    monkeypatch.setattr(
        config_service,
        "reload_config",
        lambda config_path=None: config_service.build_effective_config(public_config),
    )
    monkeypatch.setattr(config_service, "_set_user_env_var", lambda name, value: writes.append(name))
    monkeypatch.setattr(config_service, "_delete_user_env_var", lambda name: deletes.append(name))
    monkeypatch.setattr(
        config_service,
        "_record_config_scene_event",
        lambda *args, **kwargs: scene_events.append((args, kwargs)),
    )
    # 模拟进程重启：进程内注册清空，draft_meta 仍携带 cleared 名单。
    config_service._PENDING_CLEAR_ENVS.clear()

    normalized = config_service._normalize_draft_meta({"pending_cleared_api_keys": [cleared_env]})
    assert normalized["pending_cleared_api_keys"] == [cleared_env]

    response = client.put(
        "/api/config/apply",
        json={
            "publicConfig": public_config,
            "draftMeta": {"pending_cleared_api_keys": [cleared_env]},
            "baseHash": public_config_hash(public_config),
        },
    )

    assert response.status_code == 200
    assert deletes == [cleared_env]
    assert writes == []
    assert response.json()["envWriteFailureCount"] == 0


def test_config_workspace_apply_drops_forged_cleared_env_names(monkeypatch):
    # 有界信任边界：黑名单（PATH）、未认可前缀（RANDOM_ENV）与小写格式名被
    # validate_llm_api_key_env 丢弃；认可前缀名单最多保留 32 个。
    public_config = copy.deepcopy(load_public_config())
    deletes = []

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(config_service, "save_public_config", lambda updated: None)
    monkeypatch.setattr(
        config_service,
        "reload_config",
        lambda config_path=None: config_service.build_effective_config(public_config),
    )
    monkeypatch.setattr(config_service, "_delete_user_env_var", lambda name: deletes.append(name))

    valid_names = [f"VIBELUTION_LLM_FORGED_{index}_API_KEY" for index in range(40)]
    response = client.put(
        "/api/config/apply",
        json={
            "publicConfig": public_config,
            "draftMeta": {
                "pending_cleared_api_keys": ["PATH", "lowercase_key", "RANDOM_ENV"] + valid_names,
            },
            "baseHash": public_config_hash(public_config),
        },
    )

    assert response.status_code == 200
    assert deletes == valid_names[:32]


def test_config_workspace_apply_reports_env_write_failures_without_aborting(monkeypatch):
    # 单个 env 写失败不中断整个 apply（config.toml 已保存的事实保持）：失败
    # 清单进 apply 响应，scene 事件只记 env 名与错误类别，其余 env 正常写入，
    # 失败条目的 pending token 保留等待下次 apply 重试。
    public_config = copy.deepcopy(load_public_config())
    _ensure_preset_model(public_config, "deepseek_v4_pro")
    failing_env = "VIBELUTION_LLM_MODEL_DEEPSEEK_V4_PRO_API_KEY"
    healthy_env = "VIBELUTION_LLM_MODEL_RELAY_GPT_5_6_LUNA_API_KEY"
    cleared_env = "VIBELUTION_LLM_APPLY_FAIL_CLEAR_API_KEY"
    writes = []
    deletes = []
    scene_events = []

    def fake_set_user_env_var(name, value):
        if name == failing_env:
            raise OSError("registry write denied")
        writes.append(name)

    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))
    monkeypatch.setattr(config_service, "save_public_config", lambda updated: None)
    monkeypatch.setattr(
        config_service,
        "reload_config",
        lambda config_path=None: config_service.build_effective_config(public_config),
    )
    monkeypatch.setattr(config_service, "_set_user_env_var", fake_set_user_env_var)
    monkeypatch.setattr(config_service, "_delete_user_env_var", lambda name: deletes.append(name))
    monkeypatch.setattr(
        config_service,
        "_record_config_scene_event",
        lambda *args, **kwargs: scene_events.append((args, kwargs)),
    )

    draft_meta = config_service._with_pending_api_key({}, failing_env, "failing-secret-value")
    draft_meta = config_service._with_pending_api_key(draft_meta, healthy_env, "healthy-secret-value")
    draft_meta = config_service._with_cleared_api_key(draft_meta, cleared_env)

    response = client.put(
        "/api/config/apply",
        json={
            "publicConfig": public_config,
            "draftMeta": draft_meta,
            "baseHash": public_config_hash(public_config),
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert writes == [healthy_env]
    assert deletes == [cleared_env]
    assert payload["envWriteFailureCount"] == 1
    assert payload["envWriteFailures"] == [
        {"env": failing_env, "operation": "write", "errorType": "OSError"}
    ]

    failure_events = [
        (args, kwargs)
        for args, kwargs in scene_events
        if len(args) >= 2 and args[1] == "config.workspace.apply_env_write_failed"
    ]
    assert len(failure_events) == 1
    fields = failure_events[0][1]["fields"]
    assert fields == {"envName": failing_env, "operation": "write", "errorType": "OSError"}
    # 失败条目的 pending token 未被丢弃：下次 apply 可重试同一写入。
    assert (
        config_service._resolve_pending_api_key(
            failing_env, draft_meta["pending_api_keys"][failing_env]
        )
        is not None
    )
    assert "failing-secret-value" not in json.dumps(scene_events)


def test_model_verification_does_not_treat_model_name_digits_as_http_status() -> None:
    verification = config_service._model_verification_summary(
        {"ok": False, "message": "model gpt-403-turbo is unknown"}
    )
    assert verification["status"] == "failed"
    assert verification["http_status"] is None
    assert verification["error_type"] != "auth_failed"


def test_model_verification_reads_structured_http_status_only() -> None:
    structured = config_service._model_verification_summary(
        {"ok": False, "message": "provider request failed with HTTP 401"}
    )
    assert structured["http_status"] == 401
    assert structured["error_type"] == "auth_failed"

    request_id = config_service._model_verification_summary(
        {"ok": False, "message": "upstream rejected request id 4013"}
    )
    assert request_id["http_status"] is None
    assert request_id["error_type"] != "auth_failed"


def test_config_llm_test_failure_scene_event_redacts_api_key(monkeypatch):
    # 探测异常路径的 scene 事件不得携带密钥值：str(exc) 必须经
    # redact_llm_probe_error（api_key 精确替换 + Bearer 形态兜底）。
    public_config = copy.deepcopy(load_public_config())
    _ensure_preset_model(public_config, "deepseek_v4_pro")
    deepseek_env = public_config["llm"]["model_library"]["deepseek_v4_pro"]["api_key_env"]
    public_config["llm"]["profiles"]["subagent_explorer"] = {
        "model_ref": "deepseek_v4_pro",
        "overrides": {},
    }
    secret_value = "sk-draft-secret-123456"
    monkeypatch.delenv(deepseek_env, raising=False)
    monkeypatch.setattr(config_service, "load_public_config", lambda: copy.deepcopy(public_config))

    def exploding_probe(provider, profile, api_key=None):
        raise RuntimeError(f"upstream refused Authorization: Bearer {api_key}")

    monkeypatch.setattr("config.public_config._probe_llm_runtime", exploding_probe)

    draft_response = client.post(
        "/api/config/draft/update-model",
        json={
            "publicConfig": public_config,
            "draftMeta": {},
            "baseHash": public_config_hash(public_config),
            "modelId": "deepseek_v4_pro",
            "provider": public_config["llm"]["model_library"]["deepseek_v4_pro"]["provider"],
            "model": "deepseek-v4-pro",
            "label": "DeepSeek V4 Pro",
            "details": public_config["llm"]["model_library"]["deepseek_v4_pro"],
            "apiKeyEnv": deepseek_env,
            "apiKey": secret_value,
        },
    )
    assert draft_response.status_code == 200
    draft_payload = draft_response.json()

    scene_events = []
    monkeypatch.setattr(
        config_service,
        "_record_config_scene_event",
        lambda *args, **kwargs: scene_events.append((args, kwargs)),
    )

    response = client.post(
        "/api/config/test-llm",
        json={
            "publicConfig": draft_payload["publicConfig"],
            "draftMeta": draft_payload["draftMeta"],
            "profileId": "subagent_explorer",
        },
    )
    assert response.status_code == 422

    failed_events = [
        (args, kwargs)
        for args, kwargs in scene_events
        if len(args) >= 2 and args[1] == "config.llm_test.failed"
    ]
    assert len(failed_events) == 1
    fields = failed_events[0][1]["fields"]
    assert secret_value not in json.dumps(scene_events)
    assert secret_value not in fields["error"]
    assert "[redacted]" in fields["error"]
