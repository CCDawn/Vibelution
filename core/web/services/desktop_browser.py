"""Semantic batches over the current Chromium document. No script or navigation API."""

from __future__ import annotations

import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .personal_assistant_computer_driver import ComputerBlocked


class UnresolvedControl(ComputerBlocked):
    """A complete document was read, but no unique label could be used."""


class BrowserStep(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["set_value", "click", "scroll"]
    label: str = Field(default="", max_length=120)
    text: str = Field(default="", max_length=128)

    @model_validator(mode="after")
    def validate_step(self):
        if self.action == "scroll":
            if self.label or self.text not in {"up", "down"}:
                raise ValueError("direction")
        elif not self.label.strip() or not self.label.isprintable():
            raise ValueError("label")
        elif self.action == "set_value":
            if not self.text or not self.text.isascii() or not self.text.isprintable():
                raise ValueError("text")
        elif self.text:
            raise ValueError("click")
        return self


def parse_batch(steps):
    parsed = [BrowserStep.model_validate(item) for item in steps]
    if not 1 <= len(parsed) <= 6:
        raise ValueError("batch")
    controls = parsed
    if parsed[-1].action == "scroll":
        controls = parsed[:-1]
        if controls and controls[-1].action != "click":
            raise ValueError("scroll")
    if any(step.action != "set_value" for step in controls[:-1]):
        raise ValueError("batch")
    return parsed


def check_document(snapshot):
    if (
        snapshot.get("modality") != "chromium_document"
        or not snapshot.get("document")
        or snapshot["incomplete"]
    ):
        raise ComputerBlocked(
            "仅支持唯一可见的 Chrome 或 Chromium 网页。",
            "A single visible Chromium web page is required.",
        )


def _targets(snapshot, steps):
    found = []
    for step in steps:
        label = step.label.strip().casefold()
        matches = [
            row
            for row in snapshot["elements"]
            if step.action in row.get("actions", ())
            and label
            in (row["label"].strip().casefold(), row["name"].strip().casefold())
        ]
        if len(matches) != 1:
            raise UnresolvedControl(
                "控件未找到或名称重复。请用 browser 读取当前页，按完整分组标签定位。",
                "Missing or ambiguous control. Inspect with browser and use the full grouped label.",
            )
        found.append(matches[0])
    if (
        len({r["control_id"] for r in found}) != len(found)
        or len({r["group"] for r in found}) != 1
    ):
        raise ComputerBlocked(
            "请勿重复或跨表单操作。", "Duplicate or cross-form targets are not allowed."
        )
    return found


def _scrolled(before, after, direction):
    if (
        before["document"] != after["document"]
        or before["viewport"] != after["viewport"]
    ):
        return False
    positions = {
        row["control_id"]: row["y"] for row in before["elements"] if "y" in row
    }
    sign = 1 if direction == "down" else -1
    return any(
        row.get("control_id") in positions
        and "y" in row
        and sign * (positions[row["control_id"]] - row["y"]) > 2
        for row in after["elements"]
    )


def _read_scroll(connection, window, before, direction, guard):
    # Chromium animates a wheel gesture. Observe until the accessible layout
    # settles, never send additional ticks to try to obtain a positive receipt.
    previous = None
    for _ in range(3):
        guard()
        time.sleep(0.1)
        guard()
        after = connection.snapshot(window)
        guard()
        check_document(after)
        if (
            after["document"] != before["document"]
            or after["viewport"] != before["viewport"]
        ):
            return None, False
        if previous == after["fingerprint"]:
            return after, _scrolled(before, after, direction)
        previous = after["fingerprint"]
    return after, _scrolled(before, after, direction)


def _read_click(connection, window, before, guard, *, follow_scroll):
    # Never re-click. A changed title cannot safely be followed under an old window match.
    deadline = time.monotonic() + (10.0 if follow_scroll else 2.5)
    interval = 0.12
    landing = None
    allow_gap = follow_scroll
    while True:
        guard()
        try:
            after = connection.snapshot(window)
        except ComputerBlocked:
            # Chromium can detach the old accessibility tree before publishing
            # the new one. Only re-read, once, with the original window pinned.
            if not allow_gap or time.monotonic() >= deadline:
                return None, False
            guard()
            if not any(
                row.get("window_id") == window["hwnd"]
                and row.get("pid") == window["pid"] and row.get("title") == window["title"]
                for row in connection.windows()
            ):
                return None, False
            landing = None
            allow_gap = False
            time.sleep(0.12)
            continue
        try:
            check_document(after)
        except ComputerBlocked:
            return None, False
        guard()
        if follow_scroll and (not before.get("origin") or before["origin"] != after.get("origin")):
            return None, False
        if after["document"] != before["document"] and after["elements"]:
            if not follow_scroll or landing == after["fingerprint"]:
                return after, True
            # Do not dispatch during a redirect or while the page is still drawing.
            landing = after["fingerprint"]
        else:
            landing = None
        if time.monotonic() >= deadline:
            return after, False
        # Back off while the original page remains. Once a candidate lands,
        # confirm it promptly without repeating the approved click.
        time.sleep(interval if landing is None else 0.12)
        if follow_scroll:
            interval = min(0.5, interval * 1.5)


def run_browser(connection, window, before, steps, guard, progress):
    """Resolve all selectors once, then revalidate target IDs and read back each write."""
    check_document(before)
    batch = parse_batch(steps)
    controls = batch[:-1] if batch[-1].action == "scroll" else batch
    original = _targets(before, controls) if controls else []
    written = {}
    for index, step in enumerate(batch):
        scroll = step.action == "scroll"
        if not scroll:
            row = original[index] if not index else _targets(before, controls)[index]
            if (
                row["control_id"] != original[index]["control_id"]
                or row["label"] != original[index]["label"]
            ):
                raise ComputerBlocked(
                    "网页控件已变化，请重新核对。",
                    "Page control changed. Inspect again.",
                )
        guard()
        progress["dispatching"] = True
        if scroll:
            connection.browser_scroll(window, step.text)
        else:
            connection.act(window, step.action, row, step.text)
        progress.update(dispatching=False, executed=index + 1)
        guard()
        if step.action == "click":
            follow_scroll = index + 1 < len(batch)
            after, verified = _read_click(connection, window, before, guard, follow_scroll=follow_scroll)
            if not follow_scroll or not verified:
                return after, verified
            # The next step can only be the explicitly approved wheel action.
            # The driver checks this exact landing fingerprint again at dispatch.
            before = after
            continue
        if scroll:
            return _read_scroll(connection, window, before, step.text, guard)
        after = connection.snapshot(window)
        guard()
        check_document(after)
        written[row["control_id"]] = step.text
        values = {r["control_id"]: r.get("value") for r in after["elements"]}
        if after["document"] != before["document"]:
            return None, False
        if any(values.get(k) != v for k, v in written.items()):
            return after, False
        before = after
    return before, True


def usable(snapshot):
    return any(
        row.get("actions") or (row.get("role") == "heading" and row.get("label"))
        for row in snapshot["elements"]
    )
