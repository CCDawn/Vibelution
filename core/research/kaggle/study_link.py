"""Link-to-experiment CLI. No account writes and no test labels or submissions."""

from __future__ import annotations

import argparse
import base64
import io
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from core.infrastructure.file_lock import cross_process_file_lock
from scripts.windowless_subprocess import no_window_subprocess_kwargs

from . import attrition, competition, reader, study, study_download
from .study_store import read, write


def download():
    profile = os.environ.get("VIBELUTION_KAGGLE_READER", "local")
    if profile == "laptop":
        args = [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
            "laptop",
            r'& (Join-Path $env:APPDATA "uv\tools\kaggle\Scripts\python.exe") -I -; exit $LASTEXITCODE',
        ]
    elif profile == "local" and (cli := shutil.which("kaggle")):
        args = [str(Path(cli).resolve().with_name("python")), "-I", "-"]
    else:
        raise RuntimeError("未配置 Kaggle 只读端")
    try:
        result = subprocess.run(
            args,
            input=Path(study_download.__file__).read_bytes(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=240,
            check=True,
            **no_window_subprocess_kwargs(),
        )
        if len(result.stdout) > 270_000_000:
            raise ValueError
        return base64.b64decode(result.stdout.strip(), validate=True)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise RuntimeError("官方训练集下载失败，请核对参赛状态和读取端") from None


def _fetch(folder):
    snapshot = reader.fetch_snapshot(competition.ATTRITION)
    if snapshot.userHasEntered is not True:
        raise PermissionError("官方账号尚未确认报名，未下载或调用模型")
    sizes = [f.size for f in snapshot.files if f.name == "train.csv"]
    if (
        snapshot.slug != study_download.SLUG
        or not {"rules", "evaluation", "data-description"} <= snapshot.pages.keys()
        or len(sizes) != 1
        or not 0 < sizes[0] <= 200_000_000
    ):
        raise ValueError("训练数据或评测快照不完整")
    payload = download()
    if payload.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(payload)) as z:
            if (
                z.namelist() != ["train.csv"]
                or z.getinfo("train.csv").file_size != sizes[0]
            ):
                raise ValueError("训练压缩包不符合快照约束")
            payload = z.read("train.csv")
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        path = Path(tmp) / "train.csv"
        path.write_bytes(payload)
        path.chmod(0o600)
        frame = attrition.load(path, snapshot, "official")
        write(
            Path(tmp) / "manifest.json",
            {"snapshot": snapshot.model_dump(mode="json"), "sha256": frame.digest},
        )
        Path(tmp).rename(folder)
    return frame, snapshot


def prepare(link, folder):
    if competition.parse_link(link) != competition.ATTRITION:
        raise ValueError("此实验协议只适用于员工流失预测赛")
    folder.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with cross_process_file_lock(folder, timeout=0):
        if not folder.exists():
            return _fetch(folder)
        doc = read(folder / "manifest.json")
        snapshot = competition.Snapshot.model_validate(doc["snapshot"])
        frame = attrition.load(folder / "train.csv", snapshot, "official")
        if frame.digest != doc["sha256"]:
            raise ValueError("官方训练集已变动")
        return frame, snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    frame, snapshot = prepare(args.url, args.output / "inputs")
    print(study.run(frame, snapshot, "official", args.output / "official")["arms"])


if __name__ == "__main__":
    main()
