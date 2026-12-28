"""Local browser-downloaded ZIP replay. Never grant an official API provenance."""

from __future__ import annotations

import io
import zipfile
import zlib
from pathlib import Path

from . import santa, santa_study
from .channels import digest

MAX_ARCHIVE = 32 * 1024 * 1024
_LIMITS = {
    "puzzles.csv": 4 << 20,
    "practice_puzzles.csv": 2 << 20,
    "sample_submission.csv": 32 << 20,
}


def replay(files: dict[str, bytes]) -> dict:
    if set(files) != santa_study.FILES:
        raise ValueError("请提供完整的 Santa 题集")
    practice = santa._puzzles(files["practice_puzzles.csv"], practice=True)
    scored = santa.evaluate(files["puzzles.csv"], files["sample_submission.csv"])
    return {
        "rows": scored.rows,
        "practice": len(practice),
        "score": scored.score,
        "hashes": {name: digest(data) for name, data in files.items()},
        "evaluator": santa.EVALUATOR,
    }


def replay_archive(data: bytes) -> dict:
    if not data or len(data) > MAX_ARCHIVE:
        raise ValueError("无效的文件大小")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if (
                len(archive.infolist()) != 3
                or set(archive.namelist()) != santa_study.FILES
            ):
                raise ValueError("ZIP 文件清单不匹配")
            files = {}
            for info in archive.infolist():
                limit = _LIMITS[info.filename]
                if (
                    not 0 < info.file_size <= limit
                    or info.compress_type
                    not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or info.flag_bits & 1
                ):
                    raise ValueError("不支持的压缩格式")
                with archive.open(info) as stream:
                    body = stream.read(limit + 1)
                if len(body) != info.file_size:
                    raise ValueError("文件长度不匹配")
                files[info.filename] = body
        return replay(files)
    except (
        zipfile.BadZipFile,
        RuntimeError,
        OSError,
        EOFError,
        zlib.error,
        ValueError,
    ) as exc:
        raise ValueError(
            "无法验证 Santa 2026 原始压缩包，请核对文件及比赛版本"
        ) from exc


def replay_directory(folder: Path) -> dict:
    return replay({name: (folder / name).read_bytes() for name in _LIMITS})
