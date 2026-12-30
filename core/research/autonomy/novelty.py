"""Team-local research memory. Adapters own evidence, comparison scope and identity."""

from __future__ import annotations

import re
import unicodedata
from threading import Lock

from . import experience


def _words(text):
    words = re.findall(
        r"[a-z]+|[\u3400-\u9fff]+", unicodedata.normalize("NFKC", text).casefold()
    )
    return [
        part
        for w in words
        for part in (
            [w]
            if w.isascii() or len(w) < 2
            else [w[i : i + 2] for i in range(len(w) - 1)]
        )
    ]


def same_idea(a, b):
    """Compare what changes and how, ignoring names, hyperparameters and the pitch."""
    for field in ("subject", "transform"):
        left, right = (_words(item.get(field, "")) for item in (a, b))
        if not left or not right:
            return False
        # A generic two-letter overlap is not evidence of a shared mechanism.
        if set(left) != set(right) and (
            len(set(left) & set(right)) < 3
            or not experience.redundant((field, left), (field, right))
        ):
            return False
    return True


def lessons(entries, *, limit=12):
    """Oldest first, one observation per design, preserve the most recent failed probe."""
    recent = {}
    for row in entries:
        key = row["id"]
        recent.pop(key, None)
        recent[key] = row
    rows = list(recent.values())
    if limit < 1:
        return []
    kept = rows[-limit:]
    if limit > 1 and not any(x["stage"] == "probe" for x in kept):
        failed = next(
            (x for x in reversed(rows[:-limit]) if x["stage"] == "probe"), None
        )
        if failed:
            kept[0] = failed
    return kept


def check_idea(proposal, past):
    """Require a contrast with a real experiment. A failed probe permits repairs."""
    if not all(
        _words(proposal.get(k, "")) for k in ("subject", "transform", "difference")
    ):
        raise ValueError("请写明研究对象、变换和可检验的区别")
    if proposal.get("nearest") not in ({x["id"] for x in past} or {"first"}):
        raise ValueError("须引用已提供的最接近尝试")
    for row in past:
        if row["stage"] != "probe" and same_idea(proposal, row):
            raise ValueError(f"研究思路与 {row['id']} 重复，改变研究对象或核心变换")


class Evaluations:
    """One experiment owner, deterministic results only. No shared global state."""

    def __init__(self, limit=4096):
        self._lock = Lock()
        self._results = {}
        self._limit = limit

    def once(self, scope, identity, evaluate, *, reusable=lambda value: True):
        key = (scope, identity)
        with self._lock:
            if key in self._results:
                return self._results[key], True
            result = evaluate()
            if len(self._results) < self._limit and reusable(result):
                self._results[key] = result
            return result, False
