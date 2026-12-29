"""Run and independently review bounded local CPU experiments."""

from core.infrastructure.canonical_json import sha256_hex

from . import compression, quality, retrieval
from .contracts import Evidence, Metric, Observation
from .decisions import compare

_BENCHMARKS = {"retrieval": retrieval, "compression": compression}


def _benchmark(domain: str):
    if domain not in _BENCHMARKS:
        raise ValueError("未知实验领域")
    return _BENCHMARKS[domain]


def candidates(domain: str) -> list[str]:
    return list(_benchmark(domain).CANDIDATES)


def protocol_digest(domain: str) -> str:
    benchmark = _benchmark(domain)
    return sha256_hex(
        {
            "schema": 1,
            "domain": domain,
            "source": benchmark.SOURCE,
            "baseline": benchmark.BASELINE,
            "metric": [benchmark.METRIC_NAME, benchmark.DIRECTION, benchmark.UNIT],
            "protocol": benchmark.protocol(),
        }
    )


def measurement_protocol(domain: str) -> dict:
    """Public measurement facts only. No raw fixtures or proposed conclusions."""
    benchmark = _benchmark(domain)
    protocol = benchmark.protocol()
    return {
        "digest": protocol_digest(domain),
        "baseline": benchmark.BASELINE,
        "metric": benchmark.METRIC_NAME,
        "direction": benchmark.DIRECTION,
        "samples": benchmark.SAMPLE_COUNT,
        "paired": "同一固定样本，按相同顺序逐项测量，只能更换候选",
        "measurement": protocol.get("measurement")
        or f"{protocol['ranking']}, per-query rank, zero for misses beyond cutoff {protocol['cutoff']}",
    }


def _evaluate(
    domain: str,
    candidate: str,
    protocol_key: str,
    sample_results: dict[str, list[int]] | None = None,
) -> Observation:
    benchmark = _benchmark(domain)
    baseline, baseline_results = benchmark.measure(benchmark.BASELINE)
    value, results = benchmark.measure(candidate)
    metric = Metric(
        name=benchmark.METRIC_NAME,
        direction=benchmark.DIRECTION,
        baseline=baseline,
        value=value,
        unit=benchmark.UNIT,
    )
    digest = sha256_hex(
        {
            "protocol": protocol_key,
            "candidate": candidate,
            "metric": metric.model_dump(mode="json"),
            "baselineResults": baseline_results,
            "results": results,
        }
    )
    if sample_results is not None:
        if sample_results.setdefault(
            benchmark.BASELINE, list(baseline_results)
        ) != list(baseline_results):
            raise ValueError("基线逐样本结果不一致")
        sample_results[candidate] = list(results)
    return Observation(
        candidate=candidate,
        evidence=Evidence(
            source=benchmark.SOURCE,
            scope="offline",
            digest=digest,
            metrics=[metric],
            samples=benchmark.SAMPLE_COUNT,
        ),
    )


def evaluate(
    domain: str, candidate: str, *, sample_results: dict[str, list[int]] | None = None
) -> Observation:
    if candidate not in candidates(domain):
        raise ValueError("未知实验候选")
    return _evaluate(domain, candidate, protocol_digest(domain), sample_results)


def mechanism(domain, candidate):
    """Use the evaluator's own recipe book, never a guessed family from its display name."""
    protocol = _benchmark(domain).protocol()
    if domain == "compression":
        return protocol["codecsAndLevels"][candidate][0]
    return candidate


def research_brief(domain, choices):
    protocol = _benchmark(domain).protocol()
    recipes = protocol.get("codecsAndLevels") or protocol["scorers"]
    return {c: recipes[c] for c in choices}


def decision_facts(domain, trials, samples):
    benchmark = _benchmark(domain)
    # Registration order breaks metric ties, as in review(). A rank of zero means a miss.
    sign = 1 if benchmark.DIRECTION == "minimize" else -1
    best = min(
        trials,
        key=lambda t: (
            sign * t.evidence.metrics[0].value,
            benchmark.CANDIDATES.index(t.candidate),
        ),
    )

    def costs(key):
        return [
            (v or float("inf")) if domain == "retrieval" else v for v in samples[key]
        ]

    return quality.facts(
        [t.candidate for t in trials], costs(benchmark.BASELINE), costs(best.candidate)
    )


def review(
    domain: str, trials: list[Observation], *, sample_results=None
) -> tuple[str, str]:
    try:
        benchmark = _benchmark(domain)
    except ValueError:
        return "reject", "未知实验领域，无法复测回执。"
    if not trials or len(trials) > len(benchmark.CANDIDATES):
        return "reject", "实验回执数量无效，无法比较候选。"

    protocol_key = protocol_digest(domain)
    verified = {}
    replay = {}
    for trial in trials:
        if (
            not isinstance(trial, Observation)
            or trial.candidate not in benchmark.CANDIDATES
        ):
            return "reject", "回执中的候选不属于该实验领域。"
        name = trial.candidate
        if name in verified:
            return "reject", f"候选 {name} 提交了重复回执。"
        try:
            measured = _evaluate(domain, name, protocol_key, replay)
        except ValueError:
            return "reject", f"候选 {name} 复测失败，无法确认有效性。"
        if trial != measured:
            return (
                "reject",
                f"候选 {name} 回执与独立复测不一致（复测摘要 {measured.evidence.digest}）。",
            )
        verified[name] = measured.evidence

    if sample_results is not None and sha256_hex(replay) != sha256_hex(sample_results):
        return "reject", "逐样本结果或样本数与独立复测不一致。"

    # Iterate in declared order so the best tied candidate does not depend on submission order.
    best_name = next(name for name in benchmark.CANDIDATES if name in verified)
    best_evidence = verified[best_name]
    for name in benchmark.CANDIDATES:
        if name == best_name or name not in verified:
            continue
        evidence = verified[name]
        score = evidence.metrics[0]
        best_score = best_evidence.metrics[0]
        if score.baseline != best_score.baseline:
            return "reject", "独立复测的基线不一致，无法按同一口径比较。"
        if (
            compare(
                best_score.value,
                score.value,
                score.direction,
                protocol_key,
                protocol_key,
            )
            == "gain"
        ):
            best_name, best_evidence = name, evidence

    metric = best_evidence.metrics[0]
    verdict = compare(
        metric.baseline, metric.value, metric.direction, protocol_key, protocol_key
    )
    unit = f" {metric.unit}" if metric.unit else ""
    reason = (
        f"已按同一协议独立复测 {len(verified)} 个候选。{benchmark.SOURCE}（{best_evidence.samples} 个样本），"
        f"最佳方案 {best_name} 的 {metric.name} 为 {metric.value:.6g}{unit}，"
        f"基线 {benchmark.BASELINE} 为 {metric.baseline:.6g}{unit}，证据摘要 {best_evidence.digest}。"
    )
    if verdict == "gain":
        return "promote", reason + "仅晋级为本地候选。"
    return "retain", reason + "保留基线。"
