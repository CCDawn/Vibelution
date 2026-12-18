"""Tests for the W3 model configuration steward service (no network)."""

from __future__ import annotations

import copy
import json
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import config.operator_config_transaction as transaction_module
from config.llm_identity import provider_discovery_fingerprint
from config.model_catalog import empty_model_catalog_state, save_model_catalog_state
from config.paths import resolve_model_steward_state_path
from config.public_config import read_existing_config_snapshot
from config.toml_writer import dumps_public_config
from core.web.services import model_config_steward_service as steward


SECRET = "sk-steward-test-secret-123456"
ENV_NAME = "VIBELUTION_LLM_STEWARD_TEST_KEY"
FIXED_NOW = datetime(2026, 12, 17, tzinfo=timezone.utc)
FIXED_ISO = "2026-12-17T00:00:00Z"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setenv(ENV_NAME, SECRET)
    monkeypatch.setattr(steward, "list_agents", lambda *args, **kwargs: [])
    monkeypatch.setattr(transaction_module, "reload_config", lambda path: None)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _model(upstream_id: str, *, enabled: bool = True, label: str = "") -> dict:
    return {
        "upstream_id": upstream_id,
        "label": label or upstream_id,
        "enabled": enabled,
    }


def _provider(
    provider_id: str,
    *,
    models: dict | None = None,
    enabled: bool = True,
    base_url: str | None = None,
    auth_kind: str = "api_key",
    credential_ref: str | None = f"env:{ENV_NAME}",
    requires_credential: bool = True,
    protocols: dict | None = None,
    label: str = "",
) -> dict:
    provider: dict = {
        "label": label or provider_id.title(),
        "service_class": "relay",
        "vendor": "multi_model",
        "driver": "openai",
        "auth_kind": auth_kind,
        "requires_credential": requires_credential,
        "enabled": enabled,
        "protocols": protocols
        or {"default": "responses", "allowed": ["responses", "chat_completions"]},
        "models": copy.deepcopy(models if models is not None else {"base": _model("base")}),
    }
    if base_url is not None:
        provider["base_url"] = base_url
    else:
        provider["base_url"] = f"https://{provider_id}.example/v1"
    if credential_ref is not None:
        provider["credential_ref"] = credential_ref
    else:
        provider["credential_ref"] = "none"
    return provider


def _write_config(tmp_path: Path, providers: dict, *, profiles: dict | None = None) -> tuple[Path, Path]:
    first_provider_id = next(iter(providers))
    first_provider = providers[first_provider_id]
    first_model_key = next(iter(first_provider.get("models") or {"base": {}}))
    public = {
        "llm": {
            "schema_version": 2,
            "providers": providers,
            "profiles": profiles
            or {"primary": {"model_ref": f"{first_provider_id}/{first_model_key}"}},
        }
    }
    config_path = tmp_path / "config.toml"
    config_path.write_text(dumps_public_config(public), encoding="utf-8", newline="")
    catalog_path = config_path.with_name("model-catalog-state.json")
    return config_path, catalog_path


def _write_catalog(catalog_path: Path, provider_id: str, provider: dict, models: dict) -> None:
    state = empty_model_catalog_state()
    state["providers"][provider_id] = {
        "providerFingerprint": provider_discovery_fingerprint(provider),
        "status": "reachable",
        "catalogStale": False,
        "lastAttemptAt": FIXED_ISO,
        "lastSuccessAt": FIXED_ISO,
        "lastErrorType": "",
        "models": copy.deepcopy(models),
        "warnings": [],
    }
    save_model_catalog_state(state, catalog_path)


def _install_probe(monkeypatch, handler):
    calls: list[dict] = []

    def fake_probe(provider_id, model_ref, *, capabilities=None, config_path=None, catalog_path=None, cancel_checker=None):
        caps = list(capabilities or [])
        calls.append(
            {
                "providerId": provider_id,
                "modelRef": model_ref,
                "capabilities": caps,
                "configPath": str(config_path or ""),
                "catalogPath": str(catalog_path or ""),
            }
        )
        if callable(handler):
            return copy.deepcopy(handler(provider_id, model_ref, caps))
        return copy.deepcopy(handler)

    monkeypatch.setattr(steward, "probe_model_capabilities", fake_probe)
    return calls


def _capability_entry(
    capability: str,
    *,
    value: str = "supported",
    verification: str = "verified",
    source: str | None = None,
    error: str = "",
    category: str = "",
    http_status: int | None = None,
) -> dict:
    entry = {
        "value": value,
        "source": source
        if source is not None
        else ("runtime_probe" if capability != "reasoning_effort" else "config_declared"),
        "verificationStatus": verification,
        "checkedAt": FIXED_ISO,
        "error": error,
        "errorCategory": category,
    }
    if http_status is not None:
        entry["httpStatus"] = http_status
    return entry


def _success_result(provider_id: str, model_ref: str, capabilities: list[str], *, probes_used: int = 1, provider_fingerprint: str = "") -> dict:
    cap_map: dict[str, dict] = {}
    for capability in capabilities:
        if capability == "reasoning_effort":
            cap_map[capability] = _capability_entry(capability, verification="declared")
        elif capability == "context_window":
            cap_map[capability] = {
                "value": 128000,
                "source": "config_declared",
                "verificationStatus": "declared",
                "checkedAt": FIXED_ISO,
                "error": "",
            }
        else:
            cap_map[capability] = _capability_entry(capability)
    return {
        "ok": True,
        "modelRef": model_ref,
        "providerId": provider_id,
        "providerFingerprint": provider_fingerprint,
        "checkedAt": FIXED_ISO,
        "capabilities": cap_map,
        "probesUsed": probes_used,
        "probeBudget": 3,
        "persisted": True,
        "error": "",
    }


def _failure_result(
    provider_id: str,
    model_ref: str,
    *,
    error: str,
    category: str = "",
    http_status: int | None = None,
    value: str = "unknown",
    verification: str = "failed",
    probes_used: int = 1,
) -> dict:
    chat = _capability_entry(
        "chat",
        value=value,
        verification=verification,
        error=error,
        category=category,
        http_status=http_status,
    )
    tool = _capability_entry(
        "tool_calling",
        value="unknown",
        verification="failed",
        error="",
    )
    return {
        "ok": True,
        "modelRef": model_ref,
        "providerId": provider_id,
        "providerFingerprint": "",
        "checkedAt": FIXED_ISO,
        "capabilities": {"chat": chat, "tool_calling": tool},
        "probesUsed": probes_used,
        "probeBudget": 3,
        "persisted": True,
        "error": "",
    }


def _provider_result(result: dict, provider_id: str = "lab") -> dict:
    return next(item for item in result["providers"] if item["providerId"] == provider_id)


def test_disabled_provider_success_plans_then_enables_with_transaction(tmp_path, monkeypatch):
    provider = _provider(
        "lab",
        enabled=False,
        models={"base": _model("base", enabled=False)},
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )

    before = config_path.read_bytes()
    plan = steward.run_config_steward_round(
        apply=False,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
    )
    assert plan["ok"] is True
    assert calls == []
    assert plan["changes"] == []
    assert config_path.read_bytes() == before
    assert not catalog_path.exists()
    assert not resolve_model_steward_state_path(config_path).exists()
    planned = _provider_result(plan)
    assert planned["status"] == "skipped"
    assert planned["message"] == "plan_only"
    assert planned["enabledAfter"] is False
    assert any(item["action"] == "probe_provider_representative" for item in plan["plannedChanges"])

    applied = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
    )
    assert applied["ok"] is True
    assert len(calls) == 1
    assert calls[0]["modelRef"] == "lab/base"
    assert calls[0]["capabilities"] == ["chat", "tool_calling"]
    result_provider = _provider_result(applied)
    assert result_provider["status"] == "healthy"
    assert result_provider["enabledAfter"] is True
    assert result_provider["changed"] is True
    assert result_provider["probesUsed"] == 1

    raw = read_existing_config_snapshot(config_path)
    assert raw["llm"]["providers"]["lab"]["enabled"] is True
    assert raw["llm"]["providers"]["lab"]["models"]["base"]["enabled"] is True

    actions = {change["action"] for change in applied["changes"]}
    assert actions == {"enable_provider", "enable_model"}
    for change in applied["changes"]:
        assert change["verified"] is True
        assert change["transactionHash"]
        assert change["transaction"]["hash"] == change["transactionHash"]
        assert change["rollback"]["operationId"]
        assert change["before"] != change["after"]
    assert applied["audit"]
    assert applied["budget"]["usedCalls"] == 1
    assert SECRET not in json.dumps(applied)

    state_path = resolve_model_steward_state_path(config_path)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["providers"]["lab"]["consecutiveFailures"] == 0
    assert state["providers"]["lab"]["lastSuccessAt"] == FIXED_ISO
    assert state["providers"]["lab"]["backoffUntil"] == ""
    assert SECRET not in state_path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("error", "category", "http_status", "value", "verification", "expected"),
    [
        ("HTTP 401 Unauthorized", "auth_error", 401, "unknown", "failed", "auth"),
        ("HTTP 402 Payment Required: Insufficient Balance", "quota_error", 402, "unknown", "failed", "balance"),
        ("429 Too Many Requests", "rate_limit", 429, "unknown", "failed", "rate_limit"),
        ("request timed out", "timeout", None, "unknown", "failed", "timeout"),
        ("model not found: base", "other", None, "unsupported", "verified", "model_missing"),
        ("invalid response schema", "provider_protocol_error", None, "unknown", "failed", "protocol"),
    ],
)
def test_failure_kinds_do_not_disable_and_set_backoff(
    tmp_path, monkeypatch, error, category, http_status, value, verification, expected
):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    before = config_path.read_bytes()
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _failure_result(
            pid,
            ref,
            error=error,
            category=category,
            http_status=http_status,
            value=value,
            verification=verification,
            probes_used=1,
        ),
    )
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
    )
    assert result["ok"] is True
    assert len(calls) == 1
    provider_result = _provider_result(result)
    assert provider_result["status"] == "unhealthy"
    assert provider_result["failureKind"] == expected
    assert provider_result["enabledAfter"] is True
    assert provider_result["changed"] is False
    assert provider_result["probesUsed"] == 1
    assert provider_result["backoffUntil"] == "2026-12-17T00:15:00Z"
    assert config_path.read_bytes() == before
    assert result["changes"] == []
    assert any(item["action"] == "disable_provider" for item in result["proposals"])
    assert any(item["action"] == "change_default_model" for item in result["proposals"])
    assert all(item["executed"] is False for item in result["proposals"])

    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert state["providers"]["lab"]["failureKind"] == expected
    assert state["providers"]["lab"]["consecutiveFailures"] == 1
    assert state["providers"]["lab"]["backoffUntil"] == "2026-12-17T00:15:00Z"
    assert SECRET not in json.dumps(result)
    assert SECRET not in json.dumps(state)


