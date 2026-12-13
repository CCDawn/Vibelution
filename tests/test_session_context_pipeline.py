# -*- coding: utf-8 -*-

from __future__ import annotations

import json

import pytest
from langchain_core.messages import ToolMessage

from core.chat.context_assembler import assemble_conversation_context
from core.chat.model_messages import ProviderMessageChain
from core.chat.history_ledger import (
    build_history_events,
    search_history_events,
)
from core.chat.conversation_ledger import (
    EVENT_ASSISTANT_MESSAGE,
    EVENT_ASSISTANT_PARTIAL,
    EVENT_COMPACTION_CHECKPOINT,
    EVENT_TOOL_CALL_STARTED,
    EVENT_TOOL_RESULT,
    EVENT_TURN_FAILED,
    EVENT_TURN_INTERRUPTED,
    EVENT_TURN_STARTED,
    EVENT_USER_MESSAGE,
    TURN_INTERRUPTED_MARKER,
    append_context_compression_attempt,
    append_context_compression_checkpoint,
    append_conversation_event,
    append_conversation_turn_outcome,
    conversation_model_messages_from_events,
    load_conversation_events,
)
from core.chat.tool_result_replacement import replace_large_tool_results_for_compression
from core.ui.chat_state import build_chat_state, save_chat_state
from core.web.services import session_service
from tools import conversation_history_tools
from tools.Key_Tools import create_key_tools


def _ledger_events_from_messages(tmp_path, session_id: str, messages: list[dict]) -> list:
    for index, message in enumerate(messages, start=1):
        turn_id = f"turn-{index:03d}"
        role = str(message.get("role") or "").strip().lower()
        if role == "user":
            append_conversation_event(
                tmp_path,
                session_id,
                turn_id,
                EVENT_USER_MESSAGE,
                status="recorded",
                payload={"content": message.get("content") or ""},
            )
            continue
        if role == "assistant":
            content = str(message.get("content") or "").strip()
            if content:
                append_conversation_event(
                    tmp_path,
                    session_id,
                    turn_id,
                    EVENT_ASSISTANT_MESSAGE,
                    status="completed",
                    payload={"content": content},
                )
            for call_index, raw_call in enumerate(list(message.get("toolCalls") or message.get("tool_calls") or []), start=1):
                call = dict(raw_call or {})
                function = call.get("function") if isinstance(call.get("function"), dict) else {}
                tool_call_id = str(
                    call.get("id")
                    or call.get("toolCallId")
                    or call.get("tool_call_id")
                    or f"{turn_id}-tool-{call_index}"
                ).strip()
                tool_name = str(
                    call.get("name")
                    or call.get("toolName")
                    or call.get("tool_name")
                    or function.get("name")
                    or "tool"
                ).strip()
                append_conversation_event(
                    tmp_path,
                    session_id,
                    turn_id,
                    EVENT_TOOL_CALL_STARTED,
                    status="running",
                    payload={
                        "toolCall": {
                            **call,
                            "id": tool_call_id,
                            "name": tool_name,
                        }
                    },
                    tool_call_id=tool_call_id,
                )
                append_conversation_event(
                    tmp_path,
                    session_id,
                    turn_id,
                    EVENT_TOOL_RESULT,
                    status=str(call.get("status") or "done").strip() or "done",
                    payload={
                        "toolCall": {
                            **call,
                            "id": tool_call_id,
                            "name": tool_name,
                            "result": call.get("result") or "",
                        }
                    },
                    tool_call_id=tool_call_id,
                )
            continue
        if role == "tool":
            metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
            tool_call_id = str(message.get("tool_call_id") or message.get("toolCallId") or f"{turn_id}-tool").strip()
            tool_name = str(metadata.get("toolName") or metadata.get("tool_name") or "tool").strip()
            append_conversation_event(
                tmp_path,
                session_id,
                turn_id,
                EVENT_TOOL_RESULT,
                status=str(metadata.get("toolStatus") or metadata.get("status") or "done").strip() or "done",
                payload={
                    "toolCall": {
                        "id": tool_call_id,
                        "name": tool_name,
                        "result": message.get("content") or "",
                    }
                },
                tool_call_id=tool_call_id,
            )
    return load_conversation_events(tmp_path, session_id)


def test_history_ledger_indexes_assistant_tool_results():
    messages = [
        {"role": "user", "content": "运行相关测试"},
        {
            "role": "assistant",
            "content": "",
            "toolCalls": [
                {
                    "toolName": "cli_tool",
                    "toolCallId": "call_test",
                    "status": "failed",
                    "arguments": {"command": "python -m pytest"},
                    "resultPreview": "Windows detected Unix shell fragment.",
                }
            ],
        },
    ]

    events = build_history_events(messages, session_id="session-a")
    matches = search_history_events(events, query="Windows Unix", event_type="tool_result")

    assert len(matches) == 1
    assert matches[0].tool_name == "cli_tool"
    assert matches[0].tool_call_id == "call_test"
    assert "Windows detected" in matches[0].content


def test_history_ledger_indexes_canonical_role_tool_results():
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_read",
                    "type": "function",
                    "function": {"name": "read_file_tool", "arguments": "{\"path\":\"agent.py\"}"},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_read",
            "content": "完整工具结果：agent.py 已读取",
            "metadata": {"toolName": "read_file_tool", "toolStatus": "done"},
        },
    ]

    events = build_history_events(messages, session_id="session-canonical")
    matches = search_history_events(events, query="完整工具结果", event_type="tool_result")

    assert len(matches) == 1
    assert matches[0].tool_name == "read_file_tool"
    assert matches[0].tool_call_id == "call_read"
    assert matches[0].status == "done"
    assert "agent.py 已读取" in matches[0].content


def test_context_assembler_keeps_recent_tail_and_omits_old_events(tmp_path):
    messages = []
    for index in range(12):
        messages.append({"role": "user", "content": f"用户消息 {index}"})
        messages.append({"role": "assistant", "content": f"回答 {index}"})

    assembled = assemble_conversation_context(
        [],
        session_id="session-a",
        recent_message_limit=4,
        ledger_events=_ledger_events_from_messages(tmp_path, "session-a", messages),
    )

    assert [item["content"] for item in assembled.history_messages] == ["用户消息 10", "回答 10", "用户消息 11", "回答 11"]
    assert assembled.omitted_event_count > 0
    assert assembled.cacheable_prefix_hash
    assert assembled.dynamic_context_hash


def test_context_assembler_replays_all_uncheckpointed_history_when_limit_is_none(tmp_path):
    messages = []
    for index in range(12):
        messages.append({"role": "user", "content": f"用户消息 {index}"})
        messages.append({"role": "assistant", "content": f"回答 {index}"})

    assembled = assemble_conversation_context(
        [],
        session_id="session-uncheckpointed",
        recent_message_limit=None,
        ledger_events=_ledger_events_from_messages(tmp_path, "session-uncheckpointed", messages),
    )

    assert [item["content"] for item in assembled.history_messages] == [
        message["content"] for message in messages
    ]
    assert assembled.omitted_event_count == 0
    assert assembled.checkpoint_event_id == ""


def test_context_assembler_keeps_recent_tool_results_complete_for_model_input(tmp_path):
    huge_output = "terminal-line\n" * 1000
    full_result = f"[EXEC FAILURE | Exit Code: 1]\n{huge_output}"
    messages = [
        {"role": "user", "content": "分析失败"},
        {
            "role": "assistant",
            "content": "",
            "toolCalls": [
                {
                    "toolName": "cli_tool",
                    "toolCallId": "call-heavy",
                    "status": "failed",
                    "arguments": {"command": "pytest -q", "timeout": 120},
                    "result": full_result,
                }
            ],
        },
    ]

    assembled = assemble_conversation_context(
        [],
        session_id="session-a",
        recent_message_limit=3,
        ledger_events=_ledger_events_from_messages(tmp_path, "session-a", messages),
    )
    assistant_message = next(item for item in assembled.history_messages if item.get("tool_calls"))
    tool_result = next(item for item in assembled.history_messages if item.get("role") == "tool")

    assert [call["id"] for call in assistant_message["tool_calls"]] == ["call-heavy"]
    assert tool_result["tool_call_id"] == "call-heavy"
    assert full_result.strip() in tool_result["content"]
    assert "terminal-line\n" * 20 in tool_result["content"]
    assert "Windows detected" not in tool_result["content"]


def test_context_assembler_keeps_parallel_tool_chain_atomic_and_replacement_identity(tmp_path):
    large_result = "parallel-result\n" * 200
    append_conversation_event(
        tmp_path,
        "session-parallel",
        "turn-parallel",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={
            "content": "",
            "toolCalls": [
                {"id": "call-a", "name": "read_file_tool", "arguments": {"path": "a.py"}},
                {"id": "call-b", "name": "read_file_tool", "arguments": {"path": "b.py"}},
            ],
        },
    )
    for call_id, result in (("call-a", "result-a"), ("call-b", large_result)):
        append_conversation_event(
            tmp_path,
            "session-parallel",
            "turn-parallel",
            EVENT_TOOL_RESULT,
            status="done",
            payload={
                "toolCall": {
                    "id": call_id,
                    "name": "read_file_tool",
                    "status": "done",
                    "result": result,
                }
            },
            tool_call_id=call_id,
        )

    ledger_events = load_conversation_events(tmp_path, "session-parallel")
    assembled = assemble_conversation_context(
        [],
        session_id="session-parallel",
        recent_message_limit=2,
        ledger_events=ledger_events,
    )

    assert assembled.history_messages == []

    assembled = assemble_conversation_context(
        [],
        session_id="session-parallel",
        recent_message_limit=3,
        ledger_events=ledger_events,
    )

    assert [message["role"] for message in assembled.history_messages] == ["assistant", "tool", "tool"]
    assert [call["id"] for call in assembled.history_messages[0]["tool_calls"]] == ["call-a", "call-b"]
    assert [message["tool_call_id"] for message in assembled.history_messages[1:]] == ["call-a", "call-b"]

    compressed = assemble_conversation_context(
        [],
        session_id="session-parallel",
        recent_message_limit=3,
        ledger_events=ledger_events,
        replace_large_tool_results_for_compression=True,
        tool_result_replacement_char_limit=200,
    )
    replaced_result = next(
        message for message in compressed.history_messages if message.get("tool_call_id") == "call-b"
    )
    assert replaced_result["role"] == "tool"
    assert replaced_result["tool_call_id"] == "call-b"
    assert "tool-result-ref:session-parallel:call-b" in replaced_result["content"]


