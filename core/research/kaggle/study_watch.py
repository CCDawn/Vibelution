"""Read-only post-run checks. Never starts an experiment or talks to Kaggle."""

from __future__ import annotations

import argparse
import hashlib
import os
import time
from pathlib import Path

from core.infrastructure.canonical_json import sha256_hex
from core.infrastructure.file_lock import cross_process_file_lock

from .study_store import read, write

DURATION = 24 * 60 * 60
INTERVAL = 300


def inspect(folder):
    spec = read(folder / "protocol.json")
    report = read(folder / "report.json")
    version = sha256_hex(spec)
    if (
        report["version"] != version
        or spec != report["protocol"]
        or report["submissions"]
        or spec["submissionLimit"]
        or report["status"] != "sleeping"
        or report["scope"] != "offline"
    ):
        raise ValueError("观察范围或版本不一致")
    rows = report["results"]
    expected = {(seed, arm) for seed in spec["seeds"] for arm in spec["arms"]}
    if len(rows) != len(expected) or {(r["seed"], r["arm"]) for r in rows} != expected:
        raise ValueError("配对不完整")
    expected_steps = (
        {f"fit-{i}" for i in range(spec["variants"] + 1)}
        | {"blend", "confirm"}
        | {f"decision-{i}" for i in range(2, spec["variants"] + 1)}
    )
    jobs = {}
    for row in rows:
        cost = row["cost"]
        if (
            cost["calls"] != spec["modelCalls"]
            or cost["cpu"] > spec["cpuSeconds"]
            or cost["seconds"] > spec["wallSeconds"]
            or len(set(row["jobs"])) != len(expected_steps)
        ):
            raise ValueError("预算或结算次数异常")
        prefix = f"{row['seed']}-{row['arm']}-"
        jobs.update({prefix + suffix: row for suffix in expected_steps})
    jobs["seal"] = None
    if {p.name for p in folder.iterdir() if p.is_dir()} != set(jobs):
        raise ValueError("发现未授权作业或作业目录丢失")
    receipts = {}
    seen = set()
    for name, row in jobs.items():
        p = folder / name
        request = read(p / "request.json")
        receipt = read(p / "receipt.json")
        settlement = read(p / "settled.json")
        expected_id = sha256_hex(
            {"version": version, "name": name, "scope": request["scope"]}
        )
        if (
            expected_id in seen
            or expected_id != request["job"]
            or expected_id != receipt["job"]
            or expected_id != settlement["job"]
            or sha256_hex(request) != receipt["request"]
            or sha256_hex(receipt) != settlement["receipt"]
            or (p / "failure.json").exists()
            or (row and expected_id not in row["jobs"])
        ):
            raise ValueError("作业结算关联损坏")
        seen.add(expected_id)
        digest = receipt["value"].get("sha256")
        if (
            digest
            and hashlib.sha256((p / "predictions.npy").read_bytes()).hexdigest()
            != digest
        ):
            raise ValueError("产物摘要变化")
        receipts[name] = sha256_hex(settlement)
    return {
        "version": version,
        "settled": len(seen),
        "report": sha256_hex(report),
        "ledger": sha256_hex(receipts),
        "submissions": report["submissions"],
    }


def tick(folder, path):
    # State lives outside the immutable experiment directory.
    now = time.time()
    previous = read(path) if path.exists() else None
    if previous and previous["status"] != "observing":
        return previous
    try:
        frozen = inspect(folder)
        if previous and previous["frozen"] != frozen:
            raise ValueError("观察中的证据已改变")
    except Exception as exc:
        write(
            path,
            {
                **(previous or {}),
                "status": "failed",
                "error": type(exc).__name__,
                "last": now,
            },
        )
        raise
    state = previous or {
        "status": "observing",
        "first": now,
        "last": now,
        "frozen": frozen,
        "maxGap": 0,
        "ticks": [],
        "targetSeconds": DURATION,
    }
    gap = now - state["last"]
    state["maxGap"] = max(gap, state["maxGap"])
    state["last"] = now
    state["ticks"].append({"at": now, "pid": os.getpid()})
    if gap < 0 or gap > INTERVAL * 2:
        state["status"] = "interrupted"
    elif now - state["first"] >= DURATION:
        state["status"] = "observed"
    write(path, state)
    return state


def observe(folder):
    folder = folder.resolve(strict=True)
    path = folder.with_name(folder.name + "-observation.json")
    with cross_process_file_lock(path.with_suffix(".monitor"), timeout=0):
        while True:
            state = tick(folder, path)
            if state["status"] != "observing":
                return state["status"]
            remaining = state["first"] + DURATION - time.time()
            time.sleep(min(INTERVAL, max(0, remaining)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    outcome = observe(parser.parse_args().folder)
    print(outcome)
    raise SystemExit(0 if outcome == "observed" else 1)
