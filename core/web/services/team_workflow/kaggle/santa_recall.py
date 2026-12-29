"""Rebuild the brief from verified, same-contract results. Never load old conversations."""

import json
import re

from core.research.autonomy import experience
from core.research.kaggle import santa, santa_protocol, santa_trials, study_store
from core.research.kaggle.channels import digest

from . import santa_data


def _file(path, limit):
    santa_data._unlinked(path)
    if not path.is_file() or path.stat().st_size > limit:
        raise ValueError("invalid research artifact")
    return path


def _prior(run, folder, puzzles):
    old = study_store.read(_file(folder / "run.json", 2 << 20))
    if not isinstance(old, dict) or any(
        old[key] != run.record[key]
        for key in ("scope", "owner", "snapshotId", "sourceId", "evaluator")
    ):
        return None
    view = old["view"]
    if (
        view["status"] != "completed"
        or view["runId"] != folder.name
        or view["source"] != run.view.source
        or old["artifacts"]["puzzles.csv"] != digest(puzzles)
    ):
        return None

    def artifact(name):
        data = _file(folder / name, 64 << 20).read_bytes()
        if digest(data) != old["artifacts"][name]:
            raise ValueError("artifact changed")
        return data

    history = old["history"]
    if not 1 <= len(history) <= run.view.roundLimit:
        return None
    rows = []
    sample = artifact("best-0.csv")
    for n, h in enumerate(history, 1):
        verdict = h["verdict"]
        if h["round"] != n or verdict not in ("A", "B", "both", "none"):
            return None
        measured = {}
        for key in ("A", "B"):
            if verdict in ("both", key):
                measured[key] = artifact(f"{key}-{n}.csv")
        merged, stats = santa_trials.compare(puzzles, sample, measured)
        if merged != artifact(f"best-{n}.csv") or any(
            h[k] != v for k, v in stats.items()
        ):
            return None
        sample = merged
        for key in measured:
            recipe = santa_protocol.parse(
                "method", json.dumps({**h["plans"][key], "note": "ok"})
            )
            recipe.pop("note")
            rows.append(observation(folder.name, n, key, recipe, stats))
    if stats["best"] != view["best"]:
        return None
    return rows, stats["best"], sample


def observation(run_id, n, key, plan, stats):
    return {
        "source": run_id,
        "round": n,
        "arm": key,
        "plan": plan,
        "gain": stats["before"] - stats[key.lower()],
        "unique": stats["unique"][key],
    }


def recall(run, puzzles, initial, baseline):
    rows, best, source = [], baseline, None
    folders = []
    for folder in run.home.iterdir():
        if (
            folder != run.folder
            and re.fullmatch("[0-9a-f]{32}", folder.name)
            and not folder.is_symlink()
            and folder.is_dir()
        ):
            try:
                folders.append((folder.stat().st_mtime_ns, folder))
            except OSError:
                continue
    # Short failed runs must not displace a proven incumbent. Bound the
    # metadata scan and replay at most four verified experiments as before.
    verified = []
    for _, folder in sorted(folders, reverse=True)[:12]:
        run.check()
        try:
            prior = _prior(run, folder, puzzles)
        except (OSError, ValueError, KeyError, IndexError, TypeError, RecursionError):
            continue
        if prior:
            verified.append((folder.name, prior))
            if len(verified) == 4:
                break
    for run_id, (prior_rows, score, candidate) in reversed(verified):
        rows.extend(prior_rows)
        if score < best:
            initial = santa.merge(puzzles, [initial, candidate])
            best = santa.evaluate(puzzles, initial).score
            source = run_id
    run.record.update(recall=experience.window(rows), resumedFrom=source)
    return initial


def brief(run):
    rows = list(run.record["recall"])
    for h in run.record["history"]:
        for key in h["unique"]:
            rows.append(
                observation(run.view.runId, h["round"], key, h["plans"][key], h)
            )
    return experience.window(rows)
