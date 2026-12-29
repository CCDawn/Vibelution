import hashlib
import json

import pytest

from core.research.autonomy.history import replay


def test_competition_unknown_is_never_official():
    report = {
        "source": "official",
        "csvSha256": "f" * 64,
        "puzzles": "a" * 64,
        "rows": 100,
        "score": 250,
        "session": "private",
    }
    raw = json.dumps(report).encode()
    snapshot = replay(raw)
    assert snapshot.scope == "unknown" and snapshot.readOnly
    assert snapshot.metrics[0].baseline is None and snapshot.metrics[0].value == 250
    assert "private" not in snapshot.model_dump_json()
    assert snapshot.digest == hashlib.sha256(raw).hexdigest()
    report.update(source="synthetic-test", baseline=300)
    assert replay(json.dumps(report).encode()).scope == "synthetic"


def test_dawn_audit_must_match_and_null_is_not_zero():
    card = {"eval": {"links": 5, "n": 6}}
    report = {
        "resultSha256": "b" * 64,
        "measurement": [card],
        "review": {"result": "b" * 64},
        "audit": {"result": "b" * 64, "measurement": {"cards": [card]}},
    }
    result = replay(json.dumps(report).encode())
    assert result.samples == 6 and [m.value for m in result.metrics] == [5, None]
    report["measurement"] = [{"eval": {"links": 6, "n": 6}}]
    with pytest.raises(ValueError):
        replay(json.dumps(report).encode())


@pytest.mark.parametrize(
    "raw", [b"{}", b'{"a":1,"a":2}', b"[]", b'{"source":"private"}', b"x" * 4194305]
)
def test_invalid_history(raw):
    with pytest.raises(ValueError, match="report too large|报告格式"):
        replay(raw)


@pytest.mark.parametrize(
    "field,value",
    [("puzzles", "garbage"), ("csvSha256", None), ("rows", True), ("score", 2**55)],
)
def test_invalid_measurements_are_not_projected(field, value):
    report = {
        "puzzles": "a" * 64,
        "csvSha256": "b" * 64,
        "score": 30,
        "source": "synthetic-test",
        "rows": 3,
    }
    report[field] = value
    with pytest.raises(ValueError):
        replay(json.dumps(report).encode())
