"""Deterministic Chinese handoff problems with paired intervention arms."""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass
from itertools import permutations

PEOPLE = ("甲", "乙", "丙", "丁")
COLORS = ("蓝", "红", "黄", "绿")
ARMS = ("original", "critical", "irrelevant")
CLUSTER_COUNT = 24
SWAP_COUNT = 9

_HEADER_PREFIX = "最初，"
_HEADER_SUFFIX = (
    "分别持有蓝夹、红夹、黄夹、绿夹，每人一件。"
    "按下列顺序交接，每次两人交换当时手里的文件夹，其他人不动。"
)
_QUESTION_PREFIX = "最后谁持有"
_QUESTION_SUFFIX = "夹？"
_PERSON_ORDER = {person: index for index, person in enumerate(PEOPLE)}
_DERANGEMENTS = tuple(
    dict(zip(PEOPLE, renamed))
    for renamed in permutations(PEOPLE)
    if all(person != new_name for person, new_name in zip(PEOPLE, renamed))
)
_MAX_ATTEMPTS = 100_000


@dataclass(frozen=True)
class _Question:
    initial_people: tuple[str, ...]
    swaps: tuple[tuple[str, str], ...]
    target_color: str


def _parse_question(target: str) -> _Question:
    if not isinstance(target, str):
        raise TypeError("target must be a string")
    lines = target.split("\n")
    if len(lines) != 3:
        raise ValueError("target must contain exactly three lines")
    header, steps_line, question_line = lines
    if not header.startswith(_HEADER_PREFIX) or not header.endswith(_HEADER_SUFFIX):
        raise ValueError("invalid target header")
    names_text = header[len(_HEADER_PREFIX) : -len(_HEADER_SUFFIX)]
    names = names_text.split("、")
    if len(names) != len(PEOPLE) or set(names) != set(PEOPLE):
        raise ValueError("initial holders must be a permutation of 甲乙丙丁")
    if not steps_line.endswith("。"):
        raise ValueError("steps must end with a full stop")
    step_parts = steps_line[:-1].split("；")
    if len(step_parts) != SWAP_COUNT:
        raise ValueError("target must contain nine steps")
    swaps: list[tuple[str, str]] = []
    for index, part in enumerate(step_parts, start=1):
        prefix = f"{index}）"
        if not part.startswith(prefix):
            raise ValueError("steps must be numbered consecutively")
        pair = part[len(prefix) :]
        if len(pair) != 3 or pair[1] != "和":
            raise ValueError("invalid handoff step")
        left, right = pair[0], pair[2]
        if left not in PEOPLE or right not in PEOPLE or left == right:
            raise ValueError("handoff must swap two distinct people")
        swaps.append((left, right))
    if not question_line.startswith(_QUESTION_PREFIX) or not question_line.endswith(
        _QUESTION_SUFFIX
    ):
        raise ValueError("invalid final question")
    target_color = question_line[len(_QUESTION_PREFIX) : -len(_QUESTION_SUFFIX)]
    if target_color not in COLORS:
        raise ValueError("invalid target color")
    return _Question(tuple(names), tuple(swaps), target_color)


def _render(question: _Question) -> str:
    names = "、".join(question.initial_people)
    steps = "；".join(
        f"{index}）{left}和{right}"
        for index, (left, right) in enumerate(question.swaps, start=1)
    )
    return (
        f"{_HEADER_PREFIX}{names}{_HEADER_SUFFIX}\n"
        f"{steps}。\n"
        f"{_QUESTION_PREFIX}{question.target_color}{_QUESTION_SUFFIX}"
    )


def _solve(question: _Question) -> str:
    held = dict(zip(question.initial_people, COLORS))
    for left, right in question.swaps:
        held[left], held[right] = held[right], held[left]
    for person in PEOPLE:
        if held[person] == question.target_color:
            return person
    raise AssertionError("target color must have a holder")


def fingerprint(target: str) -> str:
    """Hash a target after normalizing holder-based names and unordered swaps."""
    question = _parse_question(target)
    canonical_names = {
        person: PEOPLE[index] for index, person in enumerate(question.initial_people)
    }
    canonical_swaps: list[tuple[str, str]] = []
    for left, right in question.swaps:
        mapped_left = canonical_names[left]
        mapped_right = canonical_names[right]
        if _PERSON_ORDER[mapped_left] > _PERSON_ORDER[mapped_right]:
            mapped_left, mapped_right = mapped_right, mapped_left
        canonical_swaps.append((mapped_left, mapped_right))
    canonical = _Question(PEOPLE, tuple(canonical_swaps), question.target_color)
    payload = _render(canonical).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _rename_question(question: _Question, rename: dict[str, str]) -> _Question:
    return _Question(
        tuple(rename[person] for person in question.initial_people),
        tuple((rename[left], rename[right]) for left, right in question.swaps),
        question.target_color,
    )


