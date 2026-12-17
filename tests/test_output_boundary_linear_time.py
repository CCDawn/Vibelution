from __future__ import annotations

import time

from core.orchestration.output_boundary import (
    sanitize_assistant_thought_delta_text,
    sanitize_assistant_thought_text,
    strip_llm_protocol_artifacts,
)


def test_complete_protocol_pairs_match_legacy_behavior():
    assert (
        strip_llm_protocol_artifacts("前<STATE class='x'>隐藏</state >后")
        == "前后"
    )
    assert (
        strip_llm_protocol_artifacts(
            "A<state>s</state>B<active_components>a</active_components>"
            "C<invoke>i</invoke>D<parameter>p</parameter>E"
        )
        == "ABCDE"
    )
    assert (
        strip_llm_protocol_artifacts(
            'A<invoke name="read_file_tool"><parameter name="path">secret.py</parameter></invoke>B'
        )
        == "AB"
    )
    # A named open tag without its own close is still an unclosed tag for the
    # later truncation stage even when a different close follows it.
    assert strip_llm_protocol_artifacts("pre<state>abc</invoke>post") == "pre"
    assert (
        strip_llm_protocol_artifacts("<foo.tool_call attr=\"1\">hidden</bar:tool_call >tail")
        == "tail"
    )
    assert (
        strip_llm_protocol_artifacts("<foo_tool_call>secret</tool_call \n >tail")
        == "tail"
    )


def test_unclosed_and_stray_protocol_tags_match_legacy_behavior():
    assert (
        strip_llm_protocol_artifacts(
            "pre<states>mid<statefoo>after<statefoo"
        )
        == "premidafter<statefoo"
    )
    assert strip_llm_protocol_artifacts("x<tool_callx>keep</tool_callx>y") == "xkeepy"
    assert strip_llm_protocol_artifacts("keep<foo.tool_call>rest") == "keep"
    assert strip_llm_protocol_artifacts("keep<tool_callx>rest") == "keeprest"


def test_dsml_newline_and_stray_semantics():
    assert (
        strip_llm_protocol_artifacts(
            "前<｜DSML｜parameter>\nleak\n</｜DSML｜parameter>后"
        )
        == "前后"
    )
    # Prefix before DSML cannot cross a newline or a '>'.
    assert (
        strip_llm_protocol_artifacts("a<foo\nDSML>tail")
        == "a<foo\nDSML>tail"
    )
    assert strip_llm_protocol_artifacts("a<foo>DSML>tail") == "a<foo>DSML>tail"
    # Unclosed tag truncation differs by line end: a '>' truncates to end, a
    # non-final newline does not match the unclosed rule but the later stray
    # tag rule can still remove the tag markup across that newline.
    assert strip_llm_protocol_artifacts("keep <foo DSML bar>tail") == "keep"
    assert strip_llm_protocol_artifacts("keep <fooDSML\nbar>tail") == "keep tail"
    assert strip_llm_protocol_artifacts("pre<DSML\nmore>") == "pre"
    # `$` matches before a final newline, so the match excludes that newline.
    assert strip_llm_protocol_artifacts("pre<DSML\n", trim=False) == "pre\n"
    assert strip_llm_protocol_artifacts("pre<DSML\n", trim=True) == "pre"


def test_control_marker_lines_match_legacy_behavior():
    assert strip_llm_protocol_artifacts("a\n  [OUTCOME = done]  \nb") == "a\nb"
    assert strip_llm_protocol_artifacts("[status=ready]\r\nnext") == "next"
    assert (
        strip_llm_protocol_artifacts("a\n[task_outcome=anything with spaces]\nb")
        == "a\nb"
    )
    assert (
        strip_llm_protocol_artifacts("a\n[outcome=done] trailing words\nb")
        == "a\n[outcome=done] trailing words\nb"
    )
    assert (
        strip_llm_protocol_artifacts("a\n[outcome=done\nb")
        == "a\n[outcome=done\nb"
    )
    assert (
        strip_llm_protocol_artifacts(
            "a\n[System: Empty message content sanitized to satisfy protocol]  \r\nb"
        )
        == "a\nb"
    )
    # `\s*` between `System:` and `Empty` may cross a newline.
    assert (
        strip_llm_protocol_artifacts(
            "a\n[SYSTEM:\n Empty message content sanitised to satisfy protocol]\nb"
        )
        == "a\nb"
    )
    assert (
        strip_llm_protocol_artifacts(
            "注意 [System: Empty message content sanitized to satisfy protocol] 不是标记"
        )
        == "注意 [System: Empty message content sanitized to satisfy protocol] 不是标记"
    )
    assert strip_llm_protocol_artifacts("\t[status=ready]") == ""
    assert strip_llm_protocol_artifacts("a\r[outcome=done]\rb") == "a\r[outcome=done]\rb"

    assert strip_llm_protocol_artifacts("a\n  TASK_OUTCOME = Failed  \nb") == "a\nb"
    assert strip_llm_protocol_artifacts("a\nstatus=ready", trim=False) == "a\n"
    assert strip_llm_protocol_artifacts("a\nstatus=ready", trim=True) == "a"
    assert (
        strip_llm_protocol_artifacts("a\nstatus=ready extra\nb")
        == "a\nstatus=ready extra\nb"
    )
    assert strip_llm_protocol_artifacts("status=progress\n") == ""
    assert strip_llm_protocol_artifacts("a\noutcome=done\r\nb") == "a\nb"


