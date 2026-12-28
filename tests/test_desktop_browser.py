"""Browser calls must be fully described before approval and never re-target mid-batch."""

import pytest

from core.web.services.desktop_control_access import approval_preview
from core.web.services.personal_assistant_computer_driver import ComputerBlocked
from tools.desktop_control_tools import DesktopControlArgs

WRITE = {"action": "set_value", "label": "Search", "text": "asyncio"}
GO = {"action": "click", "label": "GO"}
SCROLL = {"action": "scroll", "text": "down"}


def browser(**extra):
    return DesktopControlArgs.model_validate(
        {"action": "browser", "window": "Chrome", **extra}
    )


def test_browser_approval_is_specific_without_leaking_text():
    args = browser(steps=[WRITE, GO])
    preview = approval_preview(args.model_dump())
    assert preview == {
        "action": "browser",
        "window": "Chrome",
        "screenshot": False,
        "steps": [
            {"action": "set_value", "element": "Search", "chars": 7},
            {"action": "click", "element": "GO"},
        ],
    }
    assert approval_preview(browser(screenshot=True).model_dump())["screenshot"]
    assert approval_preview(browser(steps=[SCROLL]).model_dump())["steps"] == [
        {"action": "scroll", "keys": "down"}
    ]


@pytest.mark.parametrize(
    "extra",
    [
        {"window": ""},
        {"steps": [WRITE], "screenshot": True},
        {"steps": [GO, WRITE]},
        {"steps": [SCROLL, GO]},
        {"steps": [WRITE, SCROLL]},
        {"steps": [dict(WRITE, text="\n")]},
        {"steps": [dict(GO, label=" ")]},
        {"steps": [dict(GO, label="Go\u202e")]},
        {"steps": [{"action": "click", "element_id": "0"}]},
        {"steps": [dict(SCROLL, x=5, y=3)]},
        {"steps": [dict(WRITE, text="x" * 129)]},
        {"steps": [dict(WRITE, text="中文")]},
        {"steps": [dict(GO, url="https://example.org")]},
        {"action": "sequence", "steps": [WRITE]},
        {"steps": [GO], "observation_id": "stale"},
        {"steps": [GO], "x": 1},
    ],
)
def test_browser_only_accepts_limited_semantic_actions(extra):
    with pytest.raises(ValueError):
        browser(**extra)


def page(*rows, doc="one"):
    return {
        "modality": "chromium_document",
        "document": doc,
        "incomplete": False,
        "viewport": [100, 120, 1000, 800],
        "elements": list(rows),
        "fingerprint": str(rows),
    }


def field(name="Search", ident="q", value="", group="form 1"):
    return {
        "control_id": ident,
        "element_token": ident,
        "role": "entry",
        "label": f"[{group}] {name}",
        "name": name,
        "group": group,
        "value": value,
        "actions": ["set_value"],
    }


BUTTON = {
    "name": "GO",
    "label": "[form 1] GO",
    "group": "form 1",
    "actions": ["click"],
    "control_id": "btn",
    "element_token": "btn",
    "role": "push-button",
}


class Fake:
    def __init__(self, *pages):
        self.pages = iter(pages)
        self.calls = []

    def snapshot(self, window):
        return next(self.pages)

    def act(self, window, action, element, text):
        self.calls.append((action, element["control_id"]))
        return text

    def browser_scroll(self, window, direction):
        self.calls.append(("scroll", direction))


def run(fake, before, *steps):
    from core.web.services.desktop_browser import run_browser

    return run_browser(
        fake,
        {},
        before,
        list(steps),
        lambda: None,
        {"executed": 0, "dispatching": False},
    )


def test_batch_validates_all_targets_before_typing_and_never_guesses():
    for rows in (
        [field(), field(ident="other"), BUTTON],
        [field(), dict(BUTTON, group="form 2")],
        [field()],
        [field(), dict(BUTTON, actions=[])],
    ):
        fake = Fake()
        with pytest.raises(ComputerBlocked):
            run(fake, page(*rows), WRITE, GO)
        assert not fake.calls


