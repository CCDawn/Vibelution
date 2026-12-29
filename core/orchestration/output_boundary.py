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
        # A serialized array of records is often the requested final answer.
        # Only flatten actual text fragments or message envelopes. Arbitrary
        # dictionaries otherwise coerce to "" and trigger an empty-turn retry.
        if value and all(isinstance(item, Mapping) for item in value):
            return any(
                _is_text_payload(item)
                or any(key in item for key in ("role", "tool_calls", "reasoning_content"))
                for item in value
            )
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


_NAMED_PROTOCOL_TAG_OPEN_RE = {
    tag: re.compile(rf"<{tag}\b", re.IGNORECASE) for tag in _NAMED_PROTOCOL_TAGS
}
_NAMED_PROTOCOL_TAG_CLOSE_RE = {
    tag: re.compile(rf"</{tag}\s*>", re.IGNORECASE) for tag in _NAMED_PROTOCOL_TAGS
}
_UNCLOSED_NAMED_PROTOCOL_TAG_RE = re.compile(
    r"<(?:state|active_components|invoke|parameter)\b",
    re.IGNORECASE,
)
_STRAY_NAMED_PROTOCOL_TAG_RE = re.compile(
    r"</?(?:state|active_components|invoke|parameter)",
    re.IGNORECASE,
)
_TOOL_CALL_LITERAL_RE = re.compile(r"tool_call", re.IGNORECASE)
_DSML_LITERAL_RE = re.compile(r"DSML", re.IGNORECASE)
_TOKEN_RUN_RE = re.compile(r"[\w:.-]*")
_WHITESPACE_RUN_RE = re.compile(r"\s*")
_SEGMENT_STOP_RE = re.compile(r"[>\n]")


def _segment_stop(text: str, start: int) -> int:
    """Return the first ``>`` or newline index at/after start, or len(text)."""

    match = _SEGMENT_STOP_RE.search(text, start)
    return match.start() if match is not None else len(text)


def _strip_complete_named_protocol_tag(text: str, tag: str) -> str:
    open_re = _NAMED_PROTOCOL_TAG_OPEN_RE[tag]
    close_re = _NAMED_PROTOCOL_TAG_CLOSE_RE[tag]
    n = len(text)
    pos = 0
    parts: list[str] = []
    while pos < n:
        opening = open_re.search(text, pos)
        if opening is None:
            break
        tag_end = text.find(">", opening.end())
        if tag_end < 0:
            break
        closing = close_re.search(text, tag_end + 1)
        if closing is None:
            break
        parts.append(text[pos : opening.start()])
        pos = closing.end()
    if not parts:
        return text
    parts.append(text[pos:])
    return "".join(parts)


def _first_tool_call_end(
    text: str, start: int, run_end: int, *, require_boundary: bool
) -> int:
    cursor = start
    while cursor < run_end:
        match = _TOOL_CALL_LITERAL_RE.search(text, cursor, run_end)
        if match is None:
            return -1
        end = match.end()
        if not require_boundary or end >= run_end or text[end] in ":.-":
            return end
        cursor = match.start() + 1
    return -1


def _find_tool_call_close(text: str, pos: int) -> int:
    n = len(text)
    cursor = pos
    while cursor < n:
        start = text.find("</", cursor)
        if start < 0:
            return -1
        run_start = start + 2
        run_end = _TOKEN_RUN_RE.match(text, run_start).end()
        if run_end - run_start >= 9 and _TOOL_CALL_LITERAL_RE.fullmatch(
            text, run_end - 9, run_end
        ):
            whitespace_end = _WHITESPACE_RUN_RE.match(text, run_end).end()
            if whitespace_end < n and text[whitespace_end] == ">":
                return whitespace_end + 1
        cursor = start + 2
    return -1


def _strip_complete_tool_call(text: str) -> str:
    if _TOOL_CALL_LITERAL_RE.search(text) is None:
        return text
    n = len(text)
    cursor = 0
    last = 0
    parts: list[str] = []
    while cursor < n:
        opening = text.find("<", cursor)
        if opening < 0:
            break
        run_start = opening + 1
        run_end = _TOKEN_RUN_RE.match(text, run_start).end()
        token_end = _first_tool_call_end(text, run_start, run_end, require_boundary=True)
        if token_end < 0:
            cursor = run_end
            continue
        gt = text.find(">", token_end)
        if gt < 0:
            break
        close_end = _find_tool_call_close(text, gt + 1)
        if close_end < 0:
            break
        parts.append(text[last:opening])
        last = close_end
        cursor = close_end
    if not parts:
        return text
    parts.append(text[last:])
    return "".join(parts)


def _strip_unclosed_tool_call(text: str) -> str:
    if _TOOL_CALL_LITERAL_RE.search(text) is None:
        return text
    n = len(text)
    cursor = 0
    while cursor < n:
        opening = text.find("<", cursor)
        if opening < 0:
            return text
        run_start = opening + 1
        run_end = _TOKEN_RUN_RE.match(text, run_start).end()
        if _first_tool_call_end(text, run_start, run_end, require_boundary=True) >= 0:
            return text[:opening]
        cursor = run_end
    return text


