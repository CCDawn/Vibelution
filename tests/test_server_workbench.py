"""Native project discovery and SDK must agree on the running release."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.infrastructure import server_workbench as sw
from core.infrastructure.branch_workspace import _runtime_observation
from core.assistant_runtime.local_project_client import LocalAssistantBackendClient


@pytest.fixture
def service(tmp_path, monkeypatch):
    import vibelution_storage

    home = tmp_path / ".local/share/vibelution-server"
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(sw.sys, "platform", "linux")
    root = home / "releases/vibe-aaaaaaaaa"
    root.mkdir(parents=True)
    config = home / "operator/server.toml"
    config.parent.mkdir()
    config.touch()
    (home / "runtime.env").write_text(
        f"VIBELUTION_CONFIG_PATH={config}\nVIBELUTION_PROJECTS_HOME={home}/projects\n"
        f"VIBELUTION_DATA_HOME={home}/state/data\n")
    monkeypatch.setattr(sw.subprocess, "check_output", lambda *args, **kw: b"61")
    conn = SimpleNamespace(status="LISTEN", laddr=("127.0.0.1", 8080))
    proc = SimpleNamespace(cwd=lambda: str(root), create_time=lambda: 234,
        cmdline=lambda: ["python", "scripts/web_workbench.py", "--host", "127.0.0.1", "--port", "8080"],
        net_connections=lambda kind: [conn])
    monkeypatch.setattr(sw.psutil, "Process", lambda pid: proc)
    monkeypatch.setattr(vibelution_storage, "resolve_project_storage_paths",
                        lambda *a, **kw: SimpleNamespace(runtime=home))
    marker = home / "running-code-fingerprint.json"
    marker.write_text(json.dumps(dict(projectRoot=str(root), pid=61, createTime=234, runningHead="a"*40)))
    return root, marker, conn


def test_live_service_has_one_native_route(service):
    root, _, _ = service
    assert _runtime_observation(root)["pids"]["backend"] == 61
    assert LocalAssistantBackendClient._runtime_descriptor(SimpleNamespace(project_root=root)) == {
        "baseUrl": "http://127.0.0.1:8080", "runtimeSourceRevision": "a"*40}


@pytest.mark.parametrize("key,value", [("pid", 76), ("createTime", 0), ("runningHead", "b"*40),
                                       ("projectRoot", "/another")])
def test_stale_fingerprint(service, key, value):
    root, marker, _ = service
    marker.write_text(json.dumps({**json.loads(marker.read_text()), key: value}))
    assert sw.server_workbench(root) is None


def test_other_listener_and_unrelated_checkout(service):
    root, _, conn = service
    conn.laddr = ("127.0.0.1", 8099)
    assert sw.server_workbench(root) is None
    assert sw.server_workbench(root.parent) is None


def test_readback_uses_verified_instance_only(tmp_path, monkeypatch):
    import vibelution_storage
    from core.web.services.external_management.storage import management_home
    root = tmp_path / "repo"
    target = tmp_path / "projects/runtime"
    active = SimpleNamespace(project_root=root, data=tmp_path / "state/data", runtime=target)
    monkeypatch.setattr(sw, "server_workbench", lambda _: SimpleNamespace(home=tmp_path))
    monkeypatch.setattr(vibelution_storage, "resolve_project_storage_paths",
                        lambda root, projects_home=None: SimpleNamespace(
                            runtime=target if projects_home else tmp_path / "other"))
    assert management_home(root, active_paths=active) == target / "external_management"
    active.runtime = tmp_path / "wrong"
    with pytest.raises(ValueError):
        management_home(root, active_paths=active)