def test_failure_backoff_progression_and_forced_recheck_respects_backoff(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _failure_result(
            pid, ref, error="401 Unauthorized", category="auth_error", http_status=401, probes_used=1
        ),
    )

    t0 = FIXED_NOW
    first = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=t0
    )
    assert len(calls) == 1
    assert _provider_result(first)["backoffUntil"] == _iso(t0 + timedelta(minutes=15))

    during = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=t0 + timedelta(minutes=5),
    )
    assert len(calls) == 1
    assert _provider_result(during)["status"] == "skipped"
    assert _provider_result(during)["message"] == "backoff_active"
    assert _provider_result(during)["failureKind"] == "auth"
    assert _provider_result(during)["probesUsed"] == 0

    t2 = t0 + timedelta(minutes=16)
    second = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=t2
    )
    assert len(calls) == 2
    assert _provider_result(second)["backoffUntil"] == _iso(t2 + timedelta(hours=1))

    t3 = t2 + timedelta(hours=1, minutes=1)
    third = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=t3
    )
    assert len(calls) == 3
    assert _provider_result(third)["backoffUntil"] == _iso(t3 + timedelta(hours=6))

    still_backoff = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=t3 + timedelta(hours=1),
    )
    assert len(calls) == 3
    assert _provider_result(still_backoff)["message"] == "backoff_active"

    forced_time = t3 + timedelta(hours=2)
    forced = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=forced_time,
        force_provider_ids=["lab"],
    )
    assert len(calls) == 3
    forced_result = _provider_result(forced)
    assert forced_result["status"] == "skipped"
    assert forced_result["message"] == "backoff_active"
    assert forced_result["failureKind"] == "auth"
    assert forced_result["backoffUntil"] == _iso(t3 + timedelta(hours=6))
    assert forced_result["nextCheckAt"] == _iso(t3 + timedelta(hours=6))
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert state["providers"]["lab"]["consecutiveFailures"] == 3

    expired_time = t3 + timedelta(hours=6, minutes=1)
    expired = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=expired_time,
        force_provider_ids=["lab"],
    )
    assert len(calls) == 4
    assert _provider_result(expired)["failureKind"] == "auth"
    assert _provider_result(expired)["backoffUntil"] == _iso(expired_time + timedelta(hours=6))
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert state["providers"]["lab"]["consecutiveFailures"] == 4


def test_missing_credentials_and_missing_base_url_never_probe_or_enable(tmp_path, monkeypatch):
    monkeypatch.delenv("VIBELUTION_LLM_STEWARD_MISSING_KEY", raising=False)
    nocred = _provider(
        "nocred",
        enabled=False,
        credential_ref="env:VIBELUTION_LLM_STEWARD_MISSING_KEY",
        models={"m": _model("m", enabled=False)},
    )
    nobase = _provider(
        "nobase",
        enabled=False,
        base_url=None,
        models={"m": _model("m", enabled=False)},
    )
    nobase.pop("base_url", None)
    noauth = _provider(
        "noauth",
        enabled=True,
        auth_kind="none",
        credential_ref="none",
        requires_credential=False,
        models={"m": _model("m", enabled=True)},
    )
    config_path, catalog_path = _write_config(
        tmp_path, {"nocred": nocred, "nobase": nobase, "noauth": noauth}
    )
    before = config_path.read_bytes()
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    result = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_NOW
    )
    assert [call["modelRef"] for call in calls] == ["noauth/m"]
    nocred_result = _provider_result(result, "nocred")
    assert nocred_result["status"] == "skipped"
    assert nocred_result["credentialReady"] is False
    assert nocred_result["failureKind"] == "config"
    assert nocred_result["enabledAfter"] is False
    nobase_result = _provider_result(result, "nobase")
    assert nobase_result["status"] == "config_error"
    assert nobase_result["failureKind"] == "config"
    assert nobase_result["enabledAfter"] is False
    noauth_result = _provider_result(result, "noauth")
    assert noauth_result["status"] == "healthy"
    assert noauth_result["credentialReady"] is True
    assert config_path.read_bytes() == before
    assert result["changes"] == []


def test_subscription_provider_is_probed_without_api_key(tmp_path, monkeypatch):
    subscription = {
        "label": "Subscription",
        "service_class": "official_api",
        "vendor": "openai",
        "driver": "openai",
        "base_url": "https://api.openai.com/v1",
        "auth_kind": "oauth",
        "credential_ref": "oauth:chatgpt",
        "requires_credential": True,
        "enabled": True,
        "protocols": {"default": "responses", "allowed": ["responses"]},
        "models": {"gpt": _model("gpt-5", label="GPT")},
    }
    original_resolve = steward.resolve_credential_ref

    def fake_resolve(ref, **kwargs):
        if ref == "oauth:chatgpt":
            return SimpleNamespace(
                state="configured",
                secret="oauth-test-token-123456" if kwargs.get("resolve_secret") else "",
            )
        return original_resolve(ref, **kwargs)

    monkeypatch.setattr(steward, "resolve_credential_ref", fake_resolve)
    config_path, catalog_path = _write_config(tmp_path, {"sub": subscription})
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    result = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_NOW
    )
    assert [call["modelRef"] for call in calls] == ["sub/gpt"]
    provider_result = _provider_result(result, "sub")
    assert provider_result["status"] == "healthy"
    assert provider_result["credentialReady"] is True
    assert provider_result["message"] == "verified"


def test_success_cache_fingerprint_change_and_explicit_recheck(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    t0 = FIXED_NOW
    first = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=t0
    )
    assert len(calls) == 1
    assert _provider_result(first)["status"] == "healthy"
    state_path = resolve_model_steward_state_path(config_path)
    state_bytes = state_path.read_bytes()

    cached = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=t0 + timedelta(hours=1),
    )
    assert len(calls) == 1
    cached_provider = _provider_result(cached)
    assert cached_provider["status"] == "healthy"
    assert cached_provider["cacheHit"] is True
    assert cached_provider["probesUsed"] == 0
    assert state_path.read_bytes() == state_bytes

    # Fingerprint change invalidates the six-hour success cache.
    changed_provider = _provider(
        "lab", enabled=True, base_url="https://lab2.example/v1", models={"base": _model("base", enabled=True)}
    )
    _write_config(tmp_path, {"lab": changed_provider})
    t2 = t0 + timedelta(hours=2)
    fingerprinted = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=t2
    )
    assert len(calls) == 2
    assert _provider_result(fingerprinted)["status"] == "healthy"
    assert _provider_result(fingerprinted)["cacheHit"] is False
    assert _provider_result(fingerprinted)["fingerprint"] != cached_provider["fingerprint"]

    # Explicit request queues a single-provider recheck that bypasses cache once.
    request = steward.request_provider_recheck(
        "lab",
        reason="manual_recheck",
        config_path=config_path,
        now=t2 + timedelta(hours=1),
    )
    assert request["ok"] is True
    assert request["queued"] is True
    pending_state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "lab" in pending_state["pendingRechecks"]

    rechecked = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=t2 + timedelta(hours=1),
    )
    assert len(calls) == 3
    assert _provider_result(rechecked)["status"] == "healthy"
    final_state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "lab" not in final_state["pendingRechecks"]

    # force_provider_ids also bypasses the success cache.
    forced = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=t2 + timedelta(hours=2),
        force_provider_ids=["lab"],
    )
    assert len(calls) == 4
    assert _provider_result(forced)["status"] == "healthy"


def test_round_budget_caps_probes_and_marks_deferred(tmp_path, monkeypatch):
    providers = {
        f"p{i}": _provider(f"p{i}", enabled=True, models={"m": _model("m", enabled=True)})
        for i in range(1, 4)
    }
    config_path, catalog_path = _write_config(tmp_path, providers)
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=2),
    )
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        round_budget=2,
    )
    assert len(calls) == 1
    assert result["budget"] == {"maxCalls": 2, "usedCalls": 2, "remainingCalls": 0}
    assert _provider_result(result, "p1")["status"] == "healthy"
    assert _provider_result(result, "p2")["status"] == "deferred"
    assert _provider_result(result, "p3")["status"] == "deferred"
    assert any(
        item["providerId"] == "p2" and item["reason"] == "insufficient_round_budget"
        for item in result["deferred"]
    )
    assert SECRET not in json.dumps(result)


def test_explicit_force_provider_ids_scopes_round_to_named_provider(tmp_path, monkeypatch):
    lab = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    other = _provider("other", enabled=False, models={"base": _model("base", enabled=False)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": lab, "other": other})
    before = config_path.read_bytes()
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        force_provider_ids=["lab"],
    )
    assert [call["modelRef"] for call in calls] == ["lab/base"]
    assert result["budget"] == {"maxCalls": 20, "usedCalls": 1, "remainingCalls": 19}
    lab_result = _provider_result(result, "lab")
    assert lab_result["status"] == "healthy"
    other_result = _provider_result(result, "other")
    assert other_result["status"] == "skipped"
    assert other_result["message"] == "out_of_scope"
    assert other_result["enabledAfter"] is False
    assert other_result["probesUsed"] == 0
    assert other_result["changed"] is False
    assert config_path.read_bytes() == before
    assert result["changes"] == []
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert "lab" in state["providers"]
    assert "other" not in state["providers"]


def test_pending_recheck_does_not_block_other_due_providers(tmp_path, monkeypatch):
    lab = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    other = _provider("other", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": lab, "other": other})
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    t0 = FIXED_NOW
    first = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=t0
    )
    assert sorted(call["modelRef"] for call in calls) == ["lab/base", "other/base"]
    assert first["budget"]["usedCalls"] == 2

    t1 = t0 + timedelta(minutes=30)
    request = steward.request_provider_recheck(
        "lab", reason="manual_recheck", config_path=config_path, now=t1
    )
    assert request["ok"] is True
    assert request["queued"] is True

    # Make only the other provider's fingerprint stale while lab remains cached.
    other_changed = _provider(
        "other",
        enabled=True,
        base_url="https://other2.example/v1",
        models={"base": _model("base", enabled=True)},
    )
    _write_config(tmp_path, {"lab": lab, "other": other_changed})
    second = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=t1
    )
    assert len(calls) == 4
    assert {call["modelRef"] for call in calls[2:]} == {"lab/base", "other/base"}
    assert _provider_result(second, "lab")["status"] == "healthy"
    assert _provider_result(second, "other")["status"] == "healthy"
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert "lab" not in state["pendingRechecks"]


