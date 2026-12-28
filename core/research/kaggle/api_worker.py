"""Standalone worker for the installed official Kaggle SDK on either host."""

from __future__ import annotations

import base64
import contextlib
import csv
import hashlib
import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile, is_zipfile

MAX_SUBMISSION = 64 * 1024**2
MAX_DOWNLOAD = 200_000_000
MAX_LEADERBOARD = 32 * 1024**2
WINDOWS_DEVICES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"{prefix}{n}" for prefix in ("COM", "LPT") for n in range(1, 10)),
}


def valid_account(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) is not None
    )


def validate_mark(mark):
    if (
        not isinstance(mark, str)
        or not mark.strip()
        or len(mark) > 500
        or not mark.isprintable()
    ):
        raise ValueError("Invalid Kaggle submission mark")


def validate_submission(mark, account):
    validate_mark(mark)
    if not valid_account(account):
        raise ValueError("Invalid Kaggle account")


def validate_filename(filename):
    if (
        not isinstance(filename, str)
        or not re.fullmatch(r"[A-Za-z0-9_. -]{1,255}", filename)
        or filename.startswith((".", " "))
        or filename.endswith((".", " "))
        or filename.partition(".")[0].upper() in WINDOWS_DEVICES
    ):
        raise ValueError("Invalid Kaggle competition filename")


def validate_team(team):
    if (
        not isinstance(team, str)
        or len(team) > 250
        or (team and not team.isprintable())
    ):
        raise ValueError("Invalid Kaggle team")


def positive_ref(value):
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value):
        return value
    return ""


def _entry(api, slug):
    competitions = api.competitions_list(search=slug).competitions
    (entry,) = [
        row
        for row in competitions
        if row.ref in (slug, "https://www.kaggle.com/competitions/" + slug)
    ]
    if type(entry.user_has_entered) is not bool:
        raise ValueError("Unknown Kaggle enrollment")
    return entry


def _probe(api, slug):
    account = api.get_config_value("username")
    if not valid_account(account):
        raise ValueError("Unknown Kaggle account")
    entered = _entry(api, slug).user_has_entered
    remaining = (
        api.competition_get_submission_limits(slug).num_allowed_now if entered else 0
    )
    if type(remaining) is not int or remaining < 0:
        raise ValueError("Unknown Kaggle submission quota")
    return {"account": account, "entered": entered, "remaining": remaining}


def _upload_once(url, path):
    # The SDK convenience upload configures ten transport retries. Use the same
    # signed upload with the default no-retry adapter and no redirect replay.
    from requests import Session

    if urlsplit(url).scheme != "https":
        raise ValueError("Invalid Kaggle upload URL")
    with Session() as session, path.open("rb") as stream:
        response = session.put(url, data=stream, timeout=90, allow_redirects=False)
        if not 200 <= response.status_code < 300:
            raise ValueError("Kaggle upload did not complete")


def _submit_once(api, slug, path, mark):
    from kagglesdk.competitions.types.competition_api_service import (
        ApiCreateSubmissionRequest,
        ApiStartSubmissionUploadRequest,
    )

    with api.build_kaggle_client() as client:
        competition = client.competitions.competition_api_client
        start = ApiStartSubmissionUploadRequest()
        start.competition_name = slug
        start.file_name = path.name
        start.content_length = path.stat().st_size
        start.last_modified_epoch_seconds = int(path.stat().st_mtime)
        upload = competition.start_submission_upload(start)
        if not upload.token:
            raise ValueError("Kaggle upload token unavailable")
        _upload_once(upload.create_url, path)

        create = ApiCreateSubmissionRequest()
        create.competition_name = slug
        create.blob_file_tokens = upload.token
        create.submission_description = mark
        return positive_ref(competition.create_submission(create).ref)


def _submit(api, slug, request):
    mark, account = request["mark"], request["account"]
    validate_submission(mark, account)
    raw = base64.b64decode(request["data"], validate=True)
    if not 0 < len(raw) <= MAX_SUBMISSION:
        raise ValueError("Invalid Kaggle submission size")
    with tempfile.TemporaryDirectory(prefix="kg-submit-") as temp:
        path = Path(temp) / "submission.csv"
        path.write_bytes(raw)
        state = _probe(api, slug)
        if (
            state["account"].casefold() != account.casefold()
            or not state["entered"]
            or state["remaining"] <= 1
        ):
            return ""
        return _submit_once(api, slug, path, mark)


def _submission_pages(api, slug):
    from kagglesdk.competitions.types.competition_api_service import (
        ApiListSubmissionsRequest,
    )

    request = ApiListSubmissionsRequest()
    request.competition_name = slug
    request.page_size = 100
    seen = set()
    with api.build_kaggle_client() as client:
        competition = client.competitions.competition_api_client
        while True:
            page = competition.list_submissions(request)
            yield page.submissions or []
            token = page.next_page_token
            if not token:
                return
            if token in seen:
                raise ValueError("Invalid Kaggle submission pagination")
            seen.add(token)
            request.page_token = token


def _lookup(api, slug, mark):
    validate_mark(mark)
    match = None
    for page in _submission_pages(api, slug):
        for item in page:
            if item is None or item.description != mark:
                continue
            ref = positive_ref(item.ref)
            if not ref or match is not None:
                raise ValueError("Ambiguous Kaggle submission receipt")
            state = item.status.name.rsplit("_", 1)[-1].lower()
            status = {
                "complete": "complete",
                "error": "error",
                "failed": "error",
                "cancelled": "error",
                "invalid": "error",
            }.get(state, "pending")
            score = "" if item.public_score is None else str(item.public_score)
            match = {"ref": ref, "status": status, "score": score}
    return match if match is not None else {"found": False}


