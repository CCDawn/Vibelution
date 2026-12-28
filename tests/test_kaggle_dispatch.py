"""Offline contract tests: no external browser or official submission."""

import csv
import io
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from core.research.kaggle import channels, competition, receipts, santa_study

ACCOUNT = "test_team"
SLUG = competition.SANTA
URL = "https://www.kaggle.com/competitions/" + SLUG
RAW = b"verified program"


def candidate(raw=RAW):
    return channels.Candidate(
        SLUG,
        channels.identity(ACCOUNT),
        channels.digest(raw),
        "scoring-key",
        123603,
        "2099-01-01T00:00:00+00:00",
    )


class Channel:
    def __init__(self, name, *, account=ACCOUNT, remaining=100, fail=False):
        self.name = name
        self.account = account
        self.remaining = remaining
        self.sent = []
        self.reply = None
        self.fail = fail

    def probe(self, slug):
        assert slug == SLUG
        return {"account": self.account, "entered": True, "remaining": self.remaining}

    def submit(self, slug, raw, mark, *, account):
        assert slug == SLUG and account == self.account
        self.sent.append((raw, mark))
        if self.fail:
            raise TimeoutError
        return "922"

    def lookup(self, slug, mark):
        assert slug == SLUG
        self.checked = mark
        return self.reply


def send(dispatch, c=None, raw=RAW):
    c = c or candidate()
    return dispatch.send_once(c, raw, ACCOUNT, c.approval)


def test_order_timeout_and_restart_no_resend(tmp_path):
    path = tmp_path / "log.json"
    api, embedded, desktop = (
        Channel("api", fail=True),
        Channel("embedded"),
        Channel("desktop"),
    )
    row = send(channels.Dispatch(path, [desktop, embedded, api]))
    assert row["status"] == "unknown" and len(api.sent) == 1 and not embedded.sent
    restarted = channels.Dispatch(path, [desktop, embedded])
    assert send(restarted) == row
    c = candidate(b"later")
    with pytest.raises(PermissionError):
        send(restarted, c, b"later")
    assert restarted.reconcile(row["intentId"], ACCOUNT)["status"] == "unknown"
    embedded.reply = {"ref": "452", "status": "complete", "score": "123603.00"}
    final = restarted.reconcile(row["intentId"], ACCOUNT)
    assert (
        final["comparison"] == "exact"
        and final["ref"] == 452
        and final["checkedVia"] == "embedded"
    )
    assert embedded.checked == api.sent[0][1] and not desktop.sent and not embedded.sent
    assert send(restarted) == final
    with pytest.raises(PermissionError):
        send(restarted, c, b"later")


def test_browser_identity_quota_ref_and_mismatch(tmp_path):
    api = Channel("api", account="different")
    browser = Channel("embedded", remaining=1)
    desktop = Channel("desktop")
    dispatch = channels.Dispatch(tmp_path / "data.json", [api, browser, desktop])
    row = send(dispatch)
    assert row["channel"] == "desktop" and not browser.sent and not api.sent
    with pytest.raises(PermissionError):
        dispatch.reconcile(row["intentId"], "another")
    desktop.reply = {"status": "complete", "score": "123600", "ref": "111"}
    assert dispatch.reconcile(row["intentId"], ACCOUNT)["status"] == "unknown"
    desktop.reply["ref"] = "922"
    result = dispatch.reconcile(row["intentId"], ACCOUNT)
    assert result["status"] == "mismatch" and result["absoluteDifference"] == "3"
    with pytest.raises(PermissionError):
        send(dispatch, replace(candidate(b"new"), localScore=122000), b"new")
    assert len(desktop.sent) == 1