def test_provider_message_chain_demotes_incomplete_and_orphan_tool_fragments():
    chain = ProviderMessageChain.from_messages(
        [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "call-a", "type": "function", "function": {"name": "tool_a", "arguments": "{}"}},
                    {"id": "call-b", "type": "function", "function": {"name": "tool_b", "arguments": "{}"}},
                ],
            },
            {"role": "tool", "tool_call_id": "call-a", "content": "result-a"},
            {"role": "user", "content": "continue"},
            {"role": "tool", "tool_call_id": "call-orphan", "content": "orphan-result"},
        ]
    ).to_provider_payload()

    assert not any(message.get("role") == "tool" for message in chain)
    assert not any(message.get("tool_calls") for message in chain)
    assert any("历史工具调用未返回结果: tool_b" in str(message.get("content") or "") for message in chain)
    assert any(
        message.get("metadata", {}).get("kind") == "historical_orphan_tool_result"
        and message.get("metadata", {}).get("toolCallId") == "call-orphan"
        for message in chain
    )


def test_provider_message_chain_preserves_legacy_duplicates_without_stable_identity():
    chain = ProviderMessageChain.from_messages(
        [
            {"role": "assistant", "content": "legacy duplicate"},
            {"role": "assistant", "content": "legacy duplicate"},
        ]
    ).to_provider_payload()

    assert [message["content"] for message in chain] == ["legacy duplicate", "legacy duplicate"]


def test_provider_message_chain_materializes_generator_once():
    source = (
        message
        for message in [
            {"role": "user", "content": "generator user"},
            {"role": "assistant", "content": "generator answer"},
        ]
    )

    chain = ProviderMessageChain.from_messages(source).to_provider_payload()

    assert [(message["role"], message["content"]) for message in chain] == [
        ("user", "generator user"),
        ("assistant", "generator answer"),
    ]


def test_context_hash_tracks_canonical_tool_call_identity(tmp_path):
    base_messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_a",
                    "type": "function",
                    "function": {"name": "read_file_tool", "arguments": "{\"path\":\"agent.py\"}"},
                    "result": "same result",
                }
            ],
        },
    ]
    changed_messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_b",
                    "type": "function",
                    "function": {"name": "read_file_tool", "arguments": "{\"path\":\"agent.py\"}"},
                    "result": "same result",
                }
            ],
        },
    ]

    base = assemble_conversation_context(
        [],
        session_id="session-base",
        recent_message_limit=4,
        ledger_events=_ledger_events_from_messages(tmp_path, "session-base", base_messages),
    )
    changed = assemble_conversation_context(
        [],
        session_id="session-changed",
        recent_message_limit=4,
        ledger_events=_ledger_events_from_messages(tmp_path, "session-changed", changed_messages),
    )

    assert base.dynamic_context_hash != changed.dynamic_context_hash


def test_context_assembler_replaces_large_tool_results_only_for_compression(tmp_path):
    large_result = "terminal-line\n" * 700
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_large",
                    "type": "function",
                    "function": {"name": "cli_tool", "arguments": "{\"command\":\"pytest -q\"}"},
                    "result": large_result,
                    "status": "failed",
                }
            ],
        },
    ]

    ledger_events = _ledger_events_from_messages(tmp_path, "session-a", messages)
    normal = assemble_conversation_context([], session_id="session-a", recent_message_limit=2, ledger_events=ledger_events)
    normal_assistant = next(item for item in normal.history_messages if item.get("tool_calls"))
    normal_tool = next(item for item in normal.history_messages if item.get("role") == "tool")
    assert [call["id"] for call in normal_assistant["tool_calls"]] == ["call_large"]
    assert normal_tool["tool_call_id"] == "call_large"
    assert large_result.strip() in normal_tool["content"]
    assert normal.tool_result_replacement_state["replacements"] == []

    compressed = assemble_conversation_context(
        [],
        session_id="session-a",
        recent_message_limit=2,
        ledger_events=ledger_events,
        replace_large_tool_results_for_compression=True,
        tool_result_replacement_char_limit=200,
    )
    compressed_assistant = next(item for item in compressed.history_messages if item.get("tool_calls"))
    compressed_tool = next(item for item in compressed.history_messages if item.get("role") == "tool")

    assert [call["id"] for call in compressed_assistant["tool_calls"]] == ["call_large"]
    assert compressed_tool["tool_call_id"] == "call_large"
    assert large_result not in compressed_tool["content"]
    assert "tool-result-ref:" in compressed_tool["content"]
    assert "原始工具结果仍保存在会话历史" in compressed_tool["content"]
    assert compressed.tool_result_replacement_state["replacements"][0]["toolCallId"] == "call_large"
    assert compressed.tool_result_replacement_state["replacements"][0]["originalChars"] == len(normal_tool["content"])


def test_context_assembler_agent_inbox_profile_compacts_old_tool_noise(tmp_path):
    large_fetch_result = "[网页内容] https://example.test/paper\n\n" + ("abstract body\n" * 900)
    messages = [
        {"role": "user", "content": "旧资料搜索任务"},
        {
            "role": "tool",
            "tool_call_id": "call_timeout",
            "content": "[错误] 请求超时 (30s): https://example.test/timeout",
            "metadata": {"toolName": "web_fetch_tool", "toolStatus": "failed"},
        },
        {
            "role": "tool",
            "tool_call_id": "call_large_fetch",
            "content": large_fetch_result,
            "metadata": {"toolName": "web_fetch_tool", "toolStatus": "done"},
        },
        {"role": "assistant", "content": "旧长回答\n" + ("详细分析\n" * 900)},
    ]

    assembled = assemble_conversation_context(
        [],
        session_id="session-agent-inbox",
        recent_message_limit=8,
        ledger_events=_ledger_events_from_messages(tmp_path, "session-agent-inbox", messages),
        history_seed_profile="agent_inbox",
    )
    joined = "\n".join(str(item.get("content") or "") for item in assembled.history_messages)

    assert "旧资料搜索任务" in joined
    assert "请求超时" in joined
    assert "详情位置: 会话历史和工具日志仍保留原始结果" in joined
    assert "abstract body\n" * 80 not in joined
    assert "旧长回答" in joined
    assert "详细分析\n" * 500 not in joined
    assert "历史 assistant 回复已压缩" in joined
    assert assembled.history_seed_compaction_state["profile"] == "agent_inbox"
    assert assembled.history_seed_compaction_state["compactedMessageCount"] >= 3
    assert assembled.history_seed_compaction_state["omittedToolFailureCount"] == 1



def test_context_assembler_agent_inbox_profile_summarizes_old_source_collection_stage_tasks(tmp_path):
    old_stage_prompt = "## 资料搜集阶段任务：搜索资料\n" + ("旧阶段任务执行细节\n" * 500)
    append_conversation_event(
        tmp_path,
        "session-stage-task-history",
        "turn-old-stage-task",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={
            "content": old_stage_prompt,
            "metadata": {
                "kind": "source_collection_stage_session_task",
                "sourceCollectionStageTaskId": "stagetask-old-1",
                "stageId": "collection",
                "agentRole": "source_finder",
            },
        },
    )
    append_conversation_event(
        tmp_path,
        "session-stage-task-history",
        "turn-old-stage-task",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={"content": "旧任务完成\n" + ("旧任务分析正文\n" * 500)},
    )
    append_conversation_event(
        tmp_path,
        "session-stage-task-history",
        "turn-human-followup",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "人工补充：继续关注 DOI 资料。"},
    )

    assembled = assemble_conversation_context(
        [],
        session_id="session-stage-task-history",
        recent_message_limit=8,
        ledger_events=load_conversation_events(tmp_path, "session-stage-task-history"),
        history_seed_profile="agent_inbox",
    )
    joined = "\n".join(str(item.get("content") or "") for item in assembled.history_messages)

    assert "历史阶段任务启动消息已压缩" in joined
    assert "stagetask-old-1" in joined
    assert "旧阶段任务执行细节\n" * 40 not in joined
    assert "人工补充：继续关注 DOI 资料。" in joined
    assert assembled.history_seed_compaction_state["profile"] == "agent_inbox"
    assert assembled.history_seed_compaction_state["compactedMessageCount"] >= 2
    assert assembled.history_seed_compaction_state["trimmedMessageCount"] >= 2


def test_tool_result_replacement_handles_langchain_tool_messages():
    tool_message = ToolMessage(content="terminal-line\n" * 80, tool_call_id="call_langchain")

    replaced, state = replace_large_tool_results_for_compression(
        [tool_message],
        char_limit=120,
        session_id="session-langchain",
    )

    assert replaced[0].type == "tool"
    assert replaced[0].tool_call_id == "call_langchain"
    assert "tool-result-ref:session-langchain:call_langchain" in str(replaced[0].content)
    assert state["replacements"][0]["toolCallId"] == "call_langchain"


