"""Pilot results are never promoted. The existing full replay stays authoritative."""

from threading import Barrier

import pytest

from core.research.autonomy import novelty, variants
from core.research.kaggle import santa_authored as lab
from core.research.kaggle import santa_variants as trials
from core.web.services.team_workflow.kaggle import santa_lab
from tests.test_santa_authored import CASE, ISOLATED, PATCH, synthetic


def test_unique_children_screening_and_stop():
    barrier = Barrier(2, timeout=5)

    def measure(plan):
        barrier.wait()
        return plan["width"]

    controls = {"a": {"width": 1}, "b": {"width": 2}}
    result = variants.batch(
        controls,
        lambda plan: [("width", 2), ("width", 3)],
        screen=lambda plan: (False, 9999),
        evaluate=measure,
        stopped=lambda: False,
    )
    assert list(result) == [("a", ""), ("b", ""), ("a", "width")]
    assert result["a", "width"][1:] == (9999, None)
    with pytest.raises(InterruptedError):
        variants.batch(
            controls,
            lambda plan: [],
            screen=None,
            evaluate=measure,
            stopped=lambda: True,
        )
    assert variants.diagnose({"a": 4, "b": 0}) == "b"
    assert variants.diagnose({"a": None, "b": 0}) == "unknown"
    assert variants.diagnose({"a": 1}) is None


SOURCE = f"""def solve(layout, seed):
 c=layout['counts']
 if 14 not in layout['targets']:
  return []
 c[0]+=1
 if layout["reuse"] and layout["arm"]=="B":
  return []
 c[1]+=1
 c[2]+=1
 return {[PATCH]}
"""


@pytest.mark.serial
@ISOLATED
def test_child_promoted_only_by_full_replay():
    puzzles, current = synthetic(matching=True)
    source = lab.canonical(SOURCE)[0]
    proof = santa_lab._probe(source, CASE, puzzles, current, lambda: False, True)
    assert proof["before"] > proof["after"] and proof["constructed"]
    rows = sorted(lab.inputs(puzzles, current))
    assert trials.opportunity(rows)["twoInternal"] == 1
    stored = {}
    plans = {k: {**lab.CONTROL, "arm": k} for k in "AB"}
    candidates, _, reports = trials.evaluate(
        puzzles,
        rows,
        source,
        plans,
        "B",
        lambda: False,
        novelty.Evaluations(),
        stored.__setitem__,
    )
    assert list(candidates) == ["B"]
    assert reports["B"]["accepted"] == 1
    assert candidates["B"] == stored["B-child"] != stored["B-control"]
    base, child = reports["B"]["variants"]
    assert base["stage"] == "未构造共享值" and child["screen"]["verified"] == 1
    assert child["score"] == 2001
    assert "全量 2001 步" in santa_lab.summary(reports["B"])
    assert len(reports["B"]["execution"]["jobs"]) == 3
    assert trials.evaluate(
        puzzles, rows, source, plans, "none", lambda: False, None, None
    ) == ({}, {}, {})


@pytest.mark.serial
@ISOLATED
def test_counter_claim_alone_cannot_qualify():
    puzzles, current = synthetic()
    rows = lab.inputs(puzzles, current)
    source = SOURCE.replace("14 not in layout['targets']", "seed<1").replace(
        f"return {[PATCH]}", "return []"
    )
    _, _, reports = trials.evaluate(
        puzzles,
        rows,
        source,
        {"A": lab.CONTROL},
        "A",
        lambda: False,
        None,
        lambda *_: None,
    )
    base, child = reports["A"]["variants"]
    assert "score" not in child and child["screen"]["predictedRows"] == 64
    assert base["stage"] == "未输出补丁" and base["score"] == 2000
