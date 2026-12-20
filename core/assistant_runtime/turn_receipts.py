"""Bounded, evidence-only management write receipts for one turn.

Only verified successful tool results whose arguments and result agree are
reported. Failed, reused, denied or malformed events are ignored and never
erase an earlier verified success. Two verified successes for the same action,
project and request id with different update digests are treated as a conflict.
Output contains allowlisted field names only and never submitted values.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any


_MANAGE_TOOL = "personal_assistant_manage_tool"
_TOOL_RESULT_EVENT = "tool_result"
_ACTION_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,95}$")

# Only these field names may be echoed. Values are never rendered.
_FIELD_WHITELIST = frozenset({
    "name", "description", "purpose", "members",
    "displayName", "llmBindings", "promptTemplateId", "personaProfile", "taskProfile",
    "allowedTools", "preferredTools", "blockedTools", "readScopes", "writeScopes",
    "allowedCommandKinds", "delegationAccess", "approvalOverrides", "maxCallsPerTurn",
    "maxCallsPerTurnByModelFamily", "perToolRules",
    "inboxSourceId", "ownerType", "ownerId", "knowledgeBaseId", "title", "summary", "tags",
})

_MAX_RECORDS = 4
_HEAD_RECORDS = 2
_TAIL_RECORDS = 2
_MAX_FIELDS = 5
_MAX_CHARS = 1600
_HEADER = "本轮管理写操作核验回执（仅列出有匹配证据的已验证成功）"
_FOOTER = (
    "请核对整轮回执。已成功请求不要重放，参数变化需使用新的 request_id，"
    "未知或未列出的请求先查原回执。"
)


def _parse_success_arguments(
    call: dict[str, Any],
) -> tuple[str, str, str, dict[str, Any]] | None:
    arguments = call.get("arguments")
    if not isinstance(arguments, dict):
        return None
    action = arguments.get("action")
    raw = arguments.get("arguments_json")
    if not isinstance(action, str) or not _ACTION_RE.fullmatch(action):
        return None
    if not isinstance(raw, str):
        return None
    try:
        decoded = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(decoded, dict):
        return None
    request_id = decoded.get("request_id")
    updates = decoded.get("updates")
    if not isinstance(request_id, str) or not _REQUEST_ID_RE.fullmatch(request_id):
        return None
    if not isinstance(updates, dict):
        return None
    project = decoded.get("project_id", decoded.get("projectId", ""))
    if project is None:
        project = ""
    if not isinstance(project, str):
        return None
    return action, project, request_id, updates


def _is_verified_success(call: dict[str, Any], action: str, request_id: str) -> bool:
    if call.get("semanticStatus") != "succeeded":
        return False
    raw_result = call.get("result")
    if not isinstance(raw_result, str):
        return False
    try:
        result = json.loads(raw_result)
    except (TypeError, ValueError, RecursionError):
        return False
    return (
        isinstance(result, dict)
        and result.get("action") == action
        and result.get("requestId") == request_id
        and result.get("status") == "completed"
        and result.get("verified") is True
        and result.get("reused") is False
    )


def _updates_digest(updates: dict[str, Any]) -> bytes | None:
    try:
        canonical = json.dumps(
            updates, sort_keys=True, ensure_ascii=True, separators=(",", ":")
        )
    except (TypeError, ValueError, RecursionError):
        return None
    return hashlib.sha256(canonical.encode("utf-8")).digest()


def management_receipts(events: Any, turn_id: Any) -> str:
    """Summarize verified management writes from one turn's raw journal events."""
    if not isinstance(turn_id, str) or not turn_id or events is None:
        return ""
    try:
        iterator = iter(events)
    except TypeError:
        return ""

    records: dict[tuple[str, str, str], dict[str, Any]] = {}
    conflicted: set[tuple[str, str, str]] = set()
    for order, event in enumerate(iterator):
        try:
            if getattr(event, "turn_id", None) != turn_id:
                continue
            if getattr(event, "event_type", None) != _TOOL_RESULT_EVENT:
                continue
            payload = getattr(event, "payload", None)
            if not isinstance(payload, dict):
                continue
            call = payload.get("toolCall")
            if not isinstance(call, dict) or call.get("name") != _MANAGE_TOOL:
                continue
            parsed = _parse_success_arguments(call)
            if parsed is None:
                continue
            action, project, request_id, updates = parsed
            if not _is_verified_success(call, action, request_id):
                continue
            digest = _updates_digest(updates)
            if digest is None:
                continue
            key = (action, project, request_id)
            if key in conflicted:
                continue
            entry = records.get(key)
            if entry is None:
                fields = tuple(
                    sorted(name for name in updates if name in _FIELD_WHITELIST)
                )[:_MAX_FIELDS]
                records[key] = {
                    "action": action,
                    "request_id": request_id,
                    "fields": fields,
                    "digest": digest,
                    "first_order": order,
                    "count": 1,
                }
            elif entry["digest"] != digest:
                conflicted.add(key)
                records.pop(key, None)
            else:
                entry["count"] += 1
        except Exception:
            continue

    if not records:
        return ""
    ordered = sorted(records.values(), key=lambda item: item["first_order"])

    def render(entry: dict[str, Any]) -> str:
        fields = ",".join(entry["fields"]) if entry["fields"] else "(none)"
        line = f"- {entry['action']} request_id={entry['request_id']} fields={fields}"
        if entry["count"] > 1:
            line += f" seen={min(entry['count'], 999999)}"
        return line

    lines = [_HEADER]
    if len(ordered) > _MAX_RECORDS:
        head = ordered[:_HEAD_RECORDS]
        tail = ordered[-_TAIL_RECORDS:]
        omitted = len(ordered) - len(head) - len(tail)
        lines.extend(render(entry) for entry in head)
        lines.append(f"- ... 已省略 {omitted} 条中间回执 ...")
        lines.extend(render(entry) for entry in tail)
    else:
        lines.extend(render(entry) for entry in ordered)
    lines.append(_FOOTER)
    return "\n".join(lines)[:_MAX_CHARS]
