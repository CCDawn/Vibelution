"""Operator-scoped server browser. No profile contents or debugging endpoints."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from core.research.kaggle import competition, santa_archive
from core.research.kaggle.api_channel import ApiChannel, ApiUnavailable
from scripts.windowless_subprocess import no_window_subprocess_kwargs


class BrowserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["inspect", "rules", "data", "takeover", "probe"]
    mode: Literal["existing", "competition", "guest"] = "existing"
    url: str = Field(min_length=1, max_length=2048)
    account: str = Field(default="", pattern=r"^(?:[a-zA-Z0-9_][a-zA-Z0-9_-]{0,49})?$")


class BrowserReport(BaseModel):
    slug: str
    profile: Literal["unavailable", "ready", "running"]
    page: Literal["unknown", "login", "competition", "ambiguous", "opening"]
    api: Literal["missing", "unchecked", "unknown", "match", "mismatch"]
    entered: bool | None = None


def _native(profile: Path):
    """Only identify a unique local profile window. Never expose other titles."""
    if (
        not sys.platform.startswith("linux")
        or not profile.is_dir()
        or not os.environ.get("DISPLAY")
    ):
        return "unavailable", "unknown", None
    try:
        rows = (
            subprocess.run(
                ["/usr/bin/wmctrl", "-lpx"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=3,
                check=True,
            )
            .stdout.decode(errors="replace")
            .splitlines()
        )
    except (OSError, subprocess.SubprocessError):
        return "unavailable", "unknown", None
    marker = f"google-chrome ({profile}).VibelutionDawn "
    found = False
    matches = []
    for row in rows:
        fields = row.split(None, 3)
        if len(fields) != 4 or not fields[3].startswith(marker):
            continue
        xid, _, pid, rest = fields
        if not xid.startswith("0x") or not pid.isdecimal():
            continue
        try:
            proc = Path("/proc") / pid
            if (
                proc.stat().st_uid != os.getuid()
                or (proc / "exe").resolve().name != "chrome"
            ):
                continue
        except OSError:
            continue
        found = True
        title = rest[len(marker) :].lstrip().partition(" ")[2]
        if title == "Login or Register | Kaggle - Google Chrome":
            matches.append(("login", xid))
        elif title.endswith(" | Kaggle - Google Chrome"):
            matches.append(("competition", xid))
    if len(matches) == 1:
        return "running", *matches[0]
    return (
        ("running" if found else "ready"),
        ("ambiguous" if matches else "unknown"),
        None,
    )


def _open(profile: Path, slug: str, section: str, *, guest: bool, reuse_window: bool):
    url = f"https://www.kaggle.com/competitions/{slug}/{section}"
    # Chrome forwards this to its existing single-instance owner when present.
    subprocess.Popen(
        [
            "/usr/bin/google-chrome",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={profile}",
            "--class=VibelutionDawn",
            "--force-renderer-accessibility=complete",
            *(["--guest"] if guest else []),
            "--new-tab" if reuse_window else "--new-window",
            url,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        **no_window_subprocess_kwargs(),
    )


def inspect_browser(payload: BrowserRequest) -> BrowserReport:
    slug = competition.parse_link(payload.url)
    base = Path.home() / ".local/share/vibelution-server"
    profile = base / "dawn-chrome"
    if payload.mode != "existing":
        profile = base / f"{payload.mode}-{slug}"
        if (
            payload.action in {"rules", "data"}
            and sys.platform.startswith("linux")
            and os.environ.get("DISPLAY")
        ):
            profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    if profile.is_symlink():
        raise ValueError("浏览器资料目录不符合要求")
    status, page, xid = _native(profile)
    report = BrowserReport(
        slug=slug,
        profile=status,
        page=page,
        api="unchecked" if shutil.which("kaggle") else "missing",
    )
    if payload.action == "probe":
        if slug not in competition.SUPPORTED or not payload.account:
            raise ValueError("选择支持的比赛并填写预期账号")
        if report.api == "missing":
            return report
        try:
            observed = ApiChannel("local").probe(slug)
        except ApiUnavailable:
            report.api = "unknown"
            return report
        if observed["account"].casefold() == payload.account.casefold():
            report.api = "match"
            report.entered = observed["entered"]
        else:
            report.api = "mismatch"
    elif payload.action == "takeover":
        if not xid:
            raise ValueError("请在服务器桌面选择唯一的 Kaggle 窗口")
        try:
            subprocess.run(
                ["/usr/bin/wmctrl", "-ia", xid],
                timeout=3,
                check=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except subprocess.SubprocessError:
            raise ValueError("无法定位选中的浏览器窗口") from None
    elif payload.action in {"rules", "data"}:
        if status == "unavailable":
            raise ValueError("未找到服务器现有的 Vibelution Chrome 资料或桌面")
        if page == "ambiguous":
            raise ValueError("请在服务器桌面选择唯一的 Kaggle 窗口")
        _open(
            profile,
            slug,
            payload.action,
            guest=payload.mode == "guest",
            reuse_window=bool(xid),
        )
        report.page = "opening"
    return report


class ReplayReport(BaseModel):
    source: Literal["browser-file", "kaggle-api"]
    rows: int
    practice: int
    score: int
    hashes: dict[str, str]
    evaluator: str


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    account: str = Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_-]{0,49}$")


def download_and_verify(account: str) -> ReplayReport:
    from core.research.kaggle import reader, santa_study
    from core.research.kaggle.channels import identity
    from vibelution_storage import resolve_project_runtime_home

    api = ApiChannel("local")
    try:
        observed = api.probe(competition.SANTA)
        if not observed["entered"] or identity(observed["account"]) != identity(
            account
        ):
            raise PermissionError("command_forbidden")
        snapshot = reader.fetch_snapshot(competition.SANTA, profile="local")
        root = resolve_project_runtime_home(Path(__file__).resolve().parents[5])
        folder = (
            root
            / "kaggle-inputs"
            / competition.SANTA
            / identity(account)
            / santa_study.contract(snapshot)
        )
        manifest = santa_study.acquire(folder, snapshot, api, account)
        result = santa_archive.replay_directory(folder)
        if result["hashes"] != manifest["hashes"]:
            raise ValueError("文件发生变化")
        return ReplayReport(source="kaggle-api", **result)
    except PermissionError:
        raise
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        raise ValueError("请复核服务器账号、报名、官方资料及下载完整性") from exc


class WatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    # A first request records the current file version without reading it.
    previous: str | None = Field(default=None, pattern=r"^(?:missing|[0-9a-f]{64})$")


class WatchReport(BaseModel):
    version: str
    replay: ReplayReport | None = None


def watch_download(payload: WatchRequest) -> WatchReport:
    """Only read a new, completed, operator-owned Santa ZIP. No directory listing."""
    from core.research.kaggle.channels import digest

    if not sys.platform.startswith("linux"):
        raise ValueError("仅支持本机 Linux 浏览器下载")
    path = Path.home() / "Downloads" / "santa-2026.zip"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return WatchReport(version="missing")
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
        ):
            raise ValueError("下载文件类型不匹配")
        version = digest(str((info.st_ino, info.st_size, info.st_ctime_ns)).encode())
        if payload.previous is None or payload.previous == version:
            return WatchReport(version=version)
        if not 0 < info.st_size <= santa_archive.MAX_ARCHIVE:
            raise ValueError("文件大小不匹配")
        data = stream.read(santa_archive.MAX_ARCHIVE + 1)
        if os.fstat(fd).st_ctime_ns != info.st_ctime_ns or len(data) != info.st_size:
            raise ValueError("下载文件已变化")
    return WatchReport(
        version=version,
        replay=ReplayReport(
            source="browser-file", **santa_archive.replay_archive(data)
        ),
    )
