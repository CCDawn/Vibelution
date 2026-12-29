"""Small offline package fixtures; never copy the operator's Python runtime."""

from __future__ import annotations

import base64
import csv
import hashlib
import json
import platform
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.build_assistant_runtime import (
    _is_build_header,
    build_launcher_assistant_payload,
    verify_launcher_assistant_payload,
)


def _write(root, name, content=b"fixture"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _distribution(site, name, *, version="1.0", requires=(), files=None, records=()):
    info = f"{name.replace('-', '_')}-{version}.dist-info"
    metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    metadata += "".join(f"Requires-Dist: {value}\n" for value in requires)
    payload = {f"{name.replace('-', '_')}/__init__.py": b"", **(files or {}),
               f"{info}/METADATA": metadata.encode(), f"{info}/licenses/LICENSE": b"license"}
    rows = []
    for relative, content in payload.items():
        _write(site, relative, content)
        digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
        rows.append((relative, f"sha256={digest}", len(content)))
    rows.extend(records)
    record = _write(site, f"{info}/RECORD", b"")
    with record.open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerows([*rows, (f"{info}/RECORD", "", "")])
    return info


@pytest.fixture
def package_fixture(tmp_path, monkeypatch):
    if sys.platform != "win32":
        # Only the offline builder targets Windows. Leave Python's host paths intact.
        from scripts import build_assistant_runtime as builder

        monkeypatch.setattr(builder, "sys", SimpleNamespace(platform="win32", base_prefix=sys.base_prefix))

    project, python, site = (tmp_path / name for name in ("project", "base-python", "site"))
    for name in ("agent.py", "vibelution_storage.py", "VERSION", "AGENTS.md",
                 "scripts/assistant_host.py", "scripts/windowless_subprocess.py",
                 "core/__init__.py", "core/external_agent/contracts.py",
                 "core/core_prompt/COMMON.md", "core/core_prompt/SOUL.md",
                 "core/core_prompt/AGENTS.personal_assistant.md",
                 "config/__init__.py", "tools/__init__.py", "schemas/example.json",
                 "assets/theme_backgrounds/default.png", "assets/agent-avatars/default.png"):
        _write(project, name)
    # The verifier also runs in a fresh subprocess with the real host's markers.
    system = platform.system()
    _write(project, "requirements.txt", (
        f'root[feature]>=1; platform_system == "{system}"\n'
        f'absent; platform_system != "{system}"\n'
    ).encode() + b'# \xe5\xbc\x80\xe5\x8f\x91/\xe6\xb5\x8b\xe8\xaf\x95\xe4\xbe\x9d\xe8\xb5\x96\npytest>=7\n')
    for name in ("python.exe", "pythonw.exe", "python3.dll", "python312.dll",
                 "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt", "DLLs/_ssl.pyd",
                 "Lib/encodings/__init__.py", "Lib/site.py", "tcl/tcl8.6/init.tcl"):
        _write(python, name)
    _distribution(site, "root", requires=('child>=1; extra == "feature"',),
                  files={"root/data.json": b"data", "root/native.pyd": b"native", "root.libs/a.dll": b"dll"},
                  records=(("../../Scripts/root.exe", "", ""),))
    _distribution(site, "child")
    _distribution(site, "torch", files={"torch/unused.dll": b"do not copy"})
    return project, python, site, tmp_path / "payload"


def _build(fixture):
    project, python, site, output = fixture
    return build_launcher_assistant_payload(project, output, python_root=python,
                                            site_packages=site, python_version="3.12.10")


def _content_verification_kwargs(output, enabled):
    if not enabled:
        return {}
    from core.launcher.desktop_shell import _frontend_directory_content_sha256
    return {"expected_content_sha256": _frontend_directory_content_sha256(output)}


def test_link_check_uses_one_fresh_lstat(tmp_path, monkeypatch):
    from scripts import build_assistant_runtime as builder

    path = _write(tmp_path, "input.py")
    original_stat, original_lstat = builder.os.stat, builder.os.lstat
    calls = []

    def stat(*args, **kwargs):
        calls.append(args[0])
        return original_stat(*args, **kwargs)

    def lstat(*args, **kwargs):
        calls.append(args[0])
        return original_lstat(*args, **kwargs)

    monkeypatch.setattr(builder.os, "stat", stat)
    monkeypatch.setattr(builder.os, "lstat", lstat)
    builder._reject_link(path)
    assert len(calls) == 1


def test_stable_read_shares_each_lstat_with_its_link_check(tmp_path, monkeypatch):
    from scripts import build_assistant_runtime as builder

    path = _write(tmp_path, "input.py", b"stable bytes")
    original_stat, original_lstat = builder.os.stat, builder.os.lstat
    calls = []

    def stat(*args, **kwargs):
        calls.append(args[0])
        return original_stat(*args, **kwargs)

    def lstat(*args, **kwargs):
        calls.append(args[0])
        return original_lstat(*args, **kwargs)

    monkeypatch.setattr(builder.os, "stat", stat)
    monkeypatch.setattr(builder.os, "lstat", lstat)
    assert builder._read_stable_file(path, capture=True) == (12, b"stable bytes")
    assert len(calls) == 2  # One fresh observation before and after the read.


@pytest.mark.parametrize("replacement_kind", ["file", "symlink"])
def test_stable_read_rejects_path_replacement_after_handle_closes(tmp_path, monkeypatch, replacement_kind):
    from scripts import build_assistant_runtime as builder

    path = _write(tmp_path, "input.py", b"stable bytes")
    initial = path.stat()
    replacement = _write(tmp_path, "replacement.py", b"stable bytes")
    builder.os.utime(replacement, ns=(initial.st_atime_ns, initial.st_mtime_ns))
    if replacement_kind == "symlink":
        link = tmp_path / "replacement-link.py"
        try:
            link.symlink_to(replacement)
        except OSError:
            pytest.skip("Symlink creation requires OS permission")
        replacement = link
    original = Path.open
    changed = False

    class Reader:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *args):
            nonlocal changed
            self.handle.__exit__(*args)
            replacement.replace(path)
            changed = True

        def __getattr__(self, name):
            return getattr(self.handle, name)

    def open_file(target, *args, **kwargs):
        handle = original(target, *args, **kwargs)
        return Reader(handle) if target == path and args == ("rb",) else handle

    monkeypatch.setattr(Path, "open", open_file)
    with pytest.raises(ValueError, match="links|path changed"):
        builder._read_stable_file(path)
    assert changed


