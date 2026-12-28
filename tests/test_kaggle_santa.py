"""Local Santa replay, including independently generated full-sized input sets."""

import base64
import csv
import hashlib
import io
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from core.research.kaggle import santa_study
from core.research.kaggle.api_channel import ApiChannel
from core.research.kaggle.santa import (
    EVALUATOR,
    SLUG,
    evaluate,
    evaluate_practice,
    merge,
)

_PUZZLE = ["id", "starting_values", "targets", "value_limit", "registers"]
_PRACTICE = [*_PUZZLE, "family", "design_tier", "lower_bound"]
_SUBMISSION = ["id", "program"]
_SCORED_IDS = tuple(f"scored_{i:04d}" for i in range(1, 1001))
_PRACTICE_IDS = tuple(f"practice_{i:04d}" for i in range(1, 201))


def _csv(header, rows):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(header)
    writer.writerows(rows)
    return stream.getvalue().encode()


def _puzzles(first=("[3]", "[3]", "9", "48"), *, practice=False):
    ids = _PRACTICE_IDS if practice else _SCORED_IDS
    default = (
        ("[3]", "[3]", "9", "48", "tiny", "easy", "0")
        if practice
        else ("[3]", "[3]", "9", "48")
    )
    return _csv(
        _PRACTICE if practice else _PUZZLE,
        [(ids[0], *first), *((puzzle_id, *default) for puzzle_id in ids[1:])],
    )


def _submission(first="[]", *, ids=_SCORED_IDS):
    return _csv(
        _SUBMISSION, [(ids[0], first), *((puzzle_id, "[]") for puzzle_id in ids[1:])]
    )


def test_scored_replays_all_rows_with_exact_arithmetic_and_id_order():
    puzzles = _puzzles(
        ("[3,1000000000]", "[1,2,3,5,8,1000000000000000000]", str(10**18), "48")
    )
    # Overwrite a source, use a repeated source, and keep coverage of overwritten values.
    first = [
        ["/", 0, 0, 47],
        ["-", 0, 47, 47],
        ["+", 0, 47, 47],
        ["+", 0, 47, 47],
        ["*", 1, 1, 1],
    ]
    last = '[["/",0,0,0],\r\n ["/",0,0,0]]'
    cells = {_SCORED_IDS[0]: json.dumps(first), _SCORED_IDS[-1]: last}
    submission = _csv(
        _SUBMISSION,
        [
            (puzzle_id, cells.get(puzzle_id, "[]"))
            for puzzle_id in reversed(_SCORED_IDS)
        ],
    )

    report = evaluate(puzzles, submission)
    assert SLUG == "santa-2026"
    assert EVALUATOR
    assert (report.score, report.rows) == (7, 1000)
    assert report.lengths == (5,) + (0,) * 998 + (2,)
    assert report.csvSha256 == hashlib.sha256(submission).hexdigest()


def test_exact_instruction_and_cell_limits_are_inclusive():
    program = json.dumps([["/", 0, 0, 1]] * 4096, separators=(",", ":"))
    cell = program.ljust(128 * 1024)
    assert evaluate(_puzzles(), _submission(cell)).score == 4096
    with pytest.raises(ValueError):
        evaluate(_puzzles(), _submission(cell + " "))
    with pytest.raises(ValueError, match="4096 instructions"):
        evaluate(_puzzles(), _submission(json.dumps([["/", 0, 0, 1]] * 4097)))


@pytest.mark.parametrize(
    ("cell", "message"),
    [
        ("null", "JSON array"),
        ("{}", "JSON array"),
        ("[[", "invalid JSON"),
        ("[" * 5000 + "]" * 5000, "invalid JSON|four-element array"),
        ('[["+",0,0,' + "9" * 5000 + "]]", "invalid JSON"),
        ('[["+ ",0,0,1]]', "unknown operator"),
        ('[[["+"],0,0,1]]', "unknown operator"),
        ('[["+",0,0]]', "four-element array"),
        ('[["+","0",0,1]]', "invalid register"),
        ('[["+",0,0,false]]', "invalid register"),
        ('[["+",0,0,1.0]]', "invalid register"),
        ('[["+",0,0,NaN]]', "invalid register"),
        ('[["+",0,0,Infinity]]', "invalid register"),
        ('[["+",0,0,48]]', "invalid register"),
        ('[["+",-1,0,1]]', "invalid register"),
        ('[["+",0,47,47]]', "undefined source"),
        ('[["+",0,0,1],["/",0,1,0]]', "division must be exact"),
        ('[["-",0,0,0]]', "result outside"),
        ('[["+",0,0,1],["-",0,1,0]]', "result outside"),
        ('[["*",0,0,0],["+",0,0,1],["/",1,0,1]]', "result outside"),
    ],
)
def test_rejects_invalid_instructions_even_with_initial_coverage(cell, message):
    with pytest.raises(ValueError, match=message):
        evaluate(_puzzles(), _submission(cell))


