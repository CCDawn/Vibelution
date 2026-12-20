"""Conservative window-identifier facts for team descriptions.

Only explicit ``主窗口`` and ``另报`` groups in one clear sentence are exposed.
User text is never echoed apart from validated short ASCII identifiers; the
reminder is fixed text. Ambiguous or incomplete statements return ``None``.
"""

from __future__ import annotations

import re

_REMINDER = "请按上述列表逐项核对最终汇报，勿混淆同名对照。"
_MAX_ID_LENGTH = 16
_MAX_IDS_PER_GROUP = 12
_MAX_UNIQUE_IDS = 16

_SENTENCE_RE = re.compile(r"[^。！？!?\n]+[。！？!?]?")
_ID_BODY = r"[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)*"
_ID_START_RE = re.compile(rf"(?P<id>{_ID_BODY})(?![A-Za-z0-9_-])")
_BARE_SEP_RE = re.compile(r"\s*(?:[、,，;；&]|和|及|与)\s*")
_PAREN_DESC_RE = re.compile(r"^\s*[（(](?P<desc>[^()（）]+)[）)]\s*$")
_CUE_DESC_RE = re.compile(r"^\s*(?:为|是|：|:)\s*(?P<desc>.+?)\s*$")
_SPACE_DESC_RE = re.compile(r"^\s+(?P<desc>\S.*?)\s*$")
_CJK_START_RE = re.compile(r"^[\u3400-\u9fff]")
_NEGATED_PREFIX_RE = re.compile(
    r"(?:不是|并非|误报|误为|误把|误称|假设|假如|如果|倘若|若|可能|也许|"
    r"不要|勿|禁止|不能|非)\s*$"
)
_AMBIGUOUS_RE = re.compile(
    r"…+|\.{3,}|或者|或(?=\s*[A-Za-z0-9])|待定|未知|不确定|若干|未列|省略|"
    r"未确认|待确认|尚未|等等|之类|至少|至多|超过|不足|大约|大概|左右|"
    r"可能|也许|似乎|估计|"
    r"等(?=$|[ \t，,。；;、：:])|"
    r"(?<![A-Za-z0-9])(?:or|etc|tbd|tba|unknown)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_CONNECTOR_ID_RE = re.compile(r"(?:以及|还有|另有|和|及|与|或者|或)\s*[A-Za-z]")
_PLACEHOLDER_IDS = {"TBD", "TBA", "TODO", "NULL", "NONE", "UNKNOWN", "NA"}
_PAIRS = {"（": "）", "(": ")"}


def _valid_id(identifier: str) -> bool:
    return (
        len(identifier) <= _MAX_ID_LENGTH
        and identifier.upper() not in _PLACEHOLDER_IDS
    )


def _unique(ids: list[str]) -> list[str]:
    seen: set[str] = set()
    kept: list[str] = []
    for identifier in ids:
        if identifier not in seen:
            seen.add(identifier)
            kept.append(identifier)
    return kept


def _parse_bare_list(text: str) -> list[str] | None:
    ids: list[str] = []
    position = 0
    length = len(text)
    while True:
        match = _ID_START_RE.match(text, position)
        if match is None or not _valid_id(match.group("id")):
            return None
        ids.append(match.group("id"))
        if len(ids) > _MAX_IDS_PER_GROUP:
            return None
        position = match.end()
        if position == length:
            return ids
        separator = _BARE_SEP_RE.match(text, position)
        if separator is None or separator.end() == position or separator.end() == length:
            return None
        position = separator.end()
        if position == length:
            return None


def _split_clauses(text: str) -> list[str] | None:
    clauses: list[str] = []
    start = 0
    expected_closer: str | None = None
    for index, char in enumerate(text):
        if char in _PAIRS:
            if expected_closer is not None:
                return None
            expected_closer = _PAIRS[char]
        elif char in "）)":
            if expected_closer != char:
                return None
            expected_closer = None
        elif expected_closer is None and char in ",，;；":
            clause = text[start:index].strip()
            if not clause:
                return None
            clauses.append(clause)
            start = index + 1
    if expected_closer is not None:
        return None
    clause = text[start:].strip()
    if not clause:
        return None
    clauses.append(clause)
    return clauses


def _parse_entry(clause: str) -> tuple[str, bool] | None:
    match = _ID_START_RE.match(clause)
    if match is None or not _valid_id(match.group("id")):
        return None
    identifier = match.group("id")
    rest = clause[match.end():]
    if not rest.strip():
        return identifier, False
    parenthetical = _PAREN_DESC_RE.match(rest)
    if parenthetical is not None and parenthetical.group("desc").strip():
        return identifier, True
    cued = _CUE_DESC_RE.match(rest)
    if cued is not None:
        return (identifier, True) if cued.group("desc").strip() else None
    spaced = _SPACE_DESC_RE.match(rest)
    if spaced is not None:
        description = spaced.group("desc").strip()
        if (
            _CJK_START_RE.match(description)
            and _CONNECTOR_ID_RE.search(description) is None
            and not description.startswith(("以及", "还有", "另有", "或者", "等"))
            and not description.startswith(("为", "是", "：", ":", "不为", "不是", "并非", "不属", "误"))
        ):
            return identifier, True
    return None


def _parse_attributed_list(text: str) -> list[str] | None:
    clauses = _split_clauses(text)
    if not clauses:
        return None
    ids: list[str] = []
    for clause in clauses:
        parsed = _parse_entry(clause)
        if parsed is None or not parsed[1]:
            return None
        ids.append(parsed[0])
        if len(ids) > _MAX_IDS_PER_GROUP:
            return None
    return ids


def _parse_group(text: str) -> list[str] | None:
    if not text or _AMBIGUOUS_RE.search(text):
        return None
    return _parse_bare_list(text) or _parse_attributed_list(text)


def _consume_marker_tail(text: str, suffixes: tuple[str, ...]) -> str:
    for suffix in suffixes:
        if text.startswith(suffix):
            text = text[len(suffix):]
            break
    return text.lstrip(" \t\u3000:：")


def team_report_facts(description: object) -> dict[str, object] | None:
    """Return explicit window-list facts from *description*, or ``None``."""
    if not isinstance(description, str) or not description.strip():
        return None
    candidates = [
        match.group(0).strip()
        for match in _SENTENCE_RE.finditer(description)
        if "主窗口" in match.group(0) and "另报" in match.group(0)
    ]
    if len(candidates) != 1:
        return None
    sentence = candidates[0]
    if sentence.endswith(("？", "?", "！", "!")):
        return None
    body = sentence.rstrip(" \t\u3000。")
    if body.endswith(("；", ";")):
        body = body.rstrip("；; \t\u3000")
    if body.endswith(("”", "’", "」", "』")):
        body = body[:-1].rstrip()
    if body.count("主窗口") != 1 or body.count("另报") != 1:
        return None
    main_start = body.index("主窗口")
    also_start = body.index("另报")
    if main_start >= also_start:
        return None
    prefix = body[:main_start].rstrip(" \t\u3000:：,，、“”\"'「『")
    if _NEGATED_PREFIX_RE.search(prefix):
        return None
    after_main = _consume_marker_tail(body[main_start + len("主窗口"):], ("标识",))
    also_relative = after_main.find("另报")
    if also_relative < 0:
        return None
    main_part = after_main[:also_relative].rstrip(" \t\u3000，,、；;")
    after_also = _consume_marker_tail(
        after_main[also_relative + len("另报"):], ("窗口标识", "窗口", "标识")
    )
    main_ids = _parse_group(main_part)
    also_ids = _parse_group(after_also)
    if not main_ids or not also_ids:
        return None
    main_ids = _unique(main_ids)
    also_ids = _unique(also_ids)
    unique_count = len(set(main_ids) | set(also_ids))
    if unique_count > _MAX_UNIQUE_IDS:
        return None
    return {
        "mainWindowIds": main_ids,
        "alsoReportedWindowIds": also_ids,
        "uniqueWindowCount": unique_count,
        "reminder": _REMINDER,
    }
