"""Deterministic duplicate detection for Dawn research plans.

`fingerprint` identifies the scientific intervention represented by the required
operation, method, weights, sample, metrics, and budget fields. Question,
falsifier, and optional display/provenance fields are excluded from identity.
Formatting punctuation, case, and whitespace are ignored while numeric signs
and decimal notation are preserved. `duplicate` checks historical plans whose
status is running, awaiting_review, accepted, rejected, or completed.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata

_REQUIRED_FIELDS = (
    "operation",
    "method",
    "question",
    "falsifier",
    "weights",
    "sample",
    "metrics",
    "budget",
)
_IDENTITY_FIELDS = ("operation", "method", "weights", "sample", "metrics", "budget")
_OPTIONAL_FIELDS = frozenset(("labels", "title", "round", "metadata"))
_ALLOWED_FIELDS = frozenset(_REQUIRED_FIELDS) | _OPTIONAL_FIELDS
_HISTORY_FIELDS = frozenset(("round", "status", "plan"))
_CONSIDERED_STATUSES = frozenset(
    ("running", "awaiting_review", "accepted", "rejected", "completed")
)
_IGNORED_STATUSES = frozenset(("draft", "cancelled"))
_NUMBER_RE = re.compile(
    r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?",
    re.IGNORECASE,
)


def _strip_punctuation(value: str) -> str:
    return "".join(char for char in value if char.isalnum())


def _canonicalize(value: str) -> str:
    folded = unicodedata.normalize("NFKC", value).casefold()
    compact = "".join(char for char in folded if not char.isspace())
    pieces: list[str] = []
    cursor = 0
    for match in _NUMBER_RE.finditer(compact):
        start = match.start()
        token = match.group(0)
        if token[0] in "+-" and start > 0 and compact[start - 1].isalpha():
            pieces.append(_strip_punctuation(compact[cursor : start + 1]))
            token = token[1:]
        else:
            pieces.append(_strip_punctuation(compact[cursor:start]))
        pieces.append(token)
        cursor = match.end()
    pieces.append(_strip_punctuation(compact[cursor:]))
    return "".join(pieces)


def _validated_identity(plan: dict) -> dict[str, str]:
    if not isinstance(plan, dict):
        raise ValueError("plan must be a dict")  # noqa: TRY004

    missing = [field for field in _REQUIRED_FIELDS if field not in plan]
    if missing:
        raise ValueError(f"plan missing required fields: {', '.join(missing)}")

    unexpected = set(plan) - _ALLOWED_FIELDS
    if unexpected:
        names = ", ".join(sorted(repr(name) for name in unexpected))
        raise ValueError(f"plan has unexpected fields: {names}")

    for field in _REQUIRED_FIELDS:
        value = plan[field]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"plan.{field} must be a non-empty string")

    identity: dict[str, str] = {}
    for field in _IDENTITY_FIELDS:
        canonical = _canonicalize(plan[field])
        if not canonical:
            raise ValueError(f"plan.{field} has no identity content")
        identity[field] = canonical
    return identity


def fingerprint(plan: dict) -> str:
    """Return the stable SHA-256 identity of a research plan."""

    identity = _validated_identity(plan)
    encoded = json.dumps(
        identity,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _history_plan(row: object, index: int) -> tuple[str, str | None]:
    if not isinstance(row, dict):
        raise ValueError(f"history[{index}] must be a dict")  # noqa: TRY004
    if set(row) != _HISTORY_FIELDS:
        raise ValueError(
            f"history[{index}] must contain exactly round, status, and plan"
        )

    round_id = row["round"]
    if not isinstance(round_id, str) or not round_id.strip():
        raise ValueError(f"history[{index}].round must be a non-empty string")

    status = row["status"]
    if not isinstance(status, str) or not status.strip():
        raise ValueError(f"history[{index}].status must be a non-empty string")

    plan = row["plan"]
    if status in _IGNORED_STATUSES:
        if not isinstance(plan, dict):
            raise ValueError(f"history[{index}].plan must be a dict")
        return round_id, None

    if status not in _CONSIDERED_STATUSES:
        raise ValueError(f"history[{index}].status is unsupported: {status!r}")

    try:
        return round_id, fingerprint(plan)
    except ValueError as exc:
        raise ValueError(f"history[{index}].plan: {exc}") from exc


def history_index(history: list[dict]) -> dict[str, str]:
    """Validate all rows, retaining the first eligible round for each plan."""
    if not isinstance(history, list):
        raise ValueError("history must be a list")  # noqa: TRY004
    rounds: dict[str, str] = {}
    for index, row in enumerate(history):
        round_id, key = _history_plan(row, index)
        if key is not None:
            rounds.setdefault(key, round_id)
    return rounds


def duplicate(plan: dict, history: list[dict]) -> str | None:
    """Return the first matching considered round, or None."""
    target = fingerprint(plan)
    return history_index(history).get(target)
