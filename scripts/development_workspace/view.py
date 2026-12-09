"""Generate the local, offline development workspace index."""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from urllib.parse import quote

from .sync import DENIED_NAMES, atomic_write

PROJECTS = "项目"
MEMORY = "记忆"
PROGRESS = "进度"
CONFLICTS = "冲突"
HISTORY = "历史"
DOCUMENT_TYPES = {".html", ".md", ".json", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".css", ".js"}
PROGRESS_STATUS = {
    "todo": "待办",
    "planned": "计划中",
    "pending": "待处理",
    "queued": "排队中",
    "running": "进行中",
    "in_progress": "进行中",
    "blocked": "受阻",
    "paused": "已暂停",
    "review": "待审核",
    "ready": "待审核",
    "done": "已完成",
    "completed": "已完成",
    "cancelled": "已取消",
}
SYNC_RECOVERY = {
    "PATH_CASE_COLLISION": (
        "文件或目录名称发生大小写冲突。请为不同文件使用不同名称。"
        "只改大小写时，先改成不同的临时名称并同步成功，再改成目标名称。"
    ),
    "GIT_IDENTITY_REQUIRED": "请为本机 Git 配置 user.name 和 user.email，再重试同步。",
    "UNSUPPORTED_PATH": "请检查资料的文件名、目录和后缀，改为两端都支持的名称与格式后重试。",
    "FILE_TOO_LARGE": "请缩小文件，或将大文件移出共享资料目录后重试。",
}
MAX_JSON_BYTES = 2 * 1024 * 1024
STALE_SECONDS = 90


