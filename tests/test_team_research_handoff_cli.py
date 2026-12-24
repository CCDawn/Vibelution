"""Isolated loopback tests for the read-only research handoff CLI."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from scripts import team_research_handoff as cli

TOKEN = "fixture-control-token-0123456789"
HANDOFF_PATH = "/api/teams/dawn/research-r3/handoff"


def sample_handoff() -> dict[str, object]:
    return {
        "teamId": "dawn",
        "stage": "drafted",
        "updatedAt": "2026-12-24T08:30:00Z",
        "current": {
            "roundId": "round-1",
            "title": "综述草稿",
            "status": "reviewing",
        },
        "next": {
            "roundId": "round-2",
            "title": "验证下一轮",
            "status": "draft",
            "objective": "检查包统计与告警，再决定是否启动",
        },
        "knowledgeId": "kitem-0123456789ab",
        "completedLanes": 3,
        "totalLanes": 4,
        "experiments": [
            {
                "experimentId": "exp-1",
                "title": "基线实验",
                "status": "accepted",
                "reviewSummary": "独立复核通过",
            },
            {
                "experimentId": "exp-2",
                "title": "消融实验",
                "status": "awaiting_review",
                "reviewSummary": "等待评审",
            },
        ],
        "package": {
            "available": True,
            "entries": 7,
            "logs": 2,
            "checkpoints": 1,
            "references": 3,
        },
        "warnings": ["AUTOMATION_STALE", "EXPERIMENTS_TRUNCATED"],
        "truncated": True,
    }


def json_response(
    payload: object | None = None,
    *,
    status: int = 200,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    if body is None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return status, dict(headers or {}), body


@contextlib.contextmanager
def serve_api(responder):
    calls: list[dict[str, object]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            request_headers = {
                key.lower(): value for key, value in self.headers.items()
            }
            calls.append(
                {
                    "method": "GET",
                    "path": self.path,
                    "headers": request_headers,
                }
            )
            status, response_headers, body = responder(self.path, request_headers)
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            if not any(key.lower() == "content-type" for key in response_headers):
                response_headers["Content-Type"] = "application/json; charset=utf-8"
            for key, value in response_headers.items():
                self.send_header(key, value)
            if not any(key.lower() == "content-length" for key in response_headers):
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        thread.start()
        try:
            yield int(server.server_address[1]), calls
        finally:
            server.shutdown()
            thread.join(timeout=2)


def _set_path(payload: dict[str, object], path: tuple[str, ...], value: object):
    target: object = payload
    for key in path[:-1]:
        target = target[key]  # type: ignore[index]
    target[path[-1]] = value  # type: ignore[index]


def test_default_json_is_compact_utf8_and_rebuilds_only_whitelisted_fields(
    monkeypatch, capsys
):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")

    def responder(path, headers):
        if path == cli.CONTROL_TOKEN_PATH:
            return json_response(
                {
                    "header": cli.CONTROL_TOKEN_HEADER,
                    "controlToken": TOKEN,
                    "debug": "SECRET_TOKEN_RESPONSE",
                }
            )
        if path == HANDOFF_PATH:
            payload = sample_handoff()
            payload["secretLedger"] = "SECRET_RAW_LEDGER"
            payload["current"]["rawSpec"] = "SECRET_SPEC"  # type: ignore[index]
            payload["next"]["internalPath"] = "SECRET_PATH"  # type: ignore[index]
            payload["package"]["paths"] = ["SECRET_FILE"]  # type: ignore[index]
            payload["experiments"][0]["artifact"] = "SECRET_ARTIFACT"  # type: ignore[index]
            return json_response(payload)
        return json_response({"detail": "unexpected path"}, status=404)

    with serve_api(responder) as (port, calls):
        code = cli.main(["--team", "dawn", "--port", str(port)])
        captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    expected = json.dumps(sample_handoff(), ensure_ascii=False, separators=(",", ":"))
    assert captured.out == expected + "\n"
    assert len(captured.out.splitlines()) == 1
    assert "综述草稿" in captured.out
    assert "SECRET_" not in captured.out
    assert len(calls) == 2
    assert [call["path"] for call in calls] == [
        cli.CONTROL_TOKEN_PATH,
        HANDOFF_PATH,
    ]
    assert all(call["method"] == "GET" for call in calls)
    origin = f"http://127.0.0.1:{port}"
    token_headers = calls[0]["headers"]
    handoff_headers = calls[1]["headers"]
    assert token_headers["origin"] == origin
    assert token_headers["accept"] == "application/json"
    assert cli.CONTROL_TOKEN_HEADER.lower() not in token_headers
    assert handoff_headers["origin"] == origin
    assert handoff_headers[cli.CONTROL_TOKEN_HEADER.lower()] == TOKEN


def test_brief_is_compact_chinese_and_includes_handoff_essentials(capsys):
    def responder(path, headers):
        if path == cli.CONTROL_TOKEN_PATH:
            return json_response(
                {"header": cli.CONTROL_TOKEN_HEADER, "controlToken": TOKEN}
            )
        if path == HANDOFF_PATH:
            payload = sample_handoff()
            payload["secretLedger"] = "SECRET_RAW_LEDGER"
            return json_response(payload)
        return json_response({}, status=404)

    with serve_api(responder) as (port, calls):
        code = cli.main(["--team", "dawn", "--port", str(port), "--brief"])
        captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    assert len(calls) == 2
    output = captured.out
    lines = output.splitlines()
    assert not output.lstrip().startswith("{")
    assert lines == [
        "团队 dawn · 阶段 已起草 · 更新 2026-12-24T08:30:00Z",
        "当前 round-1「综述草稿」 · 评审中 · 通道 3/4 · 知识 kitem-0123456789ab",
        "结论",
        "- exp-1 · 已采纳 · 基线实验",
        "  独立复核通过",
        "- exp-2 · 待评审 · 消融实验",
        "  等待评审",
        "下一轮 round-2「验证下一轮」 · 草稿",
        "  目标 检查包统计与告警，再决定是否启动",
        "包统计 可用 · 条目 7 · 日志 2 · 检查点 1 · 引用 3",
        "告警 AUTOMATION_STALE, EXPERIMENTS_TRUNCATED",
        "截断 实验列表不完整",
    ]
    for identifier in ("dawn", "round-1", "round-2", "exp-1", "exp-2"):
        assert output.count(identifier) == 1
    assert output.count("kitem-0123456789ab") == 1
    assert "状态：" not in output
    assert "当前轮次ID：" not in output
    assert "下一轮草稿：" not in output
    assert "SECRET_RAW_LEDGER" not in output


def test_brief_handles_unbound_handoff(capsys):
    payload = {
        "teamId": "dawn",
        "stage": "unbound",
        "updatedAt": "",
        "current": None,
        "next": None,
        "knowledgeId": "",
        "completedLanes": 0,
        "totalLanes": 0,
        "experiments": [],
        "package": {
            "available": False,
            "entries": 0,
            "logs": 0,
            "checkpoints": 0,
            "references": 0,
        },
        "warnings": ["AUTOMATION_UNBOUND"],
        "truncated": False,
    }

    def responder(path, headers):
        if path == cli.CONTROL_TOKEN_PATH:
            return json_response(
                {"header": cli.CONTROL_TOKEN_HEADER, "controlToken": TOKEN}
            )
        if path == HANDOFF_PATH:
            return json_response(payload)
        return json_response({}, status=404)

    with serve_api(responder) as (port, _calls):
        code = cli.main(["--team", "dawn", "--port", str(port), "--brief"])
        captured = capsys.readouterr()

    assert code == 0
    assert captured.out.splitlines() == [
        "团队 dawn · 阶段 未绑定 · 更新 无",
        "当前 无 · 通道 0/0 · 知识 无",
        "结论 暂无",
        "下一轮 无",
        "包统计 不可用 · 条目 0 · 日志 0 · 检查点 0 · 引用 0",
        "告警 AUTOMATION_UNBOUND",
        "截断 未截断",
    ]


@pytest.mark.parametrize(
    ("stage", "label"),
    [
        ("collecting", "收集中"),
        ("verified", "已核验"),
        ("reviewing", "评审中"),
        ("review_ready", "评审就绪"),
        ("recorded", "已记录"),
        ("drafted", "已起草"),
        ("blocked", "已阻塞"),
        ("unbound", "未绑定"),
    ],
)
def test_brief_uses_chinese_stage_labels(stage, label):
    payload = sample_handoff()
    payload["stage"] = stage
    report = cli.normalize_handoff(payload, "dawn")
    header = cli.format_brief(report).splitlines()[0]
    assert header.endswith(f" · 阶段 {label} · 更新 2026-12-24T08:30:00Z")


@pytest.mark.parametrize(
    ("status", "label"),
    [
        ("draft", "草稿"),
        ("ready", "已批准"),
        ("running", "已开始"),
        ("reviewing", "评审中"),
        ("completed", "已完成"),
        ("closed", "已关闭"),
    ],
)
def test_brief_uses_chinese_round_status_labels(status, label):
    payload = sample_handoff()
    payload["current"]["status"] = status  # type: ignore[index]
    payload["next"]["status"] = status  # type: ignore[index]
    lines = cli.format_brief(cli.normalize_handoff(payload, "dawn")).splitlines()
    assert f" · {label} · 通道 3/4" in lines[1]
    assert next(line for line in lines if line.startswith("下一轮 ")).endswith(
        f" · {label}"
    )


@pytest.mark.parametrize(
    ("status", "label"),
    [
        ("proposed", "待批准"),
        ("approved", "已批准"),
        ("running", "已开始"),
        ("awaiting_review", "待评审"),
        ("reviewed", "已评审"),
        ("accepted", "已采纳"),
        ("rejected", "已拒绝"),
    ],
)
def test_brief_uses_chinese_experiment_status_labels(status, label):
    payload = sample_handoff()
    payload["experiments"] = [  # type: ignore[assignment]
        {
            "experimentId": "exp-status",
            "title": "状态实验",
            "status": status,
            "reviewSummary": "复核完成",
        }
    ]
    lines = cli.format_brief(cli.normalize_handoff(payload, "dawn")).splitlines()
    assert "- exp-status · " + label + " · 状态实验" in lines


def test_brief_distinguishes_approved_and_running_without_promotion():
    payload = sample_handoff()
    payload["stage"] = "verified"
    payload["current"]["status"] = "ready"  # type: ignore[index]
    payload["next"]["status"] = "running"  # type: ignore[index]
    payload["warnings"] = ["STAGE_STATUS_CONFLICT"]
    lines = cli.format_brief(cli.normalize_handoff(payload, "dawn")).splitlines()
    assert lines[0].startswith("团队 dawn · 阶段 已核验 · ")
    assert lines[1].startswith("当前 round-1「综述草稿」 · 已批准 · ")
    assert "下一轮 round-2「验证下一轮」 · 已开始" in lines
    assert "下一轮草稿" not in "\n".join(lines)
    assert "告警 STAGE_STATUS_CONFLICT" in lines


def test_brief_preserves_full_summary_and_objective_tail_criteria():
    summary = (
        "结论：固定随机种子后完成独立复核。"
        + "中间证据需要完整保留。" * 18
        + "最终限制：假阳性率 <= 0.05，超过即停止，不自动晋级。"
    )
    objective = (
        "范围：验证研究交接摘要。"
        + "执行细节需要完整保留。" * 18
        + "验收判据：p95 延迟 <= 200ms，缺失指标则不得启动。"
    )
    assert len(summary) > 200
    assert len(objective) > 150
    payload = sample_handoff()
    payload["experiments"] = [  # type: ignore[assignment]
        {
            "experimentId": "exp-long",
            "title": "长结论实验",
            "status": "reviewed",
            "reviewSummary": summary,
        }
    ]
    payload["next"]["objective"] = objective  # type: ignore[index]
    output = cli.format_brief(cli.normalize_handoff(payload, "dawn"))
    assert summary in output
    assert objective in output
    assert "最终限制：假阳性率 <= 0.05，超过即停止，不自动晋级。" in output
    assert "验收判据：p95 延迟 <= 200ms，缺失指标则不得启动。" in output
    assert "…" not in output


def test_brief_consumes_legitimate_multiline_text_with_safe_indentation():
    payload = sample_handoff()
    payload["current"]["title"] = "当前标题\n续行"  # type: ignore[index]
    payload["next"]["title"] = "下一轮标题\n续行"  # type: ignore[index]
    payload["next"]["objective"] = "第一行目标\n第二行判据 <= 0.05"  # type: ignore[index]
    payload["experiments"] = [  # type: ignore[assignment]
        {
            "experimentId": "exp-multi",
            "title": "多行\n标题",
            "status": "reviewed",
            "reviewSummary": "结论第一行\n判据第二行 >= 0.90\n末行限制",
        }
    ]
    lines = cli.format_brief(cli.normalize_handoff(payload, "dawn")).splitlines()
    assert lines[1].startswith("当前 round-1「当前标题 续行」 · 评审中 · ")
    assert "下一轮 round-2「下一轮标题 续行」 · 草稿" in lines
    assert "- exp-multi · 已评审 · 多行 标题" in lines
    assert "  结论第一行" in lines
    assert "  判据第二行 >= 0.90" in lines
    assert "  末行限制" in lines
    assert "判据第二行 >= 0.90" not in lines
    assert "  目标" in lines
    assert "    第一行目标" in lines
    assert "    第二行判据 <= 0.05" in lines
    assert "第二行判据 <= 0.05" not in lines


@pytest.mark.parametrize(
    ("warnings", "truncated", "expected"),
    [
        ([], False, "未截断"),
        (["TEXT_TRUNCATED"], True, "部分文本已截短"),
        (["EXPERIMENTS_TRUNCATED"], True, "实验列表不完整"),
        (
            ["EXPERIMENTS_TRUNCATED", "TEXT_TRUNCATED"],
            True,
            "部分文本已截短，实验列表不完整",
        ),
        (["AUTOMATION_STALE"], True, "后端已截断，范围未标明"),
        (
            ["TEXT_TRUNCATED"],
            False,
            "告警与截断标记不一致（部分文本已截短）",
        ),
    ],
)
def test_brief_declares_truncation_scope_accurately(warnings, truncated, expected):
    payload = sample_handoff()
    payload["warnings"] = warnings
    payload["truncated"] = truncated
    output = cli.format_brief(cli.normalize_handoff(payload, "dawn"))
    assert output.splitlines()[-1] == f"截断 {expected}"
    expected_warnings = ", ".join(warnings) if warnings else "无"
    assert f"告警 {expected_warnings}" in output.splitlines()


@pytest.mark.parametrize(
    "invalid_team",
    [
        "",
        ".",
        "..",
        "../dawn",
        "dawn/other",
        "dawn\\other",
        "dawn?other=1",
        "dawn#fragment",
        "dawn%2fother",
        " dawn",
        "dawn ",
        "dawn\n",
        "a" * 257,
    ],
)
def test_invalid_team_ids_never_send_requests(invalid_team, capsys):
    def responder(path, headers):
        return json_response({}, status=500)

    with serve_api(responder) as (port, calls):
        code = cli.main(["--team", invalid_team, "--port", str(port), "--brief"])
        captured = capsys.readouterr()

    assert code == 1
    assert captured.out == ""
    assert "invalid teamId" in captured.err
    assert invalid_team.strip() not in captured.err or not invalid_team.strip()
    assert calls == []


@pytest.mark.parametrize("port", [0, -1, 65536])
def test_invalid_port_never_sends_requests(port, capsys):
    code = cli.main(["--team", "dawn", "--port", str(port)])
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "invalid port" in captured.err


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("teamId",), "other-team"),
        (("stage",), "promoted"),
        (("updatedAt",), 123),
        (("current", "status"), "reviewing\nSECRET_CONTROL"),
        (("current",), []),
        (("current",), {"roundId": "r1", "title": 1, "status": "ready"}),
        (("next",), {"roundId": "r2", "title": "t", "status": "draft"}),
        (("knowledgeId",), None),
        (("completedLanes",), True),
        (("completedLanes",), 5),
        (("totalLanes",), "4"),
        (("experiments",), {}),
        (
            ("experiments",),
            [
                {
                    "experimentId": "e1",
                    "title": "t",
                    "status": "done",
                }
            ],
        ),
        (("package",), {"available": True}),
        (("package", "available"), 1),
        (("package", "logs"), -1),
        (("warnings",), "WARNING"),
        (("warnings",), [1]),
        (("truncated",), 0),
    ],
)
def test_normalize_rejects_missing_or_mistyped_fields(path, value):
    payload = sample_handoff()
    _set_path(payload, path, value)
    with pytest.raises(cli.HandoffError):
        cli.normalize_handoff(payload, "dawn")


def test_normalize_rejects_missing_field_and_wrong_team():
    payload = sample_handoff()
    payload.pop("package")
    with pytest.raises(cli.HandoffError, match="missing field"):
        cli.normalize_handoff(payload, "dawn")
    with pytest.raises(cli.HandoffError, match="teamId"):
        cli.normalize_handoff(sample_handoff(), "../dawn")


def test_normalize_preserves_stage_and_statuses_without_promotion():
    payload = sample_handoff()
    payload["stage"] = "collecting"
    payload["current"]["status"] = "verified"  # type: ignore[index]
    payload["next"]["status"] = "draft"  # type: ignore[index]
    payload["warnings"] = ["STAGE_STATUS_CONFLICT"]
    result = cli.normalize_handoff(payload, "dawn")
    assert result["stage"] == "collecting"
    assert result["current"]["status"] == "verified"  # type: ignore[index]
    assert result["next"]["status"] == "draft"  # type: ignore[index]
    assert set(result) == {
        "teamId",
        "stage",
        "updatedAt",
        "current",
        "next",
        "knowledgeId",
        "completedLanes",
        "totalLanes",
        "experiments",
        "package",
        "warnings",
        "truncated",
    }


@pytest.mark.parametrize(
    "path",
    [
        ("updatedAt",),
        ("current", "roundId"),
        ("current", "status"),
        ("next", "roundId"),
        ("next", "status"),
        ("knowledgeId",),
    ],
)
def test_newlines_are_rejected_in_identifiers_and_status_fields(path):
    payload = sample_handoff()
    target = payload
    for key in path[:-1]:
        target = target[key]  # type: ignore[index]
    target[path[-1]] = f"{target[path[-1]]}\n篡改字段"
    with pytest.raises(cli.HandoffError, match=path[-1]):
        cli.normalize_handoff(payload, "dawn")


def test_newlines_are_rejected_in_warnings_and_experiment_identity_fields():
    payload = sample_handoff()
    payload["warnings"] = ["AUTOMATION_STALE\n伪造告警"]
    with pytest.raises(cli.HandoffError, match=r"warnings\[0\]"):
        cli.normalize_handoff(payload, "dawn")

    for field in ("experimentId", "status"):
        payload = sample_handoff()
        payload["experiments"][0][field] += "\n篡改字段"  # type: ignore[index]
        with pytest.raises(cli.HandoffError, match=field):
            cli.normalize_handoff(payload, "dawn")


@pytest.mark.parametrize(
    "control",
    [
        "\x00",
        "\x07",
        "\x08",
        "\t",
        "\x0b",
        "\x0c",
        "\r",
        "\x1b[31m",
        "\x1c",
        "\x7f",
        "\x85",
        "\x9b31m",
        "\u2028",
        "\u2029",
    ],
)
def test_free_text_rejects_control_character_escapes_without_echo(control):
    secret = "SECRET_ESCAPE"
    placements = []
    current_title = sample_handoff()
    current_title["current"]["title"] = f"标题{control}{secret}"  # type: ignore[index]
    placements.append("current.title")
    objective = sample_handoff()
    objective["next"]["objective"] = f"目标{control}{secret}"  # type: ignore[index]
    placements.append("next.objective")
    summary = sample_handoff()
    summary["experiments"][0]["reviewSummary"] = (  # type: ignore[index]
        f"结论{control}{secret}"
    )
    placements.append("experiments[0].reviewSummary")

    for payload, expected_path in zip(
        (current_title, objective, summary), placements, strict=True
    ):
        with pytest.raises(cli.HandoffError) as error:
            cli.normalize_handoff(payload, "dawn")
        message = str(error.value)
        assert expected_path in message
        assert secret not in message
        assert control not in message


@pytest.mark.parametrize(
    "token_payload",
    [
        {"controlToken": TOKEN},
        {"header": "X-Other-Header", "controlToken": TOKEN},
        {"header": cli.CONTROL_TOKEN_HEADER, "controlToken": "short"},
        {"header": cli.CONTROL_TOKEN_HEADER, "controlToken": TOKEN + "\n"},
        {"header": cli.CONTROL_TOKEN_HEADER, "controlToken": "x" * 5000},
        {
            "header": cli.CONTROL_TOKEN_HEADER,
            "controlToken": 12345,
            "debug": "SECRET_TOKEN_BODY",
        },
    ],
)
def test_invalid_control_token_response_is_rejected_without_leaking(
    token_payload, capsys
):
    def responder(path, headers):
        if path == cli.CONTROL_TOKEN_PATH:
            return json_response(token_payload)
        return json_response(sample_handoff())

    with serve_api(responder) as (port, calls):
        code = cli.main(["--team", "dawn", "--port", str(port)])
        captured = capsys.readouterr()

    assert code == 1
    assert captured.out == ""
    assert len(calls) == 1
    assert "SECRET_TOKEN_BODY" not in captured.err
    assert TOKEN not in captured.err


def test_handoff_http_error_does_not_echo_body_or_token(capsys):
    def responder(path, headers):
        if path == cli.CONTROL_TOKEN_PATH:
            return json_response(
                {"header": cli.CONTROL_TOKEN_HEADER, "controlToken": TOKEN}
            )
        return json_response(
            body=("SECRET_ERROR_BODY " + TOKEN).encode("utf-8"),
            status=503,
        )

    with serve_api(responder) as (port, calls):
        code = cli.main(["--team", "dawn", "--port", str(port)])
        captured = capsys.readouterr()

    assert code == 1
    assert captured.out == ""
    assert len(calls) == 2
    assert "HTTP 503" in captured.err
    assert "SECRET_ERROR_BODY" not in captured.err
    assert TOKEN not in captured.err


def test_redirect_is_not_followed(capsys):
    def target_responder(path, headers):
        return json_response(sample_handoff())

    with serve_api(target_responder) as (target_port, target_calls):
        redirect_url = f"http://127.0.0.1:{target_port}{HANDOFF_PATH}"

        def responder(path, headers):
            if path == cli.CONTROL_TOKEN_PATH:
                return json_response(
                    {"header": cli.CONTROL_TOKEN_HEADER, "controlToken": TOKEN}
                )
            return json_response(
                body=("SECRET_REDIRECT_BODY " + TOKEN).encode("utf-8"),
                status=302,
                headers={"Location": redirect_url},
            )

        with serve_api(responder) as (port, calls):
            code = cli.main(["--team", "dawn", "--port", str(port)])
            captured = capsys.readouterr()

    assert code == 1
    assert captured.out == ""
    assert len(calls) == 2
    assert target_calls == []
    assert "SECRET_REDIRECT_BODY" not in captured.err
    assert TOKEN not in captured.err


def test_unexpected_content_type_and_oversized_responses_are_rejected(
    monkeypatch, capsys
):
    def html_responder(path, headers):
        if path == cli.CONTROL_TOKEN_PATH:
            return json_response(
                {"header": cli.CONTROL_TOKEN_HEADER, "controlToken": TOKEN}
            )
        return json_response(
            body=b"<html>SECRET_HTML_BODY</html>",
            headers={"Content-Type": "text/html"},
        )

    with serve_api(html_responder) as (port, calls):
        assert cli.main(["--team", "dawn", "--port", str(port)]) == 1
        captured = capsys.readouterr()
    assert len(calls) == 2
    assert "SECRET_HTML_BODY" not in captured.err
    assert TOKEN not in captured.err

    monkeypatch.setattr(cli, "MAX_RESPONSE_BYTES", 96)

    def large_responder(path, headers):
        if path == cli.CONTROL_TOKEN_PATH:
            return json_response(
                {"header": cli.CONTROL_TOKEN_HEADER, "controlToken": TOKEN}
            )
        return json_response(body=b'{"teamId":"dawn","secret":"' + b"S" * 200 + b'"}')

    with serve_api(large_responder) as (port, calls):
        assert cli.main(["--team", "dawn", "--port", str(port)]) == 1
        captured = capsys.readouterr()
    assert len(calls) == 2
    assert "response too large" in captured.err
    assert "S" * 100 not in captured.err


def test_oversized_control_token_response_and_echoed_token_are_rejected(
    monkeypatch, capsys
):
    def large_token_responder(path, headers):
        return json_response(
            {
                "header": cli.CONTROL_TOKEN_HEADER,
                "controlToken": TOKEN,
                "padding": "X" * 200,
            }
        )

    monkeypatch.setattr(cli, "MAX_TOKEN_RESPONSE_BYTES", 128)
    with serve_api(large_token_responder) as (port, calls):
        assert cli.main(["--team", "dawn", "--port", str(port)]) == 1
        captured = capsys.readouterr()
    assert len(calls) == 1
    assert "response too large" in captured.err
    assert TOKEN not in captured.err

    monkeypatch.setattr(cli, "MAX_TOKEN_RESPONSE_BYTES", 16 * 1024)
    monkeypatch.setattr(cli, "MAX_RESPONSE_BYTES", 512 * 1024)

    def echo_responder(path, headers):
        if path == cli.CONTROL_TOKEN_PATH:
            return json_response(
                {"header": cli.CONTROL_TOKEN_HEADER, "controlToken": TOKEN}
            )
        payload = sample_handoff()
        payload["echo"] = TOKEN
        return json_response(payload)

    with serve_api(echo_responder) as (port, calls):
        assert cli.main(["--team", "dawn", "--port", str(port)]) == 1
        captured = capsys.readouterr()
    assert len(calls) == 2
    assert "sensitive response rejected" in captured.err
    assert TOKEN not in captured.err


def test_python_dash_b_entrypoint_outputs_utf8_brief_without_proxy():
    script = (
        Path(__file__).resolve().parents[1] / "scripts" / "team_research_handoff.py"
    )

    def responder(path, headers):
        if path == cli.CONTROL_TOKEN_PATH:
            return json_response(
                {"header": cli.CONTROL_TOKEN_HEADER, "controlToken": TOKEN}
            )
        if path == HANDOFF_PATH:
            return json_response(sample_handoff())
        return json_response({}, status=404)

    with serve_api(responder) as (port, calls):
        env = os.environ.copy()
        env.update(
            {
                "PYTHONIOENCODING": "utf-8",
                "HTTP_PROXY": "http://127.0.0.1:1",
                "HTTPS_PROXY": "http://127.0.0.1:1",
                "ALL_PROXY": "http://127.0.0.1:1",
            }
        )
        completed = subprocess.run(
            [
                sys.executable,
                "-B",
                str(script),
                "--team",
                "dawn",
                "--port",
                str(port),
                "--brief",
            ],
            cwd=Path(__file__).resolve().parents[1],
            env=env,
            capture_output=True,
            timeout=10,
            check=False,
        )

    assert len(calls) == 2
    assert completed.returncode == 0
    assert completed.stderr == b""
    decoded = completed.stdout.decode("utf-8")
    assert "阶段 已起草" in decoded
    assert "综述草稿" in decoded
    assert "包统计 可用" in decoded
    assert decoded.count("round-1") == 1
    assert decoded.count("round-2") == 1


def test_http_client_exception_is_sanitized(monkeypatch, capsys):
    class BrokenConnection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, *args, **kwargs):
            raise http.client.HTTPException("SECRET_HTTP_EXCEPTION")

        def close(self):
            pass

    monkeypatch.setattr(cli.http.client, "HTTPConnection", BrokenConnection)
    code = cli.main(["--team", "dawn", "--port", "18642"])
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err.strip() == "error: request failed"
