"""HYPERWALK v569 adapters. Only register programs enter the regular scorer."""

import json
import time
from concurrent.futures import ThreadPoolExecutor

from core.research.autonomy import native

from . import santa, santa_cpp
from .channels import digest

DATASET = "sefacicek46/santa-2026-hyperwalk-programs-127988/versions/569"
SOURCES = {
    "rb_wrs": "dfa0377a3d9aaf5d752f5ac5a882846e09044c9ae808ec89407ec1086edc668c",
    "hyperwalk": "c305934dcd3b72ca25cbac22875a396039ca3aa223a3930c6b3124b9f48b02b5",
    "co_beam": "98694eff27a36c2fb51f6f675d7022407ad97d9bbf9ea05b00c6f3694b0ad785",
    "mega_lns": "3825c8433494785e02c49d77d5ec1d6b0eb4e76679cafff62fecb6349b76e033",
}


def valid_policy(data):
    engine = data["engine"]
    peer = data.get("peer") or {}
    return (
        engine in ("rb_wrs", "hyperwalk")
        and data.get("cpp")
        and "blind" not in data
        and data.get("seedSha256") == SOURCES[engine]
        and peer.get("dataset") == DATASET
        and peer.get("license") == "Apache 2.0"
        and peer.get("sha256")
        == "3c1f766f7670946c00af8e9ea9484202c5f9940d179db9ce529839f2cdf7f033"
        and 1 <= data.get("focusRows", 0) <= 8
    )


def encode(engine, rows):
    if engine not in SOURCES:
        raise ValueError("未知引擎")
    lines = []
    for i, (p, cell, _, _) in rows.items():
        a = santa_cpp._vec(p.starting)
        b = santa_cpp._vec(sorted(p.targets))
        if engine == "co_beam":
            line = " ".join(
                map(
                    str,
                    [
                        i,
                        p.limit,
                        len(p.starting),
                        len(p.targets),
                        *p.starting,
                        *sorted(p.targets),
                    ],
                )
            )
        else:
            line = f"P {i} {a} {b} {p.limit} 48 {santa_cpp._program(cell)}"
        lines.append(line)
    return ("\n".join(lines) + "\n").encode()


def normalize(engine, rows, raw):
    """R/V programs may be sparse. U/S and mega_lns value sets carry no instructions."""
    programs = {}
    hints = 0
    lines = iter(raw.splitlines())
    for line in lines:
        fields = line.split()
        if len(fields) < 4:
            raise ValueError("引擎输出截断")
        tag = fields[0]
        idx, old, n = map(int, fields[1:4])
        if idx not in rows or not 0 < n <= santa._MAX_INSTRUCTIONS:
            raise ValueError("引擎题号或长度错误")
        if (engine == "hyperwalk" and tag in (b"S", b"U")) or (
            engine == "mega_lns" and tag == b"V"
        ):
            hints += 1
            continue
        if (
            engine == "mega_lns"
            or len(fields) != 4
            or idx in programs
            or not (tag == b"R" or (engine == "rb_wrs" and tag == b"V"))
            or old != (n if engine == "co_beam" else len(json.loads(rows[idx][1])))
        ):
            raise ValueError("引擎程序头错误或重复")
        ops = []
        for _ in range(n):
            op = next(lines, b"")
            if len(op) > 128 or len(op.split()) != 4:
                raise ValueError("引擎指令格式错误")
            ops.append(op)
        programs[idx] = b" ".join([str(n).encode(), *ops])
    return {i: str(i).encode() + b" " + programs.get(i, b"0") for i in rows}, hints


def evaluate(engine, binary, rows, arm, stopped, *, pilot=False):
    """Two bounded shards per arm, with identical inputs and limits for A and B."""
    start = time.monotonic_ns()
    ids = list(rows)
    count = 1 if pilot else min(2, len(ids))

    def part(offset):
        chunk = {i: rows[i] for i in ids[offset::count]}
        data = encode(engine, chunk)
        raw, receipt = native.execute(
            binary, data, stopped, seconds=30 if pilot else 150, slots=4
        )
        lines, hints = normalize(engine, chunk, raw)
        return lines, dict(
            receipt, inputSha256=digest(data), ids=list(chunk), hints=hints
        )

    lines, parts = {}, []
    with ThreadPoolExecutor(max_workers=count) as pool:
        for outputs, info in pool.map(part, range(count)):
            lines.update(outputs)
            parts.append(info)
    receipt = {
        "engine": engine,
        "parts": parts,
        "binarySha256": digest(binary),
        "cpuNs": sum(p["cpuNs"] for p in parts),
        "peakBytes": sum(p["peakBytes"] for p in parts),
    }
    output = b"\n".join(lines[i] for i in rows)
    result = santa_cpp.score_output(
        rows, output, arm, stopped, receipt, start, pilot=pilot
    )
    report = result[2]
    report.update(
        engine=engine,
        cpuSeconds=round(receipt["cpuNs"] / 1e9, 2),
        hints=sum(p["hints"] for p in parts),
    )
    return result
