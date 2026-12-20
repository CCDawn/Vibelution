"""Regression tests for physical line accounting in read_file."""

from __future__ import annotations

import pytest

from tools.shell_tools import read_file


def _content_rows(result: str) -> list[str]:
    lines = result.splitlines()
    content_start = lines.index("--- Content ---")
    content_end = lines.index("--- End ---", content_start + 1)
    return lines[content_start + 1:content_end]


def _row_text(row: str) -> str:
    return row.split(" | ", 1)[1]


def _assert_receipt(
    result: str,
    *,
    total: int,
    start: int,
    end: int,
    shown: int,
    remaining: int,
    truncated: bool = False,
) -> list[str]:
    header = f"[编码] utf-8 | [行数] {total}"
    header += " (已截断)" if truncated else ""
    receipt_lines = result.splitlines()
    assert receipt_lines[1].startswith(header + " | [大小] ")
    assert receipt_lines[1].endswith(" | [行数口径] 物理行")
    assert (
        f"[区间] 第 {start}-{end} 行 | 已显示 {shown} 行 | 剩余 {remaining} 行"
        in result
    )
    rows = _content_rows(result)
    assert len(rows) == shown
    return rows


@pytest.mark.parametrize("max_lines", [None, 0])
def test_full_read_does_not_turn_trailing_newline_into_a_line(tmp_path, max_lines):
    path = tmp_path / "twenty-one-lines.txt"
    path.write_bytes(
        "".join(f"line {index}\n" for index in range(1, 22)).encode("utf-8")
    )

    result = read_file(file_path=str(path), max_lines=max_lines, offset=0)

    rows = _assert_receipt(
        result,
        total=21,
        start=1,
        end=21,
        shown=21,
        remaining=0,
    )
    assert rows[0] == f"第 {1:>5} 行 | line 1"
    assert rows[-1] == f"第 {21:>5} 行 | line 21"
    assert "第    22 行" not in result
    assert "[剩余]" not in result


@pytest.mark.parametrize("max_lines", [None, 0, 1])
@pytest.mark.parametrize("offset", [0, 2])
def test_empty_file_reports_no_physical_lines(tmp_path, max_lines, offset):
    path = tmp_path / "empty.txt"
    path.write_bytes(b"")

    result = read_file(file_path=str(path), max_lines=max_lines, offset=offset)

    rows = _assert_receipt(
        result,
        total=0,
        start=0,
        end=0,
        shown=0,
        remaining=0,
    )
    assert rows == []
    assert "[剩余]" not in result


@pytest.mark.parametrize(
    ("raw_bytes", "expected_lines"),
    [
        (b"alpha\r\nbeta\r\ngamma\r\n", ["alpha", "beta", "gamma"]),
        (b"alpha\n\nbeta\n\n", ["alpha", "", "beta", ""]),
        (b"\n", [""]),
        (b"alpha\nbeta\ngamma", ["alpha", "beta", "gamma"]),
    ],
    ids=[
        "crlf-with-trailing-newline",
        "real-blank-lines-with-trailing-newline",
        "single-blank-line",
        "without-trailing-newline",
    ],
)
def test_full_and_single_line_pagination_agree_on_physical_lines(
    tmp_path, raw_bytes, expected_lines
):
    path = tmp_path / "physical-lines.txt"
    path.write_bytes(raw_bytes)
    total = len(expected_lines)

    full = read_file(file_path=str(path), max_lines=0, offset=0)
    full_rows = _assert_receipt(
        full,
        total=total,
        start=1,
        end=total,
        shown=total,
        remaining=0,
    )
    assert [_row_text(row) for row in full_rows] == expected_lines

    paged_lines: list[str] = []
    for offset, expected in enumerate(expected_lines):
        remaining = total - offset - 1
        page = read_file(file_path=str(path), max_lines=1, offset=offset)
        rows = _assert_receipt(
            page,
            total=total,
            start=offset + 1,
            end=offset + 1,
            shown=1,
            remaining=remaining,
            truncated=remaining > 0,
        )
        assert _row_text(rows[0]) == expected
        assert (f"[剩余] 还有 {remaining} 行未显示。" in page) is (remaining > 0)
        paged_lines.append(_row_text(rows[0]))

    assert paged_lines == expected_lines


def test_pagination_preserves_offset_and_truncation_semantics(tmp_path):
    path = tmp_path / "pagination.txt"
    path.write_bytes(
        "".join(f"line {index}\n" for index in range(1, 22)).encode("utf-8")
    )

    first = read_file(file_path=str(path), max_lines=5, offset=3)
    first_rows = _assert_receipt(
        first,
        total=21,
        start=4,
        end=8,
        shown=5,
        remaining=13,
        truncated=True,
    )
    assert [_row_text(row) for row in first_rows] == [
        f"line {index}" for index in range(4, 9)
    ]
    assert "[剩余] 还有 13 行未显示。" in first

    last = read_file(file_path=str(path), max_lines=5, offset=18)
    last_rows = _assert_receipt(
        last,
        total=21,
        start=19,
        end=21,
        shown=3,
        remaining=0,
    )
    assert [_row_text(row) for row in last_rows] == [
        f"line {index}" for index in range(19, 22)
    ]
    assert "[剩余]" not in last

    exact_page = read_file(file_path=str(path), max_lines=21, offset=0)
    _assert_receipt(
        exact_page,
        total=21,
        start=1,
        end=21,
        shown=21,
        remaining=0,
    )
    assert "[剩余]" not in exact_page


@pytest.mark.parametrize("max_lines", [None, 0, 1, 5])
@pytest.mark.parametrize("offset", [3, 99])
def test_read_at_or_past_eof_reports_actual_total_and_zero_range(
    tmp_path, max_lines, offset
):
    path = tmp_path / "eof.txt"
    path.write_bytes(b"line 1\nline 2\nline 3\n")

    result = read_file(file_path=str(path), max_lines=max_lines, offset=offset)

    rows = _assert_receipt(
        result,
        total=3,
        start=0,
        end=0,
        shown=0,
        remaining=0,
    )
    assert rows == []
    assert "[剩余]" not in result


def test_full_read_counts_only_successfully_skipped_lines(tmp_path):
    path = tmp_path / "full-offset.txt"
    path.write_bytes(b"line 1\nline 2\nline 3\n")

    result = read_file(file_path=str(path), max_lines=0, offset=1)

    rows = _assert_receipt(
        result,
        total=3,
        start=2,
        end=3,
        shown=2,
        remaining=0,
    )
    assert rows == [f"第 {2:>5} 行 | line 2", f"第 {3:>5} 行 | line 3"]


@pytest.mark.parametrize("max_lines", [None, 0, 1])
def test_negative_offset_keeps_read_from_start_convention(tmp_path, max_lines):
    path = tmp_path / "negative-offset.txt"
    path.write_bytes(b"line 1\nline 2\nline 3\n")

    from_start = read_file(file_path=str(path), max_lines=max_lines, offset=0)
    negative = read_file(file_path=str(path), max_lines=max_lines, offset=-2)

    assert negative == from_start
