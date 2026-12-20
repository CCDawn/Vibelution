"""Bounded summaries of actually saved Team changes.

The native Team snapshots are the sole evidence for these descriptions. Member
text is compared but never copied into the summary.
"""
from __future__ import annotations

import re
from itertools import zip_longest


_TEAM_FIELDS = ("name", "purpose", "description")
_SAFE_MEMBER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$")
_MISSING = object()


def _text(row: dict, key: str) -> str:
    value = row.get(key, "")
    return value if isinstance(value, str) else ""


def _member_id(member: dict, index: int) -> str:
    value = member.get("memberId")
    if isinstance(value, str) and _SAFE_MEMBER_ID.fullmatch(value):
        return value
    # Existing legacy rows may contain missing or unsafe identifiers. Never
    # project arbitrary stored text through the change summary.
    return f"member-{index + 1}"


def _members(row: dict) -> list[tuple[str, int, dict]]:
    result = []
    rows = row.get("members")
    if not isinstance(rows, list):
        return result
    for index, member in enumerate(rows):
        if not isinstance(member, dict):
            continue
        agent_id = member.get("agentId")
        if isinstance(agent_id, str) and agent_id:
            result.append((agent_id, index, member))
    return result


def _responsibilities(member: dict) -> list:
    values = member.get("responsibilities")
    return list(values) if isinstance(values, list) else []


def _responsibility_numbers(before: dict, after: dict) -> list[int]:
    left = _responsibilities(before)
    right = _responsibilities(after)
    if left == right:
        return []
    return [index for index, (old, new) in enumerate(
        zip_longest(left, right, fillvalue=_MISSING), start=1) if old != new]


def _change(member_id: str, fields: list[str], numbers: list[int] | None = None) -> dict:
    return {"memberId": member_id, "fields": fields,
            "responsibilityNumbers": numbers or []}


def team_change_summary(before: dict, after: dict) -> dict:
    """Describe only differences that are present in the saved snapshots."""
    changed_fields = [_field for _field in _TEAM_FIELDS
                      if _text(before, _field) != _text(after, _field)]
    before_members = _members(before)
    after_members = _members(after)
    before_by_id = {agent_id: (index, member) for agent_id, index, member in before_members}
    after_ids = {agent_id for agent_id, _index, _member in after_members}
    before_ids = set(before_by_id)

    common_before = [agent_id for agent_id, _index, _member in before_members
                     if agent_id in after_ids]
    common_after = [agent_id for agent_id, _index, _member in after_members
                    if agent_id in before_ids]
    before_rank = {agent_id: rank for rank, agent_id in enumerate(common_before)}
    after_rank = {agent_id: rank for rank, agent_id in enumerate(common_after)}

    member_changes = []
    for agent_id, index, member in after_members:
        member_id = _member_id(member, index)
        previous = before_by_id.get(agent_id)
        if previous is None:
            member_changes.append(_change(member_id, ["added"]))
            continue
        before_index, old = previous
        old_id = _member_id(old, before_index)
        fields = []
        if old_id != member_id:
            fields.append("memberId")
        if _text(old, "role") != _text(member, "role"):
            fields.append("role")
        if _text(old, "purpose") != _text(member, "purpose"):
            fields.append("purpose")
        numbers = _responsibility_numbers(old, member)
        if numbers:
            fields.append("responsibilities")
        if before_rank.get(agent_id) != after_rank.get(agent_id):
            fields.append("reordered")
        if fields:
            member_changes.append(_change(member_id, fields, numbers))

    for agent_id, index, member in before_members:
        if agent_id not in after_ids:
            member_changes.append(_change(_member_id(member, index), ["removed"]))

    if member_changes:
        changed_fields.append("members")
    return {"changedFields": changed_fields, "memberChanges": member_changes}
