"""Cheap weight estimates and LRU byte-budget eviction for in-process caches.

Long-running sessions can push a handful of cache entries into hundreds of
megabytes: parsed journal events, normalized message snapshots and per-turn
projection items all grow with the ledger. These helpers bound those caches
without walking the full object graph via ``sys.getsizeof`` on every insert:

* message/item payloads are weighed from their compact JSON length once at
  insertion time (serialized size is a conservative proxy for the in-memory
  object graph; multiplied to err toward evicting early);
* journal event caches are weighed from the journal file size already present
  in their stat signature.

Every eviction path keeps the existing entry-count cap as a second gate and
evicts least-recently-used entries. A single entry whose weight exceeds the
whole budget is skipped by the caller instead of raising.
"""

from __future__ import annotations

import json
from collections.abc import Callable, MutableMapping
from typing import Any

try:  # Optional encoder; avoids building a full Python str just to weigh a payload.
    import orjson as _orjson
except ImportError:  # pragma: no cover - environments without the extra
    _orjson = None

# Compact JSON is a lower bound for Python object memory; multiply generously.
SERIALIZED_BYTES_MULTIPLIER = 2
# Parsed journal events take roughly 2-5x the JSONL bytes on disk.
EVENT_FILE_BYTES_MULTIPLIER = 4
# Small fixed floor for entry metadata (signature, timestamps, dict slots).
ENTRY_BASE_BYTES = 256

# UTF-8 continuation bytes (10xxxxxx); stripping them leaves one byte per code point.
_UTF8_CONTINUATION_BYTES = bytes(range(0x80, 0xC0))


def _compact_json_length_fast(value: Any) -> int | None:
    """Return compact JSON character length via orjson, or ``None`` to fall back.

    ``orjson`` emits compact UTF-8 without spaces and accepts ``default=str``,
    matching the reference encoder for JSON-native payloads and most objects.
    Inputs it refuses (non-string dict keys, >64-bit ints, surrogates, deep or
    cyclic graphs) return ``None`` so the caller reuses the original
    ``json.dumps``/``repr`` path and its exact exception semantics.
    """

    if _orjson is None:
        return None
    try:
        encoded = _orjson.dumps(value, default=str)
    except Exception:  # noqa: BLE001 - fast path must fall back to the reference encoder
        return None
    if encoded.isascii():
        return len(encoded)
    # Removing continuation bytes leaves one byte per Unicode code point, which
    # matches ``len(str)`` without paying the full UTF-8 decode cost.
    return len(encoded.translate(None, _UTF8_CONTINUATION_BYTES))


def estimate_serialized_bytes(
    value: Any,
    *,
    multiplier: int = SERIALIZED_BYTES_MULTIPLIER,
) -> int:
    """Estimate one cached value's footprint from its compact JSON length.

    ``None`` costs nothing beyond the caller's fixed entry floor. Serialization
    runs once per cache write; it never recurses through ``sys.getsizeof``.
    """

    if value is None:
        return 0
    length = _compact_json_length_fast(value)
    if length is None:
        try:
            serialized = json.dumps(
                value,
                ensure_ascii=False,
                separators=(",", ":"),
                default=str,
            )
        except (TypeError, ValueError, RecursionError):
            serialized = repr(value)
        length = len(serialized)
    return max(1, length * max(1, int(multiplier)))


def estimate_event_file_bytes(
    file_size: Any,
    *,
    multiplier: int = EVENT_FILE_BYTES_MULTIPLIER,
) -> int:
    """Estimate parsed-event cache weight from the journal file size."""

    try:
        normalized_size = max(0, int(file_size))
    except (TypeError, ValueError):
        normalized_size = 0
    return ENTRY_BASE_BYTES + normalized_size * max(1, int(multiplier))


def evict_lru_entries(
    entries: MutableMapping[Any, Any],
    *,
    max_entries: int,
    max_bytes: int,
    weight_of: Callable[[Any, Any], int],
    recency_of: Callable[[Any, Any], float],
) -> None:
    """Evict least-recently-used entries until both caps fit.

    Callers pass their existing entry dict (or ordered mapping) and accessors
    for stored weight/recency so no second cache structure can drift from the
    entries tests and callers already inspect. An oversized lone entry is
    removed by the loop, so callers should skip inserting oversized entries
    when they want a miss instead of an evicted entry.
    """

    if not entries:
        return
    normalized_max_entries = max(0, int(max_entries))
    normalized_max_bytes = max(0, int(max_bytes))
    weights: dict[Any, int] = {}
    total_weight = 0
    for key, value in entries.items():
        try:
            weight = max(0, int(weight_of(key, value)))
        except Exception:  # noqa: BLE001 - malformed test/injected entries must not break reads
            weight = 0
        weights[key] = weight
        total_weight += weight
    while entries and (
        len(entries) > normalized_max_entries or total_weight > normalized_max_bytes
    ):
        try:
            victim = min(
                entries,
                key=lambda key: float(recency_of(key, entries[key])),
            )
        except Exception:  # noqa: BLE001 - fall back to insertion/eviction order
            victim = next(iter(entries))
        entries.pop(victim, None)
        total_weight -= weights.pop(victim, 0)
