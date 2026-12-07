"""GUI admission proofs, independent of a running Codex or paid provider."""
from contextlib import contextmanager
import hashlib
import json
from types import SimpleNamespace

import pytest

from core.assistant_runtime.conversations.codex import (
    CodexDesktopAdapter, CodexDesktopError, Snapshot, marker,
)
from core.assistant_runtime.conversations.foreground import ForegroundError
from core.assistant_runtime.conversations import SubscriptionStore


TARGET = {"kind": "codex_desktop", "app": "codex", "project": "Demo", "title": "Review", "anchor": "owned anchor"}


def state(body="owned anchor", *, title="Review", project="Demo", busy=False, truncated=False):
    elements = [{"role": "Document", "label": title, "value": "app://-/index.html"},
                {"role": "Button", "label": "切换模式，当前模式：Codex"},
                {"role": "Edit", "label": "和 Codex 一起工作", "in_web_content": True,
                 "actions": ["set_value"], "frame": {"x": 100, "y": 200, "w": 400, "h": 40}}]
    if busy:
        elements.append({"role": "Button", "label": "停止"})
    tree = '\n'.join([
        '- Window "ChatGPT"',
        '  - [0] Document ' + json.dumps(title),
        '    - ToolBar "聊天工具栏"',
        '      - Image ' + json.dumps('项目：' + project, ensure_ascii=False),
        '    - List "Demo 中的聊天"',
        '      - [7] Button "Review"',
        '    - Group "对话"',
        '      - Text "你说："',
        '      - Text ' + json.dumps(body, ensure_ascii=False),
        '        - Text "12:30"',
        '    - Group "输入"',
    ])
    return {"elements": elements, "tree_markdown": tree, "truncated": truncated}


def test_identity_requires_project_title_and_body_anchor():
    snapshot = Snapshot(state())
    assert snapshot.matches(TARGET)
    assert not Snapshot(state(title="Another")).matches(TARGET)
    assert not Snapshot(state(project="Another")).matches(TARGET)
    assert not Snapshot(state(body="some other conversation")).matches(TARGET)
    assert snapshot.body == "owned anchor"


def test_truncated_tree_and_unverified_mode_never_admit_input():
    with pytest.raises(CodexDesktopError, match="INCOMPLETE"):
        Snapshot(state(truncated=True))
    raw = state()
    raw["elements"] = raw["elements"][:1]
    with pytest.raises(CodexDesktopError, match="MODE_UNVERIFIED"):
        Snapshot(raw)


def test_sidebar_anchor_does_not_count_as_conversation_identity():
    raw = state(body="unrelated")
    raw["tree_markdown"] = raw["tree_markdown"].replace('List "Demo', 'List "owned anchor Demo')
    assert not Snapshot(raw).matches(TARGET)


def test_duplicate_recent_entry_does_not_replace_project_path():
    raw = state()
    raw["elements"] += [{"role": "Button", "label": "Review", "element_index": 7},
                        {"role": "Button", "label": "Review", "element_index": 8}]
    raw["tree_markdown"] += '\n    - List "Recent"\n      - [8] Button "Review"'
    assert [row["element_index"] for row in Snapshot(raw).chat_buttons("Demo", "Review")] == [7]
    with pytest.raises(CodexDesktopError, match="AMBIGUOUS"):
        Snapshot(raw).chat_buttons("", "Review")


class Monitor:
    def snapshot(self):
        return 0, 60


class Lease:
    def __init__(self):
        self.typed, self.entered, self.clicked = [], 0, 0
        self.restored = True

    def check(self):
        pass

    @contextmanager
    def editor_focus(self, editor):
        yield

    def click(self, x, y):
        self.clicked += 1

    def type_text(self, text):
        self.typed.append(text)

    def press_enter(self):
        self.entered += 1


def adapter(monkeypatch, snapshot=None):
    instance = CodexDesktopAdapter(Monitor())
    lease = Lease()

    @contextmanager
    def chat(*args, **kwargs):
        yield object(), {"pid": 1, "hwnd": 2}, snapshot or Snapshot(state()), lease

    monkeypatch.setattr(instance, "_chat", chat)
    return instance, lease