def test_triple_newline_collapse_and_trim():
    assert strip_llm_protocol_artifacts("a\n\n\n\nb") == "a\n\nb"
    assert strip_llm_protocol_artifacts("line\n\n\n", trim=False) == "line\n\n"
    assert strip_llm_protocol_artifacts("a\r\n\r\n\r\nb") == "a\r\n\r\n\r\nb"
    assert strip_llm_protocol_artifacts(" 下一步 ", trim=False) == " 下一步 "
    assert strip_llm_protocol_artifacts(" 下一步 ", trim=True) == "下一步"


def test_trailing_partial_protocol_fragments_match_legacy_behavior():
    assert strip_llm_protocol_artifacts("可见文本\n<sta") == "可见文本"
    assert strip_llm_protocol_artifacts("x\n<thinking") == "x"
    assert strip_llm_protocol_artifacts("x\n<DS") == "x\n<DS"
    assert strip_llm_protocol_artifacts("x\n<", trim=False) == "x\n"
    assert strip_llm_protocol_artifacts("x<st<sta") == "x"
    assert strip_llm_protocol_artifacts("x\n<state foo") == "x"
    assert strip_llm_protocol_artifacts("x\n<sta\n", trim=False) == "x\n"
    assert strip_llm_protocol_artifacts("x\n<sta ", trim=False) == "x\n"
    assert strip_llm_protocol_artifacts("x<sta>y") == "x<sta>y"


def test_thought_sanitizer_keeps_body_and_strips_protocol():
    assert sanitize_assistant_thought_text("前<thinking>内部</thinking>后") == "前内部后"
    assert sanitize_assistant_thought_text("正文<state>{}</state><think>x</think>尾") == "正文x尾"
    assert sanitize_assistant_thought_text("text<thi") == "text"
    assert sanitize_assistant_thought_text("text<sta") == "text"
    assert sanitize_assistant_thought_delta_text(" me ") == " me "


_SYNTHETIC_LINES = {
    "brackets": "- [x] done [status = ready] outcome=done -> see <state> & [System: note]\n",
    "state_open": "<state>\n用户在核对状态字段与取值范围，下一步看输出边界。\n",
    "invoke": '<invoke name="tool">\n<parameter name="x">1</parameter>\n',
}


def _synthetic(kind: str, size_kb: int) -> str:
    line = _SYNTHETIC_LINES[kind]
    repeats = size_kb * 1024 // len(line.encode("utf-8")) + 1
    return line * repeats


def test_large_synthetic_protocol_streams_stay_fast():
    # Baseline pathological times on msa2 at 300KB are 5.0s (brackets),
    # 2.5s (state_open) and 7.2s (invoke); limits stay well below 1/10 of each
    # baseline while leaving ~100x headroom over the linear implementation.
    limits = {"brackets": 0.4, "state_open": 0.25, "invoke": 0.5}
    for kind in ("brackets", "state_open", "invoke"):
        text = _synthetic(kind, 300)
        start = time.perf_counter()
        cleaned = sanitize_assistant_thought_text(text)
        elapsed = time.perf_counter() - start
        assert isinstance(cleaned, str)
        assert elapsed < limits[kind], (
            f"{kind} 300KB took {elapsed:.3f}s (limit {limits[kind]:.2f}s)"
        )
    assert strip_llm_protocol_artifacts(_synthetic("brackets", 300)) == (
        "- [x] done [status = ready] outcome=done -> see"
    )
    assert sanitize_assistant_thought_text(_synthetic("state_open", 300)) == ""
    assert sanitize_assistant_thought_text(_synthetic("invoke", 300)) == ""
