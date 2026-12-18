"""Live reasoning turn items carry a bounded tail instead of the sealed summary."""

from __future__ import annotations

import pytest

from core.chat.chat_task_types import trim_lines
from core.web.services import session_service
from core.web.services.session import projection
from core.web.services.session.stream_projection_delta import (
    TurnDeltaProjector,
    reset_turn_delta_projectors_for_tests,
)
from core.web.services.session.stream_transport_delta import SessionStreamItemDelta

MAX_TAIL = 1200


@pytest.fixture(autouse=True)
def _reset_projectors():
    reset_turn_delta_projectors_for_tests()
    yield
    reset_turn_delta_projectors_for_tests()


def _thought_source(full: str, *, sequence: int = 1, revision: int = 1) -> dict:
    return {
        "_operationId": f"thought-{sequence}",
        "kind": "thought",
        "status": "running",
        "sequence": sequence,
        "revision": revision,
        "summary": trim_lines(full, max_lines=2),
        "resultPreview": full,
    }


def _thought_cell(full: str, *, sequence: int = 1, revision: int = 1) -> dict:
    cell, _lifecycle, _events = session_service._codex_transcript_cell_from_operation_source(
        "message-live-reasoning",
        _thought_source(full, sequence=sequence, revision=revision),
        sequence - 1,
    )
    assert cell is not None
    return cell


def _canonical_reasoning(full: str, *, sequence: int = 1, revision: int = 1) -> dict:
    cell = _thought_cell(full, sequence=sequence, revision=revision)
    item = session_service._session_turn_item_from_codex_cell(
        session_id="session-live-reasoning",
        turn_id="turn-live-reasoning",
        message_id="message-live-reasoning",
        cell=cell,
        index=sequence,
        source="assistant_delta",
    )
    assert item is not None
    canonical = session_service._canonicalize_session_turn_items_for_protocol(
        [item],
        session_id="session-live-reasoning",
        turn_id="turn-live-reasoning",
    )
    assert len(canonical) == 1
    return canonical[0]


def _long_live_thought() -> str:
    lines = [
        f"第{index:03d}行：" + "推理内容" * 25
        for index in range(1, 601)
    ]
    lines.append("最新一行：最终推理结论已经形成。")
    full = "\n".join(lines)
    assert len(full) > 60000
    return full


def _live_thought_full(extra: str) -> str:
    body = "推理" * 52
    lines = [
        f"第{i:02d}行：核对实时投影链路与增量帧边界。" + body
        for i in range(1, 11)
    ]
    lines.append(extra)
    return "\n".join(lines)


def test_live_reasoning_turn_item_carries_bounded_tail_and_truncation_marker():
    lines = [
        f"第{index:02d}行：核对日志、投影链路和增量边界，记录当前推理证据与待验证结论。"
        + "补充" * 12
        for index in range(1, 91)
    ]
    full = "\n".join([*lines, "最新一行：准备向用户汇报最终结论。"])
    assert len(full) > 5000
    summary = trim_lines(full, max_lines=2)

    cell = _thought_cell(full, revision=6)
    assert cell["kind"] == "reasoning_summary"
    assert cell["title"] == "Reasoning"
    assert cell["summary"] == summary
    assert cell["text"] == full[-MAX_TAIL:].strip()
    assert len(cell["text"]) <= MAX_TAIL
    assert cell["contentTruncated"] is True
    assert cell["contentLength"] == len(full)

    item = _canonical_reasoning(full, revision=6)
    assert item["type"] == "reasoning"
    assert item["summary"] == summary
    assert item["text"] == full[-MAX_TAIL:].strip()
    assert item["text"].endswith("最新一行：准备向用户汇报最终结论。")
    assert item["contentTruncated"] is True
    assert item["contentLength"] == len(full)
    metadata = item.get("metadata") or {}
    assert "contentTruncated" not in metadata
    assert "contentLength" not in metadata


