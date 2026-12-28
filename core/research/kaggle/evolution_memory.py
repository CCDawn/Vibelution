"""Distill repeated development evidence without transferring confirmation results."""

from __future__ import annotations

import hashlib
import heapq
import json
import math
import re
import stat
from collections import defaultdict
from itertools import chain
from pathlib import Path
from statistics import mean

from . import discovery_policy as features
from . import team_memory, team_policy
from .study_store import read


def distill(cards):
    """One vote per distinct intervention; multiple parent contexts share one vote."""
    buckets = defaultdict(lambda: defaultdict(dict))
    for card in cards:
        recipe = card["recipe"]
        for term in ["op:" + recipe[0], *("field:" + x for x in recipe[1:])]:
            buckets[term][features.identity(recipe)][card["ref"]] = card
    rules = []
    for term, groups in sorted(buckets.items()):
        if len(groups) < 2:
            continue
        effects = [
            mean(r["delta"] for r in records.values()) for records in groups.values()
        ]
        rows = [r for records in groups.values() for r in records.values()]
        positive = [r for r in rows if r["accepted"]]
        negative = [r for r in rows if not r["accepted"]]
        direction = (
            "mixed" if negative and positive else "extend" if positive else "challenge"
        )
        rules.append(
            {
                "term": term,
                "support": len(groups),
                "wins": sum(
                    any(r["accepted"] for r in records.values())
                    for records in groups.values()
                ),
                "shrunkGain": round(sum(effects) / (2 + len(effects)), 8),
                "direction": direction,
                "example": max(positive, key=lambda r: r["delta"])["ref"]
                if positive
                else None,
                "counterexample": min(negative, key=lambda r: r["delta"])["ref"]
                if negative
                else None,
            }
        )
    return rules


def roles(group):
    """Only independent panels carry role attribution. Ignore deterministic and shared copies."""
    evidence = {role: {} for role in team_policy.ROLES}
    for row in group["results"]:
        if row["arm"] not in ("team", "positive", "cold"):
            continue
        for i, event in enumerate(row["history"]):
            index = event["source"]
            if index == -1:
                continue
            if type(index) != int or not 0 <= index < len(team_policy.ROLES):
                raise ValueError("未知角色")
            role = team_policy.ROLES[index]
            if row["decisions"][index]["role"] != role:
                raise ValueError("角色归属不一致")
            key = tuple(features.identity(recipe) for recipe in event["path"])
            evidence[role].setdefault(
                key,
                {
                    "accepted": event["accepted"],
                    "delta": event["delta"],
                    "ref": f"{group['seed']}/{row['arm']}/{i}",
                },
            )
    return {role: list(records.values()) for role, records in evidence.items()}


def adapt(events):
    n = len(events)
    wins = sum(e["accepted"] for e in events)
    confidence = (wins + 1) / (n + 2)
    gain = sum(max(-0.0002, min(0.0002, e["delta"])) for e in events) / (n + 2)
    if n < 2:
        task = "probe"
    elif confidence <= 0.4:
        task = "repair"
    elif confidence >= 0.6 and gain > 0:
        task = "extend"
    else:
        task = "contrast"
    return {
        "task": task,
        "support": n,
        "wins": wins,
        "smoothedRate": round(confidence, 6),
        "shrunkGain": round(gain, 9),
    }


def prior(path, pin, base, splits):
    bank = team_memory.load(path, pin, base, splits)
    report = read(path)
    if report["protocol"]["version"] != "attrition-team-v1":
        raise ValueError("需要分角色的 P7 历史")
    result = {}
    for group in report["development"]:
        row = next(r for r in group["results"] if r["arm"] == "team")
        accepted = [r for r in row["history"] if r["accepted"]]
        winner = accepted[-1] if accepted else group["root"]
        if winner["path"] != row["selected"] or winner["auc"] != row["selectedOOF"]:
            raise ValueError("历史开发选择不一致")
        seed = group["seed"]
        result[seed] = {
            "parent": row["selected"],
            "baseline": winner["sha256"],
            "cards": bank[seed],
            "credits": roles(group),
        }
    return result


