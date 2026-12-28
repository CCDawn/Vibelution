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


@pytest.mark.parametrize("action", ["hotkey", "launch"])
def test_no_foreground_fallback(action):
    with pytest.raises(ComputerBlocked):
        linux.check_action(action, False, None)
    with pytest.raises(ComputerBlocked):
        linux.check_action("sequence", False, [{"action": "set_value"}, {"action": action}])


@pytest.mark.parametrize("action", ["click_at", "right_click", "double_click", "drag", "scroll"])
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


def test_browser_keys_are_limited_to_printable_characters_and_checked_before_each_key():
    from core.infrastructure.linux_browser_fields import send_text

    sent = []

    def check(prefix):
        if len(prefix) >= 2:
            raise ValueError("focus changed")

    with pytest.raises(ValueError, match="focus changed"):
        send_text("site", check, sent.append)
    assert sent == ["s", "i"]
    for invalid in ["bad\n", "ab\t", "\x1b", "a" * 129, "", "中文"]:
        with pytest.raises(ValueError):
            send_text(invalid, check, sent.append)
    assert sent == ["s", "i"]


def test_desktop_observation_does_not_request_an_old_chat_attachment():
    from core.web.services.session.image_attachments import (
        _has_recent_image_attachment_reference as refers,
    )

    assert not refers("用 desktop_control_tool，先 observe 不带截图。只操作这个搜索表单。")
    assert not refers("请用 desktop_control_tool 在这张网页执行 screenshot=true。")
    assert not refers("用 desktop_control_tool 在 Search This Site 搜索，不截图。")
    assert refers("用 desktop_control_tool 对照我刚才上传的截图，不截图。")
    assert refers("请看上一张图片，再用 desktop_control_tool 操作这个页面。")
    assert refers("用 desktop_control_tool 对照我刚才上传的截图。")


def test_browser_document_excludes_browser_ui_password_and_embedded_fields():
    from types import SimpleNamespace as NS

    from core.infrastructure.linux_browser_fields import web_snapshot

    states = NS(**{s: s for s in ["VISIBLE", "SHOWING", "DEFUNCT", "EDITABLE", "ENABLED", "SENSITIVE", "READ_ONLY", "CHECKED"]})
    atspi = NS(StateType=states, CoordType=NS(SCREEN=0), Text=NS(get_character_count=lambda node: 0, get_text=lambda *args: ""))

    def node(role, path, *children, tag="", kind="text", name=""):
        return NS(
            path=path,
            app=NS(bus_name="app"),
            get_role=lambda: NS(value_nick=role),
            get_child_count=lambda: len(children),
            get_child_at_index=children.__getitem__,
            get_state_set=lambda: NS(
                contains=lambda s: s in {"VISIBLE", "SHOWING", "EDITABLE", "ENABLED", "SENSITIVE"}
            ),
            get_document_attributes=lambda: {"URI": "https://example.org/"},
            get_extents=lambda screen: NS(x=12, y=44, width=840, height=600),
            get_attributes=lambda: {"tag": tag, "text-input-type": kind},
            get_name=lambda: name,
            get_text_iface=lambda: True,
            get_action_iface=lambda: True,
            get_n_actions=lambda: 1,
            get_action_name=lambda _: "press",
            clear_cache=lambda: None,
        )

    forms = [
        node(
            "form",
            path,
            node("entry", path + "/query", tag="input", kind="search", name="Search"),
            node("push-button", path + "/go", tag="button", name="Go"),
        )
        for path in ["a", "b"]
    ]
    doc = node(
        "document-web",
        "page",
        *forms,
        node("password-text", "private"),
        node("entry", "file", tag="input", kind="file"),
        node("push-button", "file-picker", tag="input", kind="", name="Private name"),
        node("entry", "hidden", tag="input", kind="hidden"),
        node("document-web", "frame", node("entry", "nested", tag="input")),
    )
    root = node("frame", "root", node("entry", "address", tag="input"), doc)
    snapshot, controls = web_snapshot({"pid": 42}, root, atspi)
    assert [r["label"] for r in snapshot["elements"]] == [
        "[form 1] Search",
        "[form 1] Go",
        "[form 2] Search",
        "[form 2] Go",
    ]
    assert snapshot["viewport"] == [12, 44, 840, 600]
    assert snapshot["elements"][0]["y"] == 44
    assert len(controls) == 4
    for url, same in [
        ("https://example.org/result?q=test", True),
        ("http://example.org/", False),
        ("https://example.org:8443/", False),
        ("https://other.example.org/", False),
    ]:
        doc.get_document_attributes = lambda url=url: {"URI": url}
        other, _ = web_snapshot({"pid": 42}, root, atspi)
        assert other["document"] != snapshot["document"]
        assert (other["origin"] == snapshot["origin"]) is same
        assert "example.org" not in str(other)
    doc.get_document_attributes = lambda: {"URI": "chrome://settings/"}
    with pytest.raises(ValueError):
        web_snapshot({}, root, atspi)