def test_context_assembler_replays_conversation_ledger_over_message_tail(tmp_path):
    full_result = "ledger-result-line\n" * 80
    append_conversation_event(tmp_path, "session-journal", "turn-a", EVENT_TURN_STARTED, status="running")
    append_conversation_event(
        tmp_path,
        "session-journal",
        "turn-a",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "继续刚才中断的修复"},
    )
    append_conversation_event(
        tmp_path,
        "session-journal",
        "turn-a",
        EVENT_TOOL_RESULT,
        status="done",
        payload={"toolCall": {"name": "cli_tool", "status": "done", "result": full_result}},
    )
    append_conversation_event(
        tmp_path,
        "session-journal",
        "turn-a",
        EVENT_ASSISTANT_PARTIAL,
        status="running",
        payload={"content": "已经完成一半实现。"},
    )
    append_conversation_event(
        tmp_path,
        "session-journal",
        "turn-a",
        EVENT_TURN_INTERRUPTED,
        status="interrupted",
        payload={"reason": "process_restarted", "marker": TURN_INTERRUPTED_MARKER},
    )

    assembled = assemble_conversation_context(
        [{"role": "user", "content": "旧 messages 不应作为事实源"}],
        session_id="session-journal",
        ledger_events=load_conversation_events(tmp_path, "session-journal"),
        recent_message_limit=8,
    )

    contents = [str(item.get("content") or "") for item in assembled.history_messages]
    assert "旧 messages 不应作为事实源" not in contents
    assert "继续刚才中断的修复" in contents
    assert "已经完成一半实现。" in contents
    # Mature-agent alignment: keep protocol tool chains instead of prose splicing.
    assert any(item.get("tool_calls") for item in assembled.history_messages)
    tool_message = next(item for item in assembled.history_messages if item.get("role") == "tool")
    assert full_result.strip() in str(tool_message.get("content") or "")


def test_context_assembler_with_ledger_source_ignores_legacy_messages_even_when_ledger_empty():
    assembled = assemble_conversation_context(
        [
            {"role": "user", "content": "旧 messages 不允许兜底进入模型"},
            {"role": "assistant", "content": "旧回答也不允许兜底进入模型"},
        ],
        session_id="session-empty-ledger",
        ledger_events=[],
        recent_message_limit=8,
    )

    assert assembled.history_messages == []
    assert assembled.events == []
    assert any(segment.key == "conversation_ledger" for segment in assembled.segments)
    assert all(segment.source != "conversation_history_assembler" for segment in assembled.segments)


def test_context_assembler_excludes_current_turn_ledger_from_history_seed(tmp_path):
    append_conversation_event(
        tmp_path,
        "session-a",
        "turn-previous",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "上一轮用户输入"},
        source="test",
    )
    append_conversation_event(
        tmp_path,
        "session-a",
        "turn-previous",
        EVENT_ASSISTANT_PARTIAL,
        status="running",
        payload={"content": "上一轮助手输出"},
        source="test",
    )
    append_conversation_event(
        tmp_path,
        "session-a",
        "turn-current",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "当前轮用户输入"},
        source="test",
    )

    assembled = assemble_conversation_context(
        [],
        session_id="session-a",
        current_turn_id="turn-current",
        ledger_events=load_conversation_events(tmp_path, "session-a"),
    )

    contents = [str(item.get("content") or "") for item in assembled.history_messages]
    assert "上一轮用户输入" in contents
    assert "上一轮助手输出" in contents
    assert "当前轮用户输入" not in contents


def test_context_assembler_drops_failed_status_loop_from_model_history(tmp_path):
    append_conversation_event(
        tmp_path,
        "session-failed-loop",
        "turn-orphan-assistant",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={"content": "当前判断：你好，我在。"},
        source="test",
    )
    append_conversation_event(
        tmp_path,
        "session-failed-loop",
        "turn-original",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "你能做什么"},
        source="test",
    )
    append_conversation_event(
        tmp_path,
        "session-failed-loop",
        "turn-original",
        EVENT_ASSISTANT_MESSAGE,
        status="failed_provider",
        payload={"content": "模型连接正在重试...\n第 3/5 次；原因：server_error。"},
        source="test",
    )
    append_conversation_event(
        tmp_path,
        "session-failed-loop",
        "turn-original",
        EVENT_TURN_INTERRUPTED,
        status="interrupted",
        payload={"reason": "process_restarted", "marker": TURN_INTERRUPTED_MARKER},
        source="test",
    )
    for turn_id in ("turn-continue-1", "turn-continue-2"):
        append_conversation_event(
            tmp_path,
            "session-failed-loop",
            turn_id,
            EVENT_USER_MESSAGE,
            status="recorded",
            payload={"content": "继续"},
            source="test",
        )
        append_conversation_event(
            tmp_path,
            "session-failed-loop",
            turn_id,
            EVENT_ASSISTANT_MESSAGE,
            status="failed_provider",
            payload={
                "content": "模型服务上游暂时失败，本轮没有完成。具体报错：Upstream request failed。",
                "metadata": {"kind": "turn_error", "providerFailure": True},
            },
            source="test",
        )
        append_conversation_event(
            tmp_path,
            "session-failed-loop",
            turn_id,
            EVENT_TURN_FAILED,
            status="failed_provider",
            payload={"errorType": "provider_upstream_error"},
            source="test",
        )

    assembled = assemble_conversation_context(
        [],
        session_id="session-failed-loop",
        current_turn_id="turn-current",
        ledger_events=load_conversation_events(tmp_path, "session-failed-loop"),
        recent_message_limit=8,
    )

    assert [(item["role"], item["content"]) for item in assembled.history_messages] == [
        ("user", "你能做什么"),
    ]
    assert assembled.included_event_ids
    assert all("模型服务上游暂时失败" not in item["content"] for item in assembled.history_messages)
    assert all(TURN_INTERRUPTED_MARKER not in item["content"] for item in assembled.history_messages)


def test_context_assembler_keeps_history_after_early_provider_failure(tmp_path):
    """Regression: an early provider failure must not collapse later healthy history.

    Legacy behavior collapsed the whole history to the last user message when
    any recoverable status message existed anywhere, so a restart-time "继续"
    lost every tool/multi-turn context. Only the failure region collapses;
    history around it stays.
    """

    session_id = "session-early-failure"
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-early",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "帮我检索 X 并总结"},
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-early",
        EVENT_ASSISTANT_MESSAGE,
        status="failed_provider",
        payload={"content": "模型连接正在重试...\n第 3/5 次；原因：server_error。"},
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-early",
        EVENT_TURN_INTERRUPTED,
        status="interrupted",
        payload={"reason": "process_restarted", "marker": TURN_INTERRUPTED_MARKER},
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-recovered",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "继续"},
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-recovered",
        EVENT_TOOL_CALL_STARTED,
        status="running",
        payload={
            "toolCall": {
                "id": "call-search-1",
                "name": "search_tool",
                "arguments": {"query": "X"},
            }
        },
        tool_call_id="call-search-1",
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-recovered",
        EVENT_TOOL_RESULT,
        status="done",
        payload={
            "toolCall": {
                "id": "call-search-1",
                "name": "search_tool",
                "arguments": {"query": "X"},
                "result": "X 的检索结果：结构健康",
            }
        },
        tool_call_id="call-search-1",
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-recovered",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={"content": "已完成检索：X 的结构健康。"},
        source="test",
    )

    assembled = assemble_conversation_context(
        [],
        session_id=session_id,
        current_turn_id="turn-current",
        ledger_events=load_conversation_events(tmp_path, session_id),
        recent_message_limit=12,
    )

    history = assembled.history_messages
    contents = [str(item.get("content") or "") for item in history]
    assert any("已完成检索：X 的结构健康。" in content for content in contents)
    assert any("X 的检索结果" in content for content in contents)
    assert any(str(item.get("role") or "") == "tool" for item in history)
    assert all("模型连接正在重试" not in content for content in contents)
    assert all("server_error:" not in content for content in contents)
    assert all(TURN_INTERRUPTED_MARKER not in content for content in contents)
    assert len(history) > 2


def test_model_replay_collapses_recent_provider_failure_tail_to_last_user_request(tmp_path):
    """Regression: a fully failed recent tail keeps the original minimal seed."""

    session_id = "session-recent-failure"
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-failed",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "你能做什么"},
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-failed",
        EVENT_ASSISTANT_MESSAGE,
        status="failed_provider",
        payload={
            "content": "模型服务上游暂时失败，本轮没有完成。",
            "metadata": {"kind": "turn_error", "providerFailure": True},
        },
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-failed",
        EVENT_TURN_FAILED,
        status="failed_provider",
        payload={"errorType": "provider_upstream_error"},
        source="test",
    )

    messages = conversation_model_messages_from_events(load_conversation_events(tmp_path, session_id))

    assert [(item["role"], item["content"]) for item in messages] == [
        ("user", "你能做什么"),
    ]


def test_model_replay_drops_failed_continuation_tail_but_keeps_resolved_history(tmp_path):
    """Regression: a failed "继续" tail must not erase the resolved tool history."""

    session_id = "session-failed-continue-tail"
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-resolved",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "检索 X 并总结"},
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-resolved",
        EVENT_TOOL_CALL_STARTED,
        status="running",
        payload={
            "toolCall": {
                "id": "call-search-1",
                "name": "search_tool",
                "arguments": {"query": "X"},
            }
        },
        tool_call_id="call-search-1",
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-resolved",
        EVENT_TOOL_RESULT,
        status="done",
        payload={
            "toolCall": {
                "id": "call-search-1",
                "name": "search_tool",
                "arguments": {"query": "X"},
                "result": "X 的检索结果：结构健康",
            }
        },
        tool_call_id="call-search-1",
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-resolved",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={"content": "已完成检索：X 的结构健康。"},
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-continue-failed",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "继续"},
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-continue-failed",
        EVENT_ASSISTANT_MESSAGE,
        status="failed_provider",
        payload={
            "content": "模型服务上游暂时失败，本轮没有完成。",
            "metadata": {"kind": "turn_error", "providerFailure": True},
        },
        source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-continue-failed",
        EVENT_TURN_FAILED,
        status="failed_provider",
        payload={"errorType": "provider_upstream_error"},
        source="test",
    )

    messages = conversation_model_messages_from_events(load_conversation_events(tmp_path, session_id))
    contents = [str(item.get("content") or "") for item in messages]

    assert messages[0]["role"] == "user"
    assert messages[0]["content"] == "检索 X 并总结"
    assert messages[-1]["role"] == "assistant"
    assert messages[-1]["content"] == "已完成检索：X 的结构健康。"
    assert any("X 的检索结果" in content for content in contents)
    assert all("继续" != content for content in contents)
    assert all("模型服务上游暂时失败" not in content for content in contents)


