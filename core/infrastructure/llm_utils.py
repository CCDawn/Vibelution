# -*- coding: utf-8 -*-
"""
core/infrastructure/llm_utils.py — LLM 辅助工具

职责：
- LLM 错误分类与重试策略
- 系统提示词消息构建
- LLM 响应内容解析（XML 工具调用、<state> 块）

从 agent.py 下沉，遵循 Core First 原则。
"""

from __future__ import annotations

import json
import re
from typing import Any, Tuple
from langchain_core.messages import SystemMessage

from core.context.volatility import is_volatile_context_text
from core.llm.errors import classify_for_legacy
from core.llm.recovery import LLMRecoveryDecision, plan_recovery
from core.prompt_manager import to_string, split_sys_prompt_prefix

MAX_CONSECUTIVE_FAILURES = 5


def classify_llm_error(e: Exception) -> Tuple[str, bool, str]:
    """分类 LLM 异常，返回 (category, is_retryable, user_message)。

    Args:
        e: LLM 调用异常

    Returns:
        (错误类别, 是否可重试, 用户友好消息)
    """
    return classify_for_legacy(e)


def plan_llm_recovery(
    e: Exception,
    *,
    attempt: int = 1,
    max_attempts: int = MAX_CONSECUTIVE_FAILURES,
) -> LLMRecoveryDecision:
    """Return the normalized recovery decision for an LLM exception."""
    return plan_recovery(e, attempt=attempt, max_attempts=max_attempts)


_INT_LIKE_PATTERN = re.compile(r"^-?(0|[1-9]\d*)$")
_FLOAT_LIKE_PATTERN = re.compile(r"^-?(0|[1-9]\d*)\.\d+$")


def _coerce_tool_arg_value(value: Any, *, string_fields: frozenset[str] = frozenset(),
                           item_fields: dict[str, frozenset[str]] | None = None) -> Any:
    """对 LLM/XML 工具参数做轻量标量归一化。"""
    if isinstance(value, dict):
        result = {}
        for k, v in value.items():
            if k in string_fields and isinstance(v, str):
                result[k] = v
            elif item_fields and k in item_fields and isinstance(v, list):
                result[k] = [_coerce_tool_arg_value(item, string_fields=item_fields[k]) for item in v]
            else:
                result[k] = _coerce_tool_arg_value(v)
        return result
    if isinstance(value, list):
        return [_coerce_tool_arg_value(item) for item in value]
    if not isinstance(value, str):
        return value

    stripped = value.strip()
    lowered = stripped.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered in {"null", "none"}:
        return None
    if _INT_LIKE_PATTERN.fullmatch(stripped):
        try:
            return int(stripped)
        except ValueError:
            return value
    if _FLOAT_LIKE_PATTERN.fullmatch(stripped):
        try:
            return float(stripped)
        except ValueError:
            return value
    return value


_StringFields = tuple[frozenset[str], dict[str, frozenset[str]]]
_STRING_FIELDS_CACHE: tuple[object, dict[str, _StringFields]] | None = None


def _string_fields_from_schema(schema: dict) -> frozenset[str]:
    return frozenset(
        name for name, field in schema.get("properties", {}).items()
        if isinstance(field, dict)
        and (
            field.get("type") == "string"
            or any(
                isinstance(option, dict) and option.get("type") == "string"
                for option in field.get("anyOf", [])
            )
        )
    )


def _schema_string_fields(schema: dict) -> _StringFields:
    # Preserve string IDs and verbatim user text in arrays of typed records too.
    # Only follow local item references one level, never arbitrary JSON schemas.
    nested = {}
    for name, field in schema.get("properties", {}).items():
        if not isinstance(field, dict):
            continue
        for option in field.get("anyOf", [field]):
            if not isinstance(option, dict) or option.get("type") != "array":
                continue
            item = option.get("items")
            if not isinstance(item, dict):
                continue
            ref = item.get("$ref", "")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                item = schema.get("$defs", {}).get(ref.removeprefix("#/$defs/"), {})
            fields = _string_fields_from_schema(item)
            if fields:
                nested[name] = fields
    return _string_fields_from_schema(schema), nested