def _replace_swap_person(
    question: _Question,
    step_index: int,
    slot: int,
    replacement: str,
) -> _Question:
    swaps = list(question.swaps)
    pair = list(swaps[step_index])
    pair[slot] = replacement
    swaps[step_index] = (pair[0], pair[1])
    return _Question(question.initial_people, tuple(swaps), question.target_color)


def _find_interventions(
    question: _Question,
    rng: random.Random,
) -> tuple[_Question, _Question] | None:
    original_gold = _solve(question)
    options: list[tuple[_Question, _Question]] = []
    for step_index in range(SWAP_COUNT):
        for slot in (0, 1):
            original_name = question.swaps[step_index][slot]
            other_name = question.swaps[step_index][1 - slot]
            critical_options: list[_Question] = []
            irrelevant_options: list[_Question] = []
            for replacement in PEOPLE:
                if replacement in (original_name, other_name):
                    continue
                candidate = _replace_swap_person(
                    question, step_index, slot, replacement
                )
                if _solve(candidate) == original_gold:
                    irrelevant_options.append(candidate)
                else:
                    critical_options.append(candidate)
            for critical in critical_options:
                for irrelevant in irrelevant_options:
                    options.append((critical, irrelevant))
    if not options:
        return None
    return rng.choice(options)


def generate(seed: str, excluded: set[str]) -> list[dict]:
    """Return 24 paired clusters, each containing two globally renamed rows."""
    if not isinstance(seed, str):
        raise TypeError("seed must be a string")
    if not isinstance(excluded, set):
        raise TypeError("excluded must be a set of strings")
    if any(not isinstance(item, str) for item in excluded):
        raise TypeError("excluded must contain only strings")

    seed_digest = hashlib.sha256(b"dawn-binding.v1\0" + seed.encode("utf-8")).digest()
    rng = random.Random(int.from_bytes(seed_digest, "big"))
    target_colors = list(COLORS) * (CLUSTER_COUNT // len(COLORS))
    rng.shuffle(target_colors)

    used_fingerprints: set[str] = set()
    rows: list[dict] = []
    attempts = 0
    for target_color in target_colors:
        found = False
        while attempts < _MAX_ATTEMPTS:
            attempts += 1
            initial = list(PEOPLE)
            rng.shuffle(initial)
            swaps = tuple(tuple(rng.sample(PEOPLE, 2)) for _ in range(SWAP_COUNT))
            question = _Question(tuple(initial), swaps, target_color)
            interventions = _find_interventions(question, rng)
            if interventions is None:
                continue
            critical_question, irrelevant_question = interventions
            rename = rng.choice(_DERANGEMENTS)

            v0_questions = {
                "original": question,
                "critical": critical_question,
                "irrelevant": irrelevant_question,
            }
            v1_questions = {
                arm: _rename_question(arm_question, rename)
                for arm, arm_question in v0_questions.items()
            }
            v0_arms = {
                arm: {
                    "target": _render(arm_question),
                    "gold": _solve(arm_question),
                }
                for arm, arm_question in v0_questions.items()
            }
            v1_arms = {
                arm: {
                    "target": _render(arm_question),
                    "gold": _solve(arm_question),
                }
                for arm, arm_question in v1_questions.items()
            }

            original_gold = v0_arms["original"]["gold"]
            if v0_arms["critical"]["gold"] == original_gold:
                continue
            if v0_arms["irrelevant"]["gold"] != original_gold:
                continue
            if any(
                len(v0_arms[arm]["target"]) != len(v0_arms["original"]["target"])
                for arm in ARMS
            ):
                continue
            if any(
                v1_arms[arm]["gold"] != rename[v0_arms[arm]["gold"]] for arm in ARMS
            ):
                continue

            arm_fingerprints = {
                arm: fingerprint(v0_arms[arm]["target"]) for arm in ARMS
            }
            if any(value in excluded for value in arm_fingerprints.values()):
                continue
            if len(set(arm_fingerprints.values())) != len(ARMS):
                continue
            if not set(arm_fingerprints.values()).isdisjoint(used_fingerprints):
                continue
            if any(
                fingerprint(v1_arms[arm]["target"]) != arm_fingerprints[arm]
                for arm in ARMS
            ):
                continue

            parent = f"dawn-binding-{arm_fingerprints['original']}"
            rows.append(
                {
                    "id": f"{parent}-v0",
                    "parent": parent,
                    "version": 0,
                    "arms": v0_arms,
                }
            )
            rows.append(
                {
                    "id": f"{parent}-v1",
                    "parent": parent,
                    "version": 1,
                    "arms": v1_arms,
                }
            )
            used_fingerprints.update(arm_fingerprints.values())
            found = True
            break
        if not found:
            raise RuntimeError("unable to generate 24 unique clusters")
    return rows
