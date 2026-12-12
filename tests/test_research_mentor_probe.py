import copy
import json

import pytest

from core.research.mentor_probe import probe


def test_probe_is_reproducible_with_equal_linear_budget_and_independent_splits():
    result = probe(architecture="linear", rate=0.08)
    assert probe(architecture="linear", rate=0.08) == result
    json.dumps(result, allow_nan=False)
    config = result["config"]
    assert len({config["training_seed"], config["development_seed"], config["blind_seed"]}) == 3
    assert result["metrics"] != result["development_metrics"]
    for scores in (result["metrics"], result["development_metrics"]):
        assert len(json.dumps(scores).encode()) < 850
        assert scores["candidate_correct"] == scores["baseline_correct"]
        assert scores["candidate_correct"] == scores["old_correct"] + scores["candidate_new_correct"]
        assert scores["total"] == scores["old_total"] + scores["new_total"]
        assert scores["candidate_correct"] <= scores["total"]


@pytest.mark.parametrize("architecture", ["linear", "gated", "residual"])
def test_probe_resumes_from_each_checkpoint_without_mutating_it(architecture):
    parent = probe(architecture=architecture, rate=0.08)
    checkpoint = json.loads(json.dumps(parent["checkpoint"]))
    saved = copy.deepcopy(checkpoint)
    for next_architecture in ("linear", "gated", "residual"):
        result = probe(architecture=next_architecture, rate=0.02, parent=checkpoint)
        assert result["checkpoint"]["architecture"] == next_architecture
        assert result["checkpoint"]["weights"] != checkpoint["weights"]
        assert result["metrics"]["parent_correct"] == parent["metrics"]["candidate_correct"]
        assert result["metrics"]["parent_old_correct"] == parent["metrics"]["old_correct"]
    assert checkpoint == saved


@pytest.mark.parametrize("rate", [float("nan"), float("inf"), True, 0.1])
def test_probe_rejects_unsupported_learning_rates(rate):
    with pytest.raises(ValueError, match="learning rate"):
        probe(architecture="linear", rate=rate)


@pytest.mark.parametrize("corrupt", [0.125, float("nan"), float("inf")])
def test_probe_rejects_corrupt_checkpoint(corrupt):
    checkpoint = probe(architecture="gated", rate=0.08)["checkpoint"]
    checkpoint["weights"][0] = corrupt
    with pytest.raises(ValueError, match="checkpoint"):
        probe(architecture="residual", rate=0.08, parent=checkpoint)
