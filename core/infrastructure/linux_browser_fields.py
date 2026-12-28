"""Chromium's AT-SPI web documents expose Text without EditableText.

Only a visible, ordinary HTML text field inside the selected document may
receive printable keys. Never target browser chrome, password or file controls.
"""

from __future__ import annotations

import hashlib
import json
import time
from urllib.parse import urlsplit


def _walk(root, *, documents=False):
    """Bound tree and bus traversal. Do not descend into embedded documents."""
    stack = [(root, 0, "")]
    form_index = 0
    seen = set()
    while stack:
        node, depth, group = stack.pop()
        if (
            node is None
            or node.app.bus_name != root.app.bus_name
            or node.path in seen
            or depth > 48
            or len(seen) >= 1800
        ):
            raise ValueError
        seen.add(node.path)
        role = node.get_role().value_nick
        if node != root and role == "document-web":
            if documents:
                yield node, group
            continue
        if role in ("terminal", "password-text"):
            continue
        if not documents:
            if role == "form" or (role == "section" and node.get_attributes().get("tag") == "form"):
                form_index += 1
                group = f"form {form_index}"
            elif role == "heading":
                group = "heading"
            yield node, group
        count = node.get_child_count()
        if count < 0 or len(stack) + len(seen) + count > 1800:
            raise ValueError
        stack.extend((node.get_child_at_index(i), depth + 1, group) for i in reversed(range(count)))


def _visible(state, states):
    return state.contains(states.VISIBLE) and state.contains(states.SHOWING) and not state.contains(states.DEFUNCT)


def _field(node, states):
    node.clear_cache()
    state = node.get_state_set()
    if (
        node.get_role().value_nick not in ("entry", "text")
        or not _visible(state, states)
        or not state.contains(states.EDITABLE)
        or not state.contains(states.ENABLED)
        or not state.contains(states.SENSITIVE)
        or state.contains(states.READ_ONLY)
    ):
        return False
    attrs = node.get_attributes()
    return attrs.get("tag") == "textarea" or (
        attrs.get("tag") == "input" and attrs.get("text-input-type") in ("text", "search", "email", "tel", "url")
    )


class TextUpdating(ValueError):
    """The text and its advertised length came from different revisions."""


def _text(node, atspi):
    count = atspi.Text.get_character_count(node)
    if not 0 <= count <= 8000:
        raise ValueError
    value = atspi.Text.get_text(node, 0, count)
    if not isinstance(value, str) or len(value) > 8000:
        raise ValueError
    if len(value) != count:
        raise TextUpdating
    return value


def _uri(document):
    uri = document.get_document_attributes().get("URI", "")
    if not uri.startswith(("https://", "http://")):
        raise ValueError
    return uri


def web_snapshot(window, root, atspi):
    states = atspi.StateType
    docs = [n for n, _ in _walk(root, documents=True) if _visible(n.get_state_set(), states)]
    if len(docs) != 1:
        raise ValueError
    doc = docs[0]
    uri = _uri(doc)
    # The parent may compare origins for an approved post-navigation scroll.
    # Do not send an address, credentials or query string up the pipe.
    parts = urlsplit(uri)
    origin = None
    if parts.hostname and parts.username is None:
        origin = hashlib.sha256(f"{parts.scheme}://{parts.netloc}".encode()).hexdigest()
    controls = {}
    rows = []
    viewport = doc.get_extents(atspi.CoordType.SCREEN)
    for node, group in _walk(doc):
        role = node.get_role().value_nick
        if role not in ("entry", "text", "push-button", "link", "check-box", "radio-button", "heading"):
            continue
        node.clear_cache()
        state = node.get_state_set()
        if not _visible(state, states):
            continue
        attrs = node.get_attributes()
        # Chromium also advertises the file picker as an input push-button
        # without a type. Its accessible name can contain local filenames.
        if (
            role == "push-button"
            and attrs.get("tag") == "input"
            and attrs.get("text-input-type") not in ("button", "submit")
        ):
            continue
        identity = node.app.bus_name + ":" + node.path
        row = {"control_id": identity, "element_token": identity, "role": role, "actions": []}
        press = None
        if role in ("entry", "text"):
            if not _field(node, states) or not node.get_text_iface():
                continue
            row.update(value=_text(node, atspi), actions=["set_value", "type_text"])
        elif (
            role != "heading"
            and state.contains(states.ENABLED)
            and state.contains(states.SENSITIVE)
            and node.get_action_iface()
        ):
            for index in range(min(node.get_n_actions(), 10)):
                if node.get_action_name(index).casefold() in ("press", "click", "jump"):
                    press = index
                    row.update(actions=["click"], checked=state.contains(states.CHECKED))
                    break
        name = node.get_name() or attrs.get("placeholder") or attrs.get("html-input-name") or ""
        row.update(label=name[:240], group=group, name=name[:240])
        if len(rows) < 80:
            rect = node.get_extents(atspi.CoordType.SCREEN)
            if rect.width > 0 and rect.height > 0:
                row["y"] = rect.y
        if group:
            row["label"] = f"[{group}] {row['label']}"
        rows.append(row)
        controls[identity] = (row, node, press)

    # Prioritize fields and their buttons over potentially hundreds of navigation links.
    def priority(row):
        if row["role"] not in ("link", "heading"):
            return 0
        return 1 if row["label"].startswith("[heading]") else 2

    rows.sort(key=priority)
    bounds = [viewport.x, viewport.y, viewport.width, viewport.height]
    document = hashlib.sha256(json.dumps([doc.app.bus_name, doc.path, uri]).encode()).hexdigest()
    key = json.dumps([window, document, bounds, rows], sort_keys=True).encode()
    return {
        "elements": rows,
        "incomplete": False,
        "images": [],
        "modality": "chromium_document",
        "document": document,
        "origin": origin,
        "viewport": bounds,
        "fingerprint": hashlib.sha256(key).hexdigest(),
    }, controls


