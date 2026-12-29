"""Long-session cache byte budgets and safe per-turn projection freezing.

Covers:
- byte-budget + LRU eviction and oversized-entry skip for the projection,
  turn-item, journal-bridge, journal-prefix, disk ledger and visible-message
  caches;
- deep-copy isolation of cached turn items;
- per-turn cache keys derived from the folded active slice: plain appends keep
  terminal turns warm, rebase operations (edit/regenerate/head_select) never
  serve a stale projection, and inactive turns never consult old entries.
"""

from __future__ import annotations

import time

import pytest

from core.chat import conversation_ledger as conversation_ledger_module
from core.chat import turn_journal
from core.chat.conversation_ledger import (
    EVENT_ASSISTANT_MESSAGE,
    EVENT_BRANCH_REBASE,
    EVENT_TURN_COMPLETED,
    EVENT_TURN_STARTED,
    EVENT_USER_MESSAGE,
    append_conversation_event,
    load_conversation_events_cached,
)
from core.chat.turn_journal import (
    EVENT_ASSISTANT_ITEM_COMMITTED,
    TurnJournalEvent,
    load_turn_events,
    turn_journal_path,
)
from core.infrastructure import developer_sandbox
from core.infrastructure.cache_memory_budget import (
    ENTRY_BASE_BYTES,
    estimate_event_file_bytes,
    estimate_serialized_bytes,
)
from core.web.services import session_service
from core.web.services.session import (
    journal_bridge,
    projection,
    signals_format,
    turn_steer,
)


def _fake_clock(start: float = 100.0, step: float = 1.0):
    """Return a monotonically increasing tick source for deterministic LRU tests."""

    current = [float(start)]

    def tick() -> float:
        current[0] += float(step)
        return current[0]

    return tick


def _clock_time(**overrides):
    """Proxy the stdlib time module with deterministic clock functions."""

    class _TimeProxy:
        def __getattr__(self, name: str):
            if name in overrides:
                return overrides[name]
            return getattr(time, name)

    return _TimeProxy()


@pytest.fixture(autouse=True)
def _clean_long_session_caches(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "operator-data"))
    monkeypatch.setattr(
        developer_sandbox,
        "is_developer_mode_enabled",
        lambda *_args, **_kwargs: False,
    )
    projection._LEDGER_PROJECTION_CACHE.clear()
    projection._clear_turn_item_cache()
    journal_bridge.invalidate_session_conversation_events_cache()
    turn_journal._TURN_EVENTS_PREFIX_CACHE.clear()
    conversation_ledger_module._CONVERSATION_EVENTS_DISK_CACHE.clear()
    signals_format._reset_session_ledger_visible_messages_cache()
    yield
    projection._LEDGER_PROJECTION_CACHE.clear()
    projection._clear_turn_item_cache()
    journal_bridge.invalidate_session_conversation_events_cache()
    turn_journal._TURN_EVENTS_PREFIX_CACHE.clear()
    conversation_ledger_module._CONVERSATION_EVENTS_DISK_CACHE.clear()
    signals_format._reset_session_ledger_visible_messages_cache()


def _journal_event(
    sequence: int,
    event_type: str,
    *,
    event_id: str = "",
    turn_id: str = "turn-1",
    payload: dict | None = None,
    session_id: str = "freeze-session",
) -> TurnJournalEvent:
    event = TurnJournalEvent.from_dict(
        {
            "eventId": event_id or f"evt-{sequence}",
            "sessionId": session_id,
            "turnId": turn_id,
            "sequence": sequence,
            "eventType": event_type,
            "status": "recorded",
            "timestamp": f"2026-12-18T00:00:{sequence:02d}Z",
            "payload": payload or {},
        }
    )
    assert event is not None
    return event


def _base_branch_events() -> list[TurnJournalEvent]:
    return [
        _journal_event(1, EVENT_USER_MESSAGE, payload={"content": "first question"}),
        _journal_event(
            2,
            EVENT_ASSISTANT_ITEM_COMMITTED,
            payload={"kind": "assistant_message", "itemId": "a1", "text": "answer 1"},
        ),
        _journal_event(3, EVENT_TURN_COMPLETED),
        _journal_event(4, EVENT_USER_MESSAGE, turn_id="turn-2", payload={"content": "second question"}),
        _journal_event(
            5,
            EVENT_ASSISTANT_ITEM_COMMITTED,
            turn_id="turn-2",
            payload={"kind": "assistant_message", "itemId": "a2", "text": "answer 2"},
        ),
        _journal_event(6, EVENT_TURN_COMPLETED, turn_id="turn-2"),
    ]


