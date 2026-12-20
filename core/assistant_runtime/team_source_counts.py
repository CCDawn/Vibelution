"""Check explicit source counts in team descriptions against full read receipts.

The check is deliberately narrow and pure: it only compares counts written
immediately after a Markdown path against complete, line-numbered,
non-truncated ``read_file_tool`` output for that same path.  It never reads a
file from disk and returns ``None`` whenever the receipt is incomplete or the
claim cannot be compared reliably.
"""

from __future__ import annotations

import re
from typing import Any


ISSUE_CODE = "TEAM_UPDATE_SOURCE_COUNT_MISMATCH"

_META_RE = re.compile(r"（([^（）\n]{1,500})）|\(([^()\n]{1,500})\)")

_SEGMENT = r"[A-Za-z0-9_.\-\u4e00-\u9fff]+"
_BARE_MD_PATH_RE = re.compile(
    rf"(?<![A-Za-z0-9_.\-])(?:[A-Za-z]:[\\/]|~/|/)(?:{_SEGMENT}[\\/])*{_SEGMENT}\.(?:md|markdown)(?![A-Za-z0-9_.\-])"
    rf"|(?<![A-Za-z0-9_.\-\u4e00-\u9fff])(?:\.{{1,2}}[\\/])?(?:{_SEGMENT}[\\/])*{_SEGMENT}\.(?:md|markdown)(?![A-Za-z0-9_.\-])",
    re.IGNORECASE,
)
_QUOTED_PATH_RE = re.compile(
    r"(?:`([^`\n]{1,320})`|「([^」\n]{1,320})」|“([^”\n]{1,320})”|\"([^\"\n]{1,320})\"|'([^'\n]{1,320})')"
    r"\s*[：:]?\s*$"
)
_MD_LINK_TAIL_RE = re.compile(
    r"\]\(\s*([^()\s]{1,320}?\.(?:md|markdown))\s*\)\s*$", re.IGNORECASE
)
_PATH_TAIL_RE = re.compile(r"^[`\"'”’」』\]]?\s*[：:]?\s*$")

_CLAIM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("lines", re.compile(r"(?<!第)(\d+)\s*个?\s*(?:物理)?行(?!数|号)")),
    ("lines", re.compile(r"行数\s*(?:共|合计|为|是|[:：=])?\s*(\d+)")),
    ("paragraphs", re.compile(r"(\d+)\s*段(?:正文|文字)")),
    ("paragraphs", re.compile(r"正文\s*(?:共|合计|为|是|[:：=])?\s*(\d+)\s*段")),
    ("paragraphs", re.compile(r"(\d+)\s*个?(?:正文段落|段落正文|正文段)")),
    ("headings", re.compile(r"(\d+)\s*个?(?:小)?标题")),
    ("headings", re.compile(r"(?:小)?标题(?:数)?\s*(?:共|合计|为|是|[:：=])?\s*(\d+)\s*个?")),
    ("nonempty", re.compile(r"(\d+)\s*个?\s*非空(?:物理)?行")),
    ("nonempty", re.compile(r"非空(?:物理)?行(?:数)?\s*(?:共|合计|为|是|[:：=])?\s*(\d+)\s*(?:个|行)?")),
)
_INEXACT_BEFORE_RE = re.compile(
    r"(?:约|大约|约莫|大概|近|将近|接近|超过|至少|最多|不少于|不超过|不足|多于|少于|以上|以下|"
    r"~|～|≈|≥|≤|>|<|＞|＜|\+|\-|—|–|至|到)\s*$"
)
_INEXACT_AFTER_RE = re.compile(
    r"^\s*(?:左右|上下|余|多|以上|以下|以内|之内|\+|＋|~|～|≈|至|到|-|—|–)\s*(?:\d|[行段个])?"
)

_CLAIM_UNITS = {
    "lines": " 行",
    "paragraphs": " 段正文",
    "headings": " 个标题",
    "nonempty": " 个非空行",
}

