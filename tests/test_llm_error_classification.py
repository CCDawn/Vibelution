# -*- coding: utf-8 -*-
"""集中 LLM 错误分类器（core/llm/error_classification.py）的表驱动与 parity 测试。

锁定三件事：

1. 每类异常样例 → (category, disposition) 的映射表；未知错误 fail-closed。
2. review runners 三个错误函数改造前后的行为 parity（样例输入 → 硬编码
   期望值，与改造前实现逐一对齐）。
3. Challenge receipt 失败的新异常类型及其 RuntimeError 兼容 catch。
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from core.llm.client import _deepseek_completion_backend, _llm_retry_event_fields
from core.llm.error_classification import (
    BUDGET_OR_CONTEXT,
    PERMANENT,
    TRANSIENT_RETRYABLE,
    classify_error,
)
from core.llm.errors import classify_exception
from core.llm.types import (
    LLMError,
    LLMOutputTruncatedError,
    LLMRouteGateTimeoutError,
)
from core.research.workflow.contracts import ContractValidationError

# ---------------------------------------------------------------------------
# 表驱动：异常样例 → (category, disposition)
# ---------------------------------------------------------------------------

_CLASSIFICATION_TABLE = [
    # --- 传输族：连接重置 / 读超时 / 5xx / 429 → transient_retryable ------
    ("connection reset by peer", "network_error", TRANSIENT_RETRYABLE),
    ("Connection aborted by host", "network_error", TRANSIENT_RETRYABLE),
    ("peer closed connection without eof", "network_error", TRANSIENT_RETRYABLE),
    ("httpx.ReadTimeout: read timed out", "timeout", TRANSIENT_RETRYABLE),
    ("429 too many requests", "rate_limit", TRANSIENT_RETRYABLE),
    ("rate limit exceeded, retry later", "rate_limit", TRANSIENT_RETRYABLE),
    ("HTTP 500 internal failure", "server_error", TRANSIENT_RETRYABLE),
    ("502 bad gateway", "server_error", TRANSIENT_RETRYABLE),
    ("503 service unavailable", "server_error", TRANSIENT_RETRYABLE),
    ("litellm.InternalServerError: upstream failed", "server_error", TRANSIENT_RETRYABLE),
    # DeepSeek 思考模式回传 400：同一 body 实测重放必过，属聚合网关路由
    # 非确定性拒绝，按服务端瞬态同体重试（见 errors.classify_exception）。
    (
        "Error code: 400 - {'error': {'message': 'The `reasoning_content` in the thinking mode must be passed back to the API'}}",
        "server_error",
        TRANSIENT_RETRYABLE,
    ),
    # one-api/new-api 系聚合网关瞬态 400：渠道耗尽/被禁用/分组调度失败是
    # 网关侧状态，同体重放可恢复，按 server_error 可重试（pattern 见
    # errors.GATEWAY_TRANSIENT_400_PHRASES）。
    (
        "Error code: 400 - [{'error': {'message': '当前分组 default 下对于模型 gpt-4o 无可用渠道', 'type': 'one_api_error'}}]",
        "server_error",
        TRANSIENT_RETRYABLE,
    ),
    (
        "Error code: 400 - 无可用渠道 (request id: 2026091609001234567890)",
        "server_error",
        TRANSIENT_RETRYABLE,
    ),
    (
        "litellm.BadRequestError: Error code: 400 - no available channel for model gpt-4o",
        "server_error",
        TRANSIENT_RETRYABLE,
    ),
    (
        "Error code: 400 - 该渠道已被禁用，请更换分组后重试",
        "server_error",
        TRANSIENT_RETRYABLE,
    ),
    # 中文限流文案（无 "429"/"rate limit" 字样）：经集中分类器中文证据门
    # 不降级，按 rate_limit 可重试（pattern 见 errors.CHINESE_RATE_LIMIT_PHRASES）。
    (
        "当前令牌每分钟最多请求 3 次",
        "rate_limit",
        TRANSIENT_RETRYABLE,
    ),
    (
        "Error code: 429 - 当前令牌每分钟最多请求 3 次，请稍后再试",
        "rate_limit",
        TRANSIENT_RETRYABLE,
    ),
    (
        "请求过于频繁，请稍后再试",
        "rate_limit",
        TRANSIENT_RETRYABLE,
    ),
    (
        "令牌额度已耗尽",
        "rate_limit",
        TRANSIENT_RETRYABLE,
    ),
    # --- 预算/上下文族 → budget_or_context --------------------------------
    ("maximum context length exceeded", "context_length_error", BUDGET_OR_CONTEXT),
    ("insufficient_quota: billing limit reached", "quota_error", BUDGET_OR_CONTEXT),
    # HTTP 402 欠费族（官方错误码表核实过的响应体形态，凭据已脱敏）：
    # DeepSeek "Insufficient Balance"、OpenRouter "insufficient credits"、
    # Anthropic billing_error——旧关键词表只认 quota/billing，这些文案曾全部
    # 落进 provider_protocol_error（见 errors.classify_exception 402 分支）。
    (
        "Error code: 402 - {'error': {'message': 'Insufficient Balance', 'code': 'insufficient_balance_error'}}",
        "quota_error",
        BUDGET_OR_CONTEXT,
    ),
    (
        "Error code: 402 - {'error': {'message': 'The account or API key has insufficient credits.', 'code': 'payment_required'}}",
        "quota_error",
        BUDGET_OR_CONTEXT,
    ),
    (
        "Error code: 402 - {'type': 'error', 'error': {'type': 'billing_error', 'message': 'There is an issue with your billing or payment information.'}}",
        "quota_error",
        BUDGET_OR_CONTEXT,
    ),
    # --- 永久族：鉴权 / schema 拒绝 / capability / 配置 --------------------
    ("401 unauthorized", "auth_error", PERMANENT),
    ("invalid params, duplicate tool_call id: call_1", "tool_protocol_error", PERMANENT),
    ("chat content is empty", "empty_content_error", PERMANENT),
    ("bad request: 400", "provider_protocol_error", PERMANENT),
    ("profile `primary` 不支持 tool support", "capability_error", PERMANENT),
    ("missing profile for role", "configuration_error", PERMANENT),
    # 本地文件系统 errno（重装依赖期间 httpx 读取缺失的 certifi/cacert.pem
    # 实测就是这个形态）：调用未到达 provider，归本地配置/环境错误而非
    # provider 协议错误。
    ("[Errno 2] No such file or directory", "configuration_error", PERMANENT),
    # 回归红线：网关瞬态 400 pattern 放宽后，真参数错误（schema/参数族 400、
    # 无渠道/分组调度词汇）仍 fail-closed 判死。
    (
        "Error code: 400 - invalid params: messages[0].content must be a string",
        "provider_protocol_error",
        PERMANENT,
    ),
    (
        "Error code: 400 - {'error': {'message': \"Invalid type for 'input[1]': expected string\"}}",
        "provider_protocol_error",
        PERMANENT,
    ),
    (
        "400 bad_request unknown parameter: stream_options.include_usage",
        "provider_protocol_error",
        PERMANENT,
    ),
    # --- 未知错误 fail-closed：保持不可重试，绝不放宽 ----------------------
    ("something completely unknown happened", "provider_protocol_error", PERMANENT),
]

_NON_LLM_CASES = [
    (Exception(message), category, disposition)
    for message, category, disposition in _CLASSIFICATION_TABLE
]


@pytest.mark.parametrize(
    ("message", "expected_category", "expected_disposition"),
    _NON_LLM_CASES,
    ids=[case[0][:32] for case in _CLASSIFICATION_TABLE],
)
def test_classification_table_bare_exceptions(message, expected_category, expected_disposition):
    classification = classify_error(Exception(message))

    assert classification.category == expected_category
    assert classification.disposition == expected_disposition


@pytest.mark.parametrize(
    ("exc", "expected_category", "expected_disposition"),
    [
        # provider 后端透传的 LLMError：完全尊重 retryable 标志。
        (
            LLMError("rate_limit_error", "Anthropic HTTP 429", retryable=True),
            "rate_limit_error",
            TRANSIENT_RETRYABLE,
        ),
        (
            LLMError("provider_error", "Anthropic HTTP 502", retryable=True),
            "provider_error",
            TRANSIENT_RETRYABLE,
        ),
        (
            LLMError("authentication_error", "Anthropic HTTP 401", retryable=False),
            "authentication_error",
            PERMANENT,
        ),
        (
            LLMError("invalid_request_error", "Anthropic HTTP 400", retryable=False),
            "invalid_request_error",
            PERMANENT,
        ),
        (LLMRouteGateTimeoutError(wait_seconds=2.0), "gate_timeout", TRANSIENT_RETRYABLE),
        (LLMOutputTruncatedError(), "output_truncated", BUDGET_OR_CONTEXT),
        (KeyboardInterrupt(), "user_interrupt", PERMANENT),
    ],
    ids=[
        "anthropic-429",
        "anthropic-502",
        "anthropic-401",
        "anthropic-400",
        "route-gate-timeout",
        "output-truncated",
        "user-interrupt",
    ],
)
def test_classification_table_llm_error_passthrough(exc, expected_category, expected_disposition):
    classification = classify_error(exc)

    assert classification.category == expected_category
    assert classification.disposition == expected_disposition
    # LLMError 输入零拷贝透传：调用方可继续用同一对象 raise；
    # 非 LLMError（如 KeyboardInterrupt）走归一化新建。
    if isinstance(exc, LLMError):
        assert classification.error is exc


def test_unknown_error_is_fail_closed_and_never_retryable():
    classification = classify_error(Exception("totally novel provider glitch"))

    assert classification.disposition == PERMANENT
    assert classification.retryable is False
    assert not classification.is_transient_retryable


def test_local_filesystem_enoent_is_configuration_error_not_provider_protocol():
    # 2026-11-10 生产事故形态：.venv 重装期间 httpx 构造 SSL 上下文时
    # certifi/cacert.pem 暂缺，裸 FileNotFoundError 被旧 catch-all 归为
    # provider_protocol_error，用户看到"provider 返回了协议或服务错误"。
    exc = FileNotFoundError(2, "No such file or directory")
    classification = classify_error(exc)

    assert classification.category == "configuration_error"
    assert classification.disposition == PERMANENT
    assert classification.error.details.get("errno") == 2
    assert classification.error.details.get("exceptionType") == "FileNotFoundError"
    assert "未到达 provider" in str(classification.error)


def test_local_filesystem_errno_message_form_is_configuration_error():
    classification = classify_error(Exception("[Errno 2] No such file or directory"))

    assert classification.category == "configuration_error"
    assert classification.error.details.get("errno") == 2


def test_transport_oserror_errnos_stay_network_error():
    # 只有本地文件系统 errno 归 configuration_error；连接重置仍是传输族。
    classification = classify_error(ConnectionResetError(104, "Connection reset by peer"))

    assert classification.category == "network_error"
    assert classification.disposition == TRANSIENT_RETRYABLE


def test_http_408_bare_exception_is_request_timeout_retryable():
    # classify_exception 的关键词表没有 408（会误归 provider_protocol_error）；
    # 集中分类器的显式规则层把它提升为 timeout 同族可重试。
    bare = classify_exception(Exception("HTTP 408"))
    assert bare.category == "provider_protocol_error"
    assert bare.retryable is False

    classification = classify_error(Exception("HTTP 408"))
    assert classification.category == "timeout"
    assert classification.disposition == TRANSIENT_RETRYABLE


def test_http_408_rule_ignores_digit_substrings():
    # "4080" 里的 408 不是独立 token，不得误命中。
    classification = classify_error(Exception("error code 4080 while streaming"))
    assert classification.disposition == PERMANENT


def test_http_408_rule_never_touches_llm_error_passthrough():
    # provider 后端透传的 LLMError 保持 retryable 判定平价，408 规则不生效。
    exc = LLMError("provider_protocol_error", "HTTP 408 from gateway", retryable=False)
    classification = classify_error(exc)
    assert classification.disposition == PERMANENT


def test_deepseek_thinking_roundtrip_rejection_is_transient_retryable():
    # 同一 body 实测重放必过（raw 直连/litellm/产品全链路均 200），该 400 属
    # 聚合网关路由非确定性拒绝，按服务端瞬态同体重试。
    message = (
        "Error code: 400 - {'error': {'message': 'The `reasoning_content` in "
        "the thinking mode must be passed back to the API'}}"
    )
    bare = classify_exception(Exception(message))
    assert bare.category == "server_error"
    assert bare.retryable is True
    assert bare.details.get("reasoningRoundtripRejection") is True

    classification = classify_error(Exception(message))
    assert classification.category == "server_error"
    assert classification.disposition == TRANSIENT_RETRYABLE


def test_thinking_roundtrip_rule_requires_full_phrase_conjunction():
    # 只命中部分短语（缺 "passed back"）时维持 fail-closed，不放宽 400。
    classification = classify_error(
        Exception("Error code: 400 - reasoning_content missing in thinking mode")
    )
    assert classification.category == "provider_protocol_error"
    assert classification.disposition == PERMANENT


# ---------------------------------------------------------------------------
# 聚合网关瞬态 400 / 中文限流文案（one-api/new-api 系）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "Error code: 400 - [{'error': {'message': '当前分组 default 下对于模型 gpt-4o 无可用渠道'}}]",
        "Error code: 400 - 无可用渠道 (request id: 2026091609001234567890)",
        "Error code: 400 - 模型 gpt-4o 无可用渠道",
        "no available channel for model gpt-4o (400)",
        "Error code: 400 - 渠道被禁用",
        "Error code: 400 - 该渠道已被禁用",
        "Error code: 400 - 渠道被管理员禁用，请稍后重试",
        "Error code: 400 - 渠道已停用",
    ],
)
def test_gateway_transient_400_channel_messages_are_retryable_server_error(message):
    # 网关渠道调度文案（即便带 "Error code: 400" 前缀）按服务端瞬态处理，
    # 进入 client 重试环而非确定性判死。
    bare = classify_exception(Exception(message))
    assert bare.category == "server_error", message
    assert bare.retryable is True, message
    assert bare.details.get("httpStatus") == 400, message
    assert bare.details.get("gatewayChannelTransient") is True, message

    classification = classify_error(Exception(message))
    assert classification.category == "server_error", message
    assert classification.disposition == TRANSIENT_RETRYABLE, message


@pytest.mark.parametrize(
    "message",
    [
        "当前令牌每分钟最多请求 3 次",
        "Error code: 429 - 当前令牌每分钟最多请求 3 次，请稍后再试",
        "每分钟只能请求 60 次",
        "请求过于频繁，请稍后再试",
        "请求频率超限，请稍后重试",
        "令牌额度已耗尽",
        "Error code: 403 - 令牌额度已用尽",
    ],
)
def test_chinese_rate_limit_messages_are_rate_limit_and_survive_evidence_gate(message):
    # 关键：中文文案不含 "429"/"rate limit"，集中分类器的 429 证据门必须把
    # errors.CHINESE_RATE_LIMIT_PHRASES 视为真限流证据，不得降级回 permanent。
    bare = classify_exception(Exception(message))
    assert bare.category == "rate_limit", message
    assert bare.retryable is True, message

    classification = classify_error(Exception(message))
    assert classification.category == "rate_limit", message
    assert classification.disposition == TRANSIENT_RETRYABLE, message
    assert classification.retryable is True, message


def test_gateway_400_patterns_stay_specific_to_real_param_errors():
    # 回归红线：pattern 放宽绝不吞掉真参数错误——"invalid params"/schema 类
    # 400（无渠道/分组调度词汇）仍 fail-closed（含既有 tool 协议优先级）。
    cases = [
        (
            "Error code: 400 - invalid params: messages[0].content must be a string",
            "provider_protocol_error",
        ),
        (
            "Error code: 400 - {'error': {'message': \"Invalid type for 'input[1]': expected string\"}}",
            "provider_protocol_error",
        ),
        (
            "400 bad_request unknown parameter: stream_options.include_usage",
            "provider_protocol_error",
        ),
        # 既有优先级不变：tool 协议错误先于 bad_request 关键词判定。
        ("invalid params, duplicate tool_call id: call_1", "tool_protocol_error"),
    ]
    for message, expected_category in cases:
        classification = classify_error(Exception(message))
        assert classification.category == expected_category, message
        assert classification.disposition == PERMANENT, message
        assert classification.retryable is False, message


def test_chinese_rate_limit_gate_does_not_relax_digit_substring_demotion():
    # "HTTP 1429" 这类无关数字子串仍被降级：中文短语证据门不放宽该判例。
    classification = classify_error(Exception("HTTP 1429 trace-id=1"))
    assert classification.category == "provider_protocol_error"
    assert classification.disposition == PERMANENT


# ---------------------------------------------------------------------------
# HTTP 429 显式规则（408 先例）：数字边界收紧 + litellm 类型证据补漏
# ---------------------------------------------------------------------------


def test_http_429_digit_substring_is_demoted_fail_closed():
    # 关键词表用子串判定，"1429" 会被误报成 rate_limit；显式规则要求 429
    # 是独立 token，纯子串命中降级回 provider_protocol_error fail-closed。
    bare = classify_exception(Exception("HTTP 1429 trace-id=1"))
    assert bare.category == "rate_limit"
    assert bare.retryable is True

    classification = classify_error(Exception("HTTP 1429 trace-id=1"))
    assert classification.category == "provider_protocol_error"
    assert classification.disposition == PERMANENT
    assert classification.retryable is False


def test_http_429_independent_token_and_phrase_stay_rate_limit():
    # 独立 token 与 "rate limit" 短语是合法证据，不受收紧影响。
    for message in (
        "HTTP 429 too many requests",
        "rate limit exceeded, retry later",
        "litellm.RateLimitError: Rate limit error: 429 Too Many Requests",
    ):
        classification = classify_error(Exception(message))
        assert classification.category == "rate_limit", message
        assert classification.disposition == TRANSIENT_RETRYABLE, message


def test_litellm_rate_limit_error_type_is_promoted_to_rate_limit():
    # litellm.RateLimitError 消息缺 "429"/"rate limit" 关键词时，关键词表会
    # 误归不可重试的 provider_protocol_error；类型证据补漏提升为
    # rate_limit 同族可重试（生产通道走 litellm）。
    pytest.importorskip("litellm")
    from litellm import RateLimitError as LiteLLMRateLimitError

    bare = classify_exception(
        LiteLLMRateLimitError(
            message="Too many requests, please retry later",
            model="review-model",
            llm_provider="openai",
        )
    )
    assert bare.category == "provider_protocol_error"
    assert bare.retryable is False

    classification = classify_error(
        LiteLLMRateLimitError(
            message="Too many requests, please retry later",
            model="review-model",
            llm_provider="openai",
        )
    )
    assert classification.category == "rate_limit"
    assert classification.disposition == TRANSIENT_RETRYABLE
    assert classification.retryable is True
    assert classification.error.details.get("httpStatus") == 429

    # 带关键词消息的 litellm 429 走关键词路径，同样落在 rate_limit。
    keyworded = classify_error(
        LiteLLMRateLimitError(
            message="Rate limit error: 429 Too Many Requests",
            model="review-model",
            llm_provider="openai",
        )
    )
    assert keyworded.category == "rate_limit"
    assert keyworded.disposition == TRANSIENT_RETRYABLE


def test_http_429_rules_never_touch_llm_error_passthrough():
    # provider 后端透传的 LLMError 保持 retryable/category 平价：429 收紧与
    # 类型提升都只作用于裸异常路径。
    passthrough = LLMError("rate_limit", "HTTP 1429 from gateway", retryable=True)
    classification = classify_error(passthrough)
    assert classification.category == "rate_limit"
    assert classification.error is passthrough

    cooldown = LLMError("rate_limit_cooldown", "gate cooldown rejection", retryable=True)
    classification = classify_error(cooldown)
    assert classification.category == "rate_limit_cooldown"
    assert classification.error is cooldown


def test_disposition_stays_parity_with_legacy_retryable_flag():
    # 平价不变式（408 显式规则与 429 显式规则除外）：transient_retryable ⟺
    # 旧 retryable。
    samples = [Exception(case[0]) for case in _CLASSIFICATION_TABLE]
    samples.extend(
        [
            LLMError("rate_limit_error", "429", retryable=True),
            LLMError("authentication_error", "401", retryable=False),
            LLMRouteGateTimeoutError(wait_seconds=1.0),
            LLMOutputTruncatedError(),
        ]
    )
    for sample in samples:
        classification = classify_error(sample)
        legacy = classify_exception(sample)
        if legacy.retryable:
            assert classification.is_transient_retryable, sample
        else:
            assert not classification.is_transient_retryable, sample
        assert classification.retryable is legacy.retryable


# ---------------------------------------------------------------------------
# review runners 三函数 parity（改造前后的对外行为逐一对齐）
# ---------------------------------------------------------------------------


@pytest.fixture()
def review_runners_module():
    from core.web.services.team_workflow import llm_review_runners

    return llm_review_runners


def _review_error_samples(module):
    """(名称, 异常, 期望 category, 期望 is_recoverable) 样例集。"""

    return [
        (
            "review_timeout",
            module.ReviewLLMTimeoutError(purpose="pairwise", timeout_seconds=1.0),
            "timeout",
            False,
        ),
        (
            "gate_timeout",
            module.ReviewLLMGateTimeoutError(
                purpose="pairwise", model_ref="m-1", wait_seconds=1.0
            ),
            "llm_gate_rejected",
            True,
        ),
        (
            "rate_limit_cooldown",
            module.ReviewLLMRateLimitCooldownError(
                purpose="pairwise", model_ref="m-1", cooldown_remaining_seconds=1.0
            ),
            "llm_gate_rejected",
            True,
        ),
        ("contract_validation", ContractValidationError("bad json"), "contract_validation", False),
        ("llm_retryable", LLMError("rate_limit", "429", retryable=True), "provider_error", False),
        ("llm_permanent", LLMError("auth_error", "401", retryable=False), "provider_error", False),
        ("runtime_error", RuntimeError("boom"), "runtime_error", False),
        ("runtime_value_error", ValueError("bad value"), "runtime_error", False),
        (
            "runtime_transport_like",
            Exception("connection reset by peer"),
            "runtime_error",
            False,
        ),
    ]


def test_review_llm_error_category_parity(review_runners_module):
    for name, exc, expected, _ in _review_error_samples(review_runners_module):
        assert review_runners_module._review_llm_error_category(exc) == expected, name


def test_is_recoverable_review_llm_gate_error_parity(review_runners_module):
    for name, exc, _, expected in _review_error_samples(review_runners_module):
        assert (
            review_runners_module.is_recoverable_review_llm_gate_error(exc) is expected
        ), name


def test_maybe_record_provider_rate_limit_parity(review_runners_module, monkeypatch):
    # 判定范围锁定：provider 429 传输族（Anthropic native 透传的
    # ``rate_limit_error`` 与 litellm/关键词路径归一的 ``rate_limit``）打开
    # 模型 cooldown；gate 快速失败异常与其它传输错误绝不触发记录，风暴不
    # 延长窗口；纯子串 "1429" 不是 429，同样不触发。
    recorded: list[str] = []
    monkeypatch.setattr(
        review_runners_module, "_record_model_rate_limit", lambda ref: recorded.append(ref)
    )

    cases = [
        (LLMError("rate_limit_error", "Anthropic HTTP 429", retryable=True), True),
        (LLMError("rate_limit", "429 too many requests", retryable=True), True),
        (RuntimeError("HTTP 429 too many requests"), True),
        (
            review_runners_module.ReviewLLMRateLimitCooldownError(
                purpose="p", model_ref="m", cooldown_remaining_seconds=1.0
            ),
            False,
        ),
        (
            review_runners_module.ReviewLLMGateTimeoutError(
                purpose="p", model_ref="m", wait_seconds=1.0
            ),
            False,
        ),
        (LLMError("server_error", "502", retryable=True), False),
        (RuntimeError("HTTP 1429 trace-id=1"), False),
    ]
    for exc, should_record in cases:
        recorded.clear()
        review_runners_module._maybe_record_provider_rate_limit(exc, model_ref="m-1")
        assert bool(recorded) is should_record, exc


def test_review_error_disposition_view(review_runners_module):
    # 失败事件/dump 新增 disposition 视图：429 → transient，schema 拒绝 →
    # permanent，上下文超限 → budget_or_context。
    assert (
        review_runners_module._review_llm_error_disposition(
            LLMError("rate_limit", "429", retryable=True)
        )
        == TRANSIENT_RETRYABLE
    )
    assert (
        review_runners_module._review_llm_error_disposition(
            ContractValidationError("did not return valid JSON")
        )
        == PERMANENT
    )
    assert (
        review_runners_module._review_llm_error_disposition(
            LLMError("context_length_error", "too long", retryable=False)
        )
        == BUDGET_OR_CONTEXT
    )


# ---------------------------------------------------------------------------
# client 重试事件 fields 携带 disposition
# ---------------------------------------------------------------------------


def _retry_event_fields(llm_error: LLMError, disposition=None):
    return _llm_retry_event_fields(
        role="primary",
        profile_id="profile-1",
        provider="openai",
        model="gpt-test",
        message_count=2,
        tool_count=0,
        metadata=None,
        attempt=1,
        max_attempts=3,
        llm_error=llm_error,
        disposition=disposition,
    )


def test_retry_event_fields_carry_error_disposition():
    fields = _retry_event_fields(LLMError("rate_limit", "429", retryable=True))
    assert fields["errorDisposition"] == TRANSIENT_RETRYABLE

    fields = _retry_event_fields(LLMError("auth_error", "401", retryable=False))
    assert fields["errorDisposition"] == PERMANENT

    fields = _retry_event_fields(
        LLMError("context_length_error", "too long", retryable=False)
    )
    assert fields["errorDisposition"] == BUDGET_OR_CONTEXT


def test_retry_event_fields_disposition_falls_back_to_central_classifier():
    # 调用方未显式传 disposition 时（如 cancelled 分支），fields 构造器
    # 内部走集中分类器兜底。
    fields = _retry_event_fields(LLMError("server_error", "503", retryable=True), None)
    assert fields["errorDisposition"] == TRANSIENT_RETRYABLE


# ---------------------------------------------------------------------------
# Challenge receipt 失败：新异常类型 + RuntimeError 兼容
# ---------------------------------------------------------------------------


def _receipt_capture(failure_code: str):
    return SimpleNamespace(challenge_receipt_failure_code=failure_code)


def test_challenge_receipt_failure_error_type_and_fields():
    from core.web.services.session.worker import ChallengeReceiptFailureError

    exc = ChallengeReceiptFailureError("challenge_receipt_context_invalid")
    assert isinstance(exc, RuntimeError)
    assert exc.failure_code == "challenge_receipt_context_invalid"
    assert exc.category == "challenge_receipt_failure"
    assert exc.disposition == PERMANENT
    assert str(exc) == "challenge_receipt_context_invalid"


def test_raise_for_challenge_receipt_failure_raises_typed_error():
    from core.web.services.session.worker import (
        ChallengeReceiptFailureError,
        _raise_for_challenge_receipt_failure,
    )

    with pytest.raises(ChallengeReceiptFailureError) as exc_info:
        _raise_for_challenge_receipt_failure(
            _receipt_capture("challenge_receipt_durable_enqueue_failed")
        )
    assert exc_info.value.failure_code == "challenge_receipt_durable_enqueue_failed"
    assert exc_info.value.disposition == PERMANENT


def test_raise_for_challenge_receipt_failure_stays_runtime_error_compatible():
    # 既有 catch 方（except RuntimeError / pytest.raises(RuntimeError)）兼容。
    from core.web.services.session.worker import _raise_for_challenge_receipt_failure

    with pytest.raises(RuntimeError, match="challenge_model_invocation_receipt_missing"):
        _raise_for_challenge_receipt_failure(
            _receipt_capture("challenge_model_invocation_receipt_missing")
        )


def test_raise_for_challenge_receipt_failure_noop_without_code():
    from core.web.services.session.worker import _raise_for_challenge_receipt_failure

    _raise_for_challenge_receipt_failure(SimpleNamespace(challenge_receipt_failure_code=""))
    _raise_for_challenge_receipt_failure(SimpleNamespace(challenge_receipt_failure_code=None))


# ---------------------------------------------------------------------------
# auth 判定收紧：裸子串（authorizer / 4013 / request id 里的 401 文案）不再
# 误判；结构化状态码（对象携带或 "HTTP <code>" 形态）优先于文案子串。
# ---------------------------------------------------------------------------


class _StatusedError(Exception):
    """模拟 openai/litellm 包装异常：对象自身携带上游 status_code。"""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


@pytest.mark.parametrize(
    "message",
    [
        "authorizer rejected the request",
        "request id: req-4013 failed upstream",
        "trace 1401 done, nothing to see",
    ],
)
def test_auth_bare_substrings_no_longer_classify_auth_error(message):
    normalized = classify_exception(Exception(message))
    assert normalized.category != "auth_error", message


@pytest.mark.parametrize(
    "message",
    [
        "401 unauthorized",
        "authentication failed upstream",
        "invalid api key supplied",
        "invalid_api_key: bad credential",
        "API key not valid. Please pass a valid API key.",
        "Incorrect API key provided",
        "HTTP 403 forbidden for this key",
    ],
)
def test_specific_auth_evidence_still_classifies_auth_error(message):
    normalized = classify_exception(Exception(message))
    assert normalized.category == "auth_error", message
    assert normalized.retryable is False


def test_upstream_status_code_wins_over_message_substrings():
    # 真 401（对象携带）+ 文案里夹带 "400"：结构化状态码优先，归 auth_error，
    # 不被 bad_request 关键词表的 "400" 子串抢走。
    exc = _StatusedError("gateway logged 400 earlier, invalid authorization header", status_code=401)
    normalized = classify_exception(exc)
    assert normalized.category == "auth_error"
    assert normalized.retryable is False
    assert normalized.details.get("httpStatus") == 401

    # 反向："invalid authorization header" 文案 + 上游 400 是协议错误而非
    # 认证失败（裸 "auth" 子串已收紧，400 由结构化状态码确定性归类）。
    exc_400 = _StatusedError("invalid authorization header", status_code=400)
    normalized_400 = classify_exception(exc_400)
    assert normalized_400.category == "provider_protocol_error"
    assert normalized_400.retryable is False
    assert normalized_400.details.get("httpStatus") == 400


def test_message_structured_status_evidence_wins_over_loose_digits():
    # 消息形态 "HTTP 401 ... 400 ..."：结构化证据 401 优先于裸 "400" 子串。
    normalized = classify_exception(Exception("upstream returned HTTP 401 after retrying a 400"))
    assert normalized.category == "auth_error"

    # 无结构化命中的 3 位数不再是认证证据："HTTP 1429"、"tag=4013" 不落 auth。
    bare = classify_exception(Exception("trace HTTP 1429 tag=4013"))
    assert bare.category != "auth_error"


def test_litellm_rate_limit_object_status_does_not_short_circuit_keyword_table():
    # litellm.RateLimitError 对象自带 status_code=429：结构化状态码块只覆盖
    # 401/403/400，429 仍走关键词表（bare 维持 provider_protocol_error，类型
    # 证据提升由 error_classification 负责），保证既有判例零漂移。
    pytest.importorskip("litellm")
    from litellm import RateLimitError as LiteLLMRateLimitError

    bare = classify_exception(
        LiteLLMRateLimitError(
            message="Too many requests, please retry later",
            model="review-model",
            llm_provider="openai",
        )
    )
    assert bare.category == "provider_protocol_error"
    assert bare.retryable is False


# ---------------------------------------------------------------------------
# HTTP 402 欠费分类：关键词表补 balance/credit 字样 + 结构化状态块 402 分支。
# 欠费（quota_error/不可重试）与认证（401/403）、限流（429）、请求参数错误
# （400）语义不同：重发同一请求必然复现，恢复动作是充值/换凭据。
# ---------------------------------------------------------------------------


def test_http_402_statused_exception_is_quota_error_never_auth_or_rate_limit():
    # 对象携带 status_code=402 且文案无欠费关键词（部分网关只回
    # "Payment Required"）：由结构化状态块的新 402 分支定类，细节记 httpStatus。
    exc = _StatusedError("Error code: 402 - Payment Required", status_code=402)
    bare = classify_exception(exc)
    assert bare.category == "quota_error"
    assert bare.retryable is False
    assert bare.details.get("httpStatus") == 402

    classification = classify_error(exc)
    assert classification.category == "quota_error"
    assert classification.disposition == BUDGET_OR_CONTEXT
    assert classification.retryable is False
    # 红线：不得落到请求参数错误 / 认证失败 / 限流。
    assert bare.category != "provider_protocol_error"
    assert bare.category != "auth_error"
    assert bare.category != "rate_limit"


@pytest.mark.parametrize(
    "message",
    [
        "Error code: 402 - {'error': {'message': 'Insufficient Balance', 'code': 'insufficient_balance_error'}}",
        "Error code: 402 - {'error': {'message': 'The account or API key has insufficient credits.', 'code': 'payment_required'}}",
        "Error code: 402 - {'type': 'error', 'error': {'type': 'billing_error', 'message': 'There is an issue with your billing or payment information.'}}",
    ],
    ids=["deepseek-402", "openrouter-402", "anthropic-402"],
)
def test_http_402_vendor_bodies_classify_quota_error(message):
    # 回归红线：402 欠费文案此前整批落 provider_protocol_error（兜底），修复
    # 后必须是 quota_error，且绝不落认证/限流/请求参数错误。
    bare = classify_exception(Exception(message))
    assert bare.category == "quota_error", message
    assert bare.retryable is False, message
    assert bare.category != "provider_protocol_error", message
    assert bare.category != "auth_error", message
    assert bare.category != "rate_limit", message

    classification = classify_error(Exception(message))
    assert classification.category == "quota_error", message
    assert classification.disposition == BUDGET_OR_CONTEXT, message


def test_http_402_statused_error_with_balance_message_prefers_keyword_path():
    # 对象携带 402 且文案含 "Insufficient Balance"：关键词表先于结构化状态块
    # 命中，同为 quota_error（与既有先关键词后状态码的分支顺序一致）。
    bare = classify_exception(_StatusedError("Insufficient Balance", status_code=402))
    assert bare.category == "quota_error"
    assert bare.retryable is False


@pytest.mark.parametrize(
    "message",
    [
        "Error code: 4020 - upstream trace anomaly",
        "HTTP 4020 gateway logged an odd status",
        "trace id 40210 completed",
    ],
)
def test_http_402_digit_neighbors_do_not_trigger_quota(message):
    # "4020"/"40210" 不是独立 402 token：结构化状态码词边界要求三位数后紧跟
    # 非数字，纯数字邻居不得把无关数字误判成欠费。
    bare = classify_exception(Exception(message))
    assert bare.category != "quota_error", message
    classification = classify_error(Exception(message))
    assert classification.category == "provider_protocol_error", message
    assert classification.disposition == PERMANENT, message


def test_gateway_chinese_quota_phrase_stays_rate_limit_not_quota():
    # 红线（两层语义不同，防误并）：one-api/new-api 系网关的「令牌额度已耗尽」
    # 是中转令牌调度语义（可换 key/等待），仍按限流可重试处理；新欠费关键词
    # （balance/credit）不得把它吞进 quota_error。
    message = "令牌额度已耗尽"
    bare = classify_exception(Exception(message))
    assert bare.category == "rate_limit"
    assert bare.retryable is True

    classification = classify_error(Exception(message))
    assert classification.category == "rate_limit"
    assert classification.disposition == TRANSIENT_RETRYABLE


def test_litellm_payment_required_error_classifies_quota_error():
    # litellm 通道（生产 chat_completions 路径）：1.113.1 的 openai 兼容映射
    # 对 402 抛 PaymentRequiredError（对象自带 status_code=402）。
    pytest.importorskip("litellm")
    from litellm import PaymentRequiredError as LiteLLMPaymentRequiredError

    # 带 DeepSeek 欠费文案：关键词路径命中。
    keyworded = classify_error(
        LiteLLMPaymentRequiredError(
            message="Error code: 402 - Insufficient Balance",
            model="review-model",
            llm_provider="openai",
        )
    )
    assert keyworded.category == "quota_error"
    assert keyworded.disposition == BUDGET_OR_CONTEXT
    assert keyworded.retryable is False

    # 文案无欠费关键词（litellm 包装消息只带状态码）：结构化 402 分支兜底，
    # 不再落 provider_protocol_error，细节记 httpStatus=402。
    bare = classify_exception(
        LiteLLMPaymentRequiredError(
            message="Error code: 402 - upstream declined the request",
            model="review-model",
            llm_provider="openai",
        )
    )
    assert bare.category == "quota_error"
    assert bare.retryable is False
    assert bare.details.get("httpStatus") == 402

    neutral = classify_error(
        LiteLLMPaymentRequiredError(
            message="Error code: 402 - upstream declined the request",
            model="review-model",
            llm_provider="openai",
        )
    )
    assert neutral.category == "quota_error"
    assert neutral.disposition == BUDGET_OR_CONTEXT


def test_deepseek_raw_backend_402_response_classifies_quota_error(monkeypatch):
    # 真实 HTTP 客户端路径端到端：本地桩 HTTP 服务返回 402 + DeepSeek 脱敏
    # 响应体，生产 DeepSeek raw 后端（openai SDK，_deepseek_completion_backend
    # 同款）收到后抛 APIStatusError（对象携带 status_code=402，str 为
    # "Error code: 402 - Insufficient Balance"），按欠费归 quota_error。
    # 桩服务写法照 tests/test_llm_stream_http_timing.py 的现有模式。
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            body = json.dumps(
                {
                    "error": {
                        "message": "Insufficient Balance",
                        "code": "insufficient_balance_error",
                    }
                }
            ).encode("utf-8")
            self.send_response(402)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    _host, port = server.server_address

    # _deepseek_completion_backend 会把回环地址追加进 NO_PROXY 环境变量；
    # monkeypatch 登记原值，测试结束后自动恢复，不泄漏到其它用例。
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, os.environ.get(name, ""))

    caught = None
    try:
        try:
            _deepseek_completion_backend(
                {
                    "base_url": f"http://127.0.0.1:{port}/v1",
                    "api_key": "sk-redacted-test",
                    "model": "deepseek/deepseek-chat",
                    "messages": [{"role": "user", "content": "ping"}],
                    "stream": False,
                }
            )
        except Exception as exc:  # noqa: BLE001 - 断言前的分类即测试目标
            caught = exc
    finally:
        server.server_close()
    thread.join(timeout=2)

    assert caught is not None
    # openai SDK 的状态码映射表没有 402，抛通用 APIStatusError（保留
    # status_code 属性），这正是结构化 402 证据的来源。
    assert getattr(caught, "status_code", None) == 402

    bare = classify_exception(caught)
    assert bare.category == "quota_error"
    assert bare.retryable is False

    classification = classify_error(caught)
    assert classification.category == "quota_error"
    assert classification.disposition == BUDGET_OR_CONTEXT
    assert classification.retryable is False
