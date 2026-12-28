from __future__ import annotations

import hashlib
import json
import os
from copy import deepcopy

import pytest

from core.research.kaggle import evolution_memory as memory

SCOPE = {
    "teamId": "kaggle-team",
    "researchProjectId": "squares",
    "campaignId": "offline",
    "authorizedBy": "operator",
    "snapshotId": "snapshot",
    "scoringKey": "squares-v1",
    "baseline": {"score": 17.5, "csvSha256": "baseline", "jobId": None},
}


def _program(label, targets, *, source=None):
    source = source or f"def solve(layout, seed):\n    return {{}}  # {label}\n"
    return {
        "source": source,
        "sha256": hashlib.sha256(source.encode()).hexdigest(),
        "targets": targets,
    }


def _trial(outcome, *, delta=0, changed=()):
    return {
        "status": "failed" if outcome == "failed" else "verified",
        "outcome": outcome,
        "score": 17.5 + delta if outcome != "failed" else None,
        "delta": delta if outcome != "failed" else None,
        "diagnostic": "复算失败" if outcome == "failed" else "已复算",
        "changed": list(changed),
    }


def _i3(number, choice, result, *, target=11, label="anneal"):
    row = {
        "round": number,
        "answers": {
            "lead": {"choice": choice},
            "method": {"route": label + "-a"},
            "engineer": {"route": label + "-b"},
        },
        "programs": {
            "method": _program(f"{label}-{number}-a", [target]),
            "engineer": _program(f"{label}-{number}-b", [target]),
        },
        "fixed": _trial("flat"),
    }
    if result is not None:
        row["adaptive"] = {k: v for k, v in result.items() if k != "status"}
    return row


def _i4(number, a, b, targets=(10, 13), *, active=False):
    row = _i3(number, "B", _trial("gain", delta=-9), label=f"geometry-{number}")
    for role, puzzle in zip(("method", "engineer"), targets, strict=True):
        row["programs"][role]["targets"] = [puzzle]
    row["strategy"] = {"method": "unused", "engineer": "unused"}
    row["candidates"] = {"A": a, "B": b}
    if active:
        row.pop("fixed")
    return row


def _batch(name, *rows, **changes):
    return {
        **deepcopy(SCOPE),
        "runId": name,
        "status": "completed",
        "council": {"mode": "code", "rounds": list(rows)},
        **changes,
    }


def _archive(tmp_path, batch, *, stamp=1):
    folder = tmp_path / "archive"
    folder.mkdir(exist_ok=True)
    path = folder / (batch["runId"] + ".json")
    path.write_text(json.dumps(batch), encoding="utf-8")
    os.utime(path, (stamp, stamp))


def test_library_reads_original_i3_and_i4_observations(tmp_path):
    i3 = _i3(1, "B", _trial("flat"))
    stopped = _i3(2, "A", None)
    past = _batch("i3", i3, stopped)
    _archive(tmp_path, past)
    measured = _i4(1, _trial("gain", delta=-0.25), _trial("loss", delta=0.1))
    measured["programs"]["method"]["parent"] = i3["programs"]["engineer"]["sha256"]
    rejected = _i4(2, {"status": "rejected", "score": 0}, _trial("failed"))
    pending = _i4(
        3, {"status": "running", "score": 0}, {"status": "queued"}, active=True
    )
    previous = _batch("i4", measured, rejected, pending)
    _archive(tmp_path, previous, stamp=2)

    items = memory.library(_batch("new"), previous, tmp_path)
    indexed = {(item["runId"], item["round"], item["choice"]): item for item in items}
    assert len(items) == len(indexed) == 5
    assert set(indexed) == {
        ("i3", 1, "B"),
        ("i4", 1, "A"),
        ("i4", 1, "B"),
        ("i4", 2, "A"),
        ("i4", 2, "B"),
    }
    assert indexed["i3", 1, "B"]["score"] == 17.5
    assert indexed["i4", 1, "B"]["outcome"] == "loss"
    assert indexed["i4", 1, "A"]["score"] == 17.25
    assert indexed["i4", 1, "A"]["parent"] == i3["programs"]["engineer"]["sha256"]
    for choice, outcome in (("A", "rejected"), ("B", "failed")):
        item = indexed["i4", 2, choice]
        assert item["outcome"] == outcome
        assert item["score"] is item["delta"] is None


