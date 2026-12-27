"""Small typed programs for learning cell corrections. Only fit labels enter a program."""

from __future__ import annotations

from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from . import discovery_model as base
from . import discovery_policy as features


class Program(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    recipe: list[str]
    partition: Literal["plain", "risk", "boundary"]
    loss: Literal["newton", "brier", "robust"]
    steps: list[Literal["center", "soft", "trust", "stable", "temper"]] = Field(
        min_length=1, max_length=3
    )


def classic(recipe):
    features.check(recipe, [])
    return {"recipe": recipe, "partition": "plain", "loss": "newton", "steps": []}


def check(program):
    parsed = Program.model_validate(program)
    features.check(parsed.recipe, [])
    if len(set(parsed.steps)) != len(parsed.steps):
        raise ValueError("重复指令")


def _apply(logits, y, codes, program):
    n = len(y)
    if not program["steps"] and program == classic(program["recipe"]):
        base._update(logits, y, codes, 0.75, 24)
        return
    check(program)
    p = base._prob(logits)
    if program["partition"] == "risk":
        codes = 4 * codes + np.searchsorted(np.quantile(p[:n], [0.25, 0.5, 0.75]), p)
    elif program["partition"] == "boundary":
        codes = 2 * codes + (p >= 0.5)
    # A cross of high-cardinality categories can be sparse. Never allocate the cartesian product.
    if codes.max() > 100000:
        _, codes = np.unique(codes, return_inverse=True)
    fit = codes[:n]
    size = int(codes.max()) + 1
    residual = y - p[:n]
    h = p[:n] * (1 - p[:n])
    if program["loss"] == "brier":
        weight = 4 * h
    elif program["loss"] == "robust":
        weight = 1 / np.sqrt(1 + 4 * residual**2)
    else:
        weight = 1.0
    gradient = weight * residual

    def aggregate(values):
        return np.bincount(fit, weights=values, minlength=size)

    curvature = aggregate(weight * h)
    delta = aggregate(gradient) / (curvature + 24)
    for step in program["steps"]:
        if step == "center":
            delta -= np.average(delta, weights=curvature)
        elif step == "soft":
            noise = np.sqrt(aggregate(gradient**2)) / (curvature + 24)
            delta = np.sign(delta) * np.maximum(0, np.abs(delta) - 0.6 * noise)
        elif step == "trust":
            delta *= curvature / (curvature + 16)
        elif step == "stable":
            # Deterministic partition of training rows only, independent of their labels.
            side = np.random.default_rng(8128).integers(0, 2, size=n)
            left = aggregate(gradient * side)
            right = aggregate(gradient * (1 - side))
            delta *= np.where(left * right > 0, 1, 0.2)
        elif step == "temper":
            delta = 0.35 * np.tanh(delta / 0.35)
    delta[curvature == 0] = 0
    logits += 0.75 * np.clip(delta, -1.5, 1.5)[codes]


class Engine:
    """Cache the fixed P7 starting logits within each training fold only."""

    def __init__(self, frame, split, parent, *, confirm=False):
        self.frame = frame
        self.split = split
        self.parent = parent
        self.confirm = confirm
        self.cache = {}

    def _fold(self, f):
        if f not in self.cache:
            train = np.flatnonzero((self.split != 0) & (self.split != f))
            valid = np.flatnonzero(self.split == f)
            fold = base._Fold(self.frame, train, valid)
            for recipe in self.parent:
                features.check(recipe, [])
                codes = base._encode(fold.x, fold.fields, len(train), recipe)
                base._update(fold.root, fold.y, codes, 0.75, 24)
            self.cache[f] = fold
        return self.cache[f]

    def predict(self, path):
        mask = (self.split == 0) if self.confirm else (self.split != 0)
        result = np.empty(mask.sum())
        for f in (0,) if self.confirm else (1, 2, 3):
            fold = self._fold(f)
            logits = fold.root.copy()
            for program in path:
                recipe = program["recipe"]
                features.check(recipe, [])
                codes = base._encode(fold.x, fold.fields, len(fold.y), recipe)
                _apply(logits, fold.y, codes, program)
            result[self.split[mask] == f] = base._prob(logits[len(fold.y) :])
        return result
