"""Regression checks for Markdown source-count validation in team_update."""

from __future__ import annotations

from core.assistant_runtime.team_source_counts import source_count_issue


def _read_receipt(path: str, text: str, *, limit: int | None = None, numbered: bool = True) -> str:
    raw_lines = text.split("\n") if text else []
    total_lines = text.count("\n") + 1
    if limit is not None:
        content = "\n".join(raw_lines[:limit])
    else:
        content = text
    shown = len(content.split("\n")) if content else 0
    end_line = shown
    remaining = max(total_lines - end_line, 0)
    truncated = limit is not None and remaining > 0
    result = [
        f"[文件] {path}",
        f"[编码] utf-8 | [行数] {total_lines}" + (" (已截断)" if truncated else "") + " | [大小] 0.5 KB",
        f"[区间] 第 1-{end_line} 行 | 已显示 {shown} 行 | 剩余 {remaining} 行",
    ]
    if truncated:
        result.append(f"[剩余] 还有 {remaining} 行未显示。")
    result.extend(["", "--- Content ---"])
    if numbered:
        result.extend(f"第 {index:>5} 行 | {line}" for index, line in enumerate(content.split("\n"), 1))
    else:
        result.append(content)
    result.append("--- End ---")
    return "\n".join(result)


def _protocol_document() -> str:
    lines = [
        "# 协议",
        "",
        "第一段正文。",
        "",
        "第二段正文。",
        "",
        "## 目标",
        "",
        "第三段正文。",
        "",
        "第四段正文。",
        "",
        "## 流程",
        "",
        "第五段正文。",
        "",
        "## 记录",
        "",
        "第六段正文。",
        "",
        "第七段正文。",
    ]
    return "\n".join(lines) + "\n"


def _claimed(meta: str, path: str = "C:/foo/protocol.md") -> str:
    return f"【依据】protocol.md：{path}（{meta}）"


def test_reports_phantom_line_and_heading_as_paragraph_mismatch():
    receipt = _read_receipt("C:/foo/protocol.md", _protocol_document())
    issue = source_count_issue(_claimed("22 行，2026-12-20，11 段正文"), [receipt])
    assert issue is not None
    assert set(issue) == {"ok", "status", "correctable", "action", "code", "message"}
    assert issue["ok"] is False
    assert issue["status"] == "blocked"
    assert issue["correctable"] is True
    assert issue["action"] == "team_update"
    assert issue["code"] == "TEAM_UPDATE_SOURCE_COUNT_MISMATCH"
    assert "C:/foo/protocol.md" in issue["message"]
    assert "22 行" in issue["message"] and "21 行" in issue["message"]
    assert "11 段正文" in issue["message"] and "7 段正文" in issue["message"]
    assert "删除" in issue["message"] or "更新" in issue["message"]


def test_accepts_accurate_line_paragraph_heading_and_nonempty_counts():
    receipt = _read_receipt("C:/foo/protocol.md", _protocol_document())
    assert source_count_issue(_claimed("21 行，2026-12-20，7 段正文"), [receipt]) is None
    assert source_count_issue(
        _claimed("21 行，11 个非空行，4 个标题，7 段正文"), [receipt]
    ) is None
    assert source_count_issue(_claimed("正文 7 段，行数 21"), [receipt]) is None


def test_physical_line_counts_are_exact_without_capturing_other_line_wording():
    path = "C:/docs/twenty-two.md"
    receipt = _read_receipt(path, "\n".join(f"第{i}条" for i in range(1, 23)))
    for meta in ("22 物理行", "22 个物理行", "22个物理行", "22 物理行，22 行"):
        assert source_count_issue(_claimed(meta, path), [receipt]) is None
    wrong = source_count_issue(_claimed("23 个物理行", path), [receipt])
    assert wrong is not None
    assert "写的是 23 行" in wrong["message"] and "实际 22 行" in wrong["message"]


def test_physical_line_pattern_ignores_ordinals_approximations_nonempty_and_ranges():
    path = "C:/docs/mixed.md"
    text = "# 标题\n\n" + "\n".join(f"正文{i}" for i in range(1, 21))
    receipt = _read_receipt(path, text)
    for meta in (
        "第 22 物理行",
        "第 22 个物理行",
        "序号 22 物理行",
        "约 22 物理行",
        "至少 22 个物理行",
        "22 个物理行左右",
        "22 物理行以内",
        "第 1-22 行",
        "第 1 至 22 个物理行",
        "1—22 物理行",
    ):
        assert source_count_issue(_claimed(meta, path), [receipt]) is None
    wrong_nonempty = source_count_issue(_claimed("22 个非空行", path), [receipt])
    assert wrong_nonempty is not None
    assert "写的是 22 个非空行" in wrong_nonempty["message"]
    assert "实际 21 个非空行" in wrong_nonempty["message"]


