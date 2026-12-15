"""Config workspace helpers for the web workbench."""

from __future__ import annotations

import copy
import ctypes
import dataclasses
import hashlib
import os
import queue
import re
import secrets
import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

import config.public_config as public_config_module
from config import LLMConfig, LLMProfile, ProviderConfig
from config.chatgpt_subscription import is_subscription_provider
from config.llm_credentials import resolve_credential_ref
from config.models import (
    PROFILE_LABELS,
    PROVIDER_API_KEY_ENV_ALIASES,
    _read_env_var,
    get_provider_api_key_env,
)
from config.runtime_capabilities import (
    apply_model_capability_overrides,
    record_model_image_input_capability,
    strip_runtime_model_capability_fields,
)
from config.llm_identity import (
    make_model_ref,
    provider_discovery_fingerprint,
    split_model_ref,
    validate_provider_id,
)
from config.llm_provider_registry import pin_llm_model
from config.model_catalog import (
    CAPABILITY_SOURCE_PRIORITY,
    CAPABILITY_VALUES,
    load_model_catalog_state,
    prune_absent_provider_entries,
    provider_catalog_refresh_due,
    record_model_reasoning_contract,
    record_model_verification,
    save_model_catalog_state,
)
from config.paths import resolve_config_path, resolve_model_catalog_state_path
from core.chat.chat_task_types import trim_lines
from core.infrastructure.feature_gate import feature_config_snapshot
from core.llm import LLMInvocationContext, invoke_llm
from core.llm.provider_discovery.service import discover_provider_models
from core.llm.protocol_resolver import resolve_model_protocol
from scripts.windowless_subprocess import no_window_subprocess_kwargs
from config.public_config import (
    CONFIG_PATH,
    SCHEMA_V2_LEGACY_MODEL_WRITE_ERROR,
    UNCONFIGURED_MODEL_REF,
    _config_edit_lock,
    _delete_user_env_var,
    _set_user_env_var,
    add_llm_model,
    apply_discovered_context_windows,
    apply_llm_model_preset,
    build_effective_config,
    delete_llm_model,
    inspect_public_config,
    list_llm_model_options,
    list_llm_model_preset_options,
    list_llm_provider_options,
    list_llm_provider_preset_options,
    load_public_config,
    preserve_secret_blanks,
    public_config_hash,
    save_public_config,
    update_llm_model,
    validate_llm_api_key_env,
    validate_llm_public_config,
)
from config.decision_models import decision_model_preset_payloads
from config.llm_security import redact_llm_probe_error, validate_llm_provider_target
from config.settings import reload_config

from .config_editor_schema import build_editor_meta, build_editor_sections
from .git_status_service import (
    _model_library_has_model_ref,
    validate_git_commit_message_prompt,
    with_git_config_defaults,
)
from .i18n import resolve_language, text_for
from .model_capability_service import model_record_image_input_support
from .model_reference_service import (
    PROJECT_ROOT as MODEL_REFERENCE_PROJECT_ROOT,
    ModelReferenceConflictError,
    assert_model_delete_safe,
    scan_model_alias_usage,
    scan_provider_live_references,
)
from .runtime_scene_service import record_runtime_scene_event_quietly as record_runtime_scene_event
from .theme_background_service import DEFAULT_THEME_BACKGROUND_PATH, theme_background_image_url
from .workbench_contract_service import get_workbench_contract


class ConfigConflictError(ValueError):
    """Raised when a saved config changed since the draft was loaded."""


_MISSING = object()

_MAX_CATALOG_CAPABILITY_FIELDS = 50
_SENSITIVE_CATALOG_CAPABILITY_FIELD_PARTS = (
    "authorization",
    "credential",
    "error",
    "key",
    "metadata",
    "password",
    "query",
    "raw",
    "secret",
    "token",
)


_PENDING_SECRET_PREFIX = "pending-secret:"
_PENDING_API_KEY_SECRETS: dict[str, tuple[str, str]] = {}
_PENDING_CLEAR_ENVS: set[str] = set()
# draft_meta 里 pending_cleared_api_keys 的有界信任上限：cleared 只在 apply 时
# 触发 HKCU 删除，且逐名过 _FORBIDDEN_API_KEY_ENV_NAMES 黑名单 + 环境变量名
# 格式/前缀校验（validate_llm_api_key_env）；超过 32 名的剩余条目直接丢弃。
_MAX_DRAFT_CLEARED_ENV_NAMES = 32
_MODEL_DISCOVERY_DEFAULT_TIMEOUT_SECONDS = 3.0
_MODEL_DISCOVERY_NEGATIVE_CACHE_TTL_SECONDS = 45.0
_MODEL_DISCOVERY_NEGATIVE_CACHE: dict[str, tuple[float, str, list[dict[str, Any]]]] = {}
_MODEL_DISCOVERY_CACHE_LOCK = threading.Lock()
_LLM_TEST_PROBE_TIMEOUT_GRACE_SECONDS = 0.5
_LLM_TEST_PROBE_WORKER_SLOTS = threading.BoundedSemaphore(2)


def _model_option_protocol_route_summary(option: dict[str, Any], details: dict[str, Any]) -> dict[str, Any]:
    provider_input = option.get("provider") if isinstance(option.get("provider"), dict) else {}
    try:
        provider = ProviderConfig.model_validate({
            **copy.deepcopy(provider_input),
            "provider_id": "__model_option_provider__",
        })
        profile = LLMProfile.model_validate({
            **copy.deepcopy(details),
            "profile_id": "__model_option_profile__",
            "provider_id": "__model_option_provider__",
            "model": str(option.get("model") or "").strip(),
        })
        route = resolve_model_protocol(
            profile,
            provider,
            model_entry={
                **copy.deepcopy(details),
                "model_id": str(option.get("model_id") or "").strip(),
            },
        )
        summary = route.log_summary()
        summary["compat"] = route.compat.to_log_dict()
        return summary
    except Exception as exc:
        return {
            "protocol": str(details.get("protocol") or option.get("protocol") or "").strip().lower(),
            "protocolSource": "unresolved",
            "providerApi": str(provider_input.get("api") or option.get("provider_api") or "").strip().lower().replace("_", "-"),
            "protocolWarnings": [trim_lines(str(exc), max_lines=2)],
            "compat": copy.deepcopy(details.get("compat", {})) if isinstance(details.get("compat"), dict) else {},
        }
_OPEN_ENVIRONMENT_TASK_NAME = r"\Vibelution\OpenEnvironmentVariables"
_ENVIRONMENT_WINDOW_TITLE_PARTS = ("环境变量", "Environment Variables")
_MODEL_DISCOVERY_ENDPOINTS = ("models", "v1/models")
_SW_RESTORE = 9
_SW_SHOW = 5
_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_SHOWWINDOW = 0x0040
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

def _record_config_scene_event(
    phase: str,
    event_code: str,
    *,
    message: str = "",
    level: str = "info",
    outcome: str = "observed",
    fields: dict[str, Any] | None = None,
    lifecycle: bool = False,
) -> None:
    record_runtime_scene_event(
        "config",
        phase,
        event_code,
        message=message or event_code,
        level=level,
        outcome=outcome,
        fields=fields or {},
        lifecycle=lifecycle,
    )


def _normalize_llm_test_capability(capability: str | None) -> str:
    normalized = str(capability or "text").strip().lower()
    if normalized in {"", "text", "connection", "llm", "chat"}:
        return "text"
    if normalized in {"image", "image_input", "vision", "multimodal"}:
        return "image_input"
    if normalized in {"reasoning", "reasoning_effort", "thinking_effort"}:
        return "reasoning_effort"
    raise ValueError(f"Unsupported LLM test capability: {capability}")


def _resolve_workspace_language(public_config: dict[str, Any]) -> str:
    return resolve_language(public_config.get("ui", {}).get("language", "zh"))


def _theme_background_path(public_config: dict[str, Any]) -> str:
    ui_config = public_config.get("ui", {}) if isinstance(public_config.get("ui"), dict) else {}
    workbench_theme = ui_config.get("workbench_theme", {}) if isinstance(ui_config.get("workbench_theme"), dict) else {}
    return str(workbench_theme.get("background_image_path") or "").strip().replace("\\", "/")


def _theme_background_readability(public_config: dict[str, Any]) -> str:
    ui_config = public_config.get("ui", {}) if isinstance(public_config.get("ui"), dict) else {}
    workbench_theme = ui_config.get("workbench_theme", {}) if isinstance(ui_config.get("workbench_theme"), dict) else {}
    value = str(workbench_theme.get("background_readability") or "standard").strip().lower()
    return value if value in {"soft", "standard", "strong"} else "standard"


def _with_config_workspace_defaults(
    public_config: dict[str, Any],
    *,
    repair_stale_model_ref: bool = True,
) -> dict[str, Any]:
    payload = with_git_config_defaults(public_config, repair_stale_model_ref=repair_stale_model_ref)
    ui_config = payload.setdefault("ui", {})
    if not isinstance(ui_config, dict):
        payload["ui"] = ui_config = {}
    workbench_theme = ui_config.setdefault("workbench_theme", {})
    if not isinstance(workbench_theme, dict):
        ui_config["workbench_theme"] = workbench_theme = {}
    workbench_theme.setdefault("background_image_path", DEFAULT_THEME_BACKGROUND_PATH)
    workbench_theme["background_readability"] = _theme_background_readability(payload)
    return payload


def _profile_label(profile_id: str, lang: str, profile: dict[str, Any] | None = None) -> str:
    configured_label = str((profile or {}).get("label", "") or "").strip() if isinstance(profile, dict) else ""
    if configured_label:
        return configured_label
    mapping = PROFILE_LABELS.get(str(profile_id).strip())
    if mapping:
        return text_for(lang, zh=mapping["zh"], en=mapping["en"])
    token = str(profile_id or "").strip().replace("_", " ")
    return token.title() if lang == "en" else token


# Settings-align wave 3 — single registration authority for settings sections.
# Every section emitted by `_config_sections` carries its settings navigation
# membership (`group` + `page`) so a newly registered section shows up in the
# frontend settings workbench without any frontend-side per-section edit.
# The vocabulary mirrors web/src/routes/ConfigSettingsNavigation.tsx
# (GROUP_ORDER + PAGE_DEFINITIONS); SSOT tests pin both sides together.
_SECTION_GROUP_PAGE: dict[str, tuple[str, str]] = {
    "overview": ("overview-apply", "overview-save"),
    "diagnostics": ("overview-apply", "overview-save"),
    "shell": ("workbench-interface", "workbench-interface"),
    "shortcuts": ("workbench-interface", "workbench-shortcuts"),
    "ui": ("workbench-interface", "workbench-interface"),
    "models": ("models-profiles", "model-connection"),
    "user-profile": ("avatar-pet", "identity-profile"),
    "avatar": ("avatar-pet", "identity-profile"),
    "pet": ("avatar-pet", "identity-profile"),
    "context-compression": ("runtime-context", "runtime-context"),
    "session-recovery": ("runtime-context", "runtime-context"),
    "analysis": ("runtime-context", "runtime-context"),
    "security": ("tooling-diagnostics", "tooling-security"),
    "network": ("tooling-diagnostics", "tooling-network"),
    "parser": ("tooling-diagnostics", "tooling-network"),
    "log": ("tooling-diagnostics", "tooling-health"),
    "debug": ("tooling-diagnostics", "tooling-health"),
    "health-diagnostics": ("tooling-diagnostics", "tooling-health"),
    "git-commit-model": ("tooling-diagnostics", "tooling-git"),
    "git-commit-prompt": ("tooling-diagnostics", "tooling-git"),
    "draft": ("tooling-diagnostics", "tooling-git"),
}


def _config_sections(lang: str, editor_sections: list[dict[str, Any]] | None = None) -> list[dict[str, str]]:
    def with_membership(section: dict[str, str]) -> dict[str, str]:
        membership = _SECTION_GROUP_PAGE.get(str(section.get("id", "")))
        if membership:
            return {**section, "group": membership[0], "page": membership[1]}
        return section

    sections = [
        {
            "id": "overview",
            "title": text_for(lang, zh="配置源", en="Config Source"),
            "summary": text_for(
                lang,
                zh="当前生效网页入口与外部 operator config.toml 原始内容都在这里，避免再维护第二套页面。",
                en="The active web entry and external operator config.toml source live here so there is only one surface.",
            ),
        },
        {
            "id": "shell",
            "title": text_for(lang, zh="工作台默认项", en="Workbench Defaults"),
            "summary": text_for(
                lang,
                zh="设置语言、任务接收方式和工作台默认选项。",
                en="Language, intake mode, and current workbench defaults can be changed here.",
            ),
        },
        {
            "id": "shortcuts",
            "title": text_for(lang, zh="快捷键", en="Keyboard shortcuts"),
            "summary": text_for(
                lang,
                zh="查看并修改全局快捷键：录制改键、冲突检测、清除与恢复默认。",
                en="View and rebind global shortcuts: record new keys, resolve conflicts, clear, or reset.",
            ),
        },
        {
            "id": "models",
            "title": text_for(lang, zh="模型服务", en="Model services"),
            "summary": text_for(
                lang,
                zh="集中管理模型资产、服务商账号、密钥、能力检测和模型发现。",
                en="Manage model assets, provider accounts, keys, capability checks, and discovery in one place.",
            ),
        },
    ]
    for section in editor_sections or []:
        sections.append(
            {
                "id": str(section.get("id", "")),
                "title": str(section.get("title", "")),
                "summary": str(section.get("summary", "")),
            }
        )
    sections.extend(
        [
            {
                "id": "health-diagnostics",
                "title": text_for(lang, zh="健康诊断", en="Health Diagnostics"),
                "summary": text_for(
                    lang,
                    zh="只读整理日志 Helper、最近信号、Reset 清理建议和保护边界。",
                    en="Read-only log helpers, recent signals, Reset cleanup hints, and protected boundaries.",
                ),
            },
            {
                "id": "draft",
                "title": text_for(lang, zh="高级配置检查", en="Advanced Config Check"),
                "summary": text_for(
                    lang,
                    zh="结构化操作之外，还可以检查整份当前配置；保存时仍只写外部 operator config.toml。",
                    en="Beyond structured controls, check the full current config here while saving still writes only the external operator config.toml.",
                ),
            },
            {
                "id": "diagnostics",
                "title": text_for(lang, zh="诊断", en="Diagnostics"),
                "summary": text_for(
                    lang,
                    zh="阻塞问题、警告与保存冲突保护会在保存前保持可见。",
                    en="Blocking issues, warnings, and save-conflict protection remain visible before saving.",
                ),
            },
        ]
    )
    return [with_membership(section) for section in sections]


def _empty_draft_meta() -> dict[str, object]:
    return {
        "pending_api_keys": {},
        "pending_cleared_api_keys": [],
    }


def _register_pending_api_key(api_key_env: str, api_key: str) -> str:
    env_name = validate_llm_api_key_env(api_key_env, required=True, context="api_key_env")
    token = f"{_PENDING_SECRET_PREFIX}{secrets.token_urlsafe(24)}"
    _PENDING_API_KEY_SECRETS[token] = (env_name, str(api_key))
    return token


def _resolve_pending_api_key(env_name: str, token: object) -> str | None:
    env_name = validate_llm_api_key_env(env_name, required=True, context="api_key_env")
    value = str(token or "").strip()
    if not value.startswith(_PENDING_SECRET_PREFIX):
        return None
    stored = _PENDING_API_KEY_SECRETS.get(value)
    if not stored:
        return None
    stored_env, secret = stored
    if stored_env != env_name:
        return None
    return secret


def _drop_pending_api_key_token(token: object) -> None:
    value = str(token or "").strip()
    if value.startswith(_PENDING_SECRET_PREFIX):
        _PENDING_API_KEY_SECRETS.pop(value, None)


def _move_pending_api_key_token(token: object, old_env: str, new_env: str) -> None:
    value = str(token or "").strip()
    if not value.startswith(_PENDING_SECRET_PREFIX):
        return
    stored = _PENDING_API_KEY_SECRETS.get(value)
    if not stored:
        return
    stored_env, secret = stored
    if stored_env == old_env:
        _PENDING_API_KEY_SECRETS[value] = (new_env, secret)


def _normalize_draft_meta(meta: dict | None) -> dict[str, object]:
    payload = _empty_draft_meta()
    if not isinstance(meta, dict):
        return payload
    pending = meta.get("pending_api_keys", {})
    if isinstance(pending, dict):
        normalized_pending: dict[str, str] = {}
        for key, value in pending.items():
            env_name = str(key or "").strip()
            if not env_name or str(value) == "":
                continue
            try:
                validate_llm_api_key_env(env_name, required=True, context="api_key_env")
            except ValueError:
                continue
            if _resolve_pending_api_key(env_name, value) is None:
                continue
            normalized_pending[env_name] = str(value)
        payload["pending_api_keys"] = normalized_pending
    cleared = meta.get("pending_cleared_api_keys", [])
    if isinstance(cleared, list):
        # 有界信任：cleared 名单接受 draft_meta 携带的条目，不再要求本进程
        # 注册过（后端在 UI 清除与 apply 之间重启会丢失进程内
        # _PENDING_CLEAR_ENVS，导致 HKCU 旧 key 永久残留）。信任边界由
        # validate_llm_api_key_env（黑名单 + 大写格式 + 认可前缀）和列表
        # 长度上限共同守住；超出上限的条目静默丢弃。
        normalized_cleared: list[str] = []
        for item in cleared:
            if len(normalized_cleared) >= _MAX_DRAFT_CLEARED_ENV_NAMES:
                break
            env_name = str(item or "").strip()
            if not env_name:
                continue
            try:
                env_name = validate_llm_api_key_env(env_name, required=True, context="api_key_env")
            except ValueError:
                continue
            if env_name not in normalized_cleared:
                normalized_cleared.append(env_name)
        payload["pending_cleared_api_keys"] = normalized_cleared
    return payload


def _draft_meta_has_pending_changes(draft_meta: dict | None) -> bool:
    meta = _normalize_draft_meta(draft_meta)
    return bool(meta["pending_api_keys"] or meta["pending_cleared_api_keys"])


def _llm_test_config_scope(public_config: dict[str, Any], draft_meta: dict | None) -> str:
    try:
        persisted_hash = public_config_hash(_with_config_workspace_defaults(load_public_config()))
    except Exception:
        persisted_hash = ""
    draft_hash = public_config_hash(public_config)
    if persisted_hash and draft_hash == persisted_hash and not _draft_meta_has_pending_changes(draft_meta):
        return "saved"
    return "draft"


def _with_pending_api_key(meta: dict[str, object], api_key_env: str, api_key: str) -> dict[str, object]:
    payload = _normalize_draft_meta(meta)
    env_name = validate_llm_api_key_env(api_key_env, required=False, context="api_key_env")
    if not env_name:
        return payload
    pending = payload["pending_api_keys"]
    cleared = payload["pending_cleared_api_keys"]
    if isinstance(pending, dict):
        _drop_pending_api_key_token(pending.get(env_name))
        pending[env_name] = _register_pending_api_key(env_name, api_key)
    if isinstance(cleared, list):
        payload["pending_cleared_api_keys"] = [item for item in cleared if item != env_name]
        _PENDING_CLEAR_ENVS.discard(env_name)
    return payload


def _with_cleared_api_key(meta: dict[str, object], api_key_env: str) -> dict[str, object]:
    payload = _normalize_draft_meta(meta)
    env_name = validate_llm_api_key_env(api_key_env, required=False, context="api_key_env")
    if not env_name:
        return payload
    pending = payload["pending_api_keys"]
    cleared = payload["pending_cleared_api_keys"]
    if isinstance(pending, dict):
        _drop_pending_api_key_token(pending.pop(env_name, None))
    if isinstance(cleared, list) and env_name not in cleared:
        cleared.append(env_name)
        _PENDING_CLEAR_ENVS.add(env_name)
    return payload


def _drop_api_key_state(meta: dict[str, object], api_key_env: str) -> dict[str, object]:
    payload = _normalize_draft_meta(meta)
    env_name = validate_llm_api_key_env(api_key_env, required=False, context="api_key_env")
    if not env_name:
        return payload
    pending = payload["pending_api_keys"]
    cleared = payload["pending_cleared_api_keys"]
    if isinstance(pending, dict):
        _drop_pending_api_key_token(pending.pop(env_name, None))
    if isinstance(cleared, list):
        payload["pending_cleared_api_keys"] = [item for item in cleared if item != env_name]
        _PENDING_CLEAR_ENVS.discard(env_name)
    return payload


