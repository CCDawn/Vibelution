"""The server browser only uses its own profile and read-only local channel."""

from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.research.kaggle import reader, santa_study
from core.web import control
from core.web.routes.team_workflows.kaggle import router
from core.web.services.team_workflow.kaggle import server_browser as browser

URL = "https://www.kaggle.com/competitions/santa-2026"
ENDPOINT = "/api/kaggle/server-browser"


@pytest.fixture
def desktop(monkeypatch):
    lookup = Mock(return_value=("running", "competition", "0x1111"))
    monkeypatch.setattr(browser, "_native", lookup)
    monkeypatch.setattr(browser.shutil, "which", lambda _: "/opt/kaggle")
    channel = Mock()
    monkeypatch.setattr(browser, "ApiChannel", channel)
    return channel


def test_url_and_action_are_closed(monkeypatch, desktop):
    launch = Mock()
    monkeypatch.setattr(browser.subprocess, "Popen", launch)
    for data in [
        {"action": "rules", "url": "https://example.org/c/santa-2026"},
        {"action": "data", "url": URL, "profile": "laptop"},
        {"action": "submit", "url": URL},
    ]:
        with pytest.raises(ValueError):
            browser.inspect_browser(browser.BrowserRequest(**data))
    launch.assert_not_called()
    report = browser.inspect_browser(
        browser.BrowserRequest(action="rules", url=URL + "/data?x=1")
    )
    args = launch.call_args.args[0]
    assert args[-1] == URL + "/rules"
    assert "--new-tab" in args and "--new-window" not in args
    assert any(arg.endswith("/vibelution-server/dawn-chrome") for arg in args)
    assert report.page == "opening" and report.entered is None
    desktop.assert_not_called()


def test_ambiguous_window_never_acquires_focus(monkeypatch, desktop):
    browser._native.return_value = ("running", "ambiguous", None)
    activate = Mock()
    monkeypatch.setattr(browser.subprocess, "run", activate)
    with pytest.raises(ValueError):
        browser.inspect_browser(browser.BrowserRequest(action="takeover", url=URL))
    activate.assert_not_called()


@pytest.mark.parametrize(
    "name,entered,match", [("Other", True, False), ("Me", False, True)]
)
def test_recheck_before_every_download(monkeypatch, desktop, name, entered, match):
    desktop.return_value.probe.return_value = {"account": name, "entered": entered}
    snapshot = Mock()
    monkeypatch.setattr(reader, "fetch_snapshot", snapshot)
    state = browser.inspect_browser(
        browser.BrowserRequest(action="probe", url=URL, account="me")
    )
    assert state.api == ("match" if match else "mismatch")
    assert state.entered is (False if match else None)
    with pytest.raises((PermissionError, ValueError)):
        browser.download_and_verify("me")
    snapshot.assert_not_called()
    assert all(c.args == ("local",) for c in desktop.call_args_list)
    desktop.return_value.submit.assert_not_called()


def test_download_local_only(monkeypatch, desktop, tmp_path):
    import vibelution_storage
    from core.research.kaggle import santa_archive

    desktop.return_value.probe.return_value = {"account": "Me", "entered": True}
    snapshot = Mock()
    monkeypatch.setattr(reader, "fetch_snapshot", snapshot)
    monkeypatch.setattr(
        vibelution_storage, "resolve_project_runtime_home", lambda _: tmp_path
    )
    monkeypatch.setattr(santa_study, "contract", lambda _: "example")
    acquire = Mock(return_value={"hashes": {}})
    monkeypatch.setattr(santa_study, "acquire", acquire)
    monkeypatch.setattr(
        santa_archive,
        "replay_directory",
        lambda _: {
            "rows": 1000,
            "practice": 200,
            "score": 50,
            "hashes": {},
            "evaluator": "test",
        },
    )
    result = browser.download_and_verify("me")
    desktop.assert_called_once_with("local")
    snapshot.assert_called_once_with("santa-2026", profile="local")
    assert acquire.call_args.args[2:] == (desktop.return_value, "me")
    assert result.source == "kaggle-api"
    desktop.return_value.submit.assert_not_called()


def test_routes_require_local_operator(desktop):
    app = FastAPI()
    app.include_router(router, prefix="/api")
    payload = {"action": "inspect", "url": URL}

    def client(host):
        return TestClient(app, base_url="http://127.0.0.1", client=(host, 4040))

    headers = {control.CONTROL_TOKEN_HEADER: control.get_control_token()}
    assert (
        client("192.0.2.1").post(ENDPOINT, json=payload, headers=headers).status_code
        == 403
    )
    local = client("127.0.0.1")
    assert local.post(ENDPOINT, json=payload).status_code == 403
    local.headers.update(headers)
    assert local.post(ENDPOINT, json=payload).status_code == 200
    assert local.post(ENDPOINT + "/santa/replay", content=b"x").status_code == 415
    assert (
        local.post(
            ENDPOINT + "/santa/replay",
            content=b"x",
            headers={"Content-Type": "application/zip"},
        ).status_code
        == 422
    )


def test_watch_only_new_fixed_zip(monkeypatch, tmp_path):
    monkeypatch.setattr(browser.Path, "home", lambda: tmp_path)
    path = tmp_path / "Downloads" / "santa-2026.zip"
    path.parent.mkdir()
    watch = browser.watch_download
    request = browser.WatchRequest
    replay = Mock(
        return_value={
            "rows": 1000,
            "practice": 200,
            "score": 42,
            "evaluator": "v1",
            "hashes": {},
        }
    )
    monkeypatch.setattr(browser.santa_archive, "replay_archive", replay)
    assert watch(request()).version == "missing"
    path.write_bytes(b"older")
    existing = watch(request()).version
    assert watch(request(previous=existing)).replay is None
    replay.assert_not_called()
    path.write_bytes(b"newer file")
    result = watch(request(previous=existing))
    assert result.replay.source == "browser-file"
    replay.assert_called_once_with(b"newer file")
    path.unlink()
    path.symlink_to(tmp_path / "other")
    with pytest.raises(OSError):
        watch(request(previous="missing"))


def test_alternate_profiles_are_explicit_and_separate(monkeypatch, tmp_path, desktop):
    monkeypatch.setattr(browser.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("DISPLAY", ":0")
    launch = Mock()
    monkeypatch.setattr(browser.subprocess, "Popen", launch)
    for mode in ("guest", "competition"):
        browser.inspect_browser(
            browser.BrowserRequest(action="data", url=URL, mode=mode)
        )
        args = launch.call_args.args[0]
        assert any(
            arg.endswith(f"/vibelution-server/{mode}-santa-2026") for arg in args
        )
        assert ("--guest" in args) == (mode == "guest")
