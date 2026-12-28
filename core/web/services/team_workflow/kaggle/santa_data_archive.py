"""Bounded, read-only access to the server's Santa download."""

from __future__ import annotations

import io
import os
import stat
import sys
import time
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from core.research.kaggle import santa_archive
from core.research.kaggle.channels import digest

_FILENAME = "santa-2026.zip"
_QUIET_NS = 1_000_000_000


class DownloadChanged(Exception):
    """A download has not settled or changed after the operator selected it."""


def _downloads() -> Path:
    return Path.home() / "Downloads"


@contextmanager
def _download():
    if not sys.platform.startswith("linux"):
        raise ValueError("仅支持 Linux 服务器上的 Santa 下载文件")
    directory = os.open(_downloads(), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("下载目录所有者或权限不匹配")
        fd = os.open(
            _FILENAME,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory,
        )
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            yield stream, info, directory
    finally:
        os.close(directory)


@dataclass(frozen=True, slots=True)
class Version:
    content: str
    revision: str


def _version(info: os.stat_result) -> Version:
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
        or info.st_mode & 0o022
    ):
        raise ValueError("Santa 下载文件所有者、类型或权限不匹配")
    parts = (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
    )
    return Version(
        content=digest(str(parts).encode()),
        revision=digest(str((*parts, info.st_ctime_ns)).encode()),
    )


def current_version() -> Version | None:
    try:
        with _download() as (_, info, _):
            return _version(info)
    except FileNotFoundError:
        return None


def read_version(version: Version, *, settled: bool) -> bytes:
    with _download() as (stream, info, directory):
        if _version(info) != version or (
            settled and time.time_ns() - info.st_ctime_ns < _QUIET_NS
        ):
            raise DownloadChanged()
        if not 0 < info.st_size <= santa_archive.MAX_ARCHIVE:
            raise ValueError("Santa ZIP 文件大小不匹配")
        data = stream.read(santa_archive.MAX_ARCHIVE + 1)
        if (
            len(data) != info.st_size
            or _version(os.fstat(stream.fileno())) != version
            or _version(os.stat(_FILENAME, dir_fd=directory, follow_symlinks=False))
            != version
        ):
            raise DownloadChanged()
        return data


def validate(data: bytes, *, expected_sizes: dict[str, int]) -> dict:
    """Reuse the Santa archive replay and compare any observed file manifest."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if any(
                stat.S_IFMT(info.external_attr >> 16) not in {0, stat.S_IFREG}
                for info in members
            ):
                raise ValueError("Santa ZIP 只允许普通文件条目")
            if (
                expected_sizes
                and {info.filename: info.file_size for info in members}
                != expected_sizes
            ):
                raise ValueError("Santa ZIP 与已知比赛文件清单不匹配")
    except zipfile.BadZipFile as exc:
        raise ValueError("Santa ZIP 格式不匹配") from exc
    return santa_archive.replay_archive(data)
