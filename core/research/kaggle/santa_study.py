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


def _verified_inputs(folder: Path, snapshot, key: str, account_hash: str):
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("输入目录不完整")
    manifest_path = folder / "manifest.json"
    if (
        manifest_path.is_symlink()
        or not manifest_path.is_file()
        or manifest_path.stat().st_size > 4096
    ):
        raise ValueError("输入清单无效")
    info = study_store.read(manifest_path)
    if (
        info["contract"] != key
        or info["account"] != account_hash
        or info["source"] != "kaggle-api"
    ):
        raise PermissionError("数据来源、赛规版本或账号已变化")
    hashes = info["hashes"]
    if not isinstance(hashes, dict) or set(hashes) != FILES:
        raise ValueError("输入清单无效")

    scored = {}
    for file in snapshot.files:
        path = folder / file.name
        if path.is_symlink() or not path.is_file() or path.stat().st_size != file.size:
            raise ValueError("输入文件大小不匹配")
        with path.open("rb") as stream:
            data = stream.read(file.size + 1)
        if len(data) != file.size or digest(data) != hashes[file.name]:
            raise ValueError("输入文件摘要不匹配")
        if file.name != "practice_puzzles.csv":
            scored[file.name] = data
    puzzles = scored["puzzles.csv"]
    sample = santa.evaluate(puzzles, scored["sample_submission.csv"])
    if type(info["sampleScore"]) is not int or sample.score != info["sampleScore"]:
        raise ValueError("官方样例评分不匹配")
    return info, puzzles


def acquire(folder: Path, snapshot, api, account: str):
    """Publish one complete private input directory or reuse it after verification."""
    key = contract(snapshot)
    account_hash = identity(account)
    folder.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with cross_process_file_lock(folder, timeout=0):
        if folder.is_symlink() or folder.exists():
            manifest, _ = _verified_inputs(folder, snapshot, key, account_hash)
            return manifest
        state = api.probe(santa.SLUG)
        if state["entered"] is not True or identity(state["account"]) != account_hash:
            raise PermissionError("下载账号或报名状态不匹配")
        with tempfile.TemporaryDirectory(dir=folder.parent) as temp:
            root = Path(temp)
            hashes = {}
            for f in snapshot.files:
                data = api.download(santa.SLUG, f.name, account=account)
                if not isinstance(data, bytes) or len(data) != f.size:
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
                "account": account_hash,
                "sampleScore": sample.score,
                "source": "kaggle-api",
            }
            study_store.write(root / "manifest.json", manifest)
            root.rename(folder)
            return manifest


def review(folder: Path, snapshot, raw: bytes, account: str):
    key = contract(snapshot)
    account_hash = identity(account)
    info, puzzles = _verified_inputs(folder, snapshot, key, account_hash)
    score = santa.evaluate(puzzles, raw)
    if score.score > info["sampleScore"]:
        raise ValueError("候选劣于官方样例")
    return Candidate(
        santa.SLUG,
        account_hash,
        score.csvSha256,
        sha256_hex({"contract": key, "puzzles": info["hashes"]["puzzles.csv"]}),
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
