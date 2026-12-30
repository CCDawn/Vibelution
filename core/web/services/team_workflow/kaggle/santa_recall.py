"""Rebuild the brief from verified, same-contract results. Never load old conversations."""

import json
import re

from core.research.autonomy import experience, novelty
from core.research.kaggle import (
    santa,
    santa_authored,
    santa_joint,
    santa_protocol,
    santa_trials,
    study_store,
)
from core.research.kaggle.channels import digest

from . import santa_data, santa_lab, santa_resume


def _file(path, limit):
    santa_data._unlinked(path)
    if not path.is_file() or path.stat().st_size > limit:
        raise ValueError("invalid research artifact")
    return path


def public_start(run, puzzles, initial):
    """An operator-provisioned data file, never code or a URL supplied by a model."""
    key = digest(puzzles)
    path = run.home / f"public-{key}.json"
    santa_data._unlinked(path)
    if not path.exists():
        return initial
    meta = study_store.read(_file(path, 16384))
    if not isinstance(meta, dict) or any(
        meta.get(k) != run.record[k]
        for k in ("scope", "owner", "snapshotId", "sourceId", "evaluator")
    ):
        raise ValueError("公开对照与当前比赛不匹配")
    if (
        meta.get("puzzles") != key
        or not re.fullmatch("[0-9a-f]{64}", meta.get("sha256", ""))
        or not re.fullmatch(
            r"[a-z0-9_-]+/[a-z0-9_-]+/versions/[0-9]+", meta.get("dataset", "")
        )
        or not meta.get("license")
    ):
        raise ValueError("公开对照缺少有效来源")
    csv = _file(run.home / f"public-{meta['sha256']}.csv", 64 << 20).read_bytes()
    if digest(csv) != meta["sha256"]:
        raise ValueError("公开对照摘要不匹配")
    evaluation = santa.evaluate(puzzles, csv)
    if evaluation.score != meta.get("steps"):
        raise ValueError("公开对照复算不一致")
    result = santa.merge(puzzles, [csv, initial])
    run.view.publicSteps = evaluation.score
    run.record["publicReference"] = meta
    return result


def value_bank(run, puzzles):
    """A local manifest ties the selected subset to one fully replayed control."""
    reference = run.record.get("publicReference")
    if not reference:
        return None
    path = run.home / f"public-values-{digest(puzzles)}.json"
    santa_data._unlinked(path)
    if not path.exists():
        return None
    data = study_store.read(_file(path, 4 << 20))
    if (
        not isinstance(data, dict)
        or data.get("reference") != reference
        or not santa_joint.available()
    ):
        raise ValueError("多解实验缺少匹配的公开对照或运行环境")
    sources = data.get("sources")
    if (
        not isinstance(sources, list)
        or not 1 <= len(sources) <= 32
        or any(
            not isinstance(src, dict)
            or not re.fullmatch("[a-f0-9]{64}", str(src.get("sha256")))
            or not re.fullmatch(
                r"[a-z0-9_-]+/[a-z0-9_-]+/versions/[0-9]+", str(src.get("dataset"))
            )
            or not src.get("license")
            for src in sources
        )
        or len({s["sha256"] for s in sources}) != len(sources)
    ):
        raise ValueError("多解实验来源无效")
    santa_joint.validate_bank(santa._puzzles(puzzles, practice=False), data.get("rows"))
    return data