@pytest.mark.parametrize("key", SCOPE)
def test_library_requires_matching_scope(tmp_path, key):
    past = _batch("different", _i3(1, "A", _trial("gain", delta=-0.2)))
    past[key] = {"score": 18.0} if key == "baseline" else "other-" + past[key]
    _archive(tmp_path, past)
    assert memory.library(_batch("new"), past, tmp_path) == []


def test_library_skips_bad_records_and_keeps_strong_gains_and_recent_failures(tmp_path):
    for index in range(19):
        outcome = "gain" if index == 1 else "flat"
        row = _i3(
            1, "B", _trial(outcome, delta=-0.1 if index == 1 else 0), label=str(index)
        )
        _archive(tmp_path, _batch(f"history-{index}", row), stamp=index + 1)
    failed = _i3(1, "A", _trial("failed"))
    bad_hash = _i3(2, "B", _trial("gain", delta=-4))
    bad_hash["programs"]["engineer"]["source"] += "tampered"
    invalid_score = _i3(3, "A", _trial("gain", delta=-4))
    invalid_score["adaptive"]["score"] = float("nan")
    huge = _i3(4, "A", _trial("gain", delta=-4))
    huge["programs"]["method"].update(_program("large", [13], source="#" * 10_001))
    latest = _batch("latest", failed, bad_hash, invalid_score, huge)
    (tmp_path / "archive" / "invalid.json").write_text("{", encoding="utf-8")
    (tmp_path / "archive" / "huge.json").write_bytes(b" " * (2 * 1024 * 1024 + 1))

    items = memory.library(_batch("new"), latest, tmp_path)
    assert len(items) == 12
    assert items[0]["runId"] == "latest" and items[0]["outcome"] == "failed"
    assert any(
        item["runId"] == "history-1" and item["outcome"] == "gain" for item in items
    )
    assert all(item["round"] == 1 for item in items)


def test_strategy_deprioritizes_only_observed_stagnation_and_distinguishes_mixed(
    tmp_path,
):
    profile = {"missingThrough36": [1, 4, 9, 11, 12, 13, 16]}
    stagnation = _i3(2, "B", _trial("flat"), target=11)
    gain = _i3(
        1, "B", _trial("gain", delta=-0.25, changed=[11]), target=11, label="contact"
    )
    current = _batch("i4")
    history = memory.library(current, _batch("i3", stagnation), tmp_path)
    drifts = memory.strategy(history, [], profile)
    assert all("n=11" not in direction for direction in drifts.values())
    assert "本轮换题" in drifts["engineer"]
    for direction in drifts.values():
        assert all(f"n={n}，" not in direction for n in (1, 4, 9, 16))

    mixed = memory.library(current, _batch("i3", gain, stagnation), tmp_path)
    strategy = memory.strategy(mixed, [], profile)
    assert "n=11，" in strategy["method"]
    assert "改善与停滞并存" in strategy["method"]
    assert "n=11，" not in strategy["engineer"]
    assert "n=11，" in memory.strategy([], [], {"missingThrough36": [11]})["method"]


def test_strategy_uses_changed_puzzles_and_switches_engineer_after_no_gain():
    old = _i4(
        1, _trial("gain", delta=-0.15, changed=[16, 21]), _trial("flat"), (16, 13)
    )
    profile = {
        "missingThrough36": [1, 4, 9, 13, 25],
        "sideOrGridThrough36": {"10": 10**0.5},
    }
    awaiting_fixed = _i4(
        2, _trial("gain", delta=-8, changed=[17]), _trial("gain", delta=-7), active=True
    )
    directions = memory.strategy([], [old], profile)
    assert directions == memory.strategy([], [old, awaiting_fixed], profile)
    assert "n=21，" in directions["method"]
    assert "n=13，" not in directions["engineer"]
    assert "n=10，" not in directions["engineer"]
    assert "本轮换题" in directions["engineer"]