# Squares code-council memory. P7/P8 study memory above has a separate scope.
_SCOPE = (
    "teamId",
    "researchProjectId",
    "campaignId",
    "authorizedBy",
    "snapshotId",
    "scoringKey",
    "baseline",
)
_CHOICES = {"A": "method", "B": "engineer"}
_MEASURED = ("gain", "flat", "loss")
_TERMINAL = ("verified", "failed", "rejected")
_LIBRARY_LIMIT = 12
_ARCHIVE_LIMIT = 64
_ARCHIVE_BYTES = 2 * 1024 * 1024
_SOURCE_BYTES = 10_000
_CONTEXT_BYTES = 16_000


def _object(value):
    return value if isinstance(value, dict) else {}


def _rows(value, limit):
    return value[-limit:] if isinstance(value, list) else []


def _text(value, limit):
    if not isinstance(value, str):
        return ""
    return " ".join(value[:limit].encode("utf-8", errors="replace").decode().split())


def _targets(value):
    if not isinstance(value, list) or len(value) > 40:
        return []
    return list(dict.fromkeys(n for n in value if type(n) is int and 1 <= n <= 1000))


def _number(value):
    if type(value) is int and value.bit_length() > 1023:
        return None
    return value if type(value) in (float, int) and math.isfinite(value) else None


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _record(run_id, round_number, choice, proposal, program, result):
    source, digest = program.get("source"), program.get("sha256")
    targets = _targets(program.get("targets"))
    if (
        not isinstance(run_id, str)
        or not 1 <= len(run_id) <= 128
        or type(round_number) is not int
        or not 1 <= round_number <= 1000
        or not isinstance(source, str)
        or not 1 <= len(source) <= _SOURCE_BYTES
        or not _sha(digest)
        or not targets
    ):
        return None
    try:
        encoded = source.encode("utf-8")
    except UnicodeError:
        return None
    if len(encoded) > _SOURCE_BYTES or hashlib.sha256(encoded).hexdigest() != digest:
        return None

    status, outcome = result.get("status"), result.get("outcome")
    if status in ("failed", "rejected"):
        outcome = status
    if outcome not in (*_MEASURED, "failed", "rejected") or (
        status == "verified" and outcome not in _MEASURED
    ):
        return None
    score = _number(result.get("score")) if outcome in _MEASURED else None
    delta = _number(result.get("delta")) if outcome in _MEASURED else None
    if outcome in _MEASURED and (score is None or delta is None):
        return None
    diagnostic = _text(result.get("diagnostic"), 240) or _text(
        result.get("failure"), 240
    )
    record = {
        "runId": _text(run_id, 128),
        "round": round_number,
        "choice": choice,
        "route": _text(proposal.get("route"), 120) or "未知路线",
        "sha256": digest,
        "source": source,
        "targets": targets,
        "score": score,
        "outcome": outcome,
        "diagnostic": diagnostic,
        "delta": delta,
    }
    if _sha(parent := program.get("parent")):
        record["parent"] = parent
    if outcome in _MEASURED and isinstance(result.get("changed"), list):
        record["changed"] = _targets(result["changed"])
    return record


def _observed(row, *, settled):
    """Read terminal observations for an I3 or I4 round in either archive or batch."""
    fixed = _object(row.get("fixed"))
    if settled and fixed.get("outcome") not in (*_MEASURED, "failed"):
        return
    answers = _object(row.get("answers"))
    programs = _object(row.get("programs"))
    if "candidates" in row:
        candidates = _object(row.get("candidates"))
        results = {
            choice: _object(candidates.get(choice))
            for choice in _CHOICES
            if choice in candidates
        }
        if settled and any(r.get("status") not in _TERMINAL for r in results.values()):
            return
        results = {
            choice: result
            for choice, result in results.items()
            if result.get("status") in _TERMINAL
        }
    else:
        choice = _object(answers.get("lead")).get("choice")
        adaptive = _object(row.get("adaptive"))
        results = {choice: adaptive} if choice in ("A", "B") and adaptive else {}
    for choice, result in results.items():
        role = _CHOICES[choice]
        proposal = _object(answers.get(role))
        if not proposal and "candidates" not in row:
            proposal = row
        yield choice, proposal, _object(programs.get(role)), result


def _records(rounds, *, run_id=None, settled=True):
    for row in reversed(_rows(rounds, 12)):
        row = _object(row)
        for choice, proposal, program, result in _observed(row, settled=settled):
            record = _record(
                run_id if run_id is not None else row.get("runId", "current"),
                row.get("round"),
                choice,
                proposal,
                program,
                result,
            )
            if record is not None:
                yield record


