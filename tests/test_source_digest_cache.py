from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path

import pytest

from core.infrastructure import source_digest_cache as digest_cache_module
from core.infrastructure.source_digest_cache import (
    SOURCE_DIGEST_CACHE_SCHEMA_VERSION,
    SourceDigestCache,
    source_digest_cache_path,
)


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _mtime_ns(path: Path) -> int:
    return path.stat().st_mtime_ns


def _write_file(path: Path, content: bytes, *, mtime_ns: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if mtime_ns is not None:
        os.utime(path, ns=(mtime_ns, mtime_ns))


def _clock(value: list[int]):
    return lambda: value[0]


def test_digest_reuses_cache_when_stat_is_unchanged(tmp_path):
    path = tmp_path / "source.py"
    content = b"print('alpha')\n"
    _write_file(path, content, mtime_ns=1_700_000_000_000_000_000)
    clock = [1_700_000_000_500_000_000]
    cache_path = tmp_path / "runtime" / "launcher" / "source-digest-cache.json"
    cache = SourceDigestCache.load(cache_path, clock=_clock(clock))

    first = cache.digest(path)

    assert first.cache_hit is False
    assert first.size == len(content)
    assert first.sha256 == _sha256(content)
    assert first.mtime_ns == _mtime_ns(path)
    assert cache.misses == 1
    assert cache.hits == 0
    assert cache.flush() is True
    payload = json.loads(cache_path.read_text(encoding="utf-8"))
    assert payload["schemaVersion"] == SOURCE_DIGEST_CACHE_SCHEMA_VERSION
    assert list(payload["entries"]) == [os.path.normcase(os.path.realpath(str(path)))]

    second = cache.digest(path)

    assert second.cache_hit is True
    assert (second.size, second.mtime_ns, second.sha256) == (
        first.size,
        first.mtime_ns,
        first.sha256,
    )
    assert cache.hits == 1
    assert cache.misses == 1

    reloaded = SourceDigestCache.load(cache_path, clock=_clock(clock))
    third = reloaded.digest(path)
    assert third.cache_hit is True
    assert third.sha256 == _sha256(content)


def test_digest_rehashes_when_size_or_mtime_changes(tmp_path):
    path = tmp_path / "source.py"
    original_mtime = 1_700_000_000_000_000_000
    _write_file(path, b"one", mtime_ns=original_mtime)
    clock = [original_mtime + 1_000_000_000]
    cache = SourceDigestCache(tmp_path / "cache.json", clock=_clock(clock))
    assert cache.digest(path).sha256 == _sha256(b"one")

    _write_file(path, b"two-two", mtime_ns=original_mtime + 5_000)
    by_size = cache.digest(path)
    assert by_size.cache_hit is False
    assert by_size.sha256 == _sha256(b"two-two")
    assert cache.misses == 2

    _write_file(path, b"one", mtime_ns=original_mtime + 9_000)
    by_mtime = cache.digest(path)
    assert by_mtime.cache_hit is False
    assert by_mtime.sha256 == _sha256(b"one")
    assert cache.misses == 3


def test_racy_entry_rehashes_same_size_and_mtime_tamper(tmp_path):
    recorded_at = 1_700_000_000_000_050_000
    clock = [recorded_at]
    cache = SourceDigestCache(tmp_path / "cache.json", clock=_clock(clock))

    equal_path = tmp_path / "equal.py"
    _write_file(equal_path, b"aaaa", mtime_ns=recorded_at)
    assert cache.digest(equal_path).sha256 == _sha256(b"aaaa")
    # Same size and same mtime, and the file mtime equals the cache write
    # timestamp: the next lookup must distrust the entry and rehash.
    _write_file(equal_path, b"bbbb", mtime_ns=recorded_at)
    racy = cache.digest(equal_path)
    assert racy.cache_hit is False
    assert racy.sha256 == _sha256(b"bbbb")
    assert cache.racily_clean == 1
    assert cache.hits == 0

    # A strictly newer mtime is racy as well.
    newer_path = tmp_path / "newer.py"
    future_mtime = recorded_at + 123
    _write_file(newer_path, b"aaaa", mtime_ns=future_mtime)
    assert cache.digest(newer_path).sha256 == _sha256(b"aaaa")
    _write_file(newer_path, b"cccc", mtime_ns=future_mtime)
    newer = cache.digest(newer_path)
    assert newer.cache_hit is False
    assert newer.sha256 == _sha256(b"cccc")
    assert cache.racily_clean == 2
    assert cache.hits == 0


def test_outside_racy_window_matching_stat_reuses_digest(tmp_path):
    path = tmp_path / "source.py"
    original_mtime = 1_700_000_000_000_000_000
    _write_file(path, b"aaaa", mtime_ns=original_mtime)
    recorded_at = original_mtime + 100_000
    clock = [recorded_at]
    cache = SourceDigestCache(tmp_path / "cache.json", clock=_clock(clock))
    cached = cache.digest(path)
    assert cached.sha256 == _sha256(b"aaaa")

    # Deliberately preserve size and mtime outside the racy window. This is the
    # documented Git-like trade-off: trusted stat identity is reused.
    _write_file(path, b"bbbb", mtime_ns=original_mtime)
    reused = cache.digest(path)

    assert reused.cache_hit is True
    assert reused.sha256 == cached.sha256
    assert cache.hits == 1
    assert cache.racily_clean == 0


def test_full_bypasses_cache_even_when_entry_would_hit(tmp_path):
    path = tmp_path / "source.py"
    original_mtime = 1_700_000_000_000_000_000
    _write_file(path, b"aaaa", mtime_ns=original_mtime)
    recorded_at = original_mtime + 500_000
    clock = [recorded_at]
    cache = SourceDigestCache(tmp_path / "cache.json", clock=_clock(clock))
    assert cache.digest(path).sha256 == _sha256(b"aaaa")

    _write_file(path, b"bbbb", mtime_ns=original_mtime)
    forced = cache.digest(path, full=True)

    assert forced.cache_hit is False
    assert forced.sha256 == _sha256(b"bbbb")
    assert cache.forced_rehashes == 1
    assert cache.hits == 0


@pytest.mark.parametrize(
    "payload",
    [
        "{not-json",
        json.dumps({"schemaVersion": 999, "entries": {}}),
        json.dumps({"schemaVersion": 1, "entries": {"x": {"size": "bad"}}}),
    ],
)
def test_corrupt_or_wrong_schema_cache_self_heals(tmp_path, payload):
    path = tmp_path / "source.py"
    _write_file(path, b"content", mtime_ns=1_700_000_000_000_000_000)
    cache_path = tmp_path / "cache.json"
    cache_path.write_text(payload, encoding="utf-8")
    clock = [1_700_000_001_000_000_000]

    cache = SourceDigestCache.load(cache_path, clock=_clock(clock))
    digest = cache.digest(path)

    assert digest.sha256 == _sha256(b"content")
    assert cache.hits == 0
    assert cache.flush() is True
    healed = json.loads(cache_path.read_text(encoding="utf-8"))
    assert healed["schemaVersion"] == SOURCE_DIGEST_CACHE_SCHEMA_VERSION
    assert len(healed["entries"]) == 1
    again = SourceDigestCache.load(cache_path, clock=_clock(clock))
    assert again.digest(path).cache_hit is True


def test_write_failure_keeps_result_and_previous_cache_intact(tmp_path, monkeypatch):
    path = tmp_path / "source.py"
    _write_file(path, b"first", mtime_ns=1_700_000_000_000_000_000)
    cache_path = tmp_path / "cache.json"
    clock = [1_700_000_001_000_000_000]
    cache = SourceDigestCache(cache_path, clock=_clock(clock))
    assert cache.digest(path).sha256 == _sha256(b"first")
    assert cache.flush() is True
    previous_text = cache_path.read_text(encoding="utf-8")

    _write_file(path, b"second", mtime_ns=1_700_000_002_000_000_000)
    def failing_replace(_source, _target):
        raise OSError("replace denied")

    monkeypatch.setattr(digest_cache_module.os, "replace", failing_replace)
    digest = cache.digest(path)

    assert digest.sha256 == _sha256(b"second")
    assert cache.flush() is False
    assert cache.write_failures >= 1
    assert cache_path.read_text(encoding="utf-8") == previous_text
    leftovers = [item.name for item in tmp_path.iterdir() if item.name.endswith(".tmp")]
    assert leftovers == []


def test_unwritable_cache_target_still_returns_digest(tmp_path):
    path = tmp_path / "source.py"
    _write_file(path, b"content", mtime_ns=1_700_000_000_000_000_000)
    cache_path = tmp_path / "cache-target"
    cache_path.mkdir()

    cache = SourceDigestCache(cache_path)
    digest = cache.digest(path)

    assert digest.sha256 == _sha256(b"content")
    assert cache.flush() is False
    assert cache.write_failures >= 1
    assert [item.name for item in tmp_path.iterdir() if item.name.endswith(".tmp")] == []


def test_flush_uses_same_directory_temp_file_and_atomic_replace(tmp_path, monkeypatch):
    path = tmp_path / "source.py"
    _write_file(path, b"content", mtime_ns=1_700_000_000_000_000_000)
    cache_path = tmp_path / "runtime" / "launcher" / "cache.json"
    cache = SourceDigestCache(cache_path, clock=lambda: 1_700_000_001_000_000_000)
    cache.digest(path)
    observed: list[tuple[Path, Path]] = []
    real_replace = digest_cache_module.os.replace

    def recording_replace(source, target):
        observed.append((Path(source), Path(target)))
        return real_replace(source, target)

    monkeypatch.setattr(digest_cache_module.os, "replace", recording_replace)

    assert cache.flush() is True
    assert len(observed) == 1
    source, target = observed[0]
    assert target == cache_path
    assert source.parent == cache_path.parent
    assert source != cache_path
    assert not source.exists()
    assert json.loads(cache_path.read_text(encoding="utf-8"))["schemaVersion"] == 1


def test_deleted_file_raises_and_recreated_file_is_rehashed(tmp_path):
    path = tmp_path / "source.py"
    _write_file(path, b"aaaa", mtime_ns=1_700_000_000_000_000_000)
    clock = [1_700_000_001_000_000_000]
    cache = SourceDigestCache(tmp_path / "cache.json", clock=_clock(clock))
    assert cache.digest(path).sha256 == _sha256(b"aaaa")

    path.unlink()
    with pytest.raises(FileNotFoundError):
        cache.digest(path)

    _write_file(path, b"bbbb", mtime_ns=1_700_000_000_000_000_000)
    recreated = cache.digest(path)
    assert recreated.cache_hit is False
    assert recreated.sha256 == _sha256(b"bbbb")


def test_concurrent_flushes_never_corrupt_cache_file(tmp_path):
    path = tmp_path / "source.py"
    _write_file(path, b"content", mtime_ns=1_700_000_000_000_000_000)
    cache_path = tmp_path / "cache.json"
    errors: list[BaseException] = []
    barrier = threading.Barrier(4)

    def worker() -> None:
        try:
            cache = SourceDigestCache(cache_path, clock=lambda: 1_700_000_001_000_000_000)
            cache.digest(path)
            barrier.wait(timeout=5)
            cache.flush()
        except BaseException as error:  # pragma: no cover - assertion reports details.
            errors.append(error)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors
    payload = json.loads(cache_path.read_text(encoding="utf-8"))
    assert payload["schemaVersion"] == 1
    assert len(payload["entries"]) == 1


def test_cache_path_helper_uses_launcher_runtime_directory(tmp_path):
    path = source_digest_cache_path(tmp_path)
    assert path == tmp_path / ".runtime" / "launcher" / "source-digest-cache.json"
