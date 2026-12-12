"""Micro-Dawn contract tests. No model calls, no training and no shared mailbox."""
import json

import pytest

from core.research.mentor_ledger import MentorLedger
from core.research.mentor_library import index_cards, recall, sha
from core.research.mentor_micro import compile_spec, result_view, verify_result
from core.research.workflow.contracts import sha256_hex


def plan():
    return {"architecture": "16:tanh,8:gelu:skip", "task": "equal", "ticks": 4, "rate": 0.01, "updates": 80}


@pytest.mark.parametrize("value", ["", "128:relu", "8:tanh:skip", "open('a')", "8:tanh," * 5 + "8:relu"])
def test_graph_is_not_arbitrary_code(value):
    with pytest.raises(ValueError):
        compile_spec(dict(plan(), architecture=value))


def test_sources_reopen_without_duplicates_and_reject_corruption(tmp_path):
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    card = evidence / "E-001.md"
    card.write_text("# E-001 Test\nhttps://example.org/test\n- 原文支持：a\n- 适用边界：b", "utf8")
    first = index_cards(tmp_path, tmp_path)
    assert index_cards(tmp_path, tmp_path) == first
    path, = (tmp_path / "library").glob("*.json")
    kb = json.loads(path.read_bytes())
    assert len(kb["entries"]) == 1
    kb["entries"][0]["summary"] = "modified"
    path.write_text(json.dumps(kb), "utf8")
    with pytest.raises(ValueError, match="mismatch"):
        index_cards(tmp_path, tmp_path)


def test_new_unfinished_run_does_not_contaminate_memory(tmp_path):
    root = tmp_path / "state"
    root.mkdir()
    ledger = MentorLedger(root, "new")
    try:
        assert recall(tmp_path)["notes"] == []
    finally:
        ledger.close()


def test_gate_and_checkpoint_tampering(tmp_path):
    def scores(dev, blind, immediate):
        return {"scores": {k: {"correct": v} for k, v in zip(
            ("dev", "blind", "immediate"), (dev, blind, immediate), strict=True)}}

    folder = tmp_path / "studies" / "micro-test"
    folder.mkdir(parents=True)
    checkpoint = folder / "candidate.json"
    checkpoint.write_text("{}", "utf8")
    data = {"linear": scores(16, 32, 32), "candidate": dict(scores(17, 36, 32), initial="a", final="b"),
            "checkpoint": sha(checkpoint), "bodyUnchanged": True, "reloadExact": True,
            "spec": compile_spec(plan())}
    report = folder / "result.json"
    report.write_text(json.dumps(data), "utf8")
    binding = {"plan": sha256_hex(plan()), "report": sha(report), "checkpoint": sha(checkpoint),
               "source": "code", "run": "micro-test"}
    manifest = folder / "binding.json"
    manifest.write_text(json.dumps(binding), "utf8")
    value = dict(result_view(data), source="code", evidence=sha256_hex(binding))
    assert value["gate"] == "screen_pass"
    assert verify_result(tmp_path, "micro-test", plan(), value) == data
    assert result_view(dict(data, candidate=scores(20, 40, 31)))["gate"] == "negative"
    manifest.write_text("{}", "utf8")
    with pytest.raises(ValueError, match="stale"):
        verify_result(tmp_path, "micro-test", plan(), value)
    manifest.write_text(json.dumps(binding), "utf8")
    checkpoint.write_text("changed", "utf8")
    with pytest.raises(ValueError, match="stale"):
        verify_result(tmp_path, "micro-test", plan(), value)
