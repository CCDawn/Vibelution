#!/usr/bin/env python3
"""Verify a trusted AutoDL settlement statement and shutdown receipt offline.

This tool never contacts AutoDL. A trusted operator exports and normalizes
settled charge lines from AutoDL; this module validates their binding,
coverage, exact milli-CNY total, and the separately observed shutdown before
writing a new verification receipt.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NoReturn

SCHEMA_VERSION = 1
MAX_INPUT_BYTES = 4 * 1024 * 1024
MAX_ITEMS = 10_000
MAX_SAFE_INTEGER = 9_007_199_254_740_991
MAX_TOTAL_CENTS = 10**12
MILLIS_PER_HOUR = 3_600_000
MILLIS_PER_CENT = 10

ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
ITEM_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
INSTANCE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{3,63}")
MACHINE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
DIGEST_RE = re.compile(r"[0-9a-f]{64}")

BINDING_KEYS = frozenset(
    {
        "jobId",
        "teamId",
        "specHash",
        "quoteDigest",
        "instanceUuid",
        "machineId",
        "startedAtMs",
        "deadlineMs",
        "hourlyMills",
        "maxTotalCents",
    }
)
SHUTDOWN_KEYS = frozenset(
    {"instanceUuid", "machineId", "status", "stoppedAtMs", "observedAtMs", "sourceSha256"}
)
STATEMENT_KEYS = frozenset(
    {
        "schemaVersion",
        "currency",
        "amountUnit",
        "instanceUuid",
        "machineId",
        "periodStartMs",
        "periodEndMs",
        "status",
        "sourceSha256",
        "items",
    }
)
ITEM_KEYS = frozenset(
    {"itemId", "instanceUuid", "machineId", "feeType", "billingStartMs", "billingEndMs", "amountMills"}
)


class SettlementError(ValueError):
    """A sanitized verification or CLI failure identified by a stable code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _fail(code: str) -> NoReturn:
    raise SettlementError(code)


def _object(value: Any, keys: frozenset[str], code: str) -> dict[str, Any]:
    if type(value) is not dict or set(value) != keys:
        _fail(code)
    return value


def _text(value: Any, pattern: re.Pattern[str], code: str) -> str:
    if type(value) is not str or pattern.fullmatch(value) is None:
        _fail(code)
    return value


def _integer(value: Any, low: int, high: int, code: str) -> int:
    if type(value) is not int or not low <= value <= high:
        _fail(code)
    return value


def _sha256_json(value: Any) -> str:
    raw = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _check_binding(binding: Any) -> dict[str, Any]:
    doc = _object(binding, BINDING_KEYS, "invalid_binding")
    _text(doc["jobId"], ID_RE, "invalid_binding")
    _text(doc["teamId"], ID_RE, "invalid_binding")
    _text(doc["specHash"], DIGEST_RE, "invalid_binding")
    _text(doc["quoteDigest"], DIGEST_RE, "invalid_binding")
    _text(doc["instanceUuid"], INSTANCE_RE, "invalid_binding")
    _text(doc["machineId"], MACHINE_RE, "invalid_binding")
    _integer(doc["startedAtMs"], 0, MAX_SAFE_INTEGER, "invalid_binding")
    deadline = _integer(doc["deadlineMs"], 0, MAX_SAFE_INTEGER, "invalid_binding")
    _integer(doc["hourlyMills"], 1, MAX_SAFE_INTEGER, "invalid_binding")
    _integer(doc["maxTotalCents"], 1, MAX_TOTAL_CENTS, "invalid_binding")
    if deadline <= doc["startedAtMs"]:
        _fail("invalid_binding")
    return doc


