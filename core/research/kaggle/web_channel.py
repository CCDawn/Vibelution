"""Explicit browser channels for Kaggle file competitions.

The caller owns authorization and durable deduplication. This adapter performs
no automatic fallback or re-send, including when the click outcome is unknown.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from .web_driver import BrowserBinding, WebChannelUnavailable

_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_ACCOUNT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,49}")


def _slug(slug):
    if not isinstance(slug, str) or len(slug) > 128 or not _SLUG.fullmatch(slug):
        raise ValueError("Invalid Kaggle competition slug")


def _mark(mark):
    if (
        not isinstance(mark, str)
        or not 1 <= len(mark) <= 250
        or not mark.isprintable()
        or mark.strip() != mark
    ):
        raise ValueError("Invalid Kaggle submission description")


def _account(page, slug, *, close):
    account = page.run(slug, "account")
    if account is None:
        page.wait(slug, "profile-menu")
        account = page.wait(slug, "account")
    if not isinstance(account, str) or not _ACCOUNT.fullmatch(account):
        raise WebChannelUnavailable("Could not verify the signed-in Kaggle username")
    if close and page.run(slug, "close-profile-menu"):
        page.wait(slug, "profile-closed")
    return account


class WebChannel:
    """Drive an already-open, manually authenticated Kaggle tab via loopback CDP.

    For embedded Electron, use the Launcher discovery output from
    `scripts/desktop_debug.py`. For a desktop Chromium browser, supply its
    explicitly enabled loopback HTTP debugging origin and exact page target ID.
    Both browsers must run on the same machine as this adapter.
    """

    def __init__(self, name: str, *, endpoint: str, target_id: str):
        self._binding = BrowserBinding(name, endpoint, target_id)
        self.name = name
        self._lock = Lock()
        self._attempted: set[tuple[str, str]] = set()
        self._accounts: dict[str, str] = {}

    def open_rules(self, slug: str) -> None:
        """Navigate the bound tab to Rules for a person to sign in and accept."""
        _slug(slug)
        with self._lock, self._binding.page() as page:
            page.goto(slug, "rules")

    def probe(self, slug: str) -> dict:
        """Return observed account, enrollment and quota; raise on uncertainty."""
        _slug(slug)
        with self._lock, self._binding.page() as page:
            page.goto(slug, "overview")
            account = _account(page, slug, close=True)
            entered = page.wait(slug, "joined")["joined"]
            remaining = 0
            if entered:
                page.run(slug, "open-form")
                try:
                    remaining = page.wait(slug, "quota")
                finally:
                    page.run(slug, "cancel-form")
            self._accounts[slug] = account.casefold()
        return {"account": account, "entered": entered, "remaining": remaining}

    def submit(self, slug: str, raw: bytes, mark: str, *, account: str) -> str:
        """Send once; return an observed official ref or an empty unknown ref."""
        _slug(slug)
        _mark(mark)
        if not isinstance(raw, bytes) or not raw:
            raise ValueError("Expected a nonempty Kaggle prediction file")
        if not isinstance(account, str) or not _ACCOUNT.fullmatch(account):
            raise ValueError("Invalid authorized Kaggle username")
        account = account.casefold()
        key = (slug, mark)
        with self._lock, self._binding.page() as page:
            if key in self._attempted:
                raise WebChannelUnavailable(
                    "This browser channel already attempted this mark"
                )
            page.goto(slug, "overview")
            if _account(page, slug, close=True).casefold() != account:
                raise WebChannelUnavailable("The authorized Kaggle account changed")
            if page.wait(slug, "joined")["joined"] is not True:
                raise WebChannelUnavailable("Kaggle enrollment is required")
            page.run(slug, "open-form")
            try:
                if page.wait(slug, "quota") <= 1:
                    raise WebChannelUnavailable(
                        "Kaggle must show more than one remaining submission"
                    )
                page.wait(slug, "form")
                if page.run(slug, "fill", mark) is not True:
                    raise WebChannelUnavailable(
                        "Could not verify the Kaggle submission mark"
                    )
                with TemporaryDirectory(prefix="vibelution-kaggle-") as temp:
                    path = Path(temp) / "submission.csv"
                    with os.fdopen(
                        os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
                    ) as stream:
                        stream.write(raw)
                    # File selection may start a transfer. Consume the in-process
                    # attempt before touching the chooser, even if it times out.
                    self._attempted.add(key)
                    self._accounts[slug] = account
                    try:
                        page.attach(slug, path)
                        details = (mark, path.name, len(raw))
                        page.wait(slug, "ready", *details)
                        if _account(page, slug, close=False).casefold() != account:
                            return ""
                        # Identity, enrollment, quota and file are checked again
                        # by the browser in the same evaluation as the click.
                        if page.run(slug, "confirm", *details, account) is not True:
                            return ""
                        page.wait(slug, "receipt-after-click")
                        receipt = page.wait(slug, "history", mark)["receipt"]
                        return receipt["ref"] if receipt else ""
                    except (OSError, RuntimeError, ValueError):
                        return ""
            finally:
                if key not in self._attempted:
                    try:
                        page.run(slug, "cancel-form")
                    except (OSError, RuntimeError, ValueError):
                        pass

    def lookup(self, slug: str, mark: str) -> dict | None:
        """Read a unique exact description match from the account's submissions."""
        _slug(slug)
        _mark(mark)
        with self._lock, self._binding.page() as page:
            page.goto(slug, "submissions")
            account = _account(page, slug, close=True).casefold()
            expected = self._accounts.get(slug)
            if expected is not None and expected != account:
                raise WebChannelUnavailable("The verified Kaggle account changed")
            return page.wait(slug, "history", mark)["receipt"]