def test_live_reasoning_within_tail_limit_keeps_full_text_without_truncation_flags():
    full = "第一行：短推理。\n第二行：继续分析。\n第三行：给出结论。"
    assert len(full) <= MAX_TAIL
    summary = trim_lines(full, max_lines=2)

    cell = _thought_cell(full, revision=2)
    assert cell["summary"] == summary
    assert cell["text"] == full
    assert "contentTruncated" not in cell
    assert "contentLength" not in cell

    item = _canonical_reasoning(full, revision=2)
    assert item["type"] == "reasoning"
    assert item["summary"] == summary
    assert item["text"] == full
    assert "contentTruncated" not in item
    assert "contentLength" not in item


def test_live_reasoning_source_priority_prefers_result_preview_then_content_text_summary():
    full = "开头第一行\n" + "中间" * 700 + "\n结尾最新行"
    assert len(full) > MAX_TAIL
    source = {
        "_operationId": "thought-priority",
        "kind": "thought",
        "status": "running",
        "sequence": 1,
        "revision": 1,
        "summary": "只有摘要",
        "text": "只有 text 字段",
        "content": "只有 content 字段",
        "resultPreview": full,
    }
    cell, _lifecycle, _events = session_service._codex_transcript_cell_from_operation_source(
        "message-priority", source, 0,
    )
    assert cell is not None
    assert cell["text"] == full[-MAX_TAIL:].strip()
    assert cell["contentLength"] == len(full)

    for field, value in (
        ("content", "content 字段正文"),
        ("text", "text 字段正文"),
        ("summary", "summary 字段正文"),
    ):
        fallback = {
            key: source[key]
            for key in ("_operationId", "kind", "status", "sequence", "revision")
        }
        fallback[field] = value
        cell, _lifecycle, _events = session_service._codex_transcript_cell_from_operation_source(
            "message-priority", fallback, 0,
        )
        assert cell is not None
        assert cell["text"] == value
        assert "contentTruncated" not in cell


def test_live_reasoning_tail_moves_with_growth_without_retaining_full_text():
    lines = [
        f"第{index:02d}行：持续核对实时投影与增量边界，记录阶段证据。" + "证据" * 10
        for index in range(1, 36)
    ]
    base = "\n".join(lines)
    assert len(base) > MAX_TAIL
    stages = []
    current = base
    for step in range(1, 4):
        current = (
            current
            + f"\n最新进展{step}：第{step}次增量尾部标记"
            + "补充" * 80
        )
        stages.append(current)

    merged: list[dict] = []
    tails: list[str] = []
    for revision, full in enumerate(stages, start=1):
        cell = _thought_cell(full, revision=revision)
        merged, live = projection._merge_live_reasoning_cells_into_turn_items(
            merged,
            {"cells": [cell]},
            session_id="session-live-growth",
            turn_id="turn-live-growth",
            message_id="message-live-growth",
            source="session_live_overlay",
        )
        assert live is True
        row = next(item for item in merged if item.get("type") == "reasoning")
        marker = f"最新进展{revision}：第{revision}次增量尾部标记" + "补充" * 80
        assert row["text"] == cell["text"]
        assert row["text"] == full[-MAX_TAIL:].strip()
        assert row["text"].endswith(marker)
        assert row["summary"] == trim_lines(full, max_lines=2)
        assert row["contentTruncated"] is True
        assert row["contentLength"] == len(full)
        assert 0 < len(row["text"]) <= MAX_TAIL
        assert len(row["text"]) < len(full)
        tails.append(row["text"])

    assert len(set(tails)) == len(tails)
    assert all(len(tail) <= MAX_TAIL for tail in tails)


def test_live_thought_feedback_event_projects_tail_through_normalized_message():
    lines = [
        f"第{index:02d}行：实时推理继续核对投影与流式链路。" + "推理" * 40
        for index in range(1, 14)
    ]
    full = "\n".join([*lines, "最新一行：准备输出最终答案。"])
    assert MAX_TAIL < len(full) <= 1800
    assert len(full.splitlines()) <= 18
    summary = trim_lines(full, max_lines=2)

    messages = session_service._normalize_messages(
        "session-live-tail-integration",
        [
            {
                "role": "assistant",
                "timestamp": "2026-12-18T00:00:00Z",
                "streaming": True,
                "feedback_events": [
                    {
                        "sequence": 1,
                        "revision": 3,
                        "kind": "thought",
                        "status": "running",
                        "summary": summary,
                        "resultPreview": full,
                    }
                ],
            }
        ],
    )

    reasoning = next(
        item for item in messages[0]["turnItems"] if item.get("type") == "reasoning"
    )
    assert reasoning["summary"] == summary
    assert reasoning["text"] == full[-MAX_TAIL:].strip()
    assert reasoning["text"].endswith("最新一行：准备输出最终答案。")
    assert reasoning["contentTruncated"] is True
    assert reasoning["contentLength"] == len(full)
    assert "contentTruncated" not in (reasoning.get("metadata") or {})
    assert "contentLength" not in (reasoning.get("metadata") or {})


