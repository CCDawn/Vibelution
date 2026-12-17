"""流式请求被停止/放弃后，per-client 请求槽位与底层流必须可靠释放。

回归背景（2026-12-17 事故 A）：一轮流式输出途中用户按停止，取消在外层
消费循环的检查点触发，内层流生成器被放弃而不是自行收尾；
``_CancellableProviderStream`` 没有 ``__del__``，finish() 从未运行，
该会话缓存的 LLM 客户端请求槽位（client_request_lock）被永久占住，
后续每轮都等满 120 秒后 gate_timeout。修复后：消费循环的 finally 在
每条退出路径确定性关闭 attempt 的流生成器链，包装流另加 GC 兜底。
"""

import gc
import threading
import time

import pytest

from core.llm.client import LLMClient, llm_cancel_context
from core.llm.types import LLMError
from tests.helpers.isolated_config import isolated_settings_config


def make_config(**kwargs):
    kwargs.setdefault("llm.profiles.primary.contract", "tool_chat")
    kwargs.setdefault("llm.profiles.primary.streaming", True)
    kwargs.setdefault("llm.profiles.primary.tool_calling_mode", "auto")
    kwargs.setdefault("llm.profiles.primary.transport", "chat_completions")
    return isolated_settings_config(**kwargs)


def _relay_stream_config():
    return make_config(
        **{
            "llm.providers.default.kind": "relay",
            "llm.providers.default.api_key": "test-key",
            "llm.providers.default.base_url": "https://relay.example.test/v1",
            "llm.profiles.primary.provider_id": "default",
            "llm.profiles.primary.model": "chat-model",
            "llm.profiles.primary.retry_policy.max_attempts": 1,
        }
    )


class _FakeHTTPHandler:
    def __init__(self, observed: dict) -> None:
        self._observed = observed

    def close(self):
        self._observed["handler_closed"] = True


def _wait_for_slot(client, timeout: float = 2.0) -> bool:
    """轮询等待请求槽位回到可用状态（避免对释放时序的硬编码假设）。"""

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if client._cancellable_completion_stream_lock.acquire(blocking=False):
            client._cancellable_completion_stream_lock.release()
            return True
        time.sleep(0.02)
    return False


