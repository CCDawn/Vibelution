# -*- coding: utf-8 -*-
"""工具调用组的结构性错误判定（主压缩与微压缩共用）。

单一事实源：``tools/token_manager.py`` 的保留区错误组判定与
``core/chat/microcompact.py`` 的错误组豁免共用这里的结构性证据链：

1) 工具结果自带的状态/元数据（dict 消息的 ``metadata.status``、
   LangChain 消息自带的 ``status`` 属性与
   ``additional_kwargs.canonical_tool_result``）；
2) 产品自己写入的失败信封或强失败标记（``[错误]``、``[超时]``、
   ``[EXEC FAILURE|…]`` 退出码信封、堆栈开头等）——复用
   ``extract_tool_result_semantics`` 的产品级判定。

原则：正文出现「error/错误/失败」等字样本身不构成失败证据；宁可漏判
（该组当普通历史处理），不可把提到错误字样的正常结果误判成错误组。

历史：两处旧实现各自维护同款关键词表（error/failed/错误/失败…子串匹配），
主压缩已在去误标重写中改用结构判定；微压缩的关键词表是遗留同款，本模块
提取后由两处共同引用，依赖方向 core/tools 都指向 core.infrastructure，
不产生层级倒置。
"""

from __future__ import annotations

from typing import Any, Callable

from core.infrastructure.tool_result import extract_tool_result_semantics

# 组错误等级：失败/超时 > 降级 > 非错误组。
ERROR_GROUP_FAILED = "failed"
ERROR_GROUP_TIMEOUT = "timeout"
ERROR_GROUP_DEGRADED = "degraded"
ERROR_GROUP_NONE = ""

# 结构化状态元数据里的硬失败/降级状态值（canonical_tool_result.status、
# dict 消息 metadata.status）。
_METADATA_FAILURE_STATUSES = frozenset({
    "failed", "fail", "failure", "error", "errored",
    "timeout", "timed_out",
    "cancelled", "canceled", "blocked", "policy_blocked", "no_result",
})
_METADATA_DEGRADED_STATUSES = frozenset({"degraded"})

# extract_tool_result_semantics 的 semanticStatus 中的成功/正常受理态；
# 其余非空状态按硬失败处理。
_CONTENT_SUCCESS_STATUSES = frozenset({
    "succeeded", "ok", "success", "done", "completed", "finished",
    "submitted", "in_progress",
})

# 兜底强失败形态：只认堆栈开头；不带行首信封的纯正文错误字样不判错。
_TRACEBACK_PREFIX = "Traceback (most recent call last):"


def _message_content(message: Any) -> Any:
    if isinstance(message, dict):
        return message.get("content")
    return getattr(message, "content", None)


def _message_metadata_status(message: Any) -> str:
    """dict 消息 metadata.status；没有返回空。"""
    if isinstance(message, dict):
        metadata = message.get("metadata")
        if isinstance(metadata, dict):
            return str(metadata.get("status") or "").strip().lower()
    return ""


def _canonical_tool_result_status(message: Any) -> tuple[str, bool]:
    """LangChain 消息 additional_kwargs.canonical_tool_result 的 (status, is_error)。"""
    kwargs = getattr(message, "additional_kwargs", None)
    if not isinstance(kwargs, dict):
        return "", False
    canonical = kwargs.get("canonical_tool_result")
    if canonical is None:
        return "", False
    if isinstance(canonical, dict):
        return (
            str(canonical.get("status") or "").strip().lower(),
            bool(canonical.get("is_error")),
        )
    return (
        str(getattr(canonical, "status", "") or "").strip().lower(),
        bool(getattr(canonical, "is_error", False)),
    )


# 消息对象自带 status 属性（LangChain ToolMessage 的标准失败标记，工具失败
# 时为 "error"）里明确列出的失败/成功取值；只认显式清单，任意其它非空取值
# （running/pending 等过程态）不当失败证据。
_ATTRIBUTE_FAILURE_STATUSES = frozenset({"error", "errored", "failed", "failure"})
_ATTRIBUTE_TIMEOUT_STATUSES = frozenset({"timeout", "timed_out"})
_ATTRIBUTE_SUCCESS_STATUSES = frozenset({
    "success", "succeeded", "ok", "completed", "done", "finished",
})


def _attribute_status_level(message: Any) -> str:
    """非 dict 消息自带 status 属性的错误等级；成功态或未列取值返回空。"""
    if isinstance(message, dict):
        return ERROR_GROUP_NONE
    status = str(getattr(message, "status", "") or "").strip().lower()
    if status in _ATTRIBUTE_TIMEOUT_STATUSES:
        return ERROR_GROUP_TIMEOUT
    if status in _ATTRIBUTE_FAILURE_STATUSES:
        return ERROR_GROUP_FAILED
    return ERROR_GROUP_NONE


