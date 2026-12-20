from core.web.services.conversation_timeline_service import build_conversation_timeline_items


def test_cli_tool_groups_keep_command_title():
    items = build_conversation_timeline_items(
        message_id="message-cli-group",
        feedback_events=[
            {
                "sequence": 1,
                "kind": "tool",
                "status": "done",
                "name": "cli_tool",
                "summary": "运行 pytest",
            },
            {
                "sequence": 2,
                "kind": "tool",
                "status": "done",
                "name": "cli_tool",
                "summary": "运行 npm build",
            },
        ],
        include_assistant_text=False,
        lang="zh",
    )

    assert items == [
        {
            "id": "message-cli-group-timeline-command-group-1-2",
            "kind": "command_group",
            "status": "completed",
            "title": "已运行 2 条命令",
            "summary": "运行 pytest；运行 npm build",
            "sourceOperationIds": [
                "message-cli-group-feedback-1",
                "message-cli-group-feedback-2",
            ],
            "operationIds": [
                "message-cli-group-feedback-1",
                "message-cli-group-feedback-2",
            ],
        }
    ]


def test_search_and_read_tool_groups_use_tool_title_not_command_title():
    items = build_conversation_timeline_items(
        message_id="message-tool-group",
        feedback_events=[
            {
                "sequence": 1,
                "kind": "tool",
                "status": "done",
                "name": "grep_search_tool",
                "summary": "搜索 timeline 标题",
            },
            {
                "sequence": 2,
                "kind": "tool",
                "status": "done",
                "name": "read_file_tool",
                "summary": "读取 timeline 实现",
            },
        ],
        include_assistant_text=False,
        lang="zh",
    )

    assert items[0]["kind"] == "command_group"
    assert items[0]["status"] == "completed"
    assert items[0]["title"] == "已执行 2 项工具"
    assert "命令" not in items[0]["title"]


def test_running_non_shell_tool_groups_use_running_tool_title():
    items = build_conversation_timeline_items(
        message_id="message-running-tool-group",
        feedback_events=[
            {
                "sequence": 1,
                "kind": "tool",
                "status": "done",
                "name": "grep_search_tool",
                "summary": "搜索入口",
            },
            {
                "sequence": 2,
                "kind": "tool",
                "status": "running",
                "name": "read_file_tool",
                "summary": "读取文件",
            },
        ],
        include_assistant_text=False,
        lang="zh",
    )

    assert items[0]["kind"] == "command_group"
    assert items[0]["status"] == "running"
    assert items[0]["title"] == "正在执行 2 项工具"


def test_transport_degraded_and_recovered_statuses_remain_in_timeline():
    degraded = build_conversation_timeline_items(
        message_id="message-transport",
        feedback_events=[
            {
                "sequence": 1,
                "kind": "status",
                "status": "degraded",
                "name": "model_transport",
                "summary": "WebSocket 暂时不可用，正在切换到 HTTP。",
                "error": "no available account",
            }
        ],
        include_assistant_text=False,
        lang="zh",
    )
    recovered = build_conversation_timeline_items(
        message_id="message-transport",
        feedback_events=[
            {
                "sequence": 1,
                "kind": "status",
                "status": "recovered",
                "name": "model_transport",
                "summary": "连接已恢复。",
            }
        ],
        include_assistant_text=False,
        lang="zh",
    )

    assert degraded[0]["status"] == "degraded"
    assert recovered[0]["status"] == "recovered"


def test_merged_thought_reflects_latest_status_so_finished_thinking_collapses():
    """A thought committed in_progress then done must merge as completed.

    The reasoning lane commits one segment more than once while it streams, so
    the merge decides what the transcript shows. It used to OR `defaultExpanded`
    and latch `status="running"`, which meant a finished thought never reported
    the collapsed default and stayed expanded for the rest of the session.
    """
    items = build_conversation_timeline_items(
        message_id="message-thought-merge",
        feedback_events=[
            {"kind": "thought", "status": "running", "sequence": 1, "summary": "先确认来源路径。"},
            {"kind": "thought", "status": "completed", "sequence": 2, "summary": "再看函数体。"},
        ],
        include_assistant_text=False,
        lang="zh",
    )

    thought = next(item for item in items if item["kind"] == "thought")
    assert thought["status"] == "completed"
    assert thought["defaultExpanded"] is False
    assert "先确认来源路径。" in thought["text"]
    assert "再看函数体。" in thought["text"]


def test_running_thought_keeps_the_expanded_default_while_it_streams():
    items = build_conversation_timeline_items(
        message_id="message-thought-live",
        feedback_events=[
            {"kind": "thought", "status": "running", "sequence": 1, "summary": "仍在推理。"},
        ],
        include_assistant_text=False,
        lang="zh",
    )

    thought = next(item for item in items if item["kind"] == "thought")
    assert thought["status"] == "running"
    assert thought["defaultExpanded"] is True


def test_assistant_text_timeline_items_keep_the_author_phase():
    items = build_conversation_timeline_items(
        message_id="message-commentary-phase",
        feedback_events=[
            {
                "kind": "assistant_text",
                "status": "done",
                "sequence": 1,
                "content": "先看配置，再动手。",
                "phase": "commentary",
            },
            {
                "kind": "assistant_text",
                "status": "done",
                "sequence": 2,
                "content": "已经核对完成。",
                "phase": "final_answer",
            },
        ],
        include_assistant_text=True,
        content="",
        lang="zh",
    )

    commentary = next(item for item in items if item["text"] == "先看配置，再动手。")
    final_answer = next(item for item in items if item["text"] == "已经核对完成。")
    assert commentary["kind"] == "assistant_text"
    assert commentary["phase"] == "commentary"
    assert final_answer["phase"] == "final_answer"


def test_trailing_assistant_content_is_marked_as_final_answer():
    items = build_conversation_timeline_items(
        message_id="message-final-content",
        feedback_events=[],
        include_assistant_text=True,
        content="结论在此。",
        lang="zh",
    )

    assert items[-1]["kind"] == "assistant_text"
    assert items[-1]["phase"] == "final_answer"
    assert items[-1]["text"] == "结论在此。"


def test_legacy_feedback_stays_in_sequence_before_a_separate_answer():
    from core.web.services import session_service

    items = session_service._build_message_timeline_items(
        message_id="legacy",
        feedback_events=[
            {"kind": "thought", "content": "checking", "sequence": 2},
            {"kind": "assistant_text", "content": "working", "sequence": 1},
        ],
        content="finished",
        include_assistant_text=True,
        lang="en",
    )
    assert [(item["kind"], item.get("phase")) for item in items] == [
        ("assistant_text", "interim"), ("thought", None), ("assistant_text", "final_answer"),
    ]
