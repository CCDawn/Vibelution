"""Valen-Team 0.6.6 private MCP contract and optional upstream process test."""
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import tempfile

import pytest

from core.web.services import open_skydive as sky
from core.web.services.personal_assistant_computer_driver import ComputerBlocked

IMAGE = {"type": "image", "mimeType": "image/png",
         "data": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="}


def receipt(data, *blocks):
    return {"content": [*blocks, {"type": "text", "text": json.dumps(data)}]}


@pytest.mark.parametrize("source,scope,paused", [
    ("native", "full-screen", False), ("bridge", "desktop-shared", True),
    ("input", "supplied-image", False), ("bridge", "desktop-shared", None)])
def test_rejects_unshared_or_paused_frame_before_model(source, scope, paused):
    result = receipt(dict(source=source, captureScope=scope, privacy=dict(paused=paused)), IMAGE)
    with pytest.raises(ComputerBlocked):
        sky.decode("skydive_observe", result)


def test_rejects_dry_run_empty_duplicate_or_error_receipts():
    for result in [receipt({"mode": "dry-run", "count": 1}), receipt({"mode": "live", "count": 0}),
                   receipt({"mode": "live", "count": True}), {"content": []},
                   dict(receipt({"mode": "live", "count": 1}), isError=True)]:
        with pytest.raises(ComputerBlocked):
            sky.decode("skydive_mark", result)
    with pytest.raises(ComputerBlocked):
        sky.decode("skydive_stop", receipt({"mode": "live", "stopped": False}))


def test_skydive_only_accepts_visual_actions_and_normalized_coordinates():
    assert sky.request("skydive_arrow", 10, 50, 200, 1000) == (
        "skydive_annotate", {"actions": [dict(name="arrow", x=10, y=50, x2=200, y2=1000)]})
    for args in [("skydive_act",), ("skydive_decide",), ("skydive_mark", True, 5),
                 ("skydive_mark", 1, 1001), ("skydive_arrow", 1, 2, None, 3)]:
        with pytest.raises(ComputerBlocked):
            sky.request(*args)


def test_subprocess_is_private_and_does_not_inherit_provider_or_transport_options(monkeypatch, tmp_path):
    for key in ("SKYDIVE_MCP_PORT", "SKYDIVE_MCP_DIR", "NODE_OPTIONS", "VALEN_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(key, "do-not-inherit")
    client = sky.OpenSkydiveClient(tmp_path / "Open Skydive.exe")
    command, env = client.launch_spec()
    assert command == [str(tmp_path / "Open Skydive.exe"), "--skydive-mcp"]
    assert env["SKYDIVE_MCP_PRIVATE"] == env["SKYDIVE_MCP_BRIDGE_ONLY"] == "1"
    assert "do-not-inherit" not in env.values()


@pytest.mark.skipif(not os.getenv("VIBELUTION_SKYDIVE_TEST_SOURCE") or os.name != "posix",
                    reason="requires opt-in upstream checkout and Node on msa2")
def test_upstream_private_ipc_with_synthetic_frame_and_disconnect(monkeypatch):
    source = Path(os.environ["VIBELUTION_SKYDIVE_TEST_SOURCE"]).resolve()
    node = shutil.which("node")
    assert node and (source / "desktop/mcp.mjs").is_file()
    with tempfile.TemporaryDirectory(prefix="vsky-") as home:
        monkeypatch.setenv("HOME", home)
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        monkeypatch.setenv("VIBELUTION_OPEN_SKYDIVE", str(source / "desktop/mcp.mjs"))
        def call(action, *args):
            with sky.SkydiveConnection(lambda: "") as connection:
                return connection.perform(action, *args)
        with pytest.raises(ComputerBlocked):
            call("skydive_observe")
        script = """
          import { createPrivateBridgeController } from './desktop/private-bridge.mjs'
          const controller = createPrivateBridgeController({handlers:{
            observe: () => ({image:'data:image/png;base64,' + process.argv[1], privacy:{paused:false, revision:1}}),
            annotate: a => console.log(a.name), stop: () => console.log('stop'),
            act: () => { throw Error('no input') },
          }})
          await controller.setDiscovery(true)
          console.log('ready')
          process.stdin.once('data', async () => { await controller.close(); process.exit(0) })
        """
        with subprocess.Popen([node, "--input-type=module", "-e", script, IMAGE["data"]],
                              cwd=source, env={"HOME": home, "PATH": os.environ["PATH"]},
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as bridge:
            try:
                assert select.select([bridge.stdout], [], [], 10)[0], "Private bridge did not start"
                assert bridge.stdout.readline().strip() == "ready"
                assert call("skydive_observe") == [IMAGE]
                assert call("skydive_mark", 1, 2) == []
                assert call("skydive_arrow", 1, 2, 3, 4) == []
                assert call("skydive_clear") == []
                assert call("skydive_stop") == []
                output, _ = bridge.communicate("stop\n", timeout=8)
                assert output.splitlines() == ["mark", "arrow", "clear", "stop"]
            finally:
                if bridge.poll() is None:
                    bridge.kill()
        with pytest.raises(ComputerBlocked):
            call("skydive_observe")
