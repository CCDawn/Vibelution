"""Dispatch task text is assistant-authored; the Journal stays the text authority."""
from __future__ import annotations

import copy
import json
import time

import pytest

from core.assistant_runtime.dispatch import DispatchError


MARKER = "E3_RECEIPT_3E159D2DFC294ED1"
RUNTIME = {"agentId": "assistant-a", "sessionId": "assistant-session", "turnId": "turn-a"}
ANCHOR_IGNORED_HINT = "任务来源锚点已忽略；任务文本改用最近一条用户本人消息的完整正文。"


@pytest.fixture
def source(monkeypatch):
    from core.assistant_runtime import native
    value = {**RUNTIME, "eventId": "user-a", "content": "请派遣：\n只回复 " + MARKER + "\n任务结束。"}
    def recent(caller, **kwargs):
        row = copy.deepcopy(value)
        row["sequence"] = 2
        row["timestampMs"] = int(time.time() * 1000)
        return [row]
    monkeypatch.setattr(native, "read_task_source", lambda runtime, **kwargs: copy.deepcopy(value), raising=False)
    monkeypatch.setattr(native, "read_recent_operator_messages", recent, raising=False)
    return value


def resolve(**kwargs):
    from core.assistant_runtime.task_source import resolve_task
    return resolve_task(RUNTIME, **kwargs)


def test_task_text_is_authored_by_the_assistant_and_never_compared(source):
    task, reference, hint = resolve(task="只回复 " + MARKER[:-1] + "4")
    assert task == "只回复 " + MARKER[:-1] + "4" and hint == ""
    assert reference["eventId"] == "user-a" and reference["turnId"] == RUNTIME["turnId"]
    encoded = json.dumps(reference, ensure_ascii=False)
    assert MARKER not in encoded and "请派遣" not in encoded


def test_native_anchor_selection_preserves_exact_marker_and_stores_only_reference(source):
    task, reference, hint = resolve(task_source={"start_after": "请派遣：", "end_before": "任务结束。"})
    assert task == "只回复 " + MARKER and hint == ""
    encoded = json.dumps(reference, ensure_ascii=False)
    assert MARKER not in encoded and "请派遣" not in encoded and "只回复" not in encoded
    assert reference["agentId"] == RUNTIME["agentId"] and reference["eventId"] == "user-a"


@pytest.mark.parametrize("content,selector", [
    ("a<start>x<start>z<end>", {"start_after": "<start>", "end_before": "<end>"}),
    ("aaab", {"start_after": "aa"}),
    ("begin x", {"start_after": "missing"}),
    ("end then start", {"start_after": "start", "end_before": "end"}),
    ("begin  end", {"start_after": "begin", "end_before": "end"}),
], ids=["duplicate", "overlap", "missing", "reversed", "empty"])
def test_unusable_anchors_are_ignored_and_fall_back_to_the_whole_message(source, content, selector):
    source["content"] = content
    task, reference, hint = resolve(task_source=selector)
    assert task == content and hint == ANCHOR_IGNORED_HINT
    assert (reference["start"], reference["end"]) == (0, len(content)) and reference["eventId"] == "user-a"


def test_oversize_whole_message_still_refuses_too_long(source):
    source["content"] = "x" * 64001
    with pytest.raises(DispatchError) as error:
        resolve(task_source={})
    assert error.value.code == "TASK_SOURCE_TOO_LONG"


def test_unicode_offsets_and_original_reference_survive_new_turn(source):
    source["content"] = "🧭开始：\n组合字符 e\u0301 和汉字 " + MARKER + "\n结束🧭"
    selector = {"start_after": "开始：", "end_before": "结束🧭"}
    task, reference, _ = resolve(task_source=selector)
    original = copy.deepcopy(source)
    source.update(turnId="turn-new", eventId="user-new", content="新的请求")
    # Native recovery is pinned to the original Journal event, never current text.
    from core.assistant_runtime import native
    from unittest.mock import patch
    with patch.object(native, "read_task_source", return_value=original) as read:
        from core.assistant_runtime.task_source import resolve_task
        recovered, same, hint = resolve_task({**RUNTIME, "turnId": "turn-new"}, task_source=selector, source_ref=reference)
    assert recovered == task and same == reference and hint == ""
    assert read.call_args.kwargs["source_ref"] == reference


@pytest.mark.anyio
@pytest.mark.parametrize("lost_ack", [False, True])
async def test_startup_follows_the_exact_dispatch_source_even_when_ack_is_lost(source, tmp_path, lost_ack):
    from tests.test_assistant_runtime_dispatch import ClientProbe, adapter

    probe = ClientProbe()
    probe.start_error = lost_ack
    service = adapter(tmp_path, probe)
    if lost_ack:
        with pytest.raises(DispatchError) as failed:
            await service.dispatch_from_source("project-a", agent_id="coder", dispatch_id="original",
                                               runtime=RUNTIME, task_source={})
        assert failed.value.code == "BACKEND_UNAVAILABLE"
    else:
        await service.dispatch_from_source("project-a", agent_id="coder", dispatch_id="original",
                                           runtime=RUNTIME, task_source={})

    # Launcher can read the reserved identity before its project registry arrives.
    from core.assistant_runtime.dispatch import DispatchService
    restarted = DispatchService(tmp_path / "profile", {})
    assert restarted.managed_source_turns("assistant-a", "assistant-session") == {
        ("assistant-session", "turn-a")}
    assert restarted.managed_source_turns("different-agent", "assistant-session") == set()
    assert restarted.managed_source_turns("assistant-a", "another-session") == set()
    assert len([operation for operation, _ in probe.calls if operation == "start"]) == 1


@pytest.mark.parametrize("change", ["selector", "hash", "offset", "identity", "extra"])
def test_changed_selector_or_corrupt_reference_never_falls_back(source, change):
    _, reference, _ = resolve(task_source={})
    selector = {}
    if change == "selector":
        selector = {"start_after": "请派遣："}
    elif change == "hash":
        reference["contentHash"] = "0" * 64
    elif change == "offset":
        reference["end"] += 1000
    elif change == "identity":
        reference["agentId"] = "other"
    else:
        reference["content"] = "must never be accepted"
    with pytest.raises(DispatchError):
        resolve(task_source=selector, source_ref=reference)
