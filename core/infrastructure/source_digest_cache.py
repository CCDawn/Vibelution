"""Stat-keyed sha256 cache for product source freshness checks.

The cache is deliberately stdlib-only so bootstrap and launcher helpers can
reuse it without importing the application. Entries are keyed by absolute path
and reused only when ``(size, mtime_ns)`` still match. Like Git's index
("racy-git") and ccache's manifest stat check, an entry whose file mtime is at
or after the moment the entry was recorded is treated as racily clean and
rehashed on the next lookup.

The cache file is best-effort: corruption, unwritable paths and concurrent
writers never change the computed digest. Writers use a private temp file plus
``os.replace`` in the same directory; readers simply ignore an unreadable or
invalid payload and recompute.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any


SOURCE_DIGEST_CACHE_FILENAME = "source-digest-cache.json"
SOURCE_DIGEST_CACHE_SCHEMA_VERSION = 1
_HASH_CHUNK_BYTES = 1024 * 1024
_HEX_SHA256_LENGTH = 64
_WINDOWS_SHORT_NAME = re.compile(r"~\d")


@dataclass(frozen=True, slots=True)
class FileDigest:
    """One file's digest together with the stat identity it was computed from."""

    size: int
    mtime_ns: int
    sha256: str
    cache_hit: bool = False


def source_digest_cache_path(project_root: Path | str) -> Path:
    """Return the resolved runtime ``launcher/`` cache path for a project."""

    root = Path(project_root)
    try:
        from vibelution_storage import resolve_project_runtime_home

        runtime_home = resolve_project_runtime_home(root)
    except Exception:
        runtime_home = root / ".runtime"
    return runtime_home / "launcher" / SOURCE_DIGEST_CACHE_FILENAME


def _cache_key(path: Path) -> str:
    raw = os.path.abspath(os.fspath(path))
    if os.name == "nt":
        # Build/packaging helpers use Win32 extended paths (\\?\C:\...) and
        # temp roots may be short (8.3) paths. Normalize both so callers share
        # one cache entry per file; avoid realpath on every ordinary path.
        if raw.startswith("\\\\?\\UNC\\") or (raw.startswith("\\\\?\\") and len(raw) > 6 and raw[5] == ":"):
            try:
                raw = os.path.realpath(raw)
            except OSError:
                pass
        elif _WINDOWS_SHORT_NAME.search(raw):
            try:
                raw = os.path.realpath(raw)
            except OSError:
                pass
        if raw.startswith("\\\\?\\UNC\\"):
            raw = "\\\\" + raw[8:]
        elif raw.startswith("\\\\?\\") and len(raw) > 6 and raw[5] == ":":
            raw = raw[4:]
    return os.path.normcase(raw)


