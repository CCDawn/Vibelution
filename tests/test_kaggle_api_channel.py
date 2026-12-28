import base64
import hashlib
import json
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from core.research.kaggle import api_channel, api_worker

SANTA = "santa-2026"
SQUARES = "squares-in-squares"
ATTRITION = "playground-series-s6e12"
MARK = "vbl-exact-mark"
SDK_TYPES = "kagglesdk.competitions.types.competition_api_service"


def fake_api(slug=SANTA, *, account="Owner", entered=True, remaining=3):
    api = Mock()
    api.get_config_value.return_value = account
    api.competitions_list.return_value.competitions = [
        SimpleNamespace(ref=slug + "-other", user_has_entered=True),
        SimpleNamespace(
            ref="https://www.kaggle.com/competitions/" + slug, user_has_entered=entered
        ),
    ]
    api.competition_get_submission_limits.return_value.num_allowed_now = remaining
    return api


def sdk_client(monkeypatch, api):
    monkeypatch.setitem(
        sys.modules,
        SDK_TYPES,
        SimpleNamespace(
            ApiCreateSubmissionRequest=SimpleNamespace,
            ApiListSubmissionsRequest=lambda: SimpleNamespace(page_token=""),
            ApiStartSubmissionUploadRequest=SimpleNamespace,
        ),
    )
    rpc = Mock()
    api.build_kaggle_client.return_value = nullcontext(
        SimpleNamespace(competitions=SimpleNamespace(competition_api_client=rpc))
    )
    return rpc


def run(api, operation, slug=SANTA, **fields):
    return api_worker.execute(api, dict(fields, operation=operation, slug=slug))


@pytest.mark.parametrize("slug", [SANTA, SQUARES, ATTRITION])
def test_probe_requires_exact_competition_and_reports_account_and_quota(slug):
    api = fake_api(slug)
    assert run(api, "probe", slug) == {
        "account": "Owner",
        "entered": True,
        "remaining": 3,
    }
    api.get_config_value.assert_called_once_with("username")
    api.competition_get_submission_limits.assert_called_once_with(slug)


@pytest.mark.parametrize(
    ("account", "entered", "remaining"),
    [
        ("different", True, 4),
        ("Owner", False, 4),
        ("Owner", True, 0),
        ("Owner", True, 1),
    ],
)
def test_submit_rejects_account_drift_enrollment_and_reserved_quota(
    account, entered, remaining
):
    api = fake_api(account=account, entered=entered, remaining=remaining)
    assert run(api, "submit", data="eA==", mark=MARK, account="OWNER") == {"ref": ""}
    api.build_kaggle_client.assert_not_called()


@pytest.mark.parametrize("uncertain", [False, True])
def test_submit_sends_once_after_recheck_and_does_not_resend_after_unknown(
    monkeypatch, uncertain
):
    api = fake_api(remaining=2)
    rpc = sdk_client(monkeypatch, api)
    rpc.start_submission_upload.return_value = SimpleNamespace(
        token="mock-token", create_url="https://storage.example.test/signed"
    )
    rpc.create_submission.return_value.ref = 123
    if uncertain:
        rpc.create_submission.side_effect = TimeoutError()

    events = Mock()
    events.attach_mock(api.competition_get_submission_limits, "limits")
    events.attach_mock(rpc.start_submission_upload, "start")
    events.attach_mock(rpc.create_submission, "create")

    def upload(url, path):
        assert url == "https://storage.example.test/signed"
        assert path.read_bytes() == b"x"
        events.upload()

    monkeypatch.setattr(api_worker, "_upload_once", upload)
    kwargs = {"data": "eA==", "mark": MARK, "account": "oWnEr"}
    if uncertain:
        with pytest.raises(TimeoutError):
            run(api, "submit", **kwargs)
    else:
        assert run(api, "submit", **kwargs) == {"ref": "123"}
    assert [call[0] for call in events.mock_calls] == [
        "limits",
        "start",
        "upload",
        "create",
    ]
    assert rpc.create_submission.call_args.args[0].submission_description == MARK


