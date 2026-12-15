# -*- coding: utf-8 -*-
"""Shared boundary for LLM protocol text before UI or persistence."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from core.llm.reasoning_extractor import strip_think_tag_reasoning


_NAMED_PROTOCOL_TAGS = (
    "state",
    "active_components",
    "invoke",
    "parameter",
)

_COMPLETE_PROTOCOL_TAG_NAMES = _NAMED_PROTOCOL_TAGS + (
    "tool_call",
    "think",
    "thinking",
)

_BRACKET_CONTROL_MARKER_RE = re.compile(
    r"(?im)^[ \t]*\[(?:outcome|task_outcome|status)\s*=\s*[^\]\r\n]*\][ \t]*(?:\r?\n|$)"
)
_BARE_CONTROL_MARKER_RE = re.compile(
    r"(?im)^[ \t]*(?:outcome|task_outcome|status)\s*=\s*(?:done|success|failed|ready|blocked|needs_input|progress)[ \t]*(?:\r?\n|$)"
)
_EMPTY_CONTENT_SANITISED_RE = re.compile(
    r"(?im)^[ \t]*\[System:\s*Empty message content saniti[sz]ed to satisfy protocol\][ \t]*(?:\r?\n|$)"
)


_TEXT_KEYS = (
    "content",
    "text",
    "delta",
    "visible",
    "thought",
    "visibleText",
    "thoughtText",
)
_ENVELOPE_KEYS = (
    "message",
    "payload",
    "messages",
    "items",
    "history",
    "parts",
    "chunks",
)


def _decode_binary(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    return value


def _maybe_json(value: Any) -> Any:
    value = _decode_binary(value)
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text or text[0] not in "{[":
        return value
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return value


def _is_text_payload(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(key in value for key in _TEXT_KEYS + _ENVELOPE_KEYS)
    if isinstance(value, (list, tuple)):
        return bool(value) and all(
            isinstance(item, (str, bytes, bytearray, memoryview, Mapping))
            or getattr(item, "content", None) is not None
            for item in value
        )
    return False


def _coerce_text(value: Any) -> str:
    if value is None:
        return ""
    value = _decode_binary(value)
    if isinstance(value, str):
        parsed = _maybe_json(value)
        if parsed is not value and _is_text_payload(parsed):
            return _coerce_text(parsed)
        return value
    if isinstance(value, Mapping):
        for key in _TEXT_KEYS:
            nested = value.get(key)
            if nested is not None and nested is not value:
                return _coerce_text(nested)
        for key in _ENVELOPE_KEYS:
            nested = value.get(key)
            if nested is not None and nested is not value:
                text = _coerce_text(nested)
                if text:
                    return text
        return ""
    if isinstance(value, (list, tuple)):
        return "".join(_coerce_text(item) for item in value)
    content = getattr(value, "content", None)
    if content is not None and content is not value:
        return _coerce_text(content)
    return str(value)


def _coerce_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    value = _decode_binary(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    text = str(value).strip().lower()
    if not text:
        return default
    if text in {"1", "true", "yes", "on", "enabled"}:
        return True
    if text in {"0", "false", "no", "off", "disabled"}:
        return False
    return default


def _coerce_name_tuple(value: Any) -> tuple[str, ...]:
    value = _maybe_json(value)
    if value is None:
        return ()
    if isinstance(value, (str, bytes, bytearray, memoryview)):
        text = _coerce_text(value).strip()
        return (text,) if text else ()
    if isinstance(value, Mapping):
        names: list[str] = []
        for key, item in value.items():
            text = _coerce_text(key).strip()
            if not text:
                continue
            enabled = item
            if isinstance(item, Mapping):
                enabled = item.get("enabled", True)
            if isinstance(enabled, bool):
                if not enabled:
                    continue
            else:
                flag = _coerce_bool(enabled, True)
                if not flag:
                    continue
            names.append(text)
        return tuple(names)
    try:
        names = tuple(
            text for text in (_coerce_text(item).strip() for item in value) if text
        )
        return names
    except TypeError:
        text = _coerce_text(value).strip()
        return (text,) if text else ()


def _strip_think_blocks(text: str) -> str:
    # Aligned with the mismatch-safe core/llm/reasoning_extractor fix
    # (defect ④ family): complete <think>…</think> blocks are always removed;
    # a think block terminated by a foreign close tag (<think>…</summary>)
    # ends at that close so the following answer text stays visible; an
    # unclosed block is only swallowed under the conservative extractor
    # thresholds, otherwise it is prose and only the stray tag is dropped.
    cleaned = strip_think_tag_reasoning(text, lambda value: value)
    return _strip_trailing_partial_protocol_tag(
        cleaned, extra_prefixes=("thi", "think", "thinking")
    )


def _strip_think_tags_keep_body(text: str) -> str:
    if "<" not in text:
        return text
    cleaned = re.sub(r"</?(?:think|thinking)[^>]*>", "", text or "", flags=re.IGNORECASE)
    return _strip_trailing_partial_protocol_tag(cleaned, extra_prefixes=("thi", "think", "thinking"))


def _strip_protocol_tags(text: str) -> str:
    for tag in _NAMED_PROTOCOL_TAGS:
        text = re.sub(
            rf"<{tag}\b[^>]*>[\s\S]*?</{tag}\s*>",
            "",
            text,
            flags=re.IGNORECASE,
        )

    text = re.sub(
        r"<[\w:.-]*tool_call\b[^>]*>[\s\S]*?</[\w:.-]*tool_call\s*>",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"<[^>\n]*DSML[^>]*>[\s\S]*?</[^>\n]*DSML[^>]*>",
        "",
        text,
        flags=re.IGNORECASE,
    )

    for tag in _NAMED_PROTOCOL_TAGS:
        text = re.sub(
            rf"<{tag}\b[^>]*(?:>[\s\S]*)?$",
            "",
            text,
            flags=re.IGNORECASE,
        )

    text = re.sub(
        r"<[\w:.-]*tool_call\b[^>]*(?:>[\s\S]*)?$",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"<[^>\n]*DSML[^>\n]*(?:>[\s\S]*)?$",
        "",
        text,
        flags=re.IGNORECASE,
    )

    text = re.sub(
        r"</?(?:state|active_components|invoke|parameter)[^>]*>",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"</?[\w:.-]*tool_call[^>]*>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"</?[^>\n]*DSML[^>]*>", "", text, flags=re.IGNORECASE)
    return text


def strip_llm_protocol_artifacts(value: Any, *, trim: bool = True) -> str:
    """Remove internal protocol/control markup while preserving normal text."""

    text = _coerce_text(value)
    if not text:
        return ""

    # On cumulative streams, avoid rescanning a long plain prefix with every
    # regex. Each group requires its literal delimiter, including bare status=.
    if "<" in text:
        text = _strip_protocol_tags(text)
    if "[" in text:
        text = _EMPTY_CONTENT_SANITISED_RE.sub("", text)
        text = _BRACKET_CONTROL_MARKER_RE.sub("", text)
    if "=" in text:
        text = _BARE_CONTROL_MARKER_RE.sub("", text)
    if "<" in text:
        text = _strip_trailing_partial_protocol_tag(text)
    if "\n\n\n" in text:
        text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() if _coerce_bool(trim, default=True) else text


def sanitize_assistant_visible_text(value: Any) -> str:
    """Return assistant text safe for UI display and chat-state persistence."""

    text = _strip_think_blocks(_coerce_text(value))
    return strip_llm_protocol_artifacts(text)


def sanitize_assistant_visible_delta_text(value: Any) -> str:
    """Return streamed visible text without trimming token-boundary spaces."""

    text = _strip_think_blocks(_coerce_text(value))
    return strip_llm_protocol_artifacts(text, trim=False)


def sanitize_assistant_thought_text(value: Any) -> str:
    """Return thought text with protocol blocks removed but thought body kept."""

    text = _strip_think_tags_keep_body(_coerce_text(value))
    return strip_llm_protocol_artifacts(text)


def sanitize_assistant_thought_delta_text(value: Any) -> str:
    """Return streamed thought text without trimming token-boundary spaces."""

    text = _strip_think_tags_keep_body(_coerce_text(value))
    return strip_llm_protocol_artifacts(text, trim=False)


def _is_trailing_protocol_fragment(normalized: str, extra_names: tuple[str, ...] = ()) -> bool:
    if "dsml" in normalized:
        return True
    token = normalized.split()[0].strip().lstrip("/").strip()
    if not token:
        return True
    names = _COMPLETE_PROTOCOL_TAG_NAMES + _coerce_name_tuple(extra_names)
    return any(name.startswith(token) for name in names)


def _strip_trailing_partial_protocol_tag(text: str, *, extra_prefixes: tuple[str, ...] = ()) -> str:
    extra_prefixes = _coerce_name_tuple(extra_prefixes)
    cleaned = text or ""
    while True:
        match = re.search(r"<[^<>\n]*$", cleaned)
        if not match:
            return cleaned
        fragment = match.group(0)
        normalized = fragment[1:].strip().lower()
        if not normalized or _is_trailing_protocol_fragment(normalized, extra_prefixes):
            cleaned = cleaned[: match.start()]
            continue
        return cleaned


__all__ = [
    "sanitize_assistant_thought_delta_text",
    "sanitize_assistant_thought_text",
    "sanitize_assistant_visible_delta_text",
    "sanitize_assistant_visible_text",
    "strip_llm_protocol_artifacts",
]
