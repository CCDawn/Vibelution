"""Frozen Santa inputs and independent candidate review. No remote writes."""

from __future__ import annotations

import tempfile
from dataclasses import asdict
from pathlib import Path

from core.infrastructure.canonical_json import sha256_hex
from core.infrastructure.file_lock import cross_process_file_lock

from . import competition, santa, study_store
from .channels import Candidate, digest, identity

# Kaggle competitions pages --competition santa-2026 --content, 2026-12-28.
# A changed calculator contract requires a new evaluator review.
_SPEC = {
    "evaluation": "18860ced4e46f97c5867088cdbac6c163670b9e4c44da4da1c9fd56990e917e7",
    "data-description": "b87e470b36bead3bcfdbb9bf08cf0e1d9a95708560c1c8d4dae2f20ee8e4745c",
}
FILES = {"puzzles.csv", "practice_puzzles.csv", "sample_submission.csv"}


def contract(snapshot: competition.Snapshot):
    # The signed-in browser can differ from the CLI used for public metadata.
    # Entry and quota are checked again on the *sending* channel.
    if (
        snapshot.slug != santa.SLUG
        or snapshot.deadline is None
        or not snapshot.pages.get("rules")
        or not snapshot.pages.get("timeline")
        or snapshot.dailyLimit != 100
        or snapshot.finalLimit != 2
        or any(
            digest(snapshot.pages.get(k, "").encode()) != v for k, v in _SPEC.items()
        )
    ):
        raise ValueError("Santa 评分或赛规资料缺失或有变化，需要重新复核")
    sizes = {f.name: f.size for f in snapshot.files}
    if (
        set(sizes) != FILES
        or len(snapshot.files) != len(FILES)
        or any(not 0 < n <= 64 * 1024 * 1024 for n in sizes.values())
    ):
        raise ValueError("官方文件清单不完整")
    return sha256_hex(
        {
            "slug": snapshot.slug,
            "spec": _SPEC,
            "rules": snapshot.pages["rules"],
            "deadline": snapshot.deadline.isoformat(),
            "evaluator": santa.EVALUATOR,
            "files": sorted((f.name, f.size, f.creationDate) for f in snapshot.files),
        }
    )


def acquire(folder: Path, snapshot, api, account: str):
    """Publish one complete private input directory or none at all."""
    key = contract(snapshot)
    state = api.probe(santa.SLUG)
    if state["entered"] is not True or identity(state["account"]) != identity(account):
        raise PermissionError("下载账号或报名状态不匹配")
    folder.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with cross_process_file_lock(folder, timeout=0):
        if folder.exists():
            raise FileExistsError("输入目录已存在，请复用已验证的输入")
        with tempfile.TemporaryDirectory(dir=folder.parent) as temp:
            root = Path(temp)
            hashes = {}
            for f in snapshot.files:
                data = api.download(santa.SLUG, f.name)
                if len(data) != f.size:
                    raise ValueError("下载文件大小不匹配")
                (root / f.name).write_bytes(data)
                hashes[f.name] = digest(data)
            sample = santa.evaluate(
                (root / "puzzles.csv").read_bytes(),
                (root / "sample_submission.csv").read_bytes(),
            )
            manifest = {
                "contract": key,
                "hashes": hashes,
                "account": identity(account),
                "sampleScore": sample.score,
                "source": "kaggle-api",
            }
            study_store.write(root / "manifest.json", manifest)
            root.rename(folder)
            return manifest


def review(folder: Path, snapshot, raw: bytes, account: str):
    info = study_store.read(folder / "manifest.json")
    key = contract(snapshot)
    if (
        info["contract"] != key
        or info["account"] != identity(account)
        or info["source"] != "kaggle-api"
    ):
        raise PermissionError("数据来源、赛规版本或账号已变化")
    puzzles = (folder / "puzzles.csv").read_bytes()
    if digest(puzzles) != info["hashes"]["puzzles.csv"]:
        raise ValueError("正式题集已变化")
    score = santa.evaluate(puzzles, raw)
    if score.score > info["sampleScore"]:
        raise ValueError("候选劣于官方样例")
    return Candidate(
        santa.SLUG,
        identity(account),
        score.csvSha256,
        sha256_hex({"contract": key, "puzzles": digest(puzzles)}),
        score.score,
        snapshot.deadline.isoformat(),
    )


def evaluate_files(
    puzzles_path: Path, candidates: list[Path], output: Path | None, practice: bool
):
    puzzles = puzzles_path.read_bytes()
    if not candidates or (len(candidates) > 1 and not output) or (practice and output):
        raise ValueError("仅正式题集允许合并，多个候选请指定新输出文件")
    if output:
        raw = santa.merge(puzzles, (p.read_bytes() for p in candidates))
    else:
        raw = candidates[0].read_bytes()
    score = (santa.evaluate_practice if practice else santa.evaluate)(puzzles, raw)
    if output:
        with output.open("xb") as stream:
            stream.write(raw)
    return {
        **asdict(score),
        "evaluator": santa.EVALUATOR,
        "puzzlesSha256": digest(puzzles),
        "source": "local",
        "practice": practice,
    }