@pytest.mark.windows
def test_raw_directory_hash_uses_the_same_stable_reads_as_file_verification(package_fixture, monkeypatch):
    from core.launcher.desktop_shell import _frontend_directory_content_sha256
    from scripts import build_assistant_runtime as builder

    _write(package_fixture[0], "core/Z.json", b"uppercase")
    _write(package_fixture[0], "core/a.json", b"lowercase")
    _write(package_fixture[0], "core/\u4e2d.json", b"unicode")
    _build(package_fixture)
    output = package_fixture[-1]
    manifest_path = output / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    # The raw directory domain follows UTF-8 paths, independently of manifest order.
    manifest["files"].reverse()
    for field, prefix in (("sourceContentSha256", "source/"), ("runtimeContentSha256", "python/"),
                          ("payloadContentSha256", "")):
        manifest[field] = builder._content_hash(manifest["files"], prefix)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    expected_manifest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    expected_content = _frontend_directory_content_sha256(output)
    reads = Counter()
    original_read = builder._read_stable_file
    payload_root = builder._io_path(output)

    def read(path, **kwargs):
        reads[builder._io_path(path).relative_to(payload_root).as_posix()] += 1
        return original_read(path, **kwargs)

    monkeypatch.setattr(builder, "_read_stable_file", read)
    assert verify_launcher_assistant_payload(
        output, expected_manifest_sha256=expected_manifest, expected_content_sha256=expected_content,
    ) == manifest
    assert reads == Counter({"manifest.json": 1, **{entry["path"]: 1 for entry in manifest["files"]}})


@pytest.mark.parametrize("expected", ["", "a" * 63, "A" * 64, 123])
@pytest.mark.windows
def test_raw_directory_hash_rejects_invalid_expected_digest(package_fixture, expected):
    _build(package_fixture)
    with pytest.raises(ValueError, match="content.*SHA-256"):
        verify_launcher_assistant_payload(package_fixture[-1], expected_content_sha256=expected)


@pytest.mark.windows
def test_raw_directory_hash_rejects_a_different_digest_domain(package_fixture):
    result = _build(package_fixture)
    with pytest.raises(ValueError, match="content.*SHA-256"):
        verify_launcher_assistant_payload(
            package_fixture[-1], expected_manifest_sha256=result["manifestSha256"],
            expected_content_sha256=result["manifest"]["payloadContentSha256"],
        )


@pytest.mark.windows
def test_raw_directory_hash_preserves_link_rejection(package_fixture, tmp_path):
    from core.launcher.desktop_shell import _frontend_directory_content_sha256

    result = _build(package_fixture)
    output = package_fixture[-1]
    expected_content = _frontend_directory_content_sha256(output)
    linked = output / "python/pythonw.exe"
    target = _write(tmp_path, "outside.exe", linked.read_bytes())
    linked.unlink()
    try:
        linked.symlink_to(target)
    except OSError:
        pytest.skip("Symlink creation requires OS permission")
    with pytest.raises(ValueError, match="link"):
        verify_launcher_assistant_payload(
            output, expected_manifest_sha256=result["manifestSha256"], expected_content_sha256=expected_content,
        )


def test_raw_directory_hash_preserves_junction_rejection(package_fixture, tmp_path):
    from core.launcher.desktop_shell import _frontend_directory_content_sha256
    from scripts import build_assistant_runtime as builder

    if builder.os.name != "nt":
        pytest.skip("Directory junctions require Windows")
    import _winapi

    result = _build(package_fixture)
    output = package_fixture[-1]
    expected_content = _frontend_directory_content_sha256(output)
    directory = output / "source/core"
    outside = tmp_path / "outside-core"
    directory.rename(outside)
    _winapi.CreateJunction(str(outside), str(directory))
    assert directory.is_junction()
    with pytest.raises(ValueError, match="links"):
        verify_launcher_assistant_payload(
            output, expected_manifest_sha256=result["manifestSha256"], expected_content_sha256=expected_content,
        )


@pytest.mark.parametrize("verify_content", [False, True])
@pytest.mark.windows
def test_verifier_resolves_the_admitted_root_once(package_fixture, monkeypatch, verify_content):
    from scripts import build_assistant_runtime as builder

    result = _build(package_fixture)
    output = package_fixture[-1]
    kwargs = _content_verification_kwargs(output, verify_content)
    root = builder._io_path(output)
    original = Path.resolve
    resolutions = 0

    def resolve(path, *args, **kwargs):
        nonlocal resolutions
        if path == root:
            resolutions += 1
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    verify_launcher_assistant_payload(output, expected_manifest_sha256=result["manifestSha256"], **kwargs)
    assert resolutions == 1


@pytest.mark.windows
def test_builder_resolves_the_admitted_output_root_once(package_fixture, monkeypatch):
    from scripts import build_assistant_runtime as builder

    root = builder._io_path(package_fixture[-1])
    original = Path.resolve
    resolutions = 0

    # A sandbox runtime injects a sitecustomize mkdir hook that resolves every
    # created path, which is host policy rather than builder work. Count only
    # resolutions the project code itself performs.
    def _is_project_caller() -> bool:
        caller = sys._getframe(2).f_globals.get("__file__") or ""
        return not str(caller).endswith("sitecustomize.py")

    def resolve(path, *args, **kwargs):
        nonlocal resolutions
        if path == root and _is_project_caller():
            resolutions += 1
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    _build(package_fixture)
    assert resolutions == 1


def test_path_guard_accepts_an_exact_existing_path_without_rewalking_ancestors(tmp_path, monkeypatch):
    from scripts import build_assistant_runtime as builder

    _write(tmp_path, "one/two/data.bin", b"data")
    root = builder._trusted_root(tmp_path)
    original = builder._reject_link
    checks = []
    def reject(path, **kwargs):
        checks.append(path)
        return original(path, **kwargs)
    monkeypatch.setattr(builder, "_reject_link", reject)
    assert builder._checked(root, "one/two/data.bin", resolved_root=root).read_bytes() == b"data"
    assert root / "one" not in checks
    assert root / "one/two" not in checks


@pytest.mark.parametrize("phase", ["observe", "resolve"])
def test_path_guard_reports_observation_errors_and_preserves_normalization_fallback(tmp_path, monkeypatch, phase):
    from scripts import build_assistant_runtime as builder

    _write(tmp_path, "data.bin", b"data")
    root = builder._trusted_root(tmp_path)
    target = root / "data.bin"
    original_reject, original_resolve = builder._reject_link, Path.resolve
    faulted = False

    def reject(path, **kwargs):
        nonlocal faulted
        if phase == "observe" and path == target and not faulted:
            faulted = True
            raise PermissionError("transient observation failure")
        return original_reject(path, **kwargs)

    def resolve(path, *args, **kwargs):
        nonlocal faulted
        if phase == "resolve" and path == target and not faulted:
            faulted = True
            raise PermissionError("normalization unavailable")
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(builder, "_reject_link", reject)
    monkeypatch.setattr(Path, "resolve", resolve)
    if phase == "observe":
        with pytest.raises(PermissionError):
            builder._checked(root, "data.bin", resolved_root=root)
    else:
        assert builder._checked(root, "data.bin", resolved_root=root).read_bytes() == b"data"
    assert faulted


@pytest.mark.parametrize("kind", ["inside", "outside", "broken", "case_only_resolution"])
def test_path_guard_retains_ancestor_junction_rejection(tmp_path, monkeypatch, kind):
    from scripts import build_assistant_runtime as builder

    if builder.os.name != "nt":
        pytest.skip("Directory junctions require Windows")
    import _winapi

    root_path = tmp_path / "root"
    root_path.mkdir()
    target = root_path / "actual" if kind != "outside" else tmp_path / "outside"
    _write(target, "data.bin", b"data")
    link = root_path / "Pkg"
    _winapi.CreateJunction(str(target), str(link))
    if kind == "broken":
        target.rename(root_path / "moved")
    root = builder._trusted_root(root_path)
    original_resolve = Path.resolve

    def resolve(path, *args, **kwargs):
        if kind == "case_only_resolution" and path == root / "Pkg/data.bin":
            # Model a case-sensitive directory's Pkg -> pkg junction; the real
            # junction still lets the fallback exercise the original guard.
            return root / "pkg/data.bin"
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(ValueError, match="links"):
        builder._checked(root, "Pkg/data.bin", resolved_root=root)