def send_text(text, check, send):
    if not 1 <= len(text) <= 128 or any(not " " <= char <= "~" for char in text):
        raise ValueError
    for i, char in enumerate(text):
        check(text[:i])
        send(char)
    check(text)


class SuggestionPending(ValueError):
    """The X11 notification has no matching accessible frame yet."""


def field_suggestion(node, atspi, pid, bounds):
    """Match a Chromium-owned, non-overlapping suggestion list without reading its items."""
    app = node.get_application()
    states = atspi.StateType
    node.clear_cache()
    if (
        not app or pid != app.get_process_id() or app.app.bus_name != node.app.bus_name
        or not node.get_state_set().contains(states.FOCUSED)
    ):
        return False
    field = node.get_extents(atspi.CoordType.SCREEN)
    x, y, w, h = bounds
    if (
        min(field.width, field.height, w, h) <= 0
        or x >= field.x + field.width or x + w <= field.x
        or not (0 <= y - field.y - field.height <= 4 or 0 <= field.y - y - h <= 4)
    ):
        return False
    app.clear_cache()
    for i in range(min(128, app.get_child_count())):
        frame = app.get_child_at_index(i)
        if not frame or frame.app.bus_name != node.app.bus_name or frame.get_role().value_nick != "frame":
            continue
        frame.clear_cache()
        if frame.get_child_count() != 1 or not _visible(frame.get_state_set(), states):
            continue
        rect = frame.get_extents(atspi.CoordType.SCREEN)
        if (rect.x, rect.y, rect.width, rect.height) != bounds:
            continue
        box = frame.get_child_at_index(0)
        if not box:
            raise SuggestionPending
        if box.app.bus_name != node.app.bus_name or box.get_role().value_nick != "list-box":
            return False
        box.clear_cache()
        if not _visible(box.get_state_set(), states):
            raise SuggestionPending
        return True
    raise SuggestionPending


def fill(node, args, old, atspi, x11, guard):
    """Set a verified selection or append at its end. Abort on any focus or prefix drift."""
    value = args["value"]
    append = args["action"] == "type_text"
    if append and not value.startswith(old):
        raise ValueError
    base = old if append else ""
    text = value[len(base) :]
    keys = x11.printable_keys(text)
    guard()
    if not _field(node, atspi.StateType) or _text(node, atspi) != old or not node.grab_focus():
        raise ValueError
    deadline = time.monotonic() + 0.3
    while True:
        guard()
        if not _field(node, atspi.StateType) or _text(node, atspi) != old:
            raise ValueError
        if node.get_state_set().contains(atspi.StateType.FOCUSED):
            break
        if time.monotonic() >= deadline:
            raise ValueError
        time.sleep(0.012)

    def focused():
        guard()
        if not _field(node, atspi.StateType) or not node.get_state_set().contains(atspi.StateType.FOCUSED):
            raise ValueError

    if old:
        if append:
            if not atspi.Text.set_caret_offset(node, len(old)):
                raise ValueError
        else:
            select = atspi.Text.set_selection if atspi.Text.get_n_selections(node) else None
            if not (select(node, 0, 0, len(old)) if select else atspi.Text.add_selection(node, 0, len(old))):
                raise ValueError
        time.sleep(0.03)

    def check(prefix):
        expected = base + prefix if prefix else old
        deadline = time.monotonic() + 0.5
        while True:
            focused()
            # Chromium delivers text, selection and caret notifications separately.
            # Wait for them to agree before sending the next character, never resend.
            try:
                current = _text(node, atspi)
            except TextUpdating:
                current = None
            if current == expected:
                selections = atspi.Text.get_n_selections(node)
                if not prefix and old and not append:
                    if selections != 1:
                        raise ValueError
                    selected = atspi.Text.get_selection(node, 0)
                    if (selected.start_offset, selected.end_offset) != (0, len(old)):
                        raise ValueError
                    return
                if not selections and atspi.Text.get_caret_offset(node) == len(base + prefix):
                    return
            if time.monotonic() >= deadline:
                raise ValueError
            time.sleep(0.012)

    send_text(text, check, lambda ch: x11.key(args["xid"], keys[ch]))
