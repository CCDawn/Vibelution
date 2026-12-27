"""Linux controls are addressed by their AT-SPI object, never by the keyboard focus."""

import pytest

from core.web.services import linux_desktop as linux
from core.web.services import personal_assistant_computer_service as service
from core.web.services.desktop_control_actions import parse_steps, run_steps
from core.web.services.personal_assistant_computer_driver import ComputerBlocked


def test_linux_driver_is_local_ordinary_only(monkeypatch):
    monkeypatch.setattr(service.sys, "platform", "linux")
    assert service._use_linux_desktop(object())
    assert not service._use_linux_desktop(None)
    monkeypatch.setenv("DISPLAY", ":3")
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/tmp/example")
    monkeypatch.setenv("PYTHONPATH", "/untrusted")
    monkeypatch.setenv("MODEL_KEY", "not-passed")
    command, env = linux.LinuxConnection(lambda: "").create_client().launch_spec()
    assert command[:3] == ["/usr/bin/python3", "-I", "-B"]
    assert command[-1].endswith("/linux_atspi_driver.py")
    assert {"MODEL_KEY", "PYTHONPATH"}.isdisjoint(env)
    for display, kind in [("", "x11"), ("remote:2", "x11"), (":0", "wayland")]:
        monkeypatch.setenv("DISPLAY", display)
        monkeypatch.setenv("XDG_SESSION_TYPE", kind)
        with pytest.raises(ComputerBlocked):
            linux.LinuxConnection(lambda: "").create_client().launch_spec()


@pytest.mark.parametrize("action", ["hotkey", "scroll", "launch"])
def test_no_foreground_fallback(action):
    with pytest.raises(ComputerBlocked):
        linux.check_action(action, False, None)
    with pytest.raises(ComputerBlocked):
        linux.check_action("sequence", False, [{"action": "set_value"}, {"action": action}])


@pytest.mark.parametrize("action", ["click_at", "right_click", "double_click", "drag"])
def test_pixel_actions_are_standalone_and_require_a_separate_observation(action):
    linux.check_action("observe", True, None)
    linux.check_action(action, False, None)
    with pytest.raises(ComputerBlocked):
        linux.check_action("sequence", False, [{"action": action}])
    linux.check_action("sequence", False, [{"action": "type_text"}, {"action": "click"}])


def test_same_named_replaced_button_stops_sequence():
    steps = parse_steps(
        "sequence",
        [{"action": "set_value", "element_id": "0", "text": "新"}, {"action": "click", "element_id": "1"}],
    )

    def snapshot(value, button):
        return {
            "fingerprint": value,
            "incomplete": False,
            "elements": [
                {"role": "Edit", "label": "entry", "element_token": "1", "control_id": "entry", "value": value},
                {"role": "Button", "label": "submit", "element_token": "2", "control_id": button},
            ],
        }

    class Driver:
        def snapshot(self, window):
            return snapshot("新", "replacement")

        def act(self, window, action, element, text):
            assert action == "set_value"
            return text

    with pytest.raises(ComputerBlocked):
        run_steps(Driver(), {}, snapshot("", "original"), steps, lambda: None, {})


def test_adapter_rejects_changed_process_unsupported_action_or_unknown_receipt(monkeypatch):
    window = {"pid": 5, "birth": 1, "executable": "/usr/bin/editor", "hwnd": 8, "title": "Editor"}
    row = {"control_id": "entry", "actions": ["type_text"], "value": "prefix"}
    calls = []
    connection = linux.LinuxConnection(lambda: "")
    monkeypatch.setattr(connection, "_call", lambda name, args: calls.append(args) or {"status": "unknown"})
    monkeypatch.setattr(linux, "process_identity", lambda pid: (2, "/usr/bin/editor"))
    with pytest.raises(ComputerBlocked):
        connection.act(window, "type_text", row, "text")
    monkeypatch.setattr(linux, "process_identity", lambda pid: (1, "/usr/bin/editor"))
    with pytest.raises(ComputerBlocked):
        connection.act(window, "click", row, "")
    assert not calls
    with pytest.raises(ComputerBlocked):
        connection.act(window, "type_text", row, "中文")
    assert calls == [
        {"pid": 5, "xid": 8, "title": "Editor", "control": "entry", "action": "type_text", "value": "prefix中文"}
    ]


def test_manual_takeover_is_a_cancellation(monkeypatch):
    connection = linux.LinuxConnection(lambda: "")
    monkeypatch.setattr(connection, "_call", lambda *a: {"status": "manual"})
    with pytest.raises(linux.CuaDriverCancelledError):
        connection.windows()


