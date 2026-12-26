"""Explicit Launcher operator control for Dawn.

The Launcher may call this module only for a message authored in its own user
input box.  Model output, tool arguments, transcript replay and proactive
messages never pass through the user-command parser.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

ACTIONS = frozenset({"status", "pause", "resume", "takeover", "return", "guide"})
MODES = frozenset({"auto", "pausing", "paused", "manual", "taking_over"})

MAX_GUIDANCE_CHARS = 500
MAX_RESPONSE_BYTES = 64 * 1024
MAX_ACTIVE_CHARS = 2000
MAX_SERVER_GUIDANCE_CHARS = 4000
MAX_ERROR_CHARS = 500
MAX_SAFE_INTEGER = 2**53 - 1

# Two invocations (status plus at most one change) retain margin under the
# Launcher's existing 30 second send RPC budget.
DAWN_CONTROL_TIMEOUT_SECONDS = 12.0

# This tuple is the complete remote-execution surface.  User text is data on
# stdin only and is never appended to argv or interpreted by a shell.
DAWN_CONTROL_SSH_ARGV = (
    "ssh",
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=5",
    "-o",
    "StrictHostKeyChecking=yes",
    "msa2",
    "/home/ccdawn/.local/bin/vibelution-dawn-control",
)

_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_DAWN_PREFIX_PATTERN = re.compile(r"^/dawn(?=\s|$)")
_USAGE = "用法：/dawn status|pause|resume|takeover|return|guide <中文指导>"

_MODE_LABELS = {
    "auto": "自动",
    "pausing": "正在暂停",
    "paused": "已暂停",
    "manual": "手动接管",
    "taking_over": "正在接管",
}
_ACTION_LABELS = {
    "pause": "暂停",
    "resume": "恢复自动",
    "takeover": "人工接管",
    "return": "交还自动",
    "guide": "发送指导",
}


class DawnCommandError(ValueError):
    """An explicit Launcher `/dawn` message is malformed."""


class DawnProtocolError(ValueError):
    """A control request or response violates the closed protocol."""


class DawnTransportError(RuntimeError):
    """The fixed SSH transport failed without a trustworthy control receipt."""

    def __init__(self, message: str, *, kind: str, state_unknown: bool) -> None:
        super().__init__(message)
        self.kind = kind
        self.state_unknown = state_unknown


@dataclass(frozen=True)
class DawnCommand:
    action: str
    guidance: str | None = None


@dataclass(frozen=True)
class DawnCallResult:
    response: dict[str, Any]
    state_unknown: bool = False
    sent_mutation: bool = False


@dataclass(frozen=True)
class DawnLauncherResult:
    ok: bool
    message: str
    response: dict[str, Any] | None = None
    state_unknown: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "matched": True,
            "ok": self.ok,
            "message": self.message,
            "response": self.response,
            "stateUnknown": self.state_unknown,
        }


Transport = Callable[[dict[str, Any]], Mapping[str, Any]]
RequestIdFactory = Callable[[], str]


def _strict_int(value: object) -> bool:
    return type(value) is int and 0 <= value <= MAX_SAFE_INTEGER


def _has_forbidden_control(value: str) -> bool:
    return any((ord(ch) < 32 and ch not in "\t\n\r") or ord(ch) == 127 for ch in value)


def validate_wire_request(request: object) -> dict[str, Any]:
    """Validate the exact one-request JSON object accepted by the remote script."""
    if type(request) is not dict:
        raise DawnProtocolError("控制请求必须为 JSON 对象")
    action = request.get("action")
    if type(action) is not str or action not in ACTIONS:
        raise DawnProtocolError("不支持的控制动作")
    request_id = request.get("requestId")
    if type(request_id) is not str or _REQUEST_ID_PATTERN.fullmatch(request_id) is None:
        raise DawnProtocolError("请求标识无效")

    allowed = {"action", "requestId"}
    if action == "status":
        if "expectedRevision" in request and not _strict_int(request["expectedRevision"]):
            raise DawnProtocolError("expectedRevision 必须为非负整数")
        if "expectedRevision" in request:
            allowed.add("expectedRevision")
    else:
        if not _strict_int(request.get("expectedRevision")):
            raise DawnProtocolError("变更请求必须绑定非负整数 expectedRevision")
        allowed.add("expectedRevision")

    guidance = request.get("guidance")
    if action == "guide":
        if (type(guidance) is not str or not guidance.strip()
                or len(guidance) > MAX_GUIDANCE_CHARS or _has_forbidden_control(guidance)):
            raise DawnProtocolError("guide 需要非空短文本 guidance")
        allowed.add("guidance")
    elif "guidance" in request:
        raise DawnProtocolError("仅 guide 动作可携带 guidance")

    if set(request) != allowed:
        raise DawnProtocolError("控制请求包含未允许的字段")
    return dict(request)


def validate_wire_response(response: object) -> dict[str, Any]:
    """Validate the minimum remote receipt contract while allowing future extra fields."""
    if not isinstance(response, Mapping):
        raise DawnProtocolError("Dawn 回执必须为 JSON 对象")
    required = ("ok", "revision", "mode", "guidance", "active")
    if any(key not in response for key in required):
        raise DawnProtocolError("Dawn 回执缺少必需字段")
    if type(response["ok"]) is not bool:
        raise DawnProtocolError("Dawn 回执 ok 字段无效")
    if not _strict_int(response["revision"]):
        raise DawnProtocolError("Dawn 回执 revision 字段无效")
    if type(response["mode"]) is not str or response["mode"] not in MODES:
        raise DawnProtocolError("Dawn 回执 mode 字段无效")
    guidance = response["guidance"]
    if type(guidance) is not str or len(guidance) > MAX_SERVER_GUIDANCE_CHARS:
        raise DawnProtocolError("Dawn 回执 guidance 字段无效")
    active = response["active"]
    if active is not None and (type(active) is not str or len(active) > MAX_ACTIVE_CHARS
                               or _has_forbidden_control(active)):
        raise DawnProtocolError("Dawn 回执 active 字段无效")
    if "error" in response:
        error = response["error"]
        if type(error) is not str or len(error) > MAX_ERROR_CHARS:
            raise DawnProtocolError("Dawn 回执 error 字段无效")
    return dict(response)


def parse_dawn_command(text: object) -> DawnCommand | None:
    """Parse only an entire, explicitly prefixed Launcher user message.

    A message that does not start with the exact `/dawn` token is ordinary
    conversation and returns ``None``.  Once that token appears, malformed
    commands fail locally instead of falling through to the model.
    """
    if type(text) is not str:
        return None
    normalized = text.strip()
    if _DAWN_PREFIX_PATTERN.match(normalized) is None:
        return None
    rest = normalized[len("/dawn"):].strip()
    if not rest:
        raise DawnCommandError(_USAGE)

    if rest == "status":
        return DawnCommand(action="status")
    for action in ("pause", "resume", "takeover", "return"):
        if rest == action:
            return DawnCommand(action=action)
        if rest.startswith(action) and len(rest) > len(action) and rest[len(action)].isspace():
            raise DawnCommandError(f"/dawn {action} 不接受额外参数。{_USAGE}")

    if rest == "guide" or (rest.startswith("guide") and len(rest) > 5 and rest[5].isspace()):
        guidance = rest[5:].strip()
        if not guidance:
            raise DawnCommandError("/dawn guide 需要非空中文指导文本。")
        if len(guidance) > MAX_GUIDANCE_CHARS:
            raise DawnCommandError(f"/dawn guide 最长 {MAX_GUIDANCE_CHARS} 个字符。")
        if _has_forbidden_control(guidance):
            raise DawnCommandError("/dawn guide 包含不允许的控制字符。")
        return DawnCommand(action="guide", guidance=guidance)

    raise DawnCommandError(f"未知的 /dawn 子命令。{_USAGE}")


def _default_request_id() -> str:
    return "dawn-" + uuid.uuid4().hex


def _next_request_id(factory: RequestIdFactory, seen: set[str]) -> str:
    for _ in range(8):
        request_id = factory()
        if type(request_id) is not str or _REQUEST_ID_PATTERN.fullmatch(request_id) is None:
            raise DawnProtocolError("请求标识生成器返回了无效值")
        if request_id not in seen:
            seen.add(request_id)
            return request_id
    raise DawnProtocolError("请求标识生成器未能产生唯一值")


def _status_request(request_id: str) -> dict[str, Any]:
    return validate_wire_request({"action": "status", "requestId": request_id})


def _mutation_request(action: str, request_id: str, expected_revision: int,
                      guidance: str | None) -> dict[str, Any]:
    request: dict[str, Any] = {
        "action": action,
        "requestId": request_id,
        "expectedRevision": expected_revision,
    }
    if action == "guide":
        request["guidance"] = guidance
    return validate_wire_request(request)


def _validate_command(command: object) -> DawnCommand:
    if type(command) is not DawnCommand or command.action not in ACTIONS:
        raise DawnProtocolError("不支持的控制动作")
    if command.action == "guide":
        guidance = command.guidance
        if (type(guidance) is not str or not guidance.strip()
                or len(guidance) > MAX_GUIDANCE_CHARS or _has_forbidden_control(guidance)):
            raise DawnProtocolError("guide 需要非空短文本 guidance")
    elif command.guidance is not None:
        raise DawnProtocolError("仅 guide 动作可携带 guidance")
    return command


def _failure_response(message: str, *, base: Mapping[str, Any] | None = None) -> dict[str, Any]:
    snapshot = base if isinstance(base, Mapping) else {}
    revision = snapshot.get("revision")
    mode = snapshot.get("mode")
    guidance = snapshot.get("guidance")
    active = snapshot.get("active")
    error = " ".join(str(message or "").split())
    if len(error) > MAX_ERROR_CHARS:
        error = error[:MAX_ERROR_CHARS - 1] + "…"
    return {
        "ok": False,
        "revision": revision if _strict_int(revision) else 0,
        "mode": mode if type(mode) is str and mode in MODES else "auto",
        "guidance": guidance if type(guidance) is str else "",
        "active": active if isinstance(active, str) else None,
        "error": error,
    }


class SshDawnTransport:
    """One-shot subprocess transport with a fixed SSH argv and JSON stdin."""

    def __init__(self, *, timeout: float = DAWN_CONTROL_TIMEOUT_SECONDS,
                 run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run) -> None:
        self._timeout = timeout
        self._run = run

    def __call__(self, request: dict[str, Any]) -> dict[str, Any]:
        wire_request = validate_wire_request(request)
        encoded = (json.dumps(wire_request, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        kwargs: dict[str, Any] = {
            "input": encoded,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "timeout": self._timeout,
            "check": False,
            "shell": False,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            completed = self._run(list(DAWN_CONTROL_SSH_ARGV), **kwargs)
        except subprocess.TimeoutExpired as exc:
            raise DawnTransportError(
                "Dawn 控制端响应超时，未取得可靠回执。",
                kind="timeout",
                state_unknown=True,
            ) from exc
        except OSError as exc:
            raise DawnTransportError(
                "无法启动 Dawn 控制传输（SSH 不可用）。",
                kind="launch_failed",
                state_unknown=False,
            ) from exc

        if completed.returncode != 0:
            kind = "offline" if completed.returncode == 255 else "command_failed"
            message = ("Dawn 控制端离线或 SSH 连接不可达。" if kind == "offline"
                       else "Dawn 控制端返回异常退出状态，未取得可靠回执。")
            raise DawnTransportError(message, kind=kind, state_unknown=True)
        raw = completed.stdout or b""
        if len(raw) > MAX_RESPONSE_BYTES or not raw.strip():
            raise DawnTransportError(
                "Dawn 控制端返回了空或过大的回执。",
                kind="invalid_response",
                state_unknown=True,
            )
        try:
            text = raw.decode("utf-8")
            stripped = text.strip()
            if "\n" in stripped or "\r" in stripped:
                raise ValueError("multiple lines")
            parsed = json.loads(stripped)
            return validate_wire_response(parsed)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise DawnTransportError(
                "Dawn 控制端返回了无效回执。",
                kind="invalid_response",
                state_unknown=True,
            ) from exc


class DawnControlClient:
    """Read revision first, then send at most one compare-and-set mutation."""

    def __init__(self, *, transport: Transport | None = None,
                 request_id_factory: RequestIdFactory | None = None) -> None:
        self._transport: Transport = transport or SshDawnTransport()
        self._request_id_factory = request_id_factory or _default_request_id

    def _call(self, request: dict[str, Any]) -> dict[str, Any]:
        raw = self._transport(validate_wire_request(request))
        try:
            return validate_wire_response(raw)
        except DawnProtocolError as exc:
            raise DawnTransportError(
                "Dawn 控制端返回了无效回执。",
                kind="invalid_response",
                state_unknown=True,
            ) from exc

    def execute(self, command: DawnCommand) -> DawnCallResult:
        command = _validate_command(command)
        seen: set[str] = set()
        status_request = _status_request(_next_request_id(self._request_id_factory, seen))
        try:
            status = self._call(status_request)
        except DawnTransportError as exc:
            return DawnCallResult(
                _failure_response(exc.args[0] if exc.args else "Dawn 状态查询失败。"),
                state_unknown=False,
                sent_mutation=False,
            )

        if command.action == "status":
            return DawnCallResult(status, state_unknown=False, sent_mutation=False)
        if not status["ok"]:
            error = status.get("error") or "Dawn 状态预检未通过。"
            return DawnCallResult(
                _failure_response("Dawn 状态预检失败：" + error, base=status),
                state_unknown=False,
                sent_mutation=False,
            )

        mutation = _mutation_request(
            command.action,
            _next_request_id(self._request_id_factory, seen),
            status["revision"],
            command.guidance,
        )
        try:
            response = self._call(mutation)
        except DawnTransportError as exc:
            if exc.state_unknown:
                message = "Dawn 变更结果状态不明，请先复查状态（/dawn status），不要重发本次请求。"
                return DawnCallResult(
                    _failure_response(message, base=status),
                    state_unknown=True,
                    sent_mutation=True,
                )
            message = "Dawn 变更未发送：" + (exc.args[0] if exc.args else "控制传输不可用。")
            return DawnCallResult(
                _failure_response(message, base=status),
                state_unknown=False,
                sent_mutation=False,
            )
        return DawnCallResult(response, state_unknown=False, sent_mutation=True)


def _clean_display(value: object, *, limit: int = 160) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def format_launcher_result(action: str, result: DawnCallResult) -> str:
    """Render a compact, bounded Chinese receipt for the Launcher UI."""
    response = result.response
    if result.state_unknown:
        return "Dawn 变更结果状态不明，请先复查状态（/dawn status），不要重发本次请求。"
    if not response["ok"]:
        error = _clean_display(response.get("error") or "未取得可靠回执", limit=240)
        prefix = "Dawn 状态查询失败" if action == "status" else "Dawn 操作失败"
        return f"{prefix}：{error}"

    mode = _MODE_LABELS[response["mode"]]
    revision = response["revision"]
    if action == "status":
        head = f"Dawn 当前模式：{mode}，修订 {revision}。"
    else:
        head = f"Dawn 已{_ACTION_LABELS[action]}，当前模式：{mode}，修订 {revision}。"
    details: list[str] = []
    active = response.get("active")
    if active:
        details.append(f"当前活动：{_clean_display(active, limit=120)}")
    guidance = response.get("guidance")
    if guidance:
        details.append(f"当前指导：{_clean_display(guidance, limit=160)}")
    return head + (" " + " ".join(details) if details else "")


def handle_launcher_user_text(text: object, *, transport: Transport | None = None,
                              request_id_factory: RequestIdFactory | None = None
                              ) -> DawnLauncherResult | None:
    """Handle one real Launcher user message, returning ``None`` for ordinary chat.

    Integrators must call this before the ordinary conversation submission and
    only from the renderer's authenticated user-submit path.  It is never for
    model output, transcript events, proactive notices or agent tool calls.
    """
    try:
        command = parse_dawn_command(text)
    except DawnCommandError as exc:
        return DawnLauncherResult(ok=False, message=str(exc))
    if command is None:
        return None

    client = DawnControlClient(transport=transport, request_id_factory=request_id_factory)
    try:
        result = client.execute(command)
    except DawnProtocolError as exc:
        return DawnLauncherResult(ok=False, message=str(exc))
    return DawnLauncherResult(
        ok=bool(result.response["ok"]) and not result.state_unknown,
        message=format_launcher_result(command.action, result),
        response=result.response,
        state_unknown=result.state_unknown,
    )
