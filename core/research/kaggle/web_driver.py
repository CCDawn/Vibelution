"""One explicitly bound Chromium page, using the existing local CDP transport."""

from __future__ import annotations

import json
import re
import time
from contextlib import contextmanager
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

from core.launcher.desktop_debug import _read_json, _RejectRedirects
from scripts.computer_use_bridge import CdpClient

ORIGIN = "https://www.kaggle.com"
HOSTS = ("www.kaggle.com", "kaggle.com")
TIMEOUT = 8


class WebChannelUnavailable(RuntimeError):
    """The browser could not establish the evidence required for this step."""


def _kaggle_url(url):
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc in HOSTS


class BrowserBinding:
    def __init__(self, name: str, endpoint: str, target_id: str):
        if name not in {"embedded", "desktop"}:
            raise ValueError("Select embedded or desktop")
        if not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}/?", endpoint):
            raise ValueError("Use the explicit loopback CDP HTTP endpoint")
        port = urlsplit(endpoint).port
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", target_id):
            raise ValueError("Use the explicit CDP page target ID")
        self.name = name
        self.endpoint = f"http://127.0.0.1:{port}"
        self.target_id = target_id
        self._browser_nonce = None

    @contextmanager
    def page(self):
        # Local discovery only. Ignore configured proxies and reject redirects.
        opener = build_opener(ProxyHandler({}), _RejectRedirects())
        try:
            with opener.open(self.endpoint + "/json/version", timeout=3) as response:
                version = _read_json(response, 1024 * 1024)
            product = str(version["Browser"])
            agent = str(version["User-Agent"])
            electron = bool(re.search(r"\bElectron/", product + " " + agent))
            chromium = bool(
                re.search(
                    r"\b(?:Chrome|Chromium|HeadlessChrome|Edg)/", product + " " + agent
                )
            )
            if (self.name == "embedded" and not electron) or (
                self.name == "desktop" and (electron or not chromium)
            ):
                raise WebChannelUnavailable(
                    "The CDP instance does not match the selected channel"
                )
            ws_origin = self.endpoint.replace("http:", "ws:", 1)
            nonce = version["webSocketDebuggerUrl"]
            if not re.fullmatch(
                re.escape(ws_origin) + r"/devtools/browser/[A-Za-z0-9_-]+", nonce
            ):
                raise WebChannelUnavailable("Invalid local CDP browser identity")
            if self._browser_nonce is not None and nonce != self._browser_nonce:
                raise WebChannelUnavailable("The bound CDP browser changed")
            with opener.open(self.endpoint + "/json/list", timeout=3) as response:
                targets = _read_json(response, 1024 * 1024)
            (target,) = [t for t in targets if t["id"] == self.target_id]
            ws = f"{ws_origin}/devtools/page/{self.target_id}"
            if (
                target["type"] != "page"
                or target["webSocketDebuggerUrl"] != ws
                or not _kaggle_url(target["url"])
            ):
                raise WebChannelUnavailable(
                    "The bound target must be an open Kaggle page"
                )
            self._browser_nonce = nonce
            with CdpClient(ws, timeout=TIMEOUT) as cdp:
                yield KagglePage(cdp)
        except WebChannelUnavailable:
            raise
        except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
            raise WebChannelUnavailable(
                "The bound Kaggle browser is unavailable"
            ) from None