def _prior(run, folder, puzzles, prior_lessons=None):
    old = study_store.read(_file(folder / "run.json", 2 << 20))
    if not isinstance(old, dict) or any(
        old[key] != run.record[key]
        for key in ("scope", "owner", "snapshotId", "sourceId", "evaluator")
    ):
        return None
    if (old.get("director") or {}).get("blind"):
        return None
    view = old["view"]
    if (
        view["status"] not in ("completed", "failed")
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

    if view["status"] == "failed":
        if prior_lessons is not None and all(
            old.get(k) == run.record.get(k) for k in ("publicReference", "valueBank")
        ):
            prior_lessons[:0] = santa_lab.evidence(old, failed_only=True)
        return None
    history = old["history"]
    if not 1 <= len(history) <= run.view.roundLimit:
        return None
    if any(old.get(k) != run.record.get(k) for k in ("publicReference", "valueBank")):
        # Different controls: accept only fully replayed programs, not old decisions.
        final = artifact(f"best-{len(history)}.csv")
        score = santa.evaluate(puzzles, final).score
        if score != view["best"]:
            return None
        return None, score, final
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
            if recipe.get("strategy") == "authored":
                design = h["design"]
                source = artifact(f"algorithm-{design['call']}.txt")
                if digest(source) != design["sha256"] or (
                    design.get("language") != "cpp20"
                    and santa_authored.canonical(source.decode())[1] != design["shape"]
                ):
                    return None
                if (
                    design.get("engine")
                    and key == "A"
                    and digest(artifact("control.cpp")) != design["controlSha256"]
                ):
                    return None
                stats["design"] = design
            rows.append(observation(folder.name, n, key, recipe, stats))
    if stats["best"] != view["best"]:
        return None
    if prior_lessons is not None:
        prior_lessons[:0] = santa_lab.evidence(old)
    return rows, stats["best"], sample


def observation(run_id, n, key, plan, stats):
    row = {
        "source": run_id,
        "round": n,
        "arm": key,
        "plan": plan,
        "gain": stats["before"] - stats[key.lower()],
        "unique": stats["unique"][key],
    }
    if plan.get("strategy") == "authored":
        design = stats["design"]
        row["algorithm"] = {
            k: design[k] for k in ("mechanism", "note", "sha256", "shape")
        }
        if design.get("engine") and key == "A":
            row["algorithm"].update(
                mechanism=design["engine"],
                note="公开原版",
                sha256=design["controlSha256"],
                shape=design["controlSha256"],
            )
        row["algorithm"]["saved"] = (
            row["gain"] if design.get("engine") else stats["before"] - stats["best"]
        )
    return row


def _window(run, rows):
    if not (run.record.get("director") or {}).get("netSearch"):
        return experience.window(rows)
    # Preserve each measured arm once, so a global top-k cannot reopen a failed pair.
    latest = {}
    for row in rows:
        key = row["plan"].get("strategy")
        if key in santa_joint.EXCHANGES:
            latest.pop(key, None)
            latest[key] = row
    recent = []
    if run.record["director"].get("authoring"):
        recent = [row for row in rows if row.get("algorithm")][-12:]
    return list(latest.values()) + recent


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
    # Only four verified runs can supply a program. In net search older
    # replays may still disqualify failed directions. Never trust cached
    # observations without checking the original program and both arms.
    verified = []
    missing = (
        set(santa_joint.EXCHANGES)
        if (run.record.get("director") or {}).get("netSearch")
        else set()
    )
    older = []
    lessons = [] if (run.record.get("director") or {}).get("authoring") else None
    for _, folder in sorted(folders, reverse=True)[:12]:
        run.check()
        try:
            prior = (
                _prior(run, folder, puzzles)
                if lessons is None
                else _prior(run, folder, puzzles, lessons)
            )
        except (OSError, ValueError, KeyError, IndexError, TypeError, RecursionError):
            continue
        if prior:
            prior_rows = prior[0] or []
            if len(verified) < 4:
                verified.append((folder.name, prior))
            else:
                older.append(
                    [x for x in prior_rows if x["plan"].get("strategy") in missing]
                )
            if missing:
                missing.difference_update(x["plan"].get("strategy") for x in prior_rows)
            if len(verified) == 4 and not missing:
                break
    for group in reversed(older):
        rows.extend(group)
    for run_id, (prior_rows, score, candidate) in reversed(verified):
        # A new public baseline changes the gains. Keep verified solutions,
        # but never carry over claims about their marginal value.
        if prior_rows is not None:
            rows.extend(prior_rows)
        if score < best or prior_rows is None:
            merged = santa.merge(puzzles, [initial, candidate])
            measured = santa.evaluate(puzzles, merged).score
            if measured < best:
                initial, best, source = merged, measured, run_id
    # The memory window bounds prompt cost, never the lifetime of a better result.
    if getattr(getattr(run, "view", None), "source", None) == "dataset":
        run.check()
        saved = santa_resume.best(run.home, run.record, digest(puzzles), below=best)
        if saved:
            score, path, checksum = saved
            candidate = _file(path, 64 << 20).read_bytes()
            if digest(candidate) != checksum:
                raise ValueError("历史最佳文件已改变")
            initial = santa.merge(puzzles, [initial, candidate])
            if santa.evaluate(puzzles, initial).score > score:
                raise ValueError("历史最佳复算不一致")
            source = path.parent.name
    if lessons is not None:
        run.record["priorLessons"] = novelty.lessons(lessons)
    run.record.update(recall=_window(run, rows), resumedFrom=source)
    return initial


def brief(run):
    rows = list(run.record["recall"])
    for h in run.record["history"]:
        for key in h["unique"]:
            rows.append(
                observation(run.view.runId, h["round"], key, h["plans"][key], h)
            )
    return _window(run, rows)
