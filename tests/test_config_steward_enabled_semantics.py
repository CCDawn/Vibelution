"""Focused W1 contracts: unified Agent enablement and health semantics."""

from __future__ import annotations

import pytest

from config.public_config import (
    list_llm_model_options,
    load_public_config,
    public_config_hash,
)
from core.web.services import agent_directory_service as directory
from core.web.services import agent_model_candidate_service
from core.web.services import agent_model_promotion_service as promotion
from tests.test_agent_model_promotion_service import _promote, _setup
from tests.test_financial_knowledge_service import finance_env
from tests.test_personal_assistant_service import personal_env
from tools import pa_platform_actions as actions

_AGENT_CONFIG_TEXT = """[llm]
schema_version = 2

[llm.providers.healthy]
label = "Healthy"
service_class = "relay"
vendor = "multi_model"
driver = "openai"
base_url = "https://healthy.example/v1"
auth_kind = "none"
credential_ref = "none"
requires_credential = false
enabled = true

[llm.providers.healthy.protocols]
default = "responses"
allowed = ["responses", "chat_completions"]

[llm.providers.healthy.models.good]
upstream_id = "good-text-model"
label = "Good Text"
enabled = true

[llm.providers.healthy.models.vision]
upstream_id = "vision-model"
label = "Vision"
enabled = true

[llm.providers.healthy.models.vision.capabilities.image_input]
value = "supported"
source = "operator_override"

[llm.providers.healthy.models.off]
upstream_id = "off-model"
label = "Off"
enabled = false

[llm.providers.healthy.models.imagegen]
upstream_id = "gpt-image-1"
label = "Image Gen"
enabled = true

[llm.providers.disabled]
label = "Disabled"
service_class = "relay"
vendor = "multi_model"
driver = "openai"
base_url = "https://disabled.example/v1"
auth_kind = "none"
credential_ref = "none"
requires_credential = false
enabled = false

[llm.providers.disabled.protocols]
default = "responses"
allowed = ["responses", "chat_completions"]

[llm.providers.disabled.models.parked]
upstream_id = "parked-model"
label = "Parked"
enabled = true

[llm.profiles.primary]
model_ref = "healthy/good"
"""


def _rewrite_operator_config(setup: dict, text: str) -> dict:
    path = setup["config_path"]
    path.write_text(text, encoding="utf-8", newline="")
    return {
        **setup,
        "base_hash": public_config_hash(load_public_config(path)),
    }


def _install_model_config(tmp_path, monkeypatch) -> None:
    from config import public_config as public_config_module

    path = tmp_path / "config.toml"
    path.write_text(_AGENT_CONFIG_TEXT, encoding="utf-8")
    monkeypatch.setattr(public_config_module, "CONFIG_PATH", path)


def test_disabled_provider_blocks_pinned_and_candidate_promotion(tmp_path, monkeypatch):
    setup = _setup(tmp_path, monkeypatch)
    text = setup["config_path"].read_text(encoding="utf-8")
    updated = text.replace(
        "requires_credential = false\nenabled = true",
        "requires_credential = false\nenabled = false",
        1,
    )
    assert updated != text
    setup = _rewrite_operator_config(setup, updated)
    before_config = setup["config_path"].read_bytes()
    before_registry = setup["registry_path"].read_bytes()

    for model_ref in ("ai-pixel/gpt-5.6-sol", "ai-pixel/gpt-5.6-luna"):
        with pytest.raises(
            promotion.AgentModelPromotionConflict, match="disabled"
        ):
            _promote(setup, model_ref=model_ref)

    assert setup["config_path"].read_bytes() == before_config
    assert setup["registry_path"].read_bytes() == before_registry


