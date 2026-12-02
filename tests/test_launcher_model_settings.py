"""The Launcher can edit model configuration without a Workbench runtime."""

from __future__ import annotations

import copy
import socket
import tomllib
import traceback
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from config import public_config
from config.toml_writer import dumps_public_config
from core.launcher.app import create_launcher_app, launcher_service
from core.launcher import lifecycle_action_dispatcher, model_settings
from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
from core.web.services import config_service, provider_config_service


_ENDPOINT = "/api/launcher/settings/models"
_BASE_URL = "http://127.0.0.1"
_PRIVATE_VALUE = "test-private-config-marker"
_KEY = "test-private-api-credential"
_ENV = "VIBELUTION_LLM_PROVIDER_NEW_RELAY_API_KEY"
_SAVED_ENV = "VIBELUTION_LLM_PROVIDER_PIXEL_RELAY_API_KEY"
_SAVED_KEY = "test-saved-provider-credential"


@pytest.fixture
def standalone_config(tmp_path, monkeypatch):
    fixture = Path(__file__).parent / "fixtures/config/llm_schema_v2_provider.toml"
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        fixture.read_text(encoding="utf-8")
        + f'\n[other_settings]\nprivate_value = "{_PRIVATE_VALUE}"\n\n[ui]\nlanguage = "zh"\n'
        + '\n[git]\ncommit_message_profile = "primary"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("VIBELUTION_CONFIG_PATH", str(config_path))
    monkeypatch.setattr(public_config, "CONFIG_PATH", config_path)
    monkeypatch.setattr(public_config, "_RESOLVED_DEFAULT_PATHS", {})
    monkeypatch.setattr(public_config, "_PUBLIC_CONFIG_CACHE", {})
    monkeypatch.setattr(public_config, "_PUBLIC_CONFIG_SNAPSHOT", None)
    monkeypatch.setattr(config_service, "CONFIG_PATH", config_path)
    monkeypatch.setattr(config_service, "MODEL_REFERENCE_PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(config_service, "_PENDING_API_KEY_SECRETS", {})
    monkeypatch.setattr(config_service, "reload_config", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(config_service, "_record_config_scene_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(provider_config_service, "record_runtime_scene_event", lambda *_args, **_kwargs: None)

    attempted_effects = []

    def unexpected_effect(*_args, **_kwargs):
        attempted_effects.append("".join(traceback.format_stack(limit=30)))
        raise AssertionError("model config read and save must stay independent of the runtime and network")

    monkeypatch.setattr(socket, "getaddrinfo", unexpected_effect)
    monkeypatch.setattr(socket, "create_connection", unexpected_effect)
    monkeypatch.setattr(launcher_service, "ensure_daemon_running", unexpected_effect)
    monkeypatch.setattr(lifecycle_action_dispatcher, "dispatch_runtime_effect_intent", unexpected_effect)
    monkeypatch.setattr(config_service, "_delete_user_env_var", unexpected_effect)
    monkeypatch.setattr(config_service, "_set_user_env_var", unexpected_effect)
    monkeypatch.setattr(config_service, "inspect_public_config", unexpected_effect)
    app = create_launcher_app()
    with TestClient(app, base_url=_BASE_URL, headers={CONTROL_TOKEN_HEADER: get_control_token()}) as client:
        yield client, config_path
    if attempted_effects:
        pytest.fail("".join(attempted_effects))


def _action(client, action, *, body=None, **identities):
    request = {"action": action, **identities}
    if body is not None:
        request["body"] = body
    return client.post(_ENDPOINT, json=request)


def _workspace(client):
    response = _action(client, "workspace")
    assert response.status_code == 200, response.text
    return response.json()


def _draft(workspace):
    return {
        "publicConfig": copy.deepcopy(workspace["publicConfig"]),
        "baseConfig": workspace["publicConfig"],
        "baseHash": workspace["baseHash"],
        "draftMeta": workspace["draftMeta"],
    }


def test_launcher_model_workspace_and_save_use_the_operator_file_without_the_runtime(standalone_config):
    client, config_path = standalone_config
    original = config_path.read_bytes()
    workspace = _workspace(client)
    assert config_path.read_bytes() == original
    assert set(workspace["publicConfig"]) == {"llm"}
    assert workspace["language"] == "zh"
    assert workspace["rawToml"] == workspace["configPath"] == ""
    assert _PRIVATE_VALUE not in str(workspace)
    assert str(config_path) not in str(workspace)
    assert workspace["modelCatalog"]["providers"]["pixel_relay"]["models"]

    draft = _draft(workspace)
    draft["publicConfig"]["llm"]["providers"]["pixel_relay"]["label"] = "Updated from Launcher"
    preview = _action(client, "preview", body=draft)
    assert preview.status_code == 200, preview.text
    assert preview.json()["baseHash"] == workspace["baseHash"]
    assert preview.json()["hash"] != workspace["hash"]
    assert config_path.read_bytes() == original

    applied = _action(client, "apply", body=draft)
    assert applied.status_code == 200, applied.text
    assert applied.json()["baseHash"] == applied.json()["hash"]
    assert _PRIVATE_VALUE not in applied.text
    persisted = public_config.load_public_config(config_path)
    assert persisted["llm"]["providers"]["pixel_relay"]["label"] == "Updated from Launcher"
    previous_tables = tomllib.loads(original.decode("utf-8"))
    saved_tables = tomllib.loads(config_path.read_text(encoding="utf-8"))
    previous_tables.pop("llm")
    saved_tables.pop("llm")
    assert saved_tables == previous_tables


def test_launcher_model_settings_rejects_unauthorized_and_redacts_validation_errors(standalone_config):
    client, _ = standalone_config
    missing_token = client.post(
        _ENDPOINT, json={"action": "workspace"}, headers={CONTROL_TOKEN_HEADER: ""},
    )
    assert missing_token.status_code == 403
    untrusted_origin = client.post(
        _ENDPOINT, json={"action": "workspace"}, headers={"Origin": "https://untrusted.example"},
    )
    assert untrusted_origin.status_code == 403
    malformed_requests = [
        {"action": "workspace", "extra": _KEY},
        {"action": "addProvider", "body": {"providerId": [_KEY]}},
        {"action": "preview", "body": {"draftMeta": {"unexpected": _KEY}}},
        {"action": "testDecisionModel", "body": {"baseUrl": _KEY, "modelId": "test"}},
    ]
    for request in malformed_requests:
        response = client.post(_ENDPOINT, json=request)
        assert response.status_code == 422, response.text
        assert _KEY not in response.text


def test_launcher_model_workspace_rejects_credentials_in_manually_edited_endpoint(standalone_config):
    client, config_path = standalone_config
    original = config_path.read_text(encoding="utf-8")
    config_path.write_text(
        original.replace("https://relay.example/v1", f"https://user:{_KEY}@relay.example/v1?api_key={_KEY}"),
        encoding="utf-8",
    )
    response = _action(client, "workspace")
    assert response.status_code == 422, response.text
    assert _KEY not in response.text


def test_launcher_model_settings_rejects_non_llm_roots_and_forged_env_metadata(standalone_config):
    client, config_path = standalone_config
    workspace = _workspace(client)
    original = config_path.read_bytes()
    for config_field in ("publicConfig", "baseConfig"):
        draft = _draft(workspace)
        draft[config_field] = {**draft[config_field], "runtime": {"profile": "unsafe"}}
        response = _action(client, "apply", body=draft)
        assert response.status_code == 422, response.text

    for meta in (
        {"pending_cleared_api_keys": [_ENV]},
        {"pending_api_keys": {_ENV: _KEY}},
        {"pending_api_keys": {_SAVED_ENV: _KEY}},
    ):
        response = _action(client, "apply", body={**_draft(workspace), "draftMeta": meta})
        assert response.status_code == 422, response.text
        assert _KEY not in response.text
    assert config_path.read_bytes() == original


def test_launcher_model_settings_rejects_a_stale_apply_after_non_model_change(standalone_config):
    client, config_path = standalone_config
    workspace = _workspace(client)
    latest = public_config.load_public_config(config_path)
    latest["ui"]["language"] = "en"
    config_path.write_text(dumps_public_config(latest, public_config.HEADER_LINES), encoding="utf-8")
    updated_bytes = config_path.read_bytes()
    draft = _draft(workspace)
    draft["publicConfig"]["llm"]["providers"]["pixel_relay"]["label"] = "Stale update"
    response = _action(client, "apply", body=draft)
    assert response.status_code == 409, response.text
    assert config_path.read_bytes() == updated_bytes


def test_launcher_model_settings_accepts_same_process_pending_credential(standalone_config, monkeypatch):
    client, config_path = standalone_config
    workspace = _workspace(client)
    provider = copy.deepcopy(workspace["publicConfig"]["llm"]["providers"]["pixel_relay"])
    provider.update(label="New Relay", credential_ref=f"env:{_ENV}", models={})
    response = _action(
        client, "addProvider",
        body={**_draft(workspace), "providerId": "new_relay", "provider": provider, "credentialValue": _KEY},
    )
    assert response.status_code == 200, response.text
    assert _KEY not in response.text
    draft = _draft(response.json())
    assert _ENV in draft["draftMeta"]["pending_api_keys"]
    assert draft["draftMeta"]["pending_api_keys"][_ENV] != _KEY

    writes = []
    monkeypatch.setattr(config_service, "_set_user_env_var", lambda env, secret: writes.append((env, secret)))
    response = _action(client, "apply", body=draft)
    assert response.status_code == 200, response.text
    assert _KEY not in response.text
    assert writes == [(_ENV, _KEY)]
    assert response.json()["draftMeta"]["pending_api_keys"] == {}
    assert _KEY not in config_path.read_text(encoding="utf-8")


@pytest.mark.parametrize("change", ["base_url", "models_url_override", "protocols", "new_provider"])
def test_launcher_model_probes_reject_saved_credentials_on_unsaved_routes(standalone_config, monkeypatch, change):
    client, _ = standalone_config
    monkeypatch.setenv(_SAVED_ENV, _SAVED_KEY)
    draft = _draft(_workspace(client))
    providers = draft["publicConfig"]["llm"]["providers"]
    provider_id = "pixel_relay"
    if change == "new_provider":
        provider_id = "new_relay"
        providers[provider_id] = copy.deepcopy(providers["pixel_relay"])
    provider = providers[provider_id]
    if change == "models_url_override":
        provider["discovery"]["models_url_override"] = "https://draft-relay.example/v1/models"
    elif change == "protocols":
        provider["protocols"]["routes"] = {"responses": "another-route"}
    else:
        provider["base_url"] = "https://draft-relay.example/v1"

    probes = []
    monkeypatch.setattr(config_service, "_run_draft_test_llm_connection", lambda *args, **kwargs: probes.append(args))
    monkeypatch.setattr(provider_config_service, "discover_provider_models", lambda *args, **kwargs: probes.append(args))
    model_id = f"{provider_id}/gpt-5.6-luna"
    for response in (
        _action(client, "discoverProvider", body={**draft, "providerId": provider_id}, providerId=provider_id),
        _action(client, "testLlm", body={**draft, "modelId": model_id}),
        _action(client, "checkModelCapabilities", body={**draft, "modelIds": [model_id]}),
    ):
        assert response.status_code == 422, response.text
        assert _SAVED_KEY not in response.text
    assert probes == []


def test_launcher_model_probes_saved_route_and_draft_key_keep_credentials_separate(standalone_config, monkeypatch):
    client, _ = standalone_config
    monkeypatch.setenv(_SAVED_ENV, _SAVED_KEY)
    draft = _draft(_workspace(client))
    calls = []

    def probe_connection(_config, *, provider, api_key, **_kwargs):
        calls.append(("probe", provider.base_url, api_key))
        return {"ok": True}

    def discover(config, provider_id, *, credential_override):
        provider = config["llm"]["providers"][provider_id]
        credential = credential_override or config_service.resolve_credential_ref(
            provider["credential_ref"], resolve_secret=True,
        ).secret
        calls.append(("discovery", provider["base_url"], credential))
        return SimpleNamespace(adapter_id="manual", models=())

    monkeypatch.setattr(config_service, "_run_draft_test_llm_connection", probe_connection)
    monkeypatch.setattr(provider_config_service, "discover_provider_models", discover)
    assert _action(client, "testLlm", body={**draft, "profileId": "primary"}).json() == {"ok": True}
    assert _action(
        client, "discoverProvider", body={**draft, "providerId": "pixel_relay"}, providerId="pixel_relay",
    ).status_code == 200

    draft_url = "https://draft-relay.example/v1"
    draft["publicConfig"]["llm"]["providers"]["pixel_relay"]["base_url"] = draft_url
    response = _action(
        client, "discoverProvider", providerId="pixel_relay",
        body={**draft, "providerId": "pixel_relay", "credentialValue": _KEY},
    )
    assert response.status_code == 200, response.text
    assert _KEY not in response.text

    token = config_service._register_pending_api_key(_SAVED_ENV, _KEY)
    draft["draftMeta"] = {"pending_api_keys": {_SAVED_ENV: token}}
    response = _action(client, "testLlm", body={**draft, "modelId": "pixel_relay/gpt-5.6-luna"})
    assert response.json() == {"ok": True}
    response = _action(
        client, "discoverProvider", providerId="pixel_relay", body={**draft, "providerId": "pixel_relay"},
    )
    assert response.status_code == 200, response.text
    assert _KEY not in response.text
    assert calls == [
        ("probe", "https://relay.example/v1", _SAVED_KEY),
        ("discovery", "https://relay.example/v1", _SAVED_KEY),
        ("discovery", draft_url, _KEY),
        ("probe", draft_url, _KEY),
        ("discovery", draft_url, _KEY),
    ]


@pytest.mark.parametrize("changed_route", [False, True])
def test_launcher_model_probe_does_not_fall_back_to_saved_key_after_pending_token_is_consumed(
    standalone_config, monkeypatch, changed_route,
):
    client, _ = standalone_config
    monkeypatch.setenv(_SAVED_ENV, _SAVED_KEY)
    draft = _draft(_workspace(client))
    if changed_route:
        draft["publicConfig"]["llm"]["providers"]["pixel_relay"]["base_url"] = "https://draft-relay.example/v1"
    token = config_service._register_pending_api_key(_SAVED_ENV, _KEY)
    draft["draftMeta"] = {"pending_api_keys": {_SAVED_ENV: token}}

    resolved = config_service._resolve_model_option_api_key

    def expire_before_resolution(*args, **kwargs):
        config_service._drop_pending_api_key_token(token)
        return resolved(*args, **kwargs)

    calls = []
    monkeypatch.setattr(config_service, "_resolve_model_option_api_key", expire_before_resolution)
    monkeypatch.setattr(config_service, "_run_draft_test_llm_connection", lambda *args, **kwargs: calls.append(args))
    response = _action(client, "testLlm", body={**draft, "modelId": "pixel_relay/gpt-5.6-luna"})
    assert response.status_code == 422, response.text
    assert _SAVED_KEY not in response.text
    assert calls == []


@pytest.mark.parametrize(
    ("action", "fields", "identities"),
    [
        ("discoverProvider", {"providerId": "pixel_relay"}, {"providerId": "pixel_relay"}),
        ("testLlm", {"modelId": "pixel_relay/gpt-5.6-luna"}, {}),
        ("checkModelCapabilities", {"modelIds": ["pixel_relay/gpt-5.6-luna"]}, {}),
    ],
)
def test_launcher_model_probes_reject_pending_token_consumed_after_draft_validation(
    standalone_config, monkeypatch, action, fields, identities,
):
    client, _ = standalone_config
    monkeypatch.setenv(_SAVED_ENV, _SAVED_KEY)
    draft = _draft(_workspace(client))
    token = config_service._register_pending_api_key(_SAVED_ENV, _KEY)
    draft["draftMeta"] = {"pending_api_keys": {_SAVED_ENV: token}}

    validate = model_settings._validate_draft_meta

    def consume_after_validation(*args, **kwargs):
        validate(*args, **kwargs)
        config_service._drop_pending_api_key_token(token)

    calls = []
    monkeypatch.setattr(model_settings, "_validate_draft_meta", consume_after_validation)
    monkeypatch.setattr(config_service, "_run_draft_test_llm_connection", lambda *args, **kwargs: calls.append(args))
    monkeypatch.setattr(provider_config_service, "discover_provider_models", lambda *args, **kwargs: calls.append(args))
    response = _action(client, action, body={**draft, **fields}, **identities)
    assert response.status_code == 422, response.text
    assert _SAVED_KEY not in response.text and _KEY not in response.text
    assert calls == []


def test_launcher_model_unpin_requires_matching_model_identity(standalone_config, monkeypatch):
    client, _ = standalone_config
    draft = _draft(_workspace(client))
    calls = []
    monkeypatch.setattr(provider_config_service, "draft_unpin_provider_model", lambda *args, **kwargs: calls.append(args))
    response = _action(
        client, "unpinProviderModel", providerId="pixel_relay", modelKey="gpt-5.6-luna",
        body={**draft, "providerId": "pixel_relay", "upstreamId": "gpt-5.6-luna", "modelKey": "other"},
    )
    assert response.status_code == 422, response.text
    assert calls == []
