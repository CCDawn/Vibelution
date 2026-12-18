"""Public config workflows shared by the config panel and tests."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import tomllib
from core.llm import LLMInvocationContext, assert_llm_compatibility, invoke_llm
from .chatgpt_subscription import is_subscription_provider
from .llm_credentials import resolve_credential_ref
from .llm_identity import make_model_ref
from .lock_errors import ConfigEditLockBusy
from .llm_security import (
    coerce_llm_runtime_probe_timeout,
    is_llm_local_network_base_url,
    redact_llm_probe_error,
    validate_llm_api_key_env,
    validate_llm_provider_target,
    validate_llm_public_config,
)
from .models import AppConfig, RetryPolicyConfig
from .paths import (
    ensure_global_config_initialized,
    resolve_config_backup_dir,
    resolve_config_lock_path,
    resolve_config_path,
)
from .profiles import apply_runtime_profile
from .provider_preset_contract import normalize_provider_preset
from .runtime_capabilities import (
    apply_model_capability_overrides,
    strip_runtime_model_capability_fields,
    upgrade_legacy_capability_cache_if_needed,
)
from .settings import (
    MODEL_LIBRARY_DETAIL_FIELDS,
    PROFILE_REFERENCE_OVERRIDE_FIELDS,
    PUBLIC_INLINE_PROVIDER_FIELDS,
    UNCONFIGURED_MODEL_REF,
    _compact_repeated_token_halves,
    _coerce_model_library_detail,
    _default_model_api_key_env,
    denormalize_config_dict,
    normalize_public_config_dict,
)
from .toml_writer import dumps_public_config


PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = resolve_config_path()
HEADER_LINES = [
    "# ============================================================",
    "# AgentRuntime 主配置",
    "# ============================================================",
    "# 本文件是项目的完整主配置面。想知道项目当前如何运行，先看这里。",
    "# 模型默认值仅作为最低优先级兜底。",
    "# 配置优先级：命令行参数(kwargs) > 环境变量 > config.toml > 默认值",
    "# ============================================================",
]
PUBLIC_PROVIDER_FIELDS = PUBLIC_INLINE_PROVIDER_FIELDS
_V2_MODEL_OPTION_PROVIDER_FIELDS = (
    *PUBLIC_INLINE_PROVIDER_FIELDS,
    "auth_kind",
    "vendor",
    "driver",
)
_V2_MODEL_OPTION_PROVIDER_OBJECT_FIELDS = {
    "protocols": ("default", "allowed", "routes"),
    "discovery": ("mode", "adapter", "models_url_override", "cache_ttl_seconds", "include", "exclude"),
    "deployment": ("runtime_framework", "artifact_path"),
}
PROFILE_OVERRIDE_FIELDS = PROFILE_REFERENCE_OVERRIDE_FIELDS
SCHEMA_V2_LEGACY_MODEL_WRITE_ERROR = (
    "schema v2 model writes must use provider-scoped configuration; "
    "use a one-shot schema upgrader for schema v1 configuration"
)
LLM_MODEL_PRESETS = {
    "openai_gpt_5_5": {
        "label": "OpenAI GPT-5.5",
        "provider_id": "openai_main",
        "model_id": "openai_gpt_5_5",
        "provider": {
            "kind": "openai",
            "api_key_env": "OPENAI_API_KEY",
            "base_url": "https://api.openai.com/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 1050000,
        },
        "model": {
            "model": "gpt-5.5",
            "label": "OpenAI GPT-5.5",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "temperature": 0.7,
            "max_output_tokens": 128000,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "prompt_cache": {"mode": "automatic"},
        },
    },
    "openai_gpt_image_1_5": {
        "label": "OpenAI GPT Image 1.5",
        "provider_id": "openai_image",
        "model_id": "openai_gpt_image_1_5",
        "provider": {
            "kind": "openai",
            "api_key_env": "OPENAI_API_KEY",
            "base_url": "https://api.openai.com/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 128000,
        },
        "model": {
            "model": "gpt-image-1.5",
            "label": "OpenAI GPT Image 1.5",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "temperature": 0.7,
            "max_output_tokens": 4096,
            "timeout": 180,
            "connect_timeout": 20,
            "streaming": False,
            "tool_calling_mode": "disabled",
            "discovery_enabled": False,
        },
    },
    "relay_image2": {
        "label": "中转站 Image2",
        "category": "relay",
        "provider_id": "relay_image",
        "model_id": "relay_image2",
        "provider": {
            "kind": "relay",
            "api_key_env": "OPENAI_API_KEY",
            "base_url": "https://ai-pixel.online",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 128000,
        },
        "model": {
            "model": "image2",
            "label": "Image2 via relay",
            "transport": "responses",
            "contract": "tool_chat",
            "strict_compatibility": False,
            "temperature": 0.7,
            "max_output_tokens": 4096,
            "timeout": 180,
            "connect_timeout": 20,
            "streaming": False,
            "tool_calling_mode": "disabled",
            "discovery_enabled": False,
        },
    },
    "relay_gpt_5_6_luna": {
        "label": "Relay GPT-5.6 Luna",
        "category": "relay",
        "provider_id": "relay_openai",
        "model_id": "relay_gpt_5_6_luna",
        "provider": {
            "kind": "relay",
            "api_key_env": "OPENAI_API_KEY",
            "base_url": "https://ai-pixel.online",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 1000000,
        },
        "model": {
            "model": "gpt-5.6-luna",
            "label": "Relay GPT-5.6 Luna",
            "transport": "responses",
            "contract": "tool_chat",
            "temperature": 0.7,
            "max_output_tokens": 128000,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "prompt_cache": {"mode": "automatic"},
        },
    },
    "custom_openai_compatible_relay": {
        "label": "自定义 OpenAI 兼容 API",
        "category": "openai_compatible",
        "provider_id": "custom_openai_compatible_relay",
        "model_id": "custom_openai_compatible_relay",
        "provider": {
            "kind": "openai_compatible",
            "api_key_env": "OPENAI_API_KEY",
            "base_url": "https://relay.example.com/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 128000,
        },
        "model": {
            "model": "gpt-5.5",
            "label": "自定义中转模型",
            "api_key_env": "VIBELUTION_LLM_CUSTOM_OPENAI_COMPATIBLE_RELAY_API_KEY",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "temperature": 0.7,
            "max_output_tokens": 32000,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "prompt_cache": {"mode": "automatic"},
        },
    },
    "custom_relay_responses": {
        "label": "自定义 Relay Responses",
        "category": "relay",
        "provider_id": "custom_relay_responses",
        "model_id": "custom_relay_responses",
        "provider": {
            "kind": "relay",
            "api_key_env": "OPENAI_API_KEY",
            "base_url": "https://ai-pixel.online",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 1000000,
        },
        "model": {
            "model": "gpt-5.5",
            "label": "自定义 Relay Responses 模型",
            "api_key_env": "VIBELUTION_LLM_CUSTOM_RELAY_RESPONSES_API_KEY",
            "transport": "responses",
            "contract": "tool_chat",
            "temperature": 0.7,
            "max_output_tokens": 128000,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "prompt_cache": {"mode": "automatic"},
        },
    },
    "custom_opencode_relay": {
        "label": "OpenCode 中转 / Relay",
        "category": "relay",
        "provider_id": "custom_opencode_relay",
        "model_id": "custom_opencode_relay",
        "provider": {
            "kind": "relay",
            "api": "opencode-go",
            "api_key_env": "VIBELUTION_LLM_MODEL_OPENCODE_RELAY_API_KEY",
            "base_url": "https://relay.example.com/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 262144,
            "protocols": {
                "default": "chat_completions",
                "allowed": ["chat_completions", "responses"],
            },
        },
        "model": {
            "model": "gpt-5.6-luna",
            "label": "OpenCode 中转 · GPT-5.6 Luna",
            "api_key_env": "VIBELUTION_LLM_MODEL_OPENCODE_RELAY_API_KEY",
            "transport": "responses",
            "wire_protocol": "responses",
            "contract": "tool_chat",
            "context_window": 272000,
            "temperature": 0.7,
            "max_output_tokens": 8192,
            "timeout": 180,
            "connect_timeout": 30,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "prompt_cache": {"mode": "automatic"},
            "reasoning_effort_values": ["low", "medium", "high"],
            "default_reasoning_effort": "medium",
            "reasoning_effort_adapter": "reasoning_object",
        },
    },
    "openai_gpt_5_4": {
        "label": "OpenAI GPT-5.4",
        "provider_id": "openai_main",
        "model_id": "openai_gpt_5_4",
        "provider": {
            "kind": "openai",
            "api_key_env": "OPENAI_API_KEY",
            "base_url": "https://api.openai.com/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 1047576,
        },
        "model": {
            "model": "gpt-5.4",
            "label": "OpenAI GPT-5.4",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "temperature": 0.7,
            "max_output_tokens": 128000,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "prompt_cache": {"mode": "automatic"},
        },
    },
    "openai_gpt_5_3_codex": {
        "label": "OpenAI GPT-5.3 Codex",
        "provider_id": "openai_main",
        "model_id": "openai_gpt_5_3_codex",
        "provider": {
            "kind": "openai",
            "api_key_env": "OPENAI_API_KEY",
            "base_url": "https://api.openai.com/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 400000,
        },
        "model": {
            "model": "gpt-5.3-codex",
            "label": "OpenAI GPT-5.3 Codex",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "temperature": 0.7,
            "max_output_tokens": 128000,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "prompt_cache": {"mode": "automatic"},
        },
    },
    "anthropic_claude_sonnet": {
        "label": "Anthropic Claude Sonnet",
        "provider_id": "anthropic_main",
        "model_id": "anthropic_claude_sonnet",
        "provider": {
            "kind": "anthropic",
            "api_key_env": "ANTHROPIC_API_KEY",
            "base_url": "https://api.anthropic.com",
            "compat_mode": "native",
            "requires_api_key": True,
            "context_window": 200000,
        },
        "model": {
            "model": "claude-sonnet-4-6",
            "label": "Anthropic Claude Sonnet",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "protocol": "anthropic_chat",
            "temperature": 0.7,
            "max_output_tokens": 8192,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "prompt_cache": {"mode": "explicit_cache_control"},
        },
    },
    "claude_opus_4_7_atpify": {
        "label": "Claude Opus 4.7 via ATPify",
        "provider_id": "anthropic_atpify",
        "model_id": "claude_opus_4_7_atpify",
        "provider": {
            "kind": "anthropic",
            "api_key_env": "ANTHROPIC_API_KEY",
            "base_url": "https://www.atpify.cn",
            "compat_mode": "native",
            "requires_api_key": True,
            "context_window": 200000,
        },
        "model": {
            "model": "claude-opus-4-7",
            "label": "Claude Opus 4.7 via ATPify",
            "api_key_env": "VIBELUTION_LLM_MODEL_CLAUDE_OPUS_4_7_ATPIFY_API_KEY",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "max_output_tokens": 8192,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "prompt_cache": {"mode": "explicit_cache_control"},
        },
    },
    "deepseek_v4_flash": {
        "label": "DeepSeek V4 Flash",
        "provider_id": "deepseek_main",
        "model_id": "deepseek_v4_flash",
        "provider": {
            "kind": "deepseek",
            "api_key_env": "DEEPSEEK_API_KEY",
            "base_url": "https://api.deepseek.com",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 1000000,
        },
        "model": {
            "model": "deepseek-v4-flash",
            "label": "DeepSeek V4 Flash",
            "transport": "chat_completions",
            "contract": "reasoning_chat",
            "protocol": "deepseek_reasoning",
            "reasoning_state_field": "reasoning_content",
            "reasoning_effort_values": ["low", "high", "max"],
            "default_reasoning_effort": "high",
            "temperature": 0.7,
            "max_output_tokens": 384000,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "supports_image_input": False,
            "capability_status": "unsupported",
            "capability_source": "preset",
            # Server-side Context Caching (no client cache_control / prompt_cache_key).
            "prompt_cache": {"mode": "automatic"},
        },
    },
    "deepseek_v4_pro": {
        "label": "DeepSeek V4 Pro",
        "provider_id": "deepseek_main",
        "model_id": "deepseek_v4_pro",
        "provider": {
            "kind": "deepseek",
            "api_key_env": "DEEPSEEK_API_KEY",
            "base_url": "https://api.deepseek.com",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 1000000,
        },
        "model": {
            "model": "deepseek-v4-pro",
            "label": "DeepSeek V4 Pro",
            "transport": "chat_completions",
            "contract": "reasoning_chat",
            "protocol": "deepseek_reasoning",
            "reasoning_state_field": "reasoning_content",
            "reasoning_effort_values": ["low", "high", "max"],
            "default_reasoning_effort": "high",
            "temperature": 0.7,
            "max_output_tokens": 384000,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "supports_image_input": False,
            "capability_status": "unsupported",
            "capability_source": "preset",
            # Server-side Context Caching (no client cache_control / prompt_cache_key).
            "prompt_cache": {"mode": "automatic"},
        },
    },
    "google_gemini_flash": {
        "label": "Google Gemini Flash",
        "provider_id": "google_main",
        "model_id": "google_gemini_flash",
        "provider": {
            "kind": "google",
            "api_key_env": "GOOGLE_API_KEY",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 1048576,
        },
        "model": {
            "model": "gemini-3-flash-preview",
            "label": "Google Gemini Flash",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "temperature": 0.7,
            "max_output_tokens": 8192,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "prompt_cache": {"mode": "automatic"},
        },
    },
    "minimax_m2_7": {
        "label": "MiniMax M2.7",
        "provider_id": "minimax_main",
        "model_id": "minimax_m2_7",
        "provider": {
            "kind": "minimax",
            "api_key_env": "MINIMAX_API_KEY",
            "base_url": "https://api.minimax.io/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 204800,
        },
        "model": {
            "model": "MiniMax-M2.7",
            "label": "MiniMax M2.7",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "temperature": 1.0,
            "max_output_tokens": 8192,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
        },
    },
    "xiaomi_mimo_v2_5_pro_token_plan": {
        "label": "小米 MiMo V2.5 Pro Token Plan",
        "category": "official",
        "provider_id": "xiaomi_mimo_token_plan_cn",
        "model_id": "xiaomi_mimo_v2_5_pro_token_plan",
        "provider": {
            "kind": "xiaomi",
            "api_key_env": "MIMO_API_KEY",
            "base_url": "https://token-plan-cn.xiaomimimo.com/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 1000000,
        },
        "model": {
            "model": "mimo-v2.5-pro",
            "label": "小米 MiMo V2.5 Pro Token Plan",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "protocol": "xiaomi_mimo_token_plan_openai_compat",
            "strict_compatibility": False,
            "temperature": 0.7,
            "max_output_tokens": 128000,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "supports_image_input": False,
            "capability_status": "unsupported",
            "capability_source": "preset",
        },
    },
    "xiaomi_mimo_v2_5_multimodal": {
        "label": "小米 MiMo V2.5 多模态",
        "category": "official",
        "provider_id": "xiaomi_mimo_api_cn",
        "model_id": "xiaomi_mimo_v2_5_multimodal",
        "provider": {
            "kind": "xiaomi",
            "api_key_env": "MIMO_API_KEY",
            "base_url": "https://api.xiaomimimo.com/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 1000000,
        },
        "model": {
            "model": "mimo-v2.5",
            "label": "小米 MiMo V2.5 多模态",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "protocol": "xiaomi_mimo_multimodal_openai_compat",
            "strict_compatibility": False,
            "temperature": 0.7,
            "max_output_tokens": 128000,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "prompt_cache": {"mode": "automatic"},
            "supports_image_input": True,
            "capability_status": "supported",
            "capability_source": "preset",
        },
    },
    "dashscope_qwen3_6_plus": {
        "label": "阿里云 DashScope Qwen3.6 Plus",
        "provider_id": "dashscope_main",
        "model_id": "dashscope_qwen3_6_plus",
        "provider": {
            "kind": "aliyun",
            "api_key_env": "DASHSCOPE_API_KEY",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 131072,
        },
        "model": {
            "model": "qwen3.6-plus",
            "label": "阿里云 DashScope Qwen3.6 Plus",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "protocol": "qwen_openai_compat",
            "temperature": 0.7,
            "max_output_tokens": 8192,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
            "prompt_cache": {"mode": "explicit_cache_control"},
        },
    },
    "siliconflow_glm_4_7": {
        "label": "硅基流动 GLM-4.7",
        "provider_id": "siliconflow_main",
        "model_id": "siliconflow_glm_4_7",
        "provider": {
            "kind": "siliconflow",
            "api_key_env": "SILICONFLOW_API_KEY",
            "base_url": "https://api.siliconflow.cn/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 131072,
        },
        "model": {
            "model": "Pro/zai-org/GLM-4.7",
            "label": "硅基流动 GLM-4.7",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "temperature": 0.7,
            "max_output_tokens": 8192,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
        },
    },
    "local_openai_compatible": {
        "label": "本地 OpenAI-compatible",
        "provider_id": "local_main",
        "model_id": "local_openai_compatible",
        "provider": {
            "kind": "local",
            "api_key_env": "",
            "base_url": "http://localhost:11434/v1/",
            "compat_mode": "openai",
            "requires_api_key": False,
            "context_window": 65536,
        },
        "model": {
            "model": "llama3.2",
            "label": "本地 OpenAI-compatible",
            "transport": "chat_completions",
            "contract": "basic_chat",
            "temperature": 0.3,
            "max_output_tokens": 2048,
            "timeout": 45,
            "connect_timeout": 5,
            "streaming": False,
            "tool_calling_mode": "disabled",
            "discovery_enabled": False,
        },
    },
    # 官方直连预设：静态模型条目是初始参考，实际可用模型以 discovery 自动发现为准。
    "zhipu_glm_4_7": {
        "label": "智谱官方 GLM-4.7",
        "provider_id": "zhipu_main",
        "model_id": "zhipu_glm_4_7",
        "provider": {
            "kind": "zhipu",
            "api_key_env": "ZHIPU_API_KEY",
            "base_url": "https://open.bigmodel.cn/api/paas/v4",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 131072,
        },
        "model": {
            "model": "glm-4.7",
            "label": "智谱官方 GLM-4.7",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "temperature": 0.7,
            "max_output_tokens": 8192,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
        },
    },
    "moonshot_kimi_k2_5": {
        "label": "月之暗面 Kimi K2.5",
        "provider_id": "moonshot_main",
        "model_id": "moonshot_kimi_k2_5",
        "provider": {
            "kind": "moonshot",
            "api_key_env": "MOONSHOT_API_KEY",
            "base_url": "https://api.moonshot.cn/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 131072,
        },
        "model": {
            "model": "kimi-k2.5",
            "label": "月之暗面 Kimi K2.5",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "temperature": 0.7,
            "max_output_tokens": 8192,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
        },
    },
    "volcengine_doubao_seed_1_6": {
        "label": "火山方舟 豆包 Seed 1.6",
        "provider_id": "volcengine_main",
        "model_id": "volcengine_doubao_seed_1_6",
        "provider": {
            "kind": "volcengine",
            "api_key_env": "ARK_API_KEY",
            "base_url": "https://ark.cn-beijing.volces.com/api/v3",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 131072,
        },
        "model": {
            "model": "doubao-seed-1.6",
            "label": "火山方舟 豆包 Seed 1.6",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "temperature": 0.7,
            "max_output_tokens": 8192,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
        },
    },
    "openrouter_aggregator": {
        "label": "OpenRouter 聚合（OpenAI 兼容）",
        "provider_id": "openrouter_main",
        "model_id": "openrouter_aggregator",
        "provider": {
            "kind": "openrouter",
            "api_key_env": "OPENROUTER_API_KEY",
            "base_url": "https://openrouter.ai/api/v1",
            "compat_mode": "openai",
            "requires_api_key": True,
            "context_window": 131072,
        },
        "model": {
            "model": "openai/gpt-5.5",
            "label": "OpenRouter OpenAI GPT-5.5",
            "transport": "chat_completions",
            "contract": "tool_chat",
            "temperature": 0.7,
            "max_output_tokens": 8192,
            "timeout": 120,
            "connect_timeout": 20,
            "streaming": True,
            "tool_calling_mode": "auto",
            "discovery_enabled": True,
        },
    },
}

# Preset capability keys that map onto the canonical catalog field names used by
# ``config.model_catalog.CAPABILITY_SOURCE_PRIORITY``.
_CURATED_CAPABILITY_FIELD_ALIASES = {
    "image_input": "image_input",
    "imageinput": "image_input",
    "supports_image_input": "image_input",
    "supportsimageinput": "image_input",
    "supports_vision": "image_input",
    "supportsvision": "image_input",
    "vision": "image_input",
}


def curated_catalog_capabilities(model_name: str) -> dict[str, Any]:
    """Built-in preset capability claims for an upstream model name.

    Presets are the curated-snapshot layer of the capability priority ladder
    (``driver_default`` < ``curated_snapshot`` < ``provider_endpoint`` <
    ``runtime_probe`` < ``operator_override``). They beat driver defaults but
    never override provider discovery or an operator declaration, and an
    unknown model name stays unknown -- a preset never guesses.
    """

    wanted = str(model_name or "").strip().lower()
    if not wanted:
        return {}
    for preset in LLM_MODEL_PRESETS.values():
        if not isinstance(preset, dict):
            continue
        entry = preset.get("model") if isinstance(preset.get("model"), dict) else {}
        declared_name = str(entry.get("model") or "").strip().lower()
        if not declared_name or declared_name != wanted:
            continue
        claims: dict[str, Any] = {}
        nested = entry.get("capabilities")
        if isinstance(nested, dict):
            for key, value in nested.items():
                field = _CURATED_CAPABILITY_FIELD_ALIASES.get(
                    str(key).strip().lower().replace("-", "_")
                )
                if field and isinstance(value, bool):
                    claims[field] = value
        legacy = entry.get("supports_image_input")
        if isinstance(legacy, bool) and "image_input" not in claims:
            claims["image_input"] = legacy
        return claims
    return {}


LLM_PROVIDER_VENDOR_LABELS = {
    "aliyun": "阿里云 DashScope",
    "anthropic": "Anthropic",
    "deepseek": "DeepSeek",
    "google": "Google Gemini",
    "local": "本地模型服务",
    "llamacpp": "本地模型服务",
    "minimax": "MiniMax",
    "ollama": "本地模型服务",
    "openai": "OpenAI",
    "openai_compatible": "OpenAI 兼容 API",
    "relay": "中转站 / Relay",
    "siliconflow": "硅基流动",
    "xiaomi": "小米 MiMo",
}

LLM_PROVIDER_TEMPLATE_LABELS = {
    "anthropic_atpify": "ATPify Claude",
    "anthropic_main": "Anthropic 官方 API",
    "custom_openai_compatible_relay": "自定义 OpenAI 兼容 API",
    "custom_opencode_relay": "OpenCode 中转 / Relay",
    "custom_relay_responses": "自定义 Relay Responses",
    "dashscope_main": "DashScope OpenAI 兼容",
    "deepseek_main": "DeepSeek 官方 API",
    "google_main": "Gemini OpenAI 兼容",
    "local_main": "本地 OpenAI-compatible",
    "minimax_main": "MiniMax 官方 API",
    "moonshot_main": "月之暗面 Moonshot",
    "openai_image": "OpenAI 图片接口",
    "openai_main": "OpenAI 官方 API",
    "openrouter_main": "OpenRouter",
    "relay_image": "Image2 中转",
    "relay_openai": "OpenAI Responses 中转",
    "siliconflow_main": "硅基流动 API",
    "volcengine_main": "火山方舟",
    "xiaomi_mimo_api_cn": "MiMo 官方 API CN",
    "xiaomi_mimo_token_plan_cn": "MiMo Token Plan CN",
    "zhipu_main": "智谱 AI",
}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401, ANN001
        return None


def _load_raw_public_config(config_path: Path) -> dict:
    raw_text = config_path.read_text(encoding="utf-8")
    try:
        return tomllib.loads(raw_text)
    except tomllib.TOMLDecodeError:
        backup_path = config_path.with_suffix(config_path.suffix + ".bak")
        if not backup_path.exists():
            raise
        return tomllib.loads(backup_path.read_text(encoding="utf-8"))


def _public_provider_entry(provider: Any) -> dict[str, Any]:
    if not isinstance(provider, dict):
        return {}
    entry: dict[str, Any] = {}
    for key in PUBLIC_PROVIDER_FIELDS:
        if key in provider:
            entry[key] = copy.deepcopy(provider[key])
    return entry


def _owner_provider(owner: Any) -> dict[str, Any]:
    if not isinstance(owner, dict):
        return {}
    return _public_provider_entry(owner.get("provider"))


def _first_positive_int(*values: Any) -> int:
    for value in values:
        try:
            parsed = int(value or 0)
        except (TypeError, ValueError):
            parsed = 0
        if parsed > 0:
            return parsed
    return 0


def _provider_context_window(provider: Any) -> int:
    if isinstance(provider, dict):
        return _first_positive_int(provider.get("context_window"), provider.get("contextWindow"))
    return _first_positive_int(getattr(provider, "context_window", 0), getattr(provider, "contextWindow", 0))


def resolve_llm_model_context_window(model_entry: Any, provider: Any = None) -> int:
    if not isinstance(model_entry, dict):
        return 0
    explicit_limit = _first_positive_int(
        model_entry.get("context_window"),
        model_entry.get("contextWindow"),
        model_entry.get("max_model_len"),
        model_entry.get("context_length"),
    )
    if explicit_limit:
        return explicit_limit
    owner_provider = provider if provider is not None else _owner_provider(model_entry)
    return _provider_context_window(owner_provider)


def _discovered_context_window_value(item: Any) -> int:
    if not isinstance(item, dict):
        return 0
    direct = _first_positive_int(
        item.get("context_window"),
        item.get("contextWindow"),
        item.get("max_model_len"),
        item.get("context_length"),
    )
    if direct:
        return direct
    limits = item.get("limits")
    if isinstance(limits, dict):
        return _first_positive_int(
            limits.get("context_window"),
            limits.get("contextWindow"),
            limits.get("max_model_len"),
            limits.get("context_length"),
        )
    return 0


def _discovered_model_identity_keys(item: Any) -> set[str]:
    if not isinstance(item, dict):
        return set()
    keys: set[str] = set()
    for field in ("id", "upstream_id", "upstreamId", "model", "model_id", "modelId"):
        token = str(item.get(field) or "").strip().lower()
        if token:
            keys.add(token)
    return keys


def apply_discovered_context_windows(
    public_config: dict,
    discovered_models: list[dict[str, Any]] | None,
    *,
    overwrite_existing: bool = False,
) -> tuple[dict, list[str]]:
    """Write discovery-reported context windows into matching config entries.

    Only real discovered values are written. Existing positive operator values
    are preserved unless ``overwrite_existing`` is True.
    """
    updated = copy.deepcopy(public_config) if isinstance(public_config, dict) else {}
    discovered = [item for item in (discovered_models or []) if isinstance(item, dict)]
    if not discovered:
        return updated, []

    windows_by_id: dict[str, int] = {}
    for item in discovered:
        window = _discovered_context_window_value(item)
        if window <= 0:
            continue
        for key in _discovered_model_identity_keys(item):
            windows_by_id[key] = window
    if not windows_by_id:
        return updated, []

    written: list[str] = []
    llm = updated.setdefault("llm", {})
    if not isinstance(llm, dict):
        updated["llm"] = llm = {}

    # schema v1 model_library entries + nested provider.context_window
    model_library = llm.get("model_library", {})
    if isinstance(model_library, dict):
        for model_id, entry in list(model_library.items()):
            if not isinstance(entry, dict):
                continue
            identity = {str(model_id or "").strip().lower()} | _discovered_model_identity_keys(entry)
            identity.add(str(entry.get("model") or "").strip().lower())
            identity.discard("")
            matched_window = next((windows_by_id[key] for key in identity if key in windows_by_id), 0)
            if matched_window <= 0:
                continue
            existing_model = _first_positive_int(
                entry.get("context_window"),
                entry.get("contextWindow"),
                entry.get("max_model_len"),
                entry.get("context_length"),
            )
            if existing_model <= 0 or overwrite_existing:
                if existing_model != matched_window or not existing_model:
                    entry["context_window"] = matched_window
                    written.append(f"llm.model_library.{model_id}.context_window")
            provider = entry.get("provider")
            if isinstance(provider, dict):
                existing_provider = _provider_context_window(provider)
                if existing_provider <= 0 or overwrite_existing:
                    if existing_provider != matched_window or not existing_provider:
                        provider["context_window"] = matched_window
                        written.append(f"llm.model_library.{model_id}.provider.context_window")

    # schema v2 providers / pinned models
    providers = llm.get("providers", {})
    if isinstance(providers, dict):
        for provider_id, provider in providers.items():
            if not isinstance(provider, dict):
                continue
            models = provider.get("models", {})
            if not isinstance(models, dict):
                continue
            for model_key, pinned in models.items():
                if not isinstance(pinned, dict):
                    continue
                identity = {
                    str(model_key or "").strip().lower(),
                    str(pinned.get("upstream_id") or pinned.get("upstreamId") or "").strip().lower(),
                }
                identity.discard("")
                matched_window = next((windows_by_id[key] for key in identity if key in windows_by_id), 0)
                if matched_window <= 0:
                    continue
                existing = _first_positive_int(
                    pinned.get("context_window"),
                    pinned.get("contextWindow"),
                )
                if existing > 0 and not overwrite_existing:
                    continue
                pinned["context_window"] = matched_window
                written.append(f"llm.providers.{provider_id}.models.{model_key}.context_window")

    return updated, written


def _profile_model_ref(profile: Any) -> str:
    if not isinstance(profile, dict):
        return ""
    return str(profile.get("model_ref", "") or "").strip()


def _ensure_llm_profiles_container(public_config: dict) -> dict:
    updated = copy.deepcopy(public_config) if isinstance(public_config, dict) else {}
    llm = updated.setdefault("llm", {})
    if not isinstance(llm, dict):
        updated["llm"] = llm = {}
    profiles = llm.setdefault("profiles", {})
    if not isinstance(profiles, dict):
        llm["profiles"] = profiles = {}
    return updated


def _provider_fingerprint(provider: dict[str, Any]) -> str:
    payload = json.dumps(_public_provider_entry(provider), ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def _generated_model_id(provider: dict[str, Any], model: str) -> str:
    fingerprint = _provider_fingerprint(provider)
    provider_kind = _provider_kind(provider).lower()
    raw = f"generated-{provider_kind}-{str(model or '').strip().lower()}-{fingerprint[:12]}"
    return "".join(char if char.isalnum() else "_" for char in raw).strip("_") or "generated_model"


def _flatten_model_library_entries(node: Any, prefix: str = "") -> dict[str, dict]:
    flattened: dict[str, dict] = {}
    if not isinstance(node, dict):
        return flattened
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if not isinstance(value, dict):
            continue
        model = str(value.get("model", "")).strip()
        provider = _owner_provider(value)
        provider_id = str(value.get("provider_id", "")).strip()
        if model and (provider or provider_id):
            flattened[path] = copy.deepcopy(value)
            continue
        flattened.update(_flatten_model_library_entries(value, path))
    return flattened


def _repair_legacy_model_library_shape(public_config: dict) -> dict:
    repaired = copy.deepcopy(public_config)
    llm = repaired.get("llm", {})
    if not isinstance(llm, dict):
        return repaired
    model_library = llm.get("model_library", {})
    if not isinstance(model_library, dict):
        return repaired
    flattened = _flatten_model_library_entries(model_library)
    if not flattened:
        return repaired
    if flattened == model_library:
        return repaired
    llm["model_library"] = flattened
    return repaired


def _canonicalize_model_library_api_key_envs(public_config: dict) -> dict:
    updated = copy.deepcopy(public_config)
    llm = updated.get("llm", {})
    if not isinstance(llm, dict):
        return updated
    model_library = llm.get("model_library", {})
    if not isinstance(model_library, dict):
        return updated
    for model_id, item in model_library.items():
        if isinstance(item, dict):
            item["api_key_env"] = _canonical_model_api_key_env(str(model_id))
    return updated


def _model_preset_entry(preset_id: str) -> tuple[str, dict[str, Any]] | None:
    preset = LLM_MODEL_PRESETS.get(preset_id)
    if not isinstance(preset, dict):
        return None
    model_id = str(preset.get("model_id") or preset_id).strip()
    model_defaults = copy.deepcopy(preset.get("model", {}))
    provider = _public_provider_entry(preset.get("provider"))
    model = str(model_defaults.get("model", "")).strip()
    label = str(model_defaults.get("label") or preset.get("label") or model).strip()
    if not model_id or not provider or not model:
        return None
    entry = _model_library_entry(provider, model, label, model_defaults)
    entry["api_key_env"] = _canonical_model_api_key_env(model_id)
    return model_id, entry


def _matching_model_preset_id(provider: dict[str, Any], model: str, details: dict[str, Any] | None = None) -> str:
    model_name = str(model or "").strip()
    if not provider or not model_name:
        return ""
    provider_fingerprint = _provider_fingerprint(provider)
    for preset_id, preset in LLM_MODEL_PRESETS.items():
        if not isinstance(preset, dict):
            continue
        preset_model = preset.get("model", {})
        if not isinstance(preset_model, dict):
            continue
        if str(preset_model.get("model", "")).strip() != model_name:
            continue
        preset_provider = _public_provider_entry(preset.get("provider"))
        if preset_provider and _provider_fingerprint(preset_provider) == provider_fingerprint:
            return str(preset.get("model_id") or preset_id).strip()

    provider_kind = _provider_kind(provider).lower()
    if provider_kind == "xiaomi" and model_name == "mimo-v2.5-pro":
        return "xiaomi_mimo_v2_5_pro_token_plan"
    return ""


def _ensure_profile_model_library_entries(public_config: dict) -> dict:
    updated = copy.deepcopy(public_config)
    llm = updated.get("llm", {})
    if not isinstance(llm, dict):
        return updated
    profiles = llm.get("profiles", {})
    model_library = llm.setdefault("model_library", {})
    if not isinstance(profiles, dict) or not isinstance(model_library, dict):
        return updated

    route_model_ids: dict[tuple[str, str], str] = {}
    for existing_model_id, item in model_library.items():
        if not isinstance(item, dict):
            continue
        provider = _owner_provider(item)
        model = str(item.get("model", "")).strip()
        if provider and model:
            route_model_ids.setdefault((_provider_fingerprint(provider), model), str(existing_model_id))

    for profile in profiles.values():
        if not isinstance(profile, dict) or _profile_model_ref(profile):
            continue
        provider = _owner_provider(profile)
        model = str(profile.get("model", "")).strip()
        if not provider or not model:
            continue
        route_key = (_provider_fingerprint(provider), model)
        model_id = route_model_ids.get(route_key, "")
        details = _model_library_details(profile)
        if not model_id:
            preset_id = _matching_model_preset_id(provider, model, details)
            preset_entry = _model_preset_entry(preset_id) if preset_id else None
            if preset_entry:
                model_id, entry = preset_entry
            else:
                model_id = _unique_model_library_id(model_library, _generated_model_id(provider, model))
                entry = _model_library_entry(provider, model, model, details)
                entry["api_key_env"] = _canonical_model_api_key_env(model_id)
            if model_id not in model_library:
                model_library[model_id] = entry
            route_model_ids[route_key] = model_id
        profile.clear()
        profile["model_ref"] = model_id
        profile["overrides"] = {}
    return updated


def _canonicalize_public_config(public_config: dict, *, allow_legacy_v1: bool = False) -> dict:
    candidate = copy.deepcopy(public_config) if isinstance(public_config, dict) else {}
    llm = candidate.get("llm", {})
    schema_version = int(llm.get("schema_version") or 2) if isinstance(llm, dict) else 2
    if schema_version == 2:
        build_effective_config_for_validation = normalize_public_config_dict(candidate)
        AppConfig.model_validate(build_effective_config_for_validation)
        return candidate
    if not allow_legacy_v1:
        raise ValueError("runtime LLM config requires schema v2; upgrade persisted config first")
    denormalized = denormalize_config_dict(candidate)
    repaired = _repair_legacy_model_library_shape(denormalized)
    with_profile_models = _ensure_profile_model_library_entries(repaired)
    with_prompt_cache_defaults = _ensure_model_library_prompt_cache_defaults(with_profile_models)
    canonicalized = _canonicalize_model_library_api_key_envs(with_prompt_cache_defaults)
    return _ensure_llm_profiles_container(canonicalized)


def _canonicalize_json_numbers(value: Any) -> Any:
    """Match integral JSON numbers after a browser parse/stringify roundtrip."""
    if isinstance(value, dict):
        return {key: _canonicalize_json_numbers(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonicalize_json_numbers(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def public_config_hash(public_config: dict) -> str:
    llm = public_config.get("llm") if isinstance(public_config, dict) else None
    allow_legacy_v1 = False
    if isinstance(llm, dict):
        try:
            allow_legacy_v1 = int(llm.get("schema_version") or 2) == 1
        except (TypeError, ValueError):
            allow_legacy_v1 = False
    canonical = strip_runtime_model_capability_fields(
        _canonicalize_public_config(public_config, allow_legacy_v1=allow_legacy_v1)
    )
    payload = json.dumps(
        _canonicalize_json_numbers(canonical),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _default_config_path() -> Path:
    ensure_global_config_initialized(CONFIG_PATH)
    return Path(CONFIG_PATH).expanduser().resolve()


def _resolve_public_config_path(config_path: Path | None = None) -> Path:
    if config_path is not None:
        return Path(config_path).expanduser().resolve()
    return _default_config_path()


def _legacy_v1_public_payload(public_config: dict | None) -> bool:
    llm = public_config.get("llm") if isinstance(public_config, dict) else None
    if not isinstance(llm, dict):
        return False
    if "role_bindings" in llm:
        return True
    try:
        raw_version = llm.get("schema_version")
        if raw_version is None:
            library = llm.get("model_library")
            if isinstance(library, dict):
                for item in library.values():
                    if isinstance(item, dict) and isinstance(item.get("provider"), dict):
                        return True
            providers = llm.get("providers")
            if isinstance(providers, dict):
                for item in providers.values():
                    if isinstance(item, dict) and "kind" in item and "models" not in item:
                        return True
            return False
        return int(raw_version) == 1
    except (TypeError, ValueError):
        return False


# load_public_config 进程内签名缓存：
# - 热路径（get_web_language 等）每请求调用 1-4 次，全量读盘 + tomllib 解析 +
#   规范化 + legacy capability 升级检查占大头；按 (path, mtime_ns, size) 签名
#   命中时直接返回深拷贝，签名变化或 stat 失败才重读重解析。
# - 默认路径的命中还会跳过 ensure_global_config_initialized。那一步会建目录、
#   补 example、并检查薄 starter，不能放在每次会话读取前面。文件缺失或签名
#   未命中时仍先初始化，再按初始化后的签名读取。
# - key 里含 allow_legacy_v1：显式传参与 None 自动推导的结果不同，分区缓存。
# - upgrade_legacy_capability_cache_if_needed 幂等且只写 catalog 旁路文件，
#   只在 cache miss 时执行一次即可；写入本身不改 config 文件签名。
# - 返回值始终是独立深拷贝：调用方直接改动不影响缓存与其他调用方。
# - 默认路径（config_path=None）另有进程级快照 _PUBLIC_CONFIG_SNAPSHOT：解析
#   结果整对象复用，get_public_config_snapshot 返回共享只读对象（读路径无锁，
#   模块全局引用重绑定是原子的），load_public_config 命中快照时返回深拷贝。
#   失效双保险：save_public_config 写完显式失效（写时刷新），外部直接改文件
#   由 mtime 门兜底。
# - resolve() 是 Windows 慢系统调用且 CONFIG_PATH 进程内是常量，按原始字符串
#   memoize 一次；键用 str(CONFIG_PATH)，测试 monkeypatch CONFIG_PATH 时天然
#   分区，不会串路径。
_PUBLIC_CONFIG_CACHE_LOCK = threading.RLock()
_PUBLIC_CONFIG_CACHE: dict[tuple[str, int, int, bool | None], dict[str, Any]] = {}
_PUBLIC_CONFIG_CACHE_LIMIT = 8
_PUBLIC_CONFIG_SNAPSHOT: tuple[tuple[str, int, int], bool | None, dict[str, Any]] | None = None
_RESOLVED_DEFAULT_PATHS: dict[str, Path] = {}


def _reset_public_config_cache() -> None:
    """测试专用：清空 load_public_config 的签名缓存与默认路径快照。"""

    global _PUBLIC_CONFIG_SNAPSHOT
    with _PUBLIC_CONFIG_CACHE_LOCK:
        _PUBLIC_CONFIG_CACHE.clear()
        _PUBLIC_CONFIG_SNAPSHOT = None
        _RESOLVED_DEFAULT_PATHS.clear()


def _resolved_default_config_path() -> Path:
    raw = str(CONFIG_PATH)
    resolved = _RESOLVED_DEFAULT_PATHS.get(raw)
    if resolved is None:
        resolved = Path(CONFIG_PATH).expanduser().resolve()
        _RESOLVED_DEFAULT_PATHS[raw] = resolved
    return resolved


def _public_config_file_signature(config_path: Path) -> tuple[str, int, int] | None:
    try:
        stat = config_path.stat()
    except OSError:
        return None
    return (str(config_path), int(stat.st_mtime_ns), int(stat.st_size))


def _cached_public_config_from_signature(
    signature: tuple[str, int, int], allow_legacy_v1: bool | None
) -> dict[str, Any] | None:
    cache_key = (signature[0], signature[1], signature[2], allow_legacy_v1)
    with _PUBLIC_CONFIG_CACHE_LOCK:
        cached = _PUBLIC_CONFIG_CACHE.get(cache_key)
    if cached is None:
        return None
    return copy.deepcopy(cached)


def _store_public_config_snapshot(
    signature: tuple[str, int, int],
    requested_allow_legacy_v1: bool | None,
    payload: dict[str, Any],
) -> None:
    """原子替换默认路径快照；快照对象只进不改，读路径无锁。"""

    global _PUBLIC_CONFIG_SNAPSHOT
    _PUBLIC_CONFIG_SNAPSHOT = (signature, requested_allow_legacy_v1, payload)


def _invalidate_public_config_caches(resolved_config_path: Path) -> None:
    """写时刷新：清掉该路径的进程内缓存，下次读取按新签名重载。"""

    global _PUBLIC_CONFIG_SNAPSHOT
    path_key = str(resolved_config_path)
    with _PUBLIC_CONFIG_CACHE_LOCK:
        _PUBLIC_CONFIG_SNAPSHOT = None
        stale = [key for key in _PUBLIC_CONFIG_CACHE if key[0] == path_key]
        for key in stale:
            _PUBLIC_CONFIG_CACHE.pop(key, None)


def get_public_config_snapshot() -> dict[str, Any]:
    """返回默认路径公共配置的进程内共享快照。

    只读约定：调用方不得修改返回对象（写路径与 mtime 变化时会原子换新）。
    供 get_web_language 这类每请求热路径使用：一次 stat + 字典读取，不做
    resolve、不读文件、不深拷贝。
    """

    resolved = _resolved_default_config_path()
    signature = _public_config_file_signature(resolved)
    if signature is not None:
        snapshot = _PUBLIC_CONFIG_SNAPSHOT
        if snapshot is not None and snapshot[0] == signature:
            return snapshot[2]
    payload = load_public_config()
    snapshot = _PUBLIC_CONFIG_SNAPSHOT
    if snapshot is not None:
        return snapshot[2]
    return payload


def read_existing_config_snapshot(path: Path) -> dict[str, Any]:
    """Read bounded raw TOML without initialization, migration or cache writes.

    Internal source snapshot only; callers must never expose raw configuration.
    """
    try:
        if not isinstance(path, Path) or not path.is_absolute():
            raise ValueError("explicit absolute path required")
        def stamp(info):
            return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        before = path.stat()
        if before.st_size > 16 * 1024 * 1024:
            raise ValueError("config too large")
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            raw = stream.read(16 * 1024 * 1024 + 1)
            finished = os.fstat(stream.fileno())
        after = path.stat()
        # Windows path stat and handle stat can report different creation-time
        # precision for an unchanged file. Compare ctime within each API pair.
        if (len(raw) > 16 * 1024 * 1024 or not (stamp(before) == stamp(opened) == stamp(finished) == stamp(after))
            or before.st_ctime_ns != after.st_ctime_ns or opened.st_ctime_ns != finished.st_ctime_ns):
            raise ValueError("config changed")
        return tomllib.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeError):
        raise ValueError("EXISTING_CONFIG_UNAVAILABLE") from None


def load_public_config(config_path: Path | None = None, *, allow_legacy_v1: bool | None = None) -> dict:
    requested_allow_legacy_v1 = allow_legacy_v1
    if config_path is None:
        resolved = _resolved_default_config_path()
        signature = _public_config_file_signature(resolved)
        if signature is not None:
            snapshot = _PUBLIC_CONFIG_SNAPSHOT
            if (
                snapshot is not None
                and snapshot[0] == signature
                and snapshot[1] == requested_allow_legacy_v1
            ):
                return copy.deepcopy(snapshot[2])
            cached = _cached_public_config_from_signature(signature, requested_allow_legacy_v1)
            if cached is not None:
                _store_public_config_snapshot(signature, requested_allow_legacy_v1, copy.deepcopy(cached))
                return cached
        # 快照/签名缓存未命中：保持原语义，默认路径先 ensure init 再读。
        # 但初始化要抢 config-edit.lock：另一个进程正在写配置时，只读加载
        # 不该等满 10s 再抛错（2026-11-09 重启期间，每个新的 bridge 进程都
        # 在这里超时，freshness/status 全部失败）。锁忙时直接按磁盘内容读。
        try:
            ensure_global_config_initialized(CONFIG_PATH)
        except (TimeoutError, OSError, ConfigEditLockBusy):
            pass
        signature = _public_config_file_signature(resolved)
        if signature is not None:
            snapshot = _PUBLIC_CONFIG_SNAPSHOT
            if (
                snapshot is not None
                and snapshot[0] == signature
                and snapshot[1] == requested_allow_legacy_v1
            ):
                return copy.deepcopy(snapshot[2])
            cached = _cached_public_config_from_signature(signature, requested_allow_legacy_v1)
            if cached is not None:
                _store_public_config_snapshot(signature, requested_allow_legacy_v1, copy.deepcopy(cached))
                return cached
    else:
        resolved = _resolve_public_config_path(config_path)
        signature = _public_config_file_signature(resolved)
        if signature is not None:
            cached = _cached_public_config_from_signature(signature, requested_allow_legacy_v1)
            if cached is not None:
                return cached
    raw = _load_raw_public_config(resolved)
    upgrade_legacy_capability_cache_if_needed(raw, config_path=resolved)
    if allow_legacy_v1 is None:
        allow_legacy_v1 = _legacy_v1_public_payload(raw)
    payload = strip_runtime_model_capability_fields(
        _canonicalize_public_config(raw, allow_legacy_v1=bool(allow_legacy_v1))
    )
    if signature is not None:
        with _PUBLIC_CONFIG_CACHE_LOCK:
            _PUBLIC_CONFIG_CACHE[
                (signature[0], signature[1], signature[2], requested_allow_legacy_v1)
            ] = copy.deepcopy(payload)
            while len(_PUBLIC_CONFIG_CACHE) > _PUBLIC_CONFIG_CACHE_LIMIT:
                _PUBLIC_CONFIG_CACHE.pop(next(iter(_PUBLIC_CONFIG_CACHE)))
        if config_path is None:
            _store_public_config_snapshot(signature, requested_allow_legacy_v1, copy.deepcopy(payload))
    return payload


def build_effective_config(public_config: dict) -> AppConfig:
    if _legacy_v1_public_payload(public_config):
        from config.settings import _normalize_v1_kwargs_runtime_dict

        decorated = apply_model_capability_overrides(copy.deepcopy(public_config))
        normalized = _normalize_v1_kwargs_runtime_dict(decorated)
        config = AppConfig.model_validate(normalized)
        effective = apply_runtime_profile(config)
        assert_llm_compatibility(effective)
        return effective
    canonical = strip_runtime_model_capability_fields(_canonicalize_public_config(public_config))
    normalized = normalize_public_config_dict(apply_model_capability_overrides(canonical))
    config = AppConfig.model_validate(normalized)
    effective = apply_runtime_profile(config)
    assert_llm_compatibility(effective)
    return effective


def build_effective_from_public_payload(public_config: dict) -> AppConfig:
    """Build runtime config from a public payload that may still be schema v1."""

    return build_effective_config(public_config)


def _validate_mutated_public_payload(public_config: dict) -> None:
    """v1 library writes stay v1-shaped; only canonical v2 is runtime-normalized."""

    if _legacy_v1_public_payload(public_config):
        _canonicalize_public_config(copy.deepcopy(public_config), allow_legacy_v1=True)
        return
    build_effective_config(public_config)


def _model_library_id(provider_id: str, model: str) -> str:
    raw = f"{provider_id}-{model}".strip("-").lower()
    token = "".join(char if char.isalnum() else "_" for char in raw).strip("_")
    return _compact_repeated_token_halves(token) or "model"


def _unique_model_library_id(model_library: dict, model_id: str) -> str:
    base = (model_id or "model").strip("_") or "model"
    if base not in model_library:
        return base
    index = 2
    while f"{base}_{index}" in model_library:
        index += 1
    return f"{base}_{index}"


def _canonical_model_api_key_env(model_id: str) -> str:
    return validate_llm_api_key_env(
        _default_model_api_key_env(model_id),
        required=True,
        context="llm.model_library.api_key_env",
    )


def _resolve_model_reference(public_config: dict, model_id: str) -> dict[str, Any]:
    llm = public_config.get("llm", {})
    if not isinstance(llm, dict):
        return {}

    model_library = llm.get("model_library", {})
    if isinstance(model_library, dict):
        item = model_library.get(model_id, {})
        if isinstance(item, dict):
            provider = _owner_provider(item)
            model = str(item.get("model", "")).strip()
            if provider and model:
                return {"source": "model_library", "provider": provider, "model": model, "model_id": model_id}

    profiles = llm.get("profiles", {})
    if not isinstance(profiles, dict):
        return {}
    for profile_id, profile in profiles.items():
        if not isinstance(profile, dict):
            continue
        provider = _owner_provider(profile)
        model = str(profile.get("model", "")).strip()
        if provider and model and _generated_model_id(provider, model) == model_id:
            return {
                "source": "profile",
                "provider": provider,
                "model": model,
                "profile_id": str(profile_id),
            }
    return {}


def _read_windows_user_env_var(name: str) -> str:
    if os.name != "nt":
        return ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _value_type = winreg.QueryValueEx(key, name)
        return str(value or "").strip()
    except (OSError, ImportError, ValueError):
        return ""


def _read_env_var(name: str) -> str:
    # HKCU-first mirrors config.models._read_env_var: HKCU is the authoritative
    # location where the UI persists keys; a value inherited into the process
    # may come from a session block written before the key changed and would
    # shadow the fresh HKCU value forever. Without the flag, keep reading
    # os.environ only.
    fallback_enabled = str(os.environ.get("VIBELUTION_ENABLE_USER_ENV_FALLBACK", "") or "").strip().lower()
    if fallback_enabled in {"1", "true", "yes", "on"}:
        user_value = _read_windows_user_env_var(name)
        if user_value:
            return user_value
    return os.environ.get(name, "")


def read_persisted_user_env_var(name: str) -> str:
    """Read a persisted user-level LLM key without requiring process env inheritance."""

    env_name = validate_llm_api_key_env(name, required=False, context="api_key_env")
    if not env_name:
        return ""
    return _read_windows_user_env_var(env_name)


def collect_llm_api_key_env_names(public_config: dict | None = None) -> list[str]:
    """Collect every API-key env var name the current config can reference.

    Covers providers, model-library entries and profiles — their explicit
    ``api_key_env`` field, their ``credential_ref = "env:NAME"`` declaration
    (the schema v2 spelling, from which the runtime projection derives
    ``api_key_env``), and any nested provider override — plus the per-kind
    default env names and aliases for every provider kind present. Names the
    config cannot reference are deliberately left out: the refresh below must
    never widen what a helper process reads beyond its operator's config.
    """

    from .llm_identity import canonicalize_credential_ref
    from .models import PROVIDER_API_KEY_ENV_ALIASES, get_provider_api_key_env

    def _credential_env(source: Any) -> str:
        if not isinstance(source, dict):
            return ""
        declared = str(source.get("api_key_env") or "").strip()
        if declared:
            return declared
        credential_ref = str(source.get("credential_ref") or "").strip()
        if credential_ref.startswith("env:"):
            try:
                return canonicalize_credential_ref(credential_ref).removeprefix("env:")
            except ValueError:
                # An externally corrupted credential_ref must not break host
                # startup; validation rejects it on the write path anyway.
                return ""
        return ""

    config = public_config if isinstance(public_config, dict) else load_public_config()
    llm = config.get("llm", {}) if isinstance(config, dict) and isinstance(config.get("llm", {}), dict) else {}
    names: set[str] = set()
    kinds: set[str] = set()

    def _take_provider(source: Any) -> None:
        if not isinstance(source, dict):
            return
        env_name = _credential_env(source)
        if env_name:
            names.add(env_name)
        kind = str(source.get("kind") or "").strip().lower()
        if kind:
            kinds.add(kind)

    providers = llm.get("providers", {})
    if isinstance(providers, dict):
        for provider in providers.values():
            _take_provider(provider)
    for table in ("model_library", "profiles"):
        entries = llm.get(table, {})
        if not isinstance(entries, dict):
            continue
        for item in entries.values():
            if not isinstance(item, dict):
                continue
            env_name = _credential_env(item)
            if env_name:
                names.add(env_name)
            _take_provider(item.get("provider"))

    for kind in kinds:
        default_env = get_provider_api_key_env(kind)
        if default_env:
            names.add(default_env)
        for alias in PROVIDER_API_KEY_ENV_ALIASES.get(kind, []):
            names.add(alias)
    return sorted(names)


def refresh_llm_api_key_envs_from_user_registry(public_config: dict | None = None) -> list[str]:
    """Refresh LLM API-key env vars in ``os.environ`` from the persisted
    user-level registry (Windows ``HKCU\\Environment``).

    Launcher-spawned helper processes inherit the parent's environment
    snapshot, which can carry an API key captured before the operator saved a
    newer one from the settings page. Every key lookup prefers ``os.environ``
    over the user-registry fallback, so a restarted assistant host would keep
    authenticating with the old key forever. For each env name the current
    config can reference, a non-empty persisted value overwrites the
    inherited one; an absent persisted value leaves an explicitly provided
    env untouched. Non-Windows platforms are a no-op. Returns the refreshed
    names in sorted order.
    """

    if os.name != "nt":
        return []
    refreshed: list[str] = []
    for name in collect_llm_api_key_env_names(public_config):
        try:
            env_name = validate_llm_api_key_env(name, required=False, context="api_key_env")
        except ValueError:
            continue
        if not env_name:
            continue
        persisted = _read_windows_user_env_var(env_name)
        if persisted:
            os.environ[env_name] = persisted
            refreshed.append(env_name)
    return refreshed


def _broadcast_windows_environment_change(timeout_ms: int = 5000) -> None:
    try:
        import ctypes
    except ImportError:
        return
    hwnd_broadcast = 0xFFFF
    wm_settingchange = 0x001A
    smto_abortifhung = 0x0002
    result = ctypes.c_size_t()
    try:
        ctypes.windll.user32.SendMessageTimeoutW(
            hwnd_broadcast,
            wm_settingchange,
            0,
            "Environment",
            smto_abortifhung,
            timeout_ms,
            ctypes.byref(result),
        )
    except Exception:
        return


def _write_windows_user_env_var(name: str, value: str | None) -> None:
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        if value is None:
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass
        else:
            reg_type = winreg.REG_EXPAND_SZ if "%" in value else winreg.REG_SZ
            winreg.SetValueEx(key, name, 0, reg_type, value)
    _broadcast_windows_environment_change()


def _set_user_env_var(name: str, value: str) -> None:
    name = validate_llm_api_key_env(name, required=True)
    os.environ[name] = value
    if os.name != "nt":
        return
    _write_windows_user_env_var(name, value)


def _delete_user_env_var(name: str) -> None:
    name = validate_llm_api_key_env(name, required=False)
    if not name:
        return
    os.environ.pop(name, None)
    if os.name != "nt":
        return
    _write_windows_user_env_var(name, None)


def _model_library_details(item: dict) -> dict:
    details = {}
    for key in MODEL_LIBRARY_DETAIL_FIELDS:
        if key not in item:
            continue
        value = _coerce_model_library_detail(key, item.get(key))
        if value is not None:
            details[key] = value
    return details


def _truthy_prompt_cache_capability(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "supported", "explicit", "automatic"}
    return False


def _declares_prompt_cache_support(details: dict[str, Any]) -> bool:
    for key in ("supports_prompt_cache", "supportsPromptCache", "promptCache"):
        if key in details and _truthy_prompt_cache_capability(details.get(key)):
            return True
    capabilities = details.get("capabilities") if isinstance(details.get("capabilities"), dict) else {}
    for key in ("supports_prompt_cache", "supportsPromptCache", "promptCache"):
        if key in capabilities and _truthy_prompt_cache_capability(capabilities.get(key)):
            return True
    return False


def _is_qwen_prompt_cache_route(
    *,
    provider_kind: str,
    provider_api: str,
    model: str,
    protocol: str,
    host: str,
) -> bool:
    return (
        "qwen" in model
        or protocol.startswith("qwen_")
        or provider_api in {"qwen", "qwen-openai-compatible"}
        or (provider_kind == "aliyun" and "dashscope.aliyuncs.com" in host)
    )


def _recommended_prompt_cache_mode(provider: dict[str, Any], details: dict[str, Any] | None = None) -> str:
    provider = _public_provider_entry(provider)
    details = details if isinstance(details, dict) else {}
    provider_kind = str(provider.get("kind", "") or "").strip().lower()
    provider_api = str(provider.get("api", "") or "").strip().lower().replace("_", "-")
    compat_mode = str(provider.get("compat_mode", "") or "").strip().lower().replace("-", "_")
    transport = str(details.get("transport", "") or "").strip().lower()
    model = str(details.get("model", "") or "").strip().lower()
    protocol = str(details.get("protocol", "") or "").strip().lower()
    base_url = str(provider.get("base_url", "") or "").strip()
    host = base_url.lower()
    localish = provider_kind in {"local", "ollama", "llamacpp"} or is_llm_local_network_base_url(base_url)
    is_qwen = _is_qwen_prompt_cache_route(
        provider_kind=provider_kind,
        provider_api=provider_api,
        model=model,
        protocol=protocol,
        host=host,
    )

    if localish:
        if is_qwen and _declares_prompt_cache_support(details):
            return "explicit_cache_control"
        return ""

    if provider_kind == "anthropic" and compat_mode not in {"openai", "openai_compatible"}:
        return "explicit_cache_control"
    if is_qwen and provider_kind == "aliyun":
        return "explicit_cache_control"
    # DeepSeek Context Caching is automatic server-side; declare capability only.
    if provider_kind == "deepseek" or "api.deepseek.com" in host:
        return "automatic"
    if (
        provider_kind in {"openai", "relay"}
        or (provider_kind == "openai_compatible" and compat_mode in {"openai", "openai_compatible"})
        or (
            provider_kind in {"openai", "relay", "openai_compatible"}
            and (provider_api in {"openai-responses", "responses"} or transport == "responses")
        )
    ):
        return "automatic"
    return ""


def _with_prompt_cache_default(
    provider: dict[str, Any],
    details: dict[str, Any] | None = None,
    *,
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    merged = _model_library_details(existing or {})
    merged.update(_model_library_details(details or {}))
    if "prompt_cache" not in merged:
        recommendation_details = {}
        if isinstance(existing, dict):
            recommendation_details.update(existing)
        if isinstance(details, dict):
            recommendation_details.update(details)
        recommendation_details.update(merged)
        mode = _recommended_prompt_cache_mode(provider, recommendation_details)
        if mode:
            merged["prompt_cache"] = {"mode": mode}
    return merged


def _ensure_model_library_prompt_cache_defaults(public_config: dict) -> dict:
    updated = copy.deepcopy(public_config)
    llm = updated.get("llm", {})
    if not isinstance(llm, dict):
        return updated
    model_library = llm.get("model_library", {})
    if not isinstance(model_library, dict):
        return updated
    for item in model_library.values():
        if not isinstance(item, dict) or "prompt_cache" in item:
            continue
        provider = _owner_provider(item)
        if not provider:
            continue
        mode = _recommended_prompt_cache_mode(provider, item)
        if mode:
            item["prompt_cache"] = {"mode": mode}
    return updated


def _provider_kind(provider: dict[str, Any]) -> str:
    return str(provider.get("kind", "")).strip() or "provider"


def _resolve_public_provider_input(public_config: dict, provider_input: Any, fallback: Any = None) -> dict[str, Any]:
    if isinstance(provider_input, dict):
        provider = _public_provider_entry(provider_input)
        if provider:
            return provider

    token = str(provider_input or "").strip()
    if token:
        llm = public_config.get("llm", {})
        providers = llm.get("providers", {}) if isinstance(llm, dict) else {}
        if isinstance(providers, dict) and token in providers:
            provider = _public_provider_entry(providers.get(token))
            if provider:
                return provider
        raise ValueError(f"unknown LLM provider: {token}")

    provider = _public_provider_entry(fallback)
    if provider:
        return provider
    raise ValueError("provider is required")


def _model_library_entry(provider: dict[str, Any], model: str, label: str, details: dict | None = None) -> dict:
    entry = {
        "provider": _public_provider_entry(provider),
        "model": model,
        "label": label or model,
    }
    entry.update(_with_prompt_cache_default(provider, {**(details or {}), "model": model}))
    return entry


def _llm_model_preset_category(preset: dict[str, Any]) -> str:
    explicit = str(preset.get("category", "") or "").strip().lower()
    if explicit:
        return explicit
    provider = preset.get("provider", {})
    provider = provider if isinstance(provider, dict) else {}
    kind = str(provider.get("kind", "") or "").strip().lower()
    base_url = str(provider.get("base_url", "") or "").strip().lower()
    if kind in {"local", "ollama", "llamacpp"} or is_llm_local_network_base_url(base_url):
        return "local"
    if kind == "relay":
        return "relay"
    if kind == "openai_compatible":
        return "openai_compatible"
    return "official"


def list_llm_model_preset_options() -> list[dict[str, object]]:
    return [
        {
            "preset_id": preset_id,
            "label": str(preset["label"]),
            "category": _llm_model_preset_category(preset),
            "provider_id": str(preset["provider_id"]),
            "model_id": str(preset["model_id"]),
            "provider": copy.deepcopy(preset["provider"]),
            "model": copy.deepcopy(preset["model"]),
        }
        for preset_id, preset in LLM_MODEL_PRESETS.items()
    ]


def _llm_provider_vendor_id(provider_id: str, provider: dict[str, Any]) -> str:
    kind = str(provider.get("kind", "") or "").strip().lower()
    if kind:
        return kind.replace("-", "_")
    token = provider_id.split("_", 1)[0].strip().lower()
    return token or "provider"


def _llm_provider_vendor_label(provider_id: str, provider: dict[str, Any]) -> str:
    vendor_id = _llm_provider_vendor_id(provider_id, provider)
    if vendor_id in LLM_PROVIDER_VENDOR_LABELS:
        return LLM_PROVIDER_VENDOR_LABELS[vendor_id]
    return vendor_id.replace("_", " ").title()


def _llm_provider_template_label(provider_id: str, preset: dict[str, Any]) -> str:
    if provider_id in LLM_PROVIDER_TEMPLATE_LABELS:
        return LLM_PROVIDER_TEMPLATE_LABELS[provider_id]
    provider = preset.get("provider", {})
    provider = provider if isinstance(provider, dict) else {}
    base_url = str(provider.get("base_url", "") or "").strip()
    if base_url:
        return base_url.removeprefix("https://").removeprefix("http://").rstrip("/")
    return str(preset.get("label") or provider_id or "Provider template")


def list_llm_provider_preset_options() -> list[dict[str, object]]:
    options: list[dict[str, object]] = []
    seen: set[str] = set()
    for preset_id, preset in LLM_MODEL_PRESETS.items():
        provider = copy.deepcopy(preset.get("provider", {}))
        if not isinstance(provider, dict):
            continue
        model = copy.deepcopy(preset.get("model", {}))
        model = model if isinstance(model, dict) else {}
        provider_id = str(preset.get("provider_id") or "").strip() or str(preset_id)
        if provider_id in seen:
            continue
        seen.add(provider_id)
        vendor_id = _llm_provider_vendor_id(provider_id, provider)
        options.append(
            {
                "provider_preset_id": provider_id,
                "label": _llm_provider_template_label(provider_id, preset),
                "vendor_id": vendor_id,
                "vendor_label": _llm_provider_vendor_label(provider_id, provider),
                "category": _llm_model_preset_category(preset),
                "provider_id": provider_id,
                "source_preset_id": str(preset_id),
                "provider": normalize_provider_preset(provider, model),
                "default_model": copy.deepcopy(preset.get("model", {})),
            }
        )
    return options


def list_llm_provider_options(public_config: dict) -> list[dict[str, object]]:
    llm = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    providers = llm.get("providers", {}) if isinstance(llm, dict) else {}
    if int(llm.get("schema_version") or 2) != 2 or not isinstance(providers, dict):
        return []
    options: list[dict[str, object]] = []
    for provider_id, provider in sorted(providers.items()):
        if not isinstance(provider, dict):
            continue
        credential_ref = str(provider.get("credential_ref") or "none")
        resolution = resolve_credential_ref(credential_ref)
        deployment = provider.get("deployment", {})
        deployment = deployment if isinstance(deployment, dict) else {}
        protocols = provider.get("protocols", {})
        protocols = protocols if isinstance(protocols, dict) else {}
        models = provider.get("models", {})
        raw_context_window = provider.get("context_window")
        context_window: int | None
        try:
            parsed_window = int(raw_context_window) if raw_context_window not in (None, "") else 0
            context_window = parsed_window if parsed_window > 0 else None
        except Exception:
            context_window = None
        options.append(
            {
                "provider_id": str(provider_id),
                "label": str(provider.get("label") or provider_id),
                "service_class": str(provider.get("service_class") or ""),
                "vendor": str(provider.get("vendor") or "custom"),
                "driver": str(provider.get("driver") or "openai"),
                "runtime_framework": str(deployment.get("runtime_framework") or ""),
                "artifact_path": str(deployment.get("artifact_path") or ""),
                "base_url": str(provider.get("base_url") or ""),
                "credential_state": resolution.state,
                "context_window": context_window,
                "default_protocol": str(protocols.get("default") or ""),
                "pinned_count": len(models) if isinstance(models, dict) else 0,
                # Row-level enable switch: only an explicit `enabled = true`
                # opts in; legacy configs without the key read as disabled.
                "enabled": provider.get("enabled") is True,
            }
        )
    return options


def apply_llm_model_preset(
    public_config: dict,
    preset_id: str,
    model_id: str = "",
    provider_id: Any = "",
    model: str = "",
    label: str = "",
    details: dict | None = None,
    api_key_env: str = "",
) -> dict:
    _require_v1_model_library_write(public_config)
    preset_id = (preset_id or "").strip()
    if preset_id not in LLM_MODEL_PRESETS:
        raise ValueError(f"unknown LLM model preset: {preset_id}")

    preset = LLM_MODEL_PRESETS[preset_id]
    resolved_model_id = (model_id or "").strip()
    if not resolved_model_id and preset_id not in {"custom_openai_compatible_relay", "custom_relay_responses"}:
        resolved_model_id = str(preset["model_id"]).strip()
    resolved_provider = _resolve_public_provider_input(public_config, provider_id, fallback=preset["provider"])
    validate_llm_provider_target(resolved_provider, context="llm.model_library")
    model_defaults = copy.deepcopy(preset["model"])
    model_defaults.update(_model_library_details(details or {}))
    resolved_model = (model or str(model_defaults.get("model", ""))).strip()
    resolved_label = (label or str(model_defaults.get("label", "")) or resolved_model).strip()
    if not resolved_model:
        raise ValueError("model is required")

    updated = copy.deepcopy(public_config)
    llm = updated.setdefault("llm", {})
    model_library = llm.setdefault("model_library", {})
    if not isinstance(model_library, dict):
        raise ValueError("llm.model_library must be an object")
    if not resolved_model_id:
        provider_label = "" if preset_id in {"custom_openai_compatible_relay", "custom_relay_responses"} else str(preset.get("provider_id") or "").strip()
        resolved_model_id = _model_library_id(provider_label or resolved_label, resolved_model)
        resolved_model_id = _unique_model_library_id(model_library, resolved_model_id)
    elif resolved_model_id in model_library:
        raise ValueError(f"LLM model already exists: {resolved_model_id}")

    model_defaults["model"] = resolved_model
    model_defaults["label"] = resolved_label
    entry = _model_library_entry(resolved_provider, resolved_model, resolved_label, model_defaults)
    entry["api_key_env"] = _canonical_model_api_key_env(resolved_model_id)
    model_library[resolved_model_id] = entry
    _validate_mutated_public_payload(updated)
    return updated


def _require_v1_model_library_write(public_config: dict) -> None:
    llm = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    if isinstance(llm, dict) and int(llm.get("schema_version") or 2) == 2:
        raise ValueError(SCHEMA_V2_LEGACY_MODEL_WRITE_ERROR)


def list_llm_model_options(public_config: dict) -> list[dict[str, object]]:
    llm = public_config.get("llm", {})
    profiles = llm.get("profiles", {}) if isinstance(llm, dict) else {}
    model_library = llm.get("model_library", {}) if isinstance(llm, dict) else {}
    options: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()

    if isinstance(llm, dict) and int(llm.get("schema_version") or 2) == 2:
        providers = llm.get("providers", {})
        if isinstance(providers, dict):
            for provider_id, raw_provider in providers.items():
                if not isinstance(raw_provider, dict):
                    continue
                raw_models = raw_provider.get("models", {})
                if not isinstance(raw_models, dict):
                    continue
                credential_ref = str(raw_provider.get("credential_ref") or "").strip()
                service_class = str(raw_provider.get("service_class") or "").strip()
                requires_credential = bool(
                    raw_provider.get("requires_credential")
                    if "requires_credential" in raw_provider
                    else credential_ref not in {"", "none"} and service_class not in {"local_runtime", "self_hosted"}
                )
                provider = {
                    **{
                        field: copy.deepcopy(raw_provider.get(field))
                        for field in _V2_MODEL_OPTION_PROVIDER_FIELDS
                        if field in raw_provider
                    },
                    "id": str(provider_id),
                    "provider_id": str(provider_id),
                    "label": str(raw_provider.get("label") or provider_id),
                    "service_class": service_class,
                    "credential_ref": credential_ref,
                    "requires_api_key": bool(raw_provider.get("requires_api_key", requires_credential)),
                    "requires_credential": requires_credential,
                }
                for field, allowed_fields in _V2_MODEL_OPTION_PROVIDER_OBJECT_FIELDS.items():
                    value = raw_provider.get(field)
                    if isinstance(value, dict):
                        provider[field] = {key: copy.deepcopy(value[key]) for key in allowed_fields if key in value}
                protocols = raw_provider.get("protocols") if isinstance(raw_provider.get("protocols"), dict) else {}
                for model_key, raw_model in raw_models.items():
                    if not isinstance(raw_model, dict) or raw_model.get("enabled", True) is False:
                        continue
                    model = str(raw_model.get("upstream_id") or "").strip()
                    if not model:
                        continue
                    defaults = raw_model.get("defaults") if isinstance(raw_model.get("defaults"), dict) else {}
                    # Surface protocol-default reasoning for OpenAI Responses pins so Agent
                    # create/edit pickers show 思考强度 even when pin defaults were never written.
                    from config.llm_projection import _default_v2_reasoning_effort_defaults

                    reasoning_defaults = _default_v2_reasoning_effort_defaults(
                        raw_provider, raw_model, defaults
                    )
                    effective_defaults = copy.deepcopy(defaults)
                    if reasoning_defaults:
                        for key, value in reasoning_defaults.items():
                            effective_defaults.setdefault(key, value)
                    details_source = {
                        **copy.deepcopy(raw_model),
                        **effective_defaults,
                    }
                    compatibility = raw_model.get("compatibility")
                    if isinstance(compatibility, dict):
                        details_source["compat"] = copy.deepcopy(compatibility)
                    details = _model_library_details(details_source)
                    if isinstance(raw_model.get("capabilities"), dict):
                        details["capabilities"] = copy.deepcopy(raw_model["capabilities"])
                    model_ref = make_model_ref(str(provider_id), str(model_key))
                    options.append(
                        {
                            "model_id": model_ref,
                            "source": "provider_model",
                            "provider": provider,
                            "provider_id": str(provider_id),
                            "contextWindow": resolve_llm_model_context_window(details_source, provider),
                            "provider_kind": (
                                service_class
                                or str(raw_provider.get("driver") or "").strip()
                                or _provider_kind(provider)
                            ),
                            "provider_api": str(provider.get("api") or "").strip().lower().replace("_", "-"),
                            "model": model,
                            "label": str(raw_model.get("label") or model).strip() or model,
                            "details": details,
                            "transport": str(raw_model.get("wire_protocol") or protocols.get("default") or "").strip().lower(),
                            "protocol": str(raw_model.get("model_protocol") or "").strip().lower(),
                            "compat": copy.deepcopy(compatibility) if isinstance(compatibility, dict) else {},
                            "api_key_env": str(defaults.get("api_key_env") or raw_provider.get("api_key_env") or "").strip(),
                            "api_key_configured": False,
                        }
                    )
                    seen.add((_provider_fingerprint(provider), model))

    if isinstance(model_library, dict):
        for model_id, item in model_library.items():
            if not isinstance(item, dict):
                continue
            provider = _owner_provider(item)
            model = str(item.get("model", "")).strip()
            if not provider or not model:
                continue
            key = (_provider_fingerprint(provider), model)
            label = str(item.get("label", "")).strip() or model
            options.append(
                {
                    "model_id": str(model_id),
                    "source": "model_library",
                    "provider": provider,
                    "contextWindow": resolve_llm_model_context_window(item, provider),
                    "provider_kind": _provider_kind(provider),
                    "provider_api": str(provider.get("api", "") or "").strip().lower().replace("_", "-"),
                    "model": model,
                    "label": label,
                    "details": _model_library_details(item),
                    "protocol": str(item.get("protocol", "") or "").strip().lower(),
                    "compat": copy.deepcopy(item.get("compat", {})) if isinstance(item.get("compat"), dict) else {},
                    "api_key_env": str(item.get("api_key_env", "")).strip(),
                    "api_key_configured": bool(_read_env_var(str(item.get("api_key_env", "")).strip())),
                }
            )
            seen.add(key)

    if isinstance(profiles, dict):
        for profile in profiles.values():
            if not isinstance(profile, dict):
                continue
            provider = _owner_provider(profile)
            model = str(profile.get("model", "")).strip()
            if not provider or not model:
                continue
            key = (_provider_fingerprint(provider), model)
            if key in seen:
                continue
            provider_kind = _provider_kind(provider)
            preset_model_id = _matching_model_preset_id(provider, model, _model_library_details(profile))
            if preset_model_id and preset_model_id in model_library:
                continue
            generated_model_id = _generated_model_id(provider, model)
            generated_api_key_env = _canonical_model_api_key_env(generated_model_id)
            options.append(
                {
                    "model_id": generated_model_id,
                    "source": "profile",
                    "provider": provider,
                    "contextWindow": resolve_llm_model_context_window(profile, provider),
                    "provider_kind": provider_kind,
                    "provider_api": str(provider.get("api", "") or "").strip().lower().replace("_", "-"),
                    "model": model,
                    "label": model,
                    "details": _model_library_details(profile),
                    "protocol": str(profile.get("protocol", "") or "").strip().lower(),
                    "compat": copy.deepcopy(profile.get("compat", {})) if isinstance(profile.get("compat"), dict) else {},
                    "api_key_env": generated_api_key_env,
                    "api_key_configured": bool(_read_env_var(generated_api_key_env)),
                }
            )
            seen.add(key)
    return options


def add_llm_model(
    public_config: dict,
    model_id: str,
    provider_id: Any,
    model: str,
    label: str = "",
    details: dict | None = None,
    api_key_env: str = "",
) -> dict:
    _require_v1_model_library_write(public_config)
    model_id = (model_id or "").strip()
    model = (model or "").strip()
    label = (label or "").strip()
    if not model:
        raise ValueError("model is required")

    provider = _resolve_public_provider_input(public_config, provider_id)
    validate_llm_provider_target(provider, context="llm.model_library")
    updated = copy.deepcopy(public_config)
    llm = updated.setdefault("llm", {})
    model_library = llm.setdefault("model_library", {})
    if not isinstance(model_library, dict):
        raise ValueError("llm.model_library must be an object")
    if not model_id:
        provider_label = str(provider.get("kind") or "").strip()
        model_id = _model_library_id(label or provider_label, model)
        model_id = _unique_model_library_id(model_library, model_id)
    elif model_id in model_library:
        raise ValueError(f"LLM model already exists: {model_id}")
    entry = _model_library_entry(provider, model, label or model, details)
    entry["api_key_env"] = _canonical_model_api_key_env(model_id)
    model_library[model_id] = entry
    _validate_mutated_public_payload(updated)
    return updated


def update_llm_model(
    public_config: dict,
    model_id: str,
    provider_id: Any,
    model: str,
    label: str = "",
    details: dict | None = None,
    api_key_env: str = "",
) -> dict:
    _require_v1_model_library_write(public_config)
    model_id = (model_id or "").strip()
    model = (model or "").strip()
    label = (label or "").strip()
    if not model_id:
        raise ValueError("model_id is required")
    if not model:
        raise ValueError("model is required")

    updated = copy.deepcopy(public_config)
    llm = updated.setdefault("llm", {})
    model_library = llm.setdefault("model_library", {})
    if not isinstance(model_library, dict):
        raise ValueError("llm.model_library must be an object")
    existing = model_library.get(model_id, {}) if isinstance(model_library.get(model_id, {}), dict) else {}
    if not existing:
        raise ValueError(f"unknown LLM model: {model_id}")
    provider = _resolve_public_provider_input(updated, provider_id, fallback=existing.get("provider"))
    validate_llm_provider_target(provider, context="llm.model_library")
    incoming_details = details if isinstance(details, dict) else {}
    existing_details = existing
    existing_provider = _owner_provider(existing)
    route_changed = (
        str(existing.get("model", "") or "").strip() != str(model or "").strip()
        or (
            bool(existing_provider or provider)
            and _provider_fingerprint(existing_provider) != _provider_fingerprint(provider)
        )
    )
    if route_changed and "prompt_cache" not in incoming_details:
        existing_details = {key: value for key, value in existing.items() if key != "prompt_cache"}
    merged_details = _with_prompt_cache_default(provider, {**incoming_details, "model": model}, existing=existing_details)
    entry = _model_library_entry(provider, model, label or model, merged_details)
    entry["api_key_env"] = _canonical_model_api_key_env(model_id)
    model_library[model_id] = entry
    _validate_mutated_public_payload(updated)
    return updated


def delete_llm_model(public_config: dict, model_id: str) -> dict:
    _require_v1_model_library_write(public_config)
    updated = copy.deepcopy(public_config)
    llm = updated.setdefault("llm", {})
    reference = _resolve_model_reference(updated, model_id)
    model_library = llm.get("model_library", {})
    if isinstance(model_library, dict) and reference.get("source") == "model_library":
        model_library.pop(model_id, None)
    elif not isinstance(model_library, dict):
        llm["model_library"] = {}
    return updated


def set_llm_model_api_key(public_config: dict, model_id: str, api_key: str) -> str:
    llm = public_config.get("llm", {})
    model_library = llm.get("model_library", {}) if isinstance(llm, dict) else {}
    item = model_library.get(model_id, {}) if isinstance(model_library, dict) else {}
    if not isinstance(item, dict):
        raise ValueError(f"unknown LLM model: {model_id}")
    api_key_env = validate_llm_api_key_env(
        str(item.get("api_key_env") or _default_model_api_key_env(model_id)).strip(),
        required=True,
    )
    item["api_key_env"] = api_key_env
    _set_user_env_var(api_key_env, api_key)
    return api_key_env


def clear_llm_model_api_key(public_config: dict, model_id: str) -> str:
    llm = public_config.get("llm", {})
    model_library = llm.get("model_library", {}) if isinstance(llm, dict) else {}
    item = model_library.get(model_id, {}) if isinstance(model_library, dict) else {}
    if not isinstance(item, dict):
        raise ValueError(f"unknown LLM model: {model_id}")
    api_key_env = validate_llm_api_key_env(
        str(item.get("api_key_env") or _default_model_api_key_env(model_id)).strip(),
        required=True,
    )
    item["api_key_env"] = api_key_env
    _delete_user_env_var(api_key_env)
    return api_key_env


def _append_unique(items: list[str], value: str) -> None:
    if value and value not in items:
        items.append(value)


def _route_transport(item: dict[str, Any]) -> str:
    return str(item.get("transport") or "chat_completions").strip().lower() or "chat_completions"


def _provider_host(provider: dict[str, Any]) -> str:
    try:
        from urllib.parse import urlparse

        return (urlparse(str(provider.get("base_url") or "")).hostname or "").strip().lower()
    except Exception:
        return ""


def _inspect_llm_route_consistency(public_config: dict, effective: AppConfig, diagnosis: dict[str, Any]) -> None:
    warnings = diagnosis.setdefault("warnings", [])
    suggested_actions = diagnosis.setdefault("suggested_actions", [])
    llm = public_config.get("llm", {}) if isinstance(public_config, dict) else {}
    model_library = llm.get("model_library", {}) if isinstance(llm, dict) else {}
    if not isinstance(model_library, dict):
        return

    relay_routes: dict[tuple[str, str], str] = {}
    for model_id, item in model_library.items():
        if not isinstance(item, dict):
            continue
        provider = _owner_provider(item)
        model = str(item.get("model") or "").strip()
        if not provider or not model:
            continue
        kind = str(provider.get("kind") or "").strip().lower()
        transport = _route_transport(item)
        host = _provider_host(provider)
        if kind == "relay" and transport != "responses":
            _append_unique(
                warnings,
                f"模型库 {model_id} 使用 relay provider 但 transport={transport}；Relay 路线建议使用 responses，避免测试通过但真实对话断流。",
            )
            _append_unique(
                suggested_actions,
                f"检查模型库 {model_id}：如果它是 Vibelution Relay，请改为 transport=responses；如果只是普通 OpenAI 兼容 API，请把服务商类型改为 openai_compatible。",
            )
        if kind == "relay" and transport == "responses":
            relay_routes[(host, model)] = str(model_id)

    for profile_id, profile in effective.llm.profiles.items():
        provider = effective.llm.get_provider(profile.provider_id)
        kind = str(provider.kind or "").strip().lower()
        transport = str(profile.transport or "chat_completions").strip().lower()
        host = _provider_host(
            {
                "base_url": provider.base_url,
            }
        )
        model = str(profile.model or "").strip()
        relay_model_id = relay_routes.get((host, model))
        if relay_model_id and kind == "openai_compatible" and transport == "chat_completions":
            _append_unique(
                warnings,
                f"任务模型 {profile_id} 当前走 openai_compatible/chat_completions，但同一 host/model 已有 Relay Responses 模型 {relay_model_id}；这容易出现连接测试通过、对话流式失败。",
            )
            _append_unique(
                suggested_actions,
                f"把任务模型 {profile_id} 绑定到 {relay_model_id}，或明确保留 OpenAI 兼容路线并接受 chat_completions 风险。",
            )


def _find_profile_id_for_provider(public_config: dict, provider_id: str) -> str:
    effective = build_effective_from_public_payload(public_config)
    for profile_id, profile in effective.llm.profiles.items():
        if effective.llm.get_provider(profile.provider_id).provider_id == provider_id:
            return str(profile_id)
    raise ValueError(f"no LLM profile uses provider: {provider_id}")


def add_llm_profile(
    public_config: dict,
    profile_id: str,
    provider_id: Any = "",
    model: str = "",
    *,
    source_profile_id: str = "primary",
    model_id: str = "",
) -> dict:
    profile_id = (profile_id or "").strip()
    model = (model or "").strip()
    if not profile_id:
        raise ValueError("profile_id is required")

    updated = copy.deepcopy(public_config)
    llm = updated.setdefault("llm", {})
    profiles = llm.setdefault("profiles", {})
    if not isinstance(profiles, dict):
        raise ValueError("llm.profiles must be an object")
    if profile_id in profiles:
        raise ValueError(f"LLM profile already exists: {profile_id}")

    source_id = (source_profile_id or "").strip() or ("primary" if "primary" in profiles else next(iter(profiles), ""))
    source_profile = profiles.get(source_id, {}) if isinstance(profiles.get(source_id, {}), dict) else {}
    new_profile = copy.deepcopy(source_profile)
    if model_id:
        selected_option = next(
            (item for item in list_llm_model_options(updated) if str(item.get("model_id")) == model_id),
            None,
        )
        if not selected_option:
            raise ValueError(f"unknown LLM model: {model_id}")
        new_profile = {
            "model_ref": str(selected_option.get("model_id", "")).strip(),
            "overrides": {},
        }
    else:
        if not model:
            raise ValueError("model is required")
        new_profile["provider"] = _resolve_public_provider_input(updated, provider_id, fallback=source_profile.get("provider"))
        validate_llm_provider_target(new_profile["provider"], context="llm.profiles.provider")
        new_profile["model"] = model
    profiles[profile_id] = new_profile
    _validate_mutated_public_payload(updated)
    return updated


def _probe_llm_http(provider, profile, api_key: str | None = None) -> dict:
    if provider.requires_api_key and not api_key:
        return {"ok": False, "message": f"missing API key for provider `{provider.provider_id}`"}
    if not provider.requires_api_key:
        api_key = None
    if not provider.base_url:
        return {"ok": False, "message": f"missing base_url for provider `{provider.provider_id}`"}
    try:
        validate_llm_provider_target(provider, context="probe", resolve_dns=True)
    except ValueError as exc:
        return {"ok": False, "message": str(exc)}

    base_url = provider.base_url.rstrip("/")
    kind = str(getattr(provider, "kind", "") or "").strip().lower()
    compat_mode = str(getattr(provider, "compat_mode", "") or "").strip().lower()
    if kind == "anthropic" and compat_mode != "openai":
        root = base_url[:-3] if base_url.endswith("/v1") else base_url
        url = f"{root}/v1/messages"
        payload = {
            "model": profile.model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1,
            "stream": False,
        }
        try:
            from core.llm.adapters import get_provider_adapter

            payload.update(get_provider_adapter(provider, profile).payload_sampling_parameters())
        except Exception:
            pass
        headers = {
            "Content-Type": "application/json",
            "anthropic-version": "2023-06-01",
        }
        if api_key:
            headers["x-api-key"] = api_key
    else:
        url = f"{base_url}/chat/completions"
        payload = {
            "model": profile.model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1,
            "stream": False,
        }
        try:
            from core.llm.adapters import get_provider_adapter

            payload.update(get_provider_adapter(provider, profile).payload_sampling_parameters())
        except Exception:
            payload["temperature"] = 0
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        timeout = coerce_llm_runtime_probe_timeout(provider, profile.connect_timeout, profile.timeout)
        opener = urllib.request.build_opener(_NoRedirectHandler)
        with opener.open(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if 200 <= status < 300:
                return {"ok": True, "message": f"connected to {profile.model}"}
            return {"ok": False, "message": f"HTTP {status}"}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "message": f"HTTP {exc.code}: {exc.reason}"}
    except Exception as exc:
        return {"ok": False, "message": redact_llm_probe_error(str(exc), api_key=api_key)}


def _probe_llm_runtime(provider, profile, api_key: str | None = None) -> dict:
    subscription = is_subscription_provider(provider)
    if provider.requires_api_key and not api_key and not subscription:
        return {"ok": False, "message": f"missing API key for provider `{provider.provider_id}`"}
    if subscription or not provider.requires_api_key:
        api_key = None
    if not provider.base_url:
        return {"ok": False, "message": f"missing base_url for provider `{provider.provider_id}`"}
    try:
        validate_llm_provider_target(provider, context="probe", resolve_dns=True)
    except ValueError as exc:
        return {"ok": False, "message": str(exc)}

    try:
        from core.llm.client import (
            LLMClient,
            _default_anthropic_native_backend,
            _default_completion_backend,
            _default_responses_backend,
        )
        from core.llm.errors import LLMError
        from core.llm.chatgpt_subscription.errors import ChatGPTSubscriptionError
    except Exception:
        if subscription:
            return {"ok": False, "message": "ChatGPT OAuth transport is unavailable", "error_category": "configuration_error"}
        return _probe_llm_http(provider, profile, api_key)

    probe_timeout = coerce_llm_runtime_probe_timeout(provider, profile.connect_timeout, profile.timeout)
    # 非最小预算不足以判活即可：1-token 预算下任何多于一个 token 的正常回复
    # （含未声明 reasoning_state_field 的 thinking 模型的开场思考）都会以
    # finish_reason=length 收场，把可用 provider 误报成截断失败。32 让正常
    # ping 回复（"OK"/"pong" 级）稳定落地；显式 reasoning 模型仍走下方 2048。
    probe_max_output_tokens = 32
    if (
        str(getattr(profile, "contract", "") or "").strip().lower() == "reasoning_chat"
        or str(getattr(profile, "reasoning_state_field", "") or "").strip()
    ):
        probe_max_output_tokens = 2048
    # streaming 跟随 profile 原值：SSE-only 上游对 stream:false 直接 400，强制
    # 关流会把可用 provider 误报成探测失败。探测与 chat 必须走同一形态。
    try:
        probe_profile = profile.model_copy(
            update={
                "max_output_tokens": probe_max_output_tokens,
                "timeout": probe_timeout,
                "connect_timeout": min(int(getattr(profile, "connect_timeout", probe_timeout) or probe_timeout), probe_timeout),
                "retry_policy": RetryPolicyConfig(max_attempts=1, backoff_base_seconds=0.1),
            }
        )
    except AttributeError:
        probe_profile = copy.deepcopy(profile)
        probe_profile.max_output_tokens = probe_max_output_tokens
        probe_profile.timeout = probe_timeout
        probe_profile.connect_timeout = min(int(getattr(profile, "connect_timeout", probe_timeout) or probe_timeout), probe_timeout)
        probe_profile.retry_policy = RetryPolicyConfig(max_attempts=1, backoff_base_seconds=0.1)

    class _ProbeConfig:
        def _probe_model_library_entry(self, probe_target_profile):
            details = _model_library_details(getattr(probe_target_profile, "model_extra", {}) or {})
            return (
                str(getattr(probe_target_profile, "model_ref", "") or "probe_model"),
                {
                    **details,
                    "model": probe_target_profile.model,
                    "provider_id": probe_target_profile.provider_id,
                },
            )

        llm = type(
            "_ProbeLlm",
            (),
            {
                "get_role_profile_id": lambda self, role="primary": profile.profile_id,
                "get_profile": lambda self, profile_id=None, role="primary": probe_profile,
                "get_provider": lambda self, provider_id=None, role="primary": provider,
                "get_model_library_entry_for_profile": lambda self, probe_target_profile: _ProbeConfig._probe_model_library_entry(
                    self,
                    probe_target_profile,
                ),
            },
        )()

        def get_api_key_for_profile(self, profile_id=None, role="primary"):
            return api_key

    captured_payload: dict[str, Any] = {}

    def call_responses(payload: dict[str, Any]) -> Any:
        try:
            return _default_responses_backend(payload)
        except ChatGPTSubscriptionError as exc:
            category = {
                "signed_out": "missing_credential", "reauth_required": "auth_error", "permission_missing": "auth_error",
                "network": "network_error", "timeout": "timeout", "rate_limited": "rate_limit",
                "upstream_unavailable": "server_error", "busy": "probe_busy",
            }.get(exc.code, "configuration_error")
            raise LLMError(category, exc.message, retryable=False) from None

    def real_backend(payload: dict[str, Any]) -> dict[str, Any]:
        max_output_tokens = payload.get("max_output_tokens")
        max_tokens = payload.get("max_tokens") if "max_tokens" in payload else max_output_tokens
        captured_payload.update(
            {
                "model": payload.get("model"),
                "base_url": payload.get("base_url"),
                "stream": payload.get("stream"),
                "max_tokens": max_tokens,
                "max_output_tokens": max_output_tokens,
                "timeout": payload.get("timeout"),
            }
        )
        if "input" in payload and "messages" not in payload:
            return call_responses(payload)
        return _default_completion_backend({**payload, "num_retries": 0})

    def native_anthropic_backend(payload: dict[str, Any]) -> dict[str, Any]:
        # anthropic_messages_native provider 必须保留 client 的 native 分派路径
        # （与 chat 一致）。若让它落到 real_backend → litellm completion，native
        # 形态的 base_url（含 /v1/messages）会被按 chat_completions 拼错，探测
        # 对这类 provider 必假阴性。这里只做捕获再委托默认 native backend。
        max_output_tokens = payload.get("max_output_tokens")
        max_tokens = payload.get("max_tokens") if "max_tokens" in payload else max_output_tokens
        captured_payload.update(
            {
                "model": payload.get("model"),
                "base_url": payload.get("base_url"),
                "stream": payload.get("stream"),
                "max_tokens": max_tokens,
                "max_output_tokens": max_output_tokens,
                "timeout": payload.get("timeout"),
            }
        )
        return _default_anthropic_native_backend(payload)

    try:
        client = LLMClient(
            config=_ProbeConfig(),
            profile_id=profile.profile_id,
            backend=real_backend,
            anthropic_backend=native_anthropic_backend,
        )
        probe_context = LLMInvocationContext(
            surface="config_runtime_probe",
            run_kind="non_conversation_probe",
            agent_id="public_config",
            llm_slot="dialogue",
            model_id=str(getattr(profile, "model_ref", "") or getattr(profile, "model", "")),
            cache_scope="config_probe",
            cache_partition=f"config-runtime-probe-{profile.profile_id}",
            prompt_purpose="provider_ping",
            conversation_bound=False,
        )
        if bool(getattr(probe_profile, "streaming", False)):
            # SSE-only 上游对 stream:false 直接 400：streaming profile 必须走与
            # chat 相同的流式分派（client.stream），否则探测必假阴性。探测预算
            # 很小，排空整个流即可。
            from core.llm.invocation import stream_llm

            outcome = None
            for chunk in stream_llm(
                client,
                [{"role": "user", "content": "ping"}],
                tools=[],
                context=probe_context,
                metadata={"disableAutomaticRetries": True},
            ):
                outcome = chunk.additional_kwargs.get("turn_outcome", outcome)
        else:
            response = invoke_llm(
                client,
                [{"role": "user", "content": "ping"}],
                tools=[],
                context=probe_context,
                metadata={"disableAutomaticRetries": True},
            )
            outcome = response.additional_kwargs.get("turn_outcome")
        completed_text = bool(outcome is not None and outcome.kind == "final_answer" and outcome.final_text.strip())
        if subscription and not completed_text:
            return {"ok": False, "message": "probe did not receive a completed text answer", "error_category": "incomplete_response"}
    except LLMError as exc:
        return {
            "ok": False,
            "message": redact_llm_probe_error(str(exc), api_key=api_key),
            "error_category": exc.category,
            "http_status": exc.details.get("httpStatus"),
        }
    except Exception as exc:
        return {"ok": False, "message": redact_llm_probe_error(str(exc), api_key=api_key)}

    return {
        "ok": True,
        "message": f"provider responded from {profile.model}",
        "runtime_route": captured_payload.get("model", ""),
        "probe": "runtime_provider",
        "completed_text": completed_text,
        "stream": bool(captured_payload.get("stream")),
        "max_tokens": captured_payload.get("max_tokens"),
        "max_output_tokens": captured_payload.get("max_output_tokens"),
        "transport": profile.transport,
    }


def test_llm_connection(public_config: dict, profile_id: str | None = None) -> dict:
    validate_llm_public_config(public_config)
    effective = build_effective_from_public_payload(public_config)
    profile = effective.llm.get_profile(profile_id=profile_id) if profile_id else effective.llm.get_profile(role="primary")
    provider = effective.llm.get_provider(profile.provider_id)
    api_key = None if is_subscription_provider(provider) else effective.get_api_key_for_profile(profile_id=profile.profile_id)
    api_key_source = effective.llm.get_api_key_source_label_for_profile(profile_id=profile.profile_id)
    if not provider.requires_api_key:
        api_key = None
        api_key_source = "not-required"
    try:
        result = _probe_llm_runtime(provider, profile, api_key)
    except TypeError:
        result = _probe_llm_runtime(provider, profile)
    return {
        **result,
        "profile_id": profile.profile_id,
        "provider_id": provider.provider_id,
        "provider_kind": provider.kind,
        "base_url": provider.base_url,
        "model": profile.model,
        "transport": profile.transport,
        "contract": profile.contract,
        "api_key_source": api_key_source,
    }


def test_llm_connection_by_provider(public_config: dict, provider_id: str) -> dict:
    profile_id = _find_profile_id_for_provider(public_config, provider_id)
    return test_llm_connection(public_config, profile_id)


def preserve_secret_blanks(new_public: dict, old_public: dict) -> dict:
    result = copy.deepcopy(new_public)

    def walk(new_node, old_node):
        if isinstance(new_node, dict) and isinstance(old_node, dict):
            for key, value in new_node.items():
                if key not in old_node:
                    continue
                if key == "api_key" and value == "" and isinstance(old_node[key], str) and old_node[key]:
                    new_node[key] = old_node[key]
                else:
                    walk(value, old_node[key])
        elif isinstance(new_node, list) and isinstance(old_node, list):
            for idx, item in enumerate(new_node):
                if idx < len(old_node):
                    walk(item, old_node[idx])

    walk(result, old_public)
    return result


_UI_LANGUAGE_VALUES = frozenset({"zh", "en"})


def _stored_ui_language_from_disk(config_path: Path) -> str | None:
    """Read the operator's persisted [ui] language straight from the target file.

    Never trusts an in-memory payload: whole-config saves are exactly the paths
    whose ui.language can be stale. Fail-open — a missing or unreadable file
    yields None ("no stored language"), which keeps first-initialization saves
    untouched and never blocks an unrelated save on a corrupt config.
    """

    try:
        if not config_path.exists():
            return None
        stored = load_public_config(config_path)
    except Exception:
        return None
    ui = stored.get("ui") if isinstance(stored, dict) else None
    if not isinstance(ui, dict):
        return None
    value = str(ui.get("language") or "").strip()
    return value or None


def _apply_ui_language_persistence_policy(
    cleaned_public_config: dict,
    config_path: Path,
    ui_language_override: str | None = None,
) -> None:
    """Keep [ui] language stable across whole-config saves; mutate in place.

    Preserve mode (ui_language_override None or blank): the language already on
    disk wins. Every whole-config writer (config workspace apply, git status
    service, tool registry, developer sandbox, external scripts importing this
    package) persists a payload whose ui.language may be stale or absent, so
    before the file is replaced a stored zh/en value that differs from the
    payload's is written back into the payload. No stored value means no
    injection. Silent by design: this layer is a backstop; the apply-layer
    guard owns the drift event.

    Override mode (non-blank ui_language_override): reserved for ui.language's
    only legitimate writers — update_language and the Launcher interface
    language setting — which pass the parsed new value. A non-blank override
    outside {zh, en} raises ValueError so an explicit language change never
    silently keeps the old value.
    """

    normalized_override = str(ui_language_override or "").strip().lower()
    if normalized_override:
        if normalized_override not in _UI_LANGUAGE_VALUES:
            allowed = ", ".join(sorted(_UI_LANGUAGE_VALUES))
            raise ValueError(
                f"Unsupported ui language override '{ui_language_override}'. Allowed values: {allowed}."
            )
        ui_cfg = cleaned_public_config.get("ui")
        if not isinstance(ui_cfg, dict):
            ui_cfg = {}
            cleaned_public_config["ui"] = ui_cfg
        ui_cfg["language"] = normalized_override
        return
    stored_language = _stored_ui_language_from_disk(config_path)
    if stored_language not in _UI_LANGUAGE_VALUES:
        return
    ui_cfg = cleaned_public_config.get("ui")
    if not isinstance(ui_cfg, dict):
        ui_cfg = {}
        cleaned_public_config["ui"] = ui_cfg
    submitted_language = str(ui_cfg.get("language") or "").strip()
    if submitted_language != stored_language:
        ui_cfg["language"] = stored_language


def save_public_config(
    public_config: dict,
    config_path: Path | None = None,
    ui_language_override: str | None = None,
) -> None:
    resolved_config_path = _resolve_public_config_path(config_path)
    payload = public_config
    if _legacy_v1_public_payload(public_config):
        from config.llm_schema_upgrader import convert_legacy_llm_config

        payload = convert_legacy_llm_config(public_config, allow_missing_credentials=True)
    cleaned_public_config = strip_runtime_model_capability_fields(
        _canonicalize_public_config(payload)
    )
    with _config_edit_lock(resolved_config_path):
        # 整份写统一兜底：保留磁盘存量 [ui] language，漂移在落盘前被回填。
        # 显式改语言的调用方（update_language / Launcher 界面语言）传 override。
        _apply_ui_language_persistence_policy(
            cleaned_public_config, resolved_config_path, ui_language_override
        )
        backup_dir = resolve_config_backup_dir(resolved_config_path)
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_path = backup_dir / f"{resolved_config_path.name}.bak"
        backup_path.write_text(
            resolved_config_path.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        temp_path = resolved_config_path.with_suffix(resolved_config_path.suffix + ".tmp")
        temp_path.write_text(dumps_public_config(cleaned_public_config, HEADER_LINES), encoding="utf-8")
        _replace_config_file_atomically(temp_path, resolved_config_path)
        # 写时刷新：进程内缓存立刻失效；外部直接改文件由 mtime 门兜底。
        _invalidate_public_config_caches(resolved_config_path)


def _replace_config_file_atomically(temp_path: Path, target_path: Path) -> None:
    # Cross-process savers (Electron settings PUT vs launcher actions) and AV
    # scanners can hold config.toml past the historical 5-attempt window; a
    # failed save took down a backend boot during a restart storm.
    max_attempts = 8
    for attempt in range(max_attempts):
        try:
            temp_path.replace(target_path)
            return
        except PermissionError:
            if attempt == max_attempts - 1:
                raise
            time.sleep(min(1.5, 0.15 * (2**attempt)))


@contextmanager
def _config_edit_lock(config_path: Path, *, timeout_seconds: float = 10.0, stale_seconds: float = 300.0):
    from core.infrastructure.model_reference_fence import model_reference_fence
    with model_reference_fence(config_path):
        with _config_edit_lock_unfenced(config_path, timeout_seconds=timeout_seconds, stale_seconds=stale_seconds):
            yield


_CONFIG_EDIT_LOCK_DEPTH = threading.local()


@contextmanager
def _config_edit_lock_unfenced(config_path: Path, *, timeout_seconds: float = 10.0, stale_seconds: float = 300.0):
    lock_path = resolve_config_lock_path(config_path)
    key = os.path.normcase(str(lock_path))
    depths = getattr(_CONFIG_EDIT_LOCK_DEPTH, "counts", None)
    if depths is None:
        depths = _CONFIG_EDIT_LOCK_DEPTH.counts = {}
    if depths.get(key, 0) > 0:
        # Same-thread re-entry: a long-span writer (apply_config_workspace's
        # read-baseline-merge-persist critical section, or the config
        # bootstrap's schema upgrader) already owns the sidecar, and a nested
        # save_public_config / load_public_config must re-enter instead of
        # self-deadlocking on its own O_EXCL sidecar. Other threads and other
        # processes still serialize on the lock file below.
        depths[key] += 1
        try:
            yield
        finally:
            depths[key] -= 1
            if depths[key] <= 0:
                depths.pop(key, None)
        return
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    token = f"{os.getpid()}:{uuid.uuid4().hex}"
    deadline = time.monotonic() + timeout_seconds
    acquired = False
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(token + "\n")
            acquired = True
            break
        except FileExistsError:
            try:
                age = time.time() - lock_path.stat().st_mtime
                if age > stale_seconds:
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise ConfigEditLockBusy(f"Config edit lock is busy: {lock_path}")
            time.sleep(0.05)
    depths[key] = 1
    try:
        yield
    finally:
        depths.pop(key, None)
        if acquired:
            try:
                if lock_path.read_text(encoding="utf-8").strip() == token:
                    lock_path.unlink(missing_ok=True)
            except OSError:
                pass


def _profile_api_key_status(effective: AppConfig) -> tuple[int, int]:
    configured = 0
    missing = 0
    for profile_id in effective.llm.profiles:
        profile = effective.llm.get_profile(profile_id=profile_id)
        provider = effective.llm.get_provider(profile.provider_id)
        if not provider.requires_api_key:
            continue
        if effective.get_api_key_for_profile(profile_id=profile.profile_id):
            configured += 1
        else:
            missing += 1
    return configured, missing


def inspect_public_config(public_config: dict) -> dict[str, Any]:
    upgrade_error: Exception | None = None
    try:
        effective = build_effective_from_public_payload(public_config)
    except Exception as exc:
        if not _legacy_v1_public_payload(public_config):
            raise
        upgrade_error = exc
        canonical = _canonicalize_public_config(copy.deepcopy(public_config), allow_legacy_v1=True)
        try:
            effective = build_effective_from_public_payload(canonical)
        except Exception as exc2:
            upgrade_error = exc2
            llm = public_config.get("llm", {})
            profiles = llm.get("profiles", {}) if isinstance(llm, dict) else {}
            model_library = llm.get("model_library", {}) if isinstance(llm, dict) else {}
            diagnosis = {
                "blocking_issues": [
                    str(upgrade_error).strip()
                    or "runtime LLM config requires schema v2; upgrade persisted config first"
                ],
                "warnings": [],
                "suggested_actions": [
                    "Run the one-shot LLM schema upgrader before applying this draft."
                ],
                "identity": {"provider": "", "model_name": "", "runtime_profile": ""},
                "sources": {"api_key": ""},
            }
            try:
                validate_llm_public_config(public_config)
            except ValueError as exc:
                diagnosis["blocking_issues"].append(f"LLM security guard: {exc}")
                diagnosis["suggested_actions"].append(
                    "Review LLM provider base_url and api_key_env before testing or applying this config."
                )
            summary = {
                "provider_count": 0,
                "profile_count": len(profiles) if isinstance(profiles, dict) else 0,
                "model_library_count": len(model_library) if isinstance(model_library, dict) else 0,
                "selectable_model_count": len(list_llm_model_options(public_config)),
                "configured_profile_count": 0,
                "missing_api_key_count": 0,
                "blocking_count": len(diagnosis["blocking_issues"]),
                "warning_count": 0,
                "action_count": len(diagnosis["suggested_actions"]),
                "active_profile_id": "",
            }
            del upgrade_error
            return {
                "effective": None,
                "diagnosis": diagnosis,
                "summary": summary,
            }
    diagnosis = effective.diagnose_config()
    _inspect_llm_route_consistency(public_config, effective, diagnosis)
    try:
        validate_llm_public_config(public_config)
    except ValueError as exc:
        diagnosis = copy.deepcopy(diagnosis)
        diagnosis.setdefault("blocking_issues", []).append(f"LLM security guard: {exc}")
        diagnosis.setdefault("suggested_actions", []).append(
            "Review LLM provider base_url and api_key_env before testing or applying this config."
        )
    llm = public_config.get("llm", {})
    profiles = llm.get("profiles", {}) if isinstance(llm, dict) else {}
    model_library = llm.get("model_library", {}) if isinstance(llm, dict) else {}
    configured_profiles, missing_api_keys = _profile_api_key_status(effective)
    active_profile = effective.llm.get_profile(role="primary")

    summary = {
        "provider_count": len(effective.llm.providers),
        "profile_count": len(profiles) if isinstance(profiles, dict) else 0,
        "model_library_count": len(model_library) if isinstance(model_library, dict) else 0,
        "selectable_model_count": len(list_llm_model_options(public_config)),
        "configured_profile_count": configured_profiles,
        "missing_api_key_count": missing_api_keys,
        "blocking_count": len(diagnosis["blocking_issues"]),
        "warning_count": len(diagnosis["warnings"]),
        "action_count": len(diagnosis["suggested_actions"]),
        "active_profile_id": active_profile.profile_id,
    }
    return {
        "effective": effective,
        "diagnosis": diagnosis,
        "summary": summary,
    }


__all__ = [
    "CONFIG_PATH",
    "HEADER_LINES",
    "MODEL_LIBRARY_DETAIL_FIELDS",
    "PROFILE_OVERRIDE_FIELDS",
    "LLM_MODEL_PRESETS",
    "UNCONFIGURED_MODEL_REF",
    "public_config_hash",
    "load_public_config",
    "get_public_config_snapshot",
    "build_effective_config",
    "build_effective_from_public_payload",
    "resolve_llm_model_context_window",
    "apply_discovered_context_windows",
    "list_llm_model_preset_options",
    "list_llm_provider_preset_options",
    "list_llm_provider_options",
    "apply_llm_model_preset",
    "list_llm_model_options",
    "add_llm_model",
    "update_llm_model",
    "delete_llm_model",
    "set_llm_model_api_key",
    "clear_llm_model_api_key",
    "add_llm_profile",
    "test_llm_connection",
    "test_llm_connection_by_provider",
    "preserve_secret_blanks",
    "save_public_config",
    "inspect_public_config",
    "read_persisted_user_env_var",
    "_delete_user_env_var",
    "_set_user_env_var",
    "validate_llm_api_key_env",
    "validate_llm_provider_target",
    "validate_llm_public_config",
]
