from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from config import AppConfig
from config.model_catalog import (
    empty_model_catalog_state,
    load_model_catalog_state,
    save_model_catalog_state,
)
from config.public_config import read_existing_config_snapshot
from config.runtime_capabilities import (
    get_model_image_input_capability,
    record_model_image_input_capability,
)
from core.llm.types import LLMError
from core.web.services import model_capability_probe_service as probe_service
from core.web.services.agent_model_candidate_service import project_agent_model_candidates


MODEL_REF = "lab/probe-model"
SECRET = "sk-probe-secret-value-123"
FIXED_TIME = "2026-12-17T00:00:00Z"


def _write_config(
    tmp_path: Path,
    *,
    context_window: int | None = None,
    reasoning_values: list[str] | None = None,
    reasoning_adapter: str = "reasoning_object",
    reasoning_default: str | None = None,
    capabilities: dict[str, bool] | None = None,
) -> tuple[Path, Path]:
    model_lines = [
        'upstream_id = "probe-model"',
        'label = "Probe Model"',
        "enabled = true",
    ]
    if context_window is not None:
        model_lines.append(f"context_window = {int(context_window)}")
    default_lines = [
        "max_output_tokens = 1024",
        "timeout = 30",
    ]
    map_lines: list[str] = []
    if reasoning_values:
        default_lines.append(
            "reasoning_effort_values = ["
            + ", ".join(json.dumps(value) for value in reasoning_values)
            + "]"
        )
        default_lines.append(
            f'default_reasoning_effort = "{reasoning_default or reasoning_values[-1]}"'
        )
        default_lines.append(f'reasoning_effort_adapter = "{reasoning_adapter}"')
        if reasoning_adapter == "thinking_toggle":
            map_lines.append(
                '\n[llm.providers.lab.models."probe-model".defaults.reasoning_effort_map]'
            )
            for value in reasoning_values:
                map_lines.append(f'{value} = "on"')
    capability_lines: list[str] = []
    if capabilities:
        capability_lines.append("")
        capability_lines.append('[llm.providers.lab.models."probe-model".capabilities]')
        for key, value in capabilities.items():
            capability_lines.append(f"{key} = {'true' if value else 'false'}")
    config_text = f"""[llm]
schema_version = 2

[llm.providers.lab]
label = "Lab Probe Provider"
service_class = "self_hosted"
vendor = "custom"
driver = "openai"
base_url = "https://models.example/v1"
auth_kind = "api_key"
credential_ref = "env:VIBELUTION_LLM_PROVIDER_LAB_API_KEY"
requires_credential = true
enabled = true

[llm.providers.lab.protocols]
default = "chat_completions"
allowed = ["chat_completions"]

[llm.providers.lab.models."probe-model"]
{chr(10).join(model_lines)}

[llm.providers.lab.models."probe-model".defaults]
{chr(10).join(default_lines)}
{chr(10).join(map_lines)}
{chr(10).join(capability_lines)}

[llm.profiles.primary]
model_ref = "lab/probe-model"
"""
    config_path = tmp_path / "config.toml"
    config_path.write_text(config_text, encoding="utf-8")
    catalog_path = config_path.with_name("model-catalog-state.json")
    return config_path, catalog_path


