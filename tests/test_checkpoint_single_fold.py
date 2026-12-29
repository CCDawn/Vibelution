# -*- coding: utf-8 -*-
"""Equivalence contracts for single-projection checkpoint matching.

``append_context_compression_checkpoint`` now projects the coverable events
once and reuses indexed views for the source/retained/summarized exact-boundary
passes.  These tests pin the new matcher to the previous full-scan algorithm so
duplicate messages, ambiguous retained windows, rewritten payloads, current-turn
boundaries and replacement retirement stay byte-for-byte identical.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from core.chat import context_compression_ledger as ledger
from core.chat.conversation_ledger import (
    EVENT_ASSISTANT_MESSAGE,
    EVENT_TOOL_CALL_STARTED,
    EVENT_TOOL_RESULT,
    EVENT_USER_MESSAGE,
    append_conversation_event,
    load_conversation_events,
)
from core.chat.context_compression_ledger import (
    _candidate_has_checkpoint_identity,
    _completed_tool_lifecycle_ids,
    _is_coverable_by_checkpoint,
    _projects_to_summary_input,
    _summarized_checkpoint_events,
    append_context_compression_checkpoint,
)
from core.chat.turn_journal import (
    EVENT_COMPACTION_CHECKPOINT,
    TurnJournalEvent,
    model_messages_from_events,
)


def _legacy_summarized_checkpoint_events(
    events,
    summarized_messages,
    *,
    exact_boundary: bool = False,
    protect_ambiguous: bool = False,
):
    """Frozen copy of the pre-optimization full-scan matcher."""

    candidates = list(summarized_messages or [])
    event_list = [event for event in list(events or []) if isinstance(event, TurnJournalEvent)]
    if not candidates or not event_list:
        return []
    try:
        projected = model_messages_from_events(event_list)
    except Exception:
        return []
    event_by_id = {
        str(event.event_id or "").strip(): event
        for event in event_list
        if str(event.event_id or "").strip()
    }
    unconsumed = list(range(len(candidates)))
    matched_ids: set[str] = set()
    if exact_boundary:
        proven_positions: list[int] = []
        for position in unconsumed:
            candidate = candidates[position]
            if _candidate_has_checkpoint_identity(candidate):
                proven_positions.append(position)
                continue
            possible_ids = {
                str(message.get("metadata", {}).get("eventId") or "")
                for message in projected
                if isinstance(message, Mapping)
                and _projects_to_summary_input(message, candidate, exact_content=True)
            } - {""}
            if len(possible_ids) == 1:
                proven_positions.append(position)
            elif protect_ambiguous:
                matched_ids.update(possible_ids)
        unconsumed = proven_positions
    for message in projected:
        if not isinstance(message, Mapping):
            continue
        metadata = message.get("metadata")
        event_id = (
            str(metadata.get("eventId") or "").strip() if isinstance(metadata, Mapping) else ""
        )
        if not event_id or event_id not in event_by_id:
            continue
        for position in list(unconsumed):
            if _projects_to_summary_input(message, candidates[position], exact_content=exact_boundary):
                unconsumed.remove(position)
                matched_ids.add(event_id)
                break
    matched_ids = _completed_tool_lifecycle_ids(event_list, matched_ids)
    return [event for event in event_list if str(event.event_id or "").strip() in matched_ids]


def _legacy_replacement_payload_ids(
    events,
    *,
    source_messages,
    retained_messages,
    summarized_messages,
):
    coverable = list(events)
    source_events = _legacy_summarized_checkpoint_events(
        coverable, source_messages, exact_boundary=True,
    )
    source_ids = {event.event_id for event in source_events}
    retained_ids = {
        event.event_id
        for event in _legacy_summarized_checkpoint_events(
            coverable, retained_messages, exact_boundary=True, protect_ambiguous=True,
        )
    }
    covered_events = [
        event for event in _legacy_summarized_checkpoint_events(
            coverable, summarized_messages or [], exact_boundary=True,
        )
        if event.event_id in source_ids and event.event_id not in retained_ids
    ]
    covered_ids = {event.event_id for event in covered_events}
    retired_events = [
        event for event in source_events
        if event.event_id not in covered_ids and event.event_id not in retained_ids
    ]
    if not retired_events:
        retained_sequences = [
            sequence
            for sequence in (
                int(getattr(event, "sequence", 0) or 0)
                for event in coverable
                if event.event_id in retained_ids
            )
            if sequence > 0
        ]
        if retained_sequences:
            retained_boundary = min(retained_sequences)
            retired_events = [
                event
                for event in coverable
                if event.event_id not in covered_ids
                and event.event_id not in retained_ids
                and 0 < int(getattr(event, "sequence", 0) or 0) < retained_boundary
            ]
    return (
        [event.event_id for event in covered_events],
        [event.event_id for event in retired_events],
    )


def _append(root, session_id, turn, kind, content):
    return append_conversation_event(
        root,
        session_id,
        turn,
        kind,
        status="completed",
        payload={"content": content},
    )


def _append_tool_lifecycle(root, session_id, turn, call_id, result_text):
    started = append_conversation_event(
        root,
        session_id,
        turn,
        EVENT_TOOL_CALL_STARTED,
        status="running",
        tool_call_id=call_id,
        payload={
            "toolCall": {
                "id": call_id,
                "name": "read_file_tool",
                "arguments": {"path": "fixture.txt"},
                "status": "running",
                "result": {},
                "error": {},
            }
        },
    )
    result = append_conversation_event(
        root,
        session_id,
        turn,
        EVENT_TOOL_RESULT,
        status="done",
        tool_call_id=call_id,
        payload={
            "toolCall": {
                "id": call_id,
                "name": "read_file_tool",
                "arguments": {"path": "fixture.txt"},
                "status": "done",
                "result": result_text,
            }
        },
    )
    return [started, result]


def _build_rich_session(root, session_id):
    old_u1 = _append(root, session_id, "old-1", EVENT_USER_MESSAGE, "SAME REQUEST")
    old_a1 = _append(root, session_id, "old-1", EVENT_ASSISTANT_MESSAGE, "OLD ANSWER")
    tool_events = _append_tool_lifecycle(
        root, session_id, "old-2", "call-old", "OLD TOOL RESULT " + "z" * 200,
    )
    old_a2 = _append(root, session_id, "old-2", EVENT_ASSISTANT_MESSAGE, "SHORT")
    old_u2 = _append(root, session_id, "old-3", EVENT_USER_MESSAGE, "SAME REQUEST")
    old_u3 = _append(root, session_id, "old-3", EVENT_USER_MESSAGE, "SHORT WITH MORE CONTEXT")
    old_checkpoint = append_conversation_event(
        root,
        session_id,
        "old-4",
        EVENT_COMPACTION_CHECKPOINT,
        status="checkpointed",
        payload={"summary": "PREVIOUS SUMMARY", "coveredEventIds": []},
    )
    current_u = _append(root, session_id, "current", EVENT_USER_MESSAGE, "CURRENT REQUEST")
    current_a = _append(root, session_id, "current", EVENT_ASSISTANT_MESSAGE, "CURRENT ANSWER")
    current_tool = _append_tool_lifecycle(
        root, session_id, "current", "call-current", "CURRENT TOOL RESULT",
    )
    return {
        "old_u1": old_u1,
        "old_a1": old_a1,
        "tool_events": tool_events,
        "old_a2": old_a2,
        "old_u2": old_u2,
        "old_u3": old_u3,
        "old_checkpoint": old_checkpoint,
        "current_u": current_u,
        "current_a": current_a,
        "current_tool": current_tool,
    }


def _assert_same_matches(events, candidates, *, exact_boundary, protect_ambiguous=False):
    legacy = _legacy_summarized_checkpoint_events(
        events,
        candidates,
        exact_boundary=exact_boundary,
        protect_ambiguous=protect_ambiguous,
    )
    actual = _summarized_checkpoint_events(
        events,
        candidates,
        exact_boundary=exact_boundary,
        protect_ambiguous=protect_ambiguous,
    )
    assert [event.event_id for event in actual] == [event.event_id for event in legacy]


@pytest.mark.parametrize("protect_ambiguous", [False, True])
@pytest.mark.parametrize("exact_boundary", [True, False])
def test_indexed_matcher_matches_legacy_full_scan(tmp_path, exact_boundary, protect_ambiguous):
    session_id = "checkpoint-equivalence-matrix"
    ids = _build_rich_session(tmp_path, session_id)
    events = load_conversation_events(tmp_path, session_id)
    projected = model_messages_from_events(events)
    projected_dicts = [dict(message) for message in projected]
    identityless = [
        {"role": message.get("role"), "content": message.get("content")}
        if message.get("role") in {"user", "assistant"}
        else {
            "role": message.get("role"),
            "content": message.get("content"),
            "tool_call_id": message.get("tool_call_id", ""),
        }
        for message in projected
    ]
    scenarios = [
        projected_dicts,
        projected_dicts[:3],
        projected_dicts[-3:],
        identityless,
        identityless[-4:],
        [{"role": "user", "content": "SAME REQUEST"}],
        [{"role": "user", "content": "SAME REQUEST"}, {"role": "user", "content": "CURRENT REQUEST"}],
        [HumanMessage(content="SAME REQUEST [rewritten]"), AIMessage(content="OLD ANSWER [redacted]")],
        [HumanMessage(content="SHORT"), HumanMessage(content="SHORT WITH MORE CONTEXT")],
        [
            {"role": "user", "content": "SAME REQUEST"},
            {"role": "system", "content": "PREVIOUS SUMMARY"},
            SystemMessage(content="历史摘要:\nPREVIOUS SUMMARY"),
        ],
        [
            {"role": "assistant", "content": "OLD ANSWER", "metadata": {"eventId": ids["old_a1"].event_id}},
            {"role": "assistant", "content": "something else", "metadata": {"eventId": ids["old_a1"].event_id}},
        ],
        [
            ToolMessage(content="different content", tool_call_id="call-old"),
            ToolMessage(content="different content", tool_call_id="call-missing"),
        ],
        [{"role": "tool", "content": "OLD TOOL RESULT " + "z" * 200, "tool_call_id": "call-old"}],
        [
            SystemMessage(
                content="arbitrary override",
                additional_kwargs={
                    "vibelution_compaction_checkpoint": {
                        "kind": EVENT_COMPACTION_CHECKPOINT,
                        "eventId": ids["old_checkpoint"].event_id,
                        "turnId": ids["old_checkpoint"].turn_id,
                    }
                },
            )
        ],
        [
            {"role": "system", "content": "PREVIOUS SUMMARY"},
            SystemMessage(content="历史摘要:\nPREVIOUS SUMMARY"),
        ],
        [{"role": "user", "content": ["multimodal", "content"]}],
        [HumanMessage(content="CURRENT REQUEST")],
    ]
    for candidates in scenarios:
        _assert_same_matches(
            events,
            candidates,
            exact_boundary=exact_boundary,
            protect_ambiguous=protect_ambiguous,
        )


@pytest.mark.parametrize("case", [
    "identity-source-retained",
    "identityless-duplicates",
    "rewritten-summary-fallback",
    "short-substring-boundary",
    "tool-lifecycle-identity",
    "system-notice",
])
def test_replacement_checkpoint_boundary_matches_legacy(tmp_path, case):
    session_id = f"checkpoint-replacement-{case}"
    ids = _build_rich_session(tmp_path, session_id)
    events = load_conversation_events(tmp_path, session_id)
    projected = model_messages_from_events(events)
    projected_dicts = [dict(message) for message in projected]
    identityless = [
        {"role": message.get("role"), "content": message.get("content")}
        if message.get("role") in {"user", "assistant"}
        else {
            "role": message.get("role"),
            "content": message.get("content"),
            "tool_call_id": message.get("tool_call_id", ""),
        }
        for message in projected
    ]
    if case == "identity-source-retained":
        source = projected_dicts
        retained = projected_dicts[-3:]
        summarized = projected_dicts[:-3]
    elif case == "identityless-duplicates":
        source = identityless
        retained = [{"role": "user", "content": "SAME REQUEST"}]
        summarized = identityless[:-3]
    elif case == "rewritten-summary-fallback":
        source = identityless
        retained = [{"role": "user", "content": "CURRENT REQUEST"}]
        summarized = [
            HumanMessage(content="SAME REQUEST [rewritten by compression]"),
            HumanMessage(content="OLD TOOL RESULT [truncated]"),
        ]
    elif case == "short-substring-boundary":
        source = [
            {"role": "user", "content": "SAME REQUEST"},
            {"role": "user", "content": "SHORT"},
            {"role": "user", "content": "SHORT WITH MORE CONTEXT"},
        ]
        retained = [
            {"role": "user", "content": "SAME REQUEST"},
            {"role": "user", "content": "SHORT WITH MORE CONTEXT"},
        ]
        summarized = [{"role": "user", "content": "SHORT"}]
    elif case == "tool-lifecycle-identity":
        source = projected_dicts
        retained = [
            ToolMessage(content="CURRENT TOOL RESULT", tool_call_id="call-current"),
            {"role": "user", "content": "CURRENT REQUEST"},
        ]
        summarized = [
            ToolMessage(content="OLD TOOL RESULT " + "z" * 200, tool_call_id="call-old"),
            {"role": "user", "content": "SAME REQUEST"},
        ]
    else:
        source = projected_dicts
        retained = [{"role": "user", "content": "CURRENT REQUEST"}]
        summarized = [
            SystemMessage(content="历史摘要:\nPREVIOUS SUMMARY"),
            {"role": "system", "content": "PREVIOUS SUMMARY"},
        ]
    expected_covered, expected_retired = _legacy_replacement_payload_ids(
        events,
        source_messages=source,
        retained_messages=retained,
        summarized_messages=summarized,
    )
    checkpoint = append_context_compression_checkpoint(
        tmp_path,
        session_id,
        turn_id="compression",
        current_turn_id="current",
        summary="Replacement summary.",
        level="emergency",
        reason="token_budget",
        before_tokens=10000,
        after_tokens=2000,
        summarized_messages=summarized,
        source_messages=source,
        retained_messages=retained,
    )
    assert checkpoint is not None
    assert checkpoint.payload["coveredEventIds"] == expected_covered
    assert checkpoint.payload["retiredEventIds"] == expected_retired


def test_replacement_checkpoint_keeps_explicit_retained_current_window(tmp_path):
    session_id = "checkpoint-current-window"
    ids = _build_rich_session(tmp_path, session_id)
    events = load_conversation_events(tmp_path, session_id)
    projected = model_messages_from_events(events)
    source = [dict(message) for message in projected]
    retained = [
        message for message in source
        if message.get("metadata", {}).get("eventId") in {
            ids["current_u"].event_id,
            ids["current_a"].event_id,
            ids["current_tool"][-1].event_id,
        }
    ]
    summarized = [
        message for message in source
        if message.get("metadata", {}).get("eventId") not in {
            ids["current_u"].event_id,
            ids["current_a"].event_id,
            ids["current_tool"][-1].event_id,
        }
    ]
    expected_covered, expected_retired = _legacy_replacement_payload_ids(
        events,
        source_messages=source,
        retained_messages=retained,
        summarized_messages=summarized,
    )
    checkpoint = append_context_compression_checkpoint(
        tmp_path,
        session_id,
        turn_id="current",
        current_turn_id="current",
        summary="Current retained window kept.",
        level="emergency",
        reason="token_budget",
        before_tokens=10000,
        after_tokens=2000,
        summarized_messages=summarized,
        source_messages=source,
        retained_messages=retained,
    )
    assert checkpoint is not None
    assert checkpoint.payload["coveredEventIds"] == expected_covered
    assert checkpoint.payload["retiredEventIds"] == expected_retired
    protected = {
        ids["current_u"].event_id,
        ids["current_a"].event_id,
        ids["current_tool"][-1].event_id,
    }
    assert protected.isdisjoint(checkpoint.payload["coveredEventIds"])
    assert protected.isdisjoint(checkpoint.payload["retiredEventIds"])


def test_non_replacement_checkpoint_boundary_matches_legacy_and_respects_current_turn(tmp_path):
    session_id = "checkpoint-non-replacement"
    ids = _build_rich_session(tmp_path, session_id)
    events = load_conversation_events(tmp_path, session_id)
    coverable = [
        event
        for event in events
        if _is_coverable_by_checkpoint(event, current_turn_id="current")
    ]
    projected = model_messages_from_events(coverable)
    summarized = [
        {"role": message.get("role"), "content": message.get("content")}
        for message in projected
        if message.get("role") in {"user", "assistant"}
        and "CURRENT" not in str(message.get("content") or "")
    ]
    legacy = _legacy_summarized_checkpoint_events(
        coverable, summarized, exact_boundary=False,
    )
    checkpoint = append_context_compression_checkpoint(
        tmp_path,
        session_id,
        turn_id="current",
        current_turn_id="current",
        summary="Non-replacement summary.",
        level="standard",
        reason="context_pressure",
        before_tokens=9000,
        after_tokens=3000,
        summarized_messages=summarized,
    )
    assert checkpoint is not None
    assert checkpoint.payload["coveredEventIds"] == [event.event_id for event in legacy]
    assert ids["current_u"].event_id not in checkpoint.payload["coveredEventIds"]
    assert ids["current_a"].event_id not in checkpoint.payload["coveredEventIds"]
    assert ids["current_tool"][-1].event_id not in checkpoint.payload["coveredEventIds"]


def test_multiple_checkpoints_match_legacy(tmp_path):
    session_id = "checkpoint-multiple"
    ids = _build_rich_session(tmp_path, session_id)
    first = append_context_compression_checkpoint(
        tmp_path,
        session_id,
        turn_id="first",
        current_turn_id="first",
        summary="FIRST SUMMARY",
        level="standard",
        reason="context_pressure",
        before_tokens=9000,
        after_tokens=3000,
    )
    assert first is not None
    events = load_conversation_events(tmp_path, session_id)
    projected = model_messages_from_events(events)
    source = [
        {"role": message.get("role"), "content": message.get("content")}
        if message.get("role") in {"user", "assistant"}
        else {
            "role": message.get("role"),
            "content": message.get("content"),
            "tool_call_id": message.get("tool_call_id", ""),
        }
        for message in projected
    ]
    retained = [SystemMessage(content="历史摘要:\nSECOND SUMMARY")]
    summarized = [*source, SystemMessage(content="历史摘要:\nFIRST SUMMARY")]
    expected_covered, expected_retired = _legacy_replacement_payload_ids(
        events,
        source_messages=source,
        retained_messages=retained,
        summarized_messages=summarized,
    )
    second = append_context_compression_checkpoint(
        tmp_path,
        session_id,
        turn_id="second",
        current_turn_id="second",
        summary="SECOND SUMMARY",
        level="standard",
        reason="context_pressure",
        before_tokens=8000,
        after_tokens=2000,
        summarized_messages=summarized,
        source_messages=source,
        retained_messages=retained,
    )
    assert second is not None
    assert second.payload["coveredEventIds"] == expected_covered
    assert second.payload["retiredEventIds"] == expected_retired
    assert first.event_id in second.payload["coveredEventIds"]
    assert first.event_id not in second.payload["retiredEventIds"]


def test_checkpoint_projects_events_once_per_write(tmp_path, monkeypatch):
    session_id = "checkpoint-single-projection"
    _build_rich_session(tmp_path, session_id)
    events = load_conversation_events(tmp_path, session_id)
    projected = model_messages_from_events(events)
    source = [dict(message) for message in projected]
    retained = source[-2:]
    summarized = source[:-2]
    calls = {"count": 0}
    original = ledger.model_messages_from_events

    def counting(events_arg):
        calls["count"] += 1
        return original(events_arg)

    monkeypatch.setattr(ledger, "model_messages_from_events", counting)
    checkpoint = append_context_compression_checkpoint(
        tmp_path,
        session_id,
        turn_id="compression",
        current_turn_id="current",
        summary="Single projection summary.",
        level="emergency",
        reason="token_budget",
        before_tokens=10000,
        after_tokens=2000,
        summarized_messages=summarized,
        source_messages=source,
        retained_messages=retained,
    )
    assert checkpoint is not None
    assert calls["count"] == 1
    assert checkpoint.payload["coveredEventIds"]


@pytest.mark.parametrize("change", ["none", "append", "rewrite", "session"])
def test_prefetched_projection_requires_the_exact_live_journal(tmp_path, monkeypatch, change):
    from dataclasses import replace
    from core.chat.turn_journal import rewrite_turn_events

    session = "before-summary"
    _build_rich_session(tmp_path, session)
    prepared = ledger.prepare_checkpoint_projection(tmp_path, session)
    assert prepared is not None
    if change == "append":
        _append(tmp_path, session, "current", EVENT_USER_MESSAGE, "New guidance")
    elif change == "rewrite":
        events = load_conversation_events(tmp_path, session)
        events[0] = replace(events[0], payload={"content": "edited request"})
        rewrite_turn_events(tmp_path, session, events)
    elif change == "session":
        session = "different-session"
        _build_rich_session(tmp_path, session)

    live = load_conversation_events(tmp_path, session)
    source = model_messages_from_events(live)
    # Which messages survive is decided only after the model responds.
    retained, summarized = source[-3:], source[:-3]
    expected = _legacy_replacement_payload_ids(
        live, source_messages=source, retained_messages=retained, summarized_messages=summarized,
    )
    calls = []
    original = ledger.model_messages_from_events

    def replay(events):
        calls.append(len(events))
        return original(events)

    monkeypatch.setattr(ledger, "model_messages_from_events", replay)
    checkpoint = append_context_compression_checkpoint(
        tmp_path, session, turn_id="current", summary="After model response",
        level="deep", reason="token_budget", before_tokens=9000, after_tokens=1000,
        source_messages=source, retained_messages=retained, summarized_messages=summarized,
        prepared_projection=prepared,
    )
    assert calls == ([] if change == "none" else [len(live)])
    assert (checkpoint.payload["coveredEventIds"], checkpoint.payload["retiredEventIds"]) == expected


def test_projection_failure_is_shared_and_safe(tmp_path, monkeypatch):
    session_id = "checkpoint-projection-failure"
    _build_rich_session(tmp_path, session_id)
    events = load_conversation_events(tmp_path, session_id)
    projected = model_messages_from_events(events)
    source = [dict(message) for message in projected]
    calls = {"count": 0}

    def failing(events_arg):
        calls["count"] += 1
        raise RuntimeError("projection unavailable")

    monkeypatch.setattr(ledger, "model_messages_from_events", failing)
    checkpoint = append_context_compression_checkpoint(
        tmp_path,
        session_id,
        turn_id="compression",
        current_turn_id="compression",
        summary="Projection failure summary.",
        level="emergency",
        reason="token_budget",
        before_tokens=10000,
        after_tokens=2000,
        summarized_messages=source[:-2],
        source_messages=source,
        retained_messages=source[-2:],
    )
    assert checkpoint is not None
    assert calls["count"] == 1
    assert checkpoint.payload["coveredEventIds"] == []
    assert checkpoint.payload["retiredEventIds"] == []