def _uncached_turn_projection(events, turn_id: str):
    return (
        turn_journal.session_turn_items_from_events(events, turn_id=turn_id),
        turn_steer.display_item_order_provenance(events, turn_id=turn_id),
    )


def _install_event_loader(monkeypatch, events: list[TurnJournalEvent]) -> None:
    monkeypatch.setattr(
        session_service,
        "_load_session_conversation_events_cached",
        lambda _session_id: list(events),
    )


def _count_turn_item_projection(monkeypatch) -> list[str]:
    calls: list[str] = []
    original = turn_journal._session_turn_items_from_active_events

    def counting(event_list, *, turn_id=""):
        calls.append(str(turn_id or ""))
        return original(event_list, turn_id=turn_id)

    monkeypatch.setattr(turn_journal, "_session_turn_items_from_active_events", counting)
    return calls


# ---------------------------------------------------------------------------
# Byte budgets: projection snapshot + turn-item caches
# ---------------------------------------------------------------------------


def test_projection_cache_byte_budget_evicts_lru_and_skips_oversized(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        projection,
        "time",
        _clock_time(perf_counter=_fake_clock()),
    )
    messages = tuple({"role": "user", "content": "m" * 200} for _ in range(2))
    entry_weight = ENTRY_BASE_BYTES + estimate_serialized_bytes(messages)
    monkeypatch.setattr(
        projection,
        "_LEDGER_PROJECTION_CACHE_MAX_BYTES",
        entry_weight * 2 + 64,
    )

    projection._store_ledger_projection_cache_entry("proj-a", ("sig-a", 0, 1, 1), messages=messages)
    projection._store_ledger_projection_cache_entry("proj-b", ("sig-b", 0, 1, 1), messages=messages)
    # Hit refreshes proj-a's recency; storing proj-c must evict the older proj-b.
    assert projection._ledger_projection_cache_entry("proj-a", ("sig-a", 0, 1, 1)) is not None
    projection._store_ledger_projection_cache_entry("proj-c", ("sig-c", 0, 1, 1), messages=messages)

    cache = projection._LEDGER_PROJECTION_CACHE
    key_a = projection._ledger_projection_cache_key("proj-a")
    key_b = projection._ledger_projection_cache_key("proj-b")
    key_c = projection._ledger_projection_cache_key("proj-c")
    assert key_a in cache and key_c in cache
    assert key_b not in cache
    assert projection._ledger_projection_cache_entry("proj-b", ("sig-b", 0, 1, 1)) is None

    # A single snapshot larger than the entire budget is skipped gracefully and
    # leaves the existing fitting entry untouched.
    projection._LEDGER_PROJECTION_CACHE.clear()
    projection._store_ledger_projection_cache_entry("proj-small", ("sig-s", 0, 1, 1), messages=messages)
    big_messages = tuple({"role": "user", "content": "x" * 4000} for _ in range(2))
    assert ENTRY_BASE_BYTES + estimate_serialized_bytes(big_messages) > entry_weight * 2 + 64
    projection._store_ledger_projection_cache_entry("proj-big", ("sig-big", 0, 1, 1), messages=big_messages)

    small_entry = projection._ledger_projection_cache_entry("proj-small", ("sig-s", 0, 1, 1))
    assert small_entry is not None and small_entry["messages"] == messages
    assert projection._ledger_projection_cache_key("proj-big") not in cache