_ATX_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?!#)(?:[ \t].*)?$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_THEMATIC_BREAK_RE = re.compile(
    r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$"
)
_NUMBERED_LINE_RE = re.compile(r"^第\s+(\d+)\s+行 \| ?(.*)$")
_INTERVAL_RE = re.compile(
    r"^\[区间\]\s*第\s*(\d+)\s*-\s*(\d+)\s*行\s*\|\s*已显示\s*(\d+)\s*行\s*\|\s*剩余\s*(\d+)\s*行\s*$"
)


def _bounded(value: str, limit: int = 180) -> str:
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _is_markdown_path(path: str) -> bool:
    text = str(path or "").strip().strip("`\"'“”‘’「」『』")
    if not text or "://" in text:
        return False
    return text.casefold().endswith((".md", ".markdown"))


def _extract_adjacent_path(prefix: str) -> str | None:
    tail = prefix[-600:]
    link = _MD_LINK_TAIL_RE.search(tail)
    if link:
        return link.group(1).strip()
    quoted = _QUOTED_PATH_RE.search(tail)
    if quoted:
        candidate = next((g for g in quoted.groups() if g is not None), "").strip()
        if _is_markdown_path(candidate):
            return candidate
    matches: list[tuple[int, str]] = []
    for match in _BARE_MD_PATH_RE.finditer(tail):
        if _PATH_TAIL_RE.match(tail[match.end():]):
            matches.append((match.end(), match.group(0)))
    if not matches:
        return None
    matches.sort(key=lambda item: item[0])
    return matches[-1][1]


def _extract_claims(meta: str) -> list[tuple[str, int]]:
    claims: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for kind, pattern in _CLAIM_PATTERNS:
        for match in pattern.finditer(meta):
            before = meta[: match.start()]
            after = meta[match.end():]
            if kind == "lines" and (
                re.search(r"(?:第|序号|编号|行号)\s*(?:为|是|[：:=])?\s*$", before)
                or re.search(r"(?:非空|空白|空)行\s*$", before)
                or re.search(r"(?:正文|标题|代码|注释)\s*$", before)
                or re.match(r"\s*(?:正文|标题|代码|注释)", after)
            ):
                continue
            if _INEXACT_BEFORE_RE.search(before) or _INEXACT_AFTER_RE.match(after):
                continue
            item = (kind, int(match.group(1)))
            if item not in seen:
                seen.add(item)
                claims.append(item)
    return claims


def _markdown_stats(lines: list[str]) -> dict[str, int]:
    headings = 0
    paragraphs = 0
    nonempty = 0
    in_paragraph = False
    fence_char: str | None = None
    fence_len = 0
    for line in lines:
        if not line.strip():
            if fence_char is None:
                in_paragraph = False
            continue
        nonempty += 1
        if fence_char is not None:
            stripped = line.lstrip(" ")
            if len(line) - len(stripped) <= 3 and stripped.startswith(fence_char * fence_len):
                run = len(stripped) - len(stripped.lstrip(fence_char))
                if run >= fence_len and not stripped[run:].strip():
                    fence_char = None
                    fence_len = 0
            continue
        if _ATX_HEADING_RE.match(line):
            headings += 1
            in_paragraph = False
            continue
        if _THEMATIC_BREAK_RE.match(line):
            in_paragraph = False
            continue
        fence = _FENCE_RE.match(line)
        if fence:
            paragraphs += 1
            fence_char = fence.group(1)[0]
            fence_len = len(fence.group(1))
            in_paragraph = False
            continue
        if not in_paragraph:
            paragraphs += 1
            in_paragraph = True
    return {
        "lines": len(lines),
        "nonempty": nonempty,
        "headings": headings,
        "paragraphs": paragraphs,
    }