def test_context_assembler_replays_ledger_compression_checkpoint_without_current_turn_loss(tmp_path):
    append_conversation_event(
        tmp_path,
        "session-compress",
        "turn-old",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "旧上下文明细"},
    )
    append_context_compression_checkpoint(
        tmp_path,
        "session-compress",
        turn_id="turn-checkpoint",
        current_turn_id="turn-current",
        summary="旧上下文已压缩为 checkpoint。",
        level="standard",
        reason="context_pressure",
        before_tokens=10000,
        after_tokens=4000,
        iteration=3,
        trigger_source="auto",
    )
    append_conversation_event(
        tmp_path,
        "session-compress",
        "turn-current",
        EVENT_ASSISTANT_PARTIAL,
        status="running",
        payload={"content": "当前轮部分输出不能作为下一轮历史种子"},
    )

    assembled = assemble_conversation_context(
        [],
        session_id="session-compress",
        current_turn_id="turn-current",
        ledger_events=load_conversation_events(tmp_path, "session-compress"),
    )
    contents = "\n".join(str(item.get("content") or "") for item in assembled.history_messages)

    assert "旧上下文已压缩为 checkpoint" in contents
    assert "旧上下文明细" not in contents
    assert "当前轮部分输出不能作为下一轮历史种子" not in contents
    assert assembled.checkpoint_event_id
    assert any(segment.key == "context_compression_checkpoint" for segment in assembled.segments)


def test_session_conversation_event_append_failure_is_not_silent(monkeypatch):
    def fail_append(*args, **kwargs):
        raise OSError("ledger unavailable")

    recorded: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(session_service._journal_bridge, "append_conversation_event", fail_append)
    monkeypatch.setattr(
        session_service._journal_bridge,
        "record_runtime_scene_event",
        lambda *args, **kwargs: recorded.append((args, kwargs)),
    )

    with pytest.raises(OSError, match="ledger unavailable"):
        session_service._append_session_conversation_event(
            "session-a",
            "turn-a",
            EVENT_USER_MESSAGE,
            payload={"content": "必须写入 ledger"},
        )

    assert recorded
    assert recorded[0][0][2] == "conversation.ledger.append_failed"


def test_session_detail_messages_replay_ledger_before_legacy_messages(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    append_conversation_event(
        tmp_path,
        "session-visible",
        "turn-ledger",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "ledger 用户事实"},
    )
    append_conversation_event(
        tmp_path,
        "session-visible",
        "turn-ledger",
        EVENT_ASSISTANT_PARTIAL,
        status="running",
        payload={"content": "ledger 助手事实"},
    )

    messages = session_service._messages_with_live_output("session-visible")
    contents = [
        "\n".join(
            str(turn_item.get("text") or "")
            for turn_item in list(item.get("turnItems") or [])
            if str(turn_item.get("type") or "") in {"agent_message", "error"}
        )
        if item.get("role") == "assistant"
        else str(item.get("content") or "")
        for item in messages
    ]

    assert "ledger 用户事实" in contents
    assert "ledger 助手事实" in contents
    assert "旧 messages 用户内容" not in contents
    assert "旧 messages 助手内容" not in contents


def test_session_detail_without_ledger_does_not_fallback_to_legacy_messages(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)

    messages = session_service._messages_with_live_output("session-no-ledger")

    assert messages == []


def test_session_detail_projects_context_compression_markers_in_event_order(tmp_path, monkeypatch):
    from core.llm.types import CanonicalItemIdentity, TurnOutcome

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    append_context_compression_checkpoint(
        tmp_path,
        "session-compression-markers",
        turn_id="turn-compression-applied",
        current_turn_id="turn-current",
        summary="旧阶段已经压缩为摘要。",
        level="standard",
        reason="context_pressure",
        before_tokens=10000,
        after_tokens=4200,
        trigger_source="automatic_threshold",
    )
    append_conversation_turn_outcome(
        tmp_path,
        "session-compression-markers",
        "turn-compression-applied",
        TurnOutcome.final_answer(
            identity=CanonicalItemIdentity(
                session_id="session-compression-markers",
                turn_id="turn-compression-applied",
                invocation_id="invocation-compression-applied",
                iteration=0,
                item_id="answer-after-compression",
            ),
            text="压缩后继续生成回答。",
        ),
    )
    append_context_compression_attempt(
        tmp_path,
        "session-compression-markers",
        turn_id="turn-compression-skipped",
        status="skipped_low_savings",
        summary="压缩摘要收益不足。",
        level="standard",
        reason="context_pressure",
        before_tokens=10000,
        after_tokens=9800,
        trigger_source="automatic_threshold",
    )
    append_context_compression_attempt(
        tmp_path,
        "session-compression-markers",
        turn_id="turn-compression-failed",
        status="failed_preserved",
        level="standard",
        reason="compressor_error",
        before_tokens=10000,
        after_tokens=10000,
        trigger_source="provider_context_length",
        error_type="RuntimeError",
    )

    messages = session_service._messages_with_live_output("session-compression-markers")
    markers = [
        item
        for message in messages
        if message.get("role") == "assistant"
        for item in list(message.get("turnItems") or [])
        if item.get("type") == "status"
    ]

    assert [item.get("code") for item in markers] == [
        "context_compression_applied",
        "context_compression_skipped_low_savings",
        "context_compression_failed_preserved",
    ]
    assert [item.get("title") for item in markers] == [
        "上下文已压缩",
        "压缩未应用 · 收益不足",
        "压缩失败 · 已保留原上下文",
    ]
    assert [item.get("status") for item in markers] == ["completed", "completed", "failed"]
    assert markers[0]["metadata"]["savedTokens"] == 5800
    assert markers[2]["metadata"]["errorType"] == "RuntimeError"
    applied_turn = next(
        message for message in messages if message.get("turnId") == "turn-compression-applied"
    )
    assert [item.get("type") for item in applied_turn["turnItems"]] == ["status", "agent_message"]
    assert applied_turn["turnItems"][1]["text"] == "压缩后继续生成回答。"


def _seed_compaction_checkpoint(tmp_path, session_id: str, *, after_tokens: int = 101_395) -> None:
    append_context_compression_checkpoint(
        tmp_path,
        session_id,
        turn_id="turn-compaction",
        current_turn_id="turn-current",
        summary="旧阶段已压缩为摘要。",
        level="standard",
        reason="context_pressure",
        before_tokens=229_526,
        after_tokens=after_tokens,
        trigger_source="auto",
    )


def _provider_usage_message(recorded_at: str, *, total_tokens: int = 200_500) -> dict:
    return {
        "role": "assistant",
        "content": "回答" * 200,
        "metadata": {
            "llmUsage": {
                "source": "provider_usage",
                "inputTokens": total_tokens - 500,
                "outputTokens": 500,
                "totalTokens": total_tokens,
                "recordedAt": recorded_at,
            }
        },
    }


def test_session_context_usage_uses_compaction_size_when_checkpoint_is_newest(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    session_id = "session-usage-compacted"
    _seed_compaction_checkpoint(tmp_path, session_id)
    messages = [_provider_usage_message("2026-09-15T07:00:00+00:00")]

    payload = session_service._build_session_context_usage({"id": session_id}, messages)

    assert payload["source"] == "conversation_ledger_compacted_context"
    expected = 101_395
    assert payload["used"] == (min(expected, payload["limit"]) if payload["limit"] > 0 else expected)


def test_session_context_usage_prefers_fresher_provider_usage_over_compaction(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    session_id = "session-usage-fresh"
    _seed_compaction_checkpoint(tmp_path, session_id)
    messages = [_provider_usage_message("2030-01-01T00:00:00+00:00")]

    payload = session_service._build_session_context_usage({"id": session_id}, messages)

    assert payload["source"] == "provider_usage_context_window"
    expected = 200_500
    assert payload["used"] == (min(expected, payload["limit"]) if payload["limit"] > 0 else expected)


def test_session_context_usage_falls_back_to_transcript_estimate_without_usage(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    messages = [
        {"role": "user", "content": "上下文估算用户输入" * 40},
        {"role": "assistant", "content": "上下文估算助手输出" * 40},
    ]

    payload = session_service._build_session_context_usage({"id": "session-usage-estimate"}, messages)

    assert payload["source"] == "conversation_ledger"
    assert payload["used"] == payload["estimatedTokens"]
    assert payload["used"] > 0


def test_session_detail_live_overlay_replaces_open_ledger_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    append_conversation_event(
        tmp_path,
        "session-visible",
        "turn-live",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "开始执行"},
    )
    append_conversation_event(
        tmp_path,
        "session-visible",
        "turn-live",
        EVENT_ASSISTANT_PARTIAL,
        status="running",
        payload={"content": "ledger 执行中内容"},
    )
    with session_service._SESSION_LIVE_OUTPUTS_LOCK:
        previous_live_outputs = dict(session_service._SESSION_LIVE_OUTPUTS)
        session_service._SESSION_LIVE_OUTPUTS.clear()
        session_service._SESSION_LIVE_OUTPUTS["session-visible"] = session_service.SessionLiveOutputState(
            session_id="session-visible",
            turn_id="turn-live",
            stage="running",
            content="live 执行中内容",
            updated_at="2026-06-21T00:00:00",
        )
    try:
        messages = session_service._messages_with_live_output("session-visible")
    finally:
        with session_service._SESSION_LIVE_OUTPUTS_LOCK:
            session_service._SESSION_LIVE_OUTPUTS.clear()
            session_service._SESSION_LIVE_OUTPUTS.update(previous_live_outputs)

    contents = [
        str(item.get("content") or "")
        if item.get("role") == "user"
        else "\n".join(
            str(turn_item.get("text") or "")
            for turn_item in item.get("turnItems") or []
            if turn_item.get("type") == "agent_message"
        )
        for item in messages
    ]
    assert "开始执行" in contents
    assert "live 执行中内容" in contents
    assert "ledger 执行中内容" not in contents
    live_message = next(item for item in messages if item.get("role") == "assistant")
    assert all(field not in live_message for field in ("content", "thought", "streaming", "streamStage", "toolCalls", "feedbackEvents", "timelineItems", "codexTranscript"))
    assert len(
        [
            item
            for item in messages
            if item.get("role") == "assistant" and (item.get("metadata") or {}).get("turnId") == "turn-live"
        ]
    ) == 1


def test_context_assembler_uses_ledger_checkpoint_as_compressed_history(tmp_path):
    append_conversation_event(
        tmp_path,
        "session-a",
        "turn-old",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "旧请求"},
    )
    append_conversation_event(
        tmp_path,
        "session-a",
        "turn-old",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={"content": "旧回答"},
    )
    append_context_compression_checkpoint(
        tmp_path,
        "session-a",
        turn_id="turn-checkpoint",
        current_turn_id="turn-new",
        summary="旧阶段已经完成定位，证据在早期事件里。",
        level="standard",
        reason="context_limit",
        before_tokens=1000,
        after_tokens=300,
        iteration=1,
        trigger_source="test",
    )
    append_conversation_event(
        tmp_path,
        "session-a",
        "turn-new",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "最新请求"},
    )
    append_conversation_event(
        tmp_path,
        "session-a",
        "turn-future",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "当前轮不进入历史"},
    )

    assembled = assemble_conversation_context(
        [],
        session_id="session-a",
        current_turn_id="turn-future",
        recent_message_limit=4,
        ledger_events=load_conversation_events(tmp_path, "session-a"),
    )
    contents = "\n".join(str(item.get("content") or "") for item in assembled.history_messages)

    assert "旧阶段已经完成定位" in contents
    assert "旧请求" not in contents
    assert "旧回答" not in contents
    assert "最新请求" in contents
    assert "当前轮不进入历史" not in contents
    assert assembled.checkpoint_event_id


