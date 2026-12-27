"""Semantic batches over the current Chromium document. No script or navigation API."""

from __future__ import annotations

import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .personal_assistant_computer_driver import ComputerBlocked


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
    if not 1 <= len(parsed) <= 6 or any(
        step.action != "set_value" for step in parsed[:-1]
    ):
        raise ValueError("batch")
    if len(parsed) > 1 and parsed[-1].action == "scroll":
        raise ValueError("scroll")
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
            raise ComputerBlocked(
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


def _read_click(connection, window, before, guard):
    # Never re-click. A changed title cannot safely be followed under an old window match.
    deadline = time.monotonic() + 2.5
    while True:
        guard()
        try:
            after = connection.snapshot(window)
            check_document(after)
        except ComputerBlocked:
            return None, False
        guard()
        if after["document"] != before["document"] and after["elements"]:
            return after, True
        if time.monotonic() >= deadline:
            return after, False
        time.sleep(0.12)


def run_browser(connection, window, before, steps, guard, progress):
    """Resolve all selectors once, then revalidate target IDs and read back each write."""
    check_document(before)
    batch = parse_batch(steps)
    scroll = batch[0].action == "scroll"
    original = [] if scroll else _targets(before, batch)
    written = {}
    for index, step in enumerate(batch):
        if not scroll:
            row = original[index] if not index else _targets(before, batch)[index]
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
            return _read_click(connection, window, before, guard)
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
