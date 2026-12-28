"""Window-only Linux gestures. No access to the host's desktop is needed."""

from types import SimpleNamespace

import pytest

from core.infrastructure import linux_x11_pixels as pixels


@pytest.fixture
def target(monkeypatch):
    rect = (100, 50, 800, 600)
    fake = SimpleNamespace(events=[], rect=rect, data=b"frame", manual=False, visible=True)
    fake.target = lambda xid: (xid, fake.rect)
    fake.png = lambda window, size: fake.data
    fake.send = lambda *args: fake.events.append(args)
    fake.changed = lambda: fake.manual
    monkeypatch.setattr(pixels, "X11", lambda activity: fake)
    monkeypatch.setattr(pixels.time, "sleep", lambda *_: None)
    row = {"pid": 42, "window_id": 12, "title": "Canvas"}
    fake.session = pixels.PixelSession(fake, lambda: [row] if fake.visible else [])
    fake.args = {
        "pid": 42,
        "xid": 12,
        "title": "Canvas",
        "action": "drag",
        "x": 0,
        "y": 0,
        "to_x": 799,
        "to_y": 599,
    }
    snapshot = fake.session.snapshot(fake.args)
    assert snapshot["size"] == [800, 600] and not snapshot["elements"]
    fake.args["capture"] = snapshot["capture_id"]
    return fake


@pytest.mark.parametrize(
    "key,value",
    [
        ("x", -1),
        ("x", True),
        ("y", 600),
        ("to_x", 800),
        ("to_y", None),
        ("xid", 13),
        ("pid", 1),
        ("title", "Other"),
        ("capture", "stale"),
        ("action", "hotkey"),
    ],
)
def test_bad_target_or_coordinates_consume_capture_without_input(target, key, value):
    with pytest.raises(ValueError):
        target.session.act({**target.args, key: value})
    with pytest.raises(ValueError):
        target.session.act(target.args)
    assert not target.events


@pytest.mark.parametrize("key,value", [("rect", (101, 50, 800, 600)), ("visible", False), ("data", b"other")])
def test_recheck_original_window_and_pixels_before_press(target, key, value):
    setattr(target, key, value)
    with pytest.raises(ValueError):
        target.session.act(target.args)
    assert not target.events


@pytest.mark.parametrize(
    "action,button,count", [("click_at", 1, 1), ("right_click", 3, 1), ("double_click", 1, 2)]
)
def test_clicks_use_original_xid_and_button(target, action, button, count):
    target.session.act({**target.args, "action": action})
    assert [(xid, kind, point, b) for xid, _, kind, point, b, _ in target.events if kind != 6] == [
        (12, 4, (0, 0), button),
        (12, 5, (0, 0), button),
    ] * count
    with pytest.raises(ValueError):
        target.session.act(target.args)


def test_drag_holds_button_across_moves_and_releases_at_destination(target):
    target.session.act(target.args)
    moves = [e for e in target.events if e[2] == 6 and e[-1] == 256]
    assert len(moves) > 2 and moves[-1][3] == (799, 599)
    assert target.events[-1][2:] == (5, (799, 599), 1, 256)
    assert all(e[0] == 12 for e in target.events)


@pytest.mark.parametrize(
    "reason,error", [("manual", pixels.ManualTakeover), ("hidden", ValueError), ("stop", SystemExit)]
)
def test_takeover_hide_or_stop_releases_on_original_target_without_finishing_drag(target, reason, error):
    def interrupt(*event):
        target.events.append(event)
        if event[2] == 6 and event[-1]:
            if reason == "stop":
                raise SystemExit
            target.manual = reason == "manual"
            target.visible = reason != "hidden"

    target.send = interrupt
    with pytest.raises(error):
        target.session.act(target.args)
    assert target.events[-1][0] == 12 and target.events[-1][2] == 5
    assert target.events[-1][3] == target.events[-2][3] != (799, 599)
    assert sum(e[2] == 5 for e in target.events) == 1


def test_cover_from_other_frame_blocks_capture(monkeypatch):
    x = pixels.X11.__new__(pixels.X11)
    row = SimpleNamespace(is_visible=lambda: True)
    x.gdk = SimpleNamespace(
        get_default_root_window=lambda: SimpleNamespace(get_width=lambda: 1200, get_height=lambda: 900)
    )
    x.root = 1
    tree = {12: (10, []), 10: (1, [12]), 1: (0, [10, 20])}
    x._tree = tree.__getitem__
    x._window = lambda xid: (row, (100, 100, 300, 200) if xid == 12 else (399, 200, 100, 100))
    with pytest.raises(ValueError):
        x.target(12)
    tree[1] = (0, [20, 10])
    assert x.target(12)[1] == (100, 100, 300, 200)


@pytest.mark.parametrize("direction,button", [("up", 4), ("down", 5), ("left", 6), ("right", 7)])
def test_scroll_defaults_to_window_center_and_releases_each_tick(target, direction, button):
    target.session.act({**target.args, "action": "scroll", "direction": direction, "x": None, "y": None})
    assert [(e[2], e[3], e[4]) for e in target.events if e[2] != 6] == [
        (4, (400, 300), button),
        (5, (400, 300), button),
    ] * 3
    with pytest.raises(ValueError):
        target.session.act(target.args)


@pytest.mark.parametrize("direction,x,y", [("bad", 1, 2), ("down", None, 4), ("up", 800, 300)])
def test_scroll_never_infers_partial_or_bad_coordinates(target, direction, x, y):
    with pytest.raises(ValueError):
        target.session.act({**target.args, "action": "scroll", "direction": direction, "x": x, "y": y})
    assert not target.events


def test_browser_scroll_uses_only_document_center_and_never_captures(target):
    target.focused = lambda xid: True
    target.png = lambda *a: pytest.fail("browser scroll must not take a screenshot")
    args = dict(target.args, direction="down")
    viewport = [120, 150, 700, 460]
    for bad in ([0, 0, 100, 100], [120, 150, 900, 460], [120, 150, 10, 0]):
        with pytest.raises(ValueError):
            target.session.scroll_document(args, bad)
    target.focused = lambda xid: False
    with pytest.raises(ValueError):
        target.session.scroll_document(args, viewport)
    assert not target.events
    target.focused = lambda xid: True
    target.session.scroll_document(args, viewport)
    assert [e[4] for e in target.events if e[2] == pixels._PRESS] == [5, 5, 5]
    assert all(e[3] == (370, 330) for e in target.events)


def test_typing_only_allows_one_verified_notification():
    x = pixels.X11.__new__(pixels.X11)
    row = SimpleNamespace(is_visible=lambda: True, get_type_hint=lambda: "notification")
    x.gdk = SimpleNamespace(
        WindowTypeHint=SimpleNamespace(NOTIFICATION="notification"),
        get_default_root_window=lambda: SimpleNamespace(get_width=lambda: 1200, get_height=lambda: 900),
    )
    x._window = lambda xid: (row, (100, 100, 300, 200))
    x._above = lambda _: [22]
    x._window_pid = lambda xid: 42
    verify = lambda pid, bounds: pid == 42 and bounds == (100, 100, 300, 200)
    assert x.target(12, suggestion=verify)[0] == row
    with pytest.raises(ValueError):
        x.target(12)
    with pytest.raises(ValueError):
        x.target(12, suggestion=lambda *_: False)
    x._above = lambda _: [22, 23]
    with pytest.raises(ValueError):
        x.target(12, suggestion=verify)
