"""Independent checks for deterministic Dawn handoff binding problems."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass

import pytest

from core.research.workflow.dawn_binding import fingerprint, generate

PEOPLE = ("甲", "乙", "丙", "丁")
COLORS = ("蓝", "红", "黄", "绿")
ARMS = ("original", "critical", "irrelevant")
EXAMPLE = """最初，甲、丁、丙、乙分别持有蓝夹、红夹、黄夹、绿夹，每人一件。按下列顺序交接，每次两人交换当时手里的文件夹，其他人不动。
1）丙和甲；2）丁和甲；3）甲和丙；4）丙和丁；5）丁和甲；6）丙和乙；7）甲和丁；8）丁和丙；9）丙和甲。
最后谁持有红夹？"""

_HEADER = re.compile(
    r"^最初，([甲乙丙丁])、([甲乙丙丁])、([甲乙丙丁])、([甲乙丙丁])"
    r"分别持有蓝夹、红夹、黄夹、绿夹，每人一件。"
    r"按下列顺序交接，每次两人交换当时手里的文件夹，其他人不动。$"
)
_QUESTION = re.compile(r"^最后谁持有([蓝红黄绿])夹？$")


@dataclass(frozen=True)
class _Parsed:
    initial: tuple[str, str, str, str]
    swaps: tuple[tuple[str, str], ...]
    target_color: str


def _parse(target: str) -> _Parsed:
    lines = target.split("\n")
    assert len(lines) == 3
    header_match = _HEADER.fullmatch(lines[0])
    assert header_match is not None
    initial = header_match.groups()
    assert len(set(initial)) == 4
    assert lines[1].endswith("。")
    parts = lines[1][:-1].split("；")
    assert len(parts) == 9
    swaps: list[tuple[str, str]] = []
    for number, part in enumerate(parts, start=1):
        prefix = f"{number}）"
        assert part.startswith(prefix)
        pair = part[len(prefix) :]
        assert len(pair) == 3 and pair[1] == "和"
        left, right = pair[0], pair[2]
        assert left in PEOPLE and right in PEOPLE and left != right
        swaps.append((left, right))
    question_match = _QUESTION.fullmatch(lines[2])
    assert question_match is not None
    return _Parsed(
        (initial[0], initial[1], initial[2], initial[3]),
        tuple(swaps),
        question_match.group(1),
    )


def _render(parsed: _Parsed) -> str:
    steps = "；".join(
        f"{number}）{left}和{right}"
        for number, (left, right) in enumerate(parsed.swaps, start=1)
    )
    return (
        f"最初，{'、'.join(parsed.initial)}分别持有蓝夹、红夹、黄夹、绿夹，"
        "每人一件。按下列顺序交接，每次两人交换当时手里的文件夹，其他人不动。\n"
        f"{steps}。\n"
        f"最后谁持有{parsed.target_color}夹？"
    )


def _solve(parsed: _Parsed) -> str:
    held = dict(zip(parsed.initial, COLORS))
    for left, right in parsed.swaps:
        held[left], held[right] = held[right], held[left]
    matches = [person for person, color in held.items() if color == parsed.target_color]
    assert len(matches) == 1
    return matches[0]


def _pairs(rows: list[dict]) -> list[list[dict]]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        groups[row["parent"]].append(row)
    assert len(groups) == 24
    pairs: list[list[dict]] = []
    for group in groups.values():
        assert len(group) == 2
        assert {row["version"] for row in group} == {0, 1}
        assert all(type(row["version"]) is int for row in group)
        pairs.append(sorted(group, key=lambda row: row["version"]))
    return pairs


def _swap_differences(base: _Parsed, changed: _Parsed) -> list[tuple[int, int]]:
    differences: list[tuple[int, int]] = []
    for step_index, (base_pair, changed_pair) in enumerate(
        zip(base.swaps, changed.swaps)
    ):
        for slot in (0, 1):
            if base_pair[slot] != changed_pair[slot]:
                differences.append((step_index, slot))
    return differences


def test_generate_is_deterministic_complete_and_balanced() -> None:
    rows = generate("seed-alpha", set())
    assert rows == generate("seed-alpha", set())
    assert len(rows) == 48
    assert len({row["id"] for row in rows}) == 48

    color_counts: Counter[str] = Counter()
    for pair in _pairs(rows):
        assert pair[0]["id"] != pair[1]["id"]
        for row in pair:
            assert set(row) == {"id", "parent", "version", "arms"}
            assert isinstance(row["id"], str) and row["id"]
            assert isinstance(row["parent"], str) and row["parent"]
            assert set(row["arms"]) == set(ARMS)
            for arm in ARMS:
                entry = row["arms"][arm]
                assert set(entry) == {"target", "gold"}
                assert isinstance(entry["target"], str)
                assert isinstance(entry["gold"], str) and len(entry["gold"]) == 1
                assert entry["gold"] in PEOPLE
                parsed = _parse(entry["target"])
                assert _solve(parsed) == entry["gold"]
        assert (
            pair[0]["arms"]["original"]["target"]
            != pair[1]["arms"]["original"]["target"]
        )
        color_counts[_parse(pair[0]["arms"]["original"]["target"]).target_color] += 1

    assert color_counts == Counter({color: 6 for color in COLORS})
    other = generate("seed-beta", set())
    assert [row["id"] for row in other] != [row["id"] for row in rows]


def test_each_pair_is_a_global_renaming_with_matching_swaps_and_gold() -> None:
    for pair in _pairs(generate("pair-seed", set())):
        v0, v1 = pair
        original0 = _parse(v0["arms"]["original"]["target"])
        original1 = _parse(v1["arms"]["original"]["target"])
        rename = dict(zip(original0.initial, original1.initial, strict=True))
        assert len(set(rename.values())) == 4
        assert all(person != new_name for person, new_name in rename.items())
        assert original0.target_color == original1.target_color

        for arm in ARMS:
            parsed0 = _parse(v0["arms"][arm]["target"])
            parsed1 = _parse(v1["arms"][arm]["target"])
            assert parsed1.initial == tuple(
                rename[person] for person in parsed0.initial
            )
            assert parsed1.swaps == tuple(
                (rename[left], rename[right]) for left, right in parsed0.swaps
            )
            assert parsed1.target_color == parsed0.target_color
            assert _solve(parsed0) == v0["arms"][arm]["gold"]
            assert _solve(parsed1) == v1["arms"][arm]["gold"]
            assert v1["arms"][arm]["gold"] == rename[v0["arms"][arm]["gold"]]


def test_interventions_change_one_person_in_one_step() -> None:
    for row in generate("intervention-seed", set()):
        targets = {arm: row["arms"][arm]["target"] for arm in ARMS}
        parsed = {arm: _parse(targets[arm]) for arm in ARMS}
        original = parsed["original"]
        critical = parsed["critical"]
        irrelevant = parsed["irrelevant"]

        assert original.initial == critical.initial == irrelevant.initial
        assert original.target_color == critical.target_color == irrelevant.target_color
        assert (
            len(targets["original"])
            == len(targets["critical"])
            == len(targets["irrelevant"])
        )
        for arm in ("critical", "irrelevant"):
            differences = sum(
                left != right for left, right in zip(targets["original"], targets[arm])
            )
            assert differences == 1

        critical_diff = _swap_differences(original, critical)
        irrelevant_diff = _swap_differences(original, irrelevant)
        assert len(critical_diff) == 1
        assert critical_diff == irrelevant_diff

        original_gold = _solve(original)
        critical_gold = _solve(critical)
        irrelevant_gold = _solve(irrelevant)
        assert row["arms"]["original"]["gold"] == original_gold
        assert row["arms"]["critical"]["gold"] == critical_gold
        assert row["arms"]["irrelevant"]["gold"] == irrelevant_gold
        assert critical_gold != original_gold
        assert irrelevant_gold == original_gold


def test_fingerprint_normalizes_renaming_and_unordered_swaps() -> None:
    parsed = _parse(EXAMPLE)
    original_fingerprint = fingerprint(EXAMPLE)
    assert re.fullmatch(r"[0-9a-f]{64}", original_fingerprint)
    assert fingerprint(EXAMPLE) == original_fingerprint

    rename = {"甲": "丁", "乙": "甲", "丙": "乙", "丁": "丙"}
    renamed = _Parsed(
        tuple(rename[person] for person in parsed.initial),
        tuple((rename[left], rename[right]) for left, right in parsed.swaps),
        parsed.target_color,
    )
    assert fingerprint(_render(renamed)) == original_fingerprint

    reversed_pairs = _Parsed(
        parsed.initial,
        tuple((right, left) for left, right in parsed.swaps),
        parsed.target_color,
    )
    assert fingerprint(_render(reversed_pairs)) == original_fingerprint

    retargeted = _Parsed(parsed.initial, parsed.swaps, "蓝")
    assert fingerprint(_render(retargeted)) != original_fingerprint
    changed_swaps = list(parsed.swaps)
    changed_swaps[0] = ("丁", "乙")
    changed = _Parsed(parsed.initial, tuple(changed_swaps), parsed.target_color)
    assert fingerprint(_render(changed)) != original_fingerprint


def test_excluded_and_cross_cluster_fingerprints_are_rejected() -> None:
    rows = generate("exclude-seed", set())
    original_pairs = _pairs(rows)
    seen_fingerprints: list[str] = []
    for pair in original_pairs:
        per_version = []
        for row in pair:
            current = {arm: fingerprint(row["arms"][arm]["target"]) for arm in ARMS}
            per_version.append(current)
        assert per_version[0] == per_version[1]
        cluster_fingerprints = set(per_version[0].values())
        assert len(cluster_fingerprints) == 3
        assert cluster_fingerprints.isdisjoint(seen_fingerprints)
        seen_fingerprints.extend(cluster_fingerprints)
    assert len(seen_fingerprints) == len(set(seen_fingerprints)) == 72

    excluded = {fingerprint(rows[0]["arms"][arm]["target"]) for arm in ARMS}
    excluded.add(fingerprint(rows[6]["arms"]["critical"]["target"]))
    excluded.add(fingerprint(rows[-1]["arms"]["irrelevant"]["target"]))
    before = set(excluded)

    filtered = generate("exclude-seed", excluded)
    assert excluded == before
    assert filtered == generate("exclude-seed", set(before))
    assert len(filtered) == 48

    seen_fingerprints = []
    color_counts: Counter[str] = Counter()
    for pair in _pairs(filtered):
        version_fingerprints = []
        for row in pair:
            current = {arm: fingerprint(row["arms"][arm]["target"]) for arm in ARMS}
            assert all(value not in excluded for value in current.values())
            version_fingerprints.append(current)
        assert version_fingerprints[0] == version_fingerprints[1]
        cluster_fingerprints = set(version_fingerprints[0].values())
        assert len(cluster_fingerprints) == 3
        assert cluster_fingerprints.isdisjoint(seen_fingerprints)
        seen_fingerprints.extend(cluster_fingerprints)
        color_counts[_parse(pair[0]["arms"]["original"]["target"]).target_color] += 1

    assert len(seen_fingerprints) == len(set(seen_fingerprints)) == 72
    assert color_counts == Counter({color: 6 for color in COLORS})


@pytest.mark.parametrize("seed", [None, 0, 1.5, b"seed", ["seed"]])
def test_generate_rejects_non_string_seed(seed: object) -> None:
    with pytest.raises(TypeError):
        generate(seed, set())  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "excluded", [None, [], ("fingerprint",), {"fingerprint": "value"}]
)
def test_generate_rejects_non_set_excluded(excluded: object) -> None:
    with pytest.raises(TypeError):
        generate("seed", excluded)  # type: ignore[arg-type]


def test_generate_rejects_non_string_excluded_items() -> None:
    with pytest.raises(TypeError):
        generate("seed", {fingerprint(EXAMPLE), 7})  # type: ignore[set-item-type]


@pytest.mark.parametrize("target", [None, 12, b"target", ["target"]])
def test_fingerprint_rejects_non_string_target(target: object) -> None:
    with pytest.raises(TypeError):
        fingerprint(target)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "target",
    [
        "",
        EXAMPLE.replace("甲、丁、丙、乙", "甲、甲、丙、乙"),
        EXAMPLE.replace("甲、丁、丙、乙", "甲、丁、丙"),
        EXAMPLE.replace("1）丙和甲", "1）丙和丙"),
        EXAMPLE.replace("1）丙和甲", "1）丙和戊"),
        EXAMPLE.replace("1）丙和甲；", ""),
        EXAMPLE.replace("2）丁和甲", "3）丁和甲"),
        EXAMPLE.replace("最后谁持有红夹？", "最后谁持有紫夹？"),
        EXAMPLE.replace("最后谁持有红夹？", "谁持有红夹？"),
        EXAMPLE.replace("每次两人交换当时手里的文件夹，其他人不动。", ""),
        EXAMPLE + "\n多余",
    ],
)
def test_fingerprint_rejects_malformed_target(target: str) -> None:
    with pytest.raises(ValueError):
        fingerprint(target)