def test_single_model_probed_once_and_probes_used_deduction(tmp_path, monkeypatch):
    provider = _provider(
        "lab",
        enabled=True,
        models={"base": _model("base", enabled=True)},
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    agents = [
        {
            "agentId": "agent-1",
            "status": "active",
            "llmBindings": {
                "dialogue": {"modelId": "lab/base"},
                "vision": {"modelId": "lab/base"},
            },
        }
    ]
    monkeypatch.setattr(steward, "list_agents", lambda *args, **kwargs: agents)
    candidates = [
        {"providerId": "lab", "modelRef": "lab/base", "capabilities": ["chat"]},
        {"provider_id": "lab", "model_ref": "lab/base", "capabilities": ["image_input"]},
    ]
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=2),
    )
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        candidates=candidates,
        round_budget=5,
    )
    assert len(calls) == 1
    assert calls[0]["modelRef"] == "lab/base"
    assert set(calls[0]["capabilities"]) >= {"chat", "tool_calling", "image_input"}
    assert result["budget"]["usedCalls"] == 2
    assert result["budget"]["remainingCalls"] == 3
    assert len(result["bindingChecks"]) == 2
    assert all(check["needsRepair"] is False for check in result["bindingChecks"])
    assert all(check["changedBinding"] is False for check in result["bindingChecks"])


def test_binding_model_deferred_when_budget_is_short(tmp_path, monkeypatch):
    provider = _provider(
        "lab",
        enabled=True,
        models={
            "base": _model("base", enabled=True),
            "other": _model("other", enabled=True),
        },
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    agents = [
        {
            "agentId": "agent-1",
            "status": "active",
            "llmBindings": {"dialogue": {"modelId": "lab/other"}},
        }
    ]
    monkeypatch.setattr(steward, "list_agents", lambda *args, **kwargs: agents)
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        round_budget=3,
    )
    assert [call["modelRef"] for call in calls] == ["lab/base"]
    assert any(
        item["modelRef"] == "lab/other" and item["reason"] == "insufficient_round_budget"
        for item in result["deferred"]
    )
    assert result["bindingChecks"][0]["modelRef"] == "lab/other"


def test_apply_false_never_probes_or_writes_any_file(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    _write_catalog(
        catalog_path,
        "lab",
        provider,
        {
            "base": {
                "upstreamId": "base",
                "label": "Base",
                "availability": "observed",
                "capabilities": {"chat": {"value": "supported", "source": "runtime_probe"}},
            }
        },
    )
    before_files = {path.name for path in tmp_path.iterdir()}
    before_config = config_path.read_bytes()
    before_catalog = catalog_path.read_bytes()
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: (_ for _ in ()).throw(AssertionError("probe must not run in plan mode")),
    )
    result = steward.run_config_steward_round(
        apply=False,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
    )
    assert result["ok"] is True
    assert calls == []
    assert config_path.read_bytes() == before_config
    assert catalog_path.read_bytes() == before_catalog
    assert {path.name for path in tmp_path.iterdir()} == before_files
    assert not resolve_model_steward_state_path(config_path).exists()
    assert result["changes"] == []
    assert result["budget"]["usedCalls"] == 0
    provider_result = _provider_result(result)
    assert provider_result["status"] == "skipped"
    assert provider_result["message"] == "plan_only"


def test_only_requested_observed_candidate_is_pinned(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    _write_catalog(
        catalog_path,
        "lab",
        provider,
        {
            "obs-model": {
                "upstreamId": "obs-upstream",
                "label": "Observed",
                "availability": "observed",
                "capabilities": {},
            },
            "other-model": {
                "upstreamId": "other-upstream",
                "label": "Other",
                "availability": "observed",
                "capabilities": {},
            },
        },
    )
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    candidates = [{"providerId": "lab", "modelRef": "lab/obs-model", "capabilities": ["chat"]}]
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        candidates=candidates,
    )
    assert [call["modelRef"] for call in calls] == ["lab/base", "lab/obs-model"]
    raw = read_existing_config_snapshot(config_path)
    models = raw["llm"]["providers"]["lab"]["models"]
    assert "obs-model" in models
    assert models["obs-model"]["upstream_id"] == "obs-upstream"
    assert models["obs-model"]["enabled"] is True
    assert "other-model" not in models
    pin_changes = [change for change in result["changes"] if change["action"] == "pin_model"]
    assert len(pin_changes) == 1
    assert pin_changes[0]["modelRef"] == "lab/obs-model"
    assert pin_changes[0]["verified"] is True
    assert result["candidateChecks"][0]["status"] == "pinned"
    assert result["candidateChecks"][0]["pinned"] is True
    assert SECRET not in json.dumps(result)


def test_observed_candidate_not_pinned_when_provider_fails(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    _write_catalog(
        catalog_path,
        "lab",
        provider,
        {
            "obs-model": {
                "upstreamId": "obs-upstream",
                "label": "Observed",
                "availability": "observed",
                "capabilities": {},
            }
        },
    )
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _failure_result(
            pid, ref, error="401 Unauthorized", category="auth_error", http_status=401, probes_used=1
        ),
    )
    before = config_path.read_bytes()
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        candidates=[{"providerId": "lab", "modelRef": "lab/obs-model"}],
    )
    assert [call["modelRef"] for call in calls] == ["lab/base"]
    assert config_path.read_bytes() == before
    assert "obs-model" not in read_existing_config_snapshot(config_path)["llm"]["providers"]["lab"]["models"]
    assert result["changes"] == []
    assert result["candidateChecks"][0]["pinned"] is False
    assert result["candidateChecks"][0]["status"] == "failed"


def test_binding_checks_include_vision_slot_missing_model_and_do_not_mutate(tmp_path, monkeypatch):
    provider = _provider(
        "lab",
        enabled=True,
        models={
            "text-model": _model("text-model", enabled=True),
            "vision-model": _model("vision-model", enabled=True),
        },
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    agents = [
        {
            "agentId": "agent-1",
            "status": "active",
            "llmBindings": {
                "dialogue": {"modelId": "lab/text-model"},
                "vision": {"modelId": "lab/vision-model"},
            },
        },
        {
            "agentId": "agent-2",
            "status": "archived",
            "llmBindings": {"dialogue": {"modelId": "lab/text-model"}},
        },
        {
            "agentId": "agent-3",
            "status": "active",
            "llmBindings": {"dialogue": {"modelId": "lab/does-not-exist"}},
        },
    ]
    original_agents = copy.deepcopy(agents)
    monkeypatch.setattr(steward, "list_agents", lambda *args, **kwargs: agents)
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
    )
    assert [call["modelRef"] for call in calls] == ["lab/text-model", "lab/vision-model"]
    by_ref = {call["modelRef"]: call["capabilities"] for call in calls}
    assert set(by_ref["lab/text-model"]) >= {"chat", "tool_calling", "reasoning_effort"}
    assert "image_input" in by_ref["lab/vision-model"]

    checks = result["bindingChecks"]
    assert len(checks) == 3
    assert {check["agentId"] for check in checks} == {"agent-1", "agent-3"}
    dialogue = next(check for check in checks if check["agentId"] == "agent-1" and check["slot"] == "dialogue")
    vision = next(check for check in checks if check["agentId"] == "agent-1" and check["slot"] == "vision")
    missing = next(check for check in checks if check["agentId"] == "agent-3")
    assert dialogue["modelExists"] is True
    assert dialogue["providerEnabled"] is True
    assert dialogue["credentialReady"] is True
    assert dialogue["needsRepair"] is False
    assert dialogue["changedBinding"] is False
    assert vision["modelExists"] is True
    assert vision["requiredCapabilities"] == ["image_input"]
    assert vision["capabilities"]["image_input"]["value"] == "supported"
    assert vision["needsRepair"] is False
    assert missing["modelExists"] is False
    assert missing["needsRepair"] is True
    assert "model_not_found" in missing["reasons"]
    assert agents == original_agents


def test_vision_unsupported_capability_marks_binding_repair_needed(tmp_path, monkeypatch):
    provider = _provider(
        "lab",
        enabled=True,
        models={
            "text-model": _model("text-model", enabled=True),
            "vision-model": _model("vision-model", enabled=True),
        },
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    agents = [
        {
            "agentId": "agent-1",
            "status": "active",
            "llmBindings": {"dialogue": {"modelId": "lab/text-model"}, "vision": {"modelId": "lab/vision-model"}},
        }
    ]
    monkeypatch.setattr(steward, "list_agents", lambda *args, **kwargs: agents)

    def handler(pid, ref, caps):
        if ref == "lab/vision-model":
            return {
                "ok": True,
                "modelRef": ref,
                "providerId": pid,
                "checkedAt": FIXED_ISO,
                "capabilities": {
                    "image_input": _capability_entry(
                        "image_input",
                        value="unsupported",
                        verification="verified",
                        error="does not support image input",
                    )
                },
                "probesUsed": 1,
                "probeBudget": 3,
                "persisted": True,
                "error": "",
            }
        return _success_result(pid, ref, caps, probes_used=1)

    _install_probe(monkeypatch, handler)
    result = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_NOW
    )
    vision = next(check for check in result["bindingChecks"] if check["slot"] == "vision")
    assert vision["capabilities"]["image_input"]["value"] == "unsupported"
    assert vision["needsRepair"] is True
    assert "image_input_unsupported" in vision["reasons"]
    assert agents[0]["llmBindings"]["vision"]["modelId"] == "lab/vision-model"


def test_high_risk_actions_stay_in_proposals_and_output_is_sanitized(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    before = config_path.read_bytes()
    long_error = (
        f"HTTP 402 Payment Required for https://lab.example/v1/chat?api_key={SECRET} "
        f"Authorization: Bearer {SECRET} " + ("x" * 400)
    )
    _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _failure_result(
            pid,
            ref,
            error=long_error,
            category="quota_error",
            http_status=402,
            probes_used=1,
        ),
    )
    result = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_NOW
    )
    assert result["ok"] is True
    assert config_path.read_bytes() == before
    raw = read_existing_config_snapshot(config_path)
    assert raw["llm"]["providers"]["lab"]["enabled"] is True
    assert raw["llm"]["profiles"]["primary"]["model_ref"] == "lab/base"
    actions = {proposal["action"] for proposal in result["proposals"]}
    assert "disable_provider" in actions
    assert "change_default_model" in actions
    assert all(proposal["executed"] is False for proposal in result["proposals"])
    assert result["changes"] == []
    blob = json.dumps(result)
    assert SECRET not in blob
    assert "Authorization" not in blob
    assert "Bearer" not in blob
    assert "https://lab.example/v1" not in blob
    message = _provider_result(result)["message"]
    assert len(message) <= 240
    assert SECRET not in message
    assert _provider_result(result)["failureKind"] == "balance"


def test_state_corruption_recovery_and_write_failure_preserve_old_file(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    state_path = resolve_model_steward_state_path(config_path)
    state_path.write_text("{not-valid-json", encoding="utf-8")
    _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    result = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_NOW
    )
    assert result["ok"] is True
    assert "state_file_corrupted" in result["warnings"]
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["providers"]["lab"]["status"] == "healthy"
    assert SECRET not in state_path.read_text(encoding="utf-8")
    old_bytes = state_path.read_bytes()

    def fail_write(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(steward, "atomic_write_json", fail_write)
    second = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW + timedelta(hours=1),
        force_provider_ids=["lab"],
    )
    assert second["ok"] is True
    assert "state_file_write_failed" in second["warnings"]
    assert state_path.read_bytes() == old_bytes
    assert SECRET not in json.dumps(second)