def test_turn_item_cache_byte_budget_lru_oversized_skip_and_deepcopy():
    def entry(tag: str):
        return [{"itemId": tag, "text": "x" * 600}], {f"alias-{tag}": {"orderSequence": 1}}

    items_one, order_one = entry("1")
    weight = projection._turn_item_entry_weight(items_one, order_one)
    projection._clear_turn_item_cache()
    original_max = projection._TURN_ITEM_CACHE_MAX_BYTES
    projection._TURN_ITEM_CACHE_MAX_BYTES = weight * 2 + 64
    try:
        projection._turn_item_cache_put(("s", "t1", "d1"), *entry("1"))
        projection._turn_item_cache_put(("s", "t2", "d2"), *entry("2"))
        # Access refreshes t1 to most-recently-used; adding t3 evicts t2.
        assert projection._turn_item_cache_get(("s", "t1", "d1")) is not None
        projection._turn_item_cache_put(("s", "t3", "d3"), *entry("3"))

        assert projection._turn_item_cache_get(("s", "t2", "d2")) is None
        assert projection._turn_item_cache_get(("s", "t1", "d1")) is not None
        assert projection._turn_item_cache_get(("s", "t3", "d3")) is not None
        assert len(projection._TURN_ITEM_CACHE) == 2

        # Replacement refreshes recency without double-counting the old value.
        projection._turn_item_cache_put(("s", "t1", "d1"), *entry("1"))
        projection._turn_item_cache_put(("s", "t4", "d4"), *entry("4"))
        assert projection._turn_item_cache_get(("s", "t3", "d3")) is None
        assert projection._TURN_ITEM_CACHE_TOTAL_BYTES == weight * 2
        # Oversized replacements invalidate only the previous value.
        projection._turn_item_cache_put(("s", "t1", "d1"), [{"text": "x" * (weight * 3)}], {})
        assert projection._turn_item_cache_get(("s", "t1", "d1")) is None
        assert projection._TURN_ITEM_CACHE_TOTAL_BYTES == weight
        projection._clear_turn_item_cache()
        projection._TURN_ITEM_CACHE_MAX_BYTES = weight - 1
        projection._turn_item_cache_put(("s", "big", "d-big"), *entry("big"))
        assert projection._TURN_ITEM_CACHE == {}
        assert projection._TURN_ITEM_CACHE_TOTAL_BYTES == 0
    finally:
        projection._TURN_ITEM_CACHE_MAX_BYTES = original_max

    # Cached items/order return independent deep copies, and the cache keeps
    # its own snapshot when the producer mutates the input afterwards.
    projection._clear_turn_item_cache()
    items = [{"id": "1", "metadata": {"nested": {"value": 1}}}]
    order = {"alias": {"contentOffset": 3}}
    projection._turn_item_cache_put(("s", "copy", "d-copy"), items, order)
    items[0]["metadata"]["nested"]["value"] = 99
    order["alias"]["contentOffset"] = 99
    first_items, first_order = projection._turn_item_cache_get(("s", "copy", "d-copy"))
    assert first_items[0]["metadata"]["nested"]["value"] == 1
    assert first_order["alias"]["contentOffset"] == 3
    first_items[0]["metadata"]["nested"]["value"] = 77
    first_order["alias"]["contentOffset"] = 77
    second_items, second_order = projection._turn_item_cache_get(("s", "copy", "d-copy"))
    assert second_items[0]["metadata"]["nested"]["value"] == 1
    assert second_order["alias"]["contentOffset"] == 3


# ---------------------------------------------------------------------------
# Per-turn freeze + branch rebase parity
# ---------------------------------------------------------------------------


