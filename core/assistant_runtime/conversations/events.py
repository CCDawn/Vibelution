"""Canonical, body-free events shared by subscription observations and Patrol."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

CONVERSATION_SUBSCRIPTION = "conversation_subscription"
_SUBSCRIPTION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}")
_REVISION = re.compile(r"[a-f0-9]{64}")
_ISSUES = ("changed", "stalled", "send_unknown")


def conversation_event(row: dict[str, Any]) -> dict[str, str] | None:
    if not isinstance(row, dict) or row.get("kind") != CONVERSATION_SUBSCRIPTION:
        return None
    subscription_id = row.get("subscriptionId")
    revision = row.get("revision")
    issue = row.get("issue")
    if (not isinstance(subscription_id, str) or not _SUBSCRIPTION_ID.fullmatch(subscription_id)
            or row.get("projectId", subscription_id) != subscription_id
            or not isinstance(revision, str) or not _REVISION.fullmatch(revision)
            or not isinstance(issue, str) or issue not in _ISSUES):
        return None
    event = {
        "kind": CONVERSATION_SUBSCRIPTION,
        "projectId": subscription_id,
        "subscriptionId": subscription_id,
        "revision": revision,
        "issue": issue,
    }
    encoded = json.dumps(event, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return {**event, "eventId": hashlib.sha256(encoded.encode()).hexdigest()}
