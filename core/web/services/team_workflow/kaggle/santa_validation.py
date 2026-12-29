"""One post-decision replay on a fresh, disjoint synthetic set. Never used for recall."""

from concurrent.futures import ThreadPoolExecutor

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy import exploration
from core.research.kaggle import santa, santa_trials, santa_worker
from core.research.kaggle.channels import digest


def _base(strategy, bases, order="desc"):
    return {"strategy": strategy, "radices": bases, "order": order, "reuse": True}


# Frozen, reproducible comparator for a new seed, without imported solutions.
_CONTROL = [
    [
        _base("radix", [3, 7, 9, 16, 23, 32]),
        _base("radix", [3, 5, 11, 19, 27, 31], "asc"),
    ],
    [_base("scale", [2, 3, 5, 9, 11]), _base("splice", [2, 3, 6, 7])],
    [_base("splice", [2, 3, 5, 6])],
]


def _keys(data):
    return [
        (tuple(p.starting), p.targets, p.limit)
        for p in santa._puzzles(data, practice=False).values()
    ]


def validate(run, development):
    if run.view.source != "proxy":
        return
    if "validation" in run.record:
        raise ValueError("validation already frozen")
    batches = [[h["plans"][k] for k in h["unique"]] for h in run.record["history"]]
    if not any(p.get("strategy") == "synthesize" for batch in batches for p in batch):
        return

    # A new run ID is assigned before proposal and never chosen from results.
    frozen = {
        "control": _CONTROL,
        "batches": batches,
        "seed": int(run.view.runId[:16], 16),
    }
    report = {"frozen": frozen, "protocolHash": sha256_hex(frozen), "artifacts": {}}
    run.record["validation"] = report
    run.view.phase = "evaluate"
    run.view.reason = "提案已冻结，正在独立题集复算"
    run.save()
    run.check()
    puzzles, binary = santa_trials.proxy(seed=frozen["seed"])
    exploration.independent(_keys(development), _keys(puzzles))
    folder = run.folder / "validation"
    folder.mkdir(mode=0o700)

    def store(name, data):
        with (folder / name).open("xb") as stream:
            stream.write(data)
        report["artifacts"][name] = digest(data)

    def replay(prefix, stages, sample):
        for i, plans in enumerate(stages):
            run.check()
            checkpoint = f"{prefix}-{i}.csv"
            store(checkpoint, sample)
            with ThreadPoolExecutor(max_workers=2) as pool:
                jobs = [
                    pool.submit(santa_worker.run, folder, checkpoint, p, run.stopped)
                    for p in plans
                ]
                candidates = [job.result()[0] for job in jobs]
            sample = santa.merge(puzzles, [sample, *candidates])
        return sample

    store("puzzles.csv", puzzles)
    control = replay("control", frozen["control"], binary)
    final = replay("frozen", batches, control)
    store("final.csv", final)
    metrics = exploration.paired_savings(
        santa.evaluate(puzzles, control).lengths, santa.evaluate(puzzles, final).lengths
    )
    report.update(metrics)
    run.view.reason = (
        f"独立合成题 {metrics['rows']} 道 · 固定对照 {metrics['before']} → "
        f"{metrics['after']} 步 · 改善 {metrics['improved']} 题 · 退步 {metrics['worse']} 题"
    )
