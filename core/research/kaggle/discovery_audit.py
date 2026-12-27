"""Strict read-only journal replay for the offline feature search."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from core.infrastructure.canonical_json import sha256_hex

from . import attrition, study, study_audit
from .study_store import read


class Replay:
    """Accept existing settled steps only. Never settle, start a model or repair a run."""

    def __init__(self, path: Path, protocol: dict):
        self.path = path
        self.protocol = protocol
        self.key = sha256_hex(protocol)
        self.seen = set()
        self.ledger = {}
        self.sealed = False
        self.refits = 0
        if read(path / "protocol.json") != protocol:
            raise ValueError("复核协议不匹配")

    def step(self, name, scope, call):
        folder = self.path / name
        req = read(folder / "request.json")
        receipt = read(folder / "receipt.json")
        settled = read(folder / "settled.json")
        job = sha256_hex({"version": self.key, "name": name, "scope": scope})
        if (
            job in self.seen
            or req["scope"] != scope
            or any(r["job"] != job for r in (req, receipt, settled))
            or receipt["request"] != sha256_hex(req)
            or settled["receipt"] != sha256_hex(receipt)
            or (folder / "failure.json").exists()
            or not req["started"] <= receipt["finished"] <= settled["at"]
            or not all(
                math.isfinite(receipt[k]) and receipt[k] >= 0
                for k in ("elapsed", "cpu")
            )
        ):
            raise ValueError("复核作业记录不一致")
        if self.sealed != name.startswith("confirm-"):
            raise ValueError("确认集开启顺序错误")
        if name == "seal":
            if any(t > req["started"] for t in self.ledger.values()):
                raise ValueError("提前锁定方案")
            self.sealed = True
        if name.startswith("confirm-") and req["started"] < self.ledger["seal"]:
            raise ValueError("确认集早于封存")
        self.ledger[name] = settled["at"]
        self.seen.add(job)
        return receipt

    def verify(self, name, artifact, predict, labels):
        saved = study._restore(self.path / name, artifact)
        expected = predict()
        if not np.array_equal(saved, expected):
            raise ValueError(f"{name} 逐行重训复核失败")
        for row in np.atleast_2d(expected):
            score = study_audit.concordance(labels, row)
            if abs(score - attrition.auc(labels, row)) > 1e-12:
                raise ValueError("独立分数复核失败")
        self.refits += 1

    def finish(self, report):
        if (
            not self.sealed
            or {p.name for p in self.path.iterdir() if p.is_dir()} != set(self.ledger)
            or read(self.path / "report.json") != report
        ):
            raise ValueError("复核与原报告不一致")
        return {
            "version": self.key,
            "jobs": len(self.seen),
            "report": sha256_hex(report),
            "refitBatches": self.refits,
            "modelCalls": 0,
            "submissions": 0,
        }