def metadata_error_status(message: Any) -> str:
    """从消息自带的结构化状态元数据读取错误等级；没有结构化状态返回空。

    对象消息按顺序看两处显式失败标记：自带 ``status`` 属性（LangChain
    ToolMessage 的标准失败标记，工具失败时为 ``"error"``），再
    ``additional_kwargs.canonical_tool_result``；dict 消息看
    ``metadata.status``。成功态与未列入清单的取值都不是失败证据。
    """
    if isinstance(message, dict):
        status = _message_metadata_status(message)
        is_error = False
    else:
        attribute_level = _attribute_status_level(message)
        if attribute_level != ERROR_GROUP_NONE:
            return attribute_level
        status, is_error = _canonical_tool_result_status(message)
    if status in _METADATA_DEGRADED_STATUSES:
        return ERROR_GROUP_DEGRADED
    if status in {"timeout", "timed_out"}:
        return ERROR_GROUP_TIMEOUT
    if is_error or status in _METADATA_FAILURE_STATUSES:
        return ERROR_GROUP_FAILED
    return ERROR_GROUP_NONE


def content_error_status(message: Any) -> str:
    """从工具结果文本识别产品失败信封/强失败标记；正文关键词不算失败证据。"""
    content = _message_content(message)
    if not isinstance(content, str) or not content:
        return ERROR_GROUP_NONE
    try:
        semantics = extract_tool_result_semantics(content)
    except Exception:
        semantics = {}
    status = str(semantics.get("semanticStatus") or "").strip().lower()
    if semantics.get("timedOut") or status in {"timeout", "timed_out"}:
        return ERROR_GROUP_TIMEOUT
    if status in _METADATA_DEGRADED_STATUSES:
        return ERROR_GROUP_DEGRADED
    if status and status not in _CONTENT_SUCCESS_STATUSES:
        return ERROR_GROUP_FAILED
    # 旧消息兜底（收紧版）：只认堆栈开头这一种强失败形态；不带行首信封的
    # 纯正文错误字样不再判错。
    if content.lstrip().startswith(_TRACEBACK_PREFIX):
        return ERROR_GROUP_FAILED
    return ERROR_GROUP_NONE


def tool_result_error_status(message: Any) -> str:
    """单条工具结果的错误等级：先结构化状态元数据，再产品失败信封。"""
    status = metadata_error_status(message)
    if status == ERROR_GROUP_NONE:
        status = content_error_status(message)
    return status


def _message_has_tool_result_id(message: Any) -> bool:
    """默认工具结果识别：顶层 id、metadata id 或对象属性任一存在即算。"""
    if isinstance(message, dict):
        if str(message.get("tool_call_id") or message.get("toolCallId") or "").strip():
            return True
        metadata = message.get("metadata")
        if isinstance(metadata, dict):
            return bool(
                str(metadata.get("toolCallId") or metadata.get("tool_call_id") or "").strip()
            )
        return False
    return bool(str(getattr(message, "tool_call_id", "") or "").strip())


def tool_group_error_class(
    group: list,
    *,
    has_tool_result_id: Callable[[Any], bool] | None = None,
) -> str:
    """给一个 call+result 配对组定错误等级：失败/超时 > 降级 > 非错误组。

    只依据组内工具结果的结构化状态与产品失败信封；assistant 正文或结果正文
    里的普通「错误」字样不构成失败证据。``has_tool_result_id`` 由调用方提供
    各自的消息识别口径（主压缩只认顶层 id；微压缩兼容 metadata id）；
    缺省用本模块的宽识别。
    """
    worst = ERROR_GROUP_NONE
    for message in group:
        recognized = has_tool_result_id or _message_has_tool_result_id
        if not recognized(message):
            continue
        status = tool_result_error_status(message)
        if status in (ERROR_GROUP_FAILED, ERROR_GROUP_TIMEOUT):
            return status
        if status == ERROR_GROUP_DEGRADED:
            worst = status
    return worst


__all__ = [
    "ERROR_GROUP_DEGRADED",
    "ERROR_GROUP_FAILED",
    "ERROR_GROUP_NONE",
    "ERROR_GROUP_TIMEOUT",
    "content_error_status",
    "metadata_error_status",
    "tool_group_error_class",
    "tool_result_error_status",
]
