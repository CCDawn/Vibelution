"""Read the durable dataset result from existing run artifacts, apart from recent lessons."""

import re
from functools import lru_cache

from core.infrastructure.canonical_json import sha256_hex
from core.research.kaggle import santa, study_store
from core.research.kaggle.channels import digest

from . import santa_data

_ERRORS = (
    OSError,
    ValueError,
    KeyError,
    IndexError,
    TypeError,
    RecursionError,
    AttributeError,
)


def _scope(record):
    return sha256_hex(
        {
            key: record[key]
            for key in ("scope", "owner", "snapshotId", "sourceId", "evaluator")
        }
    )


def _stamp(path, limit):
    santa_data._unlinked(path)
    info = path.stat()
    if not path.is_file() or info.st_size > limit:
        raise ValueError("invalid result file")
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size


@lru_cache(maxsize=512)
def _summary(path, stamp):
    # Cache only the identifiers, hashes and score. Never retain chats or programs.
    record = study_store.read(path)
    view = record["view"]
    rounds = len(record["history"])
    if (
        view["status"] != "completed"
        or view["source"] != "dataset"
        or view["runId"] != path.parent.name
        or (record.get("director") or {}).get("blind")
        or type(view["best"]) is not int
        or not 0 <= view["best"] <= 4096000
        or not 1 <= rounds <= view["roundLimit"]
        or rounds != view["round"]
        or record["history"][-1]["best"] != view["best"]
    ):
        return None
    files = record["artifacts"]
    name = f"best-{rounds}.csv"
    return _scope(record), files["puzzles.csv"], view["best"], name, files[name]


@lru_cache(maxsize=32)
def _verified(puzzles, p_stamp, expected, result, r_stamp, checksum, score):
    raw, candidate = puzzles.read_bytes(), result.read_bytes()
    return (
        digest(raw) == expected
        and digest(candidate) == checksum
        and santa.evaluate(raw, candidate).score == score
    )


def best(home, record, puzzle_hash, *, below=4096001):
    """Rank by score, then replay the winner. Ignore damaged or unrelated evidence."""
    try:
        scope = _scope(record)
    except KeyError:
        return None  # Unscoped experiments cannot import team results.
    options = []
    for folder in home.iterdir():
        if not re.fullmatch("[0-9a-f]{32}", folder.name) or folder.is_symlink():
            continue
        try:
            path = folder / "run.json"
            item = _summary(path, _stamp(path, 2 << 20))
            if item and item[:2] == (scope, puzzle_hash) and item[2] < below:
                options.append((item[2], folder, *item[3:]))
        except _ERRORS:
            continue
    for score, folder, name, checksum in sorted(options):
        try:
            data, path = folder / "puzzles.csv", folder / name
            if _verified(
                data,
                _stamp(data, 64 << 20),
                puzzle_hash,
                path,
                _stamp(path, 64 << 20),
                checksum,
                score,
            ):
                return score, path, checksum
        except _ERRORS:
            continue
    return None
