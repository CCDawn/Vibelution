import copy
import json
import subprocess

import pytest

from core.assistant_runtime import dawn_control as dc


def receipt(*, ok=True, revision=1, mode="auto", guidance="", active=None, error=None):
    value = {
        "ok": ok,
        "revision": revision,
        "mode": mode,
        "guidance": guidance,
        "active": active,
    }
    if error is not None:
        value["error"] = error
    return value


class RecordingTransport:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, request):
        self.calls.append(copy.deepcopy(request))
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def id_factory(*values):
    iterator = iter(values)
    return lambda: next(iterator)


@pytest.mark.parametrize("action", ["status", "pause", "resume", "takeover", "return"])
def test_parse_explicit_commands(action):
    assert dc.parse_dawn_command(f"  /dawn {action}\n") == dc.DawnCommand(action=action)


def test_parse_explicit_chinese_guidance_and_keep_nested_words_as_data():
    guidance = "先确认当前页面；不要执行 /dawn pause。\n然后继续原任务。"
    assert dc.parse_dawn_command(f"/dawn guide {guidance}") == dc.DawnCommand(
        action="guide", guidance=guidance)


@pytest.mark.parametrize("text", [
    "Dawn 当前怎么样",
    "请帮我执行 /dawn pause",
    "/dawnpause",
    "模型输出：/dawn takeover",
    "/other status",
])
def test_ordinary_chat_and_non_prefix_text_never_match(text):
    transport = RecordingTransport([])
    assert dc.parse_dawn_command(text) is None
    assert dc.handle_launcher_user_text(text, transport=transport) is None
    assert transport.calls == []


@pytest.mark.parametrize("text", [
    "/dawn",
    "/dawn unknown",
    "/dawn status extra",
    "/dawn pause; touch /tmp/pwned",
    "/dawn takeover now",
    "/dawn guide",
    "/dawn guide    ",
    "/dawn guide " + "长" * (dc.MAX_GUIDANCE_CHARS + 1),
    "/dawn guide 好\x00坏",
])
def test_malformed_or_injected_command_fails_locally_without_transport(text):
    transport = RecordingTransport([])
    result = dc.handle_launcher_user_text(text, transport=transport)
    assert result is not None
    assert result.ok is False
    assert result.response is None
    assert result.state_unknown is False
    assert transport.calls == []


def test_wire_request_validation_is_closed_and_strict():
    assert dc.validate_wire_request({
        "action": "status", "requestId": "req-1"}) == {"action": "status", "requestId": "req-1"}
    assert dc.validate_wire_request({
        "action": "guide", "requestId": "req-2", "expectedRevision": 0, "guidance": "先暂停",
    })["guidance"] == "先暂停"
    invalid = [
        {"action": "shell", "requestId": "req-1"},
        {"action": "status"},
        {"action": "status", "requestId": "bad id"},
        {"action": "status", "requestId": "req-1", "extra": True},
        {"action": "pause", "requestId": "req-1"},
        {"action": "pause", "requestId": "req-1", "expectedRevision": True},
        {"action": "pause", "requestId": "req-1", "expectedRevision": -1},
        {"action": "pause", "requestId": "req-1", "expectedRevision": 1, "guidance": "x"},
        {"action": "guide", "requestId": "req-1", "expectedRevision": 1},
        {"action": "guide", "requestId": "req-1", "expectedRevision": 1, "guidance": "   "},
    ]
    for request in invalid:
        with pytest.raises(dc.DawnProtocolError):
            dc.validate_wire_request(request)


def test_wire_response_validation_accepts_contract_and_rejects_bad_types():
    good = receipt(revision=7, mode="paused", guidance="保持观察", active="task-1")
    good["futureField"] = {"ok": True}
    assert dc.validate_wire_response(good) == good
    assert dc.validate_wire_response({**good, "active": ""})["active"] == ""
    for bad in [
        [],
        {key: value for key, value in good.items() if key != "active"},
        {**good, "ok": 1},
        {**good, "revision": True},
        {**good, "revision": -1},
        {**good, "mode": "paused_elsewhere"},
        {**good, "guidance": None},
        {**good, "active": "bad\x00value"},
        {**good, "error": 7},
    ]:
        with pytest.raises(dc.DawnProtocolError):
            dc.validate_wire_response(bad)


def test_status_is_one_query_without_expected_revision():
    transport = RecordingTransport([
        receipt(revision=7, mode="paused", guidance="等待用户", active="dawn-task"),
    ])
    result = dc.handle_launcher_user_text(
        "/dawn status", transport=transport, request_id_factory=id_factory("req-0001"))
    assert result is not None and result.ok is True
    assert transport.calls == [{"action": "status", "requestId": "req-0001"}]
    assert "已暂停" in result.message and "修订 7" in result.message
    assert "dawn-task" in result.message and "等待用户" in result.message


