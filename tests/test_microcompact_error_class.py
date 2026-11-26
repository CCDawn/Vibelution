# -*- coding: utf-8 -*-
"""Micro-compaction structural error-class tests.

The micro-compaction error exemption now shares the main compressor's
structural judgment (``core/infrastructure/tool_error_group.py``, previously
``tools/token_manager.py`` local helpers): only status metadata and product
failure envelopes count as failure. Successful results that merely *mention*
error/错误/失败 words in their body are ordinary old results and get cleared
like any other whitelisted read-only result.
"""

from __future__ import annotations

from core.chat.microcompact import apply_micro_compact_projection
from core.chat.tool_result_replacement import TOOL_RESULT_PLACEHOLDER_HEADER


def _big_text(seed: str, *, chars: int = 6_000) -> str:
    unit = f"{seed} line of read-only search output with stable tokens\n"
    repeats = max(1, chars // len(unit))
    return (unit * repeats)[:chars]


def _assistant_tool_call_message(call_id: str, tool_name: str) -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": tool_name, "arguments": "{}"},
            }
        ],
    }


def _tool_result_message(
    call_id: str,
    content: str,
    *,
    metadata: dict | None = None,
) -> dict:
    message = {"role": "tool", "content": content, "tool_call_id": call_id}
    if metadata:
        message["metadata"] = metadata
    return message


def _tool_group(
    index: int,
    tool_name: str,
    *,
    content: str,
    metadata: dict | None = None,
) -> list[dict]:
    call_id = f"call_{index:02d}"
    return [
        _assistant_tool_call_message(call_id, tool_name),
        _tool_result_message(call_id, content, metadata=metadata),
    ]


def _history_with_old_groups(*tool_groups: list[dict]) -> list[dict]:
    messages: list[dict] = [{"role": "user", "content": "开始调查"}]
    for group in tool_groups:
        messages.extend(group)
    messages.append({"role": "user", "content": "继续"})
    return messages


def _cleared_result(projected: list, index: int) -> bool:
    message = projected[index]
    if isinstance(message, dict):
        role = str(message.get("role") or "")
        content = message.get("content")
    else:
        role = str(getattr(message, "type", "") or "")
        content = getattr(message, "content", "")
    return (
        role == "tool"
        and str(content or "").startswith(TOOL_RESULT_PLACEHOLDER_HEADER)
    )


# ---------------------------------------------------------------------------
# (a) 成功正文提到 error/错误/失败 字样：不再豁免，按普通旧结果清除
# ---------------------------------------------------------------------------


def test_successful_result_mentioning_error_words_is_cleared():
    # 9 groups, keep 5: groups 1-4 are old. Group 1 is a successful search
    # result whose body merely mentions error/错误/失败/exception words —
    # under the old keyword table it was wrongly exempted from clearing.
    error_words_group = _tool_group(
        1,
        "grep_search_tool",
        content=(
            '{"ok": true, "status": "done", "matches": 3, '
            '"summary": "checked error handling docs, 0 errors found; '
            '历史失败案例 0 条，未发现异常与权限问题"}'
        ),
    )
    messages = _history_with_old_groups(
        error_words_group,
        *[_tool_group(index, "read_file_tool", content=_big_text(f"ok-{index}")) for index in range(2, 10)],
    )
    projected, state = apply_micro_compact_projection(messages, min_savings_tokens=0)
    assert state["applied"] is True
    # The mention-only group is no longer counted as an error group and its
    # result is cleared like any other old whitelisted result.
    assert state["skippedErrorOrMediaGroups"] == 0
    assert state["clearedGroups"] == 4
    assert _cleared_result(projected, 2)
    assert projected[1] is messages[1]  # assistant call untouched


def test_plain_text_mentioning_error_word_is_cleared():
    # Plain (non-JSON) successful command output that mentions "error" in a
    # middle line: old keyword scan exempted it; structural judgment clears it.
    body = _big_text("build", chars=5_000) + "note: referenced error table loaded\n"
    messages = _history_with_old_groups(
        _tool_group(1, "cli_tool", content=body),
        *[_tool_group(index, "read_file_tool", content=_big_text(f"fill-{index}")) for index in range(2, 9)],
    )
    projected, state = apply_micro_compact_projection(messages, min_savings_tokens=0)
    assert state["applied"] is True
    assert state["skippedErrorOrMediaGroups"] == 0
    assert state["clearedGroups"] == 3  # 8 groups, keep 5
    assert _cleared_result(projected, 2)


# ---------------------------------------------------------------------------
# (b) 结构化状态失败/超时/降级：仍然豁免
# ---------------------------------------------------------------------------


