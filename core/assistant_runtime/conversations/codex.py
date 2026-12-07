"""Codex desktop GUI adapter. No CLI, chat database, or private app IPC.

Window identity is ephemeral. Each operation rechecks the visible project,
title and a conversation-body anchor. A title alone never admits input.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import re
import time

from core.web.services.personal_assistant_computer_driver import Connection, process_identity
from .foreground import ForegroundError, ForegroundLease, HumanInputMonitor, WindowIdentity

_LINE = re.compile(r'^(\s*)- (?:\[(\d+)\] )?(\w+)(?: ("(?:[^"\\]|\\.)*"))?')
_VALUE = re.compile(r'\bvalue=("(?:[^"\\]|\\.)*")')
_MARKER = re.compile(r'【PA消息:([A-Za-z0-9][A-Za-z0-9_.:-]{0,159})】')
_SPEAKERS = {"你说：": "user", "You said:": "user", "ChatGPT 说：": "assistant",
             "ChatGPT说：": "assistant", "ChatGPT said:": "assistant", "Codex 说：": "assistant"}


class CodexDesktopError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _plain(value):
    return " ".join(value.split())


def _newlines(value):
    return value.replace('\r\n', '\n').replace('\r', '\n')


def marker(request_id):
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", request_id or "") is None:
        raise CodexDesktopError("CONVERSATION_REQUEST_INVALID")
    return f"【PA消息:{request_id}】"


class Snapshot:
    def __init__(self, data):
        self.elements = data.get("elements")
        tree = data.get("tree_markdown")
        if (not isinstance(self.elements, list) or not isinstance(tree, str)
                or len(tree) > 1024 * 1024 or data.get("truncated") is not False):
            raise CodexDesktopError("CODEX_SNAPSHOT_INCOMPLETE")
        self.tree, self.paths, self.text, self.messages = tree, {}, [], []
        roots = [e for e in self.elements if e.get("role") == "Document"
                 and str(e.get("value", "")).startswith("app://")]
        if len(roots) != 1:
            raise CodexDesktopError("CODEX_CHAT_IDENTITY_UNAVAILABLE")
        self.title = roots[0].get("label", "")
        stack, conversation_depth, content_depth = [], None, None
        self.project = ""
        projects = []
        for line in tree.splitlines():
            found = _LINE.match(line)
            if not found:
                continue
            indent, index, role, raw_label = found.groups()
            depth = len(indent)
            try:
                label = json.loads(raw_label) if raw_label else ""
            except ValueError:
                raise CodexDesktopError("CODEX_SNAPSHOT_INVALID") from None
            while stack and stack[-1][0] >= depth:
                stack.pop()
            if content_depth is not None and depth <= content_depth:
                content_depth = None
            if index is not None:
                self.paths[int(index)] = [row[2] for row in stack] + [label]
            if role == 'Image' and label.startswith(('项目：', 'Project: ')):
                in_conversation = any(parent[1:] in {('Group', '对话'), ('Group', 'Conversation')} for parent in stack)
                in_header = any(parent[1:] in {('ToolBar', '聊天工具栏'), ('ToolBar', 'Chat toolbar')} for parent in stack)
                if not in_conversation:
                    if not in_header:
                        raise CodexDesktopError('CODEX_PROJECT_IDENTITY_UNAVAILABLE')
                    projects.append(label[len('项目：'):] if label.startswith('项目：') else label[len('Project: '):])
            if role == "Group" and label in {"对话", "Conversation"}:
                conversation_depth = depth
            elif conversation_depth is not None:
                if depth <= conversation_depth:
                    conversation_depth = None
                elif (content_depth is None and role in {"Text", "Heading", "StaticText"}
                      and label in _SPEAKERS):
                    self.messages.append({"role": _SPEAKERS[label], "text": []})
                elif (role in {"Text", "Heading", "Paragraph", "StaticText", "Group"} and label
                      and content_depth is None
                      and not any(parent[1] in {'Button', 'MenuItem'} for parent in stack)):
                    if role != "Group" or len(label) > 64:
                        self.text.append(label)
                        # A named message node already contains its nested
                        # text. Exclude descendants (including timestamps and
                        # duplicate accessible text), not content-like labels.
                        content_depth = depth
                        if self.messages:
                            self.messages[-1]["text"].append(label)
            stack.append((depth, role, label))
        self.body = "\n".join(self.text)
        if len(projects) > 1:
            raise CodexDesktopError('CODEX_PROJECT_AMBIGUOUS')
        self.project = projects[0] if projects else ''
        if not self.title or not any(e.get("label") in {
                "切换模式，当前模式：Codex", "Switch mode, current mode: Codex"} for e in self.elements):
            raise CodexDesktopError("CODEX_MODE_UNVERIFIED")
        self.busy = any(e.get("role") == "Button" and re.match(
            r"^(停止|Stop\b)", str(e.get("label", "")), re.I) for e in self.elements)
        self.waiting = any(e.get("role") == "Button" and e.get("label") in {
            "批准", "允许一次", "Approve", "Allow once"} for e in self.elements)
        self.fingerprint = _digest([self.project, self.title, self.body, self.busy, self.waiting])

    def matches(self, target):
        return (self.title == target["title"] and self.project == target["project"]
                and len(self.chat_buttons(target['project'], target['title'])) <= 1
                and any(message['role'] == 'user'
                        and _plain(target['anchor']) in _plain('\n'.join(message['text']))
                        for message in self.messages))

    def user_message(self, tag, payload=None, content_hash=None):
        suffix = '\n\n' + tag
        for index, message in enumerate(self.messages):
            if message['role'] != 'user':
                continue
            text = _newlines('\n'.join(message['text']))
            if not text.endswith(suffix):
                continue
            original = text[:-len(suffix)]
            if payload is not None:
                if original != _newlines(payload):
                    continue
                if content_hash is not None and hashlib.sha256(payload.encode()).hexdigest() != content_hash:
                    continue
            elif content_hash is not None and hashlib.sha256(original.encode()).hexdigest() != content_hash:
                continue
            if payload is not None or content_hash is not None:
                return index
        return None

    def chat_buttons(self, project, title):
        matches = []
        for element in self.elements:
            if element.get("role") != "Button" or element.get("label") != title:
                continue
            path = self.paths.get(element.get("element_index"), [])
            if project and not any(p in {f"{project} 中的聊天", f"Chats in {project}"} for p in path):
                continue
            # Prefer the project list over the duplicate recent-chat entry.
            matches.append(element)
        if not project and len(matches) > 1:
            raise CodexDesktopError("CODEX_CHAT_AMBIGUOUS")
        return matches

    def same_chat(self, previous):
        anchors = {'\n'.join(message['text']) for message in previous.messages
                   if message['role'] == 'user' and message['text']}
        return (self.project == previous.project and self.title == previous.title
                and len(self.chat_buttons(previous.project, previous.title)) <= 1
                and any(message['role'] == 'user' and '\n'.join(message['text']) in anchors
                        for message in self.messages))

    def editor(self):
        matches = [e for e in self.elements if e.get("role") == "Edit"
                   and e.get("in_web_content") is True and "set_value" in e.get("actions", [])
                   and e.get("label") in {"和 Codex 一起工作", "Work with Codex"}]
        if len(matches) != 1:
            raise CodexDesktopError("CODEX_COMPOSER_UNAVAILABLE")
        return matches[0]


class CodexDesktopAdapter:
    def __init__(self, monitor=None, *, connection_factory=Connection, lease_factory=ForegroundLease,
                 cancelled=lambda: False):
        self.monitor = monitor if monitor is not None else HumanInputMonitor()
        self._owns_monitor = monitor is None
        self._monitor_started = False
        self.cancelled = cancelled
        self.connection_factory, self.lease_factory = connection_factory, lease_factory

    def close(self):
        if self._owns_monitor and self._monitor_started:
            self.monitor.close()

    @staticmethod
    def _windows(connection):
        result = []
        for row in connection.windows():
            if str(row.get("app_name", "")).lower() not in {"chatgpt.exe", "codex.exe"}:
                continue
            birth, executable = process_identity(row["pid"])
            normalized = str(executable).replace("\\", "/").lower()
            if "openai.codex_" not in normalized and "/codex/" not in normalized:
                continue
            result.append({**row, "hwnd": row["window_id"], "birth": birth, "executable": executable})
        if len(result) > 4:
            raise CodexDesktopError("CODEX_WINDOW_AMBIGUOUS")
        return result

    @staticmethod
    def _snapshot(connection, window):
        birth, executable = process_identity(window["pid"])
        if (birth, executable) != (window["birth"], window["executable"]):
            raise CodexDesktopError("CODEX_WINDOW_CHANGED")
        data, _ = connection.rpc("get_window_state", pid=window["pid"], window_id=window["hwnd"],
            tree_format="both", include_accessibility_tree=True, include_screenshot=False,
            max_elements=5000, timeout_ms=5000)
        return Snapshot(data)

    @staticmethod
    def _click(lease, element):
        frame = element.get("frame") or {}
        if not all(type(frame.get(key)) in (int, float) for key in ("x", "y", "w", "h")):
            raise CodexDesktopError("CODEX_CONTROL_GEOMETRY_UNAVAILABLE")
        if frame["w"] <= 0 or frame["h"] <= 0:
            raise CodexDesktopError("CODEX_CONTROL_GEOMETRY_UNAVAILABLE")
        lease.click(round(frame["x"] + frame["w"] / 2), round(frame["y"] + frame["h"] / 2))

    @staticmethod
    def _wait_read(read, ready, check, seconds=3):
        """Observe rendering without repeating a click, input, or submit."""
        deadline = time.monotonic() + seconds
        while True:
            check()
            value = read()
            check()
            if ready(value) or time.monotonic() >= deadline:
                return value
            time.sleep(0.1)

    @contextmanager
    def _chat(self, target, *, input_required=False, cancelled=lambda: False, restoration=None):
        if self._owns_monitor and not self._monitor_started:
            self.monitor.start()
            self._monitor_started = True
        generation = self.monitor.snapshot()[0]
        external_cancelled = cancelled
        cancelled = lambda: self.cancelled() or external_cancelled() or self.monitor.snapshot()[0] != generation
        with self.connection_factory(lambda: "human_takeover" if cancelled() else "") as connection:
            rows = []
            for window in self._windows(connection):
                snapshot = self._snapshot(connection, window)
                rows.append((window, snapshot))
            # A currently open body match cannot hide another same-name
            # candidate. Public GUI identity has no stable conversation id.
            candidates = []
            for window, snapshot in rows:
                buttons = snapshot.chat_buttons(target['project'], target['title'])
                if len(buttons) > 1:
                    raise CodexDesktopError('CODEX_CHAT_AMBIGUOUS')
                if buttons or (snapshot.project == target['project'] and snapshot.title == target['title']):
                    candidates.append((window, snapshot))
            if len(candidates) > 1:
                raise CodexDesktopError('CODEX_CHAT_AMBIGUOUS')
            direct = [row for row in rows if row[1].matches(target)]
            if len(direct) > 1:
                raise CodexDesktopError("CODEX_CHAT_AMBIGUOUS")
            if len(direct) == 1 and not input_required:
                yield connection, *direct[0], None
                return
            choices = direct or [(w, s) for w, s in rows if len(s.chat_buttons(target["project"], target["title"])) == 1]
            if len(choices) != 1:
                raise CodexDesktopError("CODEX_CHAT_UNAVAILABLE" if not choices else "CODEX_CHAT_AMBIGUOUS")
            window, original = choices[0]
            with self.lease_factory(self.monitor, WindowIdentity(window["hwnd"], window["pid"]),
                    checker=lambda: connection.lease is not None, cancelled=cancelled) as lease:
                snapshot = self._snapshot(connection, window)
                switched = not snapshot.matches(target)
                attempted_switch = False
                try:
                    if len(snapshot.chat_buttons(target['project'], target['title'])) > 1:
                        raise CodexDesktopError('CODEX_CHAT_AMBIGUOUS')
                    if switched:
                        buttons = snapshot.chat_buttons(target["project"], target["title"])
                        if len(buttons) != 1:
                            raise CodexDesktopError("CODEX_CHAT_AMBIGUOUS")
                        if (not original.same_chat(original)
                                or len(snapshot.chat_buttons(original.project, original.title)) != 1):
                            raise CodexDesktopError('CODEX_RESTORE_IDENTITY_UNAVAILABLE')
                        attempted_switch = True
                        self._click(lease, buttons[0])
                        snapshot = self._wait_read(lambda: self._snapshot(connection, window),
                                                   lambda value: value.matches(target), lease.check)
                    if not snapshot.matches(target):
                        raise CodexDesktopError("CODEX_CHAT_BINDING_CHANGED")
                    yield connection, window, snapshot, lease
                finally:
                    # Restore the original chat as well as the original window,
                    # but never navigate after a human takeover.
                    if attempted_switch and not cancelled():
                        try:
                            lease.check()
                            current = self._snapshot(connection, window)
                            if not current.same_chat(original):
                                buttons = current.chat_buttons(original.project, original.title)
                                if len(buttons) != 1:
                                    raise CodexDesktopError('CODEX_RESTORE_UNCONFIRMED')
                                self._click(lease, buttons[0])
                                restored = self._wait_read(lambda: self._snapshot(connection, window),
                                    lambda value: value.same_chat(original), lease.check)
                                if not restored.same_chat(original):
                                    raise CodexDesktopError('CODEX_RESTORE_UNCONFIRMED')
                        except Exception:
                            if not cancelled():
                                if restoration is None:
                                    raise CodexDesktopError('CODEX_RESTORE_UNCONFIRMED') from None
                                restoration['state'] = 'unconfirmed'
            if not cancelled() and not lease.restored:
                if restoration is None:
                    raise CodexDesktopError('CODEX_RESTORE_UNCONFIRMED')
                restoration['state'] = 'unconfirmed'

    @staticmethod
    def _facts(snapshot, outbox):
        receipts = []
        own_only = False
        for item in outbox:
            if item.get("state") not in {"unknown", "reserved", "delivered"}:
                continue
            tag = marker(item["requestId"])
            payload = item.get("text")
            delivery = (item.get('evidence') if item['state'] == 'delivered'
                        else item.get('deliveryEvidence')) or {}
            expected_hash = (delivery.get('canonicalContentHash') if payload is None
                             and delivery.get('source') == 'codex_gui' else None) or item.get('contentHash')
            user_index = snapshot.user_message(tag, payload, expected_hash)
            if user_index is None:
                continue
            replies = []
            for message in snapshot.messages[user_index + 1:]:
                if message['role'] == 'user':
                    break
                replies.append(message)
            replied = not snapshot.busy and any(
                message['role'] == 'assistant' and any(text.strip() for text in message['text'])
                for message in replies)
            receipts.append({"requestId": item["requestId"], "state": "replied" if replied else "delivered", "evidence": {
                "source": "codex_gui", "messageMarker": tag,
                "snapshotDigest": snapshot.fingerprint, "contentHash": item["contentHash"],
                "canonicalContentHash": hashlib.sha256(_newlines(payload).encode()).hexdigest()
                    if payload is not None else expected_hash}})
            own_only = user_index == len(snapshot.messages) - 1
        facts = {"busy": snapshot.busy, "waiting": snapshot.waiting,
                 "summary": snapshot.body[-2400:], "source": "codex_gui"}
        return {"fingerprint": snapshot.fingerprint, "facts": facts, "receipts": receipts,
                "baseline": snapshot.busy or own_only}

    def observe(self, target, outbox, *, cancelled=lambda: False):
        restoration = {}
        with self._chat(target, cancelled=cancelled, restoration=restoration) as (_, _, snapshot, _):
            result = self._facts(snapshot, outbox)
        if restoration.get('state') == 'unconfirmed':
            result['restoreState'] = 'unconfirmed'
        return result

    @staticmethod
    def _draft(connection, window, editor):
        data, _ = connection.rpc("page", accept_text=True, action="query_dom", pid=window["pid"],
            window_id=window["hwnd"], css_selector="[role=textbox]", attributes=["id", "name", "value"])
        rows = [line for line in data.get("text", "").splitlines()
                if line.lstrip().startswith('- Edit ')]
        if len(rows) != 1 or json.dumps(editor["label"], ensure_ascii=False) not in rows[0]:
            raise CodexDesktopError("CODEX_DRAFT_UNVERIFIED")
        value = _VALUE.search(rows[0])
        if value is None:
            raise CodexDesktopError("CODEX_DRAFT_UNVERIFIED")
        return json.loads(value[1])

    def send(self, target, text, request_id, reserve, *, cancelled=lambda: False, observation_matches=None):
        restoration = {}
        result = self._send(target, text, request_id, reserve, cancelled=cancelled, restoration=restoration,
                            observation_matches=observation_matches)
        if restoration.get('state') == 'unconfirmed':
            # Keep any confirmed send evidence even if restoring the previous
            # chat failed. The engine can expose this independent failure.
            result['restoreState'] = 'unconfirmed'
        return result

    def _send(self, target, text, request_id, reserve, *, cancelled, restoration, observation_matches):
        try:
            with self._chat(target, input_required=True, cancelled=cancelled,
                            restoration=restoration) as (connection, window, snapshot, lease):
                if snapshot.busy:
                    return {"state": "busy"}
                if snapshot.waiting:
                    return {"state": "waiting_human"}
                editor = snapshot.editor()
                draft = self._draft(connection, window, editor)
                # Chromium's empty contenteditable DocumentRange includes its
                # final paragraph newline. Spaces and additional newlines are
                # user drafts and must be left untouched.
                if draft not in {"", "\n"}:
                    return {"state": "draft"}
                self._click(lease, editor)
                snapshot = self._snapshot(connection, window)
                if not snapshot.matches(target):
                    raise CodexDesktopError('CODEX_CHAT_BINDING_CHANGED')
                if snapshot.busy or snapshot.waiting:
                    return {'state': 'busy' if snapshot.busy else 'waiting_human'}
                # Clicking the right top-level window does not prove that its
                # composer owns keyboard focus. Bind its exact UIA identity
                # before reserving, then check it for every input batch.
                editor = snapshot.editor()
                with lease.editor_focus(editor):
                    if self._draft(connection, window, editor) not in {'', '\n'}:
                        return {'state': 'draft'}
                    snapshot = self._snapshot(connection, window)
                    if not snapshot.matches(target):
                        raise CodexDesktopError('CODEX_CHAT_BINDING_CHANGED')
                    if snapshot.busy or snapshot.waiting:
                        return {'state': 'busy' if snapshot.busy else 'waiting_human'}
                    lease.check()
                    if observation_matches is not None and not observation_matches(snapshot.fingerprint):
                        return {"state": "observation_changed"}
                    if not reserve().get("acquired"):
                        return {"state": "already_reserved"}
                    payload = _newlines(text) + '\n\n' + marker(request_id)
                    lease.type_text(payload)
                    snapshot = self._snapshot(connection, window)
                    if not snapshot.matches(target):
                        return {"state": "unknown"}
                    expected = {payload, payload + '\n'}
                    if self._wait_read(lambda: self._draft(connection, window, snapshot.editor()),
                                       lambda value: value in expected, lease.check) not in expected:
                        return {"state": "unknown"}
                    snapshot = self._snapshot(connection, window)
                    if not snapshot.matches(target) or snapshot.busy or snapshot.waiting:
                        return {"state": "unknown"}
                    lease.press_enter()
                snapshot = self._wait_read(lambda: self._snapshot(connection, window),
                    lambda value: not value.matches(target) or value.user_message(marker(request_id), text) is not None, lease.check)
                if snapshot.matches(target) and snapshot.user_message(marker(request_id), text) is not None:
                    return {"state": "delivered", "evidence": {"source": "codex_gui",
                        "messageMarker": marker(request_id), "snapshotDigest": snapshot.fingerprint,
                        "contentHash": hashlib.sha256(text.encode()).hexdigest(),
                        "canonicalContentHash": hashlib.sha256(_newlines(text).encode()).hexdigest()}}
                return {"state": "unknown"}
        except ForegroundError as error:
            if error.code == "FOREGROUND_HUMAN_ACTIVE":
                return {"state": "waiting_idle"}
            raise