def test_single_use_and_content_binding(tmp_path):
    api = Channel("api")
    dispatch = channels.Dispatch(tmp_path / "data.json", [api])
    c = candidate()
    for change in ({"account": "x"}, {"scoringKey": "other"}, {"localScore": 1}):
        with pytest.raises(PermissionError):
            dispatch.send_once(replace(c, **change), RAW, ACCOUNT, c.approval)
    with pytest.raises(PermissionError):
        send(dispatch, raw=b"tampered")
    with pytest.raises(PermissionError):
        send(
            dispatch,
            replace(c, deadline=(datetime.now(UTC) + timedelta(minutes=4)).isoformat()),
        )
    assert not api.sent

    def attempt(_):
        try:
            return send(dispatch)["status"]
        except TimeoutError:
            return "busy"

    with ThreadPoolExecutor(8) as pool:
        states = list(pool.map(attempt, range(12)))
    assert "pending" in states and len(api.sent) == 1
    dispatch.path.write_text("{}")
    with pytest.raises((KeyError, ValueError)):
        send(dispatch)
    assert len(api.sent) == 1


def test_interrupted_while_sending(tmp_path):
    class Crashed(Channel):
        def submit(self, *args, **kwargs):
            raise SystemExit

    path = tmp_path / "record"
    with pytest.raises(SystemExit):
        send(channels.Dispatch(path, [Crashed("api")]))
    backup = Channel("embedded")
    assert send(channels.Dispatch(path, [backup]))["status"] == "sending"
    assert not backup.sent


@pytest.mark.parametrize("score", ["NaN", "-1", "1.3", "4096001", "1e3", None])
def test_reject_invalid_santa_receipt(score):
    row = {"slug": SLUG, "status": "pending", "ref": 19, "localScore": 1}
    assert (
        receipts.settle(row, {"status": "complete", "ref": 19, "score": score})[
            "status"
        ]
        == "unknown"
    )


def fixture_data():
    # Repeat Kaggle's four-instruction example under 1,000 synthetically assigned IDs.
    puzzle = io.StringIO()
    sample = io.StringIO()
    p, s = csv.writer(puzzle), csv.writer(sample)
    p.writerow(["id", "starting_values", "targets", "value_limit", "registers"])
    s.writerow(["id", "program"])
    for i in range(1, 1001):
        uid = f"scored_{i:04}"
        p.writerow([uid, "[3]", "[1,2,5,8]", 9, 48])
        s.writerow([uid, '[["/",0,0,1],["-",0,1,2],["+",0,2,3],["+",0,3,4]]'])
    return {
        "puzzles.csv": puzzle.getvalue().encode(),
        "sample_submission.csv": sample.getvalue().encode(),
        "practice_puzzles.csv": b"practice",
    }


def test_acquire_review_and_pinning(tmp_path, monkeypatch):
    api = Channel("api")
    files = fixture_data()

    def download(slug, name, *, account):
        assert (slug, account) == (SLUG, ACCOUNT)
        return files[name]

    api.download = download
    pages = {
        "Evaluation": "example",
        "data-description": "calculator",
        "Timeline": "timeline",
        "rules": "maximum of 100 entries per day. select up to two (2) Final Submissions",
        "Prizes": "awards",
    }
    snapshot = competition.parse_snapshot(
        competition.parse_link(URL + "/overview"),
        {
            "list": [
                {"ref": URL, "userHasEntered": True, "deadline": "2099-01-01T00:00:00"}
            ],
            "pages": [{"name": k, "content": v} for k, v in pages.items()],
            "submission-limits": {"numAllowedNow": 100},
            "files": [{"name": k, "size": len(v)} for k, v in files.items()],
        },
    )
    assert (
        not snapshot.blockers()
        and snapshot.dailyLimit == 100
        and snapshot.finalLimit == 2
    )
    assert not snapshot.localScoring  # Squares workbench must remain unavailable.
    assert snapshot.pages["prizes"] == "awards"
    root = tmp_path / "inputs"
    with pytest.raises(ValueError):
        santa_study.acquire(root, snapshot, api, ACCOUNT)
    monkeypatch.setattr(
        santa_study,
        "_SPEC",
        {k: channels.digest(snapshot.pages[k].encode()) for k in santa_study._SPEC},
    )
    with pytest.raises(PermissionError):
        santa_study.acquire(root, snapshot, api, "wrong")
    manifest = santa_study.acquire(root, snapshot, api, ACCOUNT)
    assert manifest["sampleScore"] == 4000
    raw = files["sample_submission.csv"]
    c = santa_study.review(root, snapshot, raw, ACCOUNT)
    assert c.localScore == 4000
    out = tmp_path / "merged.csv"
    r = santa_study.evaluate_files(
        root / "puzzles.csv", [root / "sample_submission.csv"] * 2, out, False
    )
    assert r["score"] == 4000 and r["source"] == "local" and r["rows"] == 1000
    assert (
        santa_study.review(root, snapshot, out.read_bytes(), ACCOUNT).csvSha256
        == r["csvSha256"]
    )
    with pytest.raises(FileExistsError):
        santa_study.evaluate_files(root / "puzzles.csv", [out], out, False)
    (root / "puzzles.csv").write_bytes(b"corrupted")
    with pytest.raises(ValueError):
        santa_study.review(root, snapshot, raw, ACCOUNT)


