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
