"""Adapter-specific parsing helpers for persistent CLI Agent task output."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


ANSI_RE = re.compile(
    r"(?:"
    r"\x1b\][^\x07]*(?:\x07|\x1b\\)"  # OSC
    r"|\x1b[P_X^][\s\S]*?\x1b\\"  # DCS/SOS/PM/APC
    r"|\x1b\[[0-?]*[ -/]*[@-~]"  # CSI
    r"|\x1b[@-Z\\-_]"  # single-character ESC
    r")"
)
COMPLETION_MARKER_RE = re.compile(r"\[VIBELUTION_CLI_DONE:[A-Za-z0-9_.:-]+\]")


@dataclass(frozen=True)
class CliTaskProtocol:
    adapter_id: str
    idle_completion_seconds: float
    min_completion_seconds: float
    max_tail_segments: int
    failure_patterns: tuple[str, ...]
    completion_patterns: tuple[str, ...]
    marker_completion_required: bool = False
    allow_idle_completion_with_marker: bool = False


DEFAULT_PROTOCOL = CliTaskProtocol(
    adapter_id="default",
    idle_completion_seconds=30.0,
    min_completion_seconds=3.0,
    max_tail_segments=8,
    failure_patterns=(
        r"(?i)\b(error|failed|exception|traceback)\b",
        r"(执行失败|运行失败|报错|异常)",
    ),
    completion_patterns=(
        r"(?i)\b(done|completed|finished|success)\b",
        r"(已完成|完成|成功)",
    ),
)


PROTOCOLS: dict[str, CliTaskProtocol] = {
    "mimo_code": CliTaskProtocol(
        adapter_id="mimo_code",
        idle_completion_seconds=25.0,
        min_completion_seconds=4.0,
        max_tail_segments=8,
        failure_patterns=(
            r"(?im)^\s*(error|failed|exception|traceback|fatal)\b",
            r"(?m)^\s*(执行失败|运行失败|报错|异常)\b",
        ),
        completion_patterns=(),
        marker_completion_required=True,
        allow_idle_completion_with_marker=True,
    ),
    "codex_code": CliTaskProtocol(
        adapter_id="codex_code",
        idle_completion_seconds=25.0,
        min_completion_seconds=4.0,
        max_tail_segments=8,
        # TUI redraws echo prompts and status text. Only this task's marker
        # closes it; process exit and timeout remain owned by the task kernel.
        failure_patterns=(),
        completion_patterns=(),
        marker_completion_required=True,
    ),
    "claude_code": CliTaskProtocol(
        adapter_id="claude_code",
        idle_completion_seconds=35.0,
        min_completion_seconds=4.0,
        max_tail_segments=10,
        failure_patterns=(
            r"(?i)\b(error|failed|exception|traceback|permission denied|aborted|tool use failed)\b",
            r"(执行失败|运行失败|报错|异常|失败|权限被拒绝|已中止)",
        ),
        completion_patterns=(
            r"(?i)\b(done|completed|finished|success)\b",
            r"(已完成|完成|成功)",
        ),
    ),
}


def protocol_for_adapter(adapter_id: str) -> CliTaskProtocol:
    return PROTOCOLS.get(str(adapter_id or "").strip().lower().replace("-", "_"), DEFAULT_PROTOCOL)


def task_input_for_adapter(
    adapter_id: str,
    task: str,
    *,
    completion_marker: str = "",
) -> str:
    """Return the interactive input payload for one task."""

    text = str(task or "").strip()
    if not text:
        return ""
    protocol = protocol_for_adapter(adapter_id)
    marker = str(completion_marker or "").strip()
    if protocol.marker_completion_required and marker:
        marker_body = marker.strip("[]")
        text = (
            f"{text}\n\n"
            "完成本任务后，请在最终回复最后单独输出结束标记。"
            "标记格式是：左方括号 + "
            f"{marker_body}"
            " + 右方括号。"
        )
    if protocol.adapter_id == "codex_code":
        # Paste the whole multiline task before the single submit key. CR in
        # the body would otherwise be interpreted as an early Enter by the TUI.
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        return f"\x1b[200~{text}\x1b[201~\r"
    return f"{text}\r\n"


def strip_terminal_controls(text: str) -> str:
    value = ANSI_RE.sub("", str(text or ""))
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = "".join(ch for ch in value if ch == "\n" or ch == "\t" or ch.isprintable())
    return value


def split_semantic_segments(adapter_id: str, text: str) -> list[dict[str, Any]]:
    """Split output into semantic-ish transcript fragments instead of raw character tails."""

    cleaned = remove_protocol_markers(strip_terminal_controls(text))
    if not cleaned.strip():
        return []
    blocks = _paragraph_blocks(cleaned)
    segments: list[dict[str, Any]] = []
    for index, block in enumerate(blocks):
        normalized = _normalize_segment_text(block)
        if not normalized:
            continue
        segments.append(
            {
                "index": index,
                "kind": _classify_segment_kind(adapter_id, normalized),
                "text": normalized,
            }
        )
    return segments


def tail_semantic_segments(adapter_id: str, text: str, *, limit: int | None = None) -> list[dict[str, Any]]:
    protocol = protocol_for_adapter(adapter_id)
    max_segments = protocol.max_tail_segments if limit is None else max(1, int(limit or 1))
    segments = split_semantic_segments(adapter_id, text)
    return segments[-max_segments:]


def detect_task_status(adapter_id: str, text: str, *, completion_marker: str = "") -> str:
    cleaned = strip_terminal_controls(text)
    if not cleaned.strip():
        return ""
    protocol = protocol_for_adapter(adapter_id)
    marker = str(completion_marker or "").strip()
    if marker and marker in cleaned:
        return "completed"
    for pattern in protocol.failure_patterns:
        if _safe_search(pattern, cleaned):
            return "failed"
    if protocol.marker_completion_required:
        return ""
    for pattern in protocol.completion_patterns:
        if _safe_search(pattern, cleaned):
            return "completed"
    return ""


def codex_idle_composer(screen_text: str, cursor_row: int, cursor_col: int) -> bool:
    """Recognize an empty, focused Codex composer on a rendered live screen."""
    if cursor_col != 2:
        return False
    lines = screen_text.splitlines()
    if not 0 <= cursor_row < len(lines):
        return False
    # Cursor and placeholder together distinguish an empty composer from a
    # visible old composer or an edited draft with the cursor moved left.
    composer = lines[cursor_row].rstrip()
    if composer not in {"›", "› Ask Codex to do anything"}:
        return False
    footer = [line.strip() for line in lines[cursor_row + 1:] if line.strip()]
    if not footer or len(footer) > 2:
        return False
    if len(footer) == 2 and (" · Context " not in footer[0] or " left" not in footer[0]):
        return False
    return re.fullmatch(r"(?:← for agents · )?\? for shortcuts(?: +⚠ [0-9]+ warnings? · f2 to view)?", footer[-1]) is not None


def codex_screen_answer(screen_text: str, completion_marker: str) -> str | None:
    """Read the visible answer before the task's standalone completion marker."""
    if not completion_marker:
        return None
    answer_lines: list[str] = []
    marker_fragment = ""
    for line in screen_text.splitlines():
        if line.startswith("›"):
            answer_lines.clear()
            marker_fragment = ""
            continue
        bullet = line.startswith("• ")
        body = line.removeprefix("• ") if bullet else line.removeprefix("  ")
        if bullet:
            answer_lines.clear()
            marker_fragment = ""
        stripped = body.strip()
        if marker_fragment:
            candidate = marker_fragment + stripped
            if stripped and completion_marker.startswith(candidate):
                if candidate == completion_marker:
                    return "\n".join(answer_lines).strip()
                marker_fragment = candidate
                continue
            answer_lines.append(marker_fragment)
            marker_fragment = ""
        if stripped == completion_marker:
            return "\n".join(answer_lines).strip()
        if stripped and completion_marker.startswith(stripped):
            marker_fragment = stripped
            continue
        answer_lines.append(body)
    return None