def test_multiline_paragraph_counts_once_and_trailing_newline_is_not_a_line():
    text = (
        "# 标题\n\n"
        "第一段第一行\n第一段第二行\n第一段第三行\n\n"
        "第二段正文\n\n"
        "## 小节\n\n"
        "第三段正文\n"
    )
    receipt = _read_receipt("C:/docs/guide.md", text)
    assert source_count_issue(
        _claimed("11 行，7 个非空行，2 个标题，3 段正文", "C:/docs/guide.md"), [receipt]
    ) is None
    wrong_lines = source_count_issue(_claimed("12 行", "C:/docs/guide.md"), [receipt])
    assert wrong_lines is not None and "实际 11 行" in wrong_lines["message"]
    wrong_body_lines = source_count_issue(
        _claimed("7 段正文", "C:/docs/guide.md"), [receipt]
    )
    assert wrong_body_lines is not None and "实际 3 段正文" in wrong_body_lines["message"]
    wrong_nonempty = source_count_issue(
        _claimed("5 段正文", "C:/docs/guide.md"), [receipt]
    )
    assert wrong_nonempty is not None


def test_current_tool_retains_a_real_final_blank_line(tmp_path):
    from tools.shell_tools import read_file

    path = tmp_path / "source.md"
    path.write_bytes(b"# Title\r\n\r\nText\r\n\r\n")
    for limit in (0, 4):
        receipt = read_file(file_path=str(path), max_lines=limit)
        assert source_count_issue(_claimed("4 行，1 段正文", path.as_posix()), [receipt]) is None
        issue = source_count_issue(_claimed("3 行", path.as_posix()), [receipt])
        assert issue and "实际 4 行" in issue["message"]


def test_ignores_incomplete_or_unusable_receipts():
    text = _protocol_document()
    wrong = _claimed("999 行，999 段正文")
    assert source_count_issue(wrong, []) is None
    assert source_count_issue(wrong, None) is None
    assert source_count_issue(wrong, ["[文件读取] 错误: 权限不足 - C:/foo/protocol.md"]) is None
    assert source_count_issue(wrong, [_read_receipt("C:/foo/protocol.md", text, limit=5)]) is None
    assert source_count_issue(wrong, [_read_receipt("C:/foo/protocol.md", text, numbered=False)]) is None
    incomplete = _read_receipt("C:/foo/protocol.md", text).rsplit("\n--- End ---", 1)[0]
    assert source_count_issue(wrong, [incomplete]) is None
    shifted = _read_receipt("C:/foo/protocol.md", text).replace(
        "[区间] 第 1-22 行", "[区间] 第 2-22 行"
    )
    assert source_count_issue(wrong, [shifted]) is None
    assert source_count_issue(_claimed("999 行", "C:/foo/other.md"), [_read_receipt("C:/foo/protocol.md", text)]) is None


def test_ignores_non_markdown_files_and_non_citation_text():
    py_receipt = _read_receipt("C:/foo/main.py", "print('x')\n")
    assert source_count_issue("【依据】main.py：C:/foo/main.py（999 行，999 段正文）", [py_receipt]) is None
    md_receipt = _read_receipt("C:/foo/protocol.md", _protocol_document())
    assert source_count_issue("普通说明提到 999 行，没有引用文件。", [md_receipt]) is None
    assert source_count_issue("protocol.md 共 21 行，无需括号。", [md_receipt]) is None
    assert source_count_issue(_claimed("2026-12-20"), [md_receipt]) is None
    assert source_count_issue(_claimed("约 22 行，11 段正文左右"), [md_receipt]) is None
    assert source_count_issue(_claimed("第 22 行"), [md_receipt]) is None
    assert source_count_issue(_claimed("21 行，7 行正文"), [md_receipt]) is None


def test_path_variants_html_link_and_multiple_sources():
    text = _protocol_document()
    receipt = _read_receipt("C:/foo/protocol.md", text)
    assert source_count_issue(_claimed("22 行", "C:\\foo\\protocol.md"), [receipt]) is not None
    assert source_count_issue(_claimed("22 行", "protocol.md"), [receipt]) is not None
    another = _read_receipt("D:/other/protocol.md", "different\n")
    assert source_count_issue(_claimed("22 行", "protocol.md"), [receipt, another]) is None
    assert source_count_issue(
        "【依据】[protocol.md](C:/foo/protocol.md)（22 行，11 段正文）", [receipt]
    ) is not None
    rules_text = "# 规则\n\n唯一正文。\n"
    rules_receipt = _read_receipt("C:/repo/docs/规则.md", rules_text)
    description = (
        "【依据】protocol.md：C:/foo/protocol.md（21 行，7 段正文）；"
        "【依据】规则.md：docs/规则.md（9 行）"
    )
    issue = source_count_issue(description, [receipt, rules_receipt])
    assert issue is not None
    assert "docs/规则.md" in issue["message"]
    assert "9 行" in issue["message"] and "实际 3 行" in issue["message"]


def test_fenced_heading_like_line_is_body_not_heading():
    text = "# 标题\n\n```python\n# 注释\nprint(1)\n```\n\n正文\n"
    receipt = _read_receipt("C:/foo/code.md", text)
    assert source_count_issue(
        _claimed("8 行，6 个非空行，1 个标题，2 段正文", "C:/foo/code.md"), [receipt]
    ) is None
    wrong = source_count_issue(_claimed("2 个标题", "C:/foo/code.md"), [receipt])
    assert wrong is not None and "实际 1 个标题" in wrong["message"]
