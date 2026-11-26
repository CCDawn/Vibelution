"""Periodic frontend auto-switch: at-most-once per pair, refusal backoff, startup grace.

The loop body (``auto_switch_once``) is driven with a fake app and temporary
directories; the safe-switch path additionally exercises the real
``switch_frontend_to_active_release`` chain against a real git repository and
published release directories (same harness family as
``tests/test_frontend_switch.py``).  No real product process is touched.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI

from core.web.services import code_freshness, frontend_auto_switch


@pytest.fixture(autouse=True)
def _reset_caches() -> None:
    code_freshness.reset_freshness_caches_for_tests()
    yield
    code_freshness.reset_freshness_caches_for_tests()


@pytest.fixture(autouse=True)
def _isolate_git_env(monkeypatch):
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(f"git {args} failed: {result.stderr or result.stdout}")
    return result.stdout.strip()


def _write_release(path: Path, *, build_key: str, built_from: str, asset_name: str, asset_body: str) -> None:
    (path / "assets").mkdir(parents=True, exist_ok=True)
    (path / "assets" / asset_name).write_text(asset_body, encoding="utf-8")
    (path / "index.html").write_text(
        f'<!doctype html><html><head><script src="/assets/{asset_name}"></script></head>'
        f"<body>build {build_key}</body></html>\n",
        encoding="utf-8",
    )
    (path / ".vibelution-build.json").write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "buildKey": build_key,
                "builtFromCommit": built_from,
                "sourceCommit": built_from,
                "frontendTree": f"tree-{build_key}",
                "publishedAt": 1.0,
            }
        ),
        encoding="utf-8",
    )


def _make_repo_with_releases(tmp_path: Path, *, backend_change: bool = False) -> tuple[Path, str, str, str, str]:
    root = tmp_path / "checkout"
    root.mkdir()
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "switch@example.local")
    _git(root, "config", "user.name", "Switch Test")
    (root / ".gitignore").write_text(".runtime/\nweb/.vibelution-builds/\n", encoding="utf-8")
    (root / "core" / "web").mkdir(parents=True)
    (root / "core" / "web" / "svc.py").write_text("print('base')\n", encoding="utf-8")
    (root / "web" / "src").mkdir(parents=True)
    (root / "web" / "src" / "main.ts").write_text("export const a = 1;\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "base")
    base = _git(root, "rev-parse", "HEAD")

    if backend_change:
        (root / "core" / "web" / "svc.py").write_text("print('changed')\n", encoding="utf-8")
    (root / "web" / "src" / "main.ts").write_text("export const a = 2;\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "frontend build inputs")
    frontend_commit = _git(root, "rev-parse", "HEAD")

    releases = root / "web" / ".vibelution-builds"
    _write_release(releases / "release-old", build_key="key-old", built_from=base, asset_name="old.js", asset_body="old-bundle")
    _write_release(releases / "release-new", build_key="key-new", built_from=frontend_commit, asset_name="new.js", asset_body="new-bundle")
    return root, base, frontend_commit, "release-old", "release-new"


def _write_fingerprint(root: Path, *, head: str, release: str, build_key: str, built_from: str) -> None:
    path = code_freshness.running_code_fingerprint_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "projectRoot": str(root),
                "runningHead": head,
                "runningBranch": "main",
                "dirty": False,
                "dirtyTreeDigest": hashlib.sha256(b"").hexdigest(),
                "pid": 1234,
                "createTime": 1000.0,
                "executable": "python.exe",
                "servingFrontendBuildKey": build_key,
                "servingFrontendRelease": release,
                "servingFrontendDist": str(root / "web" / ".vibelution-builds" / release),
                "servingFrontendBuiltFromCommit": built_from,
                "startedAt": "2026-01-01T00:00:00+00:00",
                "source": "test",
            }
        ),
        encoding="utf-8",
    )


def _set_active_pointer(root: Path, release: str, build_key: str) -> None:
    pointer_path = root / "web" / ".vibelution-builds" / "active.json"
    pointer_path.write_text(
        json.dumps({"schemaVersion": 2, "release": release, "buildKey": build_key}),
        encoding="utf-8",
    )


def _make_app(root: Path, base: str, release_old: str) -> FastAPI:
    app = FastAPI()
    release_old_dir = root / "web" / ".vibelution-builds" / release_old
    app.state.serving_metadata = {
        "schemaVersion": 1,
        "apiContractVersion": "v1",
        "frontend": {
            "schemaVersion": 1,
            "buildKey": "key-old",
            "release": release_old,
            "dist": str(release_old_dir),
            "builtFromCommit": base,
            "source": "release",
            "fallbackReason": "",
        },
        "backend": {
            "schemaVersion": 1,
            "head": base,
            "dirty": False,
            "dirtyTreeDigest": hashlib.sha256(b"").hexdigest(),
            "pid": 1234,
            "createTime": 1000.0,
            "executable": "python.exe",
            "startedAt": "2026-01-01T00:00:00+00:00",
        },
    }
    app.state.serving_frontend_dist = str(release_old_dir)
    return app


class _FakeClock:
    """Deterministic monotonic clock advancing by a fixed step per read."""

    def __init__(self, step: float = 0.0) -> None:
        self.value = 1000.0
        self.step = step

    def __call__(self) -> float:
        self.value += self.step
        return self.value


# --- auto_switch_once against the real switch chain ---------------------------


def test_auto_switch_switches_once_when_safe(tmp_path: Path) -> None:
    root, base, frontend_commit, release_old, release_new = _make_repo_with_releases(tmp_path)
    _write_fingerprint(root, head=base, release=release_old, build_key="key-old", built_from=base)
    _set_active_pointer(root, release_new, "key-new")
    app = _make_app(root, base, release_old)
    state = frontend_auto_switch.FrontendAutoSwitchState()
    scene_events: list[dict] = []

    def capture_event(*args, **kwargs):
        scene_events.append({"args": args, "fields": kwargs.get("fields")})
        return {}

    import core.web.services.runtime_scene.record as scene_record

    original = scene_record.record_runtime_scene_event_quietly
    scene_record.record_runtime_scene_event_quietly = capture_event
    try:
        first = frontend_auto_switch.auto_switch_once(app=app, project_root=root, state=state)
    finally:
        scene_record.record_runtime_scene_event_quietly = original

    assert first["status"] == frontend_auto_switch.PASS_STATUS_SWITCH
    assert first["switch"]["status"] == "switched"
    assert first["switchedFrom"] == release_old
    # The serving identity moved: a second pass sees serving == active.
    assert app.state.serving_metadata["frontend"]["release"] == release_new
    second = frontend_auto_switch.auto_switch_once(app=app, project_root=root, state=state)
    assert second["status"] == frontend_auto_switch.PASS_STATUS_IDLE
    # Exactly one scene event, carrying only status and release identifiers.
    assert len(scene_events) == 1
    fields = scene_events[0]["fields"]
    assert set(fields) == {"status", "fromRelease", "toRelease", "trigger"}
    assert fields["status"] == "switched"
    assert fields["fromRelease"] == release_old
    assert fields["toRelease"] == release_new


def test_auto_switch_never_repeats_same_pair_when_fingerprint_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At-most-once per (serving, target) pair even when persistence stays stale."""
    root, base, frontend_commit, release_old, release_new = _make_repo_with_releases(tmp_path)
    _write_fingerprint(root, head=base, release=release_old, build_key="key-old", built_from=base)
    _set_active_pointer(root, release_new, "key-new")
    app = _make_app(root, base, release_old)
    # The probe keeps reporting the same stale pair (e.g. fingerprint rewrite
    # failed on a read-only runtime home), so only the pair memory can stop a
    # repeat switch.
    monkeypatch.setattr(
        frontend_auto_switch, "read_serving_and_active_release", lambda _root: (release_old, release_new)
    )
    state = frontend_auto_switch.FrontendAutoSwitchState()
    clock = _FakeClock(step=1.0)

    first = frontend_auto_switch.auto_switch_once(app=app, project_root=root, state=state, clock=clock)
    second = frontend_auto_switch.auto_switch_once(app=app, project_root=root, state=state, clock=clock)

    assert first["status"] == frontend_auto_switch.PASS_STATUS_SWITCH
    assert first["switch"]["status"] == "switched"
    assert second["status"] == frontend_auto_switch.PASS_STATUS_SKIPPED_PAIR