@pytest.fixture
def probe_env(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_LLM_PROVIDER_LAB_API_KEY", SECRET)
    monkeypatch.setattr(probe_service, "_utcnow_iso", lambda: FIXED_TIME)

    def _make(**kwargs):
        return _write_config(tmp_path, **kwargs)

    return _make


def _ok_call(response=None):
    return {
        "ok": True,
        "response": {"content": "OK"} if response is None else response,
        "error": "",
        "error_category": "",
        "error_type": "",
        "cancelled": False,
    }


def _error_call(
    message: str,
    *,
    category: str = "",
    error_type: str = "LLMError",
    http_status: int | None = None,
):
    return {
        "ok": False,
        "response": None,
        "error": message,
        "error_category": category,
        "error_type": error_type,
        "http_status": http_status,
        "cancelled": False,
    }


def _install_runner(monkeypatch, handler):
    calls: list[dict] = []

    def fake_execute(
        target,
        *,
        capability,
        messages,
        tools=None,
        profile_updates=None,
        capability_overrides=None,
        cancel_checker=None,
    ):
        call = {
            "capability": capability,
            "messages": messages,
            "tools": tools,
            "profileUpdates": profile_updates,
            "capabilityOverrides": capability_overrides,
            "modelRef": target.get("model_ref"),
            "apiKey": target.get("api_key"),
        }
        calls.append(call)
        return handler(capability, call) if callable(handler) else dict(handler)

    monkeypatch.setattr(probe_service, "_execute_probe_call", fake_execute)
    return calls


def _tool_ok(capability, call):
    if capability == "tool_calling":
        return _ok_call({"content": "", "tool_calls": [{"name": "capability_probe_ping"}]})
    if capability == "image_input":
        return _ok_call({"content": "The image shows a small grey square."})
    if capability == "chat":
        return _ok_call({"content": "OK"})
    return _ok_call({"content": "OK"})


def _seed_catalog(catalog_path: Path, model_entry: dict) -> None:
    state = empty_model_catalog_state()
    state["providers"]["lab"] = {
        "status": "reachable",
        "catalogStale": False,
        "lastAttemptAt": "",
        "lastSuccessAt": "",
        "lastErrorType": "",
        "models": {"probe-model": model_entry},
        "warnings": [],
    }
    save_model_catalog_state(state, catalog_path)


def test_probe_core_capabilities_aggregates_sources_and_persists(probe_env, monkeypatch):
    config_path, catalog_path = probe_env(
        context_window=65536,
        reasoning_values=["low", "medium", "high"],
        reasoning_default="medium",
    )
    calls = _install_runner(monkeypatch, _tool_ok)

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        config_path=config_path,
        catalog_path=catalog_path,
    )

    assert result["ok"] is True
    assert result["modelRef"] == MODEL_REF
    assert result["checkedAt"] == FIXED_TIME
    assert result["providerFingerprint"]
    assert result["probesUsed"] == 2
    assert result["probeBudget"] == probe_service.MAX_PROBES_PER_MODEL == 3
    assert result["persisted"] is True
    assert set(result["capabilities"]) == set(probe_service.CORE_CAPABILITIES)
    assert SECRET not in json.dumps(result)

    capabilities = result["capabilities"]
    assert capabilities["chat"]["value"] == "supported"
    assert capabilities["chat"]["source"] == "runtime_probe"
    assert capabilities["chat"]["verificationStatus"] == "verified"
    assert capabilities["tool_calling"]["value"] == "supported"
    assert capabilities["tool_calling"]["source"] == "runtime_probe"
    assert "capability_probe_ping" in json.dumps(calls[0]["tools"])
    assert capabilities["image_input"]["value"] == "supported"
    assert capabilities["image_input"]["source"] == "runtime_probe"
    assert capabilities["image_input"]["confidence"] == "content_confirmed"
    assert capabilities["reasoning_effort"]["value"] == "supported"
    assert capabilities["reasoning_effort"]["source"] == "config_declared"
    assert capabilities["reasoning_effort"]["verificationStatus"] == "declared"
    assert capabilities["reasoning_effort"]["effortValues"] == ["low", "medium", "high"]
    assert capabilities["context_window"]["value"] == 65536
    assert capabilities["context_window"]["source"] == "config_declared"
    assert capabilities["context_window"]["verificationStatus"] == "declared"

    assert [call["capability"] for call in calls] == ["tool_calling", "image_input"]
    assert all(
        set(entry) >= {"value", "source", "verificationStatus", "checkedAt", "error", "errorCategory"}
        for entry in capabilities.values()
    )
    assert capabilities["chat"]["errorCategory"] == ""
    assert "httpStatus" not in capabilities["chat"]

    catalog_text = catalog_path.read_text(encoding="utf-8")
    assert SECRET not in catalog_text
    state = load_model_catalog_state(catalog_path)
    model = state["providers"]["lab"]["models"]["probe-model"]
    tool_record = model["capabilities"]["tool_calling"]
    assert tool_record["value"] == "supported"
    assert tool_record["source"] == "runtime_probe"
    assert tool_record["checked_at"] == FIXED_TIME
    assert tool_record["provider_fingerprint"] == result["providerFingerprint"]
    assert tool_record["verification_status"] == "verified"
    image_record = model["capabilities"]["image_input"]
    assert image_record["value"] == "supported"
    assert image_record["confidence"] == "content_confirmed"
    assert image_record["provider_fingerprint"] == result["providerFingerprint"]
    assert model["limits"]["context_window"] == 65536
    assert model["contextWindowObservation"] == {
        "value": 65536,
        "source": "config_declared",
        "checkedAt": FIXED_TIME,
        "providerFingerprint": result["providerFingerprint"],
        "verificationStatus": "declared",
        "error": "",
    }
    # Existing image_input read path stays compatible with the persisted record.
    legacy = get_model_image_input_capability(MODEL_REF, cache_path=catalog_path)
    assert legacy["capability_status"] == "supported"
    assert legacy["supports_image_input"] is True

    # Repeated calls with the same evidence are idempotent.
    second = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        config_path=config_path,
        catalog_path=catalog_path,
    )
    assert second["probesUsed"] == 2
    assert catalog_path.read_text(encoding="utf-8") == catalog_text
    assert load_model_catalog_state(catalog_path) == state