@pytest.mark.parametrize("draft", ["user draft", " ", "\n\n", " \n"])
def test_existing_draft_is_preserved_before_reservation(monkeypatch, draft):
    instance, lease = adapter(monkeypatch)
    monkeypatch.setattr(instance, "_draft", lambda *args: draft)
    assert instance.send(TARGET, "work", "r1", lambda: pytest.fail("must not reserve")) == {"state": "draft"}
    assert not lease.typed and not lease.entered


def test_busy_target_is_not_interrupted(monkeypatch):
    instance, lease = adapter(monkeypatch, Snapshot(state(busy=True)))
    assert instance.send(TARGET, "work", "r1", lambda: pytest.fail("must not reserve")) == {"state": "busy"}
    assert not lease.clicked


def test_send_requires_empty_draft_then_exact_readback_and_visible_message(monkeypatch):
    instance, lease = adapter(monkeypatch)
    payload = 'work\n\n' + marker("r1")
    drafts = iter(["\n", "\n", payload + "\n"])
    snapshots = iter([Snapshot(state()), Snapshot(state()), Snapshot(state()), Snapshot(state()),
                      Snapshot(message_state([('user', payload)]))])
    monkeypatch.setattr(instance, "_draft", lambda *args: next(drafts))
    monkeypatch.setattr(instance, "_snapshot", lambda *args: next(snapshots))
    reserved = []
    def reserve():
        reserved.append(True)
        return {"acquired": True}
    receipt = instance.send(TARGET, "work", "r1", reserve)
    assert receipt["state"] == "delivered"
    assert receipt["evidence"]["contentHash"] == hashlib.sha256(b"work").hexdigest()
    assert reserved == [True] and lease.typed == [payload] and lease.entered == 1


def test_chat_switch_during_typing_never_submits(monkeypatch):
    instance, lease = adapter(monkeypatch)
    monkeypatch.setattr(instance, "_draft", lambda *args: "")
    snapshots = iter([Snapshot(state()), Snapshot(state()), Snapshot(state(title='Other'))])
    monkeypatch.setattr(instance, "_snapshot", lambda *args: next(snapshots))
    assert instance.send(TARGET, "work", "r1", lambda: {"acquired": True})["state"] == "unknown"
    assert lease.entered == 0


def test_missing_draft_value_cannot_be_inferred_from_snapshot():
    class Connection:
        def rpc(self, *args, **kwargs):
            return {"text": '- Edit "和 Codex 一起工作" [name="和 Codex 一起工作"]'}, []
    with pytest.raises(CodexDesktopError, match="DRAFT_UNVERIFIED"):
        CodexDesktopAdapter._draft(Connection(), {"pid": 1, "hwnd": 2}, {"label": "和 Codex 一起工作"})


def test_unknown_send_reconciles_only_exact_payload_and_marker():
    row = {"state": "unknown", "requestId": "r1", "text": "work", "contentHash": hashlib.sha256(b"work").hexdigest()}
    assert not CodexDesktopAdapter._facts(Snapshot(state("owned anchor " + marker("r1"))), [row])["receipts"]
    own = CodexDesktopAdapter._facts(Snapshot(message_state([('user', 'work\n\n' + marker('r1'))])), [row])
    assert len(own["receipts"]) == 1 and own["baseline"]
    reply = CodexDesktopAdapter._facts(Snapshot(message_state([
        ('user', 'work\n\n' + marker('r1')), ('assistant', 'new reply')])), [row])
    assert len(reply["receipts"]) == 1 and not reply["baseline"]


def test_only_actual_assistant_after_original_user_marker_confirms_reply():
    row = {"state": "delivered", "requestId": "r1", "text": None, "contentHash": hashlib.sha256(b"work").hexdigest()}
    raw = message_state([('user', 'work\n\n' + marker('r1'))])
    assert CodexDesktopAdapter._facts(Snapshot(raw), [row])["receipts"][0]["state"] == "delivered"
    raw["tree_markdown"] = raw["tree_markdown"].replace('    - Group "输入"',
        '      - Text "ChatGPT说："\n      - Text "verified reply"\n    - Group "输入"')
    assert CodexDesktopAdapter._facts(Snapshot(raw), [row])["receipts"][0]["state"] == "replied"
    raw["elements"].append({"role": "Button", "label": "停止"})
    assert CodexDesktopAdapter._facts(Snapshot(raw), [row])["receipts"][0]["state"] == "delivered"