def _archives(folder):
    archive = folder / "archive"
    if archive.is_symlink():
        return

    def recent_files():
        for path in archive.glob("*.json"):
            try:
                info = path.lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_size <= _ARCHIVE_BYTES:
                yield info.st_mtime_ns, path

    for _, path in heapq.nlargest(_ARCHIVE_LIMIT, recent_files()):
        try:
            with path.open("rb") as stream:
                data = stream.read(_ARCHIVE_BYTES + 1)
            if len(data) <= _ARCHIVE_BYTES:
                yield _object(json.loads(data))
        except (OSError, ValueError, RecursionError):
            continue


def _identity(item):
    return item["runId"], item["round"], item["choice"]


def library(state: dict, previous: dict, folder: Path) -> list[dict]:
    """Rebuild code history from scoped original observations, newest batch first."""
    state = _object(state)
    baseline = state.get("baseline")
    if (
        not isinstance(baseline, dict)
        or not 1 <= len(baseline) <= 3
        or any(type(v) not in (str, int, float, type(None)) for v in baseline.values())
        or any(not _text(state.get(key), 128) for key in _SCOPE[:-1])
    ):
        return []

    records = {}
    seen_runs = set()
    for batch in chain((_object(previous),), _archives(folder)):
        panel = _object(batch.get("council"))
        run_id = batch.get("runId")
        if (
            panel.get("mode") != "code"
            or not isinstance(run_id, str)
            or not 1 <= len(run_id) <= 128
            or run_id == state.get("runId")
            or run_id in seen_runs
            or any(batch.get(key) != state[key] for key in _SCOPE)
        ):
            continue
        seen_runs.add(run_id)
        for record in _records(panel.get("rounds"), run_id=run_id, settled=False):
            records.setdefault(_identity(record), record)

    items = list(records.values())
    gains = sorted(
        (item for item in items if item["outcome"] == "gain"),
        key=lambda item: item["delta"],
    )
    failures = [item for item in items if item["outcome"] in ("failed", "rejected")]
    # Reserve room for strong gains and recent failures, then fill by recency.
    keep = dict.fromkeys(
        _identity(item) for item in chain(gains[:6], failures[:3], items)
    )
    selected = set(list(keep)[:_LIBRARY_LIMIT])
    return [item for item in items if _identity(item) in selected]


def _history(entries):
    # Re-project persisted records to bound and verify every field sent to authors.
    if isinstance(entries, list):
        for raw in entries[:_LIBRARY_LIMIT]:
            item = _object(raw)
            choice = item.get("choice")
            if choice in ("A", "B"):
                record = _record(
                    item.get("runId"), item.get("round"), choice, item, item, item
                )
                if record is not None:
                    yield record


def _puzzle_pool(profile):
    profile = _object(profile)
    missing = set(_targets(profile.get("missingThrough36")))
    sides = _object(profile.get("sideOrGridThrough36"))
    historical = _object(profile.get("historicalQuestions"))
    neighbors = set(_targets(profile.get("sampleUpperIndices")))
    covered = set()
    room = {}
    for n in range(5, 1001):
        root = math.sqrt(n)
        if math.isqrt(n) ** 2 == n:
            continue
        summary = _object(historical.get(str(n), historical.get(n)))
        side = _number(sides.get(str(n), sides.get(n, summary.get("side"))))
        if summary.get("hasLayout") is False:
            missing.add(n)
        grid = math.ceil(root)
        if n in missing:
            side = grid
        if side is None or side > root + 1e-9:
            room[n] = (side if side is not None else grid) / root - 1
            if n not in missing and (
                n in neighbors or (side is not None and side < grid)
            ):
                covered.add(n)
    order = sorted(
        room,
        key=lambda n: (
            n not in covered,
            n not in missing,
            n > 36,
            n < 5 or n - math.isqrt(n) ** 2 != 1,
            -room[n],
        ),
    )
    return room, order, missing, covered, neighbors


