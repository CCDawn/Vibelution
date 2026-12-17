"""Regression tests for incremental stream thought/response sanitize cadence."""

from __future__ import annotations

from types import SimpleNamespace

from core.chat.chat_task_types import trim_lines
from core.web.services import session_service
from core.web.services.session import stream_capture


def _stub_ui() -> SimpleNamespace:
    return SimpleNamespace(
        stream_thought=lambda *args, **kwargs: None,
        clear_thought_stream=lambda *args, **kwargs: None,
        stream_response=lambda *args, **kwargs: None,
        clear_response_stream=lambda *args, **kwargs: None,
        set_pet_mental_state=lambda *args, **kwargs: None,
    )


def test_thought_stream_sanitizer_chars_are_linear_in_total_text(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    counters = {"total": 0, "max": 0, "calls": 0}
    original_full = session_service.sanitize_assistant_thought_text
    original_delta = session_service.sanitize_assistant_thought_delta_text

    def counted(original):
        def wrapper(value, *args, **kwargs):
            size = len(str(value or ""))
            counters["total"] += size
            counters["max"] = max(counters["max"], size)
            counters["calls"] += 1
            return original(value, *args, **kwargs)

        return wrapper

    monkeypatch.setattr(
        session_service,
        "sanitize_assistant_thought_text",
        counted(original_full),
    )
    monkeypatch.setattr(
        session_service,
        "sanitize_assistant_thought_delta_text",
        counted(original_delta),
    )
    stub_ui = _stub_ui()
    monkeypatch.setattr("core.ui.get_ui", lambda: stub_ui)
    # Isolate streaming cadence from the one-off journal commit at turn close.
    monkeypatch.setattr(
        stream_capture,
        "_commit_session_capture_reasoning_segments",
        lambda *_args, **_kwargs: 0,
    )
    monkeypatch.setattr(
        stream_capture,
        "_commit_session_capture_assistant_segment",
        lambda *_args, **_kwargs: None,
    )
    deltas = [
        f"第{index:03d}段推理：检查配置、日志与投影链路，确认缓存前缀和回放顺序都保持一致。\n"
        for index in range(120)
    ]
    total_chars = sum(len(item) for item in deltas)
    session_id = "cadence-thought-linear"
    capture = session_service.SessionTurnCapture(session_id=session_id, turn_id="cadence-t1")
    try:
        with session_service._capture_session_ui_stream(session_id, capture):
            for delta in deltas:
                stub_ui.stream_thought(delta, done=False)
            stub_ui.stream_thought("", done=True)
        live_state = session_service._snapshot_session_live_output(session_id)
        assert live_state is not None
        assert capture.thought == "".join(deltas)
        assert live_state.thought == "".join(deltas).strip()
    finally:
        session_service._clear_session_live_output(session_id)

    assert counters["calls"] > 0
    # Baseline rescans the growing cumulative text several times per delta
    # (O(N * T)); incremental cleaning stays proportional to the text itself.
    assert counters["total"] <= 3 * total_chars
    assert counters["max"] <= max(len(item) for item in deltas) * 4 + 64


def test_response_stream_sanitizer_chars_are_linear_in_total_text(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    counters = {"total": 0, "max": 0, "calls": 0}
    original_full = session_service.sanitize_assistant_visible_text
    original_delta = session_service.sanitize_assistant_visible_delta_text

    def counted(original):
        def wrapper(value, *args, **kwargs):
            size = len(str(value or ""))
            counters["total"] += size
            counters["max"] = max(counters["max"], size)
            counters["calls"] += 1
            return original(value, *args, **kwargs)

        return wrapper

    monkeypatch.setattr(
        session_service,
        "sanitize_assistant_visible_text",
        counted(original_full),
    )
    monkeypatch.setattr(
        session_service,
        "sanitize_assistant_visible_delta_text",
        counted(original_delta),
    )
    stub_ui = _stub_ui()
    monkeypatch.setattr("core.ui.get_ui", lambda: stub_ui)
    monkeypatch.setattr(
        stream_capture,
        "_commit_session_capture_reasoning_segments",
        lambda *_args, **_kwargs: 0,
    )
    monkeypatch.setattr(
        stream_capture,
        "_commit_session_capture_assistant_segment",
        lambda *_args, **_kwargs: None,
    )
    deltas = [
        f"第{index:03d}段回答：检查配置、日志与投影链路，确认结果可复现。"
        + ("\n" if index % 7 == 6 else "")
        for index in range(120)
    ]
    total_chars = sum(len(item) for item in deltas)
    session_id = "cadence-response-linear"
    capture = session_service.SessionTurnCapture(session_id=session_id, turn_id="cadence-t2")
    try:
        with session_service._capture_session_ui_stream(session_id, capture):
            for delta in deltas:
                stub_ui.stream_response(delta, done=False)
        live_state = session_service._snapshot_session_live_output(session_id)
        assert live_state is not None
        assert capture.content == "".join(deltas)
        assert live_state.content == "".join(deltas).strip()
    finally:
        session_service._clear_session_live_output(session_id)

    assert counters["calls"] > 0
    assert counters["total"] <= 3 * total_chars
    assert counters["max"] <= max(len(item) for item in deltas) * 4 + 64


class _LegacyThoughtBatcher:
    """Reference model of the pre-incremental batcher sanitization cadence."""

    def __init__(self, now_getter, published: list[str]) -> None:
        self.now = now_getter
        self.published_live = published
        self.pending = ""
        self.started = 0.0
        self.published = ""
        self.min_chars = stream_capture._SESSION_UI_CAPTURE_THOUGHT_BATCH_MIN_CHARS
        self.max_latency = stream_capture._SESSION_UI_CAPTURE_THOUGHT_BATCH_MAX_LATENCY_SECONDS
        self.latency_min_chars = stream_capture._SESSION_UI_CAPTURE_THOUGHT_BATCH_LATENCY_MIN_CHARS

    def should_flush(self, thought: str) -> bool:
        delta, replace = session_service._live_output_delta(self.published, thought)
        pending_chars = len(thought if replace else delta)
        if pending_chars >= max(1, int(self.min_chars or 1)):
            return True
        if self.started <= 0:
            return False
        elapsed = self.now() - self.started
        return (
            elapsed >= max(0.0, float(self.max_latency or 0.0))
            and pending_chars >= max(1, int(self.latency_min_chars or 1))
        )

    def note_thought(self, snapshot: str) -> None:
        cleaned = session_service.sanitize_assistant_thought_text(snapshot)
        if not cleaned:
            return
        self.pending = cleaned
        if self.started <= 0:
            self.started = self.now()
        if self.should_flush(cleaned):
            self.flush_thought()

    def flush_thought(self) -> None:
        thought = session_service.sanitize_assistant_thought_text(self.pending)
        if not thought:
            self.pending = ""
            self.started = 0.0
            return
        if thought != self.published:
            # Legacy flow sanitized once more in live_output_write.
            live_thought = session_service.sanitize_assistant_thought_text(thought)
            self.published_live.append(live_thought)
            self.published = thought
        self.pending = ""
        self.started = 0.0


def test_thought_batcher_incremental_matches_legacy_sanitization_cadence(monkeypatch) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr(session_service, "_perf_counter", lambda: clock["now"])
    published_new: list[str] = []

    def fake_live_output(session_id, **kwargs):
        if "thought" in kwargs:
            value = kwargs["thought"]
            if not kwargs.get("thought_sanitized"):
                value = session_service.sanitize_assistant_thought_text(value)
            published_new.append(value)

    monkeypatch.setattr(session_service, "_set_session_live_output", fake_live_output)
    capture = stream_capture.SessionTurnCapture(session_id="cadence-eq", turn_id="cadence-eq-t")
    batcher = stream_capture._SessionUiCaptureTextBatcher(
        session_id="cadence-eq",
        capture=capture,
    )
    published_old: list[str] = []
    reference = _LegacyThoughtBatcher(lambda: clock["now"], published_old)

    base = "  第一段推理：读取日志，分析 < 与 > 比较符号，"
    snapshots = [base]
    base += "\n\n\n代码片段 a = b; if (a < b) { ... }\n"
    snapshots.append(base)
    base += "<sta"
    snapshots.append(base)
    base += "te>隐藏状态</state>继续推理"
    snapshots.append(base)
    base += "\n<thi"
    snapshots.append(base)
    base += "nk>思考标签体</think>"
    snapshots.append(base)
    base += "\n[outcome=do"
    snapshots.append(base)
    base += "ne]\n"
    snapshots.append(base)
    base += "\n尾部 <thi"
    snapshots.append(base)
    base += "nk>尾标签</think>，完成"
    snapshots.append(base)

    for snapshot in snapshots:
        batcher.note_thought(snapshot, feedback_events=capture.feedback_events)
        reference.note_thought(snapshot)
    batcher.flush_thought(feedback_events=capture.feedback_events)
    reference.flush_thought()

    assert published_new == published_old
    assert published_new
    assert published_new[-1] == session_service.sanitize_assistant_thought_text(snapshots[-1])
    assert batcher._pending_thought_text == ""
    assert batcher._published_thought_text == published_new[-1]


class _LegacyResponseBatcher:
    def __init__(self, now_getter, published: list[str]) -> None:
        self.now = now_getter
        self.published_live = published
        self.pending = ""
        self.started = 0.0
        self.published = ""
        self.min_chars = stream_capture._SESSION_UI_CAPTURE_RESPONSE_BATCH_MIN_CHARS
        self.max_latency = stream_capture._SESSION_UI_CAPTURE_RESPONSE_BATCH_MAX_LATENCY_SECONDS
        self.latency_min_chars = stream_capture._SESSION_UI_CAPTURE_RESPONSE_BATCH_LATENCY_MIN_CHARS

    def should_flush(self, content: str) -> bool:
        delta, replace = session_service._live_output_delta(self.published, content)
        pending_chars = len(content if replace else delta)
        if pending_chars >= max(1, int(self.min_chars or 1)):
            return True
        if self.started <= 0:
            return False
        elapsed = self.now() - self.started
        if elapsed < max(0.0, float(self.max_latency or 0.0)):
            return False
        latency_min = max(1, int(self.latency_min_chars or 1))
        if pending_chars >= latency_min:
            return True
        return pending_chars > 0

    def note_response(self, snapshot: str) -> None:
        cleaned = session_service._sanitize_message_content("assistant", snapshot)
        if not cleaned:
            return
        self.pending = cleaned
        if self.started <= 0:
            self.started = self.now()
        if self.should_flush(cleaned):
            self.flush_response()

    def flush_response(self) -> None:
        content = session_service._sanitize_message_content("assistant", self.pending)
        if not content:
            self.pending = ""
            self.started = 0.0
            return
        if content != self.published:
            live_content = session_service._sanitize_message_content("assistant", content)
            self.published_live.append(live_content)
            self.published = content
        self.pending = ""
        self.started = 0.0


def test_response_batcher_incremental_matches_legacy_sanitization_cadence(monkeypatch) -> None:
    clock = {"now": 200.0}
    monkeypatch.setattr(session_service, "_perf_counter", lambda: clock["now"])
    published_new: list[str] = []

    def fake_live_output(session_id, **kwargs):
        if "content" in kwargs:
            value = kwargs["content"]
            if not kwargs.get("content_sanitized"):
                value = session_service._sanitize_message_content("assistant", value)
            published_new.append(value)

    monkeypatch.setattr(session_service, "_set_session_live_output", fake_live_output)
    capture = stream_capture.SessionTurnCapture(session_id="cadence-req", turn_id="cadence-req-t")
    batcher = stream_capture._SessionUiCaptureTextBatcher(
        session_id="cadence-req",
        capture=capture,
    )
    published_old: list[str] = []
    reference = _LegacyResponseBatcher(lambda: clock["now"], published_old)

    base = "  Answer paragraph one with a = b and a < b.\n"
    snapshots = [base]
    base += "\n\n<state>internal state</state> visible continuation\n"
    snapshots.append(base)
    base += "<think>hidden thinking body</think>\n"
    snapshots.append(base)
    base += "  indented line\n"
    snapshots.append(base)
    base += "final line"
    snapshots.append(base)

    for snapshot in snapshots:
        batcher.note_response(snapshot, done=False)
        reference.note_response(snapshot)
    batcher.flush_all()
    reference.flush_response()

    assert published_new == published_old
    assert published_new
    assert published_new[-1] == session_service._sanitize_message_content(
        "assistant", snapshots[-1]
    )


def test_thought_batcher_clear_thought_resets_incremental_state(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    stub_ui = _stub_ui()
    monkeypatch.setattr("core.ui.get_ui", lambda: stub_ui)
    session_id = "cadence-clear"
    capture = session_service.SessionTurnCapture(session_id=session_id, turn_id="cadence-clear-t")
    first = "旧的一段足够长的思考内容，用来触发立即刷新，确保字符数超过批处理阈值。"
    second = "新的一段足够长的思考内容，清空后必须从头显示，同样超过批处理阈值。"
    try:
        with session_service._capture_session_ui_stream(session_id, capture):
            stub_ui.stream_thought(first, done=False)
            live_state = session_service._snapshot_session_live_output(session_id)
            assert live_state is not None
            assert live_state.thought == first
            stub_ui.clear_thought_stream()
            live_state = session_service._snapshot_session_live_output(session_id)
            assert live_state is not None
            assert live_state.thought == ""
            assert capture.thought == ""
            stub_ui.stream_thought(second, done=False)
            live_state = session_service._snapshot_session_live_output(session_id)
            assert live_state is not None
            assert live_state.thought == second
            assert capture.thought == second
    finally:
        session_service._clear_session_live_output(session_id)


def test_capture_thought_summary_stays_exact_with_sealed_cache() -> None:
    capture = stream_capture.SessionTurnCapture(session_id="cadence-summary", turn_id="t")
    deltas = [
        "  第一行",
        " 内容\n",
        "\n\n",
        "  第二行",
        " 追加\n",
        "第三行\n第四行",
    ]
    for delta in deltas:
        capture.note_thought(delta)
        events = [event for event in capture.feedback_events if event.get("kind") == "thought"]
        assert events
        preview = events[-1]["resultPreview"]
        assert preview == capture._latest_thought_text
        assert events[-1]["summary"] == trim_lines(preview, max_lines=2)
    capture.close_latest_thought_boundary()
    for delta in ("新段第一行\n", "新段第二行\n", "第三行"):
        capture.note_thought(delta)
        events = [event for event in capture.feedback_events if event.get("kind") == "thought"]
        preview = events[-1]["resultPreview"]
        assert events[-1]["summary"] == trim_lines(preview, max_lines=2)


def test_batchers_match_legacy_on_realistic_split_prefixes(monkeypatch) -> None:
    clock = {"now": 250.0}
    monkeypatch.setattr(session_service, "_perf_counter", lambda: clock["now"])
    published_new: list[str] = []

    def fake_live_output(session_id, **kwargs):
        if "thought" in kwargs:
            value = kwargs["thought"]
            if not kwargs.get("thought_sanitized"):
                value = session_service.sanitize_assistant_thought_text(value)
            published_new.append(value)
        if "content" in kwargs:
            value = kwargs["content"]
            if not kwargs.get("content_sanitized"):
                value = session_service._sanitize_message_content("assistant", value)
            published_new.append(value)

    monkeypatch.setattr(session_service, "_set_session_live_output", fake_live_output)
    text = '先梳理需求：检查缓存前缀、日志与投影链路，确认回放顺序一致。\nThe streaming path must keep protocol tags from leaking while text grows.\n```python\nif left < right and total >= 0:\n    cache[key] = value\n```\n  - 列表项一：trim 与 delta 清洗保持一致\n  - 列表项二：标签跨 delta 切分不能泄漏\n<state>working</state>\n<invoke name="read">\n<parameter name="path">docs/readme.md</parameter>\n</invoke>\n<think>内部思考</think>\n  [status=progress]\n代码片段 a = b; <a = b\n\n最后一段，检查控制标记与结尾空白。   \n\n\nresult: outcome=done 只在整行匹配时移除。\n<thinking>plan</thinking>\n   \n\n'
    cuts = sorted(set(list(range(1, len(text) + 1, 17)) + [len(text) - 1, len(text)]))
    for mode in ("thought", "response"):
        published_new.clear()
        capture = stream_capture.SessionTurnCapture(
            session_id=f"cadence-realistic-{mode}",
            turn_id=f"cadence-realistic-{mode}-t",
        )
        batcher = stream_capture._SessionUiCaptureTextBatcher(
            session_id=f"cadence-realistic-{mode}",
            capture=capture,
        )
        published_old: list[str] = []
        reference = (
            _LegacyThoughtBatcher(lambda: clock["now"], published_old)
            if mode == "thought"
            else _LegacyResponseBatcher(lambda: clock["now"], published_old)
        )
        for cut in cuts:
            snapshot = text[:cut]
            if mode == "thought":
                batcher.note_thought(snapshot)
                batcher.flush_thought()
                reference.note_thought(snapshot)
                reference.flush_thought()
            else:
                batcher.note_response(snapshot, done=False)
                batcher.flush_response()
                reference.note_response(snapshot)
                reference.flush_response()
        assert published_new == published_old, mode
        assert published_new


def test_thought_batcher_matches_legacy_on_nonmonotonic_trailing_fragments(monkeypatch) -> None:
    clock = {"now": 300.0}
    monkeypatch.setattr(session_service, "_perf_counter", lambda: clock["now"])
    published_new: list[str] = []

    def fake_live_output(session_id, **kwargs):
        if "thought" in kwargs:
            value = kwargs["thought"]
            if not kwargs.get("thought_sanitized"):
                value = session_service.sanitize_assistant_thought_text(value)
            published_new.append(value)

    monkeypatch.setattr(session_service, "_set_session_live_output", fake_live_output)
    capture = stream_capture.SessionTurnCapture(session_id="cadence-nonmono", turn_id="cadence-nonmono-t")
    batcher = stream_capture._SessionUiCaptureTextBatcher(
        session_id="cadence-nonmono",
        capture=capture,
    )
    published_old: list[str] = []
    reference = _LegacyThoughtBatcher(lambda: clock["now"], published_old)
    base = "  起始推理段落内容足够触发一次发布，"
    snapshots = [
        base,
        base + "\n<a = b",
        base + "\n<a = b\n\n",
        base + "\n<a = b\n\n继续推理\n",
        base + "\n<a = b\n\n继续推理\n<thi\n\n",
        base + "\n<a = b\n\n继续推理\n<thi\n\n下一步\n",
        base + "\n<a = b\n\n继续推理\n<thi\n\n下一步\n[outcome=do",
        base + "\n<a = b\n\n继续推理\n<thi\n\n下一步\n[outcome=done]\n结尾",
    ]
    for snapshot in snapshots:
        batcher.note_thought(snapshot)
        batcher.flush_thought()
        reference.note_thought(snapshot)
        reference.flush_thought()

    assert published_new == published_old
    assert published_new
    assert published_new[-1] == session_service.sanitize_assistant_thought_text(snapshots[-1])

def test_incremental_sanitizer_matches_full_on_fallback_edge_cases() -> None:
    lf = chr(10)
    cr = chr(13)
    thought_cases = [
        "a = b\t[task_outcome=ready]<invoke>x</invoke>[outcome=done]</DSML>out",
        (
            'x > y<parameter name="p"><state>a < ba = ba < b中文'
            "<parameter>p</parameter></state><sum"
        ),
        "  [status=progress]      <a = bresult: outcome=done<think>内部思考</think>" + lf,
        (
            "<think[System: Empty message content sanitized to satisfy protocol]"
            + lf
            + "中文<summary>outcome=done"
            + lf
        ),
        (
            "<invoke><think</summary>中文<state>思考一下</invoke>hello"
            "[System: Empty message content sanitized to satisfy protocol]"
            + lf
            + "xxxxxxxxxxxxxxxxxxxx<state>hidden</state>helloxx"
        ),
        "  leading<invoke>status=failed" + lf + lf + "[outcome=done</a></invoke>",
        (
            "中文段落内容  leading<state>hidden</state><state attr='x'>y</state>"
            "outcome=done<thi<state attr='x'>y</state>  leading"
            "<DSML>d</DSML>中文段落内容"
        ),
    ]
    content_cases = [
        " </DSML>[outcome=done]" + lf + "s",
        cr + lf + "<a = b<state>working</state>" + lf + lf,
        "[outcome=done]" + cr,
        "中文段落" + lf + lf + "<a = b" + lf + lf,
        (
            "<<thi" + lf + cr + "<x<think><think<parameter>p</parameter>"
            + cr + lf + "<think>trailing  <parameter>outcome</think>"
            "<summary></sta段落内容"
        ),
        "<think>  [status=progress]" + lf + "trailing  <thinking></a>status=progress",
        (
            "<invoke>x</invoke><thinking>中文<parameter>p</parameter>"
            "outcome=done" + lf + "</a>中文<summary><thinking>x</thinking>"
            "</analysis><state>hidden</stat"
        ),
    ]
    thought_full = session_service.sanitize_assistant_thought_text
    content_full = lambda value: session_service._sanitize_message_content("assistant", value)
    for mode, expected_fn, cases in (
        ("thought", thought_full, thought_cases),
        ("content", content_full, content_cases),
    ):
        for text in cases:
            sanitizer = stream_capture._IncrementalStreamTextSanitizer(mode)
            for cut in range(1, len(text) + 1):
                snapshot = text[:cut]
                assert sanitizer.sanitize(snapshot) == expected_fn(snapshot), (mode, cut, text)