def _file_info(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        return None
    return info


def _children(directory: Path) -> list[tuple[Path, os.stat_result]]:
    entries = []
    try:
        for path in directory.iterdir():
            if path.name.startswith(".") or path.name.split(".", 1)[0].casefold() in DENIED_NAMES:
                continue
            info = _file_info(path)
            if info is not None:
                entries.append((path, info))
    except OSError:
        return []
    return sorted(entries, key=lambda item: (item[0].name.casefold(), item[0].name))


def _directory(root: Path, name: str) -> Path | None:
    path = root / name
    info = _file_info(path)
    return path if info is not None and stat.S_ISDIR(info.st_mode) else None


def _files(directory: Path, suffixes: set[str]) -> list[tuple[Path, os.stat_result]]:
    files = []
    pending = [directory]
    while pending:
        for path, info in _children(pending.pop()):
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif stat.S_ISREG(info.st_mode) and path.suffix.lower() in suffixes:
                files.append((path, info))
    return sorted(files, key=lambda item: (item[0].as_posix().casefold(), item[0].as_posix()))


def _read_json(path: Path) -> dict:
    info = _file_info(path)
    if info is None or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_JSON_BYTES:
        return {}
    try:
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
                return {}
            data = stream.read(MAX_JSON_BYTES + 1)
        value = json.loads(data.decode("utf-8-sig")) if len(data) <= MAX_JSON_BYTES else None
    except (OSError, ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _clean_text(value: object) -> str:
    if not isinstance(value, str) or "\x00" in value:
        return ""
    # POSIX filenames and unpaired JSON surrogates may be invalid HTML Unicode.
    return value.encode("utf-8", errors="replace").decode("utf-8").strip()


def _text(record: dict, field: str) -> str:
    return _clean_text(record.get(field))


def _safe_file(root: Path, value: str, scopes: set[str]) -> Path | None:
    parts = value.replace("\\", "/").split("/")
    if len(parts) < 2 or parts[0] not in scopes:
        return None
    current = root
    for index, part in enumerate(parts):
        if not part or part.startswith(".") or ":" in part or "\x00" in part:
            return None
        if part.split(".", 1)[0].casefold() in DENIED_NAMES:
            return None
        current = current / part
        info = _file_info(current)
        if info is None:
            return None
        if index == len(parts) - 1:
            return current if stat.S_ISREG(info.st_mode) and current.suffix.lower() in DOCUMENT_TYPES else None
        if not stat.S_ISDIR(info.st_mode):
            return None
    return None


def _link(root: Path, path: Path, label: str) -> str:
    href = "./" + "/".join(quote(os.fsencode(part), safe="") for part in path.relative_to(root).parts)
    if path.suffix.lower() in {".svg", ".css", ".js"}:
        attributes = ' download'
    else:
        attributes = ' target="_blank" rel="noopener noreferrer"'
    return f'<a href="{href}"{attributes}>{escape(label, quote=True)}</a>'


def _label(path: Path, relative_to: Path) -> str:
    return path.relative_to(relative_to).as_posix().encode("utf-8", errors="replace").decode("utf-8")


def _list(items: list[str], empty: str) -> str:
    if not items:
        return f'<p class="empty">{escape(empty)}</p>'
    return '<ul>' + "".join(f"<li>{item}</li>" for item in items) + '</ul>'


def _timestamp(value: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(value)
        return moment.astimezone(UTC) if moment.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _time(moment: datetime | None) -> str:
    if moment is None:
        return "未知"
    iso = moment.isoformat()
    return f'<time datetime="{iso}">{moment:%Y-%m-%d %H:%M:%S} UTC</time>'


def _sync_panel(state: dict, config: dict, worker_error: dict) -> str:
    status = _text(state, "status")
    last_success = _timestamp(_text(state, "lastSuccessAt"))
    label = {
        "synced": "本机已与共享版本库同步",
        "offline": "本机离线，等待重试",
        "conflict": "同步暂停，有冲突待处理",
        "error": "本机同步出错",
    }.get(status, "本机同步状态未知")
    if status == "synced":
        age = (datetime.now(UTC) - last_success).total_seconds() if last_success else -1
        if age < 0:
            status, label = "unknown", "本机同步状态未知"
        elif age > STALE_SECONDS:
            status, label = "stale", "本机同步记录已陈旧"
    elif status not in {"offline", "conflict", "error"}:
        status = "unknown"

    device = escape(_text(state, "device") or _text(config, "device") or "未知")
    updated = _time(_timestamp(_text(state, "updatedAt")))
    last = _time(last_success)
    last_iso = last_success.isoformat() if last_success else ""
    recovery = ""
    if status == "error":
        guidance = SYNC_RECOVERY.get(_text(state, "message"), "请重试同步。若仍出错，请检查工作台配置。")
        recovery = f'<p class="muted">{guidance}</p>'
    worker_hint = ""
    worker_time = _timestamp(_text(worker_error, "updatedAt"))
    if _text(worker_error, "status") == "error" and worker_time and (
        last_success is None or worker_time > last_success
    ):
        worker_hint = f'<p class="muted">后台任务出错，等待重试。发生于 {_time(worker_time)}</p>'
    report = []
    for field, name in (("localCommit", "本机版本"), ("remoteCommit", "共享版本"), ("contentHash", "资料指纹")):
        value = _text(state, field)
        if value and all(char in "0123456789abcdefABCDEF" for char in value):
            report.append(f'<span>{name} <code title="{value}">{value[:12]}</code></span>')
    return f"""
      <section class="sync" aria-labelledby="sync-heading">
        <div>
          <h2 id="sync-heading">同步状态</h2>
          <p id="sync-status" class="status" data-status="{status}" data-last-success="{last_iso}"
             data-stale-after="{STALE_SECONDS}">{label}</p>
          {recovery}
          {worker_hint}
          <p class="muted">对端是否应用需核对回执</p>
        </div>
        <div class="metadata">
          <span>设备　{device}</span>
          <span>状态更新　{updated}</span>
          <span>最近成功　{last}</span>
          {''.join(report)}
        </div>
      </section>"""


def _progress_rows(entries: list[tuple[Path, dict]]) -> str:
    if not entries:
        return '<p class="empty">进度未登记。</p>'
    rows = []
    for path, record in entries:
        title = escape(_text(record, "title") or _label(path, path.parent))
        evidence = record.get("evidence")
        notes = []
        if isinstance(evidence, list):
            notes = [escape(note) for item in evidence if (note := _clean_text(item))]
        if not notes:
            rows.append(f'<div class="record"><p class="record-title">{title} '
                        '<span class="tag">来源未登记</span></p></div>')
            continue
        raw_status = _text(record, "status")
        status = PROGRESS_STATUS.get(raw_status, raw_status or "未登记")
        if not all(_text(record, key) for key in ("id", "project", "title")):
            status = "未登记"
        details = []
        for field, name in (("summary", "摘要"), ("nextStep", "下一步"), ("executor", "执行者")):
            value = _text(record, field)
            if value:
                details.append(f'<p class="record-detail"><b>{name}</b> {escape(value)}</p>')
        updated = _timestamp(_text(record, "updatedAt"))
        if updated is not None:
            details.append(f'<p class="record-detail"><b>更新</b> {_time(updated)}</p>')
        details.append(f'<div class="record-detail"><b>来源</b>{_list(notes, "")}</div>')
        rows.append(
            f'<div class="record"><p class="record-title">{title} <span class="tag">{escape(status)}</span></p>'
            + "".join(details) + "</div>"
        )
    return "".join(rows)


def _project_cards(root: Path) -> str:
    projects = {}
    project_directory = _directory(root, PROJECTS)
    if project_directory is not None:
        for path, info in _children(project_directory):
            if stat.S_ISDIR(info.st_mode):
                projects[path.name] = path

    progress = {}
    progress_directory = _directory(root, PROGRESS)
    if progress_directory is not None:
        for path, info in _children(progress_directory):
            if stat.S_ISREG(info.st_mode) and path.suffix.lower() == ".json":
                record = _read_json(path)
                project = _text(record, "project")
                progress.setdefault(project, []).append((path, record))

    cards = []
    names = sorted(set(projects) | (progress.keys() - {""}), key=lambda name: (name.casefold(), name))
    for name in names:
        directory = projects.get(name)
        groups = {"需求与原型": [], "项目记忆": [], "其他资料": []}
        if directory is not None:
            for path, _ in _files(directory, DOCUMENT_TYPES):
                label = _label(path, directory)
                if any(word in label for word in ("记忆", "偏好")):
                    group = "项目记忆"
                elif path.suffix.lower() in {".md", ".html"}:
                    group = "需求与原型"
                else:
                    group = "其他资料"
                groups[group].append(_link(root, path, label))
        materials = [f"<h4>{group}</h4>{_list(links, '暂无文件。')}" for group, links in groups.items() if links]
        title = escape(name.encode("utf-8", errors="replace").decode("utf-8"))
        cards.append(f"""
          <article class="project">
            <h3>{title}</h3>
            <div class="project-body">
              <div><h4>进度</h4>{_progress_rows(progress.get(name, []))}</div>
              <div>{''.join(materials) or '<p class="empty">暂无项目资料。</p>'}</div>
            </div>
          </article>""")
    if "" in progress:
        cards.append(f'<article class="project"><h3>项目未登记</h3>{_progress_rows(progress[""])}</article>')
    return "".join(cards) or '<p class="empty">暂无项目。将需求或原型放入 <code>项目/项目名/</code>。</p>'


def _memory(root: Path) -> str:
    directory = _directory(root, MEMORY)
    links = []
    if directory is not None:
        links = [_link(root, path, _label(path, directory)) for path, _ in _files(directory, {".md"})]
    return _list(links, "暂无共享记忆。")


def _conflict_items(root: Path, state: dict) -> str:
    conflicts = state.get("conflicts")
    items = []
    if isinstance(conflicts, list):
        for conflict in conflicts:
            if not isinstance(conflict, dict):
                continue
            original = _text(conflict, "path")
            if not original:
                continue
            path = _safe_file(root, original, {PROJECTS, MEMORY, PROGRESS})
            label = _link(root, path, original) if path is not None else escape(original)
            links = []
            for field, name, area in (
                ("localCopy", "本机副本", CONFLICTS), ("remoteCopy", "共享副本", CONFLICTS),
                ("baseCopy", "共同版本", CONFLICTS), ("retainedCopy", "发布前保留", HISTORY),
            ):
                copy = _safe_file(root, _text(conflict, field), {area})
                if copy is not None:
                    links.append(_link(root, copy, name))
            kind = _text(conflict, "kind")
            details = [escape(kind)] if kind else []
            details.extend(links)
            items.append(label + (f'<div class="copies">{" · ".join(details)}</div>' if details else ""))
    return _list(items, "暂无登记的冲突。")


def _history(root: Path) -> str:
    copies = []
    for area in (HISTORY, CONFLICTS):
        directory = _directory(root, area)
        if directory is not None:
            copies.extend(_files(directory, DOCUMENT_TYPES))
    recent = sorted(copies, key=lambda item: item[1].st_mtime, reverse=True)[:12]
    return _list([_link(root, path, _label(path, root)) for path, _ in recent], "暂无已保留副本。")


STYLE = """
:root { color-scheme: light; background: #edf1f7; color: #18273c;
  font: 16px/1.55 system-ui, "Microsoft YaHei", sans-serif; }
* { box-sizing: border-box; }
body { margin: 0; }
header, main, footer { max-width: 78rem; margin-inline: auto; padding-inline: clamp(1rem, 4vw, 3rem); }
header { padding-block: 2.65rem 1.25rem; }
footer { padding-block: .75rem 2rem; color: #495a70; }
h1, h2, h3, h4, p { margin: 0; }
h1 { font-size: clamp(1.85rem, 3vw, 2.55rem); letter-spacing: -.028em; }
h2 { font-size: 1.25rem; margin-bottom: .6rem; }
h3 { font-size: 1.15rem; margin-bottom: .7rem; }
h4 { font-size: .93rem; margin-bottom: .24rem; }
header p { margin-top: .4rem; }
section { margin-bottom: 1.45rem; }
.sync, .project, .panel { background: #fff; border: 1px solid #d9e2ee; border-radius: .85rem;
  padding: 1.15rem; min-width: 0; overflow-wrap: anywhere; }
.sync { display: flex; flex-wrap: wrap; gap: 1rem 2.5rem; justify-content: space-between;
  border-top: .25rem solid #456ba3; }
.project-grid, .resources, .project-body { display: grid; gap: .85rem; }
.project-grid, .resources { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.project-body { grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr); }
.panel { margin-bottom: 0; }
.resources { margin-bottom: 1.45rem; }
.sync .metadata { display: grid; align-content: start; grid-template-columns: repeat(2, auto);
  gap: .25rem 1.4rem; color: #384c66; font-size: .86rem; }
.status { color: #435773; font-weight: 700; }
.status[data-status="synced"] { color: #166049; }
.status[data-status="offline"], .status[data-status="stale"] { color: #864916; }
.status[data-status="conflict"], .status[data-status="error"] { color: #973b3b; }
.muted, .empty, .record-detail { color: #495a70; font-size: .9rem; }
.tag { display: inline-block; padding: .05rem .42rem; border-radius: .3rem; background: #e8eff9;
  color: #2a4c76; font-size: .76rem; vertical-align: middle; }
.record + .record { margin-top: .62rem; padding-top: .62rem; border-top: 1px solid #e3eaf3; }
.record-title { font-weight: 650; }
.record-detail { margin-top: .22rem; }
.record-detail b { color: #344a65; }
ul { margin: .2rem 0 .65rem; padding-left: 1.2rem; }
li + li { margin-top: .26rem; }
a { color: #224f90; text-underline-offset: .16em; }
a:focus-visible { outline: 2px solid #224f90; outline-offset: 2px; }
pre { background: #edf2f8; padding: .6rem; border-radius: .4rem; overflow-x: auto; font-size: .8rem; }
.copies { color: #495a70; font-size: .88rem; }
.panel h3 { margin-top: 1rem; }
@media (max-width: 55rem) {
  .project-grid, .resources { grid-template-columns: 1fr; }
}
@media (max-width: 33rem) {
  header { padding-top: 1.6rem; }
  .project-body, .sync .metadata { grid-template-columns: 1fr; }
}
"""

TRACK_FRESHNESS = """
const sync = document.getElementById("sync-status");
function updateFreshness() {
  if (sync.dataset.status !== "synced") return;
  const ageSeconds = (Date.now() - Date.parse(sync.dataset.lastSuccess)) / 1000;
  if (!Number.isFinite(ageSeconds) || ageSeconds < 0) {
    sync.dataset.status = "unknown";
    sync.textContent = "本机同步状态未知";
  } else if (ageSeconds > Number(sync.dataset.staleAfter)) {
    sync.dataset.status = "stale";
    sync.textContent = "本机同步记录已陈旧";
  }
}
updateFreshness();
window.setInterval(updateFreshness, 1000);
"""


def render(root: Path) -> Path:
    root = Path(os.path.abspath(root))
    if any(_directory(path.parent, path.name) is None for path in (*reversed(root.parents), root)):
        raise ValueError("工作台目录不存在或是链接")
    metadata = _directory(root, ".workspace")
    state = _read_json(metadata / "state.json") if metadata is not None else {}
    config = _read_json(metadata / "config.json") if metadata is not None else {}
    worker_error = _read_json(metadata / "worker-error.json") if metadata is not None else {}
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy"
        content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
  <meta http-equiv="refresh" content="15">
  <title>双机开发工作台</title>
  <style>{STYLE}</style>
</head>
<body>
  <header>
    <h1>双机开发工作台</h1>
    <p class="muted">在原文件中编辑需求、原型和记忆。修改后由同步程序自动采集。</p>
  </header>
  <main>
    {_sync_panel(state, config, worker_error)}
    <section aria-labelledby="projects-heading">
      <h2 id="projects-heading">项目与进度</h2>
      <div class="project-grid">{_project_cards(root)}</div>
    </section>
    <div class="resources">
      <section class="panel" aria-labelledby="memory-heading">
        <h2 id="memory-heading">共享记忆与长期偏好</h2>
        {_memory(root)}
      </section>
      <section class="panel" aria-labelledby="conflicts-heading">
        <h2 id="conflicts-heading">冲突与历史</h2>
        {_conflict_items(root, state)}
        <p class="muted">比对原文件和保留的副本。若手工合并，请先保存原文件，再选择 <code>edited</code>。</p>
        <pre>python dev_workspace.py --root &lt;目录&gt; resolve --path &lt;相对路径&gt; --choice local|remote|edited</pre>
        <h3>最近保留副本</h3>
        <p class="muted">冲突副本保存在本地 <code>冲突/</code>，替换前的文件保存在 <code>历史/</code>。</p>
        {_history(root)}
      </section>
    </div>
  </main>
  <footer><p>首页自动生成。请在对应原文件中修改内容。</p></footer>
  <script>{TRACK_FRESHNESS}</script>
</body>
</html>
"""

    output = root / "首页.html"
    atomic_write(output, page.encode("utf-8"))
    return output