def test_turn_item_cache_freezes_terminal_turns_across_plain_appends(monkeypatch):
    events = [
        _journal_event(1, EVENT_TURN_STARTED, turn_id="turn-1"),
        _journal_event(2, EVENT_USER_MESSAGE, turn_id="turn-1", payload={"content": "q1"}),
        _journal_event(
            3,
            EVENT_ASSISTANT_ITEM_COMMITTED,
            turn_id="turn-1",
            payload={"kind": "assistant_message", "itemId": "a1", "text": "answer 1"},
        ),
        _journal_event(4, EVENT_TURN_COMPLETED, turn_id="turn-1"),
        _journal_event(5, EVENT_TURN_STARTED, turn_id="turn-2"),
        _journal_event(6, EVENT_USER_MESSAGE, turn_id="turn-2", payload={"content": "q2"}),
        _journal_event(
            7,
            EVENT_ASSISTANT_ITEM_COMMITTED,
            turn_id="turn-2",
            payload={"kind": "assistant_message", "itemId": "a2", "text": "partial"},
        ),
    ]
    _install_event_loader(monkeypatch, events)
    calls = _count_turn_item_projection(monkeypatch)
    projection._clear_turn_item_cache()

    first = projection._SessionJournalProjection("freeze-session", entry_signature=("journal", 0, 0, 0))
    items_t1, order_t1 = first.for_turn("freeze-session", "turn-1")
    items_t2_before, order_t2_before = first.for_turn("freeze-session", "turn-2")
    assert [item["text"] for item in items_t1] == ["answer 1"]
    assert [item["text"] for item in items_t2_before] == ["partial"]
    assert calls == ["turn-1", "turn-2"]

    # Plain append to the open turn: terminal turn 1 stays warm and only the
    # open turn re-projects.
    events.append(
        _journal_event(
            8,
            EVENT_ASSISTANT_ITEM_COMMITTED,
            turn_id="turn-2",
            payload={"kind": "assistant_message", "itemId": "a2", "text": "complete"},
        )
    )
    calls.clear()
    second = projection._SessionJournalProjection("freeze-session", entry_signature=("journal", 0, 0, 0))
    hit_t1 = second.for_turn("freeze-session", "turn-1")
    assert hit_t1 == (items_t1, order_t1)
    assert calls == [], "terminal turn projection must be served from the per-turn cache"

    items_t2_after, order_t2_after = second.for_turn("freeze-session", "turn-2")
    assert calls == ["turn-2"], "only the open turn may re-project after an append"
    assert items_t2_after != items_t2_before
    expected_t2 = _uncached_turn_projection(events, "turn-2")
    assert (items_t2_after, order_t2_after) == expected_t2
    assert order_t2_after == order_t2_before  # same items, provenance unchanged

    # Returned cached values stay isolated from caller mutation.
    hit_t1[0][0]["text"] = "mutated"
    third = projection._SessionJournalProjection("freeze-session", entry_signature=("journal", 0, 0, 0))
    refreshed_t1, _ = third.for_turn("freeze-session", "turn-1")
    assert [item["text"] for item in refreshed_t1] == ["answer 1"]


@pytest.mark.parametrize("operation", ["edit", "regenerate", "head_select"])
def test_turn_item_cache_branch_rebase_parity(monkeypatch, operation):
    events = _base_branch_events()
    _install_event_loader(monkeypatch, events)
    projection._clear_turn_item_cache()

    warm = projection._SessionJournalProjection("freeze-session", entry_signature=("journal", 0, 0, 0))
    old_t1 = warm.for_turn("freeze-session", "turn-1")
    old_t2 = warm.for_turn("freeze-session", "turn-2")
    assert old_t1[0] and old_t2[0]

    if operation == "edit":
        events.append(
            _journal_event(
                7,
                EVENT_BRANCH_REBASE,
                turn_id="turn-3",
                payload={
                    "operation": "edit",
                    "fromEventId": "evt-1",
                    "branchId": "branch-edit",
                },
            )
        )
        events.append(_journal_event(8, EVENT_USER_MESSAGE, turn_id="turn-3", payload={"content": "edited"}))
        events.append(
            _journal_event(
                9,
                EVENT_ASSISTANT_ITEM_COMMITTED,
                turn_id="turn-3",
                payload={"kind": "assistant_message", "itemId": "a3", "text": "edited answer"},
            )
        )
    elif operation == "regenerate":
        events.append(
            _journal_event(
                7,
                EVENT_BRANCH_REBASE,
                turn_id="turn-3",
                payload={
                    "operation": "regenerate",
                    "fromEventId": "evt-1",
                    "branchId": "branch-regen",
                },
            )
        )
        events.append(_journal_event(8, EVENT_USER_MESSAGE, turn_id="turn-3", payload={"content": "regenerated"}))
        events.append(
            _journal_event(
                9,
                EVENT_ASSISTANT_ITEM_COMMITTED,
                turn_id="turn-3",
                payload={"kind": "assistant_message", "itemId": "a3", "text": "regenerated answer"},
            )
        )
    else:
        # Build an alternative branch that replaces turn-1's active assistant
        # item, then head_select back to the original branch.
        events.append(
            _journal_event(
                7,
                EVENT_BRANCH_REBASE,
                turn_id="turn-3",
                payload={
                    "operation": "edit",
                    "fromEventId": "evt-1",
                    "branchId": "branch-alt",
                },
            )
        )
        events.append(
            _journal_event(
                8,
                EVENT_ASSISTANT_ITEM_COMMITTED,
                turn_id="turn-1",
                payload={"kind": "assistant_message", "itemId": "a1-alt", "text": "alt answer"},
            )
        )

    after_branch = projection._SessionJournalProjection("freeze-session", entry_signature=("journal", 0, 0, 0))
    for turn_id in ("turn-1", "turn-2", "turn-3"):
        expected = _uncached_turn_projection(events, turn_id)
        assert after_branch.for_turn("freeze-session", turn_id) == expected

    if operation == "head_select":
        # The alternative branch is active now and changed turn-1's slice.
        alt_projection = after_branch.for_turn("freeze-session", "turn-1")
        alt_items = alt_projection[0]
        assert [item["text"] for item in alt_items] == ["alt answer"]
        assert alt_projection != old_t1

        events.append(
            _journal_event(
                9,
                EVENT_BRANCH_REBASE,
                turn_id="turn-3",
                payload={
                    "operation": "head_select",
                    "fromEventId": "evt-5",
                    "branchId": "main",
                },
            )
        )
        restored = projection._SessionJournalProjection("freeze-session", entry_signature=("journal", 0, 0, 0))
        restored_t1, restored_order_t1 = restored.for_turn("freeze-session", "turn-1")
        assert [item["text"] for item in restored_t1] == ["answer 1"]
        assert (restored_t1, restored_order_t1) == _uncached_turn_projection(events, "turn-1")
        for turn_id in ("turn-2", "turn-3"):
            assert restored.for_turn("freeze-session", turn_id) == _uncached_turn_projection(events, turn_id)
    else:
        # turn-1's active slice was cut down to the user message: the cached
        # assistant item must not leak through, and turn-2 is now inactive.
        cut_items, cut_order = after_branch.for_turn("freeze-session", "turn-1")
        assert cut_items == [] and cut_order == {}
        assert after_branch.for_turn("freeze-session", "turn-2") == ([], {})
        assert old_t1 != ([], {})


