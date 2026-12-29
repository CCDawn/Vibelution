"""Read exported reports only. No workflow imports, storage discovery or writes."""

import hashlib
import json
import re

from .contracts import Evidence, Metric


def _count(value):
    if value is not None and (type(value) is not int or not 0 <= value <= 2**53 - 1):
        raise ValueError("invalid count")
    return value


def _dawn(data, digest):
    result = data["resultSha256"]
    audit = data["audit"]
    if (
        not isinstance(result, str)
        or len(result) != 64
        or not all(c in "0123456789abcdef" for c in result)
        or audit["result"] != result
        or data["review"]["result"] != result
    ):
        raise ValueError("inconsistent result references")
    pairs = list(zip(data["measurement"], audit["measurement"]["cards"], strict=True))
    if not 1 <= len(pairs) <= 10:
        raise ValueError("unsupported measurement count")
    metrics = []
    sizes = []
    for index, (measurement, card) in enumerate(pairs, 1):
        actual, audited = measurement["eval"], card["eval"]
        for key, label in (("n", "题数"), ("links", "状态接续"), ("eos", "自主结束")):
            value = _count(actual.get(key))
            if value != audited.get(key):
                raise ValueError("measurement and audit disagree")
            if key == "n":
                sizes.append(value)
            else:
                metrics.append(
                    Metric(
                        name=f"流 {index} · {label}", direction="observe", value=value
                    )
                )
    return Evidence(
        source="Dawn · CTM",
        scope="offline",
        digest=digest,
        metrics=metrics,
        samples=sum(sizes) if None not in sizes else None,
    )


def _competition(data, digest):
    if not all(re.fullmatch("[0-9a-f]{64}", data[k]) for k in ("csvSha256", "puzzles")):
        raise ValueError("invalid evidence references")
    synthetic = data["source"].startswith("synthetic-")
    score, baseline = _count(data["score"]), _count(data.get("baseline"))
    return Evidence(
        source="Kaggle · Santa",
        scope="synthetic" if synthetic else "unknown",
        digest=digest,
        samples=_count(data["rows"]),
        metrics=[
            Metric(name="总步数", direction="minimize", value=score, baseline=baseline)
        ],
    )


def replay(raw: bytes) -> Evidence:
    """The digest identifies the exact input, not independent proof of authenticity."""
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("report too large")

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate keys")
        return result

    try:
        data = json.loads(raw, object_pairs_hook=unique)
        if not isinstance(data, dict):
            raise TypeError("expected report")
        adapters = [
            adapter
            for keys, adapter in (
                ({"measurement", "audit", "resultSha256", "review"}, _dawn),
                ({"csvSha256", "puzzles", "score", "rows", "source"}, _competition),
            )
            if keys <= data.keys()
        ]
        if len(adapters) == 1:
            return adapters[0](data, hashlib.sha256(raw).hexdigest())
    except (
        TypeError,
        KeyError,
        ValueError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        pass
    raise ValueError("报告格式不支持或审计字段不一致")