def _cached_string_fields_by_tool() -> dict[str, _StringFields]:
    global _STRING_FIELDS_CACHE
    from tools.Key_Tools import _cached_key_tools

    cached = _cached_key_tools()
    if _STRING_FIELDS_CACHE is not None and _STRING_FIELDS_CACHE[0] is cached:
        return _STRING_FIELDS_CACHE[1]
    fields = {
        definition.name: _schema_string_fields(definition.args_schema.model_json_schema())
        for definition in cached
        if getattr(definition, "name", "")
    }
    _STRING_FIELDS_CACHE = (cached, fields)
    return fields


def parse_tool_args(tool_args: Any, *, tool_name: str = "") -> dict:
    """将工具参数解析为 dict。

    支持传入 str（JSON）、dict 或其他类型。

    Args:
        tool_args: 原始工具参数
        tool_name: 已注册工具名；按 canonical schema 保留原始字符串（证券代码、原文等）

    Returns:
        解析后的 dict，失败返回空 dict
    """
    try:
        parsed = tool_args if isinstance(tool_args, dict) else json.loads(str(tool_args))
    except (json.JSONDecodeError, TypeError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    fields = _cached_string_fields_by_tool().get(tool_name) if tool_name else None
    if fields is None:
        return _coerce_tool_arg_value(parsed)
    return _coerce_tool_arg_value(parsed, string_fields=fields[0], item_fields=fields[1])


SYSTEM_DYNAMIC_CONTEXT_HEADER = "## Dynamic System Context"


def build_system_message(sp, *, include_dynamic_suffix: bool = False) -> Any:
    """将 SystemPrompt 元组转为 API 消息格式，静态前缀标记 cache_control。

    利用 split_sys_prompt_prefix 分离静态/动态部分：
    - 静态前缀附加 cache_control: {"type": "ephemeral"}，供 API 缓存复用
    - 动态后缀默认不进入模型输入，避免打断对话历史前缀缓存
    - 无静态前缀时回退为普通 SystemMessage

    Args:
        sp: SystemPrompt 元组

    Returns:
        SystemMessage 或 dict 格式的消息
    """
    static_parts, dynamic_parts = split_sys_prompt_prefix(sp)
    if not static_parts:
        return SystemMessage(content=to_string(sp))
    content_blocks = [{
        "type": "text",
        "text": "\n\n".join(static_parts),
        "cache_control": {"type": "ephemeral"},
    }]
    if include_dynamic_suffix and dynamic_parts:
        content_blocks.append({
            "type": "text",
            "text": "\n\n".join(dynamic_parts),
        })
    return {"role": "system", "content": content_blocks}


def build_cacheable_system_prefix_message(sp) -> Any:
    """Build only the stable cacheable system prefix for provider prompt cache.

    Dynamic system suffixes should be carried later in the turn, close to the
    current user message, so completed chat history can stay in the provider's
    exact prefix between turns.
    """

    return build_system_message(sp, include_dynamic_suffix=False)
    
def build_dynamic_system_context_message(sp) -> Any:
    """Build the dynamic system suffix as a volatile per-turn context message."""

    _static_parts, dynamic_parts = split_sys_prompt_prefix(sp)
    dynamic_text = "\n\n".join(str(part or "").strip() for part in dynamic_parts if str(part or "").strip())
    if not dynamic_text:
        return None
    return SystemMessage(content=f"{SYSTEM_DYNAMIC_CONTEXT_HEADER}\n{dynamic_text}")
def _text_from_system_context_message(message: Any) -> str:
    content: Any = None
    if isinstance(message, SystemMessage):
        content = getattr(message, "content", None)
    elif isinstance(message, dict):
        role = str(message.get("role") or "").strip().lower()
        if role not in {"system", "user"}:
            return ""
        content = message.get("content")
    else:
        return ""
    return str(content or "").strip()


def is_dynamic_system_context_message(message: Any) -> bool:
    """Return True for the dynamic system suffix carrier."""

    return _text_from_system_context_message(message).startswith(SYSTEM_DYNAMIC_CONTEXT_HEADER)


def is_volatile_system_context_message(message: Any) -> bool:
    """Return True for per-turn system context that should not be carried over."""

    text = _text_from_system_context_message(message)
    return is_volatile_context_text(text)




def build_cacheable_system_message(static_text: Any, dynamic_text: Any = "") -> Any:
    """Build a structured system message with an explicit cacheable prefix.

    Use this for call sites that already have a stable plain-text system prompt
    instead of a SystemPrompt tuple. Dynamic per-turn text can be supplied as an
    unmarked suffix, but callers should prefer putting large volatile inputs in
    a later user/runtime message so provider prompt caches can reuse the prefix.
    """

    static_content = str(static_text or "").strip()
    dynamic_content = str(dynamic_text or "").strip()
    if not static_content:
        return SystemMessage(content=dynamic_content)
    content_blocks = [
        {
            "type": "text",
            "text": static_content,
            "cache_control": {"type": "ephemeral"},
        }
    ]
    if dynamic_content:
        content_blocks.append({"type": "text", "text": dynamic_content})
    return {"role": "system", "content": content_blocks}


def build_cacheable_system_message_with_shared_head(
    shared_head_text: Any,
    step_tail_text: Any = "",
) -> Any:
    """Build a system message whose byte-stable shared head is its own block.

    Use this when several distinct call sites (e.g. the five review steps)
    share one identical leading system text and differ only in a trailing
    step-specific section.  The head travels in a leading ``cache_control``
    block that is byte-identical across every call site, so the provider can
    replay it for any step once one step has warmed it; the step tail follows
    as a second ``cache_control`` block so the full (head + tail) system prefix
    stays cacheable within one step exactly like a single-block prompt.

    ``shared_head_text + step_tail_text`` must equal the intended system prompt
    text.  Neither block is stripped: the tail keeps its leading separator so a
    provider that concatenates blocks reproduces the original prompt bytes.
    Without a head the call degrades to :func:`build_cacheable_system_message`.
    """

    head_content = str(shared_head_text or "")
    tail_content = str(step_tail_text or "")
    if not head_content.strip():
        return build_cacheable_system_message(tail_content)
    content_blocks: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": head_content,
            "cache_control": {"type": "ephemeral"},
        }
    ]
    if tail_content:
        content_blocks.append(
            {
                "type": "text",
                "text": tail_content,
                "cache_control": {"type": "ephemeral"},
            }
        )
    return {"role": "system", "content": content_blocks}