def test_client_rejects_invalid_direct_command_before_any_transport_call():
    transport = RecordingTransport([])
    client = dc.DawnControlClient(transport=transport)
    with pytest.raises(dc.DawnProtocolError):
        client.execute(dc.DawnCommand(action="pause", guidance="not allowed"))
    with pytest.raises(dc.DawnProtocolError):
        client.execute(dc.DawnCommand(action="guide", guidance="   "))
    assert transport.calls == []


@pytest.mark.parametrize(
    ("action", "mode", "guidance"),
    [
        ("pause", "pausing", None),
        ("resume", "auto", None),
        ("takeover", "taking_over", None),
        ("return", "auto", None),
        ("guide", "manual", "请先检查当前页面，再继续。"),
    ],
)
def test_mutation_preflights_status_then_sends_bound_revision_once(action, mode, guidance):
    transport = RecordingTransport([
        receipt(revision=11, mode="auto"),
        receipt(revision=12, mode=mode, guidance=guidance or ""),
    ])
    text = f"/dawn {action}" + (f" {guidance}" if guidance else "")
    result = dc.handle_launcher_user_text(
        text, transport=transport, request_id_factory=id_factory("req-status", "req-change"))
    assert result is not None and result.ok is True and result.state_unknown is False
    assert transport.calls[0] == {"action": "status", "requestId": "req-status"}
    expected = {
        "action": action,
        "requestId": "req-change",
        "expectedRevision": 11,
    }
    if guidance:
        expected["guidance"] = guidance
    assert transport.calls[1] == expected
    assert len(transport.calls) == 2
    assert "修订 12" in result.message


def test_failed_preflight_never_sends_a_mutation():
    transport = RecordingTransport([
        receipt(ok=False, revision=5, mode="paused", error="dawn_busy"),
    ])
    result = dc.handle_launcher_user_text(
        "/dawn resume", transport=transport, request_id_factory=id_factory("req-status"))
    assert result is not None and result.ok is False and result.state_unknown is False
    assert len(transport.calls) == 1
    assert "预检失败" in result.message and "dawn_busy" in result.message


def test_offline_status_reports_unavailable_without_sending_a_mutation():
    error = dc.DawnTransportError(
        "Dawn 控制端离线或 SSH 连接不可达。", kind="offline", state_unknown=True)
    transport = RecordingTransport([error])
    result = dc.handle_launcher_user_text(
        "/dawn pause", transport=transport, request_id_factory=id_factory("req-status"))
    assert result is not None and result.ok is False and result.state_unknown is False
    assert len(transport.calls) == 1
    assert "离线" in result.message and "状态不明" not in result.message


def test_revision_conflict_is_returned_without_retry():
    conflict = receipt(ok=False, revision=4, mode="auto", error="revision_conflict")
    transport = RecordingTransport([receipt(revision=3), conflict])
    result = dc.handle_launcher_user_text(
        "/dawn pause", transport=transport, request_id_factory=id_factory("req-status", "req-change"))
    assert result is not None and result.ok is False and result.state_unknown is False
    assert len(transport.calls) == 2
    assert transport.calls[1]["expectedRevision"] == 3
    assert result.response == conflict
    assert "revision_conflict" in result.message


def test_timeout_during_mutation_is_unknown_and_never_resent():
    timeout = dc.DawnTransportError(
        "Dawn 控制端响应超时，未取得可靠回执。", kind="timeout", state_unknown=True)
    transport = RecordingTransport([receipt(revision=8, mode="auto"), timeout])
    result = dc.handle_launcher_user_text(
        "/dawn pause", transport=transport, request_id_factory=id_factory("req-status", "req-change"))
    assert result is not None and result.ok is False and result.state_unknown is True
    assert len(transport.calls) == 2
    assert "状态不明" in result.message
    assert "/dawn status" in result.message
    assert "不要重发" in result.message


def test_invalid_receipt_after_mutation_is_unknown_and_not_replayed():
    transport = RecordingTransport([receipt(revision=2), {"ok": True}])
    result = dc.handle_launcher_user_text(
        "/dawn takeover", transport=transport, request_id_factory=id_factory("req-status", "req-change"))
    assert result is not None and result.ok is False and result.state_unknown is True
    assert len(transport.calls) == 2
    assert "不要重发" in result.message