def test_transaction_failure_and_readback_mismatch_never_report_success(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=False, models={"base": _model("base", enabled=False)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    before = config_path.read_bytes()
    _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )

    def failing_apply(prepared, *, participants=()):
        raise steward.OperatorConfigTransactionError(
            status="rolled_back",
            operation_id="op-fail",
            manifest_path=tmp_path / "manifest.json",
        )

    monkeypatch.setattr(steward, "apply_operator_config_transaction", failing_apply)
    result = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_NOW
    )
    assert result["ok"] is False
    assert result["changes"] == []
    provider_result = _provider_result(result)
    assert provider_result["enabledAfter"] is False
    assert provider_result["changed"] is False
    assert config_path.read_bytes() == before
    assert result["errors"][0]["error"] == "transaction_failed"
    assert result["errors"][0]["operationId"] == "op-fail"

    def noop_apply(prepared, *, participants=()):
        return {
            "status": "completed",
            "operationId": "op-noop",
            "hash": "deadbeef",
            "manifestPath": str(tmp_path / "manifest.json"),
        }

    monkeypatch.setattr(steward, "apply_operator_config_transaction", noop_apply)
    result2 = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW + timedelta(minutes=5),
    )
    assert result2["ok"] is False
    assert result2["changes"] == []
    assert config_path.read_bytes() == before
    assert _provider_result(result2)["enabledAfter"] is False
    assert result2["errors"][0]["error"] == "readback_mismatch"


def test_sanitize_and_failure_classification_boundaries():
    assert steward._classify_failure(http_status=402, message="payment required") == "balance"
    assert steward._classify_failure(message="HTTP 402 Payment Required: Insufficient Balance") == "balance"
    assert steward._classify_failure(message="insufficient_balance") == "balance"
    assert steward._classify_failure(http_status=401, message="bad token") == "auth"
    assert steward._classify_failure(message="401 Unauthorized") == "auth"
    assert steward._classify_failure(http_status=429, message="slow down") == "rate_limit"
    assert steward._classify_failure(message="429 Too Many Requests") == "rate_limit"
    assert steward._classify_failure(message="model not found") == "model_missing"
    assert steward._classify_failure(message="invalid json schema", error_category="provider_protocol_error") == "protocol"
    assert steward._classify_failure(message="probe_busy") == "busy"
    assert steward._classify_failure(message="request timed out") == "timeout"
    assert steward._coerce_round_budget(25) == 20
    assert steward._coerce_round_budget(999) == 20
    assert steward._coerce_round_budget(-5) == 0
    assert steward._coerce_round_budget(None) == 20

    raw = (
        f"Authorization: Bearer {SECRET} api_key={SECRET} "
        f"url=https://relay.example/v1/chat?key={SECRET} " + ("z" * 400)
    )
    clean = steward._sanitize_text(raw, secrets=(SECRET,))
    assert SECRET not in clean
    assert "Authorization" not in clean
    assert "Bearer" not in clean
    assert "https://relay.example/v1" not in clean
    assert "https://relay.example" in clean
    assert len(clean) <= 240


def test_request_provider_recheck_rejects_unknown_provider(tmp_path):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, _catalog_path = _write_config(tmp_path, {"lab": provider})
    unknown = steward.request_provider_recheck(
        "missing", reason="x", config_path=config_path, now=FIXED_NOW
    )
    assert unknown["ok"] is False
    assert unknown["error"] == "unknown_provider"
    invalid = steward.request_provider_recheck(
        "Bad Id", reason="x", config_path=config_path, now=FIXED_NOW
    )
    assert invalid["ok"] is False
    assert invalid["error"] == "invalid_provider_id"


def _fallback_probe_result(
    provider_id: str,
    model_ref: str,
    *,
    source: str,
    verification: str,
    error: str = "",
    category: str = "",
    http_status: int | None = None,
    value: str = "supported",
    probes_used: int = 1,
    extra_capabilities: dict | None = None,
    top_error: str = "",
    top_ok: bool = True,
) -> dict:
    capabilities = {
        "chat": _capability_entry(
            "chat",
            value=value,
            verification=verification,
            source=source,
            error=error,
            category=category,
            http_status=http_status,
        )
    }
    if extra_capabilities:
        capabilities.update(copy.deepcopy(extra_capabilities))
    return {
        "ok": top_ok,
        "modelRef": model_ref,
        "providerId": provider_id,
        "providerFingerprint": "",
        "checkedAt": FIXED_ISO,
        "capabilities": capabilities,
        "probesUsed": probes_used,
        "probeBudget": 3,
        "persisted": True,
        "error": top_error,
    }


def _write_state_file(config_path: Path, providers: dict, models: dict, pending: dict | None = None) -> None:
    state = {
        "schemaVersion": 1,
        "providers": providers,
        "models": models,
        "pendingRechecks": pending or {},
        "audit": [],
        "updatedAt": FIXED_ISO,
    }
    resolve_model_steward_state_path(config_path).write_text(
        json.dumps(state, ensure_ascii=False), encoding="utf-8"
    )


@pytest.mark.parametrize(
    ("source", "verification", "category", "http_status", "error", "expected"),
    [
        ("config_declared", "declared", "timeout", 408, "request timed out", "timeout"),
        ("config_declared", "declared", "auth_error", 401, "401 Unauthorized", "auth"),
        ("model_catalog", "verified", "timeout", None, "request timed out", "timeout"),
        ("config_declared", "declared", "", None, "", "unknown"),
    ],
)
def test_declared_or_catalog_fallback_provider_is_not_healthy(
    tmp_path, monkeypatch, source, verification, category, http_status, error, expected
):
    provider = _provider("lab", enabled=False, models={"base": _model("base", enabled=False)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    before = config_path.read_bytes()
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _fallback_probe_result(
            pid,
            ref,
            source=source,
            verification=verification,
            category=category,
            http_status=http_status,
            error=error,
            extra_capabilities={
                "tool_calling": _capability_entry(
                    "tool_calling",
                    value="unknown",
                    verification="failed",
                    source="runtime_probe",
                    error="",
                )
            },
        ),
    )
    result = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_NOW
    )
    assert len(calls) == 1
    presult = _provider_result(result)
    assert presult["status"] in {"unhealthy", "config_error"}
    assert presult["failureKind"] == expected
    assert presult["enabledAfter"] is False
    assert presult["changed"] is False
    assert presult["backoffUntil"] == _iso(FIXED_NOW + timedelta(minutes=15))
    assert result["changes"] == []
    assert config_path.read_bytes() == before
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert state["providers"]["lab"]["failureKind"] == expected
    assert state["providers"]["lab"]["consecutiveFailures"] == 1


def test_catalog_verified_supported_forced_recheck_timeout_fails_and_backs_off(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    _write_catalog(
        catalog_path,
        "lab",
        provider,
        {
            "base": {
                "upstreamId": "base",
                "label": "Base",
                "availability": "observed",
                "capabilities": {
                    "chat": {"value": "supported", "source": "runtime_probe", "verification_status": "verified"}
                },
            }
        },
    )
    _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    first = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_NOW
    )
    assert _provider_result(first)["status"] == "healthy"

    _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _fallback_probe_result(
            pid,
            ref,
            source="model_catalog",
            verification="verified",
            category="timeout",
            http_status=408,
            error="",
            extra_capabilities={
                "tool_calling": _capability_entry(
                    "tool_calling",
                    value="unknown",
                    verification="failed",
                    source="runtime_probe",
                    error="request timed out",
                    category="timeout",
                    http_status=408,
                )
            },
        ),
    )
    second_time = FIXED_NOW + timedelta(minutes=30)
    forced = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=second_time,
        force_provider_ids=["lab"],
    )
    presult = _provider_result(forced)
    assert presult["status"] == "unhealthy"
    assert presult["failureKind"] == "timeout"
    assert presult["cacheHit"] is False
    assert presult["backoffUntil"] == _iso(second_time + timedelta(minutes=15))
    assert presult["changed"] is False
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert state["providers"]["lab"]["failureKind"] == "timeout"
    assert state["providers"]["lab"]["lastSuccessAt"] == FIXED_ISO
    assert state["providers"]["lab"]["backoffUntil"] == _iso(second_time + timedelta(minutes=15))


@pytest.mark.parametrize(
    ("source", "verification"),
    [("config_declared", "declared"), ("model_catalog", "verified")],
)
def test_candidate_fallback_is_never_pinned(tmp_path, monkeypatch, source, verification):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    _write_catalog(
        catalog_path,
        "lab",
        provider,
        {
            "obs-model": {
                "upstreamId": "obs-upstream",
                "label": "Observed",
                "availability": "observed",
                "capabilities": {
                    "chat": {"value": "supported", "source": "runtime_probe", "verification_status": "verified"}
                },
            }
        },
    )
    before = config_path.read_bytes()

    def handler(pid, ref, caps):
        if ref == "lab/obs-model":
            return _fallback_probe_result(
                pid,
                ref,
                source=source,
                verification=verification,
                category="timeout",
                http_status=408,
                error="request timed out",
            )
        return _success_result(pid, ref, caps, probes_used=1)

    calls = _install_probe(monkeypatch, handler)
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        candidates=[{"providerId": "lab", "modelRef": "lab/obs-model", "capabilities": ["chat"]}],
    )
    assert [call["modelRef"] for call in calls] == ["lab/base", "lab/obs-model"]
    assert result["changes"] == []
    assert config_path.read_bytes() == before
    assert "obs-model" not in read_existing_config_snapshot(config_path)["llm"]["providers"]["lab"]["models"]
    check = result["candidateChecks"][0]
    assert check["pinned"] is False
    assert check["verified"] is False
    assert check["status"] == "failed"
    assert check["reason"] == "timeout"


def test_runtime_unsupported_capability_blocks_candidate_success(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    _write_catalog(
        catalog_path,
        "lab",
        provider,
        {
            "obs-model": {
                "upstreamId": "obs-upstream",
                "label": "Observed",
                "availability": "observed",
                "capabilities": {},
            }
        },
    )
    before = config_path.read_bytes()

    def handler(pid, ref, caps):
        if ref == "lab/obs-model":
            return {
                "ok": True,
                "modelRef": ref,
                "providerId": pid,
                "checkedAt": FIXED_ISO,
                "capabilities": {
                    "chat": _capability_entry("chat", value="supported", verification="verified"),
                    "image_input": _capability_entry(
                        "image_input",
                        value="unsupported",
                        verification="verified",
                        source="runtime_probe",
                        error="does not support image input",
                    ),
                },
                "probesUsed": 2,
                "probeBudget": 3,
                "persisted": True,
                "error": "",
            }
        return _success_result(pid, ref, caps, probes_used=1)

    _install_probe(monkeypatch, handler)
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        candidates=[
            {
                "providerId": "lab",
                "modelRef": "lab/obs-model",
                "capabilities": ["chat", "image_input"],
            }
        ],
    )
    assert result["changes"] == []
    assert config_path.read_bytes() == before
    check = result["candidateChecks"][0]
    assert check["pinned"] is False
    assert check["verified"] is False
    assert check["status"] == "failed"
    assert check["reason"] == "unsupported"


