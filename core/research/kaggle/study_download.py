"""Standalone read-only SDK operation on the machine holding the Kaggle login."""

import base64
import contextlib
import os
import sys
import tempfile
from pathlib import Path

SLUG = "playground-series-s6e12"


def training_file(api):
    rows = api.competitions_list(search=SLUG).competitions
    (entry,) = [
        r for r in rows if r.ref == "https://www.kaggle.com/competitions/" + SLUG
    ]
    if entry.user_has_entered is not True:
        raise PermissionError
    with tempfile.TemporaryDirectory(prefix="kg-train-") as temp:
        api.competition_download_file(SLUG, "train.csv", path=temp, quiet=True)
        (file,) = Path(temp).iterdir()
        if (
            file.name not in {"train.csv", "train.csv.zip"}
            or file.is_symlink()
            or not file.is_file()
            or file.stat().st_size > 200_000_000
        ):
            raise ValueError
        return file.read_bytes()


if __name__ == "__main__":
    with (
        open(os.devnull, "w") as sink,
        contextlib.redirect_stdout(sink),
        contextlib.redirect_stderr(sink),
    ):
        from kaggle import api

        payload = training_file(api)
    sys.stdout.buffer.write(base64.b64encode(payload))