def test_path_guard_preserves_case_alias_and_short_name_inputs(tmp_path):
    from scripts import build_assistant_runtime as builder

    if builder.os.name != "nt":
        pytest.skip("Windows case and short-name behavior")
    import ctypes

    _write(tmp_path, "LongDirectoryNameForGuard/Case.bin", b"data")
    root = builder._trusted_root(tmp_path)
    if not (root / "LongDirectoryNameForGuard/case.bin").is_file():
        pytest.skip("The temporary directory is case sensitive")
    assert builder._checked(root, "LongDirectoryNameForGuard/case.bin", resolved_root=root).read_bytes() == b"data"
    get_short = ctypes.WinDLL("kernel32", use_last_error=True).GetShortPathNameW
    get_short.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    get_short.restype = ctypes.c_uint32
    name = str(root / "LongDirectoryNameForGuard")
    required = get_short(name, None, 0)
    if not required:
        pytest.skip("Short names are unavailable")
    buffer = ctypes.create_unicode_buffer(required)
    if not get_short(name, buffer, required):
        pytest.skip("Short names are unavailable")
    short_name = Path(buffer.value).name
    if short_name == "LongDirectoryNameForGuard":
        pytest.skip("Short-name creation is disabled on this volume")
    assert builder._checked(root, f"{short_name}/Case.bin", resolved_root=root).read_bytes() == b"data"


def test_path_guard_preserves_hardlink_inputs(tmp_path):
    from scripts import build_assistant_runtime as builder

    target = _write(tmp_path, "original.bin", b"data")
    linked = tmp_path / "hardlink.bin"
    linked.hardlink_to(target)
    root = builder._trusted_root(tmp_path)
    assert builder._checked(root, "hardlink.bin", resolved_root=root).read_bytes() == b"data"


@pytest.mark.parametrize("verify_content", [False, True])
@pytest.mark.windows
def test_public_verifier_does_not_repeat_canonical_ancestor_link_checks(package_fixture, monkeypatch, verify_content):
    from scripts import build_assistant_runtime as builder

    result = _build(package_fixture)
    output = package_fixture[-1]
    kwargs = _content_verification_kwargs(output, verify_content)
    shared_directory = builder._io_path(output) / "source/core"
    original = builder._reject_link
    original_relative_to = Path.relative_to
    relative_reads = Counter()
    observations = 0

    def reject(path, **kwargs):
        nonlocal observations
        if path == shared_directory:
            observations += 1
        return original(path, **kwargs)

    def relative_to(path, other, *args, **kwargs):
        if other == builder._io_path(output):
            relative_reads[path] += 1
        return original_relative_to(path, other, *args, **kwargs)

    monkeypatch.setattr(builder, "_reject_link", reject)
    monkeypatch.setattr(Path, "relative_to", relative_to)
    verify_launcher_assistant_payload(output, expected_manifest_sha256=result["manifestSha256"], **kwargs)
    # Admit the directory once and inspect it once in the final inventory walk;
    # the number of child files must not multiply either operation.
    assert observations <= 2
    assert max(relative_reads.values(), default=0) <= 1


@pytest.mark.parametrize("verify_content", [False, True])
@pytest.mark.windows
def test_verifier_reuses_admitted_parents_for_file_reads(package_fixture, monkeypatch, verify_content):
    from scripts import build_assistant_runtime as builder

    result = _build(package_fixture)
    output = package_fixture[-1]
    kwargs = _content_verification_kwargs(output, verify_content)
    target = builder._io_path(output) / builder._CONTRACTS_MODULE
    original = Path.resolve
    resolutions = 0

    def resolve(path, *args, **kwargs):
        nonlocal resolutions
        if path == target:
            resolutions += 1
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    verify_launcher_assistant_payload(output, expected_manifest_sha256=result["manifestSha256"], **kwargs)
    assert resolutions == 0


@pytest.mark.parametrize("phase", ["copy", "verify"])
def test_builder_rejects_output_ancestor_redirection_after_admission(
    package_fixture, tmp_path, monkeypatch, phase,
):
    from scripts import build_assistant_runtime as builder

    if builder.os.name != "nt":
        pytest.skip("Directory junctions require Windows")
    import _winapi

    parent = tmp_path / "admitted-output-parent"
    output = parent / "payload"
    fixture = (*package_fixture[:3], output)
    root = builder._io_path(output)
    redirected = tmp_path / "redirected-output-parent"
    original_checked, original_verify = builder._checked, builder._verify_files
    changed = False

    def redirect():
        nonlocal changed
        parent.rename(redirected)
        _winapi.CreateJunction(str(redirected), str(parent))
        changed = True

    def checked(path, relative, **kwargs):
        if phase == "copy" and path == root and not changed:
            redirect()
        return original_checked(path, relative, **kwargs)

    def verify(path, manifest, **kwargs):
        if phase == "verify" and path == root and not changed:
            redirect()
        return original_verify(path, manifest, **kwargs)

    monkeypatch.setattr(builder, "_checked", checked)
    monkeypatch.setattr(builder, "_verify_files", verify)
    with pytest.raises(ValueError, match="path escapes its root"):
        _build(fixture)
    assert changed
    assert not (output / "manifest.json").exists()


@pytest.mark.parametrize("verify_content", [False, True])
def test_verifier_rejects_ancestor_redirection_after_root_admission(
    package_fixture, tmp_path, monkeypatch, verify_content,
):
    from scripts import build_assistant_runtime as builder

    if builder.os.name != "nt":
        pytest.skip("Directory junctions require Windows")
    import _winapi

    parent = tmp_path / "admitted-parent"
    output = parent / "payload"
    result = _build((*package_fixture[:3], output))
    kwargs = _content_verification_kwargs(output, verify_content)
    redirected = tmp_path / "redirected-parent"
    original = builder._read_stable_file
    changed = False

    def read(path, **kwargs):
        nonlocal changed
        value = original(path, **kwargs)
        if path.name == "manifest.json" and not changed:
            parent.rename(redirected)
            _winapi.CreateJunction(str(redirected), str(parent))
            changed = True
        return value

    monkeypatch.setattr(builder, "_read_stable_file", read)
    with pytest.raises(ValueError, match="path escapes its root"):
        verify_launcher_assistant_payload(output, expected_manifest_sha256=result["manifestSha256"], **kwargs)
    assert changed