def test_declared_reasoning_with_runtime_verified_chat_is_success(tmp_path, monkeypatch):
    provider = _provider(
        "lab", enabled=True, models={"base": _model("base", enabled=True), "m2": _model("m2", enabled=True)}
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})

    def handler(pid, ref, caps):
        if ref == "lab/m2":
            return {
                "ok": True,
                "modelRef": ref,
                "providerId": pid,
                "checkedAt": FIXED_ISO,
                "capabilities": {
                    "chat": _capability_entry("chat", value="supported", verification="verified"),
                    "reasoning_effort": _capability_entry(
                        "reasoning_effort",
                        value="supported",
                        verification="declared",
                        source="config_declared",
                    ),
                },
                "probesUsed": 2,
                "probeBudget": 3,
                "persisted": True,
                "error": "",
            }
        return _success_result(pid, ref, caps, probes_used=1)

    _install_probe(monkeypatch, handler)
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        candidates=[
            {
                "providerId": "lab",
                "modelRef": "lab/m2",
                "capabilities": ["chat", "reasoning_effort"],
            }
        ],
    )
    check = result["candidateChecks"][0]
    assert check["verified"] is True
    assert check["status"] == "verified"


def test_pending_recheck_preserved_when_deferred_and_prioritized_next_round(tmp_path, monkeypatch):
    lab = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    other = _provider("other", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": lab, "other": other})
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=2),
    )
    request = steward.request_provider_recheck(
        "lab", reason="manual_recheck", config_path=config_path, now=FIXED_NOW
    )
    assert request["ok"] is True

    deferred = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        round_budget=1,
    )
    assert calls == []
    assert _provider_result(deferred, "lab")["status"] == "deferred"
    assert any(
        item.get("providerId") == "lab" and item.get("reason") == "insufficient_round_budget"
        for item in deferred["deferred"]
    )
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert "lab" in state["pendingRechecks"]

    # Next round the pending provider is forced and ordered before other due providers.
    calls_after = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=2),
    )
    rechecked = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW + timedelta(minutes=1),
    )
    assert [call["modelRef"] for call in calls_after] == ["lab/base", "other/base"]
    assert _provider_result(rechecked, "lab")["status"] == "healthy"
    final_state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert "lab" not in final_state["pendingRechecks"]


def test_pending_recheck_preserved_on_busy_and_out_of_scope(tmp_path, monkeypatch):
    lab = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    other = _provider("other", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": lab, "other": other})
    request = steward.request_provider_recheck(
        "lab", reason="call_failure", config_path=config_path, now=FIXED_NOW
    )
    assert request["ok"] is True

    # Explicit scope excludes pending lab: pending must stay queued.
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    scoped = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        force_provider_ids=["other"],
    )
    assert [call["modelRef"] for call in calls] == ["other/base"]
    assert _provider_result(scoped, "lab")["message"] == "out_of_scope"
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert "lab" in state["pendingRechecks"]

    # Busy failure is not terminal: pending stays for next round.
    busy_calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _failure_result(
            pid,
            ref,
            error="probe_busy",
            category="busy",
            http_status=503,
            probes_used=1,
        ),
    )
    busy = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW + timedelta(minutes=1),
    )
    assert _provider_result(busy, "lab")["failureKind"] == "busy"
    busy_backoff = _provider_result(busy, "lab")["backoffUntil"]
    assert busy_calls
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert "lab" in state["pendingRechecks"]

    # Within busy backoff, a forced pending recheck must not probe or consume pending.
    forced_calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    during_backoff = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW + timedelta(minutes=5),
        force_provider_ids=["lab"],
    )
    assert forced_calls == []
    during_result = _provider_result(during_backoff, "lab")
    assert during_result["status"] == "skipped"
    assert during_result["message"] == "backoff_active"
    assert during_result["failureKind"] == "busy"
    assert during_result["backoffUntil"] == busy_backoff
    assert during_result["nextCheckAt"] == busy_backoff
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert "lab" in state["pendingRechecks"]

    # After backoff expires, the pending forced recheck probes and clears pending.
    after_expiry = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW + timedelta(minutes=20),
        force_provider_ids=["lab"],
    )
    assert [call["modelRef"] for call in forced_calls] == ["lab/base"]
    assert _provider_result(after_expiry, "lab")["status"] == "healthy"
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert "lab" not in state["pendingRechecks"]


def test_provider_budget_fairness_oldest_unchecked_first(tmp_path, monkeypatch):
    providers = {
        f"p{i}": _provider(f"p{i}", enabled=True, models={"base": _model("base", enabled=True)})
        for i in (1, 2, 3)
    }
    config_path, catalog_path = _write_config(tmp_path, providers)
    state_providers = {}
    checked_at = {
        "p1": "2026-12-16T12:00:00Z",
        "p2": "2026-12-16T00:00:00Z",
        "p3": "2026-12-16T06:00:00Z",
    }
    for pid, provider in providers.items():
        state_providers[pid] = {
            "fingerprint": steward.provider_config_fingerprint(provider),
            "lastCheckedAt": checked_at[pid],
            "lastSuccessAt": "2020-01-01T00:00:00Z",
            "status": "healthy",
            "failureKind": "",
            "message": "verified",
            "backoffUntil": "",
            "representativeModel": f"{pid}/base",
            "consecutiveFailures": 0,
        }
    _write_state_file(config_path, state_providers, {})
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=2),
    )
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        round_budget=2,
    )
    assert [call["modelRef"] for call in calls] == ["p2/base"]
    assert _provider_result(result, "p2")["status"] == "healthy"
    assert _provider_result(result, "p1")["status"] == "deferred"
    assert _provider_result(result, "p3")["status"] == "deferred"
    assert any(item.get("providerId") == "p1" for item in result["deferred"])
    assert any(item.get("providerId") == "p3" for item in result["deferred"])


def test_model_budget_fairness_oldest_checked_first(tmp_path, monkeypatch):
    provider = _provider(
        "lab",
        enabled=True,
        models={
            "base": _model("base", enabled=True),
            "old": _model("old", enabled=True),
            "new": _model("new", enabled=True),
        },
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    agents = [
        {"agentId": "agent-old", "status": "active", "llmBindings": {"dialogue": {"modelId": "lab/old"}}},
        {"agentId": "agent-new", "status": "active", "llmBindings": {"dialogue": {"modelId": "lab/new"}}},
    ]
    monkeypatch.setattr(steward, "list_agents", lambda *args, **kwargs: agents)
    fp = steward.provider_config_fingerprint(provider)
    _write_state_file(
        config_path,
        {},
        {
            "lab/old": {
                "providerFingerprint": fp,
                "lastCheckedAt": "2026-12-15T00:00:00Z",
                "lastSuccessAt": "2020-01-01T00:00:00Z",
                "failureKind": "",
                "message": "verified",
                "backoffUntil": "",
                "consecutiveFailures": 0,
            },
            "lab/new": {
                "providerFingerprint": fp,
                "lastCheckedAt": "2026-12-16T12:00:00Z",
                "lastSuccessAt": "2020-01-01T00:00:00Z",
                "failureKind": "",
                "message": "verified",
                "backoffUntil": "",
                "consecutiveFailures": 0,
            },
        },
    )

    def handler(pid, ref, caps):
        if ref == "lab/base":
            return _success_result(pid, ref, caps, probes_used=1)
        return _success_result(pid, ref, caps, probes_used=2)

    calls = _install_probe(monkeypatch, handler)
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        round_budget=5,
    )
    assert [call["modelRef"] for call in calls] == ["lab/base", "lab/old"]
    assert any(
        item.get("providerId") == "lab"
        and item.get("modelRef") == "lab/new"
        and item.get("reason") == "insufficient_round_budget"
        for item in result["deferred"]
    )


def test_commit_aborts_when_provider_config_changes_during_probe(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=False, models={"base": _model("base", enabled=False)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    mutated = _provider(
        "lab",
        enabled=False,
        label="Changed While Probing",
        models={"base": _model("base", enabled=False)},
    )

    def handler(pid, ref, caps):
        result = _success_result(pid, ref, caps, probes_used=1)
        # Simulate a concurrent operator edit between probe completion and commit.
        _write_config(tmp_path, {"lab": mutated})
        return result

    _install_probe(monkeypatch, handler)
    result = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_NOW
    )
    presult = _provider_result(result)
    assert result["changes"] == []
    assert presult["changed"] is False
    assert presult["enabledAfter"] is False
    assert presult["message"] == "provider_config_changed"
    assert any(
        item.get("providerId") == "lab" and item.get("reason") == "provider_config_changed"
        for item in result["deferred"]
    )
    assert any("provider_config_changed:lab" in item for item in result["warnings"])
    raw = read_existing_config_snapshot(config_path)
    assert raw["llm"]["providers"]["lab"]["enabled"] is False
    assert raw["llm"]["providers"]["lab"]["label"] == "Changed While Probing"


def test_cancel_checker_stops_before_commit_and_preserves_pending(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=False, models={"base": _model("base", enabled=False)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    before = config_path.read_bytes()
    steward.request_provider_recheck(
        "lab", reason="manual_recheck", config_path=config_path, now=FIXED_NOW
    )
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        cancel_checker=lambda: len(calls) >= 1,
    )
    assert result["cancelled"] is True
    assert result["status"] == "cancelled"
    assert result["changes"] == []
    assert config_path.read_bytes() == before
    presult = _provider_result(result)
    assert presult["status"] == "skipped"
    assert presult["message"] == "cancelled"
    assert presult["enabledAfter"] is False
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert "lab" in state["pendingRechecks"]
    assert "lab" not in state.get("providers", {})


def test_round_lock_contention_returns_skipped_without_probe_or_write(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=False, models={"base": _model("base", enabled=False)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    before = config_path.read_bytes()
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: (_ for _ in ()).throw(AssertionError("probe must not run")),
    )

    def busy_lock(*args, **kwargs):
        raise TimeoutError("round lock busy")

    monkeypatch.setattr(steward, "cross_process_file_lock", busy_lock)
    result = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_NOW
    )
    assert result["ok"] is True
    assert result["status"] == "skipped"
    assert result["skipped"] is True
    assert result["reason"] == "round_in_progress"
    assert calls == []
    assert config_path.read_bytes() == before
    assert not resolve_model_steward_state_path(config_path).exists()


def test_model_definition_change_invalidates_provider_cache(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True, label="Old")})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    first = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_NOW
    )
    assert len(calls) == 1
    assert _provider_result(first)["status"] == "healthy"
    changed = _provider("lab", enabled=True, models={"base": _model("base", enabled=True, label="New")})
    _write_config(tmp_path, {"lab": changed})
    second = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW + timedelta(minutes=5),
    )
    assert len(calls) == 2
    assert _provider_result(second)["cacheHit"] is False
    assert _provider_result(second)["fingerprint"] == steward.provider_config_fingerprint(changed)
    assert _provider_result(second)["fingerprint"] != steward.provider_config_fingerprint(provider)