def build_cacheable_user_prefix_message(prefix_text: Any, tail_text: Any = "") -> Any:
    """Build a user message whose stable leading block carries cache_control.

    Use this when one user message decomposes into (a) a byte-stable shared
    prefix (round-invariant candidates/literature/rubric context shared by a
    wave of concurrent calls) and (b) a per-call tail (the specific question,
    pair, or role).  The prefix block is marked ``cache_control`` so the
    provider caches the system block plus the shared prefix; the tail block
    stays unmarked so per-call differences never extend the cached prefix.

    ``prefix_text + tail_text`` must equal the message's original single-string
    content byte for byte: the provider only replays an exact prefix match.
    """

    prefix_content = str(prefix_text or "")
    tail_content = str(tail_text or "")
    if not prefix_content:
        return {"role": "user", "content": tail_content}
    content_blocks: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": prefix_content,
            "cache_control": {"type": "ephemeral"},
        }
    ]
    if tail_content:
        content_blocks.append({"type": "text", "text": tail_content})
    return {"role": "user", "content": content_blocks}


def _normalized_static_context_text(static_context_blocks: Any) -> str:
    if isinstance(static_context_blocks, str):
        blocks = [static_context_blocks]
    else:
        try:
            blocks = list(static_context_blocks or [])
        except TypeError:
            blocks = [static_context_blocks]
    return "\n\n".join(str(block or "").strip() for block in blocks if str(block or "").strip())


def _is_text_content_block(block: Any) -> bool:
    if not isinstance(block, dict):
        return False
    block_type = str(block.get("type") or "text").strip().lower()
    return block_type in {"", "text", "input_text"}