def test_auto_switch_idle_when_serving_already_active(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, base, frontend_commit, release_old, release_new = _make_repo_with_releases(tmp_path)
    _write_fingerprint(root, head=base, release=release_new, build_key="key-new", built_from=frontend_commit)
    _set_active_pointer(root, release_new, "key-new")
    app = _make_app(root, base, release_old)
    calls: list[int] = []

    def exploding_switch(**_kwargs):
        calls.append(1)
        raise AssertionError("switch must not be consulted when serving == active")

    monkeypatch.setattr(frontend_auto_switch, "switch_frontend_to_active_release", exploding_switch)

    result = frontend_auto_switch.auto_switch_once(app=app, project_root=root)

    assert result["status"] == frontend_auto_switch.PASS_STATUS_IDLE
    assert calls == []


def test_auto_switch_idle_when_probe_cannot_read_either_release(tmp_path: Path) -> None:
    root, base, frontend_commit, release_old, release_new = _make_repo_with_releases(tmp_path)
    _set_active_pointer(root, release_new, "key-new")
    app = _make_app(root, base, release_old)

    result = frontend_auto_switch.auto_switch_once(app=app, project_root=root)

    # No fingerprint on disk: the cheap probe cannot confirm staleness, so the
    # pass does nothing (the switch gate stays the authority for real decisions).
    assert result["status"] == frontend_auto_switch.PASS_STATUS_IDLE


def test_auto_switch_refused_when_backend_changed_and_backs_off(tmp_path: Path) -> None:
    root, base, frontend_commit, release_old, release_new = _make_repo_with_releases(
        tmp_path, backend_change=True
    )
    _write_fingerprint(root, head=base, release=release_old, build_key="key-old", built_from=base)
    _set_active_pointer(root, release_new, "key-new")
    app = _make_app(root, base, release_old)
    state = frontend_auto_switch.FrontendAutoSwitchState()
    clock = _FakeClock(step=frontend_auto_switch.FAILURE_RETRY_INTERVAL_SECONDS / 2)

    first = frontend_auto_switch.auto_switch_once(app=app, project_root=root, state=state, clock=clock)
    assert first["status"] == frontend_auto_switch.PASS_STATUS_REFUSED
    assert first["switch"]["status"] == "restart_required"
    assert first["switch"]["reason"] == "backend_code_changed"
    # Refusal mutates nothing.
    assert app.state.serving_metadata["frontend"]["release"] == release_old

    # Still inside the backoff window: the switch gate is not consulted again.
    second = frontend_auto_switch.auto_switch_once(app=app, project_root=root, state=state, clock=clock)
    assert second["status"] == frontend_auto_switch.PASS_STATUS_BACKOFF

    # A later attempt after the window may consult the gate again (it refuses
    # again, still without touching serving state).
    later = frontend_auto_switch.auto_switch_once(app=app, project_root=root, state=state, clock=clock)
    assert later["status"] == frontend_auto_switch.PASS_STATUS_REFUSED
    assert app.state.serving_metadata["frontend"]["release"] == release_old


def test_auto_switch_survives_switch_exception(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, base, frontend_commit, release_old, release_new = _make_repo_with_releases(tmp_path)
    _write_fingerprint(root, head=base, release=release_old, build_key="key-old", built_from=base)
    _set_active_pointer(root, release_new, "key-new")
    app = _make_app(root, base, release_old)
    state = frontend_auto_switch.FrontendAutoSwitchState()
    clock = _FakeClock(step=1.0)

    def exploding_switch(**_kwargs):
        raise RuntimeError("switch boom")

    monkeypatch.setattr(frontend_auto_switch, "switch_frontend_to_active_release", exploding_switch)
    first = frontend_auto_switch.auto_switch_once(app=app, project_root=root, state=state, clock=clock)
    assert first["status"] == frontend_auto_switch.PASS_STATUS_ERROR
    assert "switch boom" in first["reason"]
    second = frontend_auto_switch.auto_switch_once(app=app, project_root=root, state=state, clock=clock)
    assert second["status"] == frontend_auto_switch.PASS_STATUS_BACKOFF


# --- forever loop --------------------------------------------------------------


def test_forever_loop_skips_under_pytest_guard() -> None:
    async def scenario() -> bool:
        ran = False

        async def body(**_kwargs):
            nonlocal ran
            ran = True

        await frontend_auto_switch.run_frontend_auto_switch_forever(
            app=object(),
            project_root=Path("."),
            pytest_guard=lambda: True,
            initial_delay=0.0,
            interval=0.0,
        )
        return ran

    assert asyncio.run(scenario()) is False


def test_forever_loop_gives_startup_grace_then_probes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first probe happens only after the initial delay; passes loop on interval."""
    order: list[str] = []
    real_sleep = asyncio.sleep

    async def tracking_sleep(seconds: float) -> None:
        order.append(f"sleep:{round(float(seconds), 2)}")
        await real_sleep(min(0.01, seconds))

    monkeypatch.setattr(frontend_auto_switch.asyncio, "sleep", tracking_sleep)
    monkeypatch.setattr(
        frontend_auto_switch,
        "auto_switch_once",
        lambda **kwargs: order.append("probe") or {"status": frontend_auto_switch.PASS_STATUS_IDLE},
    )

    async def scenario() -> list[str]:
        task = asyncio.ensure_future(
            frontend_auto_switch.run_frontend_auto_switch_forever(
                app=object(),
                project_root=tmp_path,
                pytest_guard=lambda: False,
                initial_delay=0.05,
                interval=0.05,
            )
        )
        await real_sleep(0.12)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return order

    order = asyncio.run(scenario())
    assert order, "the loop must run at least one pass"
    assert order[0].startswith("sleep:0.05"), "the first probe must wait out the startup grace"
    assert "probe" in order


def test_resolve_auto_switch_project_root_prefers_workspace_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VIBELUTION_WORKSPACE_ROOT", str(tmp_path))
    assert frontend_auto_switch.resolve_auto_switch_project_root() == tmp_path.resolve()