def _valid_entry(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    size = entry.get("size")
    mtime_ns = entry.get("mtime_ns")
    recorded_at_ns = entry.get("recorded_at_ns")
    digest = entry.get("sha256")
    return (
        isinstance(size, int)
        and not isinstance(size, bool)
        and size >= 0
        and isinstance(mtime_ns, int)
        and not isinstance(mtime_ns, bool)
        and isinstance(recorded_at_ns, int)
        and not isinstance(recorded_at_ns, bool)
        and isinstance(digest, str)
        and len(digest) == _HEX_SHA256_LENGTH
        and all(char in "0123456789abcdef" for char in digest)
    )


class SourceDigestCache:
    """In-memory view of a JSON digest cache with best-effort persistence."""

    def __init__(
        self,
        path: Path | str | None,
        *,
        clock: Callable[[], int] = time.time_ns,
    ) -> None:
        self.path = None if path is None else Path(path)
        self._clock = clock
        self._entries: dict[str, dict[str, object]] = {}
        self._dirty = False
        self.hits = 0
        self.misses = 0
        self.racily_clean = 0
        self.forced_rehashes = 0
        self.write_failures = 0
        self._load()

    @classmethod
    def load(
        cls,
        path: Path | str | None,
        *,
        clock: Callable[[], int] = time.time_ns,
    ) -> "SourceDigestCache":
        return cls(path, clock=clock)

    def _load(self) -> None:
        if self.path is None:
            return
        try:
            raw = self.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            return
        if not isinstance(payload, dict) or payload.get("schemaVersion") != SOURCE_DIGEST_CACHE_SCHEMA_VERSION:
            return
        entries = payload.get("entries")
        if not isinstance(entries, dict):
            return
        for key, entry in entries.items():
            if isinstance(key, str) and _valid_entry(entry):
                self._entries[key] = dict(entry)

    def digest(self, path: Path | str, *, full: bool = False) -> FileDigest:
        """Return the current ``(size, mtime_ns, sha256)`` for ``path``.

        ``full=True`` bypasses any cached digest and always reads the file.
        Otherwise a cached digest is reused only when size and mtime match and
        the file mtime predates the entry's recorded timestamp.
        """

        file_path = Path(path)
        key = _cache_key(file_path)
        try:
            before = os.stat(file_path)
        except FileNotFoundError:
            if self._entries.pop(key, None) is not None:
                self._dirty = True
            raise
        entry = None if full else self._entries.get(key)
        if entry is not None:
            if entry["size"] == before.st_size and entry["mtime_ns"] == before.st_mtime_ns:
                if before.st_mtime_ns < entry["recorded_at_ns"]:
                    self.hits += 1
                    return FileDigest(
                        size=int(entry["size"]),
                        mtime_ns=int(entry["mtime_ns"]),
                        sha256=str(entry["sha256"]),
                        cache_hit=True,
                    )
                self.racily_clean += 1
            elif not full:
                self.misses += 1
        elif full:
            self.forced_rehashes += 1
        else:
            self.misses += 1

        digest, stat_result, stable = _hash_file_stable(file_path)
        if stable:
            self._entries[key] = {
                "size": stat_result.st_size,
                "mtime_ns": stat_result.st_mtime_ns,
                "sha256": digest,
                "recorded_at_ns": int(self._clock()),
            }
            self._dirty = True
        return FileDigest(
            size=stat_result.st_size,
            mtime_ns=stat_result.st_mtime_ns,
            sha256=digest,
            cache_hit=False,
        )

    def flush(self) -> bool:
        """Write the cache atomically; return whether a write completed.

        Failures are deliberately swallowed: callers still have correct
        digests, and a later call can retry from a clean in-memory state.
        """

        if not self._dirty:
            return True
        if self.path is None:
            self._dirty = False
            return False
        payload = {
            "schemaVersion": SOURCE_DIGEST_CACHE_SCHEMA_VERSION,
            "entries": {key: self._entries[key] for key in sorted(self._entries)},
        }
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        temporary_name = ""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                dir=str(self.path.parent),
            )
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
            os.replace(temporary_name, self.path)
            temporary_name = ""
            self._dirty = False
            return True
        except OSError:
            self.write_failures += 1
            return False
        finally:
            if temporary_name:
                try:
                    os.unlink(temporary_name)
                except OSError:
                    pass


def _hash_file_stable(path: Path) -> tuple[str, os.stat_result, bool]:
    """Hash one file, retrying if stat identity changes during the read."""

    last_stat: os.stat_result | None = None
    last_digest = ""
    for _attempt in range(3):
        before = os.stat(path)
        digest = hashlib.sha256()
        count = 0
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(_HASH_CHUNK_BYTES)
                if not chunk:
                    break
                count += len(chunk)
                digest.update(chunk)
        after = os.stat(path)
        last_stat = after
        last_digest = digest.hexdigest()
        if (
            count == after.st_size
            and before.st_size == after.st_size
            and before.st_mtime_ns == after.st_mtime_ns
            and before.st_dev == after.st_dev
            and before.st_ino == after.st_ino
        ):
            return last_digest, after, True
    # A persistently changing file still gets a truthful digest for this read;
    # it is just not cached because no stable stat identity exists.
    assert last_stat is not None
    return last_digest, last_stat, False


__all__ = [
    "FileDigest",
    "SOURCE_DIGEST_CACHE_FILENAME",
    "SOURCE_DIGEST_CACHE_SCHEMA_VERSION",
    "SourceDigestCache",
    "source_digest_cache_path",
]