@pytest.mark.windows
def test_builds_offline_closure_and_complete_product_files(package_fixture):
    project, python, _site, output = package_fixture
    for root, name in ((project, "config/config.toml"), (project, "config/private.json"),
                       (project, "core/__pycache__/bad.pyc"),
                       (project, "core/workspace/private.json"), (project, "core/logs/private.txt"),
                       (project, "scripts/private.ps1"), (python, "Lib/site-packages/foreign.py"),
                       (python, "Lib/__pycache__/site.pyc")):
        _write(root, name, b"private")
    result = _build(package_fixture)
    manifest = verify_launcher_assistant_payload(output, expected_manifest_sha256=result["manifestSha256"])
    assert manifest["schemaVersion"] == 1
    assert manifest["pythonAbi"] == "cp312"
    # The wire-contract identity is sealed into the manifest against the exact
    # packaged bytes of the snapshot's contracts module.
    contracts = next(entry for entry in manifest["files"]
                     if entry["path"] == "source/core/external_agent/contracts.py")
    assert manifest["contractsSha256"] == contracts["sha256"]
    assert [d["name"] for d in manifest["dependencies"]] == ["child", "root"]
    assert manifest["excludedFiles"] == [{"distribution": "root", "path": "../../Scripts/root.exe",
                                          "reason": "console_entrypoint"}]
    paths = {entry["path"] for entry in manifest["files"]}
    assert {"source/assets/theme_backgrounds/default.png", "source/assets/agent-avatars/default.png",
            "source/core/core_prompt/COMMON.md", "source/AGENTS.md",
            "source/core/core_prompt/AGENTS.personal_assistant.md", "python/LICENSE.txt",
            "python/Lib/site-packages/root/native.pyd", "python/Lib/site-packages/root.libs/a.dll",
            "python/Lib/site-packages/root-1.0.dist-info/licenses/LICENSE"} <= paths
    assert not any("torch" in path or "private" in path or "__pycache__" in path for path in paths)
    assert not (output / "python/Lib/site-packages/foreign.py").exists()
    assert result["sourceRoot"] == str(output / "source")
    assert result["pythonRoot"] == str(output / "python")
    assert (output / "python/python312._pth").read_text().splitlines() == [
        "Lib", "DLLs", "Lib/site-packages", "../source", "import site"]


@pytest.mark.parametrize("fault,match", [
    ("missing", "not installed"), ("version", "does not satisfy"),
    ("escape", "RECORD path"), ("absolute", "RECORD path"),
    ("missing_record", "RECORD"), ("missing_file", "missing"),
    ("modified", "RECORD"), ("conflict", "conflict"),
])
@pytest.mark.windows
def test_dependency_fault_retains_incomplete_output_without_manifest(package_fixture, fault, match):
    project, _python, site, output = package_fixture
    info = site / "root-1.0.dist-info"
    if fault == "missing":
        (info / "METADATA").write_text("Name: root\nVersion: 1.0\nRequires-Dist: missing-package\n")
    elif fault == "version":
        (project / "requirements.txt").write_text("root>=2\n# 开发/测试依赖\n", encoding="utf-8")
    elif fault in {"escape", "absolute"}:
        with (info / "RECORD").open("a") as handle:
            handle.write(("../../private.txt" if fault == "escape" else "C:/private.txt") + ",,\n")
    elif fault == "missing_record":
        (info / "RECORD").unlink()
    elif fault == "missing_file":
        (site / "root/data.json").unlink()
    elif fault == "modified":
        (site / "root/data.json").write_bytes(b"tampered")
    else:
        with (site / "child-1.0.dist-info/RECORD").open("a") as handle:
            handle.write("root/data.json,,\n")
    with pytest.raises(ValueError, match=match):
        _build(package_fixture)
    assert output.is_dir()
    assert not (output / "manifest.json").exists()


def test_never_overwrites_or_deletes_existing_output(package_fixture):
    output = package_fixture[-1]
    marker = _write(output, "keep.txt", b"untouched")
    with pytest.raises(FileExistsError):
        _build(package_fixture)
    assert marker.read_bytes() == b"untouched"


@pytest.mark.parametrize("verify_content", [False, True])
@pytest.mark.parametrize("fault", ["hash", "tamper", "missing", "extra", "bytecode", "path", "entrypoint", "dependencies"])
def test_verifier_rejects_corrupt_or_unbound_payload(package_fixture, fault, verify_content):
    result = _build(package_fixture)
    output = package_fixture[-1]
    expected = result["manifestSha256"]
    if fault == "hash":
        expected = "0" * 64
    elif fault == "tamper":
        (output / "python/pythonw.exe").write_bytes(b"changed")
    elif fault == "missing":
        (output / "source/tools/__init__.py").unlink()
    elif fault == "extra":
        _write(output, "python/Lib/site-packages/injected.py")
    elif fault == "bytecode":
        _write(output, "python/Lib/__pycache__/injected.pyc")
    else:
        path = output / "manifest.json"
        manifest = json.loads(path.read_text())
        if fault == "path":
            manifest["files"][0]["path"] = "../escape"
        elif fault == "entrypoint":
            manifest["entrypoint"] = "source/agent.py"
        else:
            manifest["dependencies"] = []
        path.write_text(json.dumps(manifest))
        expected = hashlib.sha256(path.read_bytes()).hexdigest()
    kwargs = _content_verification_kwargs(output, verify_content)
    with pytest.raises(ValueError):
        verify_launcher_assistant_payload(output, expected_manifest_sha256=expected, **kwargs)


@pytest.mark.windows
def test_snapshot_without_contracts_module_fails_the_build(package_fixture):
    project, python, site, output = package_fixture
    (project / "core/external_agent/contracts.py").unlink()
    # The contracts module is a required product file: a snapshot missing it
    # never produces a manifest, let alone a sealed contract identity.
    with pytest.raises(ValueError, match="required product file missing: core/external_agent/contracts.py"):
        _build(package_fixture)


@pytest.mark.windows
def test_snapshot_without_personal_assistant_compact_agents_fails_the_build(package_fixture):
    project, python, site, output = package_fixture
    (project / "core/core_prompt/AGENTS.personal_assistant.md").unlink()
    with pytest.raises(
        ValueError,
        match="required product file missing: core/core_prompt/AGENTS.personal_assistant.md",
    ):
        _build(package_fixture)


def test_source_inventory_includes_and_requires_personal_assistant_compact_agents(package_fixture):
    from scripts import build_assistant_runtime as builder

    project = builder._trusted_root(package_fixture[0])
    source_files = {path.relative_to(project).as_posix() for path in builder._source_files(project)}
    assert "core/core_prompt/AGENTS.personal_assistant.md" in source_files
    (project / "core/core_prompt/AGENTS.personal_assistant.md").unlink()
    with pytest.raises(
        ValueError,
        match="required product file missing: core/core_prompt/AGENTS.personal_assistant.md",
    ):
        builder._source_files(project)


@pytest.mark.parametrize("verify_content", [False, True])
def test_verifier_rejects_manifest_whose_contracts_identity_disagrees(package_fixture, verify_content):
    _build(package_fixture)
    output = package_fixture[-1]
    # Simulates a manifest rewritten (or a pre-guard manifest) whose sealed
    # contracts identity no longer matches its own per-file hashes: the file
    # checks pass, but the wire-contract identity is not the packaged bytes.
    manifest_path = output / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    assert manifest["contractsSha256"] != "0" * 64
    manifest["contractsSha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest))
    expected = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="contracts identity mismatch"):
        verify_launcher_assistant_payload(
            output, expected_manifest_sha256=expected, **_content_verification_kwargs(output, verify_content),
        )
    # An old manifest without the field fails closed the same way.
    del manifest["contractsSha256"]
    manifest_path.write_text(json.dumps(manifest))
    expected = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="contracts identity mismatch"):
        verify_launcher_assistant_payload(
            output, expected_manifest_sha256=expected, **_content_verification_kwargs(output, verify_content),
        )


