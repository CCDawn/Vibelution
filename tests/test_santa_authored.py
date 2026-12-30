"""Only synthetic inputs. The designated Linux tests exercise the real I3 sandbox."""

import csv
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.research.kaggle import santa, santa_protocol
from core.research.kaggle import santa_authored as lab
from core.web.services.team_workflow.kaggle import (
    santa_director,
    santa_driver,
    santa_native,
    santa_recall,
    santa_research,
)

CASE = json.dumps(
    {
        "start": [2, 3, 5],
        "targets": [14, 21],
        "steps": [
            [10, "*", 2, 5],
            [4, "+", 2, 2],
            [14, "+", 10, 4],
            [25, "*", 5, 5],
            [21, "-", 25, 4],
        ],
    }
)
PATCH = [[7, "+", 2, 5], [14, "*", 7, 2], [21, "*", 7, 3]]
CODE = f"def solve(layout,seed):\n return {[PATCH]}"
ISOLATED = pytest.mark.skipif(
    not (
        Path("/usr/bin/bwrap").exists()
        and os.getenv("XDG_RUNTIME_DIR")
        and Path("/usr/bin/python3").resolve().name == "python3.12"
    ),
    reason="requires I3 Linux runner",
)


def answer(source=CODE):
    return {
        "source": source,
        "family": "authored",
        "mechanism": "共享分支",
        "subject": "旧图父节点",
        "transform": "共享乘积",
        "difference": "省去中间乘法",
        "nearest": "first",
        "note": "联合改写",
        "example": CASE,
        "falsifier": "净省为零",
        "method": "升序",
        "engineer": "降序",
    }


def test_static_and_dependency_guards():
    row = lab.fixture(CASE)
    with pytest.raises(ValueError):
        lab.canonical("def solve(layout,seed):\n return open('x')")
    assert lab.canonical(CODE)[1] == lab.canonical(CODE.replace("7", "9"))[1]
    with pytest.raises(ValueError):
        lab.fixture(CASE.replace("14, 21", "14, 22"))
    with pytest.raises(ValueError):
        lab._patch(row[1], [[True, "/", 2, 2]])
    with pytest.raises(ValueError):
        lab._patch(row[1], [[1, "/", 3, 2]])
    report = dict.fromkeys(
        (
            "patches",
            "invalid",
            "unshared",
            "noGain",
            "unallocated",
            "verified",
            "accepted",
        ),
        0,
    )
    # Correct individual arithmetic with a circular dependency.
    cycle = [[7, "/", 14, 2], [14, "*", 7, 2]]
    best, n = lab._candidate(row, [cycle, PATCH[:2], PATCH], report)
    assert (
        report["invalid"] == 1 and report["unshared"] == 1 and report["verified"] == 1
    )
    assert santa._replay("synthetic", row[1], best) == n == 3


@ISOLATED
def test_isolated_exception_timeout_and_stop():
    row = lab.fixture(CASE)
    for line, kind in [
        ("return 1//0", "ZeroDivisionError"),
        ("while True: pass", "TimeoutError"),
    ]:
        values, report, execution = lab.experiment(
            [row],
            "def solve(layout,seed):\n " + line,
            lab.CONTROL,
            lambda: False,
            probe=True,
        )
        assert (
            report["errors"] == 1
            and report["firstError"].startswith(kind)
            and values[0][1] == 5
        )
        assert execution["invocation"]
    with pytest.raises(InterruptedError):
        lab.experiment([row], CODE, lab.CONTROL, lambda: True)


def synthetic(matching=False):
    x, y = io.StringIO(), io.StringIO()
    a, b = csv.writer(x), csv.writer(y)
    a.writerow(santa._PUZZLE_HEADER)
    b.writerow(santa._PROGRAM_HEADER)
    for key in reversed(santa._SCORED_IDS):
        if matching and key == santa._SCORED_IDS[0]:
            a.writerow([key, "[2,3,5]", "[14,21]", 200, 48])
            b.writerow([key, lab.fixture(CASE)[3]])
        else:
            a.writerow([key, "[2,3]", "[5,6]", 100, 48])
            b.writerow([key, json.dumps([["+", 0, 1, 2], ["*", 0, 1, 3]])])
    return x.getvalue().encode(), y.getvalue().encode()