def test_inactive_turn_does_not_consult_turn_item_cache(monkeypatch):
    events = _base_branch_events()
    _install_event_loader(monkeypatch, events)
    projection._clear_turn_item_cache()
    warm = projection._SessionJournalProjection("freeze-session", entry_signature=("journal", 0, 0, 0))
    assert warm.for_turn("freeze-session", "turn-2")[0]

    events.append(
        _journal_event(
            7,
            EVENT_BRANCH_REBASE,
            turn_id="turn-3",
            payload={"operation": "edit", "fromEventId": "evt-1", "branchId": "branch-cut"},
        )
    )
    events.append(
        _journal_event(
            8,
            EVENT_ASSISTANT_ITEM_COMMITTED,
            turn_id="turn-1",
            payload={"kind": "assistant_message", "itemId": "a1-only", "text": "only turn 1"},
        )
    )
    lookups: list[object] = []
    original_get = projection._turn_item_cache_get

    def counting_get(key):
        lookups.append(key)
        return original_get(key)

    monkeypatch.setattr(projection, "_turn_item_cache_get", counting_get)
    after = projection._SessionJournalProjection("freeze-session", entry_signature=("journal", 0, 0, 0))
    assert after.for_turn("freeze-session", "turn-2") == ([], {})
    assert lookups == [], "inactive turns must bypass old cache entries"


# ---------------------------------------------------------------------------
# Extra caches: journal-bridge, journal-prefix, disk ledger, visible messages
# ---------------------------------------------------------------------------


def _append_bridge_session(root, session_id: str, content: str) -> None:
    append_conversation_event(root, session_id, "turn-1", EVENT_TURN_STARTED, status="running", payload={})
    append_conversation_event(root, session_id, "turn-1", EVENT_USER_MESSAGE, status="ok", payload={"content": content})