def test_lookup_uses_exact_mark_and_positive_ref_across_official_pages(monkeypatch):
    api = fake_api()
    rpc = sdk_client(monkeypatch, api)
    matched = SimpleNamespace(
        description=MARK,
        ref=197,
        status=SimpleNamespace(name="COMPLETE"),
        public_score="0.93",
    )
    other = SimpleNamespace(description=MARK + "-longer")
    page_tokens = []

    def list_page(request):
        assert request.competition_name == SANTA
        page_tokens.append(request.page_token)
        if not request.page_token:
            return SimpleNamespace(submissions=[other], next_page_token="next")
        return SimpleNamespace(submissions=[matched], next_page_token="")

    rpc.list_submissions.side_effect = list_page
    assert run(api, "lookup", mark=MARK) == {
        "ref": "197",
        "status": "complete",
        "score": "0.93",
    }
    assert page_tokens == ["", "next"]
    assert run(api, "lookup", mark="absent") == {"found": False}
    rpc.start_submission_upload.assert_not_called()
    rpc.create_submission.assert_not_called()
    matched.ref = 0
    with pytest.raises(ValueError):
        run(api, "lookup", mark=MARK)
    matched.ref = 197
    rpc.list_submissions.side_effect = None
    rpc.list_submissions.return_value = SimpleNamespace(
        submissions=[matched, matched], next_page_token=""
    )
    with pytest.raises(ValueError):
        run(api, "lookup", mark=MARK)


def test_download_checks_enrollment_and_returns_only_exact_zip_member():
    api = fake_api(entered=False)
    with pytest.raises(PermissionError):
        run(api, "download", filename="train.csv")
    api.competition_download_file.assert_not_called()

    api = fake_api()
    raw = b"data,with,crlf\r\n1,2,3\r\n"

    def download(slug, filename, *, path, quiet):
        assert (slug, filename, quiet) == (SANTA, "train.csv", True)
        with ZipFile(Path(path) / (filename + ".zip"), "w") as archive:
            archive.writestr(filename, raw)
            archive.writestr("../another.csv", b"must not be extracted")

    api.competition_download_file.side_effect = download
    reply = run(api, "download", filename="train.csv")
    assert base64.b64decode(reply["data"]) == raw
    api.competition_download_file.assert_called_once()


@pytest.mark.parametrize(
    "filename",
    ["", "..", "../train.csv", "/train.csv", "x\\train.csv", "AUX.log", "a:b"],
)
def test_invalid_download_path_never_calls_sdk(filename):
    api = fake_api()
    with pytest.raises(ValueError):
        run(api, "download", filename=filename)
    api.competitions_list.assert_not_called()


@pytest.mark.parametrize("slug", [SANTA, SQUARES, ATTRITION])
def test_ranking_selects_official_timestamped_public_csv_and_preserves_rank(slug):
    api = fake_api(slug)
    csv = (
        "Rank,TeamName,Score,TeamMemberUserNames\n"
        "0,private-unranked,2.75,private-user\n"
        "0,private-unranked-2,,private-user\n"
    ) + "\n".join(
        f"{rank},owner-team,{rank}.25,private-user"
        if rank == 8
        else f"{rank},private-team-{rank},{rank}.25,another-user"
        for rank in [8, 2, 1, 3, 4, 5, 6, 7, 9, 10]
    )

    def leaderboard(competition, *, path, quiet):
        assert (competition, quiet) == (slug, True)
        with ZipFile(Path(path) / (slug + ".zip"), "w") as archive:
            archive.writestr(f"{slug}-publicleaderboard-2026-12-28T03:45:44.csv", csv)
            archive.writestr(
                f"{slug}-privateleaderboard-2026-12-28T03:45:44.csv", "irrelevant"
            )

    api.competition_leaderboard_download.side_effect = leaderboard
    result = run(api, "ranking", slug, team="owner-team")
    assert result["teams"] == 10
    assert result["team"] == {"rank": 8, "score": "8.25"}
    assert result["top10"] == {"rank": 1, "score": "1.25"}
    assert result["medals"] == (
        {
            "gold": {"rank": 1, "score": "1.25"},
            "silver": {"rank": 2, "score": "2.25"},
            "bronze": {"rank": 4, "score": "4.25"},
        }
        if slug == SANTA
        else {}
    )
    aggregate = run(api, "ranking", slug, team="")
    assert aggregate == {**result, "team": None}
    for word in (
        "owner-team",
        "private-team",
        "private-unranked",
        "private-user",
        "another-user",
    ):
        assert word not in json.dumps(result)


@pytest.mark.parametrize(
    "total, gold, silver, bronze",
    [(9, 0, 1, 3), (100, 10, 20, 40), (250, 10, 50, 100), (1000, 12, 50, 100)],
)
def test_santa_medal_cutoffs_match_kaggle_progression(total, gold, silver, bronze):
    assert api_worker._medal_ranks(total) == {
        "gold": gold,
        "silver": silver,
        "bronze": bronze,
    }