@ISOLATED
def test_out_of_order_rows_and_true_sharing():
    puzzles, programs = synthetic(True)
    proof = {}
    raw, _ = lab.run(puzzles, programs, CODE, lab.CONTROL, lambda: False, proof)
    assert proof["accepted"] == 1
    assert santa.evaluate(puzzles, raw).score == 2001


@ISOLATED
def test_debug_then_pivot_and_private_receipts(tmp_path, monkeypatch):
    puzzles, programs = synthetic()
    settings = {
        "model": "gpt-6.3-astra",
        "effort": "xhigh",
        "goalBelow": 1,
        "netSearch": True,
        "authoring": True,
        "brief": "",
    }
    run = SimpleNamespace(
        home=tmp_path,
        folder=tmp_path / "trial",
        view=santa_research.Status(source="dataset", roundLimit=2),
        record={"director": settings, "calls": [], "history": []},
        scope=SimpleNamespace(teamId="test"),
        bindings={},
        check=lambda: None,
        save=lambda: None,
        stopped=lambda: False,
    )
    run.folder.mkdir()
    design = []

    def lead(args, prompt, schema, stopped):
        context = json.loads(prompt.splitlines()[-1])
        assert "xhigh" in str(args)
        if "source" in schema["properties"]:
            design.append(context)
            if len(design) == 1:
                reply = answer("def solve(layout,seed):\n return 1//0")
            elif len(design) == 2:
                assert "ZeroDivisionError" in str(context["debug"])
                reply = answer()
            else:
                assert context["lessons"][-1]["saved"] == 0
                assert context["lessons"][0]["stage"] == "probe"
                assert context["lessons"][0]["outcome"].startswith("ZeroDivisionError")
                reply = dict(
                    answer(
                        CODE.replace("return", "if seed>0: return") + "\n return []"
                    ),
                    mechanism="新路径",
                    transform="提取公因式",
                    nearest=context["lessons"][-1]["id"],
                )
        else:
            assert context["results"]["program"]["A"]["accepted"] == 0
            reply = {
                "choice": "continue" if context.get("nextDirections") else "stop",
                "note": "换路线",
                "falsifier": "缩短",
                "evidence": context["facts"],
            }
        return json.dumps(reply), {"usageKnown": True}

    def member(role, context, **kwargs):
        msg = santa_protocol.prompt(role, context)
        assert "def solve" not in msg
        item = {"critic": {"challenge": "A"}, "reviewer": {"verdict": "both"}}.get(
            role,
            {
                "strategy": "authored",
                "order": "asc",
                "radices": [2],
                "reuse": role == "method",
            },
        )
        return santa_protocol.parse(role, json.dumps(dict(item, note="测"))), {}, ""

    monkeypatch.setattr(santa_director, "_call", lead)
    monkeypatch.setattr(santa_native, "ask", member)
    santa_driver.execute(run, puzzles, programs)
    assert len(design) == 3 and len(run.record["executions"]) == 4
    assert (
        run.view.calls == 13
        and run.view.best == 2000
        and not run.view.submissionEligible
    )
    assert [r.choice for r in run.view.rounds] == ["continue", "stop"]
    assert "def solve" not in run.view.model_dump_json()
    assert len(santa_recall.brief(run)) == 4
    assert (run.folder / "algorithm-2.txt").is_file()