def strategy(library: list[dict], rounds: list[dict], profile: dict) -> dict[str, str]:
    """Allocate one geometric exploitation task and a disjoint exploration task."""
    local = list(_records(rounds))
    evidence = [*local, *_history(library)]
    room, order, missing, covered, neighbors = _puzzle_pool(profile)
    if not order:
        return {
            "method": "复核边长与面积下界，确认是否还有可改善的题。",
            "engineer": "复核已知构型和计分，寻找可验证的改题线索。",
        }
    by_puzzle = defaultdict(list)
    for item in evidence:
        targets = (
            item.get("changed", []) if item["outcome"] == "gain" else item["targets"]
        )
        for n in targets:
            if n in room and item["outcome"] != "rejected":
                by_puzzle[n].append(item)

    def stalled(n):
        records = by_puzzle[n]
        return (
            bool(records and records[0]["outcome"] != "gain"),
            sum(item["outcome"] != "gain" for item in records),
        )

    promising = [
        (n, best)
        for n, records in by_puzzle.items()
        if (
            best := min(
                (item for item in records if item["outcome"] == "gain"),
                key=lambda item: item["delta"],
                default=None,
            )
        )
        is not None
    ]
    if promising:
        target, best = min(
            promising, key=lambda pair: (stalled(pair[0]), pair[1]["delta"])
        )
        method = f"开采 n={target}，沿 {best['route'][:36]} 的有效构型微调接触角与边界，复查间隙与边长。"
        if any(item["outcome"] != "gain" for item in by_puzzle[target]):
            method += "同题改善与停滞并存，只复验一个有效操作。"
    else:
        target = min(order, key=lambda n: (n not in covered, stalled(n)))
        if target in covered:
            method = f"聚焦 n={target}，沿现有斜构型小幅调整接触角或压缩边界，保留合法起点并复算边长。"
        else:
            method = (
                f"聚焦 n={target}，枚举角部或斜带的少量参数，先产出可行构型并验证边长。"
            )

    last = next((item for item in evidence if item["choice"] == "B"), None)
    switching = last and last["outcome"] != "gain"
    exclude = {target, *(last["targets"] if switching else ())}
    explore = min(
        (n for n in order if n not in exclude),
        key=lambda n: (n not in covered, stalled(n), n not in neighbors),
        default=None,
    )
    if explore is None:
        return {"method": method, "engineer": "复核计分与构型，寻找新的可改善题。"}
    if explore in neighbors and explore in covered:
        direction = (
            f"利用与 n={explore - 1} 同边长的现有布局，搬移边界块后重排接触并试压缩"
        )
    elif explore in missing:
        direction = "从网格空位重排构造缺题，先测可行性再做局部压缩"
    else:
        direction = "试相邻题删块迁移或对称重排，筛选合法布局后再压缩"
    if switching:
        direction += "，前次未改善，本轮换题"
        if last["outcome"] == "failed":
            direction += "并先做小样自检，限制搜索时间"
    return {"method": method, "engineer": f"探索 n={explore}，{direction}。"}


def context(library: list[dict], rounds: list[dict], role: str) -> list[dict]:
    """Keep one complete historical solver and compact feedback from both arms."""
    local = list(_records(rounds))
    records = list(
        {_identity(item): item for item in chain(local, _history(library))}.values()
    )
    source_choices = sorted(
        (item for item in records if item["outcome"] != "rejected"),
        key=lambda item: (
            role in _CHOICES.values() and _CHOICES[item["choice"]] != role,
            item["outcome"] != "gain",
            item["delta"] if item["outcome"] == "gain" else 0,
        ),
    )
    latest = [
        result
        for choice in _CHOICES
        if (
            result := next(
                (
                    item
                    for item in records
                    if item["choice"] == choice and item["outcome"] != "rejected"
                ),
                None,
            )
        )
        is not None
    ]
    ordered = {_identity(item): item for item in chain(latest, records)}
    packed = [
        {**item, "source": "", "diagnostic": item["diagnostic"][:120]}
        for item in list(ordered.values())[:6]
    ]
    for full in source_choices:
        full_key = _identity(full)
        for count in range(len(packed), max(1, len(latest)) - 1, -1):
            candidate = [
                {**item, "source": full["source"]}
                if _identity(item) == full_key
                else item
                for item in packed[:count]
            ]
            if all(_identity(item) != full_key for item in candidate):
                candidate.append({**full, "diagnostic": full["diagnostic"][:120]})
            rendered = json.dumps(candidate, ensure_ascii=False, allow_nan=False)
            # The prompt renderer escapes angle brackets after JSON serialization.
            size = len(rendered.encode("utf-8")) + 5 * (
                rendered.count("<") + rendered.count(">")
            )
            if size < _CONTEXT_BYTES:
                return candidate
    return packed
