from __future__ import annotations

import json
from types import SimpleNamespace

from core.orchestration.output_boundary import (
    sanitize_assistant_thought_delta_text,
    sanitize_assistant_thought_text,
    sanitize_assistant_visible_delta_text,
    sanitize_assistant_visible_text,
    strip_llm_protocol_artifacts,
)


def test_strip_llm_protocol_artifacts_removes_standalone_bracket_control_markers():
    raw = "已经完成项目审查。\n[outcome=done]\n[task_outcome=success]\n[status=ready]\n下一步可以提交。"

    cleaned = strip_llm_protocol_artifacts(raw)

    assert cleaned == "已经完成项目审查。\n下一步可以提交。"


def test_strip_llm_protocol_artifacts_removes_standalone_bare_control_markers():
    raw = "已经完成项目审查。\noutcome=done\ntask_outcome=success\nstatus=ready\n下一步可以提交。"

    cleaned = strip_llm_protocol_artifacts(raw)

    assert cleaned == "已经完成项目审查。\n下一步可以提交。"


def test_strip_llm_protocol_artifacts_removes_lone_bare_done_marker():
    assert strip_llm_protocol_artifacts("outcome=done") == ""


def test_strip_llm_protocol_artifacts_keeps_bracket_markers_inside_normal_text():
    raw = "请在文档中说明 [status=ready] 是一个历史日志样例。"

    cleaned = strip_llm_protocol_artifacts(raw)

    assert cleaned == raw


def test_strip_llm_protocol_artifacts_removes_litellm_empty_content_placeholder():
    raw = "[System: Empty message content sanitised to satisfy protocol]"

    cleaned = strip_llm_protocol_artifacts(raw)

    assert cleaned == ""


def test_strip_llm_protocol_artifacts_removes_litellm_placeholder_line_only():
    raw = "已读取文件。\n[System: Empty message content sanitized to satisfy protocol]\n请发送“继续”汇总。"

    cleaned = strip_llm_protocol_artifacts(raw)

    assert cleaned == "已读取文件。\n请发送“继续”汇总。"


def test_sanitize_assistant_visible_text_removes_think_and_protocol_markers_together():
    raw = "<think>内部推理</think>\n用户可见回答。\n[outcome=done]\n<state>{}</state>"

    cleaned = sanitize_assistant_visible_text(raw)

    assert cleaned == "用户可见回答。"


def test_sanitize_assistant_thought_delta_preserves_token_boundary_spaces():
    assert sanitize_assistant_thought_delta_text(" me") == " me"
    assert sanitize_assistant_thought_delta_text(" check ") == " check "
    assert sanitize_assistant_thought_text(" me ") == "me"


def test_sanitize_assistant_visible_delta_preserves_token_boundary_spaces():
    assert sanitize_assistant_visible_delta_text(" 下一步") == " 下一步"
    assert sanitize_assistant_visible_text(" 下一步 ") == "下一步"


def test_strip_llm_protocol_artifacts_removes_invoke_tool_call_and_dsml_blocks():
    raw = (
        "先读取文件。\n"
        '<invoke name="read_file_tool"><parameter name="path">secret.py</parameter></invoke>\n'
        '<tool_call>{"name":"hidden_tool"}</tool_call>\n'
        "<｜DSML｜parameter>leak</｜DSML｜parameter>\n"
        "然后继续。"
    )
    cleaned = strip_llm_protocol_artifacts(raw)
    assert cleaned == "先读取文件。\n\n然后继续。"
    assert "secret.py" not in cleaned
    assert "hidden_tool" not in cleaned


def test_strip_llm_protocol_artifacts_removes_trailing_partial_protocol_tags():
    assert strip_llm_protocol_artifacts("可见文本\n<sta") == "可见文本"
    assert strip_llm_protocol_artifacts('可见文本\n<invoke name="read_file_tool"') == "可见文本"


def test_strip_llm_protocol_artifacts_keeps_non_protocol_trailing_angle_brackets():
    assert strip_llm_protocol_artifacts("see the <stack") == "see the <stack"
    assert strip_llm_protocol_artifacts("open the <parser") == "open the <parser"
    assert strip_llm_protocol_artifacts("click the <toolbar") == "click the <toolbar"


def test_sanitize_assistant_visible_text_removes_complete_think_blocks():
    assert sanitize_assistant_visible_text("<think>内部推理</think>可见") == "可见"
    assert sanitize_assistant_visible_text("<thinking>内部推理</thinking>可见") == "可见"


def test_sanitize_assistant_visible_text_mismatched_close_keeps_following_answer():
    # Defect-④ family: a think block closed by a foreign tag ends at that
    # close instead of swallowing every following answer character.
    assert (
        sanitize_assistant_visible_text("<think>内部推理</summary>这是可见答案")
        == "这是可见答案"
    )
    assert sanitize_assistant_visible_text("<think></summary>可见答案") == "可见答案"
    assert sanitize_assistant_visible_delta_text("<think>x</summary>答案") == "答案"


