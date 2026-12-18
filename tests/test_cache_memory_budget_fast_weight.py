"""Focused tests for estimate_serialized_bytes fast weighting paths.

The estimator keeps the compact-JSON/repr reference semantics while using an
optional orjson fast path for large cached payloads.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from core.infrastructure import cache_memory_budget
from core.infrastructure.cache_memory_budget import (
    ENTRY_BASE_BYTES,
    EVENT_FILE_BYTES_MULTIPLIER,
    SERIALIZED_BYTES_MULTIPLIER,
    estimate_serialized_bytes,
)


def _reference_estimate(value, *, multiplier=SERIALIZED_BYTES_MULTIPLIER):
    """Reference implementation: compact json.dumps length, repr on failure."""

    if value is None:
        return 0
    try:
        serialized = json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )
    except (TypeError, ValueError, RecursionError):
        serialized = repr(value)
    return max(1, len(serialized) * max(1, int(multiplier)))


def test_constants_remain_unchanged():
    assert SERIALIZED_BYTES_MULTIPLIER == 2
    assert EVENT_FILE_BYTES_MULTIPLIER == 4
    assert ENTRY_BASE_BYTES == 256


def test_none_is_free_and_non_none_is_positive_int():
    assert estimate_serialized_bytes(None) == 0
    assert estimate_serialized_bytes(None, multiplier=7) == 0
    for value in (False, 0, "", [], {}, (), "x"):
        weight = estimate_serialized_bytes(value)
        assert isinstance(weight, int)
        assert weight >= 1
        assert weight == _reference_estimate(value)


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        None,
        0,
        -17,
        1.5,
        "plain text",
        "",
        [],
        {},
        [1, "two", None, True],
        {"role": "user", "content": "hello", "metadata": {"turn": 3, "tags": ["a", "b"]}},
        ("tuple", (1, {"nested": "value"})),
    ],
)
def test_basic_json_values_match_reference(value):
    assert estimate_serialized_bytes(value) == _reference_estimate(value)
    assert estimate_serialized_bytes(value, multiplier=3) == _reference_estimate(
        value,
        multiplier=3,
    )


@pytest.mark.parametrize(
    "value",
    [
        "中文内容",
        "emoji 🙂🚀✨",
        {"text": "混合 ASCII 与中文以及 🙂 emoji", "lines": ["第一行", "第二行"]},
    ],
)
def test_unicode_and_emoji_match_reference(value):
    assert estimate_serialized_bytes(value) == _reference_estimate(value)


def test_custom_object_default_str_matches_reference():
    class Displayable:
        def __str__(self) -> str:
            return "CUSTOM<中文>"

    value = {"items": [Displayable(), {"nested": Displayable()}]}
    assert estimate_serialized_bytes(value) == _reference_estimate(value)


@pytest.mark.parametrize(
    "value",
    [
        b"bytes\xff",
        {1, 2, 3},
        Decimal("1.2300"),
    ],
)
def test_stdlib_non_json_objects_match_reference(value):
    assert estimate_serialized_bytes(value) == _reference_estimate(value)


@pytest.mark.parametrize(
    "value",
    [
        {1: "a", 2: "中文"},
        {("bad",): 1},
        2**70,
        {1: 2**70},
    ],
)
def test_orjson_rejected_payloads_match_reference(value):
    # Non-string keys and >64-bit ints make orjson raise; the original
    # json.dumps/repr path must produce the same result.
    assert estimate_serialized_bytes(value) == _reference_estimate(value)


def test_circular_references_match_repr_fallback():
    cyclic_list: list[object] = []
    cyclic_list.append(cyclic_list)
    cyclic_dict: dict[str, object] = {}
    cyclic_dict["self"] = cyclic_dict
    for value in (cyclic_list, cyclic_dict):
        assert estimate_serialized_bytes(value) == _reference_estimate(value)
        assert estimate_serialized_bytes(value) == max(
            1,
            len(repr(value)) * SERIALIZED_BYTES_MULTIPLIER,
        )


def test_deep_nesting_matches_reference():
    value: object = "leaf"
    for _ in range(300):
        value = [value]
    assert estimate_serialized_bytes(value) == _reference_estimate(value)


def test_lone_surrogate_falls_back_to_reference():
    value = {"text": "broken \ud800 surrogate"}
    assert estimate_serialized_bytes(value) == _reference_estimate(value)


def test_nan_and_infinity_stay_same_order_of_magnitude():
    value = {"nan": float("nan"), "inf": float("inf"), "neg_inf": float("-inf")}
    reference = _reference_estimate(value)
    estimate = estimate_serialized_bytes(value)
    assert estimate >= 1
    # orjson encodes non-finite floats as null instead of NaN/Infinity; the
    # estimate stays in the same range instead of distorting cache weights.
    assert 0.5 <= estimate / reference <= 2.0
    assert estimate_serialized_bytes({**value, "extra": "x" * 100}) > estimate


def test_bad_str_exception_parity():
    class BadStr:
        def __str__(self) -> str:
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        _reference_estimate(BadStr())
    with pytest.raises(RuntimeError):
        estimate_serialized_bytes(BadStr())


def test_non_string_str_result_falls_back_to_repr():
    class BadType:
        def __str__(self):
            return 123  # type: ignore[return-value]

    value = BadType()
    assert estimate_serialized_bytes(value) == _reference_estimate(value)
    assert estimate_serialized_bytes(value) == max(
        1,
        len(repr(value)) * SERIALIZED_BYTES_MULTIPLIER,
    )


def _ascii_payload(count: int) -> tuple[dict[str, object], ...]:
    return tuple(
        {
            "role": "assistant" if index % 2 else "user",
            "content": "hello world " * 20,
            "metadata": {"index": index, "tokens": index * 37},
        }
        for index in range(count)
    )


def _unicode_payload(count: int) -> tuple[dict[str, object], ...]:
    return tuple(
        {
            "role": "assistant" if index % 2 else "user",
            "content": f"消息 {index} 中文测试内容🙂 " + ("line of text " * 4),
            "metadata": {
                "index": index,
                "tokens": index * 37,
                "tags": ["alpha", "beta", "gamma"],
                "nested": {"ok": True, "count": index, "label": "混合 mix"},
            },
        }
        for index in range(count)
    )


@pytest.mark.parametrize("payload_builder", [_ascii_payload, _unicode_payload])
def test_large_payload_matches_reference_and_stays_monotonic(payload_builder):
    small = payload_builder(10)
    large = payload_builder(1000)
    small_weight = estimate_serialized_bytes(small)
    large_weight = estimate_serialized_bytes(large)
    assert small_weight == _reference_estimate(small)
    assert large_weight == _reference_estimate(large)
    assert large_weight > small_weight
    assert large_weight / small_weight == pytest.approx(
        _reference_estimate(large) / _reference_estimate(small)
    )


def test_inputs_are_not_mutated_and_results_are_repeatable():
    value = {
        "role": "user",
        "content": "中文",
        "metadata": {"tags": ["a", "b"], "count": 2},
    }
    before = json.loads(json.dumps(value))
    first = estimate_serialized_bytes(value)
    second = estimate_serialized_bytes(value)
    assert first == second
    assert value == before


@pytest.mark.parametrize("multiplier", [0, -2, 1, 5])
def test_multiplier_edges_match_reference(multiplier):
    value = {"text": "中文🙂"}
    assert estimate_serialized_bytes(value, multiplier=multiplier) == _reference_estimate(
        value,
        multiplier=multiplier,
    )


def test_fallback_without_orjson_matches_reference(monkeypatch):
    monkeypatch.setattr(cache_memory_budget, "_orjson", None)
    for value in (
        {"text": "中文🙂", "values": [1, 2, 3]},
        b"bytes",
        {1: "key"},
    ):
        assert estimate_serialized_bytes(value) == _reference_estimate(value)
