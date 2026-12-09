"""Document intake and curated-memory integration must preserve their sources."""
# Imported pytest fixtures are injected as parameters by name.
# ruff: noqa: F811

import json
from pathlib import Path

import pytest

from scripts.development_workspace import catalog, cli, sync
from tests.test_dev_workspace_sync import bare, git_home  # noqa: F401 — pytest fixtures


def test_import_preserves_original_and_retains_same_name_versions(tmp_path):
    source = tmp_path / "需求.html"
    root = tmp_path / "workspace"
    root.mkdir()
    source.write_bytes(b"original\r\n")
    first = catalog.import_file(root, source, "BossAI", "需求与原型")
    assert (root / first["path"]).read_bytes() == b"original\r\n"
    source.write_bytes(b"revised\n")
    second = catalog.import_file(root, source, "BossAI", "需求与原型")
    assert first["path"] != second["path"]
    assert (root / first["path"]).read_bytes() == b"original\r\n"
    assert (root / second["path"]).read_bytes() == source.read_bytes() == b"revised\n"
    assert catalog.import_file(root, source, "BossAI", "需求与原型")["path"] == second["path"]


def test_import_rejects_traversal_and_sensitive_source(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    source = tmp_path / "密码.md"
    source.write_bytes(b"never copied")
    with pytest.raises(ValueError, match="sensitive_source"):
        catalog.import_file(root, source, "BossAI", "参考资料")
    with pytest.raises(ValueError, match="invalid_name"):
        catalog.import_file(root, source, "../escape", "参考资料")
    assert not list(root.iterdir())


def test_import_rejects_credential_library_before_reading_any_bytes(tmp_path, monkeypatch):
    source = tmp_path / "Documents" / "config-vault" / "items" / "ordinary.md"
    calls = []
    monkeypatch.setattr(catalog, "read_file", lambda *args: calls.append(args))
    with pytest.raises(ValueError, match="sensitive_source"):
        catalog.import_file(tmp_path, source, "BossAI", "参考资料")
    assert calls == []


def test_import_and_progress_reject_linked_ancestors(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "需求.html").write_bytes(b"original")
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symlink privilege unavailable")
    root = tmp_path / "workspace"
    root.mkdir()
    with pytest.raises(sync.SyncError, match="UNSAFE_LINK"):
        catalog.import_file(root, alias / "需求.html", "BossAI", "需求与原型")
    (root / "进度").symlink_to(real, target_is_directory=True)
    with pytest.raises(sync.SyncError, match="UNSAFE_LINK"):
        catalog.record_progress(root, task_id="one", project="BossAI", title="任务", status="running",
            summary="执行中", next_step="验收", evidence=["test"], executor="msa2")
    assert sorted(p.name for p in real.iterdir()) == ["需求.html"]


def test_reader_entry_is_additive_exactly_backed_up_and_idempotent(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    instructions = tmp_path / "AGENTS.md"
    original = b"\xef\xbb\xbf# Existing policy\r\n<!-- OMX:AGENTS:START -->\r\nKeep me.\r\n"
    instructions.write_bytes(original)
    first = catalog.append_reader_entry(instructions, root)
    assert Path(first["backup"]).read_bytes() == original
    result = instructions.read_bytes()
    assert result.startswith(original)
    assert result.count(b"<!-- DEVELOPMENT-WORKSPACE:START -->") == 1
    assert "不是执行授权" in result.decode("utf-8-sig")
    assert catalog.append_reader_entry(instructions, root)["status"] == "already_present"
    assert instructions.read_bytes() == result


def test_progress_requires_source_and_is_not_completion_inference(tmp_path, bare):
    root = tmp_path / "workspace"
    assert sync.initialize(root, str(bare), "msa2")["status"] == "synced"
    for evidence in ([], ["  "], ["known", ""]):
        with pytest.raises(ValueError, match="progress_requires_evidence"):
            catalog.record_progress(root, task_id="task", project="Vibelution", title="任务", status="done",
                summary="未验证", next_step="验收", evidence=evidence, executor="msa2")
    observers = root / ".workspace" / "projects.json"
    observers.write_text(json.dumps([{"name": "Vibelution", "path": str(root / ".workspace/repository")}]))
    assert catalog.collect_projects(root) == 1
    [target] = (root / "进度").glob("*.json")
    initial = target.read_bytes()
    item = json.loads(initial)
    assert item["status"] == "工作区干净"
    assert "具体任务完成与否" in item["nextStep"]
    assert catalog.collect_projects(root) == 0
    assert target.read_bytes() == initial
    repository = root / ".workspace/repository"
    (repository / "new-file.md").write_text("new", encoding="utf-8")
    index = repository / ".git/index"
    before = index.stat().st_mtime_ns
    assert catalog.collect_projects(root) == 1
    assert index.stat().st_mtime_ns == before
    assert json.loads(target.read_bytes())["status"] == "有待提交内容"
    observers.write_text(json.dumps([{"name": "Vibelution", "path": str(tmp_path / "missing-repo")}]))
    assert catalog.collect_projects(root) == 1
    assert json.loads(target.read_bytes())["status"] == "无法读取工作区"


def test_cli_initializes_imports_and_reports_real_synced_state(tmp_path, bare, capsys):
    root = tmp_path / "workspace"
    args = ["--root", str(root)]
    assert cli.main([*args, "init", "--remote", str(bare), "--device", "msa2"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "synced"
    source = tmp_path / "中文 # 原型.html"
    source.write_text("<h1>需求</h1>", encoding="utf-8")
    assert cli.main([*args, "import-file", "--source", str(source), "--project", "Vibelution"]) == 0
    capsys.readouterr()
    assert cli.main([*args, "sync"]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["status"] == "synced"
    assert state["localCommit"] == state["remoteCommit"]
    page = (root / "首页.html").read_text(encoding="utf-8")
    assert "中文 # 原型.html" in page
    assert "file://" not in page  # Relative portable links.


def test_watch_errors_never_replace_private_sync_recovery_state(tmp_path, bare, monkeypatch):
    root = tmp_path / "workspace"
    assert sync.initialize(root, str(bare), "msa2")["status"] == "synced"
    state_path = root / ".workspace" / "state.json"
    state = json.loads(state_path.read_bytes())
    state.update(_pending={"target": "saved-revision", "expected": {}}, _mergeExpected={}, _mergeStart="revision")
    original = json.dumps(state).encode()
    state_path.write_bytes(original)

    def fail(*args):
        raise OSError("private diagnostic must not leak")

    def stop(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "run_cycle", fail)
    monkeypatch.setattr(cli.view, "render", fail)
    monkeypatch.setattr(cli.time, "sleep", stop)
    assert cli.main(["--root", str(root), "watch"]) == 0
    assert state_path.read_bytes() == original
    error = (root / ".workspace" / "worker-error.json").read_bytes()
    assert b"cycle_failed" in error
    assert b"private diagnostic" not in error
