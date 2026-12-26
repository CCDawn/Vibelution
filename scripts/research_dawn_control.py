#!/usr/bin/env python3
"""Dawn-only stdin/stdout control CLI.

Status is enabled by default. Human control surfaces explicitly pass
--allow-control; model-facing tools must not expose this CLI or DawnControl.handle.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from core.research.workflow.dawn_control import ACTIONS, DawnControl

_MAX_STDIN_BYTES = 65536
_MUTATING_ACTIONS = frozenset(ACTIONS - {"status"})
_INPUT_ERRORS = frozenset(
    {
        "control_disabled",
        "input_too_large",
        "invalid_expected_revision",
        "invalid_guidance",
        "invalid_json",
        "invalid_request",
        "invalid_request_id",
        "invalid_utf8",
        "missing_expected_revision",
        "unexpected_guidance",
        "unsupported_action",
        "unsupported_field",
    }
)


class _ArgumentError(Exception):
    pass


class _InputError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _ArgumentError(message)


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="research_dawn_control.py",
        description="Dawn-only persistent plan control over one JSON line on stdin.",
    )
    parser.add_argument("--db", required=True, help="Dedicated Dawn control SQLite path.")
    parser.add_argument(
        "--allow-control",
        action="store_true",
        help="Enable human control mutations; status is the safe default.",
    )
    return parser


def _emit(payload: dict[str, Any]) -> None:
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
    stream = getattr(sys.stdout, "buffer", sys.stdout)
    if not hasattr(stream, "write"):
        raise RuntimeError("stdout write failed")
    stream.write(data if stream is not sys.stdout else data.decode("utf-8"))
    if hasattr(stream, "flush"):
        stream.flush()


def _error_response(control: DawnControl | None, error: str) -> dict[str, Any]:
    snapshot: dict[str, Any] = {}
    if control is not None:
        try:
            snapshot = control.handle({"action": "status", "requestId": "cli-status"})
        except Exception:  # noqa: BLE001 - keep the line protocol alive on status faults
            snapshot = {}
    return {
        "ok": False,
        "revision": snapshot.get("revision", 0),
        "mode": snapshot.get("mode", "auto"),
        "guidance": snapshot.get("guidance", ""),
        "active": snapshot.get("active"),
        "error": error,
    }


def _object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate json key")
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"unsupported json constant: {value}")


def _decode_stdin(raw: bytes) -> Any:
    if len(raw) > _MAX_STDIN_BYTES:
        raise _InputError("input_too_large")
    try:
        text = raw.decode("utf-8", "strict")
    except UnicodeDecodeError as error:
        raise _InputError("invalid_utf8") from error
    if text.endswith("\r\n"):
        text = text[:-2]
    elif text.endswith("\n"):
        text = text[:-1]
    if "\n" in text or "\r" in text or not text.strip():
        raise _InputError("invalid_json")
    try:
        return json.loads(
            text,
            object_pairs_hook=_object_pairs,
            parse_constant=_reject_constant,
        )
    except (TypeError, ValueError) as error:
        raise _InputError("invalid_json") from error


def _read_stdin() -> bytes:
    stream = getattr(sys.stdin, "buffer", sys.stdin)
    raw = stream.read(_MAX_STDIN_BYTES + 1)
    return raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _build_parser().parse_args(argv)
    except _ArgumentError:
        _emit(_error_response(None, "invalid_arguments"))
        return 2

    try:
        control = DawnControl(args.db)
    except (TypeError, ValueError):
        _emit(_error_response(None, "invalid_arguments"))
        return 2

    try:
        raw = _read_stdin()
    except OSError:
        _emit(_error_response(control, "invalid_request"))
        return 2
    try:
        payload = _decode_stdin(raw)
    except _InputError as error:
        _emit(_error_response(control, error.code))
        return 2

    action = payload.get("action") if isinstance(payload, dict) else None
    if isinstance(action, str) and action in _MUTATING_ACTIONS and not args.allow_control:
        _emit(_error_response(control, "control_disabled"))
        return 2

    response = control.handle(payload)
    _emit(response)
    if response.get("ok") is True:
        return 0
    return 2 if response.get("error") in _INPUT_ERRORS else 1


if __name__ == "__main__":
    raise SystemExit(main())
