"""Contracts shared by native session delivery and the server personal assistant."""

import json

import httpx
import pytest

from core.llm.client import LLMClient
from core.llm.error_classification import classify_error
from core.llm.types import LLMError, StreamChunk, ToolCall
from core.web.services import session_service
from tests.helpers.isolated_config import isolated_settings_config


def test_multiline_review_survives_terminal_and_display_gates():
    records = [{"id": str(n), "pass": False, "evidence": "需复核"} for n in range(4)]
    answer = json.dumps(records, ensure_ascii=False, indent=2)
    result = {"status": "completed", "raw_output": answer}
    assert session_service._visible_reply_candidate(result) == answer
    assert session_service._is_session_turn_terminal(result)
    assert session_service._format_visible_reply(result) == answer
    assert not session_service._is_session_turn_terminal(
        {"status": "completed", "raw_output": ""}
    )
    assert not session_service._is_session_turn_terminal(
        dict(result, outcome="progress")
    )


@pytest.mark.parametrize(
    "exc",
    [
        TimeoutError(),
        httpx.ReadTimeout(""),
        httpx.ConnectTimeout("Request timed out."),
        RuntimeError("Request timed out."),
        ConnectionResetError(),
        ConnectionError("Connection error."),
    ],
)
def test_transport_retry_uses_one_request_budget(monkeypatch, exc):
    calls = []

    def backend(payload):
        calls.append(payload["messages"])
        if len(calls) == 1:
            raise exc
        return iter(
            [
                {"choices": [{"delta": {"content": "ok"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ]
        )

    monkeypatch.setattr("core.llm.client.time.sleep", lambda _: None)
    client = make_client(backend)
    chunks = list(client.stream_events([{"role": "user", "content": "hello"}]))
    assert [c.text for c in chunks if c.type == "text_delta"] == ["ok"]
    assert len(calls) == 2 and calls[0] == calls[1]


def make_client(backend):
    config = isolated_settings_config(
        **{
            "llm.providers.default.kind": "local",
            "llm.providers.default.requires_api_key": False,
            "llm.providers.default.base_url": "http://127.0.0.1:8000/v1",
            "llm.profiles.primary.provider_id": "default",
            "llm.profiles.primary.model": "qwen-32b-awq",
            "llm.profiles.primary.transport": "chat_completions",
            "llm.profiles.primary.streaming": True,
            "llm.profiles.primary.retry_policy.max_attempts": 2,
            "llm.profiles.primary.retry_policy.backoff_base_seconds": 0.1,
        }
    )
    return LLMClient(config=config, backend=backend)


@pytest.mark.parametrize("disabled,count", [(True, 1), (False, 2)])
def test_timeout_budget_can_be_disabled(monkeypatch, disabled, count):
    calls = []

    def backend(_payload):
        calls.append(1)
        raise TimeoutError("Request timed out.")

    monkeypatch.setattr("core.llm.client.time.sleep", lambda _: None)
    with pytest.raises(LLMError) as error:
        list(
            make_client(backend).stream_events(
                [{"role": "user", "content": "hello"}],
                metadata={"disableAutomaticRetries": disabled},
            )
        )
    assert error.value.category == "timeout"
    assert len(calls) == count


def test_disconnect_after_final_tool_call_never_replays(monkeypatch):
    attempts = []
    client = make_client(lambda _: None)

    def broken():
        yield StreamChunk(
            type="tool_call_final", tool_calls=[ToolCall(id="one", name="save")]
        )
        raise ConnectionResetError("connection reset")

    def stream(*args, **kwargs):
        attempts.append(1)
        return broken(), lambda: True, lambda: True, lambda: None

    monkeypatch.setattr(client, "_stream_attempt", stream)
    events = client.stream_events([{"role": "user", "content": "hello"}])
    assert next(events).type == "tool_call_final"
    with pytest.raises(LLMError) as error:
        next(events)
    assert not error.value.retryable
    assert error.value.details["retryBlocked"] == "tool_call_delivered"
    assert len(attempts) == 1


@pytest.mark.parametrize(
    "exc",
    [
        LLMError("network_error", "partial", retryable=False),
        RuntimeError("invalid api key"),
        RuntimeError("quota exhausted"),
        RuntimeError("Bad request: Request timed out."),
        RuntimeError("invalid packet"),
    ],
)
def test_permanent_errors_remain_permanent(exc):
    assert not classify_error(exc).is_transient_retryable