def test_assistant_quote_or_payload_in_a_different_message_does_not_prove_send():
    row = {"state": "unknown", "requestId": "r1", "text": "work", "contentHash": hashlib.sha256(b"work").hexdigest()}
    raw = state("owned anchor")
    raw["tree_markdown"] = raw["tree_markdown"].replace('    - Group "输入"',
        '      - Text "ChatGPT说："\n      - Text ' + json.dumps('work ' + marker('r1'), ensure_ascii=False) + '\n    - Group "输入"')
    assert not CodexDesktopAdapter._facts(Snapshot(raw), [row])["receipts"]
    raw = state('owned anchor ' + marker('r1'))
    raw["tree_markdown"] = raw["tree_markdown"].replace('    - Group "输入"',
        '      - Text "ChatGPT说："\n      - Text "work"\n    - Group "输入"')
    assert not CodexDesktopAdapter._facts(Snapshot(raw), [row])["receipts"]


def test_render_wait_reads_again_but_does_not_repeat_action():
    observations = iter(["old", "new"])
    checked = []
    assert CodexDesktopAdapter._wait_read(lambda: next(observations), lambda value: value == "new",
        lambda: checked.append(True)) == "new"
    assert len(checked) == 4


def message_state(messages):
    raw = state()
    lines = ['    - Group "对话"', '      - Text "你说："', '      - Text "owned anchor"']
    for role, text in messages:
        lines += ['      - Text ' + json.dumps('你说：' if role == 'user' else 'ChatGPT说：', ensure_ascii=False),
                  '      - Text ' + json.dumps(text, ensure_ascii=False)]
    lines.append('    - Group "输入"')
    raw['tree_markdown'] = raw['tree_markdown'].split('    - Group "对话"')[0] + '\n'.join(lines)
    return raw


def test_unknown_receipt_requires_the_whole_original_message():
    row = {"state": "unknown", "requestId": "r1", "text": "work", "contentHash": hashlib.sha256(b"work").hexdigest()}
    for text in ['homework\n\n' + marker('r1'), 'work\n\n' + marker('r1') + ' quoted',
                 'quoted work\n\n' + marker('r1')]:
        assert not CodexDesktopAdapter._facts(Snapshot(message_state([('user', text)])), [row])['receipts']
    receipt = CodexDesktopAdapter._facts(Snapshot(message_state([('user', 'work\n\n' + marker('r1'))])), [row])
    assert receipt['receipts'][0]['state'] == 'delivered'


def test_receipt_without_hot_text_rechecks_original_content_hash_and_reply_turn():
    row = {"state": "delivered", "requestId": "r1", "text": None, "contentHash": hashlib.sha256(b"work").hexdigest()}
    wrong = Snapshot(message_state([('user', 'homework\n\n' + marker('r1'))]))
    assert not CodexDesktopAdapter._facts(wrong, [row])['receipts']
    messages = [('user', 'work\n\n' + marker('r1')), ('user', 'unrelated question'), ('assistant', 'unrelated answer')]
    receipt = CodexDesktopAdapter._facts(Snapshot(message_state(messages)), [row])
    assert receipt['receipts'][0]['state'] == 'delivered'


def test_open_matching_chat_does_not_bypass_duplicate_target_buttons(monkeypatch):
    raw = state('Copied note mentioning owned anchor in wrong chat')
    raw['elements'] += [{'role': 'Button', 'label': 'Review', 'element_index': i} for i in (7, 8)]
    raw['tree_markdown'] = raw['tree_markdown'].replace('      - [7] Button "Review"',
        '      - [7] Button "Review"\n      - [8] Button "Review"')
    snapshot = Snapshot(raw)

    @contextmanager
    def connection(checker):
        yield SimpleNamespace(lease=object())

    instance = CodexDesktopAdapter(Monitor(), connection_factory=connection,
        lease_factory=lambda *args, **kwargs: pytest.fail('ambiguous target must not take focus'))
    monkeypatch.setattr(instance, '_windows', lambda _: [{'pid': 1, 'hwnd': 2}])
    monkeypatch.setattr(instance, '_snapshot', lambda *args: snapshot)
    with pytest.raises(CodexDesktopError, match='AMBIGUOUS'):
        with instance._chat(TARGET, input_required=True):
            pytest.fail('ambiguous target must not be admitted')


