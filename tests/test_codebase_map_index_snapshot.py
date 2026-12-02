"""Process-cold codebase map metadata snapshot tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import vibelution_storage
from core.infrastructure import agent_session, git_memory
from core.prompt_manager import codebase_file_index as index
from core.prompt_manager import codebase_map_builder as cmb


_REPO_ROOT = Path(__file__).resolve().parents[1]
_VIEW_SCRIPT = '''
import ast
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import vibelution_storage
from config import paths, public_config
from core.infrastructure import agent_session, git_memory
from core.logging.logger import LOG_ROOT
from core.prompt_manager import codebase_map_builder as cmb

root = Path(sys.argv[1])
vibelution_storage.resolve_project_cache_home = lambda _: root.parent / "cache"
cmb._resolve_project_root = lambda: root
cmb._get_codebase_map_path = lambda: root.parent / "CODEBASE_MAP.md"
agent_session.get_session_state = lambda: SimpleNamespace(get_attention_snapshot=lambda: {})
git_memory.get_git_memory_service = lambda: SimpleNamespace(get_recent_project_changes=lambda **_: [])

parsed = []
parse = ast.parse
def track(source, filename="<unknown>", *args, **kwargs):
    if Path(filename).is_relative_to(root):
        parsed.append(Path(filename).relative_to(root).as_posix())
    return parse(source, filename, *args, **kwargs)
ast.parse = track
view = cmb.get_codebase_map(current_goal="feature", state_memory="private task state")
print(json.dumps({
    "parsed": parsed,
    "view": view,
    "paths": {
        "config": str(public_config.CONFIG_PATH),
        "config_home": str(paths.resolve_config_home()),
        "data": str(paths.resolve_data_home()),
        "projects": str(vibelution_storage.resolve_projects_home()),
        "logs": LOG_ROOT,
    },
}))
'''


def _fresh_process(project):
    private = project.parent / "private"
    config_home = private / "config"
    temp = private / "tmp"
    for directory in (config_home, temp):
        directory.mkdir(parents=True, exist_ok=True)
    env = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith("VIBELUTION_") and "API_KEY" not in key.upper()
    }
    env.update({
        "HOME": str(private / "user"),
        "USERPROFILE": str(private / "user"),
        "LOCALAPPDATA": str(private / "local"),
        "APPDATA": str(private / "roaming"),
        "TEMP": str(temp),
        "TMP": str(temp),
        "TMPDIR": str(temp),
        "VIBELUTION_CONFIG_HOME": str(config_home),
        "VIBELUTION_CONFIG_PATH": str(config_home / "config.toml"),
        "VIBELUTION_DATA_HOME": str(private / "data"),
        "VIBELUTION_PROJECTS_HOME": str(private / "projects"),
        # Give import-time logging a fixture project identity, even when the
        # repository running the test is a primary checkout with legacy logs.
        "VIBELUTION_PROCESS_ROLE": "launcher_assistant",
        "VIBELUTION_ASSISTANT_NATIVE_ROOT": str(project),
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    proc = subprocess.run(
        [sys.executable, "-c", _VIEW_SCRIPT, str(project)],
        cwd=_REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return json.loads(proc.stdout.splitlines()[-1])


@pytest.fixture
def project(tmp_path):
    project = tmp_path / "project"
    (project / "core").mkdir(parents=True)
    (project / "core" / "feature.py").write_text(
        '"""feature description"""\nimport core.helper\nhidden = "private source text"\n',
        encoding="utf-8",
    )
    (project / "core" / "helper.py").write_text('"""helper module"""\n', encoding="utf-8")
    (tmp_path / "CODEBASE_MAP.md").write_text("# Existing Markdown\n", encoding="utf-8")
    return project


def _snapshot_path(project):
    return next((project.parent / "cache").rglob("*.json"))


def test_fresh_process_reuses_metadata_with_valid_markdown(project, monkeypatch):
    identity = project / ".vibelution" / "project.json"
    identity.parent.mkdir()
    identity.write_text('{"schemaVersion":1,"projectId":"snapshot-test"}', encoding="utf-8")
    inherited = project.parent / "inherited"
    # Simulate operator overrides without ever letting the unfixed subprocess
    # resolve a real operator path.
    for name, path in {
        "HOME": inherited / "user",
        "USERPROFILE": inherited / "user",
        "LOCALAPPDATA": inherited / "local",
        "APPDATA": inherited / "roaming",
        "VIBELUTION_CONFIG_PATH": inherited / "config" / "config.toml",
        "VIBELUTION_CONFIG_HOME": inherited / "config",
        "VIBELUTION_DATA_HOME": inherited / "data",
        "VIBELUTION_PROJECTS_HOME": inherited / "projects",
        "VIBELUTION_ASSISTANT_NATIVE_ROOT": project,
    }.items():
        monkeypatch.setenv(name, str(path))
    monkeypatch.setenv("VIBELUTION_PROCESS_ROLE", "launcher_assistant")

    baseline = _fresh_process(project)
    restored = _fresh_process(project)

    private = project.parent / "private"
    for process in (baseline, restored):
        resolved = {key: Path(value) for key, value in process["paths"].items()}
        assert resolved["config"] == private / "config" / "config.toml"
        assert resolved["config_home"] == private / "config"
        assert resolved["data"] == private / "data"
        assert resolved["projects"] == private / "projects"
        assert resolved["logs"].is_relative_to(private / "projects")
        assert resolved["logs"].name == "logs"
    assert sorted(baseline["parsed"]) == ["core/feature.py", "core/helper.py"]
    assert restored["view"] == baseline["view"]
    assert "feature description" in restored["view"]
    assert restored["parsed"] == []
    markdown = project.parent / "CODEBASE_MAP.md"
    assert markdown.read_text(encoding="utf-8") == "# Existing Markdown\n"
    raw = _snapshot_path(project).read_text(encoding="ascii")
    assert "private source text" not in raw and "private task state" not in raw


@pytest.fixture
def render(project, monkeypatch):
    monkeypatch.setattr(index, "_snapshot", None)
    monkeypatch.setattr(index, "_cache", OrderedDict())
    monkeypatch.setattr(cmb, "_task_focused_view_cache", OrderedDict())
    monkeypatch.setattr(vibelution_storage, "resolve_project_cache_home", lambda _: project.parent / "cache")
    monkeypatch.setattr(cmb, "_resolve_project_root", lambda: project)
    monkeypatch.setattr(cmb, "_get_codebase_map_path", lambda: project.parent / "CODEBASE_MAP.md")
    monkeypatch.setattr(agent_session, "get_session_state", lambda: SimpleNamespace(get_attention_snapshot=lambda: {}))
    monkeypatch.setattr(git_memory, "get_git_memory_service", lambda: SimpleNamespace(get_recent_project_changes=lambda **_: []))
    parse = index.ast.parse
    parsed = []

    def track(source, filename="<unknown>", *args, **kwargs):
        if Path(filename).is_relative_to(project):
            parsed.append(Path(filename).relative_to(project).as_posix())
        return parse(source, filename, *args, **kwargs)

    monkeypatch.setattr(index.ast, "parse", track)

    def run(goal="feature", *, cold=True, force=False):
        if cold:
            index._snapshot = None
            index._cache.clear()
            cmb._task_focused_view_cache.clear()
        parsed.clear()
        view = cmb.get_codebase_map(force_refresh=force, current_goal=goal, state_memory="")
        return view, sorted(parsed)

    return run


def test_markdown_rebuild_also_reuses_the_snapshot(project, render, monkeypatch):
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 2, 12, 0, 0)

    monkeypatch.setattr(cmb, "datetime", FrozenDatetime)
    first, parsed = render(force=True)
    assert parsed == ["core/feature.py", "core/helper.py"]
    second, parsed = render(force=True)
    assert parsed == []
    assert second == first


def test_snapshot_only_reparses_changed_files(project, render):
    feature = project / "core" / "feature.py"
    helper = project / "core" / "helper.py"
    broken = project / "core" / "feature_broken.py"
    broken.write_text("def invalid(\n", encoding="utf-8")
    render()
    assert render()[1] == []  # Syntax failure is a versioned entry too.

    feature.write_text('"""feature edited for the task"""\n', encoding="utf-8")
    view, parsed = render()
    assert parsed == ["core/feature.py"]
    assert "feature edited for the task" in view

    before = feature.stat()
    replacement = project.parent / "replacement"
    replacement.write_text('"""feature replaced for task!!"""\n', encoding="utf-8")
    assert replacement.stat().st_size == before.st_size
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(replacement, feature)
    view, parsed = render()
    assert parsed == ["core/feature.py"]
    assert "feature replaced for task!!" in view

    helper.unlink()
    broken.write_text('"""feature syntax repaired"""\n', encoding="utf-8")
    (project / "core" / "feature_added.py").write_text('"""feature newly added"""\n', encoding="utf-8")
    view, parsed = render()
    assert parsed == ["core/feature_added.py", "core/feature_broken.py"]
    assert "feature syntax repaired" in view and "feature newly added" in view
    assert "core/helper.py" not in json.loads(_snapshot_path(project).read_bytes())["entries"]
    assert render()[1] == []


@pytest.mark.parametrize("invalid", ["schema", "python", "root", "absolute", "traversal", "metadata", "corrupt", "oversize", "too_many"])
def test_invalid_snapshot_falls_back_to_parsing(project, render, monkeypatch, invalid):
    expected, _ = render()
    path = _snapshot_path(project)
    payload = json.loads(path.read_bytes())
    entries = payload["entries"]
    if invalid in {"schema", "python", "root"}:
        payload[invalid] = "mismatch"
    elif invalid == "absolute":
        entries[(project / "fake.py").as_posix()] = entries["core/feature.py"]
    elif invalid == "traversal":
        entries["../outside.py"] = entries["core/feature.py"]
    elif invalid == "metadata":
        entries["core/feature.py"][1]["source"] = "unexpected data"
    elif invalid == "too_many":
        monkeypatch.setattr(index, "_MAX_ENTRIES", 2)
        entries["core/extra.py"] = entries["core/feature.py"]
    if invalid == "corrupt":
        path.write_bytes(b'{"schema":')
    elif invalid == "oversize":
        with path.open("wb") as handle:
            handle.truncate(index._SNAPSHOT_MAX_BYTES + 1)
    else:
        path.write_text(json.dumps(payload), encoding="ascii")

    assert render() == (expected, ["core/feature.py", "core/helper.py"])


def test_read_and_write_failures_keep_map_and_release_index_lock(project, render, monkeypatch):
    expected, _ = render()
    path = _snapshot_path(project)
    opening = Path.open
    write_calls = []

    def unreadable(self, *args, **kwargs):
        if self == path:
            raise PermissionError("snapshot reader denied")
        return opening(self, *args, **kwargs)

    def unwritable(target, payload, **options):
        assert not index._lock.locked()
        assert options["strict_replace"] and options["lock_timeout_seconds"] < 0.1
        write_calls.append(target)
        raise PermissionError("snapshot writer denied")

    monkeypatch.setattr(Path, "open", unreadable)
    monkeypatch.setattr(index, "atomic_write_json", unwritable)
    assert render() == (expected, ["core/feature.py", "core/helper.py"])
    assert render(cold=False) == (expected, [])
    assert write_calls == [path]


def test_goal_change_does_not_reopen_or_rewrite_snapshot(project, render, monkeypatch):
    render()
    path = _snapshot_path(project)
    opening, writer = Path.open, index.atomic_write_json
    reads, writes = [], []

    def track_open(self, *args, **kwargs):
        if self == path:
            reads.append(self)
        return opening(self, *args, **kwargs)

    def track_write(*args, **kwargs):
        writes.append(args[0])
        return writer(*args, **kwargs)

    monkeypatch.setattr(Path, "open", track_open)
    monkeypatch.setattr(index, "atomic_write_json", track_write)
    assert render()[1] == []
    assert render("another feature", cold=False)[1] == []
    assert reads == [path] and writes == []

    (project / "core" / "helper.py").unlink()
    assert render("another feature", cold=False)[1] == []
    assert writes == [path]
    assert "core/helper.py" not in json.loads(path.read_bytes())["entries"]


def test_snapshot_bounds_entry_count_and_serialized_size(project, render, monkeypatch):
    monkeypatch.setattr(index, "_MAX_ENTRIES", 2)
    monkeypatch.setattr(index, "_SNAPSHOT_MAX_BYTES", 800)
    large = project / "core" / "feature_large.py"
    large.write_text('"""' + "\U0001f600" * 100 + '"""\n', encoding="utf-8")
    for number in range(4):
        (project / "core" / f"file_{number}.py").write_text('"""normal"""\n', encoding="utf-8")

    render()
    path = _snapshot_path(project)
    assert path.stat().st_size <= 800
    entries = json.loads(path.read_bytes())["entries"]
    assert 0 < len(entries) <= 2
    assert "core/feature_large.py" not in entries


def test_snapshot_excludes_link_to_file_outside_checkout(project, render):
    outside = project.parent / "outside.py"
    outside.write_text('"""feature outside checkout"""\n', encoding="utf-8")
    link = project / "core" / "feature_link.py"
    try:
        link.symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")
    expected, _ = render()
    path = _snapshot_path(project)
    payload = json.loads(path.read_bytes())
    assert "core/feature_link.py" not in payload["entries"]

    borrowed = payload["entries"]["core/feature.py"][1].copy()
    borrowed["docstring"] = "unexpected persisted link metadata"
    payload["entries"]["core/feature_link.py"] = [index.file_version(link), borrowed]
    path.write_text(json.dumps(payload), encoding="ascii")
    assert render() == (expected, ["core/feature_link.py"])


def test_malformed_snapshot_test_counts_do_not_break_full_rebuild(project, render):
    tests = project / "tests"
    tests.mkdir()
    for name in ("test_first.py", "test_second.py"):
        (tests / name).write_text("def test_example(): pass\n", encoding="utf-8")
    render(force=True)
    path = _snapshot_path(project)
    payload = json.loads(path.read_bytes())
    for name in ("test_first.py", "test_second.py"):
        payload["entries"][f"tests/{name}"][1]["n_tests"] = 10**4299 * 9
    path.write_text(json.dumps(payload), encoding="ascii")

    view, parsed = render(force=True)
    assert parsed == ["core/feature.py", "core/helper.py", "tests/test_first.py", "tests/test_second.py"]
    assert "0 test classes, 2 tests" in view


@pytest.mark.parametrize("write_fails", [False, True])
def test_warm_goal_change_does_not_reevaluate_unpersisted_entries(project, render, monkeypatch, write_fails):
    monkeypatch.setattr(index, "_SNAPSHOT_MAX_BYTES", 800)
    large = project / "core" / "feature_large.py"
    large.write_text('"""' + "\U0001f600" * 100 + '"""\n', encoding="utf-8")
    checks = []
    writes = []
    safe_files = index._safe_snapshot_files
    atomic_write = index.atomic_write_json

    def track_safe_files(*args):
        checks.append(1)
        return safe_files(*args)

    def track_write(*args, **kwargs):
        writes.append(1)
        if write_fails:
            raise PermissionError("snapshot writer denied")
        atomic_write(*args, **kwargs)

    monkeypatch.setattr(index, "_safe_snapshot_files", track_safe_files)
    monkeypatch.setattr(index, "atomic_write_json", track_write)
    assert len(render()[1]) == 3
    assert render("second feature", cold=False)[1] == []
    assert checks == [1] and writes == [1]

    large.write_text('"""feature shortened"""\n', encoding="utf-8")
    assert render("second feature", cold=False)[1] == ["core/feature_large.py"]
    assert checks == [1, 1] and writes == [1, 1]
