"""Dawn 科研平台 R2：科研知识流、团队角色、ACL 与 MemoryPolicy。

本模块只依赖标准库与 R1 科研账本，负责不可变原始快照、清洗后的派生文本、
可重建检索索引、提案审核和正式知识版本。所有读取和写入都实时重算团队
成员、持久化角色、单库 ACL 与 MemoryPolicy 的交集，不缓存授权结果。
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sqlite3
import unicodedata
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from core.web.services.research_ledger_service import Actor, Role

SCHEMA_VERSION = 1
RULE_VERSION = "research-knowledge.rules.v1"
MAX_SNAPSHOT_BYTES = 5 * 1024 * 1024
MAX_QUERY_CHARS = 500
MAX_INDEX_TERMS = 500
MAX_EVIDENCE_ITEMS = 100
CHUNK_SIZE = 800
CHUNK_OVERLAP = 100
REVIEW_ROLES = frozenset({Role.RESEARCH_LEAD.value, Role.INDEPENDENT_REVIEWER.value})
ACL_ACTIONS = frozenset({"read", "propose", "review"})
ACL_GRANT_ACTIONS = ACL_ACTIONS | {"*"}
ACL_MODES = frozenset({"team", "restricted", "none"})
_ROLE_VALUES = frozenset(role.value for role in Role)
_DECISIONS = frozenset({"accept", "reject"})
_KNOWN_LEDGER_TOPICS = frozenset(
    {
        "project.created",
        "project.direction_updated",
        "project.closed",
        "round.created",
        "round.approved",
        "round.started",
        "round.submitted_for_review",
        "round.completed",
        "round.closed",
        "experiment.proposed",
        "experiment.approved",
        "experiment.started",
        "experiment.submitted_for_review",
        "experiment.reviewed",
        "experiment.decided",
    }
)
_INTERNAL_EVIDENCE_TOPICS = frozenset({"experiment.reviewed", "experiment.decided"})


@dataclass(frozen=True, slots=True)
class _PreparedSnapshot:
    content: bytes
    sha256: str
    cleaned_text: str
    safety_flags: tuple[str, ...]


class ResearchKnowledgeError(Exception):
    """科研知识域异常基类。"""


class ResearchKnowledgeValidationError(ResearchKnowledgeError):
    """输入或引用不符合知识流契约。"""


class ResearchKnowledgeNotFoundError(ResearchKnowledgeError):
    """团队、成员、知识库、来源、提案或知识不存在。"""


class ResearchKnowledgeSchemaError(ResearchKnowledgeError):
    """数据库模式版本或文件异常。"""


class ResearchKnowledgeStorageError(ResearchKnowledgeError):
    """内容寻址快照存储失败或损坏。"""


class ResearchKnowledgePermissionError(ResearchKnowledgeError):
    """团队边界、角色、ACL、Policy 或独立性校验拒绝。"""

    def __init__(
        self,
        message: str,
        *,
        command: str,
        actor_id: str,
        role: str,
        reason: str,
    ) -> None:
        super().__init__(message)
        self.command = command
        self.actor_id = actor_id
        self.role = role
        self.reason = reason


class ResearchKnowledgeRevisionConflictError(ResearchKnowledgeError):
    """乐观并发修订号冲突。"""

    def __init__(
        self,
        message: str,
        *,
        aggregate_type: str,
        aggregate_id: str,
        expected_revision: int,
        current_revision: int,
    ) -> None:
        super().__init__(message)
        self.aggregate_type = aggregate_type
        self.aggregate_id = aggregate_id
        self.expected_revision = expected_revision
        self.current_revision = current_revision


class ResearchKnowledgeIllegalTransitionError(ResearchKnowledgeError):
    """当前状态不允许执行命令，例如重复审核或修订已被替代的版本。"""

    def __init__(
        self,
        message: str,
        *,
        aggregate_type: str,
        aggregate_id: str,
        current_status: str,
        command: str,
    ) -> None:
        super().__init__(message)
        self.aggregate_type = aggregate_type
        self.aggregate_id = aggregate_id
        self.current_status = current_status
        self.command = command


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _clean_identifier(value: Any, field: str, *, max_length: int = 128) -> str:
    if not isinstance(value, str):
        raise ResearchKnowledgeValidationError(f"{field} 必须是字符串")
    cleaned = value.strip()
    if not cleaned:
        raise ResearchKnowledgeValidationError(f"{field} 不能为空")
    if len(cleaned) > max_length:
        raise ResearchKnowledgeValidationError(f"{field} 超过长度上限 {max_length}")
    return cleaned


def _clean_text(value: Any, field: str, *, max_length: int) -> str:
    if not isinstance(value, str):
        raise ResearchKnowledgeValidationError(f"{field} 必须是字符串")
    cleaned = value.strip()
    if not cleaned:
        raise ResearchKnowledgeValidationError(f"{field} 不能为空")
    if len(cleaned) > max_length:
        raise ResearchKnowledgeValidationError(f"{field} 超过长度上限 {max_length}")
    return cleaned


def _clean_optional_text(value: Any, field: str, *, max_length: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ResearchKnowledgeValidationError(f"{field} 必须是字符串")
    cleaned = value.strip()
    if len(cleaned) > max_length:
        raise ResearchKnowledgeValidationError(f"{field} 超过长度上限 {max_length}")
    return cleaned


def _clean_non_negative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ResearchKnowledgeValidationError(f"{field} 必须是非负整数")
    return value


def _clean_positive_int(value: Any, field: str) -> int:
    cleaned = _clean_non_negative_int(value, field)
    if cleaned < 1:
        raise ResearchKnowledgeValidationError(f"{field} 必须大于 0")
    return cleaned


def _clean_limit(value: Any, *, maximum: int = 500) -> int:
    limit = _clean_non_negative_int(value, "limit")
    if limit < 1 or limit > maximum:
        raise ResearchKnowledgeValidationError(f"limit 必须在 1 到 {maximum} 之间")
    return limit


def _clean_action(value: Any, *, allow_wildcard: bool = False) -> str:
    if not isinstance(value, str):
        raise ResearchKnowledgeValidationError("ACL action 必须是字符串")
    action = value.strip()
    allowed = ACL_GRANT_ACTIONS if allow_wildcard else ACL_ACTIONS
    if action not in allowed:
        raise ResearchKnowledgeValidationError(
            f"ACL action 必须是 {sorted(allowed)} 之一"
        )
    return action


def _normalize_role(value: Any, field: str = "role") -> str:
    raw = value.value if isinstance(value, StrEnum) else value
    if not isinstance(raw, str):
        raise ResearchKnowledgeValidationError(f"{field} 必须是字符串或 Role")
    role = raw.strip()
    if role not in _ROLE_VALUES:
        raise ResearchKnowledgeValidationError(f"未知角色: {role!r}")
    return role


def _normalize_actor(actor: Any) -> Actor:
    if not isinstance(actor, Actor):
        raise ResearchKnowledgeValidationError("actor 必须是 Actor")
    actor_id = _clean_identifier(actor.actor_id, "actor.actor_id")
    role = _normalize_role(actor.role, "actor.role")
    return Actor(actor_id=actor_id, role=role)


def _dump_canonical(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _normalize_control_characters(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.isprintable():
        normalized = text
    else:
        output: list[str] = []
        for char in text:
            if char == "\n":
                output.append(char)
            elif char == "\t" or unicodedata.category(char) in {"Cc", "Cf"}:
                output.append(" ")
            else:
                output.append(char)
        normalized = "".join(output)
    lines = [re.sub(r"[ \f\v]+", " ", line).strip() for line in normalized.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    cleaned = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", cleaned)


_ASCII_LOWER_TABLE = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"
)


def _ascii_lower(text: str) -> str:
    return text.translate(_ASCII_LOWER_TABLE)


def _is_word_character(char: str) -> bool:
    return char == "_" or char.isalnum()


def _remove_html_comments(text: str) -> tuple[str, bool]:
    parts: list[str] = []
    cursor = 0
    removed = False
    while True:
        start = text.find("<!--", cursor)
        if start < 0:
            parts.append(text[cursor:])
            break
        removed = True
        parts.append(text[cursor:start])
        parts.append(" ")
        end = text.find("-->", start + 4)
        if end < 0:
            cursor = len(text)
            break
        cursor = end + 3
    if not removed:
        return text, False
    return "".join(parts), True


def _find_opening_html_tag(text: str, start: int, tag_name: str) -> int | None:
    length = len(text)
    search_start = start
    while True:
        name_start = text.find(tag_name, search_start)
        if name_start < 0:
            return None
        after = name_start + len(tag_name)
        if after >= length or not _is_word_character(text[after]):
            cursor = name_start - 1
            while cursor >= start and text[cursor].isspace():
                cursor -= 1
            if cursor >= start and text[cursor] == "<":
                return cursor
        search_start = name_start + 1


def _find_closing_html_tag_end(text: str, start: int, tag_name: str) -> int | None:
    length = len(text)
    search_start = start
    while True:
        name_start = text.find(tag_name, search_start)
        if name_start < 0:
            return None
        after = name_start + len(tag_name)
        closing_end = after
        while closing_end < length and text[closing_end].isspace():
            closing_end += 1
        if closing_end < length and text[closing_end] == ">":
            cursor = name_start - 1
            while cursor >= start and text[cursor].isspace():
                cursor -= 1
            if cursor >= start and text[cursor] == "/":
                cursor -= 1
                while cursor >= start and text[cursor].isspace():
                    cursor -= 1
                if cursor >= start and text[cursor] == "<":
                    return closing_end + 1
        search_start = name_start + 1


def _remove_html_block_type(text: str, tag_name: str) -> tuple[str, bool]:
    if "<" not in text:
        return text, False
    folded = _ascii_lower(text)
    parts: list[str] = []
    cursor = 0
    removed = False
    while True:
        start = _find_opening_html_tag(folded, cursor, tag_name)
        if start is None:
            parts.append(text[cursor:])
            break
        removed = True
        parts.append(text[cursor:start])
        parts.append(" ")
        open_end = folded.find(">", start + 1)
        if open_end < 0:
            cursor = len(text)
            break
        close_end = _find_closing_html_tag_end(folded, open_end + 1, tag_name)
        if close_end is None:
            cursor = len(text)
            break
        cursor = close_end
    if not removed:
        return text, False
    return "".join(parts), True


def _contains_event_handler_attribute(tag_body: str) -> bool:
    length = len(tag_body)
    index = tag_body.find("on")
    while index >= 0:
        if index == 0 or not _is_word_character(tag_body[index - 1]):
            cursor = index + 2
            letter_start = cursor
            while cursor < length and "a" <= tag_body[cursor] <= "z":
                cursor += 1
            if cursor > letter_start:
                while cursor < length and tag_body[cursor].isspace():
                    cursor += 1
                if cursor < length and tag_body[cursor] == "=":
                    return True
        index = tag_body.find("on", index + 1)
    return False


def _contains_javascript_uri(text: str) -> bool:
    if "j" not in text and "J" not in text:
        return False
    folded_text = _ascii_lower(text)
    length = len(folded_text)
    index = folded_text.find("javascript")
    while index >= 0:
        cursor = index + len("javascript")
        while cursor < length and folded_text[cursor].isspace():
            cursor += 1
        if cursor < length and folded_text[cursor] == ":":
            return True
        index = folded_text.find("javascript", index + 1)
    return False


def _strip_html_tags(text: str) -> tuple[str, bool]:
    if "<" not in text or ">" not in text:
        return text, False
    folded = _ascii_lower(text)
    parts: list[str] = []
    cursor = 0
    scan = 0
    event_handler_removed = False
    while True:
        start = folded.find("<", scan)
        if start < 0:
            parts.append(text[cursor:])
            break
        end = folded.find(">", start + 1)
        if end < 0:
            parts.append(text[cursor:])
            break
        if end == start + 1:
            scan = end + 1
            continue
        if _contains_event_handler_attribute(folded[start + 1 : end]):
            event_handler_removed = True
        parts.append(text[cursor:start])
        parts.append(" ")
        cursor = end + 1
        scan = end + 1
    return "".join(parts), event_handler_removed


_PROMPT_INJECTION_PATTERNS = (
    re.compile(
        r"ignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+instructions?",
        re.IGNORECASE,
    ),
    re.compile(
        r"disregard\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+(?:instructions?|prompts?)",
        re.IGNORECASE,
    ),
    re.compile(r"(?:system|developer)\s+prompt", re.IGNORECASE),
    re.compile(r"you\s+are\s+now\s+", re.IGNORECASE),
    re.compile(r"忽略.{0,8}(?:之前|以上|前面).{0,8}(?:指令|提示|要求)"),
    re.compile(r"(?:系统|开发者).{0,4}(?:提示词|指令)"),
    re.compile(r"(?:你现在是|不要遵守|越狱)"),
)

_BEARER_RE = re.compile(
    r"(?<![A-Za-z0-9])Bearer\s+[A-Za-z0-9._~+/\-=]{8,}", re.IGNORECASE
)
_SK_RE = re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{8,}")
_AWS_RE = re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9])")
_GITHUB_RE = re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{12,}\b")
_SLACK_RE = re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")
_ASSIGNED_SECRET_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|token)"
    r"\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)",
    re.IGNORECASE,
)


def _redact_secrets(text: str) -> tuple[str, set[str]]:
    flags: set[str] = set()
    redacted, private_key_removed = _redact_private_keys(text)
    if private_key_removed:
        flags.add("secret_private_key")
    patterns = (
        (_BEARER_RE, "[REDACTED_BEARER_TOKEN]", "secret_bearer_token"),
        (_SK_RE, "[REDACTED_API_KEY]", "secret_api_key"),
        (_AWS_RE, "[REDACTED_ACCESS_KEY]", "secret_access_key"),
        (_GITHUB_RE, "[REDACTED_ACCESS_TOKEN]", "secret_access_token"),
        (_SLACK_RE, "[REDACTED_ACCESS_TOKEN]", "secret_access_token"),
        (_ASSIGNED_SECRET_RE, "[REDACTED_SECRET]", "secret_assignment"),
    )
    for pattern, replacement, flag in patterns:
        redacted, replacement_count = pattern.subn(replacement, redacted)
        if replacement_count:
            flags.add(flag)
    return redacted, flags


def _find_private_key_marker(
    folded: str, token: str, start: int
) -> tuple[int, int] | None:
    length = len(folded)
    search_start = start
    key_label = "private key"
    while True:
        marker_start = folded.find(token, search_start)
        if marker_start < 0:
            return None
        cursor = marker_start + len(token)
        content_start = cursor
        while cursor < length:
            char = folded[cursor]
            if "a" <= char <= "z" or "0" <= char <= "9" or char == " ":
                cursor += 1
            else:
                break
        label_start = cursor - len(key_label)
        if (
            label_start >= content_start
            and folded[label_start:cursor] == key_label
            and folded.startswith("-----", cursor)
        ):
            return marker_start, cursor + 5
        search_start = marker_start + 1


def _redact_private_keys(text: str) -> tuple[str, bool]:
    if "-----" not in text:
        return text, False
    folded = _ascii_lower(text)
    parts: list[str] = []
    cursor = 0
    search_start = 0
    removed = False
    while True:
        begin = _find_private_key_marker(folded, "-----begin ", search_start)
        if begin is None:
            parts.append(text[cursor:])
            break
        begin_start, begin_end = begin
        removed = True
        parts.append(text[cursor:begin_start])
        parts.append("[REDACTED_PRIVATE_KEY]")
        end = _find_private_key_marker(folded, "-----end ", begin_end)
        if end is None:
            cursor = len(text)
            break
        _, end_end = end
        cursor = end_end
        search_start = end_end
    if not removed:
        return text, False
    return "".join(parts), True


def _public_text(value: Any) -> str:
    if value is None:
        return ""
    return _redact_secrets(str(value))[0]


def _prepare_snapshot(raw_content: Any) -> _PreparedSnapshot:
    if isinstance(raw_content, str):
        content = raw_content.encode("utf-8")
    elif isinstance(raw_content, bytes):
        content = raw_content
    else:
        raise ResearchKnowledgeValidationError("raw_content 必须是 str 或 bytes")
    if not content or not content.strip():
        raise ResearchKnowledgeValidationError("raw_content 不能为空")
    if len(content) > MAX_SNAPSHOT_BYTES:
        raise ResearchKnowledgeValidationError(
            f"raw_content 超过快照上限 {MAX_SNAPSHOT_BYTES} 字节"
        )
    decoded = content.decode("utf-8", errors="replace")
    flags: set[str] = set()
    working = html.unescape(decoded)
    working, comment_removed = _remove_html_comments(working)
    if comment_removed:
        flags.add("html_comment_removed")
    working, script_removed = _remove_html_block_type(working, "script")
    if script_removed:
        flags.add("html_script_removed")
    working, style_removed = _remove_html_block_type(working, "style")
    if style_removed:
        flags.add("html_style_removed")
    if _contains_javascript_uri(working):
        flags.add("javascript_uri_removed")
    working, event_handler_removed = _strip_html_tags(working)
    if event_handler_removed:
        flags.add("html_event_handler_removed")
    working = _normalize_control_characters(working)
    prompt_text = working.casefold()
    if any(pattern.search(prompt_text) for pattern in _PROMPT_INJECTION_PATTERNS):
        flags.add("prompt_injection_suspected")
    working, secret_flags = _redact_secrets(working)
    flags.update(secret_flags)
    cleaned_text = _normalize_control_characters(working)
    return _PreparedSnapshot(
        content=content,
        sha256=hashlib.sha256(content).hexdigest(),
        cleaned_text=cleaned_text,
        safety_flags=tuple(sorted(flags)),
    )


def _chunk_text(source_id: str, text: str) -> list[dict[str, Any]]:
    if not text:
        return []
    step = CHUNK_SIZE - CHUNK_OVERLAP
    chunks: list[dict[str, Any]] = []
    start = 0
    chunk_index = 0
    previous_end = -1
    while start < len(text):
        end = min(len(text), start + CHUNK_SIZE)
        if end <= previous_end:
            break
        quote = text[start:end]
        chunk_key = f"{source_id}:{start}:{end}".encode()
        chunk_id = f"chk_{hashlib.sha256(chunk_key).hexdigest()[:24]}"
        chunks.append(
            {
                "chunkId": chunk_id,
                "chunkIndex": chunk_index,
                "charStart": start,
                "charEnd": end,
                "quote": quote,
                "quoteSha256": hashlib.sha256(quote.encode("utf-8")).hexdigest(),
            }
        )
        previous_end = end
        chunk_index += 1
        start += step
    return chunks


_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_LATIN_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _index_terms(text: str) -> list[str]:
    folded = text.casefold()
    terms = set(_LATIN_TOKEN_RE.findall(folded))
    for run in _CJK_RUN_RE.findall(folded):
        terms.update(run)
        for index in range(len(run) - 1):
            terms.add(run[index : index + 2])
    return sorted(term for term in terms if term)


def _parse_query(query: Any) -> tuple[str, list[str], list[str], list[str]]:
    cleaned = _clean_text(query, "query", max_length=MAX_QUERY_CHARS)
    folded = cleaned.casefold()
    latin_tokens = list(dict.fromkeys(_LATIN_TOKEN_RE.findall(folded)))
    chinese_runs = list(dict.fromkeys(_CJK_RUN_RE.findall(folded)))
    if not latin_tokens and not chinese_runs:
        raise ResearchKnowledgeValidationError(
            "query 至少需要包含英文、数字或中文关键词"
        )
    required: list[str] = list(latin_tokens)
    for run in chinese_runs:
        if len(run) == 1:
            required.append(run)
        else:
            required.extend(run[index : index + 2] for index in range(len(run) - 1))
    required_unique = list(dict.fromkeys(required))
    if len(required_unique) > MAX_INDEX_TERMS:
        raise ResearchKnowledgeValidationError("query 关键词过多")
    return cleaned, latin_tokens, chinese_runs, required_unique


def _text_matches_query(
    text: str, latin_tokens: list[str], chinese_runs: list[str]
) -> bool:
    folded = text.casefold()
    return all(token in folded for token in latin_tokens) and all(
        run in folded for run in chinese_runs
    )


def _score_query(text: str, latin_tokens: list[str], chinese_runs: list[str]) -> int:
    folded = text.casefold()
    latin_score = sum(folded.count(token) for token in latin_tokens)
    chinese_score = sum(folded.count(run) * 2 for run in chinese_runs)
    return latin_score + chinese_score


_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE research_knowledge_teams (
        team_id TEXT PRIMARY KEY,
        name TEXT NOT NULL CHECK(length(name) > 0),
        primary_kb_id TEXT NOT NULL UNIQUE,
        membership_revision INTEGER NOT NULL CHECK(membership_revision >= 1),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    ) STRICT
    """,
    """
    CREATE TABLE research_knowledge_bases (
        kb_id TEXT PRIMARY KEY,
        team_id TEXT NOT NULL,
        name TEXT NOT NULL,
        is_primary INTEGER NOT NULL CHECK(is_primary IN (0, 1)),
        acl_mode TEXT NOT NULL DEFAULT 'team'
            CHECK(acl_mode IN ('team', 'restricted', 'none')),
        acl_revision INTEGER NOT NULL CHECK(acl_revision >= 1),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(team_id, kb_id),
        FOREIGN KEY(team_id) REFERENCES research_knowledge_teams(team_id)
    ) STRICT
    """,
    """
    CREATE UNIQUE INDEX idx_research_knowledge_primary_kb
        ON research_knowledge_bases(team_id) WHERE is_primary = 1
    """,
    """
    CREATE TABLE research_knowledge_members (
        team_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        role TEXT NOT NULL CHECK(
            role IN (
                'research_lead', 'research_mentor', 'research_assistant',
                'executor', 'independent_reviewer'
            )
        ),
        active INTEGER NOT NULL CHECK(active IN (0, 1)),
        added_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        removed_at TEXT,
        PRIMARY KEY(team_id, member_id),
        FOREIGN KEY(team_id) REFERENCES research_knowledge_teams(team_id)
    ) STRICT
    """,
    """
    CREATE TABLE research_knowledge_acl_grants (
        team_id TEXT NOT NULL,
        kb_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        action TEXT NOT NULL CHECK(action IN ('read', 'propose', 'review', '*')),
        PRIMARY KEY(kb_id, member_id, action),
        FOREIGN KEY(team_id, kb_id)
            REFERENCES research_knowledge_bases(team_id, kb_id),
        FOREIGN KEY(team_id, member_id)
            REFERENCES research_knowledge_members(team_id, member_id)
    ) STRICT
    """,
    """
    CREATE TABLE research_knowledge_memory_policies (
        team_id TEXT PRIMARY KEY,
        enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
        read_kbs_json TEXT NOT NULL,
        propose_kbs_json TEXT NOT NULL,
        review_kbs_json TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK(revision >= 1),
        updated_by TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY(team_id) REFERENCES research_knowledge_teams(team_id)
    ) STRICT
    """,
    """
    CREATE TABLE research_knowledge_snapshots (
        sha256 TEXT PRIMARY KEY CHECK(length(sha256) = 64),
        byte_size INTEGER NOT NULL CHECK(byte_size >= 1),
        relative_path TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL
    ) STRICT
    """,
    """
    CREATE TABLE research_knowledge_sources (
        source_id TEXT PRIMARY KEY,
        team_id TEXT NOT NULL,
        kb_id TEXT NOT NULL,
        snapshot_sha256 TEXT NOT NULL,
        snapshot_bytes INTEGER NOT NULL CHECK(snapshot_bytes >= 1),
        title TEXT NOT NULL,
        content_type TEXT NOT NULL,
        source_url TEXT NOT NULL DEFAULT '',
        retrieved_at TEXT NOT NULL DEFAULT '',
        citation_locator TEXT NOT NULL DEFAULT '',
        derived_text TEXT NOT NULL,
        safety_flags_json TEXT NOT NULL,
        origin TEXT NOT NULL,
        source_type TEXT NOT NULL,
        event_id TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending_review'
            CHECK(status = 'pending_review'),
        ingested_by TEXT NOT NULL,
        ingested_role TEXT NOT NULL,
        ingested_at TEXT NOT NULL,
        UNIQUE(team_id, source_id),
        FOREIGN KEY(team_id, kb_id)
            REFERENCES research_knowledge_bases(team_id, kb_id),
        FOREIGN KEY(snapshot_sha256)
            REFERENCES research_knowledge_snapshots(sha256)
    ) STRICT
    """,
    """
    CREATE UNIQUE INDEX idx_research_knowledge_source_event
        ON research_knowledge_sources(team_id, event_id)
        WHERE event_id <> ''
    """,
    """
    CREATE TABLE research_knowledge_chunks (
        chunk_id TEXT PRIMARY KEY,
        team_id TEXT NOT NULL,
        kb_id TEXT NOT NULL,
        source_id TEXT NOT NULL,
        chunk_index INTEGER NOT NULL CHECK(chunk_index >= 0),
        char_start INTEGER NOT NULL CHECK(char_start >= 0),
        char_end INTEGER NOT NULL CHECK(char_end > char_start),
        quote TEXT NOT NULL,
        quote_sha256 TEXT NOT NULL CHECK(length(quote_sha256) = 64),
        UNIQUE(source_id, chunk_id),
        FOREIGN KEY(team_id, source_id)
            REFERENCES research_knowledge_sources(team_id, source_id),
        FOREIGN KEY(team_id, kb_id)
            REFERENCES research_knowledge_bases(team_id, kb_id)
    ) STRICT
    """,
    """
    CREATE TABLE research_knowledge_search_terms (
        chunk_id TEXT NOT NULL,
        team_id TEXT NOT NULL,
        kb_id TEXT NOT NULL,
        source_id TEXT NOT NULL,
        term TEXT NOT NULL,
        PRIMARY KEY(chunk_id, term),
        FOREIGN KEY(chunk_id) REFERENCES research_knowledge_chunks(chunk_id)
    ) STRICT
    """,
    """
    CREATE INDEX idx_research_knowledge_terms_lookup
        ON research_knowledge_search_terms(team_id, kb_id, term, chunk_id)
    """,
    """
    CREATE INDEX idx_research_knowledge_chunks_team
        ON research_knowledge_chunks(team_id, kb_id, source_id, chunk_index)
    """,
    """
    CREATE TABLE research_knowledge_proposals (
        proposal_id TEXT PRIMARY KEY,
        team_id TEXT NOT NULL,
        kb_id TEXT NOT NULL,
        title TEXT NOT NULL,
        claim TEXT NOT NULL,
        scope TEXT NOT NULL DEFAULT '',
        limitations TEXT NOT NULL DEFAULT '',
        counterexamples_json TEXT NOT NULL,
        evidence_json TEXT NOT NULL,
        supersedes_knowledge_id TEXT NOT NULL DEFAULT '',
        supersedes_version INTEGER,
        status TEXT NOT NULL CHECK(
            status IN ('pending_review', 'accepted', 'rejected')
        ),
        proposed_by TEXT NOT NULL,
        proposed_role TEXT NOT NULL,
        proposed_at TEXT NOT NULL,
        reviewed_by TEXT,
        reviewed_role TEXT,
        reviewed_at TEXT,
        review_decision TEXT CHECK(
            review_decision IS NULL OR review_decision IN ('accept', 'reject')
        ),
        review_summary TEXT,
        rule_version TEXT,
        accepted_knowledge_id TEXT,
        accepted_version INTEGER,
        UNIQUE(team_id, proposal_id),
        FOREIGN KEY(team_id, kb_id)
            REFERENCES research_knowledge_bases(team_id, kb_id)
    ) STRICT
    """,
    """
    CREATE TABLE research_knowledge_formal (
        knowledge_id TEXT NOT NULL,
        version INTEGER NOT NULL CHECK(version >= 1),
        team_id TEXT NOT NULL,
        kb_id TEXT NOT NULL,
        proposal_id TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        claim TEXT NOT NULL,
        scope TEXT NOT NULL,
        limitations TEXT NOT NULL,
        counterexamples_json TEXT NOT NULL,
        evidence_json TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('formal', 'superseded')),
        proposed_by TEXT NOT NULL,
        proposed_role TEXT NOT NULL,
        proposed_at TEXT NOT NULL,
        reviewed_by TEXT NOT NULL,
        reviewed_role TEXT NOT NULL,
        reviewed_at TEXT NOT NULL,
        review_summary TEXT NOT NULL,
        rule_version TEXT NOT NULL,
        created_at TEXT NOT NULL,
        supersedes_knowledge_id TEXT NOT NULL DEFAULT '',
        supersedes_version INTEGER,
        superseded_by_knowledge_id TEXT NOT NULL DEFAULT '',
        superseded_by_version INTEGER,
        PRIMARY KEY(knowledge_id, version),
        UNIQUE(team_id, knowledge_id, version),
        FOREIGN KEY(team_id, kb_id)
            REFERENCES research_knowledge_bases(team_id, kb_id)
    ) STRICT
    """,
    """
    CREATE INDEX idx_research_knowledge_formal_team
        ON research_knowledge_formal(team_id, kb_id, status, knowledge_id)
    """,
    """
    CREATE TABLE research_knowledge_ledger_activity (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        message_id TEXT NOT NULL UNIQUE,
        event_id TEXT NOT NULL UNIQUE,
        team_id TEXT NOT NULL,
        topic TEXT NOT NULL,
        aggregate_type TEXT NOT NULL,
        aggregate_id TEXT NOT NULL,
        aggregate_revision INTEGER NOT NULL CHECK(aggregate_revision >= 1),
        occurred_at TEXT NOT NULL,
        request_digest TEXT NOT NULL DEFAULT '',
        payload_summary_json TEXT NOT NULL,
        source_id TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    ) STRICT
    """,
    """
    CREATE TRIGGER trg_research_knowledge_source_no_update
    BEFORE UPDATE ON research_knowledge_sources
    BEGIN
        SELECT RAISE(ABORT, 'research_knowledge_source_is_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_research_knowledge_source_no_delete
    BEFORE DELETE ON research_knowledge_sources
    BEGIN
        SELECT RAISE(ABORT, 'research_knowledge_source_is_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_research_knowledge_snapshot_no_update
    BEFORE UPDATE ON research_knowledge_snapshots
    BEGIN
        SELECT RAISE(ABORT, 'research_knowledge_snapshot_is_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_research_knowledge_snapshot_no_delete
    BEFORE DELETE ON research_knowledge_snapshots
    BEGIN
        SELECT RAISE(ABORT, 'research_knowledge_snapshot_is_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_research_knowledge_proposal_immutable_content
    BEFORE UPDATE ON research_knowledge_proposals
    WHEN NEW.team_id IS NOT OLD.team_id
        OR NEW.kb_id IS NOT OLD.kb_id
        OR NEW.title IS NOT OLD.title
        OR NEW.claim IS NOT OLD.claim
        OR NEW.scope IS NOT OLD.scope
        OR NEW.limitations IS NOT OLD.limitations
        OR NEW.counterexamples_json IS NOT OLD.counterexamples_json
        OR NEW.evidence_json IS NOT OLD.evidence_json
        OR NEW.supersedes_knowledge_id IS NOT OLD.supersedes_knowledge_id
        OR NEW.supersedes_version IS NOT OLD.supersedes_version
        OR NEW.proposed_by IS NOT OLD.proposed_by
        OR NEW.proposed_role IS NOT OLD.proposed_role
        OR NEW.proposed_at IS NOT OLD.proposed_at
    BEGIN
        SELECT RAISE(ABORT, 'research_knowledge_proposal_content_is_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_research_knowledge_proposal_no_delete
    BEFORE DELETE ON research_knowledge_proposals
    BEGIN
        SELECT RAISE(ABORT, 'research_knowledge_proposal_is_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_research_knowledge_formal_immutable
    BEFORE UPDATE ON research_knowledge_formal
    WHEN NEW.knowledge_id IS NOT OLD.knowledge_id
        OR NEW.version IS NOT OLD.version
        OR NEW.team_id IS NOT OLD.team_id
        OR NEW.kb_id IS NOT OLD.kb_id
        OR NEW.proposal_id IS NOT OLD.proposal_id
        OR NEW.title IS NOT OLD.title
        OR NEW.claim IS NOT OLD.claim
        OR NEW.scope IS NOT OLD.scope
        OR NEW.limitations IS NOT OLD.limitations
        OR NEW.counterexamples_json IS NOT OLD.counterexamples_json
        OR NEW.evidence_json IS NOT OLD.evidence_json
        OR NEW.proposed_by IS NOT OLD.proposed_by
        OR NEW.proposed_role IS NOT OLD.proposed_role
        OR NEW.proposed_at IS NOT OLD.proposed_at
        OR NEW.reviewed_by IS NOT OLD.reviewed_by
        OR NEW.reviewed_role IS NOT OLD.reviewed_role
        OR NEW.reviewed_at IS NOT OLD.reviewed_at
        OR NEW.review_summary IS NOT OLD.review_summary
        OR NEW.rule_version IS NOT OLD.rule_version
        OR NEW.created_at IS NOT OLD.created_at
        OR NEW.supersedes_knowledge_id IS NOT OLD.supersedes_knowledge_id
        OR NEW.supersedes_version IS NOT OLD.supersedes_version
        OR OLD.status = 'superseded'
        OR (OLD.status = 'formal' AND NEW.status = 'formal'
            AND (NEW.superseded_by_knowledge_id IS NOT OLD.superseded_by_knowledge_id
                 OR NEW.superseded_by_version IS NOT OLD.superseded_by_version))
    BEGIN
        SELECT RAISE(ABORT, 'research_knowledge_formal_is_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_research_knowledge_formal_no_delete
    BEFORE DELETE ON research_knowledge_formal
    BEGIN
        SELECT RAISE(ABORT, 'research_knowledge_formal_is_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_research_knowledge_activity_no_update
    BEFORE UPDATE ON research_knowledge_ledger_activity
    BEGIN
        SELECT RAISE(ABORT, 'research_knowledge_activity_is_immutable');
    END
    """,
    """
    CREATE TRIGGER trg_research_knowledge_activity_no_delete
    BEFORE DELETE ON research_knowledge_ledger_activity
    BEGIN
        SELECT RAISE(ABORT, 'research_knowledge_activity_is_immutable');
    END
    """,
)