def test_requires_target_coverage_and_enforces_large_intermediate_limit():
    with pytest.raises(ValueError, match="targets not covered"):
        evaluate(_puzzles(("[3]", "[2,3]", "9", "48")), _submission('[["+",0,0,0]]'))
    with pytest.raises(ValueError, match="result outside"):
        evaluate(
            _puzzles(("[1000000000000000000]", "[1]", str(10**18), "48")),
            _submission('[["*",0,0,1],["/",1,1,1]]'),
        )


@pytest.mark.parametrize(
    "submission",
    [
        _submission(ids=_SCORED_IDS[:-1]),
        _submission(ids=_SCORED_IDS[:-1] + (_SCORED_IDS[0],)),
        _submission(ids=_SCORED_IDS[:-1] + ("scored_1001",)),
        _submission(ids=_SCORED_IDS[:-1] + ("practice_0200",)),
        _submission().replace(b"id,program", b"program,id", 1),
        _submission().replace(b"id,program", b"id,program,score", 1),
        _submission().replace(b"scored_0001,[]", b'scored_0001,"[]"junk', 1),
        _submission().replace(b"scored_0001,[]", b"scored_0001,[],x", 1),
        _submission().replace(b"scored_0001,[]", b"scored_0001,\xff", 1),
        _submission().replace(b"scored_0001,[]", b"scored_0001,[]\r\n", 1),
    ],
)
def test_rejects_bad_submission_csv(submission):
    with pytest.raises(ValueError):
        evaluate(_puzzles(), submission)


@pytest.mark.parametrize(
    "first",
    [
        ("[true]", "[3]", "9", "48"),
        (json.dumps([3] * 49), "[3]", "9", "48"),
        ("[0]", "[3]", "9", "48"),
        ("[10]", "[3]", "9", "48"),
        ("[3]", "[3.0]", "9", "48"),
        ("[3]", "[3,3]", "9", "48"),
        ("[3]", "[3,2]", "9", "48"),
        ("[3]", "[10]", "9", "48"),
        ("[3]", "[3]", "0", "48"),
        ("[3]", "[3]", str(10**18 + 1), "48"),
        ("[3]", "[3]", "9", "47"),
        ("[3]", "[3]", "9", "48.0"),
    ],
)
def test_rejects_invalid_puzzle_fields(first):
    with pytest.raises(ValueError):
        evaluate(_puzzles(first), _submission())


def test_rejects_missing_and_duplicate_puzzles():
    puzzles = _puzzles()
    with pytest.raises(ValueError, match="missing"):
        evaluate(puzzles.removesuffix(b"scored_1000,[3],[3],9,48\r\n"), _submission())
    with pytest.raises(ValueError, match="duplicate"):
        evaluate(puzzles.replace(b"scored_1000", b"scored_0001"), _submission())


def test_merge_selects_per_id_and_keeps_first_equal_program():
    puzzles = _puzzles()
    extra = '[["/",0,0,0]]'
    tie = '[["/",0,0,1]]'
    a = _csv(
        _SUBMISSION,
        [(pid, extra if i != 1 else "[]") for i, pid in enumerate(_SCORED_IDS)],
    )
    b = _csv(
        _SUBMISSION,
        [(pid, "[]" if i == 0 else tie) for i, pid in enumerate(_SCORED_IDS)],
    )
    merged = merge(puzzles, [a, b])

    report = evaluate(puzzles, merged)
    assert report.lengths == (0, 0) + (1,) * 998
    assert report.score < min(evaluate(puzzles, a).score, evaluate(puzzles, b).score)
    assert list(csv.reader(io.StringIO(merged.decode())))[1:4] == [
        ["scored_0001", "[]"],
        ["scored_0002", "[]"],
        ["scored_0003", extra],
    ]


def test_merge_rejects_empty_or_invalid_candidates_even_when_they_cannot_win():
    puzzles = _puzzles()
    valid = _submission()
    with pytest.raises(ValueError, match="at least one"):
        merge(puzzles, [])
    invalid = _submission('[["+",0,47,1]]', ids=_SCORED_IDS[::-1])
    with pytest.raises(ValueError, match="candidate 2.*scored_1000.*undefined"):
        merge(puzzles, [valid, invalid])
    with pytest.raises(ValueError, match="candidate 2.*missing"):
        merge(puzzles, [valid, _submission(ids=_SCORED_IDS[:-1])])


def test_practice_is_a_separate_complete_set():
    first = ("[3]", "[1,3]", "9", "48", "tiny", "easy", "1")
    puzzles = _puzzles(first, practice=True)
    submission = _submission('[["/",0,0,0]]', ids=_PRACTICE_IDS)
    result = evaluate_practice(puzzles, submission)
    assert (result.score, result.rows, result.lengths) == (1, 200, (1,) + (0,) * 199)
    with pytest.raises(ValueError, match="expected columns"):
        evaluate(puzzles, submission)
    with pytest.raises(ValueError, match="expected columns"):
        merge(puzzles, [submission])
    with pytest.raises(ValueError, match="unknown"):
        evaluate_practice(puzzles, _submission())
    with pytest.raises(ValueError, match="missing"):
        evaluate_practice(puzzles, _submission('[["/",0,0,0]]', ids=_PRACTICE_IDS[:-1]))
    with pytest.raises(ValueError, match="incorrect lower_bound"):
        evaluate_practice(_puzzles((*first[:-1], "0"), practice=True), submission)


