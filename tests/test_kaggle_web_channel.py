from __future__ import annotations

import io
import json
import shutil
import subprocess
from contextlib import contextmanager
from unittest.mock import MagicMock, call

import pytest

from core.research.kaggle import web_driver
from core.research.kaggle.web_channel import WebChannel, WebChannelUnavailable

SLUG = "santa-2026"
ENDPOINT = "http://127.0.0.1:9222"
TARGET = "target-1"
MARK = "Vibelution P11 risk: 60960e30"
RAW = b"id,value\n1,2\n"


class MockPage:
    def __init__(self):
        self.calls = []
        self.accounts = ["Dawn"]
        self.joined = True
        self.remaining = 2
        self.final_remaining = 2
        self.confirmation_error = False
        self.receipt = {"ref": "42", "status": "complete", "score": "0.83852"}
        self.path = None

    def goto(self, slug, section):
        self.calls.append(("goto", slug, section))

    def run(self, slug, operation, *args):
        self.calls.append((operation, slug, *args))
        if operation == "joined":
            return {"joined": self.joined}
        if operation == "quota":
            return self.remaining
        if operation == "history":
            return {"receipt": self.receipt}
        if operation == "account":
            return self.accounts.pop(0) if len(self.accounts) > 1 else self.accounts[0]
        if operation == "confirm":
            if self.final_remaining <= 1:
                raise WebChannelUnavailable("Kaggle must preserve a remaining slot")
            if self.confirmation_error:
                raise TimeoutError("Lost the confirmation response")
        return True

    wait = run

    def attach(self, slug, path):
        self.calls.append(("attach", slug))
        self.path = path
        assert path.read_bytes() == RAW


@pytest.fixture
def channel(monkeypatch):
    page = MockPage()
    channel = WebChannel("embedded", endpoint=ENDPOINT, target_id=TARGET)

    @contextmanager
    def page_connection():
        yield page

    monkeypatch.setattr(channel._binding, "page", page_connection)
    return channel, page


def test_dom_program_parses_in_node():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is unavailable")
    checked = subprocess.run(
        [node, "--check"],
        input=f"({web_driver._PAGE})",
        text=True,
        capture_output=True,
        check=False,
    )
    assert checked.returncode == 0, checked.stderr


