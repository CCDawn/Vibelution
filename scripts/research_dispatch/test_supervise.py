#!/usr/bin/env python3
"""Isolated standard-library tests for supervise.py.

All rounds, logs, shards, delays, and fake dispatch programs are created in
temporary directories.  No real task, network, service, GPU, or ledger is used.
"""

from __future__ import annotations

import unittest

try:
    import fcntl
except ImportError as exc:
    raise unittest.SkipTest("requires POSIX file locks") from exc
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from typing import Any, Dict, Optional

if __package__:
    from . import supervise
else:
    import supervise


BASIC_DISPATCH = textwrap.dedent(
    r"""
    import json
    import pathlib
    import sys

    root = pathlib.Path.cwd()
    shard = root / "dev0" / "shard.bin"
    reused = shard.exists()
    if not reused:
        shard.parent.mkdir(parents=True, exist_ok=True)
        shard.write_bytes(b"partial")
    record = {
        "argv": sys.argv,
        "dont_write_bytecode": bool(sys.flags.dont_write_bytecode),
        "reused": reused,
    }
    with (root / "invocations.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps(record) + "\n")
    (root / "collected.json").write_text('{"ok": true}\n', encoding="utf-8")
    """
).lstrip("\n")


INTERRUPTIBLE_DISPATCH = textwrap.dedent(
    r"""
    import json
    import pathlib
    import sys
    import time

    root = pathlib.Path.cwd()
    flag = root / "submitted.flag"
    shard = root / "dev0" / "shard.bin"
    log = root / "invocations.jsonl"
    if not flag.exists():
        flag.write_text("claimed", encoding="utf-8")
        shard.parent.mkdir(parents=True, exist_ok=True)
        shard.write_bytes(b"partial-shard")
        record = {"action": "submitted", "argv": sys.argv}
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
        time.sleep(30)
    else:
        assert shard.read_bytes() == b"partial-shard"
        record = {"action": "reused", "argv": sys.argv}
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
        (root / "collected.json").write_text('{"ok": true}\n', encoding="utf-8")
    """
).lstrip("\n")


FLAKY_DISPATCH = textwrap.dedent(
    r"""
    import json
    import pathlib
    import sys

    root = pathlib.Path.cwd()
    counter = root / "attempt.count"
    number = int(counter.read_text(encoding="utf-8")) + 1 if counter.exists() else 1
    counter.write_text(str(number), encoding="utf-8")
    with (root / "invocations.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps({"attempt": number}) + "\n")
    if number == 1:
        sys.stderr.write("synthetic transitory failure\n")
        raise SystemExit(7)
    (root / "collected.json").write_text('{"ok": true}\n', encoding="utf-8")
    """
).lstrip("\n")


class SupervisorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="resident-test-")
        self.tmp = Path(self._tmp.name)
        self.parent = self.tmp / "rounds"
        self.resident = self.parent / "resident"
        self.resident.mkdir(parents=True)
        self.folder = "r999-20000101"
        self.target = self.parent / self.folder
        self.target.mkdir()
        self.write_round(self.target, BASIC_DISPATCH)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_round(self, target: Path, dispatch_source: str) -> None:
        target.mkdir(parents=True, exist_ok=True)
        (target / "spec.json").write_bytes(b'{"fixture": "spec"}\n')
        (target / "approved.json").write_bytes(b'{"rental": false}\n')
        (target / "dispatch.py").write_text(dispatch_source, encoding="utf-8")

    def reset_round(self, dispatch_source: str) -> None:
        if self.target.is_symlink() or self.target.is_file():
            self.target.unlink()
        elif self.target.exists():
            shutil.rmtree(self.target)
        self.write_round(self.target, dispatch_source)

    @staticmethod
    def sha(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def queue_object(
        self,
        *,
        folder: Optional[str] = None,
        source: Optional[Path] = None,
        expires_delta: float = 3600.0,
        overrides: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        source = source or self.target
        queue: Dict[str, Any] = {
            "folder": folder or source.name,
            "spec_sha256": self.sha(source / "spec.json"),
            "dispatch_sha256": self.sha(source / "dispatch.py"),
            "approved_sha256": self.sha(source / "approved.json"),
            "expires_epoch": time.time() + expires_delta,
        }
        if overrides:
            queue.update(overrides)
        return queue

    def put_queue(self, obj: Any) -> None:
        (self.resident / "queue.json").write_text(
            json.dumps(obj, separators=(",", ":")) + "\n", encoding="utf-8"
        )

    def run_scheduler(self, **kwargs: Any) -> Dict[str, Any]:
        options = {"timeout": 5.0, "retries": 0, "retry_delay": 0.0, "kill_grace": 0.2}
        options.update(kwargs)
        return supervise.run_once(self.resident, **options)

    @staticmethod
    def read_jsonl(path: Path) -> list:
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    def test_empty_queue_is_idle(self) -> None:
        result = self.run_scheduler()
        self.assertEqual(result["status"], "idle")
        self.assertEqual(result["attempts"], [])
        self.assertEqual(supervise.result_exit_code(result), 0)

        self.put_queue({})
        result = self.run_scheduler()
        self.assertEqual(result["status"], "idle")
        self.assertEqual(supervise.result_exit_code(result), 0)

    def test_valid_round_uses_exact_child_command_and_existing_shard(self) -> None:
        shard = self.target / "dev0" / "shard.bin"
        shard.parent.mkdir(parents=True)
        shard.write_bytes(b"existing-shard")
        self.put_queue(self.queue_object())

        result = self.run_scheduler()
        self.assertEqual(result["status"], "complete", json.dumps(result))
        self.assertTrue(result["collected"])
        self.assertEqual(len(result["attempts"]), 1)
        self.assertEqual(result["attempts"][0]["returncode"], 0)
        self.assertFalse(result["attempts"][0]["timed_out"])

        records = self.read_jsonl(self.target / "invocations.jsonl")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["argv"], ["dispatch.py"])
        self.assertTrue(records[0]["dont_write_bytecode"])
        self.assertTrue(records[0]["reused"])
        self.assertEqual(shard.read_bytes(), b"existing-shard")
        self.assertFalse((self.resident / "__pycache__").exists())
        self.assertFalse((self.target / "__pycache__").exists())

        before = (self.target / "collected.json").read_bytes()
        rerun = self.run_scheduler()
        self.assertEqual(rerun["status"], "complete")
        self.assertEqual(rerun["reason"], "collected_exists")
        self.assertEqual(rerun["attempts"], [])
        self.assertEqual(len(self.read_jsonl(self.target / "invocations.jsonl")), 1)
        self.assertEqual((self.target / "collected.json").read_bytes(), before)

    def test_digest_mismatch_rejected_for_each_pinned_file(self) -> None:
        self.put_queue(self.queue_object())
        for name in ("spec.json", "dispatch.py", "approved.json"):
            with self.subTest(name=name):
                original = (self.target / name).read_bytes()
                (self.target / name).write_bytes(original + b"tamper")
                try:
                    result = self.run_scheduler()
                finally:
                    (self.target / name).write_bytes(original)
                self.assertEqual(result["status"], "rejected")
                self.assertEqual(result["reason"], "digest_mismatch")
                self.assertEqual(result["detail"], name)
                self.assertEqual(result["attempts"], [])
                self.assertFalse((self.target / "invocations.jsonl").exists())
                self.assertFalse((self.target / "collected.json").exists())

    def test_expired_queue_is_rejected_before_launch(self) -> None:
        self.put_queue(self.queue_object(expires_delta=-5.0))
        result = self.run_scheduler()
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["reason"], "expired")
        self.assertEqual(result["attempts"], [])
        self.assertFalse((self.target / "invocations.jsonl").exists())

    def test_strict_round_names_and_post_issuance_escape_rejected(self) -> None:
        for bad in (
            "../r999-20000101",
            "r999-20000101/../x",
            "/tmp/r999-20000101",
            "r999-2000010",
            "R999-20000101",
            "r999_20000101",
            "r999-20000101\n",
        ):
            with self.subTest(folder=bad):
                self.put_queue(self.queue_object(folder=bad))
                result = self.run_scheduler()
                self.assertEqual(result["status"], "rejected")
                self.assertEqual(result["reason"], "invalid_folder")
                self.assertEqual(result["attempts"], [])

        issued_folder = "r998-20000101"
        issued_target = self.parent / issued_folder
        self.write_round(issued_target, BASIC_DISPATCH)
        queue = self.queue_object(source=issued_target)
        outside = self.tmp / "outside-round"
        self.write_round(outside, BASIC_DISPATCH)
        shutil.rmtree(issued_target)
        issued_target.symlink_to(outside, target_is_directory=True)
        self.put_queue(queue)

        result = self.run_scheduler()
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["reason"], "folder_escape")
        self.assertEqual(result["attempts"], [])
        self.assertFalse((outside / "invocations.jsonl").exists())

    def test_symlinked_pinned_file_rejected_even_with_matching_digest(self) -> None:
        outside = self.tmp / "outside-dispatch.py"
        shutil.copy2(self.target / "dispatch.py", outside)
        real = self.target / "dispatch.py"
        real.unlink()
        real.symlink_to(outside)
        self.put_queue(self.queue_object())

        result = self.run_scheduler()
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["reason"], "unsafe_file")
        self.assertEqual(result["detail"], "dispatch.py")
        self.assertEqual(result["attempts"], [])
        self.assertFalse((self.target / "invocations.jsonl").exists())

    def test_dispatch_lock_conflict_exits_busy_without_child(self) -> None:
        lock_path = self.target / ".dispatch.lock"
        lock_file = lock_path.open("a", encoding="utf-8")
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.put_queue(self.queue_object())
            result = self.run_scheduler()
            self.assertEqual(result["status"], "busy")
            self.assertEqual(result["reason"], "dispatch_lock_held")
            self.assertEqual(result["attempts"], [])
            self.assertEqual(supervise.result_exit_code(result), 0)
            self.assertFalse((self.target / "invocations.jsonl").exists())
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            lock_file.close()

        result = self.run_scheduler()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(len(self.read_jsonl(self.target / "invocations.jsonl")), 1)

    def test_timeout_retries_without_duplicating_partial_shard(self) -> None:
        self.reset_round(INTERRUPTIBLE_DISPATCH)
        self.put_queue(self.queue_object())
        result = self.run_scheduler(timeout=0.6, retries=1, retry_delay=0.0)

        self.assertEqual(result["status"], "complete")
        self.assertEqual(len(result["attempts"]), 2)
        self.assertTrue(result["attempts"][0]["timed_out"])
        self.assertNotEqual(result["attempts"][0]["returncode"], 0)
        self.assertFalse(result["attempts"][1]["timed_out"])
        self.assertEqual(result["attempts"][1]["returncode"], 0)
        records = self.read_jsonl(self.target / "invocations.jsonl")
        self.assertEqual([r["action"] for r in records], ["submitted", "reused"])
        self.assertEqual((self.target / "dev0" / "shard.bin").read_bytes(), b"partial-shard")
        self.assertEqual((self.target / "submitted.flag").read_text(encoding="utf-8"), "claimed")

        again = self.run_scheduler(timeout=0.6, retries=0)
        self.assertEqual(again["status"], "complete")
        self.assertEqual(again["attempts"], [])
        self.assertEqual(len(self.read_jsonl(self.target / "invocations.jsonl")), 2)

    def test_interrupted_wake_resumes_on_next_wake(self) -> None:
        self.reset_round(INTERRUPTIBLE_DISPATCH)
        self.put_queue(self.queue_object())
        first = self.run_scheduler(timeout=0.6, retries=0)
        self.assertEqual(first["status"], "timeout")
        self.assertEqual(supervise.result_exit_code(first), 124)
        self.assertEqual(len(first["attempts"]), 1)
        self.assertTrue(first["attempts"][0]["timed_out"])
        self.assertFalse((self.target / "collected.json").exists())

        second = self.run_scheduler(timeout=5.0, retries=0)
        self.assertEqual(second["status"], "complete")
        records = self.read_jsonl(self.target / "invocations.jsonl")
        self.assertEqual([r["action"] for r in records], ["submitted", "reused"])
        self.assertEqual(sum(r["action"] == "submitted" for r in records), 1)
        self.assertEqual((self.target / "dev0" / "shard.bin").read_bytes(), b"partial-shard")

    def test_bounded_retry_after_child_failure(self) -> None:
        self.reset_round(FLAKY_DISPATCH)
        self.put_queue(self.queue_object())
        result = self.run_scheduler(timeout=5.0, retries=1, retry_delay=0.0)
        self.assertEqual(result["status"], "complete")
        self.assertEqual([a["returncode"] for a in result["attempts"]], [7, 0])
        self.assertEqual(len(self.read_jsonl(self.target / "invocations.jsonl")), 2)

        self.reset_round(FLAKY_DISPATCH)
        self.put_queue(self.queue_object())
        failed = self.run_scheduler(timeout=5.0, retries=0)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(supervise.result_exit_code(failed), 1)
        self.assertEqual(len(failed["attempts"]), 1)
        self.assertEqual(failed["attempts"][0]["returncode"], 7)
        self.assertNotIn("synthetic transitory failure", json.dumps(failed))

    def test_cli_runs_from_own_directory_and_emits_json(self) -> None:
        cli_parent = self.tmp / "cli-copy" / "rounds"
        cli_resident = cli_parent / "resident"
        cli_resident.mkdir(parents=True)
        source_supervisor = Path(supervise.__file__).resolve()
        copied_supervisor = cli_resident / "supervise.py"
        shutil.copy2(source_supervisor, copied_supervisor)

        cli_target = cli_parent / "r997-20000101"
        self.write_round(cli_target, BASIC_DISPATCH)
        queue = {
            "folder": cli_target.name,
            "spec_sha256": self.sha(cli_target / "spec.json"),
            "dispatch_sha256": self.sha(cli_target / "dispatch.py"),
            "approved_sha256": self.sha(cli_target / "approved.json"),
            "expires_epoch": time.time() + 60,
        }
        (cli_resident / "queue.json").write_text(json.dumps(queue), encoding="utf-8")

        proc = subprocess.run(
            [sys.executable, "-B", str(copied_supervisor), "--timeout", "5", "--retries", "0", "--retry-delay", "0"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(payload["status"], "complete")
        self.assertEqual(payload["folder"], cli_target.name)
        self.assertFalse((cli_resident / "__pycache__").exists())
        self.assertFalse((cli_target / "__pycache__").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