def test_unhealthy_provider_old_model_cache_is_not_success(tmp_path, monkeypatch):
    provider = _provider(
        "lab", enabled=True, models={"base": _model("base", enabled=True), "other": _model("other", enabled=True)}
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    agents = [
        {"agentId": "agent-1", "status": "active", "llmBindings": {"dialogue": {"modelId": "lab/other"}}}
    ]
    monkeypatch.setattr(steward, "list_agents", lambda *args, **kwargs: agents)
    fp = steward.provider_config_fingerprint(provider)
    _write_state_file(
        config_path,
        {
            "lab": {
                "fingerprint": fp,
                "lastCheckedAt": FIXED_ISO,
                "lastSuccessAt": "2020-01-01T00:00:00Z",
                "status": "unhealthy",
                "failureKind": "timeout",
                "message": "timeout",
                "backoffUntil": _iso(FIXED_NOW + timedelta(hours=1)),
                "representativeModel": "lab/base",
                "consecutiveFailures": 1,
            }
        },
        {
            "lab/other": {
                "providerFingerprint": fp,
                "lastCheckedAt": FIXED_ISO,
                "lastSuccessAt": FIXED_ISO,
                "failureKind": "",
                "message": "verified",
                "backoffUntil": "",
                "consecutiveFailures": 0,
                "capabilities": {
                    "chat": {
                        "value": "supported",
                        "source": "runtime_probe",
                        "verificationStatus": "verified",
                        "checkedAt": FIXED_ISO,
                        "error": "",
                    }
                },
            }
        },
    )
    result = steward.run_config_steward_round(
        apply=False, config_path=config_path, catalog_path=catalog_path, now=FIXED_ISO
    )
    presult = _provider_result(result)
    assert presult["status"] == "skipped"
    assert presult["message"] == "backoff_active"
    other_model = next(model for model in result["models"] if model["modelRef"] == "lab/other")
    assert other_model["status"] == "skipped"
    assert other_model["cacheHit"] is False
    check = result["bindingChecks"][0]
    assert check["needsRepair"] is True


def test_oauth_token_is_redacted_in_memory(tmp_path, monkeypatch):
    oauth_token = "oauth-secret-token-987654321"
    subscription = {
        "label": "Subscription",
        "service_class": "official_api",
        "vendor": "openai",
        "driver": "openai",
        "base_url": "https://api.openai.com/v1",
        "auth_kind": "oauth",
        "credential_ref": "oauth:chatgpt",
        "requires_credential": True,
        "enabled": True,
        "protocols": {"default": "responses", "allowed": ["responses"]},
        "models": {"gpt": _model("gpt-5", label="GPT")},
    }
    config_path, catalog_path = _write_config(tmp_path, {"sub": subscription})
    original_resolve = steward.resolve_credential_ref

    def fake_resolve(ref, **kwargs):
        if ref == "oauth:chatgpt":
            return SimpleNamespace(
                state="configured",
                secret=oauth_token if kwargs.get("resolve_secret") else "",
            )
        return original_resolve(ref, **kwargs)

    monkeypatch.setattr(steward, "resolve_credential_ref", fake_resolve)
    _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _failure_result(
            pid,
            ref,
            error=f"HTTP 401 Unauthorized: Bearer {oauth_token}",
            category="auth_error",
            http_status=401,
            probes_used=1,
        ),
    )
    result = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_NOW
    )
    presult = _provider_result(result, "sub")
    assert presult["failureKind"] == "auth"
    assert oauth_token not in json.dumps(result)
    state_path = resolve_model_steward_state_path(config_path)
    assert oauth_token not in state_path.read_text(encoding="utf-8")


def test_provider_config_fingerprint_covers_models_and_ignores_secret_fields():
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True, label="Base")})
    baseline = steward.provider_config_fingerprint(provider)
    assert baseline == steward.provider_config_fingerprint(copy.deepcopy(provider))
    changed_model = copy.deepcopy(provider)
    changed_model["models"]["base"]["label"] = "Renamed"
    assert steward.provider_config_fingerprint(changed_model) != baseline
    changed_model2 = copy.deepcopy(provider)
    changed_model2["models"]["base"]["upstream_id"] = "other-upstream"
    assert steward.provider_config_fingerprint(changed_model2) != baseline
    changed_url = copy.deepcopy(provider)
    changed_url["base_url"] = "https://lab2.example/v1"
    assert steward.provider_config_fingerprint(changed_url) != baseline
    with_secret = copy.deepcopy(provider)
    with_secret["api_key"] = "sk-never-hash-a-real-secret"
    with_secret["access_token"] = "token-never-hash"
    assert steward.provider_config_fingerprint(with_secret) == baseline


def test_enable_commit_refreshes_state_fingerprint_and_next_round_hits_cache(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=False, models={"base": _model("base", enabled=False)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    first = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_NOW
    )
    assert len(calls) == 1
    assert {change["action"] for change in first["changes"]} == {"enable_provider", "enable_model"}
    post_config = read_existing_config_snapshot(config_path)
    post_fingerprint = steward.provider_config_fingerprint(
        post_config["llm"]["providers"]["lab"]
    )
    assert _provider_result(first)["fingerprint"] == post_fingerprint
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert state["providers"]["lab"]["fingerprint"] == post_fingerprint
    assert state["models"]["lab/base"]["providerFingerprint"] == post_fingerprint
    assert state["providers"]["lab"]["lastSuccessAt"] == FIXED_ISO
    assert state["models"]["lab/base"]["lastSuccessAt"] == FIXED_ISO

    second_calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    second = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW + timedelta(minutes=5),
    )
    assert second_calls == []
    presult = _provider_result(second)
    assert presult["status"] == "healthy"
    assert presult["cacheHit"] is True
    assert presult["probesUsed"] == 0
    assert presult["changed"] is False
    assert second["changes"] == []


def test_pin_commit_refreshes_fingerprints_and_next_round_uses_cache(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    _write_catalog(
        catalog_path,
        "lab",
        provider,
        {
            "obs-model": {
                "upstreamId": "obs-upstream",
                "label": "Observed",
                "availability": "observed",
                "capabilities": {},
            }
        },
    )
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    candidates = [
        {"providerId": "lab", "modelRef": "lab/obs-model", "capabilities": ["chat"]}
    ]
    first = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        candidates=candidates,
    )
    assert [call["modelRef"] for call in calls] == ["lab/base", "lab/obs-model"]
    assert [change["action"] for change in first["changes"]] == ["pin_model"]
    post_config = read_existing_config_snapshot(config_path)
    post_fingerprint = steward.provider_config_fingerprint(
        post_config["llm"]["providers"]["lab"]
    )
    assert _provider_result(first)["fingerprint"] == post_fingerprint
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert state["providers"]["lab"]["fingerprint"] == post_fingerprint
    assert state["models"]["lab/base"]["providerFingerprint"] == post_fingerprint
    assert state["models"]["lab/obs-model"]["providerFingerprint"] == post_fingerprint
    assert state["models"]["lab/obs-model"]["lastSuccessAt"] == FIXED_ISO

    second_calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    second = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW + timedelta(minutes=5),
        candidates=candidates,
    )
    assert second_calls == []
    assert _provider_result(second)["cacheHit"] is True
    assert second["changes"] == []


def test_enabled_and_model_changes_after_commit_still_invalidate_cache(tmp_path, monkeypatch):
    provider = _provider(
        "lab", enabled=True, models={"base": _model("base", enabled=True, label="Base")}
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    first_calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    first = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_NOW
    )
    assert len(first_calls) == 1
    assert _provider_result(first)["status"] == "healthy"

    # Changing only enabled invalidates the cache and re-probes.
    disabled = copy.deepcopy(provider)
    disabled["enabled"] = False
    _write_config(tmp_path, {"lab": disabled})
    enabled_calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    second = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW + timedelta(minutes=5),
    )
    assert len(enabled_calls) == 1
    assert _provider_result(second)["cacheHit"] is False
    post_config = read_existing_config_snapshot(config_path)
    post_fingerprint = steward.provider_config_fingerprint(
        post_config["llm"]["providers"]["lab"]
    )
    assert _provider_result(second)["fingerprint"] == post_fingerprint
    state = json.loads(resolve_model_steward_state_path(config_path).read_text(encoding="utf-8"))
    assert state["providers"]["lab"]["fingerprint"] == post_fingerprint
    assert state["models"]["lab/base"]["providerFingerprint"] == post_fingerprint

    # Changing only the model definition invalidates the refreshed cache again.
    renamed = copy.deepcopy(disabled)
    renamed["enabled"] = True
    renamed["models"]["base"]["label"] = "Renamed"
    _write_config(tmp_path, {"lab": renamed})
    model_calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    third = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW + timedelta(minutes=10),
    )
    assert len(model_calls) == 1
    assert _provider_result(third)["cacheHit"] is False
    post_config2 = read_existing_config_snapshot(config_path)
    post_fingerprint2 = steward.provider_config_fingerprint(
        post_config2["llm"]["providers"]["lab"]
    )
    assert _provider_result(third)["fingerprint"] == post_fingerprint2
    assert post_fingerprint2 != post_fingerprint