def test_context_assembler_replays_every_post_checkpoint_event_when_limit_is_none(tmp_path):
    append_conversation_event(
        tmp_path,
        "session-post-checkpoint",
        "turn-old",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "被 checkpoint 覆盖的旧请求"},
    )
    append_context_compression_checkpoint(
        tmp_path,
        "session-post-checkpoint",
        turn_id="turn-checkpoint",
        current_turn_id="turn-current",
        summary="旧请求已经压缩到这里。",
        level="standard",
        reason="context_limit",
        before_tokens=1000,
        after_tokens=300,
        iteration=1,
        trigger_source="test",
    )
    for index in range(12):
        append_conversation_event(
            tmp_path,
            "session-post-checkpoint",
            f"turn-new-{index}",
            EVENT_USER_MESSAGE,
            status="recorded",
            payload={"content": f"checkpoint 后事件 {index}"},
        )

    assembled = assemble_conversation_context(
        [],
        session_id="session-post-checkpoint",
        current_turn_id="turn-current",
        recent_message_limit=None,
        ledger_events=load_conversation_events(tmp_path, "session-post-checkpoint"),
    )
    contents = "\n".join(str(item.get("content") or "") for item in assembled.history_messages)

    assert "旧请求已经压缩到这里" in contents
    assert "被 checkpoint 覆盖的旧请求" not in contents
    for index in range(12):
        assert f"checkpoint 后事件 {index}" in contents
    assert assembled.omitted_event_count == 0
    assert assembled.checkpoint_event_id


def test_context_assembler_places_checkpoint_messages_at_history_tail(tmp_path):
    """Checkpoint summaries ride at the conversation tail, not the head.

    DeepSeek-style automatic prefix caches match request bytes from the head,
    so a checkpoint message at the head invalidates the whole cached prefix
    each time a new checkpoint lands. The checkpoint message keeps its
    replayed role/content and only its position moves; the legacy duplicated
    front seed ("历史检查点：…") is gone, so the summary is sent exactly once.
    """
    session_id = "session-checkpoint-tail"
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-old",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "被 checkpoint 覆盖的旧请求"},
    )
    append_context_compression_checkpoint(
        tmp_path,
        session_id,
        turn_id="turn-checkpoint",
        current_turn_id="turn-after",
        summary="旧阶段已经压缩为摘要。",
        level="standard",
        reason="context_limit",
        before_tokens=1000,
        after_tokens=300,
        iteration=1,
        trigger_source="test",
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-after",
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={"content": "压缩后请求"},
    )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-after",
        EVENT_ASSISTANT_MESSAGE,
        status="completed",
        payload={"content": "压缩后回答"},
    )
    ledger_events = load_conversation_events(tmp_path, session_id)

    full = assemble_conversation_context(
        [],
        session_id=session_id,
        current_turn_id="turn-current",
        recent_message_limit=None,
        ledger_events=ledger_events,
    )
    assert [(item["role"], item["content"]) for item in full.history_messages] == [
        ("user", "压缩后请求"),
        ("assistant", "压缩后回答"),
        ("assistant", "旧阶段已经压缩为摘要。"),
    ]
    checkpoint_indexes = [
        index
        for index, message in enumerate(full.history_messages)
        if str((message.get("metadata") or {}).get("kind") or "") in {"checkpoint", "compaction_checkpoint"}
    ]
    assert checkpoint_indexes == [len(full.history_messages) - 1]
    assert (
        sum("旧阶段已经压缩为摘要" in str(item.get("content") or "") for item in full.history_messages)
        == 1
    )

    bounded = assemble_conversation_context(
        [],
        session_id=session_id,
        current_turn_id="turn-current",
        recent_message_limit=2,
        ledger_events=ledger_events,
    )
    # Bounded window: the checkpoint falls outside the tail window but the
    # latest checkpoint is still carried (at the tail), replacing the legacy
    # front seed that used to rescue it.
    assert [(item["role"], item["content"]) for item in bounded.history_messages] == [
        ("user", "压缩后请求"),
        ("assistant", "压缩后回答"),
        ("assistant", "旧阶段已经压缩为摘要。"),
    ]
    assert all("历史检查点" not in str(item.get("content") or "") for item in bounded.history_messages)


def test_context_assembler_new_checkpoint_keeps_assembled_prefix_stable(tmp_path):
    """A new checkpoint must not rewrite the already-assembled prefix.

    Re-checkpointing the same covered range with a fresh summary keeps every
    previously assembled message identical (逐条相同) and only appends the new
    checkpoint at the tail, so provider prefix caches survive re-checkpointing
    instead of being cleared by a head-placed checkpoint.
    """
    from core.chat.context_compression_ledger import (
        build_context_compression_checkpoint_payload,
    )

    session_id = "session-checkpoint-prefix"
    covered_events = []
    for index in range(2):
        covered_events.append(
            append_conversation_event(
                tmp_path,
                session_id,
                f"turn-old-{index}",
                EVENT_USER_MESSAGE,
                status="recorded",
                payload={"content": f"被覆盖旧请求 {index}"},
            )
        )
    append_conversation_event(
        tmp_path,
        session_id,
        "turn-checkpoint-a",
        EVENT_COMPACTION_CHECKPOINT,
        status="checkpointed",
        payload=build_context_compression_checkpoint_payload(
            summary="第一版压缩摘要。",
            level="standard",
            reason="context_limit",
            before_tokens=1000,
            after_tokens=300,
            iteration=1,
            trigger_source="test",
            covered_events=covered_events,
        ),
    )
    for index in range(2):
        append_conversation_event(
            tmp_path,
            session_id,
            f"turn-after-{index}",
            EVENT_USER_MESSAGE,
            status="recorded",
            payload={"content": f"checkpoint 后消息 {index}"},
        )

    before = assemble_conversation_context(
        [],
        session_id=session_id,
        current_turn_id="turn-current",
        recent_message_limit=None,
        ledger_events=load_conversation_events(tmp_path, session_id),
    )
    assert [(item["role"], item["content"]) for item in before.history_messages] == [
        ("user", "checkpoint 后消息 0"),
        ("user", "checkpoint 后消息 1"),
        ("assistant", "第一版压缩摘要。"),
    ]

    append_conversation_event(
        tmp_path,
        session_id,
        "turn-checkpoint-b",
        EVENT_COMPACTION_CHECKPOINT,
        status="checkpointed",
        payload=build_context_compression_checkpoint_payload(
            summary="第二版压缩摘要。",
            level="standard",
            reason="context_limit",
            before_tokens=1200,
            after_tokens=320,
            iteration=2,
            trigger_source="test",
            covered_events=covered_events,
        ),
    )

    after = assemble_conversation_context(
        [],
        session_id=session_id,
        current_turn_id="turn-current",
        recent_message_limit=None,
        ledger_events=load_conversation_events(tmp_path, session_id),
    )
    # Every message from the old assembly (before and after the old
    # checkpoint) is still present, identical and in the same order; the new
    # checkpoint only appends fresh bytes at the tail.
    assert after.history_messages[: len(before.history_messages)] == before.history_messages
    assert [(item["role"], item["content"]) for item in after.history_messages] == [
        ("user", "checkpoint 后消息 0"),
        ("user", "checkpoint 后消息 1"),
        ("assistant", "第一版压缩摘要。"),
        ("assistant", "第二版压缩摘要。"),
    ]
    assert after.cacheable_prefix_hash == before.cacheable_prefix_hash
    assert after.checkpoint_event_id != before.checkpoint_event_id


def test_auto_continue_pause_result_preserves_visible_reply_without_internal_prompt():
    result = {
        "status": "completed",
        "outcome": "progress",
        "raw_output": "已经完成读取，下一步准备修改。",
        "tool_call_count": 1,
    }

    paused = session_service._build_auto_continue_paused_result(result, None, 1)

    assert paused["status"] == "needs_continue"
    assert paused["outcome"] == "progress"
    assert paused["raw_output"] == "已经完成读取，下一步准备修改。"
    assert paused["recommended_next_action"] == "继续当前会话目标并汇总已有工具结果。"
    assert paused["metadata"]["internal_auto_continue_blocked"] is True
    assert "继续完成同一个用户目标" not in str(paused)