def summarize_segments(segments: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for item in list(segments or []):
        text = remove_protocol_markers(str(item.get("text") or "")).strip()
        if not text:
            continue
        kind = str(item.get("kind") or "output").strip() or "output"
        lines.append(f"[{kind}] {text}")
    return "\n\n".join(lines).strip()


def _paragraph_blocks(text: str) -> list[str]:
    lines = [line.rstrip() for line in str(text or "").splitlines()]
    blocks: list[str] = []
    current: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            if current:
                blocks.append("\n".join(current).strip())
                current = []
            continue
        if _looks_like_new_block(stripped) and current:
            blocks.append("\n".join(current).strip())
            current = [stripped]
            continue
        current.append(stripped)
    if current:
        blocks.append("\n".join(current).strip())
    return blocks


def _looks_like_new_block(line: str) -> bool:
    return bool(
        re.match(
            r"^(Thought|Answer|Build|Error|Status|状态|回答|思考|执行|运行|[$>#])\b",
            line,
            flags=re.IGNORECASE,
        )
    )


def _normalize_segment_text(text: str) -> str:
    lines = []
    for line in str(text or "").splitlines():
        stripped = re.sub(r"\s+", " ", remove_protocol_markers(line)).strip()
        if stripped:
            lines.append(stripped)
    return "\n".join(lines).strip()


def _classify_segment_kind(adapter_id: str, text: str) -> str:
    lowered = text.lower()
    if detect_task_status(adapter_id, text) == "failed":
        return "error"
    if lowered.startswith("thought") or text.startswith("思考"):
        return "thought"
    if lowered.startswith("answer") or text.startswith("回答"):
        return "answer"
    if lowered.startswith("build") or lowered.startswith("status") or text.startswith(("状态", "执行", "运行")):
        return "status"
    return "output"


def _safe_search(pattern: str, text: str) -> bool:
    try:
        return bool(re.search(pattern, text))
    except re.error:
        return False


def completion_marker_for_task(task_id: str) -> str:
    normalized = "".join(ch if ch.isalnum() or ch in {"-", "_", ".", ":"} else "_" for ch in str(task_id or "").strip())
    return f"[VIBELUTION_CLI_DONE:{normalized}]" if normalized else ""


def remove_protocol_markers(text: str) -> str:
    return COMPLETION_MARKER_RE.sub("", str(text or ""))