def test_sanitize_assistant_visible_text_unclosed_think_follows_extractor_gate():
    # Long unclosed body opening at the front: genuine truncated reasoning
    # envelope, still hidden (conservative extractor thresholds).
    long_body = "截断的真实思考内容。" * 30
    assert sanitize_assistant_visible_text(f"<think>{long_body}") == ""
    # Short unclosed body is prose, not an envelope: only the stray tag is
    # dropped and the following text stays visible.
    assert sanitize_assistant_visible_text("<think>内部推理") == "内部推理"
    assert (
        sanitize_assistant_visible_text("顺便看看 <think> 这个标签写法")
        == "顺便看看  这个标签写法"
    )
    # Mid-text unclosed body beyond the conservative open-ratio gate is prose.
    filler = "开头解释。" * 100
    body = "截断的真实思考内容。" * 30
    assert sanitize_assistant_visible_text(f"{filler}<think>{body}") == filler + body


def test_sanitize_coerces_bytes_mapping_chunks_and_false_trim():
    raw = "<think>内部推理</think>可见回答。\n<state>{}</state>\n[outcome=done]"
    assert sanitize_assistant_visible_text(raw.encode("utf-8")) == "可见回答。"
    assert sanitize_assistant_visible_text({"content": raw}) == "可见回答。"
    assert sanitize_assistant_visible_text({"visibleText": "可见回答。\n<state>{}</state>"}) == "可见回答。"
    assert sanitize_assistant_visible_text(SimpleNamespace(content=raw)) == "可见回答。"
    assert sanitize_assistant_visible_text(["可见", "<state>leak</state>", "回答"]) == "可见回答"
    assert "b'" not in sanitize_assistant_visible_text(b"visible")
    assert strip_llm_protocol_artifacts({"role": "assistant"}) == ""
    assert strip_llm_protocol_artifacts(" 下一步 ", trim="false") == " 下一步 "
    assert strip_llm_protocol_artifacts(" 下一步 ", trim=b"false") == " 下一步 "
    assert strip_llm_protocol_artifacts(" 下一步 ", trim="true") == "下一步"


def test_sanitize_unwraps_json_message_envelopes_and_keeps_literal_json():
    raw = "可见回答。\n<state>{}</state>\n[outcome=done]"
    assert sanitize_assistant_visible_text('{"content": %s}' % json.dumps(raw)) == "可见回答。"
    assert sanitize_assistant_visible_text(
        {"messages": [{"content": raw}, {"content": "<state>leak</state>"}]}
    ) == "可见回答。"
    assert sanitize_assistant_visible_text(
        {"parts": [{"text": "可见"}, {"text": "<state>leak</state>回答"}]}
    ) == "可见回答"
    assert sanitize_assistant_visible_text(
        bytearray(('["可见", "<state>leak</state>", "回答"]').encode("utf-8"))
    ) == "可见回答"
    assert sanitize_assistant_visible_text('{"ok": true}') == '{"ok": true}'
    assert strip_llm_protocol_artifacts(" 下一步 ", trim=True) == "下一步"


def test_plain_stream_skips_protocol_regex_without_skipping_control_lines(monkeypatch):
    from core.orchestration import output_boundary

    original = output_boundary.re.sub
    scans = []

    def traced(pattern, *args, **kwargs):
        scans.append(pattern)
        return original(pattern, *args, **kwargs)

    monkeypatch.setattr(output_boundary.re, "sub", traced)
    plain = " 还在计算中。 " * 1024
    assert strip_llm_protocol_artifacts(plain, trim=False) == plain
    assert not scans
    assert strip_llm_protocol_artifacts("a\nstatus=ready\nb") == "a\nb"
    assert strip_llm_protocol_artifacts("[outcome=done]\nb") == "b"
    assert strip_llm_protocol_artifacts("a\n\n\nb") == "a\n\nb"
    assert strip_llm_protocol_artifacts("b<tool_call>private</tool_call>") == "b"


def test_serialized_record_array_is_not_a_chat_envelope():
    text = '[{"id": "a", "pass": true}, {"id": "b", "pass": false}]'
    assert sanitize_assistant_visible_text(text) == text
    assert sanitize_assistant_visible_text('[{"content":"one"},{"text":"two"}]') == "onetwo"
    assert sanitize_assistant_visible_text('[{"id":1,"evidence":"<think>secret</think>ok"}]') == '[{"id":1,"evidence":"ok"}]'


def test_serialized_transport_records_are_not_promoted_to_answers():
    assert not sanitize_assistant_visible_text('[{"role":"assistant","tool_calls":[]}]')
    assert not sanitize_assistant_visible_text('[{"reasoning_content":"private"}]')
    assert sanitize_assistant_visible_text('[{"content":"safe"},{"unexpected":"private"}]') == "safe"