@pytest.mark.windows
def test_missing_product_entrypoint_prevents_manifest(package_fixture):
    project, _, _, output = package_fixture
    (project / "scripts/assistant_host.py").unlink()
    with pytest.raises(ValueError, match="required"):
        _build(package_fixture)
    assert not (output / "manifest.json").exists()


@pytest.mark.parametrize("link_kind", ["source", "dependency"])
@pytest.mark.windows
def test_rejects_source_and_dependency_symlinks(package_fixture, link_kind):
    project, _, site, output = package_fixture
    target = site / "root/data.json"
    link = project / "core/linked.json" if link_kind == "source" else site / "root/native.pyd"
    if link.exists():
        link.unlink()
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("Symlink creation requires OS permission")
    with pytest.raises(ValueError, match="link"):
        _build(package_fixture)
    assert not (output / "manifest.json").exists()


@pytest.mark.windows
def test_source_changes_do_not_change_stable_runtime_identity(package_fixture, tmp_path):
    first = _build(package_fixture)
    _write(package_fixture[0], "core/new.py", b"new source")
    second = _build((*package_fixture[:3], tmp_path / "another-payload"))
    assert first["manifest"]["sourceContentSha256"] != second["manifest"]["sourceContentSha256"]
    assert first["manifest"]["runtimeContentSha256"] == second["manifest"]["runtimeContentSha256"]


@pytest.mark.windows
def test_preserves_competition_product_data_without_collecting_live_data(package_fixture):
    project, _, _, output = package_fixture
    resources = ("science_125_questions.json", "legacy_representative_deep_cases.v1.json",
                 "full_catalog_execution_core.v1.json", "competition_program_core.v2.json")
    for name in resources:
        _write(project, "core/research/competition/data/" + name, b'{"static":true}')
    for name in ("data/private.json", "core/other/data/private.json",
                 "core/research/competition/data/workspace/private.json"):
        _write(project, name, b"private")
    result = _build(package_fixture)
    paths = {entry["path"] for entry in result["manifest"]["files"]}
    assert {"source/core/research/competition/data/" + name for name in resources} <= paths
    assert not any("private" in path for path in paths)
    verify_launcher_assistant_payload(output, expected_manifest_sha256=result["manifestSha256"])


@pytest.mark.windows
def test_records_missing_excluded_files_without_reading_installation_urls(package_fixture):
    site = package_fixture[2]
    with (site / "root-1.0.dist-info/RECORD").open("a", encoding="utf-8") as handle:
        handle.write("root/__pycache__/missing.pyc,,\n")
        handle.write("root-1.0.dist-info/direct_url.json,,\n")
        handle.write("a1_coverage.pth,,\n")
        handle.write("../../Scripts/__pycache__/postinstall.cpython-312.pyc,,\n")
    result = _build(package_fixture)
    excluded = result["manifest"]["excludedFiles"]
    assert {item["reason"] for item in excluded} == {
        "bytecode_cache", "installation_provenance", "development_bootstrap", "console_entrypoint"}
    assert not (package_fixture[-1] / "python/Lib/site-packages/root-1.0.dist-info/direct_url.json").exists()


def test_windows_installed_python_header_classification():
    def owned(relative):
        return _is_build_header(relative.split("/"), "greenlet", "3.12.10")

    assert owned("../../Include/greenlet/greenlet.h")
    assert owned("../../include/site/python3.12/greenlet/greenlet.h")
    assert not owned("../../Include/another/greenlet.h")
    assert not owned("../../Include/greenlet/../other.h")
    assert not owned("../../Include/greenlet/greenlet.pyd")
    assert not owned("../../../Include/greenlet/greenlet.h")
    assert not owned("../../include/site/python3.11/greenlet/greenlet.h")