def _check_shutdown(shutdown: Any, binding: dict[str, Any]) -> dict[str, Any]:
    doc = _object(shutdown, SHUTDOWN_KEYS, "invalid_shutdown")
    _text(doc["instanceUuid"], INSTANCE_RE, "invalid_shutdown")
    _text(doc["machineId"], MACHINE_RE, "invalid_shutdown")
    _text(doc["sourceSha256"], DIGEST_RE, "invalid_shutdown")
    if type(doc["status"]) is not str:
        _fail("invalid_shutdown")
    if doc["status"] != "shutdown":
        _fail("not_shutdown")
    stopped = _integer(doc["stoppedAtMs"], 0, MAX_SAFE_INTEGER, "invalid_shutdown")
    observed = _integer(doc["observedAtMs"], 0, MAX_SAFE_INTEGER, "invalid_shutdown")
    if doc["instanceUuid"] != binding["instanceUuid"] or doc["machineId"] != binding["machineId"]:
        _fail("shutdown_mismatch")
    if stopped <= binding["startedAtMs"] or observed < stopped:
        _fail("invalid_shutdown_window")
    if stopped > binding["deadlineMs"]:
        _fail("deadline_exceeded")
    return doc


def _check_statement(statement: Any, binding: dict[str, Any], shutdown: dict[str, Any]) -> int:
    doc = _object(statement, STATEMENT_KEYS, "invalid_statement")
    if type(doc["schemaVersion"]) is not int or doc["schemaVersion"] != SCHEMA_VERSION:
        _fail("invalid_statement")
    if doc["currency"] != "CNY" or doc["amountUnit"] != "milliCNY":
        _fail("invalid_statement")
    _text(doc["instanceUuid"], INSTANCE_RE, "invalid_statement")
    _text(doc["machineId"], MACHINE_RE, "invalid_statement")
    _text(doc["sourceSha256"], DIGEST_RE, "invalid_statement")
    period_start = _integer(doc["periodStartMs"], 0, MAX_SAFE_INTEGER, "invalid_statement")
    period_end = _integer(doc["periodEndMs"], 0, MAX_SAFE_INTEGER, "invalid_statement")
    if doc["instanceUuid"] != binding["instanceUuid"] or doc["machineId"] != binding["machineId"]:
        _fail("statement_mismatch")
    if type(doc["status"]) is not str:
        _fail("invalid_statement")
    if doc["status"] != "settled":
        _fail("not_settled")
    if period_start >= period_end or period_start > binding["startedAtMs"] or period_end < shutdown["stoppedAtMs"]:
        _fail("statement_period_incomplete")

    items = doc["items"]
    if type(items) is not list or not 1 <= len(items) <= MAX_ITEMS:
        _fail("invalid_statement")
    seen_ids: set[str] = set()
    intervals: list[tuple[int, int]] = []
    total_mills = 0
    for raw_item in items:
        item = _object(raw_item, ITEM_KEYS, "invalid_statement")
        item_id = _text(item["itemId"], ITEM_ID_RE, "invalid_statement")
        if item_id in seen_ids:
            _fail("duplicate_item")
        seen_ids.add(item_id)
        _text(item["instanceUuid"], INSTANCE_RE, "invalid_statement")
        _text(item["machineId"], MACHINE_RE, "invalid_statement")
        if item["instanceUuid"] != binding["instanceUuid"] or item["machineId"] != binding["machineId"]:
            _fail("statement_mismatch")
        if type(item["feeType"]) is not str:
            _fail("invalid_statement")
        if item["feeType"] != "gpu_rental":
            _fail("fee_not_allowed")
        item_start = _integer(item["billingStartMs"], 0, MAX_SAFE_INTEGER, "invalid_statement")
        item_end = _integer(item["billingEndMs"], 0, MAX_SAFE_INTEGER, "invalid_statement")
        if item_end <= item_start:
            _fail("invalid_statement")
        if item_start < binding["startedAtMs"] or item_end > shutdown["stoppedAtMs"]:
            _fail("billing_outside_instance")
        amount = _integer(item["amountMills"], 0, MAX_SAFE_INTEGER, "invalid_statement")
        total_mills += amount
        intervals.append((item_start, item_end))

    cursor = binding["startedAtMs"]
    for item_start, item_end in sorted(intervals):
        if item_start < cursor:
            _fail("duplicate_charge")
        if item_start > cursor:
            _fail("billing_gap")
        cursor = item_end
    if cursor != shutdown["stoppedAtMs"]:
        _fail("billing_gap")
    return total_mills


