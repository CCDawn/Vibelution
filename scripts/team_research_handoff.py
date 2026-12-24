#!/usr/bin/env python3
"""Read a compact research handoff from a loopback Vibelution backend."""

from __future__ import annotations

import argparse
import http.client
import json
import re
import sys
from collections.abc import Sequence
from typing import Any

LOOPBACK_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
CONTROL_TOKEN_PATH = "/api/control-token"
CONTROL_TOKEN_HEADER = "X-Vibelution-Control-Token"
REQUEST_TIMEOUT_SECONDS = 8.0
MAX_TOKEN_RESPONSE_BYTES = 16 * 1024
MAX_RESPONSE_BYTES = 512 * 1024
MAX_TOKEN_CHARS = 4096
MAX_TEAM_ID_CHARS = 256
MAX_ID_CHARS = 128
MAX_TITLE_CHARS = 240
MAX_STATUS_CHARS = 64
MAX_OBJECTIVE_CHARS = 500
MAX_REVIEW_SUMMARY_CHARS = 600
MAX_TIMESTAMP_CHARS = 64
MAX_KNOWLEDGE_ID_CHARS = 64
MAX_EXPERIMENTS = 8
MAX_WARNINGS = 16
MAX_WARNING_CHARS = 128

STAGES = frozenset(
    {
        "collecting",
        "verified",
        "reviewing",
        "review_ready",
        "recorded",
        "drafted",
        "blocked",
        "unbound",
    }
)
STAGE_LABELS = {
    "collecting": "收集中",
    "verified": "已核验",
    "reviewing": "评审中",
    "review_ready": "评审就绪",
    "recorded": "已记录",
    "drafted": "已起草",
    "blocked": "已阻塞",
    "unbound": "未绑定",
}
ROUND_STATUS_LABELS = {
    "draft": "草稿",
    "ready": "已批准",
    "running": "已开始",
    "reviewing": "评审中",
    "completed": "已完成",
    "closed": "已关闭",
}
EXPERIMENT_STATUS_LABELS = {
    "proposed": "待批准",
    "approved": "已批准",
    "running": "已开始",
    "awaiting_review": "待评审",
    "reviewed": "已评审",
    "accepted": "已采纳",
    "rejected": "已拒绝",
}
_TEAM_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,255}\Z")


class HandoffError(Exception):
    """A safe error message with no response body or credential data."""


def validate_team_id(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > MAX_TEAM_ID_CHARS
        or _TEAM_ID_PATTERN.fullmatch(value) is None
    ):
        raise HandoffError("invalid teamId")
    return value


def _required(obj: dict[str, Any], key: str, path: str) -> Any:
    if key not in obj:
        raise HandoffError(f"missing field: {path}.{key}")
    return obj[key]