class KagglePage:
    def __init__(self, cdp):
        self.cdp = cdp

    def _eval(self, function, arguments, *, by_value=True):
        result = self.cdp.command(
            "Runtime.evaluate",
            {
                "expression": f"({function})(...{json.dumps(arguments, ensure_ascii=True)})",
                "returnByValue": by_value,
                "userGesture": False,
            },
        )
        if "exceptionDetails" in result or "result" not in result:
            raise WebChannelUnavailable("Could not verify the Kaggle page")
        return result["result"]

    def goto(self, slug, section):
        if (
            self._eval(
                "() => ['https://www.kaggle.com','https://kaggle.com'].includes(location.origin)",
                [],
            )["value"]
            is not True
        ):
            raise WebChannelUnavailable("The browser left Kaggle")
        result = self.cdp.command(
            "Page.navigate", {"url": f"{ORIGIN}/competitions/{slug}/{section}"}
        )
        if result.get("errorText") or result.get("isDownload"):
            raise WebChannelUnavailable("Kaggle navigation failed")
        loader = result.get("loaderId")
        if loader:
            deadline = time.monotonic() + TIMEOUT
            while True:
                frame = self.cdp.command("Page.getFrameTree")["frameTree"]["frame"]
                if frame.get("loaderId") == loader:
                    break
                if time.monotonic() >= deadline:
                    raise WebChannelUnavailable(
                        "The fresh Kaggle document did not load"
                    )
                time.sleep(0.12)
        self.wait(slug, "loaded", section)

    def run(self, slug, operation, *args):
        result = self._eval(_PAGE, [slug, operation, *args]).get("value")
        if isinstance(result, dict) and "error" in result:
            raise WebChannelUnavailable(result["error"])
        return result

    def wait(self, slug, operation, *args, seconds=TIMEOUT):
        deadline = time.monotonic() + seconds
        while True:
            result = self.run(slug, operation, *args)
            if result is not None:
                return result
            if time.monotonic() >= deadline:
                raise WebChannelUnavailable(
                    "Required Kaggle page controls did not appear"
                )
            time.sleep(0.12)

    def attach(self, slug, path):
        evaluated = self._eval(_PAGE, [slug, "file"], by_value=False)
        object_id = evaluated.get("objectId")
        if not object_id or evaluated.get("subtype") != "node":
            raise WebChannelUnavailable("Could not bind the Kaggle file chooser")
        # The object ID is document-scoped. Navigation invalidates it.
        self.cdp.command(
            "DOM.setFileInputFiles", {"objectId": object_id, "files": [str(path)]}
        )