def _move_pending_api_key_env(meta: dict[str, object], old_env: str, new_env: str) -> dict[str, object]:
    payload = _normalize_draft_meta(meta)
    old_env = validate_llm_api_key_env(old_env, required=False, context="api_key_env")
    new_env = validate_llm_api_key_env(new_env, required=False, context="api_key_env")
    if not old_env or old_env == new_env:
        return payload
    pending = payload["pending_api_keys"]
    cleared = payload["pending_cleared_api_keys"]
    if isinstance(pending, dict) and old_env in pending and new_env:
        token = pending.pop(old_env)
        _drop_pending_api_key_token(pending.get(new_env))
        _move_pending_api_key_token(token, old_env, new_env)
        pending[new_env] = token
    elif isinstance(pending, dict):
        _drop_pending_api_key_token(pending.pop(old_env, None))
    if isinstance(cleared, list):
        payload["pending_cleared_api_keys"] = [
            new_env if item == old_env and new_env else item
            for item in cleared
            if item != old_env or new_env
        ]
        if old_env in _PENDING_CLEAR_ENVS:
            _PENDING_CLEAR_ENVS.discard(old_env)
            if new_env:
                _PENDING_CLEAR_ENVS.add(new_env)
    return payload


def _env_has_value(env_name: str) -> bool:
    env_name = validate_llm_api_key_env(env_name, required=False, context="api_key_env")
    return bool(env_name and _read_env_var(env_name))


def _with_model_key_env_migration(meta: dict[str, object], old_env: str, new_env: str) -> dict[str, object]:
    payload = _move_pending_api_key_env(meta, old_env, new_env)
    old_env = validate_llm_api_key_env(old_env, required=False, context="api_key_env")
    new_env = validate_llm_api_key_env(new_env, required=False, context="api_key_env")
    if not old_env or not new_env or old_env == new_env:
        return payload
    pending = payload["pending_api_keys"]
    if isinstance(pending, dict) and new_env in pending:
        return payload
    if _env_has_value(old_env) and not _env_has_value(new_env):
        # 与 _env_has_value 同源：走 _read_env_var（HKCU 优先语义），避免
        # 进程环境里的同名旧值遮蔽 UI 新保存的 HKCU 值。
        secret = str(_read_env_var(old_env) or "")
        if secret:
            payload = _with_pending_api_key(payload, new_env, secret)
    return _with_cleared_api_key(payload, old_env)


def _api_key_display_state(api_key_env: str, configured: bool, draft_meta: dict | None) -> tuple[bool, str]:
    env_name = str(api_key_env or "").strip()
    meta = _normalize_draft_meta(draft_meta)
    pending = meta["pending_api_keys"]
    cleared = meta["pending_cleared_api_keys"]
    if env_name and isinstance(pending, dict) and env_name in pending:
        return True, "pending"
    if env_name and isinstance(cleared, list) and env_name in cleared:
        return False, "clear_pending"
    return configured, "configured" if configured else "missing"


def _decorate_model_options(public_config: dict[str, Any], draft_meta: dict | None) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    view_config = apply_model_capability_overrides(public_config)
    for option in list_llm_model_options(view_config):
        decorated = copy.deepcopy(option)
        details = decorated.get("details") if isinstance(decorated.get("details"), dict) else {}
        provider = decorated.get("provider") if isinstance(decorated.get("provider"), dict) else {}
        api_key_env = str(option.get("api_key_env", "") or details.get("api_key_env", "")).strip()
        option_provider = ProviderConfig.model_validate(
            {
                **copy.deepcopy(provider),
                "provider_id": _model_option_provider_id(str(option.get("model_id") or "")),
            }
        )
        option_profile = LLMProfile.model_validate(
            {
                **copy.deepcopy(details),
                "profile_id": _model_probe_route_id(str(option.get("model_id") or "")),
                "provider_id": option_provider.provider_id,
                "model": str(option.get("model") or "").strip(),
                "api_key_env": api_key_env,
            }
        )
        if is_subscription_provider(option_provider):
            # Model pickers need connection metadata, never a refreshed bearer
            # or a fallback to an unrelated paid API credential.
            credential = resolve_credential_ref(option_provider.credential_ref, resolve_secret=False)
            api_key_source = credential.source
            state = credential.state
            resolved_configured = state == "configured"
        else:
            resolved_api_key, api_key_source = _resolve_model_option_api_key(option_provider, option_profile, draft_meta)
            resolved_configured, state = _api_key_display_state(
                api_key_env,
                bool(resolved_api_key) or bool(option.get("api_key_configured", False)),
                draft_meta,
            )
            if option_provider.requires_api_key and not resolved_api_key and not str(api_key_source or "").startswith(("pending-clear:", "pending-env:")):
                state = "missing"
                resolved_configured = False
        protocol_route = _model_option_protocol_route_summary(decorated, details)
        decorated["api_key_configured"] = resolved_configured
        decorated["api_key_state"] = state
        decorated["api_key_source"] = api_key_source
        decorated["provider_api"] = str(decorated.get("provider_api") or provider.get("api") or "").strip().lower().replace("_", "-")
        decorated["protocol"] = str(decorated.get("protocol") or details.get("protocol") or "").strip().lower()
        decorated["compat"] = copy.deepcopy(decorated.get("compat") if isinstance(decorated.get("compat"), dict) else details.get("compat") if isinstance(details.get("compat"), dict) else {})
        decorated["resolved_protocol"] = str(protocol_route.get("protocol") or "").strip()
        decorated["protocol_source"] = str(protocol_route.get("protocolSource") or "").strip()
        decorated["protocol_warnings"] = protocol_route.get("protocolWarnings") if isinstance(protocol_route.get("protocolWarnings"), list) else []
        decorated["resolved_provider_api"] = str(protocol_route.get("providerApi") or decorated["provider_api"]).strip()
        decorated["resolved_compat"] = copy.deepcopy(protocol_route.get("compat") if isinstance(protocol_route.get("compat"), dict) else {})
        decorated["supports_image_input"] = _image_input_support_from_model_record(decorated)
        decorated["capability_status"] = str(details.get("capability_status") or "").strip() or (
            "supported" if decorated["supports_image_input"] is True else "unsupported" if decorated["supports_image_input"] is False else "unknown"
        )
        decorated["capability_source"] = str(details.get("capability_source") or "").strip()
        decorated["capability_checked_at"] = str(details.get("capability_checked_at") or "").strip()
        decorated["capability_error"] = str(details.get("capability_error") or "").strip()
        options.append(decorated)
    return options


def _model_label_map(public_config: dict[str, Any]) -> dict[str, str]:
    labels: dict[str, str] = {}
    for option in list_llm_model_options(public_config):
        model_id = str(option.get("model_id") or "").strip()
        if not model_id:
            continue
        label = str(option.get("label") or option.get("model") or model_id).strip()
        if label:
            labels[model_id] = label
    return labels


def _image_input_support_from_model_record(record: dict[str, Any], *, provider_kind: str = "") -> bool | None:
    return model_record_image_input_support(record, provider_kind=provider_kind)


def _model_record_provider_kind(public_config: dict[str, Any], record: dict[str, Any]) -> str:
    provider = record.get("provider")
    if isinstance(provider, dict):
        kind = str(provider.get("kind") or "").strip()
        if kind:
            return kind
    provider_kind = str(record.get("provider_kind") or "").strip()
    if provider_kind:
        return provider_kind
    provider_id = str(record.get("provider_id") or "").strip()
    if not provider_id:
        return ""
    llm_cfg = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    providers = llm_cfg.get("providers", {}) if isinstance(llm_cfg, dict) else {}
    provider_record = providers.get(provider_id) if isinstance(providers, dict) else None
    if isinstance(provider_record, dict):
        return str(provider_record.get("kind") or "").strip()
    return ""


def _model_image_input_support_map(public_config: dict[str, Any]) -> dict[str, bool | None]:
    supports_by_model: dict[str, bool | None] = {}
    for option in list_llm_model_options(public_config):
        model_id = str(option.get("model_id") or "").strip()
        if model_id:
            supports_by_model[model_id] = _image_input_support_from_model_record(option)
    llm_cfg = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    model_library = llm_cfg.get("model_library", {}) if isinstance(llm_cfg, dict) else {}
    if isinstance(model_library, dict):
        for model_id, entry in model_library.items():
            if isinstance(entry, dict):
                supports_by_model[str(model_id)] = _image_input_support_from_model_record(
                    entry,
                    provider_kind=_model_record_provider_kind(public_config, entry),
                )
    return supports_by_model


def _image_input_probe_success_result(probe_reply: Any) -> dict[str, Any]:
    """Build the result for a probe invoke that returned without an error.

    A relay that silently drops the image still returns ok, so bare success is
    accepted-only evidence. Only a reply that actually references the image
    content may assert support.
    """

    from core.llm.image_input_feedback import extract_response_text, reply_confirms_image_content

    reply_confirmed = reply_confirms_image_content(extract_response_text(probe_reply))
    return {
        "ok": True,
        "message": "image input is supported" if reply_confirmed else (
            "request succeeded but the reply did not reference the image; "
            "image input remains unconfirmed"
        ),
        "capability": "image_input",
        "capability_status": "supported" if reply_confirmed else "unknown",
        "supports_image_input": True if reply_confirmed else None,
        "capability_reason": (
            "runtime_probe_reply_confirmed" if reply_confirmed else "runtime_probe_accepted"
        ),
    }