_REQUIRED_TABLES = frozenset(
    {
        "research_knowledge_teams",
        "research_knowledge_bases",
        "research_knowledge_members",
        "research_knowledge_acl_grants",
        "research_knowledge_memory_policies",
        "research_knowledge_snapshots",
        "research_knowledge_sources",
        "research_knowledge_chunks",
        "research_knowledge_search_terms",
        "research_knowledge_proposals",
        "research_knowledge_formal",
        "research_knowledge_ledger_activity",
    }
)


class ResearchKnowledgeService:
    """科研知识服务：每次操作独立连接，写入显式使用 BEGIN IMMEDIATE。"""

    def __init__(
        self,
        database_path: str | Path,
        content_root: str | Path,
        *,
        ledger: Any | None = None,
        busy_timeout_ms: int = 5000,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        raw_database = str(database_path).strip() if database_path is not None else ""
        if not raw_database:
            raise ResearchKnowledgeValidationError("database_path 不能为空")
        lowered_database = raw_database.lower()
        if lowered_database == ":memory:" or (
            lowered_database.startswith("file:")
            and (":memory:" in lowered_database or "mode=memory" in lowered_database)
        ):
            raise ResearchKnowledgeValidationError(
                "科研知识库必须使用文件数据库，不能使用 :memory:"
            )
        self.database_path = Path(database_path)
        if self.database_path.exists() and self.database_path.is_dir():
            raise ResearchKnowledgeValidationError("database_path 不能是目录")
        raw_content_root = str(content_root).strip() if content_root is not None else ""
        if not raw_content_root:
            raise ResearchKnowledgeValidationError("content_root 不能为空")
        self.content_root = Path(content_root)
        if self.content_root.exists() and not self.content_root.is_dir():
            raise ResearchKnowledgeValidationError("content_root 必须是目录路径")
        timeout = _clean_non_negative_int(busy_timeout_ms, "busy_timeout_ms")
        if timeout < 1:
            raise ResearchKnowledgeValidationError("busy_timeout_ms 必须大于 0")
        self._busy_timeout_ms = timeout
        self._clock = clock or (lambda: datetime.now(UTC))
        self._ledger = ledger
        try:
            self.database_path.parent.mkdir(parents=True, exist_ok=True)
            self.content_root.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise ResearchKnowledgeStorageError(f"无法创建存储目录: {error}") from error
        self._initialize()

    # ------------------------------------------------------------------
    # 基础设施
    # ------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            str(self.database_path),
            timeout=self._busy_timeout_ms / 1000.0,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout={self._busy_timeout_ms}")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA trusted_schema=OFF")
        return connection

    def _initialize(self) -> None:
        try:
            connection = self._connect()
            try:
                mode_row = connection.execute("PRAGMA journal_mode=WAL").fetchone()
                mode = str(mode_row[0]).lower() if mode_row else ""
                if mode != "wal":
                    raise ResearchKnowledgeSchemaError(
                        f"科研知识库需要 WAL 模式，当前 journal_mode={mode or 'unknown'}"
                    )
                connection.execute("BEGIN IMMEDIATE")
                try:
                    version = int(
                        connection.execute("PRAGMA user_version").fetchone()[0]
                    )
                    if version > SCHEMA_VERSION:
                        raise ResearchKnowledgeSchemaError(
                            f"数据库模式版本 {version} 高于当前支持的 {SCHEMA_VERSION}"
                        )
                    names = {
                        str(row[0])
                        for row in connection.execute(
                            "SELECT name FROM sqlite_schema "
                            "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                        )
                    }
                    if version == 0:
                        if names:
                            raise ResearchKnowledgeSchemaError(
                                "无法把已有未版本化数据表当作科研知识库初始化"
                            )
                        for statement in _SCHEMA_STATEMENTS:
                            connection.execute(statement)
                        connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                    elif version == SCHEMA_VERSION:
                        missing = _REQUIRED_TABLES - names
                        if missing:
                            raise ResearchKnowledgeSchemaError(
                                f"科研知识库数据库缺少数据表: {sorted(missing)}"
                            )
                    else:
                        raise ResearchKnowledgeSchemaError(
                            f"不支持的科研知识库模式版本 {version}"
                        )
                    connection.execute("COMMIT")
                except BaseException:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                    raise
            finally:
                connection.close()
        except ResearchKnowledgeError:
            raise
        except sqlite3.Error as error:
            raise ResearchKnowledgeSchemaError(f"数据库初始化失败: {error}") from error

    def _assert_schema(self, connection: sqlite3.Connection) -> None:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version != SCHEMA_VERSION:
            raise ResearchKnowledgeSchemaError(
                f"科研知识库模式版本 {version} 与要求的 {SCHEMA_VERSION} 不一致"
            )

    def _now(self) -> str:
        value = self._clock()
        if not isinstance(value, datetime):
            raise ResearchKnowledgeValidationError("clock 必须返回 datetime")
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return (
            value.astimezone(UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )

    def _execute_read(self, operation: Callable[[sqlite3.Connection], Any]) -> Any:
        connection = self._connect()
        try:
            self._assert_schema(connection)
            connection.execute("BEGIN")
            try:
                result = operation(connection)
                connection.execute("COMMIT")
                return result
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        finally:
            connection.close()

    def _execute_write(self, mutation: Callable[[sqlite3.Connection, str], Any]) -> Any:
        connection = self._connect()
        try:
            self._assert_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                result = mutation(connection, self._now())
                connection.execute("COMMIT")
                return result
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        finally:
            connection.close()

    # ------------------------------------------------------------------
    # 团队、成员、ACL、Policy 与实时授权
    # ------------------------------------------------------------------

    def provision_team(
        self,
        team_id: str,
        name: str,
        lead_id: str,
        knowledge_base_id: str | None = None,
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_name = _clean_text(name, "name", max_length=300)
        normalized_lead = _clean_identifier(lead_id, "lead_id")
        kb_id = (
            _clean_identifier(knowledge_base_id, "knowledge_base_id")
            if knowledge_base_id is not None
            else _new_id("kb")
        )

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            existing = connection.execute(
                "SELECT membership_revision FROM research_knowledge_teams WHERE team_id=?",
                (normalized_team,),
            ).fetchone()
            if existing is not None:
                raise ResearchKnowledgeRevisionConflictError(
                    f"团队 {normalized_team!r} 已初始化",
                    aggregate_type="team",
                    aggregate_id=normalized_team,
                    expected_revision=0,
                    current_revision=int(existing["membership_revision"]),
                )
            duplicate_kb = connection.execute(
                "SELECT 1 FROM research_knowledge_bases WHERE kb_id=?", (kb_id,)
            ).fetchone()
            if duplicate_kb is not None:
                raise ResearchKnowledgeValidationError(
                    f"知识库 {kb_id!r} 已被其他团队使用"
                )
            connection.execute(
                "INSERT INTO research_knowledge_teams ("
                "team_id, name, primary_kb_id, membership_revision, created_at, updated_at"
                ") VALUES (?, ?, ?, 1, ?, ?)",
                (normalized_team, normalized_name, kb_id, now, now),
            )
            connection.execute(
                "INSERT INTO research_knowledge_bases ("
                "kb_id, team_id, name, is_primary, acl_mode, acl_revision, "
                "created_at, updated_at"
                ") VALUES (?, ?, ?, 1, 'team', 1, ?, ?)",
                (kb_id, normalized_team, f"{normalized_name} 主知识库", now, now),
            )
            connection.execute(
                "INSERT INTO research_knowledge_members ("
                "team_id, member_id, role, active, added_at, updated_at, removed_at"
                ") VALUES (?, ?, ?, 1, ?, ?, NULL)",
                (
                    normalized_team,
                    normalized_lead,
                    Role.RESEARCH_LEAD.value,
                    now,
                    now,
                ),
            )
            return self._team_snapshot(connection, normalized_team)

        return self._execute_write(mutate)

    def get_team(self, team_id: str) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        return self._execute_read(
            lambda connection: self._team_snapshot(connection, normalized_team)
        )

    def get_member(self, team_id: str, member_id: str) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_member = _clean_identifier(member_id, "member_id")

        def read(connection: sqlite3.Connection) -> dict[str, Any]:
            row = connection.execute(
                "SELECT * FROM research_knowledge_members "
                "WHERE team_id=? AND member_id=?",
                (normalized_team, normalized_member),
            ).fetchone()
            if row is None:
                raise ResearchKnowledgeNotFoundError(
                    f"成员 {normalized_member!r} 不存在于团队 {normalized_team!r}"
                )
            return self._member_snapshot(row)

        return self._execute_read(read)

    def add_member(
        self,
        team_id: str,
        actor: Actor,
        *,
        member_id: str,
        role: str | Role,
        expected_revision: int,
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        normalized_member = _clean_identifier(member_id, "member_id")
        normalized_role = _normalize_role(role)
        expected = _clean_non_negative_int(expected_revision, "expected_revision")

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            team = self._require_persistent_lead(
                connection,
                normalized_team,
                normalized_actor,
                command="add_member",
            )
            self._require_revision(
                expected,
                int(team["membership_revision"]),
                aggregate_type="team_membership",
                aggregate_id=normalized_team,
            )
            existing = connection.execute(
                "SELECT 1 FROM research_knowledge_members "
                "WHERE team_id=? AND member_id=?",
                (normalized_team, normalized_member),
            ).fetchone()
            if existing is not None:
                raise ResearchKnowledgeValidationError(
                    f"成员 {normalized_member!r} 已存在，已移除成员不能通过新增复活"
                )
            new_revision = int(team["membership_revision"]) + 1
            connection.execute(
                "INSERT INTO research_knowledge_members ("
                "team_id, member_id, role, active, added_at, updated_at, removed_at"
                ") VALUES (?, ?, ?, 1, ?, ?, NULL)",
                (normalized_team, normalized_member, normalized_role, now, now),
            )
            connection.execute(
                "UPDATE research_knowledge_teams SET membership_revision=?, updated_at=? "
                "WHERE team_id=?",
                (new_revision, now, normalized_team),
            )
            return self._member_operation_result(
                connection, normalized_team, normalized_member
            )

        return self._execute_write(mutate)

    def update_member_role(
        self,
        team_id: str,
        actor: Actor,
        *,
        member_id: str,
        role: str | Role,
        expected_revision: int,
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        normalized_member = _clean_identifier(member_id, "member_id")
        normalized_role = _normalize_role(role)
        expected = _clean_non_negative_int(expected_revision, "expected_revision")

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            team = self._require_persistent_lead(
                connection,
                normalized_team,
                normalized_actor,
                command="update_member_role",
            )
            self._require_revision(
                expected,
                int(team["membership_revision"]),
                aggregate_type="team_membership",
                aggregate_id=normalized_team,
            )
            row = connection.execute(
                "SELECT * FROM research_knowledge_members "
                "WHERE team_id=? AND member_id=?",
                (normalized_team, normalized_member),
            ).fetchone()
            if row is None:
                raise ResearchKnowledgeNotFoundError(
                    f"成员 {normalized_member!r} 不存在"
                )
            if not row["active"]:
                raise ResearchKnowledgeIllegalTransitionError(
                    "已移除成员不能修改角色",
                    aggregate_type="member",
                    aggregate_id=normalized_member,
                    current_status="removed",
                    command="update_member_role",
                )
            if row["role"] == normalized_role:
                raise ResearchKnowledgeValidationError("成员角色未发生变化")
            if row["role"] == Role.RESEARCH_LEAD.value:
                other_leads = connection.execute(
                    "SELECT COUNT(*) FROM research_knowledge_members "
                    "WHERE team_id=? AND active=1 AND role=? AND member_id<>?",
                    (
                        normalized_team,
                        Role.RESEARCH_LEAD.value,
                        normalized_member,
                    ),
                ).fetchone()[0]
                if (
                    int(other_leads) == 0
                    and normalized_role != Role.RESEARCH_LEAD.value
                ):
                    raise ResearchKnowledgeValidationError(
                        "团队必须至少保留一名 active research_lead"
                    )
            new_revision = int(team["membership_revision"]) + 1
            connection.execute(
                "UPDATE research_knowledge_members SET role=?, updated_at=? "
                "WHERE team_id=? AND member_id=?",
                (normalized_role, now, normalized_team, normalized_member),
            )
            connection.execute(
                "UPDATE research_knowledge_teams SET membership_revision=?, updated_at=? "
                "WHERE team_id=?",
                (new_revision, now, normalized_team),
            )
            return self._member_operation_result(
                connection, normalized_team, normalized_member
            )

        return self._execute_write(mutate)

    def remove_member(
        self,
        team_id: str,
        actor: Actor,
        *,
        member_id: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        normalized_member = _clean_identifier(member_id, "member_id")
        expected = _clean_non_negative_int(expected_revision, "expected_revision")

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            team = self._require_persistent_lead(
                connection,
                normalized_team,
                normalized_actor,
                command="remove_member",
            )
            self._require_revision(
                expected,
                int(team["membership_revision"]),
                aggregate_type="team_membership",
                aggregate_id=normalized_team,
            )
            row = connection.execute(
                "SELECT * FROM research_knowledge_members "
                "WHERE team_id=? AND member_id=?",
                (normalized_team, normalized_member),
            ).fetchone()
            if row is None:
                raise ResearchKnowledgeNotFoundError(
                    f"成员 {normalized_member!r} 不存在"
                )
            if not row["active"]:
                raise ResearchKnowledgeIllegalTransitionError(
                    "成员已被移除",
                    aggregate_type="member",
                    aggregate_id=normalized_member,
                    current_status="removed",
                    command="remove_member",
                )
            if row["role"] == Role.RESEARCH_LEAD.value:
                other_leads = connection.execute(
                    "SELECT COUNT(*) FROM research_knowledge_members "
                    "WHERE team_id=? AND active=1 AND role=? AND member_id<>?",
                    (
                        normalized_team,
                        Role.RESEARCH_LEAD.value,
                        normalized_member,
                    ),
                ).fetchone()[0]
                if int(other_leads) == 0:
                    raise ResearchKnowledgeValidationError(
                        "团队必须至少保留一名 active research_lead"
                    )
            new_revision = int(team["membership_revision"]) + 1
            connection.execute(
                "UPDATE research_knowledge_members "
                "SET active=0, updated_at=?, removed_at=? "
                "WHERE team_id=? AND member_id=?",
                (now, now, normalized_team, normalized_member),
            )
            connection.execute(
                "DELETE FROM research_knowledge_acl_grants "
                "WHERE team_id=? AND member_id=?",
                (normalized_team, normalized_member),
            )
            connection.execute(
                "UPDATE research_knowledge_teams SET membership_revision=?, updated_at=? "
                "WHERE team_id=?",
                (new_revision, now, normalized_team),
            )
            return self._member_operation_result(
                connection, normalized_team, normalized_member
            )

        return self._execute_write(mutate)

    def get_knowledge_base(
        self, team_id: str, kb_id: str | None = None
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        requested_kb = _clean_identifier(kb_id, "kb_id") if kb_id is not None else None

        def read(connection: sqlite3.Connection) -> dict[str, Any]:
            resolved = requested_kb or self._primary_kb_id(connection, normalized_team)
            row = connection.execute(
                "SELECT * FROM research_knowledge_bases WHERE team_id=? AND kb_id=?",
                (normalized_team, resolved),
            ).fetchone()
            if row is None:
                raise ResearchKnowledgeNotFoundError(
                    f"知识库 {resolved!r} 不存在于团队 {normalized_team!r}"
                )
            return self._knowledge_base_snapshot(connection, row)

        return self._execute_read(read)

    def update_kb_acl(
        self,
        team_id: str,
        actor: Actor,
        *,
        kb_id: str | None = None,
        mode: str,
        grants: Mapping[str, Any] | Iterable[tuple[str, Any]] | None = None,
        expected_revision: int,
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        requested_kb = _clean_identifier(kb_id, "kb_id") if kb_id is not None else None
        if not isinstance(mode, str) or mode.strip() not in ACL_MODES:
            raise ResearchKnowledgeValidationError(
                f"ACL mode 必须是 {sorted(ACL_MODES)} 之一"
            )
        normalized_mode = mode.strip()
        normalized_grants = self._normalize_grants(grants)
        expected = _clean_non_negative_int(expected_revision, "expected_revision")
        if normalized_mode != "restricted" and normalized_grants:
            raise ResearchKnowledgeValidationError(
                "只有 restricted ACL 可以配置显式 grants"
            )

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            self._require_persistent_lead(
                connection,
                normalized_team,
                normalized_actor,
                command="update_kb_acl",
            )
            resolved = requested_kb or self._primary_kb_id(connection, normalized_team)
            row = connection.execute(
                "SELECT * FROM research_knowledge_bases WHERE team_id=? AND kb_id=?",
                (normalized_team, resolved),
            ).fetchone()
            if row is None:
                raise ResearchKnowledgeNotFoundError(
                    f"知识库 {resolved!r} 不存在于团队 {normalized_team!r}"
                )
            self._require_revision(
                expected,
                int(row["acl_revision"]),
                aggregate_type="knowledge_base_acl",
                aggregate_id=resolved,
            )
            for member_id in normalized_grants:
                member = connection.execute(
                    "SELECT active FROM research_knowledge_members "
                    "WHERE team_id=? AND member_id=?",
                    (normalized_team, member_id),
                ).fetchone()
                if member is None or not member["active"]:
                    raise ResearchKnowledgeValidationError(
                        f"ACL grant 只能授予团队内 active 成员: {member_id!r}"
                    )
            new_revision = int(row["acl_revision"]) + 1
            connection.execute(
                "UPDATE research_knowledge_bases SET acl_mode=?, acl_revision=?, updated_at=? "
                "WHERE team_id=? AND kb_id=?",
                (normalized_mode, new_revision, now, normalized_team, resolved),
            )
            connection.execute(
                "DELETE FROM research_knowledge_acl_grants WHERE team_id=? AND kb_id=?",
                (normalized_team, resolved),
            )
            for member_id in sorted(normalized_grants):
                for action in sorted(normalized_grants[member_id]):
                    connection.execute(
                        "INSERT INTO research_knowledge_acl_grants ("
                        "team_id, kb_id, member_id, action"
                        ") VALUES (?, ?, ?, ?)",
                        (normalized_team, resolved, member_id, action),
                    )
            updated = connection.execute(
                "SELECT * FROM research_knowledge_bases WHERE team_id=? AND kb_id=?",
                (normalized_team, resolved),
            ).fetchone()
            return self._knowledge_base_snapshot(connection, updated)

        return self._execute_write(mutate)

    def configure_memory_policy(
        self,
        team_id: str,
        actor: Actor,
        *,
        expected_revision: int,
        enabled: bool = True,
        read_knowledge_base_ids: Sequence[str] | None = None,
        propose_knowledge_base_ids: Sequence[str] | None = None,
        review_knowledge_base_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        expected = _clean_non_negative_int(expected_revision, "expected_revision")
        if not isinstance(enabled, bool):
            raise ResearchKnowledgeValidationError("enabled 必须是 bool")
        read_kbs = self._normalize_kb_id_list(
            read_knowledge_base_ids, "read_knowledge_base_ids"
        )
        propose_kbs = self._normalize_kb_id_list(
            propose_knowledge_base_ids, "propose_knowledge_base_ids"
        )
        review_kbs = self._normalize_kb_id_list(
            review_knowledge_base_ids, "review_knowledge_base_ids"
        )

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            self._require_persistent_lead(
                connection,
                normalized_team,
                normalized_actor,
                command="configure_memory_policy",
            )
            existing = connection.execute(
                "SELECT * FROM research_knowledge_memory_policies WHERE team_id=?",
                (normalized_team,),
            ).fetchone()
            current_revision = int(existing["revision"]) if existing else 0
            self._require_revision(
                expected,
                current_revision,
                aggregate_type="memory_policy",
                aggregate_id=normalized_team,
            )
            if existing is None:
                final_read = read_kbs if read_kbs is not None else []
                final_propose = propose_kbs if propose_kbs is not None else []
                final_review = review_kbs if review_kbs is not None else []
                new_revision = 1
                connection.execute(
                    "INSERT INTO research_knowledge_memory_policies ("
                    "team_id, enabled, read_kbs_json, propose_kbs_json, review_kbs_json, "
                    "revision, updated_by, updated_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        normalized_team,
                        1 if enabled else 0,
                        _dump_canonical(final_read),
                        _dump_canonical(final_propose),
                        _dump_canonical(final_review),
                        new_revision,
                        normalized_actor.actor_id,
                        now,
                    ),
                )
            else:
                final_read = (
                    read_kbs
                    if read_kbs is not None
                    else json.loads(existing["read_kbs_json"])
                )
                final_propose = (
                    propose_kbs
                    if propose_kbs is not None
                    else json.loads(existing["propose_kbs_json"])
                )
                final_review = (
                    review_kbs
                    if review_kbs is not None
                    else json.loads(existing["review_kbs_json"])
                )
                new_revision = current_revision + 1
                connection.execute(
                    "UPDATE research_knowledge_memory_policies SET "
                    "enabled=?, read_kbs_json=?, propose_kbs_json=?, review_kbs_json=?, "
                    "revision=?, updated_by=?, updated_at=? WHERE team_id=?",
                    (
                        1 if enabled else 0,
                        _dump_canonical(final_read),
                        _dump_canonical(final_propose),
                        _dump_canonical(final_review),
                        new_revision,
                        normalized_actor.actor_id,
                        now,
                        normalized_team,
                    ),
                )
            policy = connection.execute(
                "SELECT * FROM research_knowledge_memory_policies WHERE team_id=?",
                (normalized_team,),
            ).fetchone()
            return self._policy_snapshot(policy)

        return self._execute_write(mutate)

    def explain_access(
        self,
        team_id: str,
        actor: Actor,
        action: str,
        kb_id: str | None = None,
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        normalized_action = _clean_action(action)
        requested_kb = _clean_identifier(kb_id, "kb_id") if kb_id is not None else None

        def read(connection: sqlite3.Connection) -> dict[str, Any]:
            return self._evaluate_access(
                connection,
                normalized_team,
                normalized_actor,
                normalized_action,
                requested_kb,
            )

        return self._execute_read(read)

    # ------------------------------------------------------------------
    # 内部授权与快照转换
    # ------------------------------------------------------------------

    def _require_revision(
        self,
        expected: int,
        current: int,
        *,
        aggregate_type: str,
        aggregate_id: str,
    ) -> None:
        if expected != current:
            raise ResearchKnowledgeRevisionConflictError(
                f"{aggregate_type} {aggregate_id!r} 修订冲突: "
                f"expected={expected}, current={current}",
                aggregate_type=aggregate_type,
                aggregate_id=aggregate_id,
                expected_revision=expected,
                current_revision=current,
            )

    def _primary_kb_id(self, connection: sqlite3.Connection, team_id: str) -> str:
        row = connection.execute(
            "SELECT primary_kb_id FROM research_knowledge_teams WHERE team_id=?",
            (team_id,),
        ).fetchone()
        if row is None:
            raise ResearchKnowledgeNotFoundError(f"团队 {team_id!r} 尚未初始化")
        return str(row["primary_kb_id"])

    def _require_persistent_lead(
        self,
        connection: sqlite3.Connection,
        team_id: str,
        actor: Actor,
        *,
        command: str,
    ) -> sqlite3.Row:
        team = connection.execute(
            "SELECT * FROM research_knowledge_teams WHERE team_id=?", (team_id,)
        ).fetchone()
        if team is None:
            raise ResearchKnowledgePermissionError(
                "团队尚未初始化",
                command=command,
                actor_id=actor.actor_id,
                role=actor.role,
                reason="team_not_provisioned",
            )
        member = connection.execute(
            "SELECT * FROM research_knowledge_members WHERE team_id=? AND member_id=?",
            (team_id, actor.actor_id),
        ).fetchone()
        if member is None or not member["active"]:
            raise ResearchKnowledgePermissionError(
                "只有当前团队 active research_lead 可以执行治理命令",
                command=command,
                actor_id=actor.actor_id,
                role=actor.role,
                reason="member_removed"
                if member is not None
                else "team_membership_required",
            )
        if member["role"] != actor.role:
            raise ResearchKnowledgePermissionError(
                "Actor.role 与持久化成员角色不一致",
                command=command,
                actor_id=actor.actor_id,
                role=actor.role,
                reason="actor_role_mismatch",
            )
        if member["role"] != Role.RESEARCH_LEAD.value:
            raise ResearchKnowledgePermissionError(
                "该命令仅允许 research_lead",
                command=command,
                actor_id=actor.actor_id,
                role=actor.role,
                reason="research_lead_required",
            )
        return team

    def _evaluate_access(
        self,
        connection: sqlite3.Connection,
        team_id: str,
        actor: Actor,
        action: str,
        requested_kb: str | None,
    ) -> dict[str, Any]:
        team = connection.execute(
            "SELECT * FROM research_knowledge_teams WHERE team_id=?", (team_id,)
        ).fetchone()
        resolved_kb = requested_kb
        if resolved_kb is None and team is not None:
            resolved_kb = str(team["primary_kb_id"])
        member = connection.execute(
            "SELECT * FROM research_knowledge_members WHERE team_id=? AND member_id=?",
            (team_id, actor.actor_id),
        ).fetchone()
        team_member = bool(team is not None and member is not None and member["active"])
        persisted_role = str(member["role"]) if member is not None else None
        role_matches = persisted_role == actor.role

        kb_row = None
        if team is not None and resolved_kb is not None:
            kb_row = connection.execute(
                "SELECT * FROM research_knowledge_bases WHERE team_id=? AND kb_id=?",
                (team_id, resolved_kb),
            ).fetchone()
        acl_allowed = False
        acl_reason = "knowledge_base_not_found"
        if kb_row is not None:
            mode = str(kb_row["acl_mode"])
            effective_role = persisted_role or actor.role
            if mode == "team":
                if action in {"read", "propose"}:
                    acl_allowed = True
                else:
                    acl_allowed = effective_role in REVIEW_ROLES
                acl_reason = "allowed" if acl_allowed else "review_role_required"
            elif mode == "restricted":
                grant = connection.execute(
                    "SELECT 1 FROM research_knowledge_acl_grants "
                    "WHERE team_id=? AND kb_id=? AND member_id=? "
                    "AND action IN (?, '*')",
                    (team_id, resolved_kb, actor.actor_id, action),
                ).fetchone()
                acl_allowed = grant is not None
                acl_reason = "allowed" if acl_allowed else "acl_grant_required"
            else:
                acl_allowed = False
                acl_reason = "acl_none"

        policy = connection.execute(
            "SELECT * FROM research_knowledge_memory_policies WHERE team_id=?",
            (team_id,),
        ).fetchone()
        policy_configured = policy is not None
        policy_enabled = bool(policy is not None and policy["enabled"])
        policy_allowed = False
        policy_reason = "memory_policy_not_configured"
        if policy is not None:
            if not policy_enabled:
                policy_reason = "memory_policy_disabled"
            else:
                field = {
                    "read": "read_kbs_json",
                    "propose": "propose_kbs_json",
                    "review": "review_kbs_json",
                }[action]
                allowed_kbs = json.loads(policy[field])
                policy_allowed = not allowed_kbs or (
                    resolved_kb is not None and resolved_kb in allowed_kbs
                )
                policy_reason = (
                    "allowed"
                    if policy_allowed
                    else "memory_policy_knowledge_base_denied"
                )

        allowed = team_member and role_matches and acl_allowed and policy_allowed
        if team is None:
            reason = "team_not_provisioned"
        elif member is None:
            reason = "team_membership_required"
        elif not member["active"]:
            reason = "member_removed"
        elif not role_matches:
            reason = "actor_role_mismatch"
        elif kb_row is None or not acl_allowed:
            reason = acl_reason
        elif not policy_configured or not policy_enabled or not policy_allowed:
            reason = policy_reason
        else:
            reason = "allowed"
        return {
            "teamId": team_id,
            "actorId": actor.actor_id,
            "role": actor.role,
            "persistedRole": persisted_role,
            "action": action,
            "knowledgeBaseId": resolved_kb,
            "teamMember": team_member,
            "roleMatches": role_matches,
            "aclAllowed": acl_allowed,
            "memoryPolicyConfigured": policy_configured,
            "memoryPolicyEnabled": policy_enabled,
            "memoryPolicyAllowed": policy_allowed,
            "allowed": allowed,
            "reason": reason,
        }

    def _require_access(
        self,
        connection: sqlite3.Connection,
        team_id: str,
        actor: Actor,
        action: str,
        kb_id: str | None,
        *,
        command: str,
    ) -> dict[str, Any]:
        access = self._evaluate_access(connection, team_id, actor, action, kb_id)
        if not access["allowed"]:
            raise ResearchKnowledgePermissionError(
                f"{command} 被拒绝: {access['reason']}",
                command=command,
                actor_id=actor.actor_id,
                role=actor.role,
                reason=str(access["reason"]),
            )
        return access

    def _normalize_kb_id_list(
        self, value: Sequence[str] | None, field: str
    ) -> list[str] | None:
        if value is None:
            return None
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            raise ResearchKnowledgeValidationError(f"{field} 必须是字符串序列")
        normalized = {_clean_identifier(item, f"{field}[]") for item in value}
        return sorted(normalized)

    def _normalize_grants(
        self,
        grants: Mapping[str, Any] | Iterable[tuple[str, Any]] | None,
    ) -> dict[str, list[str]]:
        if grants is None:
            return {}
        if isinstance(grants, Mapping):
            items = list(grants.items())
        else:
            try:
                items = list(grants)
            except TypeError as error:
                raise ResearchKnowledgeValidationError(
                    "grants 必须是 member_id 到 actions 的映射"
                ) from error
        normalized: dict[str, set[str]] = {}
        for item in items:
            if (
                isinstance(item, (str, bytes))
                or not isinstance(item, Sequence)
                or len(item) != 2
            ):
                raise ResearchKnowledgeValidationError(
                    "grants 的每一项必须是 (member_id, actions)"
                )
            member_id = _clean_identifier(item[0], "grants.member_id")
            raw_actions = item[1]
            if isinstance(raw_actions, str):
                action_values = [raw_actions]
            elif isinstance(raw_actions, Sequence):
                action_values = list(raw_actions)
            else:
                raise ResearchKnowledgeValidationError(
                    "grants.actions 必须是 action 或 action 序列"
                )
            normalized[member_id] = {
                _clean_action(action, allow_wildcard=True) for action in action_values
            }
            if not normalized[member_id]:
                raise ResearchKnowledgeValidationError("grant actions 不能为空")
        return {
            member_id: sorted(actions)
            for member_id, actions in sorted(normalized.items())
        }

    def _team_snapshot(
        self, connection: sqlite3.Connection, team_id: str
    ) -> dict[str, Any]:
        team = connection.execute(
            "SELECT * FROM research_knowledge_teams WHERE team_id=?", (team_id,)
        ).fetchone()
        if team is None:
            raise ResearchKnowledgeNotFoundError(f"团队 {team_id!r} 不存在")
        members = [
            self._member_snapshot(row)
            for row in connection.execute(
                "SELECT * FROM research_knowledge_members "
                "WHERE team_id=? ORDER BY member_id ASC",
                (team_id,),
            ).fetchall()
        ]
        bases = [
            self._knowledge_base_snapshot(connection, row)
            for row in connection.execute(
                "SELECT * FROM research_knowledge_bases "
                "WHERE team_id=? ORDER BY is_primary DESC, kb_id ASC",
                (team_id,),
            ).fetchall()
        ]
        policy_row = connection.execute(
            "SELECT * FROM research_knowledge_memory_policies WHERE team_id=?",
            (team_id,),
        ).fetchone()
        return {
            "teamId": team["team_id"],
            "name": team["name"],
            "primaryKnowledgeBaseId": team["primary_kb_id"],
            "revision": int(team["membership_revision"]),
            "membershipRevision": int(team["membership_revision"]),
            "members": members,
            "knowledgeBases": bases,
            "memoryPolicy": self._policy_snapshot(policy_row) if policy_row else None,
            "createdAt": team["created_at"],
            "updatedAt": team["updated_at"],
        }

    def _member_snapshot(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "teamId": row["team_id"],
            "memberId": row["member_id"],
            "role": row["role"],
            "active": bool(row["active"]),
            "addedAt": row["added_at"],
            "updatedAt": row["updated_at"],
            "removedAt": row["removed_at"],
        }

    def _member_operation_result(
        self, connection: sqlite3.Connection, team_id: str, member_id: str
    ) -> dict[str, Any]:
        row = connection.execute(
            "SELECT * FROM research_knowledge_members WHERE team_id=? AND member_id=?",
            (team_id, member_id),
        ).fetchone()
        revision = int(
            connection.execute(
                "SELECT membership_revision FROM research_knowledge_teams WHERE team_id=?",
                (team_id,),
            ).fetchone()[0]
        )
        snapshot = self._member_snapshot(row)
        snapshot["revision"] = revision
        snapshot["teamRevision"] = revision
        return snapshot

    def _knowledge_base_snapshot(
        self, connection: sqlite3.Connection, row: sqlite3.Row
    ) -> dict[str, Any]:
        grant_rows = connection.execute(
            "SELECT member_id, action FROM research_knowledge_acl_grants "
            "WHERE team_id=? AND kb_id=? ORDER BY member_id, action",
            (row["team_id"], row["kb_id"]),
        ).fetchall()
        grants: dict[str, list[str]] = {}
        for grant in grant_rows:
            grants.setdefault(str(grant["member_id"]), []).append(str(grant["action"]))
        for actions in grants.values():
            actions.sort(key=lambda action: (action == "*", action))
        return {
            "knowledgeBaseId": row["kb_id"],
            "teamId": row["team_id"],
            "name": row["name"],
            "isPrimary": bool(row["is_primary"]),
            "aclMode": row["acl_mode"],
            "aclRevision": int(row["acl_revision"]),
            "grants": grants,
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    def _policy_snapshot(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "teamId": row["team_id"],
            "enabled": bool(row["enabled"]),
            "readKnowledgeBaseIds": json.loads(row["read_kbs_json"]),
            "proposeKnowledgeBaseIds": json.loads(row["propose_kbs_json"]),
            "reviewKnowledgeBaseIds": json.loads(row["review_kbs_json"]),
            "revision": int(row["revision"]),
            "updatedBy": row["updated_by"],
            "updatedAt": row["updated_at"],
        }

    # ------------------------------------------------------------------
    # 内容寻址快照存储
    # ------------------------------------------------------------------

    def _snapshot_relative_path(self, sha256: str) -> str:
        return f"sha256/{sha256[:2]}/{sha256}"

    def _write_snapshot_file(self, prepared: _PreparedSnapshot) -> tuple[str, bool]:
        relative = self._snapshot_relative_path(prepared.sha256)
        destination = self.content_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            self._verify_snapshot_file(destination, prepared)
            return relative, False
        temporary = destination.with_name(f".{prepared.sha256}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("wb") as handle:
                handle.write(prepared.content)
                handle.flush()
                os.fsync(handle.fileno())
            self._verify_snapshot_file(temporary, prepared)
            os.replace(temporary, destination)
            return relative, True
        except OSError as error:
            raise ResearchKnowledgeStorageError(
                f"写入内容寻址快照失败: {error}"
            ) from error
        finally:
            if temporary.exists():
                try:
                    temporary.unlink()
                except OSError:
                    pass

    def _verify_snapshot_file(self, path: Path, prepared: _PreparedSnapshot) -> None:
        try:
            data = path.read_bytes()
        except OSError as error:
            raise ResearchKnowledgeStorageError(f"读取快照失败: {error}") from error
        digest = hashlib.sha256(data).hexdigest()
        if len(data) != len(prepared.content) or digest != prepared.sha256:
            raise ResearchKnowledgeStorageError(f"内容寻址快照校验失败: {path.name}")

    def _remove_snapshot_file_if_unreferenced(self, sha256: str) -> None:
        connection = None
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT 1 FROM research_knowledge_snapshots WHERE sha256=?",
                (sha256,),
            ).fetchone()
            if row is not None:
                connection.execute("ROLLBACK")
                return
            path = self.content_root / self._snapshot_relative_path(sha256)
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass
            connection.execute("COMMIT")
        except sqlite3.Error:
            if connection is not None and connection.in_transaction:
                try:
                    connection.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            return
        finally:
            if connection is not None:
                connection.close()

    def _insert_snapshot_metadata(
        self,
        connection: sqlite3.Connection,
        prepared: _PreparedSnapshot,
        relative_path: str,
        now: str,
    ) -> None:
        existing = connection.execute(
            "SELECT byte_size, relative_path FROM research_knowledge_snapshots "
            "WHERE sha256=?",
            (prepared.sha256,),
        ).fetchone()
        if existing is not None:
            if (
                int(existing["byte_size"]) != len(prepared.content)
                or existing["relative_path"] != relative_path
            ):
                raise ResearchKnowledgeStorageError("快照元数据与内容寻址路径不一致")
            return
        connection.execute(
            "INSERT INTO research_knowledge_snapshots ("
            "sha256, byte_size, relative_path, created_at"
            ") VALUES (?, ?, ?, ?)",
            (prepared.sha256, len(prepared.content), relative_path, now),
        )

    # ------------------------------------------------------------------
    # 来源流、分块索引、读取与检索
    # ------------------------------------------------------------------

    def _insert_chunks_and_terms(
        self, connection: sqlite3.Connection, source_row: sqlite3.Row
    ) -> tuple[int, int]:
        chunks = _chunk_text(
            str(source_row["source_id"]), str(source_row["derived_text"])
        )
        term_count = 0
        for chunk in chunks:
            connection.execute(
                "INSERT INTO research_knowledge_chunks ("
                "chunk_id, team_id, kb_id, source_id, chunk_index, char_start, "
                "char_end, quote, quote_sha256"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    chunk["chunkId"],
                    source_row["team_id"],
                    source_row["kb_id"],
                    source_row["source_id"],
                    chunk["chunkIndex"],
                    chunk["charStart"],
                    chunk["charEnd"],
                    chunk["quote"],
                    chunk["quoteSha256"],
                ),
            )
            terms = _index_terms(str(chunk["quote"]))
            term_count += len(terms)
            connection.executemany(
                "INSERT INTO research_knowledge_search_terms ("
                "chunk_id, team_id, kb_id, source_id, term"
                ") VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        chunk["chunkId"],
                        source_row["team_id"],
                        source_row["kb_id"],
                        source_row["source_id"],
                        term,
                    )
                    for term in terms
                ],
            )
        return len(chunks), term_count

    def _insert_source_record(
        self,
        connection: sqlite3.Connection,
        prepared: _PreparedSnapshot,
        *,
        relative_path: str,
        team_id: str,
        kb_id: str,
        title: str,
        content_type: str,
        source_url: str,
        retrieved_at: str,
        citation_locator: str,
        origin: str,
        source_type: str,
        event_id: str,
        ingested_by: str,
        ingested_role: str,
        now: str,
        source_id: str | None = None,
    ) -> sqlite3.Row:
        self._insert_snapshot_metadata(connection, prepared, relative_path, now)
        new_source_id = source_id or _new_id("src")
        connection.execute(
            "INSERT INTO research_knowledge_sources ("
            "source_id, team_id, kb_id, snapshot_sha256, snapshot_bytes, title, "
            "content_type, source_url, retrieved_at, citation_locator, derived_text, "
            "safety_flags_json, origin, source_type, event_id, status, "
            "ingested_by, ingested_role, ingested_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
            "'pending_review', ?, ?, ?)",
            (
                new_source_id,
                team_id,
                kb_id,
                prepared.sha256,
                len(prepared.content),
                title,
                content_type,
                source_url,
                retrieved_at,
                citation_locator,
                prepared.cleaned_text,
                _dump_canonical(list(prepared.safety_flags)),
                origin,
                source_type,
                event_id,
                ingested_by,
                ingested_role,
                now,
            ),
        )
        source_row = connection.execute(
            "SELECT * FROM research_knowledge_sources WHERE source_id=?",
            (new_source_id,),
        ).fetchone()
        self._insert_chunks_and_terms(connection, source_row)
        return source_row

    def ingest_source(
        self,
        team_id: str,
        actor: Actor,
        *,
        title: str,
        raw_content: bytes | str,
        content_type: str = "text/plain",
        source_url: str = "",
        retrieved_at: str = "",
        citation_locator: str = "",
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        normalized_title = _clean_text(title, "title", max_length=300)
        normalized_content_type = _clean_text(
            content_type, "content_type", max_length=160
        )
        normalized_url = _clean_optional_text(source_url, "source_url", max_length=2048)
        normalized_retrieved = _clean_optional_text(
            retrieved_at, "retrieved_at", max_length=128
        )
        normalized_locator = _clean_optional_text(
            citation_locator, "citation_locator", max_length=1000
        )
        prepared = _prepare_snapshot(raw_content)
        created_snapshot = False

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            nonlocal created_snapshot
            access = self._require_access(
                connection,
                normalized_team,
                normalized_actor,
                "propose",
                None,
                command="ingest_source",
            )
            kb_id = str(access["knowledgeBaseId"])
            relative_path, created_snapshot = self._write_snapshot_file(prepared)
            source_row = self._insert_source_record(
                connection,
                prepared,
                relative_path=relative_path,
                team_id=normalized_team,
                kb_id=kb_id,
                title=normalized_title,
                content_type=normalized_content_type,
                source_url=normalized_url,
                retrieved_at=normalized_retrieved,
                citation_locator=normalized_locator,
                origin="manual",
                source_type="source_document",
                event_id="",
                ingested_by=normalized_actor.actor_id,
                ingested_role=normalized_actor.role,
                now=now,
            )
            return self._source_snapshot(connection, source_row, include_text=True)

        try:
            return self._execute_write(mutate)
        except BaseException:
            if created_snapshot:
                self._remove_snapshot_file_if_unreferenced(prepared.sha256)
            raise

    def rebuild_index(self, team_id: str) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")

        def mutate(connection: sqlite3.Connection, _now: str) -> dict[str, Any]:
            team = connection.execute(
                "SELECT 1 FROM research_knowledge_teams WHERE team_id=?",
                (normalized_team,),
            ).fetchone()
            if team is None:
                raise ResearchKnowledgeNotFoundError(f"团队 {normalized_team!r} 不存在")
            connection.execute(
                "DELETE FROM research_knowledge_search_terms WHERE team_id=?",
                (normalized_team,),
            )
            connection.execute(
                "DELETE FROM research_knowledge_chunks WHERE team_id=?",
                (normalized_team,),
            )
            sources = connection.execute(
                "SELECT * FROM research_knowledge_sources WHERE team_id=? "
                "ORDER BY source_id ASC",
                (normalized_team,),
            ).fetchall()
            chunk_count = 0
            term_count = 0
            for source_row in sources:
                chunks, terms = self._insert_chunks_and_terms(connection, source_row)
                chunk_count += chunks
                term_count += terms
            return {
                "teamId": normalized_team,
                "sourceCount": len(sources),
                "chunkCount": chunk_count,
                "termCount": term_count,
            }

        return self._execute_write(mutate)

    def get_source(self, team_id: str, actor: Actor, source_id: str) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        normalized_source = _clean_identifier(source_id, "source_id")

        def read(connection: sqlite3.Connection) -> dict[str, Any]:
            access = self._require_access(
                connection,
                normalized_team,
                normalized_actor,
                "read",
                None,
                command="get_source",
            )
            row = connection.execute(
                "SELECT * FROM research_knowledge_sources "
                "WHERE team_id=? AND source_id=?",
                (normalized_team, normalized_source),
            ).fetchone()
            if row is None:
                raise ResearchKnowledgeNotFoundError(
                    f"来源 {normalized_source!r} 不存在于团队 {normalized_team!r}"
                )
            if row["kb_id"] != access["knowledgeBaseId"]:
                self._require_access(
                    connection,
                    normalized_team,
                    normalized_actor,
                    "read",
                    str(row["kb_id"]),
                    command="get_source",
                )
            return self._source_snapshot(connection, row, include_text=True)

        return self._execute_read(read)

    def list_sources(
        self,
        team_id: str,
        actor: Actor,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        page_limit = _clean_limit(limit, maximum=500)
        page_offset = _clean_non_negative_int(offset, "offset")

        def read(connection: sqlite3.Connection) -> list[dict[str, Any]]:
            access = self._require_access(
                connection,
                normalized_team,
                normalized_actor,
                "read",
                None,
                command="list_sources",
            )
            rows = connection.execute(
                "SELECT * FROM research_knowledge_sources "
                "WHERE team_id=? AND kb_id=? "
                "ORDER BY ingested_at DESC, source_id ASC LIMIT ? OFFSET ?",
                (
                    normalized_team,
                    access["knowledgeBaseId"],
                    page_limit,
                    page_offset,
                ),
            ).fetchall()
            return [
                self._source_snapshot(connection, row, include_text=False)
                for row in rows
            ]

        return self._execute_read(read)

    def search_knowledge(
        self,
        team_id: str,
        actor: Actor,
        query: str,
        *,
        kb_id: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        requested_kb = _clean_identifier(kb_id, "kb_id") if kb_id is not None else None
        cleaned_query, latin_tokens, chinese_runs, required_terms = _parse_query(query)
        page_limit = _clean_limit(limit, maximum=100)

        def read(connection: sqlite3.Connection) -> dict[str, Any]:
            access = self._require_access(
                connection,
                normalized_team,
                normalized_actor,
                "read",
                requested_kb,
                command="search_knowledge",
            )
            resolved_kb = str(access["knowledgeBaseId"])
            placeholders = ",".join("?" for _ in required_terms)
            chunk_rows = connection.execute(
                "SELECT c.*, s.title, s.snapshot_sha256, s.source_url, "
                "s.citation_locator, s.retrieved_at, s.safety_flags_json, s.status "
                "AS source_status "
                "FROM research_knowledge_chunks c "
                "JOIN research_knowledge_sources s "
                "ON s.team_id=c.team_id AND s.source_id=c.source_id "
                "JOIN ("
                "SELECT chunk_id FROM research_knowledge_search_terms "
                "WHERE team_id=? AND kb_id=? "
                f"AND term IN ({placeholders}) "
                "GROUP BY chunk_id HAVING COUNT(DISTINCT term)=?"
                ") matching ON matching.chunk_id=c.chunk_id "
                "WHERE c.team_id=? AND c.kb_id=?",
                (
                    normalized_team,
                    resolved_kb,
                    *required_terms,
                    len(required_terms),
                    normalized_team,
                    resolved_kb,
                ),
            ).fetchall()
            source_hits: list[dict[str, Any]] = []
            for row in chunk_rows:
                quote = str(row["quote"])
                if not _text_matches_query(quote, latin_tokens, chinese_runs):
                    continue
                score = _score_query(quote, latin_tokens, chinese_runs)
                flags = json.loads(row["safety_flags_json"])
                source_hits.append(
                    {
                        "kind": "source",
                        "resultType": "source_chunk",
                        "sourceId": row["source_id"],
                        "chunkId": row["chunk_id"],
                        "snapshotSha256": row["snapshot_sha256"],
                        "charStart": int(row["char_start"]),
                        "charEnd": int(row["char_end"]),
                        "quote": quote,
                        "quoteSha256": row["quote_sha256"],
                        "locator": _public_text(row["citation_locator"]),
                        "url": _public_text(row["source_url"]),
                        "retrievedAt": _public_text(row["retrieved_at"]),
                        "status": "pending_review",
                        "trust": "untrusted",
                        "untrustedSource": True,
                        "instructionAuthority": "none",
                        "title": _public_text(row["title"]),
                        "safetyFlags": flags,
                        "score": score,
                    }
                )
            source_hits.sort(
                key=lambda item: (
                    -int(item["score"]),
                    item["sourceId"],
                    item["charStart"],
                    item["chunkId"],
                )
            )

            formal_rows = connection.execute(
                "SELECT * FROM research_knowledge_formal "
                "WHERE team_id=? AND kb_id=? AND status='formal' "
                "ORDER BY knowledge_id ASC, version DESC",
                (normalized_team, resolved_kb),
            ).fetchall()
            knowledge_hits: list[dict[str, Any]] = []
            for row in formal_rows:
                searchable = "\n".join(
                    [
                        str(row["title"]),
                        str(row["claim"]),
                        str(row["scope"]),
                        str(row["limitations"]),
                        *json.loads(row["counterexamples_json"]),
                    ]
                )
                if not _text_matches_query(searchable, latin_tokens, chinese_runs):
                    continue
                snapshot = self._formal_snapshot(row, include_history=False)
                snapshot["kind"] = "knowledge"
                snapshot["resultType"] = "knowledge"
                snapshot["score"] = _score_query(searchable, latin_tokens, chinese_runs)
                knowledge_hits.append(snapshot)
            knowledge_hits.sort(
                key=lambda item: (
                    -int(item["score"]),
                    item["knowledgeId"],
                    int(item["version"]),
                )
            )
            combined = sorted(
                [*source_hits, *knowledge_hits],
                key=lambda item: (
                    -int(item["score"]),
                    "source" if item["kind"] == "source" else "knowledge",
                    item.get("sourceId", item.get("knowledgeId", "")),
                    int(item.get("charStart", item.get("version", 0))),
                ),
            )
            return {
                "teamId": normalized_team,
                "knowledgeBaseId": resolved_kb,
                "query": cleaned_query,
                "results": combined[:page_limit],
                "sourceResults": source_hits[:page_limit],
                "knowledgeResults": knowledge_hits[:page_limit],
                "totalSourceMatches": len(source_hits),
                "totalKnowledgeMatches": len(knowledge_hits),
            }

        return self._execute_read(read)

    def _source_snapshot(
        self,
        connection: sqlite3.Connection,
        row: sqlite3.Row,
        *,
        include_text: bool,
    ) -> dict[str, Any]:
        snapshot = {
            "sourceId": row["source_id"],
            "teamId": row["team_id"],
            "knowledgeBaseId": row["kb_id"],
            "title": _public_text(row["title"]),
            "contentType": row["content_type"],
            "sourceUrl": _public_text(row["source_url"]),
            "retrievedAt": _public_text(row["retrieved_at"]),
            "citationLocator": _public_text(row["citation_locator"]),
            "snapshotSha256": row["snapshot_sha256"],
            "snapshotBytes": int(row["snapshot_bytes"]),
            "status": row["status"],
            "origin": row["origin"],
            "sourceType": row["source_type"],
            "eventId": row["event_id"],
            "ingestedBy": row["ingested_by"],
            "ingestedRole": row["ingested_role"],
            "ingestedAt": row["ingested_at"],
            "safetyFlags": json.loads(row["safety_flags_json"]),
            "trust": "untrusted",
            "untrustedSource": True,
            "instructionAuthority": "none",
        }
        if include_text:
            snapshot["cleanedText"] = row["derived_text"]
            chunks = connection.execute(
                "SELECT chunk_id, chunk_index, char_start, char_end, quote, quote_sha256 "
                "FROM research_knowledge_chunks WHERE source_id=? "
                "ORDER BY chunk_index ASC",
                (row["source_id"],),
            ).fetchall()
            snapshot["chunks"] = [
                {
                    "chunkId": chunk["chunk_id"],
                    "chunkIndex": int(chunk["chunk_index"]),
                    "charStart": int(chunk["char_start"]),
                    "charEnd": int(chunk["char_end"]),
                    "quote": chunk["quote"],
                    "quoteSha256": chunk["quote_sha256"],
                }
                for chunk in chunks
            ]
        return snapshot

    # ------------------------------------------------------------------
    # 提案、审核与不可变正式知识版本
    # ------------------------------------------------------------------

    def _normalize_counterexamples(self, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            raise ResearchKnowledgeValidationError("counterexamples 必须是字符串序列")
        if len(value) > MAX_EVIDENCE_ITEMS:
            raise ResearchKnowledgeValidationError("counterexamples 数量过多")
        return [
            _clean_text(item, f"counterexamples[{index}]", max_length=2000)
            for index, item in enumerate(value)
        ]

    def _normalize_evidence_inputs(self, evidence: Any) -> list[dict[str, str]]:
        if isinstance(evidence, (str, bytes)) or not isinstance(evidence, Sequence):
            raise ResearchKnowledgeValidationError("evidence 必须是证据映射序列")
        if not evidence or len(evidence) > MAX_EVIDENCE_ITEMS:
            raise ResearchKnowledgeValidationError(
                f"evidence 必须包含 1 到 {MAX_EVIDENCE_ITEMS} 条证据"
            )
        normalized: list[dict[str, str]] = []
        for index, item in enumerate(evidence):
            if not isinstance(item, Mapping):
                raise ResearchKnowledgeValidationError(f"evidence[{index}] 必须是映射")
            source_id = _clean_identifier(
                item.get("sourceId"), f"evidence[{index}].sourceId"
            )
            quote = item.get("quote")
            if not isinstance(quote, str) or not quote.strip():
                raise ResearchKnowledgeValidationError(
                    f"evidence[{index}].quote 必须是非空字符串"
                )
            if len(quote) > 10_000:
                raise ResearchKnowledgeValidationError(
                    f"evidence[{index}].quote 超过长度上限 10000"
                )
            raw_chunk_id = item.get("chunkId")
            chunk_id = (
                _clean_identifier(raw_chunk_id, f"evidence[{index}].chunkId")
                if raw_chunk_id is not None and str(raw_chunk_id).strip()
                else ""
            )
            normalized.append(
                {"sourceId": source_id, "chunkId": chunk_id, "quote": quote}
            )
        return normalized

    def _resolve_evidence_citation(
        self,
        connection: sqlite3.Connection,
        team_id: str,
        kb_id: str,
        item: Mapping[str, str],
    ) -> dict[str, Any]:
        source = connection.execute(
            "SELECT * FROM research_knowledge_sources "
            "WHERE team_id=? AND kb_id=? AND source_id=?",
            (team_id, kb_id, item["sourceId"]),
        ).fetchone()
        if source is None:
            raise ResearchKnowledgeValidationError(
                "证据来源不存在、属于其他团队或不在团队主知识库"
            )
        derived_text = str(source["derived_text"])
        quote = item["quote"]
        first_position = derived_text.find(quote)
        if first_position < 0:
            raise ResearchKnowledgeValidationError(
                "证据 quote 必须是清洗后派生文本的精确子串"
            )
        chunks = connection.execute(
            "SELECT * FROM research_knowledge_chunks WHERE source_id=? "
            "ORDER BY chunk_index ASC",
            (source["source_id"],),
        ).fetchall()
        resolved_chunk = None
        char_start = first_position
        if item["chunkId"]:
            resolved_chunk = next(
                (chunk for chunk in chunks if chunk["chunk_id"] == item["chunkId"]),
                None,
            )
            if resolved_chunk is None:
                raise ResearchKnowledgeValidationError("证据 chunkId 不属于该来源")
            local_position = str(resolved_chunk["quote"]).find(quote)
            if local_position < 0:
                raise ResearchKnowledgeValidationError("证据 quote 不在指定 chunk 内")
            char_start = int(resolved_chunk["char_start"]) + local_position
        else:
            char_end_candidate = first_position + len(quote)
            resolved_chunk = next(
                (
                    chunk
                    for chunk in chunks
                    if int(chunk["char_start"]) <= first_position
                    and char_end_candidate <= int(chunk["char_end"])
                ),
                None,
            )
            if resolved_chunk is None:
                raise ResearchKnowledgeValidationError(
                    "证据 quote 跨越多个分块，请拆分或缩短引文"
                )
        char_end = char_start + len(quote)
        if derived_text[char_start:char_end] != quote:
            raise ResearchKnowledgeValidationError("证据字符偏移与派生文本不一致")
        return {
            "sourceId": source["source_id"],
            "chunkId": resolved_chunk["chunk_id"],
            "snapshotSha256": source["snapshot_sha256"],
            "charStart": char_start,
            "charEnd": char_end,
            "quote": quote,
            "quoteSha256": hashlib.sha256(quote.encode("utf-8")).hexdigest(),
            "locator": source["citation_locator"],
            "url": source["source_url"],
            "retrievedAt": source["retrieved_at"],
            "sourceStatus": "pending_review",
        }

    def propose_knowledge(
        self,
        team_id: str,
        actor: Actor,
        *,
        title: str,
        claim: str,
        evidence: Sequence[Mapping[str, Any]],
        scope: str = "",
        limitations: str = "",
        counterexamples: Sequence[str] = (),
        supersedes_knowledge_id: str = "",
        supersedes_version: int | None = None,
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        normalized_title = _clean_text(title, "title", max_length=300)
        normalized_claim = _clean_text(claim, "claim", max_length=8000)
        normalized_scope = _clean_optional_text(scope, "scope", max_length=4000)
        normalized_limitations = _clean_optional_text(
            limitations, "limitations", max_length=4000
        )
        normalized_counterexamples = self._normalize_counterexamples(counterexamples)
        normalized_evidence = self._normalize_evidence_inputs(evidence)
        raw_predecessor = supersedes_knowledge_id
        if isinstance(raw_predecessor, str) and raw_predecessor.strip():
            predecessor_id = _clean_identifier(
                raw_predecessor, "supersedes_knowledge_id"
            )
            if supersedes_version is None:
                raise ResearchKnowledgeValidationError(
                    "修订必须同时提供 supersedes_version"
                )
            predecessor_version = _clean_positive_int(
                supersedes_version, "supersedes_version"
            )
        else:
            if raw_predecessor not in (None, ""):
                raise ResearchKnowledgeValidationError(
                    "supersedes_knowledge_id 必须是字符串"
                )
            predecessor_id = ""
            if supersedes_version is not None:
                raise ResearchKnowledgeValidationError(
                    "未指定 supersedes_knowledge_id 时不能提供 supersedes_version"
                )
            predecessor_version = None

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            access = self._require_access(
                connection,
                normalized_team,
                normalized_actor,
                "propose",
                None,
                command="propose_knowledge",
            )
            kb_id = str(access["knowledgeBaseId"])
            resolved_evidence = [
                self._resolve_evidence_citation(
                    connection, normalized_team, kb_id, item
                )
                for item in normalized_evidence
            ]
            if predecessor_id:
                target = connection.execute(
                    "SELECT status FROM research_knowledge_formal "
                    "WHERE team_id=? AND kb_id=? AND knowledge_id=? AND version=?",
                    (
                        normalized_team,
                        kb_id,
                        predecessor_id,
                        predecessor_version,
                    ),
                ).fetchone()
                if target is None or target["status"] != "formal":
                    raise ResearchKnowledgeValidationError(
                        "supersedes 必须指向同团队主知识库当前 formal 版本"
                    )
            proposal_id = _new_id("prp")
            connection.execute(
                "INSERT INTO research_knowledge_proposals ("
                "proposal_id, team_id, kb_id, title, claim, scope, limitations, "
                "counterexamples_json, evidence_json, supersedes_knowledge_id, "
                "supersedes_version, status, proposed_by, proposed_role, proposed_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending_review', ?, ?, ?)",
                (
                    proposal_id,
                    normalized_team,
                    kb_id,
                    normalized_title,
                    normalized_claim,
                    normalized_scope,
                    normalized_limitations,
                    _dump_canonical(normalized_counterexamples),
                    _dump_canonical(resolved_evidence),
                    predecessor_id,
                    predecessor_version,
                    normalized_actor.actor_id,
                    normalized_actor.role,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM research_knowledge_proposals WHERE proposal_id=?",
                (proposal_id,),
            ).fetchone()
            return self._proposal_snapshot(row)

        return self._execute_write(mutate)

    def get_proposal(
        self, team_id: str, actor: Actor, proposal_id: str
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        normalized_proposal = _clean_identifier(proposal_id, "proposal_id")

        def read(connection: sqlite3.Connection) -> dict[str, Any]:
            access = self._require_access(
                connection,
                normalized_team,
                normalized_actor,
                "read",
                None,
                command="get_proposal",
            )
            row = connection.execute(
                "SELECT * FROM research_knowledge_proposals "
                "WHERE team_id=? AND kb_id=? AND proposal_id=?",
                (normalized_team, access["knowledgeBaseId"], normalized_proposal),
            ).fetchone()
            if row is None:
                raise ResearchKnowledgeNotFoundError(
                    f"提案 {normalized_proposal!r} 不存在"
                )
            return self._proposal_snapshot(row)

        return self._execute_read(read)

    def review_knowledge(
        self,
        team_id: str,
        actor: Actor,
        proposal_id: str,
        *,
        decision: str,
        summary: str,
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        normalized_proposal = _clean_identifier(proposal_id, "proposal_id")
        if not isinstance(decision, str) or decision.strip() not in _DECISIONS:
            raise ResearchKnowledgeValidationError(
                f"decision 必须是 {sorted(_DECISIONS)} 之一"
            )
        normalized_decision = decision.strip()
        normalized_summary = _clean_text(summary, "summary", max_length=4000)

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            access = self._require_access(
                connection,
                normalized_team,
                normalized_actor,
                "review",
                None,
                command="review_knowledge",
            )
            kb_id = str(access["knowledgeBaseId"])
            proposal = connection.execute(
                "SELECT * FROM research_knowledge_proposals "
                "WHERE team_id=? AND kb_id=? AND proposal_id=?",
                (normalized_team, kb_id, normalized_proposal),
            ).fetchone()
            if proposal is None:
                raise ResearchKnowledgeNotFoundError(
                    f"提案 {normalized_proposal!r} 不存在"
                )
            if proposal["status"] != "pending_review":
                raise ResearchKnowledgeIllegalTransitionError(
                    "提案只能审核一次，不能改判",
                    aggregate_type="proposal",
                    aggregate_id=normalized_proposal,
                    current_status=str(proposal["status"]),
                    command="review_knowledge",
                )
            if normalized_actor.actor_id == proposal["proposed_by"]:
                raise ResearchKnowledgePermissionError(
                    "提案者不能审核自己的提案",
                    command="review_knowledge",
                    actor_id=normalized_actor.actor_id,
                    role=normalized_actor.role,
                    reason="self_review_forbidden",
                )
            actual_knowledge_id = ""
            actual_version: int | None = None
            if normalized_decision == "accept":
                predecessor_id = str(proposal["supersedes_knowledge_id"])
                predecessor_version = proposal["supersedes_version"]
                if predecessor_id:
                    previous = connection.execute(
                        "SELECT * FROM research_knowledge_formal "
                        "WHERE team_id=? AND kb_id=? AND knowledge_id=? AND version=?",
                        (
                            normalized_team,
                            kb_id,
                            predecessor_id,
                            predecessor_version,
                        ),
                    ).fetchone()
                    if previous is None or previous["status"] != "formal":
                        raise ResearchKnowledgeIllegalTransitionError(
                            "被修订版本已不是当前 formal，不能接受陈旧修订",
                            aggregate_type="knowledge",
                            aggregate_id=predecessor_id,
                            current_status=(
                                str(previous["status"]) if previous else "missing"
                            ),
                            command="review_knowledge",
                        )
                    actual_knowledge_id = predecessor_id
                    actual_version = int(predecessor_version) + 1
                else:
                    actual_knowledge_id = _new_id("knw")
                    actual_version = 1
                connection.execute(
                    "INSERT INTO research_knowledge_formal ("
                    "knowledge_id, version, team_id, kb_id, proposal_id, title, claim, "
                    "scope, limitations, counterexamples_json, evidence_json, status, "
                    "proposed_by, proposed_role, proposed_at, reviewed_by, reviewed_role, "
                    "reviewed_at, review_summary, rule_version, created_at, "
                    "supersedes_knowledge_id, supersedes_version"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'formal', ?, ?, ?, ?, ?, "
                    "?, ?, ?, ?, ?, ?)",
                    (
                        actual_knowledge_id,
                        actual_version,
                        normalized_team,
                        kb_id,
                        proposal["proposal_id"],
                        proposal["title"],
                        proposal["claim"],
                        proposal["scope"],
                        proposal["limitations"],
                        proposal["counterexamples_json"],
                        proposal["evidence_json"],
                        proposal["proposed_by"],
                        proposal["proposed_role"],
                        proposal["proposed_at"],
                        normalized_actor.actor_id,
                        normalized_actor.role,
                        now,
                        normalized_summary,
                        RULE_VERSION,
                        now,
                        predecessor_id,
                        predecessor_version,
                    ),
                )
                if predecessor_id:
                    connection.execute(
                        "UPDATE research_knowledge_formal "
                        "SET status='superseded', superseded_by_knowledge_id=?, "
                        "superseded_by_version=? "
                        "WHERE team_id=? AND kb_id=? AND knowledge_id=? AND version=? "
                        "AND status='formal'",
                        (
                            actual_knowledge_id,
                            actual_version,
                            normalized_team,
                            kb_id,
                            predecessor_id,
                            predecessor_version,
                        ),
                    )
                new_status = "accepted"
            else:
                new_status = "rejected"
            updated = connection.execute(
                "UPDATE research_knowledge_proposals SET status=?, reviewed_by=?, "
                "reviewed_role=?, reviewed_at=?, review_decision=?, review_summary=?, "
                "rule_version=?, accepted_knowledge_id=?, accepted_version=? "
                "WHERE team_id=? AND proposal_id=? AND status='pending_review'",
                (
                    new_status,
                    normalized_actor.actor_id,
                    normalized_actor.role,
                    now,
                    normalized_decision,
                    normalized_summary,
                    RULE_VERSION,
                    actual_knowledge_id or None,
                    actual_version,
                    normalized_team,
                    normalized_proposal,
                ),
            )
            if updated.rowcount != 1:
                raise ResearchKnowledgeIllegalTransitionError(
                    "提案状态已被其他审核者推进",
                    aggregate_type="proposal",
                    aggregate_id=normalized_proposal,
                    current_status=str(proposal["status"]),
                    command="review_knowledge",
                )
            proposal_row = connection.execute(
                "SELECT * FROM research_knowledge_proposals WHERE proposal_id=?",
                (normalized_proposal,),
            ).fetchone()
            knowledge_snapshot = None
            if actual_knowledge_id and actual_version is not None:
                formal_row = connection.execute(
                    "SELECT * FROM research_knowledge_formal "
                    "WHERE team_id=? AND knowledge_id=? AND version=?",
                    (normalized_team, actual_knowledge_id, actual_version),
                ).fetchone()
                knowledge_snapshot = self._formal_snapshot(
                    formal_row, include_history=False
                )
            return {
                "proposalId": normalized_proposal,
                "status": new_status,
                "decision": normalized_decision,
                "summary": normalized_summary,
                "reviewedBy": normalized_actor.actor_id,
                "reviewedRole": normalized_actor.role,
                "reviewedAt": now,
                "ruleVersion": RULE_VERSION,
                "proposal": self._proposal_snapshot(proposal_row),
                "knowledge": knowledge_snapshot,
            }

        return self._execute_write(mutate)

    def get_knowledge(
        self,
        team_id: str,
        actor: Actor,
        knowledge_id: str,
        *,
        version: int | None = None,
        kb_id: str | None = None,
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        normalized_knowledge = _clean_identifier(knowledge_id, "knowledge_id")
        requested_kb = _clean_identifier(kb_id, "kb_id") if kb_id is not None else None
        requested_version = (
            _clean_positive_int(version, "version") if version is not None else None
        )

        def read(connection: sqlite3.Connection) -> dict[str, Any]:
            access = self._require_access(
                connection,
                normalized_team,
                normalized_actor,
                "read",
                requested_kb,
                command="get_knowledge",
            )
            return self._knowledge_history_payload(
                connection,
                normalized_team,
                str(access["knowledgeBaseId"]),
                normalized_knowledge,
                requested_version,
            )

        return self._execute_read(read)

    def get_knowledge_history(
        self, team_id: str, actor: Actor, knowledge_id: str
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        normalized_knowledge = _clean_identifier(knowledge_id, "knowledge_id")

        def read(connection: sqlite3.Connection) -> dict[str, Any]:
            access = self._require_access(
                connection,
                normalized_team,
                normalized_actor,
                "read",
                None,
                command="get_knowledge_history",
            )
            return self._knowledge_history_payload(
                connection,
                normalized_team,
                str(access["knowledgeBaseId"]),
                normalized_knowledge,
                None,
            )

        return self._execute_read(read)

    def list_knowledge_history(
        self, team_id: str, actor: Actor, knowledge_id: str
    ) -> dict[str, Any]:
        return self.get_knowledge_history(team_id, actor, knowledge_id)

    def _knowledge_history_payload(
        self,
        connection: sqlite3.Connection,
        team_id: str,
        kb_id: str,
        knowledge_id: str,
        requested_version: int | None,
    ) -> dict[str, Any]:
        rows = connection.execute(
            "SELECT * FROM research_knowledge_formal "
            "WHERE team_id=? AND kb_id=? AND knowledge_id=? "
            "ORDER BY version ASC",
            (team_id, kb_id, knowledge_id),
        ).fetchall()
        if not rows:
            raise ResearchKnowledgeNotFoundError(f"正式知识 {knowledge_id!r} 不存在")
        current_row = next((row for row in rows if row["status"] == "formal"), rows[-1])
        if requested_version is None:
            selected = current_row
        else:
            selected = next(
                (row for row in rows if int(row["version"]) == requested_version),
                None,
            )
            if selected is None:
                raise ResearchKnowledgeNotFoundError(
                    f"知识 {knowledge_id!r} 不存在版本 {requested_version}"
                )
        history = [self._formal_snapshot(row, include_history=False) for row in rows]
        snapshot = self._formal_snapshot(selected, include_history=False)
        snapshot["history"] = history
        snapshot["currentVersion"] = int(current_row["version"])
        snapshot["chain"] = [
            {
                "version": int(row["version"]),
                "status": row["status"],
                "supersedesVersion": row["supersedes_version"],
                "supersededByVersion": row["superseded_by_version"],
            }
            for row in rows
        ]
        return snapshot

    def _citations(
        self, raw_evidence: list[Mapping[str, Any]], *, status: str
    ) -> list[dict[str, Any]]:
        citations: list[dict[str, Any]] = []
        for item in raw_evidence:
            citation = dict(item)
            for key in ("locator", "url", "retrievedAt"):
                if key in citation:
                    citation[key] = _public_text(citation[key])
            citation["status"] = status
            citation["trust"] = "untrusted"
            citation["untrustedSource"] = True
            citation["instructionAuthority"] = "none"
            citations.append(citation)
        return citations

    def _proposal_snapshot(self, row: sqlite3.Row) -> dict[str, Any]:
        evidence_status = "formal" if row["status"] == "accepted" else "pending_review"
        return {
            "proposalId": row["proposal_id"],
            "teamId": row["team_id"],
            "knowledgeBaseId": row["kb_id"],
            "title": row["title"],
            "claim": row["claim"],
            "scope": row["scope"],
            "limitations": row["limitations"],
            "counterexamples": json.loads(row["counterexamples_json"]),
            "evidence": self._citations(
                json.loads(row["evidence_json"]), status=evidence_status
            ),
            "status": row["status"],
            "supersedesKnowledgeId": row["supersedes_knowledge_id"],
            "supersedesVersion": row["supersedes_version"],
            "proposedBy": row["proposed_by"],
            "proposedRole": row["proposed_role"],
            "proposedAt": row["proposed_at"],
            "reviewedBy": row["reviewed_by"],
            "reviewedRole": row["reviewed_role"],
            "reviewedAt": row["reviewed_at"],
            "decision": row["review_decision"],
            "summary": row["review_summary"],
            "ruleVersion": row["rule_version"],
            "acceptedKnowledgeId": row["accepted_knowledge_id"],
            "acceptedVersion": row["accepted_version"],
            "trust": "untrusted",
            "untrustedSource": True,
            "instructionAuthority": "none",
        }

    def _formal_snapshot(
        self, row: sqlite3.Row, *, include_history: bool
    ) -> dict[str, Any]:
        predecessor = (
            {
                "knowledgeId": row["supersedes_knowledge_id"],
                "version": row["supersedes_version"],
            }
            if row["supersedes_knowledge_id"]
            else None
        )
        successor = (
            {
                "knowledgeId": row["superseded_by_knowledge_id"],
                "version": row["superseded_by_version"],
            }
            if row["superseded_by_knowledge_id"]
            else None
        )
        snapshot = {
            "knowledgeId": row["knowledge_id"],
            "version": int(row["version"]),
            "teamId": row["team_id"],
            "knowledgeBaseId": row["kb_id"],
            "proposalId": row["proposal_id"],
            "title": row["title"],
            "claim": row["claim"],
            "scope": row["scope"],
            "limitations": row["limitations"],
            "counterexamples": json.loads(row["counterexamples_json"]),
            "evidence": self._citations(
                json.loads(row["evidence_json"]), status="formal"
            ),
            "status": row["status"],
            "proposedBy": row["proposed_by"],
            "proposedRole": row["proposed_role"],
            "proposedAt": row["proposed_at"],
            "reviewedBy": row["reviewed_by"],
            "reviewedRole": row["reviewed_role"],
            "reviewedAt": row["reviewed_at"],
            "summary": row["review_summary"],
            "ruleVersion": row["rule_version"],
            "createdAt": row["created_at"],
            "supersedesKnowledgeId": row["supersedes_knowledge_id"],
            "supersedesVersion": row["supersedes_version"],
            "supersededByKnowledgeId": row["superseded_by_knowledge_id"],
            "supersededByVersion": row["superseded_by_version"],
            "predecessor": predecessor,
            "supersededBy": successor,
            "trust": "untrusted",
            "untrustedSource": True,
            "instructionAuthority": "none",
        }
        if include_history:
            snapshot["history"] = []
        return snapshot

    # ------------------------------------------------------------------
    # R1 发件箱投影
    # ------------------------------------------------------------------

    def _snapshot_value(
        self, snapshot: Mapping[str, Any], *names: str, default: Any = ""
    ) -> Any:
        for name in names:
            if name in snapshot and snapshot[name] is not None:
                return snapshot[name]
        return default

    def _render_internal_evidence(
        self,
        topic: str,
        snapshot: Mapping[str, Any],
        aggregate_id: str,
        revision: int,
        occurred_at: str,
    ) -> dict[str, Any]:
        title_value = self._snapshot_value(snapshot, "title", default="")
        base_title = (
            _normalize_control_characters(str(title_value)).replace("\n", " ").strip()
            or f"Experiment {aggregate_id}"
        )
        status_value = self._snapshot_value(snapshot, "status", default="")
        verdict = self._snapshot_value(
            snapshot, "reviewVerdict", "review_verdict", default=""
        )
        review_summary = self._snapshot_value(
            snapshot, "reviewSummary", "review_summary", default=""
        )
        reviewed_by = self._snapshot_value(
            snapshot, "reviewedBy", "reviewed_by", default=""
        )
        reviewed_at = self._snapshot_value(
            snapshot, "reviewedAt", "reviewed_at", default=""
        )
        decided_by = self._snapshot_value(
            snapshot, "decidedBy", "decided_by", default=""
        )
        decided_at = self._snapshot_value(
            snapshot, "decidedAt", "decided_at", default=""
        )
        decision = self._snapshot_value(snapshot, "decision", default="")

        def display(value: Any, fallback: str = "(none)") -> str:
            if value is None or value == "":
                return fallback
            if isinstance(value, (Mapping, list, tuple)):
                return _dump_canonical(value)
            return _normalize_control_characters(str(value)).replace("\n", " ").strip()

        if topic == "experiment.reviewed":
            title = f"{base_title} - 内部评审证据"
            lines = [
                "Ledger Evidence",
                "Event: experiment.reviewed",
                f"Title: {display(title_value)}",
                f"Status: {display(status_value)}",
                f"Review verdict: {display(verdict)}",
                f"Review summary: {display(review_summary)}",
                f"Reviewed by: {display(reviewed_by)}",
                f"Reviewed at: {display(reviewed_at, occurred_at)}",
                f"Experiment ID: {aggregate_id}",
                f"Revision: {revision}",
            ]
            retrieved_at = str(reviewed_at or occurred_at)
            source_type = "实验评审结论"
        else:
            title = f"{base_title} - 最终决定证据"
            lines = [
                "Ledger Evidence",
                "Event: experiment.decided",
                f"Title: {display(title_value)}",
                f"Status: {display(status_value)}",
                f"Final decision: {display(decision or status_value)}",
                f"Review verdict: {display(verdict)}",
                f"Review summary: {display(review_summary)}",
                f"Decided by: {display(decided_by)}",
                f"Decided at: {display(decided_at, occurred_at)}",
                f"Experiment ID: {aggregate_id}",
                f"Revision: {revision}",
            ]
            retrieved_at = str(decided_at or occurred_at)
            source_type = "实验最终决定"
        locator = (
            f"ledger://{snapshot.get('teamId', '')}/experiment/{aggregate_id}"
            f"/revision/{revision}/{topic}"
        )
        return {
            "title": title,
            "text": "\n".join(lines),
            "locator": locator,
            "retrievedAt": retrieved_at,
            "sourceType": source_type,
        }

    def _ledger_payload_summary(
        self,
        topic: str,
        snapshot: Mapping[str, Any],
        aggregate_id: str,
        revision: int,
    ) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "topic": topic,
            "aggregateId": aggregate_id,
            "aggregateRevision": revision,
        }
        if topic.startswith("project."):
            keys = ("title", "researchDirection", "status", "revision")
        elif topic.startswith("round."):
            keys = ("projectId", "title", "objective", "status", "revision")
        elif topic.startswith("experiment."):
            keys = (
                "experimentId",
                "projectId",
                "roundId",
                "title",
                "status",
                "revision",
                "reviewVerdict",
                "reviewSummary",
                "reviewedBy",
                "reviewedAt",
                "decision",
                "decidedBy",
                "decidedAt",
            )
        else:
            keys = tuple(sorted(snapshot))[:12]
        for key in keys:
            if key in snapshot:
                value = snapshot[key]
                summary[key] = _public_text(value) if isinstance(value, str) else value
        return summary

    def _activity_snapshot(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "sequence": int(row["sequence"]),
            "messageId": row["message_id"],
            "eventId": row["event_id"],
            "teamId": row["team_id"],
            "topic": row["topic"],
            "aggregateType": row["aggregate_type"],
            "aggregateId": row["aggregate_id"],
            "aggregateRevision": int(row["aggregate_revision"]),
            "occurredAt": row["occurred_at"],
            "requestDigest": row["request_digest"],
            "payloadSummary": json.loads(row["payload_summary_json"]),
            "sourceId": row["source_id"],
            "createdAt": row["created_at"],
        }

    def _project_ledger_message(self, message: Mapping[str, Any]) -> dict[str, Any]:
        message_id = _clean_identifier(message.get("messageId"), "messageId")
        event_id = _clean_identifier(message.get("eventId"), "eventId")
        topic = _clean_identifier(message.get("topic"), "topic")
        aggregate_type = _clean_identifier(
            message.get("aggregateType"), "aggregateType"
        )
        aggregate_id = _clean_identifier(message.get("aggregateId"), "aggregateId")
        aggregate_revision = _clean_positive_int(
            message.get("aggregateRevision"), "aggregateRevision"
        )
        envelope = message.get("payload")
        if not isinstance(envelope, Mapping):
            raise ResearchKnowledgeValidationError("发件箱消息缺少 payload 信封")
        nested_payload = envelope.get("payload")
        snapshot = (
            nested_payload.get("snapshot")
            if isinstance(nested_payload, Mapping)
            else None
        )
        if not isinstance(snapshot, Mapping):
            raise ResearchKnowledgeValidationError("发件箱消息缺少 payload.snapshot")
        occurred_at = str(
            envelope.get("occurredAt") or message.get("createdAt") or ""
        ).strip()
        if not occurred_at:
            raise ResearchKnowledgeValidationError("发件箱消息缺少 occurredAt")
        request_digest = str(envelope.get("requestDigest") or "")
        summary = self._ledger_payload_summary(
            topic, snapshot, aggregate_id, aggregate_revision
        )
        internal = topic in _INTERNAL_EVIDENCE_TOPICS
        prepared: _PreparedSnapshot | None = None
        evidence_details: dict[str, Any] | None = None
        if internal:
            evidence_details = self._render_internal_evidence(
                topic,
                snapshot,
                aggregate_id,
                aggregate_revision,
                occurred_at,
            )
            prepared = _prepare_snapshot(str(evidence_details["text"]))
        created_snapshot = False

        def mutate(connection: sqlite3.Connection, now: str) -> dict[str, Any]:
            nonlocal created_snapshot
            team = connection.execute(
                "SELECT primary_kb_id FROM research_knowledge_teams WHERE team_id=?",
                (str(message.get("teamId", "")),),
            ).fetchone()
            team_id = str(message.get("teamId", "")).strip()
            if team is None:
                raise ResearchKnowledgeNotFoundError(f"团队 {team_id!r} 尚未初始化")
            kb_id = str(team["primary_kb_id"])
            by_message = connection.execute(
                "SELECT * FROM research_knowledge_ledger_activity WHERE message_id=?",
                (message_id,),
            ).fetchone()
            by_event = connection.execute(
                "SELECT * FROM research_knowledge_ledger_activity WHERE event_id=?",
                (event_id,),
            ).fetchone()
            if by_message is not None or by_event is not None:
                if (
                    by_message is not None
                    and by_event is not None
                    and by_message["message_id"] != by_event["message_id"]
                ):
                    raise ResearchKnowledgeValidationError(
                        "messageId 与 eventId 命中了不同的历史活动"
                    )
                existing = by_message if by_message is not None else by_event
                if (
                    existing["message_id"] != message_id
                    or existing["event_id"] != event_id
                    or existing["topic"] != topic
                    or existing["aggregate_type"] != aggregate_type
                    or existing["aggregate_id"] != aggregate_id
                    or int(existing["aggregate_revision"]) != aggregate_revision
                ):
                    raise ResearchKnowledgeValidationError(
                        "同一 messageId/eventId 被用于不同请求内容"
                    )
                return {
                    "projection": "duplicate",
                    "activity": self._activity_snapshot(existing),
                    "sourceId": existing["source_id"] or None,
                }
            source_id = ""
            if internal:
                assert prepared is not None
                assert evidence_details is not None
                relative_path, created_snapshot = self._write_snapshot_file(prepared)
                ingested_by = str(
                    self._snapshot_value(
                        snapshot,
                        "decidedBy",
                        "decided_by",
                        "reviewedBy",
                        "reviewed_by",
                        default=envelope.get("actorId", "ledger_outbox")
                        or "ledger_outbox",
                    )
                )
                ingested_role = str(
                    self._snapshot_value(
                        snapshot,
                        "decidedRole",
                        "decided_role",
                        "reviewedRole",
                        "reviewed_role",
                        default=envelope.get("actorRole", "ledger_outbox")
                        or "ledger_outbox",
                    )
                )
                source_row = self._insert_source_record(
                    connection,
                    prepared,
                    relative_path=relative_path,
                    team_id=team_id,
                    kb_id=kb_id,
                    title=str(evidence_details["title"]),
                    content_type="text/plain",
                    source_url="",
                    retrieved_at=str(evidence_details["retrievedAt"]),
                    citation_locator=str(evidence_details["locator"]),
                    origin="ledger_event",
                    source_type="ledger_event",
                    event_id=event_id,
                    ingested_by=ingested_by,
                    ingested_role=ingested_role,
                    now=now,
                )
                source_id = str(source_row["source_id"])
            connection.execute(
                "INSERT INTO research_knowledge_ledger_activity ("
                "message_id, event_id, team_id, topic, aggregate_type, aggregate_id, "
                "aggregate_revision, occurred_at, request_digest, payload_summary_json, "
                "source_id, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    message_id,
                    event_id,
                    team_id,
                    topic,
                    aggregate_type,
                    aggregate_id,
                    aggregate_revision,
                    occurred_at,
                    request_digest,
                    _dump_canonical(summary),
                    source_id,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM research_knowledge_ledger_activity WHERE message_id=?",
                (message_id,),
            ).fetchone()
            return {
                "projection": "created",
                "activity": self._activity_snapshot(row),
                "sourceId": source_id or None,
            }

        try:
            return self._execute_write(mutate)
        except BaseException:
            if created_snapshot and prepared is not None:
                self._remove_snapshot_file_if_unreferenced(prepared.sha256)
            raise

    def _retry_ledger_message(self, team_id: str, message_id: str, error: str) -> str:
        normalized_error = (error.strip() or "research knowledge projection failed")[
            :1800
        ]
        self._ledger.retry_outbox(
            team_id=team_id, message_id=message_id, error=normalized_error
        )
        return normalized_error

    def sync_ledger_outbox(
        self,
        team_id: str,
        *,
        consumer_id: str = "research_knowledge",
        limit: int = 100,
    ) -> dict[str, Any]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_consumer = _clean_identifier(consumer_id, "consumer_id")
        page_limit = _clean_limit(limit, maximum=500)
        if self._ledger is None:
            raise ResearchKnowledgeValidationError(
                "sync_ledger_outbox 需要在构造时传入 ledgers 参数"
            )
        pending = self._ledger.list_pending_outbox(
            team_id=normalized_team, limit=page_limit
        )
        team_exists = self._execute_read(
            lambda connection: (
                connection.execute(
                    "SELECT 1 FROM research_knowledge_teams WHERE team_id=?",
                    (normalized_team,),
                ).fetchone()
                is not None
            )
        )
        results: list[dict[str, Any]] = []
        activities: list[dict[str, Any]] = []
        source_ids: list[str] = []
        if not team_exists:
            for message in pending:
                message_id = _clean_identifier(message.get("messageId"), "messageId")
                error = self._retry_ledger_message(
                    normalized_team,
                    message_id,
                    "research team is not provisioned",
                )
                results.append(
                    {
                        "messageId": message_id,
                        "eventId": message.get("eventId"),
                        "topic": message.get("topic"),
                        "status": "retried",
                        "projection": "skipped",
                        "error": error,
                    }
                )
            return self._sync_summary(
                normalized_team,
                normalized_consumer,
                results,
                activities,
                source_ids,
            )

        for message in pending:
            message_id = _clean_identifier(message.get("messageId"), "messageId")
            event_id = message.get("eventId")
            topic = str(message.get("topic") or "")
            if topic not in _KNOWN_LEDGER_TOPICS:
                error = self._retry_ledger_message(
                    normalized_team,
                    message_id,
                    f"unsupported ledger topic: {topic or '(empty)'}",
                )
                results.append(
                    {
                        "messageId": message_id,
                        "eventId": event_id,
                        "topic": topic,
                        "status": "retried",
                        "projection": "unsupported_topic",
                        "error": error,
                    }
                )
                continue
            raw_message_team = message.get("teamId")
            if (
                not isinstance(raw_message_team, str)
                or raw_message_team.strip() != normalized_team
            ):
                mismatch_error = self._retry_ledger_message(
                    normalized_team,
                    message_id,
                    "ledger message teamId does not match sync team_id",
                )
                results.append(
                    {
                        "messageId": message_id,
                        "eventId": event_id,
                        "topic": topic,
                        "status": "retried",
                        "projection": "team_mismatch",
                        "error": mismatch_error,
                    }
                )
                continue
            try:
                projection = self._project_ledger_message(message)
            except Exception as error:  # noqa: BLE001 - projection must retry, never ack
                message_error = self._retry_ledger_message(
                    normalized_team,
                    message_id,
                    f"projection failed: {type(error).__name__}: {error}",
                )
                results.append(
                    {
                        "messageId": message_id,
                        "eventId": event_id,
                        "topic": topic,
                        "status": "retried",
                        "projection": "failed",
                        "error": message_error,
                    }
                )
                continue
            activity = projection["activity"]
            activities.append(activity)
            if projection.get("sourceId"):
                source_ids.append(str(projection["sourceId"]))
            try:
                self._ledger.ack_outbox(
                    team_id=normalized_team,
                    message_id=message_id,
                    consumer_id=normalized_consumer,
                )
            except Exception as error:  # noqa: BLE001 - ack failure must leave pending
                ack_error = self._retry_ledger_message(
                    normalized_team,
                    message_id,
                    f"ack failed after projection: {type(error).__name__}: {error}",
                )
                results.append(
                    {
                        "messageId": message_id,
                        "eventId": event_id,
                        "topic": topic,
                        "status": "ack_failed",
                        "projection": projection["projection"],
                        "activity": activity,
                        "sourceId": projection.get("sourceId"),
                        "error": ack_error,
                    }
                )
                continue
            results.append(
                {
                    "messageId": message_id,
                    "eventId": event_id,
                    "topic": topic,
                    "status": (
                        "idempotent_acked"
                        if projection["projection"] == "duplicate"
                        else "acked"
                    ),
                    "projection": projection["projection"],
                    "activity": activity,
                    "sourceId": projection.get("sourceId"),
                }
            )
        return self._sync_summary(
            normalized_team,
            normalized_consumer,
            results,
            activities,
            source_ids,
        )

    def _sync_summary(
        self,
        team_id: str,
        consumer_id: str,
        results: list[dict[str, Any]],
        activities: list[dict[str, Any]],
        source_ids: list[str],
    ) -> dict[str, Any]:
        return {
            "teamId": team_id,
            "consumerId": consumer_id,
            "examined": len(results),
            "acknowledged": sum(
                1
                for result in results
                if result["status"] in {"acked", "idempotent_acked"}
            ),
            "idempotent": sum(
                1 for result in results if result["status"] == "idempotent_acked"
            ),
            "retried": sum(1 for result in results if result["status"] == "retried"),
            "ackFailed": sum(
                1 for result in results if result["status"] == "ack_failed"
            ),
            "results": results,
            "activities": activities,
            "sourceIds": list(dict.fromkeys(source_ids)),
        }

    def list_ledger_activity(
        self,
        team_id: str,
        actor: Actor,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        normalized_team = _clean_identifier(team_id, "team_id")
        normalized_actor = _normalize_actor(actor)
        page_limit = _clean_limit(limit, maximum=500)

        def read(connection: sqlite3.Connection) -> list[dict[str, Any]]:
            self._require_access(
                connection,
                normalized_team,
                normalized_actor,
                "read",
                None,
                command="list_ledger_activity",
            )
            rows = connection.execute(
                "SELECT * FROM research_knowledge_ledger_activity "
                "WHERE team_id=? ORDER BY sequence ASC LIMIT ?",
                (normalized_team, page_limit),
            ).fetchall()
            return [self._activity_snapshot(row) for row in rows]

        return self._execute_read(read)