def test_auto_continue_pause_result_without_visible_reply_needs_continue():
    result = {
        "status": "completed",
        "outcome": "needs_input",
        "tool_call_count": 3,
        "tool_trace": [{"name": "cli_tool", "status": "done", "summary": "read file"}],
    }

    paused = session_service._build_auto_continue_paused_result(result, None, 2)

    assert paused["status"] == "needs_continue"
    assert paused["outcome"] == "progress"
    assert "没有形成最终回答" in paused["raw_output"]
    assert session_service._is_session_turn_terminal(result) is False
    assert session_service._chat_turn_result_status("completed", result, stop_requested=False) == "needs_continue"


def test_session_detail_include_secondary_false_skips_side_lists(tmp_path, monkeypatch):
    from core.web.services.session import projection as session_projection

    conversation = {
        "id": "session-light",
        "conversation_id": "session-light",
        "title": "light",
        "status": "ready",
        "messages": [],
        "last_turn_status": "ready",
        "agent_id": "agent-light",
    }
    summary = {
        "id": "session-light",
        "title": "light",
        "status": "ready",
        "taskSummary": "",
        "lastActive": "",
        "updatedAt": "",
        "currentPhase": "ready",
        "agentId": "agent-light",
    }

    def boom(*_args, **_kwargs):
        raise AssertionError("secondary hydrate should be skipped")

    monkeypatch.setattr(session_service, "_recent_chat_next_state_signal_summaries", boom)
    monkeypatch.setattr(session_service, "list_group_context_events_for_agent", boom)
    monkeypatch.setattr(session_service, "list_agent_inbox_messages_for_agent", boom)
    monkeypatch.setattr(session_service, "_pending_tool_governance_requests_for_session", boom)
    monkeypatch.setattr(session_service, "_session_agent_is_available", lambda _summary: True)
    monkeypatch.setattr(
        session_service,
        "_session_detail_agent_snapshot",
        lambda *_args, **_kwargs: {"toolPolicy": {}, "memoryPolicy": {}},
    )
    monkeypatch.setattr(session_service, "_get_session_turn_control", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_active_chat_turn_work_run_for_session", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_normalize_session_active_task", lambda value: value if isinstance(value, dict) else None)
    monkeypatch.setattr(session_service, "_is_task_tool_backed_active_task", lambda _task: False)
    monkeypatch.setattr(session_service, "_session_detail_window_requested", lambda **_kwargs: False)
    monkeypatch.setattr(session_service, "_messages_with_live_output", lambda *_a, **_k: [])
    monkeypatch.setattr(session_service, "_normalize_messages", lambda *_a, **_k: [])
    monkeypatch.setattr(session_service, "_build_session_context_usage", lambda *_a, **_k: {})
    monkeypatch.setattr(session_service, "_session_last_llm_usage", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_build_session_cache_usage", lambda *_a, **_k: {})
    monkeypatch.setattr(session_service, "_current_session_live_context_composition", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_normalize_session_context_composition", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_current_session_live_llm_payload_trace", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_normalize_session_llm_payload_trace", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_session_last_cache_composition", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_session_ledger_sequence", lambda *_a, **_k: 0)
    monkeypatch.setattr(session_service, "_active_task_to_api", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_visible_session_runtime_notices", lambda *_a, **_k: [])
    monkeypatch.setattr(session_service, "_normalize_session_runtime_notices", lambda *_a, **_k: [])
    monkeypatch.setattr(session_service, "normalize_active_skill_contract", lambda *_a, **_k: {})
    monkeypatch.setattr(session_service, "_normalize_child_handoff_context", lambda *_a, **_k: {})
    monkeypatch.setattr(session_service, "_session_turn_error_to_api", lambda *_a, **_k: {})
    monkeypatch.setattr(session_service, "_current_session_turn_id", lambda *_a, **_k: "")

    detail = session_projection._build_session_detail_from_summary(
        conversation,
        summary,
        hydrate_agent=True,
        include_secondary=False,
    )
    assert detail["secondaryHydrated"] is False
    assert detail["nextStateSignals"] == []
    assert detail["groupContextEvents"] == []
    assert detail["agentInboxMessages"] == []
    assert detail["pendingToolGovernanceRequests"] == []


def test_session_detail_stamps_ledger_before_message_read(monkeypatch):
    """The detail's ledgerSeq is the SSE id cursor and edit-staleness base, so
    it must be snapshotted before the message assembly reads content: journal
    events appended after the snapshot replay on reconnect, while an
    end-of-assembly stamp would mark them seen without delivering them."""

    from core.web.services.session import projection as session_projection

    conversation = {
        "id": "session-light",
        "conversation_id": "session-light",
        "title": "light",
        "status": "ready",
        "messages": [],
        "last_turn_status": "ready",
        "agent_id": "agent-light",
    }
    summary = {
        "id": "session-light",
        "title": "light",
        "status": "ready",
        "taskSummary": "",
        "lastActive": "",
        "updatedAt": "",
        "currentPhase": "ready",
        "agentId": "agent-light",
    }

    def boom(*_args, **_kwargs):
        raise AssertionError("secondary hydrate should be skipped")

    ledger = {"calls": 0}
    message_read_at = {"ledger": None}

    def ledger_sequence(_session_id):
        # The journal watermark advances on every read, like live appends.
        ledger["calls"] += 1
        return ledger["calls"] * 10

    def read_messages(*_args, **_kwargs):
        message_read_at["ledger"] = ledger["calls"] * 10
        return []

    monkeypatch.setattr(session_service, "_recent_chat_next_state_signal_summaries", boom)
    monkeypatch.setattr(session_service, "list_group_context_events_for_agent", boom)
    monkeypatch.setattr(session_service, "list_agent_inbox_messages_for_agent", boom)
    monkeypatch.setattr(session_service, "_pending_tool_governance_requests_for_session", boom)
    monkeypatch.setattr(session_service, "_session_agent_is_available", lambda _summary: True)
    monkeypatch.setattr(
        session_service,
        "_session_detail_agent_snapshot",
        lambda *_args, **_kwargs: {"toolPolicy": {}, "memoryPolicy": {}},
    )
    monkeypatch.setattr(session_service, "_get_session_turn_control", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_active_chat_turn_work_run_for_session", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_normalize_session_active_task", lambda value: value if isinstance(value, dict) else None)
    monkeypatch.setattr(session_service, "_is_task_tool_backed_active_task", lambda _task: False)
    monkeypatch.setattr(session_service, "_session_detail_window_requested", lambda **_kwargs: False)
    monkeypatch.setattr(session_service, "_messages_with_live_output", read_messages)
    monkeypatch.setattr(session_service, "_normalize_messages", lambda *_a, **_k: [])
    monkeypatch.setattr(session_service, "_build_session_context_usage", lambda *_a, **_k: {})
    monkeypatch.setattr(session_service, "_session_last_llm_usage", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_build_session_cache_usage", lambda *_a, **_k: {})
    monkeypatch.setattr(session_service, "_current_session_live_context_composition", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_normalize_session_context_composition", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_current_session_live_llm_payload_trace", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_normalize_session_llm_payload_trace", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_session_last_cache_composition", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_session_ledger_sequence", ledger_sequence)
    monkeypatch.setattr(session_service, "_active_task_to_api", lambda *_a, **_k: None)
    monkeypatch.setattr(session_service, "_visible_session_runtime_notices", lambda *_a, **_k: [])
    monkeypatch.setattr(session_service, "_normalize_session_runtime_notices", lambda *_a, **_k: [])
    monkeypatch.setattr(session_service, "normalize_active_skill_contract", lambda *_a, **_k: {})
    monkeypatch.setattr(session_service, "_normalize_child_handoff_context", lambda *_a, **_k: {})
    monkeypatch.setattr(session_service, "_session_turn_error_to_api", lambda *_a, **_k: {})
    monkeypatch.setattr(session_service, "_current_session_turn_id", lambda *_a, **_k: "")

    detail = session_projection._build_session_detail_from_summary(
        conversation,
        summary,
        hydrate_agent=True,
        include_secondary=False,
    )

    assert detail["ledgerSeq"] == 10
    assert message_read_at["ledger"] is not None
    assert detail["ledgerSeq"] <= message_read_at["ledger"]


def test_terminal_reason_for_turn_maps_canonical_stops():
    assert session_service._terminal_reason_for_turn("completed") == "success"
    assert session_service._terminal_reason_for_turn("failed_runtime") == "failed_runtime"
    assert session_service._terminal_reason_for_turn("failed") == "failed_runtime"
    assert session_service._terminal_reason_for_turn("failed_provider") == "failed_provider"
    assert session_service._terminal_reason_for_turn("needs_continue") == "needs_continue"
    assert session_service._terminal_reason_for_turn("paused_limit") == "paused_limit"
    assert session_service._terminal_reason_for_turn("ready", stop_requested=True) == "stopped_by_user"
    assert session_service._terminal_reason_for_turn(
        "completed",
        result={
            "status": "completed",
            "summary": "后端有 SSE 流式路由，但要确认 LLM 调用本身是否流式。",
            "raw_output": "后端有 SSE 流式路由，但要确认 LLM 调用本身是否流式。",
            "tool_call_count": 8,
            "tool_trace": [{"name": "cli_tool"}],
        },
    ) == "needs_continue"
    assert session_service._terminal_reason_from_conversation(
        {"last_turn_status": "failed", "last_turn_terminal_reason": "failed_runtime"}
    ) == "failed_runtime"
    assert session_service._terminal_reason_from_conversation(
        {"last_turn_status": "ready"}
    ) == "ready"


def test_chat_turn_result_status_main_loop_exception_is_failed_runtime():
    result = {
        "status": "completed",
        "summary": "后端有 SSE 流式路由，但要确认 LLM 调用本身是否流式。",
        "raw_output": "后端有 SSE 流式路由，但要确认 LLM 调用本身是否流式。",
        "tool_call_count": 13,
        "llm_failure": {
            "category": "runtime_error",
            "reason_code": "agent_main_loop_exception",
            "exception_type": "TimeoutExpired",
            "message": "Agent 主循环异常: TimeoutExpired",
        },
        "main_loop_exception": "TimeoutExpired",
    }

    assert (
        session_service._chat_turn_result_status("completed", result, stop_requested=False)
        == "failed_runtime"
    )
    assert (
        session_service._chat_turn_result_status("failed", result, stop_requested=False)
        == "failed_runtime"
    )


def test_chat_turn_result_status_substantive_tool_reply_without_marker_completes():
    visible = (
        "登录校验已经补上会话标识，标题生成失败后下一条用户消息还会再试。"
        "普通对话的收尾写完就结束，不再整段重跑。"
        "相关检查也跟着这条规则走完，列表里能看到这次改动，记录也留好了。"
    )
    result = {
        "status": "completed",
        "summary": visible,
        "raw_output": visible,
        "tool_call_count": 8,
        "tool_trace": [{"name": "cli_tool", "status": "done"}],
    }

    assert len(visible) >= 80
    assert (
        session_service._chat_turn_result_status("completed", result, stop_requested=False)
        == "completed"
    )


def test_chat_turn_result_status_tool_heavy_fragment_without_conclusion_needs_continue():
    result = {
        "status": "completed",
        "summary": "后端有 SSE 流式路由，但要确认 LLM 调用本身是否流式。",
        "raw_output": "后端有 SSE 流式路由，但要确认 LLM 调用本身是否流式。",
        "tool_call_count": 8,
        "tool_trace": [{"name": "cli_tool", "status": "done"}],
    }

    assert (
        session_service._chat_turn_result_status("completed", result, stop_requested=False)
        == "needs_continue"
    )


def test_process_reply_with_blocked_pytest_validation_needs_continue():
    result = {
        "status": "completed",
        "summary": "测试通过。再运行配置相关的测试验证：",
        "raw_output": "测试通过。再运行配置相关的测试验证：",
        "tool_call_count": 20,
        "tool_trace": [
            {
                "name": "apply_diff_edit_tool",
                "args": {"file_path": "config/settings.py"},
                "result_preview": "[编辑] 成功修改 config/settings.py",
            },
            {
                "name": "run_test_for_tool",
                "args": {"source_path": "config/workbench.py"},
                "result_preview": "37 passed in 10.10s",
            },
            {
                "name": "cli_tool",
                "args": {
                    "command": (
                        "python -m pytest tests/test_config.py -x -q "
                        "2>&1 | head -50"
                    )
                },
                "result_preview": (
                    "[跨平台警告] 在 Windows 上检测到 Unix shell 片段: "
                    "python -m pytest tests/test_config.py -x -q 2>&1 | head -50"
                ),
            },
        ],
    }

    assert session_service._is_session_turn_terminal(result) is True
    assert session_service._chat_turn_result_status("completed", result, stop_requested=False) == "needs_continue"


def test_history_search_tool_uses_current_runtime_session(tmp_path, monkeypatch):
    save_chat_state(
        tmp_path,
        build_chat_state(
            [],
            conversation_id="session-tool",
            title="测试会话",
        ),
    )
    _ledger_events_from_messages(
        tmp_path,
        "session-tool",
        [
            {"role": "user", "content": "开始修复上下文"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "name": "cli_tool",
                        "status": "done",
                        "resultPreview": "pytest passed for context pipeline",
                    }
                ],
            },
        ],
    )
    monkeypatch.setattr(conversation_history_tools, "PROJECT_ROOT", tmp_path)

    from core.web.services import agent_directory_service

    with agent_directory_service.active_agent_runtime("agent-a", session_id="session-tool"):
        payload = conversation_history_tools.history_search_tool(query="pytest context", event_type="tool_result")

    data = json.loads(payload)
    assert data[0]["toolName"] == "cli_tool"
    assert "pytest passed" in data[0]["content"]


def test_history_tools_are_registered_for_llm_use():
    names = {tool.name for tool in create_key_tools()}

    assert {
        "history_search_tool",
        "history_fetch_tool",
        "history_timeline_tool",
        "history_checkpoint_tool",
    }.issubset(names)


def test_append_history_checkpoint_projects_visible_marker_without_answer_content(tmp_path, monkeypatch):
    save_chat_state(
        tmp_path,
        build_chat_state(
            [],
            conversation_id="session-checkpoint",
            title="测试会话",
        ),
    )
    _ledger_events_from_messages(tmp_path, "session-checkpoint", [{"role": "user", "content": "旧请求"}])
    monkeypatch.setattr(conversation_history_tools, "PROJECT_ROOT", tmp_path)

    written = conversation_history_tools.append_history_checkpoint(
        session_id="session-checkpoint",
        summary="旧阶段已经归纳为检查点。",
        reason="context_limit",
    )
    payload = conversation_history_tools.load_chat_state(tmp_path)
    events = load_conversation_events(tmp_path, "session-checkpoint")
    checkpoint = events[-1]
    detail_messages = session_service._normalize_messages(
        "session-checkpoint",
        conversation_history_tools._messages_for_session("session-checkpoint"),
    )

    assert written is True
    assert "messages" not in payload["conversations"][0]
    assert checkpoint.event_type == "compaction_checkpoint"
    assert checkpoint.payload["summary"] == "旧阶段已经归纳为检查点。"
    assert detail_messages[0]["role"] == "user"
    assert detail_messages[0]["content"] == "旧请求"
    assert detail_messages[-1]["role"] == "assistant"
    assert "content" not in detail_messages[-1]
    assert detail_messages[-1]["turnItems"][0]["code"] == "context_compression_applied"
    assert detail_messages[-1]["turnItems"][0]["title"] == "上下文已压缩"

    model_messages = conversation_model_messages_from_events(events)
    serialized_model_messages = json.dumps(model_messages, ensure_ascii=False)
    assert "旧阶段已经归纳为检查点" in serialized_model_messages
    assert "context_compression_marker" not in serialized_model_messages
    assert "上下文已压缩" not in serialized_model_messages
    assert "历史检查点" not in serialized_model_messages


@pytest.fixture(autouse=True)
def _offline_context_worker(monkeypatch):
    # Context assembly tests seed scripted sessions, never a live provider.
    monkeypatch.setattr(session_service, "sync_llm_key_env_from_persisted_user_env", lambda **_: {"ok": True})


def test_run_session_turn_seeds_bounded_assembled_history(tmp_path, monkeypatch):
    messages = []
    for index in range(10):
        messages.append({"role": "user", "content": f"历史用户 {index}"})
        messages.append({"role": "assistant", "content": f"历史回答 {index}"})
        append_conversation_event(
            tmp_path,
            "session-run",
            f"turn-{index}",
            EVENT_USER_MESSAGE,
            status="recorded",
            payload={"content": f"历史用户 {index}"},
        )
        append_conversation_event(
            tmp_path,
            "session-run",
            f"turn-{index}",
            EVENT_ASSISTANT_PARTIAL,
            status="completed",
            payload={"content": f"历史回答 {index}"},
        )
    messages.append({"role": "user", "content": "当前请求"})
    save_chat_state(
        tmp_path,
        build_chat_state(messages, conversation_id="session-run", title="测试会话"),
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    captured: dict[str, list[dict[str, str]]] = {}

    class DummyAgent:
        def seed_chat_history(self, seeded_messages):
            captured["history"] = list(seeded_messages)

        def run_single_turn(self, initial_prompt=None, **_kwargs):
            return {
                "status": "completed",
                "summary": "完成",
                "raw_output": "完成",
                "outcome": "done",
            }

    monkeypatch.setattr(session_service, "_create_chat_agent_for_session", lambda *_args, **_kwargs: DummyAgent())

    session_service._run_session_turn(
        {
            "session_id": "session-run",
            "user_message": "当前请求",
            "history_messages": messages,
            "mental_model_enabled": False,
            "active_task": None,
        }
    )

    seeded_contents = [str(item.get("content") or "") for item in captured["history"]]
    # Chat full-history seed keeps the ledger tail without artificial 8-message clipping.
    assert "历史用户 0" in seeded_contents
    assert "历史回答 9" in seeded_contents
    assert "当前请求" not in seeded_contents
    assert len(captured["history"]) >= 10


_HISTORY_IMAGE_ATTACHMENT = {
    "artifactId": "user-image-1.png",
    "filename": "user-image-1.png",
    "kind": "user_image",
    "status": "ready",
    "contentType": "image/png",
}


def _append_history_image_turn(tmp_path, session_id: str, *, turn_id: str = "turn-image") -> None:
    append_conversation_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_USER_MESSAGE,
        status="recorded",
        payload={
            "content": "看看这张图",
            "attachments": [_HISTORY_IMAGE_ATTACHMENT],
        },
    )
    append_conversation_event(
        tmp_path,
        session_id,
        turn_id,
        EVENT_ASSISTANT_PARTIAL,
        status="completed",
        payload={"content": "好的，我看到了。"},
    )


def _seed_history_image_capture(
    tmp_path,
    monkeypatch,
    *,
    session_id: str = "session-history-image",
    supports_image_input: bool | None = True,
):
    """Run one session turn over an image-bearing history; capture the seed."""

    import core.web.services.session.image_attachments as image_attachments_module

    _append_history_image_turn(tmp_path, session_id)
    messages = [{"role": "user", "content": "当前请求"}]
    save_chat_state(
        tmp_path,
        build_chat_state(messages, conversation_id=session_id, title="历史图片测试"),
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        session_service,
        "_session_agent_supports_image_input",
        lambda agent_instance, slot="dialogue": supports_image_input,
    )
    monkeypatch.setattr(
        image_attachments_module,
        "resolve_session_image_attachment_data_url",
        lambda session_id, artifact_id: {
            "artifactId": artifact_id,
            "dataUrl": "data:image/png;base64,aW1hZ2U=",
        },
    )
    captured: dict[str, list] = {}

    class DummyAgent:
        def seed_chat_history(self, seeded_messages):
            captured["history"] = list(seeded_messages)

        def run_single_turn(self, initial_prompt=None, **_kwargs):
            return {
                "status": "completed",
                "summary": "完成",
                "raw_output": "完成",
                "outcome": "done",
            }

    monkeypatch.setattr(
        session_service,
        "_create_chat_agent_for_session",
        lambda *_args, **_kwargs: DummyAgent(),
    )
    session_service._run_session_turn(
        {
            "session_id": session_id,
            "user_message": "当前请求",
            "history_messages": messages,
            "mental_model_enabled": False,
            "active_task": None,
        }
    )
    return captured


def _seeded_image_user_messages(history: list) -> list[dict]:
    return [
        item
        for item in history
        if isinstance(item, dict)
        and item.get("role") == "user"
        and isinstance(item.get("content"), list)
        and any(
            isinstance(block, dict) and block.get("type") == "image_url"
            for block in item["content"]
        )
    ]


def test_run_session_turn_seeds_history_image_as_multimodal_blocks(tmp_path, monkeypatch):
    captured = _seed_history_image_capture(tmp_path, monkeypatch)

    image_messages = _seeded_image_user_messages(captured["history"])
    assert len(image_messages) == 1
    blocks = image_messages[0]["content"]
    text_blocks = [block for block in blocks if block.get("type") == "text"]
    image_blocks = [block for block in blocks if block.get("type") == "image_url"]
    assert len(text_blocks) == 1
    assert "看看这张图" in text_blocks[0]["text"]
    assert image_blocks == [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,aW1hZ2U="}}
    ]


def test_run_session_turn_seeds_history_text_only_when_image_input_unsupported(
    tmp_path, monkeypatch
):
    captured = _seed_history_image_capture(
        tmp_path, monkeypatch, supports_image_input=False
    )

    assert _seeded_image_user_messages(captured["history"]) == []
    seeded_texts = [
        str(item.get("content") or "")
        for item in captured["history"]
        if isinstance(item, dict) and item.get("role") == "user"
    ]
    assert any("看看这张图" in text for text in seeded_texts)


def test_run_session_turn_seed_history_image_resolve_failure_degrades_to_placeholder(
    tmp_path, monkeypatch
):
    import core.web.services.session.image_attachments as image_attachments_module

    def _fail_resolve(session_id, artifact_id):
        raise FileNotFoundError(artifact_id)

    _append_history_image_turn(tmp_path, "session-history-image")
    messages = [{"role": "user", "content": "当前请求"}]
    save_chat_state(
        tmp_path,
        build_chat_state(messages, conversation_id="session-history-image", title="占位测试"),
    )
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        session_service,
        "_session_agent_supports_image_input",
        lambda agent_instance, slot="dialogue": True,
    )
    monkeypatch.setattr(
        image_attachments_module,
        "resolve_session_image_attachment_data_url",
        _fail_resolve,
    )
    captured: dict[str, list] = {}

    class DummyAgent:
        def seed_chat_history(self, seeded_messages):
            captured["history"] = list(seeded_messages)

        def run_single_turn(self, initial_prompt=None, **_kwargs):
            return {
                "status": "completed",
                "summary": "完成",
                "raw_output": "完成",
                "outcome": "done",
            }

    monkeypatch.setattr(
        session_service,
        "_create_chat_agent_for_session",
        lambda *_args, **_kwargs: DummyAgent(),
    )
    session_service._run_session_turn(
        {
            "session_id": "session-history-image",
            "user_message": "当前请求",
            "history_messages": messages,
            "mental_model_enabled": False,
            "active_task": None,
        }
    )

    image_messages = _seeded_image_user_messages(captured["history"])
    assert image_messages == []
    seeded_user_items = [
        item
        for item in captured["history"]
        if isinstance(item, dict)
        and item.get("role") == "user"
        and isinstance(item.get("content"), list)
    ]
    assert len(seeded_user_items) == 1
    block_texts = [block.get("text") for block in seeded_user_items[0]["content"]]
    assert any("看看这张图" in text for text in block_texts if text)
    assert "[图片不可用]" in block_texts


def test_history_image_seed_stays_inside_retained_window(tmp_path, monkeypatch):
    """A turn dropped by the history window contributes no image blocks."""

    import core.web.services.session.image_attachments as image_attachments_module

    _append_history_image_turn(tmp_path, "session-window", turn_id="turn-old-image")
    for index in range(6):
        append_conversation_event(
            tmp_path,
            "session-window",
            f"turn-recent-{index}",
            EVENT_USER_MESSAGE,
            status="recorded",
            payload={"content": f"近期消息 {index}"},
        )
        append_conversation_event(
            tmp_path,
            "session-window",
            f"turn-recent-{index}",
            EVENT_ASSISTANT_PARTIAL,
            status="completed",
            payload={"content": f"近期回答 {index}"},
        )

    monkeypatch.setattr(
        session_service,
        "_session_agent_supports_image_input",
        lambda agent_instance, slot="dialogue": True,
    )
    monkeypatch.setattr(
        image_attachments_module,
        "resolve_session_image_attachment_data_url",
        lambda session_id, artifact_id: {
            "artifactId": artifact_id,
            "dataUrl": "data:image/png;base64,aW1hZ2U=",
        },
    )

    events = [
        event
        for event in load_conversation_events(tmp_path, "session-window")
        if str(getattr(event, "turn_id", "") or "").strip() != "turn-current"
    ]
    assembled = assemble_conversation_context(
        [],
        session_id="session-window",
        current_turn_id="turn-current",
        ledger_events=events,
        recent_message_limit=3,
        enforce_conversation_invariant=False,
    )
    assembled_texts = [str(item.get("content") or "") for item in assembled.history_messages]
    assert all("看看这张图" not in text for text in assembled_texts)

    seeded = session_service._seed_history_messages_with_image_attachments(
        "session-window",
        assembled.history_messages,
        agent_instance=None,
    )
    assert _seeded_image_user_messages(seeded) == []


class TestDynamicContextHashMemo:
    """dynamic_context_hash 身份+追加前缀备忘录：字节等价、前缀变异失效、LRU、monkeypatch 敏感"""

    @staticmethod
    def _messages(*contents: str) -> list[dict]:
        return [{"role": "user", "content": content} for content in contents]

    def test_exact_replay_hits_with_identical_digest(self):
        from core.chat import context_assembler as ca

        messages = self._messages("甲", "乙")
        first = ca._dynamic_context_hash_memoized(messages, session_id="memo-hit-1")
        assert first == ca._hash_messages(messages)
        # 新列表、同消息对象（journal 复用形态）：精确命中必须同值
        second = ca._dynamic_context_hash_memoized(list(messages), session_id="memo-hit-1")
        assert second == first

    def test_prefix_append_is_byte_identical_to_full_hash(self):
        from core.chat import context_assembler as ca

        full_messages = self._messages("甲", "乙", "丙", "丁")
        expected = ca._hash_messages(full_messages)
        seed = ca._dynamic_context_hash_memoized(full_messages[:2], session_id="memo-append-1")
        assert seed == ca._hash_messages(full_messages[:2])
        grown = list(full_messages[:2]) + list(full_messages[2:])  # 共享对象前缀 + 追加
        grown_hash = ca._dynamic_context_hash_memoized(grown, session_id="memo-append-1")
        assert grown_hash == expected, "追加命中必须与全量 join 的 digest 逐位一致"
        # 继续追加同样等价
        grown_more = grown + [{"role": "assistant", "content": "戊"}]
        assert ca._dynamic_context_hash_memoized(
            grown_more, session_id="memo-append-1"
        ) == ca._hash_messages(grown_more)

    def test_prefix_object_replaced_misses_and_recomputes(self):
        from core.chat import context_assembler as ca

        alpha = {"role": "user", "content": "甲"}
        beta = {"role": "user", "content": "乙"}
        first = ca._dynamic_context_hash_memoized([alpha, beta], session_id="memo-rw-1")
        replaced = {"role": "user", "content": "甲改"}  # 前缀对象换新（内容变异形态）
        second = ca._dynamic_context_hash_memoized([replaced, beta], session_id="memo-rw-1")
        assert second == ca._hash_messages([replaced, beta])
        assert second != first

    def test_shrunk_or_reordered_prefix_misses(self):
        from core.chat import context_assembler as ca

        alpha = {"role": "user", "content": "甲"}
        beta = {"role": "user", "content": "乙"}
        gamma = {"role": "user", "content": "丙"}
        ca._dynamic_context_hash_memoized([alpha, beta, gamma], session_id="memo-shrink-1")
        assert ca._dynamic_context_hash_memoized(
            [alpha, beta], session_id="memo-shrink-1"
        ) == ca._hash_messages([alpha, beta])
        assert ca._dynamic_context_hash_memoized(
            [beta, alpha, gamma], session_id="memo-shrink-1"
        ) == ca._hash_messages([beta, alpha, gamma])

    def test_monkeypatched_hash_fn_bypasses_memo(self, monkeypatch):
        from core.chat import context_assembler as ca

        messages = self._messages("patch 敏感")
        scope = "memo-patch-1"
        baseline = ca._dynamic_context_hash_memoized(messages, session_id=scope)
        assert baseline == ca._hash_messages(messages)

        monkeypatch.setattr(ca, "_hash_text", lambda text: "patched-hash")
        assert ca._dynamic_context_hash_memoized(messages, session_id=scope) == "patched-hash", (
            "hash callable 被替换后不得用旧值命中"
        )
        monkeypatch.undo()
        assert ca._dynamic_context_hash_memoized(messages, session_id=scope) == baseline

    def test_lru_eviction_recomputes_byte_identical(self):
        from core.chat import context_assembler as ca

        digests: dict[str, str] = {}
        for index in range(257):  # 超过 _ASSEMBLY_MEMO 默认 256 上限，早期条目被淘汰
            scope = f"memo-lru-{index}"
            digests[scope] = ca._dynamic_context_hash_memoized(
                self._messages(f"内容{index}"), session_id=scope
            )
        assert ca._dynamic_context_hash_memoized(
            self._messages("内容0"), session_id="memo-lru-0"
        ) == digests["memo-lru-0"], "淘汰后重算必须与原值逐位一致"

    def test_assemble_result_hash_matches_full_compute(self):
        """端到端：备忘录路径产出的 dynamic_context_hash 与直算一致。"""
        from core.chat import context_assembler as ca

        messages = self._messages("端到端一", "端到端二")
        assert ca._dynamic_context_hash_memoized(
            list(messages), session_id="memo-e2e-1"
        ) == ca._hash_messages(messages)