def test_clicking_another_child_control_never_types_or_reserves(monkeypatch):
    instance, lease = adapter(monkeypatch)
    monkeypatch.setattr(instance, '_draft', lambda *args: '')
    monkeypatch.setattr(instance, '_snapshot', lambda *args: Snapshot(state()))

    @contextmanager
    def wrong_focus(editor):
        raise ForegroundError('FOREGROUND_EDITOR_UNVERIFIED')
        yield

    monkeypatch.setattr(lease, 'editor_focus', wrong_focus)
    with pytest.raises(ForegroundError, match='EDITOR_UNVERIFIED'):
        instance.send(TARGET, 'private work', 'r1', lambda: pytest.fail('must not reserve'))
    assert not lease.typed and not lease.entered


def test_content_like_button_labels_and_times_are_preserved_but_chrome_is_not():
    raw = message_state([])
    raw['tree_markdown'] = raw['tree_markdown'].replace('    - Group "输入"',
        '      - Text "复制"\n      - Text "12:30"\n'
        '      - Text "body"\n        - Text "nested duplicate"\n'
        '      - Button "更多操作"\n        - Text "chrome"\n    - Group "输入"')
    assert Snapshot(raw).messages[0]['text'] == ['owned anchor', '复制', '12:30', 'body']


def test_conversation_image_alt_cannot_override_the_project_header():
    raw = state(project='Wrong')
    raw['tree_markdown'] = raw['tree_markdown'].replace('    - Group "输入"',
        '      - Image "项目：Demo"\n    - Group "输入"')
    snapshot = Snapshot(raw)
    assert snapshot.project == 'Wrong' and not snapshot.matches(TARGET)


def test_project_name_keeps_its_own_colons_after_the_language_prefix():
    raw = state(project='Research：Demo')
    raw['tree_markdown'] = raw['tree_markdown'].replace('项目：Research：Demo', 'Project: Research：Demo')
    snapshot = Snapshot(raw)
    assert snapshot.project == 'Research：Demo' and not snapshot.matches(TARGET)


def test_crlf_receipt_preserves_both_original_and_canonical_hashes_after_text_retirement(tmp_path):
    text = 'a\r\nb'
    raw_hash = hashlib.sha256(text.encode()).hexdigest()
    row = {'state': 'unknown', 'requestId': 'r1', 'text': text, 'contentHash': raw_hash}
    snapshot = Snapshot(message_state([('user', 'a\nb\n\n' + marker('r1')), ('assistant', 'answer')]))
    evidence = CodexDesktopAdapter._facts(snapshot, [row])['receipts'][0]['evidence']
    assert evidence['contentHash'] == raw_hash
    assert evidence['canonicalContentHash'] == hashlib.sha256(b'a\nb').hexdigest()
    store = SubscriptionStore(tmp_path, 'pa')
    store.subscribe('sub', TARGET, 'Watch')
    store.observe('sub', 'baseline', {}, baseline=True)
    store.reserve_send('sub', 'r1', text)
    store.transition_send('sub', 'r1', 'delivered', evidence)
    delivered = store.get('sub')['outbox']['r1']
    assert delivered['text'] is None and delivered['deliveryEvidence'] == {}
    assert CodexDesktopAdapter._facts(snapshot, [delivered])['receipts'][0]['state'] == 'replied'


@pytest.mark.parametrize('waiting', [False, True])
def test_new_busy_or_human_wait_before_typing_does_not_reserve(monkeypatch, waiting):
    instance, lease = adapter(monkeypatch)
    raw = state(busy=not waiting)
    if waiting:
        raw['elements'].append({'role': 'Button', 'label': '批准'})
    monkeypatch.setattr(instance, '_snapshot', lambda *args: Snapshot(raw))
    monkeypatch.setattr(instance, '_draft', lambda *args: '')
    assert instance.send(TARGET, 'work', 'r1', lambda: pytest.fail('must not reserve'))['state'] in {'busy', 'waiting_human'}
    assert not lease.typed and not lease.entered