@pytest.mark.parametrize(
    ("capability", "source", "verification", "value"),
    [
        ("tool_calling", "config_declared", "declared", "supported"),
        ("tool_calling", "model_catalog", "verified", "supported"),
        ("tool_calling", "runtime_probe", "unverified", "unknown"),
        ("tool_calling", None, None, None),
        ("image_input", "config_declared", "declared", "supported"),
        ("image_input", "model_catalog", "verified", "supported"),
        ("image_input", "runtime_probe", "unverified", "unknown"),
        ("image_input", None, None, None),
    ],
)
def test_non_chat_requested_capabilities_require_runtime_verified_evidence(
    tmp_path, monkeypatch, capability, source, verification, value
):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    _write_catalog(
        catalog_path,
        "lab",
        provider,
        {
            "obs-model": {
                "upstreamId": "obs-upstream",
                "label": "Observed",
                "availability": "observed",
                "capabilities": {},
            }
        },
    )
    before = config_path.read_bytes()

    def handler(pid, ref, caps):
        if ref == "lab/obs-model":
            capabilities = {
                "chat": _capability_entry("chat", value="supported", verification="verified", source="runtime_probe")
            }
            if source is not None:
                capabilities[capability] = _capability_entry(
                    capability,
                    value=value,
                    verification=verification,
                    source=source,
                )
            return {
                "ok": True,
                "modelRef": ref,
                "providerId": pid,
                "checkedAt": FIXED_ISO,
                "capabilities": capabilities,
                "probesUsed": 2,
                "probeBudget": 3,
                "persisted": True,
                "error": "",
            }
        return _success_result(pid, ref, caps, probes_used=1)

    calls = _install_probe(monkeypatch, handler)
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        candidates=[
            {
                "providerId": "lab",
                "modelRef": "lab/obs-model",
                "capabilities": ["chat", capability],
            }
        ],
    )
    assert [call["modelRef"] for call in calls] == ["lab/base", "lab/obs-model"]
    assert result["changes"] == []
    assert config_path.read_bytes() == before
    check = result["candidateChecks"][0]
    assert check["pinned"] is False
    assert check["verified"] is False
    assert check["status"] == "failed"
    assert check["failureKind"] == "unknown"
    assert "runtime_probe_verification_missing" in check["message"]
    model_row = next(row for row in result["models"] if row["modelRef"] == "lab/obs-model")
    assert model_row["status"] == "failed"
    assert model_row["failureKind"] == "unknown"
    assert "runtime_probe_verification_missing" in model_row["message"]


def test_model_cache_missing_image_input_is_reprobed_and_not_cached_success(tmp_path, monkeypatch):
    provider = _provider(
        "lab",
        enabled=True,
        models={
            "base": _model("base", enabled=True),
            "vision-model": _model("vision-model", enabled=True),
        },
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    agents = [
        {
            "agentId": "agent-1",
            "status": "active",
            "llmBindings": {"vision": {"modelId": "lab/vision-model"}},
        }
    ]
    monkeypatch.setattr(steward, "list_agents", lambda *args, **kwargs: agents)
    fp = steward.provider_config_fingerprint(provider)
    _write_state_file(
        config_path,
        {
            "lab": {
                "fingerprint": fp,
                "lastCheckedAt": FIXED_ISO,
                "lastSuccessAt": FIXED_ISO,
                "status": "healthy",
                "failureKind": "",
                "message": "verified",
                "backoffUntil": "",
                "representativeModel": "lab/base",
                "consecutiveFailures": 0,
            }
        },
        {
            "lab/base": {
                "providerFingerprint": fp,
                "lastCheckedAt": FIXED_ISO,
                "lastSuccessAt": FIXED_ISO,
                "failureKind": "",
                "message": "verified",
                "backoffUntil": "",
                "consecutiveFailures": 0,
                "probesUsed": 1,
                "capabilities": {
                    "chat": _capability_entry("chat", value="supported", verification="verified", source="runtime_probe"),
                    "tool_calling": _capability_entry(
                        "tool_calling", value="supported", verification="verified", source="runtime_probe"
                    ),
                },
            },
            "lab/vision-model": {
                "providerFingerprint": fp,
                "lastCheckedAt": FIXED_ISO,
                "lastSuccessAt": FIXED_ISO,
                "failureKind": "",
                "message": "verified",
                "backoffUntil": "",
                "consecutiveFailures": 0,
                "probesUsed": 1,
                # Old cache only covers chat; the current vision binding needs image_input.
                "capabilities": {
                    "chat": _capability_entry("chat", value="supported", verification="verified", source="runtime_probe"),
                },
            },
        },
    )
    before = config_path.read_bytes()

    def handler(pid, ref, caps):
        if ref == "lab/vision-model":
            return {
                "ok": True,
                "modelRef": ref,
                "providerId": pid,
                "checkedAt": FIXED_ISO,
                "capabilities": {
                    "image_input": _capability_entry(
                        "image_input",
                        value="supported",
                        verification="declared",
                        source="config_declared",
                    )
                },
                "probesUsed": 1,
                "probeBudget": 3,
                "persisted": True,
                "error": "",
            }
        return _success_result(pid, ref, caps, probes_used=1)

    plan_calls = _install_probe(monkeypatch, handler)
    plan = steward.run_config_steward_round(
        apply=False, config_path=config_path, catalog_path=catalog_path, now=FIXED_ISO
    )
    assert plan_calls == []
    vision_plan = next(row for row in plan["models"] if row["modelRef"] == "lab/vision-model")
    assert vision_plan["status"] != "verified"
    assert vision_plan["cacheHit"] is False

    apply_calls = _install_probe(monkeypatch, handler)
    applied = steward.run_config_steward_round(
        apply=True, config_path=config_path, catalog_path=catalog_path, now=FIXED_ISO
    )
    assert [call["modelRef"] for call in apply_calls] == ["lab/vision-model"]
    vision_row = next(row for row in applied["models"] if row["modelRef"] == "lab/vision-model")
    assert vision_row["status"] == "failed"
    assert vision_row["failureKind"] == "unknown"
    assert "runtime_probe_verification_missing" in vision_row["message"]
    assert applied["bindingChecks"][0]["needsRepair"] is True
    assert applied["changes"] == []
    assert config_path.read_bytes() == before


def test_forced_provider_respects_other_model_cache_and_model_backoff(tmp_path, monkeypatch):
    provider = _provider(
        "lab",
        enabled=True,
        models={
            "base": _model("base", enabled=True),
            "cached-model": _model("cached-model", enabled=True),
            "backoff-model": _model("backoff-model", enabled=True),
        },
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    agents = [
        {
            "agentId": "agent-1",
            "status": "active",
            "llmBindings": {"dialogue": {"modelId": "lab/cached-model"}},
        },
        {
            "agentId": "agent-2",
            "status": "active",
            "llmBindings": {"dialogue": {"modelId": "lab/backoff-model"}},
        },
    ]
    monkeypatch.setattr(steward, "list_agents", lambda *args, **kwargs: agents)
    fp = steward.provider_config_fingerprint(provider)
    _write_state_file(
        config_path,
        {},
        {
            "lab/cached-model": {
                "providerFingerprint": fp,
                "lastCheckedAt": FIXED_ISO,
                "lastSuccessAt": FIXED_ISO,
                "failureKind": "",
                "message": "verified",
                "backoffUntil": "",
                "consecutiveFailures": 0,
                "probesUsed": 2,
                "capabilities": {
                    "chat": _capability_entry("chat", value="supported", verification="verified", source="runtime_probe"),
                    "tool_calling": _capability_entry(
                        "tool_calling", value="supported", verification="verified", source="runtime_probe"
                    ),
                    "reasoning_effort": _capability_entry(
                        "reasoning_effort",
                        value="supported",
                        verification="declared",
                        source="config_declared",
                    ),
                },
            },
            "lab/backoff-model": {
                "providerFingerprint": fp,
                "lastCheckedAt": FIXED_ISO,
                "lastSuccessAt": "2020-01-01T00:00:00Z",
                "failureKind": "timeout",
                "message": "request timed out",
                "backoffUntil": _iso(FIXED_NOW + timedelta(hours=1)),
                "consecutiveFailures": 2,
                "probesUsed": 1,
                "capabilities": {
                    "chat": _capability_entry("chat", value="supported", verification="verified", source="runtime_probe"),
                },
            },
        },
    )

    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        force_provider_ids=["lab"],
    )
    assert [call["modelRef"] for call in calls] == ["lab/base"]
    assert _provider_result(result)["forcedRecheck"] is True
    cached_row = next(row for row in result["models"] if row["modelRef"] == "lab/cached-model")
    backoff_row = next(row for row in result["models"] if row["modelRef"] == "lab/backoff-model")
    assert cached_row["status"] == "verified"
    assert cached_row["cacheHit"] is True
    assert backoff_row["status"] == "skipped"
    assert backoff_row["message"] == "backoff_active"
    assert backoff_row["failureKind"] == "timeout"
    assert backoff_row["backoffUntil"] == _iso(FIXED_NOW + timedelta(hours=1))
    checks = {check["agentId"]: check for check in result["bindingChecks"]}
    assert checks["agent-1"]["needsRepair"] is False
    assert checks["agent-2"]["needsRepair"] is True


def test_forced_provider_reprobes_model_when_cache_capability_coverage_is_missing(tmp_path, monkeypatch):
    provider = _provider(
        "lab",
        enabled=True,
        models={
            "base": _model("base", enabled=True),
            "cached-model": _model("cached-model", enabled=True),
        },
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    agents = [
        {
            "agentId": "agent-1",
            "status": "active",
            "llmBindings": {"vision": {"modelId": "lab/cached-model"}},
        }
    ]
    monkeypatch.setattr(steward, "list_agents", lambda *args, **kwargs: agents)
    fp = steward.provider_config_fingerprint(provider)
    _write_state_file(
        config_path,
        {},
        {
            "lab/cached-model": {
                "providerFingerprint": fp,
                "lastCheckedAt": FIXED_ISO,
                "lastSuccessAt": FIXED_ISO,
                "failureKind": "",
                "message": "verified",
                "backoffUntil": "",
                "consecutiveFailures": 0,
                "probesUsed": 1,
                # Vision binding strictly requires image_input; cached chat does not cover it.
                "capabilities": {
                    "chat": _capability_entry("chat", value="supported", verification="verified", source="runtime_probe"),
                },
            }
        },
    )
    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _success_result(pid, ref, caps, probes_used=1),
    )
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        force_provider_ids=["lab"],
    )
    assert [call["modelRef"] for call in calls] == ["lab/base", "lab/cached-model"]
    cached_row = next(row for row in result["models"] if row["modelRef"] == "lab/cached-model")
    assert cached_row["status"] == "verified"
    assert cached_row["cacheHit"] is False

def _text_only_probe_result(provider_id: str, model_ref: str, *extra_capabilities: dict) -> dict:
    capabilities = {
        "chat": _capability_entry(
            "chat", value="supported", verification="verified", source="runtime_probe"
        ),
        "tool_calling": _capability_entry(
            "tool_calling",
            value="unknown",
            verification="unverified",
            source="runtime_probe",
        ),
    }
    for entry in extra_capabilities:
        capabilities[str(entry["_capability"])] = {
            key: value for key, value in entry.items() if key != "_capability"
        }
    return {
        "ok": True,
        "modelRef": model_ref,
        "providerId": provider_id,
        "checkedAt": FIXED_ISO,
        "capabilities": capabilities,
        "probesUsed": 1,
        "probeBudget": 3,
        "persisted": True,
        "error": "",
    }


def _unknown_capability(capability: str) -> dict:
    entry = _capability_entry(
        capability,
        value="unknown",
        verification="unknown",
        source="unknown",
    )
    entry["_capability"] = capability
    return entry


