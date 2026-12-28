import ast
from textwrap import dedent

import pytest

from core.research.kaggle.algorithm_guard import RULES, validate


def test_accepts_and_normalizes_layout_algorithm_without_running_it():
    source = dedent(
        """\
        # Try a small seeded rotation of the first square.
        import math as m
        import random
        from collections import defaultdict
        from bisect import bisect_left as at
        from math import pi as half_turn
        from itertools import pairwise

        OPTIONS = {'limit':-2, 'radii':[0.5, 1.0]}

        def solve(layout, seed):
            rng=random.Random(seed)
            extents = defaultdict(list)
            def radius(pose):
                x, y, angle = pose
                return m.hypot(x, y)

            for n, poses in layout.items():
                points = sorted(poses, key=lambda p: radius(p))
                extents[n].extend(radius(a) - radius(b) for a, b in pairwise(points))
            n = at(OPTIONS['radii'], 0.5) + 1
            if n not in layout:
                return {}
            x, y, angle = layout[n][0]
            return {n: [(x, y, angle + rng.uniform(-m.pi, half_turn)), *layout[n][1:]]}
        """
    )
    normalized = validate(source)
    assert normalized == ast.unparse(ast.parse(source)) + "\n"
    assert validate(normalized) == normalized


@pytest.mark.parametrize(
    "source",
    [
        "import os\ndef solve(layout, seed): return {}",
        "from math import *\ndef solve(layout, seed): return {}",
        "from .math import sqrt\ndef solve(layout, seed): return {}",
        "from random import shuffle\ndef solve(layout, seed): return {}",
        "import math as open\ndef solve(layout, seed): return {}",
        "import math\nimport random as math\ndef solve(layout, seed): return {}",
        "import math\nstep = math.sqrt(2)\ndef solve(layout, seed): return {}",
        "def solve(layout, seed):\n import math\n return {}",
        "def solve(layout, seed): return open('marker-private')",
        "def solve(layout, seed): return getattr(layout, 'marker-private')",
        "def solve(layout, seed): return globals()",
        "def solve(layout, seed): return layout.__class__",
        "def solve(layout, seed): return layout.marker_private()",
        "def solve(layout, seed):\n layout.items = 1\n return {}",
        "def solve(layout, seed): return layout[seed]()",
        "def solve(layout, seed): return (lambda: {})()",
        "def solve(layout, seed):\n fn = list\n return fn()",
        "import math\ndef solve(layout, seed):\n helper = math\n return {}",
        "from math import pi\ndef solve(layout, seed): return pi()",
        "def helper(): return {}\ndef solve(layout, seed):\n helper = seed\n return helper()",
        "def solve(layout, seed):\n global seed\n return {}",
        "class Helper: pass\ndef solve(layout, seed): return {}",
        "@sorted\ndef solve(layout, seed): return {}",
        "def solve(layout: dict, seed): return {}",
        "def solve(layout, seed=0): return {}",
        "def solve(layout, seed, /): return {}",
        "def solve(layout, seed, **extra): return {}",
        "def helper(value=sorted([])): return value\ndef solve(layout, seed): return {}",
        "def solve(layout, seed): return {}\ndef solve(layout, seed): return {}",
        "def solve(layout, seed): break",
        "def helper():\n def solve(layout, seed): return {}",
        "def solve(layout, seed): return 'marker-private",
        "def solve(layout, seed): return '\\zmarker-private'",
        "def solve(layout, seed): return '\ud800marker-private'",
    ],
)
def test_rejects_disallowed_code_without_echoing_input(source):
    with pytest.raises(ValueError) as caught:
        validate(source)
    feedback = str(caught.value)
    assert len(feedback) < 60
    assert "marker" not in feedback
    assert "def solve" in feedback or any("\u4e00" <= ch <= "\u9fff" for ch in feedback)
    assert caught.value.__suppress_context__ or caught.value.__context__ is None


@pytest.mark.parametrize(
    "reserved",
    ["csv", "json", "_run_solver", "_sys", "_proposal", "_lines", "_targets"],
)
def test_rejects_overriding_trusted_driver_bindings(reserved):
    with pytest.raises(ValueError, match="保留名"):
        validate(f"{reserved} = 1\ndef solve(layout, seed): return {{}}")


@pytest.mark.parametrize(
    "source, message",
    [
        ("#" + "字" * 8200, "24 KiB"),
        ("def solve(layout, seed): return " + "[" * 51 + "0" + "]" * 51, "过于复杂"),
        ("def solve(layout, seed): return [" + "0," * 4100 + "]", "过于复杂"),
    ],
)
def test_bounds_utf8_length_and_tree_complexity(source, message):
    with pytest.raises(ValueError, match=message):
        validate(source)


def test_rules_describe_protocol_limit_and_solver_source():
    for phrase in (
        "solver 字段或代码块",
        "10000 UTF-8 字节",
        "导入仅允许写在顶层",
        "random.Random(seed)",
    ):
        assert phrase in RULES