def _append_to_text_content_block(block: dict[str, Any], text: str) -> dict[str, Any]:
    updated = dict(block)
    text_key = "text" if "text" in updated or "content" not in updated else "content"
    existing = str(updated.get(text_key) or "").rstrip()
    updated[text_key] = f"{existing}\n\n{text}" if existing else text
    return updated


def extend_system_message_cacheable_prefix(
    message: Any,
    static_context_blocks: Any,
) -> tuple[Any, bool]:
    """Append stable Agent context to an existing cacheable system prefix block.

    The helper is intentionally conservative: it only merges into a structured
    system message that already has a text block with cache_control. If the main
    system message has no explicit cacheable boundary, callers should keep using
    the older independent-system fallback instead of accidentally caching a
    dynamic system suffix.
    """

    context_text = _normalized_static_context_text(static_context_blocks)
    if not context_text:
        return message, False
    if not isinstance(message, dict):
        return message, False
    if str(message.get("role") or "").strip().lower() != "system":
        return message, False
    content = message.get("content")
    if not isinstance(content, list):
        return message, False
    updated_blocks = [dict(block) if isinstance(block, dict) else block for block in content]
    for index, block in enumerate(updated_blocks):
        if not _is_text_content_block(block):
            continue
        if not block.get("cache_control"):
            continue
        updated_blocks[index] = _append_to_text_content_block(block, context_text)
        updated_message = dict(message)
        updated_message["content"] = updated_blocks
        return updated_message, True
    return message, False


def parse_xml_tool_calls(content: str) -> list:
    """解析 LLM 响应中的 XML 格式工具调用。

    模型有时输出 <invoke> XML 标签而非标准 tool_calls，
    本函数将其解析为统一格式。

    Args:
        content: LLM 响应原始文本

    Returns:
        [{"name": "tool_name", "args": {"arg1": "value1"}, "id": "xml_0"}, ...]
    """
    if '<invoke' not in content and '<tool_call' not in content:
        return []

    tool_calls = []
    invoke_pattern = re.compile(
        r'<invoke\s+name=["\']([^"\']+)["\']\s*>(.*?)</invoke>',
        re.DOTALL,
    )
    param_pattern = re.compile(
        r'<parameter\s+name=["\']([^"\']+)["\']\s*>(.*?)</parameter>',
        re.DOTALL,
    )

    for i, m in enumerate(invoke_pattern.finditer(content)):
        tool_name = (m.group(1) or "").strip()
        body = m.group(2)
        if not tool_name:
            continue
        args = {}
        for pm in param_pattern.finditer(body):
            param_name = (pm.group(1) or "").strip()
            if not param_name:
                continue
            args[param_name] = (pm.group(2) or "").strip()
        tool_calls.append({"name": tool_name, "args": args, "id": f"xml_{i}"})

    tool_call_pattern = re.compile(
        r'<tool_call\b[^>]*>\s*<function\b[^>]*>(.*?)</function>\s*</tool_call>',
        re.DOTALL | re.IGNORECASE,
    )
    offset = len(tool_calls)
    for i, m in enumerate(tool_call_pattern.finditer(content)):
        payload_text = (m.group(1) or "").strip()
        if not payload_text:
            continue
        try:
            payload = json.loads(payload_text)
        except (json.JSONDecodeError, ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        tool_name = str(payload.get("name") or "").strip()
        if not tool_name:
            continue
        args = payload.get("arguments")
        if not isinstance(args, dict):
            args = {}
        tool_calls.append({"name": tool_name, "args": args, "id": f"xml_{offset + i}"})

    return tool_calls


def parse_state_block(content: str) -> dict:
    """从 LLM 响应中解析 <state> JSON 块（内心感知状态）。

    MENTAL_SOUL.md 要求感知层输出 <state> JSON 块，
    本函数提取其中的情绪和直觉信息用于日志记录。

    Args:
        content: LLM 响应原始文本

    Returns:
        {"mood": "...", "feeling": "...", "whisper": "..."}
        解析失败返回空 dict
    """
    match = re.search(r'<state>\s*(\{.*?\})\s*</state>', content, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except (json.JSONDecodeError, ValueError):
            pass
    return {}
