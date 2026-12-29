import lzma
import zlib

import pytest

from core.research.autonomy import benchmarks, compression, retrieval
from core.research.autonomy.contracts import Observation


def test_retrieval_measures_reciprocal_rank_and_promotes_only_locally():
    names = benchmarks.candidates("retrieval")
    trials = [benchmarks.evaluate("retrieval", name) for name in names]
    assert 3 <= len(set(names)) == len(names) <= 6
    bm25 = next(trial for trial in trials if trial.candidate == "bm25")
    evidence = bm25.evidence
    metric = evidence.metrics[0]
    assert (evidence.scope, evidence.samples, evidence.readOnly) == ("offline", 6, True)
    assert (metric.name, metric.direction) == ("MRR@5", "maximize")
    assert metric.baseline == pytest.approx(4 / 6)
    assert metric.value == pytest.approx(5.5 / 6)
    assert len({trial.evidence.digest for trial in trials}) == len(names)

    decision, reason = benchmarks.review("retrieval", trials)
    assert decision == "promote"
    assert all(
        word in reason
        for word in ("bm25", evidence.digest, "小样例", "仅晋级为本地候选")
    )
    assert benchmarks.review("retrieval", list(reversed(trials))) == (decision, reason)


def test_compression_measures_complete_stream_sizes_and_keeps_baseline_on_loss():
    names = benchmarks.candidates("compression")
    trials = [benchmarks.evaluate("compression", name) for name in names]
    assert 3 <= len(set(names)) == len(names) <= 6
    xz = next(trial for trial in trials if trial.candidate == "xz-6")
    originals = [text.encode("utf-8") for text in compression.protocol()["documents"]]
    metric = xz.evidence.metrics[0]
    assert (metric.name, metric.direction, metric.unit) == (
        "compressed_bytes",
        "minimize",
        "bytes",
    )
    assert xz.evidence.samples == len(originals)
    assert metric.baseline == sum(len(zlib.compress(source, 6)) for source in originals)
    assert metric.value == sum(
        len(lzma.compress(source, preset=6)) for source in originals
    )
    assert metric.value < metric.baseline

    decision, reason = benchmarks.review("compression", trials)
    assert decision == "promote"
    best = min(trials, key=lambda trial: trial.evidence.metrics[0].value)
    assert best.candidate in reason and best.evidence.digest in reason
    worse = benchmarks.evaluate("compression", "zlib-1")
    decision, reason = benchmarks.review("compression", [worse])
    assert decision == "retain"
    assert "zlib-1" in reason and worse.evidence.digest in reason


@pytest.mark.parametrize(
    "field, value", [("value", 1.0), ("baseline", 0.0), ("direction", "minimize")]
)
def test_review_rejects_modified_metrics_with_an_unchanged_digest(field, value):
    original = benchmarks.evaluate("retrieval", "bm25")
    payload = original.model_dump(mode="json")
    payload["evidence"]["metrics"][0][field] = value
    changed = Observation.model_validate(payload)
    assert benchmarks.review("retrieval", [changed])[0] == "reject"


def test_review_reexecutes_baseline_and_candidate_and_detects_protocol_drift(
    monkeypatch,
):
    original = benchmarks.evaluate("retrieval", "bm25")
    measure = retrieval.measure
    calls = []

    def record(method):
        calls.append(method)
        return measure(method)

    monkeypatch.setattr(retrieval, "measure", record)
    assert benchmarks.review("retrieval", [original])[0] == "promote"
    assert calls == [retrieval.BASELINE, "bm25"]

    monkeypatch.setattr(
        retrieval, "_DOCUMENTS", retrieval._DOCUMENTS + ("unrelated document",)
    )
    changed = benchmarks.evaluate("retrieval", "bm25")
    assert changed.evidence.metrics == original.evidence.metrics
    assert changed.evidence.digest != original.evidence.digest
    assert benchmarks.review("retrieval", [original])[0] == "reject"


def test_review_rejects_invalid_receipts_and_unknown_domains():
    original = benchmarks.evaluate("retrieval", "bm25")
    invalid_digest = original.evidence.model_copy(update={"digest": "0" * 64})
    invalid_candidate = original.model_copy(update={"candidate": "unregistered"})
    for trials in (
        [],
        [original, original],
        [invalid_candidate],
        [original.model_copy(update={"evidence": invalid_digest})],
    ):
        assert benchmarks.review("retrieval", trials)[0] == "reject"
    assert benchmarks.review("compression", [original])[0] == "reject"
    assert benchmarks.review("unknown", [original])[0] == "reject"
    with pytest.raises(ValueError, match="领域"):
        benchmarks.candidates("unknown")
    with pytest.raises(ValueError, match="候选"):
        benchmarks.evaluate("retrieval", "unregistered")


@pytest.mark.parametrize("corrupt_operation", ["compress", "decompress"])
def test_compression_fails_closed_when_round_trip_changes_bytes(
    monkeypatch, corrupt_operation
):
    original = benchmarks.evaluate("compression", "zlib-9")
    monkeypatch.setattr(compression.zlib, corrupt_operation, lambda *_args: b"corrupt")
    with pytest.raises(ValueError, match="压缩"):
        benchmarks.evaluate("compression", "zlib-9")
    decision, reason = benchmarks.review("compression", [original])
    assert decision == "reject"
    assert "复测失败" in reason