def test_verified_fields_are_read_back_and_click_is_never_repeated():
    result = page({"label": "Results", "role": "heading"}, doc="two")
    fake = Fake(page(field(value="asyncio"), BUTTON), result)
    after, verified = run(fake, page(field(), BUTTON), WRITE, GO)
    assert fake.calls == [("set_value", "q"), ("click", "btn")]
    assert after == result and verified


def test_changed_field_or_page_stops_before_second_input():
    for changed in [
        page(field(value="wrong"), BUTTON),
        page(field(value="asyncio"), BUTTON, doc="other"),
    ]:
        fake = Fake(changed)
        assert not run(fake, page(field(), BUTTON), WRITE, GO)[1]
        assert fake.calls == [("set_value", "q")]
    fake = Fake(page(field(value="asyncio"), dict(BUTTON, control_id="replacement")))
    with pytest.raises(ComputerBlocked):
        run(fake, page(field(), BUTTON), WRITE, GO)
    assert fake.calls == [("set_value", "q")]


def test_scroll_requires_evidence_of_direction_and_same_document(monkeypatch):
    monkeypatch.setattr("core.web.services.desktop_browser.time.sleep", lambda _: None)
    before = page(dict(BUTTON, y=540))
    for new_y, doc, ok in [
        (190, "one", True),
        (540, "one", False),
        (760, "one", False),
        (190, "other", False),
    ]:
        settled = page(dict(BUTTON, y=new_y), doc=doc)
        fake = Fake(page(dict(BUTTON, y=538)), settled, settled)
        assert run(fake, before, SCROLL)[1] is ok
        assert fake.calls == [("scroll", "down")]


def test_approved_search_and_scroll_is_one_explicit_plan(monkeypatch):
    monkeypatch.setattr("core.web.services.desktop_browser.time.sleep", lambda _: None)
    args = browser(steps=[WRITE, GO, SCROLL])
    assert [s["action"] for s in approval_preview(args.model_dump())["steps"]] == [
        "set_value", "click", "scroll"
    ]
    before = dict(page(field(), BUTTON), origin="site")
    filled = dict(page(field(value="asyncio"), BUTTON), origin="site")
    top = dict(page(dict(BUTTON, y=500), doc="two"), origin="site")
    end = dict(page(dict(BUTTON, y=140), doc="two"), origin="site")
    fake = Fake(filled, top, top, end, end)
    result, verified = run(fake, before, WRITE, GO, SCROLL)
    assert verified and result == end
    assert fake.calls == [("set_value", "q"), ("click", "btn"), ("scroll", "down")]


@pytest.mark.parametrize("origin", [None, "", "another-site"])
def test_post_click_scroll_fails_closed_on_unbound_or_cross_origin_navigation(origin):
    before = dict(page(BUTTON), origin="site")
    landing = dict(page(BUTTON, doc="two"), origin=origin)
    fake = Fake(landing)
    result, verified = run(fake, before, GO, SCROLL)
    assert not verified and result is None
    assert fake.calls == [("click", "btn")]


def test_browser_does_not_replay_click_or_scroll_without_navigation(monkeypatch):
    from core.web.services import desktop_browser

    ticks = iter([0, 99])
    monkeypatch.setattr(desktop_browser, "time", type("Timer", (), {"monotonic": lambda: next(ticks)}))
    before = dict(page(BUTTON), origin="site")
    fake = Fake(before)
    assert not run(fake, before, GO, SCROLL)[1]
    assert fake.calls == [("click", "btn")]


@pytest.mark.parametrize("steps", [
    [WRITE, SCROLL], [GO, GO, SCROLL], [GO, SCROLL, SCROLL], [SCROLL, GO], [GO, SCROLL, WRITE],
])
def test_navigation_extension_does_not_admit_other_mixed_sequences(steps):
    with pytest.raises(ValueError):
        browser(steps=steps)


