import json
import os
import stat
import threading

import pytest

from core.infrastructure import atomic_io


def test_atomic_write_text_retries_locked_replace(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    real_replace = atomic_io.os.replace
    attempts = {"count": 0}

    def flaky_replace(src, dst):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise PermissionError("locked")
        return real_replace(src, dst)

    monkeypatch.setattr(atomic_io.os, "replace", flaky_replace)
    monkeypatch.setattr(atomic_io.time, "sleep", lambda seconds: None)

    atomic_io.atomic_write_text(target, "hello")

    assert attempts["count"] == 2
    assert target.read_text(encoding="utf-8") == "hello"
    assert not list(tmp_path.glob(".state.json.*.tmp"))


def test_atomic_write_text_falls_back_when_tempfile_creation_fails(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    monkeypatch.setattr(
        atomic_io.tempfile,
        "mkstemp",
        lambda **kwargs: (_ for _ in ()).throw(OSError("No space left on device")),
    )

    atomic_io.atomic_write_text(target, "fallback")

    assert target.read_text(encoding="utf-8") == "fallback"


def test_atomic_write_json_serializes_payload(tmp_path):
    target = tmp_path / "state.json"

    atomic_io.atomic_write_json(target, {"name": "unified write", "items": [1, 2]})

    assert json.loads(target.read_text(encoding="utf-8")) == {"name": "unified write", "items": [1, 2]}


def test_successful_replace_does_not_remove_a_reused_temp_name(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    replace = atomic_io.os.replace
    reused = []

    def consume_and_reuse(source, dest):
        replace(source, dest)
        source.write_text("another writer", encoding="utf-8")
        reused.append(source)

    monkeypatch.setattr(atomic_io.os, "replace", consume_and_reuse)
    atomic_io.atomic_write_text(target, "published")
    assert target.read_text() == "published"
    assert reused[0].read_text() == "another writer"


def test_failed_replace_still_cleans_temporary_file(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("blocked")

    monkeypatch.setattr(atomic_io, "_replace_with_retry", fail)
    target = tmp_path / "state.json"
    atomic_io.atomic_write_text(target, "fallback")
    assert target.read_text() == "fallback"
    assert not list(tmp_path.glob(".state.json.*.tmp"))


def test_indexed_write_overlaps_only_private_file_syncs(tmp_path, monkeypatch):
    record = tmp_path / "runs" / "run.json"
    record.parent.mkdir()
    index = tmp_path / "index.json"
    sync, replace = os.fsync, os.replace
    both = threading.Barrier(2)
    published = threading.Event()
    owner = threading.get_ident()
    order = []

    def flush(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode):
            both.wait(timeout=5)
            on_caller = threading.get_ident() == owner
            if not on_caller:
                assert published.wait(5)
            sync(fd)
            order.append("record sync" if on_caller else "index sync")
        else:
            sync(fd)
            order.append("directory")
            published.set()

    def publish(source, target):
        replace(source, target)
        order.append(target.name)
        if os.name == "nt":
            published.set()

    monkeypatch.setattr(os, "fsync", flush)
    monkeypatch.setattr(os, "replace", publish)
    atomic_io.atomic_write_indexed_json(record, {"text": "你好"}, index, {"latest": "run"})
    folder = [] if os.name == "nt" else ["directory"]
    assert order == ["record sync", "run.json", *folder, "index sync", "index.json", *folder]
    assert json.loads(record.read_text(encoding="utf-8")) == {"text": "你好"}
    assert json.loads(index.read_text(encoding="utf-8")) == {"latest": "run"}


@pytest.mark.parametrize("failure", ["record", "index", "record_replace", "index_replace", "record_dir", "index_dir"])
def test_indexed_write_propagates_faults_and_never_indexes_an_unsynced_record(tmp_path, monkeypatch, failure):
    if os.name == "nt" and failure.endswith("_dir"):
        pytest.skip("Windows does not fsync directory descriptors")
    record = tmp_path / "runs" / "run.json"
    record.parent.mkdir()
    index = tmp_path / "index.json"
    index.write_text('{"latest": "prior"}', encoding="utf-8")
    sync, replace = os.fsync, os.replace
    roles = {}
    original = atomic_io.tempfile.NamedTemporaryFile

    def open_temp(**kwargs):
        f = original(**kwargs)
        roles[f.fileno()] = "record" if kwargs["dir"] == record.parent else "index"
        return f

    def flush(fd):
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode):
            stage = roles[fd]
        else:
            stage = "record_dir" if os.path.samestat(info, record.parent.stat()) else "index_dir"
        if stage == failure:
            raise OSError("injected sync failure")
        sync(fd)

    def publish(source, target):
        if failure == ("record_replace" if target == record else "index_replace"):
            raise OSError("injected replace failure")
        replace(source, target)

    monkeypatch.setattr(atomic_io.tempfile, "NamedTemporaryFile", open_temp)
    monkeypatch.setattr(os, "fsync", flush)
    monkeypatch.setattr(os, "replace", publish)
    with pytest.raises(OSError, match="injected"):
        atomic_io.atomic_write_indexed_json(record, {"id": "run"}, index, {"latest": "run"})
    assert record.exists() == (failure in {"record_dir", "index", "index_replace", "index_dir"})
    latest = json.loads(index.read_text(encoding="utf-8"))["latest"]
    assert latest == ("run" if failure == "index_dir" else "prior")
    assert not list(tmp_path.rglob("*.tmp"))
    assert not any(t.name.startswith("work-run-sync") for t in threading.enumerate())