# DOM-only adapter. Do not inspect browser storage, requests, or response headers.
_PAGE = r"""
(slug, operation, ...args) => {
  const allowedOrigin = ['https://www.kaggle.com', 'https://kaggle.com'].includes(location.origin);
  const [, group, competition, section = ''] = location.pathname.split('/');
  const onCompetition = allowedOrigin && ['competitions', 'c'].includes(group) && competition === slug;
  const fail = error => ({error});
  if (operation === 'loaded') {
    return onCompetition && section === args[0] && document.readyState !== 'loading' ? true : null;
  }
  if (!onCompetition) return fail('The browser left the selected competition');

  const all = (q, root = document) => [...root.querySelectorAll(q)];
  const visible = e => Boolean(e.getClientRects().length) && getComputedStyle(e).visibility === 'visible';
  const text = e => (e?.innerText || e?.textContent || '').trim();
  const labelledBy = e => (e.getAttribute('aria-labelledby') || '').split(/\s+/)
    .map(id => text(document.getElementById(id))).join(' ').trim();
  const named = e => (e.getAttribute('aria-label') || labelledBy(e) || text(e) || e.title || '').trim();
  const matchesName = (e, re) => re.test(named(e)) ||
    all('span', e).some(label => visible(label) && re.test(text(label)));
  const buttons = (re, root = document) =>
    all('button, a[href], [role="button"], [role="tab"]', root).filter(e => visible(e) && matchesName(e, re));
  const unique = rows => rows.length === 1 ? rows[0] : null;
  const enabled = e => e && !e.matches(':disabled, [aria-disabled="true"]');
  const safeButton = e => enabled(e) && !e.matches('a[href]') && !e.closest('a[href]');
  const profile = () => {
    const names = all('a[href]').filter(e =>
      visible(e) && matchesName(e, /^(your|my) profile$/i)).map(e => {
        const url = new URL(e.href);
        return url.origin === location.origin && !url.search && !url.hash
          ? url.pathname.match(/^\/([a-zA-Z0-9_][a-zA-Z0-9_-]{0,49})\/?$/)?.[1] : null;
      });
    return names.length && names.every(n => n === names[0]) ? names[0] : null;
  };
  const avatar = () => unique(
    all('button, [role="button"]').filter(e => visible(e) &&
      (/^(?:(?:your|user) )?(?:profile|account|user)(?: (?:picture|image|avatar|menu))?$/i.test(named(e)) ||
       (e.closest('[aria-label="Main menu, search and your account"]') &&
        /^[a-zA-Z0-9_][a-zA-Z0-9_-]{0,49}$/.test(named(e)) &&
        all('img', e).length === 1) ||
       (e.closest('header, [role="banner"]') &&
        all('img[alt]', e).some(img => /profile|avatar/i.test(img.alt)))))
  );
  const profileCloser = () =>
    unique(buttons(/^(close (profile|account)( menu)?|close navigation menu)$/i)) || avatar();
  const dialog = () => unique(all('dialog, [role="dialog"]').filter(e =>
    visible(e) && /\bSubmit to Competition\b/i.test(text(e))));
  const quota = d => {
    const values = [...text(d).matchAll(/\b(\d{1,6}) submissions? remaining today\b/gi)].map(m => Number(m[1]));
    return values.length && values.every(v => v === values[0]) ? values[0] : null;
  };
  const entry = () => {
    const join = buttons(/^join competition$/i);
    const upload = buttons(/^submit predictions?$/i);
    if (join.length > 0 && !upload.length) return false;
    if (upload.length === 1 && !join.length) return true;
    return null;
  };
  const field = d => unique(all('textarea, input[type="text"]', d).filter(e =>
    visible(e) && enabled(e) &&
    /enter a description|submission description/i.test(
      [e.placeholder, e.getAttribute('aria-label'), labelledBy(e), ...[...(e.labels || [])].map(text)].join(' '))));
  const file = d => unique(all('input[type="file"]:not([disabled])', d));

  if (operation === 'account') return profile();
  if (operation === 'profile-menu') {
    if (profile()) return true;
    const control = avatar();
    if (!safeButton(control)) return null;
    control.click();
    return true;
  }
  if (operation === 'close-profile-menu') {
    if (!profile()) return false;
    const control = profileCloser();
    if (!safeButton(control)) return false;
    control.click();
    return true;
  }
  if (operation === 'profile-closed') return profile() ? null : true;
  if (operation === 'joined') {
    const joined = entry();
    return joined === null ? null : {joined};
  }
  if (operation === 'open-form') {
    if (dialog()) return fail('Close the existing Kaggle submission form and try again');
    const e = unique(buttons(/^submit predictions?$/i));
    if (entry() !== true || !safeButton(e)) return fail('Kaggle file submission is unavailable');
    e.click();
    return true;
  }
  if (operation === 'history') {
    if (section !== 'submissions') return fail('Kaggle submission history is unavailable');
    const tableRow = 'tr, [role="row"]';
    const listItem = 'li, [role="listitem"]';
    const rows = all(tableRow + ', ' + listItem).filter(visible);
    const headers = rows.filter(r => all('th, [role="columnheader"]', r).length);
    const publicScore = headers.map(r => all('th, [role="columnheader"]', r)
      .findIndex(e => /^public score\b/i.test(text(e))));
    const scoreIndex = publicScore.find(i => i >= 0);
    const mark = args[0];
    const matches = [];
    for (const row of rows) {
      const cells = all('td, [role="cell"], [role="gridcell"]', row);
      const fields = [row, ...all('p, span, div, [title], [aria-label], td', row)].filter(e =>
        visible(e) && e.closest(tableRow + ', ' + listItem) === row);
      const description = value => value?.match(/^description:\s*([\s\S]*)$/i)?.[1];
      const exact = fields.some(e => {
        const label = e.getAttribute('aria-label');
        return description(label) === mark || description(text(e)) === mark ||
          (cells.length > 0 && (text(e) === mark || e.title === mark));
      });
      if (!exact) continue;
      const refs = [];
      const explicitId = row.getAttribute('data-submission-id');
      if (explicitId) refs.push(explicitId);
      for (const a of all('a[href]', row)) {
        const url = new URL(a.href);
        if (url.origin !== location.origin) continue;
        const [, prefix, key, subpage, id = ''] = url.pathname.split('/');
        if (!['competitions', 'c'].includes(prefix) || key !== slug || subpage !== 'submissions') continue;
        refs.push(...url.searchParams.getAll('submissionId'));
        if (id) refs.push(id);
      }
      const ref = refs.length && refs.every(r => r === refs[0]) && /^[1-9]\d*$/.test(refs[0]) ? refs[0] : '';
      const scoreCell = cells.find(c => /^public score$/i.test(c.getAttribute('aria-label') || '')) ??
        cells[scoreIndex];
      const scoreLabels = fields.map(e =>
        e.getAttribute('aria-label')?.match(/^public score:\s*(.*)$/i)?.[1]
      ).filter(value => value !== undefined);
      if (scoreCell && text(scoreCell)) scoreLabels.push(text(scoreCell));
      const shown = scoreLabels.length && scoreLabels.every(s => s === scoreLabels[0]) ? scoreLabels[0] : '';
      const numeric = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(shown);
      const states = [row, ...all('[aria-label], [title], [data-status], span, p, div', row)]
        .filter(e => visible(e) && text(e) !== mark)
        .flatMap(e => [e.getAttribute('aria-label'), e.title, e.getAttribute('data-status'), text(e)]);
      const has = p => states.some(s => s && p.test(s.trim()));
      let status = 'unknown';
      if (has(/^(error|failed|cancelled)(?:\s*·|$)/i)) status = 'error';
      else if (has(/^(pending|processing|submitted|running|queued)(?:\s*·|$)/i)) status = 'pending';
      else if (has(/^(complete|completed|succeeded)(?:\s*·|$)/i) || numeric) status = 'complete';
      matches.push({ref, status, score: status === 'complete' && numeric ? shown : ''});
    }
    if (matches.length > 1) return fail('Multiple Kaggle receipts have the exact same mark');
    if (matches.length === 1) return {receipt: matches[0]};
    const empty = /^(?:you have (?:made )?no submissions(?: yet)?|no submissions(?: yet| found)?)\.?$/im;
    const listed = rows.some(r => all('[aria-label]', r).some(e =>
      visible(e) && /^(description|public score):/i.test(e.getAttribute('aria-label'))));
    if ((scoreIndex !== undefined && rows.some(r => all('td, [role="cell"], [role="gridcell"]', r).length)) ||
        listed || all('p, h2, h3, [role="status"]').some(e => visible(e) && empty.test(text(e)))) {
      return {receipt: null};
    }
    return null;
  }

  const d = dialog();
  if (operation === 'receipt-after-click' && !d && section === 'submissions') return true;
  if (!d) return null;
  const remaining = quota(d);
  if (operation === 'quota') return remaining;
  if (operation === 'cancel-form') {
    const cancel = unique(buttons(/^cancel$/i, d));
    if (!safeButton(cancel) || cancel.type === 'submit') return fail('Close the Kaggle file dialog manually');
    cancel.click();
    return true;
  }
  if (remaining === null || remaining <= 1 || entry() !== true) {
    return fail('Kaggle enrollment or remaining allowance could not be confirmed');
  }
  const input = field(d);
  const upload = file(d);
  if (operation === 'form') return input && upload ? true : null;
  if (operation === 'fill') {
    if (!input || !upload || upload.files.length) return fail('Expected a clean Kaggle file form');
    const proto = input instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(input, args[0]);
    input.dispatchEvent(new Event('input', {bubbles: true}));
    input.dispatchEvent(new Event('change', {bubbles: true}));
    return input.value === args[0];
  }
  if (operation === 'file') return upload && !upload.files.length ? upload : null;
  if (operation === 'ready' || operation === 'confirm') {
    const [mark, filename, size, account] = args;
    const e = unique(buttons(/^submit$/i, d));
    const selected = upload?.files;
    // Some upload widgets replace the file input with the selected-file chip.
    const uploaded = all('div, p, span, [aria-label]', d).filter(visible);
    const fileLabel = label => label === filename || (
      label?.startsWith(filename + ' (') &&
      /^\(\d+(?:[.,]\d+)?\s*(?:bytes?|[KMGT]?i?B)\)$/i.test(label.slice(filename.length + 1))
    );
    const fileVerified = selected?.length
      ? selected.length === 1 && selected[0].name === filename && selected[0].size === size
      : uploaded.some(n => [text(n), n.getAttribute('aria-label')].some(fileLabel));
    if (!input || input.value !== mark || !fileVerified || !safeButton(e)) return null;
    if (operation === 'confirm') {
      if (profile()?.toLowerCase() !== account) return fail('The authorized Kaggle account changed');
      const close = profileCloser();
      if (safeButton(close)) close.click();
      if (dialog() !== d || entry() !== true || (quota(d) ?? 0) <= 1 ||
          !e.isConnected || !safeButton(e) || !input.isConnected || input.value !== mark) {
        return fail('Kaggle form changed before confirmation');
      }
      e.click();
    }
    return true;
  }
  return fail('Unsupported Kaggle page operation');
}
"""