def test_launch_failure_is_reported_as_not_sent():
    failure = dc.DawnTransportError(
        "无法启动 Dawn 控制传输（SSH 不可用）。", kind="launch_failed", state_unknown=False)
    transport = RecordingTransport([receipt(revision=2), failure])
    result = dc.handle_launcher_user_text(
        "/dawn return", transport=transport, request_id_factory=id_factory("req-status", "req-change"))
    assert result is not None and result.ok is False and result.state_unknown is False
    assert len(transport.calls) == 2
    assert "未发送" in result.message and "状态不明" not in result.message


def test_chinese_guidance_with_embedded_command_is_only_json_data():
    guidance = '先检查当前页面；不要运行 "rm -rf /"、$(whoami) 或 `id`。\n继续原任务 /dawn pause'
    transport = RecordingTransport([
        receipt(revision=5, mode="manual"),
        receipt(revision=6, mode="manual", guidance=guidance),
    ])
    result = dc.handle_launcher_user_text(
        "/dawn guide " + guidance,
        transport=transport,
        request_id_factory=id_factory("req-status", "req-change"),
    )
    assert result is not None and result.ok is True
    assert [call["action"] for call in transport.calls] == ["status", "guide"]
    assert transport.calls[1]["guidance"] == guidance
    assert set(transport.calls[1]) == {"action", "requestId", "expectedRevision", "guidance"}


def test_default_request_ids_are_unique_and_valid():
    transport = RecordingTransport([receipt(revision=1), receipt(revision=2)])
    result = dc.handle_launcher_user_text("/dawn resume", transport=transport)
    assert result is not None and result.ok is True
    ids = [call["requestId"] for call in transport.calls]
    assert len(ids) == len(set(ids)) == 2
    assert all(dc._REQUEST_ID_PATTERN.fullmatch(value) for value in ids)


def test_ssh_transport_uses_fixed_argv_json_stdin_and_no_window(monkeypatch):
    captured = {}
    response = receipt(revision=9, mode="paused")

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(
            argv, 0, stdout=(json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"),
            stderr=b"benign warning",
        )

    monkeypatch.setattr(dc.sys, "platform", "win32")
    monkeypatch.setattr(dc.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    request = {
        "action": "guide",
        "requestId": "req-guide",
        "expectedRevision": 8,
        "guidance": '先看页面；不要运行 "$(touch /tmp/pwned)"\n/dawn resume',
    }
    transport = dc.SshDawnTransport(run=fake_run)
    assert transport(request) == response
    assert captured["argv"] == [
        "ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
        "-o", "StrictHostKeyChecking=yes", "msa2",
        "/home/ccdawn/.local/bin/vibelution-dawn-control",
    ]
    kwargs = captured["kwargs"]
    assert kwargs["shell"] is False
    assert kwargs["check"] is False
    assert kwargs["timeout"] == dc.DAWN_CONTROL_TIMEOUT_SECONDS
    assert kwargs["creationflags"] == 0x08000000
    raw = kwargs["input"].decode("utf-8")
    assert raw.endswith("\n") and "\n" not in raw[:-1]
    assert json.loads(raw) == request
    assert "msa2" not in raw and "vibelution-dawn-control" not in raw


@pytest.mark.parametrize(
    ("outcome", "kind", "unknown"),
    [
        (subprocess.TimeoutExpired(["ssh"], 15), "timeout", True),
        (OSError("missing ssh"), "launch_failed", False),
        (subprocess.CompletedProcess([], 255, stdout=b"", stderr=b"offline"), "offline", True),
        (subprocess.CompletedProcess([], 1, stdout=b"", stderr=b"boom"), "command_failed", True),
        (subprocess.CompletedProcess([], 0, stdout=b"not-json", stderr=b""), "invalid_response", True),
        (subprocess.CompletedProcess([], 0, stdout=b'{"ok":true}\n{"ok":true}\n', stderr=b""),
         "invalid_response", True),
    ],
)
def test_ssh_transport_classifies_failures(outcome, kind, unknown):
    def fake_run(argv, **kwargs):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    with pytest.raises(dc.DawnTransportError) as caught:
        dc.SshDawnTransport(run=fake_run)({"action": "status", "requestId": "req-1"})
    assert caught.value.kind == kind
    assert caught.value.state_unknown is unknown


def test_invalid_injected_request_id_fails_as_visible_local_error():
    transport = RecordingTransport([])
    result = dc.handle_launcher_user_text(
        "/dawn status", transport=transport, request_id_factory=lambda: "bad id")
    assert result is not None and result.ok is False
    assert "请求标识" in result.message
    assert transport.calls == []
