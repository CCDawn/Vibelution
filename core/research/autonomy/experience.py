"""Small deterministic projections. Storage, evidence and permissions stay with each team."""

import json


def window(rows, *, limit=6, byte_limit=1800):
    """Keep the latest measurement, strongest gain and recent failures, in time order.

    Callers supply comparable, oldest-first summaries from the same experiment
    contract. Drop whole observations, never truncate a decision or its score.
    """
    if not rows or limit < 1:
        return []
    best = max(range(len(rows)), key=lambda i: rows[i]["gain"])
    recent = range(len(rows) - 1, -1, -1)
    stalled = next((i for i in recent if rows[i]["gain"] <= 0), best)
    selected = []
    used = 2
    for i in dict.fromkeys((len(rows) - 1, best, stalled, *recent)):
        size = len(
            json.dumps(
                rows[i], ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode()
        ) + bool(selected)
        if used + size <= byte_limit:
            selected.append(i)
            used += size
        if len(selected) == limit:
            break
    return [rows[i] for i in sorted(selected)]


def alternatives(choices, slot, slots=2):
    """Blind allocation without seeing the other author's choice."""
    if not 0 <= slot < slots:
        raise ValueError("invalid proposal slot")
    return choices[slot::slots] if len(choices) >= slots else choices[:]


def redundant(candidate, reference):
    """Reject copies and subsets with the same mechanism and controls."""
    method, features = candidate
    previous, other = reference
    if method != previous:
        return False
    left, right = set(features), set(other)
    return left == right or bool(
        left
        and right
        and (
            left <= right
            or right <= left
            or 4 * len(left & right) >= 3 * len(left | right)
        )
    )