def test_missing_credential_blocks_promotion_via_provider_health(tmp_path, monkeypatch):
    monkeypatch.delenv("VIBELUTION_STEWARD_MISSING_KEY", raising=False)
    setup = _setup(tmp_path, monkeypatch)
    text = setup["config_path"].read_text(encoding="utf-8")
    updated = text.replace(
        'auth_kind = "none"\ncredential_ref = "none"\nrequires_credential = false\nenabled = true',
        'auth_kind = "api_key"\ncredential_ref = "env:VIBELUTION_STEWARD_MISSING_KEY"\nrequires_credential = true\nenabled = true',
        1,
    )
    assert updated != text
    setup = _rewrite_operator_config(setup, updated)
    public_config = load_public_config(setup["config_path"])
    projected = {
        item["modelRef"]: item
        for item in agent_model_candidate_service.project_agent_model_candidates(
            public_config, {}
        )
    }
    assert projected["ai-pixel/gpt-5.6-sol"]["providerHealthy"] is False

    for model_ref in ("ai-pixel/gpt-5.6-sol", "ai-pixel/gpt-5.6-luna"):
        with pytest.raises(
            promotion.AgentModelPromotionConflict, match="unhealthy"
        ):
            _promote(setup, model_ref=model_ref)


def test_legacy_model_options_exclude_disabled_provider_models(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(_AGENT_CONFIG_TEXT, encoding="utf-8")
    public_config = load_public_config(path)
    candidates = agent_model_candidate_service.project_agent_model_candidates(
        public_config, {}
    )
    by_ref = {item["modelRef"]: item for item in candidates}

    assert by_ref["disabled/parked"]["providerEnabled"] is False
    assert by_ref["disabled/parked"]["providerHealthy"] is False
    option_ids = {
        item["model_id"]
        for item in agent_model_candidate_service._legacy_model_options(candidates)
    }
    assert "healthy/good" in option_ids
    assert "disabled/parked" not in option_ids


def test_list_llm_model_options_keeps_disabled_provider_models_for_config_editor(
    tmp_path,
):
    path = tmp_path / "config.toml"
    path.write_text(_AGENT_CONFIG_TEXT, encoding="utf-8")
    options = list_llm_model_options(load_public_config(path))
    option_ids = {str(item.get("model_id")) for item in options}

    assert "healthy/good" in option_ids
    assert "disabled/parked" in option_ids


@pytest.mark.parametrize(
    ("slot", "model_id", "error"),
    [
        ("dialogue", "disabled/parked", "model_unavailable"),
        ("dialogue", "healthy/off", "model_unavailable"),
        ("dialogue", "healthy/missing", "model_unavailable"),
        ("dialogue", "healthy/imagegen", "slot_incompatible"),
        ("vision", "healthy/good", "slot_incompatible"),
    ],
)
def test_agent_update_rejects_unavailable_or_incompatible_bindings(
    personal_env, tmp_path, monkeypatch, slot, model_id, error
):
    _install_model_config(tmp_path, monkeypatch)
    target = personal_env["other"]
    before = directory.get_agent(target)

    result = actions.execute_action(
        "agent_update",
        {
            "agent_id": target,
            "updates": {"llmBindings": {slot: {"modelId": model_id}}},
        },
        {"agentId": personal_env["owner"]},
    )

    assert result["ok"] is False
    assert result["error"] == error
    assert directory.get_agent(target)["llmBindings"] == before["llmBindings"]


def test_agent_update_accepts_healthy_available_bindings(
    personal_env, tmp_path, monkeypatch
):
    _install_model_config(tmp_path, monkeypatch)
    target = personal_env["other"]

    result = actions.execute_action(
        "agent_update",
        {
            "agent_id": target,
            "updates": {
                "llmBindings": {
                    "dialogue": {"modelId": "healthy/good"},
                    "vision": {"modelId": "healthy/vision"},
                }
            },
        },
        {"agentId": personal_env["owner"]},
    )

    assert result["ok"] is True, result
    current = directory.get_agent(target)
    assert current["llmBindings"]["dialogue"]["modelId"] == "healthy/good"
    assert current["llmBindings"]["vision"]["modelId"] == "healthy/vision"