def _only_output(temp, allowed, max_size):
    (path,) = Path(temp).iterdir()
    if (
        path.name not in allowed
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_size > max_size
    ):
        raise ValueError("Unexpected Kaggle download")
    return path


def _read_member(archive, member, max_size):
    if member.file_size > max_size:
        raise ValueError("Kaggle archive member exceeds the supported size")
    with archive.open(member) as stream:
        result = stream.read(max_size + 1)
    if len(result) > max_size:
        raise ValueError("Kaggle archive member exceeds the supported size")
    return result


def _require_download_account(api, account):
    current = api.get_config_value("username")
    if not valid_account(current) or current.casefold() != account.casefold():
        raise PermissionError("Kaggle download account mismatch")
    return current.casefold()


def _download(api, slug, filename, *, account=None):
    validate_filename(filename)
    if account is not None:
        _require_download_account(api, account)
    if not _entry(api, slug).user_has_entered:
        raise PermissionError("Kaggle competition enrollment required")
    with tempfile.TemporaryDirectory(prefix="kg-file-") as temp:
        if account is not None:
            _require_download_account(api, account)
        api.competition_download_file(slug, filename, path=temp, quiet=True)
        path = _only_output(temp, {filename, filename + ".zip"}, MAX_DOWNLOAD)
        if path.name == filename and (
            filename.lower().endswith(".zip") or not is_zipfile(path)
        ):
            return path.read_bytes()
        with ZipFile(path) as archive:
            (member,) = [
                info for info in archive.infolist() if info.filename == filename
            ]
            return _read_member(archive, member, MAX_DOWNLOAD)


def _medal_ranks(total):
    # https://www.kaggle.com/progression/competitions
    if total < 250:
        return {
            "gold": total // 10 if total < 100 else 10,
            "silver": total // 5,
            "bronze": total * 2 // 5,
        }
    return {
        "gold": 10 + total // 500,
        "silver": 50 if total < 1000 else total // 20,
        "bronze": 100 if total < 1000 else total // 10,
    }


def _rank_csv(data, team, *, medals):
    rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    if not {"Rank", "TeamName", "Score"}.issubset(rows.fieldnames or []):
        raise ValueError("Kaggle leaderboard does not contain official ranks")
    total = 0
    scores = {}
    matches = []
    for row in rows:
        rank = int(row["Rank"])
        name, score = row["TeamName"], row["Score"]
        # Kaggle assigns Rank=0 to unranked rows. They have no standing.
        if rank == 0:
            continue
        if rank < 0 or name is None or not score:
            raise ValueError("Invalid Kaggle leaderboard row")
        total += 1
        if rank not in scores:
            scores[rank] = score
        elif scores[rank] != score:
            scores[rank] = None
        if team and name == team:
            matches.append({"rank": rank, "score": score})

    ordered = sorted(scores)
    if ordered and (ordered[0] != 1 or ordered[-1] > total):
        raise ValueError("Invalid Kaggle leaderboard ranks")

    def line(cutoff):
        rank = max((rank for rank in ordered if rank <= cutoff), default=None)
        return {"rank": cutoff, "score": scores.get(rank)}

    medal_ranks = _medal_ranks(total) if medals else {}
    return {
        "teams": total,
        "top10": line(total // 10),
        "medals": {name: line(rank) for name, rank in medal_ranks.items()},
        "team": matches[0] if len(matches) == 1 else None,
    }


def _ranking(api, slug, team):
    validate_team(team)
    with tempfile.TemporaryDirectory(prefix="kg-board-") as temp:
        api.competition_leaderboard_download(slug, path=temp, quiet=True)
        path = _only_output(temp, {slug + ".zip"}, MAX_LEADERBOARD)
        public_csv = re.compile(
            rf"(?:{re.escape(slug)}-)?publicleaderboard"
            r"(?:-\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})?\.csv",
            re.IGNORECASE,
        )
        with ZipFile(path) as archive:
            (member,) = [
                info
                for info in archive.infolist()
                if public_csv.fullmatch(info.filename)
            ]
            data = _read_member(archive, member, MAX_LEADERBOARD)
        return _rank_csv(data, team, medals=slug == "santa-2026")


def execute(api, request):
    slug = request["slug"]
    if slug not in {"santa-2026", "squares-in-squares", "playground-series-s6e12"}:
        raise ValueError("Unsupported Kaggle competition")
    operation = request["operation"]
    if operation == "probe":
        return _probe(api, slug)
    if operation == "submit":
        return {"ref": _submit(api, slug, request)}
    if operation == "lookup":
        return _lookup(api, slug, request["mark"])
    if operation == "download":
        filename = request["filename"]
        account = request.get("account")
        if "account" in request and not valid_account(account):
            raise ValueError("Invalid Kaggle account")
        data = _download(api, slug, filename, account=account)
        reply = {"data": base64.b64encode(data).decode("ascii")}
        if account is not None:
            reply.update(
                filename=filename,
                account=_require_download_account(api, account),
                size=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
            )
        return reply
    if operation == "ranking":
        return _ranking(api, slug, request["team"])
    raise ValueError("Unsupported Kaggle API operation")


if __name__ == "__main__":
    try:
        request = json.load(sys.stdin)
        with (
            open(os.devnull, "w") as sink,
            contextlib.redirect_stdout(sink),
            contextlib.redirect_stderr(sink),
        ):
            from kaggle import api

            reply = execute(api, request)
    except (Exception, SystemExit):  # noqa: BLE001 - isolate all SDK diagnostics at the worker boundary
        # SDK diagnostics can contain private environment details.
        reply = {"unavailable": True}
    print(json.dumps(reply))
