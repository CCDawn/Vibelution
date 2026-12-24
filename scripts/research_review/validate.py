#!/usr/bin/env python3
"""Validate research-review artifacts and emit a compact knowledge delta."""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path
from urllib.parse import urlsplit


EVIDENCE_FIELDS = (
    "title",
    "url",
    "locator",
    "query",
    "finding",
    "limit",
    "decision",
)
OPS = {
    ">=": lambda actual, expected: actual >= expected,
    "<=": lambda actual, expected: actual <= expected,
    ">": lambda actual, expected: actual > expected,
    "<": lambda actual, expected: actual < expected,
}
TOLERANCE = 1e-9
TOTAL_WEIGHT = 100
KB_SCHEMA = "research-review-kb-delta-v1"


class ValidationProblem(ValueError):
    """Raised when an input violates the review validation contract."""


def fail(message: str) -> None:
    raise ValidationProblem(message)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            fail(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _reject_nonfinite_constant(token: str):
    fail(f"non-finite JSON number {token}")


def _parse_finite_float(token: str):
    value = float(token)
    if not math.isfinite(value):
        fail(f"non-finite JSON number {token}")
    return value


def load_json(path: Path):
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        fail(f"{path.name}: missing required file")
    except (OSError, UnicodeError) as exc:
        fail(f"{path.name}: cannot read UTF-8 JSON ({exc})")
    try:
        return json.loads(
            raw,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_nonfinite_constant,
            parse_float=_parse_finite_float,
        )
    except ValidationProblem as exc:
        fail(f"{path.name}: {exc}")
    except (json.JSONDecodeError, ValueError) as exc:
        fail(f"{path.name}: invalid JSON ({exc})")


def _object(value, where: str):
    if not isinstance(value, dict):
        fail(f"{where}: must be a JSON object")
    return value


def _exact_keys(value, expected, where: str):
    obj = _object(value, where)
    wanted = set(expected)
    actual = set(obj)
    if actual != wanted:
        missing = sorted(wanted - actual)
        extra = sorted(actual - wanted)
        fail(f"{where}: wrong keys (missing={missing}, extra={extra})")
    return obj


def _text(value, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        fail(f"{where}: must be a non-empty string")
    return value


def _number(value, where: str):
    if isinstance(value, bool):
        fail(f"{where}: boolean is not allowed as a number")
    if not isinstance(value, (int, float)):
        fail(f"{where}: must be a number")
    if isinstance(value, float) and not math.isfinite(value):
        fail(f"{where}: must be finite")
    return value


def _boolean(value, where: str) -> bool:
    if type(value) is not bool:
        fail(f"{where}: must be a JSON boolean")
    return value


def _same_number(left, right, where: str) -> None:
    if left == right:
        return
    try:
        close = abs(left - right) <= TOLERANCE
    except OverflowError:
        close = False
    if not close:
        fail(
            f"{where}: audit/report mismatch "
            f"({left!r} vs {right!r}, tolerance {TOLERANCE:g})"
        )


def validate_policy(policy):
    """Validate the line, stage, and weight policy and return a normalized copy."""
    policy = _exact_keys(policy, ("lines",), "policy.json")
    specifications = _object(policy["lines"], "policy.json.lines")
    if not specifications:
        fail("policy.json.lines: must be a non-empty object")

    for line in specifications:
        _text(line, "policy.json.lines key")

    normalized = {}
    total_weight = 0
    for line in sorted(specifications):
        where = f"policy.json.lines.{line}"
        specification = _exact_keys(
            specifications[line], ("stage", "weight"), where
        )
        stage = specification["stage"]
        if type(stage) is not int or stage < 1:
            fail(f"{where}.stage: must be a positive integer")
        weight = _number(specification["weight"], f"{where}.weight")
        if weight <= 0:
            fail(f"{where}.weight: must be greater than zero")
        normalized[line] = {"stage": stage, "weight": weight}
        total_weight += weight

    try:
        total_ok = abs(total_weight - TOTAL_WEIGHT) <= TOLERANCE
    except OverflowError:
        total_ok = False
    if not total_ok:
        fail(
            f"policy.json.lines: weights must total {TOTAL_WEIGHT} "
            f"(got {total_weight!r})"
        )
    return normalized


def validate_scores(audit, report, policy):
    lines = tuple(policy)
    numbers = {}
    for label, payload in (("audit.json", audit), ("report.json", report)):
        _exact_keys(payload, lines, label)
        for line in lines:
            _object(payload[line], f"{label}.{line}")

    for line in lines:
        audit_line = audit[line]
        report_line = report[line]
        if not audit_line:
            fail(f"audit.json.{line}: metric map must be non-empty")
        if not report_line:
            fail(f"report.json.{line}: metric map must be non-empty")
        audit_keys = set(audit_line)
        report_keys = set(report_line)
        if audit_keys != report_keys:
            missing = sorted(audit_keys - report_keys)
            extra = sorted(report_keys - audit_keys)
            fail(
                f"{line}: audit/report metric keys differ "
                f"(missing={missing}, extra={extra})"
            )
        line_numbers = {}
        for metric in sorted(report_line):
            if not isinstance(metric, str) or not metric.strip():
                fail(f"{line}: metric names must be non-empty strings")
            audit_value = _number(audit_line[metric], f"audit.json.{line}.{metric}")
            report_value = _number(
                report_line[metric], f"report.json.{line}.{metric}"
            )
            _same_number(audit_value, report_value, f"{line}.{metric}")
            line_numbers[metric] = report_value
        numbers[line] = line_numbers
    return numbers


def validate_preread(preread, policy):
    _object(preread, "preread.json")
    review_id = _text(preread.get("review_id"), "preread.json.review_id")
    lines = _exact_keys(preread.get("lines"), tuple(policy), "preread.json.lines")

    for line in policy:
        where = f"preread.json.lines.{line}"
        specification = _object(lines[line], where)
        stage = specification.get("stage")
        expected_stage = policy[line]["stage"]
        if type(stage) is not int or stage != expected_stage:
            fail(f"{where}.stage: expected integer {expected_stage}")
        _text(specification.get("goal"), f"{where}.goal")
        weight = _number(specification.get("weight"), f"{where}.weight")
        if weight != policy[line]["weight"]:
            fail(f"{where}.weight: expected {policy[line]['weight']}")
        criteria = specification.get("criteria")
        if not isinstance(criteria, list) or not criteria:
            fail(f"{where}.criteria: must be a non-empty list")
        for index, item in enumerate(criteria):
            item_where = f"{where}.criteria[{index}]"
            item = _object(item, item_where)
            _text(item.get("metric"), f"{item_where}.metric")
            op = item.get("op")
            if not isinstance(op, str) or op not in OPS:
                fail(f"{item_where}.op: expected one of >=, <=, >, <")
            _number(item.get("value"), f"{item_where}.value")

    evidence = _exact_keys(
        preread.get("evidence"), tuple(policy), "preread.json.evidence"
    )
    for line in policy:
        where = f"preread.json.evidence.{line}"
        items = evidence[line]
        if not isinstance(items, list) or len(items) < 2:
            fail(f"{where}: at least two evidence records are required")
        urls = set()
        for index, item in enumerate(items):
            item_where = f"{where}[{index}]"
            item = _object(item, item_where)
            for field in EVIDENCE_FIELDS:
                _text(item.get(field), f"{item_where}.{field}")
            url = item["url"]
            if any(char.isspace() for char in url):
                fail(f"{item_where}.url: must not contain whitespace")
            try:
                parsed = urlsplit(url)
                hostname = parsed.hostname
            except ValueError as exc:
                fail(f"{item_where}.url: invalid URL ({exc})")
            if parsed.scheme.lower() != "https" or not parsed.netloc or not hostname:
                fail(f"{item_where}.url: must be an absolute https URL")
            urls.add(url)
        if len(urls) < 2:
            fail(f"{where}: requires at least two distinct https URLs")
    return review_id


def validate_decision(decision, expected_review_id: str, policy):
    _object(decision, "decision.json")
    review_id = _text(decision.get("review_id"), "decision.json.review_id")
    if review_id != expected_review_id:
        fail(
            f"decision.json.review_id: {review_id!r} does not match "
            f"preread review_id {expected_review_id!r}"
        )
    if "promote" not in decision:
        fail("decision.json.promote: must be explicitly false")
    if decision["promote"] is not False:
        fail(
            "decision.json.promote: promotion is forbidden; "
            "value must be boolean false"
        )

    lines = _exact_keys(
        decision.get("lines"), tuple(policy), "decision.json.lines"
    )
    normalized = {}
    for line in policy:
        where = f"decision.json.lines.{line}"
        item = _object(lines[line], where)
        normalized[line] = {
            "qualified": _boolean(item.get("qualified"), f"{where}.qualified"),
            "conclusion": _text(item.get("conclusion"), f"{where}.conclusion"),
            "limitation": _text(item.get("limitation"), f"{where}.limitation"),
            "next": _text(item.get("next"), f"{where}.next"),
        }
    return normalized


def evaluate_criteria(lines, numbers, decisions, policy):
    judgments = {}
    for line in policy:
        details = []
        failures = []
        for index, criterion in enumerate(lines[line]["criteria"]):
            metric = criterion["metric"]
            if metric not in numbers[line]:
                fail(
                    f"preread.json.lines.{line}.criteria[{index}].metric: "
                    f"unknown metric {metric!r}"
                )
            actual = numbers[line][metric]
            expected = criterion["value"]
            passed = bool(OPS[criterion["op"]](actual, expected))
            detail = {
                "metric": metric,
                "op": criterion["op"],
                "value": expected,
                "passed": passed,
            }
            details.append(detail)
            if not passed:
                failures.append(
                    f"{metric}={actual!r} fails {criterion['op']} {expected!r}"
                )

        machine_qualified = all(item["passed"] for item in details)
        claimed = decisions[line]["qualified"]
        if claimed is not machine_qualified:
            detail = "; ".join(failures) if failures else "every criterion passed"
            fail(
                f"decision.json.lines.{line}.qualified="
                f"{str(claimed).lower()} disagrees with criteria conjunction="
                f"{str(machine_qualified).lower()} ({detail})"
            )
        judgments[line] = {
            "qualified": machine_qualified,
            "criteria": details,
        }
    return judgments


def _canonical_sha256(value) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_delta(review_id, preread, numbers, decisions, judgments, policy):
    goals = {line: preread["lines"][line]["goal"] for line in policy}
    summary = {
        line: {
            "conclusion": decisions[line]["conclusion"],
            "limitation": decisions[line]["limitation"],
            "next": decisions[line]["next"],
        }
        for line in policy
    }
    fingerprints = {}
    for line in policy:
        evidence = preread["evidence"][line]
        fingerprints[line] = {
            "count": len(evidence),
            "sha256": _canonical_sha256(evidence),
        }
    return {
        "schema": KB_SCHEMA,
        "review_id": review_id,
        "promote": False,
        "goals": goals,
        "judgments": judgments,
        "numbers": numbers,
        "summary": summary,
        "evidence_fingerprints": fingerprints,
    }


def validate_directory(directory):
    directory = Path(directory)
    policy = validate_policy(load_json(directory / "policy.json"))
    preread = load_json(directory / "preread.json")
    audit = load_json(directory / "audit.json")
    report = load_json(directory / "report.json")
    decision = load_json(directory / "decision.json")

    review_id = validate_preread(preread, policy)
    numbers = validate_scores(audit, report, policy)
    decisions = validate_decision(decision, review_id, policy)
    judgments = evaluate_criteria(
        preread["lines"], numbers, decisions, policy
    )
    delta = build_delta(
        review_id, preread, numbers, decisions, judgments, policy
    )

    payload = (
        json.dumps(delta, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    ).encode("utf-8")
    try:
        (directory / "kb_delta.json").write_bytes(payload)
    except OSError as exc:
        fail(f"kb_delta.json: cannot write ({exc})")
    return delta


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments:
        print("usage: validate.py", file=sys.stderr)
        return 2
    try:
        delta = validate_directory(Path(__file__).resolve().parent)
    except (ValidationProblem, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"OK: {delta['review_id']} -> kb_delta.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