def test_status_metadata_failures_still_exempt():
    messages = _history_with_old_groups(
        _tool_group(1, "read_file_tool", content=_big_text("fail"), metadata={"status": "failed"}),
        _tool_group(2, "grep_search_tool", content=_big_text("timeout"), metadata={"status": "timeout"}),
        _tool_group(3, "glob_tool", content=_big_text("degraded"), metadata={"status": "degraded"}),
        *[_tool_group(index, "read_file_tool", content=_big_text(f"ok-{index}")) for index in range(4, 10)],
    )
    projected, state = apply_micro_compact_projection(messages, min_savings_tokens=0)
    assert state["applied"] is True
    # 9 groups, keep 5: groups 1-4 old; groups 1-3 carry status metadata and
    # stay exempt; group 4 is the only clearable one.
    assert state["skippedErrorOrMediaGroups"] == 3
    assert state["clearedGroups"] == 1
    assert projected[2] is messages[2]
    assert projected[4] is messages[4]
    assert projected[6] is messages[6]
    assert _cleared_result(projected, 8)


def test_canonical_tool_result_status_still_exempt():
    from types import SimpleNamespace

    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    canonical_failed = {
        "canonical_tool_result": SimpleNamespace(status="failed", is_error=True),
    }
    messages: list = [
        HumanMessage(content="开始"),
        AIMessage(
            content="",
            tool_calls=[{"name": "read_file_tool", "args": {}, "id": "call_canon_1"}],
        ),
        ToolMessage(
            content=_big_text("canon-fail") + " error 错误 失败",
            tool_call_id="call_canon_1",
            additional_kwargs=canonical_failed,
        ),
    ]
    for index in range(2, 9):
        messages.extend(_tool_group(index, "read_file_tool", content=_big_text(f"obj-{index}")))
    projected, state = apply_micro_compact_projection(messages, min_savings_tokens=0)
    assert state["applied"] is True
    assert state["skippedErrorOrMediaGroups"] == 1
    # The canonical-failed LangChain result stays byte-identical.
    assert projected[2] is messages[2]


# ---------------------------------------------------------------------------
# (c) 产品失败信封：仍然豁免
# ---------------------------------------------------------------------------


def test_failure_envelopes_still_exempt():
    messages = _history_with_old_groups(
        _tool_group(1, "cli_tool", content="[错误] 命令执行失败\n" + _big_text("env-err")),
        _tool_group(2, "cli_tool", content="[超时] 命令执行超过 120 秒被终止\n" + _big_text("env-timeout")),
        _tool_group(3, "cli_tool", content="[EXEC FAILURE | Exit Code: 2] compile errors\n" + _big_text("env-exit")),
        *[_tool_group(index, "read_file_tool", content=_big_text(f"ok-{index}")) for index in range(4, 10)],
    )
    projected, state = apply_micro_compact_projection(messages, min_savings_tokens=0)
    assert state["applied"] is True
    assert state["skippedErrorOrMediaGroups"] == 3
    assert state["clearedGroups"] == 1
    assert projected[2] is messages[2]
    assert projected[4] is messages[4]
    assert projected[6] is messages[6]
    assert _cleared_result(projected, 8)


def test_leading_traceback_still_exempt():
    messages = _history_with_old_groups(
        _tool_group(1, "cli_tool", content="Traceback (most recent call last):\n" + _big_text("tb")),
        *[_tool_group(index, "read_file_tool", content=_big_text(f"ok-{index}")) for index in range(2, 9)],
    )
    projected, state = apply_micro_compact_projection(messages, min_savings_tokens=0)
    assert state["applied"] is True
    assert state["skippedErrorOrMediaGroups"] == 1
    assert state["clearedGroups"] == 2  # 8 groups, keep 5
    assert projected[2] is messages[2]


# ---------------------------------------------------------------------------
# (d) 消息对象自带 status 属性：显式失败态豁免，成功态不算失败证据
# ---------------------------------------------------------------------------


def _langchain_history(status: str | None) -> list:
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    kwargs = {"status": status} if status is not None else {}
    messages: list = [
        HumanMessage(content="开始"),
        AIMessage(
            content="",
            tool_calls=[{"name": "read_file_tool", "args": {}, "id": "call_attr_1"}],
        ),
        ToolMessage(
            content=_big_text("attr") + " mentions error handling without failing",
            tool_call_id="call_attr_1",
            **kwargs,
        ),
    ]
    for index in range(2, 9):
        messages.extend(_tool_group(index, "read_file_tool", content=_big_text(f"obj-{index}")))
    return messages


def test_langchain_status_attribute_error_is_exempt():
    # 只靠 status="error" 标记失败、正文是普通文本：微压缩仍豁免替换。
    messages = _langchain_history("error")
    projected, state = apply_micro_compact_projection(messages, min_savings_tokens=0)
    assert state["applied"] is True
    assert state["skippedErrorOrMediaGroups"] == 1
    assert state["clearedGroups"] == 2  # 8 groups, keep 5
    assert projected[2] is messages[2]


def test_langchain_status_attribute_success_with_error_words_is_cleared():
    # status="success"（ToolMessage 默认值）不是失败证据：正文提到 error 字样
    # 的结果按普通旧结果清除。
    messages = _langchain_history("success")
    projected, state = apply_micro_compact_projection(messages, min_savings_tokens=0)
    assert state["applied"] is True
    assert state["skippedErrorOrMediaGroups"] == 0
    assert state["clearedGroups"] == 3  # 8 groups, keep 5
    assert _cleared_result(projected, 2)