def test_graph_memo_ignores_dead_and_symmetric_edges_not_problem_or_minus():
    from collections import Counter

    from core.research.autonomy import novelty

    row = lab.fixture(CASE)
    memo = novelty.Evaluations()
    stats = Counter()
    original = lab._candidate(row, [PATCH], stats, memo)
    other = [[14, "*", 2, 7], [7, "+", 5, 2], [21, "*", 3, 7], [9, "+", 7, 2]]
    assert lab._candidate(row, [other], stats, memo) == original
    assert stats["duplicates"] == 1 and stats["accepted"] == 2
    assert lab._candidate(("other", *row[1:]), [other], stats, memo)[1] == 3
    assert stats["duplicates"] == 1
    assert lab._identity({1: ("-", 4, 3)}) != lab._identity({1: ("-", 3, 4)})


def test_predicate_reordering_in_comparison_only():
    left = (
        "def solve(layout,seed):\n if seed>1 and seed in layout: return []\n return []"
    )
    right = left.replace("seed>1 and seed in layout", "seed in layout and seed>1")
    assert lab.canonical(left)[1] != lab.canonical(right)[1]
    assert (
        lab.canonical(left, predicates=True)[1]
        == lab.canonical(right, predicates=True)[1]
    )


def test_probe_failure_scoped_to_same_owner_data_and_no_score(tmp_path):
    from core.infrastructure.canonical_json import sha256_hex
    from core.research.kaggle import study_store
    from core.research.kaggle.channels import digest

    prior = tmp_path / ("a" * 32)
    prior.mkdir()
    identity = {
        "scope": {"team": "test"},
        "owner": "one",
        "snapshotId": "match",
        "sourceId": "data",
        "evaluator": "v1",
    }
    dec = answer()
    old = {
        **identity,
        "view": {"runId": prior.name, "source": "dataset", "status": "failed"},
        "artifacts": {"puzzles.csv": digest(b"abc")},
        "calls": [
            {
                "role": "lead",
                "status": "done",
                "callNo": 1,
                "decision": dec,
                "receipt": {"replyHash": sha256_hex(dec)},
            }
        ],
        "probes": [{"call": 1, "failure": "invalid sample"}],
    }
    study_store.write(prior / "run.json", old)
    run = SimpleNamespace(record=identity, view=SimpleNamespace(source="dataset"))
    rows = []
    assert santa_recall._prior(run, prior, b"abc", rows) is None
    assert (
        rows[0]["stage"] == "probe"
        and "saved" not in rows[0]
        and "source" not in rows[0]
    )
    for bad in (
        {"owner": "two"},
        {"snapshotId": "changed"},
        {"publicReference": {"steps": 1}},
    ):
        run.record = {**identity, **bad}
        assert santa_recall._prior(run, prior, b"abc", rows) is None
    assert len(rows) == 1


def test_no_gain_remembers_equal_and_longer_without_inferring_old_outcomes():
    from collections import Counter

    from core.infrastructure.canonical_json import sha256_hex
    from core.web.services.team_workflow.kaggle import santa_lab

    row = lab.fixture(CASE)
    tied = [
        [7, "+", 2, 5],
        [9, "+", 7, 2],
        [14, "+", 9, 5],
        [16, "+", 9, 7],
        [21, "+", 16, 5],
    ]
    longer = [*tied[:-1], [18, "+", 16, 2], [21, "+", 18, 3]]
    stats = Counter()
    assert lab._candidate(row, [tied, longer], stats)[1] == 5
    assert stats["noGain"] == 2 and stats["equalLength"] == stats["longer"] == 1
    program = {"A": stats}
    dec = answer()
    record = {
        "calls": [
            {
                "callNo": 1,
                "role": "lead",
                "status": "done",
                "decision": dec,
                "receipt": {"replyHash": sha256_hex(dec)},
            }
        ],
        "probes": [{"call": 1}],
        "history": [{"design": {"call": 1}, "program": program, "stepsSaved": 0}],
    }
    counts = santa_lab.memory(record)[0]["outcome"]
    assert counts["longer"] == counts["equalLength"] == 1
    program["A"] = {"noGain": 2}
    legacy = santa_lab.memory(record)[0]["outcome"]
    assert (
        legacy["noGain"] == 2 and "equalLength" not in legacy and "longer" not in legacy
    )