def _parse_receipt(raw: Any) -> tuple[str, dict[str, int]] | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    lines = text.split("\n")
    if len(lines) < 7:
        return None
    if not lines[0].startswith("[文件] ") or not lines[1].startswith("[编码] "):
        return None
    receipt_path = lines[0][len("[文件] "):].strip()
    if not _is_markdown_path(receipt_path):
        return None
    if "已截断" in lines[1]:
        return None
    total_match = re.search(r"\[行数\]\s*(\d+)", lines[1])
    interval = _INTERVAL_RE.match(lines[2])
    if not total_match or not interval:
        return None
    header_total = int(total_match.group(1))
    start, end, shown, remaining = (int(value) for value in interval.groups())
    if start != 1 or remaining != 0:
        return None
    if lines[3].strip() or lines[4].strip() != "--- Content ---":
        return None
    if lines[-1].strip() != "--- End ---":
        return None
    content_rows = lines[5:-1]
    if shown <= 0 or end != shown or len(content_rows) != shown or header_total != shown:
        return None
    numbered: list[str] = []
    for index, row in enumerate(content_rows, 1):
        match = _NUMBERED_LINE_RE.match(row)
        if not match or int(match.group(1)) != index:
            return None
        numbered.append(match.group(2))
    # Legacy full-file receipts displayed one extra row after a final newline.
    # A blank row in a physical-line receipt is actual file content.
    if "[行数口径] 物理行" not in lines[1] and numbered and numbered[-1] == "":
        numbered.pop()
    return receipt_path, _markdown_stats(numbered)


def _issue(cited_path: str, stats: dict[str, int], mismatches: list[tuple[str, int]]) -> dict[str, Any]:
    details = "；".join(
        f"写的是 {claimed}{_CLAIM_UNITS[kind]}，实际 {stats[kind]}{_CLAIM_UNITS[kind]}"
        for kind, claimed in mismatches
    )
    summary = (
        f"完整回执实际为 {stats['lines']} 行、{stats['nonempty']} 个非空行，"
        f"含 {stats['headings']} 个标题、{stats['paragraphs']} 段正文"
    )
    message = (
        f"team_update 被拦截：团队说明对来源 {_bounded(cited_path)} 的统计与本轮完整 "
        f"read_file_tool 回执矛盾：{details}（{summary}）。"
        "请删除多余或不准确的计数，或按完整回执更新后重试 team_update。"
    )
    return {
        "ok": False,
        "status": "blocked",
        "correctable": True,
        "action": "team_update",
        "code": ISSUE_CODE,
        "message": message,
    }


def source_count_issue(description: Any, read_results: Any) -> dict[str, Any] | None:
    """Return a corrective block for contradictory Markdown source counts."""
    if not isinstance(description, str) or not description.strip():
        return None
    if read_results is None:
        return None
    if isinstance(read_results, str):
        read_results = [read_results]
    from .team_update_checks import _paths_match

    receipts: dict[str, dict[str, int]] = {}
    try:
        raw_items = list(read_results)
    except TypeError:
        return None
    for raw in raw_items:
        parsed = _parse_receipt(raw)
        if parsed is not None:
            receipts[parsed[0]] = parsed[1]
    if not receipts:
        return None

    for meta_match in _META_RE.finditer(description):
        meta = meta_match.group(1) if meta_match.group(1) is not None else (meta_match.group(2) or "")
        claims = _extract_claims(meta)
        if not claims:
            continue
        prefix = description[max(0, meta_match.start() - 600):meta_match.start()]
        cited_path = _extract_adjacent_path(prefix)
        if not cited_path or not _is_markdown_path(cited_path):
            continue
        matches = [stats for path, stats in receipts.items() if _paths_match(cited_path, path)]
        # A basename alone cannot disambiguate two different files.
        if len(matches) != 1:
            continue
        stats = matches[0]
        mismatches = [(kind, claimed) for kind, claimed in claims if stats[kind] != claimed]
        if mismatches:
            return _issue(cited_path, stats, mismatches)
    return None