def test_context_projects_one_role_relevant_source_and_both_latest_trials(tmp_path):
    initial = _i3(1, "B", _trial("gain", delta=-0.9))
    history = memory.library(_batch("i4"), _batch("i3", initial), tmp_path)
    first = _i4(1, _trial("failed"), _trial("flat"))
    first["runId"] = "i4"
    # Valid fingerprint and large source fixture. The memory reader only treats it as text.
    source = "raise AssertionError('must never execute')\n#" + "字" * 3150
    first["programs"]["method"] = _program("a", [10], source=source)
    active = _i4(2, _trial("gain", delta=-42), {"status": "running"}, active=True)

    outputs = {
        role: memory.context(history, [first, active], role)
        for role in ("method", "engineer")
    }
    for reports in outputs.values():
        (full,) = [item for item in reports if item["source"]]
        assert all(item["round"] == 1 for item in reports)
        assert len(json.dumps(reports, ensure_ascii=False).encode()) < 16_000
        assert {
            (item["choice"], item["outcome"])
            for item in reports
            if item["runId"] == "i4"
        } == {("A", "failed"), ("B", "flat")}
        assert hashlib.sha256(full["source"].encode()).hexdigest() == full["sha256"]
        assert all(
            set(item) - {"changed"} == set(full) - {"changed"} for item in reports
        )
    assert [item["source"] for item in outputs["method"] if item["source"]] == [source]
    assert [item["source"] for item in outputs["engineer"] if item["source"]] == [
        initial["programs"]["engineer"]["source"]
    ]


def test_strategy_prioritizes_real_i3_covered_oblique_and_equal_side_puzzles():
    # Final I3 adaptive sides from evidence-audit.json, projected into trials.profile.
    profile = {
        "missingThrough36": [2, 3, 4, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 19],
        "sideOrGridThrough36": {
            "1": 1.0,
            "5": 2.7087067812,
            "10": 3.7071070612,
            "17": 4.7071070812,
            "18": 4.9497475390,
            "26": 5.7071071012,
            "27": 5.7071071012,
        },
        "sampleUpperIndices": [27],
    }
    directions = memory.strategy([], [], profile)
    assert "n=5，" in directions["method"] and "现有斜构型" in directions["method"]
    assert (
        "n=27，" in directions["engineer"] and "n=26 同边长" in directions["engineer"]
    )
    assert not any(
        f"n={n}，" in direction
        for direction in directions.values()
        for n in (2, 3, 6, 7, 8)
    )

    previous = _i4(1, _trial("flat"), _trial("flat"), (5, 27))
    next_directions = memory.strategy([], [previous], profile)
    assert "n=5，" not in next_directions["method"]
    assert "n=27，" not in next_directions["engineer"]
    assert "本轮换题" in next_directions["engineer"]


def test_cross_batch_gain_only_credits_observed_changed_puzzles(tmp_path):
    first = _i3(1, "B", _trial("gain", delta=-0.25, changed=[5]), target=5)
    first["programs"]["engineer"]["targets"] = [5, 11, 19]
    _archive(tmp_path, _batch("i3", first))
    items = memory.library(_batch("i4"), {}, tmp_path)
    assert items[0]["targets"] == [5, 11, 19]
    assert items[0]["changed"] == [5]
    assert memory.context(items, [], "engineer")[0]["changed"] == [5]

    settled = _i4(1, _trial("flat"), _trial("flat"), (5, 11))
    profile = {"missingThrough36": [19], "sideOrGridThrough36": {"5": 2.7087067812}}
    method = memory.strategy(items, [settled], profile)["method"]
    assert "开采 n=5，" in method and "改善与停滞并存" in method

    for without_change_evidence in (
        {k: v for k, v in items[0].items() if k != "changed"},
        {**items[0], "changed": []},
    ):
        method = memory.strategy([without_change_evidence], [settled], profile)[
            "method"
        ]
        assert "开采" not in method