def test_minimal_provider_keeps_the_batch_format_and_no_preread_guidance():
    from core.llm.schema import sanitize_tool_schema
    from tools.desktop_control_tools import desktop_control_tool

    tool = {"function": {"description": desktop_control_tool.__doc__, "parameters": DesktopControlArgs.model_json_schema()}}
    wire = sanitize_tool_schema(tool)["function"]
    properties = wire["parameters"]["properties"]
    assert "无需 observe" in properties["action"]["description"]
    steps = properties["steps"]
    assert steps["type"] == "array"
    fields = steps["items"]["properties"]
    assert {"label", "text", "element_id"} <= fields.keys()
    assert {"click", "scroll", "set_value"} <= set(fields["action"]["enum"])
    assert "skydive_stop" in wire["description"]


def test_batch_remains_optional_and_bounded_after_schema_projection():
    assert browser(steps=None).steps is None
    for invalid in [[], [WRITE] * 7]:
        with pytest.raises(ValueError):
            browser(steps=invalid)


def test_browser_guidance_only_reaches_linux_agents_with_explicit_desktop_access(monkeypatch):
    import sys
    from core.web.services.agent_directory import projections

    monkeypatch.setattr(projections, "_team_knowledge_access_lines", lambda *_: [])
    monkeypatch.setattr(sys, "platform", "linux")
    name = "desktop_control_tool"

    def context(allowed, blocked=(), role="ordinary"):
        agent = {"agentId": "test", "roleKey": role,
                 "toolPolicy": {"allowedTools": allowed, "blockedTools": list(blocked)}}
        return "\n".join(projections.build_agent_runtime_static_lines(
            "test", agent_snapshot=agent, memory_policy_snapshot={}))

    assert "action=browser" in context([name])
    assert "action=browser" not in context([])
    assert "action=browser" not in context([name], [name])
    assert "action=browser" not in context([name], role="personal_assistant")
    monkeypatch.setattr(sys, "platform", "win32")
    assert "action=browser" not in context([name])


@pytest.mark.parametrize("title", ["site", "different"])
def test_transient_document_gap_never_replays_click_or_follows_a_new_window(monkeypatch, title):
    from core.web.services.desktop_browser import run_browser

    monkeypatch.setattr("core.web.services.desktop_browser.time.sleep", lambda _: None)
    before = dict(page(BUTTON), origin="site")
    top = dict(page(dict(BUTTON, y=500), doc="two"), origin="site")
    end = dict(page(dict(BUTTON, y=140), doc="two"), origin="site")

    class Loading(Fake):
        def windows(self):
            return [{"window_id": 7, "pid": 43, "title": title}]

        def snapshot(self, window):
            value = super().snapshot(window)
            if value is None:
                raise ComputerBlocked("加载中", "Loading")
            return value

    fake = Loading(top, None, top, top, end, end)
    _, verified = run_browser(
        fake, {"pid": 43, "hwnd": 7, "title": "site"}, before,
        [GO, SCROLL], lambda: None, {},
    )
    assert verified == (title == "site")
    expected = [("click", "btn")]
    if verified:
        expected.append(("scroll", "down"))
    assert fake.calls == expected


def test_slow_landing_backs_off_and_requires_two_matching_reads(monkeypatch):
    from core.web.services import desktop_browser

    now = 0.0
    sleeps = []

    def sleep(seconds):
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    monkeypatch.setattr(desktop_browser, "time", type("Clock", (), {"monotonic": lambda: now, "sleep": sleep}))
    before = dict(page(BUTTON), origin="site")
    top = dict(page(dict(BUTTON, y=500), doc="two"), origin="site")
    end = dict(page(dict(BUTTON, y=140), doc="two"), origin="site")

    class Slow(Fake):
        def snapshot(self, window):
            return before if now < 8 else super().snapshot(window)

    fake = Slow(top, top, end, end)
    assert run(fake, before, GO, SCROLL)[1]
    assert max(sleeps) <= 0.5 and len(sleeps) < 30
    assert fake.calls == [("click", "btn"), ("scroll", "down")]
