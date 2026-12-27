"""Single-window actions. A batch never guesses a new target after a UI change."""
from __future__ import annotations

from hashlib import sha256
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .personal_assistant_computer_driver import ComputerBlocked

StepName = Literal["click", "set_value", "type_text", "scroll", "click_at",
                   "right_click", "double_click", "drag"]
OBSERVATION_ACTIONS = frozenset(get_args(StepName)) | {"sequence"}
_WRITES = {"set_value", "type_text"}
_CONTROLS = _WRITES | {"click"}
_PIXELS = {"click_at", "right_click", "double_click", "drag"}


class DesktopStep(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: StepName
    element_id: str = Field(default="", max_length=6)
    text: str = Field(default="", max_length=2000)
    x: int | None = Field(default=None, ge=0, le=20000)
    y: int | None = Field(default=None, ge=0, le=20000)
    to_x: int | None = Field(default=None, ge=0, le=20000)
    to_y: int | None = Field(default=None, ge=0, le=20000)
    expect: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def check_fields(self):
        if self.action in _CONTROLS and not self.element_id.isdecimal():
            raise ValueError("element_id")
        if self.action in _PIXELS and (self.x is None or self.y is None):
            raise ValueError("coordinates")
        if self.action == "drag" and (self.to_x is None or self.to_y is None):
            raise ValueError("destination")
        if self.action == "scroll" and self.text not in {"up", "down", "left", "right"}:
            raise ValueError("direction")
        if any(ord(c) < 32 and c not in "\n\r\t" for c in self.text + self.expect):
            raise ValueError("control character")
        return self


def parse_steps(action, steps, **fields) -> list[DesktopStep]:
    raw = steps if action == "sequence" else [dict(action=action, **fields)]
    try:
        if not isinstance(raw, list) or not 1 <= len(raw) <= 6:
            raise ValueError
        parsed = [DesktopStep.model_validate(item) for item in raw]
        if any(pixel_step(step) for step in parsed[1:]):
            raise ValueError  # No reuse of stale pixels after another action.
        for step in parsed[:-1]:
            if step.action not in _WRITES and not step.expect.strip():
                raise ValueError
        return parsed
    except (ValidationError, ValueError):
        raise ComputerBlocked("动作参数无效；连续操作限 1–6 步，非文本中间步骤必须指定新出现的 expect。",
                              "Invalid action. Use 1–6 steps and specify newly visible expect text before continuing.") from None


def _identity(row):
    return tuple(row.get(key) for key in ("role", "label", "parent_index", "frame", "control_id"))


def _visible(snapshot, expected):
    return any(expected in str(row.get(key) or "") for row in snapshot["elements"]
               if isinstance(row, dict) for key in ("label", "value"))


def _target(step, snapshot):
    if step.action not in _CONTROLS:
        return None
    index = int(step.element_id)
    rows = snapshot["elements"]
    if index >= len(rows) or not isinstance(rows[index], dict) or not rows[index].get("element_token"):
        raise ComputerBlocked("目标控件编号无效，请重新观察。", "Invalid control. Observe again.")
    return rows[index]


def pixel_step(step):
    return step.action in _PIXELS


def frame_digest(snapshot):
    pictures = snapshot.get("images")
    if not pictures or len(pictures) != 1:
        return None
    content = pictures[0].get("data")
    return sha256(content.encode()).digest() if isinstance(content, str) and content else None


def run_steps(connection, window, before, steps, guard, progress):
    original = before
    targets = [_target(step, original) for step in steps]
    for index, (step, target) in enumerate(zip(steps, targets)):
        if index:
            fresh = connection.snapshot(window)
            guard()
            if fresh["incomplete"] or fresh["fingerprint"] != before["fingerprint"]:
                raise ComputerBlocked("两步之间窗口发生了变化，请重新观察。", "Window changed between steps. Observe again.")
            before = fresh
        element = _target(step, before)
        if target is not None and _identity(element) != _identity(target):
            raise ComputerBlocked("目标控件已变化，请重新观察。", "Target control changed. Observe again.")
        x11 = before.get("modality") == "x11_window_screenshot"
        wheel = x11 and step.action == "scroll"
        if wheel and (step.x is None) != (step.y is None):
            raise ComputerBlocked("滚动位置需要同时指定 x 和 y。", "Specify both x and y for scrolling.")
        if pixel_step(step) or (wheel and step.x is not None):
            w, h = before.get("size", (None, None))
            if (type(w) is not int or type(h) is not int or step.x >= w or step.y >= h
                    or (step.action == "drag" and (step.to_x >= w or step.to_y >= h))):
                raise ComputerBlocked("坐标超出当前截图范围。", "Coordinates outside the current image.")
        expected = None
        guard()
        progress["dispatching"] = True
        if wheel:
            connection.gesture(window, "scroll", step.x, step.y, None, None, direction=step.text)
        elif step.action == "click_at":
            connection.click_at(window, step.x, step.y, before.get("capture_id") or "")
        elif step.action in _PIXELS:
            connection.gesture(window, step.action, step.x, step.y, step.to_x, step.to_y)
        else:
            expected = connection.act(window, step.action, element, step.text)
        progress.update(dispatching=False, executed=index + 1)
        guard()
        if x11 or (before.get("modality") == "chromium_document" and step.action == "click"):
            # Navigation may replace the document and window title. Require a
            # new observation rather than assuming success or replaying input.
            return None, False
        after = connection.snapshot(window)
        guard()
        verified = not after["incomplete"]
        if step.action in _WRITES:
            same = [row for row in after["elements"] if isinstance(row, dict) and _identity(row) == _identity(element)]
            verified = (verified and isinstance(expected, str) and len(same) == 1
                        and isinstance(same[0].get("value"), str)
                        and same[0]["value"].replace("\r\n", "\n") == expected.replace("\r\n", "\n"))
        else:
            verified = verified and bool(step.expect.strip())
        if step.expect:
            verified = verified and not _visible(before, step.expect) and _visible(after, step.expect)
        if not verified:
            return after, False
        before = after
    return before, True