def _image_input_capability_result_details(result: dict[str, Any]) -> dict[str, Any]:
    status = str(result.get("capability_status") or "").strip().lower()
    if status not in {"supported", "unsupported", "unknown"}:
        status = "supported" if result.get("supports_image_input") is True else "unsupported" if result.get("supports_image_input") is False else "unknown"
    details: dict[str, Any] = {
        "capability_status": status,
        "capability_source": "runtime_probe",
        "capability_checked_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
    supports = result.get("supports_image_input")
    if supports is not None:
        details["supports_image_input"] = bool(supports)
    if status == "supported":
        # Only reply-confirmed probe results reach supported status; carry the
        # confirmation marker so the record survives read-time degradation.
        details["capability_confirmed"] = True
    error = trim_lines(result.get("message") or result.get("error") or "", max_lines=2)
    if status != "supported" and error:
        details["capability_error"] = error
    return details


def _model_probe_route_id(model_id: str) -> str:
    safe = "".join(ch if ch.isalnum() else "_" for ch in str(model_id or "").strip().lower()).strip("_")
    return f"__capability_probe_{safe or 'model'}"


def _model_option_provider_id(model_id: str) -> str:
    safe = "".join(ch if ch.isalnum() else "_" for ch in str(model_id or "").strip().lower()).strip("_")
    return f"__model_probe_provider_{safe or 'model'}"


def _resolve_model_option_api_key(
    provider: ProviderConfig,
    profile: LLMProfile,
    draft_meta: dict | None = None,
) -> tuple[str | None, str]:
    if not provider.requires_api_key:
        return None, "not-required"
    meta = _normalize_draft_meta(draft_meta)
    pending = meta["pending_api_keys"]
    cleared = meta["pending_cleared_api_keys"]
    # Provider credential_ref resolves before any kind-derived vendor env: chat
    # (ProviderConfig.resolve_api_key) and discovery (provider_discovery.service)
    # both honor credential_ref first, so the probe path must too. Without this,
    # a provider like opencode_go (credential_ref "env:OPENCODE_API_KEY", default
    # kind "openai") probes with OPENAI_API_KEY and reports a false auth failure.
    credential_ref = str(provider.credential_ref or "").strip()
    if credential_ref.startswith("env:"):
        try:
            credential = resolve_credential_ref(credential_ref, resolve_secret=True)
        except ValueError:
            credential = None
        if credential is not None and credential.reference.startswith("env:"):
            credential_env = credential.reference.removeprefix("env:")
            if isinstance(cleared, list) and credential_env in cleared:
                return None, f"pending-clear:{credential_env}"
            if isinstance(pending, dict) and credential_env in pending:
                pending_secret = _resolve_pending_api_key(credential_env, pending[credential_env])
                if pending_secret is not None:
                    return pending_secret, f"pending-env:{credential_env}"
            if credential.secret:
                return credential.secret, f"credential-ref:env:{credential_env}"
    env_candidates = [
        str(profile.api_key_env or "").strip(),
        str(provider.api_key_env or "").strip(),
    ]
    canonical_env = get_provider_api_key_env(provider.kind)
    if canonical_env:
        env_candidates.append(canonical_env)
    env_candidates.extend(PROVIDER_API_KEY_ENV_ALIASES.get(str(provider.kind or "").strip().lower(), []))
    seen: set[str] = set()
    for env_name in env_candidates:
        env_name = str(env_name or "").strip()
        if not env_name or env_name in seen:
            continue
        seen.add(env_name)
        if isinstance(cleared, list) and env_name in cleared:
            return None, f"pending-clear:{env_name}"
        if isinstance(pending, dict) and env_name in pending:
            pending_secret = _resolve_pending_api_key(env_name, pending[env_name])
            if pending_secret is not None:
                return pending_secret, f"pending-env:{env_name}"
        value = _read_env_var(env_name)
        if value:
            if env_name == str(profile.api_key_env or "").strip():
                return value, f"model-env:{env_name}"
            return value, f"provider-env:{env_name}"
    if provider.api_key:
        return provider.api_key, "config-or-kwargs"
    return None, "missing"


def _model_option_test_target(
    public_config: dict[str, Any],
    option: dict[str, Any],
    draft_meta: dict | None = None,
) -> dict[str, Any]:
    model_id = str(option.get("model_id") or "").strip()
    if not model_id:
        raise ValueError("modelId is required")
    llm = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    if int(llm.get("schema_version") or 2) == 2 and "/" in model_id:
        return _v2_model_ref_test_target(public_config, model_id, draft_meta)
    provider_input = option.get("provider") if isinstance(option.get("provider"), dict) else {}
    details = option.get("details") if isinstance(option.get("details"), dict) else {}
    provider_id = _model_option_provider_id(model_id)
    route_id = _model_probe_route_id(model_id)
    provider = ProviderConfig.model_validate(
        {
            **copy.deepcopy(provider_input),
            "provider_id": provider_id,
        }
    )
    profile_payload: dict[str, Any] = {
        **copy.deepcopy(details),
        "profile_id": route_id,
        "provider_id": provider_id,
        "model": str(option.get("model") or "").strip(),
    }
    api_key_env = str(option.get("api_key_env") or details.get("api_key_env") or "").strip()
    if api_key_env:
        profile_payload["api_key_env"] = api_key_env
    profile = LLMProfile.model_validate(profile_payload)
    api_key, api_key_source = _resolve_model_option_api_key(provider, profile, draft_meta)
    return {
        "model_id": model_id,
        "route_id": route_id,
        "provider": provider,
        "profile": profile,
        "api_key": api_key,
        "api_key_source": api_key_source,
    }


def _profile_test_target(
    public_config: dict[str, Any],
    profile_id: str,
    draft_meta: dict | None = None,
    *,
    saved_credential_only: bool = False,
) -> dict[str, Any]:
    normalized_profile_id = str(profile_id or "").strip() or "primary"
    public_profile = _public_profile(public_config, normalized_profile_id)
    effective = build_effective_config(public_config)
    profile = effective.llm.get_profile(profile_id=normalized_profile_id)
    provider = effective.llm.get_provider(profile.provider_id)
    if is_subscription_provider(provider):
        api_key = None
        api_key_source = "oauth:chatgpt"
    elif saved_credential_only and provider.requires_api_key:
        credential = resolve_credential_ref(provider.credential_ref, resolve_secret=True)
        api_key = credential.secret or None
        api_key_source = credential.source
    elif provider.requires_api_key:
        api_key, api_key_source = _resolve_model_option_api_key(provider, profile, draft_meta)
    else:
        api_key = None
        api_key_source = "not-required"
    model_id = str((public_profile or {}).get("model_ref") or "").strip()
    if not model_id:
        model_id, _ = effective.llm.get_model_library_entry_for_profile(profile)
    model_id = str(model_id or "").strip() or normalized_profile_id
    return {
        "model_id": model_id,
        "route_id": normalized_profile_id,
        "provider": provider,
        "profile": profile,
        "api_key": api_key,
        "api_key_source": api_key_source,
    }


def _v2_model_ref_test_target(
    public_config: dict[str, Any],
    model_ref: str,
    draft_meta: dict | None = None,
    *,
    saved_credential_only: bool = False,
) -> dict[str, Any]:
    normalized_ref = make_model_ref(*split_model_ref(model_ref))
    route_id = _model_probe_route_id(normalized_ref)
    probe_config = copy.deepcopy(public_config)
    llm = probe_config.setdefault("llm", {})
    provider_id, model_key = split_model_ref(normalized_ref)
    providers = llm.setdefault("providers", {})
    provider = providers.get(provider_id) if isinstance(providers, dict) else None
    if not isinstance(provider, dict):
        raise ValueError(f"unknown LLM provider: {provider_id}")
    models = provider.setdefault("models", {})
    if not isinstance(models, dict):
        raise ValueError("provider models must be an object")
    if model_key not in models:
        state = load_model_catalog_state()
        catalog_provider = state.get("providers", {}).get(provider_id, {})
        catalog_provider = catalog_provider if isinstance(catalog_provider, dict) else {}
        catalog_model = catalog_provider.get("models", {}).get(model_key, {})
        catalog_model = catalog_model if isinstance(catalog_model, dict) else {}
        availability = str(catalog_model.get("availability") or "").strip().lower()
        current_fingerprint = provider_discovery_fingerprint(provider)
        catalog_fingerprint = str(catalog_provider.get("providerFingerprint") or "")
        if (
            availability != "observed"
            or bool(catalog_provider.get("catalogStale"))
            or (catalog_fingerprint and catalog_fingerprint != current_fingerprint)
        ):
            raise ValueError(f"model is not a current observed Provider model: {normalized_ref}")
        upstream_id = str(catalog_model.get("upstreamId") or "").strip()
        if not upstream_id:
            raise ValueError(f"observed model is missing upstream id: {normalized_ref}")
        protocols = provider.get("protocols") if isinstance(provider.get("protocols"), dict) else {}
        models[model_key] = {
            "upstream_id": upstream_id,
            "label": str(catalog_model.get("label") or upstream_id),
            "enabled": True,
            "wire_protocol": str(protocols.get("default") or ""),
            "interaction_contract": "tool_chat",
            "defaults": {
                "temperature": 0.3,
                "max_output_tokens": 32,
                "timeout": 60,
                "connect_timeout": 10,
                "streaming": False,
                "tool_calling_mode": "auto",
            },
        }
    profiles = llm.setdefault("profiles", {})
    if not isinstance(profiles, dict):
        raise ValueError("llm.profiles must be an object")
    profiles[route_id] = {
        "label": "Model callability probe",
        "model_ref": normalized_ref,
        "overrides": {},
    }
    target = _profile_test_target(probe_config, route_id, draft_meta, saved_credential_only=saved_credential_only)
    target["model_id"] = normalized_ref
    return target


def _sanitize_verification_message(message: str) -> str:
    """Bound probe failure text for catalog/UI; strip obvious secret material."""
    text = " ".join(str(message or "").strip().split())
    if not text:
        return ""
    # Drop common secret-bearing fragments before surfacing to the workbench.
    text = re.sub(r"(?i)\b(bearer|api[_-]?key|authorization)\s*[:=]\s*\S+", r"\1=[redacted]", text)
    text = re.sub(r"(?i)pending-secret:[A-Za-z0-9_\-]+", "pending-secret:[redacted]", text)
    if len(text) > 240:
        return f"{text[:237]}..."
    return text


# 结构化 HTTP 状态证据（与 core/llm/errors.py 的判定思想一致）：只认
# "HTTP 503" / '"status_code": 429' / "code=401" 形态。纯文本三位数（模型名
# "gpt-403-turbo"、request id "4013"）不再被当成上游状态码，避免模型名里
# 偶然携带的 3 位数把探测结果误判成 auth_failed。
_VERIFICATION_HTTP_STATUS_PATTERN = re.compile(
    r"\bHTTP\s+([1-5][0-9]{2})\b"
    r"|['\"]?status_code['\"]?\s*[:=]\s*([1-5][0-9]{2})\b"
    r"|\bcode\s*[=:]\s*([1-5][0-9]{2})\b",
    re.IGNORECASE,
)


def _model_verification_summary(result: dict[str, Any]) -> dict[str, Any]:
    ok = bool(result.get("ok") if "ok" in result else result.get("success"))
    message = str(result.get("message") or result.get("error") or "").strip()
    lowered = message.lower()
    raw_status = result.get("http_status") or result.get("status_code")
    http_status: int | None = None
    try:
        http_status = int(raw_status) if raw_status is not None else None
    except (TypeError, ValueError):
        http_status = None
    if http_status is None:
        structured = _VERIFICATION_HTTP_STATUS_PATTERN.search(message)
        if structured:
            http_status = int(next(group for group in structured.groups() if group))
        elif "service temporarily unavailable" in lowered:
            http_status = 503
        elif "upstream request failed" in lowered:
            http_status = 502

    error_type = ""
    if not ok:
        category = result.get("error_category")
        if result.get("busy") or category == "probe_busy":
            error_type = "busy"
        elif category == "quota_error":
            error_type = "quota_exhausted"
        elif category == "incomplete_response":
            error_type = "incomplete_response"
        elif category == "missing_credential" or "missing api key" in lowered or "missing credential" in lowered:
            error_type = "missing_credential"
        elif http_status == 403:
            error_type = "permission_denied"
        elif http_status == 401 or "unauthor" in lowered or "forbidden" in lowered:
            error_type = "auth_failed"
        elif http_status == 429 or category == "rate_limit" or "rate limit" in lowered:
            error_type = "rate_limited"
        elif http_status == 503 or "service temporarily unavailable" in lowered:
            error_type = "service_unavailable"
        elif http_status == 502 or "upstream" in lowered:
            error_type = "upstream_unavailable"
        elif category == "timeout" or "timeout" in lowered or "timed out" in lowered:
            error_type = "timeout"
        elif category == "network_error" or "connection" in lowered or "network" in lowered:
            error_type = "network"
        elif http_status == 404 or "notfound" in lowered or "not found" in lowered or "does not exist" in lowered:
            error_type = "not_found"
        elif http_status == 400:
            error_type = "bad_request"
        elif category == "auth_error":
            error_type = "auth_failed"
        elif category == "server_error" or http_status is not None and http_status >= 500:
            error_type = "service_unavailable"
        elif category in {"configuration_error", "provider_protocol_error", "capability_error"}:
            error_type = str(category)
        else:
            error_type = "failed"
    return {
        "status": "verified" if ok else "failed",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "error_type": error_type,
        "http_status": http_status,
        "message": _sanitize_verification_message(message),
    }


def _persist_saved_model_verification(
    public_config: dict[str, Any],
    draft_meta: dict | None,
    model_ref: str,
    verification: dict[str, Any],
) -> bool:
    """Persist callability probe evidence for schema-v2 models.

    Always write for v2 pinned/catalog models — including draft-scope tests —
    so the Config「真实调用」column updates after「测试调用」even when the
    workspace still has unsaved draft changes. Fingerprint still binds the
    result to the provider route used during the probe.
    """
    del draft_meta  # retained for call-site compatibility; no longer gates persistence
    llm = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    if int(llm.get("schema_version") or 2) != 2:
        return False
    try:
        provider_id, _model_key = split_model_ref(model_ref)
        provider = public_config.get("llm", {}).get("providers", {}).get(provider_id, {})
        if not isinstance(provider, dict):
            provider = {}
        state = load_model_catalog_state()
        updated = record_model_verification(
            state,
            model_ref=model_ref,
            provider_fingerprint=provider_discovery_fingerprint(provider),
            checked_at=str(verification["checked_at"]),
            ok=verification["status"] == "verified",
            error_type=str(verification["error_type"]),
            http_status=verification["http_status"],
            message=str(verification.get("message") or ""),
        )
        _save_model_catalog_state_and_invalidate(updated)
    except (OSError, ValueError):
        return False
    return True


def _persist_saved_model_reasoning_contract(
    public_config: dict[str, Any],
    draft_meta: dict | None,
    model_ref: str,
    *,
    checked_at: str,
    effort_values: list[str],
    default_effort: str,
    adapter: str,
    mapping: dict[str, str],
    ok: bool,
    error_type: str = "",
) -> bool:
    llm = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    if int(llm.get("schema_version") or 2) != 2:
        return False
    if _llm_test_config_scope(public_config, draft_meta) != "saved":
        return False
    try:
        provider_id, _model_key = split_model_ref(model_ref)
        provider = llm.get("providers", {}).get(provider_id, {})
        state = load_model_catalog_state()
        updated = record_model_reasoning_contract(
            state,
            model_ref=model_ref,
            provider_fingerprint=provider_discovery_fingerprint(provider),
            checked_at=checked_at,
            effort_values=effort_values,
            default_effort=default_effort,
            adapter=adapter,
            mapping=mapping,
            source="runtime_probe",
            ok=ok,
            error_type=error_type,
        )
        _save_model_catalog_state_and_invalidate(updated)
    except (OSError, ValueError):
        return False
    return True


def _apply_image_input_capability_details_to_runtime_view(
    public_config: dict[str, Any],
    model_id: str,
    details: dict[str, Any],
) -> None:
    model_id = str(model_id or "").strip()
    llm = public_config.setdefault("llm", {})
    if int(llm.get("schema_version") or 2) == 2:
        return
    model_library = llm.setdefault("model_library", {})
    if not isinstance(model_library, dict) or not isinstance(model_library.get(model_id), dict):
        return
    entry = model_library[model_id]
    if "supports_image_input" in details:
        entry["supports_image_input"] = details["supports_image_input"]
    entry["capability_status"] = details["capability_status"]
    entry["capability_source"] = details["capability_source"]
    entry["capability_checked_at"] = details["capability_checked_at"]
    if details.get("capability_error"):
        entry["capability_error"] = details["capability_error"]
    else:
        entry.pop("capability_error", None)


def _llm_test_probe_timeout_seconds(provider: ProviderConfig, profile: LLMProfile) -> int:
    if hasattr(public_config_module, "coerce_llm_runtime_probe_timeout"):
        return int(public_config_module.coerce_llm_runtime_probe_timeout(provider, profile.connect_timeout, profile.timeout))
    if hasattr(public_config_module, "coerce_llm_probe_timeout"):
        return int(public_config_module.coerce_llm_probe_timeout(profile.connect_timeout, profile.timeout))
    try:
        return max(1, min(int(profile.connect_timeout), int(profile.timeout), 10))
    except (TypeError, ValueError):
        return 10


def _invoke_llm_runtime_probe(provider: ProviderConfig, profile: LLMProfile, api_key: str | None) -> dict[str, Any]:
    return public_config_module._probe_llm_runtime(provider, profile, api_key)


def _run_bounded_llm_runtime_probe(
    provider: ProviderConfig, profile: LLMProfile, api_key: str | None, *, cancel_checker=None,
) -> dict[str, Any]:
    probe_timeout = _llm_test_probe_timeout_seconds(provider, profile)
    if not _LLM_TEST_PROBE_WORKER_SLOTS.acquire(blocking=False):
        return {
            "ok": False,
            "message": "another LLM connection probe is still running",
            "status": "busy",
            "error": "probe_busy",
            "busy": True,
        }
    result_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

    def run_probe() -> None:
        try:
            from core.llm.client import llm_cancel_context

            with llm_cancel_context(cancel_checker, enable_chat_provider_abort=cancel_checker is not None):
                result_queue.put(("result", _invoke_llm_runtime_probe(provider, profile, api_key)))
        except Exception as exc:
            result_queue.put(("error", exc))
        finally:
            _LLM_TEST_PROBE_WORKER_SLOTS.release()

    thread = threading.Thread(target=run_probe, name="config-llm-test-probe", daemon=True)
    thread.start()
    try:
        kind, value = result_queue.get(timeout=probe_timeout + _LLM_TEST_PROBE_TIMEOUT_GRACE_SECONDS)
    except queue.Empty:
        return {
            "ok": False,
            "message": f"probe timed out after {probe_timeout}s",
            "status": "timeout",
            "error": "probe_timeout",
            "timeout": True,
            "probe_timeout_seconds": probe_timeout,
        }
    if kind == "error":
        raise value
    return value if isinstance(value, dict) else {"ok": False, "message": str(value)}


def _run_draft_test_llm_reasoning_effort(
    public_config: dict[str, Any],
    *,
    model_id: str,
    route_id: str,
    profile: LLMProfile,
    provider: ProviderConfig,
    api_key: str | None,
    api_key_source: str,
    draft_meta: dict | None,
) -> dict[str, Any]:
    if str(profile.transport or "").strip().lower() != "responses":
        raise ValueError("reasoning effort verification requires the Responses transport")
    effort_values = ["low", "high"]
    default_effort = "high"
    adapter = "reasoning_object"
    mapping = {value: value for value in effort_values}
    results: list[dict[str, Any]] = []
    failure: dict[str, Any] | None = None
    for effort in effort_values:
        probe_profile = profile.model_copy(deep=True)
        probe_profile.reasoning_effort_values = list(effort_values)
        probe_profile.default_reasoning_effort = default_effort
        probe_profile.reasoning_effort_adapter = adapter
        probe_profile.reasoning_effort_map = dict(mapping)
        probe_profile.reasoning_effort = effort
        try:
            result = _run_bounded_llm_runtime_probe(provider, probe_profile, api_key)
        except Exception as exc:
            result = {
                "ok": False,
                "message": public_config_module.redact_llm_probe_error(str(exc)),
                "error": type(exc).__name__,
            }
        results.append({"effort": effort, "ok": bool(result.get("ok"))})
        if not bool(result.get("ok")):
            failure = result
            break

    checked_at = datetime.now(timezone.utc).isoformat()
    ok = failure is None and len(results) == len(effort_values)
    verification = _model_verification_summary(
        {"ok": ok, "message": "ok" if ok else str((failure or {}).get("message") or "reasoning probe failed")}
    )
    verification["checked_at"] = checked_at
    verification_persisted = _persist_saved_model_verification(
        public_config,
        draft_meta,
        model_id,
        verification,
    )
    reasoning_persisted = _persist_saved_model_reasoning_contract(
        public_config,
        draft_meta,
        model_id,
        checked_at=checked_at,
        effort_values=effort_values,
        default_effort=default_effort,
        adapter=adapter,
        mapping=mapping,
        ok=ok,
        error_type=verification["error_type"],
    )
    _record_config_scene_event(
        "llm_test",
        "config.llm_reasoning_effort_test.completed",
        message="Model reasoning effort verification completed.",
        level="info" if ok else "warning",
        outcome="succeeded" if ok else "failed",
        fields={
            "routeId": route_id,
            "modelId": model_id,
            "providerId": provider.provider_id,
            "configScope": _llm_test_config_scope(public_config, draft_meta),
            "effortValues": effort_values,
            "verifiedCount": sum(1 for item in results if item["ok"]),
            "errorType": verification["error_type"],
        },
        lifecycle=True,
    )
    return {
        "ok": ok,
        "message": "reasoning low/high verified" if ok else "reasoning effort verification failed",
        "route_id": route_id,
        "model_id": model_id,
        "provider_id": provider.provider_id,
        "provider_kind": provider.kind,
        "base_url": provider.base_url,
        "model": profile.model,
        "transport": profile.transport,
        "contract": profile.contract,
        "api_key_source": api_key_source,
        "config_scope": _llm_test_config_scope(public_config, draft_meta),
        "requires_api_key": bool(provider.requires_api_key),
        "capability": "reasoning_effort",
        "capability_status": "supported" if ok else "unknown",
        "reasoning_effort_values": effort_values if ok else [],
        "default_reasoning_effort": default_effort if ok else "",
        "reasoning_adapter": adapter if ok else "none",
        "reasoning_probe_results": results,
        "reasoning_contract_persisted": reasoning_persisted,
        "verification_status": verification["status"],
        "verification_checked_at": checked_at,
        "verification_error_type": verification["error_type"],
        "verification_http_status": verification["http_status"],
        "verification_persisted": verification_persisted,
    }


def _run_draft_test_llm_connection(
    public_config: dict[str, Any],
    *,
    model_id: str,
    route_id: str,
    profile: LLMProfile,
    provider: ProviderConfig,
    api_key: str | None,
    api_key_source: str,
    draft_meta: dict | None = None,
    capability: str | None = None,
) -> dict[str, Any]:
    normalized_capability = _normalize_llm_test_capability(capability)
    if normalized_capability == "image_input":
        return _run_draft_test_llm_image_input(
            public_config,
            model_id,
            route_id,
            profile,
            provider,
            api_key,
            api_key_source,
            draft_meta,
        )
    if normalized_capability == "reasoning_effort":
        return _run_draft_test_llm_reasoning_effort(
            public_config,
            model_id=model_id,
            route_id=route_id,
            profile=profile,
            provider=provider,
            api_key=api_key,
            api_key_source=api_key_source,
            draft_meta=draft_meta,
        )
    try:
        result = _run_bounded_llm_runtime_probe(provider, profile, api_key)
    except Exception as exc:
        _record_config_scene_event(
            "llm_test",
            "config.llm_test.failed",
            message=f"Draft LLM connection test failed: {type(exc).__name__}",
            level="error",
            outcome="failed",
            fields={
                "routeId": route_id,
                "modelId": model_id,
                "providerId": provider.provider_id,
                "providerKind": provider.kind,
                "model": profile.model,
                "apiKeySource": api_key_source,
                "requiresApiKey": bool(provider.requires_api_key),
                "transport": profile.transport,
                "contract": profile.contract,
                "configScope": _llm_test_config_scope(public_config, draft_meta),
                "errorType": type(exc).__name__,
                "error": redact_llm_probe_error(str(exc), api_key=api_key),
            },
            lifecycle=True,
        )
        raise
    success = bool(result.get("ok") if isinstance(result, dict) and "ok" in result else result.get("success") if isinstance(result, dict) else False)
    _record_config_scene_event(
        "llm_test",
        "config.llm_test.completed",
        message="Draft LLM connection test completed.",
        level="info" if success else "warning",
        outcome="succeeded" if success else "failed",
        fields={
            "routeId": route_id,
            "modelId": model_id,
            "providerId": provider.provider_id,
            "providerKind": provider.kind,
            "model": profile.model,
            "apiKeySource": api_key_source,
            "requiresApiKey": bool(provider.requires_api_key),
            "transport": profile.transport,
            "contract": profile.contract,
            "configScope": _llm_test_config_scope(public_config, draft_meta),
            "ok": success,
            "status": str(result.get("status") if isinstance(result, dict) else "").strip(),
            "error": str(result.get("error") if isinstance(result, dict) else "").strip(),
        },
        lifecycle=True,
    )
    verification = _model_verification_summary(result)
    verification_persisted = _persist_saved_model_verification(
        public_config,
        draft_meta,
        model_id,
        verification,
    )
    return {
        **result,
        "route_id": route_id,
        "model_id": model_id,
        "provider_id": provider.provider_id,
        "provider_kind": provider.kind,
        "base_url": provider.base_url,
        "model": profile.model,
        "transport": profile.transport,
        "contract": profile.contract,
        "api_key_source": api_key_source,
        "config_scope": _llm_test_config_scope(public_config, draft_meta),
        "requires_api_key": bool(provider.requires_api_key),
        "capability": "text",
        "capability_status": "supported" if success else "unknown",
        "supports_image_input": None,
        "verification_status": verification["status"],
        "verification_checked_at": verification["checked_at"],
        "verification_error_type": verification["error_type"],
        "verification_http_status": verification["http_status"],
        "verification_persisted": verification_persisted,
    }


def _build_image_input_probe_profile(profile: Any) -> Any:
    probe_timeout = (
        public_config_module.coerce_llm_probe_timeout(profile.connect_timeout, profile.timeout)
        if hasattr(public_config_module, "coerce_llm_probe_timeout")
        else 20
    )
    retry_policy = (
        public_config_module.RetryPolicyConfig(max_attempts=1, backoff_base_seconds=0.1)
        if hasattr(public_config_module, "RetryPolicyConfig")
        else getattr(profile, "retry_policy", None)
    )
    # The probe reply must carry enough words to reference the image; the
    # confirmation detector needs the sentence intact, not a truncated "ok".
    try:
        return profile.model_copy(
            update={
                "max_output_tokens": 64,
                "timeout": probe_timeout,
                "connect_timeout": min(int(getattr(profile, "connect_timeout", probe_timeout) or probe_timeout), probe_timeout),
                "streaming": False,
                "retry_policy": retry_policy,
            }
        )
    except Exception:
        probe_profile = copy.deepcopy(profile)
        probe_profile.max_output_tokens = 64
        probe_profile.timeout = probe_timeout
        probe_profile.connect_timeout = min(int(getattr(profile, "connect_timeout", probe_timeout) or probe_timeout), probe_timeout)
        probe_profile.streaming = False
        if retry_policy is not None:
            probe_profile.retry_policy = retry_policy
        return probe_profile


def _image_input_probe_status(error_text: str) -> tuple[bool | None, str]:
    lowered = str(error_text or "").lower()
    if any(pattern in lowered for pattern in _IMAGE_INPUT_UNSUPPORTED_PATTERNS):
        return False, "unsupported"
    return None, "unknown"


def _build_image_input_probe_config(
    public_config: dict[str, Any],
    *,
    model_id: str,
    route_id: str,
    provider: Any,
    profile: Any,
    api_key: str | None,
) -> Any:
    probe_config = build_effective_config(public_config)
    probe_provider = copy.deepcopy(provider)
    probe_profile = _build_image_input_probe_profile(profile)
    probe_provider.provider_id = str(provider.provider_id or "").strip()
    probe_profile.profile_id = route_id
    probe_profile.provider_id = probe_provider.provider_id
    probe_profile.supports_image_input = True
    probe_config.llm.providers[probe_provider.provider_id] = probe_provider
    probe_config.llm.profiles[route_id] = probe_profile
    model_entry = probe_config.llm.model_library.get(str(model_id or "").strip())
    if isinstance(model_entry, dict):
        model_entry["provider_id"] = probe_provider.provider_id
        model_entry["supports_image_input"] = True

    class _ProbeConfig:
        def __init__(self, wrapped: Any) -> None:
            self._wrapped = wrapped
            self.llm = wrapped.llm

        def __getattr__(self, name: str) -> Any:
            return getattr(self._wrapped, name)

        def get_api_key_for_profile(self, profile_id=None, role="primary"):
            if str(profile_id or "").strip() == route_id:
                return api_key
            return self._wrapped.get_api_key_for_profile(profile_id=profile_id, role=role)

    return _ProbeConfig(probe_config)


def _run_draft_test_llm_image_input(
    public_config: dict[str, Any],
    model_id: str,
    route_id: str,
    profile: Any,
    provider: Any,
    api_key: str | None,
    api_key_source: str,
    draft_meta: dict | None,
) -> dict[str, Any]:
    if provider.requires_api_key and not api_key:
        result: dict[str, Any] = {
            "ok": False,
            "message": f"missing API key for provider `{provider.provider_id}`",
            "capability": "image_input",
            "capability_status": "unknown",
            "supports_image_input": None,
            "capability_reason": "missing_api_key",
        }
    elif not provider.base_url:
        result = {
            "ok": False,
            "message": f"missing base_url for provider `{provider.provider_id}`",
            "capability": "image_input",
            "capability_status": "unknown",
            "supports_image_input": None,
            "capability_reason": "missing_base_url",
        }
    else:
        if not provider.requires_api_key:
            api_key = None
        try:
            validate_llm_provider_target(provider, context="probe", resolve_dns=True)
        except ValueError as exc:
            result = {
                "ok": False,
                "message": str(exc),
                "capability": "image_input",
                "capability_status": "unknown",
                "supports_image_input": None,
                "capability_reason": "invalid_provider_target",
            }
            _record_config_scene_event(
                "llm_capability_test",
                "config.llm_capability_test.completed",
                message="Draft LLM image input capability test blocked by provider target validation.",
                level="error",
                outcome="failed",
                fields={
                    "routeId": route_id,
                    "modelId": model_id,
                    "providerId": provider.provider_id,
                    "providerKind": provider.kind,
                    "model": profile.model,
                    "transport": profile.transport,
                    "contract": profile.contract,
                    "configScope": _llm_test_config_scope(public_config, draft_meta),
                    "capability": "image_input",
                    "capabilityStatus": "unknown",
                    "supportsImageInput": None,
                    "reason": "invalid_provider_target",
                },
                lifecycle=True,
            )
            return {
                **result,
                "route_id": route_id,
                "model_id": model_id,
                "provider_id": provider.provider_id,
                "provider_kind": provider.kind,
                "base_url": provider.base_url,
                "model": profile.model,
                "transport": profile.transport,
                "contract": profile.contract,
                "api_key_source": api_key_source,
                "config_scope": _llm_test_config_scope(public_config, draft_meta),
                "requires_api_key": bool(provider.requires_api_key),
            }
        probe_config = _build_image_input_probe_config(
            public_config,
            model_id=model_id,
            route_id=route_id,
            provider=provider,
            profile=profile,
            api_key=api_key,
        )

        messages = [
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
        try:
            from core.llm import LLMClient

            client = LLMClient(config=probe_config, profile_id=route_id)
            probe_reply = invoke_llm(
                client,
                messages,
                tools=[],
                context=LLMInvocationContext(
                    surface="config_image_input_probe",
                    run_kind="non_conversation_probe",
                    agent_id="config_service",
                    llm_slot="vision",
                    model_id=model_id,
                    cache_scope="config_probe",
                    cache_partition=f"config-image-input-probe-{route_id}",
                    prompt_purpose="image_input_probe",
                    conversation_bound=False,
                ),
                metadata={"probeCapability": "image_input"},
            )
            result = _image_input_probe_success_result(probe_reply)
        except Exception as exc:
            error_text = public_config_module.redact_llm_probe_error(str(exc), api_key=api_key)
            supports_image_input, capability_status = _image_input_probe_status(error_text)
            result = {
                "ok": False,
                "message": (
                    "image input is not supported by this model route"
                    if capability_status == "unsupported"
                    else error_text
                ),
                "capability": "image_input",
                "capability_status": capability_status,
                "supports_image_input": supports_image_input,
                "capability_reason": type(exc).__name__,
                "error": error_text,
            }
    _record_config_scene_event(
        "llm_capability_test",
        "config.llm_capability_test.completed",
        message="Draft LLM image input capability test completed.",
        level="info" if result.get("supports_image_input") is True else "warning",
        outcome="succeeded" if result.get("supports_image_input") is True else "failed",
        fields={
            "routeId": route_id,
            "modelId": model_id,
            "providerId": provider.provider_id,
            "providerKind": provider.kind,
            "model": profile.model,
            "apiKeySource": api_key_source,
            "requiresApiKey": bool(provider.requires_api_key),
            "transport": profile.transport,
            "contract": profile.contract,
            "configScope": _llm_test_config_scope(public_config, draft_meta),
            "capability": "image_input",
            "capabilityStatus": result.get("capability_status"),
            "supportsImageInput": result.get("supports_image_input"),
            "reason": result.get("capability_reason"),
        },
        lifecycle=True,
    )
    return {
        **result,
        "route_id": route_id,
        "model_id": model_id,
        "provider_id": provider.provider_id,
        "provider_kind": provider.kind,
        "base_url": provider.base_url,
        "model": profile.model,
        "transport": profile.transport,
        "contract": profile.contract,
        "api_key_source": api_key_source,
        "config_scope": _llm_test_config_scope(public_config, draft_meta),
        "requires_api_key": bool(provider.requires_api_key),
    }


def _read_raw_public_config() -> str:
    try:
        return CONFIG_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _catalog_protocol_diagnostic(
    provider: dict[str, Any],
    model: dict[str, Any],
) -> str:
    protocols = provider.get("protocols", {})
    protocols = protocols if isinstance(protocols, dict) else {}
    allowed = {
        str(item or "").strip().lower().replace("-", "_")
        for item in protocols.get("allowed", [])
        if str(item or "").strip()
    }
    routes = protocols.get("routes", {})
    routes = routes if isinstance(routes, dict) else {}
    upstream_id = str(model.get("upstream_id") or "").strip()
    configured = str(
        model.get("wire_protocol")
        or routes.get(upstream_id)
        or protocols.get("default")
        or ""
    ).strip().lower().replace("-", "_")
    if configured and allowed and configured not in allowed:
        return "protocol_mismatch"
    defaults = model.get("defaults", {})
    defaults = defaults if isinstance(defaults, dict) else {}
    strict = bool(model.get("strict_compatibility", defaults.get("strict_compatibility", True)))
    if strict and not configured:
        return "protocol_unknown"
    return ""


def _bounded_catalog_capability_string(value: Any) -> str:
    if not isinstance(value, str) or _PENDING_SECRET_PREFIX in value:
        return ""
    return value[:64]


def _project_catalog_capabilities(value: Any) -> dict[str, Any]:
    capabilities = value if isinstance(value, dict) else {}
    projected: dict[str, Any] = {}
    for raw_field, raw_observation in list(capabilities.items())[
        :_MAX_CATALOG_CAPABILITY_FIELDS
    ]:
        if not isinstance(raw_field, str) or not isinstance(raw_observation, dict):
            continue
        field = raw_field.strip()
        if (
            not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", field)
            or any(
                part in field
                for part in _SENSITIVE_CATALOG_CAPABILITY_FIELD_PARTS
            )
        ):
            continue
        observation_value = raw_observation.get("value")
        source = raw_observation.get("source")
        if (
            not isinstance(observation_value, str)
            or observation_value not in CAPABILITY_VALUES
            or not isinstance(source, str)
            or source not in CAPABILITY_SOURCE_PRIORITY
        ):
            continue
        projected[field] = {
            "value": observation_value,
            "source": source,
            "confidence": _bounded_catalog_capability_string(
                raw_observation.get("confidence")
            ),
            "checked_at": _bounded_catalog_capability_string(
                raw_observation.get("checked_at")
            ),
        }
    return projected


def _project_catalog_verification(value: Any) -> dict[str, Any]:
    raw = value if isinstance(value, dict) else {}
    status = str(raw.get("status") or "unverified").strip().lower()
    if status not in {"unverified", "verified", "failed"}:
        status = "unverified"
    try:
        http_status = int(raw.get("httpStatus")) if raw.get("httpStatus") is not None else None
    except (TypeError, ValueError):
        http_status = None
    if http_status is not None and not 100 <= http_status <= 599:
        http_status = None
    # Only surface the sanitized `message` field. Never pass through rawMessage
    # (may contain credential material from historical catalog entries).
    message = _sanitize_verification_message(str(raw.get("message") or ""))
    return {
        "verificationStatus": status,
        "verificationCheckedAt": str(raw.get("checkedAt") or "")[:64],
        "verificationErrorType": str(raw.get("errorType") or "")[:64],
        "verificationHttpStatus": http_status,
        "verificationMessage": message[:240],
    }


def _project_catalog_reasoning_contract(
    value: Any,
    *,
    provider_fingerprint: str,
    pinned_model: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Project reasoning contract for Config catalog rows.

    Operator pin defaults take precedence over catalog probe evidence (D1).
    Probe verification still surfaces as verificationStatus when no operator
    values are declared.
    """
    from core.web.services.agent_model_candidate_service import project_reasoning_contract

    raw = value if isinstance(value, dict) else {}
    status = str(raw.get("verificationStatus") or "unverified").strip().lower()
    if status not in {"unverified", "verified", "failed", "stale"}:
        status = "unverified"
    if status == "verified" and str(raw.get("providerFingerprint") or "") != provider_fingerprint:
        status = "stale"

    pinned = pinned_model if isinstance(pinned_model, dict) else {}
    observed = {"reasoningContract": raw} if raw else {}
    projected = project_reasoning_contract(
        pinned,
        observed,
        current_provider_fingerprint=provider_fingerprint,
    )
    values = [str(item)[:16] for item in list(projected.get("reasoningEffortValues") or [])[:10]]
    source = str(projected.get("capabilitySource") or projected.get("reasoningDefaultSource") or "")[:32]
    if values and source == "operator_override":
        # Operator declaration is enough to show UI; keep probe status secondary.
        display_status = "verified" if status == "verified" else "declared"
    elif values and status == "verified":
        display_status = "verified"
    else:
        display_status = status
    return {
        "reasoningVerificationStatus": display_status,
        "reasoningEffortValues": values,
        "defaultReasoningEffort": str(projected.get("defaultReasoningEffort") or "")[:16],
        "reasoningAdapter": str(projected.get("reasoningAdapter") or "none")[:32],
        "reasoningCapabilitySource": source,
        "reasoningCheckedAt": str(raw.get("checkedAt") or "")[:64],
    }


def _sweep_absent_model_catalog_providers(public_config: dict[str, Any]) -> list[str]:
    """Prune catalog entries whose provider no longer exists in the saved config.

    Runs only on saved-config readers (workspace GET and config apply). Draft
    views must never sweep: a draft that deletes a provider has not removed it
    from the persisted config yet, and discarding that draft must keep the
    discovery history intact. Schema-v1 configs are skipped as well — legacy
    capability records live under the same ``state["providers"]`` keys and are
    not provider-registry entries. Persistence is opportunistic: the state file
    is written only when something was actually pruned, so steady-state reads
    never write.

    Selection rationale: apply_config_workspace is the single persistence gate
    for provider deletions (draft flows only mutate the in-memory draft and land
    here on apply), so sweeping there covers future removals synchronously;
    sweeping the saved-config workspace read additionally catches legacy stock
    and removals that bypass the apply path (e.g. duplicate-provider merge
    writes config directly via provider_merge_migration).

    Live-reference guard: a provider whose catalogue is still referenced by a
    dialogue binding (model id under ``<provider_id>/``, including bindings
    stored in the SQLite agent store) keeps its catalog entry — pruning it
    would orphan the bound sessions with no way to resolve their model.
    """
    llm = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    if not isinstance(llm, dict) or int(llm.get("schema_version") or 2) != 2:
        return []
    providers = llm.get("providers", {})
    if not isinstance(providers, dict):
        return []
    try:
        state = load_model_catalog_state()
    except ValueError:
        return []
    pruned_state, pruned_ids = prune_absent_provider_entries(
        state,
        configured_provider_ids=frozenset(providers),
    )
    if not pruned_ids:
        return []
    blocked = _provider_ids_with_live_references(pruned_ids)
    if blocked:
        for provider_id, reference_count in sorted(blocked.items()):
            _record_config_scene_event(
                "model_catalog",
                "config.model_catalog.prune_skipped_live_refs",
                message="Model catalog prune skipped: live dialogue bindings still reference the provider.",
                level="warning",
                outcome="blocked",
                fields={"providerId": provider_id, "liveReferenceCount": reference_count},
            )
        pruned_state, pruned_ids = prune_absent_provider_entries(
            state,
            configured_provider_ids=frozenset(providers) | frozenset(blocked),
        )
        if not pruned_ids:
            return []
    try:
        _save_model_catalog_state_and_invalidate(pruned_state)
    except (OSError, ValueError):
        return pruned_ids
    return pruned_ids


def _provider_ids_with_live_references(provider_ids: list[str]) -> dict[str, int]:
    """Return live binding reference counts for providers slated for prune.

    Best effort by design: a scan failure must never block the prune pipeline,
    it just means this guard stays silent for that provider.
    """
    blocked: dict[str, int] = {}
    for provider_id in provider_ids:
        try:
            impact = scan_provider_live_references(provider_id)
        except Exception:  # noqa: BLE001 - guard must stay exception-free
            continue
        count = int(impact.get("liveReferenceCount") or 0)
        if count:
            blocked[provider_id] = count
    return blocked


def summarize_model_catalog(
    state: dict[str, Any],
    *,
    public_config: dict[str, Any],
) -> dict[str, Any]:
    llm = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    configured_providers = llm.get("providers", {}) if isinstance(llm, dict) else {}
    from .agent_model_candidate_service import model_channel_evidence

    catalog_providers = state.get("providers", {}) if isinstance(state, dict) else {}
    now = datetime.now(timezone.utc).isoformat()
    providers: dict[str, Any] = {}
    # Schema v2: the provider registry is authoritative — catalog entries whose
    # provider left the config are dead discovery history and must not surface
    # in the projected catalog (the physical sweep above removes them from the
    # state file; this keeps stale entries out of every projection view, even
    # draft views built before the sweep persisted). Schema v1 keeps the union:
    # its legacy-imported capability records are not registry entries.
    try:
        schema_v2 = int(llm.get("schema_version") or 2) == 2
    except (TypeError, ValueError):
        schema_v2 = True
    raw_provider_ids = sorted(
        set(configured_providers if isinstance(configured_providers, dict) else {})
        | (
            set()
            if schema_v2
            else set(catalog_providers if isinstance(catalog_providers, dict) else {})
        )
    )
    provider_ids: list[str] = []
    for raw_provider_id in raw_provider_ids:
        try:
            provider_ids.append(validate_provider_id(str(raw_provider_id)))
        except ValueError:
            continue
    for provider_id in provider_ids[:100]:
        configured = (
            configured_providers.get(provider_id, {})
            if isinstance(configured_providers, dict)
            else {}
        )
        configured = configured if isinstance(configured, dict) else {}
        catalog = (
            catalog_providers.get(provider_id, {})
            if isinstance(catalog_providers, dict)
            else {}
        )
        catalog = catalog if isinstance(catalog, dict) else {}
        pinned = configured.get("models", {})
        pinned = pinned if isinstance(pinned, dict) else {}
        catalog_models = catalog.get("models", {})
        catalog_models = catalog_models if isinstance(catalog_models, dict) else {}
        models: dict[str, Any] = {}
        provider_protocol_status = ""
        has_verified_pin = False
        try:
            current_provider_fingerprint = provider_discovery_fingerprint(configured) if configured else ""
        except ValueError:
            current_provider_fingerprint = ""
        for model_key in sorted(set(pinned) | set(catalog_models))[:500]:
            try:
                model_ref = make_model_ref(str(provider_id), str(model_key))
            except ValueError:
                continue
            pinned_model = pinned.get(model_key, {})
            pinned_model = pinned_model if isinstance(pinned_model, dict) else {}
            catalog_model = catalog_models.get(model_key, {})
            catalog_model = catalog_model if isinstance(catalog_model, dict) else {}
            if not has_verified_pin and catalog_model.get("verification"):
                has_verified_pin = model_channel_evidence(
                    pinned_model, catalog_model, catalog, current_provider_fingerprint,
                )["verifiedPinned"]
            protocol_status = (
                _catalog_protocol_diagnostic(configured, pinned_model)
                if pinned_model
                else ""
            )
            if protocol_status == "protocol_mismatch":
                provider_protocol_status = "protocol_mismatch"
            elif protocol_status == "protocol_unknown" and not provider_protocol_status:
                provider_protocol_status = "blocked"
            # Draft pins always win over discovery "observed"/"unknown".
            # Previously catalog availability (e.g. observed) blocked the pin upgrade,
            # so UI showed "已固定 1 / 已发现 18" while draft already had 19 pins.
            if pinned_model:
                catalog_avail = str(catalog_model.get("availability") or "").strip()
                if catalog_avail == "missing_remote":
                    availability = "missing_remote"
                else:
                    availability = "pinned"
            else:
                availability = str(catalog_model.get("availability") or "unknown")[:64]
            models[str(model_key)] = {
                "modelKey": str(model_key),
                "modelRef": model_ref,
                "upstreamId": str(
                    pinned_model.get("upstream_id")
                    or catalog_model.get("upstreamId")
                    or model_key
                )[:256],
                "label": str(
                    pinned_model.get("label")
                    or catalog_model.get("label")
                    or model_key
                )[:256],
                "availability": availability,
                "status": protocol_status or availability,
                "capabilities": _project_catalog_capabilities(
                    catalog_model.get("capabilities")
                ),
                **_project_catalog_verification(catalog_model.get("verification")),
                **_project_catalog_reasoning_contract(
                    catalog_model.get("reasoningContract"),
                    provider_fingerprint=current_provider_fingerprint,
                    pinned_model=pinned_model,
                ),
            }
        status = provider_protocol_status or str(
            catalog.get("status") or "not_discovered"
        )[:64]
        discovery = configured.get("discovery", {})
        discovery = discovery if isinstance(discovery, dict) else {}
        try:
            ttl_seconds = int(discovery.get("cache_ttl_seconds") or 0)
        except (TypeError, ValueError):
            ttl_seconds = 0
        warnings: list[dict[str, Any]] = []
        for warning in catalog.get("warnings", [])[:20]:
            if not isinstance(warning, dict):
                continue
            warnings.append(
                {
                    "code": str(warning.get("code") or "")[:64],
                    "modelKeys": [
                        str(item)[:128]
                        for item in warning.get("modelKeys", [])[:20]
                    ]
                    if isinstance(warning.get("modelKeys"), list)
                    else [],
                }
            )
        providers[str(provider_id)] = {
            "providerId": str(provider_id),
            "status": status,
            "catalogStale": bool(catalog.get("catalogStale")),
            "hasVerifiedPinnedModel": has_verified_pin,
            "refreshDue": provider_catalog_refresh_due(
                state,
                str(provider_id),
                ttl_seconds=max(0, min(ttl_seconds, 86400)),
                now=now,
            ),
            "lastAttemptAt": str(catalog.get("lastAttemptAt") or "")[:64],
            "lastSuccessAt": str(catalog.get("lastSuccessAt") or "")[:64],
            "lastErrorType": str(catalog.get("lastErrorType") or "")[:64],
            "modelCount": len(models),
            "pinnedCount": len(pinned),
            "observedCount": sum(
                1
                for item in models.values()
                if item.get("availability") == "observed"
            ),
            "models": models,
            "warnings": warnings,
        }
    return {
        "schemaVersion": int(state.get("schemaVersion") or 2)
        if isinstance(state, dict)
        else 2,
        "providerCount": len(providers),
        "modelCount": sum(item["modelCount"] for item in providers.values()),
        "providers": providers,
    }


def _provider_workspace_fields(public_config: dict[str, Any]) -> dict[str, Any]:
    llm = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    try:
        catalog = load_model_catalog_state()
    except ValueError:
        catalog = {"schemaVersion": 2, "providers": {}}
    return {
        "schemaVersion": int(llm.get("schema_version") or 2)
        if isinstance(llm, dict)
        else 1,
        "providerOptions": list_llm_provider_options(public_config),
        "modelCatalog": summarize_model_catalog(
            catalog,
            public_config=public_config,
        ),
    }


_MODEL_SETTINGS_WORKSPACE = ContextVar("model_settings_workspace", default=False)


@contextmanager
def model_settings_workspace_scope():
    """Keep Launcher workspace builds independent of platform diagnostics."""
    token = _MODEL_SETTINGS_WORKSPACE.set(True)
    try:
        yield
    finally:
        _MODEL_SETTINGS_WORKSPACE.reset(token)


def _build_workspace(
    public_config: dict[str, Any],
    *,
    draft_meta: dict | None = None,
    base_hash: str = "",
    message: str = "",
    raw_toml: str | None = None,
    env_write_failures: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    public_config = _with_config_workspace_defaults(public_config)
    model_settings = _MODEL_SETTINGS_WORKSPACE.get()
    lang = _resolve_workspace_language(public_config)
    llm_cfg = public_config.get("llm", {})
    model_library = llm_cfg.get("model_library", {}) if isinstance(llm_cfg, dict) else {}
    draft_hash = public_config_hash(public_config)
    normalized_meta = _normalize_draft_meta(draft_meta)
    editor_config = {"llm": llm_cfg} if model_settings else public_config
    editor_sections = build_editor_sections(editor_config, lang)
    workspace = {
        "message": message,
        "hash": draft_hash,
        "baseHash": str(base_hash or draft_hash).strip() or draft_hash,
        "language": lang,
        "envWriteFailureCount": len(env_write_failures or []),
        "envWriteFailures": list(env_write_failures or [])[:50],
        "modelLibraryCount": len(model_library) if isinstance(model_library, dict) else 0,
        "modelAliasUsage": scan_model_alias_usage(
            public_config,
            project_root=MODEL_REFERENCE_PROJECT_ROOT,
        ),
        "publicConfig": public_config,
        "draftMeta": normalized_meta,
        "editorSections": editor_sections,
        "editorMeta": build_editor_meta(editor_config, lang),
        **_provider_workspace_fields(public_config),
        "modelPresetOptions": list_llm_model_preset_options(),
        "decisionModelPresets": decision_model_preset_payloads(),
        "providerPresetOptions": list_llm_provider_preset_options(),
        "modelOptions": _decorate_model_options(public_config, normalized_meta),
    }
    if model_settings:
        return workspace

    diagnostics = inspect_public_config(public_config)
    diagnosis = diagnostics.get("diagnosis", {})
    contract = get_workbench_contract(public_config)
    return {
        **workspace,
        "configPath": str(CONFIG_PATH),
        "runtimeProfile": public_config.get("runtime", {}).get("profile", "safe_local"),
        "defaultMode": contract["defaultMode"],
        "defaultRoute": contract["defaultRoute"],
        "intakeMode": contract["intakeMode"],
        "modeAvailability": contract["modeAvailability"],
        "domainAvailability": contract["domainAvailability"],
        "blockingCount": len(diagnosis.get("blocking_issues") or []),
        "warningCount": len(diagnosis.get("warnings") or []),
        "themeBackgroundImagePath": _theme_background_path(public_config),
        "themeBackgroundImageUrl": theme_background_image_url(_theme_background_path(public_config)),
        "themeBackgroundReadability": _theme_background_readability(public_config),
        "sections": _config_sections(lang, editor_sections),
        "featureDecisions": feature_config_snapshot(public_config),
        "rawToml": _read_raw_public_config() if raw_toml is None else raw_toml,
        "diagnosis": diagnosis,
        "summary": diagnostics.get("summary", {}),
    }


def _prepare_submitted_public_config(public_config: dict[str, Any] | None, old_public: dict[str, Any]) -> dict[str, Any]:
    old_with_defaults = _with_config_workspace_defaults(old_public)
    submitted = copy.deepcopy(public_config) if isinstance(public_config, dict) else copy.deepcopy(old_with_defaults)
    submitted_with_secret_blanks = preserve_secret_blanks(submitted, old_with_defaults)
    prepared = _with_config_workspace_defaults(submitted_with_secret_blanks, repair_stale_model_ref=False)
    raw_submitted_git_model_ref = _git_commit_model_ref(submitted_with_secret_blanks)
    old_raw_git_model_ref = _git_commit_model_ref(old_public)
    old_default_git_model_ref = _git_commit_model_ref(old_with_defaults)
    if (
        raw_submitted_git_model_ref
        and raw_submitted_git_model_ref == old_raw_git_model_ref
        and raw_submitted_git_model_ref != old_default_git_model_ref
    ):
        _set_git_commit_model_ref(prepared, old_default_git_model_ref)
    return strip_runtime_model_capability_fields(prepared)


def _normalize_apply_base_config(base_config: dict[str, Any] | None, old_public: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(base_config, dict):
        return None
    old_with_defaults = _with_config_workspace_defaults(old_public)
    prepared = _with_config_workspace_defaults(preserve_secret_blanks(copy.deepcopy(base_config), old_with_defaults))
    return strip_runtime_model_capability_fields(prepared)


def _config_values_equal(left: Any, right: Any) -> bool:
    return left == right


def _iter_config_changed_paths(base: Any, submitted: Any, prefix: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    if isinstance(base, dict) and isinstance(submitted, dict):
        paths: list[tuple[str, ...]] = []
        keys = sorted(set(base.keys()) | set(submitted.keys()), key=str)
        for key in keys:
            key_path = (*prefix, str(key))
            if key not in base or key not in submitted:
                paths.append(key_path)
                continue
            paths.extend(_iter_config_changed_paths(base[key], submitted[key], key_path))
        return paths
    if _config_values_equal(base, submitted):
        return []
    return [prefix]


def _get_config_path(root: Any, path: tuple[str, ...]) -> Any:
    current = root
    for token in path:
        if isinstance(current, dict) and token in current:
            current = current[token]
            continue
        return _MISSING
    return current


def _set_config_path(root: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    current: dict[str, Any] = root
    for token in path[:-1]:
        next_value = current.get(token)
        if not isinstance(next_value, dict):
            next_value = {}
            current[token] = next_value
        current = next_value
    current[path[-1]] = copy.deepcopy(value)


def _delete_config_path(root: dict[str, Any], path: tuple[str, ...]) -> None:
    current: Any = root
    for token in path[:-1]:
        if not isinstance(current, dict) or token not in current:
            return
        current = current[token]
    if isinstance(current, dict):
        current.pop(path[-1], None)


def _format_config_path(path: tuple[str, ...]) -> str:
    return ".".join(path)


def _model_library_ids(public_config: dict[str, Any]) -> set[str]:
    llm_config = public_config.get("llm", {}) if isinstance(public_config.get("llm", {}), dict) else {}
    model_library = llm_config.get("model_library", {}) if isinstance(llm_config, dict) else {}
    if not isinstance(model_library, dict):
        return set()
    return {str(model_id) for model_id in model_library.keys()}


def _changed_model_ids_from_paths(changed_paths: list[tuple[str, ...]], base_config: dict[str, Any], submitted: dict[str, Any]) -> list[str]:
    base_ids = _model_library_ids(base_config)
    submitted_ids = _model_library_ids(submitted)
    touched = {
        path[2]
        for path in changed_paths
        if len(path) >= 3 and path[0] == "llm" and path[1] == "model_library"
    }
    return sorted(str(model_id) for model_id in touched if model_id in base_ids and model_id in submitted_ids)


def _added_model_ids_from_paths(changed_paths: list[tuple[str, ...]], base_config: dict[str, Any], submitted: dict[str, Any]) -> list[str]:
    base_ids = _model_library_ids(base_config)
    submitted_ids = _model_library_ids(submitted)
    touched = {
        path[2]
        for path in changed_paths
        if len(path) >= 3 and path[0] == "llm" and path[1] == "model_library"
    }
    return sorted(str(model_id) for model_id in touched if model_id in submitted_ids and model_id not in base_ids)


def _removed_model_ids_from_paths(changed_paths: list[tuple[str, ...]], base_config: dict[str, Any], submitted: dict[str, Any]) -> list[str]:
    base_ids = _model_library_ids(base_config)
    submitted_ids = _model_library_ids(submitted)
    touched = {
        path[2]
        for path in changed_paths
        if len(path) >= 3 and path[0] == "llm" and path[1] == "model_library"
    }
    return sorted(str(model_id) for model_id in touched if model_id in base_ids and model_id not in submitted_ids)


def _merge_submitted_config_changes(
    *,
    base_config: dict[str, Any] | None,
    submitted: dict[str, Any],
    old_public: dict[str, Any],
    lang: str,
) -> tuple[dict[str, Any], list[tuple[str, ...]], list[tuple[str, ...]]]:
    if base_config is None:
        changed_paths = _iter_config_changed_paths(old_public, submitted)
        return submitted, changed_paths, []

    changed_paths = _iter_config_changed_paths(base_config, submitted)
    merged = copy.deepcopy(old_public)
    conflicted_paths: list[tuple[str, ...]] = []
    for path in changed_paths:
        base_value = _get_config_path(base_config, path)
        current_value = _get_config_path(old_public, path)
        if not _config_values_equal(base_value, current_value):
            conflicted_paths.append(path)
            continue
        submitted_value = _get_config_path(submitted, path)
        if submitted_value is _MISSING:
            _delete_config_path(merged, path)
        else:
            _set_config_path(merged, path, submitted_value)

    if conflicted_paths:
        preview = ", ".join(_format_config_path(path) for path in conflicted_paths[:8])
        raise ConfigConflictError(
            text_for(
                lang,
                zh=f"当前配置中的这些字段已被其他页面或进程改动，请重新加载后再保存：{preview}",
                en=f"These config fields changed in another page or process. Reload before saving: {preview}",
            )
        )
    return merged, changed_paths, []


def _assert_base_hash_matches(base_hash: str, old_public: dict[str, Any], lang: str) -> str:
    current_hash = public_config_hash(_with_config_workspace_defaults(old_public))
    raw_current_hash = public_config_hash(old_public)
    expected_hash = str(base_hash or "").strip()
    if expected_hash and expected_hash not in {current_hash, raw_current_hash}:
        raise ConfigConflictError(
            text_for(
                lang,
                zh="当前配置已被其他页面或进程改动，请重新加载后再保存这次修改",
                en="The saved config changed in another page or process. Reload before saving these changes.",
            )
        )
    return current_hash


def _assert_apply_base_hash_matches(base_hash: str, base_config: dict[str, Any], lang: str) -> str:
    base_hash_value = public_config_hash(_with_config_workspace_defaults(base_config))
    expected_hash = str(base_hash or "").strip()
    if expected_hash and expected_hash != base_hash_value:
        raise ConfigConflictError(
            text_for(
                lang,
                zh="设置页的配置基线已过期，请重新加载后再保存这次修改",
                en="The config edit baseline is stale. Reload before saving these changes.",
            )
        )
    return base_hash_value


def _resolve_apply_base_config(
    *,
    base_hash: str,
    submitted_base: dict[str, Any] | None,
    old_public: dict[str, Any],
    current_public: dict[str, Any],
    lang: str,
) -> dict[str, Any] | None:
    """Resolve the merge baseline for apply.

    Draft pin/credential loops on the settings page sometimes send a mismatched
    (baseConfig, baseHash) pair while baseHash still matches on-disk config.
    Heal those client pairing bugs instead of hard-failing, but still reject
    true concurrent writers (baseHash no longer matches disk).
    """
    if submitted_base is None:
        _assert_base_hash_matches(base_hash, old_public, lang)
        return None

    expected_hash = str(base_hash or "").strip()
    base_config_hash = public_config_hash(_with_config_workspace_defaults(submitted_base))
    disk_hash = public_config_hash(current_public)
    raw_disk_hash = public_config_hash(old_public)
    disk_hashes = {disk_hash, raw_disk_hash}

    if not expected_hash or expected_hash == base_config_hash:
        if expected_hash:
            return submitted_base
        # Empty baseHash: still require the client baseline to match disk.
        if base_config_hash in disk_hashes:
            return submitted_base
        raise ConfigConflictError(
            text_for(
                lang,
                zh="设置页的配置基线已过期，请重新加载后再保存这次修改",
                en="The config edit baseline is stale. Reload before saving these changes.",
            )
        )

    # baseHash matches disk → trust disk as merge baseline (ignore bad baseConfig).
    if expected_hash in disk_hashes:
        _record_config_scene_event(
            "validate",
            "config.workspace.apply_baseline_healed",
            message="Healed inconsistent client baseConfig using on-disk baseline.",
            outcome="healed",
            fields={
                "expectedBaseHash": expected_hash,
                "clientBaseConfigHash": base_config_hash,
                "diskHash": disk_hash,
                "healStrategy": "use_disk_baseline",
            },
            lifecycle=True,
        )
        return current_public

    # baseConfig matches disk → trust baseConfig (ignore bad baseHash).
    if base_config_hash in disk_hashes:
        _record_config_scene_event(
            "validate",
            "config.workspace.apply_baseline_healed",
            message="Healed inconsistent client baseHash using baseConfig that matches disk.",
            outcome="healed",
            fields={
                "expectedBaseHash": expected_hash,
                "clientBaseConfigHash": base_config_hash,
                "diskHash": disk_hash,
                "healStrategy": "use_client_base_config",
            },
            lifecycle=True,
        )
        return submitted_base

    raise ConfigConflictError(
        text_for(
            lang,
            zh="设置页的配置基线已过期，请重新加载后再保存这次修改",
            en="The config edit baseline is stale. Reload before saving these changes.",
        )
    )


# ---------------------------------------------------------------------------
# Result-level cache for GET /api/config/workspace and GET /api/config/public.
#
# Why: both endpoints rebuild their whole payload per request (2x AppConfig
# pydantic validation, per-model ProviderConfig/LLMProfile.model_validate for
# every model, multiple full-config deepcopies, hash recomputation, and a
# raw config.toml re-read for rawToml). Idle cost is ~90ms and GIL contention
# under agent load historically amplified it to seconds. load_public_config's
# mtime+size cache only removes the TOML parse, not the rebuild.
#
# Cache key = on-disk signature (config.toml mtime_ns+size, plus the sibling
# model-catalog-state.json) + the bound load_public_config callable + TTL.
# Signature covers every file-derived input; the bound loader participates in
# the key so any rebinding of config_service.load_public_config (test
# monkeypatching, alternate sources) can never be served a stale entry. The
# TTL only bounds the file-independent volatile inputs, which are:
#   - scan_model_alias_usage (scans sessions/decisions/run files under the
#     project root) — advisory deletion-impact counters; the deletion gate
#     re-scans fresh synchronously via assert_model_delete_safe at apply time,
#   - user env-var / pending API-key display state inside modelOptions — only
#     mutated through the apply path, which invalidates explicitly.
# TTL = 90s (mid-upper end of the 60-120s design window). The frontend
# react-query staleTime is 30s, so any backend TTL >= 30s introduces no new
# user-visible staleness; every in-process write path invalidates explicitly
# and external hand-edits are caught by the mtime+size signature immediately,
# so the TTL never delays visibility of an actual config change.
#
# Concurrency: these getters run on the sync threadpool. Compute-then-swap
# stays the store contract (the dict store is atomic under the GIL, last store
# wins idempotently, and readers always get deep copies), but a per-key
# single-flight gate (see _CONFIG_RESULT_FLIGHTS below) ensures only one
# thread pays the full slow path per key at a time — the boot volley of
# concurrent first hits waits and shares instead of each thread rescanning
# every model alias. Invalidation remains lock-free: writers never touch the
# flight gate, so a cache write/clear is never blocked by waiting readers.
# ---------------------------------------------------------------------------

_CONFIG_RESULT_CACHE_TTL_SECONDS = 90.0
_CONFIG_RESULT_CACHE: dict[str, "_ConfigResultCacheEntry"] = {}


@dataclasses.dataclass(frozen=True)
class _ConfigResultCacheEntry:
    signature: tuple[Any, ...]
    expires_at: float
    payload: dict[str, Any]


def _config_result_cache_file_signature(path: Path) -> tuple[str, int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (str(path), stat.st_mtime_ns, stat.st_size)


def _config_result_cache_signature() -> tuple[Any, ...]:
    """Signature of everything the cached payloads are derived from.

    Files feeding the payloads: rawToml and publicConfig both come from
    load_public_config (import-time CONFIG_PATH in production), and
    modelCatalog reads the sibling model-catalog-state.json of the dynamically
    resolved config path (VIBELUTION_CONFIG_PATH). Path strings are part of the
    signature so same-size same-mtime files in different directories (pytest
    tmp dirs) never share an entry, and the bound load_public_config callable
    itself is included so rebinding the loader (tests) always misses.
    """
    return (
        load_public_config,
        _config_result_cache_file_signature(CONFIG_PATH),
        _config_result_cache_file_signature(resolve_config_path()),
        _config_result_cache_file_signature(resolve_model_catalog_state_path()),
    )


def _invalidate_config_result_cache() -> None:
    """Drop cached bootstrap/workspace/summary payloads after config writes."""
    _CONFIG_RESULT_CACHE.clear()


def _config_result_cache_hit(key: str, signature: tuple[Any, ...]) -> dict[str, Any] | None:
    entry = _CONFIG_RESULT_CACHE.get(key)
    if entry is None or entry.signature != signature:
        return None
    if time.monotonic() >= entry.expires_at:
        return None
    return copy.deepcopy(entry.payload)


def _store_config_result_cache(key: str, signature: tuple[Any, ...], payload: dict[str, Any]) -> None:
    _CONFIG_RESULT_CACHE[key] = _ConfigResultCacheEntry(
        signature=signature,
        expires_at=time.monotonic() + _CONFIG_RESULT_CACHE_TTL_SECONDS,
        payload=payload,
    )


# Per-key single-flight gate: same-key concurrent misses share one compute.
# Modeled on GitMemoryService.refresh_git_memory (Condition + generation:
# waiters share a successful compute, a failed compute is never shared and
# every waiter falls through to its own compute). The gate guards only the
# flight bookkeeping below — never the result cache itself — so config writers
# keep their existing lock-free invalidate/swap semantics.
#
# Waiters are bounded: if the in-flight compute takes longer than the timeout
# (or its notification was lost), the waiter stops waiting and computes its own
# payload. Worst case that briefly means two concurrent computes for one key,
# which the store contract already treats as idempotent.
_CONFIG_RESULT_FLIGHT_WAIT_TIMEOUT_SECONDS = 30.0
_CONFIG_RESULT_FLIGHTS: dict[str, dict[str, Any]] = {}
_CONFIG_RESULT_FLIGHT_LOCK = threading.Condition()


def _config_result_cache_single_flight(
    key: str,
    compute: Any,
) -> dict[str, Any]:
    """Return the cached payload for ``key``, computing it at most once per volley.

    ``compute`` receives the freshly taken cache signature and returns
    ``(payload, post_signature)``. Concurrent same-key callers: the first miss
    becomes the flight leader; the others wait (bounded), then share the
    leader's stored payload when it succeeded. A leader failure is not shared —
    waiters recompute their own, and the leader's exception propagates to the
    leader only.
    """

    signature = _config_result_cache_signature()
    cached = _config_result_cache_hit(key, signature)
    if cached is not None:
        return cached
    with _CONFIG_RESULT_FLIGHT_LOCK:
        flight = _CONFIG_RESULT_FLIGHTS.setdefault(
            key, {"inflight": False, "generation": 0}
        )
        arrival_generation = flight["generation"]
        if flight["inflight"]:
            deadline = time.monotonic() + _CONFIG_RESULT_FLIGHT_WAIT_TIMEOUT_SECONDS
            while flight["inflight"]:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                _CONFIG_RESULT_FLIGHT_LOCK.wait(remaining)
            if flight["generation"] != arrival_generation:
                # The leader finished successfully and stored a payload; hand
                # it out through the normal hit path so signature/TTL rules
                # still apply (a writer that invalidated mid-flight makes this
                # miss, and this caller then computes its own fresh payload).
                shared = _config_result_cache_hit(key, _config_result_cache_signature())
                if shared is not None:
                    return shared
            # Leader failed, hit its own timeout window, or its payload was
            # invalidated before we could share: fall through and compute.
        flight["inflight"] = True
    succeeded = False
    try:
        payload, signature = compute(_config_result_cache_signature())
        _store_config_result_cache(key, signature, payload)
        succeeded = True
        return copy.deepcopy(payload)
    finally:
        with _CONFIG_RESULT_FLIGHT_LOCK:
            flight["inflight"] = False
            if succeeded:
                flight["generation"] += 1
            _CONFIG_RESULT_FLIGHT_LOCK.notify_all()


def _save_public_config_and_invalidate(
    public_config: dict[str, Any],
    *,
    ui_language_override: str | None = None,
) -> None:
    """Persist config.toml and drop the result-level cache.

    Every config_service write path must go through this wrapper (or
    _save_model_catalog_state_and_invalidate) so a save never leaves a stale
    cached workspace/summary behind. Writers outside this module are covered by
    the mtime+size signature instead. Only explicit ui.language writers
    (update_language) pass ui_language_override; every other path keeps the
    on-disk language via save_public_config's preserve mode.
    """
    if ui_language_override is None:
        # 不带关键字调用：现有测试与外部 monkeypatch 的单参 save_public_config
        # 替身继续可用；保留语义由落盘层默认执行。
        save_public_config(public_config)
    else:
        save_public_config(public_config, ui_language_override=ui_language_override)
    _invalidate_config_result_cache()


def _save_model_catalog_state_and_invalidate(state: dict[str, Any]) -> None:
    """Persist model-catalog-state.json and drop the result-level cache."""
    save_model_catalog_state(state)
    _invalidate_config_result_cache()


def _config_bootstrap_fields(public_config: dict[str, Any]) -> dict[str, Any]:
    """Build shell fields without running diagnostics or editor/tool setup."""

    contract = get_workbench_contract(public_config)
    llm_cfg = public_config.get("llm", {})
    model_library = llm_cfg.get("model_library", {})
    lang = _resolve_workspace_language(public_config)

    theme_background_path = _theme_background_path(public_config)

    return {
        "hash": public_config_hash(public_config),
        "language": lang,
        "runtimeProfile": public_config.get("runtime", {}).get("profile", "safe_local"),
        "defaultMode": contract["defaultMode"],
        "defaultRoute": contract["defaultRoute"],
        "intakeMode": contract["intakeMode"],
        "modeAvailability": contract["modeAvailability"],
        "domainAvailability": contract["domainAvailability"],
        "modelLibraryCount": len(model_library) if isinstance(model_library, dict) else 0,
        "modelLabels": _model_label_map(public_config),
        "modelImageInputSupport": _model_image_input_support_map(public_config),
        "themeBackgroundImagePath": theme_background_path,
        "themeBackgroundImageUrl": theme_background_image_url(theme_background_path),
        "themeBackgroundReadability": _theme_background_readability(public_config),
    }


def _build_config_bootstrap() -> dict[str, Any]:
    public_config = _with_config_workspace_defaults(load_public_config())
    return _config_bootstrap_fields(public_config)


def _compute_config_bootstrap_payload(pre_signature: tuple[Any, ...]) -> tuple[dict[str, Any], tuple[Any, ...]]:
    payload = _build_config_bootstrap()
    post_signature = _config_result_cache_signature()
    if post_signature != pre_signature:
        payload = _build_config_bootstrap()
        post_signature = _config_result_cache_signature()
    return payload, post_signature


def get_config_bootstrap() -> dict[str, Any]:
    """Return cached shell initialization fields without config diagnostics."""

    return _config_result_cache_single_flight("bootstrap", _compute_config_bootstrap_payload)


def _build_config_summary() -> dict[str, Any]:
    """Build the complete summary, including diagnostics and editor sections."""

    public_config = _with_config_workspace_defaults(load_public_config())
    diagnostics = inspect_public_config(public_config)
    diagnosis = diagnostics.get("diagnosis", {})
    bootstrap = _config_bootstrap_fields(public_config)
    lang = bootstrap["language"]
    return {
        **bootstrap,
        "blockingCount": len(diagnosis.get("blocking_issues") or []),
        "warningCount": len(diagnosis.get("warnings") or []),
        "sections": _config_sections(lang, build_editor_sections(public_config, lang)),
    }


def _compute_config_summary_payload(pre_signature: tuple[Any, ...]) -> tuple[dict[str, Any], tuple[Any, ...]]:
    payload = _build_config_summary()
    post_signature = _config_result_cache_signature()
    if post_signature != pre_signature:
        # A concurrent writer moved a file mid-compute: rebuild once so the
        # stored signature matches the file state the payload was built from.
        payload = _build_config_summary()
        post_signature = _config_result_cache_signature()
    return payload, post_signature


def get_config_summary() -> dict[str, Any]:
    """Return a condensed config summary for shell-wide consumers.

    Result-level cached (see the cache section above) with a per-key
    single-flight gate; callers must treat the returned dict as read-only —
    the cache always hands out deep copies.
    """

    return _config_result_cache_single_flight("summary", _compute_config_summary_payload)


def _compute_config_workspace_payload(pre_signature: tuple[Any, ...]) -> tuple[dict[str, Any], tuple[Any, ...]]:
    """Load, sweep, and build the full workspace payload (uncached slow path).

    The opportunistic catalog sweep may rewrite model-catalog-state.json, which
    changes the on-disk signature mid-compute; in that case rebuild once so the
    signature stored with the payload matches the file state it was built from.
    """
    public_config = _with_config_workspace_defaults(load_public_config())
    # Saved-config reader: opportunistically sweep derived catalog entries whose
    # provider no longer exists (legacy stock and removals that bypass the apply
    # path). Persist happens only when something was pruned; see
    # _sweep_absent_model_catalog_providers for why draft views must not sweep.
    _sweep_absent_model_catalog_providers(public_config)
    payload = _build_workspace(public_config)
    post_signature = _config_result_cache_signature()
    if post_signature != pre_signature:
        public_config = _with_config_workspace_defaults(load_public_config())
        _sweep_absent_model_catalog_providers(public_config)
        payload = _build_workspace(public_config)
        post_signature = _config_result_cache_signature()
    return payload, post_signature


def get_config_workspace() -> dict[str, Any]:
    """Return the full config workspace payload for the Config route.

    Result-level cached (see the cache section above) with a per-key
    single-flight gate; callers must treat the returned dict as read-only —
    the cache always hands out deep copies.
    """

    key = "model-settings-workspace" if _MODEL_SETTINGS_WORKSPACE.get() else "workspace"
    return _config_result_cache_single_flight(key, _compute_config_workspace_payload)


def prewarm_config_workspace() -> dict[str, Any]:
    """Startup prewarm hook: build the workspace payload once, off the request path.

    Called from the web lifespan prewarm thread so the first user hit on
    ``GET /api/config/workspace`` is a cache hit instead of the multi-second
    slow path. Safe to call concurrently with early requests:
    get_config_workspace single-flights per key, so requests arriving during
    the prewarm build wait and share that result rather than recomputing.
    """

    return get_config_workspace()


def get_agent_model_options_workspace() -> dict[str, Any]:
    """Return the model options needed by Agent configuration aggregation."""

    public_config = _with_config_workspace_defaults(load_public_config())
    return {
        "modelOptions": _decorate_model_options(public_config, None),
    }


def preview_config_workspace(public_config: dict[str, Any] | None, draft_meta: dict | None = None, base_hash: str = "") -> dict[str, Any]:
    """Validate and normalize a draft config without persisting it."""

    old_public = load_public_config()
    submitted = _prepare_submitted_public_config(public_config, old_public)
    return _build_workspace(
        submitted,
        draft_meta=draft_meta,
        base_hash=str(base_hash or public_config_hash(old_public)).strip(),
        message=text_for(
            _resolve_workspace_language(submitted),
            zh="当前修改已刷新，尚未保存到外部 operator config.toml。",
            en="Current changes refreshed and not yet saved to external operator config.toml.",
        ),
    )


def update_intake_mode(intake_mode: str) -> dict[str, Any]:
    """Persist the evolution intake mode and return the refreshed config summary."""

    public_config = _with_config_workspace_defaults(load_public_config())
    evolution_cfg = public_config.setdefault("evolution", {})
    evolution_cfg["intake_mode"] = intake_mode
    _save_public_config_and_invalidate(public_config)
    summary = get_config_summary()
    _record_config_scene_event(
        "persist",
        "config.intake_mode.updated",
        message="Evolution intake mode updated.",
        outcome="succeeded",
        fields={
            "intakeMode": str(intake_mode or "").strip(),
            "configPath": str(CONFIG_PATH),
        },
        lifecycle=True,
    )
    return summary


def update_language(language: str) -> dict[str, Any]:
    """Persist the UI language and return the refreshed config summary."""

    public_config = _with_config_workspace_defaults(load_public_config())
    ui_cfg = public_config.setdefault("ui", {})
    new_language = "en" if str(language or "").strip().lower() == "en" else "zh"
    ui_cfg["language"] = new_language
    # 显式声明语言写入：绕过落盘层的保留语义，否则磁盘旧值会把改动回填掉。
    _save_public_config_and_invalidate(public_config, ui_language_override=new_language)
    summary = get_config_summary()
    _record_config_scene_event(
        "persist",
        "config.language.updated",
        message="UI language updated.",
        outcome="succeeded",
        fields={
            "language": ui_cfg["language"],
            "configPath": str(CONFIG_PATH),
        },
        lifecycle=True,
    )
    return summary


def draft_add_model(
    public_config: dict[str, Any] | None,
    *,
    draft_meta: dict | None = None,
    base_hash: str = "",
    preset_id: str = "",
    model_id: str = "",
    provider: Any = None,
    model: str = "",
    label: str = "",
    details: dict | None = None,
    api_key_env: str = "",
    api_key: str = "",
) -> dict[str, Any]:
    _reject_schema_v2_legacy_model_route(public_config)
    old_public = _with_config_workspace_defaults(load_public_config())
    current = _prepare_submitted_public_config(public_config, old_public)
    current_meta = _normalize_draft_meta(draft_meta)
    validate_llm_public_config(current)
    before_keys = set(current.get("llm", {}).get("model_library", {}).keys()) if isinstance(current.get("llm", {}), dict) else set()
    if str(preset_id or "").strip():
        updated = apply_llm_model_preset(
            current,
            preset_id,
            model_id=model_id,
            provider_id=provider or "",
            model=model,
            label=label,
            details=details,
            api_key_env=api_key_env,
        )
    else:
        updated = add_llm_model(
            current,
            model_id,
            provider or "",
            model,
            label,
            details,
            api_key_env=api_key_env,
        )
    after_library = updated.get("llm", {}).get("model_library", {}) if isinstance(updated.get("llm", {}), dict) else {}
    resolved_model_id = str(model_id or "").strip()
    if not resolved_model_id and isinstance(after_library, dict):
        created = [key for key in after_library.keys() if key not in before_keys]
        if created:
            resolved_model_id = str(created[0])
    if isinstance(after_library, dict):
        resolved_item = after_library.get(resolved_model_id, {})
        if isinstance(resolved_item, dict):
            resolved_env = str(resolved_item.get("api_key_env", "")).strip()
            if api_key and resolved_env:
                current_meta = _with_pending_api_key(current_meta, resolved_env, api_key)
    return _build_workspace(
        updated,
        draft_meta=current_meta,
        base_hash=str(base_hash or public_config_hash(old_public)).strip(),
        message=text_for(
            _resolve_workspace_language(updated),
            zh="模型修改已更新，尚未保存到外部 operator config.toml。",
            en="Model changes updated and not yet saved to external operator config.toml.",
        ),
    )


def draft_update_model(
    public_config: dict[str, Any] | None,
    *,
    draft_meta: dict | None = None,
    base_hash: str = "",
    model_id: str,
    provider: Any = None,
    model: str = "",
    label: str = "",
    details: dict | None = None,
    api_key_env: str = "",
    api_key: str = "",
    clear_api_key: bool = False,
) -> dict[str, Any]:
    _reject_schema_v2_legacy_model_route(public_config)
    old_public = _with_config_workspace_defaults(load_public_config())
    current = _prepare_submitted_public_config(public_config, old_public)
    current_meta = _normalize_draft_meta(draft_meta)
    validate_llm_public_config(current)
    current_library = current.get("llm", {}).get("model_library", {}) if isinstance(current.get("llm", {}), dict) else {}
    old_item = current_library.get(model_id, {}) if isinstance(current_library, dict) else {}
    old_env = str(old_item.get("api_key_env", "")).strip() if isinstance(old_item, dict) else ""
    updated = update_llm_model(
        current,
        model_id,
        provider or "",
        model,
        label,
        details,
        api_key_env,
    )
    updated_library = updated.get("llm", {}).get("model_library", {}) if isinstance(updated.get("llm", {}), dict) else {}
    new_item = updated_library.get(model_id, {}) if isinstance(updated_library, dict) else {}
    new_env = str(new_item.get("api_key_env", "")).strip() if isinstance(new_item, dict) else ""
    current_meta = _with_model_key_env_migration(current_meta, old_env, new_env)
    if clear_api_key:
        current_meta = _with_cleared_api_key(current_meta, new_env)
    elif api_key:
        current_meta = _with_pending_api_key(current_meta, new_env, api_key)
    return _build_workspace(
        updated,
        draft_meta=current_meta,
        base_hash=str(base_hash or public_config_hash(old_public)).strip(),
        message=text_for(
            _resolve_workspace_language(updated),
            zh="模型修改已更新，尚未保存到外部 operator config.toml。",
            en="Model changes updated and not yet saved to external operator config.toml.",
        ),
    )


def draft_delete_model(
    public_config: dict[str, Any] | None,
    *,
    draft_meta: dict | None = None,
    base_hash: str = "",
    model_id: str,
) -> dict[str, Any]:
    _reject_schema_v2_legacy_model_route(public_config)
    old_public = _with_config_workspace_defaults(load_public_config())
    current = _prepare_submitted_public_config(public_config, old_public)
    current_meta = _normalize_draft_meta(draft_meta)
    current_library = current.get("llm", {}).get("model_library", {}) if isinstance(current.get("llm", {}), dict) else {}
    old_item = current_library.get(model_id, {}) if isinstance(current_library, dict) else {}
    old_env = str(old_item.get("api_key_env", "")).strip() if isinstance(old_item, dict) else ""
    _assert_model_deletion_allowed(current, model_id)
    _assert_model_delete_workspace_references_allowed(current, model_id)
    updated = delete_llm_model(current, model_id)
    updated = _mark_model_ref_profiles_unconfigured(updated, model_id)
    current_meta = _with_cleared_api_key(_drop_api_key_state(current_meta, old_env), old_env)
    return _build_workspace(
        updated,
        draft_meta=current_meta,
        base_hash=str(base_hash or public_config_hash(old_public)).strip(),
        message=text_for(
            _resolve_workspace_language(updated),
            zh="模型修改已更新，尚未保存到外部 operator config.toml。",
            en="Model changes updated and not yet saved to external operator config.toml.",
        ),
    )


def run_draft_llm_test(
    public_config: dict[str, Any] | None,
    *,
    draft_meta: dict | None = None,
    model_id: str | None = None,
    profile_id: str | None = None,
    capability: str | None = None,
    credential_guard: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    old_public = _with_config_workspace_defaults(load_public_config())
    submitted = (
        copy.deepcopy(old_public)
        if public_config is None or public_config == {}
        else _prepare_submitted_public_config(public_config, old_public)
    )
    validate_llm_public_config(submitted)
    normalized_model_id = str(model_id or "").strip()
    normalized_profile_id = str(profile_id or "").strip()
    if normalized_model_id:
        llm = submitted.get("llm", {}) if isinstance(submitted, dict) else {}
        if int(llm.get("schema_version") or 2) == 2 and "/" in normalized_model_id:
            target = _v2_model_ref_test_target(submitted, normalized_model_id, draft_meta)
        else:
            options = list_llm_model_options(submitted)
            option = next((item for item in options if str(item.get("model_id") or "").strip() == normalized_model_id), None)
            if option is None:
                raise ValueError(f"unknown LLM model: {normalized_model_id}")
            target = _model_option_test_target(submitted, option, draft_meta)
    elif normalized_profile_id:
        target = _profile_test_target(submitted, normalized_profile_id, draft_meta)
    else:
        raise ValueError("modelId is required")
    if credential_guard is not None:
        credential_guard(target["provider"].provider_id, target["api_key_source"])
    return _run_draft_test_llm_connection(
        submitted,
        model_id=target["model_id"],
        route_id=target["route_id"],
        profile=target["profile"],
        provider=target["provider"],
        api_key=target["api_key"],
        api_key_source=target["api_key_source"],
        draft_meta=_normalize_draft_meta(draft_meta),
        capability=capability,
    )


def draft_check_model_image_input_capabilities(
    public_config: dict[str, Any] | None,
    *,
    draft_meta: dict | None = None,
    base_hash: str = "",
    model_ids: list[str] | None = None,
    credential_guard: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    old_public = _with_config_workspace_defaults(load_public_config())
    current = _prepare_submitted_public_config(public_config, old_public)
    current_meta = _normalize_draft_meta(draft_meta)
    validate_llm_public_config(current)
    requested_ids = {str(item or "").strip() for item in list(model_ids or []) if str(item or "").strip()}
    options = [
        option
        for option in list_llm_model_options(current)
        if not requested_ids or str(option.get("model_id") or "").strip() in requested_ids
    ]
    if requested_ids and len(options) != len(requested_ids):
        found = {str(option.get("model_id") or "").strip() for option in options}
        missing = sorted(requested_ids - found)
        raise ValueError(f"unknown LLM model: {', '.join(missing)}")

    results: list[dict[str, Any]] = []
    cache_persisted_count = 0
    for option in options:
        model_id = str(option.get("model_id") or "").strip()
        try:
            target = _model_option_test_target(current, option, current_meta)
            if credential_guard is not None:
                credential_guard(target["provider"].provider_id, target["api_key_source"])
            result = _run_draft_test_llm_connection(
                current,
                model_id=target["model_id"],
                route_id=target["route_id"],
                profile=target["profile"],
                provider=target["provider"],
                api_key=target["api_key"],
                api_key_source=target["api_key_source"],
                draft_meta=current_meta,
                capability="image_input",
            )
        except Exception as exc:
            result = {
                "ok": False,
                "message": public_config_module.redact_llm_probe_error(str(exc)),
                "capability": "image_input",
                "capability_status": "unknown",
                "supports_image_input": None,
                "capability_reason": type(exc).__name__,
                "error": public_config_module.redact_llm_probe_error(str(exc)),
            }
            _record_config_scene_event(
                "llm_capability_batch",
                "config.llm_capability_batch.item_failed",
                message="Model image input capability check failed before result persistence.",
                level="warning",
                outcome="failed",
                fields={
                    "modelId": model_id,
                    "model": str(option.get("model") or "").strip(),
                    "providerKind": str(option.get("provider_kind") or "").strip(),
                    "reason": type(exc).__name__,
                },
                lifecycle=True,
            )
        details = _image_input_capability_result_details(result)
        try:
            record_model_image_input_capability(model_id, details)
            cache_persisted_count += 1
        except Exception as exc:
            _record_config_scene_event(
                "llm_capability_batch",
                "config.llm_capability_batch.cache_persist_failed",
                message="Model image input capability result could not be persisted to the runtime cache.",
                level="warning",
                outcome="failed",
                fields={
                    "modelId": model_id,
                    "reason": type(exc).__name__,
                },
                lifecycle=True,
            )
        _apply_image_input_capability_details_to_runtime_view(current, model_id, details)
        results.append(
            {
                "modelId": model_id,
                "label": str(option.get("label") or "").strip(),
                "model": str(option.get("model") or "").strip(),
                "providerKind": str(option.get("provider_kind") or "").strip(),
                "ok": bool(result.get("ok")),
                "capability": "image_input",
                "capabilityStatus": str(details.get("capability_status") or "").strip() or "unknown",
                "supportsImageInput": details.get("supports_image_input"),
                "reason": str(result.get("capability_reason") or "").strip(),
                "message": str(result.get("message") or "").strip(),
            }
        )

    supported_count = sum(1 for item in results if item.get("supportsImageInput") is True)
    unsupported_count = sum(1 for item in results if item.get("supportsImageInput") is False)
    unknown_count = len(results) - supported_count - unsupported_count
    _record_config_scene_event(
        "llm_capability_batch",
        "config.llm_capability_batch.completed",
        message="Model image input capability batch check completed.",
        level="info" if unknown_count == 0 else "warning",
        outcome="succeeded" if unknown_count == 0 else "partial",
        fields={
            "modelCount": len(results),
            "supportedCount": supported_count,
            "unsupportedCount": unsupported_count,
            "unknownCount": unknown_count,
            "runtimeCachePersistedCount": cache_persisted_count,
        },
        lifecycle=True,
    )
    workspace = _build_workspace(
        current,
        draft_meta=current_meta,
        base_hash=str(base_hash or public_config_hash(old_public)).strip(),
        message=text_for(
            _resolve_workspace_language(current),
            zh=f"已完成 {len(results)} 个模型的图像输入能力检测，结果已写入运行态能力缓存，不会写入外部 operator config.toml。",
            en=f"Checked image input capability for {len(results)} models. Results were stored in the runtime capability cache, not the external operator config.toml.",
        ),
    )
    workspace["capabilityResults"] = results
    return workspace


def _normalize_discovered_models(data: Any) -> list[dict[str, Any]]:
    raw_models: list[Any]
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        raw_models = data["data"]
    elif isinstance(data, list):
        raw_models = data
    elif isinstance(data, dict) and data.get("id"):
        raw_models = [data]
    else:
        raw_models = []

    models: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_models:
        if not isinstance(raw, dict):
            continue
        model_id = str(raw.get("id") or raw.get("model") or raw.get("name") or "").strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        context_window = raw.get("contextWindow") or raw.get("context_window") or raw.get("max_model_len") or raw.get("context_length") or raw.get("max_tokens")
        item: dict[str, Any] = {
            "id": model_id,
            "label": str(raw.get("name") or raw.get("label") or model_id),
        }
        if isinstance(context_window, int) and context_window > 0:
            item["contextWindow"] = context_window
        models.append(item)
    return models


def _model_discovery_urls(api_base: str) -> list[str]:
    normalized_base = str(api_base or "").strip().rstrip("/")
    if not normalized_base:
        return []
    parsed = urlparse(normalized_base)
    path_parts = [part for part in parsed.path.split("/") if part]
    if path_parts and path_parts[-1] == "models":
        return [normalized_base]
    endpoints = ("models",) if path_parts and path_parts[-1] == "v1" else _MODEL_DISCOVERY_ENDPOINTS
    urls: list[str] = []
    seen: set[str] = set()
    for endpoint in endpoints:
        candidate = urljoin(normalized_base + "/", endpoint)
        if candidate not in seen:
            seen.add(candidate)
            urls.append(candidate)
    return urls


def _discovery_key_source_label(*, explicit_api_key: str, api_key_env: str, draft_meta: dict[str, object]) -> tuple[str, str]:
    if str(explicit_api_key or "").strip():
        return str(explicit_api_key or "").strip(), "手动输入"
    env_name = validate_llm_api_key_env(api_key_env, required=False, context="api_key_env")
    if env_name:
        pending = draft_meta.get("pending_api_keys", {})
        token = pending.get(env_name) if isinstance(pending, dict) else None
        pending_secret = _resolve_pending_api_key(env_name, token)
        if pending_secret:
            return pending_secret, f"草稿环境变量 {env_name}"
        env_secret = str(_read_env_var(env_name) or "").strip()
        if env_secret:
            return env_secret, f"系统环境变量 {env_name}"
        return "", f"未找到环境变量 {env_name}"
    return "", "未提供密钥"


def _model_library_api_key_env(public_config: dict[str, Any], model_id: str) -> str:
    model_id = str(model_id or "").strip()
    if not model_id:
        return ""
    llm_cfg = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    model_library = llm_cfg.get("model_library", {}) if isinstance(llm_cfg, dict) else {}
    item = model_library.get(model_id, {}) if isinstance(model_library, dict) else {}
    if not isinstance(item, dict):
        return ""
    return str(item.get("api_key_env") or "").strip()


def _optional_unconfigured_profile_ids(public_config: dict[str, Any]) -> list[str]:
    llm = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    profiles = llm.get("profiles", {}) if isinstance(llm, dict) else {}
    if not isinstance(profiles, dict):
        return []
    profile_ids: list[str] = []
    for profile_id, profile in sorted(profiles.items()):
        if str(profile_id or "").strip() == "primary" or not isinstance(profile, dict):
            continue
        if str(profile.get("model_ref") or "").strip() == UNCONFIGURED_MODEL_REF:
            profile_ids.append(str(profile_id or "").strip())
    return [item for item in profile_ids if item]


def _public_profile(public_config: dict[str, Any], profile_id: str) -> dict[str, Any] | None:
    llm = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    profiles = llm.get("profiles", {}) if isinstance(llm, dict) else {}
    profile = profiles.get(str(profile_id or "").strip()) if isinstance(profiles, dict) else None
    return profile if isinstance(profile, dict) else None


def _git_config(public_config: dict[str, Any]) -> dict[str, Any]:
    git_config = public_config.get("git", {}) if isinstance(public_config, dict) else {}
    return git_config if isinstance(git_config, dict) else {}


def _git_commit_model_ref(public_config: dict[str, Any]) -> str:
    return str(_git_config(public_config).get("commit_message_model_ref") or "").strip()


def _set_git_commit_model_ref(public_config: dict[str, Any], model_ref: str) -> None:
    git_config = public_config.setdefault("git", {})
    if not isinstance(git_config, dict):
        git_config = {}
        public_config["git"] = git_config
    git_config["commit_message_model_ref"] = str(model_ref or "").strip()


def _assert_model_deletion_allowed(public_config: dict[str, Any], model_id: str) -> None:
    normalized_model_id = str(model_id or "").strip()
    if not normalized_model_id:
        return
    primary_profile = _public_profile(public_config, "primary")
    if str((primary_profile or {}).get("model_ref") or "").strip() == normalized_model_id:
        _record_config_scene_event(
            "validate",
            "config.llm_model.delete_rejected",
            message="LLM model deletion rejected because primary profile still references it.",
            level="warning",
            outcome="rejected",
            fields={"modelId": normalized_model_id, "reason": "primary_profile_ref"},
            lifecycle=True,
        )
        raise ValueError("Cannot delete the model used by the primary LLM profile. Rebind primary before deleting this model.")
    git_model_id = str(_git_config(public_config).get("commit_message_model_ref") or "").strip()
    if git_model_id == normalized_model_id:
        _record_config_scene_event(
            "validate",
            "config.llm_model.delete_rejected",
            message="LLM model deletion rejected because Git commit messages still reference it.",
            level="warning",
            outcome="rejected",
            fields={"modelId": normalized_model_id, "reason": "git_commit_model_ref"},
            lifecycle=True,
        )
        raise ValueError("Cannot delete the model used for Git commit messages. Rebind the Git commit model before deleting this model.")


def _assert_model_delete_workspace_references_allowed(public_config: dict[str, Any], model_id: str) -> None:
    normalized_model_id = str(model_id or "").strip()
    if not normalized_model_id:
        return
    try:
        assert_model_delete_safe(
            normalized_model_id,
            public_config=public_config,
            include_public_config=False,
        )
    except ModelReferenceConflictError as exc:
        _record_config_scene_event(
            "validate",
            "config.model_delete.blocked",
            message="LLM model deletion blocked by live workspace references.",
            level="warning",
            outcome="rejected",
            fields={
                "modelId": normalized_model_id,
                "liveReferenceCount": exc.impact.get("liveReferenceCount", 0),
                "historicalReferenceCount": exc.impact.get("historicalReferenceCount", 0),
                "liveReferences": exc.impact.get("liveReferences", [])[:20],
            },
            lifecycle=True,
        )
        raise


def _reject_schema_v2_legacy_model_route(public_config: dict[str, Any] | None) -> None:
    submitted = public_config if isinstance(public_config, dict) else {}
    llm = submitted.get("llm", {}) if isinstance(submitted, dict) else {}
    if isinstance(llm, dict) and int(llm.get("schema_version") or 2) == 2:
        raise ValueError(SCHEMA_V2_LEGACY_MODEL_WRITE_ERROR)


def _validate_git_commit_settings(public_config: dict[str, Any]) -> None:
    git_config = _git_config(public_config)
    prompt = git_config.get("commit_message_prompt")
    if prompt is not None:
        try:
            validate_git_commit_message_prompt(str(prompt))
        except ValueError as exc:
            _record_config_scene_event(
                "validate",
                "config.git_commit_prompt.rejected",
                message="Git commit message prompt validation rejected the config draft.",
                level="warning",
                outcome="rejected",
                fields={"reason": "missing_required_placeholder", "error": str(exc)},
                lifecycle=True,
            )
            raise
    model_id = str(git_config.get("commit_message_model_ref") or "").strip()
    if not model_id:
        return
    if not _model_library_has_model_ref(public_config, model_id):
        _record_config_scene_event(
            "validate",
            "config.git_commit_model_ref.rejected",
            message="Git commit message model reference is not in the LLM model library.",
            level="warning",
            outcome="rejected",
            fields={"modelId": model_id, "reason": "unknown_model"},
            lifecycle=True,
        )
        raise ValueError(f"unknown Git commit message model: {model_id}")


def _mark_model_ref_profiles_unconfigured(public_config: dict[str, Any], model_id: str) -> dict[str, Any]:
    normalized_model_id = str(model_id or "").strip()
    if not normalized_model_id:
        return public_config
    llm = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    profiles = llm.get("profiles", {}) if isinstance(llm, dict) else {}
    if not isinstance(profiles, dict):
        return public_config
    for profile in profiles.values():
        if not isinstance(profile, dict):
            continue
        if str(profile.get("model_ref") or "").strip() != normalized_model_id:
            continue
        profile["model_ref"] = UNCONFIGURED_MODEL_REF
        profile["overrides"] = dict(profile.get("overrides") or {})
    return public_config


def _http_status_hint(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        status_code = error.response.status_code
        if status_code == 401:
            return "认证失败（HTTP 401），请检查 API Key 是否正确、是否属于这个中转服务。"
        if status_code == 403:
            return "无权限（HTTP 403），请检查 API Key 权限或服务商访问限制。"
        if status_code == 404:
            return "接口不存在（HTTP 404），请检查服务地址是否填到了正确的 API 根路径。"
        return f"HTTP {status_code}"
    return str(error)


def _model_discovery_cache_key(api_base: str, *, api_key: str, api_key_source: str) -> str:
    normalized_base = str(api_base or "").strip().rstrip("/")
    source = str(api_key_source or "").strip()
    key_digest = hashlib.sha256(str(api_key or "").encode("utf-8")).hexdigest()[:16] if api_key else "no-key"
    return "|".join((normalized_base, source, key_digest))


def _model_discovery_safe_url(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    if not parsed.scheme or not parsed.netloc:
        return str(url or "").strip()
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path or ''}"


def _record_model_discovery_event(
    event_code: str,
    *,
    outcome: str,
    api_base: str,
    attempted: list[dict[str, Any]],
    elapsed_ms: int,
    cache_hit: bool = False,
    model_count: int = 0,
    error_type: str = "",
    error_hint: str = "",
) -> None:
    try:
        record_runtime_scene_event(
            "config",
            "model_discovery",
            event_code,
            level="warning" if outcome == "failed" else "info",
            outcome=outcome,
            message="Config model discovery completed.",
            fields={
                "apiBase": _model_discovery_safe_url(api_base),
                "attempted": attempted[:4],
                "attemptCount": len(attempted),
                "elapsedMs": elapsed_ms,
                "cacheHit": cache_hit,
                "modelCount": model_count,
                "errorType": error_type,
                "errorHint": trim_lines(error_hint, max_lines=2),
            },
        )
    except Exception:
        return


def _get_cached_model_discovery_failure(cache_key: str) -> tuple[str, list[dict[str, Any]]] | None:
    now = time.monotonic()
    with _MODEL_DISCOVERY_CACHE_LOCK:
        cached = _MODEL_DISCOVERY_NEGATIVE_CACHE.get(cache_key)
        if cached is None:
            return None
        expires_at, message, attempted = cached
        if expires_at > now:
            return message, copy.deepcopy(attempted)
        _MODEL_DISCOVERY_NEGATIVE_CACHE.pop(cache_key, None)
    return None


def _set_cached_model_discovery_failure(cache_key: str, message: str, attempted: list[dict[str, Any]]) -> None:
    with _MODEL_DISCOVERY_CACHE_LOCK:
        _MODEL_DISCOVERY_NEGATIVE_CACHE[cache_key] = (
            time.monotonic() + _MODEL_DISCOVERY_NEGATIVE_CACHE_TTL_SECONDS,
            message,
            copy.deepcopy(attempted),
        )


def _clear_cached_model_discovery_failure(cache_key: str) -> None:
    with _MODEL_DISCOVERY_CACHE_LOCK:
        _MODEL_DISCOVERY_NEGATIVE_CACHE.pop(cache_key, None)


def _discover_model_url(
    url: str,
    *,
    headers: dict[str, str],
    timeout: float,
) -> tuple[str, int | None, int, list[dict[str, Any]], Exception | None]:
    started_at = time.monotonic()
    try:
        with httpx.Client(timeout=timeout, headers=headers) as client:
            response = client.get(url)
            response.raise_for_status()
            return (
                url,
                response.status_code,
                int((time.monotonic() - started_at) * 1000),
                _normalize_discovered_models(response.json()),
                None,
            )
    except Exception as exc:
        status_code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        return url, status_code, int((time.monotonic() - started_at) * 1000), [], exc


def _discover_openai_compatible_model_list(
    api_base: str,
    *,
    api_key: str = "",
    timeout: float = _MODEL_DISCOVERY_DEFAULT_TIMEOUT_SECONDS,
    api_key_source: str = "",
) -> list[dict[str, Any]]:
    started_at = time.monotonic()
    effective_timeout = max(
        0.5,
        min(float(timeout or _MODEL_DISCOVERY_DEFAULT_TIMEOUT_SECONDS), _MODEL_DISCOVERY_DEFAULT_TIMEOUT_SECONDS),
    )
    cache_key = _model_discovery_cache_key(api_base, api_key=api_key, api_key_source=api_key_source)
    cached_failure = _get_cached_model_discovery_failure(cache_key)
    if cached_failure is not None:
        message, attempted = cached_failure
        _record_model_discovery_event(
            "config.model_discovery.cached_failure",
            outcome="failed",
            api_base=api_base,
            attempted=attempted,
            elapsed_ms=int((time.monotonic() - started_at) * 1000),
            cache_hit=True,
            error_type="cached_failure",
            error_hint=message,
        )
        raise ValueError(message)

    last_error: Exception | None = None
    attempted_urls = _model_discovery_urls(api_base)
    attempted: list[dict[str, Any]] = []
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    if attempted_urls:
        executor = ThreadPoolExecutor(max_workers=min(len(attempted_urls), 3), thread_name_prefix="model-discovery")
        try:
            futures = {
                executor.submit(
                    _discover_model_url,
                    url,
                    headers=headers,
                    timeout=effective_timeout,
                ): url
                for url in attempted_urls
            }
            pending = set(futures)
            while pending:
                done, pending = wait(pending, timeout=effective_timeout, return_when=FIRST_COMPLETED)
                if not done:
                    for pending_future in pending:
                        pending_future.cancel()
                    break
                for future in done:
                    url, status_code, elapsed_ms, models, exc = future.result()
                    if exc is None and models:
                        attempted.append({
                            "url": _model_discovery_safe_url(url),
                            "statusCode": status_code,
                            "elapsedMs": elapsed_ms,
                            "outcome": "succeeded",
                        })
                        for pending_future in pending:
                            pending_future.cancel()
                            attempted.append({
                                "url": _model_discovery_safe_url(futures[pending_future]),
                                "statusCode": None,
                                "elapsedMs": int((time.monotonic() - started_at) * 1000),
                                "outcome": "cancelled",
                                "errorType": "ShortCircuited",
                            })
                        _clear_cached_model_discovery_failure(cache_key)
                        _record_model_discovery_event(
                            "config.model_discovery.succeeded",
                            outcome="succeeded",
                            api_base=api_base,
                            attempted=attempted,
                            elapsed_ms=int((time.monotonic() - started_at) * 1000),
                            model_count=len(models),
                        )
                        return models
                    if exc is None:
                        attempted.append({
                            "url": _model_discovery_safe_url(url),
                            "statusCode": status_code,
                            "elapsedMs": elapsed_ms,
                            "outcome": "empty",
                        })
                    else:
                        last_error = exc
                        attempted.append({
                            "url": _model_discovery_safe_url(url),
                            "statusCode": status_code,
                            "elapsedMs": elapsed_ms,
                            "outcome": "failed",
                            "errorType": type(exc).__name__,
                        })
            for future in pending:
                url = futures[future]
                attempted.append({
                    "url": _model_discovery_safe_url(url),
                    "statusCode": None,
                    "elapsedMs": int(effective_timeout * 1000),
                    "outcome": "cancelled",
                    "errorType": "Timeout",
                })
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
    if last_error is not None:
        attempted_text = ", ".join(attempted_urls) if attempted_urls else "(无)"
        key_source = api_key_source or ("已提供密钥" if api_key else "未提供密钥")
        message = f"{_http_status_hint(last_error)} 已尝试：{attempted_text}。密钥来源：{key_source}。"
        _set_cached_model_discovery_failure(cache_key, message, attempted)
        _record_model_discovery_event(
            "config.model_discovery.failed",
            outcome="failed",
            api_base=api_base,
            attempted=attempted,
            elapsed_ms=int((time.monotonic() - started_at) * 1000),
            error_type=type(last_error).__name__,
            error_hint=message,
        )
        raise ValueError(message) from last_error
    message = "模型发现没有返回可用模型。"
    _set_cached_model_discovery_failure(cache_key, message, attempted)
    _record_model_discovery_event(
        "config.model_discovery.failed",
        outcome="failed",
        api_base=api_base,
        attempted=attempted,
        elapsed_ms=int((time.monotonic() - started_at) * 1000),
        error_type="empty_response",
        error_hint=message,
    )
    raise ValueError(message)


def discover_config_models(
    public_config: dict[str, Any] | None,
    *,
    provider_id: str = "",
    draft_meta: dict | None = None,
    provider: dict[str, Any] | None = None,
    model_id: str = "",
    api_key_env: str = "",
    api_key: str = "",
) -> dict[str, Any]:
    submitted = public_config if isinstance(public_config, dict) else {}
    llm = submitted.get("llm", {}) if isinstance(submitted, dict) else {}
    if isinstance(llm, dict) and int(llm.get("schema_version") or 2) == 2:
        canonical_provider_id = str(provider_id or "").strip()
        if not canonical_provider_id:
            raise ValueError(
                "provider_id is required for schema v2 provider-scoped discovery; "
                "upgrade persisted schema v1 configuration first"
            )
        result = discover_provider_models(
            submitted,
            canonical_provider_id,
            credential_override=str(api_key or ""),
        )
        models = [
            {
                "id": model.upstream_id,
                "label": model.label,
                "capabilities": copy.deepcopy(model.capabilities),
                "limits": copy.deepcopy(model.limits),
                "metadataSource": model.metadata_source,
                **(
                    {"contextWindow": int(model.limits["context_window"])}
                    if isinstance(model.limits, dict)
                    and int(model.limits.get("context_window") or 0) > 0
                    else {}
                ),
            }
            for model in result.models
        ]
        applied_config, written_paths = apply_discovered_context_windows(
            submitted,
            models,
            overwrite_existing=False,
        )
        return {
            "providerId": result.provider_id,
            "adapterId": result.adapter_id,
            "attemptedEndpoints": list(result.attempted_endpoints),
            "discoveredAt": result.discovered_at,
            "models": models,
            "appliedPublicConfig": applied_config if written_paths else None,
            "writtenContextWindowPaths": written_paths,
        }

    old_public = _with_config_workspace_defaults(load_public_config())
    current = _prepare_submitted_public_config(public_config, old_public)
    current_meta = _normalize_draft_meta(draft_meta)
    validate_llm_public_config(current)
    provider_input = copy.deepcopy(provider or {})
    validate_llm_provider_target(provider_input, context="llm.model_discovery", resolve_dns=True)
    model_key_env = (
        str(api_key_env or "").strip()
        or _model_library_api_key_env(current, model_id)
    )
    provider_key_env = str(provider_input.get("api_key_env", "") or "").strip()
    discovery_key_env = model_key_env or provider_key_env
    resolved_api_key, api_key_source = _discovery_key_source_label(
        explicit_api_key=api_key,
        api_key_env=discovery_key_env,
        draft_meta=current_meta,
    )
    models = _normalize_discovered_models(_discover_openai_compatible_model_list(
        str(provider_input.get("base_url", "") or "").strip(),
        api_key=resolved_api_key,
        timeout=_MODEL_DISCOVERY_DEFAULT_TIMEOUT_SECONDS,
        api_key_source=api_key_source,
    ))
    # Force-write discovered windows into matching draft model_library / provider
    # entries when the operator left them empty (never invent; never overwrite hand edits).
    applied_config, written_paths = apply_discovered_context_windows(
        current,
        models,
        overwrite_existing=False,
    )
    return {
        "models": models,
        "providerKind": str(provider_input.get("kind", "") or "").strip(),
        "baseUrl": str(provider_input.get("base_url", "") or "").strip(),
        "apiKeySource": api_key_source,
        "appliedPublicConfig": applied_config if written_paths else None,
        "writtenContextWindowPaths": written_paths,
    }


def _run_schtasks(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        **no_window_subprocess_kwargs(),
    )


def _assert_schtasks_success(result: subprocess.CompletedProcess[str], action: str) -> None:
    if result.returncode == 0:
        return
    detail = (result.stderr or result.stdout or "").strip()
    raise ValueError(f"无法打开系统环境变量窗口：{action} 失败{f'：{detail}' if detail else ''}")


def _find_environment_variables_window() -> int | None:
    user32 = ctypes.windll.user32
    handles: list[int] = []

    enum_windows_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    @enum_windows_proc
    def callback(hwnd: int, lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value.strip()
        if any(part in title for part in _ENVIRONMENT_WINDOW_TITLE_PARTS):
            handles.append(int(hwnd))
            return False
        return True

    user32.EnumWindows(callback, 0)
    return handles[0] if handles else None


def _focus_window(hwnd: int) -> bool:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    foreground_hwnd = user32.GetForegroundWindow()
    current_thread = kernel32.GetCurrentThreadId()
    target_thread = user32.GetWindowThreadProcessId(hwnd, None)
    foreground_thread = user32.GetWindowThreadProcessId(foreground_hwnd, None) if foreground_hwnd else 0
    attached_threads = [thread_id for thread_id in {target_thread, foreground_thread} if thread_id and thread_id != current_thread]
    for thread_id in attached_threads:
        user32.AttachThreadInput(current_thread, thread_id, True)
    user32.ShowWindow(hwnd, _SW_RESTORE)
    user32.ShowWindow(hwnd, _SW_SHOW)
    focused = False
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetActiveWindow(hwnd)
        user32.SetFocus(hwnd)
        user32.SwitchToThisWindow(hwnd, True)
        focused = bool(user32.GetForegroundWindow() == hwnd)
    except Exception:
        focused = False
    try:
        focused = bool(user32.SetForegroundWindow(hwnd)) or focused
        if not focused:
            user32.SetWindowPos(hwnd, _HWND_TOPMOST, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_SHOWWINDOW)
            user32.SetWindowPos(hwnd, _HWND_NOTOPMOST, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_SHOWWINDOW)
        return focused or bool(user32.GetForegroundWindow() == hwnd)
    finally:
        for thread_id in attached_threads:
            user32.AttachThreadInput(current_thread, thread_id, False)


def _focus_environment_variables_window(timeout_seconds: float = 4.0) -> bool:
    if os.name != "nt":
        return False
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        hwnd = _find_environment_variables_window()
        if hwnd is not None:
            return _focus_window(hwnd)
        time.sleep(0.2)
    return False


def open_system_environment_settings() -> dict[str, object]:
    """Open the OS environment variable editor without reading environment values."""
    if os.name != "nt":
        raise ValueError("系统环境变量窗口目前只支持 Windows。")
    focused = False
    cleanup_error: str | None = None
    try:
        _run_schtasks(["schtasks.exe", "/Delete", "/TN", _OPEN_ENVIRONMENT_TASK_NAME, "/F"])
        create_result = _run_schtasks(
            [
                "schtasks.exe",
                "/Create",
                "/TN",
                _OPEN_ENVIRONMENT_TASK_NAME,
                "/SC",
                "ONCE",
                "/ST",
                "23:59",
                "/TR",
                "rundll32.exe sysdm.cpl,EditEnvironmentVariables",
                "/F",
                "/IT",
            ]
        )
        _assert_schtasks_success(create_result, "创建交互启动任务")
        run_result = _run_schtasks(["schtasks.exe", "/Run", "/TN", _OPEN_ENVIRONMENT_TASK_NAME])
        _assert_schtasks_success(run_result, "运行交互启动任务")
        focused = _focus_environment_variables_window()
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"无法打开系统环境变量窗口：{exc}") from exc
    finally:
        try:
            cleanup_result = _run_schtasks(["schtasks.exe", "/Delete", "/TN", _OPEN_ENVIRONMENT_TASK_NAME, "/F"])
            if cleanup_result.returncode != 0:
                cleanup_error_detail = (cleanup_result.stderr or cleanup_result.stdout or "").strip()
                cleanup_error = cleanup_error_detail or f"returncode={cleanup_result.returncode}"
        except Exception as exc:
            cleanup_error = f"{type(exc).__name__}: {exc}"
    return {
        "opened": True,
        "focused": focused,
        "method": "interactive-scheduled-task",
        "cleanup_ok": cleanup_error is None,
        "cleanup_error": cleanup_error,
    }


def _operator_owned_model_refs(public_config: dict[str, Any]) -> list[str]:
    values: list[Any] = []
    llm = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    profiles = llm.get("profiles", {}) if isinstance(llm, dict) else {}
    if isinstance(profiles, dict):
        values.extend(
            profile.get("model_ref")
            for profile in profiles.values()
            if isinstance(profile, dict)
        )
    tools = public_config.get("tools", {}) if isinstance(public_config, dict) else {}
    image2 = tools.get("image2", {}) if isinstance(tools, dict) else {}
    if isinstance(image2, dict):
        values.append(image2.get("default_model_ref"))
    git = public_config.get("git", {}) if isinstance(public_config, dict) else {}
    if isinstance(git, dict):
        values.append(git.get("commit_message_model_ref"))

    aliases = llm.get("model_aliases", {}) if isinstance(llm, dict) else {}
    aliases = aliases if isinstance(aliases, dict) else {}
    alias_resolver = LLMConfig.model_construct(model_aliases=aliases)
    refs: set[str] = set()
    for raw in values:
        requested = str(raw or "").strip()
        try:
            canonical = alias_resolver.resolve_model_ref(requested)
            provider_id, model_key = split_model_ref(canonical)
            refs.add(make_model_ref(provider_id, model_key))
        except ValueError:
            continue
    return sorted(refs)


def materialize_observed_binding_pins(
    public_config: dict[str, Any],
) -> dict[str, Any]:
    materialized = copy.deepcopy(public_config)
    llm = materialized.get("llm", {}) if isinstance(materialized, dict) else {}
    if not isinstance(llm, dict) or int(llm.get("schema_version") or 2) != 2:
        return materialized
    providers = llm.get("providers", {})
    if not isinstance(providers, dict):
        return materialized
    unresolved_refs: list[str] = []
    for model_ref in _operator_owned_model_refs(materialized):
        provider_id, model_key = split_model_ref(model_ref)
        provider = providers.get(provider_id)
        pinned = provider.get("models", {}) if isinstance(provider, dict) else {}
        if isinstance(provider, dict) and not (
            isinstance(pinned, dict) and model_key in pinned
        ):
            unresolved_refs.append(model_ref)
    try:
        catalog = load_model_catalog_state()
    except ValueError:
        catalog = {}
    catalog_providers = catalog.get("providers", {}) if isinstance(catalog, dict) else {}

    # Force-write discovery limits into already-pinned models when operator left window empty.
    discovered_for_write: list[dict[str, Any]] = []
    if isinstance(catalog_providers, dict):
        for provider_id, catalog_provider in catalog_providers.items():
            if not isinstance(catalog_provider, dict):
                continue
            catalog_models = catalog_provider.get("models", {})
            if not isinstance(catalog_models, dict):
                continue
            for model_key, observed in catalog_models.items():
                if not isinstance(observed, dict):
                    continue
                discovered_for_write.append(
                    {
                        "id": str(observed.get("upstreamId") or model_key or "").strip(),
                        "upstream_id": str(observed.get("upstreamId") or "").strip(),
                        "limits": copy.deepcopy(observed.get("limits") or {}),
                    }
                )
    if discovered_for_write:
        materialized, _written = apply_discovered_context_windows(
            materialized,
            discovered_for_write,
            overwrite_existing=False,
        )
        llm = materialized.get("llm", {}) if isinstance(materialized, dict) else {}
        providers = llm.get("providers", {}) if isinstance(llm, dict) else {}

    if not unresolved_refs:
        return materialized
    for model_ref in unresolved_refs:
        provider_id, model_key = split_model_ref(model_ref)
        provider = providers.get(provider_id)
        if not isinstance(provider, dict):
            continue
        pinned = provider.get("models", {})
        if isinstance(pinned, dict) and model_key in pinned:
            continue
        catalog_provider = (
            catalog_providers.get(provider_id, {})
            if isinstance(catalog_providers, dict)
            else {}
        )
        catalog_models = (
            catalog_provider.get("models", {})
            if isinstance(catalog_provider, dict)
            else {}
        )
        observed = (
            catalog_models.get(model_key, {})
            if isinstance(catalog_models, dict)
            else {}
        )
        if not isinstance(observed, dict) or observed.get("availability") != "observed":
            continue
        upstream_id = str(observed.get("upstreamId") or "").strip()
        if not upstream_id:
            continue
        # Discovery-written limits become pinned config only when operator has not set one.
        pin_overrides: dict[str, Any] = {}
        observed_limits = observed.get("limits") if isinstance(observed.get("limits"), dict) else {}
        discovered_window = 0
        for key in ("context_window", "contextWindow", "max_model_len", "context_length"):
            try:
                candidate = int(observed_limits.get(key) or 0)
            except Exception:
                candidate = 0
            if candidate > 0:
                discovered_window = candidate
                break
        if discovered_window > 0:
            pin_overrides["context_window"] = discovered_window
        materialized = pin_llm_model(
            materialized,
            provider_id,
            upstream_id=upstream_id,
            model_key=model_key,
            label=str(observed.get("label") or upstream_id),
            overrides=pin_overrides or None,
        )
        llm = materialized.get("llm", {})
        providers = llm.get("providers", {}) if isinstance(llm, dict) else {}
    return materialized


def _pinned_provider_model_refs(public_config: dict[str, Any]) -> set[str]:
    refs: set[str] = set()
    llm = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    providers = llm.get("providers", {}) if isinstance(llm, dict) else {}
    if not isinstance(providers, dict):
        return refs
    for provider_id, provider in providers.items():
        models = provider.get("models", {}) if isinstance(provider, dict) else {}
        if not isinstance(models, dict):
            continue
        for model_key in models:
            try:
                refs.add(make_model_ref(str(provider_id), str(model_key)))
            except ValueError:
                continue
    return refs


def _stored_ui_language(public_config: dict[str, Any] | None) -> str | None:
    """Return the operator's persisted ui.language, or None when it has none."""

    ui = public_config.get("ui") if isinstance(public_config, dict) else None
    if not isinstance(ui, dict):
        return None
    value = str(ui.get("language") or "").strip()
    return value or None


def _preserve_stored_ui_language_on_apply(merged: dict[str, Any], stored_language: str | None) -> None:
    """ui.language anti-drift guard for whole-config apply persistence.

    Whole-config apply paths (apply_config_workspace) persist a client-submitted
    public config, so a stale or cross-page payload can silently rewrite
    ui.language and flip the whole product UI. ui.language's only legitimate
    writer is update_language (PUT /api/config/language). When the stored
    operator config already carries ui.language, force the persisted value back
    to it (fail-open: the apply itself never fails on this) and record a scene
    event whenever a submitted value was suppressed, closing the forensics gap.
    A stored config without ui.language passes the submitted value through.

    Double insurance: the persistence layer now applies the same preserve
    policy inside save_public_config for every whole-config writer; this
    apply-layer guard stays for its drift event/forensics, and its backfill is
    idempotent with the save-layer backstop.
    """

    if not stored_language:
        return
    ui_cfg = merged.get("ui")
    if not isinstance(ui_cfg, dict):
        ui_cfg = {}
        merged["ui"] = ui_cfg
    submitted_language = str(ui_cfg.get("language") or "").strip() or None
    if submitted_language != stored_language:
        _record_config_scene_event(
            "persist",
            "config.language.apply_drift_suppressed",
            message="Whole-config apply tried to rewrite ui.language; the stored value was kept.",
            outcome="suppressed",
            fields={
                "submittedLanguage": submitted_language or "",
                "storedLanguage": stored_language,
                "configPath": str(CONFIG_PATH),
            },
            lifecycle=True,
        )
    ui_cfg["language"] = stored_language


def apply_config_workspace(
    public_config: dict[str, Any] | None,
    *,
    base_config: dict[str, Any] | None = None,
    draft_meta: dict | None = None,
    base_hash: str = "",
    model_config_only: bool = False,
) -> dict[str, Any]:
    # Read baseline -> merge -> validate -> persist holds the shared config
    # edit lock end to end (ISS-033): without it two concurrent applies read
    # the same on-disk baseline and the last writer clobbered the other's
    # changes. The inner save_public_config re-enters this same lock, and
    # load_public_config's bootstrap re-enters it too; other threads/processes
    # still serialize on the config-edit.lock sidecar and fail closed with a
    # readable RuntimeError once the bounded wait is exhausted.
    with _config_edit_lock(resolve_config_path()):
        old_public = load_public_config()
        current_public = _with_config_workspace_defaults(old_public)
        submitted = _prepare_submitted_public_config(public_config, old_public)
        submitted_base = _normalize_apply_base_config(base_config, old_public)
        lang = _resolve_workspace_language(submitted)
        submitted_base = _resolve_apply_base_config(
            base_hash=base_hash,
            submitted_base=submitted_base,
            old_public=old_public,
            current_public=current_public,
            lang=lang,
        )
        merged, changed_paths, _ = _merge_submitted_config_changes(
            base_config=submitted_base,
            submitted=submitted,
            old_public=current_public,
            lang=lang,
        )
        base_for_summary = submitted_base or current_public
        removed_model_ids = _removed_model_ids_from_paths(changed_paths, base_for_summary, submitted)
        for removed_model_id in removed_model_ids:
            _assert_model_delete_workspace_references_allowed(merged, removed_model_id)
        pinned_before = _pinned_provider_model_refs(merged)
        merged = materialize_observed_binding_pins(merged)
        observed_pins = sorted(_pinned_provider_model_refs(merged) - pinned_before)
        validate_llm_public_config(merged)
        _validate_git_commit_settings(merged)
        optional_unconfigured_profile_ids = _optional_unconfigured_profile_ids(merged)
        if optional_unconfigured_profile_ids:
            _record_config_scene_event(
                "validate",
                "config.llm_profiles.optional_missing_allowed",
                message="Optional LLM profiles are intentionally unconfigured.",
                outcome="allowed",
                fields={
                    "profileCount": len(optional_unconfigured_profile_ids),
                    "profileIds": optional_unconfigured_profile_ids,
                },
                lifecycle=True,
            )
        build_effective_config(merged)
        _preserve_stored_ui_language_on_apply(merged, _stored_ui_language(old_public))
        # The Launcher edits the LLM table. Validate using the full effective
        # draft, then preserve the stored non-model tables at the write boundary.
        persisted_config = {**old_public, "llm": merged["llm"]} if model_config_only else merged
        _save_public_config_and_invalidate(persisted_config)

    normalized_meta = _normalize_draft_meta(draft_meta)
    cleared_envs: list[str] = []
    updated_envs: list[str] = []
    failed_env_writes: list[dict[str, str]] = []
    remaining_api_keys: dict[str, str] = {}
    remaining_cleared_api_keys: list[str] = []
    for env_name in normalized_meta.get("pending_cleared_api_keys", []):
        # Match _with_pending_api_key: a valid replacement supersedes a clear
        # for the same env, including contradictory client-submitted metadata.
        if env_name in normalized_meta.get("pending_api_keys", {}):
            continue
        try:
            _delete_user_env_var(str(env_name))
        except Exception as exc:
            # 单个 env 写失败不中断整个 apply（config.toml 已保存的事实保持）；
            # 失败条目保留在 draft_meta/进程注册里，等待下次 apply 重试。
            error_type = type(exc).__name__
            remaining_cleared_api_keys.append(str(env_name))
            failed_env_writes.append({"env": str(env_name), "operation": "delete", "errorType": error_type})
            _record_config_scene_event(
                "persist",
                "config.workspace.apply_env_write_failed",
                message="Config workspace apply failed to delete one user environment variable.",
                level="error",
                outcome="failed",
                fields={"envName": str(env_name), "operation": "delete", "errorType": error_type},
                lifecycle=True,
            )
            continue
        cleared_envs.append(str(env_name))
        _PENDING_CLEAR_ENVS.discard(str(env_name))
    for env_name, api_key in normalized_meta.get("pending_api_keys", {}).items():
        secret = _resolve_pending_api_key(str(env_name), api_key)
        if secret is None:
            continue
        try:
            _set_user_env_var(str(env_name), secret)
        except Exception as exc:
            error_type = type(exc).__name__
            remaining_api_keys[str(env_name)] = str(api_key)
            failed_env_writes.append({"env": str(env_name), "operation": "write", "errorType": error_type})
            _record_config_scene_event(
                "persist",
                "config.workspace.apply_env_write_failed",
                message="Config workspace apply failed to write one user environment variable.",
                level="error",
                outcome="failed",
                fields={"envName": str(env_name), "operation": "write", "errorType": error_type},
                lifecycle=True,
            )
            continue
        updated_envs.append(str(env_name))
        _drop_pending_api_key_token(api_key)

    persisted = _with_config_workspace_defaults(load_public_config())
    reload_config(str(CONFIG_PATH))
    # Provider removal just landed in the persisted config: synchronously prune
    # its derived model-catalog entry (and any historical dead entries) so the
    # state file never keeps serving a deleted provider's discovery history.
    pruned_catalog_provider_ids = _sweep_absent_model_catalog_providers(persisted)
    llm_config = persisted.get("llm", {}) if isinstance(persisted.get("llm", {}), dict) else {}
    model_library = llm_config.get("model_library", {}) if isinstance(llm_config, dict) else {}
    model_options = list_llm_model_options(persisted)
    effective_config = build_effective_config(persisted)
    primary_profile = effective_config.llm.get_profile(role="primary")
    primary_provider = effective_config.llm.get_provider(primary_profile.provider_id)
    workspace = _build_workspace(
        persisted,
        draft_meta={
            "pending_api_keys": remaining_api_keys,
            "pending_cleared_api_keys": remaining_cleared_api_keys,
        },
        message=text_for(
            _resolve_workspace_language(persisted),
            zh=(
                "配置已保存到外部 operator config.toml，但部分 API Key 修改失败。请重试保存。"
                if failed_env_writes else "配置已保存到外部 operator config.toml。"
            ),
            en=(
                "Config saved to external operator config.toml, but some API key changes failed. Retry saving."
                if failed_env_writes else "Config saved to external operator config.toml."
            ),
        ),
        env_write_failures=failed_env_writes,
    )
    _record_config_scene_event(
        "persist",
        "config.workspace.applied",
        message="Config workspace saved with API key failures." if failed_env_writes else "Config workspace applied.",
        outcome="partial" if failed_env_writes else "succeeded",
        fields={
            "configPath": str(CONFIG_PATH),
            "baseHash": str(base_hash or "").strip(),
            "resultHash": public_config_hash(persisted),
            "language": _resolve_workspace_language(persisted),
            "pendingApiKeyEnvCount": len(updated_envs),
            "pendingApiKeyEnvs": updated_envs,
            "clearedApiKeyEnvCount": len(cleared_envs),
            "clearedApiKeyEnvs": cleared_envs,
            "envWriteFailureCount": len(failed_env_writes),
            "envWriteFailures": failed_env_writes[:50],
            "applyMode": "patch" if submitted_base is not None else "snapshot",
            "changedPathCount": len(changed_paths),
            "changedPaths": [_format_config_path(path) for path in changed_paths[:50]],
            "addedModelIds": _added_model_ids_from_paths(changed_paths, base_for_summary, submitted),
            "removedModelIds": removed_model_ids,
            "changedModelIds": _changed_model_ids_from_paths(changed_paths, base_for_summary, submitted),
            "observedPinCount": len(observed_pins),
            "observedPinnedModelRefs": observed_pins[:50],
            "prunedCatalogProviderCount": len(pruned_catalog_provider_ids),
            "prunedCatalogProviderIds": pruned_catalog_provider_ids[:50],
            "runtimeConfigReloaded": True,
            "primaryProviderKind": primary_provider.kind,
            "primaryModel": primary_profile.model,
            "primaryTransport": primary_profile.transport,
            "primaryContract": primary_profile.contract,
            "modelLibraryCount": len(model_library) if isinstance(model_library, dict) else 0,
            "selectableModelCount": len(model_options),
            "modelIds": [str(item.get("model_id") or "").strip() for item in model_options[:20]],
        },
        lifecycle=True,
    )
    return workspace


__all__ = [
    "ConfigConflictError",
    "apply_config_workspace",
    "draft_add_model",
    "draft_check_model_image_input_capabilities",
    "draft_delete_model",
    "draft_update_model",
    "get_agent_model_options_workspace",
    "get_config_summary",
    "get_config_workspace",
    "materialize_observed_binding_pins",
    "open_system_environment_settings",
    "preview_config_workspace",
    "run_draft_llm_test",
    "update_intake_mode",
    "update_language",
]
