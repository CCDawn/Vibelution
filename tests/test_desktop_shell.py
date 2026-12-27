from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import types
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.infrastructure.branch_workspace import (
    BranchWorkspaceError,
    BranchWorkspaceLayout,
)
from core.launcher import desktop_shell
from scripts import build_assistant_runtime as assistant_builder
from scripts.windowless_subprocess import no_window_subprocess_kwargs
from tests.test_assistant_runtime_package import _distribution, _write


def _write_assistant_package(root: Path, package: Path) -> dict:
    for name in assistant_builder._REQUIRED_SOURCE:
        path = root / name
        if not path.exists():
            _write(root, name, b"")
    (root / "schemas").mkdir(exist_ok=True)
    (root / "assets").mkdir(exist_ok=True)
    if not (root / "requirements.txt").read_bytes():
        _write(root, "requirements.txt", "fixture-runtime>=1\n# 开发/测试依赖\n".encode())
    base = root / ".assistant-fixture" / "python"
    site = root / ".assistant-fixture" / "site"
    for name in ("python.exe", "pythonw.exe", "python3.dll", "python312.dll", "vcruntime140.dll",
                 "LICENSE.txt", "DLLs/_ssl.pyd", "Lib/site.py", "Lib/encodings/__init__.py"):
        _write(base, name)
    _distribution(site, "fixture-runtime")
    result = assistant_builder.build_launcher_assistant_payload(
        root, package / "resources/launcher-assistant", python_root=base, site_packages=site, python_version="3.12.10",
    )
    manifest = result["manifest"]
    return {"manifestSha256": result["manifestSha256"],
            "contentSha256": desktop_shell._frontend_directory_content_sha256(Path(result["manifestPath"]).parent),
            **{key: manifest[key] for key in ("sourceContentSha256", "runtimeContentSha256", "requirementsSha256",
                                             "contractsSha256", "pythonVersion")}}


def _confirm_spawn_as_owner(monkeypatch) -> list[dict]:
    """Pin the post-launch confirmation to "child became the owner".

    Launch argument/flag tests only care about the spawn; without this stub the
    real confirmation window would probe whatever process happens to hold the
    fake pid on the test machine.
    """

    confirmations: list[dict] = []

    def confirm(process, *, shell_root, **_kwargs):
        pid = int(getattr(process, "pid", 0) or 0)
        confirmations.append({"pid": pid, "shellRoot": Path(shell_root)})
        return {"state": "confirmed", "launched": True, "degraded": False, "ownerPid": pid,
                "evidence": "owner_file", "owner": {"owner": "electron", "pid": pid, "identityStatus": "match"}}

    monkeypatch.setattr(desktop_shell, "_confirm_desktop_shell_launch", confirm)
    return confirmations


@pytest.mark.windows
def test_assistant_payload_build_reuses_owned_deadline_and_unique_session(tmp_path, monkeypatch):
    calls = []
    payload = tmp_path / "dist/.desktop-shell-build-fixture/launcher-assistant"
    deadline = time.monotonic() + 30
    # tmp_path has no .venv, so this also pins the fallback: packaging keeps
    # the running interpreter when the project venv is absent.
    assert desktop_shell._project_venv_python(tmp_path).is_file() is False

    def owned(command, **kwargs):
        calls.append((command, kwargs))
        _write(payload, "manifest.json", b"{}")

    monkeypatch.setattr(desktop_shell, "_run_owned_process", owned)
    digest = desktop_shell._build_assistant_payload(tmp_path, payload, deadline=deadline, env={"fixture": "1"})
    assert len(digest) == 64
    assert len(calls) == 1
    command, options = calls[0]
    assert command[0] == sys.executable
    assert "build_launcher_assistant_payload" in command[3]
    assert command[-2:] == [str(tmp_path), str(payload)]
    assert options["deadline"] == deadline and options["env"] == {"fixture": "1"}


@pytest.mark.windows
def test_assistant_payload_build_prefers_project_venv_interpreter(tmp_path, monkeypatch):
    calls = []
    payload = tmp_path / "dist/.desktop-shell-build-fixture/launcher-assistant"
    venv_python = desktop_shell._project_venv_python(tmp_path)
    _write(venv_python.parent, venv_python.name, b"")

    def owned(command, **kwargs):
        calls.append((command, kwargs))
        _write(payload, "manifest.json", b"{}")

    monkeypatch.setattr(desktop_shell, "_run_owned_process", owned)
    desktop_shell._build_assistant_payload(tmp_path, payload, deadline=time.monotonic() + 30, env={"fixture": "1"})
    command, _options = calls[0]
    assert command[0] == str(venv_python)
    assert "build_launcher_assistant_payload" in command[3]


def test_lightweight_shell_import_does_not_require_assistant_build_dependencies():
    result = subprocess.run(
        [sys.executable, "-B", "-c", "import sys; sys.modules['scripts.build_assistant_runtime'] = None; import core.launcher.desktop_shell"],
        cwd=Path(__file__).resolve().parents[1], stdin=subprocess.DEVNULL, capture_output=True,
        encoding="utf-8", errors="replace", timeout=20, **no_window_subprocess_kwargs(),
    )
    assert result.returncode == 0, result.stderr[-1000:]


@pytest.fixture
def windows_package_host(monkeypatch):
    """Exercise the mocked package owner without changing the test runner's platform."""
    monkeypatch.setattr(desktop_shell, "sys", types.SimpleNamespace(platform="win32", executable=sys.executable))


@pytest.mark.usefixtures("windows_package_host")
def test_package_build_logs_assistant_and_node_phase_durations(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(desktop_shell, "_node_command", lambda: "node")
    monkeypatch.setattr(desktop_shell, "_build_assistant_payload", lambda *_args, **_kwargs: "a" * 64)
    monkeypatch.setattr(desktop_shell, "_run_owned_process", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        desktop_shell, "_append_refresh_log", lambda _root, event, **fields: events.append((event, fields))
    )

    session = desktop_shell._run_desktop_shell_package_build(
        tmp_path, mode="dir", deadline=time.monotonic() + 30,
    )

    assert session.name.startswith(".desktop-shell-build-")
    event, fields = events[-1]
    assert event == "rebuild.package_build_finished"
    assert fields["mode"] == "dir"
    assert isinstance(fields["assistantPayloadMs"], int) and fields["assistantPayloadMs"] >= 0
    assert isinstance(fields["nodeBuildMs"], int) and fields["nodeBuildMs"] >= 0


@pytest.mark.parametrize("source", ["core/__init__.py", "requirements.txt"])
@pytest.mark.windows
def test_packaged_assistant_source_changes_make_shell_stale(tmp_path, monkeypatch, source):
    _write_packaged_shell(tmp_path, tree_hash="a" * 40)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda *args: "a" * 40)
    monkeypatch.setattr(desktop_shell, "_electron_sources_newer_than_asar", lambda root: False)
    path = tmp_path / source
    path.write_bytes(path.read_bytes() + b"\n# changed\n")
    assert desktop_shell.inspect_desktop_shell(tmp_path)["reason"] == "assistant_source_mismatch"


@pytest.mark.windows
def test_full_assistant_verification_hashes_payload_in_the_existing_file_reads(tmp_path, monkeypatch):
    _write_packaged_shell(tmp_path, tree_hash="a" * 40)
    package = desktop_shell.packaged_desktop_exe(tmp_path).parent
    payload = package / "resources/launcher-assistant"
    evidence = json.loads(desktop_shell.packaged_provenance_path(tmp_path).read_text())["assistant"]
    original_hash = desktop_shell._frontend_directory_content_sha256
    original_verify = assistant_builder.verify_launcher_assistant_payload
    calls = []

    def directory_hash(path):
        assert Path(assistant_builder._public_path(path)).resolve() != payload.resolve(), "payload must not be re-read"
        return original_hash(path)

    def verify(path, **kwargs):
        calls.append(kwargs)
        return original_verify(path, **kwargs)

    monkeypatch.setattr(desktop_shell, "_frontend_directory_content_sha256", directory_hash)
    monkeypatch.setattr(assistant_builder, "verify_launcher_assistant_payload", verify)
    assert desktop_shell._assistant_package_block_reason(tmp_path, package, full=True) == ""
    assert calls == [{"expected_manifest_sha256": evidence["manifestSha256"],
                      "expected_content_sha256": evidence["contentSha256"]}]


@pytest.mark.windows
def test_stale_assistant_sources_skip_full_payload_verification(tmp_path, monkeypatch):
    _write_packaged_shell(tmp_path, tree_hash="a" * 40)
    (tmp_path / "core/__init__.py").write_bytes(b"source changed")

    def unexpected_verify(*_args, **_kwargs):
        pytest.fail("a source mismatch must refuse the package before full payload reads")

    monkeypatch.setattr(assistant_builder, "verify_launcher_assistant_payload", unexpected_verify)
    package = desktop_shell.packaged_desktop_exe(tmp_path).parent
    assert desktop_shell._assistant_package_block_reason(tmp_path, package, full=True) == "assistant_source_mismatch"


@pytest.mark.windows
def test_full_assistant_verification_rejects_sources_changed_during_payload_read(tmp_path, monkeypatch):
    _write_packaged_shell(tmp_path, tree_hash="a" * 40)
    original_verify = assistant_builder.verify_launcher_assistant_payload

    def verify_then_change_source(*args, **kwargs):
        result = original_verify(*args, **kwargs)
        (tmp_path / "core/__init__.py").write_bytes(b"source changed during verification")
        return result

    monkeypatch.setattr(assistant_builder, "verify_launcher_assistant_payload", verify_then_change_source)
    package = desktop_shell.packaged_desktop_exe(tmp_path).parent
    assert desktop_shell._assistant_package_block_reason(tmp_path, package, full=True) == "assistant_source_mismatch"


@pytest.mark.windows
def test_raw_assistant_content_mismatch_retains_its_diagnostic_reason(tmp_path):
    _write_packaged_shell(tmp_path, tree_hash="a" * 40)
    proof_path = desktop_shell.packaged_provenance_path(tmp_path)
    proof = json.loads(proof_path.read_text(encoding="utf-8"))
    proof["assistant"]["contentSha256"] = "0" * 64
    proof_path.write_text(json.dumps(proof), encoding="utf-8")
    package = desktop_shell.packaged_desktop_exe(tmp_path).parent
    assert desktop_shell._assistant_package_block_reason(tmp_path, package, full=True) == "assistant_package_content_mismatch"


@pytest.mark.parametrize("fault", ["missing", "tampered", "source_changed", "wrong_hash_domain"])
@pytest.mark.windows
def test_bad_staged_assistant_never_replaces_live_shell(tmp_path, monkeypatch, fault):
    live = _write_live_win_unpacked(tmp_path)
    staged = _write_staged_shell(tmp_path, tree_hash="a" * 40)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda *args: "a" * 40)
    payload = staged / "resources/launcher-assistant"
    if fault == "missing":
        (payload / "manifest.json").unlink()
    elif fault == "tampered":
        (payload / "python/pythonw.exe").write_bytes(b"tampered")
    elif fault == "wrong_hash_domain":
        path = staged / "resources/app.asar.unpacked/package-provenance.json"
        proof = json.loads(path.read_text())
        proof["assistant"]["contentSha256"] = json.loads((payload / "manifest.json").read_text())["payloadContentSha256"]
        path.write_text(json.dumps(proof), encoding="utf-8")
    else:
        (tmp_path / "core/__init__.py").write_bytes(b"new source")
    assert desktop_shell._try_promote_staged_desktop_shell(tmp_path) is False
    assert (live / "main.js").read_text() == "old"
    assert staged.is_dir()


@pytest.mark.windows
def test_source_change_during_build_is_rejected_before_publication(tmp_path, monkeypatch):
    live = _write_live_win_unpacked(tmp_path)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda *args: "a" * 40)

    def build(root, **kwargs):
        session = _write_built_shell_session(root, tree_hash="a" * 40)
        (root / "core/__init__.py").write_bytes(b"changed during Node build")
        return session

    monkeypatch.setattr(desktop_shell, "_run_desktop_shell_package_build", build)
    with pytest.raises(RuntimeError, match="assistant_source_mismatch") as excinfo:
        desktop_shell.build_desktop_shell_package(tmp_path)
    assert (live / "main.js").read_text() == "old"
    # Post-build verification is reported as the publish stage in failure receipts.
    assert excinfo.value.build_stage == "publish"


@pytest.mark.usefixtures("windows_package_host")
def test_build_step_failures_keep_their_own_stage_through_the_package_owner(tmp_path, monkeypatch):
    def build(root, **kwargs):
        raise desktop_shell._tag_build_failure(
            RuntimeError("desktop shell package:dir failed with exit code 1: ENOENT electron/dist"),
            stage="node-build", output_tail="Error: ENOENT: no such file or directory",
        )

    monkeypatch.setattr(desktop_shell, "_run_desktop_shell_package_build", build)
    with pytest.raises(RuntimeError, match="ENOENT") as excinfo:
        desktop_shell.build_desktop_shell_package(tmp_path)
    assert excinfo.value.build_stage == "node-build"
    assert excinfo.value.build_output_tail == "Error: ENOENT: no such file or directory"
    # A later wrapper never overwrites the finer stage the failing step recorded.
    desktop_shell._tag_build_failure(excinfo.value, stage="publish", output_tail="later")
    assert (excinfo.value.build_stage, excinfo.value.build_output_tail) == (
        "node-build", "Error: ENOENT: no such file or directory")


def test_owner_cleanup_handles_long_payload_paths_and_refuses_other_targets(tmp_path):
    boundary = tmp_path / "dist"
    target = boundary / ".desktop-shell-build-fixture"
    leaf = target / ("a" * 100) / ("b" * 100) / "payload.dat"
    assert len(str(leaf)) > 260
    internal = assistant_builder._io_path(leaf)
    internal.parent.mkdir(parents=True)
    internal.write_bytes(b"owned")
    desktop_shell._remove_owned_shell_tree(target, within=boundary)
    assert not target.exists()
    outside = _write(tmp_path, "outside/keep.txt", b"keep")
    with pytest.raises(ValueError, match="owner boundary"):
        desktop_shell._remove_owned_shell_tree(outside.parent, within=boundary)
    with pytest.raises(ValueError, match="owner boundary"):
        desktop_shell._remove_owned_shell_tree(boundary, within=boundary)
    assert outside.read_bytes() == b"keep"


def _write_frontend_release(root: Path, *, frontend_tree: str = "d" * 40) -> Path:
    build_key = "e" * 64
    release = root / "web" / ".vibelution-builds" / "release-current"
    (release / "assets").mkdir(parents=True)
    (release / "index.html").write_text("<main>launcher</main>\n", encoding="utf-8")
    (release / "assets" / "launcher.js").write_text("export const launcher = true;\n", encoding="utf-8")
    metadata = {
        "schemaVersion": 2,
        "buildKey": build_key,
        "frontendTree": frontend_tree,
        "sourceCommit": "f" * 40,
    }
    (release / ".vibelution-build.json").write_text(json.dumps(metadata), encoding="utf-8")
    (release.parent / "active.json").write_text(
        json.dumps({"release": release.name, "buildKey": build_key}), encoding="utf-8"
    )
    return release


def _copy_frontend_release(source: Path, target: Path) -> None:
    for path in source.rglob("*"):
        if path.is_file():
            output = target / path.relative_to(source)
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, output)