def _object(value: Any, path: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise HandoffError(f"invalid field type: {path}")
    return value


def _text(
    value: Any,
    path: str,
    *,
    max_chars: int,
    allow_empty: bool = True,
    allow_newlines: bool = False,
) -> str:
    if not isinstance(value, str) or len(value) > max_chars:
        raise HandoffError(f"invalid field: {path}")
    if not allow_empty and not value:
        raise HandoffError(f"invalid field: {path}")
    for character in value:
        if character == "\n" and allow_newlines:
            continue
        if (
            ord(character) < 32
            or 127 <= ord(character) <= 159
            or character in "\u2028\u2029"
        ):
            raise HandoffError(f"invalid field: {path}")
    return value


def _strict_int(
    value: Any,
    path: str,
    *,
    minimum: int = 0,
    maximum: int | None = None,
) -> int:
    if type(value) is not int or value < minimum:
        raise HandoffError(f"invalid field: {path}")
    if maximum is not None and value > maximum:
        raise HandoffError(f"invalid field: {path}")
    return value


def _strict_bool(value: Any, path: str) -> bool:
    if type(value) is not bool:
        raise HandoffError(f"invalid field type: {path}")
    return value


def _normalize_round(
    raw: Any,
    path: str,
    *,
    include_objective: bool,
) -> dict[str, Any] | None:
    if raw is None:
        return None
    value = _object(raw, path)
    result = {
        "roundId": _text(
            _required(value, "roundId", path),
            f"{path}.roundId",
            max_chars=MAX_ID_CHARS,
            allow_empty=False,
        ),
        "title": _text(
            _required(value, "title", path),
            f"{path}.title",
            max_chars=MAX_TITLE_CHARS,
            allow_newlines=True,
        ),
        "status": _text(
            _required(value, "status", path),
            f"{path}.status",
            max_chars=MAX_STATUS_CHARS,
        ),
    }
    if include_objective:
        result["objective"] = _text(
            _required(value, "objective", path),
            f"{path}.objective",
            max_chars=MAX_OBJECTIVE_CHARS,
            allow_newlines=True,
        )
    return result


def normalize_handoff(raw: Any, requested_team_id: str) -> dict[str, Any]:
    """Validate known fields and rebuild the public response from a whitelist."""

    team_id = validate_team_id(requested_team_id)
    value = _object(raw, "response")
    response_team_id = validate_team_id(_required(value, "teamId", "response"))
    if response_team_id != team_id:
        raise HandoffError("response teamId mismatch")

    stage = _text(
        _required(value, "stage", "response"),
        "response.stage",
        max_chars=MAX_STATUS_CHARS,
        allow_empty=False,
    )
    if stage not in STAGES:
        raise HandoffError("invalid field: response.stage")

    updated_at = _text(
        _required(value, "updatedAt", "response"),
        "response.updatedAt",
        max_chars=MAX_TIMESTAMP_CHARS,
    )
    current = _normalize_round(
        _required(value, "current", "response"),
        "response.current",
        include_objective=False,
    )
    next_round = _normalize_round(
        _required(value, "next", "response"),
        "response.next",
        include_objective=True,
    )
    knowledge_id = _text(
        _required(value, "knowledgeId", "response"),
        "response.knowledgeId",
        max_chars=MAX_KNOWLEDGE_ID_CHARS,
    )
    completed_lanes = _strict_int(
        _required(value, "completedLanes", "response"),
        "response.completedLanes",
        maximum=128,
    )
    total_lanes = _strict_int(
        _required(value, "totalLanes", "response"),
        "response.totalLanes",
        maximum=128,
    )
    if completed_lanes > total_lanes:
        raise HandoffError("invalid field: response.completedLanes")

    raw_experiments = _required(value, "experiments", "response")
    if type(raw_experiments) is not list or len(raw_experiments) > MAX_EXPERIMENTS:
        raise HandoffError("invalid field type: response.experiments")
    experiments: list[dict[str, str]] = []
    for index, raw_experiment in enumerate(raw_experiments):
        path = f"response.experiments[{index}]"
        experiment = _object(raw_experiment, path)
        experiments.append(
            {
                "experimentId": _text(
                    _required(experiment, "experimentId", path),
                    f"{path}.experimentId",
                    max_chars=MAX_ID_CHARS,
                    allow_empty=False,
                ),
                "title": _text(
                    _required(experiment, "title", path),
                    f"{path}.title",
                    max_chars=MAX_TITLE_CHARS,
                    allow_newlines=True,
                ),
                "status": _text(
                    _required(experiment, "status", path),
                    f"{path}.status",
                    max_chars=MAX_STATUS_CHARS,
                ),
                "reviewSummary": _text(
                    _required(experiment, "reviewSummary", path),
                    f"{path}.reviewSummary",
                    max_chars=MAX_REVIEW_SUMMARY_CHARS,
                    allow_newlines=True,
                ),
            }
        )

    raw_package = _object(_required(value, "package", "response"), "response.package")
    package = {
        "available": _strict_bool(
            _required(raw_package, "available", "response.package"),
            "response.package.available",
        ),
        "entries": _strict_int(
            _required(raw_package, "entries", "response.package"),
            "response.package.entries",
        ),
        "logs": _strict_int(
            _required(raw_package, "logs", "response.package"),
            "response.package.logs",
        ),
        "checkpoints": _strict_int(
            _required(raw_package, "checkpoints", "response.package"),
            "response.package.checkpoints",
        ),
        "references": _strict_int(
            _required(raw_package, "references", "response.package"),
            "response.package.references",
        ),
    }

    raw_warnings = _required(value, "warnings", "response")
    if type(raw_warnings) is not list or len(raw_warnings) > MAX_WARNINGS:
        raise HandoffError("invalid field type: response.warnings")
    warnings = [
        _text(
            item,
            f"response.warnings[{index}]",
            max_chars=MAX_WARNING_CHARS,
            allow_empty=False,
        )
        for index, item in enumerate(raw_warnings)
    ]
    truncated = _strict_bool(
        _required(value, "truncated", "response"),
        "response.truncated",
    )

    return {
        "teamId": team_id,
        "stage": stage,
        "updatedAt": updated_at,
        "current": current,
        "next": next_round,
        "knowledgeId": knowledge_id,
        "completedLanes": completed_lanes,
        "totalLanes": total_lanes,
        "experiments": experiments,
        "package": package,
        "warnings": warnings,
        "truncated": truncated,
    }


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_json_constant(_value: str) -> Any:
    raise ValueError("non-finite JSON number")


def _decode_json(raw: bytes) -> Any:
    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        raise HandoffError("invalid JSON response") from None


def _get_json(
    port: int,
    path: str,
    *,
    origin: str,
    headers: dict[str, str],
    max_bytes: int,
) -> bytes:
    connection = http.client.HTTPConnection(
        LOOPBACK_HOST,
        port,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    try:
        request_headers = {
            "Accept": "application/json",
            "Origin": origin,
            "Connection": "close",
            **headers,
        }
        connection.request("GET", path, headers=request_headers)
        response = connection.getresponse()
        if response.status != 200:
            raise HandoffError(f"request failed with HTTP {response.status}")
        media_type = (
            (response.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
        )
        if media_type != "application/json":
            raise HandoffError("unexpected response content type")
        lengths = response.headers.get_all("Content-Length") or []
        if len(lengths) > 1:
            raise HandoffError("invalid response length")
        if lengths:
            raw_length = lengths[0].strip()
            if not raw_length.isdigit() or len(raw_length) > 12:
                raise HandoffError("invalid response length")
            if int(raw_length) > max_bytes:
                raise HandoffError("response too large")
        body = response.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise HandoffError("response too large")
        return body
    except HandoffError:
        raise
    except TimeoutError:
        raise HandoffError("request timed out") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise HandoffError("request failed") from None
    finally:
        connection.close()


def _control_token(payload: Any) -> str:
    value = _object(payload, "control token response")
    header = _required(value, "header", "control token response")
    token = _required(value, "controlToken", "control token response")
    if (
        not isinstance(header, str)
        or header.lower() != CONTROL_TOKEN_HEADER.lower()
        or not isinstance(token, str)
        or not (16 <= len(token) <= MAX_TOKEN_CHARS)
        or any(ord(character) < 33 or ord(character) > 126 for character in token)
    ):
        raise HandoffError("invalid control token response")
    return token


def _contains_secret(value: Any, secret: str) -> bool:
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if secret in item:
                return True
        elif type(item) is dict:
            stack.extend(item.keys())
            stack.extend(item.values())
        elif type(item) is list:
            stack.extend(item)
    return False


def fetch_handoff(team_id: str, port: int) -> dict[str, Any]:
    """Fetch one handoff over fixed loopback HTTP with exactly two GETs."""

    normalized_team = validate_team_id(team_id)
    if type(port) is not int or not 1 <= port <= 65535:
        raise HandoffError("invalid port")
    origin = f"http://{LOOPBACK_HOST}:{port}"

    token_body = _get_json(
        port,
        CONTROL_TOKEN_PATH,
        origin=origin,
        headers={},
        max_bytes=MAX_TOKEN_RESPONSE_BYTES,
    )
    token = _control_token(_decode_json(token_body))

    handoff_body = _get_json(
        port,
        f"/api/teams/{normalized_team}/research-r3/handoff",
        origin=origin,
        headers={CONTROL_TOKEN_HEADER: token},
        max_bytes=MAX_RESPONSE_BYTES,
    )
    if token.encode("utf-8") in handoff_body:
        raise HandoffError("sensitive response rejected")
    payload = _decode_json(handoff_body)
    if _contains_secret(payload, token):
        raise HandoffError("sensitive response rejected")
    return normalize_handoff(payload, normalized_team)


def _status_label(labels: dict[str, str], value: str) -> str:
    if not value:
        return "未提供"
    return labels.get(value, value)


def _inline_text(value: str) -> str:
    return value.replace("\n", " ").strip()


def _round_heading(prefix: str, round_data: dict[str, Any]) -> str:
    title_text = _inline_text(round_data["title"])
    title = f"「{title_text}」" if title_text else ""
    status = _status_label(ROUND_STATUS_LABELS, round_data["status"])
    return f"{prefix} {round_data['roundId']}{title} · {status}"


def _truncation_summary(report: dict[str, Any]) -> str:
    warnings = set(report["warnings"])
    parts = []
    if "TEXT_TRUNCATED" in warnings:
        parts.append("部分文本已截短")
    if "EXPERIMENTS_TRUNCATED" in warnings:
        parts.append("实验列表不完整")
    if report["truncated"]:
        return "，".join(parts) if parts else "后端已截断，范围未标明"
    if parts:
        return f"告警与截断标记不一致（{'，'.join(parts)}）"
    return "未截断"


def format_brief(report: dict[str, Any]) -> str:
    """Render a compact Chinese handoff summary without ledger details."""

    current = report["current"]
    next_round = report["next"]
    package = report["package"]
    knowledge_id = report["knowledgeId"] or "无"
    lanes = f"{report['completedLanes']}/{report['totalLanes']}"
    lines = [
        (
            f"团队 {report['teamId']} · "
            f"阶段 {_status_label(STAGE_LABELS, report['stage'])} · "
            f"更新 {report['updatedAt'] or '无'}"
        ),
    ]
    if current:
        lines.append(
            f"{_round_heading('当前', current)} · 通道 {lanes} · 知识 {knowledge_id}"
        )
    else:
        lines.append(f"当前 无 · 通道 {lanes} · 知识 {knowledge_id}")

    experiments = report["experiments"]
    if experiments:
        lines.append("结论")
        for experiment in experiments:
            status = _status_label(EXPERIMENT_STATUS_LABELS, experiment["status"])
            heading = f"- {experiment['experimentId']} · {status}"
            title = _inline_text(experiment["title"])
            if title:
                heading += f" · {title}"
            lines.append(heading)
            if experiment["reviewSummary"]:
                lines.extend(
                    f"  {part}" if part else ""
                    for part in experiment["reviewSummary"].split("\n")
                )
    else:
        lines.append("结论 暂无")

    if next_round:
        lines.append(_round_heading("下一轮", next_round))
        objective = next_round["objective"]
        if "\n" in objective:
            lines.append("  目标")
            lines.extend(
                f"    {part}" if part else "" for part in objective.split("\n")
            )
        else:
            lines.append(f"  目标 {objective or '未提供'}")
    else:
        lines.append("下一轮 无")

    lines.append(
        f"包统计 {'可用' if package['available'] else '不可用'} · "
        f"条目 {package['entries']} · 日志 {package['logs']} · "
        f"检查点 {package['checkpoints']} · 引用 {package['references']}"
    )
    warnings = ", ".join(report["warnings"]) if report["warnings"] else "无"
    lines.append(f"告警 {warnings}")
    lines.append(f"截断 {_truncation_summary(report)}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--team", required=True, help="existing team id")
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help="loopback backend port"
    )
    parser.add_argument(
        "--brief", action="store_true", help="print a concise Chinese summary"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = fetch_handoff(args.team, args.port)
    except HandoffError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if args.brief:
        print(format_brief(report))
    else:
        print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