def verify_settlement(*, binding: dict, shutdown: dict, statement: dict) -> dict:
    """Strictly verify shutdown and settled charges, returning a receipt dictionary."""
    binding_doc = _check_binding(binding)
    shutdown_doc = _check_shutdown(shutdown, binding_doc)
    cost_mills = _check_statement(statement, binding_doc, shutdown_doc)
    duration_ms = shutdown_doc["stoppedAtMs"] - binding_doc["startedAtMs"]
    if cost_mills * MILLIS_PER_HOUR > binding_doc["hourlyMills"] * duration_ms:
        _fail("rate_limit_exceeded")
    if cost_mills > binding_doc["maxTotalCents"] * MILLIS_PER_CENT:
        _fail("total_limit_exceeded")
    cost_cents = (cost_mills + 5) // MILLIS_PER_CENT
    return {
        "schemaVersion": SCHEMA_VERSION,
        "ok": True,
        "verified": True,
        "jobId": binding_doc["jobId"],
        "teamId": binding_doc["teamId"],
        "specHash": binding_doc["specHash"],
        "quoteDigest": binding_doc["quoteDigest"],
        "instanceUuid": binding_doc["instanceUuid"],
        "machineId": binding_doc["machineId"],
        "costCents": cost_cents,
        "costMills": cost_mills,
        "rounding": "ROUND_HALF_UP",
        "currency": "CNY",
        "amountUnit": "milliCNY",
        "bindingSha256": _sha256_json(binding_doc),
        "shutdownSha256": _sha256_json(shutdown_doc),
        "statementSha256": _sha256_json(statement),
    }


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            _fail("json_invalid")
        result[key] = value
    return result


def _reject_non_integer_number(_: str) -> NoReturn:
    _fail("json_invalid")


def _read_json(path_text: str) -> Any:
    try:
        with Path(path_text).open("rb") as handle:
            raw = handle.read(MAX_INPUT_BYTES + 1)
    except OSError:
        _fail("file_unreadable")
    if len(raw) > MAX_INPUT_BYTES:
        _fail("file_too_large")
    try:
        text = raw.decode("utf-8")
        return json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_float=_reject_non_integer_number,
            parse_constant=_reject_non_integer_number,
        )
    except SettlementError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        _fail("json_invalid")


def _write_receipt(path_text: str, receipt: dict[str, Any]) -> None:
    path = Path(path_text)
    if os.path.lexists(path):
        _fail("output_exists")
    data = (
        json.dumps(receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(str(path), flags, 0o600)
    except FileExistsError:
        _fail("output_exists")
    except OSError:
        _fail("write_failed")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        _fail("write_failed")


def _verify_command(args: argparse.Namespace) -> dict[str, Any]:
    binding = _read_json(args.binding)
    shutdown = _read_json(args.shutdown)
    statement = _read_json(args.statement)
    receipt = verify_settlement(binding=binding, shutdown=shutdown, statement=statement)
    _write_receipt(args.out, receipt)
    return receipt


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        _fail("cli_invalid")


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="research_autodl_billing.py",
        description="Verify AutoDL shutdown and settled billing JSON inputs offline.",
        allow_abbrev=False,
    )
    parser.add_argument("--binding", required=True)
    parser.add_argument("--shutdown", required=True)
    parser.add_argument("--statement", required=True)
    parser.add_argument("--out", required=True)
    return parser


def _emit_json(payload: dict[str, Any]) -> None:
    data = (json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode(
        "utf-8"
    )
    try:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    except AttributeError:
        sys.stdout.write(data.decode("utf-8"))
        sys.stdout.flush()


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _build_parser().parse_args(argv)
        _emit_json(_verify_command(args))
        return 0
    except SettlementError as exc:
        _emit_json({"ok": False, "error": {"code": exc.code}})
        return 2
    except KeyboardInterrupt:
        _emit_json({"ok": False, "error": {"code": "interrupted"}})
        return 130
    except Exception:  # noqa: BLE001
        _emit_json({"ok": False, "error": {"code": "internal_error"}})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