def test_feedback_normalization_keeps_latest_thought_tail_and_original_length():
    full = _long_live_thought()
    summary = trim_lines(full, max_lines=2)
    events = session_service._normalize_message_feedback_events(
        [
            {
                "sequence": 1,
                "revision": 4,
                "kind": "thought",
                "status": "running",
                "summary": summary,
                "resultPreview": full,
            }
        ]
    )
    assert len(events) == 1
    event = events[0]
    assert event["summary"] == summary
    assert event["resultPreview"].endswith("最新一行：最终推理结论已经形成。")
    assert "第001行" not in event["resultPreview"]
    assert len(event["resultPreview"]) <= 1800
    assert len(event["resultPreview"].splitlines()) <= 18
    assert event["resultLength"] == len(full)

    # Live overlay and codex transcript normalize the stored events again.
    again = session_service._normalize_message_feedback_events(events)[0]
    assert again["resultPreview"] == event["resultPreview"]
    assert again["resultLength"] == len(full)
    assert again["summary"] == summary

    cell, _lifecycle, _rollout = session_service._codex_transcript_cell_from_operation_source(
        "message-live-tail-norm",
        {"_operationId": "thought-1", **again},
        0,
    )
    assert cell is not None
    assert cell["kind"] == "reasoning_summary"
    assert cell["summary"] == summary
    assert cell["text"].endswith("最新一行：最终推理结论已经形成。")
    assert "第001行" not in cell["text"]
    assert len(cell["text"]) <= MAX_TAIL
    assert cell["contentTruncated"] is True
    assert cell["contentLength"] == len(full)


def test_single_line_long_thought_keeps_tail_and_explicit_summary():
    full = "开头-" + "中" * 2500 + "-最新结尾"
    assert len(full) > 1800
    summary = "第一行摘要\n第二行摘要\n第三行摘要"
    events = session_service._normalize_message_feedback_events(
        [
            {
                "sequence": 1,
                "kind": "thought",
                "status": "running",
                "summary": summary,
                "resultPreview": full,
            }
        ]
    )
    event = events[0]
    assert event["summary"] == "第一行摘要\n第二行摘要"
    assert event["resultPreview"] == full[-1800:].strip()
    assert event["resultPreview"].endswith("-最新结尾")
    assert "开头-" not in event["resultPreview"]
    assert event["resultLength"] == len(full)


def test_many_line_long_thought_keeps_last_lines_and_summary_contract():
    lines = [f"line-{index:04d}-" + "x" * 20 for index in range(1, 200)]
    full = "\n".join(lines)
    assert len(full.splitlines()) > 18
    events = session_service._normalize_message_feedback_events(
        [
            {
                "sequence": 1,
                "kind": "thought",
                "status": "running",
                "resultPreview": full,
            }
        ]
    )
    event = events[0]
    preview = event["resultPreview"]
    assert len(preview.splitlines()) <= 18
    assert preview.endswith(lines[-1])
    assert "line-0001-" not in preview
    assert event["summary"] == trim_lines(full, max_lines=2)
    assert event["resultLength"] == len(full)


def test_non_thought_feedback_preview_keeps_head_truncation_and_summary_contract():
    tool_full = "\n".join(f"tool line {index}: output" for index in range(1, 40))
    events = session_service._normalize_message_feedback_events(
        [
            {
                "sequence": 1,
                "kind": "tool",
                "status": "done",
                "name": "cli_tool",
                "summary": "first\nsecond\nthird",
                "resultPreview": tool_full,
            }
        ]
    )
    event = events[0]
    assert event["summary"] == "first\nsecond"
    assert event["resultPreview"].startswith("tool line 1:")
    assert "tool line 39" not in event["resultPreview"]
    assert len(event["resultPreview"].splitlines()) == 10
    assert "resultLength" not in event