def test_api_channel_redacts_transport_failure_and_never_retries_submit(monkeypatch):
    monkeypatch.setattr(api_channel, "_command", lambda profile: ["fake"])
    transport = Mock(side_effect=subprocess.TimeoutExpired("sensitive diagnostic", 1))
    monkeypatch.setattr(api_channel.subprocess, "run", transport)
    channel = api_channel.ApiChannel("laptop")
    assert channel.name == "api"
    assert channel.submit(SANTA, b"x", MARK, account="OWNER") == ""
    transport.assert_called_once()
    request = json.loads(transport.call_args.kwargs["input"])
    assert request == {
        "operation": "submit",
        "slug": SANTA,
        "data": "eA==",
        "mark": MARK,
        "account": "OWNER",
    }
    with pytest.raises(
        api_channel.ApiUnavailable, match="could not be verified"
    ) as error:
        channel.lookup(SANTA, MARK)
    assert "sensitive" not in str(error.value)
    assert transport.call_count == 2


def test_api_channel_decodes_download_and_checks_receipt_shape(monkeypatch):
    channel = api_channel.ApiChannel()
    replies = Mock(
        side_effect=[
            {"ref": "123", "status": "pending", "score": ""},
            {"found": False},
            {"ref": "0", "status": "complete", "score": "0.6"},
            {"data": "eA=="},
        ]
    )
    monkeypatch.setattr(channel, "_call", replies)
    assert channel.lookup(SANTA, MARK) == {
        "ref": "123",
        "status": "pending",
        "score": "",
    }
    assert channel.lookup(SANTA, MARK) is None
    with pytest.raises(api_channel.ApiUnavailable):
        channel.lookup(SANTA, MARK)
    assert channel.download(SANTA, "train.csv") == b"x"


def test_api_channel_only_allows_three_slugs_and_requires_explicit_account(monkeypatch):
    command = Mock()
    monkeypatch.setattr(api_channel, "_command", command)
    channel = api_channel.ApiChannel()
    with pytest.raises(ValueError):
        channel.probe("another-competition")
    with pytest.raises(TypeError):
        channel.submit(SANTA, b"x", MARK)
    command.assert_not_called()


def test_signed_upload_refuses_redirect_without_retry(monkeypatch, tmp_path):
    import requests

    path = tmp_path / "submission.csv"
    path.write_bytes(b"payload")
    session = Mock()
    session.put.return_value.status_code = 307
    monkeypatch.setattr(requests, "Session", lambda: nullcontext(session))
    with pytest.raises(ValueError, match="did not complete"):
        api_worker._upload_once("https://storage.example.test/signed", path)
    session.put.assert_called_once()
    assert session.put.call_args.kwargs["allow_redirects"] is False


def test_bound_download_checks_worker_account_on_each_file():
    api = fake_api()
    raw = b"official\r\n"

    def download(slug, filename, *, path, quiet):
        assert slug == SANTA and quiet
        (Path(path) / filename).write_bytes(raw)

    api.competition_download_file.side_effect = download
    reply = run(api, "download", filename="puzzles.csv", account="OWNER")
    assert reply == {
        "data": base64.b64encode(raw).decode("ascii"),
        "filename": "puzzles.csv",
        "account": "owner",
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    api.get_config_value.return_value = "Another"
    with pytest.raises(PermissionError, match="account mismatch"):
        run(api, "download", filename="sample_submission.csv", account="OWNER")
    api.competition_download_file.assert_called_once()
    with pytest.raises(ValueError, match="Invalid Kaggle account"):
        run(api, "download", filename="puzzles.csv", account=None)


def test_bound_download_detects_worker_account_drift_after_enrollment():
    api = fake_api()
    api.get_config_value.side_effect = ["Owner", "Another"]
    with pytest.raises(PermissionError, match="account mismatch"):
        run(api, "download", filename="puzzles.csv", account="Owner")
    api.competition_download_file.assert_not_called()


@pytest.mark.parametrize(
    "patch",
    [
        {"data": "eQ=="},
        {"size": 2},
        {"size": True},
        {"sha256": "0" * 64},
        {"filename": "other.csv"},
        {"account": "another"},
        None,
    ],
)
def test_bound_channel_refuses_mismatched_or_legacy_transfer_receipt(
    monkeypatch, patch
):
    channel = api_channel.ApiChannel("laptop")
    verified = {
        "data": "eA==",
        "filename": "puzzles.csv",
        "account": "owner",
        "size": 1,
        "sha256": hashlib.sha256(b"x").hexdigest(),
    }
    call = Mock(
        side_effect=[verified, {**verified, **patch} if patch else {"data": "eA=="}]
    )
    monkeypatch.setattr(channel, "_call", call)
    assert channel.download(SANTA, "puzzles.csv", account="Owner") == b"x"
    call.assert_called_once_with(
        "download", SANTA, filename="puzzles.csv", account="Owner"
    )
    with pytest.raises(api_channel.ApiUnavailable, match="could not be verified"):
        channel.download(SANTA, "puzzles.csv", account="Owner")
