"""Discover public methods for the attrition study. Never run or store notebook code."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import httpx

from scripts.windowless_subprocess import no_window_subprocess_kwargs

from .competition import ATTRITION
from .study_store import write

REF = re.compile(r"[a-zA-Z0-9_-]{1,80}/[a-zA-Z0-9_-]{1,160}")
PATTERNS = {
    "hist": r"lgbmclassifier|xgb\.train|lgb\.train|xgbclassifier",
    "margin": r"base_margin|init_score|glm_boost",
    "encoding": r"target.encod|te_fold|te_map|te_rate|targetencoder|encoded.*prior",
    "digits": r"%\s*10\b|digit_|_digit",
    "frequency": r"bincount|value_counts|log.freq",
    "joint": r"\bpairs\b|interaction|joint.key",
    "stack": r"(?:stack|blend).{0,40}oof|oof.{0,40}(?:stack|blend)|hill_climb",
    "external_predictions": r"oof.bank|\.npy|read_csv\([^\n]*submission",
}
LIMIT = 4_000_000


def evidence(ref, data):
    if not REF.fullmatch(ref):
        raise ValueError("来源标识异常")
    src = data["blob"]["source"]
    version = data["metadata"]["currentVersionNumber"]
    if (
        type(version) is not int
        or version < 1
        or not isinstance(src, str)
        or len(src) > LIMIT
    ):
        raise ValueError("非预期源码")
    digest = hashlib.sha256(src.encode()).hexdigest()
    if src.lstrip().startswith("{"):
        src = "\n".join(
            "".join(c["source"])
            for c in json.loads(src)["cells"]
            if c["cell_type"] == "code"
        )
    return {
        "ref": ref,
        "version": version,
        "digest": digest,
        "signals": [k for k, v in PATTERNS.items() if re.search(v, src, re.IGNORECASE)],
    }


def support(records):
    result = {}
    for key in PATTERNS:
        if key == "external_predictions":
            continue
        sources = [r for r in records if key in r["signals"]]
        if (
            len({r["ref"].split("/")[0] for r in sources}) >= 2
            and len({r["digest"] for r in sources}) >= 2
        ):
            result[key] = sorted({r["ref"] for r in sources})
    return result


def _list(profile):
    args = [
        "kaggle",
        "kernels",
        "list",
        "--competition",
        ATTRITION,
        "--sort-by",
        "voteCount",
        "--page-size",
        "60",
        "--format",
        "json",
    ]
    if profile == "laptop":
        args = [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
            "laptop",
            '[Console]::OutputEncoding=[Text.Encoding]::UTF8; $env:PYTHONIOENCODING="utf-8"; '
            + " ".join(args)
            + "; exit $LASTEXITCODE",
        ]
    elif profile != "local":
        raise ValueError("未知读取位置")
    run = subprocess.run(
        args,
        check=False,
        timeout=60,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        **no_window_subprocess_kwargs(),
    )
    if run.returncode or len(run.stdout) > 500000:
        raise ValueError("公开目录不可用")
    text = run.stdout.decode("utf-8-sig").strip()
    if text.startswith("Warning:"):
        text = text.partition("\n")[2]
    return json.loads(text)


def shortlist(items):
    refs = {}
    for i, row in enumerate(items[:60]):
        ref = row.get("ref", "")
        if not isinstance(ref, str) or not REF.fullmatch(ref):
            continue
        terms = re.findall(
            r"glm|shallow|xgboost|lgbm|lightgbm|margin|per-value|encoding|catboost|stack|feature-engineering",
            ref.lower(),
        )
        refs[ref] = (min(3, len(set(terms))), -i)
    return sorted(refs, key=refs.get, reverse=True)[:14]


def _fetch(ref):
    if not REF.fullmatch(ref):
        raise ValueError("来源标识异常")
    try:
        with httpx.stream(
            "GET",
            "https://www.kaggle.com/api/v1/kernels/pull/" + ref,
            follow_redirects=False,
            timeout=14,
        ) as response:
            response.raise_for_status()
            raw = bytearray()
            for block in response.iter_bytes(65536):
                raw.extend(block)
                if len(raw) > LIMIT:
                    return None
        return evidence(ref, json.loads(raw))
    except (httpx.HTTPError, ValueError, KeyError, TypeError, RecursionError):
        return None


def collect(profile):
    items = _list(profile)
    refs = shortlist(items)
    with ThreadPoolExecutor(4) as pool:
        records = list(filter(None, pool.map(_fetch, refs)))
    votes = support(records)
    return {
        "competition": ATTRITION,
        "asOf": datetime.now(UTC).isoformat(),
        "listed": len(items),
        "attempted": refs,
        "records": records,
        "support": votes,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("local", "laptop"), default="local")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("请选择空路径")
    result = collect(args.profile)
    print(
        result["listed"],
        len(result["records"]),
        {k: len(v) for k, v in result["support"].items()},
    )
    if not result["support"]:
        raise ValueError("无交叉来源证据")
    write(args.output, result)