def test_followup_checks_for_a_new_reply_at_the_final_pre_reserve_snapshot(monkeypatch):
    previous = Snapshot(state())
    replied = Snapshot(message_state([("assistant", "The test log is now available")]))
    instance, lease = adapter(monkeypatch, previous)
    snapshots = iter([previous, replied])
    monkeypatch.setattr(instance, "_snapshot", lambda *args: next(snapshots))
    monkeypatch.setattr(instance, "_draft", lambda *args: "")
    result = instance.send(TARGET, "work", "r1", lambda: pytest.fail("new reply reserved a send"),
                           observation_matches=lambda fingerprint: fingerprint == previous.fingerprint)
    assert result == {"state": "observation_changed"}
    assert not lease.typed and not lease.entered


def test_new_busy_after_typing_never_submits(monkeypatch):
    instance, lease = adapter(monkeypatch)
    snapshots = iter([Snapshot(state()), Snapshot(state()), Snapshot(state(busy=True)), Snapshot(state(busy=True))])
    drafts = iter(['', '', 'work\n\n' + marker('r1')])
    monkeypatch.setattr(instance, '_snapshot', lambda *args: next(snapshots))
    monkeypatch.setattr(instance, '_draft', lambda *args: next(drafts))
    assert instance.send(TARGET, 'work', 'r1', lambda: {'acquired': True})['state'] == 'unknown'
    assert lease.typed and not lease.entered


def test_ambiguity_discovered_after_activation_does_not_click_to_restore(monkeypatch):
    initial = state()
    duplicate = state()
    duplicate['elements'] += [{'role': 'Button', 'label': 'Review', 'element_index': i} for i in (7, 8)]
    duplicate['tree_markdown'] = duplicate['tree_markdown'].replace('      - [7] Button "Review"',
        '      - [7] Button "Review"\n      - [8] Button "Review"')
    observations = iter([Snapshot(initial), Snapshot(duplicate)])
    lease = Lease()

    @contextmanager
    def connection(checker):
        yield SimpleNamespace(lease=object())

    @contextmanager
    def foreground(*args, **kwargs):
        yield lease

    instance = CodexDesktopAdapter(Monitor(), connection_factory=connection, lease_factory=foreground)
    monkeypatch.setattr(instance, '_windows', lambda _: [{'pid': 1, 'hwnd': 2}])
    monkeypatch.setattr(instance, '_snapshot', lambda *args: next(observations))
    with pytest.raises(CodexDesktopError, match='AMBIGUOUS'):
        with instance._chat(TARGET, input_required=True):
            pytest.fail('must not admit')
    assert not lease.clicked


def test_rejected_geometry_does_not_click_when_already_in_the_original_chat(monkeypatch):
    raw = state(title='Original')
    raw['elements'] += [{'role': 'Button', 'label': 'Review', 'element_index': 7},
                        {'role': 'Button', 'label': 'Original', 'element_index': 8,
                         'frame': {'x': 1, 'y': 1, 'w': 20, 'h': 20}}]
    raw['tree_markdown'] = raw['tree_markdown'].replace('      - [7] Button "Review"',
        '      - [7] Button "Review"\n      - [8] Button "Original"')
    snapshot, lease = Snapshot(raw), Lease()

    @contextmanager
    def connection(checker):
        yield SimpleNamespace(lease=object())

    @contextmanager
    def foreground(*args, **kwargs):
        yield lease

    instance = CodexDesktopAdapter(Monitor(), connection_factory=connection, lease_factory=foreground)
    monkeypatch.setattr(instance, '_windows', lambda _: [{'pid': 1, 'hwnd': 2}])
    monkeypatch.setattr(instance, '_snapshot', lambda *args: snapshot)
    with pytest.raises(CodexDesktopError, match='GEOMETRY_UNAVAILABLE'):
        with instance._chat(TARGET, input_required=True):
            pytest.fail('must not enter')
    assert not lease.clicked
