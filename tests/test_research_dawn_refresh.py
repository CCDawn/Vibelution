"""Isolated fake-driver tests for scripts/research_dawn_refresh.py."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
from pathlib import Path

from scripts import research_dawn_refresh as refresh_mod

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "research_dawn_refresh.py"

FAKE_DRIVER = r'''#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent


def read_json(name, default):
    path = BASE / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def current():
    path = BASE / "current.txt"
    return path.read_text(encoding="utf-8").strip() if path.exists() else ""


def set_current(value):
    (BASE / "current.txt").write_text(str(value) + "\n", encoding="utf-8")


verb = sys.argv[1] if len(sys.argv) > 1 else ""
args = sys.argv[2:]
with (BASE / "calls.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps([verb, *args]) + "\n")
cfg = read_json("config.json", {})
beh = cfg.get("behaviors", {}).get(verb, {})
if isinstance(beh, int):
    beh = {"exit": beh}
if beh.get("unlink_self"):
    Path(__file__).unlink()
if "write_current" in beh:
    set_current(beh["write_current"])
if "set_main" in beh:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(
        ["git", "--no-optional-locks", "-C", cfg["repo"], "update-ref", "refs/heads/main", beh["set_main"]],
        env=env,
        check=True,
    )
if beh.get("sleep"):
    time.sleep(float(beh["sleep"]))
if verb == "current":
    print(current())
    raise SystemExit(int(beh.get("exit", 0)))
if verb == "health":
    default_code = cfg.get("health_exit", {}).get(args[0] if args else "", 0)
    raise SystemExit(int(beh.get("exit", default_code)))
code = int(beh.get("exit", 0))
if (
    code == 0
    and verb in {"activate", "rollback"}
    and args
    and not beh.get("no_switch")
    and "write_current" not in beh
):
    set_current(args[0])
raise SystemExit(code)
'''


def _clean_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def _git_env() -> dict[str, str]:
    env = _clean_env()
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    return env


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=repo,
        env=_git_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.strip()


def _commit(repo: Path, content: str) -> str:
    (repo / "state.txt").write_text(content + "\n", encoding="utf-8")
    _git(repo, "add", "state.txt")
    _git(repo, "commit", "-m", content)
    return _git(repo, "rev-parse", "refs/heads/main")


def _make_repo(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(repo, "config", "user.name", "Refresh Test")
    _git(repo, "config", "user.email", "refresh@example.invalid")
    _git(repo, "config", "commit.gpgSign", "false")
    old = _commit(repo, "old")
    target = _commit(repo, "target")
    return repo, old, target


def _make_driver(
    tmp_path: Path,
    repo: Path,
    current: str,
    *,
    behaviors: dict | None = None,
    health_exit: dict | None = None,
) -> Path:
    driver_dir = tmp_path / "driver"
    driver_dir.mkdir()
    driver = driver_dir / "fake-driver.py"
    driver.write_text(FAKE_DRIVER, encoding="utf-8")
    driver.chmod(0o755)
    (driver_dir / "current.txt").write_text(current + "\n", encoding="utf-8")
    config = {
        "repo": str(repo),
        "behaviors": behaviors or {},
        "health_exit": health_exit or {},
    }
    (driver_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")
    return driver


def _configure(
    driver: Path,
    *,
    behaviors: dict | None = None,
    health_exit: dict | None = None,
) -> None:
    config_path = driver.parent / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if behaviors is not None:
        config["behaviors"] = behaviors
    if health_exit is not None:
        config["health_exit"] = health_exit
    config_path.write_text(json.dumps(config), encoding="utf-8")


def _calls(driver: Path) -> list[list[str]]:
    path = driver.parent / "calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _state(state_dir: Path) -> dict:
    return json.loads((state_dir / "state.json").read_text(encoding="utf-8"))


def _cli(repo: Path, state_dir: Path, driver: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            str(SCRIPT),
            "--repo",
            str(repo),
            "--state",
            str(state_dir),
            "--driver",
            str(driver),
        ],
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )


def test_local_main_ref_ignores_dirty_worktree_when_up_to_date(tmp_path):
    repo, _old, target = _make_repo(tmp_path)
    dirty = "uncommitted worktree content\n"
    (repo / "state.txt").write_text(dirty, encoding="utf-8")
    driver = _make_driver(tmp_path, repo, target)
    state_dir = tmp_path / "state"

    result = refresh_mod.refresh(repo, state_dir, driver)

    assert result["ok"] is True
    assert result["status"] == "up_to_date"
    assert result["main"] == target
    assert result["running"] == target
    assert _calls(driver) == [["current"]]
    assert _state(state_dir) == {
        "blocked": {},
        "pending": None,
        "schemaVersion": 1,
        "staged": [],
    }
    assert (repo / "state.txt").read_text(encoding="utf-8") == dirty


def test_cli_activates_committed_main_with_driver_sequence(tmp_path):
    assert os.access(SCRIPT, os.X_OK)
    repo, old, target = _make_repo(tmp_path)
    (repo / "state.txt").write_text("dirty again\n", encoding="utf-8")
    driver = _make_driver(tmp_path, repo, old)
    state_dir = tmp_path / "state"

    completed = _cli(repo, state_dir, driver)

    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is True
    assert payload["status"] == "activated"
    assert payload["main"] == target
    assert payload["running"] == target
    assert payload["target"] == target
    assert payload["old"] == old
    assert _calls(driver) == [
        ["current"],
        ["stage", target],
        ["idle"],
        ["current"],
        ["activate", target],
        ["health", target],
    ]
    state = _state(state_dir)
    assert state["staged"] == [target]
    assert state["blocked"] == {}
    assert state["pending"] is None


def test_cli_returns_json_for_invalid_arguments_and_paths(tmp_path):
    repo, _old, _target = _make_repo(tmp_path)
    driver = tmp_path / "not-executable"
    driver.write_text("#!/bin/sh\n", encoding="utf-8")
    driver.chmod(0o644)
    state_dir = tmp_path / "state"
    cases = [
        ([str(SCRIPT)], "invalid_arguments", 2),
        (
            [str(SCRIPT), "--repo", "relative", "--state", str(state_dir), "--driver", str(driver)],
            "invalid_repo",
            2,
        ),
        (
            [str(SCRIPT), "--repo", str(repo), "--state", str(state_dir), "--driver", str(driver)],
            "invalid_driver",
            2,
        ),
    ]
    for argv, error, expected_code in cases:
        completed = subprocess.run(
            argv,
            env=_clean_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == expected_code
        payload = json.loads(completed.stdout)
        assert payload["ok"] is False
        assert payload["status"] == "error"
        assert payload["error"] == error


def test_passed_stage_is_reused_when_idle_defers_switch(tmp_path):
    repo, old, target = _make_repo(tmp_path)
    driver = _make_driver(tmp_path, repo, old, behaviors={"idle": {"exit": 1}})
    state_dir = tmp_path / "state"

    first = refresh_mod.refresh(repo, state_dir, driver)

    assert first["ok"] is True
    assert first["status"] == "idle"
    assert first["idleCode"] == 1
    assert _calls(driver) == [["current"], ["stage", target], ["idle"]]
    assert _state(state_dir)["staged"] == [target]

    _configure(driver, behaviors={})
    second = refresh_mod.refresh(repo, state_dir, driver)

    assert second["ok"] is True
    assert second["status"] == "activated"
    calls = _calls(driver)
    assert calls == [
        ["current"],
        ["stage", target],
        ["idle"],
        ["current"],
        ["idle"],
        ["current"],
        ["activate", target],
        ["health", target],
    ]
    assert calls.count(["stage", target]) == 1
    assert calls.count(["activate", target]) == 1


def test_main_change_during_idle_prevents_activation_and_tracks_new_target(tmp_path):
    repo, old, target = _make_repo(tmp_path)
    newer = _commit(repo, "newer")
    _git(repo, "update-ref", "refs/heads/main", target)
    driver = _make_driver(tmp_path, repo, old, behaviors={"idle": {"set_main": newer}})
    state_dir = tmp_path / "state"

    first = refresh_mod.refresh(repo, state_dir, driver)

    assert first["ok"] is True
    assert first["status"] == "main_changed"
    assert first["main"] == newer
    assert _calls(driver) == [["current"], ["stage", target], ["idle"], ["current"]]
    assert not any(call[0] == "activate" for call in _calls(driver))

    _configure(driver, behaviors={})
    second = refresh_mod.refresh(repo, state_dir, driver)

    assert second["ok"] is True
    assert second["status"] == "activated"
    assert second["running"] == newer
    calls = _calls(driver)
    assert calls.count(["stage", target]) == 1
    assert calls.count(["stage", newer]) == 1
    assert calls.count(["activate", newer]) == 1


def test_running_change_during_idle_prevents_activation(tmp_path):
    repo, old, target = _make_repo(tmp_path)
    driver = _make_driver(
        tmp_path,
        repo,
        old,
        behaviors={"idle": {"write_current": "other-version"}},
    )
    state_dir = tmp_path / "state"

    result = refresh_mod.refresh(repo, state_dir, driver)

    assert result["ok"] is True
    assert result["status"] == "running_changed"
    assert result["running"] == "other-version"
    assert result["previousRunning"] == old
    assert _calls(driver) == [["current"], ["stage", target], ["idle"], ["current"]]


def test_health_failure_rolls_back_and_blocks_retry(tmp_path):
    repo, old, target = _make_repo(tmp_path)
    driver = _make_driver(tmp_path, repo, old, health_exit={target: 1})
    state_dir = tmp_path / "state"

    first = refresh_mod.refresh(repo, state_dir, driver)

    assert first["ok"] is False
    assert first["status"] == "rolled_back"
    assert first["target"] == target
    assert first["old"] == old
    assert first["rollback"] == "ok"
    assert first["health"] == "ok"
    assert _calls(driver) == [
        ["current"],
        ["stage", target],
        ["idle"],
        ["current"],
        ["activate", target],
        ["health", target],
        ["rollback", old],
        ["health", old],
    ]
    state = _state(state_dir)
    assert state["pending"] is None
    assert state["blocked"] == {target: "health_failed"}

    _configure(driver, health_exit={})
    before = len(_calls(driver))
    second = refresh_mod.refresh(repo, state_dir, driver)

    assert second["ok"] is False
    assert second["status"] == "blocked"
    assert second["reason"] == "health_failed"
    assert _calls(driver)[before:] == [["current"]]


def test_activate_nonzero_rolls_back_and_blocks(tmp_path):
    repo, old, target = _make_repo(tmp_path)
    driver = _make_driver(tmp_path, repo, old, behaviors={"activate": {"exit": 1}})
    state_dir = tmp_path / "state"

    result = refresh_mod.refresh(repo, state_dir, driver)

    assert result["status"] == "rolled_back"
    assert result["ok"] is False
    assert result["reason"] == "activate_failed"
    assert _calls(driver) == [
        ["current"],
        ["stage", target],
        ["idle"],
        ["current"],
        ["activate", target],
        ["rollback", old],
        ["health", old],
    ]
    assert _state(state_dir)["blocked"] == {target: "activate_failed"}


def test_rollback_timeout_records_pending_and_recovers_after_verifying_current(
    tmp_path, monkeypatch
):
    monkeypatch.setitem(refresh_mod.TIMEOUTS, "rollback", 0.05)
    repo, old, target = _make_repo(tmp_path)
    driver = _make_driver(
        tmp_path,
        repo,
        old,
        behaviors={"rollback": {"sleep": 30}},
        health_exit={target: 1, old: 1},
    )
    state_dir = tmp_path / "state"

    first = refresh_mod.refresh(repo, state_dir, driver)

    assert first["ok"] is False
    assert first["status"] == "rollback_failed"
    state = _state(state_dir)
    assert state["pending"]["action"] == "rollback"
    assert state["pending"]["outcome"]["rollback"] == "timeout"
    assert state["blocked"] == {target: "health_failed"}
    assert _calls(driver) == [
        ["current"],
        ["stage", target],
        ["idle"],
        ["current"],
        ["activate", target],
        ["health", target],
        ["rollback", old],
        ["health", old],
    ]

    monkeypatch.setitem(refresh_mod.TIMEOUTS, "rollback", 120.0)
    _configure(driver, behaviors={}, health_exit={})
    before = len(_calls(driver))
    second = refresh_mod.refresh(repo, state_dir, driver)

    assert second["ok"] is False
    assert second["status"] == "rolled_back"
    assert _calls(driver)[before:] == [["current"], ["rollback", old], ["health", old]]
    state = _state(state_dir)
    assert state["pending"] is None
    assert state["blocked"] == {target: "activation_failed"}

    before = len(_calls(driver))
    third = refresh_mod.refresh(repo, state_dir, driver)
    assert third["status"] == "blocked"
    assert _calls(driver)[before:] == [["current"]]


def test_stage_timeout_blocks_same_version_without_replay(tmp_path, monkeypatch):
    monkeypatch.setitem(refresh_mod.TIMEOUTS, "stage", 0.05)
    repo, old, target = _make_repo(tmp_path)
    driver = _make_driver(tmp_path, repo, old, behaviors={"stage": {"sleep": 30}})
    state_dir = tmp_path / "state"

    first = refresh_mod.refresh(repo, state_dir, driver)

    assert first["ok"] is False
    assert first["status"] == "stage_uncertain"
    assert first["reason"] == "stage_timeout"
    assert _state(state_dir)["blocked"] == {target: "stage_timeout"}
    assert _state(state_dir)["pending"] is None
    assert _calls(driver) == [["current"], ["stage", target]]

    monkeypatch.setitem(refresh_mod.TIMEOUTS, "stage", 900.0)
    _configure(driver, behaviors={})
    before = len(_calls(driver))
    second = refresh_mod.refresh(repo, state_dir, driver)

    assert second["ok"] is False
    assert second["status"] == "blocked"
    assert _calls(driver)[before:] == [["current"]]


def test_driver_disconnect_is_recorded_and_not_replayed(tmp_path):
    repo, old, target = _make_repo(tmp_path)
    driver = _make_driver(
        tmp_path,
        repo,
        old,
        behaviors={"current": {"unlink_self": True}},
    )
    state_dir = tmp_path / "state"

    first = refresh_mod.refresh(repo, state_dir, driver)

    assert first["ok"] is False
    assert first["status"] == "stage_uncertain"
    assert first["reason"] == "stage_disconnected"
    assert _state(state_dir)["blocked"] == {target: "stage_disconnected"}
    assert _state(state_dir)["pending"] is None
    assert _calls(driver) == [["current"]]

    driver.write_text(FAKE_DRIVER, encoding="utf-8")
    driver.chmod(0o755)
    _configure(driver, behaviors={})
    before = len(_calls(driver))
    second = refresh_mod.refresh(repo, state_dir, driver)

    assert second["status"] == "blocked"
    assert _calls(driver)[before:] == [["current"]]


def test_activate_timeout_reconciles_switched_target_without_replay(tmp_path, monkeypatch):
    monkeypatch.setitem(refresh_mod.TIMEOUTS, "activate", 0.05)
    repo, old, target = _make_repo(tmp_path)
    driver = _make_driver(
        tmp_path,
        repo,
        old,
        behaviors={"activate": {"sleep": 30, "write_current": target}},
    )
    state_dir = tmp_path / "state"

    first = refresh_mod.refresh(repo, state_dir, driver)

    assert first["ok"] is False
    assert first["status"] == "activation_uncertain"
    state = _state(state_dir)
    assert state["pending"]["action"] == "activate"
    assert state["pending"]["outcome"] == "timeout"
    assert _calls(driver)[-1] == ["activate", target]
    assert _calls(driver).count(["activate", target]) == 1

    monkeypatch.setitem(refresh_mod.TIMEOUTS, "activate", 120.0)
    _configure(driver, behaviors={})
    before = len(_calls(driver))
    second = refresh_mod.refresh(repo, state_dir, driver)

    assert second["ok"] is True
    assert second["status"] == "recovered_active"
    assert second["running"] == target
    assert _state(state_dir)["pending"] is None
    assert _state(state_dir)["staged"] == [target]
    assert _calls(driver)[before:] == [["current"], ["health", target]]
    assert _calls(driver).count(["activate", target]) == 1


def test_activate_timeout_without_switch_blocks_after_reconcile(tmp_path, monkeypatch):
    monkeypatch.setitem(refresh_mod.TIMEOUTS, "activate", 0.05)
    repo, old, target = _make_repo(tmp_path)
    driver = _make_driver(tmp_path, repo, old, behaviors={"activate": {"sleep": 30}})
    state_dir = tmp_path / "state"

    first = refresh_mod.refresh(repo, state_dir, driver)

    assert first["status"] == "activation_uncertain"
    assert _state(state_dir)["pending"]["outcome"] == "timeout"

    monkeypatch.setitem(refresh_mod.TIMEOUTS, "activate", 120.0)
    _configure(driver, behaviors={})
    before = len(_calls(driver))
    second = refresh_mod.refresh(repo, state_dir, driver)

    assert second["ok"] is False
    assert second["status"] == "blocked"
    assert second["reason"] == "activation_interrupted"
    assert _state(state_dir)["pending"] is None
    assert _state(state_dir)["blocked"] == {target: "activation_interrupted"}
    assert _calls(driver)[before:] == [["current"], ["health", old]]
    assert _calls(driver).count(["activate", target]) == 1


def test_idle_timeout_returns_error_without_activation_and_reuses_stage(tmp_path, monkeypatch):
    monkeypatch.setitem(refresh_mod.TIMEOUTS, "idle", 0.05)
    repo, old, target = _make_repo(tmp_path)
    driver = _make_driver(tmp_path, repo, old, behaviors={"idle": {"sleep": 30}})
    state_dir = tmp_path / "state"

    first = refresh_mod.refresh(repo, state_dir, driver)

    assert first["ok"] is False
    assert first["status"] == "idle_error"
    assert first["reason"] == "idle_timeout"
    assert not any(call[0] == "activate" for call in _calls(driver))
    assert _state(state_dir)["staged"] == [target]

    monkeypatch.setitem(refresh_mod.TIMEOUTS, "idle", 30.0)
    _configure(driver, behaviors={})
    second = refresh_mod.refresh(repo, state_dir, driver)

    assert second["status"] == "activated"
    assert _calls(driver).count(["stage", target]) == 1


def test_lock_contention_returns_busy_without_driver_call(tmp_path):
    repo, old, _target = _make_repo(tmp_path)
    driver = _make_driver(tmp_path, repo, old)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    with (state_dir / "refresh.lock").open("a+b") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = refresh_mod.refresh(repo, state_dir, driver)

    assert result["ok"] is True
    assert result["status"] == "busy"
    assert _calls(driver) == []


def test_corrupt_state_returns_json_error_without_driver_call(tmp_path, capsys):
    repo, old, _target = _make_repo(tmp_path)
    driver = _make_driver(tmp_path, repo, old)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "state.json").write_text("{broken", encoding="utf-8")

    code = refresh_mod.main(
        [
            "--repo",
            str(repo),
            "--state",
            str(state_dir),
            "--driver",
            str(driver),
        ]
    )
    output = capsys.readouterr().out
    payload = json.loads(output)

    assert code == 1
    assert payload["ok"] is False
    assert payload["status"] == "error"
    assert payload["error"] == "state_invalid"
    assert _calls(driver) == []


def test_scheduler_has_no_shell_or_remote_git_operations():
    source = SCRIPT.read_text(encoding="utf-8")
    assert "shell=True" not in source
    assert "fetch" not in source.lower()
    assert "push" not in source.lower()
    assert '"rev-parse"' in source
    assert '"refs/heads/main^{commit}"' in source