@pytest.mark.parametrize(
    ("outcome", "expected_value", "expected_status", "expected_error_fragment"),
    [
        (_ok_call({"content": "OK"}), "supported", "verified", ""),
        (
            _error_call("HTTP 404: model not found", category="not_found"),
            "unsupported",
            "verified",
            "model not found",
        ),
        (
            _error_call("HTTP 401: authentication failed", category="auth_error"),
            "unknown",
            "failed",
            "authentication failed",
        ),
        (_ok_call({"content": "   "}), "unknown", "unverified", ""),
    ],
)
def test_chat_probe_supported_unsupported_unknown(
    probe_env,
    monkeypatch,
    outcome,
    expected_value,
    expected_status,
    expected_error_fragment,
):
    config_path, catalog_path = probe_env()
    calls = _install_runner(monkeypatch, outcome)

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["chat"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    chat = result["capabilities"]["chat"]
    assert chat["value"] == expected_value
    assert chat["source"] == "runtime_probe"
    assert chat["verificationStatus"] == expected_status
    if expected_error_fragment:
        assert expected_error_fragment in chat["error"]
    assert len(calls) == 1
    assert calls[0]["capability"] == "chat"
    assert calls[0]["tools"] == []
    assert result["probesUsed"] == 1


@pytest.mark.parametrize(
    ("outcome", "expected_value", "expected_status", "expected_error_fragment"),
    [
        (
            _ok_call({"content": "", "tool_calls": [{"name": "capability_probe_ping"}]}),
            "supported",
            "verified",
            "",
        ),
        (
            _error_call("tools are not supported by this model", category="unsupported"),
            "unsupported",
            "verified",
            "not supported",
        ),
        (_ok_call({"content": "I will answer with plain text instead."}), "unknown", "unverified", ""),
        (
            _error_call("connection timed out", category="timeout"),
            "unknown",
            "failed",
            "timed out",
        ),
    ],
)
def test_tool_calling_probe_supported_unsupported_unknown(
    probe_env,
    monkeypatch,
    outcome,
    expected_value,
    expected_status,
    expected_error_fragment,
):
    config_path, catalog_path = probe_env()
    calls = _install_runner(monkeypatch, outcome)

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["tool_calling"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    tool = result["capabilities"]["tool_calling"]
    assert tool["value"] == expected_value
    assert tool["source"] == "runtime_probe"
    assert tool["verificationStatus"] == expected_status
    if expected_error_fragment:
        assert expected_error_fragment in tool["error"]
    assert len(calls) == 1
    call = calls[0]
    assert call["capability"] == "tool_calling"
    assert call["tools"][0]["function"]["name"] == "capability_probe_ping"
    assert call["profileUpdates"]["tool_calling_mode"] == "auto"
    assert call["capabilityOverrides"]["supports_tool_calling"] is True
    assert result["probesUsed"] == 1


def test_chat_derived_from_tool_probe_without_extra_call(probe_env, monkeypatch):
    config_path, catalog_path = probe_env()
    calls = _install_runner(
        monkeypatch,
        _ok_call({"content": "", "tool_calls": [{"name": "capability_probe_ping"}]}),
    )

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["chat", "tool_calling"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    assert result["capabilities"]["chat"]["value"] == "supported"
    assert result["capabilities"]["tool_calling"]["value"] == "supported"
    assert [call["capability"] for call in calls] == ["tool_calling"]
    assert result["probesUsed"] == 1


def test_image_probe_persists_content_confirmed_and_never_downgrades_supported(
    probe_env,
    monkeypatch,
):
    config_path, catalog_path = probe_env()
    calls = _install_runner(
        monkeypatch,
        _ok_call({"content": "The image shows a small grey square."}),
    )

    fresh = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["image_input"],
        config_path=config_path,
        catalog_path=catalog_path,
    )
    assert fresh["capabilities"]["image_input"]["value"] == "supported"
    assert fresh["capabilities"]["image_input"]["source"] == "runtime_probe"
    assert fresh["capabilities"]["image_input"]["confidence"] == "content_confirmed"
    state = load_model_catalog_state(catalog_path)
    record = state["providers"]["lab"]["models"]["probe-model"]["capabilities"]["image_input"]
    assert record["confidence"] == "content_confirmed"
    assert record["provider_fingerprint"] == fresh["providerFingerprint"]

    # Seed an existing confirmed support record, then return accepted-only (unknown)
    # from a later probe: it must not downgrade the confirmed catalog record.
    record_model_image_input_capability(
        MODEL_REF,
        {
            "supports_image_input": True,
            "capability_status": "supported",
            "capability_confirmed": True,
            "capability_checked_at": "2026-12-16T00:00:00Z",
        },
        cache_path=catalog_path,
    )
    calls.clear()
    calls = _install_runner(monkeypatch, _ok_call({"content": "ok"}))
    accepted_only = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["image_input"],
        config_path=config_path,
        catalog_path=catalog_path,
    )
    image = accepted_only["capabilities"]["image_input"]
    assert image["value"] == "supported"
    assert image["source"] == "model_catalog"
    assert image["verificationStatus"] == "verified"
    state = load_model_catalog_state(catalog_path)
    record = state["providers"]["lab"]["models"]["probe-model"]["capabilities"]["image_input"]
    assert record["value"] == "supported"
    assert record["confidence"] == "content_confirmed"
    assert record["checked_at"] == "2026-12-16T00:00:00Z"
    assert accepted_only["persisted"] is True
    assert calls and calls[0]["capability"] == "image_input"


def test_image_probe_accepted_only_records_unknown_for_new_model(probe_env, monkeypatch):
    config_path, catalog_path = probe_env()
    _install_runner(monkeypatch, _ok_call({"content": "ok"}))

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["image_input"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    image = result["capabilities"]["image_input"]
    assert image["value"] == "unknown"
    assert image["source"] == "runtime_probe"
    assert image["verificationStatus"] == "unverified"
    state = load_model_catalog_state(catalog_path)
    record = state["providers"]["lab"]["models"]["probe-model"]["capabilities"]["image_input"]
    assert record["value"] == "unknown"
    assert record["confidence"] == ""
    assert get_model_image_input_capability(MODEL_REF, cache_path=catalog_path)[
        "capability_status"
    ] == "unknown"


def test_reasoning_declaration_preserved_when_probe_fails_or_is_unavailable(
    probe_env,
    monkeypatch,
):
    config_path, catalog_path = probe_env(
        reasoning_values=["low", "medium", "high"],
        reasoning_default="medium",
    )
    calls = _install_runner(
        monkeypatch,
        _error_call("reasoning probe timed out", category="timeout"),
    )

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["reasoning_effort"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    reasoning = result["capabilities"]["reasoning_effort"]
    assert reasoning["value"] == "supported"
    assert reasoning["source"] == "config_declared"
    assert reasoning["effortValues"] == ["low", "medium", "high"]
    assert reasoning["defaultEffort"] == "medium"
    assert reasoning["adapter"] == "reasoning_object"
    assert calls and calls[0]["capability"] == "reasoning_effort"
    assert result["probesUsed"] == 1
    # Failed verification must not erase/downgrade an unverified declaration in
    # the catalog with a fabricated contract.
    state = load_model_catalog_state(catalog_path)
    model = state.get("providers", {}).get("lab", {}).get("models", {}).get("probe-model", {})
    assert "reasoningContract" not in model


def test_reasoning_declaration_preserved_when_adapter_not_probeable(probe_env, monkeypatch):
    config_path, catalog_path = probe_env(
        reasoning_values=["low", "high"],
        reasoning_adapter="thinking_toggle",
    )
    calls = _install_runner(monkeypatch, _tool_ok)

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["reasoning_effort"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    reasoning = result["capabilities"]["reasoning_effort"]
    assert reasoning["value"] == "supported"
    assert reasoning["source"] == "config_declared"
    assert reasoning["effortValues"] == ["low", "high"]
    assert reasoning["errorCategory"] == ""
    assert result["probesUsed"] == 0
    assert calls == []


def test_reasoning_probe_success_records_verified_contract(probe_env, monkeypatch):
    config_path, catalog_path = probe_env(
        reasoning_values=["low", "high"],
        reasoning_default="high",
    )
    calls = _install_runner(monkeypatch, _ok_call({"content": "OK"}))

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["reasoning_effort"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    reasoning = result["capabilities"]["reasoning_effort"]
    assert reasoning["value"] == "supported"
    assert reasoning["source"] == "runtime_probe"
    assert reasoning["verificationStatus"] == "verified"
    assert result["probesUsed"] == 2
    assert [call["capability"] for call in calls] == ["reasoning_effort", "reasoning_effort"]
    assert {call["profileUpdates"]["reasoning_effort"] for call in calls} == {"high", "low"}
    state = load_model_catalog_state(catalog_path)
    model = state["providers"]["lab"]["models"]["probe-model"]
    contract = model["reasoningContract"]
    assert contract["verificationStatus"] == "verified"
    assert contract["providerFingerprint"] == result["providerFingerprint"]
    assert contract["checkedAt"] == FIXED_TIME
    assert set(contract["effortValues"]) == {"low", "high"}
    assert model["capabilities"]["reasoning_effort"]["value"] == "supported"
    assert model["capabilities"]["reasoning_effort"]["source"] == "runtime_probe"
    assert model["verification"]["status"] == "verified"
    assert model["verification"]["providerFingerprint"] == result["providerFingerprint"]


def test_context_window_uses_config_or_catalog_and_never_calls_probe(probe_env, monkeypatch, tmp_path):
    config_path, catalog_path = probe_env(context_window=65536)
    calls = _install_runner(monkeypatch, _tool_ok)
    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["context_window"],
        config_path=config_path,
        catalog_path=catalog_path,
    )
    assert result["capabilities"]["context_window"] == {
        "value": 65536,
        "source": "config_declared",
        "verificationStatus": "declared",
        "checkedAt": FIXED_TIME,
        "error": "",
        "errorCategory": "",
    }
    assert result["probesUsed"] == 0
    assert calls == []
    state = load_model_catalog_state(catalog_path)
    model = state["providers"]["lab"]["models"]["probe-model"]
    assert model["limits"]["context_window"] == 65536
    assert model["contextWindowObservation"]["source"] == "config_declared"

    # Catalog-only declaration.
    catalog_dir = tmp_path / "catalog_only"
    catalog_dir.mkdir()
    config_path2, catalog_path2 = _write_config(catalog_dir)
    _seed_catalog(
        catalog_path2,
        {
            "upstreamId": "probe-model",
            "availability": "pinned",
            "limits": {"context_window": 131072},
        },
    )
    result2 = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["context_window"],
        config_path=config_path2,
        catalog_path=catalog_path2,
    )
    assert result2["capabilities"]["context_window"]["value"] == 131072
    assert result2["capabilities"]["context_window"]["source"] == "model_catalog"
    assert result2["capabilities"]["context_window"]["verificationStatus"] == "declared"
    assert result2["probesUsed"] == 0
    assert calls == []
    state2 = load_model_catalog_state(catalog_path2)
    assert (
        state2["providers"]["lab"]["models"]["probe-model"]["contextWindowObservation"][
            "source"
        ]
        == "model_catalog"
    )

    # Unknown stays unknown and does not create a catalog file.
    unknown_dir = tmp_path / "unknown"
    unknown_dir.mkdir()
    config_path3, catalog_path3 = _write_config(unknown_dir)
    result3 = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["context_window"],
        config_path=config_path3,
        catalog_path=catalog_path3,
    )
    assert result3["capabilities"]["context_window"]["value"] is None
    assert result3["capabilities"]["context_window"]["source"] == "unknown"
    assert result3["capabilities"]["context_window"]["verificationStatus"] == "unknown"
    assert result3["probesUsed"] == 0
    assert calls == []
    assert not catalog_path3.exists()


def test_catalog_write_failure_keeps_existing_records_intact(probe_env, monkeypatch):
    config_path, catalog_path = probe_env()
    _seed_catalog(
        catalog_path,
        {
            "upstreamId": "probe-model",
            "availability": "pinned",
            "capabilities": {
                "tool_calling": {
                    "value": "unsupported",
                    "source": "provider_endpoint",
                    "confidence": "",
                    "checked_at": "2026-12-15T00:00:00Z",
                    "error": "",
                }
            },
        },
    )
    original_bytes = catalog_path.read_bytes()
    _install_runner(
        monkeypatch,
        _ok_call({"content": "", "tool_calls": [{"name": "capability_probe_ping"}]}),
    )

    def _failing_save(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(probe_service, "save_model_catalog_state", _failing_save)
    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["tool_calling"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    assert result["capabilities"]["tool_calling"]["value"] == "supported"
    assert result["persisted"] is False
    assert result.get("persistError")
    assert catalog_path.read_bytes() == original_bytes
    state = load_model_catalog_state(catalog_path)
    record = state["providers"]["lab"]["models"]["probe-model"]["capabilities"]["tool_calling"]
    assert record["value"] == "unsupported"
    assert record["checked_at"] == "2026-12-15T00:00:00Z"


def test_probe_errors_are_bounded_and_redact_secret_and_full_url(probe_env, monkeypatch):
    config_path, catalog_path = probe_env()
    raw_error = (
        f"HTTP 401 Bearer {SECRET} for url "
        f"https://models.example/v1/chat/completions?api_key={SECRET}"
    )
    _install_runner(monkeypatch, _error_call(raw_error, category="auth_error"))

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["chat"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    chat = result["capabilities"]["chat"]
    assert chat["value"] == "unknown"
    assert SECRET not in json.dumps(result)
    assert "/chat/completions" not in chat["error"]
    assert len(chat["error"]) <= 240
    catalog_text = catalog_path.read_text(encoding="utf-8")
    assert SECRET not in catalog_text
    assert "/chat/completions" not in catalog_text
    state = load_model_catalog_state(catalog_path)
    assert (
        state["providers"]["lab"]["models"]["probe-model"]["capabilities"]["chat"]["error"]
        == "auth_failed"
    )


def test_probe_budget_caps_upstream_calls_on_default_run(probe_env, monkeypatch):
    config_path, catalog_path = probe_env(
        context_window=65536,
        reasoning_values=["low", "medium", "high"],
        reasoning_default="medium",
    )

    def handler(capability, call):
        if capability == "tool_calling":
            return _error_call("tools are not supported", category="unsupported")
        if capability == "chat":
            return _ok_call({"content": "OK"})
        if capability == "image_input":
            return _ok_call({"content": "The image shows a grey square."})
        return _ok_call({"content": "OK"})

    calls = _install_runner(monkeypatch, handler)
    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        config_path=config_path,
        catalog_path=catalog_path,
    )

    assert len(calls) == 3
    assert result["probesUsed"] == 3
    assert [call["capability"] for call in calls] == ["tool_calling", "chat", "image_input"]
    assert result["capabilities"]["tool_calling"]["value"] == "unsupported"
    assert result["capabilities"]["chat"]["value"] == "supported"
    assert result["capabilities"]["image_input"]["value"] == "supported"
    # Reasoning fell back to its declaration when the budget was exhausted.
    assert result["capabilities"]["reasoning_effort"]["value"] == "supported"
    assert result["capabilities"]["reasoning_effort"]["source"] == "config_declared"
    assert result["capabilities"]["reasoning_effort"]["errorCategory"] == ""
    assert result["capabilities"]["context_window"]["value"] == 65536
    assert result["capabilities"]["context_window"]["errorCategory"] == ""


@pytest.mark.parametrize(
    ("declared", "outcome", "expected_value", "expected_category"),
    [
        (
            True,
            _error_call("HTTP 404: model not found", category="not_found"),
            "unsupported",
            "not_found",
        ),
        (False, _ok_call({"content": "OK"}), "supported", ""),
    ],
)
def test_verified_runtime_probe_overrides_config_declaration(
    probe_env,
    monkeypatch,
    declared,
    outcome,
    expected_value,
    expected_category,
):
    config_path, catalog_path = probe_env(capabilities={"chat": declared})
    _install_runner(monkeypatch, outcome)

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["chat"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    chat = result["capabilities"]["chat"]
    assert chat["value"] == expected_value
    assert chat["source"] == "runtime_probe"
    assert chat["verificationStatus"] == "verified"
    assert chat["errorCategory"] == expected_category


@pytest.mark.parametrize(
    "outcome",
    [
        _error_call("probe timed out", category="timeout"),
        _error_call("HTTP 401: authentication failed", category="auth_error", http_status=401),
    ],
)
def test_probe_unknown_failure_does_not_override_declaration(
    probe_env,
    monkeypatch,
    outcome,
):
    config_path, catalog_path = probe_env(capabilities={"chat": True})
    _install_runner(monkeypatch, outcome)

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["chat"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    chat = result["capabilities"]["chat"]
    assert chat["value"] == "supported"
    assert chat["source"] == "config_declared"
    assert chat["verificationStatus"] == "declared"
    assert chat["errorCategory"] == ""


def test_probe_failure_exposes_error_category_and_http_status_without_verification_write(
    probe_env,
    monkeypatch,
):
    config_path, catalog_path = probe_env()
    _install_runner(
        monkeypatch,
        _error_call("HTTP 401: authentication failed", category="auth_error", http_status=401),
    )

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["chat"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    chat = result["capabilities"]["chat"]
    assert chat["value"] == "unknown"
    assert chat["source"] == "runtime_probe"
    assert chat["verificationStatus"] == "failed"
    assert chat["errorCategory"] == "auth_error"
    assert chat["httpStatus"] == 401
    state = load_model_catalog_state(catalog_path)
    model = state["providers"]["lab"]["models"]["probe-model"]
    assert "verification" not in model
    assert model["capabilities"]["chat"]["error"] == "auth_failed"


def test_cancelled_probe_has_stable_error_category(probe_env, monkeypatch):
    config_path, catalog_path = probe_env()
    calls = _install_runner(monkeypatch, _ok_call({"content": "OK"}))

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["chat"],
        config_path=config_path,
        catalog_path=catalog_path,
        cancel_checker=lambda: "stop_requested",
    )

    chat = result["capabilities"]["chat"]
    assert chat["value"] == "unknown"
    assert chat["source"] == "unknown"
    assert chat["verificationStatus"] == "cancelled"
    assert chat["error"] == "cancelled"
    assert chat["errorCategory"] == "cancelled"
    assert "httpStatus" not in chat
    assert calls == []
    assert result["ok"] is False


def test_verified_probe_unsupported_replaces_operator_override_record(probe_env, monkeypatch):
    config_path, catalog_path = probe_env()
    _seed_catalog(
        catalog_path,
        {
            "upstreamId": "probe-model",
            "availability": "pinned",
            "capabilities": {
                "tool_calling": {
                    "value": "supported",
                    "source": "operator_override",
                    "confidence": "",
                    "checked_at": "2026-12-15T00:00:00Z",
                    "error": "",
                }
            },
        },
    )
    _install_runner(
        monkeypatch,
        _error_call("tools are not supported by this model", category="unsupported"),
    )

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["tool_calling"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    tool = result["capabilities"]["tool_calling"]
    assert tool["value"] == "unsupported"
    assert tool["source"] == "runtime_probe"
    assert tool["verificationStatus"] == "verified"
    assert tool["errorCategory"] == "unsupported"

    state = load_model_catalog_state(catalog_path)
    record = state["providers"]["lab"]["models"]["probe-model"]["capabilities"]["tool_calling"]
    assert record["value"] == "unsupported"
    assert record["source"] == "runtime_probe"
    assert record["verification_status"] == "verified"
    assert record["checked_at"] == FIXED_TIME

    second = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["tool_calling"],
        config_path=config_path,
        catalog_path=catalog_path,
    )
    assert second["capabilities"]["tool_calling"]["value"] == "unsupported"
    assert second["capabilities"]["tool_calling"]["source"] == "runtime_probe"
    assert second["capabilities"]["tool_calling"]["verificationStatus"] == "verified"


def test_probe_success_writes_verified_verification_and_projection_recognizes(
    probe_env,
    monkeypatch,
):
    config_path, catalog_path = probe_env()
    _install_runner(monkeypatch, _ok_call({"content": "OK"}))

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["chat"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    assert result["persisted"] is True
    state = load_model_catalog_state(catalog_path)
    model = state["providers"]["lab"]["models"]["probe-model"]
    verification = model["verification"]
    assert verification["status"] == "verified"
    assert verification["checkedAt"] == FIXED_TIME
    assert verification["errorType"] == ""
    assert verification["httpStatus"] is None
    assert verification["providerFingerprint"] == result["providerFingerprint"]
    assert verification["message"] == "ok"

    public_config = read_existing_config_snapshot(config_path)
    candidates = project_agent_model_candidates(public_config, state)
    candidate = next(item for item in candidates if item["modelRef"] == MODEL_REF)
    assert candidate["verificationStatus"] == "verified"

    catalog_text = catalog_path.read_text(encoding="utf-8")
    second = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["chat"],
        config_path=config_path,
        catalog_path=catalog_path,
    )
    assert second["capabilities"]["chat"]["verificationStatus"] == "verified"
    assert catalog_path.read_text(encoding="utf-8") == catalog_text


@pytest.mark.parametrize(
    "outcome",
    [
        _error_call("probe timed out", category="timeout"),
        _error_call("HTTP 401: authentication failed", category="auth_error", http_status=401),
    ],
)
def test_uncertain_probe_failure_preserves_existing_verification(probe_env, monkeypatch, outcome):
    config_path, catalog_path = probe_env()
    _install_runner(monkeypatch, _ok_call({"content": "OK"}))
    first = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["chat"],
        config_path=config_path,
        catalog_path=catalog_path,
    )
    assert first["capabilities"]["chat"]["verificationStatus"] == "verified"
    state_before = load_model_catalog_state(catalog_path)
    verification_before = copy.deepcopy(
        state_before["providers"]["lab"]["models"]["probe-model"]["verification"]
    )

    monkeypatch.setattr(probe_service, "_utcnow_iso", lambda: "2026-12-17T01:00:00Z")
    _install_runner(monkeypatch, outcome)
    second = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["chat"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    assert second["capabilities"]["chat"]["value"] == "supported"
    assert second["capabilities"]["chat"]["source"] == "model_catalog"
    assert second["capabilities"]["chat"]["verificationStatus"] == "verified"
    state_after = load_model_catalog_state(catalog_path)
    assert state_after["providers"]["lab"]["models"]["probe-model"]["verification"] == verification_before
    assert state_after == state_before


def test_chat_explicit_model_not_found_writes_failed_verification(probe_env, monkeypatch):
    config_path, catalog_path = probe_env()
    _install_runner(
        monkeypatch,
        _error_call(
            f"HTTP 404: model not found for {SECRET}",
            category="not_found",
            http_status=404,
        ),
    )

    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["chat"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    chat = result["capabilities"]["chat"]
    assert chat["value"] == "unsupported"
    assert chat["source"] == "runtime_probe"
    assert chat["verificationStatus"] == "verified"
    assert chat["errorCategory"] == "not_found"
    assert chat["httpStatus"] == 404
    assert SECRET not in json.dumps(result)

    state = load_model_catalog_state(catalog_path)
    verification = state["providers"]["lab"]["models"]["probe-model"]["verification"]
    assert verification["status"] == "failed"
    assert verification["errorType"] == "not_found"
    assert verification["httpStatus"] == 404
    assert verification["checkedAt"] == FIXED_TIME
    assert verification["providerFingerprint"] == result["providerFingerprint"]
    assert SECRET not in verification["message"]
    assert len(verification["message"]) <= 240


def test_verification_write_failure_is_not_persisted_and_preserves_catalog(
    probe_env,
    monkeypatch,
):
    config_path, catalog_path = probe_env()
    _seed_catalog(
        catalog_path,
        {"upstreamId": "probe-model", "availability": "pinned", "capabilities": {}},
    )
    original_bytes = catalog_path.read_bytes()
    _install_runner(monkeypatch, _ok_call({"content": "OK"}))

    def _failing_verification(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(probe_service, "record_model_verification", _failing_verification)
    result = probe_service.probe_model_capabilities(
        "lab",
        "probe-model",
        capabilities=["chat"],
        config_path=config_path,
        catalog_path=catalog_path,
    )

    assert result["capabilities"]["chat"]["value"] == "supported"
    assert result["persisted"] is False
    assert result.get("persistError")
    assert catalog_path.read_bytes() == original_bytes


def test_build_probe_runtime_config_constructs_valid_config_for_chat(probe_env):
    config_path, catalog_path = probe_env()
    target = probe_service._resolve_target(
        "lab",
        "probe-model",
        config_path=config_path,
        catalog_path=catalog_path,
    )

    config = probe_service._build_probe_runtime_config(target, capability="chat")

    assert isinstance(config, AppConfig)
    profile = config.llm.get_profile(target["route_id"])
    assert profile.model_ref == MODEL_REF
    assert profile.max_output_tokens == probe_service._PROBE_MAX_OUTPUT_TOKENS["chat"]
    assert profile.streaming is False
    assert profile.retry_policy.max_attempts == 1
    assert target["api_key"] == SECRET
    wrapped = probe_service._ProbeConfig(config, target["route_id"], target["api_key"])
    assert wrapped.get_api_key_for_profile(target["route_id"]) == SECRET


def test_execute_probe_call_extracts_exception_category_and_http_status(probe_env, monkeypatch):
    config_path, catalog_path = probe_env()
    target = probe_service._resolve_target(
        "lab",
        "probe-model",
        config_path=config_path,
        catalog_path=catalog_path,
    )
    monkeypatch.setattr(probe_service, "validate_llm_provider_target", lambda *_a, **_k: None)

    class _FakeClient:
        def __init__(self, *_args, **_kwargs):
            pass

        def close(self):
            pass

    import core.llm as core_llm

    monkeypatch.setattr(core_llm, "LLMClient", _FakeClient)

    def _raise_probe_error(*_args, **_kwargs):
        raise LLMError(
            "auth_error",
            f"HTTP 401 Bearer {SECRET} at https://models.example/v1/chat/completions",
            details={"httpStatus": 401},
        )

    monkeypatch.setattr(probe_service, "invoke_llm", _raise_probe_error)
    result = probe_service._execute_probe_call(
        target,
        capability="chat",
        messages=[{"role": "user", "content": "Reply OK"}],
    )

    assert result["ok"] is False
    assert result["error_category"] == "auth_error"
    assert result["http_status"] == 401
    assert SECRET not in json.dumps(result)
    assert "/chat/completions" not in result["error"]