def _mock_frontend_inspection(monkeypatch, root: Path, *, current: bool = True, release: Path | None = None) -> None:
    active = release or (root / "web" / ".vibelution-builds" / "release-current")
    metadata = json.loads((active / ".vibelution-build.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(
        desktop_shell,
        "inspect_frontend_build",
        lambda project_root: {
            "current": current,
            "buildKey": metadata["buildKey"],
            "dist": str(active),
            "provenance": metadata,
            "buildInputs": {"frontendTree": metadata["frontendTree"]},
        },
    )


def _write_packaged_shell(root: Path, *, tree_hash: str, asar_mtime: float | None = None) -> None:
    exe = desktop_shell.packaged_desktop_exe(root)
    asar = desktop_shell.packaged_asar_path(root)
    provenance = desktop_shell.packaged_provenance_path(root)
    provenance.parent.mkdir(parents=True)
    exe.write_bytes(b"mz")
    asar.write_bytes(b"asar")
    frontend_release = _write_frontend_release(root)
    packaged_frontend = desktop_shell.packaged_frontend_dist(root)
    _copy_frontend_release(frontend_release, packaged_frontend)
    provenance.write_text(json.dumps({
        "assistant": _write_assistant_package(root, exe.parent),
        "electronTreeHash": tree_hash,
        "frontendTreeHash": "d" * 40,
        "frontendContentSha256": desktop_shell._frontend_directory_content_sha256(packaged_frontend),
        "frontendBuildKey": "e" * 64,
        "frontendSourceCommit": "f" * 40,
        "sourceCommit": "a" * 40,
        "schemaVersion": 1,
    }), encoding="utf-8")
    src = root / "desktop" / "electron" / "src"
    src.mkdir(parents=True)
    source_file = src / "main.ts"
    source_file.write_text("export {}\n", encoding="utf-8")
    if asar_mtime is not None:
        import os

        os.utime(asar, (asar_mtime, asar_mtime))
        os.utime(source_file, (asar_mtime - 10, asar_mtime - 10))


def test_inspect_desktop_shell_missing_package_is_stale(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: "a" * 40)
    status = desktop_shell.inspect_desktop_shell(tmp_path)
    assert status["stale"] is True
    assert status["reason"] == "missing_package"
    assert status["activeFrontendReleaseUsable"] is False
    assert status["launchBlocking"] is True


def test_frontend_directory_digest_uses_shared_path_and_byte_sha256_format(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_bytes(b"export{};\n")
    (tmp_path / "index.html").write_bytes(b"<main>v</main>\n")

    assert desktop_shell._frontend_directory_content_sha256(tmp_path) == (
        "62e27c13de01ec035463d06ba40958d43b95919fcc7927dedab721b91998100b"
    )


@pytest.mark.windows
def test_inspect_desktop_shell_provenance_mismatch_is_stale(tmp_path, monkeypatch):
    _write_packaged_shell(tmp_path, tree_hash="b" * 40)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: "a" * 40)
    status = desktop_shell.inspect_desktop_shell(tmp_path)
    assert status["stale"] is True
    assert status["reason"] == "provenance_mismatch"
    assert status["launchBlocking"] is True


@pytest.mark.windows
def test_inspect_desktop_shell_missing_current_electron_tree_is_not_current(tmp_path, monkeypatch):
    _write_packaged_shell(tmp_path, tree_hash="a" * 40, asar_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(
        desktop_shell,
        "_git_tree_hash",
        lambda root, spec: "" if spec == "HEAD:desktop/electron" else "a" * 40,
    )

    status = desktop_shell.inspect_desktop_shell(tmp_path)

    assert status["stale"] is True
    assert status["reason"] == "current_electron_tree_unavailable"
    assert status["launchBlocking"] is True


@pytest.mark.windows
def test_inspect_desktop_shell_current_when_hashes_match(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    status = desktop_shell.inspect_desktop_shell(tmp_path)
    assert status["stale"] is False
    assert status["reason"] == "current"
    assert status["activeFrontendReleaseUsable"] is True
    assert status["launchBlocking"] is False
    assert status["packagedSourceCommit"] == "a" * 40
    assert status["currentCommit"] == tree
    assert status["packagedFrontendContentSha256"] == status["expectedFrontendContentSha256"]


@pytest.mark.windows
def test_inspect_desktop_shell_source_newer_than_asar(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=1_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    newer = tmp_path / "desktop" / "electron" / "src" / "main.ts"
    newer.write_text("export const next = 1;\n", encoding="utf-8")
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(desktop_shell, "_electron_worktree_dirty", lambda root: None)
    status = desktop_shell.inspect_desktop_shell(tmp_path)
    assert status["stale"] is True
    assert status["reason"] == "source_newer_than_asar"
    assert status["launchBlocking"] is True


@pytest.mark.windows
def test_clean_electron_worktree_ignores_newer_timestamps(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=1_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    newer = tmp_path / "desktop" / "electron" / "src" / "main.ts"
    newer.write_text("export const touched = 1;\n", encoding="utf-8")
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(desktop_shell, "_electron_worktree_dirty", lambda root: False)
    status = desktop_shell.inspect_desktop_shell(tmp_path)
    assert status["stale"] is False
    assert status["reason"] == "current"
    assert status["launchBlocking"] is False


@pytest.mark.parametrize("source_mtime,stale", [(1_000, False), (2_000_000_100, True)])
@pytest.mark.windows
def test_dirty_electron_worktree_is_stale_only_when_source_is_newer(tmp_path, monkeypatch, source_mtime, stale):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    source = tmp_path / "desktop" / "electron" / "src" / "main.ts"
    source.write_text("export const edited = 1;\n", encoding="utf-8")
    os.utime(source, (source_mtime, source_mtime))
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(desktop_shell, "_electron_worktree_dirty", lambda root: True)
    status = desktop_shell.inspect_desktop_shell(tmp_path)
    assert status["stale"] is stale
    assert status["reason"] == ("source_newer_than_asar" if stale else "current")
    assert status["launchBlocking"] is stale


@pytest.mark.parametrize("kind", ["packaged", "unpackaged"])
@pytest.mark.parametrize("source_mtime", [1_000, 2_000_000_000])
@pytest.mark.windows
def test_electron_source_mtimes_that_cannot_block_skip_git_status(tmp_path, monkeypatch, kind, source_mtime):
    _write_packaged_shell(tmp_path, tree_hash="a" * 40, asar_mtime=2_000_000_000)
    artifact = desktop_shell.packaged_asar_path(tmp_path)
    if kind == "unpackaged":
        _write_unpackaged_electron(tmp_path, tree_hash="a" * 40, main_mtime=2_000_000_000)
        artifact = desktop_shell.unpackaged_main_js(tmp_path)
    source = tmp_path / desktop_shell.ELECTRON_SRC_RELATIVE / "main.ts"
    os.utime(source, (source_mtime, source_mtime))

    def unexpected(root):
        pytest.fail("Git status cannot change the result when no source timestamp is newer")

    monkeypatch.setattr(desktop_shell, "_electron_worktree_dirty", unexpected)

    assert desktop_shell._electron_sources_newer_than(tmp_path, artifact) is False


@pytest.mark.windows
def test_electron_source_newer_mtime_uses_fresh_git_status_each_time(tmp_path, monkeypatch):
    _write_packaged_shell(tmp_path, tree_hash="a" * 40, asar_mtime=1_000_000)
    source = tmp_path / desktop_shell.ELECTRON_SRC_RELATIVE / "main.ts"
    os.utime(source, (1_000_001, 1_000_001))
    statuses = iter([False, True, None])
    calls = []

    def current_status(root):
        calls.append(root)
        return next(statuses)

    monkeypatch.setattr(desktop_shell, "_electron_worktree_dirty", current_status)
    artifact = desktop_shell.packaged_asar_path(tmp_path)

    assert [desktop_shell._electron_sources_newer_than(tmp_path, artifact) for _ in range(3)] == [False, True, True]
    assert calls == [tmp_path] * 3


@pytest.mark.parametrize("dirty", [False, True, None])
@pytest.mark.parametrize("failure", ["artifact_stat", "source_scan"])
@pytest.mark.windows
def test_electron_mtime_probe_errors_keep_existing_git_fallback(tmp_path, monkeypatch, dirty, failure):
    _write_packaged_shell(tmp_path, tree_hash="a" * 40, asar_mtime=2_000_000_000)
    artifact = desktop_shell.packaged_asar_path(tmp_path)
    source_root = tmp_path / desktop_shell.ELECTRON_SRC_RELATIVE
    calls = []

    def git_status(root):
        calls.append(root)
        return dirty

    monkeypatch.setattr(desktop_shell, "_electron_worktree_dirty", git_status)
    if failure == "artifact_stat":
        stat = Path.stat
        artifact_reads = 0

        def fail_second_artifact_stat(path, *args, **kwargs):
            nonlocal artifact_reads
            if path == artifact:
                artifact_reads += 1
                if artifact_reads == 2:
                    raise PermissionError("artifact metadata unavailable")
            return stat(path, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", fail_second_artifact_stat)
    else:
        rglob = Path.rglob

        def fail_source_scan(path, *args, **kwargs):
            if path == source_root:
                raise PermissionError("source scan unavailable")
            return rglob(path, *args, **kwargs)

        monkeypatch.setattr(Path, "rglob", fail_source_scan)

    if failure == "source_scan" and dirty is not False:
        with pytest.raises(PermissionError, match="source scan unavailable"):
            desktop_shell._electron_sources_newer_than(tmp_path, artifact)
    else:
        assert desktop_shell._electron_sources_newer_than(tmp_path, artifact) is (dirty is not False)
    assert calls == [tmp_path]


@pytest.mark.parametrize("missing", ["artifact", "source"])
def test_electron_mtime_probe_missing_inputs_do_not_query_git(tmp_path, monkeypatch, missing):
    artifact = tmp_path / "artifact.js"
    source_root = tmp_path / desktop_shell.ELECTRON_SRC_RELATIVE
    if missing == "source":
        artifact.write_text("compiled", encoding="utf-8")
    else:
        source_root.mkdir(parents=True)

    def unexpected(root):
        pytest.fail("missing inputs keep the existing false result without Git")

    monkeypatch.setattr(desktop_shell, "_electron_worktree_dirty", unexpected)
    assert desktop_shell._electron_sources_newer_than(tmp_path, artifact) is False


@pytest.mark.windows
def test_inspect_desktop_shell_package_frontend_bytes_must_match_provenance(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    (desktop_shell.packaged_frontend_dist(tmp_path) / "index.html").write_text("<main>tampered</main>\n", encoding="utf-8")

    status = desktop_shell.inspect_desktop_shell(tmp_path)

    assert status["stale"] is True
    assert status["reason"] == "frontend_package_content_mismatch"


@pytest.mark.windows
def test_inspect_desktop_shell_requires_current_frontend_build_inputs(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path, current=False)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)

    status = desktop_shell.inspect_desktop_shell(tmp_path)

    assert status["stale"] is True
    assert status["reason"] == "frontend_source_stale"


@pytest.mark.windows
def test_inspect_desktop_shell_missing_current_frontend_tree_is_not_current(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=2_000_000_000)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(
        desktop_shell,
        "inspect_frontend_build",
        lambda project_root: {
            "current": True,
            "dist": str(tmp_path / "web" / ".vibelution-builds" / "release-current"),
            "provenance": {},
            "buildInputs": {},
        },
    )

    status = desktop_shell.inspect_desktop_shell(tmp_path)

    assert status["stale"] is True
    assert status["reason"] == "current_frontend_tree_unavailable"


@pytest.mark.windows
def test_inspect_desktop_shell_compares_package_to_latest_active_frontend_bytes(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=2_000_000_000)
    release = tmp_path / "web" / ".vibelution-builds" / "release-current"
    _mock_frontend_inspection(monkeypatch, tmp_path, release=release)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    (release / "index.html").write_bytes(b"<main>new active frontend</main>\n")

    status = desktop_shell.inspect_desktop_shell(tmp_path)

    assert status["stale"] is True
    assert status["reason"] == "frontend_release_mismatch"


@pytest.mark.windows
def test_inspect_desktop_shell_requires_packaged_frontend_content_proof(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    provenance_path = desktop_shell.packaged_provenance_path(tmp_path)
    provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
    provenance.pop("frontendContentSha256")
    provenance_path.write_text(json.dumps(provenance), encoding="utf-8")

    status = desktop_shell.inspect_desktop_shell(tmp_path)

    assert status["stale"] is True
    assert status["reason"] == "missing_frontend_provenance"


def _build_shell_with_frontend_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    """Construct a packaged shell whose inspect waterfall lands on ``reason``."""

    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=2_000_000_000)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    release = tmp_path / "web" / ".vibelution-builds" / "release-current"
    if reason == "missing_frontend_provenance":
        _mock_frontend_inspection(monkeypatch, tmp_path)
        provenance_path = desktop_shell.packaged_provenance_path(tmp_path)
        provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
        provenance.pop("frontendContentSha256")
        provenance_path.write_text(json.dumps(provenance), encoding="utf-8")
    elif reason == "frontend_package_content_mismatch":
        _mock_frontend_inspection(monkeypatch, tmp_path)
        (desktop_shell.packaged_frontend_dist(tmp_path) / "index.html").write_text(
            "<main>tampered</main>\n", encoding="utf-8"
        )
    elif reason == "frontend_source_stale":
        _mock_frontend_inspection(monkeypatch, tmp_path, current=False)
    elif reason == "frontend_inspection_failed":
        def _raise(project_root):
            raise RuntimeError("frontend inspection exploded")

        monkeypatch.setattr(desktop_shell, "inspect_frontend_build", _raise)
    elif reason == "current_frontend_tree_unavailable":
        monkeypatch.setattr(
            desktop_shell,
            "inspect_frontend_build",
            lambda project_root: {
                "current": True,
                "dist": str(release),
                "provenance": {},
                "buildInputs": {},
            },
        )
    elif reason == "frontend_release_mismatch":
        _mock_frontend_inspection(monkeypatch, tmp_path)
        (release / "index.html").write_bytes(b"<main>new active frontend</main>\n")
    elif reason == "frontend_source_mismatch":
        _mock_frontend_inspection(monkeypatch, tmp_path)
        provenance_path = desktop_shell.packaged_provenance_path(tmp_path)
        provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
        provenance["frontendTreeHash"] = "e" * 40
        provenance_path.write_text(json.dumps(provenance), encoding="utf-8")
    else:
        raise AssertionError(f"unsupported frontend reason: {reason}")


@pytest.mark.parametrize("reason", sorted(desktop_shell.FRONTEND_ONLY_STALE_REASONS))
@pytest.mark.windows
def test_inspect_desktop_shell_frontend_reasons_follow_active_release_availability(tmp_path, monkeypatch, reason):
    _build_shell_with_frontend_reason(tmp_path, monkeypatch, reason)

    status = desktop_shell.inspect_desktop_shell(tmp_path)

    assert status["stale"] is True
    assert status["reason"] == reason
    assert status["activeFrontendReleaseUsable"] is True
    assert status["launchBlocking"] is False
    assert desktop_shell.inspect_desktop_shell_launch_readiness(tmp_path)["launchBlocking"] is False

    # Without a usable workspace active release the packaged launcher window
    # would serve the stale packaged snapshot, so the same reason blocks again.
    (tmp_path / "web" / ".vibelution-builds" / "active.json").unlink()
    blocked = desktop_shell.inspect_desktop_shell(tmp_path)
    assert blocked["stale"] is True
    assert blocked["reason"] == reason
    assert blocked["activeFrontendReleaseUsable"] is False
    assert blocked["launchBlocking"] is True
    launch = desktop_shell.inspect_desktop_shell_launch_readiness(tmp_path)
    assert launch["launchBlocking"] is True
    assert launch["reason"] == reason


@pytest.mark.windows
def test_launch_readiness_does_not_hash_frontends_when_active_release_is_usable(tmp_path, monkeypatch):
    _write_packaged_shell(tmp_path, tree_hash="a" * 40, asar_mtime=2_000_000_000)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: "a" * 40)

    def unexpected(*args, **kwargs):
        pytest.fail("launch readiness must leave frontend diagnostics to the existing owners")

    monkeypatch.setattr(desktop_shell, "inspect_frontend_build", unexpected)
    monkeypatch.setattr(desktop_shell, "_frontend_directory_content_sha256", unexpected)
    result = desktop_shell.inspect_desktop_shell_launch_readiness(tmp_path)
    assert result["launchBlocking"] is False
    assert result["reason"] == "active_frontend_release"
    # This narrow result must not claim that the full package is fresh.
    assert "stale" not in result


@pytest.mark.windows
def test_launch_readiness_rechecks_active_release_after_electron_inspection(tmp_path, monkeypatch):
    _write_packaged_shell(tmp_path, tree_hash="a" * 40, asar_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: "a" * 40)
    (desktop_shell.packaged_frontend_dist(tmp_path) / "index.html").write_text("tampered", encoding="utf-8")

    def remove_active(root):
        (root / "web" / ".vibelution-builds" / "active.json").unlink(missing_ok=True)
        return False

    monkeypatch.setattr(desktop_shell, "_electron_sources_newer_than_asar", remove_active)
    result = desktop_shell.inspect_desktop_shell_launch_readiness(tmp_path)
    assert result["launchBlocking"] is True
    assert result["reason"] == "frontend_package_content_mismatch"


@pytest.mark.parametrize("fault,reason", [
    ("package", "missing_package"),
    ("provenance", "missing_provenance"),
    ("current_tree", "current_electron_tree_unavailable"),
    ("tree_mismatch", "provenance_mismatch"),
    ("source_newer", "source_newer_than_asar"),
])
@pytest.mark.windows
def test_launch_readiness_retains_every_electron_package_blocker(tmp_path, monkeypatch, fault, reason):
    _write_packaged_shell(tmp_path, tree_hash="a" * 40, asar_mtime=2_000_000_000)
    electron_exe = _write_unpackaged_electron(tmp_path, tree_hash="a" * 40, main_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    current_tree = "" if fault == "current_tree" else "b" * 40 if fault == "tree_mismatch" else "a" * 40
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: current_tree)
    monkeypatch.setattr(desktop_shell, "_electron_sources_newer_than_asar", lambda root: fault == "source_newer")
    if fault == "package":
        desktop_shell.packaged_asar_path(tmp_path).unlink()
    elif fault == "provenance":
        desktop_shell.packaged_provenance_path(tmp_path).write_text("{}", encoding="utf-8")
    full = desktop_shell.inspect_desktop_shell(tmp_path)
    launch = desktop_shell.inspect_desktop_shell_launch_readiness(tmp_path)
    assert launch["launchBlocking"] is full["launchBlocking"] is True
    assert launch["reason"] == full["reason"] == reason
    monkeypatch.setattr(desktop_shell, "ensure_unpackaged_electron", lambda root: {"currentElectronTree": current_tree})
    selected = desktop_shell.resolve_desktop_shell_launch(tmp_path)
    assert selected["kind"] == "unpackaged"
    assert selected["args"][0] == str(electron_exe)


def test_refresh_lock_reclaims_dead_holder_without_unlink_race(tmp_path, monkeypatch):
    lock_path = desktop_shell._refresh_lock_path(tmp_path)
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text(
        json.dumps({"pid": 99123, "startedAt": "2026-08-22T00:00:00Z"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: False)

    assert desktop_shell._acquire_desktop_shell_refresh_lock(tmp_path) is True
    payload = json.loads(lock_path.read_text(encoding="utf-8"))
    assert payload["pid"] == desktop_shell.os.getpid()
    assert not list(lock_path.parent.glob(f"{lock_path.name}.stale-*"))


def test_refresh_lock_keeps_live_holder_and_foreign_release_is_ignored(tmp_path, monkeypatch):
    lock_path = desktop_shell._refresh_lock_path(tmp_path)
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text(
        json.dumps({"pid": 99124, "startedAt": "2026-01-01T00:00:00Z"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: True)
    # The holder process predates the lock, so it is the real holder, not a
    # recycled PID.
    monkeypatch.setattr(desktop_shell, "_process_create_time", lambda pid: 0.0)

    assert desktop_shell._acquire_desktop_shell_refresh_lock(tmp_path) is False
    desktop_shell._release_desktop_shell_refresh_lock(tmp_path)
    assert lock_path.is_file()


def test_refresh_lock_stale_when_holder_pid_is_dead(tmp_path, monkeypatch):
    lock_path = desktop_shell._refresh_lock_path(tmp_path)
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text(
        json.dumps({"pid": 99127, "startedAt": "2026-09-30T07:00:00+00:00"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: False)

    assert desktop_shell._refresh_lock_is_stale(lock_path) is True


def test_refresh_lock_live_holder_predating_lock_is_not_stale(tmp_path, monkeypatch):
    lock_path = desktop_shell._refresh_lock_path(tmp_path)
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text(
        json.dumps({"pid": 99128, "startedAt": "2026-09-30T07:00:00+00:00"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: True)
    started_epoch = datetime(2026, 9, 30, 7, 0, 0, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(desktop_shell, "_process_create_time", lambda pid: started_epoch - 100.0)

    assert desktop_shell._refresh_lock_is_stale(lock_path) is False


def test_refresh_lock_keeps_holder_created_within_reuse_tolerance(tmp_path, monkeypatch):
    lock_path = desktop_shell._refresh_lock_path(tmp_path)
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text(
        json.dumps({"pid": 99129, "startedAt": "2026-09-30T07:00:00+00:00"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: True)
    started_epoch = datetime(2026, 9, 30, 7, 0, 0, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(desktop_shell, "_process_create_time", lambda pid: started_epoch + 2.0)

    assert desktop_shell._refresh_lock_is_stale(lock_path) is False


def test_refresh_lock_stale_when_create_time_exceeds_reuse_tolerance(tmp_path, monkeypatch):
    lock_path = desktop_shell._refresh_lock_path(tmp_path)
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text(
        json.dumps({"pid": 99130, "startedAt": "2026-09-30T07:00:00+00:00"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: True)
    started_epoch = datetime(2026, 9, 30, 7, 0, 0, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(desktop_shell, "_process_create_time", lambda pid: started_epoch + 10.0)

    assert desktop_shell._refresh_lock_is_stale(lock_path) is True


def test_refresh_lock_conservative_when_holder_create_time_unknown(tmp_path, monkeypatch):
    lock_path = desktop_shell._refresh_lock_path(tmp_path)
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text(
        json.dumps({"pid": 99131, "startedAt": "2026-01-01T00:00:00Z"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(desktop_shell, "_process_create_time", lambda pid: None)

    assert desktop_shell._refresh_lock_is_stale(lock_path) is False


def test_refresh_lock_conservative_when_live_holder_has_no_started_at(tmp_path, monkeypatch):
    lock_path = desktop_shell._refresh_lock_path(tmp_path)
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text(json.dumps({"pid": 99132}), encoding="utf-8")
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(desktop_shell, "_process_create_time", lambda pid: None)

    assert desktop_shell._refresh_lock_is_stale(lock_path) is False


def test_refresh_lock_reclaims_recycled_pid_created_after_lock(tmp_path, monkeypatch):
    """A live PID created after the lock was taken is a recycled PID.

    Regression for the 2026-09-30 leak: a hard-killed scheduler left the lock
    behind, Windows handed its PID to an unrelated conhost.exe, and the
    refresh lock then blocked restarts forever.
    """

    pytest.importorskip("psutil")
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        **no_window_subprocess_kwargs(),
    )
    try:
        import psutil

        child_create_time = psutil.Process(child.pid).create_time()
        lock_path = desktop_shell._refresh_lock_path(tmp_path)
        lock_path.parent.mkdir(parents=True)
        stale_started_at = (
            datetime.fromtimestamp(child_create_time, tz=timezone.utc) - timedelta(seconds=60)
        ).isoformat()
        lock_path.write_text(
            json.dumps({"pid": child.pid, "startedAt": stale_started_at}),
            encoding="utf-8",
        )
        monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: True)

        assert desktop_shell._refresh_lock_is_stale(lock_path) is True
        assert desktop_shell._acquire_desktop_shell_refresh_lock(tmp_path) is True
    finally:
        child.kill()
        child.wait(timeout=10)


def test_process_create_time_uses_psutil(monkeypatch):
    class FakeProcess:
        def create_time(self) -> float:
            return 1234.5

    class FakePsutil:
        @staticmethod
        def Process(pid: int) -> FakeProcess:
            assert pid == 42
            return FakeProcess()

    monkeypatch.setitem(sys.modules, "psutil", FakePsutil)
    assert desktop_shell._process_create_time(42) == 1234.5
    assert desktop_shell._process_create_time(0) is None


def test_process_create_time_returns_none_without_psutil(monkeypatch):
    monkeypatch.setitem(sys.modules, "psutil", None)
    assert desktop_shell._process_create_time(42) is None


def test_refresh_lock_does_not_quarantine_fresh_lock_after_stale_observation(tmp_path, monkeypatch):
    lock_path = desktop_shell._refresh_lock_path(tmp_path)
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text(
        json.dumps({"pid": 99125, "startedAt": "2026-01-01T00:00:00Z"}),
        encoding="utf-8",
    )
    calls = 0

    def stale_check_with_racing_fresh_lock(path):
        nonlocal calls
        calls += 1
        path.write_text(
            json.dumps({"pid": 99126, "startedAt": "2026-08-22T00:00:00Z"}),
            encoding="utf-8",
        )
        return True

    monkeypatch.setattr(desktop_shell, "_refresh_lock_is_stale", stale_check_with_racing_fresh_lock)

    assert desktop_shell._quarantine_stale_refresh_lock(lock_path) is False
    assert calls == 1
    assert json.loads(lock_path.read_text(encoding="utf-8"))["pid"] == 99126


@pytest.mark.skipif(
    os.name != "nt",
    reason="no_window_subprocess_kwargs intentionally drops creationflags on "
    "POSIX, where the console-free spawn policy does not apply",
)
def test_schedule_desktop_shell_refresh_spawns_pythonw_helper(tmp_path, monkeypatch):
    captured: dict[str, object] = {}

    class FakePopen:
        def __init__(self, args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            self.pid = 321

    python = tmp_path / "python.exe"
    python.write_text("", encoding="utf-8")
    pythonw = tmp_path / "pythonw.exe"
    pythonw.write_text("", encoding="utf-8")
    monkeypatch.setattr(desktop_shell.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(desktop_shell, "_new_scheduled_helper_job", lambda: None)
    monkeypatch.setattr(desktop_shell, "_resume_scheduled_helper", lambda _process: None)
    result = desktop_shell.schedule_desktop_shell_refresh(
        wait_pid=44,
        then_lifecycle="start",
        project_root=tmp_path,
        python_executable=str(python),
    )
    args = captured["args"]
    assert args[0] == str(pythonw)
    assert "--action" in args
    assert args[args.index("--action") + 1] == "refresh-desktop-shell"
    assert args[args.index("--wait-pid") + 1] == "44"
    assert args[args.index("--then-lifecycle") + 1] == "start"
    assert captured["kwargs"]["stdin"] is desktop_shell.subprocess.DEVNULL
    flags = int(captured["kwargs"].get("creationflags") or 0)
    assert flags & int(getattr(desktop_shell.subprocess, "CREATE_NO_WINDOW", 0x08000000))
    assert flags & desktop_shell.CREATE_SUSPENDED
    assert result["helperPid"] == 321
    assert result["scheduled"] is True


@pytest.mark.skipif(os.name != "nt", reason="Job Object breakaway denial is Windows-only")
def test_schedule_desktop_shell_refresh_retries_without_job_breakaway(tmp_path, monkeypatch):
    captured: list[int] = []

    class FakePopen:
        def __init__(self, args, **kwargs):
            flags = int(kwargs.get("creationflags") or 0)
            captured.append(flags)
            if flags & desktop_shell.CREATE_BREAKAWAY_FROM_JOB:
                error = PermissionError(13, "拒绝访问。")
                error.winerror = 5
                raise error
            self.pid = 654

    python = tmp_path / "python.exe"
    python.write_text("", encoding="utf-8")
    pythonw = tmp_path / "pythonw.exe"
    pythonw.write_text("", encoding="utf-8")
    monkeypatch.setattr(desktop_shell.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(desktop_shell, "_new_scheduled_helper_job", lambda: None)
    monkeypatch.setattr(desktop_shell, "_resume_scheduled_helper", lambda _process: None)
    result = desktop_shell.schedule_desktop_shell_refresh(
        wait_pid=44,
        then_lifecycle="start",
        project_root=tmp_path,
        python_executable=str(python),
    )
    assert result["scheduled"] is True
    assert result["helperPid"] == 654
    assert len(captured) == 2
    assert captured[0] & desktop_shell.CREATE_BREAKAWAY_FROM_JOB
    assert not captured[1] & desktop_shell.CREATE_BREAKAWAY_FROM_JOB
    assert captured[1] & desktop_shell.CREATE_SUSPENDED


def test_schedule_desktop_shell_refresh_skips_during_recent_failure(tmp_path, monkeypatch):
    desktop_shell.record_desktop_shell_refresh_failure(
        tmp_path,
        reason="rebuild_failed",
        detail="EBUSY",
    )

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("refresh helper should not spawn during cooldown")

    monkeypatch.setattr(desktop_shell.subprocess, "Popen", fail_if_called)
    result = desktop_shell.schedule_desktop_shell_refresh(wait_pid=44, project_root=tmp_path)
    assert result["scheduled"] is False
    assert result["reason"] == "refresh_cooldown"


def test_schedule_desktop_shell_refresh_force_bypasses_recent_failure(tmp_path, monkeypatch):
    desktop_shell.record_desktop_shell_refresh_failure(
        tmp_path,
        reason="rebuild_failed",
        detail="EBUSY",
    )

    class FakePopen:
        def __init__(self, args, **kwargs):
            self.pid = 654

    monkeypatch.setattr(desktop_shell.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(desktop_shell, "_new_scheduled_helper_job", lambda: None)
    monkeypatch.setattr(desktop_shell, "_resume_scheduled_helper", lambda _process: None)
    result = desktop_shell.schedule_desktop_shell_refresh(wait_pid=44, project_root=tmp_path, force=True)
    assert result["scheduled"] is True
    assert result["helperPid"] == 654
    assert desktop_shell.recent_desktop_shell_refresh_failure(tmp_path) is None


def test_run_desktop_shell_refresh_packaged_kind_promotes_even_from_unpackaged_shell(tmp_path, monkeypatch):
    """shell_kind=packaged must walk rebuild/promote, never the unpackaged path.

    The unpackaged rebuild-and-start defect: a running unpackaged shell
    scheduled its replacement with shell_kind=unpackaged, so the helper
    re-ensured the unpackaged bundle and the freshly built packaged shell was
    never promoted. The Electron side now forces "packaged" for that intent.
    """
    calls: list[str] = []

    def fail_unpackaged(*_args, **_kwargs):
        raise AssertionError("shell_kind=packaged must not take the unpackaged ensure/launch path")

    def fake_rebuild(*_args, **_kwargs):
        calls.append("rebuild")
        return {"rebuilt": True}

    def fake_launch_packaged(*, project_root, then_lifecycle="", open_workbench=False, expect_primary=False):
        calls.append(f"launch_packaged:{then_lifecycle}:{open_workbench}:{expect_primary}")
        return {"launched": True, "pid": 11}

    monkeypatch.setattr(desktop_shell, "ensure_unpackaged_electron", fail_unpackaged)
    monkeypatch.setattr(desktop_shell, "launch_desktop_shell", fail_unpackaged)
    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", fake_rebuild)
    monkeypatch.setattr(desktop_shell, "launch_packaged_desktop_shell", fake_launch_packaged)

    result = desktop_shell.run_desktop_shell_refresh(
        wait_pid=0,
        then_lifecycle="rebuild-and-start",
        project_root=tmp_path,
        shell_kind="packaged",
    )
    assert result["refreshed"] is True
    # The refresh relaunch must demand a primary shell, never a bow-out instance.
    assert calls == ["rebuild", "launch_packaged:rebuild-and-start:True:True"]


def test_run_desktop_shell_refresh_default_kind_keeps_packaged_promotion(tmp_path, monkeypatch):
    """Empty shell_kind (tray restart-all) keeps the packaged promotion path."""
    calls: list[str] = []

    def fake_rebuild(*_args, **_kwargs):
        calls.append("rebuild")
        return {"rebuilt": True}

    def fake_launch_packaged(*, project_root, then_lifecycle="", open_workbench=False, expect_primary=False):
        calls.append(f"launch_packaged:{then_lifecycle}:{open_workbench}:{expect_primary}")
        return {"launched": True, "pid": 12}

    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", fake_rebuild)
    monkeypatch.setattr(desktop_shell, "launch_packaged_desktop_shell", fake_launch_packaged)

    result = desktop_shell.run_desktop_shell_refresh(wait_pid=0, project_root=tmp_path)
    assert result["refreshed"] is True
    assert calls == ["rebuild", "launch_packaged::True:True"]


@pytest.mark.parametrize("shell_kind", ["packaged", "unpackaged"])
def test_refresh_preserves_request_operation_and_explicit_handoff_owner(tmp_path, monkeypatch, shell_kind):
    launches = []
    request_id = "launch_" + "a" * 32
    monkeypatch.setattr(desktop_shell, "_wait_for_pid_exit", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(desktop_shell, "_expected_create_time_for_pid", lambda *_args: 1)
    monkeypatch.setattr(desktop_shell, "_verified_live_desktop_shell_owner", lambda *_args: None)
    monkeypatch.setattr(desktop_shell, "inspect_desktop_shell", lambda *_args: {"stale": False, "reason": "current"})
    monkeypatch.setattr(desktop_shell, "ensure_unpackaged_electron", lambda *_args: {})
    monkeypatch.setattr(desktop_shell, "launch_packaged_desktop_shell", lambda **kwargs: launches.append(kwargs) or {"launched": True, "pid": 22})
    monkeypatch.setattr(desktop_shell, "launch_desktop_shell", lambda **kwargs: launches.append(kwargs) or {"launched": True, "pid": 22})
    result = desktop_shell.run_desktop_shell_refresh(project_root=tmp_path, wait_pid=11,
        shell_kind=shell_kind, then_lifecycle="start", launch_request_id=request_id, launch_request_operation="restart")
    assert result["refreshed"] is True
    assert launches[0]["then_lifecycle"] == "start"
    assert launches[0]["launch_request_id"] == request_id
    assert launches[0]["launch_request_operation"] == "restart"
    assert launches[0]["launch_request_handoff_pid"] == 11


def test_desktop_request_cli_args_keep_request_separate_from_restored_lifecycle():
    request_id = "launch_" + "b" * 32
    assert desktop_shell._desktop_launch_request_args(request_id, "restart", 123) == [
        "--launch-request-id", request_id, "--launch-request-operation", "restart", "--launch-request-handoff-pid", "123"]
    with pytest.raises(ValueError):
        desktop_shell._desktop_launch_request_args("../../escape", "restart", 123)


def test_refresh_scheduler_forwards_request_metadata_to_the_existing_helper(tmp_path, monkeypatch):
    captured = []
    request_id = "launch_" + "c" * 32
    monkeypatch.setattr(desktop_shell, "_retry_pending_scheduled_helper_retirements", lambda *_args: True)
    monkeypatch.setattr(desktop_shell, "recent_desktop_shell_refresh_failure", lambda *_args: None)
    monkeypatch.setattr(desktop_shell, "_acquire_desktop_shell_refresh_lock", lambda *_args: True)
    monkeypatch.setattr(desktop_shell, "_start_scheduled_desktop_shell_helper", lambda args, **_kwargs: captured.extend(args) or 88)
    result = desktop_shell.schedule_desktop_shell_refresh(project_root=tmp_path, wait_pid=123,
        then_lifecycle="start", launch_request_id=request_id, launch_request_operation="restart")
    assert result["scheduled"] is True
    assert captured[captured.index("--wait-pid") + 1] == "123"
    assert captured[captured.index("--launch-request-id") + 1] == request_id
    assert captured[captured.index("--launch-request-operation") + 1] == "restart"


def test_run_desktop_shell_refresh_unpackaged_kind_keeps_unpackaged_relaunch(tmp_path, monkeypatch):
    """Plain unpackaged relaunch semantics stay pinned (restart keeps its kind)."""
    calls: list[str] = []

    def fake_ensure(*_args, **_kwargs):
        calls.append("ensure_unpackaged")
        return {"rebuilt": False}

    def fake_launch(*_args, prefer="", then_lifecycle="", **_kwargs):
        calls.append(f"launch:{prefer}:{then_lifecycle}")
        return {"launched": True, "pid": 13}

    def fail_rebuild(*_args, **_kwargs):
        raise AssertionError("shell_kind=unpackaged must not rebuild the packaged shell")

    monkeypatch.setattr(desktop_shell, "ensure_unpackaged_electron", fake_ensure)
    monkeypatch.setattr(desktop_shell, "launch_desktop_shell", fake_launch)
    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", fail_rebuild)

    result = desktop_shell.run_desktop_shell_refresh(
        wait_pid=0,
        then_lifecycle="restart",
        project_root=tmp_path,
        shell_kind="unpackaged",
    )
    assert result["refreshed"] is True
    assert result["kind"] == "unpackaged"
    assert calls == ["ensure_unpackaged", "launch:unpackaged:restart"]


def test_run_desktop_shell_refresh_rebuild_failure_still_launches_packaged_shell(tmp_path, monkeypatch):
    """Contract: a failed rebuild must not leave the workspace shell-less.

    Incident shape: the old shell already exited, the rebuild failed with
    "still stale after rebuild", and the helper returned without relaunching.
    The packaged exe still exists, so the helper must bring the shell back
    (even from the stale package) with the requested recovery lifecycle.
    """
    exe = desktop_shell.packaged_desktop_exe(tmp_path)
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"mz")
    events: list[tuple[str, dict]] = []
    launches: list[dict] = []

    def fail_rebuild(*_args, **_kwargs):
        raise RuntimeError("desktop shell is still stale after rebuild: frontend_source_mismatch")

    def fake_launch(**kwargs):
        launches.append(kwargs)
        return {"launched": True, "pid": 21}

    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", fail_rebuild)
    monkeypatch.setattr(desktop_shell, "launch_packaged_desktop_shell", fake_launch)
    monkeypatch.setattr(
        desktop_shell, "_append_refresh_log", lambda _root, event, **fields: events.append((event, fields))
    )

    result = desktop_shell.run_desktop_shell_refresh(wait_pid=0, then_lifecycle="start", project_root=tmp_path)
    assert result["refreshed"] is False
    assert result["reason"] == "rebuild_failed"
    assert result["fallbackLaunch"]["pid"] == 21
    # Even the recovery launch demands a primary: a shell that came up during
    # the failed build must not receive a bow-out instance.
    assert launches == [{"project_root": tmp_path, "then_lifecycle": "start", "open_workbench": True, "expect_primary": True}]
    names = [name for name, _fields in events]
    assert "refresh.aborted" in names
    assert "refresh.fallback_launch" in names
    assert "refresh.aborted_no_shell" not in names
    # The cooldown marker stays recorded: the rebuild really did fail.
    assert desktop_shell.recent_desktop_shell_refresh_failure(tmp_path) is not None


def test_run_desktop_shell_refresh_rebuild_failure_without_exe_aborts_with_warning(tmp_path, monkeypatch):
    """Contract: only a missing packaged exe may abort without relaunching."""
    events: list[tuple[str, dict]] = []

    def fail_rebuild(*_args, **_kwargs):
        raise RuntimeError("promote rejected: frontend_release_mismatch")

    def fail_launch(*_args, **_kwargs):
        raise AssertionError("must not launch when the packaged exe is missing")

    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", fail_rebuild)
    monkeypatch.setattr(desktop_shell, "launch_packaged_desktop_shell", fail_launch)
    monkeypatch.setattr(
        desktop_shell, "_append_refresh_log", lambda _root, event, **fields: events.append((event, fields))
    )

    result = desktop_shell.run_desktop_shell_refresh(wait_pid=0, then_lifecycle="start", project_root=tmp_path)
    assert result["refreshed"] is False
    assert result["reason"] == "rebuild_failed"
    assert "fallbackLaunch" not in result
    names = [name for name, _fields in events]
    assert "refresh.aborted_no_shell" in names
    assert "refresh.fallback_launch" not in names


def test_refresh_log_adds_utc_millisecond_timestamp_and_keeps_fields(tmp_path, monkeypatch):
    runtime_root = tmp_path / ".runtime"
    monkeypatch.setattr(
        "vibelution_storage.resolve_active_project_storage_paths",
        lambda _root: types.SimpleNamespace(runtime=runtime_root),
    )

    desktop_shell._append_refresh_log(tmp_path, "refresh.finished", wait_pid=7, launch_confirmed=True)

    log_path = runtime_root / "launcher" / "desktop-shell-refresh.log"
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    timestamp = payload.pop("ts")
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", timestamp)
    assert payload == {"event": "refresh.finished", "wait_pid": 7, "launch_confirmed": True}


def test_run_desktop_shell_refresh_packaged_relaunch_opens_workbench(tmp_path, monkeypatch):
    """Contract: a packaged replacement shell must come up with the workbench.

    The unpackaged branch always relaunches with open_workbench=True; the
    packaged branch previously spawned only `exe --workspace --local-debugging`,
    so an empty then_lifecycle left the new shell as a bare tray with nothing
    started. The refresh packaged launch now carries the same semantics.
    """
    launches: list[dict] = []

    def fake_rebuild(*_args, **_kwargs):
        return {"rebuilt": True}

    def fake_launch(**kwargs):
        launches.append(kwargs)
        return {"launched": True, "pid": 31}

    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", fake_rebuild)
    monkeypatch.setattr(desktop_shell, "launch_packaged_desktop_shell", fake_launch)

    result = desktop_shell.run_desktop_shell_refresh(wait_pid=0, project_root=tmp_path)
    assert result["refreshed"] is True
    assert launches == [{"project_root": tmp_path, "then_lifecycle": "", "open_workbench": True, "expect_primary": True}]


def test_launch_packaged_desktop_shell_appends_open_workbench_flag(tmp_path, monkeypatch):
    exe = desktop_shell.packaged_desktop_exe(tmp_path)
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"mz")
    captured: dict[str, object] = {}

    class FakePopen:
        def __init__(self, args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            self.pid = 78

    monkeypatch.setattr(desktop_shell.subprocess, "Popen", FakePopen)
    _confirm_spawn_as_owner(monkeypatch)
    result = desktop_shell.launch_packaged_desktop_shell(project_root=tmp_path, open_workbench=True)
    args = captured["args"]
    assert args[0] == str(exe)
    assert "--open-workbench" in args
    assert args[-1] == "--open-workbench"
    assert result["pid"] == 78
    assert result["openWorkbench"] is True
    without_flag = desktop_shell.launch_packaged_desktop_shell(project_root=tmp_path, then_lifecycle="start")
    second_args = captured["args"]
    assert "--open-workbench" not in second_args
    assert second_args[-1] == "start"
    assert without_flag["openWorkbench"] is False


@pytest.mark.skipif(
    os.name != "nt",
    reason="no_window_subprocess_kwargs intentionally drops creationflags on "
    "POSIX, where the console-free spawn policy does not apply",
)
def test_schedule_desktop_shell_refresh_forwards_shell_kind(tmp_path, monkeypatch):
    captured: dict[str, object] = {}

    class FakePopen:
        def __init__(self, args, **kwargs):
            captured["args"] = args
            self.pid = 322

    python = tmp_path / "python.exe"
    python.write_text("", encoding="utf-8")
    monkeypatch.setattr(desktop_shell.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(desktop_shell, "_new_scheduled_helper_job", lambda: None)
    monkeypatch.setattr(desktop_shell, "_resume_scheduled_helper", lambda _process: None)
    result = desktop_shell.schedule_desktop_shell_refresh(
        wait_pid=44,
        then_lifecycle="rebuild-and-start",
        project_root=tmp_path,
        python_executable=str(python),
        shell_kind="packaged",
    )
    args = captured["args"]
    assert args[args.index("--shell-kind") + 1] == "packaged"
    assert args[args.index("--then-lifecycle") + 1] == "rebuild-and-start"
    assert result["scheduled"] is True
    assert result["helperPid"] == 322


def test_recent_desktop_shell_refresh_failure_blocks_inspect(tmp_path):
    desktop_shell.record_desktop_shell_refresh_failure(
        tmp_path,
        reason="rebuild_failed",
        detail="EBUSY",
    )
    status = desktop_shell.inspect_desktop_shell(tmp_path)
    assert status["refreshBlocked"] is True
    assert status["refreshBlockedReason"] == "rebuild_failed"


def test_launch_packaged_desktop_shell_does_not_hide_gui(tmp_path, monkeypatch):
    exe = desktop_shell.packaged_desktop_exe(tmp_path)
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"mz")
    captured: dict[str, object] = {}

    class FakePopen:
        def __init__(self, args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            self.pid = 77

    monkeypatch.setattr(desktop_shell.subprocess, "Popen", FakePopen)
    _confirm_spawn_as_owner(monkeypatch)
    result = desktop_shell.launch_packaged_desktop_shell(project_root=tmp_path, then_lifecycle="start")
    args = captured["args"]
    assert args[0] == str(exe)
    assert "--local-debugging" in args
    assert "--workspace" in args
    assert args[-1] == "start"
    assert "startupinfo" not in captured["kwargs"]
    assert result["pid"] == 77


@pytest.mark.usefixtures("windows_package_host")
def test_desktop_shell_package_build_uses_direct_owned_builder_entry(tmp_path, monkeypatch):
    ran: dict[str, object] = {}

    def fake_owned(command, **kwargs):
        ran["command"] = command
        ran["kwargs"] = kwargs
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(desktop_shell, "_node_command", lambda: r"C:\nodejs\node.exe")
    monkeypatch.setattr(desktop_shell, "_build_assistant_payload", lambda *args, **kwargs: "c" * 64)
    monkeypatch.setattr(desktop_shell, "_run_owned_process", fake_owned)
    session = desktop_shell._run_desktop_shell_package_build(
        tmp_path,
        mode="dir",
        deadline=desktop_shell.time.monotonic() + 30,
    )
    command = ran["command"]
    kwargs = ran["kwargs"]
    assert command[0] == r"C:\nodejs\node.exe"
    assert command[1].endswith("buildDesktopPackage.js")
    assert command[-2:] == ["--mode", "dir"]
    assert kwargs["env"]["VIBELUTION_DESKTOP_BUILD_ROOT"] == str(session)
    assert kwargs["env"]["VIBELUTION_DESKTOP_BUILD_MANAGED"] == "1"
    assert kwargs["env"]["TEMP"] == str(tmp_path / ".runtime" / "tmp" / "desktop-shell-build")
    assert kwargs["env"]["TMP"] == kwargs["env"]["TEMP"]
    assert kwargs["deadline"] > desktop_shell.time.monotonic()
    shutil.rmtree(session, ignore_errors=True)


def test_shell_refresh_pins_the_prepared_frontend_release(tmp_path, monkeypatch):
    from core.launcher import frontend_build

    release = frontend_build.frontend_releases_dir(tmp_path) / "release-pin"
    (release / "assets").mkdir(parents=True)
    (release / "index.html").write_text('<script src="/assets/app.js"></script>', encoding="utf-8")
    (release / "assets" / "app.js").write_text("prepared", encoding="utf-8")
    (release / ".vibelution-build.json").write_text(
        json.dumps({"schemaVersion": frontend_build.BUILD_SCHEMA_VERSION, "buildKey": "pin-key"}),
        encoding="utf-8",
    )
    frontend_build.active_release_path(tmp_path).write_text(
        json.dumps({"schemaVersion": 2, "release": release.name, "buildKey": "pin-key"}),
        encoding="utf-8",
    )
    monkeypatch.delenv(frontend_build.FRONTEND_BUILD_PIN_ENV, raising=False)
    monkeypatch.delenv(frontend_build.FRONTEND_BUILD_PIN_EXPIRES_ENV, raising=False)
    marker = frontend_build.frontend_build_pin_marker_path(tmp_path)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("previous-pin", encoding="utf-8")
    desktop_shell._pin_prepared_frontend_release(tmp_path)
    assert os.environ[frontend_build.FRONTEND_BUILD_PIN_ENV] == "pin-key"
    assert float(os.environ[frontend_build.FRONTEND_BUILD_PIN_EXPIRES_ENV]) > time.time()
    assert not marker.exists()


@pytest.mark.parametrize("first_stage", ["assistant", "electron"])
@pytest.mark.usefixtures("windows_package_host")
def test_package_build_retirement_failure_keeps_lock_and_stage_until_retry(tmp_path, monkeypatch, first_stage):
    class FakeProcess:
        returncode = 0

        def wait(self, timeout=None):
            return 0

    class FakeOwner:
        def __init__(self):
            self.process = FakeProcess()
            self.fail_close = True
            self.close_calls = 0

        def close(self, *, timeout):
            self.close_calls += 1
            if self.fail_close:
                raise RuntimeError("synthetic process tree still active")

    owner = FakeOwner()
    monkeypatch.setattr(desktop_shell, "_node_command", lambda: "node")
    if first_stage == "electron":
        monkeypatch.setattr(desktop_shell, "_build_assistant_payload", lambda *args, **kwargs: "c" * 64)
    monkeypatch.setattr(desktop_shell, "uuid4", lambda: types.SimpleNamespace(hex="retirement"))

    def spawn(_command, **kwargs):
        session = Path(kwargs["env"]["VIBELUTION_DESKTOP_BUILD_ROOT"])
        session.mkdir(parents=True)
        return owner

    monkeypatch.setattr(desktop_shell.OwnedProcess, "spawn", spawn)
    with pytest.raises(desktop_shell.BuildProcessRetirementError, match="could not be confirmed"):
        desktop_shell.build_desktop_shell_package(tmp_path)

    session = tmp_path / "dist" / ".desktop-shell-build-retirement"
    lock = desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE)
    assert session.is_dir()
    assert lock.is_file()
    assert owner.close_calls == desktop_shell.DESKTOP_SHELL_BUILD_CLOSE_RETRIES

    owner.fail_close = False
    desktop_shell._ensure_desktop_shell_build_lock(
        tmp_path,
        deadline=desktop_shell.time.monotonic() + 5,
    )
    assert owner.close_calls == desktop_shell.DESKTOP_SHELL_BUILD_CLOSE_RETRIES + 1
    assert not session.exists()
    assert desktop_shell._desktop_shell_lock_owned_by_current_process(
        tmp_path,
        lock_relative=desktop_shell.PREBUILD_LOCK_RELATIVE,
    )
    desktop_shell._release_desktop_shell_refresh_lock(
        tmp_path,
        lock_relative=desktop_shell.PREBUILD_LOCK_RELATIVE,
    )


@pytest.mark.parametrize(
    ("mode", "relative_output"),
    [
        ("dir", desktop_shell.PACKAGED_EXE_RELATIVE.parent),
        ("staging", desktop_shell.STAGING_WIN_UNPACKED_RELATIVE),
    ],
)
@pytest.mark.windows
def test_package_build_reports_published_windows_output(tmp_path, monkeypatch, mode, relative_output):
    tree = "a" * 40
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    _stub_desktop_shell_package_build(monkeypatch, tmp_path, tree_hash=tree)

    result = desktop_shell.build_desktop_shell_package(tmp_path, mode=mode)

    destination = tmp_path / relative_output
    assert result["output"] == str(destination)
    assert (destination / "Vibelution.exe").is_file()
    assert not Path(result["output"]).name.startswith(".desktop-shell-build-")


def test_package_build_rejects_unsupported_mode_before_output(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_shell, "_run_desktop_shell_package_build", lambda *args, **kwargs: pytest.fail("must not build"))
    with pytest.raises(ValueError, match="unsupported desktop package mode"):
        desktop_shell.build_desktop_shell_package(tmp_path, mode="linux-arm64")
    assert not (tmp_path / "dist").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="covers the non-Windows packaging rejection")
def test_package_build_requires_native_windows_host(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_shell, "_run_desktop_shell_package_build", lambda *args, **kwargs: pytest.fail("must not build"))
    with pytest.raises(ValueError, match="native Windows"):
        desktop_shell.build_desktop_shell_package(tmp_path, mode="dir")
    assert not (tmp_path / "dist").exists()


def test_pid_alive_uses_psutil_not_os_kill(monkeypatch):
    killed: list[object] = []

    def fake_kill(*args, **kwargs):
        killed.append(args)
        raise AssertionError("os.kill must not be used to probe PIDs on Windows")

    monkeypatch.setattr(desktop_shell.os, "kill", fake_kill)
    monkeypatch.setattr(desktop_shell.os, "name", "nt")

    class FakePsutil:
        @staticmethod
        def pid_exists(pid: int) -> bool:
            return pid == 42

    monkeypatch.setitem(__import__("sys").modules, "psutil", FakePsutil)
    assert desktop_shell._pid_alive(42) is True
    assert desktop_shell._pid_alive(9) is False
    assert killed == []


def _write_unpackaged_electron(root: Path, *, tree_hash: str, main_mtime: float | None = None) -> Path:
    electron_exe = root / desktop_shell.UNPACKAGED_ELECTRON_EXE_RELATIVE
    electron_exe.parent.mkdir(parents=True)
    electron_exe.write_bytes(b"mz")
    main_js = desktop_shell.unpackaged_main_js(root)
    main_js.parent.mkdir(parents=True, exist_ok=True)
    main_js.write_text("export {}\n", encoding="utf-8")
    desktop_shell._write_unpackaged_provenance(root, tree_hash)
    src = root / "desktop" / "electron" / "src"
    src.mkdir(parents=True, exist_ok=True)
    source_file = src / "main.ts"
    source_file.write_text("export {}\n", encoding="utf-8")
    if main_mtime is not None:
        import os

        os.utime(main_js, (main_mtime, main_mtime))
        os.utime(source_file, (main_mtime - 10, main_mtime - 10))
    return electron_exe


def test_inspect_unpackaged_electron_missing_binary(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: "a" * 40)
    status = desktop_shell.inspect_unpackaged_electron(tmp_path)
    assert status["stale"] is True
    assert status["reason"] == "missing_binary"


@pytest.mark.windows
def test_resolve_desktop_shell_launch_prefers_current_packaged(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    def unexpected(*args, **kwargs):
        pytest.fail("launch selection must not repeat full frontend freshness inspection")

    monkeypatch.setattr(desktop_shell, "inspect_desktop_shell", unexpected)
    monkeypatch.setattr(desktop_shell, "inspect_frontend_build", unexpected)
    monkeypatch.setattr(desktop_shell, "_frontend_directory_content_sha256", unexpected)
    spec = desktop_shell.resolve_desktop_shell_launch(tmp_path, then_lifecycle="start", open_workbench=True)
    assert spec["kind"] == "packaged"
    assert spec["reason"] == "active_frontend_release"
    assert spec["currentElectronTree"] == tree
    assert "stale" not in spec
    assert "--local-debugging" in spec["args"]
    assert spec["args"][0] == str(desktop_shell.packaged_desktop_exe(tmp_path))
    assert spec["cwd"] == str(tmp_path)
    assert spec["args"][spec["args"].index("--workspace") + 1] == str(tmp_path)
    assert "--project" not in spec["args"]
    assert "--open-workbench" in spec["args"]
    assert spec["args"][-1] == "start"


def test_resolve_desktop_shell_launch_uses_unpackaged_when_packaged_missing(tmp_path, monkeypatch):
    tree = "a" * 40
    electron_exe = _write_unpackaged_electron(tmp_path, tree_hash=tree, main_mtime=2_000_000_000)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    spec = desktop_shell.resolve_desktop_shell_launch(tmp_path, open_workbench=True)
    assert spec["kind"] == "unpackaged"
    assert "--local-debugging" in spec["args"]
    assert spec["args"][:2] == [str(electron_exe), str(desktop_shell.unpackaged_main_js(tmp_path))]
    assert spec["cwd"] == str(tmp_path)
    assert spec["args"][spec["args"].index("--workspace") + 1] == str(tmp_path)
    assert "--project" not in spec["args"]
    assert "--open-workbench" in spec["args"]


@pytest.mark.windows
def test_resolve_desktop_shell_launch_launches_packaged_with_advisory_frontend_stale(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    release = tmp_path / "web" / ".vibelution-builds" / "release-current"
    (release / "index.html").write_bytes(b"<main>new active frontend</main>\n")

    spec = desktop_shell.resolve_desktop_shell_launch(tmp_path, then_lifecycle="start", open_workbench=True)

    assert spec["kind"] == "packaged"
    # Admission proves that the active release can serve the launcher; it
    # must not claim a full freshness result that it deliberately did not read.
    assert spec["reason"] == "active_frontend_release"
    assert spec["args"][0] == str(desktop_shell.packaged_desktop_exe(tmp_path))


@pytest.mark.windows
def test_launch_desktop_shell_rechecks_release_before_spawning_packaged(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=2_000_000_000)
    electron_exe = _write_unpackaged_electron(tmp_path, tree_hash=tree, main_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    (desktop_shell.packaged_frontend_dist(tmp_path) / "index.html").write_text("tampered", encoding="utf-8")

    def remove_active(root):
        (root / "web" / ".vibelution-builds" / "active.json").unlink(missing_ok=True)
        return False

    monkeypatch.setattr(desktop_shell, "_electron_sources_newer_than_asar", remove_active)
    monkeypatch.setattr(desktop_shell, "ensure_unpackaged_electron", lambda root: {"currentElectronTree": tree})
    spawned = []
    monkeypatch.setattr(desktop_shell, "_spawn_visible_electron", lambda args, **kwargs: (
        spawned.append(args) or types.SimpleNamespace(pid=88)
    ))

    _confirm_spawn_as_owner(monkeypatch)
    result = desktop_shell.launch_desktop_shell(project_root=tmp_path, then_lifecycle="restart")

    assert result["kind"] == "unpackaged"
    assert result["currentElectronTree"] == tree
    assert result["pid"] == 88
    assert spawned[0][0] == str(electron_exe)


@pytest.mark.windows
def test_resolve_desktop_shell_launch_falls_back_when_launch_blocking(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash="b" * 40, asar_mtime=2_000_000_000)
    electron_exe = _write_unpackaged_electron(tmp_path, tree_hash=tree, main_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)

    spec = desktop_shell.resolve_desktop_shell_launch(tmp_path, open_workbench=True)

    assert spec["kind"] == "unpackaged"
    assert spec["args"][:2] == [str(electron_exe), str(desktop_shell.unpackaged_main_js(tmp_path))]


@pytest.mark.parametrize("operation", ["start", "stop", "force-stop", "restart", "rebuild-and-start", "toggle", "status", "open", "close-window"])
def test_live_shell_owns_rebuild_decision_before_relaunch(tmp_path, monkeypatch, operation):
    from core.launcher import desktop_shell_owner
    exe = _write_unpackaged_electron(tmp_path, tree_hash="a" * 40, main_mtime=2_000_000_000)
    monkeypatch.setattr(desktop_shell_owner, "read_desktop_shell_owner", lambda root: {"owner": "electron", "pid": 123, "executable": str(exe)})
    monkeypatch.setattr(desktop_shell_owner, "_identity_status", lambda owner: "match")
    monkeypatch.setattr(desktop_shell, "ensure_unpackaged_electron", lambda root: (_ for _ in ()).throw(AssertionError("Entry must not consume the live shell rebuild signal")))
    spec = desktop_shell.resolve_desktop_shell_launch(tmp_path, then_lifecycle=operation)
    assert spec["reason"] == "forward_to_live_shell"
    assert spec["args"][-1] == operation
    assert "--local-debugging" in spec["args"]


def test_branch_launch_does_not_consume_live_shell_rebuild_signal(tmp_path, monkeypatch):
    from core.launcher import desktop_shell_owner

    branch = tmp_path / ".worktrees" / "task"
    exe = _write_unpackaged_electron(tmp_path, tree_hash="a" * 40, main_mtime=2_000_000_000)
    monkeypatch.setattr(desktop_shell, "resolve_desktop_shell_launch_roots", lambda root: (tmp_path, branch))
    monkeypatch.setattr(desktop_shell_owner, "read_desktop_shell_owner", lambda root: {
        "owner": "electron", "pid": 123, "executable": str(exe),
    })
    monkeypatch.setattr(desktop_shell_owner, "_identity_status", lambda owner: "match")

    def unexpected_build(root):
        raise AssertionError("Branch entry must not replace the live shared shell bundle")

    monkeypatch.setattr(desktop_shell, "ensure_unpackaged_electron", unexpected_build)
    spec = desktop_shell.resolve_desktop_shell_launch(branch, then_lifecycle="start")
    assert spec["reason"] == "forward_to_live_shell"
    assert spec["args"][spec["args"].index("--project") + 1] == str(branch)
    assert spec["args"][-1] == "start"


def test_bare_branch_launch_forwards_to_live_shell_without_slot_or_workbench(tmp_path, monkeypatch):
    from core.launcher import desktop_shell_owner

    branch = tmp_path / ".worktrees" / "task"
    exe = _write_unpackaged_electron(tmp_path, tree_hash="a" * 40, main_mtime=2_000_000_000)
    monkeypatch.setattr(desktop_shell, "resolve_desktop_shell_launch_roots", lambda root: (tmp_path, branch))
    monkeypatch.setattr(desktop_shell_owner, "read_desktop_shell_owner", lambda root: {
        "owner": "electron", "pid": 123, "executable": str(exe),
    })
    monkeypatch.setattr(desktop_shell_owner, "_identity_status", lambda owner: "match")
    monkeypatch.setattr(desktop_shell, "ensure_unpackaged_electron", lambda root: (_ for _ in ()).throw(AssertionError("must not rebuild live shell")))
    spec = desktop_shell.resolve_desktop_shell_launch(branch)
    assert spec["reason"] == "forward_to_live_shell"
    assert "--project" not in spec["args"] and "--open-workbench" not in spec["args"]
    assert spec["args"][-1] == "--local-debugging"


@pytest.mark.parametrize("operation", ["open", "start", "restart"])
def test_explicit_branch_launch_keeps_project_and_lifecycle(tmp_path, operation):
    branch = tmp_path / ".worktrees" / "task"
    args = desktop_shell._desktop_shell_electron_args("electron", [], shell_root=tmp_path,
        slot_root=branch, open_workbench=True, lifecycle=operation)
    assert args[args.index("--project") + 1] == str(branch)
    assert "--open-workbench" in args and args[-1] == operation


def test_ensure_unpackaged_electron_dirty_source_is_current_after_rebuild(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_unpackaged_electron(tmp_path, tree_hash=tree, main_mtime=1_000)
    source = tmp_path / desktop_shell.ELECTRON_SRC_RELATIVE / "main.ts"
    source.write_text("export const edited = 1;\n", encoding="utf-8")
    os.utime(source, (1_100, 1_100))
    rebuilds = []

    def fake_rebuild(root):
        rebuilds.append(root)
        os.utime(desktop_shell.unpackaged_main_js(root), (1_200, 1_200))

    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(desktop_shell, "_electron_worktree_dirty", lambda root: True)
    monkeypatch.setattr(desktop_shell, "_rebuild_unpackaged_electron", fake_rebuild)
    before = desktop_shell.inspect_unpackaged_electron(tmp_path)
    assert before["stale"] is True
    assert before["reason"] == "source_newer_than_bundle"

    result = desktop_shell.ensure_unpackaged_electron(tmp_path)

    assert result["rebuilt"] is True
    assert result["stale"] is False
    assert result["reason"] == "current"
    assert result["sourceNewerThanBundle"] is False
    assert desktop_shell.ensure_unpackaged_electron(tmp_path)["rebuilt"] is False
    assert rebuilds == [tmp_path]


def test_ensure_unpackaged_electron_rebuilds_stale_bundle(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_unpackaged_electron(tmp_path, tree_hash="b" * 40, main_mtime=2_000_000_000)
    calls: list[list[str]] = []

    def fake_owned(command, **kwargs):
        calls.append([str(part) for part in command])
        stage = Path(kwargs.get("env", {}).get("VIBELUTION_ELECTRON_DIST", ""))
        assert kwargs["env"]["VIBELUTION_DESKTOP_BUILD_MANAGED"] == "1"
        assert Path(kwargs["env"]["VIBELUTION_DESKTOP_BUILD_ROOT"]) == stage
        assert kwargs["env"]["TEMP"] == str(tmp_path / ".runtime" / "tmp" / "desktop-shell-build")
        assert kwargs["env"]["TMP"] == kwargs["env"]["TEMP"]
        if "--outDir" in command:
            out = Path(command[command.index("--outDir") + 1])
            out.mkdir(parents=True, exist_ok=True)
            main_js = out / "main.js"
            main_js.write_text("new-main\n", encoding="utf-8")
            os.utime(main_js, (2_000_000_100, 2_000_000_100))
        outfile_arg = next((part for part in command if part.startswith("--outfile")), None)
        if outfile_arg is not None:
            if "=" in outfile_arg:
                outfile = Path(outfile_arg.split("=", 1)[1])
            else:
                outfile = Path(command[command.index(outfile_arg) + 1])
            outfile.parent.mkdir(parents=True, exist_ok=True)
            outfile.write_text("preload\n", encoding="utf-8")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(desktop_shell, "_node_command", lambda: r"C:\nodejs\node.exe")
    monkeypatch.setattr(desktop_shell, "_run_owned_process", fake_owned)
    result = desktop_shell.ensure_unpackaged_electron(tmp_path)
    assert all("package:dir" not in " ".join(command) for command in calls)
    assert any("--outDir" in command for command in calls)
    # esbuild CLI rejects space-separated values for value flags (e.g. "--outfile x"),
    # so the launcher must pass them joined, matching the npm build:preload script.
    esbuild_call = next(command for command in calls if any(part.startswith("--outfile") for part in command))
    assert esbuild_call[0] == (r"C:\nodejs\node.exe" if os.name == "nt" else str(
        tmp_path / "desktop" / "electron" / "node_modules" / "esbuild" / "bin" / "esbuild"
    ))
    assert any(part.startswith("--outfile=") for part in esbuild_call)
    assert "--platform=node" in esbuild_call and "--format=cjs" in esbuild_call
    assert not list((tmp_path / "desktop" / "electron").glob(".build-stage-*"))
    assert desktop_shell.unpackaged_main_js(tmp_path).read_text(encoding="utf-8") == "new-main\n"
    assert result["rebuilt"] is True
    assert result["reason"] == "current"


def test_publish_staged_electron_dist_keeps_live_dist_when_rename_is_busy(tmp_path, monkeypatch):
    electron = tmp_path / "desktop" / "electron"
    dist = electron / "dist"
    dist.mkdir(parents=True)
    (dist / "main.js").write_text("old\n", encoding="utf-8")
    stage = electron / ".build-stage"
    stage.mkdir()
    (stage / "main.js").write_text("new\n", encoding="utf-8")

    def locked(src, dest):
        if Path(src) == dist:
            error = PermissionError(13, "in use", str(src))
            error.winerror = 32
            raise error
        os.rename(src, dest)

    monkeypatch.setattr(desktop_shell, "_rename_dir", locked)
    with pytest.raises(desktop_shell.UnpackagedElectronPublishBusy):
        desktop_shell._publish_staged_electron_dist(stage, dist)
    assert (dist / "main.js").read_text(encoding="utf-8") == "old\n"
    assert not (electron / ".dist-incoming").exists()


def _open_read_handle_denying_write_delete(path):
    """Hold ``path`` open the way a live shell holds its dist main.js: other
    processes may still read it, but writes and deletion are refused."""
    import ctypes
    from ctypes import wintypes

    generic_read = 0x80000000
    file_share_read = 0x1
    open_existing = 3
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    handle = kernel.CreateFileW(str(path), generic_read, file_share_read, None, open_existing, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return kernel, handle


@pytest.mark.skipif(os.name != "nt", reason="Windows file-share-mode locking")
def test_publish_staged_electron_dist_retries_locked_previous_cleanup(tmp_path):
    electron = tmp_path / "desktop" / "electron"
    dist = electron / "dist"
    dist.mkdir(parents=True)
    (dist / "main.js").write_text("old", encoding="utf-8")
    previous = electron / ".dist-previous"
    previous.mkdir(parents=True)
    locked = previous / "main.js"
    locked.write_text("retired", encoding="utf-8")
    kernel, held = _open_read_handle_denying_write_delete(locked)
    stage = electron / ".build-stage"
    stage.mkdir()
    (stage / "main.js").write_text("new", encoding="utf-8")
    try:
        desktop_shell._publish_staged_electron_dist(stage, dist)
        assert (dist / "main.js").read_text(encoding="utf-8") == "new"
        assert locked.is_file()
    finally:
        assert kernel.CloseHandle(held)
    desktop_shell._publish_staged_electron_dist(stage, dist)
    assert not previous.exists()
    assert not list(electron.glob(".dist-previous-*"))


@pytest.mark.skipif(os.name != "nt", reason="Windows file-share-mode locking")
def test_publish_staged_electron_dist_keeps_live_dist_while_main_js_is_held(tmp_path):
    electron = tmp_path / "desktop" / "electron"
    dist = electron / "dist"
    dist.mkdir(parents=True)
    (dist / "main.js").write_text("old", encoding="utf-8")
    stage = electron / ".build-stage"
    stage.mkdir()
    (stage / "main.js").write_text("new", encoding="utf-8")
    kernel, held = _open_read_handle_denying_write_delete(dist / "main.js")
    try:
        with pytest.raises(desktop_shell.UnpackagedElectronPublishBusy):
            desktop_shell._publish_staged_electron_dist(stage, dist)
        assert (dist / "main.js").read_text(encoding="utf-8") == "old"
        assert not (electron / ".dist-incoming").exists()
        assert not list(electron.glob(".dist-previous-*"))
    finally:
        assert kernel.CloseHandle(held)
    desktop_shell._publish_staged_electron_dist(stage, dist)
    assert (dist / "main.js").read_text(encoding="utf-8") == "new"
    assert not list(electron.glob(".dist-previous-*"))


def _install_unpackaged_update_compiler(root, monkeypatch, calls, tree):
    def compile_stage(command, **kwargs):
        calls.append(command)
        stage = Path(kwargs["env"]["VIBELUTION_ELECTRON_DIST"])
        (stage / "main.js").write_text("new-main", encoding="utf-8")
        (stage / "preload.cjs").write_text("new-preload", encoding="utf-8")

    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda *_: tree[0])
    monkeypatch.setattr(desktop_shell, "_run_owned_process", compile_stage)
    monkeypatch.setattr(
        "core.runtime_manager.daemon._preflight_frontend_build_for_restart",
        lambda *_args, **_kwargs: {"ok": True, "skipped": True},
    )


def test_latest_launcher_prepares_without_publishing_and_refresh_promotes_after_exit(tmp_path, monkeypatch):
    _write_unpackaged_electron(tmp_path, tree_hash="b" * 40)
    main = desktop_shell.unpackaged_main_js(tmp_path)
    old = main.read_bytes()
    calls = []
    tree = ["a" * 40]
    _install_unpackaged_update_compiler(tmp_path, monkeypatch, calls, tree)

    prepared = desktop_shell.ensure_latest_launcher(tmp_path)
    assert prepared["ok"] is True
    assert main.read_bytes() == old
    assert desktop_shell.inspect_unpackaged_electron(tmp_path)["stale"] is True
    staged = tmp_path / desktop_shell.UNPACKAGED_STAGING_RELATIVE
    assert (staged / "preload.cjs").read_text(encoding="utf-8") == "new-preload"
    assert len(calls) == 2
    assert desktop_shell.ensure_latest_launcher(tmp_path)["electron"]["prepared"] is True
    assert len(calls) == 2

    events = []
    def wait_for_exit(pid, **_kwargs):
        assert pid == 123
        assert main.read_bytes() == old
        events.append("old-exited")

    def launch(**_kwargs):
        assert events == ["old-exited"]
        assert main.read_text(encoding="utf-8") == "new-main"
        assert desktop_shell.inspect_unpackaged_electron(tmp_path)["stale"] is False
        events.append("launch")
        return {"pid": 456}

    monkeypatch.setattr(desktop_shell, "_wait_for_pid_exit", wait_for_exit)
    monkeypatch.setattr(desktop_shell, "launch_desktop_shell", launch)
    result = desktop_shell.run_desktop_shell_refresh(
        project_root=tmp_path, wait_pid=123, shell_kind="unpackaged",
    )
    assert result["refreshed"] is True
    assert events == ["old-exited", "launch"]
    assert len(calls) == 2
    assert not staged.exists()


def test_prepared_launcher_source_change_rebuilds_before_promotion(tmp_path, monkeypatch):
    _write_unpackaged_electron(tmp_path, tree_hash="b" * 40)
    calls = []
    tree = ["a" * 40]
    _install_unpackaged_update_compiler(tmp_path, monkeypatch, calls, tree)
    desktop_shell.ensure_latest_launcher(tmp_path)
    tree[0] = "c" * 40
    result = desktop_shell.ensure_unpackaged_electron(tmp_path)
    assert result["rebuilt"] is True
    assert len(calls) == 4
    assert desktop_shell.inspect_unpackaged_electron(tmp_path)["bundledElectronTree"] == tree[0]
    assert not (tmp_path / desktop_shell.UNPACKAGED_STAGING_RELATIVE).exists()


def test_launcher_preparation_rejects_sources_changed_during_build(tmp_path, monkeypatch):
    _write_unpackaged_electron(tmp_path, tree_hash="b" * 40)
    main = desktop_shell.unpackaged_main_js(tmp_path)
    old = main.read_bytes()
    calls = []
    tree = ["a" * 40]
    _install_unpackaged_update_compiler(tmp_path, monkeypatch, calls, tree)
    compile_stage = desktop_shell._run_owned_process

    def changing_source(command, **kwargs):
        compile_stage(command, **kwargs)
        tree[0] = "c" * 40

    monkeypatch.setattr(desktop_shell, "_run_owned_process", changing_source)
    with pytest.raises(RuntimeError, match="sources changed during the build"):
        desktop_shell.ensure_latest_launcher(tmp_path)
    assert main.read_bytes() == old
    assert not (tmp_path / desktop_shell.UNPACKAGED_STAGING_RELATIVE).exists()
    assert not list(main.parent.parent.glob(".build-stage-*"))


def test_launcher_preparation_rejects_incomplete_artifacts_before_stopping(tmp_path, monkeypatch):
    _write_unpackaged_electron(tmp_path, tree_hash="b" * 40)
    main = desktop_shell.unpackaged_main_js(tmp_path)
    old = main.read_bytes()
    _install_unpackaged_update_compiler(tmp_path, monkeypatch, [], ["a" * 40])
    compile_stage = desktop_shell._run_owned_process

    def missing_preload(command, **kwargs):
        compile_stage(command, **kwargs)
        (Path(kwargs["env"]["VIBELUTION_ELECTRON_DIST"]) / "preload.cjs").unlink()

    monkeypatch.setattr(desktop_shell, "_run_owned_process", missing_preload)
    with pytest.raises(RuntimeError, match="build is incomplete"):
        desktop_shell.ensure_latest_launcher(tmp_path)
    assert main.read_bytes() == old
    assert not (tmp_path / desktop_shell.UNPACKAGED_STAGING_RELATIVE).exists()


def test_prepared_launcher_failed_promotion_restores_live_and_can_retry(tmp_path, monkeypatch):
    _write_unpackaged_electron(tmp_path, tree_hash="b" * 40)
    main = desktop_shell.unpackaged_main_js(tmp_path)
    old = main.read_bytes()
    calls = []
    _install_unpackaged_update_compiler(tmp_path, monkeypatch, calls, ["a" * 40])
    desktop_shell.ensure_latest_launcher(tmp_path)
    rename = desktop_shell._rename_dir

    def fail_promotion(source, target):
        if source.name == ".dist-incoming" and target == main.parent:
            error = PermissionError(13, "in use", str(source))
            error.winerror = 32
            raise error
        rename(source, target)

    monkeypatch.setattr(desktop_shell, "_rename_dir", fail_promotion)
    with pytest.raises(desktop_shell.UnpackagedElectronPublishBusy):
        desktop_shell.ensure_unpackaged_electron(tmp_path)
    assert main.read_bytes() == old
    assert (tmp_path / desktop_shell.UNPACKAGED_STAGING_RELATIVE).is_dir()
    assert not list(main.parent.parent.glob(".dist-previous-*"))
    monkeypatch.setattr(desktop_shell, "_rename_dir", rename)
    assert desktop_shell.ensure_unpackaged_electron(tmp_path)["ensured"] is True
    assert len(calls) == 2


def test_ensure_latest_launcher_prepares_electron_and_frontend(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(
        desktop_shell,
        "prepare_unpackaged_electron",
        lambda root: events.append("prepare:desktop") or {"ensured": True, "rebuilt": False, "reason": "current"},
    )
    monkeypatch.setattr(
        "core.runtime_manager.daemon._preflight_frontend_build_for_restart",
        lambda command_id, *, project_root: events.append("prepare:frontend") or {
            "ok": True, "skipped": True, "reason": "frontend build is current",
        },
    )
    result = desktop_shell.ensure_latest_launcher(tmp_path, on_progress=lambda phase: events.append(f"progress:{phase}"))
    assert events == ["progress:desktop", "prepare:desktop", "progress:frontend", "prepare:frontend"]
    assert result["ok"] is True
    assert result["electron"]["rebuilt"] is False
    assert result["frontend"]["skipped"] is True


def test_ensure_latest_launcher_republishes_when_head_moves_during_preparation(tmp_path, monkeypatch):
    events = []
    heads = iter(["a" * 40, "b" * 40])
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda *_args: next(heads))
    monkeypatch.setattr(
        desktop_shell,
        "prepare_unpackaged_electron",
        lambda root: events.append("prepare:desktop") or {"ensured": True, "rebuilt": False, "reason": "current"},
    )
    monkeypatch.setattr(
        "core.runtime_manager.daemon._preflight_frontend_build_for_restart",
        lambda command_id, *, project_root: events.append("prepare:frontend") or {
            "ok": True, "skipped": False, "reason": "frontend build release published",
            "freshness": {"buildKey": f"key-{events.count('prepare:frontend')}", "dist": "dist"},
        },
    )
    result = desktop_shell.ensure_latest_launcher(tmp_path, on_progress=lambda phase: events.append(f"progress:{phase}"))
    assert events == [
        "progress:desktop", "prepare:desktop", "progress:frontend", "prepare:frontend",
        "progress:desktop", "prepare:desktop", "progress:frontend", "prepare:frontend",
    ]
    assert result["frontend"]["buildKey"] == "key-2"


def test_ensure_latest_launcher_does_not_republish_when_head_is_stable(tmp_path, monkeypatch):
    events = []
    heads = iter(["a" * 40, "a" * 40])
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda *_args: next(heads))
    monkeypatch.setattr(
        desktop_shell,
        "prepare_unpackaged_electron",
        lambda root: events.append("prepare:desktop") or {"ensured": True, "rebuilt": False, "reason": "current"},
    )
    monkeypatch.setattr(
        "core.runtime_manager.daemon._preflight_frontend_build_for_restart",
        lambda command_id, *, project_root: events.append("prepare:frontend") or {"ok": True, "skipped": True},
    )
    desktop_shell.ensure_latest_launcher(tmp_path)
    assert events == ["prepare:desktop", "prepare:frontend"]


@pytest.mark.parametrize("shell_kind", ["packaged", "unpackaged"])
def test_ensure_latest_launcher_raises_when_frontend_preflight_fails(tmp_path, monkeypatch, shell_kind):
    events = []
    monkeypatch.setattr(
        desktop_shell,
        "prepare_unpackaged_electron",
        lambda root: events.append("prepare:desktop") or {"ensured": True, "rebuilt": True, "reason": "current"},
    )
    monkeypatch.setattr(
        "core.runtime_manager.daemon._preflight_frontend_build_for_restart",
        lambda command_id, *, project_root: events.append("prepare:frontend") or {
            "ok": False, "skipped": False, "reason": "tsc failed",
        },
    )
    monkeypatch.setattr(desktop_shell, "run_desktop_shell_prebuild", lambda *_: pytest.fail("frontend failed"))
    with pytest.raises(RuntimeError, match="tsc failed"):
        desktop_shell.ensure_latest_launcher(
            tmp_path, shell_kind=shell_kind, on_progress=lambda phase: events.append(f"progress:{phase}"),
        )
    expected = ["progress:frontend", "prepare:frontend"]
    if shell_kind == "unpackaged":
        expected = ["progress:desktop", "prepare:desktop", *expected]
    assert events == expected


def test_ensure_latest_launcher_desktop_failure_does_not_report_frontend(tmp_path, monkeypatch):
    events = []

    def fail_desktop(_root):
        events.append("prepare:desktop")
        raise RuntimeError("desktop failed")

    monkeypatch.setattr(desktop_shell, "prepare_unpackaged_electron", fail_desktop)
    monkeypatch.setattr(
        "core.runtime_manager.daemon._preflight_frontend_build_for_restart",
        lambda *_args, **_kwargs: pytest.fail("desktop failed"),
    )
    with pytest.raises(RuntimeError, match="desktop failed"):
        desktop_shell.ensure_latest_launcher(tmp_path, on_progress=lambda phase: events.append(f"progress:{phase}"))
    assert events == ["progress:desktop", "prepare:desktop"]


@pytest.mark.parametrize(("shell_kind", "failure_phase"), [
    ("unpackaged", None),
    ("unpackaged", "desktop"),
    ("unpackaged", "frontend"),
    ("packaged", None),
    ("packaged", "frontend"),
    ("packaged", "package"),
])
def test_ensure_latest_launcher_progress_observer_errors_preserve_build_result(
    tmp_path, monkeypatch, shell_kind, failure_phase,
):
    phases = []
    preparations = []

    def failing_observer(phase):
        phases.append(phase)
        raise RuntimeError("observer failed")

    def prepare(phase, result):
        preparations.append(phase)
        if failure_phase == phase:
            raise RuntimeError(f"{phase} failed")
        return result

    monkeypatch.setattr(
        desktop_shell, "prepare_unpackaged_electron",
        lambda _root: prepare("desktop", {"rebuilt": False}),
    )
    monkeypatch.setattr(
        "core.runtime_manager.daemon._preflight_frontend_build_for_restart",
        lambda *_args, **_kwargs: prepare("frontend", {"ok": True}),
    )
    monkeypatch.setattr(
        desktop_shell, "run_desktop_shell_prebuild",
        lambda _root: prepare("package", {"ok": True, "staged": True}),
    )
    if failure_phase is None:
        result = desktop_shell.ensure_latest_launcher(tmp_path, shell_kind=shell_kind, on_progress=failing_observer)
        assert result["ok"] is True
    else:
        with pytest.raises(RuntimeError, match=f"{failure_phase} failed"):
            desktop_shell.ensure_latest_launcher(tmp_path, shell_kind=shell_kind, on_progress=failing_observer)
    expected = ["desktop", "frontend"] if shell_kind == "unpackaged" else ["frontend", "package"]
    if failure_phase is not None:
        expected = expected[:expected.index(failure_phase) + 1]
    assert phases == expected
    assert preparations == expected


def test_packaged_update_prepares_the_actual_package_before_reporting_ready(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(desktop_shell, "prepare_unpackaged_electron", lambda *_: pytest.fail("wrong build kind"))
    monkeypatch.setattr(
        "core.runtime_manager.daemon._preflight_frontend_build_for_restart",
        lambda *_args, **_kwargs: events.append("prepare:frontend") or {"ok": True},
    )
    monkeypatch.setattr(desktop_shell, "run_desktop_shell_prebuild", lambda _root: events.append("prepare:package") or {"ok": True, "staged": True})
    result = desktop_shell.ensure_latest_launcher(
        tmp_path, shell_kind="packaged", on_progress=lambda phase: events.append(f"progress:{phase}"),
    )
    assert events == ["progress:frontend", "prepare:frontend", "progress:package", "prepare:package"]
    assert result["ok"] is True
    assert result["electron"]["prepared"] is True


def test_packaged_update_current_retry_does_not_rebuild_after_exit(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr("core.runtime_manager.daemon._preflight_frontend_build_for_restart", lambda *_args, **_kwargs: {"ok": True})
    monkeypatch.setattr(desktop_shell, "run_desktop_shell_prebuild", lambda _root: {"ok": True, "skipped": "current"})
    assert desktop_shell.ensure_latest_launcher(tmp_path, shell_kind="packaged")["ok"] is True
    monkeypatch.setattr(desktop_shell, "_wait_for_pid_exit", lambda *_args, **_kwargs: events.append("old-exited"))
    monkeypatch.setattr(desktop_shell, "inspect_desktop_shell", lambda _root: events.append("inspect") or {"stale": False, "reason": "current"})
    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", lambda **_kwargs: pytest.fail("current package must not rebuild after exit"))
    monkeypatch.setattr(desktop_shell, "launch_packaged_desktop_shell", lambda **_kwargs: events.append("launch") or {"pid": 55})
    result = desktop_shell.run_desktop_shell_refresh(wait_pid=44, project_root=tmp_path, shell_kind="packaged")
    assert result["refreshed"] is True
    assert result["rebuild"]["rebuilt"] is False
    assert events == ["old-exited", "inspect", "launch"]


@pytest.mark.parametrize("result", [
    {"ok": False, "message": "compiler unavailable"},
    {"ok": True},
])
def test_packaged_update_rejects_failed_or_unconfirmed_preparation(tmp_path, monkeypatch, result):
    phases = []
    monkeypatch.setattr("core.runtime_manager.daemon._preflight_frontend_build_for_restart", lambda *_args, **_kwargs: {"ok": True})
    monkeypatch.setattr(desktop_shell, "run_desktop_shell_prebuild", lambda _root: result)
    with pytest.raises(RuntimeError):
        desktop_shell.ensure_latest_launcher(tmp_path, shell_kind="packaged", on_progress=phases.append)
    assert phases == ["frontend", "package"]


def test_packaged_update_accepts_refresh_already_in_progress(tmp_path, monkeypatch):
    """Another helper owning the package must not fail this window's startup.

    Incident shape: the previous shell's refresh still held the lock, so every
    ensure-latest-launcher retry raised "Launcher 更新准备未完成" and the new
    window could not finish starting even though that helper owned the update.
    """
    phases: list[str] = []
    monkeypatch.setattr("core.runtime_manager.daemon._preflight_frontend_build_for_restart", lambda *_args, **_kwargs: {"ok": True})
    monkeypatch.setattr(desktop_shell, "run_desktop_shell_prebuild", lambda _root: {"ok": True, "skipped": "refresh_in_progress"})

    result = desktop_shell.ensure_latest_launcher(tmp_path, shell_kind="packaged", on_progress=phases.append)

    assert result["ok"] is True
    assert result["electron"] == {
        "rebuilt": False,
        "prepared": False,
        "reason": "refresh_in_progress",
    }
    assert phases == ["frontend", "package"]


def test_launch_desktop_shell_does_not_hide_unpackaged_gui(tmp_path, monkeypatch):
    tree = "a" * 40
    electron_exe = _write_unpackaged_electron(tmp_path, tree_hash=tree, main_mtime=2_000_000_000)
    captured: dict[str, object] = {}

    class FakePopen:
        def __init__(self, args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            self.pid = 88

    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(desktop_shell, "_electron_worktree_dirty", lambda root: None)
    monkeypatch.setattr(desktop_shell.subprocess, "Popen", FakePopen)

    def missing_git(_requested):
        raise BranchWorkspaceError("not a git checkout")

    monkeypatch.setattr(
        "core.infrastructure.branch_workspace.resolve_branch_workspace",
        missing_git,
    )
    _confirm_spawn_as_owner(monkeypatch)
    result = desktop_shell.launch_desktop_shell(project_root=tmp_path, open_workbench=True)
    assert result["kind"] == "unpackaged"
    assert captured["args"][0] == str(electron_exe)
    assert "--open-workbench" in captured["args"]
    assert "startupinfo" not in captured["kwargs"]
    flags = int(captured["kwargs"].get("creationflags") or 0)
    assert flags & int(getattr(desktop_shell.subprocess, "CREATE_NO_WINDOW", 0x08000000)) == 0
    assert result["pid"] == 88


def _task_workspace_layout(*, checkout: Path, integration: Path, worktree: Path) -> BranchWorkspaceLayout:
    return BranchWorkspaceLayout(
        checkout=checkout,
        worktree_root=worktree,
        integration_root=integration,
        git_common_dir=integration / ".git",
        branch_pool=integration / ".worktrees",
        retired_pool=integration / ".worktrees" / "_retired",
        legacy_siblings=(),
        role="task",
        slug="task",
    )


def test_desktop_shell_electron_args_default_keeps_hidden_presentation_off(tmp_path):
    base = dict(shell_root=tmp_path, slot_root=None, open_workbench=True, lifecycle="start")
    default_args = desktop_shell._desktop_shell_electron_args("electron", ["main.js"], **base)
    explicit_off = desktop_shell._desktop_shell_electron_args(
        "electron", ["main.js"], hidden_presentation=False, **base
    )
    hidden_args = desktop_shell._desktop_shell_electron_args(
        "electron", ["main.js"], hidden_presentation=True, **base
    )
    assert default_args == explicit_off
    assert "--hidden-presentation" not in default_args
    assert hidden_args == default_args + ["--hidden-presentation"]


@pytest.mark.windows
def test_resolve_desktop_shell_launch_default_omits_hidden_presentation(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    spec = desktop_shell.resolve_desktop_shell_launch(tmp_path, then_lifecycle="start", open_workbench=True)
    assert spec["kind"] == "packaged"
    assert "--hidden-presentation" not in spec["args"]


@pytest.mark.windows
def test_resolve_desktop_shell_launch_forwards_hidden_presentation(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    packaged = desktop_shell.resolve_desktop_shell_launch(
        tmp_path, then_lifecycle="start", open_workbench=True, hidden_presentation=True
    )
    assert packaged["kind"] == "packaged"
    assert packaged["args"][-2:] == ["start", "--hidden-presentation"]

    from core.launcher import desktop_shell_owner
    exe = _write_unpackaged_electron(tmp_path, tree_hash=tree, main_mtime=2_000_000_000)
    monkeypatch.setattr(
        desktop_shell_owner,
        "read_desktop_shell_owner",
        lambda root: {"owner": "electron", "pid": 123, "executable": str(exe)},
    )
    monkeypatch.setattr(desktop_shell_owner, "_identity_status", lambda owner: "match")
    live = desktop_shell.resolve_desktop_shell_launch(tmp_path, then_lifecycle="restart", hidden_presentation=True)
    assert live["reason"] == "forward_to_live_shell"
    assert "--hidden-presentation" in live["args"]


def test_launch_desktop_shell_forwards_hidden_presentation_to_electron_argv(tmp_path, monkeypatch):
    tree = "a" * 40
    electron_exe = _write_unpackaged_electron(tmp_path, tree_hash=tree, main_mtime=2_000_000_000)
    captured: dict[str, object] = {}

    class FakePopen:
        def __init__(self, args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            self.pid = 88

    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(desktop_shell, "_electron_worktree_dirty", lambda root: None)
    monkeypatch.setattr(desktop_shell.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(
        "core.infrastructure.branch_workspace.resolve_branch_workspace",
        lambda _requested: (_ for _ in ()).throw(BranchWorkspaceError("not a git checkout")),
    )
    _confirm_spawn_as_owner(monkeypatch)
    result = desktop_shell.launch_desktop_shell(
        project_root=tmp_path, open_workbench=True, hidden_presentation=True,
        launch_request_id="launch_" + "a" * 32,
    )
    assert result["kind"] == "unpackaged"
    assert captured["args"][0] == str(electron_exe)
    assert "--hidden-presentation" in captured["args"]
    assert "--open-workbench" in captured["args"]
    request_index = captured["args"].index("--launch-request-id")
    assert captured["args"][request_index + 1] == "launch_" + "a" * 32
    assert result["launchRequestId"] == "launch_" + "a" * 32


def test_resolve_desktop_shell_launch_roots_falls_back_without_git(tmp_path):
    shell_root, slot_root = desktop_shell.resolve_desktop_shell_launch_roots(tmp_path)
    assert shell_root == tmp_path
    assert slot_root is None


@pytest.mark.windows
def test_resolve_desktop_shell_launch_forwards_worktree_as_project_slot(tmp_path, monkeypatch):
    integration = tmp_path / "repo"
    worktree = integration / ".worktrees" / "task"
    worktree.mkdir(parents=True)
    tree = "a" * 40
    _write_packaged_shell(integration, tree_hash=tree, asar_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, integration)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(
        "core.infrastructure.branch_workspace.resolve_branch_workspace",
        lambda requested: _task_workspace_layout(
            checkout=Path(requested),
            integration=integration,
            worktree=worktree,
        ),
    )

    shell_root, slot_root = desktop_shell.resolve_desktop_shell_launch_roots(worktree)
    assert shell_root == integration
    assert slot_root == worktree

    spec = desktop_shell.resolve_desktop_shell_launch(worktree, then_lifecycle="start", open_workbench=True)
    args = spec["args"]
    assert spec["kind"] == "packaged"
    assert spec["cwd"] == str(integration)
    assert args[0] == str(desktop_shell.packaged_desktop_exe(integration))
    assert args[args.index("--workspace") + 1] == str(integration)
    assert args[args.index("--project") + 1] == str(worktree)
    assert "--open-workbench" in args
    assert args[-1] == "start"


def _write_prebuild_lock(tmp_path: Path, *, pid: int) -> Path:
    lock = desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE)
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(json.dumps({"pid": pid, "startedAt": "2026-10-01T00:00:00Z"}), encoding="utf-8")
    return lock


def _write_refresh_lock(tmp_path: Path, *, pid: int) -> Path:
    lock = desktop_shell._refresh_lock_path(tmp_path)
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(json.dumps({"pid": pid, "startedAt": "2026-10-01T00:00:00Z"}), encoding="utf-8")
    return lock


def _write_staged_shell(root: Path, *, tree_hash: str) -> Path:
    staging_unpacked = root / desktop_shell.STAGING_WIN_UNPACKED_RELATIVE
    provenance_dir = staging_unpacked / "resources" / "app.asar.unpacked"
    provenance_dir.mkdir(parents=True)
    (staging_unpacked / "Vibelution.exe").write_bytes(b"mz")
    (staging_unpacked / "main.js").write_text("new", encoding="utf-8")
    (provenance_dir / "package-provenance.json").write_text(
        json.dumps({"electronTreeHash": tree_hash, "assistant": _write_assistant_package(root, staging_unpacked)}), encoding="utf-8"
    )
    return staging_unpacked


def _write_built_shell_session(root: Path, *, tree_hash: str, name: str = "package-build") -> Path:
    session = root / "dist" / f".{name}"
    built = session / "builder-output" / "win-unpacked"
    provenance_dir = built / "resources" / "app.asar.unpacked"
    provenance_dir.mkdir(parents=True)
    (built / "Vibelution.exe").write_bytes(b"mz")
    (built / "main.js").write_text("new", encoding="utf-8")
    (built / "resources" / "app.asar").write_bytes(b"asar")
    (provenance_dir / "package-provenance.json").write_text(
        json.dumps({"electronTreeHash": tree_hash, "assistant": _write_assistant_package(root, built)}), encoding="utf-8"
    )
    return session


def _write_built_shell_release(root: Path, *, tree_hash: str, name: str, marker: str) -> Path:
    session = _write_built_shell_session(root, tree_hash=tree_hash, name=name)
    built = session / "builder-output" / "win-unpacked"
    (built / "main.js").write_text(marker, encoding="utf-8")
    frontend = built / "resources" / "web-dist"
    frontend.mkdir()
    (frontend / "index.html").write_text(f"<main>{marker}</main>\n", encoding="utf-8")
    return session


def _stub_desktop_shell_package_build(monkeypatch, root: Path, *, tree_hash: str) -> None:
    def fake_build(project_root, *, mode, deadline):
        assert desktop_shell._desktop_shell_lock_owned_by_current_process(
            Path(project_root), lock_relative=desktop_shell.PREBUILD_LOCK_RELATIVE
        )
        return _write_built_shell_session(
            Path(project_root), tree_hash=tree_hash, name=f"package-build-{mode}"
        )

    monkeypatch.setattr(
        desktop_shell,
        "_run_desktop_shell_package_build",
        fake_build,
    )


def _write_live_win_unpacked(root: Path) -> Path:
    live = root / "dist" / "desktop" / "win-unpacked"
    live.mkdir(parents=True, exist_ok=True)
    (live / "Vibelution.exe").write_bytes(b"mz")
    (live / "main.js").write_text("old", encoding="utf-8")
    return live


def test_prebuild_lock_is_independent_of_refresh_lock(tmp_path):
    assert desktop_shell._acquire_desktop_shell_refresh_lock(
        tmp_path, lock_relative=desktop_shell.PREBUILD_LOCK_RELATIVE
    ) is True
    assert desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).is_file()
    assert not desktop_shell._refresh_lock_path(tmp_path).is_file()
    assert desktop_shell._acquire_desktop_shell_refresh_lock(tmp_path) is True

    desktop_shell._release_desktop_shell_refresh_lock(tmp_path)
    assert not desktop_shell._refresh_lock_path(tmp_path).is_file()
    assert desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).is_file()

    desktop_shell._release_desktop_shell_refresh_lock(
        tmp_path, lock_relative=desktop_shell.PREBUILD_LOCK_RELATIVE
    )
    assert not desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).is_file()


@pytest.mark.skipif(
    os.name != "nt",
    reason="pythonw resolution and Windows spawn flags",
)
def test_schedule_desktop_shell_prebuild_spawns_pythonw_helper_and_transfers_lock(tmp_path, monkeypatch):
    captured: dict[str, object] = {}

    class FakePopen:
        def __init__(self, args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            self.pid = 4321

    python = tmp_path / "python.exe"
    python.write_text("", encoding="utf-8")
    pythonw = tmp_path / "pythonw.exe"
    pythonw.write_text("", encoding="utf-8")
    monkeypatch.setattr(desktop_shell.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(desktop_shell, "_new_scheduled_helper_job", lambda: None)
    monkeypatch.setattr(desktop_shell, "_resume_scheduled_helper", lambda _process: None)

    result = desktop_shell.schedule_desktop_shell_prebuild(tmp_path, python_executable=str(python))

    args = captured["args"]
    assert args[0] == str(pythonw)
    assert args[args.index("--action") + 1] == "prebuild-desktop-shell"
    assert args[args.index("--workspace") + 1] == str(tmp_path)
    assert captured["kwargs"]["stdin"] is desktop_shell.subprocess.DEVNULL
    flags = int(captured["kwargs"].get("creationflags") or 0)
    assert flags & int(getattr(desktop_shell.subprocess, "CREATE_NO_WINDOW", 0x08000000))
    assert flags & desktop_shell.CREATE_NEW_PROCESS_GROUP
    assert flags & desktop_shell.CREATE_BREAKAWAY_FROM_JOB
    assert flags & desktop_shell.CREATE_SUSPENDED
    assert result["scheduled"] is True
    assert result["helperPid"] == 4321
    lock_payload = json.loads(
        desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).read_text(encoding="utf-8")
    )
    assert lock_payload["pid"] == 4321
    desktop_shell._release_desktop_shell_refresh_lock(
        tmp_path, lock_relative=desktop_shell.PREBUILD_LOCK_RELATIVE
    )


@pytest.mark.parametrize(
    ("kind", "lock_relative"),
    [
        ("refresh", desktop_shell.REFRESH_LOCK_RELATIVE),
        ("prebuild", desktop_shell.PREBUILD_LOCK_RELATIVE),
    ],
)
def test_scheduled_helper_hands_off_lock_before_resume(tmp_path, monkeypatch, kind, lock_relative):
    events: list[str] = []

    class FakePopen:
        pid = 8412
        _handle = 18

    class FakeJob:
        def assign_handle(self, _handle):
            events.append("job-assign")

        def set_kill_on_job_close(self, enabled):
            events.append(f"kill-on-close-{enabled}")

        def close(self):
            events.append("job-close")

    monkeypatch.setattr(desktop_shell.subprocess, "Popen", lambda *_args, **_kwargs: FakePopen())
    monkeypatch.setattr(desktop_shell, "_new_scheduled_helper_job", FakeJob)
    assign = desktop_shell._assign_desktop_shell_refresh_helper

    def record_handoff(
        root,
        helper_pid,
        *,
        lock_relative=desktop_shell.REFRESH_LOCK_RELATIVE,
        lock_token,
    ):
        events.append("handoff")
        return assign(root, helper_pid, lock_relative=lock_relative, lock_token=lock_token)

    def record_resume(process):
        payload = json.loads(
            desktop_shell._refresh_lock_path(tmp_path, lock_relative).read_text(encoding="utf-8")
        )
        assert payload["pid"] == process.pid
        events.append("resume")

    monkeypatch.setattr(desktop_shell, "_assign_desktop_shell_refresh_helper", record_handoff)
    monkeypatch.setattr(desktop_shell, "_resume_scheduled_helper", record_resume)

    if kind == "refresh":
        result = desktop_shell.schedule_desktop_shell_refresh(wait_pid=44, project_root=tmp_path)
    else:
        result = desktop_shell.schedule_desktop_shell_prebuild(tmp_path)

    assert result["scheduled"] is True
    assert events == ["job-assign", "handoff", "resume", "kill-on-close-False", "job-close"]


def test_scheduled_helper_claim_transfers_parent_lock_and_refreshes_started_at(tmp_path, monkeypatch):
    lock_path = desktop_shell._refresh_lock_path(tmp_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(
        json.dumps(
            {
                "pid": 8411,
                "startedAt": "2026-10-01T00:00:00+00:00",
                "ownerToken": "claim-token",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(desktop_shell.os, "getpid", lambda: 8412)
    monkeypatch.setattr(desktop_shell.os, "getppid", lambda: 8411)

    assert desktop_shell._claim_scheduled_desktop_shell_helper_lock(
        tmp_path,
        lock_relative=desktop_shell.REFRESH_LOCK_RELATIVE,
        lock_token="claim-token",
    ) is True

    claimed = json.loads(lock_path.read_text(encoding="utf-8"))
    assert claimed["pid"] == 8412
    assert claimed["ownerToken"] == "claim-token"
    assert claimed["startedAt"] != "2026-10-01T00:00:00+00:00"


@pytest.mark.parametrize(
    ("holder_pid", "token"),
    [(8410, "claim-token"), (8411, "replaced-token")],
)
def test_scheduled_helper_claim_rejects_wrong_parent_or_replaced_owner(
    tmp_path,
    monkeypatch,
    holder_pid,
    token,
):
    lock_path = desktop_shell._refresh_lock_path(tmp_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    original = json.dumps(
        {"pid": holder_pid, "startedAt": "2026-10-01T00:00:00+00:00", "ownerToken": "claim-token"}
    )
    lock_path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(desktop_shell.os, "getpid", lambda: 8412)
    monkeypatch.setattr(desktop_shell.os, "getppid", lambda: 8411)

    assert desktop_shell._claim_scheduled_desktop_shell_helper_lock(
        tmp_path,
        lock_relative=desktop_shell.REFRESH_LOCK_RELATIVE,
        lock_token=token,
    ) is False
    assert lock_path.read_text(encoding="utf-8") == original


def test_scheduled_helper_claim_retries_only_transient_busy_breaker(tmp_path, monkeypatch):
    lock_path = desktop_shell._refresh_lock_path(tmp_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(
        json.dumps({"pid": 8411, "startedAt": "2026-10-01T00:00:00+00:00", "ownerToken": "claim-token"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(desktop_shell.os, "getpid", lambda: 8412)
    monkeypatch.setattr(desktop_shell.os, "getppid", lambda: 8411)
    monkeypatch.setattr(desktop_shell.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(desktop_shell, "SCHEDULED_HELPER_LOCK_CLAIM_RETRY_SECONDS", 0.2)
    real_breaker = desktop_shell._refresh_lock_breaker
    attempts = 0

    @contextmanager
    def busy_twice(path):
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            yield False
            return
        with real_breaker(path) as acquired:
            yield acquired

    monkeypatch.setattr(desktop_shell, "_refresh_lock_breaker", busy_twice)
    assert desktop_shell._claim_scheduled_desktop_shell_helper_lock(
        tmp_path,
        lock_relative=desktop_shell.REFRESH_LOCK_RELATIVE,
        lock_token="claim-token",
    ) is True
    assert attempts == 3
    assert json.loads(lock_path.read_text(encoding="utf-8"))["pid"] == 8412


def test_scheduled_helper_retirement_releases_updated_pid_but_preserves_new_token(tmp_path):
    lock_path = desktop_shell._refresh_lock_path(tmp_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(
        json.dumps({"pid": 8412, "ownerToken": "retiring-token", "startedAt": "updated"}),
        encoding="utf-8",
    )
    assert desktop_shell._release_scheduled_helper_lock(
        tmp_path,
        lock_relative=desktop_shell.REFRESH_LOCK_RELATIVE,
        lock_token="retiring-token",
    ) is True
    assert not lock_path.exists()

    lock_path.write_text(
        json.dumps({"pid": 9200, "ownerToken": "new-token", "startedAt": "new-owner"}),
        encoding="utf-8",
    )
    assert desktop_shell._release_scheduled_helper_lock(
        tmp_path,
        lock_relative=desktop_shell.REFRESH_LOCK_RELATIVE,
        lock_token="retiring-token",
    ) is True
    assert json.loads(lock_path.read_text(encoding="utf-8"))["ownerToken"] == "new-token"


@pytest.mark.parametrize(
    ("kind", "lock_relative"),
    [
        ("refresh", desktop_shell.REFRESH_LOCK_RELATIVE),
        ("prebuild", desktop_shell.PREBUILD_LOCK_RELATIVE),
    ],
)
def test_scheduled_helper_handoff_failure_retires_process_before_releasing_lock(
    tmp_path,
    monkeypatch,
    kind,
    lock_relative,
):
    class FakePopen:
        pid = 8413

        def __init__(self):
            self.returncode = None
            self.terminate_calls = 0
            self.kill_calls = 0

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminate_calls += 1
            self.returncode = -15

        def kill(self):
            self.kill_calls += 1
            self.returncode = -9

        def wait(self, timeout=None):
            if self.returncode is None:
                raise desktop_shell.subprocess.TimeoutExpired("helper", timeout)
            return self.returncode

    process = FakePopen()
    spawn_count = 0

    def spawn(*_args, **_kwargs):
        nonlocal spawn_count
        spawn_count += 1
        return process

    def fail_handoff(*_args, **_kwargs):
        raise OSError("synthetic lock handoff failure")

    monkeypatch.setattr(desktop_shell.subprocess, "Popen", spawn)
    monkeypatch.setattr(desktop_shell, "_new_scheduled_helper_job", lambda: None)
    monkeypatch.setattr(desktop_shell, "_assign_desktop_shell_refresh_helper", fail_handoff)
    monkeypatch.setattr(
        desktop_shell,
        "_resume_scheduled_helper",
        lambda _process: (_ for _ in ()).throw(AssertionError("failed handoff must not resume helper")),
    )

    if kind == "refresh":
        schedule = lambda: desktop_shell.schedule_desktop_shell_refresh(wait_pid=44, project_root=tmp_path)
    else:
        schedule = lambda: desktop_shell.schedule_desktop_shell_prebuild(tmp_path)

    with pytest.raises(RuntimeError, match="helper could not be started safely"):
        schedule()

    assert process.terminate_calls == 1
    assert process.poll() is not None
    assert not desktop_shell._refresh_lock_path(tmp_path, lock_relative).exists()
    assert spawn_count == 1


@pytest.mark.parametrize("retire_job_tree", [True, False])
def test_clear_kill_on_job_close_failure_retires_before_unlocking(tmp_path, monkeypatch, retire_job_tree):
    events: list[str] = []

    class FakePopen:
        pid = 8415
        _handle = 19

        def __init__(self):
            self.returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            if retire_job_tree:
                self.returncode = -15

        def kill(self):
            if retire_job_tree:
                self.returncode = -9

        def wait(self, timeout=None):
            if self.returncode is None:
                raise desktop_shell.subprocess.TimeoutExpired("helper", timeout)
            return self.returncode

    process = FakePopen()

    class FakeJob:
        def __init__(self):
            self.active = 1

        def assign_handle(self, _handle):
            events.append("job-assign")

        def set_kill_on_job_close(self, enabled):
            events.append(f"kill-on-close-{enabled}")
            if not enabled:
                raise OSError("synthetic Job detach failure")

        def active_count(self):
            return self.active

        def terminate(self):
            events.append("job-terminate")
            if retire_job_tree:
                self.active = 0
                process.returncode = -9

        def close(self):
            events.append("job-close")

    job = FakeJob()
    monkeypatch.setattr(desktop_shell, "SCHEDULED_HELPER_RETIRE_TIMEOUT_SECONDS", 0.02)
    monkeypatch.setattr(desktop_shell.subprocess, "Popen", lambda *_args, **_kwargs: process)
    monkeypatch.setattr(desktop_shell, "_new_scheduled_helper_job", lambda: job)
    monkeypatch.setattr(desktop_shell, "_resume_scheduled_helper", lambda _process: events.append("resume"))

    if retire_job_tree:
        with pytest.raises(RuntimeError, match="helper could not be started safely"):
            desktop_shell.schedule_desktop_shell_refresh(wait_pid=44, project_root=tmp_path)
        assert process.poll() is not None
        assert not desktop_shell._refresh_lock_path(tmp_path).exists()
    else:
        with pytest.raises(desktop_shell.ScheduledHelperRetirementError, match="lock remains held"):
            desktop_shell.schedule_desktop_shell_refresh(wait_pid=44, project_root=tmp_path)
        assert desktop_shell._refresh_lock_path(tmp_path).is_file()
        job.active = 0
        process.returncode = -9
        assert desktop_shell._retry_pending_scheduled_helper_retirements(tmp_path) is True
        assert not desktop_shell._refresh_lock_path(tmp_path).exists()

    assert events.index("resume") < events.index("kill-on-close-False")
    assert events.index("kill-on-close-False") < events.index("kill-on-close-True")


@pytest.mark.parametrize(
    ("kind", "lock_relative"),
    [
        ("refresh", desktop_shell.REFRESH_LOCK_RELATIVE),
        ("prebuild", desktop_shell.PREBUILD_LOCK_RELATIVE),
    ],
)
def test_unconfirmed_helper_retirement_keeps_lock_and_blocks_reschedule(
    tmp_path,
    monkeypatch,
    kind,
    lock_relative,
):
    class FakePopen:
        pid = 8414

        def __init__(self):
            self.returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            return None

        def kill(self):
            return None

        def wait(self, timeout=None):
            if self.returncode is None:
                raise desktop_shell.subprocess.TimeoutExpired("helper", timeout)
            return self.returncode

    process = FakePopen()
    spawn_count = 0
    monkeypatch.setattr(desktop_shell, "SCHEDULED_HELPER_RETIRE_TIMEOUT_SECONDS", 0.02)

    def spawn(*_args, **_kwargs):
        nonlocal spawn_count
        spawn_count += 1
        return process

    monkeypatch.setattr(desktop_shell.subprocess, "Popen", spawn)
    monkeypatch.setattr(desktop_shell, "_new_scheduled_helper_job", lambda: None)
    monkeypatch.setattr(
        desktop_shell,
        "_assign_desktop_shell_refresh_helper",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("synthetic handoff failure")),
    )

    if kind == "refresh":
        schedule = lambda: desktop_shell.schedule_desktop_shell_refresh(wait_pid=44, project_root=tmp_path)
    else:
        schedule = lambda: desktop_shell.schedule_desktop_shell_prebuild(tmp_path)

    with pytest.raises(desktop_shell.ScheduledHelperRetirementError, match="lock remains held"):
        schedule()

    lock_path = desktop_shell._refresh_lock_path(tmp_path, lock_relative)
    assert lock_path.is_file()
    blocked = schedule()
    assert blocked["scheduled"] is False
    assert blocked["reason"] == "helper_retirement_pending"
    assert spawn_count == 1
    assert lock_path.is_file()

    process.returncode = -9
    assert desktop_shell._retry_pending_scheduled_helper_retirements(tmp_path) is True
    assert not lock_path.exists()


def test_pending_helper_retirement_keeps_handles_open_until_lock_release_succeeds(tmp_path, monkeypatch):
    class FakeHandle:
        closed = False

        def Close(self):
            self.closed = True

    class FakePopen:
        pid = 8416

        def __init__(self):
            self.returncode = None
            self._handle = FakeHandle()

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = -15

        def kill(self):
            self.returncode = -9

        def wait(self, timeout=None):
            if self.returncode is None:
                raise desktop_shell.subprocess.TimeoutExpired("helper", timeout)
            return self.returncode

    class FakeJob:
        def __init__(self):
            self.active = 1
            self.closed = False

        def assign_handle(self, _handle):
            pass

        def set_kill_on_job_close(self, enabled):
            if not enabled:
                raise OSError("synthetic Job detach failure")

        def active_count(self):
            return self.active

        def terminate(self):
            self.active = 0

        def close(self):
            self.closed = True

    process = FakePopen()
    job = FakeJob()
    release_attempts = 0
    release_lock = desktop_shell._release_scheduled_helper_lock

    def fail_first_release(*args, **kwargs):
        nonlocal release_attempts
        release_attempts += 1
        if release_attempts == 1:
            return False
        return release_lock(*args, **kwargs)

    monkeypatch.setattr(desktop_shell.subprocess, "Popen", lambda *_args, **_kwargs: process)
    monkeypatch.setattr(desktop_shell, "_new_scheduled_helper_job", lambda: job)
    monkeypatch.setattr(
        desktop_shell,
        "_resume_scheduled_helper",
        lambda _process: None,
    )
    monkeypatch.setattr(desktop_shell, "_release_scheduled_helper_lock", fail_first_release)

    with pytest.raises(desktop_shell.ScheduledHelperRetirementError, match="lock remains held"):
        desktop_shell.schedule_desktop_shell_refresh(wait_pid=44, project_root=tmp_path)

    assert process.poll() is not None
    assert process._handle.closed is False
    assert job.closed is False
    assert desktop_shell._refresh_lock_path(tmp_path).is_file()

    assert desktop_shell._retry_pending_scheduled_helper_retirements(tmp_path) is True
    assert process._handle is None
    assert job.closed is True
    assert not desktop_shell._refresh_lock_path(tmp_path).exists()


def test_concurrent_pending_helper_retries_retire_and_close_owner_once(tmp_path, monkeypatch):
    retire_started = threading.Event()
    allow_retire_to_finish = threading.Event()
    second_retire_started = threading.Event()
    second_call_started = threading.Event()
    counts = {"retire": 0, "release": 0, "close": 0}
    owner = desktop_shell._ScheduledHelperOwner(process=object(), job=object())

    def retire(_owner, *, timeout):
        assert _owner is owner
        assert timeout == desktop_shell.SCHEDULED_HELPER_RETIRE_TIMEOUT_SECONDS
        counts["retire"] += 1
        if counts["retire"] == 1:
            retire_started.set()
            assert allow_retire_to_finish.wait(timeout=2)
        else:
            second_retire_started.set()
        return True

    def release(_project_root, **_kwargs):
        counts["release"] += 1
        return True

    def close(_owner):
        assert _owner is owner
        counts["close"] += 1
        return True

    monkeypatch.setattr(desktop_shell, "_retire_scheduled_helper_owner", retire)
    monkeypatch.setattr(desktop_shell, "_release_scheduled_helper_lock", release)
    monkeypatch.setattr(desktop_shell, "_close_scheduled_helper_owner", close)
    desktop_shell._register_pending_scheduled_helper_retirement(
        tmp_path,
        owner,
        lock_relative=desktop_shell.REFRESH_LOCK_RELATIVE,
        lock_token="owner-token",
    )

    results: list[bool] = []
    errors: list[BaseException] = []

    def retry(*, signal_start: threading.Event | None = None):
        try:
            if signal_start is not None:
                signal_start.set()
            results.append(desktop_shell._retry_pending_scheduled_helper_retirements(tmp_path))
        except BaseException as exc:
            errors.append(exc)

    first = threading.Thread(target=retry, name="scheduled-helper-retry-first")
    second = threading.Thread(
        target=retry,
        kwargs={"signal_start": second_call_started},
        name="scheduled-helper-retry-second",
    )
    first.start()
    try:
        assert retire_started.wait(timeout=1)
        second.start()
        assert second_call_started.wait(timeout=1)
        assert not second_retire_started.wait(timeout=0.1)
    finally:
        allow_retire_to_finish.set()
        first.join(timeout=2)
        if second.ident is not None:
            second.join(timeout=2)

    assert not first.is_alive()
    assert not second.is_alive()
    assert errors == []
    assert results == [True, True]
    assert counts == {"retire": 1, "release": 1, "close": 1}


@pytest.mark.skipif(os.name != "nt", reason="real suspended process rollback is Windows-specific")
def test_refresh_handoff_failure_never_runs_isolated_suspended_helper(tmp_path, monkeypatch):
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    if not pythonw.is_file():
        pytest.skip("the active interpreter has no sibling pythonw.exe")
    entry = tmp_path / "scripts" / "vibelution_desktop_entry.py"
    entry.parent.mkdir(parents=True)
    marker = tmp_path / "helper-started.txt"
    entry.write_text(
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('started', encoding='utf-8')\n"
        "import time\n"
        "time.sleep(10)\n",
        encoding="utf-8",
    )
    real_popen = desktop_shell.subprocess.Popen
    spawned: list[subprocess.Popen] = []

    def capture_popen(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        spawned.append(process)
        return process

    def delayed_handoff_failure(*_args, **_kwargs):
        time.sleep(0.2)
        raise OSError("synthetic isolated handoff failure")

    monkeypatch.setattr(desktop_shell.subprocess, "Popen", capture_popen)
    monkeypatch.setattr(desktop_shell, "_assign_desktop_shell_refresh_helper", delayed_handoff_failure)

    with pytest.raises(RuntimeError, match="helper could not be started safely"):
        desktop_shell.schedule_desktop_shell_refresh(
            wait_pid=0,
            project_root=tmp_path,
            python_executable=str(python),
        )

    assert len(spawned) == 1
    assert spawned[0].poll() is not None
    assert not marker.exists()


def test_schedule_desktop_shell_prebuild_skips_while_refresh_lock_held(tmp_path, monkeypatch):
    _write_refresh_lock(tmp_path, pid=99140)

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("prebuild helper must not spawn while refresh holds its lock")

    monkeypatch.setattr(desktop_shell.subprocess, "Popen", fail_if_called)
    result = desktop_shell.schedule_desktop_shell_prebuild(tmp_path)
    assert result["scheduled"] is False
    assert result["reason"] == "refresh_in_progress"


def test_schedule_desktop_shell_prebuild_skips_when_prebuild_lock_held(tmp_path, monkeypatch):
    _write_prebuild_lock(tmp_path, pid=99141)
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: True)
    # The holder process predates the lock, so it is the real holder.
    monkeypatch.setattr(desktop_shell, "_process_create_time", lambda pid: 0.0)

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("prebuild helper must not spawn while another prebuild runs")

    monkeypatch.setattr(desktop_shell.subprocess, "Popen", fail_if_called)
    result = desktop_shell.schedule_desktop_shell_prebuild(tmp_path)
    assert result["scheduled"] is False
    assert result["reason"] == "prebuild_in_progress"


def test_schedule_desktop_shell_prebuild_skips_during_cooldown(tmp_path, monkeypatch):
    desktop_shell._record_shell_failure_marker(
        desktop_shell._prebuild_failure_path(tmp_path),
        reason="prebuild_failed",
        detail="boom",
    )

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("prebuild helper must not spawn during cooldown")

    monkeypatch.setattr(desktop_shell.subprocess, "Popen", fail_if_called)
    result = desktop_shell.schedule_desktop_shell_prebuild(tmp_path)
    assert result["scheduled"] is False
    assert result["reason"] == "prebuild_cooldown"


def test_run_desktop_shell_prebuild_skips_when_shell_current(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_shell, "inspect_desktop_shell", lambda root: {"stale": False, "reason": "current"})

    def fail_run(*_args, **_kwargs):
        raise AssertionError("current shell must not trigger a staging build")

    monkeypatch.setattr(desktop_shell.subprocess, "run", fail_run)
    result = desktop_shell.run_desktop_shell_prebuild(tmp_path)
    assert result["ok"] is True
    assert result["skipped"] == "current"
    assert not desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).is_file()


def _write_current_staging_beside_stale_live(root: Path, monkeypatch) -> tuple[Path, Path]:
    _write_packaged_shell(root, tree_hash="a" * 40, asar_mtime=2_000_000_000)
    live = desktop_shell.packaged_desktop_exe(root).parent
    staged = root / desktop_shell.STAGING_WIN_UNPACKED_RELATIVE
    shutil.copytree(live, staged)
    provenance_path = desktop_shell.packaged_provenance_path(root)
    provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
    provenance["electronTreeHash"] = "b" * 40
    provenance_path.write_text(json.dumps(provenance), encoding="utf-8")
    # The staged artifact, rather than the older live asar, owns source freshness.
    os.utime(desktop_shell.packaged_asar_path(root), (1, 1))
    _mock_frontend_inspection(monkeypatch, root)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda *_args: "a" * 40)
    monkeypatch.setattr(
        desktop_shell, "run_git", lambda *_args, **_kwargs: types.SimpleNamespace(returncode=0, stdout=""),
    )
    return live, staged


def _shell_tree_snapshot(root: Path) -> dict:
    return {
        path.relative_to(root).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in root.rglob("*") if path.is_file()
    }


@pytest.mark.windows
def test_prebuild_reuses_staging_after_an_unrelated_commit(tmp_path, monkeypatch):
    live, staged = _write_current_staging_beside_stale_live(tmp_path, monkeypatch)
    before_live, before_staged = _shell_tree_snapshot(live), _shell_tree_snapshot(staged)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda _root, spec: "c" * 40 if spec == "HEAD" else "a" * 40)
    monkeypatch.setattr(desktop_shell, "_run_desktop_shell_package_build",
        lambda *_args, **_kwargs: pytest.fail("unchanged package inputs must not rebuild for a new commit"))

    result = desktop_shell.run_desktop_shell_prebuild(tmp_path)
    assert result["ok"] is True and result["staged"] is True
    assert _shell_tree_snapshot(live) == before_live
    assert _shell_tree_snapshot(staged) == before_staged


@pytest.mark.windows
def test_prebuild_reuses_current_staging_without_touching_live_or_building(tmp_path, monkeypatch):
    live, staged = _write_current_staging_beside_stale_live(tmp_path, monkeypatch)
    before_live, before_staged = _shell_tree_snapshot(live), _shell_tree_snapshot(staged)
    assert desktop_shell.inspect_desktop_shell(tmp_path)["stale"] is True

    def unexpected_build(*_args, **_kwargs):
        pytest.fail("strictly current staging must not trigger another package build")

    monkeypatch.setattr(desktop_shell, "_run_desktop_shell_package_build", unexpected_build)
    events = []
    monkeypatch.setattr(desktop_shell, "_append_refresh_log", lambda _root, event, **fields: events.append((event, fields)))
    monkeypatch.setattr(
        "core.runtime_manager.daemon._preflight_frontend_build_for_restart", lambda *_args, **_kwargs: {"ok": True},
    )
    original_verify = assistant_builder.verify_launcher_assistant_payload
    verifications = []

    def verify(payload, **kwargs):
        assert desktop_shell._desktop_shell_lock_owned_by_current_process(
            tmp_path, lock_relative=desktop_shell.PREBUILD_LOCK_RELATIVE,
        )
        verifications.append(Path(payload))
        return original_verify(payload, **kwargs)

    monkeypatch.setattr(assistant_builder, "verify_launcher_assistant_payload", verify)
    result = desktop_shell.run_desktop_shell_prebuild(tmp_path)
    assert result["ok"] is True and result["staged"] is True
    assert result["electronTreeHash"] == "a" * 40
    prepared = desktop_shell.ensure_latest_launcher(tmp_path, shell_kind="packaged")
    assert prepared["ok"] is True and prepared["electron"]["prepared"] is True
    assert verifications == [assistant_builder._trusted_root(staged / "resources/launcher-assistant")] * 2
    assert events == [("prebuild.reused", {"electronTreeHash": "a" * 40})] * 2
    assert _shell_tree_snapshot(live) == before_live
    assert _shell_tree_snapshot(staged) == before_staged
    assert not desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).exists()


@pytest.mark.windows
def test_live_inspection_keeps_assistant_rejection_before_frontend_rejection(tmp_path, monkeypatch):
    _write_packaged_shell(tmp_path, tree_hash="a" * 40, asar_mtime=2_000_000_000)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda *_args: "a" * 40)
    (tmp_path / "core/__init__.py").write_bytes(b"changed source")
    (desktop_shell.packaged_frontend_dist(tmp_path) / "index.html").write_bytes(b"tampered frontend")
    assert desktop_shell.inspect_desktop_shell(tmp_path)["reason"] == "assistant_source_mismatch"


@pytest.mark.parametrize("fault", [
    "exe_missing", "asar_missing", "provenance_missing", "electron_tree", "electron_tree_unavailable",
    "native_source_commit_invalid", "native_source_commit_missing", "electron_dirty", "electron_source_dirty", "electron_status_unavailable",
    "frontend_bytes", "frontend_tree", "frontend_build_key", "frontend_source_commit", "frontend_source_stale",
    "active_frontend_bytes", "assistant_missing", "assistant_bytes", "assistant_source", "assistant_provenance",
])
@pytest.mark.windows
def test_prebuild_rebuilds_staging_when_current_package_cannot_be_proven(tmp_path, monkeypatch, fault):
    live, staged = _write_current_staging_beside_stale_live(tmp_path, monkeypatch)
    proof_path = staged / "resources/app.asar.unpacked/package-provenance.json"
    proof = json.loads(proof_path.read_text(encoding="utf-8"))
    if fault in {"exe_missing", "asar_missing", "provenance_missing", "assistant_missing"}:
        paths = {
            "exe_missing": staged / "Vibelution.exe", "asar_missing": staged / "resources/app.asar",
            "provenance_missing": proof_path, "assistant_missing": staged / "resources/launcher-assistant/manifest.json",
        }
        paths[fault].unlink()
    elif fault in {"electron_tree", "native_source_commit_invalid", "native_source_commit_missing", "frontend_tree",
                   "frontend_build_key", "frontend_source_commit", "assistant_provenance"}:
        key = {
            "electron_tree": "electronTreeHash", "native_source_commit_invalid": "sourceCommit",
            "native_source_commit_missing": "sourceCommit", "frontend_tree": "frontendTreeHash",
            "frontend_build_key": "frontendBuildKey", "frontend_source_commit": "frontendSourceCommit",
            "assistant_provenance": "assistant",
        }[fault]
        proof[key] = ({} if key == "assistant" else "not-a-commit" if fault.endswith("invalid")
                      else "" if fault.endswith("missing") else "c" * len(str(proof[key])))
        proof_path.write_text(json.dumps(proof), encoding="utf-8")
    elif fault == "electron_tree_unavailable":
        monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda _root, spec: "" if ":" in spec else "a" * 40)
    elif fault in {"electron_dirty", "electron_source_dirty", "electron_status_unavailable"}:
        source = tmp_path / ("desktop/electron/package.json" if fault == "electron_dirty" else "desktop/electron/src/main.ts")
        source.write_text("export const changed = true;\n", encoding="utf-8")
        os.utime(source, (1, 1))  # Old timestamps cannot prove dirty source matches the staged build.

        def git_status(args, **_kwargs):
            assert args[-1] in {"desktop/electron", "desktop/electron/src"}
            if fault == "electron_dirty" and args[-1] == "desktop/electron/src":
                return types.SimpleNamespace(returncode=0, stdout="")
            return types.SimpleNamespace(returncode=int(fault.endswith("unavailable")), stdout=" M desktop/electron/src/main.ts")

        monkeypatch.setattr(desktop_shell, "run_git", git_status)
    elif fault in {"frontend_bytes", "active_frontend_bytes"}:
        frontend = staged / "resources/web-dist" if fault == "frontend_bytes" else tmp_path / "web/.vibelution-builds/release-current"
        (frontend / "index.html").write_bytes(b"tampered frontend")
    elif fault == "frontend_source_stale":
        _mock_frontend_inspection(monkeypatch, tmp_path, current=False)
    elif fault == "assistant_bytes":
        (staged / "resources/launcher-assistant/python/pythonw.exe").write_bytes(b"tampered runtime")
    elif fault == "assistant_source":
        (tmp_path / "core/__init__.py").write_bytes(b"changed source")
    else:
        raise AssertionError(fault)
    before_live = _shell_tree_snapshot(live)
    builds = []
    verifications = []
    events = []
    original_verify = assistant_builder.verify_launcher_assistant_payload

    def verify(payload, **kwargs):
        verifications.append(Path(payload))
        return original_verify(payload, **kwargs)

    monkeypatch.setattr(assistant_builder, "verify_launcher_assistant_payload", verify)
    monkeypatch.setattr(desktop_shell, "_append_refresh_log", lambda _root, event, **fields: events.append((event, fields)))

    def build(root, **_kwargs):
        assert desktop_shell._desktop_shell_lock_owned_by_current_process(
            root, lock_relative=desktop_shell.PREBUILD_LOCK_RELATIVE,
        )
        builds.append(root)
        raise RuntimeError("fixture rebuild required")

    monkeypatch.setattr(desktop_shell, "_run_desktop_shell_package_build", build)
    result = desktop_shell.run_desktop_shell_prebuild(tmp_path)
    assert builds == [tmp_path]
    assert result["ok"] is False and "fixture rebuild required" in result["message"]
    assert len(verifications) == (1 if fault == "assistant_bytes" else 0)
    assert events[0][0] == "prebuild.reuse_rejected"
    assert set(events[0][1]) == {"reason"}
    frontend_reasons = {
        "frontend_bytes": "frontend_package_content_mismatch", "frontend_tree": "frontend_source_mismatch",
        "frontend_build_key": "frontend_build_key_mismatch", "frontend_source_commit": "frontend_source_commit_mismatch",
        "frontend_source_stale": "frontend_source_stale", "active_frontend_bytes": "frontend_release_mismatch",
    }
    if fault in frontend_reasons:
        assert events[0][1]["reason"] == frontend_reasons[fault]
    assert _shell_tree_snapshot(live) == before_live
    assert not desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).exists()


@pytest.mark.parametrize("mutation", ["unusable", "path_changed"])
@pytest.mark.windows
def test_prebuild_rechecks_active_release_after_full_assistant_verification(tmp_path, monkeypatch, mutation):
    _live, staged = _write_current_staging_beside_stale_live(tmp_path, monkeypatch)
    active = tmp_path / "web/.vibelution-builds/release-current"
    original_verify = assistant_builder.verify_launcher_assistant_payload
    verifications = []
    events = []

    def verify(payload, **kwargs):
        result = original_verify(payload, **kwargs)
        verifications.append(Path(payload))
        if mutation == "unusable":
            (active / "index.html").unlink()
        else:
            replacement = active.with_name("release-replaced")
            shutil.copytree(active, replacement)
            (active.parent / "active.json").write_text(
                json.dumps({"release": replacement.name, "buildKey": "e" * 64}), encoding="utf-8",
            )
        return result

    def build(*_args, **_kwargs):
        raise RuntimeError("fixture rebuild required")

    monkeypatch.setattr(assistant_builder, "verify_launcher_assistant_payload", verify)
    monkeypatch.setattr(desktop_shell, "_run_desktop_shell_package_build", build)
    monkeypatch.setattr(desktop_shell, "_append_refresh_log", lambda _root, event, **fields: events.append((event, fields)))
    result = desktop_shell.run_desktop_shell_prebuild(tmp_path)
    assert result["ok"] is False and "fixture rebuild required" in result["message"]
    assert verifications == [assistant_builder._trusted_root(staged / "resources/launcher-assistant")]
    assert events[0] == ("prebuild.reuse_rejected", {"reason": "frontend_release_mismatch"})
    assert not desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).exists()


@pytest.mark.parametrize("reason", ["frontend_source_mismatch", "x" * 500, "", None])
def test_prebuild_logs_a_bounded_reuse_rejection_reason(tmp_path, monkeypatch, reason):
    events = []

    def inspect(*_args, **_kwargs):
        if reason is None:
            raise ValueError("private inspection error detail")
        return {"stale": True, "reason": reason}

    monkeypatch.setattr(desktop_shell, "inspect_desktop_shell", lambda _root: {"stale": True})
    monkeypatch.setattr(desktop_shell, "_inspect_desktop_shell_package", inspect)
    monkeypatch.setattr(desktop_shell, "_stage_desktop_shell", lambda *_args, **_kwargs: {"electronTreeHash": "a" * 40})
    monkeypatch.setattr(desktop_shell, "_append_refresh_log", lambda _root, event, **fields: events.append((event, fields)))
    assert desktop_shell.run_desktop_shell_prebuild(tmp_path)["ok"] is True
    assert events[0] == ("prebuild.reuse_rejected", {"reason": (reason or "inspection_failed")[:120]})


def test_run_desktop_shell_prebuild_skips_while_refresh_lock_held(tmp_path, monkeypatch):
    _write_refresh_lock(tmp_path, pid=os.getpid())
    # The holder process predates its lock, so it is the real live owner.
    monkeypatch.setattr(desktop_shell, "_process_create_time", lambda _pid: 0.0)
    monkeypatch.setattr(
        desktop_shell,
        "inspect_desktop_shell",
        lambda root: (_ for _ in ()).throw(AssertionError("refresh takes precedence over prebuild")),
    )
    result = desktop_shell.run_desktop_shell_prebuild(tmp_path)
    assert result["ok"] is True
    assert result["skipped"] == "refresh_in_progress"
    assert not desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).is_file()


def test_run_desktop_shell_prebuild_ignores_dead_refresh_lock(tmp_path, monkeypatch):
    """A crashed helper's lock must not make every preparation a benign skip."""
    _write_refresh_lock(tmp_path, pid=99142)
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda _pid: False)
    monkeypatch.setattr(desktop_shell, "inspect_desktop_shell", lambda _root: {"stale": False, "reason": "current"})

    result = desktop_shell.run_desktop_shell_prebuild(tmp_path)

    assert result["ok"] is True
    assert result["skipped"] == "current"


@pytest.mark.windows
def test_run_desktop_shell_prebuild_stages_valid_build(tmp_path, monkeypatch):
    monkeypatch.setattr(
        desktop_shell,
        "inspect_desktop_shell",
        lambda root: {"stale": True, "reason": "provenance_mismatch"},
    )
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: "a" * 40)
    _stub_desktop_shell_package_build(monkeypatch, tmp_path, tree_hash="a" * 40)
    result = desktop_shell.run_desktop_shell_prebuild(tmp_path)
    assert result["ok"] is True
    assert result["staged"] is True
    assert (tmp_path / desktop_shell.STAGING_WIN_UNPACKED_RELATIVE / "Vibelution.exe").is_file()
    assert not desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).is_file()
    assert (
        desktop_shell._recent_shell_failure_marker(
            desktop_shell._prebuild_failure_path(tmp_path),
            cooldown_seconds=desktop_shell.PREBUILD_COOLDOWN_SECONDS,
        )
        is None
    )


@pytest.mark.windows
def test_run_desktop_shell_prebuild_discards_staging_on_provenance_mismatch(tmp_path, monkeypatch):
    monkeypatch.setattr(
        desktop_shell,
        "inspect_desktop_shell",
        lambda root: {"stale": True, "reason": "provenance_mismatch"},
    )
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: "a" * 40)
    _stub_desktop_shell_package_build(monkeypatch, tmp_path, tree_hash="b" * 40)
    result = desktop_shell.run_desktop_shell_prebuild(tmp_path)
    assert result["ok"] is False
    assert not (tmp_path / desktop_shell.STAGING_OUTPUT_DIR_RELATIVE).exists()
    marker = desktop_shell._recent_shell_failure_marker(
        desktop_shell._prebuild_failure_path(tmp_path),
        cooldown_seconds=desktop_shell.PREBUILD_COOLDOWN_SECONDS,
    )
    assert marker is not None
    assert marker["reason"] == "prebuild_failed"
    assert not desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).is_file()


def test_run_desktop_shell_prebuild_failure_records_cooldown_and_releases_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(
        desktop_shell,
        "inspect_desktop_shell",
        lambda root: {"stale": True, "reason": "provenance_mismatch"},
    )
    monkeypatch.setattr(
        desktop_shell,
        "_run_desktop_shell_package_build",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    result = desktop_shell.run_desktop_shell_prebuild(tmp_path)
    assert result["ok"] is False
    marker = desktop_shell._recent_shell_failure_marker(
        desktop_shell._prebuild_failure_path(tmp_path),
        cooldown_seconds=desktop_shell.PREBUILD_COOLDOWN_SECONDS,
    )
    assert marker is not None
    assert marker["reason"] == "prebuild_failed"
    assert not desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).is_file()


def test_npm_failure_detail_combines_both_streams():
    result = types.SimpleNamespace(
        returncode=1,
        stdout="step output\nnpm ERR! real failure",
        stderr="dist\\preload.cjs 1.7kb\n\nDone in 6ms",
    )
    detail = desktop_shell._npm_failure_detail(result)
    assert "npm ERR! real failure" in detail
    assert "Done in 6ms" in detail


def test_stage_desktop_shell_failure_detail_carries_stdout_error(tmp_path, monkeypatch):
    monkeypatch.setattr(
        desktop_shell,
        "_run_desktop_shell_package_build",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("npm ERR! write:provenance refused\n--\nDone in 6ms")
        ),
    )
    with pytest.raises(RuntimeError) as excinfo:
        desktop_shell._stage_desktop_shell(tmp_path)
    assert "write:provenance refused" in str(excinfo.value)
    assert "Done in 6ms" in str(excinfo.value)


def test_run_desktop_shell_prebuild_releases_lock_when_build_explodes(tmp_path, monkeypatch):
    monkeypatch.setattr(
        desktop_shell,
        "inspect_desktop_shell",
        lambda root: {"stale": True, "reason": "provenance_mismatch"},
    )

    monkeypatch.setattr(
        desktop_shell,
        "_run_desktop_shell_package_build",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("npm vanished")),
    )
    result = desktop_shell.run_desktop_shell_prebuild(tmp_path)
    assert result["ok"] is False
    assert "npm vanished" in result["message"]
    marker = desktop_shell._recent_shell_failure_marker(
        desktop_shell._prebuild_failure_path(tmp_path),
        cooldown_seconds=desktop_shell.PREBUILD_COOLDOWN_SECONDS,
    )
    assert marker is not None
    assert not desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).is_file()


@pytest.mark.windows
def test_try_promote_staged_desktop_shell_rejects_mismatched_and_incomplete_staging(tmp_path, monkeypatch):
    tree = "a" * 40
    live = _write_live_win_unpacked(tmp_path)
    _write_staged_shell(tmp_path, tree_hash="b" * 40)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)

    assert desktop_shell._try_promote_staged_desktop_shell(tmp_path) is False
    assert (live / "main.js").read_text(encoding="utf-8") == "old"

    shutil.rmtree(tmp_path / desktop_shell.STAGING_OUTPUT_DIR_RELATIVE)
    assert desktop_shell._try_promote_staged_desktop_shell(tmp_path) is False
    assert (live / "main.js").read_text(encoding="utf-8") == "old"


@pytest.mark.windows
def test_try_promote_staged_desktop_shell_yields_to_running_prebuild(tmp_path, monkeypatch):
    """A live prebuild helper owns the staging tree; promotion must not race it.

    electron-builder's copy order is unspecified, so exe and provenance can be
    visible while the rest of the package is still being written. With the
    helper holding the prebuild lock, promotion must yield (False) and leave
    both the live tree and the staging untouched.
    """

    tree = "a" * 40
    live = _write_live_win_unpacked(tmp_path)
    staged = _write_staged_shell(tmp_path, tree_hash=tree)
    _write_prebuild_lock(tmp_path, pid=99150)
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: True)
    # The holder predates the lock, so it is the real helper, not a recycled PID.
    monkeypatch.setattr(desktop_shell, "_process_create_time", lambda pid: 0.0)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)

    assert desktop_shell._try_promote_staged_desktop_shell(tmp_path) is False
    assert (live / "main.js").read_text(encoding="utf-8") == "old"
    assert (staged / "main.js").read_text(encoding="utf-8") == "new"
    assert desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).is_file()
    assert not (tmp_path / desktop_shell.PREVIOUS_WIN_UNPACKED_RELATIVE).exists()


@pytest.mark.windows
def test_rebuild_desktop_shell_waits_for_prebuild_then_promotes_without_parallel_package_build(tmp_path, monkeypatch):
    tree = "a" * 40
    live = _write_live_win_unpacked(tmp_path)
    _write_staged_shell(tmp_path, tree_hash=tree)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(
        desktop_shell,
        "inspect_desktop_shell",
        lambda root: {"stale": False, "reason": "current", "currentElectronTree": tree},
    )
    attempts = {"count": 0}

    def acquire_after_prebuild_finishes(root, *, lock_relative=desktop_shell.REFRESH_LOCK_RELATIVE):
        assert lock_relative == desktop_shell.PREBUILD_LOCK_RELATIVE
        attempts["count"] += 1
        return attempts["count"] >= 2

    monkeypatch.setattr(desktop_shell, "_acquire_desktop_shell_refresh_lock", acquire_after_prebuild_finishes)
    monkeypatch.setattr(
        desktop_shell,
        "_run_desktop_shell_package_build",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not build beside prebuild")),
        raising=False,
    )
    monkeypatch.setattr(
        desktop_shell.subprocess,
        "run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not build beside prebuild")),
    )
    result = desktop_shell.rebuild_desktop_shell(tmp_path)
    assert result["rebuilt"] is True
    assert result["promotedFromStaging"] is True
    assert attempts["count"] == 2
    assert (live / "main.js").read_text(encoding="utf-8") == "new"


def test_rebuild_desktop_shell_refreshes_frontend_before_packaging(tmp_path, monkeypatch):
    tree = "a" * 40
    order: list[str] = []
    _write_live_win_unpacked(tmp_path)

    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(desktop_shell, "_wait_for_desktop_shell_build_lock", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(desktop_shell, "_release_desktop_shell_refresh_lock", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(desktop_shell, "_raise_if_live_owner_holds_shell", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(desktop_shell, "_try_promote_staged_desktop_shell_locked", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        desktop_shell,
        "ensure_frontend_build",
        lambda root: order.append("frontend") or {"skipped": True},
    )
    events = []
    monkeypatch.setattr(
        desktop_shell, "_append_refresh_log", lambda _root, event, **fields: events.append((event, fields))
    )
    session = tmp_path / "dist" / ".desktop-shell-build-test"
    (session / "builder-output" / "win-unpacked").mkdir(parents=True)

    def fake_package_build(*_args, **_kwargs):
        order.append("package")
        return session

    monkeypatch.setattr(desktop_shell, "_run_desktop_shell_package_build", fake_package_build)
    monkeypatch.setattr(desktop_shell, "_assert_assistant_package", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(desktop_shell, "_publish_built_shell_tree", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(desktop_shell, "_pending_build_retirement_for", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(desktop_shell, "_remove_owned_shell_tree", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        desktop_shell,
        "inspect_desktop_shell",
        lambda root: {"stale": False, "reason": "current", "currentElectronTree": tree},
    )

    result = desktop_shell.rebuild_desktop_shell(tmp_path)

    assert result["rebuilt"] is True
    assert order == ["frontend", "package"]
    names = [name for name, _fields in events]
    assert names[0] == "rebuild.started"
    assert names[-1] == "rebuild.finished"
    finished = dict(events)["rebuild.finished"]
    assert finished["promotedFromStaging"] is False
    assert isinstance(finished["elapsedMs"], int) and finished["elapsedMs"] >= 0
    assert isinstance(finished["frontendRefreshMs"], int) and finished["frontendRefreshMs"] >= 0


@pytest.mark.windows
def test_try_promote_staged_desktop_shell_releases_prebuild_lock_on_every_exit(tmp_path, monkeypatch):
    tree = "a" * 40
    lock_path = desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE)
    live = _write_live_win_unpacked(tmp_path)
    # Failure path (staging provenance does not match HEAD).
    _write_staged_shell(tmp_path, tree_hash="b" * 40)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)

    assert desktop_shell._try_promote_staged_desktop_shell(tmp_path) is False
    assert not lock_path.is_file()

    # Success path (matching staging swaps in).
    shutil.rmtree(tmp_path / desktop_shell.STAGING_OUTPUT_DIR_RELATIVE)
    _write_staged_shell(tmp_path, tree_hash=tree)
    assert desktop_shell._try_promote_staged_desktop_shell(tmp_path) is True
    assert (live / "main.js").read_text(encoding="utf-8") == "new"
    assert not lock_path.is_file()
    assert not (tmp_path / desktop_shell.PREVIOUS_WIN_UNPACKED_RELATIVE).exists()


@pytest.mark.windows
def test_rebuild_desktop_shell_promotes_valid_staging_without_npm(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_live_win_unpacked(tmp_path)
    _write_staged_shell(tmp_path, tree_hash=tree)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(
        desktop_shell,
        "inspect_desktop_shell",
        lambda root: {"stale": False, "reason": "current", "currentElectronTree": tree},
    )

    def fail_run(*_args, **_kwargs):
        raise AssertionError("valid staging must be promoted without an npm rebuild")

    monkeypatch.setattr(desktop_shell.subprocess, "run", fail_run)
    result = desktop_shell.rebuild_desktop_shell(tmp_path)
    assert result["rebuilt"] is True
    assert result["promotedFromStaging"] is True
    live = tmp_path / "dist" / "desktop" / "win-unpacked"
    assert (live / "main.js").read_text(encoding="utf-8") == "new"
    assert not (tmp_path / desktop_shell.PREVIOUS_WIN_UNPACKED_RELATIVE).exists()
    assert not (tmp_path / desktop_shell.STAGING_OUTPUT_DIR_RELATIVE).exists()


@pytest.mark.windows
def test_rebuild_desktop_shell_falls_back_to_npm_when_promoted_still_stale(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_live_win_unpacked(tmp_path)
    _write_staged_shell(tmp_path, tree_hash=tree)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    inspections = {"count": 0}

    def fake_inspect(root):
        inspections["count"] += 1
        if inspections["count"] == 1:
            return {"stale": True, "reason": "frontend_release_mismatch", "currentElectronTree": tree}
        return {"stale": False, "reason": "current", "currentElectronTree": tree}

    monkeypatch.setattr(desktop_shell, "inspect_desktop_shell", fake_inspect)
    monkeypatch.setattr(desktop_shell, "ensure_frontend_build", lambda root: {"skipped": True})
    _stub_desktop_shell_package_build(monkeypatch, tmp_path, tree_hash=tree)
    result = desktop_shell.rebuild_desktop_shell(tmp_path)
    assert result["rebuilt"] is True
    assert "promotedFromStaging" not in result
    assert inspections["count"] == 2


@pytest.mark.windows
def test_rebuild_desktop_shell_promote_sharing_violation_falls_back_to_npm(tmp_path, monkeypatch):
    tree = "a" * 40
    live = _write_live_win_unpacked(tmp_path)
    staged = _write_staged_shell(tmp_path, tree_hash=tree)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(
        desktop_shell,
        "inspect_desktop_shell",
        lambda root: {"stale": False, "reason": "current", "currentElectronTree": tree},
    )
    real_rename = os.rename

    def locked_rename(src, dest):
        if Path(src) == staged:
            error = PermissionError(13, "in use", str(src))
            error.winerror = 32
            raise error
        real_rename(src, dest)

    monkeypatch.setattr(desktop_shell, "_rename_dir", locked_rename)
    _stub_desktop_shell_package_build(monkeypatch, tmp_path, tree_hash=tree)
    result = desktop_shell.rebuild_desktop_shell(tmp_path)
    assert result["rebuilt"] is True
    # The staged rename failed without damaging the live tree; the independent
    # package build then replaced it successfully.
    assert (live / "main.js").read_text(encoding="utf-8") == "new"
    assert (staged / "main.js").read_text(encoding="utf-8") == "new"
    assert not (tmp_path / desktop_shell.PREVIOUS_WIN_UNPACKED_RELATIVE).exists()
    # The promotion lock must not outlive the failed promote either.
    assert not desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).is_file()


@pytest.mark.skipif(os.name != "nt", reason="Windows package process enumeration")
def test_live_package_process_ids_only_include_current_package(tmp_path, monkeypatch):
    live = tmp_path / desktop_shell.PACKAGED_EXE_RELATIVE
    previous = tmp_path / desktop_shell.PREVIOUS_WIN_UNPACKED_RELATIVE / live.name
    processes = [
        types.SimpleNamespace(pid=41, info={"exe": str(live).upper()}),
        types.SimpleNamespace(pid=42, info={"exe": str(previous)}),
        types.SimpleNamespace(pid=43, info={"exe": None}),
    ]
    monkeypatch.setitem(sys.modules, "psutil", types.SimpleNamespace(process_iter=lambda _attrs: processes))

    assert desktop_shell._live_package_process_ids(tmp_path) == (41,)


@pytest.mark.windows
def test_staged_shell_waits_for_remaining_package_process_before_promotion(tmp_path, monkeypatch):
    tree = "a" * 40
    live = _write_live_win_unpacked(tmp_path)
    _write_staged_shell(tmp_path, tree_hash=tree)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    snapshots = iter([(41,), ()])
    monkeypatch.setattr(desktop_shell, "_live_package_process_ids", lambda _root: next(snapshots))
    events = []
    monkeypatch.setattr(
        desktop_shell, "_append_refresh_log", lambda _root, event, **fields: events.append((event, fields))
    )

    def check_old_package_before_exit(_seconds):
        assert (live / "main.js").read_text(encoding="utf-8") == "old"

    monkeypatch.setattr(desktop_shell.time, "sleep", check_old_package_before_exit)

    assert desktop_shell._try_promote_staged_desktop_shell(tmp_path) is True
    assert (live / "main.js").read_text(encoding="utf-8") == "new"
    cleared = dict(events)["rebuild.package_processes_cleared"]
    assert cleared["pids"] == (41,)
    assert isinstance(cleared["waitMs"], int) and cleared["waitMs"] >= 0


@pytest.mark.windows
def test_package_process_timeout_keeps_live_and_staged_shells(tmp_path, monkeypatch):
    tree = "a" * 40
    live = _write_live_win_unpacked(tmp_path)
    staged = _write_staged_shell(tmp_path, tree_hash=tree)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(desktop_shell, "_live_package_process_ids", lambda _root: (41,))
    monkeypatch.setattr(desktop_shell, "PACKAGED_SHELL_EXIT_TIMEOUT_SECONDS", 0.0)

    with pytest.raises(TimeoutError, match="desktop package is still in use by processes 41"):
        desktop_shell._try_promote_staged_desktop_shell(tmp_path)

    assert (live / "main.js").read_text(encoding="utf-8") == "old"
    assert (staged / "main.js").read_text(encoding="utf-8") == "new"
    assert not desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).is_file()


@pytest.mark.skipif(os.name != "nt", reason="Windows live directory sharing retry")
def test_staged_shell_retries_transient_live_directory_access_denied(tmp_path, monkeypatch):
    tree = "a" * 40
    live = _write_live_win_unpacked(tmp_path)
    _write_staged_shell(tmp_path, tree_hash=tree)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    events = []
    attempts = []
    monkeypatch.setattr(
        desktop_shell, "_append_refresh_log", lambda _root, event, **fields: events.append((event, fields))
    )
    monkeypatch.setattr(desktop_shell.time, "sleep", lambda _seconds: None)
    real_rename = desktop_shell._rename_dir

    def temporarily_locked(source, target):
        if source == live:
            attempts.append(source)
            if len(attempts) == 1:
                assert (live / "main.js").read_text(encoding="utf-8") == "old"
                error = PermissionError(13, "temporarily locked", str(source))
                error.winerror = 5
                raise error
        real_rename(source, target)

    monkeypatch.setattr(desktop_shell, "_rename_dir", temporarily_locked)

    assert desktop_shell._try_promote_staged_desktop_shell(tmp_path) is True
    assert len(attempts) == 2
    assert [name for name, _fields in events] == [
        "rebuild.retrying_live_package_rename",
        "rebuild.live_package_rename_retry_result",
    ]
    assert events[0][1] == {"winerror": 5}
    result_fields = events[1][1]
    assert result_fields["outcome"] == "renamed"
    assert result_fields["attempts"] == 2
    assert result_fields["winerror"] == 5
    assert isinstance(result_fields["waitMs"], int) and result_fields["waitMs"] >= 0
    assert (live / "main.js").read_text(encoding="utf-8") == "new"
    assert not list(live.parent.glob("pkg-*"))


def _active_side_package(root: Path) -> Path:
    desktop = root / "dist" / "desktop"
    text = (desktop / "active-package.txt").read_bytes().decode("ascii")
    name = text.strip()
    assert text == name
    assert re.fullmatch(r"pkg-[0-9a-f]{8}", name)
    package = desktop / name
    assert package.is_dir()
    return package


@pytest.mark.parametrize("marker", [b"", b"../old", b"pkg-0123ABCd", b"pkg-0123abcd\n", b"pkg-0123abcd-more", b"\xff"])
def test_active_package_rejects_invalid_marker(tmp_path, marker):
    desktop = tmp_path / "dist/desktop"
    desktop.mkdir(parents=True)
    (desktop / "active-package.txt").write_bytes(marker)
    with pytest.raises(ValueError):
        desktop_shell.packaged_desktop_exe(tmp_path)


def test_active_package_marker_failure_restores_staging(tmp_path, monkeypatch):
    old = tmp_path / "dist/desktop/pkg-1234abcd"
    old.mkdir(parents=True)
    (old / "Vibelution.exe").write_bytes(b"old")
    marker = old.parent / "active-package.txt"
    marker.write_bytes(old.name.encode("ascii"))
    tree = "a" * 40
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    staged = tmp_path / desktop_shell.STAGING_WIN_UNPACKED_RELATIVE
    provenance = staged / "resources/app.asar.unpacked/package-provenance.json"
    provenance.parent.mkdir(parents=True)
    provenance.write_text(json.dumps({"electronTreeHash": tree}), encoding="utf-8")
    (staged / "Vibelution.exe").write_bytes(b"new")
    with pytest.raises(RuntimeError, match="missing_package"):
        desktop_shell._publish_versioned_shell_package(tmp_path, staged)
    assert desktop_shell.packaged_desktop_exe(tmp_path).read_bytes() == b"old"
    (staged / "resources/app.asar").write_bytes(b"asar")
    original = os.replace

    def busy(source, target):
        if Path(target) == marker:
            raise PermissionError("selector busy")
        return original(source, target)

    monkeypatch.setattr(os, "replace", busy)
    with pytest.raises(PermissionError, match="selector busy"):
        desktop_shell._publish_versioned_shell_package(tmp_path, staged)
    assert desktop_shell.packaged_desktop_exe(tmp_path).read_bytes() == b"old"
    assert (staged / "Vibelution.exe").read_bytes() == b"new"
    assert set(old.parent.iterdir()) == {old, marker}


def test_packaged_desktop_paths_default_to_win_unpacked_without_active_marker(tmp_path):
    package = tmp_path / "dist" / "desktop" / "win-unpacked"
    assert desktop_shell.packaged_desktop_exe(tmp_path) == package / "Vibelution.exe"
    assert desktop_shell.packaged_asar_path(tmp_path) == package / "resources" / "app.asar"
    assert desktop_shell.packaged_provenance_path(tmp_path) == (
        package / "resources" / "app.asar.unpacked" / "package-provenance.json"
    )
    assert desktop_shell.packaged_frontend_dist(tmp_path) == package / "resources" / "web-dist"


@pytest.mark.windows
def test_rebuild_staged_promotion_bypasses_persistently_locked_live_package(tmp_path, monkeypatch):
    tree = "a" * 40
    _write_packaged_shell(tmp_path, tree_hash=tree, asar_mtime=2_000_000_000)
    live = desktop_shell.packaged_desktop_exe(tmp_path).parent
    staged = tmp_path / desktop_shell.STAGING_WIN_UNPACKED_RELATIVE
    shutil.copytree(live, staged)
    (staged / "Vibelution.exe").write_bytes(b"new-mz")
    (staged / "main.js").write_text("new", encoding="utf-8")
    # Leave the staged copy byte-compatible with the active frontend release so
    # the post-publish inspection can prove the new active package is current.
    (live / "Vibelution.exe").write_bytes(b"old-mz")
    (live / "main.js").write_text("old", encoding="utf-8")
    (live / "resources" / "app.asar").write_bytes(b"old-asar")
    (live / "resources" / "web-dist" / "index.html").write_text("<main>old</main>\n", encoding="utf-8")
    before_live = _shell_tree_snapshot(live)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    _mock_frontend_inspection(monkeypatch, tmp_path)
    monkeypatch.setattr(desktop_shell, "PACKAGED_SHELL_RENAME_RETRY_SECONDS", 0.0)
    monkeypatch.setattr(
        desktop_shell, "ensure_frontend_build", lambda *_args: pytest.fail("a new build cannot unlock the package"),
    )
    real_rename = desktop_shell._rename_dir

    def deny_live_rename(source, target):
        if Path(source) == live:
            error = PermissionError(13, "package directory locked", str(source))
            error.winerror = 5
            raise error
        real_rename(source, target)

    monkeypatch.setattr(desktop_shell, "_rename_dir", deny_live_rename)

    result = desktop_shell.rebuild_desktop_shell(tmp_path)

    assert result["rebuilt"] is True
    assert result["promotedFromStaging"] is True
    assert _shell_tree_snapshot(live) == before_live
    published = _active_side_package(tmp_path)
    assert published != live
    assert desktop_shell.packaged_desktop_exe(tmp_path) == published / "Vibelution.exe"
    assert desktop_shell.packaged_asar_path(tmp_path) == published / "resources" / "app.asar"
    assert desktop_shell.packaged_provenance_path(tmp_path) == (
        published / "resources" / "app.asar.unpacked" / "package-provenance.json"
    )
    assert desktop_shell.packaged_frontend_dist(tmp_path) == published / "resources" / "web-dist"
    assert (published / "Vibelution.exe").read_bytes() == b"new-mz"
    assert (published / "main.js").read_text(encoding="utf-8") == "new"
    assert desktop_shell.packaged_asar_path(tmp_path).read_bytes() == b"asar"
    assert (desktop_shell.packaged_frontend_dist(tmp_path) / "index.html").read_text(
        encoding="utf-8"
    ) == "<main>launcher</main>\n"
    provenance = json.loads(desktop_shell.packaged_provenance_path(tmp_path).read_text(encoding="utf-8"))
    assert provenance["electronTreeHash"] == tree
    assert desktop_shell.inspect_desktop_shell(tmp_path)["stale"] is False


@pytest.mark.windows
def test_direct_package_build_bypasses_persistently_locked_live_package(tmp_path, monkeypatch):
    tree = "a" * 40
    live = _write_live_win_unpacked(tmp_path)
    before_live = _shell_tree_snapshot(live)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(desktop_shell, "PACKAGED_SHELL_RENAME_RETRY_SECONDS", 0.0)

    def fake_build(root, *, mode, deadline):
        assert desktop_shell._desktop_shell_lock_owned_by_current_process(
            Path(root), lock_relative=desktop_shell.PREBUILD_LOCK_RELATIVE,
        )
        return _write_built_shell_release(
            Path(root), tree_hash=tree, name="direct-busy", marker="built",
        )

    monkeypatch.setattr(desktop_shell, "_run_desktop_shell_package_build", fake_build)
    real_rename = desktop_shell._rename_dir

    def deny_live_rename(source, target):
        if Path(source) == live:
            error = PermissionError(13, "package directory locked", str(source))
            error.winerror = 5
            raise error
        real_rename(source, target)

    monkeypatch.setattr(desktop_shell, "_rename_dir", deny_live_rename)

    result = desktop_shell.build_desktop_shell_package(tmp_path, mode="dir")

    published = _active_side_package(tmp_path)
    assert result["built"] is True and result["mode"] == "dir"
    assert Path(result["output"]) == published
    assert published != live
    assert _shell_tree_snapshot(live) == before_live
    assert desktop_shell.packaged_desktop_exe(tmp_path) == published / "Vibelution.exe"
    assert desktop_shell.packaged_asar_path(tmp_path) == published / "resources" / "app.asar"
    assert desktop_shell.packaged_provenance_path(tmp_path) == (
        published / "resources" / "app.asar.unpacked" / "package-provenance.json"
    )
    assert desktop_shell.packaged_frontend_dist(tmp_path) == published / "resources" / "web-dist"
    assert desktop_shell.packaged_asar_path(tmp_path).read_bytes() == b"asar"
    assert (desktop_shell.packaged_frontend_dist(tmp_path) / "index.html").read_text(
        encoding="utf-8"
    ) == "<main>built</main>\n"
    assert json.loads(desktop_shell.packaged_provenance_path(tmp_path).read_text(
        encoding="utf-8"
    ))["electronTreeHash"] == tree


@pytest.mark.windows
@pytest.mark.parametrize("locked_again", [False, True])
def test_bypassed_active_package_can_be_updated_again(tmp_path, monkeypatch, locked_again):
    tree = "a" * 40
    live = _write_live_win_unpacked(tmp_path)
    before_live = _shell_tree_snapshot(live)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    monkeypatch.setattr(desktop_shell, "PACKAGED_SHELL_RENAME_RETRY_SECONDS", 0.0)
    builds = []

    def fake_build(root, *, mode, deadline):
        marker = f"release-{len(builds) + 1}"
        builds.append(marker)
        return _write_built_shell_release(
            Path(root), tree_hash=tree, name=f"repeat-{len(builds)}", marker=marker,
        )

    monkeypatch.setattr(desktop_shell, "_run_desktop_shell_package_build", fake_build)
    real_rename = desktop_shell._rename_dir
    locked = {live}

    def deny_locked_rename(source, target):
        if Path(source) in locked:
            error = PermissionError(13, "package directory locked", str(source))
            error.winerror = 5
            raise error
        real_rename(source, target)

    monkeypatch.setattr(desktop_shell, "_rename_dir", deny_locked_rename)

    first = desktop_shell.build_desktop_shell_package(tmp_path, mode="dir")
    first_package = _active_side_package(tmp_path)
    assert Path(first["output"]) == first_package

    if locked_again:
        locked.add(first_package)
    second = desktop_shell.build_desktop_shell_package(tmp_path, mode="dir")

    published = _active_side_package(tmp_path)
    if locked_again:
        assert published != first_package
        assert (first_package / "main.js").read_text(encoding="utf-8") == "release-1"
    assert builds == ["release-1", "release-2"]
    assert Path(second["output"]) == published
    assert _shell_tree_snapshot(live) == before_live
    assert desktop_shell.packaged_desktop_exe(tmp_path) == published / "Vibelution.exe"
    assert (published / "main.js").read_text(encoding="utf-8") == "release-2"
    assert desktop_shell.packaged_asar_path(tmp_path).read_bytes() == b"asar"
    assert (desktop_shell.packaged_frontend_dist(tmp_path) / "index.html").read_text(
        encoding="utf-8"
    ) == "<main>release-2</main>\n"


@pytest.mark.windows
def test_side_by_side_publish_failure_leaves_old_package_and_active_path_untouched(tmp_path, monkeypatch):
    tree = "a" * 40
    live = _write_live_win_unpacked(tmp_path)
    before_live = _shell_tree_snapshot(live)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    _stub_desktop_shell_package_build(monkeypatch, tmp_path, tree_hash=tree)
    monkeypatch.setattr(desktop_shell, "PACKAGED_SHELL_RENAME_RETRY_SECONDS", 0.0)
    real_rename = desktop_shell._rename_dir

    def deny_live_and_side_publish(source, target):
        source_path, target_path = Path(source), Path(target)
        if source_path == live or target_path.parent == live.parent:
            error = PermissionError(13, "package directory locked", str(source_path))
            error.winerror = 5
            raise error
        real_rename(source, target)

    monkeypatch.setattr(desktop_shell, "_rename_dir", deny_live_and_side_publish)

    with pytest.raises(OSError):
        desktop_shell.build_desktop_shell_package(tmp_path, mode="dir")

    assert _shell_tree_snapshot(live) == before_live
    assert desktop_shell.packaged_desktop_exe(tmp_path) == live / "Vibelution.exe"
    active = live.parent / "active-package.txt"
    assert not active.exists() or active.read_text(encoding="ascii").strip() == "win-unpacked"


@pytest.mark.windows
def test_rebuild_desktop_shell_refuses_to_promote_over_live_owner(tmp_path, monkeypatch):
    """A live owner maps the packaged exe; promoting would fail at the rename."""
    tree = "a" * 40
    live = _write_live_win_unpacked(tmp_path)
    staged = _write_staged_shell(tmp_path, tree_hash=tree)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    _patch_owner_reader(monkeypatch, [_live_owner(999)])
    events: list[str] = []
    monkeypatch.setattr(desktop_shell, "_append_refresh_log", lambda _root, event, **_fields: events.append(event))
    monkeypatch.setattr(
        desktop_shell, "inspect_desktop_shell", lambda _root: pytest.fail("must not inspect after a blocked promote")
    )

    with pytest.raises(desktop_shell.LiveOwnerHoldingLockError) as raised:
        desktop_shell.rebuild_desktop_shell(tmp_path)

    assert raised.value.holder["pid"] == 999
    assert (live / "main.js").read_text(encoding="utf-8") == "old"
    assert (staged / "main.js").read_text(encoding="utf-8") == "new"
    assert desktop_shell.packaged_desktop_exe(tmp_path) == live / "Vibelution.exe"
    assert not list(live.parent.glob("pkg-*"))
    assert "rebuild.blocked_live_owner" in events
    assert "rebuild.failed" not in events
    assert desktop_shell.recent_desktop_shell_refresh_failure(tmp_path) is None
    assert not desktop_shell._refresh_lock_path(tmp_path, desktop_shell.PREBUILD_LOCK_RELATIVE).is_file()


@pytest.mark.windows
def test_rebuild_desktop_shell_refuses_publish_when_owner_appears_during_build(tmp_path, monkeypatch):
    tree = "a" * 40
    live = _write_live_win_unpacked(tmp_path)
    # Staged provenance does not match HEAD, so the slow package build runs.
    _write_staged_shell(tmp_path, tree_hash="b" * 40)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    # Free before the promote, live only when the built tree is ready to publish.
    _patch_owner_reader(monkeypatch, [None, _live_owner(999)])
    _stub_desktop_shell_package_build(monkeypatch, tmp_path, tree_hash=tree)
    events: list[str] = []
    monkeypatch.setattr(desktop_shell, "_append_refresh_log", lambda _root, event, **_fields: events.append(event))

    with pytest.raises(desktop_shell.LiveOwnerHoldingLockError):
        desktop_shell.rebuild_desktop_shell(tmp_path)

    assert (live / "main.js").read_text(encoding="utf-8") == "old"
    assert desktop_shell.packaged_desktop_exe(tmp_path) == live / "Vibelution.exe"
    assert not list(live.parent.glob("pkg-*"))
    assert "rebuild.blocked_live_owner" in events
    assert "rebuild.failed" not in events
    assert not (tmp_path / desktop_shell.PREVIOUS_WIN_UNPACKED_RELATIVE).exists()
    assert desktop_shell.recent_desktop_shell_refresh_failure(tmp_path) is None


# ---------------------------------------------------------------------------
# Launch confirmation protocol: post-launch owner confirmation window,
# pre-launch lock-empty gate and launchPid/ownerPid pid semantics.
# ---------------------------------------------------------------------------


class _FakeShellProcess:
    """A spawned shell that stays alive for ``alive_polls`` polls, then exits."""

    def __init__(self, pid: int, *, alive_polls: int | None = 0, exit_code: int = 0) -> None:
        self.pid = int(pid)
        self.returncode: int | None = None
        self.exit_code = int(exit_code)
        self._alive_polls = alive_polls
        self.polls = 0

    def poll(self) -> int | None:
        self.polls += 1
        if self._alive_polls is None or self.polls <= self._alive_polls:
            return None
        self.returncode = self.exit_code
        return self.returncode


def _fast_confirmation_window(monkeypatch) -> None:
    monkeypatch.setattr(desktop_shell, "LAUNCH_CONFIRMATION_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(desktop_shell, "LAUNCH_CONFIRMATION_POLL_SECONDS", 0.01)
    monkeypatch.setattr(
        desktop_shell,
        "_capture_launch_identity",
        lambda pid: {"pid": int(pid), "createTime": 1000.0, "executable": "shell.exe"},
    )


def _patch_owner_reader(monkeypatch, records: list, *, status: str = "match") -> list:
    """Owner reads consume ``records`` in order, repeating the last entry.

    ``records`` entries may be ``None`` (no record) or an owner dict; ``status``
    is what ``_identity_status`` answers for every read.
    """

    from core.launcher import desktop_shell_owner

    reads: list[int] = []

    def read(_root):
        index = min(len(reads), len(records) - 1)
        reads.append(index)
        return records[index]

    monkeypatch.setattr(desktop_shell_owner, "read_desktop_shell_owner", read)
    monkeypatch.setattr(desktop_shell_owner, "_identity_status", lambda record: status)
    return reads


def _live_owner(pid: int = 999) -> dict:
    return {"owner": "electron", "pid": int(pid), "createTime": 500.0, "executable": "C:/old/Vibelution.exe"}


def test_launch_confirmation_confirms_child_holding_owner_file(tmp_path, monkeypatch):
    _fast_confirmation_window(monkeypatch)
    _patch_owner_reader(monkeypatch, [{"owner": "electron", "pid": 4242, "createTime": 1000.0, "executable": "shell.exe"}])
    process = _FakeShellProcess(4242, alive_polls=1)

    confirmation = desktop_shell._confirm_desktop_shell_launch(process, shell_root=tmp_path)

    assert confirmation["state"] == "confirmed"
    assert confirmation["launched"] is True
    assert confirmation["degraded"] is False
    assert confirmation["ownerPid"] == 4242
    assert confirmation["evidence"] == "owner_file"


def test_launch_confirmation_confirms_child_via_desktop_debug_when_owner_file_lags(tmp_path, monkeypatch):
    _fast_confirmation_window(monkeypatch)
    _patch_owner_reader(monkeypatch, [None])
    record_path = desktop_shell._desktop_debug_record_path(tmp_path)
    record_path.parent.mkdir(parents=True)
    record_path.write_text(json.dumps({"pid": 4242, "createTime": 1000.0, "executable": "shell.exe"}), encoding="utf-8")
    process = _FakeShellProcess(4242, alive_polls=1)

    confirmation = desktop_shell._confirm_desktop_shell_launch(process, shell_root=tmp_path)

    assert confirmation["state"] == "confirmed"
    assert confirmation["evidence"] == "desktop_debug"
    assert confirmation["ownerPid"] == 4242


def test_launch_confirmation_confirmed_owner_file_takes_priority(tmp_path, monkeypatch):
    _fast_confirmation_window(monkeypatch)
    _patch_owner_reader(monkeypatch, [{"owner": "electron", "pid": 4242}])
    record_path = desktop_shell._desktop_debug_record_path(tmp_path)
    record_path.parent.mkdir(parents=True)
    record_path.write_text(json.dumps({"pid": 4242, "createTime": 7.0}), encoding="utf-8")
    process = _FakeShellProcess(4242)

    confirmation = desktop_shell._confirm_desktop_shell_launch(process, shell_root=tmp_path)

    assert confirmation["evidence"] == "owner_file"


def test_launch_confirmation_reports_bow_out_to_live_owner(tmp_path, monkeypatch):
    _fast_confirmation_window(monkeypatch)
    _patch_owner_reader(monkeypatch, [_live_owner(999)])
    process = _FakeShellProcess(4242, exit_code=0)

    confirmation = desktop_shell._confirm_desktop_shell_launch(process, shell_root=tmp_path)

    assert confirmation["state"] == "bowed_out"
    assert confirmation["launched"] is False
    assert confirmation["errorCode"] == "BOWED_OUT_TO_LIVE_OWNER"
    assert confirmation["ownerPid"] == 999
    assert confirmation["exitCode"] == 0
    assert confirmation["owner"]["pid"] == 999
    assert confirmation["owner"]["executable"] == "C:/old/Vibelution.exe"


def test_launch_confirmation_reports_crash_when_no_live_owner(tmp_path, monkeypatch):
    _fast_confirmation_window(monkeypatch)
    _patch_owner_reader(monkeypatch, [None])
    process = _FakeShellProcess(4242, exit_code=3)

    confirmation = desktop_shell._confirm_desktop_shell_launch(process, shell_root=tmp_path)

    assert confirmation["state"] == "crashed"
    assert confirmation["launched"] is False
    assert confirmation["errorCode"] == "LAUNCH_CRASHED"
    assert confirmation["exitCode"] == 3
    assert confirmation["ownerPid"] == 0


def test_launch_confirmation_ignores_dead_owner_record(tmp_path, monkeypatch):
    """A dead-record lock holder must not turn a crash into a bow-out."""
    _fast_confirmation_window(monkeypatch)
    _patch_owner_reader(monkeypatch, [_live_owner(999)], status="dead")
    process = _FakeShellProcess(4242, exit_code=1)

    confirmation = desktop_shell._confirm_desktop_shell_launch(process, shell_root=tmp_path)

    assert confirmation["state"] == "crashed"
    assert confirmation["errorCode"] == "LAUNCH_CRASHED"


def test_launch_confirmation_ignores_recycled_owner_record(tmp_path, monkeypatch):
    """A mismatched (recycled-pid) owner record is residue, not a live holder."""
    _fast_confirmation_window(monkeypatch)
    _patch_owner_reader(monkeypatch, [_live_owner(999)], status="mismatch")
    process = _FakeShellProcess(4242, exit_code=2)

    confirmation = desktop_shell._confirm_desktop_shell_launch(process, shell_root=tmp_path)

    assert confirmation["state"] == "crashed"
    assert confirmation["errorCode"] == "LAUNCH_CRASHED"


def test_launch_confirmation_degrades_to_weak_alive_without_owner_record(tmp_path, monkeypatch):
    """No owner record anywhere: child alive at the deadline is a weak success."""
    _fast_confirmation_window(monkeypatch)
    _patch_owner_reader(monkeypatch, [None])
    process = _FakeShellProcess(4242, alive_polls=None)

    confirmation = desktop_shell._confirm_desktop_shell_launch(process, shell_root=tmp_path)

    assert confirmation["state"] == "weak_alive"
    assert confirmation["launched"] is True
    assert confirmation["degraded"] is True
    assert confirmation["ownerPid"] == 0


def test_launch_confirmation_alive_child_with_foreign_live_owner_is_unconfirmed(tmp_path, monkeypatch):
    _fast_confirmation_window(monkeypatch)
    _patch_owner_reader(monkeypatch, [_live_owner(999)])
    process = _FakeShellProcess(4242, alive_polls=None)

    confirmation = desktop_shell._confirm_desktop_shell_launch(process, shell_root=tmp_path)

    assert confirmation["state"] == "alive_unconfirmed"
    assert confirmation["launched"] is True
    assert confirmation["degraded"] is True
    assert confirmation["ownerPid"] == 999


def test_launch_confirmation_treats_unknown_identity_owner_as_live(tmp_path, monkeypatch):
    """An identity-less owner record with a live pid still holds the lock."""
    from core.launcher import desktop_shell_owner

    _fast_confirmation_window(monkeypatch)
    _patch_owner_reader(monkeypatch, [{"owner": "electron", "pid": 999}], status="unknown")
    monkeypatch.setattr(desktop_shell_owner, "is_pid_alive", lambda pid: pid == 999)
    process = _FakeShellProcess(4242, exit_code=0)

    confirmation = desktop_shell._confirm_desktop_shell_launch(process, shell_root=tmp_path)

    assert confirmation["state"] == "bowed_out"
    assert confirmation["owner"]["identityStatus"] == "unknown"


def test_launch_packaged_desktop_shell_reports_bow_out_with_owner_identity(tmp_path, monkeypatch):
    exe = desktop_shell.packaged_desktop_exe(tmp_path)
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"mz")
    _fast_confirmation_window(monkeypatch)
    _patch_owner_reader(monkeypatch, [_live_owner(999)])
    monkeypatch.setattr(
        desktop_shell, "_spawn_visible_electron",
        lambda args, **kwargs: _FakeShellProcess(4242),
    )

    result = desktop_shell.launch_packaged_desktop_shell(project_root=tmp_path, then_lifecycle="start")

    assert result["launched"] is False
    assert result["errorCode"] == "BOWED_OUT_TO_LIVE_OWNER"
    assert result["launchPid"] == 4242
    assert result["pid"] == 4242  # legacy alias of launchPid
    assert result["ownerPid"] == 999
    assert result["forwarded"] is True  # the owner was already live: a forward, not a lost primary
    assert result["exitCode"] == 0
    assert result["confirmation"]["state"] == "bowed_out"


def test_launch_desktop_shell_refuses_when_primary_expected_and_owner_live(tmp_path, monkeypatch):
    spec = {"schemaVersion": 1, "kind": "packaged", "args": ["Vibelution.exe", "--workspace", str(tmp_path)],
            "cwd": str(tmp_path), "reason": "current"}
    monkeypatch.setattr(desktop_shell, "resolve_desktop_shell_launch", lambda *_args, **_kwargs: dict(spec))
    _patch_owner_reader(monkeypatch, [_live_owner(999)])

    def fail_spawn(args, **kwargs):
        raise AssertionError("must not spawn into a verified live owner lock")

    monkeypatch.setattr(desktop_shell, "_spawn_visible_electron", fail_spawn)

    result = desktop_shell.launch_desktop_shell(project_root=tmp_path, then_lifecycle="restart", expect_primary=True)

    assert result["launched"] is False
    assert result["errorCode"] == "LIVE_OWNER_HOLDING_LOCK"
    assert result["launchPid"] == 0
    assert result["ownerPid"] == 999
    assert result["owner"]["pid"] == 999
    assert result["confirmation"]["state"] == "refused"


def test_launch_packaged_desktop_shell_refuses_when_primary_expected_and_owner_live(tmp_path, monkeypatch):
    exe = desktop_shell.packaged_desktop_exe(tmp_path)
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"mz")
    _patch_owner_reader(monkeypatch, [_live_owner(999)])
    monkeypatch.setattr(
        desktop_shell, "_spawn_visible_electron",
        lambda args, **kwargs: (_ for _ in ()).throw(AssertionError("must not spawn into a live owner lock")),
    )

    result = desktop_shell.launch_packaged_desktop_shell(project_root=tmp_path, expect_primary=True)

    assert result["launched"] is False
    assert result["errorCode"] == "LIVE_OWNER_HOLDING_LOCK"
    assert result["ownerPid"] == 999


def test_launch_desktop_shell_forwards_to_live_owner_without_primary_expectation(tmp_path, monkeypatch):
    """The bridge forwards lifecycle commands through a bow-out; it must stay possible."""
    spec = {"schemaVersion": 1, "kind": "unpackaged", "args": ["electron.exe", "main.js", "--workspace", str(tmp_path)],
            "cwd": str(tmp_path), "reason": "forward_to_live_shell"}
    monkeypatch.setattr(desktop_shell, "resolve_desktop_shell_launch", lambda *_args, **_kwargs: dict(spec))
    _fast_confirmation_window(monkeypatch)
    _patch_owner_reader(monkeypatch, [_live_owner(999)])
    monkeypatch.setattr(desktop_shell, "_spawn_visible_electron", lambda args, **kwargs: _FakeShellProcess(4242))

    result = desktop_shell.launch_desktop_shell(project_root=tmp_path, then_lifecycle="start")

    assert result["launched"] is False
    assert result["errorCode"] == "BOWED_OUT_TO_LIVE_OWNER"
    assert result["forwarded"] is True
    assert result["reason"] == "forward_to_live_shell"


def test_launch_desktop_shell_confirms_new_primary_and_splits_pids(tmp_path, monkeypatch):
    spec = {"schemaVersion": 1, "kind": "packaged", "args": ["Vibelution.exe", "--workspace", str(tmp_path)],
            "cwd": str(tmp_path), "reason": "current"}
    monkeypatch.setattr(desktop_shell, "resolve_desktop_shell_launch", lambda *_args, **_kwargs: dict(spec))
    _fast_confirmation_window(monkeypatch)
    # Pre-spawn the lock is free; the child claims it during the window.
    _patch_owner_reader(monkeypatch, [None, {"owner": "electron", "pid": 4242, "createTime": 1000.0}])
    monkeypatch.setattr(desktop_shell, "_spawn_visible_electron", lambda args, **kwargs: _FakeShellProcess(4242, alive_polls=1))

    result = desktop_shell.launch_desktop_shell(project_root=tmp_path, then_lifecycle="start", expect_primary=True)

    assert result["launched"] is True
    assert result["launchPid"] == 4242
    assert result["ownerPid"] == 4242
    assert result["pid"] == 4242
    assert result["confirmation"]["state"] == "confirmed"
    assert result["confirmation"]["evidence"] == "owner_file"


def test_refresh_blocks_after_pid_wait_when_live_owner_holds_lock(tmp_path, monkeypatch):
    """Path 1: helper waited for a pid, but another live owner still holds the lock."""
    calls: list[str] = []

    def fail_rebuild(**_kwargs):
        raise AssertionError("must not rebuild when a live owner holds the lock")

    def fail_launch(**_kwargs):
        raise AssertionError("must not launch when a live owner holds the lock")

    def fake_wait(pid, **_kwargs):
        calls.append(f"wait:{pid}")

    monkeypatch.setattr(desktop_shell, "_wait_for_pid_exit", fake_wait)
    _patch_owner_reader(monkeypatch, [_live_owner(999)])
    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", fail_rebuild)
    monkeypatch.setattr(desktop_shell, "launch_packaged_desktop_shell", fail_launch)
    monkeypatch.setattr(desktop_shell, "_append_refresh_log", lambda *_a, **_k: None)

    result = desktop_shell.run_desktop_shell_refresh(wait_pid=123, project_root=tmp_path)

    assert calls == ["wait:123"]
    assert result["refreshed"] is False
    assert result["reason"] == "live_owner_holding_lock"
    assert result["errorCode"] == "LIVE_OWNER_HOLDING_LOCK"
    assert result["ownerPid"] == 999
    assert result["owner"]["executable"] == "C:/old/Vibelution.exe"
    assert result["launchPid"] == 0
    marker = desktop_shell.recent_desktop_shell_refresh_failure(tmp_path)
    assert marker is not None and marker["reason"] == "live_owner_holding_lock"


def test_refresh_blocks_with_wait_pid_zero_when_live_owner_holds_lock(tmp_path, monkeypatch):
    """Path 2: --wait-pid 0 never waits, so the lock gate is the only defense."""

    def fail_wait(*_args, **_kwargs):
        raise AssertionError("wait_pid=0 must not wait")

    def fail_launch(**_kwargs):
        raise AssertionError("must not launch when a live owner holds the lock")

    monkeypatch.setattr(desktop_shell, "_wait_for_pid_exit", fail_wait)
    _patch_owner_reader(monkeypatch, [_live_owner(999)])
    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", lambda **_k: pytest.fail("must not rebuild"))
    monkeypatch.setattr(desktop_shell, "launch_packaged_desktop_shell", fail_launch)
    monkeypatch.setattr(desktop_shell, "_append_refresh_log", lambda *_a, **_k: None)

    result = desktop_shell.run_desktop_shell_refresh(wait_pid=0, project_root=tmp_path)

    assert result["refreshed"] is False
    assert result["errorCode"] == "LIVE_OWNER_HOLDING_LOCK"


def test_refresh_rebuild_fallback_refuses_launch_when_owner_appeared(tmp_path, monkeypatch):
    """Path 3: the owner came up during the build; the recovery launch must refuse."""
    exe = desktop_shell.packaged_desktop_exe(tmp_path)
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"mz")
    _fast_confirmation_window(monkeypatch)
    _patch_owner_reader(monkeypatch, [None, _live_owner(999)])
    spawned: list = []
    monkeypatch.setattr(desktop_shell, "_spawn_visible_electron",
                        lambda args, **kwargs: spawned.append(args) or _FakeShellProcess(4242))

    def fail_rebuild(**_kwargs):
        raise RuntimeError("desktop shell is still stale after rebuild: frontend_source_mismatch")

    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", fail_rebuild)
    monkeypatch.setattr(desktop_shell, "_append_refresh_log", lambda *_a, **_k: None)

    result = desktop_shell.run_desktop_shell_refresh(wait_pid=0, project_root=tmp_path)

    assert spawned == []
    assert result["refreshed"] is False
    assert result["reason"] == "rebuild_failed"
    assert result["fallbackLaunch"]["launched"] is False
    assert result["fallbackLaunch"]["errorCode"] == "LIVE_OWNER_HOLDING_LOCK"
    assert result["launchPid"] == 0
    assert result["ownerPid"] == 999


@pytest.mark.windows
def test_refresh_reports_live_owner_block_when_owner_appears_during_rebuild(tmp_path, monkeypatch):
    """Path 3b: a primary that appears during the build is a block, not a failure.

    Incident shape: the helper saw a free lock, built, and then hit WinError 5
    renaming the live ``win-unpacked`` while the new shell mapped its exe. It
    recorded ``rebuild_failed`` and tried a fallback launch that could only bow
    out, poisoning the refresh cooldown.
    """
    tree = "a" * 40
    _write_live_win_unpacked(tmp_path)
    _write_staged_shell(tmp_path, tree_hash="b" * 40)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: tree)
    # Free at the pre-launch gate and promote, live when the built tree publishes.
    _patch_owner_reader(monkeypatch, [None, None, _live_owner(999)])
    _stub_desktop_shell_package_build(monkeypatch, tmp_path, tree_hash=tree)
    monkeypatch.setattr(
        desktop_shell, "launch_packaged_desktop_shell", lambda **_k: pytest.fail("must not launch a fallback")
    )
    monkeypatch.setattr(desktop_shell, "_append_refresh_log", lambda *_a, **_k: None)

    result = desktop_shell.run_desktop_shell_refresh(wait_pid=0, project_root=tmp_path)

    assert result["refreshed"] is False
    assert result["reason"] == "live_owner_holding_lock"
    assert result["errorCode"] == "LIVE_OWNER_HOLDING_LOCK"
    assert result["ownerPid"] == 999
    assert result["launchPid"] == 0
    assert "fallbackLaunch" not in result
    marker = desktop_shell.recent_desktop_shell_refresh_failure(tmp_path)
    assert marker is not None and marker["reason"] == "live_owner_holding_lock"


@pytest.mark.skipif(os.name != "nt", reason="Windows shared package fallback")
def test_refresh_locked_package_opens_current_checkout_instead_of_retrying_old_shell(tmp_path, monkeypatch):
    _write_live_win_unpacked(tmp_path)
    _patch_owner_reader(monkeypatch, [None])
    monkeypatch.setattr(desktop_shell, "_pin_prepared_frontend_release", lambda _root: None)
    launches = []

    def fail_rebuild(**_kwargs):
        raise desktop_shell.LivePackageRenameBusy("package directory locked")

    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", fail_rebuild)
    monkeypatch.setattr(
        desktop_shell, "launch_desktop_shell",
        lambda **kwargs: launches.append(kwargs) or {"launched": True, "ownerPid": 31, "kind": "unpackaged"},
    )
    monkeypatch.setattr(
        desktop_shell, "launch_packaged_desktop_shell", lambda **_kwargs: pytest.fail("old shell would retry the lock"),
    )

    result = desktop_shell.run_desktop_shell_refresh(
        wait_pid=0, project_root=tmp_path, then_lifecycle="rebuild-and-start",
    )

    assert not result["refreshed"]
    assert result["reason"] == "rebuild_failed"
    assert result["fallbackLaunch"]["ownerPid"] == 31
    assert launches == [{
        "project_root": tmp_path, "then_lifecycle": "open", "open_workbench": True,
        "prefer": "unpackaged", "expect_primary": True,
    }]


def test_refresh_unpackaged_direct_launch_refuses_when_owner_appeared(tmp_path, monkeypatch):
    """Path 4: the unpackaged direct relaunch must demand a primary shell."""
    _fast_confirmation_window(monkeypatch)
    _patch_owner_reader(monkeypatch, [None, _live_owner(999)])
    spec = {"schemaVersion": 1, "kind": "unpackaged", "args": ["electron.exe", "main.js", "--workspace", str(tmp_path)],
            "cwd": str(tmp_path), "reason": "current"}
    monkeypatch.setattr(desktop_shell, "resolve_desktop_shell_launch", lambda *_a, **_k: dict(spec))
    monkeypatch.setattr(desktop_shell, "ensure_unpackaged_electron", lambda root: {"rebuilt": False})
    spawned: list = []
    monkeypatch.setattr(desktop_shell, "_spawn_visible_electron",
                        lambda args, **kwargs: spawned.append(args) or _FakeShellProcess(4242))
    monkeypatch.setattr(desktop_shell, "_append_refresh_log", lambda *_a, **_k: None)

    result = desktop_shell.run_desktop_shell_refresh(wait_pid=0, project_root=tmp_path, shell_kind="unpackaged")

    assert spawned == []
    assert result["refreshed"] is False
    assert result["reason"] == "launch_not_confirmed"
    assert result["errorCode"] == "LIVE_OWNER_HOLDING_LOCK"
    assert result["launch"]["errorCode"] == "LIVE_OWNER_HOLDING_LOCK"
    marker = desktop_shell.recent_desktop_shell_refresh_failure(tmp_path)
    assert marker is not None and marker["reason"] == "launch_not_confirmed"


def test_refresh_gate_ignores_dead_owner_record(tmp_path, monkeypatch):
    """A dead owner record must not block the refresh: the lock is genuinely free."""
    launches: list[dict] = []

    def fake_launch(**kwargs):
        launches.append(kwargs)
        return {"launched": True, "pid": 31}

    _patch_owner_reader(monkeypatch, [_live_owner(999)], status="dead")
    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", lambda **_k: {"rebuilt": True})
    monkeypatch.setattr(desktop_shell, "launch_packaged_desktop_shell", fake_launch)

    result = desktop_shell.run_desktop_shell_refresh(wait_pid=0, project_root=tmp_path)

    assert result["refreshed"] is True
    assert launches == [{"project_root": tmp_path, "then_lifecycle": "", "open_workbench": True, "expect_primary": True}]


def test_refresh_reports_unconfirmed_launch_and_records_cooldown(tmp_path, monkeypatch):
    """A bowed-out launch must fail the refresh and arm the idle-loop breaker."""

    def fake_launch(**_kwargs):
        return {
            "launched": False,
            "launchPid": 5,
            "pid": 5,
            "ownerPid": 999,
            "errorCode": "BOWED_OUT_TO_LIVE_OWNER",
            "exitCode": 0,
            "confirmation": {"state": "bowed_out"},
        }

    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", lambda **_k: {"rebuilt": True})
    monkeypatch.setattr(desktop_shell, "launch_packaged_desktop_shell", fake_launch)
    monkeypatch.setattr(desktop_shell, "_append_refresh_log", lambda *_a, **_k: None)

    result = desktop_shell.run_desktop_shell_refresh(wait_pid=0, project_root=tmp_path)

    assert result["refreshed"] is False
    assert result["reason"] == "launch_not_confirmed"
    assert result["errorCode"] == "BOWED_OUT_TO_LIVE_OWNER"
    assert result["launchPid"] == 5
    assert result["ownerPid"] == 999
    marker = desktop_shell.recent_desktop_shell_refresh_failure(tmp_path)
    assert marker is not None and marker["reason"] == "launch_not_confirmed"


def test_refresh_result_carries_launch_and_owner_pids_not_bare_shell_pid(tmp_path, monkeypatch):
    """The refresh return body splits launchPid/ownerPid and adds no bare pid."""

    def fake_launch(**_kwargs):
        return {
            "launched": True,
            "launchPid": 7,
            "pid": 7,
            "ownerPid": 7,
            "confirmation": {"state": "confirmed", "evidence": "owner_file"},
        }

    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", lambda **_k: {"rebuilt": True})
    monkeypatch.setattr(desktop_shell, "launch_packaged_desktop_shell", fake_launch)

    result = desktop_shell.run_desktop_shell_refresh(wait_pid=0, project_root=tmp_path)

    assert result["refreshed"] is True
    assert result["launchPid"] == 7
    assert result["ownerPid"] == 7
    assert "pid" not in result
    assert result["launch"]["confirmation"]["state"] == "confirmed"


def test_refresh_legacy_launch_result_still_counts_as_refreshed(tmp_path, monkeypatch):
    """Results without confirmation fields (older callers) keep spawned-means-launched."""

    monkeypatch.setattr(desktop_shell, "rebuild_desktop_shell", lambda **_k: {"rebuilt": True})
    monkeypatch.setattr(desktop_shell, "launch_packaged_desktop_shell", lambda **_k: {"pid": 55})

    result = desktop_shell.run_desktop_shell_refresh(wait_pid=0, project_root=tmp_path)

    assert result["refreshed"] is True
    assert result["launchPid"] == 55
    assert result["ownerPid"] == 0


def test_pid_alive_with_identity_rejects_recycled_pid(monkeypatch):
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: True)

    def create_time(pid):
        return {111: 1000.0, 222: 9000.0}.get(pid)

    monkeypatch.setattr(desktop_shell, "_process_create_time", create_time)

    assert desktop_shell._pid_alive_with_identity(111, 1000.0) is True
    assert desktop_shell._pid_alive_with_identity(111, 1000.5) is True  # within tolerance
    # The pid now names a process created at 9000: not the one we wait for.
    assert desktop_shell._pid_alive_with_identity(111, 900.0) is False
    # Unknown create time falls back to bare existence.
    assert desktop_shell._pid_alive_with_identity(222, None) is True
    assert desktop_shell._pid_alive_with_identity(222, 0) is True


def test_wait_for_pid_exit_treats_recycled_pid_as_exited(monkeypatch):
    """pid alive but create time moved: the original process is gone, stop waiting."""
    reads: list[float | None] = [1000.0, 5000.0, 5000.0]
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(desktop_shell, "_process_create_time", lambda pid: reads.pop(0) if reads else 5000.0)
    monkeypatch.setattr(desktop_shell, "time", types.SimpleNamespace(monotonic=time.monotonic, sleep=lambda _seconds: None))

    desktop_shell._wait_for_pid_exit(4242, timeout_seconds=30.0)  # must not raise


def test_wait_for_pid_exit_times_out_for_live_same_identity(monkeypatch):
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(desktop_shell, "_process_create_time", lambda pid: 1000.0)
    now = {"value": 0.0}

    def advancing_monotonic():
        now["value"] += 0.5
        return now["value"]

    monkeypatch.setattr(desktop_shell, "time", types.SimpleNamespace(monotonic=advancing_monotonic, sleep=lambda _seconds: None))

    with pytest.raises(TimeoutError):
        desktop_shell._wait_for_pid_exit(4242, timeout_seconds=1.0)


def test_expected_create_time_prefers_owner_record_for_wait_pid(tmp_path, monkeypatch):
    from core.launcher import desktop_shell_owner

    monkeypatch.setattr(desktop_shell, "_process_create_time", lambda pid: 4321.0)
    monkeypatch.setattr(desktop_shell_owner, "read_desktop_shell_owner", lambda _root: _live_owner(123))
    assert desktop_shell._expected_create_time_for_pid(tmp_path, 123) == 500.0
    # A different pid falls through to the process probe.
    monkeypatch.setattr(desktop_shell_owner, "read_desktop_shell_owner", lambda _root: _live_owner(999))
    assert desktop_shell._expected_create_time_for_pid(tmp_path, 123) == 4321.0


def test_launched_process_alive_uses_owned_handle_over_pid_probes(monkeypatch):
    """A poll-capable child answers liveness from its handle, never from pid probes."""
    monkeypatch.setattr(desktop_shell, "_pid_alive", lambda pid: pytest.fail("handle liveness must not probe pids"))

    assert desktop_shell._launched_process_alive(_FakeShellProcess(4242, alive_polls=None), {}) is True
    assert desktop_shell._launched_process_alive(_FakeShellProcess(4242), {}) is False


def test_gc_desktop_shell_build_dirs_removes_only_expired_sessions(tmp_path):
    dist = tmp_path / "dist"
    expired = dist / ".desktop-shell-build-expired"
    fresh = dist / ".desktop-shell-build-fresh"
    live = dist / "desktop"
    for path in (expired, fresh, live):
        path.mkdir(parents=True)
        (path / "payload.dat").write_bytes(b"owned")
    now = time.time()
    stale = now - desktop_shell.DESKTOP_SHELL_BUILD_DIR_RETENTION_SECONDS - 60
    os.utime(expired, (stale, stale))

    result = desktop_shell.gc_desktop_shell_build_dirs(tmp_path, now=now)

    assert not expired.exists()
    assert fresh.is_dir()
    assert live.is_dir()
    assert expired.name in result["removed"]
    assert fresh.name in result["skipped"]


def test_gc_desktop_shell_build_dirs_keeps_pending_retirement(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    pending = dist / ".desktop-shell-build-pending"
    pending.mkdir(parents=True)
    now = time.time()
    stale = now - desktop_shell.DESKTOP_SHELL_BUILD_DIR_RETENTION_SECONDS - 60
    os.utime(pending, (stale, stale))
    monkeypatch.setattr(
        desktop_shell,
        "_pending_build_retirement_for",
        lambda _root, cleanup_path=None: cleanup_path is not None and Path(cleanup_path).name == pending.name,
    )

    result = desktop_shell.gc_desktop_shell_build_dirs(tmp_path, now=now)

    assert pending.is_dir()
    assert pending.name in result["skipped"]


def _prepare_minimal_assistant_source(root: Path) -> None:
    for name in assistant_builder._REQUIRED_SOURCE:
        _write(root, name, b"")
    for directory in ("core", "config", "tools", "schemas", "assets"):
        (root / directory).mkdir(exist_ok=True)
    _write(root, "requirements.txt", "fixture-runtime>=1\n# 开发/测试依赖\n".encode())
    _write(root, "core/module.py", b"value = 1\n")


def _write_fake_assistant_package(root: Path, package: Path) -> dict:
    import hashlib

    source_sha = assistant_builder.source_content_sha256(root, full=True)
    manifest = {
        "sourceContentSha256": source_sha,
        "runtimeContentSha256": "b" * 64,
        "requirementsSha256": "c" * 64,
        "contractsSha256": "d" * 64,
        "pythonVersion": "3.12.10",
    }
    content = json.dumps(manifest, sort_keys=True).encode("utf-8")
    manifest_path = package / "resources/launcher-assistant/manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_bytes(content)
    evidence = {
        **manifest,
        "manifestSha256": hashlib.sha256(content).hexdigest(),
        "contentSha256": "e" * 64,
    }
    provenance = package / "resources/app.asar.unpacked/package-provenance.json"
    provenance.parent.mkdir(parents=True, exist_ok=True)
    provenance.write_text(json.dumps({"assistant": evidence}), encoding="utf-8")
    return evidence


def test_full_assistant_verification_hashes_source_twice_and_rejects_same_size_mtime_edit(
    tmp_path, monkeypatch
):
    root = tmp_path / "project"
    package = tmp_path / "package"
    _prepare_minimal_assistant_source(root)
    _write_fake_assistant_package(root, package)
    original = assistant_builder.source_content_sha256
    calls = []

    def recording_sha256(project_root, *, full=False, cache=None):
        calls.append(bool(full))
        return original(project_root, full=full, cache=cache)

    monkeypatch.setattr(assistant_builder, "source_content_sha256", recording_sha256)
    verified = []
    monkeypatch.setattr(
        assistant_builder,
        "verify_launcher_assistant_payload",
        lambda *_args, **_kwargs: verified.append("verify"),
    )

    assert desktop_shell._assistant_package_block_reason(root, package, full=True) == ""
    assert calls == [True, True]
    assert verified == ["verify"]

    calls.clear()
    source = root / "core" / "module.py"
    stat_before = source.stat()

    def verify_then_tamper(*_args, **_kwargs):
        source.write_bytes(b"value = 2\n")
        os.utime(source, ns=(stat_before.st_atime_ns, stat_before.st_mtime_ns))
        return {}

    monkeypatch.setattr(assistant_builder, "verify_launcher_assistant_payload", verify_then_tamper)
    assert desktop_shell._assistant_package_block_reason(root, package, full=True) == "assistant_source_mismatch"
    assert calls == [True, True]


def test_non_full_assistant_check_uses_cached_source_digest(tmp_path, monkeypatch):
    from core.infrastructure.source_digest_cache import source_digest_cache_path

    root = tmp_path / "project"
    package = tmp_path / "package"
    _prepare_minimal_assistant_source(root)
    _write_fake_assistant_package(root, package)
    original = assistant_builder.source_content_sha256
    calls = []

    def recording_sha256(project_root, *, full=False, cache=None):
        calls.append(bool(full))
        return original(project_root, full=full, cache=cache)

    monkeypatch.setattr(assistant_builder, "source_content_sha256", recording_sha256)

    assert desktop_shell._assistant_package_block_reason(root, package, full=False) == ""
    assert calls == [False]
    assert source_digest_cache_path(root).is_file()


@pytest.mark.windows
def test_full_assistant_verification_hashes_source_twice_when_unchanged(tmp_path, monkeypatch):
    _write_packaged_shell(tmp_path, tree_hash="a" * 40)
    package = desktop_shell.packaged_desktop_exe(tmp_path).parent
    original = assistant_builder.source_content_sha256
    calls = []

    def recording_sha256(*args, **kwargs):
        calls.append(bool(kwargs.get("full")))
        return original(*args, **kwargs)

    monkeypatch.setattr(assistant_builder, "source_content_sha256", recording_sha256)

    assert desktop_shell._assistant_package_block_reason(tmp_path, package, full=True) == ""
    assert calls == [True, True]


@pytest.mark.windows
def test_full_assistant_verification_bypasses_digest_cache(tmp_path, monkeypatch):
    from core.infrastructure.source_digest_cache import (
        SOURCE_DIGEST_CACHE_SCHEMA_VERSION,
        source_digest_cache_path,
    )

    _write_packaged_shell(tmp_path, tree_hash="a" * 40)
    package = desktop_shell.packaged_desktop_exe(tmp_path).parent
    evidence = json.loads(desktop_shell.packaged_provenance_path(tmp_path).read_text())["assistant"]
    source = tmp_path / "core" / "__init__.py"
    stat_result = source.stat()
    cache_path = source_digest_cache_path(tmp_path)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps(
            {
                "schemaVersion": SOURCE_DIGEST_CACHE_SCHEMA_VERSION,
                "entries": {
                    os.path.normcase(os.path.realpath(str(source))): {
                        "size": stat_result.st_size,
                        "mtime_ns": stat_result.st_mtime_ns,
                        "sha256": "0" * 64,
                        "recorded_at_ns": time.time_ns() + 10**12,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    cached = desktop_shell._assistant_source_content_sha256(tmp_path, full=False)
    forced = desktop_shell._assistant_source_content_sha256(tmp_path, full=True)

    assert cached != evidence["sourceContentSha256"]
    assert forced == evidence["sourceContentSha256"]


@pytest.mark.windows
def test_launch_readiness_reads_assistant_digest_cache_without_full_hash(tmp_path, monkeypatch):
    from core.infrastructure.source_digest_cache import source_digest_cache_path

    _write_packaged_shell(tmp_path, tree_hash="a" * 40, asar_mtime=2_000_000_000)
    original = assistant_builder.source_content_sha256
    calls = []

    def recording_sha256(*args, **kwargs):
        calls.append(bool(kwargs.get("full")))
        return original(*args, **kwargs)

    monkeypatch.setattr(assistant_builder, "source_content_sha256", recording_sha256)
    monkeypatch.setattr(desktop_shell, "_git_tree_hash", lambda root, spec: "a" * 40)

    result = desktop_shell.inspect_desktop_shell_launch_readiness(tmp_path)

    assert result["launchBlocking"] is False
    assert result["reason"] == "active_frontend_release"
    assert calls == [False]
    assert source_digest_cache_path(tmp_path).is_file()


def test_assistant_source_content_sha256_detects_changed_added_and_deleted_sources(tmp_path):
    _prepare_minimal_assistant_source(tmp_path)

    digest = desktop_shell._assistant_source_content_sha256(tmp_path, full=True)

    assert len(digest) == 64
    _write(tmp_path, "core/module.py", b"value = 2\n")
    changed = desktop_shell._assistant_source_content_sha256(tmp_path, full=True)
    assert changed != digest
    _write(tmp_path, "core/new_module.py", b"new = True\n")
    added = desktop_shell._assistant_source_content_sha256(tmp_path, full=True)
    assert added != changed
    (tmp_path / "core/new_module.py").unlink()
    assert desktop_shell._assistant_source_content_sha256(tmp_path, full=True) == changed
    (tmp_path / "core/module.py").unlink()
    assert desktop_shell._assistant_source_content_sha256(tmp_path, full=True) != changed