def _wait_for(condition, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def test_stream_cancel_mid_stream_releases_request_lock_and_closes_provider_stream(
    monkeypatch,
):
    """流到一半按停止：取消后同一客户端的下一次请求必须立即拿到槽位。

    复刻产品停止路径：消费循环拿到一个增量后置停止原因，再次拉取时取消
    在外层检查点触发（内层生成器只是被放弃，没有机会自己收尾）。
    """

    import litellm

    from core.llm import client as client_module

    config = _relay_stream_config()
    monkeypatch.setattr(client_module, "_llm_route_gate_wait_seconds", lambda: 0.5)
    monkeypatch.setattr(client_module, "_sleep_with_llm_cancel_check", lambda _s: None)
    observed = {"calls": 0, "handler_closed": False, "stream_closed": False}
    cancelled = {"reason": ""}

    monkeypatch.setattr(
        "core.llm.client._new_cancellable_completion_http_handler",
        lambda _payload: _FakeHTTPHandler(observed),
    )

    def completion(**kwargs):
        observed["calls"] += 1
        call_index = observed["calls"]

        def stream():
            try:
                if call_index == 1:
                    # 只产出一个增量后即悬挂：产品停止路径下消费者不再拉取，
                    # 这条流必须靠清理链关闭而不是等下一个拉取。
                    yield {"choices": [{"index": 0, "delta": {"content": "partial"}}]}
                else:
                    yield {"choices": [{"index": 0, "delta": {"content": "next"}}]}
                    yield {
                        "choices": [
                            {"index": 0, "delta": {}, "finish_reason": "stop"}
                        ]
                    }
            finally:
                observed["stream_closed"] = True

        return stream()

    monkeypatch.setattr(litellm, "completion", completion, raising=False)

    client = LLMClient(config=config)
    error = None
    first_type = None
    with llm_cancel_context(
        lambda: cancelled["reason"], enable_chat_provider_abort=True
    ):
        stream = client.stream_events([{"role": "user", "content": "ping"}])
        first = next(stream)
        first_type = first.type
        # 用户按停止。
        cancelled["reason"] = "user stopped"
        with pytest.raises(LLMError) as exc_info:
            next(stream)
        error = exc_info.value

    assert first_type == "text_delta"
    assert error is not None and error.category == "cancelled"
    # 这里不断言注入句柄被 watcher 关闭：本用例的 chunk 全在内存，消费者
    # 检查点总在 watcher 的 50ms tick 之前触发取消（产品里流阻塞在
    # provider 读上时才由 watcher 关句柄，已有专门测试覆盖该机制）。
    # 底层 provider 流已被关闭（不再悬挂在 yield 上等一个不会来的拉取）。
    assert _wait_for(lambda: observed["stream_closed"])
    # 核心回归断言：请求槽位已归还，同客户端的下一轮请求可以立即发送。
    assert _wait_for_slot(client), (
        "request slot stayed held after mid-stream cancel; "
        "next turn would wait the full gate budget and fail with gate_timeout"
    )

    with llm_cancel_context(lambda: "", enable_chat_provider_abort=True):
        chunks = list(client.stream_events([{"role": "user", "content": "again"}]))
    assert observed["calls"] == 2
    assert [chunk.type for chunk in chunks][-1] == "done"


def test_abandoned_stream_generator_releases_lock_on_garbage_collection(monkeypatch):
    """消费者放弃生成器且取消从未到达内层时，GC 兜底也要归还槽位。"""

    import litellm

    from core.llm import client as client_module

    config = _relay_stream_config()
    monkeypatch.setattr(client_module, "_llm_route_gate_wait_seconds", lambda: 0.5)
    monkeypatch.setattr(client_module, "_sleep_with_llm_cancel_check", lambda _s: None)
    observed = {"calls": 0, "stream_closed": False}

    monkeypatch.setattr(
        "core.llm.client._new_cancellable_completion_http_handler",
        lambda _payload: _FakeHTTPHandler(observed),
    )

    def completion(**_kwargs):
        observed["calls"] += 1

        def stream():
            try:
                yield {"choices": [{"index": 0, "delta": {"content": "partial"}}]}
                raise AssertionError("consumer must never pull the abandoned stream again")
            finally:
                observed["stream_closed"] = True

        return stream()

    monkeypatch.setattr(litellm, "completion", completion, raising=False)

    client = LLMClient(config=config)
    with llm_cancel_context(lambda: "", enable_chat_provider_abort=True):
        stream = client.stream_events([{"role": "user", "content": "ping"}])
        first = next(stream)
        assert first.type == "text_delta"
        # 模拟上游异常导致消费者直接放弃：不 close、不再拉取。
        del stream
        gc.collect()

    assert _wait_for(lambda: observed["stream_closed"])
    assert _wait_for_slot(client), (
        "abandoned stream generator kept the client request slot after GC"
    )


def test_cancellable_provider_stream_close_runs_while_cancel_active():
    """取消进行中清理照常执行：close 幂等、finish 只跑一次、槽位归还。"""

    from core.llm import client as client_module

    lock = threading.Lock()
    lock.acquire()
    state = {"finish_count": 0, "close_count": 0}

    class _ClosableIterator:
        def __iter__(self):
            return self

        def __next__(self):
            return "x"

        def close(self):
            state["close_count"] += 1

    def finish():
        if state["finish_count"]:
            return
        state["finish_count"] += 1
        lock.release()

    wrapper = client_module._CancellableProviderStream(_ClosableIterator(), finish)
    with llm_cancel_context(lambda: "user stopped"):
        wrapper.close()
        wrapper.close()

    assert state["close_count"] == 2
    assert state["finish_count"] == 1
    assert not lock.locked()


def test_cancellable_provider_stream_releases_slot_on_garbage_collection():
    """__del__ 兜底：从未 close 的包装流被回收时归还槽位并关闭底层流。"""

    from core.llm import client as client_module

    lock = threading.Lock()
    lock.acquire()
    state = {"finish_count": 0, "close_count": 0}

    class _ClosableIterator:
        def __iter__(self):
            return self

        def __next__(self):
            return "x"

        def close(self):
            state["close_count"] += 1

    def finish():
        state["finish_count"] += 1
        lock.release()

    wrapper = client_module._CancellableProviderStream(_ClosableIterator(), finish)
    assert wrapper is not None
    del wrapper
    gc.collect()

    assert state["close_count"] == 1
    assert state["finish_count"] == 1
    assert not lock.locked()