def test_long_live_thought_reaches_turn_item_with_latest_line_and_original_length():
    full = _long_live_thought()
    summary = trim_lines(full, max_lines=2)
    messages = session_service._normalize_messages(
        "session-live-tail-long",
        [
            {
                "role": "assistant",
                "timestamp": "2026-12-18T00:00:00Z",
                "streaming": True,
                "feedback_events": [
                    {
                        "sequence": 1,
                        "revision": 5,
                        "kind": "thought",
                        "status": "running",
                        "summary": summary,
                        "resultPreview": full,
                    }
                ],
            }
        ],
    )
    reasoning = next(
        item for item in messages[0]["turnItems"] if item.get("type") == "reasoning"
    )
    assert reasoning["summary"] == summary
    assert reasoning["text"].endswith("最新一行：最终推理结论已经形成。")
    assert "第001行" not in reasoning["text"]
    assert len(reasoning["text"]) <= MAX_TAIL
    assert reasoning["contentTruncated"] is True
    assert reasoning["contentLength"] == len(full)
    metadata = reasoning.get("metadata") or {}
    assert "contentTruncated" not in metadata
    assert "contentLength" not in metadata


def test_transport_delta_resends_full_row_when_reasoning_tail_slides():
    base = "开头" + "甲" * 1300
    first = _canonical_reasoning(base + "\n尾部标记A", revision=1)
    second = _canonical_reasoning(base + "\n尾部标记B", revision=2)
    assert first["itemId"] == second["itemId"]
    assert len(first["text"]) <= MAX_TAIL and len(second["text"]) <= MAX_TAIL

    delta = SessionStreamItemDelta()
    first_frame = {
        "type": "assistant_delta",
        "sessionId": "session-live-reasoning",
        "turnId": "turn-live-reasoning",
        "stage": "model_thinking",
        "done": False,
        "turnItems": [first],
    }
    first_compact = delta.compact(dict(first_frame))
    assert first_compact["turnItems"] == [first]

    second_frame = {**first_frame, "turnItems": [second]}
    second_compact = delta.compact(dict(second_frame))
    assert second_compact["turnItems"] == [second]
    assert "turnItemAppends" not in second_compact


def test_live_reasoning_feedback_frames_keep_tail_current_across_growth(monkeypatch):
    monkeypatch.setattr(
        session_service, "_load_session_conversation_events_cached", lambda _session_id: []
    )
    first = _live_thought_full("第一次尾部标记：仍在思考。")
    second = _live_thought_full("第二次尾部标记：接近最终结论。" + "尾部" * 20)
    for full in (first, second):
        assert MAX_TAIL < len(full) <= 1800
        assert len(full.splitlines()) <= 18

    projector = TurnDeltaProjector("session-live-proj", "turn-live-proj")
    tails: list[str] = []
    markers = (
        "第一次尾部标记：仍在思考。",
        "第二次尾部标记：接近最终结论。" + "尾部" * 20,
    )
    for revision, (full, marker) in enumerate(zip((first, second), markers), start=1):
        summary = trim_lines(full, max_lines=2)
        items, witness = projector.frame_items(
            message_id="message-live-proj",
            content="",
            thought=full,
            feedback_events=[
                {
                    "sequence": 1,
                    "revision": revision,
                    "kind": "thought",
                    "status": "running",
                    "summary": summary,
                    "resultPreview": full,
                }
            ],
            tool_calls=[],
            mental_snapshot=None,
            stage="model_thinking",
            done=False,
            ledger_sequence=revision,
        )
        reasoning = next(
            item for item in items if item.get("type") == "reasoning"
        )
        assert reasoning["summary"] == summary
        assert reasoning["text"] == full[-MAX_TAIL:].strip()
        assert reasoning["text"].endswith(marker)
        assert reasoning["contentTruncated"] is True
        assert reasoning["contentLength"] == len(full)
        assert len(reasoning["text"]) <= MAX_TAIL
        for item in items:
            assert ("item", str(item.get("itemId") or "")) in witness.fingerprints
        tails.append(reasoning["text"])

    assert len(set(tails)) == len(tails)