def _strip_stray_tool_call(text: str) -> str:
    if _TOOL_CALL_LITERAL_RE.search(text) is None:
        return text
    n = len(text)
    cursor = 0
    last = 0
    parts: list[str] = []
    while cursor < n:
        opening = text.find("<", cursor)
        if opening < 0:
            break
        body_start = (
            opening + 2
            if opening + 1 < n and text[opening + 1] == "/"
            else opening + 1
        )
        run_end = _TOKEN_RUN_RE.match(text, body_start).end()
        token = _TOOL_CALL_LITERAL_RE.search(text, body_start, run_end)
        if token is None:
            cursor = run_end
            continue
        gt = text.find(">", token.end())
        if gt < 0:
            break
        parts.append(text[last:opening])
        last = gt + 1
        cursor = gt + 1
    if not parts:
        return text
    parts.append(text[last:])
    return "".join(parts)


def _find_dsml_close(text: str, pos: int) -> int:
    n = len(text)
    cursor = pos
    while cursor < n:
        start = text.find("</", cursor)
        if start < 0:
            return -1
        body_start = start + 2
        segment_end = _segment_stop(text, body_start)
        token = _DSML_LITERAL_RE.search(text, body_start, segment_end)
        if token is not None:
            gt = text.find(">", token.end())
            if gt < 0:
                return -1
            return gt + 1
        cursor = segment_end
    return -1


def _strip_complete_dsml(text: str) -> str:
    if _DSML_LITERAL_RE.search(text) is None:
        return text
    n = len(text)
    cursor = 0
    last = 0
    parts: list[str] = []
    while cursor < n:
        opening = text.find("<", cursor)
        if opening < 0:
            break
        body_start = opening + 1
        segment_end = _segment_stop(text, body_start)
        token = _DSML_LITERAL_RE.search(text, body_start, segment_end)
        if token is None:
            cursor = segment_end
            continue
        gt = text.find(">", token.end())
        if gt < 0:
            break
        close_end = _find_dsml_close(text, gt + 1)
        if close_end < 0:
            break
        parts.append(text[last:opening])
        last = close_end
        cursor = close_end
    if not parts:
        return text
    parts.append(text[last:])
    return "".join(parts)


def _strip_unclosed_dsml(text: str) -> str:
    if _DSML_LITERAL_RE.search(text) is None:
        return text
    n = len(text)
    cursor = 0
    while cursor < n:
        opening = text.find("<", cursor)
        if opening < 0:
            return text
        body_start = opening + 1
        segment_end = _segment_stop(text, body_start)
        token = _DSML_LITERAL_RE.search(text, body_start, segment_end)
        if token is None:
            cursor = segment_end
            continue
        if segment_end >= n or text[segment_end] == ">":
            return text[:opening]
        if segment_end == n - 1 and text[segment_end] == "\n":
            return text[:opening] + text[segment_end:]
        cursor = segment_end
    return text


def _strip_stray_named_protocol_tags(text: str) -> str:
    n = len(text)
    cursor = 0
    last = 0
    parts: list[str] = []
    while cursor < n:
        opening = text.find("<", cursor)
        if opening < 0:
            break
        prefix = _STRAY_NAMED_PROTOCOL_TAG_RE.match(text, opening)
        if prefix is None:
            cursor = opening + 1
            continue
        gt = text.find(">", prefix.end())
        if gt < 0:
            break
        parts.append(text[last:opening])
        last = gt + 1
        cursor = gt + 1
    if not parts:
        return text
    parts.append(text[last:])
    return "".join(parts)


def _strip_stray_dsml(text: str) -> str:
    if _DSML_LITERAL_RE.search(text) is None:
        return text
    n = len(text)
    cursor = 0
    last = 0
    parts: list[str] = []
    while cursor < n:
        opening = text.find("<", cursor)
        if opening < 0:
            break
        body_start = opening + 1
        segment_end = _segment_stop(text, body_start)
        token = _DSML_LITERAL_RE.search(text, body_start, segment_end)
        if token is None:
            cursor = segment_end
            continue
        gt = text.find(">", token.end())
        if gt < 0:
            break
        parts.append(text[last:opening])
        last = gt + 1
        cursor = gt + 1
    if not parts:
        return text
    parts.append(text[last:])
    return "".join(parts)


def _strip_protocol_tags(text: str) -> str:
    for tag in _NAMED_PROTOCOL_TAGS:
        text = _strip_complete_named_protocol_tag(text, tag)

    text = _strip_complete_tool_call(text)
    text = _strip_complete_dsml(text)

    unclosed_named = _UNCLOSED_NAMED_PROTOCOL_TAG_RE.search(text)
    if unclosed_named is not None:
        text = text[: unclosed_named.start()]

    text = _strip_unclosed_tool_call(text)
    text = _strip_unclosed_dsml(text)

    text = _strip_stray_named_protocol_tags(text)
    text = _strip_stray_tool_call(text)
    text = _strip_stray_dsml(text)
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
    end = len(cleaned)
    while end > 0:
        start = cleaned.rfind("<", 0, end)
        if start < 0:
            break
        end_limit = end - 1 if cleaned[end - 1] == "\n" else end
        if (
            cleaned.find(">", start + 1, end_limit) >= 0
            or cleaned.find("\n", start + 1, end_limit) >= 0
        ):
            break
        fragment = cleaned[start:end_limit]
        normalized = fragment[1:].strip().lower()
        if normalized and not _is_trailing_protocol_fragment(normalized, extra_prefixes):
            break
        end = start
    return cleaned[:end]


__all__ = [
    "sanitize_assistant_thought_delta_text",
    "sanitize_assistant_thought_text",
    "sanitize_assistant_visible_delta_text",
    "sanitize_assistant_visible_text",
    "strip_llm_protocol_artifacts",
]
