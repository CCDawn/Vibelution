"""Deterministic CPU readout for a synthetic memory task.

The label follows the agreeing cues, or the more trustworthy cue on disagreement.
Training, development and blind evaluation use independent samples. Only use
development scores when selecting a proposal.
"""

from __future__ import annotations

import hashlib
import json
import math
import random

_ARCHITECTURES = ("linear", "gated", "residual")
_RATES = (0.02, 0.08, 0.2)
_VERSION = 1
_TRAIN_SEED = 4817
_DEVELOPMENT_SEED = 6083
_BLIND_SEED = 9127
_ROOT_SEED = 3141
_UPDATES = 192
_EVAL_GROUP_SIZE = 80
_WEIGHT_LIMIT = 64.0
# Every checkpoint stores the same slots. Switching architectures leaves an
# inactive slot dormant and initializes a never-used branch at zero.
_FEATURES = ("bias", "external", "memory", "trust_gate", "conflict_residual")
_ACTIVE = {
    "linear": (0, 1, 2),
    "gated": (0, 1, 2, 3),
    "residual": (0, 1, 2, 4),
}
_Sample = tuple[tuple[float, ...], int, bool]


def _samples(seed: int, size: int, *, agreement_only: bool = False) -> list[_Sample]:
    rng = random.Random(seed)
    samples = []
    for index in range(size):
        conflict = not agreement_only and index % 2 == 1
        external_sign = rng.choice((-1, 1))
        memory_sign = -external_sign if conflict else external_sign
        trust = rng.uniform(-1.0, 1.0)
        external = external_sign * rng.uniform(0.65, 1.0)
        memory = memory_sign * rng.uniform(0.65, 1.0)
        label_sign = memory_sign if trust > 0 else external_sign
        # A fixed trust gate interpolates the cues. The residual can adjust the
        # readout only on disagreement. Both have trainable output weights.
        gate = (trust + 1.0) / 2.0
        gated_readout = (1.0 - gate) * external + gate * memory
        residual = trust * (memory - external) if conflict else 0.0
        features = (1.0, external, memory, gated_readout, residual)
        samples.append((features, int(label_sign > 0), conflict))
    rng.shuffle(samples)
    return samples


def _logit(weights: list[float], active: tuple[int, ...], features: tuple[float, ...]) -> float:
    return sum(weights[index] * features[index] for index in active)


def _train(
    start: list[float], architecture: str, rate: float, samples: list[_Sample]
) -> list[float]:
    weights = start.copy()
    active = _ACTIVE[architecture]
    for features, label, _ in samples:
        logit = _logit(weights, active, features)
        error = 1.0 / (1.0 + math.exp(-logit)) - label
        for index in active:
            updated = weights[index] - rate * error * features[index]
            weights[index] = max(-_WEIGHT_LIMIT, min(_WEIGHT_LIMIT, updated))
    return weights


def _scores(weights: list[float], architecture: str, samples: list[_Sample]) -> tuple[int, int]:
    counts = [0, 0]
    for features, label, conflict in samples:
        correct = int(_logit(weights, _ACTIVE[architecture], features) >= 0) == label
        counts[int(conflict)] += int(correct)
    return counts[0], counts[1]


def _digest(body: dict) -> str:
    encoded = json.dumps(body, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _checkpoint(architecture: str, weights: list[float]) -> dict:
    body = {"version": _VERSION, "architecture": architecture, "weights": weights}
    return {**body, "sha256": _digest(body)}


def _parent_checkpoint(parent: dict | None) -> tuple[str, list[float]]:
    if parent is None:
        samples = _samples(_ROOT_SEED, _UPDATES, agreement_only=True)
        return "linear", _train([0.0] * len(_FEATURES), "linear", 0.08, samples)

    if not isinstance(parent, dict) or set(parent) != {"version", "architecture", "weights", "sha256"}:
        raise ValueError("invalid probe checkpoint fields")
    architecture = parent["architecture"]
    weights = parent["weights"]
    if type(parent["version"]) is not int or parent["version"] != _VERSION:
        raise ValueError("unsupported probe checkpoint version")
    if architecture not in _ARCHITECTURES or not isinstance(weights, list):
        raise ValueError("invalid probe checkpoint architecture or weights")
    if len(weights) != len(_FEATURES) or any(
        type(weight) not in (int, float) or not -_WEIGHT_LIMIT <= weight <= _WEIGHT_LIMIT
        for weight in weights
    ):
        raise ValueError("invalid probe checkpoint weights")
    if _checkpoint(architecture, weights)["sha256"] != parent["sha256"]:
        raise ValueError("probe checkpoint checksum mismatch")
    return architecture, weights


def probe(*, architecture: str, rate: float, parent: dict | None = None) -> dict:
    """Try a candidate beside a linear continuation and the frozen parent."""
    if architecture not in _ARCHITECTURES:
        raise ValueError("unsupported probe architecture")
    if type(rate) not in (int, float) or rate not in _RATES:
        raise ValueError("unsupported probe learning rate")
    parent_architecture, parent_weights = _parent_checkpoint(parent)
    training = _samples(_TRAIN_SEED, _UPDATES)
    baseline = _train(parent_weights, "linear", rate, training)
    candidate = _train(parent_weights, architecture, rate, training)

    item_scores = {}

    def measure(seed: int, split: str) -> dict[str, int]:
        samples = _samples(seed, _EVAL_GROUP_SIZE * 2)
        # Aligned bit strings keep both splits within the private 6 KB inbox envelope.
        def correct_bits(weights, method):
            return "".join(str(int((_logit(weights, _ACTIVE[method], x) >= 0) == bool(y)))
                           for x, y, _ in samples)

        item_scores[split] = {
            "conflict": "".join(str(int(conflict)) for _, _, conflict in samples),
            "linear": correct_bits(baseline, "linear"),
            "candidate": correct_bits(candidate, architecture),
        }
        parent_old, parent_new = _scores(parent_weights, parent_architecture, samples)
        baseline_old, baseline_new = _scores(baseline, "linear", samples)
        candidate_old, candidate_new = _scores(candidate, architecture, samples)
        return {
            "parent_correct": parent_old + parent_new,
            "baseline_correct": baseline_old + baseline_new,
            "candidate_correct": candidate_old + candidate_new,
            "total": len(samples),
            "old_correct": candidate_old,
            "parent_old_correct": parent_old,
            "baseline_old_correct": baseline_old,
            "old_total": _EVAL_GROUP_SIZE,
            "candidate_new_correct": candidate_new,
            "parent_new_correct": parent_new,
            "baseline_new_correct": baseline_new,
            "new_total": _EVAL_GROUP_SIZE,
        }

    return {
        "checkpoint": _checkpoint(architecture, candidate),
        "metrics": measure(_BLIND_SEED, "blind"),
        "development_metrics": measure(_DEVELOPMENT_SEED, "development"),
        "item_scores": item_scores,
        "config": {
            "task": "synthetic_memory_readout",
            "architecture": architecture,
            "parent_architecture": parent_architecture,
            "rate": rate,
            "updates_per_arm": _UPDATES,
            "features": list(_FEATURES),
            "training_seed": _TRAIN_SEED,
            "development_seed": _DEVELOPMENT_SEED,
            "blind_seed": _BLIND_SEED,
        },
    }