def test_journal_bridge_events_cache_byte_budget_and_oversized_skip(tmp_path, monkeypatch):
    root = tmp_path
    sessions = ("bridge-a", "bridge-b", "bridge-c")
    for session_id in sessions:
        _append_bridge_session(root, session_id, f"{session_id}-" + "x" * 400)
    signature = journal_bridge.session_conversation_events_signature(sessions[0], project_root=root)
    weight = estimate_event_file_bytes(signature[3])
    monkeypatch.setattr(
        journal_bridge,
        "_SESSION_CONVERSATION_EVENTS_CACHE_MAX_BYTES",
        weight * 2 + 64,
    )

    monkeypatch.setattr(journal_bridge, "_perf_counter", _fake_clock())

    def load(session_id: str):
        return journal_bridge.load_session_conversation_events_cached(session_id, project_root=root)

    assert len(load("bridge-a")) == 2
    assert len(load("bridge-b")) == 2
    assert len(load("bridge-a")) == 2  # cache hit refreshes recency
    assert len(load("bridge-c")) == 2

    cache = journal_bridge._SESSION_CONVERSATION_EVENTS_CACHE
    resolved_root = root.resolve()
    key_a = journal_bridge._cache_key(resolved_root, "bridge-a")
    key_b = journal_bridge._cache_key(resolved_root, "bridge-b")
    key_c = journal_bridge._cache_key(resolved_root, "bridge-c")
    assert key_a in cache and key_c in cache
    assert key_b not in cache

    # Oversized session skips the cache while fitting entries survive.
    big_session = "bridge-big"
    _append_bridge_session(root, big_session, "x" * 5000)
    big_events = load(big_session)
    assert len(big_events) == 2
    big_key = journal_bridge._cache_key(resolved_root, big_session)
    assert big_key not in cache
    assert key_a in cache and key_c in cache

    # Signature invalidation still forces a fresh read after an append.
    append_conversation_event(root, "bridge-a", "turn-1", EVENT_TURN_COMPLETED, status="completed", payload={})
    assert len(load("bridge-a")) == 3


def test_turn_journal_prefix_cache_byte_budget_lru_and_oversized_skip(tmp_path, monkeypatch):
    for suffix in ("a", "b", "c"):
        turn_journal.append_turn_event(
            tmp_path,
            f"prefix-{suffix}",
            "turn-1",
            EVENT_USER_MESSAGE,
            payload={"content": "x" * 400},
        )
    path_a = turn_journal_path(tmp_path, "prefix-a")
    path_b = turn_journal_path(tmp_path, "prefix-b")
    path_c = turn_journal_path(tmp_path, "prefix-c")
    monkeypatch.setattr(
        turn_journal,
        "time",
        _clock_time(monotonic=_fake_clock()),
    )

    assert len(load_turn_events(tmp_path, "prefix-a")) == 1
    cached_a = turn_journal._TURN_EVENTS_PREFIX_CACHE[str(path_a)]
    weight = estimate_event_file_bytes(cached_a["size"])
    assert cached_a["weight"] == weight
    monkeypatch.setattr(
        turn_journal,
        "_TURN_EVENTS_PREFIX_CACHE_MAX_BYTES",
        weight * 2 + 64,
    )

    assert len(load_turn_events(tmp_path, "prefix-b")) == 1
    assert len(load_turn_events(tmp_path, "prefix-a")) == 1  # hit refreshes LRU
    assert len(load_turn_events(tmp_path, "prefix-c")) == 1

    cache = turn_journal._TURN_EVENTS_PREFIX_CACHE
    assert str(path_a) in cache and str(path_c) in cache
    assert str(path_b) not in cache

    big_session = "prefix-big"
    turn_journal.append_turn_event(
        tmp_path,
        big_session,
        "turn-1",
        EVENT_USER_MESSAGE,
        payload={"content": "y" * 5000},
    )
    assert len(load_turn_events(tmp_path, big_session)) == 1
    assert str(turn_journal_path(tmp_path, big_session)) not in cache
    assert str(path_a) in cache and str(path_c) in cache


