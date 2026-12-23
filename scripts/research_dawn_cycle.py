#!/usr/bin/env python3
"""受信本机 CLI：有界推进持久化科研提案并查询真实账本状态。

默认且唯一会写 R1 的路径是 ``advance --execute``，它只登记``proposed``
候选实验。所有审批、执行、评审、决定、租卡、付费、训练与晋级均不在本工具范围。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from core.web.services.research_dawn_cycle import (
    SCHEMA_VERSION,
    ResearchDawnCycleError,
    ResearchDawnCycleValidationError,
    advance_cycle,
    load_manifest,
    load_spec_file_request,
    open_existing_batch_jobs,
    open_existing_ledger,
    status_cycle,
)
from core.web.services.research_ledger_service import ResearchLedgerError


class CliError(Exception):
    """稳定的 CLI 参数错误，输出 JSON 而非 argparse 文本。"""

    def __init__(self, detail: str, *, code: str = "cli_invalid") -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CliError(message)


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="research_dawn_cycle.py",
        description="有界科研提案登记、状态查询与下一步行动生成。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    advance = subparsers.add_parser(
        "advance",
        help="验证多臂输入并默认 dry-run；显式 --execute 只登记 proposed 提案。",
    )
    advance.add_argument("--ledger-db", required=True)
    source = advance.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest")
    source.add_argument("--spec-file", action="append", dest="spec_files")
    advance.add_argument("--team-id")
    advance.add_argument("--project-id")
    advance.add_argument("--round-id")
    advance.add_argument("--actor-id")
    advance.add_argument(
        "--role",
        help="原生 proposer 角色：research_assistant 或 research_mentor",
    )
    advance.add_argument(
        "--execute",
        action="store_true",
        help="显式写入 R1 proposed 提案；省略时严格 dry-run。",
    )
    advance.add_argument("--max-workers", type=int, default=4)
    advance.add_argument(
        "--batch-db",
        help="可选：既有 R3 批处理库，仅以只读连接汇总作业失败状态。",
    )

    status = subparsers.add_parser(
        "status", help="只读查询 team/project/round 的真实 R1 状态与待办。"
    )
    status.add_argument("--ledger-db", required=True)
    status.add_argument("--team-id", required=True)
    status.add_argument("--project-id", required=True)
    status.add_argument("--round-id", required=True)
    status.add_argument(
        "--batch-db",
        help="可选：既有 R3 批处理库，仅以只读连接汇总作业失败状态。",
    )
    return parser


def _emit_json(payload: dict[str, Any]) -> None:
    data = (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")
    try:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    except AttributeError:
        sys.stdout.write(data.decode("utf-8"))
        sys.stdout.flush()


def _error_payload(
    command: str,
    *,
    code: str,
    detail: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "detail": detail}
    if details:
        error["details"] = details
    payload: dict[str, Any] = {
        "ok": False,
        "schemaVersion": SCHEMA_VERSION,
        "error": error,
    }
    if command:
        payload["command"] = command
    return payload


def _build_request(args: argparse.Namespace):
    if args.manifest is not None:
        return load_manifest(
            args.manifest,
            team_id=args.team_id,
            project_id=args.project_id,
            round_id=args.round_id,
            actor_id=args.actor_id,
            role=args.role,
        )
    missing = [
        label
        for label, value in (
            ("--team-id", args.team_id),
            ("--project-id", args.project_id),
            ("--round-id", args.round_id),
            ("--actor-id", args.actor_id),
            ("--role", args.role),
        )
        if value is None
    ]
    if missing:
        raise ResearchDawnCycleValidationError(
            f"--spec-file 模式缺少参数: {', '.join(missing)}",
            code="missing_scope_field",
            details={"missing": missing},
        )
    return load_spec_file_request(
        args.spec_files,
        team_id=args.team_id,
        project_id=args.project_id,
        round_id=args.round_id,
        actor_id=args.actor_id,
        role=args.role,
    )


def _run_command(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    ledger = open_existing_ledger(args.ledger_db)
    batch = open_existing_batch_jobs(args.batch_db) if args.batch_db else None
    if args.command == "status":
        payload = status_cycle(
            ledger,
            team_id=args.team_id,
            project_id=args.project_id,
            round_id=args.round_id,
            batch=batch,
        )
        payload["command"] = "status"
        return 0, payload

    request = _build_request(args)
    payload = advance_cycle(
        ledger,
        request,
        batch=batch,
        dry_run=not bool(args.execute),
        max_workers=args.max_workers,
    )
    payload["command"] = "advance"
    return (0 if payload.get("ok") else 2), payload


def main(argv: Sequence[str] | None = None) -> int:
    command = ""
    try:
        args = _build_parser().parse_args(argv)
        command = str(args.command)
        returncode, payload = _run_command(args)
        _emit_json(payload)
        return returncode
    except CliError as error:
        _emit_json(_error_payload(command, code=error.code, detail=error.detail))
        return 2
    except ResearchDawnCycleError as error:
        _emit_json(
            _error_payload(
                command,
                code=error.code,
                detail=str(error),
                details=dict(error.details) if error.details else None,
            )
        )
        return 2
    except ResearchLedgerError as error:
        _emit_json(
            _error_payload(
                command,
                code="research_ledger_error",
                detail=str(error),
            )
        )
        return 2
    except sqlite3.Error:
        _emit_json(
            _error_payload(
                command,
                code="sqlite_error",
                detail="本地账本读取或写入失败",
            )
        )
        return 2
    except OSError:
        _emit_json(
            _error_payload(
                command,
                code="local_io_error",
                detail="本地文件不可访问",
            )
        )
        return 2
    except KeyboardInterrupt:
        _emit_json(
            _error_payload(
                command,
                code="interrupted",
                detail="执行被中断；使用相同 manifest 重试可幂等恢复。",
            )
        )
        return 130
    # CLI 边界必须保持单对象 JSON 协议；内部未预期异常不向调用方泄露堆栈或路径。
    except Exception:  # noqa: BLE001
        _emit_json(
            _error_payload(
                command,
                code="internal_error",
                detail="未预期的本地错误；账本可能已部分提交，请用 status 核对后用相同 manifest 重试。",
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
