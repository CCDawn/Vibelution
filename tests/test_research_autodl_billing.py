"""Offline contract tests for AutoDL shutdown and settled-billing verification."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from scripts import research_autodl_billing as billing

JOB = "job-a"
TEAM = "team-r4"
SPEC = "a" * 64
QUOTE = "b" * 64
INSTANCE = "inst-00001-abcdefgh"
MACHINE = "machinea1"
START = 1_760_000_000_000
HOUR = 3_600_000
STOP = START + 3 * HOUR
DEADLINE = STOP + 600_000
SOURCE = "c" * 64


def _canonical_sha256(value: Any) -> str:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _binding(**changes: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "jobId": JOB,
        "teamId": TEAM,
        "specHash": SPEC,
        "quoteDigest": QUOTE,
        "instanceUuid": INSTANCE,
        "machineId": MACHINE,
        "startedAtMs": START,
        "deadlineMs": DEADLINE,
        "hourlyMills": 1600,
        "maxTotalCents": 500,
    }
    doc.update(changes)
    return doc


def _shutdown(**changes: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "instanceUuid": INSTANCE,
        "machineId": MACHINE,
        "status": "shutdown",
        "stoppedAtMs": STOP,
        "observedAtMs": STOP + 500,
        "sourceSha256": "d" * 64,
    }
    doc.update(changes)
    return doc


def _item(
    item_id: str,
    start: int,
    end: int,
    amount_mills: int,
    *,
    instance_uuid: str = INSTANCE,
    machine_id: str = MACHINE,
    fee_type: str = "gpu_rental",
) -> dict[str, Any]:
    return {
        "itemId": item_id,
        "instanceUuid": instance_uuid,
        "machineId": machine_id,
        "feeType": fee_type,
        "billingStartMs": start,
        "billingEndMs": end,
        "amountMills": amount_mills,
    }


def _statement(items: list[dict[str, Any]] | None = None, **changes: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "schemaVersion": 1,
        "currency": "CNY",
        "amountUnit": "milliCNY",
        "instanceUuid": INSTANCE,
        "machineId": MACHINE,
        "periodStartMs": START - HOUR,
        "periodEndMs": STOP + HOUR,
        "status": "settled",
        "sourceSha256": SOURCE,
        "items": [
            _item("settled-line-1", START, START + HOUR, 1500),
            _item("settled-line-2", START + HOUR, STOP, 3245),
        ],
    }
    if items is not None:
        doc["items"] = items
    doc.update(changes)
    return doc


def _single_case(amount_mills: int, *, duration_ms: int = HOUR, hourly_mills: int = 100_000, max_total_cents: int = 100_000):
    stop = START + duration_ms
    binding = _binding(
        deadlineMs=stop,
        hourlyMills=hourly_mills,
        maxTotalCents=max_total_cents,
    )
    shutdown = _shutdown(stoppedAtMs=stop, observedAtMs=stop + 1)
    statement = _statement(
        [_item("only-line", START, stop, amount_mills)],
        periodStartMs=START,
        periodEndMs=stop,
    )
    return binding, shutdown, statement


def test_verify_success_returns_exact_receipt_and_inputs_are_unchanged():
    binding, shutdown, statement = _binding(), _shutdown(), _statement()
    original = copy.deepcopy((binding, shutdown, statement))

    receipt = billing.verify_settlement(binding=binding, shutdown=shutdown, statement=statement)

    assert (binding, shutdown, statement) == original
    assert receipt["ok"] is True and receipt["verified"] is True
    assert receipt["schemaVersion"] == 1
    assert receipt["jobId"] == JOB and receipt["teamId"] == TEAM
    assert receipt["instanceUuid"] == INSTANCE and receipt["machineId"] == MACHINE
    assert receipt["costMills"] == 4745
    assert receipt["costCents"] == 475
    assert receipt["rounding"] == "ROUND_HALF_UP"
    assert receipt["currency"] == "CNY" and receipt["amountUnit"] == "milliCNY"
    assert receipt["bindingSha256"] == _canonical_sha256(binding)
    assert receipt["shutdownSha256"] == _canonical_sha256(shutdown)
    assert receipt["statementSha256"] == _canonical_sha256(statement)
    json.dumps(receipt, allow_nan=False)


def test_verify_accepts_unsorted_contiguous_items():
    binding, shutdown, statement = _binding(), _shutdown(), _statement()
    statement["items"].reverse()

    receipt = billing.verify_settlement(binding=binding, shutdown=shutdown, statement=statement)

    assert receipt["costMills"] == 4745
    assert receipt["costCents"] == 475


@pytest.mark.parametrize(
    ("amount_mills", "expected_cents"),
    [(0, 0), (1, 0), (4, 0), (5, 1), (14, 1), (15, 2), (4744, 474), (4745, 475), (4750, 475)],
)
def test_cost_cents_uses_explicit_half_up_rounding_from_mills(amount_mills, expected_cents):
    binding, shutdown, statement = _single_case(amount_mills)

    receipt = billing.verify_settlement(binding=binding, shutdown=shutdown, statement=statement)

    assert receipt["costMills"] == amount_mills
    assert receipt["costCents"] == expected_cents


def test_rate_cap_uses_exact_unrounded_mills_and_allows_exact_boundary():
    at_cap = _single_case(1000, hourly_mills=1000, max_total_cents=10_000)
    assert billing.verify_settlement(binding=at_cap[0], shutdown=at_cap[1], statement=at_cap[2])["costMills"] == 1000

    over_cap = _single_case(1001, hourly_mills=1000, max_total_cents=10_000)
    with pytest.raises(billing.SettlementError) as error:
        billing.verify_settlement(binding=over_cap[0], shutdown=over_cap[1], statement=over_cap[2])
    assert error.value.code == "rate_limit_exceeded"


def test_rate_cap_rejects_fractional_mill_overage_without_rounding_up():
    at_cap = _single_case(1111, duration_ms=1000, hourly_mills=4_000_000, max_total_cents=100_000)
    billing.verify_settlement(binding=at_cap[0], shutdown=at_cap[1], statement=at_cap[2])

    over_cap = _single_case(1112, duration_ms=1000, hourly_mills=4_000_000, max_total_cents=100_000)
    with pytest.raises(billing.SettlementError) as error:
        billing.verify_settlement(binding=over_cap[0], shutdown=over_cap[1], statement=over_cap[2])
    assert error.value.code == "rate_limit_exceeded"


def test_total_cap_is_checked_before_cost_cents_rounding():
    at_cap = _single_case(10, hourly_mills=100_000, max_total_cents=1)
    assert billing.verify_settlement(binding=at_cap[0], shutdown=at_cap[1], statement=at_cap[2])["costCents"] == 1

    over_cap = _single_case(11, hourly_mills=100_000, max_total_cents=1)
    with pytest.raises(billing.SettlementError) as error:
        billing.verify_settlement(binding=over_cap[0], shutdown=over_cap[1], statement=over_cap[2])
    assert error.value.code == "total_limit_exceeded"


@pytest.mark.parametrize(
    ("target", "changes", "code"),
    [
        ("binding", {"ok": True}, "invalid_binding"),
        ("binding", {"hourlyMills": float("nan")}, "invalid_binding"),
        ("binding", {"hourlyMills": 1600.0}, "invalid_binding"),
        ("binding", {"maxTotalCents": True}, "invalid_binding"),
        ("binding", {"deadlineMs": START}, "invalid_binding"),
        ("binding", {"startedAtMs": billing.MAX_SAFE_INTEGER + 1}, "invalid_binding"),
        ("binding", {"specHash": SPEC.upper()}, "invalid_binding"),
        ("shutdown", {"status": "stopping"}, "not_shutdown"),
        ("shutdown", {"status": "success"}, "not_shutdown"),
        ("shutdown", {"status": "shutdown", "ok": True}, "invalid_shutdown"),
        ("shutdown", {"instanceUuid": "inst-00002-abcdefgh"}, "shutdown_mismatch"),
        ("shutdown", {"machineId": "machineb2"}, "shutdown_mismatch"),
        ("shutdown", {"stoppedAtMs": START}, "invalid_shutdown_window"),
        ("shutdown", {"observedAtMs": STOP - 1}, "invalid_shutdown_window"),
        ("shutdown", {"stoppedAtMs": DEADLINE + 1, "observedAtMs": DEADLINE + 2}, "deadline_exceeded"),
        ("shutdown", {"sourceSha256": "x" * 64}, "invalid_shutdown"),
        ("statement", {"status": "pending"}, "not_settled"),
        ("statement", {"status": "success"}, "not_settled"),
        ("statement", {"currency": "USD"}, "invalid_statement"),
        ("statement", {"amountUnit": "cent"}, "invalid_statement"),
        ("statement", {"schemaVersion": 2}, "invalid_statement"),
        ("statement", {"sourceSha256": "short"}, "invalid_statement"),
        ("statement", {"instanceUuid": "inst-00002-abcdefgh"}, "statement_mismatch"),
        ("statement", {"machineId": "machineb2"}, "statement_mismatch"),
        ("statement", {"periodStartMs": START + 1}, "statement_period_incomplete"),
        ("statement", {"periodEndMs": STOP - 1}, "statement_period_incomplete"),
        ("statement", {"items": []}, "invalid_statement"),
        ("statement", {"totalMills": 4745}, "invalid_statement"),
        ("statement", {"ok": True}, "invalid_statement"),
        ("statement", {"verified": True}, "invalid_statement"),
    ],
)
def test_verify_rejects_structural_identity_state_and_fake_success_inputs(target, changes, code):
    binding, shutdown, statement = _binding(), _shutdown(), _statement()
    if target == "binding":
        binding = _binding(**changes)
    elif target == "shutdown":
        shutdown = _shutdown(**changes)
    else:
        statement = _statement(**changes)

    with pytest.raises(billing.SettlementError) as error:
        billing.verify_settlement(binding=binding, shutdown=shutdown, statement=statement)
    assert error.value.code == code


def test_verify_rejects_missing_fixed_fields():
    binding, shutdown, statement = _binding(), _shutdown(), _statement()
    del binding["maxTotalCents"]
    with pytest.raises(billing.SettlementError) as error:
        billing.verify_settlement(binding=binding, shutdown=shutdown, statement=statement)
    assert error.value.code == "invalid_binding"


@pytest.mark.parametrize(
    ("items", "code"),
    [
        (
            [
                _item("settled-line-1", START, START + HOUR, 1500),
                _item("settled-line-1", START + HOUR, STOP, 3245),
            ],
            "duplicate_item",
        ),
        (
            [
                _item("settled-line-1", START, START + HOUR, 1500),
                _item("settled-line-2", START + HOUR - 1, STOP, 3245),
            ],
            "duplicate_charge",
        ),
        (
            [
                _item("settled-line-1", START, START + HOUR - 1, 1500),
                _item("settled-line-2", START + HOUR, STOP, 3245),
            ],
            "billing_gap",
        ),
        (
            [
                _item("settled-line-1", START + 1, START + HOUR, 1500),
                _item("settled-line-2", START + HOUR, STOP, 3245),
            ],
            "billing_gap",
        ),
        (
            [
                _item("settled-line-1", START, START + HOUR, 1500),
                _item("settled-line-2", START + HOUR, STOP - 1, 3245),
            ],
            "billing_gap",
        ),
        (
            [_item("only-line", START - 1, STOP, 4745)],
            "billing_outside_instance",
        ),
        (
            [_item("only-line", START, STOP + 1, 4745)],
            "billing_outside_instance",
        ),
        (
            [
                _item("settled-line-1", START, START + HOUR, 1500),
                _item("settled-line-2", START + HOUR, STOP, 3245, instance_uuid="inst-00002-abcdefgh"),
            ],
            "statement_mismatch",
        ),
        (
            [
                _item("settled-line-1", START, START + HOUR, 1500),
                _item("settled-line-2", START + HOUR, STOP, 3245, machine_id="machineb2"),
            ],
            "statement_mismatch",
        ),
        (
            [
                _item("settled-line-1", START, START + HOUR, 1500),
                _item("settled-line-2", START + HOUR, STOP, 3245, fee_type="storage"),
            ],
            "fee_not_allowed",
        ),
        (
            [
                _item("settled-line-1", START, START + HOUR, 1500),
                _item("settled-line-2", START + HOUR, STOP, 3245, fee_type="refund"),
            ],
            "fee_not_allowed",
        ),
    ],
)
def test_verify_rejects_duplicate_overlap_gap_wrong_instance_and_extra_fee_items(items, code):
    binding, shutdown, statement = _binding(), _shutdown(), _statement(items)
    with pytest.raises(billing.SettlementError) as error:
        billing.verify_settlement(binding=binding, shutdown=shutdown, statement=statement)
    assert error.value.code == code


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("amountMills", float("nan")),
        ("amountMills", float("inf")),
        ("amountMills", 1500.0),
        ("amountMills", True),
        ("amountMills", "1500"),
        ("amountMills", -1),
        ("amountMills", billing.MAX_SAFE_INTEGER + 1),
        ("billingStartMs", True),
        ("itemId", ""),
        ("extra", 1),
    ],
)
def test_verify_rejects_non_integer_precision_overflow_and_extra_item_fields(field, value):
    binding, shutdown, statement = _binding(), _shutdown(), _statement()
    statement["items"][0][field] = value

    with pytest.raises(billing.SettlementError) as error:
        billing.verify_settlement(binding=binding, shutdown=shutdown, statement=statement)
    assert error.value.code == "invalid_statement"


def test_verify_rejects_zero_length_item_interval():
    binding, shutdown, statement = _binding(), _shutdown(), _statement(
        [_item("only-line", START, START, 4745)]
    )
    with pytest.raises(billing.SettlementError) as error:
        billing.verify_settlement(binding=binding, shutdown=shutdown, statement=statement)
    assert error.value.code == "invalid_statement"


def _write(path: Path, value: Any, *, indent: int | None = 2) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=indent) + "\n", encoding="utf-8")


def _run_cli(tmp_path: Path, binding: dict[str, Any], shutdown: dict[str, Any], statement: dict[str, Any], capsys):
    binding_path = tmp_path / "binding.json"
    shutdown_path = tmp_path / "shutdown.json"
    statement_path = tmp_path / "statement.json"
    out_path = tmp_path / "receipt.json"
    _write(binding_path, binding, indent=None)
    _write(shutdown_path, shutdown, indent=None)
    _write(statement_path, statement, indent=None)
    code = billing.main(
        [
            "--binding",
            str(binding_path),
            "--shutdown",
            str(shutdown_path),
            "--statement",
            str(statement_path),
            "--out",
            str(out_path),
        ]
    )
    output = capsys.readouterr().out
    return code, output, out_path, (binding_path, shutdown_path, statement_path)


def test_cli_success_writes_new_receipt_with_digests_and_matching_stdout(tmp_path, capsys):
    binding, shutdown, statement = _binding(), _shutdown(), _statement()
    binding_path = tmp_path / "binding.json"
    shutdown_path = tmp_path / "shutdown.json"
    statement_path = tmp_path / "statement.json"
    out_path = tmp_path / "receipt.json"
    _write(binding_path, binding)
    _write(shutdown_path, shutdown)
    _write(statement_path, statement)
    before = [path.read_bytes() for path in (binding_path, shutdown_path, statement_path)]

    code = billing.main(
        [
            "--binding",
            str(binding_path),
            "--shutdown",
            str(shutdown_path),
            "--statement",
            str(statement_path),
            "--out",
            str(out_path),
        ]
    )

    stdout = capsys.readouterr().out
    assert code == 0
    receipt = json.loads(out_path.read_text(encoding="utf-8"))
    assert json.loads(stdout) == receipt
    assert receipt == billing.verify_settlement(binding=binding, shutdown=shutdown, statement=statement)
    assert receipt["costMills"] == 4745 and receipt["costCents"] == 475
    assert receipt["statementSha256"] == _canonical_sha256(statement)
    assert receipt["statementSha256"] != hashlib.sha256(statement_path.read_bytes()).hexdigest()
    assert receipt["shutdownSha256"] == _canonical_sha256(shutdown)
    assert [path.read_bytes() for path in (binding_path, shutdown_path, statement_path)] == before
    assert len(hashlib.sha256(out_path.read_bytes()).hexdigest()) == 64


def test_cli_refuses_to_overwrite_existing_output_or_input(tmp_path, capsys):
    binding, shutdown, statement = _binding(), _shutdown(), _statement()
    binding_path, shutdown_path, statement_path, out_path = (
        tmp_path / "binding.json",
        tmp_path / "shutdown.json",
        tmp_path / "statement.json",
        tmp_path / "receipt.json",
    )
    _write(binding_path, binding)
    _write(shutdown_path, shutdown)
    _write(statement_path, statement)
    out_path.write_bytes(b"sentinel")

    code = billing.main(
        [
            "--binding",
            str(binding_path),
            "--shutdown",
            str(shutdown_path),
            "--statement",
            str(statement_path),
            "--out",
            str(out_path),
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert code == 2 and payload == {"ok": False, "error": {"code": "output_exists"}}
    assert out_path.read_bytes() == b"sentinel"

    original = binding_path.read_bytes()
    code = billing.main(
        [
            "--binding",
            str(binding_path),
            "--shutdown",
            str(shutdown_path),
            "--statement",
            str(statement_path),
            "--out",
            str(binding_path),
        ]
    )
    assert code == 2 and json.loads(capsys.readouterr().out)["error"]["code"] == "output_exists"
    assert binding_path.read_bytes() == original


@pytest.mark.parametrize(
    ("target", "old", "new"),
    [
        ("statement", '"amountMills": 1500', '"amountMills": NaN'),
        ("statement", '"amountMills": 1500', '"amountMills": Infinity'),
        ("statement", '"amountMills": 1500', '"amountMills": 1500.0'),
        ("binding", '"hourlyMills": 1600', '"hourlyMills": 1.6e3'),
        ("binding", '"jobId": "job-a"', '"jobId": "job-a", "jobId": "job-b"'),
    ],
)
def test_cli_rejects_nonfinite_float_exponent_and_duplicate_json_keys_without_output(
    tmp_path, capsys, target, old, new
):
    binding, shutdown, statement = _binding(), _shutdown(), _statement()
    documents = {"binding": binding, "shutdown": shutdown, "statement": statement}
    paths = {name: tmp_path / f"{name}.json" for name in documents}
    for name, doc in documents.items():
        raw = json.dumps(doc, ensure_ascii=False)
        if name == target:
            raw = raw.replace(old, new, 1)
        paths[name].write_text(raw, encoding="utf-8")
    out_path = tmp_path / "receipt.json"

    code = billing.main(
        [
            "--binding",
            str(paths["binding"]),
            "--shutdown",
            str(paths["shutdown"]),
            "--statement",
            str(paths["statement"]),
            "--out",
            str(out_path),
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert code == 2 and payload == {"ok": False, "error": {"code": "json_invalid"}}
    assert not out_path.exists()


def test_cli_failed_verification_never_creates_receipt(tmp_path, capsys):
    binding, shutdown, statement = _binding(), _shutdown(), _statement(status="pending")
    code, output, out_path, _ = _run_cli(tmp_path, binding, shutdown, statement, capsys)

    assert code == 2
    assert json.loads(output) == {"ok": False, "error": {"code": "not_settled"}}
    assert not out_path.exists()


def test_cli_rejects_fake_success_fields_and_missing_file(tmp_path, capsys):
    binding, shutdown, statement = _binding(), _shutdown(), _statement()
    statement["ok"] = True
    statement["verified"] = True
    code, output, out_path, _ = _run_cli(tmp_path, binding, shutdown, statement, capsys)
    assert code == 2 and json.loads(output)["error"]["code"] == "invalid_statement"
    assert not out_path.exists()

    code = billing.main(
        [
            "--binding",
            str(tmp_path / "missing.json"),
            "--shutdown",
            str(tmp_path / "shutdown.json"),
            "--statement",
            str(tmp_path / "statement.json"),
            "--out",
            str(tmp_path / "new-receipt.json"),
        ]
    )
    assert code == 2 and json.loads(capsys.readouterr().out)["error"]["code"] == "file_unreadable"
    assert not (tmp_path / "new-receipt.json").exists()


def test_cli_invalid_arguments_are_sanitized_json_failure(capsys):
    code = billing.main([])
    payload = json.loads(capsys.readouterr().out)
    assert code == 2 and payload == {"ok": False, "error": {"code": "cli_invalid"}}