@pytest.fixture
def worker(monkeypatch):
    """Load the GI entry point without connecting to a developer's login desktop."""
    import importlib.util
    import sys
    from enum import Enum
    from pathlib import Path
    from types import SimpleNamespace

    class Role(Enum):
        ROOT, TEXT, ENTRY, PASSWORD_TEXT, TERMINAL, LABEL, STATIC = range(7)
        PUSH_BUTTON, TOGGLE_BUTTON, CHECK_BOX, RADIO_BUTTON = range(7, 11)

        @property
        def value_nick(self):
            return self.name.lower()

    states = SimpleNamespace(
        **{s: s for s in ("VISIBLE", "SHOWING", "SENSITIVE", "ENABLED", "EDITABLE", "READ_ONLY", "DEFUNCT")}
    )
    atspi = SimpleNamespace(Role=Role, StateType=states)
    monkeypatch.setitem(sys.modules, "gi", SimpleNamespace(require_version=lambda *args: None))
    monkeypatch.setitem(sys.modules, "gi.repository", SimpleNamespace(Atspi=atspi, GLib=None, Gtk=None, Wnck=None))
    source = Path(linux.__file__).resolve().parents[2] / "infrastructure/linux_atspi_driver.py"
    spec = importlib.util.spec_from_file_location("isolated_atspi", source)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    return driver


def test_worker_filters_private_and_hidden_controls_before_reading_names(worker):
    from types import SimpleNamespace

    def node(role, path, children=(), visible=True):
        return SimpleNamespace(
            app=SimpleNamespace(bus_name="app"),
            path=path,
            get_role=lambda: role,
            clear_cache=lambda: None,
            get_state_set=lambda: SimpleNamespace(contains=lambda s: visible and s in {"VISIBLE", "SHOWING"}),
            get_child_count=lambda: len(children),
            get_child_at_index=children.__getitem__,
            get_name=lambda: "safe" if path == "shown" else pytest.fail("read a private control"),
        )

    role = worker.Role
    private_child = node(role.LABEL, "nested")
    root = node(
        role.ROOT,
        "root",
        [
            node(role.PASSWORD_TEXT, "password", [private_child]),
            node(role.TERMINAL, "terminal", [private_child]),
            node(role.LABEL, "hidden", visible=False),
            node(role.LABEL, "shown"),
        ],
    )
    worker.windows = lambda: [({"pid": 1, "window_id": 4, "title": "Form"}, root)]
    snapshot, _ = worker.snapshot({"pid": 1, "xid": 4, "title": "Form"})
    assert [e["label"] for e in snapshot["elements"]] == ["safe"]
    private_child.app.bus_name = "other"
    root.get_child_at_index = lambda _: private_child
    with pytest.raises(ValueError):
        worker.snapshot({"pid": 1, "xid": 4, "title": "Form"})


def test_worker_revalidates_at_dispatch_and_consumes_snapshot_even_on_refusal(worker):
    from types import SimpleNamespace

    worker.Activity = lambda: SimpleNamespace(changed=lambda: False)
    driver = worker.Driver()
    state = {"fingerprint": "old"}
    worker.snapshot = lambda args: (state, {"entry": ({"actions": ["set_value"]}, object(), None)})
    args = {"action": "set_value", "value": "sample", "control": "entry"}
    driver.call("snapshot", {})
    state["fingerprint"] = "different"
    with pytest.raises(ValueError):
        driver.call("act", args)
    state["fingerprint"] = "old"
    with pytest.raises(ValueError):
        driver.call("act", args)
    driver.call("snapshot", {})
    driver.activity.changed = lambda: True
    assert driver.call("act", args)["status"] == "manual"


def test_linux_landmarks_scale_axes_independently_and_only_once():
    from core.web.services.personal_assistant_computer_vision import _pixel_description

    report = """```json
    {"description":"Visible","points":[{"label":"start","x":500,"y":560},
      {"label":"corner","x":1000,"y":1000},{"label":"origin","x":0,"y":0},
      {"label":"bad","x":true,"y":2},{"label":"outside","x":1001,"y":400}]}
    ```"""
    result = _pixel_description(report, [1120, 780])
    assert "start (560, 436)" in result and "corner (1119, 779)" in result and "origin (0, 0)" in result
    assert "bad" not in result and "outside" not in result and "Visible" in result
    for invalid in ("plain text (500,560)", "[]", '{"points":[]}', '{"description":"yes","points":false}'):
        with pytest.raises(ValueError):
            _pixel_description(invalid, [1120, 780])


def test_pixel_capture_excludes_sensitive_apps_before_reading(monkeypatch):
    connection = linux.LinuxConnection(lambda: "", pixels=True)
    monkeypatch.setattr(connection, "_request", lambda *a, **kw: pytest.fail("captured"))
    for app in ["konsole", "keepassxc", "pinentry-qt"]:
        with pytest.raises(ComputerBlocked):
            connection.snapshot({"executable": "/usr/bin/" + app}, images=True)