def test_conversation_ledger_disk_cache_byte_budget_lru_and_invalidation(tmp_path, monkeypatch):
    for suffix in ("a", "b", "c"):
        append_conversation_event(
            tmp_path,
            f"disk-{suffix}",
            "turn-1",
            EVENT_USER_MESSAGE,
            status="recorded",
            payload={"content": "x" * 400},
        )
    signature = conversation_ledger_module._conversation_events_disk_signature(
        turn_journal_path(tmp_path, "disk-a")
    )
    weight = estimate_event_file_bytes(signature[1])
    monkeypatch.setattr(
        conversation_ledger_module,
        "_CONVERSATION_EVENTS_DISK_CACHE_MAX_BYTES",
        weight * 2 + 64,
    )
    monkeypatch.setattr(
        conversation_ledger_module,
        "time",
        _clock_time(monotonic=_fake_clock()),
    )

    assert len(load_conversation_events_cached(tmp_path, "disk-a")) == 1
    assert len(load_conversation_events_cached(tmp_path, "disk-b")) == 1
    assert len(load_conversation_events_cached(tmp_path, "disk-a")) == 1  # hit refreshes LRU
    assert len(load_conversation_events_cached(tmp_path, "disk-c")) == 1

    cache = conversation_ledger_module._CONVERSATION_EVENTS_DISK_CACHE
    key_a = (str(tmp_path), "disk-a")
    key_b = (str(tmp_path), "disk-b")
    key_c = (str(tmp_path), "disk-c")
    assert key_a in cache and key_c in cache
    assert key_b not in cache

    big_session = "disk-big"
    append_conversation_event(
        tmp_path,
        big_session,
        "turn-1",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={"content": "y" * 5000},
    )
    assert len(load_conversation_events_cached(tmp_path, big_session)) == 1
    assert (str(tmp_path), big_session) not in cache
    assert key_a in cache and key_c in cache

    # Append invalidation still loads the new event from disk.
    append_conversation_event(
        tmp_path,
        "disk-a",
        "turn-1",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={"content": "appended"},
    )
    assert len(load_conversation_events_cached(tmp_path, "disk-a")) == 2

    # Rewrite invalidation drops the cached tuple and reloads the trimmed log.
    rewritten = load_conversation_events_cached(tmp_path, "disk-a")[:1]
    conversation_ledger_module.rewrite_conversation_events(tmp_path, "disk-a", rewritten)
    assert key_a not in cache
    assert len(load_conversation_events_cached(tmp_path, "disk-a")) == 1


def test_visible_messages_cache_byte_budget_lru_and_oversized_skip(tmp_path, monkeypatch):
    class _Event:
        def __init__(self, event_id: str) -> None:
            self.event_id = event_id
            self.event_type = ""
            self.payload: dict = {}

    events = [_Event("event-1")]
    state = {"messages": [{"role": "user", "content": "a" * 400}], "normalize_calls": 0}

    def normalize(_session_id, items, **kwargs):
        state["normalize_calls"] += 1
        return [dict(item) for item in items]

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "get_web_language", lambda: "zh")
    monkeypatch.setattr(session_service, "_load_session_conversation_events_cached", lambda _sid: list(events))
    monkeypatch.setattr(
        session_service,
        "visible_messages_with_branch_info",
        lambda _events: ([dict(message) for message in state["messages"]], "leaf", "branch"),
    )
    monkeypatch.setattr(session_service, "_normalize_messages", normalize)
    signals_format._reset_session_ledger_visible_messages_cache()
    monkeypatch.setattr(
        signals_format,
        "time",
        _clock_time(monotonic=_fake_clock()),
    )

    first = signals_format._session_ledger_visible_messages("visible-a")
    assert first == [{"role": "user", "content": "a" * 400}]
    assert state["normalize_calls"] == 1
    entries = list(signals_format._SESSION_LEDGER_VISIBLE_MESSAGES_CACHE.values())
    assert len(entries) == 1
    weight = signals_format._session_ledger_visible_messages_entry_weight(entries[0])
    monkeypatch.setattr(
        signals_format,
        "_SESSION_LEDGER_VISIBLE_MESSAGES_CACHE_MAX_BYTES",
        weight * 2 + 64,
    )

    signals_format._session_ledger_visible_messages("visible-b")
    signals_format._session_ledger_visible_messages("visible-a")  # hit refreshes LRU
    signals_format._session_ledger_visible_messages("visible-c")

    cache = signals_format._SESSION_LEDGER_VISIBLE_MESSAGES_CACHE
    probe = tuple(v for key, v in cache.items())
    assert len(probe) == 2
    sessions_stored = {key[1] for key in cache}
    assert sessions_stored == {"visible-a", "visible-c"}

    # Oversized normalized payload skips the cache without evicting fitting rows.
    state["messages"] = [{"role": "user", "content": "z" * 4000}]
    normalized_calls_before = state["normalize_calls"]
    big = signals_format._session_ledger_visible_messages("visible-big")
    assert big == [{"role": "user", "content": "z" * 4000}]
    assert state["normalize_calls"] == normalized_calls_before + 1
    assert {key[1] for key in cache} == {"visible-a", "visible-c"}
    assert first is not signals_format._session_ledger_visible_messages("visible-a")