def test_no_ref_requires_exact_browser_mark(tmp_path):
    browser = Channel("embedded")
    api = Channel("api", fail=True)
    dispatch = channels.Dispatch(tmp_path / "history", [api, browser])
    row = send(dispatch)
    api.reply = {"ref": "", "status": "complete", "score": "123603"}
    assert dispatch.reconcile(row["intentId"], ACCOUNT)["status"] == "unknown"
    browser.reply = api.reply
    res = dispatch.reconcile(row["intentId"], ACCOUNT)
    assert (
        res["comparison"] == "exact"
        and res["ref"] is None
        and res["checkedVia"] == "embedded"
    )


def test_cli_discovery_does_not_open_write_actions(monkeypatch):
    from core.research.kaggle import pilot

    parser = pilot._parser()
    other = URL.replace(SLUG, "future-cup")

    def read(profile, op, slug):
        assert (profile, slug) == ("laptop", "future-cup")
        if op == "pages":
            return [
                {"name": "rules", "content": "Competition will award points & medals."}
            ]
        return [{"ref": other, "category": "Featured", "reward": "50,000 Usd"}]

    monkeypatch.setattr(pilot.reader, "read_cli", read)
    info = pilot.run(parser.parse_args([other, "--profile", "laptop", "inspect"]))
    assert info["medals"] is True and not info["localEvaluator"]
    with pytest.raises(ValueError):
        pilot.run(parser.parse_args([other, "probe", "--account", ACCOUNT]))
    with pytest.raises(ValueError):
        competition.parse_link(other.replace("www.kaggle.com", "other.test"))


def test_single_grant_cli_and_writer_disabled(monkeypatch, tmp_path):
    from core.research.kaggle import pilot

    parser = pilot._parser()
    channel = Channel("embedded")
    c = candidate()
    path = tmp_path / "input.csv"
    path.write_bytes(RAW)
    monkeypatch.setattr(pilot, "_ledger", lambda: tmp_path / "ledger")
    monkeypatch.setattr(pilot, "_channels", lambda args: [channel])
    monkeypatch.setattr(pilot.reader, "fetch_snapshot", lambda slug, profile: object())
    monkeypatch.setattr(santa_study, "review", lambda *args: c)
    monkeypatch.delenv("VIBELUTION_KAGGLE_WRITER", raising=False)
    base = [URL, "--profile", "local"]
    data = ["--account", ACCOUNT, "--inputs", str(tmp_path), "--csv", str(path)]
    preview = pilot.run(parser.parse_args(base + ["review"] + data))
    grant = ["--intent", preview["approval"]]
    args = base + ["submit"] + data + grant
    with pytest.raises(SystemExit):
        parser.parse_args(args)
    request = parser.parse_args([*args, "--confirm-once"])
    with pytest.raises(PermissionError):
        pilot.run(request)
    monkeypatch.setenv("VIBELUTION_KAGGLE_WRITER", "local")
    assert not channel.sent
    assert pilot.run(request)["status"] == "pending"
    channel.reply = {"ref": "922", "status": "complete", "score": "123603"}
    row = pilot.run(
        parser.parse_args(base + ["reconcile", "--account", ACCOUNT] + grant)
    )
    assert (
        row["comparison"] == "exact"
        and pilot.run(request) == row
        and len(channel.sent) == 1
    )
