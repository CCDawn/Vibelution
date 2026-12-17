"""Assistant-authored task text with native operator provenance.

The fixed Journal stays the only stored text authority: dispatch records keep
references, never the task text or the user's words. The task text is written
by the assistant and no longer compared with the user message; the basis is
the most recent verifiable operator message, and write-class dispatches
additionally require one within the 24-hour request window.
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .dispatch import DispatchError

# Same ceiling the delegation goal TTL already accepts (ttl_minutes <= 1440).
OPERATOR_BASIS_MAX_AGE_SECONDS = 24 * 60 * 60

_NO_BASIS_MESSAGE = ("会话里没有可依据的用户本人消息；写入任务请用户在会话里发任意一句话（说「继续」也可以）后再派，"
                     "或先做只读工作；只读派遣可改用自拟的 task 直接派遣。")
_ANCHOR_IGNORED_HINT = "任务来源锚点已忽略；任务文本改用最近一条用户本人消息的完整正文。"

# Underlying native reason per design; every code keeps its own next step in
# the action result (actions._TASK_SOURCE_NEXT_STEPS).
_SOURCE_ERROR_MESSAGES = {
    "TASK_SOURCE_BUSY": "助理正在处理别的提交；稍后原样重试同一 dispatch_id。",
    "ASSISTANT_STOPPING": "助理正在停机；等重启完成后再派遣。",
    "TASK_SOURCE_TURN_SETTLED": "本轮已结束；等下一轮再派，不要在本轮重复派遣。",
    "TASK_SOURCE_IDENTITY_INVALID": "会话身份核验未通过；把该 dispatch_id 报告给用户，不要换号重派。",
    "TASK_SOURCE_NOT_OPERATOR": "派遣依据消息已被编辑或重新生成；用新的 dispatch_id 重新派遣。",
}
_UNAVAILABLE_MESSAGE = "派遣依据暂不可读；稍后原样重试，或先用 receipt 查询原派遣回执。"


class TaskSelector(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    start_after: str = Field(default="", max_length=256)
    end_before: str = Field(default="", max_length=256)


class SourceReference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    schemaVersion: Literal[1] = 1
    agentId: str = Field(min_length=1, max_length=160)
    sessionId: str = Field(min_length=1, max_length=160)
    turnId: str = Field(min_length=1, max_length=160)
    eventId: str = Field(min_length=1, max_length=160)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    contentHash: str = Field(pattern=r"^[0-9a-f]{64}$")
    spanHash: str = Field(pattern=r"^[0-9a-f]{64}$")
    selectorHash: str = Field(pattern=r"^[0-9a-f]{64}$")


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _invalid(code="TASK_SOURCE_INVALID"):
    raise DispatchError("派遣参数无法确认；请核对 task 与 task_source 输入后重试，不要换号重派未决任务。", code=code)


def _source_error(error) -> DispatchError:
    code = getattr(error, "code", "TASK_SOURCE_UNAVAILABLE")
    return DispatchError(_SOURCE_ERROR_MESSAGES.get(code, _UNAVAILABLE_MESSAGE), code=code)


def _unique(content: str, anchor: str) -> int:
    position = content.find(anchor)
    if position < 0 or content.find(anchor, position + 1) >= 0:
        raise ValueError("anchor is not unique")
    return position


def _anchor_span(content: str, selector: dict | None) -> tuple[int, int] | None:
    """Resolve optional unique anchors; ``None`` means the anchors are unusable."""
    if selector is None or (not selector["start_after"] and not selector["end_before"]):
        return 0, len(content)
    try:
        start = _unique(content, selector["start_after"]) + len(selector["start_after"]) if selector["start_after"] else 0
        end = _unique(content, selector["end_before"]) if selector["end_before"] else len(content)
    except ValueError:
        return None
    if end <= start or not content[start:end].strip():
        return None
    return start, end


def _basis_reference(basis: dict, content: str, start: int, end: int, span: str,
                     selector_hash: str) -> dict | None:
    try:
        return SourceReference.model_validate({"schemaVersion": 1,
            **{key: basis.get(key) for key in ("agentId", "sessionId", "turnId", "eventId")},
            "start": start, "end": end, "contentHash": _hash(content), "spanHash": _hash(span),
            "selectorHash": selector_hash}).model_dump()
    except ValidationError:
        return None


def _within_window(message: dict) -> bool:
    stamp = message.get("timestampMs")
    if type(stamp) is not int:
        return False  # Unstamped legacy rows cannot prove the window; stay conservative.
    return time.time() - stamp / 1000 <= OPERATOR_BASIS_MAX_AGE_SECONDS


def _read_frozen(runtime: dict, frozen: dict, failed_dispatch: str) -> str:
    """Verify a stored reference and return its span content from the Journal."""
    from . import native
    try:
        source = native.read_task_source(runtime, source_ref=frozen,
            **({"failed_dispatch": failed_dispatch} if failed_dispatch else {}))
    except native.AssistantSessionError as error:
        raise _source_error(error) from None
    except (OSError, ValueError, RuntimeError):
        raise DispatchError(_UNAVAILABLE_MESSAGE, code="TASK_SOURCE_UNAVAILABLE") from None
    content = source.get("content")
    if not isinstance(content, str) or not content:
        _invalid()
    if not isinstance(runtime, dict) or any(source.get(key) != runtime.get(key) for key in ("agentId", "sessionId")):
        _invalid()
    if (any(source.get(key) != frozen[key] for key in ("agentId", "sessionId", "turnId", "eventId"))
        or frozen["contentHash"] != _hash(content) or not 0 <= frozen["start"] < frozen["end"] <= len(content)):
        raise DispatchError("派遣依据消息已被编辑或重新生成；用新的 dispatch_id 重新派遣。",
            code="DISPATCH_CONFLICT")
    span = content[frozen["start"]:frozen["end"]]
    if _hash(span) != frozen["spanHash"] or not span or len(span) > 64000 or span != span.strip():
        raise DispatchError("派遣依据已变化或无法核验；用新的 dispatch_id 重新派遣。",
            code="DISPATCH_CONFLICT")
    return span


def resolve_task(runtime: dict, *, task: str | None = None, task_source: dict | None = None,
                 source_ref: dict | None = None, failed_dispatch: str = "",
                 require_recent_operator: bool = False) -> tuple[str, dict | None, str]:
    """Resolve the assistant-authored task text and its operator basis.

    Returns ``(task_text, reference, hint)``. The task text comes from ``task``
    verbatim, or from a quoted span of the basis when ``task_source`` anchors
    are given; unusable anchors are ignored with a hint instead of failing.
    Frozen retries (``source_ref`` / ``failed_dispatch``) re-verify the stored
    basis and fall back to its span when the retry carries no task text.
    """
    if failed_dispatch:
        if not source_ref or task_source is not None:
            _invalid()
    elif (task is None) == (task_source is None):
        _invalid()
    if task is not None and (not isinstance(task, str) or not task.strip() or len(task) > 64000):
        _invalid()
    try:
        selector = TaskSelector.model_validate(task_source).model_dump() if task_source is not None else None
        frozen = SourceReference.model_validate(source_ref).model_dump() if source_ref is not None else None
    except ValidationError:
        _invalid()
    selector_hash = _hash(json.dumps({"task_source": selector} if selector is not None else {"task": task},
        sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    if frozen is not None and not failed_dispatch and frozen["selectorHash"] != selector_hash:
        raise DispatchError("派遣编号已绑定其他任务来源或任务文本；沿用原编号与原参数重试，或换新编号重新派遣。",
            code="DISPATCH_CONFLICT")
    if frozen is not None:
        span = _read_frozen(runtime, frozen, failed_dispatch)
        return (task if task is not None else span), frozen, ""
    from . import native
    try:
        messages = native.read_recent_operator_messages(runtime)
    except native.AssistantSessionError as error:
        raise _source_error(error) from None
    except (OSError, ValueError, RuntimeError):
        raise DispatchError(_UNAVAILABLE_MESSAGE, code="TASK_SOURCE_UNAVAILABLE") from None
    fresh = messages[0] if messages and _within_window(messages[0]) else None
    if require_recent_operator and fresh is None:
        raise DispatchError(_NO_BASIS_MESSAGE, code="TASK_SOURCE_NO_OPERATOR_MESSAGE")
    if task is None:
        # Verbatim-quote mode: anchors select a span of the most recent operator
        # message; unusable anchors (missing, ambiguous, reversed or blank)
        # fall back to the whole message with a hint instead of failing.
        if not messages:
            raise DispatchError(_NO_BASIS_MESSAGE, code="TASK_SOURCE_NO_OPERATOR_MESSAGE")
        basis = messages[0]
        content = basis["content"]
        bounds = _anchor_span(content, selector)
        ignored = bounds is None
        if ignored:
            bounds = (0, len(content))
        start, end = bounds
        raw = content[start:end]
        span = raw.strip()
        if not span:
            raise DispatchError(_NO_BASIS_MESSAGE, code="TASK_SOURCE_NO_OPERATOR_MESSAGE")
        if len(span) > 64000:
            raise DispatchError("派遣依据过长，无法作为任务文本；请改用自拟的 task 直接派遣。",
                code="TASK_SOURCE_TOO_LONG")
        start += len(raw) - len(raw.lstrip())
        end = start + len(span)
        reference = _basis_reference(basis, content, start, end, span, selector_hash)
        return span, reference, (_ANCHOR_IGNORED_HINT if ignored else "")
    if fresh is None:
        return task, None, ""  # Read-only free text without a fresh basis: no recorded provenance.
    content = fresh["content"]
    raw = content.strip()
    start = len(content) - len(content.lstrip())
    if not raw or len(raw) > 64000:
        return task, None, ""  # Unusable basis text: dispatch proceeds without recorded provenance.
    reference = _basis_reference(fresh, content, start, start + len(raw), raw, selector_hash)
    return task, reference, ""