@pytest.mark.parametrize("ref", ["", "42"])
def test_dom_reads_edge_style_list_item_and_exact_mark(ref):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is unavailable")
    script = r"""
const [slug, mark, ref] = JSON.parse(process.argv[1]);
const make = (innerText, attributes = {}) => ({
  innerText, getAttribute: key => attributes[key] ?? null,
  getClientRects: () => [1],
});
global.location = {origin: 'https://www.kaggle.com', pathname: '/competitions/' + slug + '/submissions'};
global.getComputedStyle = () => ({visibility: 'visible'});
const row = make('Success submission.csv Complete · 21 seconds ago');
const label = make('', {'aria-label': 'description: ' + mark});
const score = make('', {'aria-label': 'public score: 0.83852'});
const status = make('Complete · 21 seconds ago');
const link = {href: location.origin + location.pathname + '?submissionId=' + ref};
const fields = [label, score, status];
for (const item of [row, ...fields]) item.closest = () => row;
row.querySelectorAll = selector => {
  if (selector === 'a[href]') return ref ? [link] : [];
  if (selector.startsWith('p, span') || selector.startsWith('[aria-label]')) return fields;
  return [];
};
global.document = {querySelectorAll: selector => selector.includes('tr,') ? [row] : []};
console.log(JSON.stringify([evaluate(slug, 'history', mark), evaluate(slug, 'history', mark + ': other')]));
"""
    result = subprocess.run(
        [
            node,
            "-e",
            f"const evaluate = ({web_driver._PAGE});" + script,
            json.dumps([SLUG, MARK, ref]),
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    assert json.loads(result.stdout) == [
        {"receipt": {"ref": ref, "status": "complete", "score": "0.83852"}},
        {"receipt": None},
    ]


def test_dom_confirms_uploaded_filename_chip_only_with_account_and_reserve():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is unavailable")
    script = r"""
const [slug, mark] = JSON.parse(process.argv[1]);
global.location = {origin: 'https://www.kaggle.com', pathname: '/competitions/' + slug + '/overview'};
global.getComputedStyle = () => ({visibility: 'visible'});
let remaining = 2, submitted = 0, menuOpen = true;
const make = (innerText, attributes = {}) => ({
  innerText, getAttribute: key => attributes[key] ?? null, getClientRects: () => [1],
  matches: () => false, closest: () => null, querySelectorAll: () => [], isConnected: true,
});
const profile = {...make('Your Profile'), href: location.origin + '/Dawn'};
const avatar = {...make('', {'aria-label': 'User profile picture'}), click: () => { menuOpen = false; }};
const open = make('Submit Prediction');
const submit = {...make('Submit'), click: () => { if (!menuOpen) submitted++; }};
const description = {...make('', {'aria-label': 'Submission Description'}), value: mark};
const file = make('submission.csv (7 MiB)');
const modal = {
  ...make(''),
  get innerText() { return 'Submit to Competition. You have ' + remaining + ' submissions remaining today.'; },
  querySelectorAll: selector => {
    if (selector.startsWith('textarea')) return [description];
    if (selector.startsWith('div')) return [file];
    if (selector.startsWith('button')) return [submit];
    return [];
  },
};
global.document = {
  getElementById: () => null,
  querySelectorAll: selector => {
    if (selector === 'a[href]') return menuOpen ? [profile] : [];
    if (selector.startsWith('dialog')) return [modal];
    if (selector.startsWith('button')) return [avatar, open];
    return [];
  },
};
const args = [mark, 'submission.csv', 7 * 1024 * 1024];
const ready = evaluate(slug, 'ready', ...args);
const changed = evaluate(slug, 'confirm', ...args, 'other');
remaining = 1;
const reserved = evaluate(slug, 'confirm', ...args, 'dawn');
remaining = 2;
const confirmed = evaluate(slug, 'confirm', ...args, 'dawn');
console.log(JSON.stringify({ready, changed, reserved, confirmed, submitted}));
"""
    result = subprocess.run(
        [
            node,
            "-e",
            f"const evaluate = ({web_driver._PAGE});" + script,
            json.dumps([SLUG, MARK]),
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    observed = json.loads(result.stdout)
    assert "error" in observed.pop("changed")
    assert "error" in observed.pop("reserved")
    assert observed == {"ready": True, "confirmed": True, "submitted": 1}


def test_probe_reads_account_enrollment_and_quota_without_attachment(channel):
    web, page = channel
    page.remaining = 0
    assert web.probe(SLUG) == {"account": "Dawn", "entered": True, "remaining": 0}
    assert ("cancel-form", SLUG) in page.calls
    assert ("attach", SLUG) not in page.calls


def test_probe_and_rules_leave_enrollment_manual(channel):
    web, page = channel
    page.joined = False
    assert web.probe(SLUG) == {"account": "Dawn", "entered": False, "remaining": 0}
    web.open_rules(SLUG)
    assert page.calls[-1] == ("goto", SLUG, "rules")
    assert ("open-form", SLUG) not in page.calls


def test_submit_checks_account_twice_confirms_once_and_cleans_file(channel):
    web, page = channel
    page.accounts = ["DAWN", "Dawn"]
    assert web.submit(SLUG, RAW, MARK, account="dAwN") == "42"
    operations = [item[0] for item in page.calls]
    assert operations.count("account") == 2
    assert (
        operations.index("fill")
        < operations.index("attach")
        < operations.index("confirm")
    )
    assert ("confirm", SLUG, MARK, "submission.csv", len(RAW), "dawn") in page.calls
    assert not page.path.exists()


@pytest.mark.parametrize("blocker", ["wrong_account", "not_entered", "reserved_slot"])
def test_probe_failure_closes_before_file_upload(channel, blocker):
    web, page = channel
    if blocker == "wrong_account":
        page.accounts = ["other"]
    elif blocker == "not_entered":
        page.joined = False
    else:
        page.remaining = 1
    with pytest.raises(WebChannelUnavailable):
        web.submit(SLUG, RAW, MARK, account="Dawn")
    assert ("attach", SLUG) not in page.calls
    assert not any(item[0] == "confirm" for item in page.calls)


def test_submit_stops_if_account_changes_after_attachment(channel):
    web, page = channel
    page.accounts = ["Dawn", "other"]
    assert web.submit(SLUG, RAW, MARK, account="Dawn") == ""
    assert not any(item[0] == "confirm" for item in page.calls)
    with pytest.raises(WebChannelUnavailable):
        web.lookup(SLUG, MARK)
    assert not any(item[0] == "history" for item in page.calls)


@pytest.mark.parametrize("mode", ["quota_reduced", "lost_reply"])
def test_uncertain_attempt_is_sent_at_most_once_and_lookup_is_read_only(channel, mode):
    web, page = channel
    if mode == "quota_reduced":
        page.final_remaining = 1
    else:
        page.confirmation_error = True
    assert web.submit(SLUG, RAW, MARK, account="Dawn") == ""
    with pytest.raises(WebChannelUnavailable):
        web.submit(SLUG, RAW, MARK, account="Dawn")
    page.receipt = {"ref": "", "status": "complete", "score": "0.83852"}
    assert web.lookup(SLUG, MARK) == page.receipt
    assert ("history", SLUG, MARK) in page.calls
    assert sum(item[0] == "confirm" for item in page.calls) == 1
    assert page.calls.count(("attach", SLUG)) == 1


def test_lookup_allows_no_record(channel):
    web, page = channel
    page.receipt = None
    assert web.lookup(SLUG, MARK) is None
    assert ("open-form", SLUG) not in page.calls


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://localhost:9222",
        "http://127.0.0.1:9222/path",
        "http://192.0.2.1:9222",
        "http://127.0.0.1:9222@kaggle.com",
    ],
)
def test_binding_rejects_non_explicit_loopback_origins(endpoint):
    with pytest.raises(ValueError):
        WebChannel("desktop", endpoint=endpoint, target_id=TARGET)


@pytest.mark.parametrize(
    ("channel_name", "electron", "target_url", "allowed"),
    [
        ("embedded", True, "https://www.kaggle.com/", True),
        ("desktop", False, "https://www.kaggle.com/", True),
        ("desktop", True, "https://www.kaggle.com/", False),
        ("embedded", False, "https://www.kaggle.com/", False),
        ("desktop", False, "https://www.kaggle.com.example/", False),
    ],
)
def test_live_discovery_binds_product_and_kaggle_target(
    monkeypatch,
    channel_name,
    electron,
    target_url,
    allowed,
):
    ws = f"ws://127.0.0.1:9222/devtools/page/{TARGET}"
    version = {
        "Browser": "Chrome/140.0",
        "User-Agent": "Chrome/140.0" + (" Electron/38.0" if electron else ""),
        "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/browser-nonce",
    }
    target = {
        "type": "page",
        "url": target_url,
        "id": TARGET,
        "webSocketDebuggerUrl": ws,
    }
    other = {**target, "id": "other"}
    opener = MagicMock()
    opener.open.side_effect = [
        io.BytesIO(json.dumps(version).encode()),
        io.BytesIO(json.dumps([other, target]).encode()),
    ]
    monkeypatch.setattr(web_driver, "build_opener", lambda *handlers: opener)
    cdp = MagicMock()
    monkeypatch.setattr(web_driver, "CdpClient", cdp)
    binding = web_driver.BrowserBinding(channel_name, ENDPOINT, TARGET)
    if allowed:
        with binding.page() as page:
            assert isinstance(page, web_driver.KagglePage)
        cdp.assert_called_once_with(ws, timeout=web_driver.TIMEOUT)
    else:
        with pytest.raises(WebChannelUnavailable), binding.page():
            pytest.fail("Unapproved browser page was opened")
        cdp.assert_not_called()


def test_cdp_file_selection_uses_document_bound_node(tmp_path):
    file = tmp_path / "submission.csv"
    cdp = MagicMock()
    cdp.command.side_effect = [
        {"result": {"subtype": "node", "objectId": "document-node"}},
        {},
    ]
    page = web_driver.KagglePage(cdp)
    page.attach(SLUG, file)
    assert cdp.command.call_args_list[-1] == call(
        "DOM.setFileInputFiles",
        {"files": [str(file)], "objectId": "document-node"},
    )


def test_navigation_waits_for_fresh_document_when_url_stays_the_same(monkeypatch):
    cdp = MagicMock()
    cdp.command.side_effect = [
        {"result": {"value": True}},
        {"loaderId": "fresh"},
        {"frameTree": {"frame": {"loaderId": "old"}}},
        {"frameTree": {"frame": {"loaderId": "fresh"}}},
        {"result": {"value": True}},
    ]
    monkeypatch.setattr(web_driver.time, "sleep", lambda duration: None)
    web_driver.KagglePage(cdp).goto(SLUG, "overview")
    assert [item.args[0] for item in cdp.command.call_args_list] == [
        "Runtime.evaluate",
        "Page.navigate",
        "Page.getFrameTree",
        "Page.getFrameTree",
        "Runtime.evaluate",
    ]