def test_dialogue_binding_text_only_probe_does_not_require_tool_or_reasoning(
    tmp_path, monkeypatch
):
    provider = _provider(
        "lab", enabled=True, models={"text-model": _model("text-model", enabled=True)}
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    agents = [
        {
            "agentId": "agent-1",
            "status": "active",
            "llmBindings": {"dialogue": {"modelId": "lab/text-model"}},
        }
    ]
    monkeypatch.setattr(steward, "list_agents", lambda *args, **kwargs: agents)
    before = config_path.read_bytes()

    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _text_only_probe_result(
            pid, ref, _unknown_capability("reasoning_effort")
        ),
    )
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
    )

    assert [call["modelRef"] for call in calls] == ["lab/text-model"]
    assert set(calls[0]["capabilities"]) >= {
        "chat",
        "tool_calling",
        "reasoning_effort",
    }
    provider_row = _provider_result(result)
    assert provider_row["status"] == "healthy"
    assert provider_row["enabledAfter"] is True
    model_row = next(
        row for row in result["models"] if row["modelRef"] == "lab/text-model"
    )
    assert model_row["status"] == "verified"
    assert model_row["failureKind"] == ""
    assert model_row["capabilities"]["chat"]["value"] == "supported"
    assert model_row["capabilities"]["tool_calling"]["verificationStatus"] == "unverified"
    assert model_row["capabilities"]["reasoning_effort"]["value"] == "unknown"
    check = result["bindingChecks"][0]
    assert check["needsRepair"] is False
    assert check["reasons"] == []
    assert check["requiredCapabilities"] == ["chat"]
    assert result["proposals"] == []
    assert config_path.read_bytes() == before
    state = json.loads(
        resolve_model_steward_state_path(config_path).read_text(encoding="utf-8")
    )
    assert state["providers"]["lab"]["status"] == "healthy"
    assert state["providers"]["lab"]["failureKind"] == ""
    assert state["models"]["lab/text-model"]["failureKind"] == ""
    assert state["models"]["lab/text-model"]["lastSuccessAt"] == FIXED_ISO


def test_provider_representative_text_only_without_reasoning_declaration_is_healthy(
    tmp_path, monkeypatch
):
    provider = _provider(
        "lab",
        enabled=False,
        models={"base": _model("base", enabled=False)},
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})

    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: _text_only_probe_result(pid, ref),
    )
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
    )

    assert [call["modelRef"] for call in calls] == ["lab/base"]
    assert calls[0]["capabilities"] == ["chat", "tool_calling"]
    provider_row = _provider_result(result)
    assert provider_row["status"] == "healthy"
    assert provider_row["failureKind"] == ""
    assert provider_row["enabledAfter"] is True
    model_row = next(row for row in result["models"] if row["modelRef"] == "lab/base")
    assert model_row["status"] == "verified"
    assert model_row["failureKind"] == ""
    assert model_row["capabilities"]["chat"]["value"] == "supported"
    assert model_row["capabilities"]["tool_calling"]["value"] == "unknown"
    assert model_row["capabilities"]["tool_calling"]["verificationStatus"] == "unverified"
    assert {change["action"] for change in result["changes"]} == {
        "enable_provider",
        "enable_model",
    }
    assert result["proposals"] == []
    raw = read_existing_config_snapshot(config_path)
    assert raw["llm"]["providers"]["lab"]["enabled"] is True
    assert raw["llm"]["providers"]["lab"]["models"]["base"]["enabled"] is True
    state = json.loads(
        resolve_model_steward_state_path(config_path).read_text(encoding="utf-8")
    )
    assert state["providers"]["lab"]["status"] == "healthy"
    assert state["models"]["lab/base"]["failureKind"] == ""


@pytest.mark.parametrize(
    "tool_entry",
    [
        _capability_entry(
            "tool_calling",
            value="unknown",
            verification="unverified",
            source="runtime_probe",
        ),
        _capability_entry(
            "tool_calling",
            value="supported",
            verification="declared",
            source="config_declared",
        ),
    ],
)
def test_explicit_candidate_tool_calling_requires_runtime_verified_support(
    tmp_path, monkeypatch, tool_entry
):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    _write_catalog(
        catalog_path,
        "lab",
        provider,
        {
            "obs-model": {
                "upstreamId": "obs-upstream",
                "label": "Observed",
                "availability": "observed",
                "capabilities": {},
            }
        },
    )
    before = config_path.read_bytes()

    def handler(pid, ref, caps):
        if ref == "lab/obs-model":
            return {
                "ok": True,
                "modelRef": ref,
                "providerId": pid,
                "checkedAt": FIXED_ISO,
                "capabilities": {
                    "chat": _capability_entry(
                        "chat",
                        value="supported",
                        verification="verified",
                        source="runtime_probe",
                    ),
                    "tool_calling": copy.deepcopy(tool_entry),
                },
                "probesUsed": 2,
                "probeBudget": 3,
                "persisted": True,
                "error": "",
            }
        return _success_result(pid, ref, caps, probes_used=1)

    calls = _install_probe(monkeypatch, handler)
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        candidates=[
            {
                "providerId": "lab",
                "modelRef": "lab/obs-model",
                "capabilities": ["chat", "tool_calling"],
            }
        ],
    )
    assert [call["modelRef"] for call in calls] == ["lab/base", "lab/obs-model"]
    assert result["changes"] == []
    assert config_path.read_bytes() == before
    check = result["candidateChecks"][0]
    assert check["pinned"] is False
    assert check["verified"] is False
    assert check["status"] == "failed"
    assert check["failureKind"] == "unknown"
    assert "runtime_probe_verification_missing" in check["message"]
    model_row = next(
        row for row in result["models"] if row["modelRef"] == "lab/obs-model"
    )
    assert model_row["status"] == "failed"
    assert model_row["failureKind"] == "unknown"
    assert "obs-model" not in read_existing_config_snapshot(config_path)["llm"][
        "providers"
    ]["lab"]["models"]


def test_explicit_candidate_reasoning_declared_still_succeeds_with_tool_verified(
    tmp_path, monkeypatch
):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    _write_catalog(
        catalog_path,
        "lab",
        provider,
        {
            "obs-model": {
                "upstreamId": "obs-upstream",
                "label": "Observed",
                "availability": "observed",
                "capabilities": {},
            }
        },
    )

    def handler(pid, ref, caps):
        if ref == "lab/obs-model":
            return {
                "ok": True,
                "modelRef": ref,
                "providerId": pid,
                "checkedAt": FIXED_ISO,
                "capabilities": {
                    "chat": _capability_entry(
                        "chat",
                        value="supported",
                        verification="verified",
                        source="runtime_probe",
                    ),
                    "tool_calling": _capability_entry(
                        "tool_calling",
                        value="supported",
                        verification="verified",
                        source="runtime_probe",
                    ),
                    "reasoning_effort": _capability_entry(
                        "reasoning_effort",
                        value="supported",
                        verification="declared",
                        source="config_declared",
                    ),
                },
                "probesUsed": 2,
                "probeBudget": 3,
                "persisted": True,
                "error": "",
            }
        return _success_result(pid, ref, caps, probes_used=1)

    calls = _install_probe(monkeypatch, handler)
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        candidates=[
            {
                "providerId": "lab",
                "modelRef": "lab/obs-model",
                "capabilities": ["chat", "tool_calling", "reasoning_effort"],
            }
        ],
    )
    assert [call["modelRef"] for call in calls] == ["lab/base", "lab/obs-model"]
    check = result["candidateChecks"][0]
    assert check["verified"] is True
    assert check["pinned"] is True
    assert check["status"] == "pinned"
    assert "obs-model" in read_existing_config_snapshot(config_path)["llm"][
        "providers"
    ]["lab"]["models"]


def test_default_candidate_probe_set_only_strictly_requires_chat(tmp_path, monkeypatch):
    provider = _provider("lab", enabled=True, models={"base": _model("base", enabled=True)})
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    _write_catalog(
        catalog_path,
        "lab",
        provider,
        {
            "obs-model": {
                "upstreamId": "obs-upstream",
                "label": "Observed",
                "availability": "observed",
                "capabilities": {},
            }
        },
    )

    calls = _install_probe(
        monkeypatch,
        lambda pid, ref, caps: (
            _text_only_probe_result(
                pid, ref, _unknown_capability("reasoning_effort")
            )
            if ref == "lab/obs-model"
            else _success_result(pid, ref, caps, probes_used=1)
        ),
    )
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
        candidates=[{"providerId": "lab", "modelRef": "lab/obs-model"}],
    )
    assert [call["modelRef"] for call in calls] == ["lab/base", "lab/obs-model"]
    assert set(calls[1]["capabilities"]) >= {
        "chat",
        "tool_calling",
        "reasoning_effort",
    }
    check = result["candidateChecks"][0]
    assert check["verified"] is True
    assert check["pinned"] is True
    assert check["status"] == "pinned"
    model_row = next(
        row for row in result["models"] if row["modelRef"] == "lab/obs-model"
    )
    assert model_row["status"] == "verified"
    assert model_row["failureKind"] == ""


@pytest.mark.parametrize(
    "image_entry",
    [
        _capability_entry(
            "image_input",
            value="supported",
            verification="declared",
            source="config_declared",
        ),
        _capability_entry(
            "image_input",
            value="unknown",
            verification="unknown",
            source="unknown",
        ),
    ],
)
def test_vision_binding_requires_runtime_verified_image_input(
    tmp_path, monkeypatch, image_entry
):
    provider = _provider(
        "lab",
        enabled=True,
        models={
            "text-model": _model("text-model", enabled=True),
            "vision-model": _model("vision-model", enabled=True),
        },
    )
    config_path, catalog_path = _write_config(tmp_path, {"lab": provider})
    agents = [
        {
            "agentId": "agent-1",
            "status": "active",
            "llmBindings": {"vision": {"modelId": "lab/vision-model"}},
        }
    ]
    monkeypatch.setattr(steward, "list_agents", lambda *args, **kwargs: agents)
    before = config_path.read_bytes()

    def handler(pid, ref, caps):
        if ref == "lab/text-model":
            return _success_result(pid, ref, caps, probes_used=1)
        return {
            "ok": True,
            "modelRef": ref,
            "providerId": pid,
            "checkedAt": FIXED_ISO,
            "capabilities": {"image_input": copy.deepcopy(image_entry)},
            "probesUsed": 1,
            "probeBudget": 3,
            "persisted": True,
            "error": "",
        }

    _install_probe(monkeypatch, handler)
    result = steward.run_config_steward_round(
        apply=True,
        config_path=config_path,
        catalog_path=catalog_path,
        now=FIXED_NOW,
    )
    model_row = next(
        row for row in result["models"] if row["modelRef"] == "lab/vision-model"
    )
    assert model_row["status"] == "failed"
    check = result["bindingChecks"][0]
    assert check["requiredCapabilities"] == ["image_input"]
    assert check["needsRepair"] is True
    assert any(
        reason in {"image_input_failed", "model_probe_failed"}
        for reason in check["reasons"]
    )
    assert result["changes"] == []
    assert config_path.read_bytes() == before