@pytest.fixture
def official_inputs(monkeypatch):
    files = {
        "puzzles.csv": _puzzles(),
        "practice_puzzles.csv": _puzzles(
            ("[3]", "[3]", "9", "48", "tiny", "easy", "0"), practice=True
        ),
        "sample_submission.csv": _submission(),
    }
    pages = {
        "rules": "rules",
        "timeline": "timeline",
        "evaluation": "evaluation",
        "data-description": "data description",
    }
    snapshot = SimpleNamespace(
        slug=SLUG,
        deadline=datetime(2099, 1, 1, tzinfo=UTC),
        pages=pages,
        dailyLimit=100,
        finalLimit=2,
        files=[
            SimpleNamespace(name=name, size=len(data), creationDate=None)
            for name, data in files.items()
        ],
    )
    monkeypatch.setattr(
        santa_study,
        "_SPEC",
        {
            name: hashlib.sha256(pages[name].encode()).hexdigest()
            for name in santa_study._SPEC
        },
    )
    return snapshot, files


def _official_channel(monkeypatch, files):
    channel = ApiChannel("laptop")

    def reply(operation, slug, **fields):
        assert slug == SLUG
        if operation == "probe":
            return {"account": "Owner", "entered": True, "remaining": 100}
        assert operation == "download" and fields["account"] == "OWNER"
        filename = fields["filename"]
        raw = files[filename]
        return {
            "data": base64.b64encode(raw).decode("ascii"),
            "filename": filename,
            "account": "owner",
            "size": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }

    call = Mock(side_effect=reply)
    monkeypatch.setattr(channel, "_call", call)
    return channel, call


def test_acquire_binds_each_request_and_reuses_only_a_complete_pinned_directory(
    tmp_path, monkeypatch, official_inputs
):
    snapshot, files = official_inputs
    root = tmp_path / "inputs"
    channel, transport = _official_channel(monkeypatch, files)
    manifest = santa_study.acquire(root, snapshot, channel, "OWNER")
    assert manifest["sampleScore"] == 0
    assert transport.call_args_list == [
        call("probe", SLUG),
        *(call("download", SLUG, filename=name, account="OWNER") for name in files),
    ]
    transport.reset_mock()
    assert santa_study.acquire(root, snapshot, channel, "owner") == manifest
    with pytest.raises(PermissionError):
        santa_study.acquire(root, snapshot, channel, "another")
    practice = root / "practice_puzzles.csv"
    original = practice.read_bytes()
    practice.write_bytes(b"x" + original[1:])
    with pytest.raises(ValueError, match="摘要"):
        santa_study.acquire(root, snapshot, channel, "OWNER")
    assert practice.read_bytes() == b"x" + original[1:]
    transport.assert_not_called()


@pytest.mark.parametrize("failure", ["size", "sample"])
def test_acquire_does_not_publish_partial_or_unscorable_inputs(
    tmp_path, monkeypatch, official_inputs, failure
):
    snapshot, files = official_inputs
    # The worker receipt matches the returned bytes, including when they disagree
    # with the official snapshot or the strict scored puzzle/sample contract.
    if failure == "size":
        files["sample_submission.csv"] += b"\n"
    else:
        files["sample_submission.csv"] = files["sample_submission.csv"].replace(
            b"scored_1000", b"scored_0000"
        )
    channel, _ = _official_channel(monkeypatch, files)
    root = tmp_path / "inputs"
    with pytest.raises(ValueError):
        santa_study.acquire(root, snapshot, channel, "OWNER")
    assert not root.exists()
    assert not [path for path in tmp_path.iterdir() if path.is_dir()]


def test_browser_archive_replays_raw_inputs_only():
    import zipfile

    from core.research.kaggle.santa_archive import replay_archive

    files = {
        "practice_puzzles.csv": _puzzles(
            ("[3]", "[3]", "9", "48", "tiny", "easy", "0"), practice=True
        ),
        "puzzles.csv": _puzzles(),
        "sample_submission.csv": _submission(),
    }

    def archive(values):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for name, content in values.items():
                z.writestr(name, content)
        return data.getvalue()

    valid = archive(files)
    result = replay_archive(valid)
    assert (result["rows"], result["practice"], result["score"]) == (1000, 200, 0)
    assert result["hashes"] == {
        k: hashlib.sha256(v).hexdigest() for k, v in files.items()
    }
    for bad in (
        valid[:-12],
        archive({**files, "../other": b"x"}),
        archive({**files, "sample_submission.csv": b"invalid"}),
        archive({**files, "practice_puzzles.csv": b"invalid"}),
    ):
        with pytest.raises(ValueError):
            replay_archive(bad)