@pytest.mark.windows
def test_excludes_only_distribution_owned_standard_build_headers(package_fixture):
    site, output = package_fixture[2:]
    headers = ("../../Include/root/root.h",
               "../../include/site/python3.12/root/root.h",
               "../../include/site/python3.12/root/detail/helper.hpp")
    with (site / "root-1.0.dist-info/RECORD").open("a", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows((name, "", "") for name in headers)
    result = _build(package_fixture)
    assert {item["path"] for item in result["manifest"]["excludedFiles"] if item["reason"] == "build_header"} == set(headers)
    assert not (output / "include").exists()
    verify_launcher_assistant_payload(output, expected_manifest_sha256=result["manifestSha256"])


@pytest.mark.parametrize("relative", [
    "../../Include/root/../private.h",
    "../../Include/other/root.h",
    "../../Include/root/root.dll",
    "../../include/site/python3.12/root/../private.h",
    "../../include/site/python3.12/root/detail/../../private.hpp",
    "../../../include/site/python3.12/root/root.h",
    "../../include/site/python3.12/another/root.h",
    "../../include/site/python3.11/root/root.h",
    "../../include/site/python3.12/root/root.dll",
    "../../include/site/python3.12/root/./root.h",
])
@pytest.mark.windows
def test_rejects_escape_paths_disguised_as_build_headers(package_fixture, relative):
    with (package_fixture[2] / "root-1.0.dist-info/RECORD").open("a", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerow((relative, "", ""))
    with pytest.raises(ValueError, match="unsafe RECORD path for root"):
        _build(package_fixture)
    assert not (package_fixture[-1] / "manifest.json").exists()


@pytest.mark.parametrize("content", [b"C:/private/python\n", b"../outside\n", b"import arbitrary_bootstrap\n"])
@pytest.mark.windows
def test_rejects_external_pth_paths_and_unknown_executable_bootstraps(package_fixture, content):
    _distribution(package_fixture[2], "root", files={"escape.pth": content})
    with pytest.raises(ValueError, match="unsafe runtime .pth in distribution root"):
        _build(package_fixture)
    assert not (package_fixture[-1] / "manifest.json").exists()


@pytest.mark.windows
def test_preserves_known_pywin32_bootstrap_and_internal_search_paths(package_fixture):
    project, _, site, output = package_fixture
    _write(project, "requirements.txt", b"pywin32\n# \xe5\xbc\x80\xe5\x8f\x91/\xe6\xb5\x8b\xe8\xaf\x95\xe4\xbe\x9d\xe8\xb5\x96\n")
    content = b"# extensions\nwin32\nwin32\\lib\npythonwin\nimport pywin32_bootstrap\n"
    _distribution(site, "pywin32", files={"pywin32.pth": content, "pywin32_bootstrap.py": b"",
        "win32/a.pyd": b"native", "win32/lib/win32con.py": b"", "pythonwin/a.pyd": b"native"})
    result = _build(package_fixture)
    assert (output / "python/Lib/site-packages/pywin32.pth").read_bytes() == content
    verify_launcher_assistant_payload(output, expected_manifest_sha256=result["manifestSha256"])


def _tokenizer_fixture(fixture, *, record_bytes=b"YQ== 0\r\nYg== 1\r\n", installed_bytes=b"YQ== 0\nYg== 1\n",
                       filename="9b5ad71b2ce5302211f9c61530b329a4922fc6a4", owner="litellm"):
    project, _, site, _ = fixture
    _write(project, "requirements.txt", (owner + "\n# 开发/测试依赖\n").encode())
    relative = "litellm/litellm_core_utils/tokenizers/" + filename
    info = _distribution(site, owner, files={relative: record_bytes})
    _write(site, relative, installed_bytes)
    return relative, site / relative, site / info / "RECORD"


@pytest.mark.parametrize("record_bytes,installed_bytes", [
    (b"YQ== 0\r\nYg== 1\r\n", b"YQ== 0\nYg== 1\n"),
    (b"YQ== 0\nYg== 1\n", b"YQ== 0\r\nYg== 1\r\n"),
])
@pytest.mark.windows
def test_restores_only_tokenizer_newlines_that_exactly_match_record(package_fixture, record_bytes, installed_bytes):
    relative, source, _ = _tokenizer_fixture(package_fixture, record_bytes=record_bytes, installed_bytes=installed_bytes)
    result = _build(package_fixture)
    path = "python/Lib/site-packages/" + relative
    assert (package_fixture[-1] / path).read_bytes() == record_bytes
    assert source.read_bytes() == installed_bytes
    assert result["restoredFiles"] == [{"distribution": "litellm", "path": path, "reason": "record_line_endings"}]
    verify_launcher_assistant_payload(package_fixture[-1], expected_manifest_sha256=result["manifestSha256"])


def test_record_restore_rules_are_an_explicit_owner_scoped_table():
    from scripts import build_assistant_runtime as builder

    assert builder._RECORD_RESTORE_RULES == (
        ("litellm", r"python/Lib/site-packages/litellm/litellm_core_utils/tokenizers/[0-9a-f]{40}"),
    )


@pytest.mark.parametrize(("record_bytes", "installed_bytes"), [
    (b"a=1\r\nb=2\r\n", b"a=1\nb=2\n"),
    (b"a=1\nb=2\n", b"a=1\r\nb=2\r\n"),
])
def test_record_restore_table_recovers_only_whitelisted_lf_crlf_rewrites(tmp_path, record_bytes, installed_bytes):
    from scripts import build_assistant_runtime as builder

    path = tmp_path / "tokenizer"
    path.write_bytes(installed_bytes)
    relative = "python/Lib/site-packages/litellm/litellm_core_utils/tokenizers/" + "a" * 40
    digest = "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(record_bytes).digest()).decode().rstrip("=")
    assert builder._restored_tokenizer_bytes(path, relative, "litellm", digest, len(record_bytes)) == record_bytes
    assert builder._restored_tokenizer_bytes(path, relative, "root", digest, len(record_bytes)) is None
    assert builder._restored_tokenizer_bytes(
        path, "python/Lib/site-packages/litellm/tokenizer.py", "litellm", digest, len(record_bytes),
    ) is None
    assert builder._restored_tokenizer_bytes(
        path, "python/Lib/site-packages/root/" + relative.rsplit("/", 1)[-1], "root", digest, len(record_bytes),
    ) is None


@pytest.mark.windows
def test_empty_record_restore_rules_reject_tokenizer_lf_crlf_mismatch(package_fixture, monkeypatch):
    from scripts import build_assistant_runtime as builder

    _tokenizer_fixture(package_fixture)
    monkeypatch.setattr(builder, "_RECORD_RESTORE_RULES", ())
    with pytest.raises(ValueError, match="RECORD size mismatch"):
        _build(package_fixture)


@pytest.mark.parametrize("fault", ["content", "binary", "invalid_utf8", "hash", "no_hash", "size", "python_code", "owner"])
@pytest.mark.windows
def test_tokenizer_newline_recovery_never_accepts_other_record_mismatches(package_fixture, fault):
    options = {}
    if fault == "content":
        options["installed_bytes"] = b"Yw== 0\nYg== 1\n"
    elif fault == "binary":
        options["installed_bytes"] = b"\x00YQ== 0\nYg== 1\n"
    elif fault == "invalid_utf8":
        options["installed_bytes"] = b"\xffYQ== 0\nYg== 1\n"
    elif fault == "python_code":
        options["filename"] = "tokenizer.py"
    elif fault == "owner":
        options["owner"] = "root"
    relative, source, record = _tokenizer_fixture(package_fixture, **options)
    before = source.read_bytes()
    if fault in {"hash", "no_hash", "size"}:
        rows = list(csv.reader(record.read_text(encoding="utf-8").splitlines()))
        for row in rows:
            if row[0] == relative:
                if fault == "size":
                    row[2] = str(int(row[2]) + 1)
                else:
                    row[1] = "" if fault == "no_hash" else "sha256=" + "A" * 43
        with record.open("w", encoding="utf-8", newline="") as handle:
            csv.writer(handle).writerows(rows)
    with pytest.raises(ValueError, match="RECORD (size|hash) mismatch"):
        _build(package_fixture)
    assert source.read_bytes() == before
    assert not (package_fixture[-1] / "manifest.json").exists()


@pytest.mark.windows
def test_build_and_verify_support_windows_extended_length_paths(package_fixture, tmp_path):
    long_output = tmp_path / ("build-" + "a" * 75) / ("snapshot-" + "b" * 75) / ("output-" + "c" * 75)
    assert len(str(long_output)) > 260
    relative = "root/proxy/_experimental/out/cost-optimization/__next.!KGRhc2hib2FyZCk.cost-optimization.__PAGE__.txt"
    _distribution(package_fixture[2], "root", files={relative: b"resource"})
    result = _build((*package_fixture[:3], long_output))
    extended = Path("\\\\?\\" + str(long_output))
    assert (extended / "python/Lib/site-packages" / relative).read_bytes() == b"resource"
    assert result["manifestPath"] == str(long_output / "manifest.json")
    assert result["sourceRoot"] == str(long_output / "source")
    assert result["pythonRoot"] == str(long_output / "python")
    manifest = verify_launcher_assistant_payload(long_output, expected_manifest_sha256=result["manifestSha256"])
    assert all(not entry["path"].startswith("\\\\?\\") for entry in manifest["files"])
    verify_launcher_assistant_payload(extended, expected_manifest_sha256=result["manifestSha256"])
    verify_launcher_assistant_payload(str(extended).swapcase(), expected_manifest_sha256=result["manifestSha256"])
    # An internal I/O namespace never turns a manifest entry into an absolute
    # path, even when the manifest's external SHA is recalculated.
    manifest["files"][0]["path"] = "\\\\?\\C:\\outside.txt"
    content = json.dumps(manifest).encode()
    (extended / "manifest.json").write_bytes(content)
    with pytest.raises(ValueError, match="relative path"):
        verify_launcher_assistant_payload(long_output, expected_manifest_sha256=hashlib.sha256(content).hexdigest())


@pytest.mark.parametrize("root", [r"\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy1", r"\\.\C:\private"])
@pytest.mark.windows
def test_rejects_nonfilesystem_device_namespaces(root):
    with pytest.raises(ValueError, match="namespace"):
        verify_launcher_assistant_payload(root)


@pytest.mark.windows
def test_deduplicates_only_exact_record_rows_within_one_distribution(package_fixture):
    record = package_fixture[2] / "root-1.0.dist-info/RECORD"
    rows = list(csv.reader(record.read_text(encoding="utf-8").splitlines()))
    repeated = next(row for row in rows if row[0] == "root-1.0.dist-info/METADATA")
    with record.open("a", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerow(repeated)
    result = _build(package_fixture)
    assert {tuple(item.values()) for item in result["manifest"]["excludedFiles"] if item["reason"] == "duplicate_record"} == {
        ("root", "root-1.0.dist-info/METADATA", "duplicate_record")}
    verify_launcher_assistant_payload(package_fixture[-1], expected_manifest_sha256=result["manifestSha256"])


@pytest.mark.parametrize("difference", ["hash", "size", "case", "dot", "traversal", "owner"])
@pytest.mark.windows
def test_rejects_same_owner_alias_or_nonidentical_record_rows(package_fixture, difference):
    record = package_fixture[2] / "root-1.0.dist-info/RECORD"
    rows = list(csv.reader(record.read_text(encoding="utf-8").splitlines()))
    repeated = next(row for row in rows if row[0] == "root-1.0.dist-info/METADATA")
    if difference == "hash":
        repeated[0] = repeated[0].replace("/", "\\")
        repeated[1] = "sha256=" + "A" * 43
    elif difference == "size":
        repeated[0] = repeated[0].replace("/", "\\")
        repeated[2] = str(int(repeated[2]) + 1)
    elif difference == "case":
        repeated[0] = repeated[0].lower()
    elif difference == "dot":
        repeated[0] = repeated[0].replace("/", "/./")
    elif difference == "traversal":
        repeated[0] = repeated[0].replace("/", "/../")
    else:
        record = package_fixture[2] / "child-1.0.dist-info/RECORD"
    with record.open("a", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerow(repeated)
    with pytest.raises(ValueError, match="conflict|unsafe RECORD path"):
        _build(package_fixture)


@pytest.mark.parametrize("empty_first", [False, True])
@pytest.mark.windows
def test_merges_separator_aliases_using_strongest_constraints_in_either_order(package_fixture, empty_first):
    record = package_fixture[2] / "root-1.0.dist-info/RECORD"
    rows = list(csv.reader(record.read_text(encoding="utf-8").splitlines()))
    index = next(i for i, row in enumerate(rows) if row[0] == "root-1.0.dist-info/METADATA")
    row = rows[index]
    alias = [row[0].replace("/", "\\"), "", ""]
    rows.insert(index if empty_first else index + 1, alias)
    with record.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows(rows)
    result = _build(package_fixture)
    copied = package_fixture[-1] / "python/Lib/site-packages/root-1.0.dist-info/METADATA"
    assert base64.urlsafe_b64encode(hashlib.sha256(copied.read_bytes()).digest()).decode().rstrip("=") == row[1].split("=", 1)[1]
    assert {"distribution": "root", "path": row[0], "reason": "duplicate_record"} in result["manifest"]["excludedFiles"]
    verify_launcher_assistant_payload(package_fixture[-1], expected_manifest_sha256=result["manifestSha256"])


@pytest.mark.windows
def test_empty_alias_cannot_bypass_original_hashed_constraint(package_fixture):
    site = package_fixture[2]
    with (site / "root-1.0.dist-info/RECORD").open("a", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerow(["root-1.0.dist-info\\METADATA", "", ""])
    with (site / "root-1.0.dist-info/METADATA").open("a", encoding="utf-8") as handle:
        handle.write("X-Changed: true\n")
    with pytest.raises(ValueError, match="RECORD (size|hash) mismatch"):
        _build(package_fixture)


@pytest.mark.parametrize("relative", ["../../Scripts/__pycache__/../outside.pyc", "../../Scripts/__pycache__/script.py"])
@pytest.mark.windows
def test_script_bytecode_exclusion_does_not_allow_other_escapes(package_fixture, relative):
    with (package_fixture[2] / "root-1.0.dist-info/RECORD").open("a", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerow([relative, "", ""])
    with pytest.raises(ValueError, match="unsafe RECORD path"):
        _build(package_fixture)


def _change_during_legacy_read(monkeypatch, target, change):
    """Intercept the real verifier's open/read, never the managed wrapper."""
    from scripts.build_assistant_runtime import _io_path
    target = _io_path(target).resolve()
    original = Path.open
    observed = {"bytes": 0, "requests": [], "changed": False}
    class Reader:
        def __init__(self, handle):
            self.handle = handle
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.handle.close()
        def fileno(self):
            return self.handle.fileno()
        def readable(self):
            return True
        def seekable(self):
            return True
        def _change(self):
            if not observed["changed"]:
                observed["changed"] = True
                change(target, original)
        def read(self, size=-1):
            self._change()
            observed["requests"].append(size)
            value = self.handle.read(size)
            observed["bytes"] += len(value)
            return value
        def readinto(self, buffer):
            self._change()
            observed["requests"].append(len(buffer))
            size = self.handle.readinto(buffer)
            observed["bytes"] += size
            return size
    def open_file(path, *args, **kwargs):
        handle = original(path, *args, **kwargs)
        if _io_path(path).resolve() == target and args == ("rb",):
            return Reader(handle)
        return handle
    monkeypatch.setattr(Path, "open", open_file)
    return observed


@pytest.mark.parametrize("verify_content", [False, True])
@pytest.mark.windows
def test_legacy_manifest_read_refuses_growth_after_stat(package_fixture, monkeypatch, verify_content):
    _build(package_fixture)
    path = package_fixture[-1] / "manifest.json"
    kwargs = _content_verification_kwargs(package_fixture[-1], verify_content)
    initial_size = path.stat().st_size
    def grow(target, original):
        with original(target, "ab") as writer:
            writer.write(b" " * 1024)  # Still valid JSON: old read_bytes accepted it.
    observed = _change_during_legacy_read(monkeypatch, path, grow)
    with pytest.raises(ValueError):
        verify_launcher_assistant_payload(package_fixture[-1], **kwargs)
    assert observed["changed"]
    assert observed["bytes"] <= initial_size + 1
    assert all(0 < size <= 32 * 1024 * 1024 + 1 for size in observed["requests"])


@pytest.mark.parametrize("verify_content", [False, True])
@pytest.mark.windows
def test_legacy_file_hash_bounds_read_even_when_file_grows(package_fixture, monkeypatch, verify_content):
    _build(package_fixture)
    kwargs = _content_verification_kwargs(package_fixture[-1], verify_content)
    path = package_fixture[-1] / "source/agent.py"
    initial_size = path.stat().st_size
    def grow(target, original):
        with original(target, "ab") as writer:
            writer.write(b"extra" * 1000)
    observed = _change_during_legacy_read(monkeypatch, path, grow)
    with pytest.raises(ValueError):
        verify_launcher_assistant_payload(package_fixture[-1], **kwargs)
    assert observed["changed"]
    assert observed["bytes"] <= initial_size + 1


@pytest.mark.parametrize("verify_content", [False, True])
@pytest.mark.windows
def test_legacy_file_hash_checks_mtime_after_same_bytes_read(package_fixture, monkeypatch, verify_content):
    import os
    _build(package_fixture)
    kwargs = _content_verification_kwargs(package_fixture[-1], verify_content)
    path = package_fixture[-1] / "source/agent.py"
    initial = path.stat()
    def touch(target, _original):
        os.utime(target, ns=(initial.st_atime_ns, initial.st_mtime_ns + 1_000_000_000))
    observed = _change_during_legacy_read(monkeypatch, path, touch)
    with pytest.raises(ValueError):
        verify_launcher_assistant_payload(package_fixture[-1], **kwargs)
    assert observed["changed"]


@pytest.mark.parametrize("verify_content", [False, True])
@pytest.mark.windows
def test_legacy_hash_checks_opened_file_identity(package_fixture, monkeypatch, verify_content):
    import os
    from scripts.build_assistant_runtime import _io_path
    _build(package_fixture)
    kwargs = _content_verification_kwargs(package_fixture[-1], verify_content)
    target = _io_path(package_fixture[-1] / "source/agent.py")
    initial = target.stat()
    content = target.read_bytes()
    original = Path.open
    changed = False
    def open_file(path, *args, **kwargs):
        nonlocal changed
        if not changed and _io_path(path) == target and args == ("rb",):
            changed = True
            replacement = target.with_name("replacement.tmp")
            with original(replacement, "xb") as writer:
                writer.write(content)
            os.utime(replacement, ns=(initial.st_atime_ns, initial.st_mtime_ns))
            os.replace(replacement, target)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", open_file)
    with pytest.raises(ValueError, match="identity"):
        verify_launcher_assistant_payload(package_fixture[-1], **kwargs)
    assert changed


@pytest.mark.windows
def test_ordinary_build_copy_has_the_same_growth_bound(package_fixture, monkeypatch):
    source = package_fixture[0] / "agent.py"
    initial_size = source.stat().st_size
    def grow(target, original):
        with original(target, "ab") as writer:
            writer.write(b"changed during ordinary build" * 1000)
    observed = _change_during_legacy_read(monkeypatch, source, grow)
    with pytest.raises(ValueError, match="grew|changed"):
        _build(package_fixture)
    assert observed["changed"]
    assert observed["bytes"] <= initial_size + 1
    assert not (package_fixture[-1] / "manifest.json").exists()


@pytest.mark.windows
def test_manifest_seals_the_build_commit_of_the_packaged_checkout(package_fixture):
    from scripts.build_assistant_runtime import manifest_build_commit

    sha = "b" * 40
    (package_fixture[0] / ".git").mkdir()
    (package_fixture[0] / ".git" / "HEAD").write_text(sha + "\n", encoding="utf-8")
    manifest = _build(package_fixture)["manifest"]
    assert manifest["buildCommit"] == sha
    assert manifest_build_commit(manifest) == sha


@pytest.mark.windows
def test_manifest_build_commit_is_empty_without_git_and_helper_rejects_garbage(package_fixture):
    from scripts.build_assistant_runtime import manifest_build_commit

    manifest = _build(package_fixture)["manifest"]
    assert manifest["buildCommit"] == "" and manifest_build_commit(manifest) == ""
    assert manifest_build_commit({"buildCommit": "not-a-sha"}) == ""
    assert manifest_build_commit({"buildCommit": "c" * 64}) == "c" * 64
    assert manifest_build_commit({}) == "" and manifest_build_commit(None) == ""


@pytest.mark.windows
def test_manifest_seals_a_worktree_style_gitdir_pointer_head(package_fixture):
    from scripts.build_assistant_runtime import manifest_build_commit

    sha = "a" * 64
    linked = package_fixture[3].parent / "linked-git"
    linked.mkdir(parents=True, exist_ok=True)
    (linked / "HEAD").write_text(sha + "\n", encoding="utf-8")
    (package_fixture[0] / ".git").write_text(f"gitdir: {linked}\n", encoding="utf-8")
    manifest = _build(package_fixture)["manifest"]
    assert manifest["buildCommit"] == sha
    assert manifest_build_commit(manifest) == sha


@pytest.mark.windows
def test_manifest_seals_a_ref_style_head(package_fixture):
    sha = "c" * 40
    git_dir = package_fixture[3].parent / "ref-git"
    (git_dir / "refs" / "heads").mkdir(parents=True, exist_ok=True)
    (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (git_dir / "refs" / "heads" / "main").write_text(sha + "\n", encoding="utf-8")
    (package_fixture[0] / ".git").write_text(f"gitdir: {git_dir}\n", encoding="utf-8")
    manifest = _build(package_fixture)["manifest"]
    assert manifest["buildCommit"] == sha


def test_source_content_sha256_matches_source_selection_and_tracks_new_files(package_fixture, tmp_path):
    import time

    from core.infrastructure.source_digest_cache import SourceDigestCache
    from scripts import build_assistant_runtime as builder

    project = package_fixture[0]
    cache_path = tmp_path / "runtime" / "launcher" / "source-digest-cache.json"
    cache = SourceDigestCache(cache_path, clock=lambda: time.time_ns() + 10**12)
    trusted = builder._trusted_root(project)

    def expected_digest() -> str:
        entries = []
        for path in builder._source_files(trusted):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            entries.append(
                {
                    "path": "source/" + path.relative_to(trusted).as_posix(),
                    "size": path.stat().st_size,
                    "sha256": digest,
                }
            )
        return builder._content_hash(entries, "source/")

    digest = builder.source_content_sha256(project, cache=cache)
    assert digest == expected_digest()
    file_count = len(builder._source_files(trusted))
    assert cache.misses == file_count
    assert builder.source_content_sha256(project, cache=cache) == digest
    assert cache.hits == file_count
    assert builder.source_content_sha256(project, cache=cache, full=True) == digest
    assert cache.forced_rehashes == file_count

    _write(project, "core/new_module.py", b"new = True\n")
    new_digest = builder.source_content_sha256(project, cache=cache)
    assert new_digest != digest
    assert new_digest == expected_digest()
    (project / "core/new_module.py").unlink()
    assert builder.source_content_sha256(project, cache=cache) == digest


def test_source_content_sha256_full_bypasses_same_size_mtime_cache_entry(package_fixture, tmp_path):
    import os
    import time

    from core.infrastructure.source_digest_cache import SourceDigestCache
    from scripts import build_assistant_runtime as builder

    project = package_fixture[0]
    source = _write(project, "core/same_size.py", b"aaaa")
    original = source.stat()
    cache = SourceDigestCache(
        tmp_path / "cache.json",
        clock=lambda: time.time_ns() + 10**12,
    )
    cached_digest = builder.source_content_sha256(project, cache=cache)
    source.write_bytes(b"bbbb")
    os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))

    assert builder.source_content_sha256(project, cache=cache) == cached_digest
    forced_digest = builder.source_content_sha256(project, cache=cache, full=True)
    assert forced_digest != cached_digest
