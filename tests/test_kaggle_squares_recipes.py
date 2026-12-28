"""Evaluate the generated solver code with the independent CSV scorer."""

import csv
import io
import math
from pathlib import Path

import pytest

from core.research.kaggle import solver_io, squares
from core.research.kaggle import squares_recipes as recipes


def _csv(layout):
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(("id", "n", "square_id", "x", "y", "angle"))
    index = 0
    for n, poses in sorted(layout.items()):
        for sid, pose in enumerate(poses):
            writer.writerow((index, n, sid, *pose))
            index += 1
    return stream.getvalue().encode()


def _grid(step, angle=0):
    c, s = math.cos(angle), math.sin(angle)
    return [
        (step * (i * c - j * s), step * (i * s + j * c), angle)
        for i in range(2)
        for j in range(2)
    ]


def _fixture(route):
    baseline = {1: [(0, 0, 0)]}
    if route == "compress":
        baseline[4] = _grid(1.2)
    if route == "align":
        baseline[4] = _grid(1.000001, math.pi / 10)
    if route == "reinsert":
        baseline[3] = [(0, 0, 0), (1.01, 0, 0), (4, 0, 0)]
    if route == "sibling":
        half = 0.5 + math.sqrt(0.5) / 2 + 1e-8
        baseline[6] = [
            (-half, -half, 0),
            (-half, half, 0),
            (half, -half, 0),
            (half, half, 0),
            (0, 0, math.pi / 4),
            (4, 4, 0),
        ]
    return baseline


@pytest.mark.parametrize(
    ("route", "witness"),
    [
        ("corner", 962),
        ("diagonal", 10),
        ("oblique", 17),
        ("compress", 4),
        ("align", 4),
        ("reinsert", 3),
        ("sibling", 5),
        ("portfolio", 5),
    ],
)
def test_recipe_improves_and_passes_independent_evaluation(route, witness):
    source = recipes.solver(route)
    assert len(source.encode()) <= 32_000
    scope = {}
    exec(compile(source, "<isolated-solver>", "exec"), scope)  # noqa: S102
    baseline = _fixture(route)
    original_csv = _csv(baseline)
    original = squares.evaluate(original_csv)
    updates = scope["solve"](baseline, 17)
    assert _csv(baseline) == original_csv
    targets = recipes.targets(route)
    assert targets == sorted(set(targets)) and all(
        n in squares.PUZZLES for n in targets
    )
    assert witness in updates and updates.keys() <= set(targets)
    assert 1 not in updates
    checked = squares.evaluate(_csv(baseline | updates))
    assert checked.score < original.score
    for n in updates:
        incumbent = original.sides[n - 1] or math.ceil(math.sqrt(n))
        assert checked.sides[n - 1] < incumbent


def test_driver_serializes_updates_and_retains_stronger_incumbent(tmp_path):
    half = 0.5 + math.sqrt(0.5) / 2 + 1e-9
    stronger = [(x, y, 0) for x in (-half, half) for y in (-half, half)]
    stronger.append((0, 0, math.pi / 4))
    baseline = {1: [(0, 0, 0)], 5: stronger}
    (tmp_path / "layout.csv").write_bytes(_csv(baseline))
    (tmp_path / "parameters.json").write_text('{"seed": 17}', encoding="utf-8")

    def open_fixture(filename, *args, **kwargs):
        return (tmp_path / filename.removeprefix("/")).open(*args, **kwargs)

    code = recipes.solver("corner") + Path(solver_io.__file__).read_text(
        encoding="utf-8"
    )
    exec(  # noqa: S102
        compile(code, "<isolated-driver>", "exec"),
        {"__name__": "__main__", "open": open_fixture},
    )
    before = squares.evaluate(_csv(baseline))
    after = squares.evaluate((tmp_path / "submission.csv").read_bytes())
    assert after.sides[4] == before.sides[4]
    assert after.sides[9] < 4
    assert after.score < before.score


def test_fixed_routes_are_predeclared_and_catalog_is_defensive():
    assert [recipes.fixed(n) for n in (1, 2, 3)] == ["diagonal", "oblique", "portfolio"]
    for round_number in (0, 4):
        with pytest.raises(ValueError):
            recipes.fixed(round_number)
    copy = recipes.catalog()
    copy.clear()
    assert len(recipes.catalog()) >= 6
    for build in (recipes.solver, recipes.targets):
        with pytest.raises(ValueError):
            build("unknown")