def test_browser_waits_for_caret_without_retyping_or_ignoring_focus(monkeypatch):
    from types import SimpleNamespace as NS

    from core.infrastructure import linux_browser_fields as fields

    sent = []
    caret = iter([0, 0, 1, 2])
    monkeypatch.setattr(fields, "_field", lambda *_: True)
    monkeypatch.setattr(fields, "_text", lambda *_: "".join(sent))
    monkeypatch.setattr(fields.time, "sleep", lambda _: None)
    node = NS(grab_focus=lambda: True, get_state_set=lambda: NS(contains=lambda _: True))
    text = NS(get_n_selections=lambda _: 0, get_caret_offset=lambda _: next(caret))
    atspi = NS(Text=text, StateType=NS(FOCUSED=1))
    x11 = NS(printable_keys=lambda value: {c: c for c in value}, key=lambda _, c: sent.append(c))
    args = {"action": "set_value", "value": "ab", "xid": 1}
    fields.fill(node, args, "", atspi, x11, lambda: None)
    assert sent == ["a", "b"]

    sent.clear()
    caret = iter([0, 0])

    def guard():
        if sent:
            raise ValueError("occluded")

    with pytest.raises(ValueError, match="occluded"):
        fields.fill(node, args, "", atspi, x11, guard)
    assert sent == ["a"]


def test_suggestion_requires_own_focused_field_and_adjacent_accessible_list():
    from types import SimpleNamespace as NS

    from core.infrastructure.linux_browser_fields import (
        SuggestionPending,
        field_suggestion,
    )

    state = NS(VISIBLE=1, SHOWING=2, DEFUNCT=3, FOCUSED=4)
    atspi = NS(CoordType=NS(SCREEN=0), StateType=state)
    visible = {1, 2, 4}

    def control(role, rect=None, child=None):
        return NS(
            app=NS(bus_name="chrome"), clear_cache=lambda: None,
            get_state_set=lambda: NS(contains=visible.__contains__),
            get_extents=lambda _: rect, get_role=lambda: NS(value_nick=role),
            get_child_count=lambda: int(child is not None), get_child_at_index=lambda _: child,
        )

    box = control("list-box")
    rect = NS(x=65, y=31, width=75, height=25)
    frame = control("frame", rect, box)
    app = control("application", child=frame)
    app.get_process_id = lambda: 42
    field = control("entry", NS(x=20, y=10, width=80, height=20))
    field.get_application = lambda: app
    bounds = (65, 31, 75, 25)
    assert field_suggestion(field, atspi, 42, bounds)
    box.get_state_set = lambda: NS(contains=lambda _: False)
    with pytest.raises(SuggestionPending):
        field_suggestion(field, atspi, 42, bounds)
    box.get_state_set = lambda: NS(contains=visible.__contains__)
    assert not field_suggestion(field, atspi, 41, bounds)
    assert not field_suggestion(field, atspi, 42, (65, 29, 75, 25))
    assert not field_suggestion(field, atspi, 42, (100, 31, 75, 25))
    with pytest.raises(SuggestionPending):
        field_suggestion(field, atspi, 42, (66, 31, 75, 25))
    visible.remove(state.FOCUSED)
    assert not field_suggestion(field, atspi, 42, bounds)
    visible.add(state.FOCUSED)
    box.app.bus_name = "other"
    assert not field_suggestion(field, atspi, 42, bounds)
    box.app.bus_name = "chrome"
    box.get_role = lambda: NS(value_nick="dialog")
    assert not field_suggestion(field, atspi, 42, bounds)


def test_browser_waits_for_initial_focus_but_stops_on_focus_loss(monkeypatch):
    from types import SimpleNamespace as NS

    from core.infrastructure import linux_browser_fields as fields

    sent = []
    focuses = iter([False, False, True, True, False])
    monkeypatch.setattr(fields, "_field", lambda *_: True)
    monkeypatch.setattr(fields, "_text", lambda *_: "".join(sent))
    monkeypatch.setattr(fields.time, "sleep", lambda _: None)
    node = NS(grab_focus=lambda: True, get_state_set=lambda: NS(contains=lambda _: next(focuses)))
    text = NS(get_n_selections=lambda _: 0, get_caret_offset=lambda _: len(sent))
    atspi = NS(Text=text, StateType=NS(FOCUSED=1))
    x11 = NS(printable_keys=lambda value: {c: c for c in value}, key=lambda _, c: sent.append(c))
    with pytest.raises(ValueError):
        fields.fill(node, {"action": "set_value", "value": "ab", "xid": 1}, "", atspi, x11, lambda: None)
    assert sent == ["a"]


def test_browser_waits_for_consistent_character_count_without_replaying(monkeypatch):
    from types import SimpleNamespace as NS

    from core.infrastructure import linux_browser_fields as fields

    sent = []
    reads = iter(["", "", "", "", "a", "ab"])
    monkeypatch.setattr(fields, "_field", lambda *_: True)
    monkeypatch.setattr(fields.time, "sleep", lambda _: None)
    node = NS(grab_focus=lambda: True, get_state_set=lambda: NS(contains=lambda _: True))
    text = NS(
        get_n_selections=lambda _: 0, get_caret_offset=lambda _: len(sent),
        get_character_count=lambda _: len(sent), get_text=lambda *_: next(reads),
    )
    atspi = NS(Text=text, StateType=NS(FOCUSED=1))
    x11 = NS(printable_keys=lambda value: {c: c for c in value}, key=lambda _, c: sent.append(c))
    fields.fill(node, {"action": "set_value", "value": "ab", "xid": 1}, "", atspi, x11, lambda: None)
    assert sent == ["a", "b"]
