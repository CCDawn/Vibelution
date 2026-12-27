"""Standalone, fixed Kaggle SDK operations on the account machine."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

SLUG = "squares-in-squares"


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _ready(api):
    rows = api.competitions_list(search=SLUG).competitions
    (row,) = [c for c in rows if c.ref == "https://www.kaggle.com/competitions/" + SLUG]
    return (
        row.user_has_entered is True
        and api.competition_get_submission_limits(SLUG).num_allowed_now > 1
    )


def _recover(api, mark, digest):
    page = api.competition_submissions(SLUG, page_size=200)
    if page is None or len(page) >= 200:
        return None
    matches = [int(item.ref) for item in page if item.description == mark]
    if len(matches) != 1:
        return None
    ref = matches[0]
    with tempfile.TemporaryDirectory() as tmp:
        api.competition_download_submission(ref, path=tmp, force=True, quiet=True)
        (file,) = Path(tmp).iterdir()
        if (
            not file.is_file()
            or file.is_symlink()
            or file.stat().st_size > 64 * 1024**2
        ):
            return None
        if _digest(file.read_bytes()) != digest:
            return None
    return ref


def execute(api, request):
    username = api.get_config_value("username")
    if not username:
        return {"status": "unknown"}
    account = _digest(username.encode())
    op = request["operation"]
    if op == "identity":
        return {"account": account}
    if request["account"] != account:
        return {"status": "unknown"}
    mark = "vbl-" + request["intentId"] + "-" + request["csvSha256"]
    if op == "send":
        raw = base64.b64decode(request["data"], validate=True)
        if (
            not _ready(api)
            or _digest(raw) != request["csvSha256"]
            or os.getenv("KAGGLE_COMPETITION_SUBMISSION_MODEL_VERSION_ID")
        ):
            return {"status": "rejected"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "submission.csv"
            path.write_bytes(raw)
            try:
                result = api.competition_submit(str(path), mark, SLUG, quiet=True)
            except Exception as exc:
                code = getattr(getattr(exc, "response", None), "status_code", None)
                if code in {400, 401, 403, 422, 429}:
                    return {"status": "rejected"}
                raise
        return {"status": "accepted", "ref": int(result.ref)}
    if op != "inspect":
        raise ValueError("unsupported operation")
    ref = request["ref"] or _recover(api, mark, request["csvSha256"])
    if not ref:
        return {"status": "unknown"}
    item = api.get_submission(ref)
    if int(item.ref) != ref or item.description != mark:
        return {"status": "unknown"}
    state = item.status.name.rsplit("_", 1)[-1].lower()
    if state == "complete":
        return {"status": state, "ref": ref, "score": str(item.public_score)}
    if state in {"failed", "error", "cancelled", "invalid"}:
        return {"status": "error", "ref": ref}
    return {"status": "pending", "ref": ref}


if __name__ == "__main__":
    try:
        with (
            open(os.devnull, "w") as sink,
            contextlib.redirect_stdout(sink),
            contextlib.redirect_stderr(sink),
        ):
            from kaggle import api

            reply = execute(api, json.load(sys.stdin))
    except (OSError, ValueError, TypeError, KeyError, ImportError, SystemExit):
        reply = {"status": "unknown"}
    print(json.dumps(reply))
